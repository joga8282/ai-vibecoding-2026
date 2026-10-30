from __future__ import annotations

import asyncio
import hashlib
import math
from pathlib import Path
import json
import re
from dataclasses import asdict
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.dashboard_auth import is_local_dashboard_request
from app.research.documents import (
    InvalidPdf, ocr_is_available, register_pdf, render_pdf_page_preview, stored_pdf_matches,
)
from app.research.repository import IdempotencyConflict
from app.research.folder_api import router as folder_router
from app.research.semantic_api import router as semantic_router
from app.research import industry as industry_module
from app.research import company_mapping as company_mapping_module
from app.research import universe as universe_module
from app.research import timeseries as timeseries_module
from app.research import model_candidate as model_candidate_module
from app.research.industry import IndustryClaim, assess_industry
from app.research.company_mapping import CompanyMapping, MappingEvidence, MappingDecision, evaluate_company_mapping
from app.research.universe import CandidateCheck, build_universe_snapshot, UniverseLimitExceeded
from app.research.model_candidate import CandidateDataInsufficient, train_candidate
from app.research.timeseries import (
    FinancialObservation, IndustryScoreObservation, PriceBar, build_forward_labels, build_point_in_time_features,
    build_recovery_labels, run_long_only_backtest, validate_bars,
    validate_financial_observations,
)


router = APIRouter(prefix="/api/research", tags=["research"])
router.include_router(folder_router)
router.include_router(semantic_router)


class EvidenceReviewRequest(BaseModel):
    validation_status: Literal["verified", "rejected", "needs_review"]
    corrected_text: str | None = Field(default=None, max_length=200_000)
    note: str | None = Field(default=None, max_length=2_000)


class PriceBarInput(BaseModel):
    symbol: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    industry_id: str = Field(min_length=1, max_length=100)
    day: date
    close: float = Field(gt=0, allow_inf_nan=False)
    adjusted_close: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    available_at: date
    suspended: bool = False
    delisted: bool = False
    volume: int | None = Field(default=None, ge=0)
    limit_up: bool = False
    limit_down: bool = False
    dividend_per_share: float = Field(default=0, ge=0, allow_inf_nan=False)
    open: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    high: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    low: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    is_benchmark: bool = False


class FinancialObservationInput(BaseModel):
    symbol: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    period_end: date
    available_at: date
    net_income: float = Field(allow_inf_nan=False)
    operating_cash_flow: float = Field(allow_inf_nan=False)
    debt_to_equity: float = Field(ge=0, allow_inf_nan=False)
    price_to_earnings: float = Field(gt=0, allow_inf_nan=False)


class PriceSnapshotRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    source_label: str = Field(min_length=1, max_length=120)
    rights_confirmed: Literal[True]
    rights_note: str = Field(min_length=10, max_length=1_000)
    bars: list[PriceBarInput] = Field(min_length=3, max_length=50_000)
    financials: list[FinancialObservationInput] = Field(default_factory=list, max_length=50_000)


class FeatureRunRequest(BaseModel):
    dataset_id: str = Field(min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=8, max_length=160)
    as_of: date
    lookback: int = Field(default=60, ge=2, le=500)


class BacktestRunRequest(BaseModel):
    dataset_id: str = Field(min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=8, max_length=160)
    initial_cash: float = Field(default=1_000_000, gt=0, allow_inf_nan=False)
    lookback: int = Field(default=20, ge=2, le=500)
    hold_days: int = Field(default=5, ge=1, le=250)
    top_k: int = Field(default=1, ge=1, le=100)
    fee_rate: float = Field(default=0.0015, ge=0, lt=1, allow_inf_nan=False)
    slippage_rate: float = Field(default=0.0005, ge=0, lt=1, allow_inf_nan=False)
    strategy: Literal["leader", "industry_equal", "market_index", "laggard_gap", "laggard_quality"] = "leader"
    max_financial_age_days: int = Field(default=550, ge=1, le=3_650)
    max_debt_to_equity: float = Field(default=2.0, ge=0, le=100, allow_inf_nan=False)
    max_price_to_earnings: float = Field(default=50.0, gt=0, le=10_000, allow_inf_nan=False)
    execution_model: Literal["cost_only", "volume_limited"] = "cost_only"
    max_volume_participation: float = Field(default=0.01, gt=0, le=1, allow_inf_nan=False)
    sell_tax_rate: float = Field(default=0.0, ge=0, lt=1, allow_inf_nan=False)
    entry_delay_sessions: int = Field(default=1, ge=1, le=10)


class RecoveryLabelsRequest(BaseModel):
    dataset_id: str = Field(min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=8, max_length=160)
    lookback: int = Field(default=60, ge=2, le=500)
    horizon: int = Field(default=60, ge=1, le=252)
    leaders_per_industry: int = Field(default=1, ge=1, le=20)
    fee_rate: float = Field(default=0.0015, ge=0, lt=1, allow_inf_nan=False)
    slippage_rate: float = Field(default=0.0005, ge=0, lt=1, allow_inf_nan=False)


class DocumentMetadataRequest(BaseModel):
    publisher: str = Field(min_length=1, max_length=200)
    published_at: datetime
    available_at: datetime


class IndustryClaimRequest(BaseModel):
    industry_id: str = Field(min_length=1, max_length=100)
    evidence_id: int = Field(gt=0)
    source_group: str = Field(min_length=1, max_length=200)
    dimension: Literal[
        "long_term_demand", "profit_conversion", "supply_competition_risk",
        "entry_barriers", "policy_dependence", "outlook_revision",
    ]
    score: int = Field(ge=-2, le=2, strict=True)


class IndustryAssessmentRequest(BaseModel):
    as_of: datetime
    rubric_version: str = Field(default="manual-equal-weight-v1", min_length=1, max_length=80)


class CompanyMappingRequest(BaseModel):
    symbol: str = Field(pattern=r"^\d{6}$")
    industry_id: str = Field(min_length=1, max_length=100)
    reviewed_status: Literal["verified", "needs_review", "rejected"]
    evidence_ids: list[int] = Field(min_length=1, max_length=20)
    as_of: datetime
    disclosed_exposure_ratio: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    exposure_evidence_id: int | None = Field(default=None, gt=0)


class UniverseCandidateInput(BaseModel):
    mapping_id: str = Field(min_length=1, max_length=80)
    investable: bool | None
    liquidity_pass: bool | None
    listing_history_pass: bool | None
    not_suspended: bool | None
    financials_pass: bool | None
    data_available_at: datetime | None = None


class UniverseSnapshotRequest(BaseModel):
    as_of: datetime
    rule_version: str = Field(default="eligibility-v1", min_length=1, max_length=80)
    limit: int = Field(default=100, ge=1, le=100)
    candidates: list[UniverseCandidateInput] = Field(min_length=1, max_length=500)


class CandidateTrainingRequest(BaseModel):
    dataset_id: str = Field(min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=8, max_length=160)
    lookback: int = Field(default=60, ge=2, le=500)
    horizon: int = Field(default=60, ge=5, le=252)
    minimum_train_samples: int = Field(default=30, ge=10, le=100_000)
    minimum_evaluation_samples: int = Field(default=10, ge=3, le=100_000)
    fee_rate: float = Field(default=0.0015, ge=0, lt=1, allow_inf_nan=False)
    slippage_rate: float = Field(default=0.0005, ge=0, lt=1, allow_inf_nan=False)
    task: Literal["leader", "laggard_recovery"] = "leader"
    leaders_per_industry: int = Field(default=1, ge=1, le=20)
    include_pdf_features: bool = False
    max_industry_assessment_age_days: int = Field(default=550, ge=1, le=3650)
    experiment_id: str | None = Field(default=None, min_length=1, max_length=80)


class ModelExperimentRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    task: Literal["leader", "laggard_recovery"] = "leader"
    dataset_ids: list[str] = Field(min_length=2, max_length=5)
    variants: list[Literal["baseline", "pdf_industry"]] = Field(min_length=1, max_length=2)
    lookback: int = Field(default=60, ge=2, le=500)
    horizon: int = Field(default=60, ge=5, le=252)
    minimum_train_samples: int = Field(default=30, ge=10, le=100_000)
    minimum_evaluation_samples: int = Field(default=10, ge=3, le=100_000)
    fee_rate: float = Field(default=0.0015, ge=0, lt=1, allow_inf_nan=False)
    slippage_rate: float = Field(default=0.0005, ge=0, lt=1, allow_inf_nan=False)
    leaders_per_industry: int = Field(default=1, ge=1, le=20)
    minimum_test_samples: int = Field(default=20, ge=10, le=100_000)
    minimum_test_accuracy: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    minimum_test_top_k_precision: float = Field(default=0.2, ge=0, le=1, allow_inf_nan=False)
    minimum_pdf_top_k_precision_lift: float = Field(default=0.02, ge=-1, le=1, allow_inf_nan=False)


class ModelReviewRequest(BaseModel):
    reviewer: str = Field(min_length=1, max_length=120)
    note: str = Field(min_length=20, max_length=2_000)


class ModelActivationRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=120)
    note: str = Field(min_length=10, max_length=2_000)


class ModelScoreRequest(BaseModel):
    features: dict[str, float]


class ModelPredictionRequest(BaseModel):
    dataset_id: str = Field(min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=8, max_length=160)
    symbol: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    as_of: date


class PaperObservationRequest(BaseModel):
    dataset_id: str = Field(min_length=1, max_length=80)
    as_of: date
    lookback: int = Field(default=60, ge=2, le=500)
    top_k: int = Field(default=3, ge=1, le=100)
    model_run_id: str | None = Field(default=None, min_length=1, max_length=80)
    initial_budget: float = Field(default=1_000_000, gt=0, allow_inf_nan=False)
    allocation_ratio: float = Field(default=0.70, gt=0, le=1, allow_inf_nan=False)


class PaperOutcomeRequest(BaseModel):
    horizon: int = Field(default=60, ge=5, le=252)
    fee_rate: float = Field(default=0.0015, ge=0, lt=1, allow_inf_nan=False)
    slippage_rate: float = Field(default=0.0005, ge=0, lt=1, allow_inf_nan=False)


class RetryJobRequest(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=160)


def _public_job(job: dict) -> dict:
    return {
        key: job[key]
        for key in (
            "id", "type", "status", "progress", "attempt", "heartbeat_at",
            "error_code", "created_at", "updated_at",
        )
    }


def _require_local(request: Request, *, mutation: bool = False) -> None:
    if not is_local_dashboard_request(request, require_origin=mutation):
        raise HTTPException(
            status_code=403,
            detail="연구 API는 현재 localhost 대시보드에서만 사용할 수 있습니다.",
        )


@router.get("/status")
async def research_status(request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    return {
        "status": "ready",
        "storage": "sqlite",
        "jobs_supported": True,
        "document_processing": True,
        "ocr_available": ocr_is_available(),
        "worker_running": bool(getattr(getattr(request.app.state, "research_worker", None), "running", False)),
        "external_data_enabled": False,
        "model_training_enabled": True,
        "approved_model_inference_enabled": False,
        "research_model_scoring_enabled": True,
        "research_model_output_calibrated": False,
        "research_model_trading_connection_enabled": False,
        "local_price_snapshots_enabled": True,
        "folder_ingestion_enabled": True,
        "document_semantic_analysis_supported": True,
        "document_semantic_analysis_enabled": bool((await repository.semantic_settings() or {}).get("enabled")),
        "analysis_runs_persisted": True,
    }


def _canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=lambda item: item.isoformat())


def _module_sha256(module) -> str:
    return hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()


def _public_evidence(item: dict) -> dict:
    result = dict(item)
    try:
        result["layout"] = json.loads(result.pop("layout_json", "{}"))
    except (TypeError, json.JSONDecodeError):
        result["layout"] = {}
    return result


async def _industry_assessment_inputs(repository, bars, *, available_before: date | None = None):
    assessments = []
    input_hashes = []
    bars = list(bars)
    if available_before is None:
        eligible_days = [bar.day for bar in bars if not bar.is_benchmark]
        available_before = max(eligible_days, default=date.min)
    industry_ids = sorted({bar.industry_id for bar in bars if not bar.is_benchmark})
    for industry_id in industry_ids:
        for assessment_ref in await repository.list_industry_assessments(industry_id):
            stored = await repository.get_industry_assessment(assessment_ref["id"])
            if stored is None:
                continue
            assessment_day = date.fromisoformat(stored["as_of"][:10])
            if assessment_day >= available_before:
                continue
            input_hashes.append(stored["input_sha256"])
            value = json.loads(stored["result_json"])
            assessments.append(IndustryScoreObservation(
                industry_id=industry_id,
                as_of=assessment_day,
                rubric_version=stored["rubric_version"],
                growth_score=value.get("growth_score"),
                coverage=int(value.get("coverage", 0)),
                independent_source_count=int(value.get("independent_source_count", 0)),
            ))
    digest = hashlib.sha256(_canonical_json({
        "observations": [
            {**asdict(item), "as_of": item.as_of.isoformat()}
            for item in sorted(assessments)
        ],
        "assessment_input_hashes": sorted(input_hashes),
    }).encode("utf-8")).hexdigest()
    return assessments, digest


def _score_point_in_time_feature(feature, artifact: dict) -> tuple[dict[str, float], float]:
    values = {
        "lookback_return": feature.lookback_return,
        "volatility": feature.volatility,
        "relative_return": feature.relative_return,
        "industry_gap": feature.industry_gap,
    }
    names = artifact.get("feature_names", [])
    if "industry_outlook_score" in names:
        if feature.industry_outlook_score is None:
            raise ValueError("A reviewed, point-in-time PDF industry assessment is unavailable.")
        values.update({
            "industry_outlook_score": feature.industry_outlook_score,
            "industry_outlook_source_count": float(feature.industry_outlook_source_count),
        })
    if set(values) != set(names) or len(names) != len(artifact.get("mean", [])) \
            or len(names) != len(artifact.get("scale", [])) or len(names) != len(artifact.get("coefficients", [])):
        raise ValueError("Model artifact feature contract is inconsistent.")
    if any(not math.isfinite(value) for value in values.values()):
        raise ValueError("Point-in-time model features must be finite.")
    standardized = [
        (values[name] - artifact["mean"][index]) / artifact["scale"][index]
        for index, name in enumerate(names)
    ]
    score = artifact["intercept"] + sum(
        value * coefficient for value, coefficient in zip(standardized, artifact["coefficients"])
    )
    return values, round(score, 8)


def _price_bars(inputs: list[PriceBarInput]) -> list[PriceBar]:
    return validate_bars([
        PriceBar(
            symbol=item.symbol,
            industry_id=item.industry_id,
            day=item.day,
            close=item.close,
            available_at=item.available_at,
            suspended=item.suspended,
            adjusted_close=item.adjusted_close,
            delisted=item.delisted,
            volume=item.volume,
            limit_up=item.limit_up,
            limit_down=item.limit_down,
            dividend_per_share=item.dividend_per_share,
            open=item.open, high=item.high, low=item.low,
            is_benchmark=item.is_benchmark,
        )
        for item in inputs
    ])


def _stored_price_bars(payload_json: str) -> list[PriceBar]:
    payload = json.loads(payload_json)
    return [
        PriceBar(
            symbol=item["symbol"], industry_id=item["industry_id"],
            day=date.fromisoformat(item["day"]), close=item["close"],
            available_at=date.fromisoformat(item["available_at"]),
            suspended=item["suspended"], adjusted_close=item.get("adjusted_close"),
            delisted=item.get("delisted", False),
            volume=item.get("volume"), limit_up=item.get("limit_up", False),
            limit_down=item.get("limit_down", False),
            dividend_per_share=item.get("dividend_per_share", 0),
            open=item.get("open"), high=item.get("high"), low=item.get("low"),
            is_benchmark=item.get("is_benchmark", False),
        )
        for item in payload["bars"]
    ]


def _financial_observations(inputs: list[FinancialObservationInput]) -> list[FinancialObservation]:
    return validate_financial_observations([
        FinancialObservation(**item.model_dump()) for item in inputs
    ])


