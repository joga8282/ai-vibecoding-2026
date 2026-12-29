"""KR Export Leading Indicator Radar — Stage 1 (1st/11th/21st Customs 10-Day Preliminary & Sector HS Map, PAPER ONLY).

Monitors Korea Customs Service 10-day preliminary export releases (1st / 11th / 21st of each month)
and MOTIE monthly export summaries via free Korean RSS headlines, and maintains the canonical
7-sector HS-code <-> KR 543 stock mapping for Stage 2 monthly HS-code API backtesting.

Safety Boundaries (AGENTS.md):
  - Strictly read-only public RSS / offline cache. PAPER ONLY.
  - Never modifies app/, data/, .env, or live order locks.
  - Never logs or prints API keys or account secrets.
"""
from __future__ import annotations

import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

KST = ZoneInfo("Asia/Seoul")
EXPORT_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "kr-export"
EXPORT_10D_JSON = EXPORT_DIR / "export_10d_radar.json"
HS_HISTORY_JSON = EXPORT_DIR / "hs_monthly_history.json"

# Canonical 7 Export-Direct Korean Sectors with 6-digit HS Codes (for 관세청 getItemtradeList)
EXPORT_SECTOR_HS_MAP: Dict[str, dict] = {
    "RAMEN_KFOOD": {
        "label": "🍜 라면·K-푸드",
        "hs_codes": ["190230"],
        "hs_desc": "라면·즉석면류",
        "is_cyclical": False,
        "sector_tags": ["K뷰티·음식료·소비재"],
        "symbols": ["003230", "004370", "271560", "097950", "007310", "280360"],
        "rep_stocks": [("003230", "삼양식품"), ("004370", "농심"), ("271560", "오리온")],
        "keywords": ["라면", "K-푸드", "농식품", "면류"],
    },
    "COSMETICS_KBEAUTY": {
        "label": "💄 K-뷰티·화장품",
        "hs_codes": ["330499"],
        "hs_desc": "기초화장품·스킨케어",
        "is_cyclical": False,
        "sector_tags": ["K뷰티·음식료·소비재"],
        "symbols": ["278470", "257720", "090430", "161890", "192820", "051900"],
        "rep_stocks": [("278470", "에이피알"), ("257720", "실리콘투"), ("192820", "코스맥스"), ("161890", "한국콜마")],
        "keywords": ["화장품", "K뷰티", "K-뷰티", "스킨케어"],
    },
    "POWER_TRANSFORMER": {
        "label": "⚡ 변압기·전력기기",
        "hs_codes": ["850423"],
        "hs_desc": "초고압 대용량 변압기",
        "is_cyclical": False,
        "sector_tags": ["전력·원전·신재생"],
        "symbols": ["267260", "298040", "062040", "103590", "010120", "001440"],
        "rep_stocks": [("267260", "HD현대일렉트릭"), ("298040", "효성중공업"), ("062040", "산일전기"), ("103590", "일진전기")],
        "keywords": ["변압기", "전력기기", "중전기기", "전선"],
    },
    "AESTHETIC_MED": {
        "label": "✨ 미용의료기기·톡신",
        "hs_codes": ["901890"],
        "hs_desc": "의료·미용기기",
        "is_cyclical": False,
        "sector_tags": ["바이오·제약·의료"],
        "symbols": ["214150", "214450", "145020", "086900"],
        "rep_stocks": [("214150", "클래시스"), ("214450", "파마리서치"), ("145020", "휴젤")],
        "keywords": ["미용기기", "의료기기", "보톡스", "톡신"],
    },
    "SEMICONDUCTOR": {
        "label": "💾 반도체·메모리",
        "hs_codes": ["854232"],
        "hs_desc": "메모리 반도체(DRAM·NAND·HBM)",
        "is_cyclical": True,
        "sector_tags": ["AI·반도체·PCB·장비", "AI·반도체·IT부품"],
        "symbols": ["000660", "005930", "042700", "007660", "403870", "058470"],
        "rep_stocks": [("000660", "SK하이닉스"), ("005930", "삼성전자"), ("042700", "한미반도체"), ("007660", "이수페타시스")],
        "keywords": ["반도체"],
    },
    "DEFENSE_SHIP": {
        "label": "🚀 조선·방산",
        "hs_codes": ["890190"],
        "hs_desc": "화물선·LNG운반선",
        "is_cyclical": False,
        "sector_tags": ["조선·선박엔진·방산·우주"],
        "symbols": ["329180", "042660", "010140", "012450", "064350", "082740"],
        "rep_stocks": [("329180", "HD현대중공업"), ("042660", "한화오션"), ("012450", "한화에어로스페이스"), ("064350", "현대로템")],
        "keywords": ["선박", "조선", "방산"],
    },
    "AUTO_BATTERY": {
        "label": "🚗 자동차·2차전지",
        "hs_codes": ["870323", "850760"],
        "hs_desc": "승용차·리튬이온배터리",
        "is_cyclical": True,
        "sector_tags": ["자동차·모빌리티·운송", "2차전지·소재"],
        "symbols": ["005380", "000270", "012330", "373220", "006400", "003670"],
        "rep_stocks": [("005380", "현대차"), ("000270", "기아"), ("373220", "LG에너지솔루션"), ("006400", "삼성SDI")],
        "keywords": ["승용차", "자동차", "이차전지", "배터리"],
    },
}

