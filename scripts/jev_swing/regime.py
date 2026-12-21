"""4-State Causal Market Regime Classifier (BULL / SIDEWAYS / BEAR / SHOCK)."""
from __future__ import annotations

from typing import Dict, List, Tuple

import numpy as np

from data import MarketPanel
from features import _pct_return, _rolling_mean, _rolling_std

REGIME_BULL = "BULL"
REGIME_SIDEWAYS = "SIDEWAYS"
REGIME_BEAR = "BEAR"
REGIME_SHOCK = "SHOCK"

REGIME_KR_LABELS = {
    REGIME_BULL: "강세장 (BULL)",
    REGIME_SIDEWAYS: "횡보·전환장 (SIDEWAYS)",
    REGIME_BEAR: "하락장 (BEAR)",
    REGIME_SHOCK: "충격·폭락장 (SHOCK)",
}

REGIME_SIZE_MULT = {
    REGIME_BULL: 1.0,      # 100% normal slot size
    REGIME_SIDEWAYS: 0.5,  # 50% reduced slot size
    REGIME_BEAR: 0.0,      # 0% new entries (cash protection; existing positions still managed)
    REGIME_SHOCK: 0.0,     # 0% new entries
}


def classify_four_state_regime(
    panel: MarketPanel,
    aux: Dict[str, np.ndarray],
) -> Tuple[List[str], np.ndarray, Dict[str, np.ndarray]]:
    """Classify each trading day t using strictly causal benchmark & breadth data <= t.

    4-State Taxonomy (aligned with trend + breadth, zero bear-market leakage):
      1. SHOCK (0%):    Downside crash while below MA20 (bench_ret_1d <= -3.0% OR bench_ret_5d <= -7.0%)
      2. BULL (100%):   Confirmed uptrend (bench_close > bench_ma60 AND bench_ma20 > bench_ma60 AND breadth_ma20 >= 45%)
      3. SIDEWAYS (50%): Transition/choppy zone where index holds MA60 (breadth 35~45%) OR
                         rebounds above MA20 with breadth_ma20 >= 50% while still below MA60
      4. BEAR (0%):     Downtrend / weak breadth (neither BULL nor SIDEWAYS)
    """
    bclose = panel.bench_close
    t_len = len(bclose)

    b_ret_1d = _pct_return(bclose, 1)
    b_ret_5d = _pct_return(bclose, 5)
    b_ret_20d = _pct_return(bclose, 20)
    b_ma20 = _rolling_mean(bclose, 20)
    b_ma60 = _rolling_mean(bclose, 60)
    b_ma120 = _rolling_mean(bclose, 120)
    b_vol_20d = _rolling_std(b_ret_1d, 20)
    br20 = aux["breadth_ma20"]
    br60 = aux["breadth_ma60"]

    states: List[str] = []
    size_mult = np.zeros(t_len, dtype=np.float64)

    for i in range(t_len):
        r1 = b_ret_1d[i]
        r5 = b_ret_5d[i]
        bc = bclose[i]
        m20 = b_ma20[i]
        m60 = b_ma60[i]
        b20 = br20[i]
        b60 = br60[i]

        if not (np.isfinite(bc) and np.isfinite(m20) and np.isfinite(m60) and np.isfinite(b20) and np.isfinite(b60)):
            st = REGIME_BEAR
        elif (bc < m20) and ((np.isfinite(r1) and r1 <= -0.030) or (np.isfinite(r5) and r5 <= -0.070)):
            st = REGIME_SHOCK
        elif (bc > m60) and (m20 > m60) and (b20 >= 0.45):
            st = REGIME_BULL
        elif ((bc > m60) and (b20 >= 0.35)) or ((bc > m20) and (b20 >= 0.50)):
            st = REGIME_SIDEWAYS
        else:
            st = REGIME_BEAR

        states.append(st)
        size_mult[i] = REGIME_SIZE_MULT[st]

    diag = {
        "bench_ret_1d": b_ret_1d,
        "bench_ret_5d": b_ret_5d,
        "bench_ret_20d": b_ret_20d,
        "bench_ma20": b_ma20,
        "bench_ma60": b_ma60,
        "bench_ma120": b_ma120,
        "bench_vs_ma20": bclose / b_ma20 - 1.0,
        "bench_vs_ma60": bclose / b_ma60 - 1.0,
        "bench_vs_ma120": bclose / b_ma120 - 1.0,
        "bench_vol_20d": b_vol_20d,
        "breadth_ma20": br20,
        "breadth_ma60": br60,
    }
    return states, size_mult, diag


def describe_regime_at(
    panel: MarketPanel,
    states: List[str],
    size_mult: np.ndarray,
    diag: Dict[str, np.ndarray],
    idx: int,
) -> dict:
    """Human-readable regime snapshot at index `idx`."""
    st = states[idx]
    b_vs_20 = float(diag["bench_vs_ma20"][idx]) * 100.0
    b_vs_60 = float(diag["bench_vs_ma60"][idx]) * 100.0
    b_vs_120 = float(diag["bench_vs_ma120"][idx]) * 100.0 if np.isfinite(diag["bench_vs_ma120"][idx]) else 0.0
    r1 = float(diag["bench_ret_1d"][idx]) * 100.0
    r5 = float(diag["bench_ret_5d"][idx]) * 100.0
    r20 = float(diag["bench_ret_20d"][idx]) * 100.0
    v20 = float(diag["bench_vol_20d"][idx]) * 100.0
    br20 = float(diag["breadth_ma20"][idx]) * 100.0
    br60 = float(diag["breadth_ma60"][idx]) * 100.0

    if st == REGIME_SHOCK:
        reason = f"하락 충격 감지 (20일선 아래 · 전일 {r1:+.2f}% / 5일 {r5:+.2f}%) → 신규 매수 차단(0%)"
    elif st == REGIME_BULL:
        reason = f"지수 60일선 위({b_vs_60:+.2f}%) · 20일선>60일선 · 20일선 상회 종목 {br20:.1f}% ≥ 45% → 정상 비중(100%)"
    elif st == REGIME_BEAR:
        reason = f"하락·조정 구간 (60일선 {b_vs_60:+.2f}%, 20일선 {b_vs_20:+.2f}%, 20일선 상회 {br20:.1f}%) → 신규 매수 중단(현금 100%)"
    else:
        reason = (
            f"전환·횡보 구간 (20일선 {b_vs_20:+.2f}%, 60일선 {b_vs_60:+.2f}%, "
            f"20일선 상회 {br20:.1f}% / 60일선 상회 {br60:.1f}%) → 비중 50% 축소 운용"
        )

    return {
        "market": panel.market,
        "date": panel.dates[idx],
        "regime": st,
        "regime_label": REGIME_KR_LABELS[st],
        "size_mult": float(size_mult[idx]),
        "size_pct": int(round(float(size_mult[idx]) * 100)),
        "bench_close": round(float(panel.bench_close[idx]), 2),
        "bench_ret_1d_pct": round(r1, 2),
        "bench_ret_20d_pct": round(r20, 2),
        "bench_vs_ma20_pct": round(b_vs_20, 2),
        "bench_vs_ma60_pct": round(b_vs_60, 2),
        "bench_vs_ma120_pct": round(b_vs_120, 2),
        "bench_vol_20d_pct": round(v20, 2),
        "breadth_ma20_pct": round(br20, 1),
        "breadth_ma60_pct": round(br60, 1),
        "reason": reason,
    }
