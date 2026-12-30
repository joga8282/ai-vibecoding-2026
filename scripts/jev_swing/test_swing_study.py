"""Synthetic unit tests for zero look-ahead bias, purging, gap stops, and cost conservation."""
from __future__ import annotations

import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from data import MarketPanel  # noqa: E402
from engine import ExitPolicy, run_backtest  # noqa: E402
from features import build_features, build_forward_net_returns  # noqa: E402
from strategies import WALK_FOLDS, fit_walk_forward_lgbm  # noqa: E402
from traders6 import build_six_trader_daily_scores, run_intraday_open_to_close  # noqa: E402
from synergy import build_absolute_momentum_guard, build_forward_excess_returns  # noqa: E402
from ab_compare import build_high_vol_leader_mask, combine_core_satellite, run_trend_filtered_benchmark  # noqa: E402
from paper_swing import BOOK_SPECS, _init_book_state, _sync_blend_books, append_daily_bars_to_panel, step_book_one_day  # noqa: E402
from regime import REGIME_BEAR, REGIME_BULL, REGIME_SHOCK, REGIME_SIDEWAYS, classify_four_state_regime  # noqa: E402
from bottom_study import build_causal_bottom_scores  # noqa: E402
from theme_study import compute_theme_signals  # noqa: E402
from collect_daily_swing import parse_yahoo_chart_payload, validate_incoming_payload  # noqa: E402
from expand_kr_universe import parse_yahoo_history  # noqa: E402
from expand_us_universe import parse_us_yahoo_history  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from telegram_cmd_bot import (  # noqa: E402
    format_buy_zone_brief,
    format_market_brief,
    handle_authorized_command,
    split_telegram_chunks,
)
from champion_paper import CHAMPION_BOOKS  # noqa: E402
from leveraged_etf_study import simulate_etf_allocation  # noqa: E402
from collect_fundamentals import build_causal_fundamental_panel  # noqa: E402
from fundamental_study import append_fundamental_features  # noqa: E402
from channel_rotation_study import (  # noqa: E402
    ChannelPolicy,
    compute_causal_regression_channel,
    run_channel_rotation_backtest,
)
from regime_switch_study import classify_stable_regime_v2, run_unified_regime_switch_backtest  # noqa: E402
from v3_macro_study import (  # noqa: E402
    align_macro_to_panel,
    build_event_block_mask,
    classify_macro_regime_v3,
    run_v3_swing_backtest,
)


def _make_synthetic_panel(
    market: str = "US",
    n_days: int = 200,
    n_syms: int = 4,
    seed: int = 7,
) -> MarketPanel:
    rng = np.random.default_rng(seed)
    start = date(2024, 1, 2)
    dates = []
    cur = start
    while len(dates) < n_days:
        if cur.weekday() < 5:
            dates.append(str(cur))
        cur += timedelta(days=1)

    symbols = [f"SYM{i}" for i in range(n_syms)]
    seen = np.array([True] * n_syms, dtype=bool)
    b_ret = rng.normal(0.0005, 0.01, size=n_days)
    b_close = 100.0 * np.cumprod(1.0 + b_ret)
    b_open = b_close * (1.0 + rng.normal(0.0, 0.002, size=n_days))
    b_high = np.maximum(b_open, b_close) * 1.005
    b_low = np.minimum(b_open, b_close) * 0.995
    b_vol = np.full(n_days, 1_000_000.0)

    open_ = np.zeros((n_days, n_syms))
    high = np.zeros((n_days, n_syms))
    low = np.zeros((n_days, n_syms))
    close = np.zeros((n_days, n_syms))
    vol = np.full((n_days, n_syms), 100_000.0)
    for j in range(n_syms):
        r = rng.normal(0.0006, 0.018, size=n_days)
        c = 50.0 * (j + 1) * np.cumprod(1.0 + r)
        o = c * (1.0 + rng.normal(0.0, 0.003, size=n_days))
        open_[:, j] = o
        close[:, j] = c
        high[:, j] = np.maximum(o, c) * 1.01
        low[:, j] = np.minimum(o, c) * 0.99

    return MarketPanel(
        market=market,
        dates=dates,
        symbols=symbols,
        seen_mask=seen,
        open_=open_,
        high=high,
        low=low,
        close=close,
        volume=vol,
        bench_open=b_open,
        bench_high=b_high,
        bench_low=b_low,
        bench_close=b_close,
        bench_volume=b_vol,
    )


