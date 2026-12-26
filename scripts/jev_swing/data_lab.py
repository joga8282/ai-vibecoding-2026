"""Data-Lab v2: 12-Book High-Density Parallel Paper Lab (827 Stocks) + Full Decision Ledger (PAPER ONLY).

Designed specifically to produce statistically meaningful REAL-TIME (`live_forward`) results inside
1 MONTH (20 trading days) while strictly protecting main Champion/Challenger sniper books:
  - 12 Parallel Paper Books (6 KR + 6 US, 8~10 slots each, including 6d fast-turnover & 10~12d pullback/mom):
      Target real-time throughput: ~200~350 closed trades/month + ~3,000~5,000 Decision Ledger rows/month.
  - Strictly separates `warmup` (`warmup_state.json` / `warmup_ledger.jsonl`, e.g., 250d 1-year baseline)
    from `live_forward` (`lab_state.json` / `decision_ledger.jsonl`) so live 1-month OOS metrics have
    ZERO warmup contamination and daily catchups stay sub-second fast!
  - Automatic causal 5d / 10d / 20d + MAE / MFE forward outcome grading for BOTH entered and blocked stocks.

Safety Boundaries (AGENTS.md):
  - Strictly PAPER ONLY. Isolated under `.ai-observer/studies/jev-swing/data-lab/`.
  - Never modifies `app/`, `data/`, `.env`, frozen `champion-paper/`, or live order locks.
  - Strictly causal (<= t) signals and forward grading. Never guarantees future returns.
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
LGB_LIB = ROOT_DIR / ".tools" / "jev-integration-libs"
if LGB_LIB.exists() and str(LGB_LIB) not in sys.path:
    sys.path.insert(0, str(LGB_LIB))

from ai_ops import AI_OPS_DIR, compute_book_metrics, step_challenger_book_one_day  # noqa: E402
from champion_paper import CHAMP_INCOMING_DIR, CHAMP_PAPER_DIR, _load_expanded_panel, _load_incoming_updates, _load_theme_lookup  # noqa: E402
from paper_swing import append_daily_bars_to_panel  # noqa: E402
from channel_rotation_study import compute_causal_regression_channel  # noqa: E402
from close_bet_risk_study import (  # noqa: E402
    compute_macro_risk_index,
    compute_stock_overheat_score,
    load_macro_with_oil,
)
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MarketPanel  # noqa: E402
from features import _rolling_max, _rolling_mean, _rolling_min, build_features  # noqa: E402
from regime_switch_study import classify_stable_regime_v2  # noqa: E402
from reversal_channel_test import compute_reversal_channel_state  # noqa: E402
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
DATA_LAB_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "data-lab"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-22-jev-data-lab"

# 1-Month Real-Time Statistical Target Goals (20 trading days)
LIVE_1M_TARGET_DAYS = 20
LIVE_1M_TARGET_CLOSED = 200
LIVE_1M_TARGET_LEDGER = 3000

LAB_SPECS: Dict[str, dict] = {
    # ===================== KR 6 PARALLEL BOOKS =====================
    "LAB_KR_WIDE_SWING": {
        "market": "KR",
        "label": "한국 완화형 스윙 (대형158 · 8슬롯 · 20선돌파)",
        "initial_cash": 30_000_000.0,
        "policy": {
            "stop_loss_pct": 0.07,
            "trailing_stop_pct": 0.08,
            "trailing_activate_pct": 0.08,
            "exit_below_ma20_after_days": 10,
            "max_hold_days": 20,
            "max_positions": 8,
        },
        "overheat_block": 80.0,
        "max_open_gap_pct": 0.05,
        "max_close_chase_pct": 0.06,
        "strategy": "wide_swing",
    },
    "LAB_KR_SURGE_4ENG": {
        "market": "KR",
        "label": "한국 급등초입 4엔진 (전종목543·중소형포함 · 8슬롯 · 흑자+투자경고차단)",
        "initial_cash": 30_000_000.0,
        "policy": {
            "stop_loss_pct": 0.10,
            "trailing_stop_pct": 0.12,
            "trailing_activate_pct": 0.15,
            "exit_below_ma20_after_days": None,
            "max_hold_days": 30,
            "max_positions": 8,
        },
        "overheat_block": 85.0,
        "max_open_gap_pct": 0.06,
        "max_close_chase_pct": 0.07,
        "strategy": "surge_4eng",
    },
    "LAB_KR_R4_CHANNEL": {
        "market": "KR",
        "label": "한국 5상태 추세반전·채널지지 (대형158 · 8슬롯)",
        "initial_cash": 30_000_000.0,
        "policy": {
            "stop_loss_pct": 0.07,
            "trailing_stop_pct": 0.09,
            "trailing_activate_pct": 0.10,
            "exit_below_ma20_after_days": 10,
            "max_hold_days": 20,
            "max_positions": 8,
        },
        "overheat_block": 78.0,
        "max_open_gap_pct": 0.05,
        "max_close_chase_pct": 0.06,
        "strategy": "r4_channel",
    },
    "LAB_KR_ALL543_MOM": {
        "market": "KR",
        "label": "한국 전종목543 모멘텀 (10슬롯 · 10일회전 · 투자경고차단)",
        "initial_cash": 30_000_000.0,
        "policy": {
            "stop_loss_pct": 0.06,
            "trailing_stop_pct": 0.06,
            "trailing_activate_pct": 0.07,
            "exit_below_ma20_after_days": 5,
            "max_hold_days": 10,
            "max_positions": 10,
        },
        "overheat_block": 82.0,
        "max_open_gap_pct": 0.05,
        "max_close_chase_pct": 0.06,
        "strategy": "all_mom",
    },
    "LAB_KR_PULLBACK_DIP": {
        "market": "KR",
        "label": "한국 정배열 눌림목 반등 (대중형309 · 8슬롯 · 12일회전)",
        "initial_cash": 30_000_000.0,
        "policy": {
            "stop_loss_pct": 0.06,
            "trailing_stop_pct": 0.06,
            "trailing_activate_pct": 0.08,
            "exit_below_ma20_after_days": 6,
            "max_hold_days": 12,
            "max_positions": 8,
        },
        "overheat_block": 75.0,
        "max_open_gap_pct": 0.04,
        "max_close_chase_pct": 0.05,
        "strategy": "pullback_dip",
    },
    "LAB_KR_SHORT_SWING": {
        "market": "KR",
        "label": "한국 단기 6일 고속회전 스윙 (대형158 · 10슬롯 · 1달 표본집중)",
        "initial_cash": 30_000_000.0,
        "policy": {
            "stop_loss_pct": 0.04,
            "trailing_stop_pct": 0.04,
            "trailing_activate_pct": 0.05,
            "exit_below_ma20_after_days": 3,
            "max_hold_days": 6,
            "max_positions": 10,
        },
        "overheat_block": 80.0,
        "max_open_gap_pct": 0.04,
        "max_close_chase_pct": 0.05,
        "strategy": "short_swing",
    },
    # ===================== US 6 PARALLEL BOOKS =====================
    "LAB_US_WIDE_SWING": {
        "market": "US",
        "label": "미국 완화형 스윙 (주도284 · 8슬롯 · RS+240선+R4)",
        "initial_cash": 20_000.0,
        "policy": {
            "stop_loss_pct": 0.07,
            "trailing_stop_pct": 0.08,
            "trailing_activate_pct": 0.08,
            "exit_below_ma20_after_days": 10,
            "max_hold_days": 20,
            "max_positions": 8,
        },
        "overheat_block": 80.0,
        "max_open_gap_pct": 0.05,
        "max_close_chase_pct": 0.06,
        "strategy": "wide_swing",
    },
    "LAB_US_SURGE_4ENG": {
        "market": "US",
        "label": "미국 급등초입 4엔진 (주도284 · 8슬롯 · 흑자+급등추격차단)",
        "initial_cash": 20_000.0,
        "policy": {
            "stop_loss_pct": 0.10,
            "trailing_stop_pct": 0.12,
            "trailing_activate_pct": 0.15,
            "exit_below_ma20_after_days": None,
            "max_hold_days": 30,
            "max_positions": 8,
        },
        "overheat_block": 85.0,
        "max_open_gap_pct": 0.06,
        "max_close_chase_pct": 0.07,
        "strategy": "surge_4eng",
    },
    "LAB_US_R4_CHANNEL": {
        "market": "US",
        "label": "미국 5상태 추세반전·채널지지 (주도284 · 8슬롯 · R4)",
        "initial_cash": 20_000.0,
        "policy": {
            "stop_loss_pct": 0.07,
            "trailing_stop_pct": 0.09,
            "trailing_activate_pct": 0.10,
            "exit_below_ma20_after_days": 10,
            "max_hold_days": 20,
            "max_positions": 8,
        },
        "overheat_block": 78.0,
        "max_open_gap_pct": 0.05,
        "max_close_chase_pct": 0.06,
        "strategy": "r4_channel",
    },
    "LAB_US_ALL284_MOM": {
        "market": "US",
        "label": "미국 전종목284 모멘텀 (10슬롯 · 10일회전)",
        "initial_cash": 20_000.0,
        "policy": {
            "stop_loss_pct": 0.06,
            "trailing_stop_pct": 0.06,
            "trailing_activate_pct": 0.07,
            "exit_below_ma20_after_days": 5,
            "max_hold_days": 10,
            "max_positions": 10,
        },
        "overheat_block": 82.0,
        "max_open_gap_pct": 0.05,
        "max_close_chase_pct": 0.06,
        "strategy": "all_mom",
    },
    "LAB_US_PULLBACK_DIP": {
        "market": "US",
        "label": "미국 정배열 눌림목 반등 (284 · 8슬롯 · 12일회전)",
        "initial_cash": 20_000.0,
        "policy": {
            "stop_loss_pct": 0.06,
            "trailing_stop_pct": 0.06,
            "trailing_activate_pct": 0.08,
            "exit_below_ma20_after_days": 6,
            "max_hold_days": 12,
            "max_positions": 8,
        },
        "overheat_block": 75.0,
        "max_open_gap_pct": 0.04,
        "max_close_chase_pct": 0.05,
        "strategy": "pullback_dip",
    },
    "LAB_US_SHORT_SWING": {
        "market": "US",
        "label": "미국 단기 6일 고속회전 스윙 (284 · 10슬롯 · 1달 표본집중)",
        "initial_cash": 20_000.0,
        "policy": {
            "stop_loss_pct": 0.04,
            "trailing_stop_pct": 0.04,
            "trailing_activate_pct": 0.05,
            "exit_below_ma20_after_days": 3,
            "max_hold_days": 6,
            "max_positions": 10,
        },
        "overheat_block": 80.0,
        "max_open_gap_pct": 0.04,
        "max_close_chase_pct": 0.05,
        "strategy": "short_swing",
    },
    "LAB_KR_M1_K5_OR": {
        "market": "KR",
        "label": "한국 #1 위험관리 M1+K5_OR (대형158·흑자·과열<75·거시75·v2방어 · 4.5y +323.8%)",
        "initial_cash": 30_000_000.0,
        "policy": {
            "stop_loss_pct": 0.07,
            "trailing_stop_pct": 0.11,
            "trailing_activate_pct": 0.08,
            "exit_below_ma20_after_days": 15,
            "max_hold_days": 60,
            "max_positions": 3,
        },
        "overheat_block": 75.0,
        "max_open_gap_pct": 0.04,
        "max_close_chase_pct": 0.05,
        "strategy": "kr_m1_k5_or",
    },
    "LAB_US_E1_SPY_PARK": {
        "market": "US",
        "label": "미국 균형 #1 E1 (유휴현금 SPY파킹 + S1 와이드저격 · SL8%/Tr15%/90일)",
        "initial_cash": 20_000.0,
        "idle_cash_park_symbol": "SPY",
        "policy": {
            "stop_loss_pct": 0.08,
            "trailing_stop_pct": 0.15,
            "trailing_activate_pct": 0.12,
            "exit_below_ma20_after_days": None,
            "max_hold_days": 90,
            "max_positions": 3,
        },
        "overheat_block": 75.0,
        "max_open_gap_pct": 0.04,
        "max_close_chase_pct": 0.05,
        "strategy": "e1_spy_park",
    },
}


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _load_ledger_rows(path: Path) -> List[dict]:
    if not path.exists():
        return []
    rows: List[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            continue
    return rows


def _save_ledger_rows(path: Path, rows: List[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""), encoding="utf-8")
    tmp.replace(path)


def _new_lab_book(book_name: str, spec: dict, init_date: str) -> dict:
    ic = float(spec["initial_cash"])
    return {
        "book_name": book_name,
        "label": spec["label"],
        "market": spec["market"],
        "kind": "swing",
        "strategy": spec["strategy"],
        "execution_mode": "close_bet",
        "initial_cash": ic,
        "cash": ic,
        "equity": ic,
        "policy": dict(spec["policy"]),
        "overheat_block": spec.get("overheat_block"),
        "max_open_gap_pct": spec.get("max_open_gap_pct"),
        "max_close_chase_pct": spec.get("max_close_chase_pct"),
        "cash_buffer_pct": 0.0,
        "idle_cash_park_symbol": spec.get("idle_cash_park_symbol"),
        "parked_shares": 0.0,
        "parked_value": 0.0,
        "positions": {},
        "pending_buys": [],
        "pending_sells": {},
        "closed_trades": [],
        "last_blocked_entries": [],
        "equity_history": [{"date": init_date, "equity": ic, "cash": ic, "n_pos": 0}],
        "last_processed_date": init_date,
    }


def _try_load_ai_boosters(market: str) -> Tuple[Optional[object], Optional[object]]:
    """Load latest AI Ops challenger boosters if available, else Champion boosters, else (None, None)."""
    try:
        import lightgbm as lgb
    except Exception:
        return None, None

    ops_state_p = AI_OPS_DIR / "ops_state.json"
    if ops_state_p.exists():
        try:
            st = json.loads(ops_state_p.read_text(encoding="utf-8"))
            am = (st.get("active_models") or {}).get(market) or {}
            mf = am.get("model_files") or {}
            mdir = AI_OPS_DIR / "models"
            if mf.get("h10") and mf.get("h20") and (mdir / mf["h10"]).exists() and (mdir / mf["h20"]).exists():
                return lgb.Booster(model_file=str(mdir / mf["h10"])), lgb.Booster(model_file=str(mdir / mf["h20"]))
        except Exception:
            pass

    champ_p = CHAMP_PAPER_DIR / "state.json"
    if champ_p.exists():
        try:
            st = json.loads(champ_p.read_text(encoding="utf-8"))
            cm = (st.get("models") or {}).get(market) or {}
            mf = cm.get("model_files") or {}
            mdir = CHAMP_PAPER_DIR / "models"
            if mf.get("h10") and mf.get("h20") and (mdir / mf["h10"]).exists() and (mdir / mf["h20"]).exists():
                return lgb.Booster(model_file=str(mdir / mf["h10"])), lgb.Booster(model_file=str(mdir / mf["h20"]))
        except Exception:
            pass
    return None, None


def _compute_causal_engines(panel: MarketPanel, aux: dict) -> Dict[str, np.ndarray]:
    """Strictly-causal 4-engine surge + pullback + momentum + KRX investment-warning guard matrices."""
    c, h, l = panel.close, panel.high, panel.low
    T, N = c.shape

    ma20 = aux["ma20"]
    ma60 = _rolling_mean(c, 60)
    ma120 = _rolling_mean(c, 120)
    h20 = _rolling_max(h, 20)
    h60 = _rolling_max(h, 60)
    l60 = _rolling_min(l, 60)
    h252 = _rolling_max(h, 252)
    h20_prev = np.vstack([np.full((1, N), np.nan), h20[:-1]])
    h60_prev = np.vstack([np.full((1, N), np.nan), h60[:-1]])
    l60_prev = np.vstack([np.full((1, N), np.nan), l60[:-1]])
    vol_r = aux["vol_ratio_20d"]
    rs60 = aux["rs_60d_rank"]

    prev_c = np.vstack([np.full((1, N), np.nan), c[:-1]])
    c5 = np.vstack([np.full((5, N), np.nan), c[:-5]]) if T > 5 else np.full_like(c, np.nan)
    c15 = np.vstack([np.full((15, N), np.nan), c[:-15]]) if T > 15 else np.full_like(c, np.nan)
    c21 = np.vstack([np.full((21, N), np.nan), c[:-21]]) if T > 21 else np.full_like(c, np.nan)
    ret_1d = c / np.where(prev_c > 0, prev_c, np.nan) - 1.0
    ret_5d = c / np.where(c5 > 0, c5, np.nan) - 1.0
    ret_15d = c / np.where(c15 > 0, c15, np.nan) - 1.0
    ret_21d = c / np.where(c21 > 0, c21, np.nan) - 1.0
    h15 = _rolling_max(h, 15)
    l15 = _rolling_min(l, 15)
    hl15 = h15 / np.where(l15 > 0, l15, np.nan) - 1.0

    krx_warn = (
        (np.isfinite(ret_5d) & (ret_5d >= 0.50))
        | (np.isfinite(ret_15d) & (ret_15d >= 0.70))
        | (np.isfinite(hl15) & (hl15 >= 0.95))
        | (np.isfinite(ret_21d) & (ret_21d > 0.35))
    )

    box_w = (h60_prev - l60_prev) / np.where(l60_prev > 0, l60_prev, np.nan)
    e1 = (
        np.isfinite(box_w) & (box_w <= 0.40)
        & np.isfinite(h60_prev) & (c >= h60_prev * 0.97)
        & (vol_r >= 1.30) & (ret_1d > 0.005)
        & np.isfinite(ma60) & (c > ma60)
    )
    pos60 = (c - l60) / np.maximum(h60 - l60, 1e-9)
    min_pos15 = _rolling_min(pos60, 15)
    e2 = (
        np.isfinite(min_pos15) & (min_pos15 <= 0.35)
        & np.isfinite(ma20) & (c > ma20) & (prev_c <= ma20 * 1.01)
        & (vol_r >= 1.25) & (ret_1d > 0.005)
        & np.isfinite(ma120) & (c >= ma120 * 0.92)
    )
    e3 = (
        np.isfinite(rs60) & (rs60 >= 0.80)
        & np.isfinite(ma20) & (c > ma20) & (c <= ma20 * 1.12)
        & np.isfinite(ma60) & (c > ma60)
        & np.isfinite(ma120) & (c > ma120)
        & (vol_r >= 1.35) & (ret_1d > 0.01)
    )
    # Deep drawdown reversal (down >= 30% from 52w high, reclaiming MA20 OR launching with >=1.4x volume after MA20 settle!)
    dd52 = c / np.where(h252 > 0, h252, np.nan) - 1.0
    e4 = (
        np.isfinite(dd52) & (dd52 <= -0.30) & (dd52 >= -0.78)
        & np.isfinite(ma20) & (c > ma20)
        & (
            ((prev_c <= ma20 * 1.01) & (vol_r >= 1.40) & (ret_1d > 0.015))
            | ((c <= ma20 * 1.16) & (vol_r >= 1.40) & (ret_1d >= 0.025))
        )
    )

    # All-universe 20d breakout momentum (strictly causal <= t)
    mom20 = (
        np.isfinite(h20_prev) & (c >= h20_prev * 0.995)
        & np.isfinite(ma60) & (c > ma60)
        & (vol_r >= 1.25) & (ret_1d > 0.008)
    )

    # Pullback dip inside uptrend (down 4%~13% from 20d high, above MA60/MA120, turning green today!)
    dd20 = c / np.where(h20_prev > 0, h20_prev, np.nan) - 1.0
    pullback = (
        np.isfinite(dd20) & (dd20 <= -0.04) & (dd20 >= -0.13)
        & np.isfinite(ma60) & (c >= ma60 * 0.98)
        & np.isfinite(ma120) & (c >= ma120)
        & (ret_1d > 0.006) & (vol_r >= 0.95)
    )

    # Fast-turnover 3~6d short swing (fresh MA20 reclaim OR 5d dip bounce with green momentum)
    short_sw = (
        np.isfinite(ma60) & (c >= ma60 * 0.97)
        & (
            (np.isfinite(ma20) & (c > ma20) & (prev_c <= ma20 * 1.01) & (ret_1d > 0.005))
            | (np.isfinite(ret_5d) & (ret_5d <= -0.03) & (ret_1d > 0.012) & (vol_r >= 1.10))
        )
    )

    return {
        "E1": e1,
        "E2": e2,
        "E3": e3,
        "E4": e4,
        "MOM20": mom20,
        "PULLBACK": pullback,
        "SHORT_SW": short_sw,
        "krx_warn": krx_warn,
        "pos60": pos60 * 100.0,
        "ret_1d": ret_1d,
    }


def precompute_market_lab_context(
    panel: MarketPanel,
    sym_meta: Dict[str, dict],
    macro_raw: Optional[dict] = None,
    use_ai_boosters: bool = True,
) -> dict:
    """Precompute all strictly-causal feature/regime/filter matrices once for fast multi-day stepping."""
    features, aux = build_features(panel)
    states_v2, size_v2, _ = classify_stable_regime_v2(panel, aux)
    rev_st = compute_reversal_channel_state(panel.dates, panel.bench_close)
    oh_mat = compute_stock_overheat_score(panel, aux)["overheat_score"]

    macro_sc = np.full(panel.n_days, 35.0, dtype=np.float64)
    try:
        mraw = macro_raw if macro_raw is not None else load_macro_with_oil()
        if mraw:
            macro_sc = compute_macro_risk_index(panel, mraw)["macro_risk_score"]
    except Exception:
        pass

    prof_mat = np.ones((panel.n_days, panel.n_symbols), dtype=bool)
    try:
        fp = build_causal_fundamental_panel(panel, load_fundamentals(panel.market))
        prof_mat = (fp["has_fund"] <= 0.5) | (fp["op_profitable"] >= 0.5)
    except Exception:
        pass

    ma120 = _rolling_mean(panel.close, 120)
    ma240 = _rolling_mean(panel.close, 240)
    ch60 = compute_causal_regression_channel(panel.close, window=60, k_up=1.35, k_dn=1.15)
    engines = _compute_causal_engines(panel, aux)
    rs_rule = score_rule_momentum(panel, aux, use_regime=False)
    abs_g = build_absolute_momentum_guard(panel, features, aux)

    b10, b20 = _try_load_ai_boosters(panel.market) if use_ai_boosters else (None, None)
    theme_map = _load_theme_lookup(panel.market, sym_meta)
    news_map: Dict[str, dict] = {}
    try:
        from news_catalyst import load_cached_news_map

        news_map = load_cached_news_map(panel.market)
    except Exception:
        news_map = {}

    if panel.market == "KR":
        allow_158 = np.array([sym_meta.get(s, {}).get("tier") == "대형우량주" for s in panel.symbols], dtype=bool)
        allow_309 = np.array([sym_meta.get(s, {}).get("tier") in ("대형우량주", "중형주") for s in panel.symbols], dtype=bool)
        if not np.any(allow_158):
            allow_158 = np.ones(panel.n_symbols, dtype=bool)
        if not np.any(allow_309):
            allow_309 = np.ones(panel.n_symbols, dtype=bool)
    else:
        allow_158 = np.ones(panel.n_symbols, dtype=bool)
        allow_309 = np.ones(panel.n_symbols, dtype=bool)

    return {
        "panel": panel,
        "sym_meta": sym_meta,
        "features": features,
        "aux": aux,
        "states_v2": states_v2,
        "size_v2": size_v2,
        "rev_st": rev_st,
        "oh_mat": oh_mat,
        "macro_sc": macro_sc,
        "prof_mat": prof_mat,
        "ma120": ma120,
        "ma240": ma240,
        "ch60": ch60,
        "engines": engines,
        "rs_rule": rs_rule,
        "abs_g": abs_g,
        "b10": b10,
        "b20": b20,
        "theme_map": theme_map,
        "news_map": news_map,
        "allow_158": allow_158,
        "allow_309": allow_309,
    }


def _score_day_ai(ctx: dict, t: int) -> Tuple[np.ndarray, np.ndarray]:
    panel: MarketPanel = ctx["panel"]
    N = panel.n_symbols
    ens_p = np.full(N, np.nan, dtype=np.float64)
    ens_r = np.full(N, 0.5, dtype=np.float64)
    b10, b20 = ctx["b10"], ctx["b20"]
    if b10 is not None and b20 is not None:
        x_t = ctx["features"][t]
        ok = np.all(np.isfinite(x_t), axis=-1)
        if np.any(ok):
            p10 = b10.predict(x_t[ok])
            p20 = b20.predict(x_t[ok])
            ens_p[ok] = 0.50 * p10 + 0.50 * p20
            cnt = int(np.sum(ok))
            if cnt >= 2 and float(np.std(ens_p[ok])) > 1e-6:
                order = np.argsort(ens_p[ok])
                rk = np.empty(cnt, dtype=np.float64)
                rk[order] = np.linspace(0.0, 1.0, cnt)
                ens_r[ok] = rk
            else:
                rs = ctx["aux"]["rs_60d_rank"][t]
                ens_r[ok] = np.where(np.isfinite(rs[ok]), rs[ok], 0.5)
    else:
        rs = ctx["aux"]["rs_60d_rank"][t]
        ens_r = np.where(np.isfinite(rs), rs, 0.5)
        ens_p = (ens_r - 0.5) * 0.04
    return ens_p, ens_r


def generate_day_lab_signals_and_ledger(
    ctx: dict,
    t: int,
    origin: str = "live_forward",
) -> Tuple[Dict[str, List[dict]], Dict[str, float], List[dict]]:
    """Generate causal candidate lists for all 6 books of a market AND raw Decision Ledger rows at bar `t`."""
    panel: MarketPanel = ctx["panel"]
    market = panel.market
    dt = panel.dates[t]
    sym_meta = ctx["sym_meta"]
    aux = ctx["aux"]
    N = panel.n_symbols

    reg_v2 = str(ctx["states_v2"][t])
    sz_v2 = float(ctx["size_v2"][t])
    r4_state = str(ctx["rev_st"]["states"][t])
    macro_v = float(ctx["macro_sc"][t]) if np.isfinite(ctx["macro_sc"][t]) else 35.0
    oh_row = ctx["oh_mat"][t]
    prof_row = ctx["prof_mat"][t]
    ma20_row = aux["ma20"][t]
    ma120_row = ctx["ma120"][t]
    ma240_row = ctx["ma240"][t]
    ch_z = ctx["ch60"]["z"][t]
    ch_sl = ctx["ch60"]["slope"][t]
    ch_w = ctx["ch60"]["width"][t]
    vol_r = aux["vol_ratio_20d"][t]
    rs60 = aux["rs_60d_rank"][t]
    eng_m = ctx["engines"]
    pos60_row = eng_m["pos60"][t]
    ret1_row = eng_m["ret_1d"][t]
    krx_warn = eng_m["krx_warn"][t]
    ens_p, ens_r = _score_day_ai(ctx, t)

    prev_c = panel.close[t - 1] if t > 0 else np.full(N, np.nan)
    c_t = panel.close[t]
    cross_ma20 = np.isfinite(ma20_row) & (c_t > ma20_row) & np.isfinite(prev_c) & (prev_c <= ma20_row * 1.015)

    macro_block = macro_v >= 78.0
    dn_rev = r4_state == "DOWN_REVERSAL"
    up_rev = r4_state == "UP_REVERSAL"
    bear_trap = (reg_v2 == "BEAR") and (r4_state == "TRAPPED_RESISTANCE")

    sz_wide = 0.0 if (dn_rev or macro_block) else (0.90 if up_rev else max(0.55, sz_v2))
    sz_surge = 0.0 if (dn_rev or macro_block) else (0.95 if up_rev else max(0.55, sz_v2))
    sz_r4 = 0.0 if (dn_rev or bear_trap or macro_block) else (1.00 if up_rev else (0.80 if r4_state == "HELD_SUPPORT" else max(0.55, sz_v2)))
    sz_fast = 0.0 if macro_block else (0.95 if up_rev else (0.45 if dn_rev else max(0.65, sz_v2)))

    book_names = (
        (
            "LAB_KR_WIDE_SWING",
            "LAB_KR_SURGE_4ENG",
            "LAB_KR_R4_CHANNEL",
            "LAB_KR_ALL543_MOM",
            "LAB_KR_PULLBACK_DIP",
            "LAB_KR_SHORT_SWING",
            "LAB_KR_M1_K5_OR",
        )
        if market == "KR"
        else (
            "LAB_US_WIDE_SWING",
            "LAB_US_SURGE_4ENG",
            "LAB_US_R4_CHANNEL",
            "LAB_US_ALL284_MOM",
            "LAB_US_PULLBACK_DIP",
            "LAB_US_SHORT_SWING",
            "LAB_US_E1_SPY_PARK",
        )
    )
    sz_kr_m1 = 0.0 if macro_v >= 75.0 else (min(sz_v2, 0.50) if macro_v >= 55.0 else sz_v2)
    sz_e1 = 0.0 if (dn_rev or macro_block) else (max(sz_v2, 0.75) if up_rev else sz_v2)
    book_sizes = {
        book_names[0]: sz_wide,
        book_names[1]: sz_surge,
        book_names[2]: sz_r4,
        book_names[3]: sz_fast,
        book_names[4]: sz_wide,
        book_names[5]: sz_fast,
    }
    if market == "KR":
        book_sizes["LAB_KR_M1_K5_OR"] = sz_kr_m1
    else:
        book_sizes["LAB_US_E1_SPY_PARK"] = sz_e1
    book_cands: Dict[str, List[dict]] = {bn: [] for bn in book_names}

    if market == "US":
        us_chart = (
            np.isfinite(ctx["rs_rule"][t]) & (ctx["rs_rule"][t] > 0)
            & ctx["abs_g"][t]
            & ((~np.isfinite(ma240_row)) | (c_t >= ma240_row))
        )
        inpool_rk = np.full(N, 0.5, dtype=np.float64)
        pool_m = us_chart & prof_row & np.isfinite(ens_p)
        cnt_p = int(np.sum(pool_m))
        if cnt_p >= 2:
            ord_p = np.argsort(ens_p[pool_m])
            rr = np.empty(cnt_p, dtype=np.float64)
            rr[ord_p] = np.linspace(0.0, 1.0, cnt_p)
            inpool_rk[pool_m] = rr
        elif cnt_p == 1:
            inpool_rk[pool_m] = 1.0
    else:
        us_chart = np.zeros(N, dtype=bool)
        inpool_rk = ens_r

    ledger_entries: List[dict] = []
    allow_158 = ctx["allow_158"]
    allow_309 = ctx["allow_309"]

    for j in range(N):
        lc = float(c_t[j])
        if not (np.isfinite(lc) and lc > 0.0):
            continue
        sym = panel.symbols[j]
        m = sym_meta.get(sym, {})
        oh_v = float(oh_row[j]) if np.isfinite(oh_row[j]) else 50.0
        rs_v = float(rs60[j]) if np.isfinite(rs60[j]) else 0.5
        vr_v = float(vol_r[j]) if np.isfinite(vol_r[j]) else 1.0
        p60_v = float(pos60_row[j]) if np.isfinite(pos60_row[j]) else 50.0
        r1_v = float(ret1_row[j]) if np.isfinite(ret1_row[j]) else 0.0
        ai_p_pct = round(float(ens_p[j]) * 100.0, 2) if np.isfinite(ens_p[j]) else 0.0
        ai_r_pct = round(float(ens_r[j]) * 100.0, 1)
        is_prof = bool(prof_row[j])
        is_kw = bool(krx_warn[j])

        engs: List[str] = []
        if market == "KR":
            up120 = (not np.isfinite(ma120_row[j])) or (lc >= float(ma120_row[j]) * 0.96)
            wide_hit = bool(allow_158[j] and up120 and cross_ma20[j] and vr_v >= 1.10 and r1_v > 0.003 and p60_v <= 72.0)
            if wide_hit:
                engs.append("WIDE_20MA")
        else:
            wide_hit = bool(
                us_chart[j]
                or (rs_v >= 0.65 and ((not np.isfinite(ma240_row[j])) or lc >= float(ma240_row[j])) and cross_ma20[j] and vr_v >= 1.15 and r1_v > 0.005)
            )
            if wide_hit:
                engs.append("RS_MA240")

        surge_hits = [ek for ek in ("E1", "E2", "E3", "E4") if bool(eng_m[ek][t, j])]
        surge_hit = bool(surge_hits)  # Include all 543 KR (대형+중형+중소형) & 284 US!
        engs.extend(surge_hits)

        ch_hit = bool(
            allow_158[j]
            and np.isfinite(ch_sl[j]) and float(ch_sl[j]) > 0.0003
            and np.isfinite(ch_w[j]) and float(ch_w[j]) >= 0.08
            and np.isfinite(ch_z[j]) and float(ch_z[j]) <= -0.50
            and r1_v >= 0.0
            and ((not np.isfinite(ma120_row[j])) or lc >= float(ma120_row[j]) * 0.96)
            and (market == "KR" or (not np.isfinite(ma240_row[j])) or lc >= float(ma240_row[j]))
        )
        if ch_hit:
            engs.append("CH_SUP")

        mom_hit = bool(eng_m["MOM20"][t, j])
        if mom_hit:
            engs.append("MOM20")

        pb_hit = bool(allow_309[j] and eng_m["PULLBACK"][t, j] and (market == "KR" or (not np.isfinite(ma240_row[j])) or lc >= float(ma240_row[j])))
        if pb_hit:
            engs.append("PULLBACK")

        short_hit = bool(allow_158[j] and eng_m["SHORT_SW"][t, j])
        if short_hit:
            engs.append("SHORT_SW")

        if not engs:
            continue

        pass_books: List[str] = []
        block_reason = ""
        if not is_prof:
            block_reason = "BLOCKED_PROFIT"
        elif is_kw:
            block_reason = "BLOCKED_KRX_WARN"
        else:
            def _push(idx_b: int, score_v: float, r_txt: str) -> None:
                bn = book_names[idx_b]
                book_cands[bn].append({
                    "symbol": sym, "name": m.get("name", sym), "last_close": round(lc, 2),
                    "score": round(score_v, 4), "rs60_rank": round(rs_v * 100.0, 1),
                    "overheat_score": round(oh_v, 1), "engines": engs,
                    "rationale": [r_txt],
                })
                pass_books.append(bn)

            # 0: WIDE_SWING
            if wide_hit:
                if sz_wide <= 0.0:
                    block_reason = block_reason or "BLOCKED_REGIME"
                elif oh_v >= float(LAB_SPECS[book_names[0]]["overheat_block"]):
                    block_reason = block_reason or "BLOCKED_OVERHEAT"
                elif (market == "KR" and (ai_p_pct <= 0.0 and ai_r_pct < 45.0)) or (market == "US" and float(inpool_rk[j]) < 0.40):
                    block_reason = block_reason or "BLOCKED_AI"
                else:
                    sc = 0.50 * (float(inpool_rk[j]) if market == "US" else float(ens_r[j])) + 0.35 * rs_v + 0.15 * (1.0 - oh_v / 100.0)
                    _push(0, sc, f"완화스윙({','.join(engs)}) · RS {rs_v*100:.0f}% · 과열 {oh_v:.0f}")

            # 1: SURGE_4ENG
            if surge_hit:
                if sz_surge <= 0.0:
                    block_reason = block_reason or "BLOCKED_REGIME"
                elif oh_v >= float(LAB_SPECS[book_names[1]]["overheat_block"]):
                    block_reason = block_reason or "BLOCKED_OVERHEAT"
                else:
                    sc = 0.40 * min(1.0, len(surge_hits) / 2.0) + 0.35 * rs_v + 0.25 * float(ens_r[j])
                    _push(1, sc, f"급등초입({','.join(surge_hits)}) · 거래량 {vr_v:.1f}x")

            # 2: R4_CHANNEL
            if ch_hit or (up_rev and wide_hit):
                if sz_r4 <= 0.0:
                    block_reason = block_reason or "BLOCKED_REGIME"
                elif oh_v >= float(LAB_SPECS[book_names[2]]["overheat_block"]):
                    block_reason = block_reason or "BLOCKED_OVERHEAT"
                else:
                    z_b = max(0.0, min(1.0, (-float(ch_z[j])) / 2.0)) if np.isfinite(ch_z[j]) else 0.5
                    sc = 0.45 * z_b + 0.35 * float(ens_r[j]) + 0.20 * rs_v
                    _push(2, sc, f"R4채널({r4_state} · z={float(ch_z[j]) if np.isfinite(ch_z[j]) else 0:.2f})")

            # 3: ALL_MOM (All 543 KR / 284 US momentum breakout!)
            if mom_hit:
                if sz_fast <= 0.0:
                    block_reason = block_reason or "BLOCKED_REGIME"
                elif oh_v >= float(LAB_SPECS[book_names[3]]["overheat_block"]):
                    block_reason = block_reason or "BLOCKED_OVERHEAT"
                else:
                    sc = 0.45 * rs_v + 0.35 * float(ens_r[j]) + 0.20 * min(1.0, vr_v / 3.0)
                    _push(3, sc, f"전종목모멘텀(20일돌파) · 거래량 {vr_v:.1f}x · RS {rs_v*100:.0f}%")

            # 4: PULLBACK_DIP (Uptrend dip rebound!)
            if pb_hit:
                if sz_wide <= 0.0:
                    block_reason = block_reason or "BLOCKED_REGIME"
                elif oh_v >= float(LAB_SPECS[book_names[4]]["overheat_block"]):
                    block_reason = block_reason or "BLOCKED_OVERHEAT"
                else:
                    sc = 0.40 * float(ens_r[j]) + 0.35 * rs_v + 0.25 * (1.0 - oh_v / 100.0)
                    _push(4, sc, f"정배열눌림목반등 · RS {rs_v*100:.0f}% · 과열 {oh_v:.0f}")

            # 5: SHORT_SWING (Fast 3~6d turnover for rapid 1-month real-time validation!)
            if short_hit:
                if sz_fast <= 0.0:
                    block_reason = block_reason or "BLOCKED_REGIME"
                elif oh_v >= float(LAB_SPECS[book_names[5]]["overheat_block"]):
                    block_reason = block_reason or "BLOCKED_OVERHEAT"
                else:
                    sc = 0.45 * float(ens_r[j]) + 0.35 * rs_v + 0.20 * min(1.0, vr_v / 2.5)
                    _push(5, sc, f"단기6일고속회전 · 거래량 {vr_v:.1f}x · 과열 {oh_v:.0f}")

            # 6 (KR): M1+K5_OR (KR #1 Risk-Managed Close-Bet, 4.5y Adv +323.8%, MDD -14.9%)
            if market == "KR" and wide_hit and sz_kr_m1 > 0.0:
                if oh_v < float(LAB_SPECS["LAB_KR_M1_K5_OR"]["overheat_block"]) and (ai_p_pct > 0.0 or float(ens_r[j]) >= 0.55):
                    sc_m1 = 0.55 * float(ens_r[j]) + 0.45 * rs_v
                    _push(6, sc_m1, f"한국#1 M1+K5_OR(위험관리) · AI상위 {100.0 - ai_r_pct:.0f}% · RS {rs_v*100:.0f}%")

            # 6 (US): E1_SPY_PARK (64% Sniper S1 + Idle-Cash SPY Parking, 4.5y +224.1%)
            if market == "US" and bool(us_chart[j]) and sz_e1 > 0.0:
                if oh_v < float(LAB_SPECS["LAB_US_E1_SPY_PARK"]["overheat_block"]) and ai_p_pct > 0.0 and float(ens_r[j]) >= 0.70:
                    sc_e1 = 0.55 * float(ens_r[j]) + 0.45 * rs_v
                    _push(6, sc_e1, f"E1저격(SPY파킹) · AI상위 {100.0 - ai_r_pct:.0f}% · RS {rs_v*100:.0f}%")

        decision = "SCHEDULED_LAB" if pass_books else (block_reason or "WATCH_ONLY")
        n_info = (ctx.get("news_map") or {}).get(sym) if origin == "live_forward" else None
        ledger_entries.append({
            "id": f"{market}:{dt}:{sym}",
            "origin": origin,
            "market": market,
            "date": dt,
            "symbol": sym,
            "name": m.get("name", sym),
            "exchange": m.get("exchange", market),
            "theme": ctx["theme_map"].get(sym, "기타·업종일반"),
            "engines": engs,
            "decision": decision,
            "scheduled_books": pass_books,
            "books_entered": [],
            "ref_close": round(lc, 2),
            "regime_v2": reg_v2,
            "r4_state": r4_state,
            "macro_risk": round(macro_v, 1),
            "overheat_score": round(oh_v, 1),
            "ai_pred_pct": ai_p_pct,
            "ai_rank_pct": ai_r_pct,
            "rs60_rank_pct": round(rs_v * 100.0, 1),
            "pos60_pct": round(p60_v, 1),
            "vol_ratio": round(vr_v, 2),
            "profitable": is_prof,
            "news_score": (n_info.get("news_score") if n_info else None),
            "bad_news_block": (bool(n_info.get("bad_news_block")) if n_info else False),
            "ret_5d_pct": None,
            "ret_10d_pct": None,
            "ret_20d_pct": None,
            "mae_10d_pct": None,
            "mfe_10d_pct": None,
            "graded_5d": False,
            "graded_10d": False,
            "graded_20d": False,
        })

    for bn in book_names:
        book_cands[bn].sort(key=lambda x: (-x["score"], -x["rs60_rank"], x["symbol"]))
        book_cands[bn] = book_cands[bn][:12]

    return book_cands, book_sizes, ledger_entries


def grade_ledger_outcomes(rows: List[dict], panels_by_market: Dict[str, MarketPanel]) -> int:
    """Strictly causal forward outcome grading: grades 5d/10d/20d/MAE/MFE ONLY when those dates exist."""
    date_index = {mk: {d: i for i, d in enumerate(p.dates)} for mk, p in panels_by_market.items()}
    sym_index = {mk: {s: j for j, s in enumerate(p.symbols)} for mk, p in panels_by_market.items()}

    updated = 0
    for r in rows:
        if r.get("graded_20d"):
            continue
        mk = r.get("market")
        if mk not in panels_by_market:
            continue
        p = panels_by_market[mk]
        t = date_index[mk].get(r.get("date"))
        j = sym_index[mk].get(r.get("symbol"))
        if t is None or j is None:
            continue
        ref = float(r.get("ref_close") or 0.0)
        if ref <= 0.0:
            continue

        changed = False
        if not r.get("graded_5d") and t + 5 < p.n_days:
            c5 = float(p.close[t + 5, j])
            if np.isfinite(c5) and c5 > 0.0:
                r["ret_5d_pct"] = round((c5 / ref - 1.0) * 100.0, 2)
                r["graded_5d"] = True
                changed = True
        if not r.get("graded_10d") and t + 10 < p.n_days:
            c10 = float(p.close[t + 10, j])
            lo_sl = p.low[t + 1 : t + 11, j]
            hi_sl = p.high[t + 1 : t + 11, j]
            if np.isfinite(c10) and c10 > 0.0:
                r["ret_10d_pct"] = round((c10 / ref - 1.0) * 100.0, 2)
                if np.any(np.isfinite(lo_sl)):
                    r["mae_10d_pct"] = round((float(np.nanmin(lo_sl)) / ref - 1.0) * 100.0, 2)
                if np.any(np.isfinite(hi_sl)):
                    r["mfe_10d_pct"] = round((float(np.nanmax(hi_sl)) / ref - 1.0) * 100.0, 2)
                r["graded_10d"] = True
                changed = True
        if not r.get("graded_20d") and t + 20 < p.n_days:
            c20 = float(p.close[t + 20, j])
            if np.isfinite(c20) and c20 > 0.0:
                r["ret_20d_pct"] = round((c20 / ref - 1.0) * 100.0, 2)
                r["graded_20d"] = True
                changed = True
        if changed:
            updated += 1
    return updated


def summarize_ledger(rows: List[dict]) -> dict:
    """Compute filter-attribution summary grouped by origin, market, and decision."""
    by_group: Dict[str, List[dict]] = {}
    for r in rows:
        key = f"{r.get('origin','live_forward')}|{r.get('market','')}|{r.get('decision','')}"
        by_group.setdefault(key, []).append(r)

    summary_rows = []
    for key, grp in sorted(by_group.items()):
        origin, mk, dec = key.split("|", 2)
        r5 = [float(x["ret_5d_pct"]) for x in grp if x.get("ret_5d_pct") is not None]
        r10 = [float(x["ret_10d_pct"]) for x in grp if x.get("ret_10d_pct") is not None]
        r20 = [float(x["ret_20d_pct"]) for x in grp if x.get("ret_20d_pct") is not None]
        mae = [float(x["mae_10d_pct"]) for x in grp if x.get("mae_10d_pct") is not None]
        mfe = [float(x["mfe_10d_pct"]) for x in grp if x.get("mfe_10d_pct") is not None]
        summary_rows.append({
            "origin": origin,
            "market": mk,
            "decision": dec,
            "count": len(grp),
            "graded_5d": len(r5),
            "avg_5d_pct": round(float(np.mean(r5)), 2) if r5 else None,
            "win_5d_pct": round(float(np.mean([v > 0 for v in r5])) * 100.0, 1) if r5 else None,
            "graded_10d": len(r10),
            "avg_10d_pct": round(float(np.mean(r10)), 2) if r10 else None,
            "win_10d_pct": round(float(np.mean([v > 0 for v in r10])) * 100.0, 1) if r10 else None,
            "avg_mae_10d_pct": round(float(np.mean(mae)), 2) if mae else None,
            "avg_mfe_10d_pct": round(float(np.mean(mfe)), 2) if mfe else None,
            "graded_20d": len(r20),
            "avg_20d_pct": round(float(np.mean(r20)), 2) if r20 else None,
        })

    return {
        "updated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "total_records": len(rows),
        "live_forward_records": sum(1 for r in rows if r.get("origin") == "live_forward"),
        "causal_warmup_records": sum(1 for r in rows if r.get("origin") == "causal_warmup"),
        "groups": summary_rows,
    }


def _bars_today_dict(panel: MarketPanel, aux: dict, t: int) -> Dict[str, dict]:
    out = {
        sym: {
            "open": float(panel.open[t, j]),
            "high": float(panel.high[t, j]),
            "low": float(panel.low[t, j]),
            "close": float(panel.close[t, j]),
            "volume": float(panel.volume[t, j]),
            "ma20": (float(aux["ma20"][t, j]) if np.isfinite(aux["ma20"][t, j]) else None),
        }
        for j, sym in enumerate(panel.symbols)
    }
    if panel.market == "US" and "SPY" not in out and np.isfinite(panel.bench_close[t]) and float(panel.bench_close[t]) > 0.0:
        out["SPY"] = {
            "open": float(panel.bench_open[t]),
            "high": float(panel.bench_high[t]),
            "low": float(panel.bench_low[t]),
            "close": float(panel.bench_close[t]),
            "volume": max(1.0, float(panel.bench_volume[t]) if np.isfinite(panel.bench_volume[t]) else 1_000_000.0),
            "ma20": None,
        }
    return out


def _run_books_over_indices(
    state: dict,
    ledger_rows: List[dict],
    ledger_by_id: Dict[str, dict],
    markets: Tuple[str, ...],
    panels_map: Dict[str, Tuple[MarketPanel, Dict[str, dict]]],
    use_ai_boosters: bool,
    warmup_days: int,
    origin_mode: str,
) -> Tuple[Dict[str, int], int]:
    """Core chronological stepping loop shared by clean live forward lab and causal warmup baseline."""
    stepped_days: Dict[str, int] = {}
    new_ledger_added = 0

    for mk in markets:
        panel, sym_meta = panels_map[mk]
        ctx = precompute_market_lab_context(panel, sym_meta, use_ai_boosters=use_ai_boosters)
        mk_books = [bn for bn, sp in LAB_SPECS.items() if sp["market"] == mk]

        missing_books = [bn for bn in mk_books if bn not in state["books"]]
        if missing_books:
            start_idx = max(125, panel.n_days - 1 - max(0, int(warmup_days)))
            init_date = panel.dates[start_idx]
            for bn in missing_books:
                state["books"][bn] = _new_lab_book(bn, LAB_SPECS[bn], init_date)
            cands0, _, led0 = generate_day_lab_signals_and_ledger(ctx, start_idx, origin=origin_mode)
            for bn in missing_books:
                state["books"][bn]["pending_buys"] = cands0[bn]
            for r in led0:
                if r["id"] not in ledger_by_id:
                    ledger_by_id[r["id"]] = r
                    ledger_rows.append(r)
                    new_ledger_added += 1

        last_proc = min(str(state["books"][bn].get("last_processed_date") or "") for bn in mk_books)
        step_indices = [i for i, d in enumerate(panel.dates) if d > last_proc]
        stepped_days[mk] = len(step_indices)

        for t in step_indices:
            dt = panel.dates[t]
            bars_today = _bars_today_dict(panel, ctx["aux"], t)
            oh_today = {
                panel.symbols[j]: float(ctx["oh_mat"][t, j])
                for j in range(panel.n_symbols)
                if np.isfinite(ctx["oh_mat"][t, j])
            }
            next_cands, book_sizes, led_today = generate_day_lab_signals_and_ledger(ctx, t, origin=origin_mode)
            prev_dt = panel.dates[t - 1] if t > 0 else ""

            for bn in mk_books:
                book = state["books"][bn]
                if str(book.get("last_processed_date") or "") >= dt:
                    continue
                prev_pos_syms = set(book["positions"].keys())
                prev_closed_n = len(book["closed_trades"])
                step_challenger_book_one_day(
                    book=book,
                    trade_date=dt,
                    bars_today=bars_today,
                    next_day_candidates=next_cands[bn],
                    entry_size_mult=book_sizes[bn],
                    overheat_today=oh_today,
                )
                for tr in book["closed_trades"][prev_closed_n:]:
                    tr["origin"] = origin_mode
                if prev_dt:
                    new_pos_syms = set(book["positions"].keys()) - prev_pos_syms
                    for s in new_pos_syms:
                        rec = ledger_by_id.get(f"{mk}:{prev_dt}:{s}")
                        if rec is not None:
                            if bn not in rec["books_entered"]:
                                rec["books_entered"].append(bn)
                            rec["decision"] = "ENTERED_LAB"
                    for blk in book.get("last_blocked_entries") or []:
                        rec = ledger_by_id.get(f"{mk}:{prev_dt}:{blk['symbol']}")
                        if rec is not None and rec["decision"] == "SCHEDULED_LAB":
                            rec["decision"] = "BLOCKED_GAP_CHASE"

            for r in led_today:
                if r["id"] not in ledger_by_id:
                    ledger_by_id[r["id"]] = r
                    ledger_rows.append(r)
                    new_ledger_added += 1

        state["market_meta"][mk] = {
            "as_of_date": panel.dates[-1],
            "n_symbols": panel.n_symbols,
            "last_r4_state": str(ctx["rev_st"]["states"][-1]),
            "last_regime_v2": str(ctx["states_v2"][-1]),
        }

    return stepped_days, new_ledger_added


def _load_panel_with_incoming(market: str, incoming_dir: Optional[Path] = CHAMP_INCOMING_DIR) -> Tuple[MarketPanel, Dict[str, dict]]:
    panel, sym_meta = _load_expanded_panel(market)
    if incoming_dir and incoming_dir.exists():
        try:
            inc = _load_incoming_updates(market, panel.dates[-1], incoming_dir)
            if inc:
                panel = append_daily_bars_to_panel(panel, inc)
        except Exception:
            pass
    return panel, sym_meta


def run_causal_warmup_baseline(
    lab_dir: Path = DATA_LAB_DIR,
    warmup_days: int = 250,
    markets: Tuple[str, ...] = ("KR", "US"),
    incoming_dir: Optional[Path] = CHAMP_INCOMING_DIR,
    panels_override: Optional[Dict[str, Tuple[MarketPanel, Dict[str, dict]]]] = None,
    use_ai_boosters: bool = True,
    write_report: bool = True,
) -> dict:
    """Build isolated 250d (1-year) strictly-causal warmup baseline without touching live_forward state."""
    lab_dir.mkdir(parents=True, exist_ok=True)
    panels_map = {
        mk: (panels_override[mk] if (panels_override and mk in panels_override) else _load_panel_with_incoming(mk, incoming_dir))
        for mk in markets
    }
    state = {
        "schema_version": 2,
        "mode": "PAPER_DATA_LAB_CAUSAL_WARMUP",
        "warmup_days": int(warmup_days),
        "created_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "books": {},
        "market_meta": {},
    }
    ledger_rows: List[dict] = []
    ledger_by_id: Dict[str, dict] = {}
    stepped_days, added = _run_books_over_indices(
        state, ledger_rows, ledger_by_id, markets, panels_map, use_ai_boosters, warmup_days=int(warmup_days), origin_mode="causal_warmup"
    )
    graded_now = grade_ledger_outcomes(ledger_rows, {mk: panels_map[mk][0] for mk in markets})
    summary = summarize_ledger(ledger_rows)
    book_metrics = {bn: compute_book_metrics(b) for bn, b in state["books"].items()}
    state["book_metrics"] = book_metrics
    state["updated_at_kst"] = datetime.now(KST).isoformat(timespec="seconds")

    # Save compact warmup baseline (keep daily live catchup fast by separating warmup files!)
    compact_state = {
        "schema_version": state["schema_version"],
        "mode": state["mode"],
        "warmup_days": state["warmup_days"],
        "updated_at_kst": state["updated_at_kst"],
        "market_meta": state["market_meta"],
        "book_metrics": book_metrics,
        "total_open_positions": sum(len(b.get("positions") or {}) for b in state["books"].values()),
        "total_closed_trades": sum(len(b.get("closed_trades") or []) for b in state["books"].values()),
    }
    _atomic_write_json(lab_dir / "warmup_baseline.json", compact_state)
    _save_ledger_rows(lab_dir / "warmup_ledger.jsonl", ledger_rows)
    _atomic_write_json(lab_dir / "warmup_summary.json", summary)
    if write_report:
        _write_data_lab_report(lab_dir, OUT_REPORT_DIR / "report.md")

    return {
        "ok": True,
        "warmup_days": int(warmup_days),
        "stepped_days": stepped_days,
        "total_ledger_records": len(ledger_rows),
        "graded_outcomes": graded_now,
        "total_open_positions": compact_state["total_open_positions"],
        "total_closed_trades": compact_state["total_closed_trades"],
        "book_metrics": book_metrics,
        "warmup_summary": summary,
    }


def run_data_lab(
    lab_dir: Path = DATA_LAB_DIR,
    markets: Tuple[str, ...] = ("KR", "US"),
    warmup_days: int = 0,
    reset_live: bool = False,
    incoming_dir: Optional[Path] = CHAMP_INCOMING_DIR,
    panels_override: Optional[Dict[str, Tuple[MarketPanel, Dict[str, dict]]]] = None,
    use_ai_boosters: bool = True,
) -> dict:
    """Initialize (if needed) and idempotently step all 12 live_forward Data-Lab books + Decision Ledger."""
    lab_dir.mkdir(parents=True, exist_ok=True)
    state_path = lab_dir / "lab_state.json"
    ledger_path = lab_dir / "decision_ledger.jsonl"
    summary_path = lab_dir / "ledger_summary.json"

    panels_map = {
        mk: (panels_override[mk] if (panels_override and mk in panels_override) else _load_panel_with_incoming(mk, incoming_dir))
        for mk in markets
    }

    if reset_live or not state_path.exists():
        state = {
            "schema_version": 2,
            "mode": "PAPER_DATA_LAB_LIVE_FORWARD",
            "created_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
            "live_start_dates": {mk: panels_map[mk][0].dates[-1] for mk in markets},
            "books": {},
            "market_meta": {},
        }
        ledger_rows: List[dict] = []
    else:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state.setdefault("live_start_dates", {mk: panels_map[mk][0].dates[-1] for mk in markets})
        ledger_rows = _load_ledger_rows(ledger_path)

    ledger_by_id = {r["id"]: r for r in ledger_rows if "id" in r}
    origin_mode = "causal_warmup" if warmup_days > 0 else "live_forward"
    stepped_days, new_ledger_added = _run_books_over_indices(
        state, ledger_rows, ledger_by_id, markets, panels_map, use_ai_boosters, warmup_days=int(warmup_days), origin_mode=origin_mode
    )

    graded_now = grade_ledger_outcomes(ledger_rows, {mk: panels_map[mk][0] for mk in markets})
    summary = summarize_ledger(ledger_rows)
    book_metrics = {bn: compute_book_metrics(b) for bn, b in state["books"].items()}
    state["book_metrics"] = book_metrics
    state["updated_at_kst"] = datetime.now(KST).isoformat(timespec="seconds")

    _atomic_write_json(state_path, state)
    _save_ledger_rows(ledger_path, ledger_rows)
    _atomic_write_json(summary_path, summary)

    total_closed = sum(len(b.get("closed_trades") or []) for b in state["books"].values())
    total_open = sum(len(b.get("positions") or {}) for b in state["books"].values())
    return {
        "ok": True,
        "stepped_days": stepped_days,
        "new_ledger_added": new_ledger_added,
        "graded_outcomes": graded_now,
        "total_ledger_records": len(ledger_rows),
        "total_open_positions": total_open,
        "total_closed_trades": total_closed,
        "book_metrics": book_metrics,
        "ledger_summary": summary,
    }


def _write_data_lab_report(lab_dir: Path, out_md: Path) -> None:
    out_md.parent.mkdir(parents=True, exist_ok=True)
    wb_p = lab_dir / "warmup_baseline.json"
    ws_p = lab_dir / "warmup_summary.json"
    wb = json.loads(wb_p.read_text(encoding="utf-8")) if wb_p.exists() else {}
    ws = json.loads(ws_p.read_text(encoding="utf-8")) if ws_p.exists() else {}

    lines = [
        "# JEV Data-Lab v2 (12병렬 모의계좌 · 전종목 827개 · 전수 판정 원장) 검증 보고서 (PAPER ONLY)",
        "",
        f"- 갱신 시각: `{wb.get('updated_at_kst', datetime.now(KST).isoformat(timespec='seconds'))}`",
        f"- 무누수 사전 워밍업 기간: **최근 `{wb.get('warmup_days', 0)}`거래일 (약 1년, 상승·횡보·하락 전 장세 포함)**",
        f"- 12계좌 누적 청산 거래: **`{wb.get('total_closed_trades', 0):,}`건** (현재 보유 `{wb.get('total_open_positions', 0)}`종목)",
        f"- 전수 판정 원장 (`warmup_ledger.jsonl`): **`{ws.get('total_records', 0):,}`건** (진입 + 차단 + 관찰 전수)",
        f"- 1개월(`20거래일`) 실시간 전진(`live_forward`) 목표: 청산 **`{LIVE_1M_TARGET_CLOSED}`건+** · 판정원장 **`{LIVE_1M_TARGET_LEDGER:,}`건+**",
        "",
        "## 1. 12병렬 모의계좌 1년(250거래일) 무누수 성적표",
        "| 계좌 | 시장 | 수익률 | 샤프 | MDD | 청산수 | 승률 | 손익비(PF) | 평균보유일 | 월평균 청산 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    bm = wb.get("book_metrics") or {}
    w_months = max(1.0, float(wb.get("warmup_days") or 250) / 21.0)
    for bn, spec in LAB_SPECS.items():
        m = bm.get(bn)
        if not m:
            continue
        nt = int(m.get("n_trades") or 0)
        lines.append(
            f"| `{bn}` | {spec['market']} | **{m['total_ret_pct']:+.1f}%** | {m['sharpe']:.2f} | {m['mdd_pct']:+.1f}% | "
            f"**{nt}** | {m['win_rate_pct']:.1f}% | {m.get('profit_factor', 0.0):.2f} | {m.get('avg_hold_days', 0.0):.1f}일 | **{nt / w_months:.1f}건/월** |"
        )

    lines.append("")
    lines.append("## 2. 필터별 5·10·20거래일 사후 성적표 (진입 vs 차단 검증 — 1년 전수)")
    lines.append("| 시장 | 판정 구분 | 총건수 | 10일 채점 | 5일 평균 | **10일 평균** | **10일 승률** | MAE(최대낙폭) | MFE(최대상승) | 20일 평균 |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for g in (ws.get("groups") or []):
        if (g.get("graded_10d") or 0) < 5:
            continue
        r5s = f"{g['avg_5d_pct']:+.2f}%" if g.get("avg_5d_pct") is not None else "—"
        r20s = f"{g['avg_20d_pct']:+.2f}%" if g.get("avg_20d_pct") is not None else "—"
        lines.append(
            f"| {g['market']} | `{g['decision']}` | {g['count']:,} | {g['graded_10d']:,} | {r5s} | "
            f"**{g['avg_10d_pct']:+.2f}%** | **{g['win_10d_pct']:.1f}%** | {g['avg_mae_10d_pct']:+.1f}% | {g['avg_mfe_10d_pct']:+.1f}% | {r20s} |"
        )
    lines.append("")
    lines.append("> ※ 본 보고서는 오프라인 과거 무누수 시뮬레이션 기준선(`causal_warmup`)이며 미래 수익을 보장하지 않습니다. 내일부터 쌓이는 `live_forward` 실시간 성적표는 완전히 분리 기록됩니다 (PAPER 전용).")
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


def format_data_lab_telegram_summary(lab_dir: Path = DATA_LAB_DIR, compact: bool = False) -> str:
    """Format 12-book Data-Lab 1-month real-time tracker + 1-year baseline for Telegram `/lab` or footer."""
    state_p = lab_dir / "lab_state.json"
    summ_p = lab_dir / "ledger_summary.json"
    wb_p = lab_dir / "warmup_baseline.json"
    ws_p = lab_dir / "warmup_summary.json"

    if not state_p.exists() and not wb_p.exists():
        return "🧪 Data-Lab 모의 관측실이 아직 초기화되지 않았습니다."

    st = json.loads(state_p.read_text(encoding="utf-8")) if state_p.exists() else {}
    sm = json.loads(summ_p.read_text(encoding="utf-8")) if summ_p.exists() else {}
    wb = json.loads(wb_p.read_text(encoding="utf-8")) if wb_p.exists() else {}
    ws = json.loads(ws_p.read_text(encoding="utf-8")) if ws_p.exists() else {}

    books = st.get("books") or {}
    bm = st.get("book_metrics") or {}
    live_open = sum(len(b.get("positions") or {}) for b in books.values())
    live_closed = sum(len(b.get("closed_trades") or []) for b in books.values())
    live_days = max((max(0, len(b.get("equity_history") or []) - 1) for b in books.values()), default=0)
    live_led = int(sm.get("live_forward_records") or sm.get("total_records") or 0)

    warm_closed = int(wb.get("total_closed_trades") or 0)
    warm_led = int(ws.get("total_records") or 0)

    if compact:
        return (
            f"🧪 Data-Lab(12계좌·1달목표): 실시간 {live_days}/{LIVE_1M_TARGET_DAYS}일 · "
            f"청산 {live_closed}/{LIVE_1M_TARGET_CLOSED}건(보유 {live_open}) · "
            f"전진원장 {live_led:,}건 | 1년기준선 {warm_closed:,}건/{warm_led:,}행"
        )

    lines = [
        "🧪 [JEV Data-Lab v2 — 12계좌 1개월 실시간 검증실 (PAPER ONLY)]",
        f"• 기준 갱신: {st.get('updated_at_kst') or wb.get('updated_at_kst', '—')}",
        f"• 🚀 1개월 실시간 전진 진척: {live_days}/{LIVE_1M_TARGET_DAYS}거래일 · 청산 {live_closed}/{LIVE_1M_TARGET_CLOSED}건 (보유 {live_open}) · 판정원장 {live_led:,}/{LIVE_1M_TARGET_LEDGER:,}건",
    ]
    if warm_closed or warm_led:
        lines.append(
            f"• 📚 1년({wb.get('warmup_days', 250)}일) 무누수 기준선: 청산 {warm_closed:,}건 · 판정원장 {warm_led:,}건 (실전과 엄격 분리)"
        )

    if books:
        lines.append("")
        lines.append("📊 [실시간 전진 12계좌 현황]")
        for bn in LAB_SPECS:
            b = books.get(bn)
            if not b:
                continue
            m = bm.get(bn) or compute_book_metrics(b)
            n_cl = len(b.get("closed_trades") or [])
            flag = "🇰🇷" if b["market"] == "KR" else "🇺🇸"
            lines.append(
                f"{flag} {bn}: {m['total_ret_pct']:+.2f}% · 보유 {len(b.get('positions') or {})} · 청산 {n_cl}건"
            )

    ref_groups = [g for g in (sm.get("groups") or []) if (g.get("graded_10d") or 0) >= 3]
    src_lbl = "실전 전진"
    if not ref_groups:
        ref_groups = [g for g in (ws.get("groups") or []) if (g.get("graded_10d") or 0) >= 10]
        src_lbl = "1년 기준선"
    if ref_groups:
        lines.append("")
        lines.append(f"🔎 [필터별 10거래일 사후 성적표 ({src_lbl})]")
        for g in ref_groups[:8]:
            lines.append(
                f"• [{g['market']}] {g['decision']} ({g['graded_10d']:,}건): "
                f"10일 {g['avg_10d_pct']:+.2f}% (승률 {g['win_10d_pct']:.0f}%, MAE {g['avg_mae_10d_pct']:+.1f}%/MFE {g['avg_mfe_10d_pct']:+.1f}%)"
            )

    lines.append("")
    lines.append("※ PAPER 데이터 축적 전용 계좌이며 수익을 보장하지 않습니다 (실주문 잠금).")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="JEV Data-Lab v2 (12 Parallel Paper Books + Decision Ledger, PAPER ONLY)")
    parser.add_argument("--init", action="store_true", help="Reset & initialize clean live_forward 12 books from latest date")
    parser.add_argument("--step", action="store_true", help="Step all new live_forward trading days idempotently")
    parser.add_argument("--warmup-baseline", type=int, default=0, help="Build isolated N-day causal warmup baseline (e.g. 250)")
    parser.add_argument("--status", action="store_true", help="Print Telegram-ready Data-Lab v2 status")
    args = parser.parse_args()

    if args.status:
        print(format_data_lab_telegram_summary(DATA_LAB_DIR, compact=False))
        return
    if args.warmup_baseline > 0:
        wres = run_causal_warmup_baseline(DATA_LAB_DIR, warmup_days=int(args.warmup_baseline))
        print(json.dumps({k: v for k, v in wres.items() if k != "warmup_summary"}, ensure_ascii=False, indent=2))
    if args.init or args.step or args.warmup_baseline == 0:
        res = run_data_lab(DATA_LAB_DIR, reset_live=bool(args.init))
        print(json.dumps({k: v for k, v in res.items() if k != "ledger_summary"}, ensure_ascii=False, indent=2))
    print("\n" + format_data_lab_telegram_summary(DATA_LAB_DIR, compact=False))


if __name__ == "__main__":
    main()
