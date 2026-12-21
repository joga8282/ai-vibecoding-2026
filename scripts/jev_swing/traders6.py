"""Daily-adapted 6 trader styles + Axis A real 1-minute signal multi-horizon evaluator."""
from __future__ import annotations

import csv
import sys
from datetime import datetime
from math import floor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
JEV_SIX_DIR = ROOT_DIR / "scripts" / "jev_six"
if str(JEV_SIX_DIR) not in sys.path:
    sys.path.insert(0, str(JEV_SIX_DIR))

try:
    from app.ai.history_store import read as read_bars  # noqa: E402
except ImportError:
    read_bars = None

try:
    from universe6 import ROOT as SIX_ROOT, base as six_base  # noqa: E402
except ImportError:
    SIX_ROOT = None
    six_base = None

from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from engine import BacktestResult, ExitPolicy, Position, TradeRecord, _compute_metrics  # noqa: E402
from features import _cross_sectional_rank, _rolling_mean  # noqa: E402
from strategies import compute_regime_mask  # noqa: E402

POLICY_INTRADAY_O2C = ExitPolicy(
    name="intraday_open_to_close",
    stop_loss_pct=0.04,
    take_profit_pct=None,
    trailing_stop_pct=None,
    max_hold_days=0,
    max_positions=5,
)

POLICY_SHORT_2_3D = ExitPolicy(
    name="short_swing_3d",
    stop_loss_pct=0.04,
    take_profit_pct=None,
    trailing_stop_pct=0.04,
    trailing_activate_pct=0.02,
    exit_below_ma20_after_days=None,
    max_hold_days=3,
    max_positions=5,
)

POLICY_MEDIUM_1_3W = ExitPolicy(
    name="medium_swing_trail",
    stop_loss_pct=0.07,
    take_profit_pct=None,
    trailing_stop_pct=0.10,
    trailing_activate_pct=0.05,
    exit_below_ma20_after_days=10,
    max_hold_days=60,
    max_positions=5,
)


