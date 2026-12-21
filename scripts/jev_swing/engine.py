"""Event-driven daily swing portfolio simulator with next-day open execution."""
from __future__ import annotations

from dataclasses import dataclass
from math import floor, sqrt
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from data import MARKET_CONFIG, MarketPanel


@dataclass(frozen=True)
class ExitPolicy:
    name: str
    stop_loss_pct: float = 0.07          # fixed stop below entry price (e.g. 0.07 = -7%)
    take_profit_pct: Optional[float] = None  # optional fixed take-profit (None = uncapped)
    trailing_stop_pct: Optional[float] = 0.10  # trailing drawdown from peak high
    trailing_activate_pct: float = 0.0   # activate trailing after +X% gain
    exit_below_ma20_after_days: Optional[int] = None  # optional trend-break exit at next open
    max_hold_days: int = 60              # max trading days held, exit at next open
    max_positions: int = 5


@dataclass
class Position:
    symbol_idx: int
    symbol: str
    entry_day_idx: int
    entry_date: str
    entry_price: float        # raw open price before slippage
    fill_entry_price: float   # open * (1 + slippage)
    shares: int
    entry_cost_paid: float    # buy fee + buy slippage impact
    entry_notional: float     # shares * fill_entry_price + buy_fee
    peak_price: float
    trailing_active: bool
    signal_score: float
    pending_exit_reason: Optional[str] = None


@dataclass
class TradeRecord:
    symbol: str
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    shares: int
    hold_days: int
    gross_pnl: float
    costs: float
    net_pnl: float
    net_ret_pct: float
    exit_reason: str
    signal_score: float


@dataclass
class BacktestResult:
    market: str
    strategy: str
    start_date: str
    end_date: str
    cost_mult: float
    dates: List[str]
    equity: np.ndarray
    cash: np.ndarray
    n_positions: np.ndarray
    trades: List[TradeRecord]
    metrics: Dict[str, float]


def _compute_metrics(
    initial_cash: float,
    dates: List[str],
    equity: np.ndarray,
    n_positions: np.ndarray,
    trades: List[TradeRecord],
) -> Dict[str, float]:
    n_days = len(equity)
    end_equity = float(equity[-1]) if n_days else initial_cash
    cum_ret_pct = (end_equity / initial_cash - 1.0) * 100.0
    years = max(n_days / 252.0, 1e-6)
    cagr_pct = ((end_equity / initial_cash) ** (1.0 / years) - 1.0) * 100.0 if end_equity > 0 else -100.0

    # Daily equity returns
    if n_days > 1:
        prev = np.concatenate([[initial_cash], equity[:-1]])
        dret = np.where(prev > 0, equity / prev - 1.0, 0.0)
        std = float(np.std(dret, ddof=1)) if n_days > 2 else 0.0
        sharpe = (float(np.mean(dret)) / std) * sqrt(252.0) if std > 1e-12 else 0.0
    else:
        sharpe = 0.0

    peaks = np.maximum.accumulate(np.maximum(equity, initial_cash))
    dd = np.where(peaks > 0, (peaks - equity) / peaks, 0.0)
    mdd_pct = float(np.max(dd) * 100.0) if n_days else 0.0

    n_trades = len(trades)
    if n_trades:
        wins = [tr for tr in trades if tr.net_pnl > 0]
        losses = [tr for tr in trades if tr.net_pnl <= 0]
        win_rate = len(wins) / n_trades * 100.0
        gross_pnl = sum(tr.gross_pnl for tr in trades)
        total_costs = sum(tr.costs for tr in trades)
        net_pnl = sum(tr.net_pnl for tr in trades)
        sum_win = sum(tr.net_pnl for tr in wins)
        sum_loss = abs(sum(tr.net_pnl for tr in losses))
        profit_factor = (sum_win / sum_loss) if sum_loss > 0 else (float("inf") if sum_win > 0 else 0.0)
        avg_win_pct = float(np.mean([tr.net_ret_pct for tr in wins])) if wins else 0.0
        avg_loss_pct = float(np.mean([tr.net_ret_pct for tr in losses])) if losses else 0.0
        payoff_ratio = (avg_win_pct / abs(avg_loss_pct)) if avg_loss_pct < 0 else 0.0
        avg_hold = float(np.mean([tr.hold_days for tr in trades]))
        avg_ret_pct = float(np.mean([tr.net_ret_pct for tr in trades]))

        # Sensitivity: remove top-1 winning trade and top-1 contributing symbol
        best_trade = max(trades, key=lambda x: x.net_pnl)
        net_ex_top_trade = net_pnl - max(best_trade.net_pnl, 0.0)
        sym_pnl: Dict[str, float] = {}
        for tr in trades:
            sym_pnl[tr.symbol] = sym_pnl.get(tr.symbol, 0.0) + tr.net_pnl
        best_sym_pnl = max(sym_pnl.values()) if sym_pnl else 0.0
        net_ex_top_sym = net_pnl - max(best_sym_pnl, 0.0)
    else:
        win_rate = 0.0
        gross_pnl = 0.0
        total_costs = 0.0
        net_pnl = 0.0
        profit_factor = 0.0
        avg_win_pct = 0.0
        avg_loss_pct = 0.0
        payoff_ratio = 0.0
        avg_hold = 0.0
        avg_ret_pct = 0.0
        net_ex_top_trade = 0.0
        net_ex_top_sym = 0.0

    exposure_pct = float(np.mean(n_positions > 0) * 100.0) if n_days else 0.0
    avg_slots = float(np.mean(n_positions)) if n_days else 0.0

    return {
        "n_days": float(n_days),
        "cum_ret_pct": cum_ret_pct,
        "cagr_pct": cagr_pct,
        "sharpe": sharpe,
        "mdd_pct": mdd_pct,
        "n_trades": float(n_trades),
        "win_rate_pct": win_rate,
        "avg_ret_pct": avg_ret_pct,
        "avg_win_pct": avg_win_pct,
        "avg_loss_pct": avg_loss_pct,
        "payoff_ratio": payoff_ratio,
        "profit_factor": min(profit_factor, 99.0),
        "avg_hold_days": avg_hold,
        "exposure_pct": exposure_pct,
        "avg_slots": avg_slots,
        "gross_pnl": gross_pnl,
        "total_costs": total_costs,
        "net_pnl": net_pnl,
        "net_ex_top_trade_pct": (net_ex_top_trade / initial_cash) * 100.0,
        "net_ex_top_sym_pct": (net_ex_top_sym / initial_cash) * 100.0,
        "end_equity": end_equity,
    }


