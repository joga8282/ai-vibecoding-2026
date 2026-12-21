"""Expanded-Universe Champion Model Search & Anti-Overfitting Audit (KR 543/309/158 & US ~285).

Explores pre-declared structural enhancements on BOTH expanded KR and expanded US universes:
  1. Multi-horizon Purged Walk-Forward 2D LightGBM Ensemble (50% 10-day + 50% 20-day, 23d purged)
  2. Clean liquidity tiers (KR 대형우량주 158 & 대형+중형 309; US ~285 liquid leaders)
  3. Asymmetric exit policies (3-slot concentrated / 4-slot balanced / extended trailing +8~10% / -12~13%)
  4. Multi-engine blends (Bottom-Breakout + Leader-Breakout / Trend + Short Oversold Bounce)

Mandatory Anti-Overfitting Gates reported for EVERY candidate:
  - Full 4.5y, Recent 3y, Recent 1y, Year-by-Year (2022H2~2026)
  - Cost 1.5x Stress Test
  - Ex-Top-1-Symbol Net Return
  - Pure Unseen-New-Symbols OOS Backtest (strictly excluding original 108 KR / 107 US stocks)
"""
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

from ab_compare import POL_A_SWING_2SLOT, build_high_vol_leader_mask, combine_core_satellite  # noqa: E402
from bottom_study import POL_SHORT_5D, POL_SWING_BOTTOM, build_causal_bottom_scores  # noqa: E402
from data import MARKET_CONFIG, MarketPanel, load_market_panel  # noqa: E402
from engine import BacktestResult, ExitPolicy, benchmark_buy_and_hold, run_backtest  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _cross_sectional_rank, _rolling_max, _rolling_min, build_features  # noqa: E402
from regime import classify_four_state_regime, describe_regime_at  # noqa: E402
from strategies import POLICY_SWING_TRAIL, fit_walk_forward_lgbm, score_hybrid_rule_lgbm, score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard, build_synergy_scores, fit_walk_forward_excess_lgbm  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS, _blend_two_results  # noqa: E402

OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-champion-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-champion"

PERIODS: List[Tuple[str, str, str]] = [
    ("full_4.5y", "2022-07-01", "2026-12-18"),
    ("recent_3y", "2023-12-19", "2026-12-18"),
    ("recent_1y", "2025-12-19", "2026-12-18"),
]

# Pre-declared structural exit policies (zero random grid search)
POL_CONC_3 = ExitPolicy(
    name="conc3_sl7_tr11_act6_ma15",
    stop_loss_pct=0.07,
    trailing_stop_pct=0.11,
    trailing_activate_pct=0.06,
    exit_below_ma20_after_days=15,
    max_hold_days=60,
    max_positions=3,
)
POL_RUN_3 = ExitPolicy(
    name="run3_sl7_tr13_act10_noma",
    stop_loss_pct=0.07,
    trailing_stop_pct=0.13,
    trailing_activate_pct=0.10,
    exit_below_ma20_after_days=None,
    max_hold_days=60,
    max_positions=3,
)
POL_RUN_4 = ExitPolicy(
    name="run4_sl7_tr12_act8_ma20",
    stop_loss_pct=0.07,
    trailing_stop_pct=0.12,
    trailing_activate_pct=0.08,
    exit_below_ma20_after_days=20,
    max_hold_days=60,
    max_positions=4,
)


def build_multi_horizon_ai_ensemble(
    panel: MarketPanel,
    features: np.ndarray,
    mode: str = "excess",
) -> Tuple[np.ndarray, np.ndarray]:
    """50% 10-day + 50% 20-day purged Walk-Forward 2D LightGBM ensemble + cross-sectional rank."""
    if mode == "excess":
        p10, _ = fit_walk_forward_excess_lgbm(panel, features, horizon=10)
        p20, _ = fit_walk_forward_excess_lgbm(panel, features, horizon=20)
    else:
        p10, _ = fit_walk_forward_lgbm(panel, features, horizon=10)
        p20, _ = fit_walk_forward_lgbm(panel, features, horizon=20)

    r10 = _cross_sectional_rank(p10)
    r20 = _cross_sectional_rank(p20)
    both = np.isfinite(p10) & np.isfinite(p20)
    ens_pred = np.where(both, 0.50 * p10 + 0.50 * p20, np.where(np.isfinite(p20), p20, p10))
    ens_rank = np.where(both, 0.50 * r10 + 0.50 * r20, np.where(np.isfinite(r20), r20, r10))
    return ens_pred, ens_rank


