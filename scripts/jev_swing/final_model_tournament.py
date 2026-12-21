"""Final Model Selection Tournament (KR 158 Large-Cap & US 284 Leaders, 4.5y Zero Look-Ahead).

Addresses BOTH previously flagged caveats rigorously:
  1. KR Drawdown Defense Upgrades:
       - Point-in-Time Profitable Fundamental Guard (`op_profitable >= 0.5`) across all sleeves
       - Stricter 4-Tier Caution Sizing (`<40: 100%`, `40~54: 50%`, `55~64: 25%`, `>=65: 0%`)
       - Multi-Engine Portfolios:
           * M3: 50% Profitable Close-Bet + 50% Pre-Surge Bottom Squeeze/TH2 (`S4`)
           * M4: 50% Profitable Close-Bet + 50% Trend Channel Wave Rotation (`CH3`)
           * M5: 40% Profitable Close-Bet + 30% Bottom (`S4`) + 30% Channel Rotation (`CH3`)
           * M6: 50% Index Core (KOSPI/SPY) + 50% Profitable Close-Bet
  2. Daily Close (`close[t]`) Approximation Stress Test (3 Tiers):
       - Base 1.0x   : `close[t]` + normal fees & slippage
       - Stress 1.5x : `close[t]` + 1.5x fees & slippage
       - Adverse 1.5x: `close[t] + 0.25*(high[t]-close[t])` (unfavorable 14:30~15:00 fill) + 1.5x cost!

Pre-Declared Objective Selection Criteria (no post-hoc tuning):
  - Pass Gate: `Adverse 1.5x` MDD >= -20.0% AND beats Benchmark & `B0_BASE_OPEN` on Adverse 1.5x return.
  - Composite Score (computed strictly on `Adverse 1.5x` metrics + yearly defense):
      35% Normalized Sharpe + 30% Normalized Calmar + 20% Normalized 4.5y Return + 15% Worst-Year Defense.

Safety:
  - Offline research / PAPER ONLY. Zero edits to `champion-paper/`, `ai-ops/`, `app/`, `data/`, `.env`.
"""
from __future__ import annotations

import csv
import json
import sys
from math import sqrt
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

from bottom_squeeze_study import POL_BOTTOM_TIGHT, build_bottom_squeeze_pocket_pivot_scores  # noqa: E402
from champion_study import POL_CONC_3, build_multi_horizon_ai_ensemble  # noqa: E402
from channel_rotation_study import (  # noqa: E402
    ChannelPolicy,
    compute_causal_regression_channel,
    run_channel_rotation_backtest,
)
from close_bet_risk_study import (  # noqa: E402
    PERIODS,
    compute_macro_risk_index,
    compute_stock_overheat_score,
    load_macro_with_oil,
    macro_risk_to_size_mult,
    macro_risk_to_tiered_size_mult,
    run_close_bet_backtest,
)
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from engine import benchmark_buy_and_hold, run_backtest  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _rolling_mean, build_features  # noqa: E402
from regime import classify_four_state_regime  # noqa: E402
from regime_switch_study import classify_stable_regime_v2  # noqa: E402
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402
from theme_study import compute_theme_signals, load_themes  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS  # noqa: E402

OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261221-final-tournament-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-21-final-model-selection"


def _blend_equities(
    legs: List[Tuple[float, np.ndarray]],
    market: str,
    rebalance_days: int = 126,
    cost_mult: float = 1.0,
) -> np.ndarray:
    """Combine N daily equity curves with explicit semi-annual rebalancing turnover costs."""
    cfg = MARKET_CONFIG[market]
    rt_cost = (cfg["buy_fee"] + cfg["sell_fee"] + cfg["sell_tax"] + 2.0 * cfg["slippage"]) * cost_mult
    one_way = rt_cost * 0.5
    n = len(legs[0][1])
    weights = np.array([w for w, _ in legs], dtype=np.float64)
    norm_curves = [eq / max(float(eq[0]), 1e-9) for _, eq in legs]
    val = np.array(weights, dtype=np.float64)
    out = np.zeros(n, dtype=np.float64)
    out[0] = float(np.sum(val))
    for i in range(1, n):
        for k in range(len(legs)):
            prev_v = max(float(norm_curves[k][i - 1]), 1e-9)
            val[k] *= float(norm_curves[k][i]) / prev_v
        tot = float(np.sum(val))
        if rebalance_days > 0 and (i % rebalance_days == 0) and tot > 0:
            target = tot * weights
            turnover = 0.5 * float(np.sum(np.abs(target - val)))
            tot_after = max(tot - turnover * one_way * 2.0, 1e-9)
            val = tot_after * weights
            tot = tot_after
        out[i] = tot
    return out


