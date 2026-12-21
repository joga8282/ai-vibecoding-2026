"""Finalized Champion Daily Swing PAPER Observer (KR 543->158 & US 284, PAPER ONLY).

Tracks the 4 finalized Champion PAPER books starting from 2026-12-18 close:
  KR (initial 30,000,000 KRW each · 543-stock 10d+20d Excess-LGBM ensemble, traded on 158 대형우량주):
    1. KR_M2_챔피언_바닥V2_집중3슬롯 : 3 slots, SL -7%, Trail +6%/-11%, MA20 exit 15d (4.5y +333.3%, MDD -18.0%)
    2. KR_M1_안정형_바닥V2_5슬롯     : 5 slots, SL -7%, Trail +5%/-10%, MA20 exit 15d (4.5y +169.2%, MDD -14.6%)
  US (initial 20,000 USD each · 284-stock 10d+20d Raw-LGBM ensemble):
    3. US_M2_챔피언_RS돌파_집중3슬롯 : Top-30% AI + RS breakout + AbsMom, 3 slots (4.5y/3y +103.4%, MDD -13.7%)
    4. US_M6_핵심위성_SPY50_M3_50   : 50% SPY core + 50% US_M3 extended trailing (4.5y +86.4%, MDD -9.5%)

Safety boundaries:
  - PAPER ONLY. Zero live broker / order / account calls.
  - Never modifies app/, data/, .env, or existing operational PAPER ledgers.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
LGB_LIB = ROOT_DIR / ".tools" / "jev-integration-libs"
if LGB_LIB.exists() and str(LGB_LIB) not in sys.path:
    sys.path.insert(0, str(LGB_LIB))

import lightgbm as lgb  # noqa: E402

from bottom_study import POL_SWING_BOTTOM  # noqa: E402
from champion_study import POL_CONC_3, POL_RUN_3  # noqa: E402
from channel_rotation_study import compute_causal_regression_channel  # noqa: E402
from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import FEATURE_NAMES, _cross_sectional_rank, _rolling_max, _rolling_mean, _rolling_min, build_features, build_forward_net_returns  # noqa: E402
from paper_swing import _init_book_state, _load_incoming_updates, append_daily_bars_to_panel, step_book_one_day  # noqa: E402
from regime import REGIME_KR_LABELS, classify_four_state_regime, describe_regime_at  # noqa: E402
from regime_switch_study import classify_stable_regime_v2  # noqa: E402
from strategies import score_rule_momentum  # noqa: E402
from synergy import build_absolute_momentum_guard, build_forward_excess_returns  # noqa: E402

THEMES_JSON = THIS_DIR / "themes.json"
EXTRA_THEME_HINTS: Dict[str, str] = {
    "031980": "AI·반도체(HBM후공정)",
    "030530": "AI·반도체장비/로봇",
    "263860": "사이버보안",
    "180640": "항공지주·물류",
    "003490": "항공·화물·우주항공",
    "011200": "해운·저PBR밸류업",
    "028050": "플랜트·에너지전환",
    "138040": "금융밸류업·주주환원",
    "ROP": "산업용SaaS·SW",
    "SPOT": "스트리밍·구독경제",
    "RCL": "크루즈·글로벌여행",
    "LLY": "비만치료제·바이오",
    "REGN": "바이오·신약",
    "WMT": "필수소비재·리테일AI",
    "S": "사이버보안·AI",
    "ZS": "사이버보안·클라우드",
}


def _load_theme_lookup(market: str, sym_meta: Dict[str, dict]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if THEMES_JSON.exists():
        try:
            d = json.loads(THEMES_JSON.read_text(encoding="utf-8"))
            for tname, syms in (d.get(market) or {}).items():
                for s in syms:
                    out[s] = tname
        except Exception:
            pass
    for s, m in sym_meta.items():
        if s not in out and m.get("group") and m.get("group") != "기존107":
            out[s] = str(m["group"]).replace("_", "·")
    out.update({k: v for k, v in EXTRA_THEME_HINTS.items() if (market == "KR" and k.isdigit()) or (market == "US" and not k.isdigit())})
    return out

CHAMP_PAPER_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "champion-paper"
CHAMP_INCOMING_DIR = CHAMP_PAPER_DIR / "incoming"
CHAMP_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-champion"
CHAMP_DASH_HTML = CHAMP_REPORT_DIR / "paper-dashboard.html"
CHAMP_PLAN_MD = CHAMP_REPORT_DIR / "paper-plan.md"
OOS_TARGET_DAYS = 60

CHAMPION_BOOKS: Dict[str, dict] = {
    "KR_M2_챔피언_바닥V2_집중3슬롯": {
        "market": "KR",
        "kind": "swing",
        "style_tag": "국내 1등 챔피언 (대형158 · 바닥탈출V2 · 3슬롯)",
        "policy": asdict(POL_CONC_3),
        "initial_cash": 30_000_000.0,
    },
    "KR_M1_안정형_바닥V2_5슬롯": {
        "market": "KR",
        "kind": "swing",
        "style_tag": "국내 초저낙폭 안정형 (대형158 · 바닥탈출V2 · 5슬롯)",
        "policy": asdict(POL_SWING_BOTTOM),
        "initial_cash": 30_000_000.0,
    },
    "US_M2_챔피언_RS돌파_집중3슬롯": {
        "market": "US",
        "kind": "swing",
        "style_tag": "미국 1등 챔피언 (확장284 · RS돌파 · AI상위30% · 3슬롯)",
        "policy": asdict(POL_CONC_3),
        "initial_cash": 20_000.0,
    },
    "US_M6_핵심위성_SPY50_M3_50": {
        "market": "US",
        "kind": "core_satellite",
        "style_tag": "미국 초저낙폭 핵심위성 (SPY 50% + 추세연장M3 50%)",
        "core_symbol": "SPY",
        "core_weight": 0.50,
        "satellite_policy": asdict(POL_RUN_3),
        "initial_cash": 20_000.0,
    },
}


def _load_expanded_panel(market: str) -> tuple[MarketPanel, Dict[str, dict]]:
    if market == "KR":
        return load_expanded_kr_panel()
    return load_expanded_us_panel()


def train_and_freeze_champion_models(paper_dir: Path = CHAMP_PAPER_DIR) -> Dict[str, dict]:
    """Train & freeze 10d + 20d purged Walk-Forward LightGBM ensembles strictly on <= 2026-12-18."""
    models_dir = paper_dir / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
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
    meta: Dict[str, dict] = {}
    for market, target_mode in (("KR", "excess"), ("US", "raw")):
        panel, _ = _load_expanded_panel(market)
        features, _ = build_features(panel)
        cfg = MARKET_CONFIG[market]
        rt_cost = cfg["buy_fee"] + cfg["sell_fee"] + cfg["sell_tax"] + 2.0 * cfg["slippage"]
        files: Dict[str, str] = {}
        iters: Dict[str, int] = {}
        for horizon in (10, 20):
            labels = (
                build_forward_excess_returns(panel, horizon=horizon, round_trip_cost=rt_cost)
                if target_mode == "excess"
                else build_forward_net_returns(panel, horizon=horizon, round_trip_cost=rt_cost)
            )
            last_labeled = panel.n_days - 1 - horizon - 1
            val_end = last_labeled
            val_start = max(0, val_end - 60 + 1)
            train_end = val_start - (horizon + 3)

            x_tr_sl, y_tr_sl = features[: train_end + 1], labels[: train_end + 1]
            v_tr = np.isfinite(y_tr_sl) & np.all(np.isfinite(x_tr_sl), axis=-1)
            x_tr, y_tr = x_tr_sl[v_tr], np.clip(y_tr_sl[v_tr], -0.40, 0.40)

            x_va_sl, y_va_sl = features[val_start : val_end + 1], labels[val_start : val_end + 1]
            v_va = np.isfinite(y_va_sl) & np.all(np.isfinite(x_va_sl), axis=-1)
            x_va, y_va = x_va_sl[v_va], np.clip(y_va_sl[v_va], -0.40, 0.40)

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
            fname = f"{market.lower()}_{target_mode}_h{horizon}_lgbm.txt"
            booster.save_model(str(models_dir / fname), num_iteration=best_iter)
            files[f"h{horizon}"] = fname
            iters[f"h{horizon}"] = best_iter

        meta[market] = {
            "market": market,
            "target_mode": target_mode,
            "n_symbols": panel.n_symbols,
            "as_of_date": panel.dates[-1],
            "model_files": files,
            "best_iters": iters,
        }
    return meta


def compute_champion_signals_at_index(
    panel: MarketPanel,
    sym_meta: Dict[str, dict],
    models_dir: Path,
    model_files: Dict[str, str],
    idx: Optional[int] = None,
) -> dict:
    """Compute 4-state regime + 10d/20d AI ensemble signals for Champion PAPER books."""
    features, aux = build_features(panel)
    last_i = (panel.n_days - 1) if idx is None else idx
    as_of = panel.dates[last_i]

    b10 = lgb.Booster(model_file=str(models_dir / model_files["h10"]))
    b20 = lgb.Booster(model_file=str(models_dir / model_files["h20"]))
    p10 = np.full((panel.n_days, panel.n_symbols), np.nan, dtype=np.float64)
    p20 = np.full((panel.n_days, panel.n_symbols), np.nan, dtype=np.float64)
    x_last = features[last_i]
    ok = np.all(np.isfinite(x_last), axis=-1)
    if np.any(ok):
        p10[last_i, ok] = b10.predict(x_last[ok])
        p20[last_i, ok] = b20.predict(x_last[ok])

    r10 = _cross_sectional_rank(p10)
    r20 = _cross_sectional_rank(p20)
    both = np.isfinite(p10) & np.isfinite(p20)
    ens_pred = np.where(both, 0.50 * p10 + 0.50 * p20, np.where(np.isfinite(p20), p20, p10))
    ens_rank = np.where(both, 0.50 * r10 + 0.50 * r20, np.where(np.isfinite(r20), r20, r10))

    states, size_mult, diag = classify_four_state_regime(panel, aux)
    rg = describe_regime_at(panel, states, size_mult, diag, last_i)
    st_v2, _, _ = classify_stable_regime_v2(panel, aux)
    reg_v2 = st_v2[last_i]
    reg_v2_label = REGIME_KR_LABELS[reg_v2]
    sz_mult = float(size_mult[last_i])
    high60 = _rolling_max(panel.high, 60)
    low60 = _rolling_min(panel.low, 60)
    ma120 = _rolling_mean(panel.close, 120)
    ma240 = _rolling_mean(panel.close, 240)
    ch60 = compute_causal_regression_channel(panel.close, window=60, k_up=1.35, k_dn=1.15)
    theme_map = _load_theme_lookup(panel.market, sym_meta)
    oh_score = None
    try:
        from close_bet_risk_study import classify_overheat_zone, compute_stock_overheat_score

        oh_score = compute_stock_overheat_score(panel, aux)["overheat_score"]
    except Exception:
        oh_score = None

    # Strictly causal Point-in-Time fundamentals (gracefully optional if cache absent)
    fp = None
    try:
        fp = build_causal_fundamental_panel(panel, load_fundamentals(panel.market))
    except Exception:
        fp = None

    def _enrich_item(j: int) -> dict:
        sym = panel.symbols[j]
        lc = float(panel.close[last_i, j])
        m12 = float(ma120[last_i, j]) if np.isfinite(ma120[last_i, j]) else float("nan")
        m24 = float(ma240[last_i, j]) if np.isfinite(ma240[last_i, j]) else float("nan")
        vs240 = round((lc / m24 - 1.0) * 100.0, 1) if (np.isfinite(m24) and m24 > 0) else None
        ord240 = ("정배열" if m12 >= m24 else "역배열") if (np.isfinite(m12) and np.isfinite(m24)) else None
        info = {
            "theme": theme_map.get(sym, "기타·업종일반"),
            "ma240_vs_pct": vs240,
            "ma240_order": ord240,
            "pbr": None,
            "per": None,
            "roe_pct": None,
            "op_yoy_pct": None,
            "fund_verdict": "재무미공시",
            "overheat_score": None,
            "overheat_zone": None,
        }
        if oh_score is not None and np.isfinite(oh_score[last_i, j]):
            ohv = round(float(oh_score[last_i, j]), 1)
            _, oz_lbl = classify_overheat_zone(ohv)
            info["overheat_score"] = ohv
            info["overheat_zone"] = oz_lbl
        if fp is not None:
            pbr_v = fp["pbr"][last_i, j]
            per_v = fp["per"][last_i, j]
            roe_v = fp["roe"][last_i, j]
            gr_v = fp["op_growth"][last_i, j]
            prof_v = fp["op_profitable"][last_i, j]
            info["pbr"] = round(float(pbr_v), 2) if np.isfinite(pbr_v) else None
            info["per"] = round(float(per_v), 1) if np.isfinite(per_v) else None
            info["roe_pct"] = round(float(roe_v) * 100.0, 1) if np.isfinite(roe_v) else None
            info["op_yoy_pct"] = round(float(gr_v) * 100.0, 1) if np.isfinite(gr_v) else None
            if np.isfinite(prof_v) and prof_v < 0.5:
                info["fund_verdict"] = "적자주의"
            elif info["pbr"] is not None and info["pbr"] <= 1.5 and (info["roe_pct"] or 0.0) >= 6.0:
                info["fund_verdict"] = "저평가우량"
            elif np.isfinite(prof_v) and prof_v >= 0.5:
                info["fund_verdict"] = "흑자우량"
        return info

    def _extract(score_mat: np.ndarray, book_name: str, allowed_mask: Optional[np.ndarray], top_k: int = 8) -> List[dict]:
        if sz_mult <= 0.0:
            return []
        spec = CHAMPION_BOOKS[book_name]
        pol = spec["satellite_policy"] if spec["kind"] == "core_satellite" else spec["policy"]
        max_p = int(pol["max_positions"])
        slot_w = round((100.0 / max_p) * sz_mult, 1)
        row = score_mat[last_i]
        items = []
        for j in range(panel.n_symbols):
            if allowed_mask is not None and not allowed_mask[j]:
                continue
            sc = row[j]
            if not (np.isfinite(sc) and sc > 0.0):
                continue
            sym = panel.symbols[j]
            m = sym_meta.get(sym, {})
            lc = float(panel.close[last_i, j])
            h60 = float(high60[last_i, j]) if np.isfinite(high60[last_i, j]) else lc
            l60 = float(low60[last_i, j]) if np.isfinite(low60[last_i, j]) else lc
            pos60 = float(np.clip((lc - l60) / max(h60 - l60, 1e-9) * 100.0, 0.0, 100.0))
            ai_p = round(float(ens_pred[last_i, j]) * 100.0, 2) if np.isfinite(ens_pred[last_i, j]) else None
            rs60 = round(float(aux["rs_60d_rank"][last_i, j]) * 100.0, 1)
            vol_r = round(float(aux["vol_ratio_20d"][last_i, j]), 2)
            ai_rk_pct = round(float(ens_rank[last_i, j]) * 100.0, 1) if np.isfinite(ens_rank[last_i, j]) else None
            c_vs_20 = round(float(aux["close_vs_ma20"][last_i, j]) * 100.0, 1)
            sl_px = round(lc * (1.0 - float(pol["stop_loss_pct"])), 2)
            tr_px = round(lc * (1.0 + float(pol["trailing_activate_pct"])), 2)
            en = _enrich_item(j)
            f_str = (
                f"PBR {en['pbr']}x · PER {en['per']}x · ROE {en['roe_pct']}% ({en['fund_verdict']})"
                if en["pbr"] is not None or en["per"] is not None
                else f"재무: {en['fund_verdict']}"
            )
            m24_str = f"240일선 {en['ma240_vs_pct']:+.1f}%({en['ma240_order']})" if en["ma240_vs_pct"] is not None else ""
            if panel.market == "KR":
                cond_txt = f"120일선 상승추세 + 60일 바닥권({pos60:.0f}%)에서 3일 내 20일선 돌파 안착(이격 {c_vs_20:+.1f}%) + 거래량 {vol_r:.2f}배 양봉"
            else:
                cond_txt = f"RS60 상위 {rs60:.0f}% 주도주 돌파 + 240일선 상회 + 이평 정배열(20일선 {c_vs_20:+.1f}%) + 절대모멘텀 통과"
            rationale = [
                f"테마: {en['theme']} · {f_str}",
                f"장세: {rg['regime_label']} (v2: {reg_v2_label}) → 1종목 비중 {slot_w}% {m24_str}".strip(),
                f"매수 조건: {cond_txt}",
                f"AI 10·20일 앙상블: 예측 {ai_p:+.2f}% (전체 상위 {100.0 - ai_rk_pct:.0f}%)" if (ai_p is not None and ai_rk_pct is not None) else "AI 필터 통과",
                f"위험관리: 손절 {sl_px:,.2f} (-{pol['stop_loss_pct']*100:.0f}%) · 트레일링 활성 {tr_px:,.2f} (+{pol['trailing_activate_pct']*100:.0f}% 후 -{pol['trailing_stop_pct']*100:.0f}%)",
            ]
            items.append({
                "symbol": sym,
                "name": m.get("name", sym),
                "exchange": m.get("exchange", panel.market),
                "tier": m.get("tier", m.get("group", "")),
                "score": round(float(sc), 4),
                "ai_pred_pct": ai_p,
                "ai_rank_pct": ai_rk_pct,
                "last_close": round(lc, 2),
                "pos60_pct": round(pos60, 1),
                "rs60_rank": rs60,
                "vol_ratio": vol_r,
                "slot_weight_pct": slot_w,
                "stop_price": sl_px,
                "trail_activate_price": tr_px,
                "rationale": rationale,
                **en,
            })
        items.sort(key=lambda x: (-x["score"], -x["rs60_rank"], x["symbol"]))
        return items[:top_k]

    book_signals: Dict[str, List[dict]] = {}
    watch_near: List[dict] = []
    channel_watch: List[dict] = []
    ma120_prev20 = np.vstack([np.full((20, panel.n_symbols), np.nan), ma120[:-20]]) if panel.n_days > 20 else np.full_like(ma120, np.nan)

    if panel.market == "KR":
        v2_rule, _ = build_bot5_v2_scores(panel, features, aux, ens_pred)
        sc_kr = np.where(np.isfinite(v2_rule) & np.isfinite(ens_pred) & (ens_pred > 0.0), 0.55 * ens_rank + 0.45 * v2_rule, np.nan)
        m_158 = np.array([sym_meta.get(s, {}).get("tier") == "대형우량주" for s in panel.symbols], dtype=bool)
        book_signals["KR_M2_챔피언_바닥V2_집중3슬롯"] = _extract(sc_kr, "KR_M2_챔피언_바닥V2_집중3슬롯", m_158)
        book_signals["KR_M1_안정형_바닥V2_5슬롯"] = _extract(sc_kr, "KR_M1_안정형_바닥V2_5슬롯", m_158)
        for j in range(panel.n_symbols):
            if m_158[j] and np.isfinite(v2_rule[last_i, j]) and v2_rule[last_i, j] > 0:
                sym = panel.symbols[j]
                m = sym_meta.get(sym, {})
                lc = float(panel.close[last_i, j])
                h60 = float(high60[last_i, j]) if np.isfinite(high60[last_i, j]) else lc
                l60 = float(low60[last_i, j]) if np.isfinite(low60[last_i, j]) else lc
                p60 = float(np.clip((lc - l60) / max(h60 - l60, 1e-9) * 100.0, 0.0, 100.0))
                ai_v = round(float(ens_pred[last_i, j]) * 100.0, 2) if np.isfinite(ens_pred[last_i, j]) else 0.0
                watch_near.append({
                    "symbol": sym,
                    "name": m.get("name", sym),
                    "exchange": m.get("exchange", "KR"),
                    "last_close": round(lc, 2),
                    "pos60_pct": round(p60, 1),
                    "vol_ratio": round(float(aux["vol_ratio_20d"][last_i, j]), 2),
                    "ai_pred_pct": ai_v,
                    "note": "바닥탈출 V2 차트 통과 · AI 보수적 판단으로 대기" if ai_v <= 0 else "매수권 통과",
                    **_enrich_item(j),
                })
        watch_near.sort(key=lambda x: (-x["ai_pred_pct"], x["pos60_pct"]))
        ch_allow = m_158
    else:
        rs_b = score_rule_momentum(panel, aux, use_regime=False)
        abs_g = build_absolute_momentum_guard(panel, features, aux)
        # US verified MA240 (1-year trend) guard: boosts US_M2 (+103.4% -> +116.1%, Sh 1.10)
        above_240 = (~np.isfinite(ma240)) | (panel.close >= ma240)
        sc_m2 = np.where(above_240 & np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.70), 0.55 * ens_rank + 0.45 * aux["rs_60d_rank"], np.nan)
        sc_m3 = np.where(above_240 & np.isfinite(rs_b) & (rs_b > 0) & abs_g & np.isfinite(ens_pred) & (ens_pred > 0.0) & (ens_rank >= 0.75), 0.50 * ens_rank + 0.50 * aux["rs_60d_rank"], np.nan)
        book_signals["US_M2_챔피언_RS돌파_집중3슬롯"] = _extract(sc_m2, "US_M2_챔피언_RS돌파_집중3슬롯", None)
        book_signals["US_M6_핵심위성_SPY50_M3_50"] = _extract(sc_m3, "US_M6_핵심위성_SPY50_M3_50", None)
        for j in range(panel.n_symbols):
            if np.isfinite(rs_b[last_i, j]) and rs_b[last_i, j] > 0 and abs_g[last_i, j] and above_240[last_i, j]:
                sym = panel.symbols[j]
                lc = float(panel.close[last_i, j])
                ai_v = round(float(ens_pred[last_i, j]) * 100.0, 2) if np.isfinite(ens_pred[last_i, j]) else 0.0
                ai_rk = round(float(ens_rank[last_i, j]) * 100.0, 1) if np.isfinite(ens_rank[last_i, j]) else 0.0
                watch_near.append({
                    "symbol": sym,
                    "name": sym,
                    "exchange": "US",
                    "last_close": round(lc, 2),
                    "rs60_rank": round(float(aux["rs_60d_rank"][last_i, j]) * 100.0, 1),
                    "vol_ratio": round(float(aux["vol_ratio_20d"][last_i, j]), 2),
                    "ai_pred_pct": ai_v,
                    "ai_rank_pct": ai_rk,
                    "note": f"RS돌파+240선+절대모멘텀 통과 · AI {ai_v:+.2f}%(상위 {100.0-ai_rk:.0f}%)",
                    **_enrich_item(j),
                })
        watch_near.sort(key=lambda x: (-x["ai_pred_pct"], -x["rs60_rank"]))
        ch_allow = np.ones(panel.n_symbols, dtype=bool)

    # Channel Wave Rotation watchlist (120d uptrend + profitable + 60d rising channel >=10%; US also >= MA240)
    for j in range(panel.n_symbols):
        if not ch_allow[j]:
            continue
        if not (np.isfinite(ch60["slope"][last_i, j]) and ch60["slope"][last_i, j] > 0.0005 and ch60["width"][last_i, j] >= 0.10):
            continue
        if not (np.isfinite(ma120[last_i, j]) and np.isfinite(ma120_prev20[last_i, j]) and ma120[last_i, j] > ma120_prev20[last_i, j]):
            continue
        lc = float(panel.close[last_i, j])
        if lc < ma120[last_i, j] * 0.96:
            continue
        if panel.market == "US" and np.isfinite(ma240[last_i, j]) and lc < ma240[last_i, j]:
            continue
        en = _enrich_item(j)
        if en["fund_verdict"] == "적자주의":
            continue
        z_v = float(ch60["z"][last_i, j])
        if z_v > 0.30:
            continue
        sym = panel.symbols[j]
        channel_watch.append({
            "symbol": sym,
            "name": sym_meta.get(sym, {}).get("name", sym),
            "last_close": round(lc, 2),
            "lower": round(float(ch60["lower"][last_i, j]), 2),
            "upper": round(float(ch60["upper"][last_i, j]), 2),
            "width_pct": round(float(ch60["width"][last_i, j]) * 100.0, 1),
            "z": round(z_v, 2),
            "zone": "저점매수권" if z_v <= -1.0 else ("저점근접" if z_v <= -0.4 else "채널중간"),
            **en,
        })
    channel_watch.sort(key=lambda x: (x["z"], -(x["roe_pct"] or 0.0)))

    return {
        "market": panel.market,
        "as_of_date": as_of,
        "regime": rg["regime"],
        "regime_label": rg["regime_label"],
        "regime_v2": reg_v2,
        "regime_v2_label": reg_v2_label,
        "regime_reason": rg["reason"],
        "size_mult": rg["size_mult"],
        "size_pct": rg["size_pct"],
        "bench_close": rg["bench_close"],
        "bench_vs_ma20_pct": rg["bench_vs_ma20_pct"],
        "bench_vs_ma60_pct": rg["bench_vs_ma60_pct"],
        "breadth_ma20_pct": rg["breadth_ma20_pct"],
        "breadth_ma60_pct": rg["breadth_ma60_pct"],
        "watch_near": watch_near[:5],
        "channel_watch": channel_watch[:4],
        "book_signals": book_signals,
        "ma20_last": {panel.symbols[j]: float(aux["ma20"][last_i, j]) for j in range(panel.n_symbols) if np.isfinite(aux["ma20"][last_i, j])},
    }


def _write_outputs(state: dict, paper_dir: Path, write_report: bool = True) -> None:
    paper_dir.mkdir(parents=True, exist_ok=True)
    (paper_dir / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    # Write clean cumulative daily OOS CSV log for 60-day audit
    csv_path = paper_dir / "oos_daily_log.csv"
    csv_lines = ["date,market,book,oos_day,equity,cum_ret_pct,cash,n_pos"]
    for bname, b in state["books"].items():
        init_c = float(b["initial_cash"])
        for idx_h, h in enumerate(b.get("equity_history") or []):
            ret_p = (float(h["equity"]) / init_c - 1.0) * 100.0
            csv_lines.append(
                f"{h['date']},{b['market']},{bname},{idx_h},{h['equity']},{ret_p:.2f},{h['cash']},{h['n_pos']}"
            )
    csv_path.write_text("\n".join(csv_lines) + "\n", encoding="utf-8-sig")

    if not write_report:
        return
    CHAMP_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    kr_days = max(0, len(state["books"]["KR_M2_챔피언_바닥V2_집중3슬롯"]["equity_history"]) - 1)
    us_days = max(0, len(state["books"]["US_M2_챔피언_RS돌파_집중3슬롯"]["equity_history"]) - 1)
    lines = [
        "# 한·미 확장 유니버스 챔피언 PAPER 4개 계좌 · 60거래일 OOS 검증 계획표",
        "",
        f"갱신 시각: `{state.get('updated_at') or state.get('initialized_at')}` · 모드: **PAPER 전용 (실주문 잠금)**",
        f"- **60거래일 OOS 누적 현황:** 국내 **`{kr_days} / {OOS_TARGET_DAYS}`거래일** · 미국 **`{us_days} / {OOS_TARGET_DAYS}`거래일** (`2026-12-21`부터 1거래일 카운트 시작)",
        "",
        "## 1. 현재 4단계 시장 장세",
        "| 시장 | 기준일 | 장세 | 비중 | 지수 종가 | 20일선 상회 | 근거 |",
        "|---|---|---|---:|---:|---:|---|",
    ]
    for m in ("KR", "US"):
        ms = state["market_status"][m]
        lines.append(
            f"| {m} | {ms['as_of_date']} | **{ms['regime_label']}** | **{ms['size_pct']}%** | "
            f"{ms['bench_close']:,.2f} | {ms['breadth_ma20_pct']:.1f}% | {ms['regime_reason']} |"
        )
    lines.append("\n## 2. 4개 챔피언 PAPER 계좌 및 다음 시가 예정 종목")
    for bname, b in state["books"].items():
        ret = (b["equity"] / b["initial_cash"] - 1.0) * 100.0
        max_p = int(b["policy"]["max_positions"])
        lines.append(f"\n### {bname} — *{b['style_tag']}*")
        lines.append(f"- 자산: `{b['equity']:,.0f}` ({ret:+.2f}%) · 보유 `{len(b['positions'])}/{max_p}` · 청산 `{len(b['closed_trades'])}건`")
        if b["kind"] == "core_satellite":
            lines.append("- 핵심 `SPY 50%` 보유 + 위성 `50%` 추세연장 M3 스윙")
        if not b["pending_buys"]:
            lines.append("- 다음 개장 신규 진입 예정: 없음 (현금 대기)")
        else:
            lines.append("| 순위 | 종목 | 비중 | 직전종가 | 60일위치 | 거래량 | AI예측 | 손절가 | 트레일링 |")
            lines.append("|---:|---|---:|---:|---:|---:|---:|---:|---:|")
            for idx, c in enumerate(b["pending_buys"][:6], start=1):
                mark = " **(진입)**" if idx <= max_p else " (예비)"
                ai_s = f"{c['ai_pred_pct']:+.2f}%" if c["ai_pred_pct"] is not None else "—"
                lines.append(
                    f"| {idx} | `{c['symbol']}` {c['name']}{mark} | {c['slot_weight_pct']}% | {c['last_close']:,.2f} | "
                    f"{c['pos60_pct']:.1f}% | {c['vol_ratio']:.2f}x | {ai_s} | {c['stop_price']:,.2f} | {c['trail_activate_price']:,.2f} |"
                )
    lines.extend([
        "",
        "## 3. 일일 운영 명령 (PAPER 전용 · 토스 인증 충돌 없음)",
        "```sh",
        ".tools/jev-ml/bin/python -B scripts/jev_swing/champion_paper.py --status",
        ".tools/jev-ml/bin/python -B scripts/jev_swing/collect_daily_swing.py --market KR --universe champion --apply",
        ".tools/jev-ml/bin/python -B scripts/jev_swing/collect_daily_swing.py --market US --universe champion --apply",
        "```",
    ])
    CHAMP_PLAN_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")

    payload_json = json.dumps(state, ensure_ascii=False).replace("</", "<\\/")
    html = f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>한·미 챔피언 PAPER 4계좌 대시보드</title>
<style>
  body {{ margin:0; padding:22px; background:#0b1020; color:#e6ecff; font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo",sans-serif; }}
  .wrap {{ max-width:1280px; margin:0 auto; }}
  .top {{ display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin-bottom:16px; }}
  .nav a {{ color:#e6ecff; text-decoration:none; background:#131a2e; border:1px solid #263252; padding:6px 12px; border-radius:8px; font-size:12px; margin-left:6px; }}
  .grid2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(360px,1fr)); gap:14px; margin-bottom:16px; }}
  .card {{ background:#131a2e; border:1px solid #263252; border-radius:12px; padding:16px; margin-bottom:16px; }}
  .pill {{ display:inline-block; padding:3px 10px; border-radius:999px; font-size:12px; font-weight:700; }}
  .p-BULL {{ background:rgba(34,197,94,0.2); color:#4ade80; }}
  .p-SIDEWAYS {{ background:rgba(245,158,11,0.2); color:#fbbf24; }}
  .p-BEAR, .p-SHOCK {{ background:rgba(239,68,68,0.2); color:#f87171; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ padding:9px; border-bottom:1px solid #263252; text-align:left; }}
  td.num, th.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  th {{ color:#93a3c7; background:#19223c; }}
  .pos {{ color:#4ade80; font-weight:600; }} .neg {{ color:#f87171; font-weight:600; }}
  .sub {{ color:#93a3c7; font-size:12.5px; }}
</style></head><body><div class="wrap">
  <div class="top">
    <div><h1 style="margin:0;font-size:21px;">한·미 챔피언 PAPER 4계좌 대시보드 (60거래일 OOS 전진 검증)</h1>
    <div class="sub" id="oosProg">국내 543→대형158 바닥탈출 V2 · 미국 284 RS돌파 집중 3슬롯 · PAPER 전용(실주문 잠금)</div></div>
    <div class="nav"><a href="index.html">챔피언 4.5년 백테스트 곡선</a><a href="../2026-12-20-jev-theme/index.html">주도 테마 순위</a><a href="../2026-12-20-jev-regime/index.html">장세·진입 차트</a></div>
  </div>
  <div class="grid2" id="regBox"></div>
  <div class="card"><h2 style="margin:0 0 10px;font-size:16px;">4개 챔피언 PAPER 계좌 현황</h2><table><thead><tr><th>계좌</th><th>시장</th><th>전략</th><th class="num">현재 자산</th><th class="num">수익률</th><th class="num">보유</th><th class="num">청산</th><th>다음 시가 예정</th></tr></thead><tbody id="bkBody"></tbody></table></div>
</div><script>
const ST = {payload_json};
const krDays = Math.max(0, (ST['books']['KR_M2_챔피언_바닥V2_집중3슬롯']['equity_history'] || []).length - 1);
const usDays = Math.max(0, (ST['books']['US_M2_챔피언_RS돌파_집중3슬롯']['equity_history'] || []).length - 1);
document.getElementById('oosProg').textContent = '60거래일 OOS 누적: 국내 ' + krDays + '/60일 · 미국 ' + usDays + '/60일 · PAPER 전용(실주문 잠금)';
let rh = '';
['KR','US'].forEach(function(m) {{
  const g = ST['market_status'][m];
  rh += '<div class="card" style="margin:0;"><div style="display:flex;justify-content:space-between;align-items:center;"><strong>' + m + ' 현재 장세 (' + g['as_of_date'] + ')</strong><span class="pill p-' + g['regime'] + '">' + g['regime_label'] + ' · 비중 ' + g['size_pct'] + '%</span></div><div class="sub" style="margin-top:8px;">지수 ' + g['bench_close'] + ' · 20일선 상회 ' + g['breadth_ma20_pct'] + '% · ' + g['regime_reason'] + '</div></div>';
}});
document.getElementById('regBox').innerHTML = rh;
let bh = '';
Object.keys(ST['books']).forEach(function(k) {{
  const b = ST['books'][k];
  const ret = ((b['equity'] / b['initial_cash']) - 1) * 100;
  const maxP = b['policy']['max_positions'];
  const pbs = b['pending_buys'] || [];
  const nextTxt = pbs.length ? pbs.slice(0, maxP).map(function(c) {{ return c['name'] + '(' + c['symbol'] + ', ' + c['slot_weight_pct'] + '%)'; }}).join(', ') : (b['kind'] === 'core_satellite' && b['core_pending_init'] ? '핵심 SPY 50% 편입 / 위성 대기' : '현금 대기');
  bh += '<tr><td><strong>' + k + '</strong></td><td>' + b['market'] + '</td><td class="sub">' + b['style_tag'] + '</td><td class="num">' + Number(b['equity']).toLocaleString() + '</td><td class="num ' + (ret >= 0 ? 'pos' : 'neg') + '">' + (ret >= 0 ? '+' : '') + ret.toFixed(2) + '%</td><td class="num">' + Object.keys(b['positions']).length + '/' + maxP + '</td><td class="num">' + b['closed_trades'].length + '건</td><td>' + nextTxt + '</td></tr>';
}});
document.getElementById('bkBody').innerHTML = bh;
</script></body></html>"""
    CHAMP_DASH_HTML.write_text(html, encoding="utf-8")


