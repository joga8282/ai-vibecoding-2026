"""4-Index (KOSPI, KOSDAQ, S&P500, NASDAQ) 3x3 Support/Resistance Trend-Channel Gate & Backtest (PAPER ONLY).

Implements the exact 3x3 market-timing framework:
  - 4 Composite Indices: KOSPI (^KS11), KOSDAQ (^KQ11), S&P500 (SPY), NASDAQ (^IXIC)
  - Causal 60d & 120d Linear Regression Trend Channels (Lower Support <-> Upper Resistance)
  - 3 Regimes (BULL / SIDEWAYS / BEAR) x 4 Channel Zones (SUPPORT / MID / RESISTANCE / BREAKOUT):
      * BULL     + SUPPORT    -> 1.15x (🔥 상승 추세 하단 황금 지지 · 적극 매수)
      * BULL     + MID        -> 1.00x (✅ 상승 추세 정상 추종)
      * BULL     + BREAKOUT   -> 0.85x (🚀 상승장 저항선 돌파 안착 · 추세 추종 허용)
      * BULL     + RESISTANCE -> 0.50x (⚠️ 상단 저항 근접 · 추격 축소, 돌파 확인 후 진입)
      * SIDEWAYS + SUPPORT    -> 1.00x (🔥 횡보 박스 하단 지지 · 적극 매수)
      * SIDEWAYS + MID        -> 0.50x (⚖️ 횡보 중단 · 선별 축소)
      * SIDEWAYS + RESISTANCE -> 0.00x (🚫 횡보 상단 저항 · 신규 매수 금지 · 절반 익절)
      * BEAR     + SUPPORT    -> 0.00x (보수 대기) / 0.30x (선택적 소량 반등 테스트)
      * BEAR     + MID        -> 0.00x (🚫 하락 중단 · 매수 금지)
      * BEAR     + RESISTANCE -> 0.00x (🚫 하락 추세 상단 저항 · 매수 절대 금지 · 반등 매도)

Safety Boundaries (AGENTS.md):
  - Strictly causal (<= t) zero-look-ahead calculations. PAPER ONLY.
  - Never modifies app/, data/, .env, or live order locks.
"""
from __future__ import annotations

import csv
import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
LGB_LIB = ROOT_DIR / ".tools" / "jev-integration-libs"
if LGB_LIB.exists() and str(LGB_LIB) not in sys.path:
    sys.path.insert(0, str(LGB_LIB))

from channel_rotation_study import compute_causal_regression_channel  # noqa: E402
from features import _rolling_max, _rolling_mean, _rolling_min  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
INDICES_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3" / "indices_daily.json"
OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261222-index-channel-gate-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-22-jev-index-channel-gate"

REGIME_KO = {"BULL": "상승장", "SIDEWAYS": "횡보장", "BEAR": "하락장"}
ZONE_KO = {
    "SUPPORT": "🟢하단지지",
    "MID": "🟡중단",
    "RESISTANCE": "🔴상단저항",
    "BREAKOUT": "🚀저항돌파안착",
}


def compute_index_channel_matrix(
    dates: List[str],
    close: np.ndarray,
    high: Optional[np.ndarray] = None,
    low: Optional[np.ndarray] = None,
    bear_support_mult: float = 0.0,
    soft_resistance_mult: float = 0.0,
) -> dict:
    """Strictly causal (<= t) 3x3 Regime x Support/Resistance Channel classification for a single index."""
    c = np.asarray(close, dtype=np.float64)
    h = np.asarray(high, dtype=np.float64) if high is not None else c.copy()
    l = np.asarray(low, dtype=np.float64) if low is not None else c.copy()
    T = len(c)

    ch60 = compute_causal_regression_channel(c[:, None], window=60, k_up=1.5, k_dn=1.5)
    ch120 = compute_causal_regression_channel(c[:, None], window=120, k_up=1.5, k_dn=1.5)
    lo60, mid60, hi60, sl60 = ch60["lower"][:, 0], ch60["mid"][:, 0], ch60["upper"][:, 0], ch60["slope"][:, 0]
    lo120, mid120, hi120, sl120 = ch120["lower"][:, 0], ch120["mid"][:, 0], ch120["upper"][:, 0], ch120["slope"][:, 0]

    ma20 = _rolling_mean(c[:, None], 20)[:, 0]
    ma60 = _rolling_mean(c[:, None], 60)[:, 0]
    ma120 = _rolling_mean(c[:, None], 120)[:, 0]

    # Strictly prior 60d high/low (excluding today t) for causal breakout detection
    h60_raw = _rolling_max(h[:, None], 60)[:, 0]
    h60_prev = np.concatenate([[np.nan], h60_raw[:-1]])

    pos60 = np.where(
        np.isfinite(lo60) & np.isfinite(hi60) & ((hi60 - lo60) > 1e-9),
        (c - lo60) / np.maximum(hi60 - lo60, 1e-9) * 100.0,
        50.0,
    )
    pos120 = np.where(
        np.isfinite(lo120) & np.isfinite(hi120) & ((hi120 - lo120) > 1e-9),
        (c - lo120) / np.maximum(hi120 - lo120, 1e-9) * 100.0,
        50.0,
    )

    regimes: List[str] = []
    zones: List[str] = []
    mults = np.zeros(T, dtype=np.float64)
    actions: List[str] = []

    for t in range(T):
        ct, m20, m60, m120 = c[t], ma20[t], ma60[t], ma120[t]
        s60, s120, p60 = sl60[t], sl120[t], pos60[t]
        if not (np.isfinite(ct) and np.isfinite(m60) and np.isfinite(s60)):
            regimes.append("SIDEWAYS")
            zones.append("MID")
            mults[t] = 0.5
            actions.append("초기 관측")
            continue

        # 1) Trend Regime (BULL / SIDEWAYS / BEAR)
        is_bull = (
            (ct > m60 and np.isfinite(m20) and m20 > m60 and s60 > 0.0004)
            or (np.isfinite(m120) and np.isfinite(s120) and ct > m120 and s120 > 0.0004 and np.isfinite(m20) and ct > m20 and s60 > -0.0005)
        )
        is_bear = (
            (ct < m60 and s60 < -0.0008)
            or (np.isfinite(m120) and ct < m120 and np.isfinite(m20) and m20 < m60 and s60 < 0.0)
        )
        reg = "BULL" if is_bull else ("BEAR" if is_bear else "SIDEWAYS")

        # 2) Support / Resistance Channel Zone
        u60, d60, hp = hi60[t], lo60[t], h60_prev[t]
        near_ma60_ceiling = (reg != "BULL") and (ct < m60) and (ct >= m60 * 0.965)
        if reg == "BULL" and ((np.isfinite(u60) and ct > u60) or (np.isfinite(hp) and ct > hp and np.isfinite(m20) and ct > m20)):
            zone = "BREAKOUT"
        elif p60 <= 25.0 or (np.isfinite(d60) and ct <= d60 * 1.015):
            zone = "SUPPORT"
        elif p60 >= 75.0 or (np.isfinite(u60) and ct >= u60 * 0.985) or near_ma60_ceiling:
            zone = "RESISTANCE"
        else:
            zone = "MID"

        # 3) 3x3 Action Matrix
        if reg == "BULL":
            if zone == "SUPPORT":
                m, act = 1.15, "🔥 적극 매수 (상승 추세 하단 지지)"
            elif zone == "BREAKOUT":
                m, act = 0.85, "🚀 추세 추종 (상승장 저항 돌파 안착)"
            elif zone == "RESISTANCE":
                m, act = 0.50, "⚠️ 추격 축소 (상단 저항 근접 · 돌파 확인 후 매수)"
            else:
                m, act = 1.00, "✅ 정상 매수 (상승 추세 중단)"
        elif reg == "SIDEWAYS":
            if zone == "SUPPORT":
                m, act = 1.00, "🔥 적극 매수 (횡보 박스 하단 지지)"
            elif zone == "RESISTANCE":
                m = soft_resistance_mult
                act = "🚫 매수 금지 · 절반 익절 (횡보 상단 저항)" if m == 0.0 else "⚠️ 강하게 축소 (횡보 상단 저항)"
            else:
                m, act = 0.50, "⚖️ 선별 축소 (횡보 중단)"
        else:  # BEAR
            if zone == "SUPPORT":
                m = bear_support_mult
                act = "🛡️ 보수 현금 대기 (하락 하단 지지)" if m == 0.0 else "🛡️ 소량 반등만 허용 (하락 하단 과매도)"
            elif zone == "RESISTANCE":
                m = soft_resistance_mult
                if p60 > 102.0:
                    act = "⚠️ 하락 추세선 상단 돌파 시도 · 단기과열 (안착 확인 후 진입)"
                else:
                    act = "🚫 매수 절대 금지 · 반등 현금화 (하락 추세 상단 저항)"
            else:
                m, act = 0.0, "🚫 매수 금지 (하락 추세 중단)"

        regimes.append(reg)
        zones.append(zone)
        mults[t] = m
        actions.append(act)

    return {
        "dates": dates,
        "close": c,
        "lo60": lo60,
        "mid60": mid60,
        "hi60": hi60,
        "sl60": sl60,
        "pos60": pos60,
        "lo120": lo120,
        "hi120": hi120,
        "sl120": sl120,
        "pos120": pos120,
        "ma20": ma20,
        "ma60": ma60,
        "ma120": ma120,
        "regimes": regimes,
        "zones": zones,
        "mults": mults,
        "actions": actions,
    }


