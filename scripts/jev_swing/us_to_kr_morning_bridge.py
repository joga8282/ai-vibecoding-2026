"""US Overnight Theme/News -> KR Chart-Bottom Leader Top 3 Morning Bridge (PAPER ONLY).

Maps overnight US market strength, surging US leaders, and US breaking news into
Korean beneficiary themes, then scans all 543 KR stocks (Large 158 + Mid 151 + Small/Mid 234)
for strictly profitable, non-overheated stocks STARTING FROM A CHART BOTTOM
(deep pullback reversal, compressed base breakout, or E1/E2/E4 bottom ignition)
and surfaces the Top 3 KR leader candidates for the 08:30 KST morning briefing.

Safety Boundaries (AGENTS.md):
  - Strictly causal (uses confirmed US session <= KR morning open; zero lookahead).
  - PAPER ONLY. Never modifies app/, data/, .env, or live order locks.
  - Never guarantees returns; offline-safe fallback when network/RSS is unavailable.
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
from features import _rolling_max, _rolling_min, build_features  # noqa: E402
from news_catalyst import NEWS_CACHE_JSON, scan_candidates_news  # noqa: E402
from paper_swing import append_daily_bars_to_panel  # noqa: E402
from sector_surge_study import build_sector_map  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
MORNING_BRIDGE_JSON = (
    ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3" / "us_to_kr_morning_bridge.json"
)

# 8 US overnight themes -> Korean beneficiary sectors (matched to sector_surge_study.py names)
US_TO_KR_THEME_BRIDGES: List[dict] = [
    {
        "id": "SEMI_AI",
        "label": "반도체·AI칩",
        "us_tickers": (
            "NVDA", "AVGO", "MU", "AMD", "ARM", "TSM", "ASML", "AMAT", "LRCX",
            "KLAC", "MRVL", "MCHP", "QCOM", "TXN", "INTC", "ON", "ADI", "NXPI",
            "SMCI", "ANET", "DELL", "HPE",
        ),
        "kr_sectors": ("AI·반도체·PCB·장비",),
    },
    {
        "id": "POWER_NUCLEAR",
        "label": "전력·원전·인프라",
        "us_tickers": (
            "VST", "CEG", "GEV", "ETN", "PWR", "NEE", "SO", "DUK", "D", "AEP",
            "EXC", "EME", "HUBB", "VRT", "ENPH", "FSLR", "CAT", "URI",
        ),
        "kr_sectors": ("전력·원전·신재생", "건설·기계·인프라"),
    },
    {
        "id": "DEFENSE_SPACE",
        "label": "방산·우주·조선",
        "us_tickers": (
            "LMT", "RTX", "NOC", "GD", "LHX", "AXON", "BA", "GE", "HWM", "TDG",
            "HEI", "LDOS", "PLTR",
        ),
        "kr_sectors": ("조선·선박엔진·방산·우주",),
    },
    {
        "id": "CYBER_CLOUD_AI",
        "label": "사이버보안·클라우드AI",
        "us_tickers": (
            "PANW", "CRWD", "FTNT", "ZS", "OKTA", "NET", "PLTR", "NOW", "CRM",
            "ORCL", "MSFT", "GOOGL", "META", "APP", "SNOW", "DDOG", "INTU", "PTC",
            "ADBE", "IBM",
        ),
        "kr_sectors": ("사이버보안·AI SW", "인터넷·게임·엔터·여행"),
    },
    {
        "id": "BIO_HEALTH",
        "label": "바이오·제약·의료",
        "us_tickers": (
            "LLY", "NVO", "VRTX", "REGN", "AMGN", "GILD", "ISRG", "BSX", "SYK",
            "EW", "ABBV", "JNJ", "MRK", "PFE", "TMO", "DHR", "DXCM", "IDXX",
        ),
        "kr_sectors": ("바이오·제약·의료",),
    },
    {
        "id": "ROBOT_AUTO_EV",
        "label": "로봇·자동차·2차전지",
        "us_tickers": (
            "TSLA", "GM", "F", "APTV", "ROK", "EMR", "PH", "CMI", "HON", "ALB",
            "SQM", "RIVN", "UBER",
        ),
        "kr_sectors": ("로봇·자동화", "자동차·모빌리티·운송", "2차전지·소재"),
    },
    {
        "id": "FINANCE",
        "label": "금융·증권·지주",
        "us_tickers": (
            "JPM", "GS", "MS", "BLK", "BAC", "C", "WFC", "SCHW", "ICE", "CME",
            "SPGI", "MCO", "V", "MA", "AXP", "PYPL", "COIN", "HOOD",
        ),
        "kr_sectors": ("금융·지주·핀테크",),
    },
    {
        "id": "ENERGY_CONSUMER",
        "label": "에너지·소비재·엔터",
        "us_tickers": (
            "XOM", "CVX", "SLB", "HAL", "COP", "EOG", "FCX", "NEM", "SPOT",
            "NFLX", "DIS", "RCL", "BKNG", "AMZN", "COST", "WMT", "LULU", "NKE",
        ),
        "kr_sectors": ("에너지·화학·철강", "K뷰티·음식료·소비재", "인터넷·게임·엔터·여행"),
    },
]


def _load_cached_news(market: str, news_cache_path: Path = NEWS_CACHE_JSON) -> Dict[str, dict]:
    if not news_cache_path or not news_cache_path.exists():
        return {}
    try:
        doc = json.loads(news_cache_path.read_text(encoding="utf-8"))
        return dict((doc.get("markets") or {}).get(market) or {})
    except Exception:
        return {}


def _load_panel_with_inc(market: str, incoming_dir: Optional[Path] = CHAMP_INCOMING_DIR) -> Tuple[MarketPanel, Dict[str, dict]]:
    panel, meta = load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()
    if incoming_dir and incoming_dir.exists():
        try:
            inc = _load_incoming_updates(market, panel.dates[-1], incoming_dir)
            if inc:
                panel = append_daily_bars_to_panel(panel, inc)
        except Exception:
            pass
    return panel, meta


def scan_us_overnight_themes(
    us_panel: MarketPanel,
    us_news_map: Optional[Dict[str, dict]] = None,
) -> dict:
    """Rank US overnight themes by 1d/3d return, surging leaders, and US breaking news."""
    T, N = us_panel.close.shape
    t = T - 1
    c = us_panel.close
    r1 = (c[t] / np.where(c[max(0, t - 1)] > 0, c[max(0, t - 1)], np.nan) - 1.0) * 100.0
    r3 = (c[t] / np.where(c[max(0, t - 3)] > 0, c[max(0, t - 3)], np.nan) - 1.0) * 100.0
    sym_idx = {s.upper(): i for i, s in enumerate(us_panel.symbols)}
    news_m = us_news_map or {}

    bench_1d = (
        (float(us_panel.bench_close[t]) / float(us_panel.bench_close[max(0, t - 1)]) - 1.0) * 100.0
        if us_panel.bench_close[max(0, t - 1)] > 0
        else 0.0
    )

    themes_out: List[dict] = []
    for br in US_TO_KR_THEME_BRIDGES:
        members = []
        for tk in br["us_tickers"]:
            idx = sym_idx.get(tk.upper())
            if idx is None or not np.isfinite(r1[idx]):
                continue
            d1 = float(r1[idx])
            d3 = float(r3[idx]) if np.isfinite(r3[idx]) else d1
            n_obj = news_m.get(tk.upper()) or {}
            n_sc = int(n_obj.get("news_score") or 0)
            n_hl = str(n_obj.get("top_headline") or n_obj.get("headline") or "").strip()
            members.append({
                "symbol": tk.upper(),
                "ret_1d_pct": round(d1, 2),
                "ret_3d_pct": round(d3, 2),
                "news_score": n_sc,
                "headline": n_hl[:65],
            })
        if not members:
            continue

        avg_1d = float(np.mean([m["ret_1d_pct"] for m in members]))
        avg_3d = float(np.mean([m["ret_3d_pct"] for m in members]))
        up_ratio = float(sum(1 for m in members if m["ret_1d_pct"] > 0) / len(members) * 100.0)
        members.sort(key=lambda x: (x["ret_1d_pct"] + x["news_score"] * 0.12, x["ret_3d_pct"]), reverse=True)
        top_ld = members[0]
        max_news = max((m["news_score"] for m in members), default=0)
        news_hl = next((m["headline"] for m in members if m["news_score"] >= 8 and m["headline"]), "")

        heat = (
            avg_1d * 8.0
            + avg_3d * 2.5
            + top_ld["ret_1d_pct"] * 3.0
            + (up_ratio - 50.0) * 0.25
            + max(0, max_news) * 0.55
        )
        if avg_1d >= 1.2 or (top_ld["ret_1d_pct"] >= 4.0 and avg_1d >= 0.3) or (max_news >= 15 and avg_1d >= 0.3):
            tone = "🔥강한수혜"
            is_hot = True
        elif avg_1d >= 0.3 or top_ld["ret_1d_pct"] >= 2.5 or avg_3d >= 2.0:
            tone = "🟢우호수혜"
            is_hot = True
        else:
            tone = "🟡선별관찰"
            is_hot = False

        themes_out.append({
            "id": br["id"],
            "label": br["label"],
            "kr_sectors": list(br["kr_sectors"]),
            "tone": tone,
            "is_hot": is_hot,
            "avg_1d_pct": round(avg_1d, 2),
            "avg_3d_pct": round(avg_3d, 2),
            "up_ratio_pct": round(up_ratio, 1),
            "heat_score": round(heat, 2),
            "max_news_score": int(max_news),
            "news_headline": news_hl,
            "leaders": members[:3],
        })

    themes_out.sort(key=lambda x: x["heat_score"], reverse=True)
    hot_themes = [x for x in themes_out if x["is_hot"]][:3]
    us_weak_session = len(hot_themes) == 0
    selected_themes = hot_themes if hot_themes else themes_out[:2]
    return {
        "us_as_of_date": us_panel.dates[t],
        "us_bench_1d_pct": round(bench_1d, 2),
        "us_weak_session": us_weak_session,
        "selected_themes": selected_themes,
        "all_themes": themes_out,
    }


def scan_us_to_kr_morning_bridge(
    us_panel: MarketPanel,
    kr_panel: MarketPanel,
    kr_meta: Dict[str, dict],
    kr_raw_fund: dict,
    us_news_map: Optional[Dict[str, dict]] = None,
    kr_news_map: Optional[Dict[str, dict]] = None,
    with_live_kr_news: bool = False,
    top_n: int = 3,
) -> dict:
    """Map overnight US themes/news -> KR chart-bottom launch Top 3 leader candidates."""
    us_scan = scan_us_overnight_themes(us_panel, us_news_map=us_news_map)
    sel_themes = us_scan["selected_themes"]

    # Map each KR sector to its strongest overnight US parent theme
    kr_sec_to_bridge: Dict[str, Tuple[int, dict]] = {}
    for rank_i, th in enumerate(sel_themes):
        for ks in th["kr_sectors"]:
            if ks not in kr_sec_to_bridge:
                kr_sec_to_bridge[ks] = (rank_i, th)

    _, aux = build_features(kr_panel)
    fp = build_causal_fundamental_panel(kr_panel, kr_raw_fund)
    ep = build_causal_earnings_improvement_panel(kr_panel, kr_raw_fund)
    top = compute_causal_top_exhaustion_score(kr_panel, ep, fp)
    oh = compute_stock_overheat_score(kr_panel, aux)["overheat_score"]
    kr_smap = build_sector_map("KR", kr_panel.symbols, kr_meta)

    T, N = kr_panel.close.shape
    t = T - 1
    c, h, l, v = kr_panel.close, kr_panel.high, kr_panel.low, kr_panel.volume
    ma20 = aux["ma20"][t]
    h20 = _rolling_max(h, 20)[t]
    l20 = _rolling_min(l, 20)[t]
    h60 = _rolling_max(h, 60)[t]
    l60 = _rolling_min(l, 60)[t]
    h252 = _rolling_max(h, min(252, T))[t]
    vr_arr = aux["vol_ratio_20d"]
    vr_cur = vr_arr[t]
    vr_3d_max = np.nan_to_num(vr_arr[max(0, t - 2) : t + 1], nan=0.0).max(axis=0)
    tv20 = np.nanmean(np.nan_to_num(c[max(0, t - 19) : t + 1] * v[max(0, t - 19) : t + 1], nan=0.0), axis=0)

    ret_1d = (c[t] / np.where(c[max(0, t - 1)] > 0, c[max(0, t - 1)], np.nan) - 1.0) * 100.0
    ret_5d = (c[t] / np.where(c[max(0, t - 5)] > 0, c[max(0, t - 5)], np.nan) - 1.0) * 100.0
    ret_20d = (c[t] / np.where(c[max(0, t - 20)] > 0, c[max(0, t - 20)], np.nan) - 1.0) * 100.0
    box20_pct = (h20 - l20) / np.where(l20 > 0, l20, np.nan) * 100.0
    vs_ma20 = (c[t] / np.where(ma20 > 0, ma20, np.nan) - 1.0) * 100.0
    dd_52w = (c[t] / np.where(h252 > 0, h252, np.nan) - 1.0) * 100.0
    from_l60 = (c[t] / np.where(l60 > 0, l60, np.nan) - 1.0) * 100.0
    pos60 = (c[t] - l60) / np.where((h60 - l60) > 0, (h60 - l60), np.nan)

    kr_news_cached = kr_news_map or {}
    cands: List[dict] = []

    for j in range(N):
        sym = kr_panel.symbols[j]
        sec = kr_smap[sym]
        if sec not in kr_sec_to_bridge:
            continue
        # Strict safety filters: profitable only, no KRX warning, not stretched at top
        if ep["strict_profitable"][t, j] < 0.5:
            continue
        if bool(top["krx_warning_risk"][t, j]):
            continue

        oh_v = float(oh[t, j]) if np.isfinite(oh[t, j]) else 99.0
        ts_v = float(top["top_score"][t, j]) if np.isfinite(top["top_score"][t, j]) else 99.0
        r1 = float(ret_1d[j]) if np.isfinite(ret_1d[j]) else 0.0
        r5 = float(ret_5d[j]) if np.isfinite(ret_5d[j]) else 99.0
        r20 = float(ret_20d[j]) if np.isfinite(ret_20d[j]) else 99.0
        v20 = float(vs_ma20[j]) if np.isfinite(vs_ma20[j]) else 99.0
        dd52 = float(dd_52w[j]) if np.isfinite(dd_52w[j]) else 0.0
        fl60 = float(from_l60[j]) if np.isfinite(from_l60[j]) else 99.0
        p60 = float(pos60[j]) if np.isfinite(pos60[j]) else 1.0
        bw = float(box20_pct[j]) if np.isfinite(box20_pct[j]) else 99.0
        vr_v = float(vr_cur[j]) if np.isfinite(vr_cur[j]) else 0.0
        vr3 = float(vr_3d_max[j]) if np.isfinite(vr_3d_max[j]) else 0.0
        tv_b = float(tv20[j]) / 1e8 if np.isfinite(tv20[j]) else 0.0  # 억원

        # Block overheated / already-surged / bad-news stocks
        if oh_v >= 56.0 or ts_v >= 35.0 or r20 > 22.0 or r5 > 10.0:
            continue
        if tv_b < 5.0:  # minimum 5억 KRW avg daily liquidity
            continue

        # Must sit in a genuine "차트 바닥에서 시작하는 구간 (Chart-Bottom Launch Zone)"
        is_deep_bottom_turn = (dd52 <= -20.0) and (2.0 <= fl60 <= 32.0) and (-3.5 <= v20 <= 7.5)
        is_base_bottom_start = (p60 <= 0.58 or bw <= 18.0) and (-3.0 <= v20 <= 6.5) and (vr3 >= 0.95)
        if not (is_deep_bottom_turn or is_base_bottom_start):
            continue

        if is_deep_bottom_turn and v20 >= 0.0:
            bottom_tag = f"52주 {dd52:.0f}% 바닥반전·20선돌파"
        elif is_deep_bottom_turn:
            bottom_tag = f"52주 {dd52:.0f}% 깊은바닥초입"
        elif bw <= 15.0:
            bottom_tag = f"박스 {bw:.0f}% 바닥압축출발"
        else:
            bottom_tag = "60일바닥권·20선안착"

        br_rank, br_th = kr_sec_to_bridge[sec]
        impr = bool(ep["improving"][t, j] >= 0.5)
        acc = bool(ep["accelerating"][t, j] >= 0.5)
        py = float(ep["profit_yoy"][t, j]) * 100.0 if np.isfinite(ep["profit_yoy"][t, j]) else None
        pbr = float(fp["pbr"][t, j]) if np.isfinite(fp["pbr"][t, j]) else None

        n_obj = kr_news_cached.get(sym) or {}
        if n_obj.get("bad_news_block"):
            continue
        n_sc = int(n_obj.get("news_score") or 0)
        n_lbl = str(n_obj.get("catalyst_label") or n_obj.get("news_label") or "")
        n_hl = str(n_obj.get("top_headline") or n_obj.get("headline") or "").strip()

        # Leader candidate score: US bridge heat + liquidity (leader stature) + bottom ignition + earnings + news
        liq_sc = min(22.0, float(np.log10(max(tv_b, 1.0))) * 7.0)
        vol_ign_sc = min(18.0, max(0.0, (vr3 - 0.8) * 10.0))
        ma20_launch_sc = 12.0 if (0.0 <= v20 <= 4.5) else (7.0 if (-2.0 <= v20 < 0.0) else 4.0)
        bottom_depth_sc = min(14.0, max(0.0, -dd52 * 0.25)) + max(0.0, (35.0 - ts_v) * 0.35)
        earn_sc = (16.0 if acc else (9.0 if impr else 0.0)) + min(12.0, max(0.0, (py or 0.0) / 10.0))
        us_sc = max(0.0, 22.0 - br_rank * 7.0) + min(12.0, max(0.0, br_th["heat_score"] * 0.25))

        total_sc = us_sc + liq_sc + vol_ign_sc + ma20_launch_sc + bottom_depth_sc + earn_sc + (n_sc * 0.5)
        m = kr_meta.get(sym) or {}
        us_ld_str = ", ".join(f"{ld['symbol']}({ld['ret_1d_pct']:+.1f}%)" for ld in br_th["leaders"][:2])
        cands.append({
            "symbol": sym,
            "name": str(m.get("name") or sym),
            "tier": str(m.get("tier") or ""),
            "kr_sector": sec,
            "us_theme_id": br_th["id"],
            "us_theme_label": br_th["label"],
            "us_theme_tone": br_th["tone"],
            "us_leaders": us_ld_str,
            "bottom_pattern": bottom_tag,
            "close": round(float(c[t, j]), 2),
            "ret_1d_pct": round(r1, 1),
            "ret_5d_pct": round(r5, 1),
            "ret_20d_pct": round(r20, 1),
            "vs_ma20_pct": round(v20, 1),
            "dd_52w_pct": round(dd52, 1),
            "box20_pct": round(bw, 1),
            "vol_ratio": round(vr_v, 2),
            "vol_ratio_3d_max": round(vr3, 2),
            "avg_tv20_억": round(tv_b, 1),
            "overheat_score": round(oh_v, 1),
            "top_score": round(ts_v, 1),
            "improving": impr,
            "profit_yoy_pct": round(py, 1) if py is not None else None,
            "pbr": round(pbr, 2) if pbr is not None else None,
            "news_score": n_sc,
            "news_label": n_lbl,
            "news_headline": n_hl,
            "bad_news_block": False,
            "leader_score": round(total_sc, 2),
        })

    cands.sort(key=lambda x: x["leader_score"], reverse=True)

    # Optional live KR news + OpenDART bad-news gate on top 8 shortlisted candidates
    if with_live_kr_news and cands:
        try:
            shortlist = cands[:8]
            news_res = scan_candidates_news(shortlist, market="KR", max_items=8, cache_path=None)
            filtered = []
            for item in shortlist:
                nr = news_res.get(item["symbol"]) or {}
                if nr.get("bad_news_block"):
                    continue
                if nr:
                    old_n = int(item.get("news_score") or 0)
                    new_n = int(nr.get("news_score") or 0)
                    item["news_score"] = new_n
                    item["news_label"] = str(nr.get("catalyst_label") or "")
                    item["news_headline"] = str(nr.get("top_headline") or "")
                    item["leader_score"] = round(float(item["leader_score"]) + (new_n - old_n) * 0.5, 2)
                filtered.append(item)
            filtered.sort(key=lambda x: x["leader_score"], reverse=True)
            cands = filtered + cands[8:]
        except Exception:
            pass

    # Select Top 3 leaders (at most 2 per US theme when 2+ themes have candidates for balanced coverage)
    top3: List[dict] = []
    th_cnt: Dict[str, int] = {}
    avail_themes = {x["us_theme_id"] for x in cands}
    per_th_cap = 2 if len(avail_themes) >= 2 else top_n
    for item in cands:
        tid = item["us_theme_id"]
        if th_cnt.get(tid, 0) >= per_th_cap:
            continue
        th_cnt[tid] = th_cnt.get(tid, 0) + 1
        top3.append(item)
        if len(top3) >= top_n:
            break
    if len(top3) < top_n:
        seen = {x["symbol"] for x in top3}
        for item in cands:
            if item["symbol"] not in seen:
                top3.append(item)
                seen.add(item["symbol"])
                if len(top3) >= top_n:
                    break

    return {
        "updated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "us_as_of_date": us_scan["us_as_of_date"],
        "kr_as_of_date": kr_panel.dates[t],
        "us_bench_1d_pct": us_scan["us_bench_1d_pct"],
        "us_weak_session": us_scan["us_weak_session"],
        "mapped_us_themes": sel_themes,
        "top3_leaders": top3,
        "pool_count": len(cands),
    }


def refresh_us_to_kr_morning_bridge(
    incoming_dir: Path = CHAMP_INCOMING_DIR,
    with_live_news: bool = True,
    out_json: Path = MORNING_BRIDGE_JSON,
    news_cache_path: Path = NEWS_CACHE_JSON,
) -> dict:
    """Refresh US->KR morning chart-bottom Top 3 leader bridge atomically."""
    us_panel, _ = _load_panel_with_inc("US", incoming_dir=incoming_dir)
    kr_panel, kr_meta = _load_panel_with_inc("KR", incoming_dir=incoming_dir)
    kr_raw_fund = load_fundamentals("KR")
    us_news = _load_cached_news("US", news_cache_path=news_cache_path)
    kr_news = _load_cached_news("KR", news_cache_path=news_cache_path)

    doc = scan_us_to_kr_morning_bridge(
        us_panel=us_panel,
        kr_panel=kr_panel,
        kr_meta=kr_meta,
        kr_raw_fund=kr_raw_fund,
        us_news_map=us_news,
        kr_news_map=kr_news,
        with_live_kr_news=with_live_news,
        top_n=3,
    )
    out_json.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_json.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_json)
    return {
        "ok": True,
        "us_as_of": doc["us_as_of_date"],
        "kr_as_of": doc["kr_as_of_date"],
        "mapped_themes": [x["label"] for x in doc["mapped_us_themes"]],
        "top3": [f"{x['name']}({x['symbol']})" for x in doc["top3_leaders"]],
    }


def format_morning_bridge_lines(
    json_path: Path = MORNING_BRIDGE_JSON,
    compact: bool = False,
) -> List[str]:
    """Format concise Telegram lines for Card 3 (`kr_pre` 08:30) or standalone `/morning` reply."""
    if not json_path or not json_path.exists():
        return []
    try:
        doc = json.loads(json_path.read_text(encoding="utf-8"))
    except Exception:
        return []

    themes = doc.get("mapped_us_themes") or []
    top3 = doc.get("top3_leaders") or []
    if not themes and not top3:
        return []

    us_dt = str(doc.get("us_as_of_date") or "")
    us_b1 = float(doc.get("us_bench_1d_pct") or 0.0)
    lines: List[str] = [
        f"🇺🇸→🇰🇷 [간밤 미국장 수혜 · 차트바닥 대장주 후보 TOP {len(top3)}] (美 {us_dt} {us_b1:+.1f}%)"
    ]
    if doc.get("us_weak_session"):
        lines.append("• ⚠️ 간밤 미국장 혼조/약세 — 상대강세 업종 바닥 방어주 선별 관찰")

    th_bits = []
    for th in themes[:2]:
        lds = ", ".join(f"{ld['symbol']}{ld['ret_1d_pct']:+.1f}%" for ld in (th.get("leaders") or [])[:2])
        th_bits.append(f"{th['tone']} {th['label']}({lds})")
    if th_bits:
        lines.append("• 매핑: " + " | ".join(th_bits))

    if not top3:
        lines.append("• 흑자·바닥초입 조건 통과 대장주 후보 없음 (과열 추격 금지)")
        return lines

    for idx, it in enumerate(top3[:3], start=1):
        tier_raw = str(it.get("tier") or "")
        tier_b = "중소형·" if tier_raw == "중소형주" else ("중형·" if tier_raw == "중형주" else "")
        py_s = f" · 이익{it['profit_yoy_pct']:+.0f}%" if it.get("profit_yoy_pct") is not None else ""
        n_sc = int(it.get("news_score") or 0)
        n_lbl = str(it.get("news_label") or "")
        n_s = f" · 📰{n_lbl}({n_sc:+d})" if (n_lbl and n_sc != 0) else ""
        lines.append(
            f"{idx}) {it['name']}({it['symbol']}) {it['close']:,.0f}원 "
            f"[{tier_b}{it['us_theme_label']} · {it['bottom_pattern']}]"
        )
        if not compact:
            lines.append(
                f"   ↳ 거래량 {it['vol_ratio_3d_max']:.1f}x · 20선 {it['vs_ma20_pct']:+.1f}% · 꼭지 🟢{it['top_score']:.0f}{py_s}{n_s}"
            )
            hl = str(it.get("news_headline") or "").strip()
            if hl and n_sc >= 8:
                lines.append(f"   ↳ 속보: {hl[:58]}")
    return lines


def format_morning_bridge_reply(json_path: Path = MORNING_BRIDGE_JSON) -> str:
    """Standalone `/morning` Telegram reply."""
    lns = format_morning_bridge_lines(json_path=json_path, compact=False)
    if not lns:
        return "🇺🇸→🇰🇷 간밤 미국장 수혜·차트바닥 대장주 데이터가 아직 생성되지 않았습니다."
    lns.append("")
    lns.append("※ 아침 시가갭 +4%↑ 과열 추격 금지 · 흑자+바닥초입+거래량 기준 (PAPER 전용 · 수익 미보장)")
    return "\n".join(lns)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="US Overnight -> KR Chart-Bottom Top 3 Leader Bridge (PAPER ONLY)")
    ap.add_argument("--no-news", action="store_true", help="Skip live KR RSS/DART fetch")
    args = ap.parse_args()
    res = refresh_us_to_kr_morning_bridge(with_live_news=(not args.no_news))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    print("\n" + format_morning_bridge_reply())
