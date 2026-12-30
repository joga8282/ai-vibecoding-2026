"""Standalone Telegram Stock Trading Briefing Bot (PAPER ONLY · KR/US Split · 3x Daily).

Reads ONLY `TELEGRAM_CMD_BOT_TOKEN` and `TELEGRAM_CMD_ALLOWED_CHAT_ID` from `.env` (never prints or logs them).
Completely independent from any legacy report bot (`scripts/telegram_paper.py` & `.ai-observer/telegram/private.json`).

Briefing Slots (KR / US strictly separated):
  1) `us_morning` — 미국장 마감 후 아침 브리핑 (화~토 07:30 KST): 미국 장세·시황·매수종목/이유·관심종목·테마
  2) `kr_close`   — 한국장 마감 브리핑 (월~금 16:00 KST): 한국 장세·시황·매수종목/이유·관심종목·테마
  3) `us_evening` — 저녁 미국장 관심종목 브리핑 (월~금 21:30 KST): 미국 개장 전 시황·관심종목·채널 저점·테마

Security & Safety Boundaries:
  - Strictly private chat with `TELEGRAM_CMD_ALLOWED_CHAT_ID` ONLY; all other senders/groups are ignored.
  - PAPER ONLY. Never triggers live orders, broker auth, shell execution, or `.env` / `data/` mutations.
  - Never logs tokens, chat IDs, or Telegram URLs.

Usage:
  # 1) Verify bot token & send test message
  .venv\\Scripts\\python.exe -B scripts\\jev_swing\\telegram_cmd_bot.py --test

  # 2) Preview / send specific briefing slot (`us_morning`, `kr_close`, `us_evening`, `all3`)
  .venv\\Scripts\\python.exe -B scripts\\jev_swing\\telegram_cmd_bot.py --preview-slot all3
  .venv\\Scripts\\python.exe -B scripts\\jev_swing\\telegram_cmd_bot.py --send-slot all3

  # 3) Run interactive command polling bot
  .venv\\Scripts\\python.exe -B scripts\\jev_swing\\telegram_cmd_bot.py --run
"""
from __future__ import annotations

import argparse
import html
import http.client
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

KST = ZoneInfo("Asia/Seoul")
TOKEN_RE = re.compile(r"^[0-9]{5,20}:[A-Za-z0-9_-]{25,128}$")
STATE_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "telegram-cmd"
OFFSET_FILE = STATE_DIR / "offset.json"
TASKS_FILE = STATE_DIR / "tasks.jsonl"
CHAMP_PAPER_STATE = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "champion-paper" / "state.json"
PAPER_STATE = (
    CHAMP_PAPER_STATE
    if CHAMP_PAPER_STATE.exists()
    else (ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "paper" / "state.json")
)
THEME_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-theme-v1" / "theme_study.json"
MACRO_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3" / "macro_daily.json"
OIL_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "macro-v3" / "oil_wti_daily.json"
OPS_STATE_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "ai-ops" / "ops_state.json"
EARNINGS_TOP_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261222-earnings-top-v1" / "earnings_top_study.json"

BRIEFING_SLOTS = ("us_morning", "kr_pre", "kr_closebet", "kr_close", "us_evening")
SLOT_MARKET: Dict[str, str] = {
    "us_morning": "US",
    "kr_pre": "KR",
    "kr_closebet": "KR",
    "kr_close": "KR",
    "us_evening": "US",
}
SLOT_LABELS: Dict[str, str] = {
    "us_morning": "아침 미국장 마감 브리핑",
    "kr_pre": "한국장 08:30 1차 리서치 보고",
    "kr_closebet": "한국장 14:30 종가배팅·순환매·내일유망주",
    "kr_close": "한국장 16:00 마감 분석",
    "us_evening": "저녁 미국장 관심종목 브리핑",
}

COMMANDS_HELP = (
    "📈 JEV 주식매매 브리핑 봇 (PAPER 전용 · 실주문 차단)\n"
    "• /kr — 🇰🇷 한국장 16:00 마감 분석 (장세·거시0~100·매수·관심·테마)\n"
    "• /kr_pre — ☀️ 한국장 08:30 개장 전 1차 리서치·매매의견\n"
    "• /kr_cb — 🎯 한국장 14:30 종가배팅·미상승 순환매·내일 급등유망주\n"
    "• /us — 🇺🇸 미국장 마감 아침 브리핑 (장세·거시0~100·매수·관심·테마)\n"
    "• /us_watch — 🌙 저녁 미국장 관심종목 집중 브리핑\n"
    "• /ops — 🧠 AI 오퍼레이션 (챔피언 vs 도전자 경쟁·복기·승격제안)\n"
    "• /paper — 📊 한·미 모의투자 마감 결과 요약 카드 (챔피언·도전자·Data-Lab)\n"
    "• /lab — 🧪 Data-Lab v2 (병렬 모의 12계좌 · 1달 실시간 검증실 · 판정 원장)\n"
    "• /surge — 🚀 흑자·실적개선 4대 급등초입 후보 & 대시세 꼭지점수(0~100)\n"
    "• /morning — 🇺🇸→🇰🇷 간밤 미국장 수혜 · 한국 차트바닥 대장주 후보 TOP 3\n"
    "• /crisis — 🛡️ 글로벌 블랙스완 위기 조기경보 레이더 (전쟁·팬데믹·금융·오일 0~100)\n"
    "• /next — 🔄🌱 미상승 순환매 후발주 & 내일 급등초입 발사직전 유망주\n"
    "• /picks — 📈 추천종목 1개월 고상승률 패턴 추적·랭킹 (Pick Tracker)\n"
    "• /theme — 🔥 한·미 주도 테마 TOP 4 & 대장·후발주\n"
    "• /status — 📊 현재 한·미 장세 및 60일 OOS PAPER 계좌 현황\n"
    "• /plan — 🧭 다음 진입 예정 종목 & 손절가\n"
    "• /help — 명령어 안내\n\n"
    "⏰ 자동 브리핑 구성 (한국·미국 분리 · 최종 #1 모델 기준)\n"
    "  1) 07:30 KST (화~토) — 🇺🇸 미국장 마감 브리핑 (미국 #1 M6/M2)\n"
    "  2) 08:30 KST (월~금) — 🇰🇷 한국장 1차 리서치 보고 (아침 추격 금지)\n"
    "  3) 14:30 KST (월~금) — 🇰🇷 한국장 종가배팅·미상승 순환매·내일 급등유망주\n"
    "  4) 16:00 KST (월~금) — 🇰🇷 한국장 마감 분석 (한국 #1 M1 흑자 종가배팅)\n"
    "  5) 21:30 KST (월~금) — 🇺🇸 저녁 미국장 관심종목 브리핑"
)


def load_cmd_bot_config(env_path: Optional[Path] = None) -> Tuple[str, int]:
    """Read ONLY TELEGRAM_CMD_BOT_TOKEN and TELEGRAM_CMD_ALLOWED_CHAT_ID from env / .env."""
    ep = env_path if env_path is not None else (ROOT_DIR / ".env")
    vals: Dict[str, str] = {}
    if ep.exists():
        for raw_line in ep.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k in ("TELEGRAM_CMD_BOT_TOKEN", "TELEGRAM_CMD_ALLOWED_CHAT_ID"):
                v = v.strip().strip('"').strip("'")
                vals[k] = v

    token = (os.environ.get("TELEGRAM_CMD_BOT_TOKEN") or vals.get("TELEGRAM_CMD_BOT_TOKEN") or "").strip()
    chat_raw = (os.environ.get("TELEGRAM_CMD_ALLOWED_CHAT_ID") or vals.get("TELEGRAM_CMD_ALLOWED_CHAT_ID") or "").strip()

    if not token or not TOKEN_RE.fullmatch(token):
        raise ValueError("TELEGRAM_CMD_BOT_TOKEN 형식이 비어있거나 올바르지 않습니다.")
    if not chat_raw or not chat_raw.isdigit() or int(chat_raw) <= 0:
        raise ValueError("TELEGRAM_CMD_ALLOWED_CHAT_ID 가 숫자 ID로 설정되어 있지 않습니다.")
    return token, int(chat_raw)