def load_indices_daily(path: Path = INDICES_JSON) -> Dict[str, dict]:
    if not path.exists():
        return {}
    return (json.loads(path.read_text(encoding="utf-8")).get("indices") or {})


def align_index_to_dates(idx_bars: Dict[str, dict], target_dates: List[str]) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Strictly causal forward-fill alignment of index OHLC onto `target_dates` (never uses future bars!)."""
    all_d = sorted(idx_bars.keys())
    T = len(target_dates)
    cl = np.full(T, np.nan)
    hi = np.full(T, np.nan)
    lo = np.full(T, np.nan)
    j = 0
    last_bar = None
    for i, td in enumerate(target_dates):
        while j < len(all_d) and all_d[j] <= td:
            last_bar = idx_bars[all_d[j]]
            j += 1
        if last_bar is not None:
            cl[i] = float(last_bar["c"])
            hi[i] = float(last_bar["h"])
            lo[i] = float(last_bar["l"])
    return cl, hi, lo


def get_latest_four_index_snapshots(path: Path = INDICES_JSON) -> Dict[str, dict]:
    """Return latest causal 3x3 Support/Resistance snapshot for KOSPI, KOSDAQ, SP500, NASDAQ."""
    raw = load_indices_daily(path)
    out: Dict[str, dict] = {}
    for name in ("KOSPI", "KOSDAQ", "SP500", "NASDAQ"):
        info = raw.get(name)
        if not info or not info.get("bars"):
            continue
        bars = info["bars"]
        ds = sorted(bars.keys())
        cl = np.array([bars[d]["c"] for d in ds], dtype=float)
        hi = np.array([bars[d]["h"] for d in ds], dtype=float)
        lo = np.array([bars[d]["l"] for d in ds], dtype=float)
        st = compute_index_channel_matrix(ds, cl, hi, lo)
        t = len(ds) - 1
        out[name] = {
            "name": name,
            "date": ds[t],
            "close": round(float(cl[t]), 2),
            "lo60": round(float(st["lo60"][t]), 1),
            "hi60": round(float(st["hi60"][t]), 1),
            "pos60_pct": round(float(st["pos60"][t]), 1),
            "slope60_pct": round(float(st["sl60"][t]) * 100.0, 3),
            "lo120": round(float(st["lo120"][t]), 1),
            "hi120": round(float(st["hi120"][t]), 1),
            "pos120_pct": round(float(st["pos120"][t]), 1),
            "regime": st["regimes"][t],
            "regime_ko": REGIME_KO[st["regimes"][t]],
            "zone": st["zones"][t],
            "zone_ko": ZONE_KO[st["zones"][t]],
            "gate_mult": float(st["mults"][t]),
            "action": st["actions"][t],
        }
    return out


def refresh_indices_daily(
    path: Path = INDICES_JSON,
    now_utc: Optional[datetime] = None,
    fetcher: Optional[Callable[[str], Optional[dict]]] = None,
) -> dict:
    """Safely append confirmed daily OHLCV bars for KOSPI, KOSDAQ, SP500(SPY), NASDAQ, QQQ."""
    if not path.exists():
        return {"ok": False, "error": "indices_daily.json not found"}
    doc = json.loads(path.read_text(encoding="utf-8"))
    indices = doc.get("indices") or {}
    now_dt = now_utc if now_utc is not None else datetime.now(KST)
    et_tz = ZoneInfo("America/New_York")

    def _default_fetch(yf_sym: str) -> Optional[dict]:
        u = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(yf_sym)}?range=1mo&interval=1d"
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as r:
                return json.loads(r.read().decode("utf-8", errors="ignore"))
        except Exception:
            return None

    fn = fetcher or _default_fetch
    added_map: Dict[str, int] = {}

    for key, info in indices.items():
        yf_sym = str(info.get("yahoo_symbol") or "")
        mkt = str(info.get("market") or "US")
        if not yf_sym:
            continue
        tz = KST if mkt == "KR" else et_tz
        now_local = now_dt.astimezone(tz)
        # Only accept confirmed closed bars (strictly before today, or today after close cutoff)
        cut_min = (15 * 60 + 35) if mkt == "KR" else (16 * 60 + 15)
        allow_today = (now_local.hour * 60 + now_local.minute) >= cut_min
        max_date = now_local.date().isoformat() if allow_today else (now_local.date().toordinal() - 1)
        if isinstance(max_date, int):
            from datetime import date as _date

            max_date = _date.fromordinal(max_date).isoformat()

        payload = fn(yf_sym)
        if not payload:
            added_map[key] = 0
            continue
        try:
            res = (payload.get("chart") or {}).get("result")[0]
            ts_list = res.get("timestamp") or []
            q = (res.get("indicators") or {}).get("quote")[0]
            opens, highs, lows, closes, vols = (
                q.get("open") or [],
                q.get("high") or [],
                q.get("low") or [],
                q.get("close") or [],
                q.get("volume") or [],
            )
            bars = info.setdefault("bars", {})
            added = 0
            for i, ts in enumerate(ts_list):
                if i >= len(closes) or closes[i] is None or float(closes[i]) <= 0:
                    continue
                d_str = datetime.fromtimestamp(int(ts), tz=tz).date().isoformat()
                if d_str > max_date:
                    continue
                if d_str in bars:
                    continue
                o_v = float(opens[i]) if (i < len(opens) and opens[i] is not None) else float(closes[i])
                h_v = float(highs[i]) if (i < len(highs) and highs[i] is not None) else float(closes[i])
                l_v = float(lows[i]) if (i < len(lows) and lows[i] is not None) else float(closes[i])
                v_v = float(vols[i]) if (i < len(vols) and vols[i] is not None) else 0.0
                bars[d_str] = {
                    "o": round(o_v, 4),
                    "h": round(h_v, 4),
                    "l": round(l_v, 4),
                    "c": round(float(closes[i]), 4),
                    "v": round(v_v, 1),
                }
                added += 1
            ds_all = sorted(bars.keys())
            info["n_days"] = len(ds_all)
            if ds_all:
                info["first_date"] = ds_all[0]
                info["last_date"] = ds_all[-1]
            added_map[key] = added
        except Exception:
            added_map[key] = 0

    if sum(added_map.values()) > 0:
        doc["updated_at_kst"] = now_dt.astimezone(KST).isoformat(timespec="seconds")
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    return {"ok": True, "added": added_map}


def compute_index_overheat_score(
    close: np.ndarray,
    high: Optional[np.ndarray] = None,
    low: Optional[np.ndarray] = None,
) -> np.ndarray:
    """Strictly causal 0~100 index overheat/oversold score (identical weights to compute_stock_overheat_score).

    Components (zero look-ahead):
      - 35% 60d linear regression channel z-score (-1.0 -> 0, +1.5 -> 100)
      - 30% 60d/120d support-resistance range position (0~100)
      - 20% 20d MA extension (0% -> 0, +15% -> 100)
      - 15% Wilder-style 14d RSI (40 -> 0, 80 -> 100)
    """
    c = np.asarray(close, dtype=np.float64)
    h = np.asarray(high, dtype=np.float64) if high is not None else c.copy()
    l = np.asarray(low, dtype=np.float64) if low is not None else c.copy()
    c2, h2, l2 = c[:, None], h[:, None], l[:, None]

    ch60 = compute_causal_regression_channel(c2, window=60, k_up=1.35, k_dn=1.15)
    trend_upper = np.clip((ch60["z"][:, 0] + 1.0) / 2.5, 0.0, 1.0) * 100.0

    h60 = _rolling_max(h2, 60)[:, 0]
    l60 = _rolling_min(l2, 60)[:, 0]
    pos60 = np.where(
        np.isfinite(h60) & np.isfinite(l60) & (h60 > l60),
        np.clip((c - l60) / np.maximum(h60 - l60, 1e-9), 0.0, 1.0) * 100.0,
        np.nan,
    )
    h120 = _rolling_max(h2, 120)[:, 0]
    l120 = _rolling_min(l2, 120)[:, 0]
    pos120 = np.where(
        np.isfinite(h120) & np.isfinite(l120) & (h120 > l120),
        np.clip((c - l120) / np.maximum(h120 - l120, 1e-9), 0.0, 1.0) * 100.0,
        pos60,
    )
    sr_upper = np.where(np.isfinite(pos60) & np.isfinite(pos120), 0.50 * pos60 + 0.50 * pos120, pos60)

    ma20 = _rolling_mean(c2, 20)[:, 0]
    ma20_ext = np.where(
        np.isfinite(ma20) & (ma20 > 0),
        np.clip((c / ma20 - 1.0) / 0.15, 0.0, 1.0) * 100.0,
        np.nan,
    )

    diff = np.diff(c, prepend=np.nan)
    gain = np.where(np.isfinite(diff) & (diff > 0), diff, 0.0)[:, None]
    loss = np.where(np.isfinite(diff) & (diff < 0), -diff, 0.0)[:, None]
    avg_g = _rolling_mean(gain, 14)[:, 0]
    avg_l = _rolling_mean(loss, 14)[:, 0]
    valid = np.isfinite(avg_g) & np.isfinite(avg_l) & np.isfinite(c)
    rs = np.where(valid & (avg_l > 1e-12), avg_g / np.maximum(avg_l, 1e-12), np.where(valid & (avg_g > 0), 100.0, 0.0))
    rsi14 = np.where(valid, 100.0 - (100.0 / (1.0 + rs)), np.nan)
    rsi_sc = np.clip((rsi14 - 40.0) / 40.0, 0.0, 1.0) * 100.0

    num = np.zeros_like(c, dtype=np.float64)
    den = np.zeros_like(c, dtype=np.float64)
    for arr, w in ((trend_upper, 0.35), (sr_upper, 0.30), (ma20_ext, 0.20), (rsi_sc, 0.15)):
        m = np.isfinite(arr)
        num = np.where(m, num + arr * w, num)
        den = np.where(m, den + w, den)
    return np.where(den > 0.0, np.clip(num / np.maximum(den, 1e-9), 0.0, 100.0), 50.0)


def classify_index_overheat_badge(score: float) -> Tuple[str, str]:
    """Map 0~100 index overheat/oversold score to code and Korean badge."""
    if score >= 85.0:
        return "TOP_HEAT", "🔥꼭지과열"
    if score >= 75.0:
        return "OVERHEAT", "⚠️단기과열"
    if score <= 10.0:
        return "DEEP_BOTTOM", "💎극침체·대바닥감시"
    if score <= 20.0:
        return "OVERSOLD", "🧊침체·바닥접근"
    return "NEUTRAL", "⚖️안정"


def format_index_overheat_breadth_line(
    market: str,
    breadth_ma20_pct: Optional[float] = None,
    path: Path = INDICES_JSON,
    as_of_date: Optional[str] = None,
) -> str:
    """Build a single concise Telegram Card-1 alert line for index overheat/oversold (0~100) + breadth divergence."""
    raw = load_indices_daily(path)
    keys = ("KOSPI", "KOSDAQ") if market == "KR" else ("SP500", "NASDAQ")
    labels = {"KOSPI": "코스피", "KOSDAQ": "코스닥", "SP500": "S&P500", "NASDAQ": "나스닥"}
    from reversal_channel_test import compute_reversal_channel_state

    parts: List[str] = []
    oh_vals: List[float] = []
    is_upper_or_bull = False

    for k in keys:
        info = raw.get(k)
        if not info or not info.get("bars"):
            continue
        bars = info["bars"]
        ds = sorted(d for d in bars.keys() if (as_of_date is None or d <= as_of_date))
        if len(ds) < 25:
            continue
        cl = np.array([bars[d]["c"] for d in ds], dtype=float)
        hi = np.array([bars[d]["h"] for d in ds], dtype=float)
        lo = np.array([bars[d]["l"] for d in ds], dtype=float)
        oh = float(compute_index_overheat_score(cl, hi, lo)[-1])
        st = compute_reversal_channel_state(ds, cl, hi, lo)
        eff_r = st["regimes"][-1]
        p60 = float(st["pos60"][-1])
        if eff_r == "BULL" or p60 >= 70.0 or oh >= 70.0:
            is_upper_or_bull = True
        _, badge = classify_index_overheat_badge(oh)
        oh_vals.append(oh)
        parts.append(f"{labels[k]} {oh:.0f}점({badge})")

    if not parts and breadth_ma20_pct is None:
        return ""

    seg = " · ".join(parts)
    if breadth_ma20_pct is not None and np.isfinite(float(breadth_ma20_pct)):
        br = float(breadth_ma20_pct)
        br_badge = "🟢확산양호" if br >= 60.0 else ("🟡보통" if br >= 35.0 else "🔴확산부진")
        seg = f"{seg} | 20선위 종목 {br:.1f}%({br_badge})" if seg else f"20선위 종목 {br:.1f}%({br_badge})"

    alerts: List[str] = []
    if breadth_ma20_pct is not None and np.isfinite(float(breadth_ma20_pct)) and float(breadth_ma20_pct) < 25.0 and is_upper_or_bull:
        alerts.append("🚨속빈강정 꼭지경고(종목확산 급감 · 추격금지/익절경계)")
    if oh_vals and max(oh_vals) >= 85.0:
        alerts.append("🔥지수 꼭지과열 경보(추격금지 · 분할익절 경계)")
    elif oh_vals and min(oh_vals) <= 10.0:
        alerts.append("💎지수 극침체 대바닥 감시(반전돌파 대기)")

    suffix = f" → {' / '.join(alerts)}" if alerts else ""
    return f"• 지수온도·확산: {seg}{suffix}"


def build_market_strategy_comment(
    market: str,
    breadth_ma20_pct: Optional[float] = None,
    macro_risk_score: Optional[float] = None,
    crisis_score: Optional[int] = None,
    n_live_buys: int = 0,
    path: Path = INDICES_JSON,
    as_of_date: Optional[str] = None,
) -> str:
    """Generate a concise 1~2 sentence trader-style market outlook & action comment from causal index/breadth/risk state."""
    raw = load_indices_daily(path)
    keys = ("KOSPI", "KOSDAQ") if market == "KR" else ("SP500", "NASDAQ")
    best_model = "한국 #1 M1+K5_OR" if market == "KR" else "미국 #1 E1(SPY파킹+S1)"
    from reversal_channel_test import compute_reversal_channel_state

    oh_vals: List[float] = []
    states: List[str] = []
    regimes: List[str] = []
    is_upper_or_bull = False

    for k in keys:
        info = raw.get(k)
        if not info or not info.get("bars"):
            continue
        bars = info["bars"]
        ds = sorted(d for d in bars.keys() if (as_of_date is None or d <= as_of_date))
        if len(ds) < 25:
            continue
        cl = np.array([bars[d]["c"] for d in ds], dtype=float)
        hi = np.array([bars[d]["h"] for d in ds], dtype=float)
        lo = np.array([bars[d]["l"] for d in ds], dtype=float)
        oh = float(compute_index_overheat_score(cl, hi, lo)[-1])
        st = compute_reversal_channel_state(ds, cl, hi, lo)
        oh_vals.append(oh)
        states.append(st["states"][-1])
        regimes.append(st["regimes"][-1])
        if st["regimes"][-1] == "BULL" or float(st["pos60"][-1]) >= 70.0 or oh >= 70.0:
            is_upper_or_bull = True

    max_oh = max(oh_vals) if oh_vals else 50.0
    min_oh = min(oh_vals) if oh_vals else 50.0
    oh_rng = f"{min_oh:.0f}~{max_oh:.0f}점" if len(oh_vals) >= 2 else f"{max_oh:.0f}점"
    br = float(breadth_ma20_pct) if (breadth_ma20_pct is not None and np.isfinite(float(breadth_ma20_pct))) else None
    br_s = f"{br:.0f}%" if br is not None else "—"
    cr = int(crisis_score) if crisis_score is not None else 0
    mc = float(macro_risk_score) if (macro_risk_score is not None and np.isfinite(float(macro_risk_score))) else 30.0

    # Priority-ordered market diagnosis comment
    if cr >= 75:
        body = (
            f"글로벌 위기 레이더 긴급경보({cr}점) 구간입니다. "
            f"신규 진입을 멈추고 현금 방어 및 보유 종목 손절선 점검을 최우선하세요."
        )
    elif br is not None and br < 25.0 and is_upper_or_bull:
        body = (
            f"지수는 강하지만 20일선 위 종목이 {br_s}에 불과한 '속 빈 강정' 꼭지 구간입니다. "
            f"추격 매수를 멈추고 분할 익절·현금 비중 확대를 권고합니다."
        )
    elif max_oh >= 85.0:
        body = (
            f"지수가 단기 과열 극단권({oh_rng})에 도달했습니다. "
            f"신규 추격은 자제하고 보유 종목은 트레일링 익절로 수익을 지키는 구간입니다."
        )
    elif min_oh <= 10.0:
        body = (
            f"지수가 극침체 대바닥권({oh_rng})입니다. "
            f"떨어지는 칼날 선취매는 피하되 3~5거래일 내 상승반전돌파·W자 턴 시그널을 최우선 감시하세요."
        )
    elif any((r == "BEAR" and s in ("DOWN_REVERSAL", "TRAPPED_RESISTANCE")) for r, s in zip(regimes, states)) or mc >= 65.0:
        body = (
            f"하락 이탈·고위험 방어 구간(거시 {mc:.0f}점)입니다. "
            f"{best_model} 원칙대로 현금 방어를 유지하며 20일선 회복·반전 신호까지 관망하세요."
        )
    elif "RECOVERY_PULLBACK" in states:
        br_note = f"종목 확산({br_s})이 건강하고 " if (br is not None and br >= 60.0) else f"종목 확산({br_s})을 체크하며 "
        body = (
            f"바닥 돌파 후 20일선 위 숨고르기 구간입니다. {br_note}지수 과열({oh_rng})도 낮아 "
            f"지수 추격보다 {best_model}·급등초입·W바닥 주도주 눌림 분할 접근이 유리합니다."
        )
    elif "UP_REVERSAL" in states or ("BULL" in regimes):
        if market == "US":
            body = (
                f"주요 지수가 추세 상단을 돌파한 강세 구간(과열 {oh_rng})입니다. "
                f"유휴현금은 SPY 파킹(E1)으로 지수 수익을 챙기면서 64% 승률 저격 신호만 선별 진입하세요."
            )
        else:
            body = (
                f"주요 지수가 추세 상단을 돌파한 강세 구간(과열 {oh_rng} · 확산 {br_s})입니다. "
                f"{best_model} 기준 과열 75점 미만 주도주 중심 추세 추종이 유효합니다."
            )
    else:
        body = (
            f"횡보·탐색 구간(지수온도 {oh_rng} · 확산 {br_s})입니다. "
            f"추격 매수보다 지지선·W자 바닥턴 확인 후 {best_model} 신호에 맞춰 분할 대응하세요."
        )

    extras: List[str] = []
    if 50 <= cr < 75:
        extras.append(f"위기경계 {cr}점·비중 축소 유의")
    if n_live_buys > 0:
        extras.append(f"오늘 즉시 매수권 {n_live_buys}건 포착")
    tail = f" ({' · '.join(extras)})" if extras else ""
    return f"• 💬 시장 코멘트: {body}{tail}"


def format_index_channel_telegram_lines(market: str, path: Path = INDICES_JSON) -> List[str]:
    """Format concise Telegram lines showing 6-state Reversal-Aware Support/Resistance status for KR or US."""
    raw = load_indices_daily(path)
    keys = ("KOSPI", "KOSDAQ") if market == "KR" else ("SP500", "NASDAQ")
    labels = {"KOSPI": "코스피", "KOSDAQ": "코스닥", "SP500": "S&P500", "NASDAQ": "나스닥"}
    st_ko = {
        "UP_REVERSAL": "🚀상승반전돌파",
        "DOWN_REVERSAL": "💥하락반전이탈",
        "RECOVERY_PULLBACK": "🟡돌파후숨고르기",
        "TRAPPED_RESISTANCE": "🔴저항막힘",
        "HELD_SUPPORT": "🟢하단지지",
        "MID": "🟡중단",
    }
    act_ko = {
        ("BULL", "UP_REVERSAL"): "🚀 상승반전 돌파 → 추세 추종 매수 허용",
        ("BEAR", "DOWN_REVERSAL"): "💥 하락반전 이탈 → 신규 매수 전면 금지",
        ("SIDEWAYS", "RECOVERY_PULLBACK"): "🟡 돌파 후 숨고르기(20선 지지) → 지수 추격 자제 · 주도주/바닥초입 선별 허용",
        ("BULL", "RECOVERY_PULLBACK"): "🟢 상승장 돌파 후 숨고르기(20선 지지) → 주도주 눌림 분할 매수 허용",
        ("BEAR", "TRAPPED_RESISTANCE"): "🚫 하락 추세 상단 저항 막힘(20선 하단) → 매수 절대 금지 · 반등 현금화",
        ("SIDEWAYS", "TRAPPED_RESISTANCE"): "⚠️ 횡보 상단 저항 막힘 → 돌파 안착 전 추격 자제",
        ("BULL", "TRAPPED_RESISTANCE"): "⚠️ 상승 상단 저항 근접 → 돌파 확인 후 진입",
        ("BULL", "HELD_SUPPORT"): "🔥 상승 하단 지지 확인 → 적극 매수 구간",
        ("SIDEWAYS", "HELD_SUPPORT"): "🔥 횡보 하단 지지 확인 → 적극 매수 구간",
        ("BEAR", "HELD_SUPPORT"): "🛡️ 하락 하단 지지 → 보수 대기(소량 반등만)",
    }
    zone_badge_map = {
        ("BEAR", "DOWN_REVERSAL"): "🔴매매 금지권",
        ("BEAR", "TRAPPED_RESISTANCE"): "🔴매매 금지권",
        ("SIDEWAYS", "RECOVERY_PULLBACK"): "🟡선별·종목장세",
        ("BULL", "RECOVERY_PULLBACK"): "🟢매매 안정권",
        ("BULL", "HELD_SUPPORT"): "🟢매매 안정권",
        ("SIDEWAYS", "HELD_SUPPORT"): "🟢매매 안정권",
        ("BULL", "UP_REVERSAL"): "🟢매매 안정권",
        ("BULL", "MID"): "🟢매매 안정권",
    }
    from reversal_channel_test import compute_reversal_channel_state

    lines: List[str] = []
    for k in keys:
        info = raw.get(k)
        if not info or not info.get("bars"):
            continue
        bars = info["bars"]
        ds = sorted(bars.keys())
        cl = np.array([bars[d]["c"] for d in ds], dtype=float)
        hi = np.array([bars[d]["h"] for d in ds], dtype=float)
        lo = np.array([bars[d]["l"] for d in ds], dtype=float)
        st = compute_reversal_channel_state(ds, cl, hi, lo)
        t = len(ds) - 1
        eff_r = st["regimes"][t]
        s_code = st["states"][t]
        p60 = float(st["pos60"][t])
        lo60 = float(st["lo60"][t])
        hi60 = float(st["hi60"][t])
        lo20 = float(np.nanmin(lo[max(0, t - 19) : t + 1]))
        hi20 = float(np.nanmax(hi[max(0, t - 19) : t + 1]))
        badge = zone_badge_map.get((eff_r, s_code), "🟡선별·분할권")
        action = act_ko.get((eff_r, s_code), f"{REGIME_KO[eff_r]} {st_ko[s_code]} 구간")
        lines.append(
            f"• {labels[k]} ({ds[t]} · {cl[t]:,.1f}): {REGIME_KO[eff_r]} × {st_ko[s_code]}({p60:.0f}%) [{badge}]"
        )
        lines.append(
            f"  ├ 단기(20일) 지지 {lo20:,.0f}↔저항 {hi20:,.0f} | 추세(60일) 하단 {lo60:,.0f}↔상단 {hi60:,.0f}"
        )
        lines.append(f"  → {action}")
    return lines


def audit_empirical_3x3_forward_returns(path: Path = INDICES_JSON) -> Dict[str, dict]:
    """Measure real 6-year 5d & 10d forward returns & win rates for EVERY cell of the 3x3 matrix across all 4 indices."""
    raw = load_indices_daily(path)
    out: Dict[str, dict] = {}
    for name in ("KOSPI", "KOSDAQ", "SP500", "NASDAQ"):
        info = raw.get(name)
        if not info:
            continue
        bars = info["bars"]
        ds = sorted(bars.keys())
        cl = np.array([bars[d]["c"] for d in ds], dtype=float)
        hi = np.array([bars[d]["h"] for d in ds], dtype=float)
        lo = np.array([bars[d]["l"] for d in ds], dtype=float)
        st = compute_index_channel_matrix(ds, cl, hi, lo)
        cells: Dict[str, List[Tuple[float, float]]] = {}
        for t in range(120, len(ds) - 10):
            key = f"{st['regimes'][t]}_{st['zones'][t]}"
            r5 = (cl[t + 5] / cl[t] - 1.0) * 100.0
            r10 = (cl[t + 10] / cl[t] - 1.0) * 100.0
            cells.setdefault(key, []).append((r5, r10))
        summary = {}
        for k, vals in sorted(cells.items()):
            a5 = np.array([x[0] for x in vals])
            a10 = np.array([x[1] for x in vals])
            summary[k] = {
                "n_days": len(vals),
                "avg_5d_pct": round(float(np.mean(a5)), 2),
                "win_5d_pct": round(float(np.mean(a5 > 0)) * 100.0, 1),
                "avg_10d_pct": round(float(np.mean(a10)), 2),
                "win_10d_pct": round(float(np.mean(a10 > 0)) * 100.0, 1),
            }
        out[name] = summary
    return out


def run_ablation_backtest() -> dict:
    """Head-to-head 4.5y Adverse 1.5x backtest adding the 4-Index 3x3 Support/Resistance Gate to KR M1 & US M1/M6."""
    from champion_study import POL_CONC_3, build_multi_horizon_ai_ensemble
    from close_bet_risk_study import (
        PERIODS,
        compute_macro_risk_index,
        compute_stock_overheat_score,
        load_macro_with_oil,
        macro_risk_to_size_mult,
        run_close_bet_backtest,
    )
    from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals
    from engine import benchmark_buy_and_hold
    from expand_kr_universe import load_expanded_kr_panel
    from expand_us_universe import load_expanded_us_panel
    from expanded_kr_study import build_bot5_v2_scores
    from features import build_features
    from final_model_tournament import _blend_equities, _equity_metrics
    from regime_switch_study import classify_stable_regime_v2
    from strategies import score_rule_momentum
    from synergy import build_absolute_momentum_guard
    from verify_paper_settings import YEAR_WINDOWS

    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)

    raw_idx = load_indices_daily()
    macro_raw = load_macro_with_oil()
    _, sd45, ed45 = PERIODS[0]
    emp_audit = audit_empirical_3x3_forward_returns()
    live_snaps = get_latest_four_index_snapshots()

    results = {
        "generated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "live_four_indices": live_snaps,
        "empirical_3x3_forward": emp_audit,
        "markets": {},
    }

    for market in ("KR", "US"):
        panel, sym_meta = load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()
        features, aux = build_features(panel)
        ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, features, mode=("excess" if market == "KR" else "raw"))
        _, base_size_v2, _ = classify_stable_regime_v2(panel, aux)
        macro_score = compute_macro_risk_index(panel, macro_raw)["macro_risk_score"]
        oh_score = compute_stock_overheat_score(panel, aux)["overheat_score"]

        fp = build_causal_fundamental_panel(panel, load_fundamentals(market))
        has_f = fp["has_fund"] > 0.5
        prof_mask = (~has_f) | (fp["op_profitable"] >= 0.5)
        ma240 = _rolling_mean(panel.close, 240)

        if market == "KR":
            v2_rule, _ = build_bot5_v2_scores(panel, features, aux, ens_pred)
            sc_raw = np.where(np.isfinite(v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * v2_rule, np.nan)
            allow_mask = np.array([sym_meta.get(s, {}).get("tier") == "대형우량주" for s in panel.symbols], dtype=bool)
            # Align KOSPI and KOSDAQ strictly causally to panel.dates
            kp_c, kp_h, kp_l = align_index_to_dates(raw_idx["KOSPI"]["bars"], panel.dates)
            kq_c, kq_h, kq_l = align_index_to_dates(raw_idx["KOSDAQ"]["bars"], panel.dates)
            st_p_hard = compute_index_channel_matrix(panel.dates, kp_c, kp_h, kp_l, bear_support_mult=0.0, soft_resistance_mult=0.0)
            st_q_hard = compute_index_channel_matrix(panel.dates, kq_c, kq_h, kq_l, bear_support_mult=0.0, soft_resistance_mult=0.0)
            st_p_bnc = compute_index_channel_matrix(panel.dates, kp_c, kp_h, kp_l, bear_support_mult=0.30, soft_resistance_mult=0.0)
            st_q_bnc = compute_index_channel_matrix(panel.dates, kq_c, kq_h, kq_l, bear_support_mult=0.30, soft_resistance_mult=0.0)
            st_p_soft = compute_index_channel_matrix(panel.dates, kp_c, kp_h, kp_l, bear_support_mult=0.0, soft_resistance_mult=0.25)
            st_q_soft = compute_index_channel_matrix(panel.dates, kq_c, kq_h, kq_l, bear_support_mult=0.0, soft_resistance_mult=0.25)

            # Per-stock exchange-matched resistance block (KOSPI stocks obey KOSPI, KOSDAQ stocks obey KOSDAQ!)
            is_kq = np.array([sym_meta.get(s, {}).get("exchange") == "KOSDAQ" for s in panel.symbols], dtype=bool)
            ex_mult_hard = np.where(is_kq[None, :], st_q_hard["mults"][:, None], st_p_hard["mults"][:, None])
            ex_mult_bnc = np.where(is_kq[None, :], st_q_bnc["mults"][:, None], st_p_bnc["mults"][:, None])
            idx_gate_hard = 0.60 * st_p_hard["mults"] + 0.40 * st_q_hard["mults"]
            idx_gate_strict_min = np.minimum(st_p_hard["mults"], st_q_hard["mults"])
            idx_gate_soft = 0.60 * st_p_soft["mults"] + 0.40 * st_q_soft["mults"]
        else:
            rs_b = score_rule_momentum(panel, aux, use_regime=False)
            abs_g = build_absolute_momentum_guard(panel, features, aux)
            above_240 = (~np.isfinite(ma240)) | (panel.close >= ma240)
            sc_raw = np.where(
                above_240 & np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70),
                0.55 * ens_rank + 0.45 * aux["rs_60d_rank"],
                np.nan,
            )
            allow_mask = np.ones(panel.n_symbols, dtype=bool)
            sp_c, sp_h, sp_l = align_index_to_dates(raw_idx["SP500"]["bars"], panel.dates)
            nq_c, nq_h, nq_l = align_index_to_dates(raw_idx["NASDAQ"]["bars"], panel.dates)
            st_p_hard = compute_index_channel_matrix(panel.dates, sp_c, sp_h, sp_l, bear_support_mult=0.0, soft_resistance_mult=0.0)
            st_q_hard = compute_index_channel_matrix(panel.dates, nq_c, nq_h, nq_l, bear_support_mult=0.0, soft_resistance_mult=0.0)
            st_p_bnc = compute_index_channel_matrix(panel.dates, sp_c, sp_h, sp_l, bear_support_mult=0.30, soft_resistance_mult=0.0)
            st_q_bnc = compute_index_channel_matrix(panel.dates, nq_c, nq_h, nq_l, bear_support_mult=0.30, soft_resistance_mult=0.0)
            st_p_soft = compute_index_channel_matrix(panel.dates, sp_c, sp_h, sp_l, bear_support_mult=0.0, soft_resistance_mult=0.25)
            st_q_soft = compute_index_channel_matrix(panel.dates, nq_c, nq_h, nq_l, bear_support_mult=0.0, soft_resistance_mult=0.25)

            ex_mult_hard = np.minimum(st_p_hard["mults"], st_q_hard["mults"])[:, None] * np.ones((1, panel.n_symbols))
            ex_mult_bnc = np.minimum(st_p_bnc["mults"], st_q_bnc["mults"])[:, None] * np.ones((1, panel.n_symbols))
            idx_gate_hard = 0.50 * st_p_hard["mults"] + 0.50 * st_q_hard["mults"]
            idx_gate_strict_min = np.minimum(st_p_hard["mults"], st_q_hard["mults"])
            idx_gate_soft = 0.50 * st_p_soft["mults"] + 0.50 * st_q_soft["mults"]

        sc_fund = np.where(prof_mask, sc_raw, np.nan)

        # Stock-level resistance guard: block entries sitting right under own 60d ceiling (96%~99.5% of prev 60d high)
        h60_s = _rolling_max(panel.high, 60)
        h60_prev_s = np.vstack([np.full((1, panel.n_symbols), np.nan), h60_s[:-1]])
        under_stock_res = np.isfinite(h60_prev_s) & (h60_prev_s > 0) & (panel.close >= h60_prev_s * 0.96) & (panel.close < h60_prev_s * 0.995)
        sc_fund_no_res = np.where(~under_stock_res, sc_fund, np.nan)

        # Exchange-matched zero-gate score (sets score=NaN on days where THAT stock's index is at Resistance=0.0!)
        sc_fund_ex_hard = np.where(ex_mult_hard > 0.0, sc_fund, np.nan)
        sc_fund_ex_hard_no_sres = np.where(ex_mult_hard > 0.0, sc_fund_no_res, np.nan)
        sc_fund_ex_bnc = np.where(ex_mult_bnc > 0.0, sc_fund, np.nan)

        sz_base = macro_risk_to_size_mult(macro_score, base_size_v2, block_threshold=75.0, caution_threshold=45.0)
        # Combine existing macro risk with 4-index 3x3 gate cleanly
        sz_gate_hard = np.clip(macro_risk_to_size_mult(macro_score, idx_gate_hard, block_threshold=75.0, caution_threshold=45.0), 0.0, 1.15)
        sz_gate_min = np.clip(macro_risk_to_size_mult(macro_score, idx_gate_strict_min, block_threshold=75.0, caution_threshold=45.0), 0.0, 1.15)
        sz_gate_soft = np.clip(macro_risk_to_size_mult(macro_score, idx_gate_soft, block_threshold=75.0, caution_threshold=45.0), 0.0, 1.15)
        # Hybrid: keep v2 base sizing on non-resistance days, multiply by 0.0 when index is strictly at Resistance, boost 1.15x at Support!
        sz_hybrid_gate = np.where(
            idx_gate_strict_min <= 0.0,
            0.0,
            np.where(idx_gate_hard >= 1.05, np.minimum(sz_base * 1.15, 1.15), sz_base),
        )

        bh = benchmark_buy_and_hold(panel, sd45, ed45).equity
        s_i = next(i for i, d in enumerate(panel.dates) if d >= sd45)
        e_i = next(i for i in range(len(panel.dates) - 1, -1, -1) if panel.dates[i] <= ed45)
        w_dates = panel.dates[s_i : e_i + 1]

        def _run_var(sc_mat: np.ndarray, sz_vec: np.ndarray, cm: float, adv: float):
            r = run_close_bet_backtest(
                panel, sc_mat, aux["ma20"], POL_CONC_3, sd45, ed45, "V",
                cost_mult=cm, allowed_symbols=allow_mask, size_mult_by_day=sz_vec,
                overheat_score=oh_score, overheat_block_threshold=75.0,
                max_open_gap_pct=0.04, max_close_chase_pct=0.05, adverse_fill_frac=adv,
            )
            return r

        # Surgical guard: ONLY block BEAR_RESISTANCE (downtrend channel upper ceiling — 10d -1.03%, win 35.8% on KOSPI!)
        # without killing SIDEWAYS_RESISTANCE breakout launchers (+0.71% KR / +1.25% NASDAQ)!
        is_bear_res_p = np.array([(r == "BEAR" and z == "RESISTANCE") for r, z in zip(st_p_hard["regimes"], st_p_hard["zones"])], dtype=bool)
        is_bear_res_q = np.array([(r == "BEAR" and z == "RESISTANCE") for r, z in zip(st_q_hard["regimes"], st_q_hard["zones"])], dtype=bool)
        sz_surgical = np.where(is_bear_res_p, 0.0, sz_base)
        if market == "KR":
            sc_surgical = np.where(np.where(is_kq[None, :], is_bear_res_q[:, None], is_bear_res_p[:, None]), np.nan, sc_fund)
        else:
            sc_surgical = np.where((is_bear_res_p | is_bear_res_q)[:, None], np.nan, sc_fund)

        specs = [
            ("G0_기존_M1_단독", sc_fund, sz_base),
            ("G1_M1+4대지수_3x3하드차단(저항0%)", sc_fund_ex_hard, sz_gate_hard),
            ("G2_M1+4대지수_3x3엄격AND(둘중하나저항시0%)", sc_fund_ex_hard, sz_gate_min),
            ("G3_M1+하이브리드_저항차단+지지115%적극매수", sc_fund_ex_hard, sz_hybrid_gate),
            ("G5_M1+4대지수_소프트(저항25%축소)", sc_fund, sz_gate_soft),
            ("G6_M1+외과수술_하락장상단저항(BEAR_RES)만차단", sc_surgical, sz_surgical),
        ]

        mkt_rows = []
        for label, scm, szv in specs:
            rb = _run_var(scm, szv, 1.0, 0.0)
            ra = _run_var(scm, szv, 1.5, 0.25)
            mb = _equity_metrics(rb.equity)
            ma = _equity_metrics(ra.equity)
            n_tr = len(ra.trades)
            wr = round(float(np.mean([tr.net_ret_pct > 0 for tr in ra.trades])) * 100.0, 1) if ra.trades else 0.0
            row = {
                "label": label,
                "base_ret": mb["cum_ret_pct"],
                "adv_ret": ma["cum_ret_pct"],
                "adv_cagr": ma["cagr_pct"],
                "adv_sharpe": ma["sharpe"],
                "adv_mdd": ma["mdd_pct"],
                "adv_calmar": ma["calmar"],
                "n_trades": n_tr,
                "win_rate": wr,
            }
            if market == "US":
                # Also test M6 (SPY 50% + gated M1 50%)!
                eq_m6_adv = _blend_equities([(0.50, bh), (0.50, ra.equity)], "US", cost_mult=1.5)
                mm6 = _equity_metrics(eq_m6_adv)
                row["m6_adv_ret"] = mm6["cum_ret_pct"]
                row["m6_adv_sharpe"] = mm6["sharpe"]
                row["m6_adv_mdd"] = mm6["mdd_pct"]
            mkt_rows.append(row)

        results["markets"][market] = mkt_rows

    (OUT_STUDY_DIR / "index_channel_gate.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_md(results, OUT_REPORT_DIR / "report.md")
    return results


def _write_md(res: dict, out_md: Path) -> None:
    lines = [
        "# 4대 종합주가지수(코스피·코스닥·S&P500·나스닥) 3×3 지지/저항 게이트 검증 보고서 (PAPER ONLY)",
        "",
        f"- 생성 시각: `{res['generated_at_kst']}`",
        "",
        "## 1. 최신 4대 지수 추세선 지지/저항 실시간 진단",
        "| 지수 | 기준일 | 종가 | 장세 | 채널 위치(60일) | 지지선 ↔ 저항선 | 매매 판정 |",
        "|---|---|---:|---|---|---|---|\n",
    ]
    for name in ("KOSPI", "KOSDAQ", "SP500", "NASDAQ"):
        s = res["live_four_indices"].get(name)
        if not s:
            continue
        lines.append(
            f"| **{name}** | `{s['date']}` | `{s['close']:,.2f}` | {s['regime_ko']} | {s['zone_ko']} (`{s['pos60_pct']:.1f}%`) | "
            f"`{s['lo60']:,.1f}` ↔ `{s['hi60']:,.1f}` | {s['action']} |"
        )
    lines.append("")
    lines.append("## 2. 6년 실증 검증: 장세 × 지지/저항 구간별 이후 10거래일 실제 지수 수익률")
    for name, cells in res["empirical_3x3_forward"].items():
        lines.append(f"### {name}")
        lines.append("| 구간 | 표본일수 | 5일 평균 | 5일 승률 | 10일 평균 | 10일 승률 |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        for k, v in cells.items():
            lines.append(f"| `{k}` | {v['n_days']} | {v['avg_5d_pct']:+.2f}% | {v['win_5d_pct']:.1f}% | {v['avg_10d_pct']:+.2f}% | {v['win_10d_pct']:.1f}% |")
        lines.append("")

    lines.append("## 3. 4.5년 포트폴리오 백테스트 비교 (불리체결 + 비용 1.5배)")
    for mkt in ("KR", "US"):
        lines.append(f"### {mkt}")
        lines.append("| 전략 | 기본1.0x | **불리1.5x** | 샤프 | **MDD** | 칼마 | 거래수 | 승률 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for r in res["markets"][mkt]:
            lines.append(
                f"| `{r['label']}` | {r['base_ret']:+.1f}% | **{r['adv_ret']:+.1f}%** | {r['adv_sharpe']:.2f} | "
                f"**{r['adv_mdd']:+.1f}%** | {r['adv_calmar']:.2f} | {r['n_trades']} | {r['win_rate']:.1f}% |"
            )
        lines.append("")
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    res = run_ablation_backtest()
    print("\n================ LIVE 4-INDEX SUPPORT/RESISTANCE STATUS ================")
    for name in ("KOSPI", "KOSDAQ", "SP500", "NASDAQ"):
        s = res["live_four_indices"][name]
        print(f"  {name:6s} ({s['date']}): {s['close']:9,.2f} | {s['regime_ko']:3s} x {s['zone_ko']} ({s['pos60_pct']:5.1f}%, sl={s['slope60_pct']:+.3f}%/d) [{s['lo60']:,.1f}~{s['hi60']:,.1f}] -> {s['action']}")
    print("\n================ 6-YEAR EMPIRICAL 3x3 FORWARD 10D RETURN ================")
    for name, cells in res["empirical_3x3_forward"].items():
        print(f"  [{name}]")
        for k, v in cells.items():
            print(f"    {k:<20} (n={v['n_days']:3d}): 5d={v['avg_5d_pct']:+5.2f}% (W {v['win_5d_pct']:4.1f}%) | 10d={v['avg_10d_pct']:+5.2f}% (W {v['win_10d_pct']:4.1f}%)")
    print("\n================ 4.5Y ADVERSE 1.5X PORTFOLIO ABLATION ================")
    for mkt in ("KR", "US"):
        print(f"  [{mkt}]")
        for r in res["markets"][mkt]:
            extra = f" | M6: {r['m6_adv_ret']:+.1f}% Sh {r['m6_adv_sharpe']:.2f} MDD {r['m6_adv_mdd']:+.1f}%" if "m6_adv_ret" in r else ""
            print(f"    {r['label']:<42} | base={r['base_ret']:+6.1f}% ADV={r['adv_ret']:+6.1f}% (Sh {r['adv_sharpe']:4.2f}, MDD {r['adv_mdd']:+6.1f}%, Cal {r['adv_calmar']:4.2f}) | N={r['n_trades']:3d} W={r['win_rate']:4.1f}%{extra}")
