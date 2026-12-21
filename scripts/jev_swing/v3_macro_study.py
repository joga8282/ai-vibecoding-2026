"""Version 3 Study: Global Macro Regime v3 (VIX/TNX/USDKRW/SOXX/HYG-IEF) + Theme Cap + Event/Gap Guards.

Evaluates each v3 enhancement BOTH individually (ablation) and combined against v2 champions
across KR (158 대형우량주) and US (284 확장 + MA240) over 4.5y, 3y, 1y, Year-by-Year, Cost 1.5x,
and Unseen-New-Symbols OOS:

  1. Global Macro Regime v3 (`classify_macro_regime_v3`):
       - Strictly causal timezone alignment: KR day `d` uses US macro dates strictly `< d`!
       - Combines stabilized v2 regime with 3 macro stress alarms:
           (a) VIX fear spike (`VIX >= 25` or `VIX >= 20 & VIX > VIX_MA20 * 1.25`)
           (b) HYG/IEF credit-spread breakdown (`< MA20 & < MA60 & 20d <= -1.5%`)
           (c) Rate / FX / Semi shock (KR: USD/KRW 20d >= +2.5% or SOXX 5d <= -6%;
               US: TNX 20d >= +12% & VIX >= 18, or SOXX 5d <= -7%)
  2. Theme Concentration Guard (`max_per_theme = 1`):
       - Prevents multiple slots from crowding into the same sector/theme simultaneously.
  3. Event & Overheated-Gap Guard:
       - KR: Blocks entries for 20 trading days strictly after OpenDART dilutive/distressed filings
         (유상증자, 전환사채, 감자, 횡령/배임).
       - US: Blocks entries within 3 trading days before historical earnings dates (binary gap avoidance).
       - Both: Skips overheated gap-up chases (`open[t+1] / close[t] - 1 > +4.0%`).

Safety:
  - Strictly offline research / PAPER ONLY. Zero edits to app/, data/, .env, or live order locks.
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

from champion_paper import _load_theme_lookup  # noqa: E402
from champion_study import POL_CONC_3, _downsample_curve, build_multi_horizon_ai_ensemble  # noqa: E402
from channel_rotation_study import ChannelPolicy, compute_causal_regression_channel, run_channel_rotation_backtest  # noqa: E402
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from collect_v3_macro_events import KR_BAD_DISC_PATH, MACRO_DAILY_PATH, US_EARNINGS_PATH  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from engine import ExitPolicy, benchmark_buy_and_hold  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _pct_return, _rolling_mean, build_features  # noqa: E402
from regime import REGIME_BEAR, REGIME_BULL, REGIME_KR_LABELS, REGIME_SHOCK, REGIME_SIDEWAYS, classify_four_state_regime  # noqa: E402
from regime_switch_study import (  # noqa: E402
    _pack_eq,
    _run_sleeve_tilted_blend,
    classify_stable_regime_v2,
    run_unified_regime_switch_backtest,
)
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS  # noqa: E402

OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-v3-macro-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-v3-macro"

PERIODS: List[Tuple[str, str, str]] = [
    ("full_4.5y", "2022-07-01", "2026-12-18"),
    ("recent_3y", "2023-12-19", "2026-12-18"),
    ("recent_1y", "2025-12-19", "2026-12-18"),
]


def _align_series_causal(panel_dates: List[str], series_map: Dict[str, float], strict_before: bool) -> np.ndarray:
    """Align a `{YYYY-MM-DD: float}` macro series onto `panel_dates` strictly causally.

    If `strict_before=True` (used for US macro aligned onto KR KST dates), day `d` ONLY sees
    macro dates `< d` (never same calendar date `d`, since US closes AFTER KR closes!).
    """
    pts = sorted(series_map.items())
    out = np.full(len(panel_dates), np.nan, dtype=np.float64)
    ptr = -1
    for i, d in enumerate(panel_dates):
        if strict_before:
            while ptr + 1 < len(pts) and pts[ptr + 1][0] < d:
                ptr += 1
        else:
            while ptr + 1 < len(pts) and pts[ptr + 1][0] <= d:
                ptr += 1
        if ptr >= 0:
            out[i] = float(pts[ptr][1])
    return out


def align_macro_to_panel(panel: MarketPanel, macro_raw: Dict[str, Dict[str, float]]) -> Dict[str, np.ndarray]:
    """Build strictly causal macro indicator arrays aligned to `panel.dates`."""
    is_kr = panel.market == "KR"
    vix = _align_series_causal(panel.dates, macro_raw.get("VIX", {}), strict_before=is_kr)
    tnx = _align_series_causal(panel.dates, macro_raw.get("TNX", {}), strict_before=is_kr)
    fx = _align_series_causal(panel.dates, macro_raw.get("USDKRW", {}), strict_before=False)
    soxx = _align_series_causal(panel.dates, macro_raw.get("SOXX", {}), strict_before=is_kr)
    hyg = _align_series_causal(panel.dates, macro_raw.get("HYG", {}), strict_before=is_kr)
    ief = _align_series_causal(panel.dates, macro_raw.get("IEF", {}), strict_before=is_kr)

    credit = np.where(np.isfinite(hyg) & np.isfinite(ief) & (ief > 0), hyg / ief, np.nan)
    return {
        "vix": vix,
        "vix_ma20": _rolling_mean(vix, 20),
        "tnx": tnx,
        "tnx_ret20": _pct_return(tnx, 20),
        "fx": fx,
        "fx_ma20": _rolling_mean(fx, 20),
        "fx_ret20": _pct_return(fx, 20),
        "soxx": soxx,
        "soxx_ret5": _pct_return(soxx, 5),
        "credit": credit,
        "credit_ma20": _rolling_mean(credit, 20),
        "credit_ma60": _rolling_mean(credit, 60),
        "credit_ret20": _pct_return(credit, 20),
    }


def classify_macro_regime_v3(
    panel: MarketPanel,
    aux: Dict[str, np.ndarray],
    macro: Dict[str, np.ndarray],
) -> Tuple[List[str], np.ndarray, np.ndarray]:
    """Macro-enhanced causal Regime Classifier v3 (v2 Hysteresis + Global Macro Leading Alarms).

    Adds 3 strictly causal leading stress alarms:
      1) VIX Fear Alarm: `vix >= 25` OR (`vix >= 20` and `vix > vix_ma20 * 1.25`)
      2) Credit Stress Alarm: `HYG/IEF < MA20` AND `< MA60` AND `20d <= -1.5%`
      3) Market-Specific Macro Shock:
           - KR: `USD/KRW 20d >= +2.5% & fx > fx_ma20` OR `SOXX 5d <= -6.0%`
           - US: `TNX 20d >= +12.0% & vix >= 18.0` OR `SOXX 5d <= -7.0%`

    Stress downgrade rule:
      - 0 alarms: unchanged from v2
      - 1 alarm : downgrades BULL -> SIDEWAYS (0.5x exposure pre-emptive shield)
      - 2+ alarms: downgrades to BEAR (0.0x new entries)
    """
    st_v2, sm_v2, _ = classify_stable_regime_v2(panel, aux)
    t_len = panel.n_days
    states_v3: List[str] = []
    size_v3 = np.zeros(t_len, dtype=np.float64)
    stress_arr = np.zeros(t_len, dtype=np.int32)

    is_kr = panel.market == "KR"
    for i in range(t_len):
        alarms = 0
        vix = macro["vix"][i]
        vix_m20 = macro["vix_ma20"][i]
        if np.isfinite(vix) and (vix >= 25.0 or (vix >= 20.0 and np.isfinite(vix_m20) and vix > vix_m20 * 1.25)):
            alarms += 1

        cr = macro["credit"][i]
        cr20, cr60, crr = macro["credit_ma20"][i], macro["credit_ma60"][i], macro["credit_ret20"][i]
        if np.isfinite(cr) and np.isfinite(cr20) and np.isfinite(cr60) and np.isfinite(crr):
            if cr < cr20 and cr < cr60 and crr <= -0.015:
                alarms += 1

        soxx5 = macro["soxx_ret5"][i]
        if is_kr:
            fx, fx20, fxr = macro["fx"][i], macro["fx_ma20"][i], macro["fx_ret20"][i]
            fx_alarm = np.isfinite(fx) and np.isfinite(fx20) and np.isfinite(fxr) and (fx > fx20) and (fxr >= 0.025)
            semi_alarm = np.isfinite(soxx5) and (soxx5 <= -0.060)
            if fx_alarm or semi_alarm:
                alarms += 1
        else:
            tnx_r = macro["tnx_ret20"][i]
            rate_alarm = np.isfinite(tnx_r) and (tnx_r >= 0.120) and np.isfinite(vix) and (vix >= 18.0)
            semi_alarm = np.isfinite(soxx5) and (soxx5 <= -0.070)
            if rate_alarm or semi_alarm:
                alarms += 1

        stress_arr[i] = alarms
        st = st_v2[i]
        if alarms >= 2 and st in (REGIME_BULL, REGIME_SIDEWAYS):
            st = REGIME_BEAR
        elif alarms == 1 and st == REGIME_BULL:
            st = REGIME_SIDEWAYS

        states_v3.append(st)
        size_v3[i] = 1.0 if st == REGIME_BULL else (0.5 if st == REGIME_SIDEWAYS else 0.0)

    return states_v3, size_v3, stress_arr


def build_event_block_mask(
    panel: MarketPanel,
    kr_bad_disc: Dict[str, List[dict]],
    us_earnings: Dict[str, List[str]],
    kr_cooldown_days: int = 20,
    us_pre_earn_days: int = 3,
) -> np.ndarray:
    """Return boolean (T, S) mask where True = entry BLOCKED by bad disclosure or imminent earnings."""
    T, S = panel.n_days, panel.n_symbols
    blocked = np.zeros((T, S), dtype=bool)
    dates = panel.dates

    if panel.market == "KR":
        for s_idx, sym in enumerate(panel.symbols):
            evs = kr_bad_disc.get(sym) or []
            for ev in evs:
                d_ev = ev["date"]
                # Strictly causal: filing on d_ev blocks entries strictly AFTER d_ev for cooldown days
                start_k = next((k for k, d in enumerate(dates) if d > d_ev), None)
                if start_k is not None:
                    blocked[start_k : min(T, start_k + kr_cooldown_days), s_idx] = True
    else:
        for s_idx, sym in enumerate(panel.symbols):
            e_dates = us_earnings.get(sym) or []
            for ed in e_dates:
                # Earnings calendar dates are known ahead of time -> avoid buying 1..3 trading days before
                ek = next((k for k, d in enumerate(dates) if d >= ed), None)
                if ek is not None:
                    lo = max(0, ek - us_pre_earn_days)
                    blocked[lo:ek, s_idx] = True
    return blocked


def run_v3_swing_backtest(
    panel: MarketPanel,
    scores: np.ndarray,
    ma20: np.ndarray,
    policy: ExitPolicy,
    start_date: str,
    end_date: str,
    allowed_symbols: Optional[np.ndarray] = None,
    size_mult_by_day: Optional[np.ndarray] = None,
    theme_by_sym_idx: Optional[List[str]] = None,
    max_per_theme: Optional[int] = None,
    event_block_mask: Optional[np.ndarray] = None,
    max_open_gap_pct: Optional[float] = None,
    cost_mult: float = 1.0,
) -> dict:
    """Causal swing backtest supporting v3 guards: max_per_theme, event_block_mask, max_open_gap_pct."""
    cfg = MARKET_CONFIG[panel.market]
    init_cash = float(cfg["initial_cash"])
    buy_cost = (cfg["buy_fee"] + cfg["slippage"]) * cost_mult
    sell_cost = (cfg["sell_fee"] + cfg["sell_tax"] + cfg["slippage"]) * cost_mult

    indices = [i for i, d in enumerate(panel.dates) if start_date <= d <= end_date]
    start_i, end_i = indices[0], indices[-1]
    allow = allowed_symbols if allowed_symbols is not None else np.ones(panel.n_symbols, dtype=bool)
    sz_arr = size_mult_by_day if size_mult_by_day is not None else np.ones(panel.n_days, dtype=np.float64)

    cash = init_cash
    positions: Dict[int, dict] = {}
    pending_sells: Dict[int, str] = {}
    pending_buys: List[Tuple[int, float]] = []  # (sym_idx, slot_mult)

    dates_out: List[str] = []
    equity_out: List[float] = []
    trades: List[dict] = []
    skipped_gap = 0
    skipped_theme = 0
    skipped_event = 0

    for t in range(start_i, end_i + 1):
        d_str = panel.dates[t]
        opens, highs, lows, closes, vols = panel.open[t], panel.high[t], panel.low[t], panel.close[t], panel.volume[t]

        # 1) Pending open sells
        for s_idx, reason in list(pending_sells.items()):
            pos = positions.get(s_idx)
            if pos is None:
                continue
            px, v = float(opens[s_idx]), float(vols[s_idx])
            if not (np.isfinite(px) and px > 0 and np.isfinite(v) and v > 0):
                continue
            proc = pos["shares"] * px * (1.0 - sell_cost)
            cash += proc
            trades.append({"symbol": panel.symbols[s_idx], "net_pnl": proc - pos["cost"], "ret_pct": (proc / pos["cost"] - 1.0) * 100.0, "reason": reason})
            del positions[s_idx]
        pending_sells.clear()

        # 2) Pending open buys (with optional max_open_gap_pct & max_per_theme enforcement)
        if pending_buys:
            eq_open = cash + sum(
                pos["shares"] * (float(opens[s]) if np.isfinite(opens[s]) and opens[s] > 0 else pos["entry_px"])
                for s, pos in positions.items()
            )
            for s_idx, smult in pending_buys:
                if len(positions) >= policy.max_positions or s_idx in positions:
                    continue
                px, v = float(opens[s_idx]), float(vols[s_idx])
                if not (np.isfinite(px) and px > 0 and np.isfinite(v) and v > 0):
                    continue
                # Overheated gap-up chase guard
                if max_open_gap_pct is not None and t > 0:
                    prev_c = float(panel.close[t - 1, s_idx])
                    if np.isfinite(prev_c) and prev_c > 0 and (px / prev_c - 1.0) > max_open_gap_pct:
                        skipped_gap += 1
                        continue
                # Theme diversification guard
                if max_per_theme is not None and theme_by_sym_idx is not None:
                    th = theme_by_sym_idx[s_idx]
                    cnt = sum(1 for s in positions if theme_by_sym_idx[s] == th)
                    if cnt >= max_per_theme:
                        skipped_theme += 1
                        continue
                alloc = min(cash * 0.995, (eq_open / float(policy.max_positions)) * smult)
                if alloc < init_cash * 0.02:
                    continue
                epx = px * (1.0 + buy_cost)
                sh = int(alloc // epx) if panel.market == "KR" else (alloc / epx)
                if sh <= 0:
                    continue
                spent = sh * epx
                cash -= spent
                positions[s_idx] = {
                    "shares": float(sh),
                    "entry_px": spent / float(sh),
                    "cost": spent,
                    "entry_day": t,
                    "peak_high": px,
                }
        pending_buys.clear()

        # 3) Intraday stop-loss / trailing stop
        for s_idx in list(positions.keys()):
            pos = positions[s_idx]
            o, h, l = float(opens[s_idx]), float(highs[s_idx]), float(lows[s_idx])
            if not (np.isfinite(o) and np.isfinite(h) and np.isfinite(l) and o > 0):
                continue
            stop_px = pos["entry_px"] * (1.0 - policy.stop_loss_pct)
            trail_px = -1.0
            if policy.trailing_stop_pct is not None:
                act = pos["entry_px"] * (1.0 + (policy.trailing_activate_pct or 0.0))
                if pos["peak_high"] >= act:
                    trail_px = pos["peak_high"] * (1.0 - policy.trailing_stop_pct)
            eff_stop = max(stop_px, trail_px)
            ex_px = None
            reason = ""
            if o <= eff_stop:
                ex_px = o
                reason = "trail_gap" if trail_px >= stop_px else "stop_gap"
            elif l <= eff_stop:
                ex_px = eff_stop
                reason = "trail" if trail_px >= stop_px else "stop"
            if ex_px is not None:
                proc = pos["shares"] * ex_px * (1.0 - sell_cost)
                cash += proc
                trades.append({"symbol": panel.symbols[s_idx], "net_pnl": proc - pos["cost"], "ret_pct": (proc / pos["cost"] - 1.0) * 100.0, "reason": reason})
                del positions[s_idx]
            else:
                pos["peak_high"] = max(pos["peak_high"], h)

        # 4) End-of-day mark-to-market
        mtm = cash + sum(
            pos["shares"] * (float(closes[s]) if np.isfinite(closes[s]) and closes[s] > 0 else pos["entry_px"])
            for s, pos in positions.items()
        )
        dates_out.append(d_str)
        equity_out.append(mtm)
        if t >= end_i:
            break

        # 5) End-of-day exit & entry signals strictly <= t
        for s_idx, pos in positions.items():
            held = t - pos["entry_day"]
            c_px, m20 = float(closes[s_idx]), float(ma20[t, s_idx])
            if policy.exit_below_ma20_after_days is not None and held >= policy.exit_below_ma20_after_days:
                if np.isfinite(c_px) and np.isfinite(m20) and c_px < m20:
                    pending_sells[s_idx] = "ma20_exit"
                    continue
            if held >= policy.max_hold_days:
                pending_sells[s_idx] = "max_hold"

        sm_t = float(sz_arr[t])
        open_slots = policy.max_positions - (len(positions) - len(pending_sells))
        if sm_t > 0.0 and open_slots > 0:
            cands = []
            for s_idx in range(panel.n_symbols):
                if not allow[s_idx] or s_idx in positions:
                    continue
                sc = float(scores[t, s_idx])
                if not (np.isfinite(sc) and sc > 0.0):
                    continue
                if event_block_mask is not None and event_block_mask[t, s_idx]:
                    skipped_event += 1
                    continue
                cands.append((sc, s_idx))
            cands.sort(key=lambda x: (-x[0], x[1]))
            # Queue extra candidates so theme/gap skips can cleanly fall through to the next rank!
            pending_buys = [(s_idx, sm_t) for _, s_idx in cands[: open_slots + 6]]

    eq = np.array(equity_out, dtype=np.float64)
    n_tr = len(trades)
    win_r = (sum(1 for x in trades if x["net_pnl"] > 0) / n_tr * 100.0) if n_tr else 0.0
    return {
        "dates": dates_out,
        "equity": eq,
        "trades": trades,
        "n_trades": n_tr,
        "win_rate_pct": win_r,
        "skipped": {"gap": skipped_gap, "theme": skipped_theme, "event": skipped_event},
    }


def measure_regime_error_rates(panel: MarketPanel, states: List[str], start_date: str, end_date: str) -> dict:
    idxs = [i for i, d in enumerate(panel.dates) if start_date <= d <= end_date and i + 20 < panel.n_days]
    switches = sum(1 for k in range(1, len(idxs)) if states[idxs[k]] != states[idxs[k - 1]])
    bull_i = [i for i in idxs if states[i] == REGIME_BULL]
    bear_i = [i for i in idxs if states[i] in (REGIME_BEAR, REGIME_SHOCK)]
    b_fwd = np.array([panel.bench_close[i + 20] / panel.bench_close[i] - 1.0 for i in bull_i]) if bull_i else np.array([])
    r_fwd = np.array([panel.bench_close[i + 20] / panel.bench_close[i] - 1.0 for i in bear_i]) if bear_i else np.array([])
    crashes = [i for i in idxs if (panel.bench_close[i + 20] / panel.bench_close[i] - 1.0) <= -0.05]
    crash_warned = float(np.mean([states[i] != REGIME_BULL for i in crashes]) * 100.0) if crashes else 0.0
    return {
        "switches": switches,
        "avg_dur_d": round(len(idxs) / max(switches, 1), 1),
        "bull_days": len(bull_i),
        "bull_avg20_pct": round(float(np.mean(b_fwd) * 100.0), 2) if len(b_fwd) else 0.0,
        "bull_err3_pct": round(float(np.mean(b_fwd <= -0.03) * 100.0), 1) if len(b_fwd) else 0.0,
        "bear_days": len(bear_i),
        "bear_miss5_pct": round(float(np.mean(r_fwd >= 0.05) * 100.0), 1) if len(r_fwd) else 0.0,
        "crash_warn_pct": round(crash_warned, 1),
        "crash_miss_bull_pct": round(100.0 - crash_warned, 1),
    }


def run_market_v3(market: str, macro_raw: dict, kr_bad: dict, us_earn: dict) -> dict:
    if market == "KR":
        panel, meta = load_expanded_kr_panel()
        fund = load_fundamentals("KR")
        ai_mode = "excess"
        tiers = np.array([meta[s]["tier"] for s in panel.symbols])
        in_base = np.array([bool(meta[s]["in_base108"]) for s in panel.symbols])
        allowed = tiers == "대형우량주"
        m_unseen = ((tiers == "대형우량주") | (tiers == "중형주")) & (~in_base)
    else:
        panel, meta = load_expanded_us_panel()
        fund = load_fundamentals("US")
        ai_mode = "raw"
        in_base = np.array([bool(meta[s]["in_base107"]) for s in panel.symbols])
        allowed = np.ones(panel.n_symbols, dtype=bool)
        m_unseen = ~in_base

    fp = build_causal_fundamental_panel(panel, fund)
    f_tech, a = build_features(panel)
    macro = align_macro_to_panel(panel, macro_raw)
    st_v1, sm_v1, _ = classify_four_state_regime(panel, a)
    st_v2, sm_v2, _ = classify_stable_regime_v2(panel, a)
    st_v3, sm_v3, stress_v3 = classify_macro_regime_v3(panel, a, macro)

    # Also test hybrid v1 + macro stress (keeps v1 speed + macro alarms!)
    sm_v1_mac = np.where(stress_v3 >= 2, 0.0, np.where((stress_v3 == 1) & (sm_v1 >= 1.0), 0.5, sm_v1))

    err_cmp = {
        "v1": measure_regime_error_rates(panel, st_v1, "2022-07-01", "2026-12-18"),
        "v2": measure_regime_error_rates(panel, st_v2, "2022-07-01", "2026-12-18"),
        "v3": measure_regime_error_rates(panel, st_v3, "2022-07-01", "2026-12-18"),
    }

    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, f_tech, mode=ai_mode)
    ma120 = _rolling_mean(panel.close, 120)
    ma200 = _rolling_mean(panel.close, 200)
    ma240 = _rolling_mean(panel.close, 240)
    ch60 = compute_causal_regression_channel(panel.close, window=60, k_up=1.35, k_dn=1.15)
    ma120_p20 = np.vstack([np.full((20, panel.n_symbols), np.nan), ma120[:-20]])
    ma120_up = np.isfinite(ma120) & np.isfinite(ma120_p20) & (ma120 > ma120_p20)

    has_f = fp["has_fund"] > 0.5
    prof_ok = (~has_f) | (fp["op_profitable"] >= 0.5) | (fp["turnaround"] >= 0.5)
    above_240 = (~np.isfinite(ma240)) | (panel.close >= ma240)

    if market == "KR":
        bot_v2, _ = build_bot5_v2_scores(panel, f_tech, a, ens_pred)
        sc_base = np.where(np.isfinite(bot_v2) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * bot_v2, np.nan)
        up_pool = prof_ok & np.isfinite(ch60["slope"]) & (ch60["slope"] > 0.0005) & (ch60["width"] >= 0.10) & np.isfinite(ma120) & (panel.close >= ma120 * 0.96) & ma120_up
    else:
        rs_b = score_rule_momentum(panel, a, use_regime=False)
        abs_g = build_absolute_momentum_guard(panel, f_tech, a)
        # Use our verified MA240 baseline for US!
        sc_base = np.where(above_240 & np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70), 0.55 * ens_rank + 0.45 * a["rs_60d_rank"], np.nan)
        up_pool = above_240 & prof_ok & np.isfinite(ch60["slope"]) & (ch60["slope"] > 0.0005) & (ch60["width"] >= 0.10) & np.isfinite(ma120) & (panel.close >= ma120 * 0.96) & ma120_up

    qv_safe = np.where(np.isfinite(fp["quality_value_score"]), fp["quality_value_score"], 0.5)
    rank_ch = 0.45 * a["rs_60d_rank"] + 0.35 * np.where(np.isfinite(ens_rank), ens_rank, 0.5) + 0.20 * qv_safe

    theme_lookup = _load_theme_lookup(market, meta)
    theme_by_idx = [theme_lookup.get(s, f"UNMAPPED_{s}") for s in panel.symbols]
    ev_block = build_event_block_mask(panel, kr_bad, us_earn)

    init_cash = float(MARKET_CONFIG[market]["initial_cash"])
    pol_ch1 = ChannelPolicy(name="ch1", max_slots=4, entry_z=-1.0, exit_z=1.2, use_regime_pause=False, trend_break_stop_pct=None)

    specs = [
        (f"{market}_V2_기존챔피언(기준)", "기존 v2 기준선 (거시·테마·이벤트 가드 없음)", sm_v1, None, None, None),
        (f"{market}_V3A_거시장세v3(VIX·환율·신용)", "거시 장세 v3 (v2+VIX·금리·환율·SOXX·신용)", sm_v3, None, None, None),
        (f"{market}_V3B_거시장세v1+매크로경보", "기존 v1 속도 + 거시 매크로 경보 결합", sm_v1_mac, None, None, None),
        (f"{market}_V3C_테마중복방지(테마당1종목)", "동일 테마 최대 1종목 제한 (섹터 쏠림 방지)", sm_v1, 1, None, None),
        (f"{market}_V3D_공시실적+과열갭4%차단", "유상증자/CB·실적발표 3일전·시가+4% 갭 차단", sm_v1, None, ev_block, 0.04),
        (f"{market}_V3E_풀패키지(v1매크로+테마+공시갭)", "v1+거시경보 + 테마당1종목 + 공시/실적 + 갭4%차단", sm_v1_mac, 1, ev_block, 0.04),
        (f"{market}_V3F_풀패키지(v3거시+테마+공시갭)", "거시장세v3 + 테마당1종목 + 공시/실적 + 갭4%차단", sm_v3, 1, ev_block, 0.04),
    ]

    rows: List[dict] = []
    yearly: List[dict] = []
    curves_45: Dict[str, List[dict]] = {}

    for pname, sd, ed in PERIODS:
        bh = benchmark_buy_and_hold(panel, sd, ed)
        rows.append(_pack_eq(market, pname, f"벤치마크_{MARKET_CONFIG[market]['benchmark']}", "지수 단순 보유", bh.dates, bh.equity, bh.equity, 0, 0.0))
        if pname == "full_4.5y":
            curves_45[f"벤치마크_{MARKET_CONFIG[market]['benchmark']}"] = _downsample_curve(bh.dates, bh.equity)

        res_cache: Dict[str, Tuple[dict, dict]] = {}
        for mid, desc, sm_use, m_th, ev_m, g_max in specs:
            r1 = run_v3_swing_backtest(panel, sc_base, a["ma20"], POL_CONC_3, sd, ed, allowed, sm_use, theme_by_idx, m_th, ev_m, g_max, cost_mult=1.0)
            r15 = run_v3_swing_backtest(panel, sc_base, a["ma20"], POL_CONC_3, sd, ed, allowed, sm_use, theme_by_idx, m_th, ev_m, g_max, cost_mult=1.5)
            ru = run_v3_swing_backtest(panel, sc_base, a["ma20"], POL_CONC_3, sd, ed, m_unseen, sm_use, theme_by_idx, m_th, ev_m, g_max, cost_mult=1.0)
            u_ret = (float(ru["equity"][-1]) / float(ru["equity"][0]) - 1.0) * 100.0
            res_cache[mid] = (r1, r15)
            sk = r1["skipped"]
            note = f"OOS {u_ret:+.1f}% | skip(th={sk['theme']},ev={sk['event']},gap={sk['gap']})"
            rows.append(_pack_eq(market, pname, mid, desc, r1["dates"], r1["equity"], r15["equity"], r1["n_trades"], r1["win_rate_pct"], extra=note))
            if pname == "full_4.5y":
                curves_45[mid] = _downsample_curve(r1["dates"], r1["equity"])

        # All-weather v3 blend!
        if market == "KR":
            c1 = run_channel_rotation_backtest(panel, rank_ch, up_pool, ch60, ma200, pol_ch1, sd, ed, allowed_symbols=allowed, regime_states=st_v3, cost_mult=1.0)
            c15 = run_channel_rotation_backtest(panel, rank_ch, up_pool, ch60, ma200, pol_ch1, sd, ed, allowed_symbols=allowed, regime_states=st_v3, cost_mult=1.5)
            p_idx = [i for i, d in enumerate(panel.dates) if sd <= d <= ed]
            w50 = {REGIME_BULL: (0.50, 0.50), REGIME_SIDEWAYS: (0.50, 0.50), REGIME_BEAR: (0.50, 0.50), REGIME_SHOCK: (0.50, 0.50)}
            r_v3e, r_v3e_15 = res_cache[f"{market}_V3E_풀패키지(v1매크로+테마+공시갭)"]
            eq_aw = _run_sleeve_tilted_blend(bh.dates, r_v3e["equity"], c1["equity"], [st_v3[i] for i in p_idx], w50, init_cash, switch_cost=0.0)
            eq_aw15 = _run_sleeve_tilted_blend(bh.dates, r_v3e_15["equity"], c15["equity"], [st_v3[i] for i in p_idx], w50, init_cash, switch_cost=0.0)
            lbl_aw = "KR_V3G_올웨더50대50(V3E+채널회전)"
            rows.append(_pack_eq(market, pname, lbl_aw, "V3E 풀패키지 50% + 사용자님 채널회전 50% 상시 병행", bh.dates, eq_aw, eq_aw15, r_v3e["n_trades"] + c1["metrics"]["n_trades"], round(0.5 * (r_v3e["win_rate_pct"] + c1["metrics"]["win_rate_pct"]), 1)))
            if pname == "full_4.5y":
                curves_45[lbl_aw] = _downsample_curve(bh.dates, eq_aw)
        else:
            # US v3 auto-switching using macro-enhanced regime v3 + MA240!
            u_v3 = run_unified_regime_switch_backtest(panel, np.where(ev_block, np.nan, sc_base), rank_ch, up_pool, ch60, a["ma20"], st_v3, sd, ed, allowed_symbols=allowed, cost_mult=1.0)
            u_v3_15 = run_unified_regime_switch_backtest(panel, np.where(ev_block, np.nan, sc_base), rank_ch, up_pool, ch60, a["ma20"], st_v3, sd, ed, allowed_symbols=allowed, cost_mult=1.5)
            lbl_aw = "US_V3G_거시장세v3_자동스위칭(240선+어닝회피)"
            rows.append(_pack_eq(market, pname, lbl_aw, "거시장세v3 자동스위칭 (강세=US_M2+240선 / 횡보=채널 / 하락=휴식)", u_v3["dates"], u_v3["equity"], u_v3_15["equity"], u_v3["metrics"]["n_trades"], u_v3["metrics"]["win_rate_pct"]))
            if pname == "full_4.5y":
                curves_45[lbl_aw] = _downsample_curve(u_v3["dates"], u_v3["equity"])

    # Yearly breakdown for key models
    for yn, sd, ed in YEAR_WINDOWS:
        bh = benchmark_buy_and_hold(panel, sd, ed)
        yearly.append({"market": market, "year": yn, "model": f"벤치마크_{MARKET_CONFIG[market]['benchmark']}", "cum_ret_pct": round(bh.metrics["cum_ret_pct"], 2)})
        for mid, _, sm_use, m_th, ev_m, g_max in [specs[0], specs[1], specs[2], specs[5], specs[6]]:
            ry = run_v3_swing_backtest(panel, sc_base, a["ma20"], POL_CONC_3, sd, ed, allowed, sm_use, theme_by_idx, m_th, ev_m, g_max, cost_mult=1.0)
            ret = (float(ry["equity"][-1]) / float(ry["equity"][0]) - 1.0) * 100.0
            yearly.append({"market": market, "year": yn, "model": mid, "cum_ret_pct": round(ret, 2)})

    t_last = panel.n_days - 1
    cur_macro = {
        "date": panel.dates[t_last],
        "vix": round(float(macro["vix"][t_last]), 2),
        "tnx": round(float(macro["tnx"][t_last]), 2),
        "usdkrw": round(float(macro["fx"][t_last]), 1),
        "soxx_5d_pct": round(float(macro["soxx_ret5"][t_last]) * 100.0, 2),
        "credit_20d_pct": round(float(macro["credit_ret20"][t_last]) * 100.0, 2),
        "stress_alarms": int(stress_v3[t_last]),
        "regime_v2": REGIME_KR_LABELS[st_v2[t_last]],
        "regime_v3": REGIME_KR_LABELS[st_v3[t_last]],
    }
    return {
        "cur_macro": cur_macro,
        "error_rates": err_cmp,
        "rows": rows,
        "yearly": yearly,
        "curves": curves_45,
    }


def write_outputs(payload: dict) -> None:
    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_STUDY_DIR / "v3_macro_study.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    all_rows = payload["KR"]["rows"] + payload["US"]["rows"]
    with (OUT_REPORT_DIR / "summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)

    lines = [
        "# 버전 3 (v3) 글로벌 거시 장세 + 테마 중복방지 + 악재공시·실적·과열갭 차단 4.5년 검증 보고서",
        "",
        "> **주의:** 과거 데이터 기반 모의(PAPER) 검증이며 미래 수익을 보장하지 않습니다.",
        "",
    ]
    for mkt in ("KR", "US"):
        er = payload[mkt]["error_rates"]
        lines.append(f"## {mkt} 장세 판단기 오판율 비교 (v1 vs v2 vs v3 · 향후 20거래일 기준)")
        lines.append("| 버전 | 전환수(평균일) | 강세장 -3% 오판율 | 향후 1달 -5% 폭락 사전경고율 | 하락장 +5% 반등놓침 |")
        lines.append("|---|---:|---:|---:|---:|")
        for k in ("v1", "v2", "v3"):
            e = er[k]
            lines.append(f"| **{k}** | {e['switches']}회 ({e['avg_dur_d']}일) | {e['bull_err3_pct']:.1f}% | **{e['crash_warn_pct']:.1f}%** | {e['bear_miss5_pct']:.1f}% |")
        lines.append("")
        lines.append(f"### {mkt} 4.5년 단계별 성과 비교")
        lines.append("| 모델 | 누적수익률 | 연복리 | 샤프 | MDD | 칼마 | 거래수 | 승률 | 비용1.5x | 비고 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---|")
        for r in [x for x in payload[mkt]["rows"] if x["period"] == "full_4.5y"]:
            lines.append(
                f"| {r['model']} | {r['cum_ret_pct']:+.2f}% | {r['cagr_pct']:+.2f}% | {r['sharpe']:+.2f} | "
                f"-{r['mdd_pct']:.1f}% | {r['calmar']:.2f} | {r['n_trades']} | {r['win_rate_pct']:.1f}% | {r['cost_1.5x_pct']:+.2f}% | {r['note']} |"
            )
        lines.append("")
    (OUT_REPORT_DIR / "analysis.md").write_text("\n".join(lines), encoding="utf-8")

    data_json = json.dumps(payload, ensure_ascii=False)
    html = f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"/><title>버전 3 (v3) 거시 장세 + 테마·공시·갭 차단 비교 대시보드</title>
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
</style></head><body><div class="wrap">
  <h1>🛡️ 버전 3 (v3) 글로벌 거시 장세 + 테마·공시·과열갭 차단 검증 대시보드</h1>
  <div class="sub">VIX · 미국10년금리 · 원/달러 · SOXX · HYG/IEF 신용스프레드 + 테마 중복방지 + DART 악재공시/미국 실적발표 회피 + 시가+4% 갭 차단 · PAPER 전용</div>
  <div class="notice">⚠️ 과거 데이터 기반 모의(PAPER) 검증이며 미래 수익을 보장하지 않습니다.</div>
  <div class="tabs">
    <button class="tab active" id="btn-KR" onclick="selectMarket('KR')">🇰🇷 국내 대형우량주 (158종목)</button>
    <button class="tab" id="btn-US" onclick="selectMarket('US')">🇺🇸 미국 확장 (284종목 + 240선)</button>
  </div>
  <div id="period-tabs" class="tabs"></div>
  <div id="kpi-grid" class="grid"></div>
  <div class="card"><h2>장세 판단기 오판율 비교 (v1 vs v2 vs v3 · 향후 20거래일 기준)</h2><table id="err-table"></table></div>
  <div class="card"><h2>4.5년 누적 수익률 곡선 (v2 기준선 vs v3 단계별 개선)</h2><div id="chart-legend" class="legend"></div><svg id="eq-svg" viewBox="0 0 1120 320" width="100%" height="320" style="background:#0a1020;border-radius:8px;border:1px solid #24304f;"></svg></div>
  <div class="card"><h2>v2 vs v3 기능별(Ablation) 성과 비교</h2><div style="overflow-x:auto;"><table id="cmp-table"></table></div></div>
  <div class="card"><h2>연도별 수익률 비교 (2022H2 ~ 2026)</h2><div style="overflow-x:auto;"><table id="yr-table"></table></div></div>
</div><script>
const DATA = {data_json};
let curMkt = "KR", curPeriod = "full_4.5y";
const COLORS = ["#94a3b8","#60a5fa","#38bdf8","#fbbf24","#f472b6","#a78bfa","#34d399","#fb923c","#22d3ee"];
function fmtPct(v) {{ if (v === null || v === undefined || Number.isNaN(v)) return "—"; return `<span class="${{v>=0?'pos':'neg'}}">${{v>=0?'+':''}}${{Number(v).toFixed(2)}}%</span>`; }}
function fmtNum(v, d=2, s="") {{ return (v===null||v===undefined||Number.isNaN(v)) ? "—" : Number(v).toFixed(d)+s; }}
function selectMarket(m) {{ curMkt = m; document.getElementById("btn-KR").classList.toggle("active", m==="KR"); document.getElementById("btn-US").classList.toggle("active", m==="US"); render(); }}
function selectPeriod(p) {{ curPeriod = p; render(); }}
function renderEquity(curves) {{
  const svg = document.getElementById("eq-svg"), leg = document.getElementById("chart-legend"), keys = Object.keys(curves);
  let minY = 0, maxY = 10, allDates = [];
  keys.forEach(k => {{ curves[k].forEach(pt => {{ if (pt.r < minY) minY = pt.r; if (pt.r > maxY) maxY = pt.r; }}); if (curves[k].length > allDates.length) allDates = curves[k].map(x => x.d); }});
  const pad = Math.max(5, (maxY - minY) * 0.08); minY -= pad; maxY += pad;
  const W = 1120, H = 320, L = 62, R = 20, T = 18, B = 32;
  const xOf = (i, n) => L + (i / Math.max(1, n - 1)) * (W - L - R);
  const yOf = (v) => T + (1 - (v - minY) / Math.max(1e-6, maxY - minY)) * (H - T - B);
  let g = "", legHtml = "";
  for (let i = 0; i <= 4; i++) {{ const val = minY + (i/4)*(maxY-minY), y = yOf(val); g += `<line x1="${{L}}" y1="${{y}}" x2="${{W-R}}" y2="${{y}}" stroke="#1e293b"/><text x="${{L-8}}" y="${{y+4}}" fill="#94a3b8" font-size="11" text-anchor="end">${{val.toFixed(0)}}%</text>`; }}
  keys.forEach((k, idx) => {{
    const arr = curves[k]; if (!arr || arr.length < 2) return;
    const col = COLORS[idx % COLORS.length], dash = k.includes("벤치마크") ? 'stroke-dasharray="5 4"' : "";
    g += `<polyline fill="none" stroke="${{col}}" stroke-width="2.1" ${{dash}} points="${{arr.map((pt,i)=>`${{xOf(i,arr.length).toFixed(1)}},${{yOf(pt.r).toFixed(1)}}`).join(' ')}}"/>`;
    const lr = arr[arr.length-1].r;
    legHtml += `<span><span class="dot" style="background:${{col}}"></span>${{k}} (${{lr>=0?'+':''}}${{lr.toFixed(1)}}%)</span>`;
  }});
  if (allDates.length >= 2) [0, Math.floor(allDates.length/2), allDates.length-1].forEach(idx => {{ g += `<text x="${{xOf(idx,allDates.length)}}" y="${{H-10}}" fill="#94a3b8" font-size="11" text-anchor="middle">${{allDates[idx]}}</text>`; }});
  svg.innerHTML = g; leg.innerHTML = legHtml;
}}
function render() {{
  const d = DATA[curMkt], cm = d["cur_macro"];
  const periods = [...new Set(d["rows"].map(r => r["period"]))];
  document.getElementById("period-tabs").innerHTML = periods.map(p => `<button class="tab ${{p===curPeriod?'active':''}}" onclick="selectPeriod('${{p}}')">기간: ${{p}}</button>`).join("");
  const pRows = d["rows"].filter(r => r["period"] === curPeriod);
  const bestSh = pRows.filter(r => !r["model"].includes("벤치마크")).sort((a,b) => b["sharpe"] - a["sharpe"])[0];
  document.getElementById("kpi-grid").innerHTML = `
    <div class="kpi"><div class="lbl">현재 거시 지표 (${{cm["date"]}})</div><div class="val gold">VIX ${{cm["vix"]}} · 금리 ${{cm["tnx"]}}% · 환율 ${{cm["usdkrw"]}}</div></div>
    <div class="kpi"><div class="lbl">거시 경보 & v3 장세</div><div class="val">${{cm["regime_v3"]}} <span style="font-size:12px;color:#94a3b8;">(경보 ${{cm["stress_alarms"]}}개 · v2: ${{cm["regime_v2"]}})</span></div></div>
    <div class="kpi"><div class="lbl">최고 샤프 모델 (${{curPeriod}})</div><div class="val">${{bestSh ? fmtPct(bestSh["cum_ret_pct"]) : "—"}} <span style="font-size:12px;color:#94a3b8;">${{bestSh ? bestSh["model"] : ""}} (Sh ${{bestSh ? bestSh["sharpe"] : ""}}, MDD -${{bestSh ? bestSh["mdd_pct"] : ""}}%)</span></div></div>
  `;
  let eh = "<thead><tr><th>버전</th><th>전환수 (평균유지)</th><th>강세장 20일평균</th><th>강세장 -3% 오판율</th><th>향후1달 -5% 폭락 사전경고율</th><th>하락장 +5% 반등놓침</th></tr></thead><tbody>";
  ["v1","v2","v3"].forEach(k => {{ const e = d["error_rates"][k]; eh += `<tr class="${{k==='v3'?'hl':''}}"><td><b>${{k}}</b></td><td>${{e["switches"]}}회 (${{e["avg_dur_d"]}}일)</td><td>${{fmtPct(e["bull_avg20_pct"])}}</td><td>${{e["bull_err3_pct"]}}%</td><td class="pos"><b>${{e["crash_warn_pct"]}}%</b></td><td>${{e["bear_miss5_pct"]}}%</td></tr>`; }});
  document.getElementById("err-table").innerHTML = eh + "</tbody>";
  renderEquity(d["curves"]);
  let th = "<thead><tr><th>모델</th><th>설명</th><th>누적수익률</th><th>연복리</th><th>샤프</th><th>MDD</th><th>칼마</th><th>거래수</th><th>승률</th><th>비용1.5x</th><th>상세</th></tr></thead><tbody>";
  pRows.forEach(r => {{
    const isHl = bestSh && r["model"] === bestSh["model"];
    th += `<tr class="${{isHl?'hl':''}}"><td><b>${{r["model"]}}</b></td><td style="color:#94a3b8;">${{r["desc"]}}</td><td>${{fmtPct(r["cum_ret_pct"])}}</td><td>${{fmtPct(r["cagr_pct"])}}</td><td>${{fmtNum(r["sharpe"],2)}}</td><td class="neg">-${{fmtNum(r["mdd_pct"],1,"%")}}</td><td>${{fmtNum(r["calmar"],2)}}</td><td>${{r["n_trades"]}}</td><td>${{fmtNum(r["win_rate_pct"],1,"%")}}</td><td>${{fmtPct(r["cost_1.5x_pct"])}}</td><td style="font-size:11px;color:#94a3b8;">${{r["note"]}}</td></tr>`;
  }});
  document.getElementById("cmp-table").innerHTML = th + "</tbody>";
  const yrs = [...new Set(d["yearly"].map(x => x["year"]))], mods = [...new Set(d["yearly"].map(x => x["model"]))];
  let yh = "<thead><tr><th>모델</th>" + yrs.map(y=>`<th>${{y}}</th>`).join("") + "</tr></thead><tbody>";
  mods.forEach(m => {{ yh += `<tr><td><b>${{m}}</b></td>` + yrs.map(y => {{ const r = d["yearly"].find(x=>x["model"]===m && x["year"]===y); return `<td>${{r?fmtPct(r["cum_ret_pct"]):"—"}}</td>`; }}).join("") + "</tr>"; }});
  document.getElementById("yr-table").innerHTML = yh + "</tbody>";
}}
selectMarket("KR");
</script></body></html>
"""
    (OUT_REPORT_DIR / "index.html").write_text(html, encoding="utf-8")


