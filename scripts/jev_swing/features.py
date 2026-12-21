"""Point-in-time 2D tabular features (T, S, F) using bars strictly <= t."""
from __future__ import annotations

from typing import Dict, Tuple

import numpy as np

from data import MarketPanel

FEATURE_NAMES: Tuple[str, ...] = (
    # Own returns & momentum
    "ret_1d",
    "ret_5d",
    "ret_10d",
    "ret_20d",
    "ret_60d",
    "ret_120d",
    # Moving average structure
    "close_vs_ma10",
    "close_vs_ma20",
    "close_vs_ma60",
    "close_vs_ma120",
    "ma20_vs_ma60",
    "ma20_slope_5d",
    # Range, breakout, pullback, volatility
    "dist_high_20d",
    "dist_high_60d",
    "pos_range_20d",
    "atr14_pct",
    "vol_20d",
    "intraday_pos",
    # Volume & liquidity
    "vol_ratio_20d",
    "dvol_20d_rank",
    # Cross-sectional Relative Strength (same-day active universe)
    "rs_20d_rank",
    "rs_60d_rank",
    "rs_120d_rank",
    "excess_20d",
    "excess_60d",
    # Market regime & breadth (benchmark <= t)
    "bench_ret_5d",
    "bench_ret_20d",
    "bench_ret_60d",
    "bench_vs_ma20",
    "bench_vs_ma60",
    "bench_vol_20d",
    "breadth_ma20",
    "breadth_ma60",
)


def _rolling_mean(arr: np.ndarray, window: int) -> np.ndarray:
    """Strict causal rolling mean along axis 0; NaN until window finite obs exist."""
    t_len = arr.shape[0]
    out = np.full_like(arr, np.nan, dtype=np.float64)
    if t_len < window:
        return out
    finite = np.isfinite(arr)
    safe = np.where(finite, arr, 0.0)
    csum = np.cumsum(safe, axis=0)
    ccnt = np.cumsum(finite.astype(np.int64), axis=0)
    # idx >= window - 1
    win_sum = csum[window - 1 :].copy()
    win_cnt = ccnt[window - 1 :].copy()
    win_sum[1:] -= csum[:-window]
    win_cnt[1:] -= ccnt[:-window]
    valid = win_cnt == window
    out[window - 1 :] = np.where(valid, win_sum / window, np.nan)
    return out


def _rolling_std(arr: np.ndarray, window: int) -> np.ndarray:
    """Strict causal rolling std along axis 0."""
    t_len = arr.shape[0]
    out = np.full_like(arr, np.nan, dtype=np.float64)
    if t_len < window:
        return out
    for i in range(window - 1, t_len):
        sl = arr[i - window + 1 : i + 1]
        valid = np.all(np.isfinite(sl), axis=0)
        if np.any(valid):
            if sl.ndim == 1:
                if valid:
                    out[i] = float(np.std(sl))
            else:
                out[i, valid] = np.std(sl[:, valid], axis=0)
    return out


def _rolling_max(arr: np.ndarray, window: int) -> np.ndarray:
    """Strict causal rolling max along axis 0."""
    t_len = arr.shape[0]
    out = np.full_like(arr, np.nan, dtype=np.float64)
    for i in range(window - 1, t_len):
        sl = arr[i - window + 1 : i + 1]
        valid = np.all(np.isfinite(sl), axis=0)
        if np.any(valid):
            if sl.ndim == 1:
                if valid:
                    out[i] = float(np.max(sl))
            else:
                out[i, valid] = np.max(sl[:, valid], axis=0)
    return out


def _rolling_min(arr: np.ndarray, window: int) -> np.ndarray:
    """Strict causal rolling min along axis 0."""
    t_len = arr.shape[0]
    out = np.full_like(arr, np.nan, dtype=np.float64)
    for i in range(window - 1, t_len):
        sl = arr[i - window + 1 : i + 1]
        valid = np.all(np.isfinite(sl), axis=0)
        if np.any(valid):
            if sl.ndim == 1:
                if valid:
                    out[i] = float(np.min(sl))
            else:
                out[i, valid] = np.min(sl[:, valid], axis=0)
    return out


def _pct_return(close: np.ndarray, lag: int) -> np.ndarray:
    out = np.full_like(close, np.nan, dtype=np.float64)
    if close.shape[0] <= lag:
        return out
    prev = close[:-lag]
    curr = close[lag:]
    valid = np.isfinite(prev) & np.isfinite(curr) & (prev > 0)
    out[lag:] = np.where(valid, (curr / np.where(valid, prev, 1.0)) - 1.0, np.nan)
    return out


