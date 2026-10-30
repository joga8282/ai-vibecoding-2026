"""Local-model settings, run control and source-linked report access."""
from __future__ import annotations
import asyncio
import json
from typing import Literal
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from app.research.folder_api import _context
from app.research.semantic_models import SemanticSettings
from app.research.semantic_provider import LocalSemanticProvider, SemanticProviderError, settings_fingerprint
from app.research.semantic_report import render_report_html, render_report_csv

router=APIRouter()


class SemanticRunRequest(BaseModel):
    idempotency_key: str = Field(min_length=8,max_length=160)


class SemanticControlRequest(BaseModel):
    action: Literal['pause','resume']


@router.get('/semantic/models')
async def local_models(request: Request):
    _context(request)
    try:
        return {"available":True,"models":await asyncio.to_thread(LocalSemanticProvider().models),"external_transmission":False}
    except SemanticProviderError as exc:
        return {"available":False,"models":[],"error_code":str(exc),"external_transmission":False}


@router.get('/semantic/settings')
async def get_settings(request: Request):
    repository,_=_context(request)
    saved=await repository.semantic_settings()
    return {"settings":saved or SemanticSettings().model_dump(),"configured":saved is not None,"control":await repository.semantic_control()}


@router.post('/semantic/settings')
async def save_settings(payload: SemanticSettings,request: Request):
    repository,_=_context(request,mutation=True)
    try:
        selected=await asyncio.to_thread(LocalSemanticProvider().verify,payload)
    except SemanticProviderError as exc:
        raise HTTPException(status_code=409,detail=str(exc)) from exc
    value=payload.model_copy(update={"model_digest":selected['digest']}).model_dump()
    return {"settings":await repository.semantic_settings(value),"configured":True}


@router.get('/semantic/control')
async def get_control(request: Request):
    repository,_=_context(request)
    return await repository.semantic_control()


@router.post('/semantic/control')
async def set_control(payload: SemanticControlRequest,request: Request):
    repository,_=_context(request,mutation=True)
    return await repository.semantic_control(paused=payload.action=='pause')


@router.post('/folder-batches/{batch_id}/analyze',status_code=202)
async def start_analysis(batch_id: str,payload: SemanticRunRequest,request: Request):
    repository,_=_context(request,mutation=True)
    if await repository.get_folder_batch(batch_id) is None:
        raise HTTPException(status_code=404,detail='폴더 작업을 찾을 수 없습니다.')
    config=SemanticSettings.model_validate(await repository.semantic_settings() or {})
    try:
        selected=await asyncio.to_thread(LocalSemanticProvider().verify,config)
        config=config.model_copy(update={"model_digest":selected['digest']}).model_dump()
        run_id,duplicate=await repository.create_semantic_run(batch_id,payload.idempotency_key,config,settings_fingerprint(config))
    except SemanticProviderError as exc:
        raise HTTPException(status_code=409,detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409,detail=str(exc)) from exc
    return {"run":await repository.get_semantic_run(run_id,include_results=False),"duplicate":duplicate}


@router.get('/folder-batches/{batch_id}/analysis-runs')
async def list_runs(batch_id: str,request: Request):
    repository,_=_context(request)
    return {"items":await repository.list_semantic_runs(batch_id)}


@router.get('/semantic-runs/{run_id}')
async def get_run(run_id: str,request: Request):
    repository,_=_context(request)
    result=await repository.get_semantic_run(run_id,include_results=False)
    if result is None:
        raise HTTPException(status_code=404,detail='자동 분석 실행을 찾을 수 없습니다.')
    return {"run":result}


@router.get('/semantic-runs/{run_id}/report.{format}')
async def get_report(run_id: str,format: Literal['html','json','csv'],request: Request):
    repository,_=_context(request)
    run=await repository.get_semantic_run(run_id)
    if run is None:
        raise HTTPException(status_code=404,detail='자동 분석 실행을 찾을 수 없습니다.')
    if run['report'] is None:
        raise HTTPException(status_code=409,detail='보고서가 아직 준비되지 않았습니다.')
    headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'}
    if format=='html':
        content=await asyncio.to_thread(render_report_html,run['report'])
        media='text/html'
        headers['Content-Security-Policy']="default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
    elif format=='csv':
        content=await asyncio.to_thread(render_report_csv,run['report'])
        media='text/csv'
    else:
        content=await asyncio.to_thread(json.dumps,run['report'],ensure_ascii=False,indent=2)
        media='application/json'
    if format!='html':
        headers['Content-Disposition']=f'attachment; filename="research-report-{run_id}.{format}"'
    return Response(content=content,media_type=media,headers=headers)
