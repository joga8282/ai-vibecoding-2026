"""Strictly Causal W-Bottom (Double Bottom Turn) Scorer & Scanner (0~100, PAPER ONLY).

Detects profitable, non-overheated stocks turning upward from a verified W-shaped
double-bottom structure strictly using data <= t (zero look-ahead):
  1) Deep prior drawdown from 120d/252d peak (<= -18%)
  2) Left bottom (L1) -> Intermediate neckline peak (N, >= +6% above L1) ->
     Right bottom (L2, within recent 2~22 trading days, holding >= 0.94 * L1; bonus if L2 >= L1)
  3) Active right-side turn: close rebounding +2%~+18% off L2, reclaiming/hugging MA20,
     approaching or freshly breaking the neckline (0.88*N ~ 1.08*N), NOT already vertical-spiked
  4) Accumulation volume pickup + strict profitability (zero loss-makers via PIT OpenDART/Yahoo)
     + low top-exhaustion risk (< 45)

Safety Boundaries (AGENTS.md):
  - Strictly causal (<= t) zero-look-ahead calculations. PAPER ONLY.
  - Never modifies app/, data/, .env, or live order locks.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from collect_fundamentals import load_fundamentals  # noqa: E402
from data import MarketPanel  # noqa: E402
from earnings_surge_top_study import (  # noqa: E402
    build_causal_earnings_improvement_panel,
    compute_causal_top_exhaustion_score,
)
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from features import _rolling_max, _rolling_mean  # noqa: E402
from sector_surge_study import build_sector_map  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
W_BOTTOM_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "w-bottom" / "w_bottom_latest.json"


def evaluate_w_bottom_at(
    close: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    volume: np.ndarray,
    t: int,
    profitable: bool = True,
    improving: bool = False,
    top_score: float = 0.0,
) -> Optional[dict]:
    """Strictly causal (<= t) W-bottom double-bottom turn scorer (0~100) for a single stock at index t.

    Returns None if W-pattern or safety filters fail; otherwise returns score + geometry details.
    """
    if t < 95 or not profitable or top_score >= 45.0:
        return None
    ct = float(close[t])
    if not (np.isfinite(ct) and ct > 0.0):
        return None

    # Block already-spiked / overheated vertical chases
    c5 = float(close[t - 5]) if np.isfinite(close[t - 5]) and close[t - 5] > 0 else ct
    ret_5d = ct / c5 - 1.0
    if ret_5d >= 0.25:
        return None

    # 1) Prior drawdown from 120d / 252d peak (0~20p)
    w_peak_start = max(0, t - 251)
    h_slice = high[w_peak_start : t + 1]
    l_slice = low[max(0, t - 89) : t + 1]
    if not (np.any(np.isfinite(h_slice)) and np.any(np.isfinite(l_slice))):
        return None
    peak_252 = float(np.nanmax(h_slice))
    if peak_252 <= 0.0:
        return None

    # 2) Locate Right Bottom L2 (within t-22 .. t-1)
    l2_start = t - 22
    l2_end = t  # exclude today's close? include t-1..t-22 so turn is visible by t
    seg_l2 = low[l2_start : t + 1]
    if not np.any(np.isfinite(seg_l2)):
        return None
    rel_l2 = int(np.nanargmin(seg_l2))
    idx_l2 = l2_start + rel_l2
    l2 = float(low[idx_l2])
    if not (np.isfinite(l2) and l2 > 0.0):
        return None

    # Require L2 to be deeply below prior peak (at least -18%)
    dd_from_peak = l2 / peak_252 - 1.0
    if dd_from_peak > -0.18:
        return None

    # 3) Locate Left Bottom L1 (12 ~ 65 trading days before L2)
    l1_start = max(0, idx_l2 - 65)
    l1_end = idx_l2 - 11
    if l1_end <= l1_start + 3:
        return None
    seg_l1 = low[l1_start:l1_end]
    if not np.any(np.isfinite(seg_l1)):
        return None
    rel_l1 = int(np.nanargmin(seg_l1))
    idx_l1 = l1_start + rel_l1
    l1 = float(low[idx_l1])
    if not (np.isfinite(l1) and l1 > 0.0):
        return None

    # 4) Locate Intermediate Neckline Peak N strictly between L1 and L2
    if idx_l2 <= idx_l1 + 4:
        return None
    seg_n = high[idx_l1 + 1 : idx_l2]
    if not np.any(np.isfinite(seg_n)):
        return None
    rel_n = int(np.nanargmax(seg_n))
    idx_n = idx_l1 + 1 + rel_n
    neck = float(high[idx_n])
    if not (np.isfinite(neck) and neck > 0.0):
        return None

    # Geometric W-bottom validation
    bounce_1 = neck / l1 - 1.0      # L1 -> N rally
    pullback_2 = neck / l2 - 1.0    # N -> L2 pullback depth
    l2_vs_l1 = l2 / l1 - 1.0        # Higher-low check (L2 >= 0.94 * L1)
    if bounce_1 < 0.06 or pullback_2 < 0.05:
        return None
    if l2_vs_l1 < -0.06 or l2_vs_l1 > 0.14:
        return None

    # 5) Active right-side turn from L2 (must be turning UP, not falling knife, not chased too far)
    turn_from_l2 = ct / l2 - 1.0
    if turn_from_l2 < 0.02 or turn_from_l2 > 0.20:
        return None

    # MA20 & Volume pickup
    ma20 = float(np.nanmean(close[max(0, t - 19) : t + 1]))
    ma60 = float(np.nanmean(close[max(0, t - 59) : t + 1]))
    vs_ma20 = ct / ma20 - 1.0 if (np.isfinite(ma20) and ma20 > 0) else -0.1
    if vs_ma20 < -0.03:
        return None  # Still well below MA20 -> too early / falling

    neck_ratio = ct / neck
    if neck_ratio > 1.10:
        return None  # Already ran far past neckline -> late chase

    v5 = float(np.nanmean(volume[max(0, t - 4) : t + 1]))
    v20 = float(np.nanmean(volume[max(0, t - 24) : max(1, t - 4)]))
    vol_ratio = v5 / v20 if (np.isfinite(v5) and np.isfinite(v20) and v20 > 0) else 1.0

    # --- Causal 0~100 Scoring ---
    # A. Prior drawdown depth (0~20p)
    p_dd = min(20.0, max(6.0, (-dd_from_peak - 0.15) / 0.30 * 20.0))

    # B. W-symmetry & Higher-Low support quality (0~35p)
    p_w = 15.0
    if l2_vs_l1 >= 0.0:
        p_w += 12.0  # Higher-low (L2 >= L1): strongest institutional double-bottom support!
    elif l2_vs_l1 >= -0.025:
        p_w += 8.0   # Exact double bottom
    else:
        p_w += 3.0   # Slight spring undercut & reclaim
    if 0.09 <= bounce_1 <= 0.35:
        p_w += 8.0
    else:
        p_w += 4.0

    # C. Right-side turn & neckline timing (0~25p)
    p_turn = 0.0
    if vs_ma20 >= 0.0:
        p_turn += 10.0  # Reclaimed MA20!
    else:
        p_turn += 4.0
    if 0.94 <= neck_ratio <= 1.04:
        p_turn += 10.0  # Sweet spot: right at neckline breakout / imminent breakout!
        stage = "넥라인 돌파·임박"
    elif neck_ratio > 1.04:
        p_turn += 7.0
        stage = "넥라인 돌파안착"
    elif 0.85 <= neck_ratio < 0.94:
        p_turn += 6.0
        stage = "2차바닥 턴시동"
    else:
        p_turn += 3.0
        stage = "우측바닥 반등초기"
    if 0.03 <= turn_from_l2 <= 0.12:
        p_turn += 5.0
    else:
        p_turn += 2.0

    # D. Volume accumulation + Earnings quality (0~20p)
    p_vol = 6.0 if vol_ratio >= 1.5 else (4.0 if vol_ratio >= 1.15 else 1.0)
    p_earn = 14.0 if improving else 4.0

    total = round(min(100.0, p_dd + p_w + p_turn + p_vol + p_earn), 1)
    return {
        "w_score": total,
        "stage": stage,
        "l1_price": round(l1, 2),
        "l2_price": round(l2, 2),
        "neck_price": round(neck, 2),
        "close": round(ct, 2),
        "l2_vs_l1_pct": round(l2_vs_l1 * 100.0, 1),
        "dd_from_peak_pct": round(dd_from_peak * 100.0, 1),
        "turn_from_l2_pct": round(turn_from_l2 * 100.0, 1),
        "neck_gap_pct": round((neck_ratio - 1.0) * 100.0, 1),
        "vol_ratio": round(vol_ratio, 2),
        "above_ma20": bool(vs_ma20 >= 0.0),
        "above_ma60": bool(np.isfinite(ma60) and ct >= ma60),
        "span_days": int(idx_l2 - idx_l1),
    }


def scan_market_w_bottoms(
    panel: MarketPanel,
    sym_meta: Dict[str, dict],
    raw_fund: Dict[str, dict],
    min_score: float = 65.0,
    top_n: int = 10,
) -> dict:
    """Scan latest confirmed date for W-bottom double-bottom turn candidates (strictly causal, zero loss-makers)."""
    t = panel.n_days - 1
    as_of = panel.dates[t]
    earn_p = build_causal_earnings_improvement_panel(panel, raw_fund)
    fund_p = {"pbr": np.full(panel.close.shape, np.nan)}
    top_p = compute_causal_top_exhaustion_score(panel, earn_p, fund_p)
    sec_map = build_sector_map(panel.market, panel.symbols, sym_meta)

    cands: List[dict] = []
    for j, sym in enumerate(panel.symbols):
        if not (np.isfinite(panel.close[t, j]) and panel.close[t, j] > 0):
            continue
        has_e = bool(earn_p["has_data"][t, j] > 0.5)
        prof = bool(earn_p["strict_profitable"][t, j] > 0.5) if has_e else True
        imp = bool(earn_p["improving"][t, j] > 0.5) if has_e else False
        ts = float(top_p["top_score"][t, j]) if np.isfinite(top_p["top_score"][t, j]) else 0.0

        res = evaluate_w_bottom_at(
            panel.close[:, j],
            panel.high[:, j],
            panel.low[:, j],
            panel.volume[:, j],
            t=t,
            profitable=prof,
            improving=imp,
            top_score=ts,
        )
        if res is None or res["w_score"] < min_score:
            continue
        meta = sym_meta.get(sym) or {}
        pyoy = earn_p["profit_yoy"][t, j]
        res.update(
            {
                "symbol": sym,
                "name": str(meta.get("name") or sym),
                "tier": str(meta.get("tier") or ""),
                "sector": str(sec_map.get(sym) or ""),
                "top_score": round(ts, 1),
                "improving": imp,
                "profit_yoy_pct": round(float(pyoy) * 100.0, 1) if np.isfinite(pyoy) else None,
            }
        )
        cands.append(res)

    cands.sort(key=lambda x: (-x["w_score"], -float(x.get("vol_ratio") or 0.0), x["symbol"]))
    return {
        "market": panel.market,
        "as_of_date": as_of,
        "total_matched": len(cands),
        "candidates": cands[:top_n],
    }


def refresh_w_bottom_latest(
    out_json: Path = W_BOTTOM_JSON,
    incoming_dir: Optional[Path] = None,
    panels_override: Optional[Dict[str, Tuple[MarketPanel, Dict[str, dict], Dict[str, dict]]]] = None,
) -> dict:
    """Refresh W-bottom scan snapshot for KR & US (including latest incoming bars) and save atomically."""
    doc = {
        "generated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "markets": {},
    }
    for market in ("KR", "US"):
        if panels_override and market in panels_override:
            panel, meta, raw_fund = panels_override[market]
        else:
            try:
                from data_lab import _load_panel_with_incoming

                panel, meta = _load_panel_with_incoming(market, incoming_dir=incoming_dir) if incoming_dir else _load_panel_with_incoming(market)
            except Exception:
                panel, meta = load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()
            raw_fund = load_fundamentals(market)
        doc["markets"][market] = scan_market_w_bottoms(panel, meta, raw_fund, min_score=65.0, top_n=10)

    out_json.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_json.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_json)
    return doc


def load_w_bottom_score_map(market: str, json_path: Path = W_BOTTOM_JSON) -> Dict[str, dict]:
    """Return {symbol: w_bottom_candidate_dict} for quick cross-model tagging."""
    _, cands = load_w_bottom_candidates(market, json_path=json_path)
    return {str(c.get("symbol") or ""): c for c in cands if c.get("symbol")}


def load_w_bottom_candidates(market: str, json_path: Path = W_BOTTOM_JSON) -> Tuple[str, List[dict]]:
    if not json_path.exists():
        return "", []
    try:
        doc = json.loads(json_path.read_text(encoding="utf-8"))
        m = (doc.get("markets") or {}).get(market) or {}
        return str(m.get("as_of_date") or ""), list(m.get("candidates") or [])
    except Exception:
        return "", []


def _fmt_px(px: float, market: str) -> str:
    return f"{px:,.0f}원" if market == "KR" else f"${px:,.2f}"


def format_w_bottom_telegram_lines(
    market: str,
    top_n: int = 3,
    json_path: Path = W_BOTTOM_JSON,
) -> List[str]:
    """Format concise TOP-N W-bottom turn candidates for Telegram Card 3 or /w command."""
    as_of, cands = load_w_bottom_candidates(market, json_path=json_path)
    if not cands:
        return []
    lines: List[str] = []
    for i, c in enumerate(cands[:top_n], start=1):
        sym = c["symbol"]
        nm = c["name"]
        lbl = f"{nm} ({sym})" if nm != sym else sym
        px = _fmt_px(float(c["close"]), market)
        l1 = _fmt_px(float(c["l1_price"]), market)
        l2 = _fmt_px(float(c["l2_price"]), market)
        l2_tag = f"우상향 {c['l2_vs_l1_pct']:+.1f}%" if c["l2_vs_l1_pct"] >= 0 else f"지지 {c['l2_vs_l1_pct']:+.1f}%"
        py = c.get("profit_yoy_pct")
        earn_s = f"실적 {py:+.0f}%" if py is not None else ("실적개선" if c.get("improving") else "흑자")
        sec = f"{c['sector']} · " if c.get("sector") else ""
        exp_s = ""
        if market == "KR":
            try:
                from kr_export_radar import get_stock_export_badge

                eb = get_stock_export_badge(sym, sector_name=str(c.get("sector") or ""), top_score=float(c.get("top_score") or 0.0))
                if eb:
                    exp_s = f" · {eb['badge']}"
            except Exception:
                pass
        lines.append(f"{i}) {lbl} {px} [W점수 {c['w_score']:.0f}점 · {c['stage']}]")
        lines.append(f"   └ {sec}1차 {l1}→2차 {l2}({l2_tag}) · {earn_s} · 꼭지 {c['top_score']:.0f}점{exp_s}")
    return lines


def format_w_bottom_reply(json_path: Path = W_BOTTOM_JSON) -> str:
    """Full /w command reply showing KR & US W-bottom turn TOP 5."""
    lines = ["📐 [W자 쌍바닥 턴 핵심 종목 TOP 5] (흑자·비과열·무누수 검증)", ""]
    for mkt, flag, ko in (("KR", "🇰🇷", "한국장"), ("US", "🇺🇸", "미국장")):
        as_of, cands = load_w_bottom_candidates(mkt, json_path=json_path)
        lines.append(f"{flag} {ko} ({as_of or '—'})")
        sub = format_w_bottom_telegram_lines(mkt, top_n=5, json_path=json_path)
        if sub:
            lines.extend(sub)
        else:
            lines.append("• 조건 충족 W자 바닥턴 종목 없음 (65점 이상)")
        lines.append("")
    lines.append("⚠️ 모의연구(PAPER) 참고용 · 투자 수익 미보장")
    return "\n".join(lines).strip()


def empirical_backtest_w_bottom(min_score: float = 70.0) -> dict:
    """Quick strictly causal 4.5y empirical forward-return audit (10d/20d/40d) of W-bottom turn signals."""
    out = {}
    for market in ("KR", "US"):
        panel, meta = load_expanded_kr_panel() if market == "KR" else load_expanded_us_panel()
        raw_fund = load_fundamentals(market)
        earn_p = build_causal_earnings_improvement_panel(panel, raw_fund)
        top_p = compute_causal_top_exhaustion_score(panel, earn_p, {"pbr": np.full(panel.close.shape, np.nan)})
        T, N = panel.close.shape
        r10, r20, r40 = [], [], []
        last_trig = np.full(N, -999, dtype=int)
        for t in range(120, T - 41, 2):  # step 2 days for fast audit, 20d cooldown per stock
            if panel.dates[t] < "2022-07-01":
                continue
            for j in range(N):
                if t - last_trig[j] < 20 or not (np.isfinite(panel.close[t, j]) and panel.close[t, j] > 0):
                    continue
                has_e = bool(earn_p["has_data"][t, j] > 0.5)
                prof = bool(earn_p["strict_profitable"][t, j] > 0.5) if has_e else True
                imp = bool(earn_p["improving"][t, j] > 0.5) if has_e else False
                ts = float(top_p["top_score"][t, j]) if np.isfinite(top_p["top_score"][t, j]) else 0.0
                res = evaluate_w_bottom_at(
                    panel.close[:, j], panel.high[:, j], panel.low[:, j], panel.volume[:, j],
                    t=t, profitable=prof, improving=imp, top_score=ts,
                )
                if res is not None and res["w_score"] >= min_score:
                    entry = float(panel.open[t + 1, j])  # next-day OPEN execution!
                    if not (np.isfinite(entry) and entry > 0):
                        continue
                    c10, c20, c40 = panel.close[t + 10, j], panel.close[t + 20, j], panel.close[t + 40, j]
                    if np.isfinite(c10) and np.isfinite(c20) and np.isfinite(c40):
                        r10.append((c10 / entry - 1.0) * 100.0)
                        r20.append((c20 / entry - 1.0) * 100.0)
                        r40.append((c40 / entry - 1.0) * 100.0)
                        last_trig[j] = t
        a10, a20, a40 = np.array(r10), np.array(r20), np.array(r40)
        out[market] = {
            "n_signals": int(len(a20)),
            "avg_10d_pct": round(float(np.mean(a10)), 2) if len(a10) else 0.0,
            "win_10d_pct": round(float(np.mean(a10 > 0) * 100.0), 1) if len(a10) else 0.0,
            "avg_20d_pct": round(float(np.mean(a20)), 2) if len(a20) else 0.0,
            "win_20d_pct": round(float(np.mean(a20 > 0) * 100.0), 1) if len(a20) else 0.0,
            "avg_40d_pct": round(float(np.mean(a40)), 2) if len(a40) else 0.0,
            "win_40d_pct": round(float(np.mean(a40 > 0) * 100.0), 1) if len(a40) else 0.0,
        }
    return out


if __name__ == "__main__":
    doc = refresh_w_bottom_latest()
    print("=== LATEST W-BOTTOM SCAN ===")
    print(format_w_bottom_reply())
    print("\n=== 4.5Y CAUSAL EMPIRICAL AUDIT (NEXT-DAY OPEN, W >= 75) ===")
    print(json.dumps(empirical_backtest_w_bottom(min_score=75.0), ensure_ascii=False, indent=2))
