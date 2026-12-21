"""Long-Term Uptrend Channel Wave Rotation + Scaled Averaging (물타기) Backtest Study (KR & US).

Models the user's & Park Doo-hwan-style active trend-channel rotation methodology with 100% causal
Point-in-Time rigor (zero look-ahead, next-day OPEN execution, exact KR 0.33% / US 0.13% costs,
zero leverage/margin):

  1. Collect a focused pool of profitable long-term uptrend quality stocks (MA120 uptrend + PIT 흑자).
  2. Fit a strictly causal rolling 60-day linear regression channel (upper resistance & lower support)
     to capture wave amplitude (>= 10% channel width).
  3. Buy Tranche 1 (40% of slot) near the lower trendline (`z <= -1.0`); average down via Tranche 2
     (30% at -6% from avg) and Tranche 3 (30% at -12% from avg) with NO short-term -7% stop-loss.
  4. Take profit near the upper trendline (`z >= +1.25` & profit >= +4%) and wait to re-buy the same
     stock when it pulls back to the lower trendline again!

Progressive Safety-Guard Ablation (comparing directly against Technical-Only Champions KR_M2 / US_M2):
  - CH1: Pure Channel Rotation + 3-Tranche Averaging (NO bear-market pause, NO trend-break exit)
  - CH2: CH1 + 4-State Regime Pause Switch (halts new buys & averaging in BEAR/SHOCK!)
  - CH3: CH2 + Long-Term Trend-Break Replacement (replaces ONLY when stock breaks MA200/MA120 for 5d AND < -18%)
  - CH4: CH3 + Concentrated 3-Slot AI+Profitable Trend Selection (tighter top-tier uptrend pool)
  - CH5: Existing Technical-Only Champion (KR_M2 / US_M2) baseline
  - CH6: Dual Blend (50% CH3/CH4 Channel Wave Rotation + 50% Existing Champion)

Safety:
  - Offline research / PAPER ONLY. Zero edits to app/, data/, .env, or live order locks.
"""
from __future__ import annotations

import csv
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from champion_study import POL_CONC_3, _downsample_curve, build_multi_horizon_ai_ensemble  # noqa: E402
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from engine import BacktestResult, benchmark_buy_and_hold, run_backtest  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _cross_sectional_rank, _rolling_mean, build_features  # noqa: E402
from regime import REGIME_BEAR, REGIME_SHOCK, classify_four_state_regime, describe_regime_at  # noqa: E402
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS, _blend_two_results  # noqa: E402

OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-channel-rotation-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-channel-rotation"

PERIODS: List[Tuple[str, str, str]] = [
    ("full_4.5y", "2022-07-01", "2026-12-18"),
    ("recent_3y", "2023-12-19", "2026-12-18"),
    ("recent_1y", "2025-12-19", "2026-12-18"),
]


def compute_causal_regression_channel(
    close: np.ndarray,
    window: int = 60,
    k_up: float = 1.35,
    k_dn: float = 1.15,
) -> Dict[str, np.ndarray]:
    """Strictly causal rolling linear-regression trend channel on log(close).

    At day t, uses ONLY close[t - window + 1 : t + 1].
    Returns (T, S) arrays:
      - `slope`: daily log-trend slope b (positive = rising channel)
      - `mid`: fitted trendline price at day t
      - `upper`: upper resistance trendline exp(y_hat + k_up * sigma)
      - `lower`: lower support trendline exp(y_hat - k_dn * sigma)
      - `z`: normalized channel position (log(close) - y_hat) / sigma
      - `width`: (upper / lower - 1.0) wave amplitude
    """
    T, S = close.shape
    slope = np.full((T, S), np.nan, dtype=np.float64)
    mid = np.full((T, S), np.nan, dtype=np.float64)
    upper = np.full((T, S), np.nan, dtype=np.float64)
    lower = np.full((T, S), np.nan, dtype=np.float64)
    z = np.full((T, S), np.nan, dtype=np.float64)
    width = np.full((T, S), np.nan, dtype=np.float64)

    log_c = np.where(np.isfinite(close) & (close > 0), np.log(close), np.nan)
    x = np.arange(window, dtype=np.float64)
    xc = x - np.mean(x)  # centered [-29.5 .. +29.5]
    denom = float(np.sum(xc * xc))
    x_end = float(xc[-1])  # (window - 1) / 2

    for t in range(window - 1, T):
        win = log_c[t - window + 1 : t + 1, :]  # (W, S)
        valid = np.all(np.isfinite(win), axis=0)
        if not np.any(valid):
            continue
        w = win[:, valid]  # (W, K)
        y_mean = np.mean(w, axis=0)  # (K,)
        b = (xc[:, None] * (w - y_mean[None, :])).sum(axis=0) / denom  # (K,)
        fitted = y_mean[None, :] + b[None, :] * xc[:, None]  # (W, K)
        resid = w - fitted
        sigma = np.sqrt(np.mean(resid * resid, axis=0))
        sigma_safe = np.maximum(sigma, 1e-4)

        y_hat_t = y_mean + b * x_end
        z_t = (w[-1, :] - y_hat_t) / sigma_safe
        up_t = np.exp(y_hat_t + k_up * sigma_safe)
        dn_t = np.exp(y_hat_t - k_dn * sigma_safe)

        slope[t, valid] = b
        mid[t, valid] = np.exp(y_hat_t)
        upper[t, valid] = up_t
        lower[t, valid] = dn_t
        z[t, valid] = z_t
        width[t, valid] = up_t / dn_t - 1.0

    return {
        "slope": slope,
        "mid": mid,
        "upper": upper,
        "lower": lower,
        "z": z,
        "width": width,
    }


@dataclass
class ChannelPolicy:
    name: str
    max_slots: int = 4
    tranche_weights: Tuple[float, ...] = (0.40, 0.30, 0.30)
    entry_z: float = -1.00             # Buy 1st tranche when z <= entry_z
    exit_z: float = 1.20               # Take profit when z >= exit_z and gain >= min_profit_pct
    min_profit_pct: float = 0.04       # Min +4% profit to exit at channel top
    spike_take_profit_pct: float = 0.22  # Also take profit if +22% spike above avg cost
    avg_down_steps: Tuple[float, ...] = (-0.06, -0.12)  # Averaging triggers vs avg cost
    use_regime_pause: bool = True      # Pause new buys & averaging in BEAR/SHOCK
    shock_liquidate: bool = False      # Optional emergency defense on SHOCK
    trend_break_stop_pct: Optional[float] = None  # Only exit on deep trend break (e.g. -0.18 + below MA200 5d)
    trend_break_ma_days: int = 5
    max_hold_days: int = 180           # Long wave tolerance (up to 9 months!)


@dataclass
class ChannelPosition:
    sym_idx: int
    symbol: str
    entry_date: str
    entry_day: int
    shares: float
    avg_cost: float
    total_cost: float
    slot_budget: float
    tranches: int
    below_ma_streak: int = 0
    events: List[dict] = field(default_factory=list)


