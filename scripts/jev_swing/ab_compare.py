"""Direction A (High-Volatility Concentrated Short/Swing) vs Direction B (Core-Satellite & Low-Turnover)."""
from __future__ import annotations

import csv
import json
import sys
from math import floor, sqrt
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from data import MARKET_CONFIG, MarketPanel, load_market_panel  # noqa: E402
from engine import BacktestResult, ExitPolicy, TradeRecord, _compute_metrics, benchmark_buy_and_hold, run_backtest  # noqa: E402
from features import _cross_sectional_rank, _rolling_mean, build_features  # noqa: E402
from strategies import (  # noqa: E402
    EVAL_PERIODS,
    POLICY_SWING_TRAIL,
    compute_regime_mask,
    fit_walk_forward_lgbm,
    score_hybrid_rule_lgbm,
    score_rule_momentum,
)
from synergy import build_synergy_scores, fit_walk_forward_excess_lgbm  # noqa: E402
from traders6 import build_six_trader_daily_scores  # noqa: E402

AB_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-ab-v1"
AB_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-ab"

# Direction A policies (concentrated high-beta compounding)
POL_A_SHORT_2SLOT = ExitPolicy(
    name="a_short_3d_2slot",
    stop_loss_pct=0.05,
    take_profit_pct=None,
    trailing_stop_pct=0.04,
    trailing_activate_pct=0.03,
    exit_below_ma20_after_days=None,
    max_hold_days=3,
    max_positions=2,
)

POL_A_SHORT5D_2SLOT = ExitPolicy(
    name="a_short_5d_2slot",
    stop_loss_pct=0.05,
    take_profit_pct=None,
    trailing_stop_pct=0.05,
    trailing_activate_pct=0.03,
    exit_below_ma20_after_days=None,
    max_hold_days=5,
    max_positions=2,
)

POL_A_SWING_2SLOT = ExitPolicy(
    name="a_swing_2slot",
    stop_loss_pct=0.08,
    take_profit_pct=None,
    trailing_stop_pct=0.12,
    trailing_activate_pct=0.06,
    exit_below_ma20_after_days=10,
    max_hold_days=60,
    max_positions=2,
)

POL_A_SWING_1SLOT = ExitPolicy(
    name="a_swing_1slot_allin",
    stop_loss_pct=0.08,
    take_profit_pct=None,
    trailing_stop_pct=0.12,
    trailing_activate_pct=0.06,
    exit_below_ma20_after_days=10,
    max_hold_days=60,
    max_positions=1,
)


def build_high_vol_leader_mask(aux: Dict[str, np.ndarray]) -> np.ndarray:
    """Strictly causal point-in-time mask: ATR14% in top 40% of active universe (or >= 3.0%) + liquid."""
    atr_pct = aux["atr14_pct"]
    atr_rank = _cross_sectional_rank(atr_pct)
    dvol_rank = aux["dvol_20d_rank"]
    return (
        np.isfinite(atr_pct)
        & np.isfinite(dvol_rank)
        & (dvol_rank >= 0.35)
        & ((atr_pct >= 0.030) | (np.isfinite(atr_rank) & (atr_rank >= 0.60)))
    )


