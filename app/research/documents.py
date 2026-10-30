from __future__ import annotations

import asyncio
import hashlib
import math
import logging
import os
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Callable
from uuid import uuid4

from fastapi import HTTPException, Request

from app.research.repository import ResearchRepository


MAX_PDF_BYTES = 32 * 1024 * 1024
MAX_PDF_PAGES = 300
CHUNK_SIZE = 64 * 1024
OCR_RENDER_SCALE = 3.0
OCR_PAGE_TIMEOUT_SECONDS = 45

logger = logging.getLogger(__name__)


class InvalidPdf(ValueError):
    pass


class PdfExtractionPaused(Exception):
    """Stop at a page boundary and retain the document in the extraction queue."""


def _inspect_pdf(path: Path) -> tuple[int, str | None]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("PDF_TEXT_ENGINE_MISSING") from exc
    try:
        reader = PdfReader(str(path), strict=False)
        if reader.is_encrypted:
            raise InvalidPdf("encrypted")
        page_count = len(reader.pages)
        title = reader.metadata.title if reader.metadata else None
        title = title.strip()[:200] if isinstance(title, str) and title.strip() else None
        return page_count, title
    except InvalidPdf:
        raise
    except Exception as exc:
        raise InvalidPdf("parse_failed") from exc


def stored_pdf_matches(path: Path, expected_sha256: str) -> bool:
    if not path.is_file():
        return False
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest() == expected_sha256


def render_pdf_page_preview(path: Path, page_number: int, expected_sha256: str) -> bytes:
    """Render one bounded-size page as a passive PNG for source verification."""
    import pypdfium2 as pdfium
    from io import BytesIO

    if page_number < 1 or page_number > MAX_PDF_PAGES:
        raise ValueError("page_out_of_range")
    source = path.read_bytes()
    if len(source) > MAX_PDF_BYTES or hashlib.sha256(source).hexdigest() != expected_sha256:
        raise ValueError("source_hash_mismatch")
    document = pdfium.PdfDocument(source)
    try:
        if page_number > len(document):
            raise ValueError("page_out_of_range")
        page = document[page_number - 1]
        try:
            width, height = page.get_size()
            max_dimension = max(width, height)
            if not math.isfinite(max_dimension) or max_dimension <= 0:
                raise ValueError("invalid_page_size")
            scale = min(1.5, 2400 / max_dimension)
            bitmap = page.render(scale=scale, grayscale=False)
            try:
                image = bitmap.to_pil()
                try:
                    output = BytesIO()
                    image.save(output, format="PNG", optimize=True)
                    return output.getvalue()
                finally:
                    image.close()
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        document.close()


def _find_tessdata_directory() -> Path | None:
    project_root = Path(__file__).resolve().parents[2]
    candidates = [project_root / ".tools" / "tesseract" / "tessdata"]
    configured = os.environ.get("TESSDATA_PREFIX")
    if configured:
        candidates.append(Path(configured))
    program_files = os.environ.get("PROGRAMFILES")
    if program_files:
        candidates.append(Path(program_files) / "Tesseract-OCR" / "tessdata")
    program_files_x86 = os.environ.get("PROGRAMFILES(X86)")
    if program_files_x86:
        candidates.append(Path(program_files_x86) / "Tesseract-OCR" / "tessdata")
    required_models = ("eng.traineddata", "kor.traineddata")
    return next(
        (path for path in candidates if all((path / model).is_file() for model in required_models)),
        None,
    )


@lru_cache(maxsize=1)
def ocr_is_available() -> bool:
    tessdata_dir = _find_tessdata_directory()
    if tessdata_dir is None:
        return False
    try:
        import PIL  # noqa: F401
        import pypdfium2  # noqa: F401
        import tesserocr
    except ImportError:
        return False
    try:
        languages = set(tesserocr.get_languages(str(tessdata_dir))[1])
    except (OSError, RuntimeError):
        return False
    return {"kor", "eng"}.issubset(languages)