def _equity_metrics(eq: np.ndarray) -> dict:
    n = len(eq)
    if n < 2:
        return {"cum_ret_pct": 0.0, "cagr_pct": 0.0, "sharpe": 0.0, "mdd_pct": 0.0, "calmar": 0.0}
    init = float(eq[0])
    end = float(eq[-1])
    cum = (end / max(init, 1e-9) - 1.0) * 100.0
    years = max((n - 1) / 252.0, 1.0 / 252.0)
    cagr = ((end / max(init, 1e-9)) ** (1.0 / years) - 1.0) * 100.0 if end > 0 else -100.0
    dret = np.diff(eq) / np.maximum(eq[:-1], 1e-9)
    std = float(np.std(dret, ddof=1)) if len(dret) > 1 else 0.0
    sharpe = (float(np.mean(dret)) / std) * sqrt(252.0) if std > 1e-12 else 0.0
    peaks = np.maximum.accumulate(eq)
    mdd = float(np.min((eq / np.maximum(peaks, 1e-9) - 1.0) * 100.0))
    calmar = cagr / max(abs(mdd), 0.1)
    return {
        "cum_ret_pct": round(cum, 2),
        "cagr_pct": round(cagr, 2),
        "sharpe": round(sharpe, 2),
        "mdd_pct": round(mdd, 2),
        "calmar": round(calmar, 2),
    }