def telegram_api(token: str, method: str, payload: Optional[dict] = None, timeout: float = 15.0) -> Tuple[bool, dict, str]:
    """Direct HTTPS call to api.telegram.org. Never includes token in returned error strings."""
    conn = http.client.HTTPSConnection("api.telegram.org", timeout=timeout)
    body = json.dumps(payload or {}).encode("utf-8")
    try:
        conn.request("POST", f"/bot{token}/{method}", body, {"Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = resp.read(2_000_000).decode("utf-8", errors="replace")
        data = json.loads(raw)
        if resp.status == 200 and data.get("ok") is True:
            return True, data.get("result") or {}, ""
        desc = str(data.get("description") or f"HTTP {resp.status}")
        return False, {}, desc
    except Exception as err:
        return False, {}, type(err).__name__
    finally:
        conn.close()


def split_telegram_chunks(text: str, max_len: int = 3850) -> List[str]:
    """Split a long briefing cleanly on paragraph/line boundaries without truncating lines."""
    clean = (text or "").strip()
    if len(clean) <= max_len:
        return [clean] if clean else []
    chunks: List[str] = []
    cur = ""
    for block in clean.split("\n\n"):
        cand = f"{cur}\n\n{block}" if cur else block
        if len(cand) <= max_len:
            cur = cand
            continue
        if cur:
            chunks.append(cur)
            cur = ""
        if len(block) <= max_len:
            cur = block
            continue
        # Fallback: split oversized single block by line
        for line in block.splitlines():
            cand_l = f"{cur}\n{line}" if cur else line
            if len(cand_l) <= max_len:
                cur = cand_l
            else:
                if cur:
                    chunks.append(cur)
                cur = line[:max_len]
    if cur:
        chunks.append(cur)
    return chunks


TOSS_NON_STOCK_TOKENS = {
    "KR", "US", "KST", "UTC", "PAPER", "LIVE", "BEAR", "BULL", "OOS", "MDD", "RS", "AI",
    "R4", "M1", "M2", "M4", "M6", "C1", "C4", "C5", "E1", "E2", "E3", "E4", "K5", "WTI",
    "VIX", "TNX", "SOXX", "HYG", "IEF", "TOP", "ALL", "OK", "FAIL", "ETF", "API", "USD",
    "KRW", "HTML", "CSV", "HTS", "PER", "PBR", "ROE", "RSI", "MFE", "MAE", "PF", "SURGE",
    "JEV", "KRX", "SPY", "QQQ", "KOSPI",
}
_TOSS_KR_RE = re.compile(
    r"(?<![가-힣A-Za-z0-9])(?P<name>[가-힣A-Za-z0-9][가-힣A-Za-z0-9&\-]{0,24})\s*\((?P<code>\d{6})\)"
)
_TOSS_US_PAREN_RE = re.compile(
    r"(?<![가-힣A-Za-z0-9])(?P<name>[가-힣A-Za-z0-9][가-힣A-Za-z0-9&.\-]{0,24})\s*\((?P<sym>[A-Z]{1,5}(?:-[A-Z])?)\)"
)
_TOSS_US_PRICE_RE = re.compile(
    r"(?:^|\n)[ \t]*(?:[•\-*]|\d+\)|★[^:\n]*:|\d+위\))\s+(?P<sym>[A-Z]{1,5}(?:-[A-Z])?)(?=\s+\$[\d,]+)"
)


def build_toss_stock_url(symbol: str, market: Optional[str] = None) -> str:
    """Build official Toss Invest stock page URL (KR: A + 6-digit code, US: ticker)."""
    sym = str(symbol or "").strip().upper()
    if re.fullmatch(r"\d{6}", sym) or (market == "KR" and re.fullmatch(r"A\d{6}", sym)):
        code = sym if sym.startswith("A") else f"A{sym}"
        return f"https://www.tossinvest.com/stocks/{code}"
    us_sym = re.sub(r"-([A-Z])$", r".\1", sym)
    return f"https://www.tossinvest.com/stocks/{us_sym}"


def render_telegram_html_with_toss_links(text: str) -> Tuple[str, List[Tuple[str, str, str]]]:
    """Convert plain Telegram text into HTML with clickable Toss Invest stock links & ordered unique stocks."""
    raw = text or ""
    matches: List[Tuple[int, int, str, str, str]] = []

    for m in _TOSS_KR_RE.finditer(raw):
        code = m.group("code")
        name = m.group("name").strip()
        matches.append((m.start(), m.end(), name, code, build_toss_stock_url(code, "KR")))

    for m in _TOSS_US_PAREN_RE.finditer(raw):
        sym = m.group("sym").upper()
        name = m.group("name").strip()
        if sym in TOSS_NON_STOCK_TOKENS:
            continue
        if len(sym) == 1 and name.upper() != sym:
            continue
        matches.append((m.start(), m.end(), name, sym, build_toss_stock_url(sym, "US")))

    for m in _TOSS_US_PRICE_RE.finditer(raw):
        sym = m.group("sym").upper()
        if sym in TOSS_NON_STOCK_TOKENS:
            continue
        s_i, e_i = m.span("sym")
        matches.append((s_i, e_i, sym, sym, build_toss_stock_url(sym, "US")))

    matches.sort(key=lambda x: (x[0], -(x[1] - x[0])))
    filtered: List[Tuple[int, int, str, str, str]] = []
    last_end = -1
    for item in matches:
        if item[0] >= last_end:
            filtered.append(item)
            last_end = item[1]

    out_parts: List[str] = []
    stocks: List[Tuple[str, str, str]] = []
    seen_syms = set()
    pos = 0
    for s_i, e_i, name, sym, url in filtered:
        if s_i > pos:
            out_parts.append(html.escape(raw[pos:s_i], quote=False))
        out_parts.append(
            f'<a href="{html.escape(url, quote=True)}">{html.escape(raw[s_i:e_i], quote=False)}</a>'
        )
        pos = e_i
        if sym not in seen_syms:
            seen_syms.add(sym)
            stocks.append((name, sym, url))
    if pos < len(raw):
        out_parts.append(html.escape(raw[pos:], quote=False))
    return "".join(out_parts), stocks


def build_toss_inline_keyboard(
    stocks: List[Tuple[str, str, str]],
    max_buttons: int = 8,
    cols: int = 2,
) -> Optional[dict]:
    """Build compact 2-column Telegram inline URL buttons to open each stock in Toss Invest."""
    if not stocks:
        return None
    btns = []
    for name, sym, url in stocks[:max_buttons]:
        short_lbl = sym if (not name or name.upper() == sym.upper()) else name[:9]
        btns.append({"text": f"📱 {short_lbl} 토스", "url": url})
    rows = [btns[i : i + cols] for i in range(0, len(btns), cols)]
    return {"inline_keyboard": rows}


def send_telegram_text(token: str, chat_id: int, text: str, with_toss_links: bool = True) -> Tuple[bool, str]:
    """Send text (auto-chunked) with clickable Toss Invest HTML links + 1-tap inline buttons."""
    chunks = split_telegram_chunks(text, max_len=3500 if with_toss_links else 3850)
    if not chunks:
        return False, "빈 메시지"
    for idx, ch in enumerate(chunks):
        if with_toss_links:
            html_text, stocks = render_telegram_html_with_toss_links(ch)
            payload: dict = {
                "chat_id": chat_id,
                "text": html_text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            kb = build_toss_inline_keyboard(stocks)
            if kb is not None:
                payload["reply_markup"] = kb
            ok, _, err = telegram_api(token, "sendMessage", payload)
            if not ok:
                # Safe fallback to plain text so alerts never drop on HTML edge cases
                ok, _, err = telegram_api(token, "sendMessage", {"chat_id": chat_id, "text": ch})
        else:
            ok, _, err = telegram_api(token, "sendMessage", {"chat_id": chat_id, "text": ch})
        if not ok:
            return False, f"chunk {idx + 1}/{len(chunks)} 실패 ({err})"
    return True, "OK"


def load_macro_summary_line(
    macro_path: Optional[Path] = MACRO_JSON,
    as_of_date: Optional[str] = None,
    oil_path: Optional[Path] = OIL_JSON,
) -> Optional[str]:
    """Build a compact causal macro summary line (VIX, US10Y, USD/KRW, WTI Oil, SOXX) + 0~100 Risk Score."""
    if macro_path is None or not macro_path.exists():
        return None
    try:
        data = json.loads(macro_path.read_text(encoding="utf-8"))
        if oil_path is not None and oil_path.exists():
            oil_d = json.loads(oil_path.read_text(encoding="utf-8"))
            if isinstance(oil_d, dict) and "WTI" in oil_d:
                data["WTI"] = oil_d["WTI"]
    except Exception:
        return None
    if not isinstance(data, dict):
        return None

    def _latest_pair(key: str) -> Optional[Tuple[str, float, Optional[float], List[float]]]:
        series = data.get(key)
        if not isinstance(series, dict) or not series:
            return None
        dates = sorted(d for d in series.keys() if (as_of_date is None or d <= as_of_date))
        if not dates:
            dates = sorted(series.keys())
        if not dates:
            return None
        d_cur = dates[-1]
        v_cur = float(series[d_cur])
        v_prev = float(series[dates[-2]]) if len(dates) >= 2 else None
        win = [float(series[d]) for d in dates[-252:]]
        return d_cur, v_cur, v_prev, win

    def _pct_rank(win: List[float], cur: float) -> float:
        if len(win) < 10:
            return 50.0
        return sum(1 for x in win if x <= cur) / len(win) * 100.0

    def _ret20(win: List[float]) -> float:
        if len(win) < 21 or win[-21] <= 0:
            return 0.0
        return win[-1] / win[-21] - 1.0

    bits: List[str] = []
    sub: Dict[str, float] = {}
    vix = _latest_pair("VIX")
    if vix is not None:
        _, cur, prev, win = vix
        diff = f"({cur - prev:+.2f})" if prev is not None else ""
        bits.append(f"VIX {cur:.2f}{diff}")
        ma20 = sum(win[-20:]) / max(len(win[-20:]), 1)
        lvl = max(0.0, min(1.0, (cur - 12.0) / 20.0)) * 100.0
        spk = max(0.0, min(1.0, (cur / max(ma20, 1e-6) - 1.0) / 0.35)) * 100.0
        sub["vix"] = 0.65 * lvl + 0.35 * spk
    tnx = _latest_pair("TNX")
    if tnx is not None:
        _, cur, prev, win = tnx
        diff = f"({cur - prev:+.2f}%p)" if prev is not None else ""
        bits.append(f"금리 {cur:.2f}%{diff}")
        sub["rate"] = 0.55 * _pct_rank(win, cur) + 0.45 * max(0.0, min(1.0, _ret20(win) / 0.15)) * 100.0
    fx = _latest_pair("USDKRW")
    if fx is not None:
        _, cur, prev, win = fx
        diff = f"({cur - prev:+.1f})" if prev is not None else ""
        bits.append(f"환율 {cur:,.1f}원{diff}")
        sub["fx"] = 0.50 * _pct_rank(win, cur) + 0.50 * max(0.0, min(1.0, _ret20(win) / 0.04)) * 100.0
    wti = _latest_pair("WTI")
    if wti is not None:
        _, cur, prev, win = wti
        diff = f"({cur - prev:+.2f})" if prev is not None else ""
        bits.append(f"유가WTI ${cur:.2f}{diff}")
        r20 = _ret20(win)
        shk = 0.75 * max(0.0, min(1.0, r20 / 0.15)) * 100.0 + 0.25 * max(0.0, min(1.0, (-r20 - 0.10) / 0.15)) * 100.0
        sub["oil"] = 0.45 * _pct_rank(win, cur) + 0.55 * min(100.0, shk)
    soxx = _latest_pair("SOXX")
    if soxx is not None:
        _, cur, prev, win = soxx
        if prev is not None and prev > 0:
            pct = (cur / prev - 1.0) * 100.0
            pct = 0.0 if abs(pct) < 0.05 else pct
            diff = f"({pct:+.1f}%)"
        else:
            diff = ""
        bits.append(f"SOXX ${cur:,.2f}{diff}")
        r5 = (win[-1] / win[-6] - 1.0) if (len(win) >= 6 and win[-6] > 0) else 0.0
        sub["semi"] = 0.60 * max(0.0, min(1.0, -_ret20(win) / 0.12)) * 100.0 + 0.40 * max(0.0, min(1.0, -r5 / 0.08)) * 100.0
    hyg = _latest_pair("HYG")
    ief = _latest_pair("IEF")
    if hyg is not None and ief is not None and len(hyg[3]) >= 21 and len(ief[3]) >= 21:
        k_len = min(len(hyg[3]), len(ief[3]))
        cr_win = [hyg[3][-k_len + i] / max(ief[3][-k_len + i], 1e-6) for i in range(k_len)]
        sub["credit"] = 0.50 * (100.0 - _pct_rank(cr_win, cr_win[-1])) + 0.50 * max(0.0, min(1.0, -_ret20(cr_win) / 0.035)) * 100.0

    if not bits:
        return None
    weights = {"rate": 0.20, "fx": 0.20, "oil": 0.15, "vix": 0.20, "credit": 0.15, "semi": 0.10}
    w_sum = sum(weights[k] for k in sub)
    risk_prefix = ""
    if w_sum > 0:
        risk_sc = sum(weights[k] * sub[k] for k in sub) / w_sum
        if risk_sc < 40.0:
            z_lbl = "🟢매매 안정권"
        elif risk_sc < 65.0:
            z_lbl = "🟡주의·분할권"
        elif risk_sc < 80.0:
            z_lbl = "🟠과열·위험권(관망)"
        else:
            z_lbl = "🔴고위험·차단권"
        risk_prefix = f"위험강도 {risk_sc:.1f}/100점 [{z_lbl}] | "
    return risk_prefix + " · ".join(bits)


def load_market_theme_lines(
    market: str,
    theme_json_path: Optional[Path] = THEME_JSON,
    top_n: int = 4,
) -> Tuple[Optional[str], List[str]]:
    """Load top N themes for a single market ('KR' or 'US') with leader and laggards."""
    if theme_json_path is None or not theme_json_path.exists():
        return None, []
    try:
        d = json.loads(theme_json_path.read_text(encoding="utf-8"))
    except Exception:
        return None, []
    snap = (d.get("latest_themes") or {}).get(market)
    if not isinstance(snap, dict):
        return None, []
    as_of = str(snap.get("as_of_date") or "")
    out: List[str] = []
    for idx, t in enumerate((snap.get("themes") or [])[:top_n], start=1):
        ld = t.get("leader") or {}
        lgs = ", ".join(x.get("name", "") for x in (t.get("laggards") or [])[:2] if x.get("name")) or "—"
        ret20 = t.get("ret20_pct")
        ret_s = f" · 20일 {ret20:+.1f}%" if isinstance(ret20, (int, float)) else ""
        ld_name = ld.get("name", "—")
        ld_ret = ld.get("ret20_pct")
        ld_s = f"{ld_name}({ld_ret:+.0f}%)" if isinstance(ld_ret, (int, float)) else ld_name
        out.append(f"{idx}. {t.get('theme', '—')} (열기 {float(t.get('heat_score', 0.0)):.0f}{ret_s}) · 대장 {ld_s} / 후발 {lgs}")
    return as_of or None, out


ENGINE_FRIENDLY_LABELS: Dict[str, str] = {
    "E1": "압축돌파초입",
    "E2": "스프링박스복귀",
    "E3": "대장주선점",
    "E4": "대하락바닥반전",
}


def _fmt_engine_label(engines_raw: str) -> str:
    parts = [p.strip() for p in str(engines_raw or "").split("+") if p.strip()]
    return "+".join(ENGINE_FRIENDLY_LABELS.get(p, p) for p in parts) or str(engines_raw or "")


def load_surge_radar_lines(
    market: str,
    surge_json_path: Optional[Path] = EARNINGS_TOP_JSON,
    top_n: int = 5,
) -> Tuple[str, List[str]]:
    """Load strictly profitable + earnings-improving 4-engine early-surge candidates & top-exhaustion scores."""
    if not surge_json_path or not surge_json_path.exists():
        return "", []
    try:
        doc = json.loads(surge_json_path.read_text(encoding="utf-8"))
    except Exception:
        return "", []

    as_of = str(doc.get("as_of_date") or "")
    mkt_obj = (doc.get("markets") or {}).get(market) or {}
    cands = mkt_obj.get("candidates") or []
    bench = [b for b in (doc.get("benchmark_top_status") or []) if b.get("market") == market]

    out: List[str] = []
    if cands or bench:
        out.append("ℹ️ 산업전망↑(높을수록 주도업종) · 꼭지위험↓(🟢<40 초입/여력 · 🟡40~64 절반익절 · 🔴65+ 종료경고)")
    if cands:
        shown = 0
        for c in cands:
            if shown >= top_n:
                break
            if c.get("bad_news_block"):
                continue
            shown += 1
            px_s = _fmt_price(float(c["close"]), market)
            sl_s = _fmt_price(float(c["stop_loss"]), market)
            py = c.get("profit_yoy_pct")
            ry = c.get("rev_yoy_pct")
            earn_bits: List[str] = []
            if py is not None:
                earn_bits.append(f"이익{py:+.0f}%")
            if ry is not None:
                earn_bits.append(f"매출{ry:+.0f}%")
            earn_str = "/".join(earn_bits) if earn_bits else "흑자개선"
            ts = float(c.get("top_score", 0.0))
            if ts >= 65:
                top_lbl = f"🔴{ts:.0f}점(종료경고)"
            elif ts >= 40:
                top_lbl = f"🟡{ts:.0f}점(과열경계)"
            else:
                top_lbl = f"🟢{ts:.0f}점(초입·여력)"
            eng_lbl = _fmt_engine_label(c.get("engines", ""))
            tier_raw = str(c.get("tier") or "")
            tier_bit = "중소형·" if tier_raw == "중소형주" else ("중형·" if tier_raw == "중형주" else "")
            eff_sc = float(c.get("eff_sector_score") or c.get("sector_score") or 0.0)
            sec_lbl = (
                f"테마열기 {eff_sc:.0f}점"
                if (float(c.get("short_theme_heat") or 0.0) > float(c.get("sector_score") or 0.0))
                else f"산업전망 {c['sector_score']:.0f}점"
            )
            out.append(
                f"• {_fmt_stock_label(c['name'], c['symbol'])} {px_s} [{tier_bit}{eng_lbl} · {c['sector']} · {sec_lbl}]"
            )
            n_sc = int(c.get("news_score") or 0)
            n_lbl = str(c.get("news_label") or "")
            n_hl = str(c.get("news_headline") or "").strip()
            news_bit = f" · 📰 {n_lbl}({n_sc:+d})" if (n_lbl and n_sc != 0) else ""
            out.append(f"  → 실적 {earn_str} · 손절 {sl_s} · 꼭지위험 {top_lbl}{news_bit}")
            if n_hl and n_sc >= 8:
                out.append(f"  ↳ 속보: {n_hl[:58]}")
    if bench:
        out.append("  [주요 급등주 파동·꼭지 진단]")
        for b in bench[:5]:
            ts = float(b.get("top_score", 0.0))
            dd = float(b.get("dd_52w_pct", 0.0))
            if dd <= -35:
                t_lbl = f"🔵{ts:.0f}점 (깊은조정·바닥재탐색 · 52주 {dd:+.0f}%)"
            elif ts >= 65:
                t_lbl = f"🔴{ts:.0f}점 (종료경고 · 52주 {dd:+.0f}%)"
            elif ts >= 40:
                t_lbl = f"🟡{ts:.0f}점 (절반익절 경계 · 52주 {dd:+.0f}%)"
            else:
                t_lbl = f"🟢{ts:.0f}점 (한파동 여력 · 52주 {dd:+.0f}%)"
            out.append(f"  - {b['name']}({b['symbol']}): 꼭지위험 {t_lbl}")
    return as_of, out


def format_surge_reply(surge_json_path: Optional[Path] = EARNINGS_TOP_JSON) -> str:
    """Format standalone /surge reply covering both KR & US earnings-improving surge radar."""
    parts = ["🚀 [흑자·실적개선 4대 급등초입 레이더 & 꼭지점수(0~100)]"]
    for mkt, lbl in (("KR", "🇰🇷 한국"), ("US", "🇺🇸 미국")):
        as_of, slines = load_surge_radar_lines(mkt, surge_json_path=surge_json_path, top_n=5)
        if slines:
            parts.append("")
            parts.append(f"{lbl} ({as_of})")
            parts.extend(slines)
    if len(parts) == 1:
        return "급등초입 레이더 데이터가 아직 생성되지 않았습니다."
    parts.append("")
    parts.append("※ 꼭지점수 기준: 🟢<40 한파동여력 / 🟡40~64 절반익절경계 / 🔴65+ 종료경고 (PAPER 전용)")
    return "\n".join(parts)


def format_status_reply(paper_state_path: Path = PAPER_STATE) -> str:
    if not paper_state_path.exists():
        return "PAPER 스윙 원장이 아직 초기화되지 않았습니다."
    st = json.loads(paper_state_path.read_text(encoding="utf-8"))
    lines = ["📊 JEV 스윙 PAPER 현황 (실주문 잠금)"]
    for m in ("KR", "US"):
        ms = st["market_status"][m]
        v2_s = f" / v2:{ms['regime_v2_label']}" if ms.get("regime_v2_label") else ""
        lines.append(f"[{m}] {ms['as_of_date']} · {ms['regime_label']}{v2_s} (비중 {ms['size_pct']}%) · 지수 {ms['bench_close']:,.2f}")
    lines.append("")
    for bname, b in st["books"].items():
        ret = (b["equity"] / b["initial_cash"] - 1.0) * 100.0
        n_pos = len(b.get("positions") or {})
        lines.append(f"• {bname}: {b['equity']:,.0f} ({ret:+.2f}%, 보유 {n_pos}종목)")
    return "\n".join(lines)


def format_plan_reply(paper_state_path: Path = PAPER_STATE) -> str:
    if not paper_state_path.exists():
        return "PAPER 스윙 계획표가 없습니다."
    st = json.loads(paper_state_path.read_text(encoding="utf-8"))
    lines = ["🧭 다음 개장 시가 예정 종목 (PAPER)"]
    for bname, b in st["books"].items():
        if b.get("kind") == "blend":
            continue
        max_p = int(b["policy"]["max_positions"])
        cands = b.get("pending_buys") or []
        if not cands:
            extra = " (SPY 50% 코어 대기)" if b.get("kind") == "core_satellite" and b.get("core_pending_init") else ""
            lines.append(f"• {bname}: 현금 대기{extra}")
        else:
            picked = ", ".join(
                f"{c['name']}({c['symbol']}, 테마:{c.get('theme', '—')}, 비중{c['slot_weight_pct']}%, 손절{c['stop_price']:,.0f})"
                for c in cands[:max_p]
            )
            lines.append(f"• {bname}: {picked}")
    return "\n".join(lines)


def format_theme_reply(theme_json_path: Path = THEME_JSON) -> str:
    if not theme_json_path.exists():
        return "테마 분석 파일이 아직 생성되지 않았습니다."
    d = json.loads(theme_json_path.read_text(encoding="utf-8"))
    lines = ["🔥 최신 한·미 주도 테마 TOP 4"]
    for m, flag in (("KR", "🇰🇷 한국"), ("US", "🇺🇸 미국")):
        snap = d["latest_themes"][m]
        reg = d["current_regimes"][m]
        lines.append(f"\n[{flag} · {snap['as_of_date']} · {reg['regime_label']}]")
        _, t_lines = load_market_theme_lines(m, theme_json_path=theme_json_path, top_n=4)
        lines.extend(t_lines)
    return "\n".join(lines)


def _fmt_price(val: float, market: str) -> str:
    return f"{val:,.0f}원" if market == "KR" else f"${val:,.2f}"


def _fmt_stock_label(name: str, symbol: str) -> str:
    return symbol if (not name or name == symbol) else f"{name} ({symbol})"


def _fmt_meta_line(item: dict) -> str:
    parts = []
    if item.get("theme"):
        parts.append(f"테마:{item['theme']}")
    f_bits = []
    if item.get("pbr") is not None:
        f_bits.append(f"PBR {item['pbr']}x")
    if item.get("per") is not None:
        f_bits.append(f"PER {item['per']}x")
    if item.get("roe_pct") is not None:
        f_bits.append(f"ROE {item['roe_pct']}%")
    if f_bits:
        verdict = f"({item['fund_verdict']})" if item.get("fund_verdict") else ""
        parts.append("·".join(f_bits) + verdict)
    elif item.get("fund_verdict"):
        parts.append(f"재무:{item['fund_verdict']}")
    if item.get("ma240_vs_pct") is not None:
        ord_s = item.get("ma240_order") or ""
        parts.append(f"240선 {item['ma240_vs_pct']:+.1f}%{ord_s}")
    if item.get("overheat_score") is not None:
        ohv = float(item["overheat_score"])
        oh_tag = "🚨과열관망" if ohv >= 70.0 else ("주의" if ohv >= 50.0 else "안정")
        parts.append(f"과열 {ohv:.0f}/100({oh_tag})")
    return " | ".join(parts)


def _select_lead_book(state: dict, market: str) -> dict:
    lead_book = "KR_M2_챔피언_바닥V2_집중3슬롯" if market == "KR" else "US_M2_챔피언_RS돌파_집중3슬롯"
    books = state.get("books") or {}
    b = books.get(lead_book)
    if b is None:
        b = next(v for v in books.values() if v.get("market") == market)
    return b


def _format_positions_section(state: dict, market: str) -> List[str]:
    """Summarize open PAPER positions and pending sells for the given market (if any exist)."""
    lines: List[str] = []
    for bname, b in (state.get("books") or {}).items():
        if b.get("market") != market:
            continue
        pos = b.get("positions") or {}
        psells = b.get("pending_sells") or {}
        if not pos and not psells:
            continue
        short_b = bname.split("_")[0] + "_" + bname.split("_")[1] if "_" in bname else bname
        for sym, p in list(pos.items())[:5]:
            nm = p.get("name", sym)
            ep = float(p.get("entry_price") or 0.0)
            cp = float(p.get("last_close") or ep)
            ret = ((cp / ep - 1.0) * 100.0) if ep > 0 else 0.0
            sl = float(p.get("stop_price") or 0.0)
            sl_s = f" · 손절 {_fmt_price(sl, market)}" if sl > 0 else ""
            tag = " [매도예정]" if sym in psells else ""
            lines.append(f"• [{short_b}] {nm}({sym}) {_fmt_price(cp, market)} ({ret:+.1f}%){sl_s}{tag}")
    return lines


def _load_ops_market_snapshot(
    market: str,
    ops_state_path: Optional[Path] = OPS_STATE_JSON,
) -> Tuple[List[dict], Optional[dict]]:
    """Load precomputed Top Picks (1~5) and conservative sizing guide from isolated AI Ops state."""
    if ops_state_path is None or not ops_state_path.exists():
        return [], None
    try:
        ops = json.loads(ops_state_path.read_text(encoding="utf-8"))
        ms = (ops.get("market_status") or {}).get(market) or {}
        picks = ms.get("top_picks") or []
        guide = ms.get("sizing_guide")
        return list(picks), (dict(guide) if isinstance(guide, dict) else None)
    except Exception:
        return [], None


def _build_fallback_top_picks(
    market: str,
    cands: List[dict],
    watch: List[dict],
    ch_watch: List[dict],
) -> List[dict]:
    """Build ranked Top 1~5 fallback from Champion state when AI Ops top_picks is unavailable."""
    seen = set()
    picks: List[dict] = []

    def _add(item: dict, status: str, is_buy: bool, default_reasons: List[str]) -> None:
        sym = str(item.get("symbol") or "")
        if not sym or sym in seen or len(picks) >= 5:
            return
        seen.add(sym)
        lc = float(item.get("last_close") or 0.0)
        ohv = item.get("overheat_score")
        oh_f = float(ohv) if ohv is not None else None
        oh_z = "안정권" if (oh_f is not None and oh_f < 50.0) else ("주의권" if (oh_f is not None and oh_f < 70.0) else ("과열관망" if oh_f is not None else "—"))
        picks.append({
            "rank": len(picks) + 1,
            "symbol": sym,
            "name": item.get("name", sym),
            "theme": item.get("theme", "기타·업종일반"),
            "status": status,
            "is_buy_ready": is_buy,
            "last_close": lc,
            "ai_pred_pct": item.get("ai_pred_pct"),
            "rs60_rank_pct": item.get("rs60_rank"),
            "overheat_score": oh_f,
            "overheat_zone": oh_z,
            "stop_price": item.get("stop_price") or (round(lc * 0.93, 2) if lc > 0 else 0.0),
            "trail_activate_price": item.get("trail_activate_price") or (round(lc * 1.06, 2) if lc > 0 else 0.0),
            "reasons": list(item.get("rationale") or default_reasons)[:3],
        })

    for c in cands:
        _add(c, "매수권 통과", True, ["챔피언/도전자 매수 조건 동시 통과"])
    for cw in ch_watch:
        _add(
            cw,
            "조건부 최우선 관찰",
            False,
            [
                f"상승채널 {cw.get('zone', '저점권')} · 과열 {cw.get('overheat_score', '—')}/100 · {cw.get('fund_verdict', '흑자')}",
                f"채널 하단 {_fmt_price(float(cw.get('lower', 0.0)), market)} ↔ 상단 {_fmt_price(float(cw.get('upper', 0.0)), market)}",
            ],
        )
    for w in watch:
        ohv = w.get("overheat_score")
        st_lbl = "과열 관망" if (ohv is not None and float(ohv) >= 70.0) else "조건부 관찰"
        _add(w, st_lbl, False, [str(w.get("note") or "차트 근접 관측")])
    return picks


def _format_top_picks_and_conservative_section(
    market: str,
    ms: dict,
    cands: List[dict],
    watch: List[dict],
    ch_watch: List[dict],
    ops_state_path: Optional[Path] = OPS_STATE_JSON,
) -> List[str]:
    """Render Top Pick (#1 + explicit reasons), Runner-ups (#2~#5), and validated conservative sizing guide."""
    picks, guide = _load_ops_market_snapshot(market, ops_state_path=ops_state_path)
    if not picks:
        picks = _build_fallback_top_picks(market, cands, watch, ch_watch)
    if not picks:
        return []

    mkt_lbl = "한국" if market == "KR" else "미국"
    top1 = picks[0]
    has_buy = any(p.get("is_buy_ready") for p in picks)
    lines: List[str] = [""]
    lines.append(
        f"🏆 [{mkt_lbl} 최선호주 (1순위) & 차순위 (2~{len(picks)}위)]"
        if len(picks) >= 2
        else f"🏆 [{mkt_lbl} 최선호주 (1순위)]"
    )
    if not has_buy:
        lines.append("• ※ 금일 즉시 매수권 0건 → 조건 충족 시 최우선 관찰·대기 순위입니다.")

    px1 = _fmt_price(float(top1.get("last_close") or 0.0), market)
    oh1 = top1.get("overheat_score")
    oh1_s = f"{float(oh1):.1f}/100({top1.get('overheat_zone', '')})" if oh1 is not None else "—"
    lines.append(
        f"★ 최선호주 1위: {_fmt_stock_label(top1.get('name', ''), top1.get('symbol', ''))} "
        f"[{top1.get('status', '관찰')}] · {px1} · 테마:{top1.get('theme', '기타')}"
    )
    for r_i, reason in enumerate((top1.get("reasons") or [])[:3], start=1):
        lines.append(f"  - 최선호 이유 {r_i}: {reason}")
    sl1 = float(top1.get("stop_price") or 0.0)
    tr1 = float(top1.get("trail_activate_price") or 0.0)
    if sl1 > 0.0:
        lines.append(
            f"  - 방어선/과열: 과열 {oh1_s} · 손절 {_fmt_price(sl1, market)} / 트레일링 활성 {_fmt_price(tr1, market)}"
        )

    if len(picks) >= 2:
        lines.append("📋 [차순위 (2~5위)]")
        for p in picks[1:5]:
            r_num = int(p.get("rank") or 0)
            px_s = _fmt_price(float(p.get("last_close") or 0.0), market)
            oh_v = p.get("overheat_score")
            oh_tag = f"과열 {float(oh_v):.0f}점" if oh_v is not None else "과열 —"
            ai_v = p.get("ai_pred_pct")
            ai_tag = f" · AI {float(ai_v):+.2f}%" if ai_v is not None else ""
            rs_v = p.get("rs60_rank_pct")
            rs_tag = f" · RS상위 {max(1.0, 100.0 - float(rs_v)):.0f}%" if rs_v is not None else ""
            short_reason = (p.get("fund_summary") or ((p.get("reasons") or [""])[0]))
            lines.append(
                f"  {r_num}위) {_fmt_stock_label(p.get('name', ''), p.get('symbol', ''))} "
                f"[{p.get('status', '관찰')}] {px_s} · {oh_tag}{ai_tag}{rs_tag} · 테마:{p.get('theme', '기타')}"
            )
            if short_reason:
                lines.append(f"      ↳ {short_reason}")

    # Validated conservative entry sizing guide (C1 M2 / C4 50% Cash Buffer / C5 Defensive Core)
    if guide is None:
        base_mult = float(ms.get("size_pct", 0)) / 100.0
        guide = {
            "m1_slot_pct": round((100.0 / 3.0) * base_mult, 1),
            "m2_slot_pct": round((100.0 / 3.0) * base_mult, 1),
            "c4_half_cash_slot_pct": round((100.0 / 3.0) * base_mult * 0.50, 1),
            "c5_defensive_slot_pct": round((100.0 / 3.0) * base_mult * (0.40 if market == "KR" else 0.35), 1),
        }
    c5_desc = "M2 40%+채널30%+현금30%" if market == "KR" else "SPY 35%+M2 35%+현금30%"
    lines.append("🛡️ [보수적 진입 비중 가이드 (4.5년 검증 반영)]")
    lines.append(
        f"• 표준 M1(과열<75): 슬롯당 {guide['m1_slot_pct']}% | 보수 M2(과열<70·거시4단계): {guide['m2_slot_pct']}%"
    )
    lines.append(
        f"• 안전현금 50% C4(MDD -7%대): 슬롯당 {guide['c4_half_cash_slot_pct']}% | 방어분산 C5({c5_desc}): {guide['c5_defensive_slot_pct']}%"
    )
    return lines


def _format_intraday_closebet_section(
    market: str,
    cands: List[dict],
    watch: List[dict],
    ops_picks: List[dict],
    intraday_checker=None,
) -> List[str]:
    """Render live 14:00 intraday gap & surge verdict for close-betting candidates."""
    pool: List[dict] = []
    seen = set()
    for src in (cands, ops_picks, watch):
        for item in src:
            sym = str(item.get("symbol") or "")
            if sym and sym not in seen:
                seen.add(sym)
                pool.append(item)
    if not pool:
        return []
    try:
        if intraday_checker is None:
            from refresh_daily_context import fetch_intraday_closebet_check

            checked = fetch_intraday_closebet_check(pool, market=market, max_items=6)
        else:
            checked = intraday_checker(pool, market=market)
    except Exception:
        checked = []

    if not checked:
        return [
            "",
            "⏱️ [14:00 장중 실시간 갭·급등 판정]",
            "• 실시간 시세 미수신(오프라인/장외) — 14:30~15:00 진입 전 당일 시가갭(<=3~4%)·등락률(<=4~5%) 직접 확인 필요",
        ]

    lines = ["", "⏱️ [14:00 장중 실시간 시가갭·급등 자동 판정 (종가배팅 필터)]"]
    for row in checked:
        px_s = _fmt_price(float(row["live_price"]), market)
        lines.append(
            f"• {_fmt_stock_label(row.get('name', ''), row['symbol'])} {px_s} "
            f"(시가갭 {row['gap_pct']:+.1f}% / 당일 {row['day_ret_pct']:+.1f}%) → {row['verdict']}"
        )
    return lines


def format_market_brief(
    state: dict,
    market: str,
    slot: str = "kr_close",
    macro_path: Optional[Path] = MACRO_JSON,
    theme_json_path: Optional[Path] = THEME_JSON,
    ops_state_path: Optional[Path] = OPS_STATE_JSON,
    surge_json_path: Optional[Path] = EARNINGS_TOP_JSON,
    include_intraday_live: Optional[bool] = None,
    intraday_checker=None,
) -> str:
    """Build a single-market stock trading briefing for `kr_close`, `us_morning`, or `us_evening`."""
    ms = state["market_status"][market]
    b = _select_lead_book(state, market)
    oos_day = max(0, len(b.get("equity_history") or []) - 1)
    max_p = int(b["policy"]["max_positions"])
    cands = b.get("pending_buys") or []
    watch = ms.get("watch_near") or []
    ch_watch = ms.get("channel_watch") or []
    v2_txt = f" / 안정화v2: {ms['regime_v2_label']}" if ms.get("regime_v2_label") else ""
    as_of = str(ms.get("as_of_date") or "")

    is_us_evening = (slot == "us_evening")
    if slot == "kr_close":
        header = f"🇰🇷 [한국장 마감 브리핑] ({as_of} · 60일 OOS {oos_day}/60일 · #1 M1 흑자 종가배팅)"
        index_name = "KOSPI"
    elif slot == "kr_pre":
        header = f"☀️ 🇰🇷 [한국장 08:30 1차 리서치 보고] (직전 종가 {as_of} · 아침 추격 금지)"
        index_name = "KOSPI"
    elif slot == "kr_closebet":
        header = f"🎯 🇰🇷 [한국장 14:00 종가배팅 2차 체크] (14:30~15:00 진입 판단 · 기준 {as_of})"
        index_name = "KOSPI"
    elif slot == "us_evening":
        header = f"🌙 🇺🇸 [저녁 미국장 관심종목 브리핑] (개장 전 체크 · 직전 종가 {as_of})"
        index_name = "SPY"
    else:
        header = f"🌅 🇺🇸 [아침 미국장 마감 브리핑] ({as_of} · 60일 OOS {oos_day}/60일 · #1 M6/M2)"
        index_name = "SPY"

    lines: List[str] = [header, ""]

    # 1. 장세 & 시황
    lines.append("🧭 [장세 & 시황]" if not is_us_evening else "🧭 [미국장 개장 전 장세 & 시황 체크]")
    lines.append(f"• 장세/비중: {ms['regime_label']}{v2_txt} → 투입 비중 {ms['size_pct']}%")
    lines.append(
        f"• {index_name} 지수: {ms['bench_close']:,.2f} "
        f"(20일선 {ms['bench_vs_ma20_pct']:+.2f}% / 60일선 {ms.get('bench_vs_ma60_pct', 0.0):+.2f}%)"
    )
    lines.append(
        f"• 시장 확산도: 20일선 상회 {ms['breadth_ma20_pct']:.1f}% / 60일선 상회 {ms.get('breadth_ma60_pct', 0.0):.1f}%"
    )
    if ms.get("regime_reason"):
        lines.append(f"• 판단 요약: {ms['regime_reason']}")
    if slot == "kr_pre":
        lines.append("• 📌 08:30 행동 원칙: 아침 시가 급등 갭(+4%↑) 추격 금지 → 14:00 2차 리서치 후 14:30~15:00 종가배팅 대기")
    elif slot == "kr_closebet":
        lines.append("• 📌 14:00 종가배팅 체크: 과열점수 70~75점↑ 종목 및 당일 +5%↑ 급등 종목은 관망 신호로 제외")
    if is_us_evening and str(ms.get("regime_v2") or "").upper() == "BEAR":
        lines.append("• ⚠️ 주의: 안정화 v2 하락장(BEAR) 구간 — 추격 매수 자제, 우량 저점·회복 신호 중심 관찰")
    macro_line = load_macro_summary_line(macro_path=macro_path, as_of_date=as_of or None)
    if macro_line:
        lines.append(f"• 거시 위험지수(0~100): {macro_line}")
    try:
        from index_channel_gate import (
            format_index_channel_telegram_lines,
            format_index_overheat_breadth_line,
        )

        idx_ch_lines = format_index_channel_telegram_lines(market)
        if idx_ch_lines:
            lines.append("• 📐 [종합지수 추세선 지지/저항 위치 (60일 채널)]")
            lines.extend(idx_ch_lines)
        idx_temp_line = format_index_overheat_breadth_line(
            market,
            breadth_ma20_pct=ms.get("breadth_ma20_pct"),
        )
        if idx_temp_line:
            lines.append(idx_temp_line)
    except Exception:
        pass

    # 1-b. 최선호주 (1순위 + 이유) · 차순위 (2~5위) · 보수적 진입 비중 가이드
    ops_picks_loaded, _ = _load_ops_market_snapshot(market, ops_state_path=ops_state_path)
    lines.extend(
        _format_top_picks_and_conservative_section(
            market=market,
            ms=ms,
            cands=cands,
            watch=watch,
            ch_watch=ch_watch,
            ops_state_path=ops_state_path,
        )
    )

    # 1-c. 14:00 종가배팅 슬롯 전용 장중 실시간 갭·급등 자동 판정
    do_live = (
        include_intraday_live
        if include_intraday_live is not None
        else (slot == "kr_closebet" and (intraday_checker is not None or ops_state_path == OPS_STATE_JSON))
    )
    if do_live:
        lines.extend(
            _format_intraday_closebet_section(
                market=market,
                cands=cands,
                watch=watch,
                ops_picks=ops_picks_loaded,
                intraday_checker=intraday_checker,
            )
        )

    # 2. 매수권 진입 종목 & 매수 이유
    lines.append("")
    if cands:
        sec_title = (
            f"🎯 [오늘 밤 시가 진입 예정 종목 — 상위 {min(len(cands), max_p)}종목]"
            if is_us_evening
            else f"🎯 [매수권 진입 종목 & 매수 이유 — 상위 {min(len(cands), max_p)}종목]"
        )
        lines.append(sec_title)
        for idx, c in enumerate(cands[:max_p], start=1):
            px_s = _fmt_price(float(c["last_close"]), market)
            sl_s = _fmt_price(float(c["stop_price"]), market)
            tr_s = _fmt_price(float(c["trail_activate_price"]), market)
            theme_tag = f" · 테마:{c['theme']}" if c.get("theme") else ""
            lines.append(f"{idx}) {_fmt_stock_label(c['name'], c['symbol'])}{theme_tag} · 비중 {c['slot_weight_pct']}% · 종가 {px_s}")
            rationale = c.get("rationale") or []
            if rationale:
                for r_line in rationale:
                    lines.append(f"   - {r_line}")
            else:
                lines.append(f"   - 손절 {sl_s} / 트레일링 활성 {tr_s}")
    else:
        lines.append("⏸️ [매수권 진입 종목 없음 — 현금 대기]")
        if ms["size_pct"] == 0:
            lines.append("   - 사유: 하락·충격장 보호 발동으로 신규 매수 전면 차단")
        else:
            lines.append("   - 사유: 10·20일 AI 앙상블 + 차트 조건을 동시에 통과한 종목 없음")

    # 3. 보유 포지션 요약 (보유 종목 있을 때만)
    pos_lines = _format_positions_section(state, market)
    if pos_lines:
        lines.append("")
        lines.append("💼 [현재 PAPER 보유 현황]")
        lines.extend(pos_lines)

    # 4. 관심종목 — 차트 통과 근접 (종목별 테마 포함)
    watch_limit = 5 if is_us_evening else 3
    if watch:
        lines.append("")
        lines.append("👀 [관심종목 — 차트 조건 통과 · 근접 관측]" if not is_us_evening else "👀 [오늘 밤 관심종목 — 추세·RS돌파 근접]")
        for w in watch[:watch_limit]:
            px_s = _fmt_price(float(w["last_close"]), market)
            verdict_flag = " ⚠️적자" if w.get("fund_verdict") == "적자주의" else ""
            lines.append(f"• {_fmt_stock_label(w['name'], w['symbol'])} {px_s} · 거래량 {w['vol_ratio']:.2f}x{verdict_flag}")
            meta_l = _fmt_meta_line(w)
            if meta_l:
                lines.append(f"  [{meta_l}]")
            lines.append(f"  → {w['note']}")

    # 5. 관심종목 — 상승추세 채널 파동회전 (종목별 테마 + 하단 매수선 / 상단 매도선)
    ch_limit = 4 if is_us_evening else 3
    if ch_watch:
        lines.append("")
        lines.append(
            "📐 [관심종목 — 상승채널 파동회전 (하단 매수선↔상단 매도선)]"
            if not is_us_evening
            else "📐 [오늘 밤 관심종목 — 상승채널 저점매수권]"
        )
        for cw in ch_watch[:ch_limit]:
            px_s = _fmt_price(float(cw["last_close"]), market)
            lo_s = f"{cw['lower']:,.0f}" if market == "KR" else f"${cw['lower']:,.2f}"
            up_s = f"{cw['upper']:,.0f}" if market == "KR" else f"${cw['upper']:,.2f}"
            lines.append(
                f"• {_fmt_stock_label(cw['name'], cw['symbol'])} {px_s} [{cw['zone']}] · 하단 {lo_s}↔상단 {up_s} (폭 {cw['width_pct']:.0f}%)"
            )
            meta_l = _fmt_meta_line(cw)
            if meta_l:
                lines.append(f"  [{meta_l}]")

    # 6. 해당 시장 주도 테마 TOP 4 (한국/미국 분리)
    t_as_of, theme_lines = load_market_theme_lines(market, theme_json_path=theme_json_path, top_n=4)
    if theme_lines:
        mkt_lbl = "한국" if market == "KR" else "미국"
        t_date = f" ({t_as_of})" if t_as_of else ""
        lines.append("")
        lines.append(f"🔥 [{mkt_lbl} 주도 테마 TOP {len(theme_lines)}{t_date}]")
        lines.extend(theme_lines)

    # 7. 흑자·실적개선 4대 급등초입 후보 & 대시세 꼭지점수(0~100) 레이더
    s_as_of, surge_lines = load_surge_radar_lines(market, surge_json_path=surge_json_path, top_n=4)
    if surge_lines:
        mkt_lbl = "한국" if market == "KR" else "미국"
        s_date = f" ({s_as_of})" if s_as_of else ""
        lines.append("")
        lines.append(f"🚀 [{mkt_lbl} 흑자·실적개선 급등초입 레이더 & 꼭지점수{s_date}]")
        lines.extend(surge_lines)

    # 8. Data-Lab (대량 모의 6계좌 & 전수 판정 원장) 1줄 요약
    try:
        from data_lab import DATA_LAB_DIR, format_data_lab_telegram_summary

        if (DATA_LAB_DIR / "lab_state.json").exists():
            lines.append("")
            lines.append(format_data_lab_telegram_summary(DATA_LAB_DIR, compact=True))
    except Exception:
        pass

    lines.append("")
    lines.append("※ PAPER 관측·참고 브리핑이며 수익을 보장하지 않습니다 (실주문 잠금).")
    return "\n".join(lines)


def format_buy_zone_brief(
    state: dict,
    market: str,
    macro_path: Optional[Path] = MACRO_JSON,
    theme_json_path: Optional[Path] = THEME_JSON,
) -> str:
    """Backward-compatible wrapper returning the market closing briefing for KR or US."""
    slot = "kr_close" if market == "KR" else "us_morning"
    return format_market_brief(state, market, slot=slot, macro_path=macro_path, theme_json_path=theme_json_path)


def format_slot_brief(
    slot: str,
    paper_state_path: Path = PAPER_STATE,
    macro_path: Optional[Path] = MACRO_JSON,
    theme_json_path: Optional[Path] = THEME_JSON,
) -> str:
    """Load state.json and format one of `kr_close`, `us_morning`, `us_evening`."""
    if slot not in SLOT_MARKET:
        raise ValueError(f"지원하지 않는 브리핑 슬롯입니다: {slot}")
    if not paper_state_path.exists():
        return "PAPER 챔피언 원장이 아직 초기화되지 않았습니다."
    st = json.loads(paper_state_path.read_text(encoding="utf-8"))
    return format_market_brief(st, SLOT_MARKET[slot], slot=slot, macro_path=macro_path, theme_json_path=theme_json_path)


def format_buy_zone_reply(market: str = "ALL", paper_state_path: Path = PAPER_STATE) -> str:
    if not paper_state_path.exists():
        return "PAPER 챔피언 원장이 아직 초기화되지 않았습니다."
    st = json.loads(paper_state_path.read_text(encoding="utf-8"))
    if market == "ALL":
        return format_buy_zone_brief(st, "KR") + "\n\n" + ("─" * 18) + "\n\n" + format_buy_zone_brief(st, "US")
    return format_buy_zone_brief(st, market)


def format_paper_close_report_card(
    state: dict,
    market: str,
    block_label: str = "4/4",
    ops_state_path: Path = OPS_STATE_JSON,
    lab_dir: Optional[Path] = None,
) -> str:
    """Compact daily post-close PAPER trading result card for KR (16:00) or US (07:30)."""
    flag = "🇰🇷" if market == "KR" else "🇺🇸"
    mkt_ko = "한국장" if market == "KR" else "미국장"
    ms = (state.get("market_status") or {}).get(market) or {}
    as_of = str(ms.get("as_of_date") or "—")

    # 1) Champion 60d OOS lead book
    champ_b = _select_lead_book(state, market)
    c_eq_h = champ_b.get("equity_history") or []
    c_days = max(0, len(c_eq_h) - 1)
    c_init = float(champ_b.get("initial_cash") or (c_eq_h[0]["equity"] if c_eq_h else 1.0))
    c_cur = float(c_eq_h[-1]["equity"]) if c_eq_h else c_init
    c_ret = ((c_cur / c_init) - 1.0) * 100.0 if c_init > 0 else 0.0
    c_pos = len(champ_b.get("positions") or {})
    c_closed = len(champ_b.get("closed_trades") or [])

    lines = [
        f"📊 [{block_label} 모의투자 마감 보고 · {mkt_ko}] ({as_of} · PAPER)",
        f"• 본진 챔피언: {c_days}/60일 · 수익 {c_ret:+.2f}% · 보유 {c_pos} · 청산 {c_closed}건",
    ]

    # 2) AI Ops Challenger books for this market (if initialized)
    if ops_state_path and ops_state_path.exists():
        try:
            ops_st = json.loads(ops_state_path.read_text(encoding="utf-8"))
            chals = [b for b in (ops_st.get("challengers") or {}).values() if b.get("market") == market]
            if chals:
                lead_ch = chals[0]
                ch_h = lead_ch.get("equity_history") or []
                ch_days = max(0, len(ch_h) - 1)
                ch_init = float(lead_ch.get("initial_cash") or (ch_h[0]["equity"] if ch_h else 1.0))
                ch_cur = float(lead_ch.get("equity") or (ch_h[-1]["equity"] if ch_h else ch_init))
                ch_ret = ((ch_cur / ch_init) - 1.0) * 100.0 if ch_init > 0 else 0.0
                ch_pos = len(lead_ch.get("positions") or {})
                ch_cl = len(lead_ch.get("closed_trades") or [])
                tag = "K5_OR" if market == "KR" else "R4"
                lines.append(f"• AI 도전자({tag}): {ch_days}일 · 수익 {ch_ret:+.2f}% · 보유 {ch_pos} · 청산 {ch_cl}건")
        except Exception:
            pass

    # 3) Data-Lab v2 (6 books for this market — 1-month real-time tracker)
    try:
        from data_lab import DATA_LAB_DIR, LIVE_1M_TARGET_DAYS

        ld = lab_dir if lab_dir is not None else DATA_LAB_DIR
        lp = ld / "lab_state.json"
        sp = ld / "ledger_summary.json"
        if lp.exists():
            lst = json.loads(lp.read_text(encoding="utf-8"))
            lsm = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
            m_books = [b for b in (lst.get("books") or {}).values() if b.get("market") == market]
            bm = lst.get("book_metrics") or {}
            if m_books:
                l_days = max(max(0, len(b.get("equity_history") or []) - 1) for b in m_books)
                l_open = sum(len(b.get("positions") or {}) for b in m_books)
                l_closed = sum(len(b.get("closed_trades") or []) for b in m_books)
                l_asof = max(str(b.get("last_processed_date") or "") for b in m_books)
                today_new = sum(
                    1
                    for b in m_books
                    for p in (b.get("positions") or {}).values()
                    if str(p.get("entry_date") or "") == l_asof
                )
                today_exit = sum(
                    1
                    for b in m_books
                    for tr in (b.get("closed_trades") or [])
                    if str(tr.get("exit_date") or "") == l_asof
                )
                lines.append(
                    f"• 🧪 Data-Lab(6계좌): {l_days}/{LIVE_1M_TARGET_DAYS}일 · 보유 {l_open} · 누적청산 {l_closed}건 (오늘 진입 {today_new} / 청산 {today_exit})"
                )
                short_names = {
                    "WIDE_SWING": "완화스윙",
                    "SURGE_4ENG": "급등4엔진",
                    "R4_CHANNEL": "R4채널",
                    "ALL543_MOM": "전종목모멘텀",
                    "ALL284_MOM": "전종목모멘텀",
                    "PULLBACK_DIP": "눌림목",
                    "SHORT_SWING": "단기6일",
                    "E1_SPY_PARK": "E1(SPY파킹)",
                }
                bits = []
                for b in m_books:
                    bn = str(b.get("book_name") or "")
                    suf = bn.replace(f"LAB_{market}_", "")
                    lbl = short_names.get(suf, suf)
                    ret_v = float((bm.get(bn) or {}).get("total_ret_pct", 0.0))
                    bits.append(f"{lbl} {ret_v:+.1f}%")
                if bits:
                    lines.append("  " + " | ".join(bits[:3]))
                    if len(bits) > 3:
                        lines.append("  " + " | ".join(bits[3:7]))
                m_led = sum(int(g.get("count") or 0) for g in (lsm.get("groups") or []) if g.get("market") == market)
                lines.append(f"• 전수 판정 원장({mkt_ko}): {m_led:,}건 누적 (상세 /lab)")
    except Exception:
        pass

    try:
        from pick_tracker import PICK_TRACKER_DIR, format_pick_tracker_telegram

        if (PICK_TRACKER_DIR / "picks_summary.json").exists():
            lines.append(format_pick_tracker_telegram(PICK_TRACKER_DIR, compact=True))
    except Exception:
        pass

    lines.append(f"※ {flag} PAPER 모의투자 결과이며 수익을 보장하지 않습니다.")
    return "\n".join(lines)


def format_market_brief_blocks(
    state: dict,
    market: str,
    slot: str = "kr_close",
    macro_path: Optional[Path] = MACRO_JSON,
    theme_json_path: Optional[Path] = THEME_JSON,
    ops_state_path: Optional[Path] = OPS_STATE_JSON,
    surge_json_path: Optional[Path] = EARNINGS_TOP_JSON,
    w_json_path: Optional[Path] = None,
    lab_dir: Optional[Path] = None,
    include_intraday_live: Optional[bool] = None,
    intraday_checker=None,
) -> List[str]:
    """Build mobile-friendly short card blocks (3 cards pre/intraday, 4 cards post-close with daily PAPER report)."""
    ms = state["market_status"][market]
    b = _select_lead_book(state, market)
    max_p = int(b["policy"]["max_positions"])
    cands = b.get("pending_buys") or []
    watch = ms.get("watch_near") or []
    ch_watch = ms.get("channel_watch") or []
    as_of = str(ms.get("as_of_date") or "—")

    flag = "🇰🇷" if market == "KR" else "🇺🇸"
    mkt_ko = "한국장" if market == "KR" else "미국장"
    is_close_slot = slot in ("kr_close", "us_morning")
    n_tot = 5 if is_close_slot else 4
    slot_tag = {
        "kr_pre": "08:30 장전",
        "kr_closebet": "14:30 종가배팅·순환매",
        "kr_close": "마감",
        "us_morning": "마감",
        "us_evening": "21:30 장전",
    }.get(slot, "")

    # ---------- BLOCK 1: 오늘 결론 & 지수 단기 지지/저항 · 추세 상단/하단 · 매매 안정/금지권 ----------
    b1: List[str] = [f"{flag} [1/{n_tot} 오늘 결론 · {mkt_ko} {slot_tag}] ({as_of})"]
    idx_lines: List[str] = []
    try:
        from index_channel_gate import format_index_channel_telegram_lines

        idx_lines = format_index_channel_telegram_lines(market)
    except Exception:
        idx_lines = []

    macro_line = load_macro_summary_line(macro_path=macro_path, as_of_date=as_of or None)
    macro_head = macro_line.split("|")[0].strip() if macro_line else ""
    macro_prohibit = ("🔴고위험" in macro_head) or ("🟠과열" in macro_head)
    macro_caution = ("🟡주의" in macro_head)

    if idx_lines:
        verdicts = [x.strip() for x in idx_lines if x.strip().startswith("→")]
        joined_idx = "\n".join(idx_lines)
        if ("🔴매매 금지권" in joined_idx) or macro_prohibit:
            overall_zone = "🔴 매매 금지권"
        elif ("🟡선별·종목장세" in joined_idx):
            overall_zone = "🟡 선별·종목장세"
        elif ("🟡선별·분할권" in joined_idx) or macro_caution:
            overall_zone = "🟡 선별·분할권"
        else:
            overall_zone = "🟢 매매 안정권"
        v_txt = verdicts[0].lstrip("→").strip() if verdicts else ""
        b1.append(f"• 종합 구간: {overall_zone}" + (f" ({v_txt})" if v_txt else ""))
        # Show index header + short/trend support-resistance lines cleanly for both indices
        shown_idx = 0
        for ln in idx_lines:
            s = ln.strip()
            if s.startswith("•"):
                if shown_idx >= 2:
                    break
                b1.append(s)
                shown_idx += 1
            elif s.startswith("├") and shown_idx <= 2:
                b1.append("  " + s)
    else:
        overall_zone = "🔴 매매 금지권" if int(ms.get("size_pct", 0)) == 0 else ("🟢 매매 안정권" if int(ms.get("size_pct", 0)) >= 80 else "🟡 선별·분할권")
        b1.append(f"• 종합 구간: {overall_zone} · {ms.get('regime_label', '—')} (비중 {ms.get('size_pct', 0)}%)")

    try:
        from index_channel_gate import format_index_overheat_breadth_line

        idx_temp_line = format_index_overheat_breadth_line(
            market,
            breadth_ma20_pct=ms.get("breadth_ma20_pct"),
        )
        if idx_temp_line:
            b1.append(idx_temp_line)
    except Exception:
        pass

    if macro_head:
        if "🔴 매매 금지권" in overall_zone and "🟢매매 안정권" in macro_head:
            macro_disp = macro_head.replace("🟢매매 안정권", "거시 지표 안정 · 단 지수 금지권 우선")
        else:
            macro_disp = macro_head
        b1.append(f"• 거시위험: {macro_disp}")
    cr_score_val: Optional[int] = None
    try:
        from macro_crisis_radar import CRISIS_CACHE_JSON, format_crisis_radar_line

        cr_line = format_crisis_radar_line()
        if cr_line:
            b1.append(cr_line)
        if CRISIS_CACHE_JSON.exists():
            _cr_doc = json.loads(CRISIS_CACHE_JSON.read_text(encoding="utf-8"))
            if _cr_doc.get("online"):
                cr_score_val = int(_cr_doc.get("crisis_score") or 0)
    except Exception:
        pass
    if market == "KR":
        try:
            from kr_export_radar import format_export_radar_card1_line

            exp_line = format_export_radar_card1_line()
            if exp_line:
                b1.append(exp_line)
        except Exception:
            pass
    n_pos_open = len(b.get("positions") or {})
    b1.append(f"• 매수권: {len(cands)}건 | 본진 보유: {n_pos_open}종목")
    try:
        from index_channel_gate import build_market_strategy_comment

        mc_val = None
        if macro_head:
            _m_num = re.search(r"([0-9]+(?:\.[0-9]+)?)/100", macro_head)
            if _m_num:
                mc_val = float(_m_num.group(1))
        cmt_line = build_market_strategy_comment(
            market,
            breadth_ma20_pct=ms.get("breadth_ma20_pct"),
            macro_risk_score=mc_val,
            crisis_score=cr_score_val,
            n_live_buys=len(cands),
        )
        if cmt_line:
            b1.append(cmt_line)
    except Exception:
        pass
    if slot == "kr_pre":
        b1.append("• 원칙: 시가갭 +4%↑ 추격 금지 · 14:30 종가배팅·순환매 대기")
    elif slot == "kr_closebet":
        b1.append("• 원칙: 시가갭 +4%↓ · 당일 +5%↓ 미상승 종목만 선취매")

    # ---------- BLOCK 2: 수익률 최강모델 추천 TOP 3 (중복 제거 · 교집합 우선) ----------
    best_model_banner = (
        "🏆 최강모델: 한국 #1 M1+K5_OR (4.5y 불리 +323.8% · 기본 +476.6% · MDD -14.9%)"
        if market == "KR"
        else "🏆 최강모델: 미국 #1 E1 SPY파킹+S1 (4.5y 불리 +224.1% · MDD -19.7%)"
    )
    b2: List[str] = [
        f"🎯 [2/{n_tot} 매수권 & 최선호 TOP 3 · {mkt_ko}]",
        f"• {best_model_banner}",
    ]
    ops_picks, _ = _load_ops_market_snapshot(market, ops_state_path=ops_state_path)

    # Load supplementary model candidates safely (zero crash if JSON absent)
    surge_cands_raw: List[dict] = []
    if surge_json_path and surge_json_path.exists():
        try:
            _sd = json.loads(surge_json_path.read_text(encoding="utf-8"))
            surge_cands_raw = [
                x for x in ((_sd.get("markets") or {}).get(market) or {}).get("candidates") or []
                if not x.get("bad_news_block")
            ]
        except Exception:
            surge_cands_raw = []

    w_map: Dict[str, dict] = {}
    w_lines: List[str] = []
    try:
        from w_bottom_scanner import W_BOTTOM_JSON, format_w_bottom_telegram_lines, load_w_bottom_score_map

        wp = w_json_path if w_json_path is not None else W_BOTTOM_JSON
        w_map = load_w_bottom_score_map(market, json_path=wp)
        w_lines = format_w_bottom_telegram_lines(market, top_n=3, json_path=wp)
    except Exception:
        w_map, w_lines = {}, []

    # Merge & deduplicate across models -> rank by (is_live_buy, n_models_matched, priority_score)
    pool: Dict[str, dict] = {}

    def _upsert(sym: str, name: str, price: float, tag: str, base_pts: float, detail: str, is_buy: bool = False) -> None:
        if not sym:
            return
        cur = pool.get(sym)
        if cur is None:
            pool[sym] = {
                "symbol": sym,
                "name": name or sym,
                "price": float(price or 0.0),
                "tags": [tag],
                "pts": base_pts,
                "details": [detail] if detail else [],
                "is_buy": is_buy,
            }
        else:
            if tag not in cur["tags"]:
                cur["tags"].append(tag)
                cur["pts"] += base_pts * 0.6 + 25.0  # Strong cross-model consensus bonus!
            if detail and detail not in cur["details"]:
                cur["details"].append(detail)
            cur["is_buy"] = cur["is_buy"] or is_buy
            if cur["price"] <= 0 and price > 0:
                cur["price"] = float(price)

    for idx_i, c in enumerate(cands[:max_p]):
        sl_s = _fmt_price(float(c["stop_price"]), market)
        th = c.get("theme") or ""
        det = f"비중 {c['slot_weight_pct']}% · 손절 {sl_s}" + (f" · {th}" if th else "")
        _upsert(c["symbol"], c["name"], float(c["last_close"]), "본진매수", 120.0 - idx_i * 5.0, det, is_buy=True)

    for idx_i, p in enumerate(ops_picks[:5]):
        oh_v = float(p["overheat_score"]) if p.get("overheat_score") is not None else None
        oh_s = f"과열 {oh_v:.0f}점" if oh_v is not None else ""
        th = p.get("theme") or ""
        exp_b = ""
        if market == "KR":
            try:
                from kr_export_radar import get_stock_export_badge

                eb = get_stock_export_badge(p["symbol"], sector_name=th, overheat_score=oh_v)
                if eb:
                    exp_b = eb["badge"]
            except Exception:
                pass
        det = " · ".join(x for x in (th, oh_s, exp_b) if x)
        best_tag = "M1+K5_OR최선호" if market == "KR" else "E1최선호"
        _upsert(p["symbol"], p["name"], float(p["last_close"]), best_tag, 84.0 - idx_i * 4.0, det)

    for idx_i, sc in enumerate(surge_cands_raw[:5]):
        py = sc.get("profit_yoy_pct")
        earn_s = f"실적 {py:+.0f}%" if py is not None else "흑자개선"
        ts = sc.get("top_score")
        ts_s = f"꼭지 {ts:.0f}점" if ts is not None else ""
        det = " · ".join(x for x in (sc.get("sector") or "", earn_s, ts_s) if x)
        _upsert(str(sc.get("symbol") or ""), str(sc.get("name") or ""), float(sc.get("close") or 0.0), "급등초입", 74.0 - idx_i * 3.0, det)

    # Keep standalone W-bottom stocks dedicated to Card 3 (avoid duplicate rows across Card 2 & Card 3);
    # only fall back to W-bottom in Card 2 if primary models produced < 3 stocks.
    if len(pool) < 3:
        for cw in ch_watch[:3]:
            lo_s = f"{cw['lower']:,.0f}" if market == "KR" else f"${cw['lower']:,.0f}"
            up_s = f"{cw['upper']:,.0f}" if market == "KR" else f"${cw['upper']:,.0f}"
            _upsert(cw["symbol"], cw["name"], float(cw["last_close"]), "채널관찰", 55.0, f"채널 {cw.get('zone','')} ({lo_s}↔{up_s})")
    if len(pool) < 3:
        for w in watch[:3]:
            fv = "⚠️적자" if w.get("fund_verdict") == "적자주의" else (w.get("fund_verdict") or "관찰")
            _upsert(w["symbol"], w["name"], float(w["last_close"]), "관찰", 50.0, f"{fv} · 거래량 {w.get('vol_ratio', 1.0):.1f}x")
    if len(pool) < 3:
        for sym_w, wc in list(w_map.items())[:3]:
            if len(pool) >= 3:
                break
            det = f"W바닥 {wc['w_score']:.0f}점({wc['stage']})"
            _upsert(sym_w, str(wc.get("name") or sym_w), float(wc.get("close") or 0.0), "W바닥턴", 48.0, det)

    # Enrich any pooled item with W-bottom score if matched
    for sym_k, item in pool.items():
        if sym_k in w_map and "W바닥턴" not in item["tags"]:
            wc = w_map[sym_k]
            item["tags"].append("W바닥턴")
            item["pts"] += 20.0
            item["details"].append(f"W바닥 {wc['w_score']:.0f}점")

    ranked_core = sorted(pool.values(), key=lambda x: (-int(x["is_buy"]), -len(x["tags"]), -x["pts"], x["symbol"]))[:3]

    if not cands:
        b2.append("• 본진 즉시 매수권: 없음 (아래 모델 통합 핵심 TOP 3 관찰)")
    for idx_i, item in enumerate(ranked_core, start=1):
        px_s = _fmt_price(item["price"], market)
        n_t = len(item["tags"])
        tag_str = (f"🔥{n_t}관왕: " if n_t >= 2 else "") + "+".join(item["tags"][:3])
        b2.append(f"{idx_i}) {_fmt_stock_label(item['name'], item['symbol'])} {px_s} [{tag_str}]")
        if item["details"]:
            b2.append(f"   └ {' | '.join(item['details'][:2])}")

    # For 14:30 kr_closebet slot, attach concise live intraday gap/chase verdicts for core TOP 3 only
    do_live = (
        include_intraday_live
        if include_intraday_live is not None
        else (slot == "kr_closebet" and (intraday_checker is not None or ops_state_path == OPS_STATE_JSON))
    )
    if do_live:
        live_lines = _format_intraday_closebet_section(
            market=market, cands=cands, watch=watch, ops_picks=ops_picks, intraday_checker=intraday_checker
        )
        b2.extend([ln for ln in live_lines if ln.strip()][:4])

    # ---------- BLOCK 3: 급등초입 · 수급 TOP 3 (독립 카드) ----------
    eng_ko_map = {
        "E1": "압축돌파초입",
        "E2": "스프링복귀",
        "E3": "대장선점",
        "E4": "대하락바닥반전",
    }
    b3: List[str] = [f"🚀 [3/{n_tot} 급등초입 · 수급 TOP 3 · {mkt_ko}]"]
    _, theme_lines = load_market_theme_lines(market, theme_json_path=theme_json_path, top_n=3)
    if theme_lines:
        short_th = []
        for idx_t, tl in enumerate(theme_lines[:3], start=1):
            clean_t = tl.split(". ", 1)[-1].split(" · 대장")[0].strip()
            short_th.append("①②③"[idx_t - 1] + " " + clean_t)
        b3.append("• 주도테마: " + " | ".join(short_th))

    if surge_cands_raw:
        # Sort by radar_score / flow strength (vol_ratio_3d + eff_sector_score) to highlight supply-demand leaders
        surge_top3 = sorted(
            surge_cands_raw,
            key=lambda x: (
                -float(x.get("radar_score") or 0.0),
                -float(x.get("vol_ratio_3d") or 1.0),
                -float(x.get("eff_sector_score") or 0.0),
            ),
        )[:3]
        for idx_s, sc in enumerate(surge_top3, start=1):
            sym_s = str(sc.get("symbol") or "")
            nm_s = str(sc.get("name") or sym_s)
            px_s = _fmt_price(float(sc.get("close") or 0.0), market)
            eng_raw = str(sc.get("engines") or "")
            eng_lbl = "+".join(eng_ko_map.get(e.strip(), e.strip()) for e in eng_raw.split("+") if e.strip()) or "급등초입"
            vr = float(sc.get("vol_ratio_3d") or 0.0)
            flow_tag = f" · 수급 {vr:.1f}x" if vr > 0 else ""
            sec_s = str(sc.get("sector") or "")
            sec_sc = float(sc.get("eff_sector_score") or sc.get("sector_score") or 0.0)
            sec_txt = f"{sec_s}(자금 {sec_sc:.0f}점)" if sec_s else f"자금 {sec_sc:.0f}점"
            py = sc.get("profit_yoy_pct")
            earn_txt = f"실적 {float(py):+.0f}%" if py is not None else "흑자개선"
            ts = float(sc.get("top_score") or 0.0)
            n_sc = int(sc.get("news_score") or 0)
            n_lbl = str(sc.get("news_label") or "")
            news_txt = f" · 📰{n_lbl}({n_sc:+d})" if n_sc != 0 and n_lbl else (f" · 📰호재({n_sc:+d})" if n_sc > 0 else "")
            exp_txt = ""
            if market == "KR":
                try:
                    from kr_export_radar import get_stock_export_badge

                    eb = get_stock_export_badge(sym_s, sector_name=sec_s, top_score=ts)
                    if eb:
                        exp_txt = f" · {eb['badge']}"
                except Exception:
                    pass
            b3.append(f"{idx_s}) {_fmt_stock_label(nm_s, sym_s)} {px_s} [{eng_lbl}{flow_tag}]")
            b3.append(f"   └ {sec_txt} · {earn_txt} · 꼭지 {ts:.0f}점{exp_txt}{news_txt}")
    else:
        b3.append("• 흑자·실적개선 급등초입·수급 후보 없음 (상세 /surge)")

    if slot == "kr_pre" and market == "KR":
        try:
            from us_to_kr_morning_bridge import format_morning_bridge_lines

            mb_lines = format_morning_bridge_lines(compact=True)
            if mb_lines:
                b3.extend(mb_lines[:2])
        except Exception:
            pass

    # ---------- BLOCK 4: W자 쌍바닥 턴 TOP 3 (독립 카드) ----------
    b4: List[str] = [f"📐 [4/{n_tot} W자 쌍바닥 턴 TOP 3 · {mkt_ko}]"]
    if w_lines:
        b4.extend(w_lines)
    else:
        b4.append("• 조건 충족 W자 바닥턴 종목 없음 (65점 이상)")
    b4.append("💡 전체 펼쳐보기: /surge · /w · /outlook (연간유망) · /tranche (3분할) · /relay (1→2군) · /shift (비실적급부상)")

    blocks = ["\n".join(b1), "\n".join(b2), "\n".join(b3), "\n".join(b4)]

    # ---------- BLOCK 5 (POST-CLOSE ONLY: kr_close 16:00 & us_morning 07:30): 모의투자 마감 보고 ----------
    if is_close_slot:
        blocks.append(
            format_paper_close_report_card(
                state=state,
                market=market,
                block_label=f"5/{n_tot}",
                ops_state_path=ops_state_path,
                lab_dir=lab_dir,
            )
        )
    return blocks


def send_briefing_slot(
    slot: str,
    paper_state_path: Path = PAPER_STATE,
    macro_path: Optional[Path] = MACRO_JSON,
    theme_json_path: Optional[Path] = THEME_JSON,
) -> Tuple[bool, str]:
    """Send one briefing slot (`us_morning`, `kr_pre`, `kr_closebet`, `kr_close`, `us_evening`) as clean short cards."""
    try:
        token, chat_id = load_cmd_bot_config()
    except ValueError as err:
        return False, f"설정 오류: {err}"
    if not paper_state_path.exists():
        return False, "PAPER 상태 파일 없음"
    st = json.loads(paper_state_path.read_text(encoding="utf-8"))
    targets = (
        ["us_morning", "kr_close", "us_evening"]
        if slot == "all3"
        else (list(BRIEFING_SLOTS) if slot == "all5" else [slot])
    )
    sent_labels: List[str] = []
    for sl in targets:
        if sl not in SLOT_MARKET:
            return False, f"지원하지 않는 슬롯: {sl}"
        mkt = SLOT_MARKET[sl]
        blocks = format_market_brief_blocks(st, mkt, slot=sl, macro_path=macro_path, theme_json_path=theme_json_path)
        for bi, blk in enumerate(blocks, start=1):
            ok, err = send_telegram_text(token, chat_id, blk)
            if not ok:
                return False, f"{sl} 블록 {bi}/{len(blocks)} 전송 실패 ({err})"
            if bi < len(blocks):
                time.sleep(0.25)
        sent_labels.append(f"{sl}({SLOT_LABELS[sl]} · {len(blocks)}블록)")
    return True, f"전송 완료: {', '.join(sent_labels)}"


def send_buy_zone_notification(market: str = "ALL", paper_state_path: Path = PAPER_STATE) -> Tuple[bool, str]:
    """Send KR (`kr_close`) and/or US (`us_morning`) briefings separately to the configured owner chat."""
    if market == "ALL":
        ok_kr, msg_kr = send_briefing_slot("kr_close", paper_state_path=paper_state_path)
        if not ok_kr:
            return False, msg_kr
        ok_us, msg_us = send_briefing_slot("us_morning", paper_state_path=paper_state_path)
        if not ok_us:
            return False, msg_us
        return True, "KR,US 주식매매 브리핑 각각 전송 완료"
    slot = "kr_close" if market == "KR" else "us_morning"
    return send_briefing_slot(slot, paper_state_path=paper_state_path)


def handle_authorized_command(
    sender_id: Optional[int],
    chat_type: str,
    text: str,
    allowed_chat_id: int,
    tasks_file: Path = TASKS_FILE,
    paper_state_path: Path = PAPER_STATE,
    theme_json_path: Path = THEME_JSON,
    macro_path: Optional[Path] = MACRO_JSON,
) -> Optional[str]:
    """Authorize sender strictly and route safe PAPER-only briefing commands. Returns None if unauthorized."""
    if chat_type != "private" or sender_id is None or sender_id != allowed_chat_id:
        return None
    clean = (text or "").strip()
    if not clean:
        return None
    parts = clean.split(maxsplit=1)
    cmd = parts[0].split("@")[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/start", "/help"):
        return COMMANDS_HELP
    if cmd == "/kr":
        return format_slot_brief("kr_close", paper_state_path=paper_state_path, macro_path=macro_path, theme_json_path=theme_json_path)
    if cmd in ("/kr_pre", "/krpre"):
        return format_slot_brief("kr_pre", paper_state_path=paper_state_path, macro_path=macro_path, theme_json_path=theme_json_path)
    if cmd in ("/kr_cb", "/krcb", "/closebet"):
        return format_slot_brief("kr_closebet", paper_state_path=paper_state_path, macro_path=macro_path, theme_json_path=theme_json_path)
    if cmd == "/us":
        return format_slot_brief("us_morning", paper_state_path=paper_state_path, macro_path=macro_path, theme_json_path=theme_json_path)
    if cmd in ("/us_watch", "/uswatch"):
        return format_slot_brief("us_evening", paper_state_path=paper_state_path, macro_path=macro_path, theme_json_path=theme_json_path)
    if cmd == "/ops":
        from ai_ops import format_ops_telegram_summary

        return format_ops_telegram_summary()
    if cmd in ("/paper", "/report"):
        if not paper_state_path.exists():
            return "PAPER 챔피언 원장이 아직 초기화되지 않았습니다."
        st = json.loads(paper_state_path.read_text(encoding="utf-8"))
        c_kr = format_paper_close_report_card(st, "KR", block_label="한국")
        c_us = format_paper_close_report_card(st, "US", block_label="미국")
        return c_kr + "\n\n" + c_us
    if cmd == "/lab":
        from data_lab import format_data_lab_telegram_summary

        return format_data_lab_telegram_summary(compact=False)
    if cmd == "/surge":
        return format_surge_reply()
    if cmd in ("/w", "/bottom"):
        from w_bottom_scanner import format_w_bottom_reply

        return format_w_bottom_reply()
    if cmd in ("/export", "/customs"):
        from kr_export_radar import format_export_radar_reply

        return format_export_radar_reply()
    if cmd in ("/outlook", "/annual"):
        from annual_sector_outlook import LATEST_OUTLOOK_JSON, format_annual_outlook_cards, refresh_annual_outlook_snapshot

        doc = json.loads(LATEST_OUTLOOK_JSON.read_text(encoding="utf-8")) if LATEST_OUTLOOK_JSON.exists() else refresh_annual_outlook_snapshot()
        return "\n\n".join(format_annual_outlook_cards(doc))
    if cmd in ("/tranche", "/split"):
        from annual_sector_outlook import format_3tranche_telegram_reply

        return format_3tranche_telegram_reply()
    if cmd == "/relay":
        from annual_sector_outlook import format_relay_telegram_reply

        return format_relay_telegram_reply()
    if cmd in ("/shift", "/theme_shift", "/money", "/테마급부상"):
        from annual_sector_outlook import format_theme_shift_telegram_reply

        return format_theme_shift_telegram_reply()
    if cmd in ("/review", "/grade"):
        from annual_sector_outlook import OUTLOOK_DIR, format_quarterly_verification_reply, grade_quarterly_outlook

        yr = datetime.now(KST).year
        if not (OUTLOOK_DIR / f"outlook_{yr}.json").exists() and (OUTLOOK_DIR / f"outlook_{yr + 1}.json").exists():
            yr = yr + 1
        return format_quarterly_verification_reply(grade_quarterly_outlook(yr), is_year_end_final=(datetime.now(KST).month == 12))
    if cmd in ("/morning", "/bridge"):
        from us_to_kr_morning_bridge import format_morning_bridge_reply

        return format_morning_bridge_reply()
    if cmd in ("/crisis", "/blackswan"):
        from macro_crisis_radar import format_crisis_radar_reply

        return format_crisis_radar_reply()
    if cmd in ("/next", "/rotation"):
        from rotation_prelaunch import format_rotation_reply

        return format_rotation_reply()
    if cmd == "/picks":
        from pick_tracker import format_pick_tracker_telegram

        return format_pick_tracker_telegram(compact=False)
    if cmd == "/buy":
        return format_buy_zone_reply("ALL", paper_state_path)
    if cmd == "/status":
        return format_status_reply(paper_state_path)
    if cmd == "/plan":
        return format_plan_reply(paper_state_path)
    if cmd == "/theme":
        return format_theme_reply(theme_json_path)
    # Optional memo queue kept for backward compatibility
    if cmd == "/task":
        if not arg:
            return "사용법: /task 메모내용"
        tasks_file.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "at": datetime.now(KST).isoformat(timespec="seconds"),
            "status": "queued",
            "instruction": arg[:500],
        }
        with tasks_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return f"✅ 메모 접수 완료 ({entry['at']})\n내용: {entry['instruction']}"
    if cmd == "/tasks":
        if not tasks_file.exists():
            return "등록된 메모가 없습니다."
        rows = [json.loads(line) for line in tasks_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        recent = rows[-5:]
        lines = ["📝 최근 등록 메모 (최대 5건)"]
        for idx, r in enumerate(recent, start=1):
            lines.append(f"{idx}. [{r['at'][5:16]}] ({r['status']}) {r['instruction']}")
        return "\n".join(lines)

    return "지원하지 않는 명령입니다. /help 로 주식매매 브리핑 명령어를 확인하세요."


def run_test() -> int:
    try:
        token, chat_id = load_cmd_bot_config()
    except ValueError as err:
        print(f"[FAIL] 설정 오류: {err}")
        return 1

    ok_me, me, err_me = telegram_api(token, "getMe")
    if not ok_me:
        print(f"[FAIL] 봇 토큰 인증 실패 ({err_me})")
        return 2

    bot_user = me.get("username", "unknown_bot")
    print(f"[OK] 봇 토큰 검증 통과: @{bot_user}")

    now_s = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    msg = (
        f"✅ [JEV 주식매매 브리핑 봇] 연결 테스트 성공!\n"
        f"• 봇: @{bot_user}\n"
        f"• 시각: {now_s}\n"
        f"• 모드: PAPER 전용 · 본인 ID 잠금 활성\n\n"
        f"{COMMANDS_HELP}"
    )
    ok_send, err_send = send_telegram_text(token, chat_id, msg)
    if not ok_send:
        hint = ""
        if "bot can't initiate" in err_send.lower() or "chat not found" in err_send.lower() or "forbidden" in err_send.lower():
            hint = f" → 텔레그램 앱에서 @{bot_user} 을 열어 '시작(Start)' 버튼을 먼저 한 번 누른 뒤 다시 테스트해 주세요!"
        print(f"[FAIL] 테스트 메시지 전송 실패 ({err_send}){hint}")
        return 3

    print(f"[OK] 텔레그램 테스트 메시지 전송 완료! (@{bot_user} 채팅방을 확인해 주세요)")
    return 0


def run_polling() -> None:
    token, allowed_id = load_cmd_bot_config()
    ok_me, me, err_me = telegram_api(token, "getMe")
    if not ok_me:
        raise RuntimeError(f"봇 인증 실패: {err_me}")
    bot_user = me.get("username", "unknown_bot")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    offset = 0
    if OFFSET_FILE.exists():
        offset = int(json.loads(OFFSET_FILE.read_text(encoding="utf-8")).get("offset", 0))

    telegram_api(
        token,
        "setMyCommands",
        {
            "commands": [
                {"command": "kr", "description": "한국장 16:00 마감 분석 (장세·거시0~100·매수·테마)"},
                {"command": "kr_pre", "description": "한국장 08:30 1차 리서치·매매의견"},
                {"command": "kr_cb", "description": "한국장 14:30 종가배팅·순환매·내일유망주"},
                {"command": "us", "description": "미국장 마감 브리핑 (장세·거시0~100·매수·테마)"},
                {"command": "us_watch", "description": "저녁 미국장 관심종목 집중 브리핑"},
                {"command": "ops", "description": "AI 오퍼레이션 (챔피언 vs 도전자 경쟁·복기)"},
                {"command": "paper", "description": "한·미 모의투자 마감 결과 요약 카드"},
                {"command": "lab", "description": "Data-Lab v2 12계좌 1달 실시간 검증실"},
                {"command": "surge", "description": "흑자·실적개선 4대 급등초입 후보 & 꼭지점수"},
                {"command": "morning", "description": "간밤 미국장 수혜·한국 차트바닥 대장주 TOP 3"},
                {"command": "crisis", "description": "글로벌 블랙스완 위기 조기경보 레이더(0~100)"},
                {"command": "next", "description": "미상승 순환매 후발주 & 내일 급등초입 유망주"},
                {"command": "picks", "description": "추천종목 1개월 고상승률 패턴 추적·랭킹"},
                {"command": "theme", "description": "한·미 주도 테마 TOP 4 및 대장·후발주"},
                {"command": "status", "description": "한·미 장세 및 60일 OOS PAPER 계좌 현황"},
                {"command": "plan", "description": "다음 진입 예정 종목"},
                {"command": "help", "description": "명령어 및 브리핑 안내"},
            ]
        },
    )
    print(f"[RUNNING] @{bot_user} stock briefing bot polling started (PAPER ONLY, owner-locked)", flush=True)

    while True:
        ok, updates, _ = telegram_api(
            token,
            "getUpdates",
            {"offset": offset, "timeout": 10, "allowed_updates": ["message"], "limit": 20},
            timeout=18.0,
        )
        if not ok:
            time.sleep(3.0)
            continue
        for upd in updates:
            uid_upd = int(upd.get("update_id", 0))
            if uid_upd >= offset:
                offset = uid_upd + 1
                OFFSET_FILE.write_text(json.dumps({"offset": offset}), encoding="utf-8")
            msg = upd.get("message") or {}
            chat = msg.get("chat") or {}
            sender = msg.get("from") or {}
            if sender.get("is_bot"):
                continue
            sid = sender.get("id")
            if sid != chat.get("id"):
                continue
            reply = handle_authorized_command(
                sender_id=sid if isinstance(sid, int) else None,
                chat_type=str(chat.get("type") or ""),
                text=str(msg.get("text") or ""),
                allowed_chat_id=allowed_id,
            )
            if reply:
                send_telegram_text(token, allowed_id, reply)
        time.sleep(0.5)


def main() -> None:
    parser = argparse.ArgumentParser(description="Telegram Stock Trading Briefing Bot (PAPER ONLY)")
    parser.add_argument("--test", action="store_true", help="Verify token & send test message")
    parser.add_argument("--run", action="store_true", help="Run continuous command polling loop")
    parser.add_argument(
        "--preview-slot",
        choices=["us_morning", "kr_pre", "kr_closebet", "kr_close", "us_evening", "all3", "all5"],
        default="",
        help="Print briefing slot(s) locally without sending",
    )
    parser.add_argument(
        "--send-slot",
        choices=["us_morning", "kr_pre", "kr_closebet", "kr_close", "us_evening", "all3", "all5"],
        default="",
        help="Send briefing slot(s) via Telegram (KR/US strictly separated)",
    )
    parser.add_argument("--notify", choices=["KR", "US", "ALL"], default="", help="Send market closing briefing via Telegram")
    parser.add_argument("--preview", choices=["KR", "US", "ALL"], default="", help="Print market closing briefing locally")
    parser.add_argument("--ops-preview", action="store_true", help="Print Champion vs Challenger AI Ops report locally")
    parser.add_argument("--ops-notify", action="store_true", help="Send Champion vs Challenger AI Ops report via Telegram")
    args = parser.parse_args()

    if args.ops_preview:
        from ai_ops import format_ops_telegram_summary

        print(format_ops_telegram_summary())
    elif args.ops_notify:
        from ai_ops import format_ops_telegram_summary

        try:
            token, chat_id = load_cmd_bot_config()
        except ValueError as err:
            print(f"[FAIL] 설정 오류: {err}")
            raise SystemExit(1)
        ok, msg = send_telegram_text(token, chat_id, format_ops_telegram_summary())
        print(f"[{'OK' if ok else 'FAIL'}] AI Ops 리포트 전송: {msg}")
        raise SystemExit(0 if ok else 1)
    elif args.preview_slot:
        slots = (
            ["us_morning", "kr_close", "us_evening"]
            if args.preview_slot == "all3"
            else (list(BRIEFING_SLOTS) if args.preview_slot == "all5" else [args.preview_slot])
        )
        print(("\n\n" + ("=" * 32) + "\n\n").join(format_slot_brief(sl) for sl in slots))
    elif args.send_slot:
        ok, msg = send_briefing_slot(args.send_slot)
        print(f"[{'OK' if ok else 'FAIL'}] {msg}")
        raise SystemExit(0 if ok else 1)
    elif args.preview:
        print(format_buy_zone_reply(args.preview))
    elif args.notify:
        ok, msg = send_buy_zone_notification(args.notify)
        print(f"[{'OK' if ok else 'FAIL'}] {msg}")
        raise SystemExit(0 if ok else 1)
    elif args.run:
        run_polling()
    else:
        raise SystemExit(run_test())


if __name__ == "__main__":
    main()
