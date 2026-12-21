"""Quantamental (Fundamental + Technical) Swing Strategy Backtest & Comparison Study (KR & US).

Compares Technical-Only Champions (KR_M2, US_M2) head-to-head against strictly causal Point-in-Time
Fundamental + Technical models across BOTH KR (543 expanded / 158 대형우량주) and US (284 expanded):

  KR Models (158 대형우량주, full 4.5y via OpenDART 2021~2026 + Yahoo shares):
    - KR_F0: Technical-Only Champion (KR_M2 baseline: 33f 10+20d LGBM + BOT5_V2, 3 slots)
    - KR_F1: Minefield Guard (KR_M2 + 흑자 영업이익·순이익 > 0 & 재무건전성 필터)
    - KR_F2: Value-Bottom + Trend Turnaround (흑자 & 저평가 PBR<=2.5/가치상위55% + 바닥탈출 V2 + 퀄리티밸류 랭킹)
    - KR_F3: Deep-Value Bottom Turnaround (PBR<=1.5 또는 PBR 하위 40% + 흑자/턴어라운드 + 실적개선 + 바닥탈출 V2)
    - KR_F4: Quantamental AI 40-Feature LGBM (33 Technical + 7 Causal PIT Fundamental features + 흑자가드 + BOT5_V2)
    - KR_F5: Dual Quantamental Blend (50% KR_F4 Quantamental AI + 50% KR_F2 Value-Bottom Turnaround)

  US Models (284 expanded, Yahoo PIT 4y annual + 5q quarterly; +90d 10-K / +45d 10-Q lag):
    - US_F0: Technical-Only Champion (US_M2 baseline: 33f 10+20d Raw-LGBM Top-30% + RS 돌파 + AbsMom, 3 slots)
    - US_F1: Quality-Profit Guard (US_M2 + 흑자 영업이익·순이익 > 0 & ROE>=5% 또는 턴어라운드)
    - US_F2: GARP + Trend Breakout (흑자 + 합리적 밸류/고성장 + 퀄리티밸류 랭킹 결합)
    - US_F3: Value-Bottom + Trend Turnaround (흑자 + PBR/PER 저평가 상위 50% + ROE/실적개선 + 바닥탈출 V2)
    - US_F4: Quantamental AI 40-Feature LGBM (33 Technical + 7 Causal PIT Fundamental features + 흑자가드 + US_M2)
    - US_F5: Dual Quantamental Blend (50% US_F4 Quantamental Trend + 50% US_F3 Value-Bottom Turnaround)

Mandatory Anti-Overfitting Gates reported for EVERY model:
  - KR: Full 4.5y (2022-07~2026-12), Recent 3y (2023-12~2026-12), Recent 1y (2025-12~2026-12)
  - US: PIT 3.5y (2023-07~2026-12, US PIT fundamental coverage >=85%), Recent 3y, Recent 1y (+ Full 4.5y for reference)
  - Year-by-Year returns, Cost 1.5x Stress Test, Ex-Top-1-Symbol Net Return, Unseen-New-Symbols OOS.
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

from champion_study import POL_CONC_3, POL_RUN_4, _downsample_curve, _pack, build_multi_horizon_ai_ensemble  # noqa: E402
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from engine import BacktestResult, ExitPolicy, benchmark_buy_and_hold, run_backtest  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import FEATURE_NAMES, _cross_sectional_rank, build_features, build_forward_net_returns  # noqa: E402
from regime import classify_four_state_regime, describe_regime_at  # noqa: E402
from strategies import WALK_FOLDS, score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard, build_forward_excess_returns  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS, _blend_two_results  # noqa: E402

LGB_LIB = ROOT_DIR / ".tools" / "jev-integration-libs"
if LGB_LIB.exists() and str(LGB_LIB) not in sys.path:
    sys.path.insert(0, str(LGB_LIB))
import lightgbm as lgb  # noqa: E402

FUND_FEATURE_NAMES = [
    "pit_cheap_pbr_rank",
    "pit_ey_rank",
    "pit_roe_rank",
    "pit_growth_rank",
    "pit_op_profitable",
    "pit_qv_score",
]


def fit_quantamental_ensemble(
    panel: MarketPanel,
    features: np.ndarray,
    feature_names: List[str],
    mode: str = "excess",
) -> Tuple[np.ndarray, np.ndarray, List[Tuple[str, float]]]:
    """50% 10d + 50% 20d Purged Walk-Forward LightGBM with custom feature_names + gain importance."""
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

    preds_by_h: Dict[int, np.ndarray] = {}
    imp_acc = np.zeros(len(feature_names), dtype=np.float64)
    imp_cnt = 0

    for horizon in (10, 20):
        labels = (
            build_forward_excess_returns(panel, horizon=horizon, round_trip_cost=rt_cost)
            if mode == "excess"
            else build_forward_net_returns(panel, horizon=horizon, round_trip_cost=rt_cost)
        )
        t_len, s_len, _ = features.shape
        preds = np.full((t_len, s_len), np.nan, dtype=np.float64)
        purge_gap = horizon + 1 + 2

        for f_start, f_end in WALK_FOLDS:
            test_indices = [i for i, d in enumerate(panel.dates) if f_start <= d <= f_end]
            if not test_indices:
                continue
            test_start, test_end = test_indices[0], test_indices[-1]
            val_end = test_start - purge_gap
            val_start = max(0, val_end - 60 + 1)
            train_end = val_start - purge_gap
            if train_end < 60:
                train_end = test_start - purge_gap
                val_start = -1
                val_end = -1
            if train_end < 60:
                continue

            x_tr_sl = features[: train_end + 1]
            y_tr_sl = labels[: train_end + 1]
            v_tr = np.isfinite(y_tr_sl) & np.all(np.isfinite(x_tr_sl), axis=-1)
            x_tr = x_tr_sl[v_tr]
            y_tr = np.clip(y_tr_sl[v_tr], -0.40, 0.40)
            if len(x_tr) < 500:
                continue

            dtrain = lgb.Dataset(x_tr, label=y_tr, feature_name=feature_names)
            valid_sets = []
            callbacks = []
            if val_start >= 0 and val_end > val_start:
                x_va_sl = features[val_start : val_end + 1]
                y_va_sl = labels[val_start : val_end + 1]
                v_va = np.isfinite(y_va_sl) & np.all(np.isfinite(x_va_sl), axis=-1)
                if int(v_va.sum()) >= 200:
                    dval = lgb.Dataset(x_va_sl[v_va], label=np.clip(y_va_sl[v_va], -0.40, 0.40), reference=dtrain)
                    valid_sets = [dval]
                    callbacks = [lgb.early_stopping(30, verbose=False)]

            booster = lgb.train(
                params,
                dtrain,
                num_boost_round=250 if valid_sets else 120,
                valid_sets=valid_sets if valid_sets else None,
                callbacks=callbacks,
            )
            imp = booster.feature_importance(importance_type="gain")
            if float(np.sum(imp)) > 0:
                imp_acc += imp / float(np.sum(imp))
                imp_cnt += 1

            x_te_sl = features[test_start : test_end + 1]
            v_te = np.all(np.isfinite(x_te_sl), axis=-1)
            if np.any(v_te):
                out_block = np.full((test_end - test_start + 1, s_len), np.nan, dtype=np.float64)
                out_block[v_te] = booster.predict(x_te_sl[v_te])
                preds[test_start : test_end + 1] = out_block

        preds_by_h[horizon] = preds

    p10, p20 = preds_by_h[10], preds_by_h[20]
    r10, r20 = _cross_sectional_rank(p10), _cross_sectional_rank(p20)
    both = np.isfinite(p10) & np.isfinite(p20)
    ens_pred = np.where(both, 0.50 * p10 + 0.50 * p20, np.where(np.isfinite(p20), p20, p10))
    ens_rank = np.where(both, 0.50 * r10 + 0.50 * r20, np.where(np.isfinite(r20), r20, r10))
    imp_avg = imp_acc / max(imp_cnt, 1)
    top_imp = sorted(
        [(feature_names[i], round(float(imp_avg[i]) * 100.0, 2)) for i in range(len(feature_names))],
        key=lambda x: -x[1],
    )
    return ens_pred, ens_rank, top_imp

OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-fundamental-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-fundamental"

KR_PERIODS: List[Tuple[str, str, str]] = [
    ("full_4.5y", "2022-07-01", "2026-12-18"),
    ("recent_3y", "2023-12-19", "2026-12-18"),
    ("recent_1y", "2025-12-19", "2026-12-18"),
]

US_PERIODS: List[Tuple[str, str, str]] = [
    ("pit_3.5y", "2023-07-03", "2026-12-18"),
    ("recent_3y", "2023-12-19", "2026-12-18"),
    ("recent_1y", "2025-12-19", "2026-12-18"),
    ("full_4.5y", "2022-07-01", "2026-12-18"),
]


def append_fundamental_features(tech_features: np.ndarray, fp: Dict[str, np.ndarray]) -> np.ndarray:
    """Append 6 strictly causal PIT company fundamental features (zero NaN, no availability flag) -> 39 features."""
    f_pbr = np.where(np.isfinite(fp["cheap_pbr_rank"]), fp["cheap_pbr_rank"], 0.5)
    f_ey = np.where(np.isfinite(fp["ey_rank"]), fp["ey_rank"], 0.5)
    f_roe = np.where(np.isfinite(fp["roe_rank"]), fp["roe_rank"], 0.5)
    f_gr = np.where(np.isfinite(fp["growth_rank"]), fp["growth_rank"], 0.5)
    f_prof = np.where(np.isfinite(fp["op_profitable"]), fp["op_profitable"], 0.5)
    f_qv = np.where(np.isfinite(fp["quality_value_score"]), fp["quality_value_score"], 0.5)
    extra = np.stack([f_pbr, f_ey, f_roe, f_gr, f_prof, f_qv], axis=-1)
    return np.concatenate([tech_features, extra], axis=-1)


def _format_today_candidates(
    market: str,
    panel: MarketPanel,
    meta: Dict[str, dict],
    aux: Dict[str, np.ndarray],
    fp: Dict[str, np.ndarray],
    scores_map: Dict[str, np.ndarray],
    allowed_mask: Optional[np.ndarray] = None,
    top_n: int = 15,
) -> Dict[str, List[dict]]:
    """Extract current (last-day) candidates with full fundamental & technical diagnostics."""
    t = panel.n_days - 1
    out: Dict[str, List[dict]] = {}
    for label, sc in scores_map.items():
        items = []
        for s_idx, sym in enumerate(panel.symbols):
            if allowed_mask is not None and not allowed_mask[s_idx]:
                continue
            v = float(sc[t, s_idx])
            if not np.isfinite(v):
                continue
            pbr_v = fp["pbr"][t, s_idx]
            per_v = fp["per"][t, s_idx]
            roe_v = fp["roe"][t, s_idx]
            debt_v = fp["debt_ratio"][t, s_idx]
            gr_v = fp["op_growth"][t, s_idx]
            prof_v = fp["op_profitable"][t, s_idx]
            turn_v = fp["turnaround"][t, s_idx]
            vr_v = fp["value_rank"][t, s_idx]
            pos60 = aux.get("pos_60d", np.full_like(panel.close, np.nan))[t, s_idx] if "pos_60d" in aux else float("nan")
            rs60 = aux["rs_60d_rank"][t, s_idx]
            px = float(panel.close[t, s_idx])

            # Human-readable fundamental verdict
            if np.isfinite(prof_v) and prof_v < 0.5:
                verdict = "적자주의"
            elif np.isfinite(pbr_v) and pbr_v <= 1.5 and (np.isfinite(roe_v) and roe_v >= 0.06):
                verdict = "저평가우량"
            elif np.isfinite(vr_v) and vr_v >= 0.55 and (np.isfinite(prof_v) and prof_v >= 0.5):
                verdict = "가치매력"
            elif np.isfinite(turn_v) and turn_v >= 0.5:
                verdict = "실적턴어라운드"
            elif np.isfinite(prof_v) and prof_v >= 0.5:
                verdict = "흑자성장"
            else:
                verdict = "재무미공시"

            items.append({
                "symbol": sym,
                "name": meta.get(sym, {}).get("name", sym),
                "close": round(px, 2),
                "score": round(v, 4),
                "rs60": round(float(rs60) * 100.0, 1) if np.isfinite(rs60) else None,
                "pbr": round(float(pbr_v), 2) if np.isfinite(pbr_v) else None,
                "per": round(float(per_v), 1) if np.isfinite(per_v) else None,
                "roe_pct": round(float(roe_v) * 100.0, 1) if np.isfinite(roe_v) else None,
                "debt_pct": round(float(debt_v) * 100.0, 0) if np.isfinite(debt_v) else None,
                "op_yoy_pct": round(float(gr_v) * 100.0, 1) if np.isfinite(gr_v) else None,
                "profitable": bool(prof_v >= 0.5) if np.isfinite(prof_v) else None,
                "turnaround": bool(turn_v >= 0.5) if np.isfinite(turn_v) else None,
                "verdict": verdict,
            })
        items.sort(key=lambda x: (-x["score"], -(x["rs60"] or 0.0), x["symbol"]))
        out[label] = items[:top_n]
    return out


def run_kr_fundamental_study() -> dict:
    p_ext, meta = load_expanded_kr_panel()
    kr_fund = load_fundamentals("KR")
    fp = build_causal_fundamental_panel(p_ext, kr_fund)

    f_tech, a_ext = build_features(p_ext)
    st_ext, sm_ext, diag_ext = classify_four_state_regime(p_ext, a_ext)
    cur_reg = describe_regime_at(p_ext, st_ext, sm_ext, diag_ext, p_ext.n_days - 1)

    # 1) Technical-only 33-feature AI ensemble (exact KR_M2 baseline)
    ens_tech, rank_tech = build_multi_horizon_ai_ensemble(p_ext, f_tech, mode="excess")
    bot_v2_rule, _ = build_bot5_v2_scores(p_ext, f_tech, a_ext, ens_tech)
    sc_f0 = np.where(np.isfinite(bot_v2_rule) & np.isfinite(ens_tech) & (ens_tech > 0.0), 0.55 * rank_tech + 0.45 * bot_v2_rule, np.nan)

    # 2) Quantamental 40-feature AI ensemble (33 tech + 7 strictly causal PIT fundamentals)
    f_qm = append_fundamental_features(f_tech, fp)
    ens_qm, rank_qm, kr_imp = fit_quantamental_ensemble(
        p_ext, f_qm, list(FEATURE_NAMES) + FUND_FEATURE_NAMES, mode="excess"
    )

    # Fundamental masks (strictly causal PIT!)
    # Healthy Profitable Guard: Operating Profit > 0 & Net Income > 0 (or Turnaround),
    # and Debt/Equity < 300% unless ROE >= 8% (keeps healthy banks/financials while dropping zombie debt traps)
    prof = fp["op_profitable"]
    debt = fp["debt_ratio"]
    roe = fp["roe"]
    pbr = fp["pbr"]
    per = fp["per"]
    gr = fp["op_growth"]
    turn = fp["turnaround"]
    vr = fp["value_rank"]
    qv = fp["quality_value_score"]
    has_f = fp["has_fund"] > 0.5

    not_loss = (~has_f) | (prof >= 0.5) | (turn >= 0.5)
    strict_prof = has_f & ((prof >= 0.5) | (turn >= 0.5))
    healthy_debt = (~np.isfinite(debt)) | (debt <= 3.0) | (np.isfinite(roe) & (roe >= 0.08))
    minefield_ok = not_loss & healthy_debt

    # F1: KR_M2 + Financial Minefield Guard (drops chronic loss-makers & zombie debt traps)
    sc_f1 = np.where(minefield_ok & np.isfinite(sc_f0), sc_f0, np.nan)

    # F2: Value-Bottom + Trend Turnaround (Profitable & Reasonable Value: PBR <= 2.5 or ValueRank >= 0.45,
    # and PER <= 25 or Turnaround; ranked by AI + QualityValue + BottomBreakout)
    val_ok = (
        strict_prof
        & healthy_debt
        & ((np.isfinite(pbr) & (pbr <= 2.5)) | (np.isfinite(vr) & (vr >= 0.45)))
        & ((np.isfinite(per) & (per <= 25.0)) | (turn >= 0.5) | (~np.isfinite(per)))
    )
    qv_safe = np.where(np.isfinite(qv), qv, 0.5)
    sc_f2 = np.where(
        val_ok & np.isfinite(bot_v2_rule) & np.isfinite(ens_tech) & (ens_tech > 0.0),
        0.45 * rank_tech + 0.35 * qv_safe + 0.20 * bot_v2_rule,
        np.nan,
    )

    # F3: Deep-Value Bottom Turnaround (Strict PBR <= 1.5 or cheapest 40% PBR + Profitable/Turnaround + Improving Earnings)
    deep_val_ok = (
        strict_prof
        & healthy_debt
        & ((np.isfinite(pbr) & (pbr <= 1.5)) | (np.isfinite(fp["cheap_pbr_rank"]) & (fp["cheap_pbr_rank"] >= 0.60)))
        & ((np.isfinite(gr) & (gr > 0.0)) | (turn >= 0.5) | (np.isfinite(roe) & (roe >= 0.06)))
    )
    sc_f3 = np.where(
        deep_val_ok & np.isfinite(bot_v2_rule) & np.isfinite(ens_tech) & (ens_tech > 0.0),
        0.40 * rank_tech + 0.40 * qv_safe + 0.20 * bot_v2_rule,
        np.nan,
    )

    # F4: Quantamental 40-Feature AI + Profit Minefield Guard + BOT5_V2
    sc_f4 = np.where(
        minefield_ok & np.isfinite(bot_v2_rule) & np.isfinite(ens_qm) & (ens_qm > 0.0),
        0.55 * rank_qm + 0.45 * bot_v2_rule,
        np.nan,
    )

    tiers = np.array([meta[s]["tier"] for s in p_ext.symbols])
    in_base = np.array([bool(meta[s]["in_base108"]) for s in p_ext.symbols])
    m_158 = tiers == "대형우량주"
    m_309 = (tiers == "대형우량주") | (tiers == "중형주")
    m_unseen_309 = m_309 & (~in_base)

    init_cash = float(MARKET_CONFIG["KR"]["initial_cash"])
    rows: List[dict] = []
    yearly: List[dict] = []
    curves_45: Dict[str, List[dict]] = {}

    specs = [
        ("KR_F0_기술전용_챔피언(KR_M2)", f"대형우량주({int(m_158.sum())})", "기존 기술적 전용 챔피언 (비교기준, 33피처+바닥V2)", sc_f0, POL_CONC_3, m_158),
        ("KR_F1_재무지뢰제거(흑자+부채)", f"대형우량주({int(m_158.sum())})", "KR_M2 + 흑자(영업·순이익>0/턴어라운드) & 건전부채 가드", sc_f1, POL_CONC_3, m_158),
        ("KR_F2_저평가바닥+추세전환", f"대형우량주({int(m_158.sum())})", "흑자 + 저평가(PBR≤2.5·PER≤25) + 바닥V2 + 퀄리티밸류", sc_f2, POL_CONC_3, m_158),
        ("KR_F3_딥밸류바닥턴어라운드", f"대형우량주({int(m_158.sum())})", "엄격 PBR≤1.5 + 흑자/턴어라운드 + 실적개선 + 바닥V2", sc_f3, POL_CONC_3, m_158),
        ("KR_F4_퀀터멘털AI(39피처+흑자)", f"대형우량주({int(m_158.sum())})", "재무6+기술33 순수 39피처 2D LGBM + 흑자·부채가드 + 바닥V2", sc_f4, POL_CONC_3, m_158),
        ("KR_F4B_퀀터멘털AI_대형중형309", f"대형+중형({int(m_309.sum())})", "309종목 순수 39피처 퀀터멘털 AI + 흑자·부채가드 (3슬롯)", np.where(minefield_ok & np.isfinite(bot_v2_rule) & np.isfinite(ens_qm) & (ens_qm > 0.0) & (rank_qm >= 0.70), 0.60 * rank_qm + 0.40 * bot_v2_rule, np.nan), POL_CONC_3, m_309),
    ]

    for pname, sd, ed in KR_PERIODS:
        bh = benchmark_buy_and_hold(p_ext, sd, ed)
        rows.append(_pack("KR", pname, "벤치마크_KOSPI0", "벤치마크", "KOSPI0 단순 보유", bh, bh))
        if pname == "full_4.5y":
            curves_45["벤치마크_KOSPI0"] = _downsample_curve(bh.dates, bh.equity)

        res_map: Dict[str, Tuple[BacktestResult, BacktestResult]] = {}
        for mid, ulbl, desc, sc, pol, mask in specs:
            r1 = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid, cost_mult=1.0, allowed_symbols=mask, size_mult_by_day=sm_ext)
            s1 = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid, cost_mult=1.5, allowed_symbols=mask, size_mult_by_day=sm_ext)
            ru = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid + "_u", cost_mult=1.0, allowed_symbols=m_unseen_309, size_mult_by_day=sm_ext)
            res_map[mid] = (r1, s1)
            rows.append(_pack("KR", pname, mid, ulbl, desc, r1, s1, ru.metrics["cum_ret_pct"], ru.metrics["mdd_pct"]))
            if pname == "full_4.5y":
                curves_45[mid] = _downsample_curve(r1.dates, r1.equity)

        # F5: Dual Quantamental Blend (50% F4 Quantamental AI + 50% F2 Value-Bottom Turnaround)
        r_f5 = _blend_two_results(res_map["KR_F4_퀀터멘털AI(39피처+흑자)"][0], res_map["KR_F2_저평가바닥+추세전환"][0], 0.50, "KR_F5_이원화(퀀터AI50+저평가50)", init_cash)
        s_f5 = _blend_two_results(res_map["KR_F4_퀀터멘털AI(39피처+흑자)"][1], res_map["KR_F2_저평가바닥+추세전환"][1], 0.50, "KR_F5_이원화(퀀터AI50+저평가50)", init_cash)
        ru_4 = run_backtest(p_ext, sc_f4, a_ext["ma20"], POL_CONC_3, sd, ed, "u4", cost_mult=1.0, allowed_symbols=m_unseen_309, size_mult_by_day=sm_ext)
        ru_2 = run_backtest(p_ext, sc_f2, a_ext["ma20"], POL_CONC_3, sd, ed, "u2", cost_mult=1.0, allowed_symbols=m_unseen_309, size_mult_by_day=sm_ext)
        ru_5 = _blend_two_results(ru_4, ru_2, 0.50, "u5", init_cash)
        rows.append(_pack("KR", pname, "KR_F5_이원화(퀀터AI50+저평가50)", f"대형우량주({int(m_158.sum())})", "F4 퀀터멘털 AI 50% + F2 저평가바닥 50%", r_f5, s_f5, ru_5.metrics["cum_ret_pct"], ru_5.metrics["mdd_pct"]))
        if pname == "full_4.5y":
            curves_45["KR_F5_이원화(퀀터AI50+저평가50)"] = _downsample_curve(r_f5.dates, r_f5.equity)

    for yn, sd, ed in YEAR_WINDOWS:
        bh = benchmark_buy_and_hold(p_ext, sd, ed)
        yearly.append({"market": "KR", "year": yn, "model": "벤치마크_KOSPI0", "cum_ret_pct": round(bh.metrics["cum_ret_pct"], 2), "mdd_pct": round(bh.metrics["mdd_pct"], 1), "n_trades": 0})
        yc = {}
        for mid, _, _, sc, pol, mask in specs:
            ry = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid, cost_mult=1.0, allowed_symbols=mask, size_mult_by_day=sm_ext)
            yc[mid] = ry
            yearly.append({"market": "KR", "year": yn, "model": mid, "cum_ret_pct": round(ry.metrics["cum_ret_pct"], 2), "mdd_pct": round(ry.metrics["mdd_pct"], 1), "n_trades": int(ry.metrics["n_trades"])})
        ry5 = _blend_two_results(yc["KR_F4_퀀터멘털AI(39피처+흑자)"], yc["KR_F2_저평가바닥+추세전환"], 0.50, "KR_F5", init_cash)
        yearly.append({"market": "KR", "year": yn, "model": "KR_F5_이원화(퀀터AI50+저평가50)", "cum_ret_pct": round(ry5.metrics["cum_ret_pct"], 2), "mdd_pct": round(ry5.metrics["mdd_pct"], 1), "n_trades": int(ry5.metrics["n_trades"])})

    # Coverage diagnostics for KR
    cov = {}
    for d in ("2022-07-01", "2023-12-19", "2025-12-19", "2026-12-18"):
        idx = next((k for k, x in enumerate(p_ext.dates) if x >= d), p_ext.n_days - 1)
        cov[p_ext.dates[idx]] = {
            "all543_fund_pct": round(float(np.mean(fp["has_fund"][idx])) * 100.0, 1),
            "large158_fund_pct": round(float(np.mean(fp["has_fund"][idx, m_158])) * 100.0, 1),
            "large158_pbr_pct": round(float(np.mean(np.isfinite(fp["pbr"][idx, m_158]))) * 100.0, 1),
        }

    today_cands = _format_today_candidates(
        "KR", p_ext, meta, a_ext, fp,
        {
            "KR_F0_기술전용": sc_f0,
            "KR_F2_저평가바닥": sc_f2,
            "KR_F3_딥밸류바닥": sc_f3,
            "KR_F4_퀀터멘털AI": sc_f4,
        },
        allowed_mask=m_158,
    )
    return {
        "regime": cur_reg,
        "coverage": cov,
        "top_feature_importance": kr_imp[:15],
        "rows": rows,
        "yearly": yearly,
        "curves": curves_45,
        "today_candidates": today_cands,
        "last_date": p_ext.dates[-1],
    }


def run_us_fundamental_study() -> dict:
    p_ext, meta = load_expanded_us_panel()
    us_fund = load_fundamentals("US")
    fp = build_causal_fundamental_panel(p_ext, us_fund)

    f_tech, a_ext = build_features(p_ext)
    st_ext, sm_ext, diag_ext = classify_four_state_regime(p_ext, a_ext)
    cur_reg = describe_regime_at(p_ext, st_ext, sm_ext, diag_ext, p_ext.n_days - 1)

    # 1) Technical-only 33-feature AI ensemble (exact US_M2 baseline)
    ens_tech, rank_tech = build_multi_horizon_ai_ensemble(p_ext, f_tech, mode="raw")
    rs_break = score_rule_momentum(p_ext, a_ext, use_regime=False)
    abs_g = build_absolute_momentum_guard(p_ext, f_tech, a_ext)
    bot_v2_rule, _ = build_bot5_v2_scores(p_ext, f_tech, a_ext, ens_tech)

    sc_f0 = np.where(
        np.isfinite(rs_break) & (rs_break > 0) & abs_g & np.isfinite(ens_tech) & (ens_tech > 0.0) & (rank_tech >= 0.70),
        0.55 * rank_tech + 0.45 * a_ext["rs_60d_rank"],
        np.nan,
    )

    # 2) Quantamental 40-feature AI ensemble (33 tech + 7 strictly causal PIT fundamentals)
    f_qm = append_fundamental_features(f_tech, fp)
    ens_qm, rank_qm, us_imp = fit_quantamental_ensemble(
        p_ext, f_qm, list(FEATURE_NAMES) + FUND_FEATURE_NAMES, mode="raw"
    )

    prof = fp["op_profitable"]
    roe = fp["roe"]
    pbr = fp["pbr"]
    per = fp["per"]
    gr = fp["op_growth"]
    turn = fp["turnaround"]
    vr = fp["value_rank"]
    qv = fp["quality_value_score"]
    has_f = fp["has_fund"] > 0.5
    qv_safe = np.where(np.isfinite(qv), qv, 0.5)

    # Quality-Profit Guard: drops unprofitable cash-burning stocks when PIT financials are visible
    not_loss = (~has_f) | (prof >= 0.5) | (turn >= 0.5)
    quality_ok = not_loss & ((~np.isfinite(roe)) | (roe >= 0.05) | (turn >= 0.5))

    # F1: US_M2 + Quality-Profit Guard
    sc_f1 = np.where(quality_ok & np.isfinite(sc_f0), sc_f0, np.nan)

    # F2: US GARP + Trend Breakout (Profitable + reasonable valuation OR strong earnings growth >= 25%)
    garp_ok = (
        not_loss
        & (
            (~has_f)
            | (np.isfinite(per) & (per <= 45.0))
            | (np.isfinite(vr) & (vr >= 0.40))
            | (np.isfinite(gr) & (gr >= 0.25))
            | (turn >= 0.5)
        )
    )
    sc_f2 = np.where(
        garp_ok & np.isfinite(rs_break) & (rs_break > 0) & abs_g & np.isfinite(ens_tech) & (ens_tech > 0.0) & (rank_tech >= 0.65),
        0.45 * rank_tech + 0.30 * a_ext["rs_60d_rank"] + 0.25 * qv_safe,
        np.nan,
    )

    # F3: US Value-Bottom + Trend Turnaround (Profitable + Cheaper half of US market PBR/PER + ROE>=8% or Growth>0 + BOT5_V2)
    us_val_bot_ok = (
        has_f
        & ((prof >= 0.5) | (turn >= 0.5))
        & (np.isfinite(vr) & (vr >= 0.50))
        & ((np.isfinite(roe) & (roe >= 0.08)) | (np.isfinite(gr) & (gr > 0.0)) | (turn >= 0.5))
    )
    sc_f3 = np.where(
        us_val_bot_ok & np.isfinite(bot_v2_rule) & np.isfinite(ens_tech) & (ens_tech > 0.0),
        0.40 * rank_tech + 0.40 * qv_safe + 0.20 * bot_v2_rule,
        np.nan,
    )

    # F4: US Quantamental 40-Feature AI + Quality-Profit Guard + RS Breakout + AbsMom
    sc_f4 = np.where(
        quality_ok & np.isfinite(rs_break) & (rs_break > 0) & abs_g & np.isfinite(ens_qm) & (ens_qm > 0.0) & (rank_qm >= 0.70),
        0.55 * rank_qm + 0.45 * a_ext["rs_60d_rank"],
        np.nan,
    )

    in_base = np.array([bool(meta[s]["in_base107"]) for s in p_ext.symbols])
    m_unseen = ~in_base
    init_cash = float(MARKET_CONFIG["US"]["initial_cash"])
    u_lbl = f"미국확장({p_ext.n_symbols})"

    rows: List[dict] = []
    yearly: List[dict] = []
    curves_35: Dict[str, List[dict]] = {}

    specs = [
        ("US_F0_기술전용_챔피언(US_M2)", u_lbl, "기존 기술적 전용 챔피언 (비교기준, 33피처+RS돌파)", sc_f0, POL_CONC_3),
        ("US_F1_재무지뢰제거(흑자+ROE)", u_lbl, "US_M2 + 흑자(영업·순이익>0) & ROE≥5%/턴어라운드", sc_f1, POL_CONC_3),
        ("US_F2_GARP합리가치+추세돌파", u_lbl, "흑자 + 합리적 밸류/고성장(GARP) + 퀄리티밸류 랭킹", sc_f2, POL_CONC_3),
        ("US_F3_저평가바닥+추세전환", u_lbl, "흑자 + PBR/PER 저평가 상위50% + ROE/개선 + 바닥V2", sc_f3, POL_CONC_3),
        ("US_F4_퀀터멘털AI(39피처+흑자)", u_lbl, "재무6+기술33 순수 39피처 2D LGBM + 흑자·ROE가드 + RS돌파", sc_f4, POL_CONC_3),
    ]

    for pname, sd, ed in US_PERIODS:
        bh = benchmark_buy_and_hold(p_ext, sd, ed)
        rows.append(_pack("US", pname, "벤치마크_SPY", "벤치마크", "SPY 단순 보유", bh, bh))
        if pname == "pit_3.5y":
            curves_35["벤치마크_SPY"] = _downsample_curve(bh.dates, bh.equity)

        res_map: Dict[str, Tuple[BacktestResult, BacktestResult]] = {}
        for mid, ulbl, desc, sc, pol in specs:
            r1 = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid, cost_mult=1.0, size_mult_by_day=sm_ext)
            s1 = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid, cost_mult=1.5, size_mult_by_day=sm_ext)
            ru = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid + "_u", cost_mult=1.0, allowed_symbols=m_unseen, size_mult_by_day=sm_ext)
            res_map[mid] = (r1, s1)
            rows.append(_pack("US", pname, mid, ulbl, desc, r1, s1, ru.metrics["cum_ret_pct"], ru.metrics["mdd_pct"]))
            if pname == "pit_3.5y":
                curves_35[mid] = _downsample_curve(r1.dates, r1.equity)

        r_f5 = _blend_two_results(res_map["US_F4_퀀터멘털AI(39피처+흑자)"][0], res_map["US_F3_저평가바닥+추세전환"][0], 0.50, "US_F5_이원화(퀀터추세50+가치바닥50)", init_cash)
        s_f5 = _blend_two_results(res_map["US_F4_퀀터멘털AI(39피처+흑자)"][1], res_map["US_F3_저평가바닥+추세전환"][1], 0.50, "US_F5_이원화(퀀터추세50+가치바닥50)", init_cash)
        ru_4 = run_backtest(p_ext, sc_f4, a_ext["ma20"], POL_CONC_3, sd, ed, "u4", cost_mult=1.0, allowed_symbols=m_unseen, size_mult_by_day=sm_ext)
        ru_3 = run_backtest(p_ext, sc_f3, a_ext["ma20"], POL_CONC_3, sd, ed, "u3", cost_mult=1.0, allowed_symbols=m_unseen, size_mult_by_day=sm_ext)
        ru_5 = _blend_two_results(ru_4, ru_3, 0.50, "u5", init_cash)
        rows.append(_pack("US", pname, "US_F5_이원화(퀀터추세50+가치바닥50)", u_lbl, "F4 퀀터멘털 추세 50% + F3 저평가바닥 50%", r_f5, s_f5, ru_5.metrics["cum_ret_pct"], ru_5.metrics["mdd_pct"]))
        if pname == "pit_3.5y":
            curves_35["US_F5_이원화(퀀터추세50+가치바닥50)"] = _downsample_curve(r_f5.dates, r_f5.equity)

    for yn, sd, ed in YEAR_WINDOWS:
        bh = benchmark_buy_and_hold(p_ext, sd, ed)
        yearly.append({"market": "US", "year": yn, "model": "벤치마크_SPY", "cum_ret_pct": round(bh.metrics["cum_ret_pct"], 2), "mdd_pct": round(bh.metrics["mdd_pct"], 1), "n_trades": 0})
        yc = {}
        for mid, _, _, sc, pol in specs:
            ry = run_backtest(p_ext, sc, a_ext["ma20"], pol, sd, ed, mid, cost_mult=1.0, size_mult_by_day=sm_ext)
            yc[mid] = ry
            yearly.append({"market": "US", "year": yn, "model": mid, "cum_ret_pct": round(ry.metrics["cum_ret_pct"], 2), "mdd_pct": round(ry.metrics["mdd_pct"], 1), "n_trades": int(ry.metrics["n_trades"])})
        ry5 = _blend_two_results(yc["US_F4_퀀터멘털AI(39피처+흑자)"], yc["US_F3_저평가바닥+추세전환"], 0.50, "US_F5", init_cash)
        yearly.append({"market": "US", "year": yn, "model": "US_F5_이원화(퀀터추세50+가치바닥50)", "cum_ret_pct": round(ry5.metrics["cum_ret_pct"], 2), "mdd_pct": round(ry5.metrics["mdd_pct"], 1), "n_trades": int(ry5.metrics["n_trades"])})

    cov = {}
    for d in ("2022-07-01", "2023-07-03", "2023-12-19", "2025-12-19", "2026-12-18"):
        idx = next((k for k, x in enumerate(p_ext.dates) if x >= d), p_ext.n_days - 1)
        cov[p_ext.dates[idx]] = {
            "all284_fund_pct": round(float(np.mean(fp["has_fund"][idx])) * 100.0, 1),
            "all284_pbr_pct": round(float(np.mean(np.isfinite(fp["pbr"][idx]))) * 100.0, 1),
        }

    today_cands = _format_today_candidates(
        "US", p_ext, meta, a_ext, fp,
        {
            "US_F0_기술전용": sc_f0,
            "US_F2_GARP추세": sc_f2,
            "US_F3_저평가바닥": sc_f3,
            "US_F4_퀀터멘털AI": sc_f4,
        },
        allowed_mask=None,
    )
    return {
        "regime": cur_reg,
        "coverage": cov,
        "top_feature_importance": us_imp[:15],
        "rows": rows,
        "yearly": yearly,
        "curves": curves_35,
        "today_candidates": today_cands,
        "last_date": p_ext.dates[-1],
    }


def write_outputs(payload: dict) -> None:
    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)

    (OUT_STUDY_DIR / "fundamental_study.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    all_rows = payload["KR"]["rows"] + payload["US"]["rows"]
    with (OUT_REPORT_DIR / "summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)

    # Markdown Analysis Report
    lines = [
        "# 기본적 분석(PBR·PER·ROE·흑자/턴어라운드) + 기술적 바닥·추세 시뮬레이션 비교 보고서",
        "",
        "> **주의**: 모든 백테스트·시뮬레이션 결과는 과거 데이터 기반의 **모의(PAPER) 검증**이며, 미래 수익이나 손실 방지를 보장하지 않습니다.",
        "",
        "## 1. Point-in-Time(무누수) 재무 데이터 설계",
        "- **국내(KR 543종목 / 대형우량주 158종목)**: 공식 **OpenDART `fnlttMultiAcnt`** (2021~2026년 1Q·2Q·3Q·사업보고서)의 실제 공시 접수일(`rcept_no`) 다음 날(`+1일`)부터만 재무제표를 반영해 미래 정보 누수를 원천 차단했습니다. PBR·PER은 공시 자본총계/순이익과 분할조정 주식수를 결합해 매 거래일 시점 기준으로 재계산했습니다.",
        "- **미국(US 284종목)**: Yahoo `fundamentals-timeseries` (연간 4개년 + 최근 5개 분기)에 보수적 공시 지연(**연간 10-K `+90일`**, **분기 10-Q `+45일`**)을 강제 적용했고, ADR(TSM·ASML 등) 통화 왜곡을 막기 위해 `asOfDate` 기준 PBR·PER을 당일 주가 비율로 시점 환산했습니다.",
        "- **미국 기간 안내**: Yahoo 무료 연간 재무는 `2022년 말/2023년 초` 결산부터 제공되므로, `+90일` 지연 적용 후 미국 재무가 85% 이상 채워지는 **`pit_3.5y (2023-07-03 ~ 2026-12-18)`** 및 **`recent_3y` / `recent_1y`**를 핵심 비교 구간으로 사용했습니다.",
        "",
        "### 시점별 재무 커버리지",
        f"- **KR**: `{json.dumps(payload['KR']['coverage'], ensure_ascii=False)}`",
        f"- **US**: `{json.dumps(payload['US']['coverage'], ensure_ascii=False)}`",
        "",
    ]

    for mkt, main_p in (("KR", "full_4.5y"), ("US", "pit_3.5y")):
        lines.append(f"## {'2. 국내(KR)' if mkt == 'KR' else '3. 미국(US)'} 기술적 전용(F0) vs 펀더멘털 결합(F1~F5)")
        for p in ([x[0] for x in KR_PERIODS] if mkt == "KR" else [x[0] for x in US_PERIODS]):
            lines.append(f"\n### {mkt} — `{p}`")
            lines.append("| 모델 | 누적수익률 | 연복리(CAGR) | 샤프 | MDD | 거래수 | 승률 | 비용1.5x | 상위1제외 | 신규종목OOS |")
            lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
            for r in [x for x in payload[mkt]["rows"] if x["period"] == p]:
                u_s = f"{r['unseen_ret_pct']:+.1f}%" if r["unseen_ret_pct"] is not None else "—"
                lines.append(
                    f"| {r['model']} | {r['cum_ret_pct']:+.2f}% | {r['cagr_pct']:+.2f}% | {r['sharpe']:+.2f} | "
                    f"-{r['mdd_pct']:.1f}% | {r['n_trades']} | {r['win_rate_pct']:.1f}% | "
                    f"{r['cost_1.5x_pct']:+.2f}% | {r['ex_top_sym_pct']:+.2f}% | {u_s} |"
                )
        lines.append("")

    (OUT_REPORT_DIR / "analysis.md").write_text("\n".join(lines), encoding="utf-8")

    # Interactive HTML Dashboard
    data_json = json.dumps(payload, ensure_ascii=False)
    html = f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8"/>
<title>기본적 분석(PBR·PER·ROE) + 기술적 바닥·추세 비교 대시보드</title>
<style>
  :root {{ --bg:#0b1020; --card:#131b31; --line:#24304f; --txt:#e8edf7; --mut:#94a3b8; --up:#34d399; --dn:#f87171; --acc:#60a5fa; --gold:#fbbf24; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Pretendard",sans-serif; background:var(--bg); color:var(--txt); line-height:1.5; }}
  .wrap {{ max-width:1360px; margin:0 auto; padding:24px; }}
  h1 {{ font-size:24px; margin:0 0 8px; }}
  .sub {{ color:var(--mut); font-size:13px; margin-bottom:20px; }}
  .tabs {{ display:flex; gap:8px; margin-bottom:18px; flex-wrap:wrap; }}
  .tab {{ padding:9px 16px; border-radius:8px; background:var(--card); border:1px solid var(--line); color:var(--txt); cursor:pointer; font-weight:600; font-size:13px; }}
  .tab.active {{ background:var(--acc); color:#061224; border-color:var(--acc); }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:18px; margin-bottom:18px; }}
  .card h2 {{ font-size:16px; margin:0 0 12px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:12px; margin-bottom:16px; }}
  .kpi {{ background:#0e1529; border:1px solid var(--line); border-radius:10px; padding:12px 14px; }}
  .kpi .lbl {{ font-size:12px; color:var(--mut); }}
  .kpi .val {{ font-size:20px; font-weight:700; margin-top:4px; }}
  .pos {{ color:var(--up); }} .neg {{ color:var(--dn); }} .gold {{ color:var(--gold); }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
  th, td {{ padding:8px 10px; border-bottom:1px solid var(--line); text-align:right; }}
  th:first-child, td:first-child, th:nth-child(2), td:nth-child(2) {{ text-align:left; }}
  th {{ color:var(--mut); font-weight:600; background:#0f172b; }}
  tr.hl {{ background:rgba(96,165,250,0.10); }}
  .badge {{ display:inline-block; padding:2px 7px; border-radius:999px; font-size:11px; font-weight:600; }}
  .b-val {{ background:rgba(52,211,153,0.18); color:#6ee7b7; }}
  .b-trn {{ background:rgba(251,191,36,0.18); color:#fde68a; }}
  .b-gro {{ background:rgba(96,165,250,0.18); color:#93c5fd; }}
  .b-bad {{ background:rgba(248,113,113,0.18); color:#fca5a5; }}
  .legend {{ display:flex; gap:14px; flex-wrap:wrap; font-size:12px; margin-bottom:8px; color:var(--mut); }}
  .dot {{ display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:5px; vertical-align:middle; }}
  .notice {{ font-size:12px; color:var(--mut); border-left:3px solid var(--gold); padding:8px 12px; background:#0e1529; border-radius:6px; margin-bottom:16px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>📊 기본적 분석(PBR·PER·ROE·흑자) + 기술적 바닥·추세 비교 시뮬레이션</h1>
  <div class="sub">엄격한 Point-in-Time(공시일+1일 / 미국 10-K +90일·10-Q +45일 지연) 무누수 검증 · PAPER 전용 연구 리포트</div>
  <div class="notice">
    ⚠️ 본 결과는 과거 데이터 기반 모의(PAPER) 백테스트이며 미래 수익을 보장하지 않습니다. 생존편향 및 무료 재무 이력 범위(국내 OpenDART 4.5년 / 미국 Yahoo PIT 3.5년)를 함께 확인하세요.
  </div>
  <div class="tabs">
    <button class="tab active" id="btn-KR" onclick="selectMarket('KR')">🇰🇷 국내주식 (대형우량주 158 / OpenDART 4.5년)</button>
    <button class="tab" id="btn-US" onclick="selectMarket('US')">🇺🇸 미국주식 (확장 284 / Yahoo PIT 3.5년)</button>
  </div>
  <div id="period-tabs" class="tabs"></div>
  <div id="kpi-grid" class="grid"></div>
  <div class="card">
    <h2 id="chart-title">누적 수익률 곡선 비교 (기술적 전용 F0 vs 펀더멘털 결합 F1~F5)</h2>
    <div id="chart-legend" class="legend"></div>
    <svg id="eq-svg" viewBox="0 0 1100 320" width="100%" height="320" style="background:#0a1020;border-radius:8px;border:1px solid #24304f;"></svg>
  </div>
  <div class="card">
    <h2 id="tbl-title">전략별 성과 및 과최적화 방지 게이트 비교</h2>
    <div style="overflow-x:auto;"><table id="cmp-table"></table></div>
  </div>
  <div class="card">
    <h2>연도별 수익률 비교 (하락장·횡보장·상승장 검증)</h2>
    <div style="overflow-x:auto;"><table id="yr-table"></table></div>
  </div>
  <div class="card">
    <h2 id="cand-title">최신 기준일 재무+기술 매수 후보 (PBR·PER·ROE·영업이익 YoY 포함)</h2>
    <div id="cand-tabs" class="tabs"></div>
    <div style="overflow-x:auto;"><table id="cand-table"></table></div>
  </div>
</div>
<script>
const DATA = {data_json};
let curMkt = "KR";
let curPeriod = "full_4.5y";
let curCandTab = "";
const COLORS = ["#94a3b8","#60a5fa","#34d399","#fbbf24","#f472b6","#a78bfa","#38bdf8","#fb923c"];

function fmtPct(v) {{
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const cls = v >= 0 ? "pos" : "neg";
  return `<span class="${{cls}}">${{v >= 0 ? "+" : ""}}${{Number(v).toFixed(2)}}%</span>`;
}}
function fmtNum(v, d=2, suf="") {{
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return Number(v).toFixed(d) + suf;
}}
function selectMarket(m) {{
  curMkt = m;
  document.getElementById("btn-KR").classList.toggle("active", m === "KR");
  document.getElementById("btn-US").classList.toggle("active", m === "US");
  curPeriod = m === "KR" ? "full_4.5y" : "pit_3.5y";
  const cKeys = Object.keys(DATA[m]["today_candidates"]);
  curCandTab = cKeys[cKeys.length - 1] || "";
  render();
}}
function selectPeriod(p) {{ curPeriod = p; render(); }}
function selectCand(k) {{ curCandTab = k; renderCands(); }}

function renderChart(curves) {{
  const svg = document.getElementById("eq-svg");
  const leg = document.getElementById("chart-legend");
  const keys = Object.keys(curves);
  let minY = 0, maxY = 10;
  let allDates = [];
  keys.forEach(k => {{
    curves[k].forEach(pt => {{
      if (pt.r < minY) minY = pt.r;
      if (pt.r > maxY) maxY = pt.r;
    }});
    if (curves[k].length > allDates.length) allDates = curves[k].map(x => x.d);
  }});
  const padY = Math.max(5, (maxY - minY) * 0.08);
  minY -= padY; maxY += padY;
  const W = 1100, H = 320, L = 62, R = 20, T = 18, B = 32;
  const xOf = (i, n) => L + (i / Math.max(1, n - 1)) * (W - L - R);
  const yOf = (v) => T + (1 - (v - minY) / Math.max(1e-6, maxY - minY)) * (H - T - B);
  let g = "";
  for (let i = 0; i <= 4; i++) {{
    const val = minY + (i / 4) * (maxY - minY);
    const y = yOf(val);
    g += `<line x1="${{L}}" y1="${{y}}" x2="${{W-R}}" y2="${{y}}" stroke="#1e293b" stroke-width="1"/>`;
    g += `<text x="${{L-8}}" y="${{y+4}}" fill="#94a3b8" font-size="11" text-anchor="end">${{val.toFixed(0)}}%</text>`;
  }}
  if (minY < 0 && maxY > 0) {{
    const y0 = yOf(0);
    g += `<line x1="${{L}}" y1="${{y0}}" x2="${{W-R}}" y2="${{y0}}" stroke="#475569" stroke-dasharray="4 4" stroke-width="1"/>`;
  }}
  let legHtml = "";
  keys.forEach((k, idx) => {{
    const arr = curves[k];
    if (!arr || arr.length < 2) return;
    const col = COLORS[idx % COLORS.length];
    const sw = k.includes("F0") || k.includes("F4") || k.includes("F2") ? 2.4 : 1.7;
    const dash = k.includes("벤치마크") ? 'stroke-dasharray="5 4"' : "";
    const pts = arr.map((pt, i) => `${{xOf(i, arr.length).toFixed(1)}},${{yOf(pt.r).toFixed(1)}}`).join(" ");
    g += `<polyline fill="none" stroke="${{col}}" stroke-width="${{sw}}" ${{dash}} points="${{pts}}"/>`;
    const lastR = arr[arr.length - 1].r;
    legHtml += `<span><span class="dot" style="background:${{col}}"></span>${{k}} (${{lastR >= 0 ? "+" : ""}}${{lastR.toFixed(1)}}%)</span>`;
  }});
  if (allDates.length >= 2) {{
    [0, Math.floor(allDates.length/2), allDates.length - 1].forEach(idx => {{
      const x = xOf(idx, allDates.length);
      g += `<text x="${{x}}" y="${{H-10}}" fill="#94a3b8" font-size="11" text-anchor="middle">${{allDates[idx]}}</text>`;
    }});
  }}
  svg.innerHTML = g;
  leg.innerHTML = legHtml;
}}

function renderCands() {{
  const d = DATA[curMkt];
  const cKeys = Object.keys(d["today_candidates"]);
  document.getElementById("cand-tabs").innerHTML = cKeys.map(k =>
    `<button class="tab ${{k === curCandTab ? "active" : ""}}" onclick="selectCand('${{k}}')">${{k}} (${{d["today_candidates"][k].length}})</button>`
  ).join("");
  const rows = d["today_candidates"][curCandTab] || [];
  let html = "<thead><tr><th>종목</th><th>종목명</th><th>종가</th><th>점수</th><th>RS60</th><th>PBR</th><th>PER</th><th>ROE</th><th>부채비율</th><th>영업이익YoY</th><th>재무판정</th></tr></thead><tbody>";
  if (!rows.length) {{
    html += `<tr><td colspan="11" style="text-align:center;color:#94a3b8;padding:18px;">기준일(${{d["last_date"]}}) 현재 조건을 통과한 신규 진입 후보가 없습니다.</td></tr>`;
  }} else {{
    rows.forEach(r => {{
      const bc = r["verdict"] === "저평가우량" || r["verdict"] === "가치매력" ? "b-val"
               : r["verdict"] === "실적턴어라운드" ? "b-trn"
               : r["verdict"] === "적자주의" ? "b-bad" : "b-gro";
      html += `<tr>
        <td><b>${{r["symbol"]}}</b></td>
        <td>${{r["name"]}}</td>
        <td>${{r["close"].toLocaleString()}}</td>
        <td>${{fmtNum(r["score"], 3)}}</td>
        <td>${{fmtNum(r["rs60"], 1, "%")}}</td>
        <td>${{fmtNum(r["pbr"], 2, "x")}}</td>
        <td>${{fmtNum(r["per"], 1, "x")}}</td>
        <td>${{fmtNum(r["roe_pct"], 1, "%")}}</td>
        <td>${{fmtNum(r["debt_pct"], 0, "%")}}</td>
        <td>${{fmtPct(r["op_yoy_pct"])}}</td>
        <td><span class="badge ${{bc}}">${{r["verdict"]}}</span></td>
      </tr>`;
    }});
  }}
  html += "</tbody>";
  document.getElementById("cand-table").innerHTML = html;
}}

function render() {{
  const d = DATA[curMkt];
  const periods = [...new Set(d["rows"].map(r => r["period"]))];
  document.getElementById("period-tabs").innerHTML = periods.map(p =>
    `<button class="tab ${{p === curPeriod ? "active" : ""}}" onclick="selectPeriod('${{p}}')">기간: ${{p}}</button>`
  ).join("");

  const pRows = d["rows"].filter(r => r["period"] === curPeriod);
  const f0 = pRows.find(r => r["model"].includes("F0"));
  const bestQm = pRows.filter(r => !r["model"].includes("F0") && !r["model"].includes("벤치마크"))
                      .sort((a, b) => b["sharpe"] - a["sharpe"])[0];
  const bestRet = pRows.filter(r => !r["model"].includes("F0") && !r["model"].includes("벤치마크"))
                       .sort((a, b) => b["cum_ret_pct"] - a["cum_ret_pct"])[0];

  document.getElementById("kpi-grid").innerHTML = `
    <div class="kpi"><div class="lbl">현재 장세 (${{d["last_date"]}})</div><div class="val gold">${{d["regime"]["label"]}}</div></div>
    <div class="kpi"><div class="lbl">기존 기술전용 F0 (${{curPeriod}})</div><div class="val">${{f0 ? fmtPct(f0["cum_ret_pct"]) : "—"}} <span style="font-size:12px;color:#94a3b8;">Sh ${{f0 ? f0["sharpe"] : "—"}} / MDD -${{f0 ? f0["mdd_pct"] : "—"}}%</span></div></div>
    <div class="kpi"><div class="lbl">최고 샤프 펀더멘털 모델</div><div class="val">${{bestQm ? fmtPct(bestQm["cum_ret_pct"]) : "—"}} <span style="font-size:12px;color:#94a3b8;">${{bestQm ? bestQm["model"] : ""}} (Sh ${{bestQm ? bestQm["sharpe"] : ""}})</span></div></div>
    <div class="kpi"><div class="lbl">최고 수익 펀더멘털 모델</div><div class="val">${{bestRet ? fmtPct(bestRet["cum_ret_pct"]) : "—"}} <span style="font-size:12px;color:#94a3b8;">${{bestRet ? bestRet["model"] : ""}} (MDD -${{bestRet ? bestRet["mdd_pct"] : ""}}%)</span></div></div>
  `;

  document.getElementById("chart-title").textContent =
    curMkt === "KR" ? "국내 4.5년 누적 수익률 곡선 (기술전용 F0 vs 펀더멘털 결합 F1~F5)"
                    : "미국 PIT 3.5년(2023-07~2026-12) 누적 수익률 곡선 (기술전용 F0 vs 펀더멘털 결합 F1~F5)";
  renderChart(d["curves"]);

  let th = "<thead><tr><th>모델</th><th>설명</th><th>누적수익률</th><th>연복리</th><th>샤프</th><th>MDD</th><th>거래수</th><th>승률</th><th>비용1.5x</th><th>상위1제외</th><th>신규종목OOS</th></tr></thead><tbody>";
  pRows.forEach(r => {{
    const isHl = bestQm && r["model"] === bestQm["model"];
    th += `<tr class="${{isHl ? "hl" : ""}}">
      <td><b>${{r["model"]}}</b></td>
      <td style="color:#94a3b8;">${{r["desc"]}}</td>
      <td>${{fmtPct(r["cum_ret_pct"])}}</td>
      <td>${{fmtPct(r["cagr_pct"])}}</td>
      <td>${{fmtNum(r["sharpe"], 2)}}</td>
      <td class="neg">-${{fmtNum(r["mdd_pct"], 1, "%")}}</td>
      <td>${{r["n_trades"]}}</td>
      <td>${{fmtNum(r["win_rate_pct"], 1, "%")}}</td>
      <td>${{fmtPct(r["cost_1.5x_pct"])}}</td>
      <td>${{fmtPct(r["ex_top_sym_pct"])}}</td>
      <td>${{r["unseen_ret_pct"] !== null ? fmtPct(r["unseen_ret_pct"]) : "—"}}</td>
    </tr>`;
  }});
  th += "</tbody>";
  document.getElementById("cmp-table").innerHTML = th;

  // Yearly table
  const yrs = [...new Set(d["yearly"].map(x => x["year"]))];
  const mods = [...new Set(d["yearly"].map(x => x["model"]))];
  let yh = "<thead><tr><th>모델</th>" + yrs.map(y => `<th>${{y}}</th>`).join("") + "</tr></thead><tbody>";
  mods.forEach(m => {{
    yh += `<tr><td><b>${{m}}</b></td>`;
    yrs.forEach(y => {{
      const rec = d["yearly"].find(x => x["model"] === m && x["year"] === y);
      yh += `<td>${{rec ? fmtPct(rec["cum_ret_pct"]) : "—"}}</td>`;
    }});
    yh += "</tr>";
  }});
  yh += "</tbody>";
  document.getElementById("yr-table").innerHTML = yh;

  document.getElementById("cand-title").textContent = `최신 기준일(${{d["last_date"]}}) 재무+기술 매수 후보`;
  renderCands();
}}

selectMarket("KR");
</script>
</body>
</html>
"""
    (OUT_REPORT_DIR / "index.html").write_text(html, encoding="utf-8")


