"""Breaking News & OpenDART Disclosure Catalyst Scorer + Bad-News Blocker (PAPER ONLY).

Read-only public RSS + optional OpenDART disclosure scanner for KR & US surge candidates:
  - KR: Google News Korea RSS + optional OpenDART 7-day `list.json` disclosures (reads OPENDART_API_KEY
        from env/.env if present; NEVER logs, prints, or persists credentials).
  - US: Yahoo Finance RSS + Google News US RSS fallback.
  - Deterministic, auditable keyword scoring in [-30, +30] with strict critical bad-news blocking
    (유상증자, 전환사채, 감사의견거절, 횡령/배임, 관리/투자경고, SEC fraud, bankruptcy, dilutive offering).
  - Gracefully offline-safe: returns neutral status if network is unreachable.
  - Persists latest snapshot to `.ai-observer/studies/jev-swing/macro-v3/news_catalyst_latest.json`
    so both Telegram cards and Data-Lab Decision Ledger can track real-time catalyst attribution.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
KST = ZoneInfo("Asia/Seoul")
NEWS_CACHE_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3" / "news_catalyst_latest.json"

# Critical bad-news keywords -> immediate bad_news_block=True (-30)
KR_CRITICAL_BAD: Tuple[str, ...] = (
    "유상증자",
    "전환사채",
    "신주인수권부사채",
    "감사의견 거절",
    "의견거절",
    "한정의견",
    "횡령",
    "배임",
    "거래정지",
    "매매거래정지",
    "상장폐지",
    "관리종목",
    "투자경고",
    "투자위험",
    "불성실공시",
    "어닝쇼크",
    "적자전환",
    "압수수색",
    "분식회계",
    "부도",
)

KR_CAUTION_BAD: Tuple[str, ...] = (
    "실적 부진",
    "영업이익 감소",
    "목표가 하향",
    "하향 조정",
    "소송 패소",
    "리콜",
    "공장 화재",
    "수주 취소",
    "파업",
    "블록딜",
    "오버행",
)

KR_STRONG_GOOD: Tuple[str, ...] = (
    "단일판매",
    "공급계약",
    "대형 수주",
    "수주 계약",
    "원전 수주",
    "체코 원전",
    "소형모듈원전",
    "SMR",
    "방산 수출",
    "어닝 서프라이즈",
    "사상 최대",
    "역대 최대",
    "실적 급증",
    "흑자전환",
    "자사주 소각",
    "배당 확대",
    "FDA 승인",
    "임상 성공",
    "독점 공급",
    "AI 데이터센터",
    "목표가 상향",
    "수주 확대",
    "원전",
)

US_CRITICAL_BAD: Tuple[str, ...] = (
    "sec investigation",
    "accounting fraud",
    "bankruptcy",
    "chapter 11",
    "delisting",
    "dilutive offering",
    "secondary offering",
    "public offering of common",
    "guidance cut",
    "slashes guidance",
    "misses estimates",
    "fda rejects",
    "complete response letter",
    "whistleblower",
)

US_CAUTION_BAD: Tuple[str, ...] = (
    "downgrade",
    "price target cut",
    "class action",
    "recall",
    "layoffs",
    "misses revenue",
    "warning",
)

US_STRONG_GOOD: Tuple[str, ...] = (
    "beats estimates",
    "tops estimates",
    "raises guidance",
    "record revenue",
    "major contract",
    "fda approval",
    "fda clears",
    "share buyback",
    "buyback program",
    "strategic partnership",
    "ai chip",
    "data center",
    "upgrade to buy",
    "price target raised",
    "nuclear",
    "surges on",
)


def _clean_title(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", str(raw or ""))
    txt = re.sub(r"\s+", " ", txt).strip()
    # Strip trailing publisher suffix like " - 한국경제" for concise display
    if " - " in txt and len(txt) > 25:
        head = txt.rsplit(" - ", 1)[0].strip()
        if len(head) >= 10:
            txt = head
    return txt[:110]


def _parse_pub_age_hours(pub_raw: str, now_utc: datetime) -> Optional[float]:
    if not pub_raw:
        return None
    try:
        dt = parsedate_to_datetime(pub_raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (now_utc - dt.astimezone(timezone.utc)).total_seconds() / 3600.0
    except Exception:
        return None


def _http_get_text(url: str, timeout: float = 4.5) -> Optional[str]:
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
                "Accept": "application/rss+xml, application/xml, application/json, text/xml, */*",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return None


def _load_opendart_key(env_path: Optional[Path] = None) -> str:
    """Read OPENDART_API_KEY quietly from env or .env (never prints or logs)."""
    v = (os.environ.get("OPENDART_API_KEY") or "").strip()
    if v:
        return v
    ep = env_path if env_path is not None else (ROOT_DIR / ".env")
    if ep.exists():
        for raw in ep.read_text(encoding="utf-8", errors="ignore").splitlines():
            ln = raw.strip()
            if not ln or ln.startswith("#") or "=" not in ln:
                continue
            k, val = ln.split("=", 1)
            if k.strip() == "OPENDART_API_KEY":
                return val.strip().strip('"').strip("'")
    return ""


def parse_rss_items(xml_text: Optional[str], max_age_hours: float = 72.0, now_utc: Optional[datetime] = None) -> List[dict]:
    """Parse RSS XML headlines filtered to recent `max_age_hours`."""
    if not xml_text:
        return []
    now_dt = now_utc or datetime.now(timezone.utc)
    items: List[dict] = []
    seen = set()
    try:
        root = ET.fromstring(xml_text)
    except Exception:
        return []
    for node in root.findall(".//item"):
        title = _clean_title(node.findtext("title") or "")
        if not title:
            continue
        pub_s = (node.findtext("pubDate") or "").strip()
        age_h = _parse_pub_age_hours(pub_s, now_dt)
        if age_h is not None and (age_h > max_age_hours or age_h < -6.0):
            continue
        norm = title.lower()[:50]
        if norm in seen:
            continue
        seen.add(norm)
        items.append({"title": title, "pub_date": pub_s, "age_hours": round(age_h, 1) if age_h is not None else None, "source": "rss"})
        if len(items) >= 12:
            break
    return items


def fetch_stock_rss_headlines(
    symbol: str,
    name: str,
    market: str,
    max_age_hours: float = 72.0,
    fetcher: Callable[[str], Optional[str]] = _http_get_text,
) -> List[dict]:
    """Fetch recent public RSS headlines for one KR or US stock."""
    if market == "KR":
        q = urllib.parse.quote(f'"{name}" 주식')
        url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
        items = parse_rss_items(fetcher(url), max_age_hours=max_age_hours)
        return items
    # US: try Yahoo Finance RSS first, then Google News US fallback
    yf_url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={urllib.parse.quote(symbol)}&region=US&lang=en-US"
    items = parse_rss_items(fetcher(yf_url), max_age_hours=max_age_hours)
    if not items:
        q = urllib.parse.quote(f"{symbol} stock")
        gn_url = f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
        items = parse_rss_items(fetcher(gn_url), max_age_hours=max_age_hours)
    return items


def fetch_recent_dart_disclosures(
    corp_code_by_symbol: Dict[str, str],
    symbol: str,
    days_back: int = 7,
    api_key: Optional[str] = None,
    fetcher: Callable[[str], Optional[str]] = _http_get_text,
) -> List[dict]:
    """Optionally fetch recent OpenDART disclosures for one KR stock (read-only)."""
    key = api_key if api_key is not None else _load_opendart_key()
    corp_code = corp_code_by_symbol.get(symbol)
    if not key or not corp_code:
        return []
    now_kst = datetime.now(KST)
    bgn = (now_kst - timedelta(days=days_back)).strftime("%Y%m%d")
    end = now_kst.strftime("%Y%m%d")
    url = (
        f"https://opendart.fss.or.kr/api/list.json?crtfc_key={urllib.parse.quote(key)}"
        f"&corp_code={urllib.parse.quote(corp_code)}&bgn_de={bgn}&end_de={end}&page_count=10"
    )
    raw = fetcher(url)
    if not raw:
        return []
    try:
        doc = json.loads(raw)
    except Exception:
        return []
    if str(doc.get("status")) != "000":
        return []
    out: List[dict] = []
    for row in (doc.get("list") or [])[:8]:
        rnm = _clean_title(row.get("report_nm") or "")
        if rnm:
            out.append({"title": f"[공시] {rnm}", "pub_date": str(row.get("rcept_dt") or ""), "age_hours": 12.0, "source": "dart"})
    return out


def score_news_items(items: List[dict], market: str = "KR") -> dict:
    """Deterministically score news & disclosure items into [-30, +30] with critical bad-news blocker."""
    crit_bad = KR_CRITICAL_BAD if market == "KR" else US_CRITICAL_BAD
    caut_bad = KR_CAUTION_BAD if market == "KR" else US_CAUTION_BAD
    str_good = KR_STRONG_GOOD if market == "KR" else US_STRONG_GOOD

    score = 0
    bad_block = False
    matched_good: List[str] = []
    matched_bad: List[str] = []
    best_good_title = ""
    best_bad_title = ""

    for it in items:
        title = str(it.get("title") or "")
        low = title.lower()
        is_dart = it.get("source") == "dart"
        w_mult = 1.5 if is_dart else 1.0

        hit_crit = [kw for kw in crit_bad if kw.lower() in low]
        if hit_crit:
            bad_block = True
            score -= int(round(25 * w_mult))
            matched_bad.extend(hit_crit)
            if not best_bad_title:
                best_bad_title = title
            continue

        hit_caut = [kw for kw in caut_bad if kw.lower() in low]
        if hit_caut:
            score -= int(round(8 * w_mult))
            matched_bad.extend(hit_caut)
            if not best_bad_title:
                best_bad_title = title

        hit_good = [kw for kw in str_good if kw.lower() in low]
        if hit_good:
            score += int(round(10 * w_mult))
            matched_good.extend(hit_good)
            if not best_good_title:
                best_good_title = title

    if bad_block:
        score = min(score, -25)
    score = max(-30, min(30, int(score)))

    if bad_block:
        label = "🚫악재차단"
        top_hl = best_bad_title
    elif score <= -8:
        label = "⚠️악재주의"
        top_hl = best_bad_title
    elif score >= 18:
        label = "🔥강한호재"
        top_hl = best_good_title
    elif score >= 8:
        label = "🟢호재"
        top_hl = best_good_title
    else:
        label = "⚪중립"
        top_hl = items[0]["title"] if items else ""

    # Deduplicate tags preserving order
    tags: List[str] = []
    for t in (matched_bad if bad_block else matched_good + matched_bad):
        if t not in tags:
            tags.append(t)

    return {
        "news_score": score,
        "bad_news_block": bad_block,
        "catalyst_label": label,
        "matched_tags": tags[:4],
        "top_headline": top_hl,
        "n_articles": len(items),
        "checked_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
    }


def _load_corp_code_map() -> Dict[str, str]:
    p = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "fundamentals" / "kr_dart_fundamentals.json"
    if not p.exists():
        return {}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        out: Dict[str, str] = {}
        for sym, info in (doc.get("symbols") or {}).items():
            cc = str((info or {}).get("corp_code") or "").strip()
            if cc:
                out[sym] = cc
        return out
    except Exception:
        return {}


def scan_candidates_news(
    candidates: List[dict],
    market: str,
    max_items: int = 15,
    max_age_hours: float = 72.0,
    cache_path: Optional[Path] = NEWS_CACHE_JSON,
    fetcher: Callable[[str], Optional[str]] = _http_get_text,
) -> Dict[str, dict]:
    """Concurrently scan breaking news & OpenDART disclosures for candidate stocks."""
    targets = candidates[:max_items]
    if not targets:
        return {}
    corp_map = _load_corp_code_map() if market == "KR" else {}
    dart_key = _load_opendart_key() if market == "KR" else ""

    def _one(c: dict) -> Tuple[str, dict]:
        sym = str(c["symbol"])
        name = str(c.get("name") or sym)
        items = fetch_stock_rss_headlines(sym, name, market, max_age_hours=max_age_hours, fetcher=fetcher)
        if market == "KR" and dart_key and sym in corp_map:
            dart_items = fetch_recent_dart_disclosures(corp_map, sym, days_back=7, api_key=dart_key, fetcher=fetcher)
            items = dart_items + items
        res = score_news_items(items, market=market)
        res["symbol"] = sym
        res["name"] = name
        return sym, res

    out: Dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=min(6, len(targets))) as ex:
        futs = [ex.submit(_one, c) for c in targets]
        for fut in as_completed(futs):
            try:
                sym, res = fut.result()
                out[sym] = res
            except Exception:
                continue

    if cache_path is not None:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            existing = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {"markets": {}}
            existing.setdefault("markets", {})[market] = out
            existing["updated_at_kst"] = datetime.now(KST).isoformat(timespec="seconds")
            tmp = cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(cache_path)
        except Exception:
            pass
    return out


def load_cached_news_map(market: str, cache_path: Path = NEWS_CACHE_JSON) -> Dict[str, dict]:
    if not cache_path.exists():
        return {}
    try:
        doc = json.loads(cache_path.read_text(encoding="utf-8"))
        return dict((doc.get("markets") or {}).get(market) or {})
    except Exception:
        return {}
