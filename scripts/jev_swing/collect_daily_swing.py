"""Zero-auth-conflict confirmed daily OHLCV bridge for PAPER swing updates.

Fetches confirmed EOD daily bars for the 215-symbol swing universe (KR 108 + KOSPI, US 107 + SPY)
via public Yahoo Finance chart endpoint (zero Toss OAuth conflict, zero API keys, strictly read-only),
validates date/price continuity & coverage, writes:
  .ai-observer/studies/jev-swing/paper/incoming/{KR,US}/YYYY-MM-DD.json
and optionally runs `paper_swing.update_paper_swing()` immediately (`--apply`).

Safety:
  - PAPER ONLY. Never touches app/, data/, .env, Toss OAuth tokens, or live broker APIs.
  - Aborts without writing if benchmark continuity fails (>20% jump) or symbol coverage < 85%.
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

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from champion_paper import CHAMP_INCOMING_DIR, CHAMP_PAPER_DIR, print_status as print_champ_status, update_champion_paper  # noqa: E402
from data import MARKET_CONFIG, load_market_panel  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from paper_swing import INCOMING_DIR, PAPER_DIR, print_status, update_paper_swing  # noqa: E402
from telegram_cmd_bot import send_buy_zone_notification  # noqa: E402

MARKET_TZ = {
    "KR": ZoneInfo("Asia/Seoul"),
    "US": ZoneInfo("America/New_York"),
}
BENCH_YAHOO = {
    "KR": "^KS11",
    "US": "SPY",
}


def load_kr_exchange_map() -> Dict[str, str]:
    """Read-only lookup of KOSPI (.KS) vs KOSDAQ (.KQ) from expanded manifest or market-daily CSV."""
    ex_map: Dict[str, str] = {}
    ext_summary = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "universe-kr-ext" / "collection_summary.json"
    if ext_summary.exists():
        try:
            doc = json.loads(ext_summary.read_text(encoding="utf-8"))
            for sym, meta in (doc.get("meta_by_symbol") or {}).items():
                mkt = str(meta.get("exchange") or "").strip().upper()
                if sym and mkt in ("KOSPI", "KOSDAQ"):
                    ex_map[sym] = ".KS" if mkt == "KOSPI" else ".KQ"
        except Exception:
            pass
    md_dir = ROOT_DIR / ".ai-observer" / "market-daily"
    if md_dir.exists():
        csvs = sorted(md_dir.glob("*.csv"))
        if csvs:
            with csvs[-1].open(encoding="utf-8-sig") as fh:
                for row in csv.DictReader(fh):
                    sym = (row.get("symbol") or row.get("code") or "").strip()
                    mkt = (row.get("market") or "").strip().upper()
                    if sym and mkt in ("KOSPI", "KOSDAQ"):
                        ex_map[sym] = ".KS" if mkt == "KOSPI" else ".KQ"
    return ex_map


def to_yahoo_candidates(market: str, symbol: str, kr_ex_map: Dict[str, str]) -> List[str]:
    if market == "US":
        return [symbol.replace(".", "-")]
    suffix = kr_ex_map.get(symbol, ".KS")
    alt = ".KQ" if suffix == ".KS" else ".KS"
    return [f"{symbol}{suffix}", f"{symbol}{alt}"]


def parse_yahoo_chart_payload(payload: dict, market: str, target_date: str) -> Optional[dict]:
    """Extract confirmed daily OHLCV bar for `target_date` (YYYY-MM-DD in market local TZ)."""
    chart = payload.get("chart") or {}
    results = chart.get("result") or []
    if not results:
        return None
    res0 = results[0]
    timestamps = res0.get("timestamp") or []
    quotes = ((res0.get("indicators") or {}).get("quote") or [{}])[0]
    opens = quotes.get("open") or []
    highs = quotes.get("high") or []
    lows = quotes.get("low") or []
    closes = quotes.get("close") or []
    vols = quotes.get("volume") or []
    tz = MARKET_TZ[market]

    matched: Optional[dict] = None
    for idx, ts in enumerate(timestamps):
        if ts is None:
            continue
        dt_local = datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(tz)
        if str(dt_local.date()) != target_date:
            continue
        if idx >= len(opens) or idx >= len(highs) or idx >= len(lows) or idx >= len(closes) or idx >= len(vols):
            continue
        o, h, l, c, v = opens[idx], highs[idx], lows[idx], closes[idx], vols[idx]
        if any(x is None for x in (o, h, l, c)):
            continue
        o_f, h_f, l_f, c_f = float(o), float(h), float(l), float(c)
        v_f = float(v) if v is not None else 0.0
        if o_f <= 0 or h_f <= 0 or l_f <= 0 or c_f <= 0 or h_f < l_f:
            continue
        matched = {
            "open": round(o_f, 4),
            "high": round(h_f, 4),
            "low": round(l_f, 4),
            "close": round(c_f, 4),
            "volume": round(max(v_f, 0.0), 2),
        }
    return matched


def _fetch_yahoo_json(yahoo_sym: str, timeout: float = 10.0) -> Optional[dict]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_sym}?range=10d&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return None
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            if attempt == 0:
                time.sleep(0.4)
    return None


def fetch_symbol_bar(market: str, symbol: str, target_date: str, kr_ex_map: Dict[str, str]) -> Tuple[str, Optional[dict]]:
    for ysym in to_yahoo_candidates(market, symbol, kr_ex_map):
        payload = _fetch_yahoo_json(ysym)
        if not payload:
            continue
        bar = parse_yahoo_chart_payload(payload, market, target_date)
        if bar is not None:
            return symbol, bar
    return symbol, None


def validate_incoming_payload(
    market: str,
    target_date: str,
    bench_bar: Optional[dict],
    bars: Dict[str, dict],
    expected_symbols: List[str],
    prev_bench_close: float,
    min_coverage: float = 0.85,
) -> Tuple[bool, str]:
    """Validate benchmark continuity and universe coverage before writing incoming JSON."""
    if not bench_bar:
        return False, f"{market} 벤치마크({BENCH_YAHOO[market]}) {target_date} 일봉 미수신 (휴장일 또는 장 마감 전)"
    if prev_bench_close > 0:
        jump = abs(bench_bar["close"] / prev_bench_close - 1.0)
        if jump > 0.20:
            return False, (
                f"{market} 벤치마크 급변 감지({prev_bench_close:,.2f} -> {bench_bar['close']:,.2f}, "
                f"{jump*100:.1f}%) — 심볼 스케일 불일치 가능성으로 중단"
            )
    cov = len(bars) / max(len(expected_symbols), 1)
    if cov < min_coverage:
        return False, f"{market} 종목 수신율 부족: {len(bars)}/{len(expected_symbols)} ({cov*100:.1f}% < {min_coverage*100:.0f}%)"
    return True, f"OK ({len(bars)}/{len(expected_symbols)}, {cov*100:.1f}%)"


def collect_market_day(
    market: str,
    target_date: str,
    incoming_dir: Path = INCOMING_DIR,
    max_workers: int = 8,
    min_coverage: float = 0.85,
    dry_run: bool = False,
    universe: str = "base",
) -> dict:
    if universe == "champion":
        panel, _ = load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()
    else:
        panel = load_market_panel(market)
    prev_bench_close = float(panel.bench_close[-1])
    kr_ex_map = load_kr_exchange_map() if market == "KR" else {}

    bench_payload = _fetch_yahoo_json(BENCH_YAHOO[market])
    bench_bar = parse_yahoo_chart_payload(bench_payload, market, target_date) if bench_payload else None
    if bench_bar is None:
        return {
            "market": market,
            "date": target_date,
            "ok": False,
            "message": f"{market} 벤치마크({BENCH_YAHOO[market]}) {target_date} 일봉 미수신 (휴장일·장 마감 전 또는 네트워크 차단)",
            "received": 0,
            "expected": len(panel.symbols),
            "missing": [],
            "benchmark": None,
            "path": str(incoming_dir / market / f"{target_date}.json"),
        }

    bars: Dict[str, dict] = {}
    missing: List[str] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(fetch_symbol_bar, market, sym, target_date, kr_ex_map) for sym in panel.symbols]
        for f in as_completed(futs):
            sym, bar = f.result()
            if bar is not None:
                bars[sym] = bar
            else:
                missing.append(sym)

    ok, msg = validate_incoming_payload(
        market, target_date, bench_bar, bars, panel.symbols, prev_bench_close, min_coverage=min_coverage
    )
    out_path = incoming_dir / market / f"{target_date}.json"
    result = {
        "market": market,
        "date": target_date,
        "ok": ok,
        "message": msg,
        "received": len(bars),
        "expected": len(panel.symbols),
        "missing": sorted(missing)[:10],
        "benchmark": bench_bar,
        "path": str(out_path),
    }
    if ok and not dry_run:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        doc = {
            "market": market,
            "date": target_date,
            "source": "yahoo_finance_public_eod",
            "fetched_at": datetime.now(MARKET_TZ[market]).isoformat(timespec="seconds"),
            "benchmark_symbol": MARKET_CONFIG[market]["benchmark"],
            "benchmark": bench_bar,
            "bars": bars,
        }
        tmp = out_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(out_path)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect confirmed EOD daily bars for PAPER swing update (PAPER ONLY)")
    parser.add_argument("--market", choices=["KR", "US", "ALL"], required=True, help="Target market")
    parser.add_argument("--date", default="", help="Trade date YYYY-MM-DD (default: today in market TZ)")
    parser.add_argument("--universe", choices=["champion", "base"], default="champion", help="Target universe (default: champion)")
    parser.add_argument("--apply", action="store_true", help="Immediately update PAPER books after collection")
    parser.add_argument("--notify", action="store_true", help="Send Telegram buy-zone rationale briefing after update")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and validate only without writing files")
    args = parser.parse_args()

    inc_dir = CHAMP_INCOMING_DIR if args.universe == "champion" else INCOMING_DIR
    markets = ["KR", "US"] if args.market == "ALL" else [args.market]
    updated_markets: List[str] = []
    for m in markets:
        t_date = args.date.strip() or str(datetime.now(MARKET_TZ[m]).date())
        res = collect_market_day(m, t_date, incoming_dir=inc_dir, dry_run=args.dry_run, universe=args.universe)
        print(f"[{m} {t_date} | {args.universe}] ok={res['ok']} | {res['message']} | bench={res['benchmark']}")
        if res["missing"]:
            print(f"  missing sample ({len(res['missing'])}): {res['missing']}")
        if res["ok"]:
            updated_markets.append(m)

    if args.apply and updated_markets and not args.dry_run:
        if args.universe == "champion":
            update_champion_paper(paper_dir=CHAMP_PAPER_DIR)
            print_champ_status(paper_dir=CHAMP_PAPER_DIR)
        else:
            update_paper_swing(paper_dir=PAPER_DIR)
            print_status(paper_dir=PAPER_DIR)
        if args.notify:
            for m in updated_markets:
                ok_t, msg_t = send_buy_zone_notification(m)
                print(f"[TELEGRAM {m}] ok={ok_t} | {msg_t}")


if __name__ == "__main__":
    main()
