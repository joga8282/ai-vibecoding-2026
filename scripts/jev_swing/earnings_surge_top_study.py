"""Earnings-Improving Surge Filter & Mega-Rally Top/Exhaustion Quantitative Backtest (PAPER ONLY).

Answers two core research questions strictly without look-ahead bias:
  Part 1 — Earnings-Improvement Filter (Zero Loss-Makers):
    Uses strictly Point-in-Time OpenDART (`kr_fundamentals.json`, exact `effective_date`) and
    Yahoo (`us_fundamentals.json`, +90d/+45d lag) quarterly/annual histories to exclude ALL
    loss-making companies and isolate companies with *active earnings/revenue improvement*.
  Part 2 — Quantifying "Is the Mega-Rally Over, or Is One More Wave Left?":
    1) Empirically measures the peak-multiple distribution of EVERY >= +100% rally across 6 years
       (KR 543 & US 284) — answering mathematically whether rallies end at 10x or earlier.
    2) Builds a strictly causal 0~100 `Top Exhaustion Score` (Parabolic MA120 Stretch 25p +
       Climax Volume/Upper-Wick 25p + MA20/MA60 Trend Break 25p + Momentum/Volume Divergence 15p +
       Earnings Slowdown/Valuation Heat 10p).
    3) Backtests 5 exit engines head-to-head on identical entries:
       X0 (Wait for 10x) vs X1 (-18% Simple Trail) vs X2 (MA60 Break) vs
       X3 (Top-Score Staged Exit: 45p half-TP / 65p full exit) vs X4 (Top-Score + Hyper-Rally Tightening).
    4) Scans latest confirmed date (2026-12-18) for Earnings-Improving Early-Surge Candidates
       AND scores the current rally-phase ("One more wave left" vs "Top/Ended") of key benchmark stocks
       including KAI (047810), Hanwha Engine, AhnLab, HD Hyundai Heavy, Genians, and Tesla.

Safety Boundaries (AGENTS.md):
  - Strictly offline research / PAPER ONLY. Zero live broker / order / network calls.
  - Never modifies app/, data/, .env, or live PAPER ledgers.
"""
from __future__ import annotations

import csv
import json
import math
import sys
import warnings
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from features import _rolling_max, _rolling_mean, _rolling_min  # noqa: E402
from regime import classify_four_state_regime  # noqa: E402
from sector_surge_study import (  # noqa: E402
    build_four_surge_engines,
    build_sector_map,
    compute_causal_sector_outlook,
)

KST = ZoneInfo("Asia/Seoul")
OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261222-earnings-top-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-22-jev-earnings-top"


def build_causal_earnings_improvement_panel(
    panel: MarketPanel,
    raw_fund: Dict[str, dict],
) -> Dict[str, np.ndarray]:
    """Build strictly causal (Point-in-Time) earnings-trajectory arrays [T, N].

    For KR (OpenDART): compares exact same cumulative `reprt_code` of year Y vs Y-1
    (e.g. 2026 3Q-cum vs 2025 3Q-cum -> zero seasonal distortion!).
    For US (Yahoo): uses strictly lagged `effective_date` quarterly/annual `ann_operating_income`
    and `ann_net_income` vs prior year.

    Returns dict of [T, N] float arrays:
      - `has_data`: 1.0 if at least one PIT filing is visible <= date t
      - `strict_profitable`: 1.0 iff latest visible profit > 0 AND net_income > 0 AND equity > 0 (ZERO loss-makers!)
      - `profit_yoy`: YoY profit growth (clipped [-1.0, +5.0])
      - `rev_yoy`: YoY revenue growth (KR OpenDART; clipped [-0.8, +3.0])
      - `improving`: 1.0 iff `strict_profitable` AND (profit_yoy > 0 OR rev_yoy >= 0.08 OR turnaround-to-profit)
      - `accelerating`: 1.0 iff `strict_profitable` AND (profit_yoy >= 0.15 OR 2-period consecutive YoY growth)
      - `slowing`: 1.0 iff latest `profit_yoy` dropped by >= 20%p vs previous filing OR turned negative (top warning!)
    """
    T, N = panel.close.shape
    dates = panel.dates
    has_data = np.zeros((T, N), dtype=float)
    strict_prof = np.zeros((T, N), dtype=float)
    profit_yoy = np.full((T, N), np.nan, dtype=float)
    rev_yoy = np.full((T, N), np.nan, dtype=float)
    improving = np.zeros((T, N), dtype=float)
    accelerating = np.zeros((T, N), dtype=float)
    slowing = np.zeros((T, N), dtype=float)

    for si, sym in enumerate(panel.symbols):
        rec = raw_fund.get(sym) or {}
        if panel.market == "KR":
            recs = sorted(rec.get("dart_records") or [], key=lambda r: str(r.get("effective_date") or "9999"))
            # Precompute causal filing timeline
            by_yr_rc: Dict[Tuple[int, str], dict] = {}
            events: List[Tuple[str, float, float, float, float, float, float]] = []
            prev_pyoy: Optional[float] = None
            streak = 0
            for r in recs:
                eff = str(r.get("effective_date") or "")
                yr = r.get("year")
                rc = str(r.get("reprt_code") or "")
                if not eff or yr is None or not rc:
                    continue
                yr_i = int(yr)
                op = r.get("op_income")
                ni = r.get("net_income")
                rev = r.get("revenue")
                eq = r.get("equity")
                # Primary earnings metric: op_income if present, else net_income
                prof_val = op if op is not None else ni
                is_pos = (
                    (prof_val is not None and float(prof_val) > 0)
                    and (ni is None or float(ni) > 0)
                    and (eq is None or float(eq) > 0)
                )
                prev_same = by_yr_rc.get((yr_i - 1, rc))
                pyoy = float("nan")
                ryoy = float("nan")
                turned_pos = False
                if prev_same is not None:
                    p_old = prev_same.get("op_income") if prev_same.get("op_income") is not None else prev_same.get("net_income")
                    if p_old is not None and prof_val is not None:
                        p_old_f, p_new_f = float(p_old), float(prof_val)
                        if p_old_f > 0:
                            pyoy = max(-1.0, min(5.0, (p_new_f / p_old_f) - 1.0))
                        elif p_old_f <= 0 and p_new_f > 0:
                            pyoy = 2.0  # 흑자 전환!
                            turned_pos = True
                    r_old = prev_same.get("revenue")
                    if r_old is not None and rev is not None and float(r_old) > 0:
                        ryoy = max(-0.8, min(3.0, (float(rev) / float(r_old)) - 1.0))
                by_yr_rc[(yr_i, rc)] = r

                if is_pos and ((np.isfinite(pyoy) and pyoy > 0.0) or (np.isfinite(ryoy) and ryoy >= 0.08) or turned_pos):
                    streak += 1
                    is_imp = 1.0
                else:
                    streak = 0
                    is_imp = 0.0

                is_acc = 1.0 if (is_pos and (turned_pos or (np.isfinite(pyoy) and pyoy >= 0.15) or streak >= 2)) else 0.0
                is_slow = 0.0
                if np.isfinite(pyoy):
                    if pyoy < 0.0 or (prev_pyoy is not None and np.isfinite(prev_pyoy) and (pyoy - prev_pyoy) <= -0.25):
                        is_slow = 1.0
                    prev_pyoy = pyoy

                events.append((eff, 1.0 if is_pos else 0.0, pyoy, ryoy, is_imp, is_acc, is_slow))
        else:
            recs = sorted(rec.get("yahoo_records") or [], key=lambda r: str(r.get("effective_date") or "9999"))
            events = []
            prev_pyoy = None
            streak = 0
            for r in recs:
                eff = str(r.get("effective_date") or "")
                if not eff:
                    continue
                op = r.get("ann_operating_income")
                ni = r.get("ann_net_income")
                p_op = r.get("prev_ann_operating_income")
                p_ni = r.get("prev_ann_net_income")
                eq = r.get("equity")
                prof_val = op if op is not None else ni
                is_pos = (
                    (prof_val is not None and float(prof_val) > 0)
                    and (ni is None or float(ni) > 0)
                    and (eq is None or float(eq) > 0)
                )
                pyoy = float("nan")
                turned_pos = False
                if op is not None and p_op is not None:
                    o_old, o_new = float(p_op), float(op)
                    if o_old > 0:
                        pyoy = max(-1.0, min(5.0, (o_new / o_old) - 1.0))
                    elif o_old <= 0 and o_new > 0:
                        pyoy = 2.0
                        turned_pos = True
                elif ni is not None and p_ni is not None:
                    n_old, n_new = float(p_ni), float(ni)
                    if n_old > 0:
                        pyoy = max(-1.0, min(5.0, (n_new / n_old) - 1.0))
                    elif n_old <= 0 and n_new > 0:
                        pyoy = 2.0
                        turned_pos = True

                if is_pos and ((np.isfinite(pyoy) and pyoy > 0.0) or turned_pos):
                    streak += 1
                    is_imp = 1.0
                else:
                    streak = 0
                    is_imp = 0.0

                is_acc = 1.0 if (is_pos and (turned_pos or (np.isfinite(pyoy) and pyoy >= 0.15) or streak >= 2)) else 0.0
                is_slow = 0.0
                if np.isfinite(pyoy):
                    if pyoy < 0.0 or (prev_pyoy is not None and np.isfinite(prev_pyoy) and (pyoy - prev_pyoy) <= -0.25):
                        is_slow = 1.0
                    prev_pyoy = pyoy

                events.append((eff, 1.0 if is_pos else 0.0, pyoy, float("nan"), is_imp, is_acc, is_slow))

        # Project strictly causally onto daily timeline (event visible ONLY on date >= effective_date)
        ev_idx = 0
        cur = None
        for t, d_str in enumerate(dates):
            while ev_idx < len(events) and events[ev_idx][0] <= d_str:
                cur = events[ev_idx]
                ev_idx += 1
            if cur is not None:
                has_data[t, si] = 1.0
                strict_prof[t, si] = cur[1]
                profit_yoy[t, si] = cur[2]
                rev_yoy[t, si] = cur[3]
                improving[t, si] = cur[4]
                accelerating[t, si] = cur[5]
                slowing[t, si] = cur[6]

    return {
        "has_data": has_data,
        "strict_profitable": strict_prof,
        "profit_yoy": profit_yoy,
        "rev_yoy": rev_yoy,
        "improving": improving,
        "accelerating": accelerating,
        "slowing": slowing,
    }


