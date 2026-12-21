"""Isolated Daily Swing PAPER Observer & Virtual Ledger (strictly PAPER-only, zero live orders).

Tracks 6 verified independent swing PAPER books starting from 2026-12-18 close (for 2026-12-21+ OOS):
  KR (initial 30,000,000 KRW each):
    1. KR_BOT5_바닥탈출스윙         : 60d bottom/pullback reversal & 20d MA breakout + Excess-LGBM (5 slots, SL -7%, Trail -10%)
    2. KR_A2_고변동돌파스윙         : High-ATR RS breakout + Excess-LGBM (2 slots x 50%, SL -8%, Trail -12%)
    3. KR_BLEND_돌파50_바닥탈출50   : 50% Breakout (A2) + 50% Bottom-Breakout (BOT5) in one book
  US (initial 20,000 USD each):
    4. US_BOT1_과매도바닥_단기3~5일 : 60d bottom (0~35%) oversold bounce, short 3~5d swing (5 slots, SL -5%, Trail -5%, max 5d)
    5. US_B1_돌파스윙_M2            : RS breakout + Raw-LGBM (5 slots, SL -7%, Trail -10%)
    6. US_B2_핵심위성_SPY60_스윙40  : 60% SPY Buy&Hold core + 40% US_B1 satellite

4-State Market Regime integrated:
  - BULL (100% slot budget) | SIDEWAYS (50% slot budget) | BEAR (0% new entries) | SHOCK (0% new entries)

Safety boundaries:
  - PAPER ONLY. Never imports or calls live broker / order / account APIs.
  - Never modifies app/, data/, .env, or existing intraday PAPER ledgers.
  - Never triggers independent Toss OAuth authentication.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import asdict
from datetime import datetime
from math import floor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
LGB_LIB = ROOT_DIR / ".tools" / "jev-integration-libs"
if LGB_LIB.exists() and str(LGB_LIB) not in sys.path:
    sys.path.insert(0, str(LGB_LIB))

import lightgbm as lgb  # noqa: E402

from ab_compare import POL_A_SWING_2SLOT, build_high_vol_leader_mask  # noqa: E402
from bottom_study import POL_SHORT_5D, POL_SWING_BOTTOM, build_causal_bottom_scores  # noqa: E402
from data import MARKET_CONFIG, MarketPanel, load_market_panel  # noqa: E402
from engine import ExitPolicy  # noqa: E402
from features import FEATURE_NAMES, _cross_sectional_rank, _rolling_max, _rolling_min, build_features, build_forward_net_returns  # noqa: E402
from regime import REGIME_KR_LABELS, classify_four_state_regime, describe_regime_at  # noqa: E402
from strategies import POLICY_SWING_TRAIL, score_hybrid_rule_lgbm, score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard, build_forward_excess_returns  # noqa: E402
from traders6 import build_six_trader_daily_scores  # noqa: E402

PAPER_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "paper"
INCOMING_DIR = PAPER_DIR / "incoming"
REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-regime"
REPORT_PLAN_MD = REPORT_DIR / "paper-swing-plan.md"
REPORT_DASH_HTML = REPORT_DIR / "paper-dashboard.html"

BOOK_SPECS: Dict[str, dict] = {
    "KR_BOT5_바닥탈출스윙": {
        "market": "KR",
        "kind": "swing",
        "style_tag": "바닥·눌림 탈출 스윙",
        "policy": asdict(POL_SWING_BOTTOM),
        "initial_cash": 30_000_000.0,
    },
    "KR_A2_고변동돌파스윙": {
        "market": "KR",
        "kind": "swing",
        "style_tag": "고변동 돌파 집중 스윙",
        "policy": asdict(POL_A_SWING_2SLOT),
        "initial_cash": 30_000_000.0,
    },
    "KR_BLEND_돌파50_바닥탈출50": {
        "market": "KR",
        "kind": "blend",
        "style_tag": "2엔진 결합 (돌파50 + 바닥탈출50)",
        "legs": ("KR_A2_고변동돌파스윙", "KR_BOT5_바닥탈출스윙"),
        "weights": (0.50, 0.50),
        "policy": asdict(POL_SWING_BOTTOM),
        "initial_cash": 30_000_000.0,
    },
    "US_BOT1_과매도바닥_단기3~5일": {
        "market": "US",
        "kind": "swing",
        "style_tag": "바닥 과매도 3~5일 단기 스윙",
        "policy": asdict(POL_SHORT_5D),
        "initial_cash": 20_000.0,
    },
    "US_B1_돌파스윙_M2": {
        "market": "US",
        "kind": "swing",
        "style_tag": "RS 돌파 중기 스윙",
        "policy": asdict(POLICY_SWING_TRAIL),
        "initial_cash": 20_000.0,
    },
    "US_B2_핵심위성_SPY60_스윙40": {
        "market": "US",
        "kind": "core_satellite",
        "style_tag": "핵심 SPY60 + 위성 스윙40",
        "core_symbol": "SPY",
        "core_weight": 0.60,
        "satellite_policy": asdict(POLICY_SWING_TRAIL),
        "initial_cash": 20_000.0,
    },
}


def load_kr_name_map() -> Dict[str, str]:
    """Read-only lookup of Korean stock names from latest market-daily snapshot if present."""
    md_dir = ROOT_DIR / ".ai-observer" / "market-daily"
    names: Dict[str, str] = {}
    if not md_dir.exists():
        return names
    csvs = sorted(md_dir.glob("*.csv"))
    if not csvs:
        return names
    with csvs[-1].open(encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            code = (r.get("code") or r.get("symbol") or "").strip()
            name = (r.get("name") or "").strip()
            if code and name:
                names[code] = name
    return names


def train_and_freeze_models(paper_dir: Path = PAPER_DIR) -> Dict[str, dict]:
    """Train & freeze the 2 production LightGBM models strictly using data <= 2026-12-18 (23d purged)."""
    models_dir = paper_dir / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    meta: Dict[str, dict] = {}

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
    horizon = 20
    val_days = 60
    purge_gap = horizon + 3

    for market, target_mode in (("KR", "excess"), ("US", "raw")):
        panel = load_market_panel(market)
        features, _ = build_features(panel)
        cfg = MARKET_CONFIG[market]
        rt_cost = cfg["buy_fee"] + cfg["sell_fee"] + cfg["sell_tax"] + 2.0 * cfg["slippage"]
        labels = (
            build_forward_excess_returns(panel, horizon=horizon, round_trip_cost=rt_cost)
            if target_mode == "excess"
            else build_forward_net_returns(panel, horizon=horizon, round_trip_cost=rt_cost)
        )

        last_labeled = panel.n_days - 1 - horizon - 1
        val_end = last_labeled
        val_start = max(0, val_end - val_days + 1)
        train_end = val_start - purge_gap

        x_tr_sl = features[: train_end + 1]
        y_tr_sl = labels[: train_end + 1]
        v_tr = np.isfinite(y_tr_sl) & np.all(np.isfinite(x_tr_sl), axis=-1)
        x_tr, y_tr = x_tr_sl[v_tr], np.clip(y_tr_sl[v_tr], -0.40, 0.40)

        x_va_sl = features[val_start : val_end + 1]
        y_va_sl = labels[val_start : val_end + 1]
        v_va = np.isfinite(y_va_sl) & np.all(np.isfinite(x_va_sl), axis=-1)
        x_va, y_va = x_va_sl[v_va], np.clip(y_va_sl[v_va], -0.40, 0.40)

        dtrain = lgb.Dataset(x_tr, label=y_tr, feature_name=list(FEATURE_NAMES))
        dval = lgb.Dataset(x_va, label=y_va, reference=dtrain, feature_name=list(FEATURE_NAMES))
        booster = lgb.train(
            params,
            dtrain,
            num_boost_round=300,
            valid_sets=[dval],
            callbacks=[lgb.early_stopping(stopping_rounds=25, verbose=False)],
        )
        best_iter = int(booster.best_iteration) if booster.best_iteration and booster.best_iteration > 0 else 50
        model_file = models_dir / f"{market.lower()}_{target_mode}_lgbm.txt"
        booster.save_model(str(model_file), num_iteration=best_iter)

        meta[market] = {
            "market": market,
            "target_mode": target_mode,
            "model_file": str(model_file.name),
            "as_of_date": panel.dates[-1],
            "train_end_date": panel.dates[train_end],
            "val_start_date": panel.dates[val_start],
            "val_end_date": panel.dates[val_end],
            "train_rows": int(len(x_tr)),
            "val_rows": int(len(x_va)),
            "best_iter": best_iter,
        }
    return meta


def append_daily_bars_to_panel(
    panel: MarketPanel,
    new_days: List[Tuple[str, dict, Dict[str, dict]]],
) -> MarketPanel:
    """Return a new MarketPanel with confirmed new trading days appended chronologically.

    Each entry in `new_days` is `(trade_date, bench_bar, sym_bars_dict)` where each bar has
    `{open, high, low, close, volume}`. Dates already in `panel.dates` are skipped.
    """
    existing = set(panel.dates)
    to_add = [x for x in sorted(new_days, key=lambda t: t[0]) if x[0] not in existing]
    if not to_add:
        return panel

    k = len(to_add)
    s_len = panel.n_symbols
    add_o = np.full((k, s_len), np.nan, dtype=np.float64)
    add_h = np.full((k, s_len), np.nan, dtype=np.float64)
    add_l = np.full((k, s_len), np.nan, dtype=np.float64)
    add_c = np.full((k, s_len), np.nan, dtype=np.float64)
    add_v = np.full((k, s_len), np.nan, dtype=np.float64)
    add_bo = np.full(k, np.nan, dtype=np.float64)
    add_bh = np.full(k, np.nan, dtype=np.float64)
    add_bl = np.full(k, np.nan, dtype=np.float64)
    add_bc = np.full(k, np.nan, dtype=np.float64)
    add_bv = np.full(k, np.nan, dtype=np.float64)
    add_dates: List[str] = []

    for r_i, (d_str, b_bar, sym_map) in enumerate(to_add):
        add_dates.append(d_str)
        add_bo[r_i] = float(b_bar["open"])
        add_bh[r_i] = float(b_bar["high"])
        add_bl[r_i] = float(b_bar["low"])
        add_bc[r_i] = float(b_bar["close"])
        add_bv[r_i] = float(b_bar.get("volume", 1.0))
        for sym, bar in sym_map.items():
            sj = panel.sym_to_idx.get(sym)
            if sj is None:
                continue
            add_o[r_i, sj] = float(bar["open"])
            add_h[r_i, sj] = float(bar["high"])
            add_l[r_i, sj] = float(bar["low"])
            add_c[r_i, sj] = float(bar["close"])
            add_v[r_i, sj] = float(bar["volume"])

    return MarketPanel(
        market=panel.market,
        dates=panel.dates + add_dates,
        symbols=panel.symbols,
        seen_mask=panel.seen_mask,
        open_=np.vstack([panel.open, add_o]),
        high=np.vstack([panel.high, add_h]),
        low=np.vstack([panel.low, add_l]),
        close=np.vstack([panel.close, add_c]),
        volume=np.vstack([panel.volume, add_v]),
        bench_open=np.concatenate([panel.bench_open, add_bo]),
        bench_high=np.concatenate([panel.bench_high, add_bh]),
        bench_low=np.concatenate([panel.bench_low, add_bl]),
        bench_close=np.concatenate([panel.bench_close, add_bc]),
        bench_volume=np.concatenate([panel.bench_volume, add_bv]),
    )


def compute_signals_at_index(
    panel: MarketPanel,
    model_path: Path,
    kr_names: Dict[str, str],
    idx: Optional[int] = None,
) -> dict:
    """Compute 4-state regime + itemized entry signals for all books in `panel.market` at day `idx`."""
    features, aux = build_features(panel)
    booster = lgb.Booster(model_file=str(model_path))
    last_i = (panel.n_days - 1) if idx is None else idx
    as_of = panel.dates[last_i]

    preds = np.full((panel.n_days, panel.n_symbols), np.nan, dtype=np.float64)
    x_last = features[last_i]
    ok = np.all(np.isfinite(x_last), axis=-1)
    if np.any(ok):
        preds[last_i, ok] = booster.predict(x_last[ok])

    states, size_mult, diag = classify_four_state_regime(panel, aux)
    rg = describe_regime_at(panel, states, size_mult, diag, last_i)
    sz_mult = float(size_mult[last_i])

    high60 = _rolling_max(panel.high, 60)
    low60 = _rolling_min(panel.low, 60)

    def _extract(score_mat: np.ndarray, book_name: str, style_desc: str, top_k: int) -> List[dict]:
        if sz_mult <= 0.0:
            return []
        spec = BOOK_SPECS[book_name]
        pol = spec["satellite_policy"] if spec["kind"] == "core_satellite" else spec["policy"]
        max_p = int(pol["max_positions"])
        slot_w = round((100.0 / max_p) * sz_mult, 1)
        row = score_mat[last_i]
        items = []
        for j in range(panel.n_symbols):
            sc = row[j]
            if not (np.isfinite(sc) and sc > 0.0):
                continue
            sym = panel.symbols[j]
            lc = float(panel.close[last_i, j])
            h60 = float(high60[last_i, j]) if np.isfinite(high60[last_i, j]) else lc
            l60 = float(low60[last_i, j]) if np.isfinite(low60[last_i, j]) else lc
            pos60 = float(np.clip((lc - l60) / max(h60 - l60, 1e-9) * 100.0, 0.0, 100.0))
            ai_p = round(float(preds[last_i, j]) * 100.0, 2) if np.isfinite(preds[last_i, j]) else None
            atr14 = round(float(aux["atr14_pct"][last_i, j]) * 100.0, 2)
            rs60 = round(float(aux["rs_60d_rank"][last_i, j]) * 100.0, 1)
            ret60 = round(float(features[last_i, j, 4]) * 100.0, 1)
            ret5 = round(float(aux["ret_5d"][last_i, j]) * 100.0, 1)
            c_vs_20 = round(float(aux["close_vs_ma20"][last_i, j]) * 100.0, 2)
            vol_r = round(float(aux["vol_ratio_20d"][last_i, j]), 2)
            sl_px = round(lc * (1.0 - float(pol["stop_loss_pct"])), 2)
            tr_px = round(lc * (1.0 + float(pol["trailing_activate_pct"])), 2)

            rationale = [
                f"장세 {rg['regime_label']} → 1종목 투입 비중 {slot_w}% (기본 {100//max_p}% × {rg['size_pct']}%)",
                f"전략 조건: {style_desc}",
                f"위치 진단: 직전 60일 고저 위치 {pos60:.1f}% (20일선 이격 {c_vs_20:+.1f}%, 거래량 {vol_r:.2f}배)",
                f"추세/수익: RS60 상위 {rs60:.1f}% (60일 {ret60:+.1f}%, 5일 {ret5:+.1f}%, ATR14 {atr14:.2f}%)",
                f"AI 20일 {'초과수익' if panel.market=='KR' else '순수익'} 예측: {ai_p:+.2f}%" if ai_p is not None else "AI 필터 미사용(규칙 전용)",
                f"위험관리: 손절 {sl_px:,.2f} (−{pol['stop_loss_pct']*100:.0f}%) · 트레일링 활성 {tr_px:,.2f} (+{pol['trailing_activate_pct']*100:.0f}% 후 −{pol['trailing_stop_pct']*100:.0f}%)",
            ]
            items.append(
                {
                    "symbol": sym,
                    "name": kr_names.get(sym, sym) if panel.market == "KR" else sym,
                    "score": round(float(sc), 4),
                    "ai_pred_pct": ai_p,
                    "last_close": round(lc, 2),
                    "pos60_pct": round(pos60, 1),
                    "atr14_pct": atr14,
                    "rs60_rank": rs60,
                    "ret60_pct": ret60,
                    "ret5_pct": ret5,
                    "slot_weight_pct": slot_w,
                    "stop_price": sl_px,
                    "trail_activate_price": tr_px,
                    "rationale": rationale,
                }
            )
        items.sort(key=lambda x: (-x["score"], -x["rs60_rank"], x["symbol"]))
        return items[:top_k]

    book_signals: Dict[str, List[dict]] = {}
    if panel.market == "KR":
        six = build_six_trader_daily_scores(panel, features, aux, use_regime=False)
        my_s2 = score_rule_momentum(panel, aux, use_regime=False)
        abs_guard = build_absolute_momentum_guard(panel, features, aux)
        hv = build_high_vol_leader_mask(aux)
        ai_rank = _cross_sectional_rank(preds)
        ex60_rank = _cross_sectional_rank(features[:, :, 24])
        rank_1 = 0.50 * aux["rs_60d_rank"] + 0.30 * aux["rs_20d_rank"] + 0.20 * ex60_rank

        pool_syn = (
            (np.isfinite(my_s2) & (my_s2 > 0))
            | (np.isfinite(six["T5_오닐(RS돌파)"]) & (six["T5_오닐(RS돌파)"] > 0))
            | (np.isfinite(six["T4_홍인기(주도눌림)"]) & (six["T4_홍인기(주도눌림)"] > 0))
            | (np.isfinite(six["T6_김민겸형(다팩터)"]) & (six["T6_김민겸형(다팩터)"] > 0))
        ) & abs_guard
        sc_syn = np.where(pool_syn & np.isfinite(preds) & (preds > 0.0) & np.isfinite(ai_rank), 0.55 * ai_rank + 0.45 * rank_1, np.nan)
        sc_a2 = np.where(hv & np.isfinite(sc_syn) & (sc_syn > 0), sc_syn, np.nan)

        bot = build_causal_bottom_scores(panel, features, aux, preds)
        sc_bot5 = bot["BOT5_눌림탈출+2DLGBM"]

        book_signals["KR_BOT5_바닥탈출스윙"] = _extract(
            sc_bot5, "KR_BOT5_바닥탈출스윙", "120일선 위 바닥·눌림 반등 또는 20일선 초입 돌파(거래량 1.4배) + 2D LightGBM > 0", top_k=10
        )
        book_signals["KR_A2_고변동돌파스윙"] = _extract(
            sc_a2, "KR_A2_고변동돌파스윙", "고변동(ATR 상위) RS 추세 돌파 + 절대모멘텀 + 2D LightGBM > 0 (2종목 집중)", top_k=6
        )
        book_signals["KR_BLEND_돌파50_바닥탈출50"] = []  # Virtual composite of A2 (50%) + BOT5 (50%)
    else:
        bot = build_causal_bottom_scores(panel, features, aux, preds)
        sc_bot1 = bot["BOT1_단순60일바닥(역추세)"]
        my_s2 = score_rule_momentum(panel, aux, use_regime=False)
        sc_b1 = score_hybrid_rule_lgbm(my_s2, preds, min_pred=0.0)

        book_signals["US_BOT1_과매도바닥_단기3~5일"] = _extract(
            sc_bot1, "US_BOT1_과매도바닥_단기3~5일", "미국 대형주 60일 바닥권(0~35%) + 5일 하락 과매도 반등(최대 5일 보유)", top_k=10
        )
        book_signals["US_B1_돌파스윙_M2"] = _extract(
            sc_b1, "US_B1_돌파스윙_M2", "RS60 상위 20% + 정배열 돌파 + 2D LightGBM > 0 (5종목 스윙)", top_k=10
        )
        book_signals["US_B2_핵심위성_SPY60_스윙40"] = _extract(
            sc_b1, "US_B2_핵심위성_SPY60_스윙40", "핵심 SPY 60% 장기보유 + 위성 40% US_B1 스윙", top_k=10
        )

    return {
        "market": panel.market,
        "as_of_date": as_of,
        "regime": rg["regime"],
        "regime_label": rg["regime_label"],
        "regime_reason": rg["reason"],
        "size_mult": rg["size_mult"],
        "size_pct": rg["size_pct"],
        "regime_on": sz_mult > 0.0,
        "bench_close": rg["bench_close"],
        "bench_ret_1d_pct": rg["bench_ret_1d_pct"],
        "bench_vs_ma20_pct": rg["bench_vs_ma20_pct"],
        "bench_vs_ma60_pct": rg["bench_vs_ma60_pct"],
        "bench_vol_20d_pct": rg["bench_vol_20d_pct"],
        "breadth_ma20_pct": rg["breadth_ma20_pct"],
        "breadth_ma60_pct": rg["breadth_ma60_pct"],
        "book_signals": book_signals,
        "ma20_last": {panel.symbols[j]: float(aux["ma20"][last_i, j]) for j in range(panel.n_symbols) if np.isfinite(aux["ma20"][last_i, j])},
    }


def _init_book_state(book_name: str, spec: dict, as_of_date: str) -> dict:
    base = {
        "book_name": book_name,
        "market": spec["market"],
        "kind": spec["kind"],
        "style_tag": spec.get("style_tag", ""),
        "mode": "PAPER_ONLY",
        "initial_cash": spec["initial_cash"],
        "cash": spec["initial_cash"],
        "equity": spec["initial_cash"],
        "last_processed_date": as_of_date,
        "positions": {},
        "pending_buys": [],
        "pending_sells": {},
        "closed_trades": [],
        "equity_history": [{"date": as_of_date, "equity": spec["initial_cash"], "cash": spec["initial_cash"], "n_pos": 0}],
    }
    if spec["kind"] == "core_satellite":
        base["core_symbol"] = spec["core_symbol"]
        base["core_weight"] = spec["core_weight"]
        base["core_shares"] = 0
        base["core_entry_price"] = 0.0
        base["core_pending_init"] = True
        base["policy"] = spec["satellite_policy"]
    elif spec["kind"] == "blend":
        base["legs"] = list(spec["legs"])
        base["weights"] = list(spec["weights"])
        base["policy"] = spec["policy"]
    else:
        base["policy"] = spec["policy"]
    return base


def step_book_one_day(
    book: dict,
    trade_date: str,
    bars_today: Dict[str, dict],
    next_day_candidates: List[dict],
    entry_size_mult: float = 1.0,
) -> dict:
    """Apply one confirmed trading day `trade_date` to an isolated PAPER swing book (strictly idempotent)."""
    if book["last_processed_date"] >= trade_date:
        return book
    if book["kind"] == "blend":
        return book  # Updated via _sync_blend_books after constituent legs step

    market = book["market"]
    cfg = MARKET_CONFIG[market]
    buy_fee = float(cfg["buy_fee"])
    sell_fee = float(cfg["sell_fee"])
    sell_tax = float(cfg["sell_tax"])
    slip = float(cfg["slippage"])
    pol = book["policy"]

    def _tradable(sym: str) -> bool:
        b = bars_today.get(sym)
        if not b:
            return False
        return all(np.isfinite(b[k]) for k in ("open", "high", "low", "close", "volume")) and b["open"] > 0 and b["volume"] > 0

    def _close_pos(sym: str, raw_exit: float, reason: str) -> None:
        pos = book["positions"].pop(sym)
        fill_out = raw_exit * (1.0 - slip)
        gross_out = pos["shares"] * fill_out
        sfee = gross_out * (sell_fee + sell_tax)
        net_out = gross_out - sfee
        book["cash"] = float(book["cash"] + net_out)
        gross_pnl = pos["shares"] * (raw_exit - pos["entry_price"])
        costs = pos["entry_cost_paid"] + pos["shares"] * (raw_exit - fill_out) + sfee
        net_pnl = net_out - pos["entry_notional"]
        book["closed_trades"].append(
            {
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
            }
        )

    # 0. Initialize core leg (SPY 60%) on first day for core_satellite book
    if book["kind"] == "core_satellite" and book.get("core_pending_init"):
        csym = book["core_symbol"]
        if _tradable(csym):
            raw_o = float(bars_today[csym]["open"])
            fill_o = raw_o * (1.0 + slip)
            unit = fill_o * (1.0 + buy_fee)
            c_shares = int(floor((book["cash"] * float(book["core_weight"])) / unit))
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

    # 2. Execute pending next-open buys scaled by 4-state `entry_size_mult` (1.0 / 0.5 / 0.0)
    max_pos = int(pol["max_positions"])
    if entry_size_mult > 0.0 and len(book["positions"]) < max_pos and book["pending_buys"]:
        sat_eq = book["cash"] + sum(
            p["shares"] * float(bars_today[s]["open"] if _tradable(s) else p["entry_price"])
            for s, p in book["positions"].items()
        )
        slot_budget = (sat_eq / float(max_pos)) * float(entry_size_mult)
        for cand in book["pending_buys"]:
            if len(book["positions"]) >= max_pos:
                break
            sym = cand["symbol"]
            if sym in book["positions"] or not _tradable(sym):
                continue
            raw_o = float(bars_today[sym]["open"])
            fill_o = raw_o * (1.0 + slip)
            unit = fill_o * (1.0 + buy_fee)
            shares = int(floor(min(slot_budget, book["cash"]) / unit))
            if shares <= 0:
                continue
            buy_not = shares * fill_o
            bfee = buy_not * buy_fee
            debit = buy_not + bfee
            book["cash"] = float(book["cash"] - debit)
            book["positions"][sym] = {
                "symbol": sym,
                "name": cand.get("name", sym),
                "entry_date": trade_date,
                "entry_price": raw_o,
                "shares": shares,
                "entry_cost_paid": shares * (fill_o - raw_o) + bfee,
                "entry_notional": debit,
                "peak_price": raw_o,
                "trailing_active": float(pol["trailing_activate_pct"]) <= 0.0,
                "hold_days": 0,
                "signal_score": cand.get("score", 0.0),
                "rationale": cand.get("rationale", []),
            }

    # 3. Intraday SL / Trailing checks & end-of-day exit scheduling (always active regardless of regime)
    for sym in list(book["positions"].keys()):
        pos = book["positions"][sym]
        if not _tradable(sym):
            continue
        b = bars_today[sym]
        o, h, l, c = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"])
        is_entry_day = pos["entry_date"] == trade_date
        if not is_entry_day:
            pos["hold_days"] += 1

        fixed_sl = pos["entry_price"] * (1.0 - float(pol["stop_loss_pct"]))
        trail_sl = pos["peak_price"] * (1.0 - float(pol["trailing_stop_pct"])) if (pol.get("trailing_stop_pct") and pos["trailing_active"]) else -1.0
        eff_sl = max(fixed_sl, trail_sl)

        if (not is_entry_day) and o <= eff_sl:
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

    # 4. EOD mark-to-market
    eod_eq = book["cash"]
    if book["kind"] == "core_satellite" and book.get("core_shares", 0) > 0:
        csym = book["core_symbol"]
        cpx = float(bars_today[csym]["close"]) if _tradable(csym) else float(book["core_entry_price"])
        eod_eq += book["core_shares"] * cpx
    for sym, pos in book["positions"].items():
        px = float(bars_today[sym]["close"]) if _tradable(sym) else float(pos["peak_price"])
        eod_eq += pos["shares"] * px

    book["equity"] = round(float(eod_eq), 2)
    book["last_processed_date"] = trade_date
    book["pending_buys"] = list(next_day_candidates)
    book["equity_history"].append(
        {"date": trade_date, "equity": book["equity"], "cash": round(float(book["cash"]), 2), "n_pos": len(book["positions"])}
    )
    return book


def _sync_blend_books(state: dict) -> None:
    """Update virtual composite (blend) books from their constituent paper books."""
    for bname, b in state["books"].items():
        if b["kind"] != "blend":
            continue
        legs = [state["books"][ln] for ln in b["legs"]]
        weights = b["weights"]
        latest_date = min(lg["last_processed_date"] for lg in legs)
        if b["last_processed_date"] >= latest_date:
            continue
        eq = sum(w * (lg["equity"] / lg["initial_cash"]) * b["initial_cash"] for w, lg in zip(weights, legs))
        cash = sum(w * (lg["cash"] / lg["initial_cash"]) * b["initial_cash"] for w, lg in zip(weights, legs))
        n_pos = sum(len(lg["positions"]) for lg in legs)
        b["equity"] = round(float(eq), 2)
        b["cash"] = round(float(cash), 2)
        b["last_processed_date"] = latest_date
        b["equity_history"].append({"date": latest_date, "equity": b["equity"], "cash": b["cash"], "n_pos": n_pos})


def _load_incoming_updates(market: str, after_date: str, incoming_dir: Path) -> List[Tuple[str, dict, Dict[str, dict]]]:
    """Read confirmed new daily bar JSON files from `incoming_dir/{market}/YYYY-MM-DD.json`."""
    mdir = incoming_dir / market
    if not mdir.exists():
        return []
    out: List[Tuple[str, dict, Dict[str, dict]]] = []
    for fpath in sorted(mdir.glob("*.json")):
        d_str = fpath.stem
        if d_str <= after_date:
            continue
        raw = json.loads(fpath.read_text(encoding="utf-8"))
        bench = raw.get("benchmark")
        bars = raw.get("bars") or {}
        if bench and bars:
            out.append((d_str, bench, bars))
    return out


def update_paper_swing(
    paper_dir: Path = PAPER_DIR,
    incoming_dir: Optional[Path] = None,
    write_report: bool = True,
) -> dict:
    """Ingest any new confirmed daily bar JSONs after `last_processed_date` and advance PAPER books."""
    st_path = paper_dir / "state.json"
    if not st_path.exists():
        raise RuntimeError("PAPER swing ledger not initialized. Run with --init first.")
    state = json.loads(st_path.read_text(encoding="utf-8"))
    inc_root = incoming_dir if incoming_dir is not None else (paper_dir / "incoming")
    kr_names = load_kr_name_map()

    for market in ("KR", "US"):
        as_of = state["market_status"][market]["as_of_date"]
        panel = load_market_panel(market)
        all_incoming = _load_incoming_updates(market, panel.dates[-1], inc_root)
        past_days = [x for x in all_incoming if x[0] <= as_of]
        new_days = [x for x in all_incoming if x[0] > as_of]
        if not new_days:
            continue
        if past_days:
            panel = append_daily_bars_to_panel(panel, past_days)
        model_path = paper_dir / "models" / state["models"][market]["model_file"]

        for d_str, bench_bar, sym_bars in new_days:
            # Entry size multiplier comes from PRIOR day's confirmed 4-state regime
            prev_size_mult = float(state["market_status"][market].get("size_mult", 1.0))
            panel = append_daily_bars_to_panel(panel, [(d_str, bench_bar, sym_bars)])
            sig_info = compute_signals_at_index(panel, model_path, kr_names)

            # Attach today's confirmed MA20 + benchmark bar (for SPY core leg)
            today_bars = {}
            for sym, b in sym_bars.items():
                today_bars[sym] = {**b, "ma20": sig_info["ma20_last"].get(sym)}
            bench_sym = MARKET_CONFIG[market]["benchmark"]
            if bench_sym not in today_bars:
                today_bars[bench_sym] = {**bench_bar, "ma20": None}

            for bname, book in state["books"].items():
                if book["market"] != market or book["kind"] == "blend":
                    continue
                next_cands = sig_info["book_signals"].get(bname, [])
                step_book_one_day(book, d_str, today_bars, next_cands, entry_size_mult=prev_size_mult)

            state["market_status"][market] = {k: v for k, v in sig_info.items() if k not in ("book_signals", "ma20_last")}

    _sync_blend_books(state)
    state["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _write_outputs(state, paper_dir=paper_dir, write_report=write_report)
    return state


def _build_paper_dashboard_html(state: dict) -> str:
    data_json = json.dumps(state, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>JEV 스윙 PAPER 6개 독립 원장 실시간 관찰 대시보드</title>
<style>
  :root {{ --bg:#0b1120; --card:#131c31; --card2:#1b2640; --ink:#e2e8f0; --muted:#94a3b8; --border:#263354; --accent:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Segoe UI",sans-serif; background:var(--bg); color:var(--ink); padding:20px; line-height:1.5; }}
  .wrap {{ max-width:1360px; margin:0 auto; }}
  h1 {{ font-size:22px; margin:0 0 4px; }}
  .sub {{ color:var(--muted); font-size:13px; margin-bottom:14px; }}
  .grid2 {{ display:grid; grid-template-columns:1fr 1fr; gap:14px; margin-bottom:14px; }}
  @media (max-width:900px) {{ .grid2 {{ grid-template-columns:1fr; }} }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; margin-bottom:14px; }}
  .card h2 {{ font-size:16px; margin:0 0 10px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; }}
  .pill {{ display:inline-block; padding:3px 10px; border-radius:999px; font-size:12px; font-weight:700; }}
  .p-BULL {{ background:#22c55e25; color:#4ade80; border:1px solid #22c55e66; }}
  .p-SIDEWAYS {{ background:#f59e0b25; color:#fbbf24; border:1px solid #f59e0b66; }}
  .p-BEAR {{ background:#ef444425; color:#f87171; border:1px solid #ef444466; }}
  .p-SHOCK {{ background:#e11d4833; color:#fb7185; border:1px solid #e11d4888; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ padding:8px 9px; border-bottom:1px solid var(--border); text-align:right; white-space:nowrap; }}
  th:nth-child(1), td:nth-child(1), th:nth-child(2), td:nth-child(2), th:nth-child(3), td:nth-child(3) {{ text-align:left; }}
  th {{ color:var(--muted); }}
  .pos {{ color:#4ade80; font-weight:600; }}
  .neg {{ color:#f87171; font-weight:600; }}
  .tabs {{ display:flex; gap:7px; flex-wrap:wrap; margin-bottom:10px; }}
  .btn {{ background:var(--card2); color:var(--ink); border:1px solid var(--border); padding:6px 12px; border-radius:8px; cursor:pointer; font-size:12.5px; }}
  .btn.active {{ background:var(--accent); color:#0b1120; border-color:var(--accent); font-weight:700; }}
  .plan-grid {{ display:grid; grid-template-columns:repeat(auto-fill, minmax(360px, 1fr)); gap:12px; }}
  .plan-card {{ background:var(--card2); border:1px solid var(--border); border-radius:10px; padding:12px; }}
  .reason {{ background:#0d1526; border:1px solid var(--border); border-radius:8px; padding:8px 10px; font-size:12px; color:#cbd5e1; margin-top:8px; }}
  .reason ul {{ margin:4px 0 0 18px; padding:0; }}
  .bar {{ height:8px; background:linear-gradient(90deg,#22c55e,#f59e0b,#ef4444); border-radius:999px; position:relative; margin:5px 0; }}
  .dot {{ position:absolute; top:-4px; width:12px; height:16px; border-radius:4px; background:#38bdf8; border:2px solid #fff; transform:translateX(-50%); }}
  a {{ color:#38bdf8; text-decoration:none; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>JEV 스윙 PAPER 6개 독립 원장 (바닥탈출 · 돌파 · 핵심-위성 병행 관찰)</h1>
  <div class="sub">
    모드: <b>PAPER 전용 (실주문 잠금)</b> · 갱신 시각: <span id="ts"></span> ·
    <a href="index.html">과거 4.5년 백테스트 차트 →</a> ·
    <a href="../2026-12-20-jev-theme/index.html">주도 테마·바닥 후발주 순위 →</a>
  </div>
  <div class="grid2" id="regimes"></div>
  <div class="card">
    <h2>6개 독립 PAPER 계좌 현황 (국내 3 · 미국 3)</h2>
    <div style="overflow-x:auto"><table id="booksTbl"></table></div>
  </div>
  <div class="card">
    <h2>
      <span>다음 개장 시가 모의 진입 예정 종목 & 매수 근거</span>
      <div class="tabs" id="bTabs" style="margin:0"></div>
    </h2>
    <div id="candBox"></div>
  </div>
</div>
<script>
const ST = {data_json};
document.getElementById('ts').textContent = ST.updated_at || ST.initialized_at;
let selBook = 'KR_BOT5_바닥탈출스윙';

function renderRegimes() {{
  let h = '';
  for (const m of ['KR', 'US']) {{
    const g = ST.market_status[m];
    h += `<div class="card" style="margin:0;border-left:5px solid ${{g.regime==='BULL'?'#22c55e':(g.regime==='SIDEWAYS'?'#f59e0b':'#ef4444')}}">
      <h2><span>${{m==='KR'?'국내 (KOSPI)':'미국 (SPY)'}} 현재 장세 (${{g.as_of_date}})</span>
      <span class="pill p-${{g.regime}}">${{g.regime_label}} · 비중 ${{g.size_pct}}%</span></h2>
      <div style="font-size:13px;color:#cbd5e1">지수 <b>${{g.bench_close.toLocaleString()}}</b> · 20일선 <b>${{g.bench_vs_ma20_pct>=0?'+':''}}${{g.bench_vs_ma20_pct}}%</b> · 60일선 <b>${{g.bench_vs_ma60_pct>=0?'+':''}}${{g.bench_vs_ma60_pct}}%</b> · 20일선 상회 <b>${{g.breadth_ma20_pct}}%</b></div>
      <div class="reason">${{g.regime_reason}}</div>
    </div>`;
  }}
  document.getElementById('regimes').innerHTML = h;
}}

function renderBooks() {{
  let h = `<thead><tr><th>시장</th><th>계좌 (전략)</th><th>유형</th><th>기준일</th><th>초기자금</th><th>현재평가</th><th>누적수익</th><th>보유</th><th>청산</th><th>다음 진입예정</th></tr></thead><tbody>`;
  for (const [name, b] of Object.entries(ST.books)) {{
    const ret = (b.equity / b.initial_cash - 1) * 100;
    const unit = b.market === 'KR' ? '원' : '달러';
    const maxP = b.policy ? b.policy.max_positions : 0;
    const pend = b.kind === 'blend' ? 'A2 50% + BOT5 50%' : (b.pending_buys.length ? Math.min(b.pending_buys.length, maxP) + '종목' : (b.kind==='core_satellite' ? 'SPY60% + 위성0' : '현금대기'));
    h += `<tr>
      <td>${{b.market}}</td><td><b>${{name}}</b></td><td>${{b.style_tag}}</td><td>${{b.last_processed_date}}</td>
      <td>${{b.initial_cash.toLocaleString()}}${{unit}}</td><td>${{b.equity.toLocaleString()}}${{unit}}</td>
      <td class="${{ret>=0?'pos':'neg'}}">${{ret>=0?'+':''}}${{ret.toFixed(2)}}%</td>
      <td>${{Object.keys(b.positions||{{}}).length}}/${{maxP}}</td><td>${{(b.closed_trades||[]).length}}건</td><td>${{pend}}</td>
    </tr>`;
  }}
  document.getElementById('booksTbl').innerHTML = h + '</tbody>';
}}

function setBook(k) {{ selBook = k; renderCands(); }}
function renderCands() {{
  const keys = Object.keys(ST.books).filter(k => ST.books[k].kind !== 'blend');
  document.getElementById('bTabs').innerHTML = keys.map(k =>
    `<button class="btn ${{k===selBook?'active':''}}" onclick="setBook('${{k}}')">${{k}}</button>`
  ).join('');
  const b = ST.books[selBook];
  const cands = b.pending_buys || [];
  const maxP = b.policy.max_positions;
  if (!cands.length) {{
    document.getElementById('candBox').innerHTML = `<div class="reason">${{b.kind==='core_satellite' ? '핵심 SPY 60%는 개장 시가 편입 예정이며, ' : ''}}현재 장세(${{ST.market_status[b.market].regime_label}}) 또는 조건 충족 종목이 없어 <b>신규 스윙 진입을 보류하고 현금을 유지</b>합니다.</div>`;
    return;
  }}
  document.getElementById('candBox').innerHTML = `<div class="plan-grid">` + cands.slice(0, 6).map((c, idx) => {{
    const active = idx < maxP;
    return `<div class="plan-card" style="border-color:${{active?'#38bdf8':'#263354'}}">
      <div style="display:flex;justify-content:space-between;align-items:center">
        <b>#${{idx+1}} ${{c.name}} (${{c.symbol}})</b>
        <span class="pill ${{active?'p-BULL':'p-SIDEWAYS'}}">${{active ? '진입예정 · 비중 ' + c.slot_weight_pct + '%' : '예비'}}</span>
      </div>
      <div style="font-size:12px;color:#cbd5e1;margin-top:4px">직전종가 <b>${{c.last_close.toLocaleString()}}</b> · 손절 <b class="neg">${{c.stop_price.toLocaleString()}}</b> · 트레일링 <b class="pos">${{c.trail_activate_price.toLocaleString()}}</b></div>
      <div style="font-size:11px;color:#94a3b8;margin-top:6px;display:flex;justify-content:space-between"><span>60일 바닥(0%)</span><span>60일 위치 <b>${{c.pos60_pct}}%</b></span><span>꼭대기(100%)</span></div>
      <div class="bar"><div class="dot" style="left:${{Math.min(100,c.pos60_pct)}}%"></div></div>
      <div class="reason"><ul>${{(c.rationale||[]).map(x=>`<li>${{x}}</li>`).join('')}}</ul></div>
    </div>`;
  }}).join('') + `</div>`;
}}

renderRegimes(); renderBooks(); renderCands();
</script>
</body>
</html>
"""