def main() -> None:
    macro_raw = json.loads(MACRO_DAILY_PATH.read_text(encoding="utf-8"))
    kr_bad = json.loads(KR_BAD_DISC_PATH.read_text(encoding="utf-8")) if KR_BAD_DISC_PATH.exists() else {}
    us_earn = json.loads(US_EARNINGS_PATH.read_text(encoding="utf-8")) if US_EARNINGS_PATH.exists() else {}

    kr = run_market_v3("KR", macro_raw, kr_bad, us_earn)
    us = run_market_v3("US", macro_raw, kr_bad, us_earn)
    payload = {"KR": kr, "US": us}
    write_outputs(payload)

    for mkt in ("KR", "US"):
        print(f"\n================ {mkt} VERSION 3 (v3) ABLATION & COMPARISON ================")
        print("Current Macro:", payload[mkt]["cur_macro"])
        print("Regime Error Rates (v1 vs v2 vs v3):")
        for k in ("v1", "v2", "v3"):
            e = payload[mkt]["error_rates"][k]
            print(f"  [{k}] sw={e['switches']:3d}({e['avg_dur_d']:4.1f}d) | bull20={e['bull_avg20_pct']:+5.2f}% | bullErr3={e['bull_err3_pct']:4.1f}% | crashWarn={e['crash_warn_pct']:4.1f}% | bearMiss5={e['bear_miss5_pct']:4.1f}%")
        for p in ("full_4.5y", "recent_3y", "recent_1y"):
            print(f"\n--- {mkt} {p} ---")
            for r in [x for x in payload[mkt]["rows"] if x["period"] == p]:
                print(
                    f"{r['model']:36s} | ret={r['cum_ret_pct']:+7.2f}% | sh={r['sharpe']:+5.2f} | "
                    f"mdd=-{r['mdd_pct']:4.1f}% | cal={r['calmar']:4.2f} | tr={r['n_trades']:3d} | "
                    f"win={r['win_rate_pct']:4.1f}% | c1.5={r['cost_1.5x_pct']:+7.2f}% | {r['note']}"
                )


if __name__ == "__main__":
    main()
