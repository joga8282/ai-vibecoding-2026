from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path

from app.research.documents import InvalidPdf, PdfExtractionPaused, extract_pdf_job, stored_pdf_matches
from app.research.repository import ResearchRepository
from app.research.folder_sources import FolderIngestionWorker
from app.research.semantic_pipeline import SemanticWorker


logger = logging.getLogger(__name__)


class ResearchWorker:
    def __init__(self, repository: ResearchRepository, documents_path: Path) -> None:
        self.repository = repository
        self.documents_path = Path(documents_path)
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None
        self.folder_worker = FolderIngestionWorker(repository, documents_path)
        self.semantic_worker = SemanticWorker(repository)

    @property
    def running(self) -> bool:
        return bool(self._task and not self._task.done())

    def start(self) -> None:
        if not self.running:
            self._stop = asyncio.Event()
            self._task = asyncio.create_task(self._run(), name="research-worker")
            self.folder_worker.start()
            self.semantic_worker.start()

    async def stop(self) -> None:
        await self.semantic_worker.stop()
        await self.folder_worker.stop()
        if not self._task:
            return
        self._stop.set()
        try:
            await asyncio.wait_for(self._task, timeout=5)
        except asyncio.TimeoutError:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    async def _run(self) -> None:
        while not self._stop.is_set():
            job = await self.repository.claim_next_pdf_job()
            if job is None:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                break
            document_id = job["input_ref"]
            try:
                source_path = self.documents_path / job["storage_ref"]
                matches = await asyncio.to_thread(stored_pdf_matches, source_path, job["sha256"])
                if not matches:
                    await self.repository.fail_pdf_job(
                        job["id"], document_id, "pdf_integrity_error"
                    )
                    continue
                loop = asyncio.get_running_loop()

                async def persist_progress(progress):
                    if (await self.repository.extraction_control())["paused"]:
                        raise PdfExtractionPaused()
                    await self.repository.update_job(
                        job["id"], status="running", progress=max(0,min(progress,99)),
                        heartbeat_at=datetime.now(timezone.utc).isoformat(),
                    )

                def report_progress(progress: int) -> None:
                    update = asyncio.run_coroutine_threadsafe(
                        persist_progress(progress),
                        loop,
                    )
                    try:
                        update.result(timeout=15)
                    except PdfExtractionPaused:
                        raise
                    except Exception as exc:
                        logger.warning("Research PDF progress update failed (%s).", type(exc).__name__)

                extracted = await extract_pdf_job(
                    self.documents_path, job["storage_ref"], progress_callback=report_progress,
                )
                pages, ocr_pages = extracted[:2]
                page_layouts = extracted[2] if len(extracted) > 2 else []
                await self.repository.finish_pdf_job(
                    job["id"], document_id, pages, ocr_pages, page_layouts
                )
            except PdfExtractionPaused:
                await self.repository.defer_pdf_job(job["id"], document_id)
            except RuntimeError as exc:
                error_code = "pdf_text_engine_missing" if str(exc) == "PDF_TEXT_ENGINE_MISSING" else "pdf_processing_failed"
                await self.repository.fail_pdf_job(job["id"], document_id, error_code)
            except InvalidPdf:
                await self.repository.fail_pdf_job(job["id"], document_id, "pdf_processing_failed")
            except Exception as exc:
                logger.warning("Research PDF job failed (%s).", type(exc).__name__)
                await self.repository.fail_pdf_job(job["id"], document_id, "pdf_processing_failed")