def _pack(
    market: str,
    period: str,
    model_id: str,
    universe_lbl: str,
    desc: str,
    res: BacktestResult,
    stress: BacktestResult,
    unseen_ret: Optional[float] = None,
    unseen_mdd: Optional[float] = None,
) -> dict:
    m = res.metrics
    return {
        "market": market,
        "period": period,
        "model": model_id,
        "universe": universe_lbl,
        "desc": desc,
        "cum_ret_pct": round(m["cum_ret_pct"], 2),
        "cagr_pct": round(m["cagr_pct"], 2),
        "sharpe": round(m["sharpe"], 2),
        "mdd_pct": round(m["mdd_pct"], 1),
        "calmar": round(m["cagr_pct"] / max(m["mdd_pct"], 0.1), 2),
        "n_trades": int(m["n_trades"]),
        "win_rate_pct": round(m["win_rate_pct"], 1),
        "payoff_ratio": round(m["payoff_ratio"], 2),
        "avg_hold_days": round(m["avg_hold_days"], 1),
        "cost_1.5x_pct": round(stress.metrics["cum_ret_pct"], 2),
        "ex_top_sym_pct": round(m["net_ex_top_sym_pct"], 2),
        "unseen_ret_pct": round(unseen_ret, 2) if unseen_ret is not None else None,
        "unseen_mdd_pct": round(unseen_mdd, 1) if unseen_mdd is not None else None,
    }


def _downsample_curve(dates: List[str], equity: np.ndarray, step: int = 5) -> List[dict]:
    init = float(equity[0]) if len(equity) else 1.0
    out = []
    for i in range(0, len(dates), step):
        out.append({"d": dates[i], "r": round((float(equity[i]) / init - 1.0) * 100.0, 2)})
    if dates and (len(dates) - 1) % step != 0:
        out.append({"d": dates[-1], "r": round((float(equity[-1]) / init - 1.0) * 100.0, 2)})
    return out


