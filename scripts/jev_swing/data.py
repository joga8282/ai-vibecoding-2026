"""Read-only daily bar loader for the 215-symbol 5.5-year swing study."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
JEV_SIX_DIR = ROOT_DIR / "scripts" / "jev_six"
if str(JEV_SIX_DIR) not in sys.path:
    sys.path.insert(0, str(JEV_SIX_DIR))

try:
    from app.ai.history_store import read  # noqa: E402
except ImportError:
    read = None  # Standalone prod bundle without legacy app/ Parquet store

try:
    from universe6 import BASKETS, BENCH, base  # noqa: E402
except ImportError:
    BENCH = {"KR": "KOSPI0", "US": "SPY"}
    BASKETS = {}
    base = None

STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-v1"
REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-swing"

MARKET_CONFIG = {
    "KR": {
        "currency": "KRW",
        "initial_cash": 30_000_000.0,
        "buy_fee": 0.00015,
        "sell_fee": 0.00015,
        "sell_tax": 0.0020,
        "slippage": 0.0005,
        "benchmark": BENCH["KR"],
    },
    "US": {
        "currency": "USD",
        "initial_cash": 20_000.0,
        "buy_fee": 0.00015,
        "sell_fee": 0.00015,
        "sell_tax": 0.0,
        "slippage": 0.0005,
        "benchmark": BENCH["US"],
    },
}


class MarketPanel:
    """Aligned dense OHLCV arrays on a market's benchmark trading calendar."""

    def __init__(
        self,
        market: str,
        dates: List[str],
        symbols: List[str],
        seen_mask: np.ndarray,
        open_: np.ndarray,
        high: np.ndarray,
        low: np.ndarray,
        close: np.ndarray,
        volume: np.ndarray,
        bench_open: np.ndarray,
        bench_high: np.ndarray,
        bench_low: np.ndarray,
        bench_close: np.ndarray,
        bench_volume: np.ndarray,
    ):
        self.market = market
        self.dates = dates  # shape (T,)
        self.date_to_idx = {d: i for i, d in enumerate(dates)}
        self.symbols = symbols  # shape (S,)
        self.sym_to_idx = {s: i for i, s in enumerate(symbols)}
        self.seen_mask = seen_mask  # bool (S,): baskets 0..13 True, 14..17 unseen False
        self.open = open_  # float64 (T, S), NaN if absent
        self.high = high
        self.low = low
        self.close = close
        self.volume = volume
        self.bench_open = bench_open  # float64 (T,)
        self.bench_high = bench_high
        self.bench_low = bench_low
        self.bench_close = bench_close
        self.bench_volume = bench_volume

    @property
    def n_days(self) -> int:
        return len(self.dates)

    @property
    def n_symbols(self) -> int:
        return len(self.symbols)


def load_market_panel(market: str) -> MarketPanel:
    """Load all available daily bars for a market aligned to its benchmark calendar."""
    bench_sym = BENCH[market]
    bench_bars = read(base(market, bench_sym), market, bench_sym, "1d")
    if not bench_bars:
        raise RuntimeError(f"Benchmark daily bars missing for {market}:{bench_sym}")

    dates = [str(b["at"].date()) for b in bench_bars]
    date_idx = {d: i for i, d in enumerate(dates)}
    t_len = len(dates)

    bench_open = np.array([b["open"] for b in bench_bars], dtype=np.float64)
    bench_high = np.array([b["high"] for b in bench_bars], dtype=np.float64)
    bench_low = np.array([b["low"] for b in bench_bars], dtype=np.float64)
    bench_close = np.array([b["close"] for b in bench_bars], dtype=np.float64)
    bench_volume = np.array([b["volume"] for b in bench_bars], dtype=np.float64)

    seen_set = set(sum(BASKETS[market][:14], ()))
    all_syms = list(sum(BASKETS[market], ()))

    loaded_syms: List[str] = []
    loaded_bars: List[List[dict]] = []
    for sym in all_syms:
        bars = read(base(market, sym), market, sym, "1d")
        if bars:
            loaded_syms.append(sym)
            loaded_bars.append(bars)

    s_len = len(loaded_syms)
    open_ = np.full((t_len, s_len), np.nan, dtype=np.float64)
    high = np.full((t_len, s_len), np.nan, dtype=np.float64)
    low = np.full((t_len, s_len), np.nan, dtype=np.float64)
    close = np.full((t_len, s_len), np.nan, dtype=np.float64)
    volume = np.full((t_len, s_len), np.nan, dtype=np.float64)

    for j, bars in enumerate(loaded_bars):
        for b in bars:
            idx = date_idx.get(str(b["at"].date()))
            if idx is None:
                continue
            open_[idx, j] = b["open"]
            high[idx, j] = b["high"]
            low[idx, j] = b["low"]
            close[idx, j] = b["close"]
            volume[idx, j] = b["volume"]

    seen_mask = np.array([s in seen_set for s in loaded_syms], dtype=bool)
    return MarketPanel(
        market=market,
        dates=dates,
        symbols=loaded_syms,
        seen_mask=seen_mask,
        open_=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
        bench_open=bench_open,
        bench_high=bench_high,
        bench_low=bench_low,
        bench_close=bench_close,
        bench_volume=bench_volume,
    )