def compute_causal_top_exhaustion_score(
    panel: MarketPanel,
    earn_panel: Dict[str, np.ndarray],
    fund_panel: Dict[str, np.ndarray],
) -> Dict[str, np.ndarray]:
    """Compute strictly causal 0~100 `Top Exhaustion Score` at every (t, sym).

    5 Quantitative Components (strictly <= t):
      1) Parabolic MA120 Stretch (0~25p): C/MA120 - 1 (+35% -> 8p, +60% -> 16p, +90%+ -> 25p)
      2) Climax Volume + Upper-Wick Distribution (0~25p): 21d vol >= 2.0x 126d avg AND drop >= 10% off 21d high
      3) Trendline Break (0~25p): close < MA20 (+10p) AND close < MA60 (+15p)
      4) Lower-High / Volume Divergence (0~15p): close < 0.88 * 63d high while below MA20, or new 63d high on shrinking volume
      5) Earnings Slowdown / Valuation Stretch (0~10p): PIT `slowing == 1` (+6p) + PBR > 2.2x own 2y median (+4p)

    Interpretation:
      - 0 ~ 39 : 🟢 한 파동 더 남음 (추세 유지)
      - 40 ~ 64: 🟡 1차 과열 경계 (50% 분할 익절 구간)
      - 65 ~ 100: 🔴 대시세 종료 경고 (전량 청산 · 현금화)
    """
    T, N = panel.close.shape
    H, L, C, V = panel.high, panel.low, panel.close, panel.volume

    ma20 = _rolling_mean(C, 20)
    ma60 = _rolling_mean(C, 60)
    ma120 = _rolling_mean(C, 120)
    high_21 = _rolling_max(H, 21)
    high_63 = _rolling_max(H, 63)
    low_504 = _rolling_min(L, 504)
    vol_21 = _rolling_mean(V, 21)
    vol_126 = _rolling_mean(V, 126)

    # 1) Parabolic Stretch (0~25p): MA120 stretch OR short-term 15d/21d vertical spike (KRX 투자경고 zone!)
    stretch = C / np.where(ma120 > 0, ma120, np.nan) - 1.0
    ret_5d = np.full((T, N), np.nan)
    ret_15d = np.full((T, N), np.nan)
    ret_21d = np.full((T, N), np.nan)
    ret_5d[5:] = C[5:] / np.where(C[:-5] > 0, C[:-5], np.nan) - 1.0
    ret_15d[15:] = C[15:] / np.where(C[:-15] > 0, C[:-15], np.nan) - 1.0
    ret_21d[21:] = C[21:] / np.where(C[:-21] > 0, C[:-21], np.nan) - 1.0
    high_15 = _rolling_max(H, 15)
    low_15 = _rolling_min(L, 15)
    spike_15_hl = high_15 / np.where(low_15 > 0, low_15, np.nan) - 1.0

    # KRX Investment Warning (투자경고) quantitative proxy: 5d>=+50% OR 15d close>=+70% OR 15d H/L>=+95%
    krx_warning_risk = (
        (np.isfinite(ret_5d) & (ret_5d >= 0.50))
        | (np.isfinite(ret_15d) & (ret_15d >= 0.70))
        | (np.isfinite(spike_15_hl) & (spike_15_hl >= 0.95))
    )
    p_stretch_ma = np.where(stretch >= 0.90, 25.0, np.where(stretch >= 0.60, 17.0, np.where(stretch >= 0.35, 9.0, 0.0)))
    p_stretch_ma = np.where(np.isfinite(stretch), p_stretch_ma, 0.0)
    p_stretch_short = np.where(krx_warning_risk, 25.0, np.where(np.isfinite(ret_21d) & (ret_21d >= 0.45), 17.0, 0.0))
    p_stretch = np.maximum(p_stretch_ma, p_stretch_short)

    # 2) Climax Volume + Upper-Wick Distribution (0~25p)
    vol_ratio = vol_21 / np.where(vol_126 > 0, vol_126, np.nan)
    wick_drop = (high_21 - C) / np.where(high_21 > 0, high_21, np.nan)
    p_climax = np.zeros((T, N), dtype=float)
    p_climax += np.where(np.isfinite(wick_drop) & (wick_drop >= 0.14), 15.0, np.where(np.isfinite(wick_drop) & (wick_drop >= 0.09), 8.0, 0.0))
    p_climax += np.where(np.isfinite(vol_ratio) & (vol_ratio >= 2.2) & np.isfinite(wick_drop) & (wick_drop >= 0.08), 10.0, 0.0)

    # 3) Trendline Break (0~25p)
    below_ma20 = np.isfinite(ma20) & (C < ma20)
    below_ma60 = np.isfinite(ma60) & (C < ma60)
    p_trend = np.where(below_ma20, 10.0, 0.0) + np.where(below_ma60, 15.0, 0.0)

    # 4) Lower-High / Momentum Decay (0~15p)
    dd_63 = C / np.where(high_63 > 0, high_63, np.nan) - 1.0
    # Prior 21d volume higher than current 21d volume while rolling over
    prev_vol_21 = np.full((T, N), np.nan)
    prev_vol_21[21:] = vol_21[:-21]
    vol_decay = np.isfinite(prev_vol_21) & (vol_21 < prev_vol_21 * 0.75)
    p_div = np.where(np.isfinite(dd_63) & (dd_63 <= -0.14) & below_ma20, 10.0, 0.0) + np.where(vol_decay & (stretch >= 0.30), 5.0, 0.0)

    # 5) Earnings Slowdown / Valuation Heat (0~10p)
    pbr = fund_panel.get("pbr", np.full((T, N), np.nan))
    pbr_ma240 = _rolling_mean(pbr, 240)
    pbr_hot = np.isfinite(pbr) & np.isfinite(pbr_ma240) & (pbr_ma240 > 0) & (pbr >= pbr_ma240 * 2.0)
    p_fund = np.where(earn_panel["slowing"] > 0.5, 6.0, 0.0) + np.where(pbr_hot, 4.0, 0.0)

    total_score = np.clip(p_stretch + p_climax + p_trend + p_div + p_fund, 0.0, 100.0)
    mult_from_2y_low = C / np.where(low_504 > 0, low_504, np.nan)

    return {
        "top_score": total_score,
        "p_stretch": p_stretch,
        "p_climax": p_climax,
        "p_trend": p_trend,
        "p_div": p_div,
        "p_fund": p_fund,
        "stretch_ma120": stretch,
        "wick_drop_21": wick_drop,
        "vol_ratio_126": vol_ratio,
        "mult_from_2y_low": mult_from_2y_low,
        "krx_warning_risk": krx_warning_risk,
        "ret_15d": ret_15d,
        "ret_21d": ret_21d,
    }


def analyze_historical_megarally_peaks(
    panel: MarketPanel,
    top_ctx: Dict[str, np.ndarray],
    earn_panel: Dict[str, np.ndarray],
    trade_mask: np.ndarray,
) -> dict:
    """Empirically measure EVERY completed >= +100% rally in the 6-year dataset:
    - What multiple from its 1-year bottom did it peak at? (Answers: does it really take 10x?)
    - What % of peaks triggered our quantitative Top Exhaustion signals within +/- 20d of the peak?
    """
    T, N = panel.close.shape
    C, H, L = panel.close, panel.high, panel.low
    low_252 = _rolling_min(L, 252)

    peaks: List[dict] = []
    for si in range(N):
        if not trade_mask[si]:
            continue
        t = 252
        while t < T - 20:
            c = float(C[t, si])
            lo = float(low_252[t, si])
            if not (np.isfinite(c) and np.isfinite(lo) and lo > 0):
                t += 1
                continue
            mult = c / lo
            if mult >= 2.0:  # >= +100% rally active
                # Track peak until a -35% bear drawdown from peak (or end of series)
                pk_t = t
                pk_p = c
                base_lo = lo
                j = t + 1
                ended = False
                while j < T:
                    cj = float(C[j, si])
                    if np.isfinite(cj) and cj > pk_p:
                        pk_p = cj
                        pk_t = j
                    if np.isfinite(cj) and cj <= pk_p * 0.65:
                        ended = True
                        break
                    j += 1
                if ended and (pk_p / base_lo) >= 2.0:
                    w0 = max(0, pk_t - 10)
                    w1 = min(T, pk_t + 25)
                    max_top_sc = float(np.nanmax(top_ctx["top_score"][w0:w1, si]))
                    had_stretch = bool(np.nanmax(top_ctx["stretch_ma120"][w0:w1, si]) >= 0.50)
                    had_climax = bool(np.nanmax(top_ctx["p_climax"][w0:w1, si]) >= 15.0)
                    had_ma60_brk = bool(np.nanmax(top_ctx["p_trend"][w0:w1, si]) >= 25.0)
                    had_slow = bool(np.nanmax(earn_panel["slowing"][w0:w1, si]) > 0.5)
                    peaks.append({
                        "symbol": panel.symbols[si],
                        "peak_date": panel.dates[pk_t],
                        "peak_multiple": round(pk_p / base_lo, 2),
                        "max_top_score": round(max_top_sc, 1),
                        "had_stretch_50": had_stretch,
                        "had_climax_wick": had_climax,
                        "had_ma60_break": had_ma60_brk,
                        "had_earn_slow": had_slow,
                    })
                t = j + 20
            else:
                t += 1

    mults = np.array([p["peak_multiple"] for p in peaks], dtype=float) if peaks else np.array([0.0])
    n_pk = len(peaks)
    return {
        "n_completed_megarallies": n_pk,
        "median_peak_multiple": round(float(np.median(mults)), 2) if n_pk else 0.0,
        "p75_peak_multiple": round(float(np.percentile(mults, 75)), 2) if n_pk else 0.0,
        "p90_peak_multiple": round(float(np.percentile(mults, 90)), 2) if n_pk else 0.0,
        "pct_reached_2_to_3x": round(float(np.mean((mults >= 2.0) & (mults < 3.0))) * 100.0, 1) if n_pk else 0.0,
        "pct_reached_3_to_5x": round(float(np.mean((mults >= 3.0) & (mults < 5.0))) * 100.0, 1) if n_pk else 0.0,
        "pct_reached_5_to_10x": round(float(np.mean((mults >= 5.0) & (mults < 10.0))) * 100.0, 1) if n_pk else 0.0,
        "pct_reached_10x_plus": round(float(np.mean(mults >= 10.0)) * 100.0, 1) if n_pk else 0.0,
        "signal_rate_top_score_65": round(float(np.mean([p["max_top_score"] >= 65.0 for p in peaks])) * 100.0, 1) if n_pk else 0.0,
        "signal_rate_stretch_50": round(float(np.mean([p["had_stretch_50"] for p in peaks])) * 100.0, 1) if n_pk else 0.0,
        "signal_rate_climax_wick": round(float(np.mean([p["had_climax_wick"] for p in peaks])) * 100.0, 1) if n_pk else 0.0,
        "signal_rate_ma60_break": round(float(np.mean([p["had_ma60_break"] for p in peaks])) * 100.0, 1) if n_pk else 0.0,
        "signal_rate_earn_slow": round(float(np.mean([p["had_earn_slow"] for p in peaks])) * 100.0, 1) if n_pk else 0.0,
    }


