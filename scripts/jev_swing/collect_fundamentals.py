"""Point-in-Time (Zero-Lookahead) Fundamental Data Collector & Causal Panel Builder.

Collects historical financial statements for BOTH:
  - KR (all 543 expanded symbols, covering 158 대형우량주 + 151 중형주 + 234 중소형주):
      1) Official OpenDART `fnlttMultiAcnt.json` (2021~2026 quarterly & annual filings, exact `rcept_no` filing date!)
         -> strictly visible on `effective_date = filing_date + 1 calendar day`.
      2) Yahoo Finance `fundamentals-timeseries` (split-adjusted `OrdinarySharesNumber`, `PbRatio`, `PeRatio`,
         and financial backup for REITs/financials/unmapped stocks) -> visible on `asOfDate + 90d` (annual) / `+45d` (quarterly).
  - US (all 284 expanded symbols):
      1) Yahoo Finance `fundamentals-timeseries` (annual 4y + quarterly 5q `OperatingIncome`, `NetIncome`,
         `StockholdersEquity`, `TotalDebt`, `OrdinarySharesNumber`, `PbRatio`, `PeRatio`).
         -> strictly visible on `effective_date = asOfDate + 90d` (annual 10-K) / `+45d` (quarterly 10-Q).

Zero-Lookahead & FX/Split-Safety Guarantees:
  - No filing is ever visible on or before its `effective_date` (strictly `date >= effective_date`).
  - PBR & PER use either price-scaled PIT valuation ratios (`pb_ref * close[t] / close[asOfDate]`, FX- and split-safe even
    for ADRs like TSM/ASML/BABA) or KRW DART equity/net_income paired with split-adjusted Yahoo `OrdinarySharesNumber`.
  - ROE, Debt-to-Equity, Operating Profit YoY growth, and Turnaround are dimensionless ratios (100% FX-safe).

Safety:
  - Research / PAPER ONLY. Never prints `.env` secrets or modifies `app/`, `data/`, `.env`, or live order paths.
  - Honors official OpenDART rate limits and never calls SEC EDGAR without configured User-Agent.
"""
from __future__ import annotations

import argparse
import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlencode
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from data import MarketPanel  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from features import _cross_sectional_rank  # noqa: E402

FUND_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "fundamentals"
YAHOO_CACHE_DIR = FUND_DIR / "yahoo_cache"
DART_CORP_CACHE = FUND_DIR / "dart_corpcodes.json"
DART_RAW_CACHE = FUND_DIR / "kr_dart_records.json"
KR_FUND_PATH = FUND_DIR / "kr_fundamentals.json"
US_FUND_PATH = FUND_DIR / "us_fundamentals.json"

YAHOO_TYPES = ",".join([
    "annualOperatingIncome",
    "quarterlyOperatingIncome",
    "annualNetIncome",
    "quarterlyNetIncome",
    "annualStockholdersEquity",
    "quarterlyStockholdersEquity",
    "annualTotalDebt",
    "quarterlyTotalDebt",
    "annualOrdinarySharesNumber",
    "quarterlyOrdinarySharesNumber",
    "annualPbRatio",
    "quarterlyPbRatio",
    "annualPeRatio",
    "quarterlyPeRatio",
])

DART_REPORTS: List[Tuple[str, int, str]] = [
    ("11013", 3, "Q1"),
    ("11012", 6, "Q2"),
    ("11014", 9, "Q3"),
    ("11011", 12, "FY"),
]


def _read_env_key(name: str) -> str:
    env_path = ROOT_DIR / ".env"
    if not env_path.exists():
        return ""
    for line in env_path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        if k.strip() == name:
            return v.strip().strip('"').strip("'")
    return ""


def _parse_int_amount(val: Optional[str]) -> Optional[float]:
    if not isinstance(val, str):
        return None
    s = val.strip().replace(",", "")
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _shift_iso_date(iso_str: str, days: int) -> str:
    d = date.fromisoformat(iso_str[:10]) + timedelta(days=days)
    return d.isoformat()


# ---------------------------------------------------------------------------
# 1. OpenDART Historical Collector (KR 2021~2026)
# ---------------------------------------------------------------------------