def run_trend_filtered_benchmark(
    panel: MarketPanel,
    start_date: str,
    end_date: str,
    cost_mult: float = 1.0,
) -> BacktestResult:
    """Hold KOSPI0/SPY when prior-day bench_close > bench_ma120, else cash. Next-day open execution."""
    cfg = MARKET_CONFIG[panel.market]
    init_cash = float(cfg["initial_cash"])
    buy_cost = (cfg["buy_fee"] + cfg["slippage"]) * cost_mult
    sell_cost = (cfg["sell_fee"] + cfg["sell_tax"] + cfg["slippage"]) * cost_mult

    bma120 = _rolling_mean(panel.bench_close, 120)
    indices = [i for i, d in enumerate(panel.dates) if start_date <= d <= end_date]
    eval_dates = [panel.dates[i] for i in indices]

    cash = init_cash
    units = 0.0
    entry_px = 0.0
    entry_date = ""
    entry_idx = 0
    entry_notional = 0.0
    entry_cost = 0.0
    trades: List[TradeRecord] = []
    eq = np.zeros(len(indices), dtype=np.float64)
    cash_arr = np.zeros(len(indices), dtype=np.float64)
    pos_arr = np.zeros(len(indices), dtype=np.int32)

    for step, day_i in enumerate(indices):
        want_in = False
        if day_i > 0 and np.isfinite(bma120[day_i - 1]):
            want_in = bool(panel.bench_close[day_i - 1] > bma120[day_i - 1])
        o = float(panel.bench_open[day_i])
        c = float(panel.bench_close[day_i])
        if want_in and units == 0.0 and o > 0:
            cost_amt = cash * buy_cost
            units = (cash - cost_amt) / o
            entry_px = o
            entry_date = panel.dates[day_i]
            entry_idx = day_i
            entry_notional = cash
            entry_cost = cost_amt
            cash = 0.0
        elif not want_in and units > 0.0 and o > 0:
            gross_val = units * o
            cost_amt = gross_val * sell_cost
            net_val = gross_val - cost_amt
            cash = net_val
            trades.append(
                TradeRecord(
                    symbol=cfg["benchmark"],
                    entry_date=entry_date,
                    exit_date=panel.dates[day_i],
                    entry_price=entry_px,
                    exit_price=o,
                    shares=1,
                    hold_days=day_i - entry_idx,
                    gross_pnl=units * (o - entry_px),
                    costs=entry_cost + cost_amt,
                    net_pnl=net_val - entry_notional,
                    net_ret_pct=(net_val / entry_notional - 1.0) * 100.0,
                    exit_reason="below_ma120",
                    signal_score=1.0,
                )
            )
            units = 0.0
        eq[step] = cash + units * c
        cash_arr[step] = cash
        pos_arr[step] = 1 if units > 0 else 0

    metrics = _compute_metrics(init_cash, eval_dates, eq, pos_arr, trades)
    return BacktestResult(
        market=panel.market,
        strategy=f"TrendBench({cfg['benchmark']}>MA120)",
        start_date=eval_dates[0],
        end_date=eval_dates[-1],
        cost_mult=cost_mult,
        dates=eval_dates,
        equity=eq,
        cash=cash_arr,
        n_positions=pos_arr,
        trades=trades,
        metrics=metrics,
    )