def _ocr_blank_pages(
    path: Path, page_indexes: list[int], progress_callback: Callable[[int], None] | None = None,
) -> dict[int, str]:
    tessdata_dir = _find_tessdata_directory()
    if tessdata_dir is None or not page_indexes:
        return {}
    try:
        import pypdfium2 as pdfium
        from io import BytesIO
    except ImportError:
        return {}

    extracted: dict[int, str] = {}
    try:
        with pdfium.PdfDocument(str(path)) as document:
            for completed, page_index in enumerate(page_indexes, start=1):
                page = bitmap = image = None
                try:
                    page = document[page_index]
                    bitmap = page.render(scale=OCR_RENDER_SCALE, grayscale=True)
                    image = bitmap.to_pil()
                    image_buffer = BytesIO()
                    image.save(image_buffer, format="PNG")
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "app.research.ocr_runner",
                            str(tessdata_dir),
                        ],
                        input=image_buffer.getvalue(),
                        capture_output=True,
                        timeout=OCR_PAGE_TIMEOUT_SECONDS,
                        cwd=Path(__file__).resolve().parents[2],
                        check=False,
                    )
                    image_buffer.close()
                    if result.returncode != 0:
                        raise RuntimeError("TESSERACT_API_FAILED")
                    text = result.stdout.decode("utf-8", errors="replace")
                    if text.strip():
                        extracted[page_index] = text.strip()
                except Exception as exc:
                    logger.warning(
                        "Research PDF OCR failed on page %s (%s).",
                        page_index + 1,
                        type(exc).__name__,
                    )
                finally:
                    if image is not None:
                        image.close()
                    if bitmap is not None:
                        bitmap.close()
                    if page is not None:
                        page.close()
                    if progress_callback is not None:
                        progress_callback(60 + round(25 * completed / len(page_indexes)))
    except PdfExtractionPaused:
        raise
    except Exception as exc:
        logger.warning("Research PDF rendering failed (%s).", type(exc).__name__)
    return extracted


def _derive_table_candidates(text_regions: list[dict]) -> list[dict]:
    """Group repeated geometric rows as unverified table review candidates.

    The text extraction callback does not expose reliable glyph widths or ruling
    lines, so this deliberately reports aligned text fragments, not a confirmed
    cell grid.
    """
    ordered = sorted(
        (region for region in text_regions if str(region.get("text", "")).strip()),
        key=lambda region: (-float(region.get("y", 0)), float(region.get("x", 0))),
    )
    lines: list[list[dict]] = []
    for region in ordered:
        size = max(float(region.get("font_size", 0)), 1.0)
        tolerance = max(1.5, size * 0.45)
        if lines:
            baseline = sum(float(item.get("y", 0)) for item in lines[-1]) / len(lines[-1])
            if abs(float(region.get("y", 0)) - baseline) <= tolerance:
                lines[-1].append(region)
                continue
        lines.append([region])

    rows: list[dict] = []
    for line in lines:
        line.sort(key=lambda region: float(region.get("x", 0)))
        cells: list[list[dict]] = []
        for region in line:
            size = max(float(region.get("font_size", 0)), 1.0)
            if cells:
                gap = float(region.get("x", 0)) - float(cells[-1][-1].get("x", 0))
                if gap <= max(16.0, size * 1.8):
                    cells[-1].append(region)
                    continue
            cells.append([region])
        if len(cells) >= 2:
            rows.append({
                "y": round(sum(float(item.get("y", 0)) for item in line) / len(line), 3),
                "cells": [{
                    "text": " ".join(str(item["text"]).strip() for item in cell).strip(),
                    "x": round(float(cell[0].get("x", 0)), 3),
                } for cell in cells],
                "font_size": max(float(item.get("font_size", 0)) for item in line),
            })

    candidates = []
    current: list[dict] = []
    for row in rows:
        if current:
            previous = current[-1]
            tolerance = max(8.0, max(previous["font_size"], row["font_size"]) * 0.8)
            aligned = len(previous["cells"]) == len(row["cells"]) and all(
                abs(previous_cell["x"] - cell["x"]) <= tolerance
                for previous_cell, cell in zip(previous["cells"], row["cells"])
            )
            close_rows = abs(previous["y"] - row["y"]) <= max(
                30.0, max(previous["font_size"], row["font_size"]) * 3.0
            )
            if not aligned or not close_rows:
                if len(current) >= 2:
                    candidates.append(current)
                current = []
        current.append(row)
    if len(current) >= 2:
        candidates.append(current)

    return [{
        "table_id": f"layout-table-{index + 1}",
        "method": "repeated_x_y_alignment_heuristic",
        "review_status": "needs_review",
        "verified_cell_grid": False,
        "rows": [{"y": row["y"], "cells": row["cells"]} for row in group[:200]],
        "truncated": len(group) > 200,
    } for index, group in enumerate(candidates[:50])]


