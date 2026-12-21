"""KR Universe Pool (Large158 vs Base108 vs KOSPI-only) & Channel-Low Bonus 4.5y Backtest Study.

Compares 6 strictly causal KR variants over 4.5 years (2022-07-01 ~ 2026-12-18)
under Base 1.0x, Cost 1.5x, and Adverse-Fill 1.5x (close + 0.25*(high-close) + 1.5x cost):

  - P1_LARGE158_CUR      : Current #1 M1 (Large 158 by 20d turnover, KOSDAQ included)
  - P2_BASE108_ONLY      : Traditional Core Blue-Chips (`in_base108=True` only)
  - P3_KOSPI_LARGE158    : Large 158 filtered to KOSPI only (excludes KOSDAQ)
  - P4_LARGE158_CH_BONUS : Large 158 + causal ascending-channel low bonus
  - P5_BASE108_CH_BONUS  : Core 108 + causal ascending-channel low bonus
  - P6_BASE108_M2_CONSERV: Core 108 + Conservative M2 (OH<70, 4-tier macro, gap<=3%/chase<=4%)

Also evaluates the exact Top-Pick ranker (used for Telegram Top 1~5) over 4.5y AND prints
each variant's live Top 5 picks on the latest confirmed KR date (2026-12-21).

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

from champion_paper import CHAMP_INCOMING_DIR, _load_theme_lookup  # noqa: E402
from champion_study import POL_CONC_3, build_multi_horizon_ai_ensemble  # noqa: E402
from channel_rotation_study import compute_causal_regression_channel  # noqa: E402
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
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import _rolling_mean, build_features  # noqa: E402
from final_model_tournament import _equity_metrics  # noqa: E402
from paper_swing import _load_incoming_updates, append_daily_bars_to_panel  # noqa: E402
from regime_switch_study import classify_stable_regime_v2  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS  # noqa: E402

OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261221-kr-pool-channel-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-21-kr-pool-channel-study"


def _compute_channel_low_bonus(close: np.ndarray, ch60: Dict[str, np.ndarray], ma120: np.ndarray) -> np.ndarray:
    """Strictly causal bonus in [0.0, 0.25] for stocks near the lower band of an ascending 60d channel."""
    z = ch60["z"]
    slope = ch60["slope"]
    width = ch60["width"]
    valid_up = (
        np.isfinite(z)
        & np.isfinite(slope) & (slope > 0.0005)
        & np.isfinite(width) & (width >= 0.08)
        & np.isfinite(ma120) & (close >= ma120 * 0.96)
    )
    # z <= -1.0 -> full +0.25 bonus; z in (-1.0, 0.0) -> linear taper 0.25 -> 0.0; z >= 0 -> 0.0
    raw_b = np.clip((-z) / 1.0, 0.0, 1.0) * 0.25
    return np.where(valid_up, raw_b, 0.0)


def main() -> int:
    print("[KR] Loading 4.5y panel + latest confirmed incoming bars...")
    panel_base, sym_meta = load_expanded_kr_panel()
    inc_days = _load_incoming_updates("KR", panel_base.dates[-1], CHAMP_INCOMING_DIR)
    panel_latest = append_daily_bars_to_panel(panel_base, inc_days) if inc_days else panel_base

    # 4.5y backtest strictly on panel_base (2022-07-01 ~ 2026-12-18) for exact apples-to-apples match
    panel = panel_base
    features, aux = build_features(panel)
    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, features, mode="excess")
    _, base_size_v2, _ = classify_stable_regime_v2(panel, aux)

    macro_raw = load_macro_with_oil()
    macro_score = compute_macro_risk_index(panel, macro_raw)["macro_risk_score"]
    oh_score = compute_stock_overheat_score(panel, aux)["overheat_score"]

    fp = build_causal_fundamental_panel(panel, load_fundamentals("KR"))
    has_f = fp["has_fund"] > 0.5
    prof_mask = (~has_f) | (fp["op_profitable"] >= 0.5)

    v2_rule, _ = build_bot5_v2_scores(panel, features, aux, ens_pred)
    sc_base = np.where(np.isfinite(v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * v2_rule, np.nan)
    sc_fund = np.where(prof_mask, sc_base, np.nan)

    ch60 = compute_causal_regression_channel(panel.close, window=60, k_up=1.35, k_dn=1.15)
    ma120 = _rolling_mean(panel.close, 120)
    ch_bonus = _compute_channel_low_bonus(panel.close, ch60, ma120)
    sc_fund_ch = np.where(np.isfinite(sc_fund), sc_fund + ch_bonus, np.nan)

    # Also build Top-Pick composite selector (identical formula to ai_ops._build_top_picks) for direct 4.5y evaluation!
    ai_r_safe = np.where(np.isfinite(ens_rank), ens_rank, 0.5)
    rs_r_safe = np.where(np.isfinite(aux["rs_60d_rank"]), aux["rs_60d_rank"], 0.5)
    oh_safe = np.where(np.isfinite(oh_score), oh_score, 50.0)
    up_ok = prof_mask & (oh_safe < 70.0) & np.isfinite(ma120) & (panel.close >= ma120 * 0.98)
    tp_base = np.where(up_ok, 0.40 * ai_r_safe + 0.35 * rs_r_safe + 0.25 * (1.0 - oh_safe / 100.0), np.nan)
    tp_ch = np.where(up_ok, tp_base + ch_bonus, np.nan)

    mask_158 = np.array([sym_meta.get(s, {}).get("tier") == "대형우량주" for s in panel.symbols], dtype=bool)
    mask_108 = np.array([bool(sym_meta.get(s, {}).get("in_base108")) for s in panel.symbols], dtype=bool)
    mask_kospi158 = np.array(
        [(sym_meta.get(s, {}).get("tier") == "대형우량주") and (sym_meta.get(s, {}).get("exchange") == "KOSPI") for s in panel.symbols],
        dtype=bool,
    )
    print(f"Universe counts: Large158={int(mask_158.sum())}, KOSPI_Large={int(mask_kospi158.sum())}, CoreBase108={int(mask_108.sum())}")

    sz_bal75 = macro_risk_to_size_mult(macro_score, base_size_v2, block_threshold=75.0, caution_threshold=45.0)
    sz_tier65 = macro_risk_to_tiered_size_mult(macro_score, base_size_v2, caution_lo=40.0, caution_hi=55.0, block_threshold=65.0)

    # Part A: #1 Close-Bet Strategy (M1/M2) across pools & channel bonus
    # Part B: Direct Top-Pick Selector (if traded directly as close-bet Top 3) across pools & channel bonus
    specs: List[Tuple[str, str, str, np.ndarray, np.ndarray, np.ndarray, float, float, float]] = [
        ("P1_LARGE158_CUR", "M1 전략", f"현재 기준: 거래대금 상위 {int(mask_158.sum())} (코스닥 포함)", sc_fund, mask_158, sz_bal75, 75.0, 0.04, 0.05),
        ("P2_BASE108_ONLY", "M1 전략", f"정통 핵심 대형주 {int(mask_108.sum())} 전용 (in_base108)", sc_fund, mask_108, sz_bal75, 75.0, 0.04, 0.05),
        ("P3_KOSPI_LARGE158", "M1 전략", f"코스피 대형주 {int(mask_kospi158.sum())} (코스닥만 제외)", sc_fund, mask_kospi158, sz_bal75, 75.0, 0.04, 0.05),
        ("P4_LARGE158_CH_BONUS", "M1 전략", f"거래대금 {int(mask_158.sum())} + 상승채널 저점 가산(+0.25)", sc_fund_ch, mask_158, sz_bal75, 75.0, 0.04, 0.05),
        ("P5_BASE108_CH_BONUS", "M1 전략", f"정통 대형주 {int(mask_108.sum())} + 상승채널 저점 가산(+0.25)", sc_fund_ch, mask_108, sz_bal75, 75.0, 0.04, 0.05),
        ("P6_BASE108_M2_CONSERV", "M2 보수", f"정통 대형주 {int(mask_108.sum())} + 보수 M2(과열<70·거시4단계)", sc_fund, mask_108, sz_tier65, 70.0, 0.03, 0.04),
        ("T1_TOPPICK_158_CUR", "최선호주 랭커", f"최선호주 랭커: 거래대금 {int(mask_158.sum())} (현재)", tp_base, mask_158, sz_bal75, 70.0, 0.04, 0.05),
        ("T2_TOPPICK_108_ONLY", "최선호주 랭커", f"최선호주 랭커: 정통 대형주 {int(mask_108.sum())} 전용", tp_base, mask_108, sz_bal75, 70.0, 0.04, 0.05),
        ("T3_TOPPICK_158_CH", "최선호주 랭커", f"최선호주 랭커: 거래대금 {int(mask_158.sum())} + 채널저점 가산", tp_ch, mask_158, sz_bal75, 70.0, 0.04, 0.05),
        ("T4_TOPPICK_108_CH", "최선호주 랭커", f"최선호주 랭커: 정통 대형주 {int(mask_108.sum())} + 채널저점 가산", tp_ch, mask_108, sz_bal75, 70.0, 0.04, 0.05),
    ]

    sd45, ed45 = PERIODS[0][1], PERIODS[0][2]
    rows: List[dict] = []
    yearly: Dict[str, Dict[str, float]] = {yn: {} for yn, _, _ in YEAR_WINDOWS}

    for code, group, label, sc_mat, amask, sz_arr, oh_th, mgap, mchase in specs:
        rb = run_close_bet_backtest(
            panel, sc_mat, aux["ma20"], POL_CONC_3, sd45, ed45, code,
            cost_mult=1.0, allowed_symbols=amask, size_mult_by_day=sz_arr,
            overheat_score=oh_score, overheat_block_threshold=oh_th,
            max_open_gap_pct=mgap, max_close_chase_pct=mchase, adverse_fill_frac=0.0,
        )
        r15 = run_close_bet_backtest(
            panel, sc_mat, aux["ma20"], POL_CONC_3, sd45, ed45, code,
            cost_mult=1.5, allowed_symbols=amask, size_mult_by_day=sz_arr,
            overheat_score=oh_score, overheat_block_threshold=oh_th,
            max_open_gap_pct=mgap, max_close_chase_pct=mchase, adverse_fill_frac=0.0,
        )
        ra = run_close_bet_backtest(
            panel, sc_mat, aux["ma20"], POL_CONC_3, sd45, ed45, code,
            cost_mult=1.5, allowed_symbols=amask, size_mult_by_day=sz_arr,
            overheat_score=oh_score, overheat_block_threshold=oh_th,
            max_open_gap_pct=mgap, max_close_chase_pct=mchase, adverse_fill_frac=0.25,
        )
        mb = _equity_metrics(rb.equity)
        m15 = _equity_metrics(r15.equity)
        ma = _equity_metrics(ra.equity)

        y_vals = []
        for yn, ysd, yed in YEAR_WINDOWS:
            ry = run_close_bet_backtest(
                panel, sc_mat, aux["ma20"], POL_CONC_3, ysd, yed, code,
                cost_mult=1.5, allowed_symbols=amask, size_mult_by_day=sz_arr,
                overheat_score=oh_score, overheat_block_threshold=oh_th,
                max_open_gap_pct=mgap, max_close_chase_pct=mchase, adverse_fill_frac=0.25,
            )
            yv = _equity_metrics(ry.equity)["cum_ret_pct"]
            yearly[yn][code] = yv
            y_vals.append(yv)

        rows.append({
            "code": code,
            "group": group,
            "label": label,
            "n_trades": int(rb.metrics["n_trades"]),
            "win_rate_pct": round(rb.metrics["win_rate_pct"], 1),
            "exposure_pct": round(rb.metrics["exposure_pct"], 1),
            "base_ret_pct": mb["cum_ret_pct"],
            "base_sharpe": mb["sharpe"],
            "base_mdd_pct": mb["mdd_pct"],
            "cost15_ret_pct": m15["cum_ret_pct"],
            "adv15_ret_pct": ma["cum_ret_pct"],
            "adv15_sharpe": ma["sharpe"],
            "adv15_mdd_pct": ma["mdd_pct"],
            "adv15_calmar": ma["calmar"],
            "pos_years": sum(1 for v in y_vals if v > 0.0),
            "worst_year_adv15": round(min(y_vals), 2),
        })

    # Compute today's (2026-12-21) Top 5 picks for each of the 4 Top-Pick ranker modes
    _, aux_l = build_features(panel_latest)
    oh_l = compute_stock_overheat_score(panel_latest, aux_l)["overheat_score"][-1]
    ch_l = compute_causal_regression_channel(panel_latest.close, window=60, k_up=1.35, k_dn=1.15)
    ma120_l = _rolling_mean(panel_latest.close, 120)
    ch_b_l = _compute_channel_low_bonus(panel_latest.close, ch_l, ma120_l)[-1]
    fp_l = build_causal_fundamental_panel(panel_latest, load_fundamentals("KR"))
    prof_l = (fp_l["has_fund"][-1] <= 0.5) | (fp_l["op_profitable"][-1] >= 0.5)
    rs_l = np.where(np.isfinite(aux_l["rs_60d_rank"][-1]), aux_l["rs_60d_rank"][-1], 0.5)
    oh_l_safe = np.where(np.isfinite(oh_l), oh_l, 50.0)
    theme_map = _load_theme_lookup("KR", sym_meta)
    last_i = panel_latest.n_days - 1

    def _today_top5(amask: np.ndarray, add_ch: bool) -> List[dict]:
        cands = []
        for j in range(panel_latest.n_symbols):
            if not amask[j] or not prof_l[j] or oh_l_safe[j] >= 70.0:
                continue
            lc = float(panel_latest.close[last_i, j])
            m120_v = float(ma120_l[last_i, j]) if np.isfinite(ma120_l[last_i, j]) else lc
            if not (np.isfinite(lc) and lc > 0 and lc >= m120_v * 0.98):
                continue
            sc = 0.40 * 0.50 + 0.35 * float(rs_l[j]) + 0.25 * (1.0 - float(oh_l_safe[j]) / 100.0)
            if add_ch:
                sc += float(ch_b_l[j])
            sym = panel_latest.symbols[j]
            cands.append({
                "symbol": sym,
                "name": sym_meta.get(sym, {}).get("name", sym),
                "exchange": sym_meta.get(sym, {}).get("exchange", ""),
                "in_base108": bool(sym_meta.get(sym, {}).get("in_base108")),
                "theme": theme_map.get(sym, "기타"),
                "rs_pct": round(float(rs_l[j]) * 100.0, 1),
                "oh": round(float(oh_l_safe[j]), 1),
                "ch_z": round(float(ch_l["z"][last_i, j]), 2) if np.isfinite(ch_l["z"][last_i, j]) else None,
                "score": round(sc, 4),
            })
        cands.sort(key=lambda x: (-x["score"], x["symbol"]))
        return cands[:5]

    today_top5 = {
        "T1_TOPPICK_158_CUR": _today_top5(mask_158, False),
        "T2_TOPPICK_108_ONLY": _today_top5(mask_108, False),
        "T3_TOPPICK_158_CH": _today_top5(mask_158, True),
        "T4_TOPPICK_108_CH": _today_top5(mask_108, True),
    }

    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_STUDY_DIR / "results.json").write_text(
        json.dumps({"as_of_latest": panel_latest.dates[-1], "rows": rows, "yearly_adv15": yearly, "today_top5": today_top5}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    with (OUT_REPORT_DIR / "pool_channel_summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    lines = [
        "# 한국 정통 대형주(108) vs 거래대금 상위(158) · 상승채널 저점 가산점 4.5년 백테스트 비교 (2026-12-21 · PAPER 전용)",
        "",
        "> **검증 기준:** `2022-07-01 ~ 2026-12-18` (4.5년), 무누수(Zero Look-Ahead), 기본 `1.0x` · 비용 `1.5x` · 불리체결 `1.5x(Adverse 1.5x)` 동시 비교. 과거 백테스트는 미래 수익을 보장하지 않으며 실주문은 잠겨 있습니다.",
        "",
        "## 1. 4.5년 백테스트 비교 (M1/M2 전략 & 최선호주 랭커 직접 매매)",
        "| 코드 | 구분 | 구성 | 거래수 | 승률 | 노출률 | 기본 1.0x | **불리체결 1.5x** | 불리 샤프 | **불리 MDD** | 불리 칼마 | 최악연도 |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        lines.append(
            f"| `{r['code']}` | {r['group']} | {r['label']} | {r['n_trades']} | {r['win_rate_pct']:.1f}% | {r['exposure_pct']:.1f}% | "
            f"**{r['base_ret_pct']:+.1f}%** | **{r['adv15_ret_pct']:+.1f}%** | {r['adv15_sharpe']:.2f} | "
            f"`{r['adv15_mdd_pct']:+.1f}%` | {r['adv15_calmar']:.2f} | {r['worst_year_adv15']:+.1f}% |"
        )
    lines.append("")
    codes = [r["code"] for r in rows]
    lines.append("## 2. 연도별 수익률 — 불리체결 1.5x 기준 (%)")
    lines.append("| 연도 | " + " | ".join(f"`{c}`" for c in codes) + " |")
    lines.append("|---|" + "|".join("---:" for _ in codes) + "|")
    for yn, _, _ in YEAR_WINDOWS:
        lines.append(f"| {yn} | " + " | ".join(f"{yearly[yn][c]:+.1f}%" for c in codes) + " |")
    lines.append("")
    lines.append(f"## 3. 기준일(`{panel_latest.dates[-1]}`) 방식별 최선호주 TOP 5 비교")
    for k, lst in today_top5.items():
        s = ", ".join(f"{i+1}위 {x['name']}({x['symbol']}, RS {x['rs_pct']}%, 과열 {x['oh']}, z={x['ch_z']})" for i, x in enumerate(lst))
        lines.append(f"- **`{k}`:** {s}")
    (OUT_REPORT_DIR / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n=== KR Pool & Channel-Low Bonus 4.5y Results ===")
    for r in rows:
        print(
            f"  {r['code']:22s} | N={r['n_trades']:3d} | Win={r['win_rate_pct']:4.1f}% | "
            f"base={r['base_ret_pct']:+6.1f}% (MDD={r['base_mdd_pct']:+5.1f}%) | "
            f"adv15={r['adv15_ret_pct']:+6.1f}% (Sh={r['adv15_sharpe']:.2f}, MDD={r['adv15_mdd_pct']:+5.1f}%, Cal={r['adv15_calmar']:.2f}, Worst={r['worst_year_adv15']:+5.1f}%)"
        )
    print(f"\n=== Latest ({panel_latest.dates[-1]}) Top 5 by Mode ===")
    for k, lst in today_top5.items():
        print(f"  {k:20s}: " + " | ".join(f"{i+1}.{x['name']}({x['exchange']}, RS{x['rs_pct']}%, oh{x['oh']}, z={x['ch_z']})" for i, x in enumerate(lst)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
