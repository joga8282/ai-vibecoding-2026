"""Expanded KR Universe (543 stocks: Blue-Chips + Mid-Caps + Liquid Small/Mid-Caps) 4.5y Swing Backtest.

Compares:
  - Base 108 KR symbols vs Expanded ~543 KR symbols (KOSPI + KOSDAQ, dvol >= 3.0B KRW)
  - BOT5 Original vs BOT5_V2 (3-day MA20 breakout window + vol >= 1.2x, keeping MA120 guard)
  - Tier slices: 대형우량주 (>=300억) / 대형+중형 (>=100억) / 중소형주 (30~100억) / KOSPI / KOSDAQ
  - Full 4.5y, Recent 3y, Recent 1y, Year-by-Year (2022H2~2026), Cost 1.5x stress, Ex-Top-1-Symbol
  - Next-day (2026-12-21) candidates on expanded 543-symbol universe using 2026-12-18 frozen model.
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
LGB_LIB = ROOT_DIR / ".tools" / "jev-integration-libs"
if LGB_LIB.exists() and str(LGB_LIB) not in sys.path:
    sys.path.insert(0, str(LGB_LIB))

import lightgbm as lgb  # noqa: E402

from ab_compare import POL_A_SWING_2SLOT, build_high_vol_leader_mask  # noqa: E402
from bottom_study import POL_SWING_BOTTOM, build_causal_bottom_scores  # noqa: E402
from data import MARKET_CONFIG, MarketPanel, load_market_panel  # noqa: E402
from engine import BacktestResult, benchmark_buy_and_hold, run_backtest  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from features import FEATURE_NAMES, _cross_sectional_rank, _rolling_max, _rolling_min, build_features  # noqa: E402
from regime import classify_four_state_regime, describe_regime_at  # noqa: E402
from synergy import build_forward_excess_returns, build_synergy_scores, fit_walk_forward_excess_lgbm  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS, _blend_two_results  # noqa: E402

OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-kr-expanded"
OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-kr-expanded-v1"

PERIODS: List[Tuple[str, str, str]] = [
    ("full_4.5y", "2022-07-01", "2026-12-18"),
    ("recent_3y", "2023-12-19", "2026-12-18"),
    ("recent_1y", "2025-12-19", "2026-12-18"),
]


def build_bot5_v2_scores(
    panel: MarketPanel,
    features: np.ndarray,
    aux: Dict[str, np.ndarray],
    ai_preds: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray]:
    """Strictly causal BOT5_V2: MA120 uptrend + 3-day MA20 breakout window + vol >= 1.2x (+ optional AI > 0)."""
    close, open_, high, low = panel.close, panel.open, panel.high, panel.low
    ma20, ma60, ma120 = aux["ma20"], aux["ma60"], aux["ma120"]
    ret1 = features[:, :, 0]
    ret5 = aux["ret_5d"]
    vol_r = aux["vol_ratio_20d"]
    dvol_rk = aux["dvol_20d_rank"]

    h60 = _rolling_max(high, 60)
    l60 = _rolling_min(low, 60)
    span = h60 - l60
    pos60 = np.where(span > 0, (close - l60) / np.where(span > 0, span, 1.0), np.nan)

    prev_c = np.vstack([np.full((1, panel.n_symbols), np.nan), close[:-1]])
    prev_m20 = np.vstack([np.full((1, panel.n_symbols), np.nan), ma20[:-1]])
    c_gt_m20 = np.isfinite(close) & np.isfinite(ma20) & (close > ma20)
    cross1 = c_gt_m20 & np.isfinite(prev_c) & np.isfinite(prev_m20) & (prev_c <= prev_m20)
    c1_lag1 = np.vstack([np.zeros((1, panel.n_symbols), dtype=bool), cross1[:-1]])
    c1_lag2 = np.vstack([np.zeros((2, panel.n_symbols), dtype=bool), cross1[:-2]])
    cross3 = c_gt_m20 & (cross1 | c1_lag1 | c1_lag2)

    liq = np.isfinite(dvol_rk) & (dvol_rk >= 0.25)
    up120 = np.isfinite(close) & np.isfinite(ma120) & (close > ma120)
    up60 = np.isfinite(close) & np.isfinite(ma60) & (close > ma60)
    bull = np.isfinite(close) & np.isfinite(open_) & (close > open_) & np.isfinite(ret1) & (ret1 > 0.0)
    p_mid = np.isfinite(pos60) & (pos60 >= 0.15) & (pos60 <= 0.65)
    vol12 = np.isfinite(vol_r) & (vol_r >= 1.2)

    c_pull = up120 & up60 & (ma60 > ma120) & (pos60 >= 0.20) & (pos60 <= 0.60) & np.isfinite(ret5) & (ret5 <= -0.02) & bull & vol12 & liq
    c_break3 = up120 & cross3 & p_mid & bull & vol12 & liq
    c_rule = c_break3 | c_pull

    rule_score = np.where(c_rule, 0.50 * (1.0 - pos60) + 0.30 * np.minimum(vol_r / 3.0, 1.0) + 0.20 * aux["rs_60d_rank"], np.nan)
    ai_rk = _cross_sectional_rank(ai_preds)
    c_ai = c_rule & np.isfinite(ai_preds) & (ai_preds > 0.0) & np.isfinite(ai_rk)
    ai_score = np.where(c_ai, 0.55 * ai_rk + 0.45 * (1.0 - pos60), np.nan)
    return rule_score, ai_score


def fit_frozen_excess_lgbm(panel: MarketPanel, features: np.ndarray) -> np.ndarray:
    """Train 23d-purged frozen LightGBM on <= 2026-12-18 to score latest day's (2026-12-18) candidates."""
    cfg = MARKET_CONFIG["KR"]
    rt_cost = cfg["buy_fee"] + cfg["sell_fee"] + cfg["sell_tax"] + 2.0 * cfg["slippage"]
    horizon = 20
    labels = build_forward_excess_returns(panel, horizon=horizon, round_trip_cost=rt_cost)
    last_labeled = panel.n_days - 1 - horizon - 1
    val_end = last_labeled
    val_start = max(0, val_end - 60 + 1)
    train_end = val_start - (horizon + 3)

    x_tr_sl = features[: train_end + 1]
    y_tr_sl = labels[: train_end + 1]
    v_tr = np.isfinite(y_tr_sl) & np.all(np.isfinite(x_tr_sl), axis=-1)
    x_tr, y_tr = x_tr_sl[v_tr], np.clip(y_tr_sl[v_tr], -0.40, 0.40)

    x_va_sl = features[val_start : val_end + 1]
    y_va_sl = labels[val_start : val_end + 1]
    v_va = np.isfinite(y_va_sl) & np.all(np.isfinite(x_va_sl), axis=-1)
    x_va, y_va = x_va_sl[v_va], np.clip(y_va_sl[v_va], -0.40, 0.40)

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
    dtr = lgb.Dataset(x_tr, label=y_tr, feature_name=list(FEATURE_NAMES))
    dva = lgb.Dataset(x_va, label=y_va, reference=dtr, feature_name=list(FEATURE_NAMES))
    booster = lgb.train(
        params,
        dtr,
        num_boost_round=300,
        valid_sets=[dva],
        callbacks=[lgb.early_stopping(stopping_rounds=25, verbose=False)],
    )
    best_iter = int(booster.best_iteration) if booster.best_iteration and booster.best_iteration > 0 else 50
    preds_last = np.full((panel.n_days, panel.n_symbols), np.nan, dtype=np.float64)
    t = panel.n_days - 1
    ok = np.all(np.isfinite(features[t]), axis=-1)
    if np.any(ok):
        preds_last[t, ok] = booster.predict(features[t, ok], num_iteration=best_iter)
    return preds_last


