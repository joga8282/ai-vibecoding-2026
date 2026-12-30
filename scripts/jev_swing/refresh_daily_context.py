"""Daily Context Refresher (Macro/WTI Oil, Latest Themes) & 14:00 Intraday Close-Bet Live Check.

Provides three strictly read-only / append-only utilities for daily PAPER operations:
  1. `refresh_macro_and_oil_daily()`: appends newly confirmed daily closes for VIX, TNX, USDKRW,
     SOXX, HYG, IEF (`macro_daily.json`) and WTI crude (`oil_wti_daily.json`) from Yahoo Finance.
  2. `refresh_latest_themes()`: recomputes latest KR/US theme heat, leaders, and laggards using
     confirmed incoming daily bars and updates `theme_study.json` (preserving historical `rows`).
  3. `fetch_intraday_closebet_check()`: read-only Yahoo Finance intraday snapshot for `14:00 kr_closebet`
     that grades each candidate on actual today's open-gap (`<=3~4%`) and intraday surge (`<=4~5%`).

Safety:
  - PAPER ONLY. Zero broker auth, zero live orders, zero `.env` or `data/` access.
  - Graceful offline degradation: network failures never crash catchup or briefings.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import quote
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from champion_paper import CHAMP_INCOMING_DIR, _load_expanded_panel  # noqa: E402
from close_bet_risk_study import OIL_WTI_PATH  # noqa: E402
from collect_v3_macro_events import MACRO_DAILY_PATH, MACRO_DIR, MACRO_SYMBOLS  # noqa: E402
from features import build_features  # noqa: E402
from paper_swing import _load_incoming_updates, append_daily_bars_to_panel  # noqa: E402
from regime import classify_four_state_regime, describe_regime_at  # noqa: E402
from theme_study import compute_theme_signals, load_themes  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
EST = ZoneInfo("America/New_York")
THEME_JSON_PATH = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-theme-v1" / "theme_study.json"

ALL_MACRO_TICKERS: Dict[str, str] = {
    **MACRO_SYMBOLS,
    "WTI": "CL=F",
}


def _http_fetch_chart(yf_symbol: str, range_str: str = "1mo", timeout: float = 10.0) -> Optional[dict]:
    """Read-only Yahoo Finance chart JSON fetch (no credentials)."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(yf_symbol, safe='')}?range={range_str}&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError):
            if attempt == 0:
                time.sleep(0.4)
    return None


