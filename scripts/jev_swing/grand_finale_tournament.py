"""Grand Finale Model Selection Tournament (KR & US, 4.5y Zero Look-Ahead, PAPER ONLY).

Tests whether combining our newly validated Industry-Outlook + Earnings-Improving 4-Engine
Mega-Surge sleeves (`G5_X2` for KR, `US_S1` & `US_G2_X4` for US) with the existing tournament
leaders (`M1_CLOSEBET_FUND`, `M4_DUAL_TREND_CHANNEL`, `M6_CORE_BENCH50_M1_50`) produces a
strictly superior champion under the EXACT same brutal `Adverse 1.5x` stress test & pass gate:

  Pre-Declared Pass Gate (ZERO post-hoc tuning):
    1) Adverse 1.5x MDD >= -20.0%
    2) Adverse 1.5x 4.5y Return > Benchmark (KR +123.4%, US +90.8%)
    3) Adverse 1.5x 4.5y Return > B0_BASE_OPEN
  Composite Score (strictly on Adverse 1.5x + yearly defense):
    35% Normalized Sharpe + 30% Normalized Calmar + 20% Normalized 4.5y Return + 15% Worst-Year Defense.
  Plus 2-Half OOS Split Audit (`2022H2~2024` vs `2025~2026`) and full 5-year breakdown!

Safety Boundaries (AGENTS.md):
  - Offline research / PAPER ONLY. Zero edits to `champion-paper/`, `app/`, `data/`, `.env`.
"""
from __future__ import annotations

import csv
import json
import sys
import warnings
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
LGB_LIB = ROOT_DIR / ".tools" / "jev-integration-libs"
if LGB_LIB.exists() and str(LGB_LIB) not in sys.path:
    sys.path.insert(0, str(LGB_LIB))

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
    run_close_bet_backtest,
)
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from earnings_surge_top_study import (  # noqa: E402
    build_causal_earnings_improvement_panel,
    compute_causal_top_exhaustion_score,
    run_earnings_and_exit_backtest,
)
from engine import benchmark_buy_and_hold, run_backtest  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _rolling_mean, build_features  # noqa: E402
from final_model_tournament import _blend_equities, _equity_metrics  # noqa: E402
from regime import classify_four_state_regime  # noqa: E402
from regime_switch_study import classify_stable_regime_v2  # noqa: E402
from sector_surge_study import (  # noqa: E402
    build_four_surge_engines,
    build_sector_map,
    compute_causal_sector_outlook,
)
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261222-grand-finale-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-22-jev-grand-finale"


