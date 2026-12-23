"""5-State Reversal-Aware 4-Index Channel Test (Up-Reversal Breakout & Down-Reversal Breakdown vs True Support/Resistance).

Tests the user's exact geometric hypothesis:
  - Piercing ABOVE the upper channel (`pos60 > 98%` or `close > upper_60`) is NOT "blocked by resistance" —
    it is an **UPWARD TREND REVERSAL (`UP_REVERSAL`: 상승반전 돌파 -> BUY/TREND-FOLLOW!)**
  - Piercing BELOW the lower channel (`pos60 < 0%` or `close < lower_60`) is NOT "support" —
    it is a **DOWNWARD TREND REVERSAL (`DOWN_REVERSAL`: 하락반전 이탈 -> 0% CASH!)**
  - True Resistance (`TRAPPED_RESISTANCE`) = strictly BELOW the ceiling (`78% <= pos60 <= 98%` AND stalling/red bar)
  - True Support (`HELD_SUPPORT`) = strictly ABOVE the floor (`0% <= pos60 <= 25%` AND holding/rebounding)

Compares head-to-head against `G0_기존_M1` (+272.9% KR / +75.1% US, Adverse 1.5x) on 4.5y zero-look-ahead data!
PAPER ONLY. Zero edits to app/, data/, .env, or live order locks.
"""
from __future__ import annotations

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

from champion_study import POL_CONC_3, build_multi_horizon_ai_ensemble  # noqa: E402
from channel_rotation_study import compute_causal_regression_channel  # noqa: E402
from close_bet_risk_study import (  # noqa: E402
    PERIODS,
    compute_macro_risk_index,
    compute_stock_overheat_score,
    load_macro_with_oil,
    macro_risk_to_size_mult,
    run_close_bet_backtest,
)
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from engine import benchmark_buy_and_hold  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _rolling_max, _rolling_mean, build_features  # noqa: E402
from final_model_tournament import _blend_equities, _equity_metrics  # noqa: E402
from index_channel_gate import align_index_to_dates, load_indices_daily  # noqa: E402
from regime_switch_study import classify_stable_regime_v2  # noqa: E402
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402