def run_channel_rotation_backtest(
    panel: MarketPanel,
    rank_score: np.ndarray,
    uptrend_mask: np.ndarray,
    channel: Dict[str, np.ndarray],
    ma_long: np.ndarray,
    policy: ChannelPolicy,
    start_date: str,
    end_date: str,
    allowed_symbols: Optional[np.ndarray] = None,
    regime_states: Optional[List[str]] = None,
    cost_mult: float = 1.0,
) -> dict:
    """Strictly causal daily portfolio simulator for Trend-Channel Wave Rotation + Scaled Averaging.

    All decisions at day `t` use data `<= t`; all fills execute at day `t+1 OPEN` with exact costs.
    Never uses margin/leverage (buys capped by available cash).
    """
    cfg = MARKET_CONFIG[panel.market]
    init_cash = float(cfg["initial_cash"])
    buy_cost_rate = (cfg["buy_fee"] + cfg["slippage"]) * cost_mult
    sell_cost_rate = (cfg["sell_fee"] + cfg["sell_tax"] + cfg["slippage"]) * cost_mult

    indices = [i for i, d in enumerate(panel.dates) if start_date <= d <= end_date]
    if len(indices) < 2:
        raise ValueError("Evaluation window too short")
    start_i, end_i = indices[0], indices[-1]

    cash = init_cash
    positions: Dict[int, ChannelPosition] = {}
    pending_sells: Dict[int, str] = {}
    pending_avg_buys: List[int] = []
    pending_new_buys: List[int] = []

    dates_out: List[str] = []
    equity_out: List[float] = []
    closed_trades: List[dict] = []
    all_events: List[dict] = []

    z_arr = channel["z"]
    n_syms = panel.n_symbols
    allow_mask = allowed_symbols if allowed_symbols is not None else np.ones(n_syms, dtype=bool)

    for t in range(start_i, end_i + 1):
        d_str = panel.dates[t]
        opens = panel.open[t]
        closes = panel.close[t]
        vols = panel.volume[t]

        # 1) Execute pending SELLS at day t OPEN
        for s_idx, reason in list(pending_sells.items()):
            pos = positions.get(s_idx)
            if pos is None:
                continue
            px = float(opens[s_idx])
            v = float(vols[s_idx])
            if not (np.isfinite(px) and px > 0 and np.isfinite(v) and v > 0):
                continue
            gross = pos.shares * px
            net_proceeds = gross * (1.0 - sell_cost_rate)
            cash += net_proceeds
            net_pnl = net_proceeds - pos.total_cost
            ret_pct = (net_proceeds / pos.total_cost - 1.0) * 100.0
            ev = {"date": d_str, "symbol": pos.symbol, "action": "SELL", "reason": reason, "price": round(px, 2), "tranche": pos.tranches}
            pos.events.append(ev)
            all_events.append(ev)
            closed_trades.append({
                "symbol": pos.symbol,
                "entry_date": pos.entry_date,
                "exit_date": d_str,
                "hold_days": t - pos.entry_day,
                "tranches": pos.tranches,
                "avg_cost": round(pos.avg_cost, 2),
                "exit_price": round(px, 2),
                "net_pnl": round(net_pnl, 2),
                "ret_pct": round(ret_pct, 2),
                "exit_reason": reason,
            })
            del positions[s_idx]
        pending_sells.clear()

        # 2) Execute pending AVERAGING-DOWN (물타기) buys at day t OPEN
        for s_idx in pending_avg_buys:
            pos = positions.get(s_idx)
            if pos is None or pos.tranches >= len(policy.tranche_weights):
                continue
            px = float(opens[s_idx])
            v = float(vols[s_idx])
            if not (np.isfinite(px) and px > 0 and np.isfinite(v) and v > 0):
                continue
            w_tr = policy.tranche_weights[pos.tranches]
            alloc = min(cash * 0.995, pos.slot_budget * w_tr)
            if alloc < init_cash * 0.015:
                continue
            exec_px = px * (1.0 + buy_cost_rate)
            sh = int(alloc // exec_px) if panel.market == "KR" else (alloc / exec_px)
            if sh <= 0:
                continue
            spent = sh * exec_px
            cash -= spent
            pos.shares += sh
            pos.total_cost += spent
            pos.avg_cost = pos.total_cost / pos.shares
            pos.tranches += 1
            ev = {"date": d_str, "symbol": pos.symbol, "action": f"AVG{pos.tranches}", "reason": "물타기", "price": round(px, 2), "tranche": pos.tranches}
            pos.events.append(ev)
            all_events.append(ev)
        pending_avg_buys.clear()

        # 3) Execute pending NEW 1st-tranche buys at day t OPEN
        if pending_new_buys:
            # Compute live equity at open for fair slot budgeting
            eq_open = cash + sum(
                pos.shares * (float(opens[s]) if np.isfinite(opens[s]) and opens[s] > 0 else pos.avg_cost)
                for s, pos in positions.items()
            )
            slot_budget = eq_open / float(policy.max_slots)
            w1 = policy.tranche_weights[0]
            for s_idx in pending_new_buys:
                if len(positions) >= policy.max_slots or s_idx in positions:
                    continue
                px = float(opens[s_idx])
                v = float(vols[s_idx])
                if not (np.isfinite(px) and px > 0 and np.isfinite(v) and v > 0):
                    continue
                alloc = min(cash * 0.995, slot_budget * w1)
                if alloc < init_cash * 0.02:
                    continue
                exec_px = px * (1.0 + buy_cost_rate)
                sh = int(alloc // exec_px) if panel.market == "KR" else (alloc / exec_px)
                if sh <= 0:
                    continue
                spent = sh * exec_px
                cash -= spent
                sym = panel.symbols[s_idx]
                ev = {"date": d_str, "symbol": sym, "action": "BUY1", "reason": "저점추세선", "price": round(px, 2), "tranche": 1}
                all_events.append(ev)
                positions[s_idx] = ChannelPosition(
                    sym_idx=s_idx,
                    symbol=sym,
                    entry_date=d_str,
                    entry_day=t,
                    shares=float(sh),
                    avg_cost=spent / float(sh),
                    total_cost=spent,
                    slot_budget=slot_budget,
                    tranches=1,
                    below_ma_streak=0,
                    events=[ev],
                )
        pending_new_buys.clear()

        # 4) Mark-to-market at day t CLOSE
        mtm = cash
        for s_idx, pos in positions.items():
            c_px = float(closes[s_idx])
            if np.isfinite(c_px) and c_px > 0:
                mtm += pos.shares * c_px
            else:
                mtm += pos.shares * pos.avg_cost
        dates_out.append(d_str)
        equity_out.append(mtm)

        if t >= end_i:
            break

        # 5) End-of-day signal evaluation (strictly using data <= t) for t+1 OPEN execution
        reg_t = regime_states[t] if regime_states is not None else "BULL"
        buy_paused = policy.use_regime_pause and (reg_t in (REGIME_BEAR, REGIME_SHOCK))

        # 5a) Evaluate exits & averaging-down for open positions
        for s_idx, pos in positions.items():
            c_px = float(closes[s_idx])
            if not (np.isfinite(c_px) and c_px > 0):
                continue
            z_val = float(z_arr[t, s_idx])
            ma_l = float(ma_long[t, s_idx])
            gain_vs_avg = c_px / pos.avg_cost - 1.0

            if np.isfinite(ma_l) and c_px < ma_l:
                pos.below_ma_streak += 1
            else:
                pos.below_ma_streak = 0

            # High-point exit at upper trendline (고점 익절) or strong spike
            if (np.isfinite(z_val) and z_val >= policy.exit_z and gain_vs_avg >= policy.min_profit_pct):
                pending_sells[s_idx] = "channel_top_tp"
                continue
            if gain_vs_avg >= policy.spike_take_profit_pct:
                pending_sells[s_idx] = "spike_tp"
                continue
            # Optional emergency SHOCK protection
            if policy.shock_liquidate and reg_t == REGIME_SHOCK:
                pending_sells[s_idx] = "shock_defense"
                continue
            # Optional long-term trend-break replacement (NO short-term -7% stop!)
            if (
                policy.trend_break_stop_pct is not None
                and pos.below_ma_streak >= policy.trend_break_ma_days
                and gain_vs_avg <= policy.trend_break_stop_pct
            ):
                pending_sells[s_idx] = "long_trend_broken"
                continue
            # Max hold safeguard
            if (t - pos.entry_day) >= policy.max_hold_days:
                pending_sells[s_idx] = "max_hold"
                continue

            # Scaled Averaging Down (물타기) — ONLY if not paused by BEAR/SHOCK!
            if not buy_paused and pos.tranches < len(policy.tranche_weights):
                step_idx = pos.tranches - 1
                trigger_dd = policy.avg_down_steps[step_idx]
                if gain_vs_avg <= trigger_dd:
                    # Wait for mild intraday stabilization or deep channel support (avoid vertical free-fall)
                    if not np.isfinite(z_val) or z_val <= -0.8:
                        pending_avg_buys.append(s_idx)

        # 5b) Evaluate new 1st-tranche entries near lower trendline (저점 재매수 / 신규 진입)
        open_slots = policy.max_slots - (len(positions) - len(pending_sells))
        if not buy_paused and open_slots > 0:
            cands: List[Tuple[float, int]] = []
            for s_idx in range(n_syms):
                if not allow_mask[s_idx] or s_idx in positions:
                    continue
                if not uptrend_mask[t, s_idx]:
                    continue
                z_val = float(z_arr[t, s_idx])
                sc = float(rank_score[t, s_idx])
                if not (np.isfinite(z_val) and np.isfinite(sc)):
                    continue
                if z_val <= policy.entry_z:
                    cands.append((sc, s_idx))
            cands.sort(key=lambda x: (-x[0], x[1]))
            pending_new_buys = [s_idx for _, s_idx in cands[:open_slots]]

    # Metrics computation
    eq = np.array(equity_out, dtype=np.float64)
    cum_ret = (float(eq[-1]) / float(eq[0]) - 1.0) * 100.0
    n_years = max(len(eq) / 252.0, 1.0 / 252.0)
    cagr = ((float(eq[-1]) / float(eq[0])) ** (1.0 / n_years) - 1.0) * 100.0 if eq[-1] > 0 else -100.0
    rets = np.diff(eq) / np.maximum(eq[:-1], 1e-9)
    sharpe = float(np.mean(rets) / np.std(rets) * np.sqrt(252.0)) if len(rets) > 2 and np.std(rets) > 1e-9 else 0.0
    peaks = np.maximum.accumulate(eq)
    dd = (eq / peaks - 1.0) * 100.0
    mdd = abs(float(np.min(dd))) if len(dd) else 0.0

    n_tr = len(closed_trades)
    wins = [x for x in closed_trades if x["net_pnl"] > 0]
    losses = [x for x in closed_trades if x["net_pnl"] <= 0]
    win_rate = (len(wins) / n_tr * 100.0) if n_tr else 0.0
    avg_hold = float(np.mean([x["hold_days"] for x in closed_trades])) if n_tr else 0.0
    avg_w = float(np.mean([x["ret_pct"] for x in wins])) if wins else 0.0
    avg_l = abs(float(np.mean([x["ret_pct"] for x in losses]))) if losses else 1.0
    payoff = avg_w / max(avg_l, 0.01)

    # Averaging stats & repeat-cycle stats
    avg_down_trades = [x for x in closed_trades if x["tranches"] >= 2]
    avg_down_win_rate = (sum(1 for x in avg_down_trades if x["net_pnl"] > 0) / len(avg_down_trades) * 100.0) if avg_down_trades else 0.0
    sym_counts: Dict[str, int] = {}
    sym_pnl: Dict[str, float] = {}
    for x in closed_trades:
        sym_counts[x["symbol"]] = sym_counts.get(x["symbol"], 0) + 1
        sym_pnl[x["symbol"]] = sym_pnl.get(x["symbol"], 0.0) + x["net_pnl"]
    top_sym_pnl = max(sym_pnl.values()) if sym_pnl else 0.0
    ex_top_ret = ((float(eq[-1]) - max(top_sym_pnl, 0.0)) / float(eq[0]) - 1.0) * 100.0
    repeat_syms = sum(1 for c in sym_counts.values() if c >= 2)
    max_cycles = max(sym_counts.values()) if sym_counts else 0

    return {
        "dates": dates_out,
        "equity": eq,
        "trades": closed_trades,
        "events": all_events,
        "sym_counts": sym_counts,
        "metrics": {
            "cum_ret_pct": round(cum_ret, 2),
            "cagr_pct": round(cagr, 2),
            "sharpe": round(sharpe, 2),
            "mdd_pct": round(mdd, 1),
            "calmar": round(cagr / max(mdd, 0.1), 2),
            "n_trades": n_tr,
            "win_rate_pct": round(win_rate, 1),
            "payoff_ratio": round(payoff, 2),
            "avg_hold_days": round(avg_hold, 1),
            "ex_top_sym_pct": round(ex_top_ret, 2),
            "n_avg_down_trades": len(avg_down_trades),
            "avg_down_win_pct": round(avg_down_win_rate, 1),
            "repeat_syms": repeat_syms,
            "max_cycles_one_sym": max_cycles,
            "open_end_positions": len(positions),
        },
    }


def _build_wave_showcase(
    panel: MarketPanel,
    meta: Dict[str, dict],
    channel: Dict[str, np.ndarray],
    sim_res: dict,
) -> Optional[dict]:
    """Pick the most active repeat-cycle symbol in sim_res to plot real channel + buy/avg/sell markers."""
    counts = sim_res.get("sym_counts") or {}
    if not counts:
        return None
    best_sym = max(counts.items(), key=lambda kv: kv[1])[0]
    if best_sym not in panel.symbols:
        return None
    s_idx = panel.symbols.index(best_sym)
    evs = [e for e in sim_res["events"] if e["symbol"] == best_sym]
    if not evs:
        return None
    # Show window around first to last event (+-20 trading days)
    d_set = {d: i for i, d in enumerate(panel.dates)}
    i0 = max(60, d_set.get(evs[0]["date"], 60) - 20)
    i1 = min(panel.n_days - 1, d_set.get(evs[-1]["date"], panel.n_days - 1) + 20)
    # Keep chart crisp (at most ~320 trading days -> focus on latest active cycle if longer)
    if i1 - i0 > 320:
        i0 = i1 - 320
        evs = [e for e in evs if e["date"] >= panel.dates[i0]]

    series = []
    for i in range(i0, i1 + 1):
        c = float(panel.close[i, s_idx])
        up = float(channel["upper"][i, s_idx])
        lo = float(channel["lower"][i, s_idx])
        md = float(channel["mid"][i, s_idx])
        if np.isfinite(c):
            series.append({
                "d": panel.dates[i],
                "c": round(c, 2),
                "u": round(up, 2) if np.isfinite(up) else None,
                "l": round(lo, 2) if np.isfinite(lo) else None,
                "m": round(md, 2) if np.isfinite(md) else None,
            })
    return {
        "symbol": best_sym,
        "name": meta.get(best_sym, {}).get("name", best_sym),
        "n_cycles": counts[best_sym],
        "series": series,
        "events": evs,
    }


def _extract_today_channel_watch(
    panel: MarketPanel,
    meta: Dict[str, dict],
    channel: Dict[str, np.ndarray],
    uptrend_mask: np.ndarray,
    rank_score: np.ndarray,
    fp: Dict[str, np.ndarray],
    allowed_mask: np.ndarray,
    top_n: int = 12,
) -> List[dict]:
    t = panel.n_days - 1
    rows = []
    for s_idx, sym in enumerate(panel.symbols):
        if not allowed_mask[s_idx] or not uptrend_mask[t, s_idx]:
            continue
        z_v = float(channel["z"][t, s_idx])
        sc = float(rank_score[t, s_idx])
        c = float(panel.close[t, s_idx])
        lo = float(channel["lower"][t, s_idx])
        up = float(channel["upper"][t, s_idx])
        w = float(channel["width"][t, s_idx])
        if not (np.isfinite(z_v) and np.isfinite(sc) and np.isfinite(lo) and np.isfinite(up)):
            continue
        zone = "저점매수권" if z_v <= -1.0 else ("저점근접" if z_v <= -0.5 else ("고점익절권" if z_v >= 1.2 else "채널중간"))
        pbr_v = fp["pbr"][t, s_idx]
        per_v = fp["per"][t, s_idx]
        roe_v = fp["roe"][t, s_idx]
        rows.append({
            "symbol": sym,
            "name": meta.get(sym, {}).get("name", sym),
            "close": round(c, 2),
            "lower": round(lo, 2),
            "upper": round(up, 2),
            "width_pct": round(w * 100.0, 1),
            "z": round(z_v, 2),
            "zone": zone,
            "score": round(sc, 3),
            "pbr": round(float(pbr_v), 2) if np.isfinite(pbr_v) else None,
            "per": round(float(per_v), 1) if np.isfinite(per_v) else None,
            "roe_pct": round(float(roe_v) * 100.0, 1) if np.isfinite(roe_v) else None,
        })
    # Prioritize lower-channel entry candidates first, then highest trend score
    rows.sort(key=lambda x: (0 if x["z"] <= -1.0 else (1 if x["z"] <= -0.5 else 2), x["z"], -x["score"]))
    return rows[:top_n]


def run_market_channel_study(market: str) -> dict:
    if market == "KR":
        panel, meta = load_expanded_kr_panel()
        fund = load_fundamentals("KR")
        ai_mode = "excess"
        tiers = np.array([meta[s]["tier"] for s in panel.symbols])
        in_base = np.array([bool(meta[s]["in_base108"]) for s in panel.symbols])
        allowed = tiers == "대형우량주"
        m_unseen = ((tiers == "대형우량주") | (tiers == "중형주")) & (~in_base)
        u_lbl = f"대형우량주({int(allowed.sum())})"
    else:
        panel, meta = load_expanded_us_panel()
        fund = load_fundamentals("US")
        ai_mode = "raw"
        in_base = np.array([bool(meta[s]["in_base107"]) for s in panel.symbols])
        allowed = np.ones(panel.n_symbols, dtype=bool)
        m_unseen = ~in_base
        u_lbl = f"미국확장({panel.n_symbols})"

    fp = build_causal_fundamental_panel(panel, fund)
    f_tech, a = build_features(panel)
    reg_states, sm, diag = classify_four_state_regime(panel, a)
    cur_reg = describe_regime_at(panel, reg_states, sm, diag, panel.n_days - 1)

    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, f_tech, mode=ai_mode)

    # Strictly causal 60d linear-regression trend channel & long-term MA120/MA200
    ch60 = compute_causal_regression_channel(panel.close, window=60, k_up=1.35, k_dn=1.15)
    ma120 = _rolling_mean(panel.close, 120)
    ma200 = _rolling_mean(panel.close, 200)
    ma120_prev20 = np.vstack([np.full((20, panel.n_symbols), np.nan), ma120[:-20]])
    ma120_rising = np.isfinite(ma120) & np.isfinite(ma120_prev20) & (ma120 > ma120_prev20)

    # Long-term profitable uptrend pool (장기 상승 트렌드 + 적자 제외 + 충분한 파동폭 >= 10%)
    has_f = fp["has_fund"] > 0.5
    prof_ok = (~has_f) | (fp["op_profitable"] >= 0.5) | (fp["turnaround"] >= 0.5)
    uptrend_pool = (
        prof_ok
        & np.isfinite(ch60["slope"])
        & (ch60["slope"] > 0.0005)         # Rising 60d trend channel (> ~13%/yr annualized slope)
        & (ch60["width"] >= 0.10)          # At least 10% wave amplitude between lower & upper trendline
        & np.isfinite(ma120)
        & (panel.close >= ma120 * 0.96)    # Still anchored in long-term uptrend (near or above MA120)
        & ma120_rising
    )

    # Trend quality ranking: 45% RS60 + 35% AI ensemble rank + 20% channel width quality
    qv_safe = np.where(np.isfinite(fp["quality_value_score"]), fp["quality_value_score"], 0.5)
    rank_trend = 0.45 * a["rs_60d_rank"] + 0.35 * np.where(np.isfinite(ens_rank), ens_rank, 0.5) + 0.20 * qv_safe
    rank_ai_strict = np.where(np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.55), 0.50 * ens_rank + 0.30 * a["rs_60d_rank"] + 0.20 * qv_safe, np.nan)

    # Existing Champion baseline (KR_M2 / US_M2) for head-to-head comparison
    if market == "KR":
        bot_v2_rule, _ = build_bot5_v2_scores(panel, f_tech, a, ens_pred)
        sc_champ = np.where(np.isfinite(bot_v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * bot_v2_rule, np.nan)
        champ_name = "기존챔피언_KR_M2(바닥V2_손절7%)"
    else:
        rs_b = score_rule_momentum(panel, a, use_regime=False)
        abs_g = build_absolute_momentum_guard(panel, f_tech, a)
        sc_champ = np.where(np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70), 0.55 * ens_rank + 0.45 * a["rs_60d_rank"], np.nan)
        champ_name = "기존챔피언_US_M2(RS돌파_손절7%)"

    pol_ch1 = ChannelPolicy(
        name=f"{market}_CH1_원본(무손절·물타기·장세휴식없음)",
        max_slots=4,
        entry_z=-1.00,
        exit_z=1.20,
        use_regime_pause=False,
        shock_liquidate=False,
        trend_break_stop_pct=None,
    )
    pol_ch2 = ChannelPolicy(
        name=f"{market}_CH2_하락장휴식스위치(무손절·물타기)",
        max_slots=4,
        entry_z=-1.00,
        exit_z=1.20,
        use_regime_pause=True,
        shock_liquidate=False,
        trend_break_stop_pct=None,
    )
    pol_ch3 = ChannelPolicy(
        name=f"{market}_CH3_완성형(하락장휴식+200일이탈교체)",
        max_slots=4,
        entry_z=-1.00,
        exit_z=1.20,
        use_regime_pause=True,
        shock_liquidate=True,
        trend_break_stop_pct=-0.18,
    )
    pol_ch4 = ChannelPolicy(
        name=f"{market}_CH4_집중3종목(AI선별+하락휴식+200일교체)",
        max_slots=3,
        entry_z=-0.95,
        exit_z=1.25,
        use_regime_pause=True,
        shock_liquidate=True,
        trend_break_stop_pct=-0.18,
    )

    ch_specs = [
        (pol_ch1, rank_trend, "상승채널 하단매수·3분할 물타기·고점익절 (하락장 휴식 없음)"),
        (pol_ch2, rank_trend, "CH1 + 하락장/충격장 매수·물타기 즉시 휴식 (쉴 타이밍 적용)"),
        (pol_ch3, rank_trend, "CH2 + 충격장 방어 + 장기200일 추세 붕괴 시에만 종목 교체"),
        (pol_ch4, rank_ai_strict, "3슬롯 집중 · AI상위+흑자 상승채널 회전 + 하락휴식 + 200일교체"),
    ]

    rows: List[dict] = []
    yearly: List[dict] = []
    curves_45: Dict[str, List[dict]] = {}
    showcase: Optional[dict] = None
    init_cash = float(MARKET_CONFIG[market]["initial_cash"])

    for pname, sd, ed in PERIODS:
        bh = benchmark_buy_and_hold(panel, sd, ed)
        rows.append({
            "market": market, "period": pname, "model": f"벤치마크_{MARKET_CONFIG[market]['benchmark']}",
            "universe": "벤치마크", "desc": "지수 단순 보유",
            "cum_ret_pct": round(bh.metrics["cum_ret_pct"], 2), "cagr_pct": round(bh.metrics["cagr_pct"], 2),
            "sharpe": round(bh.metrics["sharpe"], 2), "mdd_pct": round(bh.metrics["mdd_pct"], 1),
            "calmar": round(bh.metrics["cagr_pct"] / max(bh.metrics["mdd_pct"], 0.1), 2),
            "n_trades": 0, "win_rate_pct": 0.0, "payoff_ratio": 0.0, "avg_hold_days": 0.0,
            "cost_1.5x_pct": round(bh.metrics["cum_ret_pct"], 2), "ex_top_sym_pct": 0.0,
            "unseen_ret_pct": None, "n_avg_down": 0, "avg_down_win_pct": 0.0, "repeat_syms": 0,
        })
        if pname == "full_4.5y":
            curves_45[f"벤치마크_{MARKET_CONFIG[market]['benchmark']}"] = _downsample_curve(bh.dates, bh.equity)

        # Existing Champion baseline
        rc = run_backtest(panel, sc_champ, a["ma20"], POL_CONC_3, sd, ed, champ_name, cost_mult=1.0, allowed_symbols=allowed, size_mult_by_day=sm)
        sc15 = run_backtest(panel, sc_champ, a["ma20"], POL_CONC_3, sd, ed, champ_name, cost_mult=1.5, allowed_symbols=allowed, size_mult_by_day=sm)
        rc_u = run_backtest(panel, sc_champ, a["ma20"], POL_CONC_3, sd, ed, champ_name + "_u", cost_mult=1.0, allowed_symbols=m_unseen, size_mult_by_day=sm)
        rows.append({
            "market": market, "period": pname, "model": champ_name, "universe": u_lbl, "desc": "기존 3슬롯 -7% 손절 스윙 챔피언 (비교기준)",
            "cum_ret_pct": round(rc.metrics["cum_ret_pct"], 2), "cagr_pct": round(rc.metrics["cagr_pct"], 2),
            "sharpe": round(rc.metrics["sharpe"], 2), "mdd_pct": round(rc.metrics["mdd_pct"], 1),
            "calmar": round(rc.metrics["cagr_pct"] / max(rc.metrics["mdd_pct"], 0.1), 2),
            "n_trades": int(rc.metrics["n_trades"]), "win_rate_pct": round(rc.metrics["win_rate_pct"], 1),
            "payoff_ratio": round(rc.metrics["payoff_ratio"], 2), "avg_hold_days": round(rc.metrics["avg_hold_days"], 1),
            "cost_1.5x_pct": round(sc15.metrics["cum_ret_pct"], 2), "ex_top_sym_pct": round(rc.metrics["net_ex_top_sym_pct"], 2),
            "unseen_ret_pct": round(rc_u.metrics["cum_ret_pct"], 2), "n_avg_down": 0, "avg_down_win_pct": 0.0, "repeat_syms": 0,
        })
        if pname == "full_4.5y":
            curves_45[champ_name] = _downsample_curve(rc.dates, rc.equity)

        ch_res_map: Dict[str, dict] = {}
        for pol, rsc, desc in ch_specs:
            r1 = run_channel_rotation_backtest(panel, rsc, uptrend_pool, ch60, ma200, pol, sd, ed, allowed_symbols=allowed, regime_states=reg_states, cost_mult=1.0)
            s1 = run_channel_rotation_backtest(panel, rsc, uptrend_pool, ch60, ma200, pol, sd, ed, allowed_symbols=allowed, regime_states=reg_states, cost_mult=1.5)
            ru = run_channel_rotation_backtest(panel, rsc, uptrend_pool, ch60, ma200, pol, sd, ed, allowed_symbols=m_unseen, regime_states=reg_states, cost_mult=1.0)
            ch_res_map[pol.name] = r1
            m = r1["metrics"]
            rows.append({
                "market": market, "period": pname, "model": pol.name, "universe": u_lbl, "desc": desc,
                "cum_ret_pct": m["cum_ret_pct"], "cagr_pct": m["cagr_pct"], "sharpe": m["sharpe"],
                "mdd_pct": m["mdd_pct"], "calmar": m["calmar"], "n_trades": m["n_trades"],
                "win_rate_pct": m["win_rate_pct"], "payoff_ratio": m["payoff_ratio"],
                "avg_hold_days": m["avg_hold_days"], "cost_1.5x_pct": s1["metrics"]["cum_ret_pct"],
                "ex_top_sym_pct": m["ex_top_sym_pct"], "unseen_ret_pct": ru["metrics"]["cum_ret_pct"],
                "n_avg_down": m["n_avg_down_trades"], "avg_down_win_pct": m["avg_down_win_pct"],
                "repeat_syms": m["repeat_syms"],
            })
            if pname == "full_4.5y":
                curves_45[pol.name] = _downsample_curve(r1["dates"], r1["equity"])
                if pol.name == pol_ch3.name:
                    showcase = _build_wave_showcase(panel, meta, ch60, r1)

        # Dual Blend: 50% CH3 (Channel Rotation) + 50% Existing Champion
        r_ch3 = ch_res_map[pol_ch3.name]
        eq_blend = 0.50 * (r_ch3["equity"] / r_ch3["equity"][0]) + 0.50 * (rc.equity / rc.equity[0])
        eq_b_cash = eq_blend * init_cash
        n_y = max(len(eq_blend) / 252.0, 1.0 / 252.0)
        b_ret = (float(eq_blend[-1]) - 1.0) * 100.0
        b_cagr = (float(eq_blend[-1]) ** (1.0 / n_y) - 1.0) * 100.0
        b_rets = np.diff(eq_blend) / np.maximum(eq_blend[:-1], 1e-9)
        b_sh = float(np.mean(b_rets) / np.std(b_rets) * np.sqrt(252.0)) if np.std(b_rets) > 1e-9 else 0.0
        b_mdd = abs(float(np.min((eq_blend / np.maximum.accumulate(eq_blend) - 1.0) * 100.0)))
        b_lbl = f"{market}_CH5_이원화(채널회전50+기존챔피언50)"
        rows.append({
            "market": market, "period": pname, "model": b_lbl, "universe": u_lbl,
            "desc": "CH3 채널파동회전 50% + 기존 챔피언 50% 결합",
            "cum_ret_pct": round(b_ret, 2), "cagr_pct": round(b_cagr, 2), "sharpe": round(b_sh, 2),
            "mdd_pct": round(b_mdd, 1), "calmar": round(b_cagr / max(b_mdd, 0.1), 2),
            "n_trades": int(r_ch3["metrics"]["n_trades"]) + int(rc.metrics["n_trades"]),
            "win_rate_pct": round(0.5 * (r_ch3["metrics"]["win_rate_pct"] + rc.metrics["win_rate_pct"]), 1),
            "payoff_ratio": 0.0, "avg_hold_days": 0.0,
            "cost_1.5x_pct": round(0.5 * (rows[-2]["cost_1.5x_pct"] + sc15.metrics["cum_ret_pct"]), 2),
            "ex_top_sym_pct": 0.0, "unseen_ret_pct": None,
            "n_avg_down": r_ch3["metrics"]["n_avg_down_trades"], "avg_down_win_pct": r_ch3["metrics"]["avg_down_win_pct"],
            "repeat_syms": r_ch3["metrics"]["repeat_syms"],
        })
        if pname == "full_4.5y":
            curves_45[b_lbl] = _downsample_curve(r_ch3["dates"], eq_b_cash)

    # Yearly breakdown
    for yn, sd, ed in YEAR_WINDOWS:
        bh = benchmark_buy_and_hold(panel, sd, ed)
        yearly.append({"market": market, "year": yn, "model": f"벤치마크_{MARKET_CONFIG[market]['benchmark']}", "cum_ret_pct": round(bh.metrics["cum_ret_pct"], 2), "mdd_pct": round(bh.metrics["mdd_pct"], 1)})
        rc = run_backtest(panel, sc_champ, a["ma20"], POL_CONC_3, sd, ed, champ_name, cost_mult=1.0, allowed_symbols=allowed, size_mult_by_day=sm)
        yearly.append({"market": market, "year": yn, "model": champ_name, "cum_ret_pct": round(rc.metrics["cum_ret_pct"], 2), "mdd_pct": round(rc.metrics["mdd_pct"], 1)})
        for pol, rsc, _ in ch_specs:
            ry = run_channel_rotation_backtest(panel, rsc, uptrend_pool, ch60, ma200, pol, sd, ed, allowed_symbols=allowed, regime_states=reg_states, cost_mult=1.0)
            yearly.append({"market": market, "year": yn, "model": pol.name, "cum_ret_pct": ry["metrics"]["cum_ret_pct"], "mdd_pct": ry["metrics"]["mdd_pct"]})

    today_watch = _extract_today_channel_watch(panel, meta, ch60, uptrend_pool, rank_trend, fp, allowed)
    return {
        "regime": cur_reg,
        "last_date": panel.dates[-1],
        "rows": rows,
        "yearly": yearly,
        "curves": curves_45,
        "showcase": showcase,
        "today_watch": today_watch,
    }


