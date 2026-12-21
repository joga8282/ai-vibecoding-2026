"""Wide-Universe (~970 KR + ~750 US) Fundamental + Technical Swing Simulation Study.

Tests Technical-Only vs Fundamental-Filtered (Profit/Debt Guard, Value-Bottom, Earnings Turnaround, GARP)
across a massively expanded universe of ~1,700+ liquid KR & US stocks:

  KR Wide (~970 stocks, KOSPI+KOSDAQ >= 5억/일, OpenDART 2021~2026 exact filing_date+1d):
    - Compares universe tiers side-by-side: 대형158 -> 대형중형309 -> 543 -> 전체 ~970종목!
    - Tests:
        1) 차트전용 (재무 미사용)
        2) 적자·부실제외 (영업이익·순이익 흑자/턴어라운드 & 건전부채)
        3) 저평가바닥+추세 (흑자 + PBR<=2.5 & PER<=25 + 바닥V2 + 퀄리티밸류)
        4) 실적성장·턴어라운드+바닥 (흑자 + 영업이익 성장/턴어라운드 + PBR<=3.5 + 바닥V2)

  US Wide (~750 stocks, full S&P 500 + existing 284 + S&P 400 MidCap, Yahoo PIT +90d/+45d):
    - Compares 284 vs Full ~750 stocks + Pure Unseen Newly Added (~450+) OOS!
    - Tests:
        1) 차트전용 (재무 미사용, RS돌파+절대모멘텀+AI상위30%)
        2) 적자·부실제외 (흑자 + ROE>=5%/턴어라운드)
        3) GARP합리가치+추세돌파 (흑자 + 합리적 밸류/고성장 + 퀄리티밸류 랭킹)
        4) 실적성장+바닥추세전환 (흑자 + 영업이익 YoY>0/턴어라운드 + 바닥V2)
        5) 저평가바닥+추세전환 (흑자 + PBR/PER 하위 50% + ROE/개선 + 바닥V2)
        6) 이원화 결합 (GARP돌파 50% + 실적바닥 50%)

Safety:
  - Strictly offline research / PAPER ONLY. Zero edits to app/, data/, .env, or live locks.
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

from champion_study import POL_CONC_3, _downsample_curve, _pack, build_multi_horizon_ai_ensemble  # noqa: E402
from collect_fundamentals import build_causal_fundamental_panel  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from engine import BacktestResult, benchmark_buy_and_hold, run_backtest  # noqa: E402
from expand_wide_universes import (  # noqa: E402
    load_wide_fundamentals,
    load_wide_kr_panel,
    load_wide_us_panel,
)
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import build_features  # noqa: E402
from fundamental_study import KR_PERIODS, US_PERIODS, _format_today_candidates  # noqa: E402
from regime import classify_four_state_regime, describe_regime_at  # noqa: E402
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS, _blend_two_results  # noqa: E402

OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-wide-fundamental-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-wide-fundamental"


def run_kr_wide_study() -> dict:
    p, meta = load_wide_kr_panel()
    kr_fund = load_wide_fundamentals("KR")
    fp = build_causal_fundamental_panel(p, kr_fund)

    f_tech, a = build_features(p)
    st, sm, diag = classify_four_state_regime(p, a)
    cur_reg = describe_regime_at(p, st, sm, diag, p.n_days - 1)

    # Train 10d+20d Purged Walk-Forward Excess-LGBM on ALL ~970 KR stocks!
    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(p, f_tech, mode="excess")
    bot_v2_rule, _ = build_bot5_v2_scores(p, f_tech, a, ens_pred)

    prof = fp["op_profitable"]
    debt = fp["debt_ratio"]
    roe = fp["roe"]
    pbr = fp["pbr"]
    per = fp["per"]
    gr = fp["op_growth"]
    turn = fp["turnaround"]
    vr = fp["value_rank"]
    qv = fp["quality_value_score"]
    has_f = fp["has_fund"] > 0.5
    qv_safe = np.where(np.isfinite(qv), qv, 0.5)

    # 1) Technical-only score (재무 미사용)
    sc_tech = np.where(
        np.isfinite(bot_v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0),
        0.55 * ens_rank + 0.45 * bot_v2_rule,
        np.nan,
    )
    sc_tech_top25 = np.where(
        np.isfinite(bot_v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.75),
        0.60 * ens_rank + 0.40 * bot_v2_rule,
        np.nan,
    )

    # 2) Profit & Healthy-Debt Guard (적자·부실 기업 제외; 흑자·고ROE 금융주 허용)
    not_loss = (~has_f) | (prof >= 0.5) | (turn >= 0.5)
    strict_prof = has_f & ((prof >= 0.5) | (turn >= 0.5))
    healthy_debt = (~np.isfinite(debt)) | (debt <= 3.0) | (np.isfinite(roe) & (roe >= 0.08))
    safe_ok = not_loss & healthy_debt

    sc_safe = np.where(safe_ok & np.isfinite(sc_tech), sc_tech, np.nan)
    sc_safe_top25 = np.where(safe_ok & np.isfinite(sc_tech_top25), sc_tech_top25, np.nan)

    # 3) Value-Bottom + Trend Turnaround (저평가 PBR<=2.5 · PER<=25 + 흑자 + 바닥V2)
    val_ok = (
        strict_prof
        & healthy_debt
        & ((np.isfinite(pbr) & (pbr <= 2.5)) | (np.isfinite(vr) & (vr >= 0.50)))
        & ((np.isfinite(per) & (per <= 25.0)) | (turn >= 0.5) | (~np.isfinite(per)))
    )
    sc_val = np.where(
        val_ok & np.isfinite(bot_v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0),
        0.45 * ens_rank + 0.35 * qv_safe + 0.20 * bot_v2_rule,
        np.nan,
    )

    # 4) Earnings Growth / Turnaround + Reasonable Value + Bottom V2 (실적성장·턴어라운드 + 적정밸류 + 바닥V2)
    turn_ok = (
        strict_prof
        & healthy_debt
        & ((np.isfinite(gr) & (gr > 0.0)) | (turn >= 0.5))
        & ((~np.isfinite(pbr)) | (pbr <= 3.5))
    )
    sc_turn = np.where(
        turn_ok & np.isfinite(bot_v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.65),
        0.50 * ens_rank + 0.30 * qv_safe + 0.20 * bot_v2_rule,
        np.nan,
    )

    tiers = np.array([meta[s]["tier"] for s in p.symbols])
    in_ext543 = np.array([bool(meta[s].get("in_ext543", False)) for s in p.symbols])
    in_base108 = np.array([bool(meta[s].get("in_base108", False)) for s in p.symbols])

    m_large = tiers == "대형우량주"
    m_lm = m_large | (tiers == "중형주")
    m_543 = in_ext543
    m_all = np.ones(p.n_symbols, dtype=bool)
    m_small_only = (tiers == "중소형주") | (tiers == "소형활성주")
    m_new_unseen = ~in_ext543  # Brand-new ~430 stocks never seen in prior study!
    m_unseen_860 = ~in_base108

    rows: List[dict] = []
    yearly: List[dict] = []
    curves: Dict[str, List[dict]] = {}

    specs = [
        # Tier progression: Large -> Large+Mid -> 543 -> Full ~970 (Tech-Only vs Profit-Guard vs Value vs Turnaround)
        ("KR_W1_대형158_차트전용", f"대형({int(m_large.sum())})", "대형우량주 · 재무 미사용 (비교기준)", sc_tech, POL_CONC_3, m_large),
        ("KR_W2_대형158_적자부실제외", f"대형({int(m_large.sum())})", "대형우량주 · 흑자+건전부채 필터", sc_safe, POL_CONC_3, m_large),
        ("KR_W3_대형중형309_차트전용", f"대형+중형({int(m_lm.sum())})", "대형+중형 309 · 재무 미사용 + AI상위25%", sc_tech_top25, POL_CONC_3, m_lm),
        ("KR_W4_대형중형309_적자부실제외", f"대형+중형({int(m_lm.sum())})", "대형+중형 309 · 흑자+건전부채 + AI상위25%", sc_safe_top25, POL_CONC_3, m_lm),
        ("KR_W5_전체약970_차트전용", f"전종목({int(m_all.sum())})", "코스피+코스닥 전종목(≥5억) · 재무 미사용", sc_tech_top25, POL_CONC_3, m_all),
        ("KR_W6_전체약970_적자부실제외", f"전종목({int(m_all.sum())})", "전종목(≥5억) · 적자·부실제외 + AI상위25%", sc_safe_top25, POL_CONC_3, m_all),
        ("KR_W7_전체약970_저평가바닥", f"전종목({int(m_all.sum())})", "전종목(≥5억) · 흑자+PBR≤2.5·PER≤25+바닥V2", sc_val, POL_CONC_3, m_all),
        ("KR_W8_전체약970_실적턴어라운드", f"전종목({int(m_all.sum())})", "전종목(≥5억) · 흑자+영업이익성장+PBR≤3.5+바닥V2", sc_turn, POL_CONC_3, m_all),
        ("KR_W9_중소형소형_차트전용", f"중소·소형({int(m_small_only.sum())})", "중소형+소형(5~100억) · 재무 미사용", sc_tech_top25, POL_CONC_3, m_small_only),
        ("KR_W10_중소형소형_적자부실제외", f"중소·소형({int(m_small_only.sum())})", "중소형+소형(5~100억) · 흑자+건전부채 필터", sc_safe_top25, POL_CONC_3, m_small_only),
        ("KR_W11_중소형소형_저평가바닥", f"중소·소형({int(m_small_only.sum())})", "중소형+소형(5~100억) · 흑자+PBR≤2.5+바닥V2", sc_val, POL_CONC_3, m_small_only),
    ]

    for pname, sd, ed in KR_PERIODS:
        bh = benchmark_buy_and_hold(p, sd, ed)
        rows.append(_pack("KR", pname, "벤치마크_KOSPI0", "벤치마크", "KOSPI0 단순 보유", bh, bh))
        if pname == "full_4.5y":
            curves["벤치마크_KOSPI0"] = _downsample_curve(bh.dates, bh.equity)

        for mid, ulbl, desc, sc, pol, mask in specs:
            r1 = run_backtest(p, sc, a["ma20"], pol, sd, ed, mid, cost_mult=1.0, allowed_symbols=mask, size_mult_by_day=sm)
            s1 = run_backtest(p, sc, a["ma20"], pol, sd, ed, mid, cost_mult=1.5, allowed_symbols=mask, size_mult_by_day=sm)
            # Pure unseen OOS on ~860 non-base108 symbols (or ~430 newly added symbols for full-universe models)
            u_mask = m_new_unseen if "전체약970" in mid or "중소형" in mid else m_unseen_860 & mask
            if int(u_mask.sum()) >= 20:
                ru = run_backtest(p, sc, a["ma20"], pol, sd, ed, mid + "_u", cost_mult=1.0, allowed_symbols=u_mask, size_mult_by_day=sm)
                u_ret, u_mdd = ru.metrics["cum_ret_pct"], ru.metrics["mdd_pct"]
            else:
                u_ret, u_mdd = None, None
            rows.append(_pack("KR", pname, mid, ulbl, desc, r1, s1, u_ret, u_mdd))
            if pname == "full_4.5y" and mid in (
                "KR_W1_대형158_차트전용",
                "KR_W2_대형158_적자부실제외",
                "KR_W4_대형중형309_적자부실제외",
                "KR_W5_전체약970_차트전용",
                "KR_W6_전체약970_적자부실제외",
                "KR_W7_전체약970_저평가바닥",
                "KR_W8_전체약970_실적턴어라운드",
            ):
                curves[mid] = _downsample_curve(r1.dates, r1.equity)

    for yn, sd, ed in YEAR_WINDOWS:
        bh = benchmark_buy_and_hold(p, sd, ed)
        yearly.append({"market": "KR", "year": yn, "model": "벤치마크_KOSPI0", "cum_ret_pct": round(bh.metrics["cum_ret_pct"], 2), "mdd_pct": round(bh.metrics["mdd_pct"], 1), "n_trades": 0})
        for mid, _, _, sc, pol, mask in specs[:8]:
            ry = run_backtest(p, sc, a["ma20"], pol, sd, ed, mid, cost_mult=1.0, allowed_symbols=mask, size_mult_by_day=sm)
            yearly.append({"market": "KR", "year": yn, "model": mid, "cum_ret_pct": round(ry.metrics["cum_ret_pct"], 2), "mdd_pct": round(ry.metrics["mdd_pct"], 1), "n_trades": int(ry.metrics["n_trades"])})

    cov = {}
    for d in ("2022-07-01", "2023-12-19", "2025-12-19", "2026-12-18"):
        idx = next((k for k, x in enumerate(p.dates) if x >= d), p.n_days - 1)
        cov[p.dates[idx]] = {
            "total_fund_pct": round(float(np.mean(fp["has_fund"][idx])) * 100.0, 1),
            "total_pbr_pct": round(float(np.mean(np.isfinite(fp["pbr"][idx]))) * 100.0, 1),
        }

    tier_counts = {
        "total": p.n_symbols,
        "대형우량주": int(m_large.sum()),
        "중형주": int((tiers == "중형주").sum()),
        "중소형주": int((tiers == "중소형주").sum()),
        "소형활성주": int((tiers == "소형활성주").sum()),
        "신규추가": int(m_new_unseen.sum()),
    }

    today_cands = _format_today_candidates(
        "KR", p, meta, a, fp,
        {
            "전체_적자부실제외": sc_safe_top25,
            "전체_저평가바닥(PBR≤2.5)": sc_val,
            "전체_실적턴어라운드": sc_turn,
            "대형158_적자부실제외": np.where(m_large[None, :], sc_safe, np.nan),
        },
        allowed_mask=None,
        top_n=20,
    )
    return {
        "regime": cur_reg,
        "counts": tier_counts,
        "coverage": cov,
        "rows": rows,
        "yearly": yearly,
        "curves": curves,
        "today_candidates": today_cands,
        "last_date": p.dates[-1],
    }


def run_us_wide_study() -> dict:
    p, meta = load_wide_us_panel()
    us_fund = load_wide_fundamentals("US")
    fp = build_causal_fundamental_panel(p, us_fund)

    f_tech, a = build_features(p)
    st, sm, diag = classify_four_state_regime(p, a)
    cur_reg = describe_regime_at(p, st, sm, diag, p.n_days - 1)

    # Train 10d+20d Purged Walk-Forward Raw-LGBM on ALL ~750 US stocks!
    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(p, f_tech, mode="raw")
    rs_break = score_rule_momentum(p, a, use_regime=False)
    abs_g = build_absolute_momentum_guard(p, f_tech, a)
    bot_v2_rule, _ = build_bot5_v2_scores(p, f_tech, a, ens_pred)

    prof = fp["op_profitable"]
    roe = fp["roe"]
    per = fp["per"]
    gr = fp["op_growth"]
    turn = fp["turnaround"]
    vr = fp["value_rank"]
    qv = fp["quality_value_score"]
    has_f = fp["has_fund"] > 0.5
    qv_safe = np.where(np.isfinite(qv), qv, 0.5)

    # 1) Technical-only RS breakout + AbsMom + AI top 30%
    sc_tech = np.where(
        np.isfinite(rs_break) & (rs_break > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70),
        0.55 * ens_rank + 0.45 * a["rs_60d_rank"],
        np.nan,
    )

    # 2) Profit & ROE Quality Guard (적자·저ROE 부실주 제외)
    not_loss = (~has_f) | (prof >= 0.5) | (turn >= 0.5)
    qual_ok = not_loss & ((~np.isfinite(roe)) | (roe >= 0.05) | (turn >= 0.5))
    sc_safe = np.where(qual_ok & np.isfinite(sc_tech), sc_tech, np.nan)

    # 3) GARP Reasonable Value + Growth + Trend Breakout
    garp_ok = (
        not_loss
        & (
            (~has_f)
            | (np.isfinite(per) & (per <= 45.0))
            | (np.isfinite(vr) & (vr >= 0.40))
            | (np.isfinite(gr) & (gr >= 0.25))
            | (turn >= 0.5)
        )
    )
    sc_garp = np.where(
        garp_ok & np.isfinite(rs_break) & (rs_break > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.65),
        0.45 * ens_rank + 0.30 * a["rs_60d_rank"] + 0.25 * qv_safe,
        np.nan,
    )

    # 4) Earnings Growth / Turnaround + Bottom V2
    turn_ok = (
        has_f
        & ((prof >= 0.5) | (turn >= 0.5))
        & ((np.isfinite(gr) & (gr > 0.10)) | (turn >= 0.5))
        & ((~np.isfinite(roe)) | (roe >= 0.08) | (turn >= 0.5))
    )
    sc_turn_bot = np.where(
        turn_ok & np.isfinite(bot_v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.65),
        0.45 * ens_rank + 0.35 * qv_safe + 0.20 * bot_v2_rule,
        np.nan,
    )

    # 5) Value-Bottom + Trend Turnaround (PBR/PER Cheaper 50% + Profitable + Bottom V2)
    val_bot_ok = (
        has_f
        & ((prof >= 0.5) | (turn >= 0.5))
        & (np.isfinite(vr) & (vr >= 0.50))
        & ((np.isfinite(roe) & (roe >= 0.08)) | (np.isfinite(gr) & (gr > 0.0)) | (turn >= 0.5))
    )
    sc_val_bot = np.where(
        val_bot_ok & np.isfinite(bot_v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0),
        0.40 * ens_rank + 0.40 * qv_safe + 0.20 * bot_v2_rule,
        np.nan,
    )

    in_ext284 = np.array([bool(meta[s].get("in_ext284", False)) for s in p.symbols])
    m_all = np.ones(p.n_symbols, dtype=bool)
    m_new_only = ~in_ext284  # Strictly brand-new ~450+ US stocks (S&P 500 + S&P 400 MidCap)!
    init_cash = float(MARKET_CONFIG["US"]["initial_cash"])

    u_all = f"미국전체({p.n_symbols})"
    u_284 = f"기존확장({int(in_ext284.sum())})"
    u_new = f"신규추가({int(m_new_only.sum())})"

    specs = [
        ("US_W0_기존284_차트전용", u_284, "기존 284종목 · 차트+AI 전용 (비교기준)", sc_tech, POL_CONC_3, in_ext284),
        ("US_W1_전체_차트전용(재무미사용)", u_all, "S&P500+중형 전체 · 차트+AI 전용 (재무 미사용)", sc_tech, POL_CONC_3, m_all),
        ("US_W2_전체_적자부실제외(흑자+ROE)", u_all, "전체 · 흑자 + ROE≥5%/턴어라운드 가드", sc_safe, POL_CONC_3, m_all),
        ("US_W3_전체_GARP합리가치+추세돌파", u_all, "전체 · 흑자 + 합리가치/고성장(GARP) + 퀄리티밸류", sc_garp, POL_CONC_3, m_all),
        ("US_W4_전체_실적성장+바닥추세전환", u_all, "전체 · 흑자 + 영업이익+10%/턴어라운드 + 바닥V2", sc_turn_bot, POL_CONC_3, m_all),
        ("US_W5_전체_저평가바닥(PBR·PER)", u_all, "전체 · 흑자 + PBR/PER 하위50% 저평가 + 바닥V2", sc_val_bot, POL_CONC_3, m_all),
        ("US_W6_신규S&P500·400단독_GARP", u_new, "완전 신규 추가 종목만 단독 검증 (GARP)", sc_garp, POL_CONC_3, m_new_only),
    ]

    rows: List[dict] = []
    yearly: List[dict] = []
    curves: Dict[str, List[dict]] = {}

    for pname, sd, ed in US_PERIODS:
        bh = benchmark_buy_and_hold(p, sd, ed)
        rows.append(_pack("US", pname, "벤치마크_SPY", "벤치마크", "SPY 단순 보유", bh, bh))
        if pname == "pit_3.5y":
            curves["벤치마크_SPY"] = _downsample_curve(bh.dates, bh.equity)

        res_map: Dict[str, Tuple[BacktestResult, BacktestResult]] = {}
        for mid, ulbl, desc, sc, pol, mask in specs:
            r1 = run_backtest(p, sc, a["ma20"], pol, sd, ed, mid, cost_mult=1.0, allowed_symbols=mask, size_mult_by_day=sm)
            s1 = run_backtest(p, sc, a["ma20"], pol, sd, ed, mid, cost_mult=1.5, allowed_symbols=mask, size_mult_by_day=sm)
            ru = run_backtest(p, sc, a["ma20"], pol, sd, ed, mid + "_u", cost_mult=1.0, allowed_symbols=m_new_only, size_mult_by_day=sm)
            res_map[mid] = (r1, s1)
            rows.append(_pack("US", pname, mid, ulbl, desc, r1, s1, ru.metrics["cum_ret_pct"], ru.metrics["mdd_pct"]))
            if pname == "pit_3.5y" and mid != "US_W6_신규S&P500·400단독_GARP":
                curves[mid] = _downsample_curve(r1.dates, r1.equity)

        # Blend: 50% GARP Breakout + 50% Earnings Turnaround Bottom
        r_b = _blend_two_results(res_map["US_W3_전체_GARP합리가치+추세돌파"][0], res_map["US_W4_전체_실적성장+바닥추세전환"][0], 0.50, "US_W7_이원화(GARP50+실적바닥50)", init_cash)
        s_b = _blend_two_results(res_map["US_W3_전체_GARP합리가치+추세돌파"][1], res_map["US_W4_전체_실적성장+바닥추세전환"][1], 0.50, "US_W7_이원화(GARP50+실적바닥50)", init_cash)
        ru_g = run_backtest(p, sc_garp, a["ma20"], POL_CONC_3, sd, ed, "ug", cost_mult=1.0, allowed_symbols=m_new_only, size_mult_by_day=sm)
        ru_t = run_backtest(p, sc_turn_bot, a["ma20"], POL_CONC_3, sd, ed, "ut", cost_mult=1.0, allowed_symbols=m_new_only, size_mult_by_day=sm)
        ru_b = _blend_two_results(ru_g, ru_t, 0.50, "ub", init_cash)
        rows.append(_pack("US", pname, "US_W7_이원화(GARP50+실적바닥50)", u_all, "GARP 추세돌파 50% + 실적성장 바닥 50%", r_b, s_b, ru_b.metrics["cum_ret_pct"], ru_b.metrics["mdd_pct"]))
        if pname == "pit_3.5y":
            curves["US_W7_이원화(GARP50+실적바닥50)"] = _downsample_curve(r_b.dates, r_b.equity)

    for yn, sd, ed in YEAR_WINDOWS:
        bh = benchmark_buy_and_hold(p, sd, ed)
        yearly.append({"market": "US", "year": yn, "model": "벤치마크_SPY", "cum_ret_pct": round(bh.metrics["cum_ret_pct"], 2), "mdd_pct": round(bh.metrics["mdd_pct"], 1), "n_trades": 0})
        yc = {}
        for mid, _, _, sc, pol, mask in specs[:6]:
            ry = run_backtest(p, sc, a["ma20"], pol, sd, ed, mid, cost_mult=1.0, allowed_symbols=mask, size_mult_by_day=sm)
            yc[mid] = ry
            yearly.append({"market": "US", "year": yn, "model": mid, "cum_ret_pct": round(ry.metrics["cum_ret_pct"], 2), "mdd_pct": round(ry.metrics["mdd_pct"], 1), "n_trades": int(ry.metrics["n_trades"])})
        ry7 = _blend_two_results(yc["US_W3_전체_GARP합리가치+추세돌파"], yc["US_W4_전체_실적성장+바닥추세전환"], 0.50, "US_W7", init_cash)
        yearly.append({"market": "US", "year": yn, "model": "US_W7_이원화(GARP50+실적바닥50)", "cum_ret_pct": round(ry7.metrics["cum_ret_pct"], 2), "mdd_pct": round(ry7.metrics["mdd_pct"], 1), "n_trades": int(ry7.metrics["n_trades"])})

    cov = {}
    for d in ("2023-07-03", "2023-12-19", "2025-12-19", "2026-12-18"):
        idx = next((k for k, x in enumerate(p.dates) if x >= d), p.n_days - 1)
        cov[p.dates[idx]] = {
            "total_fund_pct": round(float(np.mean(fp["has_fund"][idx])) * 100.0, 1),
            "total_pbr_pct": round(float(np.mean(np.isfinite(fp["pbr"][idx]))) * 100.0, 1),
        }

    counts = {
        "total": p.n_symbols,
        "기존284": int(in_ext284.sum()),
        "신규추가": int(m_new_only.sum()),
    }

    today_cands = _format_today_candidates(
        "US", p, meta, a, fp,
        {
            "전체_GARP추세돌파": sc_garp,
            "전체_실적성장바닥": sc_turn_bot,
            "전체_저평가바닥": sc_val_bot,
            "전체_적자부실제외": sc_safe,
        },
        allowed_mask=None,
        top_n=20,
    )
    return {
        "regime": cur_reg,
        "counts": counts,
        "coverage": cov,
        "rows": rows,
        "yearly": yearly,
        "curves": curves,
        "today_candidates": today_cands,
        "last_date": p.dates[-1],
    }


def write_outputs(payload: dict) -> None:
    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_STUDY_DIR / "wide_fundamental_study.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    all_rows = payload["KR"]["rows"] + payload["US"]["rows"]
    with (OUT_REPORT_DIR / "summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)

    kr_n = payload["KR"]["counts"]["total"]
    us_n = payload["US"]["counts"]["total"]
    lines = [
        f"# 대규모 유니버스(국내 {kr_n}종목 · 미국 {us_n}종목, 총 {kr_n+us_n:,}종목) 기본적 분석 + 기술적 바닥·추세 시뮬레이션",
        "",
        "> **주의:** 과거 데이터 기반 모의(PAPER) 시뮬레이션이며 미래 수익이나 손실 방지를 보장하지 않습니다.",
        "",
        "## 1. 확장 유니버스 구성",
        f"- **국내 ({kr_n}종목):** `{json.dumps(payload['KR']['counts'], ensure_ascii=False)}` · 재무 커버리지 `{json.dumps(payload['KR']['coverage'], ensure_ascii=False)}`",
        f"- **미국 ({us_n}종목):** `{json.dumps(payload['US']['counts'], ensure_ascii=False)}` · 재무 커버리지 `{json.dumps(payload['US']['coverage'], ensure_ascii=False)}`",
        "",
    ]
    for mkt, periods in (("KR", [x[0] for x in KR_PERIODS]), ("US", [x[0] for x in US_PERIODS])):
        lines.append(f"## {'2. 국내(KR)' if mkt == 'KR' else '3. 미국(US)'} 대규모 유니버스 비교")
        for p in periods:
            lines.append(f"\n### {mkt} — `{p}`")
            lines.append("| 모델 | 대상 | 누적수익률 | 연복리 | 샤프 | MDD | 거래수 | 승률 | 비용1.5x | 상위1제외 | 신규종목OOS |")
            lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
            for r in [x for x in payload[mkt]["rows"] if x["period"] == p]:
                u_s = f"{r['unseen_ret_pct']:+.1f}%" if r["unseen_ret_pct"] is not None else "—"
                lines.append(
                    f"| {r['model']} | {r['universe']} | {r['cum_ret_pct']:+.2f}% | {r['cagr_pct']:+.2f}% | "
                    f"{r['sharpe']:+.2f} | -{r['mdd_pct']:.1f}% | {r['n_trades']} | {r['win_rate_pct']:.1f}% | "
                    f"{r['cost_1.5x_pct']:+.2f}% | {r['ex_top_sym_pct']:+.2f}% | {u_s} |"
                )
        lines.append("")
    (OUT_REPORT_DIR / "analysis.md").write_text("\n".join(lines), encoding="utf-8")

    data_json = json.dumps(payload, ensure_ascii=False)
    html = f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8"/>
<title>대규모 유니버스({kr_n+us_n:,}종목) 기본적 분석 + 기술적 바닥·추세 대시보드</title>
<style>
  :root {{ --bg:#0b1020; --card:#131b31; --line:#24304f; --txt:#e8edf7; --mut:#94a3b8; --up:#34d399; --dn:#f87171; --acc:#60a5fa; --gold:#fbbf24; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Pretendard",sans-serif; background:var(--bg); color:var(--txt); line-height:1.5; }}
  .wrap {{ max-width:1400px; margin:0 auto; padding:24px; }}
  h1 {{ font-size:23px; margin:0 0 8px; }}
  .sub {{ color:var(--mut); font-size:13px; margin-bottom:18px; }}
  .tabs {{ display:flex; gap:8px; margin-bottom:16px; flex-wrap:wrap; }}
  .tab {{ padding:9px 15px; border-radius:8px; background:var(--card); border:1px solid var(--line); color:var(--txt); cursor:pointer; font-weight:600; font-size:13px; }}
  .tab.active {{ background:var(--acc); color:#061224; border-color:var(--acc); }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:18px; margin-bottom:18px; }}
  .card h2 {{ font-size:16px; margin:0 0 12px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:12px; margin-bottom:16px; }}
  .kpi {{ background:#0e1529; border:1px solid var(--line); border-radius:10px; padding:12px 14px; }}
  .kpi .lbl {{ font-size:12px; color:var(--mut); }}
  .kpi .val {{ font-size:19px; font-weight:700; margin-top:4px; }}
  .pos {{ color:var(--up); }} .neg {{ color:var(--dn); }} .gold {{ color:var(--gold); }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
  th, td {{ padding:8px 10px; border-bottom:1px solid var(--line); text-align:right; }}
  th:first-child, td:first-child, th:nth-child(2), td:nth-child(2), th:nth-child(3), td:nth-child(3) {{ text-align:left; }}
  th {{ color:var(--mut); font-weight:600; background:#0f172b; }}
  tr.hl {{ background:rgba(52,211,153,0.10); }}
  .badge {{ display:inline-block; padding:2px 7px; border-radius:999px; font-size:11px; font-weight:600; }}
  .b-val {{ background:rgba(52,211,153,0.18); color:#6ee7b7; }}
  .b-trn {{ background:rgba(251,191,36,0.18); color:#fde68a; }}
  .b-gro {{ background:rgba(96,165,250,0.18); color:#93c5fd; }}
  .b-bad {{ background:rgba(248,113,113,0.18); color:#fca5a5; }}
  .legend {{ display:flex; gap:14px; flex-wrap:wrap; font-size:12px; margin-bottom:8px; color:var(--mut); }}
  .dot {{ display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:5px; vertical-align:middle; }}
  .notice {{ font-size:12px; color:var(--mut); border-left:3px solid var(--gold); padding:8px 12px; background:#0e1529; border-radius:6px; margin-bottom:16px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>🌐 대규모 유니버스 (국내 {kr_n:,}종목 · 미국 {us_n:,}종목 = 총 {kr_n+us_n:,}종목) 재무+기술 시뮬레이션</h1>
  <div class="sub">엄격한 Point-in-Time(OpenDART 공시일+1일 / 미국 10-K +90일·10-Q +45일) 무누수 검증 · PAPER 연구 대시보드</div>
  <div class="notice">⚠️ 과거 데이터 기반 모의(PAPER) 시뮬레이션이며 미래 수익을 보장하지 않습니다. 거래대금·유동성 티어별(대형/중형/중소형/소형) 차이를 함께 확인하세요.</div>
  <div class="tabs">
    <button class="tab active" id="btn-KR" onclick="selectMarket('KR')">🇰🇷 국내 전체 ({kr_n:,}종목 · OpenDART 4.5년)</button>
    <button class="tab" id="btn-US" onclick="selectMarket('US')">🇺🇸 미국 전체 ({us_n:,}종목 · S&amp;P500+400 PIT 3.5년)</button>
  </div>
  <div id="period-tabs" class="tabs"></div>
  <div id="kpi-grid" class="grid"></div>
  <div class="card">
    <h2 id="chart-title">누적 수익률 곡선</h2>
    <div id="chart-legend" class="legend"></div>
    <svg id="eq-svg" viewBox="0 0 1120 330" width="100%" height="330" style="background:#0a1020;border-radius:8px;border:1px solid #24304f;"></svg>
  </div>
  <div class="card">
    <h2>규모별·재무필터별 성과 및 과최적화 방지 게이트 비교</h2>
    <div style="overflow-x:auto;"><table id="cmp-table"></table></div>
  </div>
  <div class="card">
    <h2>연도별 수익률 비교</h2>
    <div style="overflow-x:auto;"><table id="yr-table"></table></div>
  </div>
  <div class="card">
    <h2 id="cand-title">최신 기준일 대규모 유니버스 매수 후보 (PBR·PER·ROE·부채·영업이익YoY)</h2>
    <div id="cand-tabs" class="tabs"></div>
    <div style="overflow-x:auto;"><table id="cand-table"></table></div>
  </div>
</div>
<script>
const DATA = {data_json};
let curMkt = "KR";
let curPeriod = "full_4.5y";
let curCandTab = "";
const COLORS = ["#94a3b8","#60a5fa","#34d399","#fbbf24","#f472b6","#a78bfa","#38bdf8","#fb923c"];

function fmtPct(v) {{
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const cls = v >= 0 ? "pos" : "neg";
  return `<span class="${{cls}}">${{v >= 0 ? "+" : ""}}${{Number(v).toFixed(2)}}%</span>`;
}}
function fmtNum(v, d=2, suf="") {{
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return Number(v).toFixed(d) + suf;
}}
function selectMarket(m) {{
  curMkt = m;
  document.getElementById("btn-KR").classList.toggle("active", m === "KR");
  document.getElementById("btn-US").classList.toggle("active", m === "US");
  curPeriod = m === "KR" ? "full_4.5y" : "pit_3.5y";
  const cKeys = Object.keys(DATA[m]["today_candidates"]);
  curCandTab = cKeys[0] || "";
  render();
}}
function selectPeriod(p) {{ curPeriod = p; render(); }}
function selectCand(k) {{ curCandTab = k; renderCands(); }}

function renderChart(curves) {{
  const svg = document.getElementById("eq-svg");
  const leg = document.getElementById("chart-legend");
  const keys = Object.keys(curves);
  let minY = 0, maxY = 10, allDates = [];
  keys.forEach(k => {{
    curves[k].forEach(pt => {{ if (pt.r < minY) minY = pt.r; if (pt.r > maxY) maxY = pt.r; }});
    if (curves[k].length > allDates.length) allDates = curves[k].map(x => x.d);
  }});
  const padY = Math.max(5, (maxY - minY) * 0.08);
  minY -= padY; maxY += padY;
  const W = 1120, H = 330, L = 62, R = 20, T = 18, B = 32;
  const xOf = (i, n) => L + (i / Math.max(1, n - 1)) * (W - L - R);
  const yOf = (v) => T + (1 - (v - minY) / Math.max(1e-6, maxY - minY)) * (H - T - B);
  let g = "";
  for (let i = 0; i <= 4; i++) {{
    const val = minY + (i / 4) * (maxY - minY);
    const y = yOf(val);
    g += `<line x1="${{L}}" y1="${{y}}" x2="${{W-R}}" y2="${{y}}" stroke="#1e293b" stroke-width="1"/>`;
    g += `<text x="${{L-8}}" y="${{y+4}}" fill="#94a3b8" font-size="11" text-anchor="end">${{val.toFixed(0)}}%</text>`;
  }}
  let legHtml = "";
  keys.forEach((k, idx) => {{
    const arr = curves[k];
    if (!arr || arr.length < 2) return;
    const col = COLORS[idx % COLORS.length];
    const dash = k.includes("벤치마크") ? 'stroke-dasharray="5 4"' : "";
    const pts = arr.map((pt, i) => `${{xOf(i, arr.length).toFixed(1)}},${{yOf(pt.r).toFixed(1)}}`).join(" ");
    g += `<polyline fill="none" stroke="${{col}}" stroke-width="2.2" ${{dash}} points="${{pts}}"/>`;
    const lastR = arr[arr.length - 1].r;
    legHtml += `<span><span class="dot" style="background:${{col}}"></span>${{k}} (${{lastR >= 0 ? "+" : ""}}${{lastR.toFixed(1)}}%)</span>`;
  }});
  if (allDates.length >= 2) {{
    [0, Math.floor(allDates.length/2), allDates.length - 1].forEach(idx => {{
      g += `<text x="${{xOf(idx, allDates.length)}}" y="${{H-10}}" fill="#94a3b8" font-size="11" text-anchor="middle">${{allDates[idx]}}</text>`;
    }});
  }}
  svg.innerHTML = g;
  leg.innerHTML = legHtml;
}}

function renderCands() {{
  const d = DATA[curMkt];
  const cKeys = Object.keys(d["today_candidates"]);
  document.getElementById("cand-tabs").innerHTML = cKeys.map(k =>
    `<button class="tab ${{k === curCandTab ? "active" : ""}}" onclick="selectCand('${{k}}')">${{k}} (${{d["today_candidates"][k].length}})</button>`
  ).join("");
  const rows = d["today_candidates"][curCandTab] || [];
  let html = "<thead><tr><th>종목</th><th>종목명</th><th>종가</th><th>점수</th><th>RS60</th><th>PBR</th><th>PER</th><th>ROE</th><th>부채비율</th><th>영업이익YoY</th><th>재무판정</th></tr></thead><tbody>";
  if (!rows.length) {{
    html += `<tr><td colspan="11" style="text-align:center;color:#94a3b8;padding:18px;">기준일(${{d["last_date"]}}) 현재 진입 후보 없음</td></tr>`;
  }} else {{
    rows.forEach(r => {{
      const bc = r["verdict"] === "저평가우량" || r["verdict"] === "가치매력" ? "b-val"
               : r["verdict"] === "실적턴어라운드" ? "b-trn"
               : r["verdict"] === "적자주의" ? "b-bad" : "b-gro";
      html += `<tr><td><b>${{r["symbol"]}}</b></td><td>${{r["name"]}}</td><td>${{r["close"].toLocaleString()}}</td><td>${{fmtNum(r["score"],3)}}</td><td>${{fmtNum(r["rs60"],1,"%")}}</td><td>${{fmtNum(r["pbr"],2,"x")}}</td><td>${{fmtNum(r["per"],1,"x")}}</td><td>${{fmtNum(r["roe_pct"],1,"%")}}</td><td>${{fmtNum(r["debt_pct"],0,"%")}}</td><td>${{fmtPct(r["op_yoy_pct"])}}</td><td><span class="badge ${{bc}}">${{r["verdict"]}}</span></td></tr>`;
    }});
  }}
  html += "</tbody>";
  document.getElementById("cand-table").innerHTML = html;
}}

function render() {{
  const d = DATA[curMkt];
  const periods = [...new Set(d["rows"].map(r => r["period"]))];
  document.getElementById("period-tabs").innerHTML = periods.map(p =>
    `<button class="tab ${{p === curPeriod ? "active" : ""}}" onclick="selectPeriod('${{p}}')">기간: ${{p}}</button>`
  ).join("");
  const pRows = d["rows"].filter(r => r["period"] === curPeriod);
  const bestSh = pRows.filter(r => !r["model"].includes("벤치마크")).sort((a,b) => b["sharpe"] - a["sharpe"])[0];
  const bestRet = pRows.filter(r => !r["model"].includes("벤치마크")).sort((a,b) => b["cum_ret_pct"] - a["cum_ret_pct"])[0];
  document.getElementById("kpi-grid").innerHTML = `
    <div class="kpi"><div class="lbl">테스트 종목 수</div><div class="val gold">${{d["counts"]["total"].toLocaleString()}}종목 <span style="font-size:12px;color:#94a3b8;">(신규 +${{d["counts"]["신규추가"]}})</span></div></div>
    <div class="kpi"><div class="lbl">현재 장세 (${{d["last_date"]}})</div><div class="val">${{d["regime"]["label"]}}</div></div>
    <div class="kpi"><div class="lbl">최고 샤프 (${{curPeriod}})</div><div class="val">${{bestSh ? fmtPct(bestSh["cum_ret_pct"]) : "—"}} <span style="font-size:12px;color:#94a3b8;">${{bestSh ? bestSh["model"] : ""}} (Sh ${{bestSh ? bestSh["sharpe"] : ""}})</span></div></div>
    <div class="kpi"><div class="lbl">최고 수익 (${{curPeriod}})</div><div class="val">${{bestRet ? fmtPct(bestRet["cum_ret_pct"]) : "—"}} <span style="font-size:12px;color:#94a3b8;">${{bestRet ? bestRet["model"] : ""}} (MDD -${{bestRet ? bestRet["mdd_pct"] : ""}}%)</span></div></div>
  `;
  renderChart(d["curves"]);
  let th = "<thead><tr><th>모델</th><th>대상 종목수</th><th>설명</th><th>누적수익률</th><th>연복리</th><th>샤프</th><th>MDD</th><th>거래수</th><th>승률</th><th>비용1.5x</th><th>상위1제외</th><th>신규종목OOS</th></tr></thead><tbody>";
  pRows.forEach(r => {{
    const isHl = bestSh && r["model"] === bestSh["model"];
    th += `<tr class="${{isHl ? "hl" : ""}}"><td><b>${{r["model"]}}</b></td><td>${{r["universe"]}}</td><td style="color:#94a3b8;">${{r["desc"]}}</td><td>${{fmtPct(r["cum_ret_pct"])}}</td><td>${{fmtPct(r["cagr_pct"])}}</td><td>${{fmtNum(r["sharpe"],2)}}</td><td class="neg">-${{fmtNum(r["mdd_pct"],1,"%")}}</td><td>${{r["n_trades"]}}</td><td>${{fmtNum(r["win_rate_pct"],1,"%")}}</td><td>${{fmtPct(r["cost_1.5x_pct"])}}</td><td>${{fmtPct(r["ex_top_sym_pct"])}}</td><td>${{r["unseen_ret_pct"] !== null ? fmtPct(r["unseen_ret_pct"]) : "—"}}</td></tr>`;
  }});
  th += "</tbody>";
  document.getElementById("cmp-table").innerHTML = th;

  const yrs = [...new Set(d["yearly"].map(x => x["year"]))];
  const mods = [...new Set(d["yearly"].map(x => x["model"]))];
  let yh = "<thead><tr><th>모델</th>" + yrs.map(y => `<th>${{y}}</th>`).join("") + "</tr></thead><tbody>";
  mods.forEach(m => {{
    yh += `<tr><td><b>${{m}}</b></td>`;
    yrs.forEach(y => {{
      const rec = d["yearly"].find(x => x["model"] === m && x["year"] === y);
      yh += `<td>${{rec ? fmtPct(rec["cum_ret_pct"]) : "—"}}</td>`;
    }});
    yh += "</tr>";
  }});
  yh += "</tbody>";
  document.getElementById("yr-table").innerHTML = yh;
  renderCands();
}}
selectMarket("KR");
</script>
</body>
</html>
"""
    (OUT_REPORT_DIR / "index.html").write_text(html, encoding="utf-8")