def main() -> None:
    kr = run_kr_fundamental_study()
    us = run_us_fundamental_study()
    payload = {"KR": kr, "US": us}
    write_outputs(payload)

    for mkt, periods in (("KR", ("full_4.5y", "recent_3y", "recent_1y")), ("US", ("pit_3.5y", "recent_3y", "recent_1y", "full_4.5y"))):
        print(f"\n================ {mkt} QUANTAMENTAL COMPARISON ================")
        print("Coverage:", payload[mkt]["coverage"])
        print("Top Feature Importance (% gain):", payload[mkt]["top_feature_importance"][:10])
        for p in periods:
            print(f"\n--- {mkt} {p} ---")
            for r in [x for x in payload[mkt]["rows"] if x["period"] == p]:
                u_s = f"{r['unseen_ret_pct']:+6.1f}%" if r["unseen_ret_pct"] is not None else "    —  "
                print(
                    f"{r['model']:34s} | ret={r['cum_ret_pct']:+7.2f}% | cagr={r['cagr_pct']:+6.2f}% | "
                    f"sh={r['sharpe']:+5.2f} | mdd=-{r['mdd_pct']:4.1f}% | tr={r['n_trades']:3d} | "
                    f"win={r['win_rate_pct']:4.1f}% | c1.5={r['cost_1.5x_pct']:+7.2f}% | ex1={r['ex_top_sym_pct']:+7.2f}% | unseen={u_s}"
                )
        print(f"\n--- {mkt} TODAY ({payload[mkt]['last_date']}) TOP QUANTAMENTAL CANDIDATES ---")
        for k, arr in payload[mkt]["today_candidates"].items():
            print(f"  [{k}] ({len(arr)} shown):")
            for c in arr[:5]:
                print(
                    f"    {c['symbol']:6s} {c['name'][:14]:14s} | PBR={str(c['pbr']):>5s} | PER={str(c['per']):>5s} | "
                    f"ROE={str(c['roe_pct']):>5s}% | Debt={str(c['debt_pct']):>4s}% | OpYoY={str(c['op_yoy_pct']):>6s}% | {c['verdict']}"
                )


if __name__ == "__main__":
    main()