def _run_surge_daily_equity(
    panel: MarketPanel,
    smap: Dict[str, str],
    sctx: dict,
    eng: dict,
    earn_panel: Dict[str, np.ndarray],
    top_ctx: Dict[str, np.ndarray],
    sd: str,
    ed: str,
    earn_filter: str,
    exit_mode: str,
    min_sector_outlook: float,
    use_regime_sizing: bool,
    trade_mask: np.ndarray,
    cost_mult: float = 1.0,
) -> np.ndarray:
    """Return exact full-resolution daily equity array [len(dates_in_window)] for a Surge sleeve."""
    # Re-run with full daily capture (helper mirrors run_earnings_and_exit_backtest cleanly)
    cfg = MARKET_CONFIG[panel.market]
    init_cash = float(cfg["initial_cash"])
    buy_cost = (cfg["buy_fee"] + cfg["slippage"]) * cost_mult
    sell_cost = (cfg["sell_fee"] + cfg["sell_tax"] + cfg["slippage"]) * cost_mult

    T, N = panel.close.shape
    O, L, C, V = panel.open, panel.low, panel.close, panel.volume
    ma20, ma60 = eng["ma20"], eng["ma60"]
    m0_low = eng["m0_low"]
    sec_score = sctx["sym_sector_score"]
    top_score = top_ctx["top_score"]

    if use_regime_sizing:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            br20 = np.nanmean(np.where(np.isfinite(ma20) & (ma20 > 0), (C > ma20).astype(float), np.nan), axis=1)
            br60 = np.nanmean(np.where(np.isfinite(ma60) & (ma60 > 0), (C > ma60).astype(float), np.nan), axis=1)
        _, size_mult, _ = classify_four_state_regime(panel, {"breadth_ma20": br20, "breadth_ma60": br60})
    else:
        size_mult = np.ones(T, dtype=float)

    any_sig = (eng["E1"] | eng["E2"] | eng["E3"] | eng["E4"]) & trade_mask[None, :]
    if min_sector_outlook > 0.0:
        any_sig = any_sig & (sec_score >= min_sector_outlook)
    if earn_filter == "profitable":
        any_sig = any_sig & (earn_panel["has_data"] > 0.5) & (earn_panel["strict_profitable"] > 0.5)
    elif earn_filter == "improving":
        any_sig = any_sig & (earn_panel["has_data"] > 0.5) & (earn_panel["improving"] > 0.5)

    start_i = next((i for i, d in enumerate(panel.dates) if d >= sd), 0)
    end_i = next((i for i in range(T - 1, -1, -1) if panel.dates[i] <= ed), T - 1)

    import math
    from earnings_surge_top_study import Pos

    cash = init_cash
    positions: List[Pos] = []
    pending_buys: List[Tuple[int, str, float, float]] = []
    pending_exits: Dict[int, str] = {}
    pending_partials: Dict[int, str] = {}
    eq_list: List[float] = []

    for t in range(start_i, end_i + 1):
        if pending_exits:
            rem: List[Pos] = []
            for pos in positions:
                if pos.sym_idx in pending_exits:
                    op, vv = float(O[t, pos.sym_idx]), float(V[t, pos.sym_idx])
                    if not (np.isfinite(op) and op > 0 and np.isfinite(vv) and vv > 0):
                        rem.append(pos)
                        continue
                    cash += pos.shares * op * (1.0 - sell_cost)
                else:
                    rem.append(pos)
            positions = rem
            pending_exits = {}

        if pending_partials:
            for pos in positions:
                if pos.sym_idx in pending_partials and not pos.partial_taken:
                    op, vv = float(O[t, pos.sym_idx]), float(V[t, pos.sym_idx])
                    if not (np.isfinite(op) and op > 0 and np.isfinite(vv) and vv > 0):
                        continue
                    sell_sh = math.floor(pos.shares * 0.5) if panel.market == "KR" else (pos.shares * 0.5)
                    if sell_sh > 0 and sell_sh < pos.shares:
                        cash += sell_sh * op * (1.0 - sell_cost)
                        pos.shares -= sell_sh
                        pos.partial_taken = True
            pending_partials = {}

        if pending_buys:
            cur_eq = cash + sum(
                p.shares * (float(O[t, p.sym_idx]) if np.isfinite(O[t, p.sym_idx]) else p.entry_price)
                for p in positions
            )
            held = {p.sym_idx for p in positions}
            for s_idx, ek, ref_low, sm in pending_buys:
                if len(positions) >= 4 or s_idx in held or sm <= 0.0:
                    continue
                sec = smap[panel.symbols[s_idx]]
                if sum(1 for p in positions if p.sector == sec) >= 2:
                    continue
                op, vv = float(O[t, s_idx]), float(V[t, s_idx])
                if not (np.isfinite(op) and op > 0 and np.isfinite(vv) and vv > 0):
                    continue
                prev_c = float(C[t - 1, s_idx]) if t > 0 and np.isfinite(C[t - 1, s_idx]) else op
                if prev_c > 0 and (op / prev_c - 1.0) > 0.08:
                    continue
                budget = min(cash, (cur_eq / 4.0) * sm)
                if budget < cur_eq * 0.05:
                    continue
                unit = op * (1.0 + buy_cost)
                sh = math.floor(budget / unit) if panel.market == "KR" else (budget / unit)
                if sh <= 0:
                    continue
                cash -= sh * unit
                sl_p = op * 0.88
                if np.isfinite(ref_low) and ref_low > 0:
                    sl_p = max(op * 0.85, min(op * 0.93, ref_low * 0.97))
                positions.append(Pos(s_idx, panel.symbols[s_idx], sec, ek, t, panel.dates[t], op, float(sh), float(sh), sl_p, op))
                held.add(s_idx)
            pending_buys = []

        still: List[Pos] = []
        for pos in positions:
            op, lo, cl, vv = float(O[t, pos.sym_idx]), float(L[t, pos.sym_idx]), float(C[t, pos.sym_idx]), float(V[t, pos.sym_idx])
            if not (np.isfinite(cl) and cl > 0):
                still.append(pos)
                continue
            if t > pos.entry_idx and np.isfinite(vv) and vv > 0 and np.isfinite(lo) and lo <= pos.stop_price:
                exit_p = min(op, pos.stop_price) if (np.isfinite(op) and op > 0) else pos.stop_price
                cash += pos.shares * exit_p * (1.0 - sell_cost)
                continue

            pos.peak_close = max(pos.peak_close, cl)
            peak_gain = pos.peak_close / pos.entry_price - 1.0
            cur_gain = cl / pos.entry_price - 1.0
            hold = t - pos.entry_idx
            ts = float(top_score[t, pos.sym_idx])
            m60 = float(ma60[t, pos.sym_idx]) if np.isfinite(ma60[t, pos.sym_idx]) else 0.0
            m20 = float(ma20[t, pos.sym_idx]) if np.isfinite(ma20[t, pos.sym_idx]) else 0.0

            if exit_mode == "ma60_hybrid":
                # KR Winner: Half-TP on climax overstretch (+50% & Top>=45), let remaining half ride MA60!
                if peak_gain >= 0.25:
                    pos.stop_price = max(pos.stop_price, pos.entry_price * 1.01)
                if (not pos.partial_taken) and cur_gain >= 0.50 and ts >= 45.0:
                    pending_partials[pos.sym_idx] = "CLIMAX_HALF"
                if hold >= 20 and m60 > 0 and cl < m60:
                    pending_exits[pos.sym_idx] = "MA60_BREAK"
                elif hold >= 250:
                    pending_exits[pos.sym_idx] = "MAX_1Y"
            elif exit_mode == "top_score_tight":
                # US Winner: Top-score staged + hyper-rally (+80%) tightening (-14% / MA20)!
                if peak_gain >= 0.80:
                    pos.stop_price = max(pos.stop_price, pos.peak_close * 0.86)
                elif peak_gain >= 0.35:
                    pos.stop_price = max(pos.stop_price, pos.peak_close * 0.82)
                elif peak_gain >= 0.20:
                    pos.stop_price = max(pos.stop_price, pos.entry_price * 1.02)
                if (not pos.partial_taken) and cur_gain >= 0.35 and ts >= 45.0:
                    pending_partials[pos.sym_idx] = "TOP_45_HALF"
                if hold >= 15 and cur_gain >= 0.15 and ts >= 62.0:
                    pending_exits[pos.sym_idx] = "TOP_62_EXIT"
                elif peak_gain >= 0.80 and m20 > 0 and cl < m20 and ts >= 40.0:
                    pending_exits[pos.sym_idx] = "HYPER_MA20"
                elif hold >= 45 and m60 > 0 and cl < m60 and cur_gain < 0.20:
                    pending_exits[pos.sym_idx] = "MA60_STAG"
                elif hold >= 250:
                    pending_exits[pos.sym_idx] = "MAX_1Y"
            else:  # trail_18
                if peak_gain >= 0.35:
                    pos.stop_price = max(pos.stop_price, pos.peak_close * 0.82)
                elif peak_gain >= 0.20:
                    pos.stop_price = max(pos.stop_price, pos.entry_price * 1.02)
                if hold >= 45 and m60 > 0 and cl < m60 and cur_gain < 0.20:
                    pending_exits[pos.sym_idx] = "MA60_STAG"
                elif hold >= 250:
                    pending_exits[pos.sym_idx] = "MAX_1Y"
            still.append(pos)
        positions = still

        eod_eq = cash + sum(
            p.shares * (float(C[t, p.sym_idx]) if np.isfinite(C[t, p.sym_idx]) else p.entry_price)
            for p in positions
        )
        eq_list.append(eod_eq)

        slots_left = 4 - len(positions)
        if slots_left > 0 and t < end_i and size_mult[t] > 0.0:
            held = {p.sym_idx for p in positions}
            cands = np.where(any_sig[t])[0]
            scored: List[Tuple[float, int, str]] = []
            for s_idx in cands:
                if int(s_idx) in held:
                    continue
                ek = next(k for k in ("E1", "E2", "E3", "E4") if eng[k][t, s_idx])
                py = float(earn_panel["profit_yoy"][t, s_idx])
                eb = 0.15 * min(max(py, 0.0), 1.5) / 1.5 if np.isfinite(py) else 0.0
                sc = float(eng["base_rank"][t, s_idx]) + eb
                if np.isfinite(sc):
                    scored.append((sc, int(s_idx), ek))
            scored.sort(key=lambda x: x[0], reverse=True)
            for sc, s_idx, ek in scored[: slots_left * 3]:
                pending_buys.append((s_idx, ek, float(m0_low[t, s_idx]), float(size_mult[t])))

    return np.array(eq_list, dtype=np.float64)


