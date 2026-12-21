"""Expanded KR Universe (Blue-Chips + Mid-Caps + Liquid Small/Mid-Caps) 5.5y Daily Bar Collector & Loader.

Selects all existing 108 KR study symbols PLUS all complete KOSPI/KOSDAQ stocks in
`.ai-observer/market-daily/2026-12-18.csv` with 20d avg daily trading value >= 3.0B KRW (~543 symbols total),
excluding illiquid microcaps (< 3.0B KRW/day).

Storage (isolated from existing operational data & jev-six Parquet):
  .ai-observer/studies/jev-swing/universe-kr-ext/
    - manifest.json
    - raw_cache/{symbol}.json      (per-symbol resumable cache for new symbols)
    - panel_kr_ext.npz             (aligned dense OHLCV arrays on exact KR benchmark calendar)
    - collection_summary.json

Safety:
  - Strictly offline research / PAPER ONLY.
  - Zero Toss OAuth calls, zero API keys, zero edits to app/, data/, .env, or existing Parquet.
  - Every fetched symbol is cross-checked against 2026-12-18 CSV `last_close` (within +-5%) to guarantee
    exchange suffix (.KS vs .KQ) and split-adjusted scale accuracy.
"""
from __future__ import annotations

import argparse
import csv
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

EXT_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "universe-kr-ext"
RAW_CACHE_DIR = EXT_DIR / "raw_cache"
MANIFEST_PATH = EXT_DIR / "manifest.json"
PANEL_NPZ_PATH = EXT_DIR / "panel_kr_ext.npz"
SUMMARY_PATH = EXT_DIR / "collection_summary.json"
CSV_SNAPSHOT = ROOT_DIR / ".ai-observer" / "market-daily" / "2026-12-18.csv"
KST = ZoneInfo("Asia/Seoul")


def classify_tier(dvol20_krw: float) -> str:
    if dvol20_krw >= 30_000_000_000:
        return "대형우량주"
    if dvol20_krw >= 10_000_000_000:
        return "중형주"
    return "중소형주"


def build_manifest(min_dvol_krw: float = 3_000_000_000.0) -> dict:
    """Build deterministic manifest of existing 108 KR symbols + liquid KOSPI/KOSDAQ stocks."""
    base_panel = load_market_panel("KR")
    base_syms = set(base_panel.symbols)
    csv_info: Dict[str, dict] = {}

    with CSV_SNAPSHOT.open(encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            sym = (r.get("symbol") or "").strip()
            if not sym or r.get("state") != "complete" or not r.get("chart"):
                continue
            arr = json.loads(r["chart"])
            if len(arr) < 20:
                continue
            cl = np.array([x[0] for x in arr[-20:]], dtype=float)
            vo = np.array([x[4] for x in arr[-20:]], dtype=float)
            dvol20 = float(np.mean(cl * vo))
            csv_info[sym] = {
                "symbol": sym,
                "name": (r.get("name") or sym).strip(),
                "exchange": (r.get("market") or "KOSPI").strip().upper(),
                "dvol20_krw": round(dvol20, 0),
                "tier": classify_tier(dvol20),
                "csv_last_close": float(r["last_close"]) if r.get("last_close") else float(cl[-1]),
                "in_base108": sym in base_syms,
            }

    selected: Dict[str, dict] = {}
    # Always include all 108 base symbols first
    for sym in base_panel.symbols:
        if sym in csv_info:
            selected[sym] = csv_info[sym]
        else:
            last_c = float(base_panel.close[-1, base_panel.sym_to_idx[sym]])
            selected[sym] = {
                "symbol": sym,
                "name": sym,
                "exchange": "KOSPI",
                "dvol20_krw": 0.0,
                "tier": "대형우량주",
                "csv_last_close": last_c if np.isfinite(last_c) else 0.0,
                "in_base108": True,
            }

    # Add all complete KOSPI/KOSDAQ stocks meeting liquidity floor
    for sym, info in csv_info.items():
        if info["dvol20_krw"] >= min_dvol_krw and sym not in selected:
            selected[sym] = info

    entries = sorted(selected.values(), key=lambda x: (-int(x["in_base108"]), -x["dvol20_krw"], x["symbol"]))
    tier_counts: Dict[str, int] = {}
    ex_counts: Dict[str, int] = {}
    for e in entries:
        tier_counts[e["tier"]] = tier_counts.get(e["tier"], 0) + 1
        ex_counts[e["exchange"]] = ex_counts.get(e["exchange"], 0) + 1

    manifest = {
        "as_of_date": base_panel.dates[-1],
        "min_dvol_krw": min_dvol_krw,
        "total_symbols": len(entries),
        "base108_count": sum(1 for e in entries if e["in_base108"]),
        "new_fetch_count": sum(1 for e in entries if not e["in_base108"]),
        "tier_counts": tier_counts,
        "exchange_counts": ex_counts,
        "symbols": entries,
    }
    EXT_DIR.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def parse_yahoo_history(payload: dict, expected_date: str, expected_close: float) -> Tuple[Optional[Dict[str, List[float]]], str]:
    """Parse Yahoo v8 6y daily chart into `{YYYY-MM-DD: [o, h, l, c, v]}` and verify 2026-12-18 close."""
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
        d_str = str(datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(KST).date())
        if d_str > expected_date:
            continue
        by_date[d_str] = [o_f, h_f, l_f, c_f, max(v_f, 0.0)]

    if len(by_date) < 130:
        return None, f"too_short({len(by_date)})"
    if expected_date in by_date and expected_close > 0:
        diff = abs(by_date[expected_date][3] / expected_close - 1.0)
        if diff > 0.05:
            return None, f"close_mismatch({by_date[expected_date][3]:.1f}_vs_{expected_close:.1f})"
    return by_date, "ok"


def _fetch_yahoo_6y(yahoo_sym: str, timeout: float = 12.0) -> Optional[dict]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_sym}?range=6y&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return None
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(0.35 * (attempt + 1))
    return None