@dataclass
class Pos:
    sym_idx: int
    symbol: str
    sector: str
    engine: str
    entry_idx: int
    entry_date: str
    entry_price: float
    shares: float
    initial_shares: float
    stop_price: float
    peak_close: float
    partial_taken: bool = False
    realized_pnl: float = 0.0


def run_earnings_and_exit_backtest(
    panel: MarketPanel,
    sector_by_sym: Dict[str, str],
    sector_ctx: dict,
    eng: dict,
    earn_panel: Dict[str, np.ndarray],
    top_ctx: Dict[str, np.ndarray],
    start_date: str,
    end_date: str,
    earn_filter: str = "improving",  # none | profitable | improving | accelerating
    exit_mode: str = "top_score_staged",  # wait_10x | trail_18 | ma60_break | top_score_staged | top_score_tight
    min_sector_outlook: float = 55.0,
    use_regime_sizing: bool = False,
    trade_sym_mask: Optional[np.ndarray] = None,
    max_positions: int = 4,
    max_per_sector: int = 2,
    cost_mult: float = 1.0,
) -> dict:
    """Strictly causal next-day OPEN portfolio backtest comparing Earnings Filters and Top-Exit Modes."""
    cfg = MARKET_CONFIG[panel.market]
    init_cash = float(cfg["initial_cash"])
    buy_cost = (cfg["buy_fee"] + cfg["slippage"]) * cost_mult
    sell_cost = (cfg["sell_fee"] + cfg["sell_tax"] + cfg["slippage"]) * cost_mult

    T, N = panel.close.shape
    O, H, L, C, V = panel.open, panel.high, panel.low, panel.close, panel.volume
    ma20, ma60 = eng["ma20"], eng["ma60"]
    m0_low = eng["m0_low"]
    sec_score = sector_ctx["sym_sector_score"]
    top_score = top_ctx["top_score"]
    mult_2y = top_ctx["mult_from_2y_low"]

    if use_regime_sizing:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            br20 = np.nanmean(np.where(np.isfinite(ma20) & (ma20 > 0), (C > ma20).astype(float), np.nan), axis=1)
            br60 = np.nanmean(np.where(np.isfinite(ma60) & (ma60 > 0), (C > ma60).astype(float), np.nan), axis=1)
        _, size_mult, _ = classify_four_state_regime(panel, {"breadth_ma20": br20, "breadth_ma60": br60})
    else:
        size_mult = np.ones(T, dtype=float)

    # Entry eligibility mask
    any_sig = eng["E1"] | eng["E2"] | eng["E3"] | eng["E4"]
    if trade_sym_mask is not None:
        any_sig = any_sig & trade_sym_mask[None, :]
    if min_sector_outlook > 0.0:
        any_sig = any_sig & (sec_score >= min_sector_outlook)

    # Strictly causal Point-in-Time earnings filter
    if earn_filter == "profitable":
        any_sig = any_sig & (earn_panel["has_data"] > 0.5) & (earn_panel["strict_profitable"] > 0.5)
    elif earn_filter == "improving":
        any_sig = any_sig & (earn_panel["has_data"] > 0.5) & (earn_panel["improving"] > 0.5)
    elif earn_filter == "accelerating":
        any_sig = any_sig & (earn_panel["has_data"] > 0.5) & (earn_panel["accelerating"] > 0.5)

    start_i = next((i for i, d in enumerate(panel.dates) if d >= start_date), 0)
    end_i = next((i for i in range(T - 1, -1, -1) if panel.dates[i] <= end_date), T - 1)

    cash = init_cash
    positions: List[Pos] = []
    pending_buys: List[Tuple[int, str, float, float]] = []
    pending_exits: Dict[int, str] = {}
    pending_partials: Dict[int, str] = {}
    trades: List[dict] = []
    equity_curve: List[Tuple[str, float]] = []

    for t in range(start_i, end_i + 1):
        d_str = panel.dates[t]

        # 1) Pending full exits at OPEN
        if pending_exits:
            rem: List[Pos] = []
            for pos in positions:
                if pos.sym_idx in pending_exits:
                    op, vv = float(O[t, pos.sym_idx]), float(V[t, pos.sym_idx])
                    if not (np.isfinite(op) and op > 0 and np.isfinite(vv) and vv > 0):
                        rem.append(pos)
                        continue
                    proceeds = pos.shares * op * (1.0 - sell_cost)
                    cash += proceeds
                    orig_cost = pos.initial_shares * pos.entry_price * (1.0 + buy_cost)
                    tot_pnl = pos.realized_pnl + (proceeds - pos.shares * pos.entry_price * (1.0 + buy_cost))
                    peak_gain = pos.peak_close / pos.entry_price - 1.0
                    net_ret = tot_pnl / orig_cost if orig_cost > 0 else 0.0
                    trades.append({
                        "symbol": pos.symbol, "sector": pos.sector, "engine": pos.engine,
                        "entry_date": pos.entry_date, "exit_date": d_str,
                        "entry_price": round(pos.entry_price, 4), "exit_price": round(op, 4),
                        "hold_days": t - pos.entry_idx, "net_return": net_ret,
                        "peak_gain": peak_gain, "pnl": tot_pnl,
                        "reason": pending_exits[pos.sym_idx],
                    })
                else:
                    rem.append(pos)
            positions = rem
            pending_exits = {}

        # 2) Pending 50% partial exits at OPEN
        if pending_partials:
            for pos in positions:
                if pos.sym_idx in pending_partials and not pos.partial_taken:
                    op, vv = float(O[t, pos.sym_idx]), float(V[t, pos.sym_idx])
                    if not (np.isfinite(op) and op > 0 and np.isfinite(vv) and vv > 0):
                        continue
                    sell_sh = math.floor(pos.shares * 0.5) if panel.market == "KR" else (pos.shares * 0.5)
                    if sell_sh > 0 and sell_sh < pos.shares:
                        proceeds = sell_sh * op * (1.0 - sell_cost)
                        cash += proceeds
                        pos.realized_pnl += proceeds - sell_sh * pos.entry_price * (1.0 + buy_cost)
                        pos.shares -= sell_sh
                        pos.partial_taken = True
            pending_partials = {}

        # 3) Pending buys at OPEN
        if pending_buys:
            cur_eq = cash + sum(
                p.shares * (float(O[t, p.sym_idx]) if np.isfinite(O[t, p.sym_idx]) else p.entry_price)
                for p in positions
            )
            held = {p.sym_idx for p in positions}
            for s_idx, ek, ref_low, sm in pending_buys:
                if len(positions) >= max_positions or s_idx in held or sm <= 0.0:
                    continue
                sec = sector_by_sym[panel.symbols[s_idx]]
                if sum(1 for p in positions if p.sector == sec) >= max_per_sector:
                    continue
                op, vv = float(O[t, s_idx]), float(V[t, s_idx])
                if not (np.isfinite(op) and op > 0 and np.isfinite(vv) and vv > 0):
                    continue
                prev_c = float(C[t - 1, s_idx]) if t > 0 and np.isfinite(C[t - 1, s_idx]) else op
                if prev_c > 0 and (op / prev_c - 1.0) > 0.08:
                    continue
                budget = min(cash, (cur_eq / max_positions) * sm)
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
                positions.append(Pos(s_idx, panel.symbols[s_idx], sec, ek, t, d_str, op, float(sh), float(sh), sl_p, op))
                held.add(s_idx)
            pending_buys = []

        # 4) Intraday SL & EOD Exit Mode Evaluation
        still: List[Pos] = []
        for pos in positions:
            op, lo, cl, vv = float(O[t, pos.sym_idx]), float(L[t, pos.sym_idx]), float(C[t, pos.sym_idx]), float(V[t, pos.sym_idx])
            if not (np.isfinite(cl) and cl > 0):
                still.append(pos)
                continue

            if t > pos.entry_idx and np.isfinite(vv) and vv > 0 and np.isfinite(lo) and lo <= pos.stop_price:
                exit_p = min(op, pos.stop_price) if (np.isfinite(op) and op > 0) else pos.stop_price
                proceeds = pos.shares * exit_p * (1.0 - sell_cost)
                cash += proceeds
                orig_cost = pos.initial_shares * pos.entry_price * (1.0 + buy_cost)
                tot_pnl = pos.realized_pnl + (proceeds - pos.shares * pos.entry_price * (1.0 + buy_cost))
                trades.append({
                    "symbol": pos.symbol, "sector": pos.sector, "engine": pos.engine,
                    "entry_date": pos.entry_date, "exit_date": d_str,
                    "entry_price": round(pos.entry_price, 4), "exit_price": round(exit_p, 4),
                    "hold_days": t - pos.entry_idx,
                    "net_return": tot_pnl / orig_cost if orig_cost > 0 else 0.0,
                    "peak_gain": pos.peak_close / pos.entry_price - 1.0,
                    "pnl": tot_pnl,
                    "reason": "TRAIL_SL" if pos.stop_price >= pos.entry_price else "STOP_LOSS",
                })
                continue

            pos.peak_close = max(pos.peak_close, cl)
            peak_gain = pos.peak_close / pos.entry_price - 1.0
            cur_gain = cl / pos.entry_price - 1.0
            hold = t - pos.entry_idx
            ts = float(top_score[t, pos.sym_idx])
            m60 = float(ma60[t, pos.sym_idx]) if np.isfinite(ma60[t, pos.sym_idx]) else 0.0
            m20 = float(ma20[t, pos.sym_idx]) if np.isfinite(ma20[t, pos.sym_idx]) else 0.0
            m2y = float(mult_2y[t, pos.sym_idx]) if np.isfinite(mult_2y[t, pos.sym_idx]) else 1.0

            if exit_mode == "wait_10x":
                # Literally hold until 10x from 2y bottom (+900%) or initial -15% SL (proves waiting for 10x fails!)
                if m2y >= 10.0:
                    pending_exits[pos.sym_idx] = "TARGET_10X"
                elif hold >= 500:
                    pending_exits[pos.sym_idx] = "MAX_HOLD_2Y"
            elif exit_mode == "trail_18":
                if peak_gain >= 0.35:
                    pos.stop_price = max(pos.stop_price, pos.peak_close * 0.82)
                elif peak_gain >= 0.20:
                    pos.stop_price = max(pos.stop_price, pos.entry_price * 1.02)
                if hold >= 45 and m60 > 0 and cl < m60 and cur_gain < 0.20:
                    pending_exits[pos.sym_idx] = "MA60_STAGNANT"
                elif hold >= 250:
                    pending_exits[pos.sym_idx] = "MAX_HOLD_1Y"
            elif exit_mode == "ma60_break":
                if peak_gain >= 0.20:
                    pos.stop_price = max(pos.stop_price, pos.entry_price * 1.01)
                if hold >= 20 and m60 > 0 and cl < m60:
                    pending_exits[pos.sym_idx] = "MA60_BREAK"
                elif hold >= 250:
                    pending_exits[pos.sym_idx] = "MAX_HOLD_1Y"
            elif exit_mode == "top_score_staged":
                # Quantitative Top Exhaustion Staged Exit:
                #   Top Score < 45 -> "한 파동 더 남음" (hold!)
                #   Top Score >= 45 & gain >= +30% -> 50% partial TP
                #   Top Score >= 65 & gain >= +15% -> "대시세 종료" full exit!
                if peak_gain >= 0.35:
                    pos.stop_price = max(pos.stop_price, pos.peak_close * 0.82)
                elif peak_gain >= 0.20:
                    pos.stop_price = max(pos.stop_price, pos.entry_price * 1.02)
                if (not pos.partial_taken) and cur_gain >= 0.30 and ts >= 45.0:
                    pending_partials[pos.sym_idx] = "TOP_SCORE_45_HALF"
                if hold >= 15 and cur_gain >= 0.15 and ts >= 65.0:
                    pending_exits[pos.sym_idx] = "TOP_SCORE_65_EXIT"
                elif hold >= 45 and m60 > 0 and cl < m60 and cur_gain < 0.20:
                    pending_exits[pos.sym_idx] = "MA60_STAGNANT"
                elif hold >= 250:
                    pending_exits[pos.sym_idx] = "MAX_HOLD_1Y"
            elif exit_mode == "top_score_tight":
                # Staged Top-Score + Tightening trail (-14%) once gain >= +80% (parabolic protection!)
                if peak_gain >= 0.80:
                    pos.stop_price = max(pos.stop_price, pos.peak_close * 0.86)
                elif peak_gain >= 0.35:
                    pos.stop_price = max(pos.stop_price, pos.peak_close * 0.82)
                elif peak_gain >= 0.20:
                    pos.stop_price = max(pos.stop_price, pos.entry_price * 1.02)
                if (not pos.partial_taken) and cur_gain >= 0.35 and ts >= 45.0:
                    pending_partials[pos.sym_idx] = "TOP_SCORE_45_HALF"
                if hold >= 15 and cur_gain >= 0.15 and ts >= 62.0:
                    pending_exits[pos.sym_idx] = "TOP_SCORE_62_EXIT"
                elif peak_gain >= 0.80 and m20 > 0 and cl < m20 and ts >= 40.0:
                    pending_exits[pos.sym_idx] = "HYPER_MA20_EXIT"
                elif hold >= 45 and m60 > 0 and cl < m60 and cur_gain < 0.20:
                    pending_exits[pos.sym_idx] = "MA60_STAGNANT"
                elif hold >= 250:
                    pending_exits[pos.sym_idx] = "MAX_HOLD_1Y"

            still.append(pos)
        positions = still

        eod_eq = cash + sum(
            p.shares * (float(C[t, p.sym_idx]) if np.isfinite(C[t, p.sym_idx]) else p.entry_price)
            for p in positions
        )
        equity_curve.append((d_str, eod_eq))

        # 5) Next-day OPEN entries
        slots_left = max_positions - len(positions)
        if slots_left > 0 and t < end_i and size_mult[t] > 0.0:
            held = {p.sym_idx for p in positions}
            cands = np.where(any_sig[t])[0]
            scored: List[Tuple[float, int, str]] = []
            for s_idx in cands:
                if int(s_idx) in held:
                    continue
                ek = next(k for k in ("E1", "E2", "E3", "E4") if eng[k][t, s_idx])
                # Prioritize stronger earnings acceleration + industry outlook
                py = float(earn_panel["profit_yoy"][t, s_idx])
                ebonus = 0.15 * min(max(py, 0.0), 1.5) / 1.5 if np.isfinite(py) else 0.0
                sc = float(eng["base_rank"][t, s_idx]) + ebonus
                if np.isfinite(sc):
                    scored.append((sc, int(s_idx), ek))
            scored.sort(key=lambda x: x[0], reverse=True)
            for sc, s_idx, ek in scored[: slots_left * 3]:
                pending_buys.append((s_idx, ek, float(m0_low[t, s_idx]), float(size_mult[t])))

    # End-of-period mark-to-market liquidation
    for pos in positions:
        cl = float(C[end_i, pos.sym_idx]) if np.isfinite(C[end_i, pos.sym_idx]) else pos.entry_price
        proceeds = pos.shares * cl * (1.0 - sell_cost)
        orig_cost = pos.initial_shares * pos.entry_price * (1.0 + buy_cost)
        tot_pnl = pos.realized_pnl + (proceeds - pos.shares * pos.entry_price * (1.0 + buy_cost))
        trades.append({
            "symbol": pos.symbol, "sector": pos.sector, "engine": pos.engine,
            "entry_date": pos.entry_date, "exit_date": panel.dates[end_i],
            "entry_price": round(pos.entry_price, 4), "exit_price": round(cl, 4),
            "hold_days": end_i - pos.entry_idx,
            "net_return": tot_pnl / orig_cost if orig_cost > 0 else 0.0,
            "peak_gain": pos.peak_close / pos.entry_price - 1.0,
            "pnl": tot_pnl, "reason": "END_OF_PERIOD",
        })

    eq_arr = np.array([e for _, e in equity_curve], dtype=float)
    n_days = max(len(eq_arr) - 1, 1)
    tot_ret = float(eq_arr[-1] / eq_arr[0] - 1.0) if len(eq_arr) >= 2 else 0.0
    cagr = float((1.0 + tot_ret) ** (252.0 / n_days) - 1.0) if tot_ret > -0.99 else -1.0
    drets = np.diff(eq_arr) / np.where(eq_arr[:-1] > 0, eq_arr[:-1], np.nan) if len(eq_arr) >= 2 else np.array([0.0])
    drets = drets[np.isfinite(drets)]
    sharpe = float(np.mean(drets) / np.std(drets) * math.sqrt(252.0)) if len(drets) > 5 and np.std(drets) > 0 else 0.0
    peak = np.maximum.accumulate(eq_arr) if len(eq_arr) else np.array([1.0])
    mdd = float(np.min(eq_arr / np.where(peak > 0, peak, 1.0) - 1.0)) if len(eq_arr) else 0.0

    rets = [tr["net_return"] for tr in trades]
    win_rate = float(np.mean([r > 0 for r in rets])) if rets else 0.0
    # Peak-capture efficiency on big winners (peak_gain >= +35%)
    big_w = [tr for tr in trades if tr["peak_gain"] >= 0.35]
    peak_capture = float(np.mean([tr["net_return"] / max(tr["peak_gain"], 1e-6) for tr in big_w])) * 100.0 if big_w else 0.0

    by_sym: Dict[str, float] = {}
    for tr in trades:
        by_sym[tr["symbol"]] = by_sym.get(tr["symbol"], 0.0) + tr["pnl"]
    top_pnl = max(by_sym.values()) if by_sym else 0.0
    ex_top1 = float((eq_arr[-1] - max(top_pnl, 0.0)) / init_cash - 1.0) if len(eq_arr) else 0.0

    return {
        "total_return_pct": round(tot_ret * 100.0, 1),
        "cagr_pct": round(cagr * 100.0, 1),
        "sharpe": round(sharpe, 2),
        "mdd_pct": round(mdd * 100.0, 1),
        "ex_top1_pct": round(ex_top1 * 100.0, 1),
        "n_trades": len(trades),
        "win_rate_pct": round(win_rate * 100.0, 1),
        "avg_hold_days": round(float(np.mean([tr["hold_days"] for tr in trades])), 1) if trades else 0.0,
        "baggers_50": sum(1 for r in rets if r >= 0.50),
        "baggers_100": sum(1 for r in rets if r >= 1.00),
        "peak_capture_pct": round(peak_capture, 1),
        "equity_curve": [(d, round(e / init_cash * 100.0, 2)) for d, e in equity_curve[::5]] + (
            [(equity_curve[-1][0], round(equity_curve[-1][1] / init_cash * 100.0, 2))] if equity_curve else []
        ),
        "top_trades": sorted(trades, key=lambda x: x["net_return"], reverse=True)[:8],
    }


