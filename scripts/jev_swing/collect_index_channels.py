"""Collect 6-year daily OHLCV for 4 Major Composite Indices: KOSPI, KOSDAQ, S&P500, NASDAQ (+QQQ).

Read-only public Yahoo Finance v8 chart endpoint (zero API keys, zero Toss OAuth conflict).
Stores cleanly in `.ai-observer/studies/jev-swing/macro-v3/indices_daily.json`.
PAPER ONLY. Never touches `app/`, `data/`, `.env`, or live order paths.
"""
from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict
from zoneinfo import ZoneInfo

ROOT_DIR = Path(__file__).resolve().parents[2]
OUT_PATH = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3" / "indices_daily.json"
KST = ZoneInfo("Asia/Seoul")
ET = ZoneInfo("America/New_York")

INDEX_SPECS = {
    "KOSPI": ("^KS11", "KR", KST),
    "KOSDAQ": ("^KQ11", "KR", KST),
    "SP500": ("SPY", "US", ET),
    "NASDAQ": ("^IXIC", "US", ET),
    "QQQ": ("QQQ", "US", ET),
}


def fetch_index_history(yahoo_sym: str, tz: ZoneInfo, range_str: str = "6y") -> Dict[str, dict]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_sym}?range={range_str}&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
    raw = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                if resp.status == 200:
                    raw = json.loads(resp.read().decode("utf-8"))
                    break
        except Exception:
            time.sleep(0.6 * (attempt + 1))
    if not raw:
        raise RuntimeError(f"Failed to fetch {yahoo_sym}")

    res0 = ((raw.get("chart") or {}).get("result") or [None])[0]
    if not res0:
        raise RuntimeError(f"Empty result for {yahoo_sym}")
    ts_list = res0.get("timestamp") or []
    q = ((res0.get("indicators") or {}).get("quote") or [{}])[0]
    opens, highs, lows, closes, vols = (
        q.get("open") or [],
        q.get("high") or [],
        q.get("low") or [],
        q.get("close") or [],
        q.get("volume") or [],
    )
    out: Dict[str, dict] = {}
    for i, ts in enumerate(ts_list):
        if ts is None or i >= len(closes):
            continue
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        v = vols[i] if i < len(vols) else 0.0
        if any(x is None for x in (o, h, l, c)):
            continue
        o_f, h_f, l_f, c_f = float(o), float(h), float(l), float(c)
        if o_f <= 0 or h_f <= 0 or l_f <= 0 or c_f <= 0 or h_f < l_f:
            continue
        d_str = str(datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(tz).date())
        out[d_str] = {
            "o": round(o_f, 4),
            "h": round(h_f, 4),
            "l": round(l_f, 4),
            "c": round(c_f, 4),
            "v": round(max(float(v or 0.0), 0.0), 1),
        }
    return dict(sorted(out.items()))


def collect_all_indices(out_path: Path = OUT_PATH) -> dict:
    doc = {
        "fetched_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "indices": {},
    }
    for name, (ysym, mkt, tz) in INDEX_SPECS.items():
        bars = fetch_index_history(ysym, tz)
        dates = sorted(bars.keys())
        doc["indices"][name] = {
            "yahoo_symbol": ysym,
            "market": mkt,
            "n_days": len(dates),
            "first_date": dates[0] if dates else "",
            "last_date": dates[-1] if dates else "",
            "bars": bars,
        }
        print(f"[{name} ({ysym})] {len(dates)} bars: {dates[0]} ~ {dates[-1]} (last close={bars[dates[-1]]['c']:,.2f})")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out_path)
    return doc


if __name__ == "__main__":
    collect_all_indices()
