"""Internet-Drop-Proof Daily Catch-Up Runner for Champion PAPER Swing (PAPER ONLY).

Designed for laptops (MacBook sleep / Wi-Fi drops) AND always-on PCs / servers:
  - Uses local market timezones (`Asia/Seoul` >= 15:40 for KR, `America/New_York` >= 16:20 for US, DST-safe).
  - Checks `champion-paper/state.json` (`as_of_date`) and catches up ANY missed trading days
    chronologically (up to 14 days back) once internet returns.
  - Lockfile-protected (`O_CREAT | O_EXCL`, 30-min stale timeout) so overlapping triggers never
    duplicate ledger updates or Telegram alerts.
  - Graceful offline exit (exit code 0) when Wi-Fi is disconnected so macOS launchd / Windows
    Task Scheduler simply retries on the next wake / hourly tick.

Safety:
  - PAPER ONLY. Zero live orders, zero broker auth, zero `.env` / `app/` / `data/` mutations.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
LGB_LIB = ROOT_DIR / ".tools" / "jev-integration-libs"
if LGB_LIB.exists() and str(LGB_LIB) not in sys.path:
    sys.path.insert(0, str(LGB_LIB))

from champion_paper import CHAMP_INCOMING_DIR, CHAMP_PAPER_DIR, print_status as print_champ_status, update_champion_paper  # noqa: E402
from collect_daily_swing import collect_market_day  # noqa: E402
from telegram_cmd_bot import send_briefing_slot, send_buy_zone_notification  # noqa: E402


def _default_ai_ops_hook(paper_dir: Path, incoming_dir: Path) -> Optional[dict]:
    """Run isolated Champion vs Challenger AI Ops cycle + Data-Lab (6 books & Decision Ledger) on production paper_dir."""
    if paper_dir != CHAMP_PAPER_DIR:
        return None
    out: Dict[str, object] = {}
    try:
        from ai_ops import AI_OPS_DIR, run_ai_ops_cycle

        if (AI_OPS_DIR / "ops_state.json").exists():
            out["ai_ops"] = run_ai_ops_cycle(
                champion_dir=paper_dir, incoming_dir=incoming_dir, ops_dir=AI_OPS_DIR, auto_retrain=True
            )
    except Exception as err:
        out["ai_ops"] = {"ok": False, "error": f"{type(err).__name__}: {err}"}

    try:
        from data_lab import DATA_LAB_DIR, run_data_lab

        out["data_lab"] = run_data_lab(lab_dir=DATA_LAB_DIR, incoming_dir=incoming_dir)
    except Exception as err:
        out["data_lab"] = {"ok": False, "error": f"{type(err).__name__}: {err}"}

    try:
        from pick_tracker import PICK_TRACKER_DIR, run_pick_tracker

        out["pick_tracker"] = run_pick_tracker(tracker_dir=PICK_TRACKER_DIR, incoming_dir=incoming_dir)
    except Exception as err:
        out["pick_tracker"] = {"ok": False, "error": f"{type(err).__name__}: {err}"}

    return out or None

KST = ZoneInfo("Asia/Seoul")
ET = ZoneInfo("America/New_York")
MARKET_CLOSE_CUTOFF: Dict[str, Tuple[ZoneInfo, int, int]] = {
    "KR": (KST, 15, 40),  # 15:30 KST close + 10m settlement buffer
    "US": (ET, 16, 20),   # 16:00 ET close + 20m buffer (auto-handles US DST!)
}

# 5x Daily Briefing Schedule (KST, KR/US strictly separated, Final #1 Model Workflow):
#   1) us_morning  : Tue-Sat 07:30~11:59 KST (after US Mon-Fri close)
#   2) kr_pre      : Mon-Fri 08:30~10:30 KST (KR 1st research report before/near open, no gap chase)
#   3) kr_closebet : Mon-Fri 14:30~15:20 KST (KR 14:30 close-bet + un-surged rotation + tomorrow pre-launch!)
#   4) kr_close    : Mon-Fri 16:00~19:59 KST (after KR Mon-Fri close — collects EOD bar & updates ledgers)
#   5) us_evening  : Mon-Fri 21:30~23:45 KST (pre-market US watchlist before 22:30/23:30 KST open)
BRIEFING_SLOT_SPECS: Dict[str, dict] = {
    "us_morning": {
        "market": "US",
        "kst_weekdays": (1, 2, 3, 4, 5),  # Tue~Sat KST
        "start_hm": (7, 30),
        "end_hm": (11, 59),
        "label": "아침 미국장 마감 브리핑",
    },
    "kr_pre": {
        "market": "KR",
        "kst_weekdays": (0, 1, 2, 3, 4),  # Mon~Fri KST
        "start_hm": (8, 30),
        "end_hm": (10, 30),
        "label": "한국장 08:30 1차 리서치 보고",
    },
    "kr_closebet": {
        "market": "KR",
        "kst_weekdays": (0, 1, 2, 3, 4),  # Mon~Fri KST
        "start_hm": (14, 30),
        "end_hm": (15, 20),
        "label": "한국장 14:30 종가배팅·순환매·내일유망주",
    },
    "kr_close": {
        "market": "KR",
        "kst_weekdays": (0, 1, 2, 3, 4),  # Mon~Fri KST
        "start_hm": (16, 0),
        "end_hm": (19, 59),
        "label": "한국장 16:00 마감 분석",
    },
    "us_evening": {
        "market": "US",
        "kst_weekdays": (0, 1, 2, 3, 4),  # Mon~Fri KST
        "start_hm": (21, 30),
        "end_hm": (23, 45),
        "label": "저녁 미국장 관심종목 브리핑",
    },
}


def prev_weekday(d: date) -> date:
    cur = d
    while cur.weekday() >= 5:
        cur -= timedelta(days=1)
    return cur


def latest_expected_trade_date(market: str, now_utc: Optional[datetime] = None) -> date:
    """Return the most recent weekday whose confirmed EOD bar should already be closed."""
    tz, cut_h, cut_m = MARKET_CLOSE_CUTOFF[market]
    now_local = (now_utc or datetime.now(tz)).astimezone(tz)
    d = now_local.date()
    if d.weekday() >= 5:
        return prev_weekday(d)
    if (now_local.hour, now_local.minute) >= (cut_h, cut_m):
        return d
    return prev_weekday(d - timedelta(days=1))


def compute_missing_weekdays(
    as_of_date_str: str,
    latest_expected: date,
    max_lookback_days: int = 14,
) -> List[str]:
    """Return chronologically ordered missing weekdays strictly after `as_of_date_str` up to `latest_expected`."""
    as_of = date.fromisoformat(as_of_date_str)
    if latest_expected <= as_of:
        return []
    start = max(as_of + timedelta(days=1), latest_expected - timedelta(days=max_lookback_days))
    out: List[str] = []
    cur = start
    while cur <= latest_expected:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def check_internet(host: str = "query1.finance.yahoo.com", timeout: float = 5.0) -> bool:
    """Fast read-only HTTPS reachability check (no credentials)."""
    conn = None
    try:
        conn = http.client.HTTPSConnection(host, timeout=timeout)
        conn.request("HEAD", "/v8/finance/chart/SPY?range=1d&interval=1d", headers={"User-Agent": "Mozilla/5.0"})
        resp = conn.getresponse()
        resp.read(128)
        return resp.status in (200, 301, 302, 400, 404, 429)
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


class CatchupLock:
    """Atomic file lock with stale-lock auto-recovery (30 min)."""

    def __init__(self, lock_path: Path, stale_seconds: int = 1800) -> None:
        self.lock_path = lock_path
        self.stale_seconds = stale_seconds
        self.acquired = False

    def __enter__(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps({"pid": os.getpid(), "ts": time.time()}))
                self.acquired = True
                return True
            except FileExistsError:
                try:
                    age = time.time() - self.lock_path.stat().st_mtime
                    if age > self.stale_seconds:
                        self.lock_path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                return False
        return False

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.acquired:
            self.lock_path.unlink(missing_ok=True)


def _load_catchup_meta(meta_path: Path) -> dict:
    if meta_path.exists():
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("skipped_holidays", {})
                data.setdefault("notified", {})
                data.setdefault("sent_slots", {})
                data.setdefault("last_run_kst", "")
                return data
        except Exception:
            pass
    return {"skipped_holidays": {}, "notified": {}, "sent_slots": {}, "last_run_kst": ""}


def _save_catchup_meta(meta_path: Path, meta: dict) -> None:
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = meta_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(meta_path)


def _default_context_refresher(paper_dir: Path, incoming_dir: Path) -> Optional[dict]:
    """Refresh macro/WTI oil & latest theme snapshots strictly for real production catchups."""
    try:
        if paper_dir.resolve() != CHAMP_PAPER_DIR.resolve():
            return None
        from refresh_daily_context import refresh_all_daily_context

        return refresh_all_daily_context(incoming_dir=incoming_dir)
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


def run_catchup(
    markets: List[str],
    paper_dir: Path = CHAMP_PAPER_DIR,
    incoming_dir: Path = CHAMP_INCOMING_DIR,
    now_utc: Optional[datetime] = None,
    notify: bool = True,
    dry_run: bool = False,
    online_check: Callable[[], bool] = check_internet,
    collector: Callable[..., dict] = collect_market_day,
    updater: Callable[..., dict] = update_champion_paper,
    notifier: Callable[[str], Tuple[bool, str]] = send_buy_zone_notification,
    ai_ops_hook: Callable[[Path, Path], Optional[dict]] = _default_ai_ops_hook,
    context_refresher: Callable[[Path, Path], Optional[dict]] = _default_context_refresher,
) -> dict:
    """Execute idempotent chronological catch-up for all missed KR/US trading days."""
    state_path = paper_dir / "state.json"
    if not state_path.exists():
        return {"ok": False, "status": "uninitialized", "message": f"state.json 없음: {state_path}"}

    lock_path = paper_dir / ".catchup.lock"
    meta_path = paper_dir / "catchup_meta.json"
    with CatchupLock(lock_path) as got_lock:
        if not got_lock:
            return {"ok": True, "status": "locked", "message": "이미 다른 catch-up 프로세스가 실행 중입니다."}

        st = json.loads(state_path.read_text(encoding="utf-8"))
        meta = _load_catchup_meta(meta_path)
        now_dt = now_utc or datetime.now(KST)
        pending_by_mkt: Dict[str, List[str]] = {}

        for m in markets:
            as_of = str((st.get("market_status") or {}).get(m, {}).get("as_of_date") or "")
            if not as_of:
                continue
            exp = latest_expected_trade_date(m, now_dt)
            missing = compute_missing_weekdays(as_of, exp)
            # Filter out dates already confirmed as holiday (checked >= 3h after close or past date)
            filtered: List[str] = []
            skips = meta.get("skipped_holidays", {}).get(m, {})
            for d_str in missing:
                if d_str in skips:
                    continue
                filtered.append(d_str)
            if filtered:
                pending_by_mkt[m] = filtered

        if not pending_by_mkt:
            return {
                "ok": True,
                "status": "up_to_date",
                "message": "모든 시장이 최신 확정 거래일까지 반영되어 있습니다.",
                "updated": {},
            }

        if dry_run:
            return {
                "ok": True,
                "status": "dry_run",
                "message": f"수집 예정 거래일: {pending_by_mkt}",
                "pending": pending_by_mkt,
            }

        if not online_check():
            return {
                "ok": True,
                "status": "offline",
                "message": "인터넷 미연결(오프라인) — 다음 주기·재연결 시 자동 재시도합니다.",
                "pending": pending_by_mkt,
            }

        collected: Dict[str, List[str]] = {}
        holiday_marked: Dict[str, List[str]] = {}
        for m, dates in pending_by_mkt.items():
            tz, cut_h, cut_m = MARKET_CLOSE_CUTOFF[m]
            now_local = now_dt.astimezone(tz)
            for d_str in dates:
                inc_file = incoming_dir / m / f"{d_str}.json"
                if inc_file.exists():
                    collected.setdefault(m, []).append(d_str)
                    continue
                res = collector(m, d_str, incoming_dir=incoming_dir, dry_run=False, universe="champion")
                if res.get("ok"):
                    collected.setdefault(m, []).append(d_str)
                else:
                    # Mark as holiday only if strictly past date OR >= 3 hours after market close
                    d_obj = date.fromisoformat(d_str)
                    past_confirm = (d_obj < now_local.date()) or (
                        d_obj == now_local.date() and (now_local.hour * 60 + now_local.minute) >= (cut_h * 60 + cut_m + 180)
                    )
                    if past_confirm and "미수신" in str(res.get("message") or ""):
                        meta.setdefault("skipped_holidays", {}).setdefault(m, {})[d_str] = str(res.get("message"))
                        holiday_marked.setdefault(m, []).append(d_str)

        notified: Dict[str, str] = {}
        ai_ops_res: Optional[dict] = None
        ctx_res: Optional[dict] = None
        if collected:
            updater(paper_dir=paper_dir)
            ctx_res = context_refresher(paper_dir, incoming_dir)
            ai_ops_res = ai_ops_hook(paper_dir, incoming_dir)
            if notify:
                for m, d_list in collected.items():
                    last_d = d_list[-1]
                    if meta.get("notified", {}).get(m) != last_d:
                        ok_t, msg_t = notifier(m)
                        notified[m] = f"ok={ok_t} ({msg_t})"
                        if ok_t:
                            meta.setdefault("notified", {})[m] = last_d

        meta["last_run_kst"] = now_dt.astimezone(KST).isoformat(timespec="seconds")
        _save_catchup_meta(meta_path, meta)
        return {
            "ok": True,
            "status": "updated" if collected else "no_new_bars",
            "collected": collected,
            "holiday_marked": holiday_marked,
            "notified": notified,
            "ai_ops": ai_ops_res,
            "message": (
                f"자동 보완 완료: {collected}" if collected else f"신규 확정봉 없음 (휴장/미개장): {pending_by_mkt}"
            ),
        }


def due_briefing_slots(
    now_utc: Optional[datetime] = None,
    sent_slots: Optional[Dict[str, str]] = None,
) -> List[str]:
    """Return briefing slot names whose KST delivery window is active and not yet sent today."""
    now_kst = (now_utc or datetime.now(KST)).astimezone(KST)
    today_s = now_kst.date().isoformat()
    wd = now_kst.weekday()
    hm = (now_kst.hour, now_kst.minute)
    sent = sent_slots or {}
    due: List[str] = []
    for slot in ("us_morning", "kr_pre", "kr_closebet", "kr_close", "us_evening"):
        spec = BRIEFING_SLOT_SPECS[slot]
        if wd not in spec["kst_weekdays"]:
            continue
        if not (spec["start_hm"] <= hm <= spec["end_hm"]):
            continue
        if sent.get(slot) == today_s:
            continue
        due.append(slot)
    return due


def run_briefing_slot(
    slot: str,
    paper_dir: Path = CHAMP_PAPER_DIR,
    incoming_dir: Path = CHAMP_INCOMING_DIR,
    now_utc: Optional[datetime] = None,
    force: bool = False,
    dry_run: bool = False,
    online_check: Callable[[], bool] = check_internet,
    collector: Callable[..., dict] = collect_market_day,
    updater: Callable[..., dict] = update_champion_paper,
    slot_notifier: Optional[Callable[..., Tuple[bool, str]]] = None,
    ai_ops_hook: Callable[[Path, Path], Optional[dict]] = _default_ai_ops_hook,
    context_refresher: Callable[[Path, Path], Optional[dict]] = _default_context_refresher,
) -> dict:
    """Catch up the target market if needed and send one KR/US-separated briefing slot once per KST day."""
    if slot not in BRIEFING_SLOT_SPECS:
        return {"ok": False, "status": "invalid_slot", "message": f"지원하지 않는 슬롯: {slot}"}

    state_path = paper_dir / "state.json"
    if not state_path.exists():
        return {"ok": False, "status": "uninitialized", "message": f"state.json 없음: {state_path}"}

    spec = BRIEFING_SLOT_SPECS[slot]
    market = spec["market"]
    lock_path = paper_dir / ".catchup.lock"
    meta_path = paper_dir / "catchup_meta.json"
    send_fn = slot_notifier or send_briefing_slot

    with CatchupLock(lock_path) as got_lock:
        if not got_lock:
            return {"ok": True, "status": "locked", "message": "이미 다른 브리핑/수집 프로세스가 실행 중입니다."}

        now_dt = (now_utc or datetime.now(KST)).astimezone(KST)
        today_kst = now_dt.date().isoformat()
        meta = _load_catchup_meta(meta_path)
        if not force and meta.get("sent_slots", {}).get(slot) == today_kst:
            return {
                "ok": True,
                "status": "already_sent",
                "slot": slot,
                "market": market,
                "message": f"{slot} ({spec['label']}) 은 오늘({today_kst}) 이미 발송되었습니다.",
            }

        st = json.loads(state_path.read_text(encoding="utf-8"))
        as_of = str((st.get("market_status") or {}).get(market, {}).get("as_of_date") or "")
        pending_dates: List[str] = []
        if as_of:
            exp = latest_expected_trade_date(market, now_dt)
            skips = meta.get("skipped_holidays", {}).get(market, {})
            pending_dates = [d for d in compute_missing_weekdays(as_of, exp) if d not in skips]

        if dry_run:
            return {
                "ok": True,
                "status": "dry_run",
                "slot": slot,
                "market": market,
                "pending_dates": pending_dates,
                "message": f"[DRY-RUN] {slot}({spec['label']}) 발송 예정 (수집 대상 {market}: {pending_dates})",
            }

        if not online_check():
            return {
                "ok": True,
                "status": "offline",
                "slot": slot,
                "market": market,
                "message": "인터넷 미연결(오프라인) — 재연결 시 자동 보완 발송합니다.",
            }

        collected: List[str] = []
        holiday_marked: List[str] = []
        if pending_dates:
            tz, cut_h, cut_m = MARKET_CLOSE_CUTOFF[market]
            now_local = now_dt.astimezone(tz)
            for d_str in pending_dates:
                inc_file = incoming_dir / market / f"{d_str}.json"
                if inc_file.exists():
                    collected.append(d_str)
                    continue
                res = collector(market, d_str, incoming_dir=incoming_dir, dry_run=False, universe="champion")
                if res.get("ok"):
                    collected.append(d_str)
                else:
                    d_obj = date.fromisoformat(d_str)
                    past_confirm = (d_obj < now_local.date()) or (
                        d_obj == now_local.date()
                        and (now_local.hour * 60 + now_local.minute) >= (cut_h * 60 + cut_m + 180)
                    )
                    if past_confirm and "미수신" in str(res.get("message") or ""):
                        meta.setdefault("skipped_holidays", {}).setdefault(market, {})[d_str] = str(res.get("message"))
                        holiday_marked.append(d_str)
            if collected:
                updater(paper_dir=paper_dir)
                context_refresher(paper_dir, incoming_dir)
                ai_ops_hook(paper_dir, incoming_dir)
            elif meta.get("context_refreshed_date") != today_kst:
                ctx_r = context_refresher(paper_dir, incoming_dir)
                if ctx_r and ctx_r.get("ok"):
                    meta["context_refreshed_date"] = today_kst
        elif meta.get("context_refreshed_date") != today_kst:
            ctx_r = context_refresher(paper_dir, incoming_dir)
            if ctx_r and ctx_r.get("ok"):
                meta["context_refreshed_date"] = today_kst

        # At 08:30 KST (`kr_pre`), refresh US overnight -> KR chart-bottom Top 3 leader bridge!
        if slot == "kr_pre" and paper_dir.resolve() == CHAMP_PAPER_DIR.resolve():
            try:
                from us_to_kr_morning_bridge import refresh_us_to_kr_morning_bridge

                refresh_us_to_kr_morning_bridge(incoming_dir=incoming_dir, with_live_news=True)
            except Exception:
                pass

        # At 14:30 KST (`kr_closebet`), run fresh live intraday anti-chase rotation & tomorrow pre-launch scan!
        if slot == "kr_closebet" and paper_dir.resolve() == CHAMP_PAPER_DIR.resolve():
            try:
                from rotation_prelaunch import refresh_rotation_prelaunch

                refresh_rotation_prelaunch(markets=("KR",), check_live=True, incoming_dir=incoming_dir)
            except Exception:
                pass

        ok_t, msg_t = send_fn(slot, paper_state_path=state_path)
        meta["last_run_kst"] = now_dt.isoformat(timespec="seconds")
        if ok_t:
            meta.setdefault("sent_slots", {})[slot] = today_kst
            if collected and slot in ("kr_close", "us_morning"):
                meta.setdefault("notified", {})[market] = collected[-1]
        _save_catchup_meta(meta_path, meta)
        return {
            "ok": ok_t,
            "status": "sent" if ok_t else "notify_failed",
            "slot": slot,
            "market": market,
            "collected": collected,
            "holiday_marked": holiday_marked,
            "telegram": msg_t,
            "message": f"{slot}({spec['label']}): {'발송 완료' if ok_t else '발송 실패'} — {msg_t}",
        }


def run_auto_briefing(
    paper_dir: Path = CHAMP_PAPER_DIR,
    incoming_dir: Path = CHAMP_INCOMING_DIR,
    now_utc: Optional[datetime] = None,
    dry_run: bool = False,
    online_check: Callable[[], bool] = check_internet,
    collector: Callable[..., dict] = collect_market_day,
    updater: Callable[..., dict] = update_champion_paper,
    slot_notifier: Optional[Callable[..., Tuple[bool, str]]] = None,
    ai_ops_hook: Callable[[Path, Path], Optional[dict]] = _default_ai_ops_hook,
) -> dict:
    """Check current KST window and dispatch any due unsent slot among the 3 daily briefings."""
    meta_path = paper_dir / "catchup_meta.json"
    meta = _load_catchup_meta(meta_path)
    due = due_briefing_slots(now_utc=now_utc, sent_slots=meta.get("sent_slots"))
    if not due:
        return {
            "ok": True,
            "status": "idle",
            "due": [],
            "results": [],
            "message": "현재 시각에 발송할 미전송 브리핑 슬롯이 없습니다.",
        }
    results = []
    all_ok = True
    for sl in due:
        r = run_briefing_slot(
            sl,
            paper_dir=paper_dir,
            incoming_dir=incoming_dir,
            now_utc=now_utc,
            force=False,
            dry_run=dry_run,
            online_check=online_check,
            collector=collector,
            updater=updater,
            slot_notifier=slot_notifier,
        )
        results.append(r)
        if not r.get("ok"):
            all_ok = False
    return {
        "ok": all_ok,
        "status": "dispatched",
        "due": due,
        "results": results,
        "message": "; ".join(r.get("message", "") for r in results),
    }


def build_launchd_plist(root_dir: Path, python_bin: Path, interval_sec: int = 1800) -> str:
    """Generate a macOS LaunchAgent plist that runs 3x daily auto-briefing + catch-up every 30 min."""
    log_dir = root_dir / ".ai-observer" / "studies" / "jev-swing" / "champion-paper"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.jev.swing.paper.catchup</string>
  <key>ProgramArguments</key>
  <array>
    <string>{python_bin}</string>
    <string>-B</string>
    <string>{root_dir / "scripts" / "jev_swing" / "run_daily_catchup.py"}</string>
    <string>--slot</string>
    <string>auto</string>
  </array>
  <key>WorkingDirectory</key>
  <string>{root_dir}</string>
  <key>RunAtLoad</key>
  <true/>
  <key>StartInterval</key>
  <integer>{interval_sec}</integer>
  <key>StandardOutPath</key>
  <string>{log_dir / "catchup.stdout.log"}</string>
  <key>StandardErrorPath</key>
  <string>{log_dir / "catchup.stderr.log"}</string>
</dict>
</plist>
"""