def write_outputs(payload: dict) -> None:
    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_STUDY_DIR / "channel_rotation_study.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    all_rows = payload["KR"]["rows"] + payload["US"]["rows"]
    with (OUT_REPORT_DIR / "summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)

    lines = [
        "# 장기 상승추세 채널 파동 회전 + 분할 물타기(단기 무손절) 4.5년 백테스트 보고서",
        "",
        "> **주의:** 과거 데이터 기반 모의(PAPER) 시뮬레이션이며 미래 수익이나 손실 방지를 보장하지 않습니다.",
        "",
        "## 1. 구현된 매매 규칙 (100% 무누수 · 익일 시가 체결 · 레버리지 없음)",
        "- **종목 풀:** 장기 상승추세(`MA120` 우상향 · 60일 회귀채널 기울기 > 0 · 채널 파동폭 ≥ 10%) + 재무 흑자 우량주",
        "- **진입 (1차 40%):** 주가가 60일 회귀채널 하단 지지선(`z ≤ -1.0`) 도달 시 익일 시가 매수",
        "- **분할 물타기 (단기 -7% 손절 없음):** 평단 대비 `-6%` 하락 시 2차(30%), `-12%` 하락 시 3차(30%) 물타기로 평단 인하",
        "- **고점 익절 & 저점 재매수:** 주가가 채널 상단 저항선(`z ≥ +1.20` & 수익 ≥ +4%) 또는 `+22%` 급등 시 익절 후 다시 채널 하단 내려오면 재매수 반복",
        "- **안전장치 비교:** `CH1(장세휴식 없음)` → `CH2(하락장·충격장 매수·물타기 휴식)` → `CH3(+200일선 추세 붕괴 시에만 종목 교체)` → `CH4(3슬롯 AI 집중)`",
        "",
    ]
    for mkt in ("KR", "US"):
        lines.append(f"## {'2. 국내(KR 대형우량주 158)' if mkt == 'KR' else '3. 미국(US 확장 284)'}")
        for pname in ("full_4.5y", "recent_3y", "recent_1y"):
            lines.append(f"\n### {mkt} — `{pname}`")
            lines.append("| 모델 | 누적수익률 | 연복리 | 샤프 | MDD | 거래수 | 승률 | 물타기승률(건) | 반복회전종목 | 비용1.5x | 신규OOS |")
            lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
            for r in [x for x in payload[mkt]["rows"] if x["period"] == pname]:
                u_s = f"{r['unseen_ret_pct']:+.1f}%" if r["unseen_ret_pct"] is not None else "—"
                aw_s = f"{r['avg_down_win_pct']:.1f}% ({r['n_avg_down']})" if r["n_avg_down"] else "—"
                lines.append(
                    f"| {r['model']} | {r['cum_ret_pct']:+.2f}% | {r['cagr_pct']:+.2f}% | {r['sharpe']:+.2f} | "
                    f"-{r['mdd_pct']:.1f}% | {r['n_trades']} | {r['win_rate_pct']:.1f}% | {aw_s} | {r['repeat_syms']} | "
                    f"{r['cost_1.5x_pct']:+.2f}% | {u_s} |"
                )
        lines.append("")
    (OUT_REPORT_DIR / "analysis.md").write_text("\n".join(lines), encoding="utf-8")

    data_json = json.dumps(payload, ensure_ascii=False)
    html = f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8"/>
<title>장기 상승추세 채널 파동 회전 + 분할 물타기 백테스트 대시보드</title>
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
  th:first-child, td:first-child, th:nth-child(2), td:nth-child(2) {{ text-align:left; }}
  th {{ color:var(--mut); font-weight:600; background:#0f172b; }}
  tr.hl {{ background:rgba(52,211,153,0.10); }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:600; }}
  .b-buy {{ background:rgba(52,211,153,0.18); color:#6ee7b7; }}
  .b-near {{ background:rgba(251,191,36,0.18); color:#fde68a; }}
  .b-sell {{ background:rgba(248,113,113,0.18); color:#fca5a5; }}
  .b-mid {{ background:rgba(96,165,250,0.18); color:#93c5fd; }}
  .legend {{ display:flex; gap:14px; flex-wrap:wrap; font-size:12px; margin-bottom:8px; color:var(--mut); }}
  .dot {{ display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:5px; vertical-align:middle; }}
  .notice {{ font-size:12px; color:var(--mut); border-left:3px solid var(--gold); padding:8px 12px; background:#0e1529; border-radius:6px; margin-bottom:16px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>📈 장기 상승추세 채널 파동 회전 + 분할 물타기(무손절) 4.5년 백테스트</h1>
  <div class="sub">고점 매도 · 저점 재매수 · 3분할 물타기(40/30/30%) + 하락장 휴식 스위치 효과 검증 · PAPER 연구 대시보드</div>
  <div class="notice">⚠️ 과거 데이터 기반 모의(PAPER) 백테스트이며 미래 수익이나 손실 방지를 보장하지 않습니다. 단기 -7% 손절 없이 물타기할 때 하락장 휴식 스위치가 왜 필수인지 확인하세요.</div>
  <div class="tabs">
    <button class="tab active" id="btn-KR" onclick="selectMarket('KR')">🇰🇷 국내 대형우량주 (158종목)</button>
    <button class="tab" id="btn-US" onclick="selectMarket('US')">🇺🇸 미국 확장 (284종목)</button>
  </div>
  <div id="period-tabs" class="tabs"></div>
  <div id="kpi-grid" class="grid"></div>
  <div class="card">
    <h2>4.5년 누적 수익률 곡선 (무손절 원본 CH1 vs 하락장 휴식 CH2~CH4 vs 기존 챔피언)</h2>
    <div id="chart-legend" class="legend"></div>
    <svg id="eq-svg" viewBox="0 0 1120 320" width="100%" height="320" style="background:#0a1020;border-radius:8px;border:1px solid #24304f;"></svg>
  </div>
  <div class="card">
    <h2 id="wave-title">실제 종목 추세 채널 파동 매매 사례 (저점 매수 · 물타기 · 고점 익절 반복)</h2>
    <div class="legend">
      <span><span class="dot" style="background:#e2e8f0"></span>주가(종가)</span>
      <span><span class="dot" style="background:#f87171"></span>상단 추세선(고점 매도선)</span>
      <span><span class="dot" style="background:#34d399"></span>하단 추세선(저점 매수선)</span>
      <span><span class="dot" style="background:#22c55e"></span>▲ 1차 매수</span>
      <span><span class="dot" style="background:#fbbf24"></span>▲ 물타기(2·3차)</span>
      <span><span class="dot" style="background:#ef4444"></span>▼ 고점 익절/청산</span>
    </div>
    <svg id="wave-svg" viewBox="0 0 1120 310" width="100%" height="310" style="background:#0a1020;border-radius:8px;border:1px solid #24304f;"></svg>
  </div>
  <div class="card">
    <h2>안전장치 단계별 성과 비교표 (물타기 승률·반복 회전 종목 수 포함)</h2>
    <div style="overflow-x:auto;"><table id="cmp-table"></table></div>
  </div>
  <div class="card">
    <h2>연도별 수익률 비교 (하락장 2022H2·조정장 방어력 확인)</h2>
    <div style="overflow-x:auto;"><table id="yr-table"></table></div>
  </div>
  <div class="card">
    <h2 id="watch-title">최신 기준일 상승추세 채널 관심종목 (저점 매수권 · 고점 익절권 위치)</h2>
    <div style="overflow-x:auto;"><table id="watch-table"></table></div>
  </div>
</div>
<script>
const DATA = {data_json};
let curMkt = "KR";
let curPeriod = "full_4.5y";
const COLORS = ["#94a3b8","#60a5fa","#f87171","#fbbf24","#34d399","#a78bfa","#38bdf8"];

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

function renderWaveShowcase(sc) {{
  const svg = document.getElementById("wave-svg");
  const title = document.getElementById("wave-title");
  if (!sc || !sc["series"] || sc["series"].length < 5) {{
    title.textContent = "실제 종목 추세 채널 파동 매매 사례 (표본 없음)";
    svg.innerHTML = "";
    return;
  }}
  title.textContent = `실제 종목 추세 채널 파동 매매 사례: ${{sc["name"]}} (${{sc["symbol"]}}) — 총 ${{sc["n_cycles"]}}회 반복 회전`;
  const ser = sc["series"];
  let minP = Infinity, maxP = -Infinity;
  ser.forEach(p => {{
    [p.c, p.u, p.l].forEach(v => {{ if (v !== null && v !== undefined) {{ if (v < minP) minP = v; if (v > maxP) maxP = v; }} }});
  }});
  const pad = (maxP - minP) * 0.08;
  minP -= pad; maxP += pad;
  const W = 1120, H = 310, L = 70, R = 20, T = 18, B = 32;
  const xOf = (i) => L + (i / Math.max(1, ser.length - 1)) * (W - L - R);
  const yOf = (v) => T + (1 - (v - minP) / Math.max(1e-6, maxP - minP)) * (H - T - B);
  const idxMap = {{}};
  ser.forEach((p, i) => {{ idxMap[p.d] = i; }});

  let g = "";
  for (let i = 0; i <= 4; i++) {{
    const val = minP + (i / 4) * (maxP - minP);
    const y = yOf(val);
    g += `<line x1="${{L}}" y1="${{y}}" x2="${{W-R}}" y2="${{y}}" stroke="#1e293b" stroke-width="1"/>`;
    g += `<text x="${{L-8}}" y="${{y+4}}" fill="#94a3b8" font-size="11" text-anchor="end">${{val.toLocaleString(undefined,{{maximumFractionDigits:0}})}}</text>`;
  }}
  const ptsOf = (field) => ser.map((p, i) => p[field] !== null ? `${{xOf(i).toFixed(1)}},${{yOf(p[field]).toFixed(1)}}` : null).filter(Boolean).join(" ");
  g += `<polyline fill="none" stroke="#f87171" stroke-width="1.3" stroke-dasharray="4 3" points="${{ptsOf('u')}}"/>`;
  g += `<polyline fill="none" stroke="#34d399" stroke-width="1.3" stroke-dasharray="4 3" points="${{ptsOf('l')}}"/>`;
  g += `<polyline fill="none" stroke="#e2e8f0" stroke-width="2.0" points="${{ptsOf('c')}}"/>`;

  sc["events"].forEach(ev => {{
    const idx = idxMap[ev.date];
    if (idx === undefined) return;
    const x = xOf(idx), y = yOf(ev.price);
    if (ev.action === "BUY1") {{
      g += `<polygon points="${{x}},${{y-6}} ${{x-5}},${{y+5}} ${{x+5}},${{y+5}}" fill="#22c55e"/>`;
    }} else if (ev.action.startsWith("AVG")) {{
      g += `<polygon points="${{x}},${{y-6}} ${{x-5}},${{y+5}} ${{x+5}},${{y+5}}" fill="#fbbf24"/>`;
    }} else {{
      g += `<polygon points="${{x}},${{y+6}} ${{x-5}},${{y-5}} ${{x+5}},${{y-5}}" fill="#ef4444"/>`;
    }}
  }});
  [0, Math.floor(ser.length/2), ser.length - 1].forEach(idx => {{
    g += `<text x="${{xOf(idx)}}" y="${{H-10}}" fill="#94a3b8" font-size="11" text-anchor="middle">${{ser[idx].d}}</text>`;
  }});
  svg.innerHTML = g;
}}

function render() {{
  const d = DATA[curMkt];
  const periods = [...new Set(d["rows"].map(r => r["period"]))];
  document.getElementById("period-tabs").innerHTML = periods.map(p =>
    `<button class="tab ${{p === curPeriod ? "active" : ""}}" onclick="selectPeriod('${{p}}')">기간: ${{p}}</button>`
  ).join("");
  const pRows = d["rows"].filter(r => r["period"] === curPeriod);
  const ch1 = pRows.find(r => r["model"].includes("CH1"));
  const ch3 = pRows.find(r => r["model"].includes("CH3"));
  const ch5 = pRows.find(r => r["model"].includes("CH5"));
  const champ = pRows.find(r => r["model"].includes("기존챔피언"));

  document.getElementById("kpi-grid").innerHTML = `
    <div class="kpi"><div class="lbl">CH1 무손절·장세휴식없음 (${{curPeriod}})</div><div class="val">${{ch1 ? fmtPct(ch1["cum_ret_pct"]) : "—"}} <span style="font-size:12px;color:#94a3b8;">MDD -${{ch1 ? ch1["mdd_pct"] : ""}}% / 승률 ${{ch1 ? ch1["win_rate_pct"] : ""}}%</span></div></div>
    <div class="kpi"><div class="lbl">CH3 완성형 (하락휴식+200일교체)</div><div class="val">${{ch3 ? fmtPct(ch3["cum_ret_pct"]) : "—"}} <span style="font-size:12px;color:#94a3b8;">Sh ${{ch3 ? ch3["sharpe"] : ""}} / MDD -${{ch3 ? ch3["mdd_pct"] : ""}}%</span></div></div>
    <div class="kpi"><div class="lbl">CH5 이원화 (채널회전50+챔피언50)</div><div class="val">${{ch5 ? fmtPct(ch5["cum_ret_pct"]) : "—"}} <span style="font-size:12px;color:#94a3b8;">Sh ${{ch5 ? ch5["sharpe"] : ""}} / MDD -${{ch5 ? ch5["mdd_pct"] : ""}}%</span></div></div>
    <div class="kpi"><div class="lbl">기존 -7% 손절 챔피언</div><div class="val">${{champ ? fmtPct(champ["cum_ret_pct"]) : "—"}} <span style="font-size:12px;color:#94a3b8;">Sh ${{champ ? champ["sharpe"] : ""}} / MDD -${{champ ? champ["mdd_pct"] : ""}}%</span></div></div>
  `;

  renderEquity(d["curves"]);
  renderWaveShowcase(d["showcase"]);

  let th = "<thead><tr><th>모델</th><th>설명</th><th>누적수익률</th><th>연복리</th><th>샤프</th><th>MDD</th><th>거래수</th><th>전체승률</th><th>물타기승률(건)</th><th>반복종목</th><th>비용1.5x</th><th>신규OOS</th></tr></thead><tbody>";
  pRows.forEach(r => {{
    const isHl = r["model"].includes("CH3") || r["model"].includes("CH5");
    const aw = r["n_avg_down"] ? `${{r["avg_down_win_pct"].toFixed(1)}}% (${{r["n_avg_down"]}})` : "—";
    th += `<tr class="${{isHl ? "hl" : ""}}"><td><b>${{r["model"]}}</b></td><td style="color:#94a3b8;">${{r["desc"]}}</td><td>${{fmtPct(r["cum_ret_pct"])}}</td><td>${{fmtPct(r["cagr_pct"])}}</td><td>${{fmtNum(r["sharpe"],2)}}</td><td class="neg">-${{fmtNum(r["mdd_pct"],1,"%")}}</td><td>${{r["n_trades"]}}</td><td>${{fmtNum(r["win_rate_pct"],1,"%")}}</td><td>${{aw}}</td><td>${{r["repeat_syms"]}}</td><td>${{fmtPct(r["cost_1.5x_pct"])}}</td><td>${{r["unseen_ret_pct"] !== null ? fmtPct(r["unseen_ret_pct"]) : "—"}}</td></tr>`;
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

  document.getElementById("watch-title").textContent = `최신 기준일(${{d["last_date"]}}) 상승추세 채널 관심종목 (저점 매수권 · 고점 익절권)`;
  let wh = "<thead><tr><th>종목</th><th>종목명</th><th>현재가</th><th>하단매수선</th><th>상단매도선</th><th>채널폭</th><th>위치(z)</th><th>구간</th><th>PBR</th><th>PER</th><th>ROE</th></tr></thead><tbody>";
  (d["today_watch"] || []).forEach(r => {{
    const bc = r["zone"] === "저점매수권" ? "b-buy" : r["zone"] === "저점근접" ? "b-near" : r["zone"] === "고점익절권" ? "b-sell" : "b-mid";
    wh += `<tr><td><b>${{r["symbol"]}}</b></td><td>${{r["name"]}}</td><td>${{r["close"].toLocaleString()}}</td><td class="pos">${{r["lower"].toLocaleString()}}</td><td class="neg">${{r["upper"].toLocaleString()}}</td><td>${{fmtNum(r["width_pct"],1,"%")}}</td><td>${{fmtNum(r["z"],2)}}</td><td><span class="badge ${{bc}}">${{r["zone"]}}</span></td><td>${{fmtNum(r["pbr"],2,"x")}}</td><td>${{fmtNum(r["per"],1,"x")}}</td><td>${{fmtNum(r["roe_pct"],1,"%")}}</td></tr>`;
  }});
  wh += "</tbody>";
  document.getElementById("watch-table").innerHTML = wh;
}}
selectMarket("KR");
</script>
</body>
</html>
"""
    (OUT_REPORT_DIR / "index.html").write_text(html, encoding="utf-8")


def main() -> None:
    kr = run_market_channel_study("KR")
    us = run_market_channel_study("US")
    payload = {"KR": kr, "US": us}
    write_outputs(payload)

    for mkt in ("KR", "US"):
        print(f"\n================ {mkt} CHANNEL WAVE ROTATION + AVERAGING ================")
        for p in ("full_4.5y", "recent_3y", "recent_1y"):
            print(f"\n--- {mkt} {p} ---")
            for r in [x for x in payload[mkt]["rows"] if x["period"] == p]:
                u_s = f"{r['unseen_ret_pct']:+6.1f}%" if r["unseen_ret_pct"] is not None else "    —  "
                aw = f"{r['avg_down_win_pct']:4.1f}%({r['n_avg_down']:2d})" if r["n_avg_down"] else "    —     "
                print(
                    f"{r['model']:40s} | ret={r['cum_ret_pct']:+7.2f}% | sh={r['sharpe']:+5.2f} | "
                    f"mdd=-{r['mdd_pct']:4.1f}% | tr={r['n_trades']:3d} | win={r['win_rate_pct']:4.1f}% | "
                    f"avgW={aw} | rep={r['repeat_syms']:2d} | c1.5={r['cost_1.5x_pct']:+7.2f}% | unseen={u_s}"
                )
        print(f"\n--- {mkt} YEARLY ---")
        yrs = sorted({x["year"] for x in payload[mkt]["yearly"]})
        mods = list(dict.fromkeys(x["model"] for x in payload[mkt]["yearly"]))
        print(f"{'MODEL':40s} | " + " | ".join(f"{y:>7s}" for y in yrs))
        for m in mods:
            vals = []
            for y in yrs:
                rec = next((x for x in payload[mkt]["yearly"] if x["model"] == m and x["year"] == y), None)
                vals.append(f"{rec['cum_ret_pct']:+6.1f}%" if rec else "    —  ")
            print(f"{m:40s} | " + " | ".join(vals))


if __name__ == "__main__":
    main()
