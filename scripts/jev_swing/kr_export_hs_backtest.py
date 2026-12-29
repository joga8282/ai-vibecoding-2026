"""Stage 2: Korea Customs Public Data Portal HS-Code Export Collector & 4.5Y Strictly Causal Backtest (PAPER ONLY).

Uses the official Korea Customs OpenAPI on data.go.kr:
  Endpoint: https://apis.data.go.kr/1220000/Itemtrade/getItemtradeList
  Env Key : DATA_GO_KR_API_KEY (loaded strictly from .env; NEVER printed or logged)

Key Quantitative Safeguards (zero look-ahead):
  1) Point-in-Time Release Lag: Monthly HS export data for month YYYY-MM is NEVER visible
     before the 15th of the NEXT month (e.g., 2024-03 export -> available >= 2024-04-15).
  2) Margin / Unit-Price Trap Guard (ASP = expDlr / expWgt): Computes export unit-price YoY
     alongside dollar value YoY so volume-dumping margin collapses are flagged.
  3) Anti-Chase Guard: Combines export acceleration with non-overheated chart entries
     (W-bottom turn & 4-engine surge) to avoid "buy the rumor, sell the news" traps.
  4) Strict Total-Row Filtering: Drops API summary/total rows (`year == "총계"` or `"-"`).

Usage:
  .venv/bin/python scripts/jev_swing/kr_export_hs_backtest.py --fetch --backtest
  .venv/bin/python scripts/jev_swing/kr_export_hs_backtest.py --backtest   # offline cached data

Safety Boundaries (AGENTS.md):
  - Strictly offline research / PAPER ONLY. Never modifies app/, data/, .env, or live order locks.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from kr_export_radar import EXPORT_DIR, EXPORT_SECTOR_HS_MAP, HS_HISTORY_JSON  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
API_ENDPOINT = "https://apis.data.go.kr/1220000/Itemtrade/getItemtradeList"
BACKTEST_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-29-kr-export-hs-backtest"
BACKTEST_JSON = EXPORT_DIR / "hs_backtest_report.json"

REGIME_KO = {
    "SURGE_ACCEL": "🚀수출가속",
    "STEADY_GROW": "🟢수출양호",
    "NEUTRAL": "⚖️보합",
    "PEAK_OUT": "⚠️수출피크아웃",
    "SLUMP": "🔴수출부진",
}


def load_data_go_kr_key(env_path: Path = ROOT_DIR / ".env") -> str:
    """Read DATA_GO_KR_API_KEY (or CUSTOMS_API_KEY) safely from env / .env without ever echoing it."""
    for name in ("DATA_GO_KR_API_KEY", "CUSTOMS_API_KEY"):
        val = (os.environ.get(name) or "").strip()
        if val:
            return val
    if env_path.exists():
        for ln in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = ln.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            if k.strip() in ("DATA_GO_KR_API_KEY", "CUSTOMS_API_KEY"):
                val = v.strip().strip('"').strip("'")
                if val:
                    return val
    return ""


def _normalize_service_key(raw_key: str) -> str:
    """Keep already-percent-encoded keys as-is; encode raw decoded keys safely."""
    k = raw_key.strip()
    if "%" in k:
        return k
    return urllib.parse.quote(k, safe="")


def _parse_yymm(raw: str) -> Optional[str]:
    """Normalize XML `year` field (`2024.01` or `202401` or `2024-01`) -> `YYYY-MM`; drop `총계` / `-`."""
    s = (raw or "").strip()
    m = re.match(r"^(\d{4})[.\-/]?(\d{2})$", s)
    if not m:
        return None
    yr, mo = int(m.group(1)), int(m.group(2))
    if not (2000 <= yr <= 2100 and 1 <= mo <= 12):
        return None
    return f"{yr:04d}-{mo:02d}"


def available_date_for_month(ym: str, lag_day: int = 15) -> str:
    """Strictly causal release date: month YYYY-MM export becomes visible on NEXT month's 15th."""
    yr, mo = int(ym[:4]), int(ym[5:7])
    if mo == 12:
        ny, nm = yr + 1, 1
    else:
        ny, nm = yr, mo + 1
    return f"{ny:04d}-{nm:02d}-{lag_day:02d}"