def main() -> None:
    kr = run_kr_wide_study()
    us = run_us_wide_study()
    payload = {"KR": kr, "US": us}
    write_outputs(payload)

    for mkt, periods in (("KR", ("full_4.5y", "recent_3y", "recent_1y")), ("US", ("pit_3.5y", "recent_3y", "recent_1y"))):
        print(f"\n================ {mkt} WIDE UNIVERSE ({payload[mkt]['counts']}) ================")
        print("Coverage:", payload[mkt]["coverage"])
        for p in periods:
            print(f"\n--- {mkt} {p} ---")
            for r in [x for x in payload[mkt]["rows"] if x["period"] == p]:
                u_s = f"{r['unseen_ret_pct']:+6.1f}%" if r["unseen_ret_pct"] is not None else "    —  "
                print(
                    f"{r['model']:30s} | {r['universe']:12s} | ret={r['cum_ret_pct']:+7.2f}% | "
                    f"sh={r['sharpe']:+5.2f} | mdd=-{r['mdd_pct']:4.1f}% | tr={r['n_trades']:3d} | "
                    f"win={r['win_rate_pct']:4.1f}% | c1.5={r['cost_1.5x_pct']:+7.2f}% | ex1={r['ex_top_sym_pct']:+7.2f}% | unseen={u_s}"
                )
        print(f"\n--- {mkt} TODAY ({payload[mkt]['last_date']}) TOP CANDIDATES ---")
        for k, arr in payload[mkt]["today_candidates"].items():
            print(f"  [{k}] ({len(arr)} shown):")
            for c in arr[:5]:
                print(
                    f"    {c['symbol']:6s} {c['name'][:14]:14s} | PBR={str(c['pbr']):>5s} | PER={str(c['per']):>5s} | "
                    f"ROE={str(c['roe_pct']):>5s}% | Debt={str(c['debt_pct']):>4s}% | OpYoY={str(c['op_yoy_pct']):>6s}% | {c['verdict']}"
                )


if __name__ == "__main__":
    main()