def init_champion_paper(paper_dir: Path = CHAMP_PAPER_DIR, write_report: bool = True) -> dict:
    model_meta = train_and_freeze_champion_models(paper_dir=paper_dir)
    models_dir = paper_dir / "models"
    market_status: Dict[str, dict] = {}
    all_sigs: Dict[str, List[dict]] = {}
    for market in ("KR", "US"):
        panel, sym_meta = _load_expanded_panel(market)
        res = compute_champion_signals_at_index(panel, sym_meta, models_dir, model_meta[market]["model_files"])
        market_status[market] = {k: v for k, v in res.items() if k not in ("book_signals", "ma20_last")}
        all_sigs.update(res["book_signals"])

    books: Dict[str, dict] = {}
    for bname, spec in CHAMPION_BOOKS.items():
        b = _init_book_state(bname, spec, market_status[spec["market"]]["as_of_date"])
        b["pending_buys"] = all_sigs.get(bname, [])
        books[bname] = b

    state = {
        "schema_version": 1,
        "mode": "PAPER_ONLY",
        "universe": "EXPANDED_CHAMPION",
        "initialized_at": datetime.now().isoformat(timespec="seconds"),
        "models": model_meta,
        "market_status": market_status,
        "books": books,
    }
    _write_outputs(state, paper_dir=paper_dir, write_report=write_report)
    return state