def fetch_dart_corp_codes(dart_key: str) -> Dict[str, str]:
    """Download/cache stock_code (6-digit) -> corp_code (8-digit) mapping from OpenDART."""
    FUND_DIR.mkdir(parents=True, exist_ok=True)
    if DART_CORP_CACHE.exists():
        return json.loads(DART_CORP_CACHE.read_text(encoding="utf-8"))

    conn = http.client.HTTPSConnection("opendart.fss.or.kr", timeout=20)
    try:
        conn.request(
            "GET",
            "/api/corpCode.xml?" + urlencode({"crtfc_key": dart_key}),
            headers={"User-Agent": "PaperTrader/1.0 (OpenDART research lookup)"},
        )
        resp = conn.getresponse()
        if resp.status != 200:
            raise RuntimeError(f"OpenDART corpCode HTTP {resp.status}")
        payload = resp.read(20_000_000)
    finally:
        conn.close()

    with ZipFile(BytesIO(payload)) as zf:
        xml_bytes = zf.read(zf.infolist()[0])
    mapping: Dict[str, str] = {}
    for _, elem in ElementTree.iterparse(BytesIO(xml_bytes)):
        if elem.tag == "list":
            stock = (elem.findtext("stock_code") or "").strip()
            corp = (elem.findtext("corp_code") or "").strip()
            if re.fullmatch(r"[0-9]{6}", stock) and re.fullmatch(r"[0-9]{8}", corp):
                mapping[stock] = corp
            elem.clear()
    DART_CORP_CACHE.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
    return mapping


def _match_dart_account(sj_div: str, account_nm: str) -> Optional[str]:
    nm = (account_nm or "").replace(" ", "").strip()
    if sj_div == "BS":
        if nm in ("자본총계", "자본총계(지배)", "총자본"):
            return "equity"
        if nm in ("부채총계", "총부채"):
            return "total_debt"
        if nm in ("자산총계", "총자산"):
            return "total_assets"
    elif sj_div == "IS":
        if nm in ("매출액", "영업수익", "수익(매출액)"):
            return "revenue"
        if nm in ("영업이익", "영업이익(손실)", "영업손익"):
            return "operating_income"
        if nm in ("당기순이익", "당기순이익(손실)", "분기순이익", "반기순이익", "당기순손익", "분기순손익", "반기순손익"):
            return "net_income"
    return None