def compute_reversal_channel_state(
    dates: List[str],
    close: np.ndarray,
    high: Optional[np.ndarray] = None,
    low: Optional[np.ndarray] = None,
) -> dict:
    """Strictly causal 5-state trend-channel classifier distinguishing Reversals from Held Support/Resistance."""
    c = np.asarray(close, dtype=np.float64)
    h = np.asarray(high, dtype=np.float64) if high is not None else c.copy()
    l = np.asarray(low, dtype=np.float64) if low is not None else c.copy()
    T = len(c)

    ch60 = compute_causal_regression_channel(c[:, None], window=60, k_up=1.5, k_dn=1.5)
    lo60, hi60, sl60 = ch60["lower"][:, 0], ch60["upper"][:, 0], ch60["slope"][:, 0]
    ma20 = _rolling_mean(c[:, None], 20)[:, 0]
    ma60 = _rolling_mean(c[:, None], 60)[:, 0]
    ma120 = _rolling_mean(c[:, None], 120)[:, 0]
    prev_c = np.concatenate([[np.nan], c[:-1]])
    ret_1d = c / np.where(prev_c > 0, prev_c, np.nan) - 1.0
    prev_c5 = np.concatenate([np.full(5, np.nan), c[:-5]])
    ret_5d = c / np.where(prev_c5 > 0, prev_c5, np.nan) - 1.0

    pos60 = np.where(
        np.isfinite(lo60) & np.isfinite(hi60) & ((hi60 - lo60) > 1e-9),
        (c - lo60) / np.maximum(hi60 - lo60, 1e-9) * 100.0,
        50.0,
    )

    states: List[str] = []
    regimes: List[str] = []
    mults_strict = np.zeros(T, dtype=np.float64)
    mults_overlay = np.ones(T, dtype=np.float64)  # multiplier applied ON TOP of base v2 regime sizing
    last_up_rev_t = -999

    for t in range(T):
        ct, m20, m60, m120, s60, p60 = c[t], ma20[t], ma60[t], ma120[t], sl60[t], pos60[t]
        r1 = ret_1d[t] if np.isfinite(ret_1d[t]) else 0.0
        r5 = ret_5d[t] if np.isfinite(ret_5d[t]) else 0.0
        if not (np.isfinite(ct) and np.isfinite(m60) and np.isfinite(s60)):
            regimes.append("SIDEWAYS")
            states.append("MID")
            mults_strict[t] = 0.5
            mults_overlay[t] = 1.0
            continue

        ma20_rising = bool(t >= 3 and np.isfinite(m20) and np.isfinite(ma20[t - 3]) and m20 > ma20[t - 3])
        above_ma20 = bool(np.isfinite(m20) and ct >= m20 * 0.995)
        recent_breakout = (t - last_up_rev_t) <= 5

        # Base trend regime BEFORE reversal override
        is_bull = (ct > m60 and np.isfinite(m20) and m20 > m60 and s60 > 0.0003) or (
            np.isfinite(m120) and ct > m120 and ct > m20 and s60 > -0.0004
        )
        is_bear = (ct < m60 and s60 < -0.0008) or (np.isfinite(m120) and ct < m120 and np.isfinite(m20) and m20 < m60 and s60 < 0.0)
        reg = "BULL" if is_bull else ("BEAR" if is_bear else "SIDEWAYS")

        # 6-State Geometric Classification (with 5-day hysteresis separating Recovery Pullback from true Bear Resistance!)
        if p60 >= 98.0 and (r5 > 0.0 or above_ma20):
            # Pierced ABOVE channel ceiling -> UPWARD TREND REVERSAL / BREAKOUT!
            st = "UP_REVERSAL"
            eff_reg = "BULL"  # Reversed to uptrend!
            last_up_rev_t = t
            m_str = 1.00
            m_ov = 1.10  # Boost! Trend reversed upward!
        elif p60 <= 0.0:
            # Pierced BELOW channel floor -> DOWNWARD TREND REVERSAL / BREAKDOWN!
            st = "DOWN_REVERSAL"
            eff_reg = "BEAR"  # Reversed to downtrend!
            m_str = 0.00
            m_ov = 0.00  # Strictly block falling-knife breakdown!
        elif 78.0 <= p60 < 98.0 and (r1 <= 0.002 or (reg == "BEAR" and ct < m60)):
            # Holding above rising MA20 / right after breakout -> RECOVERY_PULLBACK (종목장세), NOT Bear Ban!
            if reg == "BEAR" and above_ma20 and (recent_breakout or ma20_rising):
                st = "RECOVERY_PULLBACK"
                eff_reg = "SIDEWAYS"
                m_str, m_ov = 0.50, 0.85
            elif reg == "BULL" and above_ma20 and recent_breakout:
                st = "RECOVERY_PULLBACK"
                eff_reg = "BULL"
                m_str, m_ov = 0.80, 0.95
            else:
                st = "TRAPPED_RESISTANCE"
                eff_reg = reg
                if reg == "BULL":
                    m_str, m_ov = 0.70, 0.85
                elif reg == "SIDEWAYS":
                    m_str, m_ov = 0.40, 0.65
                else:  # Genuine BEAR trapped resistance (below MA20 / falling MA20)
                    m_str, m_ov = 0.00, 0.00
        elif 0.0 < p60 <= 25.0 and r1 >= -0.005:
            # Holding strictly ABOVE floor -> TRUE HELD SUPPORT!
            st = "HELD_SUPPORT"
            eff_reg = reg
            if reg in ("BULL", "SIDEWAYS"):
                m_str, m_ov = 1.15, 1.15
            else:
                m_str, m_ov = 0.30, 0.50
        else:
            if reg == "BEAR" and above_ma20 and (recent_breakout or ma20_rising):
                st = "RECOVERY_PULLBACK"
                eff_reg = "SIDEWAYS"
                m_str, m_ov = 0.50, 0.85
            else:
                st = "MID"
                eff_reg = reg
                if reg == "BULL":
                    m_str, m_ov = 1.00, 1.00
                elif reg == "SIDEWAYS":
                    m_str, m_ov = 0.60, 1.00
                else:
                    m_str, m_ov = 0.00, 0.50

        regimes.append(eff_reg)
        states.append(st)
        mults_strict[t] = m_str
        mults_overlay[t] = m_ov

    return {
        "pos60": pos60,
        "regimes": regimes,
        "states": states,
        "mults_strict": mults_strict,
        "mults_overlay": mults_overlay,
        "lo60": lo60,
        "hi60": hi60,
        "sl60": sl60,
    }