def _extract_pdf_pages(
    path: Path, progress_callback: Callable[[int], None] | None = None,
) -> tuple[list[str], set[int]]:
    from pypdf import PdfReader

    reader = PdfReader(str(path), strict=False)
    if reader.is_encrypted:
        raise InvalidPdf("encrypted")
    if len(reader.pages) > MAX_PDF_PAGES:
        raise InvalidPdf("too_many_pages")
    pages = []
    page_count = len(reader.pages)
    for page_number, page in enumerate(reader.pages, start=1):
        pages.append(page.extract_text(extraction_mode="layout") or "")
        if progress_callback is not None:
            progress_callback(round(60 * page_number / page_count))
    missing_text_indexes = [index for index, text in enumerate(pages) if not text.strip()]
    ocr_pages: set[int] = set()
    for page_index, text in _ocr_blank_pages(
        path, missing_text_indexes, progress_callback=progress_callback,
    ).items():
        pages[page_index] = text
        ocr_pages.add(page_index + 1)
    return pages, ocr_pages


def _extract_pdf_layouts(
    path: Path, ocr_pages: set[int], native_pages: list[str],
    progress_callback: Callable[[int], None] | None = None,
) -> list[dict]:
    """Capture native PDF text fragments with page-point coordinates for review."""
    from pypdf import PdfReader
    import pypdfium2 as pdfium

    reader = PdfReader(str(path), strict=False)
    pdfium_document = pdfium.PdfDocument(str(path))
    layouts = []
    try:
        for page_number, page in enumerate(reader.pages, start=1):
            regions = []
            truncated = False

            def collect(text, _cm, text_matrix, _font, font_size):
                nonlocal truncated
                clean = text.strip()
                if not clean:
                    return
                if len(regions) >= 5_000:
                    truncated = True
                    return
                try:
                    x, y, size = float(text_matrix[4]), float(text_matrix[5]), float(font_size)
                    if not all(math.isfinite(value) for value in (x, y, size)):
                        return
                except (IndexError, TypeError, ValueError):
                    return
                regions.append({"text": clean[:4_000], "x": round(x, 3), "y": round(y, 3),
                                "font_size": round(size, 3)})

            if page_number not in ocr_pages:
                try:
                    page.extract_text(visitor_text=collect)
                except Exception:
                    regions = []
            supplementary_text = ""
            if page_number <= len(pdfium_document):
                pdfium_page = pdfium_document[page_number - 1]
                text_page = pdfium_page.get_textpage()
                try:
                    supplementary_text = text_page.get_text_range().strip()
                except Exception:
                    supplementary_text = ""
                finally:
                    text_page.close()
                    pdfium_page.close()
            native_tokens = (
                set(re.findall(r"\w+", native_pages[page_number - 1].casefold()))
                if page_number <= len(native_pages) else set()
            )
            pdfium_tokens = set(re.findall(r"\w+", supplementary_text.casefold()))
            missing_tokens = pdfium_tokens - native_tokens
            supplementary_truncated = False
            if len(missing_tokens) >= 8 and len(missing_tokens) / max(len(pdfium_tokens), 1) >= 0.12:
                # PDFium can recover vectorized table cells omitted by PyPDF.
                supplementary_text = supplementary_text[:20_000]
                supplementary_truncated = len(supplementary_text) >= 20_000
            else:
                supplementary_text = ""
            try:
                width = float(page.mediabox.width)
                height = float(page.mediabox.height)
            except (AttributeError, TypeError, ValueError):
                width = height = None
            layouts.append({
                "method": "ocr" if page_number in ocr_pages else "native_pdf_text",
                "coordinate_system": None if page_number in ocr_pages else "PDF points, origin at bottom-left",
                "page_width": width, "page_height": height,
                "text_regions": regions, "truncated": truncated,
                "table_candidates": _derive_table_candidates(regions),
                "supplementary_text_method": "pdfium_textpage" if supplementary_text else None,
                "supplementary_text": supplementary_text or None,
                "supplementary_text_truncated": supplementary_truncated,
            })
            if progress_callback is not None:
                progress_callback(85 + round(14 * page_number / max(len(reader.pages), 1)))
    finally:
        pdfium_document.close()
    return layouts


