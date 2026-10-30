"""Offline measurements for labeled retrieval samples, never a performance forecast."""
from __future__ import annotations

from app.research.analyzer_provider import AnalyzerInput, LocalRulesAnalyzer, validate_quotes


def evaluate_retrieval_cases(cases: list[dict]) -> dict:
    if not cases:
        raise ValueError("At least one labeled evaluation case is required.")
    totals = {kind: {"correct":0,"predicted":0,"expected":0} for kind in ("industry","company")}
    quotes = 0
    for case in cases:
        payload = AnalyzerInput.model_validate(case["input"])
        result = LocalRulesAnalyzer().analyze(payload)
        validate_quotes(result, payload.pages, payload.companies)
        quotes += len(result.candidates)
        for kind, key in (("industry","industries"),("company","companies")):
            predicted = {x.identifier for x in result.candidates if x.kind == kind}
            expected = set(case[key])
            totals[kind]["correct"] += len(predicted & expected)
            totals[kind]["predicted"] += len(predicted)
            totals[kind]["expected"] += len(expected)
    for total in totals.values():
        total["precision"] = total["correct"]/total["predicted"] if total["predicted"] else None
        total["recall"] = total["correct"]/total["expected"] if total["expected"] else None
    return {"provider":"local_rules", "version":"explicit-mentions-v1", "case_count":len(cases),
            "metrics":totals, "source_matched_quotes":quotes,
            "semantic_quality_evaluated":False, "financial_performance_evaluated":False,
            "scope":"Explicit mention retrieval on the supplied labeled sample only."}
