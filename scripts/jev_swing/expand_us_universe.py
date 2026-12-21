"""Expanded US Universe (~275 liquid S&P500 / Nasdaq-100 / Growth / Theme leaders) 5.5y Collector & Loader.

Reuses all 107 existing US Parquet symbols unchanged and fetches ~170 additional liquid US equities
across AI/Semis, Cybersecurity/Cloud, Robotics/Defense/Power, Biotech/MedTech, Fintech, and Consumer/Energy.

Storage (isolated):
  .ai-observer/studies/jev-swing/universe-us-ext/
    - manifest.json
    - raw_cache/{symbol}.json
    - panel_us_ext.npz
    - collection_summary.json

Safety:
  - Strictly offline research / PAPER ONLY. Zero Toss OAuth calls, zero API keys, zero edits to app/, data/, .env.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from data import MarketPanel, load_market_panel  # noqa: E402

EXT_US_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "universe-us-ext"
RAW_CACHE_DIR = EXT_US_DIR / "raw_cache"
MANIFEST_PATH = EXT_US_DIR / "manifest.json"
PANEL_NPZ_PATH = EXT_US_DIR / "panel_us_ext.npz"
SUMMARY_PATH = EXT_US_DIR / "collection_summary.json"
EST = ZoneInfo("America/New_York")

# Curated liquid US equities (S&P 500 + Nasdaq-100 + Major Growth/Theme Leaders)
EXTRA_US_GROUPS: Dict[str, List[str]] = {
    "AI_반도체_전력": [
        "TSM", "ASML", "ARM", "MRVL", "SMCI", "ANET", "DELL", "HPE", "VRT", "CEG",
        "VST", "ETN", "PWR", "GEV", "MPWR", "ON", "SNPS", "CDNS", "MCHP", "NXPI",
        "TER", "WDC", "STX", "GLW", "APH", "KEYS", "NTAP", "PSTG",
    ],
    "사이버보안_클라우드_SW": [
        "FTNT", "ZS", "DDOG", "MDB", "OKTA", "S", "TEAM", "WDAY", "APP", "TTD",
        "HUBS", "DOCU", "IOT", "GTLB", "CFLT", "MNDY", "DUOL", "RBLX", "U", "ADSK",
        "FICO", "TYL", "PTC", "ROP", "GDDY", "TWLO", "CYBR",
    ],
    "핀테크_금융_결제": [
        "COIN", "HOOD", "SOFI", "XYZ", "AFRM", "NU", "BLK", "KKR", "APO", "BX",
        "ICE", "CME", "SPGI", "MCO", "MSCI", "CB", "PGR", "TRV", "AFL", "MET",
        "AIG", "FI", "FIS", "GPN", "ADP", "PAYX", "MMC", "AON", "AJG",
    ],
    "로봇_방산_우주_산업": [
        "AXON", "TDG", "HWM", "LHX", "LDOS", "KTOS", "RKLB", "URI", "PH", "ROK",
        "EMR", "ITW", "CMI", "PCAR", "GWW", "FAST", "ODFL", "CSX", "NSC", "DAL",
        "UAL", "RCL", "CCL", "EXPE", "DASH", "CARR", "TT", "OTIS", "WM", "RSG",
    ],
    "바이오_헬스케어_의료기기": [
        "NVO", "DXCM", "PODD", "IDXX", "BSX", "EW", "ZBH", "ALGN", "HCA", "ELV",
        "CI", "CVS", "MCK", "COR", "IQV", "A", "MTD", "WAT", "ILMN", "MRNA",
        "ALNY", "BMRN", "INCY", "EXAS", "ZTS", "BDX", "RMD", "STE",
    ],
    "소비재_에너지_소재_글로벌": [
        "SPOT", "MELI", "SE", "PDD", "BABA", "JD", "CMG", "DECK", "LULU", "ONON",
        "ORLY", "AZO", "TJX", "ROST", "ULTA", "DPZ", "YUM", "MNST", "FSLR", "ENPH",
        "CCJ", "FCX", "NEM", "LIN", "APD", "SHW", "ECL", "NUE", "STLD", "MPC",
        "VLO", "PSX", "BKR", "HAL", "DVN", "FANG", "LNG", "TRGP", "WMB", "KMI", "OKE",
    ],
}


def build_manifest() -> dict:
    base_panel = load_market_panel("US")
    base_syms = set(base_panel.symbols)
    entries: Dict[str, dict] = {}
    for sym in base_panel.symbols:
        entries[sym] = {"symbol": sym, "group": "기존107", "in_base107": True}
    for grp, syms in EXTRA_US_GROUPS.items():
        for sym in syms:
            if sym not in entries:
                entries[sym] = {"symbol": sym, "group": grp, "in_base107": False}
    ordered = sorted(entries.values(), key=lambda x: (-int(x["in_base107"]), x["group"], x["symbol"]))
    manifest = {
        "as_of_date": base_panel.dates[-1],
        "total_symbols": len(ordered),
        "base107_count": len(base_syms),
        "new_fetch_count": sum(1 for e in ordered if not e["in_base107"]),
        "symbols": ordered,
    }
    EXT_US_DIR.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def parse_us_yahoo_history(payload: dict, as_of_date: str) -> Tuple[Optional[Dict[str, List[float]]], str]:
    results = ((payload.get("chart") or {}).get("result")) or []
    if not results:
        return None, "empty_result"
    r0 = results[0]
    ts_list = r0.get("timestamp") or []
    q = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
    opens, highs, lows, closes, vols = q.get("open") or [], q.get("high") or [], q.get("low") or [], q.get("close") or [], q.get("volume") or []

    by_date: Dict[str, List[float]] = {}
    for i, ts in enumerate(ts_list):
        if ts is None or i >= len(closes):
            continue
        o, h, l, c, v = opens[i], highs[i], lows[i], closes[i], vols[i]
        if any(x is None for x in (o, h, l, c)):
            continue
        o_f, h_f, l_f, c_f = float(o), float(h), float(l), float(c)
        v_f = float(v) if v is not None else 0.0
        if o_f <= 0 or h_f <= 0 or l_f <= 0 or c_f <= 0 or h_f < l_f:
            continue
        d_str = str(datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(EST).date())
        if d_str > as_of_date:
            continue
        by_date[d_str] = [o_f, h_f, l_f, c_f, max(v_f, 0.0)]

    if len(by_date) < 130:
        return None, f"too_short({len(by_date)})"
    return by_date, "ok"


def _fetch_yahoo_6y(sym: str, timeout: float = 10.0) -> Tuple[Optional[dict], str]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym.replace('.', '-')}?range=6y&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return None, f"http_{resp.status}"
                return json.loads(resp.read().decode("utf-8")), "ok"
        except urllib.error.URLError as err:
            reason = str(err.reason)
            if "nodename nor servname" in reason or "Operation not permitted" in reason or "Network is unreachable" in reason:
                return None, "net_blocked"
            time.sleep(0.3 * (attempt + 1))
        except (TimeoutError, json.JSONDecodeError):
            time.sleep(0.3 * (attempt + 1))
    return None, "fetch_fail"


def fetch_missing_bars(max_workers: int = 12) -> dict:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    RAW_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    as_of = manifest["as_of_date"]
    targets = [e for e in manifest["symbols"] if not e["in_base107"]]

    # Fast preflight check on first uncached symbol to fail immediately if network is blocked
    first_uncached = next((e for e in targets if not (RAW_CACHE_DIR / f"{e['symbol']}.json").exists()), None)
    if first_uncached is not None:
        _, st = _fetch_yahoo_6y(first_uncached["symbol"])
        if st == "net_blocked":
            raise RuntimeError("NETWORK_BLOCKED_IN_SANDBOX")

    def _one(entry: dict) -> Tuple[str, bool, str]:
        sym = entry["symbol"]
        cf = RAW_CACHE_DIR / f"{sym}.json"
        if cf.exists():
            return sym, True, "cached"
        payload, st = _fetch_yahoo_6y(sym)
        if not payload:
            return sym, False, st
        by_date, reason = parse_us_yahoo_history(payload, as_of)
        if by_date is None:
            return sym, False, reason
        tmp = cf.with_suffix(".tmp")
        tmp.write_text(json.dumps({"symbol": sym, "bars": by_date}), encoding="utf-8")
        tmp.replace(cf)
        return sym, True, f"fetched({len(by_date)})"

    ok_cnt = 0
    failed = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_one, e) for e in targets]
        for idx, f in enumerate(as_completed(futs), start=1):
            sym, ok, reason = f.result()
            if ok:
                ok_cnt += 1
            else:
                failed.append((sym, reason))
            if idx % 50 == 0 or idx == len(targets):
                print(f"  US progress: {idx}/{len(targets)} (ok={ok_cnt}, fail={len(failed)})", flush=True)
    return {"targets": len(targets), "ok": ok_cnt, "failed_count": len(failed), "failed_sample": failed[:15]}


def assemble_panel_npz() -> dict:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    base_panel = load_market_panel("US")
    dates = base_panel.dates
    d2i = base_panel.date_to_idx
    t_len = len(dates)

    kept, cols_o, cols_h, cols_l, cols_c, cols_v, seen_flags = [], [], [], [], [], [], []
    for e in manifest["symbols"]:
        sym = e["symbol"]
        if e["in_base107"] and sym in base_panel.sym_to_idx:
            j = base_panel.sym_to_idx[sym]
            cols_o.append(base_panel.open[:, j])
            cols_h.append(base_panel.high[:, j])
            cols_l.append(base_panel.low[:, j])
            cols_c.append(base_panel.close[:, j])
            cols_v.append(base_panel.volume[:, j])
            seen_flags.append(bool(base_panel.seen_mask[j]))
            kept.append(e)
            continue
        cf = RAW_CACHE_DIR / f"{sym}.json"
        if not cf.exists():
            continue
        bars = json.loads(cf.read_text(encoding="utf-8")).get("bars") or {}
        o = np.full(t_len, np.nan, dtype=np.float64)
        h = np.full(t_len, np.nan, dtype=np.float64)
        l = np.full(t_len, np.nan, dtype=np.float64)
        c = np.full(t_len, np.nan, dtype=np.float64)
        v = np.full(t_len, np.nan, dtype=np.float64)
        m_cnt = 0
        for d_str, vals in bars.items():
            di = d2i.get(d_str)
            if di is not None:
                o[di], h[di], l[di], c[di], v[di] = vals
                m_cnt += 1
        if m_cnt < 130:
            continue
        cols_o.append(o)
        cols_h.append(h)
        cols_l.append(l)
        cols_c.append(c)
        cols_v.append(v)
        seen_flags.append(False)
        kept.append(e)

    symbols = [e["symbol"] for e in kept]
    np.savez_compressed(
        PANEL_NPZ_PATH,
        dates=np.array(dates),
        symbols=np.array(symbols),
        seen_mask=np.array(seen_flags, dtype=bool),
        open=np.column_stack(cols_o),
        high=np.column_stack(cols_h),
        low=np.column_stack(cols_l),
        close=np.column_stack(cols_c),
        volume=np.column_stack(cols_v),
        bench_open=base_panel.bench_open,
        bench_high=base_panel.bench_high,
        bench_low=base_panel.bench_low,
        bench_close=base_panel.bench_close,
        bench_volume=base_panel.bench_volume,
    )
    summary = {
        "as_of_date": dates[-1],
        "n_days": t_len,
        "n_symbols_assembled": len(symbols),
        "base107_included": sum(1 for e in kept if e["in_base107"]),
        "new_symbols_included": sum(1 for e in kept if not e["in_base107"]),
        "meta_by_symbol": {e["symbol"]: e for e in kept},
    }
    SUMMARY_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def load_expanded_us_panel() -> Tuple[MarketPanel, Dict[str, dict]]:
    z = np.load(PANEL_NPZ_PATH, allow_pickle=False)
    summary = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
    panel = MarketPanel(
        market="US",
        dates=[str(d) for d in z["dates"]],
        symbols=[str(s) for s in z["symbols"]],
        seen_mask=z["seen_mask"],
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
    return panel, summary["meta_by_symbol"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Build & collect expanded US 5.5y daily universe (PAPER ONLY)")
    parser.add_argument("--manifest", action="store_true")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--assemble", action="store_true")
    args = parser.parse_args()
    if args.manifest or (not args.fetch and not args.assemble):
        m = build_manifest()
        print(f"US Manifest: total={m['total_symbols']} (base107={m['base107_count']}, new={m['new_fetch_count']})")
    if args.fetch:
        print("US Fetch:", fetch_missing_bars())
    if args.assemble:
        s = assemble_panel_npz()
        print(f"US Assembled NPZ: days={s['n_days']}, symbols={s['n_symbols_assembled']} (base={s['base107_included']}, new={s['new_symbols_included']})")


if __name__ == "__main__":
    main()
