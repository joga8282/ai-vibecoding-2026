"""Causal Theme Rotation Analysis: Theme Heat, Leaders vs Bottom Laggards ('키맞추기')."""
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
from bottom_study import POL_SHORT_5D, POL_SWING_BOTTOM, build_causal_bottom_scores  # noqa: E402
from data import MarketPanel, load_market_panel  # noqa: E402
from engine import BacktestResult, benchmark_buy_and_hold, run_backtest  # noqa: E402
from features import _cross_sectional_rank, _rolling_max, _rolling_mean, _rolling_min, build_features  # noqa: E402
from paper_swing import load_kr_name_map  # noqa: E402
from regime import classify_four_state_regime, describe_regime_at  # noqa: E402
from strategies import EVAL_PERIODS, POLICY_SWING_TRAIL, fit_walk_forward_lgbm, score_hybrid_rule_lgbm, score_rule_momentum  # noqa: E402
from synergy import build_synergy_scores, fit_walk_forward_excess_lgbm  # noqa: E402

THEMES_PATH = THIS_DIR / "themes.json"
THEME_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-theme-v1"
THEME_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-theme"


def load_themes(market: str) -> Dict[str, List[str]]:
    raw = json.loads(THEMES_PATH.read_text(encoding="utf-8"))
    return raw[market]


