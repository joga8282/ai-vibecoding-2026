"""Run the 215-symbol 5.5-year daily swing baseline & 2D LightGBM study."""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Dict, List

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from data import MARKET_CONFIG, REPORT_DIR, STUDY_DIR, MarketPanel, load_market_panel  # noqa: E402
from engine import BacktestResult, benchmark_buy_and_hold, run_backtest  # noqa: E402
from features import build_features  # noqa: E402
from strategies import (  # noqa: E402
    EVAL_PERIODS,
    POLICY_FIXED_TP,
    POLICY_SWING_TRAIL,
    fit_walk_forward_lgbm,
    score_hybrid_rule_lgbm,
    score_lgbm_standalone,
    score_rule_momentum,
    score_rule_pullback,
)


def _annual_returns(res: BacktestResult) -> Dict[str, float]:
    """Compute calendar-year equity return % from daily equity curve."""
    cfg = MARKET_CONFIG[res.market]
    init_eq = float(cfg["initial_cash"])
    by_year: Dict[str, List[int]] = {}
    for i, d in enumerate(res.dates):
        by_year.setdefault(d[:4], []).append(i)
    out: Dict[str, float] = {}
    prev_end = init_eq
    for yr in sorted(by_year):
        idxs = by_year[yr]
        end_eq = float(res.equity[idxs[-1]])
        out[yr] = (end_eq / prev_end - 1.0) * 100.0 if prev_end > 0 else 0.0
        prev_end = end_eq
    return out


def _result_row(
    res: BacktestResult,
    period_key: str,
    scope: str,
    stress_res: BacktestResult | None,
) -> dict:
    m = res.metrics
    ann = _annual_returns(res)
    return {
        "market": res.market,
        "scope": scope,
        "period": period_key,
        "start_date": res.start_date,
        "end_date": res.end_date,
        "strategy": res.strategy,
        "cum_ret_pct": round(m["cum_ret_pct"], 3),
        "cagr_pct": round(m["cagr_pct"], 3),
        "sharpe": round(m["sharpe"], 3),
        "mdd_pct": round(m["mdd_pct"], 3),
        "n_trades": int(m["n_trades"]),
        "win_rate_pct": round(m["win_rate_pct"], 2),
        "avg_ret_pct": round(m["avg_ret_pct"], 3),
        "avg_win_pct": round(m["avg_win_pct"], 3),
        "avg_loss_pct": round(m["avg_loss_pct"], 3),
        "payoff_ratio": round(m["payoff_ratio"], 3),
        "profit_factor": round(m["profit_factor"], 3),
        "avg_hold_days": round(m["avg_hold_days"], 2),
        "exposure_pct": round(m["exposure_pct"], 2),
        "gross_pnl": round(m["gross_pnl"], 2),
        "total_costs": round(m["total_costs"], 2),
        "net_pnl": round(m["net_pnl"], 2),
        "cost_1.5x_cum_ret_pct": round(stress_res.metrics["cum_ret_pct"], 3) if stress_res else None,
        "ex_top_trade_pct": round(m["net_ex_top_trade_pct"], 3),
        "ex_top_sym_pct": round(m["net_ex_top_sym_pct"], 3),
        "annual_pct": {k: round(v, 2) for k, v in ann.items()},
    }


