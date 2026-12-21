"""4-State Regime Backtest, Entry-Position (Bottom vs Top) Audit, and Interactive Trade Chart Exporter."""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from ab_compare import POL_A_SWING_2SLOT, build_high_vol_leader_mask, combine_core_satellite  # noqa: E402
from data import MARKET_CONFIG, MarketPanel, load_market_panel  # noqa: E402
from engine import BacktestResult, ExitPolicy, TradeRecord, benchmark_buy_and_hold, run_backtest  # noqa: E402
from features import _cross_sectional_rank, _rolling_max, _rolling_min, build_features  # noqa: E402
from paper_swing import load_kr_name_map, train_and_freeze_models  # noqa: E402
from regime import (  # noqa: E402
    REGIME_BEAR,
    REGIME_BULL,
    REGIME_KR_LABELS,
    REGIME_SHOCK,
    REGIME_SIDEWAYS,
    classify_four_state_regime,
    describe_regime_at,
)
from strategies import (  # noqa: E402
    EVAL_PERIODS,
    POLICY_SWING_TRAIL,
    fit_walk_forward_lgbm,
    score_hybrid_rule_lgbm,
    score_rule_momentum,
)
from synergy import build_absolute_momentum_guard, build_synergy_scores, fit_walk_forward_excess_lgbm  # noqa: E402
from traders6 import build_six_trader_daily_scores  # noqa: E402

REGIME_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-regime-v1"
REGIME_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-regime"


def _build_unfiltered_scores(
    panel: MarketPanel,
    features: np.ndarray,
    aux: Dict[str, np.ndarray],
    ai_preds: np.ndarray,
) -> Dict[str, Tuple[np.ndarray, Dict[str, np.ndarray]]]:
    """Build candidate score matrices WITHOUT the old binary regime filter so 4-state size_mult governs."""
    six = build_six_trader_daily_scores(panel, features, aux, use_regime=False)
    my_s2 = score_rule_momentum(panel, aux, use_regime=False)
    abs_guard = build_absolute_momentum_guard(panel, features, aux)
    hv_mask = build_high_vol_leader_mask(aux)

    rs60 = aux["rs_60d_rank"]
    rs20 = aux["rs_20d_rank"]
    ex60_rank = _cross_sectional_rank(features[:, :, 24])
    ai_rank = _cross_sectional_rank(ai_preds)
    rank_1 = 0.50 * rs60 + 0.30 * rs20 + 0.20 * ex60_rank

    flags = {
        "S2": np.isfinite(my_s2) & (my_s2 > 0),
        "오닐": np.isfinite(six["T5_오닐(RS돌파)"]) & (six["T5_오닐(RS돌파)"] > 0),
        "홍인기": np.isfinite(six["T4_홍인기(주도눌림)"]) & (six["T4_홍인기(주도눌림)"] > 0),
        "김민겸형": np.isfinite(six["T6_김민겸형(다팩터)"]) & (six["T6_김민겸형(다팩터)"] > 0),
        "고변동": hv_mask,
        "절대모멘텀": abs_guard,
    }

    if panel.market == "KR":
        pool_b1 = (flags["S2"] | flags["오닐"] | flags["홍인기"] | flags["김민겸형"]) & abs_guard
        sc_b1 = np.where(
            pool_b1 & np.isfinite(ai_preds) & (ai_preds > 0.0) & np.isfinite(ai_rank),
            0.55 * ai_rank + 0.45 * rank_1,
            np.nan,
        )
        sc_a2 = np.where(hv_mask & np.isfinite(sc_b1) & (sc_b1 > 0), sc_b1, np.nan)
        return {"A2": (sc_a2, flags), "B1": (sc_b1, flags)}
    else:
        sc_b1 = score_hybrid_rule_lgbm(my_s2, ai_preds, min_pred=0.0)
        return {"B1": (sc_b1, flags)}


