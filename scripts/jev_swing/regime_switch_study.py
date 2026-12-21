"""Stabilized Regime Classifier v2 (Hysteresis + Confirmation) & Unified Regime-Switching Study.

Addresses two core goals from user feedback:
  1. Stabilize the 4-state regime classifier (v1 switched every 4~6 days on boundary noise) using
     strictly causal hysteresis buffers + 2-day confirmation + MA120 macro trend anchor (instant
     SHOCK trigger preserved).
  2. Test true dynamic regime-switching between:
       - BULL (강세장):     Trend-breakout champion (KR_M2 / US_M2, -7% SL + uncapped trailing)
       - SIDEWAYS (횡보장): User's Uptrend-Channel Wave Rotation + 3-tranche averaging (KR_CH1 / US_GARP)
       - BEAR / SHOCK:      Cash protection (0% new entries & averaging paused)

Tests BOTH:
  - True Unified Single-Account Simulator (one cash ledger, zero teleportation, each position keeps
    the exit rule of the engine that opened it!)
  - Two-Sleeve All-Weather Blends (Static 50/50 vs v2 Regime-Tilted Sleeve Allocation)

Safety:
  - Strictly offline research / PAPER ONLY. Zero edits to app/, data/, .env, or live order locks.
"""
from __future__ import annotations

import csv
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from ab_compare import combine_core_satellite  # noqa: E402
from champion_study import POL_CONC_3, _downsample_curve, build_multi_horizon_ai_ensemble  # noqa: E402
from channel_rotation_study import (  # noqa: E402
    ChannelPolicy,
    compute_causal_regression_channel,
    run_channel_rotation_backtest,
)
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from engine import BacktestResult, benchmark_buy_and_hold, run_backtest  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _pct_return, _rolling_mean, _rolling_std, build_features  # noqa: E402
from regime import (  # noqa: E402
    REGIME_BEAR,
    REGIME_BULL,
    REGIME_KR_LABELS,
    REGIME_SHOCK,
    REGIME_SIDEWAYS,
    classify_four_state_regime,
)
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS  # noqa: E402

OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-regime-switch-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-regime-switch"

PERIODS: List[Tuple[str, str, str]] = [
    ("full_4.5y", "2022-07-01", "2026-12-18"),
    ("recent_3y", "2023-12-19", "2026-12-18"),
    ("recent_1y", "2025-12-19", "2026-12-18"),
]


def classify_stable_regime_v2(
    panel: MarketPanel,
    aux: Dict[str, np.ndarray],
) -> Tuple[List[str], np.ndarray, Dict[str, np.ndarray]]:
    """Strictly causal 4-state regime classifier v2 with hysteresis buffers & 2-day confirmation.

    Reduces v1 boundary flickering (4~6d avg duration -> 15~30d) while keeping instant SHOCK defense:
      - SHOCK (instant):  close < ma20 AND (ret_1d <= -3.0% OR ret_5d <= -7.0%); exits after 2 calm days.
      - BULL (hysteresis):
          Enter BULL: (close > ma60 AND ma20 > ma60 AND breadth20 >= 0.48) for 2 consecutive days
                      OR (close > ma120 AND close > ma60 AND breadth20 >= 0.56).
          Stay  BULL: stays BULL until (close < ma60 OR breadth20 < 0.38) holds for 2 consecutive days.
      - SIDEWAYS (macro-intact / choppy box):
          Not SHOCK/BULL, AND ((close >= ma120 * 0.97 AND breadth20 >= 0.32) OR (close > ma20 AND breadth20 >= 0.48))
          with 2-day confirmation when exiting BEAR.
      - BEAR: Downtrend below macro trend & weak breadth.
    """
    bclose = panel.bench_close
    t_len = len(bclose)

    b_ret_1d = _pct_return(bclose, 1)
    b_ret_5d = _pct_return(bclose, 5)
    b_ma20 = _rolling_mean(bclose, 20)
    b_ma60 = _rolling_mean(bclose, 60)
    b_ma120 = _rolling_mean(bclose, 120)
    br20 = aux["breadth_ma20"]
    br60 = aux["breadth_ma60"]

    states: List[str] = []
    size_mult = np.zeros(t_len, dtype=np.float64)

    cur = REGIME_BEAR
    bull_in_streak = 0
    bull_out_streak = 0
    bear_out_streak = 0
    bear_in_streak = 0
    shock_calm_streak = 0

    for i in range(t_len):
        bc = bclose[i]
        m20, m60, m120 = b_ma20[i], b_ma60[i], b_ma120[i]
        r1, r5 = b_ret_1d[i], b_ret_5d[i]
        b20 = br20[i]

        if not (np.isfinite(bc) and np.isfinite(m20) and np.isfinite(m60) and np.isfinite(b20)):
            cur = REGIME_BEAR
            states.append(cur)
            size_mult[i] = 0.0
            continue

        m120_ref = m120 if np.isfinite(m120) else m60

        is_shock_now = (bc < m20) and ((np.isfinite(r1) and r1 <= -0.030) or (np.isfinite(r5) and r5 <= -0.070))
        bull_entry_cond = (bc > m60) and (m20 > m60) and (b20 >= 0.48)
        bull_strong_cond = (bc > m120_ref) and (bc > m60) and (b20 >= 0.56)
        bull_break_cond = (bc < m60) or (b20 < 0.38)
        sideways_ok = ((bc >= m120_ref * 0.97) and (b20 >= 0.32)) or ((bc > m20) and (b20 >= 0.48))
        bear_cond = not sideways_ok

        bull_in_streak = bull_in_streak + 1 if bull_entry_cond else 0
        bull_out_streak = bull_out_streak + 1 if bull_break_cond else 0
        bear_out_streak = bear_out_streak + 1 if sideways_ok else 0
        bear_in_streak = bear_in_streak + 1 if bear_cond else 0

        if is_shock_now:
            cur = REGIME_SHOCK
            shock_calm_streak = 0
        elif cur == REGIME_SHOCK:
            if np.isfinite(r1) and r1 > -0.015:
                shock_calm_streak += 1
            else:
                shock_calm_streak = 0
            if shock_calm_streak >= 2:
                if bull_strong_cond or bull_in_streak >= 2:
                    cur = REGIME_BULL
                elif sideways_ok:
                    cur = REGIME_SIDEWAYS
                else:
                    cur = REGIME_BEAR
        elif cur == REGIME_BULL:
            if bull_out_streak >= 2:
                cur = REGIME_SIDEWAYS if sideways_ok else REGIME_BEAR
        elif cur == REGIME_SIDEWAYS:
            if bull_strong_cond or bull_in_streak >= 2:
                cur = REGIME_BULL
            elif bear_in_streak >= 2:
                cur = REGIME_BEAR
        else:  # cur == REGIME_BEAR
            if bull_strong_cond or bull_in_streak >= 2:
                cur = REGIME_BULL
            elif bear_out_streak >= 2:
                cur = REGIME_SIDEWAYS

        states.append(cur)
        size_mult[i] = 1.0 if cur == REGIME_BULL else (0.5 if cur == REGIME_SIDEWAYS else 0.0)

    diag = {
        "bench_ma20": b_ma20,
        "bench_ma60": b_ma60,
        "bench_ma120": b_ma120,
        "breadth_ma20": br20,
        "breadth_ma60": br60,
    }
    return states, size_mult, diag


