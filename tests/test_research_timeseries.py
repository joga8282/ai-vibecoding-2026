from datetime import date, timedelta
import unittest

from app.research.timeseries import (
    FinancialObservation,
    IndustryScoreObservation,
    PriceBar,
    build_forward_labels,
    build_point_in_time_features,
    build_recovery_labels,
    purge_overlapping_labels,
    run_long_only_backtest,
    validate_bars,
    validate_financial_observations,
)


def make_bars(days=90):
    start = date(2024, 1, 1)
    rows = []
    for i in range(days):
        day = start + timedelta(days=i)
        rows.extend((
            PriceBar("000001", "industry-a", day, 100 + i * 2, day),
            PriceBar("000002", "industry-a", day, 100 + i, day),
            PriceBar("000003", "industry-a", day, 100 + (days - i) * 0.1, day),
        ))
    return rows


class ResearchTimeSeriesTests(unittest.TestCase):
    def test_industry_assessment_feature_is_strictly_point_in_time(self):
        start = date(2024, 1, 1)
        assessments = [
            IndustryScoreObservation("industry-a", start + timedelta(days=10), "r1", -2.0, 6, 4),
            IndustryScoreObservation("industry-a", start + timedelta(days=11), "r1", -1.0, 6, 4),
            IndustryScoreObservation("industry-a", start - timedelta(days=1), "r1", 1.25, 6, 2),
        ]
        features = build_point_in_time_features(
            make_bars(), as_of=start + timedelta(days=10), lookback=5,
            industry_assessments=assessments,
        )
        self.assertTrue(features)
        self.assertTrue(all(item.industry_outlook_score == 1.25 for item in features))
        self.assertTrue(all(item.industry_outlook_source_count == 2 for item in features))

        stale = build_point_in_time_features(
            make_bars(), as_of=start + timedelta(days=80), lookback=5,
            industry_assessments=[IndustryScoreObservation(
                "industry-a", start, "r1", 1.25, 6, 2,
            )],
            max_industry_assessment_age_days=30,
        )
        self.assertTrue(all(item.industry_outlook_score is None for item in stale))

    def test_incomplete_assessment_cannot_supply_growth_score(self):
        with self.assertRaisesRegex(ValueError, "complete, sourced"):
            build_point_in_time_features(
                make_bars(), as_of=date(2024, 2, 1), lookback=5,
                industry_assessments=[IndustryScoreObservation(
                    "industry-a", date(2024, 1, 1), "r1", 1.0, 5, 1,
                )],
            )
    def test_quality_laggard_backtest_uses_only_prior_available_fundamentals(self):
        start = date(2024, 1, 1)
        prices = {
            "000001": [100, 110, 112, 114, 116],
            "000002": [100, 105, 106, 107, 108],
            "000003": [100, 90, 91, 92, 93],
            "000004": [100, 95, 96, 97, 98],
        }
        bars = [
            PriceBar(symbol, "i", start + timedelta(days=offset), value,
                     start + timedelta(days=offset))
            for symbol, values in prices.items()
            for offset, value in enumerate(values)
        ]
        financials = [
            FinancialObservation("000001", start - timedelta(days=10), start,
                                 10, 12, 0.8, 15),
            FinancialObservation("000002", start - timedelta(days=10), start,
                                 10, 12, 0.8, 15),
            FinancialObservation("000003", start - timedelta(days=10), start,
                                 10, 12, 0.8, 15),
            FinancialObservation("000004", start - timedelta(days=10), start,
                                 -1, 4, 0.2, 12),
        ]
        result = run_long_only_backtest(
            bars, lookback=2, hold_days=1, top_k=1,
            strategy="laggard_quality", financials=financials,
        )
        self.assertEqual(result.trades[0].symbol, "000003")
        self.assertGreater(result.quality_rejected_candidates, 0)
        self.assertEqual(result.missing_financial_candidates, 0)

        same_day = [FinancialObservation(
            "000003", start - timedelta(days=10), start + timedelta(days=1),
            10, 12, 0.8, 15,
        )]
        same_day_result = run_long_only_backtest(
            bars, lookback=2, hold_days=1, top_k=1,
            strategy="laggard_quality", financials=same_day,
        )
        self.assertTrue(same_day_result.trades)
        self.assertGreater(same_day_result.trades[0].entry_day, start + timedelta(days=2))

        late_only = [FinancialObservation(
            "000003", start - timedelta(days=10), start + timedelta(days=3),
            10, 12, 0.8, 15,
        )]
        late_result = run_long_only_backtest(
            bars, lookback=2, hold_days=1, top_k=1,
            strategy="laggard_quality", financials=late_only,
        )
        self.assertFalse(late_result.trades)
        self.assertGreater(late_result.missing_financial_candidates, 0)

    def test_financial_observations_reject_pre_release_period_and_duplicates(self):
        day = date(2024, 1, 1)
        with self.assertRaisesRegex(ValueError, "before its period ends"):
            validate_financial_observations([
                FinancialObservation("000001", day + timedelta(days=1), day, 1, 1, 1, 10),
            ])
        row = FinancialObservation("000001", day, day, 1, 1, 1, 10)
        with self.assertRaisesRegex(ValueError, "duplicate financial observation"):
            validate_financial_observations([row, row])

    def test_features_are_point_in_time_and_require_peer(self):
        bars = make_bars()
        cutoff = date(2024, 2, 20)
        features = build_point_in_time_features(bars, as_of=cutoff, lookback=20)
        self.assertEqual({f.symbol for f in features}, {"000001", "000002", "000003"})
        self.assertTrue(all(f.as_of == cutoff and f.observations == 21 for f in features))
        future_mutated = [
            PriceBar(b.symbol, b.industry_id, b.day, b.close * (100 if b.day > cutoff else 1), b.available_at)
            for b in bars
        ]
        self.assertEqual(features, build_point_in_time_features(future_mutated, as_of=cutoff, lookback=20))

    def test_invalid_duplicate_is_rejected_and_late_data_is_point_in_time_filtered(self):
        day = date(2024, 1, 1)
        row = PriceBar("000001", "i", day, 10, day)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            validate_bars([row, row])
        late = PriceBar("000001", "i", day, 10, day + timedelta(days=1))
        self.assertEqual(validate_bars([late]), [late])
        self.assertEqual(build_point_in_time_features(
            [late, PriceBar("000002", "i", day, 11, day)], as_of=day, lookback=2
        ), [])
        days = [day + timedelta(days=offset) for offset in range(5)]
        delayed_rows = []
        for offset, observed_day in enumerate(days):
            for symbol_index in range(4):
                row_day = observed_day
                available = observed_day
                if symbol_index == 0 and offset == 2:
                    available = days[4]
                delayed_rows.append(PriceBar(
                    f"{symbol_index + 1:06d}", "i", row_day,
                    10 + symbol_index + offset, available,
                ))
        delayed_row = next(row for row in delayed_rows if row.symbol == "000001" and row.day == days[2])
        delayed_features = build_point_in_time_features(delayed_rows, as_of=days[3], lookback=2)
        removed_features = build_point_in_time_features(
            [row for row in delayed_rows if row is not delayed_row], as_of=days[3], lookback=2
        )
        self.assertEqual(delayed_features, removed_features)

    def test_verified_delisted_company_is_removed_from_current_features(self):
        start = date(2024, 1, 1)
        bars = []
        for offset in range(5):
            day = start + timedelta(days=offset)
            for symbol_index in range(3):
                symbol = f"{symbol_index + 1:06d}"
                if symbol == "000001" and offset > 2:
                    continue
                bars.append(PriceBar(
                    symbol, "i", day, 100 + offset, day,
                    delisted=(symbol == "000001" and offset == 2),
                ))
        features = build_point_in_time_features(bars, as_of=start + timedelta(days=4), lookback=2)
        self.assertNotIn("000001", {feature.symbol for feature in features})

    def test_labels_separate_forward_data_and_purge_overlap(self):
        labels = build_forward_labels(make_bars(10), horizon=2, top_fraction=0.34)
        self.assertTrue(labels)
        self.assertTrue(all(label.end_day > label.as_of for label in labels))
        val_start = date(2024, 1, 8)
        self.assertTrue(all(x.available_at < val_start for x in purge_overlapping_labels(labels, validation_start=val_start)))

    def test_recovery_label_uses_prior_leader_basket_and_separates_outcomes(self):
        start = date(2024, 1, 1)
        prices = {
            "000001": (100, 110, 130, 132, 134),
            "000002": (100, 105, 115, 110, 108),
            "000003": (100, 101, 105, 112, 120),
            "000004": (100, 99, 100, 98, 95),
        }
        bars = [
            PriceBar(symbol, "i", start + timedelta(days=offset), price,
                     start + timedelta(days=offset))
            for symbol, series in prices.items()
            for offset, price in enumerate(series)
        ]
        labels = build_recovery_labels(bars, lookback=2, horizon=2, leaders_per_industry=1)
        as_of = start + timedelta(days=2)
        candidate = next(item for item in labels if item.symbol == "000003" and item.as_of == as_of)
        self.assertEqual(candidate.leader_symbols, ("000001",))
        self.assertAlmostEqual(candidate.initial_leader_gap, (1.30 - 1.05) * 0.998 / 1.002)
        self.assertAlmostEqual(candidate.candidate_return, 120 / 105 * 0.998 / 1.002 - 1)
        self.assertTrue(candidate.gap_narrowed)
        self.assertTrue(candidate.candidate_positive)
        self.assertTrue(candidate.leader_basket_positive)
        self.assertTrue(candidate.recovered)
        self.assertNotIn(candidate.symbol, candidate.leader_symbols)

    def test_leader_decline_cannot_count_as_laggard_recovery(self):
        start = date(2024, 1, 1)
        prices = {
            "000001": (100, 110, 130, 100, 90),
            "000002": (100, 105, 115, 105, 100),
            "000003": (100, 101, 105, 102, 100),
            "000004": (100, 99, 100, 98, 96),
        }
        bars = [
            PriceBar(symbol, "i", start + timedelta(days=offset), price,
                     start + timedelta(days=offset))
            for symbol, series in prices.items()
            for offset, price in enumerate(series)
        ]
        labels = build_recovery_labels(bars, lookback=2, horizon=2, leaders_per_industry=1)
        candidate = next(
            item for item in labels
            if item.symbol == "000003" and item.as_of == start + timedelta(days=2)
        )
        self.assertTrue(candidate.gap_narrowed)
        self.assertFalse(candidate.candidate_positive)
        self.assertFalse(candidate.leader_basket_positive)
        self.assertFalse(candidate.recovered)

    def test_label_maturity_waits_for_all_input_and_outcome_prices(self):
        start = date(2024, 1, 1)
        bars = []
        for offset in range(4):
            day = start + timedelta(days=offset)
            for symbol_index in range(3):
                available = day
                if symbol_index == 0 and offset == 0:
                    available = start + timedelta(days=10)
                bars.append(PriceBar(
                    f"{symbol_index + 1:06d}", "i", day,
                    100 + symbol_index * offset, available,
                ))
        labels = build_forward_labels(bars, horizon=2)
        late_start = next(label for label in labels if label.symbol == "000001" and label.as_of == start)
        self.assertEqual(late_start.available_at, start + timedelta(days=10))

    def test_forward_label_does_not_compress_horizon_over_suspension_or_missing_session(self):
        start = date(2024, 1, 1)
        sessions = [start + timedelta(days=offset) for offset in (0, 1, 2, 5, 6, 9)]
        bars = []
        for offset, day in enumerate(sessions):
            for symbol_index in range(4):
                symbol = f"{symbol_index + 1:06d}"
                if symbol == "000001" and offset == 1:
                    bars.append(PriceBar(symbol, "i", day, 101, day, suspended=True))
                    continue
                if symbol == "000002" and offset == 1:
                    # Missing observation must not be treated as a zero-return
                    # day or skipped to a later outcome date.
                    continue
                bars.append(PriceBar(symbol, "i", day, 100 + offset, day))

        labels = build_forward_labels(bars, horizon=2, top_fraction=1)
        self.assertFalse(any(label.symbol == "000001" and label.as_of == start for label in labels))
        self.assertFalse(any(label.symbol == "000002" and label.as_of == start for label in labels))
        self.assertTrue(any(label.symbol == "000003" and label.as_of == start for label in labels))
        session_index = {day: index for index, day in enumerate(sessions)}
        self.assertTrue(all(session_index[label.end_day] - session_index[label.as_of] == 2 for label in labels))

    def test_incomplete_post_delisting_window_has_no_forward_label(self):
        start = date(2024, 1, 1)
        bars = []
        for offset in range(5):
            day = start + timedelta(days=offset)
            for symbol_index in range(3):
                symbol = f"{symbol_index + 1:06d}"
                if symbol == "000001" and offset >= 2:
                    continue
                bars.append(PriceBar(symbol, "i", day, 100 + offset, day))
        labels = build_forward_labels(bars, horizon=2, top_fraction=1)
        self.assertFalse(any(label.symbol == "000001" and label.as_of == start for label in labels))

    def test_delisting_settlement_completes_forward_label_as_cash_outcome(self):
        start = date(2024, 1, 1)
        bars = []
        for offset in range(5):
            day = start + timedelta(days=offset)
            for symbol_index in range(3):
                symbol = f"{symbol_index + 1:06d}"
                if symbol == "000001" and offset > 2:
                    continue
                close = 50 if symbol == "000001" and offset == 2 else 100 + offset
                bars.append(PriceBar(
                    symbol, "i", day, close, day,
                    delisted=(symbol == "000001" and offset == 2),
                ))
        labels = build_forward_labels(bars, horizon=3, top_fraction=1)
        terminal = next(label for label in labels if label.symbol == "000001" and label.as_of == start)
        self.assertEqual(terminal.end_day, start + timedelta(days=2))
        # The terminal outcome is known on the settlement day, but the
        # within-industry leader label matures only when peer horizons mature.
        self.assertEqual(terminal.available_at, start + timedelta(days=3))
        self.assertAlmostEqual(terminal.forward_return, -0.5)

    def test_backtest_exits_at_explicit_delisting_settlement(self):
        start = date(2024, 1, 1)
        bars = []
        for offset in range(6):
            day = start + timedelta(days=offset)
            if offset <= 3:
                bars.append(PriceBar(
                    "000001", "i", day,
                    50 if offset == 3 else 10 + offset,
                    day, delisted=(offset == 3),
                ))
            bars.append(PriceBar("000002", "i", day, 10, day))

        result = run_long_only_backtest(bars, lookback=2, hold_days=1, top_k=1)
        terminal = next(item for item in result.trades if item.symbol == "000001")
        self.assertEqual(terminal.exit_day, start + timedelta(days=3))
        self.assertEqual(terminal.status, "closed")
        self.assertAlmostEqual(terminal.gross_return, 50 / 12 - 1)

    def test_backtest_rejects_unmarked_missing_terminal_price(self):
        bars = make_bars(15)
        last = bars[-1]
        bars.remove(last)
        with self.assertRaisesRegex(ValueError, "explicit delisting settlement"):
            run_long_only_backtest(bars, lookback=2, hold_days=2)

    def test_backtest_applies_costs_and_marks_open_last_period(self):
        result = run_long_only_backtest(make_bars(45), lookback=10, hold_days=5, top_k=1)
        self.assertGreater(len(result.trades), 0)
        self.assertGreater(result.fees_and_slippage, 0)
        self.assertGreaterEqual(result.max_drawdown, 0)
        self.assertTrue(any(t.status == "marked_to_last_close" for t in result.trades))
        self.assertEqual(result.sample_count, len(result.trades))
        self.assertEqual(result.rebalance_cohort_count, len({t.entry_day for t in result.trades}))
        self.assertGreater(result.turnover_ratio, 0)
        self.assertGreater(result.time_in_market_ratio, 0)
        self.assertLessEqual(result.time_in_market_ratio, 1)
        self.assertLessEqual(result.net_trade_return_p05, result.net_trade_return_p95)
        self.assertIn("not a confidence interval", result.uncertainty_note)

    def test_backtest_entry_delay_moves_fill_date_forward_without_changing_signal_history(self):
        bars = make_bars(45)
        one_session = run_long_only_backtest(
            bars, lookback=10, hold_days=2, top_k=1, entry_delay_sessions=1,
        )
        two_sessions = run_long_only_backtest(
            bars, lookback=10, hold_days=2, top_k=1, entry_delay_sessions=2,
        )
        self.assertEqual(one_session.trades[0].entry_day, date(2024, 1, 11))
        self.assertEqual(two_sessions.trades[0].entry_day, date(2024, 1, 12))

    def test_backtest_reserves_entry_costs_within_cash_budget(self):
        start = date(2024, 1, 1)
        bars = []
        prices = ((10, 11, 12, 13), (10, 10, 10, 10))
        for offset in range(4):
            day = start + timedelta(days=offset)
            for index, series in enumerate(prices):
                bars.append(PriceBar(f"{index + 1:06d}", "i", day, series[offset], day))

        initial_cash = 1_000
        fee, slippage = 0.01, 0.02
        result = run_long_only_backtest(
            bars, initial_cash=initial_cash, lookback=2, hold_days=1,
            top_k=1, fee_rate=fee, slippage_rate=slippage,
        )
        trade = result.trades[0]
        cost_rate = fee + slippage
        self.assertEqual(trade.symbol, "000001")
        self.assertAlmostEqual(
            trade.net_return,
            (1 + trade.gross_return) * (1 - cost_rate) / (1 + cost_rate) - 1,
        )
        position_notional = initial_cash / (1 + cost_rate)
        expected_costs = position_notional * cost_rate * (2 + trade.gross_return)
        self.assertAlmostEqual(result.fees_and_slippage, expected_costs)
        self.assertAlmostEqual(result.ending_value, initial_cash * (1 + trade.net_return))

    def test_volume_limited_execution_models_whole_shares_partial_fills_limits_dividends_and_tax(self):
        start = date(2024, 1, 1)
        prices = {
            "000001": [100, 110, 120, 121, 122, 123],
            "000002": [100, 105, 110, 111, 112, 113],
        }
        bars = []
        for symbol, series in prices.items():
            for offset, close in enumerate(series):
                day = start + timedelta(days=offset)
                volume = 250 if symbol == "000001" and offset == 2 else 50 if symbol == "000001" and offset == 3 else 1_000
                bars.append(PriceBar(
                    symbol, "i", day, close, day,
                    volume=volume,
                    limit_down=(symbol == "000001" and offset == 4),
                    dividend_per_share=(2 if symbol == "000001" and offset == 3 else 0),
                ))
        result = run_long_only_backtest(
            bars, initial_cash=1_000, lookback=2, hold_days=1, top_k=1,
            fee_rate=0, slippage_rate=0, sell_tax_rate=0.01,
            execution_model="volume_limited", max_volume_participation=0.01,
        )
        trade = next(item for item in result.trades if item.entry_day == start + timedelta(days=2))
        self.assertEqual(trade.symbol, "000001")
        self.assertEqual(trade.shares_bought, 2)
        self.assertEqual(trade.shares_sold, 2)
        self.assertEqual(trade.status, "partial_entry_closed")
        self.assertEqual(trade.exit_day, start + timedelta(days=5))
        self.assertEqual(result.execution_model, "volume_limited")
        self.assertAlmostEqual(result.dividends_received, 4)
        self.assertAlmostEqual(result.sell_taxes, 2.46)
        self.assertGreater(result.partial_fills, 0)
        self.assertGreaterEqual(result.unfilled_orders, 2)
        self.assertAlmostEqual(result.ending_value, 1_007.54)
        self.assertEqual(result.sample_count, len(result.trades))
        self.assertGreater(result.turnover_ratio, 0)
        self.assertGreater(result.time_in_market_ratio, 0)

    def test_volume_limited_execution_requires_complete_volume_and_limit_flags_are_valid(self):
        bars = make_bars(12)
        with self.assertRaisesRegex(ValueError, "requires volume"):
            run_long_only_backtest(
                bars, lookback=2, hold_days=1, execution_model="volume_limited",
            )
        row = PriceBar(
            "000001", "i", date(2024, 1, 1), 10, date(2024, 1, 1),
            volume=10, limit_up=True, limit_down=True,
        )
        with self.assertRaisesRegex(ValueError, "both limit-up and limit-down"):
            validate_bars([row])

    def test_limit_up_buy_is_unfilled_and_never_creates_a_position(self):
        start = date(2024, 1, 1)
        prices = {"000001": [100, 110, 120, 121], "000002": [100, 105, 106, 107]}
        bars = []
        for symbol, series in prices.items():
            for offset, close in enumerate(series):
                day = start + timedelta(days=offset)
                bars.append(PriceBar(
                    symbol, "i", day, close, day,
                    limit_up=(symbol == "000001" and offset == 2),
                    volume=0 if offset > 2 else 10_000,
                ))
        result = run_long_only_backtest(
            bars, lookback=2, hold_days=1, execution_model="volume_limited",
        )
        self.assertFalse(result.trades)
        self.assertGreater(result.unfilled_orders, 0)

    def test_intraday_low_contributes_to_volume_limited_drawdown(self):
        start = date(2024, 1, 1)
        prices = {"000001": [100, 110, 120, 121], "000002": [100, 105, 106, 107]}
        bars = []
        for symbol, series in prices.items():
            for offset, close in enumerate(series):
                day = start + timedelta(days=offset)
                low = 60 if symbol == "000001" and offset == 3 else close
                bars.append(PriceBar(
                    symbol, "i", day, close, day, volume=100_000,
                    open=close, high=close, low=low,
                ))
        result = run_long_only_backtest(
            bars, initial_cash=1_000, lookback=2, hold_days=1,
            fee_rate=0, slippage_rate=0, execution_model="volume_limited",
            max_volume_participation=0.1,
        )
        self.assertAlmostEqual(result.max_drawdown, 0.48)

    def test_ohlc_requires_complete_consistent_positive_range(self):
        day = date(2024, 1, 1)
        with self.assertRaisesRegex(ValueError, "must all be finite and positive"):
            validate_bars([PriceBar("000001", "i", day, 10, day, open=9)])
        with self.assertRaisesRegex(ValueError, "OHLC prices are inconsistent"):
            validate_bars([PriceBar("000001", "i", day, 10, day, open=9, high=11, low=12)])

    def test_gap_only_backtest_excludes_prior_leaders_from_laggard_basket(self):
        start = date(2024, 1, 1)
        prices = {
            "000001": (100, 110, 130, 140, 150),
            "000002": (100, 105, 115, 120, 125),
            "000003": (100, 99, 100, 80, 85),
            "000004": (100, 101, 105, 110, 115),
        }
        bars = [
            PriceBar(symbol, "i", start + timedelta(days=offset), price,
                     start + timedelta(days=offset))
            for symbol, series in prices.items()
            for offset, price in enumerate(series)
        ]
        leader = run_long_only_backtest(bars, lookback=2, hold_days=1, top_k=1)
        laggard = run_long_only_backtest(
            bars, lookback=2, hold_days=1, top_k=1, strategy="laggard_gap",
        )
        first_day = start + timedelta(days=2)
        leader_trade = next(item for item in leader.trades if item.entry_day == first_day)
        laggard_trade = next(item for item in laggard.trades if item.entry_day == first_day)
        self.assertEqual(leader_trade.symbol, "000001")
        self.assertEqual(laggard_trade.symbol, "000003")
        self.assertNotEqual(leader_trade.symbol, laggard_trade.symbol)

    def test_industry_equal_strategy_gives_each_industry_equal_portfolio_weight(self):
        start = date(2024, 1, 1)
        series = {
            "A1": ("industry-a", (100, 120, 100, 100)),
            "A2": ("industry-a", (100, 110, 100, 130)),
            "A3": ("industry-a", (100, 100, 100, 100)),
            "B1": ("industry-b", (100, 110, 100, 100)),
            "B2": ("industry-b", (100, 100, 100, 100)),
        }
        bars = [
            PriceBar(symbol, industry, start + timedelta(days=offset), close,
                     start + timedelta(days=offset))
            for symbol, (industry, values) in series.items()
            for offset, close in enumerate(values)
        ]
        result = run_long_only_backtest(
            bars, initial_cash=1_000, lookback=2, hold_days=1,
            strategy="industry_equal", fee_rate=0, slippage_rate=0,
        )
        self.assertEqual(len(result.trades), 5)
        self.assertAlmostEqual(result.ending_value, 1_050)

    def test_backtest_rejects_late_arriving_prices_as_historical_fills(self):
        bars = make_bars(12)
        late_bar = bars[3]
        bars[bars.index(late_bar)] = PriceBar(
            late_bar.symbol, late_bar.industry_id, late_bar.day, late_bar.close,
            late_bar.day + timedelta(days=2), late_bar.suspended,
            late_bar.adjusted_close,
        )
        with self.assertRaisesRegex(ValueError, "late-arriving prices"):
            run_long_only_backtest(bars, lookback=2, hold_days=2)

    def test_backtest_holds_through_suspension_and_exits_on_next_tradable_close(self):
        start = date(2024, 1, 1)
        bars = []
        selected_prices = (10, 11, 12, 12, 14, 13)
        for offset, price in enumerate(selected_prices):
            day = start + timedelta(days=offset)
            bars.append(PriceBar("000001", "i", day, price, day, suspended=(offset == 3)))
            bars.append(PriceBar("000002", "i", day, 10, day))

        result = run_long_only_backtest(bars, lookback=2, hold_days=1, top_k=1)
        trade = next(item for item in result.trades if item.entry_day == start + timedelta(days=2))
        self.assertEqual(trade.symbol, "000001")
        self.assertEqual(trade.exit_day, start + timedelta(days=4))
        self.assertEqual(trade.status, "closed")
        self.assertAlmostEqual(trade.gross_return, 14 / 12 - 1)

    def test_total_return_adjusted_close_neutralizes_split_discontinuity(self):
        start = date(2024, 1, 1)
        reference = []
        split_adjusted = []
        for offset in range(40):
            day = start + timedelta(days=offset)
            for index, rate in enumerate((1.0, 0.7, 0.3)):
                symbol = f"{index + 1:06d}"
                total_return_price = 100 * (1 + rate / 100) ** offset
                reference.append(PriceBar(symbol, "i", day, total_return_price, day, adjusted_close=total_return_price))
                raw = total_return_price / 2 if symbol == "000001" and offset >= 20 else total_return_price
                split_adjusted.append(PriceBar(
                    symbol, "i", day, raw, day,
                    adjusted_close=total_return_price,
                ))
        cutoff = start + timedelta(days=39)
        baseline_features = build_point_in_time_features(reference, as_of=cutoff, lookback=10)
        split_features = build_point_in_time_features(split_adjusted, as_of=cutoff, lookback=10)
        self.assertEqual(baseline_features, split_features)
        baseline_backtest = run_long_only_backtest(reference, lookback=10, hold_days=5)
        split_backtest = run_long_only_backtest(split_adjusted, lookback=10, hold_days=5)
        self.assertAlmostEqual(baseline_backtest.total_return, split_backtest.total_return, places=12)
        self.assertEqual(
            [trade.net_return for trade in baseline_backtest.trades],
            [trade.net_return for trade in split_backtest.trades],
        )


if __name__ == "__main__":
    unittest.main()