def _fetch_one_entry(entry: dict, as_of_date: str) -> Tuple[str, bool, str]:
    sym = entry["symbol"]
    cache_file = RAW_CACHE_DIR / f"{sym}.json"
    if cache_file.exists():
        return sym, True, "cached"

    suffix = ".KS" if entry["exchange"] == "KOSPI" else ".KQ"
    alt = ".KQ" if suffix == ".KS" else ".KS"
    last_reason = "network_error"
    for suf in (suffix, alt):
        payload = _fetch_yahoo_6y(f"{sym}{suf}")
        if not payload:
            last_reason = "http_fail"
            continue
        by_date, reason = parse_yahoo_history(payload, as_of_date, float(entry["csv_last_close"]))
        if by_date is not None:
            tmp = cache_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"symbol": sym, "yahoo_symbol": f"{sym}{suf}", "bars": by_date}), encoding="utf-8")
            tmp.replace(cache_file)
            return sym, True, f"fetched({len(by_date)})"
        last_reason = reason
    return sym, False, last_reason


def fetch_missing_bars(max_workers: int = 12) -> dict:
    """Fetch 6y daily bars for all non-base108 symbols in manifest (resumable cache)."""
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    RAW_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    as_of = manifest["as_of_date"]
    targets = [e for e in manifest["symbols"] if not e["in_base108"]]

    ok_cnt = 0
    failed: List[Tuple[str, str]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_fetch_one_entry, e, as_of) for e in targets]
        for idx, f in enumerate(as_completed(futs), start=1):
            sym, ok, reason = f.result()
            if ok:
                ok_cnt += 1
            else:
                failed.append((sym, reason))
            if idx % 50 == 0 or idx == len(targets):
                print(f"  progress: {idx}/{len(targets)} (ok={ok_cnt}, fail={len(failed)})", flush=True)

    return {"targets": len(targets), "ok": ok_cnt, "failed_count": len(failed), "failed_sample": failed[:15]}


