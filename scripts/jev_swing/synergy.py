"""Synergy ensemble validation: Excess-Return 2D LightGBM + Absolute Momentum Guard + 6-Trader Synergy."""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
LGB_LIB = ROOT_DIR / ".tools" / "jev-integration-libs"
if LGB_LIB.exists() and str(LGB_LIB) not in sys.path:
    sys.path.insert(0, str(LGB_LIB))

import lightgbm as lgb  # noqa: E402

from data import MARKET_CONFIG, MarketPanel, load_market_panel  # noqa: E402
from engine import BacktestResult, benchmark_buy_and_hold, run_backtest  # noqa: E402
from features import FEATURE_NAMES, _cross_sectional_rank, _pct_return, build_features, build_forward_net_returns  # noqa: E402
from strategies import (  # noqa: E402
    EVAL_PERIODS,
    POLICY_SWING_TRAIL,
    WALK_FOLDS,
    compute_regime_mask,
    fit_walk_forward_lgbm,
    score_hybrid_rule_lgbm,
    score_rule_momentum,
)
from traders6 import POLICY_SHORT_2_3D, build_six_trader_daily_scores  # noqa: E402

SYN_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-synergy-v1"
SYN_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-synergy"


def build_forward_excess_returns(
    panel: MarketPanel,
    horizon: int,
    round_trip_cost: float,
) -> np.ndarray:
    """Label at day t: stock net H-day return minus benchmark H-day return (t+1 open -> t+1+H open)."""
    stock_net = build_forward_net_returns(panel, horizon=horizon, round_trip_cost=round_trip_cost)
    t_len = panel.n_days
    bench_ret = np.full(t_len, np.nan, dtype=np.float64)
    if t_len > horizon + 1:
        bo0 = panel.bench_open[1 : t_len - horizon]
        bo1 = panel.bench_open[1 + horizon :]
        ok = np.isfinite(bo0) & np.isfinite(bo1) & (bo0 > 0) & (bo1 > 0)
        bench_ret[: t_len - horizon - 1] = np.where(ok, bo1 / np.where(ok, bo0, 1.0) - 1.0, np.nan)
    return stock_net - bench_ret[:, None]


def fit_walk_forward_excess_lgbm(
    panel: MarketPanel,
    features: np.ndarray,
    horizon: int = 20,
    train_symbol_mask: Optional[np.ndarray] = None,
    val_days: int = 60,
    purge_buffer: int = 2,
) -> Tuple[np.ndarray, List[dict]]:
    """Expanding-window walk-forward LightGBM predicting H-day EXCESS net return vs benchmark.

    Strict purging identical to `fit_walk_forward_lgbm`:
    every train/val sample's exit bar (t + 1 + horizon) is strictly < next block start - purge_buffer.
    """
    cfg = MARKET_CONFIG[panel.market]
    rt_cost = cfg["buy_fee"] + cfg["sell_fee"] + cfg["sell_tax"] + 2.0 * cfg["slippage"]
    labels = build_forward_excess_returns(panel, horizon=horizon, round_trip_cost=rt_cost)

    t_len, s_len, _ = features.shape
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
            train_end = test_start - purge_gap
            val_start = -1
            val_end = -1
        if train_end < 60:
            continue

        x_tr_sl = features[: train_end + 1, sym_mask, :]
        y_tr_sl = labels[: train_end + 1, sym_mask]
        v_tr = np.isfinite(y_tr_sl) & np.all(np.isfinite(x_tr_sl), axis=-1)
        x_tr = x_tr_sl[v_tr]
        y_tr = np.clip(y_tr_sl[v_tr], -0.40, 0.40)
        if len(x_tr) < 500:
            continue

        use_val = False
        if val_start >= 0 and val_end >= val_start:
            x_va_sl = features[val_start : val_end + 1, sym_mask, :]
            y_va_sl = labels[val_start : val_end + 1, sym_mask]
            v_va = np.isfinite(y_va_sl) & np.all(np.isfinite(x_va_sl), axis=-1)
            x_va = x_va_sl[v_va]
            y_va = np.clip(y_va_sl[v_va], -0.40, 0.40)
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

        pred_start = test_start - 1 if fold_idx == 1 and test_start > 0 else test_start
        for day_i in range(pred_start, test_end + 1):
            x_day = features[day_i]
            ok = np.all(np.isfinite(x_day), axis=-1)
            if np.any(ok):
                preds[day_i, ok] = booster.predict(x_day[ok], num_iteration=best_iter)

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
                "train_rows": int(len(x_tr)),
                "val_rows": int(len(x_va)) if use_val else 0,
                "best_iter": best_iter,
                "pos_pred_rate_pct": round(float(np.nanmean(preds[test_start : test_end + 1] > 0) * 100.0), 1),
                "top_features": [[k, round(float(v), 2)] for k, v in top_feats],
            }
        )

    return preds, fold_logs