def _evaluate_market_tournament(market: str, macro_raw: Dict[str, Dict[str, float]]) -> dict:
    print(f"\n[{market}] Running Final Model Selection Tournament (Base 1.0x / Cost 1.5x / Adverse-Fill 1.5x)...")
    panel, sym_meta = load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()
    features, aux = build_features(panel)
    target_mode = "excess" if market == "KR" else "raw"
    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, features, mode=target_mode)
    reg_v1, base_size_v1, _ = classify_four_state_regime(panel, aux)
    reg_v2, base_size_v2, _ = classify_stable_regime_v2(panel, aux)

    macro_score = compute_macro_risk_index(panel, macro_raw)["macro_risk_score"]
    oh_score = compute_stock_overheat_score(panel, aux)["overheat_score"]

    # Strictly causal Point-in-Time fundamentals
    fp = build_causal_fundamental_panel(panel, load_fundamentals(market))
    has_f = fp["has_fund"] > 0.5
    prof_mask = (~has_f) | (fp["op_profitable"] >= 0.5)
    prof_ch_mask = (~has_f) | (fp["op_profitable"] >= 0.5) | (fp["turnaround"] >= 0.5)

    # Channel rotation inputs (identical to validated CH3)
    ch60 = compute_causal_regression_channel(panel.close, window=60, k_up=1.35, k_dn=1.15)
    ma120 = _rolling_mean(panel.close, 120)
    ma200 = _rolling_mean(panel.close, 200)
    ma240 = _rolling_mean(panel.close, 240)
    ma120_prev20 = np.vstack([np.full((20, panel.n_symbols), np.nan), ma120[:-20]])
    ma120_rising = np.isfinite(ma120) & np.isfinite(ma120_prev20) & (ma120 > ma120_prev20)
    uptrend_pool = (
        prof_ch_mask
        & np.isfinite(ch60["slope"]) & (ch60["slope"] > 0.0005)
        & (ch60["width"] >= 0.10)
        & np.isfinite(ma120) & (panel.close >= ma120 * 0.96)
        & ma120_rising
    )
    if market == "US":
        uptrend_pool = uptrend_pool & ((~np.isfinite(ma240)) | (panel.close >= ma240))
    qv_safe = np.where(np.isfinite(fp["quality_value_score"]), fp["quality_value_score"], 0.5)
    rank_trend = 0.45 * aux["rs_60d_rank"] + 0.35 * np.where(np.isfinite(ens_rank), ens_rank, 0.5) + 0.20 * qv_safe

    pol_ch3 = ChannelPolicy(
        name=f"{market}_CH3",
        max_slots=4,
        entry_z=-1.00,
        exit_z=1.20,
        use_regime_pause=True,
        shock_liquidate=True,
        trend_break_stop_pct=-0.18,
    )

    # Theme & Bottom Squeeze signals
    th_scores, _ = compute_theme_signals(panel, features, aux, ens_pred, load_themes(market))
    th2_mat = th_scores["TH2_주도테마_바닥후발주"]
    sqz = build_bottom_squeeze_pocket_pivot_scores(
        panel, features, aux,
        ens_pred=ens_pred, ens_rank=ens_rank,
        profitable_mask=prof_mask, theme_th2_scores=th2_mat,
    )

    # Trend Close-Bet scores (with Point-in-Time Profitable Guard)
    if market == "KR":
        v2_rule, _ = build_bot5_v2_scores(panel, features, aux, ens_pred)
        sc_trend_raw = np.where(np.isfinite(v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * v2_rule, np.nan)
        allow_mask = np.array([sym_meta.get(s, {}).get("tier") == "대형우량주" for s in panel.symbols], dtype=bool)
    else:
        rs_b = score_rule_momentum(panel, aux, use_regime=False)
        abs_g = build_absolute_momentum_guard(panel, features, aux)
        above_240 = (~np.isfinite(ma240)) | (panel.close >= ma240)
        sc_trend_raw = np.where(
            above_240 & np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70),
            0.55 * ens_rank + 0.45 * aux["rs_60d_rank"],
            np.nan,
        )
        allow_mask = np.ones(panel.n_symbols, dtype=bool)
    sc_trend_fund = np.where(prof_mask, sc_trend_raw, np.nan)

    sz_bal75 = macro_risk_to_size_mult(macro_score, base_size_v2, block_threshold=75.0, caution_threshold=45.0)
    sz_tier65 = macro_risk_to_tiered_size_mult(macro_score, base_size_v2, caution_lo=40.0, caution_hi=55.0, block_threshold=65.0)
    base_v1_shift = np.concatenate([[base_size_v1[0]], base_size_v1[:-1]])

    model_meta = {
        "BENCHMARK": ("벤치마크 단순 보유", "지수(KOSPI/SPY) Buy & Hold"),
        "B0_BASE_OPEN": ("기준선: 기존 챔피언 시가 진입", "전일 신호 → 익일 시가(Open) 진입 · v1 장세"),
        "M1_CLOSEBET_FUND": ("흑자 상승추세 종가배팅 (균형)", "흑자필터 + 종가배팅 + 과열75 + 거시75"),
        "M2_CLOSEBET_STRICT_TIER": ("흑자 종가배팅 + 주의권 강화", "흑자필터 + 종가배팅 + 과열70 + 거시 4단계(40:50%/55:25%/65:0%)"),
        "M3_DUAL_TREND_BOTTOM": ("2엔진: 추세종가 50% + 바닥선취매 50%", "M1(흑자 추세 종가배팅) 50% + S4(바닥스퀴즈·포켓피벗·TH2) 50%"),
        "M4_DUAL_TREND_CHANNEL": ("2엔진: 추세종가 50% + 채널회전 50%", "M1(흑자 추세 종가배팅) 50% + CH3(상승채널 파동회전) 50%"),
        "M5_TRIPLE_40_30_30": ("3엔진: 추세40 + 바닥30 + 채널30", "M1 40% + S4 바닥선취매 30% + CH3 채널파동회전 30%"),
        "M6_CORE_BENCH50_M1_50": ("핵심위성: 지수 50% + 추세종가 50%", "지수 코어 50% + M1(흑자 추세 종가배팅) 50%"),
    }

    def _run_suite(sd: str, ed: str, cost_mult: float = 1.0, adverse_frac: float = 0.0) -> Dict[str, np.ndarray]:
        bh = benchmark_buy_and_hold(panel, sd, ed)
        r_b0 = run_backtest(panel, sc_trend_raw, aux["ma20"], POL_CONC_3, sd, ed, "B0", cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=base_v1_shift)
        r_m1 = run_close_bet_backtest(
            panel, sc_trend_fund, aux["ma20"], POL_CONC_3, sd, ed, "M1",
            cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_bal75,
            overheat_score=oh_score, overheat_block_threshold=75.0,
            max_open_gap_pct=0.04, max_close_chase_pct=0.05, adverse_fill_frac=adverse_frac,
        )
        r_m2 = run_close_bet_backtest(
            panel, sc_trend_fund, aux["ma20"], POL_CONC_3, sd, ed, "M2",
            cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_tier65,
            overheat_score=oh_score, overheat_block_threshold=70.0,
            max_open_gap_pct=0.03, max_close_chase_pct=0.04, adverse_fill_frac=adverse_frac,
        )
        r_s4 = run_close_bet_backtest(
            panel, sqz["S4_TH2_SQZ_COMBO"], aux["ma20"], POL_BOTTOM_TIGHT, sd, ed, "S4",
            cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_bal75,
            overheat_score=oh_score, overheat_block_threshold=70.0,
            max_open_gap_pct=0.04, max_close_chase_pct=0.05, adverse_fill_frac=adverse_frac,
        )
        r_ch = run_channel_rotation_backtest(
            panel, rank_trend, uptrend_pool, ch60, ma200, pol_ch3, sd, ed,
            allowed_symbols=allow_mask, regime_states=reg_v2, cost_mult=cost_mult,
        )
        eq_bh = bh.equity
        eq_m1 = r_m1.equity
        eq_s4 = r_s4.equity
        eq_ch = r_ch["equity"]

        return {
            "BENCHMARK": eq_bh,
            "B0_BASE_OPEN": r_b0.equity,
            "M1_CLOSEBET_FUND": eq_m1,
            "M2_CLOSEBET_STRICT_TIER": r_m2.equity,
            "M3_DUAL_TREND_BOTTOM": _blend_equities([(0.50, eq_m1), (0.50, eq_s4)], market, cost_mult=cost_mult),
            "M4_DUAL_TREND_CHANNEL": _blend_equities([(0.50, eq_m1), (0.50, eq_ch)], market, cost_mult=cost_mult),
            "M5_TRIPLE_40_30_30": _blend_equities([(0.40, eq_m1), (0.30, eq_s4), (0.30, eq_ch)], market, cost_mult=cost_mult),
            "M6_CORE_BENCH50_M1_50": _blend_equities([(0.50, eq_bh), (0.50, eq_m1)], market, cost_mult=cost_mult),
        }

    # 4.5y under 3 stress tiers
    sd45, ed45 = PERIODS[0][1], PERIODS[0][2]
    eq_base = _run_suite(sd45, ed45, cost_mult=1.0, adverse_frac=0.0)
    eq_c15 = _run_suite(sd45, ed45, cost_mult=1.5, adverse_frac=0.0)
    eq_adv = _run_suite(sd45, ed45, cost_mult=1.5, adverse_frac=0.25)

    # Recent 1y (Base 1.0x)
    eq_1y = _run_suite(PERIODS[2][1], PERIODS[2][2], cost_mult=1.0, adverse_frac=0.0)

    # Yearly breakdown under Adverse 1.5x (strictest realism!)
    yearly_adv: Dict[str, Dict[str, float]] = {}
    for yname, ysd, yed in YEAR_WINDOWS:
        ey = _run_suite(ysd, yed, cost_mult=1.5, adverse_frac=0.25)
        yearly_adv[yname] = {k: _equity_metrics(v)["cum_ret_pct"] for k, v in ey.items()}

    # Build summary rows & apply pre-declared objective scoring
    bm_adv_ret = _equity_metrics(eq_adv["BENCHMARK"])["cum_ret_pct"]
    b0_adv_ret = _equity_metrics(eq_adv["B0_BASE_OPEN"])["cum_ret_pct"]

    summary_rows: List[dict] = []
    for code, (title, desc) in model_meta.items():
        m_b = _equity_metrics(eq_base[code])
        m_15 = _equity_metrics(eq_c15[code])
        m_a = _equity_metrics(eq_adv[code])
        m_1y = _equity_metrics(eq_1y[code])
        y_vals = [yearly_adv[y][code] for y in yearly_adv]
        pos_years = sum(1 for v in y_vals if v > 0.0)
        worst_yr = min(y_vals)
        is_candidate = code not in ("BENCHMARK", "B0_BASE_OPEN")
        pass_mdd = m_a["mdd_pct"] >= -20.0
        pass_beats = (m_a["cum_ret_pct"] > bm_adv_ret) and (m_a["cum_ret_pct"] > b0_adv_ret)
        passed_gate = is_candidate and pass_mdd and pass_beats

        summary_rows.append({
            "market": market,
            "code": code,
            "title": title,
            "desc": desc,
            "base_ret_pct": m_b["cum_ret_pct"],
            "base_cagr_pct": m_b["cagr_pct"],
            "base_sharpe": m_b["sharpe"],
            "base_mdd_pct": m_b["mdd_pct"],
            "base_calmar": m_b["calmar"],
            "cost15_ret_pct": m_15["cum_ret_pct"],
            "adv15_ret_pct": m_a["cum_ret_pct"],
            "adv15_cagr_pct": m_a["cagr_pct"],
            "adv15_sharpe": m_a["sharpe"],
            "adv15_mdd_pct": m_a["mdd_pct"],
            "adv15_calmar": m_a["calmar"],
            "recent_1y_pct": m_1y["cum_ret_pct"],
            "pos_years": pos_years,
            "worst_year_pct": round(worst_yr, 2),
            "passed_gate": passed_gate,
            "composite_score": 0.0,
        })

    # Normalize metrics across candidate rows for Composite Score (0~100)
    cands = [r for r in summary_rows if r["code"] not in ("BENCHMARK", "B0_BASE_OPEN")]

    def _norm(vals: List[float], v: float) -> float:
        lo, hi = min(vals), max(vals)
        return 50.0 if hi - lo < 1e-9 else (v - lo) / (hi - lo) * 100.0

    sh_list = [r["adv15_sharpe"] for r in cands]
    ca_list = [r["adv15_calmar"] for r in cands]
    rt_list = [r["adv15_ret_pct"] for r in cands]
    wy_list = [r["worst_year_pct"] for r in cands]

    for r in cands:
        score = (
            0.35 * _norm(sh_list, r["adv15_sharpe"])
            + 0.30 * _norm(ca_list, r["adv15_calmar"])
            + 0.20 * _norm(rt_list, r["adv15_ret_pct"])
            + 0.15 * _norm(wy_list, r["worst_year_pct"])
        )
        r["composite_score"] = round(score, 1)

    eligible = [r for r in cands if r["passed_gate"]]
    ranked = sorted(eligible if eligible else cands, key=lambda x: (-x["composite_score"], -x["adv15_sharpe"]))
    winner_overall = ranked[0]
    winner_aggressive = max(eligible if eligible else cands, key=lambda x: x["adv15_ret_pct"])
    winner_defensive = max(eligible if eligible else cands, key=lambda x: (x["adv15_mdd_pct"], x["adv15_calmar"]))

    return {
        "market": market,
        "rows": summary_rows,
        "yearly_adv": yearly_adv,
        "winner_overall": winner_overall,
        "winner_aggressive": winner_aggressive,
        "winner_defensive": winner_defensive,
    }