def evaluate_regime_quality(panel: MarketPanel, states: List[str], start_date: str, end_date: str) -> dict:
    idxs = [i for i, d in enumerate(panel.dates) if start_date <= d <= end_date]
    n = len(idxs)
    switches = sum(1 for k in range(1, n) if states[idxs[k]] != states[idxs[k - 1]])
    by_reg = {}
    for reg in (REGIME_BULL, REGIME_SIDEWAYS, REGIME_BEAR, REGIME_SHOCK):
        r_idx = [i for i in idxs if states[i] == reg and i + 1 < panel.n_days]
        if not r_idx:
            by_reg[reg] = {"days": 0, "pct": 0.0, "ann_ret_pct": 0.0, "ann_vol_pct": 0.0}
            continue
        fwd1 = np.array([panel.bench_close[i + 1] / panel.bench_close[i] - 1.0 for i in r_idx])
        by_reg[reg] = {
            "days": len(r_idx),
            "pct": round(len(r_idx) / max(n, 1) * 100.0, 1),
            "ann_ret_pct": round(float(np.mean(fwd1) * 252.0 * 100.0), 1),
            "ann_vol_pct": round(float(np.std(fwd1) * np.sqrt(252.0) * 100.0), 1),
        }
    return {
        "n_days": n,
        "switches": switches,
        "switches_per_yr": round(switches / max(n / 252.0, 0.1), 1),
        "avg_duration_days": round(n / max(switches, 1), 1),
        "by_regime": by_reg,
    }


@dataclass
class UnifiedPos:
    sym_idx: int
    symbol: str
    engine: str  # "TREND" (KR_M2/US_M2) or "CHANNEL" (CH1 averaging)
    entry_date: str
    entry_day: int
    shares: float
    avg_cost: float
    total_cost: float
    slot_budget: float
    tranches: int
    peak_high: float