def update_champion_paper(
    paper_dir: Path = CHAMP_PAPER_DIR,
    incoming_dir: Optional[Path] = None,
    write_report: bool = True,
) -> dict:
    st_path = paper_dir / "state.json"
    if not st_path.exists():
        raise RuntimeError("Champion PAPER ledger not initialized. Run with --init first.")
    state = json.loads(st_path.read_text(encoding="utf-8"))
    inc_root = incoming_dir if incoming_dir is not None else (paper_dir / "incoming")
    models_dir = paper_dir / "models"

    for market in ("KR", "US"):
        as_of = state["market_status"][market]["as_of_date"]
        panel, sym_meta = _load_expanded_panel(market)
        all_inc = _load_incoming_updates(market, panel.dates[-1], inc_root)
        past_days = [x for x in all_inc if x[0] <= as_of]
        new_days = [x for x in all_inc if x[0] > as_of]
        if not new_days:
            continue
        if past_days:
            panel = append_daily_bars_to_panel(panel, past_days)
        mfiles = state["models"][market]["model_files"]
        for d_str, bench_bar, sym_bars in new_days:
            prev_mult = float(state["market_status"][market].get("size_mult", 1.0))
            panel = append_daily_bars_to_panel(panel, [(d_str, bench_bar, sym_bars)])
            sig_info = compute_champion_signals_at_index(panel, sym_meta, models_dir, mfiles)
            today_bars = {sym: {**b, "ma20": sig_info["ma20_last"].get(sym)} for sym, b in sym_bars.items()}
            bench_sym = MARKET_CONFIG[market]["benchmark"]
            if bench_sym not in today_bars:
                today_bars[bench_sym] = {**bench_bar, "ma20": None}
            for bname, book in state["books"].items():
                if book["market"] != market:
                    continue
                step_book_one_day(book, d_str, today_bars, sig_info["book_signals"].get(bname, []), entry_size_mult=prev_mult)
            state["market_status"][market] = {k: v for k, v in sig_info.items() if k not in ("book_signals", "ma20_last")}

    state["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _write_outputs(state, paper_dir=paper_dir, write_report=write_report)
    return state


def print_status(paper_dir: Path = CHAMP_PAPER_DIR) -> None:
    st_path = paper_dir / "state.json"
    if not st_path.exists():
        print("Champion PAPER not initialized. Run with --init.")
        return
    st = json.loads(st_path.read_text(encoding="utf-8"))
    print(f"=== Champion Expanded-Universe PAPER 4-Book Status (mode={st['mode']}) ===")
    kr_d = max(0, len(st["books"]["KR_M2_챔피언_바닥V2_집중3슬롯"]["equity_history"]) - 1)
    us_d = max(0, len(st["books"]["US_M2_챔피언_RS돌파_집중3슬롯"]["equity_history"]) - 1)
    print(f"[60일 OOS 진행률] 국내 {kr_d}/{OOS_TARGET_DAYS}거래일 · 미국 {us_d}/{OOS_TARGET_DAYS}거래일")
    for m in ("KR", "US"):
        ms = st["market_status"][m]
        print(f"[{m}] as_of={ms['as_of_date']} | {ms['regime_label']} (size={ms['size_pct']}%) | Bench={ms['bench_close']:,.2f} | Breadth20={ms['breadth_ma20_pct']:.1f}%")
    for bname, b in st["books"].items():
        ret = (b["equity"] / b["initial_cash"] - 1.0) * 100.0
        max_p = b["policy"]["max_positions"]
        print(f"  * {bname} | eq={b['equity']:,.0f} ({ret:+.2f}%) | pos={len(b['positions'])}/{max_p} | closed={len(b['closed_trades'])}")
        if b["pending_buys"]:
            top_s = ", ".join(f"{c['name']}({c['symbol']}, 비중{c['slot_weight_pct']}%)" for c in b["pending_buys"][:max_p])
            print(f"    -> 다음 시가 예정: {top_s}")
        else:
            ex = " (SPY 50% 편입 / 위성 대기)" if b["kind"] == "core_satellite" and b.get("core_pending_init") else ""
            print(f"    -> 다음 시가 예정: 현금 대기{ex}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Finalized Champion PAPER 4-Book Observer (PAPER ONLY)")
    parser.add_argument("--init", action="store_true")
    parser.add_argument("--update", action="store_true")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    if args.init:
        init_champion_paper()
        print_status()
    elif args.update:
        update_champion_paper()
        print_status()
    else:
        print_status()


if __name__ == "__main__":
    main()
