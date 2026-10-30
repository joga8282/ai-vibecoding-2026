from datetime import date, timedelta
import math
from random import Random
import unittest

from app.research.model_candidate import CandidateDataInsufficient, train_candidate
from app.research.timeseries import IndustryScoreObservation, PriceBar


def rotating_leader_bars(days=500, symbols=8):
    start = date(2020, 1, 1)
    rows = []
    for index in range(days):
        day = start + timedelta(days=index)
        for symbol_index in range(symbols):
            phase = 2 * math.pi * (index + symbol_index * (days // symbols)) / 100
            price = 100 * math.exp(0.0005 * index + 0.12 * math.sin(phase))
            code = f"{symbol_index + 1:06d}"
            rows.append(PriceBar(code, "industry-x", day, price, day))
    return rows


def rotating_recovery_bars(days=180, symbols=8):
    rng = Random(47)
    prices = [100.0] * symbols
    rows = []
    start = date(2023, 1, 1)
    for index in range(days):
        day = start + timedelta(days=index)
        for symbol_index in range(symbols):
            leader_cycle = (index // 15 + symbol_index) % symbols
            drift = 0.004 if leader_cycle < 2 else -0.001
            prices[symbol_index] *= 1 + drift + rng.uniform(-0.025, 0.025)
            rows.append(PriceBar(
                f"{symbol_index + 1:06d}", "sector", day,
                prices[symbol_index], day,
            ))
    return rows


class ResearchModelCandidateTests(unittest.TestCase):
    def test_pdf_features_are_optional_explicit_and_candidate_only(self):
        result = train_candidate(
            rotating_leader_bars(), lookback=20, horizon=60,
            industry_assessments=[IndustryScoreObservation(
                "industry-x", date(2019, 12, 31), "rubric-v1", 0.75, 6, 3,
            )],
            include_pdf_features=True,
        )
        self.assertEqual(result.status, "candidate_only")
        self.assertEqual(result.feature_names[-2:], (
            "industry_outlook_score", "industry_outlook_source_count",
        ))
        self.assertTrue(result.artifact["pdf_features_included"])
        self.assertIn("-pdf-candidate-v1", result.model_version)

    def test_pdf_feature_training_fails_closed_without_assessments(self):
        with self.assertRaises(CandidateDataInsufficient):
            train_candidate(
                rotating_leader_bars(), lookback=20, horizon=60,
                include_pdf_features=True,
            )

    def test_candidate_uses_purged_time_splits_and_never_activates(self):
        result = train_candidate(rotating_leader_bars(), lookback=20, horizon=60)
        self.assertEqual(result.status, "candidate_only")
        self.assertGreaterEqual(result.train_samples, 30)
        self.assertGreaterEqual(result.validation_samples, 10)
        self.assertGreaterEqual(result.test_samples, 10)
        self.assertEqual(result.feature_names, ("lookback_return", "volatility", "relative_return", "industry_gap"))
        self.assertEqual(result.artifact["status"], "candidate_only")
        self.assertEqual(len(result.artifact_sha256), 64)
        self.assertTrue(0 <= result.test_accuracy <= 1)
        self.assertTrue(0 <= result.test_top_k_precision <= 1)

    def test_insufficient_data_fails_closed(self):
        with self.assertRaises(CandidateDataInsufficient):
            train_candidate(rotating_leader_bars(days=100), lookback=20, horizon=60)

    def test_recovery_candidate_uses_separate_target_and_stays_inactive(self):
        result = train_candidate(
            rotating_recovery_bars(), task="laggard_recovery",
            lookback=10, horizon=5,
            minimum_train_samples=10, minimum_evaluation_samples=3,
        )
        self.assertEqual(result.model_version, "logistic-laggard-recovery-candidate-v1")
        self.assertEqual(result.status, "candidate_only")
        self.assertEqual(result.artifact["task"], "laggard_recovery")
        self.assertEqual(result.artifact["status"], "candidate_only")
        self.assertGreaterEqual(result.train_samples, 10)
        self.assertGreaterEqual(result.validation_samples, 3)
        self.assertGreaterEqual(result.test_samples, 3)
        self.assertTrue(0 <= result.test_accuracy <= 1)
        self.assertTrue(0 <= result.test_top_k_precision <= 1)

    def test_recovery_candidate_fails_closed_when_splits_are_too_small(self):
        with self.assertRaises(CandidateDataInsufficient):
            train_candidate(
                rotating_recovery_bars(days=45), task="laggard_recovery",
                lookback=10, horizon=20,
            )


if __name__ == "__main__":
    unittest.main()
