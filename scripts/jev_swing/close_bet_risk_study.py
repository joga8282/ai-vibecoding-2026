"""Formalized Close-Betting + 0-100 Overheat/Resistance & Macro Risk Pattern Study (PAPER ONLY).

Implements & backtests the user-requested formalized trading pattern (zero look-ahead):
  1. Schedule & Execution Architecture (KR focus + US comparison):
       - 16:00 KST (t-1): Closing analysis selects candidate list from confirmed EOD bar.
       - 08:30 KST (t)  : Pre-market research report (buy/sell/watch opinion, no morning gap chase).
       - 14:00 KST (t)  : Afternoon research update (intraday trend/resistance & macro risk check).
       - 14:30~15:00 KST: Close-betting entry (`close[t]` proxy in daily OHLCV backtest) ONLY for
                          non-overheated list candidates in Safe/Caution risk zones.
                          Positions entered at `close[t]` begin stop/trailing checks from `t+1`!
  2. Stock Trendline/Resistance Overheat Score (0~100, strictly causal):
       - 35% 60d linear regression channel upper position (`z`)
       - 30% 60d & 120d support/resistance range upper proximity (`pos60`, `pos120`)
       - 20% 20d moving average overextension (`close / ma20 - 1`)
       - 15% RSI(14) overbought level
       - >= 70: Overheated / Resistance Warning -> Watch-only (blocks new close-bet entry).
  3. Macro Comprehensive Risk Intensity Index (0~100, strictly causal T-1 aligned for KR):
       - 20% Interest Rate (`TNX`: US 10Y Treasury level + 20d surge)
       - 20% Exchange Rate (`USDKRW`: level + 20d surge)
       - 15% Crude Oil (`WTI`: `CL=F` level + 20d inflation/recession shock)
       - 20% Volatility (`VIX`: absolute fear + spike vs MA20)
       - 15% Credit Spread (`HYG/IEF`: breakdown + 20d deterioration)
       - 10% Semiconductor/Cycle (`SOXX`: 5d/20d drawdown)
       - Zones: 0~39 Safe (100%), 40~64 Caution (50%), 65~79 Warning (25% or Watch), 80~100 Danger (0%).

Safety boundaries:
  - Strictly offline research / PAPER ONLY. Zero edits to `champion-paper/`, `ai-ops/`, `app/`, `data/`, `.env`.
"""
from __future__ import annotations

import csv
import json
import sys
from math import floor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
LGB_LIB = ROOT_DIR / ".tools" / "jev-integration-libs"
if LGB_LIB.exists() and str(LGB_LIB) not in sys.path:
    sys.path.insert(0, str(LGB_LIB))

from champion_paper import _load_theme_lookup  # noqa: E402
from champion_study import POL_CONC_3, _downsample_curve, build_multi_horizon_ai_ensemble  # noqa: E402
from channel_rotation_study import compute_causal_regression_channel  # noqa: E402
from collect_v3_macro_events import MACRO_DAILY_PATH, MACRO_DIR  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from engine import BacktestResult, ExitPolicy, Position, TradeRecord, _compute_metrics, benchmark_buy_and_hold, run_backtest  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _pct_return, _rolling_max, _rolling_mean, _rolling_min, build_features  # noqa: E402
from regime import classify_four_state_regime  # noqa: E402
from regime_switch_study import classify_stable_regime_v2  # noqa: E402
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402
from v3_macro_study import _align_series_causal  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS  # noqa: E402

OIL_WTI_PATH = MACRO_DIR / "oil_wti_daily.json"
OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261221-close-bet-risk-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-21-close-bet-risk-pattern"

PERIODS: List[Tuple[str, str, str]] = [
    ("full_4.5y", "2022-07-01", "2026-12-18"),
    ("recent_3y", "2023-12-19", "2026-12-18"),
    ("recent_1y", "2025-12-19", "2026-12-18"),
]

MACRO_WEIGHTS: Dict[str, float] = {
    "rate": 0.20,
    "fx": 0.20,
    "oil": 0.15,
    "vix": 0.20,
    "credit": 0.15,
    "semi": 0.10,
}

OVERHEAT_WEIGHTS: Dict[str, float] = {
    "trend_upper": 0.35,
    "sr_upper": 0.30,
    "ma20_ext": 0.20,
    "rsi": 0.15,
}


# ---------------------------------------------------------------------------
# 1. Strictly Causal 0~100 Macro Risk Intensity Index (Rate, FX, Oil, VIX, Credit, Semi)
# ---------------------------------------------------------------------------
def load_macro_with_oil(
    macro_path: Path = MACRO_DAILY_PATH,
    oil_path: Path = OIL_WTI_PATH,
) -> Dict[str, Dict[str, float]]:
    """Load macro_daily.json + oil_wti_daily.json into one merged dict without mutating originals."""
    merged: Dict[str, Dict[str, float]] = {}
    if macro_path.exists():
        merged.update(json.loads(macro_path.read_text(encoding="utf-8")))
    if oil_path.exists():
        oil_d = json.loads(oil_path.read_text(encoding="utf-8"))
        if isinstance(oil_d, dict) and "WTI" in oil_d:
            merged["WTI"] = oil_d["WTI"]
    return merged


def _causal_rolling_percentile(arr: np.ndarray, window: int = 252, min_periods: int = 30) -> np.ndarray:
    """Strict causal rolling percentile rank (0~100) of `arr[i]` within `arr[max(0, i-window+1):i+1]`."""
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    for i in range(n):
        v = arr[i]
        if not np.isfinite(v):
            continue
        start = max(0, i - window + 1)
        win = arr[start : i + 1]
        valid = win[np.isfinite(win)]
        if len(valid) < min_periods:
            continue
        out[i] = float(np.mean(valid <= v) * 100.0)
    return out


