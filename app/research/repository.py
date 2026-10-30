from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from app.research.folder_repository import FolderRepositoryMixin, initialize_folder_schema
from app.research.semantic_repository import SemanticRepositoryMixin, initialize_semantic_schema


JobStatus = Literal[
    "queued", "running", "needs_review", "succeeded", "failed", "cancelled"
]
JOB_STATUSES = frozenset({
    "queued", "running", "needs_review", "succeeded", "failed", "cancelled"
})
RESEARCH_APPLICATION_ID = 0x52535243


class IdempotencyConflict(ValueError):
    """Raised when an idempotency key is reused for different job input."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ResearchRepository(SemanticRepositoryMixin, FolderRepositoryMixin):
    """SQLite metadata store kept separate from PAPER/LIVE trading ledgers."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize_sync)

    def _initialize_sync(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            with closing(sqlite3.connect(self.path, timeout=10)) as existing:
                application_id = existing.execute("PRAGMA application_id").fetchone()[0]
            if application_id != RESEARCH_APPLICATION_ID:
                raise RuntimeError(
                    "Research database path already exists and is not marked as a research database."
                )
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            with connection:
                connection.execute(f"PRAGMA application_id = {RESEARCH_APPLICATION_ID}")
                connection.execute("PRAGMA foreign_keys = ON")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_jobs ("
                    "id TEXT PRIMARY KEY, type TEXT NOT NULL, input_ref TEXT, "
                    "idempotency_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL "
                    "CHECK(status IN ('queued','running','needs_review','succeeded','failed','cancelled')), "
                    "progress INTEGER NOT NULL DEFAULT 0 CHECK(progress BETWEEN 0 AND 100), "
                    "attempt INTEGER NOT NULL DEFAULT 0 CHECK(attempt >= 0), "
                    "heartbeat_at TEXT, error_code TEXT, created_at TEXT NOT NULL, "
                    "updated_at TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_research_jobs_status_created "
                    "ON research_jobs(status, created_at DESC)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_documents ("
                    "id TEXT PRIMARY KEY, job_id TEXT NOT NULL UNIQUE REFERENCES research_jobs(id), "
                    "sha256 TEXT NOT NULL UNIQUE, storage_ref TEXT NOT NULL, page_count INTEGER NOT NULL, "
                    "title TEXT, publisher TEXT, published_at TEXT, available_at TEXT, "
                    "ingested_at TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_evidence ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, document_id TEXT NOT NULL "
                    "REFERENCES research_documents(id), page INTEGER NOT NULL, source_text TEXT NOT NULL, "
                    "validation_status TEXT NOT NULL, layout_json TEXT NOT NULL DEFAULT '{}', UNIQUE(document_id, page))"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_evidence_revisions ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, evidence_id INTEGER NOT NULL "
                    "REFERENCES research_evidence(id), version INTEGER NOT NULL, "
                    "validation_status TEXT NOT NULL CHECK(validation_status IN "
                    "('verified','rejected','needs_review')), corrected_text TEXT NOT NULL, "
                    "note TEXT, created_at TEXT NOT NULL, UNIQUE(evidence_id, version))"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_schema_meta ("
                    "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_price_snapshots ("
                    "id TEXT PRIMARY KEY, name TEXT NOT NULL, source_label TEXT NOT NULL, "
                    "rights_note TEXT NOT NULL, sha256 TEXT NOT NULL UNIQUE, "
                    "row_count INTEGER NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_analysis_runs ("
                    "id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL REFERENCES research_price_snapshots(id), "
                    "kind TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE, input_sha256 TEXT NOT NULL, "
                    "parameters_json TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_industry_claims ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, industry_id TEXT NOT NULL, "
                    "evidence_id INTEGER NOT NULL REFERENCES research_evidence(id), "
                    "source_group TEXT NOT NULL, dimension TEXT NOT NULL, score INTEGER NOT NULL "
                    "CHECK(score BETWEEN -2 AND 2), published_at TEXT NOT NULL, available_at TEXT NOT NULL, "
                    "created_at TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_research_industry_claims "
                    "ON research_industry_claims(industry_id, available_at)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_industry_assessments ("
                    "id TEXT PRIMARY KEY, industry_id TEXT NOT NULL, as_of TEXT NOT NULL, "
                    "rubric_version TEXT NOT NULL, input_sha256 TEXT NOT NULL UNIQUE, "
                    "result_json TEXT NOT NULL, created_at TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_company_mappings ("
                    "id TEXT PRIMARY KEY, symbol TEXT NOT NULL, industry_id TEXT NOT NULL, "
                    "as_of TEXT NOT NULL, input_sha256 TEXT NOT NULL UNIQUE, "
                    "decision_json TEXT NOT NULL, created_at TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_universe_snapshots ("
                    "id TEXT PRIMARY KEY, as_of TEXT NOT NULL, rule_version TEXT NOT NULL, "
                    "input_sha256 TEXT NOT NULL UNIQUE, result_json TEXT NOT NULL, created_at TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_document_metadata_revisions ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, document_id TEXT NOT NULL "
                    "REFERENCES research_documents(id), version INTEGER NOT NULL, publisher TEXT NOT NULL, "
                    "published_at TEXT NOT NULL, available_at TEXT NOT NULL, created_at TEXT NOT NULL, "
                    "UNIQUE(document_id,version))"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_paper_observations ("
                    "id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL REFERENCES research_price_snapshots(id), "
                    "as_of TEXT NOT NULL, method TEXT NOT NULL, input_sha256 TEXT NOT NULL UNIQUE, "
                    "result_json TEXT NOT NULL, created_at TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_paper_observation_outcomes ("
                    "id TEXT PRIMARY KEY, observation_id TEXT NOT NULL "
                    "REFERENCES research_paper_observations(id), horizon INTEGER NOT NULL, "
                    "input_sha256 TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL, "
                    "UNIQUE(observation_id,horizon))"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_model_experiments ("
                    "id TEXT PRIMARY KEY, name TEXT NOT NULL, task TEXT NOT NULL, "
                    "dataset_ids_json TEXT NOT NULL, variants_json TEXT NOT NULL, "
                    "parameters_json TEXT NOT NULL, gates_json TEXT NOT NULL, assessment_hashes_json TEXT NOT NULL DEFAULT '{}', "
                    "input_sha256 TEXT NOT NULL UNIQUE, status TEXT NOT NULL "
                    "CHECK(status IN ('registered','in_progress','passed','failed')), "
                    "evaluation_json TEXT, created_at TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_model_experiment_runs ("
                    "experiment_id TEXT NOT NULL REFERENCES research_model_experiments(id), "
                    "dataset_id TEXT NOT NULL REFERENCES research_price_snapshots(id), "
                    "variant TEXT NOT NULL, run_id TEXT NOT NULL UNIQUE REFERENCES research_analysis_runs(id), "
                    "created_at TEXT NOT NULL, PRIMARY KEY(experiment_id,dataset_id,variant))"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_model_reviews ("
                    "run_id TEXT PRIMARY KEY REFERENCES research_analysis_runs(id), "
                    "experiment_id TEXT NOT NULL REFERENCES research_model_experiments(id), "
                    "review_status TEXT NOT NULL CHECK(review_status IN ('approved','rejected')), "
                    "reviewer TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_active_models ("
                    "model_slot TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES research_analysis_runs(id), "
                    "activated_at TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS research_model_events ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL "
                    "REFERENCES research_analysis_runs(id), action TEXT NOT NULL, actor TEXT NOT NULL, "
                    "note TEXT NOT NULL, details_json TEXT NOT NULL, created_at TEXT NOT NULL)"
                )
                initialize_folder_schema(connection)
                initialize_semantic_schema(connection)
                connection.execute(
                    "INSERT OR IGNORE INTO research_schema_meta(key,value) VALUES('pdf_extraction_paused','0')"
                )
                connection.execute(
                    "INSERT INTO research_schema_meta(key, value) VALUES('schema_version', '13') "
                    "ON CONFLICT(key) DO UPDATE SET value='13'"
                )
                evidence_columns = {row[1] for row in connection.execute("PRAGMA table_info(research_evidence)")}
                if "layout_json" not in evidence_columns:
                    connection.execute("ALTER TABLE research_evidence ADD COLUMN layout_json TEXT NOT NULL DEFAULT '{}'")
                model_columns = {row[1] for row in connection.execute("PRAGMA table_info(research_model_experiments)")}
                if "assessment_hashes_json" not in model_columns:
                    connection.execute("ALTER TABLE research_model_experiments ADD COLUMN assessment_hashes_json TEXT NOT NULL DEFAULT '{}'")
                document_columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(research_documents)")
                }
                if "job_id" not in document_columns:
                    connection.execute("ALTER TABLE research_documents ADD COLUMN job_id TEXT")
                if "page_count" not in document_columns:
                    connection.execute(
                        "ALTER TABLE research_documents ADD COLUMN page_count INTEGER NOT NULL DEFAULT 0"
                    )
                connection.execute(
                    "UPDATE research_jobs SET status='queued', updated_at=? "
                    "WHERE type='pdf_extract' AND status='running'", (_now(),)
                )
                connection.execute(
                    "UPDATE research_documents SET status='queued' WHERE status='processing'"
                )

    async def register_document(
        self,
        *,
        sha256: str,
        storage_ref: str,
        page_count: int,
        title: str | None,
    ) -> tuple[dict[str, Any], dict[str, Any], bool]:
        return await asyncio.to_thread(
            self._register_document_sync, sha256, storage_ref, page_count, title
        )

    def _register_document_sync(self, sha256, storage_ref, page_count, title):
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                existing = connection.execute(
                    "SELECT * FROM research_documents WHERE sha256 = ?", (sha256,)
                ).fetchone()
                if existing:
                    document = dict(existing)
                    job_row = connection.execute(
                        "SELECT * FROM research_jobs WHERE id = ?", (document["job_id"],)
                    ).fetchone()
                    return document, dict(job_row), True
                document_id = str(uuid4())
                job_id = str(uuid4())
                connection.execute(
                    "INSERT INTO research_jobs "
                    "(id, type, input_ref, idempotency_key, status, created_at, updated_at) "
                    "VALUES (?, 'pdf_extract', ?, ?, 'queued', ?, ?)",
                    (job_id, document_id, f"document:{sha256}", now, now),
                )
                connection.execute(
                    "INSERT INTO research_documents "
                    "(id, job_id, sha256, storage_ref, page_count, title, ingested_at, status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
                    (document_id, job_id, sha256, storage_ref, page_count, title, now, now),
                )
                document = dict(connection.execute(
                    "SELECT * FROM research_documents WHERE id = ?", (document_id,)
                ).fetchone())
                job = dict(connection.execute(
                    "SELECT * FROM research_jobs WHERE id = ?", (job_id,)
                ).fetchone())
        return document, job, False

    async def list_documents(self, limit: int = 50) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_documents_sync, limit)

    def _list_documents_sync(self, limit):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT d.id, d.job_id, d.sha256, d.page_count, d.title, d.publisher, "
                "d.published_at, d.available_at, d.ingested_at, d.status, d.created_at, "
                "j.progress AS job_progress, j.heartbeat_at, j.error_code AS job_error_code "
                "FROM research_documents d JOIN research_jobs j ON j.id=d.job_id "
                "ORDER BY d.created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    async def get_document(self, document_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_document_sync, document_id)

    def _get_document_sync(self, document_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT id, job_id, sha256, storage_ref, page_count, title, publisher, published_at, available_at, "
                "ingested_at, status, created_at FROM research_documents WHERE id = ?",
                (document_id,),
            ).fetchone()
        return dict(row) if row else None

    async def get_evidence(self, document_id: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._get_evidence_sync, document_id)

    def _get_evidence_sync(self, document_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT e.id, e.page, e.source_text, e.validation_status, e.layout_json, "
                "d.publisher, d.published_at, d.available_at, "
                "COALESCE(r.corrected_text, e.source_text) AS current_text, "
                "COALESCE(r.validation_status, 'pending') AS review_status, "
                "r.note AS review_note, COALESCE(r.version, 0) AS review_version, "
                "r.created_at AS reviewed_at FROM research_evidence e "
                "JOIN research_documents d ON d.id = e.document_id "
                "LEFT JOIN research_evidence_revisions r ON r.evidence_id = e.id "
                "AND r.version = (SELECT MAX(r2.version) FROM research_evidence_revisions r2 "
                "WHERE r2.evidence_id = e.id) "
                "WHERE e.document_id = ? ORDER BY e.page", (document_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    async def get_evidence_history(self, evidence_id: int) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._get_evidence_history_sync, evidence_id)

    async def get_evidence_item(self, evidence_id: int) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_evidence_item_sync, evidence_id)

    def _get_evidence_history_sync(self, evidence_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT version, validation_status, corrected_text, note, created_at "
                "FROM research_evidence_revisions WHERE evidence_id = ? ORDER BY version",
                (evidence_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    async def update_evidence_review(
        self,
        evidence_id: int,
        *,
        validation_status: str,
        corrected_text: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._update_evidence_review_sync,
            evidence_id,
            validation_status,
            corrected_text,
            note,
        )

    def _update_evidence_review_sync(self, evidence_id, validation_status, corrected_text, note):
        if validation_status not in {"verified", "rejected", "needs_review"}:
            raise ValueError("Unsupported evidence review status.")
        if corrected_text is not None and len(corrected_text) > 200_000:
            raise ValueError("Corrected evidence text must be 200,000 characters or fewer.")
        if note is not None and len(note) > 2_000:
            raise ValueError("Review note must be 2,000 characters or fewer.")

        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                evidence = connection.execute(
                    "SELECT source_text FROM research_evidence WHERE id = ?", (evidence_id,)
                ).fetchone()
                if evidence is None:
                    return None
                latest = connection.execute(
                    "SELECT version, corrected_text FROM research_evidence_revisions "
                    "WHERE evidence_id = ? ORDER BY version DESC LIMIT 1", (evidence_id,)
                ).fetchone()
                current_text = corrected_text
                if current_text is None:
                    current_text = latest["corrected_text"] if latest else evidence["source_text"]
                if validation_status == "verified" and not current_text.strip():
                    raise ValueError("Blank evidence cannot be marked verified.")
                version = (latest["version"] if latest else 0) + 1
                connection.execute(
                    "INSERT INTO research_evidence_revisions "
                    "(evidence_id, version, validation_status, corrected_text, note, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (evidence_id, version, validation_status, current_text, note, _now()),
                )
        return self._get_evidence_item_sync(evidence_id)

    def _get_evidence_item_sync(self, evidence_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT e.id, e.document_id, e.page, e.source_text, e.validation_status, e.layout_json, "
                "d.publisher, d.published_at, d.available_at, "
                "COALESCE(r.corrected_text, e.source_text) AS current_text, "
                "COALESCE(r.validation_status, 'pending') AS review_status, "
                "r.note AS review_note, COALESCE(r.version, 0) AS review_version, "
                "r.created_at AS reviewed_at FROM research_evidence e "
                "JOIN research_documents d ON d.id = e.document_id "
                "LEFT JOIN research_evidence_revisions r ON r.evidence_id = e.id "
                "AND r.version = (SELECT MAX(r2.version) FROM research_evidence_revisions r2 "
                "WHERE r2.evidence_id = e.id) WHERE e.id = ?", (evidence_id,),
            ).fetchone()
        return dict(row) if row else None

    async def claim_next_pdf_job(self) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._claim_next_pdf_job_sync)

    def _claim_next_pdf_job_sync(self):
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                flag = connection.execute("SELECT value FROM research_schema_meta WHERE key='pdf_extraction_paused'").fetchone()
                if flag and flag[0] == '1':
                    return None
                row = connection.execute(
                    "SELECT j.id, j.input_ref, d.storage_ref, d.sha256 FROM research_jobs j "
                    "JOIN research_documents d ON d.id = j.input_ref "
                    "WHERE j.type = 'pdf_extract' AND j.status = 'queued' "
                    "ORDER BY j.created_at LIMIT 1"
                ).fetchone()
                if not row:
                    return None
                connection.execute(
                    "UPDATE research_jobs SET status='running', attempt=attempt+1, "
                    "heartbeat_at=?, updated_at=? WHERE id=? AND status='queued'",
                    (now, now, row["id"]),
                )
                connection.execute(
                    "UPDATE research_documents SET status='processing' WHERE id=?",
                    (row["input_ref"],),
                )
        return dict(row)

    async def finish_pdf_job(
        self,
        job_id: str,
        document_id: str,
        pages: list[str],
        ocr_pages: set[int] | None = None,
        page_layouts: list[dict[str, Any]] | None = None,
    ) -> None:
        await asyncio.to_thread(
            self._finish_pdf_job_sync, job_id, document_id, pages, ocr_pages or set(), page_layouts or []
        )

    def _finish_pdf_job_sync(self, job_id, document_id, pages, ocr_pages, page_layouts):
        has_missing_text = not pages or any(not text.strip() for text in pages)
        needs_review = has_missing_text or bool(ocr_pages)
        status = "needs_review" if needs_review else "succeeded"
        error_code = (
            "ocr_required" if has_missing_text else "ocr_review" if ocr_pages else None
        )
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                current = connection.execute(
                    "SELECT j.status FROM research_jobs j JOIN research_documents d ON d.job_id=j.id "
                    "WHERE j.id=? AND d.id=?", (job_id, document_id),
                ).fetchone()
                if current is None or current[0] not in {'queued','running'}:
                    return
                flag = connection.execute("SELECT value FROM research_schema_meta WHERE key='pdf_extraction_paused'").fetchone()
                if flag and flag[0] == '1':
                    connection.execute("UPDATE research_jobs SET status='queued',progress=0,error_code='extraction_paused',updated_at=? WHERE id=?", (now, job_id))
                    connection.execute("UPDATE research_documents SET status='queued' WHERE id=?", (document_id,))
                    return
                connection.executemany(
                    "INSERT OR IGNORE INTO research_evidence "
                    "(document_id, page, source_text, validation_status, layout_json) VALUES (?, ?, ?, ?, ?)",
                    [
                        (
                            document_id,
                            index + 1,
                            text,
                            "ocr_required" if not text.strip()
                            else "ocr_extracted" if index + 1 in ocr_pages
                            else "extracted",
                            json.dumps(page_layouts[index], ensure_ascii=False, separators=(",", ":"))
                            if index < len(page_layouts) else "{}",
                        )
                     for index, text in enumerate(pages)],
                )
                connection.execute(
                    "UPDATE research_documents SET status=? WHERE id=?",
                    ("needs_review" if needs_review else "extracted", document_id),
                )
                connection.execute(
                    "UPDATE research_jobs SET status=?, progress=100, error_code=?, "
                    "heartbeat_at=?, updated_at=? WHERE id=?",
                    (status, error_code, now, now, job_id),
                )

    async def fail_pdf_job(self, job_id: str, document_id: str, error_code: str) -> None:
        await asyncio.to_thread(self._fail_pdf_job_sync, job_id, document_id, error_code)

    def _fail_pdf_job_sync(self, job_id, document_id, error_code):
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            with connection:
                connection.execute(
                    "UPDATE research_documents SET status='failed' WHERE id=?", (document_id,)
                )
                connection.execute(
                    "UPDATE research_jobs SET status='failed', error_code=?, "
                    "heartbeat_at=?, updated_at=? WHERE id=?",
                    (error_code, now, now, job_id),
                )

    async def create_job(
        self, job_type: str, idempotency_key: str, input_ref: str | None = None
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._create_job_sync, job_type, idempotency_key, input_ref
        )

    def _create_job_sync(
        self, job_type: str, idempotency_key: str, input_ref: str | None
    ) -> dict[str, Any]:
        now = _now()
        job_id = str(uuid4())
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO research_jobs "
                    "(id, type, input_ref, idempotency_key, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, 'queued', ?, ?)",
                    (job_id, job_type, input_ref, idempotency_key, now, now),
                )
                row = connection.execute(
                    "SELECT * FROM research_jobs WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
        if row is None:
            raise RuntimeError("Research job could not be persisted.")
        if row["type"] != job_type or row["input_ref"] != input_ref:
            raise IdempotencyConflict("Idempotency key was already used for different input.")
        return dict(row)

    async def retry_failed_pdf_job(self, job_id: str, idempotency_key: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._retry_failed_pdf_job_sync, job_id, idempotency_key
        )

    async def cancel_queued_pdf_job(self, job_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._cancel_queued_pdf_job_sync, job_id)

    def _cancel_queued_pdf_job_sync(self, job_id):
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT j.*, d.job_id AS current_job_id FROM research_jobs j "
                    "JOIN research_documents d ON d.id=j.input_ref "
                    "WHERE j.id=? AND j.type='pdf_extract'", (job_id,)
                ).fetchone()
                if row is None:
                    return None
                if row["current_job_id"] != job_id:
                    raise ValueError("Only the current PDF extraction job can be cancelled.")
                if row["status"] == "cancelled":
                    return dict(row)
                if row["status"] != "queued":
                    raise ValueError("Only queued PDF extraction jobs can be cancelled safely.")
                connection.execute(
                    "UPDATE research_jobs SET status='cancelled',error_code='cancelled_by_user', "
                    "heartbeat_at=?,updated_at=? WHERE id=? AND status='queued'",
                    (now, now, job_id),
                )
                connection.execute(
                    "UPDATE research_documents SET status='cancelled' WHERE id=? AND job_id=?",
                    (row["input_ref"], job_id),
                )
                updated = connection.execute(
                    "SELECT * FROM research_jobs WHERE id=?", (job_id,)
                ).fetchone()
        return dict(updated)

    def _retry_failed_pdf_job_sync(self, job_id, idempotency_key):
        if not idempotency_key or len(idempotency_key) > 160:
            raise ValueError("A valid retry idempotency key is required.")
        now = _now()
        new_job_id = str(uuid4())
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    "SELECT * FROM research_jobs WHERE idempotency_key=?", (idempotency_key,)
                ).fetchone()
                if existing:
                    old = connection.execute(
                        "SELECT input_ref FROM research_jobs WHERE id=?", (job_id,)
                    ).fetchone()
                    if old is None or existing["type"] != "pdf_extract" or existing["input_ref"] != old["input_ref"]:
                        raise IdempotencyConflict("Retry idempotency key was already used for different input.")
                    return dict(existing)
                old = connection.execute(
                    "SELECT j.*, d.id AS document_id, d.job_id AS current_job_id "
                    "FROM research_jobs j JOIN research_documents d ON d.id=j.input_ref "
                    "WHERE j.id=? AND j.type='pdf_extract'", (job_id,)
                ).fetchone()
                if old is None:
                    return None
                if old["status"] not in {"failed", "cancelled"} or old["current_job_id"] != job_id:
                    raise ValueError("Only the current failed or cancelled PDF extraction job can be retried.")
                connection.execute(
                    "INSERT INTO research_jobs (id,type,input_ref,idempotency_key,status,created_at,updated_at) "
                    "VALUES (?,'pdf_extract',?,?,'queued',?,?)",
                    (new_job_id, old["document_id"], idempotency_key, now, now),
                )
                connection.execute(
                    "UPDATE research_documents SET job_id=?,status='queued' WHERE id=? AND job_id=?",
                    (new_job_id, old["document_id"], job_id),
                )
                row = connection.execute("SELECT * FROM research_jobs WHERE id=?", (new_job_id,)).fetchone()
        return dict(row)

    async def get_job(self, job_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_job_sync, job_id)

    def _get_job_sync(self, job_id: str) -> dict[str, Any] | None:
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM research_jobs WHERE id = ?", (job_id,)
            ).fetchone()
        return dict(row) if row else None

    async def extraction_control(self, paused: bool | None = None) -> dict:
        def control():
            with closing(sqlite3.connect(self.path, timeout=10)) as connection:
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    if paused is not None:
                        connection.execute("INSERT INTO research_schema_meta(key,value) VALUES('pdf_extraction_paused',?) "
                                           "ON CONFLICT(key) DO UPDATE SET value=excluded.value", ('1' if paused else '0',))
                    value = connection.execute("SELECT value FROM research_schema_meta WHERE key='pdf_extraction_paused'").fetchone()
                    counts = dict(connection.execute("SELECT status,COUNT(*) FROM research_jobs WHERE type='pdf_extract' "
                                                     "AND status IN ('queued','running') GROUP BY status").fetchall())
                return {"paused":bool(value and value[0]=='1'),"queued":counts.get('queued',0),"running":counts.get('running',0)}
        return await asyncio.to_thread(control)

    async def defer_pdf_job(self, job_id: str, document_id: str) -> None:
        def defer():
            with closing(sqlite3.connect(self.path, timeout=10)) as connection:
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    changed = connection.execute(
                        "UPDATE research_jobs SET status='queued',progress=0,error_code='extraction_paused',updated_at=? "
                        "WHERE id=? AND status='running' AND EXISTS (SELECT 1 FROM research_documents WHERE id=? AND job_id=?)",
                        (_now(),job_id,document_id,job_id),
                    ).rowcount
                    if changed:
                        connection.execute("UPDATE research_documents SET status='queued' WHERE id=? AND job_id=?", (document_id,job_id))
        await asyncio.to_thread(defer)

    async def update_job(
        self,
        job_id: str,
        *,
        status: JobStatus,
        progress: int,
        attempt: int | None = None,
        error_code: str | None = None,
        heartbeat_at: str | None = None,
    ) -> bool:
        if status not in JOB_STATUSES:
            raise ValueError("Unsupported research job status.")
        if not 0 <= progress <= 100:
            raise ValueError("Job progress must be between 0 and 100.")
        return await asyncio.to_thread(
            self._update_job_sync, job_id, status, progress, attempt,
            error_code, heartbeat_at,
        )

    def _update_job_sync(
        self,
        job_id: str,
        status: str,
        progress: int,
        attempt: int | None,
        error_code: str | None,
        heartbeat_at: str | None,
    ) -> bool:
        assignments = ["status = ?", "progress = ?", "error_code = ?", "updated_at = ?"]
        values: list[Any] = [status, progress, error_code, _now()]
        if attempt is not None:
            assignments.append("attempt = ?")
            values.append(attempt)
        if heartbeat_at is not None:
            assignments.append("heartbeat_at = ?")
            values.append(heartbeat_at)
        values.append(job_id)
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            with connection:
                cursor = connection.execute(
                    f"UPDATE research_jobs SET {', '.join(assignments)} WHERE id = ? AND status != 'cancelled'",
                    values,
                )
        return cursor.rowcount == 1

    async def register_price_snapshot(
        self, *, name: str, source_label: str, rights_note: str,
        sha256: str, payload_json: str, row_count: int,
    ) -> tuple[dict[str, Any], bool]:
        return await asyncio.to_thread(
            self._register_price_snapshot_sync, name, source_label, rights_note,
            sha256, payload_json, row_count,
        )

    def _register_price_snapshot_sync(self, name, source_label, rights_note, sha256, payload_json, row_count):
        dataset_id = str(uuid4())
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO research_price_snapshots "
                    "(id, name, source_label, rights_note, sha256, row_count, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (dataset_id, name, source_label, rights_note, sha256, row_count, payload_json, now),
                )
                row = connection.execute(
                    "SELECT id, name, source_label, rights_note, sha256, row_count, created_at "
                    "FROM research_price_snapshots WHERE sha256=?", (sha256,),
                ).fetchone()
                inserted = row["id"] == dataset_id
        return dict(row), not inserted

    async def list_price_snapshots(self, limit: int = 100) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_price_snapshots_sync, limit)

    def _list_price_snapshots_sync(self, limit):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT id, name, source_label, rights_note, sha256, row_count, created_at "
                "FROM research_price_snapshots ORDER BY created_at DESC LIMIT ?", (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    async def get_price_snapshot(self, dataset_id: str, *, include_payload: bool = False) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_price_snapshot_sync, dataset_id, include_payload)

    def _get_price_snapshot_sync(self, dataset_id, include_payload):
        columns = "id, name, source_label, rights_note, sha256, row_count, created_at"
        if include_payload:
            columns += ", payload_json"
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                f"SELECT {columns} FROM research_price_snapshots WHERE id=?", (dataset_id,),
            ).fetchone()
        return dict(row) if row else None

    async def register_analysis_run(
        self, *, dataset_id: str, kind: str, idempotency_key: str,
        input_sha256: str, parameters_json: str, result_json: str,
        required_active_model: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        return await asyncio.to_thread(
            self._register_analysis_run_sync, dataset_id, kind, idempotency_key,
            input_sha256, parameters_json, result_json, required_active_model,
        )

    def _register_analysis_run_sync(self, dataset_id, kind, idempotency_key, input_sha256, parameters_json, result_json, required_active_model=None):
        run_id = str(uuid4())
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                if required_active_model is not None and not connection.execute(
                    "SELECT 1 FROM research_active_models WHERE run_id=?", (required_active_model,),
                ).fetchone():
                    raise IdempotencyConflict("Research model was deactivated before its prediction could be saved.")
                parameters = json.loads(parameters_json)
                experiment_id = parameters.get("experiment_id")
                reservations = connection.execute("SELECT id,dataset_ids_json,variants_json,status FROM research_model_experiments").fetchall()
                matching_reservation = None
                for reservation in reservations:
                    if dataset_id not in json.loads(reservation["dataset_ids_json"]):
                        continue
                    if experiment_id == reservation["id"]:
                        variant = parameters.get("experiment_variant")
                        if reservation["status"] in {"passed", "failed"} or variant not in json.loads(reservation["variants_json"]):
                            raise IdempotencyConflict("Pre-registered experiment is terminal or does not allow this variant.")
                        matching_reservation = reservation["id"]
                    else:
                        raise IdempotencyConflict("Price snapshot is reserved by a pre-registered model experiment.")
                if experiment_id and matching_reservation is None:
                    raise IdempotencyConflict("Model candidate does not match its registered dataset reservation.")
                connection.execute(
                    "INSERT OR IGNORE INTO research_analysis_runs "
                    "(id, dataset_id, kind, idempotency_key, input_sha256, parameters_json, result_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (run_id, dataset_id, kind, idempotency_key, input_sha256, parameters_json, result_json, now),
                )
                row = connection.execute(
                    "SELECT * FROM research_analysis_runs WHERE idempotency_key=?", (idempotency_key,),
                ).fetchone()
                if row is None:
                    raise RuntimeError("Analysis run could not be persisted.")
                if row["dataset_id"] != dataset_id or row["kind"] != kind or row["input_sha256"] != input_sha256:
                    raise IdempotencyConflict("Idempotency key was already used for different analysis input.")
                if matching_reservation:
                    slot = (matching_reservation, dataset_id, parameters["experiment_variant"])
                    prior = connection.execute(
                        "SELECT run_id FROM research_model_experiment_runs WHERE experiment_id=? AND dataset_id=? AND variant=?", slot
                    ).fetchone()
                    if prior and prior["run_id"] != row["id"]:
                        raise IdempotencyConflict("This experiment slot already has an immutable result.")
                    connection.execute(
                        "INSERT OR IGNORE INTO research_model_experiment_runs(experiment_id,dataset_id,variant,run_id,created_at) VALUES(?,?,?,?,?)",
                        (*slot, row["id"], _now()),
                    )
        return dict(row), row["id"] != run_id

    async def list_analysis_runs(self, limit: int = 100) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_analysis_runs_sync, limit)

    def _list_analysis_runs_sync(self, limit):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT id, dataset_id, kind, idempotency_key, input_sha256, parameters_json, created_at "
                "FROM research_analysis_runs ORDER BY created_at DESC LIMIT ?", (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    async def get_analysis_run(self, run_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_analysis_run_sync, run_id)

    def _get_analysis_run_sync(self, run_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM research_analysis_runs WHERE id=?", (run_id,),
            ).fetchone()
        return dict(row) if row else None

    async def register_model_experiment(
        self, *, name: str, task: str, dataset_ids_json: str, variants_json: str,
        parameters_json: str, gates_json: str, input_sha256: str, assessment_hashes_json: str = "{}",
    ) -> tuple[dict[str, Any], bool]:
        return await asyncio.to_thread(
            self._register_model_experiment_sync, name, task, dataset_ids_json,
            variants_json, parameters_json, gates_json, assessment_hashes_json, input_sha256,
        )

    def _register_model_experiment_sync(
        self, name, task, dataset_ids_json, variants_json, parameters_json,
        gates_json, assessment_hashes_json, input_sha256,
    ):
        experiment_id, now = str(uuid4()), _now()
        dataset_ids = json.loads(dataset_ids_json)
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    "SELECT * FROM research_model_experiments WHERE input_sha256=?", (input_sha256,)
                ).fetchone()
                if existing:
                    return dict(existing), True
                for prior in connection.execute("SELECT dataset_ids_json FROM research_model_experiments").fetchall():
                    if set(dataset_ids).intersection(json.loads(prior["dataset_ids_json"])):
                        raise ValueError("A price snapshot already belongs to a pre-registered experiment and cannot be re-gated.")
                for dataset_id in dataset_ids:
                    if not connection.execute(
                        "SELECT 1 FROM research_price_snapshots WHERE id=?", (dataset_id,)
                    ).fetchone():
                        raise ValueError("Experiment references an unknown price snapshot.")
                    prior_runs = connection.execute(
                        "SELECT COUNT(*) FROM research_analysis_runs WHERE dataset_id=?",
                        (dataset_id,),
                    ).fetchone()[0]
                    if prior_runs:
                        raise ValueError(
                            "Pre-registration requires untouched price snapshots with no prior analysis runs."
                        )
                connection.execute(
                    "INSERT OR IGNORE INTO research_model_experiments "
                    "(id,name,task,dataset_ids_json,variants_json,parameters_json,gates_json,assessment_hashes_json,input_sha256,status,created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,'registered',?)",
                    (experiment_id, name, task, dataset_ids_json, variants_json,
                     parameters_json, gates_json, assessment_hashes_json, input_sha256, now),
                )
                row = connection.execute(
                    "SELECT * FROM research_model_experiments WHERE input_sha256=?", (input_sha256,)
                ).fetchone()
        return dict(row), row["id"] != experiment_id

    async def get_model_experiment(self, experiment_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_model_experiment_sync, experiment_id)

    def _get_model_experiment_sync(self, experiment_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM research_model_experiments WHERE id=?", (experiment_id,)
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["runs"] = self._list_model_experiment_runs_sync(experiment_id)
        return result

    async def list_model_experiments(self, limit: int = 50) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_model_experiments_sync, limit)

    def _list_model_experiments_sync(self, limit):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT id,name,task,dataset_ids_json,variants_json,input_sha256,status,created_at "
                "FROM research_model_experiments ORDER BY created_at DESC LIMIT ?", (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    async def record_model_experiment_run(
        self, *, experiment_id: str, dataset_id: str, variant: str, run_id: str,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._record_model_experiment_run_sync, experiment_id, dataset_id, variant, run_id
        )

    def _record_model_experiment_run_sync(self, experiment_id, dataset_id, variant, run_id):
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                experiment = connection.execute(
                    "SELECT * FROM research_model_experiments WHERE id=?", (experiment_id,)
                ).fetchone()
                run = connection.execute(
                    "SELECT dataset_id,kind FROM research_analysis_runs WHERE id=?", (run_id,)
                ).fetchone()
                if experiment is None or run is None:
                    raise ValueError("Experiment or candidate run does not exist.")
                if experiment["status"] in {"passed", "failed"}:
                    raise ValueError("Completed experiment results are immutable.")
                if dataset_id not in json.loads(experiment["dataset_ids_json"]):
                    raise ValueError("Dataset is not included in the pre-registered experiment.")
                if variant not in json.loads(experiment["variants_json"]):
                    raise ValueError("Variant is not included in the pre-registered experiment.")
                if run["dataset_id"] != dataset_id or not run["kind"].startswith("model_candidate_"):
                    raise ValueError("Only a matching model candidate run can be attached.")
                previous = connection.execute(
                    "SELECT run_id FROM research_model_experiment_runs WHERE experiment_id=? AND dataset_id=? AND variant=?",
                    (experiment_id, dataset_id, variant),
                ).fetchone()
                if previous and previous["run_id"] != run_id:
                    raise ValueError("Each experiment variant can be evaluated only once per snapshot.")
                connection.execute(
                    "INSERT OR IGNORE INTO research_model_experiment_runs "
                    "(experiment_id,dataset_id,variant,run_id,created_at) VALUES (?,?,?,?,?)",
                    (experiment_id, dataset_id, variant, run_id, now),
                )
                connection.execute(
                    "UPDATE research_model_experiments SET status='in_progress' WHERE id=?",
                    (experiment_id,),
                )
        return self._get_model_experiment_sync(experiment_id)

    async def list_model_experiment_runs(self, experiment_id: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_model_experiment_runs_sync, experiment_id)

    def _list_model_experiment_runs_sync(self, experiment_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT e.experiment_id,e.dataset_id,e.variant,e.run_id,e.created_at,"
                "r.result_json,r.input_sha256,r.kind FROM research_model_experiment_runs e "
                "JOIN research_analysis_runs r ON r.id=e.run_id "
                "WHERE e.experiment_id=? ORDER BY e.dataset_id,e.variant", (experiment_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    async def finish_model_experiment(
        self, experiment_id: str, *, status: str, evaluation_json: str,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._finish_model_experiment_sync, experiment_id, status, evaluation_json
        )

    def _finish_model_experiment_sync(self, experiment_id, status, evaluation_json):
        if status not in {"passed", "failed"}:
            raise ValueError("Invalid terminal experiment status.")
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT status,evaluation_json FROM research_model_experiments WHERE id=?",
                    (experiment_id,),
                ).fetchone()
                if row is None:
                    return None
                if row["status"] in {"passed", "failed"}:
                    if row["evaluation_json"] != evaluation_json:
                        raise ValueError("Completed experiment results are immutable.")
                else:
                    connection.execute(
                        "UPDATE research_model_experiments SET status=?,evaluation_json=? WHERE id=?",
                        (status, evaluation_json, experiment_id),
                    )
        return self._get_model_experiment_sync(experiment_id)

    async def review_model_candidate(
        self, *, run_id: str, experiment_id: str, reviewer: str,
        note: str, evidence_json: str,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._review_model_candidate_sync, run_id, experiment_id, reviewer, note, evidence_json
        )

    def _review_model_candidate_sync(self, run_id, experiment_id, reviewer, note, evidence_json):
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                experiment = connection.execute(
                    "SELECT status FROM research_model_experiments WHERE id=?", (experiment_id,)
                ).fetchone()
                linked = connection.execute(
                    "SELECT 1 FROM research_model_experiment_runs WHERE experiment_id=? AND run_id=?",
                    (experiment_id, run_id),
                ).fetchone()
                if experiment is None or experiment["status"] != "passed" or not linked:
                    raise ValueError("Candidate requires a passing, matching pre-registered experiment.")
                old = connection.execute(
                    "SELECT review_status,reviewer,note FROM research_model_reviews WHERE run_id=?",
                    (run_id,),
                ).fetchone()
                if old:
                    if old["review_status"] != "approved":
                        raise ValueError("A rejected candidate cannot be approved later; create a new experiment.")
                    return dict(old)
                connection.execute(
                    "INSERT INTO research_model_reviews "
                    "(run_id,experiment_id,review_status,reviewer,note,created_at) VALUES (?,?, 'approved',?,?,?)",
                    (run_id, experiment_id, reviewer, note, now),
                )
                connection.execute(
                    "INSERT INTO research_model_events(run_id,action,actor,note,details_json,created_at) "
                    "VALUES (?,'review_approved',?,?,?,?)",
                    (run_id, reviewer, note, evidence_json, now),
                )
        return {"run_id": run_id, "experiment_id": experiment_id, "review_status": "approved", "reviewer": reviewer, "note": note}

    async def activate_model_candidate(
        self, run_id: str, *, actor: str, note: str, restore: bool = False,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._activate_model_candidate_sync, run_id, actor, note, restore
        )

    def _activate_model_candidate_sync(self, run_id, actor, note, restore):
        now = _now()
        action = "restored" if restore else "activated"
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                run = connection.execute(
                    "SELECT id,result_json,kind FROM research_analysis_runs WHERE id=?", (run_id,)
                ).fetchone()
                review = connection.execute(
                    "SELECT review_status,experiment_id FROM research_model_reviews WHERE run_id=?", (run_id,)
                ).fetchone()
                if run is None or not run["kind"].startswith("model_candidate_"):
                    raise ValueError("Model candidate does not exist.")
                if review is None or review["review_status"] != "approved":
                    raise ValueError("Candidate must pass the independent review gate first.")
                experiment = connection.execute(
                    "SELECT status FROM research_model_experiments WHERE id=?", (review["experiment_id"],)
                ).fetchone()
                if experiment is None or experiment["status"] != "passed":
                    raise ValueError("Candidate experiment has not passed its pre-registered gates.")
                if restore:
                    history = connection.execute(
                        "SELECT 1 FROM research_model_events WHERE run_id=? AND action IN ('activated','restored')",
                        (run_id,),
                    ).fetchone()
                    if history is None:
                        raise ValueError("Only a previously active model can be restored.")
                result = json.loads(run["result_json"])
                slot = result.get("model_version")
                if not slot or result.get("status") != "candidate_only":
                    raise ValueError("Candidate artifact is invalid.")
                old = connection.execute(
                    "SELECT run_id FROM research_active_models WHERE model_slot=?", (slot,)
                ).fetchone()
                if old and old["run_id"] == run_id:
                    return {"model_slot": slot, "run_id": run_id, "previous_run_id": run_id, "action": action}
                connection.execute(
                    "INSERT INTO research_active_models(model_slot,run_id,activated_at) VALUES(?,?,?) "
                    "ON CONFLICT(model_slot) DO UPDATE SET run_id=excluded.run_id,activated_at=excluded.activated_at",
                    (slot, run_id, now),
                )
                connection.execute(
                    "INSERT INTO research_model_events(run_id,action,actor,note,details_json,created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (run_id, action, actor, note, json.dumps({
                        "model_slot": slot, "previous_run_id": old["run_id"] if old else None,
                    }, sort_keys=True), now),
                )
        return {"model_slot": slot, "run_id": run_id, "previous_run_id": old["run_id"] if old else None, "action": action}

    async def list_registered_models(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_registered_models_sync)

    def _list_registered_models_sync(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT r.id AS run_id,r.dataset_id,r.kind,r.input_sha256,r.created_at,"
                "json_extract(r.result_json,'$.model_version') AS model_version,"
                "json_extract(r.result_json,'$.feature_names') AS feature_names,"
                "v.review_status,v.experiment_id,a.model_slot IS NOT NULL AS active "
                "FROM research_analysis_runs r "
                "LEFT JOIN research_model_reviews v ON v.run_id=r.id "
                "LEFT JOIN research_active_models a ON a.run_id=r.id "
                "WHERE r.kind LIKE 'model_candidate_%' ORDER BY r.created_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    async def get_registered_model(self, run_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_registered_model_sync, run_id)

    def _get_registered_model_sync(self, run_id):
        run = self._get_analysis_run_sync(run_id)
        if run is None or not run["kind"].startswith("model_candidate_"):
            return None
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            review = connection.execute(
                "SELECT * FROM research_model_reviews WHERE run_id=?", (run_id,)
            ).fetchone()
            active = connection.execute(
                "SELECT model_slot,activated_at FROM research_active_models WHERE run_id=?", (run_id,)
            ).fetchone()
            events = connection.execute(
                "SELECT action,actor,note,details_json,created_at FROM research_model_events "
                "WHERE run_id=? ORDER BY id", (run_id,),
            ).fetchall()
        return {"run": run, "review": dict(review) if review else None,
                "active": dict(active) if active else None, "events": [dict(row) for row in events]}

    async def model_is_active(self, run_id: str) -> bool:
        return await asyncio.to_thread(self._model_is_active_sync, run_id)

    def _model_is_active_sync(self, run_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            return connection.execute(
                "SELECT 1 FROM research_active_models WHERE run_id=?", (run_id,)
            ).fetchone() is not None

    async def update_document_metadata(
        self, document_id: str, *, publisher: str, published_at: str, available_at: str,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._update_document_metadata_sync, document_id, publisher, published_at, available_at
        )

    def _update_document_metadata_sync(self, document_id, publisher, published_at, available_at):
        try:
            published = datetime.fromisoformat(published_at)
            available = datetime.fromisoformat(available_at)
        except ValueError as exc:
            raise ValueError("Document timestamps must be ISO 8601 values.") from exc
        if published.tzinfo is None or available.tzinfo is None:
            raise ValueError("Document timestamps must include a timezone.")
        if available < published:
            raise ValueError("available_at cannot precede published_at.")
        if not publisher.strip() or len(publisher) > 200:
            raise ValueError("publisher is required and must be 200 characters or fewer.")
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                cursor = connection.execute(
                    "UPDATE research_documents SET publisher=?, published_at=?, available_at=? WHERE id=?",
                    (publisher.strip(), published.isoformat(), available.isoformat(), document_id),
                )
                if cursor.rowcount != 1:
                    return None
                version = connection.execute(
                    "SELECT COALESCE(MAX(version),0)+1 FROM research_document_metadata_revisions WHERE document_id=?",
                    (document_id,),
                ).fetchone()[0]
                connection.execute(
                    "INSERT INTO research_document_metadata_revisions "
                    "(document_id,version,publisher,published_at,available_at,created_at) VALUES (?,?,?,?,?,?)",
                    (document_id, version, publisher.strip(), published.isoformat(), available.isoformat(), _now()),
                )
        return self._get_document_sync(document_id)

    async def get_document_metadata_history(self, document_id: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._get_document_metadata_history_sync, document_id)

    def _get_document_metadata_history_sync(self, document_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT version,publisher,published_at,available_at,created_at "
                "FROM research_document_metadata_revisions WHERE document_id=? ORDER BY version",
                (document_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    async def create_industry_claim(
        self, *, industry_id: str, evidence_id: int, source_group: str,
        dimension: str, score: int,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._create_industry_claim_sync, industry_id, evidence_id,
            source_group, dimension, score,
        )

    def _create_industry_claim_sync(self, industry_id, evidence_id, source_group, dimension, score):
        if not industry_id.strip() or len(industry_id) > 100:
            raise ValueError("industry_id is required and must be 100 characters or fewer.")
        if not source_group.strip() or len(source_group) > 200:
            raise ValueError("source_group is required and must be 200 characters or fewer.")
        if dimension not in {"long_term_demand", "profit_conversion", "supply_competition_risk", "entry_barriers", "policy_dependence", "outlook_revision"}:
            raise ValueError("Unsupported industry dimension.")
        if isinstance(score, bool) or score not in {-2, -1, 0, 1, 2}:
            raise ValueError("Industry score must be an integer from -2 to 2.")
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                evidence = connection.execute(
                    "SELECT d.published_at, d.available_at, "
                    "COALESCE(r.validation_status, 'pending') AS review_status "
                    "FROM research_evidence e JOIN research_documents d ON d.id=e.document_id "
                    "LEFT JOIN research_evidence_revisions r ON r.evidence_id=e.id AND r.version=("
                    "SELECT MAX(r2.version) FROM research_evidence_revisions r2 WHERE r2.evidence_id=e.id) "
                    "WHERE e.id=?", (evidence_id,),
                ).fetchone()
                if evidence is None:
                    raise ValueError("Evidence page was not found.")
                if evidence["review_status"] != "verified":
                    raise ValueError("Industry claims require verified evidence.")
                if not evidence["published_at"] or not evidence["available_at"]:
                    raise ValueError("Set the document publication and availability timestamps before scoring.")
                cursor = connection.execute(
                    "INSERT INTO research_industry_claims "
                    "(industry_id,evidence_id,source_group,dimension,score,published_at,available_at,created_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (industry_id.strip(), evidence_id, source_group.strip(), dimension, score,
                     evidence["published_at"], evidence["available_at"], now),
                )
                claim_id = cursor.lastrowid
        return {"id": claim_id, "industry_id": industry_id.strip(), "evidence_id": evidence_id,
                "source_group": source_group.strip(), "dimension": dimension, "score": score,
                "published_at": evidence["published_at"], "available_at": evidence["available_at"],
                "created_at": now}

    async def list_industry_claims(self, industry_id: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_industry_claims_sync, industry_id)

    def _list_industry_claims_sync(self, industry_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT c.id, c.industry_id, c.evidence_id, c.source_group, c.dimension, c.score, "
                "c.published_at, c.available_at, c.created_at, "
                "COALESCE(r.validation_status, 'pending') AS validation_status "
                "FROM research_industry_claims c JOIN research_evidence e ON e.id=c.evidence_id "
                "LEFT JOIN research_evidence_revisions r ON r.evidence_id=e.id AND r.version=("
                "SELECT MAX(r2.version) FROM research_evidence_revisions r2 WHERE r2.evidence_id=e.id) "
                "WHERE c.industry_id=? ORDER BY c.created_at, c.id", (industry_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    async def save_industry_assessment(
        self, *, industry_id: str, as_of: str, rubric_version: str,
        input_sha256: str, result_json: str,
    ) -> tuple[dict[str, Any], bool]:
        return await asyncio.to_thread(
            self._save_industry_assessment_sync, industry_id, as_of, rubric_version,
            input_sha256, result_json,
        )

    def _save_industry_assessment_sync(self, industry_id, as_of, rubric_version, input_sha256, result_json):
        assessment_id = str(uuid4())
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO research_industry_assessments "
                    "(id, industry_id, as_of, rubric_version, input_sha256, result_json, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (assessment_id, industry_id, as_of, rubric_version, input_sha256, result_json, now),
                )
                row = connection.execute(
                    "SELECT * FROM research_industry_assessments WHERE input_sha256=?", (input_sha256,),
                ).fetchone()
        return dict(row), row["id"] != assessment_id

    async def list_industry_assessments(self, industry_id: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_industry_assessments_sync, industry_id)

    def _list_industry_assessments_sync(self, industry_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT id, industry_id, as_of, rubric_version, input_sha256, created_at "
                "FROM research_industry_assessments WHERE industry_id=? ORDER BY created_at DESC", (industry_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    async def get_industry_assessment(self, assessment_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_industry_assessment_sync, assessment_id)

    def _get_industry_assessment_sync(self, assessment_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM research_industry_assessments WHERE id=?", (assessment_id,),
            ).fetchone()
        return dict(row) if row else None

    async def save_company_mapping(
        self, *, symbol: str, industry_id: str, as_of: str,
        input_sha256: str, decision_json: str,
    ) -> tuple[dict[str, Any], bool]:
        return await asyncio.to_thread(
            self._save_company_mapping_sync, symbol, industry_id, as_of, input_sha256, decision_json
        )

    def _save_company_mapping_sync(self, symbol, industry_id, as_of, input_sha256, decision_json):
        mapping_id = str(uuid4())
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO research_company_mappings "
                    "(id,symbol,industry_id,as_of,input_sha256,decision_json,created_at) VALUES (?,?,?,?,?,?,?)",
                    (mapping_id, symbol, industry_id, as_of, input_sha256, decision_json, now),
                )
                row = connection.execute(
                    "SELECT * FROM research_company_mappings WHERE input_sha256=?", (input_sha256,),
                ).fetchone()
        return dict(row), row["id"] != mapping_id

    async def get_company_mapping(self, mapping_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_company_mapping_sync, mapping_id)

    def _get_company_mapping_sync(self, mapping_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM research_company_mappings WHERE id=?", (mapping_id,),
            ).fetchone()
        return dict(row) if row else None

    async def list_company_mappings(self, *, symbol: str | None = None) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_company_mappings_sync, symbol)

    def _list_company_mappings_sync(self, symbol):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            if symbol:
                rows = connection.execute(
                    "SELECT * FROM research_company_mappings WHERE symbol=? ORDER BY created_at DESC", (symbol,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM research_company_mappings ORDER BY created_at DESC LIMIT 500"
                ).fetchall()
        return [dict(row) for row in rows]

    async def save_universe_snapshot(
        self, *, as_of: str, rule_version: str,
        input_sha256: str, result_json: str,
    ) -> tuple[dict[str, Any], bool]:
        return await asyncio.to_thread(
            self._save_universe_snapshot_sync, as_of, rule_version, input_sha256, result_json
        )

    def _save_universe_snapshot_sync(self, as_of, rule_version, input_sha256, result_json):
        snapshot_id = str(uuid4())
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO research_universe_snapshots "
                    "(id,as_of,rule_version,input_sha256,result_json,created_at) VALUES (?,?,?,?,?,?)",
                    (snapshot_id, as_of, rule_version, input_sha256, result_json, now),
                )
                row = connection.execute(
                    "SELECT * FROM research_universe_snapshots WHERE input_sha256=?", (input_sha256,),
                ).fetchone()
        return dict(row), row["id"] != snapshot_id

    async def list_universe_snapshots(self, limit: int = 100) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_universe_snapshots_sync, limit)

    def _list_universe_snapshots_sync(self, limit):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT id,as_of,rule_version,input_sha256,created_at "
                "FROM research_universe_snapshots ORDER BY created_at DESC LIMIT ?", (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    async def get_universe_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_universe_snapshot_sync, snapshot_id)

    def _get_universe_snapshot_sync(self, snapshot_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM research_universe_snapshots WHERE id=?", (snapshot_id,),
            ).fetchone()
        return dict(row) if row else None

    async def save_paper_observation(
        self, *, dataset_id: str, as_of: str, method: str,
        input_sha256: str, result_json: str, required_active_model: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        return await asyncio.to_thread(
            self._save_paper_observation_sync, dataset_id, as_of, method, input_sha256, result_json,
            required_active_model,
        )

    def _save_paper_observation_sync(self, dataset_id, as_of, method, input_sha256, result_json, required_active_model=None):
        observation_id = str(uuid4())
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                if required_active_model is not None and not connection.execute(
                    "SELECT 1 FROM research_active_models WHERE run_id=?", (required_active_model,),
                ).fetchone():
                    raise ValueError("Research model was deactivated before its PAPER observation could be saved.")
                reserved = connection.execute("SELECT dataset_ids_json FROM research_model_experiments").fetchall()
                if any(dataset_id in json.loads(item["dataset_ids_json"]) for item in reserved):
                    raise ValueError("Price snapshot is reserved by a pre-registered model experiment.")
                connection.execute(
                    "INSERT OR IGNORE INTO research_paper_observations "
                    "(id,dataset_id,as_of,method,input_sha256,result_json,created_at) VALUES (?,?,?,?,?,?,?)",
                    (observation_id, dataset_id, as_of, method, input_sha256, result_json, now),
                )
                row = connection.execute(
                    "SELECT * FROM research_paper_observations WHERE input_sha256=?", (input_sha256,),
                ).fetchone()
        return dict(row), row["id"] != observation_id

    async def get_paper_observation(self, observation_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_paper_observation_sync, observation_id)

    def _get_paper_observation_sync(self, observation_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM research_paper_observations WHERE id=?", (observation_id,),
            ).fetchone()
        return dict(row) if row else None

    async def list_paper_observations(self, limit: int = 100) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_paper_observations_sync, limit)

    def _list_paper_observations_sync(self, limit):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT id,dataset_id,as_of,method,input_sha256,created_at "
                "FROM research_paper_observations ORDER BY created_at DESC LIMIT ?", (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    async def save_paper_outcome(
        self, *, observation_id: str, horizon: int,
        input_sha256: str, result_json: str,
    ) -> tuple[dict[str, Any], bool]:
        return await asyncio.to_thread(
            self._save_paper_outcome_sync, observation_id, horizon, input_sha256, result_json
        )

    def _save_paper_outcome_sync(self, observation_id, horizon, input_sha256, result_json):
        outcome_id = str(uuid4())
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO research_paper_observation_outcomes "
                    "(id,observation_id,horizon,input_sha256,result_json,created_at) VALUES (?,?,?,?,?,?)",
                    (outcome_id, observation_id, horizon, input_sha256, result_json, now),
                )
                row = connection.execute(
                    "SELECT * FROM research_paper_observation_outcomes WHERE observation_id=? AND horizon=?",
                    (observation_id, horizon),
                ).fetchone()
                if row is None:
                    raise RuntimeError("PAPER observation outcome could not be saved.")
                if row["input_sha256"] != input_sha256:
                    raise IdempotencyConflict("An outcome for this observation horizon is already recorded.")
        return dict(row), row["id"] != outcome_id

    async def list_paper_outcomes(self, observation_id: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_paper_outcomes_sync, observation_id)

    def _list_paper_outcomes_sync(self, observation_id):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT * FROM research_paper_observation_outcomes WHERE observation_id=? ORDER BY horizon",
                (observation_id,),
            ).fetchall()
        return [dict(row) for row in rows]