def _stored_financial_observations(payload_json: str) -> list[FinancialObservation]:
    payload = json.loads(payload_json)
    return validate_financial_observations([
        FinancialObservation(
            symbol=item["symbol"], period_end=date.fromisoformat(item["period_end"]),
            available_at=date.fromisoformat(item["available_at"]),
            net_income=item["net_income"], operating_cash_flow=item["operating_cash_flow"],
            debt_to_equity=item["debt_to_equity"], price_to_earnings=item["price_to_earnings"],
        )
        for item in payload.get("financials", [])
    ])


def _stored_snapshot(payload_json: str) -> tuple[list[PriceBar], list[FinancialObservation]]:
    return _stored_price_bars(payload_json), _stored_financial_observations(payload_json)


def _prepare_price_snapshot(payload: PriceSnapshotRequest):
    bars = _price_bars(payload.bars)
    financials = _financial_observations(payload.financials)
    price_symbols = {item.symbol for item in bars}
    unknown_financial_symbols = sorted({item.symbol for item in financials} - price_symbols)
    if unknown_financial_symbols:
        raise ValueError(
            "financial observations must match a symbol in the price snapshot: "
            + ", ".join(unknown_financial_symbols[:10])
        )
    canonical_bars = [asdict(item) for item in bars]
    canonical_financials = [asdict(item) for item in financials]
    bars_sha256 = hashlib.sha256(_canonical_json(canonical_bars).encode("utf-8")).hexdigest()
    financials_sha256 = hashlib.sha256(_canonical_json(canonical_financials).encode("utf-8")).hexdigest()
    metadata = {
        "name": payload.name,
        "source_label": payload.source_label,
        "rights_note": payload.rights_note,
        "rights_confirmed": payload.rights_confirmed,
        "bars_sha256": bars_sha256,
        "financials_sha256": financials_sha256,
    }
    snapshot_json = _canonical_json({**metadata, "bars": canonical_bars, "financials": canonical_financials})
    sha256 = hashlib.sha256(snapshot_json.encode("utf-8")).hexdigest()
    return bars, metadata, snapshot_json, sha256