def run_backtest(
    panel: MarketPanel,
    scores: np.ndarray,
    ma20: np.ndarray,
    policy: ExitPolicy,
    start_date: str,
    end_date: str,
    strategy_name: str,
    cost_mult: float = 1.0,
    allowed_symbols: Optional[np.ndarray] = None,
    size_mult_by_day: Optional[np.ndarray] = None,
) -> BacktestResult:
    """Simulate a daily swing portfolio over [start_date, end_date].

    Execution contract (zero look-ahead):
    - `scores[t, s]` is computed using bars <= t only. Positive finite score = buy candidate.
    - Signals from day `t - 1` execute at day `t` OPEN (if tradable: finite OHLC & volume > 0).
    - Intraday fixed SL / trailing stop / TP are evaluated conservatively on day `t`:
      gap-down below stop exits at day `t` OPEN; stop hit intraday exits at stop level;
      if both SL and TP could be hit on the same bar, SL is taken first (conservative).
    - End-of-day trend break (`close < ma20`) or max holding sets `pending_exit_reason`,
      which executes at day `t + 1` OPEN.
    - Positions open at the final day are marked-to-market at the final close (not counted as closed trades).
    """
    cfg = MARKET_CONFIG[panel.market]
    initial_cash = float(cfg["initial_cash"])
    buy_fee_rate = float(cfg["buy_fee"]) * cost_mult
    sell_fee_rate = float(cfg["sell_fee"]) * cost_mult
    sell_tax_rate = float(cfg["sell_tax"]) * cost_mult
    slippage_rate = float(cfg["slippage"]) * cost_mult

    indices = [i for i, d in enumerate(panel.dates) if start_date <= d <= end_date]
    if not indices:
        raise ValueError(f"No trading days in [{start_date}, {end_date}] for {panel.market}")

    first_i, last_i = indices[0], indices[-1]
    n_eval = len(indices)
    eval_dates = [panel.dates[i] for i in indices]
    equity_curve = np.zeros(n_eval, dtype=np.float64)
    cash_curve = np.zeros(n_eval, dtype=np.float64)
    pos_curve = np.zeros(n_eval, dtype=np.int32)

    cash = initial_cash
    positions: Dict[int, Position] = {}
    trades: List[TradeRecord] = []

    def _is_tradable(day_i: int, sym_j: int) -> bool:
        o = panel.open[day_i, sym_j]
        h = panel.high[day_i, sym_j]
        l = panel.low[day_i, sym_j]
        c = panel.close[day_i, sym_j]
        v = panel.volume[day_i, sym_j]
        return bool(np.isfinite(o) and np.isfinite(h) and np.isfinite(l) and np.isfinite(c) and np.isfinite(v) and o > 0 and v > 0)

    def _close_position(pos: Position, day_i: int, raw_exit_price: float, reason: str) -> None:
        nonlocal cash
        fill_exit = raw_exit_price * (1.0 - slippage_rate)
        proceeds_before_fee = pos.shares * fill_exit
        sell_fee_and_tax = proceeds_before_fee * (sell_fee_rate + sell_tax_rate)
        net_proceeds = proceeds_before_fee - sell_fee_and_tax
        cash += net_proceeds

        gross_pnl = pos.shares * (raw_exit_price - pos.entry_price)
        exit_slip_cost = pos.shares * (raw_exit_price - fill_exit)
        total_cost = pos.entry_cost_paid + exit_slip_cost + sell_fee_and_tax
        net_pnl = net_proceeds - pos.entry_notional
        net_ret_pct = (net_pnl / pos.entry_notional) * 100.0 if pos.entry_notional > 0 else 0.0

        trades.append(
            TradeRecord(
                symbol=pos.symbol,
                entry_date=pos.entry_date,
                exit_date=panel.dates[day_i],
                entry_price=pos.entry_price,
                exit_price=raw_exit_price,
                shares=pos.shares,
                hold_days=day_i - pos.entry_day_idx,
                gross_pnl=gross_pnl,
                costs=total_cost,
                net_pnl=net_pnl,
                net_ret_pct=net_ret_pct,
                exit_reason=reason,
                signal_score=pos.signal_score,
            )
        )

    for step, day_i in enumerate(indices):
        # 1. Execute scheduled next-open exits from previous close
        for sym_j in list(positions.keys()):
            pos = positions[sym_j]
            if pos.pending_exit_reason and _is_tradable(day_i, sym_j):
                _close_position(pos, day_i, float(panel.open[day_i, sym_j]), pos.pending_exit_reason)
                del positions[sym_j]

        # 2. Execute new entries at today's OPEN based on day_i - 1 close signals
        day_size_mult = 1.0 if size_mult_by_day is None else (float(size_mult_by_day[day_i - 1]) if day_i > 0 else 0.0)
        if day_i > 0 and day_size_mult > 0.0 and len(positions) < policy.max_positions:
            prev_scores = scores[day_i - 1]
            # Mark-to-market equity at open (or previous close if unavailable) for sizing
            mtm = cash
            for sym_j, pos in positions.items():
                px = panel.open[day_i, sym_j]
                if not np.isfinite(px) or px <= 0:
                    px = panel.close[day_i - 1, sym_j]
                mtm += pos.shares * float(px)
            target_slot = (mtm / float(policy.max_positions)) * day_size_mult

            # Candidate ranking: finite & > 0, not already held, allowed, tradable today
            cand_indices = []
            for sym_j in range(panel.n_symbols):
                if sym_j in positions:
                    continue
                if allowed_symbols is not None and not allowed_symbols[sym_j]:
                    continue
                sc = prev_scores[sym_j]
                if np.isfinite(sc) and sc > 0.0 and _is_tradable(day_i, sym_j):
                    cand_indices.append((float(sc), sym_j))
            cand_indices.sort(key=lambda x: (-x[0], x[1]))

            for sc, sym_j in cand_indices:
                if len(positions) >= policy.max_positions:
                    break
                raw_open = float(panel.open[day_i, sym_j])
                fill_open = raw_open * (1.0 + slippage_rate)
                unit_cost = fill_open * (1.0 + buy_fee_rate)
                budget = min(target_slot, cash)
                shares = int(floor(budget / unit_cost))
                if shares <= 0:
                    continue
                buy_notional = shares * fill_open
                buy_fee = buy_notional * buy_fee_rate
                total_debit = buy_notional + buy_fee
                if total_debit > cash + 1e-6:
                    shares = max(0, shares - 1)
                    if shares <= 0:
                        continue
                    buy_notional = shares * fill_open
                    buy_fee = buy_notional * buy_fee_rate
                    total_debit = buy_notional + buy_fee
                cash -= total_debit
                buy_slip_cost = shares * (fill_open - raw_open)
                positions[sym_j] = Position(
                    symbol_idx=sym_j,
                    symbol=panel.symbols[sym_j],
                    entry_day_idx=day_i,
                    entry_date=panel.dates[day_i],
                    entry_price=raw_open,
                    fill_entry_price=fill_open,
                    shares=shares,
                    entry_cost_paid=buy_slip_cost + buy_fee,
                    entry_notional=total_debit,
                    peak_price=raw_open,
                    trailing_active=(policy.trailing_activate_pct <= 0.0),
                    signal_score=sc,
                )

        # 3. Intraday stop-loss / trailing stop / take-profit checks on day_i
        for sym_j in list(positions.keys()):
            pos = positions[sym_j]
            if not _is_tradable(day_i, sym_j):
                continue
            o = float(panel.open[day_i, sym_j])
            h = float(panel.high[day_i, sym_j])
            l = float(panel.low[day_i, sym_j])
            c = float(panel.close[day_i, sym_j])

            fixed_sl = pos.entry_price * (1.0 - policy.stop_loss_pct)
            trail_sl = -1.0
            if policy.trailing_stop_pct is not None and pos.trailing_active:
                trail_sl = pos.peak_price * (1.0 - policy.trailing_stop_pct)
            eff_sl = max(fixed_sl, trail_sl)

            # Conservative priority: gap-down SL -> intraday SL -> intraday TP
            exited = False
            if day_i > pos.entry_day_idx and o <= eff_sl:
                reason = "trailing_stop_gap" if trail_sl >= fixed_sl and trail_sl > 0 else "stop_loss_gap"
                _close_position(pos, day_i, o, reason)
                del positions[sym_j]
                exited = True
            elif l <= eff_sl:
                reason = "trailing_stop" if trail_sl >= fixed_sl and trail_sl > 0 else "stop_loss"
                # On entry day, open is entry_price > eff_sl; intraday low hit eff_sl
                _close_position(pos, day_i, eff_sl, reason)
                del positions[sym_j]
                exited = True
            elif policy.take_profit_pct is not None:
                tp_price = pos.entry_price * (1.0 + policy.take_profit_pct)
                if day_i > pos.entry_day_idx and o >= tp_price:
                    _close_position(pos, day_i, o, "take_profit_gap")
                    del positions[sym_j]
                    exited = True
                elif h >= tp_price:
                    _close_position(pos, day_i, tp_price, "take_profit")
                    del positions[sym_j]
                    exited = True

            if exited:
                continue

            # Update peak price AFTER checking stop with prior peak (avoids same-bar peak-then-drop assumption)
            if h > pos.peak_price:
                pos.peak_price = h
            if not pos.trailing_active and pos.peak_price >= pos.entry_price * (1.0 + policy.trailing_activate_pct):
                pos.trailing_active = True

            # End-of-day scheduled exits for next open
            held_days = day_i - pos.entry_day_idx
            if policy.max_hold_days and held_days >= policy.max_hold_days:
                pos.pending_exit_reason = "max_hold"
            elif (
                policy.exit_below_ma20_after_days is not None
                and held_days >= policy.exit_below_ma20_after_days
                and np.isfinite(ma20[day_i, sym_j])
                and c < float(ma20[day_i, sym_j])
            ):
                pos.pending_exit_reason = "below_ma20"

        # 4. End-of-day mark-to-market equity
        eod_eq = cash
        for sym_j, pos in positions.items():
            px = panel.close[day_i, sym_j]
            if not np.isfinite(px) or px <= 0:
                px = pos.peak_price
            eod_eq += pos.shares * float(px)
        equity_curve[step] = eod_eq
        cash_curve[step] = cash
        pos_curve[step] = len(positions)

    metrics = _compute_metrics(initial_cash, eval_dates, equity_curve, pos_curve, trades)
    return BacktestResult(
        market=panel.market,
        strategy=strategy_name,
        start_date=eval_dates[0],
        end_date=eval_dates[-1],
        cost_mult=cost_mult,
        dates=eval_dates,
        equity=equity_curve,
        cash=cash_curve,
        n_positions=pos_curve,
        trades=trades,
        metrics=metrics,
    )


