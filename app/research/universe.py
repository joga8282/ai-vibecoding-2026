from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from app.research.company_mapping import MappingDecision


UNIVERSE_RULE_VERSION = "eligibility-v1"
_KRX_COMMON_SHARE_SYMBOL = re.compile(r"^\d{6}$")
_CHECKS = (
    ("investable", "not_investable"),
    ("liquidity_pass", "liquidity_failed"),
    ("listing_history_pass", "insufficient_listing_history"),
    ("not_suspended", "trading_suspended"),
    ("financials_pass", "financial_conditions_failed"),
)


class UniverseLimitExceeded(ValueError):
    pass


@dataclass(frozen=True)
class CandidateCheck:
    symbol: str
    mapping: MappingDecision
    investable: bool | None
    liquidity_pass: bool | None
    listing_history_pass: bool | None
    not_suspended: bool | None
    financials_pass: bool | None
    data_available_at: datetime | None = None


@dataclass(frozen=True)
class UniverseSnapshot:
    as_of: datetime
    rule_version: str
    eligible_symbols: tuple[str, ...]
    exclusions: dict[str, tuple[str, ...]]


def build_universe_snapshot(
    candidates: list[CandidateCheck],
    *,
    as_of: datetime,
    rule_version: str = UNIVERSE_RULE_VERSION,
    limit: int = 100,
) -> UniverseSnapshot:
    if as_of.tzinfo is None:
        raise ValueError("as_of must include a timezone.")
    if not rule_version.strip():
        raise ValueError("rule_version is required.")
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100.")

    seen: set[str] = set()
    eligible: list[str] = []
    exclusions: dict[str, tuple[str, ...]] = {}
    for candidate in candidates:
        if not _KRX_COMMON_SHARE_SYMBOL.fullmatch(candidate.symbol):
            raise ValueError("symbol must be a six-digit Korean common-share code.")
        if candidate.symbol in seen:
            raise ValueError(f"Duplicate candidate symbol: {candidate.symbol}")
        seen.add(candidate.symbol)
        reasons: list[str] = []
        if candidate.mapping.as_of.tzinfo is None:
            raise ValueError("Mapping as_of must include a timezone.")
        if candidate.mapping.as_of > as_of:
            reasons.append("mapping_after_snapshot")
        if candidate.mapping.symbol != candidate.symbol or not candidate.mapping.eligible:
            reasons.extend(candidate.mapping.reason_codes or ("mapping_not_verified",))
        if candidate.data_available_at is None:
            reasons.append("candidate_data_as_of_unknown")
        elif candidate.data_available_at.tzinfo is None:
            raise ValueError("Candidate data timestamp must include a timezone.")
        elif candidate.data_available_at > as_of:
            reasons.append("candidate_data_after_snapshot")
        for attribute, failure_reason in _CHECKS:
            value = getattr(candidate, attribute)
            if value is None:
                reasons.append(f"{attribute}_unknown")
            elif value is False:
                reasons.append(failure_reason)
        if reasons:
            exclusions[candidate.symbol] = tuple(sorted(set(reasons)))
        else:
            eligible.append(candidate.symbol)

    eligible.sort()
    if len(eligible) > limit:
        raise UniverseLimitExceeded(
            f"{len(eligible)} candidates pass eligibility; limit is {limit}. "
            "Apply an explicit, versioned selection rule instead of truncating implicitly."
        )
    return UniverseSnapshot(
        as_of=as_of,
        rule_version=rule_version,
        eligible_symbols=tuple(eligible),
        exclusions=exclusions,
    )
