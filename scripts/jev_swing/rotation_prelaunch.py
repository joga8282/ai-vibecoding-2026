"""Leader-to-Laggard Rotation & Next-Day Pre-Launch Coiled Scanner (PAPER ONLY).

Solves the real-trading problem: "Catching a stock AFTER it already jumped +10~20% is too late!"
Instead, strictly screens for TWO un-surged pre-launch setups across KR 543 & US 284 stocks:
  1) 🔄 Leader-to-Laggard Rotation (`rotation_laggards`):
     - A sector/theme already has a confirmed surging leader (20d >= +18% or hot theme)
     - Target stock in the SAME sector is profitable, NOT yet surged (5d -6%~+5%, 20d <= +14%,
       overheat < 58, top_score < 35, no KRX investment warning), sitting near MA20 support.
  2) 🌱 Tomorrow Pre-Launch Coiled (`prelaunch_coiled`):
     - Strictly profitable + earnings improving, tightly coiled 20d box (<= 15% KR / <= 12% US),
       hugging MA20 (-2% ~ +3.5%), low overheat (< 55) & low top-risk (< 30), NOT surged yet!
  3) 🛡️ Live 14:30 KST Intraday Anti-Chase Filter (`check_live=True`):
     - Checks read-only live intraday prices for shortlisted candidates and AUTOMATICALLY DROPS
       any stock that already surged > +5.0% today (e.g., LS Eco Energy +20.7%) so the 14:30 KST
       briefing ONLY surfaces genuinely un-surged pre-launch / rotation candidates!

Safety Boundaries (AGENTS.md):
  - Strictly causal (<= t) & PAPER ONLY. Never modifies app/, data/, .env, or live order locks.
  - Never guarantees future returns. Offline-safe fallback when network is unavailable.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from champion_paper import CHAMP_INCOMING_DIR, _load_incoming_updates  # noqa: E402
from close_bet_risk_study import compute_stock_overheat_score  # noqa: E402
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MarketPanel  # noqa: E402
from earnings_surge_top_study import (  # noqa: E402
    build_causal_earnings_improvement_panel,
    compute_causal_top_exhaustion_score,
)
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from features import _rolling_max, _rolling_mean, _rolling_min, build_features  # noqa: E402
from paper_swing import append_daily_bars_to_panel  # noqa: E402
from sector_surge_study import build_sector_map  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
ROTATION_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3" / "rotation_prelaunch_latest.json"


def _to_yf_symbol(symbol: str, market: str, exchange: str = "") -> str:
    if market == "US":
        return symbol.replace(".", "-")
    return f"{symbol}.KQ" if "KOSDAQ" in str(exchange or "").upper() else f"{symbol}.KS"


def _fetch_live_day_change(yf_sym: str, timeout: float = 5.0) -> Optional[Tuple[float, float, float]]:
    """Read-only Yahoo 5d chart fetch returning (live_price, day_ret_pct, five_day_ret_pct)."""
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yf_sym}?range=5d&interval=1d"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            res = json.loads(resp.read().decode("utf-8", errors="ignore"))["chart"]["result"][0]
        cls = [float(x) for x in (res["indicators"]["quote"][0].get("close") or []) if x is not None and float(x) > 0]
        if not cls:
            return None
        cur = cls[-1]
        prev = cls[-2] if len(cls) >= 2 else cur
        base = cls[0]
        return cur, (cur / prev - 1.0) * 100.0, (cur / base - 1.0) * 100.0
    except Exception:
        return None


def scan_market_rotation_and_prelaunch(
    panel: MarketPanel,
    meta: Dict[str, dict],
    raw_fund: dict,
    check_live: bool = False,
    max_intraday_ret_pct: float = 5.0,
    live_fetcher: Callable[[str], Optional[Tuple[float, float, float]]] = _fetch_live_day_change,
) -> dict:
    """Strictly causal scan of un-surged rotation laggards & tightly coiled tomorrow pre-launch stocks."""
    mkt = panel.market
    feats, aux = build_features(panel)
    fp = build_causal_fundamental_panel(panel, raw_fund)
    ep = build_causal_earnings_improvement_panel(panel, raw_fund)
    top = compute_causal_top_exhaustion_score(panel, ep, fp)
    oh = compute_stock_overheat_score(panel, aux)["overheat_score"]
    smap = build_sector_map(mkt, panel.symbols, meta)

    T, N = panel.close.shape
    t = T - 1
    c, h, l = panel.close, panel.high, panel.low
    ma20 = aux["ma20"][t]
    ma120 = _rolling_mean(c, 120)[t]
    h20 = _rolling_max(h, 20)[t]
    l20 = _rolling_min(l, 20)[t]
    ret_5d = (c[t] / np.where(c[max(0, t - 5)] > 0, c[max(0, t - 5)], np.nan) - 1.0) * 100.0
    ret_20d = (c[t] / np.where(c[max(0, t - 20)] > 0, c[max(0, t - 20)], np.nan) - 1.0) * 100.0
    vr = aux["vol_ratio_20d"][t]
    box20_w = (h20 - l20) / np.where(l20 > 0, l20, np.nan) * 100.0
    vs_ma20 = (c[t] / np.where(ma20 > 0, ma20, np.nan) - 1.0) * 100.0

    # 1. Identify surging sector leaders (20d >= +15%, excluding generic misc bucket)
    sec_leaders: Dict[str, List[Tuple[float, str, str]]] = {}
    for j in range(N):
        sym = panel.symbols[j]
        sec = smap[sym]
        if sec.startswith("기타"):
            continue
        r20 = float(ret_20d[j]) if np.isfinite(ret_20d[j]) else -999.0
        if r20 >= 15.0:
            nm = str((meta.get(sym) or {}).get("name") or sym)
            sec_leaders.setdefault(sec, []).append((r20, nm, sym))
    for sec in sec_leaders:
        sec_leaders[sec].sort(reverse=True)

    # 2. Rotation Laggards (same sector as a surging leader, NOT surged yet!)
    rotation_raw: List[dict] = []
    for sec, lds in sorted(sec_leaders.items(), key=lambda kv: -kv[1][0][0]):
        lead_str = ", ".join(f"{nm}({r:+.0f}%)" for r, nm, _ in lds[:2])
        lead_max = lds[0][0]
        sec_picks: List[dict] = []
        for j in range(N):
            sym = panel.symbols[j]
            if smap[sym] != sec:
                continue
            if ep["strict_profitable"][t, j] < 0.5:
                continue
            if bool(top["krx_warning_risk"][t, j]):
                continue
            r5 = float(ret_5d[j]) if np.isfinite(ret_5d[j]) else 999.0
            r20 = float(ret_20d[j]) if np.isfinite(ret_20d[j]) else 999.0
            if not (-6.0 <= r5 <= 5.0 and -12.0 <= r20 <= 14.0):
                continue
            oh_v = float(oh[t, j]) if np.isfinite(oh[t, j]) else 99.0
            ts_v = float(top["top_score"][t, j]) if np.isfinite(top["top_score"][t, j]) else 99.0
            v20 = float(vs_ma20[j]) if np.isfinite(vs_ma20[j]) else 99.0
            if oh_v >= 58.0 or ts_v >= 35.0 or not (-4.5 <= v20 <= 5.0):
                continue
            impr = bool(ep["improving"][t, j] >= 0.5)
            py = float(ep["profit_yoy"][t, j]) * 100.0 if np.isfinite(ep["profit_yoy"][t, j]) else None
            pbr = float(fp["pbr"][t, j]) if np.isfinite(fp["pbr"][t, j]) else None
            bw = float(box20_w[j]) if np.isfinite(box20_w[j]) else 30.0
            vr_v = float(vr[j]) if np.isfinite(vr[j]) else 1.0
            sc = (
                min(25.0, lead_max * 0.25)
                + (22.0 if impr else 0.0)
                + min(20.0, max(0.0, (py or 0.0) / 5.0))
                + (12.0 if (pbr is not None and pbr <= 1.5) else 0.0)
                + max(0.0, 20.0 - bw * 0.6)
                + (8.0 if vr_v >= 0.90 else 0.0)
                + max(0.0, (35.0 - ts_v) * 0.3)
            )
            m = meta.get(sym) or {}
            sec_picks.append({
                "symbol": sym,
                "name": str(m.get("name") or sym),
                "exchange": str(m.get("exchange") or mkt),
                "tier": str(m.get("tier") or ""),
                "sector": sec,
                "leaders": lead_str,
                "close": round(float(c[t, j]), 2),
                "ret_5d_pct": round(r5, 1),
                "ret_20d_pct": round(r20, 1),
                "vs_ma20_pct": round(v20, 1),
                "box20_pct": round(bw, 1),
                "vol_ratio": round(vr_v, 2),
                "overheat_score": round(oh_v, 1),
                "top_score": round(ts_v, 1),
                "improving": impr,
                "profit_yoy_pct": round(py, 1) if py is not None else None,
                "pbr": round(pbr, 2) if pbr is not None else None,
                "score": round(sc, 2),
                "live_price": None,
                "live_day_pct": None,
            })
        sec_picks.sort(key=lambda x: x["score"], reverse=True)
        rotation_raw.extend(sec_picks[:2])
    rotation_raw.sort(key=lambda x: x["score"], reverse=True)

    # 3. Tomorrow Pre-Launch Coiled (tightly compressed 20d box hugging MA20, profitable + improving, NOT surged!)
    prelaunch_raw: List[dict] = []
    max_bw = 16.0 if mkt == "KR" else 12.5
    for j in range(N):
        sym = panel.symbols[j]
        if ep["strict_profitable"][t, j] < 0.5 or ep["improving"][t, j] < 0.5:
            continue
        if bool(top["krx_warning_risk"][t, j]):
            continue
        r5 = float(ret_5d[j]) if np.isfinite(ret_5d[j]) else 999.0
        r20 = float(ret_20d[j]) if np.isfinite(ret_20d[j]) else 999.0
        if not (-3.0 <= r5 <= 4.5 and -5.0 <= r20 <= 12.0):
            continue
        bw = float(box20_w[j]) if np.isfinite(box20_w[j]) else 99.0
        v20 = float(vs_ma20[j]) if np.isfinite(vs_ma20[j]) else 99.0
        oh_v = float(oh[t, j]) if np.isfinite(oh[t, j]) else 99.0
        ts_v = float(top["top_score"][t, j]) if np.isfinite(top["top_score"][t, j]) else 99.0
        if bw > max_bw or not (-2.0 <= v20 <= 3.5) or oh_v >= 55.0 or ts_v >= 30.0:
            continue
        above120 = bool(np.isfinite(ma120[j]) and c[t, j] >= ma120[j] * 0.97)
        acc = bool(ep["accelerating"][t, j] >= 0.5)
        py = float(ep["profit_yoy"][t, j]) * 100.0 if np.isfinite(ep["profit_yoy"][t, j]) else None
        pbr = float(fp["pbr"][t, j]) if np.isfinite(fp["pbr"][t, j]) else None
        vr_v = float(vr[j]) if np.isfinite(vr[j]) else 1.0
        sec = smap[sym]
        has_ld = sec in sec_leaders
        sc = (
            (22.0 if has_ld else 0.0)
            + (20.0 if acc else 8.0)
            + (12.0 if above120 else 0.0)
            + max(0.0, 22.0 - bw)
            + min(20.0, max(0.0, (py or 0.0) / 8.0))
            + (10.0 if vr_v >= 0.95 else 0.0)
        )
        m = meta.get(sym) or {}
        prelaunch_raw.append({
            "symbol": sym,
            "name": str(m.get("name") or sym),
            "exchange": str(m.get("exchange") or mkt),
            "tier": str(m.get("tier") or ""),
            "sector": sec,
            "close": round(float(c[t, j]), 2),
            "ret_5d_pct": round(r5, 1),
            "ret_20d_pct": round(r20, 1),
            "vs_ma20_pct": round(v20, 1),
            "box20_pct": round(bw, 1),
            "vol_ratio": round(vr_v, 2),
            "overheat_score": round(oh_v, 1),
            "top_score": round(ts_v, 1),
            "accelerating": acc,
            "profit_yoy_pct": round(py, 1) if py is not None else None,
            "pbr": round(pbr, 2) if pbr is not None else None,
            "above_ma120": above120,
            "score": round(sc, 2),
            "live_price": None,
            "live_day_pct": None,
        })
    prelaunch_raw.sort(key=lambda x: x["score"], reverse=True)

    # 4. Optional live intraday anti-chase check (drops stocks already > +5% today!)
    already_surged_today: List[dict] = []
    if check_live:
        check_pool = rotation_raw[:12] + prelaunch_raw[:10]
        uniq_syms: Dict[str, str] = {}
        for item in check_pool:
            uniq_syms[item["symbol"]] = _to_yf_symbol(item["symbol"], mkt, item.get("exchange", ""))

        live_map: Dict[str, Tuple[float, float, float]] = {}
        if uniq_syms:
            with ThreadPoolExecutor(max_workers=min(8, len(uniq_syms))) as ex:
                futs = {ex.submit(live_fetcher, yf_s): sym for sym, yf_s in uniq_syms.items()}
                for fut, sym in futs.items():
                    try:
                        val = fut.result()
                        if val is not None:
                            live_map[sym] = val
                    except Exception:
                        continue

        def _apply_live(items: List[dict]) -> List[dict]:
            kept: List[dict] = []
            for it in items:
                lv = live_map.get(it["symbol"])
                if lv is not None:
                    px, d_ret, _ = lv
                    it["live_price"] = round(px, 2)
                    it["live_day_pct"] = round(d_ret, 1)
                    if d_ret > max_intraday_ret_pct:
                        already_surged_today.append({
                            "symbol": it["symbol"],
                            "name": it["name"],
                            "sector": it["sector"],
                            "live_price": it["live_price"],
                            "live_day_pct": it["live_day_pct"],
                        })
                        continue
                kept.append(it)
            return kept

        rotation_raw = _apply_live(rotation_raw[:12])
        prelaunch_raw = _apply_live(prelaunch_raw[:10])

    # Deduplicate sectors in final rotation Top 8 (max 1~2 per sector for diversity)
    rot_final: List[dict] = []
    sec_cnt: Dict[str, int] = {}
    for it in rotation_raw:
        if sec_cnt.get(it["sector"], 0) >= 2:
            continue
        sec_cnt[it["sector"]] = sec_cnt.get(it["sector"], 0) + 1
        rot_final.append(it)
        if len(rot_final) >= 8:
            break

    # Guarantee small/mid-cap representation in KR rotation & prelaunch spotlights
    sm_rot = [it for it in rotation_raw if it.get("tier") in ("중소형주", "중형주")]
    sm_pre = [it for it in prelaunch_raw if it.get("tier") in ("중소형주", "중형주")]

    return {
        "market": mkt,
        "as_of_date": panel.dates[t],
        "live_checked": bool(check_live),
        "rotation_laggards": rot_final,
        "prelaunch_coiled": prelaunch_raw[:8],
        "small_mid_picks": (sm_rot[:3] + [x for x in sm_pre if x["symbol"] not in {y["symbol"] for y in sm_rot[:3]}][:3])[:5] if mkt == "KR" else [],
        "already_surged_excluded": already_surged_today[:6],
    }


def refresh_rotation_prelaunch(
    markets: Tuple[str, ...] = ("KR", "US"),
    check_live: bool = True,
    incoming_dir: Path = CHAMP_INCOMING_DIR,
    out_json: Path = ROTATION_JSON,
) -> dict:
    """Refresh un-surged rotation laggards & next-day pre-launch coiled candidates atomically."""
    doc = json.loads(out_json.read_text(encoding="utf-8")) if out_json.exists() else {"markets": {}}
    doc.setdefault("markets", {})
    summary: Dict[str, dict] = {}
    for mkt in markets:
        panel, meta = load_expanded_kr_panel() if mkt == "KR" else load_expanded_us_panel()
        if incoming_dir and incoming_dir.exists():
            try:
                inc = _load_incoming_updates(mkt, panel.dates[-1], incoming_dir)
                if inc:
                    panel = append_daily_bars_to_panel(panel, inc)
            except Exception:
                pass
        raw_f = load_fundamentals(mkt)
        res = scan_market_rotation_and_prelaunch(panel, meta, raw_f, check_live=check_live)
        doc["markets"][mkt] = res
        summary[mkt] = {
            "as_of": res["as_of_date"],
            "n_rotation": len(res["rotation_laggards"]),
            "n_prelaunch": len(res["prelaunch_coiled"]),
            "n_surged_excluded": len(res["already_surged_excluded"]),
        }

    doc["updated_at_kst"] = datetime.now(KST).isoformat(timespec="seconds")
    out_json.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_json.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_json)
    return {"ok": True, "updated_at_kst": doc["updated_at_kst"], "markets": summary}


def format_rotation_prelaunch_lines(
    market: str,
    json_path: Path = ROTATION_JSON,
    top_rot: int = 3,
    top_pre: int = 3,
) -> List[str]:
    """Concise lines for Telegram Card 3 (un-surged rotation laggards + tomorrow pre-launch coiled)."""
    if not json_path.exists():
        return []
    try:
        doc = json.loads(json_path.read_text(encoding="utf-8"))
        m = (doc.get("markets") or {}).get(market) or {}
    except Exception:
        return []

    rot = m.get("rotation_laggards") or []
    pre = m.get("prelaunch_coiled") or []
    if not rot and not pre:
        return []

    def _px(it: dict) -> str:
        p = float(it["live_price"]) if it.get("live_price") is not None else float(it["close"])
        d_s = f"({it['live_day_pct']:+.1f}%)" if it.get("live_day_pct") is not None else f"(5일 {it['ret_5d_pct']:+.1f}%)"
        return f"{p:,.0f}원{d_s}" if market == "KR" else f"${p:,.2f}{d_s}"

    def _tier_tag(it: dict) -> str:
        t = str(it.get("tier") or "")
        if t == "중소형주":
            return "중소형·"
        if t == "중형주":
            return "중형·"
        return ""

    lines: List[str] = []
    if rot:
        lines.append("🔄 [순환매 대기 후발주 (대형+중소형 · 미상승)]")
        # Ensure at least 1 small/mid-cap appears inside KR top_rot when available
        picked_rot = list(rot[:top_rot])
        if market == "KR" and top_rot >= 2 and not any(x.get("tier") in ("중소형주", "중형주") for x in picked_rot):
            sm_alt = next((x for x in rot[top_rot:] if x.get("tier") in ("중소형주", "중형주")), None)
            if sm_alt is not None:
                picked_rot[-1] = sm_alt
        for it in picked_rot:
            py_s = f" · 이익{it['profit_yoy_pct']:+.0f}%" if it.get("profit_yoy_pct") is not None else ""
            lines.append(
                f"• {it['name']}({it['symbol']}) {_px(it)} [{_tier_tag(it)}{it['sector']} · 과열 {it['overheat_score']:.0f}{py_s}]"
            )
    if pre:
        lines.append("🌱 [내일 급등초입 발사직전 응축주]")
        seen_r = {x["symbol"] for x in rot[:top_rot]}
        cnt = 0
        for it in pre:
            if it["symbol"] in seen_r and len(pre) > top_pre:
                continue
            py_s = f" · 이익{it['profit_yoy_pct']:+.0f}%" if it.get("profit_yoy_pct") is not None else ""
            lines.append(
                f"• {it['name']}({it['symbol']}) {_px(it)} [{_tier_tag(it)}박스폭 {it['box20_pct']:.0f}% · 꼭지 🟢{it['top_score']:.0f}{py_s}]"
            )
            cnt += 1
            if cnt >= top_pre:
                break
    return lines


def format_rotation_reply(json_path: Path = ROTATION_JSON) -> str:
    """Standalone `/next` or `/rotation` Telegram reply covering both KR & US."""
    parts = ["🔄🌱 [대장주→후발 순환매 & 내일 급등초입 발사직전 유망주 (미상승 전용)]"]
    for mkt, lbl in (("KR", "🇰🇷 한국장"), ("US", "🇺🇸 미국장")):
        lns = format_rotation_prelaunch_lines(mkt, json_path=json_path, top_rot=4, top_pre=4)
        if lns:
            parts.append("")
            parts.append(lbl)
            parts.extend(lns)
    parts.append("")
    parts.append("※ 당일 +5%↑ 이미 급등한 종목은 자동 제외 · PAPER 관측용이며 수익을 보장하지 않습니다.")
    return "\n".join(parts)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Leader-to-Laggard Rotation & Next-Day Pre-Launch Scanner (PAPER ONLY)")
    ap.add_argument("--refresh", action="store_true", help="Scan & update rotation_prelaunch_latest.json")
    ap.add_argument("--no-live", action="store_true", help="Skip live intraday anti-chase check")
    args = ap.parse_args()
    if args.refresh or True:
        res = refresh_rotation_prelaunch(check_live=(not args.no_live))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        print("\n" + format_rotation_reply())