async def register_pdf(
    request: Request,
    storage_dir: Path,
    repository: ResearchRepository,
) -> tuple[dict, dict, bool]:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/pdf":
        raise HTTPException(status_code=415, detail="PDF 파일만 등록할 수 있습니다.")

    storage_dir.mkdir(parents=True, exist_ok=True)
    temporary_path = storage_dir / f".{uuid4().hex}.upload"
    digest = hashlib.sha256()
    size = 0
    prefix = bytearray()
    try:
        with temporary_path.open("xb") as output:
            async for chunk in request.stream():
                if not chunk:
                    continue
                size += len(chunk)
                if size > MAX_PDF_BYTES:
                    raise HTTPException(status_code=413, detail="PDF 파일은 32MB 이하여야 합니다.")
                if len(prefix) < 8:
                    prefix.extend(chunk[:8 - len(prefix)])
                digest.update(chunk)
                output.write(chunk)
        if not bytes(prefix).startswith(b"%PDF-"):
            raise HTTPException(status_code=400, detail="PDF 파일 서명을 확인할 수 없습니다.")
        page_count, title = await asyncio.to_thread(_inspect_pdf, temporary_path)
        if page_count < 1:
            raise HTTPException(status_code=400, detail="페이지가 없는 PDF입니다.")
        if page_count > MAX_PDF_PAGES:
            raise HTTPException(status_code=413, detail="PDF는 최대 300페이지까지 등록할 수 있습니다.")

        file_hash = digest.hexdigest()
        storage_ref = f"{file_hash}.pdf"
        destination = storage_dir / storage_ref
        created_destination = False
        if destination.exists():
            temporary_path.unlink(missing_ok=True)
        else:
            os.replace(temporary_path, destination)
            created_destination = True
        try:
            document, job, duplicate = await repository.register_document(
                sha256=file_hash,
                storage_ref=storage_ref,
                page_count=page_count,
                title=title,
            )
        except Exception:
            if created_destination and destination.exists():
                destination.unlink(missing_ok=True)
            raise
        return document, job, duplicate
    finally:
        temporary_path.unlink(missing_ok=True)


async def extract_pdf_job(
    storage_dir: Path, storage_ref: str,
    progress_callback: Callable[[int], None] | None = None,
) -> tuple[list[str], set[int], list[dict]]:
    if Path(storage_ref).name != storage_ref or not storage_ref.endswith(".pdf"):
        raise InvalidPdf("invalid_storage_ref")
    path = storage_dir / storage_ref
    pages, ocr_pages = await asyncio.to_thread(_extract_pdf_pages, path, progress_callback)
    layouts = await asyncio.to_thread(_extract_pdf_layouts, path, ocr_pages, pages, progress_callback)
    return pages, ocr_pages, layouts