def _cross_sectional_rank(matrix: np.ndarray) -> np.ndarray:
    """Percentile rank in [0, 1] per row across finite columns."""
    t_len, s_len = matrix.shape
    out = np.full((t_len, s_len), np.nan, dtype=np.float64)
    for t in range(t_len):
        row = matrix[t]
        valid = np.isfinite(row)
        cnt = int(valid.sum())
        if cnt < 2:
            continue
        vals = row[valid]
        order = np.argsort(vals, kind="mergesort")
        ranks = np.empty(cnt, dtype=np.float64)
        ranks[order] = np.linspace(0.0, 1.0, cnt)
        # Handle ties by averaging ranks for identical values
        sorted_vals = vals[order]
        i = 0
        while i < cnt:
            j = i + 1
            while j < cnt and sorted_vals[j] == sorted_vals[i]:
                j += 1
            if j - i > 1:
                avg = float(np.mean(ranks[order[i:j]]))
                ranks[order[i:j]] = avg
            i = j
        out[t, valid] = ranks
    return out


def build_features(panel: MarketPanel) -> Tuple[np.ndarray, Dict[str, np.ndarray]]:
    """Compute causal (T, S, F) feature tensor and auxiliary arrays for rules/exits."""
    close = panel.close
    high = panel.high
    low = panel.low
    open_ = panel.open
    volume = panel.volume
    t_len, s_len = close.shape

    ret_1d = _pct_return(close, 1)
    ret_5d = _pct_return(close, 5)
    ret_10d = _pct_return(close, 10)
    ret_20d = _pct_return(close, 20)
    ret_60d = _pct_return(close, 60)
    ret_120d = _pct_return(close, 120)

    ma10 = _rolling_mean(close, 10)
    ma20 = _rolling_mean(close, 20)
    ma60 = _rolling_mean(close, 60)
    ma120 = _rolling_mean(close, 120)

    close_vs_ma10 = close / ma10 - 1.0
    close_vs_ma20 = close / ma20 - 1.0
    close_vs_ma60 = close / ma60 - 1.0
    close_vs_ma120 = close / ma120 - 1.0
    ma20_vs_ma60 = ma20 / ma60 - 1.0
    ma20_slope_5d = _pct_return(ma20, 5)

    high_20d = _rolling_max(high, 20)
    high_60d = _rolling_max(high, 60)
    low_20d = _rolling_min(low, 20)
    dist_high_20d = close / high_20d - 1.0
    dist_high_60d = close / high_60d - 1.0
    span_20d = high_20d - low_20d
    pos_range_20d = np.where(span_20d > 0, (close - low_20d) / np.where(span_20d > 0, span_20d, 1.0), np.nan)

    # True Range & ATR14
    prev_close = np.vstack([np.full((1, s_len), np.nan), close[:-1]])
    tr = np.maximum(
        high - low,
        np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)),
    )
    atr14 = _rolling_mean(tr, 14)
    atr14_pct = atr14 / close
    vol_20d = _rolling_std(ret_1d, 20)

    day_span = high - low
    intraday_pos = np.where(day_span > 0, (close - low) / np.where(day_span > 0, day_span, 1.0), 0.5)
    intraday_pos = np.where(np.isfinite(close) & np.isfinite(high) & np.isfinite(low), intraday_pos, np.nan)

    vol_ma20 = _rolling_mean(volume, 20)
    vol_ratio_20d = np.where(vol_ma20 > 0, volume / np.where(vol_ma20 > 0, vol_ma20, 1.0), np.nan)
    dollar_vol = close * volume
    dvol_ma20 = _rolling_mean(dollar_vol, 20)
    dvol_20d_rank = _cross_sectional_rank(dvol_ma20)

    rs_20d_rank = _cross_sectional_rank(ret_20d)
    rs_60d_rank = _cross_sectional_rank(ret_60d)
    rs_120d_rank = _cross_sectional_rank(ret_120d)

    # Benchmark regime features (strictly <= t)
    bclose = panel.bench_close
    b_ret_1d = _pct_return(bclose, 1)
    b_ret_5d = _pct_return(bclose, 5)
    b_ret_20d = _pct_return(bclose, 20)
    b_ret_60d = _pct_return(bclose, 60)
    b_ma20 = _rolling_mean(bclose, 20)
    b_ma60 = _rolling_mean(bclose, 60)
    b_vs_ma20 = bclose / b_ma20 - 1.0
    b_vs_ma60 = bclose / b_ma60 - 1.0
    b_vol_20d = _rolling_std(b_ret_1d, 20)

    excess_20d = ret_20d - b_ret_20d[:, None]
    excess_60d = ret_60d - b_ret_60d[:, None]

    # Market breadth across available symbols on day t
    valid_ma20 = np.isfinite(close) & np.isfinite(ma20)
    valid_ma60 = np.isfinite(close) & np.isfinite(ma60)
    cnt_ma20 = valid_ma20.sum(axis=1)
    cnt_ma60 = valid_ma60.sum(axis=1)
    breadth_ma20_1d = np.where(cnt_ma20 > 0, (valid_ma20 & (close > ma20)).sum(axis=1) / np.maximum(cnt_ma20, 1), np.nan)
    breadth_ma60_1d = np.where(cnt_ma60 > 0, (valid_ma60 & (close > ma60)).sum(axis=1) / np.maximum(cnt_ma60, 1), np.nan)

    def _bcast(v: np.ndarray) -> np.ndarray:
        return np.broadcast_to(v[:, None], (t_len, s_len)).copy()

    stack = [
        ret_1d,
        ret_5d,
        ret_10d,
        ret_20d,
        ret_60d,
        ret_120d,
        close_vs_ma10,
        close_vs_ma20,
        close_vs_ma60,
        close_vs_ma120,
        ma20_vs_ma60,
        ma20_slope_5d,
        dist_high_20d,
        dist_high_60d,
        pos_range_20d,
        atr14_pct,
        vol_20d,
        intraday_pos,
        vol_ratio_20d,
        dvol_20d_rank,
        rs_20d_rank,
        rs_60d_rank,
        rs_120d_rank,
        excess_20d,
        excess_60d,
        _bcast(b_ret_5d),
        _bcast(b_ret_20d),
        _bcast(b_ret_60d),
        _bcast(b_vs_ma20),
        _bcast(b_vs_ma60),
        _bcast(b_vol_20d),
        _bcast(breadth_ma20_1d),
        _bcast(breadth_ma60_1d),
    ]
    assert len(stack) == len(FEATURE_NAMES)
    features = np.stack(stack, axis=-1)

    aux = {
        "ma10": ma10,
        "ma20": ma20,
        "ma60": ma60,
        "ma120": ma120,
        "atr14": atr14,
        "atr14_pct": atr14_pct,
        "rs_20d_rank": rs_20d_rank,
        "rs_60d_rank": rs_60d_rank,
        "rs_120d_rank": rs_120d_rank,
        "dist_high_60d": dist_high_60d,
        "close_vs_ma20": close_vs_ma20,
        "ret_5d": ret_5d,
        "ret_20d": ret_20d,
        "vol_ratio_20d": vol_ratio_20d,
        "dvol_20d_rank": dvol_20d_rank,
        "bench_vs_ma20": b_vs_ma20,
        "bench_vs_ma60": b_vs_ma60,
        "bench_ret_20d": b_ret_20d,
        "breadth_ma20": breadth_ma20_1d,
        "breadth_ma60": breadth_ma60_1d,
    }
    return features, aux


def build_forward_net_returns(
    panel: MarketPanel,
    horizon: int,
    round_trip_cost: float,
) -> np.ndarray:
    """Label for day t: net return buying at (t+1 open) and selling at (t+1+horizon open).

    Returns NaN when entry or exit bar is missing/suspended (volume <= 0).
    """
    t_len, s_len = panel.open.shape
    labels = np.full((t_len, s_len), np.nan, dtype=np.float64)
    if t_len <= horizon + 1:
        return labels
    entry_open = panel.open[1 : t_len - horizon]
    entry_vol = panel.volume[1 : t_len - horizon]
    exit_open = panel.open[1 + horizon :]
    exit_vol = panel.volume[1 + horizon :]
    valid = (
        np.isfinite(entry_open)
        & np.isfinite(exit_open)
        & (entry_open > 0)
        & (exit_open > 0)
        & np.isfinite(entry_vol)
        & np.isfinite(exit_vol)
        & (entry_vol > 0)
        & (exit_vol > 0)
    )
    gross = np.where(valid, exit_open / np.where(valid, entry_open, 1.0) - 1.0, np.nan)
    labels[: t_len - horizon - 1] = gross - round_trip_cost
    return labels