def combine_core_satellite(
    core: BacktestResult,
    sat: BacktestResult,
    core_weight: float,
    name: str,
    rebalance_days: int = 126,
    cost_mult: float = 1.0,
) -> BacktestResult:
    """Combine two daily equity curves with semi-annual rebalancing & explicit rebalance transaction costs."""
    assert core.dates == sat.dates
    cfg = MARKET_CONFIG[core.market]
    init_cash = float(cfg["initial_cash"])
    # Approximate 1-way rebalance cost (buy + sell average)
    rebal_cost = (cfg["buy_fee"] + cfg["sell_fee"] + cfg["sell_tax"] * 0.5 + cfg["slippage"]) * cost_mult

    n = len(core.dates)
    c_ret = np.ones(n, dtype=np.float64)
    s_ret = np.ones(n, dtype=np.float64)
    c_ret[0] = core.equity[0] / init_cash
    s_ret[0] = sat.equity[0] / init_cash
    c_ret[1:] = core.equity[1:] / np.maximum(core.equity[:-1], 1e-9)
    s_ret[1:] = sat.equity[1:] / np.maximum(sat.equity[:-1], 1e-9)

    c_val = init_cash * core_weight
    s_val = init_cash * (1.0 - core_weight)
    eq = np.zeros(n, dtype=np.float64)
    pos = np.maximum(core.n_positions, sat.n_positions)
    total_rebal_cost = 0.0

    for i in range(n):
        c_val *= c_ret[i]
        s_val *= s_ret[i]
        tot = c_val + s_val
        if i > 0 and (i % rebalance_days == 0):
            target_c = tot * core_weight
            shift = abs(target_c - c_val)
            fee = shift * rebal_cost
            total_rebal_cost += fee
            tot = max(tot - fee, 0.0)
            c_val = tot * core_weight
            s_val = tot * (1.0 - core_weight)
        eq[i] = c_val + s_val

    metrics = _compute_metrics(init_cash, core.dates, eq, pos, sat.trades)
    # Adjust total_costs & gross/net metrics accurately for combined portfolio
    metrics["total_costs"] = (1.0 - core_weight) * sat.metrics["total_costs"] + core_weight * core.metrics["total_costs"] + total_rebal_cost
    metrics["net_pnl"] = float(eq[-1] - init_cash)
    metrics["gross_pnl"] = metrics["net_pnl"] + metrics["total_costs"]
    metrics["net_ex_top_sym_pct"] = (1.0 - core_weight) * sat.metrics["net_ex_top_sym_pct"] + core_weight * core.metrics["cum_ret_pct"]

    return BacktestResult(
        market=core.market,
        strategy=name,
        start_date=core.start_date,
        end_date=core.end_date,
        cost_mult=cost_mult,
        dates=core.dates,
        equity=eq,
        cash=np.zeros(n),
        n_positions=pos,
        trades=sat.trades,
        metrics=metrics,
    )