def _parse_daily_closes(payload: Optional[dict], tz: ZoneInfo, max_date: Optional[str] = None) -> Dict[str, float]:
    """Parse confirmed daily closes {YYYY-MM-DD: close} from Yahoo chart payload."""
    if not payload:
        return {}
    res_list = (payload.get("chart") or {}).get("result") or []
    if not res_list:
        return {}
    res = res_list[0]
    ts_list = res.get("timestamp") or []
    quotes = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    closes = quotes.get("close") or []
    out: Dict[str, float] = {}
    for ts, c in zip(ts_list, closes):
        if ts is None or c is None:
            continue
        try:
            cf = float(c)
        except (TypeError, ValueError):
            continue
        if not np.isfinite(cf) or cf <= 0.0:
            continue
        d_str = datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(tz).date().isoformat()
        if max_date is not None and d_str > max_date:
            continue
        out[d_str] = round(cf, 4)
    return out


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def refresh_macro_and_oil_daily(
    macro_path: Path = MACRO_DAILY_PATH,
    oil_path: Path = OIL_WTI_PATH,
    range_str: str = "1mo",
    now_utc: Optional[datetime] = None,
    fetcher: Callable[[str, str], Optional[dict]] = _http_fetch_chart,
) -> dict:
    """Append newly confirmed daily bars into `macro_daily.json` and `oil_wti_daily.json`."""
    now_dt = now_utc or datetime.now(timezone.utc)
    now_kst = now_dt.astimezone(KST)
    now_est = now_dt.astimezone(EST)
    # Only accept dates <= today's local date; for US tickers before 16:05 EST, exclude unfinished today bar
    us_max_d = (
        now_est.date().isoformat()
        if (now_est.hour * 60 + now_est.minute) >= (16 * 60 + 5)
        else (date.fromordinal(now_est.date().toordinal() - 1)).isoformat()
    )
    kr_max_d = now_kst.date().isoformat()

    macro_data: Dict[str, Dict[str, float]] = {}
    if macro_path.exists():
        macro_data = json.loads(macro_path.read_text(encoding="utf-8"))
    oil_data: Dict[str, Dict[str, float]] = {"WTI": {}}
    if oil_path.exists():
        oil_data = json.loads(oil_path.read_text(encoding="utf-8"))
        if not isinstance(oil_data.get("WTI"), dict):
            oil_data = {"WTI": {}}

    added: Dict[str, int] = {}
    latest_dates: Dict[str, str] = {}
    failed: List[str] = []

    for key, yf_sym in ALL_MACRO_TICKERS.items():
        tz = KST if key == "USDKRW" else EST
        max_d = kr_max_d if key == "USDKRW" else us_max_d
        payload = fetcher(yf_sym, range_str)
        parsed = _parse_daily_closes(payload, tz=tz, max_date=max_d)
        if not parsed:
            failed.append(key)
            continue
        target_map = oil_data["WTI"] if key == "WTI" else macro_data.setdefault(key, {})
        before_n = len(target_map)
        for d_str, val in parsed.items():
            if d_str not in target_map:
                target_map[d_str] = val
        # Keep chronological key order
        sorted_map = dict(sorted(target_map.items()))
        if key == "WTI":
            oil_data["WTI"] = sorted_map
        else:
            macro_data[key] = sorted_map
        added[key] = len(sorted_map) - before_n
        latest_dates[key] = max(sorted_map.keys()) if sorted_map else ""

    if any(k in added for k in MACRO_SYMBOLS):
        _atomic_write_json(macro_path, macro_data)
    if "WTI" in added:
        _atomic_write_json(oil_path, oil_data)

    return {
        "ok": len(added) > 0,
        "added": added,
        "latest_dates": latest_dates,
        "failed": failed,
    }


