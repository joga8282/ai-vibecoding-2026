"""Data-Lab: High-Density Parallel Paper-Trading Lab (6 Books) + Full Decision Ledger (PAPER ONLY).

Why this exists:
  - Main sniper books (`M1` / `M6`) execute only ~0.8~2.7 trades/month by design (ultra-selective low-MDD).
  - Collecting statistically meaningful forward paper data (150~300+ trades & 1,000~2,400+ filter outcomes
    over 60~120 trading days) requires isolated parallel paper books + a full Decision Ledger that tracks
    BOTH entered trades AND blocked/watched candidates with automatic 5d/10d/20d forward outcome grading
    (return, MAE, MFE) — without touching main Champion/Challenger books or live order locks.

Safety Boundaries (AGENTS.md):
  - Strictly PAPER ONLY. Isolated under `.ai-observer/studies/jev-swing/data-lab/`.
  - Never modifies `app/`, `data/`, `.env`, frozen `champion-paper/`, or live order locks.
  - Strictly causal (<= t) signals and forward grading (grades 5d/10d/20d ONLY after those dates arrive).
  - Cleanly separates `origin="live_forward"` vs `origin="causal_warmup"` so warmup never contaminates OOS.
"""
from __future__ import annotations

import argparse
import json
import math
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
from champion_paper import CHAMP_PAPER_DIR, _load_expanded_panel, _load_theme_lookup  # noqa: E402
from channel_rotation_study import compute_causal_regression_channel  # noqa: E402
from close_bet_risk_study import (  # noqa: E402
    compute_macro_risk_index,
    compute_stock_overheat_score,
    load_macro_with_oil,
)
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MarketPanel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _cross_sectional_rank, _rolling_max, _rolling_mean, _rolling_min, build_features  # noqa: E402
from regime_switch_study import REGIME_KR_LABELS, classify_stable_regime_v2  # noqa: E402
from reversal_channel_test import compute_reversal_channel_state  # noqa: E402
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
DATA_LAB_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "data-lab"
LAB_STATE_JSON = DATA_LAB_DIR / "lab_state.json"
LEDGER_JSONL = DATA_LAB_DIR / "decision_ledger.jsonl"
LEDGER_SUMMARY_JSON = DATA_LAB_DIR / "ledger_summary.json"


