from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from statistics import fmean


INDUSTRY_DIMENSIONS = (
    "long_term_demand",
    "profit_conversion",
    "supply_competition_risk",
    "entry_barriers",
    "policy_dependence",
    "outlook_revision",
)
INDUSTRY_RUBRIC_VERSION = "manual-equal-weight-v1"


@dataclass(frozen=True)
class IndustryClaim:
    evidence_id: int
    source_group: str
    dimension: str
    score: int
    validation_status: str
    published_at: datetime | None
    available_at: datetime | None


@dataclass(frozen=True)
class IndustryAssessment:
    as_of: datetime
    rubric_version: str
    dimension_scores: dict[str, float | None]
    growth_score: float | None
    coverage: int
    independent_source_count: int
    confidence_level: str
    conflicting_dimensions: tuple[str, ...]
    evidence_ids: tuple[int, ...]


def assess_industry(
    claims: list[IndustryClaim],
    *,
    as_of: datetime,
    rubric_version: str = INDUSTRY_RUBRIC_VERSION,
) -> IndustryAssessment:
    """Score only reviewed claims available by the cutoff; never infer missing values."""
    if as_of.tzinfo is None:
        raise ValueError("as_of must include a timezone.")
    if not rubric_version.strip():
        raise ValueError("rubric_version is required.")

    latest_by_source: dict[tuple[str, str], IndustryClaim] = {}
    for claim in claims:
        if claim.evidence_id < 1:
            raise ValueError("evidence_id must be positive.")
        if claim.dimension not in INDUSTRY_DIMENSIONS:
            raise ValueError(f"Unsupported industry dimension: {claim.dimension}")
        if isinstance(claim.score, bool) or claim.score not in {-2, -1, 0, 1, 2}:
            raise ValueError("Industry claim score must be an integer from -2 to 2.")
        if not claim.source_group.strip():
            raise ValueError("source_group is required to deduplicate evidence.")
        if claim.validation_status != "verified":
            continue
        if claim.published_at is None or claim.available_at is None:
            continue
        if claim.published_at.tzinfo is None or claim.available_at.tzinfo is None:
            raise ValueError("Evidence timestamps must include a timezone.")
        if claim.available_at < claim.published_at or claim.available_at > as_of:
            continue
        key = (claim.dimension, claim.source_group)
        previous = latest_by_source.get(key)
        if previous is None or (claim.available_at, claim.evidence_id) > (
            previous.available_at,
            previous.evidence_id,
        ):
            latest_by_source[key] = claim

    scores_by_dimension: dict[str, list[IndustryClaim]] = {
        dimension: [] for dimension in INDUSTRY_DIMENSIONS
    }
    for claim in latest_by_source.values():
        scores_by_dimension[claim.dimension].append(claim)

    dimension_scores: dict[str, float | None] = {}
    conflicts: list[str] = []
    for dimension in INDUSTRY_DIMENSIONS:
        dimension_claims = scores_by_dimension[dimension]
        if not dimension_claims:
            dimension_scores[dimension] = None
            continue
        dimension_scores[dimension] = round(
            fmean(claim.score for claim in dimension_claims), 4
        )
        positive = any(claim.score > 0 for claim in dimension_claims)
        negative = any(claim.score < 0 for claim in dimension_claims)
        if positive and negative:
            conflicts.append(dimension)

    coverage = sum(score is not None for score in dimension_scores.values())
    source_count = len({claim.source_group for claim in latest_by_source.values()})
    confidence_level = (
        "insufficient" if source_count == 0
        else "single_source" if source_count == 1
        else "cross_checked"
    )
    growth_score = (
        round(fmean(score for score in dimension_scores.values() if score is not None), 4)
        if coverage == len(INDUSTRY_DIMENSIONS)
        else None
    )
    evidence_ids = tuple(sorted(claim.evidence_id for claim in latest_by_source.values()))
    return IndustryAssessment(
        as_of=as_of,
        rubric_version=rubric_version,
        dimension_scores=dimension_scores,
        growth_score=growth_score,
        coverage=coverage,
        independent_source_count=source_count,
        confidence_level=confidence_level,
        conflicting_dimensions=tuple(conflicts),
        evidence_ids=evidence_ids,
    )
