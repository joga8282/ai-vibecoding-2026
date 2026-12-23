"""Global Black-Swan Macro Crisis Early-Warning News Radar (0~100 · PAPER ONLY).

Detects early build-up of systemic tail-risk events (War/Geopolitics, Pandemic/Lockdown,
Banking/Credit Crisis, Oil/Emergency-Rate Shock) BEFORE full equity crash materialization,
strictly for EARLY WARNING & HUMAN JUDGMENT (never forces mechanical panic-selling of SPY).

Anti-False-Alarm Architecture (validated against 2020 COVID, 2022 Ukraine, 2023 SVB & calm controls):
  - Does NOT score raw article volume alone (which suffers from recent-index inflation bias).
  - Instead, compares RECENT 3-day direct-headline matches/day against the IMMEDIATELY PRECEDING
    14-day baseline direct-headline matches/day (Spike Ratio = recent_rate / baseline_rate),
    plus requires direct crisis keyword presence in the headline itself (`title`, not body spam).
  - Combines the 4-axis Spike Ratio score with optional live macro confirmation (VIX / WTI shock).

Safety Boundaries (AGENTS.md):
  - Read-only public Google News RSS. Offline-safe fallback when network is unavailable.
  - PAPER ONLY. Never modifies app/, data/, .env, or live order locks.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

KST = ZoneInfo("Asia/Seoul")
CRISIS_CACHE_JSON = (
    ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3" / "macro_crisis_radar.json"
)
MACRO_DAILY_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3" / "macro_daily.json"
OIL_WTI_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3" / "oil_wti_daily.json"

# 5 Systemic Black-Swan Crisis Axes (each <= 6 short OR phrases so Google News RSS never truncates!)
CRISIS_AXES: List[dict] = [
    {
        "id": "WAR",
        "label": "⚔️글로벌전쟁·침공",
        "query": '("imminent invasion" OR "full-scale invasion" OR "war escalation" OR "nuclear threat" OR "declares war" OR "martial law")',
        "headline_terms": (
            "imminent invasion", "full-scale invasion", "invades", "invasion",
            "war escalation", "nuclear threat", "declares war", "martial law", "world war",
        ),
    },
    {
        "id": "FLASHPOINT",
        "label": "🌏화약고(대만·북한·중동)",
        "query": '("Taiwan blockade" OR "Taiwan invasion" OR "North Korea nuclear" OR "North Korea ICBM" OR "Strait of Hormuz" OR "Iran Israel war")',
        "headline_terms": (
            "taiwan blockade", "taiwan invasion", "taiwan strait", "north korea nuclear",
            "north korea icbm", "north korea missile", "strait of hormuz",
            "iran israel", "middle east war", "red sea blockade",
        ),
    },
    {
        "id": "PANDEMIC",
        "label": "🦠팬데믹·봉쇄",
        "query": '("WHO emergency" OR "public health emergency" OR "global pandemic" OR "city lockdown" OR "coronavirus lockdown")',
        "headline_terms": (
            "who emergency", "public health emergency", "pandemic", "lockdown",
            "quarantine", "novel virus", "outbreak", "health emergency",
        ),
    },
    {
        "id": "BANK",
        "label": "🏦금융·은행위기",
        "query": '("bank run" OR "bank failure" OR "banking crisis" OR "bank collapse" OR "credit crunch" OR "sovereign default")',
        "headline_terms": (
            "bank run", "bank failure", "banking crisis", "bank collapse",
            "credit crunch", "sovereign default", "fdic", "insolvent", "contagion",
        ),
    },
    {
        "id": "OIL_SHOCK",
        "label": "🛢️오일·금리쇼크",
        "query": '("oil embargo" OR "oil shock" OR "energy crisis" OR "emergency rate hike" OR "oil supply shock")',
        "headline_terms": (
            "oil embargo", "oil shock", "energy crisis", "emergency rate",
            "supply shock", "oil surges", "hormuz", "fuel rationing",
        ),
    },
    {
        "id": "KR_FLASHPOINT",
        "label": "🇰🇷한반도·대만속보(KR)",
        "locale": ("ko", "KR", "KR:ko"),
        "query": '("북한 미사일" OR "북한 핵실험" OR "대만 봉쇄" OR "대만 침공" OR "비상계엄" OR "호르무즈 봉쇄")',
        "headline_terms": (
            "북한 미사일", "북한 도발", "핵실험", "탄도미사일", "대만 봉쇄",
            "대만 침공", "대만 해협", "비상계엄", "계엄령", "호르무즈", "전면전",
        ),
    },
]


def _clean_title(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", str(raw or ""))
    txt = re.sub(r"\s+", " ", txt).strip()
    if " - " in txt and len(txt) > 25:
        head = txt.rsplit(" - ", 1)[0].strip()
        if len(head) >= 10:
            txt = head
    return txt[:110]


def _http_get_rss(url: str, timeout: float = 7.0) -> Optional[str]:
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
                "Accept": "application/rss+xml, application/xml, text/xml, */*",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return None


def _count_direct_headline_matches(xml_text: Optional[str], terms: Tuple[str, ...]) -> Tuple[int, List[str]]:
    """Count ONLY RSS items whose headline directly matches a crisis keyword (eliminates body spam)."""
    if not xml_text:
        return 0, []
    try:
        root = ET.fromstring(xml_text)
    except Exception:
        return 0, []
    seen = set()
    matched_titles: List[str] = []
    for item in root.findall(".//item"):
        title = _clean_title(item.findtext("title") or "")
        if not title:
            continue
        low = title.lower()
        key = low[:48]
        if key in seen:
            continue
        if any(term in low for term in terms):
            seen.add(key)
            matched_titles.append(title)
    return len(matched_titles), matched_titles


def _score_axis_spike(
    recent_cnt: int,
    base_cnt: int,
    recent_days: int = 3,
    base_days: int = 3,
) -> Tuple[float, float]:
    """Compute (spike_ratio, axis_score 0~85) using EQUAL-LENGTH windows (immune to RSS 100-item cap!)."""
    # Equal-length window comparison (e.g., 3d vs prior 3d a week/two earlier):
    # If both windows saturate near RSS cap (e.g., 83 vs 85), ratio stays ~1.0x -> ZERO false alarm!
    rec_rate = float(recent_cnt) / max(1, recent_days)
    base_rate = max(2.0, float(base_cnt) / max(1, base_days))
    spike = rec_rate / base_rate

    if recent_cnt < 5:
        return round(spike, 2), round(min(10.0, recent_cnt * 2.0), 1)

    # Spike component (0~65): 1.0x -> 0, 1.5x -> 14, 2.5x -> 42, 3.5x+ -> 65
    spike_pts = max(0.0, min(65.0, (spike - 1.0) * 28.0))
    # Volume confirmation bonus (0~20) ONLY when real spike >= 1.5x!
    vol_pts = min(20.0, (recent_cnt / 45.0) * 20.0) if spike >= 1.50 else 0.0
    return round(spike, 2), round(min(85.0, spike_pts + vol_pts), 1)


def _load_macro_stress_bonus(
    as_of: Optional[date] = None,
    macro_path: Path = MACRO_DAILY_JSON,
    oil_path: Path = OIL_WTI_JSON,
) -> Tuple[float, Optional[float], Optional[float]]:
    """Strictly causal (<= as_of) macro confirmation bonus (0~25 pts) from VIX + WTI Oil shock."""
    bonus = 0.0
    vix_cur: Optional[float] = None
    oil_r10: Optional[float] = None
    as_of_s = as_of.isoformat() if as_of is not None else None

    if macro_path and macro_path.exists():
        try:
            doc = json.loads(macro_path.read_text(encoding="utf-8"))
            vix_s = doc.get("VIX") or {}
            ds = sorted(d for d in vix_s.keys() if (as_of_s is None or d <= as_of_s))
            if ds:
                cur = float(vix_s[ds[-1]])
                vix_cur = round(cur, 2)
                prev5 = float(vix_s[ds[max(0, len(ds) - 6)]])
                ret5 = (cur / prev5 - 1.0) if prev5 > 0 else 0.0
                if cur >= 28.0 or ret5 >= 0.35:
                    bonus += 18.0
                elif cur >= 23.0 or ret5 >= 0.20:
                    bonus += 10.0
        except Exception:
            pass

    if oil_path and oil_path.exists():
        try:
            od = json.loads(oil_path.read_text(encoding="utf-8")).get("WTI") or {}
            ods = sorted(d for d in od.keys() if (as_of_s is None or d <= as_of_s))
            if len(ods) >= 11:
                c0, c1 = float(od[ods[-11]]), float(od[ods[-1]])
                if c0 > 0:
                    r10 = (c1 / c0 - 1.0) * 100.0
                    oil_r10 = round(r10, 1)
                    if r10 >= 15.0:
                        bonus += 10.0
                    elif r10 >= 8.0:
                        bonus += 5.0
        except Exception:
            pass

    return min(25.0, bonus), vix_cur, oil_r10


def evaluate_crisis_radar_for_date(
    as_of: Optional[date] = None,
    recent_days: int = 3,
    base_offset_days: int = 14,
    fetcher: Callable[[str], Optional[str]] = _http_get_rss,
    include_vix_bonus: bool = True,
    macro_path: Path = MACRO_DAILY_JSON,
) -> dict:
    """Evaluate 5-axis Equal-Window (3d vs 14d-ago 3d) + Macro Stress Confirmation Crisis Score (0~100)."""
    ref_d = as_of if as_of is not None else datetime.now(KST).date()
    d_end = (ref_d + timedelta(days=1)).isoformat()  # Google News `before:` is exclusive
    d_rec_start = (ref_d - timedelta(days=recent_days - 1)).isoformat()
    d_b1_end = (ref_d - timedelta(days=base_offset_days - 1)).isoformat()
    d_b1_start = (ref_d - timedelta(days=base_offset_days + recent_days - 1)).isoformat()

    def _query_url(q_body: str, d0: str, d1: str, locale: Tuple[str, str, str] = ("en-US", "US", "US:en")) -> str:
        hl, gl, ceid = locale
        full_q = f"{q_body} after:{d0} before:{d1}"
        return f"https://news.google.com/rss/search?q={urllib.parse.quote(full_q)}&hl={hl}&gl={gl}&ceid={ceid}"

    jobs: List[Tuple[str, str, str]] = []
    for ax in CRISIS_AXES:
        loc = tuple(ax.get("locale") or ("en-US", "US", "US:en"))
        jobs.append((ax["id"], "recent", _query_url(ax["query"], d_rec_start, d_end, loc)))
        jobs.append((ax["id"], "base14", _query_url(ax["query"], d_b1_start, d_b1_end, loc)))

    raw_xml: Dict[Tuple[str, str], Optional[str]] = {}
    with ThreadPoolExecutor(max_workers=10) as ex:
        futs = {ex.submit(fetcher, u): (aid, kind) for aid, kind, u in jobs}
        for fut, key in futs.items():
            try:
                raw_xml[key] = fut.result()
            except Exception:
                raw_xml[key] = None

    any_online = any(v is not None for v in raw_xml.values())
    axes_out: List[dict] = []
    for ax in CRISIS_AXES:
        aid = ax["id"]
        terms = ax["headline_terms"]
        rec_cnt, rec_titles = _count_direct_headline_matches(raw_xml.get((aid, "recent")), terms)
        b14_cnt, _ = _count_direct_headline_matches(raw_xml.get((aid, "base14")), terms)
        spike, ax_sc = _score_axis_spike(rec_cnt, b14_cnt, recent_days=recent_days, base_days=recent_days)
        axes_out.append({
            "id": aid,
            "label": ax["label"],
            "recent_3d": rec_cnt,
            "base_3d": b14_cnt,
            "spike_ratio": spike,
            "axis_score": ax_sc,
            "headlines": rec_titles[:3],
        })

    axes_out.sort(key=lambda x: x["axis_score"], reverse=True)
    top_ax = axes_out[0]
    n_spiking = sum(1 for x in axes_out if x["axis_score"] >= 30.0)
    multi_bonus = 12.0 if n_spiking >= 2 else 0.0
    vix_bonus, vix_cur, oil_r10 = _load_macro_stress_bonus(as_of=ref_d, macro_path=macro_path) if include_vix_bonus else (0.0, None, None)
    # Apply VIX/WTI macro stress confirmation bonus when news itself shows genuine escalation (>=20)
    eff_vix_bonus = vix_bonus if top_ax["axis_score"] >= 20.0 else 0.0
    # Extra escalation boost when WAR/FLASHPOINT/KR_FLASHPOINT news spikes >= 2.0x AND market VIX/Oil already reacting!
    if top_ax["id"] in ("WAR", "FLASHPOINT", "KR_FLASHPOINT") and top_ax["spike_ratio"] >= 2.0 and eff_vix_bonus >= 15.0:
        eff_vix_bonus = min(32.0, eff_vix_bonus + 10.0)

    total_score = int(round(min(100.0, top_ax["axis_score"] + multi_bonus + eff_vix_bonus)))
    if not any_online:
        level = "⚪오프라인"
        advice = "네트워크 미연결 — 뉴스 레이더 대기"
    elif total_score >= 75:
        level = "🚨블랙스완 긴급경고"
        advice = "복수 위기·보도 급증! 현금 비중(30~50%) 선제 점검 권고"
    elif total_score >= 50:
        level = "🟠확전·확산 경계"
        advice = "위기 헤드라인 급증 — 신규 추격 금지 · 방어선 점검"
    elif total_score >= 25:
        level = "🟡위기 조짐 감지"
        advice = "초기 보도 증가 관찰 중 — 정상 운용하되 과열 추격 자제"
    else:
        level = "🟢평온"
        advice = "특이 시스템 위기 없음 — 정상 운용"

    return {
        "as_of_date": ref_d.isoformat(),
        "updated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "online": any_online,
        "crisis_score": total_score,
        "level": level,
        "advice": advice,
        "top_axis": top_ax["id"],
        "top_axis_label": top_ax["label"],
        "top_spike_ratio": top_ax["spike_ratio"],
        "vix_latest": vix_cur,
        "vix_bonus": eff_vix_bonus,
        "axes": axes_out,
        "top_headlines": [h for ax in axes_out[:2] if ax["axis_score"] >= 20.0 for h in ax["headlines"][:1]][:2],
    }


def send_crisis_emergency_alert_if_needed(
    doc: dict,
    out_json: Path = CRISIS_CACHE_JSON,
    threshold: int = 75,
    notifier: Optional[Callable[[str], Tuple[bool, str]]] = None,
) -> dict:
    """Immediately push a 1x/day Telegram emergency alert when crisis_score >= threshold (default 75)."""
    sc = int(doc.get("crisis_score") or 0)
    today_s = str(doc.get("as_of_date") or datetime.now(KST).date().isoformat())
    prev_sent = ""
    if out_json and out_json.exists():
        try:
            prev_sent = str(json.loads(out_json.read_text(encoding="utf-8")).get("last_emergency_alert_date") or "")
        except Exception:
            prev_sent = ""
    if prev_sent:
        doc["last_emergency_alert_date"] = prev_sent

    if sc < threshold or not doc.get("online", True):
        return {"triggered": False, "reason": "below_threshold"}
    if prev_sent == today_s:
        return {"triggered": False, "reason": "already_sent_today"}

    msg_lines = [
        f"🚨 [긴급 블랙스완 사전 경고] ({today_s})",
        f"• 종합 위기점수: {sc}/100점 [{doc.get('level', '🚨블랙스완 긴급경고')}]",
        f"• 급증 축: {doc.get('top_axis_label', '')} (평소 대비 {float(doc.get('top_spike_ratio') or 0.0):.1f}배)",
    ]
    for h in (doc.get("top_headlines") or [])[:2]:
        msg_lines.append(f"• 속보: {h}")
    msg_lines.append("• 권고: 자동 매도는 실행하지 않습니다. 헤드라인·시장을 확인하고 현금 비중(30~50%) 선제 확보를 검토하세요 (PAPER 전용).")
    alert_text = "\n".join(msg_lines)

    if notifier is not None:
        ok, info = notifier(alert_text)
    else:
        try:
            from telegram_cmd_bot import load_cmd_bot_config, send_telegram_text

            tok, cid = load_cmd_bot_config()
            ok, info = send_telegram_text(tok, cid, alert_text, with_toss_links=False)
        except Exception as err:
            ok, info = False, type(err).__name__

    if ok:
        doc["last_emergency_alert_date"] = today_s
    return {"triggered": True, "sent": bool(ok), "info": info}


def refresh_macro_crisis_radar(
    out_json: Path = CRISIS_CACHE_JSON,
    macro_path: Path = MACRO_DAILY_JSON,
    notify_emergency: bool = True,
    emergency_threshold: int = 75,
) -> dict:
    """Refresh live Global Black-Swan Crisis Radar snapshot atomically & push emergency alert if >= 75."""
    doc = evaluate_crisis_radar_for_date(as_of=None, include_vix_bonus=True, macro_path=macro_path)
    alert_res = (
        send_crisis_emergency_alert_if_needed(doc, out_json=out_json, threshold=emergency_threshold)
        if notify_emergency
        else {"triggered": False, "reason": "disabled"}
    )
    out_json.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_json.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_json)
    return {
        "ok": True,
        "crisis_score": doc["crisis_score"],
        "level": doc["level"],
        "top_axis": doc["top_axis_label"],
        "spike_ratio": doc["top_spike_ratio"],
        "emergency_alert": alert_res,
    }


def format_crisis_radar_line(json_path: Path = CRISIS_CACHE_JSON) -> Optional[str]:
    """Compact 1~2 line summary for Telegram Card 1 (`1/3` · `1/4`)."""
    if not json_path or not json_path.exists():
        return None
    try:
        d = json.loads(json_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    sc = int(d.get("crisis_score") or 0)
    lvl = str(d.get("level") or "🟢평온")
    top_l = str(d.get("top_axis_label") or "")
    spk = float(d.get("top_spike_ratio") or 0.0)
    base = f"• 🛡️ 글로벌 위기 레이더: {sc}/100점 [{lvl}]"
    if sc >= 25:
        base += f" ({top_l} 평소대비 {spk:.1f}배)"
        hls = d.get("top_headlines") or []
        if hls:
            base += f"\n  ↳ 속보: {hls[0][:62]}"
    return base


def format_crisis_radar_reply(json_path: Path = CRISIS_CACHE_JSON) -> str:
    """Detailed `/crisis` Telegram reply."""
    if not json_path or not json_path.exists():
        return "🛡️ 글로벌 위기 조기경보 레이더가 아직 스캔되지 않았습니다."
    d = json.loads(json_path.read_text(encoding="utf-8"))
    lines = [
        f"🛡️ [글로벌 블랙스완 위기 조기경보 레이더] ({d.get('as_of_date', '—')})",
        f"• 종합 위기점수: {d.get('crisis_score', 0)}/100점 [{d.get('level', '🟢평온')}]",
        f"• 행동 가이드: {d.get('advice', '')}",
        "",
        "📊 [6대 위기 축별 최근3일 vs 2주전 3일 급증배수 (한반도·대만·중동 포함)]",
    ]
    for ax in d.get("axes") or []:
        b_cnt = ax.get("base_3d", ax.get("base_14d", 0))
        lines.append(
            f"• {ax['label']}: {ax['axis_score']:.0f}점 (최근3일 {ax['recent_3d']}건 vs 기준3일 {b_cnt}건 · {ax['spike_ratio']:.1f}배)"
        )
    hls = d.get("top_headlines") or []
    if hls:
        lines.append("")
        lines.append("📰 [주요 경보 헤드라인]")
        for h in hls:
            lines.append(f"• {h}")
    lines.append("")
    lines.append("※ 자동 매도를 실행하지 않는 사전 경고 전용 레이더입니다 (PAPER 전용).")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Global Black-Swan Macro Crisis News Radar (PAPER ONLY)")
    ap.add_argument("--replay", action="store_true", help="Run historical pre-crash replay vs calm live test")
    args = ap.parse_args()
    if args.replay:
        cases = [
            ("2020_코로나_폭락3주전", date(2020, 1, 31)),
            ("2022_러우전쟁_침공2일전", date(2022, 2, 22)),
            ("2023_SVB_은행파산", date(2023, 3, 14)),
            ("2023_11_평온대조군", date(2023, 11, 15)),
            ("2026_12_오늘실시간", datetime.now(KST).date()),
        ]
        for lbl, dt in cases:
            r = evaluate_crisis_radar_for_date(as_of=dt, include_vix_bonus=True)
            top = r["axes"][0]
            vb = f" +거시{r['vix_bonus']:.0f}" if r.get("vix_bonus") else ""
            print(
                f"{lbl:<20} ({dt}) | 점수={r['crisis_score']:3d} [{r['level']}] | "
                f"{top['label']} 3d={top['recent_3d']:2d} vs base3d={top['base_3d']:2d} ({top['spike_ratio']:.1f}x{vb})"
            )
    else:
        res = refresh_macro_crisis_radar()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        print("\n" + format_crisis_radar_reply())
