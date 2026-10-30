"""Candidate-only chronological evaluation; no model activation or trading hooks."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from hashlib import sha256
import json
import math
from typing import Iterable

from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
import sklearn

from app.research.timeseries import (
    IndustryScoreObservation, PriceBar, build_forward_labels, build_point_in_time_features,
    build_recovery_labels, validate_bars,
)


FEATURE_NAMES = ("lookback_return", "volatility", "relative_return", "industry_gap")
MODEL_CANDIDATE_VERSION = "logistic-leader-candidate-v1"
RECOVERY_MODEL_CANDIDATE_VERSION = "logistic-laggard-recovery-candidate-v1"
PDF_FEATURE_NAMES = FEATURE_NAMES + ("industry_outlook_score", "industry_outlook_source_count")


@dataclass(frozen=True)
class CandidateEvaluation:
    status: str
    model_version: str
    library_version: str
    lookback: int
    horizon: int
    train_samples: int
    validation_samples: int
    test_samples: int
    train_positive_rate: float
    validation_accuracy: float
    validation_top_k_precision: float
    test_accuracy: float
    test_top_k_precision: float
    feature_names: tuple[str, ...]
    artifact: dict
    artifact_sha256: str


class CandidateDataInsufficient(ValueError):
    pass


def _accuracy(labels: list[bool], predictions: list[int]) -> float:
    return round(sum(int(actual) == predicted for actual, predicted in zip(labels, predictions)) / len(labels), 6)


def _top_k_precision(labels: list[bool], scores: list[float]) -> float:
    count = max(1, math.ceil(len(labels) * 0.2))
    selected = sorted(range(len(scores)), key=lambda index: (-scores[index], index))[:count]
    return round(sum(labels[index] for index in selected) / count, 6)


def train_candidate(
    bars: Iterable[PriceBar], *, lookback: int = 60, horizon: int = 60,
    fee_rate: float = 0.0015, slippage_rate: float = 0.0005,
    minimum_train_samples: int = 30, minimum_evaluation_samples: int = 10,
    task: str = "leader", leaders_per_industry: int = 1,
    industry_assessments: Iterable[IndustryScoreObservation] = (),
    include_pdf_features: bool = False,
    max_industry_assessment_age_days: int = 550,
) -> CandidateEvaluation:
    """Fit a leader or laggard-recovery model candidate on purged chronological rows."""
    rows = validate_bars(bars)
    if lookback < 2 or horizon < 5:
        raise ValueError("lookback must be >=2 and horizon must be >=5")
    if task not in {"leader", "laggard_recovery"}:
        raise ValueError("task must be leader or laggard_recovery")
    target_name = "leader" if task == "leader" else "recovered"
    if task == "leader":
        labels = build_forward_labels(
            rows, horizon=horizon, top_fraction=0.2,
            fee_rate=fee_rate, slippage_rate=slippage_rate,
        )
    else:
        labels = build_recovery_labels(
            rows, lookback=lookback, horizon=horizon,
            leaders_per_industry=leaders_per_industry,
            fee_rate=fee_rate, slippage_rate=slippage_rate,
        )
    if not labels:
        raise CandidateDataInsufficient("No matured forward labels are available for this task.")
    data_available_cutoff = max(bar.available_at for bar in rows)
    labels = [label for label in labels if label.available_at <= data_available_cutoff]
    if not labels:
        raise CandidateDataInsufficient("Forward labels have not matured within the available snapshot.")

    assessment_rows = tuple(industry_assessments)
    feature_names = PDF_FEATURE_NAMES if include_pdf_features else FEATURE_NAMES
    if include_pdf_features and not assessment_rows:
        raise CandidateDataInsufficient("PDF industry features require reviewed industry assessments.")
    feature_rows = {}
    for as_of in sorted({item.day for item in rows}):
        for feature in build_point_in_time_features(
            rows, as_of=as_of, lookback=lookback,
            industry_assessments=assessment_rows if include_pdf_features else (),
            max_industry_assessment_age_days=max_industry_assessment_age_days,
        ):
            values = [feature.lookback_return, feature.volatility, feature.relative_return, feature.industry_gap]
            if include_pdf_features:
                if feature.industry_outlook_score is None:
                    continue
                values.extend((feature.industry_outlook_score, float(feature.industry_outlook_source_count)))
            feature_rows[(feature.symbol, as_of)] = [
                *values,
            ]
    joined = [
        (label, feature_rows.get((label.symbol, label.as_of)))
        for label in labels
    ]
    joined = [(label, features) for label, features in joined if features is not None]
    unique_dates = sorted({label.as_of for label, _ in joined})
    if len(unique_dates) < 10:
        raise CandidateDataInsufficient("Too few distinct point-in-time dates for chronological evaluation.")
    validation_start = unique_dates[int(len(unique_dates) * 0.6)]
    test_start = unique_dates[int(len(unique_dates) * 0.8)]
    train = [(label, values) for label, values in joined if label.as_of < validation_start and label.available_at < validation_start]
    validation = [(label, values) for label, values in joined if validation_start <= label.as_of < test_start and label.available_at < test_start]
    test = [(label, values) for label, values in joined if label.as_of >= test_start]
    if len(train) < minimum_train_samples or len(validation) < minimum_evaluation_samples or len(test) < minimum_evaluation_samples:
        raise CandidateDataInsufficient(
            f"Purged splits are too small: train={len(train)}, validation={len(validation)}, test={len(test)}."
        )
    y_train = [getattr(label, target_name) for label, _ in train]
    if len(set(y_train)) < 2:
        raise CandidateDataInsufficient("Training split must contain both positive and negative labels.")
    model = make_pipeline(
        StandardScaler(),
        LogisticRegression(max_iter=500, solver="lbfgs", random_state=0),
    )
    model.fit([values for _, values in train], y_train)

    def evaluate(split):
        labels_actual = [getattr(label, target_name) for label, _ in split]
        values = [features for _, features in split]
        probs = model.predict_proba(values)[:, 1].tolist()
        preds = [int(prob >= 0.5) for prob in probs]
        return _accuracy(labels_actual, preds), _top_k_precision(labels_actual, probs)

    validation_accuracy, validation_topk = evaluate(validation)
    test_accuracy, test_topk = evaluate(test)
    scaler = model.named_steps["standardscaler"]
    classifier = model.named_steps["logisticregression"]
    model_version = MODEL_CANDIDATE_VERSION if task == "leader" else RECOVERY_MODEL_CANDIDATE_VERSION
    if include_pdf_features:
        model_version = model_version.removesuffix("-v1") + "-pdf-candidate-v1"
    artifact = {
        "task": task,
        "model_version": model_version,
        "feature_names": list(feature_names),
        "pdf_features_included": include_pdf_features,
        "mean": [float(x) for x in scaler.mean_],
        "scale": [float(x) for x in scaler.scale_],
        "coefficients": [float(x) for x in classifier.coef_[0]],
        "intercept": float(classifier.intercept_[0]),
        "decision_threshold": 0.5,
        "status": "candidate_only",
        "training_rows_sha256": sha256(json.dumps(
            [[label.symbol, label.as_of.isoformat(), getattr(label, target_name)] for label, _ in train],
            separators=(",", ":"),
        ).encode()).hexdigest(),
    }
    artifact_hash = sha256(json.dumps(artifact, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return CandidateEvaluation(
        status="candidate_only", model_version=model_version,
        library_version=sklearn.__version__, lookback=lookback, horizon=horizon,
        train_samples=len(train), validation_samples=len(validation), test_samples=len(test),
        train_positive_rate=round(sum(y_train) / len(y_train), 6),
        validation_accuracy=validation_accuracy, validation_top_k_precision=validation_topk,
        test_accuracy=test_accuracy, test_top_k_precision=test_topk,
        feature_names=feature_names, artifact=artifact, artifact_sha256=artifact_hash,
    )