class TestJevSwingStudy(unittest.TestCase):
    def test_features_zero_lookahead(self) -> None:
        """Mutating all bars strictly after day t0 must not change features at <= t0."""
        p1 = _make_synthetic_panel(n_days=160, n_syms=5, seed=11)
        f1, _ = build_features(p1)

        t0 = 135
        p2 = _make_synthetic_panel(n_days=160, n_syms=5, seed=11)
        p2.open[t0 + 1 :] *= 3.7
        p2.high[t0 + 1 :] *= 3.7
        p2.low[t0 + 1 :] *= 3.7
        p2.close[t0 + 1 :] *= 3.7
        p2.volume[t0 + 1 :] *= 9.1
        p2.bench_close[t0 + 1 :] *= 0.25
        f2, _ = build_features(p2)

        np.testing.assert_allclose(f1[: t0 + 1], f2[: t0 + 1], equal_nan=True, rtol=0.0, atol=0.0)

    def test_next_day_open_execution_and_gap_down_stop(self) -> None:
        """Signal on day 1 executes at day 2 OPEN; gap-down below SL on day 3 exits at day 3 OPEN."""
        dates = [f"2025-01-0{i}" for i in range(1, 7)]
        o = np.array([[100.0], [100.0], [100.0], [85.0], [85.0], [85.0]])
        h = np.array([[101.0], [101.0], [102.0], [86.0], [86.0], [86.0]])
        l = np.array([[99.0], [99.0], [99.0], [84.0], [84.0], [84.0]])
        c = np.array([[100.0], [100.0], [101.0], [85.0], [85.0], [85.0]])
        v = np.full((6, 1), 10_000.0)
        panel = MarketPanel(
            market="US",
            dates=dates,
            symbols=["AAA"],
            seen_mask=np.array([True]),
            open_=o,
            high=h,
            low=l,
            close=c,
            volume=v,
            bench_open=o[:, 0],
            bench_high=h[:, 0],
            bench_low=l[:, 0],
            bench_close=c[:, 0],
            bench_volume=v[:, 0],
        )
        scores = np.full((6, 1), np.nan)
        scores[1, 0] = 1.0  # signal at day 1 close -> buy day 2 open (100.0)
        ma20 = np.full((6, 1), np.nan)
        pol = ExitPolicy(name="test", stop_loss_pct=0.07, trailing_stop_pct=None, max_positions=1)
        res = run_backtest(panel, scores, ma20, pol, dates[0], dates[-1], "test", cost_mult=1.0)

        self.assertEqual(len(res.trades), 1)
        tr = res.trades[0]
        self.assertEqual(tr.entry_date, dates[2])
        self.assertEqual(tr.exit_date, dates[3])
        self.assertEqual(tr.entry_price, 100.0)
        self.assertEqual(tr.exit_price, 85.0)  # realistic gap-down fill at open, NOT 93.0!
        self.assertEqual(tr.exit_reason, "stop_loss_gap")
        # Exact accounting conservation: end_equity == initial_cash + net_pnl
        self.assertAlmostEqual(res.equity[-1], 20_000.0 + tr.net_pnl, places=6)
        self.assertAlmostEqual(tr.net_pnl, tr.gross_pnl - tr.costs, places=6)

    def test_suspended_zero_volume_skipped(self) -> None:
        """Zero-volume day must block entry execution."""
        dates = [f"2025-01-0{i}" for i in range(1, 5)]
        px = np.full((4, 1), 100.0)
        v = np.array([[1000.0], [1000.0], [0.0], [1000.0]])  # day 2 suspended
        panel = MarketPanel(
            market="KR",
            dates=dates,
            symbols=["005930"],
            seen_mask=np.array([True]),
            open_=px,
            high=px,
            low=px,
            close=px,
            volume=v,
            bench_open=px[:, 0],
            bench_high=px[:, 0],
            bench_low=px[:, 0],
            bench_close=px[:, 0],
            bench_volume=v[:, 0],
        )
        scores = np.full((4, 1), np.nan)
        scores[1, 0] = 1.0  # day 2 open is halted -> must skip
        res = run_backtest(
            panel, scores, np.full((4, 1), np.nan), ExitPolicy(name="t", max_positions=1), dates[0], dates[-1], "t"
        )
        self.assertEqual(len(res.trades), 0)
        self.assertEqual(int(np.max(res.n_positions)), 0)
        self.assertAlmostEqual(res.equity[-1], 30_000_000.0, places=6)

    def test_kr_and_us_round_trip_cost_math(self) -> None:
        """Verify exact KR (0.33%) and US (0.13%) cost deduction and 1.5x stress."""
        dates = [f"2025-01-0{i}" for i in range(1, 6)]
        px = np.full((5, 1), 100.0)
        v = np.full((5, 1), 5000.0)
        for market, expected_rt in (("KR", 0.0033), ("US", 0.0013)):
            panel = MarketPanel(
                market=market,
                dates=dates,
                symbols=["AAA"],
                seen_mask=np.array([True]),
                open_=px,
                high=px,
                low=px,
                close=px,
                volume=v,
                bench_open=px[:, 0],
                bench_high=px[:, 0],
                bench_low=px[:, 0],
                bench_close=px[:, 0],
                bench_volume=v[:, 0],
            )
            scores = np.full((5, 1), np.nan)
            scores[0, 0] = 1.0  # buy day 1 open
            pol = ExitPolicy(name="flat", stop_loss_pct=0.10, trailing_stop_pct=None, max_hold_days=1, max_positions=1)
            r1 = run_backtest(panel, scores, np.full((5, 1), np.nan), pol, dates[0], dates[-1], "flat", cost_mult=1.0)
            r15 = run_backtest(panel, scores, np.full((5, 1), np.nan), pol, dates[0], dates[-1], "flat", cost_mult=1.5)
            self.assertEqual(len(r1.trades), 1)
            tr1 = r1.trades[0]
            tr15 = r15.trades[0]
            self.assertAlmostEqual(tr1.gross_pnl, 0.0, places=6)
            # Net return on flat price should closely equal -expected_rt * 100
            self.assertAlmostEqual(tr1.net_ret_pct, -expected_rt * 100.0, delta=0.01)
            self.assertAlmostEqual(tr15.net_ret_pct, -expected_rt * 1.5 * 100.0, delta=0.015)

    def test_forward_label_alignment_and_purging(self) -> None:
        """Forward label at t must strictly equal open[t+1+H]/open[t+1] - 1 - cost."""
        p = _make_synthetic_panel(n_days=50, n_syms=2, seed=3)
        h = 10
        cost = 0.0013
        lbl = build_forward_net_returns(p, horizon=h, round_trip_cost=cost)
        self.assertTrue(np.all(np.isnan(lbl[50 - h - 1 :])))
        expected = p.open[1 + h, 0] / p.open[1, 0] - 1.0 - cost
        self.assertAlmostEqual(float(lbl[0, 0]), float(expected), places=10)

    def test_six_trader_daily_scores_zero_lookahead(self) -> None:
        """Mutating bars strictly after t0 must not change any of the 6 trader daily scores at <= t0."""
        p1 = _make_synthetic_panel(n_days=160, n_syms=6, seed=19)
        f1, a1 = build_features(p1)
        s1 = build_six_trader_daily_scores(p1, f1, a1, use_regime=True)

        t0 = 135
        p2 = _make_synthetic_panel(n_days=160, n_syms=6, seed=19)
        p2.open[t0 + 1 :] *= 2.3
        p2.high[t0 + 1 :] *= 2.3
        p2.low[t0 + 1 :] *= 2.3
        p2.close[t0 + 1 :] *= 2.3
        p2.volume[t0 + 1 :] *= 5.0
        p2.bench_close[t0 + 1 :] *= 0.4
        f2, a2 = build_features(p2)
        s2 = build_six_trader_daily_scores(p2, f2, a2, use_regime=True)

        self.assertEqual(set(s1.keys()), set(s2.keys()))
        for name in s1:
            np.testing.assert_allclose(s1[name][: t0 + 1], s2[name][: t0 + 1], equal_nan=True, rtol=0.0, atol=0.0)

    def test_larry_native_breakout_same_day_execution(self) -> None:
        """Larry native breakout buys at open + 0.5*prev_range and exits at same-day close."""
        dates = [f"2025-01-0{i}" for i in range(1, 5)]
        # Day 0: range 100..110 (range=10). Day 1: open=105, target=110, high=115, close=112 -> hit!
        o = np.array([[105.0], [105.0], [105.0], [105.0]])
        h = np.array([[110.0], [115.0], [106.0], [105.5]])
        l = np.array([[100.0], [104.0], [104.0], [104.0]])
        c = np.array([[105.0], [112.0], [105.0], [105.0]])
        v = np.full((4, 1), 10_000.0)
        panel = MarketPanel(
            market="US",
            dates=dates,
            symbols=["AAA"],
            seen_mask=np.array([True]),
            open_=o,
            high=h,
            low=l,
            close=c,
            volume=v,
            bench_open=o[:, 0],
            bench_high=h[:, 0],
            bench_low=l[:, 0],
            bench_close=c[:, 0],
            bench_volume=v[:, 0],
        )
        res = run_intraday_open_to_close(
            panel, np.ones((4, 1)), dates[0], dates[-1], "larry", cost_mult=1.0, max_positions=1, larry_native_breakout=True
        )
        self.assertEqual(len(res.trades), 1)
        tr = res.trades[0]
        self.assertEqual(tr.entry_date, dates[1])
        self.assertEqual(tr.exit_date, dates[1])
        self.assertAlmostEqual(tr.entry_price, 110.0, places=6)
        self.assertAlmostEqual(tr.exit_price, 112.0, places=6)
        self.assertEqual(tr.hold_days, 0)
        self.assertAlmostEqual(res.equity[-1], 20_000.0 + tr.net_pnl, places=6)

    def test_excess_return_label_and_abs_momentum_guard_causal(self) -> None:
        """Excess return label equals stock net return minus benchmark return; abs momentum guard is strictly causal."""
        p1 = _make_synthetic_panel(n_days=120, n_syms=4, seed=29)
        h = 10
        cost = 0.0013
        ex = build_forward_excess_returns(p1, horizon=h, round_trip_cost=cost)
        self.assertTrue(np.all(np.isnan(ex[120 - h - 1 :])))
        stock_r = p1.open[1 + h, 0] / p1.open[1, 0] - 1.0 - cost
        bench_r = p1.bench_open[1 + h] / p1.bench_open[1] - 1.0
        self.assertAlmostEqual(float(ex[0, 0]), float(stock_r - bench_r), places=10)

        f1, a1 = build_features(p1)
        g1 = build_absolute_momentum_guard(p1, f1, a1)
        t0 = 95
        p2 = _make_synthetic_panel(n_days=120, n_syms=4, seed=29)
        p2.close[t0 + 1 :] *= 0.3
        p2.bench_close[t0 + 1 :] *= 3.0
        f2, a2 = build_features(p2)
        g2 = build_absolute_momentum_guard(p2, f2, a2)
        np.testing.assert_array_equal(g1[: t0 + 1], g2[: t0 + 1])

    def test_direction_ab_high_vol_mask_and_core_satellite_causal(self) -> None:
        """High-vol mask is strictly causal, and core-satellite weights blend equities accurately."""
        p1 = _make_synthetic_panel(n_days=140, n_syms=5, seed=31)
        _, a1 = build_features(p1)
        m1 = build_high_vol_leader_mask(a1)

        t0 = 115
        p2 = _make_synthetic_panel(n_days=140, n_syms=5, seed=31)
        p2.high[t0 + 1 :] *= 4.0
        p2.low[t0 + 1 :] *= 0.25
        _, a2 = build_features(p2)
        m2 = build_high_vol_leader_mask(a2)
        np.testing.assert_array_equal(m1[: t0 + 1], m2[: t0 + 1])

        tb = run_trend_filtered_benchmark(p1, p1.dates[0], p1.dates[-1], cost_mult=1.0)
        comb = combine_core_satellite(tb, tb, 0.60, "test_comb", rebalance_days=1000, cost_mult=1.0)
        # Combining identical curves with no rebalance must match original equity
        np.testing.assert_allclose(comb.equity, tb.equity, rtol=1e-9, atol=1e-6)

    def test_paper_swing_step_idempotency_and_core_satellite(self) -> None:
        """Daily PAPER swing step executes pending buys at open, is idempotent, and handles gap stops."""
        book = _init_book_state("US_B2_핵심위성_SPY60_스윙40", BOOK_SPECS["US_B2_핵심위성_SPY60_스윙40"], "2026-12-18")
        book["pending_buys"] = [{"symbol": "NVDA", "name": "NVDA", "score": 0.9}]

        day1_bars = {
            "SPY": {"open": 600.0, "high": 605.0, "low": 598.0, "close": 602.0, "volume": 1_000_000.0, "ma20": 595.0},
            "NVDA": {"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0, "volume": 500_000.0, "ma20": 95.0},
        }
        step_book_one_day(book, "2026-12-21", day1_bars, [])
        self.assertGreater(book["core_shares"], 0)
        self.assertIn("NVDA", book["positions"])
        eq_after_d1 = book["equity"]
        cash_after_d1 = book["cash"]

        # Re-running the same date must be strictly idempotent (no duplicate buy)
        step_book_one_day(book, "2026-12-21", day1_bars, [])
        self.assertEqual(book["equity"], eq_after_d1)
        self.assertEqual(book["cash"], cash_after_d1)

        # Day 2 gap-down below -7% stop -> exits NVDA at open (85.0)
        day2_bars = {
            "SPY": {"open": 600.0, "high": 602.0, "low": 599.0, "close": 601.0, "volume": 1_000_000.0, "ma20": 595.0},
            "NVDA": {"open": 85.0, "high": 87.0, "low": 84.0, "close": 86.0, "volume": 500_000.0, "ma20": 95.0},
        }
        step_book_one_day(book, "2026-12-22", day2_bars, [])
        self.assertNotIn("NVDA", book["positions"])
        self.assertEqual(len(book["closed_trades"]), 1)
        self.assertEqual(book["closed_trades"][0]["exit_price"], 85.0)
        self.assertEqual(book["closed_trades"][0]["exit_reason"], "stop_loss_gap")

    def test_four_state_regime_causal_and_sizing_multiplier(self) -> None:
        """4-state regime classifier must be strictly causal and size_mult_by_day scales position size cleanly."""
        p1 = _make_synthetic_panel(n_days=140, n_syms=5, seed=41)
        _, a1 = build_features(p1)
        st1, sz1, _ = classify_four_state_regime(p1, a1)

        t0 = 115
        p2 = _make_synthetic_panel(n_days=140, n_syms=5, seed=41)
        p2.bench_close[t0 + 1 :] *= 0.5
        p2.close[t0 + 1 :] *= 0.5
        _, a2 = build_features(p2)
        st2, sz2, _ = classify_four_state_regime(p2, a2)

        self.assertEqual(st1[: t0 + 1], st2[: t0 + 1])
        np.testing.assert_array_equal(sz1[: t0 + 1], sz2[: t0 + 1])
        self.assertTrue(set(st1).issubset({REGIME_BULL, REGIME_SIDEWAYS, REGIME_BEAR, REGIME_SHOCK}))

        # Verify 0.5x size_mult halves shares vs 1.0x on identical entry day
        scores = np.full((140, 5), np.nan)
        scores[100, 0] = 1.0
        pol = ExitPolicy(name="sz", stop_loss_pct=0.20, trailing_stop_pct=None, max_hold_days=5, max_positions=2)
        r_full = run_backtest(p1, scores, a1["ma20"], pol, p1.dates[99], p1.dates[110], "f", size_mult_by_day=np.ones(140))
        r_half = run_backtest(p1, scores, a1["ma20"], pol, p1.dates[99], p1.dates[110], "h", size_mult_by_day=np.full(140, 0.5))
        r_zero = run_backtest(p1, scores, a1["ma20"], pol, p1.dates[99], p1.dates[110], "z", size_mult_by_day=np.zeros(140))
        self.assertEqual(len(r_zero.trades), 0)
        self.assertEqual(len(r_full.trades), 1)
        self.assertEqual(len(r_half.trades), 1)
        self.assertAlmostEqual(r_half.trades[0].shares / r_full.trades[0].shares, 0.5, delta=0.05)

    def test_causal_bottom_scores_zero_lookahead(self) -> None:
        """Mutating bars strictly after t0 must not change any of the 5 causal bottom/pullback scores at <= t0."""
        p1 = _make_synthetic_panel(n_days=160, n_syms=5, seed=53)
        f1, a1 = build_features(p1)
        ai1 = np.full((160, 5), 0.02)
        s1 = build_causal_bottom_scores(p1, f1, a1, ai1)

        t0 = 135
        p2 = _make_synthetic_panel(n_days=160, n_syms=5, seed=53)
        p2.open[t0 + 1 :] *= 0.2
        p2.high[t0 + 1 :] *= 0.2
        p2.low[t0 + 1 :] *= 0.2
        p2.close[t0 + 1 :] *= 0.2
        p2.volume[t0 + 1 :] *= 8.0
        f2, a2 = build_features(p2)
        s2 = build_causal_bottom_scores(p2, f2, a2, ai1)

        self.assertEqual(set(s1.keys()), set(s2.keys()))
        for k in s1:
            np.testing.assert_allclose(s1[k][: t0 + 1], s2[k][: t0 + 1], equal_nan=True, rtol=0.0, atol=0.0)

    def test_paper_swing_regime_sizing_bear_protection_and_blend_sync(self) -> None:
        """0.5x halves buy size; 0.0x blocks new buys while still protecting open positions; blend syncs legs."""
        b_full = _init_book_state("KR_BOT5_바닥탈출스윙", BOOK_SPECS["KR_BOT5_바닥탈출스윙"], "2026-12-18")
        b_half = _init_book_state("KR_BOT5_바닥탈출스윙", BOOK_SPECS["KR_BOT5_바닥탈출스윙"], "2026-12-18")
        cand = [{"symbol": "005930", "name": "삼성전자", "score": 0.9}]
        b_full["pending_buys"] = list(cand)
        b_half["pending_buys"] = list(cand)
        d1 = {"005930": {"open": 50_000.0, "high": 51_000.0, "low": 49_500.0, "close": 50_500.0, "volume": 100_000.0, "ma20": 49_000.0}}

        step_book_one_day(b_full, "2026-12-21", d1, [{"symbol": "000660", "name": "SK하이닉스", "score": 0.8}], entry_size_mult=1.0)
        step_book_one_day(b_half, "2026-12-21", d1, [], entry_size_mult=0.5)
        self.assertAlmostEqual(b_half["positions"]["005930"]["shares"] / b_full["positions"]["005930"]["shares"], 0.5, delta=0.03)

        # Day 2 BEAR (entry_size_mult=0.0): must NOT buy 000660, MUST still stop-loss 005930 on gap-down
        d2 = {
            "005930": {"open": 44_000.0, "high": 45_000.0, "low": 43_500.0, "close": 44_500.0, "volume": 100_000.0, "ma20": 49_000.0},
            "000660": {"open": 200_000.0, "high": 205_000.0, "low": 198_000.0, "close": 202_000.0, "volume": 100_000.0, "ma20": 195_000.0},
        }
        step_book_one_day(b_full, "2026-12-22", d2, [], entry_size_mult=0.0)
        self.assertNotIn("000660", b_full["positions"])
        self.assertNotIn("005930", b_full["positions"])
        self.assertEqual(len(b_full["closed_trades"]), 1)
        self.assertEqual(b_full["closed_trades"][0]["exit_reason"], "stop_loss_gap")

        # Blend sync check
        b_a2 = _init_book_state("KR_A2_고변동돌파스윙", BOOK_SPECS["KR_A2_고변동돌파스윙"], "2026-12-18")
        b_a2["last_processed_date"] = "2026-12-22"
        b_a2["equity"] = 33_000_000.0  # +10%
        b_blend = _init_book_state("KR_BLEND_돌파50_바닥탈출50", BOOK_SPECS["KR_BLEND_돌파50_바닥탈출50"], "2026-12-18")
        st = {"books": {"KR_A2_고변동돌파스윙": b_a2, "KR_BOT5_바닥탈출스윙": b_full, "KR_BLEND_돌파50_바닥탈출50": b_blend}}
        _sync_blend_books(st)
        expected_eq = 0.5 * b_a2["equity"] + 0.5 * b_full["equity"]
        self.assertAlmostEqual(b_blend["equity"], expected_eq, places=1)

        # Panel append idempotency
        p = _make_synthetic_panel(n_days=30, n_syms=2, seed=5)
        p_ext = append_daily_bars_to_panel(
            p,
            [
                (p.dates[-1], {"open": 1, "high": 1, "low": 1, "close": 1}, {}),  # duplicate -> skipped
                ("2099-01-02", {"open": 100, "high": 105, "low": 98, "close": 102, "volume": 1000}, {"SYM0": {"open": 50, "high": 52, "low": 49, "close": 51, "volume": 500}}),
            ],
        )
        self.assertEqual(p_ext.n_days, 31)
        self.assertEqual(p_ext.dates[-1], "2099-01-02")

    def test_theme_signals_zero_lookahead(self) -> None:
        """Mutating bars strictly after t0 must not change any theme heat/leader/laggard score at <= t0."""
        p1 = _make_synthetic_panel(n_days=150, n_syms=6, seed=67)
        f1, a1 = build_features(p1)
        ai1 = np.full((150, 6), 0.03)
        themes = {"T_ALPHA": ["SYM0", "SYM1", "SYM2"], "T_BETA": ["SYM3", "SYM4", "SYM5"]}
        s1, _ = compute_theme_signals(p1, f1, a1, ai1, themes)

        t0 = 125
        p2 = _make_synthetic_panel(n_days=150, n_syms=6, seed=67)
        p2.open[t0 + 1 :] *= 3.5
        p2.high[t0 + 1 :] *= 3.5
        p2.low[t0 + 1 :] *= 0.2
        p2.close[t0 + 1 :] *= 3.5
        p2.volume[t0 + 1 :] *= 10.0
        f2, a2 = build_features(p2)
        s2, _ = compute_theme_signals(p2, f2, a2, ai1, themes)

        self.assertEqual(set(s1.keys()), set(s2.keys()))
        for k in s1:
            np.testing.assert_allclose(s1[k][: t0 + 1], s2[k][: t0 + 1], equal_nan=True, rtol=0.0, atol=0.0)

    def test_collect_daily_swing_parser_and_continuity_guard(self) -> None:
        """Yahoo chart parser extracts exact local-date OHLCV and continuity guard blocks bad benchmarks/low coverage."""
        # 2026-12-21 00:00 UTC == 2026-12-21 09:00 KST (KR), 2026-12-21 15:00 UTC == 2026-12-21 10:00 EST (US)
        ts_kr = int(date(2026, 12, 21).strftime("%s")) if False else 1797811200  # 2026-12-21T00:00:00Z -> 09:00 KST
        payload = {
            "chart": {
                "result": [
                    {
                        "timestamp": [ts_kr - 86400, ts_kr],
                        "indicators": {
                            "quote": [
                                {
                                    "open": [70000.0, 72500.0],
                                    "high": [71000.0, 74000.0],
                                    "low": [69500.0, 72000.0],
                                    "close": [70500.0, 73500.0],
                                    "volume": [100000.0, 250000.0],
                                }
                            ]
                        },
                    }
                ]
            }
        }
        bar = parse_yahoo_chart_payload(payload, "KR", "2026-12-21")
        self.assertIsNotNone(bar)
        self.assertEqual(bar["open"], 72500.0)
        self.assertEqual(bar["close"], 73500.0)
        self.assertIsNone(parse_yahoo_chart_payload(payload, "KR", "2026-12-22"))

        # Continuity guard rejects >20% benchmark jump and <85% coverage
        ok_good, _ = validate_incoming_payload("KR", "2026-12-21", {"close": 5200.0}, {"A": bar, "B": bar}, ["A", "B"], 5150.48)
        self.assertTrue(ok_good)
        ok_jump, _ = validate_incoming_payload("KR", "2026-12-21", {"close": 2500.0}, {"A": bar, "B": bar}, ["A", "B"], 5150.48)
        self.assertFalse(ok_jump)
        ok_cov, _ = validate_incoming_payload("KR", "2026-12-21", {"close": 5200.0}, {"A": bar}, ["A", "B", "C", "D"], 5150.48)
        self.assertFalse(ok_cov)

    def test_bot5_v2_zero_lookahead_and_yahoo_history_verifier(self) -> None:
        """BOT5_V2 3-day breakout scores must be strictly causal, and Yahoo 6y parser enforces +-5% close check."""
        p1 = _make_synthetic_panel(n_days=160, n_syms=5, seed=79)
        f1, a1 = build_features(p1)
        ai1 = np.full((160, 5), 0.02)
        r1, s1 = build_bot5_v2_scores(p1, f1, a1, ai1)

        t0 = 135
        p2 = _make_synthetic_panel(n_days=160, n_syms=5, seed=79)
        p2.open[t0 + 1 :] *= 0.25
        p2.high[t0 + 1 :] *= 0.25
        p2.low[t0 + 1 :] *= 0.25
        p2.close[t0 + 1 :] *= 0.25
        p2.volume[t0 + 1 :] *= 9.0
        f2, a2 = build_features(p2)
        r2, s2 = build_bot5_v2_scores(p2, f2, a2, ai1)

        np.testing.assert_allclose(r1[: t0 + 1], r2[: t0 + 1], equal_nan=True, rtol=0.0, atol=0.0)
        np.testing.assert_allclose(s1[: t0 + 1], s2[: t0 + 1], equal_nan=True, rtol=0.0, atol=0.0)

        # Yahoo 6y parser rejects close mismatch > 5% and accepts exact match
        base_ts = 1797552000  # 2026-12-18T00:00:00Z -> 09:00 KST
        ts_list = [base_ts - 86400 * (149 - k) for k in range(150)]
        payload = {
            "chart": {
                "result": [
                    {
                        "timestamp": ts_list,
                        "indicators": {
                            "quote": [
                                {
                                    "open": [10000.0] * 150,
                                    "high": [10500.0] * 150,
                                    "low": [9800.0] * 150,
                                    "close": [10200.0] * 150,
                                    "volume": [50000.0] * 150,
                                }
                            ]
                        },
                    }
                ]
            }
        }
        bars_ok, reason_ok = parse_yahoo_history(payload, "2026-12-18", 10200.0)
        self.assertIsNotNone(bars_ok)
        self.assertEqual(reason_ok, "ok")
        bars_bad, reason_bad = parse_yahoo_history(payload, "2026-12-18", 20000.0)
        self.assertIsNone(bars_bad)
        self.assertIn("close_mismatch", reason_bad)

    def test_us_yahoo_history_parser_and_cutoff(self) -> None:
        """US Yahoo 6y parser excludes dates after as_of_date and rejects short series."""
        base_ts = 1797609600  # 2026-12-18T16:00:00Z -> 11:00 EST
        ts_list = [base_ts - 86400 * (149 - k) for k in range(150)] + [base_ts + 86400 * 3]
        n = len(ts_list)
        payload = {
            "chart": {
                "result": [
                    {
                        "timestamp": ts_list,
                        "indicators": {
                            "quote": [
                                {
                                    "open": [100.0] * n,
                                    "high": [105.0] * n,
                                    "low": [98.0] * n,
                                    "close": [102.0] * n,
                                    "volume": [100000.0] * n,
                                }
                            ]
                        },
                    }
                ]
            }
        }
        bars, reason = parse_us_yahoo_history(payload, "2026-12-18")
        self.assertIsNotNone(bars)
        self.assertEqual(reason, "ok")
        self.assertTrue(all(d <= "2026-12-18" for d in bars.keys()))
        short_bars, short_reason = parse_us_yahoo_history({"chart": {"result": [{"timestamp": [base_ts], "indicators": {"quote": [{"open": [10], "high": [11], "low": [9], "close": [10], "volume": [100]}]}}]}}, "2026-12-18")
        self.assertIsNone(short_bars)
        self.assertIn("too_short", short_reason)

    def test_telegram_cmd_bot_strict_owner_auth_and_task_queue(self) -> None:
        """2nd Telegram command bot must ignore unauthorized senders/groups and queue owner tasks cleanly."""
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            tfile = Path(td) / "tasks.jsonl"
            # Unauthorized user & group chat must return None
            self.assertIsNone(handle_authorized_command(999999, "private", "/status", allowed_chat_id=123456, tasks_file=tfile))
            self.assertIsNone(handle_authorized_command(123456, "group", "/status", allowed_chat_id=123456, tasks_file=tfile))
            # Authorized owner /help and /task
            h = handle_authorized_command(123456, "private", "/help", allowed_chat_id=123456, tasks_file=tfile)
            self.assertIsNotNone(h)
            self.assertIn("PAPER 전용", h)
            r1 = handle_authorized_command(123456, "private", "/task 내일 챔피언 반영 확인", allowed_chat_id=123456, tasks_file=tfile)
            self.assertIn("접수 완료", r1)
            r2 = handle_authorized_command(123456, "private", "/tasks", allowed_chat_id=123456, tasks_file=tfile)
            self.assertIn("내일 챔피언 반영 확인", r2)

    def test_champion_paper_4book_specs_and_core_satellite_step(self) -> None:
        """Champion 4-book PAPER specs include KR_M2/KR_M1/US_M2/US_M6 and step cleanly with 50% SPY core."""
        self.assertEqual(len(CHAMPION_BOOKS), 4)
        self.assertIn("KR_M2_챔피언_바닥V2_집중3슬롯", CHAMPION_BOOKS)
        self.assertIn("US_M2_챔피언_RS돌파_집중3슬롯", CHAMPION_BOOKS)
        b_us6 = _init_book_state("US_M6_핵심위성_SPY50_M3_50", CHAMPION_BOOKS["US_M6_핵심위성_SPY50_M3_50"], "2026-12-18")
        bars = {"SPY": {"open": 700.0, "high": 705.0, "low": 698.0, "close": 702.0, "volume": 1_000_000.0, "ma20": 695.0}}
        step_book_one_day(b_us6, "2026-12-21", bars, [], entry_size_mult=0.5)
        self.assertGreater(b_us6["core_shares"], 0)
        self.assertFalse(b_us6["core_pending_init"])
        self.assertAlmostEqual(b_us6["core_shares"] * 700.0 / b_us6["initial_cash"], 0.50, delta=0.05)

    def test_etf_allocation_simulator_causal_and_costs(self) -> None:
        """ETF simulator rebalances at day t+1 OPEN using day t weights and applies turnover costs accurately."""
        dates = ["2025-01-02", "2025-01-03", "2025-01-06"]
        opens = np.array([[100.0], [100.0], [110.0]])
        closes = np.array([[100.0], [110.0], [110.0]])
        # Signal at day 0 close -> enters at day 1 open (100) -> gains +10% intraday to 110 -> day 1 close sets 0 -> exits at day 2 open (110)
        weights = np.array([[1.0], [0.0], [0.0]])
        res = simulate_etf_allocation(dates, opens, closes, weights, dates[0], dates[-1], rt_cost=0.002, cost_mult=1.0, initial_cash=100.0)
        # Entry cost 0.1% -> 99.9 * 1.10 = 109.89 -> exit cost 0.1% at day 2 open -> 109.78011
        self.assertAlmostEqual(float(res["equity"][-1]), 100.0 * (1.0 - 0.001) * 1.10 * (1.0 - 0.001), places=6)

    def test_buy_zone_telegram_brief_includes_rationale_and_disclaimer(self) -> None:
        """Telegram buy-zone briefing renders itemized buy rationale and PAPER non-guarantee notice."""
        fake_state = {
            "market_status": {
                "KR": {
                    "as_of_date": "2026-12-21",
                    "regime_label": "상승장 (BULL)",
                    "size_pct": 100,
                    "bench_close": 5200.0,
                    "bench_vs_ma20_pct": 1.5,
                    "breadth_ma20_pct": 72.0,
                    "watch_near": [],
                }
            },
            "books": {
                "KR_M2_챔피언_바닥V2_집중3슬롯": {
                    "book_name": "KR_M2_챔피언_바닥V2_집중3슬롯",
                    "market": "KR",
                    "policy": {"max_positions": 3},
                    "equity_history": [{"date": "2026-12-18"}, {"date": "2026-12-21"}],
                    "pending_buys": [
                        {
                            "symbol": "138040",
                            "name": "메리츠금융지주",
                            "slot_weight_pct": 33.3,
                            "last_close": 128000.0,
                            "stop_price": 119040.0,
                            "trail_activate_price": 135680.0,
                            "rationale": ["매수 조건: 120일선 상승추세 + 20일선 돌파", "AI 10·20일 앙상블: +1.25%"],
                        }
                    ],
                }
            },
        }
        msg = format_buy_zone_brief(fake_state, "KR")
        self.assertIn("메리츠금융지주", msg)
        self.assertIn("120일선 상승추세", msg)
        self.assertIn("60일 OOS 1/60일", msg)
        self.assertIn("수익을 보장하지 않습니다", msg)

    def test_fundamental_panel_strict_point_in_time_zero_lookahead(self) -> None:
        """Filings must remain strictly invisible before `effective_date` and scale PBR causally."""
        p = _make_synthetic_panel(market="US", n_days=40, n_syms=2, seed=99)
        p.close[:, 0] = 100.0
        p.close[25:, 0] = 150.0  # +50% jump after filing becomes effective

        as_of_d = p.dates[10]
        eff_d = p.dates[21]  # strictly invisible through index 20!
        fake_fund = {
            "SYM0": {
                "market": "US",
                "symbol": "SYM0",
                "dart_records": [],
                "yahoo_records": [
                    {
                        "source": "YAHOO",
                        "freq": "annual",
                        "months": 12,
                        "as_of_date": as_of_d,
                        "effective_date": eff_d,
                        "equity": 500.0,
                        "total_debt": 250.0,
                        "ann_operating_income": 100.0,
                        "prev_ann_operating_income": -20.0,
                        "ann_net_income": 80.0,
                        "pb_ratio": 2.0,
                        "pe_ratio": 10.0,
                    }
                ],
            }
        }
        fp = build_causal_fundamental_panel(p, fake_fund)
        # Strictly invisible for all indices <= 20
        self.assertTrue(np.all(fp["has_fund"][:21, 0] == 0.0))
        self.assertTrue(np.all(np.isnan(fp["pbr"][:21, 0])))
        self.assertTrue(np.all(np.isnan(fp["op_profitable"][:21, 0])))

        # Visible from index 21 onward: PBR = 2.0 * (100/100) = 2.0 at idx 21, and 2.0 * (150/100) = 3.0 at idx 25
        self.assertEqual(fp["has_fund"][21, 0], 1.0)
        self.assertAlmostEqual(float(fp["pbr"][21, 0]), 2.0, places=6)
        self.assertAlmostEqual(float(fp["pbr"][25, 0]), 3.0, places=6)
        self.assertAlmostEqual(float(fp["roe"][21, 0]), 80.0 / 500.0, places=6)
        self.assertAlmostEqual(float(fp["debt_ratio"][21, 0]), 250.0 / 500.0, places=6)
        self.assertEqual(float(fp["op_profitable"][21, 0]), 1.0)
        self.assertEqual(float(fp["turnaround"][21, 0]), 1.0)

        # Appending fundamental features produces 39-feature tensor with no new NaNs
        tech = np.zeros((p.n_days, p.n_symbols, 33), dtype=np.float64)
        qm = append_fundamental_features(tech, fp)
        self.assertEqual(qm.shape, (p.n_days, p.n_symbols, 39))
        self.assertTrue(np.all(np.isfinite(qm)))

    def test_channel_rotation_zero_lookahead_and_averaging(self) -> None:
        """Regression channel must be strictly causal, and 3-tranche averaging lowers avg_cost cleanly."""
        p1 = _make_synthetic_panel(market="US", n_days=110, n_syms=2, seed=71)
        ch1 = compute_causal_regression_channel(p1.close, window=60)
        t0 = 85
        p2 = _make_synthetic_panel(market="US", n_days=110, n_syms=2, seed=71)
        p2.close[t0 + 1 :] *= 0.35
        ch2 = compute_causal_regression_channel(p2.close, window=60)
        for k in ("slope", "mid", "upper", "lower", "z", "width"):
            np.testing.assert_allclose(ch1[k][: t0 + 1], ch2[k][: t0 + 1], equal_nan=True, rtol=0.0, atol=0.0)

        # Deterministic 1st buy -> -8% dip -> 2nd tranche averaging -> bounce to upper channel TP
        p3 = _make_synthetic_panel(market="US", n_days=80, n_syms=1, seed=13)
        p3.open[:, 0] = 100.0
        p3.close[:, 0] = 100.0
        p3.high[:, 0] = 101.0
        p3.low[:, 0] = 99.0
        p3.volume[:, 0] = 1_000_000.0
        # Day 60 signal -> day 61 BUY1 at 100 -> day 62 drops to 91 (-9%) -> day 63 AVG2 at 91 -> day 65 bounces to 108 -> day 66 SELL at 108
        p3.open[62:, 0] = 91.0
        p3.close[62:, 0] = 91.0
        p3.open[65:, 0] = 108.0
        p3.close[65:, 0] = 108.0
        fake_ch = {
            "z": np.zeros((80, 1)),
            "upper": np.full((80, 1), 107.0),
            "lower": np.full((80, 1), 93.0),
            "mid": np.full((80, 1), 100.0),
            "slope": np.full((80, 1), 0.002),
            "width": np.full((80, 1), 0.15),
        }
        fake_ch["z"][60, 0] = -1.2  # triggers BUY1 for day 61 open
        fake_ch["z"][62, 0] = -1.5  # triggers AVG2 for day 63 open
        fake_ch["z"][65, 0] = 1.5   # triggers TP SELL for day 66 open
        uptrend = np.ones((80, 1), dtype=bool)
        rank = np.ones((80, 1), dtype=np.float64)
        ma_long = np.full((80, 1), 80.0)
        pol = ChannelPolicy(name="test", max_slots=1, use_regime_pause=False, trend_break_stop_pct=None)
        res = run_channel_rotation_backtest(p3, rank, uptrend, fake_ch, ma_long, pol, p3.dates[60], p3.dates[70])
        self.assertEqual(len(res["trades"]), 1)
        tr = res["trades"][0]
        self.assertEqual(tr["tranches"], 2)
        self.assertLess(tr["avg_cost"], 98.0)  # Averaging lowered avg_cost below 100!
        self.assertGreater(tr["net_pnl"], 0.0)
        self.assertEqual(tr["exit_reason"], "channel_top_tp")

    def test_stable_regime_v2_causal_hysteresis_and_unified_switch(self) -> None:
        """Regime v2 must be strictly causal and reduce flickering vs v1 while routing BULL/SIDEWAYS/BEAR."""
        p1 = _make_synthetic_panel(market="KR", n_days=160, n_syms=6, seed=88)
        _, a1 = build_features(p1)
        st1, sm1, _ = classify_stable_regime_v2(p1, a1)

        t0 = 130
        p2 = _make_synthetic_panel(market="KR", n_days=160, n_syms=6, seed=88)
        p2.bench_close[t0 + 1 :] *= 0.4
        p2.close[t0 + 1 :] *= 0.4
        _, a2 = build_features(p2)
        st2, sm2, _ = classify_stable_regime_v2(p2, a2)

        self.assertEqual(st1[: t0 + 1], st2[: t0 + 1])
        np.testing.assert_array_equal(sm1[: t0 + 1], sm2[: t0 + 1])

        # Unified simulator routes BULL to TREND and SIDEWAYS to CHANNEL without crashing or look-ahead
        ch = compute_causal_regression_channel(p1.close, window=60)
        sc_t = np.full((160, 6), np.nan)
        sc_t[100, 0] = 1.0
        up_pool = np.ones((160, 6), dtype=bool)
        ch["z"][110, 1] = -1.5
        regs = [REGIME_BEAR] * 160
        regs[100] = REGIME_BULL
        regs[110] = REGIME_SIDEWAYS
        res = run_unified_regime_switch_backtest(
            p1, sc_t, np.ones((160, 6)), up_pool, ch, a1["ma20"], regs, p1.dates[95], p1.dates[130]
        )
        self.assertEqual(len(res["equity"]), 36)
        self.assertTrue(np.all(np.isfinite(res["equity"])))

    def test_v3_macro_causal_alignment_theme_cap_and_gap_guard(self) -> None:
        """KR macro alignment must strictly use US dates < d; theme cap and open-gap guard must block cleanly."""
        p_kr = _make_synthetic_panel(market="KR", n_days=40, n_syms=3, seed=61)
        d10 = p_kr.dates[10]
        d11 = p_kr.dates[11]
        macro_raw = {
            "VIX": {p_kr.dates[0]: 15.0, d10: 45.0, d11: 14.0},
            "TNX": {p_kr.dates[0]: 4.0},
            "USDKRW": {p_kr.dates[0]: 1300.0, d10: 1450.0},
            "SOXX": {p_kr.dates[0]: 200.0},
            "HYG": {p_kr.dates[0]: 80.0},
            "IEF": {p_kr.dates[0]: 95.0},
        }
        m_al = align_macro_to_panel(p_kr, macro_raw)
        # On KR day d10, US VIX on d10 (45.0) must NOT be visible yet (US closes AFTER KR!) -> still 15.0!
        self.assertAlmostEqual(float(m_al["vix"][10]), 15.0, places=6)
        # On KR day d11, US VIX from d10 (45.0) becomes visible!
        self.assertAlmostEqual(float(m_al["vix"][11]), 45.0, places=6)
        # Meanwhile KST USDKRW on d10 IS visible on d10
        self.assertAlmostEqual(float(m_al["fx"][10]), 1450.0, places=6)

        # KR bad disclosure on d10 blocks strictly AFTER d10 (idx 11..), NOT on d10 itself!
        ev_mask = build_event_block_mask(p_kr, {"SYM0": [{"date": d10, "report_nm": "유상증자결정"}]}, {})
        self.assertFalse(bool(ev_mask[10, 0]))
        self.assertTrue(bool(ev_mask[11, 0]))

        # Theme cap (max_per_theme=1) & overheated gap guard (+4%)
        p_t = _make_synthetic_panel(market="US", n_days=30, n_syms=3, seed=21)
        p_t.open[:, :] = 100.0
        p_t.high[:, :] = 102.0
        p_t.low[:, :] = 99.0
        p_t.close[:, :] = 100.0
        p_t.volume[:, :] = 1_000_000.0
        # SYM0 gaps up +8% on day 11 open -> must be skipped by max_open_gap_pct=0.04!
        # SYM1 and SYM2 share theme "SEMI" -> max_per_theme=1 must buy only 1 of them!
        p_t.open[11, 0] = 108.0
        scores = np.full((30, 3), np.nan)
        scores[10, 0] = 0.99
        scores[10, 1] = 0.90
        scores[10, 2] = 0.85
        pol = ExitPolicy(name="v3t", stop_loss_pct=0.10, trailing_stop_pct=None, max_hold_days=5, max_positions=3)
        res = run_v3_swing_backtest(
            p_t, scores, np.full((30, 3), 95.0), pol, p_t.dates[9], p_t.dates[20],
            theme_by_sym_idx=["TECH", "SEMI", "SEMI"], max_per_theme=1, max_open_gap_pct=0.04,
        )
        self.assertEqual(res["skipped"]["gap"], 1)
        self.assertEqual(res["skipped"]["theme"], 1)
        self.assertEqual(res["n_trades"], 1)
        self.assertEqual(res["trades"][0]["symbol"], "SYM1")

    def test_daily_catchup_timezone_offline_and_lock(self):
        import json
        import json
        import tempfile
        from datetime import date, datetime
        from zoneinfo import ZoneInfo
        from run_daily_catchup import (
            CatchupLock,
            compute_missing_weekdays,
            latest_expected_trade_date,
            run_catchup,
        )

        kst = ZoneInfo("Asia/Seoul")
        # Monday 2026-12-21 15:35 KST -> KR not yet settled (expects Friday 2026-12-18)
        self.assertEqual(
            latest_expected_trade_date("KR", datetime(2026, 12, 21, 15, 35, tzinfo=kst)),
            date(2026, 12, 18),
        )
        # Monday 2026-12-21 15:45 KST -> KR settled (expects 2026-12-21)
        self.assertEqual(
            latest_expected_trade_date("KR", datetime(2026, 12, 21, 15, 45, tzinfo=kst)),
            date(2026, 12, 21),
        )
        # Tuesday 2026-12-22 06:25 KST (= Monday 16:25 EST winter) -> US expects Monday 2026-12-21
        self.assertEqual(
            latest_expected_trade_date("US", datetime(2026, 12, 22, 6, 25, tzinfo=kst)),
            date(2026, 12, 21),
        )
        # Summer DST check: Tuesday 2026-07-14 05:25 KST (= Monday 16:25 EDT) -> US expects Monday 2026-07-13
        self.assertEqual(
            latest_expected_trade_date("US", datetime(2026, 7, 14, 5, 25, tzinfo=kst)),
            date(2026, 7, 13),
        )

        # Multi-day chronological catch-up skipping weekend
        self.assertEqual(
            compute_missing_weekdays("2026-12-18", date(2026, 12, 22)),
            ["2026-12-21", "2026-12-22"],
        )

        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td) / "champion-paper"
            idir = pdir / "incoming"
            pdir.mkdir(parents=True)
            st_path = pdir / "state.json"
            st_path.write_text(
                json.dumps({
                    "market_status": {
                        "KR": {"as_of_date": "2026-12-18"},
                        "US": {"as_of_date": "2026-12-18"},
                    }
                }),
                encoding="utf-8",
            )

            # 1) Offline graceful exit: collector/updater/notifier must NOT be called
            calls = []
            r_off = run_catchup(
                ["KR", "US"],
                paper_dir=pdir,
                incoming_dir=idir,
                now_utc=datetime(2026, 12, 22, 16, 0, tzinfo=kst),
                online_check=lambda: False,
                collector=lambda *a, **kw: calls.append(("collect", a)) or {"ok": True},
                updater=lambda **kw: calls.append(("update",)) or {},
                notifier=lambda m: calls.append(("notify", m)) or (True, "OK"),
            )
            self.assertTrue(r_off["ok"])
            self.assertEqual(r_off["status"], "offline")
            self.assertEqual(calls, [])

            # 2) Lock contention prevents duplicate execution
            with CatchupLock(pdir / ".catchup.lock") as held:
                self.assertTrue(held)
                r_lock = run_catchup(
                    ["KR"], paper_dir=pdir, incoming_dir=idir,
                    now_utc=datetime(2026, 12, 22, 16, 0, tzinfo=kst),
                )
                self.assertEqual(r_lock["status"], "locked")

            # 3) Online catch-up runs chronologically, updates once, notifies once per market
            def fake_collect(m, d_str, incoming_dir, dry_run=False, universe="champion"):
                calls.append(("collect", m, d_str))
                return {"ok": True, "message": "OK"}

            def fake_update(paper_dir):
                calls.append(("update",))
                st = json.loads((paper_dir / "state.json").read_text(encoding="utf-8"))
                st["market_status"]["KR"]["as_of_date"] = "2026-12-22"
                st["market_status"]["US"]["as_of_date"] = "2026-12-21"
                (paper_dir / "state.json").write_text(json.dumps(st), encoding="utf-8")
                return st

            r_on = run_catchup(
                ["KR", "US"],
                paper_dir=pdir,
                incoming_dir=idir,
                now_utc=datetime(2026, 12, 22, 16, 0, tzinfo=kst),
                online_check=lambda: True,
                collector=fake_collect,
                updater=fake_update,
                notifier=lambda m: calls.append(("notify", m)) or (True, "OK"),
            )
            self.assertEqual(r_on["status"], "updated")
            self.assertEqual(r_on["collected"]["KR"], ["2026-12-21", "2026-12-22"])
            self.assertEqual(r_on["collected"]["US"], ["2026-12-21"])
            self.assertEqual(calls.count(("update",)), 1)
            self.assertEqual(calls.count(("notify", "KR")), 1)
            self.assertEqual(calls.count(("notify", "US")), 1)

            # 4) Re-running immediately is a clean no-op (up_to_date)
            r_again = run_catchup(
                ["KR", "US"],
                paper_dir=pdir,
                incoming_dir=idir,
                now_utc=datetime(2026, 12, 22, 16, 5, tzinfo=kst),
                online_check=lambda: True,
                collector=fake_collect,
                updater=fake_update,
                notifier=lambda m: calls.append(("notify", m)) or (True, "OK"),
            )
            self.assertEqual(r_again["status"], "up_to_date")

    def test_ops_manager_package_backup_restore_and_prod_isolation(self):
        import json
        import json
        import tempfile
        import zipfile
        from ops_manager import build_archive, deploy_local_prod, restore_archive

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "dev-repo"
            out_dir = Path(td) / "out"
            restored = Path(td) / "restored"
            prod_dir = Path(td) / "prod-dir"

            # Build mini workspace with secrets (.env & private.json) + runtime files
            (root / "scripts" / "jev_swing").mkdir(parents=True)
            (root / "app").mkdir(parents=True)
            (root / ".ai-observer" / "studies" / "jev-swing" / "champion-paper" / "models").mkdir(parents=True)
            (root / ".ai-observer" / "telegram").mkdir(parents=True)
            (root / ".env").write_text("TELEGRAM_CMD_BOT_TOKEN=SECRET_MUST_NEVER_BE_PACKAGED\n", encoding="utf-8")
            (root / ".ai-observer" / "telegram" / "private.json").write_text('{"token":"SECRET"}', encoding="utf-8")
            (root / "scripts" / "jev_swing" / "dummy.py").write_text("X = 1\n", encoding="utf-8")
            (root / "app" / "sample.py").write_text("Y = 2\n", encoding="utf-8")
            (root / ".ai-observer" / "studies" / "jev-swing" / "champion-paper" / "state.json").write_text(
                json.dumps({"day": 0}), encoding="utf-8"
            )
            (root / ".ai-observer" / "studies" / "jev-swing" / "champion-paper" / "models" / "m.txt").write_text(
                "model_v1", encoding="utf-8"
            )

            # 1) Full backup must include app/ and scripts/jev_swing/ but NEVER .env or private.json
            bkp = build_archive(root, out_dir, prefix="test-bkp", scope="full", formats=("tar.gz", "zip"))
            self.assertTrue(bkp["ok"])
            zip_path = Path(bkp["outputs"]["zip"])
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("scripts/jev_swing/dummy.py", names)
                self.assertIn("app/sample.py", names)
                self.assertIn("MANIFEST.sha256", names)
                self.assertNotIn(".env", names)
                self.assertNotIn(".ai-observer/telegram/private.json", names)

            # 2) Restore verifies SHA-256 of every file cleanly
            r_ok = restore_archive(Path(bkp["outputs"]["tar.gz"]), restored)
            self.assertTrue(r_ok["ok"])
            self.assertGreaterEqual(r_ok["verified_sha256"], 4)
            self.assertFalse((restored / ".env").exists())

            # 3) Local Prod separation: 1st deploy initializes state; 2nd deploy preserves Prod state.json!
            d1 = deploy_local_prod(root, prod_dir, skip_tests=True)
            self.assertTrue(d1["first_init"])
            prod_state = prod_dir / ".ai-observer" / "studies" / "jev-swing" / "champion-paper" / "state.json"
            prod_state.write_text(json.dumps({"day": 15, "equity": 35000000}), encoding="utf-8")
            # Modify Dev code & reset Dev state to day 0, then re-deploy
            (root / "scripts" / "jev_swing" / "dummy.py").write_text("X = 999\n", encoding="utf-8")
            d2 = deploy_local_prod(root, prod_dir, skip_tests=True)
            self.assertFalse(d2["first_init"])
            self.assertGreaterEqual(d2["preserved_prod_files"], 1)
            self.assertTrue(Path(d2["state_backup"]).exists())
            # Prod code updated to X = 999, while Prod ledger stayed untouched at day 15!
            self.assertEqual((prod_dir / "scripts" / "jev_swing" / "dummy.py").read_text(encoding="utf-8"), "X = 999\n")
            self.assertEqual(json.loads(prod_state.read_text(encoding="utf-8"))["day"], 15)

    def test_three_slot_briefing_formats_split_kr_us_with_macro_and_themes(self) -> None:
        """3-slot stock briefings must strictly separate KR/US and render macro, buy rationale, watchlists, and themes."""
        import json
        import json
        import tempfile

        fake_state = {
            "market_status": {
                "KR": {
                    "as_of_date": "2026-12-21",
                    "regime_label": "횡보·전환장 (SIDEWAYS)",
                    "regime_v2": "SIDEWAYS",
                    "regime_v2_label": "횡보·전환장 (SIDEWAYS)",
                    "regime_reason": "전환 구간",
                    "size_pct": 50,
                    "bench_close": 5150.0,
                    "bench_vs_ma20_pct": 0.6,
                    "bench_vs_ma60_pct": -4.2,
                    "breadth_ma20_pct": 68.0,
                    "breadth_ma60_pct": 51.0,
                    "watch_near": [
                        {
                            "symbol": "031980",
                            "name": "피에스케이홀딩스",
                            "last_close": 145700.0,
                            "vol_ratio": 1.22,
                            "theme": "AI·반도체(HBM후공정)",
                            "pbr": 5.5,
                            "per": 26.0,
                            "roe_pct": 20.9,
                            "fund_verdict": "흑자우량",
                            "ma240_vs_pct": 21.1,
                            "ma240_order": "정배열",
                            "note": "차트 통과 · AI 대기",
                        }
                    ],
                    "channel_watch": [
                        {
                            "symbol": "003490",
                            "name": "대한항공",
                            "last_close": 29650.0,
                            "lower": 28700.0,
                            "upper": 33900.0,
                            "width_pct": 18.2,
                            "zone": "저점근접",
                            "theme": "항공·화물",
                            "pbr": 0.92,
                            "per": 11.8,
                            "roe_pct": 7.8,
                            "fund_verdict": "저평가우량",
                            "ma240_vs_pct": 10.6,
                            "ma240_order": "정배열",
                        }
                    ],
                },
                "US": {
                    "as_of_date": "2026-12-18",
                    "regime_label": "횡보·전환장 (SIDEWAYS)",
                    "regime_v2": "BEAR",
                    "regime_v2_label": "하락장 (BEAR)",
                    "regime_reason": "미국 조정 구간",
                    "size_pct": 50,
                    "bench_close": 727.39,
                    "bench_vs_ma20_pct": 1.3,
                    "bench_vs_ma60_pct": -2.59,
                    "breadth_ma20_pct": 51.1,
                    "breadth_ma60_pct": 44.7,
                    "watch_near": [
                        {
                            "symbol": "RCL",
                            "name": "RCL",
                            "last_close": 325.23,
                            "vol_ratio": 1.82,
                            "theme": "크루즈·글로벌여행",
                            "pbr": 8.5,
                            "per": 20.1,
                            "roe_pct": 38.9,
                            "fund_verdict": "흑자우량",
                            "ma240_vs_pct": 11.5,
                            "ma240_order": "정배열",
                            "note": "RS돌파 통과",
                        }
                    ],
                    "channel_watch": [
                        {
                            "symbol": "LLY",
                            "name": "LLY",
                            "last_close": 1315.0,
                            "lower": 1379.94,
                            "upper": 1549.38,
                            "width_pct": 12.3,
                            "zone": "저점매수권",
                            "theme": "비만치료제·바이오",
                            "pbr": 34.6,
                            "per": 44.1,
                            "roe_pct": 68.5,
                            "fund_verdict": "흑자우량",
                            "ma240_vs_pct": 16.0,
                            "ma240_order": "정배열",
                        }
                    ],
                },
            },
            "books": {
                "KR_M2_챔피언_바닥V2_집중3슬롯": {
                    "book_name": "KR_M2_챔피언_바닥V2_집중3슬롯",
                    "market": "KR",
                    "policy": {"max_positions": 3},
                    "equity_history": [{"date": "2026-12-18"}, {"date": "2026-12-21"}],
                    "positions": {},
                    "pending_sells": {},
                    "pending_buys": [
                        {
                            "symbol": "138040",
                            "name": "메리츠금융지주",
                            "theme": "금융밸류업",
                            "slot_weight_pct": 16.7,
                            "last_close": 126700.0,
                            "stop_price": 117831.0,
                            "trail_activate_price": 134302.0,
                            "rationale": ["매수 조건: 바닥탈출 V2 통과"],
                        }
                    ],
                },
                "US_M2_챔피언_RS돌파_집중3슬롯": {
                    "book_name": "US_M2_챔피언_RS돌파_집중3슬롯",
                    "market": "US",
                    "policy": {"max_positions": 3},
                    "equity_history": [{"date": "2026-12-18"}],
                    "positions": {},
                    "pending_sells": {},
                    "pending_buys": [],
                },
            },
        }
        fake_macro = {
            "VIX": {"2026-12-17": 20.38, "2026-12-18": 17.39},
            "TNX": {"2026-12-17": 4.97, "2026-12-18": 4.98},
            "USDKRW": {"2026-12-17": 1353.2, "2026-12-18": 1338.8},
            "SOXX": {"2026-12-17": 148.74, "2026-12-18": 148.74},
        }
        fake_themes = {
            "latest_themes": {
                "KR": {
                    "as_of_date": "2026-12-18",
                    "themes": [
                        {
                            "theme": "전력·원전·인프라",
                            "heat_score": 86.8,
                            "ret20_pct": 29.2,
                            "leader": {"name": "HD현대일렉트릭", "ret20_pct": 43.9},
                            "laggards": [{"name": "두산에너빌리티"}],
                        }
                    ],
                },
                "US": {
                    "as_of_date": "2026-12-18",
                    "themes": [
                        {
                            "theme": "사이버보안·클라우드AI",
                            "heat_score": 89.0,
                            "ret20_pct": 21.9,
                            "leader": {"name": "PANW", "ret20_pct": 35.0},
                            "laggards": [{"name": "CRWD"}],
                        }
                    ],
                },
            }
        }
        with tempfile.TemporaryDirectory() as td:
            p_state = Path(td) / "state.json"
            p_macro = Path(td) / "macro.json"
            p_theme = Path(td) / "theme.json"
            p_state.write_text(json.dumps(fake_state), encoding="utf-8")
            p_macro.write_text(json.dumps(fake_macro), encoding="utf-8")
            p_theme.write_text(json.dumps(fake_themes), encoding="utf-8")

            msg_kr = format_market_brief(fake_state, "KR", slot="kr_close", macro_path=p_macro, theme_json_path=p_theme)
            self.assertIn("[한국장 마감 브리핑]", msg_kr)
            self.assertIn("VIX 17.39", msg_kr)
            self.assertIn("메리츠금융지주", msg_kr)
            self.assertIn("피에스케이홀딩스", msg_kr)
            self.assertIn("전력·원전·인프라", msg_kr)
            self.assertNotIn("LLY", msg_kr)
            self.assertNotIn("사이버보안·클라우드AI", msg_kr)

            msg_us_m = format_market_brief(fake_state, "US", slot="us_morning", macro_path=p_macro, theme_json_path=p_theme)
            self.assertIn("[아침 미국장 마감 브리핑]", msg_us_m)
            self.assertIn("RCL", msg_us_m)
            self.assertIn("LLY", msg_us_m)
            self.assertIn("사이버보안·클라우드AI", msg_us_m)
            self.assertNotIn("메리츠금융지주", msg_us_m)
            self.assertNotIn("전력·원전·인프라", msg_us_m)

            msg_us_e = format_market_brief(fake_state, "US", slot="us_evening", macro_path=p_macro, theme_json_path=p_theme)
            self.assertIn("[저녁 미국장 관심종목 브리핑]", msg_us_e)
            self.assertIn("하락장(BEAR)", msg_us_e)
            self.assertIn("크루즈·글로벌여행", msg_us_e)
            self.assertIn("비만치료제·바이오", msg_us_e)
            self.assertNotIn("대한항공", msg_us_e)

            # Command routing for /kr, /us, /us_watch
            r_kr = handle_authorized_command(123, "private", "/kr", 123, paper_state_path=p_state, theme_json_path=p_theme, macro_path=p_macro)
            r_us = handle_authorized_command(123, "private", "/us", 123, paper_state_path=p_state, theme_json_path=p_theme, macro_path=p_macro)
            r_uw = handle_authorized_command(123, "private", "/us_watch", 123, paper_state_path=p_state, theme_json_path=p_theme, macro_path=p_macro)
            self.assertIn("[한국장 마감 브리핑]", r_kr)
            self.assertIn("[아침 미국장 마감 브리핑]", r_us)
            self.assertIn("[저녁 미국장 관심종목 브리핑]", r_uw)

            # Long message chunking preserves all lines without dropping
            long_txt = "\n\n".join(f"Block {i} " + ("X" * 900) for i in range(6))
            chunks = split_telegram_chunks(long_txt, max_len=2000)
            self.assertGreaterEqual(len(chunks), 3)
            self.assertTrue(all(len(c) <= 2000 for c in chunks))
            for i in range(6):
                self.assertTrue(any(f"Block {i}" in c for c in chunks))

    def test_three_times_daily_briefing_schedule_windows_and_dedup(self) -> None:
        """3x daily KST briefing windows (us_morning, kr_close, us_evening) must dispatch once per day without duplicates."""
        import json
        import json
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from run_daily_catchup import (
            build_windows_briefing_tasks,
            due_briefing_slots,
            run_auto_briefing,
            run_briefing_slot,
        )

        kst = ZoneInfo("Asia/Seoul")
        # 2026-12-21 is Monday KST: no US morning (Sun night closed), has KR pre (08:30), closebet (14:30), close (16:00) & US evening (21:30)
        self.assertEqual(due_briefing_slots(datetime(2026, 12, 21, 7, 30, tzinfo=kst), {}), [])
        self.assertEqual(due_briefing_slots(datetime(2026, 12, 21, 8, 30, tzinfo=kst), {}), ["kr_pre"])
        self.assertEqual(due_briefing_slots(datetime(2026, 12, 21, 14, 0, tzinfo=kst), {}), [])
        self.assertEqual(due_briefing_slots(datetime(2026, 12, 21, 14, 30, tzinfo=kst), {}), ["kr_closebet"])
        self.assertEqual(due_briefing_slots(datetime(2026, 12, 21, 16, 0, tzinfo=kst), {}), ["kr_close"])
        self.assertEqual(due_briefing_slots(datetime(2026, 12, 21, 21, 30, tzinfo=kst), {}), ["us_evening"])
        # 2026-12-22 is Tuesday KST: US morning active at 07:30 (Mon US close)
        self.assertEqual(due_briefing_slots(datetime(2026, 12, 22, 7, 30, tzinfo=kst), {}), ["us_morning"])
        # 2026-12-26 is Saturday KST: US morning active (Fri US close), no KR close or US evening
        self.assertEqual(due_briefing_slots(datetime(2026, 12, 26, 8, 0, tzinfo=kst), {}), ["us_morning"])
        self.assertEqual(due_briefing_slots(datetime(2026, 12, 26, 16, 0, tzinfo=kst), {}), [])
        # 2026-12-27 is Sunday KST: no slots
        self.assertEqual(due_briefing_slots(datetime(2026, 12, 27, 8, 0, tzinfo=kst), {}), [])

        # Windows task generator outputs 6 tasks (5 scheduled + 1 catch-up)
        cmds = build_windows_briefing_tasks(Path("D:/test"))
        self.assertEqual(len(cmds), 6)
        self.assertIn("JEV_Brief_US_Morning", cmds[0])
        self.assertIn("JEV_Brief_KR_Pre", cmds[1])
        self.assertIn("JEV_Brief_KR_CloseBet", cmds[2])
        self.assertIn("JEV_Brief_KR_Close", cmds[3])
        self.assertIn("JEV_Brief_US_Evening", cmds[4])
        self.assertIn("JEV_Brief_Auto_Catchup", cmds[5])

        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td) / "champion-paper"
            idir = pdir / "incoming"
            pdir.mkdir(parents=True)
            (pdir / "state.json").write_text(
                json.dumps({"market_status": {"KR": {"as_of_date": "2026-12-21"}, "US": {"as_of_date": "2026-12-21"}}}),
                encoding="utf-8",
            )
            sent_log = []

            def fake_notify(slot, paper_state_path=None):
                sent_log.append(slot)
                return True, f"sent {slot}"

            # 1) Offline evening slot exits cleanly without sending
            r_off = run_briefing_slot(
                "us_evening",
                paper_dir=pdir,
                incoming_dir=idir,
                now_utc=datetime(2026, 12, 21, 21, 30, tzinfo=kst),
                online_check=lambda: False,
                slot_notifier=fake_notify,
            )
            self.assertTrue(r_off["ok"])
            self.assertEqual(r_off["status"], "offline")
            self.assertEqual(sent_log, [])

            # 2) Auto-briefing at Mon 21:30 KST dispatches us_evening once, then idles on retry
            r1 = run_auto_briefing(
                paper_dir=pdir,
                incoming_dir=idir,
                now_utc=datetime(2026, 12, 21, 21, 30, tzinfo=kst),
                online_check=lambda: True,
                slot_notifier=fake_notify,
            )
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["due"], ["us_evening"])
            self.assertEqual(sent_log, ["us_evening"])

            r2 = run_auto_briefing(
                paper_dir=pdir,
                incoming_dir=idir,
                now_utc=datetime(2026, 12, 21, 22, 0, tzinfo=kst),
                online_check=lambda: True,
                slot_notifier=fake_notify,
            )
            self.assertEqual(r2["status"], "idle")
            self.assertEqual(sent_log, ["us_evening"])

    def test_ai_ops_metrics_diagnosis_promotion_gates_and_champion_isolation(self) -> None:
        """AI Ops must diagnose exits, enforce strict promotion gates (never auto-apply), and keep Champion read-only."""
        import hashlib
        import json
        import json
        import tempfile
        from ai_ops import (
            compute_book_metrics,
            diagnose_book_performance,
            evaluate_promotion_gate,
            format_ops_telegram_summary,
            init_ai_ops,
            run_ai_ops_cycle,
            train_challenger_models_on_panel,
        )

        # 1) Metrics & failure attribution
        small_book = {
            "book_name": "KR_M2",
            "market": "KR",
            "initial_cash": 100.0,
            "equity_history": [{"date": "2026-12-18", "equity": 100.0}, {"date": "2026-12-21", "equity": 99.0}],
            "closed_trades": [],
            "positions": {},
        }
        m_small = compute_book_metrics(small_book)
        d_small = diagnose_book_performance(m_small)
        self.assertTrue(any("표본 축적 중" in x for x in d_small))

        heavy_sl_book = {
            "book_name": "KR_M2",
            "market": "KR",
            "initial_cash": 100.0,
            "equity_history": [
                {"date": f"2026-12-{i:02d}", "equity": 100.0 - i * 1.5} for i in range(1, 11)
            ],
            "closed_trades": [
                {"net_pnl": -3.0, "net_ret_pct": -3.0, "hold_days": 3, "exit_reason": "stop_loss"},
                {"net_pnl": -4.0, "net_ret_pct": -4.0, "hold_days": 2, "exit_reason": "stop_loss_gap"},
                {"net_pnl": -3.5, "net_ret_pct": -3.5, "hold_days": 4, "exit_reason": "stop_loss_gap"},
                {"net_pnl": -2.0, "net_ret_pct": -2.0, "hold_days": 5, "exit_reason": "stop_loss"},
                {"net_pnl": 5.0, "net_ret_pct": 5.0, "hold_days": 10, "exit_reason": "trailing_stop"},
            ],
            "positions": {},
        }
        m_sl = compute_book_metrics(heavy_sl_book)
        self.assertAlmostEqual(m_sl["win_rate_pct"], 20.0, places=1)
        self.assertEqual(m_sl["exit_breakdown"]["stop_loss_gap"]["count"], 2)
        d_sl = diagnose_book_performance(m_sl)
        self.assertTrue(any("손절 비중 높음" in x for x in d_sl))
        self.assertTrue(any("갭하락 손절" in x for x in d_sl))
        self.assertTrue(any("누적 낙폭 경고" in x for x in d_sl))

        # 2) Promotion gates: COLLECTING_DATA -> HOLD_CHAMPION -> PROPOSE_PROMOTION (never auto_applied)
        g_collect = evaluate_promotion_gate(
            {"oos_days": 10, "n_trades": 3, "total_ret_pct": 1.0, "sharpe": 0.5, "mdd_pct": -5.0},
            {"oos_days": 10, "n_trades": 4, "total_ret_pct": 8.0, "sharpe": 1.5, "mdd_pct": -3.0},
        )
        self.assertEqual(g_collect["status"], "COLLECTING_DATA")
        self.assertFalse(g_collect["auto_applied"])

        g_hold = evaluate_promotion_gate(
            {"oos_days": 25, "n_trades": 8, "total_ret_pct": 5.0, "sharpe": 1.2, "mdd_pct": -5.0},
            {"oos_days": 25, "n_trades": 8, "total_ret_pct": 7.0, "sharpe": 1.3, "mdd_pct": -9.5},  # MDD worsened >2%p
        )
        self.assertEqual(g_hold["status"], "HOLD_CHAMPION")
        self.assertFalse(g_hold["checks"]["mdd_guard"])

        g_prop = evaluate_promotion_gate(
            {"oos_days": 25, "n_trades": 8, "total_ret_pct": 4.0, "sharpe": 1.0, "mdd_pct": -8.0},
            {"oos_days": 25, "n_trades": 9, "total_ret_pct": 7.5, "sharpe": 1.4, "mdd_pct": -7.2},
        )
        self.assertEqual(g_prop["status"], "PROPOSE_PROMOTION")
        self.assertFalse(g_prop["auto_applied"])

        # 3) End-to-end isolated init + daily step + periodic retrain without mutating Champion!
        p_kr = _make_synthetic_panel(market="KR", n_days=260, n_syms=12, seed=11)
        p_us = _make_synthetic_panel(market="US", n_days=260, n_syms=12, seed=22)
        meta_kr = {s: {"name": s, "tier": "대형우량주", "exchange": "KOSPI"} for s in p_kr.symbols}
        meta_us = {s: {"name": s, "tier": "US", "exchange": "US"} for s in p_us.symbols}

        with tempfile.TemporaryDirectory() as td:
            champ_dir = Path(td) / "champion-paper"
            ops_dir = Path(td) / "ai-ops"
            rep_dir = Path(td) / "reports"
            (champ_dir / "models").mkdir(parents=True)
            (champ_dir / "incoming" / "KR").mkdir(parents=True)
            (champ_dir / "incoming" / "US").mkdir(parents=True)

            # Train baseline models into champion_dir/models
            m_kr = train_challenger_models_on_panel(p_kr, "excess", champ_dir / "models", "base")
            m_us = train_challenger_models_on_panel(p_us, "raw", champ_dir / "models", "base")
            champ_state = {
                "mode": "PAPER_ONLY",
                "models": {"KR": m_kr, "US": m_us},
                "market_status": {
                    "KR": {"as_of_date": p_kr.dates[-1], "regime_label": "상승장", "size_pct": 100},
                    "US": {"as_of_date": p_us.dates[-1], "regime_label": "상승장", "size_pct": 100},
                },
                "books": {
                    "KR_M2_챔피언_바닥V2_집중3슬롯": {
                        "book_name": "KR_M2_챔피언_바닥V2_집중3슬롯",
                        "market": "KR",
                        "initial_cash": 30_000_000.0,
                        "equity_history": [{"date": p_kr.dates[-1], "equity": 30_000_000.0}],
                        "closed_trades": [],
                        "positions": {},
                    },
                    "US_M2_챔피언_RS돌파_집중3슬롯": {
                        "book_name": "US_M2_챔피언_RS돌파_집중3슬롯",
                        "market": "US",
                        "initial_cash": 20_000.0,
                        "equity_history": [{"date": p_us.dates[-1], "equity": 20_000.0}],
                        "closed_trades": [],
                        "positions": {},
                    },
                },
            }
            champ_state_path = champ_dir / "state.json"
            champ_state_path.write_text(json.dumps(champ_state, ensure_ascii=False), encoding="utf-8")
            champ_sha_before = hashlib.sha256(champ_state_path.read_bytes()).hexdigest()

            def _loader(mkt: str):
                return (p_kr, meta_kr) if mkt == "KR" else (p_us, meta_us)

            st_ops = init_ai_ops(champion_dir=champ_dir, ops_dir=ops_dir, report_dir=rep_dir, panel_loader=_loader)
            self.assertFalse(st_ops["auto_promote_enabled"])
            self.assertEqual(len(st_ops["challengers"]), 4)
            self.assertTrue((rep_dir / "ops-report.md").exists())

            # Set short retrain interval=1 and drop 1 synthetic incoming bar for KR
            ops_p = ops_dir / "ops_state.json"
            cur_ops = json.loads(ops_p.read_text(encoding="utf-8"))
            cur_ops["retrain_interval_days"] = 1
            ops_p.write_text(json.dumps(cur_ops, ensure_ascii=False), encoding="utf-8")

            next_d = (date.fromisoformat(p_kr.dates[-1]) + timedelta(days=1)).isoformat()
            inc_payload = {
                "benchmark": {"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0, "volume": 1_000_000.0},
                "bars": {
                    s: {"open": 100.0, "high": 103.0, "low": 98.0, "close": 102.0, "volume": 500_000.0}
                    for s in p_kr.symbols
                },
            }
            (champ_dir / "incoming" / "KR" / f"{next_d}.json").write_text(json.dumps(inc_payload), encoding="utf-8")

            res = run_ai_ops_cycle(
                champion_dir=champ_dir,
                incoming_dir=champ_dir / "incoming",
                ops_dir=ops_dir,
                report_dir=rep_dir,
                auto_retrain=True,
                panel_loader=_loader,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["stepped_days"].get("KR"), [next_d])
            self.assertIn("KR", res["retrained_markets"])
            self.assertEqual(res["promotion_proposals"], [])

            # Hard invariant: Champion state.json must be byte-for-byte untouched!
            champ_sha_after = hashlib.sha256(champ_state_path.read_bytes()).hexdigest()
            self.assertEqual(champ_sha_before, champ_sha_after)

            summary = format_ops_telegram_summary(ops_dir=ops_dir)
            self.assertIn("JEV AI 오퍼레이션 리포트", summary)
            self.assertIn("CHAL_KR_V2_FUND", summary)
            self.assertIn("자동 승격·실주문 차단", summary)

    def test_close_bet_risk_pattern_zero_lookahead_and_no_same_day_stop(self) -> None:
        """0-100 macro/overheat indices must be strictly causal; close-bet entries must never stop on entry day's earlier low."""
        from close_bet_risk_study import (
            compute_macro_risk_index,
            compute_stock_overheat_score,
            macro_risk_to_size_mult,
            run_close_bet_backtest,
        )

        # 1) Zero-lookahead test for 0-100 Macro Risk Index (including KR T-1 US timezone boundary)
        p_a = _make_synthetic_panel(market="KR", n_days=140, n_syms=4, seed=7)
        t0 = 100
        d0 = p_a.dates[t0]
        macro_a = {}
        rng = np.random.default_rng(77)
        for k, base in (("TNX", 4.0), ("USDKRW", 1320.0), ("WTI", 75.0), ("VIX", 18.0), ("SOXX", 150.0), ("HYG", 75.0), ("IEF", 92.0)):
            vals = base * np.cumprod(1.0 + rng.normal(0.0, 0.01, size=p_a.n_days))
            macro_a[k] = {d: float(v) for d, v in zip(p_a.dates, vals)}

        macro_b = {k: dict(v) for k, v in macro_a.items()}
        for k in macro_b:
            for i, d in enumerate(p_a.dates):
                if i > t0 or (k != "USDKRW" and d == d0):
                    macro_b[k][d] = macro_b[k][d] * 3.5

        m_a = compute_macro_risk_index(p_a, macro_a)["macro_risk_score"]
        m_b = compute_macro_risk_index(p_a, macro_b)["macro_risk_score"]
        np.testing.assert_allclose(m_a[: t0 + 1], m_b[: t0 + 1], rtol=0, atol=1e-12)
        self.assertTrue(np.all((m_a >= 0.0) & (m_a <= 100.0)))

        # 2) Zero-lookahead test for 0-100 Stock Overheat Score
        _, aux_a = build_features(p_a)
        oh_a = compute_stock_overheat_score(p_a, aux_a)["overheat_score"]
        p_mut = MarketPanel(
            market=p_a.market,
            dates=list(p_a.dates),
            symbols=list(p_a.symbols),
            seen_mask=p_a.seen_mask.copy(),
            open_=p_a.open.copy(),
            high=p_a.high.copy(),
            low=p_a.low.copy(),
            close=p_a.close.copy(),
            volume=p_a.volume.copy(),
            bench_open=p_a.bench_open.copy(),
            bench_high=p_a.bench_high.copy(),
            bench_low=p_a.bench_low.copy(),
            bench_close=p_a.bench_close.copy(),
            bench_volume=p_a.bench_volume.copy(),
        )
        p_mut.open[t0 + 1 :] *= 2.5
        p_mut.high[t0 + 1 :] *= 2.5
        p_mut.low[t0 + 1 :] *= 2.5
        p_mut.close[t0 + 1 :] *= 2.5
        _, aux_mut = build_features(p_mut)
        oh_mut = compute_stock_overheat_score(p_mut, aux_mut)["overheat_score"]
        np.testing.assert_allclose(oh_a[: t0 + 1], oh_mut[: t0 + 1], rtol=0, atol=1e-12, equal_nan=True)

        # 3) Close-betting execution: enters at day 2 CLOSE, ignores day 2 earlier intraday low, exits day 3 gap-down OPEN
        dates = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
        op = np.array([[100.0], [100.0], [105.0], [85.0]])
        hi = np.array([[101.0], [101.0], [106.0], [86.0]])
        lo = np.array([[99.0], [99.0], [70.0], [84.0]])   # day 2 earlier low=70 MUST NOT stop out close-bet entry!
        cl = np.array([[100.0], [100.0], [100.0], [85.0]])
        vol = np.full((4, 1), 100_000.0)
        b_arr = np.full(4, 100.0)
        p_cb = MarketPanel(
            market="KR",
            dates=dates,
            symbols=["TEST"],
            seen_mask=np.array([True], dtype=bool),
            open_=op,
            high=hi,
            low=lo,
            close=cl,
            volume=vol,
            bench_open=b_arr,
            bench_high=b_arr,
            bench_low=b_arr,
            bench_close=b_arr,
            bench_volume=np.full(4, 1_000_000.0),
        )
        sc = np.full((4, 1), np.nan)
        sc[1, 0] = 1.0  # signal at day 1 close -> close-bet entry at day 2 close (100.0)
        ma20 = np.full((4, 1), 95.0)
        pol = ExitPolicy(name="cb_test", stop_loss_pct=0.07, trailing_stop_pct=None, max_hold_days=10, max_positions=1)

        res = run_close_bet_backtest(p_cb, sc, ma20, pol, dates[0], dates[-1], "cb_ok", overheat_score=None)
        self.assertEqual(len(res.trades), 1)
        tr = res.trades[0]
        self.assertEqual(tr.entry_date, "2025-01-06")
        self.assertAlmostEqual(tr.entry_price, 100.0, places=6)
        self.assertEqual(tr.exit_date, "2025-01-07")
        self.assertAlmostEqual(tr.exit_price, 85.0, places=6)
        self.assertEqual(tr.exit_reason, "stop_loss_gap")

        # 4) Overheat >= 70 blocks close-bet entry cleanly
        oh_blk = np.full((4, 1), 40.0)
        oh_blk[2, 0] = 75.0
        res_oh = run_close_bet_backtest(p_cb, sc, ma20, pol, dates[0], dates[-1], "cb_oh", overheat_score=oh_blk, overheat_block_threshold=70.0)
        self.assertEqual(len(res_oh.trades), 0)

        # 5) Macro risk >= 65 sets size_mult = 0 and blocks close-bet entry cleanly
        sz = macro_risk_to_size_mult(np.array([30.0, 35.0, 72.0, 30.0]), np.ones(4), block_threshold=65.0)
        self.assertEqual(sz[2], 0.0)
        res_mac = run_close_bet_backtest(p_cb, sc, ma20, pol, dates[0], dates[-1], "cb_mac", size_mult_by_day=sz, overheat_score=None)
        self.assertEqual(len(res_mac.trades), 0)

    def test_bottom_squeeze_pocket_pivot_zero_lookahead(self) -> None:
        """Bottom squeeze + volume dry-up + pocket-pivot detector must be strictly causal and respect profitable guard."""
        from bottom_squeeze_study import build_bottom_squeeze_pocket_pivot_scores

        p1 = _make_synthetic_panel(market="KR", n_days=140, n_syms=5, seed=31)
        t0 = 100
        f1, a1 = build_features(p1)
        r1 = build_bottom_squeeze_pocket_pivot_scores(p1, f1, a1)

        p2 = MarketPanel(
            market=p1.market,
            dates=list(p1.dates),
            symbols=list(p1.symbols),
            seen_mask=p1.seen_mask.copy(),
            open_=p1.open.copy(),
            high=p1.high.copy(),
            low=p1.low.copy(),
            close=p1.close.copy(),
            volume=p1.volume.copy(),
            bench_open=p1.bench_open.copy(),
            bench_high=p1.bench_high.copy(),
            bench_low=p1.bench_low.copy(),
            bench_close=p1.bench_close.copy(),
            bench_volume=p1.bench_volume.copy(),
        )
        p2.open[t0 + 1 :] *= 3.0
        p2.high[t0 + 1 :] *= 3.0
        p2.low[t0 + 1 :] *= 3.0
        p2.close[t0 + 1 :] *= 3.0
        p2.volume[t0 + 1 :] *= 5.0
        f2, a2 = build_features(p2)
        r2 = build_bottom_squeeze_pocket_pivot_scores(p2, f2, a2)

        for key in ("S1_SQZ_PP_RAW", "bbw", "pos60"):
            np.testing.assert_allclose(r1[key][: t0 + 1], r2[key][: t0 + 1], rtol=0, atol=1e-12, equal_nan=True)
        np.testing.assert_array_equal(r1["pocket_pivot"][: t0 + 1], r2["pocket_pivot"][: t0 + 1])
        np.testing.assert_array_equal(r1["dryup_prior5"][: t0 + 1], r2["dryup_prior5"][: t0 + 1])

        # Profitable mask False must block all S2 signals
        prof_false = np.zeros_like(p1.close, dtype=bool)
        r_blk = build_bottom_squeeze_pocket_pivot_scores(p1, f1, a1, profitable_mask=prof_false)
        self.assertTrue(np.all(np.isnan(r_blk["S2_SQZ_PP_FUND"])))

        # 4-tier macro caution sizing & adverse intraday fill proxy
        from close_bet_risk_study import macro_risk_to_tiered_size_mult, run_close_bet_backtest

        tiered = macro_risk_to_tiered_size_mult(np.array([25.0, 45.0, 58.0, 70.0]), np.ones(4))
        np.testing.assert_allclose(tiered, np.array([1.0, 0.5, 0.25, 0.0]), atol=1e-12)

        dates = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
        op = np.array([[100.0], [100.0], [100.0], [85.0]])
        hi = np.array([[101.0], [101.0], [108.0], [86.0]])  # high-close = 8 -> +0.25*8 = +2.0 worse fill!
        lo = np.array([[99.0], [99.0], [98.0], [84.0]])
        cl = np.array([[100.0], [100.0], [100.0], [85.0]])
        b_arr = np.full(4, 100.0)
        p_adv = MarketPanel(
            market="KR", dates=dates, symbols=["T"], seen_mask=np.array([True], dtype=bool),
            open_=op, high=hi, low=lo, close=cl, volume=np.full((4, 1), 100_000.0),
            bench_open=b_arr, bench_high=b_arr, bench_low=b_arr, bench_close=b_arr, bench_volume=np.full(4, 1_000_000.0),
        )
        sc = np.full((4, 1), np.nan)
        sc[1, 0] = 1.0
        pol = ExitPolicy(name="adv_test", stop_loss_pct=0.07, trailing_stop_pct=None, max_hold_days=10, max_positions=1)
        r_norm = run_close_bet_backtest(p_adv, sc, np.full((4, 1), 95.0), pol, dates[0], dates[-1], "norm", adverse_fill_frac=0.0)
        r_bad = run_close_bet_backtest(p_adv, sc, np.full((4, 1), 95.0), pol, dates[0], dates[-1], "adv", adverse_fill_frac=0.25)
        self.assertAlmostEqual(r_norm.trades[0].entry_price, 100.0, places=6)
        self.assertAlmostEqual(r_bad.trades[0].entry_price, 102.0, places=6)
        self.assertLess(r_bad.trades[0].net_ret_pct, r_norm.trades[0].net_ret_pct)

    def test_challenger_close_bet_caps_cash_buffer_and_top_picks_telegram(self) -> None:
        """Challenger close-bet step enforces gap/chase/overheat caps, 50% cash buffer, and Telegram Top Picks."""
        import json
        import tempfile

        from ai_ops import CHALLENGER_SPECS, step_challenger_book_one_day
        from paper_swing import _init_book_state
        from telegram_cmd_bot import format_market_brief

        # 1) Gap > 3%, close chase > 4%, and overheat >= 70 are blocked; clean stock fills at close with 50% cash buffer
        spec_c4 = CHALLENGER_SPECS["CHAL_KR_WIDE_TRAIL"]
        book = _init_book_state("CHAL_KR_WIDE_TRAIL", spec_c4, "2026-12-18")
        book["pending_buys"] = [
            {"symbol": "GAP", "name": "갭초과주", "last_close": 10000.0, "score": 0.99},
            {"symbol": "SURGE", "name": "급등초과주", "last_close": 10000.0, "score": 0.95},
            {"symbol": "HOT", "name": "과열주", "last_close": 10000.0, "score": 0.92},
            {"symbol": "OK1", "name": "정상우량주", "last_close": 10000.0, "score": 0.90},
        ]
        bars = {
            "GAP": {"open": 10500.0, "high": 10600.0, "low": 10200.0, "close": 10300.0, "volume": 100000.0, "ma20": 9800.0},
            "SURGE": {"open": 10100.0, "high": 10700.0, "low": 10050.0, "close": 10600.0, "volume": 100000.0, "ma20": 9800.0},
            "HOT": {"open": 10100.0, "high": 10200.0, "low": 10000.0, "close": 10150.0, "volume": 100000.0, "ma20": 9800.0},
            # Earlier intraday low=8000 MUST NOT stop out close-bet entry on entry day!
            "OK1": {"open": 10100.0, "high": 10250.0, "low": 8000.0, "close": 10200.0, "volume": 100000.0, "ma20": 9800.0},
        }
        step_challenger_book_one_day(
            book, "2026-12-21", bars, [], entry_size_mult=1.0, spec=spec_c4,
            overheat_today={"GAP": 40.0, "SURGE": 40.0, "HOT": 75.0, "OK1": 42.0},
        )
        self.assertEqual(list(book["positions"].keys()), ["OK1"])
        self.assertAlmostEqual(book["positions"]["OK1"]["entry_price"], 10200.0, places=4)
        self.assertEqual(len(book["last_blocked_entries"]), 3)
        # C4 50% cash buffer keeps >= 50% of equity in cash (1 slot of 3 * 0.5 = ~16.7% invested -> ~83.3% cash)
        self.assertGreaterEqual(book["cash"] / book["equity"], 0.80)

        # 2) Telegram briefing renders Top Pick (#1 + explicit reasons), Runner-ups (2~3위), and Conservative Guide
        with tempfile.TemporaryDirectory() as td:
            ops_p = Path(td) / "ops_state.json"
            ops_payload = {
                "market_status": {
                    "KR": {
                        "sizing_guide": {
                            "m1_slot_pct": 16.7,
                            "m2_slot_pct": 16.7,
                            "c4_half_cash_slot_pct": 8.3,
                            "c5_defensive_slot_pct": 6.7,
                        },
                        "top_picks": [
                            {
                                "rank": 1, "symbol": "005380", "name": "현대차", "theme": "자동차·모빌리티",
                                "status": "매수권 통과", "is_buy_ready": True, "last_close": 275000.0,
                                "ai_pred_pct": 2.45, "rs60_rank_pct": 88.0, "overheat_score": 45.2, "overheat_zone": "안정권",
                                "fund_summary": "흑자우량 (PER 5.2x·PBR 0.65x·ROE 12.1%)",
                                "stop_price": 255750.0, "trail_activate_price": 291500.0,
                                "reasons": [
                                    "추세·모멘텀: 60일 상대강도 상위 12% · 120일선 상승추세",
                                    "AI·재무·과열: 10·20일 AI +2.45% · 흑자우량 · 과열 45.2/100(안정권)",
                                ],
                            },
                            {
                                "rank": 2, "symbol": "012450", "name": "한화에어로스페이스", "theme": "방산·우주항공",
                                "status": "조건부 최우선 관찰", "is_buy_ready": False, "last_close": 412000.0,
                                "ai_pred_pct": 1.80, "rs60_rank_pct": 91.0, "overheat_score": 52.0, "overheat_zone": "주의권",
                                "fund_summary": "흑자우량 (ROE 18.4%)",
                                "stop_price": 383160.0, "trail_activate_price": 436720.0,
                                "reasons": ["방산 주도 테마 대장주"],
                            },
                            {
                                "rank": 3, "symbol": "003490", "name": "대한항공", "theme": "항공·운송",
                                "status": "조건부 최우선 관찰", "is_buy_ready": False, "last_close": 29650.0,
                                "ai_pred_pct": 1.10, "rs60_rank_pct": 74.0, "overheat_score": 21.2, "overheat_zone": "안정권",
                                "fund_summary": "흑자우량 (PBR 0.9x)",
                                "stop_price": 27574.5, "trail_activate_price": 31429.0,
                                "reasons": ["상승채널 저점권"],
                            },
                        ],
                    }
                }
            }
            ops_p.write_text(json.dumps(ops_payload, ensure_ascii=False), encoding="utf-8")
            fake_state = {
                "market_status": {
                    "KR": {
                        "as_of_date": "2026-12-21",
                        "regime_label": "횡보·전환장 (SIDEWAYS)",
                        "size_pct": 50,
                        "bench_close": 5290.34,
                        "bench_vs_ma20_pct": 2.78,
                        "breadth_ma20_pct": 72.6,
                        "watch_near": [],
                        "channel_watch": [],
                    }
                },
                "books": {
                    "KR_M2_챔피언_바닥V2_집중3슬롯": {
                        "book_name": "KR_M2_챔피언_바닥V2_집중3슬롯",
                        "market": "KR",
                        "policy": {"max_positions": 3},
                        "equity_history": [{"date": "2026-12-18"}, {"date": "2026-12-21"}],
                        "pending_buys": [],
                    }
                },
            }
            msg = format_market_brief(fake_state, "KR", slot="kr_close", macro_path=None, theme_json_path=Path(td) / "none.json", ops_state_path=ops_p)
            self.assertIn("한국 최선호주 (1순위) & 차순위 (2~3위)", msg)
            self.assertIn("★ 최선호주 1위: 현대차 (005380)", msg)
            self.assertIn("최선호 이유 1:", msg)
            self.assertIn("2위) 한화에어로스페이스 (012450)", msg)
            self.assertIn("3위) 대한항공 (003490)", msg)
            self.assertIn("안전현금 50% C4(MDD -7%대): 슬롯당 8.3%", msg)

    def test_daily_context_macro_refresh_intraday_closebet_and_kr_dispersion_guard(self) -> None:
        """Daily macro/oil refresher appends safely, 14:00 live check grades gaps/surges, and KR AI guard preserves dispersion."""
        import json
        import tempfile
        from datetime import datetime, timezone

        from refresh_daily_context import fetch_intraday_closebet_check, refresh_macro_and_oil_daily
        from telegram_cmd_bot import format_market_brief

        # 1) Macro/Oil refresher appends confirmed closes without overwriting history or leaking future bar
        with tempfile.TemporaryDirectory() as td:
            m_path = Path(td) / "macro_daily.json"
            o_path = Path(td) / "oil_wti_daily.json"
            m_path.write_text(json.dumps({"VIX": {"2026-12-18": 17.5}, "USDKRW": {"2026-12-18": 1340.0}}), encoding="utf-8")
            o_path.write_text(json.dumps({"WTI": {"2026-12-18": 81.0}}), encoding="utf-8")

            # Timestamps: 2026-12-21 15:00 UTC (before 16:05 EST -> US Dec 21 excluded, KRW Dec 21 included!)
            ts_dec18 = int(datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc).timestamp())
            ts_dec21 = int(datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc).timestamp())

            def _fake_macro_fetcher(yf_sym: str, range_str: str):
                return {
                    "chart": {
                        "result": [{
                            "timestamp": [ts_dec18, ts_dec21],
                            "indicators": {"quote": [{"close": [20.0, 22.0]}]},
                        }]
                    }
                }

            res = refresh_macro_and_oil_daily(
                macro_path=m_path,
                oil_path=o_path,
                now_utc=datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc),
                fetcher=_fake_macro_fetcher,
            )
            self.assertTrue(res["ok"])
            m_after = json.loads(m_path.read_text(encoding="utf-8"))
            self.assertIn("2026-12-21", m_after["USDKRW"])
            self.assertNotIn("2026-12-21", m_after["VIX"])  # US unfinished bar excluded!
            self.assertAlmostEqual(m_after["VIX"]["2026-12-18"], 17.5)  # History preserved!

            # 2) Intraday 14:00 close-bet live grader: PASS vs BLOCKED_M2 vs BLOCKED_ALL
            def _fake_live(yf_sym: str, range_str: str):
                table = {
                    "180640.KS": (10000.0, 10100.0, 10200.0),  # gap +1%, day +2% -> PASS
                    "068270.KS": (10000.0, 10350.0, 10380.0),  # gap +3.5% -> BLOCKED_M2
                    "031980.KQ": (10000.0, 10200.0, 10650.0),  # day +6.5% -> BLOCKED_ALL
                }
                pc, op, lp = table[yf_sym]
                return {
                    "chart": {
                        "result": [{
                            "meta": {"regularMarketPrice": lp, "chartPreviousClose": pc},
                            "timestamp": [ts_dec18, ts_dec21],
                            "indicators": {"quote": [{"open": [pc, op], "close": [pc, lp]}]},
                        }]
                    }
                }

            cands = [
                {"symbol": "180640", "name": "한진칼", "exchange": "KOSPI", "last_close": 10000.0, "vol_ratio": 1.2, "note": "테스트"},
                {"symbol": "068270", "name": "셀트리온", "exchange": "KOSPI", "last_close": 10000.0, "vol_ratio": 1.2, "note": "테스트"},
                {"symbol": "031980", "name": "피에스케이홀딩스", "exchange": "KOSDAQ", "last_close": 10000.0, "vol_ratio": 1.2, "note": "테스트"},
            ]
            graded = fetch_intraday_closebet_check(cands, market="KR", fetcher=_fake_live)
            by_s = {x["symbol"]: x for x in graded}
            self.assertEqual(by_s["180640"]["status"], "PASS")
            self.assertEqual(by_s["068270"]["status"], "BLOCKED_M2")
            self.assertEqual(by_s["031980"]["status"], "BLOCKED_ALL")

            # Verify kr_closebet slot renders live intraday check section cleanly
            fake_state = {
                "market_status": {
                    "KR": {
                        "as_of_date": "2026-12-21",
                        "regime_label": "횡보·전환장 (SIDEWAYS)",
                        "size_pct": 50,
                        "bench_close": 5290.34,
                        "bench_vs_ma20_pct": 2.78,
                        "breadth_ma20_pct": 72.6,
                        "watch_near": cands,
                        "channel_watch": [],
                    }
                },
                "books": {
                    "KR_M2_챔피언_바닥V2_집중3슬롯": {
                        "book_name": "KR_M2_챔피언_바닥V2_집중3슬롯",
                        "market": "KR",
                        "policy": {"max_positions": 3},
                        "equity_history": [{"date": "2026-12-18"}, {"date": "2026-12-21"}],
                        "pending_buys": [],
                    }
                },
            }
            msg = format_market_brief(
                fake_state,
                "KR",
                slot="kr_closebet",
                macro_path=None,
                theme_json_path=Path(td) / "none.json",
                ops_state_path=Path(td) / "no_ops.json",
                include_intraday_live=True,
                intraday_checker=lambda pool, market="KR": fetch_intraday_closebet_check(pool, market=market, fetcher=_fake_live),
            )
            self.assertIn("14:00 장중 실시간 시가갭·급등 자동 판정", msg)
            self.assertIn("종가배팅 진입 가능", msg)
            self.assertIn("보수 차단", msg)
            self.assertIn("추격 차단", msg)

    def test_sector_surge_outlook_and_engines_zero_lookahead(self):
        from sector_surge_study import (
            build_four_surge_engines,
            compute_causal_sector_outlook,
            run_surge_portfolio_backtest,
        )

        p1 = _make_synthetic_panel(market="KR", n_days=340, n_syms=6, seed=77)
        p2 = _make_synthetic_panel(market="KR", n_days=340, n_syms=6, seed=77)
        t0 = 280
        # Mutate all prices & volumes strictly AFTER t0
        p2.open[t0 + 1 :, :] *= 1.85
        p2.high[t0 + 1 :, :] *= 2.10
        p2.low[t0 + 1 :, :] *= 0.65
        p2.close[t0 + 1 :, :] *= 1.95
        p2.volume[t0 + 1 :, :] *= 4.50
        p2.bench_close[t0 + 1 :] *= 0.55

        smap = {s: ("SEC_A" if i < 3 else "SEC_B") for i, s in enumerate(p1.symbols)}
        T, N = p1.close.shape
        fp1 = {
            "has_fund": np.ones((T, N)),
            "op_growth": np.full((T, N), 0.25),
            "roe": np.full((T, N), 0.15),
            "op_profitable": np.ones((T, N)),
            "turnaround": np.zeros((T, N)),
        }
        fp2 = {k: v.copy() for k, v in fp1.items()}
        fp2["op_growth"][t0 + 1 :, :] = -0.90
        fp2["op_profitable"][t0 + 1 :, :] = 0.0

        sc1 = compute_causal_sector_outlook(p1, smap, fp1)
        sc2 = compute_causal_sector_outlook(p2, smap, fp2)
        np.testing.assert_allclose(sc1["outlook_score"][: t0 + 1], sc2["outlook_score"][: t0 + 1], equal_nan=True)
        np.testing.assert_allclose(sc1["sym_sector_score"][: t0 + 1], sc2["sym_sector_score"][: t0 + 1], equal_nan=True)

        e1 = build_four_surge_engines(p1, sc1, fp1)
        e2 = build_four_surge_engines(p2, sc2, fp2)
        for ek in ("E1", "E2", "E3", "E4", "fund_ok"):
            np.testing.assert_array_equal(e1[ek][: t0 + 1], e2[ek][: t0 + 1])

        # Portfolio backtest sanity on synthetic panel
        bt = run_surge_portfolio_backtest(p1, smap, sc1, e1, p1.dates[260], p1.dates[330])
        self.assertIn("total_return_pct", bt)
        self.assertIn("baggers_50pct", bt)

    def test_earnings_improvement_and_top_score_zero_lookahead(self):
        from earnings_surge_top_study import (
            build_causal_earnings_improvement_panel,
            compute_causal_top_exhaustion_score,
        )

        p1 = _make_synthetic_panel(market="KR", n_days=320, n_syms=3, seed=88)
        p2 = _make_synthetic_panel(market="KR", n_days=320, n_syms=3, seed=88)
        t0 = 260
        p2.open[t0 + 1 :, :] *= 1.9
        p2.high[t0 + 1 :, :] *= 2.2
        p2.low[t0 + 1 :, :] *= 0.6
        p2.close[t0 + 1 :, :] *= 2.0
        p2.volume[t0 + 1 :, :] *= 5.0

        d_early = p1.dates[50]
        d_mid = p1.dates[180]
        d_future = p1.dates[t0 + 10]
        raw_f = {
            p1.symbols[0]: {  # Improving profitable company
                "dart_records": [
                    {"effective_date": d_early, "year": 2024, "reprt_code": "11014", "revenue": 100.0, "net_income": 10.0, "equity": 200.0},
                    {"effective_date": d_mid, "year": 2025, "reprt_code": "11014", "revenue": 140.0, "net_income": 18.0, "equity": 230.0},
                    {"effective_date": d_future, "year": 2026, "reprt_code": "11014", "revenue": 50.0, "net_income": -50.0, "equity": 150.0},
                ]
            },
            p1.symbols[1]: {  # Loss-making company -> MUST be excluded!
                "dart_records": [
                    {"effective_date": d_early, "year": 2024, "reprt_code": "11014", "revenue": 100.0, "net_income": -20.0, "equity": 100.0},
                    {"effective_date": d_mid, "year": 2025, "reprt_code": "11014", "revenue": 120.0, "net_income": -5.0, "equity": 95.0},
                ]
            },
            p1.symbols[2]: {"dart_records": []},
        }
        ep1 = build_causal_earnings_improvement_panel(p1, raw_f)
        ep2 = build_causal_earnings_improvement_panel(p2, raw_f)
        # Future loss filing at d_future must NOT be visible at t0!
        self.assertEqual(ep1["strict_profitable"][t0, 0], 1.0)
        self.assertEqual(ep1["improving"][t0, 0], 1.0)
        self.assertAlmostEqual(ep1["profit_yoy"][t0, 0], 0.80, places=5)
        # Loss-maker SYM1 must be strictly excluded even if revenue grew
        self.assertEqual(ep1["strict_profitable"][t0, 1], 0.0)
        self.assertEqual(ep1["improving"][t0, 1], 0.0)
        # Future filing becomes visible strictly on/after d_future
        self.assertEqual(ep1["strict_profitable"][t0 + 10, 0], 0.0)

        T, N = p1.close.shape
        fp_dummy = {"pbr": np.full((T, N), 1.5)}
        ts1 = compute_causal_top_exhaustion_score(p1, ep1, fp_dummy)
        ts2 = compute_causal_top_exhaustion_score(p2, ep2, fp_dummy)
        np.testing.assert_allclose(ts1["top_score"][: t0 + 1], ts2["top_score"][: t0 + 1], equal_nan=True)

        # KRX Investment-Warning vertical spike (15d +110%) MUST flag krx_warning_risk=True & bump stretch score
        p_spike = _make_synthetic_panel(market="KR", n_days=120, n_syms=2, seed=99)
        p_spike.close[:, :] = 3000.0
        p_spike.high[:, :] = 3050.0
        p_spike.low[:, :] = 2950.0
        p_spike.close[100:, 0] = 6200.0  # +106.7% vertical surge inside 15d!
        p_spike.high[100:, 0] = 6300.0
        ep_s = {k: np.zeros((120, 2)) for k in ("has_data", "strict_profitable", "profit_yoy", "rev_yoy", "improving", "accelerating", "slowing")}
        ts_s = compute_causal_top_exhaustion_score(p_spike, ep_s, {"pbr": np.full((120, 2), 1.5)})
        self.assertTrue(bool(ts_s["krx_warning_risk"][105, 0]))
        self.assertFalse(bool(ts_s["krx_warning_risk"][105, 1]))
        self.assertGreaterEqual(float(ts_s["p_stretch"][105, 0]), 25.0)

    def test_telegram_briefing_includes_surge_radar_and_top_score(self):
        import json
        import tempfile
        from telegram_cmd_bot import format_market_brief, format_surge_reply

        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "earnings_top_study.json"
            sp.write_text(
                json.dumps({
                    "as_of_date": "2026-12-18",
                    "markets": {
                        "KR": {
                            "candidates": [
                                {
                                    "name": "한국전자인증", "symbol": "041460", "sector": "사이버보안·AI SW",
                                    "sector_score": 84.3, "engines": "E1", "close": 5460.0, "stop_loss": 4641.0,
                                    "profit_yoy_pct": 40.5, "rev_yoy_pct": 17.7, "top_score": 27.0,
                                }
                            ]
                        },
                        "US": {"candidates": []},
                    },
                    "benchmark_top_status": [
                        {"market": "KR", "name": "지니언스", "symbol": "263860", "top_score": 54.0, "dd_52w_pct": -16.5}
                    ],
                }),
                encoding="utf-8",
            )
            fake_state = {
                "market_status": {
                    "KR": {
                        "as_of_date": "2026-12-18", "regime_label": "횡보·전환장 (SIDEWAYS)",
                        "size_pct": 50, "bench_close": 5150.0, "breadth_ma20_pct": 70.0,
                        "bench_vs_ma20_pct": 1.2, "bench_vs_ma60_pct": 2.4, "reason": "테스트 장세",
                        "oos_days": 0, "oos_target": 60,
                    }
                },
                "books": {
                    "KR_M2_챔피언_바닥V2_집중3슬롯": {
                        "book_name": "KR_M2_챔피언_바닥V2_집중3슬롯", "market": "KR",
                        "policy": {"max_positions": 3}, "equity_history": [], "pending_buys": [],
                    }
                },
            }
            msg = format_market_brief(
                fake_state, "KR", slot="kr_close",
                macro_path=None, theme_json_path=Path(td) / "no.json",
                ops_state_path=Path(td) / "no_ops.json", surge_json_path=sp,
            )
            self.assertIn("흑자·실적개선 급등초입 레이더", msg)
            self.assertIn("한국전자인증", msg)
            self.assertIn("압축돌파초입", msg)
            self.assertIn("산업전망 84점", msg)
            self.assertIn("지니언스", msg)
            self.assertIn("꼭지위험 🟡54점", msg)
            s_rep = format_surge_reply(sp)
            self.assertIn("한국전자인증", s_rep)

    def test_index_channel_gate_zero_lookahead_and_telegram_lines(self):
        from index_channel_gate import compute_index_channel_matrix

        n = 180
        ds = [f"2026-01-{i+1:02d}" if i < 28 else f"2026-{(i//28)+1:02d}-{(i%28)+1:02d}" for i in range(n)]
        rng = np.random.default_rng(123)
        c1 = 100.0 * np.exp(np.cumsum(rng.normal(0.0002, 0.01, size=n)))
        c2 = c1.copy()
        t0 = 140
        c2[t0 + 1 :] *= 1.75
        st1 = compute_index_channel_matrix(ds, c1, c1 * 1.01, c1 * 0.99)
        st2 = compute_index_channel_matrix(ds, c2, c2 * 1.01, c2 * 0.99)
        np.testing.assert_allclose(st1["pos60"][: t0 + 1], st2["pos60"][: t0 + 1], equal_nan=True)
        np.testing.assert_allclose(st1["mults"][: t0 + 1], st2["mults"][: t0 + 1], equal_nan=True)
        self.assertEqual(st1["regimes"][: t0 + 1], st2["regimes"][: t0 + 1])
        self.assertEqual(st1["zones"][: t0 + 1], st2["zones"][: t0 + 1])

    def test_reversal_channel_state_zero_lookahead_and_5state_telegram(self):
        import json
        import tempfile
        from index_channel_gate import format_index_channel_telegram_lines
        from reversal_channel_test import compute_reversal_channel_state

        n = 160
        ds = [f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}" for i in range(n)]
        rng = np.random.default_rng(77)
        c1 = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.008, size=n)))
        c2 = c1.copy()
        t0 = 125
        c2[t0 + 1 :] *= 1.80
        r1 = compute_reversal_channel_state(ds, c1, c1 * 1.01, c1 * 0.99)
        r2 = compute_reversal_channel_state(ds, c2, c2 * 1.01, c2 * 0.99)
        np.testing.assert_allclose(r1["pos60"][: t0 + 1], r2["pos60"][: t0 + 1], equal_nan=True)
        np.testing.assert_allclose(r1["mults_strict"][: t0 + 1], r2["mults_strict"][: t0 + 1], equal_nan=True)
        np.testing.assert_allclose(r1["mults_overlay"][: t0 + 1], r2["mults_overlay"][: t0 + 1], equal_nan=True)
        self.assertEqual(r1["regimes"][: t0 + 1], r2["regimes"][: t0 + 1])
        self.assertEqual(r1["states"][: t0 + 1], r2["states"][: t0 + 1])

        # Synthetic flat channel followed by sharp UP_REVERSAL breakout vs DOWN_REVERSAL breakdown
        c_up = np.full(140, 100.0) + np.sin(np.arange(140) * 0.4) * 1.5
        c_up[-1] = 112.0
        st_up = compute_reversal_channel_state(ds[:140], c_up, c_up * 1.005, c_up * 0.995)
        self.assertEqual(st_up["states"][-1], "UP_REVERSAL")
        self.assertEqual(st_up["regimes"][-1], "BULL")
        self.assertAlmostEqual(float(st_up["mults_strict"][-1]), 1.00)
        self.assertAlmostEqual(float(st_up["mults_overlay"][-1]), 1.10)

        c_dn = np.full(140, 100.0) + np.sin(np.arange(140) * 0.4) * 1.5
        c_dn[-1] = 88.0
        st_dn = compute_reversal_channel_state(ds[:140], c_dn, c_dn * 1.005, c_dn * 0.995)
        self.assertEqual(st_dn["states"][-1], "DOWN_REVERSAL")
        self.assertEqual(st_dn["regimes"][-1], "BEAR")
        self.assertAlmostEqual(float(st_dn["mults_strict"][-1]), 0.00)
        self.assertAlmostEqual(float(st_dn["mults_overlay"][-1]), 0.00)

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "indices_daily.json"
            bars_up = {ds[i]: {"c": float(c_up[i]), "h": float(c_up[i] * 1.005), "l": float(c_up[i] * 0.995)} for i in range(140)}
            bars_dn = {ds[i]: {"c": float(c_dn[i]), "h": float(c_dn[i] * 1.005), "l": float(c_dn[i] * 0.995)} for i in range(140)}
            p.write_text(
                json.dumps({"indices": {"SP500": {"bars": bars_up}, "NASDAQ": {"bars": bars_dn}}}),
                encoding="utf-8",
            )
            lines = format_index_channel_telegram_lines("US", path=p)
            joined = "\n".join(lines)
            self.assertIn("🚀상승반전돌파", joined)
            self.assertIn("💥하락반전이탈", joined)
            self.assertIn("단기(20일) 지지", joined)
            self.assertIn("추세(60일) 하단", joined)
            self.assertIn("🟢매매 안정권", joined)
            self.assertIn("🔴매매 금지권", joined)

    def test_data_lab_6books_decision_ledger_and_ai_ops_fixes(self):
        import json
        import tempfile
        from data_lab import (
            LAB_SPECS,
            format_data_lab_telegram_summary,
            grade_ledger_outcomes,
            run_causal_warmup_baseline,
            run_data_lab,
        )
        from telegram_cmd_bot import handle_authorized_command

        p_kr = _make_synthetic_panel("KR", n_days=220, n_syms=12, seed=21)
        p_us = _make_synthetic_panel("US", n_days=220, n_syms=12, seed=22)
        meta_kr = {s: {"name": f"종목{i}", "tier": "대형우량주", "exchange": "KOSPI"} for i, s in enumerate(p_kr.symbols)}
        meta_us = {s: {"name": s, "tier": "주도주", "exchange": "US"} for s in p_us.symbols}

        with tempfile.TemporaryDirectory() as td:
            lab_dir = Path(td) / "data-lab"
            self.assertEqual(len(LAB_SPECS), 14)
            wres = run_causal_warmup_baseline(
                lab_dir=lab_dir,
                warmup_days=20,
                markets=("KR", "US"),
                panels_override={"KR": (p_kr, meta_kr), "US": (p_us, meta_us)},
                use_ai_boosters=False,
                write_report=False,
            )
            self.assertTrue(wres["ok"])
            self.assertTrue((lab_dir / "warmup_baseline.json").exists())

            res1 = run_data_lab(
                lab_dir=lab_dir,
                markets=("KR", "US"),
                warmup_days=15,
                panels_override={"KR": (p_kr, meta_kr), "US": (p_us, meta_us)},
                use_ai_boosters=False,
            )
            self.assertTrue(res1["ok"])
            st = json.loads((lab_dir / "lab_state.json").read_text(encoding="utf-8"))
            self.assertEqual(set(st["books"].keys()), set(LAB_SPECS.keys()))
            self.assertEqual(res1["stepped_days"], {"KR": 15, "US": 15})

            # Idempotency check: re-running on identical panels must step 0 days & add 0 duplicate rows
            res2 = run_data_lab(
                lab_dir=lab_dir,
                markets=("KR", "US"),
                warmup_days=0,
                panels_override={"KR": (p_kr, meta_kr), "US": (p_us, meta_us)},
                use_ai_boosters=False,
            )
            self.assertEqual(res2["stepped_days"], {"KR": 0, "US": 0})
            self.assertEqual(res2["new_ledger_added"], 0)
            self.assertEqual(res2["total_ledger_records"], res1["total_ledger_records"])

            # Strict causal grading check: last bar cannot have graded_5d/10d/20d, while older bar can
            test_rows = [
                {"market": "KR", "date": p_kr.dates[-1], "symbol": p_kr.symbols[0], "ref_close": float(p_kr.close[-1, 0]), "graded_5d": False, "graded_10d": False, "graded_20d": False},
                {"market": "KR", "date": p_kr.dates[-15], "symbol": p_kr.symbols[0], "ref_close": float(p_kr.close[-15, 0]), "graded_5d": False, "graded_10d": False, "graded_20d": False},
            ]
            grade_ledger_outcomes(test_rows, {"KR": p_kr})
            self.assertFalse(test_rows[0]["graded_5d"])
            self.assertFalse(test_rows[0]["graded_10d"])
            self.assertTrue(test_rows[1]["graded_5d"])
            self.assertTrue(test_rows[1]["graded_10d"])
            self.assertFalse(test_rows[1]["graded_20d"])

            # Telegram summary formatting & /lab command routing check
            txt = format_data_lab_telegram_summary(lab_dir, compact=False)
            self.assertIn("JEV Data-Lab v2", txt)
            self.assertIn("LAB_KR_PULLBACK_DIP", txt)
            self.assertIn("LAB_US_SHORT_SWING", txt)
            compact_txt = format_data_lab_telegram_summary(lab_dir, compact=True)
            self.assertIn("Data-Lab(12계좌·1달목표)", compact_txt)
            rep = handle_authorized_command(12345, "private", "/lab", allowed_chat_id=12345)
            self.assertIsNotNone(rep)
            self.assertIn("Data-Lab", rep)

    def test_telegram_card_blocks_and_daily_paper_close_report(self):
        import json
        import tempfile
        from telegram_cmd_bot import format_market_brief_blocks, handle_authorized_command

        fake_state = {
            "market_status": {
                "KR": {
                    "as_of_date": "2026-12-22", "regime_label": "하락장 (BEAR)", "size_pct": 0,
                    "bench_close": 5177.4, "bench_vs_ma20_pct": 0.5, "breadth_ma20_pct": 60.0,
                    "watch_near": [{"symbol": "138040", "name": "메리츠금융지주", "last_close": 126700.0, "vol_ratio": 1.3, "fund_verdict": "흑자우량"}],
                    "channel_watch": [],
                },
                "US": {
                    "as_of_date": "2026-12-21", "regime_label": "상승장 (BULL)", "size_pct": 100,
                    "bench_close": 731.5, "bench_vs_ma20_pct": 1.8, "breadth_ma20_pct": 70.0,
                    "watch_near": [],
                    "channel_watch": [{"symbol": "LLY", "name": "LLY", "last_close": 1315.0, "lower": 1380.0, "upper": 1549.0, "zone": "저점매수권"}],
                },
            },
            "books": {
                "KR_M2_챔피언_바닥V2_집중3슬롯": {
                    "book_name": "KR_M2_챔피언_바닥V2_집중3슬롯", "market": "KR", "initial_cash": 30000000.0,
                    "policy": {"max_positions": 3}, "positions": {}, "closed_trades": [], "pending_buys": [],
                    "equity_history": [{"date": "2026-12-22", "equity": 30000000.0}],
                },
                "US_M2_챔피언_RS돌파_집중3슬롯": {
                    "book_name": "US_M2_챔피언_RS돌파_집중3슬롯", "market": "US", "initial_cash": 20000.0,
                    "policy": {"max_positions": 3}, "positions": {}, "closed_trades": [], "pending_buys": [],
                    "equity_history": [{"date": "2026-12-21", "equity": 20000.0}],
                },
            },
        }
        with tempfile.TemporaryDirectory() as td:
            p_st = Path(td) / "state.json"
            p_st.write_text(json.dumps(fake_state), encoding="utf-8")
            # Pre-market slot -> 4 cards (Conclusion + Core TOP 3 + Surge/Flow TOP 3 + W-Bottom TOP 3)
            b_pre = format_market_brief_blocks(fake_state, "KR", slot="kr_pre", macro_path=None, theme_json_path=Path(td) / "no.json", ops_state_path=Path(td) / "no.json", surge_json_path=Path(td) / "no.json", w_json_path=Path(td) / "no_w.json", lab_dir=Path(td) / "no_lab")
            self.assertEqual(len(b_pre), 4)
            self.assertIn("[1/4 오늘 결론", b_pre[0])
            self.assertIn("[2/4 매수권 & 최선호 TOP 3", b_pre[1])
            self.assertIn("[3/4 급등초입 · 수급 TOP 3", b_pre[2])
            self.assertIn("[4/4 W자 쌍바닥 턴 TOP 3", b_pre[3])

            # Post-close slots (kr_close & us_morning) -> 5 cards including daily PAPER result report!
            b_kr = format_market_brief_blocks(fake_state, "KR", slot="kr_close", macro_path=None, theme_json_path=Path(td) / "no.json", ops_state_path=Path(td) / "no.json", surge_json_path=Path(td) / "no.json", w_json_path=Path(td) / "no_w.json", lab_dir=Path(td) / "no_lab")
            b_us = format_market_brief_blocks(fake_state, "US", slot="us_morning", macro_path=None, theme_json_path=Path(td) / "no.json", ops_state_path=Path(td) / "no.json", surge_json_path=Path(td) / "no.json", w_json_path=Path(td) / "no_w.json", lab_dir=Path(td) / "no_lab")
            self.assertEqual(len(b_kr), 5)
            self.assertEqual(len(b_us), 5)
            self.assertIn("[5/5 모의투자 마감 보고 · 한국장]", b_kr[4])
            self.assertIn("[5/5 모의투자 마감 보고 · 미국장]", b_us[4])

            rep = handle_authorized_command(12345, "private", "/paper", allowed_chat_id=12345, paper_state_path=p_st)
            self.assertIsNotNone(rep)
            self.assertIn("모의투자 마감 보고 · 한국장", rep)
            self.assertIn("모의투자 마감 보고 · 미국장", rep)

    def test_news_catalyst_scoring_bad_news_block_and_surge_radar_display(self):
        import json
        import tempfile
        from datetime import datetime, timezone
        from news_catalyst import parse_rss_items, score_news_items
        from telegram_cmd_bot import load_surge_radar_lines

        # 1. Critical KR bad news -> strict bad_news_block
        bad_res = score_news_items(
            [{"title": "[공시] 주요사항보고서(유상증자 결정)", "source": "dart"}],
            market="KR",
        )
        self.assertTrue(bad_res["bad_news_block"])
        self.assertLessEqual(bad_res["news_score"], -25)
        self.assertEqual(bad_res["catalyst_label"], "🚫악재차단")

        # 2. Strong KR catalyst -> positive score + headline
        good_res = score_news_items(
            [{"title": "체코 원전 대형 수주 및 공급계약 체결", "source": "rss"}],
            market="KR",
        )
        self.assertFalse(good_res["bad_news_block"])
        self.assertGreaterEqual(good_res["news_score"], 10)
        self.assertIn("호재", good_res["catalyst_label"])

        # 3. US critical bad vs good catalyst
        us_bad = score_news_items([{"title": "Company faces SEC investigation over accounting fraud", "source": "rss"}], market="US")
        self.assertTrue(us_bad["bad_news_block"])
        us_good = score_news_items([{"title": "Stock surges on major contract and raises guidance", "source": "rss"}], market="US")
        self.assertFalse(us_good["bad_news_block"])
        self.assertGreaterEqual(us_good["news_score"], 10)

        # 4. RSS XML parser respects 72h freshness window
        now_u = datetime(2026, 12, 23, 1, 0, tzinfo=timezone.utc)
        xml = (
            "<rss><channel>"
            "<item><title>Fresh Nuclear Power Contract Deal - News</title><pubDate>Tue, 22 Dec 2026 20:00:00 GMT</pubDate></item>"
            "<item><title>Old Stale Article - News</title><pubDate>Tue, 10 Dec 2026 10:00:00 GMT</pubDate></item>"
            "</channel></rss>"
        )
        parsed = parse_rss_items(xml, max_age_hours=72.0, now_utc=now_u)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["title"], "Fresh Nuclear Power Contract Deal")

        # 5. Telegram load_surge_radar_lines hides bad_news_block & shows catalyst headline
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "earnings_top_study.json"
            sp.write_text(
                json.dumps({
                    "as_of_date": "2026-12-22",
                    "markets": {
                        "KR": {
                            "candidates": [
                                {
                                    "name": "악재종목", "symbol": "999999", "sector": "기타", "sector_score": 80.0,
                                    "engines": "E4", "close": 10000.0, "stop_loss": 8500.0, "profit_yoy_pct": 50.0,
                                    "top_score": 10.0, "bad_news_block": True, "news_score": -30, "news_label": "🚫악재차단",
                                },
                                {
                                    "name": "두산에너빌리티", "symbol": "034020", "sector": "전력·원전·신재생",
                                    "sector_score": 36.9, "short_theme_heat": 86.8, "eff_sector_score": 86.8,
                                    "engines": "E4", "close": 51200.0, "stop_loss": 43520.0,
                                    "profit_yoy_pct": 97.5, "rev_yoy_pct": 10.1, "top_score": 23.0,
                                    "bad_news_block": False, "news_score": 10, "news_label": "🟢호재",
                                    "news_headline": "체코 원전 재편 두산 수주 새 판 열린다",
                                },
                            ]
                        }
                    },
                    "benchmark_top_status": [],
                }),
                encoding="utf-8",
            )
            _, lines = load_surge_radar_lines("KR", surge_json_path=sp, top_n=3)
            joined = "\n".join(lines)
            self.assertNotIn("악재종목", joined)
            self.assertIn("두산에너빌리티", joined)
            self.assertIn("테마열기 87점", joined)
            self.assertIn("📰 🟢호재(+10)", joined)
            self.assertIn("체코 원전 재편", joined)

    def test_rotation_prelaunch_scanner_and_1430_schedule(self):
        import json
        import tempfile
        from rotation_prelaunch import format_rotation_prelaunch_lines, format_rotation_reply, scan_market_rotation_and_prelaunch
        from telegram_cmd_bot import handle_authorized_command

        panel = _make_synthetic_panel("KR", n_days=150, n_syms=6, seed=31)
        panel.close[-20:, 0] = np.linspace(10000.0, 13600.0, 20)
        panel.high[-20:, 0] = panel.close[-20:, 0] * 1.01
        panel.low[-20:, 0] = panel.close[-20:, 0] * 0.99
        for j in (1, 2):
            panel.close[-25:, j] = 20000.0 + np.linspace(-100.0, 200.0, 25)
            panel.high[-25:, j] = panel.close[-25:, j] * 1.015
            panel.low[-25:, j] = panel.close[-25:, j] * 0.985
        meta = {s: {"name": f"원전전력{i}", "exchange": "KOSPI", "tier": "대형우량주"} for i, s in enumerate(panel.symbols)}
        raw_fund = {
            s: {
                "dart_records": [
                    {"effective_date": panel.dates[10], "year": 2024, "reprt_code": "11014", "revenue": 100.0, "net_income": 10.0, "equity": 200.0},
                    {"effective_date": panel.dates[60], "year": 2025, "reprt_code": "11014", "revenue": 130.0, "net_income": 16.0, "equity": 220.0},
                ]
            }
            for s in panel.symbols
        }
        def fake_live(yf_sym: str):
            if yf_sym.startswith(panel.symbols[1]):
                return (23600.0, 18.0, 18.5)
            return (20160.0, 0.8, 1.2)

        res = scan_market_rotation_and_prelaunch(panel, meta, raw_fund, check_live=True, max_intraday_ret_pct=5.0, live_fetcher=fake_live)
        rot_syms = {x["symbol"] for x in res["rotation_laggards"]}
        excl_syms = {x["symbol"] for x in res["already_surged_excluded"]}
        self.assertNotIn(panel.symbols[1], rot_syms)
        self.assertIn(panel.symbols[1], excl_syms)

        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "rot.json"
            jp.write_text(json.dumps({"markets": {"KR": res, "US": {"rotation_laggards": [], "prelaunch_coiled": []}}}), encoding="utf-8")
            lns = format_rotation_prelaunch_lines("KR", json_path=jp)
            self.assertTrue(any("순환매 대기 후발주" in x for x in lns))
            rep_txt = format_rotation_reply(json_path=jp)
            self.assertIn("순환매", rep_txt)
        cmd_rep = handle_authorized_command(12345, "private", "/next", allowed_chat_id=12345)
        self.assertIsNotNone(cmd_rep)
        self.assertIn("순환매", cmd_rep)

    def test_pick_tracker_record_grade_and_pattern_extraction(self):
        import json
        import tempfile
        from pick_tracker import format_pick_tracker_telegram, run_pick_tracker
        from telegram_cmd_bot import handle_authorized_command

        p_kr = _make_synthetic_panel("KR", n_days=140, n_syms=4, seed=41)
        p_us = _make_synthetic_panel("US", n_days=140, n_syms=4, seed=42)
        # Pick date = 6 trading days before the end so 1d, 3d, 5d are graded (10d stays False = zero look-ahead!)
        d_pick = p_kr.dates[-7]
        p_kr.close[-6:, 0] = p_kr.close[-7, 0] * np.array([1.03, 1.05, 1.08, 1.10, 1.12, 1.15])
        p_kr.high[-6:, 0] = p_kr.close[-6:, 0] * 1.02
        p_kr.low[-6:, 0] = p_kr.close[-6:, 0] * 0.99

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            sj = tdp / "surge.json"
            rj = tdp / "rot.json"
            sj.write_text(
                json.dumps({
                    "as_of_date": d_pick,
                    "markets": {
                        "KR": {
                            "as_of_date": d_pick,
                            "candidates": [
                                {
                                    "symbol": p_kr.symbols[0], "name": "급등주A", "tier": "중소형주",
                                    "sector": "전력", "engines": "E1", "eff_sector_score": 85.0,
                                    "close": float(p_kr.close[-7, 0]), "top_score": 15.0,
                                    "news_score": 15, "profit_yoy_pct": 120.0, "bad_news_block": False,
                                },
                                {
                                    "symbol": p_kr.symbols[1], "name": "급등주B", "tier": "중소형주",
                                    "sector": "전력", "engines": "E1", "eff_sector_score": 82.0,
                                    "close": float(p_kr.close[-7, 1]), "top_score": 18.0,
                                    "news_score": 10, "profit_yoy_pct": 80.0, "bad_news_block": False,
                                },
                            ],
                        },
                        "US": {"as_of_date": p_us.dates[-1], "candidates": []},
                    },
                }),
                encoding="utf-8",
            )
            rj.write_text(json.dumps({"markets": {"KR": {"as_of_date": d_pick, "rotation_laggards": [], "prelaunch_coiled": []}, "US": {"as_of_date": p_us.dates[-1], "rotation_laggards": [], "prelaunch_coiled": []}}}), encoding="utf-8")

            res1 = run_pick_tracker(
                tracker_dir=tdp / "pt",
                surge_json=sj,
                rotation_json=rj,
                panels_override={"KR": p_kr, "US": p_us},
            )
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["added_picks"], 2)
            self.assertEqual(res1["summary"]["graded_5d"], 2)
            self.assertEqual(res1["summary"]["graded_10d"], 0)
            self.assertGreater(len(res1["summary"]["top_patterns"]), 0)

            # Idempotency check
            res2 = run_pick_tracker(
                tracker_dir=tdp / "pt",
                surge_json=sj,
                rotation_json=rj,
                panels_override={"KR": p_kr, "US": p_us},
            )
            self.assertEqual(res2["added_picks"], 0)
            self.assertEqual(res2["total_picks"], 2)

            txt = format_pick_tracker_telegram(tdp / "pt", compact=False)
            self.assertIn("고상승률 조건 랭킹", txt)
            self.assertIn("급등주A", txt)
            cmd_r = handle_authorized_command(12345, "private", "/picks", allowed_chat_id=12345)
            self.assertIsNotNone(cmd_r)
            self.assertIn("Pick Tracker", cmd_r)

    def test_telegram_toss_invest_deep_links_and_inline_buttons(self):
        from telegram_cmd_bot import (
            build_toss_inline_keyboard,
            build_toss_stock_url,
            render_telegram_html_with_toss_links,
        )

        self.assertEqual(build_toss_stock_url("034020", "KR"), "https://www.tossinvest.com/stocks/A034020")
        self.assertEqual(build_toss_stock_url("NVDA", "US"), "https://www.tossinvest.com/stocks/NVDA")
        self.assertEqual(build_toss_stock_url("BRK-B", "US"), "https://www.tossinvest.com/stocks/BRK.B")

        sample = (
            "🚀 [3/3 급등초입·순환매·내일유망주 · 한국장]\n"
            "• 마크로젠 (038290) 21,000원 [중소형·압축돌파 · 꼭지 <40 & 실적 +80%]\n"
            "• 두산에너빌리티(034020) 50,400원 [대하락바닥반전]\n"
            "• [US·SURGE] VST(VST) 2026-12-18 → +6.46%\n"
            "1) ARM $145.20 — 반도체\n"
            "• 거시위험: 유가WTI $68.20 · SOXX $215.30 · 하락장(BEAR) · 모드(PAPER)"
        )
        html_out, stocks = render_telegram_html_with_toss_links(sample)
        self.assertIn('<a href="https://www.tossinvest.com/stocks/A038290">마크로젠 (038290)</a>', html_out)
        self.assertIn('<a href="https://www.tossinvest.com/stocks/A034020">두산에너빌리티(034020)</a>', html_out)
        self.assertIn('<a href="https://www.tossinvest.com/stocks/VST">VST(VST)</a>', html_out)
        self.assertIn('<a href="https://www.tossinvest.com/stocks/ARM">ARM</a>', html_out)
        # HTML special chars escaped safely; macro/status tokens NOT linkified
        self.assertIn("&lt;40 &amp; 실적", html_out)
        syms = [s[1] for s in stocks]
        self.assertEqual(syms, ["038290", "034020", "VST", "ARM"])
        self.assertNotIn("BEAR", syms)
        self.assertNotIn("PAPER", syms)
        self.assertNotIn("WTI", syms)
        self.assertNotIn("SOXX", syms)

        kb = build_toss_inline_keyboard(stocks, max_buttons=8, cols=2)
        self.assertIsNotNone(kb)
        self.assertEqual(len(kb["inline_keyboard"]), 2)
        self.assertEqual(kb["inline_keyboard"][0][0]["url"], "https://www.tossinvest.com/stocks/A038290")
        self.assertEqual(kb["inline_keyboard"][1][1]["url"], "https://www.tossinvest.com/stocks/ARM")

    def test_us_to_kr_morning_bridge_bottom_leaders(self):
        import json
        import tempfile
        import numpy as np
        from data import MarketPanel
        from telegram_cmd_bot import handle_authorized_command
        from us_to_kr_morning_bridge import (
            format_morning_bridge_lines,
            scan_us_to_kr_morning_bridge,
        )

        # Synthetic 140-day US panel where VST & CEG (전력·원전) surge overnight (+7%, +5%)
        n_days = 140
        dates = [f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}" for i in range(n_days)]
        us_syms = ["VST", "CEG", "NVDA", "LLY"]
        us_c = np.full((n_days, 4), 100.0, dtype=np.float64)
        us_c[-1, 0] = 107.5  # VST +7.5%
        us_c[-1, 1] = 105.0  # CEG +5.0%
        us_c[-1, 2] = 99.0   # NVDA -1.0%
        us_c[-1, 3] = 99.5   # LLY -0.5%
        us_panel = MarketPanel(
            market="US",
            dates=dates,
            symbols=us_syms,
            seen_mask=np.ones(4, dtype=bool),
            open_=us_c.copy(),
            high=us_c * 1.01,
            low=us_c * 0.99,
            close=us_c,
            volume=np.full((n_days, 4), 1_000_000.0),
            bench_open=np.full(n_days, 500.0),
            bench_high=np.full(n_days, 505.0),
            bench_low=np.full(n_days, 498.0),
            bench_close=np.full(n_days, 503.0),
            bench_volume=np.full(n_days, 10_000_000.0),
        )

        # Synthetic 140-day KR panel:
        # 034020 (두산에너빌리티, 전력·원전): deep -35% pullback -> bottom bounce reclaiming MA20 with volume!
        # 267260 (HD현대일렉트릭, 전력·원전): already skyrocketed +180% at climax -> MUST be filtered out!
        # 010120 (LS ELECTRIC, 전력·원전): compressed tight base near MA20 -> passes!
        # 005930 (삼성전자, 반도체): different sector -> not mapped unless semi is hot
        kr_syms = ["034020", "267260", "010120", "005930"]
        rng = np.random.default_rng(7)
        wobble = 1.0 + rng.uniform(-0.012, 0.012, size=(n_days, 4))
        kr_c = np.full((n_days, 4), 50000.0, dtype=np.float64) * wobble
        # 034020: peaked at 80,000 -> dropped to 48,000 -> reclaiming MA20 at 51,500
        kr_c[:40, 0] = 80000.0 * wobble[:40, 0]
        kr_c[40:120, 0] = np.linspace(80000.0, 48000.0, 80) * wobble[40:120, 0]
        kr_c[120:-1, 0] = 49500.0 * wobble[120:-1, 0]
        kr_c[-1, 0] = 51200.0
        # 267260: parabolic rally (+200% in 20d -> overheated top!)
        kr_c[-25:, 1] = np.linspace(50000.0, 150000.0, 25)
        # 010120: compressed base in lower half of 60d range -> reclaiming MA20
        kr_c[60:110, 2] = 55000.0 * wobble[60:110, 2]
        kr_c[110:-1, 2] = 50000.0 * wobble[110:-1, 2]
        kr_c[-1, 2] = 50800.0
        kr_v = np.full((n_days, 4), 200_000.0, dtype=np.float64)
        kr_v[-1, 0] = 450_000.0  # volume ignition on bottom bounce
        kr_v[-1, 2] = 320_000.0
        kr_panel = MarketPanel(
            market="KR",
            dates=dates,
            symbols=kr_syms,
            seen_mask=np.ones(4, dtype=bool),
            open_=kr_c.copy(),
            high=kr_c * 1.01,
            low=kr_c * 0.99,
            close=kr_c,
            volume=kr_v,
            bench_open=np.full(n_days, 2500.0),
            bench_high=np.full(n_days, 2520.0),
            bench_low=np.full(n_days, 2490.0),
            bench_close=np.full(n_days, 2510.0),
            bench_volume=np.full(n_days, 10_000_000.0),
        )
        kr_meta = {
            "034020": {"name": "두산에너빌리티", "tier": "대형주"},
            "267260": {"name": "HD현대일렉트릭", "tier": "대형주"},
            "010120": {"name": "LS ELECTRIC", "tier": "대형주"},
            "005930": {"name": "삼성전자", "tier": "대형주"},
        }
        kr_fund = {
            s: {
                "dart_records": [
                    {"effective_date": dates[5], "year": 2025, "reprt_code": "11014", "revenue": 5000e9, "net_income": 500e9, "equity": 5000e9},
                    {"effective_date": dates[50], "year": 2026, "reprt_code": "11014", "revenue": 6500e9, "net_income": 900e9, "equity": 5500e9},
                ]
            }
            for s in kr_syms
        }
        res = scan_us_to_kr_morning_bridge(
            us_panel=us_panel,
            kr_panel=kr_panel,
            kr_meta=kr_meta,
            kr_raw_fund=kr_fund,
            us_news_map={"VST": {"news_score": 15, "headline": "Nuclear power deal"}},
            with_live_kr_news=False,
            top_n=3,
        )
        self.assertEqual(res["mapped_us_themes"][0]["id"], "POWER_NUCLEAR")
        syms = [x["symbol"] for x in res["top3_leaders"]]
        self.assertIn("034020", syms)
        self.assertIn("010120", syms)
        self.assertNotIn("267260", syms)  # parabolic overheated top must be excluded!

        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "bridge.json"
            jp.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
            lns = format_morning_bridge_lines(jp)
            txt = "\n".join(lns)
            self.assertIn("전력·원전·인프라", txt)
            self.assertIn("두산에너빌리티(034020)", txt)
            cmd_r = handle_authorized_command(12345, "private", "/morning", allowed_chat_id=12345)
            self.assertIsNotNone(cmd_r)

    def test_macro_crisis_radar_spike_ratio_and_offline_safety(self):
        from datetime import date
        from macro_crisis_radar import _score_axis_spike, evaluate_crisis_radar_for_date
        from telegram_cmd_bot import handle_authorized_command

        # 1) Equal saturated baseline (RSS 100-cap scenario: 85 vs 85) MUST produce 0 false alarm!
        spk_flat, sc_flat = _score_axis_spike(85, 85, recent_days=3, base_days=3)
        self.assertAlmostEqual(spk_flat, 1.0, places=2)
        self.assertEqual(sc_flat, 0.0)

        # 2) Genuine sudden spike (25 vs 1) MUST trigger high crisis score (>=65)!
        spk_hi, sc_hi = _score_axis_spike(25, 1, recent_days=3, base_days=3)
        self.assertGreaterEqual(spk_hi, 4.0)
        self.assertGreaterEqual(sc_hi, 65.0)

        # 3) Offline fetcher returns clean neutral offline status without raising
        off = evaluate_crisis_radar_for_date(as_of=date(2026, 12, 23), fetcher=lambda _u: None, include_vix_bonus=False)
        self.assertFalse(off["online"])
        self.assertEqual(off["crisis_score"], 0)
        self.assertIn("오프라인", off["level"])

        cmd_r = handle_authorized_command(12345, "private", "/crisis", allowed_chat_id=12345)
        self.assertIsNotNone(cmd_r)

    def test_us_e1_spy_parking_book_and_6state_recovery_pullback(self):
        import numpy as np
        from ai_ops import CHALLENGER_SPECS, step_challenger_book_one_day
        from paper_swing import _init_book_state
        from reversal_channel_test import compute_reversal_channel_state

        # 1) E1 idle-cash SPY parking: day 1 parks cash in SPY; day 2 liquidates needed SPY to buy stock
        spec_e1 = CHALLENGER_SPECS["CHAL_US_WIDE_TRAIL"]
        self.assertEqual(spec_e1.get("idle_cash_park_symbol"), "SPY")
        book = _init_book_state("CHAL_US_WIDE_TRAIL", spec_e1, "2026-12-18")
        book["pending_buys"] = []
        bars_d1 = {
            "SPY": {"open": 500.0, "high": 502.0, "low": 499.0, "close": 500.0, "volume": 1e7, "ma20": 495.0},
            "NVDA": {"open": 100.0, "high": 102.0, "low": 99.0, "close": 100.0, "volume": 1e7, "ma20": 98.0},
        }
        step_challenger_book_one_day(
            book, "2026-12-21", bars_d1,
            [{"symbol": "NVDA", "name": "NVDA", "last_close": 100.0, "score": 0.9}],
            entry_size_mult=1.0, spec=spec_e1,
        )
        self.assertGreater(float(book.get("parked_shares") or 0.0), 35.0)
        self.assertLess(float(book["cash"]), 50.0)

        bars_d2 = {
            "SPY": {"open": 505.0, "high": 506.0, "low": 504.0, "close": 505.0, "volume": 1e7, "ma20": 496.0},
            "NVDA": {"open": 101.0, "high": 103.0, "low": 100.5, "close": 102.0, "volume": 1e7, "ma20": 98.5},
        }
        step_challenger_book_one_day(book, "2026-12-22", bars_d2, [], entry_size_mult=1.0, spec=spec_e1)
        self.assertIn("NVDA", book["positions"])
        self.assertGreater(float(book.get("parked_shares") or 0.0), 20.0)  # remaining ~2/3 stays in SPY!
        self.assertGreater(float(book["equity"]), 20100.0)  # captured SPY +1% rise on idle cash!

        # 2) 6-state RECOVERY_PULLBACK: 1-day mild dip right after UP_REVERSAL while holding MA20 != BEAR ban
        n = 140
        ds = [f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}" for i in range(n)]
        cl = np.linspace(150.0, 100.0, n)
        cl[-12:-1] = np.linspace(100.0, 114.0, 11)  # breakout above falling 60d channel ceiling!
        cl[-1] = 107.0  # 1-day mild dip back inside 78~96% channel, still above rising MA20!
        st = compute_reversal_channel_state(ds, cl, cl * 1.005, cl * 0.995)
        self.assertEqual(st["states"][-2], "UP_REVERSAL")
        self.assertEqual(st["states"][-1], "RECOVERY_PULLBACK")
        self.assertNotEqual(st["regimes"][-1], "BEAR")

    def test_crisis_emergency_push_dedup_and_ai_ops_e1_migration(self):
        import json
        import tempfile
        from ai_ops import _sync_challenger_specs_in_place
        from macro_crisis_radar import CRISIS_AXES, send_crisis_emergency_alert_if_needed

        # 1) KR Korean-language flashpoint axis exists alongside global 5 axes (total 6)
        axis_ids = [a["id"] for a in CRISIS_AXES]
        self.assertEqual(len(axis_ids), 6)
        self.assertIn("KR_FLASHPOINT", axis_ids)
        self.assertIn("FLASHPOINT", axis_ids)

        # 2) Emergency push fires once at >= 75 and strictly deduplicates same-day repeat
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "crisis.json"
            sent_msgs = []
            doc_hi = {
                "as_of_date": "2026-12-23",
                "online": True,
                "crisis_score": 82,
                "level": "🚨블랙스완 긴급경고",
                "top_axis_label": "🇰🇷한반도·대만속보(KR)",
                "top_spike_ratio": 5.4,
                "top_headlines": ["테스트 긴급 속보"],
            }
            r1 = send_crisis_emergency_alert_if_needed(doc_hi, out_json=jp, threshold=75, notifier=lambda m: (sent_msgs.append(m) or True, "OK"))
            self.assertTrue(r1["triggered"])
            self.assertTrue(r1["sent"])
            self.assertEqual(len(sent_msgs), 1)
            jp.write_text(json.dumps(doc_hi, ensure_ascii=False), encoding="utf-8")

            r2 = send_crisis_emergency_alert_if_needed(dict(doc_hi), out_json=jp, threshold=75, notifier=lambda m: (sent_msgs.append(m) or True, "OK"))
            self.assertFalse(r2["triggered"])
            self.assertEqual(r2["reason"], "already_sent_today")
            self.assertEqual(len(sent_msgs), 1)

        # 3) Legacy M6 CHAL_US_WIDE_TRAIL migrates seamlessly to E1 SPY parking preserving shares!
        legacy_ops = {
            "challengers": {
                "CHAL_US_WIDE_TRAIL": {
                    "book_name": "CHAL_US_WIDE_TRAIL",
                    "kind": "core_satellite",
                    "core_shares": 15,
                    "core_entry_price": 730.0,
                    "core_pending_init": False,
                    "policy": {"max_hold_days": 60},
                }
            }
        }
        n_mig = _sync_challenger_specs_in_place(legacy_ops)
        self.assertEqual(n_mig, 1)
        b = legacy_ops["challengers"]["CHAL_US_WIDE_TRAIL"]
        self.assertEqual(b["kind"], "swing")
        self.assertEqual(b["idle_cash_park_symbol"], "SPY")
        self.assertEqual(b["parked_shares"], 15.0)
        self.assertEqual(b["core_shares"], 0)
        self.assertEqual(b["policy"]["max_hold_days"], 90)

    def test_index_overheat_and_breadth_divergence_alert_card1(self):
        import json
        import tempfile
        import numpy as np
        from index_channel_gate import (
            INDICES_JSON,
            classify_index_overheat_badge,
            compute_index_overheat_score,
            format_index_overheat_breadth_line,
        )

        # 1) Synthetic parabolic peak -> TOP_HEAT (>=85) & hollow-top breadth divergence (<25%)
        n = 140
        ds = [f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}" for i in range(n)]
        c_hot = np.linspace(1000.0, 1050.0, n)
        c_hot[-25:] = np.linspace(1050.0, 1450.0, 25)
        oh_hot = compute_index_overheat_score(c_hot, c_hot * 1.01, c_hot * 0.99)
        self.assertGreaterEqual(float(oh_hot[-1]), 85.0)
        self.assertEqual(classify_index_overheat_badge(float(oh_hot[-1]))[0], "TOP_HEAT")

        # 2) Synthetic crash trough -> DEEP_BOTTOM (<=10)
        c_bot = np.linspace(1200.0, 1180.0, n)
        c_bot[-30:] = np.linspace(1180.0, 720.0, 30)
        oh_bot = compute_index_overheat_score(c_bot, c_bot * 1.01, c_bot * 0.99)
        self.assertLessEqual(float(oh_bot[-1]), 10.0)
        self.assertEqual(classify_index_overheat_badge(float(oh_bot[-1]))[0], "DEEP_BOTTOM")

        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "idx.json"
            bars_hot = {d: {"o": float(c_hot[i]), "h": float(c_hot[i] * 1.01), "l": float(c_hot[i] * 0.99), "c": float(c_hot[i]), "v": 1e6} for i, d in enumerate(ds)}
            bars_bot = {d: {"o": float(c_bot[i]), "h": float(c_bot[i] * 1.01), "l": float(c_bot[i] * 0.99), "c": float(c_bot[i]), "v": 1e6} for i, d in enumerate(ds)}
            jp.write_text(
                json.dumps({"indices": {"KOSPI": {"bars": bars_hot}, "KOSDAQ": {"bars": bars_hot}}}),
                encoding="utf-8",
            )
            ln_top = format_index_overheat_breadth_line("KR", breadth_ma20_pct=19.7, path=jp)
            self.assertIn("🔥꼭지과열", ln_top)
            self.assertIn("🚨속빈강정 꼭지경고", ln_top)
            self.assertIn("20선위 종목 19.7%(🔴확산부진)", ln_top)

            jp.write_text(
                json.dumps({"indices": {"KOSPI": {"bars": bars_bot}, "KOSDAQ": {"bars": bars_bot}}}),
                encoding="utf-8",
            )
            ln_bot = format_index_overheat_breadth_line("KR", breadth_ma20_pct=15.0, path=jp)
            self.assertIn("💎극침체·대바닥감시", ln_bot)
            self.assertIn("💎지수 극침체 대바닥 감시", ln_bot)
            self.assertNotIn("🚨속빈강정", ln_bot)

        # 3) If local historical indices_daily.json is present, verify real 2026 turning points!
        if INDICES_JSON.exists():
            ln_kq_top = format_index_overheat_breadth_line("KR", breadth_ma20_pct=55.0, as_of_date="2026-04-27")
            self.assertIn("🔥꼭지과열", ln_kq_top)
            ln_kp_top = format_index_overheat_breadth_line("KR", breadth_ma20_pct=19.7, as_of_date="2026-06-19")
            self.assertIn("🚨속빈강정 꼭지경고", ln_kp_top)
            ln_bot_26 = format_index_overheat_breadth_line("KR", breadth_ma20_pct=18.0, as_of_date="2026-11-23")
            self.assertIn("💎지수 극침체 대바닥 감시", ln_bot_26)

    def test_w_bottom_scanner_zero_lookahead_and_compact_card_dedup(self):
        import json
        import tempfile
        import numpy as np
        from telegram_cmd_bot import format_market_brief_blocks, handle_authorized_command
        from w_bottom_scanner import evaluate_w_bottom_at

        # 1) Construct clean W-shaped double-bottom pattern after -35% drop from peak
        n = 150
        c = np.full(n, 15000.0)
        c[10:60] = np.linspace(15000.0, 9500.0, 50)    # drop to L1 ~ 9,500 at idx 59
        c[60:80] = np.linspace(9500.0, 11400.0, 20)    # neckline bounce +20% to 11,400 at idx 79
        c[80:102] = np.linspace(11400.0, 9900.0, 22)   # right bottom L2 ~ 9,900 (higher low +4.2%!)
        c[102:112] = np.linspace(9900.0, 11250.0, 10)  # turning up right toward neckline!
        c[112:] = np.linspace(11250.0, 18000.0, n - 112)
        h = c * 1.01
        l = c * 0.99
        v = np.full(n, 100000.0)
        v[105:112] = 180000.0

        r_base = evaluate_w_bottom_at(c, h, l, v, t=111, profitable=True, improving=True, top_score=12.0)
        self.assertIsNotNone(r_base)
        self.assertGreaterEqual(r_base["w_score"], 80.0)
        self.assertGreater(r_base["l2_vs_l1_pct"], 0.0)

        # Strictly causal check: mutating bars after t=111 must NOT change score at t=111!
        c_mut = c.copy()
        c_mut[112:] = 100.0
        r_mut = evaluate_w_bottom_at(c_mut, c_mut * 1.01, c_mut * 0.99, v, t=111, profitable=True, improving=True, top_score=12.0)
        self.assertEqual(r_base, r_mut)

        # Loss-makers and overheated stocks must be strictly rejected
        self.assertIsNone(evaluate_w_bottom_at(c, h, l, v, t=111, profitable=False, improving=True, top_score=12.0))
        self.assertIsNone(evaluate_w_bottom_at(c, h, l, v, t=111, profitable=True, improving=True, top_score=55.0))

        # 2) Card 2 merges models, promotes 2-crown consensus, caps to TOP 3; /w command works
        fake_state = {
            "market_status": {
                "KR": {
                    "as_of_date": "2026-12-23", "regime_label": "횡보장", "size_pct": 50,
                    "bench_close": 5223.4, "bench_vs_ma20_pct": 1.2, "breadth_ma20_pct": 72.4,
                    "watch_near": [], "channel_watch": [],
                }
            },
            "books": {
                "KR_M2_챔피언_바닥V2_집중3슬롯": {
                    "book_name": "KR_M2_챔피언_바닥V2_집중3슬롯", "market": "KR", "initial_cash": 30000000.0,
                    "policy": {"max_positions": 3}, "positions": {}, "closed_trades": [], "pending_buys": [],
                    "equity_history": [{"date": "2026-12-23", "equity": 30000000.0}],
                }
            },
        }
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            ops_p = tdp / "ops.json"
            ops_p.write_text(json.dumps({
                "market_status": {"KR": {"top_picks": [
                    {"symbol": "034020", "name": "두산에너빌리티", "last_close": 50400.0, "theme": "전력", "overheat_score": 45.0},
                    {"symbol": "011210", "name": "현대위아", "last_close": 51300.0, "theme": "자동차", "overheat_score": 40.0},
                    {"symbol": "005930", "name": "삼성전자", "last_close": 70000.0, "theme": "반도체", "overheat_score": 42.0},
                    {"symbol": "000660", "name": "SK하이닉스", "last_close": 190000.0, "theme": "반도체", "overheat_score": 48.0},
                ]}}
            }), encoding="utf-8")
            surge_p = tdp / "surge.json"
            surge_p.write_text(json.dumps({
                "markets": {"KR": {"candidates": [
                    {"symbol": "034020", "name": "두산에너빌리티", "close": 50400.0, "sector": "전력", "profit_yoy_pct": 97.5, "top_score": 20.0, "bad_news_block": False},
                    {"symbol": "090460", "name": "비에이치", "close": 16330.0, "sector": "IT", "profit_yoy_pct": 122.0, "top_score": 21.0, "bad_news_block": False},
                ]}}
            }), encoding="utf-8")
            blks = format_market_brief_blocks(
                fake_state, "KR", slot="kr_close",
                macro_path=None, theme_json_path=tdp / "no.json",
                ops_state_path=ops_p, surge_json_path=surge_p, w_json_path=tdp / "no_w.json", lab_dir=tdp / "no_lab",
            )
            self.assertIn("🔥2관왕", blks[1])
            self.assertIn("두산에너빌리티", blks[1])
            self.assertNotIn("4)", blks[1])  # Strictly capped at TOP 3!
            self.assertIn("[3/5 급등초입 · 수급 TOP 3", blks[2])
            self.assertIn("두산에너빌리티", blks[2])
            self.assertIn("[4/5 W자 쌍바닥 턴 TOP 3", blks[3])
            rep_w = handle_authorized_command(12345, "private", "/w", allowed_chat_id=12345)
            self.assertIsNotNone(rep_w)
            self.assertIn("W자 쌍바닥 턴", rep_w)

    def test_kr_m1_k5_or_data_lab_and_market_comment_card(self):
        import json
        import tempfile
        from data_lab import LAB_SPECS
        from index_channel_gate import INDICES_JSON, build_market_strategy_comment
        from telegram_cmd_bot import format_market_brief_blocks

        # 1) Data-Lab includes BOTH top models: KR #1 M1+K5_OR and US #1 E1 SPY-Park (total 14 books)
        self.assertEqual(len(LAB_SPECS), 14)
        self.assertIn("LAB_KR_M1_K5_OR", LAB_SPECS)
        self.assertIn("LAB_US_E1_SPY_PARK", LAB_SPECS)
        self.assertEqual(LAB_SPECS["LAB_KR_M1_K5_OR"]["market"], "KR")

        # 2) Market strategy comments cover key regimes & crisis overrides cleanly
        c_crisis = build_market_strategy_comment("KR", breadth_ma20_pct=70.0, crisis_score=80)
        self.assertIn("긴급경보", c_crisis)
        if INDICES_JSON.exists():
            c_hollow = build_market_strategy_comment("KR", breadth_ma20_pct=19.7, as_of_date="2026-06-19")
            self.assertIn("속 빈 강정", c_hollow)
            c_top = build_market_strategy_comment("KR", breadth_ma20_pct=55.0, as_of_date="2026-04-27")
            self.assertIn("과열 극단권", c_top)
            c_bot = build_market_strategy_comment("KR", breadth_ma20_pct=18.0, as_of_date="2026-11-23")
            self.assertIn("대바닥권", c_bot)
            c_now = build_market_strategy_comment("KR", breadth_ma20_pct=72.4, as_of_date="2026-12-23")
            self.assertIn("숨고르기", c_now)
            self.assertIn("M1+K5_OR", c_now)

        # 3) Cards 1 & 2 include Market Comment and Best Model badge for both KR and US
        fake_state = {
            "market_status": {
                "KR": {
                    "as_of_date": "2026-12-23", "regime_label": "횡보장", "size_pct": 50,
                    "bench_close": 5223.4, "bench_vs_ma20_pct": 1.2, "breadth_ma20_pct": 72.4,
                    "watch_near": [], "channel_watch": [],
                },
                "US": {
                    "as_of_date": "2026-12-21", "regime_label": "상승장", "size_pct": 100,
                    "bench_close": 731.5, "bench_vs_ma20_pct": 1.8, "breadth_ma20_pct": 51.1,
                    "watch_near": [], "channel_watch": [],
                },
            },
            "books": {
                "KR_M2_챔피언_바닥V2_집중3슬롯": {
                    "book_name": "KR_M2_챔피언_바닥V2_집중3슬롯", "market": "KR", "initial_cash": 30000000.0,
                    "policy": {"max_positions": 3}, "positions": {}, "closed_trades": [], "pending_buys": [],
                    "equity_history": [{"date": "2026-12-23", "equity": 30000000.0}],
                },
                "US_M2_챔피언_RS돌파_집중3슬롯": {
                    "book_name": "US_M2_챔피언_RS돌파_집중3슬롯", "market": "US", "initial_cash": 20000.0,
                    "policy": {"max_positions": 3}, "positions": {}, "closed_trades": [], "pending_buys": [],
                    "equity_history": [{"date": "2026-12-21", "equity": 20000.0}],
                },
            },
        }
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            b_kr = format_market_brief_blocks(fake_state, "KR", slot="kr_close", macro_path=None, theme_json_path=tdp / "n.json", ops_state_path=tdp / "n.json", surge_json_path=tdp / "n.json", w_json_path=tdp / "n.json", lab_dir=tdp / "n")
            b_us = format_market_brief_blocks(fake_state, "US", slot="us_morning", macro_path=None, theme_json_path=tdp / "n.json", ops_state_path=tdp / "n.json", surge_json_path=tdp / "n.json", w_json_path=tdp / "n.json", lab_dir=tdp / "n")
            self.assertIn("💬 시장 코멘트:", b_kr[0])
            self.assertIn("🏆 최강모델: 한국 #1 M1+K5_OR", b_kr[1])
            self.assertIn("💬 시장 코멘트:", b_us[0])
            self.assertIn("🏆 최강모델: 미국 #1 E1", b_us[1])

    def test_kr_export_radar_xml_parser_and_causal_hs_signal(self):
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from kr_export_hs_backtest import (
            available_date_for_month,
            compute_causal_sector_export_timeline,
            lookup_causal_export_signal,
            parse_itemtrade_xml,
        )
        from kr_export_radar import (
            EXPORT_SECTOR_HS_MAP,
            format_export_radar_card1_line,
            next_customs_release_info,
            parse_export_headline_metrics,
            refresh_kr_export_10d_radar,
        )
        from telegram_cmd_bot import handle_authorized_command

        # 1) 7 canonical export sectors & release calendar (1/11/21)
        self.assertEqual(len(EXPORT_SECTOR_HS_MAP), 7)
        nxt = next_customs_release_info(datetime(2026, 12, 29, 10, 0, tzinfo=ZoneInfo("Asia/Seoul")))
        self.assertEqual(nxt["next_date"], "2027-01-01")
        self.assertEqual(nxt["dday"], 3)

        # 2) Stage 1 headline parser + card 1 line
        fake_news = [
            {"title": "관세청 12월 1~20일 수출 18.4% 증가…반도체 42.1% 급증·화장품 24.5% 상승", "pub_date": "2026-12-21"},
            {"title": "라면 수출 35.0% 증가 사상 최대 경신", "pub_date": "2026-12-20"},
        ]
        m = parse_export_headline_metrics(fake_news)
        self.assertAlmostEqual(m["overall_yoy_pct"], 18.4)
        self.assertAlmostEqual(m["sector_hits"]["SEMICONDUCTOR"]["yoy_pct"], 42.1)
        self.assertAlmostEqual(m["sector_hits"]["RAMEN_KFOOD"]["yoy_pct"], 35.0)
        with tempfile.TemporaryDirectory() as td:
            ep = Path(td) / "exp10d.json"
            refresh_kr_export_10d_radar(out_json=ep, fetcher=lambda q: fake_news)
            ln = format_export_radar_card1_line(export_10d_path=ep, hs_hist_path=Path(td) / "no.json")
            self.assertIn("전체 +18.4%(🚀호조", ln)
            self.assertIn("다음발표", ln)

        # 3) Stage 2 XML parser filters out total/summary row & enforces next-month-15th causal lag
        sample_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <response><header><resultCode>00</resultCode><resultMsg>NORMAL SERVICE.</resultMsg></header>
        <body><items>
          <item><year>2024.01</year><hsCode>190230</hsCode><statKor>라면</statKor><expDlr>100000</expDlr><expWgt>20000</expWgt><impDlr>1000</impDlr></item>
          <item><year>총계</year><hsCode>-</hsCode><statKor>-</statKor><expDlr>999999</expDlr><expWgt>99999</expWgt><impDlr>1000</impDlr></item>
        </items></body></response>"""
        ok, _, rows = parse_itemtrade_xml(sample_xml)
        self.assertTrue(ok)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ym"], "2024-01")
        self.assertEqual(rows[0]["available_date"], "2024-02-15")
        self.assertEqual(available_date_for_month("2024-12"), "2025-01-15")

        # 4) Causal timeline computes 3M YoY, ASP YoY, SURGE_ACCEL and blocks pre-release lookup
        monthly = {}
        for yr in (2023, 2024):
            for mo in range(1, 7):
                ym = f"{yr}-{mo:02d}"
                dlr = 100.0 if yr == 2023 else 135.0  # +35% YoY!
                wgt = 50.0 if yr == 2023 else 60.0    # ASP +12.5% YoY!
                monthly[ym] = {"ym": ym, "exp_dlr": dlr, "exp_wgt": wgt, "imp_dlr": 0.0}
        tl = compute_causal_sector_export_timeline(monthly)
        # 2024-03 data is released on 2024-04-15 -> NOT visible on 2024-04-14!
        sig_before = lookup_causal_export_signal(tl, "2024-04-14")
        sig_after = lookup_causal_export_signal(tl, "2024-04-15")
        self.assertEqual(sig_before["ym"], "2024-02")
        self.assertEqual(sig_after["ym"], "2024-03")
        self.assertEqual(sig_after["regime"], "SURGE_ACCEL")
        self.assertAlmostEqual(sig_after["yoy_3m_pct"], 35.0)
        self.assertGreater(sig_after["asp_yoy_pct"], 10.0)

        cmd_r = handle_authorized_command(12345, "private", "/export", allowed_chat_id=12345)
        self.assertIsNotNone(cmd_r)
        self.assertIn("관세청 수출 선행 레이더", cmd_r)

    def test_stock_level_hs_export_peak_block_and_card_badges(self):
        import json
        import tempfile
        from kr_export_radar import (
            format_export_radar_card1_line,
            format_export_radar_reply,
            get_stock_export_badge,
        )

        with tempfile.TemporaryDirectory() as td:
            hp = Path(td) / "hs.json"
            hp.write_text(
                json.dumps({
                    "latest_yymm": "2026-11",
                    "latest_sector_signals": {
                        "COSMETICS_KBEAUTY": {"yoy_3m_pct": 47.6, "accel_pp": 4.3, "asp_yoy_pct": 13.1, "regime": "SURGE_ACCEL", "regime_ko": "🚀수출가속"},
                        "POWER_TRANSFORMER": {"yoy_3m_pct": 67.2, "accel_pp": -16.0, "asp_yoy_pct": 9.6, "regime": "PEAK_OUT", "regime_ko": "⚠️수출피크아웃"},
                        "SEMICONDUCTOR": {"yoy_3m_pct": 295.2, "accel_pp": 2.4, "asp_yoy_pct": 204.7, "regime": "SURGE_ACCEL", "regime_ko": "🚀수출가속"},
                    },
                }),
                encoding="utf-8",
            )
            # 1) Growth-type acceleration (APR) -> confirmation badge
            b_apr = get_stock_export_badge("278470", overheat_score=38.0, hs_hist_path=hp)
            self.assertIsNotNone(b_apr)
            self.assertFalse(b_apr["block_chase"])
            self.assertIn("🚢HS가속(+48%", b_apr["badge"])

            # 2) Peak-out sector (HD Hyundai Electric) + overheat -> strict block badge
            b_elec_hot = get_stock_export_badge("267260", overheat_score=65.0, hs_hist_path=hp)
            self.assertTrue(b_elec_hot["block_chase"])
            self.assertIn("🚫HS피크아웃·물량진입금지", b_elec_hot["badge"])
            b_elec_cool = get_stock_export_badge("267260", overheat_score=30.0, hs_hist_path=hp)
            self.assertFalse(b_elec_cool["block_chase"])
            self.assertIn("⚠️HS피크아웃", b_elec_cool["badge"])

            # 3) Cyclical boom (SK Hynix +295%) + overheat -> pre-priced entry block!
            b_semi_hot = get_stock_export_badge("000660", overheat_score=70.0, hs_hist_path=hp)
            self.assertTrue(b_semi_hot["block_chase"])
            self.assertIn("🚫수출초호황(+295%) 선반영·물량진입금지", b_semi_hot["badge"])
            b_semi_cool = get_stock_export_badge("000660", overheat_score=25.0, hs_hist_path=hp)
            self.assertFalse(b_semi_cool["block_chase"])
            self.assertIn("💾HS초호황", b_semi_cool["badge"])

            # 4) Card 1 includes peak warning; /export includes representative stocks & actions
            ln1 = format_export_radar_card1_line(export_10d_path=Path(td) / "no.json", hs_hist_path=hp)
            self.assertIn("⚠️피크경계: 변압기", ln1)
            rep = format_export_radar_reply(export_10d_path=Path(td) / "no.json", hs_hist_path=hp)
            self.assertIn("에이피알(278470)", rep)
            self.assertIn("HD현대일렉트릭(267260)", rep)
            self.assertIn("물량 추격금지·익절경계", rep)
            self.assertIn("SK하이닉스(000660)", rep)
            self.assertIn("과열시 물량진입금지", rep)

    def test_annual_outlook_3tranche_relay_and_dec31_final_review(self):
        import json
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        import numpy as np
        from annual_sector_outlook import (
            check_and_dispatch_scheduled_outlook_alerts,
            classify_3tranche_signal,
            format_quarterly_verification_reply,
            grade_quarterly_outlook,
        )
        from telegram_cmd_bot import handle_authorized_command

        # 1) 3-Tranche Entry Classifier: Overheat -> Wait, Non-overheated above MA20 -> Tranche 1,
        #    Corrected >=10% + MA20 reclaim -> Tranche 2, 60d breakout + improving -> Tranche 3
        n = 120
        c_up = np.linspace(10000.0, 12000.0, n)
        h_up, l_up, v_up = c_up * 1.01, c_up * 0.99, np.full(n, 100000.0)
        r_oh = classify_3tranche_signal(c_up, h_up, l_up, v_up, t=115, overheat=82.0, top_score=20.0, profitable=True, improving=True)
        self.assertEqual(r_oh["stage"], "WAIT_OVERHEAT")
        self.assertEqual(r_oh["pct"], 0)

        r_t3 = classify_3tranche_signal(c_up, h_up, l_up, v_up, t=115, overheat=55.0, top_score=10.0, profitable=True, improving=True)
        self.assertEqual(r_t3["stage"], "TRANCHE_3_BREAKOUT")
        self.assertEqual(r_t3["pct"], 30)

        c_t1 = np.full(n, 10000.0)
        c_t1[40:60] = 11500.0
        c_t1[60:] = np.linspace(10100.0, 10500.0, n - 60)
        r_t1 = classify_3tranche_signal(c_t1, c_t1 * 1.01, c_t1 * 0.99, v_up, t=115, overheat=42.0, top_score=10.0, profitable=True, improving=False)
        self.assertEqual(r_t1["stage"], "TRANCHE_1_SCOUT")
        self.assertEqual(r_t1["pct"], 30)

        # Corrected -15% off 90d high -> volume-backed MA20 reclaim -> Tranche 2 (40% Core Turn)!
        c_t2 = np.full(n, 12000.0)
        c_t2[70:114] = np.linspace(12000.0, 9600.0, 44)
        c_t2[114] = 9700.0
        c_t2[115] = 10200.0  # reclaims MA20 after -15% correction
        v_t2 = np.full(n, 100000.0)
        v_t2[115] = 180000.0
        r_t2 = classify_3tranche_signal(c_t2, c_t2 * 1.01, c_t2 * 0.99, v_t2, t=115, overheat=35.0, top_score=12.0, profitable=True, improving=True)
        self.assertEqual(r_t2["stage"], "TRANCHE_2_CORE")
        self.assertEqual(r_t2["pct"], 40)

        # 2) Dec 31 Year-End Final Review grading (맞음 ✅ / 틀림 ❌) + dedup dispatch!
        p_kr = _make_synthetic_panel("KR", n_days=140, n_syms=10, seed=71)
        p_us = _make_synthetic_panel("US", n_days=140, n_syms=10, seed=72)
        meta_kr = {s: {"name": f"KR종목{i}", "tier": "대형우량주" if i < 5 else "중형주"} for i, s in enumerate(p_kr.symbols)}
        meta_us = {s: {"name": f"US{i}", "tier": "US"} for i, s in enumerate(p_us.symbols)}
        with tempfile.TemporaryDirectory() as td:
            od = Path(td)
            # Pin 2026 baseline where sym0 outperformed benchmark (+30%) and sym1 underperformed (-10%)
            b_now_kr = float(p_kr.bench_close[-1])
            c0_now = float(p_kr.close[-1, 0])
            c1_now = float(p_kr.close[-1, 1])
            (od / "outlook_2026.json").write_text(json.dumps({
                "target_year": 2026,
                "markets": {
                    "KR": {
                        "as_of_date": "2025-12-30",
                        "bench_base_price": round(b_now_kr / 1.10, 2),  # bench +10%
                        "top_sectors": [
                            {
                                "rank": 1, "sector": "AI·반도체",
                                "tier1": [{"symbol": p_kr.symbols[0], "name": "승리대장", "base_price": round(c0_now / 1.35, 2)}],
                                "tier2": [],
                            },
                            {
                                "rank": 2, "sector": "부진업종",
                                "tier1": [{"symbol": p_kr.symbols[1], "name": "부진대장", "base_price": round(c1_now / 0.92, 2)}],
                                "tier2": [],
                            },
                        ],
                    }
                },
            }), encoding="utf-8")

            gr = grade_quarterly_outlook(2026, outlook_dir=od, panels_override={"KR": (p_kr, meta_kr)})
            self.assertTrue(gr["ok"])
            self.assertEqual(gr["markets"]["KR"]["hit_count"], 1)
            self.assertEqual(gr["markets"]["KR"]["total_sectors"], 2)
            txt_final = format_quarterly_verification_reply(gr, is_year_end_final=True)
            self.assertIn("12/31 결산", txt_final)
            self.assertIn("맞음 ✅1 / 틀림 ❌1", txt_final)
            self.assertIn("✅맞음(지수초과)", txt_final)
            self.assertIn("❌틀림(지수미달)", txt_final)

            # Dispatch on Dec 31 fires both annual_2027 & year_end_review_2026 ONCE and deduplicates repeats
            sent = []
            ov = {"KR": (p_kr, meta_kr, {}), "US": (p_us, meta_us, {})}
            dt_31 = datetime(2026, 12, 31, 16, 10, tzinfo=ZoneInfo("Asia/Seoul"))
            r1 = check_and_dispatch_scheduled_outlook_alerts(
                now_kst=dt_31, outlook_dir=od, notifier=lambda m: (sent.append(m) or True, "OK"), panels_override=ov
            )
            self.assertIn("annual_2027", r1["sent_events"])
            self.assertIn("year_end_review_2026", r1["sent_events"])
            self.assertTrue((od / "annual_grade_2026.json").exists())
            n_first = len(sent)

            r2 = check_and_dispatch_scheduled_outlook_alerts(
                now_kst=dt_31, outlook_dir=od, notifier=lambda m: (sent.append(m) or True, "OK"), panels_override=ov
            )
            self.assertEqual(r2["sent_events"], [])
            self.assertEqual(len(sent), n_first)

        for cmd in ("/outlook", "/tranche", "/relay", "/shift", "/theme_shift"):
            rep = handle_authorized_command(12345, "private", cmd, allowed_chat_id=12345)
            self.assertIsNotNone(rep)

    def test_midyear_non_earnings_theme_shift_radar_and_cooldown(self):
        """Track ②: Non-earnings mid-year theme money shift catches zero-earnings rally, zero-lookahead, 14d cooldown."""
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from annual_sector_outlook import (
            check_and_dispatch_scheduled_outlook_alerts,
            detect_market_theme_shifts,
            format_theme_shift_telegram_reply,
        )

        # Build synthetic KR panel (280d so dvol_240 & ma120 are fully populated) with 3 sectors
        p = _make_synthetic_panel("KR", n_days=280, n_syms=18, seed=88)
        T, N = p.close.shape
        # Benchmark gently declining over last 60 days (-5%)
        p.bench_close[:] = 2500.0
        p.bench_open[:] = 2500.0
        p.bench_close[200:] = np.linspace(2500.0, 2375.0, T - 200)
        p.bench_open[200:] = p.bench_close[200:]
        # Flat/weak baseline for non-cyber stocks
        p.close[:, :] = 10000.0
        p.open[:, :] = 10000.0
        p.high[:, :] = 10100.0
        p.low[:, :] = 9900.0
        p.volume[:, :] = 500_000.0  # 50억 KRW daily dvol (> 20억 floor)
        for j in range(12, 18):
            weak = np.concatenate([np.full(200, 10000.0), np.linspace(10000.0, 8600.0, T - 200)])
            p.close[:, j] = weak
            p.open[:, j] = weak
            p.high[:, j] = weak * 1.005
            p.low[:, j] = weak * 0.995
        # SEC_CYBER (syms 0..5): realistic 2026 H1 pullback -> H2 breakout (+16% in 20d, +28% in 60d) + vol 3x!
        t0 = 265
        for j in range(6):
            curve = np.concatenate([
                np.full(155, 10000.0),
                np.linspace(10000.0, 8400.0, 50),        # H1 slump
                np.linspace(8400.0, 9600.0, 40),         # base turn
                np.linspace(9600.0, 12600.0, T - 245),   # H2 collective surge!
            ])
            p.close[:, j] = curve
            p.open[:, j] = curve * 0.998
            p.high[:, j] = curve * 1.008
            p.low[:, j] = curve * 0.992
            p.volume[t0 - 25 : t0 + 1, j] = 1_500_000.0  # 3.0x dollar-volume expansion

        smap = {
            s: ("사이버보안·AI SW" if i < 6 else ("전통산업A" if i < 12 else "전통산업B"))
            for i, s in enumerate(p.symbols)
        }
        meta = {s: {"name": f"보안주{i}" if i < 6 else f"전통주{i}", "group": smap[s]} for i, s in enumerate(p.symbols)}
        # ZERO profitability and ZERO earnings improvement!
        fp = {
            "has_fund": np.ones((T, N)),
            "op_profitable": np.zeros((T, N)),
            "op_growth": np.zeros((T, N)),
            "roe": np.zeros((T, N)),
            "turnaround": np.zeros((T, N)),
            "pbr": np.full((T, N), np.nan),
        }
        earn = {
            "improving": np.zeros((T, N)),
            "strict_profitable": np.zeros((T, N)),
            "profit_yoy": np.zeros((T, N)),
            "slowing": np.zeros((T, N)),
        }

        res1 = detect_market_theme_shifts("KR", panel=p, meta=meta, smap=smap, fp=fp, earn=earn, t0=t0, with_news=False)
        found = res1["active_early"] + res1["active_overheat"]
        self.assertTrue(any(x["sector"] == "사이버보안·AI SW" for x in found), f"Expected cyber shift, got {res1}")
        cy = [x for x in found if x["sector"] == "사이버보안·AI SW"][0]
        self.assertGreaterEqual(cy["rs20_pct"], 10.0)
        self.assertGreaterEqual(cy["rs60_pct"], 5.0)
        self.assertGreaterEqual(cy["breadth_20_pct"], 60.0)
        self.assertTrue(len(cy["tier1"]) >= 1)
        self.assertEqual(cy["tier1"][0]["earn_tag"], "비실적·테마")

        # Strict zero-lookahead check: mutating strictly after t0 must NOT change t0 output
        p2 = _make_synthetic_panel("KR", n_days=280, n_syms=18, seed=88)
        p2.open[:] = p.open.copy()
        p2.high[:] = p.high.copy()
        p2.low[:] = p.low.copy()
        p2.close[:] = p.close.copy()
        p2.volume[:] = p.volume.copy()
        p2.bench_open[:] = p.bench_open.copy()
        p2.bench_close[:] = p.bench_close.copy()
        p2.close[t0 + 1 :, :] *= 0.4
        p2.volume[t0 + 1 :, :] *= 10.0
        res2 = detect_market_theme_shifts("KR", panel=p2, meta=meta, smap=smap, fp=fp, earn=earn, t0=t0, with_news=False)
        self.assertEqual(res1, res2)

        # Format Telegram card check
        card = format_theme_shift_telegram_reply(doc={"markets": {"KR": {"as_of_date": p.dates[t0], "theme_shifts": res1}}})
        self.assertIn("비실적 자금 대이동", card)
        self.assertIn("사이버보안·AI SW", card)
        self.assertIn("비실적·테마", card)

        # 14-day cooldown verification in scheduled dispatch
        p_us = _make_synthetic_panel("US", n_days=140, n_syms=8, seed=89)
        meta_us = {s: {"name": f"US{i}"} for i, s in enumerate(p_us.symbols)}
        with tempfile.TemporaryDirectory() as td:
            od = Path(td)
            sent: list = []
            # Make last bar (T-1) match our active_early trigger
            p.volume[-6:, :6] = 1_400_000.0
            ov = {"KR": (p, meta, {}), "US": (p_us, meta_us, {})}
            dt_day1 = datetime(2026, 9, 14, 16, 10, tzinfo=ZoneInfo("Asia/Seoul"))
            r1 = check_and_dispatch_scheduled_outlook_alerts(
                now_kst=dt_day1,
                outlook_dir=od,
                notifier=lambda m: (sent.append(m) or True, "OK"),
                force_theme_shift=True,
                panels_override=ov,
            )
            self.assertIn("theme_shift_alert", r1["sent_events"])
            self.assertTrue((od / "theme_shifts_latest.json").exists())

            # Next day (within 14d cooldown, no force): should NOT re-fire theme_shift_alert!
            dt_day2 = datetime(2026, 9, 15, 16, 10, tzinfo=ZoneInfo("Asia/Seoul"))
            r2 = check_and_dispatch_scheduled_outlook_alerts(
                now_kst=dt_day2,
                outlook_dir=od,
                notifier=lambda m: (sent.append(m) or True, "OK"),
                panels_override=ov,
            )
            self.assertNotIn("theme_shift_alert", r2["sent_events"])


if __name__ == "__main__":
    unittest.main()