def build_windows_briefing_tasks(root_dir: Path) -> List[str]:
    """Return Windows Task Scheduler commands for 5x daily KST briefings + 30-min wake catch-up."""
    py = root_dir / ".venv" / "Scripts" / "python.exe"
    script = root_dir / "scripts" / "jev_swing" / "run_daily_catchup.py"
    return [
        # 1) 아침 07:30 KST (화~토): 미국장 마감 브리핑
        f'schtasks /Create /TN "JEV_Brief_US_Morning" /SC WEEKLY /D TUE,WED,THU,FRI,SAT /ST 07:30 '
        f'/TR "{py} -B {script} --slot us_morning" /F',
        # 2) 오전 08:30 KST (월~금): 한국장 1차 리서치 보고 (아침 추격 금지)
        f'schtasks /Create /TN "JEV_Brief_KR_Pre" /SC WEEKLY /D MON,TUE,WED,THU,FRI /ST 08:30 '
        f'/TR "{py} -B {script} --slot kr_pre" /F',
        # 3) 오후 14:30 KST (월~금): 한국장 종가배팅·미상승 순환매·내일 급등초입 유망주
        f'schtasks /Create /TN "JEV_Brief_KR_CloseBet" /SC WEEKLY /D MON,TUE,WED,THU,FRI /ST 14:30 '
        f'/TR "{py} -B {script} --slot kr_closebet" /F',
        # 4) 오후 16:00 KST (월~금): 한국장 마감 분석 (일봉 수집 + 가상매매·AI Ops 갱신)
        f'schtasks /Create /TN "JEV_Brief_KR_Close" /SC WEEKLY /D MON,TUE,WED,THU,FRI /ST 16:00 '
        f'/TR "{py} -B {script} --slot kr_close" /F',
        # 5) 저녁 21:30 KST (월~금): 저녁 미국장 관심종목 브리핑
        f'schtasks /Create /TN "JEV_Brief_US_Evening" /SC WEEKLY /D MON,TUE,WED,THU,FRI /ST 21:30 '
        f'/TR "{py} -B {script} --slot us_evening" /F',
        # 6) 30분 주기 보완: PC 절전·와이파이 끊김 복귀 시 놓친 슬롯만 중복 없이 자동 보완 발송
        f'schtasks /Create /TN "JEV_Brief_Auto_Catchup" /SC MINUTE /MO 30 '
        f'/TR "{py} -B {script} --slot auto" /F',
    ]


