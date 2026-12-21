"""Causal Backtest Study: Pre-Surge Bottom Squeeze + Volume Dry-Up + Pocket Pivot + Theme Laggard (TH2).

Evaluates whether catching bottom-consolidating stocks 1~3 days BEFORE a breakout (like Hyundai Motor
`005380` on 2026-12-18 prior to 2026-12-21) actually works across 4.5 years (`2022-07 ~ 2026-12`) with
strict zero-lookahead discipline, real round-trip costs (1.0x & 1.5x stress), and Point-in-Time
fundamentals.

Ablation Variants (KR 158 대형우량주 & US 284 주도주):
  - B0_BASE_OPEN        : Baseline champion (`KR_M2` / `US_M2` next-day Open entry)
  - S1_SQZ_PP_RAW       : Pure Bottom Squeeze + Volume Dry-Up + Pocket Pivot (allows below MA120, Close-Bet)
  - S2_SQZ_PP_FUND      : S1 + Causal Point-in-Time Profitable Filter (blocks loss-making falling knives)
  - S3_SQZ_PP_FUND_AI   : S2 + 10d/20d AI Ensemble (>0) + Overheat (<60) + Macro 0~100 Balanced Guard
  - S4_TH2_SQZ_COMBO    : (Hot Theme Bottom Laggard TH2 OR S3) + Profitable + AI + Overheat (<70) + Macro 0~100
  - S5_DUAL_50_50       : 50% Trend Close-Bet (`P5_FULL_BALANCED75`) + 50% Pre-Surge Bottom (`S4_TH2_SQZ_COMBO`)

Safety:
  - Strictly offline research / PAPER ONLY. Zero edits to `champion-paper/`, `ai-ops/`, `app/`, `data/`, `.env`.
"""
from __future__ import annotations

import csv
import json
import sys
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

from ab_compare import combine_core_satellite  # noqa: E402
from champion_paper import _load_theme_lookup  # noqa: E402
from champion_study import POL_CONC_3, build_multi_horizon_ai_ensemble  # noqa: E402
from close_bet_risk_study import (  # noqa: E402
    PERIODS,
    compute_macro_risk_index,
    compute_stock_overheat_score,
    load_macro_with_oil,
    macro_risk_to_size_mult,
    run_close_bet_backtest,
)
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MarketPanel  # noqa: E402
from engine import BacktestResult, ExitPolicy, run_backtest  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _cross_sectional_rank, _rolling_max, _rolling_mean, _rolling_min, build_features  # noqa: E402
from regime import classify_four_state_regime  # noqa: E402
from regime_switch_study import classify_stable_regime_v2  # noqa: E402
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402
from theme_study import compute_theme_signals, load_themes  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS  # noqa: E402

OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261221-bottom-squeeze-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-21-bottom-squeeze-study"

# Tighter stop-loss (-6%) for bottom pre-surge entries so failed bases cut quickly
POL_BOTTOM_TIGHT = ExitPolicy(
    name="bottom_sqz_sl6_tr10_act6_ma15",
    stop_loss_pct=0.06,
    take_profit_pct=None,
    trailing_stop_pct=0.10,
    trailing_activate_pct=0.06,
    exit_below_ma20_after_days=15,
    max_hold_days=50,
    max_positions=3,
)


def _causal_rolling_std(arr: np.ndarray, window: int = 20) -> np.ndarray:
    """Strictly causal rolling standard deviation along axis=0 for (T, S)."""
    t_len, s_len = arr.shape
    out = np.full((t_len, s_len), np.nan, dtype=np.float64)
    mean = _rolling_mean(arr, window)
    sq_mean = _rolling_mean(arr * arr, window)
    var = np.maximum(sq_mean - mean * mean, 0.0)
    ok = np.isfinite(mean) & np.isfinite(sq_mean)
    out[ok] = np.sqrt(var[ok])
    return out