def build_absolute_momentum_guard(panel: MarketPanel, features: np.ndarray, aux: Dict[str, np.ndarray]) -> np.ndarray:
    """Strict causal guard ensuring candidates have genuine positive absolute & excess momentum.

    Prevents forced buying in weak/defensive symbol cohorts when no true leaders exist.
    """
    ret_20d = features[:, :, 3]     # ret_20d
    ret_60d = features[:, :, 4]     # ret_60d
    excess_60d = features[:, :, 24] # excess_60d vs benchmark
    ma60 = aux["ma60"]
    ma60_slope = _pct_return(ma60, 5)
    return (
        np.isfinite(ret_20d) & (ret_20d > 0.0)
        & np.isfinite(ret_60d) & (ret_60d > 0.05)
        & np.isfinite(excess_60d) & (excess_60d > 0.0)
        & np.isfinite(ma60_slope) & (ma60_slope > 0.0)
    )


def build_synergy_scores(
    panel: MarketPanel,
    features: np.ndarray,
    aux: Dict[str, np.ndarray],
    excess_preds: np.ndarray,
) -> Dict[str, np.ndarray]:
    """Build the 4 pre-declared synergy candidate score matrices (T, S)."""
    six = build_six_trader_daily_scores(panel, features, aux, use_regime=True)
    my_s2 = score_rule_momentum(panel, aux, use_regime=True)
    abs_guard = build_absolute_momentum_guard(panel, features, aux)
    regime = compute_regime_mask(aux)[:, None]

    rs60 = aux["rs_60d_rank"]
    rs20 = aux["rs_20d_rank"]
    ex60_rank = _cross_sectional_rank(features[:, :, 24])
    ai_rank = _cross_sectional_rank(excess_preds)

    is_s2 = np.isfinite(my_s2) & (my_s2 > 0)
    is_oneil = np.isfinite(six["T5_오닐(RS돌파)"]) & (six["T5_오닐(RS돌파)"] > 0)
    is_hong = np.isfinite(six["T4_홍인기(주도눌림)"]) & (six["T4_홍인기(주도눌림)"] > 0)
    is_kq = np.isfinite(six["T6_김민겸형(다팩터)"]) & (six["T6_김민겸형(다팩터)"] > 0)

    # SYN1: Pure Rule Synergy (S2 + Oneil + Hong) + Absolute Momentum Guard
    pool_1 = (is_s2 | is_oneil | is_hong) & abs_guard & regime
    rank_1 = 0.50 * rs60 + 0.30 * rs20 + 0.20 * ex60_rank
    syn1 = np.where(pool_1 & np.isfinite(rank_1), rank_1, np.nan)

    # SYN2: Full Synergy Pool (S2 + Oneil + Hong + KQ) + AbsMom + Excess-LGBM > 0
    pool_2 = (is_s2 | is_oneil | is_hong | is_kq) & abs_guard & regime
    syn2 = np.where(
        pool_2 & np.isfinite(excess_preds) & (excess_preds > 0.0) & np.isfinite(ai_rank),
        0.55 * ai_rank + 0.45 * rank_1,
        np.nan,
    )

    # SYN3: Market-Tailored Synergy (pre-declared from Step 2 findings)
    if panel.market == "KR":
        # KR: Trend leaders (S2 + Oneil + Hong) + AbsMom + Soft Excess-LGBM veto (avoid bottom-predicted traps)
        pool_3 = (is_s2 | is_oneil | is_hong) & abs_guard & regime
        ok_ai = np.isfinite(excess_preds) & (excess_preds > -0.005) & np.isfinite(ai_rank)
        # Bonus weight when multiple styles agree (confluence)
        confluence = (is_s2.astype(float) + is_oneil.astype(float) + is_hong.astype(float)) / 3.0
        syn3 = np.where(pool_3 & ok_ai & np.isfinite(rank_1), 0.50 * rank_1 + 0.35 * ai_rank + 0.15 * confluence, np.nan)
    else:
        # US: Pullback & Multi-factor leaders (Hong + KQ + S2) + AbsMom + Strict Excess-LGBM filter (> +0.5%)
        pool_3 = (is_hong | is_kq | is_s2) & abs_guard & regime
        ok_ai = np.isfinite(excess_preds) & (excess_preds > 0.005) & np.isfinite(ai_rank)
        confluence = (is_hong.astype(float) + is_kq.astype(float) + is_s2.astype(float)) / 3.0
        syn3 = np.where(pool_3 & ok_ai & np.isfinite(rank_1), 0.55 * ai_rank + 0.30 * rank_1 + 0.15 * confluence, np.nan)

    # SYN4: Short 2~3d Synergy Pool (Hong + KQ + S2 + Excess-LGBM > 0, evaluated with POLICY_SHORT_2_3D)
    pool_4 = (is_hong | is_kq | is_s2) & abs_guard & regime
    syn4 = np.where(
        pool_4 & np.isfinite(excess_preds) & (excess_preds > 0.0) & np.isfinite(ai_rank),
        0.60 * ai_rank + 0.40 * rank_1,
        np.nan,
    )

    return {
        "SYN1_규칙시너지+절대모멘텀": syn1,
        "SYN2_통합+초과수익LGBM": syn2,
        "SYN3_시장맞춤시너지": syn3,
        "SYN4_단기2~3일시너지": syn4,
    }