def compute_macro_risk_index(
    panel: MarketPanel,
    macro_raw: Dict[str, Dict[str, float]],
) -> Dict[str, np.ndarray]:
    """Compute strictly causal 0~100 Macro Risk Intensity Index & sub-scores aligned to `panel.dates`.

    For KR, all US-session indicators (`TNX`, `WTI`, `VIX`, `HYG`, `IEF`, `SOXX`) use `strict_before=True`
    so KR trading day `d` ONLY sees US closes strictly `< d` (zero look-ahead across timezones).
    """
    is_kr = panel.market == "KR"
    tnx = _align_series_causal(panel.dates, macro_raw.get("TNX", {}), strict_before=is_kr)
    fx = _align_series_causal(panel.dates, macro_raw.get("USDKRW", {}), strict_before=False)
    wti = _align_series_causal(panel.dates, macro_raw.get("WTI", {}), strict_before=is_kr)
    vix = _align_series_causal(panel.dates, macro_raw.get("VIX", {}), strict_before=is_kr)
    soxx = _align_series_causal(panel.dates, macro_raw.get("SOXX", {}), strict_before=is_kr)
    hyg = _align_series_causal(panel.dates, macro_raw.get("HYG", {}), strict_before=is_kr)
    ief = _align_series_causal(panel.dates, macro_raw.get("IEF", {}), strict_before=is_kr)

    credit = np.where(np.isfinite(hyg) & np.isfinite(ief) & (ief > 0), hyg / ief, np.nan)
    vix_ma20 = _rolling_mean(vix, 20)

    tnx_ret20 = _pct_return(tnx, 20)
    fx_ret20 = _pct_return(fx, 20)
    wti_ret20 = _pct_return(wti, 20)
    credit_ret20 = _pct_return(credit, 20)
    soxx_ret20 = _pct_return(soxx, 20)
    soxx_ret5 = _pct_return(soxx, 5)

    # 1) Interest Rate Risk (0~100)
    tnx_pct = _causal_rolling_percentile(tnx, 252)
    tnx_shock = np.clip(tnx_ret20 / 0.15, 0.0, 1.0) * 100.0
    rate_score = np.where(np.isfinite(tnx_pct) & np.isfinite(tnx_shock), 0.55 * tnx_pct + 0.45 * tnx_shock, np.nan)

    # 2) FX Risk (USD/KRW level + 20d depreciation shock, 0~100)
    fx_pct = _causal_rolling_percentile(fx, 252)
    fx_shock = np.clip(fx_ret20 / 0.04, 0.0, 1.0) * 100.0
    fx_score = np.where(np.isfinite(fx_pct) & np.isfinite(fx_shock), 0.50 * fx_pct + 0.50 * fx_shock, np.nan)

    # 3) Crude Oil Risk (WTI level + 20d inflation surge or severe recession crash, 0~100)
    wti_pct = _causal_rolling_percentile(wti, 252)
    oil_surge = np.clip(wti_ret20 / 0.15, 0.0, 1.0) * 100.0
    oil_crash = np.clip((-wti_ret20 - 0.10) / 0.15, 0.0, 1.0) * 100.0
    oil_shock = np.clip(0.75 * oil_surge + 0.25 * oil_crash, 0.0, 100.0)
    oil_score = np.where(np.isfinite(wti_pct) & np.isfinite(oil_shock), 0.45 * wti_pct + 0.55 * oil_shock, np.nan)

    # 4) VIX Volatility Fear (0~100)
    vix_lvl = np.clip((vix - 12.0) / 20.0, 0.0, 1.0) * 100.0
    vix_spike = np.where(
        np.isfinite(vix) & np.isfinite(vix_ma20) & (vix_ma20 > 0),
        np.clip((vix / vix_ma20 - 1.0) / 0.35, 0.0, 1.0) * 100.0,
        np.nan,
    )
    vix_score = np.where(np.isfinite(vix_lvl) & np.isfinite(vix_spike), 0.65 * vix_lvl + 0.35 * vix_spike, np.nan)

    # 5) Credit Spread Stress (HYG/IEF weakness, 0~100)
    cr_inv_pct = 100.0 - _causal_rolling_percentile(credit, 252)
    cr_drop = np.clip((-credit_ret20) / 0.035, 0.0, 1.0) * 100.0
    credit_score = np.where(np.isfinite(cr_inv_pct) & np.isfinite(cr_drop), 0.50 * cr_inv_pct + 0.50 * cr_drop, np.nan)

    # 6) Semiconductor / Global Cycle Drawdown (0~100)
    semi_20 = np.clip((-soxx_ret20) / 0.12, 0.0, 1.0) * 100.0
    semi_5 = np.clip((-soxx_ret5) / 0.08, 0.0, 1.0) * 100.0
    semi_score = np.where(np.isfinite(semi_20) & np.isfinite(semi_5), 0.60 * semi_20 + 0.40 * semi_5, np.nan)

    comps = {
        "rate": rate_score,
        "fx": fx_score,
        "oil": oil_score,
        "vix": vix_score,
        "credit": credit_score,
        "semi": semi_score,
    }
    n = panel.n_days
    total = np.full(n, 50.0, dtype=np.float64)
    for i in range(n):
        w_sum = 0.0
        v_sum = 0.0
        for k, w in MACRO_WEIGHTS.items():
            val = comps[k][i]
            if np.isfinite(val):
                v_sum += w * float(val)
                w_sum += w
        if w_sum > 0.0:
            total[i] = float(np.clip(v_sum / w_sum, 0.0, 100.0))

    return {
        "macro_risk_score": total,
        "rate_score": rate_score,
        "fx_score": fx_score,
        "oil_score": oil_score,
        "vix_score": vix_score,
        "credit_score": credit_score,
        "semi_score": semi_score,
        "tnx": tnx,
        "fx": fx,
        "wti": wti,
        "vix": vix,
        "credit": credit,
        "soxx": soxx,
    }


def classify_macro_zone(score: float) -> Tuple[str, str]:
    """Map 0~100 macro risk intensity score to zone code and Korean label."""
    if score < 40.0:
        return "SAFE", "매매 안정권"
    if score < 65.0:
        return "CAUTION", "주의·분할권"
    if score < 80.0:
        return "WARNING", "과열·위험권(관망)"
    return "DANGER", "고위험·차단권"


def macro_risk_to_size_mult(
    macro_risk_score: np.ndarray,
    base_size_mult: np.ndarray,
    block_threshold: float = 65.0,
    caution_threshold: float = 40.0,
) -> np.ndarray:
    """Combine base regime sizing with 0~100 macro risk zone cap (strictly causal)."""
    out = np.copy(base_size_mult).astype(np.float64)
    for i, sc in enumerate(macro_risk_score):
        if not np.isfinite(sc):
            continue
        if sc >= block_threshold:
            out[i] = 0.0
        elif sc >= caution_threshold:
            out[i] = min(out[i], 0.5)
    return out


def macro_risk_to_tiered_size_mult(
    macro_risk_score: np.ndarray,
    base_size_mult: np.ndarray,
    caution_lo: float = 40.0,
    caution_hi: float = 55.0,
    block_threshold: float = 65.0,
) -> np.ndarray:
    """Stricter 4-tier causal macro sizing: <40=100%, 40~54=50%, 55~64=25%, >=65=0%."""
    out = np.copy(base_size_mult).astype(np.float64)
    for i, sc in enumerate(macro_risk_score):
        if not np.isfinite(sc):
            continue
        if sc >= block_threshold:
            out[i] = 0.0
        elif sc >= caution_hi:
            out[i] = min(out[i], 0.25)
        elif sc >= caution_lo:
            out[i] = min(out[i], 0.50)
    return out