def _pack(universe: str, period: str, strategy: str, res: BacktestResult, stress: BacktestResult | None, sig_days_pct: float = 0.0) -> dict:
    m = res.metrics
    return {
        "universe": universe,
        "period": period,
        "strategy": strategy,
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
        "sig_days_pct": round(sig_days_pct, 1),
    }


def run_study() -> dict:
    # 1. Base 108 comparison reference
    p108 = load_market_panel("KR")
    f108, a108 = build_features(p108)
    _, sm108, _ = classify_four_state_regime(p108, a108)
    ai108, _ = fit_walk_forward_excess_lgbm(p108, f108, horizon=20)
    bot108 = build_causal_bottom_scores(p108, f108, a108, ai108)
    sc108_orig = bot108["BOT5_눌림탈출+2DLGBM"]
    _, sc108_v2 = build_bot5_v2_scores(p108, f108, a108, ai108)

    # 2. Expanded ~543 KR panel
    p_ext, meta = load_expanded_kr_panel()
    f_ext, a_ext = build_features(p_ext)
    st_ext, sm_ext, diag_ext = classify_four_state_regime(p_ext, a_ext)
    cur_reg_ext = describe_regime_at(p_ext, st_ext, sm_ext, diag_ext, p_ext.n_days - 1)
    ai_ext, _ = fit_walk_forward_excess_lgbm(p_ext, f_ext, horizon=20)
    bot_ext = build_causal_bottom_scores(p_ext, f_ext, a_ext, ai_ext)
    sc_ext_bot4 = bot_ext["BOT4_바닥탈출20일선돌파"]
    sc_ext_orig = bot_ext["BOT5_눌림탈출+2DLGBM"]
    sc_ext_v2_rule, sc_ext_v2_ai = build_bot5_v2_scores(p_ext, f_ext, a_ext, ai_ext)

    syn_ext = build_synergy_scores(p_ext, f_ext, a_ext, ai_ext)["SYN2_통합+초과수익LGBM"]
    hv_ext = build_high_vol_leader_mask(a_ext)
    sc_ext_a2 = np.where(hv_ext & np.isfinite(syn_ext) & (syn_ext > 0), syn_ext, np.nan)

    # Tier / exchange boolean masks on expanded panel
    tiers = np.array([meta[s]["tier"] for s in p_ext.symbols])
    exchs = np.array([meta[s]["exchange"] for s in p_ext.symbols])
    mask_large = tiers == "대형우량주"
    mask_large_mid = (tiers == "대형우량주") | (tiers == "중형주")
    mask_small_mid = tiers == "중소형주"
    mask_kospi = exchs == "KOSPI"
    mask_kosdaq = exchs == "KOSDAQ"

    def _sig_density(sc_mat: np.ndarray, allowed: np.ndarray | None = None) -> float:
        sl = sc_mat[-252:]
        if allowed is not None:
            sl = sl[:, allowed]
        return float((np.isfinite(sl).sum(axis=1) > 0).mean() * 100.0)

    rows: List[dict] = []
    yearly: List[dict] = []
    init_cash = float(MARKET_CONFIG["KR"]["initial_cash"])

    for pname, sd, ed in PERIODS:
        bh = benchmark_buy_and_hold(p_ext, sd, ed)
        rows.append(_pack("벤치마크", pname, "B&H (KOSPI0)", bh, bh, 0.0))

        # Base 108 references
        for sname, sc in [
            ("108_BOT5_원본(1일+vol1.4)", sc108_orig),
            ("108_BOT5_V2(3일+vol1.2)", sc108_v2),
        ]:
            r1 = run_backtest(p108, sc, a108["ma20"], POL_SWING_BOTTOM, sd, ed, sname, cost_mult=1.0, size_mult_by_day=sm108)
            s1 = run_backtest(p108, sc, a108["ma20"], POL_SWING_BOTTOM, sd, ed, sname, cost_mult=1.5, size_mult_by_day=sm108)
            rows.append(_pack(f"기존 {p108.n_symbols}종목", pname, sname, r1, s1, _sig_density(sc)))

        # Expanded full universe strategies
        ext_specs = [
            (f"확장 {p_ext.n_symbols}종목", "EXT_BOT4_바닥탈출(규칙전용)", sc_ext_bot4, POL_SWING_BOTTOM, None),
            (f"확장 {p_ext.n_symbols}종목", "EXT_BOT5_원본(1일+vol1.4+AI)", sc_ext_orig, POL_SWING_BOTTOM, None),
            (f"확장 {p_ext.n_symbols}종목", "EXT_BOT5_V2_규칙전용(3일+vol1.2)", sc_ext_v2_rule, POL_SWING_BOTTOM, None),
            (f"확장 {p_ext.n_symbols}종목", "EXT_BOT5_V2(3일+vol1.2+AI)", sc_ext_v2_ai, POL_SWING_BOTTOM, None),
            (f"확장 {p_ext.n_symbols}종목", "EXT_KR_A2_고변동돌파", sc_ext_a2, POL_A_SWING_2SLOT, None),
            # Tier slices on BOT5_V2+AI
            (f"대형우량주({int(mask_large.sum())})", "TIER_대형우량주_BOT5_V2", sc_ext_v2_ai, POL_SWING_BOTTOM, mask_large),
            (f"대형+중형({int(mask_large_mid.sum())})", "TIER_대형+중형_BOT5_V2", sc_ext_v2_ai, POL_SWING_BOTTOM, mask_large_mid),
            (f"중소형주({int(mask_small_mid.sum())})", "TIER_중소형주(30~100억)_BOT5_V2", sc_ext_v2_ai, POL_SWING_BOTTOM, mask_small_mid),
            (f"KOSPI({int(mask_kospi.sum())})", "EXCH_KOSPI_BOT5_V2", sc_ext_v2_ai, POL_SWING_BOTTOM, mask_kospi),
            (f"KOSDAQ({int(mask_kosdaq.sum())})", "EXCH_KOSDAQ_BOT5_V2", sc_ext_v2_ai, POL_SWING_BOTTOM, mask_kosdaq),
        ]
        res_cache: Dict[str, Tuple[BacktestResult, BacktestResult]] = {}
        for u_lbl, sname, sc, pol, mask in ext_specs:
            r1 = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, sname, cost_mult=1.0, allowed_symbols=mask, size_mult_by_day=sm_ext)
            s1 = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, sname, cost_mult=1.5, allowed_symbols=mask, size_mult_by_day=sm_ext)
            res_cache[sname] = (r1, s1)
            rows.append(_pack(u_lbl, pname, sname, r1, s1, _sig_density(sc, mask)))

        # Blend: EXT_BOT5_V2 50% + EXT_KR_A2 50%
        r_bl = _blend_two_results(res_cache["EXT_BOT5_V2(3일+vol1.2+AI)"][0], res_cache["EXT_KR_A2_고변동돌파"][0], 0.50, "EXT_BLEND(V2_50+A2_50)", init_cash)
        s_bl = _blend_two_results(res_cache["EXT_BOT5_V2(3일+vol1.2+AI)"][1], res_cache["EXT_KR_A2_고변동돌파"][1], 0.50, "EXT_BLEND(V2_50+A2_50)", init_cash)
        rows.append(_pack(f"확장 {p_ext.n_symbols}종목", pname, "EXT_BLEND(V2_50+A2_50)", r_bl, s_bl, 0.0))

    # Year-by-year for key strategies
    for yn, sd, ed in YEAR_WINDOWS:
        for sname, panel_u, ma20_u, sm_u, sc_u, pol_u, mask_u in [
            ("108_BOT5_원본", p108, a108["ma20"], sm108, sc108_orig, POL_SWING_BOTTOM, None),
            ("108_BOT5_V2", p108, a108["ma20"], sm108, sc108_v2, POL_SWING_BOTTOM, None),
            ("EXT_BOT5_원본", p_ext, a_ext["ma20"], sm_ext, sc_ext_orig, POL_SWING_BOTTOM, None),
            ("EXT_BOT5_V2(전체)", p_ext, a_ext["ma20"], sm_ext, sc_ext_v2_ai, POL_SWING_BOTTOM, None),
            ("EXT_대형+중형_V2", p_ext, a_ext["ma20"], sm_ext, sc_ext_v2_ai, POL_SWING_BOTTOM, mask_large_mid),
            ("EXT_중소형주_V2", p_ext, a_ext["ma20"], sm_ext, sc_ext_v2_ai, POL_SWING_BOTTOM, mask_small_mid),
            ("EXT_KOSDAQ_V2", p_ext, a_ext["ma20"], sm_ext, sc_ext_v2_ai, POL_SWING_BOTTOM, mask_kosdaq),
        ]:
            ry = run_backtest(panel_u, sc_u, ma20_u, pol_u, sd, ed, sname, cost_mult=1.0, allowed_symbols=mask_u, size_mult_by_day=sm_u)
            yearly.append({
                "year": yn,
                "strategy": sname,
                "cum_ret_pct": round(ry.metrics["cum_ret_pct"], 2),
                "mdd_pct": round(ry.metrics["mdd_pct"], 1),
                "n_trades": int(ry.metrics["n_trades"]),
                "win_rate_pct": round(ry.metrics["win_rate_pct"], 1),
            })

    # 3. Latest day (2026-12-18) candidates on expanded 543 universe using frozen model
    preds_today = fit_frozen_excess_lgbm(p_ext, f_ext)
    bot_today = build_causal_bottom_scores(p_ext, f_ext, a_ext, preds_today)["BOT5_눌림탈출+2DLGBM"]
    _, v2_today = build_bot5_v2_scores(p_ext, f_ext, a_ext, preds_today)

    t = p_ext.n_days - 1
    h60 = _rolling_max(p_ext.high, 60)[t]
    l60 = _rolling_min(p_ext.low, 60)[t]
    pos60_t = np.where(h60 > l60, (p_ext.close[t] - l60) / np.where(h60 > l60, h60 - l60, 1.0) * 100.0, np.nan)

    def _extract_today(sc_mat: np.ndarray) -> List[dict]:
        out = []
        row = sc_mat[t]
        for j in range(p_ext.n_symbols):
            if np.isfinite(row[j]) and row[j] > 0:
                sym = p_ext.symbols[j]
                m = meta[sym]
                lc = float(p_ext.close[t, j])
                out.append({
                    "symbol": sym,
                    "name": m["name"],
                    "exchange": m["exchange"],
                    "tier": m["tier"],
                    "in_base108": m["in_base108"],
                    "dvol20_eok": round(m["dvol20_krw"] / 1e8, 0),
                    "last_close": int(round(lc)),
                    "pos60_pct": round(float(pos60_t[j]), 1),
                    "vol_ratio": round(float(a_ext["vol_ratio_20d"][t, j]), 2),
                    "ai_pred_pct": round(float(preds_today[t, j]) * 100.0, 2),
                    "score": round(float(row[j]), 4),
                    "stop_price": int(round(lc * 0.93)),
                    "trail_activate": int(round(lc * 1.05)),
                })
        out.sort(key=lambda x: (-x["score"], x["symbol"]))
        return out

    today_orig = _extract_today(bot_today)
    today_v2 = _extract_today(v2_today)

    payload = {
        "as_of_date": p_ext.dates[t],
        "n_base108": p108.n_symbols,
        "n_expanded": p_ext.n_symbols,
        "tier_counts": {k: int((tiers == k).sum()) for k in ("대형우량주", "중형주", "중소형주")},
        "exchange_counts": {k: int((exchs == k).sum()) for k in ("KOSPI", "KOSDAQ")},
        "regime_ext": cur_reg_ext,
        "rows": rows,
        "yearly": yearly,
        "today_candidates_orig": today_orig,
        "today_candidates_v2": today_v2,
    }

    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_STUDY_DIR / "expanded_kr_study.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    with (OUT_REPORT_DIR / "summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    _write_markdown(payload)
    return payload