def _annual(res: BacktestResult) -> Dict[str, float]:
    init_eq = float(MARKET_CONFIG[res.market]["initial_cash"])
    by_yr: Dict[str, List[int]] = {}
    for i, d in enumerate(res.dates):
        by_yr.setdefault(d[:4], []).append(i)
    out: Dict[str, float] = {}
    prev = init_eq
    for yr in sorted(by_yr):
        end = float(res.equity[by_yr[yr][-1]])
        out[yr] = round((end / prev - 1.0) * 100.0, 2) if prev > 0 else 0.0
        prev = end
    return out


def _pack(res: BacktestResult, stress: BacktestResult | None, period: str, scope: str, group: str) -> dict:
    m = res.metrics
    return {
        "market": res.market,
        "scope": scope,
        "period": period,
        "group": group,
        "strategy": res.strategy,
        "cum_ret_pct": round(m["cum_ret_pct"], 2),
        "cagr_pct": round(m["cagr_pct"], 2),
        "sharpe": round(m["sharpe"], 2),
        "mdd_pct": round(m["mdd_pct"], 1),
        "n_trades": int(m["n_trades"]),
        "win_rate_pct": round(m["win_rate_pct"], 1),
        "payoff_ratio": round(m["payoff_ratio"], 2),
        "avg_hold_days": round(m["avg_hold_days"], 1),
        "exposure_pct": round(m["exposure_pct"], 1),
        "gross_pnl": round(m["gross_pnl"], 1),
        "total_costs": round(m["total_costs"], 1),
        "net_pnl": round(m["net_pnl"], 1),
        "cost_1.5x_pct": round(stress.metrics["cum_ret_pct"], 2) if stress else None,
        "ex_top_trade_pct": round(m["net_ex_top_trade_pct"], 2),
        "ex_top_sym_pct": round(m["net_ex_top_sym_pct"], 2),
        "annual_pct": _annual(res),
    }