def build_six_trader_daily_scores(
    panel: MarketPanel,
    features: np.ndarray,
    aux: Dict[str, np.ndarray],
    use_regime: bool = True,
) -> Dict[str, np.ndarray]:
    """Build point-in-time daily entry score matrices (T, S) for all 6 trader styles."""
    close = panel.close
    open_ = panel.open
    high = panel.high
    low = panel.low
    vol = panel.volume
    t_len, s_len = close.shape

    ma20 = aux["ma20"]
    ma60 = aux["ma60"]
    ma120 = aux["ma120"]
    rs20 = aux["rs_20d_rank"]
    rs60 = aux["rs_60d_rank"]
    dist60 = aux["dist_high_60d"]
    ret5 = aux["ret_5d"]
    ret20 = aux["ret_20d"]
    vol_ratio = aux["vol_ratio_20d"]
    dvol_rank = aux["dvol_20d_rank"]

    # Additional causal helpers
    prev_high = np.vstack([np.full((1, s_len), np.nan), high[:-1]])
    prev_low = np.vstack([np.full((1, s_len), np.nan), low[:-1]])
    prev_close = np.vstack([np.full((1, s_len), np.nan), close[:-1]])
    prev_range = prev_high - prev_low
    ret_1d = np.where(np.isfinite(prev_close) & (prev_close > 0), close / np.where(prev_close > 0, prev_close, 1.0) - 1.0, np.nan)
    prev3_close = np.vstack([np.full((3, s_len), np.nan), close[:-3]])
    ret_3d = np.where(np.isfinite(prev3_close) & (prev3_close > 0), close / np.where(prev3_close > 0, prev3_close, 1.0) - 1.0, np.nan)

    day_span = high - low
    intraday_pos = np.where(day_span > 0, (close - low) / np.where(day_span > 0, day_span, 1.0), 0.5)
    high_20d = np.full_like(high, np.nan)
    for i in range(19, t_len):
        sl = high[i - 19 : i + 1]
        ok = np.all(np.isfinite(sl), axis=0)
        if np.any(ok):
            high_20d[i, ok] = np.max(sl[:, ok], axis=0)
    dist20 = close / high_20d - 1.0

    # Rolling 5-day VWAP proxy: sum(typical * vol, 5) / sum(vol, 5)
    typical = (high + low + close) / 3.0
    pv = typical * vol
    pv_5 = _rolling_mean(pv, 5) * 5.0
    v_5 = _rolling_mean(vol, 5) * 5.0
    vwap_5d = np.where(np.isfinite(v_5) & (v_5 > 0), pv_5 / np.where(v_5 > 0, v_5, 1.0), np.nan)

    # Volatility rank (lower volatility = higher score)
    vol20 = features[:, :, 16]  # vol_20d
    low_vol_rank = 1.0 - _cross_sectional_rank(vol20)
    ret5_rank = _cross_sectional_rank(ret5)
    liq = np.isfinite(dvol_rank) & (dvol_rank >= 0.25)

    regime = compute_regime_mask(aux)[:, None] if use_regime else np.ones((t_len, 1), dtype=bool)

    # T1 · 래리 윌리엄스형 (변동성 돌파 확인봉: close > open + 0.5 * prev_range, 추세 위)
    c_larry = (
        np.isfinite(close) & np.isfinite(open_) & np.isfinite(prev_range) & np.isfinite(ma20)
        & (prev_range > 0) & (close > open_ + 0.5 * prev_range)
        & (close > ma20) & np.isfinite(vol_ratio) & (vol_ratio >= 1.1) & liq & regime
    )
    s_larry = np.where(c_larry, (close - open_) / np.maximum(prev_range, 1e-9), np.nan)

    # T2 · VWAP B형 (일봉 5일 거래량가중평균 지지 반등 근사)
    c_vwap = (
        np.isfinite(close) & np.isfinite(open_) & np.isfinite(low) & np.isfinite(vwap_5d) & np.isfinite(ma60)
        & (low <= vwap_5d * 1.01) & (close > vwap_5d) & (close > open_)
        & (close > ma60) & np.isfinite(vol_ratio) & (vol_ratio >= 1.2) & liq & regime
    )
    s_vwap = np.where(c_vwap, np.where(np.isfinite(rs20), rs20, 0.5) * np.minimum(vol_ratio, 3.0), np.nan)

    # T3 · 마하세븐형 (단기 급등·거래량 폭증 모멘텀 추세 근사)
    c_maha = (
        np.isfinite(ret_3d) & np.isfinite(ret_1d) & np.isfinite(vol_ratio) & np.isfinite(ma20)
        & (ret_3d >= 0.03) & (ret_1d >= 0.015) & (vol_ratio >= 1.8)
        & (intraday_pos >= 0.70) & (close > ma20) & liq & regime
    )
    s_maha = np.where(c_maha, ret_3d * np.minimum(vol_ratio, 5.0), np.nan)

    # T4 · 홍인기형 (시장 주도주 정배열 + 단기 눌림 후 양봉 재반등 근사)
    c_hong = (
        np.isfinite(close) & np.isfinite(open_) & np.isfinite(ma20) & np.isfinite(ma60)
        & np.isfinite(rs20) & np.isfinite(dist20) & np.isfinite(ret_1d)
        & (close > ma20) & (ma20 > ma60) & (rs20 >= 0.75)
        & (dist20 <= -0.02) & (dist20 >= -0.12) & (ret_1d > 0.0) & (close > open_)
        & np.isfinite(dvol_rank) & (dvol_rank >= 0.50) & regime
    )
    s_hong = np.where(c_hong, rs20 + 0.3 * dvol_rank, np.nan)

    # T5 · 윌리엄 오닐형 (CAN SLIM 가격·RS 신고가 돌파 — 일봉 원형 근접)
    c_oneil = (
        np.isfinite(close) & np.isfinite(ma20) & np.isfinite(ma60) & np.isfinite(ma120)
        & np.isfinite(rs60) & np.isfinite(dist60) & np.isfinite(vol_ratio)
        & (close > ma20) & (ma20 > ma60) & (ma60 > ma120)
        & (rs60 >= 0.80) & (dist60 >= -0.05) & (vol_ratio >= 1.3) & liq & regime
    )
    s_oneil = np.where(c_oneil, 0.7 * rs60 + 0.3 * np.minimum(vol_ratio / 3.0, 1.0), np.nan)

    # T6 · 김민겸형 (횡단면 다팩터 종합 1군: 20일수익 40% + 거래대금 25% + 5일수익 20% + 저변동 15%)
    kq_raw = 0.40 * rs20 + 0.25 * dvol_rank + 0.20 * ret5_rank + 0.15 * low_vol_rank
    c_kq = (
        np.isfinite(kq_raw) & np.isfinite(ret20) & np.isfinite(close) & np.isfinite(ma20)
        & (kq_raw >= 0.72) & (ret20 > 0.0) & (close > ma20) & liq & regime
    )
    s_kq = np.where(c_kq, kq_raw, np.nan)

    return {
        "T1_래리(돌파)": s_larry,
        "T2_VWAP_B(지지)": s_vwap,
        "T3_마하세븐(급등)": s_maha,
        "T4_홍인기(주도눌림)": s_hong,
        "T5_오닐(RS돌파)": s_oneil,
        "T6_김민겸형(다팩터)": s_kq,
    }