def _render_markdown(results: Dict[str, dict]) -> str:
    lines = [
        "# 최종 통합 모델 선정 토너먼트 보고서 (2026-12-21 · PAPER 전용)",
        "",
        "> **보완 사항 및 검증 원칙:**",
        "> 1. **한국장 낙폭(MDD) 보강:** Point-in-Time 흑자 재무 필터(`op_profitable >= 0.5`), 주의권 4단계 축소(`40~54: 50% / 55~64: 25% / >=65: 0%`), 다중 엔진(채널파동회전 `CH3` · 바닥선취매 `S4` · 3엔진 · 지수코어) 전수 비교.",
        "> 2. **일봉 `close[t]` 근사 한계 보완:** 기본 `1.0x` 외에 **불리 체결 프록시(`close + 0.25*(high-close)`, 장막판 고점 방향 25% 불리 체결) + 비용 `1.5x` 동시 스트레스(`Adverse 1.5x`)**로 전 모델을 검증.",
        "> 3. **사전 선언 선정 기준:** `Adverse 1.5x` 기준 `MDD >= -20%` 및 벤치마크·기존 기준선 초과 통과 모델 중 종합점수(`샤프 35% + 칼마 30% + 4.5년 수익 20% + 최악연도 방어 15%`) 1위 선정.",
        "> ※ 과거 백테스트 결과이며 미래 수익이나 손실 방지를 보장하지 않습니다. 실주문은 잠겨 있습니다.",
        "",
    ]

    for mkt, hdr in (("KR", "🇰🇷 한국장 최종 토너먼트 (대형우량주 158 · 4.5년)"), ("US", "🇺🇸 미국장 최종 토너먼트 (확장 주도주 284 · 4.5년)")):
        r_m = results[mkt]
        wo = r_m["winner_overall"]
        wa = r_m["winner_aggressive"]
        wd = r_m["winner_defensive"]
        lines.extend([
            f"## {hdr}",
            f"- 🏆 **종합 최우수 1위:** **`{wo['code']}` ({wo['title']})** — 종합 `{wo['composite_score']}점` · 기본 `{wo['base_ret_pct']:+.1f}%` · **불리체결 1.5x `{wo['adv15_ret_pct']:+.1f}%` (샤프 `{wo['adv15_sharpe']:.2f}`, MDD `{wo['adv15_mdd_pct']:.1f}%`, 칼마 `{wo['adv15_calmar']:.2f}`)**",
            f"- ⚡ **공격형(최고수익) 1위:** `{wa['code']}` — 불리체결 1.5x `{wa['adv15_ret_pct']:+.1f}%` (MDD `{wa['adv15_mdd_pct']:.1f}%`)",
            f"- 🛡️ **초저낙폭(안정형) 1위:** `{wd['code']}` — 불리체결 1.5x MDD **`{wd['adv15_mdd_pct']:.1f}%`** (수익 `{wd['adv15_ret_pct']:+.1f}%`, 샤프 `{wd['adv15_sharpe']:.2f}`)",
            "",
            "| 모델 코드 | 구성 | 기본 1.0x | 비용 1.5x | **불리체결 1.5x** | 불리 샤프 | **불리 MDD** | 불리 칼마 | 최악연도 | 관문 | 종합점수 |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|",
        ])
        for row in r_m["rows"]:
            g_str = "기준" if row["code"] in ("BENCHMARK", "B0_BASE_OPEN") else ("✅통과" if row["passed_gate"] else "❌탈락")
            sc_str = "—" if row["code"] in ("BENCHMARK", "B0_BASE_OPEN") else f"**{row['composite_score']:.1f}**"
            lines.append(
                f"| `{row['code']}` | {row['title']} | {row['base_ret_pct']:+.1f}% | {row['cost15_ret_pct']:+.1f}% | "
                f"**{row['adv15_ret_pct']:+.1f}%** | {row['adv15_sharpe']:.2f} | `{row['adv15_mdd_pct']:.1f}%` | "
                f"{row['adv15_calmar']:.2f} | {row['worst_year_pct']:+.1f}% | {g_str} | {sc_str} |"
            )
        lines.append("")
        lines.append(f"### {mkt} 연도별 수익률 — 불리체결 + 비용 1.5x 기준 (%)")
        codes = [r["code"] for r in r_m["rows"]]
        lines.append("| 연도 | " + " | ".join(f"`{c}`" for c in codes) + " |")
        lines.append("|---|" + "|".join("---:" for _ in codes) + "|")
        for yn, ym in r_m["yearly_adv"].items():
            lines.append("| " + yn + " | " + " | ".join(f"{ym[c]:+.1f}%" for c in codes) + " |")
        lines.append("")

    return "\n".join(lines) + "\n"