def compute_theme_signals(
    panel: MarketPanel,
    features: np.ndarray,
    aux: Dict[str, np.ndarray],
    ai_preds: np.ndarray,
    themes: Dict[str, List[str]],
) -> Tuple[Dict[str, np.ndarray], dict]:
    """Strictly causal (bars <= t) theme heat, leader breakout, and bottom-laggard ('키맞추기') scores."""
    t_len, s_len = panel.close.shape
    close = panel.close
    open_ = panel.open
    high = panel.high
    low = panel.low
    vol = panel.volume
    ma20 = aux["ma20"]
    ma60 = aux["ma60"]
    ma120 = aux["ma120"]
    ret_1d = features[:, :, 0]
    ret_5d = aux["ret_5d"]
    ret_20d = aux["ret_20d"]
    vol_ratio = aux["vol_ratio_20d"]
    dvol_rank = aux["dvol_20d_rank"]
    rs60 = aux["rs_60d_rank"]

    dvol = close * vol
    dvol_ma20 = _rolling_mean(dvol, 20)
    high60 = _rolling_max(high, 60)
    low60 = _rolling_min(low, 60)
    span60 = high60 - low60
    pos60 = np.where(span60 > 0, (close - low60) / np.where(span60 > 0, span60, 1.0), np.nan)

    theme_names = list(themes.keys())
    g_len = len(theme_names)
    theme_idxs: List[List[int]] = [
        [panel.sym_to_idx[s] for s in themes[tn] if s in panel.sym_to_idx]
        for tn in theme_names
    ]
    sym_to_theme = np.full(s_len, -1, dtype=np.int32)
    for g, idxs in enumerate(theme_idxs):
        for sj in idxs:
            sym_to_theme[sj] = g

    # Daily theme metrics (T, G)
    t_ret20 = np.full((t_len, g_len), np.nan, dtype=np.float64)
    t_ret5 = np.full((t_len, g_len), np.nan, dtype=np.float64)
    t_breadth20 = np.full((t_len, g_len), np.nan, dtype=np.float64)
    t_dvol_ratio = np.full((t_len, g_len), np.nan, dtype=np.float64)
    t_leader_ret20 = np.full((t_len, g_len), np.nan, dtype=np.float64)
    t_leader_above_ma20 = np.zeros((t_len, g_len), dtype=bool)
    t_leader_sym_idx = np.full((t_len, g_len), -1, dtype=np.int32)

    for g, idxs in enumerate(theme_idxs):
        if not idxs:
            continue
        r20_g = ret_20d[:, idxs]
        r5_g = ret_5d[:, idxs]
        c_g = close[:, idxs]
        m20_g = ma20[:, idxs]
        dv_g = dvol[:, idxs]
        dv20_g = dvol_ma20[:, idxs]

        # Vectorized nanmean without warnings
        v20 = np.isfinite(r20_g)
        c20 = v20.sum(axis=1)
        t_ret20[:, g] = np.where(c20 >= 2, np.where(v20, r20_g, 0.0).sum(axis=1) / np.maximum(c20, 1), np.nan)

        v5 = np.isfinite(r5_g)
        c5 = v5.sum(axis=1)
        t_ret5[:, g] = np.where(c5 >= 2, np.where(v5, r5_g, 0.0).sum(axis=1) / np.maximum(c5, 1), np.nan)

        vm = np.isfinite(c_g) & np.isfinite(m20_g)
        cm = vm.sum(axis=1)
        t_breadth20[:, g] = np.where(cm >= 2, (vm & (c_g > m20_g)).sum(axis=1) / np.maximum(cm, 1), np.nan)

        vdv = np.isfinite(dv_g) & np.isfinite(dv20_g) & (dv20_g > 0)
        s_dv = np.where(vdv, dv_g, 0.0).sum(axis=1)
        s_dv20 = np.where(vdv, dv20_g, 0.0).sum(axis=1)
        t_dvol_ratio[:, g] = np.where(s_dv20 > 0, s_dv / np.maximum(s_dv20, 1.0), np.nan)

        # Theme leader = highest ret_20d stock inside theme on day t
        safe_r20 = np.where(v20, r20_g, -1e9)
        best_local = np.argmax(safe_r20, axis=1)
        for day_i in range(t_len):
            if c20[day_i] >= 2:
                loc = int(best_local[day_i])
                sj = idxs[loc]
                t_leader_ret20[day_i, g] = float(r20_g[day_i, loc])
                t_leader_sym_idx[day_i, g] = sj
                t_leader_above_ma20[day_i, g] = bool(
                    np.isfinite(close[day_i, sj]) and np.isfinite(ma20[day_i, sj]) and close[day_i, sj] > ma20[day_i, sj]
                )

    # Theme Heat Score & Rank across themes per day
    rk_r20 = _cross_sectional_rank(t_ret20)
    rk_r5 = _cross_sectional_rank(t_ret5)
    rk_dv = _cross_sectional_rank(t_dvol_ratio)
    heat_score = 0.35 * rk_r20 + 0.25 * rk_r5 + 0.25 * t_breadth20 + 0.15 * rk_dv
    heat_rank = _cross_sectional_rank(heat_score)

    # Hot theme on day t: top ~30% (top 3~4 of 12~13 themes), breadth >= 50%, theme_ret20 > 0, leader > MA20
    hot_theme = (
        np.isfinite(heat_rank) & (heat_rank >= 0.70)
        & np.isfinite(t_breadth20) & (t_breadth20 >= 0.50)
        & np.isfinite(t_ret20) & (t_ret20 > 0.0)
        & t_leader_above_ma20
    )

    # Map theme-level metrics back to each stock (T, S)
    stock_hot = np.zeros((t_len, s_len), dtype=bool)
    stock_heat = np.full((t_len, s_len), np.nan, dtype=np.float64)
    stock_leader_r20 = np.full((t_len, s_len), np.nan, dtype=np.float64)
    stock_in_theme_rank = np.full((t_len, s_len), np.nan, dtype=np.float64)

    for g, idxs in enumerate(theme_idxs):
        if not idxs:
            continue
        r20_g = ret_20d[:, idxs]
        in_rk = _cross_sectional_rank(r20_g)
        for loc, sj in enumerate(idxs):
            stock_hot[:, sj] = hot_theme[:, g]
            stock_heat[:, sj] = heat_score[:, g]
            stock_leader_r20[:, sj] = t_leader_ret20[:, g]
            stock_in_theme_rank[:, sj] = in_rk[:, loc]

    liq = np.isfinite(dvol_rank) & (dvol_rank >= 0.25)
    bull_day = np.isfinite(close) & np.isfinite(open_) & (close > open_) & np.isfinite(ret_1d) & (ret_1d > 0.0)
    lag_gap = stock_leader_r20 - ret_20d

    # TH1: 주도 테마 대장주 돌파 (Hot theme + 테마 내 상위 30% + 정배열 + 60일 고점 근접)
    c_th1 = (
        stock_hot & np.isfinite(stock_in_theme_rank) & (stock_in_theme_rank >= 0.70)
        & np.isfinite(close) & np.isfinite(ma20) & np.isfinite(ma60)
        & (close > ma20) & (ma20 > ma60) & np.isfinite(pos60) & (pos60 >= 0.75) & liq
    )
    s_th1 = np.where(c_th1, 0.5 * stock_heat + 0.5 * rs60, np.nan)

    # TH2: 주도 테마 바닥·덜 오른 후발주 ("키맞추기"):
    #   - Hot theme (대장주가 20일 +10% 이상 상승 & 대장주 > MA20 유지)
    #   - 본인은 대장주 대비 최소 5%p 이상 덜 올랐고, 60일 고저 15~68% 바닥/중하단 구간
    #   - 본인에게도 실제 양봉 반등 + 거래량 1.2배+ 수급 유입 확인 (만년 소외주 차단)
    c_th2 = (
        stock_hot & np.isfinite(stock_leader_r20) & (stock_leader_r20 >= 0.10)
        & np.isfinite(lag_gap) & (lag_gap >= 0.05)
        & np.isfinite(pos60) & (pos60 >= 0.15) & (pos60 <= 0.68)
        & bull_day & np.isfinite(vol_ratio) & (vol_ratio >= 1.2)
        & np.isfinite(close) & np.isfinite(ma20) & (close > ma20) & liq
    )
    s_th2 = np.where(c_th2, 0.45 * stock_heat + 0.30 * np.minimum(vol_ratio / 3.0, 1.0) + 0.25 * (1.0 - pos60), np.nan)

    # TH3: 주도 테마 바닥 후발주 + 2D LightGBM 필터·랭킹 (TH2 + AI pred > 0)
    ai_rk = _cross_sectional_rank(ai_preds)
    c_th3 = c_th2 & np.isfinite(ai_preds) & (ai_preds > 0.0) & np.isfinite(ai_rk)
    s_th3 = np.where(c_th3, 0.6 * ai_rk + 0.4 * stock_heat, np.nan)

    # TH4: 주도 테마 대장주 + 바닥 후발주 통합 + 2D LightGBM (Hot theme only!)
    c_th4 = (c_th1 | c_th2) & np.isfinite(ai_preds) & (ai_preds > 0.0) & np.isfinite(ai_rk)
    s_th4 = np.where(c_th4, 0.55 * ai_rk + 0.45 * stock_heat, np.nan)

    # Snapshot of latest day's Theme Ranking Table (for dashboard!)
    last_i = t_len - 1
    kr_names = load_kr_name_map() if panel.market == "KR" else {}
    latest_themes = []
    for g, tn in enumerate(theme_names):
        idxs = theme_idxs[g]
        if not idxs or not np.isfinite(heat_score[last_i, g]):
            continue
        lsj = int(t_leader_sym_idx[last_i, g])
        leader_sym = panel.symbols[lsj] if lsj >= 0 else ""
        leader_name = kr_names.get(leader_sym, leader_sym) if leader_sym else "—"
        # Find laggards inside this theme on last_i
        laggards = []
        for sj in idxs:
            if sj == lsj:
                continue
            p60 = pos60[last_i, sj]
            r20 = ret_20d[last_i, sj]
            vr = vol_ratio[last_i, sj]
            c_v = close[last_i, sj]
            m20_v = ma20[last_i, sj]
            if np.isfinite(p60) and p60 <= 0.68 and np.isfinite(r20) and np.isfinite(c_v) and np.isfinite(m20_v):
                sym = panel.symbols[sj]
                laggards.append(
                    {
                        "symbol": sym,
                        "name": kr_names.get(sym, sym) if panel.market == "KR" else sym,
                        "pos60_pct": round(float(p60) * 100.0, 1),
                        "ret20_pct": round(float(r20) * 100.0, 1),
                        "vol_ratio": round(float(vr), 2) if np.isfinite(vr) else 0.0,
                        "above_ma20": bool(c_v > m20_v),
                        "triggered_th2": bool(c_th2[last_i, sj]),
                    }
                )
        laggards.sort(key=lambda x: (-int(x["triggered_th2"]), -int(x["above_ma20"]), x["pos60_pct"]))
        latest_themes.append(
            {
                "theme": tn,
                "n_stocks": len(idxs),
                "is_hot": bool(hot_theme[last_i, g]),
                "heat_score": round(float(heat_score[last_i, g]) * 100.0, 1),
                "ret5_pct": round(float(t_ret5[last_i, g]) * 100.0, 2),
                "ret20_pct": round(float(t_ret20[last_i, g]) * 100.0, 2),
                "breadth20_pct": round(float(t_breadth20[last_i, g]) * 100.0, 1),
                "dvol_ratio": round(float(t_dvol_ratio[last_i, g]), 2) if np.isfinite(t_dvol_ratio[last_i, g]) else 1.0,
                "leader": {
                    "symbol": leader_sym,
                    "name": leader_name,
                    "ret20_pct": round(float(t_leader_ret20[last_i, g]) * 100.0, 1),
                    "above_ma20": bool(t_leader_above_ma20[last_i, g]),
                },
                "laggards": laggards[:4],
            }
        )
    latest_themes.sort(key=lambda x: -x["heat_score"])

    return (
        {
            "TH1_주도테마_대장주돌파": s_th1,
            "TH2_주도테마_바닥후발주": s_th2,
            "TH3_주도테마_후발주+AI": s_th3,
            "TH4_주도테마_대장+후발+AI": s_th4,
        },
        {"as_of_date": panel.dates[last_i], "themes": latest_themes},
    )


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