def run_kr_champions() -> dict:
    p108 = load_market_panel("KR")
    f108, a108 = build_features(p108)
    _, sm108, _ = classify_four_state_regime(p108, a108)
    ai108_20, _ = fit_walk_forward_excess_lgbm(p108, f108, horizon=20)
    sc108_orig = build_causal_bottom_scores(p108, f108, a108, ai108_20)["BOT5_눌림탈출+2DLGBM"]

    p_ext, meta = load_expanded_kr_panel()
    f_ext, a_ext = build_features(p_ext)
    st_ext, sm_ext, diag_ext = classify_four_state_regime(p_ext, a_ext)
    cur_reg = describe_regime_at(p_ext, st_ext, sm_ext, diag_ext, p_ext.n_days - 1)

    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(p_ext, f_ext, mode="excess")
    bot_v2_rule, _ = build_bot5_v2_scores(p_ext, f_ext, a_ext, ens_pred)
    bot_v2_ai = np.where(np.isfinite(bot_v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * bot_v2_rule, np.nan)
    bot_v2_top30 = np.where(np.isfinite(bot_v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70), 0.60 * ens_rank + 0.40 * bot_v2_rule, np.nan)

    # Leader breakout (A2) with multi-horizon AI ensemble on clean tiers
    syn_ext = build_synergy_scores(p_ext, f_ext, a_ext, ens_pred)["SYN2_통합+초과수익LGBM"]
    hv_ext = build_high_vol_leader_mask(a_ext)
    sc_a2_ens = np.where(hv_ext & np.isfinite(syn_ext) & (syn_ext > 0), syn_ext, np.nan)

    # Hybrid: BOT5_V2 bottom-breakout OR RS leader breakout filtered by Top-25% AI ensemble
    rs_break = score_rule_momentum(p_ext, a_ext, use_regime=False)
    abs_g = build_absolute_momentum_guard(p_ext, f_ext, a_ext)
    pool_hyb = (np.isfinite(bot_v2_rule) | (np.isfinite(rs_break) & (rs_break > 0) & abs_g))
    sc_hyb_top25 = np.where(pool_hyb & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.75), 0.60 * ens_rank + 0.40 * a_ext["rs_60d_rank"], np.nan)

    tiers = np.array([meta[s]["tier"] for s in p_ext.symbols])
    in_base = np.array([bool(meta[s]["in_base108"]) for s in p_ext.symbols])
    m_158 = tiers == "대형우량주"
    m_309 = (tiers == "대형우량주") | (tiers == "중형주")
    m_unseen_309 = m_309 & (~in_base)  # 100% brand-new KR blue-chip & mid-cap symbols!

    init_cash = float(MARKET_CONFIG["KR"]["initial_cash"])
    rows: List[dict] = []
    yearly: List[dict] = []
    curves_45: Dict[str, List[dict]] = {}

    specs = [
        ("KR_M1_대형158_바닥V2_5슬롯", f"대형우량주({int(m_158.sum())})", "바닥탈출 V2 + 10·20일 AI앙상블 (5슬롯 방어)", sc_bot := bot_v2_ai, POL_SWING_BOTTOM, m_158),
        ("KR_M2_대형158_바닥V2_집중3슬롯", f"대형우량주({int(m_158.sum())})", "바닥탈출 V2 + AI앙상블 + 3슬롯 집중", bot_v2_ai, POL_CONC_3, m_158),
        ("KR_M3_대형158_바닥V2_추세연장3슬롯", f"대형우량주({int(m_158.sum())})", "바닥탈출 V2 + AI앙상블 + 3슬롯(+10%/-13% 연장)", bot_v2_ai, POL_RUN_3, m_158),
        ("KR_M4_대형중형309_바닥V2_AI상위30_3슬롯", f"대형+중형({int(m_309.sum())})", "309종목 바닥탈출 V2 + AI상위30% + 3슬롯", bot_v2_top30, POL_CONC_3, m_309),
        ("KR_M5_대형중형309_바닥+돌파_AI상위25_4슬롯", f"대형+중형({int(m_309.sum())})", "309종목 바닥+RS돌파 통합 + AI상위25% + 4슬롯", sc_hyb_top25, POL_RUN_4, m_309),
        ("KR_M6_대형158_고변동돌파A2_2슬롯", f"대형우량주({int(m_158.sum())})", "158 우량주 고변동 돌파 + 10·20일 AI앙상블 (2슬롯)", sc_a2_ens, POL_A_SWING_2SLOT, m_158),
    ]

    for pname, sd, ed in PERIODS:
        bh = benchmark_buy_and_hold(p_ext, sd, ed)
        rows.append(_pack("KR", pname, "벤치마크_KOSPI0", "벤치마크", "KOSPI0 단순 보유", bh, bh))
        if pname == "full_4.5y":
            curves_45["벤치마크_KOSPI0"] = _downsample_curve(bh.dates, bh.equity)

        r_b = run_backtest(p108, sc108_orig, a108["ma20"], POL_SWING_BOTTOM, sd, ed, "KR_BASE_108_BOT5", cost_mult=1.0, size_mult_by_day=sm108)
        s_b = run_backtest(p108, sc108_orig, a108["ma20"], POL_SWING_BOTTOM, sd, ed, "KR_BASE_108_BOT5", cost_mult=1.5, size_mult_by_day=sm108)
        rows.append(_pack("KR", pname, "KR_BASE_108_BOT5", "기존 108종목", "기존 바닥탈출 원본 (비교기준)", r_b, s_b))
        if pname == "full_4.5y":
            curves_45["KR_BASE_108_BOT5"] = _downsample_curve(r_b.dates, r_b.equity)

        res_map: Dict[str, Tuple[BacktestResult, BacktestResult]] = {}
        unseen_map: Dict[str, Tuple[float, float]] = {}
        for mid, ulbl, desc, sc, pol, mask in specs:
            r1 = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid, cost_mult=1.0, allowed_symbols=mask, size_mult_by_day=sm_ext)
            s1 = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid, cost_mult=1.5, allowed_symbols=mask, size_mult_by_day=sm_ext)
            # Brand-new unseen symbols OOS check (strictly symbols NOT in original 108!)
            ru = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid + "_unseen", cost_mult=1.0, allowed_symbols=m_unseen_309, size_mult_by_day=sm_ext)
            res_map[mid] = (r1, s1)
            unseen_map[mid] = (ru.metrics["cum_ret_pct"], ru.metrics["mdd_pct"])
            rows.append(_pack("KR", pname, mid, ulbl, desc, r1, s1, ru.metrics["cum_ret_pct"], ru.metrics["mdd_pct"]))
            if pname == "full_4.5y":
                curves_45[mid] = _downsample_curve(r1.dates, r1.equity)

        # M7: Champion Blend = M3 (Floor-Trend 60%) + M6 (Large-Cap Breakout 40%)
        r_m7 = _blend_two_results(res_map["KR_M3_대형158_바닥V2_추세연장3슬롯"][0], res_map["KR_M6_대형158_고변동돌파A2_2슬롯"][0], 0.60, "KR_M7_챔피언결합(바닥추세60+돌파40)", init_cash)
        s_m7 = _blend_two_results(res_map["KR_M3_대형158_바닥V2_추세연장3슬롯"][1], res_map["KR_M6_대형158_고변동돌파A2_2슬롯"][1], 0.60, "KR_M7_챔피언결합(바닥추세60+돌파40)", init_cash)
        ru_m3 = run_backtest(p_ext, bot_v2_ai, a_ext["ma20"], POL_RUN_3, sd, ed, "u3", cost_mult=1.0, allowed_symbols=m_unseen_309, size_mult_by_day=sm_ext)
        ru_m6 = run_backtest(p_ext, sc_a2_ens, a_ext["ma20"], POL_A_SWING_2SLOT, sd, ed, "u6", cost_mult=1.0, allowed_symbols=m_unseen_309, size_mult_by_day=sm_ext)
        ru_m7 = _blend_two_results(ru_m3, ru_m6, 0.60, "u7", init_cash)
        rows.append(_pack("KR", pname, "KR_M7_챔피언결합(바닥추세60+돌파40)", f"대형우량주({int(m_158.sum())})", "M3 바닥추세 60% + M6 우량돌파 40% 결합", r_m7, s_m7, ru_m7.metrics["cum_ret_pct"], ru_m7.metrics["mdd_pct"]))
        if pname == "full_4.5y":
            curves_45["KR_M7_챔피언결합(바닥추세60+돌파40)"] = _downsample_curve(r_m7.dates, r_m7.equity)

    # Yearly breakdown for key KR models
    for yn, sd, ed in YEAR_WINDOWS:
        bh = benchmark_buy_and_hold(p_ext, sd, ed)
        yearly.append({"market": "KR", "year": yn, "model": "벤치마크_KOSPI0", "cum_ret_pct": round(bh.metrics["cum_ret_pct"], 2), "mdd_pct": round(bh.metrics["mdd_pct"], 1), "n_trades": 0})
        y_cache = {}
        for mid, _, _, sc, pol, mask in specs:
            ry = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid, cost_mult=1.0, allowed_symbols=mask, size_mult_by_day=sm_ext)
            y_cache[mid] = ry
            yearly.append({"market": "KR", "year": yn, "model": mid, "cum_ret_pct": round(ry.metrics["cum_ret_pct"], 2), "mdd_pct": round(ry.metrics["mdd_pct"], 1), "n_trades": int(ry.metrics["n_trades"])})
        ry_m7 = _blend_two_results(y_cache["KR_M3_대형158_바닥V2_추세연장3슬롯"], y_cache["KR_M6_대형158_고변동돌파A2_2슬롯"], 0.60, "KR_M7", init_cash)
        yearly.append({"market": "KR", "year": yn, "model": "KR_M7_챔피언결합(바닥추세60+돌파40)", "cum_ret_pct": round(ry_m7.metrics["cum_ret_pct"], 2), "mdd_pct": round(ry_m7.metrics["mdd_pct"], 1), "n_trades": int(ry_m7.metrics["n_trades"])})

    return {
        "n_expanded": p_ext.n_symbols,
        "n_large": int(m_158.sum()),
        "n_large_mid": int(m_309.sum()),
        "n_unseen_309": int(m_unseen_309.sum()),
        "regime": cur_reg,
        "rows": rows,
        "yearly": yearly,
        "curves_45": curves_45,
    }