def build_windows_task_cmd(root_dir: Path) -> str:
    """Return a ready-to-run PowerShell / schtasks snippet for 3x daily briefings + auto catch-up."""
    return "\n".join(build_windows_briefing_tasks(root_dir))


def main() -> None:
    parser = argparse.ArgumentParser(description="Internet-drop-proof daily PAPER catch-up & 3x briefing runner (PAPER ONLY)")
    parser.add_argument("--market", choices=["KR", "US", "ALL"], default="ALL")
    parser.add_argument(
        "--slot",
        choices=["us_morning", "kr_pre", "kr_closebet", "kr_close", "us_evening", "auto"],
        default="",
        help="Run 5x daily KR/US separated briefing slot (or `auto` to check active KST window)",
    )
    parser.add_argument("--force", action="store_true", help="Force resend even if slot was already sent today")
    parser.add_argument("--notify", action="store_true", help="Send Telegram briefing when a new trade day is processed")
    parser.add_argument("--dry-run", action="store_true", help="Show missing trading days / due slot without fetching or sending")
    parser.add_argument("--print-launchd", action="store_true", help="Print macOS LaunchAgent plist template")
    parser.add_argument("--print-windows-task", action="store_true", help="Print Windows Task Scheduler commands (3x daily + catch-up)")
    args = parser.parse_args()

    if args.print_launchd:
        print(build_launchd_plist(ROOT_DIR, Path(sys.executable)))
        return
    if args.print_windows_task:
        print(build_windows_task_cmd(ROOT_DIR))
        return

    if args.slot == "auto":
        res = run_auto_briefing(dry_run=args.dry_run)
        print(f"[BRIEFING-AUTO status={res['status']}] {res['message']}")
        raise SystemExit(0 if res.get("ok") else 1)
    if args.slot:
        res = run_briefing_slot(args.slot, force=args.force, dry_run=args.dry_run)
        print(f"[BRIEFING-{args.slot} status={res['status']}] {res['message']}")
        raise SystemExit(0 if res.get("ok") else 1)

    mkts = ["KR", "US"] if args.market == "ALL" else [args.market]
    res = run_catchup(mkts, notify=args.notify, dry_run=args.dry_run)
    print(f"[CATCHUP status={res['status']}] {res['message']}")
    if res.get("notified"):
        print(f"  Telegram: {res['notified']}")
    if res.get("status") == "updated":
        print_champ_status(paper_dir=CHAMP_PAPER_DIR)


if __name__ == "__main__":
    main()
