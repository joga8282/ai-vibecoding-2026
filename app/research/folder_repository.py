"""Durable folder ingestion metadata, exclusively in the research database."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from uuid import uuid4


def _now():
    return datetime.now(timezone.utc).isoformat()


def initialize_folder_schema(connection):
    connection.execute("CREATE TABLE IF NOT EXISTS research_folder_sources ("
                       "id TEXT PRIMARY KEY, root_path TEXT NOT NULL, recursive INTEGER NOT NULL, "
                       "created_at TEXT NOT NULL, UNIQUE(root_path,recursive))")
    connection.execute("CREATE TABLE IF NOT EXISTS research_folder_batches ("
                       "id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES research_folder_sources(id), "
                       "idempotency_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL, "
                       "scan_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
    connection.execute("CREATE TABLE IF NOT EXISTS research_folder_files ("
                       "id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES research_folder_batches(id), "
                       "relative_path TEXT NOT NULL, signature_json TEXT NOT NULL, status TEXT NOT NULL, "
                       "ready_after REAL NOT NULL, first_seen REAL NOT NULL, attempt INTEGER NOT NULL DEFAULT 0, "
                       "document_id TEXT REFERENCES research_documents(id), error_code TEXT, "
                       "UNIQUE(batch_id,relative_path))")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_folder_files_work ON research_folder_files(status,ready_after)")
    connection.execute("UPDATE research_folder_files SET status='queued' WHERE status='running'")
    connection.execute("UPDATE research_folder_batches SET status='queued' WHERE status='running'")


class FolderRepositoryMixin:
    async def _folder_read(self, sql, parameters=()):
        def read():
            with closing(sqlite3.connect(self.path, timeout=10)) as connection:
                connection.row_factory = sqlite3.Row
                return [dict(x) for x in connection.execute(sql, parameters)]
        return await asyncio.to_thread(read)

    async def register_folder_source(self, root_path: str, recursive: bool):
        def save():
            with closing(sqlite3.connect(self.path, timeout=10)) as connection:
                connection.row_factory = sqlite3.Row
                with connection:
                    connection.execute("INSERT OR IGNORE INTO research_folder_sources VALUES (?,?,?,?)",
                                       (str(uuid4()), root_path, int(recursive), _now()))
                return dict(connection.execute("SELECT * FROM research_folder_sources WHERE root_path=? AND recursive=?",
                                               (root_path, int(recursive))).fetchone())
        return await asyncio.to_thread(save)

    async def get_folder_source(self, source_id):
        rows = await self._folder_read("SELECT * FROM research_folder_sources WHERE id=?", (source_id,))
        return rows[0] if rows else None

    async def list_folder_sources(self):
        return await self._folder_read("SELECT * FROM research_folder_sources ORDER BY created_at DESC LIMIT 100")

    async def get_folder_batch_by_key(self, key):
        rows = await self._folder_read("SELECT id,source_id FROM research_folder_batches WHERE idempotency_key=?", (key,))
        return rows[0] if rows else None

    async def create_folder_batch(self, source_id, key, files, scan_report, stability_seconds=2):
        def create():
            with closing(sqlite3.connect(self.path, timeout=10)) as connection:
                connection.row_factory = sqlite3.Row
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    old = connection.execute("SELECT id,source_id FROM research_folder_batches WHERE idempotency_key=?", (key,)).fetchone()
                    if old:
                        if old["source_id"] != source_id:
                            raise ValueError("folder_idempotency_conflict")
                        return old["id"], True
                    if not connection.execute("SELECT 1 FROM research_folder_sources WHERE id=?", (source_id,)).fetchone():
                        raise ValueError("folder_source_missing")
                    batch_id = str(uuid4())
                    connection.execute("INSERT INTO research_folder_batches VALUES (?,?,?,?,?,?,?)",
                                       (batch_id, source_id, key, "queued" if files else "ingested", json.dumps(scan_report), _now(), _now()))
                    stamp = time.time()
                    connection.executemany("INSERT INTO research_folder_files "
                                           "(id,batch_id,relative_path,signature_json,status,ready_after,first_seen) VALUES (?,?,?,?,?,?,?)",
                                           [(str(uuid4()), batch_id, x["relative_path"], json.dumps(x["signature"]), "queued",
                                             stamp + stability_seconds, stamp) for x in files])
                    return batch_id, False
        return await asyncio.to_thread(create)

    async def list_folder_batches(self):
        return await self._folder_read("SELECT id,source_id,status,created_at,updated_at FROM research_folder_batches ORDER BY created_at DESC LIMIT 50")

    async def get_folder_batch(self, batch_id):
        def read():
            with closing(sqlite3.connect(self.path, timeout=10)) as connection:
                connection.row_factory = sqlite3.Row
                batch = connection.execute("SELECT * FROM research_folder_batches WHERE id=?", (batch_id,)).fetchone()
                if not batch:
                    return None
                files = [dict(x) for x in connection.execute(
                    "SELECT f.id,f.relative_path,f.status,f.attempt,f.document_id,f.error_code, "
                    "d.status AS document_status,j.progress AS extraction_progress,j.error_code AS extraction_error "
                    "FROM research_folder_files f LEFT JOIN research_documents d ON d.id=f.document_id "
                    "LEFT JOIN research_jobs j ON j.id=d.job_id WHERE f.batch_id=? ORDER BY f.relative_path", (batch_id,))]
                result = dict(batch)
                result.pop("idempotency_key")
                result["scan"] = json.loads(result.pop("scan_json"))
                result["ingestion_status"] = result["status"]
                flag = connection.execute("SELECT value FROM research_schema_meta WHERE key='pdf_extraction_paused'").fetchone()
                result["extraction_paused"] = bool(flag and flag[0]=='1')
                counts = Counter(x["status"] for x in files)
                documents = Counter(x["document_status"] for x in files if x["document_id"])
                summary = {k: counts[k] for k in ("queued", "waiting", "running", "registered", "duplicate", "failed", "cancelled")}
                summary.update(total=len(files), extracted=documents["extracted"], needs_review=documents["needs_review"],
                               extraction_failed=documents["failed"] + documents["cancelled"],
                               processing=documents["queued"] + documents["processing"])
                if result["status"] != "cancelled":
                    if counts["queued"] + counts["waiting"] + counts["running"]:
                        result["status"] = "collecting"
                    elif summary["processing"]:
                        result["status"] = "extracting"
                    elif counts["failed"] or summary["extraction_failed"] or result["scan"].get("errors"):
                        result["status"] = "partial" if counts["registered"] + counts["duplicate"] else "failed"
                    elif summary["needs_review"]:
                        result["status"] = "needs_review"
                    else:
                        result["status"] = "completed"
                    if result["extraction_paused"] and result["status"] in {"collecting", "extracting"}:
                        result["status"] = "paused"
                result.update(files=files, summary=summary)
                return result
        return await asyncio.to_thread(read)

    async def claim_folder_file(self):
        def claim():
            with closing(sqlite3.connect(self.path, timeout=10)) as connection:
                connection.row_factory = sqlite3.Row
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    flag = connection.execute("SELECT value FROM research_schema_meta WHERE key='pdf_extraction_paused'").fetchone()
                    if flag and flag[0]=='1':
                        return None
                    row = connection.execute(
                        "SELECT f.*,s.root_path FROM research_folder_files f JOIN research_folder_batches b ON b.id=f.batch_id "
                        "JOIN research_folder_sources s ON s.id=b.source_id WHERE f.status IN ('queued','waiting') "
                        "AND f.ready_after<=? AND b.status IN ('queued','running') ORDER BY f.first_seen,f.relative_path LIMIT 1", (time.time(),)).fetchone()
                    if not row:
                        return None
                    connection.execute("UPDATE research_folder_files SET status='running',attempt=attempt+1 WHERE id=?", (row["id"],))
                    connection.execute("UPDATE research_folder_batches SET status='running',updated_at=? WHERE id=?", (_now(), row["batch_id"]))
                    return dict(row)
        return await asyncio.to_thread(claim)

    async def finish_folder_file(self, file_id, status, document_id=None, error_code=None, signature=None, wait_seconds=2):
        if status not in {"registered", "duplicate", "failed", "waiting"}:
            raise ValueError("Unsupported folder file transition.")
        def finish():
            with closing(sqlite3.connect(self.path, timeout=10)) as connection:
                connection.row_factory = sqlite3.Row
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    row = connection.execute("SELECT * FROM research_folder_files WHERE id=?", (file_id,)).fetchone()
                    if not row or row["status"] != "running":
                        raise ValueError("Folder file is not running.")
                    connection.execute("UPDATE research_folder_files SET status=?,document_id=?,error_code=?,signature_json=?,ready_after=? WHERE id=?",
                                       (status, document_id, error_code, json.dumps(signature) if signature is not None else row["signature_json"],
                                        time.time() + wait_seconds, file_id))
                    pending = connection.execute("SELECT COUNT(*) FROM research_folder_files WHERE batch_id=? AND status IN ('queued','waiting','running')",
                                                 (row["batch_id"],)).fetchone()[0]
                    connection.execute("UPDATE research_folder_batches SET status=?,updated_at=? WHERE id=? AND status!='cancelled'",
                                       ("running" if pending else "ingested", _now(), row["batch_id"]))
        await asyncio.to_thread(finish)

    async def cancel_folder_batch(self, batch_id):
        def cancel():
            with closing(sqlite3.connect(self.path, timeout=10)) as connection:
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    row = connection.execute("SELECT status FROM research_folder_batches WHERE id=?", (batch_id,)).fetchone()
                    if not row:
                        return False
                    if row[0] in {"queued", "running"}:
                        connection.execute("UPDATE research_folder_batches SET status='cancelled',updated_at=? WHERE id=?", (_now(), batch_id))
                        connection.execute("UPDATE research_folder_files SET status='cancelled' WHERE batch_id=? AND status IN ('queued','waiting')", (batch_id,))
                    return True
        return await asyncio.to_thread(cancel)

    async def document_by_hash(self, digest):
        rows = await self._folder_read("SELECT * FROM research_documents WHERE sha256=?", (digest,))
        return rows[0] if rows else None