def run_study(save: bool = True) -> dict:
    summary_rows: List[dict] = []
    all_folds: Dict[str, dict] = {}
    equity_series: Dict[str, dict] = {}
    trade_dump: List[dict] = []

    for market in ("KR", "US"):
        panel: MarketPanel = load_market_panel(market)
        features, aux = build_features(panel)
        ma20 = aux["ma20"]

        # 1) Full-universe walk-forward LightGBM (all symbols in past training, strict time purge)
        preds_all, folds_all = fit_walk_forward_lgbm(panel, features, horizon=20, train_symbol_mask=None)
        # 2) Strict out-of-symbol LightGBM (trained ONLY on baskets 0..13, evaluated on unseen baskets 14..17)
        preds_seen, folds_seen = fit_walk_forward_lgbm(panel, features, horizon=20, train_symbol_mask=panel.seen_mask)
        all_folds[market] = {"all_symbols": folds_all, "unseen_holdout_train": folds_seen}

        # Pre-declared strategy score matrices
        s_mom_noreg = score_rule_momentum(panel, aux, use_regime=False)
        s_mom_reg = score_rule_momentum(panel, aux, use_regime=True)
        s_pb_reg = score_rule_pullback(panel, aux, use_regime=True)
        s_lgb_all = score_lgbm_standalone(preds_all, aux, min_pred=0.005, use_regime=True)
        s_hyb_all = score_hybrid_rule_lgbm(s_mom_reg, preds_all, min_pred=0.0)

        s_lgb_unseen = score_lgbm_standalone(preds_seen, aux, min_pred=0.005, use_regime=True)
        s_hyb_unseen = score_hybrid_rule_lgbm(s_mom_reg, preds_seen, min_pred=0.0)
        unseen_mask = ~panel.seen_mask

        configs_all = [
            ("S0_FixedTP5_SL3", s_mom_noreg, POLICY_FIXED_TP),
            ("S1_RS_Trail_NoRegime", s_mom_noreg, POLICY_SWING_TRAIL),
            ("S2_RS_Trail_Regime", s_mom_reg, POLICY_SWING_TRAIL),
            ("S3_Pullback_Regime", s_pb_reg, POLICY_SWING_TRAIL),
            ("M1_LGBM2D_Regime", s_lgb_all, POLICY_SWING_TRAIL),
            ("M2_Hybrid_RS_LGBM2D", s_hyb_all, POLICY_SWING_TRAIL),
        ]

        configs_unseen = [
            ("S2_RS_Trail_Regime", s_mom_reg, POLICY_SWING_TRAIL),
            ("M1_LGBM2D_Regime", s_lgb_unseen, POLICY_SWING_TRAIL),
            ("M2_Hybrid_RS_LGBM2D", s_hyb_unseen, POLICY_SWING_TRAIL),
        ]

        for period_key, (p_start, p_end) in EVAL_PERIODS.items():
            bh = benchmark_buy_and_hold(panel, p_start, p_end, cost_mult=1.0)
            bh_stress = benchmark_buy_and_hold(panel, p_start, p_end, cost_mult=1.5)
            summary_rows.append(_result_row(bh, period_key, "all_universe", bh_stress))
            if period_key == "full_4.5y":
                equity_series.setdefault(market, {})[bh.strategy] = {
                    "dates": bh.dates,
                    "equity": [round(float(x), 2) for x in bh.equity],
                }

            for name, sc, pol in configs_all:
                res = run_backtest(panel, sc, ma20, pol, p_start, p_end, name, cost_mult=1.0)
                stress = run_backtest(panel, sc, ma20, pol, p_start, p_end, name, cost_mult=1.5)
                summary_rows.append(_result_row(res, period_key, "all_universe", stress))
                if period_key == "full_4.5y":
                    equity_series[market][name] = {
                        "dates": res.dates,
                        "equity": [round(float(x), 2) for x in res.equity],
                    }
                    for tr in res.trades:
                        trade_dump.append(
                            {
                                "market": market,
                                "scope": "all_universe",
                                "strategy": name,
                                "symbol": tr.symbol,
                                "entry_date": tr.entry_date,
                                "exit_date": tr.exit_date,
                                "entry_price": round(tr.entry_price, 4),
                                "exit_price": round(tr.exit_price, 4),
                                "shares": tr.shares,
                                "hold_days": tr.hold_days,
                                "gross_pnl": round(tr.gross_pnl, 2),
                                "costs": round(tr.costs, 2),
                                "net_pnl": round(tr.net_pnl, 2),
                                "net_ret_pct": round(tr.net_ret_pct, 3),
                                "exit_reason": tr.exit_reason,
                            }
                        )

            # Out-of-symbol holdout check (24 unseen symbols per market)
            for name, sc, pol in configs_unseen:
                res = run_backtest(
                    panel, sc, ma20, pol, p_start, p_end, name, cost_mult=1.0, allowed_symbols=unseen_mask
                )
                stress = run_backtest(
                    panel, sc, ma20, pol, p_start, p_end, name, cost_mult=1.5, allowed_symbols=unseen_mask
                )
                summary_rows.append(_result_row(res, period_key, "unseen_24_symbols", stress))

    payload = {
        "summary": summary_rows,
        "folds": all_folds,
        "equity_series": equity_series,
    }

    if save:
        STUDY_DIR.mkdir(parents=True, exist_ok=True)
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        (STUDY_DIR / "results.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        # Write summary CSV
        csv_fields = [
            "market", "scope", "period", "start_date", "end_date", "strategy",
            "cum_ret_pct", "cagr_pct", "sharpe", "mdd_pct", "n_trades", "win_rate_pct",
            "avg_ret_pct", "avg_win_pct", "avg_loss_pct", "payoff_ratio", "profit_factor",
            "avg_hold_days", "exposure_pct", "gross_pnl", "total_costs", "net_pnl",
            "cost_1.5x_cum_ret_pct", "ex_top_trade_pct", "ex_top_sym_pct",
        ]
        for out_csv in (STUDY_DIR / "summary.csv", REPORT_DIR / "summary.csv"):
            with out_csv.open("w", newline="", encoding="utf-8-sig") as fh:
                writer = csv.DictWriter(fh, fieldnames=csv_fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(summary_rows)

        # Write trades CSV to study folder
        if trade_dump:
            t_fields = list(trade_dump[0].keys())
            with (STUDY_DIR / "trades_full_4.5y.csv").open("w", newline="", encoding="utf-8-sig") as fh:
                writer = csv.DictWriter(fh, fieldnames=t_fields)
                writer.writeheader()
                writer.writerows(trade_dump)

    return payload


if __name__ == "__main__":
    data = run_study(save=True)
    for period in ("recent_3y", "full_4.5y"):
        print(f"\n=== {period} (all_universe) ===")
        print(f"{'Mkt':3s} {'Strategy':22s} {'CumRet%':>8s} {'CAGR%':>7s} {'Sharpe':>6s} {'MDD%':>6s} {'Trades':>6s} {'Win%':>6s} {'Payoff':>6s} {'Cost1.5x':>9s} {'ExTopSym':>9s}")
        for r in data["summary"]:
            if r["period"] == period and r["scope"] == "all_universe":
                c15 = f"{r['cost_1.5x_cum_ret_pct']:+.1f}%" if r["cost_1.5x_cum_ret_pct"] is not None else "n/a"
                print(
                    f"{r['market']:3s} {r['strategy']:22s} {r['cum_ret_pct']:+7.2f}% {r['cagr_pct']:+6.2f}% "
                    f"{r['sharpe']:6.2f} {r['mdd_pct']:5.1f}% {r['n_trades']:6d} {r['win_rate_pct']:5.1f}% "
                    f"{r['payoff_ratio']:6.2f} {c15:>9s} {r['ex_top_sym_pct']:+8.2f}%"
                )
    print("\n=== recent_3y (unseen_24_symbols) ===")
    for r in data["summary"]:
        if r["period"] == "recent_3y" and r["scope"] == "unseen_24_symbols":
            print(
                f"{r['market']:3s} {r['strategy']:22s} {r['cum_ret_pct']:+7.2f}% {r['cagr_pct']:+6.2f}% "
                f"Sharpe={r['sharpe']:.2f} MDD={r['mdd_pct']:.1f}% Trades={r['n_trades']} "
                f"Cost1.5x={r['cost_1.5x_cum_ret_pct']:+.2f}%"
            )