def _build_rationale(
    panel: MarketPanel,
    features: np.ndarray,
    aux: Dict[str, np.ndarray],
    ai_preds: np.ndarray,
    flags: Dict[str, np.ndarray],
    states: List[str],
    size_mult: np.ndarray,
    sig_idx: int,
    sym_j: int,
    pol: ExitPolicy,
    entry_price: float,
) -> dict:
    """Build exact, transparent entry rationale at signal day `sig_idx` for symbol `sym_j`."""
    matched = [k for k in ("S2", "오닐", "홍인기", "김민겸형") if bool(flags[k][sig_idx, sym_j])]
    if bool(flags["고변동"][sig_idx, sym_j]):
        matched.append("고변동ATR")
    if bool(flags["절대모멘텀"][sig_idx, sym_j]):
        matched.append("절대모멘텀")

    st = states[sig_idx]
    sz = int(round(float(size_mult[sig_idx]) * 100))
    rs60 = float(aux["rs_60d_rank"][sig_idx, sym_j]) * 100.0
    ret60 = float(features[sig_idx, sym_j, 4]) * 100.0
    ret20 = float(features[sig_idx, sym_j, 3]) * 100.0
    c_vs_20 = float(aux["close_vs_ma20"][sig_idx, sym_j]) * 100.0
    dist60 = float(aux["dist_high_60d"][sig_idx, sym_j]) * 100.0
    atr14 = float(aux["atr14_pct"][sig_idx, sym_j]) * 100.0
    ai_p = float(ai_preds[sig_idx, sym_j]) * 100.0 if np.isfinite(ai_preds[sig_idx, sym_j]) else 0.0
    ex60 = float(features[sig_idx, sym_j, 24]) * 100.0

    sl_px = entry_price * (1.0 - pol.stop_loss_pct)
    tr_act_px = entry_price * (1.0 + pol.trailing_activate_pct)

    reasons = [
        f"장세 {REGIME_KR_LABELS[st]} → 슬롯 비중 {sz}% 적용",
        f"통과 전략: {' + '.join(matched) if matched else 'RS 추세'}",
        f"상대강도 RS60 상위 {rs60:.1f}% (60일 수익 {ret60:+.1f}%, 지수대비 {ex60:+.1f}%p, 20일 {ret20:+.1f}%)",
        f"이평 정배열(20일선 이격 {c_vs_20:+.1f}%), 60일 고점 대비 {dist60:+.1f}%, 일변동성 ATR14 {atr14:.2f}%",
        f"2D LightGBM 20일 {'초과수익' if panel.market == 'KR' else '순수익'} 예측 {ai_p:+.2f}%",
        f"위험관리: 손절 {sl_px:,.2f} (−{pol.stop_loss_pct*100:.0f}%), 트레일링 활성화 {tr_act_px:,.2f} (+{pol.trailing_activate_pct*100:.0f}% 후 고점 −{pol.trailing_stop_pct*100:.0f}%)",
    ]
    return {
        "regime": st,
        "regime_label": REGIME_KR_LABELS[st],
        "size_pct": sz,
        "matched_tags": matched,
        "rs60_rank": round(rs60, 1),
        "ret60_pct": round(ret60, 1),
        "ret20_pct": round(ret20, 1),
        "close_vs_ma20_pct": round(c_vs_20, 2),
        "dist_high_60d_pct": round(dist60, 2),
        "atr14_pct": round(atr14, 2),
        "ai_pred_pct": round(ai_p, 2),
        "stop_price": round(sl_px, 2),
        "trail_activate_price": round(tr_act_px, 2),
        "summary_lines": reasons,
    }