# ---------------------------------------------------------------------------
# 2. Strictly Causal 0~100 Stock Overheat / Resistance Warning Score
# ---------------------------------------------------------------------------
def _compute_rsi14(close: np.ndarray) -> np.ndarray:
    """Strictly causal Wilder-style rolling 14-day RSI across (T, N)."""
    t_len, n_sym = close.shape
    out = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    diff = np.diff(close, axis=0, prepend=np.nan)
    gain = np.where(np.isfinite(diff) & (diff > 0), diff, 0.0)
    loss = np.where(np.isfinite(diff) & (diff < 0), -diff, 0.0)
    avg_g = _rolling_mean(gain, 14)
    avg_l = _rolling_mean(loss, 14)
    valid = np.isfinite(avg_g) & np.isfinite(avg_l) & np.isfinite(close)
    rs = np.where(valid & (avg_l > 1e-12), avg_g / np.maximum(avg_l, 1e-12), np.where(valid & (avg_g > 0), 100.0, 0.0))
    out = np.where(valid, 100.0 - (100.0 / (1.0 + rs)), np.nan)
    return out


def compute_stock_overheat_score(panel: MarketPanel, aux: Dict[str, np.ndarray]) -> Dict[str, np.ndarray]:
    """Compute strictly causal 0~100 stock trendline/resistance overheat score for every (day, symbol).

    Components:
      - 35% Trendline upper proximity (`channel60.z`: -1.0 -> 0, +1.5 -> 100)
      - 30% Support/Resistance upper band (`0.5*pos60 + 0.5*pos120`, 0~100)
      - 20% 20d MA overextension (`close/ma20 - 1`: 0% -> 0, +15% -> 100)
      - 15% RSI(14) overbought (`40 -> 0, 80 -> 100`)
    """
    ch60 = compute_causal_regression_channel(panel.close, window=60, k_up=1.35, k_dn=1.15)
    z = ch60["z"]
    trend_upper = np.clip((z + 1.0) / 2.5, 0.0, 1.0) * 100.0

    h60 = _rolling_max(panel.high, 60)
    l60 = _rolling_min(panel.low, 60)
    pos60 = np.where(
        np.isfinite(h60) & np.isfinite(l60) & (h60 > l60),
        np.clip((panel.close - l60) / np.maximum(h60 - l60, 1e-9), 0.0, 1.0) * 100.0,
        np.nan,
    )
    h120 = _rolling_max(panel.high, 120)
    l120 = _rolling_min(panel.low, 120)
    pos120 = np.where(
        np.isfinite(h120) & np.isfinite(l120) & (h120 > l120),
        np.clip((panel.close - l120) / np.maximum(h120 - l120, 1e-9), 0.0, 1.0) * 100.0,
        pos60,
    )
    sr_upper = np.where(np.isfinite(pos60) & np.isfinite(pos120), 0.50 * pos60 + 0.50 * pos120, pos60)

    ma20 = aux["ma20"]
    ma20_ext = np.where(
        np.isfinite(ma20) & (ma20 > 0),
        np.clip((panel.close / ma20 - 1.0) / 0.15, 0.0, 1.0) * 100.0,
        np.nan,
    )
    rsi14 = _compute_rsi14(panel.close)
    rsi_sc = np.clip((rsi14 - 40.0) / 40.0, 0.0, 1.0) * 100.0

    # Weighted average over finite components (never leaks future)
    num = np.zeros_like(panel.close, dtype=np.float64)
    den = np.zeros_like(panel.close, dtype=np.float64)
    for arr, w in (
        (trend_upper, OVERHEAT_WEIGHTS["trend_upper"]),
        (sr_upper, OVERHEAT_WEIGHTS["sr_upper"]),
        (ma20_ext, OVERHEAT_WEIGHTS["ma20_ext"]),
        (rsi_sc, OVERHEAT_WEIGHTS["rsi"]),
    ):
        ok = np.isfinite(arr)
        num = np.where(ok, num + w * arr, num)
        den = np.where(ok, den + w, den)
    score = np.where(den > 0.0, np.clip(num / np.maximum(den, 1e-9), 0.0, 100.0), np.nan)
    return {
        "overheat_score": score,
        "trend_upper_score": trend_upper,
        "sr_upper_score": sr_upper,
        "ma20_ext_score": ma20_ext,
        "rsi_score": rsi_sc,
        "channel_z": z,
        "pos60": pos60,
        "pos120": pos120,
    }


def classify_overheat_zone(score: float) -> Tuple[str, str]:
    if not np.isfinite(score):
        return "UNKNOWN", "미산출"
    if score < 50.0:
        return "BUY_OK", "매수 안정권"
    if score < 70.0:
        return "CAUTION", "상단 주의권"
    return "OVERHEAT_WATCH", "과열권 진입(관망)"


