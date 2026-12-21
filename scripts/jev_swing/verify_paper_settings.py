"""Final pre-launch backtest audit using the EXACT `paper_swing.BOOK_SPECS` settings.

Produces:
  1. Full 4.5y, Recent 3y, Recent 1y, and Year-by-Year (2022H2~2026) metrics for all 6 PAPER books
     + US_TH2 theme-laggard reference + KOSPI0/SPY Buy&Hold benchmarks.
  2. Direct 1-year day-by-day dry-run of `paper_swing.step_book_one_day` across all 6 books
     to verify execution parity, cost accounting, blend sync, and core-satellite behavior
     before tomorrow's (2026-12-21) real market PAPER launch.
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from ab_compare import build_high_vol_leader_mask, combine_core_satellite  # noqa: E402
from bottom_study import build_causal_bottom_scores  # noqa: E402
from data import MARKET_CONFIG, MarketPanel, load_market_panel  # noqa: E402
from engine import BacktestResult, ExitPolicy, benchmark_buy_and_hold, run_backtest  # noqa: E402
from features import build_features  # noqa: E402
from paper_swing import BOOK_SPECS, _init_book_state, _sync_blend_books, step_book_one_day  # noqa: E402
from regime import classify_four_state_regime  # noqa: E402
from strategies import POLICY_SWING_TRAIL, fit_walk_forward_lgbm, score_hybrid_rule_lgbm, score_rule_momentum  # noqa: E402
from synergy import build_synergy_scores, fit_walk_forward_excess_lgbm  # noqa: E402
from theme_study import compute_theme_signals, load_themes  # noqa: E402

AUDIT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-final-check"
STUDY_OUT = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-final-check"

WINDOWS: List[Tuple[str, str, str]] = [
    ("full_4.5y", "2022-07-01", "2026-12-18"),
    ("recent_3y", "2023-12-19", "2026-12-18"),
    ("recent_1y", "2025-12-19", "2026-12-18"),
]

YEAR_WINDOWS: List[Tuple[str, str, str]] = [
    ("2022H2", "2022-07-01", "2022-12-31"),
    ("2023", "2023-01-01", "2023-12-31"),
    ("2024", "2024-01-01", "2024-12-31"),
    ("2025", "2025-01-01", "2025-12-31"),
    ("2026", "2026-01-01", "2026-12-18"),
]


def _pol_from_dict(d: dict) -> ExitPolicy:
    return ExitPolicy(
        name=d["name"],
        stop_loss_pct=float(d["stop_loss_pct"]),
        trailing_stop_pct=float(d["trailing_stop_pct"]) if d.get("trailing_stop_pct") is not None else None,
        trailing_activate_pct=float(d.get("trailing_activate_pct", 0.0)),
        max_hold_days=int(d["max_hold_days"]),
        exit_below_ma20_after_days=int(d["exit_below_ma20_after_days"]) if d.get("exit_below_ma20_after_days") is not None else None,
        max_positions=int(d["max_positions"]),
    )


def _compute_curve_metrics(dates: List[str], equity: np.ndarray) -> dict:
    eq = np.asarray(equity, dtype=np.float64)
    cum = float(eq[-1] / eq[0] - 1.0) * 100.0 if len(eq) >= 2 and eq[0] > 0 else 0.0
    peak = np.maximum.accumulate(eq)
    dd = np.where(peak > 0, (peak - eq) / peak, 0.0)
    mdd = float(np.max(dd)) * 100.0 if len(dd) else 0.0
    rets = np.diff(eq) / np.where(eq[:-1] > 0, eq[:-1], 1.0)
    sharpe = float(np.mean(rets) / np.std(rets, ddof=1) * np.sqrt(252.0)) if len(rets) > 2 and np.std(rets, ddof=1) > 1e-12 else 0.0
    years = max(len(eq) / 252.0, 1.0 / 252.0)
    cagr = ((eq[-1] / eq[0]) ** (1.0 / years) - 1.0) * 100.0 if eq[0] > 0 and eq[-1] > 0 else -100.0
    return {
        "cum_ret_pct": round(cum, 2),
        "cagr_pct": round(cagr, 2),
        "sharpe": round(sharpe, 2),
        "mdd_pct": round(mdd, 1),
    }


def _pack(market: str, period: str, book_name: str, style: str, res: BacktestResult, stress: BacktestResult | None, init_cash: float) -> dict:
    m = res.metrics
    end_eq = float(res.equity[-1]) if len(res.equity) else init_cash
    return {
        "market": market,
        "period": period,
        "book": book_name,
        "style": style,
        "initial_cash": init_cash,
        "end_equity": round(end_eq, 0 if market == "KR" else 2),
        "cum_ret_pct": round(m["cum_ret_pct"], 2),
        "cagr_pct": round(m["cagr_pct"], 2),
        "sharpe": round(m["sharpe"], 2),
        "mdd_pct": round(m["mdd_pct"], 1),
        "n_trades": int(m["n_trades"]),
        "win_rate_pct": round(m["win_rate_pct"], 1),
        "payoff_ratio": round(m["payoff_ratio"], 2),
        "avg_hold_days": round(m["avg_hold_days"], 1),
        "cost_1.5x_pct": round(stress.metrics["cum_ret_pct"], 2) if stress else None,
        "ex_top_sym_pct": round(m["net_ex_top_sym_pct"], 2),
    }


def _blend_two_results(r1: BacktestResult, r2: BacktestResult, w1: float, name: str, init_cash: float) -> BacktestResult:
    w2 = 1.0 - w1
    eq = init_cash * (w1 * (r1.equity / r1.equity[0]) + w2 * (r2.equity / r2.equity[0]))
    cm = _compute_curve_metrics(r1.dates, eq)
    all_trades = r1.trades + r2.trades
    wins = [t for t in all_trades if t.net_pnl > 0]
    losses = [t for t in all_trades if t.net_pnl <= 0]
    wr = (len(wins) / len(all_trades) * 100.0) if all_trades else 0.0
    avg_w = float(np.mean([t.net_ret_pct for t in wins])) if wins else 0.0
    avg_l = abs(float(np.mean([t.net_ret_pct for t in losses]))) if losses else 0.0
    payoff = (avg_w / avg_l) if avg_l > 1e-12 else 0.0
    avg_hold = float(np.mean([t.hold_days for t in all_trades])) if all_trades else 0.0
    metrics = {
        **cm,
        "n_trades": len(all_trades),
        "win_rate_pct": wr,
        "payoff_ratio": payoff,
        "avg_hold_days": avg_hold,
        "net_ex_top_sym_pct": round(w1 * r1.metrics["net_ex_top_sym_pct"] + w2 * r2.metrics["net_ex_top_sym_pct"], 2),
    }
    return BacktestResult(
        market=r1.market,
        strategy=name,
        start_date=r1.start_date,
        end_date=r1.end_date,
        cost_mult=r1.cost_mult,
        dates=r1.dates,
        equity=eq,
        cash=w1 * r1.cash + w2 * r2.cash,
        n_positions=r1.n_positions + r2.n_positions,
        trades=all_trades,
        metrics=metrics,
    )


def _dry_run_paper_engine_1y(
    panel: MarketPanel,
    ma20: np.ndarray,
    size_mult: np.ndarray,
    scores_by_book: Dict[str, np.ndarray],
    start_date: str,
    end_date: str,
) -> Dict[str, dict]:
    """Run the EXACT `paper_swing.step_book_one_day` loop over 1 year to verify zero engine bugs/drift."""
    idxs = [i for i, d in enumerate(panel.dates) if start_date <= d <= end_date]
    if len(idxs) < 2:
        return {}
    first_i = idxs[0]
    prev_i = max(0, first_i - 1)
    bench_sym = MARKET_CONFIG[panel.market]["benchmark"]

    state = {"books": {}}
    for bname, spec in BOOK_SPECS.items():
        if spec["market"] != panel.market:
            continue
        state["books"][bname] = _init_book_state(bname, spec, panel.dates[prev_i])

    def _cands_at(day_i: int, score_mat: np.ndarray) -> List[dict]:
        if size_mult[day_i] <= 0.0:
            return []
        row = score_mat[day_i]
        out = []
        for j in range(panel.n_symbols):
            sc = row[j]
            if np.isfinite(sc) and sc > 0.0:
                out.append({"symbol": panel.symbols[j], "name": panel.symbols[j], "score": float(sc), "_idx": j})
        out.sort(key=lambda x: (-x["score"], x["_idx"]))
        return out

    # Seed pending buys from day before window starts
    for bname, book in state["books"].items():
        if book["kind"] != "blend" and bname in scores_by_book:
            book["pending_buys"] = _cands_at(prev_i, scores_by_book[bname])

    for day_i in idxs:
        d_str = panel.dates[day_i]
        prev_mult = float(size_mult[day_i - 1]) if day_i > 0 else 1.0
        bars_today: Dict[str, dict] = {
            bench_sym: {
                "open": float(panel.bench_open[day_i]),
                "high": float(panel.bench_high[day_i]),
                "low": float(panel.bench_low[day_i]),
                "close": float(panel.bench_close[day_i]),
                "volume": float(panel.bench_volume[day_i]) if np.isfinite(panel.bench_volume[day_i]) and panel.bench_volume[day_i] > 0 else 1_000_000.0,
                "ma20": None,
            }
        }
        for j, sym in enumerate(panel.symbols):
            bars_today[sym] = {
                "open": float(panel.open[day_i, j]),
                "high": float(panel.high[day_i, j]),
                "low": float(panel.low[day_i, j]),
                "close": float(panel.close[day_i, j]),
                "volume": float(panel.volume[day_i, j]),
                "ma20": float(ma20[day_i, j]) if np.isfinite(ma20[day_i, j]) else None,
            }
        for bname, book in state["books"].items():
            if book["kind"] == "blend":
                continue
            next_cands = _cands_at(day_i, scores_by_book[bname])
            step_book_one_day(book, d_str, bars_today, next_cands, entry_size_mult=prev_mult)
        _sync_blend_books(state)

    summary = {}
    for bname, book in state["books"].items():
        eqs = np.array([h["equity"] for h in book["equity_history"]], dtype=np.float64)
        cm = _compute_curve_metrics([h["date"] for h in book["equity_history"]], eqs)
        summary[bname] = {
            "paper_engine_1y_ret_pct": cm["cum_ret_pct"],
            "paper_engine_1y_mdd_pct": cm["mdd_pct"],
            "paper_engine_1y_end_eq": book["equity"],
            "paper_engine_closed_trades": len(book["closed_trades"]),
            "paper_engine_open_pos": len(book["positions"]),
        }
    return summary


def run_final_audit() -> dict:
    period_rows: List[dict] = []
    yearly_rows: List[dict] = []
    parity_rows: Dict[str, dict] = {}

    for market in ("KR", "US"):
        panel = load_market_panel(market)
        features, aux = build_features(panel)
        ma20 = aux["ma20"]
        _, size_mult, _ = classify_four_state_regime(panel, aux)
        init_cash = float(MARKET_CONFIG[market]["initial_cash"])

        if market == "KR":
            ai_preds, _ = fit_walk_forward_excess_lgbm(panel, features, horizon=20)
            old_syn = build_synergy_scores(panel, features, aux, ai_preds)
            ref_syn = old_syn["SYN2_통합+초과수익LGBM"]
            hv = build_high_vol_leader_mask(aux)
            sc_a2 = np.where(hv & np.isfinite(ref_syn) & (ref_syn > 0), ref_syn, np.nan)
            bot = build_causal_bottom_scores(panel, features, aux, ai_preds)
            sc_bot5 = bot["BOT5_눌림탈출+2DLGBM"]

            pol_a2 = _pol_from_dict(BOOK_SPECS["KR_A2_고변동돌파스윙"]["policy"])
            pol_bot5 = _pol_from_dict(BOOK_SPECS["KR_BOT5_바닥탈출스윙"]["policy"])

            scores_map = {
                "KR_A2_고변동돌파스윙": sc_a2,
                "KR_BOT5_바닥탈출스윙": sc_bot5,
            }
            parity_rows.update(_dry_run_paper_engine_1y(panel, ma20, size_mult, scores_map, "2025-12-19", "2026-12-18"))

            for pname, s_d, e_d in WINDOWS:
                bh = benchmark_buy_and_hold(panel, s_d, e_d)
                period_rows.append(_pack(market, pname, "벤치마크_KOSPI0", "B&H", bh, bh, init_cash))

                r_a2 = run_backtest(panel, sc_a2, ma20, pol_a2, s_d, e_d, "KR_A2_고변동돌파스윙", cost_mult=1.0, size_mult_by_day=size_mult)
                s_a2 = run_backtest(panel, sc_a2, ma20, pol_a2, s_d, e_d, "KR_A2_고변동돌파스윙", cost_mult=1.5, size_mult_by_day=size_mult)
                period_rows.append(_pack(market, pname, "KR_A2_고변동돌파스윙", BOOK_SPECS["KR_A2_고변동돌파스윙"]["style_tag"], r_a2, s_a2, init_cash))

                r_b5 = run_backtest(panel, sc_bot5, ma20, pol_bot5, s_d, e_d, "KR_BOT5_바닥탈출스윙", cost_mult=1.0, size_mult_by_day=size_mult)
                s_b5 = run_backtest(panel, sc_bot5, ma20, pol_bot5, s_d, e_d, "KR_BOT5_바닥탈출스윙", cost_mult=1.5, size_mult_by_day=size_mult)
                period_rows.append(_pack(market, pname, "KR_BOT5_바닥탈출스윙", BOOK_SPECS["KR_BOT5_바닥탈출스윙"]["style_tag"], r_b5, s_b5, init_cash))

                r_bl = _blend_two_results(r_a2, r_b5, 0.50, "KR_BLEND_돌파50_바닥탈출50", init_cash)
                s_bl = _blend_two_results(s_a2, s_b5, 0.50, "KR_BLEND_돌파50_바닥탈출50", init_cash)
                period_rows.append(_pack(market, pname, "KR_BLEND_돌파50_바닥탈출50", BOOK_SPECS["KR_BLEND_돌파50_바닥탈출50"]["style_tag"], r_bl, s_bl, init_cash))

            for yname, s_d, e_d in YEAR_WINDOWS:
                bh = benchmark_buy_and_hold(panel, s_d, e_d)
                r_a2 = run_backtest(panel, sc_a2, ma20, pol_a2, s_d, e_d, "KR_A2_고변동돌파스윙", cost_mult=1.0, size_mult_by_day=size_mult)
                r_b5 = run_backtest(panel, sc_bot5, ma20, pol_bot5, s_d, e_d, "KR_BOT5_바닥탈출스윙", cost_mult=1.0, size_mult_by_day=size_mult)
                r_bl = _blend_two_results(r_a2, r_b5, 0.50, "KR_BLEND_돌파50_바닥탈출50", init_cash)
                for bk, res in [
                    ("벤치마크_KOSPI0", bh),
                    ("KR_A2_고변동돌파스윙", r_a2),
                    ("KR_BOT5_바닥탈출스윙", r_b5),
                    ("KR_BLEND_돌파50_바닥탈출50", r_bl),
                ]:
                    yearly_rows.append({
                        "market": market,
                        "year": yname,
                        "book": bk,
                        "cum_ret_pct": round(res.metrics["cum_ret_pct"], 2),
                        "mdd_pct": round(res.metrics["mdd_pct"], 1),
                        "n_trades": int(res.metrics["n_trades"]),
                        "win_rate_pct": round(res.metrics["win_rate_pct"], 1),
                    })
        else:
            ai_preds, _ = fit_walk_forward_lgbm(panel, features, horizon=20)
            my_s2 = score_rule_momentum(panel, aux, use_regime=False)
            sc_b1 = score_hybrid_rule_lgbm(my_s2, ai_preds, min_pred=0.0)
            bot = build_causal_bottom_scores(panel, features, aux, ai_preds)
            sc_bot1 = bot["BOT1_단순60일바닥(역추세)"]
            th_scores, _ = compute_theme_signals(panel, features, aux, ai_preds, load_themes("US"))
            sc_th2 = th_scores["TH2_주도테마_바닥후발주"]

            pol_bot1 = _pol_from_dict(BOOK_SPECS["US_BOT1_과매도바닥_단기3~5일"]["policy"])
            pol_b1 = _pol_from_dict(BOOK_SPECS["US_B1_돌파스윙_M2"]["policy"])

            scores_map = {
                "US_BOT1_과매도바닥_단기3~5일": sc_bot1,
                "US_B1_돌파스윙_M2": sc_b1,
                "US_B2_핵심위성_SPY60_스윙40": sc_b1,
            }
            parity_rows.update(_dry_run_paper_engine_1y(panel, ma20, size_mult, scores_map, "2025-12-19", "2026-12-18"))

            for pname, s_d, e_d in WINDOWS:
                bh = benchmark_buy_and_hold(panel, s_d, e_d)
                period_rows.append(_pack(market, pname, "벤치마크_SPY", "B&H", bh, bh, init_cash))

                r_bot1 = run_backtest(panel, sc_bot1, ma20, pol_bot1, s_d, e_d, "US_BOT1_과매도바닥_단기3~5일", cost_mult=1.0, size_mult_by_day=size_mult)
                s_bot1 = run_backtest(panel, sc_bot1, ma20, pol_bot1, s_d, e_d, "US_BOT1_과매도바닥_단기3~5일", cost_mult=1.5, size_mult_by_day=size_mult)
                period_rows.append(_pack(market, pname, "US_BOT1_과매도바닥_단기3~5일", BOOK_SPECS["US_BOT1_과매도바닥_단기3~5일"]["style_tag"], r_bot1, s_bot1, init_cash))

                r_b1 = run_backtest(panel, sc_b1, ma20, pol_b1, s_d, e_d, "US_B1_돌파스윙_M2", cost_mult=1.0, size_mult_by_day=size_mult)
                s_b1 = run_backtest(panel, sc_b1, ma20, pol_b1, s_d, e_d, "US_B1_돌파스윙_M2", cost_mult=1.5, size_mult_by_day=size_mult)
                period_rows.append(_pack(market, pname, "US_B1_돌파스윙_M2", BOOK_SPECS["US_B1_돌파스윙_M2"]["style_tag"], r_b1, s_b1, init_cash))

                r_b2 = combine_core_satellite(bh, r_b1, 0.60, "US_B2_핵심위성_SPY60_스윙40", rebalance_days=1000, cost_mult=1.0)
                s_b2 = combine_core_satellite(bh, s_b1, 0.60, "US_B2_핵심위성_SPY60_스윙40", rebalance_days=1000, cost_mult=1.5)
                period_rows.append(_pack(market, pname, "US_B2_핵심위성_SPY60_스윙40", BOOK_SPECS["US_B2_핵심위성_SPY60_스윙40"]["style_tag"], r_b2, s_b2, init_cash))

                r_th2 = run_backtest(panel, sc_th2, ma20, POLICY_SWING_TRAIL, s_d, e_d, "참고_US_TH2_테마바닥후발", cost_mult=1.0, size_mult_by_day=size_mult)
                s_th2 = run_backtest(panel, sc_th2, ma20, POLICY_SWING_TRAIL, s_d, e_d, "참고_US_TH2_테마바닥후발", cost_mult=1.5, size_mult_by_day=size_mult)
                period_rows.append(_pack(market, pname, "참고_US_TH2_테마바닥후발", "주도테마 바닥후발 중기(참고)", r_th2, s_th2, init_cash))

            for yname, s_d, e_d in YEAR_WINDOWS:
                bh = benchmark_buy_and_hold(panel, s_d, e_d)
                r_bot1 = run_backtest(panel, sc_bot1, ma20, pol_bot1, s_d, e_d, "US_BOT1_과매도바닥_단기3~5일", cost_mult=1.0, size_mult_by_day=size_mult)
                r_b1 = run_backtest(panel, sc_b1, ma20, pol_b1, s_d, e_d, "US_B1_돌파스윙_M2", cost_mult=1.0, size_mult_by_day=size_mult)
                r_b2 = combine_core_satellite(bh, r_b1, 0.60, "US_B2_핵심위성_SPY60_스윙40", rebalance_days=1000, cost_mult=1.0)
                for bk, res in [
                    ("벤치마크_SPY", bh),
                    ("US_BOT1_과매도바닥_단기3~5일", r_bot1),
                    ("US_B1_돌파스윙_M2", r_b1),
                    ("US_B2_핵심위성_SPY60_스윙40", r_b2),
                ]:
                    yearly_rows.append({
                        "market": market,
                        "year": yname,
                        "book": bk,
                        "cum_ret_pct": round(res.metrics["cum_ret_pct"], 2),
                        "mdd_pct": round(res.metrics["mdd_pct"], 1),
                        "n_trades": int(res.metrics["n_trades"]),
                        "win_rate_pct": round(res.metrics["win_rate_pct"], 1),
                    })

    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    STUDY_OUT.mkdir(parents=True, exist_ok=True)
    payload = {"period_rows": period_rows, "yearly_rows": yearly_rows, "paper_engine_1y_dry_run": parity_rows}
    (STUDY_OUT / "final_audit.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    with (AUDIT_DIR / "final_audit_periods.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(period_rows[0].keys()))
        w.writeheader()
        w.writerows(period_rows)
    with (AUDIT_DIR / "final_audit_yearly.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(yearly_rows[0].keys()))
        w.writeheader()
        w.writerows(yearly_rows)

    _write_markdown(payload)
    return payload


def _write_markdown(payload: dict) -> None:
    p_rows = payload["period_rows"]
    y_rows = payload["yearly_rows"]
    dry = payload["paper_engine_1y_dry_run"]

    lines = [
        "# 내일(2026-12-21) PAPER 적용 전 최종 세팅값 백테스트 점검표",
        "",
        "- 검증 대상: `scripts/jev_swing/paper_swing.py`에 실제 세팅된 **6개 독립 PAPER 스윙 계좌 (`BOOK_SPECS`)** 그대로",
        "- 적용 규칙: 4단계 장세(`BULL 100% / SIDEWAYS 50% / BEAR·SHOCK 0%`), 익일 시가 체결, 갭하락 보수 손절, 왕복 비용(KR 0.33%, US 0.13%) + 1.5배 스트레스",
        "- **중요:** 과거 215종목 오프라인 백테스트(생존 편향 포함)이며 미래 수익을 보장하지 않습니다. 내일 장 적용은 **PAPER(모의투자) 전용**입니다.",
        "",
    ]

    for market, cur in (("KR", "원"), ("US", "달러")):
        lines.append(f"## {market} 시장 기간별 최종 점검 (4.5년 · 3년 · 1년)")
        for pname, plabel in (("full_4.5y", "전체 4.5년 (2022-07 ~ 2026-12)"), ("recent_3y", "최근 3년 (2023-12 ~ 2026-12)"), ("recent_1y", "최근 1년 (2025-12 ~ 2026-12)")):
            lines.append(f"\n### {market} · {plabel}")
            lines.append("| 계좌(세팅) | 누적수익 | CAGR | 샤프 | MDD | 거래수 | 승률 | 손익비 | 평균보유 | 비용1.5x | 1위종목제외 |")
            lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
            for r in [x for x in p_rows if x["market"] == market and x["period"] == pname]:
                ht = r["n_trades"] > 0
                wr_s = f"{r['win_rate_pct']:.1f}%" if ht else "—"
                po_s = f"{r['payoff_ratio']:.2f}" if ht else "—"
                hd_s = f"{r['avg_hold_days']:.1f}일" if ht else "—"
                ex_s = f"{r['ex_top_sym_pct']:+.2f}%" if ht else "—"
                lines.append(
                    f"| **{r['book']}** | {r['cum_ret_pct']:+.2f}% | {r['cagr_pct']:+.2f}% | {r['sharpe']:.2f} | "
                    f"-{r['mdd_pct']:.1f}% | {r['n_trades']} | {wr_s} | {po_s} | {hd_s} | "
                    f"{r['cost_1.5x_pct']:+.2f}% | {ex_s} |"
                )

        lines.append(f"\n### {market} · 연도별 수익률 / MDD 분해 (`2022H2 ~ 2026`)")
        books_in_y = list(dict.fromkeys(r["book"] for r in y_rows if r["market"] == market))
        years = [y[0] for y in YEAR_WINDOWS]
        lines.append("| 계좌(세팅) | " + " | ".join(years) + " |")
        lines.append("|---|" + "|".join(["---:"] * len(years)) + "|")
        for bk in books_in_y:
            cells = []
            for yn in years:
                hit = next(r for r in y_rows if r["market"] == market and r["book"] == bk and r["year"] == yn)
                cells.append(f"{hit['cum_ret_pct']:+.1f}% (MDD -{hit['mdd_pct']:.1f}%)")
            lines.append(f"| **{bk}** | " + " | ".join(cells) + " |")
        lines.append("")

    lines.append("## 실제 `paper_swing.step_book_one_day` 체결기 1년 드라이런 검산 (`2025-12-19 ~ 2026-12-18`)")
    lines.append("| PAPER 계좌 | `paper_swing` 1년 수익률 | 1년 MDD | 종료 자산 | 청산 거래 | 미청산 보유 |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for bk, info in dry.items():
        lines.append(
            f"| **{bk}** | {info['paper_engine_1y_ret_pct']:+.2f}% | -{info['paper_engine_1y_mdd_pct']:.1f}% | "
            f"{info['paper_engine_1y_end_eq']:,.2f} | {info['paper_engine_closed_trades']}건 | {info['paper_engine_open_pos']}종목 |"
        )
    lines.append("")
    (AUDIT_DIR / "analysis.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    out = run_final_audit()
    print("=== PERIOD SUMMARY (4.5y / 3y / 1y) ===")
    for r in out["period_rows"]:
        print(
            f"{r['market']} | {r['period']:9s} | {r['book']:28s} | ret={r['cum_ret_pct']:+7.2f}% | "
            f"sh={r['sharpe']:+5.2f} | mdd=-{r['mdd_pct']:4.1f}% | n={r['n_trades']:3d} | c1.5={r['cost_1.5x_pct']:+7.2f}%"
        )
    print("\n=== YEARLY BREAKDOWN ===")
    for r in out["yearly_rows"]:
        print(f"{r['market']} | {r['year']:6s} | {r['book']:28s} | ret={r['cum_ret_pct']:+7.2f}% | mdd=-{r['mdd_pct']:4.1f}% | n={r['n_trades']:3d}")
    print("\n=== PAPER_SWING.PY LIVE ENGINE 1Y DRY-RUN ===")
    for bk, info in out["paper_engine_1y_dry_run"].items():
        print(f"{bk:30s} | ret={info['paper_engine_1y_ret_pct']:+7.2f}% | mdd=-{info['paper_engine_1y_mdd_pct']:4.1f}% | closed={info['paper_engine_closed_trades']:3d} | open={info['paper_engine_open_pos']}")