def build_bottom_squeeze_pocket_pivot_scores(
    panel: MarketPanel,
    features: np.ndarray,
    aux: Dict[str, np.ndarray],
    ens_pred: Optional[np.ndarray] = None,
    ens_rank: Optional[np.ndarray] = None,
    profitable_mask: Optional[np.ndarray] = None,
    theme_th2_scores: Optional[np.ndarray] = None,
) -> Dict[str, np.ndarray]:
    """Strictly causal (bars <= t) Bottom Squeeze + Volume Dry-Up + Pocket Pivot detector.

    Conditions at day `t`:
      1. Bottom consolidation zone: `pos60` in `[0.08, 0.45]` (60-day range lower half).
      2. Bollinger Band Squeeze: 20d BB width `4*std20/ma20` <= 18% OR below its own 60d rolling median.
      3. Prior Volume Dry-Up (t-5 .. t-1): at least 2 of the previous 5 days had `vol_ratio <= 0.85`
         OR 5-day mean `vol_ratio <= 0.88`.
      4. Pocket Pivot & MA20 Reclaim on day `t`:
         - Bullish bar (`close > open` and `close > close[t-1]`)
         - `volume[t]` exceeds max down-day volume in `[t-10 .. t-1]` AND `vol_ratio[t] >= 1.15`
         - `close[t] >= ma20[t]` (reclaims 20-day moving average)
    """
    t_len, s_len = panel.close.shape
    close = panel.close
    open_ = panel.open
    high = panel.high
    low = panel.low
    vol = panel.volume
    ma20 = aux["ma20"]
    vol_ratio = aux["vol_ratio_20d"]
    dvol_rank = aux["dvol_20d_rank"]

    high60 = _rolling_max(high, 60)
    low60 = _rolling_min(low, 60)
    span60 = high60 - low60
    pos60 = np.where(span60 > 0, (close - low60) / np.maximum(span60, 1e-9), np.nan)

    std20 = _causal_rolling_std(close, 20)
    bbw = np.where(np.isfinite(std20) & np.isfinite(ma20) & (ma20 > 0), 4.0 * std20 / np.maximum(ma20, 1e-9), np.nan)
    bbw_ma60 = _rolling_mean(bbw, 60)
    bb_squeeze = np.isfinite(bbw) & ((bbw <= 0.16) | (np.isfinite(bbw_ma60) & (bbw <= bbw_ma60 * 0.92)))

    prev_close = np.vstack([np.full((1, s_len), np.nan), close[:-1]])
    down_day = np.isfinite(close) & np.isfinite(prev_close) & (close < prev_close)
    down_vol = np.where(down_day & np.isfinite(vol), vol, 0.0)

    # Strictly causal lookback [t-10 .. t-1] max down-day volume & [t-5 .. t-1] volume dry-up
    max_down_vol_10 = np.full((t_len, s_len), np.nan, dtype=np.float64)
    dryup_prior5 = np.zeros((t_len, s_len), dtype=bool)
    for t in range(10, t_len):
        max_down_vol_10[t] = np.max(down_vol[t - 10 : t], axis=0)
        vr5 = vol_ratio[t - 5 : t]
        cnt_low = np.sum(np.isfinite(vr5) & (vr5 <= 0.85), axis=0)
        valid_5 = np.sum(np.isfinite(vr5), axis=0)
        mean_5 = np.where(valid_5 >= 3, np.nansum(np.where(np.isfinite(vr5), vr5, 0.0), axis=0) / np.maximum(valid_5, 1), np.nan)
        dryup_prior5[t] = (cnt_low >= 2) | (np.isfinite(mean_5) & (mean_5 <= 0.88))

    bull_day = (
        np.isfinite(close) & np.isfinite(open_) & np.isfinite(prev_close)
        & (close > open_) & (close > prev_close)
    )
    pocket_pivot = (
        bull_day
        & np.isfinite(vol) & np.isfinite(max_down_vol_10) & (max_down_vol_10 > 0)
        & (vol > max_down_vol_10)
        & np.isfinite(vol_ratio) & (vol_ratio >= 1.15)
    )
    in_bottom = np.isfinite(pos60) & (pos60 >= 0.08) & (pos60 <= 0.45)
    above_ma20 = np.isfinite(close) & np.isfinite(ma20) & (close >= ma20)
    liq = np.isfinite(dvol_rank) & (dvol_rank >= 0.25)

    # Base raw signal: Squeeze + Dry-up + Pocket Pivot + Bottom + MA20 Reclaim
    c_raw = in_bottom & bb_squeeze & dryup_prior5 & pocket_pivot & above_ma20 & liq
    squeeze_strength = np.where(np.isfinite(bbw), np.clip((0.25 - bbw) / 0.20, 0.0, 1.0), 0.5)
    vol_strength = np.where(np.isfinite(vol_ratio), np.clip((vol_ratio - 1.0) / 2.0, 0.0, 1.0), 0.5)
    raw_score_val = 0.40 * squeeze_strength + 0.35 * vol_strength + 0.25 * (1.0 - np.clip(pos60, 0.0, 1.0))
    s_raw = np.where(c_raw, raw_score_val, np.nan)

    # Profitable filter
    if profitable_mask is not None:
        c_fund = c_raw & profitable_mask
    else:
        c_fund = c_raw
    s_fund = np.where(c_fund, raw_score_val, np.nan)

    # Profitable + AI filter
    if ens_pred is not None and ens_rank is not None:
        ai_ok = np.isfinite(ens_pred) & (ens_pred > 0.0) & np.isfinite(ens_rank)
        c_fund_ai = c_fund & ai_ok
        s_fund_ai = np.where(c_fund_ai, 0.55 * ens_rank + 0.45 * raw_score_val, np.nan)
    else:
        c_fund_ai = c_fund
        s_fund_ai = s_fund

    # Combo with Hot-Theme Bottom Laggard (TH2) + Profitable + AI
    if theme_th2_scores is not None:
        th2_ok = np.isfinite(theme_th2_scores) & (theme_th2_scores > 0.0)
        if profitable_mask is not None:
            th2_ok = th2_ok & profitable_mask
        if ens_pred is not None and ens_rank is not None:
            th2_ai_ok = th2_ok & np.isfinite(ens_pred) & (ens_pred > 0.0) & np.isfinite(ens_rank)
            th2_sc = np.where(th2_ai_ok, 0.50 * ens_rank + 0.50 * theme_th2_scores, np.nan)
        else:
            th2_sc = np.where(th2_ok, theme_th2_scores, np.nan)
        s_combo = np.where(
            np.isfinite(s_fund_ai) & np.isfinite(th2_sc),
            np.maximum(s_fund_ai, th2_sc) + 0.15,  # Confluence bonus when BOTH squeeze-PP AND hot-theme TH2 fire!
            np.where(np.isfinite(s_fund_ai), s_fund_ai, th2_sc),
        )
    else:
        s_combo = s_fund_ai

    return {
        "S1_SQZ_PP_RAW": s_raw,
        "S2_SQZ_PP_FUND": s_fund,
        "S3_SQZ_PP_FUND_AI": s_fund_ai,
        "S4_TH2_SQZ_COMBO": s_combo,
        "bbw": bbw,
        "pos60": pos60,
        "pocket_pivot": pocket_pivot,
        "dryup_prior5": dryup_prior5,
        "bb_squeeze": bb_squeeze,
    }