def _write_markdown(d: dict) -> None:
    reg = d["regime_ext"]
    lines = [
        f"# 국내 유니버스 확장 ({d['n_base108']}종목 → {d['n_expanded']}종목: 우량주·중형주·중소형주) 4.5년 바닥탈출 스윙 백테스트 보고서",
        "",
        f"- 기준일: `{d['as_of_date']}` · 대상: KOSPI `{d['exchange_counts']['KOSPI']}` + KOSDAQ `{d['exchange_counts']['KOSDAQ']}` = 총 **`{d['n_expanded']}`종목** (대형우량주 `{d['tier_counts']['대형우량주']}` · 중형주 `{d['tier_counts']['중형주']}` · 중소형주 `{d['tier_counts']['중소형주']}`, 거래대금 30억 미만 초소형주 제외)",
        f"- 확장 유니버스 현재 장세: **{reg['regime_label']}** (비중 {reg['size_pct']}%, 20일선 상회 {reg['breadth_ma20_pct']}% / 60일선 상회 {reg['breadth_ma60_pct']}%)",
        "- 적용 규칙: 엄격 무누수(23일 퍼징 Walk-Forward 2D LightGBM + 4단계 장세 비중 + 왕복 비용 0.33% 및 1.5배 스트레스), 과거 백테스트(생존 편향 포함)이며 수익을 보장하지 않음.",
        "",
    ]
    for pname, plbl in (("full_4.5y", "전체 4.5년 (2022-07 ~ 2026-12)"), ("recent_3y", "최근 3년 (2023-12 ~ 2026-12)"), ("recent_1y", "최근 1년 (2025-12 ~ 2026-12)")):
        lines.append(f"## {plbl}")
        lines.append("| 유니버스 | 전략 | 누적수익 | CAGR | 샤프 | MDD | 거래수 | 승률 | 손익비 | 비용1.5x | 1위제외 | 신호발생일 |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for r in [x for x in d["rows"] if x["period"] == pname]:
            ht = r["n_trades"] > 0
            wr = f"{r['win_rate_pct']:.1f}%" if ht else "—"
            po = f"{r['payoff_ratio']:.2f}" if ht else "—"
            ex1 = f"{r['ex_top_sym_pct']:+.2f}%" if ht else "—"
            sd_s = f"{r['sig_days_pct']:.1f}%" if r["sig_days_pct"] > 0 else "—"
            lines.append(
                f"| {r['universe']} | **{r['strategy']}** | {r['cum_ret_pct']:+.2f}% | {r['cagr_pct']:+.2f}% | "
                f"{r['sharpe']:.2f} | -{r['mdd_pct']:.1f}% | {r['n_trades']} | {wr} | {po} | "
                f"{r['cost_1.5x_pct']:+.2f}% | {ex1} | {sd_s} |"
            )
        lines.append("")

    lines.append("## 연도별 수익률 / MDD 분해 (`2022H2 ~ 2026`)")
    strats = list(dict.fromkeys(r["strategy"] for r in d["yearly"]))
    yrs = [y[0] for y in YEAR_WINDOWS]
    lines.append("| 전략 | " + " | ".join(yrs) + " |")
    lines.append("|---|" + "|".join(["---:"] * len(yrs)) + "|")
    for sn in strats:
        cells = []
        for yn in yrs:
            hit = next(r for r in d["yearly"] if r["strategy"] == sn and r["year"] == yn)
            cells.append(f"{hit['cum_ret_pct']:+.1f}% (-{hit['mdd_pct']:.1f}%)")
        lines.append(f"| **{sn}** | " + " | ".join(cells) + " |")

    lines.append(f"\n## 내일(`2026-12-21`) 시가 진입 후보 ({d['n_expanded']}종목 기준)")
    for lbl, lst in [("BOT5_원본 (1일 돌파 + vol 1.4x + AI>0)", d["today_candidates_orig"]), ("BOT5_V2 (3일 돌파창 + vol 1.2x + AI>0)", d["today_candidates_v2"])]:
        lines.append(f"\n### {lbl} — 총 {len(lst)}개")
        if not lst:
            lines.append("- 진입 후보 없음")
        else:
            lines.append("| 순위 | 종목 | 시장/티어 | 거래대금 | 직전종가 | 60일위치 | 거래량 | AI예측 | 손절(-7%) | 트레일링(+5%) |")
            lines.append("|---:|---|---|---:|---:|---:|---:|---:|---:|---:|")
            for idx, c in enumerate(lst[:10], start=1):
                tag = "" if c["in_base108"] else " ★신규"
                lines.append(
                    f"| {idx} | `{c['symbol']}` {c['name']}{tag} | {c['exchange']}·{c['tier']} | {c['dvol20_eok']:,.0f}억 | "
                    f"{c['last_close']:,} | {c['pos60_pct']:.1f}% | {c['vol_ratio']:.2f}x | {c['ai_pred_pct']:+.2f}% | "
                    f"{c['stop_price']:,} | {c['trail_activate']:,} |"
                )

    (OUT_REPORT_DIR / "analysis.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    out = run_study()
    print(f"=== EXPANDED KR ({out['n_base108']} -> {out['n_expanded']}) SUMMARY ===")
    for p in ("full_4.5y", "recent_3y", "recent_1y"):
        print(f"\n--- {p} ---")
        for r in [x for x in out["rows"] if x["period"] == p]:
            print(
                f"{r['universe']:15s} | {r['strategy']:31s} | ret={r['cum_ret_pct']:+7.2f}% | "
                f"sh={r['sharpe']:+5.2f} | mdd=-{r['mdd_pct']:4.1f}% | n={r['n_trades']:3d} | "
                f"c1.5={r['cost_1.5x_pct']:+7.2f}% | ex1={r['ex_top_sym_pct']:+7.2f}% | sig={r['sig_days_pct']:4.1f}%"
            )
    print(f"\nToday (12/18) BOT5_orig ({len(out['today_candidates_orig'])}): {[(c['name'], c['exchange'], c['tier'], c['pos60_pct']) for c in out['today_candidates_orig'][:8]]}")
    print(f"Today (12/18) BOT5_V2   ({len(out['today_candidates_v2'])}): {[(c['name'], c['exchange'], c['tier'], c['pos60_pct'], c['ai_pred_pct']) for c in out['today_candidates_v2'][:8]]}")