def run_intraday_open_to_close(
    panel: MarketPanel,
    scores: np.ndarray,
    start_date: str,
    end_date: str,
    strategy_name: str,
    cost_mult: float = 1.0,
    max_positions: int = 5,
    larry_native_breakout: bool = False,
    regime_mask: Optional[np.ndarray] = None,
) -> BacktestResult:
    """Same-day (0-day hold) backtest on daily bars: enter at OPEN (or Larry target), exit at CLOSE."""
    cfg = MARKET_CONFIG[panel.market]
    initial_cash = float(cfg["initial_cash"])
    buy_fee = float(cfg["buy_fee"]) * cost_mult
    sell_fee = float(cfg["sell_fee"]) * cost_mult
    sell_tax = float(cfg["sell_tax"]) * cost_mult
    slip = float(cfg["slippage"]) * cost_mult

    indices = [i for i, d in enumerate(panel.dates) if start_date <= d <= end_date]
    eval_dates = [panel.dates[i] for i in indices]
    equity = np.zeros(len(indices), dtype=np.float64)
    cash_arr = np.zeros(len(indices), dtype=np.float64)
    pos_arr = np.zeros(len(indices), dtype=np.int32)
    cash = initial_cash
    trades: List[TradeRecord] = []

    for step, day_i in enumerate(indices):
        if day_i == 0:
            equity[step] = cash
            cash_arr[step] = cash
            continue

        cands: List[Tuple[float, int, float]] = []
        if larry_native_breakout:
            if regime_mask is None or bool(regime_mask[day_i - 1]):
                for j in range(panel.n_symbols):
                    o = panel.open[day_i, j]
                    h = panel.high[day_i, j]
                    c = panel.close[day_i, j]
                    v = panel.volume[day_i, j]
                    ph = panel.high[day_i - 1, j]
                    pl = panel.low[day_i - 1, j]
                    if not (np.isfinite(o) and np.isfinite(h) and np.isfinite(c) and np.isfinite(v) and v > 0 and o > 0):
                        continue
                    if not (np.isfinite(ph) and np.isfinite(pl) and ph > pl):
                        continue
                    target = o + 0.5 * (ph - pl)
                    if h >= target:
                        # Rank by prior-day score if available, else volume
                        sc = float(scores[day_i - 1, j]) if np.isfinite(scores[day_i - 1, j]) else float(panel.volume[day_i - 1, j])
                        cands.append((sc, j, float(target)))
        else:
            prev_sc = scores[day_i - 1]
            for j in range(panel.n_symbols):
                sc = prev_sc[j]
                if not (np.isfinite(sc) and sc > 0):
                    continue
                o = panel.open[day_i, j]
                c = panel.close[day_i, j]
                v = panel.volume[day_i, j]
                if np.isfinite(o) and np.isfinite(c) and np.isfinite(v) and o > 0 and c > 0 and v > 0:
                    cands.append((float(sc), j, float(o)))

        cands.sort(key=lambda x: (-x[0], x[1]))
        chosen = cands[:max_positions]
        day_open_cash = cash
        slot_budget = day_open_cash / float(max_positions)
        day_filled = 0

        for sc, j, raw_entry in chosen:
            raw_exit = float(panel.close[day_i, j])
            fill_in = raw_entry * (1.0 + slip)
            unit_in = fill_in * (1.0 + buy_fee)
            shares = int(floor(min(slot_budget, cash) / unit_in))
            if shares <= 0:
                continue
            buy_notional = shares * fill_in
            bfee = buy_notional * buy_fee
            debit = buy_notional + bfee
            cash -= debit

            fill_out = raw_exit * (1.0 - slip)
            gross_out = shares * fill_out
            sfee = gross_out * (sell_fee + sell_tax)
            net_out = gross_out - sfee
            cash += net_out

            gross_pnl = shares * (raw_exit - raw_entry)
            costs = shares * (fill_in - raw_entry) + bfee + shares * (raw_exit - fill_out) + sfee
            net_pnl = net_out - debit
            trades.append(
                TradeRecord(
                    symbol=panel.symbols[j],
                    entry_date=panel.dates[day_i],
                    exit_date=panel.dates[day_i],
                    entry_price=raw_entry,
                    exit_price=raw_exit,
                    shares=shares,
                    hold_days=0,
                    gross_pnl=gross_pnl,
                    costs=costs,
                    net_pnl=net_pnl,
                    net_ret_pct=(net_pnl / debit) * 100.0 if debit > 0 else 0.0,
                    exit_reason="same_day_close",
                    signal_score=sc,
                )
            )
            day_filled += 1

        equity[step] = cash
        cash_arr[step] = cash
        pos_arr[step] = day_filled

    metrics = _compute_metrics(initial_cash, eval_dates, equity, pos_arr, trades)
    return BacktestResult(
        market=panel.market,
        strategy=strategy_name,
        start_date=eval_dates[0],
        end_date=eval_dates[-1],
        cost_mult=cost_mult,
        dates=eval_dates,
        equity=equity,
        cash=cash_arr,
        n_positions=pos_arr,
        trades=trades,
        metrics=metrics,
    )