def benchmark_buy_and_hold(
    panel: MarketPanel,
    start_date: str,
    end_date: str,
    cost_mult: float = 1.0,
) -> BacktestResult:
    """Buy-and-hold benchmark on KOSPI0 / SPY over [start_date, end_date]."""
    cfg = MARKET_CONFIG[panel.market]
    initial_cash = float(cfg["initial_cash"])
    buy_cost = (cfg["buy_fee"] + cfg["slippage"]) * cost_mult

    indices = [i for i, d in enumerate(panel.dates) if start_date <= d <= end_date]
    eval_dates = [panel.dates[i] for i in indices]
    b_open0 = float(panel.bench_open[indices[0]])
    b_closes = panel.bench_close[indices]
    equity = initial_cash * (1.0 - buy_cost) * (b_closes / b_open0)
    pos = np.ones(len(indices), dtype=np.int32)
    cash = np.zeros(len(indices), dtype=np.float64)
    metrics = _compute_metrics(initial_cash, eval_dates, equity, pos, [])
    return BacktestResult(
        market=panel.market,
        strategy=f"B&H ({cfg['benchmark']})",
        start_date=eval_dates[0],
        end_date=eval_dates[-1],
        cost_mult=cost_mult,
        dates=eval_dates,
        equity=equity,
        cash=cash,
        n_positions=pos,
        trades=[],
        metrics=metrics,
    )