def _window_return_pct(eq: np.ndarray, dates: List[str], sd: str, ed: str) -> float:
    i0 = next((i for i, d in enumerate(dates) if d >= sd), None)
    i1 = next((i for i in range(len(dates) - 1, -1, -1) if dates[i] <= ed), None)
    if i0 is None or i1 is None or i1 <= i0 or eq[i0] <= 0:
        return 0.0
    return round((float(eq[i1]) / float(eq[i0]) - 1.0) * 100.0, 1)


def run_market_finale(market: str, macro_raw: Dict[str, Dict[str, float]]) -> dict:
    panel, sym_meta = load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()
    features, aux = build_features(panel)
    target_mode = "excess" if market == "KR" else "raw"
    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, features, mode=target_mode)
    _, base_size_v1, _ = classify_four_state_regime(panel, aux)
    reg_v2, base_size_v2, _ = classify_stable_regime_v2(panel, aux)

    macro_score = compute_macro_risk_index(panel, macro_raw)["macro_risk_score"]
    oh_score = compute_stock_overheat_score(panel, aux)["overheat_score"]

    raw_f = load_fundamentals(market)
    fp = build_causal_fundamental_panel(panel, raw_f)
    earn_p = build_causal_earnings_improvement_panel(panel, raw_f)
    smap = build_sector_map(market, panel.symbols, sym_meta)
    sctx = compute_causal_sector_outlook(panel, smap, fp)
    eng = build_four_surge_engines(panel, sctx, fp)
    top_ctx = compute_causal_top_exhaustion_score(panel, earn_p, fp)

    has_f = fp["has_fund"] > 0.5
    prof_mask = (~has_f) | (fp["op_profitable"] >= 0.5)
    prof_ch_mask = (~has_f) | (fp["op_profitable"] >= 0.5) | (fp["turnaround"] >= 0.5)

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
        name=f"{market}_CH3", max_slots=4, entry_z=-1.00, exit_z=1.20,
        use_regime_pause=True, shock_liquidate=True, trend_break_stop_pct=-0.18,
    )

    if market == "KR":
        v2_rule, _ = build_bot5_v2_scores(panel, features, aux, ens_pred)
        sc_trend_raw = np.where(np.isfinite(v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * v2_rule, np.nan)
        allow_mask = np.array([sym_meta.get(s, {}).get("tier") == "대형우량주" for s in panel.symbols], dtype=bool)
        surge_mask = np.array([sym_meta.get(s, {}).get("tier") in ("대형우량주", "중형주") for s in panel.symbols], dtype=bool)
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
        surge_mask = allow_mask
    sc_trend_fund = np.where(prof_mask, sc_trend_raw, np.nan)

    sz_bal75 = macro_risk_to_size_mult(macro_score, base_size_v2, block_threshold=75.0, caution_threshold=45.0)
    base_v1_shift = np.concatenate([[base_size_v1[0]], base_size_v1[:-1]])

    _, sd45, ed45 = PERIODS[0]
    s_i = next(i for i, d in enumerate(panel.dates) if d >= sd45)
    e_i = next(i for i in range(len(panel.dates) - 1, -1, -1) if panel.dates[i] <= ed45)
    w_dates = panel.dates[s_i : e_i + 1]

    def _run_all(cost_mult: float, adverse_frac: float) -> Dict[str, np.ndarray]:
        bh = benchmark_buy_and_hold(panel, sd45, ed45).equity
        b0 = run_backtest(panel, sc_trend_raw, aux["ma20"], POL_CONC_3, sd45, ed45, "B0", cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=base_v1_shift).equity
        m1 = run_close_bet_backtest(
            panel, sc_trend_fund, aux["ma20"], POL_CONC_3, sd45, ed45, "M1",
            cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_bal75,
            overheat_score=oh_score, overheat_block_threshold=75.0,
            max_open_gap_pct=0.04, max_close_chase_pct=0.05, adverse_fill_frac=adverse_frac,
        ).equity
        ch = run_channel_rotation_backtest(
            panel, rank_trend, uptrend_pool, ch60, ma200, pol_ch3, sd45, ed45,
            allowed_symbols=allow_mask, regime_states=reg_v2, cost_mult=cost_mult,
        )["equity"]

        if market == "KR":
            # New KR Surge sleeves (strictly next-day OPEN execution!)
            sg_g5_ma60 = _run_surge_daily_equity(
                panel, smap, sctx, eng, earn_p, top_ctx, sd45, ed45,
                earn_filter="improving", exit_mode="ma60_hybrid", min_sector_outlook=0.0,
                use_regime_sizing=False, trade_mask=surge_mask, cost_mult=cost_mult,
            )
            sg_g5_reg = _run_surge_daily_equity(
                panel, smap, sctx, eng, earn_p, top_ctx, sd45, ed45,
                earn_filter="improving", exit_mode="ma60_hybrid", min_sector_outlook=0.0,
                use_regime_sizing=True, trade_mask=surge_mask, cost_mult=cost_mult,
            )
            return {
                "BENCHMARK": bh,
                "B0_BASE_OPEN": b0,
                "M1_CLOSEBET_FUND": m1,
                "M4_M1_50_CH_50": _blend_equities([(0.50, m1), (0.50, ch)], market, cost_mult=cost_mult),
                "F1_M1_75_SURGE_25": _blend_equities([(0.75, m1), (0.25, sg_g5_ma60)], market, cost_mult=cost_mult),
                "F2_M1_60_SURGE_40": _blend_equities([(0.60, m1), (0.40, sg_g5_ma60)], market, cost_mult=cost_mult),
                "F3_M1_50_CH25_SURGE25": _blend_equities([(0.50, m1), (0.25, ch), (0.25, sg_g5_ma60)], market, cost_mult=cost_mult),
                "F4_M1_75_SURGE_REG_25": _blend_equities([(0.75, m1), (0.25, sg_g5_reg)], market, cost_mult=cost_mult),
            }
        else:
            # New US Surge sleeves: S1 (산업전망55+4엔진+X4) & G2_X4 (산업전망55+흑자실적개선+X4)
            sg_s1_x4 = _run_surge_daily_equity(
                panel, smap, sctx, eng, earn_p, top_ctx, sd45, ed45,
                earn_filter="none", exit_mode="top_score_tight", min_sector_outlook=55.0,
                use_regime_sizing=False, trade_mask=surge_mask, cost_mult=cost_mult,
            )
            sg_s1_tr18 = _run_surge_daily_equity(
                panel, smap, sctx, eng, earn_p, top_ctx, sd45, ed45,
                earn_filter="none", exit_mode="trail_18", min_sector_outlook=55.0,
                use_regime_sizing=False, trade_mask=surge_mask, cost_mult=cost_mult,
            )
            sg_g2_x4 = _run_surge_daily_equity(
                panel, smap, sctx, eng, earn_p, top_ctx, sd45, ed45,
                earn_filter="improving", exit_mode="top_score_tight", min_sector_outlook=55.0,
                use_regime_sizing=False, trade_mask=surge_mask, cost_mult=cost_mult,
            )
            m6 = _blend_equities([(0.50, bh), (0.50, m1)], market, cost_mult=cost_mult)
            return {
                "BENCHMARK": bh,
                "B0_BASE_OPEN": b0,
                "M1_CLOSEBET_FUND": m1,
                "M6_SPY50_M1_50": m6,
                "F1_SPY35_M1_35_SURGE30": _blend_equities([(0.35, bh), (0.35, m1), (0.30, sg_s1_tr18)], market, cost_mult=cost_mult),
                "F2_M1_60_SURGE_TR18_40": _blend_equities([(0.60, m1), (0.40, sg_s1_tr18)], market, cost_mult=cost_mult),
                "F3_SPY35_M1_35_SURGEX4_30": _blend_equities([(0.35, bh), (0.35, m1), (0.30, sg_s1_x4)], market, cost_mult=cost_mult),
                "F4_SPY35_M1_35_EARNX4_30": _blend_equities([(0.35, bh), (0.35, m1), (0.30, sg_g2_x4)], market, cost_mult=cost_mult),
                "F5_M1_60_EARNX4_40": _blend_equities([(0.60, m1), (0.40, sg_g2_x4)], market, cost_mult=cost_mult),
            }

    eq_base = _run_all(cost_mult=1.0, adverse_frac=0.0)
    eq_c15 = _run_all(cost_mult=1.5, adverse_frac=0.0)
    eq_adv = _run_all(cost_mult=1.5, adverse_frac=0.25)

    bench_adv_ret = _equity_metrics(eq_adv["BENCHMARK"])["cum_ret_pct"]
    b0_adv_ret = _equity_metrics(eq_adv["B0_BASE_OPEN"])["cum_ret_pct"]

    rows: List[dict] = []
    for code in eq_adv:
        mb = _equity_metrics(eq_base[code])
        mc = _equity_metrics(eq_c15[code])
        ma = _equity_metrics(eq_adv[code])
        yr_map = {yr: _window_return_pct(eq_adv[code], w_dates, ysd, yed) for yr, ysd, yed in YEAR_WINDOWS}
        worst_yr = min(yr_map.values()) if yr_map else 0.0
        half1 = _window_return_pct(eq_adv[code], w_dates, "2022-07-01", "2024-12-31")
        half2 = _window_return_pct(eq_adv[code], w_dates, "2025-01-01", "2026-12-18")
        passed = (
            code not in ("BENCHMARK", "B0_BASE_OPEN")
            and ma["mdd_pct"] >= -20.0
            and ma["cum_ret_pct"] > bench_adv_ret
            and ma["cum_ret_pct"] > b0_adv_ret
        )
        rows.append({
            "code": code,
            "base_ret": mb["cum_ret_pct"],
            "c15_ret": mc["cum_ret_pct"],
            "adv_ret": ma["cum_ret_pct"],
            "adv_cagr": ma["cagr_pct"],
            "adv_sharpe": ma["sharpe"],
            "adv_mdd": ma["mdd_pct"],
            "adv_calmar": ma["calmar"],
            "worst_yr": worst_yr,
            "half1_ret": half1,
            "half2_ret": half2,
            "yearly": yr_map,
            "passed_gate": passed,
            "score": 0.0,
            "curve_adv": [(w_dates[i], round(float(eq_adv[code][i]) / float(eq_adv[code][0]) * 100.0, 2)) for i in range(0, len(w_dates), 5)] + [(w_dates[-1], round(float(eq_adv[code][-1]) / float(eq_adv[code][0]) * 100.0, 2))],
        })

    # Pre-declared Composite Score (35% Sharpe + 30% Calmar + 20% Return + 15% Worst-Year)
    contenders = [r for r in rows if r["code"] not in ("BENCHMARK", "B0_BASE_OPEN")]
    def _norm(vals: List[float]) -> List[float]:
        lo, hi = min(vals), max(vals)
        if hi - lo < 1e-9:
            return [50.0] * len(vals)
        return [(v - lo) / (hi - lo) * 100.0 for v in vals]

    n_sh = _norm([r["adv_sharpe"] for r in contenders])
    n_ca = _norm([r["adv_calmar"] for r in contenders])
    n_rt = _norm([r["adv_ret"] for r in contenders])
    n_wy = _norm([r["worst_yr"] for r in contenders])
    for i, r in enumerate(contenders):
        r["score"] = round(0.35 * n_sh[i] + 0.30 * n_ca[i] + 0.20 * n_rt[i] + 0.15 * n_wy[i], 1)

    passed_list = sorted([r for r in contenders if r["passed_gate"]], key=lambda x: x["score"], reverse=True)
    winner = passed_list[0]["code"] if passed_list else max(contenders, key=lambda x: x["score"])["code"]
    return {"market": market, "winner": winner, "passed_count": len(passed_list), "rows": rows}


def run_grand_finale() -> dict:
    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    macro_raw = load_macro_with_oil()

    out = {
        "generated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "markets": {
            "KR": run_market_finale("KR", macro_raw),
            "US": run_market_finale("US", macro_raw),
        },
    }
    (OUT_STUDY_DIR / "grand_finale.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    # Write markdown summary & CSV
    csv_rows = []
    md = [
        "# 한·미 최종 결승전 토너먼트 보고서 (불리체결 + 비용 1.5배 · PAPER ONLY)",
        "",
        f"- 생성일: `{out['generated_at_kst']}`",
        "- 통과 관문 (사전 선언): `Adverse 1.5x` 기준 **MDD ≥ -20.0%** AND **벤치마크 초과** AND **기존 시가 기준선 초과**",
        "",
    ]
    for mkt in ("KR", "US"):
        m = out["markets"][mkt]
        md.append(f"## {mkt} 최종 결승전 (통과 {m['passed_count']}개 · 🏆 1위: `{m['winner']}`)")
        md.append("| 모델 | 기본1.0x | 비용1.5x | **불리1.5x** | CAGR | 샤프 | **MDD** | 칼마 | 전반(22~24) | 후반(25~26) | 최악연도 | 관문 | 종합점수 |")
        md.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|")
        for r in m["rows"]:
            gate = "기준" if r["code"] in ("BENCHMARK", "B0_BASE_OPEN") else ("✅통과" if r["passed_gate"] else "❌탈락")
            md.append(
                f"| `{r['code']}` | {r['base_ret']:+.1f}% | {r['c15_ret']:+.1f}% | **{r['adv_ret']:+.1f}%** | "
                f"{r['adv_cagr']:+.1f}% | {r['adv_sharpe']:.2f} | **{r['adv_mdd']:+.1f}%** | {r['adv_calmar']:.2f} | "
                f"{r['half1_ret']:+.1f}% | {r['half2_ret']:+.1f}% | {r['worst_yr']:+.1f}% | {gate} | **{r['score']:.1f}** |"
            )
            csv_rows.append({"market": mkt, **{k: v for k, v in r.items() if k not in ("yearly", "curve_adv")}})
        md.append("")
        md.append(f"### {mkt} 연도별 수익률 (불리체결 + 비용 1.5배)")
        md.append("| 모델 | 2022H2 | 2023 | 2024 | 2025 | 2026 |")
        md.append("|---|---:|---:|---:|---:|---:|")
        for r in m["rows"]:
            y = r["yearly"]
            md.append(f"| `{r['code']}` | {y.get('2022H2',0):+.1f}% | {y.get('2023',0):+.1f}% | {y.get('2024',0):+.1f}% | {y.get('2025',0):+.1f}% | {y.get('2026',0):+.1f}% |")
        md.append("")

    (OUT_REPORT_DIR / "report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    with (OUT_REPORT_DIR / "summary.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(csv_rows[0].keys()))
        w.writeheader()
        w.writerows(csv_rows)
    return out


if __name__ == "__main__":
    res = run_grand_finale()
    for mkt in ("KR", "US"):
        m = res["markets"][mkt]
        print(f"\n================ {mkt} GRAND FINALE (PASSED={m['passed_count']}, WINNER={m['winner']}) ================")
        for r in m["rows"]:
            g = "BASE" if r["code"] in ("BENCHMARK", "B0_BASE_OPEN") else ("PASS" if r["passed_gate"] else "FAIL")
            y = r["yearly"]
            print(
                f"  {r['code']:<26} | base={r['base_ret']:+6.1f}% c15={r['c15_ret']:+6.1f}% ADV={r['adv_ret']:+6.1f}% "
                f"(CAGR {r['adv_cagr']:+5.1f}% Sh {r['adv_sharpe']:4.2f} MDD {r['adv_mdd']:+6.1f}% Cal {r['adv_calmar']:4.2f}) | "
                f"H1={r['half1_ret']:+6.1f}% H2={r['half2_ret']:+6.1f}% | WY={r['worst_yr']:+5.1f}% | {g:4s} | sc={r['score']:5.1f}"
            )
            print(f"      yearly: 22H2={y.get('2022H2',0):+.1f}% 23={y.get('2023',0):+.1f}% 24={y.get('2024',0):+.1f}% 25={y.get('2025',0):+.1f}% 26={y.get('2026',0):+.1f}%")
