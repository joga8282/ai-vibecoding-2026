"""Run Axis A (real 1m 6-trader signals x 3 horizons) & Axis B (215-symbol 5.5y daily 6+2 styles x 3 horizons)."""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Dict, List

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
JEV_SIX_DIR = ROOT_DIR / "scripts" / "jev_six"
if str(JEV_SIX_DIR) not in sys.path:
    sys.path.insert(0, str(JEV_SIX_DIR))

try:
    from universe6 import BASKETS  # noqa: E402
except ImportError:
    BASKETS = {}

from data import MARKET_CONFIG, MarketPanel, load_market_panel  # noqa: E402
from engine import BacktestResult, ExitPolicy, benchmark_buy_and_hold, run_backtest  # noqa: E402
from features import build_features  # noqa: E402
from strategies import (  # noqa: E402
    EVAL_PERIODS,
    compute_regime_mask,
    fit_walk_forward_lgbm,
    score_hybrid_rule_lgbm,
    score_rule_momentum,
)
from traders6 import (  # noqa: E402
    POLICY_MEDIUM_1_3W,
    POLICY_SHORT_2_3D,
    build_six_trader_daily_scores,
    load_real_intraday_entry_prices,
    run_intraday_open_to_close,
    simulate_real_intraday_signals_multi_horizon,
)

COMPARE_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-compare-v1"
COMPARE_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-compare"


def _row(axis: str, period: str, horizon: str, res: BacktestResult, stress: BacktestResult | None, note: str = "") -> dict:
    m = res.metrics
    return {
        "axis": axis,
        "market": res.market,
        "period": period,
        "horizon": horizon,
        "strategy": res.strategy,
        "cum_ret_pct": round(m["cum_ret_pct"], 2),
        "cagr_pct": round(m["cagr_pct"], 2),
        "sharpe": round(m["sharpe"], 2),
        "mdd_pct": round(m["mdd_pct"], 1),
        "n_trades": int(m["n_trades"]),
        "win_rate_pct": round(m["win_rate_pct"], 1),
        "payoff_ratio": round(m["payoff_ratio"], 2),
        "avg_hold_days": round(m["avg_hold_days"], 1),
        "gross_pnl": round(m["gross_pnl"], 1),
        "total_costs": round(m["total_costs"], 1),
        "net_pnl": round(m["net_pnl"], 1),
        "cost_1.5x_pct": round(stress.metrics["cum_ret_pct"], 2) if stress else None,
        "ex_top_sym_pct": round(m["net_ex_top_sym_pct"], 2),
        "note": note,
    }