LAB_SPECS: Dict[str, dict] = {
    "LAB_KR_WIDE_SWING": {
        "market": "KR",
        "label": "한국 완화형 스윙 (대형158 · 6슬롯 · V2/20선돌파)",
        "initial_cash": 30_000_000.0,
        "policy": {
            "stop_loss_pct": 0.07,
            "trailing_stop_pct": 0.08,
            "trailing_activate_pct": 0.08,
            "exit_below_ma20_after_days": 10,
            "max_hold_days": 25,
            "max_positions": 6,
        },
        "overheat_block": 80.0,
        "max_open_gap_pct": 0.05,
        "max_close_chase_pct": 0.06,
        "strategy": "wide_swing",
    },
    "LAB_KR_SURGE_4ENG": {
        "market": "KR",
        "label": "한국 급등초입 4엔진 (대중형309 · 5슬롯 · 흑자+투자경고차단)",
        "initial_cash": 30_000_000.0,
        "policy": {
            "stop_loss_pct": 0.10,
            "trailing_stop_pct": 0.12,
            "trailing_activate_pct": 0.15,
            "exit_below_ma20_after_days": None,
            "max_hold_days": 45,
            "max_positions": 5,
        },
        "overheat_block": 85.0,
        "max_open_gap_pct": 0.06,
        "max_close_chase_pct": 0.07,
        "strategy": "surge_4eng",
    },
    "LAB_KR_R4_CHANNEL": {
        "market": "KR",
        "label": "한국 5상태 추세반전·채널지지 (대형158 · 5슬롯)",
        "initial_cash": 30_000_000.0,
        "policy": {
            "stop_loss_pct": 0.07,
            "trailing_stop_pct": 0.09,
            "trailing_activate_pct": 0.10,
            "exit_below_ma20_after_days": 12,
            "max_hold_days": 30,
            "max_positions": 5,
        },
        "overheat_block": 78.0,
        "max_open_gap_pct": 0.05,
        "max_close_chase_pct": 0.06,
        "strategy": "r4_channel",
    },
    "LAB_US_WIDE_SWING": {
        "market": "US",
        "label": "미국 완화형 스윙 (주도284 · 6슬롯 · RS+240선+R4)",
        "initial_cash": 20_000.0,
        "policy": {
            "stop_loss_pct": 0.07,
            "trailing_stop_pct": 0.08,
            "trailing_activate_pct": 0.08,
            "exit_below_ma20_after_days": 10,
            "max_hold_days": 25,
            "max_positions": 6,
        },
        "overheat_block": 80.0,
        "max_open_gap_pct": 0.05,
        "max_close_chase_pct": 0.06,
        "strategy": "wide_swing",
    },
    "LAB_US_SURGE_4ENG": {
        "market": "US",
        "label": "미국 급등초입 4엔진 (주도284 · 5슬롯 · 흑자+급등추격차단)",
        "initial_cash": 20_000.0,
        "policy": {
            "stop_loss_pct": 0.10,
            "trailing_stop_pct": 0.12,
            "trailing_activate_pct": 0.15,
            "exit_below_ma20_after_days": None,
            "max_hold_days": 45,
            "max_positions": 5,
        },
        "overheat_block": 85.0,
        "max_open_gap_pct": 0.06,
        "max_close_chase_pct": 0.07,
        "strategy": "surge_4eng",
    },
    "LAB_US_R4_CHANNEL": {
        "market": "US",
        "label": "미국 5상태 추세반전·채널지지 (주도284 · 5슬롯 · R4)",
        "initial_cash": 20_000.0,
        "policy": {
            "stop_loss_pct": 0.07,
            "trailing_stop_pct": 0.09,
            "trailing_activate_pct": 0.10,
            "exit_below_ma20_after_days": 12,
            "max_hold_days": 30,
            "max_positions": 5,
        },
        "overheat_block": 78.0,
        "max_open_gap_pct": 0.05,
        "max_close_chase_pct": 0.06,
        "strategy": "r4_channel",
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

    # 1. Prefer AI Ops latest model (includes 45-tree min_iter_guard for KR!)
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

    # 2. Fallback to Champion frozen models (still useful for US; KR falls back gracefully to rank/momentum)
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


def _compute_causal_surge_engines(panel: MarketPanel, aux: dict) -> Dict[str, np.ndarray]:
    """Lightweight strictly-causal 4-engine surge signals + KRX warning/overextension guard."""
    c = panel.close
    h = panel.high
    l = panel.low
    v = panel.volume
    T, N = c.shape

    ma20 = aux["ma20"]
    ma60 = _rolling_mean(c, 60)
    ma120 = _rolling_mean(c, 120)
    h60 = _rolling_max(h, 60)
    l60 = _rolling_min(l, 60)
    h252 = _rolling_max(h, 252)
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

    # KRX investment-warning vertical spike & >35% 1-month anti-chase guard
    krx_warn = (
        (np.isfinite(ret_5d) & (ret_5d >= 0.50))
        | (np.isfinite(ret_15d) & (ret_15d >= 0.70))
        | (np.isfinite(hl15) & (hl15 >= 0.95))
        | (np.isfinite(ret_21d) & (ret_21d > 0.35))
    )

    box_w = (h60_prev - l60_prev) / np.where(l60_prev > 0, l60_prev, np.nan)
    # E1: Compression breakout (tight box <= 40% + close breaks above 95% of 60d high + vol >= 1.3x + green bar)
    e1 = (
        np.isfinite(box_w) & (box_w <= 0.40)
        & np.isfinite(h60_prev) & (c >= h60_prev * 0.97)
        & (vol_r >= 1.30) & (ret_1d > 0.005)
        & np.isfinite(ma60) & (c > ma60)
    )
    # E2: Spring box reclaim (dipped into bottom 35% of 60d range within last 15d, now reclaiming MA20 with volume)
    pos60 = (c - l60) / np.maximum(h60 - l60, 1e-9)
    min_pos15 = _rolling_min(pos60, 15)
    e2 = (
        np.isfinite(min_pos15) & (min_pos15 <= 0.35)
        & np.isfinite(ma20) & (c > ma20) & (prev_c <= ma20 * 1.01)
        & (vol_r >= 1.25) & (ret_1d > 0.005)
        & np.isfinite(ma120) & (c >= ma120 * 0.92)
    )
    # E3: Sector/Market leader early launch (RS60 >= 80%, above MA20/MA60/MA120, vol >= 1.35x, not overextended)
    e3 = (
        np.isfinite(rs60) & (rs60 >= 0.80)
        & np.isfinite(ma20) & (c > ma20) & (c <= ma20 * 1.12)
        & np.isfinite(ma60) & (c > ma60)
        & np.isfinite(ma120) & (c > ma120)
        & (vol_r >= 1.35) & (ret_1d > 0.01)
    )
    # E4: Deep drawdown reversal (down >= 30% from 52w high, reclaiming MA20 with >= 1.4x volume)
    dd52 = c / np.where(h252 > 0, h252, np.nan) - 1.0
    e4 = (
        np.isfinite(dd52) & (dd52 <= -0.30) & (dd52 >= -0.78)
        & np.isfinite(ma20) & (c > ma20) & (prev_c <= ma20 * 1.01)
        & (vol_r >= 1.40) & (ret_1d > 0.015)
    )
    return {
        "E1": e1,
        "E2": e2,
        "E3": e3,
        "E4": e4,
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
    surge = _compute_causal_surge_engines(panel, aux)
    rs_rule = score_rule_momentum(panel, aux, use_regime=False)
    abs_g = build_absolute_momentum_guard(panel, features, aux)

    b10, b20 = _try_load_ai_boosters(panel.market) if use_ai_boosters else (None, None)
    theme_map = _load_theme_lookup(panel.market, sym_meta)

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
        "surge": surge,
        "rs_rule": rs_rule,
        "abs_g": abs_g,
        "b10": b10,
        "b20": b20,
        "theme_map": theme_map,
        "allow_158": allow_158,
        "allow_309": allow_309,
    }


def _score_day_ai(ctx: dict, t: int) -> Tuple[np.ndarray, np.ndarray]:
    """Compute strictly causal AI prediction & cross-sectional rank at bar `t`."""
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
                # Flat 2-tree booster fallback -> use RS60 rank so screening never freezes!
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
    """Generate causal candidate lists for all 3 books of a market AND raw Decision Ledger records at bar `t`."""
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
    surge = ctx["surge"]
    pos60_row = surge["pos60"][t]
    ret1_row = surge["ret_1d"][t]
    krx_warn = surge["krx_warn"][t]
    ens_p, ens_r = _score_day_ai(ctx, t)

    # Compute V2 chart rule lazily at bar t using panel slice (strictly causal <= t!)
    prev_c = panel.close[t - 1] if t > 0 else np.full(N, np.nan)
    c_t = panel.close[t]
    cross_ma20 = np.isfinite(ma20_row) & (c_t > ma20_row) & np.isfinite(prev_c) & (prev_c <= ma20_row * 1.015)

    # Effective Lab sizing multiplier per book (allows data collection unless extreme crash / DOWN_REVERSAL)
    macro_block = macro_v >= 78.0
    dn_rev = r4_state == "DOWN_REVERSAL"
    up_rev = r4_state == "UP_REVERSAL"
    bear_trap = (reg_v2 == "BEAR") and (r4_state == "TRAPPED_RESISTANCE")

    sz_wide = 0.0 if (dn_rev or macro_block) else (0.85 if up_rev else max(0.50, sz_v2))
    sz_surge = 0.0 if (dn_rev or macro_block) else (0.90 if up_rev else max(0.50, sz_v2))
    sz_r4 = 0.0 if (dn_rev or bear_trap or macro_block) else (1.00 if up_rev else (0.75 if r4_state == "HELD_SUPPORT" else max(0.50, sz_v2)))

    book_names = (
        ("LAB_KR_WIDE_SWING", "LAB_KR_SURGE_4ENG", "LAB_KR_R4_CHANNEL")
        if market == "KR"
        else ("LAB_US_WIDE_SWING", "LAB_US_SURGE_4ENG", "LAB_US_R4_CHANNEL")
    )
    book_sizes = {book_names[0]: sz_wide, book_names[1]: sz_surge, book_names[2]: sz_r4}
    book_cands: Dict[str, List[dict]] = {bn: [] for bn in book_names}

    # Build in-pool AI rank for US wide swing (strictly among RS+MA240+Abs+Prof stocks)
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

        # Determine which chart engines fired today (BEFORE non-chart filters, so we log blocked ones too!)
        engs: List[str] = []
        if market == "KR":
            up120 = (not np.isfinite(ma120_row[j])) or (lc >= float(ma120_row[j]) * 0.96)
            wide_hit = bool(allow_158[j] and up120 and cross_ma20[j] and vr_v >= 1.10 and r1_v > 0.003 and p60_v <= 72.0)
            if wide_hit:
                engs.append("WIDE_20MA")
        else:
            wide_hit = bool(us_chart[j] or (rs_v >= 0.65 and ((not np.isfinite(ma240_row[j])) or lc >= float(ma240_row[j])) and cross_ma20[j] and vr_v >= 1.15 and r1_v > 0.005))
            if wide_hit:
                engs.append("RS_MA240")

        surge_hits = [ek for ek in ("E1", "E2", "E3", "E4") if bool(surge[ek][t, j])]
        surge_hit = bool(allow_309[j] and surge_hits)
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

        if not engs:
            continue

        # Evaluate each of the 3 Lab books & record exact filter reason if blocked
        pass_books: List[str] = []
        block_reason = ""
        if not is_prof:
            block_reason = "BLOCKED_PROFIT"
        elif is_kw:
            block_reason = "BLOCKED_KRX_WARN"
        else:
            # Book 0: WIDE_SWING
            if wide_hit:
                if sz_wide <= 0.0:
                    block_reason = block_reason or "BLOCKED_REGIME"
                elif oh_v >= float(LAB_SPECS[book_names[0]]["overheat_block"]):
                    block_reason = block_reason or "BLOCKED_OVERHEAT"
                elif (market == "KR" and (ai_p_pct <= 0.0 and ai_r_pct < 45.0)) or (market == "US" and float(inpool_rk[j]) < 0.40):
                    block_reason = block_reason or "BLOCKED_AI"
                else:
                    sc = 0.50 * (float(inpool_rk[j]) if market == "US" else float(ens_r[j])) + 0.35 * rs_v + 0.15 * (1.0 - oh_v / 100.0)
                    book_cands[book_names[0]].append({
                        "symbol": sym, "name": m.get("name", sym), "last_close": round(lc, 2),
                        "score": round(sc, 4), "rs60_rank": round(rs_v * 100.0, 1),
                        "overheat_score": round(oh_v, 1), "engines": engs,
                        "rationale": [f"Data-Lab 완화스윙({','.join(engs)}) · RS {rs_v*100:.0f}% · 과열 {oh_v:.0f}"],
                    })
                    pass_books.append(book_names[0])

            # Book 1: SURGE_4ENG
            if surge_hit:
                if sz_surge <= 0.0:
                    block_reason = block_reason or "BLOCKED_REGIME"
                elif oh_v >= float(LAB_SPECS[book_names[1]]["overheat_block"]):
                    block_reason = block_reason or "BLOCKED_OVERHEAT"
                else:
                    sc = 0.40 * min(1.0, len(surge_hits) / 2.0) + 0.35 * rs_v + 0.25 * float(ens_r[j])
                    book_cands[book_names[1]].append({
                        "symbol": sym, "name": m.get("name", sym), "last_close": round(lc, 2),
                        "score": round(sc, 4), "rs60_rank": round(rs_v * 100.0, 1),
                        "overheat_score": round(oh_v, 1), "engines": surge_hits,
                        "rationale": [f"Data-Lab 급등초입({','.join(surge_hits)}) · 거래량 {vr_v:.1f}x · 과열 {oh_v:.0f}"],
                    })
                    pass_books.append(book_names[1])

            # Book 2: R4_CHANNEL
            if ch_hit or (up_rev and wide_hit):
                if sz_r4 <= 0.0:
                    block_reason = block_reason or "BLOCKED_REGIME"
                elif oh_v >= float(LAB_SPECS[book_names[2]]["overheat_block"]):
                    block_reason = block_reason or "BLOCKED_OVERHEAT"
                else:
                    z_bonus = max(0.0, min(1.0, (-float(ch_z[j])) / 2.0)) if np.isfinite(ch_z[j]) else 0.5
                    sc = 0.45 * z_bonus + 0.35 * float(ens_r[j]) + 0.20 * rs_v
                    book_cands[book_names[2]].append({
                        "symbol": sym, "name": m.get("name", sym), "last_close": round(lc, 2),
                        "score": round(sc, 4), "rs60_rank": round(rs_v * 100.0, 1),
                        "overheat_score": round(oh_v, 1), "engines": engs,
                        "rationale": [f"Data-Lab R4채널({r4_state} · z={float(ch_z[j]) if np.isfinite(ch_z[j]) else 0:.2f})"],
                    })
                    pass_books.append(book_names[2])

        decision = "SCHEDULED_LAB" if pass_books else (block_reason or "WATCH_ONLY")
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
        book_cands[bn] = book_cands[bn][:10]

    return book_cands, book_sizes, ledger_entries


def grade_ledger_outcomes(rows: List[dict], panels_by_market: Dict[str, MarketPanel]) -> int:
    """Strictly causal forward outcome grading: grades 5d/10d/20d/MAE/MFE ONLY when those dates exist."""
    date_index: Dict[str, Dict[str, int]] = {}
    sym_index: Dict[str, Dict[str, int]] = {}
    for mk, p in panels_by_market.items():
        date_index[mk] = {d: i for i, d in enumerate(p.dates)}
        sym_index[mk] = {s: j for j, s in enumerate(p.symbols)}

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
    bars: Dict[str, dict] = {}
    for j, sym in enumerate(panel.symbols):
        bars[sym] = {
            "open": float(panel.open[t, j]),
            "high": float(panel.high[t, j]),
            "low": float(panel.low[t, j]),
            "close": float(panel.close[t, j]),
            "volume": float(panel.volume[t, j]),
            "ma20": (float(aux["ma20"][t, j]) if np.isfinite(aux["ma20"][t, j]) else None),
        }
    return bars


def run_data_lab(
    lab_dir: Path = DATA_LAB_DIR,
    markets: Tuple[str, ...] = ("KR", "US"),
    warmup_days: int = 0,
    panels_override: Optional[Dict[str, Tuple[MarketPanel, Dict[str, dict]]]] = None,
    use_ai_boosters: bool = True,
) -> dict:
    """Initialize (if needed) and idempotently step all 6 Data-Lab paper books + Decision Ledger."""
    lab_dir.mkdir(parents=True, exist_ok=True)
    state_path = lab_dir / "lab_state.json"
    ledger_path = lab_dir / "decision_ledger.jsonl"
    summary_path = lab_dir / "ledger_summary.json"

    panels_map: Dict[str, Tuple[MarketPanel, Dict[str, dict]]] = {}
    for mk in markets:
        if panels_override and mk in panels_override:
            panels_map[mk] = panels_override[mk]
        else:
            panels_map[mk] = _load_expanded_panel(mk)

    state: dict
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
    else:
        state = {
            "schema_version": 1,
            "mode": "PAPER_DATA_LAB_ONLY",
            "created_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
            "books": {},
            "market_meta": {},
        }

    ledger_rows = _load_ledger_rows(ledger_path)
    ledger_by_id: Dict[str, dict] = {r["id"]: r for r in ledger_rows if "id" in r}
    new_ledger_added = 0
    stepped_days: Dict[str, int] = {}

    for mk in markets:
        panel, sym_meta = panels_map[mk]
        ctx = precompute_market_lab_context(panel, sym_meta, use_ai_boosters=use_ai_boosters)
        mk_books = [bn for bn, sp in LAB_SPECS.items() if sp["market"] == mk]

        # Initialize books if missing
        need_init = any(bn not in state["books"] for bn in mk_books)
        if need_init:
            start_idx = max(125, panel.n_days - 1 - max(0, int(warmup_days)))
            init_date = panel.dates[start_idx]
            for bn in mk_books:
                if bn not in state["books"]:
                    state["books"][bn] = _new_lab_book(bn, LAB_SPECS[bn], init_date)
            # Seed initial day's pending candidates & ledger
            cands0, _, led0 = generate_day_lab_signals_and_ledger(
                ctx, start_idx, origin=("causal_warmup" if warmup_days > 0 else "live_forward")
            )
            for bn in mk_books:
                state["books"][bn]["pending_buys"] = cands0[bn]
            for r in led0:
                if r["id"] not in ledger_by_id:
                    ledger_by_id[r["id"]] = r
                    ledger_rows.append(r)
                    new_ledger_added += 1

        # Determine chronological dates to step strictly > last_processed_date
        last_proc = min(str(state["books"][bn].get("last_processed_date") or "") for bn in mk_books)
        step_indices = [i for i, d in enumerate(panel.dates) if d > last_proc]
        warmup_cutoff_idx = panel.n_days - 1 if warmup_days > 0 else -1
        stepped_days[mk] = len(step_indices)

        for t in step_indices:
            dt = panel.dates[t]
            origin = "causal_warmup" if (warmup_days > 0 and t <= warmup_cutoff_idx) else "live_forward"
            bars_today = _bars_today_dict(panel, ctx["aux"], t)
            oh_today = {
                panel.symbols[j]: float(ctx["oh_mat"][t, j])
                for j in range(panel.n_symbols)
                if np.isfinite(ctx["oh_mat"][t, j])
            }
            next_cands, book_sizes, led_today = generate_day_lab_signals_and_ledger(ctx, t, origin=origin)

            # Record previous-day scheduled entries that actually entered vs got blocked by gap/chase/overheat today
            prev_dt = panel.dates[t - 1] if t > 0 else ""
            for bn in mk_books:
                book = state["books"][bn]
                if str(book.get("last_processed_date") or "") >= dt:
                    continue
                prev_pos_syms = set(book["positions"].keys())
                step_challenger_book_one_day(
                    book=book,
                    trade_date=dt,
                    bars_today=bars_today,
                    next_day_candidates=next_cands[bn],
                    entry_size_mult=book_sizes[bn],
                    overheat_today=oh_today,
                )
                # Update yesterday's ledger rows with actual execution outcome (ENTERED_LAB vs BLOCKED_GAP_CHASE)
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

    # Grade forward 5d / 10d / 20d outcomes strictly causally
    graded_now = grade_ledger_outcomes(ledger_rows, {mk: panels_map[mk][0] for mk in markets})
    summary = summarize_ledger(ledger_rows)

    # Refresh per-book metrics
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


def format_data_lab_telegram_summary(lab_dir: Path = DATA_LAB_DIR, compact: bool = False) -> str:
    """Format Data-Lab 6-book paper stats & Decision Ledger count for Telegram `/lab` or footer."""
    state_p = lab_dir / "lab_state.json"
    summ_p = lab_dir / "ledger_summary.json"
    if not state_p.exists():
        return "🧪 Data-Lab 모의 관측실이 아직 초기화되지 않았습니다."
    st = json.loads(state_p.read_text(encoding="utf-8"))
    sm = json.loads(summ_p.read_text(encoding="utf-8")) if summ_p.exists() else {}
    books = st.get("books") or {}
    bm = st.get("book_metrics") or {}

    tot_open = sum(len(b.get("positions") or {}) for b in books.values())
    tot_closed = sum(len(b.get("closed_trades") or []) for b in books.values())
    tot_led = int(sm.get("total_records") or 0)
    live_led = int(sm.get("live_forward_records") or 0)

    if compact:
        return (
            f"🧪 Data-Lab(6계좌): 보유 {tot_open}건 · 누적청산 {tot_closed}건 · "
            f"전수판정로그 {tot_led:,}건(실전전진 {live_led:,}건)"
        )

    lines = [
        "🧪 [JEV Data-Lab — 대량 모의매매 & 전수 판정 원장 (PAPER ONLY)]",
        f"• 기준 갱신: {st.get('updated_at_kst', '—')}",
        f"• 6계좌 합산: 현재 보유 {tot_open}종목 · 누적 청산 {tot_closed}건",
        f"• 전수 판정 원장(Decision Ledger): 총 {tot_led:,}건 (실전 전진 {live_led:,}건 · 사전 워밍업 {int(sm.get('causal_warmup_records') or 0):,}건)",
        "",
        "📊 [병렬 모의 6계좌 현황]",
    ]
    for bn in LAB_SPECS:
        b = books.get(bn)
        if not b:
            continue
        m = bm.get(bn) or compute_book_metrics(b)
        flag = "🇰🇷" if b["market"] == "KR" else "🇺🇸"
        n_cl = len(b.get("closed_trades") or [])
        lines.append(
            f"{flag} {bn} ({b.get('last_processed_date','—')}): "
            f"수익 {m['total_ret_pct']:+.2f}% · 보유 {len(b.get('positions') or {})} · 청산 {n_cl}건(승률 {m.get('win_rate_pct', 0.0):.0f}%)"
        )

    groups = sm.get("groups") or []
    graded_grps = [g for g in groups if (g.get("graded_10d") or 0) >= 3]
    if graded_grps:
        lines.append("")
        lines.append("🔎 [필터별 10거래일 사후 성적표 (진입 vs 차단 검증)]")
        for g in graded_grps[:8]:
            tag = "전진" if g["origin"] == "live_forward" else "워밍업"
            lines.append(
                f"• [{g['market']}·{tag}] {g['decision']} ({g['graded_10d']}건): "
                f"10일 {g['avg_10d_pct']:+.2f}% (승률 {g['win_10d_pct']:.0f}%, MAE {g['avg_mae_10d_pct']:+.1f}%/MFE {g['avg_mfe_10d_pct']:+.1f}%)"
            )

    lines.append("")
    lines.append("※ PAPER 데이터 축적 전용 계좌이며 수익을 보장하지 않습니다 (실주문 잠금).")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="JEV Data-Lab (6 Parallel Paper Books + Decision Ledger, PAPER ONLY)")
    parser.add_argument("--init", action="store_true", help="Initialize clean forward Data-Lab (0 warmup)")
    parser.add_argument("--step", action="store_true", help="Step all new trading days idempotently")
    parser.add_argument("--warmup-days", type=int, default=0, help="Causal historical warmup days (tagged origin=causal_warmup)")
    parser.add_argument("--status", action="store_true", help="Print Telegram-ready Data-Lab status")
    args = parser.parse_args()

    if args.status:
        print(format_data_lab_telegram_summary(DATA_LAB_DIR, compact=False))
        return
    res = run_data_lab(DATA_LAB_DIR, warmup_days=int(args.warmup_days))
    print(json.dumps({k: v for k, v in res.items() if k != "ledger_summary"}, ensure_ascii=False, indent=2))
    print("\n" + format_data_lab_telegram_summary(DATA_LAB_DIR, compact=False))


if __name__ == "__main__":
    main()