_PCT_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*%\s*(증가|상승|급증|감소|하락|둔화|↑|↓)?")


def next_customs_release_info(now_kst: Optional[datetime] = None) -> dict:
    """Compute the nearest upcoming Korea Customs 10-day / monthly export release date (1st, 11th, 21st)."""
    now = (now_kst or datetime.now(KST)).astimezone(KST)
    d = now.date()
    candidates = []
    for day in (1, 11, 21):
        dt_c = d.replace(day=day)
        if dt_c >= d:
            candidates.append(dt_c)
    if not candidates:
        # Next month 1st
        nm = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
        candidates.append(nm)
    nxt = min(candidates)
    dday = (nxt - d).days
    kind = "월간 수출입 확정(산자부)" if nxt.day == 1 else ("1~10일 잠정치(관세청)" if nxt.day == 11 else "1~20일 잠정치(관세청)")
    return {"next_date": nxt.isoformat(), "dday": dday, "kind": kind}


def _fetch_kr_news_rss(query: str, timeout: int = 8) -> List[dict]:
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&hl=ko&gl=KR&ceid=KR:ko"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            xml_txt = resp.read().decode("utf-8", errors="ignore")
        root = ET.fromstring(xml_txt)
        items: List[dict] = []
        for it in root.findall(".//item"):
            title = (it.findtext("title") or "").strip()
            pub = (it.findtext("pubDate") or "").strip()
            pub_iso = ""
            if pub:
                try:
                    pub_iso = parsedate_to_datetime(pub).astimezone(KST).date().isoformat()
                except Exception:
                    pub_iso = ""
            if title:
                items.append({"title": title, "pub_date": pub_iso})
        return items
    except Exception:
        return []


def parse_export_headline_metrics(headlines: List[dict]) -> dict:
    """Extract headline overall export YoY % and sector mentions from recent Customs/MOTIE news titles."""
    overall_pct: Optional[float] = None
    overall_title = ""
    overall_date = ""
    sector_hits: Dict[str, dict] = {}

    # Sort newest first
    sorted_items = sorted(headlines, key=lambda x: str(x.get("pub_date") or ""), reverse=True)
    for it in sorted_items:
        title = str(it.get("title") or "")
        pdate = str(it.get("pub_date") or "")

        # Overall export YoY detection
        if overall_pct is None and ("수출" in title) and any(k in title for k in ("1~10일", "1~20일", "월 수출", "수출액", "관세청", "수출입")):
            m = _PCT_RE.search(title)
            if m:
                val = float(m.group(1))
                word = m.group(2) or ""
                if word in ("감소", "하락", "둔화", "↓") and val > 0:
                    val = -val
                if -60.0 <= val <= 150.0:
                    overall_pct = round(val, 1)
                    overall_title = title
                    overall_date = pdate

        # Sector-specific YoY detection
        for sec_id, info in EXPORT_SECTOR_HS_MAP.items():
            if sec_id in sector_hits:
                continue
            if any(kw in title for kw in info["keywords"]) and ("수출" in title):
                # Find percentage closest after the keyword
                val_s: Optional[float] = None
                for kw in info["keywords"]:
                    pos = title.find(kw)
                    if pos >= 0:
                        m2 = _PCT_RE.search(title[pos : pos + 35])
                        if m2:
                            v2 = float(m2.group(1))
                            w2 = m2.group(2) or ""
                            if w2 in ("감소", "하락", "둔화", "↓") and v2 > 0:
                                v2 = -v2
                            if -80.0 <= v2 <= 300.0:
                                val_s = round(v2, 1)
                                break
                sector_hits[sec_id] = {
                    "label": info["label"],
                    "yoy_pct": val_s,
                    "title": title[:90],
                    "pub_date": pdate,
                }

    return {
        "overall_yoy_pct": overall_pct,
        "overall_title": overall_title[:110],
        "overall_date": overall_date,
        "sector_hits": sector_hits,
    }