def run_comparison(save: bool = True) -> dict:
    rows: List[dict] = []
    orig_intraday_ref: List[dict] = []

    for market in ("KR", "US"):
        panel: MarketPanel = load_market_panel(market)
        features, aux = build_features(panel)
        ma20 = aux["ma20"]
        regime = compute_regime_mask(aux)

        # Walk-forward 2D LightGBM (same purged 9-fold model)
        preds_all, _ = fit_walk_forward_lgbm(panel, features, horizon=20, train_symbol_mask=None)
        my_s2 = score_rule_momentum(panel, aux, use_regime=True)
        my_m2 = score_hybrid_rule_lgbm(my_s2, preds_all, min_pred=0.0)
        six_scores = build_six_trader_daily_scores(panel, features, aux, use_regime=True)

        # ==========================================================
        # AXIS A: Real 1-minute signals of the 6 traders (Core 12 symbols, 1y: 2025-12-19 ~ 2026-12-18)
        # ==========================================================
        core_syms = list(BASKETS[market][0])
        core_mask = np.array([s in core_syms for s in panel.symbols], dtype=bool)
        a_start, a_end = "2025-12-19", "2026-12-18"

        bh_a = benchmark_buy_and_hold(panel, a_start, a_end, cost_mult=1.0)
        rows.append(_row("A_real_1m_12sym", "1y_2026", "benchmark", bh_a, None, "지수 단순보유"))

        real_sigs = load_real_intraday_entry_prices(market, core_syms, a_start, a_end)
        pol_a_short = ExitPolicy(
            name="a_short_3d", stop_loss_pct=0.04, trailing_stop_pct=0.04, trailing_activate_pct=0.02, max_hold_days=3, max_positions=3
        )
        pol_a_med = ExitPolicy(
            name="a_med_trail", stop_loss_pct=0.07, trailing_stop_pct=0.10, trailing_activate_pct=0.05, exit_below_ma20_after_days=10, max_hold_days=60, max_positions=3
        )
        pol_a_day = ExitPolicy(name="a_same_day", stop_loss_pct=0.04, trailing_stop_pct=None, max_hold_days=0, max_positions=3)

        for strat_name in ("래리", "VWAP B", "마하세븐", "홍인기", "오닐", "김민겸형"):
            sigs = real_sigs.get(strat_name, [])
            # Record original intraday (+1.5%/-1% rule) aggregate from opportunities.csv for reference
            init_cash = MARKET_CONFIG[market]["initial_cash"]
            orig_net = sum(s["orig_net"] for s in sigs)
            orig_cost = sum(s["orig_costs"] for s in sigs)
            orig_intraday_ref.append(
                {
                    "market": market,
                    "strategy": strat_name,
                    "signals": len(sigs),
                    "orig_gross": round(orig_net + orig_cost, 1),
                    "orig_costs": round(orig_cost, 1),
                    "orig_net": round(orig_net, 1),
                    "orig_cum_pct_vs_init": round(orig_net / init_cash * 100.0, 2),
                }
            )
            # H0: Same-day close (using real 1m entry)
            r0 = simulate_real_intraday_signals_multi_horizon(
                panel, sigs, ma20, None, pol_a_day, a_start, a_end, strat_name, "same_day_close", cost_mult=1.0
            )
            r0s = simulate_real_intraday_signals_multi_horizon(
                panel, sigs, ma20, None, pol_a_day, a_start, a_end, strat_name, "same_day_close", cost_mult=1.5
            )
            rows.append(_row("A_real_1m_12sym", "1y_2026", "H0_당일종가", r0, r0s, "실제1분봉진입→당일종가"))

            # H1: 2~3 day short swing (real 1m entry)
            r1 = simulate_real_intraday_signals_multi_horizon(
                panel, sigs, ma20, None, pol_a_short, a_start, a_end, strat_name, "short_3d", cost_mult=1.0
            )
            r1s = simulate_real_intraday_signals_multi_horizon(
                panel, sigs, ma20, None, pol_a_short, a_start, a_end, strat_name, "short_3d", cost_mult=1.5
            )
            rows.append(_row("A_real_1m_12sym", "1y_2026", "H1_단기2~3일", r1, r1s, "실제1분봉진입→최대3일"))

            # H2: 1~3 week medium swing (real 1m entry, no regime vs with regime)
            r2 = simulate_real_intraday_signals_multi_horizon(
                panel, sigs, ma20, None, pol_a_med, a_start, a_end, strat_name, "medium_trail", cost_mult=1.0
            )
            r2s = simulate_real_intraday_signals_multi_horizon(
                panel, sigs, ma20, None, pol_a_med, a_start, a_end, strat_name, "medium_trail", cost_mult=1.5
            )
            rows.append(_row("A_real_1m_12sym", "1y_2026", "H2_중기트레일링", r2, r2s, "실제1분봉진입→트레일링"))

            r2r = simulate_real_intraday_signals_multi_horizon(
                panel, sigs, ma20, regime, pol_a_med, a_start, a_end, strat_name, "medium_trail", cost_mult=1.0
            )
            r2rs = simulate_real_intraday_signals_multi_horizon(
                panel, sigs, ma20, regime, pol_a_med, a_start, a_end, strat_name, "medium_trail", cost_mult=1.5
            )
            rows.append(_row("A_real_1m_12sym", "1y_2026", "H2R_중기+국면필터", r2r, r2rs, "실제1분봉진입+국면+트레일링"))

        # Compare My S2 and My M2 on the EXACT same 12 core symbols & 1y window!
        for my_name, my_sc in (("My_S2_RS규칙", my_s2), ("My_M2_하이브리드AI", my_m2)):
            r = run_backtest(panel, my_sc, ma20, pol_a_med, a_start, a_end, my_name, cost_mult=1.0, allowed_symbols=core_mask)
            rs = run_backtest(panel, my_sc, ma20, pol_a_med, a_start, a_end, my_name, cost_mult=1.5, allowed_symbols=core_mask)
            rows.append(_row("A_real_1m_12sym", "1y_2026", "H2R_중기+국면필터", r, rs, "동일12종목·일봉신호"))

        # ==========================================================
        # AXIS B: 215-Symbol Daily Backtest (recent 3y & full 4.5y) — 6 Trader Styles + My 2 Styles x 3 Horizons
        # ==========================================================
        all_styles = list(six_scores.items()) + [
            ("My_S2_RS규칙", my_s2),
            ("My_M2_하이브리드AI", my_m2),
        ]
        for period_key, (p_start, p_end) in EVAL_PERIODS.items():
            bh = benchmark_buy_and_hold(panel, p_start, p_end, cost_mult=1.0)
            bh_s = benchmark_buy_and_hold(panel, p_start, p_end, cost_mult=1.5)
            rows.append(_row("B_daily_215sym", period_key, "benchmark", bh, bh_s, "지수 단순보유"))

            for name, sc in all_styles:
                # H0: Same-day (0-day) — Larry uses native intraday breakout open+0.5*range->close
                is_larry = name.startswith("T1_")
                r0 = run_intraday_open_to_close(
                    panel, sc, p_start, p_end, name, cost_mult=1.0, max_positions=5,
                    larry_native_breakout=is_larry, regime_mask=regime,
                )
                r0s = run_intraday_open_to_close(
                    panel, sc, p_start, p_end, name, cost_mult=1.5, max_positions=5,
                    larry_native_breakout=is_larry, regime_mask=regime,
                )
                rows.append(_row("B_daily_215sym", period_key, "H0_당일(0일)", r0, r0s, "원형돌파→종가" if is_larry else "익일시가→종가"))

                # H1: 2~3 day short swing
                r1 = run_backtest(panel, sc, ma20, POLICY_SHORT_2_3D, p_start, p_end, name, cost_mult=1.0)
                r1s = run_backtest(panel, sc, ma20, POLICY_SHORT_2_3D, p_start, p_end, name, cost_mult=1.5)
                rows.append(_row("B_daily_215sym", period_key, "H1_단기2~3일", r1, r1s, "SL-4%/Trail-4%/최대3일"))

                # H2: 1~3 week medium swing
                r2 = run_backtest(panel, sc, ma20, POLICY_MEDIUM_1_3W, p_start, p_end, name, cost_mult=1.0)
                r2s = run_backtest(panel, sc, ma20, POLICY_MEDIUM_1_3W, p_start, p_end, name, cost_mult=1.5)
                rows.append(_row("B_daily_215sym", period_key, "H2_중기1~3주", r2, r2s, "SL-7%/Trail-10%/20일선"))

    payload = {"rows": rows, "orig_intraday_ref": orig_intraday_ref}
    if save:
        COMPARE_STUDY_DIR.mkdir(parents=True, exist_ok=True)
        COMPARE_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        (COMPARE_STUDY_DIR / "compare.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        fields = list(rows[0].keys())
        for out_csv in (COMPARE_STUDY_DIR / "compare.csv", COMPARE_REPORT_DIR / "compare.csv"):
            with out_csv.open("w", newline="", encoding="utf-8-sig") as fh:
                w = csv.DictWriter(fh, fieldnames=fields)
                w.writeheader()
                w.writerows(rows)
    return payload


if __name__ == "__main__":
    data = run_comparison(save=True)
    print("\n=== AXIS A: REAL 1-MIN 6-TRADER SIGNALS x 3 HORIZONS (Core 12 sym, 2025-12-19 ~ 2026-12-18) ===")
    for m in ("KR", "US"):
        print(f"\n--- {m} (Axis A · 1년 연속 실제 1분봉 진입) ---")
        print(f"{'Strategy':18s} {'Horizon':16s} {'CumRet%':>8s} {'Sharpe':>6s} {'MDD%':>6s} {'Trades':>6s} {'Win%':>6s} {'Payoff':>6s} {'Hold':>5s} {'Cost1.5x':>9s}")
        for r in data["rows"]:
            if r["axis"] == "A_real_1m_12sym" and r["market"] == m:
                c15 = f"{r['cost_1.5x_pct']:+.1f}%" if r["cost_1.5x_pct"] is not None else "n/a"
                print(
                    f"{r['strategy']:18s} {r['horizon']:16s} {r['cum_ret_pct']:+7.2f}% {r['sharpe']:6.2f} "
                    f"{r['mdd_pct']:5.1f}% {r['n_trades']:6d} {r['win_rate_pct']:5.1f}% {r['payoff_ratio']:6.2f} "
                    f"{r['avg_hold_days']:4.1f}d {c15:>9s}"
                )

    print("\n=== AXIS B: 215-SYMBOL DAILY (recent_3y: 2023-12-19 ~ 2026-12-18) ===")
    for m in ("KR", "US"):
        print(f"\n--- {m} (Axis B · 최근 3년 215종목) ---")
        print(f"{'Strategy':20s} {'Horizon':12s} {'CumRet%':>8s} {'CAGR%':>7s} {'Sharpe':>6s} {'MDD%':>6s} {'Trades':>6s} {'Win%':>6s} {'Payoff':>6s} {'Hold':>5s} {'Cost1.5x':>9s} {'ExTopSym':>9s}")
        for r in data["rows"]:
            if r["axis"] == "B_daily_215sym" and r["period"] == "recent_3y" and r["market"] == m:
                c15 = f"{r['cost_1.5x_pct']:+.1f}%" if r["cost_1.5x_pct"] is not None else "n/a"
                print(
                    f"{r['strategy']:20s} {r['horizon']:12s} {r['cum_ret_pct']:+7.2f}% {r['cagr_pct']:+6.2f}% "
                    f"{r['sharpe']:6.2f} {r['mdd_pct']:5.1f}% {r['n_trades']:6d} {r['win_rate_pct']:5.1f}% "
                    f"{r['payoff_ratio']:6.2f} {r['avg_hold_days']:4.1f}d {c15:>9s} {r['ex_top_sym_pct']:+8.1f}%"
                )