def _enrich_trades_and_charts(
    panel: MarketPanel,
    features: np.ndarray,
    aux: Dict[str, np.ndarray],
    ai_preds: np.ndarray,
    flags: Dict[str, np.ndarray],
    states: List[str],
    size_mult: np.ndarray,
    res: BacktestResult,
    pol: ExitPolicy,
    kr_names: Dict[str, str],
) -> Tuple[dict, List[dict]]:
    """Compute entry-position diagnostics (bottom vs top) across ALL trades + chart payloads for selected trades."""
    high60 = _rolling_max(panel.high, 60)
    low60 = _rolling_min(panel.low, 60)
    high20 = _rolling_max(panel.high, 20)
    low20 = _rolling_min(panel.low, 20)
    ma20 = aux["ma20"]
    ma60 = aux["ma60"]

    enriched: List[dict] = []
    by_bucket = defaultdict(list)
    by_regime = defaultdict(list)

    for tid, tr in enumerate(res.trades):
        ei = panel.date_to_idx[tr.entry_date]
        xi = panel.date_to_idx[tr.exit_date]
        sig_i = max(0, ei - 1)
        sj = panel.sym_to_idx[tr.symbol]

        # Prior 60d range position at entry (0% = 60d bottom, 100% = 60d top/breakout)
        h60 = float(high60[sig_i, sj]) if np.isfinite(high60[sig_i, sj]) else tr.entry_price
        l60 = float(low60[sig_i, sj]) if np.isfinite(low60[sig_i, sj]) else tr.entry_price
        span60 = max(h60 - l60, 1e-9)
        pos60 = float(np.clip((tr.entry_price - l60) / span60 * 100.0, 0.0, 115.0))

        h20 = float(high20[sig_i, sj]) if np.isfinite(high20[sig_i, sj]) else tr.entry_price
        l20 = float(low20[sig_i, sj]) if np.isfinite(low20[sig_i, sj]) else tr.entry_price
        span20 = max(h20 - l20, 1e-9)
        pos20 = float(np.clip((tr.entry_price - l20) / span20 * 100.0, 0.0, 115.0))

        # Ex-post MFE (max gain during hold) & MAE (max drawdown during hold)
        hold_highs = panel.high[ei : xi + 1, sj]
        hold_lows = panel.low[ei : xi + 1, sj]
        max_h = float(np.nanmax(hold_highs)) if np.any(np.isfinite(hold_highs)) else tr.entry_price
        min_l = float(np.nanmin(hold_lows)) if np.any(np.isfinite(hold_lows)) else tr.entry_price
        mfe_pct = (max_h / tr.entry_price - 1.0) * 100.0
        mae_pct = (min_l / tr.entry_price - 1.0) * 100.0

        # Where was entry in the full window [ei-40 .. xi+15] (did we buy low or chase peak?)
        w_start = max(0, ei - 40)
        w_end = min(panel.n_days - 1, xi + 15)
        w_hi = float(np.nanmax(panel.high[w_start : w_end + 1, sj]))
        w_lo = float(np.nanmin(panel.low[w_start : w_end + 1, sj]))
        w_span = max(w_hi - w_lo, 1e-9)
        entry_in_window_pct = float(np.clip((tr.entry_price - w_lo) / w_span * 100.0, 0.0, 100.0))
        exit_in_window_pct = float(np.clip((tr.exit_price - w_lo) / w_span * 100.0, 0.0, 100.0))

        # Position bucket (using ex-post window position to honestly answer "바닥 vs 꼭대기")
        if entry_in_window_pct < 35.0:
            pos_label = "바닥·저점권 (0~35%)"
        elif entry_in_window_pct < 70.0:
            pos_label = "상승 중단 (35~70%)"
        else:
            pos_label = "고점·꼭대기권 (70~100%)"

        rationale = _build_rationale(panel, features, aux, ai_preds, flags, states, size_mult, sig_i, sj, pol, tr.entry_price)
        rec = {
            "id": tid,
            "market": panel.market,
            "strategy": res.strategy,
            "symbol": tr.symbol,
            "name": kr_names.get(tr.symbol, tr.symbol) if panel.market == "KR" else tr.symbol,
            "entry_date": tr.entry_date,
            "exit_date": tr.exit_date,
            "entry_price": round(tr.entry_price, 2),
            "exit_price": round(tr.exit_price, 2),
            "shares": tr.shares,
            "hold_days": tr.hold_days,
            "net_pnl": round(tr.net_pnl, 1),
            "net_ret_pct": round(tr.net_ret_pct, 2),
            "exit_reason": tr.exit_reason,
            "pos60_prior_pct": round(pos60, 1),
            "pos20_prior_pct": round(pos20, 1),
            "entry_in_window_pct": round(entry_in_window_pct, 1),
            "exit_in_window_pct": round(exit_in_window_pct, 1),
            "mfe_pct": round(mfe_pct, 2),
            "mae_pct": round(mae_pct, 2),
            "pos_label": pos_label,
            "rationale": rationale,
            "_ei": ei,
            "_xi": xi,
            "_sj": sj,
        }
        enriched.append(rec)
        by_bucket[pos_label].append(rec)
        by_regime[rationale["regime"]].append(rec)

    def _agg(items: List[dict]) -> dict:
        if not items:
            return {"count": 0, "win_rate_pct": 0.0, "avg_ret_pct": 0.0, "avg_mfe_pct": 0.0, "avg_mae_pct": 0.0, "net_pnl": 0.0}
        wins = sum(1 for x in items if x["net_pnl"] > 0)
        return {
            "count": len(items),
            "win_rate_pct": round(wins / len(items) * 100.0, 1),
            "avg_ret_pct": round(float(np.mean([x["net_ret_pct"] for x in items])), 2),
            "avg_mfe_pct": round(float(np.mean([x["mfe_pct"] for x in items])), 2),
            "avg_mae_pct": round(float(np.mean([x["mae_pct"] for x in items])), 2),
            "net_pnl": round(sum(x["net_pnl"] for x in items), 1),
        }

    # Select diverse chart trades: Top 10 winners + Worst 10 losers + Latest 10 trades (deduplicated)
    top10 = sorted(enriched, key=lambda x: -x["net_ret_pct"])[:10]
    worst10 = sorted(enriched, key=lambda x: x["net_ret_pct"])[:10]
    latest10 = sorted(enriched, key=lambda x: x["entry_date"], reverse=True)[:10]

    selected_map: Dict[int, Tuple[dict, str]] = {}
    for x in top10:
        selected_map[x["id"]] = (x, "TOP 수익")
    for x in worst10:
        selected_map.setdefault(x["id"], (x, "WORST 손실"))
    for x in latest10:
        selected_map.setdefault(x["id"], (x, "최근 거래"))

    chart_trades: List[dict] = []
    for rec, cat in selected_map.values():
        ei, xi, sj = rec["_ei"], rec["_xi"], rec["_sj"]
        c_start = max(0, ei - 50)
        c_end = min(panel.n_days - 1, xi + 15)
        bars = []
        for idx in range(c_start, c_end + 1):
            o, h, l, c = panel.open[idx, sj], panel.high[idx, sj], panel.low[idx, sj], panel.close[idx, sj]
            if not (np.isfinite(o) and np.isfinite(c)):
                continue
            bars.append(
                {
                    "d": panel.dates[idx],
                    "o": round(float(o), 2),
                    "h": round(float(h), 2),
                    "l": round(float(l), 2),
                    "c": round(float(c), 2),
                    "m20": round(float(ma20[idx, sj]), 2) if np.isfinite(ma20[idx, sj]) else None,
                    "m60": round(float(ma60[idx, sj]), 2) if np.isfinite(ma60[idx, sj]) else None,
                }
            )
        clean = {k: v for k, v in rec.items() if not k.startswith("_")}
        clean["category"] = cat
        clean["bars"] = bars
        chart_trades.append(clean)

    chart_trades.sort(key=lambda x: (0 if x["category"] == "TOP 수익" else (1 if x["category"] == "WORST 손실" else 2), -x["net_ret_pct"]))

    stats = {
        "n_trades": len(enriched),
        "avg_pos60_prior_pct": round(float(np.mean([x["pos60_prior_pct"] for x in enriched])), 1) if enriched else 0.0,
        "avg_entry_in_window_pct": round(float(np.mean([x["entry_in_window_pct"] for x in enriched])), 1) if enriched else 0.0,
        "avg_exit_in_window_pct": round(float(np.mean([x["exit_in_window_pct"] for x in enriched])), 1) if enriched else 0.0,
        "by_position_bucket": {
            lbl: _agg(by_bucket[lbl])
            for lbl in ("바닥·저점권 (0~35%)", "상승 중단 (35~70%)", "고점·꼭대기권 (70~100%)")
        },
        "by_regime": {
            rg: _agg(by_regime[rg])
            for rg in (REGIME_BULL, REGIME_SIDEWAYS, REGIME_BEAR, REGIME_SHOCK)
            if by_regime[rg]
        },
    }
    return stats, chart_trades