def _pack(market: str, period: str, code: str, label: str, res: BacktestResult, res15: Optional[BacktestResult]) -> dict:
    m = res.metrics
    return {
        "market": market,
        "period": period,
        "strategy": code,
        "label": label,
        "cum_ret_pct": round(m["cum_ret_pct"], 2),
        "cagr_pct": round(m["cagr_pct"], 2),
        "sharpe": round(m["sharpe"], 2),
        "mdd_pct": round(-m["mdd_pct"], 2),
        "calmar": round(m["cagr_pct"] / max(m["mdd_pct"], 0.1), 2),
        "n_trades": int(m["n_trades"]),
        "win_rate_pct": round(m["win_rate_pct"], 1),
        "profit_factor": round(m["profit_factor"], 2),
        "exposure_pct": round(m["exposure_pct"], 1),
        "cost15_ret_pct": round(res15.metrics["cum_ret_pct"], 2) if res15 is not None else None,
    }


def _evaluate_market(market: str, macro_raw: Dict[str, Dict[str, float]]) -> dict:
    print(f"\n[{market}] Running Bottom Squeeze + Pocket Pivot + TH2 4.5y verification...")
    panel, sym_meta = load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()
    features, aux = build_features(panel)
    target_mode = "excess" if market == "KR" else "raw"
    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, features, mode=target_mode)
    _, base_size_v1, _ = classify_four_state_regime(panel, aux)
    _, base_size_v2, _ = classify_stable_regime_v2(panel, aux)

    macro_idx = compute_macro_risk_index(panel, macro_raw)
    oh_idx = compute_stock_overheat_score(panel, aux)
    macro_score = macro_idx["macro_risk_score"]
    oh_score = oh_idx["overheat_score"]

    # Point-in-time fundamentals (strictly causal)
    fp = build_causal_fundamental_panel(panel, load_fundamentals(market))
    prof_mask = (~np.isfinite(fp["op_profitable"])) | (fp["op_profitable"] >= 0.5)

    # Causal theme TH2 scores
    th_scores, _ = compute_theme_signals(panel, features, aux, ens_pred, load_themes(market))
    th2_mat = th_scores["TH2_주도테마_바닥후발주"]

    # Bottom Squeeze + Pocket Pivot signals
    sqz = build_bottom_squeeze_pocket_pivot_scores(
        panel, features, aux,
        ens_pred=ens_pred, ens_rank=ens_rank,
        profitable_mask=prof_mask, theme_th2_scores=th2_mat,
    )

    # Base champion scores (KR_M2 / US_M2)
    if market == "KR":
        v2_rule, _ = build_bot5_v2_scores(panel, features, aux, ens_pred)
        sc_champ = np.where(np.isfinite(v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * v2_rule, np.nan)
        allow_mask = np.array([sym_meta.get(s, {}).get("tier") == "대형우량주" for s in panel.symbols], dtype=bool)
    else:
        rs_b = score_rule_momentum(panel, aux, use_regime=False)
        abs_g = build_absolute_momentum_guard(panel, features, aux)
        ma240 = _rolling_mean(panel.close, 240)
        above_240 = (~np.isfinite(ma240)) | (panel.close >= ma240)
        sc_champ = np.where(
            above_240 & np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70),
            0.55 * ens_rank + 0.45 * aux["rs_60d_rank"],
            np.nan,
        )
        allow_mask = np.ones(panel.n_symbols, dtype=bool)

    sz_macro_75 = macro_risk_to_size_mult(macro_score, base_size_v2, block_threshold=75.0, caution_threshold=45.0)
    base_v1_shift = np.concatenate([[base_size_v1[0]], base_size_v1[:-1]])

    # Also build a strict 2-engine blend: 50% Trend Close-Bet (P5) + 50% Pre-Surge Bottom (S4)
    def _run_all_for_window(sd: str, ed: str, cost_mult: float = 1.0) -> Dict[str, BacktestResult]:
        r_b0 = run_backtest(panel, sc_champ, aux["ma20"], POL_CONC_3, sd, ed, "B0_BASE_OPEN", cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=base_v1_shift)
        r_p5 = run_close_bet_backtest(panel, sc_champ, aux["ma20"], POL_CONC_3, sd, ed, "P5_TREND_CLOSEBET", cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_macro_75, overheat_score=oh_score, overheat_block_threshold=75.0, max_open_gap_pct=0.04, max_close_chase_pct=0.05)
        r_s1 = run_close_bet_backtest(panel, sqz["S1_SQZ_PP_RAW"], aux["ma20"], POL_BOTTOM_TIGHT, sd, ed, "S1_SQZ_PP_RAW", cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=base_size_v2, overheat_score=None)
        r_s2 = run_close_bet_backtest(panel, sqz["S2_SQZ_PP_FUND"], aux["ma20"], POL_BOTTOM_TIGHT, sd, ed, "S2_SQZ_PP_FUND", cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=base_size_v2, overheat_score=None)
        r_s3 = run_close_bet_backtest(panel, sqz["S3_SQZ_PP_FUND_AI"], aux["ma20"], POL_BOTTOM_TIGHT, sd, ed, "S3_SQZ_PP_FUND_AI", cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_macro_75, overheat_score=oh_score, overheat_block_threshold=60.0, max_open_gap_pct=0.04, max_close_chase_pct=0.05)
        r_s4 = run_close_bet_backtest(panel, sqz["S4_TH2_SQZ_COMBO"], aux["ma20"], POL_BOTTOM_TIGHT, sd, ed, "S4_TH2_SQZ_COMBO", cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_macro_75, overheat_score=oh_score, overheat_block_threshold=70.0, max_open_gap_pct=0.04, max_close_chase_pct=0.05)
        r_s5 = combine_core_satellite(r_p5, r_s4, core_weight=0.50, name="S5_DUAL_TREND50_BTM50", cost_mult=cost_mult)
        return {
            "B0_BASE_OPEN": r_b0,
            "P5_TREND_CLOSEBET": r_p5,
            "S1_SQZ_PP_RAW": r_s1,
            "S2_SQZ_PP_FUND": r_s2,
            "S3_SQZ_PP_FUND_AI": r_s3,
            "S4_TH2_SQZ_COMBO": r_s4,
            "S5_DUAL_TREND50_BTM50": r_s5,
        }

    labels = {
        "B0_BASE_OPEN": "기준선: 기존 챔피언 익일 시가 진입",
        "P5_TREND_CLOSEBET": "상승추세 종가배팅 (P5 균형형: 과열75 · 거시75)",
        "S1_SQZ_PP_RAW": "바닥1(원본): BB스퀴즈+거래량고갈+포켓피벗만 (120선 무관)",
        "S2_SQZ_PP_FUND": "바닥2(+흑자): S1 + 적자·부실 종목 차단",
        "S3_SQZ_PP_FUND_AI": "바닥3(+AI·위험): S2 + AI앙상블 + 과열<60 + 거시75",
        "S4_TH2_SQZ_COMBO": "바닥4(통합): 테마후발(TH2) OR 바닥스퀴즈·포켓피벗 + 흑자·AI·위험",
        "S5_DUAL_TREND50_BTM50": "이중엔진(50:50): 상승추세 종가배팅 50% + 바닥선취매(S4) 50%",
    }

    rows: List[dict] = []
    for pname, sd, ed in PERIODS:
        res1 = _run_all_for_window(sd, ed, cost_mult=1.0)
        res15 = _run_all_for_window(sd, ed, cost_mult=1.5) if pname == "full_4.5y" else {}
        for code in labels:
            rows.append(_pack(market, pname, code, labels[code], res1[code], res15.get(code)))

    yearly: Dict[str, Dict[str, float]] = {}
    for yname, ysd, yed in YEAR_WINDOWS:
        ry = _run_all_for_window(ysd, yed, cost_mult=1.0)
        yearly[yname] = {code: round(ry[code].metrics["cum_ret_pct"], 2) for code in labels}

    # Forensic signal capture check strictly on 2026-12-18 (NO lookahead!)
    li = panel.n_days - 1
    theme_map = _load_theme_lookup(market, sym_meta)
    captured_1218 = []
    for j in range(panel.n_symbols):
        if not allow_mask[j]:
            continue
        s1_ok = bool(np.isfinite(sqz["S1_SQZ_PP_RAW"][li, j]))
        s2_ok = bool(np.isfinite(sqz["S2_SQZ_PP_FUND"][li, j]))
        s4_ok = bool(np.isfinite(sqz["S4_TH2_SQZ_COMBO"][li, j]))
        th2_ok = bool(np.isfinite(th2_mat[li, j]))
        if s1_ok or s4_ok or th2_ok:
            sym = panel.symbols[j]
            captured_1218.append({
                "symbol": sym,
                "name": sym_meta.get(sym, {}).get("name", sym),
                "theme": theme_map.get(sym, "기타"),
                "close": round(float(panel.close[li, j]), 2),
                "pos60_pct": round(float(sqz["pos60"][li, j]) * 100.0, 1) if np.isfinite(sqz["pos60"][li, j]) else None,
                "bbw_pct": round(float(sqz["bbw"][li, j]) * 100.0, 1) if np.isfinite(sqz["bbw"][li, j]) else None,
                "vol_ratio": round(float(aux["vol_ratio_20d"][li, j]), 2) if np.isfinite(aux["vol_ratio_20d"][li, j]) else None,
                "overheat_score": round(float(oh_score[li, j]), 1) if np.isfinite(oh_score[li, j]) else None,
                "s1_sqz_pp": s1_ok,
                "s2_fund": s2_ok,
                "th2_theme": th2_ok,
                "s4_combo": s4_ok,
                "ai_pred_pct": round(float(ens_pred[li, j]) * 100.0, 2) if np.isfinite(ens_pred[li, j]) else None,
            })
    captured_1218.sort(key=lambda x: (not x["s4_combo"], not x["s1_sqz_pp"], -(x["ai_pred_pct"] or -99.0)))

    return {
        "market": market,
        "as_of_date": panel.dates[li],
        "rows": rows,
        "yearly": yearly,
        "captured_1218": captured_1218,
    }


