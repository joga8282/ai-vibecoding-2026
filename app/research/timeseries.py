"""Offline point-in-time research primitives.

This module deliberately has no network, broker, or trading-ledger dependencies.
Callers must provide an explicitly licensed local price snapshot.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from math import floor, isfinite
from statistics import mean, pstdev
from typing import Iterable


@dataclass(frozen=True, order=True)
class PriceBar:
    symbol: str
    industry_id: str
    day: date
    close: float
    available_at: date
    suspended: bool = False
    adjusted_close: float | None = None
    delisted: bool = False
    volume: int | None = None
    limit_up: bool = False
    limit_down: bool = False
    dividend_per_share: float = 0.0
    open: float | None = None
    high: float | None = None
    low: float | None = None
    is_benchmark: bool = False


@dataclass(frozen=True, order=True)
class FinancialObservation:
    """Point-in-time financial quality inputs from a reviewed local source."""
    symbol: str
    period_end: date
    available_at: date
    net_income: float
    operating_cash_flow: float
    debt_to_equity: float
    price_to_earnings: float


@dataclass(frozen=True, order=True)
class IndustryScoreObservation:
    """Reviewed PDF-derived industry assessment, available only from its as-of date."""
    industry_id: str
    as_of: date
    rubric_version: str
    growth_score: float | None
    coverage: int
    independent_source_count: int


def _research_price(bar: PriceBar) -> float:
    """Prefer a total-return adjusted close when the source provides one."""
    return bar.adjusted_close if bar.adjusted_close is not None else bar.close


@dataclass(frozen=True)
class PointInTimeFeature:
    symbol: str
    industry_id: str
    as_of: date
    lookback_return: float
    volatility: float
    relative_return: float
    industry_gap: float
    observations: int
    industry_outlook_score: float | None = None
    industry_outlook_source_count: int = 0


@dataclass(frozen=True)
class ForwardLabel:
    symbol: str
    industry_id: str
    as_of: date
    end_day: date
    available_at: date
    forward_return: float
    industry_excess_return: float
    leader: bool


@dataclass(frozen=True)
class RecoveryLabel:
    symbol: str
    industry_id: str
    as_of: date
    end_day: date
    available_at: date
    leader_symbols: tuple[str, ...]
    initial_leader_gap: float
    candidate_return: float
    leader_basket_return: float
    industry_excess_return: float
    remaining_gap: float
    gap_narrowed: bool
    candidate_positive: bool
    leader_basket_positive: bool
    recovered: bool


@dataclass(frozen=True)
class BacktestTrade:
    symbol: str
    entry_day: date
    exit_day: date
    gross_return: float
    net_return: float
    status: str
    shares_bought: int = 0
    shares_sold: int = 0


@dataclass(frozen=True)
class BacktestResult:
    trades: tuple[BacktestTrade, ...]
    ending_value: float
    total_return: float
    max_drawdown: float
    fees_and_slippage: float
    quality_rejected_candidates: int = 0
    missing_financial_candidates: int = 0
    execution_model: str = "cost_only"
    dividends_received: float = 0.0
    sell_taxes: float = 0.0
    partial_fills: int = 0
    unfilled_orders: int = 0
    sample_count: int = 0
    rebalance_cohort_count: int = 0
    mean_net_trade_return: float | None = None
    net_trade_return_stddev: float | None = None
    net_trade_return_p05: float | None = None
    net_trade_return_p95: float | None = None
    turnover_ratio: float = 0.0
    time_in_market_ratio: float = 0.0
    uncertainty_note: str = "Empirical trade dispersion; not a confidence interval or forecast."


def _trade_summary(trades: list[BacktestTrade], *, turnover: float, active_sessions: set[int], total_sessions: int) -> dict:
    returns = sorted(trade.net_return for trade in trades)

    def percentile(fraction: float) -> float | None:
        if not returns:
            return None
        position = (len(returns) - 1) * fraction
        lower = floor(position)
        upper = min(lower + 1, len(returns) - 1)
        return round(returns[lower] + (returns[upper] - returns[lower]) * (position - lower), 8)

    return {
        "sample_count": len(returns),
        "rebalance_cohort_count": len({trade.entry_day for trade in trades}),
        "mean_net_trade_return": round(mean(returns), 8) if returns else None,
        "net_trade_return_stddev": round(pstdev(returns), 8) if len(returns) > 1 else (0.0 if returns else None),
        "net_trade_return_p05": percentile(0.05),
        "net_trade_return_p95": percentile(0.95),
        "turnover_ratio": round(turnover, 8),
        "time_in_market_ratio": round(len(active_sessions) / total_sessions, 8) if total_sessions else 0.0,
    }


def validate_bars(bars: Iterable[PriceBar]) -> list[PriceBar]:
    """Validate and sort a local snapshot, rejecting duplicate observations."""
    ordered = sorted(bars, key=lambda b: (b.day, b.symbol))
    seen: set[tuple[str, date]] = set()
    for bar in ordered:
        if not bar.symbol or not bar.industry_id:
            raise ValueError("symbol and industry_id are required")
        if not isfinite(bar.close) or bar.close <= 0:
            raise ValueError("close must be finite and positive")
        if bar.adjusted_close is not None and (
            not isfinite(bar.adjusted_close) or bar.adjusted_close <= 0
        ):
            raise ValueError("adjusted_close must be finite and positive when provided")
        if bar.delisted and bar.suspended:
            raise ValueError("a delisting settlement cannot also be marked suspended")
        if bar.volume is not None and (not isinstance(bar.volume, int) or isinstance(bar.volume, bool) or bar.volume < 0):
            raise ValueError("volume must be a non-negative whole share count")
        if not isfinite(bar.dividend_per_share) or bar.dividend_per_share < 0:
            raise ValueError("dividend_per_share must be finite and non-negative")
        if bar.limit_up and bar.limit_down:
            raise ValueError("a bar cannot be both limit-up and limit-down")
        ohlc = (bar.open, bar.high, bar.low)
        if any(value is not None for value in ohlc):
            if any(value is None or not isfinite(value) or value <= 0 for value in ohlc):
                raise ValueError("open, high, and low must all be finite and positive when provided")
            if bar.high < max(bar.open, bar.close, bar.low) or bar.low > min(bar.open, bar.close, bar.high):
                raise ValueError("OHLC prices are inconsistent")
        key = (bar.symbol, bar.day)
        if key in seen:
            raise ValueError(f"duplicate price bar: {bar.symbol} {bar.day}")
        seen.add(key)
    delisting_days: dict[str, date] = {}
    for bar in ordered:
        if bar.delisted:
            if bar.symbol in delisting_days:
                raise ValueError(f"multiple delisting settlements: {bar.symbol}")
            delisting_days[bar.symbol] = bar.day
    for bar in ordered:
        if bar.symbol in delisting_days and bar.day > delisting_days[bar.symbol]:
            raise ValueError("price observations cannot follow a delisting settlement")
    return ordered


def validate_financial_observations(
    observations: Iterable[FinancialObservation],
) -> list[FinancialObservation]:
    """Validate publication-aware financial observations, retaining restatements."""
    ordered = sorted(observations, key=lambda item: (item.available_at, item.symbol, item.period_end))
    seen: set[tuple[str, date, date]] = set()
    for item in ordered:
        if not item.symbol:
            raise ValueError("financial observation symbol is required")
        if item.period_end > item.available_at:
            raise ValueError("financial data cannot be available before its period ends")
        key = (item.symbol, item.period_end, item.available_at)
        if key in seen:
            raise ValueError(f"duplicate financial observation: {item.symbol} {item.period_end} {item.available_at}")
        seen.add(key)
        if not all(isfinite(value) for value in (
            item.net_income, item.operating_cash_flow, item.debt_to_equity,
            item.price_to_earnings,
        )):
            raise ValueError("financial metrics must be finite")
        if item.debt_to_equity < 0:
            raise ValueError("debt_to_equity must be non-negative")
    return ordered


def validate_industry_score_observations(
    observations: Iterable[IndustryScoreObservation],
) -> list[IndustryScoreObservation]:
    ordered = sorted(observations, key=lambda item: (item.as_of, item.industry_id, item.rubric_version))
    seen: set[tuple[str, date, str]] = set()
    for item in ordered:
        if not item.industry_id or not item.rubric_version:
            raise ValueError("industry_id and rubric_version are required for an assessment")
        key = (item.industry_id, item.as_of, item.rubric_version)
        if key in seen:
            raise ValueError("duplicate industry assessment observation")
        seen.add(key)
        if not 0 <= item.coverage <= 6 or item.independent_source_count < 0:
            raise ValueError("invalid industry assessment coverage or source count")
        if item.growth_score is not None and (
            not isfinite(item.growth_score) or item.coverage != 6
            or item.independent_source_count < 1
        ):
            raise ValueError("growth_score requires a complete, sourced assessment")
    return ordered


def _financial_quality_at(
    observations: list[FinancialObservation], *, symbol: str, as_of: date,
    max_age_days: int, max_debt_to_equity: float, max_price_to_earnings: float,
) -> tuple[bool, bool]:
    # Date-only publication timestamps are conservative: same-day reports may
    # have arrived after the signal close, so they become eligible next session.
    available = [item for item in observations if item.symbol == symbol and item.available_at < as_of]
    if not available:
        return False, True
    latest = max(available, key=lambda item: (item.available_at, item.period_end))
    if (as_of - latest.available_at).days > max_age_days:
        return False, True
    return (
        latest.net_income > 0
        and latest.operating_cash_flow > 0
        and latest.debt_to_equity <= max_debt_to_equity
        and 0 < latest.price_to_earnings <= max_price_to_earnings,
        False,
    )


def build_point_in_time_features(
    bars: Iterable[PriceBar], *, as_of: date, lookback: int = 60,
    industry_assessments: Iterable[IndustryScoreObservation] = (),
    max_industry_assessment_age_days: int = 550,
) -> list[PointInTimeFeature]:
    """Use only non-suspended closes observed and available on/before as_of."""
    if lookback < 2:
        raise ValueError("lookback must be at least 2")
    if max_industry_assessment_age_days < 1:
        raise ValueError("max_industry_assessment_age_days must be positive")
    assessment_rows = validate_industry_score_observations(industry_assessments)
    valid = [b for b in validate_bars(bars) if not b.is_benchmark and b.day <= as_of and b.available_at <= as_of and not b.suspended]
    delisted_symbols = {bar.symbol for bar in valid if bar.delisted}
    valid = [bar for bar in valid if bar.symbol not in delisted_symbols]
    by_symbol: dict[str, list[PriceBar]] = {}
    for bar in valid:
        by_symbol.setdefault(bar.symbol, []).append(bar)
    returns: dict[str, tuple[str, float, float, int]] = {}
    for symbol, rows in by_symbol.items():
        rows.sort(key=lambda b: b.day)
        if len(rows) < lookback + 1:
            continue
        window = rows[-(lookback + 1):]
        daily = [_research_price(window[i]) / _research_price(window[i - 1]) - 1 for i in range(1, len(window))]
        avg = sum(daily) / len(daily)
        volatility = (sum((x - avg) ** 2 for x in daily) / (len(daily) - 1)) ** 0.5
        returns[symbol] = (
            window[-1].industry_id,
            _research_price(window[-1]) / _research_price(window[0]) - 1,
            volatility,
            len(window),
        )
    by_industry: dict[str, list[float]] = {}
    for industry, ret, _, _ in returns.values():
        by_industry.setdefault(industry, []).append(ret)
    output = []
    for symbol, (industry, ret, volatility, count) in returns.items():
        peer = [value for other, (ind, value, _, _) in returns.items() if ind == industry and other != symbol]
        if not peer:
            continue
        industry_return = sum(peer) / len(peer)
        eligible_assessments = [
            item for item in assessment_rows
            if item.industry_id == industry and item.growth_score is not None
            and item.as_of < as_of
            and (as_of - item.as_of).days <= max_industry_assessment_age_days
        ]
        latest_assessment = max(
            eligible_assessments,
            key=lambda item: (item.as_of, item.rubric_version),
            default=None,
        )
        output.append(PointInTimeFeature(
            symbol, industry, as_of, ret, volatility, ret - industry_return,
            industry_return - ret, count,
            latest_assessment.growth_score if latest_assessment else None,
            latest_assessment.independent_source_count if latest_assessment else 0,
        ))
    return sorted(output, key=lambda item: item.symbol)


def build_forward_labels(
    bars: Iterable[PriceBar], *, horizon: int = 60, top_fraction: float = 0.20,
    fee_rate: float = 0.0, slippage_rate: float = 0.0,
) -> list[ForwardLabel]:
    """Create labels in a separate output; never merge them into features implicitly."""
    if horizon < 1 or not 0 < top_fraction <= 1:
        raise ValueError("invalid label horizon or top_fraction")
    if fee_rate < 0 or slippage_rate < 0 or fee_rate >= 1 or slippage_rate >= 1:
        raise ValueError("cost rates must be in [0, 1)")
    valid = validate_bars(bars)
    # Use the snapshot's common observed trading-session axis. Counting each
    # symbol's rows independently compresses horizons over suspensions, missing
    # data, or delisting and can label a much later outcome as a shorter horizon.
    dates = sorted({bar.day for bar in valid})
    by_day_symbol = {(bar.day, bar.symbol): bar for bar in valid if not bar.is_benchmark}
    by_symbol: dict[str, list[PriceBar]] = {}
    for bar in valid:
        if bar.is_benchmark:
            continue
        by_symbol.setdefault(bar.symbol, []).append(bar)
    raw: list[tuple[str, str, date, date, date, float, float]] = []
    for symbol in by_symbol:
        for i in range(len(dates) - horizon):
            window_days = dates[i:i + horizon + 1]
            complete_window: list[PriceBar] = []
            terminal_settlement = False
            incomplete = False
            for day in window_days:
                bar = by_day_symbol.get((day, symbol))
                if bar is None or bar.suspended:
                    incomplete = not terminal_settlement
                    break
                complete_window.append(bar)
                if bar.delisted:
                    terminal_settlement = True
                    break
            # An explicit delisting settlement ends the price path; proceeds
            # are treated as cash through the nominal horizon. Missing or
            # suspended prices without settlement remain unknown outcomes.
            if incomplete or (not terminal_settlement and len(complete_window) != len(window_days)):
                continue
            start, end = complete_window[0], complete_window[-1]
            if start.delisted:
                continue
            outcome_available_at = max(item.available_at for item in complete_window)
            gross_return = _research_price(end) / _research_price(start) - 1
            cost_rate = fee_rate + slippage_rate
            net_return = (1 + gross_return) * (1 - cost_rate) / (1 + cost_rate) - 1
            raw.append((symbol, start.industry_id, start.day, end.day, outcome_available_at, net_return, gross_return))
    grouped: dict[tuple[str, date], list[tuple[str, float, float, date, date]]] = {}
    for symbol, industry, start, end, available, net_ret, gross_ret in raw:
        grouped.setdefault((industry, start), []).append((symbol, net_ret, gross_ret, end, available))
    result = []
    for (industry, start), members in grouped.items():
        group_available_at = max(member[4] for member in members)
        ranked = sorted(members, key=lambda x: (-x[1], x[0]))
        cutoff = max(1, int(len(ranked) * top_fraction + 0.999999))
        for symbol, net_ret, gross_ret, end, _available in members:
            peers = [row[1] for row in members if row[0] != symbol]
            if not peers:
                continue
            excess = net_ret - sum(peers) / len(peers)
            result.append(ForwardLabel(symbol, industry, start, end, group_available_at, net_ret, excess, ranked.index(next(row for row in ranked if row[0] == symbol)) < cutoff and net_ret > 0 and excess > 0))
    return sorted(result, key=lambda x: (x.as_of, x.symbol))


def build_recovery_labels(
    bars: Iterable[PriceBar], *, lookback: int = 60, horizon: int = 60,
    leaders_per_industry: int = 1, fee_rate: float = 0.0015,
    slippage_rate: float = 0.0005,
) -> list[RecoveryLabel]:
    """Compare positive-gap laggards against a leader basket chosen in the past.

    A recovery requires a positive candidate return, a non-negative leader-basket
    return, and a smaller leader-minus-candidate gap. Thus gap closure caused
    only by leaders falling is reported as closure but is not counted as recovery.
    """
    if lookback < 2 or horizon < 1 or leaders_per_industry < 1:
        raise ValueError("invalid recovery label parameters")
    if min(fee_rate, slippage_rate) < 0 or fee_rate + slippage_rate >= 1:
        raise ValueError("invalid transaction cost")
    valid = validate_bars(bars)
    dates = sorted({bar.day for bar in valid})
    if len(dates) <= lookback + horizon:
        return []
    by_day_symbol = {(bar.day, bar.symbol): bar for bar in valid if not bar.is_benchmark}
    symbols = sorted({bar.symbol for bar in valid if not bar.is_benchmark})
    cost_rate = fee_rate + slippage_rate
    labels: list[RecoveryLabel] = []

    for as_of_index in range(lookback, len(dates) - horizon):
        as_of = dates[as_of_index]
        history_by_industry: dict[str, list[tuple[str, float]]] = {}
        history_rows: dict[str, list[PriceBar]] = {}
        history_days = dates[as_of_index - lookback:as_of_index + 1]
        for symbol in symbols:
            history = [by_day_symbol.get((day, symbol)) for day in history_days]
            if any(
                bar is None or bar.suspended or bar.delisted or bar.available_at > as_of
                for bar in history
            ):
                continue
            complete = [bar for bar in history if bar is not None]
            start_price, end_price = _research_price(complete[0]), _research_price(complete[-1])
            prior_gross = end_price / start_price - 1
            prior_return = (1 + prior_gross) * (1 - cost_rate) / (1 + cost_rate) - 1
            industry = complete[-1].industry_id
            history_rows[symbol] = complete
            history_by_industry.setdefault(industry, []).append((symbol, prior_return))

        for industry, members in history_by_industry.items():
            if len(members) <= leaders_per_industry:
                continue
            ranked = sorted(members, key=lambda item: (-item[1], item[0]))
            leaders = ranked[:leaders_per_industry]
            leader_symbols = tuple(symbol for symbol, _ in leaders)
            leader_prior_return = sum(value for _, value in leaders) / len(leaders)
            outcome_by_symbol: dict[str, tuple[float, date, date]] = {}
            outcome_days = dates[as_of_index + 1:as_of_index + horizon + 1]
            for symbol, _prior_return in members:
                path: list[PriceBar] = []
                for day in outcome_days:
                    bar = by_day_symbol.get((day, symbol))
                    if bar is None or bar.suspended:
                        path = []
                        break
                    path.append(bar)
                    if bar.delisted:
                        break
                if not path:
                    continue
                entry_price = _research_price(history_rows[symbol][-1])
                exit_price = _research_price(path[-1])
                gross = exit_price / entry_price - 1
                net = (1 + gross) * (1 - cost_rate) / (1 + cost_rate) - 1
                outcome_by_symbol[symbol] = (
                    net, path[-1].day, max(bar.available_at for bar in path),
                )
            # Keep industry-relative comparisons on a single complete peer
            # set; do not let missing/delisted peers silently change the mean.
            if len(outcome_by_symbol) != len(members):
                continue
            if any(symbol not in outcome_by_symbol for symbol in leader_symbols):
                continue
            leader_return = sum(outcome_by_symbol[s][0] for s in leader_symbols) / len(leader_symbols)
            for symbol, prior_return in ranked[leaders_per_industry:]:
                initial_gap = leader_prior_return - prior_return
                if initial_gap <= 0 or symbol not in outcome_by_symbol:
                    continue
                candidate_return, end_day, candidate_available = outcome_by_symbol[symbol]
                peer_returns = [value[0] for peer, value in outcome_by_symbol.items() if peer != symbol]
                if not peer_returns:
                    continue
                industry_excess = candidate_return - sum(peer_returns) / len(peer_returns)
                remaining_gap = leader_return - candidate_return
                narrowed = remaining_gap < initial_gap
                candidate_positive = candidate_return > 0
                leaders_positive = leader_return >= 0
                recovered = candidate_positive and leaders_positive and narrowed
                available_at = max(
                    candidate_available,
                    *(outcome_by_symbol[leader][2] for leader in leader_symbols),
                    *(value[2] for peer, value in outcome_by_symbol.items() if peer != symbol),
                )
                labels.append(RecoveryLabel(
                    symbol=symbol, industry_id=industry, as_of=as_of,
                    end_day=end_day, available_at=available_at,
                    leader_symbols=leader_symbols,
                    initial_leader_gap=initial_gap,
                    candidate_return=candidate_return,
                    leader_basket_return=leader_return,
                    industry_excess_return=industry_excess,
                    remaining_gap=remaining_gap,
                    gap_narrowed=narrowed,
                    candidate_positive=candidate_positive,
                    leader_basket_positive=leaders_positive,
                    recovered=recovered,
                ))
    return sorted(labels, key=lambda item: (item.as_of, item.industry_id, item.symbol))


def purge_overlapping_labels(rows: Iterable[ForwardLabel], *, validation_start: date) -> list[ForwardLabel]:
    """Keep training observations whose outcome window ends before validation begins."""
    return [row for row in rows if row.as_of < validation_start and row.available_at < validation_start]


def _run_volume_limited_backtest(
    snapshot: list[PriceBar], *, financial_snapshot: list[FinancialObservation],
    initial_cash: float, lookback: int, hold_days: int, top_k: int,
    fee_rate: float, slippage_rate: float, sell_tax_rate: float,
    max_volume_participation: float, strategy: str,
    max_financial_age_days: int, max_debt_to_equity: float,
    max_price_to_earnings: float, entry_delay_sessions: int,
) -> BacktestResult:
    """Whole-share simulation with volume caps, limit locks, dividends and sell tax."""
    if any(bar.volume is None for bar in snapshot):
        raise ValueError("volume_limited execution requires volume for every price observation")
    dates = sorted({bar.day for bar in snapshot})
    by_day_symbol = {(bar.day, bar.symbol): bar for bar in snapshot}
    symbols = sorted({bar.symbol for bar in snapshot})
    explicit_delistings = {bar.symbol for bar in snapshot if bar.delisted}
    missing_terminal = [
        symbol for symbol in symbols
        if (dates[-1], symbol) not in by_day_symbol and symbol not in explicit_delistings
    ]
    if missing_terminal:
        raise ValueError(
            "price snapshot ends without a final observation or explicit delisting "
            f"settlement for: {', '.join(missing_terminal[:10])}"
        )

    value = initial_cash
    curve = [value]
    trades: list[BacktestTrade] = []
    total_costs = total_dividends = total_taxes = total_turnover = 0.0
    active_sessions: set[int] = set()
    partial_fills = unfilled_orders = 0
    quality_rejected = missing_financial = 0
    i = lookback - 1 + entry_delay_sessions
    cost_rate = fee_rate + slippage_rate
    while i < len(dates) - 1:
        signal_index = i - entry_delay_sessions
        signal_day, entry_day = dates[signal_index], dates[i]
        past: dict[str, list[PriceBar]] = {
            symbol: [
                by_day_symbol[(day, symbol)]
                for day in dates[max(0, signal_index - lookback + 1):signal_index + 1]
                if (day, symbol) in by_day_symbol
                and by_day_symbol[(day, symbol)].available_at <= signal_day
                and not by_day_symbol[(day, symbol)].suspended
                and not by_day_symbol[(day, symbol)].delisted
            ] for symbol in symbols
        }
        scores = []
        for symbol, rows in past.items():
            if len(rows) < lookback:
                continue
            entry = by_day_symbol.get((entry_day, symbol))
            if entry is None or entry.suspended or entry.delisted:
                continue
            scores.append((symbol, rows[-1].industry_id, _research_price(rows[-1]) / _research_price(rows[0]) - 1))
        selected_by_industry: dict[str, list[str]] = {}
        for industry in sorted({row[1] for row in scores}):
            peers = sorted((row for row in scores if row[1] == industry), key=lambda row: (-row[2], row[0]))
            leaders = peers[:top_k]
            if strategy in {"industry_equal", "market_index"}:
                selected_by_industry[industry] = [row[0] for row in peers]
            elif strategy == "leader":
                selected_by_industry[industry] = [row[0] for row in leaders]
            elif leaders:
                leader_return = sum(row[2] for row in leaders) / len(leaders)
                laggards = [row for row in peers[top_k:] if row[2] < leader_return]
                laggards.sort(key=lambda row: (-(leader_return - row[2]), row[2], row[0]))
                if strategy == "laggard_quality":
                    eligible = []
                    for candidate in laggards:
                        passes, missing = _financial_quality_at(
                            financial_snapshot, symbol=candidate[0], as_of=signal_day,
                            max_age_days=max_financial_age_days,
                            max_debt_to_equity=max_debt_to_equity,
                            max_price_to_earnings=max_price_to_earnings,
                        )
                        if passes:
                            eligible.append(candidate)
                        else:
                            quality_rejected += 1
                            missing_financial += int(missing)
                    laggards = eligible
                selected_by_industry[industry] = [row[0] for row in laggards[:top_k]]
        selected_by_industry = {industry: members for industry, members in selected_by_industry.items() if members}
        selected = [symbol for members in selected_by_industry.values() for symbol in members]
        weights = {
            symbol: 1 / len(selected_by_industry) / len(members)
            for members in selected_by_industry.values() for symbol in members
        }
        if not selected:
            curve.append(value)
            i += hold_days
            continue

        segment_start = value
        daily_components = [0.0] * len(dates)
        daily_low_components = [0.0] * len(dates)
        max_exit_index = i
        has_open_position = False
        for symbol in selected:
            entry = by_day_symbol[(entry_day, symbol)]
            allocation = segment_start * weights[symbol]
            target_shares = floor(allocation / (entry.close * (1 + cost_rate)))
            entry_capacity = floor((entry.volume or 0) * max_volume_participation)
            shares_bought = 0 if entry.limit_up else min(target_shares, entry_capacity)
            if shares_bought <= 0:
                unfilled_orders += 1
                continue
            if shares_bought < target_shares:
                partial_fills += 1
            entry_was_partial = shares_bought < target_shares
            entry_notional = shares_bought * entry.close
            total_turnover += entry_notional
            buy_cost = entry_notional * cost_rate
            spend = entry_notional + buy_cost
            total_costs += buy_cost
            remaining = shares_bought
            shares_sold = 0
            sold_gross = sold_net = dividends = 0.0
            last_price = entry.close
            last_sold_index = len(dates) - 1
            trade_exit_index = len(dates) - 1
            trade_components = [0.0] * len(dates)
            trade_low_components = [0.0] * len(dates)
            first_exit_day = min(i + hold_days, len(dates) - 1)
            for day_index in range(i, len(dates)):
                day = dates[day_index]
                bar = by_day_symbol.get((day, symbol))
                low_mark = last_price
                if bar is not None:
                    if not bar.suspended:
                        last_price = bar.close
                        low_mark = bar.low if bar.low is not None else bar.close
                    if remaining > 0:
                        dividends += remaining * bar.dividend_per_share
                    remaining_before_sale = remaining
                    sold_net_before_sale = sold_net
                    if day_index >= first_exit_day and remaining > 0:
                        if bar.delisted:
                            fill_shares = remaining
                        elif bar.suspended or bar.limit_down:
                            fill_shares = 0
                        else:
                            fill_shares = min(remaining, floor((bar.volume or 0) * max_volume_participation))
                        if fill_shares > 0:
                            if fill_shares < remaining:
                                partial_fills += 1
                            sold_gross += fill_shares * bar.close
                            sale_cost = fill_shares * bar.close * cost_rate
                            sale_tax = fill_shares * bar.close * sell_tax_rate
                            total_costs += sale_cost
                            total_taxes += sale_tax
                            sold_net += fill_shares * bar.close - sale_cost - sale_tax
                            shares_sold += fill_shares
                            remaining -= fill_shares
                            last_sold_index = day_index
                            trade_exit_index = day_index
                        elif day_index >= first_exit_day:
                            unfilled_orders += 1
                    if remaining == 0:
                        max_exit_index = max(max_exit_index, day_index)
                elif day_index >= first_exit_day and remaining > 0:
                    unfilled_orders += 1
                    remaining_before_sale = remaining
                    sold_net_before_sale = sold_net
                else:
                    remaining_before_sale = remaining
                    sold_net_before_sale = sold_net
                mark_value = sold_net + dividends + remaining * last_price - spend
                trade_components[day_index] = mark_value
                trade_low_components[day_index] = (
                    sold_net_before_sale + dividends + remaining_before_sale * low_mark - spend
                )
                if remaining == 0:
                    break
            last_component_index = max(
                (index for index, amount in enumerate(trade_components) if amount != 0),
                default=i,
            )
            final_component = trade_components[last_component_index]
            for carry_index in range(last_component_index + 1, len(dates)):
                trade_components[carry_index] = final_component
                trade_low_components[carry_index] = final_component
            for day_index, amount in enumerate(trade_components):
                daily_components[day_index] += amount
                daily_low_components[day_index] += trade_low_components[day_index]
            total_dividends += dividends
            if remaining > 0:
                max_exit_index = len(dates) - 1
                has_open_position = True
                trade_exit_index = len(dates) - 1
            elif shares_sold:
                max_exit_index = max(max_exit_index, last_sold_index)
            gross_return = (sold_gross + dividends + remaining * last_price) / entry_notional - 1
            net_return = (sold_net + dividends + remaining * last_price) / spend - 1
            total_turnover += sold_gross
            if remaining > 0:
                status = "partial_exit_marked" if shares_sold else "marked_to_last_close"
            elif entry_was_partial:
                status = "partial_entry_closed"
            else:
                status = "closed"
            trades.append(BacktestTrade(
                symbol, entry_day, dates[trade_exit_index], gross_return, net_return,
                status, shares_bought, shares_sold,
            ))

        if not trades or all(trade.entry_day != entry_day for trade in trades):
            curve.append(value)
            i += hold_days
            continue
        segment_end_index = len(dates) - 1 if has_open_position else max_exit_index
        active_sessions.update(range(i, segment_end_index + 1))
        for day_index in range(i, segment_end_index + 1):
            curve.append(segment_start + daily_low_components[day_index])
            curve.append(segment_start + daily_components[day_index])
        value = segment_start + daily_components[segment_end_index]
        i = len(dates) if has_open_position else max(i + hold_days, segment_end_index)

    peak = curve[0]
    drawdown = 0.0
    for point in curve:
        peak = max(peak, point)
        drawdown = max(drawdown, (peak - point) / peak)
    return BacktestResult(
        tuple(trades), value, value / initial_cash - 1, drawdown, total_costs,
        quality_rejected, missing_financial, "volume_limited", total_dividends,
        total_taxes, partial_fills, unfilled_orders,
        **_trade_summary(
            trades, turnover=total_turnover / initial_cash,
            active_sessions=active_sessions, total_sessions=len(dates),
        ),
    )


def run_long_only_backtest(
    bars: Iterable[PriceBar], *, initial_cash: float = 1_000_000,
    lookback: int = 20, hold_days: int = 5, top_k: int = 1,
    fee_rate: float = 0.0015, slippage_rate: float = 0.0005,
    strategy: str = "leader", financials: Iterable[FinancialObservation] = (),
    max_financial_age_days: int = 550, max_debt_to_equity: float = 2.0,
    max_price_to_earnings: float = 50.0,
    execution_model: str = "cost_only", max_volume_participation: float = 0.01,
    sell_tax_rate: float = 0.0, entry_delay_sessions: int = 1,
) -> BacktestResult:
    """Backtest an industry leader basket or a gap-based laggard basket.

    Decisions use closes available on the signal date. Entries occur after the
    configured number of sessions at that day's close; open positions are marked
    at the last available close. `volume_limited` adds whole-share and daily
    volume caps, limit locks, dividend cashflows, and sell-side tax.
    `laggard_gap` is a diagnostic gap-only baseline. `laggard_quality` applies
    a versioned PIT screen for positive net income/cash flow and bounded leverage
    and P/E, using only the newest financial observation available by signal day.
    """
    if initial_cash <= 0 or lookback < 2 or hold_days < 1 or top_k < 1 or strategy not in {"leader", "industry_equal", "market_index", "laggard_gap", "laggard_quality"}:
        raise ValueError("invalid backtest parameters")
    if max_financial_age_days < 1 or max_debt_to_equity < 0 or max_price_to_earnings <= 0:
        raise ValueError("invalid financial quality thresholds")
    if execution_model not in {"cost_only", "volume_limited"}:
        raise ValueError("execution_model must be cost_only or volume_limited")
    if entry_delay_sessions < 1 or entry_delay_sessions > 10:
        raise ValueError("entry_delay_sessions must be between 1 and 10")
    if not 0 < max_volume_participation <= 1 or not 0 <= sell_tax_rate < 1:
        raise ValueError("invalid volume participation or sell tax rate")
    if min(fee_rate, slippage_rate) < 0 or fee_rate + slippage_rate >= 1:
        raise ValueError("invalid transaction cost")
    snapshot = validate_bars(bars)
    snapshot = [bar for bar in snapshot if bar.is_benchmark == (strategy == "market_index")]
    financial_snapshot = validate_financial_observations(financials)
    if not snapshot:
        raise ValueError("price snapshot has no bars for the selected strategy")
    if any(bar.available_at > bar.day for bar in snapshot):
        raise ValueError(
            "backtest requires price observations available on their trading day; "
            "late-arriving prices cannot be treated as historical fills"
        )
    if execution_model == "volume_limited":
        return _run_volume_limited_backtest(
            snapshot, financial_snapshot=financial_snapshot,
            initial_cash=initial_cash, lookback=lookback, hold_days=hold_days,
            top_k=top_k, fee_rate=fee_rate, slippage_rate=slippage_rate,
            sell_tax_rate=sell_tax_rate,
            max_volume_participation=max_volume_participation,
            strategy=strategy, max_financial_age_days=max_financial_age_days,
            max_debt_to_equity=max_debt_to_equity,
            max_price_to_earnings=max_price_to_earnings,
            entry_delay_sessions=entry_delay_sessions,
        )
    dates = sorted({b.day for b in snapshot})
    by_day_symbol = {(b.day, b.symbol): b for b in snapshot}
    symbols = sorted({b.symbol for b in snapshot})
    explicit_delistings = {bar.symbol for bar in snapshot if bar.delisted}
    missing_terminal = [
        symbol for symbol in symbols
        if (dates[-1], symbol) not in by_day_symbol and symbol not in explicit_delistings
    ]
    if missing_terminal:
        raise ValueError(
            "price snapshot ends without a final observation or explicit delisting "
            f"settlement for: {', '.join(missing_terminal[:10])}"
        )
    trades: list[BacktestTrade] = []
    quality_rejected_candidates = 0
    missing_financial_candidates = 0
    total_turnover = 0.0
    active_sessions: set[int] = set()
    value = initial_cash
    curve = [value]
    costs = 0.0
    i = lookback - 1 + entry_delay_sessions
    cost_rate = fee_rate + slippage_rate
    while i < len(dates) - 1:
        signal_index = i - entry_delay_sessions
        signal_day, entry_day = dates[signal_index], dates[i]
        target_exit_index = min(i + hold_days, len(dates) - 1)
        past = {
            s: [
                by_day_symbol[(d, s)] for d in dates[max(0, signal_index - lookback + 1):signal_index + 1]
                if (d, s) in by_day_symbol
                and by_day_symbol[(d, s)].available_at <= signal_day
                and not by_day_symbol[(d, s)].suspended
                and not by_day_symbol[(d, s)].delisted
            ]
            for s in symbols
        }
        scores = []
        for symbol, rows in past.items():
            if len(rows) < lookback:
                continue
            current = by_day_symbol.get((entry_day, symbol))
            if current is None or current.suspended or current.delisted:
                continue
            scores.append((
                symbol, rows[-1].industry_id,
                _research_price(rows[-1]) / _research_price(rows[0]) - 1,
            ))
        selected_by_industry: dict[str, list[str]] = {}
        for industry in sorted({x[1] for x in scores}):
            peers = sorted((x for x in scores if x[1] == industry), key=lambda x: (-x[2], x[0]))
            leaders = peers[:top_k]
            if strategy in {"industry_equal", "market_index"}:
                selected_by_industry[industry] = [row[0] for row in peers]
            elif strategy == "leader":
                selected_by_industry[industry] = [x[0] for x in leaders]
            elif leaders:
                leader_return = sum(item[2] for item in leaders) / len(leaders)
                laggards = [item for item in peers[top_k:] if item[2] < leader_return]
                laggards.sort(key=lambda item: (-(leader_return - item[2]), item[2], item[0]))
                if strategy == "laggard_quality":
                    eligible = []
                    for candidate in laggards:
                        passes, missing = _financial_quality_at(
                            financial_snapshot, symbol=candidate[0], as_of=signal_day,
                            max_age_days=max_financial_age_days,
                            max_debt_to_equity=max_debt_to_equity,
                            max_price_to_earnings=max_price_to_earnings,
                        )
                        if passes:
                            eligible.append(candidate)
                        else:
                            quality_rejected_candidates += 1
                            missing_financial_candidates += int(missing)
                    laggards = eligible
                selected_by_industry[industry] = [item[0] for item in laggards[:top_k]]
        selected_by_industry = {industry: members for industry, members in selected_by_industry.items() if members}
        selected = [symbol for members in selected_by_industry.values() for symbol in members]
        weights = {
            symbol: 1 / len(selected_by_industry) / len(members)
            for members in selected_by_industry.values() for symbol in members
        }
        if not selected:
            curve.append(value)
            i += hold_days
            continue
        segment_start = value
        weighted_returns = []
        exits: dict[str, tuple[int, PriceBar, bool]] = {}
        for symbol in selected:
            entry = by_day_symbol[(entry_day, symbol)]
            # A suspension delays the close until the first available tradable
            # observation. If no such observation exists, retain the position
            # and mark it to its last tradable close at the data boundary.
            delisting_exit = next((
                (index, by_day_symbol[(dates[index], symbol)])
                for index in range(i + 1, target_exit_index + 1)
                if (dates[index], symbol) in by_day_symbol
                and by_day_symbol[(dates[index], symbol)].delisted
            ), None)
            exit_match = delisting_exit or next((
                (index, by_day_symbol[(dates[index], symbol)])
                for index in range(target_exit_index, len(dates))
                if (dates[index], symbol) in by_day_symbol
                and (by_day_symbol[(dates[index], symbol)].delisted
                     or not by_day_symbol[(dates[index], symbol)].suspended)
            ), None)
            if exit_match is None:
                available_marks = [
                    (index, by_day_symbol[(day, symbol)])
                    for index, day in enumerate(dates)
                    if index >= i and (day, symbol) in by_day_symbol
                    and not by_day_symbol[(day, symbol)].suspended
                ]
                exit_index, exit_bar = available_marks[-1]
                is_open = True
            else:
                exit_index, exit_bar = exit_match
                is_open = exit_index == len(dates) - 1 and not exit_bar.delisted
            exits[symbol] = (exit_index, exit_bar, is_open)
            gross = _research_price(exit_bar) / _research_price(entry) - 1
            # Reserve entry costs before sizing the position. Charging both
            # sides while allocating 100% of cash to the reference notional
            # implicitly borrows the entry fee/slippage from outside capital.
            net = (1 + gross) * (1 - cost_rate) / (1 + cost_rate) - 1
            weighted_returns.append((net, weights[symbol]))
            position_notional = segment_start * weights[symbol] / (1 + cost_rate)
            costs += position_notional * cost_rate
            costs += position_notional * (1 + gross) * cost_rate
            total_turnover += position_notional * (2 + gross)
            trades.append(BacktestTrade(
                symbol, entry_day, dates[exit_index], gross, net,
                "marked_to_last_close" if is_open else "closed",
            ))
        value = segment_start * (1 + sum(net * weight for net, weight in weighted_returns))
        # Mark the portfolio each session so maximum drawdown includes losses
        # inside a holding period, not only at rebalance dates.
        has_open_positions = any(exit[2] for exit in exits.values())
        segment_exit_index = (
            len(dates) - 1 if has_open_positions
            else max(exit[0] for exit in exits.values())
        )
        active_sessions.update(range(i, segment_exit_index + 1))
        for mark_index in range(i, segment_exit_index + 1):
            mark_day = dates[mark_index]
            relative_values = []
            for symbol in selected:
                entry = by_day_symbol[(entry_day, symbol)]
                symbol_exit_index, exit_bar, _is_open = exits[symbol]
                if mark_index >= symbol_exit_index:
                    marked = exit_bar
                else:
                    prior_marks = [
                        by_day_symbol[(dates[index], symbol)]
                        for index in range(i, mark_index + 1)
                        if (dates[index], symbol) in by_day_symbol
                        and not by_day_symbol[(dates[index], symbol)].suspended
                    ]
                    if not prior_marks:
                        continue
                    marked = prior_marks[-1]
                if marked.suspended:
                    continue
                relative_values.append(weights[symbol] * _research_price(marked) / _research_price(entry))
            if relative_values:
                # Entry spend includes transaction costs, so only the
                # cost-adjusted notional remains invested. Mark at liquidation
                # value by including the cost of selling at each observation.
                mark_value = segment_start / (1 + fee_rate + slippage_rate)
                mark_value *= sum(relative_values)
                mark_value *= (1 - fee_rate - slippage_rate)
                curve.append(mark_value)
        # Do not overlap a new basket with positions whose exits were delayed
        # by missing or suspended observations.
        i = len(dates) if has_open_positions else max(i + hold_days, segment_exit_index)
    peak = curve[0]
    drawdown = 0.0
    for point in curve:
        peak = max(peak, point)
        drawdown = max(drawdown, (peak - point) / peak)
    return BacktestResult(
        tuple(trades), value, value / initial_cash - 1, drawdown, costs,
        quality_rejected_candidates, missing_financial_candidates,
        **_trade_summary(
            trades, turnover=total_turnover / initial_cash,
            active_sessions=active_sessions, total_sessions=len(dates),
        ),
    )
