"""Stage-one analyzer contract and deterministic local retrieval baseline."""
from __future__ import annotations

import re
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.research.taxonomy import INDUSTRIES, RUBRIC, RUBRIC_VERSION, SCORE_ANCHORS, TAXONOMY_VERSION


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourcePage(StrictModel):
    page: int = Field(ge=1, le=300)
    text: str = Field(max_length=200_000)


class CompanyReference(StrictModel):
    symbol: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=2, max_length=100)
    aliases: list[str] = Field(default_factory=list, max_length=20)


class AnalyzerInput(StrictModel):
    pages: list[SourcePage] = Field(min_length=1, max_length=20)
    companies: list[CompanyReference] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def validate_input(self):
        if len({p.page for p in self.pages}) != len(self.pages):
            raise ValueError("Duplicate page numbers are not permitted.")
        if sum(len(p.text) for p in self.pages) > 200_000:
            raise ValueError("Analyzer input is limited to 200,000 characters.")
        if any(len(a) < 2 or len(a) > 100 for c in self.companies for a in c.aliases):
            raise ValueError("Company aliases must contain 2 to 100 characters.")
        return self


class Quote(StrictModel):
    page: int = Field(ge=1, le=300)
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=200_000)


class Candidate(StrictModel):
    kind: Literal["industry", "company", "dimension"]
    identifier: str
    label: str
    quote: Quote
    review_status: Literal["needs_review"] = "needs_review"
    suggested_score: None = None


class AnalyzerResult(StrictModel):
    provider: str
    version: str
    taxonomy_version: str = TAXONOMY_VERSION
    rubric_version: str = RUBRIC_VERSION
    candidates: list[Candidate]
    limitations: list[str]
    external_transmission: Literal[False] = False
    human_verified: Literal[False] = False
    truncated: bool = False


class DocumentAnalyzer(Protocol):
    def analyze(self, payload: AnalyzerInput) -> AnalyzerResult: ...


def _contains(text: str, alias: str) -> bool:
    if alias.isascii():
        return bool(re.search(r"(?<![A-Za-z0-9_])" + re.escape(alias) + r"(?![A-Za-z0-9_])", text, flags=re.I))
    return alias.casefold() in text.casefold()


def validate_quotes(result: AnalyzerResult, pages: list[SourcePage], companies: list[CompanyReference] | None = None) -> None:
    originals = {p.page: p.text for p in pages}
    allowed = {x["id"] for x in INDUSTRIES}
    dimensions = {x["dimension"] for x in RUBRIC}
    for item in result.candidates:
        quote = item.quote
        original = originals.get(quote.page)
        if original is None or quote.end <= quote.start or quote.end > len(original) or original[quote.start:quote.end] != quote.text:
            raise ValueError("Analyzer quote does not match its source page and offsets.")
        if item.kind == "industry" and item.identifier not in allowed:
            raise ValueError("Unknown industry identifier.")
        if item.kind == "dimension" and item.identifier not in dimensions:
            raise ValueError("Unknown assessment dimension.")
        if item.kind == "company" and companies is not None and item.identifier not in {x.symbol for x in companies}:
            raise ValueError("Company identifier is not in the supplied reference catalog.")


class LocalRulesAnalyzer:
    """Find explicit mentions only. Never infer company exposure, sentiment or scores."""

    def analyze(self, payload: AnalyzerInput) -> AnalyzerResult:
        candidates = []
        for page in payload.pages:
            spans = ((start,min(start+2000,match.end())) for match in re.finditer(r"[^\n。!?]+[。!?]?",page.text)
                     for start in range(match.start(),match.end(),2000))
            for start, end in spans:
                text = page.text[start:end]
                if not text.strip():
                    continue
                quote = Quote(page=page.page, start=start, end=end, text=text)
                industries = [x for x in INDUSTRIES if any(_contains(text, a) for a in x["aliases"])]
                candidates.extend(Candidate(kind="industry", identifier=x["id"], label=x["name"], quote=quote) for x in industries)
                for company in payload.companies:
                    if any(_contains(text, a) for a in [company.name, *company.aliases]):
                        candidates.append(Candidate(kind="company", identifier=company.symbol, label=company.name, quote=quote))
                if industries:
                    candidates.extend(Candidate(kind="dimension", identifier=x["dimension"], label=x["name"], quote=quote)
                                      for x in RUBRIC if any(_contains(text, a) for a in x["terms"]))
                if len(candidates) >= 1000:
                    break
            if len(candidates) >= 1000:
                break
        result = AnalyzerResult(
            provider="local_rules", version="explicit-mentions-v1", candidates=candidates[:1000], truncated=len(candidates)>=1000,
            limitations=["직접 언급 후보 검색용 기준선입니다. 문맥·부정·기업 사업연결 판단과 자동 점수는 3~4단계 대상입니다.",
                         "발행일·공개일은 추정하지 않습니다. 기업 식별은 제공된 기준정보만 사용합니다."],
        )
        validate_quotes(result, payload.pages, payload.companies)
        return result


def analyzer_contract() -> dict:
    return {"taxonomy_version": TAXONOMY_VERSION, "industries": INDUSTRIES,
            "rubric_version": RUBRIC_VERSION, "rubric": RUBRIC, "score_anchors": SCORE_ANCHORS,
            "provider": "local_rules", "semantic_provider": "not_configured",
            "external_transmission": False, "automatic_scoring": False,
            "input_schema": AnalyzerInput.model_json_schema(), "output_schema": AnalyzerResult.model_json_schema()}