def run_low_turnover_monthly_quality_mom(
    panel: MarketPanel,
    features: np.ndarray,
    aux: Dict[str, np.ndarray],
    start_date: str,
    end_date: str,
    cost_mult: float = 1.0,
    max_positions: int = 5,
) -> BacktestResult:
    """B4: Monthly low-turnover quality momentum (top 5 by 120d RS + low vol; keep if still in top 15)."""
    cfg = MARKET_CONFIG[panel.market]
    init_cash = float(cfg["initial_cash"])
    buy_fee = float(cfg["buy_fee"]) * cost_mult
    sell_fee = float(cfg["sell_fee"]) * cost_mult
    sell_tax = float(cfg["sell_tax"]) * cost_mult
    slip = float(cfg["slippage"]) * cost_mult

    rs120 = aux["rs_120d_rank"]
    vol20 = features[:, :, 16]
    low_vol_rank = 1.0 - _cross_sectional_rank(vol20)
    dvol_rank = aux["dvol_20d_rank"]
    ma120 = aux["ma120"]
    score_mat = 0.65 * rs120 + 0.35 * low_vol_rank
    regime = compute_regime_mask(aux)

    indices = [i for i, d in enumerate(panel.dates) if start_date <= d <= end_date]
    eval_dates = [panel.dates[i] for i in indices]

    cash = init_cash
    holdings: Dict[int, dict] = {}
    trades: List[TradeRecord] = []
    eq = np.zeros(len(indices), dtype=np.float64)
    cash_arr = np.zeros(len(indices), dtype=np.float64)
    pos_arr = np.zeros(len(indices), dtype=np.int32)

    def _tradable(di: int, sj: int) -> bool:
        o = panel.open[di, sj]
        c = panel.close[di, sj]
        v = panel.volume[di, sj]
        return bool(np.isfinite(o) and np.isfinite(c) and np.isfinite(v) and o > 0 and c > 0 and v > 0)

    def _sell(sj: int, di: int, reason: str) -> None:
        nonlocal cash
        h = holdings.pop(sj)
        raw_out = float(panel.open[di, sj])
        fill_out = raw_out * (1.0 - slip)
        gross_out = h["shares"] * fill_out
        sfee = gross_out * (sell_fee + sell_tax)
        net_out = gross_out - sfee
        cash += net_out
        gross_pnl = h["shares"] * (raw_out - h["entry_px"])
        costs = h["entry_cost"] + h["shares"] * (raw_out - fill_out) + sfee
        net_pnl = net_out - h["debit"]
        trades.append(
            TradeRecord(
                symbol=panel.symbols[sj],
                entry_date=h["entry_date"],
                exit_date=panel.dates[di],
                entry_price=h["entry_px"],
                exit_price=raw_out,
                shares=h["shares"],
                hold_days=di - h["entry_idx"],
                gross_pnl=gross_pnl,
                costs=costs,
                net_pnl=net_pnl,
                net_ret_pct=(net_pnl / h["debit"]) * 100.0 if h["debit"] > 0 else 0.0,
                exit_reason=reason,
                signal_score=h["score"],
            )
        )

    for step, day_i in enumerate(indices):
        if day_i > 0 and (step % 21 == 0):
            prev_i = day_i - 1
            # Rank eligible symbols on prev_i
            cands = []
            for j in range(panel.n_symbols):
                sc = score_mat[prev_i, j]
                c_prev = panel.close[prev_i, j]
                m120 = ma120[prev_i, j]
                dv = dvol_rank[prev_i, j]
                if np.isfinite(sc) and np.isfinite(c_prev) and np.isfinite(m120) and np.isfinite(dv) and dv >= 0.30 and c_prev > m120:
                    cands.append((float(sc), j))
            cands.sort(key=lambda x: (-x[0], x[1]))
            top15 = {j for _, j in cands[:15]}

            # Sell holdings that fell below MA120 or dropped out of top 15 (or bearish regime)
            for sj in list(holdings.keys()):
                if not _tradable(day_i, sj):
                    continue
                if (not bool(regime[prev_i])) or (sj not in top15):
                    _sell(sj, day_i, "regime_off" if not bool(regime[prev_i]) else "rank_drop")

            # Buy into open slots if regime is ON
            if bool(regime[prev_i]) and len(holdings) < max_positions:
                mtm = cash + sum(h["shares"] * float(panel.open[day_i, sj]) for sj, h in holdings.items() if _tradable(day_i, sj))
                slot_budget = mtm / float(max_positions)
                for sc, sj in cands:
                    if len(holdings) >= max_positions:
                        break
                    if sj in holdings or not _tradable(day_i, sj):
                        continue
                    raw_in = float(panel.open[day_i, sj])
                    fill_in = raw_in * (1.0 + slip)
                    unit = fill_in * (1.0 + buy_fee)
                    shares = int(floor(min(slot_budget, cash) / unit))
                    if shares <= 0:
                        continue
                    buy_not = shares * fill_in
                    bfee = buy_not * buy_fee
                    debit = buy_not + bfee
                    cash -= debit
                    holdings[sj] = {
                        "shares": shares,
                        "entry_px": raw_in,
                        "entry_date": panel.dates[day_i],
                        "entry_idx": day_i,
                        "debit": debit,
                        "entry_cost": shares * (fill_in - raw_in) + bfee,
                        "score": sc,
                    }

        eod = cash + sum(
            h["shares"] * float(panel.close[day_i, sj] if np.isfinite(panel.close[day_i, sj]) else h["entry_px"])
            for sj, h in holdings.items()
        )
        eq[step] = eod
        cash_arr[step] = cash
        pos_arr[step] = len(holdings)

    metrics = _compute_metrics(init_cash, eval_dates, eq, pos_arr, trades)
    return BacktestResult(
        market=panel.market,
        strategy="B4_우량모멘텀_월간저회전",
        start_date=eval_dates[0],
        end_date=eval_dates[-1],
        cost_mult=cost_mult,
        dates=eval_dates,
        equity=eq,
        cash=cash_arr,
        n_positions=pos_arr,
        trades=trades,
        metrics=metrics,
    )


