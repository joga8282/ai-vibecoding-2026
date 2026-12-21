"""Conservative Entry 4.5-Year Backtest Comparison Study (KR 158 & US 284).

Compares 6 realistic conservative entry modes against Baseline (B0) and Final #1 (M1)
over 4.5 years (2022-07-01 ~ 2026-12-18), strictly zero-lookahead, under Base 1.0x,
Cost 1.5x, and Adverse-Fill 1.5x (close + 0.25*(high-close) + 1.5x costs):

  - B0_BASE_OPEN       : Baseline (Next-Day Open, v1 regime, no overheat/fund filter)
  - M1_STD_LT75        : Current #1 Standard (Profitable + OH<75 + Macro75 + gap<=4%/chase<=5%)
  - C1_CONSERV_M2      : Conservative Lv1 (M2: OH<70 + 4-Tier Macro + gap<=3%/chase<=4%)
  - C2_STRICT_NO_CHASE : Conservative Lv2 (OH<65 + 4-Tier Macro + gap<=2%/chase<=2.5% + AI>=75%)
  - C3_TIGHT_RISK_SL5  : Conservative Lv3 (C1 entry + Tight SL -5% / Trail -8% / 4 slots)
  - C4_HALF_CASH_M2    : Conservative Lv4 (M2 capped at 50% max allocation, 50% cash buffer)
  - C5_DEFENSIVE_CORE  : Conservative Lv5 (KR: 40% M2 + 30% CH3 + 30% Cash | US: 35% SPY + 35% M2 + 30% Cash)
  - C6_ULTRA_SAFE_30   : Ultra-Conservative (C2 entry capped at 30% max allocation, 70% cash buffer)

Safety:
  - Offline research / PAPER ONLY. Zero edits to `champion-paper/`, `ai-ops/`, `app/`, `data/`, `.env`.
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

from champion_study import POL_CONC_3, build_multi_horizon_ai_ensemble  # noqa: E402
from channel_rotation_study import (  # noqa: E402
    ChannelPolicy,
    compute_causal_regression_channel,
    run_channel_rotation_backtest,
)
from close_bet_risk_study import (  # noqa: E402
    PERIODS,
    compute_macro_risk_index,
    compute_stock_overheat_score,
    load_macro_with_oil,
    macro_risk_to_size_mult,
    macro_risk_to_tiered_size_mult,
    run_close_bet_backtest,
)
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from engine import ExitPolicy, benchmark_buy_and_hold, run_backtest  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _rolling_mean, build_features  # noqa: E402
from final_model_tournament import _blend_equities, _equity_metrics  # noqa: E402
from regime import classify_four_state_regime  # noqa: E402
from regime_switch_study import classify_stable_regime_v2  # noqa: E402
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS  # noqa: E402

OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261221-conservative-entry-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-21-conservative-entry-study"

POL_CONSERV_TIGHT = ExitPolicy(
    name="conserv_4slot_sl5_tr8_act4_ma12",
    stop_loss_pct=0.05,
    take_profit_pct=None,
    trailing_stop_pct=0.08,
    trailing_activate_pct=0.04,
    exit_below_ma20_after_days=12,
    max_hold_days=50,
    max_positions=4,
)


def _evaluate_market(market: str, macro_raw: Dict[str, Dict[str, float]]) -> dict:
    print(f"\n[{market}] Running Conservative Entry 4.5y Comparison Backtest...")
    panel, sym_meta = load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()
    features, aux = build_features(panel)
    target_mode = "excess" if market == "KR" else "raw"
    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, features, mode=target_mode)
    _, base_size_v1, _ = classify_four_state_regime(panel, aux)
    reg_v2, base_size_v2, _ = classify_stable_regime_v2(panel, aux)
    base_v1_shift = np.concatenate([[base_size_v1[0]], base_size_v1[:-1]])

    macro_score = compute_macro_risk_index(panel, macro_raw)["macro_risk_score"]
    oh_score = compute_stock_overheat_score(panel, aux)["overheat_score"]

    fp = build_causal_fundamental_panel(panel, load_fundamentals(market))
    has_f = fp["has_fund"] > 0.5
    prof_mask = (~has_f) | (fp["op_profitable"] >= 0.5)
    prof_ch_mask = (~has_f) | (fp["op_profitable"] >= 0.5) | (fp["turnaround"] >= 0.5)

    # Channel rotation inputs (CH3)
    ch60 = compute_causal_regression_channel(panel.close, window=60, k_up=1.35, k_dn=1.15)
    ma120 = _rolling_mean(panel.close, 120)
    ma200 = _rolling_mean(panel.close, 200)
    ma240 = _rolling_mean(panel.close, 240)
    ma120_prev20 = np.vstack([np.full((20, panel.n_symbols), np.nan), ma120[:-20]])
    ma120_rising = np.isfinite(ma120) & np.isfinite(ma120_prev20) & (ma120 > ma120_prev20)
    uptrend_pool = (
        prof_ch_mask
        & np.isfinite(ch60["slope"]) & (ch60["slope"] > 0.0005)
        & (ch60["width"] >= 0.10)
        & np.isfinite(ma120) & (panel.close >= ma120 * 0.96)
        & ma120_rising
    )
    if market == "US":
        uptrend_pool = uptrend_pool & ((~np.isfinite(ma240)) | (panel.close >= ma240))
    qv_safe = np.where(np.isfinite(fp["quality_value_score"]), fp["quality_value_score"], 0.5)
    rank_trend = 0.45 * aux["rs_60d_rank"] + 0.35 * np.where(np.isfinite(ens_rank), ens_rank, 0.5) + 0.20 * qv_safe

    pol_ch3 = ChannelPolicy(
        name=f"{market}_CH3",
        max_slots=4,
        entry_z=-1.00,
        exit_z=1.20,
        use_regime_pause=True,
        shock_liquidate=True,
        trend_break_stop_pct=-0.18,
    )

    if market == "KR":
        v2_rule, _ = build_bot5_v2_scores(panel, features, aux, ens_pred)
        sc_raw = np.where(np.isfinite(v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * v2_rule, np.nan)
        allow_mask = np.array([sym_meta.get(s, {}).get("tier") == "대형우량주" for s in panel.symbols], dtype=bool)
    else:
        rs_b = score_rule_momentum(panel, aux, use_regime=False)
        abs_g = build_absolute_momentum_guard(panel, features, aux)
        above_240 = (~np.isfinite(ma240)) | (panel.close >= ma240)
        sc_raw = np.where(
            above_240 & np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70),
            0.55 * ens_rank + 0.45 * aux["rs_60d_rank"],
            np.nan,
        )
        allow_mask = np.ones(panel.n_symbols, dtype=bool)

    sc_fund = np.where(prof_mask, sc_raw, np.nan)
    sc_high_conv = np.where(prof_mask & np.isfinite(ens_rank) & (ens_rank >= 0.75), sc_raw, np.nan)

    sz_bal75 = macro_risk_to_size_mult(macro_score, base_size_v2, block_threshold=75.0, caution_threshold=45.0)
    sz_tier65 = macro_risk_to_tiered_size_mult(macro_score, base_size_v2, caution_lo=40.0, caution_hi=55.0, block_threshold=65.0)

    meta_labels = [
        ("B0_BASE_OPEN", "기준선: 기존 시가 진입 (개선 전)"),
        ("M1_STD_LT75", "표준 #1: 균형형 (과열<75 · 거시75)"),
        ("C1_CONSERV_M2", "보수 1단계 (M2): 과열<70 · 거시4단계 · 갭<=3%/추격<=4%"),
        ("C2_STRICT_NO_CHASE", "보수 2단계 (추격봉쇄): 과열<65 · AI상위25% · 갭<=2%/추격<=2.5%"),
        ("C3_TIGHT_RISK_SL5", "보수 3단계 (짧은손절): C1진입 · 손절-5%/트레일-8% · 4슬롯"),
        ("C4_HALF_CASH_M2", "보수 4단계 (현금50%버퍼): M2 50% + 안전현금 50%"),
        ("C5_DEFENSIVE_CORE", "보수 5단계 (방어분산): " + ("M2 40%+채널CH3 30%+현금30%" if market == "KR" else "SPY 35%+M2 35%+현금30%")),
        ("C6_ULTRA_SAFE_30", "초보수 (현금70%버퍼): 추격봉쇄 C2 30% + 안전현금 70%"),
    ]

    def _run_all(sd: str, ed: str, cost_mult: float, adv_frac: float) -> Dict[str, Tuple[np.ndarray, int, float, float]]:
        bh = benchmark_buy_and_hold(panel, sd, ed)
        cash_eq = np.ones_like(bh.equity, dtype=np.float64)

        r_b0 = run_backtest(
            panel, sc_raw, aux["ma20"], POL_CONC_3, sd, ed, "B0",
            cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=base_v1_shift,
        )
        r_m1 = run_close_bet_backtest(
            panel, sc_fund, aux["ma20"], POL_CONC_3, sd, ed, "M1",
            cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_bal75,
            overheat_score=oh_score, overheat_block_threshold=75.0,
            max_open_gap_pct=0.04, max_close_chase_pct=0.05, adverse_fill_frac=adv_frac,
        )
        r_c1 = run_close_bet_backtest(
            panel, sc_fund, aux["ma20"], POL_CONC_3, sd, ed, "C1",
            cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_tier65,
            overheat_score=oh_score, overheat_block_threshold=70.0,
            max_open_gap_pct=0.03, max_close_chase_pct=0.04, adverse_fill_frac=adv_frac,
        )
        r_c2 = run_close_bet_backtest(
            panel, sc_high_conv, aux["ma20"], POL_CONC_3, sd, ed, "C2",
            cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_tier65,
            overheat_score=oh_score, overheat_block_threshold=65.0,
            max_open_gap_pct=0.02, max_close_chase_pct=0.025, adverse_fill_frac=adv_frac,
        )
        r_c3 = run_close_bet_backtest(
            panel, sc_fund, aux["ma20"], POL_CONSERV_TIGHT, sd, ed, "C3",
            cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_tier65,
            overheat_score=oh_score, overheat_block_threshold=70.0,
            max_open_gap_pct=0.03, max_close_chase_pct=0.04, adverse_fill_frac=adv_frac,
        )
        eq_c4 = _blend_equities([(0.50, r_c1.equity), (0.50, cash_eq)], market, rebalance_days=126, cost_mult=cost_mult)
        eq_c6 = _blend_equities([(0.30, r_c2.equity), (0.70, cash_eq)], market, rebalance_days=126, cost_mult=cost_mult)

        if market == "KR":
            r_ch = run_channel_rotation_backtest(
                panel, rank_trend, uptrend_pool, ch60, ma200, pol_ch3, sd, ed,
                allowed_symbols=allow_mask, regime_states=reg_v2, cost_mult=cost_mult,
            )
            eq_c5 = _blend_equities([(0.40, r_c1.equity), (0.30, r_ch["equity"]), (0.30, cash_eq)], market, rebalance_days=126, cost_mult=cost_mult)
            c5_n = int(r_c1.metrics["n_trades"]) + int(r_ch["metrics"]["n_trades"])
            c5_wr = round(
                (r_c1.metrics["win_rate_pct"] * r_c1.metrics["n_trades"] + r_ch["metrics"]["win_rate_pct"] * r_ch["metrics"]["n_trades"])
                / max(c5_n, 1),
                1,
            )
            ch_exp = float(np.mean(np.abs(np.diff(r_ch["equity"])) > 1e-9) * 100.0) if len(r_ch["equity"]) > 1 else 0.0
            c5_exp = round(0.40 * r_c1.metrics["exposure_pct"] + 0.30 * ch_exp, 1)
        else:
            eq_c5 = _blend_equities([(0.35, bh.equity), (0.35, r_c1.equity), (0.30, cash_eq)], market, rebalance_days=126, cost_mult=cost_mult)
            c5_n = int(r_c1.metrics["n_trades"])
            c5_wr = round(r_c1.metrics["win_rate_pct"], 1)
            c5_exp = round(35.0 + 0.35 * r_c1.metrics["exposure_pct"], 1)

        def _pack(res) -> Tuple[np.ndarray, int, float, float]:
            return res.equity, int(res.metrics["n_trades"]), round(res.metrics["win_rate_pct"], 1), round(res.metrics["exposure_pct"], 1)

        return {
            "B0_BASE_OPEN": _pack(r_b0),
            "M1_STD_LT75": _pack(r_m1),
            "C1_CONSERV_M2": _pack(r_c1),
            "C2_STRICT_NO_CHASE": _pack(r_c2),
            "C3_TIGHT_RISK_SL5": _pack(r_c3),
            "C4_HALF_CASH_M2": (eq_c4, int(r_c1.metrics["n_trades"]), round(r_c1.metrics["win_rate_pct"], 1), round(0.50 * r_c1.metrics["exposure_pct"], 1)),
            "C5_DEFENSIVE_CORE": (eq_c5, c5_n, c5_wr, c5_exp),
            "C6_ULTRA_SAFE_30": (eq_c6, int(r_c2.metrics["n_trades"]), round(r_c2.metrics["win_rate_pct"], 1), round(0.30 * r_c2.metrics["exposure_pct"], 1)),
        }

    sd45, ed45 = PERIODS[0][1], PERIODS[0][2]
    res_base = _run_all(sd45, ed45, 1.0, 0.0)
    res_c15 = _run_all(sd45, ed45, 1.5, 0.0)
    res_adv = _run_all(sd45, ed45, 1.5, 0.25)

    yearly: Dict[str, Dict[str, float]] = {yn: {} for yn, _, _ in YEAR_WINDOWS}
    for yn, ysd, yed in YEAR_WINDOWS:
        ry = _run_all(ysd, yed, 1.5, 0.25)
        for code, _ in meta_labels:
            yearly[yn][code] = _equity_metrics(ry[code][0])["cum_ret_pct"]

    rows: List[dict] = []
    for code, label in meta_labels:
        eq_b, n_tr, wr, exp = res_base[code]
        mb = _equity_metrics(eq_b)
        m15 = _equity_metrics(res_c15[code][0])
        ma = _equity_metrics(res_adv[code][0])
        y_vals = [yearly[yn][code] for yn, _, _ in YEAR_WINDOWS]
        rows.append({
            "market": market,
            "code": code,
            "label": label,
            "n_trades": n_tr,
            "win_rate_pct": wr,
            "exposure_pct": exp,
            "base_ret_pct": mb["cum_ret_pct"],
            "base_cagr_pct": mb["cagr_pct"],
            "base_sharpe": mb["sharpe"],
            "base_mdd_pct": mb["mdd_pct"],
            "base_calmar": mb["calmar"],
            "cost15_ret_pct": m15["cum_ret_pct"],
            "adv15_ret_pct": ma["cum_ret_pct"],
            "adv15_cagr_pct": ma["cagr_pct"],
            "adv15_sharpe": ma["sharpe"],
            "adv15_mdd_pct": ma["mdd_pct"],
            "adv15_calmar": ma["calmar"],
            "pos_years": sum(1 for v in y_vals if v > 0.0),
            "worst_year_adv15": round(min(y_vals), 2),
        })

    return {"market": market, "rows": rows, "yearly_adv15": yearly}


def _write_report(kr: dict, us: dict) -> None:
    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)

    (OUT_STUDY_DIR / "conservative_results.json").write_text(
        json.dumps({"KR": kr, "US": us}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    all_rows = kr["rows"] + us["rows"]
    with (OUT_REPORT_DIR / "conservative_summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)

    lines = [
        "# 보수적 진입 전략 6종 4.5년 무누수 백테스트 비교 보고서 (2026-12-21 · PAPER 전용)",
        "",
        "> **검증 기준:** `2022-07-01 ~ 2026-12-18` (4.5년), 무누수(Zero Look-Ahead), 기본 `1.0x` · 비용 `1.5x` · 불리체결+비용 `1.5x(Adverse 1.5x)` 동시 비교. 과거 백테스트는 미래 수익을 보장하지 않으며 실주문은 잠겨 있습니다.",
        "",
    ]
    for title, data in [("🇰🇷 한국장 (대형우량주 158)", kr), ("🇺🇸 미국장 (확장 주도주 284)", us)]:
        lines.append(f"## {title}")
        lines.append("| 코드 | 전략 구성 | 거래수 | 승률 | 노출률 | 기본 1.0x | **불리체결 1.5x** | 불리 샤프 | **불리 MDD** | 불리 칼마 | 최악연도 |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for r in data["rows"]:
            lines.append(
                f"| `{r['code']}` | {r['label']} | {r['n_trades']} | {r['win_rate_pct']:.1f}% | {r['exposure_pct']:.1f}% | "
                f"**{r['base_ret_pct']:+.1f}%** | **{r['adv15_ret_pct']:+.1f}%** | {r['adv15_sharpe']:.2f} | "
                f"`{r['adv15_mdd_pct']:+.1f}%` | {r['adv15_calmar']:.2f} | {r['worst_year_adv15']:+.1f}% |"
            )
        lines.append("")
        codes = [r["code"] for r in data["rows"]]
        lines.append(f"### {data['market']} 연도별 수익률 — 불리체결 1.5x 기준 (%)")
        lines.append("| 연도 | " + " | ".join(f"`{c}`" for c in codes) + " |")
        lines.append("|---|" + "|".join("---:" for _ in codes) + "|")
        for yn, _, _ in YEAR_WINDOWS:
            vals = [f"{data['yearly_adv15'][yn][c]:+.1f}%" for c in codes]
            lines.append(f"| {yn} | " + " | ".join(vals) + " |")
        lines.append("")

    (OUT_REPORT_DIR / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    macro_raw = load_macro_with_oil()
    kr = _evaluate_market("KR", macro_raw)
    us = _evaluate_market("US", macro_raw)
    _write_report(kr, us)

    for m, d in [("KR", kr), ("US", us)]:
        print(f"\n=== {m} Conservative Entry 4.5y Results ===")
        for r in d["rows"]:
            print(
                f"  {r['code']:20s} | N={r['n_trades']:3d} | Win={r['win_rate_pct']:4.1f}% | Exp={r['exposure_pct']:4.1f}% | "
                f"base={r['base_ret_pct']:+6.1f}% (MDD={r['base_mdd_pct']:+5.1f}%) | "
                f"adv15={r['adv15_ret_pct']:+6.1f}% (Sh={r['adv15_sharpe']:.2f}, MDD={r['adv15_mdd_pct']:+5.1f}%, Cal={r['adv15_calmar']:.2f}, Worst={r['worst_year_adv15']:+5.1f}%)"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