def _render_report(results: Dict[str, dict]) -> str:
    lines = [
        "# 바닥 스퀴즈 · 거래량 고갈 · 포켓피벗 · 테마 후발주(`TH2`) 선취매 4.5년 무누수 검증 보고서 (2026-12-21)",
        "",
        "> **안전·검증 안내:** 본 보고서는 과거 일봉(`2022-07-01 ~ 2026-12-18`, 4.5년) 기반의 **무누수(Zero Look-Ahead) 오프라인 PAPER 검증**이며 미래 수익이나 손실 방지를 보장하지 않습니다. 실제 주문은 잠겨 있으며, 기존 챔피언 원장과 AI Ops는 변경하지 않았습니다.",
        "",
        "## 1. 바닥 선취매 정형화 조건표 (Strictly Causal)",
        "| 조건 단계 | 정형화 규칙 | 역할 |",
        "|---|---|---|",
        "| **① 바닥 박스권** | 60일 고저 위치 `pos60` ∈ `8% ~ 45%` | 추세 상단 추격 제외, 바닥 구간 한정 |",
        "| **② BB 스퀴즈 (변동성 압축)** | 20일 BB폭 `<= 16%` 또는 60일 평균 BB폭 대비 `92%` 이하 | 에너지 응축 확인 |",
        "| **③ 거래량 고갈 (Dry-Up)** | 직전 5거래일 중 2일+ 거래량비 `<= 0.85x` 또는 5일 평균 `<= 0.88x` | 매도 물량 소진 확인 |",
        "| **④ 포켓피벗 + 20일선 안착** | 양봉 + 당일 거래량 > 직전 10일 하락일 최대 거래량(`>= 1.15x`) + `종가 >= 20일선` | 박스권 내부 선행 매집 확인 |",
        "| **⑤ 4중 안전장치** | 흑자 재무(적자 차단) + AI 앙상블(`>0`) + 과열 `<60~70점` + 거시 위험 `0~100` + 손절 `-6%` | 떨어지는 칼날·부실 역배열 방어 |",
        "",
    ]
    for mkt, title in (("KR", "🇰🇷 한국장 (대형우량주 158 · 왕복 0.33% · 스트레스 1.5x)"), ("US", "🇺🇸 미국장 (확장 주도주 284 · 왕복 0.13% · 스트레스 1.5x)")):
        r45 = [x for x in results[mkt]["rows"] if x["period"] == "full_4.5y"]
        r1y = {x["strategy"]: x for x in results[mkt]["rows"] if x["period"] == "recent_1y"}
        lines.extend([
            f"## {title}",
            "| 전략 코드 | 구성 | 4.5년 수익률 | CAGR | 샤프 | MDD | 칼마 | 거래수 | 승률 | 최근 1년 | 비용 1.5x |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for row in r45:
            y1 = r1y[row["strategy"]]["cum_ret_pct"]
            lines.append(
                f"| `{row['strategy']}` | {row['label']} | **{row['cum_ret_pct']:+.1f}%** | {row['cagr_pct']:+.1f}% | "
                f"**{row['sharpe']:.2f}** | `{row['mdd_pct']:.1f}%` | {row['calmar']:.2f} | {row['n_trades']} | "
                f"{row['win_rate_pct']:.1f}% | {y1:+.1f}% | {row['cost15_ret_pct']:+.1f}% |"
            )
        lines.append("")
        lines.append(f"### {mkt} 연도별 수익률 (%)")
        codes = [r["strategy"] for r in r45]
        lines.append("| 연도 | " + " | ".join(f"`{c}`" for c in codes) + " |")
        lines.append("|---|" + "|".join("---:" for _ in codes) + "|")
        for yn, ym in results[mkt]["yearly"].items():
            lines.append("| " + yn + " | " + " | ".join(f"{ym[c]:+.1f}%" for c in codes) + " |")
        lines.append("")

    # 2026-12-18 KR captured stocks (full list, zero cherry-picking!)
    kr_caps = results["KR"]["captured_1218"]
    lines.extend([
        f"## 3. `2026-12-18` (금요일 종가) 한국 대형우량주 실제 포착 전수 목록 (총 {len(kr_caps)}종목)",
        "| 종목 | 테마 | 종가 | 60일위치 | BB폭 | 거래량비 | 과열점수 | 스퀴즈+PP | 흑자 | 테마TH2 | 통합S4 | AI예측 |",
        "|---|---|---:|---:|---:|---:|---:|---|---|---|---|---:|",
    ])
    for c in kr_caps:
        lines.append(
            f"| {c['name']} (`{c['symbol']}`) | {c['theme']} | {c['close']:,.0f}원 | {c['pos60_pct']}% | "
            f"{c['bbw_pct']}% | {c['vol_ratio']}x | {c['overheat_score']}점 | "
            f"{'✅' if c['s1_sqz_pp'] else '—'} | {'✅' if c['s2_fund'] else '—'} | "
            f"{'✅' if c['th2_theme'] else '—'} | {'✅' if c['s4_combo'] else '—'} | {c['ai_pred_pct']:+.2f}% |"
        )
    lines.append("")
    return "\n".join(lines) + "\n"


def run_study(save: bool = True) -> dict:
    macro_raw = load_macro_with_oil()
    results = {
        "KR": _evaluate_market("KR", macro_raw),
        "US": _evaluate_market("US", macro_raw),
    }
    if save:
        OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
        OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_STUDY_DIR / "study_results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        (OUT_REPORT_DIR / "report.md").write_text(_render_report(results), encoding="utf-8")
        all_rows = results["KR"]["rows"] + results["US"]["rows"]
        if all_rows:
            with (OUT_REPORT_DIR / "backtest_summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
                w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
                w.writeheader()
                w.writerows(all_rows)
    return results


def main() -> None:
    res = run_study(save=True)
    for mkt in ("KR", "US"):
        print(f"\n=== {mkt} 4.5y Bottom Squeeze + Pocket Pivot Summary ===")
        for r in res[mkt]["rows"]:
            if r["period"] == "full_4.5y":
                print(
                    f"  {r['strategy']:22s} | ret={r['cum_ret_pct']:+7.1f}% | CAGR={r['cagr_pct']:+5.1f}% | "
                    f"Sh={r['sharpe']:4.2f} | MDD={r['mdd_pct']:6.1f}% | N={r['n_trades']:3d} | "
                    f"Win={r['win_rate_pct']:4.1f}% | 1.5x={r['cost15_ret_pct']:+7.1f}%"
                )
    print("\n=== KR 2026-12-18 Captured Stocks ===")
    for c in res["KR"]["captured_1218"]:
        print(
            f"  {c['name']}({c['symbol']}) pos60={c['pos60_pct']}% bbw={c['bbw_pct']}% vol={c['vol_ratio']}x "
            f"oh={c['overheat_score']} s1={c['s1_sqz_pp']} th2={c['th2_theme']} s4={c['s4_combo']} ai={c['ai_pred_pct']}"
        )


if __name__ == "__main__":
    main()