def load_real_intraday_entry_prices(
    market: str,
    core_symbols: List[str],
    start_date: str = "2025-12-19",
    end_date: str = "2026-12-18",
) -> Dict[str, List[dict]]:
    """Load exact real 1m entry signals & 1m open prices from opportunities.csv for the 6 traders."""
    opp_path = SIX_ROOT / "results" / "opportunities.csv"
    by_strat: Dict[str, List[dict]] = {}

    # Cache 1-minute open prices keyed by (symbol, iso_timestamp)
    minute_cache: Dict[Tuple[str, str], float] = {}
    for sym in core_symbols:
        bars_1m = read_bars(six_base(market, sym), market, sym, "1m")
        for b in bars_1m:
            ts = b["at"].isoformat()
            if b["open"] > 0 and b["volume"] >= 0:
                minute_cache[(sym, ts)] = float(b["open"])

    with opp_path.open(encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            if r["market"] != market or r["scope"] != "core":
                continue
            if not (start_date <= r["day"] <= end_date):
                continue
            sym = r["symbol"]
            if sym not in core_symbols:
                continue
            entry_ts = r["entry_at"]
            entry_px = minute_cache.get((sym, entry_ts))
            if entry_px is None or entry_px <= 0:
                continue
            by_strat.setdefault(r["strategy"], []).append(
                {
                    "symbol": sym,
                    "day": r["day"],
                    "entry_at": entry_ts,
                    "entry_price": entry_px,
                    "orig_net": float(r["net"]),
                    "orig_costs": float(r["costs"]),
                    "orig_spent": float(r["spent"]),
                }
            )
    for strat in by_strat:
        by_strat[strat].sort(key=lambda x: (x["day"], x["entry_at"], x["symbol"]))
    return by_strat


def simulate_real_intraday_signals_multi_horizon(
    panel: MarketPanel,
    signals: List[dict],
    ma20: np.ndarray,
    regime_mask: Optional[np.ndarray],
    policy: ExitPolicy,
    start_date: str,
    end_date: str,
    strategy_name: str,
    horizon_mode: str,  # "same_day_close" | "short_3d" | "medium_trail"
    cost_mult: float = 1.0,
) -> BacktestResult:
    """Take EXACT historical 1m entry signals (real entry_at open price) and test 3 exit horizons!

    - On entry day `day_i`: entry happens intraday at exact `entry_price` (1m bar open at `entry_at`).
    - `same_day_close`: close at `panel.close[day_i, sym]` on the same day.
    - `short_3d` / `medium_trail`: hold overnight using daily OHLC stops/trailing from `day_i + 1` onward.
      (On entry day itself, we also check conservative intraday stop if `panel.low[day_i]` breached fixed SL
       below `entry_price`, or skip same-day high trailing peak until day close.)
    """
    cfg = MARKET_CONFIG[panel.market]
    initial_cash = float(cfg["initial_cash"])
    buy_fee = float(cfg["buy_fee"]) * cost_mult
    sell_fee = float(cfg["sell_fee"]) * cost_mult
    sell_tax = float(cfg["sell_tax"]) * cost_mult
    slip = float(cfg["slippage"]) * cost_mult

    indices = [i for i, d in enumerate(panel.dates) if start_date <= d <= end_date]
    eval_dates = [panel.dates[i] for i in indices]
    sig_by_day: Dict[str, List[dict]] = {}
    for s in signals:
        sig_by_day.setdefault(s["day"], []).append(s)

    equity = np.zeros(len(indices), dtype=np.float64)
    cash_arr = np.zeros(len(indices), dtype=np.float64)
    pos_arr = np.zeros(len(indices), dtype=np.int32)

    cash = initial_cash
    positions: Dict[int, Position] = {}
    trades: List[TradeRecord] = []

    def _tradable(day_i: int, sym_j: int) -> bool:
        o = panel.open[day_i, sym_j]
        c = panel.close[day_i, sym_j]
        v = panel.volume[day_i, sym_j]
        return bool(np.isfinite(o) and np.isfinite(c) and np.isfinite(v) and o > 0 and c > 0 and v > 0)

    def _close_pos(pos: Position, day_i: int, raw_exit: float, reason: str) -> None:
        nonlocal cash
        fill_out = raw_exit * (1.0 - slip)
        gross_out = pos.shares * fill_out
        sfee = gross_out * (sell_fee + sell_tax)
        net_out = gross_out - sfee
        cash += net_out
        gross_pnl = pos.shares * (raw_exit - pos.entry_price)
        costs = pos.entry_cost_paid + pos.shares * (raw_exit - fill_out) + sfee
        net_pnl = net_out - pos.entry_notional
        trades.append(
            TradeRecord(
                symbol=pos.symbol,
                entry_date=pos.entry_date,
                exit_date=panel.dates[day_i],
                entry_price=pos.entry_price,
                exit_price=raw_exit,
                shares=pos.shares,
                hold_days=day_i - pos.entry_day_idx,
                gross_pnl=gross_pnl,
                costs=costs,
                net_pnl=net_pnl,
                net_ret_pct=(net_pnl / pos.entry_notional) * 100.0 if pos.entry_notional > 0 else 0.0,
                exit_reason=reason,
                signal_score=1.0,
            )
        )

    for step, day_i in enumerate(indices):
        day_str = panel.dates[day_i]

        # 1. Scheduled next-open exits from previous close
        for sym_j in list(positions.keys()):
            pos = positions[sym_j]
            if pos.pending_exit_reason and _tradable(day_i, sym_j):
                _close_pos(pos, day_i, float(panel.open[day_i, sym_j]), pos.pending_exit_reason)
                del positions[sym_j]

        # 2. Check overnight stops on existing positions (entered on earlier days)
        for sym_j in list(positions.keys()):
            pos = positions[sym_j]
            if not _tradable(day_i, sym_j):
                continue
            o = float(panel.open[day_i, sym_j])
            h = float(panel.high[day_i, sym_j])
            l = float(panel.low[day_i, sym_j])
            c = float(panel.close[day_i, sym_j])
            fixed_sl = pos.entry_price * (1.0 - policy.stop_loss_pct)
            trail_sl = pos.peak_price * (1.0 - policy.trailing_stop_pct) if (policy.trailing_stop_pct and pos.trailing_active) else -1.0
            eff_sl = max(fixed_sl, trail_sl)

            if o <= eff_sl:
                _close_pos(pos, day_i, o, "trailing_stop_gap" if trail_sl >= fixed_sl and trail_sl > 0 else "stop_loss_gap")
                del positions[sym_j]
                continue
            if l <= eff_sl:
                _close_pos(pos, day_i, eff_sl, "trailing_stop" if trail_sl >= fixed_sl and trail_sl > 0 else "stop_loss")
                del positions[sym_j]
                continue
            if h > pos.peak_price:
                pos.peak_price = h
            if not pos.trailing_active and pos.peak_price >= pos.entry_price * (1.0 + policy.trailing_activate_pct):
                pos.trailing_active = True

            held = day_i - pos.entry_day_idx
            if policy.max_hold_days and held >= policy.max_hold_days:
                pos.pending_exit_reason = "max_hold"
            elif (
                policy.exit_below_ma20_after_days is not None
                and held >= policy.exit_below_ma20_after_days
                and np.isfinite(ma20[day_i, sym_j])
                and c < float(ma20[day_i, sym_j])
            ):
                pos.pending_exit_reason = "below_ma20"

        # 3. Execute today's real 1-minute entry signals (ordered chronologically by entry_at)
        regime_ok = True if regime_mask is None else (day_i > 0 and bool(regime_mask[day_i - 1]))
        if regime_ok and day_str in sig_by_day and len(positions) < policy.max_positions:
            mtm = cash + sum(
                pos.shares * float(panel.open[day_i, j] if np.isfinite(panel.open[day_i, j]) else pos.entry_price)
                for j, pos in positions.items()
            )
            slot_budget = mtm / float(policy.max_positions)
            for sig in sig_by_day[day_str]:
                if len(positions) >= policy.max_positions:
                    break
                sym_j = panel.sym_to_idx.get(sig["symbol"])
                if sym_j is None or sym_j in positions or not _tradable(day_i, sym_j):
                    continue
                raw_entry = float(sig["entry_price"])
                fill_in = raw_entry * (1.0 + slip)
                unit_in = fill_in * (1.0 + buy_fee)
                shares = int(floor(min(slot_budget, cash) / unit_in))
                if shares <= 0:
                    continue
                buy_notional = shares * fill_in
                bfee = buy_notional * buy_fee
                debit = buy_notional + bfee
                cash -= debit
                pos = Position(
                    symbol_idx=sym_j,
                    symbol=sig["symbol"],
                    entry_day_idx=day_i,
                    entry_date=day_str,
                    entry_price=raw_entry,
                    fill_entry_price=fill_in,
                    shares=shares,
                    entry_cost_paid=shares * (fill_in - raw_entry) + bfee,
                    entry_notional=debit,
                    peak_price=max(raw_entry, float(panel.close[day_i, sym_j])),
                    trailing_active=(policy.trailing_activate_pct <= 0.0),
                    signal_score=1.0,
                )
                if horizon_mode == "same_day_close":
                    _close_pos(pos, day_i, float(panel.close[day_i, sym_j]), "same_day_close")
                else:
                    # Check if closing price on entry day already breached stop loss
                    c_today = float(panel.close[day_i, sym_j])
                    if c_today <= raw_entry * (1.0 - policy.stop_loss_pct):
                        _close_pos(pos, day_i, c_today, "entry_day_close_sl")
                    else:
                        if pos.peak_price >= raw_entry * (1.0 + policy.trailing_activate_pct):
                            pos.trailing_active = True
                        positions[sym_j] = pos

        eod_eq = cash + sum(
            pos.shares * float(panel.close[day_i, j] if np.isfinite(panel.close[day_i, j]) else pos.entry_price)
            for j, pos in positions.items()
        )
        equity[step] = eod_eq
        cash_arr[step] = cash
        pos_arr[step] = len(positions)

    metrics = _compute_metrics(initial_cash, eval_dates, equity, pos_arr, trades)
    return BacktestResult(
        market=panel.market,
        strategy=strategy_name,
        start_date=eval_dates[0],
        end_date=eval_dates[-1],
        cost_mult=cost_mult,
        dates=eval_dates,
        equity=equity,
        cash=cash_arr,
        n_positions=pos_arr,
        trades=trades,
        metrics=metrics,
    )
