"""Local research automation stage-one contract and stage-two ingestion routes."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.dashboard_auth import is_local_dashboard_request
from app.research.analyzer_provider import AnalyzerInput, LocalRulesAnalyzer, analyzer_contract
from app.research.folder_sources import FolderSourceError, scan_folder, validate_root

router = APIRouter()


class FolderSourceRequest(BaseModel):
    path: str = Field(min_length=1, max_length=2048)
    recursive: bool = True


class FolderScanRequest(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=160)


class ExtractionControlRequest(BaseModel):
    action: Literal["pause", "resume"]


def _context(request, mutation=False):
    if not is_local_dashboard_request(request, require_origin=mutation):
        raise HTTPException(status_code=403, detail="연구 API는 localhost에서만 사용할 수 있습니다.")
    repository = getattr(request.app.state, "research_repository", None)
    settings = getattr(request.app.state, "settings", None)
    if repository is None or settings is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    return repository, Path(settings.research_documents_path)


@router.get("/automation/contract")
async def get_automation_contract(request: Request):
    repository, _ = _context(request)
    result=analyzer_contract()
    settings=await repository.semantic_settings()
    result["semantic_provider"]="ollama_local" if settings else "not_configured"
    result["automatic_scoring"]=bool(settings and settings.get("enabled"))
    return result


@router.get("/extraction-control")
async def get_extraction_control(request: Request):
    repository, _ = _context(request)
    return await repository.extraction_control()


@router.post("/extraction-control")
async def set_extraction_control(payload: ExtractionControlRequest, request: Request):
    repository, _ = _context(request, mutation=True)
    return await repository.extraction_control(paused=payload.action == "pause")


@router.post("/automation/preview")
async def preview_local_analysis(payload: AnalyzerInput, request: Request):
    _context(request, mutation=True)
    result = await asyncio.to_thread(LocalRulesAnalyzer().analyze, payload)
    return result.model_dump()


@router.post("/folder-sources", status_code=201)
async def register_folder_source(payload: FolderSourceRequest, request: Request):
    repository, storage = _context(request, mutation=True)
    try:
        root = await asyncio.to_thread(validate_root, payload.path.strip(), storage)
    except FolderSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"source": await repository.register_folder_source(str(root), payload.recursive)}


@router.get("/folder-sources")
async def list_folder_sources(request: Request):
    repository, _ = _context(request)
    return {"items": await repository.list_folder_sources()}


@router.post("/folder-sources/{source_id}/scan", status_code=202)
async def collect_folder(source_id: str, payload: FolderScanRequest, request: Request):
    repository, storage = _context(request, mutation=True)
    source = await repository.get_folder_source(source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="등록된 폴더를 찾을 수 없습니다.")
    existing = await repository.get_folder_batch_by_key(payload.idempotency_key)
    if existing:
        if existing["source_id"] != source_id:
            raise HTTPException(status_code=409, detail="같은 요청 키가 다른 폴더에 사용됐습니다.")
        return {"batch": await repository.get_folder_batch(existing["id"]), "duplicate": True}
    try:
        files, report = await asyncio.to_thread(scan_folder, Path(source["root_path"]), bool(source["recursive"]), storage)
        batch_id, duplicate = await repository.create_folder_batch(source_id, payload.idempotency_key, files, report)
    except FolderSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    from app.research.semantic_pipeline import schedule_batch_analysis
    await schedule_batch_analysis(repository,batch_id)
    return {"batch": await repository.get_folder_batch(batch_id), "duplicate": duplicate}


@router.get("/folder-batches")
async def list_folder_batches(request: Request):
    repository, _ = _context(request)
    items = []
    for ref in await repository.list_folder_batches():
        batch = await repository.get_folder_batch(ref["id"])
        items.append({k: batch[k] for k in ("id", "source_id", "status", "summary", "created_at", "updated_at")})
    return {"items": items}


@router.get("/folder-batches/{batch_id}")
async def get_folder_batch(batch_id: str, request: Request):
    repository, _ = _context(request)
    batch = await repository.get_folder_batch(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="폴더 작업을 찾을 수 없습니다.")
    return {"batch": batch}


@router.post("/folder-batches/{batch_id}/cancel")
async def cancel_folder_batch(batch_id: str, request: Request):
    repository, _ = _context(request, mutation=True)
    if not await repository.cancel_folder_batch(batch_id):
        raise HTTPException(status_code=404, detail="폴더 작업을 찾을 수 없습니다.")
    return {"batch": await repository.get_folder_batch(batch_id)}
