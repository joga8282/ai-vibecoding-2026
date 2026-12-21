"""Safe & Bottom Zone-Only Entry Backtest Study (0~100 Overheat & Macro Risk Cutoff Ablation).

Tests the exact user hypothesis on our #1 winning architecture (`M1_CLOSEBET_FUND` + `S4` Dual)
across KR (158 대형우량주) and US (284 확장 주도주) over 4.5 years (`2022-07-01 ~ 2026-12-18`),
strictly causal, under Base 1.0x, Cost 1.5x, and Adverse-Fill 1.5x:

  - Z0_ALL_0_100        : No overheat block (allows overheated >= 70)
  - Z1_LT75_M1          : Blocks overheat >= 75 (Final #1 baseline)
  - Z2_LT70             : Blocks overheat >= 70 (strict overheat watch)
  - Z3_SAFE_BTM_LT50    : ONLY Safe (30~49) & Bottom (0~29) zones (`overheat < 50`)
  - Z4_SAFE_BTM_LT55    : Slightly relaxed Safe & Bottom (`overheat < 55`)
  - Z5_DEEP_BTM_LT35    : ONLY Deep Bottom (`overheat < 35`)
  - Z6_MACRO40_STOCK50  : BOTH Macro Safe (`<40`) AND Stock Safe/Bottom (`<50`)
  - Z7_DUAL_SAFE_LT50   : 50% M1(`overheat < 50`) + 50% Bottom-Squeeze S4(`overheat < 50`)

Safety:
  - Offline research / PAPER ONLY. Zero edits to `champion-paper/`, `ai-ops/`, `app/`, `data/`, `.env`.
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

from bottom_squeeze_study import POL_BOTTOM_TIGHT, build_bottom_squeeze_pocket_pivot_scores  # noqa: E402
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
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _rolling_mean, build_features  # noqa: E402
from final_model_tournament import _blend_equities, _equity_metrics  # noqa: E402
from regime_switch_study import classify_stable_regime_v2  # noqa: E402
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard  # noqa: E402
from theme_study import compute_theme_signals, load_themes  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS  # noqa: E402

OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261221-zone-cutoff-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-21-safe-bottom-zone-study"


def _evaluate_market(market: str, macro_raw: Dict[str, Dict[str, float]]) -> dict:
    print(f"\n[{market}] Running Safe & Bottom Zone-Only Cutoff Backtest (4.5y)...")
    panel, sym_meta = load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()
    features, aux = build_features(panel)
    target_mode = "excess" if market == "KR" else "raw"
    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, features, mode=target_mode)
    _, base_size_v2, _ = classify_stable_regime_v2(panel, aux)

    macro_score = compute_macro_risk_index(panel, macro_raw)["macro_risk_score"]
    oh_score = compute_stock_overheat_score(panel, aux)["overheat_score"]

    fp = build_causal_fundamental_panel(panel, load_fundamentals(market))
    has_f = fp["has_fund"] > 0.5
    prof_mask = (~has_f) | (fp["op_profitable"] >= 0.5)

    th_scores, _ = compute_theme_signals(panel, features, aux, ens_pred, load_themes(market))
    th2_mat = th_scores["TH2_주도테마_바닥후발주"]
    sqz = build_bottom_squeeze_pocket_pivot_scores(
        panel, features, aux,
        ens_pred=ens_pred, ens_rank=ens_rank,
        profitable_mask=prof_mask, theme_th2_scores=th2_mat,
    )

    if market == "KR":
        v2_rule, _ = build_bot5_v2_scores(panel, features, aux, ens_pred)
        sc_raw = np.where(np.isfinite(v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * v2_rule, np.nan)
        allow_mask = np.array([sym_meta.get(s, {}).get("tier") == "대형우량주" for s in panel.symbols], dtype=bool)
    else:
        rs_b = score_rule_momentum(panel, aux, use_regime=False)
        abs_g = build_absolute_momentum_guard(panel, features, aux)
        ma240 = _rolling_mean(panel.close, 240)
        above_240 = (~np.isfinite(ma240)) | (panel.close >= ma240)
        sc_raw = np.where(
            above_240 & np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70),
            0.55 * ens_rank + 0.45 * aux["rs_60d_rank"],
            np.nan,
        )
        allow_mask = np.ones(panel.n_symbols, dtype=bool)
    sc_fund = np.where(prof_mask, sc_raw, np.nan)

    sz_bal75 = macro_risk_to_size_mult(macro_score, base_size_v2, block_threshold=75.0, caution_threshold=45.0)
    sz_safe40_only = macro_risk_to_size_mult(macro_score, base_size_v2, block_threshold=40.0, caution_threshold=40.0)

    specs: List[Tuple[str, str, Optional[float], np.ndarray, str]] = [
        ("Z0_ALL_0_100", "필터 없음 (과열권 포함 0~100 전체)", None, sz_bal75, "trend"),
        ("Z1_LT75_M1", "기존 #1 기준: 과열 제외 (<75점)", 75.0, sz_bal75, "trend"),
        ("Z2_LT70", "엄격 과열 차단 (<70점: 안정+주의권)", 70.0, sz_bal75, "trend"),
        ("Z4_SAFE_BTM_LT55", "안정·바닥권 확장 (<55점)", 55.0, sz_bal75, "trend"),
        ("Z3_SAFE_BTM_LT50", "★ 안정권+바닥권 전용 (<50점)", 50.0, sz_bal75, "trend"),
        ("Z5_DEEP_BTM_LT35", "극바닥권 전용 (<35점)", 35.0, sz_bal75, "trend"),
        ("Z6_MACRO40_STOCK50", "이중 안정권 (거시<40 + 종목<50)", 50.0, sz_safe40_only, "trend"),
        ("Z7_DUAL_SAFE_LT50", "안정·바닥 이중엔진 (추세<50 50% + 바닥S4<50 50%)", 50.0, sz_bal75, "dual"),
    ]

    def _run_one(sd: str, ed: str, oh_th: Optional[float], sz_arr: np.ndarray, kind: str, cost_mult: float, adv_frac: float):
        r_tr = run_close_bet_backtest(
            panel, sc_fund, aux["ma20"], POL_CONC_3, sd, ed, "tr",
            cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_arr,
            overheat_score=oh_score if oh_th is not None else None,
            overheat_block_threshold=oh_th,
            max_open_gap_pct=0.04, max_close_chase_pct=0.05, adverse_fill_frac=adv_frac,
        )
        if kind == "trend":
            return r_tr.equity, int(r_tr.metrics["n_trades"]), round(r_tr.metrics["win_rate_pct"], 1), round(r_tr.metrics["exposure_pct"], 1)
        r_bt = run_close_bet_backtest(
            panel, sqz["S4_TH2_SQZ_COMBO"], aux["ma20"], POL_BOTTOM_TIGHT, sd, ed, "bt",
            cost_mult=cost_mult, allowed_symbols=allow_mask, size_mult_by_day=sz_arr,
            overheat_score=oh_score, overheat_block_threshold=oh_th,
            max_open_gap_pct=0.04, max_close_chase_pct=0.05, adverse_fill_frac=adv_frac,
        )
        eq_d = _blend_equities([(0.50, r_tr.equity), (0.50, r_bt.equity)], market, cost_mult=cost_mult)
        n_tr = int(r_tr.metrics["n_trades"]) + int(r_bt.metrics["n_trades"])
        wr = round(
            (r_tr.metrics["win_rate_pct"] * r_tr.metrics["n_trades"] + r_bt.metrics["win_rate_pct"] * r_bt.metrics["n_trades"])
            / max(n_tr, 1),
            1,
        )
        exp = round(0.5 * (r_tr.metrics["exposure_pct"] + r_bt.metrics["exposure_pct"]), 1)
        return eq_d, n_tr, wr, exp

    sd45, ed45 = PERIODS[0][1], PERIODS[0][2]
    rows: List[dict] = []
    yearly: Dict[str, Dict[str, float]] = {y[0]: {} for y in YEAR_WINDOWS}

    for code, label, oh_th, sz_arr, kind in specs:
        eq_b, n_tr, wr, exp = _run_one(sd45, ed45, oh_th, sz_arr, kind, 1.0, 0.0)
        eq_15, _, _, _ = _run_one(sd45, ed45, oh_th, sz_arr, kind, 1.5, 0.0)
        eq_adv, _, _, _ = _run_one(sd45, ed45, oh_th, sz_arr, kind, 1.5, 0.25)
        mb = _equity_metrics(eq_b)
        m15 = _equity_metrics(eq_15)
        ma = _equity_metrics(eq_adv)

        for yn, ysd, yed in YEAR_WINDOWS:
            ey, _, _, _ = _run_one(ysd, yed, oh_th, sz_arr, kind, 1.5, 0.25)
            yearly[yn][code] = _equity_metrics(ey)["cum_ret_pct"]

        rows.append({
            "market": market,
            "code": code,
            "label": label,
            "base_ret_pct": mb["cum_ret_pct"],
            "base_cagr_pct": mb["cagr_pct"],
            "base_sharpe": mb["sharpe"],
            "base_mdd_pct": mb["mdd_pct"],
            "base_calmar": mb["calmar"],
            "n_trades": n_tr,
            "win_rate_pct": wr,
            "exposure_pct": exp,
            "cost15_ret_pct": m15["cum_ret_pct"],
            "adv15_ret_pct": ma["cum_ret_pct"],
            "adv15_sharpe": ma["sharpe"],
            "adv15_mdd_pct": ma["mdd_pct"],
            "adv15_calmar": ma["calmar"],
            "worst_year_adv15": min(yearly[yn][code] for yn in yearly),
        })

    return {"market": market, "rows": rows, "yearly": yearly}


def _render_report(results: Dict[str, dict]) -> str:
    lines = [
        "# 과열권 제외 · 안정권·바닥권 전용 진입 백테스트 비교 보고서 (2026-12-21 · PAPER 전용)",
        "",
        "> **검증 기준:** `2022-07-01 ~ 2026-12-18` (4.5년), 무누수(Zero Look-Ahead), 흑자 재무 필터(`M1_CLOSEBET_FUND` 기반), 기본 `1.0x` · 비용 `1.5x` · 불리체결+비용 `1.5x(Adverse 1.5x)` 동시 비교. 미래 수익을 보장하지 않으며 실주문은 잠겨 있습니다.",
        "",
    ]
    for mkt, hdr in (("KR", "🇰🇷 한국장 (대형우량주 158)"), ("US", "🇺🇸 미국장 (확장 주도주 284)")):
        lines.extend([
            f"## {hdr}",
            "| 코드 | 진입 허용 구간 | 거래수 | 승률 | 노출률 | 기본 1.0x | 기본 샤프 | 기본 MDD | **불리체결 1.5x** | 불리 샤프 | **불리 MDD** | 불리 칼마 | 최악연도 |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for r in results[mkt]["rows"]:
            lines.append(
                f"| `{r['code']}` | {r['label']} | {r['n_trades']} | {r['win_rate_pct']:.1f}% | {r['exposure_pct']:.1f}% | "
                f"**{r['base_ret_pct']:+.1f}%** | {r['base_sharpe']:.2f} | `{r['base_mdd_pct']:.1f}%` | "
                f"**{r['adv15_ret_pct']:+.1f}%** | {r['adv15_sharpe']:.2f} | `{r['adv15_mdd_pct']:.1f}%` | "
                f"{r['adv15_calmar']:.2f} | {r['worst_year_adv15']:+.1f}% |"
            )
        lines.append("")
        codes = [r["code"] for r in results[mkt]["rows"]]
        lines.append(f"### {mkt} 연도별 수익률 — 불리체결 1.5x 기준 (%)")
        lines.append("| 연도 | " + " | ".join(f"`{c}`" for c in codes) + " |")
        lines.append("|---|" + "|".join("---:" for _ in codes) + "|")
        for yn, ym in results[mkt]["yearly"].items():
            lines.append("| " + yn + " | " + " | ".join(f"{ym[c]:+.1f}%" for c in codes) + " |")
        lines.append("")
    return "\n".join(lines) + "\n"


def main() -> None:
    macro_raw = load_macro_with_oil()
    results = {
        "KR": _evaluate_market("KR", macro_raw),
        "US": _evaluate_market("US", macro_raw),
    }
    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_STUDY_DIR / "zone_results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT_REPORT_DIR / "report.md").write_text(_render_report(results), encoding="utf-8")
    all_rows = results["KR"]["rows"] + results["US"]["rows"]
    with (OUT_REPORT_DIR / "zone_summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)

    for mkt in ("KR", "US"):
        print(f"\n=== {mkt} Safe & Bottom Zone-Only Cutoff Results (4.5y) ===")
        for r in results[mkt]["rows"]:
            print(
                f"  {r['code']:20s} | N={r['n_trades']:3d} | Win={r['win_rate_pct']:4.1f}% | Exp={r['exposure_pct']:4.1f}% | "
                f"base={r['base_ret_pct']:+6.1f}% (Sh={r['base_sharpe']:4.2f}, MDD={r['base_mdd_pct']:5.1f}%) | "
                f"adv15={r['adv15_ret_pct']:+6.1f}% (Sh={r['adv15_sharpe']:4.2f}, MDD={r['adv15_mdd_pct']:5.1f}%, Cal={r['adv15_calmar']:4.2f})"
            )


if __name__ == "__main__":
    main()