def assemble_panel_npz() -> dict:
    """Align base 108 Parquet bars + fetched cached bars onto the exact KR benchmark calendar."""
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    base_panel = load_market_panel("KR")
    dates = base_panel.dates
    date_to_idx = base_panel.date_to_idx
    t_len = len(dates)

    kept_entries: List[dict] = []
    cols_o, cols_h, cols_l, cols_c, cols_v = [], [], [], [], []
    seen_flags: List[bool] = []

    for e in manifest["symbols"]:
        sym = e["symbol"]
        if e["in_base108"] and sym in base_panel.sym_to_idx:
            j = base_panel.sym_to_idx[sym]
            cols_o.append(base_panel.open[:, j])
            cols_h.append(base_panel.high[:, j])
            cols_l.append(base_panel.low[:, j])
            cols_c.append(base_panel.close[:, j])
            cols_v.append(base_panel.volume[:, j])
            seen_flags.append(bool(base_panel.seen_mask[j]))
            kept_entries.append(e)
            continue

        cache_file = RAW_CACHE_DIR / f"{sym}.json"
        if not cache_file.exists():
            continue
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        bars = raw.get("bars") or {}
        o = np.full(t_len, np.nan, dtype=np.float64)
        h = np.full(t_len, np.nan, dtype=np.float64)
        l = np.full(t_len, np.nan, dtype=np.float64)
        c = np.full(t_len, np.nan, dtype=np.float64)
        v = np.full(t_len, np.nan, dtype=np.float64)
        matched = 0
        for d_str, vals in bars.items():
            di = date_to_idx.get(d_str)
            if di is not None:
                o[di], h[di], l[di], c[di], v[di] = vals
                matched += 1
        if matched < 130:
            continue
        cols_o.append(o)
        cols_h.append(h)
        cols_l.append(l)
        cols_c.append(c)
        cols_v.append(v)
        seen_flags.append(False)
        kept_entries.append(e)

    symbols = [e["symbol"] for e in kept_entries]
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

    tier_counts: Dict[str, int] = {}
    ex_counts: Dict[str, int] = {}
    for e in kept_entries:
        tier_counts[e["tier"]] = tier_counts.get(e["tier"], 0) + 1
        ex_counts[e["exchange"]] = ex_counts.get(e["exchange"], 0) + 1

    summary = {
        "as_of_date": dates[-1],
        "n_days": t_len,
        "n_symbols_assembled": len(symbols),
        "base108_included": sum(1 for e in kept_entries if e["in_base108"]),
        "new_symbols_included": sum(1 for e in kept_entries if not e["in_base108"]),
        "tier_counts": tier_counts,
        "exchange_counts": ex_counts,
        "meta_by_symbol": {e["symbol"]: e for e in kept_entries},
    }
    SUMMARY_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def load_expanded_kr_panel(
    tier_filter: Optional[set] = None,
    exchange_filter: Optional[set] = None,
) -> Tuple[MarketPanel, Dict[str, dict]]:
    """Load the aligned expanded KR MarketPanel (+ optional tier/exchange slice)."""
    z = np.load(PANEL_NPZ_PATH, allow_pickle=False)
    summary = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
    meta = summary["meta_by_symbol"]
    all_syms = [str(s) for s in z["symbols"]]
    keep_idx = []
    for i, sym in enumerate(all_syms):
        m = meta[sym]
        if tier_filter is not None and m["tier"] not in tier_filter:
            continue
        if exchange_filter is not None and m["exchange"] not in exchange_filter:
            continue
        keep_idx.append(i)
    ki = np.array(keep_idx, dtype=np.int32)
    panel = MarketPanel(
        market="KR",
        dates=[str(d) for d in z["dates"]],
        symbols=[all_syms[i] for i in keep_idx],
        seen_mask=z["seen_mask"][ki],
        open_=z["open"][:, ki],
        high=z["high"][:, ki],
        low=z["low"][:, ki],
        close=z["close"][:, ki],
        volume=z["volume"][:, ki],
        bench_open=z["bench_open"],
        bench_high=z["bench_high"],
        bench_low=z["bench_low"],
        bench_close=z["bench_close"],
        bench_volume=z["bench_volume"],
    )
    sub_meta = {s: meta[s] for s in panel.symbols}
    return panel, sub_meta


def main() -> None:
    parser = argparse.ArgumentParser(description="Build & collect expanded KR 5.5y daily universe (PAPER ONLY)")
    parser.add_argument("--manifest", action="store_true", help="Build manifest.json from local snapshot")
    parser.add_argument("--fetch", action="store_true", help="Fetch missing 6y daily bars from Yahoo Finance")
    parser.add_argument("--assemble", action="store_true", help="Assemble aligned panel_kr_ext.npz")
    args = parser.parse_args()

    if args.manifest or (not args.fetch and not args.assemble):
        m = build_manifest()
        print(f"Manifest built: total={m['total_symbols']} (base108={m['base108_count']}, new={m['new_fetch_count']}), tiers={m['tier_counts']}, ex={m['exchange_counts']}")
    if args.fetch:
        fstat = fetch_missing_bars()
        print("Fetch summary:", fstat)
    if args.assemble:
        s = assemble_panel_npz()
        print(f"Assembled NPZ: days={s['n_days']}, symbols={s['n_symbols_assembled']} (base={s['base108_included']}, new={s['new_symbols_included']}), tiers={s['tier_counts']}, ex={s['exchange_counts']}")


if __name__ == "__main__":
    main()