def refresh_kr_export_10d_radar(
    out_json: Path = EXPORT_10D_JSON,
    fetcher: Optional[Callable[[str], List[dict]]] = None,
    now_kst: Optional[datetime] = None,
) -> dict:
    """Refresh Stage 1 Korea Customs 10-day / monthly export preliminary radar and save atomically."""
    now = (now_kst or datetime.now(KST)).astimezone(KST)
    fn = fetcher or _fetch_kr_news_rss
    queries = [
        '"관세청" "수출" ("1~10일" OR "1~20일") when:21d',
        '"수출입동향" OR "월 수출" ("반도체" OR "화장품" OR "라면" OR "변압기") when:21d',
    ]
    all_items: List[dict] = []
    seen_t = set()
    for q in queries:
        for it in fn(q):
            t = str(it.get("title") or "").strip()
            if t and t not in seen_t:
                seen_t.add(t)
                all_items.append(it)

    parsed = parse_export_headline_metrics(all_items)
    nxt = next_customs_release_info(now)
    doc = {
        "generated_at_kst": now.isoformat(timespec="seconds"),
        "online": bool(all_items),
        "n_headlines": len(all_items),
        "next_release": nxt,
        **parsed,
        "recent_headlines": all_items[:6],
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_json.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_json)
    return doc


def _match_export_sector(symbol: str, sector_name: str = "") -> Optional[str]:
    """Match a KR stock symbol (1:1 factory-linked priority) or sector name to one of the 7 HS export sectors."""
    sym = str(symbol or "").strip()
    if sym:
        for sid, info in EXPORT_SECTOR_HS_MAP.items():
            if sym in (info.get("symbols") or []):
                return sid
    sec = str(sector_name or "").strip()
    if sec:
        for sid, info in EXPORT_SECTOR_HS_MAP.items():
            if any(tag in sec or sec in tag for tag in (info.get("sector_tags") or [])):
                return sid
    return None


def get_stock_export_badge(
    symbol: str,
    sector_name: str = "",
    overheat_score: Optional[float] = None,
    top_score: Optional[float] = None,
    hs_hist_path: Path = HS_HISTORY_JSON,
) -> Optional[dict]:
    """Return stock-level HS export confirmation / peak-out / cyclical pre-priced block badge (PAPER ONLY)."""
    if not hs_hist_path.exists():
        return None
    sid = _match_export_sector(symbol, sector_name=sector_name)
    if not sid:
        return None
    try:
        hdoc = json.loads(hs_hist_path.read_text(encoding="utf-8"))
        sig = (hdoc.get("latest_sector_signals") or {}).get(sid)
    except Exception:
        return None
    if not sig:
        return None

    info = EXPORT_SECTOR_HS_MAP[sid]
    reg = str(sig.get("regime") or "NEUTRAL")
    y3 = float(sig.get("yoy_3m_pct") or 0.0)
    acc = float(sig.get("accel_pp") or 0.0)
    asp = sig.get("asp_yoy_pct")
    asp_s = f"·단가{float(asp):+.0f}%" if asp is not None else ""
    is_cyc = bool(info.get("is_cyclical"))
    oh = float(overheat_score) if overheat_score is not None else None
    ts = float(top_score) if top_score is not None else None
    is_hot_mid = (oh is not None and oh >= 55.0) or (ts is not None and ts >= 35.0)
    is_hot_hi = (oh is not None and oh >= 65.0) or (ts is not None and ts >= 40.0)

    if reg == "PEAK_OUT":
        if is_hot_mid:
            return {
                "sector_id": sid,
                "regime": reg,
                "block_chase": True,
                "badge": f"🚫HS피크아웃·물량진입금지(가속{acc:+.0f}%p)",
            }
        return {
            "sector_id": sid,
            "regime": reg,
            "block_chase": False,
            "badge": f"⚠️HS피크아웃(가속{acc:+.0f}%p·추격금지/익절경계)",
        }

    if is_cyc and y3 >= 80.0:
        # Backtest-proven cyclical pre-pricing guard (e.g. Semiconductor +295% peak-boom!)
        if is_hot_hi:
            return {
                "sector_id": sid,
                "regime": "CYCLICAL_PEAK_BOOM",
                "block_chase": True,
                "badge": f"🚫수출초호황({y3:+.0f}%) 선반영·물량진입금지",
            }
        return {
            "sector_id": sid,
            "regime": "CYCLICAL_PEAK_BOOM",
            "block_chase": False,
            "badge": f"💾HS초호황({y3:+.0f}%·과열시 진입금지)",
        }

    if reg == "SURGE_ACCEL":
        if is_hot_hi:
            return {
                "sector_id": sid,
                "regime": reg,
                "block_chase": True,
                "badge": f"⚠️HS가속({y3:+.0f}%)·단기과열(추격금지)",
            }
        return {
            "sector_id": sid,
            "regime": reg,
            "block_chase": False,
            "badge": f"🚢HS가속({y3:+.0f}%{asp_s})",
        }

    if reg == "STEADY_GROW":
        return {
            "sector_id": sid,
            "regime": reg,
            "block_chase": False,
            "badge": f"🚢HS양호({y3:+.0f}%)",
        }

    if reg == "SLUMP":
        if is_cyc:
            return {
                "sector_id": sid,
                "regime": reg,
                "block_chase": False,
                "badge": f"🔄HS부진({y3:+.0f}%·사이클 바닥감시)",
            }
        return {
            "sector_id": sid,
            "regime": reg,
            "block_chase": False,
            "badge": f"⚠️HS부진({y3:+.0f}%)",
        }

    return None


