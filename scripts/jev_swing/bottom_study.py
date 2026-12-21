"""Causal (strictly point-in-time) Bottom / Pullback / Early-Base-Breakout Backtest Study.

Explicitly separates EX-POST hindsight ("looked like bottom after rallying +50%")
from CAUSAL pre-entry bottom/pullback rules knowable at day `t` close.
Tests 5 pre-declared causal bottom/pullback strategies across:
  - Same-day (0d open->close)
  - Short swing (3~5d)
  - Medium trailing swing (1~3w)
and compares directly against existing breakout leaders (`KR_A2`, `KR_B1`, `US_B1`).
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from ab_compare import POL_A_SWING_2SLOT, build_high_vol_leader_mask, combine_core_satellite  # noqa: E402
from data import MARKET_CONFIG, MarketPanel, load_market_panel  # noqa: E402
from engine import BacktestResult, ExitPolicy, benchmark_buy_and_hold, run_backtest  # noqa: E402
from features import _cross_sectional_rank, _rolling_max, _rolling_mean, _rolling_min, _rolling_std, build_features  # noqa: E402
from regime import classify_four_state_regime  # noqa: E402
from strategies import EVAL_PERIODS, POLICY_SWING_TRAIL, fit_walk_forward_lgbm, score_hybrid_rule_lgbm, score_rule_momentum  # noqa: E402
from synergy import build_synergy_scores, fit_walk_forward_excess_lgbm  # noqa: E402
from traders6 import run_intraday_open_to_close  # noqa: E402

BOT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-bottom-v1"
BOT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-bottom"

POL_SHORT_5D = ExitPolicy(
    name="short_5d_bounce",
    stop_loss_pct=0.05,
    take_profit_pct=None,
    trailing_stop_pct=0.05,
    trailing_activate_pct=0.03,
    exit_below_ma20_after_days=None,
    max_hold_days=5,
    max_positions=5,
)

POL_SWING_BOTTOM = ExitPolicy(
    name="swing_bottom_trail",
    stop_loss_pct=0.07,
    take_profit_pct=None,
    trailing_stop_pct=0.10,
    trailing_activate_pct=0.05,
    exit_below_ma20_after_days=15,  # give bottom entries slightly more room to clear MA20
    max_hold_days=60,
    max_positions=5,
)


def build_causal_bottom_scores(
    panel: MarketPanel,
    features: np.ndarray,
    aux: Dict[str, np.ndarray],
    ai_preds: np.ndarray,
) -> Dict[str, np.ndarray]:
    """Build 5 strictly causal (bars <= t only) bottom / pullback / early-base score matrices."""
    close = panel.close
    open_ = panel.open
    high = panel.high
    low = panel.low
    t_len, s_len = close.shape

    ma20 = aux["ma20"]
    ma60 = aux["ma60"]
    ma120 = aux["ma120"]
    c_vs_20 = aux["close_vs_ma20"]
    ret_1d = features[:, :, 0]
    ret_5d = aux["ret_5d"]
    vol_ratio = aux["vol_ratio_20d"]
    dvol_rank = aux["dvol_20d_rank"]
    rs120 = aux["rs_120d_rank"]
    rs60 = aux["rs_60d_rank"]

    high60 = _rolling_max(high, 60)
    low60 = _rolling_min(low, 60)
    span60 = high60 - low60
    pos60 = np.where(span60 > 0, (close - low60) / np.where(span60 > 0, span60, 1.0), np.nan)

    high20 = _rolling_max(high, 20)
    low20 = _rolling_min(low, 20)
    span20 = high20 - low20
    pos20 = np.where(span20 > 0, (close - low20) / np.where(span20 > 0, span20, 1.0), np.nan)

    std20 = _rolling_std(close, 20)
    bb_low = ma20 - 1.8 * std20

    prev_close = np.vstack([np.full((1, s_len), np.nan), close[:-1]])
    prev_ma20 = np.vstack([np.full((1, s_len), np.nan), ma20[:-1]])
    liq = np.isfinite(dvol_rank) & (dvol_rank >= 0.30)
    bull_candle = np.isfinite(close) & np.isfinite(open_) & (close > open_) & np.isfinite(ret_1d) & (ret_1d > 0.005)

    # BOT1: 단순 60일 바닥 매수 (사전 60일 고저 0~35% + 최근 5일 하락 — 순수 낙폭과대/역추세 테스트)
    c1 = np.isfinite(pos60) & (pos60 <= 0.35) & np.isfinite(ret_5d) & (ret_5d < -0.02) & liq
    s1 = np.where(c1, 1.0 - pos60, np.nan)

    # BOT2: 과매도 반등 확인 (장기 상승 추세 close > ma120 + BB하단/20일선 -4% 이하 + 당일 양봉 반등)
    c2 = (
        np.isfinite(close) & np.isfinite(ma120) & np.isfinite(bb_low) & np.isfinite(pos20)
        & (close > ma120) & ((close <= bb_low) | (c_vs_20 <= -0.04))
        & (pos20 <= 0.35) & bull_candle & np.isfinite(vol_ratio) & (vol_ratio >= 1.1) & liq
    )
    s2 = np.where(c2, np.where(np.isfinite(rs120), rs120, 0.5) * (1.0 - np.clip(pos20, 0, 1)), np.nan)

    # BOT3: 장기 주도주 깊은 눌림 반등 (close > ma120 & ma60 > ma120 & RS120 상위 40% + 20일 하단 0~40% + 양봉 반등)
    c3 = (
        np.isfinite(close) & np.isfinite(ma60) & np.isfinite(ma120) & np.isfinite(rs120) & np.isfinite(pos20)
        & (close > ma120) & (ma60 > ma120) & (rs120 >= 0.60)
        & (pos20 <= 0.40) & (c_vs_20 <= 0.01) & bull_candle & np.isfinite(vol_ratio) & (vol_ratio >= 1.0) & liq
    )
    s3 = np.where(c3, 0.6 * rs120 + 0.4 * (1.0 - pos20), np.nan)

    # BOT4: 바닥 탈출 초입 변곡 (60일 중하단 20~60% 구간에서 20일선 상향 첫 돌파 + 거래량 1.4배 + ma120 위)
    crossed_ma20 = (
        np.isfinite(prev_close) & np.isfinite(prev_ma20) & np.isfinite(close) & np.isfinite(ma20)
        & (prev_close <= prev_ma20) & (close > ma20)
    )
    c4 = (
        crossed_ma20 & np.isfinite(pos60) & (pos60 >= 0.20) & (pos60 <= 0.65)
        & np.isfinite(ma120) & (close > ma120)
        & bull_candle & np.isfinite(vol_ratio) & (vol_ratio >= 1.4) & liq
    )
    s4 = np.where(c4, np.where(np.isfinite(rs60), rs60, 0.5) * np.minimum(vol_ratio, 3.0), np.nan)

    # BOT5: 눌림·바닥탈출 + 2D LightGBM 필터·랭킹 (BOT2 | BOT3 | BOT4 + AI pred > 0)
    ai_rank = _cross_sectional_rank(ai_preds)
    c5 = (c2 | c3 | c4) & np.isfinite(ai_preds) & (ai_preds > 0.0) & np.isfinite(ai_rank)
    s5 = np.where(c5, ai_rank, np.nan)

    return {
        "BOT1_단순60일바닥(역추세)": s1,
        "BOT2_과매도BB하단반등": s2,
        "BOT3_주도주깊은눌림반등": s3,
        "BOT4_바닥탈출20일선돌파": s4,
        "BOT5_눌림탈출+2DLGBM": s5,
    }


def _pack(market: str, period: str, horizon: str, res: BacktestResult, stress: BacktestResult | None) -> dict:
    m = res.metrics
    return {
        "market": market,
        "period": period,
        "horizon": horizon,
        "strategy": res.strategy,
        "cum_ret_pct": round(m["cum_ret_pct"], 2),
        "cagr_pct": round(m["cagr_pct"], 2),
        "sharpe": round(m["sharpe"], 2),
        "mdd_pct": round(m["mdd_pct"], 1),
        "n_trades": int(m["n_trades"]),
        "win_rate_pct": round(m["win_rate_pct"], 1),
        "payoff_ratio": round(m["payoff_ratio"], 2),
        "avg_hold_days": round(m["avg_hold_days"], 1),
        "cost_1.5x_pct": round(stress.metrics["cum_ret_pct"], 2) if stress else None,
        "ex_top_sym_pct": round(m["net_ex_top_sym_pct"], 2),
    }


def run_bottom_study(save: bool = True) -> dict:
    rows: List[dict] = []

    for market in ("KR", "US"):
        panel = load_market_panel(market)
        features, aux = build_features(panel)
        ma20 = aux["ma20"]
        _, size_mult, _ = classify_four_state_regime(panel, aux)
        regime_bool = size_mult > 0.0

        if market == "KR":
            ai_preds, _ = fit_walk_forward_excess_lgbm(panel, features, horizon=20)
            old_syn = build_synergy_scores(panel, features, aux, ai_preds)
            ref_b1 = old_syn["SYN2_통합+초과수익LGBM"]
            hv = build_high_vol_leader_mask(aux)
            ref_a2 = np.where(hv & np.isfinite(ref_b1) & (ref_b1 > 0), ref_b1, np.nan)
        else:
            ai_preds, _ = fit_walk_forward_lgbm(panel, features, horizon=20)
            old_s2 = score_rule_momentum(panel, aux, use_regime=False)
            ref_b1 = score_hybrid_rule_lgbm(old_s2, ai_preds, min_pred=0.0)
            ref_a2 = None

        bot_scores = build_causal_bottom_scores(panel, features, aux, ai_preds)

        for period_key, (p_start, p_end) in EVAL_PERIODS.items():
            bh = benchmark_buy_and_hold(panel, p_start, p_end, cost_mult=1.0)
            rows.append(_pack(market, period_key, "벤치마크", bh, bh))

            # Reference breakout winners (4-state regime)
            if market == "KR":
                r_ref = run_backtest(panel, ref_a2, ma20, POL_A_SWING_2SLOT, p_start, p_end, "기준_돌파형(KR_A2_4단계)", cost_mult=1.0, size_mult_by_day=size_mult)
                r_refs = run_backtest(panel, ref_a2, ma20, POL_A_SWING_2SLOT, p_start, p_end, "기준_돌파형(KR_A2_4단계)", cost_mult=1.5, size_mult_by_day=size_mult)
            else:
                r_ref = run_backtest(panel, ref_b1, ma20, POLICY_SWING_TRAIL, p_start, p_end, "기준_돌파형(US_B1_4단계)", cost_mult=1.0, size_mult_by_day=size_mult)
                r_refs = run_backtest(panel, ref_b1, ma20, POLICY_SWING_TRAIL, p_start, p_end, "기준_돌파형(US_B1_4단계)", cost_mult=1.5, size_mult_by_day=size_mult)
            rows.append(_pack(market, period_key, "중기스윙(기준)", r_ref, r_refs))

            best_bot_res = None
            best_bot_s = None
            for name, sc in bot_scores.items():
                # 1) Same-day (0d)
                sc_reg = np.where(regime_bool[:, None], sc, np.nan)
                r0 = run_intraday_open_to_close(panel, sc_reg, p_start, p_end, name, cost_mult=1.0, max_positions=5)
                r0s = run_intraday_open_to_close(panel, sc_reg, p_start, p_end, name, cost_mult=1.5, max_positions=5)
                rows.append(_pack(market, period_key, "H0_당일(0일)", r0, r0s))

                # 2) Short 3~5d bounce swing (4-state regime)
                r1 = run_backtest(panel, sc, ma20, POL_SHORT_5D, p_start, p_end, name, cost_mult=1.0, size_mult_by_day=size_mult)
                r1s = run_backtest(panel, sc, ma20, POL_SHORT_5D, p_start, p_end, name, cost_mult=1.5, size_mult_by_day=size_mult)
                rows.append(_pack(market, period_key, "H1_단기3~5일", r1, r1s))

                # 3) Medium trailing swing (4-state regime)
                r2 = run_backtest(panel, sc, ma20, POL_SWING_BOTTOM, p_start, p_end, name, cost_mult=1.0, size_mult_by_day=size_mult)
                r2s = run_backtest(panel, sc, ma20, POL_SWING_BOTTOM, p_start, p_end, name, cost_mult=1.5, size_mult_by_day=size_mult)
                rows.append(_pack(market, period_key, "H2_중기스윙", r2, r2s))

                if name == "BOT5_눌림탈출+2DLGBM":
                    best_bot_res, best_bot_s = r2, r2s

            # 4) Portfolio blend: 50% Breakout + 50% Causal Pullback/Base (BOT5)
            if best_bot_res is not None:
                blend = combine_core_satellite(r_ref, best_bot_res, 0.50, "결합_돌파50+눌림탈출50", cost_mult=1.0)
                blends = combine_core_satellite(r_refs, best_bot_s, 0.50, "결합_돌파50+눌림탈출50", cost_mult=1.5)
                rows.append(_pack(market, period_key, "H2_중기스윙(결합)", blend, blends))

    payload = {"rows": rows}
    if save:
        BOT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
        BOT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        (BOT_STUDY_DIR / "bottom.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        with (BOT_REPORT_DIR / "bottom.csv").open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    return payload


if __name__ == "__main__":
    data = run_bottom_study(save=True)
    for period in ("full_4.5y", "recent_3y"):
        print(f"\n=== CAUSAL BOTTOM / PULLBACK STUDY | {period} ===")
        print(f"{'Mkt':3s} {'Horizon':14s} {'Strategy':24s} {'CumRet%':>8s} {'CAGR%':>7s} {'Shrp':>5s} {'MDD%':>6s} {'Trds':>5s} {'Win%':>6s} {'Pay':>5s} {'C1.5x':>8s}")
        for r in data["rows"]:
            if r["period"] == period:
                c15 = f"{r['cost_1.5x_pct']:+.1f}%" if r["cost_1.5x_pct"] is not None else "n/a"
                print(
                    f"{r['market']:3s} {r['horizon']:14s} {r['strategy']:24s} {r['cum_ret_pct']:+7.2f}% "
                    f"{r['cagr_pct']:+6.2f}% {r['sharpe']:5.2f} {r['mdd_pct']:5.1f}% {r['n_trades']:5d} "
                    f"{r['win_rate_pct']:5.1f}% {r['payoff_ratio']:5.2f} {c15:>8s}"
                )