# ---------------------------------------------------------------------------
# 3. Strictly Causal Close-Betting Backtest Engine (14:30~15:00 Close Proxy)
# ---------------------------------------------------------------------------
def run_close_bet_backtest(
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
    overheat_score: Optional[np.ndarray] = None,
    overheat_block_threshold: Optional[float] = 70.0,
    max_open_gap_pct: Optional[float] = None,
    max_close_chase_pct: Optional[float] = None,
    adverse_fill_frac: float = 0.0,
) -> BacktestResult:
    """Event-driven Close-Betting simulator (zero look-ahead).

    Daily timeline on trading day `t`:
      1. Morning OPEN: execute `pending_exit_reason` scheduled at `t-1` close.
      2. Intraday (existing positions held from `<= t-1` ONLY):
         evaluate gap-down SL / intraday SL / trailing stop / TP, update peak & schedule EOD exits.
      3. Afternoon 14:30~15:00 Close-Betting (`close[t]` proxy):
         - Candidate list comes strictly from `scores[t - 1, s] > 0` (yesterday 16:00 closing analysis).
         - Filters evaluated at close-betting decision time `t`:
             * Optional morning gap skip: `open[t] / close[t-1] - 1 > max_open_gap_pct`
             * Optional intraday chase skip: `close[t] / close[t-1] - 1 > max_close_chase_pct`
             * Optional overheat/resistance block: `overheat_score[t, s] >= overheat_block_threshold`
             * Macro/regime sizing cap: `size_mult_by_day[t]` (computed strictly causally at `t`!)
         - New positions fill at `close[t] * (1 + slippage)` + buy fee.
         - CRITICAL: Newly entered positions at `close[t]` are NOT stopped out by day `t`'s earlier
           intraday `low[t]`; their stop/trailing lifecycle starts strictly on day `t + 1`!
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

    cash = initial_cash
    positions: Dict[int, Position] = {}
    trades: List[TradeRecord] = []
    dates_out: List[str] = []
    eq_out = np.zeros(len(indices), dtype=np.float64)
    cash_out = np.zeros(len(indices), dtype=np.float64)
    npos_out = np.zeros(len(indices), dtype=np.int32)

    def _tradable(t: int, s: int) -> bool:
        return (
            np.isfinite(panel.open[t, s])
            and np.isfinite(panel.high[t, s])
            and np.isfinite(panel.low[t, s])
            and np.isfinite(panel.close[t, s])
            and panel.open[t, s] > 0
            and panel.close[t, s] > 0
            and np.isfinite(panel.volume[t, s])
            and panel.volume[t, s] > 0
        )

    def _close_pos(pos: Position, t: int, raw_exit: float, reason: str) -> None:
        nonlocal cash
        fill_exit = raw_exit * (1.0 - slippage_rate)
        gross_out = pos.shares * fill_exit
        sell_cost = gross_out * (sell_fee_rate + sell_tax_rate)
        net_out = gross_out - sell_cost
        cash += net_out
        gross_pnl = pos.shares * (raw_exit - pos.entry_price)
        exit_slip_cost = pos.shares * (raw_exit - fill_exit)
        total_cost = pos.entry_cost_paid + exit_slip_cost + sell_cost
        net_pnl = net_out - pos.entry_notional
        net_ret_pct = (net_pnl / pos.entry_notional) * 100.0 if pos.entry_notional > 0 else 0.0
        trades.append(
            TradeRecord(
                symbol=pos.symbol,
                entry_date=pos.entry_date,
                exit_date=panel.dates[t],
                entry_price=pos.entry_price,
                exit_price=raw_exit,
                shares=pos.shares,
                hold_days=t - pos.entry_day_idx,
                gross_pnl=gross_pnl,
                costs=total_cost,
                net_pnl=net_pnl,
                net_ret_pct=net_ret_pct,
                exit_reason=reason,
                signal_score=pos.signal_score,
            )
        )

    for out_k, t in enumerate(indices):
        # 1. Morning OPEN: execute scheduled exits from yesterday close
        for s in list(positions.keys()):
            pos = positions[s]
            if pos.pending_exit_reason is not None and _tradable(t, s):
                _close_pos(pos, t, float(panel.open[t, s]), pos.pending_exit_reason)
                del positions[s]

        # 2. Intraday stops & EOD exit scheduling ONLY for existing positions held from <= t-1
        for s in list(positions.keys()):
            pos = positions[s]
            if not _tradable(t, s):
                continue
            o = float(panel.open[t, s])
            h = float(panel.high[t, s])
            l = float(panel.low[t, s])
            c = float(panel.close[t, s])
            hold_days = t - pos.entry_day_idx

            fixed_sl = pos.entry_price * (1.0 - policy.stop_loss_pct)
            trail_sl = (
                pos.peak_price * (1.0 - policy.trailing_stop_pct)
                if (policy.trailing_stop_pct is not None and pos.trailing_active)
                else -1.0
            )
            eff_sl = max(fixed_sl, trail_sl)
            sl_label = "trailing_stop" if (trail_sl >= fixed_sl and trail_sl > 0) else "stop_loss"

            if o <= eff_sl:
                _close_pos(pos, t, o, f"{sl_label}_gap")
                del positions[s]
                continue
            if l <= eff_sl:
                _close_pos(pos, t, eff_sl, sl_label)
                del positions[s]
                continue

            if policy.take_profit_pct is not None:
                tp_lvl = pos.entry_price * (1.0 + policy.take_profit_pct)
                if o >= tp_lvl:
                    _close_pos(pos, t, o, "take_profit_gap")
                    del positions[s]
                    continue
                if h >= tp_lvl:
                    _close_pos(pos, t, tp_lvl, "take_profit")
                    del positions[s]
                    continue

            if h > pos.peak_price:
                pos.peak_price = h
            if (not pos.trailing_active) and pos.peak_price >= pos.entry_price * (1.0 + policy.trailing_activate_pct):
                pos.trailing_active = True

            if policy.max_hold_days and hold_days >= policy.max_hold_days:
                pos.pending_exit_reason = "max_hold"
            elif (
                policy.exit_below_ma20_after_days is not None
                and hold_days >= policy.exit_below_ma20_after_days
                and np.isfinite(ma20[t, s])
                and c < float(ma20[t, s])
            ):
                pos.pending_exit_reason = "below_ma20"

        # 3. Afternoon 14:30~15:00 Close-Betting (`close[t]` proxy) from yesterday's candidate list
        day_mult = float(size_mult_by_day[t]) if size_mult_by_day is not None else 1.0
        if t > 0 and day_mult > 0.0 and len(positions) < policy.max_positions:
            prev_scores = scores[t - 1]
            cands: List[Tuple[float, int]] = []
            for s in range(panel.n_symbols):
                if s in positions:
                    continue
                if allowed_symbols is not None and not allowed_symbols[s]:
                    continue
                sc = prev_scores[s]
                if not (np.isfinite(sc) and sc > 0.0):
                    continue
                if not _tradable(t, s):
                    continue
                prev_c = float(panel.close[t - 1, s]) if np.isfinite(panel.close[t - 1, s]) else 0.0
                if prev_c > 0:
                    if max_open_gap_pct is not None and (float(panel.open[t, s]) / prev_c - 1.0) > max_open_gap_pct:
                        continue
                    if max_close_chase_pct is not None and (float(panel.close[t, s]) / prev_c - 1.0) > max_close_chase_pct:
                        continue
                if overheat_score is not None and overheat_block_threshold is not None:
                    oh = overheat_score[t, s]
                    if np.isfinite(oh) and oh >= overheat_block_threshold:
                        continue
                cands.append((float(sc), s))
            cands.sort(key=lambda x: (-x[0], x[1]))

            if cands:
                # Current equity at close before entering
                cur_eq = cash + sum(
                    pos.shares * (float(panel.close[t, s]) if np.isfinite(panel.close[t, s]) else pos.entry_price)
                    for s, pos in positions.items()
                )
                slot_budget = (cur_eq / float(policy.max_positions)) * day_mult
                for sc, s in cands:
                    if len(positions) >= policy.max_positions:
                        break
                    raw_c = float(panel.close[t, s])
                    if adverse_fill_frac > 0.0 and np.isfinite(panel.high[t, s]):
                        raw_c = raw_c + float(adverse_fill_frac) * max(float(panel.high[t, s]) - raw_c, 0.0)
                    fill_c = raw_c * (1.0 + slippage_rate)
                    unit = fill_c * (1.0 + buy_fee_rate)
                    shares = int(floor(min(slot_budget, cash) / unit))
                    if shares <= 0:
                        continue
                    notional_fill = shares * fill_c
                    bfee = notional_fill * buy_fee_rate
                    debit = notional_fill + bfee
                    if debit > cash + 1e-6:
                        continue
                    cash -= debit
                    positions[s] = Position(
                        symbol_idx=s,
                        symbol=panel.symbols[s],
                        entry_day_idx=t,
                        entry_date=panel.dates[t],
                        entry_price=raw_c,
                        fill_entry_price=fill_c,
                        shares=shares,
                        entry_cost_paid=shares * (fill_c - raw_c) + bfee,
                        entry_notional=debit,
                        peak_price=raw_c,
                        trailing_active=(policy.trailing_activate_pct <= 0.0),
                        signal_score=sc,
                    )

        # 4. EOD mark-to-market
        eod_eq = cash + sum(
            pos.shares * (float(panel.close[t, s]) if np.isfinite(panel.close[t, s]) else pos.entry_price)
            for s, pos in positions.items()
        )
        dates_out.append(panel.dates[t])
        eq_out[out_k] = eod_eq
        cash_out[out_k] = cash
        npos_out[out_k] = len(positions)

    metrics = _compute_metrics(initial_cash, dates_out, eq_out, npos_out, trades)
    return BacktestResult(
        market=panel.market,
        strategy=strategy_name,
        start_date=dates_out[0],
        end_date=dates_out[-1],
        cost_mult=cost_mult,
        dates=dates_out,
        equity=eq_out,
        cash=cash_out,
        n_positions=npos_out,
        trades=trades,
        metrics=metrics,
    )


# ---------------------------------------------------------------------------
# 4. Full Ablation Study & Report Generation (KR 158 & US 284, 4.5y + Years + 1.5x)
# ---------------------------------------------------------------------------
def _pack_row(market: str, period: str, name: str, label: str, res: BacktestResult, res_15: Optional[BacktestResult]) -> dict:
    m = res.metrics
    return {
        "market": market,
        "period": period,
        "strategy": name,
        "label": label,
        "cum_ret_pct": round(m["cum_ret_pct"], 2),
        "cagr_pct": round(m["cagr_pct"], 2),
        "sharpe": round(m["sharpe"], 2),
        "mdd_pct": round(-m["mdd_pct"], 2),
        "calmar": round(m["cagr_pct"] / max(m["mdd_pct"], 0.1), 2),
        "n_trades": int(m["n_trades"]),
        "win_rate_pct": round(m["win_rate_pct"], 1),
        "profit_factor": round(m["profit_factor"], 2),
        "exposure_pct": round(m["exposure_pct"], 1),
        "cost15_ret_pct": round(res_15.metrics["cum_ret_pct"], 2) if res_15 is not None else None,
        "cost15_sharpe": round(res_15.metrics["sharpe"], 2) if res_15 is not None else None,
    }


def _evaluate_market(market: str, macro_raw: Dict[str, Dict[str, float]]) -> dict:
    print(f"\n[{market}] Loading expanded panel, features, AI ensemble, macro 0-100 & overheat 0-100...")
    panel, sym_meta = load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()
    features, aux = build_features(panel)
    target_mode = "excess" if market == "KR" else "raw"
    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, features, mode=target_mode)
    _, base_size_v1, _ = classify_four_state_regime(panel, aux)
    _, base_size_v2, _ = classify_stable_regime_v2(panel, aux)

    macro_idx = compute_macro_risk_index(panel, macro_raw)
    oh_idx = compute_stock_overheat_score(panel, aux)
    macro_score = macro_idx["macro_risk_score"]
    oh_score = oh_idx["overheat_score"]

    # Base strategy scores (exact KR_M2 / US_M2)
    if market == "KR":
        v2_rule, _ = build_bot5_v2_scores(panel, features, aux, ens_pred)
        sc_mat = np.where(np.isfinite(v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * v2_rule, np.nan)
        allow_mask = np.array([sym_meta.get(s, {}).get("tier") == "대형우량주" for s in panel.symbols], dtype=bool)
    else:
        rs_b = score_rule_momentum(panel, aux, use_regime=False)
        abs_g = build_absolute_momentum_guard(panel, features, aux)
        ma240 = _rolling_mean(panel.close, 240)
        above_240 = (~np.isfinite(ma240)) | (panel.close >= ma240)
        sc_mat = np.where(
            above_240 & np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70),
            0.55 * ens_rank + 0.45 * aux["rs_60d_rank"],
            np.nan,
        )
        allow_mask = np.ones(panel.n_symbols, dtype=bool)

    sz_macro_65 = macro_risk_to_size_mult(macro_score, base_size_v2, block_threshold=65.0, caution_threshold=40.0)
    sz_macro_75 = macro_risk_to_size_mult(macro_score, base_size_v2, block_threshold=75.0, caution_threshold=45.0)
    # Note: for open-entry baseline B0, size_mult_by_day[t] represents t-1's regime (matching engine.py contract)
    base_size_v1_shifted = np.concatenate([[base_size_v1[0]], base_size_v1[:-1]])

    variants = [
        ("B0_OPEN_BASE", "기존 기준선: 익일 시가(Open) 진입 (v1 장세)", "open", base_size_v1_shifted, None, None, None),
        ("P1_CLOSE_ONLY", "패턴1: 종가배팅(14:30~15:00) 전환만 적용", "close", base_size_v2, None, None, None),
        ("P2_CLOSE_OVERHEAT70", "패턴2: 종가배팅 + 추세선/저항 과열(>=70) 관망 차단", "close", base_size_v2, 70.0, None, None),
        ("P3_CLOSE_MACRO65", "패턴3: 종가배팅 + 거시위험 0~100(>=65 차단 · 40~64 50%)", "close", sz_macro_65, None, None, None),
        ("P4_FULL_STRICT65", "패턴4(보수): 종가배팅 + 과열>=70 차단 + 거시>=65 차단 + 급등(>4%) 제외", "close", sz_macro_65, 70.0, 0.03, 0.04),
        ("P5_FULL_BALANCED75", "패턴5(균형): 종가배팅 + 과열>=75 차단 + 거시>=75 차단 + 급등(>5%) 제외", "close", sz_macro_75, 75.0, 0.04, 0.05),
    ]

    rows: List[dict] = []
    yearly: Dict[str, Dict[str, float]] = {}
    curves_45: Dict[str, List[dict]] = {}

    for pname, sd, ed in PERIODS:
        bm = benchmark_buy_and_hold(panel, sd, ed)
        if pname == "full_4.5y":
            curves_45["BENCHMARK"] = _downsample_curve(bm.dates, bm.equity, step=5)
        for vcode, vlabel, mode, sz_arr, oh_th, gap_th, chase_th in variants:
            if mode == "open":
                r1 = run_backtest(panel, sc_mat, aux["ma20"], POL_CONC_3, sd, ed, vcode, cost_mult=1.0, allowed_symbols=allow_mask, size_mult_by_day=sz_arr)
                r15 = run_backtest(panel, sc_mat, aux["ma20"], POL_CONC_3, sd, ed, vcode, cost_mult=1.5, allowed_symbols=allow_mask, size_mult_by_day=sz_arr) if pname == "full_4.5y" else None
            else:
                r1 = run_close_bet_backtest(
                    panel, sc_mat, aux["ma20"], POL_CONC_3, sd, ed, vcode,
                    cost_mult=1.0, allowed_symbols=allow_mask, size_mult_by_day=sz_arr,
                    overheat_score=oh_score if oh_th is not None else None,
                    overheat_block_threshold=oh_th,
                    max_open_gap_pct=gap_th,
                    max_close_chase_pct=chase_th,
                )
                r15 = (
                    run_close_bet_backtest(
                        panel, sc_mat, aux["ma20"], POL_CONC_3, sd, ed, vcode,
                        cost_mult=1.5, allowed_symbols=allow_mask, size_mult_by_day=sz_arr,
                        overheat_score=oh_score if oh_th is not None else None,
                        overheat_block_threshold=oh_th,
                        max_open_gap_pct=gap_th,
                        max_close_chase_pct=chase_th,
                    )
                    if pname == "full_4.5y"
                    else None
                )
            rows.append(_pack_row(market, pname, vcode, vlabel, r1, r15))
            if pname == "full_4.5y":
                curves_45[vcode] = _downsample_curve(r1.dates, r1.equity, step=5)

    # Year-by-year breakdown (2022H2 ~ 2026)
    for yname, ysd, yed in YEAR_WINDOWS:
        ymap: Dict[str, float] = {}
        for vcode, _, mode, sz_arr, oh_th, gap_th, chase_th in variants:
            if mode == "open":
                ry = run_backtest(panel, sc_mat, aux["ma20"], POL_CONC_3, ysd, yed, vcode, cost_mult=1.0, allowed_symbols=allow_mask, size_mult_by_day=sz_arr)
            else:
                ry = run_close_bet_backtest(
                    panel, sc_mat, aux["ma20"], POL_CONC_3, ysd, yed, vcode,
                    cost_mult=1.0, allowed_symbols=allow_mask, size_mult_by_day=sz_arr,
                    overheat_score=oh_score if oh_th is not None else None,
                    overheat_block_threshold=oh_th,
                    max_open_gap_pct=gap_th,
                    max_close_chase_pct=chase_th,
                )
            ymap[vcode] = round(ry.metrics["cum_ret_pct"], 2)
        yearly[yname] = ymap

    # Macro zone distribution over full_4.5y
    idx_45 = [i for i, d in enumerate(panel.dates) if "2022-07-01" <= d <= "2026-12-18"]
    sc_45 = macro_score[idx_45]
    zone_dist = {
        "SAFE_0_39": round(float(np.mean(sc_45 < 40.0) * 100.0), 1),
        "CAUTION_40_64": round(float(np.mean((sc_45 >= 40.0) & (sc_45 < 65.0)) * 100.0), 1),
        "WARNING_65_79": round(float(np.mean((sc_45 >= 65.0) & (sc_45 < 80.0)) * 100.0), 1),
        "DANGER_80_100": round(float(np.mean(sc_45 >= 80.0) * 100.0), 1),
    }

    # Latest snapshot (2026-12-18) macro 0-100 & top stock overheat 0-100 examples
    li = panel.n_days - 1
    latest_macro_sc = round(float(macro_score[li]), 1)
    mz_code, mz_label = classify_macro_zone(latest_macro_sc)
    latest_macro = {
        "as_of_date": panel.dates[li],
        "total_score": latest_macro_sc,
        "zone_code": mz_code,
        "zone_label": mz_label,
        "sub_scores": {
            "rate": round(float(macro_idx["rate_score"][li]), 1) if np.isfinite(macro_idx["rate_score"][li]) else None,
            "fx": round(float(macro_idx["fx_score"][li]), 1) if np.isfinite(macro_idx["fx_score"][li]) else None,
            "oil": round(float(macro_idx["oil_score"][li]), 1) if np.isfinite(macro_idx["oil_score"][li]) else None,
            "vix": round(float(macro_idx["vix_score"][li]), 1) if np.isfinite(macro_idx["vix_score"][li]) else None,
            "credit": round(float(macro_idx["credit_score"][li]), 1) if np.isfinite(macro_idx["credit_score"][li]) else None,
            "semi": round(float(macro_idx["semi_score"][li]), 1) if np.isfinite(macro_idx["semi_score"][li]) else None,
        },
        "raw": {
            "TNX": round(float(macro_idx["tnx"][li]), 3) if np.isfinite(macro_idx["tnx"][li]) else None,
            "USDKRW": round(float(macro_idx["fx"][li]), 1) if np.isfinite(macro_idx["fx"][li]) else None,
            "WTI": round(float(macro_idx["wti"][li]), 2) if np.isfinite(macro_idx["wti"][li]) else None,
            "VIX": round(float(macro_idx["vix"][li]), 2) if np.isfinite(macro_idx["vix"][li]) else None,
            "SOXX": round(float(macro_idx["soxx"][li]), 2) if np.isfinite(macro_idx["soxx"][li]) else None,
        },
    }

    # Latest stock overheat samples: top 5 overheated + top 5 buy-safe among allowed symbols
    theme_map = _load_theme_lookup(market, sym_meta)
    stock_samples = []
    for j in range(panel.n_symbols):
        if not allow_mask[j]:
            continue
        ohv = oh_score[li, j]
        if not np.isfinite(ohv):
            continue
        sym = panel.symbols[j]
        oz_c, oz_l = classify_overheat_zone(float(ohv))
        stock_samples.append({
            "symbol": sym,
            "name": sym_meta.get(sym, {}).get("name", sym),
            "theme": theme_map.get(sym, "기타"),
            "close": round(float(panel.close[li, j]), 2),
            "overheat_score": round(float(ohv), 1),
            "channel_z": round(float(oh_idx["channel_z"][li, j]), 2) if np.isfinite(oh_idx["channel_z"][li, j]) else None,
            "pos60": round(float(oh_idx["pos60"][li, j]), 1) if np.isfinite(oh_idx["pos60"][li, j]) else None,
            "zone_code": oz_c,
            "zone_label": oz_l,
        })
    stock_samples.sort(key=lambda x: -x["overheat_score"])
    latest_overheat = {
        "overheated_top5": stock_samples[:5],
        "safe_bottom5": sorted(stock_samples, key=lambda x: x["overheat_score"])[:5],
        "pct_overheated_70": round(sum(1 for x in stock_samples if x["overheat_score"] >= 70.0) / max(len(stock_samples), 1) * 100.0, 1),
    }

    return {
        "market": market,
        "rows": rows,
        "yearly": yearly,
        "zone_dist": zone_dist,
        "latest_macro": latest_macro,
        "latest_overheat": latest_overheat,
        "curves_45": curves_45,
    }


def _render_markdown_report(results: Dict[str, dict]) -> str:
    kr = results["KR"]
    us = results["US"]
    lm_kr = kr["latest_macro"]
    lm_us = us["latest_macro"]

    lines = [
        "# 종가배팅 · 0~100 과열/저항 위험 신호 · 거시경제 위험 강도 패턴 정형화 및 백테스트 보고서 (2026-12-21)",
        "",
        "> **안전·검증 안내:** 본 보고서는 과거 일봉(`2022-07-01 ~ 2026-12-18`, 4.5년) 기반의 **무누수(Zero Look-Ahead) 오프라인 PAPER 연구 결과**이며 미래 수익이나 손실 방지를 보장하지 않습니다. 실제 주문은 잠겨 있으며, 일봉 백테스트의 `close[t]`는 14:30~15:00 종가배팅의 근사치로 기본 비용(1.0x)과 스트레스 비용(1.5x)을 함께 검증했습니다.",
        "",
        "---",
        "",
        "## 1. 정형화 패턴 요약표 — 하루 운영 타임라인 (한국장 기준)",
        "",
        "| 시각 (KST) | 단계 | 수행 내용 | 진입/행동 규칙 |",
        "|---|---|---|---|",
        "| **전일 16:00** | **① 한국장 마감 분석** | 확정 일봉으로 AI + 차트 후보 리스트 선정 (대형우량주 158) | 후보 리스트 확정 (매수 실행 안 함) |",
        "| **당일 08:30** | **② 1차 리서치 보고** | 전일 밤 미국장·금리·환율·유가·VIX 반영 **거시 위험 강도(0~100)** + 후보별 매수/매도/관망 의견 1차 보고 | **아침 시가 추격 금지** (시가 급등 갭 물림 방지) |",
        "| **당일 14:00** | **③ 2차 리서치 보고** | 장중 추세선 상단·지지/저항 상단 **종목 과열 점수(0~100)** 재점검 + 최종 매수/관망 의견 보고 | 과열 점수 `>= 70` 종목은 **관망 신호**로 제외 |",
        "| **당일 14:30~15:00** | **④ 종가배팅 실행** | 리스트 종목 중 **매수 안정권 + 비과열 + 당일 급등 아님** 종목만 장막판 진입 | 거시 안정권(100%) · 주의권(50%) · 위험권(0% 현금 관망) |",
        "",
        "---",
        "",
        "## 2. 거시경제 종합 위험 강도 지수 (0~100점) 정형화 표",
        "",
        "| 구성 지표 | 원천 심볼 | 가중치 | 산출 방식 (252일 롤링 무누수 · 한국장은 미국 `T-1` 정렬) | 2026-12-18 실측값 (점수) |",
        "|---|---|---:|---|---|",
        f"| **금리 위험** | 미 10년물 국채 (`^TNX`) | **20%** | 252일 퍼센타일(55%) + 20일 상승률 충격(45%) | `{lm_kr['raw']['TNX']}%` (`{lm_kr['sub_scores']['rate']}점`) |",
        f"| **환율 위험** | 원/달러 (`KRW=X`) | **20%** | 252일 퍼센타일(50%) + 20일 급등 충격(50%) | `{lm_kr['raw']['USDKRW']:,.1f}원` (`{lm_kr['sub_scores']['fx']}점`) |",
        f"| **유가 위험** | WTI 원유 (`CL=F`) | **15%** | 252일 퍼센타일(45%) + 20일 급등(인플레)·급락(침체) 충격(55%) | `${lm_kr['raw']['WTI']}` (`{lm_kr['sub_scores']['oil']}점`) |",
        f"| **변동성 공포** | CBOE VIX (`^VIX`) | **20%** | 절대 구간 12~32 정규화(65%) + 20일선 대비 스파이크(35%) | `{lm_kr['raw']['VIX']}` (`{lm_kr['sub_scores']['vix']}점`) |",
        f"| **신용 스프레드** | `HYG / IEF` | **15%** | 252일 역퍼센타일(50%) + 20일 하락폭(50%) | 비율 약세 반영 (`{lm_kr['sub_scores']['credit']}점`) |",
        f"| **반도체·경기** | `SOXX` | **10%** | 20일 하락폭(60%) + 5일 급락폭(40%) | `${lm_kr['raw']['SOXX']}` (`{lm_kr['sub_scores']['semi']}점`) |",
        f"| **종합 거시 위험 강도** | **6대 지표 가중합** | **100%** | **현재 한국장 기준 `{lm_kr['total_score']}점` (`{lm_kr['zone_label']}`)** / 미국장 `{lm_us['total_score']}점` (`{lm_us['zone_label']}`) | — |",
        "",
        "### 거시 위험 구간별 매매 규칙표 (0~100점)",
        "| 점수 구간 | 구간 등급 | 매매 규칙 | 최근 4.5년 한국장 분포 |",
        "|---|---|---|---:|",
        f"| `0 ~ 39점` | 🟢 **매매 안정권 (SAFE)** | 정상 비중 **100%** 종가배팅 진행 | `{kr['zone_dist']['SAFE_0_39']}%` |",
        f"| `40 ~ 64점` | 🟡 **주의·분할권 (CAUTION)** | 비중 **50%** 축소 · 과열 종목 엄격 제외 | `{kr['zone_dist']['CAUTION_40_64']}%` |",
        f"| `65 ~ 79점` | 🟠 **과열·위험권 (WARNING)** | 신규 매수 보류 · **관망 신호** (보수형 65점 차단 / 균형형 75점 차단) | `{kr['zone_dist']['WARNING_65_79']}%` |",
        f"| `80 ~ 100점` | 🔴 **고위험·차단권 (DANGER)** | 전면 **현금 관망 (0%)** · 보유 종목 손절·트레일링만 유지 | `{kr['zone_dist']['DANGER_80_100']}%` |",
        "",
        "---",
        "",
        "## 3. 종목별 추세선·지지/저항 상단 과열 위험 점수 (0~100점) 정형화 표",
        "",
        "| 구성 요소 | 가중치 | 산출 기준 (Strictly Causal) | 과열 신호 의미 |",
        "|---|---:|---|---|",
        "| **추세선 상단 위치** | **35%** | 60일 선형회귀 채널 정규화 위치 `z` (`-1.0→0점`, `+1.5→100점`) | 상승 추세선 상단 돌파/이격 과열 |",
        "| **지지·저항 상단 근접** | **30%** | 60일 고저 위치(50%) + 120일 고저 위치(50%) | 중기 박스권 저항 상단 부근 추격 위험 |",
        "| **20일선 이격도** | **20%** | `close / MA20 - 1` (`0%→0점`, `+15%→100점`) | 단기 급등으로 평균 회귀 압력 증가 |",
        "| **RSI(14) 과매수** | **15%** | RSI 40 이하 `0점` ~ RSI 80 이상 `100점` | 단기 과매수 구간 진입 |",
        "",
        "- **종목 판정 기준:** `0~49점` 매수 안정권 · `50~69점` 상단 주의권 · **`70~100점` 🚨 과열권 진입 (관망 신호 → 종가배팅 제외)**",
        "",
        "---",
        "",
        "## 4. 4.5년 무누수 백테스트 결과표 (`2022-07-01 ~ 2026-12-18`)",
        "",
    ]

    for mkt, title in (("KR", "🇰🇷 한국장 (대형우량주 158 · 왕복비용 0.33% · 스트레스 1.5x)"), ("US", "🇺🇸 미국장 (확장 주도주 284 · 왕복비용 0.13% · 스트레스 1.5x)")):
        r_45 = [x for x in results[mkt]["rows"] if x["period"] == "full_4.5y"]
        r_1y = {x["strategy"]: x for x in results[mkt]["rows"] if x["period"] == "recent_1y"}
        lines.extend([
            f"### {title}",
            "| 전략 코드 | 패턴 구성 | 4.5년 수익률 | 연복리(CAGR) | 샤프 | MDD | 칼마 | 거래수 | 승률 | 최근 1년 | 비용 1.5x 수익률 |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for row in r_45:
            y1 = r_1y[row["strategy"]]["cum_ret_pct"]
            c15 = row["cost15_ret_pct"]
            lines.append(
                f"| `{row['strategy']}` | {row['label']} | **{row['cum_ret_pct']:+.1f}%** | {row['cagr_pct']:+.1f}% | "
                f"**{row['sharpe']:.2f}** | `{row['mdd_pct']:.1f}%` | {row['calmar']:.2f} | {row['n_trades']} | "
                f"{row['win_rate_pct']:.1f}% | {y1:+.1f}% | {c15:+.1f}% |"
            )
        lines.append("")
        lines.append(f"#### {mkt} 연도별 수익률 비교 (%)")
        codes = [r["strategy"] for r in r_45]
        lines.append("| 연도 | " + " | ".join(f"`{c}`" for c in codes) + " |")
        lines.append("|---|" + "|".join("---:" for _ in codes) + "|")
        for yname, ymap in results[mkt]["yearly"].items():
            lines.append("| " + yname + " | " + " | ".join(f"{ymap[c]:+.1f}%" for c in codes) + " |")
        lines.append("")

    # Latest overheat examples (KR)
    lines.extend([
        "---",
        "",
        "## 5. 최근 기준일(`2026-12-18`) 한국 대형우량주 0~100 과열·저항 점수 예시",
        f"- 전체 대형우량주 중 **과열권(`>=70점` · 관망 신호)** 비율: **`{kr['latest_overheat']['pct_overheated_70']}%`**",
        "",
        "### 🚨 과열권 상위 5종목 (추세선/저항 상단 → 관망 신호)",
        "| 종목 | 테마 | 종가 | 과열점수(0~100) | 채널 z | 60일 위치 | 판정 |",
        "|---|---|---:|---:|---:|---:|---|",
    ])
    for s in kr["latest_overheat"]["overheated_top5"]:
        lines.append(
            f"| {s['name']} (`{s['symbol']}`) | {s['theme']} | {s['close']:,.0f}원 | **{s['overheat_score']:.1f}점** | "
            f"{s['channel_z']} | {s['pos60']}% | {s['zone_label']} |"
        )
    lines.extend([
        "",
        "### 🟢 비과열·안정권 하위 5종목 (지지/하단 구간)",
        "| 종목 | 테마 | 종가 | 과열점수(0~100) | 채널 z | 60일 위치 | 판정 |",
        "|---|---|---:|---:|---:|---:|---|",
    ])
    for s in kr["latest_overheat"]["safe_bottom5"]:
        lines.append(
            f"| {s['name']} (`{s['symbol']}`) | {s['theme']} | {s['close']:,.0f}원 | **{s['overheat_score']:.1f}점** | "
            f"{s['channel_z']} | {s['pos60']}% | {s['zone_label']} |"
        )

    lines.extend([
        "",
        "---",
        "",
        "## 6. 검증 범위와 한계 (투명성 고지)",
        "1. **일봉 종가 근사 한계:** 4.5년 과거 패널은 일봉 OHLCV이므로, 14:30~15:00 종가배팅을 `close[t]`로 근사했습니다. 실제 14:30~15:00 체결가와 15:30 동시호가 종가 사이 괴리는 비용 1.5x 스트레스 결과로 보수적으로 병행 확인해야 합니다.",
        "2. **무누수 체결 규칙:** 종가배팅 진입 포지션은 `t`일 장중 저가/고가를 재사용하지 않고 `t+1`일부터 손절·트레일링을 적용했습니다.",
        "3. **실전 적용 전 조건:** 본 결과는 과거 오프라인 백테스트이며, 실제 운영 반영 시에는 고정 챔피언 원장을 덮어쓰지 않고 별도 도전자(Challenger) 또는 전진 모의(PAPER)로 검증해야 합니다.",
    ])
    return "\n".join(lines) + "\n"


def run_study(save: bool = True) -> dict:
    macro_raw = load_macro_with_oil()
    results = {
        "KR": _evaluate_market("KR", macro_raw),
        "US": _evaluate_market("US", macro_raw),
    }
    if save:
        OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
        OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_STUDY_DIR / "study_results.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        md = _render_markdown_report(results)
        (OUT_REPORT_DIR / "report.md").write_text(md, encoding="utf-8")
        # CSV export of all period rows
        all_rows = results["KR"]["rows"] + results["US"]["rows"]
        if all_rows:
            with (OUT_REPORT_DIR / "backtest_summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
                writer.writeheader()
                writer.writerows(all_rows)
    return results


def main() -> None:
    res = run_study(save=True)
    for mkt in ("KR", "US"):
        print(f"\n=== {mkt} 4.5y Backtest Summary ===")
        for r in res[mkt]["rows"]:
            if r["period"] == "full_4.5y":
                print(
                    f"  {r['strategy']:20s} | ret={r['cum_ret_pct']:+7.1f}% | CAGR={r['cagr_pct']:+5.1f}% | "
                    f"Sh={r['sharpe']:4.2f} | MDD={r['mdd_pct']:6.1f}% | N={r['n_trades']:3d} | "
                    f"Win={r['win_rate_pct']:4.1f}% | Cost1.5x={r['cost15_ret_pct']:+7.1f}%"
                )
        lm = res[mkt]["latest_macro"]
        print(f"  Latest Macro ({lm['as_of_date']}): {lm['total_score']}점 [{lm['zone_label']}] -> {lm['sub_scores']}")


if __name__ == "__main__":
    main()
