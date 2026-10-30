"""Folder extraction -> local semantic analysis -> source checks -> frozen report."""
from __future__ import annotations
import asyncio
import hashlib
import json
import logging

from app.research.semantic_models import SemanticSettings
from app.research.semantic_provider import LocalSemanticProvider, SemanticProviderError, settings_fingerprint
from app.research.semantic_report import build_report
from app.research.semantic_validation import chunk_key, make_chunks, validate_output

logger=logging.getLogger(__name__)


def evidence_fingerprint(document,evidence):
    return hashlib.sha256(json.dumps({"document":document,"evidence":evidence},sort_keys=True,ensure_ascii=False).encode()).hexdigest()


async def schedule_batch_analysis(repository,batch_id,key=None):
    saved=await repository.semantic_settings()
    if not saved or not saved.get("enabled"):
        return None
    fingerprint=settings_fingerprint(saved)
    return await repository.create_semantic_run(batch_id,key or "auto:"+batch_id,saved,fingerprint)


class SemanticPaused(Exception):
    pass


class SemanticWorker:
    def __init__(self,repository,provider=None):
        self.repository=repository
        self.provider=provider or LocalSemanticProvider()
        self._task=None
        self._stop=asyncio.Event()

    def start(self):
        if self._task is None or self._task.done():
            self._stop=asyncio.Event()
            self._task=asyncio.create_task(self._run(),name="research-semantic-worker")

    async def stop(self):
        self._stop.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task,timeout=5)
            except asyncio.TimeoutError:
                pass
            self._task=None

    async def _run(self):
        while not self._stop.is_set():
            try:
                if not (await self.repository.semantic_control())["paused"]:
                    for batch in await self.repository.unscheduled_semantic_batches():
                        await schedule_batch_analysis(self.repository,batch["id"])
                    await self.process_one()
                    await self.finalize_ready()
            except Exception as exc:
                logger.warning("Research semantic worker failed (%s).",type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop.wait(),timeout=0.5)
            except asyncio.TimeoutError:
                pass

    async def process_one(self):
        job=await self.repository.claim_semantic_file()
        if job is None:
            return False
        run_id,file_id=job["run_id"],job["file_id"]
        try:
            config=SemanticSettings.model_validate(json.loads(job["config_json"]))
            await asyncio.to_thread(self.provider.verify,config)
            document=await self.repository.get_document(job["document_id"])
            evidence=await self.repository.get_evidence(job["document_id"])
            fingerprint=evidence_fingerprint(document,evidence)
            chunks,quality=await asyncio.to_thread(make_chunks,document,evidence,config.chunk_chars)
            if not chunks:
                raise ValueError("document_has_no_usable_text")
            result={"document_id":document["id"],"source_sha256":document["sha256"],"input_hash":fingerprint,
                    "metadata":{k:document.get(k) for k in ("title","publisher","published_at","available_at")},
                    "quality":quality,"accepted":{k:[] for k in ("metadata","companies","numbers","claims")},
                    "rejected":[],"chunk_errors":[],"cached_chunks":0,"total_chunks":len(chunks)}
            successful=0
            for index,chunk in enumerate(chunks):
                if self._stop.is_set() or (await self.repository.semantic_control())["paused"]:
                    raise SemanticPaused()
                key=chunk_key(chunk,job["config_hash"])
                raw=await self.repository.semantic_cached_output(key)
                if raw is not None:
                    result["cached_chunks"]+=1
                else:
                    for attempt in range(2):
                        try:
                            raw=await self.provider.analyze_async(chunk["text"],config)
                            # Validate the complete schema before caching; individual rejected facts remain traceable.
                            checked=validate_output(raw,chunk)
                            await self.repository.semantic_cached_output(key,raw)
                            break
                        except SemanticProviderError as exc:
                            if str(exc) in {"local_model_unavailable","local_model_missing","local_model_digest_changed"}:
                                raise
                            if attempt:
                                result["chunk_errors"].append({"index":index,"page":chunk["page"],"code":str(exc)})
                if raw is not None:
                    checked=validate_output(raw,chunk)
                    for kind,items in checked["accepted"].items():
                        result["accepted"][kind].extend(items)
                    result["rejected"].extend(checked["rejected"])
                    successful+=1
                await self.repository.semantic_progress(run_id,file_id,index+1,len(chunks),fingerprint)
            if not successful:
                raise ValueError("all_document_chunks_failed")
            current=await self.repository.get_document(document["id"])
            current_evidence=await self.repository.get_evidence(document["id"])
            if evidence_fingerprint(current,current_evidence)!=fingerprint:
                raise ValueError("evidence_changed_during_analysis")
            result["partial"]=bool(result["chunk_errors"] or result["rejected"] or quality["empty_pages"] or quality["rejected_pages"])
            await self.repository.finish_semantic_file(run_id,file_id,"partial" if result["partial"] else "completed",result=result)
        except SemanticPaused:
            await self.repository.finish_semantic_file(run_id,file_id,"waiting",error="analysis_paused")
        except SemanticProviderError as exc:
            await self.repository.finish_semantic_file(run_id,file_id,"waiting",error=str(exc),wait_model=True)
        except Exception as exc:
            code=str(exc) if isinstance(exc,ValueError) and str(exc) in {"document_has_no_usable_text","document_chunk_limit_exceeded","all_document_chunks_failed","evidence_changed_during_analysis"} else "document_analysis_failed"
            await self.repository.finish_semantic_file(run_id,file_id,"failed",error=code)
        return True

    async def finalize_ready(self):
        for row in await self.repository.semantic_runs_to_finalize():
            run=await self.repository.get_semantic_run(row["id"])
            report=await asyncio.to_thread(build_report,run)
            status="completed"
            if report["summary"]["failed_files"] or report["summary"]["partial_documents"] or report["summary"]["rejected_items"]:
                status="partial" if report["summary"]["analyzed_documents"] else "failed"
            await self.repository.save_semantic_report(run["id"],report,status)