def run_reversal_test() -> None:
    raw_idx = load_indices_daily()
    macro_raw = load_macro_with_oil()
    _, sd45, ed45 = PERIODS[0]

    print("================ 1. LIVE 2026-12-22 5-STATE REVERSAL STATUS ================")
    for name in ("KOSPI", "KOSDAQ", "SP500", "NASDAQ"):
        bars = raw_idx[name]["bars"]
        ds = sorted(bars.keys())
        cl = np.array([bars[d]["c"] for d in ds], dtype=float)
        hi = np.array([bars[d]["h"] for d in ds], dtype=float)
        lo = np.array([bars[d]["l"] for d in ds], dtype=float)
        st = compute_reversal_channel_state(ds, cl, hi, lo)
        t = len(ds) - 1
        print(f"  {name:6s} ({ds[t]}): {cl[t]:9,.2f} | pos={st['pos60'][t]:5.1f}% | eff_reg={st['regimes'][t]:8s} | state={st['states'][t]:18s} | strict={st['mults_strict'][t]:.2f} ov={st['mults_overlay'][t]:.2f}")

    print("\n================ 2. 6-YEAR EMPIRICAL 5-STATE 10D FORWARD RETURN ================")
    for name in ("KOSPI", "KOSDAQ", "SP500", "NASDAQ"):
        bars = raw_idx[name]["bars"]
        ds = sorted(bars.keys())
        cl = np.array([bars[d]["c"] for d in ds], dtype=float)
        hi = np.array([bars[d]["h"] for d in ds], dtype=float)
        lo = np.array([bars[d]["l"] for d in ds], dtype=float)
        st = compute_reversal_channel_state(ds, cl, hi, lo)
        by_st: Dict[str, List[float]] = {}
        for t in range(120, len(ds) - 10):
            k = f"{st['regimes'][t]}_{st['states'][t]}"
            by_st.setdefault(k, []).append((cl[t + 10] / cl[t] - 1.0) * 100.0)
        print(f"  [{name}]")
        for k, vals in sorted(by_st.items()):
            a = np.array(vals)
            if len(a) >= 15:
                print(f"    {k:<28} (n={len(a):3d}): 10d={np.mean(a):+5.2f}% (Win {np.mean(a>0)*100:4.1f}%)")

    print("\n================ 3. 4.5Y ADVERSE 1.5X PORTFOLIO BACKTEST (REVERSAL-AWARE) ================")
    for market in ("KR", "US"):
        panel, sym_meta = load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()
        features, aux = build_features(panel)
        ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, features, mode=("excess" if market == "KR" else "raw"))
        _, base_size_v2, _ = classify_stable_regime_v2(panel, aux)
        macro_score = compute_macro_risk_index(panel, macro_raw)["macro_risk_score"]
        oh_score = compute_stock_overheat_score(panel, aux)["overheat_score"]

        fp = build_causal_fundamental_panel(panel, load_fundamentals(market))
        prof_mask = (fp["has_fund"] <= 0.5) | (fp["op_profitable"] >= 0.5)
        ma240 = _rolling_mean(panel.close, 240)

        if market == "KR":
            v2_rule, _ = build_bot5_v2_scores(panel, features, aux, ens_pred)
            sc_raw = np.where(np.isfinite(v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * v2_rule, np.nan)
            allow_mask = np.array([sym_meta.get(s, {}).get("tier") == "대형우량주" for s in panel.symbols], dtype=bool)
            c1, h1, l1 = align_index_to_dates(raw_idx["KOSPI"]["bars"], panel.dates)
            c2, h2, l2 = align_index_to_dates(raw_idx["KOSDAQ"]["bars"], panel.dates)
        else:
            rs_b = score_rule_momentum(panel, aux, use_regime=False)
            abs_g = build_absolute_momentum_guard(panel, features, aux)
            above_240 = (~np.isfinite(ma240)) | (panel.close >= ma240)
            sc_raw = np.where(
                above_240 & np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70),
                0.55 * ens_rank + 0.45 * aux["rs_60d_rank"],
                np.nan,
            )
            allow_mask = np.ones(panel.n_symbols, dtype=bool)
            c1, h1, l1 = align_index_to_dates(raw_idx["SP500"]["bars"], panel.dates)
            c2, h2, l2 = align_index_to_dates(raw_idx["NASDAQ"]["bars"], panel.dates)

        sc_fund = np.where(prof_mask, sc_raw, np.nan)
        st1 = compute_reversal_channel_state(panel.dates, c1, h1, l1)
        st2 = compute_reversal_channel_state(panel.dates, c2, h2, l2)

        sz_base = macro_risk_to_size_mult(macro_score, base_size_v2, block_threshold=75.0, caution_threshold=45.0)
        # V1: Strict 5-state reversal channel sizing (replaces v2 regime!)
        sz_rev_strict = np.clip(macro_risk_to_size_mult(macro_score, 0.6 * st1["mults_strict"] + 0.4 * st2["mults_strict"], block_threshold=75.0, caution_threshold=45.0), 0.0, 1.15)
        # V2: Overlay on existing M1 (boost UP_REVERSAL & HELD_SUPPORT, cut DOWN_REVERSAL & BEAR TRAPPED_RESISTANCE!)
        ov_comb = np.minimum(st1["mults_overlay"], st2["mults_overlay"])
        sz_rev_overlay = np.clip(sz_base * ov_comb, 0.0, 1.15)
        # V3: Primary index overlay ONLY (KOSPI for KR, SPY for US) + allow UP_REVERSAL override even when v2 was BEAR!
        is_up_rev = np.array([s == "UP_REVERSAL" for s in st1["states"]], dtype=bool)
        is_dn_rev = np.array([s == "DOWN_REVERSAL" for s in st1["states"]], dtype=bool)
        sz_rev_override = np.where(is_dn_rev, 0.0, np.where(is_up_rev, np.maximum(sz_base, 0.75), np.clip(sz_base * st1["mults_overlay"], 0.0, 1.15)))
        # V4: Pure Reversal Flip ONLY (only override DOWN_REVERSAL=0% and UP_REVERSAL>=75% on top of G0!)
        sz_pure_flip = np.where(is_dn_rev, 0.0, np.where(is_up_rev, np.maximum(sz_base, 0.75), sz_base))

        bh = benchmark_buy_and_hold(panel, sd45, ed45).equity
        print(f"  [{market}]")
        for label, szv in [
            ("G0_기존_M1_단독", sz_base),
            ("R1_5상태_반전채널_단독대체", sz_rev_strict),
            ("R2_M1+5상태_양지수오버레이", sz_rev_overlay),
            ("R3_M1+대표지수_상승반전허용+하락반전차단", sz_rev_override),
            ("R4_M1+순수추세반전(UP>=75%_DOWN=0%)", sz_pure_flip),
        ]:
            rb = run_close_bet_backtest(panel, sc_fund, aux["ma20"], POL_CONC_3, sd45, ed45, "B", cost_mult=1.0, allowed_symbols=allow_mask, size_mult_by_day=szv, overheat_score=oh_score, overheat_block_threshold=75.0, max_open_gap_pct=0.04, max_close_chase_pct=0.05, adverse_fill_frac=0.0)
            ra = run_close_bet_backtest(panel, sc_fund, aux["ma20"], POL_CONC_3, sd45, ed45, "A", cost_mult=1.5, allowed_symbols=allow_mask, size_mult_by_day=szv, overheat_score=oh_score, overheat_block_threshold=75.0, max_open_gap_pct=0.04, max_close_chase_pct=0.05, adverse_fill_frac=0.25)
            mb, ma = _equity_metrics(rb.equity), _equity_metrics(ra.equity)
            wr = round(float(np.mean([tr.net_ret_pct > 0 for tr in ra.trades])) * 100.0, 1) if ra.trades else 0.0
            ex = ""
            if market == "US":
                m6 = _equity_metrics(_blend_equities([(0.50, bh), (0.50, ra.equity)], "US", cost_mult=1.5))
                ex = f" | M6: {m6['cum_ret_pct']:+.1f}% Sh {m6['sharpe']:.2f} MDD {m6['mdd_pct']:+.1f}%"
            print(f"    {label:<38} | base={mb['cum_ret_pct']:+6.1f}% ADV={ma['cum_ret_pct']:+6.1f}% (Sh {ma['sharpe']:4.2f}, MDD {ma['mdd_pct']:+6.1f}%, Cal {ma['calmar']:4.2f}) | N={len(ra.trades):3d} W={wr:4.1f}%{ex}")


if __name__ == "__main__":
    run_reversal_test()