def run_regime_study(save: bool = True) -> dict:
    kr_names = load_kr_name_map()
    comparison_rows: List[dict] = []
    current_regimes: Dict[str, dict] = {}
    regime_day_counts: Dict[str, dict] = {}
    position_diagnostics: Dict[str, dict] = {}
    all_chart_trades: List[dict] = []
    tomorrow_plan: Dict[str, List[dict]] = {}

    # Also freeze latest models (up to 2026-12-18) so tomorrow's 2026-12-21 signals have exact rationales
    paper_dir = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "paper"
    model_meta = train_and_freeze_models(paper_dir=paper_dir)

    import lightgbm as lgb

    for market in ("KR", "US"):
        panel = load_market_panel(market)
        features, aux = build_features(panel)
        ma20 = aux["ma20"]
        states, size_mult, diag = classify_four_state_regime(panel, aux)

        # Current regime (2026-12-18 close)
        last_i = panel.n_days - 1
        current_regimes[market] = describe_regime_at(panel, states, size_mult, diag, last_i)

        # Count regime days over 4.5y OOS window
        oos_idxs = [i for i, d in enumerate(panel.dates) if "2022-07-01" <= d <= "2026-12-18"]
        cnts = defaultdict(int)
        for i in oos_idxs:
            cnts[states[i]] += 1
        regime_day_counts[market] = {k: int(cnts[k]) for k in (REGIME_BULL, REGIME_SIDEWAYS, REGIME_BEAR, REGIME_SHOCK)}

        # Walk-forward predictions
        if market == "KR":
            ai_preds, _ = fit_walk_forward_excess_lgbm(panel, features, horizon=20)
            old_syn = build_synergy_scores(panel, features, aux, ai_preds)
            old_b1 = old_syn["SYN2_통합+초과수익LGBM"]
            hv = build_high_vol_leader_mask(aux)
            old_a2 = np.where(hv & np.isfinite(old_b1) & (old_b1 > 0), old_b1, np.nan)
            old_map = {"A2": (old_a2, POL_A_SWING_2SLOT, "KR_A2_고변동2종목"), "B1": (old_b1, POLICY_SWING_TRAIL, "KR_B1_5종목분산")}
        else:
            ai_preds, _ = fit_walk_forward_lgbm(panel, features, horizon=20)
            old_s2 = score_rule_momentum(panel, aux, use_regime=True)
            old_b1 = score_hybrid_rule_lgbm(old_s2, ai_preds, min_pred=0.0)
            old_map = {"B1": (old_b1, POLICY_SWING_TRAIL, "US_B1_5종목스윙")}

        unfilt_map = _build_unfiltered_scores(panel, features, aux, ai_preds)

        for period_key, (p_start, p_end) in EVAL_PERIODS.items():
            bh = benchmark_buy_and_hold(panel, p_start, p_end, cost_mult=1.0)
            comparison_rows.append(
                {
                    "market": market, "period": period_key, "regime_mode": "벤치마크", "strategy": bh.strategy,
                    "cum_ret_pct": round(bh.metrics["cum_ret_pct"], 2), "cagr_pct": round(bh.metrics["cagr_pct"], 2),
                    "sharpe": round(bh.metrics["sharpe"], 2), "mdd_pct": round(bh.metrics["mdd_pct"], 1),
                    "n_trades": 0, "win_rate_pct": 0.0, "payoff_ratio": 0.0, "cost_1.5x_pct": round(bh.metrics["cum_ret_pct"], 2),
                }
            )

            for key, (old_sc, pol, label) in old_map.items():
                # 2-state (old binary ON/OFF)
                r2 = run_backtest(panel, old_sc, ma20, pol, p_start, p_end, f"{label}_2단계", cost_mult=1.0)
                r2s = run_backtest(panel, old_sc, ma20, pol, p_start, p_end, f"{label}_2단계", cost_mult=1.5)
                comparison_rows.append(
                    {
                        "market": market, "period": period_key, "regime_mode": "기존 2단계(ON/OFF)", "strategy": label,
                        "cum_ret_pct": round(r2.metrics["cum_ret_pct"], 2), "cagr_pct": round(r2.metrics["cagr_pct"], 2),
                        "sharpe": round(r2.metrics["sharpe"], 2), "mdd_pct": round(r2.metrics["mdd_pct"], 1),
                        "n_trades": int(r2.metrics["n_trades"]), "win_rate_pct": round(r2.metrics["win_rate_pct"], 1),
                        "payoff_ratio": round(r2.metrics["payoff_ratio"], 2), "cost_1.5x_pct": round(r2s.metrics["cum_ret_pct"], 2),
                    }
                )

                # 4-state (BULL 100% / SIDEWAYS 50% / BEAR·SHOCK 0%)
                new_sc, flags = unfilt_map[key]
                r4 = run_backtest(
                    panel, new_sc, ma20, pol, p_start, p_end, f"{label}_4단계",
                    cost_mult=1.0, size_mult_by_day=size_mult,
                )
                r4s = run_backtest(
                    panel, new_sc, ma20, pol, p_start, p_end, f"{label}_4단계",
                    cost_mult=1.5, size_mult_by_day=size_mult,
                )
                comparison_rows.append(
                    {
                        "market": market, "period": period_key, "regime_mode": "신규 4단계(강세100/횡보50/하락0)", "strategy": label,
                        "cum_ret_pct": round(r4.metrics["cum_ret_pct"], 2), "cagr_pct": round(r4.metrics["cagr_pct"], 2),
                        "sharpe": round(r4.metrics["sharpe"], 2), "mdd_pct": round(r4.metrics["mdd_pct"], 1),
                        "n_trades": int(r4.metrics["n_trades"]), "win_rate_pct": round(r4.metrics["win_rate_pct"], 1),
                        "payoff_ratio": round(r4.metrics["payoff_ratio"], 2), "cost_1.5x_pct": round(r4s.metrics["cum_ret_pct"], 2),
                    }
                )

                # US B2 Core-Satellite comparison (2-state vs 4-state)
                if market == "US" and key == "B1":
                    b2_old = combine_core_satellite(bh, r2, 0.60, "US_B2_핵심위성", cost_mult=1.0)
                    b2_old_s = combine_core_satellite(bh, r2s, 0.60, "US_B2_핵심위성", cost_mult=1.5)
                    b2_new = combine_core_satellite(bh, r4, 0.60, "US_B2_핵심위성", cost_mult=1.0)
                    b2_new_s = combine_core_satellite(bh, r4s, 0.60, "US_B2_핵심위성", cost_mult=1.5)
                    for mode_txt, br, brs in (
                        ("기존 2단계(ON/OFF)", b2_old, b2_old_s),
                        ("신규 4단계(강세100/횡보50/하락0)", b2_new, b2_new_s),
                    ):
                        comparison_rows.append(
                            {
                                "market": market, "period": period_key, "regime_mode": mode_txt, "strategy": "US_B2_핵심위성(SPY60+스윙40)",
                                "cum_ret_pct": round(br.metrics["cum_ret_pct"], 2), "cagr_pct": round(br.metrics["cagr_pct"], 2),
                                "sharpe": round(br.metrics["sharpe"], 2), "mdd_pct": round(br.metrics["mdd_pct"], 1),
                                "n_trades": int(br.metrics["n_trades"]), "win_rate_pct": round(br.metrics["win_rate_pct"], 1),
                                "payoff_ratio": round(br.metrics["payoff_ratio"], 2), "cost_1.5x_pct": round(brs.metrics["cum_ret_pct"], 2),
                            }
                        )

                # Extract full entry-position audit & interactive charts on 4.5y 4-state run
                if period_key == "full_4.5y":
                    stats, charts = _enrich_trades_and_charts(
                        panel, features, aux, ai_preds, flags, states, size_mult, r4, pol, kr_names
                    )
                    position_diagnostics[label] = stats
                    all_chart_trades.extend(charts)

        # Build tomorrow (2026-12-21) buy plan using frozen model + 4-state regime!
        booster = lgb.Booster(model_file=str(paper_dir / "models" / model_meta[market]["model_file"]))
        frozen_preds = np.full((panel.n_days, panel.n_symbols), np.nan, dtype=np.float64)
        ok_last = np.all(np.isfinite(features[last_i]), axis=-1)
        if np.any(ok_last):
            frozen_preds[last_i, ok_last] = booster.predict(features[last_i, ok_last])
        frozen_unfilt = _build_unfiltered_scores(panel, features, aux, frozen_preds)

        for key, (_, pol, label) in old_map.items():
            sc_mat, flags = frozen_unfilt[key]
            cands = []
            if float(size_mult[last_i]) > 0.0:
                row = sc_mat[last_i]
                for sj in range(panel.n_symbols):
                    if np.isfinite(row[sj]) and row[sj] > 0.0:
                        sym = panel.symbols[sj]
                        last_c = float(panel.close[last_i, sj])
                        rat = _build_rationale(panel, features, aux, frozen_preds, flags, states, size_mult, last_i, sj, pol, last_c)
                        # Position in prior 60d range
                        h60 = float(_rolling_max(panel.high, 60)[last_i, sj])
                        l60 = float(_rolling_min(panel.low, 60)[last_i, sj])
                        pos60 = float(np.clip((last_c - l60) / max(h60 - l60, 1e-9) * 100.0, 0.0, 100.0))
                        cands.append(
                            {
                                "symbol": sym,
                                "name": kr_names.get(sym, sym) if market == "KR" else sym,
                                "score": round(float(row[sj]), 4),
                                "last_close": round(last_c, 2),
                                "pos60_pct": round(pos60, 1),
                                "max_positions": pol.max_positions,
                                "slot_weight_pct": round((100.0 / pol.max_positions) * float(size_mult[last_i]), 1),
                                "rationale": rat,
                            }
                        )
                cands.sort(key=lambda x: (-x["score"], x["symbol"]))
            tomorrow_plan[label] = cands[:8]

    payload = {
        "as_of_date": "2026-12-18",
        "next_session_date": "2026-12-21",
        "current_regimes": current_regimes,
        "regime_day_counts_4.5y": regime_day_counts,
        "comparison": comparison_rows,
        "position_diagnostics": position_diagnostics,
        "tomorrow_plan": tomorrow_plan,
        "chart_trades": all_chart_trades,
    }

    if save:
        REGIME_STUDY_DIR.mkdir(parents=True, exist_ok=True)
        REGIME_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        (REGIME_STUDY_DIR / "regime_study.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        with (REGIME_REPORT_DIR / "comparison.csv").open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(comparison_rows[0].keys()))
            w.writeheader()
            w.writerows(comparison_rows)

    return payload


if __name__ == "__main__":
    data = run_regime_study(save=True)
    print("\n=== CURRENT MARKET REGIME (2026-12-18 close) ===")
    for m, rg in data["current_regimes"].items():
        print(f"  [{m}] {rg['regime_label']} | size={rg['size_pct']}% | {rg['reason']}")
        print(f"       4.5y days: {data['regime_day_counts_4.5y'][m]}")

    print("\n=== 2-STATE vs 4-STATE BACKTEST (full_4.5y) ===")
    for r in data["comparison"]:
        if r["period"] == "full_4.5y":
            print(
                f"  {r['market']} {r['strategy']:28s} | {r['regime_mode']:28s} | "
                f"Ret={r['cum_ret_pct']:+7.2f}% CAGR={r['cagr_pct']:+6.2f}% Shrp={r['sharpe']:.2f} "
                f"MDD={r['mdd_pct']:5.1f}% Trds={r['n_trades']:3d} C1.5x={r['cost_1.5x_pct']:+7.2f}%"
            )

    print("\n=== ENTRY POSITION DIAGNOSIS (바닥 vs 꼭대기) ===")
    for strat, st in data["position_diagnostics"].items():
        print(f"\n  * {strat} (n={st['n_trades']}, 평균 진입 위치: 60일고저 {st['avg_pos60_prior_pct']}%, 전후창 {st['avg_entry_in_window_pct']}% -> 매도 {st['avg_exit_in_window_pct']}%)")
        for b, v in st["by_position_bucket"].items():
            print(f"    - {b:20s}: {v['count']:3d}건 | 승률 {v['win_rate_pct']:5.1f}% | 평균수익 {v['avg_ret_pct']:+6.2f}% | MFE {v['avg_mfe_pct']:+5.1f}% / MAE {v['avg_mae_pct']:+5.1f}%")
        print("    [국면별 성과]")
        for rg, v in st["by_regime"].items():
            print(f"    - {rg:10s}: {v['count']:3d}건 | 승률 {v['win_rate_pct']:5.1f}% | 평균수익 {v['avg_ret_pct']:+6.2f}%")

    print("\n=== TOMORROW (2026-12-21) 4-STATE PLAN ===")
    for label, cands in data["tomorrow_plan"].items():
        print(f"  {label}: {len(cands)} candidates")
        for c in cands[:3]:
            print(f"    - {c['name']}({c['symbol']}) slot={c['slot_weight_pct']}% pos60={c['pos60_pct']}% | {c['rationale']['summary_lines'][1]} | {c['rationale']['summary_lines'][4]}")
