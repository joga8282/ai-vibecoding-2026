"""Version 3 Data Collector: Global Macro Leading Indicators, KR Bad Disclosures (DART), & US Earnings Dates.

Collects strictly historical, zero-lookahead datasets for v3 validation (offline research / PAPER ONLY):
  1. Global Macro 6y Daily Bars (Yahoo Finance):
       - `^VIX`  : CBOE Volatility Index (Fear gauge)
       - `^TNX`  : US 10-Year Treasury Yield
       - `KRW=X` : USD/KRW Exchange Rate (KR foreign outflow leading signal)
       - `SOXX`  : US Semiconductor ETF (global tech / KOSPI semi leading signal)
       - `HYG`   : High-Yield Corporate Bond ETF
       - `IEF`   : US 7-10Y Treasury Bond ETF (`HYG/IEF` = credit spread risk gauge)
  2. KR Real Historical Bad Disclosures (OpenDART `list.json`, `pblntf_ty=B` 주요사항보고서, 2022~2026):
       - Captures exact `rcept_dt` for dilutive / distressed filings (유상증자, 전환사채, 신주인수권부사채,
         교환사채, 감자, 횡령, 배임, 거래정지) across all 158 KR 대형우량주 -> blocks entries for 20 trading days
         strictly AFTER `rcept_dt` (effective `rcept_dt + 1d`, zero look-ahead!).
  3. US Real Historical Earnings Dates (Yahoo `v8/finance/chart?...&events=earn` across 284 US stocks):
       - Captures historical earnings announcement dates (known in advance via earnings calendar) -> blocks
         new entries within 3 trading days BEFORE an earnings date to avoid binary overnight gap crashes!

Safety:
  - Offline research / PAPER ONLY. Never prints `.env` secrets or edits `app/`, `data/`, `.env`.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from collect_fundamentals import _read_env_key, fetch_dart_corp_codes  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402

MACRO_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3"
MACRO_DAILY_PATH = MACRO_DIR / "macro_daily.json"
KR_BAD_DISC_PATH = MACRO_DIR / "kr_bad_disclosures.json"
US_EARNINGS_PATH = MACRO_DIR / "us_earnings_dates.json"

EST = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")

MACRO_SYMBOLS = {
    "VIX": "^VIX",
    "TNX": "^TNX",
    "USDKRW": "KRW=X",
    "SOXX": "SOXX",
    "HYG": "HYG",
    "IEF": "IEF",
}

BAD_DART_KEYWORDS = (
    "유상증자결정",
    "전환사채권발행결정",
    "신주인수권부사채권발행결정",
    "교환사채권발행결정",
    "감자결정",
    "횡령",
    "배임",
    "부도발생",
    "영업정지",
    "회생절차",
)


def _fetch_json(url: str, timeout: float = 12.0, retries: int = 3) -> Optional[dict]:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code == 403 and attempt == 0:
                raise
            time.sleep(0.5 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(0.5 * (attempt + 1))
    return None


def collect_macro_daily(as_of_date: str = "2026-12-18") -> Dict[str, Dict[str, float]]:
    MACRO_DIR.mkdir(parents=True, exist_ok=True)
    if MACRO_DAILY_PATH.exists():
        cached = json.loads(MACRO_DAILY_PATH.read_text(encoding="utf-8"))
        if all(k in cached and len(cached[k]) > 1000 for k in MACRO_SYMBOLS):
            return cached

    out: Dict[str, Dict[str, float]] = {}
    for key, ysym in MACRO_SYMBOLS.items():
        qsym = ysym.replace("^", "%5E").replace("=", "%3D")
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{qsym}?range=6y&interval=1d"
        raw = _fetch_json(url)
        by_date: Dict[str, float] = {}
        if raw:
            res = ((raw.get("chart") or {}).get("result") or [])
            if res:
                ts_list = res[0].get("timestamp") or []
                closes = (((res[0].get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
                tz = KST if key == "USDKRW" else EST
                for i, ts in enumerate(ts_list):
                    if ts is None or i >= len(closes) or closes[i] is None:
                        continue
                    v = float(closes[i])
                    if v <= 0:
                        continue
                    d_str = str(datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(tz).date())
                    if d_str <= as_of_date:
                        by_date[d_str] = round(v, 4)
        out[key] = by_date
        print(f"  [MACRO] {key:7s} ({ysym:6s}): {len(by_date)} daily closes ({min(by_date) if by_date else '-'} .. {max(by_date) if by_date else '-'})")

    MACRO_DAILY_PATH.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def collect_kr_bad_disclosures(bgn_de: str = "20220101", end_de: str = "20261218") -> Dict[str, List[dict]]:
    """Fetch official OpenDART `pblntf_ty=B` (주요사항보고서) dilutive/distressed filings for 158 KR large-caps."""
    MACRO_DIR.mkdir(parents=True, exist_ok=True)
    if KR_BAD_DISC_PATH.exists():
        return json.loads(KR_BAD_DISC_PATH.read_text(encoding="utf-8"))

    dart_key = _read_env_key("DART_API_KEY")
    if not dart_key:
        print("[DART BAD] DART_API_KEY missing; skipping.")
        return {}
    p_kr, meta = load_expanded_kr_panel()
    large_syms = [s for s in p_kr.symbols if meta[s]["tier"] == "대형우량주"]
    corp_map = fetch_dart_corp_codes(dart_key)

    out: Dict[str, List[dict]] = {}
    total_events = 0
    for idx, sym in enumerate(large_syms, start=1):
        corp = corp_map.get(sym)
        if not corp:
            continue
        url = "https://opendart.fss.or.kr/api/list.json?" + urlencode({
            "crtfc_key": dart_key,
            "corp_code": corp,
            "bgn_de": bgn_de,
            "end_de": end_de,
            "pblntf_ty": "B",
            "page_count": "100",
        })
        raw = _fetch_json(url, timeout=10.0)
        evs: List[dict] = []
        if raw and raw.get("status") == "000":
            for row in raw.get("list") or []:
                nm = (row.get("report_nm") or "").strip()
                dt = (row.get("rcept_dt") or "").strip()
                if len(dt) == 8 and any(kw in nm for kw in BAD_DART_KEYWORDS):
                    evs.append({
                        "date": f"{dt[:4]}-{dt[4:6]}-{dt[6:8]}",
                        "report_nm": nm,
                        "rcept_no": row.get("rcept_no", ""),
                    })
        if evs:
            evs.sort(key=lambda x: x["date"])
            out[sym] = evs
            total_events += len(evs)
        if idx % 40 == 0 or idx == len(large_syms):
            print(f"  [DART BAD] {idx}/{len(large_syms)} large-caps scanned (flagged_syms={len(out)}, events={total_events})")
        time.sleep(0.03)

    KR_BAD_DISC_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def _fetch_us_earnings_one(sym: str, as_of_date: str) -> Tuple[str, List[str]]:
    ysym = sym.replace(".", "-")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ysym}?range=6y&interval=1d&events=earn"
    raw = _fetch_json(url, timeout=10.0, retries=2)
    dates: List[str] = []
    if raw:
        res = (raw.get("chart") or {}).get("result") or []
        if res:
            earn_map = ((res[0].get("events") or {}).get("earnings") or {})
            for item in earn_map.values():
                ts = item.get("date")
                if ts is not None:
                    d_str = str(datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(EST).date())
                    if d_str <= as_of_date:
                        dates.append(d_str)
    return sym, sorted(set(dates))


def collect_us_earnings_dates(as_of_date: str = "2026-12-18") -> Dict[str, List[str]]:
    """Fetch historical earnings dates for 284 US stocks via Yahoo chart events=earn."""
    MACRO_DIR.mkdir(parents=True, exist_ok=True)
    if US_EARNINGS_PATH.exists():
        return json.loads(US_EARNINGS_PATH.read_text(encoding="utf-8"))

    p_us, _ = load_expanded_us_panel()
    out: Dict[str, List[str]] = {}
    t0 = time.time()
    done = 0
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = {pool.submit(_fetch_us_earnings_one, sym, as_of_date): sym for sym in p_us.symbols}
        for fut in as_completed(futs):
            done += 1
            sym, ds = fut.result()
            if ds:
                out[sym] = ds
            if done % 100 == 0 or done == len(p_us.symbols):
                tot = sum(len(v) for v in out.values())
                print(f"  [US EARNINGS] {done}/{len(p_us.symbols)} done (covered={len(out)}, dates={tot}, {time.time()-t0:.1f}s)")

    US_EARNINGS_PATH.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def main() -> None:
    # Fast network preflight
    req = urllib.request.Request(
        "https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX?range=5d&interval=1d",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        if r.status != 200:
            raise RuntimeError(f"Preflight HTTP {r.status}")

    print("1) Collecting 6y global macro daily bars...")
    collect_macro_daily()
    print("2) Collecting KR OpenDART dilutive/distressed filings (158 large-caps)...")
    collect_kr_bad_disclosures()
    print("3) Collecting US historical earnings dates (284 stocks)...")
    collect_us_earnings_dates()
    print("[OK] v3 macro & event datasets complete.")


if __name__ == "__main__":
    main()