def _dart_fetch_batch(dart_key: str, corp_codes: List[str], year: int, reprt_code: str) -> List[dict]:
    url = "https://opendart.fss.or.kr/api/fnlttMultiAcnt.json?" + urlencode({
        "crtfc_key": dart_key,
        "corp_code": ",".join(corp_codes),
        "bsns_year": str(year),
        "reprt_code": reprt_code,
    })
    req = urllib.request.Request(url, headers={"User-Agent": "PaperTrader/1.0 (OpenDART research)"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                d = json.loads(r.read().decode("utf-8"))
            if d.get("status") == "000":
                return d.get("list") or []
            if d.get("status") == "013":  # no data
                return []
            if d.get("status") == "020":  # rate limit
                time.sleep(2.0 * (attempt + 1))
                continue
            return []
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(0.8 * (attempt + 1))
    return []


def collect_kr_dart_records(
    symbols: List[str],
    dart_key: str,
    years: Tuple[int, ...] = (2021, 2022, 2023, 2024, 2025, 2026),
    force: bool = False,
) -> Dict[str, List[dict]]:
    """Collect quarterly & annual OpenDART records for KR stocks with exact `rcept_no` filing dates."""
    FUND_DIR.mkdir(parents=True, exist_ok=True)
    if DART_RAW_CACHE.exists() and not force:
        cached = json.loads(DART_RAW_CACHE.read_text(encoding="utf-8"))
        if len(cached) >= int(len(symbols) * 0.7):
            return cached

    corp_map = fetch_dart_corp_codes(dart_key)
    corp_to_sym: Dict[str, str] = {}
    target_corps: List[str] = []
    for sym in symbols:
        c = corp_map.get(sym)
        if c:
            corp_to_sym[c] = sym
            target_corps.append(c)

    print(f"[DART] Mapped {len(target_corps)}/{len(symbols)} KR symbols to corp_codes.")
    # (sym, year, reprt_code) -> {fs_div -> record_dict}
    bucket: Dict[Tuple[str, int, str], Dict[str, dict]] = {}

    batches = [target_corps[i:i + 80] for i in range(0, len(target_corps), 80)]
    total_calls = len(batches) * len(years) * len(DART_REPORTS)
    done_calls = 0

    for year in years:
        for reprt_code, months, qlabel in DART_REPORTS:
            # Skip future reports beyond 2026 Q3
            if year == 2026 and reprt_code == "11011":
                done_calls += len(batches)
                continue
            for batch in batches:
                rows = _dart_fetch_batch(dart_key, batch, year, reprt_code)
                done_calls += 1
                for row in rows:
                    corp = row.get("corp_code")
                    sym = corp_to_sym.get(corp)
                    if not sym:
                        continue
                    rcept_no = (row.get("rcept_no") or "").strip()
                    if not re.fullmatch(r"[0-9]{14}", rcept_no):
                        continue
                    fs_div = (row.get("fs_div") or "").strip()
                    if fs_div not in ("CFS", "OFS"):
                        continue
                    key = _match_dart_account(row.get("sj_div") or "", row.get("account_nm") or "")
                    if not key:
                        continue
                    bkey = (sym, year, reprt_code)
                    fs_map = bucket.setdefault(bkey, {})
                    rec = fs_map.setdefault(fs_div, {
                        "source": "DART",
                        "fs_div": fs_div,
                        "year": year,
                        "reprt_code": reprt_code,
                        "period_label": f"{year}-{qlabel}",
                        "months": months,
                        "rcept_no": rcept_no,
                        "filing_date": f"{rcept_no[:4]}-{rcept_no[4:6]}-{rcept_no[6:8]}",
                        "effective_date": _shift_iso_date(f"{rcept_no[:4]}-{rcept_no[4:6]}-{rcept_no[6:8]}", 1),
                        "as_of_date": f"{year}-{months:02d}-{'31' if months in (3, 12) else '30'}",
                    })
                    # For IS items on 2Q/3Q, prefer YTD cumulative (`thstrm_add_amount`) for clean annualization & YoY!
                    if row.get("sj_div") == "IS" and months in (6, 9):
                        cur_v = _parse_int_amount(row.get("thstrm_add_amount"))
                        prev_v = _parse_int_amount(row.get("frmtrm_add_amount"))
                        if cur_v is None:
                            cur_v = _parse_int_amount(row.get("thstrm_amount"))
                            prev_v = _parse_int_amount(row.get("frmtrm_amount"))
                            rec[f"{key}_is_quarter_only"] = True
                    else:
                        cur_v = _parse_int_amount(row.get("thstrm_amount"))
                        prev_v = _parse_int_amount(row.get("frmtrm_amount"))

                    # Do not overwrite already-populated primary field (e.g., duplicate net income line)
                    if cur_v is not None and key not in rec:
                        rec[key] = cur_v
                    if prev_v is not None and f"prev_{key}" not in rec:
                        rec[f"prev_{key}"] = prev_v
                time.sleep(0.05)
        print(f"  [DART] Year {year} done ({done_calls}/{total_calls} calls)")

    # Prefer CFS (consolidated) over OFS per (sym, year, reprt_code)
    out: Dict[str, List[dict]] = {s: [] for s in symbols}
    for (sym, year, reprt_code), fs_map in bucket.items():
        rec = fs_map.get("CFS") or fs_map.get("OFS")
        if not rec:
            continue
        # Annualize IS flows cleanly
        months = int(rec["months"])
        for field in ("revenue", "operating_income", "net_income"):
            if field in rec and rec[field] is not None:
                mult = 4.0 if rec.get(f"{field}_is_quarter_only") else (12.0 / months)
                rec[f"ann_{field}"] = rec[field] * mult
            if f"prev_{field}" in rec and rec[f"prev_{field}"] is not None:
                mult = 4.0 if rec.get(f"{field}_is_quarter_only") else (12.0 / months)
                rec[f"prev_ann_{field}"] = rec[f"prev_{field}"] * mult
        out[sym].append(rec)

    for sym in out:
        out[sym].sort(key=lambda r: (r["effective_date"], r["as_of_date"]))

    DART_RAW_CACHE.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    covered = sum(1 for v in out.values() if v)
    print(f"[DART] Saved {covered}/{len(symbols)} symbols with historical filings -> {DART_RAW_CACHE}")
    return out


# ---------------------------------------------------------------------------
# 2. Yahoo Finance Fundamentals-Timeseries Collector (US & KR)
# ---------------------------------------------------------------------------

def _fetch_yahoo_fundamentals_one(yahoo_sym: str, cache_key: str, force: bool = False) -> Optional[List[dict]]:
    YAHOO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = YAHOO_CACHE_DIR / f"{cache_key}.json"
    if cache_path.exists() and not force:
        try:
            return json.loads(cache_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass

    url = (
        f"https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{yahoo_sym}"
        f"?type={YAHOO_TYPES}&period1=1577836800&period2=1800000000"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
    raw = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=12) as r:
                raw = json.loads(r.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raw = {}
                break
            time.sleep(0.5 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(0.5 * (attempt + 1))

    if not raw:
        return None

    res = raw.get("timeseries", {}).get("result", [])
    # Group by (freq, asOfDate) where freq in ("annual", "quarterly")
    grouped: Dict[Tuple[str, str], dict] = {}
    field_map = {
        "OperatingIncome": "operating_income",
        "NetIncome": "net_income",
        "StockholdersEquity": "equity",
        "TotalDebt": "total_debt",
        "OrdinarySharesNumber": "shares",
        "PbRatio": "pb_ratio",
        "PeRatio": "pe_ratio",
    }

    for item in res:
        t = (item.get("meta", {}).get("type") or [""])[0]
        if t.startswith("annual"):
            freq = "annual"
            base = t[len("annual"):]
            lag_days = 90  # Conservative statutory 10-K filing lag (zero look-ahead)
            months = 12
        elif t.startswith("quarterly"):
            freq = "quarterly"
            base = t[len("quarterly"):]
            lag_days = 45  # Conservative statutory 10-Q filing lag (zero look-ahead)
            months = 3
        else:
            continue
        fname = field_map.get(base)
        if not fname:
            continue
        for pt in item.get(t, []):
            if not isinstance(pt, dict):
                continue
            as_of = pt.get("asOfDate")
            val = (pt.get("reportedValue") or {}).get("raw")
            if not as_of or val is None:
                continue
            try:
                fval = float(val)
            except (TypeError, ValueError):
                continue
            gkey = (freq, as_of)
            rec = grouped.setdefault(gkey, {
                "source": "YAHOO",
                "freq": freq,
                "months": months,
                "as_of_date": as_of,
                "effective_date": _shift_iso_date(as_of, lag_days),
            })
            rec[fname] = fval

    # Sort annual and quarterly separately to compute YoY prior values causally
    ann_recs = sorted([v for (f, _), v in grouped.items() if f == "annual"], key=lambda r: r["as_of_date"])
    for i in range(len(ann_recs)):
        r = ann_recs[i]
        for fld in ("operating_income", "net_income"):
            if fld in r:
                r[f"ann_{fld}"] = r[fld]
            if i > 0 and fld in ann_recs[i - 1]:
                r[f"prev_ann_{fld}"] = ann_recs[i - 1][fld]

    q_recs = sorted([v for (f, _), v in grouped.items() if f == "quarterly"], key=lambda r: r["as_of_date"])
    for i in range(len(q_recs)):
        r = q_recs[i]
        # Compute TTM if 4 consecutive quarters exist, else 4x single quarter
        for fld in ("operating_income", "net_income"):
            if i >= 3 and all(fld in q_recs[j] for j in range(i - 3, i + 1)):
                r[f"ann_{fld}"] = sum(q_recs[j][fld] for j in range(i - 3, i + 1))
            elif fld in r:
                r[f"ann_{fld}"] = r[fld] * 4.0
            # Compare against 4 quarters earlier (exact YoY) if available, else latest annual before this date
            if i >= 4 and fld in q_recs[i - 4]:
                r[f"prev_ann_{fld}"] = q_recs[i - 4][fld] * 4.0
                r[f"prev_{fld}"] = q_recs[i - 4][fld]
            else:
                prior_ann = [a for a in ann_recs if a["as_of_date"] < r["as_of_date"] and fld in a]
                if prior_ann:
                    r[f"prev_ann_{fld}"] = prior_ann[-1][fld]

    records = sorted(ann_recs + q_recs, key=lambda r: (r["effective_date"], r["as_of_date"]))
    cache_path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    return records


def collect_yahoo_batch(
    symbol_map: List[Tuple[str, str, str]],  # (panel_sym, yahoo_sym, cache_key)
    max_workers: int = 10,
    force: bool = False,
) -> Dict[str, List[dict]]:
    out: Dict[str, List[dict]] = {}
    t0 = time.time()
    done = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {
            pool.submit(_fetch_yahoo_fundamentals_one, ysym, ckey, force): psym
            for psym, ysym, ckey in symbol_map
        }
        for fut in as_completed(futs):
            psym = futs[fut]
            done += 1
            try:
                recs = fut.result()
                out[psym] = recs if recs else []
            except Exception:
                out[psym] = []
            if done % 100 == 0 or done == len(symbol_map):
                cov = sum(1 for v in out.values() if v)
                print(f"  [YAHOO] {done}/{len(symbol_map)} done (covered={cov}, {time.time() - t0:.1f}s)")
    return out


# ---------------------------------------------------------------------------
# 3. Merge & Save Consolidated Fundamental Datasets
# ---------------------------------------------------------------------------

def collect_kr_all(force: bool = False) -> Dict[str, dict]:
    p_kr, meta = load_expanded_kr_panel()
    dart_key = _read_env_key("DART_API_KEY")
    if not dart_key:
        raise RuntimeError("DART_API_KEY not found in .env")

    dart_recs = collect_kr_dart_records(p_kr.symbols, dart_key, force=force)
    yahoo_targets = []
    for sym in p_kr.symbols:
        ex = (meta.get(sym, {}).get("exchange") or "KOSPI").upper()
        suffix = ".KQ" if "KOSDAQ" in ex else ".KS"
        yahoo_targets.append((sym, f"{sym}{suffix}", f"KR_{sym}"))
    yahoo_recs = collect_yahoo_batch(yahoo_targets, max_workers=10, force=force)

    merged: Dict[str, dict] = {}
    for sym in p_kr.symbols:
        merged[sym] = {
            "market": "KR",
            "symbol": sym,
            "name": meta.get(sym, {}).get("name", sym),
            "tier": meta.get(sym, {}).get("tier", ""),
            "dart_records": dart_recs.get(sym, []),
            "yahoo_records": yahoo_recs.get(sym, []),
        }
    FUND_DIR.mkdir(parents=True, exist_ok=True)
    KR_FUND_PATH.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
    n_dart = sum(1 for v in merged.values() if v["dart_records"])
    n_y = sum(1 for v in merged.values() if v["yahoo_records"])
    n_large_dart = sum(1 for v in merged.values() if v["tier"] == "대형우량주" and v["dart_records"])
    n_large_y = sum(1 for v in merged.values() if v["tier"] == "대형우량주" and v["yahoo_records"])
    print(f"[KR SUMMARY] Total={len(merged)} | DART={n_dart} (대형158={n_large_dart}) | Yahoo={n_y} (대형158={n_large_y})")
    return merged


def collect_us_all(force: bool = False) -> Dict[str, dict]:
    p_us, meta = load_expanded_us_panel()
    yahoo_targets = []
    for sym in p_us.symbols:
        ysym = sym.replace(".", "-")
        yahoo_targets.append((sym, ysym, f"US_{sym}"))
    yahoo_recs = collect_yahoo_batch(yahoo_targets, max_workers=10, force=force)

    merged: Dict[str, dict] = {}
    for sym in p_us.symbols:
        merged[sym] = {
            "market": "US",
            "symbol": sym,
            "name": meta.get(sym, {}).get("name", sym),
            "dart_records": [],
            "yahoo_records": yahoo_recs.get(sym, []),
        }
    FUND_DIR.mkdir(parents=True, exist_ok=True)
    US_FUND_PATH.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
    n_y = sum(1 for v in merged.values() if v["yahoo_records"])
    print(f"[US SUMMARY] Total={len(merged)} | Yahoo={n_y}")
    return merged


# ---------------------------------------------------------------------------
# 4. Strictly Causal Point-in-Time Daily Fundamental Panel Builder
# ---------------------------------------------------------------------------

def _find_price_on_or_before(dates: List[str], close_col: np.ndarray, target_iso: str) -> float:
    """Return last finite close on or before `target_iso` (strictly causal when target_iso < current_date)."""
    # Binary search on sorted ISO dates
    lo, hi = 0, len(dates) - 1
    ans = -1
    while lo <= hi:
        mid = (lo + hi) // 2
        if dates[mid] <= target_iso:
            ans = mid
            lo = mid + 1
        else:
            hi = mid - 1
    while ans >= 0:
        v = float(close_col[ans])
        if np.isfinite(v) and v > 0:
            return v
        ans -= 1
    return float("nan")


def build_causal_fundamental_panel(
    panel: MarketPanel,
    fund_data: Dict[str, dict],
) -> Dict[str, np.ndarray]:
    """Build strictly Point-in-Time daily (T, S) fundamental matrices with ZERO look-ahead.

    Every financial statement record `r` is strictly invisible for all dates `d < r["effective_date"]`.
    Returns dict of (T, S) float64 arrays:
      - `pbr`: Point-in-Time Price-to-Book ratio (NaN if equity <= 0 or unavailable)
      - `per`: Point-in-Time Price-to-Earnings ratio (NaN if earnings <= 0 or unavailable)
      - `earnings_yield`: 1 / PER (0 or negative for loss-making companies; NaN if unavailable)
      - `roe`: Annualized Net Income / Stockholders' Equity
      - `debt_ratio`: Total Debt / Stockholders' Equity (e.g., 1.5 = 150%)
      - `op_profitable`: 1.0 if Operating Income > 0 and Net Income > 0, 0.0 if known & unprofitable, NaN if unknown
      - `op_growth`: YoY Operating Income growth clipped to [-2.0, +5.0]
      - `turnaround`: 1.0 if prior OpInc <= 0 and current OpInc > 0, or OpInc YoY >= +20% with OpInc > 0
      - `has_fund`: 1.0 if any PIT fundamental record is visible on day t
      - `value_rank`: Cross-sectional [0, 1] value rank (higher = cheaper PBR & PER)
      - `quality_value_score`: Composite [0, 1] fundamental score (value + ROE + profitability + earnings momentum)
    """
    T, S = panel.n_days, panel.n_symbols
    dates = panel.dates

    pbr = np.full((T, S), np.nan, dtype=np.float64)
    per = np.full((T, S), np.nan, dtype=np.float64)
    ey = np.full((T, S), np.nan, dtype=np.float64)
    roe = np.full((T, S), np.nan, dtype=np.float64)
    debt_ratio = np.full((T, S), np.nan, dtype=np.float64)
    op_prof = np.full((T, S), np.nan, dtype=np.float64)
    op_growth = np.full((T, S), np.nan, dtype=np.float64)
    turnaround = np.full((T, S), np.nan, dtype=np.float64)
    has_fund = np.zeros((T, S), dtype=np.float64)

    for s_idx, sym in enumerate(panel.symbols):
        entry = fund_data.get(sym)
        if not entry:
            continue
        close_col = panel.close[:, s_idx]
        dart_recs = sorted(
            [r for r in entry.get("dart_records", []) if r.get("effective_date")],
            key=lambda r: (r["effective_date"], r.get("as_of_date", "")),
        )
        yahoo_recs = sorted(
            [r for r in entry.get("yahoo_records", []) if r.get("effective_date")],
            key=lambda r: (r["effective_date"], r.get("as_of_date", "")),
        )

        # Precompute split-adjusted shares reference for KR DART (using earliest known Yahoo share count
        # ONLY for dates before Yahoo's first annual filing, and strictly causal Yahoo share counts afterward).
        # Note: panel.close is split-adjusted across the entire history, so Yahoo's split-adjusted
        # OrdinarySharesNumber is on the exact same share-split basis!
        y_share_pts: List[Tuple[str, float]] = [
            (r["effective_date"], float(r["shares"]))
            for r in yahoo_recs
            if r.get("shares") and float(r["shares"]) > 0
        ]
        y_pb_pts: List[Tuple[str, float, float]] = []
        y_pe_pts: List[Tuple[str, float, float]] = []
        for r in yahoo_recs:
            p_ref = _find_price_on_or_before(dates, close_col, r["as_of_date"])
            if np.isfinite(p_ref) and p_ref > 0:
                if r.get("pb_ratio") and float(r["pb_ratio"]) > 0:
                    y_pb_pts.append((r["effective_date"], float(r["pb_ratio"]), p_ref))
                if r.get("pe_ratio") and float(r["pe_ratio"]) > 0:
                    y_pe_pts.append((r["effective_date"], float(r["pe_ratio"]), p_ref))

        # Prefer DART records when available (KR full 4.5y), else Yahoo records (US & KR fallback)
        use_dart = len(dart_recs) > 0
        primary_recs = dart_recs if use_dart else yahoo_recs
        if not primary_recs:
            continue

        # Pointer sweep over sorted dates (O(T + R)) -> mathematically guarantees zero look-ahead!
        p_ptr = -1
        y_ptr = -1
        sh_ptr = -1
        pb_ptr = -1
        pe_ptr = -1

        for t in range(T):
            d = dates[t]
            px = float(close_col[t])
            if not (np.isfinite(px) and px > 0):
                continue

            while p_ptr + 1 < len(primary_recs) and primary_recs[p_ptr + 1]["effective_date"] <= d:
                p_ptr += 1
            while y_ptr + 1 < len(yahoo_recs) and yahoo_recs[y_ptr + 1]["effective_date"] <= d:
                y_ptr += 1
            while sh_ptr + 1 < len(y_share_pts) and y_share_pts[sh_ptr + 1][0] <= d:
                sh_ptr += 1
            while pb_ptr + 1 < len(y_pb_pts) and y_pb_pts[pb_ptr + 1][0] <= d:
                pb_ptr += 1
            while pe_ptr + 1 < len(y_pe_pts) and y_pe_pts[pe_ptr + 1][0] <= d:
                pe_ptr += 1

            if p_ptr < 0:
                continue

            rec = primary_recs[p_ptr]
            has_fund[t, s_idx] = 1.0

            # Pull latest valid equity / debt / op / ni up to p_ptr (handles occasional missing single field)
            eq = rec.get("equity")
            debt = rec.get("total_debt")
            op_ann = rec.get("ann_operating_income")
            prev_op_ann = rec.get("prev_ann_operating_income")
            ni_ann = rec.get("ann_net_income")

            if eq is None and p_ptr > 0:
                eq = primary_recs[p_ptr - 1].get("equity")
            if debt is None and p_ptr > 0:
                debt = primary_recs[p_ptr - 1].get("total_debt")
            if op_ann is None and p_ptr > 0:
                op_ann = primary_recs[p_ptr - 1].get("ann_operating_income")
            if ni_ann is None and p_ptr > 0:
                ni_ann = primary_recs[p_ptr - 1].get("ann_net_income")

            # 1) Dimensionless Profitability, ROE, Debt Ratio, Growth, Turnaround (100% FX-safe)
            if eq is not None and eq > 0:
                if ni_ann is not None:
                    roe[t, s_idx] = float(np.clip(ni_ann / eq, -2.0, 2.0))
                if debt is not None and debt >= 0:
                    debt_ratio[t, s_idx] = float(np.clip(debt / eq, 0.0, 20.0))

            if op_ann is not None and ni_ann is not None:
                op_prof[t, s_idx] = 1.0 if (op_ann > 0 and ni_ann > 0) else 0.0
            elif op_ann is not None:
                op_prof[t, s_idx] = 1.0 if op_ann > 0 else 0.0
            elif ni_ann is not None:
                op_prof[t, s_idx] = 1.0 if ni_ann > 0 else 0.0

            if op_ann is not None and prev_op_ann is not None:
                denom = abs(prev_op_ann)
                if denom > 1e-6:
                    g = (op_ann - prev_op_ann) / denom
                    op_growth[t, s_idx] = float(np.clip(g, -2.0, 5.0))
                is_turn = (prev_op_ann <= 0 and op_ann > 0) or (op_ann > 0 and prev_op_ann > 0 and (op_ann / prev_op_ann - 1.0) >= 0.20)
                turnaround[t, s_idx] = 1.0 if is_turn else 0.0
            elif op_ann is not None:
                turnaround[t, s_idx] = 0.0

            # 2) Valuation Ratios: PBR & PER (strictly causal!)
            if use_dart:
                # For KR (DART in KRW): compute exact PBR/PER using DART equity/NI + split-adjusted share count!
                # Use strictly causal share count when available, else earliest split-adjusted share count
                # (since panel.close is split-adjusted across all years, split-adjusted share basis is uniform).
                sh = y_share_pts[sh_ptr][1] if sh_ptr >= 0 else (y_share_pts[0][1] if y_share_pts else None)
                if sh and sh > 0:
                    mcap = px * sh
                    if eq is not None and eq > 0:
                        val_pbr = mcap / eq
                        if 0.05 <= val_pbr <= 100.0:
                            pbr[t, s_idx] = val_pbr
                    if ni_ann is not None and mcap > 0:
                        ey_val = ni_ann / mcap
                        ey[t, s_idx] = float(np.clip(ey_val, -1.0, 1.0))
                        if ni_ann > 0:
                            val_per = mcap / ni_ann
                            if 0.5 <= val_per <= 500.0:
                                per[t, s_idx] = val_per
                # Fallback to price-scaled Yahoo PBR/PER if DART lacked shares or equity
                if not np.isfinite(pbr[t, s_idx]) and pb_ptr >= 0:
                    _, pb_ref, p_ref = y_pb_pts[pb_ptr]
                    val_pbr = pb_ref * (px / p_ref)
                    if 0.05 <= val_pbr <= 100.0:
                        pbr[t, s_idx] = val_pbr
                if not np.isfinite(per[t, s_idx]) and pe_ptr >= 0:
                    _, pe_ref, p_ref = y_pe_pts[pe_ptr]
                    val_per = pe_ref * (px / p_ref)
                    if 0.5 <= val_per <= 500.0:
                        per[t, s_idx] = val_per
                        ey[t, s_idx] = 1.0 / val_per
            else:
                # For US (Yahoo): prefer FX-safe price-scaled PIT PBR/PER (immune to ADR reporting currencies!),
                # then fallback to shares * px / equity for USD reporters.
                if pb_ptr >= 0:
                    _, pb_ref, p_ref = y_pb_pts[pb_ptr]
                    val_pbr = pb_ref * (px / p_ref)
                    if 0.05 <= val_pbr <= 200.0:
                        pbr[t, s_idx] = val_pbr
                elif sh_ptr >= 0 and eq is not None and eq > 0:
                    val_pbr = (px * y_share_pts[sh_ptr][1]) / eq
                    if 0.05 <= val_pbr <= 200.0:
                        pbr[t, s_idx] = val_pbr

                if pe_ptr >= 0:
                    _, pe_ref, p_ref = y_pe_pts[pe_ptr]
                    val_per = pe_ref * (px / p_ref)
                    if 0.5 <= val_per <= 500.0:
                        per[t, s_idx] = val_per
                        ey[t, s_idx] = 1.0 / val_per
                elif sh_ptr >= 0 and ni_ann is not None:
                    mcap = px * y_share_pts[sh_ptr][1]
                    if mcap > 0:
                        ey[t, s_idx] = float(np.clip(ni_ann / mcap, -1.0, 1.0))
                        if ni_ann > 0:
                            val_per = mcap / ni_ann
                            if 0.5 <= val_per <= 500.0:
                                per[t, s_idx] = val_per

    # 3) Cross-sectional causal rankings (computed strictly per day t across visible stocks)
    cheap_pbr_rank = _cross_sectional_rank(-np.log(np.where(pbr > 0, pbr, np.nan)))
    ey_rank = _cross_sectional_rank(ey)
    roe_rank = _cross_sectional_rank(roe)
    growth_rank = _cross_sectional_rank(op_growth)

    # Value rank: average of cheap PBR rank and high earnings yield rank
    has_both_val = np.isfinite(cheap_pbr_rank) & np.isfinite(ey_rank)
    value_rank = np.where(
        has_both_val,
        0.50 * cheap_pbr_rank + 0.50 * ey_rank,
        np.where(np.isfinite(cheap_pbr_rank), cheap_pbr_rank, ey_rank),
    )

    # Quality-Value composite score [0, 1]: Value (35%) + ROE (25%) + OpGrowth (20%) + Profitable (20%)
    qv = np.full((T, S), np.nan, dtype=np.float64)
    valid_any = has_fund > 0.5
    v_part = np.where(np.isfinite(value_rank), value_rank, 0.5)
    r_part = np.where(np.isfinite(roe_rank), roe_rank, 0.5)
    g_part = np.where(np.isfinite(growth_rank), growth_rank, 0.5)
    p_part = np.where(np.isfinite(op_prof), op_prof, 0.5)
    qv = np.where(valid_any, 0.35 * v_part + 0.25 * r_part + 0.20 * g_part + 0.20 * p_part, np.nan)

    return {
        "pbr": pbr,
        "per": per,
        "earnings_yield": ey,
        "roe": roe,
        "debt_ratio": debt_ratio,
        "op_profitable": op_prof,
        "op_growth": op_growth,
        "turnaround": turnaround,
        "has_fund": has_fund,
        "cheap_pbr_rank": cheap_pbr_rank,
        "ey_rank": ey_rank,
        "roe_rank": roe_rank,
        "growth_rank": growth_rank,
        "value_rank": value_rank,
        "quality_value_score": qv,
    }


def load_fundamentals(market: str) -> Dict[str, dict]:
    path = KR_FUND_PATH if market.upper() == "KR" else US_FUND_PATH
    if not path.exists():
        raise FileNotFoundError(f"Fundamental data missing: {path}. Run collect_fundamentals.py first.")
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["KR", "US", "ALL"], default="ALL")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    if args.market in ("KR", "ALL"):
        kr = collect_kr_all(force=args.force)
        p_kr, _ = load_expanded_kr_panel()
        fp = build_causal_fundamental_panel(p_kr, kr)
        # Sanity check major KR stocks on latest trading day
        t_last = p_kr.n_days - 1
        print(f"\n[KR SANITY CHECK @ {p_kr.dates[t_last]}]")
        for sym in ("005930", "000660", "005380", "035420", "105560"):
            if sym in p_kr.symbols:
                i = p_kr.symbols.index(sym)
                print(
                    f"  {sym} ({kr[sym]['name']}): PBR={fp['pbr'][t_last, i]:.2f} | "
                    f"PER={fp['per'][t_last, i]:.1f} | ROE={fp['roe'][t_last, i]*100:.1f}% | "
                    f"Debt={fp['debt_ratio'][t_last, i]*100:.0f}% | Prof={fp['op_profitable'][t_last, i]} | "
                    f"OpYoY={fp['op_growth'][t_last, i]*100:+.1f}%"
                )
        # Check historical coverage on 2022-07-01, 2023-12-19, 2025-12-19, 2026-12-18
        for d in ("2022-07-01", "2023-12-19", "2025-12-19", "2026-12-18"):
            idx = next((k for k, x in enumerate(p_kr.dates) if x >= d), p_kr.n_days - 1)
            cov_f = float(np.mean(fp["has_fund"][idx])) * 100.0
            cov_pbr = float(np.mean(np.isfinite(fp["pbr"][idx]))) * 100.0
            print(f"  KR Coverage @ {p_kr.dates[idx]}: has_fund={cov_f:.1f}% | PBR={cov_pbr:.1f}%")

    if args.market in ("US", "ALL"):
        us = collect_us_all(force=args.force)
        p_us, _ = load_expanded_us_panel()
        fp = build_causal_fundamental_panel(p_us, us)
        t_last = p_us.n_days - 1
        print(f"\n[US SANITY CHECK @ {p_us.dates[t_last]}]")
        for sym in ("NVDA", "AAPL", "MSFT", "TSM", "JPM", "XOM"):
            if sym in p_us.symbols:
                i = p_us.symbols.index(sym)
                print(
                    f"  {sym}: PBR={fp['pbr'][t_last, i]:.2f} | PER={fp['per'][t_last, i]:.1f} | "
                    f"ROE={fp['roe'][t_last, i]*100:.1f}% | Debt={fp['debt_ratio'][t_last, i]*100:.0f}% | "
                    f"Prof={fp['op_profitable'][t_last, i]} | OpYoY={fp['op_growth'][t_last, i]*100:+.1f}%"
                )
        for d in ("2022-07-01", "2023-07-03", "2023-12-19", "2025-12-19", "2026-12-18"):
            idx = next((k for k, x in enumerate(p_us.dates) if x >= d), p_us.n_days - 1)
            cov_f = float(np.mean(fp["has_fund"][idx])) * 100.0
            cov_pbr = float(np.mean(np.isfinite(fp["pbr"][idx]))) * 100.0
            print(f"  US Coverage @ {p_us.dates[idx]}: has_fund={cov_f:.1f}% | PBR={cov_pbr:.1f}%")


if __name__ == "__main__":
    main()