def run_theme_study(save: bool = True) -> dict:
    rows: List[dict] = []
    latest_snapshots: Dict[str, dict] = {}
    current_regimes: Dict[str, dict] = {}

    for market in ("KR", "US"):
        panel = load_market_panel(market)
        features, aux = build_features(panel)
        ma20 = aux["ma20"]
        states, size_mult, diag = classify_four_state_regime(panel, aux)
        current_regimes[market] = describe_regime_at(panel, states, size_mult, diag, panel.n_days - 1)

        if market == "KR":
            ai_preds, _ = fit_walk_forward_excess_lgbm(panel, features, horizon=20)
            old_syn = build_synergy_scores(panel, features, aux, ai_preds)
            ref_b1 = old_syn["SYN2_통합+초과수익LGBM"]
            hv = build_high_vol_leader_mask(aux)
            ref_break = np.where(hv & np.isfinite(ref_b1) & (ref_b1 > 0), ref_b1, np.nan)
            bot_map = build_causal_bottom_scores(panel, features, aux, ai_preds)
            ref_bot = bot_map["BOT5_눌림탈출+2DLGBM"]
        else:
            ai_preds, _ = fit_walk_forward_lgbm(panel, features, horizon=20)
            old_s2 = score_rule_momentum(panel, aux, use_regime=False)
            ref_break = score_hybrid_rule_lgbm(old_s2, ai_preds, min_pred=0.0)
            bot_map = build_causal_bottom_scores(panel, features, aux, ai_preds)
            ref_bot = bot_map["BOT1_단순60일바닥(역추세)"]

        themes = load_themes(market)
        th_scores, snap = compute_theme_signals(panel, features, aux, ai_preds, themes)
        latest_snapshots[market] = snap

        for period_key, (p_start, p_end) in EVAL_PERIODS.items():
            bh = benchmark_buy_and_hold(panel, p_start, p_end, cost_mult=1.0)
            rows.append(_pack(market, period_key, "벤치마크", bh, bh))

            # Non-theme baselines (4-state regime)
            if market == "KR":
                rb = run_backtest(panel, ref_break, ma20, POL_A_SWING_2SLOT, p_start, p_end, "비테마_기존돌파(KR_A2)", cost_mult=1.0, size_mult_by_day=size_mult)
                rbs = run_backtest(panel, ref_break, ma20, POL_A_SWING_2SLOT, p_start, p_end, "비테마_기존돌파(KR_A2)", cost_mult=1.5, size_mult_by_day=size_mult)
                rt = run_backtest(panel, ref_bot, ma20, POL_SWING_BOTTOM, p_start, p_end, "비테마_바닥탈출(KR_BOT5)", cost_mult=1.0, size_mult_by_day=size_mult)
                rts = run_backtest(panel, ref_bot, ma20, POL_SWING_BOTTOM, p_start, p_end, "비테마_바닥탈출(KR_BOT5)", cost_mult=1.5, size_mult_by_day=size_mult)
            else:
                rb = run_backtest(panel, ref_break, ma20, POLICY_SWING_TRAIL, p_start, p_end, "비테마_기존돌파(US_B1)", cost_mult=1.0, size_mult_by_day=size_mult)
                rbs = run_backtest(panel, ref_break, ma20, POLICY_SWING_TRAIL, p_start, p_end, "비테마_기존돌파(US_B1)", cost_mult=1.5, size_mult_by_day=size_mult)
                rt = run_backtest(panel, ref_bot, ma20, POL_SHORT_5D, p_start, p_end, "비테마_과매도단기(US_BOT1)", cost_mult=1.0, size_mult_by_day=size_mult)
                rts = run_backtest(panel, ref_bot, ma20, POL_SHORT_5D, p_start, p_end, "비테마_과매도단기(US_BOT1)", cost_mult=1.5, size_mult_by_day=size_mult)
            rows.append(_pack(market, period_key, "기존기준", rb, rbs))
            rows.append(_pack(market, period_key, "기존기준", rt, rts))

            # Theme strategies
            for name, sc in th_scores.items():
                pol = POL_SWING_BOTTOM if "후발주" in name else POLICY_SWING_TRAIL
                r = run_backtest(panel, sc, ma20, pol, p_start, p_end, name, cost_mult=1.0, size_mult_by_day=size_mult)
                rs = run_backtest(panel, sc, ma20, pol, p_start, p_end, name, cost_mult=1.5, size_mult_by_day=size_mult)
                rows.append(_pack(market, period_key, "중기스윙", r, rs))

                # Also test short 3~5d for TH2 laggards!
                if name == "TH2_주도테마_바닥후발주":
                    r_sh = run_backtest(panel, sc, ma20, POL_SHORT_5D, p_start, p_end, "TH2_후발주_단기3~5일", cost_mult=1.0, size_mult_by_day=size_mult)
                    r_shs = run_backtest(panel, sc, ma20, POL_SHORT_5D, p_start, p_end, "TH2_후발주_단기3~5일", cost_mult=1.5, size_mult_by_day=size_mult)
                    rows.append(_pack(market, period_key, "단기3~5일", r_sh, r_shs))

    payload = {
        "current_regimes": current_regimes,
        "latest_themes": latest_snapshots,
        "rows": rows,
    }
    if save:
        THEME_STUDY_DIR.mkdir(parents=True, exist_ok=True)
        THEME_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        (THEME_STUDY_DIR / "theme_study.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        with (THEME_REPORT_DIR / "theme_comparison.csv").open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    return payload


if __name__ == "__main__":
    data = run_theme_study(save=True)
    for m in ("KR", "US"):
        print(f"\n=== TODAY'S THEME HEAT RANKING ({m} · {data['latest_themes'][m]['as_of_date']}) ===")
        for idx, t in enumerate(data["latest_themes"][m]["themes"][:6], start=1):
            hot = "★주도" if t["is_hot"] else "     "
            lgs = ", ".join(f"{x['name']}(60d:{x['pos60_pct']}%)" for x in t["laggards"][:2])
            print(
                f"  {idx:2d}. {hot} {t['theme']:14s} | 열기={t['heat_score']:5.1f} | 20일={t['ret20_pct']:+6.2f}% | "
                f"확산={t['breadth20_pct']:5.1f}% | 대장={t['leader']['name']}({t['leader']['ret20_pct']:+.1f}%) | 후발={lgs}"
            )
    for period in ("full_4.5y", "recent_3y"):
        print(f"\n=== THEME ROTATION BACKTEST | {period} ===")
        print(f"{'Mkt':3s} {'Horizon':8s} {'Strategy':26s} {'CumRet%':>8s} {'CAGR%':>7s} {'Shrp':>5s} {'MDD%':>6s} {'Trds':>5s} {'Win%':>6s} {'Pay':>5s} {'C1.5x':>8s}")
        for r in data["rows"]:
            if r["period"] == period:
                c15 = f"{r['cost_1.5x_pct']:+.1f}%" if r["cost_1.5x_pct"] is not None else "n/a"
                print(
                    f"{r['market']:3s} {r['horizon']:8s} {r['strategy']:26s} {r['cum_ret_pct']:+7.2f}% "
                    f"{r['cagr_pct']:+6.2f}% {r['sharpe']:5.2f} {r['mdd_pct']:5.1f}% {r['n_trades']:5d} "
                    f"{r['win_rate_pct']:5.1f}% {r['payoff_ratio']:5.2f} {c15:>8s}"
                )