def _write_outputs(state: dict, paper_dir: Path = PAPER_DIR, write_report: bool = True) -> None:
    paper_dir.mkdir(parents=True, exist_ok=True)
    (paper_dir / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    # Signals CSV
    sig_rows = []
    for bname, b in state["books"].items():
        if b["kind"] == "blend":
            continue
        m = b["market"]
        ms = state["market_status"][m]
        for rank, c in enumerate(b["pending_buys"], start=1):
            sig_rows.append(
                {
                    "as_of_date": b["last_processed_date"],
                    "book": bname,
                    "market": m,
                    "regime": ms["regime"],
                    "size_pct": ms["size_pct"],
                    "rank": rank,
                    "symbol": c["symbol"],
                    "name": c["name"],
                    "score": c["score"],
                    "ai_pred_pct": c["ai_pred_pct"],
                    "last_close": c["last_close"],
                    "pos60_pct": c["pos60_pct"],
                    "atr14_pct": c["atr14_pct"],
                    "slot_weight_pct": c["slot_weight_pct"],
                }
            )
    with (paper_dir / "signals.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        fields = ["as_of_date", "book", "market", "regime", "size_pct", "rank", "symbol", "name", "score", "ai_pred_pct", "last_close", "pos60_pct", "atr14_pct", "slot_weight_pct"]
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(sig_rows)

    # Trades CSV
    all_trades = [t for b in state["books"].values() for t in b.get("closed_trades", [])]
    with (paper_dir / "trades.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        tfields = ["book", "market", "symbol", "name", "entry_date", "exit_date", "entry_price", "exit_price", "shares", "hold_days", "gross_pnl", "costs", "net_pnl", "net_ret_pct", "exit_reason"]
        w = csv.DictWriter(fh, fieldnames=tfields)
        w.writeheader()
        w.writerows(all_trades)

    # Daily equity CSV
    eq_rows = [{"book": bname, "market": b["market"], **h} for bname, b in state["books"].items() for h in b["equity_history"]]
    with (paper_dir / "daily_equity.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=["book", "market", "date", "equity", "cash", "n_pos"])
        w.writeheader()
        w.writerows(eq_rows)

    dash_html = _build_paper_dashboard_html(state)
    (paper_dir / "dashboard.html").write_text(dash_html, encoding="utf-8")

    if write_report:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        REPORT_DASH_HTML.write_text(dash_html, encoding="utf-8")
        lines = [
            "# 스윙 PAPER 6개 독립 원장 · 2026-12-21 첫 모의 계획표",
            "",
            f"기준 시각: `{state.get('updated_at') or state['initialized_at']}` · [실시간 PAPER 대시보드](paper-dashboard.html) · [과거 백테스트 차트](index.html)",
            "",
            "## 1. 4단계 시장 장세 (`2026-12-18` 확정 종가 기준)",
            "",
            "| 시장 | 현재 장세 | 적용 비중 | 지수 종가 | 20일선 이격 | 60일선 이격 | 20일선 상회비중 | 근거 |",
            "|---|---|---:|---:|---:|---:|---:|---|",
        ]
        for m in ("KR", "US"):
            ms = state["market_status"][m]
            lines.append(
                f"| {m} | **{ms['regime_label']}** | **{ms['size_pct']}%** | {ms['bench_close']:,.2f} | "
                f"{ms['bench_vs_ma20_pct']:+.2f}% | {ms['bench_vs_ma60_pct']:+.2f}% | {ms['breadth_ma20_pct']:.1f}% | {ms['regime_reason']} |"
            )

        lines.extend(["", "## 2. 6개 독립 스윙 PAPER 계좌 및 다음 시가 예정 종목", ""])
        for bname, b in state["books"].items():
            lines.append(f"### {bname} — *{b['style_tag']}*")
            if b["kind"] == "blend":
                lines.append(f"- 구성: `{b['legs'][0]}` 50% + `{b['legs'][1]}` 50% 자동 합산 원장")
                lines.append("")
                continue
            max_p = b["policy"]["max_positions"]
            if b["kind"] == "core_satellite":
                lines.append(f"- 핵심 `SPY` 60% 매수 보유 + 위성 40% 아래 상위 최대 {max_p}종목 균등 배분")
            if not b["pending_buys"]:
                lines.append("- 진입 후보 없음 (현금 대기)")
            else:
                lines.append("| 순위 | 종목 | 1종목 비중 | 직전종가 | 60일 위치 | AI예측 | 손절가 | 트레일링 활성 |")
                lines.append("|---:|---|---:|---:|---:|---:|---:|---:|")
                for idx, c in enumerate(b["pending_buys"][:6], start=1):
                    mark = " **(진입)**" if idx <= max_p else " (예비)"
                    ai_s = f"{c['ai_pred_pct']:+.2f}%" if c["ai_pred_pct"] is not None else "—"
                    lines.append(
                        f"| {idx} | `{c['symbol']}` {c['name']}{mark} | {c['slot_weight_pct']}% | {c['last_close']:,.2f} | "
                        f"{c['pos60_pct']}% | {ai_s} | {c['stop_price']:,.2f} | {c['trail_activate_price']:,.2f} |"
                    )
            lines.append("")

        lines.extend([
            "## 3. 운영 명령 (PAPER 전용 · 실주문 잠금 · 중복 인증 없음)",
            "```sh",
            "# 현재 6개 계좌 및 다음 개장 진입 계획 조회",
            ".tools/jev-ml/bin/python -B scripts/jev_swing/paper_swing.py --status",
            "# [국내 장 마감 후 15:35 KST~] 확정 일봉 자동 수집 + PAPER 계좌 즉시 반영",
            ".tools/jev-ml/bin/python -B scripts/jev_swing/collect_daily_swing.py --market KR --apply",
            "# [미국 장 마감 후 06:15 KST~] 확정 일봉 자동 수집 + PAPER 계좌 즉시 반영",
            ".tools/jev-ml/bin/python -B scripts/jev_swing/collect_daily_swing.py --market US --apply",
            "```",
        ])
        REPORT_PLAN_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def init_paper_swing(paper_dir: Path = PAPER_DIR, write_report: bool = True) -> dict:
    """Initialize frozen models, 6 isolated PAPER books, and next-day (2026-12-21) signals."""
    model_meta = train_and_freeze_models(paper_dir=paper_dir)
    kr_names = load_kr_name_map()
    market_status: Dict[str, dict] = {}
    all_book_sigs: Dict[str, List[dict]] = {}

    for market in ("KR", "US"):
        panel = load_market_panel(market)
        m_file = paper_dir / "models" / model_meta[market]["model_file"]
        res = compute_signals_at_index(panel, m_file, kr_names)
        market_status[market] = {k: v for k, v in res.items() if k not in ("book_signals", "ma20_last")}
        all_book_sigs.update(res["book_signals"])

    books: Dict[str, dict] = {}
    for bname, spec in BOOK_SPECS.items():
        as_of = market_status[spec["market"]]["as_of_date"]
        bstate = _init_book_state(bname, spec, as_of)
        bstate["pending_buys"] = all_book_sigs.get(bname, [])
        books[bname] = bstate

    state = {
        "schema_version": 2,
        "mode": "PAPER_ONLY",
        "initialized_at": datetime.now().isoformat(timespec="seconds"),
        "models": model_meta,
        "market_status": market_status,
        "books": books,
    }
    _write_outputs(state, paper_dir=paper_dir, write_report=write_report)
    return state


def print_status(paper_dir: Path = PAPER_DIR) -> None:
    st_path = paper_dir / "state.json"
    if not st_path.exists():
        print("Paper swing ledger not initialized. Run with --init first.")
        return
    st = json.loads(st_path.read_text(encoding="utf-8"))
    print(f"=== JEV Daily Swing PAPER 6-Book Status (mode={st['mode']}) ===")
    for m in ("KR", "US"):
        ms = st["market_status"][m]
        print(
            f"[{m}] as_of={ms['as_of_date']} | {ms['regime_label']} (size={ms['size_pct']}%) | "
            f"Bench={ms['bench_close']:,.2f} (vsMA20={ms['bench_vs_ma20_pct']:+.2f}%, vsMA60={ms['bench_vs_ma60_pct']:+.2f}%) | "
            f"Breadth20={ms['breadth_ma20_pct']:.1f}%"
        )
    for bname, b in st["books"].items():
        ret = (b["equity"] / b["initial_cash"] - 1.0) * 100.0
        if b["kind"] == "blend":
            print(f"\n  * {bname} [{b['style_tag']}] | eq={b['equity']:,.0f} ({ret:+.2f}%)")
            continue
        max_p = b["policy"]["max_positions"]
        print(f"\n  * {bname} [{b['style_tag']}] | eq={b['equity']:,.0f} ({ret:+.2f}%) | pos={len(b['positions'])}/{max_p} | closed={len(b['closed_trades'])}")
        if b["pending_buys"]:
            top_str = ", ".join(
                f"{c['name']}({c['symbol']}, 비중{c['slot_weight_pct']}%, 60일위치{c['pos60_pct']}%)"
                for c in b["pending_buys"][:max_p]
            )
            print(f"    -> 다음 시가 진입 예정({min(len(b['pending_buys']), max_p)}종목): {top_str}")
        else:
            extra = " (핵심 SPY 60%만 시가 편입 예정)" if b["kind"] == "core_satellite" and b.get("core_pending_init") else ""
            print(f"    -> 다음 시가 진입 예정: 없음 (현금 대기){extra}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Isolated 6-Book Daily Swing PAPER Observer (PAPER ONLY)")
    parser.add_argument("--init", action="store_true", help="Train frozen models & initialize 6 PAPER swing books")
    parser.add_argument("--update", action="store_true", help="Ingest new daily bar JSONs & update 6 PAPER books")
    parser.add_argument("--status", action="store_true", help="Print read-only 6-book PAPER status & next signals")
    args = parser.parse_args()
    if args.init:
        init_paper_swing()
        print_status()
    elif args.update:
        update_paper_swing()
        print_status()
    else:
        print_status()


if __name__ == "__main__":
    main()
