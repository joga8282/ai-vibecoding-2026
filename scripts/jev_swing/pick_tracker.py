"""Pick Tracker: 1-Month Real-Time Recommendation Tracker & High-Return Pattern Extractor (PAPER ONLY).

Tracks EVERY stock recommended across our 3 daily radars:
  - `SURGE`     : Profitable + Earnings-Improving 4-Engine Surge Radar (`earnings_top_study.json`)
  - `ROTATION`  : Leader-to-Laggard Un-Surged Rotation Picks (`rotation_prelaunch_latest.json`)
  - `PRELAUNCH` : Tightly Coiled Tomorrow Pre-Launch Picks (`rotation_prelaunch_latest.json`)

For each recorded pick, stores its exact entry-time features (`tier`, `sector`, `engines`,
`eff_sector_score`, `overheat_score`, `top_score`, `box20_pct`, `news_score`, `profit_yoy_pct`),
automatically grades strictly causal forward outcomes (`1d`, `3d`, `5d`, `10d`, `20d` returns +
`MFE` peak upside + `MAE` max drawdown) as each trading day's confirmed bar arrives, and extracts
the highest-return feature combinations after 1 month (20 trading days, ~400~600 picks)!

Safety Boundaries (AGENTS.md):
  - Strictly causal (<= t) & PAPER ONLY. Isolated under `.ai-observer/studies/jev-swing/pick-tracker/`.
  - Never modifies `app/`, `data/`, `.env`, frozen `champion-paper/`, or live order locks.
  - Never guarantees future returns.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from champion_paper import CHAMP_INCOMING_DIR, _load_expanded_panel, _load_incoming_updates  # noqa: E402
from data import MarketPanel  # noqa: E402
from paper_swing import append_daily_bars_to_panel  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
PICK_TRACKER_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "pick-tracker"
PICKS_LEDGER_JSONL = PICK_TRACKER_DIR / "picks_ledger.jsonl"
PICKS_SUMMARY_JSON = PICK_TRACKER_DIR / "picks_summary.json"
EARNINGS_TOP_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261222-earnings-top-v1" / "earnings_top_study.json"
ROTATION_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3" / "rotation_prelaunch_latest.json"

TARGET_1M_PICKS = 400


def _load_jsonl(path: Path) -> List[dict]:
    if not path.exists():
        return []
    rows: List[dict] = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            rows.append(json.loads(ln))
        except Exception:
            continue
    return rows


def _save_jsonl(path: Path, rows: List[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""), encoding="utf-8")
    tmp.replace(path)


def _save_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _blank_pick_record(
    market: str,
    as_of: str,
    source: str,
    symbol: str,
    name: str,
    ref_close: float,
    **meta: object,
) -> dict:
    return {
        "id": f"{market}:{as_of}:{source}:{symbol}",
        "market": market,
        "date": as_of,
        "pick_source": source,  # SURGE | ROTATION | PRELAUNCH
        "symbol": symbol,
        "name": name,
        "ref_close": round(float(ref_close), 4),
        "tier": str(meta.get("tier") or ""),
        "sector": str(meta.get("sector") or ""),
        "engines": str(meta.get("engines") or source),
        "eff_sector_score": meta.get("eff_sector_score"),
        "overheat_score": meta.get("overheat_score"),
        "top_score": meta.get("top_score"),
        "box20_pct": meta.get("box20_pct"),
        "news_score": int(meta.get("news_score") or 0),
        "profit_yoy_pct": meta.get("profit_yoy_pct"),
        "vol_ratio": meta.get("vol_ratio"),
        "ret_1d_pct": None,
        "ret_3d_pct": None,
        "ret_5d_pct": None,
        "ret_10d_pct": None,
        "ret_20d_pct": None,
        "mfe_5d_pct": None,
        "mae_5d_pct": None,
        "mfe_10d_pct": None,
        "mae_10d_pct": None,
        "graded_1d": False,
        "graded_3d": False,
        "graded_5d": False,
        "graded_10d": False,
        "graded_20d": False,
        "recorded_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
    }


def collect_current_radar_picks(
    surge_json: Path = EARNINGS_TOP_JSON,
    rotation_json: Path = ROTATION_JSON,
    top_surge: int = 10,
    top_rot: int = 8,
    top_pre: int = 8,
) -> List[dict]:
    """Read current KR & US radar outputs into normalized Pick Tracker records (no future info)."""
    out: List[dict] = []

    if surge_json.exists():
        try:
            sd = json.loads(surge_json.read_text(encoding="utf-8"))
            for mkt in ("KR", "US"):
                mo = (sd.get("markets") or {}).get(mkt) or {}
                as_of = str(mo.get("as_of_date") or sd.get("as_of_date") or "")
                if not as_of:
                    continue
                for c in (mo.get("candidates") or [])[:top_surge]:
                    if c.get("bad_news_block"):
                        continue
                    px = float(c.get("close") or 0.0)
                    if px <= 0.0:
                        continue
                    out.append(
                        _blank_pick_record(
                            market=mkt,
                            as_of=as_of,
                            source="SURGE",
                            symbol=str(c["symbol"]),
                            name=str(c.get("name") or c["symbol"]),
                            ref_close=px,
                            tier=c.get("tier"),
                            sector=c.get("sector"),
                            engines=c.get("engines"),
                            eff_sector_score=c.get("eff_sector_score") or c.get("sector_score"),
                            overheat_score=c.get("overheat_score"),
                            top_score=c.get("top_score"),
                            box20_pct=None,
                            news_score=c.get("news_score") or 0,
                            profit_yoy_pct=c.get("profit_yoy_pct"),
                            vol_ratio=c.get("vol_ratio_3d"),
                        )
                    )
        except Exception:
            pass

    if rotation_json.exists():
        try:
            rd = json.loads(rotation_json.read_text(encoding="utf-8"))
            for mkt in ("KR", "US"):
                mo = (rd.get("markets") or {}).get(mkt) or {}
                as_of = str(mo.get("as_of_date") or "")
                if not as_of:
                    continue
                for src, key, lim in (("ROTATION", "rotation_laggards", top_rot), ("PRELAUNCH", "prelaunch_coiled", top_pre)):
                    for c in (mo.get(key) or [])[:lim]:
                        px = float(c.get("close") or 0.0)
                        if px <= 0.0:
                            continue
                        out.append(
                            _blank_pick_record(
                                market=mkt,
                                as_of=as_of,
                                source=src,
                                symbol=str(c["symbol"]),
                                name=str(c.get("name") or c["symbol"]),
                                ref_close=px,
                                tier=c.get("tier"),
                                sector=c.get("sector"),
                                engines=src,
                                eff_sector_score=None,
                                overheat_score=c.get("overheat_score"),
                                top_score=c.get("top_score"),
                                box20_pct=c.get("box20_pct"),
                                news_score=0,
                                profit_yoy_pct=c.get("profit_yoy_pct"),
                                vol_ratio=c.get("vol_ratio"),
                            )
                        )
        except Exception:
            pass

    # Also capture US->KR Morning Chart-Bottom Top 3 Leader Bridge picks for 1-month hit-rate tracking
    bridge_json = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3" / "us_to_kr_morning_bridge.json"
    if bridge_json.exists() and surge_json == EARNINGS_TOP_JSON:
        try:
            bd = json.loads(bridge_json.read_text(encoding="utf-8"))
            as_of = str(bd.get("kr_as_of_date") or "")
            if as_of:
                for c in (bd.get("top3_leaders") or [])[:3]:
                    if c.get("bad_news_block"):
                        continue
                    px = float(c.get("close") or 0.0)
                    if px <= 0.0:
                        continue
                    out.append(
                        _blank_pick_record(
                            market="KR",
                            as_of=as_of,
                            source="MORNING_BRIDGE",
                            symbol=str(c["symbol"]),
                            name=str(c.get("name") or c["symbol"]),
                            ref_close=px,
                            tier=c.get("tier"),
                            sector=c.get("kr_sector"),
                            engines="MORNING_BRIDGE",
                            eff_sector_score=None,
                            overheat_score=c.get("overheat_score"),
                            top_score=c.get("top_score"),
                            box20_pct=c.get("box20_pct"),
                            news_score=c.get("news_score") or 0,
                            profit_yoy_pct=c.get("profit_yoy_pct"),
                            vol_ratio=c.get("vol_ratio_3d_max"),
                        )
                    )
        except Exception:
            pass

    return out


def grade_pick_outcomes(rows: List[dict], panels_by_market: Dict[str, MarketPanel]) -> int:
    """Strictly causal forward grading for 1d/3d/5d/10d/20d returns + 5d/10d MFE (peak upside) & MAE."""
    d_idx = {mk: {d: i for i, d in enumerate(p.dates)} for mk, p in panels_by_market.items()}
    s_idx = {mk: {s: j for j, s in enumerate(p.symbols)} for mk, p in panels_by_market.items()}
    graded = 0

    for r in rows:
        if r.get("graded_20d"):
            continue
        mk = r.get("market")
        if mk not in panels_by_market:
            continue
        p = panels_by_market[mk]
        t = d_idx[mk].get(r.get("date"))
        j = s_idx[mk].get(r.get("symbol"))
        if t is None or j is None:
            continue
        ref = float(r.get("ref_close") or 0.0)
        if ref <= 0.0:
            continue

        changed = False
        for h_days, rk, gk in (
            (1, "ret_1d_pct", "graded_1d"),
            (3, "ret_3d_pct", "graded_3d"),
            (5, "ret_5d_pct", "graded_5d"),
            (10, "ret_10d_pct", "graded_10d"),
            (20, "ret_20d_pct", "graded_20d"),
        ):
            if not r.get(gk) and t + h_days < p.n_days:
                cx = float(p.close[t + h_days, j])
                if np.isfinite(cx) and cx > 0.0:
                    r[rk] = round((cx / ref - 1.0) * 100.0, 2)
                    r[gk] = True
                    changed = True
                    if h_days in (5, 10):
                        hi_sl = p.high[t + 1 : t + h_days + 1, j]
                        lo_sl = p.low[t + 1 : t + h_days + 1, j]
                        if np.any(np.isfinite(hi_sl)):
                            r[f"mfe_{h_days}d_pct"] = round((float(np.nanmax(hi_sl)) / ref - 1.0) * 100.0, 2)
                        if np.any(np.isfinite(lo_sl)):
                            r[f"mae_{h_days}d_pct"] = round((float(np.nanmin(lo_sl)) / ref - 1.0) * 100.0, 2)
        if changed:
            graded += 1
    return graded


def extract_high_return_patterns(rows: List[dict], min_samples: int = 3) -> dict:
    """Rank recommendation sources & feature filters by realized forward return & MFE (peak upside)."""
    def _agg(sub: List[dict], label: str) -> Optional[dict]:
        # Prefer 5d -> 3d -> 1d horizon depending on how many days have elapsed so far!
        r1 = [float(x["ret_1d_pct"]) for x in sub if x.get("ret_1d_pct") is not None]
        r3 = [float(x["ret_3d_pct"]) for x in sub if x.get("ret_3d_pct") is not None]
        r5 = [float(x["ret_5d_pct"]) for x in sub if x.get("ret_5d_pct") is not None]
        r10 = [float(x["ret_10d_pct"]) for x in sub if x.get("ret_10d_pct") is not None]
        mfe5 = [float(x["mfe_5d_pct"]) for x in sub if x.get("mfe_5d_pct") is not None]
        mfe10 = [float(x["mfe_10d_pct"]) for x in sub if x.get("mfe_10d_pct") is not None]
        mae5 = [float(x["mae_5d_pct"]) for x in sub if x.get("mae_5d_pct") is not None]
        primary = r5 if len(r5) >= min_samples else (r3 if len(r3) >= min_samples else r1)
        if len(primary) < min_samples:
            return None
        horizon_lbl = "5d" if primary is r5 else ("3d" if primary is r3 else "1d")
        return {
            "pattern": label,
            "n_total": len(sub),
            "n_graded": len(primary),
            "horizon": horizon_lbl,
            "avg_ret_pct": round(float(np.mean(primary)), 2),
            "win_rate_pct": round(float(np.mean([v > 0 for v in primary])) * 100.0, 1),
            "avg_1d_pct": round(float(np.mean(r1)), 2) if r1 else None,
            "avg_5d_pct": round(float(np.mean(r5)), 2) if r5 else None,
            "avg_10d_pct": round(float(np.mean(r10)), 2) if r10 else None,
            "avg_mfe_5d_pct": round(float(np.mean(mfe5)), 2) if mfe5 else None,
            "avg_mae_5d_pct": round(float(np.mean(mae5)), 2) if mae5 else None,
            "avg_mfe_10d_pct": round(float(np.mean(mfe10)), 2) if mfe10 else None,
        }

    # Candidate feature predicates to test for highest realized return!
    buckets: Dict[str, List[dict]] = {}
    for r in rows:
        mk = str(r.get("market") or "")
        src = str(r.get("pick_source") or "")
        tier = str(r.get("tier") or "")
        eng = str(r.get("engines") or "")
        buckets.setdefault(f"[{mk}] {src}", []).append(r)
        if tier:
            buckets.setdefault(f"[{mk}] 티어:{tier}", []).append(r)
            buckets.setdefault(f"[{mk}] {src}+{tier}", []).append(r)
        if eng and eng != src:
            buckets.setdefault(f"[{mk}] 엔진:{eng}", []).append(r)
        if int(r.get("news_score") or 0) >= 8:
            buckets.setdefault(f"[{mk}] 호재속보(+8↑)", []).append(r)
        if r.get("eff_sector_score") is not None and float(r["eff_sector_score"]) >= 70.0:
            buckets.setdefault(f"[{mk}] 테마열기70↑", []).append(r)
        if r.get("overheat_score") is not None and float(r["overheat_score"]) < 45.0:
            buckets.setdefault(f"[{mk}] 저과열(<45)", []).append(r)
        if r.get("box20_pct") is not None and float(r["box20_pct"]) <= 14.0:
            buckets.setdefault(f"[{mk}] 초압축박스(<=14%)", []).append(r)
        if r.get("profit_yoy_pct") is not None and float(r["profit_yoy_pct"]) >= 50.0:
            buckets.setdefault(f"[{mk}] 고성장실적(+50%↑)", []).append(r)
        if r.get("top_score") is not None and float(r["top_score"]) < 25.0:
            buckets.setdefault(f"[{mk}] 초입꼭지(<25)", []).append(r)

    ranked = [m for k, sub in buckets.items() if (m := _agg(sub, k)) is not None]
    ranked.sort(key=lambda x: (x["avg_ret_pct"], x["win_rate_pct"], x["n_graded"]), reverse=True)

    # Top individual winning picks so far
    winners = sorted(
        [r for r in rows if (r.get("ret_5d_pct") is not None or r.get("ret_1d_pct") is not None)],
        key=lambda x: float(x["ret_5d_pct"] if x.get("ret_5d_pct") is not None else x["ret_1d_pct"]),
        reverse=True,
    )
    top_winners = [
        {
            "market": w["market"],
            "date": w["date"],
            "source": w["pick_source"],
            "name": w["name"],
            "symbol": w["symbol"],
            "ret_1d_pct": w.get("ret_1d_pct"),
            "ret_5d_pct": w.get("ret_5d_pct"),
            "mfe_5d_pct": w.get("mfe_5d_pct"),
        }
        for w in winners[:8]
    ]

    uniq_dates = sorted({str(r.get("date") or "") for r in rows if r.get("date")})
    return {
        "updated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "total_picks": len(rows),
        "unique_dates": len(uniq_dates),
        "date_range": [uniq_dates[0], uniq_dates[-1]] if uniq_dates else [],
        "graded_1d": sum(1 for r in rows if r.get("graded_1d")),
        "graded_5d": sum(1 for r in rows if r.get("graded_5d")),
        "graded_10d": sum(1 for r in rows if r.get("graded_10d")),
        "top_patterns": ranked[:12],
        "top_winners": top_winners,
    }


def run_pick_tracker(
    tracker_dir: Path = PICK_TRACKER_DIR,
    incoming_dir: Path = CHAMP_INCOMING_DIR,
    surge_json: Path = EARNINGS_TOP_JSON,
    rotation_json: Path = ROTATION_JSON,
    panels_override: Optional[Dict[str, MarketPanel]] = None,
) -> dict:
    """Idempotently record current radar picks, grade all elapsed forward horizons, and rank winning patterns."""
    ledger_p = tracker_dir / "picks_ledger.jsonl"
    summary_p = tracker_dir / "picks_summary.json"
    rows = _load_jsonl(ledger_p)
    by_id = {r["id"]: r for r in rows if "id" in r}

    new_picks = collect_current_radar_picks(surge_json=surge_json, rotation_json=rotation_json)
    added = 0
    for rec in new_picks:
        if rec["id"] not in by_id:
            by_id[rec["id"]] = rec
            rows.append(rec)
            added += 1

    panels_map: Dict[str, MarketPanel] = {}
    for mk in ("KR", "US"):
        if panels_override and mk in panels_override:
            panels_map[mk] = panels_override[mk]
        else:
            p, _ = _load_expanded_panel(mk)
            if incoming_dir and incoming_dir.exists():
                try:
                    inc = _load_incoming_updates(mk, p.dates[-1], incoming_dir)
                    if inc:
                        p = append_daily_bars_to_panel(p, inc)
                except Exception:
                    pass
            panels_map[mk] = p

    graded_now = grade_pick_outcomes(rows, panels_map)
    summary = extract_high_return_patterns(rows, min_samples=2)
    _save_jsonl(ledger_p, rows)
    _save_json(summary_p, summary)
    return {
        "ok": True,
        "added_picks": added,
        "graded_now": graded_now,
        "total_picks": len(rows),
        "summary": summary,
    }


def format_pick_tracker_telegram(tracker_dir: Path = PICK_TRACKER_DIR, compact: bool = False) -> str:
    """Format 1-month high-return pattern discovery report for `/picks` or compact footer."""
    sp = tracker_dir / "picks_summary.json"
    if not sp.exists():
        return "📈 추천종목 1개월 추적기(`Pick Tracker`)가 아직 초기화되지 않았습니다."
    sm = json.loads(sp.read_text(encoding="utf-8"))
    tot = int(sm.get("total_picks") or 0)
    ud = int(sm.get("unique_dates") or 0)
    g1 = int(sm.get("graded_1d") or 0)
    g5 = int(sm.get("graded_5d") or 0)

    if compact:
        return f"• 추천종목 추적(1달): {ud}/20일 · {tot}/{TARGET_1M_PICKS}건 취합 (채점 1일 {g1}건 / 5일 {g5}건 · /picks)"

    lines = [
        "📈 [추천종목 1개월 고상승률 패턴 추적기 (Pick Tracker · PAPER)]",
        f"• 취합 진척: {ud}/20거래일 · 총 {tot}/{TARGET_1M_PICKS}건 (1일 채점 {g1}건 · 5일 채점 {g5}건 · 10일 채점 {int(sm.get('graded_10d') or 0)}건)",
    ]
    pats = sm.get("top_patterns") or []
    if pats:
        lines.append("")
        lines.append("🏆 [현재 고상승률 조건 랭킹 TOP 6]")
        for idx, p in enumerate(pats[:6], start=1):
            mfe_s = f" · 최고 {p['avg_mfe_5d_pct']:+.1f}%" if p.get("avg_mfe_5d_pct") is not None else ""
            lines.append(
                f"{idx}) {p['pattern']} ({p['n_graded']}건·{p['horizon']}): 평균 {p['avg_ret_pct']:+.2f}% · 승률 {p['win_rate_pct']:.0f}%{mfe_s}"
            )
    wins = sm.get("top_winners") or []
    if wins:
        lines.append("")
        lines.append("🔥 [추적 종목 상승률 상위 TOP 5]")
        for w in wins[:5]:
            ret_v = w["ret_5d_pct"] if w.get("ret_5d_pct") is not None else w.get("ret_1d_pct")
            h_lbl = "5일" if w.get("ret_5d_pct") is not None else "1일"
            lines.append(f"• [{w['market']}·{w['source']}] {w['name']}({w['symbol']}) {w['date']} → {h_lbl} {ret_v:+.2f}%")
    lines.append("")
    lines.append("※ 1달(20거래일) 누적 후 최고 상승률 조합을 다음 달 필터에 자동 제안합니다 (PAPER 전용).")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="JEV Pick Tracker (1-Month High-Return Pattern Discovery, PAPER ONLY)")
    ap.add_argument("--status", action="store_true", help="Print Telegram-ready Pick Tracker report")
    args = ap.parse_args()
    if args.status:
        print(format_pick_tracker_telegram(PICK_TRACKER_DIR, compact=False))
    else:
        res = run_pick_tracker()
        print(json.dumps({k: v for k, v in res.items() if k != "summary"}, ensure_ascii=False, indent=2))
        print("\n" + format_pick_tracker_telegram(PICK_TRACKER_DIR, compact=False))
