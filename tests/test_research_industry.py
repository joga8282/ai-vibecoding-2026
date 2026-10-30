from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from app.research.company_mapping import (
    CompanyMapping,
    MappingDecision,
    MappingEvidence,
    evaluate_company_mapping,
)
from app.research.industry import (
    INDUSTRY_DIMENSIONS,
    IndustryClaim,
    assess_industry,
)
from app.research.universe import (
    CandidateCheck,
    UniverseLimitExceeded,
    build_universe_snapshot,
)


NOW = datetime(2026, 10, 30, 9, tzinfo=timezone.utc)


class IndustryAssessmentTest(unittest.TestCase):
    def test_scores_complete_reviewed_data_without_counting_duplicate_sources(self):
        claims = [
            IndustryClaim(
                evidence_id=index,
                source_group="report-a",
                dimension=dimension,
                score=1,
                validation_status="verified",
                published_at=NOW - timedelta(days=10),
                available_at=NOW - timedelta(days=10),
            )
            for index, dimension in enumerate(INDUSTRY_DIMENSIONS, start=1)
        ]
        claims.extend(
            [
                IndustryClaim(7, "report-b", INDUSTRY_DIMENSIONS[0], -1, "verified", NOW, NOW),
                IndustryClaim(8, "report-b", INDUSTRY_DIMENSIONS[0], -1, "verified", NOW, NOW),
                IndustryClaim(9, "future-report", INDUSTRY_DIMENSIONS[1], 2, "verified", NOW + timedelta(days=1), NOW + timedelta(days=1)),
                IndustryClaim(10, "pending-report", INDUSTRY_DIMENSIONS[2], 2, "pending", NOW, NOW),
            ]
        )

        result = assess_industry(claims, as_of=NOW)

        self.assertEqual(result.coverage, len(INDUSTRY_DIMENSIONS))
        self.assertEqual(result.independent_source_count, 2)
        self.assertEqual(result.confidence_level, "cross_checked")
        self.assertEqual(result.dimension_scores[INDUSTRY_DIMENSIONS[0]], 0.0)
        self.assertAlmostEqual(result.growth_score, 5 / 6, places=4)
        self.assertIn(INDUSTRY_DIMENSIONS[0], result.conflicting_dimensions)
        self.assertNotIn(9, result.evidence_ids)
        self.assertNotIn(10, result.evidence_ids)

    def test_missing_dimension_does_not_turn_into_zero_or_a_total_score(self):
        claim = IndustryClaim(1, "report-a", INDUSTRY_DIMENSIONS[0], 2, "verified", NOW, NOW)

        result = assess_industry([claim], as_of=NOW)

        self.assertIsNone(result.growth_score)
        self.assertIsNone(result.dimension_scores[INDUSTRY_DIMENSIONS[1]])
        self.assertEqual(result.confidence_level, "single_source")

    def test_naive_cutoff_is_rejected(self):
        with self.assertRaises(ValueError):
            assess_industry([], as_of=datetime(2026, 10, 30))


class CompanyMappingTest(unittest.TestCase):
    def test_only_verified_point_in_time_evidence_can_confirm_mapping(self):
        result = evaluate_company_mapping(
            CompanyMapping(
                symbol="005930",
                industry_id="semiconductors",
                reviewed_status="verified",
                evidence=(
                    MappingEvidence(1, "verified", NOW - timedelta(days=2)),
                    MappingEvidence(2, "verified", NOW + timedelta(days=2)),
                    MappingEvidence(3, "extracted", NOW - timedelta(days=1)),
                ),
                as_of=NOW,
                disclosed_exposure_ratio=0.25,
                exposure_evidence_id=1,
            )
        )

        self.assertTrue(result.eligible)
        self.assertEqual(result.evidence_ids, (1,))
        self.assertEqual(result.disclosed_exposure_ratio, 0.25)

    def test_unverified_or_unsupported_mapping_is_excluded(self):
        result = evaluate_company_mapping(
            CompanyMapping(
                symbol="000660",
                industry_id="semiconductors",
                reviewed_status="pending",
                evidence=(MappingEvidence(1, "extracted", NOW),),
                as_of=NOW,
            )
        )

        self.assertFalse(result.eligible)
        self.assertIn("mapping_not_verified", result.reason_codes)
        self.assertIn("no_verified_point_in_time_evidence", result.reason_codes)

    def test_disclosed_exposure_requires_a_cited_available_fact(self):
        decision = evaluate_company_mapping(
            CompanyMapping(
                symbol="000660",
                industry_id="semiconductors",
                reviewed_status="verified",
                evidence=(MappingEvidence(1, "verified", NOW),),
                as_of=NOW,
                disclosed_exposure_ratio=0.25,
                exposure_evidence_id=2,
            )
        )

        self.assertFalse(decision.eligible)
        self.assertIn("exposure_not_supported_by_available_evidence", decision.reason_codes)


class UniverseSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.verified_mapping = MappingDecision(
            "005930", "semiconductors", NOW, True, (), (1,), None
        )

    def test_incomplete_or_unverified_candidates_are_not_included(self):
        candidates = [
            CandidateCheck("005930", self.verified_mapping, True, True, True, True, True, NOW),
            CandidateCheck("000660", MappingDecision("000660", "semis", NOW, False, ("mapping_not_verified",), (), None), True, True, True, True, True, NOW),
            CandidateCheck("035420", MappingDecision("035420", "internet", NOW, True, (), (3,), None), True, None, True, True, True, NOW),
        ]

        snapshot = build_universe_snapshot(candidates, as_of=NOW)

        self.assertEqual(snapshot.eligible_symbols, ("005930",))
        self.assertEqual(snapshot.exclusions["000660"], ("mapping_not_verified",))
        self.assertEqual(snapshot.exclusions["035420"], ("liquidity_pass_unknown",))

    def test_limit_never_implicitly_truncates_eligible_symbols(self):
        candidates = [
            CandidateCheck(f"{symbol:06d}", MappingDecision(f"{symbol:06d}", "industry", NOW, True, (), (1,), None), True, True, True, True, True, NOW)
            for symbol in range(100001, 100102)
        ]

        with self.assertRaises(UniverseLimitExceeded):
            build_universe_snapshot(candidates, as_of=NOW)

    def test_duplicate_symbols_are_rejected(self):
        candidate = CandidateCheck("005930", self.verified_mapping, True, True, True, True, True, NOW)
        with self.assertRaises(ValueError):
            build_universe_snapshot([candidate, candidate], as_of=NOW)

    def test_future_mapping_and_candidate_data_are_excluded(self):
        future_mapping = MappingDecision(
            "005930", "semiconductors", NOW + timedelta(days=1), True, (), (1,), None
        )
        candidate = CandidateCheck(
            "005930", future_mapping, True, True, True, True, True, NOW + timedelta(days=1)
        )

        snapshot = build_universe_snapshot([candidate], as_of=NOW)

        self.assertEqual(snapshot.eligible_symbols, ())
        self.assertIn("mapping_after_snapshot", snapshot.exclusions["005930"])
        self.assertIn("candidate_data_after_snapshot", snapshot.exclusions["005930"])


if __name__ == "__main__":
    unittest.main()