def format_export_radar_card1_line(
    export_10d_path: Path = EXPORT_10D_JSON,
    hs_hist_path: Path = HS_HISTORY_JSON,
) -> str:
    """Concise 1-line summary for Telegram KR Card 1 showing latest Customs export trend & peak-out warnings."""
    parts: List[str] = []
    if export_10d_path.exists():
        try:
            doc = json.loads(export_10d_path.read_text(encoding="utf-8"))
            ov = doc.get("overall_yoy_pct")
            od = doc.get("overall_date") or ""
            nxt = doc.get("next_release") or {}
            if ov is not None:
                badge = "🚀호조" if ov >= 10.0 else ("🟢양호" if ov >= 0.0 else "🔴둔화")
                parts.append(f"전체 {ov:+.1f}%({badge}" + (f" · {od[5:]}" if len(od) >= 10 else "") + ")")
            sec_hits = doc.get("sector_hits") or {}
            sec_txts = []
            for sid, sinfo in sec_hits.items():
                if sinfo.get("yoy_pct") is not None:
                    short_lbl = str(sinfo.get("label") or sid).split(" ", 1)[-1].split("·")[0]
                    sec_txts.append(f"{short_lbl} {sinfo['yoy_pct']:+.0f}%")
                if len(sec_txts) >= 2:
                    break
            if sec_txts:
                parts.append(" · ".join(sec_txts))
            if nxt.get("next_date"):
                d_s = "오늘" if int(nxt.get("dday", 9)) == 0 else f"D-{nxt['dday']}"
                parts.append(f"다음발표 {nxt['next_date'][5:]}({d_s})")
        except Exception:
            pass

    if hs_hist_path.exists():
        try:
            hdoc = json.loads(hs_hist_path.read_text(encoding="utf-8"))
            sigs = hdoc.get("latest_sector_signals") or {}
            accel = [
                str(EXPORT_SECTOR_HS_MAP.get(k, {}).get("label", k)).split(" ", 1)[-1].split("·")[0]
                for k, v in sigs.items()
                if v.get("regime") == "SURGE_ACCEL"
            ]
            peaks = [
                str(EXPORT_SECTOR_HS_MAP.get(k, {}).get("label", k)).split(" ", 1)[-1].split("·")[0]
                for k, v in sigs.items()
                if v.get("regime") == "PEAK_OUT"
            ]
            if accel:
                parts.append(f"HS가속: {','.join(accel[:3])}")
            if peaks:
                parts.append(f"⚠️피크경계: {','.join(peaks[:2])}")
        except Exception:
            pass

    if not parts:
        return ""
    return "• 🚢 수출 선행(관세청): " + " | ".join(parts)