def run_synergy_study(save: bool = True) -> dict:
    rows: List[dict] = []
    fold_summary: Dict[str, dict] = {}
    equity_curves: Dict[str, dict] = {}

    for market in ("KR", "US"):
        panel = load_market_panel(market)
        features, aux = build_features(panel)
        ma20 = aux["ma20"]

        # Previous raw-return LightGBM (baseline M2) vs New Excess-Return LightGBM
        raw_preds_all, raw_folds = fit_walk_forward_lgbm(panel, features, horizon=20, train_symbol_mask=None)
        ex_preds_all, ex_folds = fit_walk_forward_excess_lgbm(panel, features, horizon=20, train_symbol_mask=None)

        # Strict out-of-symbol models (trained ONLY on baskets 0..13)
        raw_preds_seen, _ = fit_walk_forward_lgbm(panel, features, horizon=20, train_symbol_mask=panel.seen_mask)
        ex_preds_seen, ex_folds_seen = fit_walk_forward_excess_lgbm(
            panel, features, horizon=20, train_symbol_mask=panel.seen_mask
        )

        fold_summary[market] = {
            "raw_lgbm_iters": [f["best_iter"] for f in raw_folds],
            "excess_lgbm_folds": ex_folds,
            "excess_lgbm_unseen_folds": ex_folds_seen,
        }

        # Baselines
        six = build_six_trader_daily_scores(panel, features, aux, use_regime=True)
        my_s2 = score_rule_momentum(panel, aux, use_regime=True)
        prev_m2_all = score_hybrid_rule_lgbm(my_s2, raw_preds_all, min_pred=0.0)
        prev_m2_seen = score_hybrid_rule_lgbm(my_s2, raw_preds_seen, min_pred=0.0)

        # New synergy scores
        syn_all = build_synergy_scores(panel, features, aux, ex_preds_all)
        syn_seen = build_synergy_scores(panel, features, aux, ex_preds_seen)
        unseen_mask = ~panel.seen_mask

        eval_all = [
            ("baseline", "기존_My_S2_RS규칙", my_s2, POLICY_SWING_TRAIL),
            ("baseline", "기존_My_M2_절대수익AI", prev_m2_all, POLICY_SWING_TRAIL),
            ("baseline", "기존_T4_홍인기(주도눌림)", six["T4_홍인기(주도눌림)"], POLICY_SWING_TRAIL),
            ("baseline", "기존_T5_오닐(RS돌파)", six["T5_오닐(RS돌파)"], POLICY_SWING_TRAIL),
            ("baseline", "기존_T6_김민겸형(다팩터)", six["T6_김민겸형(다팩터)"], POLICY_SWING_TRAIL),
            ("synergy", "SYN1_규칙시너지+절대모멘텀", syn_all["SYN1_규칙시너지+절대모멘텀"], POLICY_SWING_TRAIL),
            ("synergy", "SYN2_통합+초과수익LGBM", syn_all["SYN2_통합+초과수익LGBM"], POLICY_SWING_TRAIL),
            ("synergy", "SYN3_시장맞춤시너지", syn_all["SYN3_시장맞춤시너지"], POLICY_SWING_TRAIL),
            ("synergy", "SYN4_단기2~3일시너지", syn_all["SYN4_단기2~3일시너지"], POLICY_SHORT_2_3D),
        ]

        eval_unseen = [
            ("baseline", "기존_My_S2_RS규칙", my_s2, POLICY_SWING_TRAIL),
            ("baseline", "기존_My_M2_절대수익AI", prev_m2_seen, POLICY_SWING_TRAIL),
            ("synergy", "SYN1_규칙시너지+절대모멘텀", syn_seen["SYN1_규칙시너지+절대모멘텀"], POLICY_SWING_TRAIL),
            ("synergy", "SYN2_통합+초과수익LGBM", syn_seen["SYN2_통합+초과수익LGBM"], POLICY_SWING_TRAIL),
            ("synergy", "SYN3_시장맞춤시너지", syn_seen["SYN3_시장맞춤시너지"], POLICY_SWING_TRAIL),
            ("synergy", "SYN4_단기2~3일시너지", syn_seen["SYN4_단기2~3일시너지"], POLICY_SHORT_2_3D),
        ]

        for period_key, (p_start, p_end) in EVAL_PERIODS.items():
            bh = benchmark_buy_and_hold(panel, p_start, p_end, cost_mult=1.0)
            bh_s = benchmark_buy_and_hold(panel, p_start, p_end, cost_mult=1.5)
            rows.append(_pack(bh, bh_s, period_key, "all_universe", "benchmark"))
            if period_key == "full_4.5y":
                equity_curves.setdefault(market, {})[bh.strategy] = {
                    "dates": bh.dates,
                    "equity": [round(float(x), 2) for x in bh.equity],
                }

            for grp, name, sc, pol in eval_all:
                r = run_backtest(panel, sc, ma20, pol, p_start, p_end, name, cost_mult=1.0)
                rs = run_backtest(panel, sc, ma20, pol, p_start, p_end, name, cost_mult=1.5)
                rows.append(_pack(r, rs, period_key, "all_universe", grp))
                if period_key == "full_4.5y" and (grp == "synergy" or name in ("기존_My_S2_RS규칙", "기존_My_M2_절대수익AI")):
                    equity_curves[market][name] = {
                        "dates": r.dates,
                        "equity": [round(float(x), 2) for x in r.equity],
                    }

            for grp, name, sc, pol in eval_unseen:
                r = run_backtest(panel, sc, ma20, pol, p_start, p_end, name, cost_mult=1.0, allowed_symbols=unseen_mask)
                rs = run_backtest(panel, sc, ma20, pol, p_start, p_end, name, cost_mult=1.5, allowed_symbols=unseen_mask)
                rows.append(_pack(r, rs, period_key, "unseen_24_symbols", grp))

    payload = {"rows": rows, "folds": fold_summary, "equity_curves": equity_curves}
    if save:
        SYN_STUDY_DIR.mkdir(parents=True, exist_ok=True)
        SYN_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        (SYN_STUDY_DIR / "synergy.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        csv_fields = [
            "market", "scope", "period", "group", "strategy", "cum_ret_pct", "cagr_pct",
            "sharpe", "mdd_pct", "n_trades", "win_rate_pct", "payoff_ratio", "avg_hold_days",
            "exposure_pct", "gross_pnl", "total_costs", "net_pnl", "cost_1.5x_pct",
            "ex_top_trade_pct", "ex_top_sym_pct",
        ]
        for out_csv in (SYN_STUDY_DIR / "synergy.csv", SYN_REPORT_DIR / "synergy.csv"):
            with out_csv.open("w", newline="", encoding="utf-8-sig") as fh:
                w = csv.DictWriter(fh, fieldnames=csv_fields, extrasaction="ignore")
                w.writeheader()
                w.writerows(rows)
    return payload