@router.post("/datasets/price-snapshots", status_code=201)
async def create_price_snapshot(payload: PriceSnapshotRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    try:
        bars, metadata, snapshot_json, sha256 = await asyncio.to_thread(
            _prepare_price_snapshot, payload,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    dataset, duplicate = await repository.register_price_snapshot(
        name=payload.name,
        source_label=payload.source_label,
        rights_note=payload.rights_note,
        sha256=sha256,
        payload_json=snapshot_json,
        row_count=len(bars),
    )
    return {"dataset": dataset, "duplicate": duplicate, "snapshot_metadata": metadata}


@router.get("/datasets/price-snapshots")
async def list_price_snapshots(request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    return {"items": await repository.list_price_snapshots()}


@router.post("/features/runs", status_code=201)
async def create_feature_run(payload: FeatureRunRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    dataset = await repository.get_price_snapshot(payload.dataset_id, include_payload=True)
    if dataset is None:
        raise HTTPException(status_code=404, detail="가격 스냅샷을 찾을 수 없습니다.")
    bars = await asyncio.to_thread(_stored_price_bars, dataset["payload_json"])
    parameters = {"as_of": payload.as_of, "lookback": payload.lookback}
    try:
        features = await asyncio.to_thread(build_point_in_time_features, bars, **parameters)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    implementation_sha256 = _module_sha256(timeseries_module)
    versioned_parameters = {**parameters, "implementation_sha256": implementation_sha256}
    parameters_json = _canonical_json(versioned_parameters)
    input_hash = hashlib.sha256(f"{dataset['sha256']}:{parameters_json}:pit-features-v1".encode()).hexdigest()
    result_json = _canonical_json([asdict(item) for item in features])
    try:
        run, duplicate = await repository.register_analysis_run(
            dataset_id=dataset["id"], kind="point_in_time_features", idempotency_key=payload.idempotency_key,
            input_sha256=input_hash, parameters_json=parameters_json, result_json=result_json,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"run_id": run["id"], "dataset_id": run["dataset_id"], "kind": run["kind"], "duplicate": duplicate, "items": json.loads(run["result_json"])}


@router.post("/backtests", status_code=201)
async def create_backtest(payload: BacktestRunRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    dataset = await repository.get_price_snapshot(payload.dataset_id, include_payload=True)
    if dataset is None:
        raise HTTPException(status_code=404, detail="가격 스냅샷을 찾을 수 없습니다.")
    bars, financials = await asyncio.to_thread(_stored_snapshot, dataset["payload_json"])
    parameters = payload.model_dump(exclude={"dataset_id", "idempotency_key"})
    try:
        result = await asyncio.to_thread(
            run_long_only_backtest, bars, financials=financials, **parameters,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    implementation_sha256 = _module_sha256(timeseries_module)
    versioned_parameters = {**parameters, "implementation_sha256": implementation_sha256}
    parameters_json = _canonical_json(versioned_parameters)
    kind = {
        "leader": "leader_backtest_v1",
        "industry_equal": "industry_equal_backtest_v1",
        "market_index": "market_index_backtest_v1",
        "laggard_gap": "laggard_gap_backtest_v1",
        "laggard_quality": "laggard_quality_backtest_v1",
    }[payload.strategy]
    if payload.execution_model == "volume_limited":
        kind = kind.replace("_backtest_v1", "_volume_limited_backtest_v1")
    input_hash = hashlib.sha256(f"{dataset['sha256']}:{parameters_json}:{kind}".encode()).hexdigest()
    result_json = _canonical_json(asdict(result))
    try:
        run, duplicate = await repository.register_analysis_run(
            dataset_id=dataset["id"], kind=kind, idempotency_key=payload.idempotency_key,
            input_sha256=input_hash, parameters_json=parameters_json, result_json=result_json,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"run_id": run["id"], "dataset_id": run["dataset_id"], "kind": run["kind"], "duplicate": duplicate, "result": json.loads(run["result_json"])}


@router.post("/recovery-labels/runs", status_code=201)
async def create_recovery_labels(payload: RecoveryLabelsRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Research storage is not ready.")
    dataset = await repository.get_price_snapshot(payload.dataset_id, include_payload=True)
    if dataset is None:
        raise HTTPException(status_code=404, detail="Price snapshot was not found.")
    bars = await asyncio.to_thread(_stored_price_bars, dataset["payload_json"])
    parameters = payload.model_dump(exclude={"dataset_id", "idempotency_key"})
    try:
        result = await asyncio.to_thread(build_recovery_labels, bars, **parameters)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    implementation_sha256 = _module_sha256(timeseries_module)
    versioned_parameters = {**parameters, "implementation_sha256": implementation_sha256}
    parameters_json = _canonical_json(versioned_parameters)
    input_hash = hashlib.sha256(
        f"{dataset['sha256']}:{parameters_json}:laggard-recovery-labels-v1".encode()
    ).hexdigest()
    result_json = _canonical_json({"items": [asdict(item) for item in result]})
    try:
        run, duplicate = await repository.register_analysis_run(
            dataset_id=dataset["id"], kind="laggard_recovery_labels_v1",
            idempotency_key=payload.idempotency_key,
            input_sha256=input_hash, parameters_json=parameters_json,
            result_json=result_json,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "run_id": run["id"], "dataset_id": run["dataset_id"],
        "kind": run["kind"], "duplicate": duplicate,
        "items": json.loads(run["result_json"])["items"],
    }


@router.get("/analysis-runs")
async def list_analysis_runs(request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    return {"items": await repository.list_analysis_runs()}


@router.get("/analysis-runs/{run_id}")
async def get_analysis_run(run_id: str, request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    run = await repository.get_analysis_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="분석 실행을 찾을 수 없습니다.")
    return {
        "run_id": run["id"], "dataset_id": run["dataset_id"], "kind": run["kind"],
        "input_sha256": run["input_sha256"], "parameters": json.loads(run["parameters_json"]),
        "result": json.loads(run["result_json"]), "created_at": run["created_at"],
    }


@router.post("/training-runs", status_code=201)
async def create_candidate_training_run(payload: CandidateTrainingRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    dataset = await repository.get_price_snapshot(payload.dataset_id, include_payload=True)
    if dataset is None:
        raise HTTPException(status_code=404, detail="가격 스냅샷을 찾을 수 없습니다.")
    bars = await asyncio.to_thread(_stored_price_bars, dataset["payload_json"])
    parameters = payload.model_dump(exclude={"dataset_id", "idempotency_key", "experiment_id"})
    experiment = None
    experiment_variant = None
    if payload.experiment_id:
        experiment = await repository.get_model_experiment(payload.experiment_id)
        if experiment is None:
            raise HTTPException(status_code=404, detail="Pre-registered model experiment was not found.")
        dataset_ids = json.loads(experiment["dataset_ids_json"])
        variants = json.loads(experiment["variants_json"])
        experiment_variant = "pdf_industry" if payload.include_pdf_features else "baseline"
        if payload.dataset_id not in dataset_ids or experiment_variant not in variants:
            raise HTTPException(status_code=422, detail="This dataset or feature variant is not in the experiment plan.")
        locked = json.loads(experiment["parameters_json"])
        if payload.task != experiment["task"] or any(parameters[key] != locked[key] for key in locked):
            raise HTTPException(status_code=422, detail="Training parameters differ from the immutable experiment plan.")
        prior = next((item for item in experiment["runs"] if
                      item["dataset_id"] == payload.dataset_id and item["variant"] == experiment_variant), None)
        if prior:
            saved_run = await repository.get_analysis_run(prior["run_id"])
            if saved_run and saved_run["idempotency_key"] == payload.idempotency_key:
                return {"run_id": saved_run["id"], "duplicate": True,
                        "candidate": json.loads(saved_run["result_json"])}
            raise HTTPException(status_code=409, detail="This experiment slot already has an immutable result.")
    industry_assessments = []
    assessment_hash = hashlib.sha256(b"[]").hexdigest()
    if payload.include_pdf_features:
        industry_assessments, assessment_hash = await _industry_assessment_inputs(repository, bars)
        if experiment is not None:
            locked_assessments = json.loads(experiment.get("assessment_hashes_json") or "{}")
            if locked_assessments.get(payload.dataset_id) != assessment_hash:
                raise HTTPException(status_code=409, detail="PDF industry evidence changed after experiment registration.")
    try:
        evaluation = await asyncio.to_thread(
            train_candidate, bars, industry_assessments=industry_assessments, **parameters,
        )
    except CandidateDataInsufficient as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    result_json = _canonical_json(asdict(evaluation))
    implementation_sha256 = _module_sha256(model_candidate_module)
    versioned_parameters = {
        **parameters, "implementation_sha256": implementation_sha256,
        "timeseries_implementation_sha256": _module_sha256(timeseries_module),
    }
    if experiment is not None:
        versioned_parameters.update({
            "experiment_id": experiment["id"], "experiment_variant": experiment_variant,
        })
    if payload.include_pdf_features:
        versioned_parameters["industry_assessments_sha256"] = assessment_hash
    input_hash = hashlib.sha256(
        f"{dataset['sha256']}:{_canonical_json(versioned_parameters)}:{evaluation.model_version}".encode()
    ).hexdigest()
    kind = "model_candidate_leader_v1" if payload.task == "leader" else "model_candidate_laggard_recovery_v1"
    try:
        run, duplicate = await repository.register_analysis_run(
            dataset_id=dataset["id"], kind=kind,
            idempotency_key=payload.idempotency_key, input_sha256=input_hash,
            parameters_json=_canonical_json(versioned_parameters), result_json=result_json,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    experiment_status = None
    if experiment is not None:
        try:
            await repository.record_model_experiment_run(
                experiment_id=experiment["id"], dataset_id=dataset["id"],
                variant=experiment_variant, run_id=run["id"],
            )
            experiment_status = await _evaluate_model_experiment(repository, experiment["id"])
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "run_id": run["id"], "duplicate": duplicate,
        "candidate": json.loads(run["result_json"]),
        "experiment_status": experiment_status,
    }


async def _evaluate_model_experiment(repository, experiment_id: str) -> str:
    experiment = await repository.get_model_experiment(experiment_id)
    if experiment is None:
        raise ValueError("Model experiment was not found.")
    if experiment["status"] in {"passed", "failed"}:
        return experiment["status"]
    dataset_ids = json.loads(experiment["dataset_ids_json"])
    variants = json.loads(experiment["variants_json"])
    expected = {(dataset_id, variant) for dataset_id in dataset_ids for variant in variants}
    runs = {(item["dataset_id"], item["variant"]): item for item in experiment["runs"]}
    if not expected.issubset(runs):
        return experiment["status"]
    gates = json.loads(experiment["gates_json"])
    evaluation = {"passed": True, "dataset_results": {}}
    for dataset_id in dataset_ids:
        per_variant = {}
        for variant in variants:
            result = json.loads(runs[(dataset_id, variant)]["result_json"])
            metrics = {
                "test_samples": int(result["test_samples"]),
                "test_accuracy": float(result["test_accuracy"]),
                "test_top_k_precision": float(result["test_top_k_precision"]),
            }
            checks = {
                "minimum_test_samples": metrics["test_samples"] >= gates["minimum_test_samples"],
                "minimum_test_accuracy": metrics["test_accuracy"] >= gates["minimum_test_accuracy"],
                "minimum_test_top_k_precision": metrics["test_top_k_precision"] >= gates["minimum_test_top_k_precision"],
            }
            metrics["checks"] = checks
            per_variant[variant] = metrics
            evaluation["passed"] = evaluation["passed"] and all(checks.values())
        if "pdf_industry" in variants:
            lift = (
                per_variant["pdf_industry"]["test_top_k_precision"]
                - per_variant["baseline"]["test_top_k_precision"]
            )
            per_variant["pdf_industry"]["precision_lift_vs_baseline"] = round(lift, 6)
            per_variant["pdf_industry"]["minimum_precision_lift_pass"] = (
                lift >= gates["minimum_pdf_top_k_precision_lift"]
            )
            evaluation["passed"] = evaluation["passed"] and per_variant["pdf_industry"]["minimum_precision_lift_pass"]
        evaluation["dataset_results"][dataset_id] = per_variant
    evaluation["required_runs"] = len(expected)
    evaluation["pre_registered_input_sha256"] = experiment["input_sha256"]
    status = "passed" if evaluation["passed"] else "failed"
    await repository.finish_model_experiment(
        experiment_id, status=status, evaluation_json=_canonical_json(evaluation),
    )
    return status


@router.post("/model-experiments", status_code=201)
async def create_model_experiment(payload: ModelExperimentRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Research storage is not ready.")
    if not payload.name.strip():
        raise HTTPException(status_code=422, detail="Experiment name must not be blank.")
    if len(set(payload.dataset_ids)) != len(payload.dataset_ids):
        raise HTTPException(status_code=422, detail="Experiment dataset IDs must be unique.")
    if len(set(payload.variants)) != len(payload.variants) or "baseline" not in payload.variants:
        raise HTTPException(status_code=422, detail="Experiment variants must be unique and include baseline.")
    if "pdf_industry" in payload.variants and payload.minimum_pdf_top_k_precision_lift < 0:
        raise HTTPException(status_code=422, detail="PDF feature experiments require a non-negative minimum lift.")
    periods = []
    dataset_hashes = []
    assessment_hashes = {}
    for dataset_id in payload.dataset_ids:
        dataset = await repository.get_price_snapshot(dataset_id, include_payload=True)
        if dataset is None:
            raise HTTPException(status_code=404, detail="An experiment price snapshot was not found.")
        try:
            bars = [bar for bar in await asyncio.to_thread(
                _stored_price_bars, dataset["payload_json"]
            ) if not bar.is_benchmark]
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not bars:
            raise HTTPException(status_code=422, detail="Experiment snapshots require stock price history.")
        periods.append((min(bar.day for bar in bars), max(bar.day for bar in bars), dataset_id))
        dataset_hashes.append(dataset["sha256"])
        if "pdf_industry" in payload.variants:
            _, assessment_hashes[dataset_id] = await _industry_assessment_inputs(repository, bars)
    periods.sort()
    if any(periods[index][1] >= periods[index + 1][0] for index in range(len(periods) - 1)):
        raise HTTPException(status_code=422, detail="Independent experiment snapshots must cover non-overlapping date ranges.")
    parameters = {
        "lookback": payload.lookback, "horizon": payload.horizon,
        "fee_rate": payload.fee_rate, "slippage_rate": payload.slippage_rate,
        "minimum_train_samples": payload.minimum_train_samples,
        "minimum_evaluation_samples": payload.minimum_evaluation_samples,
        "task": payload.task, "leaders_per_industry": payload.leaders_per_industry,
        "max_industry_assessment_age_days": 550,
    }
    gates = {
        "minimum_test_samples": payload.minimum_test_samples,
        "minimum_test_accuracy": payload.minimum_test_accuracy,
        "minimum_test_top_k_precision": payload.minimum_test_top_k_precision,
        "minimum_pdf_top_k_precision_lift": payload.minimum_pdf_top_k_precision_lift,
    }
    plan_blob = _canonical_json({
        "name": payload.name.strip(), "task": payload.task,
        "dataset_ids": payload.dataset_ids, "dataset_hashes": dataset_hashes,
        "variants": payload.variants, "parameters": parameters, "gates": gates,
        "assessment_hashes": assessment_hashes,
        "implementation_sha256": _module_sha256(model_candidate_module),
        "timeseries_sha256": _module_sha256(timeseries_module),
    })
    input_sha256 = hashlib.sha256(plan_blob.encode("utf-8")).hexdigest()
    try:
        row, duplicate = await repository.register_model_experiment(
            name=payload.name.strip(), task=payload.task,
            dataset_ids_json=_canonical_json(payload.dataset_ids),
            variants_json=_canonical_json(payload.variants),
            parameters_json=_canonical_json(parameters), gates_json=_canonical_json(gates),
            input_sha256=input_sha256, assessment_hashes_json=_canonical_json(assessment_hashes),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"experiment": row, "duplicate": duplicate}


@router.get("/model-experiments")
async def list_model_experiments(request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Research storage is not ready.")
    return {"items": await repository.list_model_experiments()}


@router.get("/model-experiments/{experiment_id}")
async def get_model_experiment(experiment_id: str, request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Research storage is not ready.")
    row = await repository.get_model_experiment(experiment_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Model experiment was not found.")
    for key in ("dataset_ids_json", "variants_json", "parameters_json", "gates_json", "evaluation_json"):
        if row.get(key):
            row[key.removesuffix("_json")] = json.loads(row[key])
    row.pop("evaluation_json", None)
    return {"experiment": row}


@router.get("/models")
async def list_research_models(request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Research storage is not ready.")
    return {"items": await repository.list_registered_models()}


@router.post("/models/{run_id}/review")
async def review_research_model(run_id: str, payload: ModelReviewRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Research storage is not ready.")
    if not payload.reviewer.strip() or not payload.note.strip():
        raise HTTPException(status_code=422, detail="Reviewer and review note must not be blank.")
    model = await repository.get_registered_model(run_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Model candidate was not found.")
    parameters = json.loads(model["run"]["parameters_json"])
    experiment_id = parameters.get("experiment_id")
    if not experiment_id:
        raise HTTPException(status_code=422, detail="Candidate has no pre-registered experiment and cannot be approved.")
    experiment = await repository.get_model_experiment(experiment_id)
    if experiment is None or experiment["status"] != "passed":
        raise HTTPException(status_code=422, detail="Candidate must pass all pre-registered multi-period gates first.")
    evidence = {
        "experiment_input_sha256": experiment["input_sha256"],
        "evaluation": json.loads(experiment["evaluation_json"]),
        "candidate_input_sha256": model["run"]["input_sha256"],
    }
    try:
        review = await repository.review_model_candidate(
            run_id=run_id, experiment_id=experiment_id, reviewer=payload.reviewer.strip(),
            note=payload.note.strip(), evidence_json=_canonical_json(evidence),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"review": review}


@router.post("/models/{run_id}/activate")
async def activate_research_model(run_id: str, payload: ModelActivationRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Research storage is not ready.")
    if not payload.actor.strip() or not payload.note.strip():
        raise HTTPException(status_code=422, detail="Actor and activation note must not be blank.")
    try:
        result = await repository.activate_model_candidate(
            run_id, actor=payload.actor.strip(), note=payload.note.strip(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {**result, "trading_connected": False, "score_calibrated": False}


@router.post("/models/{run_id}/restore")
async def restore_research_model(run_id: str, payload: ModelActivationRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Research storage is not ready.")
    try:
        result = await repository.activate_model_candidate(
            run_id, actor=payload.actor.strip(), note=payload.note.strip(), restore=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {**result, "trading_connected": False, "score_calibrated": False}


@router.post("/models/{run_id}/score")
async def score_research_model(run_id: str, payload: ModelScoreRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Research storage is not ready.")
    if not await repository.model_is_active(run_id):
        raise HTTPException(status_code=409, detail="Only the active research model can score features.")
    model = await repository.get_registered_model(run_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Model candidate was not found.")
    result = json.loads(model["run"]["result_json"])
    artifact = result["artifact"]
    names = artifact["feature_names"]
    if set(payload.features) != set(names) or any(not math.isfinite(value) for value in payload.features.values()):
        raise HTTPException(status_code=422, detail="Feature names and finite values must exactly match this model artifact.")
    standardized = [
        (payload.features[name] - artifact["mean"][index]) / artifact["scale"][index]
        for index, name in enumerate(names)
    ]
    score = artifact["intercept"] + sum(
        value * coefficient for value, coefficient in zip(standardized, artifact["coefficients"])
    )
    return {
        "run_id": run_id, "model_version": result["model_version"],
        "feature_names": names, "uncalibrated_score": round(score, 8),
        "score_calibrated": False, "trading_connected": False,
    }


@router.post("/models/{run_id}/predict")
async def predict_with_research_model(
    run_id: str, payload: ModelPredictionRequest, request: Request,
) -> dict:
    """Build point-in-time features from a licensed local snapshot and save a research score."""
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Research storage is not ready.")
    if not await repository.model_is_active(run_id):
        raise HTTPException(status_code=409, detail="Only the active research model can predict.")
    model = await repository.get_registered_model(run_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Model candidate was not found.")
    dataset = await repository.get_price_snapshot(payload.dataset_id, include_payload=True)
    if dataset is None:
        raise HTTPException(status_code=404, detail="Price snapshot was not found.")
    try:
        bars = await asyncio.to_thread(_stored_price_bars, dataset["payload_json"])
        if not any(
            bar.symbol == payload.symbol and bar.day == payload.as_of
            and bar.available_at <= payload.as_of and not bar.suspended and not bar.delisted
            for bar in bars
        ):
            raise ValueError("The selected symbol has no tradable observation on the requested as-of date.")
        model_result = json.loads(model["run"]["result_json"])
        artifact = model_result["artifact"]
        parameters = json.loads(model["run"]["parameters_json"])
        assessments, assessment_hash = await _industry_assessment_inputs(
            repository, bars, available_before=payload.as_of,
        )
        features = build_point_in_time_features(
            bars, as_of=payload.as_of, lookback=int(parameters["lookback"]),
            industry_assessments=assessments if parameters.get("include_pdf_features") else (),
            max_industry_assessment_age_days=int(parameters.get("max_industry_assessment_age_days", 550)),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"Could not build point-in-time model features: {exc}") from exc
    selected = next((item for item in features if item.symbol == payload.symbol), None)
    if selected is None:
        raise HTTPException(
            status_code=422,
            detail="No point-in-time feature row is available for this symbol (history, peer, assessment, or date may be insufficient).",
        )
    feature_values = {
        "lookback_return": selected.lookback_return,
        "volatility": selected.volatility,
        "relative_return": selected.relative_return,
        "industry_gap": selected.industry_gap,
    }
    if parameters.get("include_pdf_features"):
        if selected.industry_outlook_score is None:
            raise HTTPException(status_code=422, detail="A reviewed, point-in-time PDF industry assessment is unavailable.")
        feature_values.update({
            "industry_outlook_score": selected.industry_outlook_score,
            "industry_outlook_source_count": float(selected.industry_outlook_source_count),
        })
    names = artifact.get("feature_names", [])
    if set(feature_values) != set(names) or len(names) != len(artifact.get("mean", [])) \
            or len(names) != len(artifact.get("scale", [])) or len(names) != len(artifact.get("coefficients", [])):
        raise HTTPException(status_code=409, detail="Model artifact feature contract is inconsistent.")
    standardized = [
        (feature_values[name] - artifact["mean"][index]) / artifact["scale"][index]
        for index, name in enumerate(names)
    ]
    score = artifact["intercept"] + sum(
        value * coefficient for value, coefficient in zip(standardized, artifact["coefficients"])
    )
    prediction = {
        "status": "research_only_uncalibrated_score",
        "run_id": run_id, "model_version": model_result["model_version"],
        "dataset_id": dataset["id"], "dataset_sha256": dataset["sha256"],
        "symbol": payload.symbol, "industry_id": selected.industry_id,
        "as_of": payload.as_of.isoformat(), "features": feature_values,
        "feature_names": names, "uncalibrated_score": round(score, 8),
        "score_calibrated": False, "trading_connected": False,
        "recommendation_connected": False,
        "model_artifact_sha256": model_result.get("artifact_sha256"),
        "industry_assessments_sha256": assessment_hash if parameters.get("include_pdf_features") else None,
    }
    versioned_parameters = {
        "run_id": run_id, "model_artifact_sha256": model_result.get("artifact_sha256"),
        "as_of": payload.as_of.isoformat(), "symbol": payload.symbol,
        "features_sha256": hashlib.sha256(_canonical_json(feature_values).encode("utf-8")).hexdigest(),
        "timeseries_implementation_sha256": _module_sha256(timeseries_module),
        "prediction_implementation_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    input_sha256 = hashlib.sha256(_canonical_json({
        "dataset_sha256": dataset["sha256"], "parameters": versioned_parameters,
    }).encode("utf-8")).hexdigest()
    try:
        saved, duplicate = await repository.register_analysis_run(
            dataset_id=dataset["id"], kind="model_prediction_v1",
            idempotency_key=payload.idempotency_key, input_sha256=input_sha256,
            parameters_json=_canonical_json(versioned_parameters),
            result_json=_canonical_json(prediction),
            required_active_model=run_id,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"prediction_id": saved["id"], "duplicate": duplicate, **json.loads(saved["result_json"])}


@router.get("/models/{run_id}")
async def get_research_model(run_id: str, request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Research storage is not ready.")
    model = await repository.get_registered_model(run_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Model candidate was not found.")
    model["run"]["parameters_json"] = json.loads(model["run"]["parameters_json"])
    model["run"]["result_json"] = json.loads(model["run"]["result_json"])
    for event in model["events"]:
        event["details_json"] = json.loads(event["details_json"])
    return {"model": model}


@router.post("/paper-observations", status_code=201)
async def create_paper_observation(payload: PaperObservationRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    dataset = await repository.get_price_snapshot(payload.dataset_id, include_payload=True)
    if dataset is None:
        raise HTTPException(status_code=404, detail="가격 스냅샷을 찾을 수 없습니다.")
    bars = await asyncio.to_thread(_stored_price_bars, dataset["payload_json"])
    model_info = None
    assessments = []
    assessment_hash = None
    lookback = payload.lookback
    if payload.model_run_id:
        if not await repository.model_is_active(payload.model_run_id):
            raise HTTPException(status_code=409, detail="PAPER model observations require the active research model.")
        model_info = await repository.get_registered_model(payload.model_run_id)
        if model_info is None:
            raise HTTPException(status_code=404, detail="Research model candidate was not found.")
        model_run = model_info["run"]
        model_result = json.loads(model_run["result_json"])
        model_parameters = json.loads(model_run["parameters_json"])
        if payload.lookback != int(model_parameters["lookback"]):
            raise HTTPException(status_code=422, detail="PAPER lookback must match the registered model.")
        if model_parameters.get("include_pdf_features"):
            assessments, assessment_hash = await _industry_assessment_inputs(
                repository, bars, available_before=payload.as_of,
            )
    try:
        features = await asyncio.to_thread(
            build_point_in_time_features, bars, as_of=payload.as_of, lookback=lookback,
            industry_assessments=assessments,
            max_industry_assessment_age_days=int(model_parameters.get("max_industry_assessment_age_days", 550))
            if model_info else 550,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    grouped: dict[str, list] = {}
    for feature in features:
        if model_info:
            try:
                feature_values, score = _score_point_in_time_feature(feature, model_result["artifact"])
            except ValueError:
                continue
            ranked_item = {**asdict(feature), "features": feature_values,
                           "uncalibrated_score": score, "score_calibrated": False}
            grouped.setdefault(feature.industry_id, []).append(ranked_item)
        else:
            grouped.setdefault(feature.industry_id, []).append(asdict(feature))
    selected = []
    for members in grouped.values():
        key = "uncalibrated_score" if model_info else "relative_return"
        ranked = sorted(members, key=lambda item: (-item[key], item["symbol"]))
        selected.extend(ranked[:payload.top_k])
    if not selected:
        raise HTTPException(status_code=422, detail="기준일에 관측 가능한 산업 상대강도 후보가 없습니다.")
    method = "active_model_score_v1" if model_info else "industry_relative_strength_v1"
    selected_allocation = payload.initial_budget * payload.allocation_ratio / len(selected)
    result = {
        "status": "frozen_research_observation",
        "method": method,
        "as_of": payload.as_of.isoformat(),
        "selected": selected,
        "model_run_id": payload.model_run_id,
        "model_version": model_result["model_version"] if model_info else None,
        "model_artifact_sha256": model_result.get("artifact_sha256") if model_info else None,
        "industry_assessments_sha256": assessment_hash,
        "budget_assumptions": {
            "initial_budget": payload.initial_budget,
            "allocation_ratio": payload.allocation_ratio,
            "allocated_budget": payload.initial_budget * payload.allocation_ratio,
            "selected_count": len(selected),
            "budget_per_selected_symbol": selected_allocation,
            "orders_placed": False,
        },
        "implementation_sha256": {
            "timeseries": _module_sha256(timeseries_module),
            "model_candidate": _module_sha256(model_candidate_module) if model_info else None,
            "observation_route": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        },
        "notice": "No order or trade was placed. This is an isolated research observation.",
    }
    implementation_sha256 = hashlib.sha256(_canonical_json(result["implementation_sha256"]).encode("utf-8")).hexdigest()
    input_blob = _canonical_json({
        "dataset_sha256": dataset["sha256"], "as_of": payload.as_of,
        "lookback": lookback, "top_k": payload.top_k,
        "model_run_id": payload.model_run_id,
        "model_artifact_sha256": result["model_artifact_sha256"],
        "industry_assessments_sha256": assessment_hash,
        "budget_assumptions": result["budget_assumptions"],
        "method": method, "implementation_sha256": implementation_sha256,
    })
    input_hash = hashlib.sha256(input_blob.encode("utf-8")).hexdigest()
    try:
        row, duplicate = await repository.save_paper_observation(
            dataset_id=dataset["id"], as_of=payload.as_of.isoformat(), method=method,
            input_sha256=input_hash, result_json=_canonical_json(result),
            required_active_model=payload.model_run_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"observation_id": row["id"], "duplicate": duplicate, "observation": json.loads(row["result_json"])}


@router.post("/paper-observations/{observation_id}/outcomes", status_code=201)
async def record_paper_observation_outcome(
    observation_id: str, payload: PaperOutcomeRequest, request: Request
) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    observation = await repository.get_paper_observation(observation_id)
    if observation is None:
        raise HTTPException(status_code=404, detail="연구 PAPER 관측을 찾을 수 없습니다.")
    dataset = await repository.get_price_snapshot(observation["dataset_id"], include_payload=True)
    bars = await asyncio.to_thread(_stored_price_bars, dataset["payload_json"])
    frozen = json.loads(observation["result_json"])
    selected_symbols = {item["symbol"] for item in frozen["selected"]}
    labels = await asyncio.to_thread(
        build_forward_labels, bars, horizon=payload.horizon,
        fee_rate=payload.fee_rate, slippage_rate=payload.slippage_rate,
    )
    cutoff_day = date.today()
    matured = {
        label.symbol: label for label in labels
        if label.as_of.isoformat() == observation["as_of"]
        and label.symbol in selected_symbols
        and label.end_day <= cutoff_day and label.available_at <= cutoff_day
    }
    if matured.keys() != selected_symbols:
        raise HTTPException(status_code=422, detail="선택 종목의 전방 관측 기간이 아직 모두 성숙하지 않았습니다.")
    outcome = {
        "observation_id": observation_id,
        "horizon": payload.horizon,
        "outcomes": [asdict(matured[symbol]) for symbol in sorted(selected_symbols)],
        "evaluated_at": date.today().isoformat(),
    }
    parameters = _canonical_json({
        "horizon": payload.horizon, "fee_rate": payload.fee_rate,
        "slippage_rate": payload.slippage_rate,
        "implementation_sha256": _module_sha256(timeseries_module),
    })
    input_hash = hashlib.sha256(
        f"{observation['input_sha256']}:{dataset['sha256']}:{parameters}".encode()
    ).hexdigest()
    try:
        row, duplicate = await repository.save_paper_outcome(
            observation_id=observation_id, horizon=payload.horizon,
            input_sha256=input_hash, result_json=_canonical_json(outcome),
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"outcome_id": row["id"], "duplicate": duplicate, "outcome": json.loads(row["result_json"])}


@router.get("/paper-observations")
async def list_paper_observations(request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    return {"items": await repository.list_paper_observations()}


@router.get("/paper-observations/{observation_id}")
async def get_paper_observation(observation_id: str, request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    row = await repository.get_paper_observation(observation_id)
    if row is None:
        raise HTTPException(status_code=404, detail="연구 PAPER 관측을 찾을 수 없습니다.")
    return {"observation_id": row["id"], "input_sha256": row["input_sha256"],
            "observation": json.loads(row["result_json"]),
            "outcomes": await repository.list_paper_outcomes(observation_id)}


@router.patch("/documents/{document_id}/metadata")
async def update_research_document_metadata(
    document_id: str, payload: DocumentMetadataRequest, request: Request
) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    try:
        item = await repository.update_document_metadata(
            document_id, publisher=payload.publisher,
            published_at=payload.published_at.isoformat(), available_at=payload.available_at.isoformat(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="문서를 찾을 수 없습니다.")
    return {"item": item}


@router.get("/documents/{document_id}/metadata/history")
async def get_document_metadata_history(document_id: str, request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    if await repository.get_document(document_id) is None:
        raise HTTPException(status_code=404, detail="문서를 찾을 수 없습니다.")
    return {"document_id": document_id, "items": await repository.get_document_metadata_history(document_id)}


@router.post("/industry/claims", status_code=201)
async def create_industry_claim(payload: IndustryClaimRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    try:
        claim = await repository.create_industry_claim(**payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"item": claim}


@router.get("/industry/{industry_id}/claims")
async def list_industry_claims(industry_id: str, request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    return {"items": await repository.list_industry_claims(industry_id)}


@router.post("/industry/{industry_id}/assessments", status_code=201)
async def create_industry_assessment(
    industry_id: str, payload: IndustryAssessmentRequest, request: Request
) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    claims = await repository.list_industry_claims(industry_id)
    domain_claims = [
        IndustryClaim(
            evidence_id=item["evidence_id"], source_group=item["source_group"],
            dimension=item["dimension"], score=item["score"],
            validation_status=item["validation_status"],
            published_at=datetime.fromisoformat(item["published_at"]),
            available_at=datetime.fromisoformat(item["available_at"]),
        )
        for item in claims
    ]
    try:
        assessment = await asyncio.to_thread(
            assess_industry, domain_claims, as_of=payload.as_of, rubric_version=payload.rubric_version
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    serialized = asdict(assessment)
    serialized["as_of"] = assessment.as_of.isoformat()
    input_blob = _canonical_json({
        "industry_id": industry_id, "as_of": payload.as_of,
        "rubric_version": payload.rubric_version,
        "claims": [{key: claim[key] for key in (
            "id", "evidence_id", "source_group", "dimension", "score",
            "validation_status", "published_at", "available_at",
        )} for claim in claims],
        "implementation_sha256": _module_sha256(industry_module),
    })
    input_hash = hashlib.sha256(input_blob.encode("utf-8")).hexdigest()
    row, duplicate = await repository.save_industry_assessment(
        industry_id=industry_id, as_of=payload.as_of.isoformat(),
        rubric_version=payload.rubric_version, input_sha256=input_hash,
        result_json=_canonical_json(serialized),
    )
    return {"assessment_id": row["id"], "duplicate": duplicate, "assessment": json.loads(row["result_json"])}


@router.get("/industry/{industry_id}/assessments")
async def list_industry_assessments(industry_id: str, request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    return {"items": await repository.list_industry_assessments(industry_id)}


@router.get("/industry/assessments/{assessment_id}")
async def get_industry_assessment(assessment_id: str, request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    row = await repository.get_industry_assessment(assessment_id)
    if row is None:
        raise HTTPException(status_code=404, detail="산업 평가를 찾을 수 없습니다.")
    return {"assessment_id": row["id"], "industry_id": row["industry_id"],
            "input_sha256": row["input_sha256"], "assessment": json.loads(row["result_json"])}


@router.post("/company-mappings", status_code=201)
async def create_company_mapping(payload: CompanyMappingRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    if len(set(payload.evidence_ids)) != len(payload.evidence_ids):
        raise HTTPException(status_code=422, detail="근거 ID가 중복되었습니다.")
    evidence = []
    for evidence_id in payload.evidence_ids:
        item = await repository.get_evidence_item(evidence_id)
        if item is None:
            raise HTTPException(status_code=422, detail=f"근거 페이지 {evidence_id}를 찾을 수 없습니다.")
        available = datetime.fromisoformat(item["available_at"]) if item.get("available_at") else None
        evidence.append(MappingEvidence(evidence_id, item["review_status"], available))
    try:
        decision = evaluate_company_mapping(CompanyMapping(
            symbol=payload.symbol, industry_id=payload.industry_id,
            reviewed_status=payload.reviewed_status, evidence=tuple(evidence),
            as_of=payload.as_of, disclosed_exposure_ratio=payload.disclosed_exposure_ratio,
            exposure_evidence_id=payload.exposure_evidence_id,
        ))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    decision_json = _canonical_json(asdict(decision))
    input_blob = _canonical_json({
        "request": payload.model_dump(), "evidence": [asdict(x) for x in evidence],
        "implementation_sha256": _module_sha256(company_mapping_module),
    })
    input_hash = hashlib.sha256(input_blob.encode("utf-8")).hexdigest()
    row, duplicate = await repository.save_company_mapping(
        symbol=decision.symbol, industry_id=decision.industry_id,
        as_of=decision.as_of.isoformat(), input_sha256=input_hash, decision_json=decision_json,
    )
    return {"mapping_id": row["id"], "duplicate": duplicate, "decision": json.loads(row["decision_json"])}


@router.get("/company-mappings")
async def list_company_mappings(request: Request, symbol: str | None = None) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    return {"items": await repository.list_company_mappings(symbol=symbol)}


@router.post("/universes/snapshots", status_code=201)
async def create_universe_snapshot(payload: UniverseSnapshotRequest, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    if len({item.mapping_id for item in payload.candidates}) != len(payload.candidates):
        raise HTTPException(status_code=422, detail="후보 연결 ID가 중복되었습니다.")
    candidates = []
    mapping_inputs = []
    for item in payload.candidates:
        row = await repository.get_company_mapping(item.mapping_id)
        if row is None:
            raise HTTPException(status_code=422, detail=f"기업 연결 {item.mapping_id}를 찾을 수 없습니다.")
        saved = json.loads(row["decision_json"])
        decision = MappingDecision(
            symbol=saved["symbol"], industry_id=saved["industry_id"],
            as_of=datetime.fromisoformat(saved["as_of"]), eligible=saved["eligible"],
            reason_codes=tuple(saved["reason_codes"]), evidence_ids=tuple(saved["evidence_ids"]),
            disclosed_exposure_ratio=saved["disclosed_exposure_ratio"],
        )
        candidate = CandidateCheck(
            symbol=decision.symbol, mapping=decision, investable=item.investable,
            liquidity_pass=item.liquidity_pass, listing_history_pass=item.listing_history_pass,
            not_suspended=item.not_suspended, financials_pass=item.financials_pass,
            data_available_at=item.data_available_at,
        )
        candidates.append(candidate)
        mapping_inputs.append({"mapping_id": item.mapping_id, "checks": item.model_dump(), "decision": saved})
    try:
        snapshot = await asyncio.to_thread(
            build_universe_snapshot, candidates, as_of=payload.as_of,
            rule_version=payload.rule_version, limit=payload.limit,
        )
    except (ValueError, UniverseLimitExceeded) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    result_data = asdict(snapshot)
    result_data["as_of"] = snapshot.as_of.isoformat()
    input_blob = _canonical_json({
        "as_of": payload.as_of, "rule_version": payload.rule_version,
        "limit": payload.limit, "mappings": mapping_inputs,
        "implementation_sha256": _module_sha256(universe_module),
    })
    input_hash = hashlib.sha256(input_blob.encode("utf-8")).hexdigest()
    row, duplicate = await repository.save_universe_snapshot(
        as_of=payload.as_of.isoformat(), rule_version=payload.rule_version,
        input_sha256=input_hash, result_json=_canonical_json(result_data),
    )
    return {"snapshot_id": row["id"], "duplicate": duplicate, "snapshot": json.loads(row["result_json"])}


@router.get("/universes/snapshots")
async def list_universe_snapshots(request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    return {"items": await repository.list_universe_snapshots()}


@router.get("/universes/snapshots/{snapshot_id}")
async def get_universe_snapshot(snapshot_id: str, request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    row = await repository.get_universe_snapshot(snapshot_id)
    if row is None:
        raise HTTPException(status_code=404, detail="후보군 스냅샷을 찾을 수 없습니다.")
    return {"snapshot_id": row["id"], "input_sha256": row["input_sha256"], "snapshot": json.loads(row["result_json"])}


@router.post("/documents", status_code=202)
async def upload_research_document(request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    settings = getattr(request.app.state, "settings", None)
    if repository is None or settings is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    try:
        document, job, duplicate = await register_pdf(
            request, settings.research_documents_path, repository
        )
    except RuntimeError as exc:
        if str(exc) == "PDF_TEXT_ENGINE_MISSING":
            raise HTTPException(status_code=503, detail="PDF 처리 의존성이 설치되지 않았습니다.") from exc
        raise HTTPException(status_code=503, detail="PDF 등록을 완료하지 못했습니다.") from exc
    except InvalidPdf as exc:
        raise HTTPException(status_code=400, detail="PDF를 읽을 수 없습니다.") from exc
    return {
        "document_id": document["id"],
        "job_id": job["id"],
        "status": job["status"],
        "duplicate": duplicate,
        "page_count": document["page_count"],
    }


@router.get("/documents")
async def list_research_documents(request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    return {"items": await repository.list_documents()}


@router.get("/documents/{document_id}/evidence")
async def get_document_evidence(document_id: str, request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    if await repository.get_document(document_id) is None:
        raise HTTPException(status_code=404, detail="문서를 찾을 수 없습니다.")
    return {"document_id": document_id,
            "items": [_public_evidence(item) for item in await repository.get_evidence(document_id)]}


@router.get("/documents/{document_id}/pages/{page_number}/preview")
async def get_document_page_preview(document_id: str, page_number: int, request: Request) -> Response:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    settings = getattr(request.app.state, "settings", None)
    if repository is None or settings is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    document = await repository.get_document(document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="문서를 찾을 수 없습니다.")
    storage_ref = document.get("storage_ref", "")
    if not re.fullmatch(r"[0-9a-f]{64}\.pdf", storage_ref):
        raise HTTPException(status_code=404, detail="원본 PDF를 찾을 수 없습니다.")
    root = Path(settings.research_documents_path).resolve()
    pdf_path = (root / storage_ref).resolve()
    if pdf_path.parent != root:
        raise HTTPException(status_code=404, detail="원본 PDF를 찾을 수 없습니다.")
    try:
        image = await asyncio.to_thread(
            render_pdf_page_preview, pdf_path, page_number, document["sha256"],
        )
    except ValueError as exc:
        if str(exc) == "source_hash_mismatch":
            raise HTTPException(status_code=409, detail="저장된 PDF가 원본 해시와 일치하지 않습니다.") from exc
        raise HTTPException(status_code=404, detail="PDF 페이지를 찾을 수 없습니다.") from exc
    except OSError as exc:
        raise HTTPException(status_code=409, detail="저장된 PDF 원본을 읽을 수 없습니다.") from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail="PDF 페이지 미리보기를 만들 수 없습니다.") from exc
    return Response(
        content=image,
        media_type="image/png",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@router.patch("/evidence/{evidence_id}")
async def review_document_evidence(
    evidence_id: int, payload: EvidenceReviewRequest, request: Request
) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    if payload.validation_status == "rejected" and not (payload.note or "").strip():
        raise HTTPException(status_code=422, detail="제외 사유를 검토 메모에 입력하세요.")
    try:
        item = await repository.update_evidence_review(
            evidence_id,
            validation_status=payload.validation_status,
            corrected_text=payload.corrected_text,
            note=payload.note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="페이지 근거를 찾을 수 없습니다.")
    return {"item": _public_evidence(item)}


@router.get("/evidence/{evidence_id}/history")
async def get_document_evidence_history(evidence_id: int, request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    if await repository.get_evidence_item(evidence_id) is None:
        raise HTTPException(status_code=404, detail="페이지 근거를 찾을 수 없습니다.")
    return {
        "evidence_id": evidence_id,
        "items": await repository.get_evidence_history(evidence_id),
    }


@router.get("/jobs/{job_id}")
async def get_research_job(job_id: str, request: Request) -> dict:
    _require_local(request)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    job = await repository.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="연구 작업을 찾을 수 없습니다.")
    result = _public_job(job)
    document = await repository.get_document(job["input_ref"]) if job["type"] == "pdf_extract" else None
    result["retryable"] = (
        job["type"] == "pdf_extract" and job["status"] in {"failed", "cancelled"}
        and document is not None and document["job_id"] == job_id
    )
    return result


@router.post("/jobs/{job_id}/cancel", status_code=202)
async def cancel_research_job(job_id: str, request: Request) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    try:
        job = await repository.cancel_queued_pdf_job(job_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if job is None:
        raise HTTPException(status_code=404, detail="대기 중인 PDF 작업을 찾을 수 없습니다.")
    return {"job_id": job["id"], "status": job["status"]}


@router.post("/jobs/{job_id}/retry", status_code=202)
async def retry_research_job(
    job_id: str, payload: RetryJobRequest, request: Request
) -> dict:
    _require_local(request, mutation=True)
    repository = getattr(request.app.state, "research_repository", None)
    settings = getattr(request.app.state, "settings", None)
    if repository is None or settings is None:
        raise HTTPException(status_code=503, detail="연구 저장소가 준비되지 않았습니다.")
    previous = await repository.get_job(job_id)
    if previous is None:
        raise HTTPException(status_code=404, detail="연구 작업을 찾을 수 없습니다.")
    if previous["type"] != "pdf_extract":
        raise HTTPException(status_code=409, detail="이 작업 유형은 자동 재시도를 지원하지 않습니다.")
    document = await repository.get_document(previous["input_ref"])
    if document is None:
        raise HTTPException(status_code=404, detail="원본 PDF 문서를 찾을 수 없습니다.")
    pdf_path = Path(settings.research_documents_path) / document["storage_ref"]
    matches = await asyncio.to_thread(stored_pdf_matches, pdf_path, document["sha256"])
    if not matches:
        raise HTTPException(status_code=409, detail="저장된 PDF가 없거나 원본 해시와 일치하지 않아 재시도할 수 없습니다.")
    try:
        job = await repository.retry_failed_pdf_job(job_id, payload.idempotency_key)
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if job is None:
        raise HTTPException(status_code=409, detail="현재 실패 또는 취소 상태인 PDF 작업만 재시도할 수 있습니다.")
    return {"job_id": job["id"], "status": job["status"], "retry_of": job_id}
