from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime


_KRX_COMMON_SHARE_SYMBOL = re.compile(r"^\d{6}$")


@dataclass(frozen=True)
class MappingEvidence:
    evidence_id: int
    validation_status: str
    available_at: datetime | None


@dataclass(frozen=True)
class CompanyMapping:
    symbol: str
    industry_id: str
    reviewed_status: str
    evidence: tuple[MappingEvidence, ...]
    as_of: datetime
    disclosed_exposure_ratio: float | None = None
    exposure_evidence_id: int | None = None


@dataclass(frozen=True)
class MappingDecision:
    symbol: str
    industry_id: str
    as_of: datetime
    eligible: bool
    reason_codes: tuple[str, ...]
    evidence_ids: tuple[int, ...]
    disclosed_exposure_ratio: float | None


def evaluate_company_mapping(mapping: CompanyMapping) -> MappingDecision:
    if not _KRX_COMMON_SHARE_SYMBOL.fullmatch(mapping.symbol):
        raise ValueError("symbol must be a six-digit Korean common-share code.")
    if not mapping.industry_id.strip():
        raise ValueError("industry_id is required.")
    if mapping.as_of.tzinfo is None:
        raise ValueError("as_of must include a timezone.")

    reasons: list[str] = []
    if mapping.reviewed_status != "verified":
        reasons.append("mapping_not_verified")
    usable_evidence: list[MappingEvidence] = []
    for item in mapping.evidence:
        if item.evidence_id < 1:
            raise ValueError("evidence_id must be positive.")
        if item.validation_status != "verified" or item.available_at is None:
            continue
        if item.available_at.tzinfo is None:
            raise ValueError("Evidence timestamps must include a timezone.")
        if item.available_at <= mapping.as_of:
            usable_evidence.append(item)
    if not usable_evidence:
        reasons.append("no_verified_point_in_time_evidence")

    exposure_ratio = mapping.disclosed_exposure_ratio
    if exposure_ratio is not None:
        if not 0 <= exposure_ratio <= 1:
            raise ValueError("disclosed_exposure_ratio must be between 0 and 1.")
        if mapping.exposure_evidence_id not in {
            item.evidence_id for item in usable_evidence
        }:
            reasons.append("exposure_not_supported_by_available_evidence")

    return MappingDecision(
        symbol=mapping.symbol,
        industry_id=mapping.industry_id,
        as_of=mapping.as_of,
        eligible=not reasons,
        reason_codes=tuple(reasons),
        evidence_ids=tuple(sorted({item.evidence_id for item in usable_evidence})),
        disclosed_exposure_ratio=(exposure_ratio if not reasons else None),
    )