def _extra_risk_stats(res: BacktestResult) -> dict:
    """Compute worst month %, worst year %, Calmar ratio, and max consecutive losing trades."""
    init_eq = float(MARKET_CONFIG[res.market]["initial_cash"])
    by_m: Dict[str, List[int]] = {}
    by_y: Dict[str, List[int]] = {}
    for i, d in enumerate(res.dates):
        by_m.setdefault(d[:7], []).append(i)
        by_y.setdefault(d[:4], []).append(i)

    prev = init_eq
    m_rets = []
    for ym in sorted(by_m):
        end = float(res.equity[by_m[ym][-1]])
        m_rets.append((end / prev - 1.0) * 100.0 if prev > 0 else 0.0)
        prev = end

    prev = init_eq
    y_rets = {}
    for yr in sorted(by_y):
        end = float(res.equity[by_y[yr][-1]])
        y_rets[yr] = round((end / prev - 1.0) * 100.0, 2) if prev > 0 else 0.0
        prev = end

    max_consec_loss = 0
    cur_loss = 0
    for tr in res.trades:
        if tr.net_pnl <= 0:
            cur_loss += 1
            max_consec_loss = max(max_consec_loss, cur_loss)
        else:
            cur_loss = 0

    mdd = res.metrics["mdd_pct"]
    calmar = (res.metrics["cagr_pct"] / mdd) if mdd > 0.1 else 0.0
    return {
        "calmar": round(calmar, 2),
        "worst_month_pct": round(min(m_rets), 2) if m_rets else 0.0,
        "worst_year_pct": round(min(y_rets.values()), 2) if y_rets else 0.0,
        "max_consec_loss": int(max_consec_loss),
        "annual_pct": y_rets,
    }


def _pack(direction: str, period: str, res: BacktestResult, stress: BacktestResult | None) -> dict:
    m = res.metrics
    rk = _extra_risk_stats(res)
    return {
        "market": res.market,
        "direction": direction,
        "period": period,
        "strategy": res.strategy,
        "cum_ret_pct": round(m["cum_ret_pct"], 2),
        "cagr_pct": round(m["cagr_pct"], 2),
        "sharpe": round(m["sharpe"], 2),
        "calmar": rk["calmar"],
        "mdd_pct": round(m["mdd_pct"], 1),
        "worst_month_pct": rk["worst_month_pct"],
        "worst_year_pct": rk["worst_year_pct"],
        "n_trades": int(m["n_trades"]),
        "win_rate_pct": round(m["win_rate_pct"], 1),
        "payoff_ratio": round(m["payoff_ratio"], 2),
        "avg_hold_days": round(m["avg_hold_days"], 1),
        "max_consec_loss": rk["max_consec_loss"],
        "total_costs": round(m["total_costs"], 1),
        "net_pnl": round(m["net_pnl"], 1),
        "cost_1.5x_pct": round(stress.metrics["cum_ret_pct"], 2) if stress else None,
        "ex_top_sym_pct": round(m["net_ex_top_sym_pct"], 2),
        "annual_pct": rk["annual_pct"],
    }


