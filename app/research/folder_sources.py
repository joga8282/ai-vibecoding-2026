"""Bounded, read-only source-folder scans and immutable PDF imports."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from itertools import islice
from pathlib import Path, PurePath
import stat
import time
from uuid import uuid4

from app.research.documents import CHUNK_SIZE, MAX_PDF_BYTES, MAX_PDF_PAGES, InvalidPdf, _inspect_pdf, stored_pdf_matches

MAX_FOLDER_FILES = 2000
MAX_SCANNED_ENTRIES = 20_000
STABILITY_SECONDS = 2
MAX_UNSTABLE_SECONDS = 120
logger = logging.getLogger(__name__)


class FolderSourceError(ValueError):
    pass


def _linklike(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def validate_root(value: str, storage_dir: Path) -> Path:
    root = Path(value).expanduser()
    if not root.is_absolute() or str(root).startswith(("\\\\", "//")):
        raise FolderSourceError("absolute_local_folder_required")
    try:
        # Reject links in every component, including parent junctions.
        for component in [*reversed(root.parents), root]:
            if _linklike(component):
                raise FolderSourceError("linked_folder_not_allowed")
        root = root.resolve(strict=True)
        if not root.is_dir() or root == Path(root.anchor):
            raise FolderSourceError("select_a_specific_folder")
        if root.is_relative_to(storage_dir.resolve()):
            raise FolderSourceError("research_storage_is_not_a_source")
    except OSError as exc:
        raise FolderSourceError("folder_not_accessible") from exc
    return root


def file_signature(path: Path) -> dict:
    info = path.stat(follow_symlinks=False)
    return {"size": info.st_size, "mtime_ns": info.st_mtime_ns, "inode": info.st_ino, "device": info.st_dev}


def safe_source_path(root: Path, relative: str, storage_dir: Path) -> Path:
    validate_root(str(root), storage_dir)
    part = PurePath(relative)
    if part.is_absolute() or part.drive or part.anchor or ".." in part.parts or not part.parts:
        raise FolderSourceError("source_path_outside_folder")
    path = root
    for component in part.parts:
        path = path / component
        if _linklike(path):
            raise FolderSourceError("linked_file_not_allowed")
    if not path.resolve().is_relative_to(root) or not path.is_file():
        raise FolderSourceError("source_file_missing")
    return path


def scan_folder(root: Path, recursive: bool, storage_dir: Path) -> tuple[list[dict], dict]:
    root = validate_root(str(root), storage_dir)
    files, errors = [], []
    ignored = linked = visited = 0
    stack = [root]
    storage = storage_dir.resolve()
    while stack:
        directory = stack.pop()
        try:
            directory = validate_root(str(directory), storage_dir)
            if not directory.is_relative_to(root):
                raise FolderSourceError("source_path_outside_folder")
            entries = list(islice(directory.iterdir(), MAX_SCANNED_ENTRIES + 1))
            if len(entries) > MAX_SCANNED_ENTRIES:
                raise FolderSourceError("folder_entry_limit_exceeded")
        except OSError:
            errors.append({"relative_path": directory.relative_to(root).as_posix(), "code": "folder_not_accessible"})
            continue
        except FolderSourceError as exc:
            if str(exc) == "folder_entry_limit_exceeded":
                raise
            errors.append({"relative_path": directory.relative_to(root).as_posix(), "code": str(exc)})
            continue
        for path in entries:
            visited += 1
            if visited > MAX_SCANNED_ENTRIES:
                raise FolderSourceError("folder_entry_limit_exceeded")
            try:
                if _linklike(path):
                    linked += 1
                    continue
                if path.resolve().is_relative_to(storage):
                    ignored += 1
                    continue
                if path.is_dir():
                    if recursive and path.name not in {".git", ".venv", ".tools", "node_modules"}:
                        stack.append(path)
                    continue
                if path.suffix.lower() != ".pdf" or not path.is_file():
                    ignored += 1
                    continue
                files.append({"relative_path": path.relative_to(root).as_posix(), "signature": file_signature(path)})
                if len(files) > MAX_FOLDER_FILES:
                    raise FolderSourceError("folder_pdf_limit_exceeded")
            except OSError:
                errors.append({"relative_path": path.relative_to(root).as_posix(), "code": "file_not_accessible"})
    return sorted(files, key=lambda x: x["relative_path"]), {"pdf_count": len(files), "ignored": ignored, "linked_skipped": linked, "errors": errors}


def _stage_source(root, relative, expected, storage_dir, temporary):
    source = safe_source_path(root, relative, storage_dir)
    if file_signature(source) != expected:
        raise FolderSourceError("source_changed")
    digest = hashlib.sha256()
    size = 0
    prefix = b""
    try:
        descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as incoming, temporary.open("xb") as outgoing:
            opened = os.fstat(incoming.fileno())
            signature = {"size": opened.st_size, "mtime_ns": opened.st_mtime_ns, "inode": opened.st_ino, "device": opened.st_dev}
            if signature != expected:
                raise FolderSourceError("source_changed")
            for chunk in iter(lambda: incoming.read(CHUNK_SIZE), b""):
                size += len(chunk)
                if size > MAX_PDF_BYTES:
                    raise FolderSourceError("pdf_too_large")
                prefix = (prefix + chunk)[:8]
                digest.update(chunk)
                outgoing.write(chunk)
        if file_signature(safe_source_path(root, relative, storage_dir)) != expected:
            raise FolderSourceError("source_changed")
        if not prefix.startswith(b"%PDF-"):
            raise FolderSourceError("invalid_pdf_signature")
        return digest.hexdigest()
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


async def import_folder_pdf(repository, storage_dir: Path, file: dict):
    storage_dir.mkdir(parents=True, exist_ok=True)
    temporary = storage_dir / f".{uuid4().hex}.folder-upload"
    try:
        digest = await asyncio.to_thread(_stage_source, Path(file["root_path"]), file["relative_path"],
                                         json.loads(file["signature_json"]), storage_dir, temporary)
        existing = await repository.document_by_hash(digest)
        destination = storage_dir / f"{digest}.pdf"
        if existing:
            if not await asyncio.to_thread(stored_pdf_matches, destination, digest):
                raise FolderSourceError("stored_pdf_integrity_error")
            return existing, True
        page_count, title = await asyncio.to_thread(_inspect_pdf, temporary)
        if page_count < 1 or page_count > MAX_PDF_PAGES:
            raise FolderSourceError("pdf_page_limit")
        if destination.exists():
            if not await asyncio.to_thread(stored_pdf_matches, destination, digest):
                raise FolderSourceError("stored_pdf_integrity_error")
        else:
            os.replace(temporary, destination)
        document, _, duplicate = await repository.register_document(
            sha256=digest, storage_ref=destination.name, page_count=page_count, title=title,
        )
        return document, duplicate
    finally:
        temporary.unlink(missing_ok=True)


class FolderIngestionWorker:
    def __init__(self, repository, storage_dir):
        self.repository, self.storage_dir = repository, Path(storage_dir)
        self._stop = asyncio.Event()
        self._task = None

    def start(self):
        if self._task is None or self._task.done():
            self._stop = asyncio.Event()
            self._task = asyncio.create_task(self._run(), name="research-folder-worker")

    async def stop(self):
        self._stop.set()
        if self._task:
            await self._task
            self._task = None

    async def _run(self):
        while not self._stop.is_set():
            try:
                await self.process_one()
            except Exception as exc:
                logger.warning("Research folder worker could not process its queue (%s).", type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=0.25)
            except asyncio.TimeoutError:
                pass

    async def process_one(self):
        file = await self.repository.claim_folder_file()
        if file is None:
            return False
        try:
            path = await asyncio.to_thread(safe_source_path, Path(file["root_path"]), file["relative_path"], self.storage_dir)
            signature = await asyncio.to_thread(file_signature, path)
            if signature["size"] > MAX_PDF_BYTES:
                raise FolderSourceError("pdf_too_large")
            if signature != json.loads(file["signature_json"]):
                raise FolderSourceError("source_changed")
            document, duplicate = await import_folder_pdf(self.repository, self.storage_dir, file)
            await self.repository.finish_folder_file(file["id"], "duplicate" if duplicate else "registered", document["id"])
        except FolderSourceError as exc:
            if str(exc) == "source_changed" and time.time() - file["first_seen"] < MAX_UNSTABLE_SECONDS:
                try:
                    path = await asyncio.to_thread(safe_source_path, Path(file["root_path"]), file["relative_path"], self.storage_dir)
                    signature = await asyncio.to_thread(file_signature, path)
                    await self.repository.finish_folder_file(file["id"], "waiting", signature=signature,
                                                            error_code="waiting_for_stable_file", wait_seconds=STABILITY_SECONDS)
                    return True
                except (OSError, FolderSourceError):
                    pass
            code = "file_never_stabilized" if str(exc) == "source_changed" else str(exc)
            await self.repository.finish_folder_file(file["id"], "failed", error_code=code)
        except InvalidPdf:
            await self.repository.finish_folder_file(file["id"], "failed", error_code="pdf_parse_failed")
        except OSError:
            await self.repository.finish_folder_file(file["id"], "failed", error_code="file_not_accessible")
        except Exception:
            await self.repository.finish_folder_file(file["id"], "failed", error_code="pdf_import_failed")
        return True