def refresh_latest_themes(
    theme_json_path: Path = THEME_JSON_PATH,
    incoming_dir: Path = CHAMP_INCOMING_DIR,
    panel_loader: Callable[[str], Tuple[object, Dict[str, dict]]] = _load_expanded_panel,
) -> dict:
    """Recompute latest KR/US theme heat & leader/laggard snapshots on confirmed incoming bars."""
    existing: dict = {"current_regimes": {}, "latest_themes": {}, "rows": []}
    if theme_json_path.exists():
        try:
            existing = json.loads(theme_json_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {"current_regimes": {}, "latest_themes": {}, "rows": []}

    updated_dates: Dict[str, str] = {}
    for market in ("KR", "US"):
        panel, sym_meta = panel_loader(market)
        inc = _load_incoming_updates(market, panel.dates[-1], incoming_dir)
        if inc:
            panel = append_daily_bars_to_panel(panel, inc)
        features, aux = build_features(panel)
        states, size_mult, diag = classify_four_state_regime(panel, aux)
        existing.setdefault("current_regimes", {})[market] = describe_regime_at(panel, states, size_mult, diag, panel.n_days - 1)
        dummy_ai = np.zeros_like(panel.close, dtype=np.float64)
        _, snap = compute_theme_signals(panel, features, aux, dummy_ai, load_themes(market))
        if market == "KR":
            for th in snap.get("themes") or []:
                ld = th.get("leader") or {}
                if ld.get("symbol"):
                    ld["name"] = sym_meta.get(ld["symbol"], {}).get("name", ld.get("name") or ld["symbol"])
                for lg in th.get("laggards") or []:
                    if lg.get("symbol"):
                        lg["name"] = sym_meta.get(lg["symbol"], {}).get("name", lg.get("name") or lg["symbol"])
        existing.setdefault("latest_themes", {})[market] = snap
        updated_dates[market] = snap["as_of_date"]

    _atomic_write_json(theme_json_path, existing)
    return {"ok": True, "as_of_dates": updated_dates}


def _to_yahoo_symbol(symbol: str, market: str, exchange: str = "") -> str:
    if market == "US":
        return symbol.replace(".", "-")
    ex = (exchange or "").upper()
    suffix = ".KQ" if "KOSDAQ" in ex else ".KS"
    return f"{symbol}{suffix}"


def _extract_intraday_bar(payload: Optional[dict], tz: ZoneInfo) -> Optional[dict]:
    """Extract live intraday price, today's open, and strictly prior confirmed close from Yahoo chart JSON."""
    if not payload:
        return None
    res_list = (payload.get("chart") or {}).get("result") or []
    if not res_list:
        return None
    res = res_list[0]
    meta = res.get("meta") or {}
    ts_list = res.get("timestamp") or []
    quotes = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    opens = quotes.get("open") or []
    closes = quotes.get("close") or []

    rows: List[Tuple[str, float, float]] = []
    for ts, o, c in zip(ts_list, opens, closes):
        if ts is None or c is None:
            continue
        try:
            cf = float(c)
            of = float(o) if o is not None else cf
        except (TypeError, ValueError):
            continue
        if not (np.isfinite(cf) and cf > 0.0 and np.isfinite(of) and of > 0.0):
            continue
        d_str = datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(tz).date().isoformat()
        rows.append((d_str, of, cf))
    if not rows:
        return None

    # Deduplicate by local date keeping latest entry per day
    by_day: Dict[str, Tuple[float, float]] = {}
    for d_str, of, cf in rows:
        by_day[d_str] = (of, cf)
    days = sorted(by_day.keys())
    cur_day = days[-1]
    cur_open, cur_close = by_day[cur_day]
    live_px = float(meta.get("regularMarketPrice") or cur_close)
    prev_close = by_day[days[-2]][1] if len(days) >= 2 else float(meta.get("chartPreviousClose") or cur_open)
    if prev_close <= 0.0:
        return None
    return {
        "trade_date": cur_day,
        "prev_close": round(prev_close, 4),
        "today_open": round(cur_open, 4),
        "live_price": round(live_px, 4),
    }


def fetch_intraday_closebet_check(
    candidates: List[dict],
    market: str = "KR",
    max_open_gap_pct: float = 0.04,
    max_close_chase_pct: float = 0.05,
    conserv_gap_pct: float = 0.03,
    conserv_chase_pct: float = 0.04,
    max_items: int = 6,
    fetcher: Callable[[str, str], Optional[dict]] = _http_fetch_chart,
) -> List[dict]:
    """Fetch read-only live intraday open/price for top candidates and grade close-bet eligibility."""
    tz = KST if market == "KR" else EST
    results: List[dict] = []
    seen = set()

    for item in candidates:
        if len(results) >= max_items:
            break
        sym = str(item.get("symbol") or "")
        if not sym or sym in seen:
            continue
        seen.add(sym)
        ex = str(item.get("exchange") or "")
        yf_sym = _to_yahoo_symbol(sym, market, ex)
        payload = fetcher(yf_sym, "5d")
        # Fallback between .KS and .KQ for KR tickers when exchange metadata is absent
        if payload is None and market == "KR" and not ex:
            alt = f"{sym}.KQ" if yf_sym.endswith(".KS") else f"{sym}.KS"
            payload = fetcher(alt, "5d")
        bar = _extract_intraday_bar(payload, tz=tz)
        if bar is None:
            continue
        prev_c = float(bar["prev_close"])
        gap_ret = float(bar["today_open"]) / prev_c - 1.0
        day_ret = float(bar["live_price"]) / prev_c - 1.0

        if gap_ret > max_open_gap_pct or day_ret > max_close_chase_pct:
            status = "BLOCKED_ALL"
            verdict = "🚨 추격 차단 (M1/M2 불가)"
        elif gap_ret > conserv_gap_pct or day_ret > conserv_chase_pct:
            status = "BLOCKED_M2"
            verdict = "⚠️ 보수 차단 (M1 가능 · M2 불가)"
        else:
            status = "PASS"
            verdict = "✅ 종가배팅 진입 가능"

        results.append({
            "symbol": sym,
            "name": item.get("name", sym),
            "trade_date": bar["trade_date"],
            "prev_close": prev_c,
            "today_open": float(bar["today_open"]),
            "live_price": float(bar["live_price"]),
            "gap_pct": round(gap_ret * 100.0, 2),
            "day_ret_pct": round(day_ret * 100.0, 2),
            "status": status,
            "verdict": verdict,
        })
    return results


def refresh_all_daily_context(
    macro_path: Path = MACRO_DAILY_PATH,
    oil_path: Path = OIL_WTI_PATH,
    theme_json_path: Path = THEME_JSON_PATH,
    incoming_dir: Path = CHAMP_INCOMING_DIR,
    refresh_surge_radar: bool = True,
) -> dict:
    """One-shot safe refresh of Macro/WTI Oil + Latest KR/US Themes + Surge Radar & Breaking News."""
    m_res = refresh_macro_and_oil_daily(macro_path=macro_path, oil_path=oil_path)
    try:
        from index_channel_gate import refresh_indices_daily

        idx_res = refresh_indices_daily()
    except Exception as exc:
        idx_res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    try:
        from macro_crisis_radar import refresh_macro_crisis_radar

        crisis_res = refresh_macro_crisis_radar()
    except Exception as exc:
        crisis_res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    try:
        from kr_export_radar import refresh_kr_export_10d_radar

        export_res = refresh_kr_export_10d_radar()
        export_summary = {"ok": True, "online": export_res.get("online"), "overall_yoy_pct": export_res.get("overall_yoy_pct")}
    except Exception as exc:
        export_summary = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    t_res = refresh_latest_themes(theme_json_path=theme_json_path, incoming_dir=incoming_dir)
    s_res: Optional[dict] = None
    rot_res: Optional[dict] = None
    if refresh_surge_radar:
        try:
            from earnings_surge_top_study import refresh_latest_surge_radar

            s_res = refresh_latest_surge_radar(with_news=True, incoming_dir=incoming_dir)
        except Exception as exc:
            s_res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        try:
            from rotation_prelaunch import refresh_rotation_prelaunch

            rot_res = refresh_rotation_prelaunch(markets=("KR", "US"), check_live=True, incoming_dir=incoming_dir)
        except Exception as exc:
            rot_res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        try:
            from us_to_kr_morning_bridge import refresh_us_to_kr_morning_bridge

            bridge_res = refresh_us_to_kr_morning_bridge(incoming_dir=incoming_dir, with_live_news=True)
        except Exception as exc:
            bridge_res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        try:
            from w_bottom_scanner import refresh_w_bottom_latest

            w_res = refresh_w_bottom_latest(incoming_dir=incoming_dir)
            w_summary = {
                "ok": True,
                "kr": len(((w_res.get("markets") or {}).get("KR") or {}).get("candidates") or []),
                "us": len(((w_res.get("markets") or {}).get("US") or {}).get("candidates") or []),
            }
        except Exception as exc:
            w_summary = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        try:
            from annual_sector_outlook import check_and_dispatch_scheduled_outlook_alerts

            outlook_summary = check_and_dispatch_scheduled_outlook_alerts()
        except Exception as exc:
            outlook_summary = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    else:
        bridge_res = None
        w_summary = None
        outlook_summary = None
    return {
        "ok": True,
        "macro": m_res,
        "indices": idx_res,
        "crisis_radar": crisis_res,
        "export_10d": export_summary,
        "themes": t_res,
        "surge_radar": s_res,
        "rotation_prelaunch": rot_res,
        "morning_bridge": bridge_res,
        "w_bottom": w_summary,
        "annual_outlook": outlook_summary,
    }


if __name__ == "__main__":
    res = refresh_all_daily_context()
    print(json.dumps(res, ensure_ascii=False, indent=2))
