"""KR Universe Expansion Backtest: Large(158) vs Large+Mid(309) vs Mid-Only(151) vs All(543).

Tests our formalized Close-Bet + 0~100 Risk/Overheat + Bottom Squeeze/Pocket-Pivot/TH2 Dual Engine
strictly causally across 4 KR market-cap/liquidity tiers over 4.5 years (`2022-07-01 ~ 2026-12-18`),
including year-by-year breakdown and 1.5x transaction-cost stress (critical for mid-cap slippage).

Safety:
  - Strictly offline research / PAPER ONLY. Zero edits to `champion-paper/`, `ai-ops/`, `app/`, `data/`, `.env`.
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

from ab_compare import combine_core_satellite  # noqa: E402
from bottom_squeeze_study import POL_BOTTOM_TIGHT, build_bottom_squeeze_pocket_pivot_scores  # noqa: E402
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
from engine import BacktestResult, run_backtest  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import build_features  # noqa: E402
from regime import classify_four_state_regime  # noqa: E402
from regime_switch_study import classify_stable_regime_v2  # noqa: E402
from theme_study import compute_theme_signals, load_themes  # noqa: E402
from verify_paper_settings import YEAR_WINDOWS  # noqa: E402

OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261221-kr-midcap-dual-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-21-kr-midcap-dual"


def _pack(univ: str, n_syms: int, period: str, code: str, res: BacktestResult, res15: BacktestResult | None) -> dict:
    m = res.metrics
    return {
        "universe": univ,
        "n_symbols": n_syms,
        "period": period,
        "strategy": code,
        "cum_ret_pct": round(m["cum_ret_pct"], 2),
        "cagr_pct": round(m["cagr_pct"], 2),
        "sharpe": round(m["sharpe"], 2),
        "mdd_pct": round(-m["mdd_pct"], 2),
        "calmar": round(m["cagr_pct"] / max(m["mdd_pct"], 0.1), 2),
        "n_trades": int(m["n_trades"]),
        "win_rate_pct": round(m["win_rate_pct"], 1),
        "profit_factor": round(m["profit_factor"], 2),
        "cost15_ret_pct": round(res15.metrics["cum_ret_pct"], 2) if res15 is not None else None,
        "cost15_sharpe": round(res15.metrics["sharpe"], 2) if res15 is not None else None,
    }


def run_midcap_study(save: bool = True) -> dict:
    print("[KR MIDCAP] Loading 543-stock expanded panel, fundamentals, macro 0-100 & AI ensemble...")
    panel, sym_meta = load_expanded_kr_panel()
    features, aux = build_features(panel)
    ens_pred, ens_rank = build_multi_horizon_ai_ensemble(panel, features, mode="excess")
    _, base_size_v1, _ = classify_four_state_regime(panel, aux)
    _, base_size_v2, _ = classify_stable_regime_v2(panel, aux)

    macro_raw = load_macro_with_oil()
    macro_score = compute_macro_risk_index(panel, macro_raw)["macro_risk_score"]
    oh_score = compute_stock_overheat_score(panel, aux)["overheat_score"]

    fund_raw = load_fundamentals("KR")
    fp = build_causal_fundamental_panel(panel, fund_raw)
    prof_mask = (~np.isfinite(fp["op_profitable"])) | (fp["op_profitable"] >= 0.5)

    # Check fundamental coverage per tier
    tier_fund_cov: Dict[str, str] = {}
    for tname in ("대형우량주", "중형주", "중소형주"):
        t_syms = [s for s in panel.symbols if sym_meta.get(s, {}).get("tier") == tname]
        cov = sum(1 for s in t_syms if s in fund_raw and (fund_raw[s].get("dart_records") or fund_raw[s].get("yahoo_records")))
        tier_fund_cov[tname] = f"{cov}/{len(t_syms)} ({cov/max(len(t_syms),1)*100:.1f}%)"

    th_scores, _ = compute_theme_signals(panel, features, aux, ens_pred, load_themes("KR"))
    th2_mat = th_scores["TH2_주도테마_바닥후발주"]

    sqz = build_bottom_squeeze_pocket_pivot_scores(
        panel, features, aux,
        ens_pred=ens_pred, ens_rank=ens_rank,
        profitable_mask=prof_mask, theme_th2_scores=th2_mat,
    )
    v2_rule, _ = build_bot5_v2_scores(panel, features, aux, ens_pred)
    # Apply profitable guard on trend sleeve too for mid-cap safety test (and compare raw trend vs profitable trend!)
    sc_trend = np.where(np.isfinite(v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * v2_rule, np.nan)
    sc_trend_prof = np.where(prof_mask, sc_trend, np.nan)

    sz_macro_75 = macro_risk_to_size_mult(macro_score, base_size_v2, block_threshold=75.0, caution_threshold=45.0)
    base_v1_shift = np.concatenate([[base_size_v1[0]], base_size_v1[:-1]])

    tiers = [sym_meta.get(s, {}).get("tier") for s in panel.symbols]
    universes: List[Tuple[str, str, np.ndarray]] = [
        ("U1_LARGE_158", "대형우량주 (158종목 · 기준)", np.array([t == "대형우량주" for t in tiers], dtype=bool)),
        ("U2_LARGE_MID_309", "대형+중형주 (309종목 · 확장)", np.array([t in ("대형우량주", "중형주") for t in tiers], dtype=bool)),
        ("U3_MID_ONLY_151", "중형주 단독 (151종목)", np.array([t == "중형주" for t in tiers], dtype=bool)),
        ("U4_ALL_543", "전체 확장 (543종목 · 중소형 포함)", np.ones(panel.n_symbols, dtype=bool)),
    ]

    all_rows: List[dict] = []
    yearly_by_univ: Dict[str, Dict[str, Dict[str, float]]] = {}

    for ucode, ulabel, umask in universes:
        n_syms = int(np.sum(umask))
        print(f"  Evaluating {ucode} ({n_syms} symbols)...")

        def _run_u(sd: str, ed: str, cost_mult: float = 1.0) -> Dict[str, BacktestResult]:
            r_b0 = run_backtest(panel, sc_trend, aux["ma20"], POL_CONC_3, sd, ed, "B0_BASE_OPEN", cost_mult=cost_mult, allowed_symbols=umask, size_mult_by_day=base_v1_shift)
            r_p5 = run_close_bet_backtest(panel, sc_trend_prof, aux["ma20"], POL_CONC_3, sd, ed, "P5_TREND_CLOSEBET_FUND", cost_mult=cost_mult, allowed_symbols=umask, size_mult_by_day=sz_macro_75, overheat_score=oh_score, overheat_block_threshold=75.0, max_open_gap_pct=0.04, max_close_chase_pct=0.05)
            r_s2 = run_close_bet_backtest(panel, sqz["S2_SQZ_PP_FUND"], aux["ma20"], POL_BOTTOM_TIGHT, sd, ed, "S2_SQZ_PP_FUND", cost_mult=cost_mult, allowed_symbols=umask, size_mult_by_day=base_size_v2, overheat_score=None)
            r_s4 = run_close_bet_backtest(panel, sqz["S4_TH2_SQZ_COMBO"], aux["ma20"], POL_BOTTOM_TIGHT, sd, ed, "S4_TH2_SQZ_COMBO", cost_mult=cost_mult, allowed_symbols=umask, size_mult_by_day=sz_macro_75, overheat_score=oh_score, overheat_block_threshold=70.0, max_open_gap_pct=0.04, max_close_chase_pct=0.05)
            r_s5 = combine_core_satellite(r_p5, r_s4, core_weight=0.50, name="S5_DUAL_TREND50_BTM50", cost_mult=cost_mult)
            return {
                "B0_BASE_OPEN": r_b0,
                "P5_TREND_CLOSEBET_FUND": r_p5,
                "S2_SQZ_PP_FUND": r_s2,
                "S4_TH2_SQZ_COMBO": r_s4,
                "S5_DUAL_TREND50_BTM50": r_s5,
            }

        for pname, sd, ed in PERIODS:
            res1 = _run_u(sd, ed, cost_mult=1.0)
            res15 = _run_u(sd, ed, cost_mult=1.5) if pname == "full_4.5y" else {}
            for scode in res1:
                all_rows.append(_pack(ucode, n_syms, pname, scode, res1[scode], res15.get(scode)))

        ymap_u: Dict[str, Dict[str, float]] = {}
        for yname, ysd, yed in YEAR_WINDOWS:
            ry = _run_u(ysd, yed, cost_mult=1.0)
            ymap_u[yname] = {scode: round(ry[scode].metrics["cum_ret_pct"], 2) for scode in ry}
        yearly_by_univ[ucode] = ymap_u

    # 2026-12-18 Large+Mid (309) captured candidates (strictly causal)
    li = panel.n_days - 1
    theme_map = _load_theme_lookup("KR", sym_meta)
    lm_mask = universes[1][2]
    captured_309 = []
    for j in range(panel.n_symbols):
        if not lm_mask[j]:
            continue
        s4_ok = bool(np.isfinite(sqz["S4_TH2_SQZ_COMBO"][li, j]))
        s2_ok = bool(np.isfinite(sqz["S2_SQZ_PP_FUND"][li, j]))
        tr_ok = bool(np.isfinite(sc_trend_prof[li, j]))
        if s4_ok or s2_ok or tr_ok:
            sym = panel.symbols[j]
            captured_309.append({
                "symbol": sym,
                "name": sym_meta.get(sym, {}).get("name", sym),
                "tier": sym_meta.get(sym, {}).get("tier", ""),
                "theme": theme_map.get(sym, "기타"),
                "close": round(float(panel.close[li, j]), 0),
                "pos60_pct": round(float(sqz["pos60"][li, j]) * 100.0, 1) if np.isfinite(sqz["pos60"][li, j]) else None,
                "bbw_pct": round(float(sqz["bbw"][li, j]) * 100.0, 1) if np.isfinite(sqz["bbw"][li, j]) else None,
                "vol_ratio": round(float(aux["vol_ratio_20d"][li, j]), 2) if np.isfinite(aux["vol_ratio_20d"][li, j]) else None,
                "overheat_score": round(float(oh_score[li, j]), 1) if np.isfinite(oh_score[li, j]) else None,
                "trend_ok": tr_ok,
                "s2_sqz_pp": s2_ok,
                "s4_combo": s4_ok,
                "ai_pred_pct": round(float(ens_pred[li, j]) * 100.0, 2) if np.isfinite(ens_pred[li, j]) else None,
            })
    captured_309.sort(key=lambda x: (not x["s4_combo"], not x["trend_ok"], -(x["ai_pred_pct"] or -99.0)))

    payload = {
        "as_of_date": panel.dates[li],
        "tier_fund_cov": tier_fund_cov,
        "rows": all_rows,
        "yearly_by_univ": yearly_by_univ,
        "captured_309": captured_309,
    }
    if save:
        OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
        OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_STUDY_DIR / "study_results.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        (OUT_REPORT_DIR / "report.md").write_text(_render_report(payload), encoding="utf-8")
        if all_rows:
            with (OUT_REPORT_DIR / "backtest_summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
                w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
                w.writeheader()
                w.writerows(all_rows)
    return payload


def _render_report(payload: dict) -> str:
    rows_45 = [r for r in payload["rows"] if r["period"] == "full_4.5y"]
    rows_1y = {(r["universe"], r["strategy"]): r["cum_ret_pct"] for r in payload["rows"] if r["period"] == "recent_1y"}

    lines = [
        "# 한국 중형주 확장(158 → 309 → 543) 이중엔진·바닥선취매 4.5년 무누수 검증 보고서 (2026-12-21)",
        "",
        "> **안전·검증 안내:** 과거 일봉(`2022-07-01 ~ 2026-12-18`, 4.5년) 무누수 PAPER 검증이며 미래 수익을 보장하지 않습니다. 중형주는 대형주보다 호가 공백·슬리피지가 크므로 **비용 1.5x 스트레스 결과**를 반드시 함께 확인하세요.",
        "",
        "## 1. 티어별 OpenDART/Yahoo 재무 커버리지",
    ]
    for k, v in payload["tier_fund_cov"].items():
        lines.append(f"- **{k}:** `{v}`")

    lines.extend([
        "",
        "## 2. 유니버스별 4.5년 핵심 성과 비교표 (`2022-07-01 ~ 2026-12-18`)",
        "| 유니버스 | 전략 | 4.5년 수익률 | CAGR | 샤프 | MDD | 칼마 | 거래수 | 승률 | 최근 1년 | 비용 1.5x 수익률 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for r in rows_45:
        y1 = rows_1y.get((r["universe"], r["strategy"]), 0.0)
        lines.append(
            f"| `{r['universe']}` | `{r['strategy']}` | **{r['cum_ret_pct']:+.1f}%** | {r['cagr_pct']:+.1f}% | "
            f"**{r['sharpe']:.2f}** | `{r['mdd_pct']:.1f}%` | {r['calmar']:.2f} | {r['n_trades']} | "
            f"{r['win_rate_pct']:.1f}% | {y1:+.1f}% | {r['cost15_ret_pct']:+.1f}% |"
        )

    lines.extend(["", "## 3. 이중엔진(`S5_DUAL_TREND50_BTM50`) 유니버스별 연도별 수익률 (%)"])
    u_list = ["U1_LARGE_158", "U2_LARGE_MID_309", "U3_MID_ONLY_151", "U4_ALL_543"]
    lines.append("| 연도 | " + " | ".join(f"`{u}`" for u in u_list) + " |")
    lines.append("|---|" + "|".join("---:" for _ in u_list) + "|")
    for yn in payload["yearly_by_univ"]["U1_LARGE_158"]:
        vals = [payload["yearly_by_univ"][u][yn]["S5_DUAL_TREND50_BTM50"] for u in u_list]
        lines.append("| " + yn + " | " + " | ".join(f"{v:+.1f}%" for v in vals) + " |")

    caps = payload["captured_309"]
    lines.extend([
        "",
        f"## 4. `2026-12-18` 대형+중형(309종목) 실제 포착 전수 목록 (총 {len(caps)}종목)",
        "| 종목 | 티어 | 테마 | 종가 | 60일위치 | BB폭 | 거래량비 | 과열점수 | 추세 | 스퀴즈+PP | 통합S4 | AI예측 |",
        "|---|---|---|---:|---:|---:|---:|---:|---|---|---|---:|",
    ])
    for c in caps:
        lines.append(
            f"| {c['name']} (`{c['symbol']}`) | {c['tier']} | {c['theme']} | {c['close']:,.0f}원 | "
            f"{c['pos60_pct']}% | {c['bbw_pct']}% | {c['vol_ratio']}x | {c['overheat_score']}점 | "
            f"{'✅' if c['trend_ok'] else '—'} | {'✅' if c['s2_sqz_pp'] else '—'} | {'✅' if c['s4_combo'] else '—'} | {c['ai_pred_pct']:+.2f}% |"
        )
    lines.append("")
    return "\n".join(lines) + "\n"


def main() -> None:
    res = run_midcap_study(save=True)
    print("\n=== Tier Fundamental Coverage ===", res["tier_fund_cov"])
    print("\n=== KR 4.5y Universe Comparison (S5 Dual / P5 Trend / S4 Bottom / B0 Base) ===")
    for r in res["rows"]:
        if r["period"] == "full_4.5y":
            print(
                f"  {r['universe']:16s} | {r['strategy']:22s} | ret={r['cum_ret_pct']:+7.1f}% | "
                f"CAGR={r['cagr_pct']:+5.1f}% | Sh={r['sharpe']:4.2f} | MDD={r['mdd_pct']:6.1f}% | "
                f"Cal={r['calmar']:4.2f} | N={r['n_trades']:3d} | 1.5x={r['cost15_ret_pct']:+7.1f}%"
            )
    print(f"\n=== 2026-12-18 Large+Mid(309) Captured ({len(res['captured_309'])}) ===")
    for c in res["captured_309"][:15]:
        print(
            f"  [{c['tier']}] {c['name']}({c['symbol']}) pos60={c['pos60_pct']}% bbw={c['bbw_pct']}% "
            f"vol={c['vol_ratio']}x oh={c['overheat_score']} s4={c['s4_combo']} tr={c['trend_ok']} ai={c['ai_pred_pct']}"
        )


if __name__ == "__main__":
    main()
