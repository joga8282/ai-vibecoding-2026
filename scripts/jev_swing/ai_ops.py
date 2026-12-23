"""Champion vs Challenger AI Operations Engine (PAPER ONLY · Strict Isolation · Human-Approved Promotion).

Architecture:
  - Champion (read-only): `.ai-observer/studies/jev-swing/champion-paper/`
    Frozen 2026-12-18 models and 4 finalized books run untouched for clean 60-day OOS validation.
  - AI Ops (isolated): `.ai-observer/studies/jev-swing/ai-ops/`
    1. Performance Review & Failure Attribution: analyzes closed trades by exit reason, win rate,
       drawdown, Sharpe, and profit factor (honestly reports insufficient sample when trades < 5).
    2. Challenger Shadow Books (4 isolated books competing head-to-head on identical daily bars):
       - CHAL_KR_V2_FUND    (vs KR_M2): Stable Regime v2 + Profitable Fundamental Filter + Retrained AI
       - CHAL_KR_WIDE_TRAIL (vs KR_M2): Stable Regime v2 + Profitable Filter + Extended Trail (POL_RUN_3)
       - CHAL_US_V2_GARP    (vs US_M2): Stable Regime v2 (BEAR=0%) + Profitable Filter + Retrained AI
       - CHAL_US_WIDE_TRAIL (vs US_M2): Stable Regime v2 + Profitable Filter + Extended Trail (POL_RUN_3)
    3. Periodic Causal Retraining (every 20 new trading days per market):
       Trains fresh 10d+20d LightGBM ensembles with strict 23-day purge gap on bars <= as_of_date.
       Applies ONLY to Challenger books on strictly subsequent dates (> as_of_date).
    4. Objective Promotion Gate (Proposal ONLY — NEVER auto-overwrites Champion):
       Requires >= 20 overlapping OOS days, >= 5 closed trades, >= +1.0%p return edge,
       Sharpe >= Champion Sharpe, and MDD not worse by > 2.0%p.

Safety boundaries:
  - PAPER ONLY. Zero live broker / order / account access.
  - Strictly READ-ONLY on `champion-paper/`, `app/`, `data/`, `.env`.
  - Never auto-promotes or overwrites Champion models or policies.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
LGB_LIB = ROOT_DIR / ".tools" / "jev-integration-libs"
if LGB_LIB.exists() and str(LGB_LIB) not in sys.path:
    sys.path.insert(0, str(LGB_LIB))

import lightgbm as lgb  # noqa: E402

from champion_paper import (  # noqa: E402
    CHAMP_INCOMING_DIR,
    CHAMP_PAPER_DIR,
    _load_expanded_panel,
    _load_theme_lookup,
)
from champion_study import POL_CONC_3, POL_RUN_3  # noqa: E402
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import (  # noqa: E402
    FEATURE_NAMES,
    _cross_sectional_rank,
    _rolling_max,
    _rolling_mean,
    _rolling_min,
    build_features,
    build_forward_net_returns,
)
from paper_swing import (  # noqa: E402
    _init_book_state,
    _load_incoming_updates,
    append_daily_bars_to_panel,
    step_book_one_day,
)
from regime import REGIME_KR_LABELS, classify_four_state_regime, describe_regime_at  # noqa: E402
from regime_switch_study import classify_stable_regime_v2  # noqa: E402
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard, build_forward_excess_returns  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
AI_OPS_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "ai-ops"
AI_OPS_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-ai-ops"
RETRAIN_INTERVAL_DAYS = 20

PROMOTION_GATES = {
    "min_oos_days": 20,
    "min_closed_trades": 5,
    "min_ret_edge_pct": 1.0,
    "min_sharpe_edge": 0.0,
    "max_mdd_worsening_pct": 2.0,
}

CHALLENGER_SPECS: Dict[str, dict] = {
    "CHAL_KR_V2_FUND": {
        "market": "KR",
        "kind": "swing",
        "champion_book": "KR_M2_챔피언_바닥V2_집중3슬롯",
        "style_tag": "국내 #1 M1 흑자 종가배팅 (과열<75·거시75·갭<=4%/추격<=5% · 3슬롯)",
        "policy": asdict(POL_CONC_3),
        "initial_cash": 30_000_000.0,
        "use_regime_v2": True,
        "filter_profitable": True,
        "overheat_block": 75.0,
        "macro_mode": "balanced75",
        "execution_mode": "close_bet",
        "max_open_gap_pct": 0.04,
        "max_close_chase_pct": 0.05,
        "cash_buffer_pct": 0.0,
    },
    "CHAL_KR_WIDE_TRAIL": {
        "market": "KR",
        "kind": "swing",
        "champion_book": "KR_M2_챔피언_바닥V2_집중3슬롯",
        "style_tag": "국내 보수 C4 (M2 과열<70·거시4단계·갭<=3%/추격<=4% + 안전현금 50%)",
        "policy": asdict(POL_CONC_3),
        "initial_cash": 30_000_000.0,
        "use_regime_v2": True,
        "filter_profitable": True,
        "overheat_block": 70.0,
        "macro_mode": "tiered65",
        "execution_mode": "close_bet",
        "max_open_gap_pct": 0.03,
        "max_close_chase_pct": 0.04,
        "cash_buffer_pct": 0.50,
    },
    "CHAL_US_V2_GARP": {
        "market": "US",
        "kind": "swing",
        "champion_book": "US_M2_챔피언_RS돌파_집중3슬롯",
        "style_tag": "미국 스윙 #1 M2 보수형 (과열<70·거시4단계·갭<=3%/추격<=4%·BEAR차단)",
        "policy": asdict(POL_CONC_3),
        "initial_cash": 20_000.0,
        "use_regime_v2": True,
        "filter_profitable": True,
        "overheat_block": 70.0,
        "macro_mode": "tiered65",
        "execution_mode": "close_bet",
        "max_open_gap_pct": 0.03,
        "max_close_chase_pct": 0.04,
        "cash_buffer_pct": 0.0,
    },
    "CHAL_US_WIDE_TRAIL": {
        "market": "US",
        "kind": "swing",
        "champion_book": "US_M2_챔피언_RS돌파_집중3슬롯",
        "style_tag": "미국 균형 #1 E1 (유휴현금 SPY파킹 + S1 와이드저격 · SL8%/Tr15%/90일 · 4.5y +224.1%)",
        "idle_cash_park_symbol": "SPY",
        "policy": {
            "name": "e1_s1_sl8_tr15_act12_h90",
            "stop_loss_pct": 0.08,
            "trailing_stop_pct": 0.15,
            "trailing_activate_pct": 0.12,
            "exit_below_ma20_after_days": None,
            "max_hold_days": 90,
            "max_positions": 3,
        },
        "initial_cash": 20_000.0,
        "use_regime_v2": True,
        "filter_profitable": True,
        "overheat_block": 75.0,
        "macro_mode": "balanced75",
        "execution_mode": "close_bet",
        "max_open_gap_pct": 0.04,
        "max_close_chase_pct": 0.05,
        "cash_buffer_pct": 0.0,
    },
}


def step_challenger_book_one_day(
    book: dict,
    trade_date: str,
    bars_today: Dict[str, dict],
    next_day_candidates: List[dict],
    entry_size_mult: float = 1.0,
    spec: Optional[dict] = None,
    overheat_today: Optional[Dict[str, float]] = None,
) -> dict:
    """Advance one Challenger book by one confirmed day with close-bet + gap/chase cap + cash buffer.

    Zero-lookahead guarantees:
      - Scheduled exits execute at day `t` OPEN.
      - Close-bet entries validate day `t` gap (`open/prev_close - 1 <= max_open_gap_pct`),
        surge (`close/prev_close - 1 <= max_close_chase_pct`), and `overheat_today < overheat_block`,
        fill at day `t` CLOSE + slippage, and NEVER trigger same-day earlier-low stop-outs.
      - `cash_buffer_pct` (e.g. 0.50 for C4) permanently reserves that fraction of equity in cash.
    """
    if book.get("last_processed_date", "") >= trade_date:
        return book

    cfg_spec = spec or CHALLENGER_SPECS.get(book.get("book_name", ""), {})
    exec_mode = str(cfg_spec.get("execution_mode") or "open")
    if exec_mode != "close_bet":
        return step_book_one_day(book, trade_date, bars_today, next_day_candidates, entry_size_mult=entry_size_mult)

    market = book["market"]
    cfg = MARKET_CONFIG[market]
    buy_fee, sell_fee, sell_tax, slip = cfg["buy_fee"], cfg["sell_fee"], cfg["sell_tax"], cfg["slippage"]
    pol = book["satellite_policy"] if book["kind"] == "core_satellite" else book["policy"]
    max_gap = cfg_spec.get("max_open_gap_pct")
    max_chase = cfg_spec.get("max_close_chase_pct")
    oh_block = cfg_spec.get("overheat_block")
    cash_buf = float(cfg_spec.get("cash_buffer_pct") or 0.0)
    invest_cap = max(0.0, 1.0 - cash_buf)

    def _tradable(sym: str) -> bool:
        b = bars_today.get(sym)
        return (
            b is not None
            and np.isfinite(b.get("open", np.nan))
            and np.isfinite(b.get("close", np.nan))
            and float(b["open"]) > 0.0
            and float(b["close"]) > 0.0
            and float(b.get("volume", 0.0)) > 0.0
        )

    def _close_pos(sym: str, raw_exit: float, reason: str) -> None:
        pos = book["positions"].pop(sym)
        fill_x = raw_exit * (1.0 - slip)
        gross_out = pos["shares"] * fill_x
        s_fee = gross_out * sell_fee
        s_tax = gross_out * sell_tax
        net_out = gross_out - s_fee - s_tax
        book["cash"] = float(book["cash"] + net_out)
        gross_pnl = (raw_exit - pos["entry_price"]) * pos["shares"]
        costs = pos["entry_cost_paid"] + pos["shares"] * (raw_exit - fill_x) + s_fee + s_tax
        net_pnl = net_out - pos["entry_notional"]
        book["closed_trades"].append({
            "book": book["book_name"],
            "market": market,
            "symbol": sym,
            "name": pos.get("name", sym),
            "entry_date": pos["entry_date"],
            "exit_date": trade_date,
            "entry_price": round(pos["entry_price"], 4),
            "exit_price": round(raw_exit, 4),
            "shares": pos["shares"],
            "hold_days": pos["hold_days"],
            "gross_pnl": round(gross_pnl, 2),
            "costs": round(costs, 2),
            "net_pnl": round(net_pnl, 2),
            "net_ret_pct": round((net_pnl / pos["entry_notional"]) * 100.0, 2) if pos["entry_notional"] > 0 else 0.0,
            "exit_reason": reason,
        })

    # 0. Core ETF initialization on first day (e.g. SPY 50% for M6)
    if book["kind"] == "core_satellite" and book.get("core_pending_init"):
        csym = book["core_symbol"]
        if _tradable(csym):
            raw_o = float(bars_today[csym]["open"])
            fill_o = raw_o * (1.0 + slip)
            unit = fill_o * (1.0 + buy_fee)
            c_shares = int(math.floor((book["cash"] * float(book["core_weight"])) / unit))
            if c_shares > 0:
                debit = c_shares * fill_o * (1.0 + buy_fee)
                book["cash"] = float(book["cash"] - debit)
                book["core_shares"] = c_shares
                book["core_entry_price"] = raw_o
                book["core_pending_init"] = False

    # 1. Execute scheduled next-open sells
    for sym in list(book["pending_sells"].keys()):
        if sym in book["positions"] and _tradable(sym):
            reason = book["pending_sells"].pop(sym)
            _close_pos(sym, float(bars_today[sym]["open"]), reason)

    # 2. Check existing positions (prior to close-bet entries) for intraday SL / Trailing / EOD rules
    for sym in list(book["positions"].keys()):
        pos = book["positions"][sym]
        if not _tradable(sym):
            continue
        b = bars_today[sym]
        o, h, l, c = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"])
        pos["hold_days"] += 1

        fixed_sl = pos["entry_price"] * (1.0 - float(pol["stop_loss_pct"]))
        trail_sl = (
            pos["peak_price"] * (1.0 - float(pol["trailing_stop_pct"]))
            if (pol.get("trailing_stop_pct") and pos["trailing_active"])
            else -1.0
        )
        eff_sl = max(fixed_sl, trail_sl)
        if o <= eff_sl:
            _close_pos(sym, o, "trailing_stop_gap" if trail_sl >= fixed_sl and trail_sl > 0 else "stop_loss_gap")
            continue
        if l <= eff_sl:
            _close_pos(sym, eff_sl, "trailing_stop" if trail_sl >= fixed_sl and trail_sl > 0 else "stop_loss")
            continue

        if h > pos["peak_price"]:
            pos["peak_price"] = h
        if not pos["trailing_active"] and pos["peak_price"] >= pos["entry_price"] * (1.0 + float(pol["trailing_activate_pct"])):
            pos["trailing_active"] = True

        ma20_val = b.get("ma20")
        if int(pol["max_hold_days"]) and pos["hold_days"] >= int(pol["max_hold_days"]):
            book["pending_sells"][sym] = "max_hold"
        elif (
            pol.get("exit_below_ma20_after_days") is not None
            and pos["hold_days"] >= int(pol["exit_below_ma20_after_days"])
            and ma20_val is not None
            and np.isfinite(ma20_val)
            and c < float(ma20_val)
        ):
            book["pending_sells"][sym] = "below_ma20"

    # 3. Execute close-bet entries at day `t` CLOSE with gap/chase/overheat guards & cash buffer / idle SPY parking
    park_sym = str(cfg_spec.get("idle_cash_park_symbol") or book.get("idle_cash_park_symbol") or "").strip()
    if park_sym:
        book.setdefault("idle_cash_park_symbol", park_sym)
        book.setdefault("parked_shares", 0.0)
        book.setdefault("parked_last_price", 0.0)

    def _park_price() -> float:
        if not park_sym:
            return 0.0
        if _tradable(park_sym):
            px = float(bars_today[park_sym]["close"])
            book["parked_last_price"] = px
            return px
        return float(book.get("parked_last_price") or 0.0)

    blocked_today: List[dict] = []
    max_pos = int(pol["max_positions"])
    eff_mult = float(entry_size_mult) * invest_cap
    if eff_mult > 0.0 and len(book["positions"]) < max_pos and book["pending_buys"]:
        p_px = _park_price()
        parked_val = float(book.get("parked_shares") or 0.0) * p_px if park_sym else 0.0
        sat_eq = book["cash"] + parked_val + sum(
            p["shares"] * float(bars_today[s]["close"] if _tradable(s) else p["entry_price"])
            for s, p in book["positions"].items()
        )
        min_cash_keep = sat_eq * cash_buf
        slot_budget = (sat_eq / float(max_pos)) * eff_mult

        for cand in book["pending_buys"]:
            if len(book["positions"]) >= max_pos:
                break
            sym = cand["symbol"]
            if sym in book["positions"] or not _tradable(sym):
                continue
            b = bars_today[sym]
            raw_o = float(b["open"])
            raw_c = float(b["close"])
            prev_c = float(cand.get("last_close") or 0.0)

            if prev_c > 0.0:
                gap_ret = raw_o / prev_c - 1.0
                chase_ret = raw_c / prev_c - 1.0
                if max_gap is not None and gap_ret > float(max_gap):
                    blocked_today.append({"symbol": sym, "name": cand.get("name", sym), "reason": f"시가갭 초과 ({gap_ret*100:+.1f}%)"})
                    continue
                if max_chase is not None and chase_ret > float(max_chase):
                    blocked_today.append({"symbol": sym, "name": cand.get("name", sym), "reason": f"종가급등 초과 ({chase_ret*100:+.1f}%)"})
                    continue
            if oh_block is not None and overheat_today is not None:
                oh_v = overheat_today.get(sym)
                if oh_v is not None and np.isfinite(oh_v) and float(oh_v) >= float(oh_block):
                    blocked_today.append({"symbol": sym, "name": cand.get("name", sym), "reason": f"당일 과열 차단 ({float(oh_v):.1f}점)"})
                    continue

            # Liquidate only needed parked ETF shares (e.g. SPY) to fund this sniper slot
            if park_sym and book["cash"] < slot_budget and float(book.get("parked_shares") or 0.0) > 0.0 and _tradable(park_sym):
                p_fill = float(bars_today[park_sym]["close"]) * (1.0 - slip)
                net_per_sh = p_fill * (1.0 - sell_fee)
                need = slot_budget - book["cash"]
                sell_sh = min(float(book["parked_shares"]), need / max(net_per_sh, 1e-9))
                if sell_sh > 1e-6:
                    book["parked_shares"] = max(0.0, float(book["parked_shares"]) - sell_sh)
                    book["cash"] = float(book["cash"] + sell_sh * net_per_sh)

            avail_cash = max(0.0, book["cash"] - min_cash_keep)
            if avail_cash <= 0.0:
                break
            fill_c = raw_c * (1.0 + slip)
            unit = fill_c * (1.0 + buy_fee)
            shares = int(math.floor(min(slot_budget, avail_cash) / unit))
            if shares <= 0:
                continue
            buy_not = shares * fill_c
            bfee = buy_not * buy_fee
            debit = buy_not + bfee
            book["cash"] = float(book["cash"] - debit)
            book["positions"][sym] = {
                "symbol": sym,
                "name": cand.get("name", sym),
                "entry_date": trade_date,
                "entry_price": raw_c,
                "shares": shares,
                "entry_cost_paid": shares * (fill_c - raw_c) + bfee,
                "entry_notional": debit,
                "peak_price": raw_c,
                "trailing_active": float(pol["trailing_activate_pct"]) <= 0.0,
                "hold_days": 0,
                "signal_score": cand.get("score", 0.0),
                "rationale": cand.get("rationale", []),
                "entry_mode": "close_bet",
            }

    # 3b. Park any remaining idle cash into ETF (e.g. SPY for E1) with daily 0.20%/252 expense drag
    if park_sym and _tradable(park_sym):
        p_raw = float(bars_today[park_sym]["close"])
        book["parked_last_price"] = p_raw
        if book["cash"] > 50.0 and p_raw > 0.0:
            p_unit = p_raw * (1.0 + slip) * (1.0 + buy_fee)
            add_sh = book["cash"] / p_unit
            book["parked_shares"] = float(book.get("parked_shares") or 0.0) + add_sh
            book["cash"] = 0.0
        if float(book.get("parked_shares") or 0.0) > 0.0:
            book["parked_shares"] = float(book["parked_shares"]) * (1.0 - 0.0020 / 252.0)

    # 4. EOD mark-to-market
    eod_eq = book["cash"]
    if park_sym and float(book.get("parked_shares") or 0.0) > 0.0:
        p_val = float(book["parked_shares"]) * _park_price()
        book["parked_value"] = round(p_val, 2)
        eod_eq += p_val
    elif park_sym:
        book["parked_value"] = 0.0
    if book["kind"] == "core_satellite" and book.get("core_shares", 0) > 0:
        csym = book["core_symbol"]
        cpx = float(bars_today[csym]["close"]) if _tradable(csym) else float(book["core_entry_price"])
        eod_eq += book["core_shares"] * cpx
    for sym, pos in book["positions"].items():
        px = float(bars_today[sym]["close"]) if _tradable(sym) else float(pos["peak_price"])
        eod_eq += pos["shares"] * px

    book["equity"] = round(float(eod_eq), 2)
    book["last_processed_date"] = trade_date
    book["last_blocked_entries"] = blocked_today
    book["pending_buys"] = list(next_day_candidates)
    book["equity_history"].append(
        {"date": trade_date, "equity": book["equity"], "cash": round(float(book["cash"]), 2), "n_pos": len(book["positions"])}
    )
    return book


# ---------------------------------------------------------------------------
# 1. Performance Metrics & Failure Attribution (pure functions)
# ---------------------------------------------------------------------------
def compute_book_metrics(book: dict) -> dict:
    """Compute exact return, MDD, annualized Sharpe, win rate, profit factor, and exit attribution."""
    hist = book.get("equity_history") or []
    init_cash = float(book.get("initial_cash") or 1.0)
    equities = [float(h.get("equity") or init_cash) for h in hist] if hist else [init_cash]
    oos_days = max(0, len(equities) - 1)
    cur_eq = equities[-1]
    total_ret_pct = ((cur_eq / init_cash) - 1.0) * 100.0 if init_cash > 0 else 0.0

    # Max Drawdown (%)
    peak = equities[0]
    mdd = 0.0
    for eq in equities:
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = (eq / peak) - 1.0
            if dd < mdd:
                mdd = dd
    mdd_pct = mdd * 100.0

    # Daily Sharpe (annualized, 252d; 0.0 when fewer than 3 days or zero variance)
    sharpe = 0.0
    if len(equities) >= 3:
        rets = []
        for i in range(1, len(equities)):
            if equities[i - 1] > 0:
                rets.append((equities[i] / equities[i - 1]) - 1.0)
        if len(rets) >= 2:
            arr = np.asarray(rets, dtype=np.float64)
            std = float(np.std(arr, ddof=1))
            if std > 1e-12:
                sharpe = float((np.mean(arr) / std) * math.sqrt(252.0))

    closed = book.get("closed_trades") or []
    n_trades = len(closed)
    wins = [t for t in closed if float(t.get("net_pnl") or 0.0) > 0.0]
    losses = [t for t in closed if float(t.get("net_pnl") or 0.0) <= 0.0]
    win_rate_pct = (len(wins) / n_trades * 100.0) if n_trades > 0 else 0.0
    avg_win_pct = (sum(float(t.get("net_ret_pct") or 0.0) for t in wins) / len(wins)) if wins else 0.0
    avg_loss_pct = (sum(float(t.get("net_ret_pct") or 0.0) for t in losses) / len(losses)) if losses else 0.0
    gross_win = sum(float(t.get("net_pnl") or 0.0) for t in wins)
    gross_loss = abs(sum(float(t.get("net_pnl") or 0.0) for t in losses))
    profit_factor = (gross_win / gross_loss) if gross_loss > 1e-9 else (99.0 if gross_win > 0 else 0.0)
    avg_hold = (sum(float(t.get("hold_days") or 0.0) for t in closed) / n_trades) if n_trades > 0 else 0.0

    # Breakdown by exit_reason
    exit_breakdown: Dict[str, dict] = {}
    for t in closed:
        rsn = str(t.get("exit_reason") or "unknown")
        bucket = exit_breakdown.setdefault(rsn, {"count": 0, "wins": 0, "net_pnl": 0.0, "sum_ret_pct": 0.0})
        pnl = float(t.get("net_pnl") or 0.0)
        bucket["count"] += 1
        if pnl > 0.0:
            bucket["wins"] += 1
        bucket["net_pnl"] = round(bucket["net_pnl"] + pnl, 2)
        bucket["sum_ret_pct"] += float(t.get("net_ret_pct") or 0.0)
    for rsn, b in exit_breakdown.items():
        cnt = b["count"]
        b["win_rate_pct"] = round((b["wins"] / cnt) * 100.0, 1) if cnt > 0 else 0.0
        b["avg_ret_pct"] = round(b["sum_ret_pct"] / cnt, 2) if cnt > 0 else 0.0
        del b["sum_ret_pct"]

    return {
        "book_name": book.get("book_name", ""),
        "market": book.get("market", ""),
        "as_of_date": book.get("last_processed_date", ""),
        "oos_days": oos_days,
        "equity": round(cur_eq, 2),
        "total_ret_pct": round(total_ret_pct, 2),
        "mdd_pct": round(mdd_pct, 2),
        "sharpe": round(sharpe, 2),
        "n_trades": n_trades,
        "win_rate_pct": round(win_rate_pct, 1),
        "avg_win_pct": round(avg_win_pct, 2),
        "avg_loss_pct": round(avg_loss_pct, 2),
        "profit_factor": round(profit_factor, 2),
        "avg_hold_days": round(avg_hold, 1),
        "open_positions": len(book.get("positions") or {}),
        "exit_breakdown": exit_breakdown,
    }


def diagnose_book_performance(metrics: dict) -> List[str]:
    """Generate objective, data-grounded diagnostic observations without overfitting on tiny samples."""
    findings: List[str] = []
    n_trades = int(metrics.get("n_trades") or 0)
    oos_days = int(metrics.get("oos_days") or 0)
    mdd = float(metrics.get("mdd_pct") or 0.0)
    exits = metrics.get("exit_breakdown") or {}

    if oos_days < 5 or n_trades < 5:
        findings.append(
            f"표본 축적 중 ({oos_days}거래일 · 청산 {n_trades}건) — 최소 5건 이상 누적 전에는 규칙 변경·조정을 보류합니다."
        )
        return findings

    sl_cnt = int((exits.get("stop_loss") or {}).get("count", 0))
    gap_cnt = int((exits.get("stop_loss_gap") or {}).get("count", 0))
    tr_cnt = int((exits.get("trailing_stop") or {}).get("count", 0)) + int(
        (exits.get("trailing_stop_gap") or {}).get("count", 0)
    )
    ma_cnt = int((exits.get("below_ma20") or {}).get("count", 0))

    if (sl_cnt + gap_cnt) / n_trades >= 0.55:
        findings.append(
            f"손절 비중 높음 ({sl_cnt + gap_cnt}/{n_trades}건, {(sl_cnt + gap_cnt)/n_trades*100:.0f}%) "
            "→ 진입 필터(적자 차단·장세 v2) 강화 도전자 성과 비교 필요"
        )
    if gap_cnt / n_trades >= 0.25:
        findings.append(
            f"갭하락 손절 비중 상승 ({gap_cnt}/{n_trades}건) → 변동성·실적/악재 구간 보수적 장세 필터 점검 대상"
        )
    if ma_cnt / n_trades >= 0.35 and (exits.get("below_ma20") or {}).get("avg_ret_pct", 0.0) < 0.0:
        findings.append(
            f"20일선 이탈 청산 손실 기여 ({ma_cnt}건, 평균 {exits['below_ma20']['avg_ret_pct']:+.2f}%) "
            "→ 추세연장 도전자(POL_RUN_3) 대비 비교 확인"
        )
    if tr_cnt > 0 and (exits.get("trailing_stop") or {}).get("avg_ret_pct", 0.0) > 5.0:
        findings.append(
            f"트레일링 익절 정상 작동 ({tr_cnt}건) → 수익 추세 보존 양호"
        )
    if mdd <= -12.0:
        findings.append(
            f"누적 낙폭 경고 (MDD {mdd:.1f}%) → 안정화 장세 v2(BEAR 현금 100%) 도전자 방어력 점검 우선"
        )
    if not findings:
        findings.append(
            f"특이 손실 패턴 없음 (승률 {metrics['win_rate_pct']:.1f}%, PF {metrics['profit_factor']:.2f}, MDD {mdd:.1f}%) — 기존 챔피언 규칙 안정 유지"
        )
    return findings


def evaluate_promotion_gate(
    champ_metrics: dict,
    chal_metrics: dict,
    gates: Dict[str, float] = PROMOTION_GATES,
) -> dict:
    """Evaluate strictly pre-declared Champion vs Challenger promotion criteria (proposal only)."""
    eval_days = min(int(champ_metrics.get("oos_days") or 0), int(chal_metrics.get("oos_days") or 0))
    max_trades = max(int(champ_metrics.get("n_trades") or 0), int(chal_metrics.get("n_trades") or 0))
    ret_edge = round(float(chal_metrics["total_ret_pct"]) - float(champ_metrics["total_ret_pct"]), 2)
    sharpe_edge = round(float(chal_metrics["sharpe"]) - float(champ_metrics["sharpe"]), 2)
    # mdd_pct is <= 0 (e.g. -8.0 vs -10.0 -> mdd_diff = +2.0 means Challenger is better by 2%p)
    mdd_diff = round(float(chal_metrics["mdd_pct"]) - float(champ_metrics["mdd_pct"]), 2)

    checks = {
        "min_oos_days": eval_days >= int(gates["min_oos_days"]),
        "min_closed_trades": max_trades >= int(gates["min_closed_trades"]),
        "ret_edge": ret_edge >= float(gates["min_ret_edge_pct"]),
        "sharpe_edge": sharpe_edge >= float(gates["min_sharpe_edge"]),
        "mdd_guard": mdd_diff >= -float(gates["max_mdd_worsening_pct"]),
    }

    if not checks["min_oos_days"] or not checks["min_closed_trades"]:
        status = "COLLECTING_DATA"
        reason = (
            f"전진 OOS 표본 축적 중 ({eval_days}/{int(gates['min_oos_days'])}거래일, "
            f"청산 {max_trades}/{int(gates['min_closed_trades'])}건) — 챔피언 유지"
        )
    elif checks["ret_edge"] and checks["sharpe_edge"] and checks["mdd_guard"]:
        status = "PROPOSE_PROMOTION"
        reason = (
            f"승격 기준 전체 충족 ({eval_days}거래일 · 수익률 {ret_edge:+.2f}%p · "
            f"샤프 {sharpe_edge:+.2f} · MDD 차이 {mdd_diff:+.2f}%p) — 사용자 검토 후 교체 승인 제안"
        )
    else:
        status = "HOLD_CHAMPION"
        failed = [k for k in ("ret_edge", "sharpe_edge", "mdd_guard") if not checks[k]]
        reason = (
            f"챔피언 유지 ({eval_days}거래일 · 수익률 {ret_edge:+.2f}%p · 샤프 {sharpe_edge:+.2f} · "
            f"MDD 차이 {mdd_diff:+.2f}%p · 미충족: {', '.join(failed)})"
        )

    return {
        "status": status,
        "auto_applied": False,  # Hard invariant: never auto-applied
        "eval_days": eval_days,
        "max_trades": max_trades,
        "ret_edge_pct": ret_edge,
        "sharpe_edge": sharpe_edge,
        "mdd_diff_pct": mdd_diff,
        "checks": checks,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# 2. Causal Challenger Retraining & Signal Generation
# ---------------------------------------------------------------------------
def train_challenger_models_on_panel(
    panel: MarketPanel,
    target_mode: str,
    out_dir: Path,
    version_tag: str,
) -> dict:
    """Train strictly causal 10d+20d LightGBM ensemble on `panel` (23-day purge gap, no lookahead)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    features, _ = build_features(panel)
    cfg = MARKET_CONFIG[panel.market]
    rt_cost = cfg["buy_fee"] + cfg["sell_fee"] + cfg["sell_tax"] + 2.0 * cfg["slippage"]
    params = {
        "objective": "regression",
        "metric": "l2",
        "learning_rate": 0.03,
        "num_leaves": 15,
        "max_depth": 4,
        "min_child_samples": 150,
        "subsample": 0.8,
        "subsample_freq": 1,
        "colsample_bytree": 0.7,
        "reg_alpha": 1.0,
        "reg_lambda": 5.0,
        "random_state": 42,
        "n_jobs": 1,
        "deterministic": True,
        "verbose": -1,
    }

    files: Dict[str, str] = {}
    iters: Dict[str, int] = {}
    val_stds: Dict[str, float] = {}
    guard_flags: Dict[str, bool] = {}
    for horizon in (10, 20):
        labels = (
            build_forward_excess_returns(panel, horizon=horizon, round_trip_cost=rt_cost)
            if target_mode == "excess"
            else build_forward_net_returns(panel, horizon=horizon, round_trip_cost=rt_cost)
        )
        last_labeled = panel.n_days - 1 - horizon - 1
        val_end = last_labeled
        val_start = max(0, val_end - 60 + 1)
        train_end = val_start - (horizon + 3)
        if train_end < 40:
            raise ValueError(f"재학습 구간이 너무 짧습니다: market={panel.market}, n_days={panel.n_days}")

        x_tr_sl, y_tr_sl = features[: train_end + 1], labels[: train_end + 1]
        v_tr = np.isfinite(y_tr_sl) & np.all(np.isfinite(x_tr_sl), axis=-1)
        x_tr, y_tr = x_tr_sl[v_tr], np.clip(y_tr_sl[v_tr], -0.40, 0.40)

        x_va_sl, y_va_sl = features[val_start : val_end + 1], labels[val_start : val_end + 1]
        v_va = np.isfinite(y_va_sl) & np.all(np.isfinite(x_va_sl), axis=-1)
        x_va, y_va = x_va_sl[v_va], np.clip(y_va_sl[v_va], -0.40, 0.40)

        if len(x_tr) < 10 or len(x_va) < 5:
            raise ValueError(
                f"유효 학습/검증 행이 부족합니다: market={panel.market}, h={horizon}, tr={len(x_tr)}, va={len(x_va)}"
            )
        fit_params = dict(params)
        fit_params["min_child_samples"] = min(150, max(5, len(x_tr) // 10))

        dtr = lgb.Dataset(x_tr, label=y_tr, feature_name=list(FEATURE_NAMES))
        dva = lgb.Dataset(x_va, label=y_va, reference=dtr, feature_name=list(FEATURE_NAMES))
        booster = lgb.train(
            fit_params,
            dtr,
            num_boost_round=300,
            valid_sets=[dva],
            callbacks=[lgb.early_stopping(stopping_rounds=25, verbose=False)],
        )
        best_iter = int(booster.best_iteration) if booster.best_iteration and booster.best_iteration > 0 else 50
        val_preds = booster.predict(x_va, num_iteration=best_iter)
        pred_std = float(np.std(val_preds)) if len(val_preds) > 1 else 0.0
        guard_applied = False
        # Guard against degenerate 2-tree collapse where cross-sectional predictions flatten to a constant
        if (best_iter < 25 or pred_std < 1e-3) and len(x_tr) >= 100:
            guard_params = dict(fit_params)
            guard_params["min_child_samples"] = min(80, max(5, len(x_tr) // 15))
            guard_params["reg_lambda"] = 10.0
            dtr_g = lgb.Dataset(x_tr, label=y_tr, feature_name=list(FEATURE_NAMES))
            booster_g = lgb.train(guard_params, dtr_g, num_boost_round=45)
            val_preds_g = booster_g.predict(x_va, num_iteration=45)
            std_g = float(np.std(val_preds_g)) if len(val_preds_g) > 1 else 0.0
            if std_g > pred_std:
                booster = booster_g
                best_iter = 45
                pred_std = std_g
                guard_applied = True
        fname = f"{panel.market.lower()}_{version_tag}_h{horizon}_lgbm.txt"
        booster.save_model(str(out_dir / fname), num_iteration=best_iter)
        files[f"h{horizon}"] = fname
        iters[f"h{horizon}"] = best_iter
        val_stds[f"h{horizon}"] = round(pred_std, 6)
        guard_flags[f"h{horizon}"] = guard_applied

    return {
        "version": version_tag,
        "market": panel.market,
        "target_mode": target_mode,
        "as_of_date": panel.dates[-1],
        "n_days": panel.n_days,
        "n_symbols": panel.n_symbols,
        "model_files": files,
        "best_iters": iters,
        "val_pred_std": val_stds,
        "min_iter_guard": guard_flags,
        "trained_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
    }


def compute_challenger_signals_at_index(
    panel: MarketPanel,
    sym_meta: Dict[str, dict],
    models_dir: Path,
    model_files: Dict[str, str],
    idx: Optional[int] = None,
) -> dict:
    """Compute Regime v2 + Profitable Fundamental Filter + Challenger AI signals for one market."""
    features, aux = build_features(panel)
    last_i = (panel.n_days - 1) if idx is None else idx

    b10 = lgb.Booster(model_file=str(models_dir / model_files["h10"]))
    b20 = lgb.Booster(model_file=str(models_dir / model_files["h20"]))
    p10 = np.full((panel.n_days, panel.n_symbols), np.nan, dtype=np.float64)
    p20 = np.full((panel.n_days, panel.n_symbols), np.nan, dtype=np.float64)
    x_last = features[last_i]
    ok = np.all(np.isfinite(x_last), axis=-1)
    if np.any(ok):
        p10[last_i, ok] = b10.predict(x_last[ok])
        p20[last_i, ok] = b20.predict(x_last[ok])

    r10 = _cross_sectional_rank(p10)
    r20 = _cross_sectional_rank(p20)
    both = np.isfinite(p10) & np.isfinite(p20)
    ens_pred = np.where(both, 0.50 * p10 + 0.50 * p20, np.where(np.isfinite(p20), p20, p10))
    ens_rank = np.where(both, 0.50 * r10 + 0.50 * r20, np.where(np.isfinite(r20), r20, r10))

    states_v1, size_v1, diag = classify_four_state_regime(panel, aux)
    rg_v1 = describe_regime_at(panel, states_v1, size_v1, diag, last_i)
    states_v2, size_v2, _ = classify_stable_regime_v2(panel, aux)
    reg_v2 = states_v2[last_i]
    sz_v2 = float(size_v2[last_i])

    ma240 = _rolling_mean(panel.close, 240)
    high60 = _rolling_max(panel.high, 60)
    low60 = _rolling_min(panel.low, 60)
    theme_map = _load_theme_lookup(panel.market, sym_meta)

    fp = None
    try:
        fp = build_causal_fundamental_panel(panel, load_fundamentals(panel.market))
    except Exception:
        fp = None

    # Profitable mask: strictly exclude known loss-makers (`op_profitable < 0.5`), allow unknown/unreported
    prof_ok = np.ones(panel.n_symbols, dtype=bool)
    if fp is not None:
        pv = fp["op_profitable"][last_i]
        prof_ok = (~np.isfinite(pv)) | (pv >= 0.5)

    # Causal 0~100 stock overheat & 0~100 macro risk intensity
    oh_row = np.full(panel.n_symbols, np.nan, dtype=np.float64)
    macro_sc_last = float("nan")
    try:
        from close_bet_risk_study import (
            compute_macro_risk_index,
            compute_stock_overheat_score,
            load_macro_with_oil,
            macro_risk_to_size_mult,
            macro_risk_to_tiered_size_mult,
        )

        oh_row = compute_stock_overheat_score(panel, aux)["overheat_score"][last_i]
        m_raw = load_macro_with_oil()
        m_sc = compute_macro_risk_index(panel, m_raw)["macro_risk_score"]
        macro_sc_last = float(m_sc[last_i]) if np.isfinite(m_sc[last_i]) else float("nan")
        sz_bal75 = float(macro_risk_to_size_mult(m_sc, size_v2, block_threshold=75.0, caution_threshold=45.0)[last_i])
        sz_tier65 = float(macro_risk_to_tiered_size_mult(m_sc, size_v2, caution_lo=40.0, caution_hi=55.0, block_threshold=65.0)[last_i])
    except Exception:
        sz_bal75 = sz_v2
        sz_tier65 = sz_v2

    # Verified US R4 Pure Trend-Reversal Override (4.5y Adv 1.5x M6 +91.1% vs SPY +90.8%, Sh 1.28, MDD -10.8%):
    # breaks BEAR 0% MA60 lag on UP_REVERSAL breakouts and enforces 0% on DOWN_REVERSAL breakdowns.
    r4_state_last = "MID"
    try:
        from reversal_channel_test import compute_reversal_channel_state

        rev_st = compute_reversal_channel_state(panel.dates, panel.bench_close)
        r4_state_last = str(rev_st["states"][last_i])
        if panel.market == "US":
            if r4_state_last == "DOWN_REVERSAL":
                sz_bal75 = 0.0
                sz_tier65 = 0.0
            elif r4_state_last == "UP_REVERSAL":
                sz_bal75 = max(sz_bal75, 0.75)
                sz_tier65 = max(sz_tier65, 0.60)
    except Exception:
        r4_state_last = "MID"

    def _extract(score_mat: np.ndarray, book_name: str, allowed_mask: Optional[np.ndarray]) -> List[dict]:
        spec = CHALLENGER_SPECS[book_name]
        mmode = spec.get("macro_mode")
        if mmode == "tiered65":
            sz_use = sz_tier65
        elif mmode == "balanced75":
            sz_use = sz_bal75
        else:
            sz_use = sz_v2 if spec.get("use_regime_v2") else float(size_v1[last_i])
        if sz_use <= 0.0:
            return []
        oh_th = spec.get("overheat_block")
        cash_buf = float(spec.get("cash_buffer_pct") or 0.0)
        pol = spec["policy"]
        max_p = int(pol["max_positions"])
        slot_w = round((100.0 / max_p) * sz_use * max(0.0, 1.0 - cash_buf), 1)
        row = score_mat[last_i]
        items = []
        for j in range(panel.n_symbols):
            if allowed_mask is not None and not allowed_mask[j]:
                continue
            if spec.get("filter_profitable") and not prof_ok[j]:
                continue
            if oh_th is not None and np.isfinite(oh_row[j]) and float(oh_row[j]) >= float(oh_th):
                continue
            sc = row[j]
            if not (np.isfinite(sc) and sc > 0.0):
                continue
            sym = panel.symbols[j]
            m = sym_meta.get(sym, {})
            lc = float(panel.close[last_i, j])
            h60 = float(high60[last_i, j]) if np.isfinite(high60[last_i, j]) else lc
            l60 = float(low60[last_i, j]) if np.isfinite(low60[last_i, j]) else lc
            pos60 = float(np.clip((lc - l60) / max(h60 - l60, 1e-9) * 100.0, 0.0, 100.0))
            rs60 = round(float(aux["rs_60d_rank"][last_i, j]) * 100.0, 1)
            oh_val = round(float(oh_row[j]), 1) if np.isfinite(oh_row[j]) else None
            sl_px = round(lc * (1.0 - float(pol["stop_loss_pct"])), 2)
            tr_px = round(lc * (1.0 + float(pol["trailing_activate_pct"])), 2)
            items.append({
                "symbol": sym,
                "name": m.get("name", sym),
                "exchange": m.get("exchange", ""),
                "theme": theme_map.get(sym, "기타·업종일반"),
                "score": round(float(sc), 4),
                "last_close": round(lc, 2),
                "pos60_pct": round(pos60, 1),
                "rs60_rank": rs60,
                "overheat_score": oh_val,
                "slot_weight_pct": slot_w,
                "stop_price": sl_px,
                "trail_activate_price": tr_px,
                "rationale": [
                    f"도전자 필터: 장세v2 {REGIME_KR_LABELS[reg_v2]}({int(round(sz_use*100))}%) · 흑자 · 과열<{int(oh_th or 100)} 통과"
                ],
            })
        items.sort(key=lambda x: (-x["score"], -x["rs60_rank"], x["symbol"]))
        return items[:8]

    def _build_top_picks(
        lead_cands: List[dict],
        allowed_mask: Optional[np.ndarray],
        top_n: int = 5,
    ) -> List[dict]:
        """Rank Top 1 (최선호주) + Runner-ups (2~5위) strictly causally from the validated universe."""
        ma120 = _rolling_mean(panel.close, 120)
        buy_syms = {c["symbol"]: c for c in lead_cands}
        pool: List[Tuple[int, float, int]] = []  # (tier_prio, composite_score, sym_idx)
        for j in range(panel.n_symbols):
            if allowed_mask is not None and not allowed_mask[j]:
                continue
            lc = float(panel.close[last_i, j])
            if not (np.isfinite(lc) and lc > 0.0):
                continue
            if not prof_ok[j]:
                continue
            sym = panel.symbols[j]
            oh_v = float(oh_row[j]) if np.isfinite(oh_row[j]) else 50.0
            rs_r = float(aux["rs_60d_rank"][last_i, j]) if np.isfinite(aux["rs_60d_rank"][last_i, j]) else 0.5
            ai_r = float(ens_rank[last_i, j]) if np.isfinite(ens_rank[last_i, j]) else 0.5
            ai_p = float(ens_pred[last_i, j]) if np.isfinite(ens_pred[last_i, j]) else 0.0

            if sym in buy_syms:
                pool.append((2, float(buy_syms[sym]["score"]) + 0.05 * (1.0 - oh_v / 100.0), j))
                continue

            # Tier 1: Non-overheated (<70) profitable uptrend candidates for ranked observation
            if oh_v >= 70.0:
                continue
            if panel.market == "KR":
                m120_v = float(ma120[last_i, j]) if np.isfinite(ma120[last_i, j]) else lc
                if lc < m120_v * 0.98:
                    continue
            else:
                m240_v = float(ma240[last_i, j]) if np.isfinite(ma240[last_i, j]) else lc
                if lc < m240_v:
                    continue
            comp = 0.40 * ai_r + 0.35 * rs_r + 0.25 * (1.0 - oh_v / 100.0) + (0.05 if ai_p > 0.0 else 0.0)
            pool.append((1, comp, j))

        pool.sort(key=lambda t: (-t[0], -t[1], panel.symbols[t[2]]))
        picks: List[dict] = []
        for rank_idx, (tier_p, comp_sc, j) in enumerate(pool[:top_n], start=1):
            sym = panel.symbols[j]
            m = sym_meta.get(sym, {})
            lc = float(panel.close[last_i, j])
            oh_v = round(float(oh_row[j]), 1) if np.isfinite(oh_row[j]) else None
            oh_lbl = "안정권" if (oh_v is not None and oh_v < 50.0) else ("주의권" if (oh_v is not None and oh_v < 70.0) else "과열주의")
            ai_p = round(float(ens_pred[last_i, j]) * 100.0, 2) if np.isfinite(ens_pred[last_i, j]) else None
            ai_r = round(float(ens_rank[last_i, j]) * 100.0, 1) if np.isfinite(ens_rank[last_i, j]) else None
            rs_r = round(float(aux["rs_60d_rank"][last_i, j]) * 100.0, 1) if np.isfinite(aux["rs_60d_rank"][last_i, j]) else 50.0
            h60 = float(high60[last_i, j]) if np.isfinite(high60[last_i, j]) else lc
            l60 = float(low60[last_i, j]) if np.isfinite(low60[last_i, j]) else lc
            pos60 = round(float(np.clip((lc - l60) / max(h60 - l60, 1e-9) * 100.0, 0.0, 100.0)), 1)
            m240_v = float(ma240[last_i, j]) if np.isfinite(ma240[last_i, j]) else None
            ma240_vs = round((lc / m240_v - 1.0) * 100.0, 1) if (m240_v and m240_v > 0.0) else None
            sl_px = round(lc * (1.0 - float(POL_CONC_3.stop_loss_pct)), 2)
            tr_px = round(lc * (1.0 + float(POL_CONC_3.trailing_activate_pct)), 2)

            pbr_v = per_v = roe_v = oyoy_v = None
            fund_txt = "흑자확인"
            if fp is not None and float(fp["has_fund"][last_i, j]) > 0.5:
                if np.isfinite(fp["pbr"][last_i, j]):
                    pbr_v = round(float(fp["pbr"][last_i, j]), 2)
                if np.isfinite(fp["per"][last_i, j]):
                    per_v = round(float(fp["per"][last_i, j]), 1)
                if np.isfinite(fp["roe"][last_i, j]):
                    roe_v = round(float(fp["roe"][last_i, j]) * 100.0, 1)
                if "op_growth" in fp and np.isfinite(fp["op_growth"][last_i, j]):
                    oyoy_v = round(float(fp["op_growth"][last_i, j]) * 100.0, 1)
                f_bits = []
                if per_v is not None:
                    f_bits.append(f"PER {per_v}x")
                if pbr_v is not None:
                    f_bits.append(f"PBR {pbr_v}x")
                if roe_v is not None:
                    f_bits.append(f"ROE {roe_v}%")
                if oyoy_v is not None:
                    f_bits.append(f"영업이익YoY {oyoy_v:+.0f}%")
                if f_bits:
                    fund_txt = "흑자우량 (" + "·".join(f_bits[:3]) + ")"

            status_lbl = "매수권 통과" if tier_p == 2 else "조건부 최우선 관찰"
            ai_s = f"{ai_p:+.2f}%(상위 {100.0 - ai_r:.0f}%)" if (ai_p is not None and ai_r is not None) else "산출중"
            oh_s = f"{oh_v:.1f}/100({oh_lbl})" if oh_v is not None else "—"
            ma_s = f"240일선 {ma240_vs:+.1f}%" if ma240_vs is not None else "상승추세"
            reasons = [
                f"추세·모멘텀: 60일 상대강도(RS) 상위 {max(1.0, 100.0 - rs_r):.0f}% · {ma_s} · 60일 위치 {pos60:.0f}%",
                f"AI·재무·과열: 10·20일 AI {ai_s} · {fund_txt} · 과열점수 {oh_s}",
                (
                    f"실행 기준: #1 M1 종가배팅 매수권 통과 (갭<=4%/당일급등<=5% 이내일 때만 진입)"
                    if tier_p == 2
                    else (
                        f"대기 사유: 현재 장세v2 {REGIME_KR_LABELS[reg_v2]}({int(round(sz_tier65*100))}%) 또는 단기 돌파 대기 — 조건 충족 시 최우선 진입 후보"
                    )
                ),
            ]
            picks.append({
                "rank": rank_idx,
                "symbol": sym,
                "name": m.get("name", sym),
                "exchange": m.get("exchange", ""),
                "theme": theme_map.get(sym, "기타·업종일반"),
                "status": status_lbl,
                "is_buy_ready": tier_p == 2,
                "score": round(float(comp_sc), 4),
                "last_close": round(lc, 2),
                "ai_pred_pct": ai_p,
                "ai_rank_pct": ai_r,
                "rs60_rank_pct": rs_r,
                "overheat_score": oh_v,
                "overheat_zone": oh_lbl,
                "pos60_pct": pos60,
                "ma240_vs_pct": ma240_vs,
                "pbr": pbr_v,
                "per": per_v,
                "roe_pct": roe_v,
                "op_yoy_pct": oyoy_v,
                "fund_summary": fund_txt,
                "stop_price": sl_px,
                "trail_activate_price": tr_px,
                "reasons": reasons,
            })
        return picks

    book_signals: Dict[str, List[dict]] = {}
    if panel.market == "KR":
        v2_rule, _ = build_bot5_v2_scores(panel, features, aux, ens_pred)
        # Verified K5_OR (4.5y Adv 1.5x +323.8%, Sh 1.75, MDD -14.9%): prevents permanent 0-trade
        # deadlock when single-split excess LightGBM level-shifts negative across all stocks.
        sc_kr = np.where(
            np.isfinite(v2_rule) & np.isfinite(ens_pred) & ((ens_pred > 0.0) | (ens_rank >= 0.55)),
            0.55 * ens_rank + 0.45 * v2_rule,
            np.nan,
        )
        m_158 = np.array([sym_meta.get(s, {}).get("tier") == "대형우량주" for s in panel.symbols], dtype=bool)
        for bn in ("CHAL_KR_V2_FUND", "CHAL_KR_WIDE_TRAIL"):
            book_signals[bn] = _extract(sc_kr, bn, m_158)
        top_picks = _build_top_picks(book_signals["CHAL_KR_V2_FUND"], m_158, top_n=5)
    else:
        rs_b = score_rule_momentum(panel, aux, use_regime=False)
        abs_g = build_absolute_momentum_guard(panel, features, aux)
        above_240 = (~np.isfinite(ma240)) | (panel.close >= ma240)
        sc_us = np.where(
            above_240 & np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70),
            0.55 * ens_rank + 0.45 * aux["rs_60d_rank"],
            np.nan,
        )
        for bn in ("CHAL_US_V2_GARP", "CHAL_US_WIDE_TRAIL"):
            book_signals[bn] = _extract(sc_us, bn, None)
        top_picks = _build_top_picks(book_signals["CHAL_US_V2_GARP"], None, top_n=5)

    sizing_guide = {
        "m1_slot_pct": round((100.0 / 3.0) * sz_bal75, 1),
        "m2_slot_pct": round((100.0 / 3.0) * sz_tier65, 1),
        "c4_half_cash_slot_pct": round((100.0 / 3.0) * sz_tier65 * 0.50, 1),
        "c5_defensive_slot_pct": round((100.0 / 3.0) * sz_tier65 * (0.40 if panel.market == "KR" else 0.35), 1),
    }

    return {
        "market": panel.market,
        "as_of_date": panel.dates[last_i],
        "regime_v1": rg_v1["regime"],
        "regime_v2": reg_v2,
        "regime_v2_label": REGIME_KR_LABELS[reg_v2],
        "size_mult_v2": round(sz_v2, 2),
        "size_pct_v2": int(round(sz_v2 * 100)),
        "size_mult_bal75": round(sz_bal75, 2),
        "size_mult_tier65": round(sz_tier65, 2),
        "r4_reversal_state": r4_state_last,
        "macro_risk_score": round(macro_sc_last, 1) if np.isfinite(macro_sc_last) else None,
        "sizing_guide": sizing_guide,
        "top_picks": top_picks,
        "book_signals": book_signals,
        "overheat_last": {
            panel.symbols[j]: float(oh_row[j])
            for j in range(panel.n_symbols)
            if np.isfinite(oh_row[j])
        },
        "ma20_last": {
            panel.symbols[j]: (float(aux["ma20"][last_i, j]) if np.isfinite(aux["ma20"][last_i, j]) else None)
            for j in range(panel.n_symbols)
        },
    }


# ---------------------------------------------------------------------------
# 3. Lifecycle: Init, Shadow Step, Periodic Retrain, Report & Telegram Summary
# ---------------------------------------------------------------------------
def _copy_baseline_models_from_champion(
    champion_dir: Path,
    ops_models_dir: Path,
    champ_state: dict,
) -> Dict[str, dict]:
    """Copy Champion's initial frozen models into AI Ops' own isolated folder (Champion stays untouched)."""
    ops_models_dir.mkdir(parents=True, exist_ok=True)
    meta: Dict[str, dict] = {}
    for market in ("KR", "US"):
        cm = champ_state["models"][market]
        files: Dict[str, str] = {}
        for hk, fname in cm["model_files"].items():
            src = champion_dir / "models" / fname
            dst_name = f"v0_{fname}"
            dst = ops_models_dir / dst_name
            if src.exists() and not dst.exists():
                shutil.copy2(src, dst)
            files[hk] = dst_name
        meta[market] = {
            "version": "v0_baseline",
            "market": market,
            "target_mode": cm["target_mode"],
            "as_of_date": cm["as_of_date"],
            "model_files": files,
            "days_since_retrain": 0,
            "retrain_count": 0,
        }
    return meta


def init_ai_ops(
    champion_dir: Path = CHAMP_PAPER_DIR,
    ops_dir: Path = AI_OPS_DIR,
    report_dir: Optional[Path] = AI_OPS_REPORT_DIR,
    panel_loader: Callable[[str], Tuple[MarketPanel, Dict[str, dict]]] = _load_expanded_panel,
) -> dict:
    """Initialize isolated Challenger shadow books & AI Ops tracking from Champion's read-only baseline."""
    champ_path = champion_dir / "state.json"
    if not champ_path.exists():
        raise RuntimeError(f"Champion PAPER state.json 없음: {champ_path}")
    champ_state = json.loads(champ_path.read_text(encoding="utf-8"))

    ops_dir.mkdir(parents=True, exist_ok=True)
    models_dir = ops_dir / "models"
    model_meta = _copy_baseline_models_from_champion(champion_dir, models_dir, champ_state)

    market_status: Dict[str, dict] = {}
    all_sigs: Dict[str, List[dict]] = {}
    for market in ("KR", "US"):
        panel, sym_meta = panel_loader(market)
        sig = compute_challenger_signals_at_index(panel, sym_meta, models_dir, model_meta[market]["model_files"])
        market_status[market] = {k: v for k, v in sig.items() if k not in ("book_signals", "ma20_last", "overheat_last")}
        all_sigs.update(sig["book_signals"])

    challengers: Dict[str, dict] = {}
    for cname, spec in CHALLENGER_SPECS.items():
        b = _init_book_state(cname, spec, market_status[spec["market"]]["as_of_date"])
        b["champion_book"] = spec["champion_book"]
        b["pending_buys"] = all_sigs.get(cname, [])
        challengers[cname] = b

    ops_state = {
        "schema_version": 1,
        "mode": "PAPER_ONLY_SHADOW_OPS",
        "auto_promote_enabled": False,
        "retrain_interval_days": RETRAIN_INTERVAL_DAYS,
        "promotion_gates": dict(PROMOTION_GATES),
        "initialized_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "updated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "models": model_meta,
        "retrain_history": [],
        "market_status": market_status,
        "challengers": challengers,
        "last_review": {},
    }
    ops_state["last_review"] = build_ops_review(champ_state, ops_state)
    _write_ops_outputs(ops_state, ops_dir=ops_dir, report_dir=report_dir)
    return ops_state


def build_ops_review(champ_state: dict, ops_state: dict) -> dict:
    """Compare Champions vs Challengers, run failure attribution, and evaluate promotion gates."""
    champ_metrics: Dict[str, dict] = {}
    champ_diag: Dict[str, List[str]] = {}
    for bname, book in (champ_state.get("books") or {}).items():
        m = compute_book_metrics(book)
        champ_metrics[bname] = m
        champ_diag[bname] = diagnose_book_performance(m)

    chal_metrics: Dict[str, dict] = {}
    comparisons: List[dict] = []
    proposals: List[dict] = []
    for cname, cbook in (ops_state.get("challengers") or {}).items():
        cm = compute_book_metrics(cbook)
        chal_metrics[cname] = cm
        target_champ = cbook.get("champion_book") or CHALLENGER_SPECS[cname]["champion_book"]
        ref_m = champ_metrics.get(target_champ) or compute_book_metrics({"book_name": target_champ, "initial_cash": cbook["initial_cash"]})
        gate = evaluate_promotion_gate(ref_m, cm, gates=ops_state.get("promotion_gates") or PROMOTION_GATES)
        row = {
            "challenger": cname,
            "market": cm["market"],
            "style_tag": CHALLENGER_SPECS[cname]["style_tag"],
            "champion": target_champ,
            "champion_metrics": ref_m,
            "challenger_metrics": cm,
            "gate": gate,
        }
        comparisons.append(row)
        if gate["status"] == "PROPOSE_PROMOTION":
            proposals.append(row)

    return {
        "reviewed_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "champion_metrics": champ_metrics,
        "champion_diagnosis": champ_diag,
        "challenger_metrics": chal_metrics,
        "comparisons": comparisons,
        "promotion_proposals": proposals,
        "summary_status": "PROPOSE_PROMOTION" if proposals else (
            "HOLD_CHAMPION" if any(c["gate"]["status"] == "HOLD_CHAMPION" for c in comparisons) else "COLLECTING_DATA"
        ),
    }


def _sync_challenger_specs_in_place(ops_state: dict) -> int:
    """Safely migrate existing persisted Challenger books when CHALLENGER_SPECS evolves (e.g. M6 -> E1 SPY parking)."""
    migrated = 0
    chals = ops_state.get("challengers") or {}
    for cname, spec in CHALLENGER_SPECS.items():
        book = chals.get(cname)
        if not isinstance(book, dict):
            continue
        park_sym = str(spec.get("idle_cash_park_symbol") or "").strip()
        if park_sym and (book.get("idle_cash_park_symbol") != park_sym or book.get("kind") != spec.get("kind")):
            # Preserve 100% of existing core_shares seamlessly as parked_shares (zero equity discontinuity!)
            old_core = float(book.get("core_shares") or 0.0)
            old_px = float(book.get("core_entry_price") or 0.0)
            book["kind"] = spec["kind"]
            book["policy"] = dict(spec["policy"])
            book["idle_cash_park_symbol"] = park_sym
            book["parked_shares"] = float(book.get("parked_shares") or 0.0) + old_core
            if old_px > 0.0 and float(book.get("parked_last_price") or 0.0) <= 0.0:
                book["parked_last_price"] = old_px
            book["core_shares"] = 0
            book["core_pending_init"] = False
            migrated += 1
    return migrated


def run_ai_ops_cycle(
    champion_dir: Path = CHAMP_PAPER_DIR,
    incoming_dir: Optional[Path] = None,
    ops_dir: Path = AI_OPS_DIR,
    report_dir: Optional[Path] = AI_OPS_REPORT_DIR,
    auto_retrain: bool = True,
    force_retrain: bool = False,
    panel_loader: Callable[[str], Tuple[MarketPanel, Dict[str, dict]]] = _load_expanded_panel,
    retrainer: Callable[..., dict] = train_challenger_models_on_panel,
) -> dict:
    """Advance isolated Challenger books on new bars, retrain periodically, and refresh review report."""
    champ_path = champion_dir / "state.json"
    if not champ_path.exists():
        raise RuntimeError(f"Champion PAPER state.json 없음: {champ_path}")
    champ_state = json.loads(champ_path.read_text(encoding="utf-8"))

    ops_state_path = ops_dir / "ops_state.json"
    if not ops_state_path.exists():
        ops_state = init_ai_ops(champion_dir=champion_dir, ops_dir=ops_dir, report_dir=report_dir, panel_loader=panel_loader)
    else:
        ops_state = json.loads(ops_state_path.read_text(encoding="utf-8"))
        if _sync_challenger_specs_in_place(ops_state) > 0:
            ops_state_path.write_text(json.dumps(ops_state, ensure_ascii=False, indent=2), encoding="utf-8")

    inc_root = incoming_dir if incoming_dir is not None else (champion_dir / "incoming")
    models_dir = ops_dir / "models"
    retrained_markets: List[str] = []
    stepped_days: Dict[str, List[str]] = {}

    for market in ("KR", "US"):
        as_of = ops_state["market_status"][market]["as_of_date"]
        panel, sym_meta = panel_loader(market)
        all_inc = _load_incoming_updates(market, panel.dates[-1], inc_root)
        past_days = [x for x in all_inc if x[0] <= as_of]
        new_days = [x for x in all_inc if x[0] > as_of]
        if past_days:
            panel = append_daily_bars_to_panel(panel, past_days)

        m_info = ops_state["models"][market]
        for d_str, bench_bar, sym_bars in new_days:
            prev_ms = ops_state["market_status"][market]
            prev_mult_v2 = float(prev_ms.get("size_mult_v2", 1.0))
            panel = append_daily_bars_to_panel(panel, [(d_str, bench_bar, sym_bars)])
            sig = compute_challenger_signals_at_index(panel, sym_meta, models_dir, m_info["model_files"])
            today_bars = {sym: {**b, "ma20": sig["ma20_last"].get(sym)} for sym, b in sym_bars.items()}
            bench_sym = MARKET_CONFIG[market]["benchmark"]
            if bench_sym not in today_bars:
                today_bars[bench_sym] = {**bench_bar, "ma20": None}
            for cname, cbook in ops_state["challengers"].items():
                if cbook["market"] != market:
                    continue
                cspec = CHALLENGER_SPECS.get(cname, {})
                mmode = cspec.get("macro_mode")
                if mmode == "tiered65":
                    eff_m = float(sig.get("size_mult_tier65", prev_mult_v2))
                elif mmode == "balanced75":
                    eff_m = float(sig.get("size_mult_bal75", prev_mult_v2))
                else:
                    eff_m = prev_mult_v2
                step_challenger_book_one_day(
                    cbook,
                    d_str,
                    today_bars,
                    sig["book_signals"].get(cname, []),
                    entry_size_mult=eff_m,
                    spec=cspec,
                    overheat_today=sig.get("overheat_last"),
                )
            ops_state["market_status"][market] = {
                k: v for k, v in sig.items() if k not in ("book_signals", "ma20_last", "overheat_last")
            }
            m_info["days_since_retrain"] = int(m_info.get("days_since_retrain") or 0) + 1
            stepped_days.setdefault(market, []).append(d_str)

        # Periodic causal retrain ONLY after stepping past dates (new model applies strictly to FUTURE days!)
        interval = int(ops_state.get("retrain_interval_days") or RETRAIN_INTERVAL_DAYS)
        should_retrain = force_retrain or (auto_retrain and int(m_info.get("days_since_retrain") or 0) >= interval)
        if should_retrain:
            next_v = int(m_info.get("retrain_count") or 0) + 1
            v_tag = f"v{next_v}_{panel.dates[-1].replace('-', '')}"
            new_meta = retrainer(panel, m_info["target_mode"], models_dir, v_tag)
            new_meta["days_since_retrain"] = 0
            new_meta["retrain_count"] = next_v
            ops_state["models"][market] = new_meta
            ops_state.setdefault("retrain_history", []).append({
                "market": market,
                "version": v_tag,
                "as_of_date": panel.dates[-1],
                "trained_at_kst": new_meta.get("trained_at_kst", datetime.now(KST).isoformat(timespec="seconds")),
            })
            # Recompute NEXT-day pending signals & market_status (top_picks) using the freshly trained causal model
            sig_new = compute_challenger_signals_at_index(panel, sym_meta, models_dir, new_meta["model_files"])
            ops_state["market_status"][market] = {
                k: v for k, v in sig_new.items() if k not in ("book_signals", "ma20_last", "overheat_last")
            }
            for cname, cbook in ops_state["challengers"].items():
                if cbook["market"] == market:
                    cbook["pending_buys"] = sig_new["book_signals"].get(cname, [])
            retrained_markets.append(market)

    ops_state["updated_at_kst"] = datetime.now(KST).isoformat(timespec="seconds")
    ops_state["last_review"] = build_ops_review(champ_state, ops_state)
    _write_ops_outputs(ops_state, ops_dir=ops_dir, report_dir=report_dir)

    return {
        "ok": True,
        "stepped_days": stepped_days,
        "retrained_markets": retrained_markets,
        "summary_status": ops_state["last_review"]["summary_status"],
        "promotion_proposals": [p["challenger"] for p in ops_state["last_review"]["promotion_proposals"]],
    }


def _build_ops_markdown(ops_state: dict) -> str:
    rev = ops_state.get("last_review") or {}
    lines = [
        "# JEV Champion vs Challenger AI 오퍼레이션 리포트 (PAPER 전용)",
        "",
        f"- 갱신 시각: `{ops_state.get('updated_at_kst', '')}`",
        f"- 종합 상태: **`{rev.get('summary_status', 'COLLECTING_DATA')}`** (`auto_promote_enabled=False` · 자동 덮어쓰기 차단)",
        f"- 주기 재학습 기준: **{ops_state.get('retrain_interval_days', RETRAIN_INTERVAL_DAYS)}거래일**마다 도전자 모델만 격리 재학습 (챔피언 60일 동결 보존)",
        "",
        "## 1. Champion vs Challenger 1:1 모의 경쟁 현황",
        "| 시장 | 도전자 | 모델 버전 | OOS일수 | 도전자 수익률 | 챔피언 수익률 | 격차 | 도전자 MDD | 판정 |",
        "|---|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for c in rev.get("comparisons") or []:
        mkt = c["market"]
        m_ver = (ops_state.get("models") or {}).get(mkt, {}).get("version", "v0")
        cm = c["challenger_metrics"]
        rm = c["champion_metrics"]
        g = c["gate"]
        lines.append(
            f"| {mkt} | `{c['challenger']}` | `{m_ver}` | {g['eval_days']}일 | "
            f"{cm['total_ret_pct']:+.2f}% | {rm['total_ret_pct']:+.2f}% | {g['ret_edge_pct']:+.2f}%p | "
            f"{cm['mdd_pct']:.2f}% | **{g['status']}** |"
        )
    lines.extend(["", "## 2. 챔피언 계좌 자동 복기 · 진단"])
    for bname, diag_list in (rev.get("champion_diagnosis") or {}).items():
        m = (rev.get("champion_metrics") or {}).get(bname, {})
        lines.append(
            f"### {bname} (OOS {m.get('oos_days', 0)}일 · 수익률 {m.get('total_ret_pct', 0.0):+.2f}% · "
            f"MDD {m.get('mdd_pct', 0.0):.2f}% · 청산 {m.get('n_trades', 0)}건)"
        )
        for d_line in diag_list:
            lines.append(f"- {d_line}")
    lines.extend(["", "## 3. 승격 제안 현황"])
    props = rev.get("promotion_proposals") or []
    if not props:
        lines.append("- 현재 승격 기준을 통과한 도전자가 없습니다. 기존 동결 챔피언을 유지합니다.")
    else:
        for p in props:
            lines.append(f"- **승격 검토 제안:** `{p['challenger']}` (대상: `{p['champion']}`) — {p['gate']['reason']}")
    lines.extend(["", "> ※ 본 리포트는 PAPER 모의 비교·진단용이며 수익을 보장하지 않습니다. 실제 모델 교체와 실거래 전환은 별도 사용자 승인이 필요합니다."])
    return "\n".join(lines) + "\n"


def _write_ops_outputs(ops_state: dict, ops_dir: Path, report_dir: Optional[Path]) -> None:
    ops_dir.mkdir(parents=True, exist_ok=True)
    tmp = ops_dir / "ops_state.tmp"
    tmp.write_text(json.dumps(ops_state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(ops_dir / "ops_state.json")

    if report_dir is not None:
        report_dir.mkdir(parents=True, exist_ok=True)
        (report_dir / "ops-report.md").write_text(_build_ops_markdown(ops_state), encoding="utf-8")


def format_ops_telegram_summary(ops_dir: Path = AI_OPS_DIR) -> str:
    """Format a concise Telegram report for `/ops` or weekly AI Ops review."""
    st_path = ops_dir / "ops_state.json"
    if not st_path.exists():
        return "AI 오퍼레이션(Champion vs Challenger)이 아직 초기화되지 않았습니다."
    st = json.loads(st_path.read_text(encoding="utf-8"))
    rev = st.get("last_review") or {}
    interval = int(st.get("retrain_interval_days") or RETRAIN_INTERVAL_DAYS)
    kr_m = (st.get("models") or {}).get("KR", {})
    us_m = (st.get("models") or {}).get("US", {})

    lines = [
        f"🧠 [JEV AI 오퍼레이션 리포트] (PAPER 전용 · 자동 덮어쓰기 차단)",
        f"• 종합 판정: {rev.get('summary_status', 'COLLECTING_DATA')}",
        f"• 재학습 주기: KR {kr_m.get('days_since_retrain', 0)}/{interval}일 ({kr_m.get('version', 'v0')}) · "
        f"US {us_m.get('days_since_retrain', 0)}/{interval}일 ({us_m.get('version', 'v0')})",
        "",
        "⚔️ [Champion vs Challenger 격리 경쟁]",
    ]
    for c in rev.get("comparisons") or []:
        cm = c["challenger_metrics"]
        rm = c["champion_metrics"]
        g = c["gate"]
        lines.append(
            f"• {c['challenger']} ({g['eval_days']}일): "
            f"도전자 {cm['total_ret_pct']:+.2f}% vs 챔피언 {rm['total_ret_pct']:+.2f}% "
            f"(격차 {g['ret_edge_pct']:+.2f}%p) → {g['status']}"
        )

    lines.append("")
    lines.append("🔍 [핵심 챔피언 자동 복기]")
    for key in ("KR_M2_챔피언_바닥V2_집중3슬롯", "US_M2_챔피언_RS돌파_집중3슬롯"):
        diags = (rev.get("champion_diagnosis") or {}).get(key) or []
        if diags:
            short = "KR_M2" if key.startswith("KR") else "US_M2"
            lines.append(f"• {short}: {diags[0]}")

    props = rev.get("promotion_proposals") or []
    lines.append("")
    if props:
        lines.append("🚀 [승격 검토 제안 — 사용자 승인 대기]")
        for p in props:
            lines.append(f"• {p['challenger']} → {p['champion']}: {p['gate']['reason']}")
    else:
        lines.append("🛡️ [승격 제안 없음] 기준(20거래일·5거래·+1%p·샤프·MDD) 충족 전까지 고정 챔피언 유지")

    lines.append("")
    lines.append("※ 자동 승격·실주문 차단 상태이며 수익을 보장하지 않습니다.")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Champion vs Challenger AI Operations (PAPER ONLY)")
    parser.add_argument("--init", action="store_true", help="Initialize isolated Challenger shadow books")
    parser.add_argument("--run", action="store_true", help="Advance Challengers on new bars & refresh review")
    parser.add_argument("--retrain", action="store_true", help="Force causal retrain of Challenger models")
    parser.add_argument("--status", action="store_true", help="Print AI Ops Telegram-style summary")
    args = parser.parse_args()

    if args.init:
        init_ai_ops()
        print(format_ops_telegram_summary())
    elif args.run or args.retrain:
        res = run_ai_ops_cycle(auto_retrain=True, force_retrain=args.retrain)
        print(f"[AI-OPS status={res['summary_status']}] stepped={res['stepped_days']} retrained={res['retrained_markets']}")
        print(format_ops_telegram_summary())
    else:
        print(format_ops_telegram_summary())


if __name__ == "__main__":
    main()
