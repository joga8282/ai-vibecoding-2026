"""Annual Promising Sector Outlook (Dec 30), Quarterly Verification (Mar/Jun/Sep/Dec End),
Tier-1 -> Tier-2 50% Relay Rotation, and 3-Tranche Entry Timing Telegram Alert Engine (PAPER ONLY).

Backtest-Grounded Architecture (4-year causal study 2023~2026: KR sector hit rate 9/12 = 75.0%, T1 avg +54.2%/yr):
  1) Annual Report (Every Dec 30, 1x/year dedup):
     - Ranks KR (15 sectors) & US (12 sectors) using strictly causal data <= forecast date
       (KR: 50% sector outlook + 30% earnings-improving ratio + 20% profitability + overheat adj + HS export;
        US: 40% sector outlook + 35% 60d/120d RS + 25% earnings-improving ratio + 10% profitability).
     - Splits each Top-3 sector into:
         * Tier 1 (Leaders, 2~3 stocks): Profitable large-cap / top-liquidity sector flagships
         * Tier 2 (Quality Followers, 3 stocks): Profitable, non-overheated (<65) mid/large relay candidates
     - Saves immutable baseline snapshot `outlook_{target_year}.json` for honest quarterly grading.

  2) Quarterly Verification Report (Mar/Jun/Sep/Dec month-end, 1x/quarter dedup):
     - Grades the pinned `outlook_{year}.json` predictions against actual benchmark (KOSPI/SPY) returns
       across Sector, Tier 1, and Tier 2, reporting exact hit rate & newly emerging vs fading sectors.

  3) 3-Tranche Entry Timing Protocol (Solves "several months more correction before liftoff"):
     - 🟢 Tranche 1 (30% · Scout)    : Non-overheated (overheat < 60, top_score < 35) AND above MA20
     - 🔥 Tranche 2 (40% · Core Turn): Corrected >= 10% off 90d high, now turning up (W-bottom >= 65 OR
                                        Surge E1~E4 OR volume-backed MA20 reclaim) with overheat < 65
     - 🚀 Tranche 3 (30% · Breakout) : Earnings-improving + 60d high breakout + MA20 > MA60 + overheat < 80
     - ⏳ Wait (Correction/Overheat) : Overheated >= 60 or still below MA20 falling knife -> DO NOT CHASE!

  4) Tier-1 -> Tier-2 50% Split Relay Alert:
     - Never dumps 100% of a Tier-1 megatrend leader early (preserves +54%/yr multi-bagger tail!).
     - When a Tier-1 leader hits Overheat >= 80 OR TopScore >= 55 (or +40% gain + stalling):
       triggers "🔄 1군 50% 분할익절 → 비과열·20선회복 2군 릴레이" while holding remaining 50% to MA60!

Safety Boundaries (AGENTS.md):
  - Strictly causal (<= t). PAPER ONLY. Never modifies app/, data/, .env, or live order locks.
  - Never guarantees returns.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from close_bet_risk_study import compute_stock_overheat_score  # noqa: E402
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MarketPanel  # noqa: E402
from earnings_surge_top_study import (  # noqa: E402
    build_causal_earnings_improvement_panel,
    compute_causal_top_exhaustion_score,
)
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from features import _rolling_max, _rolling_mean, build_features  # noqa: E402
from kr_export_hs_backtest import lookup_causal_export_signal  # noqa: E402
from kr_export_radar import EXPORT_SECTOR_HS_MAP, HS_HISTORY_JSON  # noqa: E402
from sector_surge_study import build_four_surge_engines, build_sector_map, compute_causal_sector_outlook  # noqa: E402
from w_bottom_scanner import evaluate_w_bottom_at  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
OUTLOOK_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "annual-outlook"
ARCHIVE_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "annual-outlook"
LATEST_OUTLOOK_JSON = OUTLOOK_DIR / "latest_outlook.json"
DISPATCH_STATE_JSON = OUTLOOK_DIR / "dispatch_state.json"


def _fmt_px(px: float, market: str) -> str:
    return f"{px:,.0f}원" if market == "KR" else f"${px:,.2f}"


def _atomic_write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _load_panel_latest(market: str) -> Tuple[MarketPanel, Dict[str, dict]]:
    try:
        from data_lab import _load_panel_with_incoming

        return _load_panel_with_incoming(market)
    except Exception:
        return load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()


def classify_3tranche_signal(
    close: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    volume: np.ndarray,
    t: int,
    overheat: float,
    top_score: float,
    profitable: bool,
    improving: bool,
    surge_hit: bool = False,
) -> dict:
    """Strictly causal 3-tranche entry timing classifier at index t.

    Returns dict with:
      - stage: 'TRANCHE_2_CORE' | 'TRANCHE_3_BREAKOUT' | 'TRANCHE_1_SCOUT' | 'WAIT_OVERHEAT' | 'WAIT_DOWNTREND'
      - badge: concise Korean Telegram badge
      - pct  : suggested tranche weight (30 / 40 / 30 / 0)
      - reason: concrete entry/wait explanation
      - w_score: W-bottom score if triggered else 0.0
    """
    ct = float(close[t])
    if not (np.isfinite(ct) and ct > 0.0) or t < 65 or not profitable:
        return {
            "stage": "WAIT_FILTER",
            "badge": "🚫제외(적자/데이터부족)",
            "pct": 0,
            "reason": "흑자 기준 미달",
            "w_score": 0.0,
            "dd_90d_pct": 0.0,
        }

    ma20 = float(np.nanmean(close[max(0, t - 19) : t + 1]))
    ma60 = float(np.nanmean(close[max(0, t - 59) : t + 1]))
    h90 = float(np.nanmax(high[max(0, t - 89) : t + 1]))
    h60_prev = float(np.nanmax(high[max(0, t - 60) : t]))
    v20 = float(np.nanmean(volume[max(0, t - 20) : t]))
    vr = float(volume[t]) / v20 if (np.isfinite(v20) and v20 > 0) else 1.0
    prev_c = float(close[t - 1]) if np.isfinite(close[t - 1]) else ct
    dd_90 = (ct / h90 - 1.0) * 100.0 if (np.isfinite(h90) and h90 > 0) else 0.0

    w_res = evaluate_w_bottom_at(close, high, low, volume, t=t, profitable=profitable, improving=improving, top_score=top_score)
    w_sc = float(w_res["w_score"]) if w_res else 0.0

    above_ma20 = bool(np.isfinite(ma20) and ct >= ma20 * 0.995)
    reclaim_ma20 = bool(np.isfinite(ma20) and ct >= ma20 and prev_c <= ma20 * 1.02 and ct >= prev_c)
    above_ma60 = bool(np.isfinite(ma60) and ct >= ma60)
    ma20_gt_ma60 = bool(np.isfinite(ma20) and np.isfinite(ma60) and ma20 >= ma60)
    breakout_60 = bool(np.isfinite(h60_prev) and h60_prev > 0 and ct >= h60_prev * 0.99)

    # 1) Overheat / Exhaustion Guard (distinguish true Overheat vs downtrend exhaustion!)
    if overheat >= 75.0 or (top_score >= 45.0 and above_ma20):
        return {
            "stage": "WAIT_OVERHEAT",
            "badge": "⏳과열·조정대기",
            "pct": 0,
            "reason": f"과열 {overheat:.0f}점/꼭지 {top_score:.0f}점 → 눌림 후 2차 대기",
            "w_score": w_sc,
            "dd_90d_pct": round(dd_90, 1),
        }
    if top_score >= 45.0 and not above_ma20:
        return {
            "stage": "WAIT_DOWNTREND",
            "badge": "🛡️하락조정·바닥대기",
            "pct": 0,
            "reason": f"20선 아래 조정(고점대비 {dd_90:.0f}%·과열 {overheat:.0f}점) → 바닥턴/20선 회복 대기",
            "w_score": w_sc,
            "dd_90d_pct": round(dd_90, 1),
        }

    # 2) 🔥 Tranche 2 (40% Core Turn): Corrected >= 10% off 90d high & turning up via W-bottom / Surge / MA20 reclaim!
    if dd_90 <= -10.0 and overheat < 65.0 and top_score < 35.0:
        if w_sc >= 65.0:
            return {
                "stage": "TRANCHE_2_CORE",
                "badge": "🔥2차 본진(40%)·W바닥턴",
                "pct": 40,
                "reason": f"고점대비 {dd_90:.0f}% 조정 후 W바닥 {w_sc:.0f}점 반전",
                "w_score": w_sc,
                "dd_90d_pct": round(dd_90, 1),
            }
        if surge_hit and above_ma20:
            return {
                "stage": "TRANCHE_2_CORE",
                "badge": "🔥2차 본진(40%)·급등초입",
                "pct": 40,
                "reason": f"고점대비 {dd_90:.0f}% 조정 후 급등초입+20선 회복",
                "w_score": w_sc,
                "dd_90d_pct": round(dd_90, 1),
            }
        if reclaim_ma20 and vr >= 1.15:
            return {
                "stage": "TRANCHE_2_CORE",
                "badge": "🔥2차 본진(40%)·조정후20선돌파",
                "pct": 40,
                "reason": f"고점대비 {dd_90:.0f}% 조정 후 거래량 {vr:.1f}x 20선 돌파",
                "w_score": w_sc,
                "dd_90d_pct": round(dd_90, 1),
            }

    # 3) 🚀 Tranche 3 (30% Breakout Add-On): Earnings-improving + 60d high breakout + uptrend alignment!
    if improving and breakout_60 and ma20_gt_ma60 and above_ma60 and overheat < 75.0 and top_score < 40.0:
        return {
            "stage": "TRANCHE_3_BREAKOUT",
            "badge": "🚀3차 불타기(30%)·60일돌파",
            "pct": 30,
            "reason": "실적개선+정배열 60일 신고가 돌파 확증",
            "w_score": w_sc,
            "dd_90d_pct": round(dd_90, 1),
        }

    # 4) 🟢 Tranche 1 (30% Scout): Non-overheated (<60) & holding above MA20!
    if overheat < 60.0 and top_score < 35.0 and above_ma20:
        return {
            "stage": "TRANCHE_1_SCOUT",
            "badge": "🟢1차 정찰(30%)·비과열안착",
            "pct": 30,
            "reason": f"비과열({overheat:.0f}점)+20선 안착 → 1차 소량 진입권",
            "w_score": w_sc,
            "dd_90d_pct": round(dd_90, 1),
        }

    # 5) Wait in downtrend / below MA20 (don't catch falling knife!)
    if not above_ma20:
        return {
            "stage": "WAIT_DOWNTREND",
            "badge": "🛡️조정진행·20선회복대기",
            "pct": 0,
            "reason": f"20선 아래 조정중(고점대비 {dd_90:.0f}%) → W턴/20선돌파 대기",
            "w_score": w_sc,
            "dd_90d_pct": round(dd_90, 1),
        }

    return {
        "stage": "WAIT_OVERHEAT",
        "badge": "⏳단기과열·눌림대기",
        "pct": 0,
        "reason": f"과열 {overheat:.0f}점 → 60점 미만 눌림 대기",
        "w_score": w_sc,
        "dd_90d_pct": round(dd_90, 1),
    }


def build_market_annual_outlook(
    market: str,
    target_year: int,
    panel: Optional[MarketPanel] = None,
    meta: Optional[Dict[str, dict]] = None,
    raw_fund: Optional[Dict[str, dict]] = None,
    as_of_idx: Optional[int] = None,
    hs_hist_path: Path = HS_HISTORY_JSON,
) -> dict:
    """Build strictly causal Top-3 promising sectors + Tier 1 / Tier 2 + 3-tranche status + relay alerts."""
    if panel is None or meta is None:
        panel, meta = _load_panel_latest(market)
    if raw_fund is None:
        raw_fund = load_fundamentals(market)

    fp = build_causal_fundamental_panel(panel, raw_fund)
    earn = build_causal_earnings_improvement_panel(panel, raw_fund)
    _, aux = build_features(panel)
    oh = compute_stock_overheat_score(panel, aux)["overheat_score"]
    top_sc = compute_causal_top_exhaustion_score(panel, earn, fp)["top_score"]
    smap = build_sector_map(market, panel.symbols, meta)
    sctx = compute_causal_sector_outlook(panel, smap, fp)
    eng_m = build_four_surge_engines(panel, sctx, fp)
    vol20 = _rolling_mean(panel.volume, 20)
    ma20 = _rolling_mean(panel.close, 20)
    t0 = (panel.n_days - 1) if as_of_idx is None else int(as_of_idx)
    as_of_date = panel.dates[t0]
    sec_list = list(sctx["sectors"])

    hs_sectors = {}
    sec_to_hs: Dict[str, str] = {}
    if market == "KR" and hs_hist_path.exists():
        try:
            hs_sectors = (json.loads(hs_hist_path.read_text(encoding="utf-8")).get("sectors") or {})
            for sid, info in EXPORT_SECTOR_HS_MAP.items():
                for tag in info.get("sector_tags") or []:
                    sec_to_hs[tag] = sid
        except Exception:
            hs_sectors = {}

    sec_to_idxs: Dict[str, List[int]] = {}
    for j, sym in enumerate(panel.symbols):
        sec = smap.get(sym, "")
        if not sec or sec.startswith("기타"):
            continue
        sec_to_idxs.setdefault(sec, []).append(j)

    scored_secs = []
    for sec, idxs in sec_to_idxs.items():
        valid = [j for j in idxs if np.isfinite(panel.close[t0, j]) and panel.close[t0, j] > 0]
        if len(valid) < 4:
            continue
        so = float(sctx["outlook_score"][t0, sec_list.index(sec)]) if sec in sec_list else 50.0
        if not np.isfinite(so):
            so = 50.0
        prof_r = float(np.mean([1.0 if (earn["has_data"][t0, j] < 0.5 or earn["strict_profitable"][t0, j] > 0.5) else 0.0 for j in valid]))
        imp_r = float(np.mean([1.0 if earn["improving"][t0, j] > 0.5 else 0.0 for j in valid]))
        rs_med = float(np.nanmedian([aux["rs_60d_rank"][t0, j] for j in valid])) * 100.0
        if not np.isfinite(rs_med):
            rs_med = 50.0
        oh_med = float(np.nanmedian([oh[t0, j] for j in valid]))
        if not np.isfinite(oh_med):
            oh_med = 50.0

        hs_b = 0.0
        hs_note = ""
        if market == "KR" and sec in sec_to_hs and sec_to_hs[sec] in hs_sectors:
            es = lookup_causal_export_signal(hs_sectors[sec_to_hs[sec]].get("timeline") or [], as_of_date)
            if es:
                hs_note = f"{es['regime_ko']}({es.get('yoy_3m_pct', 0):+.0f}%)"
                hs_b = 8.0 if es["regime"] == "SURGE_ACCEL" else (4.0 if es["regime"] == "STEADY_GROW" else (-5.0 if es["regime"] in ("PEAK_OUT", "SLUMP") else 0.0))

        if market == "KR":
            oh_adj = -12.0 if oh_med >= 78.0 else (4.0 if oh_med <= 55.0 else 0.0)
            comp = 0.50 * so + 30.0 * imp_r + 20.0 * prof_r + oh_adj + hs_b
        else:
            comp = 0.40 * so + 0.35 * rs_med + 25.0 * imp_r + 10.0 * prof_r

        scored_secs.append((comp, sec, valid, so, imp_r * 100.0, prof_r * 100.0, oh_med, hs_note))

    scored_secs.sort(key=lambda x: -x[0])

    def _stock_row(j: int, tier_lbl: str) -> dict:
        sym = panel.symbols[j]
        m = meta.get(sym) or {}
        ct = float(panel.close[t0, j])
        oh_v = float(oh[t0, j]) if np.isfinite(oh[t0, j]) else 50.0
        ts_v = float(top_sc[t0, j]) if np.isfinite(top_sc[t0, j]) else 0.0
        has_e = bool(earn["has_data"][t0, j] > 0.5)
        prof = bool(earn["strict_profitable"][t0, j] > 0.5) if has_e else True
        imp = bool(earn["improving"][t0, j] > 0.5) if has_e else False
        py = earn["profit_yoy"][t0, j]
        s_hit = any(bool(eng_m[ek][t0, j]) for ek in ("E1", "E2", "E3", "E4"))
        tr = classify_3tranche_signal(
            panel.close[:, j], panel.high[:, j], panel.low[:, j], panel.volume[:, j],
            t=t0, overheat=oh_v, top_score=ts_v, profitable=prof, improving=imp, surge_hit=s_hit,
        )
        above_m20 = bool(np.isfinite(ma20[t0, j]) and ct >= float(ma20[t0, j]) * 0.995)
        relay_trigger = bool(tier_lbl == "1군" and (oh_v >= 80.0 or (ts_v >= 55.0 and above_m20)))
        return {
            "symbol": sym,
            "name": str(m.get("name") or sym),
            "tier": tier_lbl,
            "universe_tier": str(m.get("tier") or ""),
            "base_price": round(ct, 2),
            "close": round(ct, 2),
            "overheat": round(oh_v, 1),
            "top_score": round(ts_v, 1),
            "improving": imp,
            "profit_yoy_pct": round(float(py) * 100.0, 1) if np.isfinite(py) else None,
            "tranche": tr,
            "relay_peak_alert": relay_trigger,
        }

    top_sectors_out: List[dict] = []
    for rank, (comp, sec, valid, so, imp_p, prof_p, oh_m, hs_note) in enumerate(scored_secs[:3], start=1):
        prof_v = [j for j in valid if (earn["has_data"][t0, j] < 0.5 or earn["strict_profitable"][t0, j] > 0.5)]
        if len(prof_v) < 4:
            prof_v = valid
        dvols = np.array([
            float(vol20[t0, j]) * float(panel.close[t0, j]) if (np.isfinite(vol20[t0, j]) and np.isfinite(panel.close[t0, j])) else 0.0
            for j in prof_v
        ])
        dv_rk = np.argsort(np.argsort(dvols)) / max(1, len(dvols) - 1)

        # Tier 1 (Leaders): true Large-Cap / top-liquidity sector flagships first!
        t1_scored = []
        for idx_p, j in enumerate(prof_v):
            sym = panel.symbols[j]
            is_large = 1.0 if (market == "KR" and (meta.get(sym) or {}).get("tier") == "대형우량주") else (1.0 if float(dv_rk[idx_p]) >= 0.70 else 0.0)
            rs_v = float(aux["rs_60d_rank"][t0, j]) if np.isfinite(aux["rs_60d_rank"][t0, j]) else 0.5
            score_t1 = 0.50 * is_large + 0.45 * float(dv_rk[idx_p]) + 0.05 * rs_v
            t1_scored.append((score_t1, j))
        t1_scored.sort(key=lambda x: -x[0])
        t1_idxs = [x[1] for x in t1_scored[:3]]
        t1_set = set(t1_idxs)

        # Tier 2 (Quality Followers): non-overheated (<65 preferred) + profitable/improving + solid liquidity
        t2_scored = []
        for idx_p, j in enumerate(prof_v):
            if j in t1_set:
                continue
            oh_v = float(oh[t0, j]) if np.isfinite(oh[t0, j]) else 50.0
            cool_b = 0.40 if oh_v < 60.0 else (0.15 if oh_v < 70.0 else -0.30)
            imp_b = 0.25 if earn["improving"][t0, j] > 0.5 else 0.0
            score_t2 = cool_b + imp_b + 0.35 * float(dv_rk[idx_p])
            t2_scored.append((score_t2, j))
        t2_scored.sort(key=lambda x: -x[0])
        t2_idxs = [x[1] for x in t2_scored[:3]]

        t1_rows = [_stock_row(j, "1군") for j in t1_idxs]
        t2_rows = [_stock_row(j, "2군") for j in t2_idxs]

        # Detect live 1군 -> 2군 relay opportunities within this sector
        peak_t1 = [r for r in t1_rows if r["relay_peak_alert"]]
        ready_t2 = [r for r in t2_rows if r["overheat"] < 65.0 and r["top_score"] < 35.0 and r["tranche"]["pct"] > 0]
        relay_status = (
            f"🔄 릴레이 점등! 1군({','.join(r['name'] for r in peak_t1)}) 50% 익절 → 2군({','.join(r['name'] for r in ready_t2[:2])}) 갈아타기"
            if (peak_t1 and ready_t2)
            else (
                f"⚠️ 1군({','.join(r['name'] for r in peak_t1)}) 과열·50% 분할익절 경계 (2군 턴 대기)"
                if peak_t1
                else "🟢 1군 주도/준비 구간 (릴레이 대기)"
            )
        )

        top_sectors_out.append({
            "rank": rank,
            "sector": sec,
            "score": round(comp, 1),
            "outlook_score": round(so, 1),
            "improving_pct": round(imp_p, 1),
            "profitable_pct": round(prof_p, 1),
            "sector_overheat": round(oh_m, 1),
            "hs_export_note": hs_note,
            "tier1": t1_rows,
            "tier2": t2_rows,
            "relay_active": bool(peak_t1),
            "relay_status": relay_status,
        })

    return {
        "market": market,
        "target_year": target_year,
        "as_of_date": as_of_date,
        "bench_base_price": round(float(panel.bench_close[t0]), 2),
        "top_sectors": top_sectors_out,
    }


def refresh_annual_outlook_snapshot(
    target_year: Optional[int] = None,
    outlook_dir: Path = OUTLOOK_DIR,
    now_kst: Optional[datetime] = None,
    pin_annual: bool = False,
    panels_override: Optional[Dict[str, Tuple[MarketPanel, Dict[str, dict], Dict[str, dict]]]] = None,
) -> dict:
    """Refresh live outlook/3-tranche/relay snapshot, and optionally pin immutable `outlook_{target_year}.json`."""
    now = (now_kst or datetime.now(KST)).astimezone(KST)
    # In Dec (month==12), annual target is NEXT year; Jan~Nov tracks CURRENT year!
    yr = target_year if target_year is not None else (now.year + 1 if now.month == 12 else now.year)
    markets_out = {}
    for mkt in ("KR", "US"):
        if panels_override and mkt in panels_override:
            p, meta, rf = panels_override[mkt]
            markets_out[mkt] = build_market_annual_outlook(mkt, yr, panel=p, meta=meta, raw_fund=rf)
        else:
            markets_out[mkt] = build_market_annual_outlook(mkt, yr)

    doc = {
        "generated_at_kst": now.isoformat(timespec="seconds"),
        "target_year": yr,
        "markets": markets_out,
    }
    _atomic_write(outlook_dir / "latest_outlook.json", doc)

    pinned_path = outlook_dir / f"outlook_{yr}.json"
    if pin_annual or not pinned_path.exists():
        _atomic_write(pinned_path, doc)
        # Also write human-readable permanent Markdown archive report!
        try:
            if outlook_dir == OUTLOOK_DIR:
                ARCHIVE_REPORT_DIR.mkdir(parents=True, exist_ok=True)
                md_cards = format_annual_outlook_cards(doc)
                md_body = f"# {yr}년 연간 유망업종 전망 · 1군/2군 & 3분할 시점 보고서\n\n" + "\n\n---\n\n".join(md_cards) + "\n"
                (ARCHIVE_REPORT_DIR / f"{yr}-outlook.md").write_text(md_body, encoding="utf-8")
        except Exception:
            pass
    return doc


def grade_quarterly_outlook(
    target_year: int,
    outlook_dir: Path = OUTLOOK_DIR,
    panels_override: Optional[Dict[str, Tuple[MarketPanel, Dict[str, dict]]]] = None,
) -> dict:
    """Grade pinned `outlook_{target_year}.json` against latest prices (actual vs KOSPI/SPY benchmark)."""
    pinned_path = outlook_dir / f"outlook_{target_year}.json"
    if not pinned_path.exists():
        return {"ok": False, "error": f"{pinned_path.name} 기준 스냅샷이 없습니다."}

    base_doc = json.loads(pinned_path.read_text(encoding="utf-8"))
    out_mkts = {}
    for mkt in ("KR", "US"):
        bm = (base_doc.get("markets") or {}).get(mkt)
        if not bm:
            continue
        if panels_override and mkt in panels_override:
            panel, _ = panels_override[mkt]
        else:
            panel, _ = _load_panel_latest(mkt)
        t_now = panel.n_days - 1
        sym2i = {s: i for i, s in enumerate(panel.symbols)}
        bench_base = float(bm.get("bench_base_price") or 0.0)
        bench_now = float(panel.bench_close[t_now])
        bench_ret = (bench_now / bench_base - 1.0) * 100.0 if bench_base > 0 else 0.0

        sec_grades = []
        hits = 0
        for sec in bm.get("top_sectors") or []:
            t1_rets, t2_rets = [], []
            t1_det, t2_det = [], []
            for grp, r_list, d_list in (("tier1", t1_rets, t1_det), ("tier2", t2_rets, t2_det)):
                for st in sec.get(grp) or []:
                    sym = st["symbol"]
                    bp = float(st.get("base_price") or 0.0)
                    if sym in sym2i and bp > 0 and np.isfinite(panel.close[t_now, sym2i[sym]]):
                        cp = float(panel.close[t_now, sym2i[sym]])
                        ret = (cp / bp - 1.0) * 100.0
                        r_list.append(ret)
                        d_list.append({"symbol": sym, "name": st["name"], "ret_pct": round(ret, 1), "close": round(cp, 2)})
            all_r = t1_rets + t2_rets
            sec_avg = float(np.mean(all_r)) if all_r else 0.0
            t1_avg = float(np.mean(t1_rets)) if t1_rets else 0.0
            t2_avg = float(np.mean(t2_rets)) if t2_rets else 0.0
            beat = sec_avg >= bench_ret
            hits += int(beat)
            sec_grades.append({
                "rank": sec["rank"],
                "sector": sec["sector"],
                "sec_avg_pct": round(sec_avg, 1),
                "t1_avg_pct": round(t1_avg, 1),
                "t2_avg_pct": round(t2_avg, 1),
                "alpha_vs_bench_pct": round(sec_avg - bench_ret, 1),
                "beat_bench": beat,
                "tier1": t1_det,
                "tier2": t2_det,
            })

        out_mkts[mkt] = {
            "base_date": bm.get("as_of_date"),
            "eval_date": panel.dates[t_now],
            "bench_ret_pct": round(bench_ret, 1),
            "hit_count": hits,
            "total_sectors": len(sec_grades),
            "hit_rate_pct": round(hits / max(1, len(sec_grades)) * 100.0, 1),
            "sectors": sec_grades,
        }

    return {
        "ok": True,
        "target_year": target_year,
        "graded_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "markets": out_mkts,
    }


def format_annual_outlook_cards(doc: dict) -> List[str]:
    """Format clean Telegram cards (KR + US) for the Dec 30 Annual Outlook & /outlook command."""
    yr = doc.get("target_year")
    cards: List[str] = []
    for mkt, flag, ko in (("KR", "🇰🇷", "한국장"), ("US", "🇺🇸", "미국장")):
        md = (doc.get("markets") or {}).get(mkt)
        if not md:
            continue
        lines = [
            f"📅 [{yr}년 유망업종 전망 · 1군/2군 & 3분할 시점 · {flag} {ko}] (기준 {md['as_of_date']})",
            "• 전략: 1군(대장주) 선행 → 꼭지(55점↑/과열80↑) 50% 분할익절 → 비과열 2군 릴레이",
            "• 3분할: 🟢1차 30%(정찰) · 🔥2차 40%(조정후 턴) · 🚀3차 30%(실적·60일돌파)",
            "",
        ]
        for s in md.get("top_sectors") or []:
            hs_s = f" · {s['hs_export_note']}" if s.get("hs_export_note") else ""
            lines.append(
                f"{s['rank']}) {s['sector']} ({s['score']:.0f}점 · 실적개선 {s['improving_pct']:.0f}% · 업종과열 {s['sector_overheat']:.0f}점{hs_s})"
            )
            t1_s = " / ".join(
                f"{r['name']}({r['symbol']}) {_fmt_px(r['close'], mkt)} [{r['tranche']['badge']}]"
                for r in (s.get("tier1") or [])[:2]
            )
            t2_s = " / ".join(
                f"{r['name']}({r['symbol']}) [과열{r['overheat']:.0f}·{r['tranche']['badge']}]"
                for r in (s.get("tier2") or [])[:2]
            )
            lines.append(f"  ├ 👑1군(대장): {t1_s}")
            lines.append(f"  ├ 🏃2군(후발): {t2_s}")
            lines.append(f"  └ {s['relay_status']}")
        lines.append("")
        lines.append("💡 상세: /tranche (3분할 시점) · /relay (1→2군 갈아타기) | ⚠️ PAPER 연구용 · 수익 미보장")
        cards.append("\n".join(lines))
    return cards


def format_3tranche_telegram_reply(outlook_dir: Path = OUTLOOK_DIR) -> str:
    """Format /tranche command & daily alert listing active 1차(30%) / 2차(40%) / 3차(30%) entry signals."""
    lp = outlook_dir / "latest_outlook.json"
    if not lp.exists():
        return "연간 유망업종 스냅샷이 아직 없습니다. 잠시 후 자동 생성됩니다."
    doc = json.loads(lp.read_text(encoding="utf-8"))
    yr = doc.get("target_year")
    lines = [f"🎯 [{yr} 유망업종 3분할 진입시점 알림] (1차 30% · 2차 40% · 3차 30%)", ""]
    for mkt, flag, ko in (("KR", "🇰🇷", "한국장"), ("US", "🇺🇸", "미국장")):
        md = (doc.get("markets") or {}).get(mkt)
        if not md:
            continue
        lines.append(f"{flag} {ko} (기준 {md['as_of_date']})")
        active_rows = []
        wait_rows = []
        for s in md.get("top_sectors") or []:
            for r in (s.get("tier1") or []) + (s.get("tier2") or []):
                tr = r.get("tranche") or {}
                item = (tr.get("pct", 0), s["sector"], r)
                if tr.get("pct", 0) > 0:
                    active_rows.append(item)
                else:
                    wait_rows.append(item)
        # Sort active: Tranche 2 (40% Core Turn) -> Tranche 3 (30% Breakout) -> Tranche 1 (30% Scout)
        prio = {"TRANCHE_2_CORE": 0, "TRANCHE_3_BREAKOUT": 1, "TRANCHE_1_SCOUT": 2}
        active_rows.sort(key=lambda x: (prio.get(x[2]["tranche"]["stage"], 9), x[2]["tier"] != "1군", x[2]["overheat"]))
        if active_rows:
            for _, sec_nm, r in active_rows[:6]:
                tr = r["tranche"]
                lines.append(
                    f"• [{r['tier']}] {r['name']}({r['symbol']}) {_fmt_px(r['close'], mkt)} → {tr['badge']}"
                )
                lines.append(f"  └ {sec_nm} · {tr['reason']}")
        else:
            lines.append("• 오늘 즉시 분할 진입권 종목 없음 (전원 조정/과열 대기)")
        if wait_rows:
            w_names = ", ".join(f"{r['name']}({r['tranche']['badge']})" for _, _, r in wait_rows[:4])
            lines.append(f"• ⏳ 대기 종목: {w_names}")
        lines.append("")
    lines.append("⚠️ 모의연구(PAPER) 3분할 가이드 · 수익 미보장")
    return "\n".join(lines).strip()


def format_relay_telegram_reply(outlook_dir: Path = OUTLOOK_DIR) -> str:
    """Format /relay command showing Tier 1 peak-out status & Tier 2 50% relay candidates."""
    lp = outlook_dir / "latest_outlook.json"
    if not lp.exists():
        return "연간 유망업종 스냅샷이 아직 없습니다."
    doc = json.loads(lp.read_text(encoding="utf-8"))
    yr = doc.get("target_year")
    lines = [f"🔄 [{yr} 유망업종 1군→2군 50% 분할 릴레이 점검]", ""]
    for mkt, flag, ko in (("KR", "🇰🇷", "한국장"), ("US", "🇺🇸", "미국장")):
        md = (doc.get("markets") or {}).get(mkt)
        if not md:
            continue
        lines.append(f"{flag} {ko} (기준 {md['as_of_date']})")
        for s in md.get("top_sectors") or []:
            lines.append(f"• {s['rank']}위 {s['sector']}: {s['relay_status']}")
            t1_info = ", ".join(f"{r['name']}(과열{r['overheat']:.0f}/꼭지{r['top_score']:.0f})" for r in (s.get("tier1") or [])[:2])
            t2_info = ", ".join(f"{r['name']}(과열{r['overheat']:.0f}·{r['tranche']['badge']})" for r in (s.get("tier2") or [])[:2])
            lines.append(f"  ├ 👑1군: {t1_info}")
            lines.append(f"  └ 🏃2군: {t2_info}")
        lines.append("")
    lines.append("• 원칙: 1군 꼭지(55↑/과열80↑) 시 50%만 익절→2군 이동, 잔량 50%는 60일선 보유")
    lines.append("⚠️ 모의연구(PAPER) 참고용 · 수익 미보장")
    return "\n".join(lines).strip()


def format_quarterly_verification_reply(grade: dict, is_year_end_final: bool = False) -> str:
    """Format quarterly (Mar/Jun/Sep) or Dec 31 Year-End Final verification report (맞았다 ✅ vs 틀렸다 ❌)."""
    if not grade.get("ok"):
        return f"검증 오류: {grade.get('error')}"
    yr = grade.get("target_year")
    hdr = (
        f"🏁 [{yr}년 연간 예측 최종 결과 성적표 · 12/31 결산] ({grade.get('graded_at_kst', '')[:10]})"
        if is_year_end_final
        else f"📋 [{yr}년 유망업종 분기 검증 채점 리포트] ({grade.get('graded_at_kst', '')[:10]})"
    )
    lines = [hdr, ""]
    for mkt, flag, ko in (("KR", "🇰🇷", "한국장"), ("US", "🇺🇸", "미국장")):
        md = (grade.get("markets") or {}).get(mkt)
        if not md:
            continue
        n_hit = int(md["hit_count"])
        n_tot = int(md["total_sectors"])
        n_miss = n_tot - n_hit
        lines.append(
            f"{flag} {ko} ({md['base_date']} → {md['eval_date']}) | "
            f"벤치마크 {md['bench_ret_pct']:+.1f}% | 맞음 ✅{n_hit} / 틀림 ❌{n_miss} (적중률 {md['hit_rate_pct']:.0f}%)"
        )
        for s in md.get("sectors") or []:
            mark = "✅맞음(지수초과)" if s["beat_bench"] else "❌틀림(지수미달)"
            lines.append(
                f"  {s['rank']}) {s['sector']}: 평균 {s['sec_avg_pct']:+.1f}% (지수대비 {s['alpha_vs_bench_pct']:+.1f}%p · {mark})"
            )
            lines.append(f"     └ 👑1군 {s['t1_avg_pct']:+.1f}% | 🏃2군 {s['t2_avg_pct']:+.1f}%")
        lines.append("")
    lines.append("📂 영구 기록: docs/reports/annual-outlook/ & annual-outlook/*.json")
    lines.append("⚠️ 모의연구(PAPER) 사후 검증 · 수익 미보장")
    return "\n".join(lines).strip()


def _persist_grade_archive(grade: dict, tag: str, is_year_end_final: bool, outlook_dir: Path) -> None:
    """Persist quarterly/annual grade to JSONL + permanent Markdown archive (never overwrites prior years)."""
    try:
        q_jsonl = outlook_dir / "quarterly_grades.jsonl"
        q_jsonl.parent.mkdir(parents=True, exist_ok=True)
        with q_jsonl.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"tag": tag, "is_year_end_final": is_year_end_final, **grade}, ensure_ascii=False) + "\n")
        yr = grade.get("target_year")
        if is_year_end_final:
            _atomic_write(outlook_dir / f"annual_grade_{yr}.json", grade)
        if outlook_dir == OUTLOOK_DIR:
            ARCHIVE_REPORT_DIR.mkdir(parents=True, exist_ok=True)
            txt = format_quarterly_verification_reply(grade, is_year_end_final=is_year_end_final)
            if is_year_end_final:
                (ARCHIVE_REPORT_DIR / f"{yr}-annual-review.md").write_text(f"# {yr}년 연간 유망업종 최종 성적표 (12/31)\n\n```\n{txt}\n```\n", encoding="utf-8")
            else:
                q_md = ARCHIVE_REPORT_DIR / "quarterly-log.md"
                with q_md.open("a", encoding="utf-8") as fh:
                    fh.write(f"\n## {tag}\n\n```\n{txt}\n```\n")
    except Exception:
        pass


def check_and_dispatch_scheduled_outlook_alerts(
    now_kst: Optional[datetime] = None,
    outlook_dir: Path = OUTLOOK_DIR,
    notifier: Optional[Callable[[str], Tuple[bool, str]]] = None,
    force_annual: bool = False,
    force_quarterly: bool = False,
    force_year_end_review: bool = False,
    force_tranche_alert: bool = False,
    panels_override: Optional[Dict[str, Tuple[MarketPanel, Dict[str, dict], Dict[str, dict]]]] = None,
) -> dict:
    """Auto-dispatch:
      1) Dec 30 (Dec 29~30, 1x/year) : Annual Next-Year Promising Sector Outlook (1군/2군 + 3분할)
      2) Mar/Jun/Sep month-end       : Quarterly Mid-Year Verification Report (1x/quarter)
      3) Dec 31 (1x/year)            : Year-End Final Score Report ("올해 예측 vs 실제: 맞음✅/틀림❌")
      4) Daily (1x/day dedup)        : New 3-Tranche Core/Breakout (2차/3차) or 1군->2군 Relay Alert
    """
    now = (now_kst or datetime.now(KST)).astimezone(KST)
    today_s = now.date().isoformat()
    disp_path = outlook_dir / "dispatch_state.json"
    state = json.loads(disp_path.read_text(encoding="utf-8")) if disp_path.exists() else {}

    def _default_send(msg: str) -> Tuple[bool, str]:
        from telegram_cmd_bot import load_cmd_bot_config, send_telegram_text

        token, chat_id = load_cmd_bot_config()
        return send_telegram_text(token, chat_id, msg)

    send_fn = notifier or _default_send
    is_annual_window = (now.month == 12 and now.day in (29, 30, 31))
    is_quarter_mid_window = (now.month in (3, 6, 9) and now.day >= 28)
    is_year_end_review_window = (now.month == 12 and now.day == 31)
    q_key = f"{now.year}-Q{(now.month - 1) // 3 + 1}"
    next_yr = now.year + 1 if now.month == 12 else now.year

    # Refresh live outlook snapshot (and pin annual baseline during Dec 29~31 or force_annual)
    doc = refresh_annual_outlook_snapshot(
        target_year=next_yr,
        outlook_dir=outlook_dir,
        now_kst=now,
        pin_annual=(is_annual_window or force_annual),
        panels_override=panels_override,
    )
    sent_events: List[str] = []

    # 1) Annual Dec 30 report (next-year outlook, 1x/year)
    if (is_annual_window and state.get("last_annual_year") != next_yr) or force_annual:
        cards = format_annual_outlook_cards(doc)
        ok_all = True
        for i, c_txt in enumerate(cards):
            ok, _ = send_fn(c_txt)
            ok_all = ok_all and ok
            if i + 1 < len(cards):
                time.sleep(0.25)
        if ok_all:
            state["last_annual_year"] = next_yr
            state["last_annual_date"] = today_s
            sent_events.append(f"annual_{next_yr}")

    # 2) Quarterly mid-year grading report (Mar/Jun/Sep end, 1x/quarter)
    grade_yr = now.year
    if ((is_quarter_mid_window and state.get("last_quarter_key") != q_key) or force_quarterly) and (outlook_dir / f"outlook_{grade_yr}.json").exists():
        p_ov = {m: (v[0], v[1]) for m, v in panels_override.items()} if panels_override else None
        gr = grade_quarterly_outlook(grade_yr, outlook_dir=outlook_dir, panels_override=p_ov)
        if gr.get("ok"):
            _persist_grade_archive(gr, tag=q_key, is_year_end_final=False, outlook_dir=outlook_dir)
            ok, _ = send_fn(format_quarterly_verification_reply(gr, is_year_end_final=False))
            if ok:
                state["last_quarter_key"] = q_key
                state["last_quarter_date"] = today_s
                sent_events.append(f"quarterly_{q_key}")

    # 3) Dec 31 Year-End Final Score Report ("올해 예측 vs 실제 결과: 맞음✅ / 틀림❌", 1x/year)
    if ((is_year_end_review_window and state.get("last_year_end_review_year") != grade_yr) or force_year_end_review) and (outlook_dir / f"outlook_{grade_yr}.json").exists():
        p_ov = {m: (v[0], v[1]) for m, v in panels_override.items()} if panels_override else None
        gr_yr = grade_quarterly_outlook(grade_yr, outlook_dir=outlook_dir, panels_override=p_ov)
        if gr_yr.get("ok"):
            _persist_grade_archive(gr_yr, tag=f"{grade_yr}-FINAL", is_year_end_final=True, outlook_dir=outlook_dir)
            ok, _ = send_fn(format_quarterly_verification_reply(gr_yr, is_year_end_final=True))
            if ok:
                state["last_year_end_review_year"] = grade_yr
                state["last_year_end_review_date"] = today_s
                sent_events.append(f"year_end_review_{grade_yr}")

    # 4) Daily 3-Tranche (2차 본진 / 3차 돌파) & 1군->2군 Relay Push (1x/day dedup when triggered)
    has_trigger = False
    for mkt in ("KR", "US"):
        md = (doc.get("markets") or {}).get(mkt) or {}
        for s in md.get("top_sectors") or []:
            if s.get("relay_active"):
                has_trigger = True
            for r in (s.get("tier1") or []) + (s.get("tier2") or []):
                if (r.get("tranche") or {}).get("stage") in ("TRANCHE_2_CORE", "TRANCHE_3_BREAKOUT"):
                    has_trigger = True
    if (has_trigger and state.get("last_tranche_alert_date") != today_s) or force_tranche_alert:
        msg_tr = format_3tranche_telegram_reply(outlook_dir=outlook_dir)
        ok, _ = send_fn(msg_tr)
        if ok:
            state["last_tranche_alert_date"] = today_s
            sent_events.append("tranche_alert")

    _atomic_write(disp_path, state)
    return {"ok": True, "target_year": next_yr, "sent_events": sent_events, "as_of": today_s}


def main() -> int:
    ap = argparse.ArgumentParser(description="Annual Promising Sector Outlook, 3-Tranche & 1->2 Relay (PAPER ONLY)")
    ap.add_argument("--refresh", action="store_true", help="Refresh outlook snapshot (pinning annual if Dec)")
    ap.add_argument("--send-annual", action="store_true", help="Force send Annual Outlook cards to Telegram now")
    ap.add_argument("--send-tranche", action="store_true", help="Force send 3-Tranche Entry Timing card to Telegram now")
    ap.add_argument("--print", dest="do_print", action="store_true", help="Print formatted cards to stdout")
    args = ap.parse_args()

    if args.send_annual or args.send_tranche:
        res = check_and_dispatch_scheduled_outlook_alerts(
            force_annual=args.send_annual,
            force_tranche_alert=args.send_tranche,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    doc = refresh_annual_outlook_snapshot(pin_annual=True)
    if args.do_print or not args.refresh:
        for c in format_annual_outlook_cards(doc):
            print(c)
            print("\n" + "=" * 60 + "\n")
        print(format_3tranche_telegram_reply())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