def format_export_radar_reply(
    export_10d_path: Path = EXPORT_10D_JSON,
    hs_hist_path: Path = HS_HISTORY_JSON,
) -> str:
    """Full /export Telegram reply showing 10-day preliminary headlines + 7-sector HS status & representative stocks."""
    lines = ["🚢 [관세청 수출 선행 레이더 · 1·11·21일 잠정치 & 7대 HS코드·관련주]", ""]
    if export_10d_path.exists():
        doc = json.loads(export_10d_path.read_text(encoding="utf-8"))
        nxt = doc.get("next_release") or {}
        ov = doc.get("overall_yoy_pct")
        lines.append(f"• 최근 잠정치: " + (f"전체 수출 YoY {ov:+.1f}% ({doc.get('overall_date') or '—'})" if ov is not None else "숫자 미추출(속보 확인)"))
        if doc.get("overall_title"):
            lines.append(f"  └ {doc['overall_title']}")
        if nxt.get("next_date"):
            lines.append(f"• 다음 발표일: {nxt['next_date']} (D-{nxt.get('dday', '?')}) — {nxt.get('kind', '')}")
        sec_hits = doc.get("sector_hits") or {}
        if sec_hits:
            lines.append("")
            lines.append("• 📰 속보 포착 품목:")
            for sid, info in list(sec_hits.items())[:5]:
                yv = f" {info['yoy_pct']:+.1f}%" if info.get("yoy_pct") is not None else ""
                lines.append(f"  - {info['label']}{yv}: {info['title'][:55]}")
    else:
        lines.append("• 10일 잠정치 캐시 없음 (다음 갱신 시 자동 수집)")

    lines.append("")
    if hs_hist_path.exists():
        hdoc = json.loads(hs_hist_path.read_text(encoding="utf-8"))
        sigs = hdoc.get("latest_sector_signals") or {}
        lines.append(f"• 📦 월별 HS코드 정밀 가속도 & 관련주 액션 (기준월 {hdoc.get('latest_yymm') or '—'}):")
        for sid, info in EXPORT_SECTOR_HS_MAP.items():
            s = sigs.get(sid)
            if not s:
                continue
            y3 = float(s.get("yoy_3m_pct") or 0.0)
            acc = float(s.get("accel_pp") or 0.0)
            asp = s.get("asp_yoy_pct")
            asp_s = f"{float(asp):+.1f}%" if asp is not None else "—"
            reg = str(s.get("regime") or "NEUTRAL")
            is_cyc = bool(info.get("is_cyclical"))
            if reg == "PEAK_OUT":
                act = "⚠️물량 추격금지·익절경계"
            elif is_cyc and y3 >= 80.0:
                act = "🚫초호황 선반영·과열시 물량진입금지"
            elif reg == "SURGE_ACCEL":
                act = "🟢비과열 선별 적극관심"
            elif reg == "STEADY_GROW":
                act = "🟢실적견조·눌림선별"
            elif reg == "SLUMP" and is_cyc:
                act = "🔄사이클 바닥전환 감시"
            else:
                act = "🛡️보수관망"
            reps = " · ".join(f"{nm}({sym})" for sym, nm in (info.get("rep_stocks") or [])[:3])
            lines.append(
                f"  - {info['label']} (HS {','.join(info['hs_codes'])}): "
                f"3M {y3:+.1f}% · 가속 {acc:+.1f}%p · 단가 {asp_s} [{s.get('regime_ko', '—')}]"
            )
            if reps:
                lines.append(f"    └ 관련주: {reps} → {act}")
    else:
        lines.append("• 📦 월별 HS코드 정밀 시계열: `.env`에 `DATA_GO_KR_API_KEY` 등록 후 수집·백테스트 가능")
        lines.append("  대상 7대 HS: 라면(190230)·화장품(330499)·변압기(850423)·미용기기(901890)·반도체(854232)·조선(890190)·차/배터리(870323,850760)")

    lines.append("")
    lines.append("⚠️ 모의연구(PAPER) 보조 지표 · 발표일 추격 매매 금지 · 수익 미보장")
    return "\n".join(lines)


if __name__ == "__main__":
    doc = refresh_kr_export_10d_radar()
    print(format_export_radar_reply())