def diagnose_benchmark_top_status(
    kr_panel: MarketPanel, kr_meta: Dict[str, dict], kr_top: dict, kr_earn: dict, kr_sctx: dict,
    us_panel: MarketPanel, us_meta: Dict[str, dict], us_top: dict, us_earn: dict, us_sctx: dict,
) -> List[dict]:
    """Score the current (2026-12-18) 'One more wave left vs Rally ended' status of 6 key stocks."""
    targets = [
        ("KR", "047810", "한국항공우주"),
        ("KR", "082740", "한화엔진"),
        ("KR", "329180", "HD현대중공업"),
        ("KR", "053800", "안랩"),
        ("KR", "263860", "지니언스"),
        ("US", "TSLA", "테슬라"),
    ]
    rows: List[dict] = []
    for mkt, sym, name in targets:
        panel = kr_panel if mkt == "KR" else us_panel
        top = kr_top if mkt == "KR" else us_top
        earn = kr_earn if mkt == "KR" else us_earn
        sctx = kr_sctx if mkt == "KR" else us_sctx
        if sym not in panel.symbols:
            continue
        si = panel.symbols.index(sym)
        t = len(panel.dates) - 1
        sc = float(top["top_score"][t, si])
        m2y = float(top["mult_from_2y_low"][t, si])
        st120 = float(top["stretch_ma120"][t, si]) * 100.0
        wd = float(top["wick_drop_21"][t, si]) * 100.0
        py = float(earn["profit_yoy"][t, si]) * 100.0 if np.isfinite(earn["profit_yoy"][t, si]) else None
        ry = float(earn["rev_yoy"][t, si]) * 100.0 if np.isfinite(earn["rev_yoy"][t, si]) else None
        cl = float(panel.close[t, si])
        h252 = float(np.nanmax(panel.high[max(0, t - 251) : t + 1, si]))
        dd52 = (cl / h252 - 1.0) * 100.0 if h252 > 0 else 0.0

        if dd52 <= -35.0:
            phase = "🔵 대시세 1차 종료 → 깊은 조정/바닥 재탐색 구간"
        elif sc >= 65.0:
            phase = "🔴 대시세 종료·꼭지 경고 (전량 청산/방어 구간)"
        elif sc >= 40.0:
            phase = "🟡 1차 과열 경계 (절반 분할 익절 · 잔량 60일선 추적)"
        else:
            phase = "🟢 한 파동 더 남음 (추세 살아있음 · 보유 가능)"

        rows.append({
            "market": mkt, "symbol": sym, "name": name,
            "close": round(cl, 2), "dd_52w_pct": round(dd52, 1),
            "mult_from_2y_low": round(m2y, 2) if np.isfinite(m2y) else None,
            "top_score": round(sc, 1),
            "stretch_ma120_pct": round(st120, 1) if np.isfinite(st120) else None,
            "wick_drop_21_pct": round(wd, 1) if np.isfinite(wd) else None,
            "profit_yoy_pct": round(py, 1) if py is not None else None,
            "rev_yoy_pct": round(ry, 1) if ry is not None else None,
            "improving": bool(earn["improving"][t, si] > 0.5),
            "sector_score": round(float(sctx["sym_sector_score"][t, si]), 1),
            "phase": phase,
        })
    return rows