def run_ab_study(save: bool = True) -> dict:
    rows: List[dict] = []
    equity_curves: Dict[str, dict] = {}

    for market in ("KR", "US"):
        panel = load_market_panel(market)
        features, aux = build_features(panel)
        ma20 = aux["ma20"]

        # Fit models cleanly (same purged 9-fold walk-forward)
        raw_preds, _ = fit_walk_forward_lgbm(panel, features, horizon=20, train_symbol_mask=None)
        ex_preds, _ = fit_walk_forward_excess_lgbm(panel, features, horizon=20, train_symbol_mask=None)

        six = build_six_trader_daily_scores(panel, features, aux, use_regime=True)
        my_s2 = score_rule_momentum(panel, aux, use_regime=True)
        my_m2 = score_hybrid_rule_lgbm(my_s2, raw_preds, min_pred=0.0)
        syn = build_synergy_scores(panel, features, aux, ex_preds)
        hv_mask = build_high_vol_leader_mask(aux)

        # Market's verified best active swing score for B1/B2/B3 & A2/A3
        best_swing_score = syn["SYN2_통합+초과수익LGBM"] if market == "KR" else my_m2
        best_swing_label = "B1_순수스윙_5종목(SYN2)" if market == "KR" else "B1_순수스윙_5종목(M2)"

        # Direction A high-volatility dynamic leader pools
        # A1: High-ATR + (Hong or S2), ranked by RS20/60 -> 2-slot 2~3d short swing
        a1_pool = hv_mask & ((np.isfinite(six["T4_홍인기(주도눌림)"]) & (six["T4_홍인기(주도눌림)"] > 0)) | (np.isfinite(my_s2) & (my_s2 > 0)))
        a1_score = np.where(a1_pool, 0.5 * aux["rs_60d_rank"] + 0.5 * aux["rs_20d_rank"], np.nan)

        # A2 & A3: High-ATR + Verified best score -> 2-slot (50%) and 1-slot (100% all-in) trailing swing
        a2_score = np.where(hv_mask & np.isfinite(best_swing_score) & (best_swing_score > 0), best_swing_score, np.nan)

        # A4: High-ATR + (Hong or KQ or S2) + Market-best AI -> 2-slot 3~5d short swing
        ai_filter = (ex_preds > 0.0) if market == "KR" else (raw_preds > 0.0)
        ai_rank = _cross_sectional_rank(ex_preds if market == "KR" else raw_preds)
        a4_pool = (
            hv_mask
            & (
                (np.isfinite(six["T4_홍인기(주도눌림)"]) & (six["T4_홍인기(주도눌림)"] > 0))
                | (np.isfinite(six["T6_김민겸형(다팩터)"]) & (six["T6_김민겸형(다팩터)"] > 0))
                | (np.isfinite(my_s2) & (my_s2 > 0))
            )
            & np.isfinite(ai_rank)
            & ai_filter
        )
        a4_score = np.where(a4_pool, ai_rank, np.nan)

        for period_key, (p_start, p_end) in EVAL_PERIODS.items():
            # B0: Benchmark Buy & Hold
            bh = benchmark_buy_and_hold(panel, p_start, p_end, cost_mult=1.0)
            bh_s = benchmark_buy_and_hold(panel, p_start, p_end, cost_mult=1.5)
            rows.append(_pack("B_기준", period_key, bh, bh_s))

            # Direction A runs
            a_configs = [
                ("A1_고변동_단기3일_2종목집중", a1_score, POL_A_SHORT_2SLOT),
                ("A4_고변동_AI단기5일_2종목", a4_score, POL_A_SHORT5D_2SLOT),
                ("A2_고변동_스윙_2종목집중(50%)", a2_score, POL_A_SWING_2SLOT),
                ("A3_고변동_스윙_1종목올인(100%)", a2_score, POL_A_SWING_1SLOT),
            ]
            for name, sc, pol in a_configs:
                r = run_backtest(panel, sc, ma20, pol, p_start, p_end, name, cost_mult=1.0)
                rs = run_backtest(panel, sc, ma20, pol, p_start, p_end, name, cost_mult=1.5)
                rows.append(_pack("A_고회전집중", period_key, r, rs))
                if period_key == "full_4.5y":
                    equity_curves.setdefault(market, {})[name] = {
                        "dates": r.dates,
                        "equity": [round(float(x), 2) for x in r.equity],
                    }

            # Direction B runs
            b1 = run_backtest(panel, best_swing_score, ma20, POLICY_SWING_TRAIL, p_start, p_end, best_swing_label, cost_mult=1.0)
            b1_s = run_backtest(panel, best_swing_score, ma20, POLICY_SWING_TRAIL, p_start, p_end, best_swing_label, cost_mult=1.5)
            rows.append(_pack("B_안정복리", period_key, b1, b1_s))

            b2 = combine_core_satellite(bh, b1, 0.60, "B2_핵심위성(지수60+스윙40)", cost_mult=1.0)
            b2_s = combine_core_satellite(bh_s, b1_s, 0.60, "B2_핵심위성(지수60+스윙40)", cost_mult=1.5)
            rows.append(_pack("B_안정복리", period_key, b2, b2_s))

            tb = run_trend_filtered_benchmark(panel, p_start, p_end, cost_mult=1.0)
            tb_s = run_trend_filtered_benchmark(panel, p_start, p_end, cost_mult=1.5)
            b3 = combine_core_satellite(tb, b1, 0.50, "B3_방어핵심위성(추세지수50+스윙50)", cost_mult=1.0)
            b3_s = combine_core_satellite(tb_s, b1_s, 0.50, "B3_방어핵심위성(추세지수50+스윙50)", cost_mult=1.5)
            rows.append(_pack("B_안정복리", period_key, b3, b3_s))

            b4 = run_low_turnover_monthly_quality_mom(panel, features, aux, p_start, p_end, cost_mult=1.0)
            b4_s = run_low_turnover_monthly_quality_mom(panel, features, aux, p_start, p_end, cost_mult=1.5)
            rows.append(_pack("B_안정복리", period_key, b4, b4_s))

            if period_key == "full_4.5y":
                equity_curves[market][bh.strategy] = {"dates": bh.dates, "equity": [round(float(x), 2) for x in bh.equity]}
                for br in (b1, b2, b3, b4):
                    equity_curves[market][br.strategy] = {"dates": br.dates, "equity": [round(float(x), 2) for x in br.equity]}

    payload = {"rows": rows, "equity_curves": equity_curves}
    if save:
        AB_STUDY_DIR.mkdir(parents=True, exist_ok=True)
        AB_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        (AB_STUDY_DIR / "ab.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        csv_fields = [
            "market", "direction", "period", "strategy", "cum_ret_pct", "cagr_pct", "sharpe",
            "calmar", "mdd_pct", "worst_month_pct", "worst_year_pct", "n_trades", "win_rate_pct",
            "payoff_ratio", "avg_hold_days", "max_consec_loss", "total_costs", "net_pnl",
            "cost_1.5x_pct", "ex_top_sym_pct",
        ]
        for out_csv in (AB_STUDY_DIR / "ab.csv", AB_REPORT_DIR / "ab.csv"):
            with out_csv.open("w", newline="", encoding="utf-8-sig") as fh:
                w = csv.DictWriter(fh, fieldnames=csv_fields, extrasaction="ignore")
                w.writeheader()
                w.writerows(rows)
    return payload


if __name__ == "__main__":
    data = run_ab_study(save=True)
    for period in ("full_4.5y", "recent_3y"):
        print(f"\n=== DIRECTION A vs B | {period} ===")
        print(f"{'Mkt':3s} {'Dir':10s} {'Strategy':30s} {'CumRet%':>8s} {'CAGR%':>7s} {'Shrp':>5s} {'Calm':>5s} {'MDD%':>6s} {'WstMo':>7s} {'Trds':>5s} {'ConL':>4s} {'C1.5x':>8s}")
        for r in data["rows"]:
            if r["period"] == period:
                c15 = f"{r['cost_1.5x_pct']:+.1f}%" if r["cost_1.5x_pct"] is not None else "n/a"
                print(
                    f"{r['market']:3s} {r['direction']:10s} {r['strategy']:30s} {r['cum_ret_pct']:+7.2f}% "
                    f"{r['cagr_pct']:+6.2f}% {r['sharpe']:5.2f} {r['calmar']:5.2f} {r['mdd_pct']:5.1f}% "
                    f"{r['worst_month_pct']:+6.1f}% {r['n_trades']:5d} {r['max_consec_loss']:4d} {c15:>8s}"
                )
