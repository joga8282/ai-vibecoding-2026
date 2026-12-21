"""Pre-declared daily swing rule strategies and purged walk-forward 2D LightGBM."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

ROOT_DIR = Path(__file__).resolve().parents[2]
LGB_LIB = ROOT_DIR / ".tools" / "jev-integration-libs"
if LGB_LIB.exists() and str(LGB_LIB) not in sys.path:
    sys.path.insert(0, str(LGB_LIB))

import lightgbm as lgb  # noqa: E402

from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from engine import ExitPolicy  # noqa: E402
from features import FEATURE_NAMES, build_forward_net_returns  # noqa: E402

# Semi-annual walk-forward OOS folds (4.5 years total, includes full recent 3-year slice)
WALK_FOLDS: Tuple[Tuple[str, str], ...] = (
    ("2022-07-01", "2022-12-31"),
    ("2023-01-01", "2023-06-30"),
    ("2023-07-01", "2023-12-31"),
    ("2024-01-01", "2024-06-30"),
    ("2024-07-01", "2024-12-31"),
    ("2025-01-01", "2025-06-30"),
    ("2025-07-01", "2025-12-31"),
    ("2026-01-01", "2026-06-30"),
    ("2026-07-01", "2026-12-18"),
)

EVAL_PERIODS: Dict[str, Tuple[str, str]] = {
    "full_4.5y": ("2022-07-01", "2026-12-18"),
    "recent_3y": ("2023-12-19", "2026-12-18"),
}

POLICY_FIXED_TP = ExitPolicy(
    name="fixed_tp5_sl3",
    stop_loss_pct=0.03,
    take_profit_pct=0.05,
    trailing_stop_pct=None,
    trailing_activate_pct=0.0,
    exit_below_ma20_after_days=None,
    max_hold_days=20,
    max_positions=5,
)

POLICY_SWING_TRAIL = ExitPolicy(
    name="sl7_trail10_act5_max60",
    stop_loss_pct=0.07,
    take_profit_pct=None,
    trailing_stop_pct=0.10,
    trailing_activate_pct=0.05,
    exit_below_ma20_after_days=10,
    max_hold_days=60,
    max_positions=5,
)


def compute_regime_mask(aux: Dict[str, np.ndarray]) -> np.ndarray:
    """Bullish/neutral regime mask (T,) strictly using benchmark and breadth <= t."""
    b_vs_60 = aux["bench_vs_ma60"]
    b_vs_20 = aux["bench_vs_ma20"]
    breadth20 = aux["breadth_ma20"]
    # Risk-on when index above MA60, OR above MA20 with healthy breadth (>= 45%)
    return (
        (np.isfinite(b_vs_60) & (b_vs_60 > 0.0) & np.isfinite(breadth20) & (breadth20 >= 0.35))
        | (np.isfinite(b_vs_20) & (b_vs_20 > 0.0) & np.isfinite(breadth20) & (breadth20 >= 0.50))
    )


def score_rule_momentum(
    panel: MarketPanel,
    aux: Dict[str, np.ndarray],
    use_regime: bool,
) -> np.ndarray:
    """RS60 top 20% + uptrend alignment (close > ma20 > ma60) + near 60d high."""
    close = panel.close
    ma20 = aux["ma20"]
    ma60 = aux["ma60"]
    rs60 = aux["rs_60d_rank"]
    rs20 = aux["rs_20d_rank"]
    dist60 = aux["dist_high_60d"]
    dvol_rank = aux["dvol_20d_rank"]

    cond = (
        np.isfinite(close)
        & np.isfinite(ma20)
        & np.isfinite(ma60)
        & np.isfinite(rs60)
        & np.isfinite(rs20)
        & np.isfinite(dist60)
        & np.isfinite(dvol_rank)
        & (close > ma20)
        & (ma20 > ma60)
        & (rs60 >= 0.80)
        & (dist60 >= -0.10)
        & (dvol_rank >= 0.25)
    )
    if use_regime:
        regime = compute_regime_mask(aux)[:, None]
        cond = cond & regime

    raw_score = 0.6 * rs60 + 0.4 * rs20
    return np.where(cond, raw_score, np.nan)


def score_rule_pullback(
    panel: MarketPanel,
    aux: Dict[str, np.ndarray],
    use_regime: bool = True,
) -> np.ndarray:
    """Uptrend leader (RS60 >= 0.70, close > ma60, ma20 > ma60) pulling back to MA20."""
    close = panel.close
    ma20 = aux["ma20"]
    ma60 = aux["ma60"]
    rs60 = aux["rs_60d_rank"]
    c_vs_20 = aux["close_vs_ma20"]
    ret5 = aux["ret_5d"]
    dvol_rank = aux["dvol_20d_rank"]

    cond = (
        np.isfinite(close)
        & np.isfinite(ma20)
        & np.isfinite(ma60)
        & np.isfinite(rs60)
        & np.isfinite(c_vs_20)
        & np.isfinite(ret5)
        & np.isfinite(dvol_rank)
        & (close > ma60)
        & (ma20 > ma60)
        & (rs60 >= 0.70)
        & (c_vs_20 >= -0.03)
        & (c_vs_20 <= 0.02)
        & (ret5 < 0.0)
        & (dvol_rank >= 0.25)
    )
    if use_regime:
        regime = compute_regime_mask(aux)[:, None]
        cond = cond & regime

    # Rank stronger 60d leaders higher
    return np.where(cond, rs60, np.nan)


def fit_walk_forward_lgbm(
    panel: MarketPanel,
    features: np.ndarray,
    horizon: int = 20,
    train_symbol_mask: Optional[np.ndarray] = None,
    val_days: int = 60,
    purge_buffer: int = 2,
) -> Tuple[np.ndarray, List[dict]]:
    """Expanding-window walk-forward LightGBM predicting forward H-day net return.

    Strict purging guarantee:
    - Label at day t uses `open[t + 1]` and `open[t + 1 + horizon]`.
    - For a test fold starting at index `test_start`:
      every validation row satisfies `t + 1 + horizon + purge_buffer <= test_start`.
      every training row satisfies `t + 1 + horizon + purge_buffer <= val_start`.
    """
    cfg = MARKET_CONFIG[panel.market]
    rt_cost = (cfg["buy_fee"] + cfg["sell_fee"] + cfg["sell_tax"] + 2.0 * cfg["slippage"])
    labels = build_forward_net_returns(panel, horizon=horizon, round_trip_cost=rt_cost)

    t_len, s_len, f_len = features.shape
    preds = np.full((t_len, s_len), np.nan, dtype=np.float64)
    fold_logs: List[dict] = []

    sym_mask = train_symbol_mask if train_symbol_mask is not None else np.ones(s_len, dtype=bool)
    purge_gap = horizon + 1 + purge_buffer

    params = {
        "objective": "regression",
        "metric": "l2",
        "learning_rate": 0.03,
        "num_leaves": 15,
        "max_depth": 4,
        "min_child_samples": 150,
        "subsample": 0.8,
        "subsample_freq": 1,
        "colsample_bytree": 0.7,
        "reg_alpha": 1.0,
        "reg_lambda": 5.0,
        "random_state": 42,
        "n_jobs": 1,
        "deterministic": True,
        "verbose": -1,
    }

    for fold_idx, (f_start, f_end) in enumerate(WALK_FOLDS, start=1):
        test_indices = [i for i, d in enumerate(panel.dates) if f_start <= d <= f_end]
        if not test_indices:
            continue
        test_start = test_indices[0]
        test_end = test_indices[-1]

        val_end = test_start - purge_gap
        val_start = max(0, val_end - val_days + 1)
        train_end = val_start - purge_gap
        if train_end < 60:
            # Not enough purged history for early-stopping split; use simple purged train only
            train_end = test_start - purge_gap
            val_start = -1
            val_end = -1
        if train_end < 60:
            continue

        # Collect training samples (strictly <= train_end and within sym_mask)
        x_tr_slice = features[: train_end + 1, sym_mask, :]
        y_tr_slice = labels[: train_end + 1, sym_mask]
        valid_tr = np.isfinite(y_tr_slice) & np.all(np.isfinite(x_tr_slice), axis=-1)
        x_tr = x_tr_slice[valid_tr]
        y_tr = np.clip(y_tr_slice[valid_tr], -0.40, 0.40)

        if len(x_tr) < 500:
            continue

        use_val = False
        if val_start >= 0 and val_end >= val_start:
            x_va_slice = features[val_start : val_end + 1, sym_mask, :]
            y_va_slice = labels[val_start : val_end + 1, sym_mask]
            valid_va = np.isfinite(y_va_slice) & np.all(np.isfinite(x_va_slice), axis=-1)
            x_va = x_va_slice[valid_va]
            y_va = np.clip(y_va_slice[valid_va], -0.40, 0.40)
            if len(x_va) >= 200:
                use_val = True

        if use_val:
            dtrain = lgb.Dataset(x_tr, label=y_tr, feature_name=list(FEATURE_NAMES))
            dval = lgb.Dataset(x_va, label=y_va, reference=dtrain, feature_name=list(FEATURE_NAMES))
            booster = lgb.train(
                params,
                dtrain,
                num_boost_round=300,
                valid_sets=[dval],
                callbacks=[lgb.early_stopping(stopping_rounds=25, verbose=False)],
            )
            best_iter = int(booster.best_iteration) if booster.best_iteration and booster.best_iteration > 0 else 50
        else:
            dtrain = lgb.Dataset(x_tr, label=y_tr, feature_name=list(FEATURE_NAMES))
            booster = lgb.train(params, dtrain, num_boost_round=80)
            best_iter = 80

        # Predict strictly for days in [test_start - 1, test_end] so signals at test_start - 1 exist
        # Wait: day (test_start - 1) signal executes at test_start OPEN.
        # Ensure we only use fold model for days >= test_start (first fold starts at test_start;
        # for continuous folds, previous fold already predicted test_start - 1).
        pred_start = test_start - 1 if fold_idx == 1 and test_start > 0 else test_start
        for day_i in range(pred_start, test_end + 1):
            x_day = features[day_i]
            valid_day = np.all(np.isfinite(x_day), axis=-1)
            if np.any(valid_day):
                preds[day_i, valid_day] = booster.predict(x_day[valid_day], num_iteration=best_iter)

        # Top-5 feature importance by gain
        gains = booster.feature_importance(importance_type="gain")
        top_feats = sorted(zip(FEATURE_NAMES, gains), key=lambda kv: -kv[1])[:5]

        fold_logs.append(
            {
                "fold": fold_idx,
                "train_end_date": panel.dates[train_end],
                "val_start_date": panel.dates[val_start] if use_val else None,
                "val_end_date": panel.dates[val_end] if use_val else None,
                "test_start_date": panel.dates[test_start],
                "test_end_date": panel.dates[test_end],
                "purge_gap_days": purge_gap,
                "train_rows": int(len(x_tr)),
                "val_rows": int(len(x_va)) if use_val else 0,
                "best_iter": best_iter,
                "top_features": [[k, round(float(v), 2)] for k, v in top_feats],
            }
        )

    return preds, fold_logs


def score_lgbm_standalone(
    preds: np.ndarray,
    aux: Dict[str, np.ndarray],
    min_pred: float = 0.005,
    use_regime: bool = True,
) -> np.ndarray:
    """2D LightGBM standalone: buy top predicted net-return symbols above min_pred."""
    dvol_rank = aux["dvol_20d_rank"]
    cond = np.isfinite(preds) & (preds >= min_pred) & np.isfinite(dvol_rank) & (dvol_rank >= 0.25)
    if use_regime:
        cond = cond & compute_regime_mask(aux)[:, None]
    return np.where(cond, preds, np.nan)


def score_hybrid_rule_lgbm(
    rule_scores: np.ndarray,
    preds: np.ndarray,
    min_pred: float = 0.0,
) -> np.ndarray:
    """Hybrid: rule candidates filtered and ranked by Walk-Forward 2D LightGBM."""
    cond = np.isfinite(rule_scores) & (rule_scores > 0.0) & np.isfinite(preds) & (preds > min_pred)
    return np.where(cond, preds, np.nan)