if __name__ == "__main__":
    data = run_synergy_study(save=True)
    for scope in ("all_universe", "unseen_24_symbols"):
        for period in ("recent_3y", "full_4.5y"):
            if scope == "unseen_24_symbols" and period == "full_4.5y":
                continue
            print(f"\n=== {scope} | {period} ===")
            print(f"{'Mkt':3s} {'Strategy':26s} {'CumRet%':>8s} {'CAGR%':>7s} {'Sharpe':>6s} {'MDD%':>6s} {'Trades':>6s} {'Win%':>6s} {'Payoff':>6s} {'Cost1.5x':>9s} {'ExTopSym':>9s}")
            for r in data["rows"]:
                if r["scope"] == scope and r["period"] == period:
                    c15 = f"{r['cost_1.5x_pct']:+.1f}%" if r["cost_1.5x_pct"] is not None else "n/a"
                    print(
                        f"{r['market']:3s} {r['strategy']:26s} {r['cum_ret_pct']:+7.2f}% {r['cagr_pct']:+6.2f}% "
                        f"{r['sharpe']:6.2f} {r['mdd_pct']:5.1f}% {r['n_trades']:6d} {r['win_rate_pct']:5.1f}% "
                        f"{r['payoff_ratio']:6.2f} {c15:>9s} {r['ex_top_sym_pct']:+8.1f}%"
                    )
    print("\n=== FOLD ITERS: RAW vs EXCESS LGBM ===")
    for m in ("KR", "US"):
        print(m, "raw:", data["folds"][m]["raw_lgbm_iters"], "excess:", [f["best_iter"] for f in data["folds"][m]["excess_lgbm_folds"]])
