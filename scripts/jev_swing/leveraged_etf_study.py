"""Option 1 (KR_M2 2-slot Aggressive) & Option 2 (KR/US 2x-3x Leveraged ETF + 4-State Regime Defense) Study.

Strictly offline PAPER research. Never enables live trading or credit/margin leverage.
Tests:
  - Option 1: KR_M2 3-slot (champion) vs KR_M2 2-slot (50% each, SIDEWAYS 50% vs SIDEWAYS 100%)
  - Option 2: US Leveraged ETFs (QLD, TQQQ, SOXL, USD, SSO, UPRO) & KR Leveraged ETFs (122630, 233740)
    with B&H baseline vs 4-State Regime vs Dual-Trend (Regime + ETF MA20) vs Top-1/2 Momentum Rotation
  - Combined Global Portfolio: KR_M2 (50%) + Best US Regime-Protected Leveraged ETF (50%)

All executions strictly causal: signal at day t close -> execute at day t+1 OPEN, realistic costs + 1.5x stress.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from champion_study import POL_CONC_3, build_multi_horizon_ai_ensemble  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from engine import ExitPolicy, run_backtest  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from expanded_kr_study import build_bot5_v2_scores  # noqa: E402
from features import build_features  # noqa: E402
from regime import REGIME_BULL, REGIME_SIDEWAYS, classify_four_state_regime  # noqa: E402

CACHE_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "lev-etf-cache"
OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-leverage-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-leverage"

ETF_UNIVERSE = {
    "US": [
        ("SSO", "SSO", "S&P500 2배 (SSO)"),
        ("UPRO", "UPRO", "S&P500 3배 (UPRO)"),
        ("QLD", "QLD", "나스닥100 2배 (QLD)"),
        ("TQQQ", "TQQQ", "나스닥100 3배 (TQQQ)"),
        ("USD", "USD", "반도체 2배 (USD)"),
        ("SOXL", "SOXL", "반도체 3배 (SOXL)"),
    ],
    "KR": [
        ("122630", "122630.KS", "KODEX 레버리지 (코스피200 2배)"),
        ("233740", "233740.KS", "KODEX 코스닥150레버리지 (2배)"),
        ("252670", "252670.KS", "KODEX 200선물인버스2X (참고)"),
    ],
}
TZ_MAP = {"KR": ZoneInfo("Asia/Seoul"), "US": ZoneInfo("America/New_York")}

# KR ETFs are exempt from stock securities transaction tax (0.20% -> 0.0%); commission + slippage = 0.13% RT
ETF_RT_COST = {"KR": 0.0013, "US": 0.0013}


def _fetch_yahoo_etf(yahoo_sym: str, market: str, as_of_date: str) -> Dict[str, List[float]]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_sym}?range=6y&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
    last_err = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=12.0) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status}")
                payload = json.loads(resp.read().decode("utf-8"))
            results = ((payload.get("chart") or {}).get("result")) or []
            if not results:
                raise RuntimeError("empty_result")
            r0 = results[0]
            ts = r0.get("timestamp") or []
            q = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
            o, h, l, c, v = q.get("open") or [], q.get("high") or [], q.get("low") or [], q.get("close") or [], q.get("volume") or []
            tz = TZ_MAP[market]
            out: Dict[str, List[float]] = {}
            for i, t in enumerate(ts):
                if t is None or i >= len(c) or any(x is None for x in (o[i], h[i], l[i], c[i])):
                    continue
                of, hf, lf, cf = float(o[i]), float(h[i]), float(l[i]), float(c[i])
                vf = float(v[i]) if v[i] is not None else 0.0
                if of <= 0 or hf <= 0 or lf <= 0 or cf <= 0 or hf < lf:
                    continue
                d_s = str(datetime.fromtimestamp(int(t), tz=timezone.utc).astimezone(tz).date())
                if d_s <= as_of_date:
                    out[d_s] = [of, hf, lf, cf, max(vf, 0.0)]
            return out
        except Exception as err:
            last_err = err
            time.sleep(0.3)
    raise RuntimeError(f"ETF fetch failed for {yahoo_sym}: {last_err}")


def fetch_all_etfs(as_of_date: str = "2026-12-18") -> dict:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    summary = {}
    for mkt, items in ETF_UNIVERSE.items():
        for code, ysym, name in items:
            cf = CACHE_DIR / f"{mkt}_{code}.json"
            if cf.exists():
                bars = json.loads(cf.read_text(encoding="utf-8"))["bars"]
                summary[code] = {"market": mkt, "name": name, "bars": len(bars), "status": "cached"}
                continue
            bars = _fetch_yahoo_etf(ysym, mkt, as_of_date)
            cf.write_text(json.dumps({"market": mkt, "code": code, "yahoo": ysym, "name": name, "bars": bars}, ensure_ascii=False), encoding="utf-8")
            summary[code] = {"market": mkt, "name": name, "bars": len(bars), "status": "fetched"}
            print(f"  Fetched {mkt}:{code} ({name}) -> {len(bars)} days", flush=True)
    return summary


def simulate_etf_allocation(
    dates: List[str],
    opens: np.ndarray,
    closes: np.ndarray,
    target_weights: np.ndarray,
    start_date: str,
    end_date: str,
    rt_cost: float,
    cost_mult: float = 1.0,
    initial_cash: float = 100.0,
) -> dict:
    """Strictly causal daily ETF portfolio simulator.

    `target_weights[t, k]` computed at day `t` CLOSE -> rebalanced at day `t + 1` OPEN!
    Applies one-way cost = (rt_cost / 2) * cost_mult per unit turnover at rebalance open.
    """
    idxs = [i for i, d in enumerate(dates) if start_date <= d <= end_date]
    if len(idxs) < 2:
        raise ValueError("Insufficient dates in window")
    k_len = opens.shape[1]
    one_way = (rt_cost / 2.0) * cost_mult

    eq = np.zeros(len(idxs), dtype=np.float64)
    cur_eq = initial_cash
    cur_w = np.zeros(k_len, dtype=np.float64)
    total_turnover = 0.0
    n_rebal = 0

    for step, day_i in enumerate(idxs):
        # 1. Mark-to-market overnight gap from prev close to today open (if step > 0)
        if step > 0:
            prev_i = idxs[step - 1]
            # Overnight return on held weights
            ov_r = np.where(
                np.isfinite(opens[day_i]) & np.isfinite(closes[prev_i]) & (closes[prev_i] > 0),
                opens[day_i] / closes[prev_i] - 1.0,
                0.0,
            )
            port_ov = float(np.sum(cur_w * ov_r))
            cur_eq *= (1.0 + port_ov)
            # Drift weights after overnight move
            if cur_eq > 0:
                cur_w = cur_w * (1.0 + ov_r) / max(1.0 + port_ov, 1e-9)

        # 2. Rebalance at day_i OPEN toward target_weights[day_i - 1]
        desired = target_weights[day_i - 1] if day_i > 0 else np.zeros(k_len)
        desired = np.where(np.isfinite(opens[day_i]) & (opens[day_i] > 0) & np.isfinite(desired), desired, 0.0)
        turnover = float(np.sum(np.abs(desired - cur_w)))
        if turnover > 0.02:
            cur_eq *= max(1.0 - turnover * one_way, 0.0)
            cur_w = desired.copy()
            total_turnover += turnover
            n_rebal += 1

        # 3. Intraday move from today open to today close
        id_r = np.where(
            np.isfinite(closes[day_i]) & np.isfinite(opens[day_i]) & (opens[day_i] > 0),
            closes[day_i] / opens[day_i] - 1.0,
            0.0,
        )
        port_id = float(np.sum(cur_w * id_r))
        cur_eq *= (1.0 + port_id)
        if cur_eq > 0:
            cur_w = cur_w * (1.0 + id_r) / max(1.0 + port_id, 1e-9)
        eq[step] = cur_eq

    eval_dates = [dates[i] for i in idxs]
    return _curve_summary(eval_dates, eq, n_rebal, total_turnover)


def _curve_summary(dates: List[str], eq: np.ndarray, n_trades: int = 0, turnover: float = 0.0) -> dict:
    cum = float(eq[-1] / eq[0] - 1.0) * 100.0
    years = max(len(eq) / 252.0, 1e-6)
    cagr = ((eq[-1] / eq[0]) ** (1.0 / years) - 1.0) * 100.0 if eq[-1] > 0 else -100.0
    pk = np.maximum.accumulate(eq)
    dd = (pk - eq) / np.where(pk > 0, pk, 1.0)
    mdd = float(np.max(dd)) * 100.0
    rets = np.diff(eq) / np.where(eq[:-1] > 0, eq[:-1], 1.0)
    sharpe = float(np.mean(rets) / np.std(rets, ddof=1) * np.sqrt(252.0)) if len(rets) > 2 and np.std(rets, ddof=1) > 1e-12 else 0.0

    by_ym: Dict[str, float] = {}
    for d, v in zip(dates, eq):
        by_ym[d[:7]] = float(v)
    yms = sorted(by_ym.keys())
    m_ret: Dict[str, float] = {}
    prev = float(eq[0])
    for ym in yms:
        m_ret[ym] = round((by_ym[ym] / prev - 1.0) * 100.0, 2)
        prev = by_ym[ym]

    by_yr: Dict[str, float] = {}
    for ym in yms:
        by_yr[ym[:4]] = by_ym[ym]
    y_ret: Dict[str, float] = {}
    prev_y = float(eq[0])
    for y in sorted(by_yr.keys()):
        y_ret[y] = round((by_yr[y] / prev_y - 1.0) * 100.0, 2)
        prev_y = by_yr[y]

    worst_m = min(m_ret.values()) if m_ret else 0.0
    best_m = max(m_ret.values()) if m_ret else 0.0
    return {
        "dates": dates,
        "equity": eq,
        "cum_ret_pct": round(cum, 2),
        "cagr_pct": round(cagr, 2),
        "sharpe": round(sharpe, 2),
        "mdd_pct": round(mdd, 1),
        "calmar": round(cagr / max(mdd, 0.1), 2),
        "n_trades": int(n_trades),
        "turnover": round(turnover, 1),
        "worst_month_pct": round(worst_m, 1),
        "best_month_pct": round(best_m, 1),
        "monthly": m_ret,
        "yearly": y_ret,
    }


def _load_aligned_etfs(market: str, dates: List[str], codes: List[str]) -> Tuple[np.ndarray, np.ndarray]:
    t_len = len(dates)
    d2i = {d: i for i, d in enumerate(dates)}
    o = np.full((t_len, len(codes)), np.nan, dtype=np.float64)
    c = np.full((t_len, len(codes)), np.nan, dtype=np.float64)
    for k, code in enumerate(codes):
        raw = json.loads((CACHE_DIR / f"{market}_{code}.json").read_text(encoding="utf-8"))["bars"]
        for d_s, vals in raw.items():
            di = d2i.get(d_s)
            if di is not None:
                o[di, k] = float(vals[0])
                c[di, k] = float(vals[3])
    return o, c


def _rolling_sma_1d(arr: np.ndarray, win: int) -> np.ndarray:
    out = np.full_like(arr, np.nan, dtype=np.float64)
    for i in range(win - 1, len(arr)):
        sl = arr[i - win + 1 : i + 1]
        if np.all(np.isfinite(sl)):
            out[i] = float(np.mean(sl))
    return out


def _downsample(dates: List[str], eq: np.ndarray, step: int = 5) -> List[dict]:
    init = float(eq[0])
    pts = [{"d": dates[i], "r": round((float(eq[i]) / init - 1.0) * 100.0, 2)} for i in range(0, len(dates), step)]
    if (len(dates) - 1) % step != 0:
        pts.append({"d": dates[-1], "r": round((float(eq[-1]) / init - 1.0) * 100.0, 2)})
    return pts


def run_all() -> dict:
    rows: List[dict] = []
    curves: Dict[str, List[dict]] = {}
    monthly_maps: Dict[str, dict] = {}
    yearly_maps: Dict[str, dict] = {}

    def _add(cat: str, name: str, desc: str, r45: dict, r3: dict, r1: dict, s45: dict, keep_curve: bool = False) -> None:
        rows.append({
            "category": cat,
            "strategy": name,
            "desc": desc,
            "cum_4.5y_pct": r45["cum_ret_pct"],
            "cagr_4.5y_pct": r45["cagr_pct"],
            "sharpe_4.5y": r45["sharpe"],
            "mdd_4.5y_pct": r45["mdd_pct"],
            "calmar_4.5y": r45["calmar"],
            "cost1.5x_4.5y_pct": s45["cum_ret_pct"],
            "cum_3y_pct": r3["cum_ret_pct"],
            "cagr_3y_pct": r3["cagr_pct"],
            "mdd_3y_pct": r3["mdd_pct"],
            "cum_1y_pct": r1["cum_ret_pct"],
            "mdd_1y_pct": r1["mdd_pct"],
            "worst_month_pct": r45["worst_month_pct"],
            "best_month_pct": r45["best_month_pct"],
            "n_trades": r45["n_trades"],
        })
        yearly_maps[name] = r45["yearly"]
        monthly_maps[name] = r45["monthly"]
        if keep_curve:
            curves[name] = _downsample(r45["dates"], r45["equity"])

    # ============== OPTION 1: KR_M2 Spot 1x (3-slot vs 2-slot) ==============
    p_kr, meta_kr = load_expanded_kr_panel()
    f_kr, a_kr = build_features(p_kr)
    st_kr, sm4_kr, _ = classify_four_state_regime(p_kr, a_kr)
    sm_kr_noside = np.array([1.0 if s in (REGIME_BULL, REGIME_SIDEWAYS) else 0.0 for s in st_kr], dtype=float)
    ens_kr, rk_kr = build_multi_horizon_ai_ensemble(p_kr, f_kr, mode="excess")
    v2_r, _ = build_bot5_v2_scores(p_kr, f_kr, a_kr, ens_kr)
    sc_kr = np.where(np.isfinite(v2_r) & np.isfinite(ens_kr) & (ens_kr > 0.0), 0.55 * rk_kr + 0.45 * v2_r, np.nan)
    m_158 = np.array([meta_kr[s]["tier"] == "대형우량주" for s in p_kr.symbols])

    pol_2 = ExitPolicy("kr_m2_2slot", stop_loss_pct=0.07, trailing_stop_pct=0.11, trailing_activate_pct=0.06, exit_below_ma20_after_days=15, max_hold_days=60, max_positions=2)
    kr_spot_curves: Dict[str, dict] = {}
    for name, desc, pol, sm_u in [
        ("1번기준_KR_M2_3슬롯(안정챔피언)", "국내 대형158 바닥V2 · 3슬롯(33%) · 횡보50%/하락0%", POL_CONC_3, sm4_kr),
        ("1번옵션A_KR_M2_2슬롯(횡보50/하락0)", "국내 대형158 바닥V2 · 2슬롯(50%) · 횡보50%/하락0%", pol_2, sm4_kr),
        ("1번옵션B_KR_M2_2슬롯(하락장만휴식)", "국내 대형158 바닥V2 · 2슬롯(50%) · 횡보도100%/하락0%", pol_2, sm_kr_noside),
    ]:
        r45_bt = run_backtest(p_kr, sc_kr, a_kr["ma20"], pol, "2022-07-01", "2026-12-18", name, cost_mult=1.0, allowed_symbols=m_158, size_mult_by_day=sm_u)
        s45_bt = run_backtest(p_kr, sc_kr, a_kr["ma20"], pol, "2022-07-01", "2026-12-18", name, cost_mult=1.5, allowed_symbols=m_158, size_mult_by_day=sm_u)
        r3_bt = run_backtest(p_kr, sc_kr, a_kr["ma20"], pol, "2023-12-19", "2026-12-18", name, cost_mult=1.0, allowed_symbols=m_158, size_mult_by_day=sm_u)
        r1_bt = run_backtest(p_kr, sc_kr, a_kr["ma20"], pol, "2025-12-19", "2026-12-18", name, cost_mult=1.0, allowed_symbols=m_158, size_mult_by_day=sm_u)
        c45 = _curve_summary(r45_bt.dates, r45_bt.equity, len(r45_bt.trades))
        cs45 = _curve_summary(s45_bt.dates, s45_bt.equity, len(s45_bt.trades))
        c3 = _curve_summary(r3_bt.dates, r3_bt.equity, len(r3_bt.trades))
        c1 = _curve_summary(r1_bt.dates, r1_bt.equity, len(r1_bt.trades))
        _add("1번: 국내현물(1배)", name, desc, c45, c3, c1, cs45, keep_curve=True)
        kr_spot_curves[name] = c45

    # ============== OPTION 2A: KR Leveraged ETFs (122630, 233740) ==============
    kr_codes = ["122630", "233740"]
    kr_o, kr_c = _load_aligned_etfs("KR", p_kr.dates, kr_codes)
    kr_ma20 = np.column_stack([_rolling_sma_1d(kr_c[:, k], 20) for k in range(2)])
    kr_ret20 = np.full_like(kr_c, np.nan)
    kr_ret20[20:] = kr_c[20:] / kr_c[:-20] - 1.0

    def _eval_etf_strat(cat, name, desc, mkt, dates, o, c, w_mat, keep=False):
        rc = ETF_RT_COST[mkt]
        r45 = simulate_etf_allocation(dates, o, c, w_mat, "2022-07-01", "2026-12-18", rc, 1.0)
        s45 = simulate_etf_allocation(dates, o, c, w_mat, "2022-07-01", "2026-12-18", rc, 1.5)
        r3 = simulate_etf_allocation(dates, o, c, w_mat, "2023-12-19", "2026-12-18", rc, 1.0)
        r1 = simulate_etf_allocation(dates, o, c, w_mat, "2025-12-19", "2026-12-18", rc, 1.0)
        _add(cat, name, desc, r45, r3, r1, s45, keep_curve=keep)
        return r45

    # KR Leveraged B&H, 4-state, Dual-Trend, Rotation
    for k, code, nm in [(0, "122630", "KODEX레버리지(2x)"), (1, "233740", "KODEX코스닥150레버리지(2x)")]:
        w_bh = np.zeros_like(kr_c); w_bh[:, k] = 1.0
        _eval_etf_strat("2번: 국내레버리지ETF", f"KR_ETF_단순보유_{nm}", f"{nm} 단순 보유 (비교기준)", "KR", p_kr.dates, kr_o, kr_c, w_bh)

        w_reg = np.zeros_like(kr_c); w_reg[:, k] = sm4_kr
        _eval_etf_strat("2번: 국내레버리지ETF", f"KR_ETF_4단계장세_{nm}", f"{nm} + 4단계 장세(강세100/횡보50/하락0)", "KR", p_kr.dates, kr_o, kr_c, w_reg)

        w_dt = np.zeros_like(kr_c)
        cond = (sm_kr_noside > 0) & np.isfinite(kr_ma20[:, k]) & (kr_c[:, k] > kr_ma20[:, k])
        w_dt[:, k] = np.where(cond, sm4_kr, 0.0)
        _eval_etf_strat("2번: 국내레버리지ETF", f"KR_ETF_이중방어(장세+20일선)_{nm}", f"{nm} + 4단계 장세 + ETF 자체 20일선 상회", "KR", p_kr.dates, kr_o, kr_c, w_dt, keep=(k == 0))

    # KR Rotation: strongest 20d among 122630 & 233740 when regime ON & > MA20
    w_kr_rot = np.zeros_like(kr_c)
    for t in range(len(p_kr.dates)):
        if sm_kr_noside[t] <= 0:
            continue
        valid = [k for k in range(2) if np.isfinite(kr_ma20[t, k]) and kr_c[t, k] > kr_ma20[t, k] and np.isfinite(kr_ret20[t, k]) and kr_ret20[t, k] > 0]
        if valid:
            best_k = max(valid, key=lambda k: kr_ret20[t, k])
            w_kr_rot[t, best_k] = sm_kr_noside[t]
    _eval_etf_strat("2번: 국내레버리지ETF", "KR_ETF_모멘텀로테이션(코스피2x/코스닥2x)", "강세·횡보장 최강 1종 100% 집중 + 20일선 이탈/하락장 현금", "KR", p_kr.dates, kr_o, kr_c, w_kr_rot, keep=True)

    # ============== OPTION 2B: US Leveraged ETFs (SSO, UPRO, QLD, TQQQ, USD, SOXL) ==============
    p_us, _ = load_expanded_us_panel()
    _, a_us = build_features(p_us)
    st_us, sm4_us, _ = classify_four_state_regime(p_us, a_us)
    sm_us_noside = np.array([1.0 if s in (REGIME_BULL, REGIME_SIDEWAYS) else 0.0 for s in st_us], dtype=float)
    us_codes = ["SSO", "UPRO", "QLD", "TQQQ", "USD", "SOXL"]
    us_o, us_c = _load_aligned_etfs("US", p_us.dates, us_codes)
    us_ma20 = np.column_stack([_rolling_sma_1d(us_c[:, k], 20) for k in range(len(us_codes))])
    us_ma50 = np.column_stack([_rolling_sma_1d(us_c[:, k], 50) for k in range(len(us_codes))])
    us_ret20 = np.full_like(us_c, np.nan)
    us_ret20[20:] = us_c[20:] / us_c[:-20] - 1.0

    for k, code in enumerate(us_codes):
        if code in ("QLD", "TQQQ", "USD", "SOXL"):
            w_bh = np.zeros_like(us_c); w_bh[:, k] = 1.0
            _eval_etf_strat("2번: 미국레버리지ETF", f"US_ETF_단순보유_{code}", f"{code} 단순 보유 (비교기준)", "US", p_us.dates, us_o, us_c, w_bh)

            w_reg = np.zeros_like(us_c); w_reg[:, k] = sm4_us
            _eval_etf_strat("2번: 미국레버리지ETF", f"US_ETF_4단계장세_{code}", f"{code} + 4단계 장세(강세100/횡보50/하락0)", "US", p_us.dates, us_o, us_c, w_reg)

            w_dt = np.zeros_like(us_c)
            cond = (sm_us_noside > 0) & np.isfinite(us_ma20[:, k]) & (us_c[:, k] > us_ma20[:, k])
            w_dt[:, k] = np.where(cond, sm_us_noside, 0.0)
            _eval_etf_strat("2번: 미국레버리지ETF", f"US_ETF_이중방어(장세+20일선)_{code}", f"{code} + 하락장 현금 + ETF 20일선 상회 시 100%", "US", p_us.dates, us_o, us_c, w_dt, keep=(code in ("TQQQ", "USD")))

    # US Leveraged Rotation Top-1 (among QLD, TQQQ, USD, SOXL, UPRO) when Regime ON & > MA20 & > MA50
    rot_pool = [1, 2, 3, 4, 5]  # UPRO, QLD, TQQQ, USD, SOXL
    w_us_rot1 = np.zeros_like(us_c)
    w_us_rot2 = np.zeros_like(us_c)
    for t in range(len(p_us.dates)):
        if sm_us_noside[t] <= 0:
            continue
        valid = [k for k in rot_pool if np.isfinite(us_ma20[t, k]) and us_c[t, k] > us_ma20[t, k] and np.isfinite(us_ret20[t, k]) and us_ret20[t, k] > 0]
        if valid:
            valid.sort(key=lambda k: -us_ret20[t, k])
            w_us_rot1[t, valid[0]] = sm_us_noside[t]
            picks = valid[:2]
            for pk_k in picks:
                w_us_rot2[t, pk_k] = sm_us_noside[t] / float(len(picks))
    r_us_rot1 = _eval_etf_strat("2번: 미국레버리지ETF", "US_ETF_로테이션_최강1종(100%)", "UPRO·QLD·TQQQ·USD·SOXL 중 20일 최강 1종 100% + 하락장/20일선 이탈 현금", "US", p_us.dates, us_o, us_c, w_us_rot1, keep=True)
    r_us_rot2 = _eval_etf_strat("2번: 미국레버리지ETF", "US_ETF_로테이션_상위2종(50%씩)", "UPRO·QLD·TQQQ·USD·SOXL 중 20일 상위 2종 50%씩 + 하락장/20일선 이탈 현금", "US", p_us.dates, us_o, us_c, w_us_rot2, keep=True)

    # ============== GLOBAL HYBRID: KR_M2 (50%) + US Leveraged Rotation Top-2 (50%) ==============
    # Align on common calendar dates
    kr_c0 = kr_spot_curves["1번기준_KR_M2_3슬롯(안정챔피언)"]
    kr_b = kr_spot_curves["1번옵션B_KR_M2_2슬롯(하락장만휴식)"]
    us_map = {d: v / r_us_rot2["equity"][0] for d, v in zip(r_us_rot2["dates"], r_us_rot2["equity"])}
    for h_name, kr_leg, desc in [
        ("글로벌결합_안정(KR_M2_3슬롯50 + US레버리지2종50)", kr_c0, "국내 현물 KR_M2 3슬롯 50% + 미국 레버리지 로테이션 2종 50%"),
        ("글로벌결합_공격(KR_M2_2슬롯50 + US레버리지2종50)", kr_b, "국내 현물 KR_M2 2슬롯(하락만휴식) 50% + 미국 레버리지 로테이션 2종 50%"),
    ]:
        h_dates, h_eq = [], []
        last_us = 1.0
        kr_init = kr_leg["equity"][0]
        for d, kv in zip(kr_leg["dates"], kr_leg["equity"]):
            if d in us_map:
                last_us = us_map[d]
            h_dates.append(d)
            h_eq.append(100.0 * (0.50 * (kv / kr_init) + 0.50 * last_us))
        h_arr = np.array(h_eq, dtype=np.float64)
        c45 = _curve_summary(h_dates, h_arr)
        i3 = next(i for i, d in enumerate(h_dates) if d >= "2023-12-19")
        i1 = next(i for i, d in enumerate(h_dates) if d >= "2025-12-19")
        c3 = _curve_summary(h_dates[i3:], h_arr[i3:])
        c1 = _curve_summary(h_dates[i1:], h_arr[i1:])
        _add("3번: 글로벌결합", h_name, desc, c45, c3, c1, c45, keep_curve=True)

    payload = {"rows": rows, "curves": curves, "yearly": yearly_maps, "monthly": monthly_maps}
    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_STUDY_DIR / "leverage_study.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    with (OUT_REPORT_DIR / "leverage_comparison.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    _write_outputs(payload)
    return payload


def _write_outputs(payload: dict) -> None:
    rows = payload["rows"]
    yr_maps = payload["yearly"]
    md = [
        "# 1번(현물 2슬롯 집중) vs 2번(한·미 2~3배 레버리지 ETF + 4단계 장세 방어) 4.5년 백테스트 보고서",
        "",
        "- 기간: 전체 4.5년 (`2022-07-01 ~ 2026-12-18`), 최근 3년, 최근 1년",
        "- 원칙: 엄격 무누수(t일 종가 신호 → t+1일 시가 리밸런싱), 거래비용(KR 주식 0.33%, ETF 0.13%) 및 1.5배 스트레스 반영, **오프라인 연구 전용(실거래/신용/레버리지 활성화 없음, 미래 수익 보장 불가)**",
        "",
        "## 전체 비교표 (4.5년 · 3년 · 1년)",
        "| 구분 | 전략 | 4.5년 누적 | 연복리(CAGR) | 샤프 | **MDD** | 칼마 | 비용1.5x | 3년 누적(CAGR) | 1년 누적 | 최악월 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        md.append(
            f"| {r['category']} | **{r['strategy']}** | {r['cum_4.5y_pct']:+.1f}% | **{r['cagr_4.5y_pct']:+.1f}%** | "
            f"{r['sharpe_4.5y']:.2f} | **-{r['mdd_4.5y_pct']:.1f}%** | {r['calmar_4.5y']:.2f} | "
            f"{r['cost1.5x_4.5y_pct']:+.1f}% | {r['cum_3y_pct']:+.1f}% ({r['cagr_3y_pct']:+.1f}%) | "
            f"{r['cum_1y_pct']:+.1f}% | {r['worst_month_pct']:+.1f}% |"
        )
    md.append("\n## 연도별 수익률 분해 (`2022(하) ~ 2026`)")
    md.append("| 전략 | 2022(하) | 2023 | 2024 | 2025 | 2026 |")
    md.append("|---|---:|---:|---:|---:|---:|")
    for r in rows:
        ym = yr_maps[r["strategy"]]
        vals = [f"{ym.get(y, 0.0):+.1f}%" for y in ("2022", "2023", "2024", "2025", "2026")]
        md.append(f"| **{r['strategy']}** | " + " | ".join(vals) + " |")
    (OUT_REPORT_DIR / "analysis.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    # Interactive HTML Dashboard
    p_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>1번(현물 2슬롯) vs 2번(레버리지 ETF+장세방어) 백테스트 대시보드</title>
<style>
  body {{ margin:0; padding:22px; background:#0b1020; color:#e6ecff; font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo",sans-serif; }}
  .wrap {{ max-width:1420px; margin:0 auto; }}
  .top {{ display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin-bottom:14px; }}
  .nav a {{ color:#e6ecff; text-decoration:none; background:#131a2e; border:1px solid #263252; padding:6px 12px; border-radius:8px; font-size:12px; margin-left:6px; }}
  .card {{ background:#131a2e; border:1px solid #263252; border-radius:12px; padding:16px; margin-bottom:16px; }}
  .sub {{ color:#93a3c7; font-size:12.5px; }}
  svg.chart {{ width:100%; height:340px; background:#0d1426; border:1px solid #263252; border-radius:10px; display:block; }}
  .legend {{ display:flex; flex-wrap:wrap; gap:10px; margin-bottom:10px; font-size:12px; }}
  .leg {{ display:inline-flex; align-items:center; gap:5px; }}
  .dot {{ width:12px; height:4px; border-radius:2px; display:inline-block; }}
  .tw {{ overflow-x:auto; }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
  th, td {{ padding:8px; border-bottom:1px solid #263252; text-align:left; }}
  td.num, th.num {{ text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }}
  th {{ color:#93a3c7; background:#19223c; white-space:nowrap; }}
  .pos {{ color:#4ade80; font-weight:600; }} .neg {{ color:#f87171; font-weight:600; }}
  tr.hi {{ background:rgba(34,197,94,0.08); }}
  .seg {{ display:inline-flex; gap:4px; background:#19223c; border:1px solid #263252; border-radius:8px; padding:3px; margin-bottom:12px; }}
  .seg button {{ background:transparent; border:none; color:#93a3c7; padding:6px 12px; border-radius:6px; cursor:pointer; font-size:12.5px; font-weight:600; }}
  .seg button.active {{ background:#3b82f6; color:#fff; }}
</style></head><body><div class="wrap">
  <div class="top">
    <div><h1 style="margin:0;font-size:21px;">1번(현물 2슬롯 집중) vs 2번(한·미 레버리지 ETF + 장세방어) 4.5년 검증</h1>
    <div class="sub">수익률 상한과 MDD(최대낙폭) 대가의 정직한 비교 · 오프라인 연구 전용(실거래/신용 잠금)</div></div>
    <div class="nav"><a href="../2026-12-20-jev-champion/index.html">챔피언 대시보드</a><a href="../2026-12-20-jev-champion/paper-dashboard.html">PAPER 4계좌</a></div>
  </div>
  <div class="card">
    <h2 style="margin:0 0 8px;font-size:16px;">핵심 전략 4.5년 누적 수익률 곡선 비교</h2>
    <div class="legend" id="legBox"></div>
    <svg class="chart" id="eqSvg" viewBox="0 0 1100 340" preserveAspectRatio="none"></svg>
  </div>
  <div class="card">
    <h2 style="margin:0 0 10px;font-size:16px;">전체 전략 비교표 (4.5년 · 3년 · 1년)</h2>
    <div class="seg" id="catSeg">
      <button data-c="ALL" class="active">전체</button>
      <button data-c="1번: 국내현물(1배)">1번: 국내현물</button>
      <button data-c="2번: 국내레버리지ETF">2번: 국내레버리지ETF</button>
      <button data-c="2번: 미국레버리지ETF">2번: 미국레버리지ETF</button>
      <button data-c="3번: 글로벌결합">3번: 글로벌결합</button>
    </div>
    <div class="tw"><table><thead><tr>
      <th>구분</th><th>전략</th><th class="num">4.5년 누적</th><th class="num">연복리(CAGR)</th><th class="num">샤프</th><th class="num">MDD</th><th class="num">칼마</th><th class="num">비용1.5x</th><th class="num">3년 누적</th><th class="num">1년 누적</th><th class="num">최악월</th>
    </tr></thead><tbody id="tblBody"></tbody></table></div>
  </div>
</div><script>
const D = {p_json};
const PAL = ['#22c55e','#f59e0b','#38bdf8','#a855f7','#fb7185','#2dd4bf','#facc15','#e879f9','#60a5fa'];
let curCat = 'ALL';

function draw() {{
  const cm = D['curves'];
  const keys = Object.keys(cm);
  let minY = 0, maxY = 50;
  keys.forEach(function(k) {{
    cm[k].forEach(function(p) {{ if (p['r'] < minY) minY = p['r']; if (p['r'] > maxY) maxY = p['r']; }});
  }});
  const pad = Math.max((maxY - minY) * 0.08, 10);
  minY -= pad; maxY += pad;
  const W = 1100, H = 340, L = 62, R = 18, T = 18, B = 28;
  const xOf = function(i, n) {{ return L + (i / Math.max(n - 1, 1)) * (W - L - R); }};
  const yOf = function(v) {{ return T + (1 - (v - minY) / Math.max(maxY - minY, 1)) * (H - T - B); }};
  let s = '';
  for (let g = 0; g <= 4; g++) {{
    const v = minY + (maxY - minY) * (g / 4);
    const y = yOf(v);
    s += '<line x1="' + L + '" y1="' + y + '" x2="' + (W - R) + '" y2="' + y + '" stroke="#1e293b"/>';
    s += '<text x="' + (L - 6) + '" y="' + (y + 4) + '" fill="#93a3c7" font-size="11" text-anchor="end">' + v.toFixed(0) + '%</text>';
  }}
  let lg = '';
  keys.forEach(function(k, idx) {{
    const pts = cm[k];
    const col = PAL[idx % PAL.length];
    const dStr = pts.map(function(p, i) {{ return (i === 0 ? 'M' : 'L') + xOf(i, pts.length).toFixed(1) + ',' + yOf(p['r']).toFixed(1); }}).join(' ');
    s += '<path d="' + dStr + '" fill="none" stroke="' + col + '" stroke-width="2.2"/>';
    const lastR = pts[pts.length - 1]['r'];
    lg += '<span class="leg"><span class="dot" style="background:' + col + ';"></span>' + k + ' (' + (lastR > 0 ? '+' : '') + lastR.toFixed(0) + '%)</span>';
  }});
  const ref = cm[keys[0]] || [];
  [0, 0.25, 0.5, 0.75, 1].forEach(function(f) {{
    const i = Math.min(ref.length - 1, Math.round(f * (ref.length - 1)));
    s += '<text x="' + xOf(i, ref.length) + '" y="' + (H - 8) + '" fill="#93a3c7" font-size="11" text-anchor="middle">' + ref[i]['d'] + '</text>';
  }});
  document.getElementById('eqSvg').innerHTML = s;
  document.getElementById('legBox').innerHTML = lg;
}}

function renderTbl() {{
  const tb = document.getElementById('tblBody');
  tb.innerHTML = '';
  const rows = D['rows'].filter(function(r) {{ return curCat === 'ALL' || r['category'] === curCat; }});
  rows.forEach(function(r) {{
    const tr = document.createElement('tr');
    if (r['cagr_4.5y_pct'] >= 45 && r['mdd_4.5y_pct'] <= 45) tr.className = 'hi';
    const f = function(v) {{ return (v > 0 ? '+' : '') + Number(v).toFixed(1) + '%'; }};
    const c = function(v) {{ return v > 0 ? 'pos' : (v < 0 ? 'neg' : ''); }};
    tr.innerHTML =
      '<td>' + r['category'] + '</td>' +
      '<td><strong>' + r['strategy'] + '</strong><div class="sub">' + r['desc'] + '</div></td>' +
      '<td class="num ' + c(r['cum_4.5y_pct']) + '">' + f(r['cum_4.5y_pct']) + '</td>' +
      '<td class="num ' + c(r['cagr_4.5y_pct']) + '">' + f(r['cagr_4.5y_pct']) + '</td>' +
      '<td class="num">' + Number(r['sharpe_4.5y']).toFixed(2) + '</td>' +
      '<td class="num neg">-' + Number(r['mdd_4.5y_pct']).toFixed(1) + '%</td>' +
      '<td class="num">' + Number(r['calmar_4.5y']).toFixed(2) + '</td>' +
      '<td class="num ' + c(r['cost1.5x_4.5y_pct']) + '">' + f(r['cost1.5x_4.5y_pct']) + '</td>' +
      '<td class="num ' + c(r['cum_3y_pct']) + '">' + f(r['cum_3y_pct']) + '</td>' +
      '<td class="num ' + c(r['cum_1y_pct']) + '">' + f(r['cum_1y_pct']) + '</td>' +
      '<td class="num neg">' + f(r['worst_month_pct']) + '</td>';
    tb.appendChild(tr);
  }});
}}

document.querySelectorAll('#catSeg button').forEach(function(b) {{
  b.addEventListener('click', function() {{
    document.querySelectorAll('#catSeg button').forEach(function(x) {{ x.classList.remove('active'); }});
    b.classList.add('active');
    curCat = b.getAttribute('data-c');
    renderTbl();
  }});
}});
draw();
renderTbl();
</script></body></html>"""
    (OUT_REPORT_DIR / "index.html").write_text(html, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Option 1 & Option 2 Leveraged ETF Study (PAPER ONLY)")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if args.fetch:
        print("ETF Fetch:", fetch_all_etfs())
    if args.run or not args.fetch:
        out = run_all()
        print("\n=== OPTION 1 & OPTION 2 SUMMARY (4.5y / 3y / 1y) ===")
        for r in out["rows"]:
            print(
                f"{r['category']:16s} | {r['strategy']:44s} | 4.5y={r['cum_4.5y_pct']:+7.1f}% (CAGR {r['cagr_4.5y_pct']:+5.1f}%) "
                f"| sh={r['sharpe_4.5y']:.2f} | mdd=-{r['mdd_4.5y_pct']:4.1f}% | cal={r['calmar_4.5y']:4.2f} "
                f"| 3y={r['cum_3y_pct']:+7.1f}% | 1y={r['cum_1y_pct']:+6.1f}% | worstM={r['worst_month_pct']:+5.1f}%"
            )


if __name__ == "__main__":
    main()