def run_unified_regime_switch_backtest(
    panel: MarketPanel,
    trend_score: np.ndarray,
    channel_rank: np.ndarray,
    uptrend_pool: np.ndarray,
    channel: Dict[str, np.ndarray],
    ma20: np.ndarray,
    regime_states: List[str],
    start_date: str,
    end_date: str,
    allowed_symbols: Optional[np.ndarray] = None,
    bear_channel_allowed: bool = False,
    cost_mult: float = 1.0,
) -> dict:
    """True single-account regime-switching portfolio (zero teleportation, zero look-ahead).

    - BULL days:     New entries use Trend-Breakout engine (3 slots, -7% SL, +6%/-11% trailing, MA20 15d).
    - SIDEWAYS days: New entries & averaging use Channel Wave Rotation (4 slots, 40/30/30% averaging, upper-band TP).
    - BEAR/SHOCK:    Cash protection (0% new entries; if `bear_channel_allowed=False`, averaging also paused).
    - Existing positions ALWAYS follow the exit rule of the engine that opened them (no panic dumping!).
    """
    cfg = MARKET_CONFIG[panel.market]
    init_cash = float(cfg["initial_cash"])
    buy_cost = (cfg["buy_fee"] + cfg["slippage"]) * cost_mult
    sell_cost = (cfg["sell_fee"] + cfg["sell_tax"] + cfg["slippage"]) * cost_mult

    indices = [i for i, d in enumerate(panel.dates) if start_date <= d <= end_date]
    start_i, end_i = indices[0], indices[-1]

    cash = init_cash
    positions: Dict[int, UnifiedPos] = {}
    pending_sells: Dict[int, str] = {}
    pending_avg: List[int] = []
    pending_new: List[Tuple[int, str]] = []  # (sym_idx, engine)

    dates_out: List[str] = []
    equity_out: List[float] = []
    trades: List[dict] = []

    z_arr = channel["z"]
    n_syms = panel.n_symbols
    allow = allowed_symbols if allowed_symbols is not None else np.ones(n_syms, dtype=bool)
    tr_weights = (0.40, 0.30, 0.30)
    avg_steps = (-0.06, -0.12)

    for t in range(start_i, end_i + 1):
        d_str = panel.dates[t]
        opens = panel.open[t]
        highs = panel.high[t]
        lows = panel.low[t]
        closes = panel.close[t]
        vols = panel.volume[t]

        # 1) Execute pending open-of-day sells
        for s_idx, reason in list(pending_sells.items()):
            pos = positions.get(s_idx)
            if pos is None:
                continue
            px = float(opens[s_idx])
            v = float(vols[s_idx])
            if not (np.isfinite(px) and px > 0 and np.isfinite(v) and v > 0):
                continue
            proceeds = pos.shares * px * (1.0 - sell_cost)
            cash += proceeds
            trades.append({
                "symbol": pos.symbol, "engine": pos.engine,
                "entry_date": pos.entry_date, "exit_date": d_str,
                "hold_days": t - pos.entry_day, "tranches": pos.tranches,
                "net_pnl": round(proceeds - pos.total_cost, 2),
                "ret_pct": round((proceeds / pos.total_cost - 1.0) * 100.0, 2),
                "exit_reason": reason,
            })
            del positions[s_idx]
        pending_sells.clear()

        # 2) Execute pending channel averaging-down (물타기)
        for s_idx in pending_avg:
            pos = positions.get(s_idx)
            if pos is None or pos.engine != "CHANNEL" or pos.tranches >= 3:
                continue
            px = float(opens[s_idx])
            v = float(vols[s_idx])
            if not (np.isfinite(px) and px > 0 and np.isfinite(v) and v > 0):
                continue
            alloc = min(cash * 0.995, pos.slot_budget * tr_weights[pos.tranches])
            if alloc < init_cash * 0.015:
                continue
            epx = px * (1.0 + buy_cost)
            sh = int(alloc // epx) if panel.market == "KR" else (alloc / epx)
            if sh <= 0:
                continue
            spent = sh * epx
            cash -= spent
            pos.shares += sh
            pos.total_cost += spent
            pos.avg_cost = pos.total_cost / pos.shares
            pos.tranches += 1
        pending_avg.clear()

        # 3) Execute pending new entries
        if pending_new:
            eq_open = cash + sum(
                p.shares * (float(opens[s]) if np.isfinite(opens[s]) and opens[s] > 0 else p.avg_cost)
                for s, p in positions.items()
            )
            for s_idx, eng in pending_new:
                max_sl = 3 if eng == "TREND" else 4
                if len(positions) >= max_sl or s_idx in positions:
                    continue
                px = float(opens[s_idx])
                v = float(vols[s_idx])
                if not (np.isfinite(px) and px > 0 and np.isfinite(v) and v > 0):
                    continue
                slot_b = eq_open / float(max_sl)
                alloc = min(cash * 0.995, slot_b if eng == "TREND" else slot_b * tr_weights[0])
                if alloc < init_cash * 0.02:
                    continue
                epx = px * (1.0 + buy_cost)
                sh = int(alloc // epx) if panel.market == "KR" else (alloc / epx)
                if sh <= 0:
                    continue
                spent = sh * epx
                cash -= spent
                positions[s_idx] = UnifiedPos(
                    sym_idx=s_idx, symbol=panel.symbols[s_idx], engine=eng,
                    entry_date=d_str, entry_day=t, shares=float(sh),
                    avg_cost=spent / float(sh), total_cost=spent,
                    slot_budget=slot_b, tranches=1, peak_high=px,
                )
        pending_new.clear()

        # 4) Intraday SL / trailing checks ONLY for TREND positions (matching engine.py!)
        for s_idx in list(positions.keys()):
            pos = positions[s_idx]
            if pos.engine != "TREND":
                continue
            o, h, l = float(opens[s_idx]), float(highs[s_idx]), float(lows[s_idx])
            if not (np.isfinite(o) and np.isfinite(h) and np.isfinite(l) and o > 0):
                continue
            stop_px = pos.avg_cost * (1.0 - 0.07)
            trail_act = pos.avg_cost * (1.0 + 0.06)
            trail_px = pos.peak_high * (1.0 - 0.11) if pos.peak_high >= trail_act else -1.0
            eff_stop = max(stop_px, trail_px)
            exit_px = None
            reason = ""
            if o <= eff_stop:
                exit_px = o
                reason = "trail_gap" if trail_px >= stop_px else "stop_loss_gap"
            elif l <= eff_stop:
                exit_px = eff_stop
                reason = "trail_stop" if trail_px >= stop_px else "stop_loss"
            if exit_px is not None:
                proceeds = pos.shares * exit_px * (1.0 - sell_cost)
                cash += proceeds
                trades.append({
                    "symbol": pos.symbol, "engine": pos.engine,
                    "entry_date": pos.entry_date, "exit_date": d_str,
                    "hold_days": t - pos.entry_day, "tranches": 1,
                    "net_pnl": round(proceeds - pos.total_cost, 2),
                    "ret_pct": round((proceeds / pos.total_cost - 1.0) * 100.0, 2),
                    "exit_reason": reason,
                })
                del positions[s_idx]
            else:
                pos.peak_high = max(pos.peak_high, h)

        # 5) End-of-day mark-to-market
        mtm = cash
        for s_idx, pos in positions.items():
            c_px = float(closes[s_idx])
            mtm += pos.shares * (c_px if np.isfinite(c_px) and c_px > 0 else pos.avg_cost)
        dates_out.append(d_str)
        equity_out.append(mtm)

        if t >= end_i:
            break

        # 6) End-of-day signal evaluation strictly <= t
        reg = regime_states[t]

        # 6a) Exits & averaging for existing positions
        for s_idx, pos in positions.items():
            c_px = float(closes[s_idx])
            if not (np.isfinite(c_px) and c_px > 0):
                continue
            held = t - pos.entry_day
            if pos.engine == "TREND":
                m20_v = float(ma20[t, s_idx])
                if held >= 15 and np.isfinite(m20_v) and c_px < m20_v:
                    pending_sells[s_idx] = "ma20_exit"
                elif held >= 60:
                    pending_sells[s_idx] = "max_hold"
            else:  # CHANNEL position (NO short-term -7% SL!)
                z_v = float(z_arr[t, s_idx])
                gain = c_px / pos.avg_cost - 1.0
                if (np.isfinite(z_v) and z_v >= 1.20 and gain >= 0.04) or (gain >= 0.22):
                    pending_sells[s_idx] = "channel_top_tp"
                elif held >= 180:
                    pending_sells[s_idx] = "max_hold"
                elif pos.tranches < 3 and (reg in (REGIME_BULL, REGIME_SIDEWAYS) or bear_channel_allowed):
                    if gain <= avg_steps[pos.tranches - 1] and (not np.isfinite(z_v) or z_v <= -0.8):
                        pending_avg.append(s_idx)

        # 6b) Regime-routed new entries!
        active_cnt = len(positions) - len(pending_sells)
        if reg == REGIME_BULL:
            # BULL -> Trend-breakout champion (3 slots)
            slots = 3 - active_cnt
            if slots > 0:
                cands = []
                for s_idx in range(n_syms):
                    if not allow[s_idx] or s_idx in positions:
                        continue
                    sc = float(trend_score[t, s_idx])
                    if np.isfinite(sc):
                        cands.append((sc, s_idx))
                cands.sort(key=lambda x: (-x[0], x[1]))
                pending_new = [(s_idx, "TREND") for _, s_idx in cands[:slots]]
        elif reg == REGIME_SIDEWAYS or (reg == REGIME_BEAR and bear_channel_allowed):
            # SIDEWAYS -> User's Channel Wave Rotation (4 slots)
            slots = 4 - active_cnt
            if slots > 0:
                cands = []
                for s_idx in range(n_syms):
                    if not allow[s_idx] or s_idx in positions or not uptrend_pool[t, s_idx]:
                        continue
                    zv = float(z_arr[t, s_idx])
                    sc = float(channel_rank[t, s_idx])
                    if np.isfinite(zv) and np.isfinite(sc) and zv <= -1.00:
                        cands.append((sc, s_idx))
                cands.sort(key=lambda x: (-x[0], x[1]))
                pending_new = [(s_idx, "CHANNEL") for _, s_idx in cands[:slots]]
        # BEAR / SHOCK -> 0% new entries (cash protection!)

    eq = np.array(equity_out, dtype=np.float64)
    cum_ret = (float(eq[-1]) / float(eq[0]) - 1.0) * 100.0
    n_y = max(len(eq) / 252.0, 1.0 / 252.0)
    cagr = ((float(eq[-1]) / float(eq[0])) ** (1.0 / n_y) - 1.0) * 100.0 if eq[-1] > 0 else -100.0
    rets = np.diff(eq) / np.maximum(eq[:-1], 1e-9)
    sharpe = float(np.mean(rets) / np.std(rets) * np.sqrt(252.0)) if len(rets) > 2 and np.std(rets) > 1e-9 else 0.0
    mdd = abs(float(np.min((eq / np.maximum.accumulate(eq) - 1.0) * 100.0)))
    n_tr = len(trades)
    win_rate = (sum(1 for x in trades if x["net_pnl"] > 0) / n_tr * 100.0) if n_tr else 0.0
    n_trend = sum(1 for x in trades if x["engine"] == "TREND")
    n_chan = sum(1 for x in trades if x["engine"] == "CHANNEL")
    return {
        "dates": dates_out,
        "equity": eq,
        "trades": trades,
        "metrics": {
            "cum_ret_pct": round(cum_ret, 2),
            "cagr_pct": round(cagr, 2),
            "sharpe": round(sharpe, 2),
            "mdd_pct": round(mdd, 1),
            "calmar": round(cagr / max(mdd, 0.1), 2),
            "n_trades": n_tr,
            "n_trend": n_trend,
            "n_channel": n_chan,
            "win_rate_pct": round(win_rate, 1),
        },
    }


def _pack_eq(market: str, period: str, model: str, desc: str, dates: List[str], eq: np.ndarray, eq15: np.ndarray, n_tr: int, win_r: float, extra: str = "") -> dict:
    cum = (float(eq[-1]) / float(eq[0]) - 1.0) * 100.0
    cum15 = (float(eq15[-1]) / float(eq15[0]) - 1.0) * 100.0
    n_y = max(len(eq) / 252.0, 1.0 / 252.0)
    cagr = ((float(eq[-1]) / float(eq[0])) ** (1.0 / n_y) - 1.0) * 100.0 if eq[-1] > 0 else -100.0
    rets = np.diff(eq) / np.maximum(eq[:-1], 1e-9)
    sh = float(np.mean(rets) / np.std(rets) * np.sqrt(252.0)) if len(rets) > 2 and np.std(rets) > 1e-9 else 0.0
    mdd = abs(float(np.min((eq / np.maximum.accumulate(eq) - 1.0) * 100.0)))
    return {
        "market": market, "period": period, "model": model, "desc": desc,
        "cum_ret_pct": round(cum, 2), "cagr_pct": round(cagr, 2), "sharpe": round(sh, 2),
        "mdd_pct": round(mdd, 1), "calmar": round(cagr / max(mdd, 0.1), 2),
        "n_trades": int(n_tr), "win_rate_pct": round(win_r, 1),
        "cost_1.5x_pct": round(cum15, 2), "note": extra,
    }


def _run_sleeve_tilted_blend(
    dates: List[str],
    eq_a: np.ndarray,
    eq_b: np.ndarray,
    reg_slice: List[str],
    w_map: Dict[str, Tuple[float, float]],
    init_cash: float,
    switch_cost: float = 0.002,
) -> np.ndarray:
    """Daily rebalanced sleeve blend where weights (w_a, w_b) on day t are set causally by regime[t-1]."""
    n = len(dates)
    ra = np.diff(eq_a) / np.maximum(eq_a[:-1], 1e-9)
    rb = np.diff(eq_b) / np.maximum(eq_b[:-1], 1e-9)
    out = np.zeros(n, dtype=np.float64)
    out[0] = init_cash
    prev_wa, prev_wb = w_map[reg_slice[0]]
    for i in range(1, n):
        wa, wb = w_map[reg_slice[i - 1]]  # strictly causal: regime at day i-1 sets weights for day i!
        turn = abs(wa - prev_wa) + abs(wb - prev_wb)
        cost = turn * switch_cost * 0.5
        ret = wa * ra[i - 1] + wb * rb[i - 1] - cost
        out[i] = out[i - 1] * (1.0 + ret)
        prev_wa, prev_wb = wa, wb
    return out


def run_market(market: str) -> dict:
    if market == "KR":
        panel, meta = load_expanded_kr_panel()
        fund = load_fundamentals("KR")
        ai_mode = "excess"
        tiers = np.array([meta[s]["tier"] for s in panel.symbols])
        allowed = tiers == "대형우량주"
    else:
        panel, meta = load_expanded_us_panel()
        fund = load_fundamentals("US")
        ai_mode = "raw"
        allowed = np.ones(panel.n_symbols, dtype=bool)

    fp = build_causal_fundamental_panel(panel, fund)
    f_tech, a = build_features(panel)
    st_v1, sm_v1, _ = classify_four_state_regime(panel, a)
    st_v2, sm_v2, _ = classify_stable_regime_v2(panel, a)

    q_v1 = evaluate_regime_quality(panel, st_v1, "2022-07-01", "2026-12-18")
    q_v2 = evaluate_regime_quality(panel, st_v2, "2022-07-01", "2026-12-18")

    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, f_tech, mode=ai_mode)
    ch60 = compute_causal_regression_channel(panel.close, window=60, k_up=1.35, k_dn=1.15)
    ma120 = _rolling_mean(panel.close, 120)
    ma200 = _rolling_mean(panel.close, 200)
    ma120_prev20 = np.vstack([np.full((20, panel.n_symbols), np.nan), ma120[:-20]])
    ma120_rising = np.isfinite(ma120) & np.isfinite(ma120_prev20) & (ma120 > ma120_prev20)

    has_f = fp["has_fund"] > 0.5
    prof_ok = (~has_f) | (fp["op_profitable"] >= 0.5) | (fp["turnaround"] >= 0.5)
    uptrend_pool = (
        prof_ok & np.isfinite(ch60["slope"]) & (ch60["slope"] > 0.0005)
        & (ch60["width"] >= 0.10) & np.isfinite(ma120) & (panel.close >= ma120 * 0.96) & ma120_rising
    )
    qv_safe = np.where(np.isfinite(fp["quality_value_score"]), fp["quality_value_score"], 0.5)
    rank_trend = 0.45 * a["rs_60d_rank"] + 0.35 * np.where(np.isfinite(ens_rank), ens_rank, 0.5) + 0.20 * qv_safe

    if market == "KR":
        bot_v2_rule, _ = build_bot5_v2_scores(panel, f_tech, a, ens_pred)
        sc_champ = np.where(np.isfinite(bot_v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * bot_v2_rule, np.nan)
    else:
        rs_b = score_rule_momentum(panel, a, use_regime=False)
        abs_g = build_absolute_momentum_guard(panel, f_tech, a)
        sc_champ = np.where(np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70), 0.55 * ens_rank + 0.45 * a["rs_60d_rank"], np.nan)

    pol_ch1 = ChannelPolicy(name="ch1", max_slots=4, entry_z=-1.00, exit_z=1.20, use_regime_pause=False, trend_break_stop_pct=None)
    pol_ch2_v2 = ChannelPolicy(name="ch2_v2", max_slots=4, entry_z=-1.00, exit_z=1.20, use_regime_pause=True, trend_break_stop_pct=None)

    init_cash = float(MARKET_CONFIG[market]["initial_cash"])
    sw_cost = 0.0033 if market == "KR" else 0.0013
    rows: List[dict] = []
    yearly: List[dict] = []
    curves_45: Dict[str, List[dict]] = {}

    for pname, sd, ed in PERIODS:
        bh = benchmark_buy_and_hold(panel, sd, ed)
        p_idx = [i for i, d in enumerate(panel.dates) if sd <= d <= ed]
        reg_v2_slice = [st_v2[i] for i in p_idx]

        # 1) Champion with v1 vs Champion with stabilized v2
        r_v1 = run_backtest(panel, sc_champ, a["ma20"], POL_CONC_3, sd, ed, "v1", cost_mult=1.0, allowed_symbols=allowed, size_mult_by_day=sm_v1)
        r_v1_15 = run_backtest(panel, sc_champ, a["ma20"], POL_CONC_3, sd, ed, "v1", cost_mult=1.5, allowed_symbols=allowed, size_mult_by_day=sm_v1)

        r_v2 = run_backtest(panel, sc_champ, a["ma20"], POL_CONC_3, sd, ed, "v2", cost_mult=1.0, allowed_symbols=allowed, size_mult_by_day=sm_v2)
        r_v2_15 = run_backtest(panel, sc_champ, a["ma20"], POL_CONC_3, sd, ed, "v2", cost_mult=1.5, allowed_symbols=allowed, size_mult_by_day=sm_v2)

        # 2) Channel rotation CH1 (no pause) & CH2_v2 (v2 bear pause)
        c1 = run_channel_rotation_backtest(panel, rank_trend, uptrend_pool, ch60, ma200, pol_ch1, sd, ed, allowed_symbols=allowed, regime_states=st_v2, cost_mult=1.0)
        c1_15 = run_channel_rotation_backtest(panel, rank_trend, uptrend_pool, ch60, ma200, pol_ch1, sd, ed, allowed_symbols=allowed, regime_states=st_v2, cost_mult=1.5)

        c2 = run_channel_rotation_backtest(panel, rank_trend, uptrend_pool, ch60, ma200, pol_ch2_v2, sd, ed, allowed_symbols=allowed, regime_states=st_v2, cost_mult=1.0)
        c2_15 = run_channel_rotation_backtest(panel, rank_trend, uptrend_pool, ch60, ma200, pol_ch2_v2, sd, ed, allowed_symbols=allowed, regime_states=st_v2, cost_mult=1.5)

        # 3) Unified Single-Account Regime Switch (BULL=Champion / SIDEWAYS=Channel / BEAR=Cash)
        u_sw = run_unified_regime_switch_backtest(panel, sc_champ, rank_trend, uptrend_pool, ch60, a["ma20"], st_v2, sd, ed, allowed_symbols=allowed, bear_channel_allowed=False, cost_mult=1.0)
        u_sw_15 = run_unified_regime_switch_backtest(panel, sc_champ, rank_trend, uptrend_pool, ch60, a["ma20"], st_v2, sd, ed, allowed_symbols=allowed, bear_channel_allowed=False, cost_mult=1.5)

        # 4) Static 50:50 All-Weather Blend (Champion v2 50% + Channel CH1 50%)
        w_static = {REGIME_BULL: (0.50, 0.50), REGIME_SIDEWAYS: (0.50, 0.50), REGIME_BEAR: (0.50, 0.50), REGIME_SHOCK: (0.50, 0.50)}
        eq_st = _run_sleeve_tilted_blend(bh.dates, r_v2.equity, c1["equity"], reg_v2_slice, w_static, init_cash, switch_cost=0.0)
        eq_st_15 = _run_sleeve_tilted_blend(bh.dates, r_v2_15.equity, c1_15["equity"], reg_v2_slice, w_static, init_cash, switch_cost=0.0)

        # 5) Dynamic v2 Regime-Tilted Two-Sleeve Portfolio
        if market == "KR":
            # BULL: 80% Champion + 20% Channel | SIDEWAYS: 20% Champion + 80% Channel | BEAR/SHOCK: 0% / 30% (defensive)
            w_dyn = {REGIME_BULL: (0.80, 0.20), REGIME_SIDEWAYS: (0.20, 0.80), REGIME_BEAR: (0.00, 0.30), REGIME_SHOCK: (0.00, 0.00)}
            dyn_desc = "v2장세 비중조절 (강세 M2 80%+CH 20% / 횡보 CH 80% / 하락 방어)"
            eq_dyn = _run_sleeve_tilted_blend(bh.dates, r_v2.equity, c1["equity"], reg_v2_slice, w_dyn, init_cash, switch_cost=sw_cost)
            eq_dyn_15 = _run_sleeve_tilted_blend(bh.dates, r_v2_15.equity, c1_15["equity"], reg_v2_slice, w_dyn, init_cash, switch_cost=sw_cost * 1.5)
        else:
            # For US: BULL: 80% US_M2 + 20% SPY | SIDEWAYS: 40% US_M2 + 60% SPY | BEAR: 0% US_M2 + 40% SPY | SHOCK: Cash
            w_dyn = {REGIME_BULL: (0.80, 0.20), REGIME_SIDEWAYS: (0.40, 0.60), REGIME_BEAR: (0.00, 0.30), REGIME_SHOCK: (0.00, 0.00)}
            dyn_desc = "v2장세 비중조절 (강세 US_M2 80%+SPY 20% / 횡보 SPY 60% / 하락 현금)"
            eq_dyn = _run_sleeve_tilted_blend(bh.dates, r_v2.equity, bh.equity, reg_v2_slice, w_dyn, init_cash, switch_cost=sw_cost)
            eq_dyn_15 = _run_sleeve_tilted_blend(bh.dates, r_v2_15.equity, bh.equity, reg_v2_slice, w_dyn, init_cash, switch_cost=sw_cost * 1.5)

        rows.append(_pack_eq(market, pname, f"벤치마크_{MARKET_CONFIG[market]['benchmark']}", "지수 단순 보유", bh.dates, bh.equity, bh.equity, 0, 0.0))
        rows.append(_pack_eq(market, pname, f"{market}_A0_기존장세v1_챔피언", "기존 장세 v1 (평균 4~6일 전환) + 챔피언", r_v1.dates, r_v1.equity, r_v1_15.equity, r_v1.metrics["n_trades"], r_v1.metrics["win_rate_pct"]))
        rows.append(_pack_eq(market, pname, f"{market}_A1_안정장세v2_챔피언", "안정화 장세 v2 (히스테리시스+2일확인) + 챔피언", r_v2.dates, r_v2.equity, r_v2_15.equity, r_v2.metrics["n_trades"], r_v2.metrics["win_rate_pct"]))
        rows.append(_pack_eq(market, pname, f"{market}_A2_채널회전_단독(CH1)", "사용자님 상승채널 파동회전 + 3분할 물타기 단독", c1["dates"], c1["equity"], c1_15["equity"], c1["metrics"]["n_trades"], c1["metrics"]["win_rate_pct"]))
        rows.append(_pack_eq(market, pname, f"{market}_A3_채널회전+v2하락휴식(CH2)", "사용자님 채널회전 + v2 하락장 매수·물타기 휴식", c2["dates"], c2["equity"], c2_15["equity"], c2["metrics"]["n_trades"], c2["metrics"]["win_rate_pct"]))
        rows.append(_pack_eq(market, pname, f"{market}_A4_단일계좌_v2자동스위칭", "1개 계좌에서 강세=챔피언 / 횡보=채널회전 / 하락=휴식", u_sw["dates"], u_sw["equity"], u_sw_15["equity"], u_sw["metrics"]["n_trades"], u_sw["metrics"]["win_rate_pct"], extra=f"추세{u_sw['metrics']['n_trend']}+채널{u_sw['metrics']['n_channel']}"))
        rows.append(_pack_eq(market, pname, f"{market}_A5_상시50대50(챔피언v2+채널)", "2개 계좌 50:50 상시 병행 (챔피언v2 50% + 채널회전 50%)", bh.dates, eq_st, eq_st_15, int(r_v2.metrics["n_trades"]) + int(c1["metrics"]["n_trades"]), round(0.5 * (r_v2.metrics["win_rate_pct"] + c1["metrics"]["win_rate_pct"]), 1)))
        rows.append(_pack_eq(market, pname, f"{market}_A6_v2장세_동적비중조절", dyn_desc, bh.dates, eq_dyn, eq_dyn_15, int(r_v2.metrics["n_trades"]) + int(c1["metrics"]["n_trades"]), round(0.5 * (r_v2.metrics["win_rate_pct"] + c1["metrics"]["win_rate_pct"]), 1)))

        if pname == "full_4.5y":
            curves_45[f"벤치마크_{MARKET_CONFIG[market]['benchmark']}"] = _downsample_curve(bh.dates, bh.equity)
            curves_45[f"{market}_A0_기존장세v1_챔피언"] = _downsample_curve(r_v1.dates, r_v1.equity)
            curves_45[f"{market}_A1_안정장세v2_챔피언"] = _downsample_curve(r_v2.dates, r_v2.equity)
            curves_45[f"{market}_A2_채널회전_단독(CH1)"] = _downsample_curve(c1["dates"], c1["equity"])
            curves_45[f"{market}_A4_단일계좌_v2자동스위칭"] = _downsample_curve(u_sw["dates"], u_sw["equity"])
            curves_45[f"{market}_A5_상시50대50(챔피언v2+채널)"] = _downsample_curve(bh.dates, eq_st)
            curves_45[f"{market}_A6_v2장세_동적비중조절"] = _downsample_curve(bh.dates, eq_dyn)

    # Yearly breakdown
    for yn, sd, ed in YEAR_WINDOWS:
        bh = benchmark_buy_and_hold(panel, sd, ed)
        p_idx = [i for i, d in enumerate(panel.dates) if sd <= d <= ed]
        rv2_sl = [st_v2[i] for i in p_idx]
        r_v1 = run_backtest(panel, sc_champ, a["ma20"], POL_CONC_3, sd, ed, "y1", cost_mult=1.0, allowed_symbols=allowed, size_mult_by_day=sm_v1)
        r_v2 = run_backtest(panel, sc_champ, a["ma20"], POL_CONC_3, sd, ed, "y2", cost_mult=1.0, allowed_symbols=allowed, size_mult_by_day=sm_v2)
        c1 = run_channel_rotation_backtest(panel, rank_trend, uptrend_pool, ch60, ma200, pol_ch1, sd, ed, allowed_symbols=allowed, regime_states=st_v2, cost_mult=1.0)
        u_sw = run_unified_regime_switch_backtest(panel, sc_champ, rank_trend, uptrend_pool, ch60, a["ma20"], st_v2, sd, ed, allowed_symbols=allowed, bear_channel_allowed=False, cost_mult=1.0)
        w_static = {REGIME_BULL: (0.50, 0.50), REGIME_SIDEWAYS: (0.50, 0.50), REGIME_BEAR: (0.50, 0.50), REGIME_SHOCK: (0.50, 0.50)}
        eq_st = _run_sleeve_tilted_blend(bh.dates, r_v2.equity, c1["equity"], rv2_sl, w_static, init_cash, switch_cost=0.0)
        if market == "KR":
            w_dyn = {REGIME_BULL: (0.80, 0.20), REGIME_SIDEWAYS: (0.20, 0.80), REGIME_BEAR: (0.00, 0.30), REGIME_SHOCK: (0.00, 0.00)}
            eq_dyn = _run_sleeve_tilted_blend(bh.dates, r_v2.equity, c1["equity"], rv2_sl, w_dyn, init_cash, switch_cost=sw_cost)
        else:
            w_dyn = {REGIME_BULL: (0.80, 0.20), REGIME_SIDEWAYS: (0.40, 0.60), REGIME_BEAR: (0.00, 0.30), REGIME_SHOCK: (0.00, 0.00)}
            eq_dyn = _run_sleeve_tilted_blend(bh.dates, r_v2.equity, bh.equity, rv2_sl, w_dyn, init_cash, switch_cost=sw_cost)

        for lbl, eq_v in [
            (f"벤치마크_{MARKET_CONFIG[market]['benchmark']}", bh.equity),
            (f"{market}_A0_기존장세v1_챔피언", r_v1.equity),
            (f"{market}_A1_안정장세v2_챔피언", r_v2.equity),
            (f"{market}_A2_채널회전_단독(CH1)", c1["equity"]),
            (f"{market}_A4_단일계좌_v2자동스위칭", u_sw["equity"]),
            (f"{market}_A5_상시50대50(챔피언v2+채널)", eq_st),
            (f"{market}_A6_v2장세_동적비중조절", eq_dyn),
        ]:
            ret = (float(eq_v[-1]) / float(eq_v[0]) - 1.0) * 100.0
            yearly.append({"market": market, "year": yn, "model": lbl, "cum_ret_pct": round(ret, 2)})

    # Regime timeline for visualization (downsampled every 3 trading days over 4.5y)
    tl_idxs = [i for i, d in enumerate(panel.dates) if "2022-07-01" <= d <= "2026-12-18"]
    timeline = [
        {
            "d": panel.dates[i],
            "p": round(float(panel.bench_close[i]), 2),
            "v1": st_v1[i],
            "v2": st_v2[i],
        }
        for i in tl_idxs[::3]
    ]
    return {
        "last_date": panel.dates[-1],
        "cur_v1": REGIME_KR_LABELS[st_v1[-1]],
        "cur_v2": REGIME_KR_LABELS[st_v2[-1]],
        "quality_v1": q_v1,
        "quality_v2": q_v2,
        "rows": rows,
        "yearly": yearly,
        "curves": curves_45,
        "timeline": timeline,
    }


def write_outputs(payload: dict) -> None:
    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_STUDY_DIR / "regime_switch_study.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    all_rows = payload["KR"]["rows"] + payload["US"]["rows"]
    with (OUT_REPORT_DIR / "summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)

    lines = [
        "# 안정화 장세 판단기(v2) & 강세장·횡보장·하락장 자동 스위칭 4.5년 검증 보고서",
        "",
        "> **주의:** 과거 데이터 기반 모의(PAPER) 백테스트이며 미래 수익이나 손실 방지를 보장하지 않습니다.",
        "",
    ]
    for mkt in ("KR", "US"):
        q1, q2 = payload[mkt]["quality_v1"], payload[mkt]["quality_v2"]
        lines.append(f"## {mkt} 장세 판단기 v1 vs v2 안정성 비교 (2022-07 ~ 2026-12)")
        lines.append(f"- **기존 v1:** 전환 **{q1['switches']}회** (연 {q1['switches_per_yr']}회 · 평균 유지 **{q1['avg_duration_days']}일**) | 현재 `{payload[mkt]['cur_v1']}`")
        lines.append(f"- **안정화 v2:** 전환 **{q2['switches']}회** (연 {q2['switches_per_yr']}회 · 평균 유지 **{q2['avg_duration_days']}일**) | 현재 `{payload[mkt]['cur_v2']}`")
        lines.append("")
        lines.append("| 모델 | 기간 | 누적수익률 | 연복리 | 샤프 | MDD | 거래수 | 승률 | 비용1.5x |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for r in [x for x in payload[mkt]["rows"] if x["period"] == "full_4.5y"]:
            lines.append(
                f"| {r['model']} | {r['period']} | {r['cum_ret_pct']:+.2f}% | {r['cagr_pct']:+.2f}% | "
                f"{r['sharpe']:+.2f} | -{r['mdd_pct']:.1f}% | {r['n_trades']} | {r['win_rate_pct']:.1f}% | {r['cost_1.5x_pct']:+.2f}% |"
            )
        lines.append("")
    (OUT_REPORT_DIR / "analysis.md").write_text("\n".join(lines), encoding="utf-8")

    data_json = json.dumps(payload, ensure_ascii=False)
    html = f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8"/>
<title>안정화 장세 판단기(v2) & 자동 스위칭 4.5년 백테스트 대시보드</title>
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
  .kpi .val {{ font-size:18px; font-weight:700; margin-top:4px; }}
  .pos {{ color:var(--up); }} .neg {{ color:var(--dn); }} .gold {{ color:var(--gold); }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
  th, td {{ padding:8px 10px; border-bottom:1px solid var(--line); text-align:right; }}
  th:first-child, td:first-child, th:nth-child(2), td:nth-child(2) {{ text-align:left; }}
  th {{ color:var(--mut); font-weight:600; background:#0f172b; }}
  tr.hl {{ background:rgba(52,211,153,0.10); }}
  .legend {{ display:flex; gap:14px; flex-wrap:wrap; font-size:12px; margin-bottom:8px; color:var(--mut); }}
  .dot {{ display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:5px; vertical-align:middle; }}
  .notice {{ font-size:12px; color:var(--mut); border-left:3px solid var(--gold); padding:8px 12px; background:#0e1529; border-radius:6px; margin-bottom:16px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>🧭 안정화 장세 판단기(v2) & 강세·횡보·하락 자동 스위칭 대시보드</h1>
  <div class="sub">히스테리시스+2일확인 장세 v2 안정성 검증 · 단독 전략 vs 상시 50:50 vs 자동 스위칭 비교 · PAPER 연구</div>
  <div class="notice">⚠️ 과거 데이터 기반 모의(PAPER) 백테스트이며 미래 수익이나 손실 방지를 보장하지 않습니다.</div>
  <div class="tabs">
    <button class="tab active" id="btn-KR" onclick="selectMarket('KR')">🇰🇷 국내 대형우량주 (158종목)</button>
    <button class="tab" id="btn-US" onclick="selectMarket('US')">🇺🇸 미국 확장 (284종목)</button>
  </div>
  <div id="period-tabs" class="tabs"></div>
  <div id="kpi-grid" class="grid"></div>
  <div class="card">
    <h2>4.5년 지수 흐름과 장세 판단 타임라인 비교 (위: v2 안정화 / 아래: v1 기존)</h2>
    <div class="legend">
      <span><span class="dot" style="background:#22c55e"></span>강세장 (BULL)</span>
      <span><span class="dot" style="background:#eab308"></span>횡보·전환장 (SIDEWAYS)</span>
      <span><span class="dot" style="background:#3b82f6"></span>하락장 (BEAR)</span>
      <span><span class="dot" style="background:#ef4444"></span>충격·폭락장 (SHOCK)</span>
    </div>
    <svg id="tl-svg" viewBox="0 0 1120 220" width="100%" height="220" style="background:#0a1020;border-radius:8px;border:1px solid #24304f;"></svg>
  </div>
  <div class="card">
    <h2>4.5년 누적 수익률 곡선 비교 (단독 vs 상시50:50 vs 자동스위칭)</h2>
    <div id="chart-legend" class="legend"></div>
    <svg id="eq-svg" viewBox="0 0 1120 320" width="100%" height="320" style="background:#0a1020;border-radius:8px;border:1px solid #24304f;"></svg>
  </div>
  <div class="card">
    <h2>전략별 성과 비교표</h2>
    <div style="overflow-x:auto;"><table id="cmp-table"></table></div>
  </div>
  <div class="card">
    <h2>연도별 수익률 비교 (2022H2 ~ 2026)</h2>
    <div style="overflow-x:auto;"><table id="yr-table"></table></div>
  </div>
</div>
<script>
const DATA = {data_json};
let curMkt = "KR";
let curPeriod = "full_4.5y";
const COLORS = ["#94a3b8","#60a5fa","#38bdf8","#fbbf24","#f472b6","#34d399","#a78bfa"];
const REG_COL = {{"BULL":"#22c55e","SIDEWAYS":"#eab308","BEAR":"#3b82f6","SHOCK":"#ef4444"}};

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
  render();
}}
function selectPeriod(p) {{ curPeriod = p; render(); }}

function renderTimeline(tl) {{
  const svg = document.getElementById("tl-svg");
  if (!tl || tl.length < 2) return;
  const W = 1120, H = 220, L = 62, R = 20, T = 16, B = 68;
  const minP = Math.min(...tl.map(x => x.p)) * 0.96;
  const maxP = Math.max(...tl.map(x => x.p)) * 1.04;
  const xOf = (i) => L + (i / (tl.length - 1)) * (W - L - R);
  const yOf = (v) => T + (1 - (v - minP) / Math.max(1e-6, maxP - minP)) * (H - T - B);
  const barW = Math.max(1.5, (W - L - R) / tl.length + 0.5);
  let g = "";
  // v2 bar (y = H - 52, height 16) and v1 bar (y = H - 30, height 12)
  g += `<text x="${{L-6}}" y="${{H-40}}" fill="#e2e8f0" font-size="11" text-anchor="end">v2</text>`;
  g += `<text x="${{L-6}}" y="${{H-20}}" fill="#94a3b8" font-size="11" text-anchor="end">v1</text>`;
  tl.forEach((pt, i) => {{
    const x = xOf(i);
    g += `<rect x="${{x.toFixed(1)}}" y="${{H-52}}" width="${{barW.toFixed(1)}}" height="16" fill="${{REG_COL[pt.v2] || '#64748b'}}"/>`;
    g += `<rect x="${{x.toFixed(1)}}" y="${{H-30}}" width="${{barW.toFixed(1)}}" height="11" fill="${{REG_COL[pt.v1] || '#64748b'}}" opacity="0.75"/>`;
  }});
  const pts = tl.map((pt, i) => `${{xOf(i).toFixed(1)}},${{yOf(pt.p).toFixed(1)}}`).join(" ");
  g += `<polyline fill="none" stroke="#e2e8f0" stroke-width="1.9" points="${{pts}}"/>`;
  [0, Math.floor(tl.length/2), tl.length - 1].forEach(idx => {{
    g += `<text x="${{xOf(idx)}}" y="${{H-4}}" fill="#94a3b8" font-size="11" text-anchor="middle">${{tl[idx].d}}</text>`;
  }});
  svg.innerHTML = g;
}}

function renderEquity(curves) {{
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
  const W = 1120, H = 320, L = 62, R = 20, T = 18, B = 32;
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

function render() {{
  const d = DATA[curMkt];
  const periods = [...new Set(d["rows"].map(r => r["period"]))];
  document.getElementById("period-tabs").innerHTML = periods.map(p =>
    `<button class="tab ${{p === curPeriod ? "active" : ""}}" onclick="selectPeriod('${{p}}')">기간: ${{p}}</button>`
  ).join("");
  const q1 = d["quality_v1"], q2 = d["quality_v2"];
  const pRows = d["rows"].filter(r => r["period"] === curPeriod);
  const bestSh = pRows.filter(r => !r["model"].includes("벤치마크")).sort((a,b) => b["sharpe"] - a["sharpe"])[0];
  document.getElementById("kpi-grid").innerHTML = `
    <div class="kpi"><div class="lbl">장세 전환 빈도 (v1 → v2)</div><div class="val pos">${{q1["switches"]}}회 → ${{q2["switches"]}}회 <span style="font-size:12px;color:#94a3b8;">(평균 ${{q1["avg_duration_days"]}}일 → ${{q2["avg_duration_days"]}}일)</span></div></div>
    <div class="kpi"><div class="lbl">현재 장세 v2 (${{d["last_date"]}})</div><div class="val gold">${{d["cur_v2"]}} <span style="font-size:12px;color:#94a3b8;">(v1: ${{d["cur_v1"]}})</span></div></div>
    <div class="kpi"><div class="lbl">최고 샤프 전략 (${{curPeriod}})</div><div class="val">${{bestSh ? fmtPct(bestSh["cum_ret_pct"]) : "—"}} <span style="font-size:12px;color:#94a3b8;">${{bestSh ? bestSh["model"] : ""}} (Sh ${{bestSh ? bestSh["sharpe"] : ""}}, MDD -${{bestSh ? bestSh["mdd_pct"] : ""}}%)</span></div></div>
  `;
  renderTimeline(d["timeline"]);
  renderEquity(d["curves"]);

  let th = "<thead><tr><th>모델</th><th>설명</th><th>누적수익률</th><th>연복리</th><th>샤프</th><th>MDD</th><th>칼마</th><th>거래수</th><th>승률</th><th>비용1.5x</th></tr></thead><tbody>";
  pRows.forEach(r => {{
    const isHl = bestSh && r["model"] === bestSh["model"];
    th += `<tr class="${{isHl ? "hl" : ""}}"><td><b>${{r["model"]}}</b></td><td style="color:#94a3b8;">${{r["desc"]}}</td><td>${{fmtPct(r["cum_ret_pct"])}}</td><td>${{fmtPct(r["cagr_pct"])}}</td><td>${{fmtNum(r["sharpe"],2)}}</td><td class="neg">-${{fmtNum(r["mdd_pct"],1,"%")}}</td><td>${{fmtNum(r["calmar"],2)}}</td><td>${{r["n_trades"]}}</td><td>${{fmtNum(r["win_rate_pct"],1,"%")}}</td><td>${{fmtPct(r["cost_1.5x_pct"])}}</td></tr>`;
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
}}
selectMarket("KR");
</script>
</body>
</html>
"""
    (OUT_REPORT_DIR / "index.html").write_text(html, encoding="utf-8")


def main() -> None:
    kr = run_market("KR")
    us = run_market("US")
    payload = {"KR": kr, "US": us}
    write_outputs(payload)

    for mkt in ("KR", "US"):
        q1, q2 = payload[mkt]["quality_v1"], payload[mkt]["quality_v2"]
        print(f"\n================ {mkt} REGIME v1 vs v2 & SWITCHING ================")
        print(f"v1: switches={q1['switches']} ({q1['switches_per_yr']}/yr, avg {q1['avg_duration_days']}d) -> {q1['by_regime']}")
        print(f"v2: switches={q2['switches']} ({q2['switches_per_yr']}/yr, avg {q2['avg_duration_days']}d) -> {q2['by_regime']}")
        for p in ("full_4.5y", "recent_3y", "recent_1y"):
            print(f"\n--- {mkt} {p} ---")
            for r in [x for x in payload[mkt]["rows"] if x["period"] == p]:
                print(
                    f"{r['model']:32s} | ret={r['cum_ret_pct']:+7.2f}% | cagr={r['cagr_pct']:+6.2f}% | "
                    f"sh={r['sharpe']:+5.2f} | mdd=-{r['mdd_pct']:4.1f}% | cal={r['calmar']:4.2f} | "
                    f"tr={r['n_trades']:3d} | win={r['win_rate_pct']:4.1f}% | c1.5={r['cost_1.5x_pct']:+7.2f}% {r['note']}"
                )
        print(f"\n--- {mkt} YEARLY ---")
        yrs = sorted({x["year"] for x in payload[mkt]["yearly"]})
        mods = list(dict.fromkeys(x["model"] for x in payload[mkt]["yearly"]))
        print(f"{'MODEL':32s} | " + " | ".join(f"{y:>7s}" for y in yrs))
        for m in mods:
            vals = [f"{next(x['cum_ret_pct'] for x in payload[mkt]['yearly'] if x['model']==m and x['year']==y):+6.1f}%" for y in yrs]
            print(f"{m:32s} | " + " | ".join(vals))


if __name__ == "__main__":
    main()