def parse_itemtrade_xml(xml_text: str) -> Tuple[bool, str, List[dict]]:
    """Parse getItemtradeList XML safely, rejecting error codes and filtering out total/summary rows."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        return False, f"XML parse error: {exc}", []

    # Check OpenAPI gateway error envelope
    err_msg = root.findtext(".//returnAuthMsg") or root.findtext(".//errMsg")
    res_code = (root.findtext(".//resultCode") or "").strip()
    if err_msg and res_code not in ("00", "0", ""):
        return False, f"API error ({res_code}): {err_msg}", []
    if res_code and res_code not in ("00", "0"):
        res_msg = (root.findtext(".//resultMsg") or "Unknown API error").strip()
        return False, f"API resultCode={res_code}: {res_msg}", []

    rows: List[dict] = []
    for it in root.findall(".//item"):
        ym = _parse_yymm(it.findtext("year") or "")
        hs = (it.findtext("hsCode") or it.findtext("hsCd") or "").strip()
        if not ym or hs in ("", "-", "총계"):
            continue
        try:
            exp_dlr = float((it.findtext("expDlr") or "0").replace(",", "").strip() or 0.0)
            exp_wgt = float((it.findtext("expWgt") or "0").replace(",", "").strip() or 0.0)
            imp_dlr = float((it.findtext("impDlr") or "0").replace(",", "").strip() or 0.0)
        except ValueError:
            continue
        rows.append(
            {
                "ym": ym,
                "hs_code": hs,
                "stat_kor": (it.findtext("statKor") or "").strip(),
                "exp_dlr": exp_dlr,
                "exp_wgt": exp_wgt,
                "imp_dlr": imp_dlr,
                "available_date": available_date_for_month(ym),
            }
        )
    return True, "OK", rows


def _default_http_get(url: str, timeout: int = 12) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def fetch_hs_monthly_series(
    hs_code: str,
    api_key: str,
    start_year: int = 2021,
    end_year: Optional[int] = None,
    http_get: Optional[Callable[[str], str]] = None,
    sleep_sec: float = 0.15,
) -> Tuple[bool, str, Dict[str, dict]]:
    """Fetch 1-year chunks of monthly HS-code export statistics from data.go.kr."""
    if not api_key:
        return False, "Missing DATA_GO_KR_API_KEY", {}
    end_y = end_year or datetime.now(KST).year
    enc_key = _normalize_service_key(api_key)
    fn = http_get or _default_http_get

    by_ym: Dict[str, dict] = {}
    for yr in range(start_year, end_y + 1):
        st_ym = f"{yr}01"
        ed_ym = f"{yr}12"
        url = f"{API_ENDPOINT}?serviceKey={enc_key}&strtYymm={st_ym}&endYymm={ed_ym}&hsSgn={urllib.parse.quote(hs_code)}"
        try:
            xml_txt = fn(url)
        except Exception as exc:
            return False, f"HTTP error on HS {hs_code} ({yr}): {type(exc).__name__}", by_ym
        ok, msg, rows = parse_itemtrade_xml(xml_txt)
        if not ok:
            return False, f"HS {hs_code} ({yr}) -> {msg}", by_ym
        for r in rows:
            ym = r["ym"]
            cur = by_ym.get(ym)
            if cur is None:
                by_ym[ym] = dict(r)
            else:
                # Aggregate sub-codes if 4/6-digit returns multiple 10-digit items in the same month
                cur["exp_dlr"] += r["exp_dlr"]
                cur["exp_wgt"] += r["exp_wgt"]
                cur["imp_dlr"] += r["imp_dlr"]
        if sleep_sec > 0 and yr < end_y:
            time.sleep(sleep_sec)
    return True, "OK", by_ym


def compute_causal_sector_export_timeline(monthly_by_ym: Dict[str, dict]) -> List[dict]:
    """Compute strictly causal monthly YoY, 3M-cum YoY, acceleration (%p), ASP unit-price YoY, and regime."""
    yms = sorted(monthly_by_ym.keys())
    ym_idx = {ym: i for i, ym in enumerate(yms)}
    out: List[dict] = []
    prev_yoy3: Optional[float] = None
    decel_streak = 0

    for i, ym in enumerate(yms):
        cur = monthly_by_ym[ym]
        yr, mo = int(ym[:4]), int(ym[5:7])
        prev_ym = f"{yr - 1:04d}-{mo:02d}"
        p_rec = monthly_by_ym.get(prev_ym)

        # Single-month YoY
        yoy_1m = None
        if p_rec and p_rec["exp_dlr"] > 0:
            yoy_1m = (cur["exp_dlr"] / p_rec["exp_dlr"] - 1.0) * 100.0

        # 3-month cumulative YoY (smooths working-day / lunar-new-year noise!)
        yoy_3m = None
        asp_yoy = None
        if i >= 2:
            cur_3 = [monthly_by_ym[yms[k]] for k in (i - 2, i - 1, i)]
            prev_3_keys = [f"{int(x['ym'][:4]) - 1:04d}-{x['ym'][5:7]}" for x in cur_3]
            if all(k in monthly_by_ym for k in prev_3_keys):
                c_dlr = sum(x["exp_dlr"] for x in cur_3)
                p_dlr = sum(monthly_by_ym[k]["exp_dlr"] for k in prev_3_keys)
                if p_dlr > 0:
                    yoy_3m = (c_dlr / p_dlr - 1.0) * 100.0
                c_wgt = sum(x["exp_wgt"] for x in cur_3)
                p_wgt = sum(monthly_by_ym[k]["exp_wgt"] for k in prev_3_keys)
                if c_wgt > 0 and p_wgt > 0 and p_dlr > 0:
                    c_asp = c_dlr / c_wgt
                    p_asp = p_dlr / p_wgt
                    if p_asp > 0:
                        asp_yoy = (c_asp / p_asp - 1.0) * 100.0

        accel_pp = (yoy_3m - prev_yoy3) if (yoy_3m is not None and prev_yoy3 is not None) else 0.0
        if yoy_3m is not None and prev_yoy3 is not None and accel_pp <= -5.0:
            decel_streak += 1
        else:
            decel_streak = 0

        # Classify strictly causal export regime
        if yoy_3m is None:
            reg = "NEUTRAL"
        elif yoy_3m <= -10.0:
            reg = "SLUMP"
        elif (prev_yoy3 is not None and prev_yoy3 >= 15.0 and accel_pp <= -10.0) or (decel_streak >= 2 and yoy_3m < 10.0):
            reg = "PEAK_OUT"
        elif yoy_3m >= 15.0 and (accel_pp >= 0.0 or yoy_3m >= 30.0) and (asp_yoy is None or asp_yoy >= -10.0):
            reg = "SURGE_ACCEL"
        elif yoy_3m >= 5.0:
            reg = "STEADY_GROW"
        else:
            reg = "NEUTRAL"

        if yoy_3m is not None:
            prev_yoy3 = yoy_3m

        out.append(
            {
                "ym": ym,
                "available_date": available_date_for_month(ym),
                "exp_dlr": round(cur["exp_dlr"], 1),
                "exp_wgt": round(cur["exp_wgt"], 1),
                "yoy_1m_pct": round(yoy_1m, 1) if yoy_1m is not None else None,
                "yoy_3m_pct": round(yoy_3m, 1) if yoy_3m is not None else None,
                "accel_pp": round(accel_pp, 1),
                "asp_yoy_pct": round(asp_yoy, 1) if asp_yoy is not None else None,
                "regime": reg,
                "regime_ko": REGIME_KO[reg],
            }
        )
    return out


def lookup_causal_export_signal(timeline: List[dict], as_of_date: str) -> Optional[dict]:
    """Return the latest monthly export record whose `available_date <= as_of_date` (strictly zero look-ahead!)."""
    best = None
    for row in timeline:
        if str(row.get("available_date") or "9999-99-99") <= as_of_date:
            best = row
        else:
            break
    return best


def fetch_all_hs_monthly_history(
    out_json: Path = HS_HISTORY_JSON,
    api_key: Optional[str] = None,
    start_year: int = 2021,
    end_year: Optional[int] = None,
    http_get: Optional[Callable[[str], str]] = None,
) -> dict:
    """Fetch 5~6 years of monthly HS-code export histories for all 7 core Korean export sectors."""
    key = api_key if api_key is not None else load_data_go_kr_key()
    if not key:
        return {
            "ok": False,
            "error": "DATA_GO_KR_API_KEY가 .env에 설정되어 있지 않습니다. 공공데이터포털에서 '관세청_품목별 수출입실적 조회 서비스' 무료 인증키를 발급받아 .env에 추가해 주세요.",
        }

    sectors_out: Dict[str, dict] = {}
    latest_signals: Dict[str, dict] = {}
    latest_ym_all = ""

    for sec_id, info in EXPORT_SECTOR_HS_MAP.items():
        merged_by_ym: Dict[str, dict] = {}
        for hs in info["hs_codes"]:
            ok, msg, by_ym = fetch_hs_monthly_series(
                hs, api_key=key, start_year=start_year, end_year=end_year, http_get=http_get
            )
            if not ok:
                return {"ok": False, "error": msg, "partial_sectors": list(sectors_out.keys())}
            for ym, r in by_ym.items():
                cur = merged_by_ym.get(ym)
                if cur is None:
                    merged_by_ym[ym] = dict(r)
                else:
                    cur["exp_dlr"] += r["exp_dlr"]
                    cur["exp_wgt"] += r["exp_wgt"]
                    cur["imp_dlr"] += r["imp_dlr"]

        tl = compute_causal_sector_export_timeline(merged_by_ym)
        sectors_out[sec_id] = {
            "label": info["label"],
            "hs_codes": info["hs_codes"],
            "n_months": len(tl),
            "timeline": tl,
        }
        if tl:
            latest_signals[sec_id] = tl[-1]
            if tl[-1]["ym"] > latest_ym_all:
                latest_ym_all = tl[-1]["ym"]

    doc = {
        "ok": True,
        "generated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "latest_yymm": latest_ym_all,
        "latest_sector_signals": latest_signals,
        "sectors": sectors_out,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_json.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_json)
    return doc


def run_export_hs_backtest(
    hs_json: Path = HS_HISTORY_JSON,
    start_date: str = "2022-07-01",
    end_date: str = "2026-12-31",
) -> dict:
    """Strictly causal 4.5Y next-day OPEN backtest measuring alpha of HS-code export acceleration & peak-out guard."""
    if not hs_json.exists():
        return {"ok": False, "error": f"{hs_json} not found. Run with --fetch after setting DATA_GO_KR_API_KEY."}

    hdoc = json.loads(hs_json.read_text(encoding="utf-8"))
    sectors_data = hdoc.get("sectors") or {}

    from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals
    from earnings_surge_top_study import build_causal_earnings_improvement_panel, compute_causal_top_exhaustion_score
    from expand_kr_universe import load_expanded_kr_panel
    from sector_surge_study import build_four_surge_engines, build_sector_map, compute_causal_sector_outlook

    panel, meta = load_expanded_kr_panel()
    raw_fund = load_fundamentals("KR")
    fp = build_causal_fundamental_panel(panel, raw_fund)
    earn_p = build_causal_earnings_improvement_panel(panel, raw_fund)
    top_p = compute_causal_top_exhaustion_score(panel, earn_p, fp)
    smap = build_sector_map("KR", panel.symbols, meta)
    sctx = compute_causal_sector_outlook(panel, smap, fp)
    eng_m = build_four_surge_engines(panel, sctx, fp)

    # Map each symbol in KR 543 universe -> matching export sector_id (explicit symbol match first, then sector tag)
    sym_to_exp_sec: Dict[int, str] = {}
    for j, sym in enumerate(panel.symbols):
        matched = None
        for sid, info in EXPORT_SECTOR_HS_MAP.items():
            if sym in info["symbols"]:
                matched = sid
                break
        if matched is None:
            sec_nm = smap.get(sym, "")
            for sid, info in EXPORT_SECTOR_HS_MAP.items():
                if sec_nm in info["sector_tags"]:
                    matched = sid
                    break
        if matched and matched in sectors_data:
            sym_to_exp_sec[j] = matched

    # Evaluate 4 strategies on the exact export-linked universe (next-day OPEN, 20d/40d forward returns + 20d cooldown)
    buckets: Dict[str, Dict[str, List[float]]] = {
        "E0_차트+흑자_단독(수출미사용)": {"r10": [], "r20": [], "r40": []},
        "E1_수출가속_결합(SURGE/GROW)": {"r10": [], "r20": [], "r40": []},
        "E2_수출가속+단가방어(ASP>=-5%)": {"r10": [], "r20": [], "r40": []},
        "E3_수출피크아웃_회피(비부진)": {"r10": [], "r20": [], "r40": []},
        "X_수출피크아웃·부진_차단군(비교)": {"r10": [], "r20": [], "r40": []},
    }
    T, N = panel.close.shape
    last_trig = {k: np.full(N, -999, dtype=int) for k in buckets}

    for t in range(120, T - 41):
        d = panel.dates[t]
        if d < start_date or d > end_date:
            continue
        # Lookup strictly causal export signal per sector on date d
        sec_sig_today = {
            sid: lookup_causal_export_signal(sectors_data[sid].get("timeline") or [], d)
            for sid in sectors_data
        }
        for j, sid in sym_to_exp_sec.items():
            if not (np.isfinite(panel.close[t, j]) and panel.close[t, j] > 0):
                continue
            has_e = bool(earn_p["has_data"][t, j] > 0.5)
            prof = bool(earn_p["strict_profitable"][t, j] > 0.5) if has_e else True
            if not prof:
                continue
            ts = float(top_p["top_score"][t, j]) if np.isfinite(top_p["top_score"][t, j]) else 0.0
            if ts >= 45.0:
                continue
            hit = any(bool(eng_m[ek][t, j]) for ek in ("E1", "E2", "E3", "E4"))
            if not hit:
                continue
            entry = float(panel.open[t + 1, j])
            c10, c20, c40 = panel.close[t + 10, j], panel.close[t + 20, j], panel.close[t + 40, j]
            if not (np.isfinite(entry) and entry > 0 and np.isfinite(c10) and np.isfinite(c20) and np.isfinite(c40)):
                continue
            r10 = (c10 / entry - 1.0) * 100.0
            r20 = (c20 / entry - 1.0) * 100.0
            r40 = (c40 / entry - 1.0) * 100.0

            esig = sec_sig_today.get(sid)
            reg = esig["regime"] if esig else "NEUTRAL"
            asp = esig.get("asp_yoy_pct") if esig else None

            def _rec(bname: str) -> None:
                if t - last_trig[bname][j] >= 20:
                    buckets[bname]["r10"].append(r10)
                    buckets[bname]["r20"].append(r20)
                    buckets[bname]["r40"].append(r40)
                    last_trig[bname][j] = t

            _rec("E0_차트+흑자_단독(수출미사용)")
            if reg in ("SURGE_ACCEL", "STEADY_GROW"):
                _rec("E1_수출가속_결합(SURGE/GROW)")
                if asp is None or asp >= -5.0:
                    _rec("E2_수출가속+단가방어(ASP>=-5%)")
            if reg not in ("PEAK_OUT", "SLUMP"):
                _rec("E3_수출피크아웃_회피(비부진)")
            else:
                _rec("X_수출피크아웃·부진_차단군(비교)")

    summary = {}
    for k, vals in buckets.items():
        a10, a20, a40 = np.array(vals["r10"]), np.array(vals["r20"]), np.array(vals["r40"])
        summary[k] = {
            "n_signals": int(len(a20)),
            "avg_10d_pct": round(float(np.mean(a10)), 2) if len(a10) else 0.0,
            "win_10d_pct": round(float(np.mean(a10 > 0) * 100.0), 1) if len(a10) else 0.0,
            "avg_20d_pct": round(float(np.mean(a20)), 2) if len(a20) else 0.0,
            "win_20d_pct": round(float(np.mean(a20 > 0) * 100.0), 1) if len(a20) else 0.0,
            "avg_40d_pct": round(float(np.mean(a40)), 2) if len(a40) else 0.0,
            "win_40d_pct": round(float(np.mean(a40 > 0) * 100.0), 1) if len(a40) else 0.0,
        }

    res = {
        "ok": True,
        "generated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "period": f"{start_date} ~ {end_date}",
        "n_export_linked_symbols": len(sym_to_exp_sec),
        "summary": summary,
    }
    BACKTEST_JSON.parent.mkdir(parents=True, exist_ok=True)
    BACKTEST_JSON.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    BACKTEST_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    md_lines = [
        "# 관세청 HS코드 월별 수출 가속도 · 4.5년 무누수 백테스트 보고서 (PAPER ONLY)",
        "",
        f"- 생성 시각: `{res['generated_at_kst']}`",
        f"- 검증 구간: `{res['period']}` (익일 시가 체결 · 익월 15일 발표 시차 적용 · 수출 직결 `{len(sym_to_exp_sec)}`종목)",
        "",
        "| 전략 | 표본수 | 10일 평균 | 10일 승률 | 20일 평균 | 20일 승률 | 40일 평균 | 40일 승률 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for k, s in summary.items():
        md_lines.append(
            f"| `{k}` | {s['n_signals']} | {s['avg_10d_pct']:+.2f}% | {s['win_10d_pct']:.1f}% | "
            f"{s['avg_20d_pct']:+.2f}% | {s['win_20d_pct']:.1f}% | {s['avg_40d_pct']:+.2f}% | {s['win_40d_pct']:.1f}% |"
        )
    md_lines.append("")
    md_lines.append("> ※ 본 검증은 과거 오프라인 백테스트(PAPER ONLY)이며 향후 실제 수익을 보장하지 않습니다.")
    (BACKTEST_REPORT_DIR / "report.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description="Korea Customs HS-Code Export Collector & Causal Backtest (PAPER ONLY)")
    ap.add_argument("--fetch", action="store_true", help="Fetch 2021~current monthly HS export history using DATA_GO_KR_API_KEY")
    ap.add_argument("--backtest", action="store_true", help="Run 4.5y strictly causal backtest on cached HS export data")
    ap.add_argument("--start-year", type=int, default=2021)
    args = ap.parse_args()

    if not args.fetch and not args.backtest:
        ap.print_help()
        return 0

    if args.fetch:
        r_f = fetch_all_hs_monthly_history(start_year=args.start_year)
        if not r_f.get("ok"):
            print(f"[ERROR] {r_f.get('error')}")
            return 1
        print(f"[OK] Fetched HS monthly history through {r_f.get('latest_yymm')} ({len(r_f.get('sectors') or {})} sectors)")

    if args.backtest:
        r_b = run_export_hs_backtest()
        if not r_b.get("ok"):
            print(f"[ERROR] {r_b.get('error')}")
            return 1
        print(json.dumps(r_b["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