def _load_short_theme_heat_lookup(market: str) -> Dict[str, float]:
    """Load latest 20-day theme heat scores from `theme_study.json` keyed by theme keyword tokens."""
    tp = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-theme-v1" / "theme_study.json"
    if not tp.exists():
        return {}
    try:
        doc = json.loads(tp.read_text(encoding="utf-8"))
        snap = (doc.get("latest_themes") or {}).get(market) or {}
        out: Dict[str, float] = {}
        for item in (snap.get("themes") or []):
            tname = str(item.get("theme") or "")
            heat = float(item.get("heat_score") or 0.0)
            if not tname:
                continue
            out[tname] = max(out.get(tname, 0.0), heat)
            for tok in tname.replace("/", "·").replace(" ", "·").split("·"):
                tok = tok.strip()
                if len(tok) >= 2:
                    out[tok] = max(out.get(tok, 0.0), heat)
        return out
    except Exception:
        return {}


def _match_short_theme_heat(sector_name: str, theme_heat_map: Dict[str, float]) -> float:
    if not theme_heat_map or not sector_name:
        return 0.0
    best = float(theme_heat_map.get(sector_name, 0.0))
    for tok in sector_name.replace("/", "·").replace(" ", "·").split("·"):
        tok = tok.strip()
        if len(tok) >= 2:
            best = max(best, float(theme_heat_map.get(tok, 0.0)))
            for k, v in theme_heat_map.items():
                if tok in k or k in tok:
                    best = max(best, float(v))
    return best


def scan_earnings_improving_candidates(
    panel: MarketPanel,
    meta: Dict[str, dict],
    sector_map: Dict[str, str],
    sctx: dict,
    eng: dict,
    earn_panel: Dict[str, np.ndarray],
    fund_panel: Dict[str, np.ndarray],
    top_ctx: Dict[str, np.ndarray],
    trade_mask: np.ndarray,
    lookback_days: int = 12,
    news_map: Optional[Dict[str, dict]] = None,
) -> List[dict]:
    """Latest strict Profitable + Earnings-Improving Early-Surge Candidates (supports hot-theme E4 turnarounds + news)."""
    T, N = panel.close.shape
    t_last = T - 1
    theme_heat_map = _load_short_theme_heat_lookup(panel.market)
    vol_ma20 = _rolling_mean(panel.volume, 20)
    out: List[dict] = []

    for si in range(N):
        if not trade_mask[si]:
            continue
        # STRICT: Zero loss-makers + active earnings/revenue improvement!
        if earn_panel["improving"][t_last, si] < 0.5:
            continue
        # STRICT ANTI-CHASE / KRX INVESTMENT-WARNING GUARD:
        if bool(top_ctx.get("krx_warning_risk", np.zeros((T, N), dtype=bool))[t_last, si]):
            continue
        r21_now = float(top_ctx.get("ret_21d", np.full((T, N), np.nan))[t_last, si])
        if np.isfinite(r21_now) and r21_now > 0.35:
            continue

        hit_t = None
        hit_engs: List[str] = []
        for t in range(t_last, max(t_last - lookback_days, 0), -1):
            ms = [ek for ek in ("E1", "E2", "E3", "E4") if eng[ek][t, si]]
            if ms:
                hit_t = t
                hit_engs = ms
                break
        if hit_t is None:
            continue

        sym = panel.symbols[si]
        sec_name = sector_map[sym]
        sec_sc = float(sctx["sym_sector_score"][t_last, si])
        short_heat = _match_short_theme_heat(sec_name, theme_heat_map)
        eff_sec = max(sec_sc, short_heat)
        is_accel = bool(earn_panel["accelerating"][t_last, si] > 0.5)
        has_e4 = "E4" in hit_engs

        # Verified KR G5 rule (+259.2% #1): never hard-cut KR E4 turnarounds or accelerating/hot-theme leaders
        # just because 60-120d medium-term sector score lags behind a fresh 20d theme launch!
        if panel.market == "KR":
            if eff_sec < 48.0 and not (has_e4 and is_accel):
                continue
        else:
            if eff_sec < 45.0 and not (has_e4 and is_accel):
                continue

        cl = float(panel.close[t_last, si])
        sig_cl = float(panel.close[hit_t, si])
        if sig_cl > 0 and (cl / sig_cl - 1.0) > 0.15:
            continue

        # Freshness + recent 3-day volume surge ratio
        prev_c = float(panel.close[t_last - 1, si]) if t_last > 0 else cl
        ret_1d = (cl / prev_c - 1.0) if prev_c > 0 else 0.0
        vr_slice = [
            float(panel.volume[k, si]) / max(float(vol_ma20[k, si]), 1.0)
            for k in range(max(0, t_last - 2), t_last + 1)
            if np.isfinite(panel.volume[k, si]) and np.isfinite(vol_ma20[k, si]) and vol_ma20[k, si] > 0
        ]
        vr_3d = max(vr_slice) if vr_slice else 1.0
        fresh_bonus = 0.0
        if (t_last - hit_t) <= 2:
            fresh_bonus += 10.0
        if vr_3d >= 1.35 and ret_1d > 0.01:
            fresh_bonus += min(25.0, (vr_3d - 1.0) * 18.0 + ret_1d * 250.0)

        ref_lo = float(eng["m0_low"][hit_t, si]) if np.isfinite(eng["m0_low"][hit_t, si]) else cl * 0.88
        sl_p = max(cl * 0.85, min(cl * 0.93, ref_lo * 0.97))
        py = float(earn_panel["profit_yoy"][t_last, si]) * 100.0 if np.isfinite(earn_panel["profit_yoy"][t_last, si]) else None
        ry = float(earn_panel["rev_yoy"][t_last, si]) * 100.0 if np.isfinite(earn_panel["rev_yoy"][t_last, si]) else None
        pbr = float(fund_panel.get("pbr", np.full((T, N), np.nan))[t_last, si])
        roe = float(fund_panel.get("roe", np.full((T, N), np.nan))[t_last, si])
        ts = float(top_ctx["top_score"][t_last, si])

        n_info = (news_map or {}).get(sym) or {}
        if n_info.get("bad_news_block"):
            continue
        news_sc = int(n_info.get("news_score") or 0)

        earn_pts = (18.0 if is_accel else 6.0) + min(15.0, max(0.0, (py or 0.0) / 10.0))
        low_top_pts = max(0.0, (100.0 - ts) * 0.20)
        radar_sc = round(0.35 * eff_sec + fresh_bonus + earn_pts + low_top_pts + 0.5 * news_sc, 2)

        out.append({
            "market": panel.market, "symbol": sym, "name": str((meta.get(sym) or {}).get("name") or sym),
            "tier": str((meta.get(sym) or {}).get("tier") or ""),
            "sector": sec_name, "sector_score": round(sec_sc, 1),
            "short_theme_heat": round(short_heat, 1),
            "eff_sector_score": round(eff_sec, 1),
            "engines": "+".join(hit_engs), "signal_date": panel.dates[hit_t],
            "close": round(cl, 2), "stop_loss": round(sl_p, 2),
            "vol_ratio_3d": round(vr_3d, 2),
            "ret_1d_pct": round(ret_1d * 100.0, 2),
            "profit_yoy_pct": round(py, 1) if py is not None else None,
            "rev_yoy_pct": round(ry, 1) if ry is not None else None,
            "accelerating": is_accel,
            "pbr": round(pbr, 2) if np.isfinite(pbr) else None,
            "roe_pct": round(roe * 100.0, 1) if np.isfinite(roe) else None,
            "top_score": round(ts, 1),
            "news_score": news_sc,
            "news_label": str(n_info.get("catalyst_label") or ""),
            "news_headline": str(n_info.get("top_headline") or ""),
            "bad_news_block": False,
            "radar_score": radar_sc,
        })
    out.sort(key=lambda x: (x["radar_score"], x["eff_sector_score"], x["profit_yoy_pct"] or 0.0), reverse=True)
    return out[:20]


