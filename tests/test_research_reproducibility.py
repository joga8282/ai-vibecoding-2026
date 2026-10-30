from __future__ import annotations

import json
import unittest
from pathlib import Path
from uuid import uuid4

from app.research.reproducibility import build_manifest, compare_manifests, main


class ResearchReproducibilityTest(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        suffix = uuid4().hex
        self.source = root / f".repro-test-{suffix}.csv"
        self.metrics = root / f".repro-test-{suffix}.json"
        self.manifests = [root / f".repro-test-{suffix}-{index}.json" for index in range(2)]

    def tearDown(self):
        self.source.unlink(missing_ok=True)
        self.metrics.unlink(missing_ok=True)
        for path in self.manifests:
            path.unlink(missing_ok=True)

    def test_same_inputs_and_metrics_within_tolerance_pass(self):
        self.source.write_text("day,close\n2025-01-01,100\n", encoding="utf-8")
        first = build_manifest(Path(__file__).resolve().parents[1], {"prices.csv": self.source}, {"return": 0.1})
        second = json.loads(json.dumps(first))
        second["metrics"]["return"] = 0.10001
        self.assertEqual(compare_manifests(first, second, tolerance=0.0001), [])

    def test_input_hash_runtime_and_out_of_tolerance_metrics_fail(self):
        self.source.write_text("first", encoding="utf-8")
        first = build_manifest(Path(__file__).resolve().parents[1], {"prices.csv": self.source}, {"score": 1.0})
        self.source.write_text("changed", encoding="utf-8")
        second = build_manifest(Path(__file__).resolve().parents[1], {"prices.csv": self.source}, {"score": 1.1})
        second["runtime"]["platform"] = "other"
        differences = compare_manifests(first, second, tolerance=0.01)
        self.assertIn("inputs differs", differences)
        self.assertIn("runtime differs", differences)
        self.assertTrue(any("metric 'score' differs" in item for item in differences))

    def test_rejects_nonportable_input_labels_and_negative_tolerance(self):
        with self.assertRaises(ValueError):
            compare_manifests({}, {}, tolerance=-1)
        with self.assertRaises(ValueError):
            compare_manifests({}, {}, tolerance=float("nan"))
        self.source.write_text("data", encoding="utf-8")
        with self.assertRaises(ValueError):
            build_manifest(Path(__file__).resolve().parents[1], {"../prices.csv": self.source})

    def test_cli_creates_and_compares_portable_manifests(self):
        self.source.write_text("synthetic-input", encoding="utf-8")
        self.metrics.write_text('{"score": 0.5}', encoding="utf-8")
        for output in self.manifests:
            self.assertEqual(main([
                "create", "--input", f"prices={self.source}", "--metrics", str(self.metrics),
                "--output", str(output),
            ]), 0)
        self.assertEqual(main(["compare", str(self.manifests[0]), str(self.manifests[1])]), 0)

    def test_ocr_model_and_nonfinite_metric_differences_fail(self):
        left = {"ocr_models": {"kor.traineddata": "a"}, "metrics": {"score": float("nan")}}
        right = {"ocr_models": {"kor.traineddata": "b"}, "metrics": {"score": 1.0}}
        differences = compare_manifests(left, right)
        self.assertIn("ocr_models differs", differences)
        self.assertIn("metric 'score' must be finite", differences)


if __name__ == "__main__":
    unittest.main()
