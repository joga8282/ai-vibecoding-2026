"""Wide-Universe (~970 KR + ~650 US) 6-Year Daily OHLCV & Point-in-Time Fundamental Collector / Loader.

Expands the research test pool dramatically while reusing all existing caches (543 KR & 284 US):
  - KR Wide (`universe-kr-wide`): All complete KOSPI/KOSDAQ stocks in `2026-12-18.csv` with
    20d avg daily trading value >= 500M KRW (5억 원/일) -> ~970 symbols across 4 liquidity tiers:
      1) 대형우량주 (>= 300억/일)
      2) 중형주 (100~300억/일)
      3) 중소형주 (30~100억/일)
      4) 소형활성주 (5~30억/일)
    Every new symbol is cross-checked against 2026-12-18 CSV `last_close` (within +-5%) and paired
    with OpenDART 2021~2026 quarterly/annual filings (exact `rcept_no` + 1d) + Yahoo shares/PBR/PER.
  - US Wide (`universe-us-wide`): Full S&P 500 constituents (fetched from public constituents CSV)
    + all existing 284 US symbols + ~100 curated S&P 400 MidCap / Value / Cyclical / Biotech leaders
    -> ~650+ liquid US equities, paired with Yahoo PIT fundamentals (+90d annual / +45d quarterly).

Storage (completely isolated from existing operational data & champion PAPER):
  - `.ai-observer/studies/jev-swing/universe-kr-wide/panel_kr_wide.npz`
  - `.ai-observer/studies/jev-swing/universe-us-wide/panel_us_wide.npz`
  - `.ai-observer/studies/jev-swing/fundamentals/kr_wide_fundamentals.json`
  - `.ai-observer/studies/jev-swing/fundamentals/us_wide_fundamentals.json`

Safety:
  - Strictly offline research / PAPER ONLY. Never prints `.env` secrets or edits `app/`, `data/`, `.env`.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from collect_fundamentals import (  # noqa: E402
    FUND_DIR,
    _read_env_key,
    collect_kr_dart_records,
    collect_yahoo_batch,
    load_fundamentals,
)
from data import MarketPanel  # noqa: E402
from expand_kr_universe import (  # noqa: E402
    CSV_SNAPSHOT,
    RAW_CACHE_DIR as KR_EXT_CACHE,
    load_expanded_kr_panel,
    parse_yahoo_history,
)
from expand_us_universe import (  # noqa: E402
    RAW_CACHE_DIR as US_EXT_CACHE,
    load_expanded_us_panel,
    parse_us_yahoo_history,
)

WIDE_KR_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "universe-kr-wide"
WIDE_US_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "universe-us-wide"
KR_WIDE_NPZ = WIDE_KR_DIR / "panel_kr_wide.npz"
US_WIDE_NPZ = WIDE_US_DIR / "panel_us_wide.npz"
KR_WIDE_META = WIDE_KR_DIR / "meta.json"
US_WIDE_META = WIDE_US_DIR / "meta.json"
KR_WIDE_FUND = FUND_DIR / "kr_wide_fundamentals.json"
US_WIDE_FUND = FUND_DIR / "us_wide_fundamentals.json"

# Additional liquid S&P 400 MidCap / Value / Industrial / Financial / Consumer / Healthcare stocks
EXTRA_MIDCAP_US: List[str] = [
    "ACM", "AFG", "AGCO", "ALLY", "AM", "AMED", "AMKR", "AN", "AR", "ARW",
    "ASGN", "ASH", "ATI", "ATR", "AVT", "AYI", "BC", "BCO", "BERY", "BHF",
    "BJ", "BKH", "BRKR", "BURL", "BWXT", "BYD", "CACI", "CAR", "CASY", "CATY",
    "CBSH", "CCK", "CDAY", "CFR", "CG", "CGNX", "CHDN", "CHE", "CHH", "CHRD",
    "CHX", "CIEN", "CLF", "CLH", "CMC", "CNM", "CNO", "CNX", "COHR", "COKE",
    "COLB", "COLM", "CR", "CRI", "CRUS", "CSL", "CVLT", "CW", "CWEN", "CXT",
    "DAR", "DCI", "DKS", "DLB", "DT", "DTM", "DUK", "EEFT", "EGP", "EHC",
    "ELF", "EME", "ENLC", "ENS", "ENSG", "ENTG", "EQH", "ESAB", "ESI", "EVR",
    "EWBC", "EXEL", "EXLS", "EXP", "EXPO", "FAF", "FBIN", "FCFS", "FCN", "FHN",
    "FIVE", "FIX", "FLEX", "FLR", "FLS", "FNB", "FND", "FNV", "FOUR", "FR",
    "FTI", "G", "GATX", "GBCI", "GEF", "GGG", "GHC", "GME", "GMED", "GNTX",
    "GO", "GTLS", "GXO", "H", "HAE", "HALO", "HELE", "HLI", "HLNE", "HOG",
    "HQY", "HRB", "HXL", "IBKR", "IBOC", "IDA", "INGR", "IPGP", "IRDM", "ITT",
    "JAZZ", "JBL", "JEF", "JHG", "JLL", "KBH", "KBR", "KEX", "KMPR", "KNF",
    "KNSL", "KNX", "KRC", "LANC", "LAD", "LBRDK", "LEA", "LECO", "LFUS", "LII",
    "LITE", "LNW", "LOPE", "LPX", "LSCC", "LSTR", "MAN", "MANH", "MASI", "MAT",
    "MEDP", "MIDD", "MKSI", "MLI", "MMS", "MOD", "MORN", "MP", "MSA", "MSM",
    "MTDR", "MTG", "MTH", "MTN", "MTSI", "MTZ", "MUSA", "NBIX", "NEU", "NFG",
    "NJR", "NLY", "NNN", "NOV", "NOVT", "NSIT", "NSP", "NTNX", "NVST", "NVT",
    "NWL", "NXST", "NYT", "OC", "OGE", "OGS", "OHI", "OLED", "OLLI", "OLN",
    "OMF", "ONTO", "OPCH", "ORI", "OSK", "OVV", "OZK", "PAG", "PB", "PBF",
    "PCOR", "PCTY", "PEGA", "PEN", "PFGC", "PII", "PINC", "PNFP", "PNM", "POR",
    "POST", "POWI", "PR", "PRI", "PRGO", "PSN", "PVH", "QLYS", "R", "RBA",
    "RBC", "RDN", "REXR", "RGA", "RGEN", "RH", "RLI", "RMBS", "RNR", "ROIV",
    "RPM", "RRC", "RRX", "RS", "SAIA", "SAIC", "SAM", "SATS", "SBRA", "SCI",
    "SEIC", "SF", "SFM", "SGI", "SHC", "SIGI", "SITE", "SKX", "SLAB", "SLGN",
    "SLM", "SM", "SMG", "SNV", "SNX", "SON", "SPXC", "SR", "SSD", "ST",
    "STAG", "STEP", "STVN", "SWX", "SYNA", "SYNH", "TDC", "TEX", "TFX", "THG",
    "THO", "TKR", "TMHC", "TNL", "TOL", "TOST", "TPH", "TREX", "TRNO", "TTC",
    "TTEK", "TXNM", "TXRH", "UAA", "UBSI", "UFPI", "UGI", "UHAL", "UMBF", "UNM",
    "USFD", "UTHR", "VAC", "VAL", "VC", "VFC", "VLY", "VMI", "VNO", "VNOM",
    "VNT", "VOYA", "VSH", "VVV", "WAFD", "WAL", "WBS", "WCC", "WEN", "WEX",
    "WFG", "WH", "WHR", "WING", "WK", "WLK", "WMS", "WOR", "WPC", "WSC",
    "WSM", "WSO", "WTFC", "WTRG", "WTS", "WWD", "X", "XPO", "YETI", "ZION",
]


def classify_kr_wide_tier(dvol20_krw: float) -> str:
    if dvol20_krw >= 30_000_000_000:
        return "대형우량주"
    if dvol20_krw >= 10_000_000_000:
        return "중형주"
    if dvol20_krw >= 3_000_000_000:
        return "중소형주"
    return "소형활성주"


def _fetch_yahoo_6y_chart(yahoo_sym: str) -> Optional[dict]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_sym}?range=6y&interval=1d&events=div,splits"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=12) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(0.4 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(0.4 * (attempt + 1))
    return None


def _fetch_kr_one(entry: dict, as_of_date: str) -> Tuple[str, Optional[dict]]:
    sym = entry["symbol"]
    KR_EXT_CACHE.mkdir(parents=True, exist_ok=True)
    cache_path = KR_EXT_CACHE / f"{sym}.json"
    if cache_path.exists():
        try:
            d = json.loads(cache_path.read_text(encoding="utf-8"))
            if d.get("bars"):
                return sym, d
        except json.JSONDecodeError:
            pass

    ex = (entry.get("exchange") or "KOSPI").upper()
    suffixes = [".KQ", ".KS"] if "KOSDAQ" in ex else [".KS", ".KQ"]
    ref_close = float(entry["csv_last_close"])
    for suf in suffixes:
        payload = _fetch_yahoo_6y_chart(f"{sym}{suf}")
        if not payload:
            continue
        by_date, _ = parse_yahoo_history(payload, expected_date=as_of_date, expected_close=ref_close)
        if by_date and len(by_date) >= 130:
            rec = {"symbol": sym, "yahoo_symbol": f"{sym}{suf}", "bars": by_date}
            cache_path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            return sym, rec
    return sym, None


def _fetch_us_one(sym: str, as_of_date: str) -> Tuple[str, Optional[dict]]:
    US_EXT_CACHE.mkdir(parents=True, exist_ok=True)
    cache_path = US_EXT_CACHE / f"{sym}.json"
    if cache_path.exists():
        try:
            d = json.loads(cache_path.read_text(encoding="utf-8"))
            if d.get("bars"):
                return sym, d
        except json.JSONDecodeError:
            pass

    ysym = sym.replace(".", "-")
    payload = _fetch_yahoo_6y_chart(ysym)
    if not payload:
        return sym, None
    by_date, _ = parse_us_yahoo_history(payload, as_of_date)
    if by_date and len(by_date) >= 250:
        rec = {"symbol": sym, "yahoo_symbol": ysym, "bars": by_date}
        cache_path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        return sym, rec
    return sym, None


def _fetch_sp500_constituents() -> Dict[str, str]:
    """Fetch official S&P 500 ticker -> company name mapping from public datasets CSV."""
    urls = [
        "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv",
    ]
    out: Dict[str, str] = {}
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                text = r.read().decode("utf-8-sig")
            for row in csv.DictReader(io.StringIO(text)):
                sym = (row.get("Symbol") or "").strip().upper()
                nm = (row.get("Security") or sym).strip()
                if sym and re.fullmatch(r"[A-Z0-9.\-]{1,6}", sym):
                    out[sym] = nm
            if len(out) >= 400:
                print(f"[US LIST] Loaded {len(out)} S&P 500 tickers from public CSV.")
                return out
        except Exception as exc:
            print(f"[US LIST] S&P 500 CSV fetch warn: {exc}")
    return out


def build_kr_wide(min_dvol_krw: float = 500_000_000.0) -> Tuple[MarketPanel, Dict[str, dict]]:
    """Build ~970 KR wide panel + aligned Point-in-Time fundamentals."""
    p543, meta543 = load_expanded_kr_panel()
    as_of_date = p543.dates[-1]
    existing_set = set(p543.symbols)

    new_entries: List[dict] = []
    with CSV_SNAPSHOT.open(encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            sym = (r.get("symbol") or "").strip()
            if not sym or sym in existing_set or r.get("state") != "complete" or not r.get("chart"):
                continue
            arr = json.loads(r["chart"])
            if len(arr) < 20:
                continue
            cl = np.array([x[0] for x in arr[-20:]], dtype=float)
            vo = np.array([x[4] for x in arr[-20:]], dtype=float)
            dv = float(np.mean(cl * vo))
            if dv >= min_dvol_krw:
                new_entries.append({
                    "symbol": sym,
                    "name": (r.get("name") or sym).strip(),
                    "exchange": (r.get("market") or "KOSPI").strip().upper(),
                    "dvol20_krw": round(dv, 0),
                    "tier": classify_kr_wide_tier(dv),
                    "csv_last_close": float(r["last_close"]) if r.get("last_close") else float(cl[-1]),
                    "in_base108": False,
                    "in_ext543": False,
                })

    print(f"[KR WIDE] Existing={len(p543.symbols)} | New candidates (>=5억/일)={len(new_entries)}")
    fetched: Dict[str, dict] = {}
    t0 = time.time()
    done = 0
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = {pool.submit(_fetch_kr_one, e, as_of_date): e for e in new_entries}
        for fut in as_completed(futs):
            e = futs[fut]
            done += 1
            sym, parsed = fut.result()
            if parsed:
                fetched[sym] = (e, parsed)
            if done % 100 == 0 or done == len(new_entries):
                print(f"  [KR WIDE OHLCV] {done}/{len(new_entries)} done (ok={len(fetched)}, {time.time()-t0:.1f}s)")

    # Assemble dense panel on exact p543 calendar
    date_to_idx = {d: i for i, d in enumerate(p543.dates)}
    new_syms = sorted(fetched.keys())
    T = p543.n_days
    S_old = p543.n_symbols
    S_new = len(new_syms)
    S_tot = S_old + S_new

    op = np.full((T, S_tot), np.nan, dtype=np.float64)
    hi = np.full((T, S_tot), np.nan, dtype=np.float64)
    lo = np.full((T, S_tot), np.nan, dtype=np.float64)
    cl = np.full((T, S_tot), np.nan, dtype=np.float64)
    vo = np.full((T, S_tot), np.nan, dtype=np.float64)

    op[:, :S_old] = p543.open
    hi[:, :S_old] = p543.high
    lo[:, :S_old] = p543.low
    cl[:, :S_old] = p543.close
    vo[:, :S_old] = p543.volume

    wide_meta: Dict[str, dict] = {}
    for sym in p543.symbols:
        m = dict(meta543[sym])
        m["in_ext543"] = True
        wide_meta[sym] = m

    for j, sym in enumerate(new_syms):
        e, parsed = fetched[sym]
        col = S_old + j
        wide_meta[sym] = e
        for d_str, vals in parsed["bars"].items():
            idx = date_to_idx.get(d_str)
            if idx is not None:
                op[idx, col] = vals[0]
                hi[idx, col] = vals[1]
                lo[idx, col] = vals[2]
                cl[idx, col] = vals[3]
                vo[idx, col] = vals[4]

    all_syms = list(p543.symbols) + new_syms
    all_names = [wide_meta[s]["name"] for s in all_syms]

    WIDE_KR_DIR.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        KR_WIDE_NPZ,
        dates=np.array(p543.dates),
        symbols=np.array(all_syms),
        names=np.array(all_names),
        open=op,
        high=hi,
        low=lo,
        close=cl,
        volume=vo,
        bench_open=p543.bench_open,
        bench_high=p543.bench_high,
        bench_low=p543.bench_low,
        bench_close=p543.bench_close,
        bench_volume=p543.bench_volume,
    )
    KR_WIDE_META.write_text(json.dumps(wide_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[KR WIDE PANEL] Saved {T} days x {S_tot} symbols -> {KR_WIDE_NPZ}")

    # Collect fundamentals ONLY for new symbols and merge with existing 543!
    old_fund = load_fundamentals("KR")
    dart_key = _read_env_key("DART_API_KEY")
    # Fetch DART incrementally for new_syms only!
    new_dart = _collect_kr_dart_subset(new_syms, dart_key)
    yahoo_targets = []
    for sym in new_syms:
        ex = (wide_meta[sym].get("exchange") or "KOSPI").upper()
        suf = ".KQ" if "KOSDAQ" in ex else ".KS"
        yahoo_targets.append((sym, f"{sym}{suf}", f"KR_{sym}"))
    new_yahoo = collect_yahoo_batch(yahoo_targets, max_workers=12, force=False)

    merged_fund: Dict[str, dict] = dict(old_fund)
    for sym in new_syms:
        merged_fund[sym] = {
            "market": "KR",
            "symbol": sym,
            "name": wide_meta[sym]["name"],
            "tier": wide_meta[sym]["tier"],
            "dart_records": new_dart.get(sym, []),
            "yahoo_records": new_yahoo.get(sym, []),
        }
    KR_WIDE_FUND.write_text(json.dumps(merged_fund, ensure_ascii=False), encoding="utf-8")
    n_d = sum(1 for s in all_syms if merged_fund.get(s, {}).get("dart_records"))
    n_y = sum(1 for s in all_syms if merged_fund.get(s, {}).get("yahoo_records"))
    print(f"[KR WIDE FUND] Total={S_tot} | DART={n_d} | Yahoo={n_y} -> {KR_WIDE_FUND}")
    return load_wide_kr_panel()


def _collect_kr_dart_subset(new_syms: List[str], dart_key: str) -> Dict[str, List[dict]]:
    """Incrementally collect OpenDART 2021~2026 filings for newly added KR symbols (cached)."""
    cache_p = FUND_DIR / "kr_dart_wide_extra.json"
    if cache_p.exists():
        cached = json.loads(cache_p.read_text(encoding="utf-8"))
        if len(cached) >= int(len(new_syms) * 0.85):
            return cached
    if not new_syms or not dart_key:
        return {}
    # Reuse collect_fundamentals' internal batch fetcher cleanly
    from collect_fundamentals import (  # noqa: E402
        DART_REPORTS,
        _dart_fetch_batch,
        _match_dart_account,
        _parse_int_amount,
        _shift_iso_date,
        fetch_dart_corp_codes,
    )

    corp_map = fetch_dart_corp_codes(dart_key)
    corp_to_sym: Dict[str, str] = {}
    target_corps: List[str] = []
    for sym in new_syms:
        c = corp_map.get(sym)
        if c:
            corp_to_sym[c] = sym
            target_corps.append(c)

    print(f"[DART EXTRA] Mapped {len(target_corps)}/{len(new_syms)} new KR symbols.")
    bucket: Dict[Tuple[str, int, str], Dict[str, dict]] = {}
    batches = [target_corps[i:i + 80] for i in range(0, len(target_corps), 80)]
    years = (2021, 2022, 2023, 2024, 2025, 2026)
    done_calls = 0
    total_calls = len(batches) * len(years) * len(DART_REPORTS)
    for year in years:
        for reprt_code, months, qlabel in DART_REPORTS:
            if year == 2026 and reprt_code == "11011":
                done_calls += len(batches)
                continue
            for batch in batches:
                rows = _dart_fetch_batch(dart_key, batch, year, reprt_code)
                done_calls += 1
                for row in rows:
                    sym = corp_to_sym.get(row.get("corp_code"))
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
                    rec = bucket.setdefault((sym, year, reprt_code), {}).setdefault(fs_div, {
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
                    if cur_v is not None and key not in rec:
                        rec[key] = cur_v
                    if prev_v is not None and f"prev_{key}" not in rec:
                        rec[f"prev_{key}"] = prev_v
                time.sleep(0.04)
        print(f"  [DART EXTRA] Year {year} done ({done_calls}/{total_calls} calls)")

    out: Dict[str, List[dict]] = {s: [] for s in new_syms}
    for (sym, year, reprt_code), fs_map in bucket.items():
        rec = fs_map.get("CFS") or fs_map.get("OFS")
        if not rec:
            continue
        months = int(rec["months"])
        for fld in ("revenue", "operating_income", "net_income"):
            if fld in rec and rec[fld] is not None:
                mult = 4.0 if rec.get(f"{fld}_is_quarter_only") else (12.0 / months)
                rec[f"ann_{fld}"] = rec[fld] * mult
            if f"prev_{fld}" in rec and rec[f"prev_{fld}"] is not None:
                mult = 4.0 if rec.get(f"{fld}_is_quarter_only") else (12.0 / months)
                rec[f"prev_ann_{fld}"] = rec[f"prev_{fld}"] * mult
        out[sym].append(rec)
    for sym in out:
        out[sym].sort(key=lambda r: (r["effective_date"], r["as_of_date"]))
    cache_p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def build_us_wide() -> Tuple[MarketPanel, Dict[str, dict]]:
    """Build ~650+ US wide panel (S&P 500 + existing 284 + S&P 400 MidCap) + PIT fundamentals."""
    p284, meta284 = load_expanded_us_panel()
    as_of_date = p284.dates[-1]
    existing_set = set(p284.symbols)

    sp500 = _fetch_sp500_constituents()
    cand_map: Dict[str, dict] = {}
    for sym, nm in sp500.items():
        if sym not in existing_set:
            cand_map[sym] = {"symbol": sym, "name": nm, "group": "SP500_추가", "in_base107": False, "in_ext284": False}
    for sym in EXTRA_MIDCAP_US:
        if sym not in existing_set and sym not in cand_map:
            cand_map[sym] = {"symbol": sym, "name": sym, "group": "SP400_중형추가", "in_base107": False, "in_ext284": False}

    new_list = sorted(cand_map.keys())
    print(f"[US WIDE] Existing={len(p284.symbols)} | New candidates={len(new_list)}")
    fetched: Dict[str, dict] = {}
    t0 = time.time()
    done = 0
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = {pool.submit(_fetch_us_one, s, as_of_date): s for s in new_list}
        for fut in as_completed(futs):
            done += 1
            sym, parsed = fut.result()
            if parsed:
                fetched[sym] = parsed
            if done % 100 == 0 or done == len(new_list):
                print(f"  [US WIDE OHLCV] {done}/{len(new_list)} done (ok={len(fetched)}, {time.time()-t0:.1f}s)")

    date_to_idx = {d: i for i, d in enumerate(p284.dates)}
    new_syms = sorted(fetched.keys())
    T = p284.n_days
    S_old = p284.n_symbols
    S_new = len(new_syms)
    S_tot = S_old + S_new

    op = np.full((T, S_tot), np.nan, dtype=np.float64)
    hi = np.full((T, S_tot), np.nan, dtype=np.float64)
    lo = np.full((T, S_tot), np.nan, dtype=np.float64)
    cl = np.full((T, S_tot), np.nan, dtype=np.float64)
    vo = np.full((T, S_tot), np.nan, dtype=np.float64)

    op[:, :S_old] = p284.open
    hi[:, :S_old] = p284.high
    lo[:, :S_old] = p284.low
    cl[:, :S_old] = p284.close
    vo[:, :S_old] = p284.volume

    wide_meta: Dict[str, dict] = {}
    for sym in p284.symbols:
        m = dict(meta284[sym])
        m["in_ext284"] = True
        wide_meta[sym] = m

    for j, sym in enumerate(new_syms):
        col = S_old + j
        wide_meta[sym] = cand_map[sym]
        for d_str, vals in fetched[sym]["bars"].items():
            idx = date_to_idx.get(d_str)
            if idx is not None:
                op[idx, col] = vals[0]
                hi[idx, col] = vals[1]
                lo[idx, col] = vals[2]
                cl[idx, col] = vals[3]
                vo[idx, col] = vals[4]

    all_syms = list(p284.symbols) + new_syms
    all_names = [wide_meta[s].get("name", s) for s in all_syms]

    WIDE_US_DIR.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        US_WIDE_NPZ,
        dates=np.array(p284.dates),
        symbols=np.array(all_syms),
        names=np.array(all_names),
        open=op,
        high=hi,
        low=lo,
        close=cl,
        volume=vo,
        bench_open=p284.bench_open,
        bench_high=p284.bench_high,
        bench_low=p284.bench_low,
        bench_close=p284.bench_close,
        bench_volume=p284.bench_volume,
    )
    US_WIDE_META.write_text(json.dumps(wide_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[US WIDE PANEL] Saved {T} days x {S_tot} symbols -> {US_WIDE_NPZ}")

    old_fund = load_fundamentals("US")
    yahoo_targets = [(sym, sym.replace(".", "-"), f"US_{sym}") for sym in new_syms]
    new_yahoo = collect_yahoo_batch(yahoo_targets, max_workers=12, force=False)
    merged_fund: Dict[str, dict] = dict(old_fund)
    for sym in new_syms:
        merged_fund[sym] = {
            "market": "US",
            "symbol": sym,
            "name": wide_meta[sym]["name"],
            "dart_records": [],
            "yahoo_records": new_yahoo.get(sym, []),
        }
    US_WIDE_FUND.write_text(json.dumps(merged_fund, ensure_ascii=False), encoding="utf-8")
    n_y = sum(1 for s in all_syms if merged_fund.get(s, {}).get("yahoo_records"))
    print(f"[US WIDE FUND] Total={S_tot} | Yahoo={n_y} -> {US_WIDE_FUND}")
    return load_wide_us_panel()


def _load_wide_npz(npz_path: Path, meta_path: Path, market: str, bench_sym: str) -> Tuple[MarketPanel, Dict[str, dict]]:
    z = np.load(npz_path, allow_pickle=False)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    syms = [str(x) for x in z["symbols"]]
    seen_key = "in_base108" if market == "KR" else "in_base107"
    seen_mask = np.array([bool(meta.get(s, {}).get(seen_key, False)) for s in syms], dtype=bool)
    panel = MarketPanel(
        market=market,
        dates=[str(x) for x in z["dates"]],
        symbols=syms,
        seen_mask=seen_mask,
        open_=z["open"],
        high=z["high"],
        low=z["low"],
        close=z["close"],
        volume=z["volume"],
        bench_open=z["bench_open"],
        bench_high=z["bench_high"],
        bench_low=z["bench_low"],
        bench_close=z["bench_close"],
        bench_volume=z["bench_volume"],
    )
    return panel, meta


def load_wide_kr_panel() -> Tuple[MarketPanel, Dict[str, dict]]:
    return _load_wide_npz(KR_WIDE_NPZ, KR_WIDE_META, "KR", "KOSPI0")


def load_wide_us_panel() -> Tuple[MarketPanel, Dict[str, dict]]:
    return _load_wide_npz(US_WIDE_NPZ, US_WIDE_META, "US", "SPY")


def load_wide_fundamentals(market: str) -> Dict[str, dict]:
    p = KR_WIDE_FUND if market.upper() == "KR" else US_WIDE_FUND
    return json.loads(p.read_text(encoding="utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["KR", "US", "ALL"], default="ALL")
    args = ap.parse_args()
    # Fast network preflight so sandboxed runs exit cleanly instead of spawning 12 retrying threads
    req = urllib.request.Request(
        "https://query1.finance.yahoo.com/v8/finance/chart/SPY?range=5d&interval=1d",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        if r.status != 200:
            raise RuntimeError(f"Network preflight HTTP {r.status}")
    if args.market in ("KR", "ALL"):
        build_kr_wide()
    if args.market in ("US", "ALL"):
        build_us_wide()


if __name__ == "__main__":
    main()