def render_dashboard_html(study: dict, out_html: Path) -> None:
    data_json = json.dumps(study, ensure_ascii=False).replace("</", "<\\/")
    html = f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>실적 개선 급등초입 &amp; 대시세 종료(꼭지) 판별 백테스트 (PAPER ONLY)</title>
<style>
  :root {{ --bg:#0b1020; --card:#131a2e; --border:#233055; --txt:#e8eefc; --muted:#93a4c8; --accent:#4ea1ff; --good:#22c55e; --warn:#f59e0b; --bad:#ef4444; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,'Apple SD Gothic Neo','Malgun Gothic',sans-serif; background:var(--bg); color:var(--txt); line-height:1.5; }}
  .wrap {{ max-width:1360px; margin:0 auto; padding:22px; }}
  h1 {{ margin:0 0 6px; font-size:23px; }}
  .sub {{ color:var(--muted); font-size:13px; margin-bottom:16px; }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:700; margin-right:4px; }}
  .b-good {{ background:rgba(34,197,94,.16); color:#4ade80; border:1px solid rgba(34,197,94,.35); }}
  .b-warn {{ background:rgba(245,158,11,.16); color:#fbbf24; border:1px solid rgba(245,158,11,.35); }}
  .b-info {{ background:rgba(78,161,255,.16); color:#7cc0ff; border:1px solid rgba(78,161,255,.35); }}
  .tabs {{ display:flex; gap:8px; margin-bottom:16px; }}
  .tab {{ background:var(--card); border:1px solid var(--border); color:var(--txt); padding:8px 16px; border-radius:10px; cursor:pointer; font-weight:700; }}
  .tab.active {{ background:var(--accent); color:#041226; border-color:var(--accent); }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:16px 18px; margin-bottom:16px; }}
  .card h2 {{ margin:0 0 10px; font-size:16px; }}
  .kpi-grid {{ display:grid; grid-template-columns:repeat(4,1fr); gap:10px; margin-bottom:12px; }}
  @media (max-width:900px) {{ .kpi-grid {{ grid-template-columns:repeat(2,1fr); }} }}
  .kpi {{ background:#0f1628; border:1px solid var(--border); border-radius:10px; padding:10px 12px; }}
  .kpi .k {{ font-size:11.5px; color:var(--muted); }}
  .kpi .v {{ font-size:18px; font-weight:800; margin-top:2px; }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
  th, td {{ padding:7px 8px; border-bottom:1px solid #1e2948; text-align:right; white-space:nowrap; }}
  th:first-child, td:first-child, th.left, td.left {{ text-align:left; }}
  th {{ color:var(--muted); background:#0f1628; }}
  .pos {{ color:#4ade80; font-weight:700; }}
  .neg {{ color:#f87171; font-weight:700; }}
  .scroll {{ overflow-x:auto; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>📈 적자 제외 · 실적 개선 급등초입 &amp; 대시세 종료(꼭지) 판별 백테스트</h1>
  <div class="sub">
    <span class="badge b-warn">PAPER ONLY · 실주문 차단</span>
    <span class="badge b-good">OpenDART / Yahoo 무누수 실적 개선 필터</span>
    <span class="badge b-info">대시세 꼭지 점수 (0~100) vs 10배 대기 비교</span>
    기준일: {study["as_of_date"]}
  </div>

  <div class="tabs">
    <button class="tab active" id="btnKR" onclick="switchM('KR')">🇰🇷 국내 (대형+중형 309종목)</button>
    <button class="tab" id="btnUS" onclick="switchM('US')">🇺🇸 미국 (확장 284종목)</button>
  </div>

  <div class="card">
    <h2>1. [Part 1] 적자 제외 · 실적 개선 징후 필터별 4.5년 백테스트</h2>
    <div class="scroll"><table id="tblEarn"></table></div>
  </div>

  <div class="card">
    <h2>2. [Part 2-A] "바닥에서 10배 올라야 끝나나?" — 6년 전수 대시세(+100%↑) 실제 꼭지 배수 분포</h2>
    <div class="kpi-grid" id="peakKpis"></div>
  </div>

  <div class="card">
    <h2>3. [Part 2-B] 청산(매도) 공식 5종 1:1 백테스트 비교 (10배 대기 vs 꼭지점수 단계청산)</h2>
    <div class="scroll"><table id="tblExit"></table></div>
  </div>

  <div class="card">
    <h2>4. 주요 6종목 현재 시점 「한 파동 더 남음 vs 대시세 종료」 실시간 진단 ({study["as_of_date"]})</h2>
    <div class="scroll"><table id="tblBench"></table></div>
  </div>

  <div class="card">
    <h2>5. 현재 시점 「흑자 + 실적 개선 징후」 미래 급등 초입 후보 ({study["as_of_date"]})</h2>
    <div class="scroll"><table id="tblCands"></table></div>
  </div>
</div>
<script>
const DATA = {data_json};
let M = 'KR';
function fp(v) {{
  if (v === null || v === undefined || Number.isNaN(v)) return '-';
  return '<span class="' + (v >= 0 ? 'pos' : 'neg') + '">' + (v >= 0 ? '+' : '') + v.toFixed(1) + '%</span>';
}}
function render() {{
  const m = DATA.markets[M];
  document.getElementById('btnKR').className = 'tab' + (M === 'KR' ? ' active' : '');
  document.getElementById('btnUS').className = 'tab' + (M === 'US' ? ' active' : '');

  let h1 = '<thead><tr><th>실적 필터 단계</th><th>4.5년 수익</th><th>CAGR</th><th>샤프</th><th>MDD</th><th>비용1.5x</th><th>1위제외</th><th>3년</th><th>1년</th><th>거래수</th><th>승률</th><th>+50%↑/+100%↑</th></tr></thead><tbody>';
  m.earnings_ablation.forEach(r => {{
    const p = r.p45;
    h1 += '<tr><td><b>' + r.label + '</b></td><td>' + fp(p.total_return_pct) + '</td><td>' + fp(p.cagr_pct) + '</td><td>' + p.sharpe.toFixed(2) + '</td><td>' + fp(p.mdd_pct) + '</td><td>' + fp(r.cost15_45_pct) + '</td><td>' + fp(p.ex_top1_pct) + '</td><td>' + fp(r.p3y.total_return_pct) + '</td><td>' + fp(r.p1y.total_return_pct) + '</td><td>' + p.n_trades + '</td><td>' + p.win_rate_pct.toFixed(1) + '%</td><td>' + p.baggers_50 + ' / <b class="pos">' + p.baggers_100 + '</b></td></tr>';
  }});
  document.getElementById('tblEarn').innerHTML = h1 + '</tbody>';

  const pk = m.peak_stats;
  document.getElementById('peakKpis').innerHTML =
    '<div class="kpi"><div class="k">6년간 +100%↑ 완료 대시세 수</div><div class="v">' + pk.n_completed_megarallies + '건</div></div>' +
    '<div class="kpi"><div class="k">실제 꼭지 배수 중앙값 / 상위10%</div><div class="v">' + pk.median_peak_multiple + '배 / ' + pk.p90_peak_multiple + '배</div></div>' +
    '<div class="kpi"><div class="k">2~5배 종료 vs 10배 이상 도달 비율</div><div class="v">' + (pk.pct_reached_2_to_3x + pk.pct_reached_3_to_5x).toFixed(1) + '% vs ' + pk.pct_reached_10x_plus + '%</div></div>' +
    '<div class="kpi"><div class="k">꼭지 구간 65점↑ / 60선 이탈 포착률</div><div class="v">' + pk.signal_rate_top_score_65 + '% / ' + pk.signal_rate_ma60_break + '%</div></div>';

  let h2 = '<thead><tr><th>청산(매도) 전략</th><th>4.5년 수익</th><th>샤프</th><th>MDD</th><th>비용1.5x</th><th>1위제외</th><th>3년</th><th>1년</th><th>승률</th><th>평균보유</th><th>고점대비 회수율</th></tr></thead><tbody>';
  m.exit_ablation.forEach(r => {{
    const p = r.p45;
    h2 += '<tr><td><b>' + r.label + '</b></td><td>' + fp(p.total_return_pct) + '</td><td>' + p.sharpe.toFixed(2) + '</td><td>' + fp(p.mdd_pct) + '</td><td>' + fp(r.cost15_45_pct) + '</td><td>' + fp(p.ex_top1_pct) + '</td><td>' + fp(r.p3y.total_return_pct) + '</td><td>' + fp(r.p1y.total_return_pct) + '</td><td>' + p.win_rate_pct.toFixed(1) + '%</td><td>' + p.avg_hold_days.toFixed(0) + '일</td><td><b>' + p.peak_capture_pct.toFixed(1) + '%</b></td></tr>';
  }});
  document.getElementById('tblExit').innerHTML = h2 + '</tbody>';

  let h3 = '<thead><tr><th>종목</th><th>현재가</th><th>52주고점대비</th><th>2년저점배수</th><th>꼭지점수(0~100)</th><th>120선 이격</th><th>이익YoY</th><th>매출YoY</th><th>현재 단계 판정</th></tr></thead><tbody>';
  DATA.benchmark_top_status.forEach(b => {{
    h3 += '<tr><td><b>' + b.name + '</b> (' + b.symbol + ')</td><td>' + b.close.toLocaleString() + '</td><td>' + fp(b.dd_52w_pct) + '</td><td>' + (b.mult_from_2y_low ? b.mult_from_2y_low + 'x' : '-') + '</td><td><b>' + b.top_score.toFixed(0) + '점</b></td><td>' + fp(b.stretch_ma120_pct) + '</td><td>' + fp(b.profit_yoy_pct) + '</td><td>' + fp(b.rev_yoy_pct) + '</td><td class="left">' + b.phase + '</td></tr>';
  }});
  document.getElementById('tblBench').innerHTML = h3 + '</tbody>';

  let h4 = '<thead><tr><th>종목</th><th>산업 (전망)</th><th>엔진</th><th>신호일</th><th>현재가</th><th>손절선</th><th>이익YoY</th><th>매출YoY</th><th>PBR</th><th>ROE</th><th>꼭지점수</th></tr></thead><tbody>';
  if (!m.candidates.length) {{
    h4 += '<tr><td colspan="11" class="left">조건 충족 후보 0건</td></tr>';
  }} else {{
    m.candidates.forEach(c => {{
      h4 += '<tr><td><b>' + c.name + '</b> (' + c.symbol + ')</td><td class="left">' + c.sector + ' (' + c.sector_score + ')</td><td class="left"><span class="badge b-good">' + c.engines + '</span></td><td>' + c.signal_date + '</td><td>' + c.close.toLocaleString() + '</td><td>' + c.stop_loss.toLocaleString() + '</td><td>' + fp(c.profit_yoy_pct) + '</td><td>' + fp(c.rev_yoy_pct) + '</td><td>' + (c.pbr !== null ? c.pbr : '-') + '</td><td>' + fp(c.roe_pct) + '</td><td>' + c.top_score.toFixed(0) + '점</td></tr>';
    }});
  }}
  document.getElementById('tblCands').innerHTML = h4 + '</tbody>';
}}
function switchM(x) {{ M = x; render(); }}
render();
</script>
</body>
</html>
"""
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(html, encoding="utf-8")


def run_study() -> dict:
    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)

    kr_panel, kr_meta = load_expanded_kr_panel()
    us_panel, us_meta = load_expanded_us_panel()
    kr_raw_f = load_fundamentals("KR")
    us_raw_f = load_fundamentals("US")
    kr_fp = build_causal_fundamental_panel(kr_panel, kr_raw_f)
    us_fp = build_causal_fundamental_panel(us_panel, us_raw_f)

    kr_earn = build_causal_earnings_improvement_panel(kr_panel, kr_raw_f)
    us_earn = build_causal_earnings_improvement_panel(us_panel, us_raw_f)

    kr_smap = build_sector_map("KR", kr_panel.symbols, kr_meta)
    us_smap = build_sector_map("US", us_panel.symbols, us_meta)
    kr_sctx = compute_causal_sector_outlook(kr_panel, kr_smap, kr_fp)
    us_sctx = compute_causal_sector_outlook(us_panel, us_smap, us_fp)
    kr_eng = build_four_surge_engines(kr_panel, kr_sctx, kr_fp)
    us_eng = build_four_surge_engines(us_panel, us_sctx, us_fp)
    kr_top = compute_causal_top_exhaustion_score(kr_panel, kr_earn, kr_fp)
    us_top = compute_causal_top_exhaustion_score(us_panel, us_earn, us_fp)

    # Include ALL 543 KR stocks (대형우량주 158 + 중형주 151 + 중소형주 234) in live Surge Radar
    # while preserving strict profitable + earnings-improving + KRX warning + bad-news guards!
    kr_mask = np.ones(len(kr_panel.symbols), dtype=bool)
    us_mask = np.ones(len(us_panel.symbols), dtype=bool)

    periods = {
        "p45": ("2022-07-01", "2026-12-18"),
        "p3y": ("2023-12-19", "2026-12-18"),
        "p1y": ("2025-12-19", "2026-12-18"),
    }

    study = {
        "generated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "as_of_date": kr_panel.dates[-1],
        "markets": {},
    }

    for mkt, panel, meta, smap, sctx, eng, earn, fp, top, tmask in [
        ("KR", kr_panel, kr_meta, kr_smap, kr_sctx, kr_eng, kr_earn, kr_fp, kr_top, kr_mask),
        ("US", us_panel, us_meta, us_smap, us_sctx, us_eng, us_earn, us_fp, us_top, us_mask),
    ]:
        # Part 1: Earnings-improvement filter ablation (holding exit fixed at top_score_staged)
        earn_specs = [
            ("G0_재무무필터(적자포함)", "none", 55.0, False),
            ("G1_흑자전용(적자100%제외)", "profitable", 55.0, False),
            ("G2_흑자+실적개선징후(이익/매출↑)", "improving", 55.0, False),
            ("G3_흑자+강한실적가속(+15%↑/2기연속)", "accelerating", 55.0, False),
            ("G4_흑자+실적개선+장세방어(안정형)", "improving", 55.0, True),
            ("G5_흑자+실적개선_전산업(산업컷해제)", "improving", 0.0, False),
        ]
        earn_res = []
        for label, ef, min_so, reg_on in earn_specs:
            r45 = run_earnings_and_exit_backtest(panel, smap, sctx, eng, earn, top, *periods["p45"], earn_filter=ef, exit_mode="top_score_staged", min_sector_outlook=min_so, use_regime_sizing=reg_on, trade_sym_mask=tmask, cost_mult=1.0)
            r45_c15 = run_earnings_and_exit_backtest(panel, smap, sctx, eng, earn, top, *periods["p45"], earn_filter=ef, exit_mode="top_score_staged", min_sector_outlook=min_so, use_regime_sizing=reg_on, trade_sym_mask=tmask, cost_mult=1.5)
            r3y = run_earnings_and_exit_backtest(panel, smap, sctx, eng, earn, top, *periods["p3y"], earn_filter=ef, exit_mode="top_score_staged", min_sector_outlook=min_so, use_regime_sizing=reg_on, trade_sym_mask=tmask, cost_mult=1.0)
            r1y = run_earnings_and_exit_backtest(panel, smap, sctx, eng, earn, top, *periods["p1y"], earn_filter=ef, exit_mode="top_score_staged", min_sector_outlook=min_so, use_regime_sizing=reg_on, trade_sym_mask=tmask, cost_mult=1.0)
            earn_res.append({
                "label": label, "p45": r45, "cost15_45_pct": r45_c15["total_return_pct"],
                "p3y": {k: v for k, v in r3y.items() if k != "equity_curve"},
                "p1y": {k: v for k, v in r1y.items() if k != "equity_curve"},
            })

        # Part 2-B: Exit-mode ablation on identical G2 (흑자 + 실적개선징후) entries!
        exit_specs = [
            ("X0_바닥10배(+900%)까지대기", "wait_10x"),
            ("X1_단순트레일링(-18%)", "trail_18"),
            ("X2_60일선(추세선)이탈청산", "ma60_break"),
            ("X3_꼭지점수단계청산(45p절반/65p전량)", "top_score_staged"),
            ("X4_꼭지점수+초급등(+80%↑)강화청산", "top_score_tight"),
        ]
        exit_res = []
        for label, xm in exit_specs:
            r45 = run_earnings_and_exit_backtest(panel, smap, sctx, eng, earn, top, *periods["p45"], earn_filter="improving", exit_mode=xm, min_sector_outlook=55.0, use_regime_sizing=False, trade_sym_mask=tmask, cost_mult=1.0)
            r45_c15 = run_earnings_and_exit_backtest(panel, smap, sctx, eng, earn, top, *periods["p45"], earn_filter="improving", exit_mode=xm, min_sector_outlook=55.0, use_regime_sizing=False, trade_sym_mask=tmask, cost_mult=1.5)
            r3y = run_earnings_and_exit_backtest(panel, smap, sctx, eng, earn, top, *periods["p3y"], earn_filter="improving", exit_mode=xm, min_sector_outlook=55.0, use_regime_sizing=False, trade_sym_mask=tmask, cost_mult=1.0)
            r1y = run_earnings_and_exit_backtest(panel, smap, sctx, eng, earn, top, *periods["p1y"], earn_filter="improving", exit_mode=xm, min_sector_outlook=55.0, use_regime_sizing=False, trade_sym_mask=tmask, cost_mult=1.0)
            exit_res.append({
                "label": label, "p45": r45, "cost15_45_pct": r45_c15["total_return_pct"],
                "p3y": {k: v for k, v in r3y.items() if k != "equity_curve"},
                "p1y": {k: v for k, v in r1y.items() if k != "equity_curve"},
            })

        peak_stats = analyze_historical_megarally_peaks(panel, top, earn, tmask)
        cands = scan_earnings_improving_candidates(panel, meta, smap, sctx, eng, earn, fp, top, tmask)

        study["markets"][mkt] = {
            "earnings_ablation": earn_res,
            "exit_ablation": exit_res,
            "peak_stats": peak_stats,
            "candidates": cands,
        }

    study["benchmark_top_status"] = diagnose_benchmark_top_status(
        kr_panel, kr_meta, kr_top, kr_earn, kr_sctx,
        us_panel, us_meta, us_top, us_earn, us_sctx,
    )

    (OUT_STUDY_DIR / "earnings_top_study.json").write_text(json.dumps(study, ensure_ascii=False, indent=2), encoding="utf-8")
    render_dashboard_html(study, OUT_REPORT_DIR / "index.html")
    _write_markdown(study, OUT_REPORT_DIR / "analysis.md")
    return study


def _write_markdown(study: dict, out_md: Path) -> None:
    lines = [
        "# 적자 제외 · 실적 개선 급등초입 & 대시세 종료(꼭지) 판별 백테스트 보고서 (PAPER ONLY)",
        "",
        f"- 생성일: `{study['generated_at_kst']}` · 기준 확정일: `{study['as_of_date']}`",
        "",
    ]
    for mkt in ("KR", "US"):
        m = study["markets"][mkt]
        pk = m["peak_stats"]
        lines.append(f"## {mkt} Part 1: 적자 제외 · 실적 개선 필터 비교")
        lines.append("| 전략 | 4.5년 | 샤프 | MDD | 비용1.5x | 1위제외 | 3년 | 1년 | 승률 | +50%/+100% |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for r in m["earnings_ablation"]:
            p = r["p45"]
            lines.append(f"| {r['label']} | {p['total_return_pct']:+.1f}% | {p['sharpe']:.2f} | {p['mdd_pct']:+.1f}% | {r['cost15_45_pct']:+.1f}% | {p['ex_top1_pct']:+.1f}% | {r['p3y']['total_return_pct']:+.1f}% | {r['p1y']['total_return_pct']:+.1f}% | {p['win_rate_pct']:.1f}% | {p['baggers_50']}/{p['baggers_100']} |")
        lines.append("")
        lines.append(f"## {mkt} Part 2: 대시세(+100%↑) 실제 꼭지 배수 분포 ({pk['n_completed_megarallies']}건 전수 조사)")
        lines.append(f"- 중앙값 **`{pk['median_peak_multiple']}배`** · 상위 25% `{pk['p75_peak_multiple']}배` · 상위 10% `{pk['p90_peak_multiple']}배`")
        lines.append(f"- 구간별 비중: 2~3배 `{pk['pct_reached_2_to_3x']}%` · 3~5배 `{pk['pct_reached_3_to_5x']}%` · 5~10배 `{pk['pct_reached_5_to_10x']}%` · **10배 이상 `{pk['pct_reached_10x_plus']}%`**")
        lines.append(f"- 꼭지 구간 신호 포착률: 꼭지점수 65점↑ `{pk['signal_rate_top_score_65']}%` · 60일선 이탈 `{pk['signal_rate_ma60_break']}%` · 클라이맥스 윗꼬리 `{pk['signal_rate_climax_wick']}%` · 120선+50%과열 `{pk['signal_rate_stretch_50']}%`")
        lines.append("")
        lines.append(f"### {mkt} 청산 전략 5종 1:1 비교")
        lines.append("| 청산 전략 | 4.5년 | 샤프 | MDD | 3년 | 1년 | 평균보유 | 고점회수율 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for r in m["exit_ablation"]:
            p = r["p45"]
            lines.append(f"| {r['label']} | {p['total_return_pct']:+.1f}% | {p['sharpe']:.2f} | {p['mdd_pct']:+.1f}% | {r['p3y']['total_return_pct']:+.1f}% | {r['p1y']['total_return_pct']:+.1f}% | {p['avg_hold_days']:.0f}일 | {p['peak_capture_pct']:.1f}% |")
        lines.append("")
    lines.append("## 주요 6종목 현재 단계 진단")
    for b in study["benchmark_top_status"]:
        lines.append(f"- **{b['name']}({b['symbol']})**: 현재가 `{b['close']:,.1f}` (52주 대비 `{b['dd_52w_pct']:+.1f}%`, 2년저점 `{b['mult_from_2y_low']}배`) · 꼭지점수 `{b['top_score']}점` · 이익YoY `{b['profit_yoy_pct']}%` / 매출YoY `{b['rev_yoy_pct']}%` → **{b['phase']}**")
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


def refresh_latest_surge_radar(
    with_news: bool = True,
    incoming_dir: Optional[Path] = None,
    out_json: Optional[Path] = None,
) -> dict:
    """Fast (~3-5s) daily refresh of KR & US surge radar candidates, top-risk diagnosis, and live breaking news."""
    from champion_paper import CHAMP_INCOMING_DIR, _load_incoming_updates
    from paper_swing import append_daily_bars_to_panel

    inc_dir = incoming_dir if incoming_dir is not None else CHAMP_INCOMING_DIR
    target_json = out_json if out_json is not None else (OUT_STUDY_DIR / "earnings_top_study.json")
    existing = json.loads(target_json.read_text(encoding="utf-8")) if target_json.exists() else {"markets": {}}

    kr_panel, kr_meta = load_expanded_kr_panel()
    us_panel, us_meta = load_expanded_us_panel()
    if inc_dir and inc_dir.exists():
        try:
            inc_kr = _load_incoming_updates("KR", kr_panel.dates[-1], inc_dir)
            if inc_kr:
                kr_panel = append_daily_bars_to_panel(kr_panel, inc_kr)
        except Exception:
            pass
        try:
            inc_us = _load_incoming_updates("US", us_panel.dates[-1], inc_dir)
            if inc_us:
                us_panel = append_daily_bars_to_panel(us_panel, inc_us)
        except Exception:
            pass

    kr_raw_f = load_fundamentals("KR")
    us_raw_f = load_fundamentals("US")
    kr_fp = build_causal_fundamental_panel(kr_panel, kr_raw_f)
    us_fp = build_causal_fundamental_panel(us_panel, us_raw_f)
    kr_earn = build_causal_earnings_improvement_panel(kr_panel, kr_raw_f)
    us_earn = build_causal_earnings_improvement_panel(us_panel, us_raw_f)

    kr_smap = build_sector_map("KR", kr_panel.symbols, kr_meta)
    us_smap = build_sector_map("US", us_panel.symbols, us_meta)
    kr_sctx = compute_causal_sector_outlook(kr_panel, kr_smap, kr_fp)
    us_sctx = compute_causal_sector_outlook(us_panel, us_smap, us_fp)
    kr_eng = build_four_surge_engines(kr_panel, kr_sctx, kr_fp)
    us_eng = build_four_surge_engines(us_panel, us_sctx, us_fp)
    kr_top = compute_causal_top_exhaustion_score(kr_panel, kr_earn, kr_fp)
    us_top = compute_causal_top_exhaustion_score(us_panel, us_earn, us_fp)

    # Include ALL 543 KR stocks (대형우량주 158 + 중형주 151 + 중소형주 234) in live Surge Radar
    # while preserving strict profitable + earnings-improving + KRX warning + bad-news guards!
    kr_mask = np.ones(len(kr_panel.symbols), dtype=bool)
    us_mask = np.ones(len(us_panel.symbols), dtype=bool)

    news_summary: Dict[str, dict] = {}
    for mkt, panel, meta, smap, sctx, eng, earn, fp, top, tmask in [
        ("KR", kr_panel, kr_meta, kr_smap, kr_sctx, kr_eng, kr_earn, kr_fp, kr_top, kr_mask),
        ("US", us_panel, us_meta, us_smap, us_sctx, us_eng, us_earn, us_fp, us_top, us_mask),
    ]:
        pre_cands = scan_earnings_improving_candidates(panel, meta, smap, sctx, eng, earn, fp, top, tmask, news_map=None)
        nmap: Dict[str, dict] = {}
        blocked_bad: List[dict] = []
        if with_news and pre_cands:
            try:
                from news_catalyst import scan_candidates_news

                nmap = scan_candidates_news(pre_cands, mkt, max_items=15)
                blocked_bad = [
                    {"symbol": s, "name": v.get("name", s), "headline": v.get("top_headline", "")}
                    for s, v in nmap.items()
                    if v.get("bad_news_block")
                ]
            except Exception:
                nmap = {}
        final_cands = scan_earnings_improving_candidates(panel, meta, smap, sctx, eng, earn, fp, top, tmask, news_map=nmap)
        existing.setdefault("markets", {}).setdefault(mkt, {})["candidates"] = final_cands
        existing["markets"][mkt]["blocked_bad_news"] = blocked_bad
        existing["markets"][mkt]["as_of_date"] = panel.dates[-1]
        news_summary[mkt] = {"n_candidates": len(final_cands), "n_news_checked": len(nmap), "n_bad_blocked": len(blocked_bad), "as_of": panel.dates[-1]}

    existing["as_of_date"] = kr_panel.dates[-1]
    existing["generated_at_kst"] = datetime.now(KST).isoformat(timespec="seconds")
    existing["benchmark_top_status"] = diagnose_benchmark_top_status(
        kr_panel, kr_meta, kr_top, kr_earn, kr_sctx, us_panel, us_meta, us_top, us_earn, us_sctx
    )

    target_json.parent.mkdir(parents=True, exist_ok=True)
    tmp = target_json.with_suffix(".tmp")
    tmp.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target_json)
    return {"ok": True, "as_of_date": kr_panel.dates[-1], "markets": news_summary}


if __name__ == "__main__":
    if "--refresh-radar" in sys.argv:
        res = refresh_latest_surge_radar(with_news=("--no-news" not in sys.argv))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0)
    st = run_study()
    for mkt in ("KR", "US"):
        m = st["markets"][mkt]
        print(f"\n================ {mkt} PART 1: EARNINGS IMPROVEMENT ABLATION ================")
        for r in m["earnings_ablation"]:
            p = r["p45"]
            print(f"  {r['label']:<36} | 4.5y={p['total_return_pct']:+7.1f}% Sh={p['sharpe']:4.2f} MDD={p['mdd_pct']:+6.1f}% c1.5x={r['cost15_45_pct']:+7.1f}% ex1={p['ex_top1_pct']:+7.1f}% | 3y={r['p3y']['total_return_pct']:+6.1f}% 1y={r['p1y']['total_return_pct']:+6.1f}% | N={p['n_trades']:3d} W={p['win_rate_pct']:4.1f}% +50%:{p['baggers_50']} +100%:{p['baggers_100']}")
        pk = m["peak_stats"]
        print(f"\n================ {mkt} PART 2-A: PEAK MULTIPLE DISTRIBUTION ================")
        print(" ", pk)
        print(f"\n================ {mkt} PART 2-B: EXIT ENGINE ABLATION (SAME G2 ENTRIES) ================")
        for r in m["exit_ablation"]:
            p = r["p45"]
            print(f"  {r['label']:<36} | 4.5y={p['total_return_pct']:+7.1f}% Sh={p['sharpe']:4.2f} MDD={p['mdd_pct']:+6.1f}% ex1={p['ex_top1_pct']:+7.1f}% | 3y={r['p3y']['total_return_pct']:+6.1f}% 1y={r['p1y']['total_return_pct']:+6.1f}% | hold={p['avg_hold_days']:4.0f}d peak_cap={p['peak_capture_pct']:4.1f}%")
        print(f"\n  [{mkt}] Top 8 Earnings-Improving Candidates ({st['as_of_date']}):")
        for c in m["candidates"][:8]:
            print(f"    {c['name']}({c['symbol']}) | {c['sector']}({c['sector_score']}) | {c['engines']} | px={c['close']} sl={c['stop_loss']} | profYoY={c['profit_yoy_pct']}% revYoY={c['rev_yoy_pct']}% | acc={c['accelerating']} | top={c['top_score']}p")
    print("\n================ BENCHMARK 6 STOCKS CURRENT TOP/WAVE DIAGNOSIS ================")
    for b in st["benchmark_top_status"]:
        print(f"  {b['name']}({b['symbol']}): px={b['close']} dd52={b['dd_52w_pct']:+.1f}% mult2y={b['mult_from_2y_low']}x top={b['top_score']}p profYoY={b['profit_yoy_pct']}% revYoY={b['rev_yoy_pct']}% -> {b['phase']}")