def run_tournament(save: bool = True) -> dict:
    macro_raw = load_macro_with_oil()
    results = {
        "KR": _evaluate_market_tournament("KR", macro_raw),
        "US": _evaluate_market_tournament("US", macro_raw),
    }
    if save:
        OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
        OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_STUDY_DIR / "tournament_results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        (OUT_REPORT_DIR / "report.md").write_text(_render_markdown(results), encoding="utf-8")
        all_rows = results["KR"]["rows"] + results["US"]["rows"]
        with (OUT_REPORT_DIR / "tournament_summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
            w.writeheader()
            w.writerows(all_rows)
    return results


def main() -> None:
    res = run_tournament(save=True)
    for mkt in ("KR", "US"):
        print(f"\n=== {mkt} FINAL TOURNAMENT (Base 1.0x | Cost 1.5x | Adverse-Fill 1.5x) ===")
        for r in res[mkt]["rows"]:
            print(
                f"  {r['code']:24s} | base={r['base_ret_pct']:+6.1f}% | c15={r['cost15_ret_pct']:+6.1f}% | "
                f"adv15={r['adv15_ret_pct']:+6.1f}% | sh={r['adv15_sharpe']:4.2f} | mdd={r['adv15_mdd_pct']:6.1f}% | "
                f"cal={r['adv15_calmar']:4.2f} | worstY={r['worst_year_pct']:+5.1f}% | gate={r['passed_gate']} | sc={r['composite_score']:5.1f}"
            )
        w = res[mkt]["winner_overall"]
        print(f"  >>> #1 OVERALL WINNER [{mkt}]: {w['code']} ({w['title']}) score={w['composite_score']}")


if __name__ == "__main__":
    main()