def run_us_champions() -> dict:
    p107 = load_market_panel("US")
    f107, a107 = build_features(p107)
    _, sm107, _ = classify_four_state_regime(p107, a107)
    ai107_20, _ = fit_walk_forward_lgbm(p107, f107, horizon=20)
    sc107_b1 = score_hybrid_rule_lgbm(score_rule_momentum(p107, a107, use_regime=False), ai107_20, min_pred=0.0)

    p_ext, meta = load_expanded_us_panel()
    f_ext, a_ext = build_features(p_ext)
    st_ext, sm_ext, diag_ext = classify_four_state_regime(p_ext, a_ext)
    cur_reg = describe_regime_at(p_ext, st_ext, sm_ext, diag_ext, p_ext.n_days - 1)

    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(p_ext, f_ext, mode="raw")
    rs_break = score_rule_momentum(p_ext, a_ext, use_regime=False)
    abs_g = build_absolute_momentum_guard(p_ext, f_ext, a_ext)
    bot_all = build_causal_bottom_scores(p_ext, f_ext, a_ext, ens_pred)
    sc_bot1_raw = bot_all["BOT1_단순60일바닥(역추세)"]
    sc_bot1_ai = np.where(np.isfinite(sc_bot1_raw) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.50 * ens_rank + 0.50 * sc_bot1_raw, np.nan)
    bot_v2_rule, _ = build_bot5_v2_scores(p_ext, f_ext, a_ext, ens_pred)
    sc_bot_v2_ai = np.where(np.isfinite(bot_v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * bot_v2_rule, np.nan)

    sc_m1 = np.where(np.isfinite(rs_break) & (rs_break > 0) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * a_ext["rs_60d_rank"], np.nan)
    sc_m2 = np.where(np.isfinite(rs_break) & (rs_break > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70), 0.55 * ens_rank + 0.45 * a_ext["rs_60d_rank"], np.nan)
    sc_m3 = np.where(np.isfinite(rs_break) & (rs_break > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.75), 0.50 * ens_rank + 0.50 * a_ext["rs_60d_rank"], np.nan)

    in_base = np.array([bool(meta[s]["in_base107"]) for s in p_ext.symbols])
    m_unseen = ~in_base  # Strictly brand-new ~180 US symbols!
    init_cash = float(MARKET_CONFIG["US"]["initial_cash"])

    rows: List[dict] = []
    yearly: List[dict] = []
    curves_45: Dict[str, List[dict]] = {}

    u_lbl = f"미국확장({p_ext.n_symbols})"
    specs = [
        ("US_M1_확장_RS돌파_5슬롯", u_lbl, "확장 RS 돌파 + 10·20일 AI앙상블 (5슬롯)", sc_m1, POLICY_SWING_TRAIL),
        ("US_M2_확장_RS돌파_집중3슬롯", u_lbl, "확장 RS돌파+절대모멘텀 + AI상위30% (3슬롯 집중)", sc_m2, POL_CONC_3),
        ("US_M3_확장_추세연장3슬롯", u_lbl, "확장 RS돌파+절대모멘텀 + AI상위25% (+10%/-13% 연장)", sc_m3, POL_RUN_3),
        ("US_M4_확장_바닥탈출V2_4슬롯", u_lbl, "확장 바닥탈출 V2 + AI앙상블 (4슬롯)", sc_bot_v2_ai, POL_RUN_4),
        ("US_M5_확장_과매도바닥_단기3~5일", u_lbl, "확장 60일 바닥 과매도 반등 + AI (3~5일 단기)", sc_bot1_ai, POL_SHORT_5D),
    ]

    for pname, sd, ed in PERIODS:
        bh = benchmark_buy_and_hold(p_ext, sd, ed)
        rows.append(_pack("US", pname, "벤치마크_SPY", "벤치마크", "SPY 단순 보유", bh, bh))
        if pname == "full_4.5y":
            curves_45["벤치마크_SPY"] = _downsample_curve(bh.dates, bh.equity)

        r_b = run_backtest(p107, sc107_b1, a107["ma20"], POLICY_SWING_TRAIL, sd, ed, "US_BASE_107_B1", cost_mult=1.0, size_mult_by_day=sm107)
        s_b = run_backtest(p107, sc107_b1, a107["ma20"], POLICY_SWING_TRAIL, sd, ed, "US_BASE_107_B1", cost_mult=1.5, size_mult_by_day=sm107)
        rows.append(_pack("US", pname, "US_BASE_107_B1", "기존 107종목", "기존 미국 돌파 스윙 (비교기준)", r_b, s_b))
        if pname == "full_4.5y":
            curves_45["US_BASE_107_B1"] = _downsample_curve(r_b.dates, r_b.equity)

        res_map: Dict[str, Tuple[BacktestResult, BacktestResult]] = {}
        for mid, ulbl, desc, sc, pol in specs:
            r1 = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid, cost_mult=1.0, size_mult_by_day=sm_ext)
            s1 = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid, cost_mult=1.5, size_mult_by_day=sm_ext)
            ru = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid + "_u", cost_mult=1.0, allowed_symbols=m_unseen, size_mult_by_day=sm_ext)
            res_map[mid] = (r1, s1)
            rows.append(_pack("US", pname, mid, ulbl, desc, r1, s1, ru.metrics["cum_ret_pct"], ru.metrics["mdd_pct"]))
            if pname == "full_4.5y":
                curves_45[mid] = _downsample_curve(r1.dates, r1.equity)

        # M6: Core-Satellite (SPY 50% + M3 50%)
        r_m6 = combine_core_satellite(bh, res_map["US_M3_확장_추세연장3슬롯"][0], 0.50, "US_M6_핵심위성(SPY50+M3_50)", rebalance_days=60, cost_mult=1.0)
        s_m6 = combine_core_satellite(bh, res_map["US_M3_확장_추세연장3슬롯"][1], 0.50, "US_M6_핵심위성(SPY50+M3_50)", rebalance_days=60, cost_mult=1.5)
        rows.append(_pack("US", pname, "US_M6_핵심위성(SPY50+M3_50)", u_lbl, "SPY 50% + 확장 추세연장 M3 50%", r_m6, s_m6))
        if pname == "full_4.5y":
            curves_45["US_M6_핵심위성(SPY50+M3_50)"] = _downsample_curve(r_m6.dates, r_m6.equity)

        # M7: Pure Active Multi-Engine (M3 Trend 50% + M5 Short Oversold Bounce 50%)
        r_m7 = _blend_two_results(res_map["US_M3_확장_추세연장3슬롯"][0], res_map["US_M5_확장_과매도바닥_단기3~5일"][0], 0.50, "US_M7_챔피언결합(추세50+단기바닥50)", init_cash)
        s_m7 = _blend_two_results(res_map["US_M3_확장_추세연장3슬롯"][1], res_map["US_M5_확장_과매도바닥_단기3~5일"][1], 0.50, "US_M7_챔피언결합(추세50+단기바닥50)", init_cash)
        ru_3 = run_backtest(p_ext, sc_m3, a_ext["ma20"], POL_RUN_3, sd, ed, "u3", cost_mult=1.0, allowed_symbols=m_unseen, size_mult_by_day=sm_ext)
        ru_5 = run_backtest(p_ext, sc_bot1_ai, a_ext["ma20"], POL_SHORT_5D, sd, ed, "u5", cost_mult=1.0, allowed_symbols=m_unseen, size_mult_by_day=sm_ext)
        ru_7 = _blend_two_results(ru_3, ru_5, 0.50, "u7", init_cash)
        rows.append(_pack("US", pname, "US_M7_챔피언결합(추세50+단기바닥50)", u_lbl, "확장 추세연장 M3 50% + 단기과매도 M5 50%", r_m7, s_m7, ru_7.metrics["cum_ret_pct"], ru_7.metrics["mdd_pct"]))
        if pname == "full_4.5y":
            curves_45["US_M7_챔피언결합(추세50+단기바닥50)"] = _downsample_curve(r_m7.dates, r_m7.equity)

    for yn, sd, ed in YEAR_WINDOWS:
        bh = benchmark_buy_and_hold(p_ext, sd, ed)
        yearly.append({"market": "US", "year": yn, "model": "벤치마크_SPY", "cum_ret_pct": round(bh.metrics["cum_ret_pct"], 2), "mdd_pct": round(bh.metrics["mdd_pct"], 1), "n_trades": 0})
        yc = {}
        for mid, _, _, sc, pol in specs:
            ry = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid, cost_mult=1.0, size_mult_by_day=sm_ext)
            yc[mid] = ry
            yearly.append({"market": "US", "year": yn, "model": mid, "cum_ret_pct": round(ry.metrics["cum_ret_pct"], 2), "mdd_pct": round(ry.metrics["mdd_pct"], 1), "n_trades": int(ry.metrics["n_trades"])})
        ry6 = combine_core_satellite(bh, yc["US_M3_확장_추세연장3슬롯"], 0.50, "US_M6", rebalance_days=60, cost_mult=1.0)
        ry7 = _blend_two_results(yc["US_M3_확장_추세연장3슬롯"], yc["US_M5_확장_과매도바닥_단기3~5일"], 0.50, "US_M7", init_cash)
        yearly.append({"market": "US", "year": yn, "model": "US_M6_핵심위성(SPY50+M3_50)", "cum_ret_pct": round(ry6.metrics["cum_ret_pct"], 2), "mdd_pct": round(ry6.metrics["mdd_pct"], 1), "n_trades": int(ry6.metrics["n_trades"])})
        yearly.append({"market": "US", "year": yn, "model": "US_M7_챔피언결합(추세50+단기바닥50)", "cum_ret_pct": round(ry7.metrics["cum_ret_pct"], 2), "mdd_pct": round(ry7.metrics["mdd_pct"], 1), "n_trades": int(ry7.metrics["n_trades"])})

    return {
        "n_expanded": p_ext.n_symbols,
        "n_unseen": int(m_unseen.sum()),
        "regime": cur_reg,
        "rows": rows,
        "yearly": yearly,
        "curves_45": curves_45,
    }


def main() -> None:
    kr = run_kr_champions()
    us = run_us_champions()
    payload = {"KR": kr, "US": us}
    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_STUDY_DIR / "champion_study.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    all_rows = kr["rows"] + us["rows"]
    with (OUT_REPORT_DIR / "champion_comparison.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)

    for mkt in ("KR", "US"):
        print(f"\n================ {mkt} CHAMPION MODELS ================")
        for p in ("full_4.5y", "recent_3y", "recent_1y"):
            print(f"\n--- {mkt} {p} ---")
            for r in [x for x in payload[mkt]["rows"] if x["period"] == p]:
                u_s = f"{r['unseen_ret_pct']:+6.1f}%" if r["unseen_ret_pct"] is not None else "    —  "
                print(
                    f"{r['model']:38s} | ret={r['cum_ret_pct']:+7.2f}% | cagr={r['cagr_pct']:+6.2f}% | "
                    f"sh={r['sharpe']:+5.2f} | mdd=-{r['mdd_pct']:4.1f}% | cal={r['calmar']:4.2f} | "
                    f"c1.5={r['cost_1.5x_pct']:+7.2f}% | ex1={r['ex_top_sym_pct']:+7.2f}% | unseen={u_s}"
                )


if __name__ == "__main__":
    main()
