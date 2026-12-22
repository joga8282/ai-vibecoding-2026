"""Industry-Outlook-Based 4-Engine Future Surge Discovery & Backtest System (PAPER ONLY).

Distills the user's 5 benchmark education charts (Hanwha Engine 082740, AhnLab 053800,
HD Hyundai Heavy 329180, Tesla TSLA, Genians 263860) into a strictly causal (zero-look-ahead)
multi-layer system:

  Layer 1 — Causal Industry/Sector Outlook (Point-in-Time Fundamentals + Capital Flow + Seed Density):
    - 45% PIT Industry Fundamental Outlook (OpenDART / Yahoo OpYoY, ROE, profitable breadth)
    - 35% Industry Capital Inflow & Relative Strength (60d/240d trading-value expansion, RS vs KOSPI/SPY, MA120 breadth)
    - 20% Industry Volume-Seed Density (fraction of stocks firing 2.5x+ volume accumulation seeds)
  Layer 2 — 4 Early-Surge Chart Engines (causal 21-trading-day monthly-equivalent blocks + daily structure):
    - E1_압축돌파초입 (Hanwha Engine 24-11 / HD Hyundai Heavy 24-10): volume dry-up pullback -> breakout + volume ignition
    - E2_스프링박스복귀 (AhnLab 26-08): 6-12m tight box -> low-volume undercut (Spring) -> higher-low reclaim
    - E3_대장주선점 (Genians 25-01 / 26-07~08): volume accumulation seed -> low-vol retest -> sector #1 rebound ignition
    - E4_대하락되돌림 (TSLA 23~26 / Hanwha Engine & HD Hyundai Heavy 26-12): prior +100% leader -> -35~80% shakeout
      -> lower-wick / engulfing reversal above long-term support
  Layer 3 — Multi-Bagger Trend-Following Exit (Partial Climax Upper-Wick TP + 18% Trailing + Initial SL)
  Layer 4 — 5-Case Education Recall Audit + 2026-12-18 Live Future-Surge Candidate Scanner & Dashboard

Safety Boundaries (AGENTS.md):
  - Strictly offline research / PAPER ONLY. Zero live broker / order / account / network calls.
  - Never modifies app/, data/, .env, or live PAPER ledgers.
  - Never guarantees returns; reports full 1.5x cost stress & top-1-excluded robustness honestly.
"""
from __future__ import annotations

import csv
import json
import math
import sys
import warnings
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from collect_fundamentals import build_causal_fundamental_panel, load_fundamentals  # noqa: E402
from data import MARKET_CONFIG, MarketPanel  # noqa: E402
from engine import _compute_metrics, benchmark_buy_and_hold  # noqa: E402
from expand_kr_universe import load_expanded_kr_panel  # noqa: E402
from expand_us_universe import load_expanded_us_panel  # noqa: E402
from features import _rolling_max, _rolling_mean, _rolling_min  # noqa: E402
from regime import REGIME_KR_LABELS, classify_four_state_regime  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
THEMES_JSON = THIS_DIR / "themes.json"
OUT_STUDY_DIR = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261222-sector-surge-v1"
OUT_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-22-jev-sector-surge"

# Explicit KR industry map covering all major KOSPI/KOSDAQ large & mid-caps cleanly
KR_EXPLICIT_SECTORS: Dict[str, List[str]] = {
    "사이버보안·AI SW": [
        "053800", "263860", "356680", "456010", "158430", "053300", "054920", "042510",
        "203650", "041460", "136540", "030520", "294570", "150900", "411080", "488280",
        "067920", "115500", "486990", "430690", "304100", "064400", "307950", "022100",
        "443670", "124500", "018260", "012750", "025770", "032190",
    ],
    "조선·선박엔진·방산·우주": [
        "329180", "082740", "042660", "009540", "010140", "443060", "012450", "064350",
        "047810", "079550", "272210", "099320", "295310", "489790", "073490",
    ],
    "로봇·자동화": [
        "277810", "108490", "454910", "437730", "058610", "466100", "098460", "475400",
        "090360", "232680", "056080", "160190", "396300", "264850", "129920",
    ],
    "전력·원전·신재생": [
        "267260", "298040", "010120", "034020", "062040", "103590", "006340", "006260",
        "052690", "032820", "083650", "336260", "119850", "475150", "322000", "112610",
        "282720", "015760", "001440",
    ],
    "AI·반도체·PCB·장비": [
        "005930", "000660", "042700", "058470", "007660", "222800", "353200", "007810",
        "356860", "403870", "240810", "030530", "281820", "080220", "095610", "089970",
        "039030", "031980", "036540", "319660", "089890", "003160", "092870", "131970",
        "095340", "083450", "067310", "232140", "131290", "059090", "084370", "425420",
        "399720", "089030", "253590", "064290", "005290", "252990", "420770", "122640",
        "064760", "200710", "195870", "144960", "357780", "031330", "170920", "009150",
        "011070", "034220", "001820", "033240", "060720", "190510", "290550", "323280",
        "043260", "332570", "049070", "000990", "036930",
    ],
    "바이오·제약·의료": [
        "207940", "068270", "196170", "298380", "328130", "226950", "347850", "087010",
        "000250", "141080", "310210", "456160", "468530", "0126Z0", "214450", "028300",
        "009420", "326030", "004310", "086450", "115180", "008930", "358570", "290650",
        "394800", "458870", "376900", "214150", "445680", "476060", "261780", "0009K0",
        "140410", "237690", "340450", "039200", "000100", "128940", "006280", "145020",
    ],
    "2차전지·소재": [
        "373220", "006400", "247540", "086520", "003670", "066970", "078600", "457190",
        "126340", "065350", "121600", "020150", "006110", "281740", "093370", "011790",
    ],
    "자동차·모빌리티·운송": [
        "005380", "000270", "012330", "086280", "018880", "204320", "126640", "125490",
        "448900", "003490", "011200", "089590", "161390", "180640", "005850",
    ],
    "K뷰티·음식료·소비재": [
        "278470", "003230", "257720", "192820", "439090", "161890", "483650", "241710",
        "123690", "090430", "051900", "097950", "004370", "271560", "280360", "033780",
        "069960", "003380", "004170", "139480", "023530", "007070", "282330", "000080",
    ],
    "금융·지주·핀테크": [
        "105560", "055550", "086790", "316140", "138040", "024110", "000810", "032830",
        "006800", "039490", "005940", "005830", "029780", "088350", "071050", "100790",
        "052400", "377300", "027360", "001450", "323410", "175330", "060250", "138930",
        "289080", "085620", "402340", "267250", "004990", "003550", "034730", "000880",
    ],
    "통신·광통신·네트워크": [
        "017670", "030200", "032640", "218410", "010170", "032500", "327260", "050890",
        "115440", "178320",
    ],
    "건설·기계·인프라": [
        "000720", "028260", "028050", "006360", "375500", "047040", "267270", "017800",
        "241560", "000150", "047050",
    ],
    "인터넷·게임·엔터·여행": [
        "035420", "035720", "259960", "036570", "251270", "263750", "352820", "035900",
        "041510", "253450", "181710", "042000", "034230", "032350", "104620", "030000",
    ],
    "에너지·화학·철강": [
        "005490", "010130", "051910", "096770", "010950", "011170", "011780", "009830",
        "078930", "010060", "001430", "103140",
    ],
}

KR_KEYWORD_SECTOR_RULES: List[Tuple[str, Tuple[str, ...]]] = [
    ("사이버보안·AI SW", ("보안", "시큐", "인증", "소프트", "솔루션", "데이터", "클라우드", "한컴", "아이티", "정보통신")),
    ("로봇·자동화", ("로봇", "로보", "자동화", "모션", "액추", "스마트팩토리")),
    ("조선·선박엔진·방산·우주", ("조선", "중공업", "엔진", "마린", "에어로", "방산", "우주", "항공")),
    ("전력·원전·신재생", ("전기", "전력", "전선", "원전", "에너지", "파워", "태양", "풍력", "그린", "퓨얼셀")),
    ("AI·반도체·PCB·장비", ("반도체", "테크", "전자", "칩스", "세미", "웨이퍼", "마이크론", "써키트", "디스플레이", "광학", "머티리얼")),
    ("바이오·제약·의료", ("바이오", "제약", "약품", "파마", "헬스", "메디", "진단", "테라퓨틱", "지놈", "셀")),
    ("2차전지·소재", ("배터리", "전지", "에코프로", "리튬", "양극", "음극", "케미컬", "신소재")),
    ("K뷰티·음식료·소비재", ("화장품", "코스메", "뷰티", "식품", "푸드", "제과", "음료", "유통", "백화점")),
    ("자동차·모빌리티·운송", ("모터", "자동차", "모빌리티", "해운", "물류", "타이어", "항공")),
    ("금융·지주·핀테크", ("금융", "은행", "증권", "보험", "생명", "화재", "캐피탈", "투자", "벤처", "페이", "홀딩스", "지주")),
    ("건설·기계·인프라", ("건설", "이앤씨", "엔지니어링", "플랜트", "기계", "중기", "엘리베이터", "시멘트")),
    ("인터넷·게임·엔터·여행", ("게임", "엔터", "스튜디오", "미디어", "투어", "관광", "여행", "호텔", "카지노")),
    ("에너지·화학·철강", ("화학", "철강", "스틸", "제철", "정유", "석유", "금속", "알미늄")),
]

US_GROUP_TO_SECTOR: Dict[str, str] = {
    "AI_반도체_전력": "AI·반도체·전력",
    "사이버보안_클라우드_SW": "사이버보안·클라우드·SW",
    "핀테크_금융_결제": "금융·핀테크·결제",
    "로봇_방산_우주_산업": "방산·로봇·항공·산업",
    "바이오_헬스케어_의료기기": "바이오·헬스케어",
    "소비재_에너지_소재_글로벌": "소비재·에너지·소재",
}


def build_sector_map(market: str, symbols: List[str], meta: Dict[str, dict]) -> Dict[str, str]:
    """Deterministic, 100%-coverage industry/sector classification for every symbol in KR or US."""
    themes_data = json.loads(THEMES_JSON.read_text(encoding="utf-8")) if THEMES_JSON.exists() else {}
    out: Dict[str, str] = {}

    if market == "KR":
        # 1) Explicit curated map (highest accuracy)
        for sec, syms in KR_EXPLICIT_SECTORS.items():
            for s in syms:
                out[s] = sec
        # 2) Existing themes.json fallback
        for tname, syms in (themes_data.get("KR") or {}).items():
            for s in syms:
                out.setdefault(s, tname)
        # 3) Company name keyword rules for remaining mid/small-caps
        for s in symbols:
            if s in out:
                continue
            name = str((meta.get(s) or {}).get("name") or "")
            assigned = "기타·일반산업"
            for sec, kws in KR_KEYWORD_SECTOR_RULES:
                if any(kw in name for kw in kws):
                    assigned = sec
                    break
            out[s] = assigned
    else:
        # US: map existing themes.json + expanded US groups cleanly into 10-12 unified industries
        theme_remap = {
            "AI·반도체": "AI·반도체·전력",
            "사이버보안·클라우드AI": "사이버보안·클라우드·SW",
            "빅테크·엔터프라이즈SW": "빅테크·AI플랫폼",
            "금융·결제·핀테크": "금융·핀테크·결제",
            "항공방산·산업기계": "방산·로봇·항공·산업",
            "제약·바이오·헬스케어": "바이오·헬스케어",
            "에너지·정유": "에너지·유틸리티·전력",
            "유틸리티·전력": "에너지·유틸리티·전력",
            "자동차·모빌리티·여행": "모빌리티·자율주행·여행",
            "리테일·필수소비재": "소비재·리테일",
            "미디어·통신": "미디어·통신·구독",
        }
        for tname, syms in (themes_data.get("US") or {}).items():
            mapped = theme_remap.get(tname, tname)
            for s in syms:
                out[s] = mapped
        for s in symbols:
            if s in out:
                continue
            grp = str((meta.get(s) or {}).get("group") or "")
            out[s] = US_GROUP_TO_SECTOR.get(grp, "소비재·에너지·소재")
        # Override signature leaders into exact sectors
        for s in ("TSLA", "UBER", "ABNB", "RCL", "CCL", "BKNG", "EXPE", "DAL", "UAL", "GM", "F"):
            if s in out:
                out[s] = "모빌리티·자율주행·여행"
        for s in ("SPOT", "NFLX", "DIS", "CMCSA", "TMUS", "VZ", "T", "RBLX"):
            if s in out:
                out[s] = "미디어·통신·구독"
        for s in ("CEG", "VST", "NEE", "SO", "DUK", "AEP", "EXC", "SRE", "GEV", "VRT", "ETN", "PWR"):
            if s in out:
                out[s] = "에너지·유틸리티·전력"
    return {s: out[s] for s in symbols}


def compute_causal_sector_outlook(
    panel: MarketPanel,
    sector_by_sym: Dict[str, str],
    fund_panel: Dict[str, np.ndarray],
) -> dict:
    """Compute strictly causal (<= t) daily Industry Outlook Score (0~100) for every industry.

    Components:
      45% Point-in-Time Fundamental Outlook (median OpYoY, median ROE, profitable ratio)
      35% Industry Capital Inflow & Relative Strength (60d/240d dvol expansion, 60d/120d excess ret, MA120 breadth)
      20% Industry Volume-Accumulation Seed Density (fraction of stocks firing 2.5x+ 21d vol surge in last 63d)
    """
    T, N = panel.close.shape
    close = panel.close
    vol = panel.volume
    dvol = close * vol

    dvol_60 = _rolling_mean(dvol, 60)
    dvol_240 = _rolling_mean(dvol, 240)
    vol_21 = _rolling_mean(vol, 21)
    vol_126 = _rolling_mean(vol, 126)
    ma120 = _rolling_mean(close, 120)

    ret60 = np.full((T, N), np.nan)
    ret120 = np.full((T, N), np.nan)
    ret60[60:] = close[60:] / np.where(close[:-60] > 0, close[:-60], np.nan) - 1.0
    ret120[120:] = close[120:] / np.where(close[:-120] > 0, close[:-120], np.nan) - 1.0

    b_ret60 = np.full(T, np.nan)
    b_ret120 = np.full(T, np.nan)
    b_ret60[60:] = panel.bench_close[60:] / np.where(panel.bench_close[:-60] > 0, panel.bench_close[:-60], np.nan) - 1.0
    b_ret120[120:] = panel.bench_close[120:] / np.where(panel.bench_close[:-120] > 0, panel.bench_close[:-120], np.nan) - 1.0

    # Seed event: 21d avg volume >= 2.2x 126d avg volume AND 21d return > 0 (causal)
    ret21 = np.full((T, N), np.nan)
    ret21[21:] = close[21:] / np.where(close[:-21] > 0, close[:-21], np.nan) - 1.0
    vol_ratio_21_126 = vol_21 / np.where(vol_126 > 0, vol_126, np.nan)
    seed_flag = ((vol_ratio_21_126 >= 2.2) & (ret21 > 0.03)).astype(float)
    # Rolling 63d max of seed_flag -> did this stock fire a volume seed in past 3 months?
    seed_recent = _rolling_max(seed_flag, 63)

    dvol_exp = np.clip(dvol_60 / np.where(dvol_240 > 0, dvol_240, np.nan), 0.2, 4.0)
    above_ma120 = np.where(np.isfinite(ma120) & (ma120 > 0), (close > ma120).astype(float), np.nan)

    has_fund = fund_panel.get("has_fund", np.zeros((T, N))) > 0.5
    op_yoy = np.where(has_fund, np.clip(fund_panel.get("op_growth", np.full((T, N), np.nan)), -0.8, 2.0), np.nan)
    roe = np.where(has_fund, np.clip(fund_panel.get("roe", np.full((T, N), np.nan)), -0.5, 0.8), np.nan)
    profitable = np.where(has_fund, fund_panel.get("op_profitable", np.full((T, N), np.nan)), np.nan)

    sectors = sorted({sector_by_sym[s] for s in panel.symbols})
    sec_to_indices: Dict[str, np.ndarray] = {
        sec: np.array([i for i, s in enumerate(panel.symbols) if sector_by_sym[s] == sec], dtype=np.int32)
        for sec in sectors
    }
    S = len(sectors)

    sec_op_yoy = np.full((T, S), np.nan)
    sec_roe = np.full((T, S), np.nan)
    sec_prof = np.full((T, S), np.nan)
    sec_dvol_exp = np.full((T, S), np.nan)
    sec_ex_rs = np.full((T, S), np.nan)
    sec_ma120_br = np.full((T, S), np.nan)
    sec_seed_rate = np.full((T, S), np.nan)

    for si, sec in enumerate(sectors):
        idxs = sec_to_indices[sec]
        if len(idxs) == 0:
            continue
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            sec_op_yoy[:, si] = np.nanmedian(op_yoy[:, idxs], axis=1)
            sec_roe[:, si] = np.nanmedian(roe[:, idxs], axis=1)
            sec_prof[:, si] = np.nanmean(profitable[:, idxs], axis=1)
            sec_dvol_exp[:, si] = np.nanmedian(dvol_exp[:, idxs], axis=1)
            rs_comb = 0.5 * (ret60[:, idxs] - b_ret60[:, None]) + 0.5 * (ret120[:, idxs] - b_ret120[:, None])
            sec_ex_rs[:, si] = np.nanmedian(rs_comb, axis=1)
            sec_ma120_br[:, si] = np.nanmean(above_ma120[:, idxs], axis=1)
            sec_seed_rate[:, si] = np.nanmean(seed_recent[:, idxs], axis=1)

    def _cs_pct(mat: np.ndarray) -> np.ndarray:
        out = np.full_like(mat, 50.0)
        for t in range(T):
            row = mat[t]
            valid = np.isfinite(row)
            nv = int(np.sum(valid))
            if nv < 2:
                continue
            vals = row[valid]
            order = np.argsort(vals)
            ranks = np.empty(nv, dtype=float)
            ranks[order] = np.linspace(0.0, 100.0, nv)
            out[t, valid] = ranks
        return out

    fund_score = (0.45 * _cs_pct(sec_op_yoy) + 0.30 * _cs_pct(sec_roe) + 0.25 * _cs_pct(sec_prof))
    flow_score = (0.40 * _cs_pct(sec_dvol_exp) + 0.40 * _cs_pct(sec_ex_rs) + 0.20 * _cs_pct(sec_ma120_br))
    seed_score = _cs_pct(sec_seed_rate)
    # Leading market-priced industry outlook (80%: capital inflow/RS 50% + accumulation seed density 30%)
    # + Point-in-Time fundamental confirmation (20%: prevents lagging earnings from cutting early emerging themes!)
    outlook_score = 0.20 * fund_score + 0.50 * flow_score + 0.30 * seed_score

    # Map sector outlook & within-sector 42d relative return rank back to each stock [T, N]
    sym_sector_score = np.full((T, N), 50.0)
    sym_sector_rank = np.full((T, N), 0.5)
    ret42 = np.full((T, N), np.nan)
    ret42[42:] = close[42:] / np.where(close[:-42] > 0, close[:-42], np.nan) - 1.0

    for si, sec in enumerate(sectors):
        idxs = sec_to_indices[sec]
        sym_sector_score[:, idxs] = outlook_score[:, si : si + 1]
        for t in range(42, T):
            vals = ret42[t, idxs]
            valid = np.isfinite(vals)
            nv = int(np.sum(valid))
            if nv >= 2:
                v = vals[valid]
                order = np.argsort(v)
                r = np.empty(nv, dtype=float)
                r[order] = np.linspace(0.0, 1.0, nv)
                sym_sector_rank[t, idxs[valid]] = r
            elif nv == 1:
                sym_sector_rank[t, idxs[valid]] = 0.7

    return {
        "sectors": sectors,
        "sec_to_indices": {k: v.tolist() for k, v in sec_to_indices.items()},
        "outlook_score": outlook_score,
        "fund_score": fund_score,
        "flow_score": flow_score,
        "seed_score": seed_score,
        "sec_op_yoy": sec_op_yoy,
        "sec_roe": sec_roe,
        "sec_prof": sec_prof,
        "sec_dvol_exp": sec_dvol_exp,
        "sec_ex_rs": sec_ex_rs,
        "sec_ma120_br": sec_ma120_br,
        "sec_seed_rate": sec_seed_rate,
        "sym_sector_score": sym_sector_score,
        "sym_sector_rank": sym_sector_rank,
    }


def build_four_surge_engines(
    panel: MarketPanel,
    sector_ctx: dict,
    fund_panel: Dict[str, np.ndarray],
) -> dict:
    """Compute strictly causal signals & priority scores for all 4 education-chart surge engines."""
    T, N = panel.close.shape
    O, H, L, C, V = panel.open, panel.high, panel.low, panel.close, panel.volume

    ma20 = _rolling_mean(C, 20)
    ma60 = _rolling_mean(C, 60)
    ma120 = _rolling_mean(C, 120)
    ma240 = _rolling_mean(C, 240)

    # Causal 21-trading-day ("1-month") synthetic monthly bars:
    # M0 = [t-20..t], M1 = [t-41..t-21], M2 = [t-62..t-42]
    m0_open = np.full((T, N), np.nan)
    m0_open[20:] = O[:-20]
    m0_high = _rolling_max(H, 21)
    m0_low = _rolling_min(L, 21)
    m0_close = C
    m0_vol = _rolling_mean(V, 21) * 21.0

    def _shift(arr: np.ndarray, k: int) -> np.ndarray:
        out = np.full_like(arr, np.nan)
        if k < T:
            out[k:] = arr[:-k]
        return out

    m1_open = _shift(m0_open, 21)
    m1_high = _shift(m0_high, 21)
    m1_low = _shift(m0_low, 21)
    m1_close = _shift(m0_close, 21)
    m1_vol = _shift(m0_vol, 21)

    m2_low = _shift(m0_low, 42)
    m2_vol = _shift(m0_vol, 42)

    m0_ret = m0_close / np.where(m0_open > 0, m0_open, np.nan) - 1.0
    m1_ret = m1_close / np.where(m1_open > 0, m1_open, np.nan) - 1.0
    vol_126_avg = _rolling_mean(m0_vol, 126)  # 6-month average of monthly volume
    vol_63_prev = _shift(_rolling_mean(m0_vol, 63), 21)

    # Previous multi-month box bounds (strictly excluding current month M0)
    high_126_prev = _shift(_rolling_max(H, 126), 21)
    low_126_prev = _shift(_rolling_min(L, 126), 21)
    high_252_prev = _shift(_rolling_max(H, 252), 21)
    low_252_prev = _shift(_rolling_min(L, 252), 21)
    high_252_all = _rolling_max(H, 252)
    low_252_all = _rolling_min(L, 252)
    high_504_all = _rolling_max(H, 504)
    low_504_all = _rolling_min(L, 504)

    # Early-stage anti-chase guard: true early surge must NOT already be +150% above 1y low!
    not_already_moon = C <= (low_252_all * 2.50)

    # --- ENGINE 1: 압축돌파초입 (Hanwha Engine 24-11 / HD Hyundai Heavy 24-10) ---
    # 1) Recent volume dry-up within past 4 months (min monthly vol / 6m avg <= 0.72)
    min_vol_ratio_84 = _rolling_min(m0_vol / np.where(vol_126_avg > 0, vol_126_avg, np.nan), 84)
    # 2) Controlled pullback depth in past 6 months (not in crash, drawdown >= -35%)
    prev_dd_126 = m1_low / np.where(high_126_prev > 0, high_126_prev, np.nan) - 1.0
    # 3) Higher low + strong bullish month + breaking 6-month high + volume ignition (1.45x+)
    e1_mask = (
        np.isfinite(high_126_prev)
        & np.isfinite(ma120)
        & not_already_moon
        & (min_vol_ratio_84 <= 0.72)
        & (prev_dd_126 >= -0.35)
        & (m0_low >= m1_low * 0.98)
        & (m0_ret >= 0.06)
        & (C >= high_126_prev * 0.97)
        & (C <= high_126_prev * 1.25)  # catch early breakout, NOT already +80% extended!
        & (C > ma120)
        & (m0_vol >= vol_63_prev * 1.45)
    )

    # --- ENGINE 2: 스프링박스복귀 (AhnLab 26-08) ---
    # 1) Prior 6~12m tight box (before spring): box_high / box_low - 1 <= 0.55
    box_high_pre = _shift(_rolling_max(C, 168), 63)
    box_low_pre = _shift(_rolling_min(C, 168), 63)
    box_width = box_high_pre / np.where(box_low_pre > 0, box_low_pre, np.nan) - 1.0
    # 2) Undercut (Spring) within past 63d: low dipped 4%~28% below box_low_pre WITHOUT panic volume spike
    recent_low_63 = _rolling_min(L, 63)
    spring_depth = recent_low_63 / np.where(box_low_pre > 0, box_low_pre, np.nan) - 1.0
    max_vol_spring = _rolling_max(m0_vol / np.where(vol_126_avg > 0, vol_126_avg, np.nan), 63)
    # 3) Reclaim: higher low, bullish month >= +6%, close back inside/above box_low_pre & above MA20
    e2_mask = (
        np.isfinite(box_low_pre)
        & np.isfinite(ma20)
        & not_already_moon
        & (box_width <= 0.55)
        & (spring_depth <= -0.04)
        & (spring_depth >= -0.28)
        & (max_vol_spring <= 2.0)
        & (m0_low >= m1_low * 0.99)
        & (m0_ret >= 0.06)
        & (C >= box_low_pre * 0.98)
        & (C <= box_high_pre * 1.18)
        & (C > ma20)
    )

    # --- ENGINE 3: 대장주선점 (Genians 25-01 / 26-07~08) ---
    # 1) Prior volume-accumulation seed within past 105 trading days (5 months): 21d vol >= 2.4x 6m avg & positive bar
    seed_bar = ((m0_vol >= vol_126_avg * 2.4) & (m0_ret >= 0.03)).astype(float)
    had_seed_recent = _shift(_rolling_max(seed_bar, 105), 21) > 0.5
    max_seed_vol = _shift(_rolling_max(m0_vol, 105), 21)
    # 2) Low-volume retest after seed: min vol in past 63d <= 0.55 * max_seed_vol
    dry_retest = _rolling_min(m0_vol, 63) <= (max_seed_vol * 0.55)
    # 3) Reversal ignition + Top-35% leader inside its industry (still early, NOT already +150% off 1y low!)
    sec_rank = sector_ctx["sym_sector_rank"]
    e3_mask = (
        had_seed_recent
        & dry_retest
        & np.isfinite(ma20)
        & not_already_moon
        & (m0_low >= m1_low * 0.97)
        & (m0_ret >= 0.08)
        & (m0_vol >= m1_vol * 1.35)
        & (C > ma20)
        & (C <= high_252_all * 0.92)  # still early / below prior peak!
        & (sec_rank >= 0.65)
    )

    # --- ENGINE 4: 대하락되돌림 (TSLA 23~26 / Hanwha Engine & HD Hyundai Heavy 26-12) ---
    # 1) Proven prior multi-bagger/leader: 2y high / 2y low >= 1.90 (+90% prior run)
    prior_run_2y = high_504_all / np.where(low_504_all > 0, low_504_all, np.nan) - 1.0
    # 2) Deep shakeout from 1y high: STILL actually down >= 20% from 1y peak (not already back at ATH!),
    #    recent 63d low down -32% ~ -82% from 252d high + sharp selloff month (<= -14%)
    cur_dd_252 = C / np.where(high_252_all > 0, high_252_all, np.nan) - 1.0
    deep_dd = _rolling_min(L, 63) / np.where(high_252_all > 0, high_252_all, np.nan) - 1.0
    had_capitulation = _rolling_min(m0_ret, 63) <= -0.14
    # 3) Reversal confirmation: lower-wick hammer (+14% off low) OR higher-low bullish engulfing above prev month body
    wick_bounce = (C / np.where(m0_low > 0, m0_low, np.nan) - 1.0) >= 0.14
    engulf_bounce = (m0_low > m1_low * 0.99) & (m0_ret >= 0.07) & (C > np.maximum(m1_open, m1_close) * 0.96)
    e4_mask = (
        np.isfinite(high_504_all)
        & np.isfinite(ma20)
        & (prior_run_2y >= 0.90)
        & (cur_dd_252 <= -0.20)
        & (deep_dd <= -0.32)
        & (deep_dd >= -0.82)
        & had_capitulation
        & (C > m0_open)
        & (wick_bounce | engulf_bounce)
        & (C > ma20)
    )

    # Fundamental minefield guard (strictly causal PIT): exclude persistent loss-makers if PIT data available
    has_fund = fund_panel.get("has_fund", np.zeros((T, N))) > 0.5
    prof = fund_panel.get("op_profitable", np.full((T, N), np.nan))
    op_yoy = fund_panel.get("op_growth", np.full((T, N), np.nan))
    turn = fund_panel.get("turnaround", np.zeros((T, N))) > 0.5
    # Allow if profitable OR turnaround OR strong op_growth (+20%) OR fundamental not yet filed
    fund_ok = (~has_fund) | (prof > 0.5) | turn | (np.isfinite(op_yoy) & (op_yoy > 0.20))

    # Composite priority score for ranking multiple simultaneous signals on day t
    sec_score = sector_ctx["sym_sector_score"]
    vol_boost = np.clip(m0_vol / np.where(vol_126_avg > 0, vol_126_avg, np.nan), 0.5, 5.0) / 5.0
    base_rank = 0.50 * (sec_score / 100.0) + 0.30 * np.clip(sec_rank, 0.0, 1.0) + 0.20 * np.nan_to_num(vol_boost, nan=0.3)

    return {
        "E1": e1_mask,
        "E2": e2_mask,
        "E3": e3_mask,
        "E4": e4_mask,
        "fund_ok": fund_ok,
        "base_rank": base_rank,
        "m0_low": m0_low,
        "m1_low": m1_low,
        "m0_ret": m0_ret,
        "m0_vol": m0_vol,
        "vol_126_avg": vol_126_avg,
        "ma20": ma20,
        "ma60": ma60,
        "ma120": ma120,
        "ma240": ma240,
        "high_252_all": high_252_all,
    }


@dataclass
class SurgePos:
    sym_idx: int
    symbol: str
    sector: str
    engine: str
    entry_idx: int
    entry_date: str
    entry_price: float
    shares: float
    initial_shares: float
    stop_price: float
    peak_close: float
    partial_taken: bool = False
    realized_pnl: float = 0.0


def run_surge_portfolio_backtest(
    panel: MarketPanel,
    sector_by_sym: Dict[str, str],
    sector_ctx: dict,
    eng: dict,
    start_date: str,
    end_date: str,
    allowed_engines: Tuple[str, ...] = ("E1", "E2", "E3", "E4"),
    min_sector_outlook: float = 0.0,
    use_fund_guard: bool = False,
    use_regime_sizing: bool = False,
    trade_sym_mask: Optional[np.ndarray] = None,
    max_positions: int = 4,
    max_per_sector: int = 2,
    cost_mult: float = 1.0,
    initial_cash: Optional[float] = None,
) -> dict:
    """Strictly causal next-day OPEN surge-trend portfolio backtest with climax partial TP + 18% trailing stop."""
    cfg = MARKET_CONFIG[panel.market]
    init_cash = float(initial_cash if initial_cash is not None else cfg["initial_cash"])
    buy_cost = (cfg["buy_fee"] + cfg["slippage"]) * cost_mult
    sell_cost = (cfg["sell_fee"] + cfg["sell_tax"] + cfg["slippage"]) * cost_mult

    T, N = panel.close.shape
    O, H, L, C, V = panel.open, panel.high, panel.low, panel.close, panel.volume
    ma60 = eng["ma60"]
    m0_low = eng["m0_low"]
    sec_score = sector_ctx["sym_sector_score"]
    high_21 = _rolling_max(H, 21)

    if use_regime_sizing:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            br20 = np.nanmean(np.where(np.isfinite(eng["ma20"]) & (eng["ma20"] > 0), (C > eng["ma20"]).astype(float), np.nan), axis=1)
            br60 = np.nanmean(np.where(np.isfinite(ma60) & (ma60 > 0), (C > ma60).astype(float), np.nan), axis=1)
        _, size_mult, _ = classify_four_state_regime(panel, {"breadth_ma20": br20, "breadth_ma60": br60})
    else:
        size_mult = np.ones(T, dtype=float)

    start_i = next((i for i, d in enumerate(panel.dates) if d >= start_date), 0)
    end_i = next((i for i in range(T - 1, -1, -1) if panel.dates[i] <= end_date), T - 1)

    # Combined candidate eligibility mask
    any_sig = np.zeros((T, N), dtype=bool)
    for ek in allowed_engines:
        any_sig |= eng[ek]
    if trade_sym_mask is not None:
        any_sig &= trade_sym_mask[None, :]
    if min_sector_outlook > 0.0:
        any_sig &= (sec_score >= min_sector_outlook)
    if use_fund_guard:
        any_sig &= eng["fund_ok"]

    cash = init_cash
    positions: List[SurgePos] = []
    pending_buys: List[Tuple[int, str, float, float]] = []  # (sym_idx, engine, ref_low, size_m)
    pending_exits: Dict[int, str] = {}
    pending_partials: Dict[int, str] = {}
    trades: List[dict] = []
    equity_curve: List[Tuple[str, float]] = []

    for t in range(start_i, end_i + 1):
        d_str = panel.dates[t]

        # 1) Execute pending full exits at day t OPEN
        if pending_exits:
            remaining: List[SurgePos] = []
            for pos in positions:
                if pos.sym_idx in pending_exits:
                    op = float(O[t, pos.sym_idx])
                    vv = float(V[t, pos.sym_idx])
                    if not (np.isfinite(op) and op > 0 and np.isfinite(vv) and vv > 0):
                        remaining.append(pos)
                        continue
                    proceeds = pos.shares * op * (1.0 - sell_cost)
                    cash += proceeds
                    orig_cost = pos.initial_shares * pos.entry_price * (1.0 + buy_cost)
                    total_pnl = pos.realized_pnl + (proceeds - pos.shares * pos.entry_price * (1.0 + buy_cost))
                    net_ret = total_pnl / orig_cost if orig_cost > 0 else 0.0
                    trades.append({
                        "symbol": pos.symbol,
                        "sector": pos.sector,
                        "engine": pos.engine,
                        "entry_date": pos.entry_date,
                        "exit_date": d_str,
                        "entry_price": round(pos.entry_price, 4),
                        "exit_price": round(op, 4),
                        "hold_days": t - pos.entry_idx,
                        "net_return": net_ret,
                        "pnl": total_pnl,
                        "reason": pending_exits[pos.sym_idx],
                        "partial_taken": pos.partial_taken,
                    })
                else:
                    remaining.append(pos)
            positions = remaining
            pending_exits = {}

        # 2) Execute pending 50% climax partial exits at day t OPEN
        if pending_partials:
            for pos in positions:
                if pos.sym_idx in pending_partials and not pos.partial_taken:
                    op = float(O[t, pos.sym_idx])
                    vv = float(V[t, pos.sym_idx])
                    if not (np.isfinite(op) and op > 0 and np.isfinite(vv) and vv > 0):
                        continue
                    sell_sh = math.floor(pos.shares * 0.5) if panel.market == "KR" else (pos.shares * 0.5)
                    if sell_sh > 0 and sell_sh < pos.shares:
                        proceeds = sell_sh * op * (1.0 - sell_cost)
                        cash += proceeds
                        pos.realized_pnl += proceeds - sell_sh * pos.entry_price * (1.0 + buy_cost)
                        pos.shares -= sell_sh
                        pos.partial_taken = True
            pending_partials = {}

        # 3) Execute pending buys at day t OPEN
        if pending_buys:
            cur_eq = cash + sum(
                p.shares * (float(O[t, p.sym_idx]) if np.isfinite(O[t, p.sym_idx]) else p.entry_price)
                for p in positions
            )
            held_syms = {p.sym_idx for p in positions}
            for s_idx, ek, ref_low, sm in pending_buys:
                if len(positions) >= max_positions or s_idx in held_syms or sm <= 0.0:
                    continue
                sec = sector_by_sym[panel.symbols[s_idx]]
                if sum(1 for p in positions if p.sector == sec) >= max_per_sector:
                    continue
                op = float(O[t, s_idx])
                vv = float(V[t, s_idx])
                if not (np.isfinite(op) and op > 0 and np.isfinite(vv) and vv > 0):
                    continue
                # Skip extreme +8% open chase gap
                prev_c = float(C[t - 1, s_idx]) if t > 0 and np.isfinite(C[t - 1, s_idx]) else op
                if prev_c > 0 and (op / prev_c - 1.0) > 0.08:
                    continue
                budget = min(cash, (cur_eq / max_positions) * sm)
                if budget < cur_eq * 0.05:
                    continue
                unit = op * (1.0 + buy_cost)
                sh = math.floor(budget / unit) if panel.market == "KR" else (budget / unit)
                if sh <= 0:
                    continue
                cash -= sh * unit
                # Initial stop: tighter of -12% or 3% below signal bar low (floor at -15%)
                sl_p = op * 0.88
                if np.isfinite(ref_low) and ref_low > 0:
                    sl_p = max(op * 0.85, min(op * 0.93, ref_low * 0.97))
                positions.append(
                    SurgePos(
                        sym_idx=s_idx,
                        symbol=panel.symbols[s_idx],
                        sector=sec,
                        engine=ek,
                        entry_idx=t,
                        entry_date=d_str,
                        entry_price=op,
                        shares=float(sh),
                        initial_shares=float(sh),
                        stop_price=sl_p,
                        peak_close=op,
                    )
                )
                held_syms.add(s_idx)
            pending_buys = []

        # 4) Intraday stop-loss check & EOD exit evaluation (strictly causal <= t)
        still_open: List[SurgePos] = []
        for pos in positions:
            op = float(O[t, pos.sym_idx])
            lo = float(L[t, pos.sym_idx])
            cl = float(C[t, pos.sym_idx])
            vv = float(V[t, pos.sym_idx])
            if not (np.isfinite(cl) and cl > 0):
                still_open.append(pos)
                continue

            # Conservative intraday stop check (gap down below stop -> exit at OPEN)
            if t > pos.entry_idx and np.isfinite(vv) and vv > 0 and np.isfinite(lo) and lo <= pos.stop_price:
                exit_p = min(op, pos.stop_price) if (np.isfinite(op) and op > 0) else pos.stop_price
                proceeds = pos.shares * exit_p * (1.0 - sell_cost)
                cash += proceeds
                orig_cost = pos.initial_shares * pos.entry_price * (1.0 + buy_cost)
                total_pnl = pos.realized_pnl + (proceeds - pos.shares * pos.entry_price * (1.0 + buy_cost))
                net_ret = total_pnl / orig_cost if orig_cost > 0 else 0.0
                trades.append({
                    "symbol": pos.symbol,
                    "sector": pos.sector,
                    "engine": pos.engine,
                    "entry_date": pos.entry_date,
                    "exit_date": d_str,
                    "entry_price": round(pos.entry_price, 4),
                    "exit_price": round(exit_p, 4),
                    "hold_days": t - pos.entry_idx,
                    "net_return": net_ret,
                    "pnl": total_pnl,
                    "reason": "TRAIL_SL" if pos.stop_price >= pos.entry_price else "STOP_LOSS",
                    "partial_taken": pos.partial_taken,
                })
                continue

            # Update trailing stop & climax partial take-profit at EOD t (executes t+1 OPEN)
            pos.peak_close = max(pos.peak_close, cl)
            gain = pos.peak_close / pos.entry_price - 1.0
            cur_gain = cl / pos.entry_price - 1.0
            hold = t - pos.entry_idx

            if gain >= 0.35:
                pos.stop_price = max(pos.stop_price, pos.peak_close * 0.82)  # -18% multi-bagger trail!
            elif gain >= 0.20:
                pos.stop_price = max(pos.stop_price, pos.entry_price * 1.02)  # breakeven lock

            # Climax upper-wick 50% partial take-profit (TSLA 24-12 / HD Hyundai Heavy 26-05!)
            h21 = float(high_21[t, pos.sym_idx]) if np.isfinite(high_21[t, pos.sym_idx]) else cl
            wick_drop = (h21 - cl) / h21 if h21 > 0 else 0.0
            if (not pos.partial_taken) and cur_gain >= 0.50 and wick_drop >= 0.12:
                pending_partials[pos.sym_idx] = "CLIMAX_WICK_50PCT"

            # Stagnant capital recycler: after 45d, if below MA60 and gain < 20% -> exit next OPEN
            m60 = float(ma60[t, pos.sym_idx]) if np.isfinite(ma60[t, pos.sym_idx]) else 0.0
            if hold >= 45 and m60 > 0 and cl < m60 and cur_gain < 0.20:
                pending_exits[pos.sym_idx] = "MA60_TREND_BREAK"
            elif hold >= 250:
                pending_exits[pos.sym_idx] = "MAX_HOLD_1Y"

            still_open.append(pos)
        positions = still_open

        # 5) Record EOD equity
        eod_eq = cash + sum(
            p.shares * (float(C[t, p.sym_idx]) if np.isfinite(C[t, p.sym_idx]) else p.entry_price)
            for p in positions
        )
        equity_curve.append((d_str, eod_eq))

        # 6) Schedule next-day OPEN entries if slots available
        slots_left = max_positions - len(positions)
        if slots_left > 0 and t < end_i and size_mult[t] > 0.0:
            held_syms = {p.sym_idx for p in positions}
            cands = np.where(any_sig[t])[0]
            scored: List[Tuple[float, int, str]] = []
            for s_idx in cands:
                if int(s_idx) in held_syms:
                    continue
                # Tag highest-priority matching engine
                ek_hit = next(ek for ek in allowed_engines if eng[ek][t, s_idx])
                sc = float(eng["base_rank"][t, s_idx])
                if np.isfinite(sc):
                    scored.append((sc, int(s_idx), ek_hit))
            scored.sort(key=lambda x: x[0], reverse=True)
            for sc, s_idx, ek_hit in scored[: slots_left * 3]:
                pending_buys.append((s_idx, ek_hit, float(m0_low[t, s_idx]), float(size_mult[t])))

    # Force mark-to-market liquidation at end_i for clean closed-trade statistics
    if positions:
        for pos in positions:
            cl = float(C[end_i, pos.sym_idx]) if np.isfinite(C[end_i, pos.sym_idx]) else pos.entry_price
            proceeds = pos.shares * cl * (1.0 - sell_cost)
            orig_cost = pos.initial_shares * pos.entry_price * (1.0 + buy_cost)
            total_pnl = pos.realized_pnl + (proceeds - pos.shares * pos.entry_price * (1.0 + buy_cost))
            net_ret = total_pnl / orig_cost if orig_cost > 0 else 0.0
            trades.append({
                "symbol": pos.symbol,
                "sector": pos.sector,
                "engine": pos.engine,
                "entry_date": pos.entry_date,
                "exit_date": panel.dates[end_i],
                "entry_price": round(pos.entry_price, 4),
                "exit_price": round(cl, 4),
                "hold_days": end_i - pos.entry_idx,
                "net_return": net_ret,
                "pnl": total_pnl,
                "reason": "END_OF_PERIOD",
                "partial_taken": pos.partial_taken,
            })

    eq_arr = np.array([e for _, e in equity_curve], dtype=float)
    eq_dates = [d for d, _ in equity_curve]
    n_days = max(len(eq_arr) - 1, 1)
    tot_ret = float(eq_arr[-1] / eq_arr[0] - 1.0) if len(eq_arr) >= 2 else 0.0
    cagr = float((1.0 + tot_ret) ** (252.0 / n_days) - 1.0) if tot_ret > -0.99 else -1.0
    daily_rets = np.diff(eq_arr) / np.where(eq_arr[:-1] > 0, eq_arr[:-1], np.nan) if len(eq_arr) >= 2 else np.array([0.0])
    daily_rets = daily_rets[np.isfinite(daily_rets)]
    sharpe = float(np.mean(daily_rets) / np.std(daily_rets) * math.sqrt(252.0)) if len(daily_rets) > 5 and np.std(daily_rets) > 0 else 0.0
    peak = np.maximum.accumulate(eq_arr) if len(eq_arr) else np.array([1.0])
    dd = eq_arr / np.where(peak > 0, peak, 1.0) - 1.0
    mdd = float(np.min(dd)) if len(dd) else 0.0
    calmar = float(cagr / abs(mdd)) if mdd < -1e-6 else 0.0

    rets = [tr["net_return"] for tr in trades]
    win_rate = float(np.mean([r > 0 for r in rets])) if rets else 0.0
    big_50 = sum(1 for r in rets if r >= 0.50)
    big_100 = sum(1 for r in rets if r >= 1.00)
    avg_hold = float(np.mean([tr["hold_days"] for tr in trades])) if trades else 0.0

    # Yearly breakdown
    yearly: Dict[str, float] = {}
    years = sorted({d[:4] for d in eq_dates})
    for yr in years:
        pts = [e for d, e in equity_curve if d.startswith(yr)]
        if len(pts) >= 2 and pts[0] > 0:
            yearly[yr] = round((pts[-1] / pts[0] - 1.0) * 100.0, 1)

    # Top-1 stock excluded check (honest concentration audit)
    by_sym_pnl: Dict[str, float] = {}
    for tr in trades:
        by_sym_pnl[tr["symbol"]] = by_sym_pnl.get(tr["symbol"], 0.0) + tr["pnl"]
    top_sym = max(by_sym_pnl.items(), key=lambda x: x[1])[0] if by_sym_pnl else ""
    top_pnl = by_sym_pnl.get(top_sym, 0.0)
    ex_top1_ret = float((eq_arr[-1] - max(top_pnl, 0.0)) / init_cash - 1.0) if len(eq_arr) else 0.0

    return {
        "total_return_pct": round(tot_ret * 100.0, 1),
        "cagr_pct": round(cagr * 100.0, 1),
        "sharpe": round(sharpe, 2),
        "mdd_pct": round(mdd * 100.0, 1),
        "calmar": round(calmar, 2),
        "n_trades": len(trades),
        "win_rate_pct": round(win_rate * 100.0, 1),
        "avg_ret_pct": round(float(np.mean(rets)) * 100.0, 1) if rets else 0.0,
        "avg_hold_days": round(avg_hold, 1),
        "baggers_50pct": big_50,
        "baggers_100pct": big_100,
        "top_symbol": top_sym,
        "ex_top1_return_pct": round(ex_top1_ret * 100.0, 1),
        "yearly": yearly,
        "equity_curve": [(d, round(e / init_cash * 100.0, 2)) for d, e in equity_curve[::5]] + (
            [(equity_curve[-1][0], round(equity_curve[-1][1] / init_cash * 100.0, 2))] if equity_curve else []
        ),
        "top_trades": sorted(trades, key=lambda x: x["net_return"], reverse=True)[:12],
        "worst_trades": sorted(trades, key=lambda x: x["net_return"])[:6],
    }


def audit_five_education_cases(
    kr_panel: MarketPanel,
    kr_sector_map: Dict[str, str],
    kr_sctx: dict,
    kr_eng: dict,
    us_panel: MarketPanel,
    us_sector_map: Dict[str, str],
    us_sctx: dict,
    us_eng: dict,
) -> List[dict]:
    """Verify exact causal signal trigger dates, prices & forward peak gains on the user's 5 benchmark charts."""
    targets = [
        ("KR", "082740", "한화엔진", "2024-09-01", "2026-12-18"),
        ("KR", "053800", "안랩", "2025-10-01", "2026-12-18"),
        ("KR", "329180", "HD현대중공업", "2024-06-01", "2026-12-18"),
        ("KR", "263860", "지니언스", "2024-11-01", "2026-12-18"),
        ("US", "TSLA", "테슬라", "2022-11-01", "2026-12-18"),
    ]
    rows: List[dict] = []
    for mkt, sym, label, d0, d1 in targets:
        panel = kr_panel if mkt == "KR" else us_panel
        sctx = kr_sctx if mkt == "KR" else us_sctx
        eng = kr_eng if mkt == "KR" else us_eng
        smap = kr_sector_map if mkt == "KR" else us_sector_map
        if sym not in panel.symbols:
            continue
        si = panel.symbols.index(sym)
        hits: List[dict] = []
        last_hit_t = -999
        for t, d_str in enumerate(panel.dates):
            if d_str < d0 or d_str > d1:
                continue
            matched = [ek for ek in ("E1", "E2", "E3", "E4") if eng[ek][t, si]]
            if not matched or (t - last_hit_t) < 25:
                continue
            last_hit_t = t
            entry_p = float(panel.open[t + 1, si]) if (t + 1 < len(panel.dates) and np.isfinite(panel.open[t + 1, si])) else float(panel.close[t, si])
            fwd_end = min(len(panel.dates), t + 1 + 180)
            fwd_max = float(np.nanmax(panel.high[t + 1 : fwd_end, si])) if t + 1 < fwd_end else entry_p
            fwd_peak_pct = (fwd_max / entry_p - 1.0) * 100.0 if entry_p > 0 else 0.0
            hits.append({
                "signal_date": d_str,
                "engines": "+".join(matched),
                "entry_open": round(entry_p, 2),
                "sector_score": round(float(sctx["sym_sector_score"][t, si]), 1),
                "fwd_180d_peak_pct": round(fwd_peak_pct, 1),
            })
        rows.append({
            "market": mkt,
            "symbol": sym,
            "name": label,
            "sector": smap[sym],
            "hit_count": len(hits),
            "hits": hits,
        })
    return rows


def scan_current_surge_candidates(
    panel: MarketPanel,
    meta: Dict[str, dict],
    sector_map: Dict[str, str],
    sctx: dict,
    eng: dict,
    fund_panel: Dict[str, np.ndarray],
    trade_sym_mask: np.ndarray,
    lookback_days: int = 10,
) -> dict:
    """Scan latest confirmed trading date (and past 10 trading days) for live future-surge candidates."""
    T, N = panel.close.shape
    t_last = T - 1
    as_of = panel.dates[t_last]

    # 1) Current Industry Outlook Ranking
    sec_rows: List[dict] = []
    for si, sec in enumerate(sctx["sectors"]):
        idxs = sctx["sec_to_indices"][sec]
        sc = float(sctx["outlook_score"][t_last, si])
        fs = float(sctx["fund_score"][t_last, si])
        fl = float(sctx["flow_score"][t_last, si])
        sd = float(sctx["seed_score"][t_last, si])
        op = float(sctx["sec_op_yoy"][t_last, si])
        roe = float(sctx["sec_roe"][t_last, si])
        de = float(sctx["sec_dvol_exp"][t_last, si])
        rs = float(sctx["sec_ex_rs"][t_last, si])
        grade = "주도전망" if sc >= 62.0 else ("중립" if sc >= 42.0 else "소외·부진")
        sec_rows.append({
            "sector": sec,
            "count": len(idxs),
            "outlook_score": round(sc, 1),
            "grade": grade,
            "fund_score": round(fs, 1),
            "flow_score": round(fl, 1),
            "seed_score": round(sd, 1),
            "median_op_yoy_pct": round(op * 100.0, 1) if np.isfinite(op) else None,
            "median_roe_pct": round(roe * 100.0, 1) if np.isfinite(roe) else None,
            "dvol_expansion_x": round(de, 2) if np.isfinite(de) else None,
            "excess_rs_pct": round(rs * 100.0, 1) if np.isfinite(rs) else None,
        })
    sec_rows.sort(key=lambda x: x["outlook_score"], reverse=True)

    # 2) Current Candidates (triggered within last `lookback_days` AND in outlook >= 50 sector AND fund_ok)
    cands: List[dict] = []
    for si in range(N):
        if not trade_sym_mask[si]:
            continue
        sym = panel.symbols[si]
        sec = sector_map[sym]
        sec_sc = float(sctx["sym_sector_score"][t_last, si])
        if sec_sc < 50.0 or not bool(eng["fund_ok"][t_last, si]):
            continue
        # Check most recent trigger within lookback window
        hit_t = None
        hit_engines: List[str] = []
        for t in range(t_last, max(t_last - lookback_days, 0), -1):
            ms = [ek for ek in ("E1", "E2", "E3", "E4") if eng[ek][t, si]]
            if ms:
                hit_t = t
                hit_engines = ms
                break
        if hit_t is None:
            continue

        cl = float(panel.close[t_last, si])
        ref_low = float(eng["m0_low"][hit_t, si]) if np.isfinite(eng["m0_low"][hit_t, si]) else cl * 0.88
        sl_p = max(cl * 0.85, min(cl * 0.93, ref_low * 0.97))
        h252 = float(eng["high_252_all"][t_last, si]) if np.isfinite(eng["high_252_all"][t_last, si]) else cl
        dd_from_high = (cl / h252 - 1.0) * 100.0 if h252 > 0 else 0.0
        has_f = bool(fund_panel.get("has_fund", np.zeros((T, N)))[t_last, si] > 0.5)
        pbr = float(fund_panel.get("pbr", np.full((T, N), np.nan))[t_last, si]) if has_f else float("nan")
        per = float(fund_panel.get("per", np.full((T, N), np.nan))[t_last, si]) if has_f else float("nan")
        roe = float(fund_panel.get("roe", np.full((T, N), np.nan))[t_last, si]) if has_f else float("nan")
        opy = float(fund_panel.get("op_growth", np.full((T, N), np.nan))[t_last, si]) if has_f else float("nan")
        m0_r = float(eng["m0_ret"][t_last, si]) * 100.0 if np.isfinite(eng["m0_ret"][t_last, si]) else 0.0
        vr = float(eng["m0_vol"][t_last, si] / eng["vol_126_avg"][t_last, si]) if (
            np.isfinite(eng["m0_vol"][t_last, si]) and np.isfinite(eng["vol_126_avg"][t_last, si]) and eng["vol_126_avg"][t_last, si] > 0
        ) else 1.0
        comp = float(eng["base_rank"][hit_t, si]) * 100.0

        cands.append({
            "market": panel.market,
            "symbol": sym,
            "name": str((meta.get(sym) or {}).get("name") or sym),
            "tier": str((meta.get(sym) or {}).get("tier") or (meta.get(sym) or {}).get("group") or ""),
            "sector": sec,
            "sector_outlook": round(sec_sc, 1),
            "engines": "+".join(hit_engines),
            "signal_date": panel.dates[hit_t],
            "close": round(cl, 2),
            "stop_loss": round(sl_p, 2),
            "sl_pct": round((sl_p / cl - 1.0) * 100.0, 1),
            "ret_1m_pct": round(m0_r, 1),
            "vol_ratio_6m": round(vr, 2),
            "dd_from_52w_pct": round(dd_from_high, 1),
            "pbr": round(pbr, 2) if np.isfinite(pbr) else None,
            "per": round(per, 1) if np.isfinite(per) else None,
            "roe_pct": round(roe * 100.0, 1) if np.isfinite(roe) else None,
            "op_yoy_pct": round(opy * 100.0, 1) if np.isfinite(opy) else None,
            "composite_score": round(comp, 1),
        })

    cands.sort(key=lambda x: (x["sector_outlook"] * 0.55 + x["composite_score"] * 0.45), reverse=True)
    return {"as_of_date": as_of, "sector_ranking": sec_rows, "candidates": cands[:25]}


def render_dashboard_html(study: dict, out_html: Path) -> None:
    """Build interactive self-contained HTML dashboard (validated with JavaScriptCore)."""
    data_json = json.dumps(study, ensure_ascii=False).replace("</", "<\\/")
    html = f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>산업별 전망 + 4대 급등초입 엔진 백테스트 &amp; 미래 급등주 발굴기 (PAPER ONLY)</title>
<style>
  :root {{ --bg:#0b1020; --card:#131a2e; --border:#233055; --txt:#e8eefc; --muted:#93a4c8; --accent:#4ea1ff; --good:#22c55e; --warn:#f59e0b; --bad:#ef4444; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,'Apple SD Gothic Neo','Malgun Gothic',sans-serif; background:var(--bg); color:var(--txt); line-height:1.5; }}
  .wrap {{ max-width:1360px; margin:0 auto; padding:22px; }}
  h1 {{ margin:0 0 6px; font-size:24px; }}
  .sub {{ color:var(--muted); font-size:13px; margin-bottom:18px; }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:700; margin-right:4px; }}
  .b-good {{ background:rgba(34,197,94,.16); color:#4ade80; border:1px solid rgba(34,197,94,.35); }}
  .b-warn {{ background:rgba(245,158,11,.16); color:#fbbf24; border:1px solid rgba(245,158,11,.35); }}
  .b-bad {{ background:rgba(239,68,68,.16); color:#f87171; border:1px solid rgba(239,68,68,.35); }}
  .b-info {{ background:rgba(78,161,255,.16); color:#7cc0ff; border:1px solid rgba(78,161,255,.35); }}
  .tabs {{ display:flex; gap:8px; margin-bottom:16px; flex-wrap:wrap; }}
  .tab {{ background:var(--card); border:1px solid var(--border); color:var(--txt); padding:8px 16px; border-radius:10px; cursor:pointer; font-weight:700; font-size:13px; }}
  .tab.active {{ background:var(--accent); color:#041226; border-color:var(--accent); }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:16px 18px; margin-bottom:16px; }}
  .card h2 {{ margin:0 0 10px; font-size:16px; }}
  .grid2 {{ display:grid; grid-template-columns:1fr 1fr; gap:14px; }}
  @media (max-width:960px) {{ .grid2 {{ grid-template-columns:1fr; }} }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
  th, td {{ padding:7px 8px; border-bottom:1px solid #1e2948; text-align:right; white-space:nowrap; }}
  th:first-child, td:first-child, th.left, td.left {{ text-align:left; }}
  th {{ color:var(--muted); font-weight:600; background:#0f1628; position:sticky; top:0; }}
  .pos {{ color:#4ade80; font-weight:700; }}
  .neg {{ color:#f87171; font-weight:700; }}
  .scroll {{ overflow-x:auto; max-height:460px; overflow-y:auto; }}
  canvas {{ width:100%; height:260px; display:block; background:#0c1224; border-radius:10px; }}
  .note {{ font-size:12px; color:var(--muted); background:#0f1628; border-left:3px solid var(--warn); padding:10px 12px; border-radius:6px; margin-top:8px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>🚀 산업별 전망 + 4대 급등초입 엔진 백테스트 &amp; 미래 급등주 발굴기</h1>
  <div class="sub">
    <span class="badge b-warn">PAPER ONLY · 실주문 차단</span>
    <span class="badge b-info">5개 교육 차트 정량화 (한화엔진·안랩·HD현대중공업·지니언스·테슬라)</span>
    <span class="badge b-good">무누수 Point-in-Time 산업 재무·자금 전망</span>
    생성일: {study["generated_at_kst"]} · 최신 확정 기준일: {study["as_of_date"]}
  </div>

  <div class="tabs">
    <button class="tab active" id="btnKR" onclick="switchMarket('KR')">🇰🇷 국내 (대형+중형 309종목 · 15대 산업)</button>
    <button class="tab" id="btnUS" onclick="switchMarket('US')">🇺🇸 미국 (확장 284종목 · 12대 산업)</button>
  </div>

  <div class="card">
    <h2>1. 전략별 4.5년·3년·1년 백테스트 비교 (산업 전망 필터 효과 정량 검증)</h2>
    <div class="scroll"><table id="tblSummary"></table></div>
    <div style="margin-top:12px;"><canvas id="eqCanvas" width="1200" height="260"></canvas></div>
    <div class="note">※ 과거 백테스트 성과는 미래 수익을 보장하지 않습니다. 익일 시가 체결 · 국내 왕복 0.33% / 미국 0.13% 비용 반영 · 1.5배 비용 스트레스 및 1위 종목 제외 성과 병기.</div>
  </div>

  <div class="grid2">
    <div class="card">
      <h2>2. 현재 시점 산업별 전망 랭킹 (선행 자금·RS 50% + 매집신호탄 30% + 실적확인 20%)</h2>
      <div class="scroll"><table id="tblSectors"></table></div>
    </div>
    <div class="card">
      <h2>3. 5개 교육 차트 수식 적중 검증 (실제 무누수 신호 포착 시점)</h2>
      <div class="scroll"><table id="tblEdu"></table></div>
    </div>
  </div>

  <div class="card">
    <h2>4. 최신 확정일({study["as_of_date"]}) 기준 「미래 급등 초입 후보 종목」 스캐너</h2>
    <div class="scroll"><table id="tblCands"></table></div>
  </div>
</div>

<script>
const DATA = {data_json};
let CUR_MKT = 'KR';

function fmtPct(v) {{
  if (v === null || v === undefined || Number.isNaN(v)) return '-';
  const cls = v >= 0 ? 'pos' : 'neg';
  return '<span class="' + cls + '">' + (v >= 0 ? '+' : '') + v.toFixed(1) + '%</span>';
}}

function gradeBadge(g) {{
  if (g === '주도전망') return '<span class="badge b-good">주도전망</span>';
  if (g === '중립') return '<span class="badge b-info">중립</span>';
  return '<span class="badge b-bad">소외·부진</span>';
}}

function drawEquity(models, bench) {{
  const c = document.getElementById('eqCanvas');
  const ctx = c.getContext('2d');
  const W = c.width, H = c.height;
  ctx.clearRect(0, 0, W, H);
  const colors = ['#94a3b8', '#4ea1ff', '#22c55e', '#f59e0b', '#e879f9', '#fb7185'];
  const series = [{{"name": "벤치마크(지수)", "pts": bench, "color": "#64748b"}}];
  models.forEach((m, i) => series.push({{"name": m.label, "pts": m.p45.equity_curve, "color": colors[i % colors.length]}}));
  let minY = 90, maxY = 120;
  series.forEach(s => s.pts.forEach(p => {{ if (p[1] < minY) minY = p[1]; if (p[1] > maxY) maxY = p[1]; }}));
  const pad = {{l:54, r:20, t:28, b:28}};
  const pw = W - pad.l - pad.r, ph = H - pad.t - pad.b;

  ctx.strokeStyle = '#1e2948'; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {{
    const y = pad.t + ph * (i / 4);
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(W - pad.r, y); ctx.stroke();
    const val = maxY - (maxY - minY) * (i / 4);
    ctx.fillStyle = '#93a4c8'; ctx.font = '11px sans-serif';
    ctx.fillText(val.toFixed(0), 6, y + 4);
  }}
  series.forEach((s, si) => {{
    if (!s.pts || s.pts.length < 2) return;
    ctx.strokeStyle = s.color; ctx.lineWidth = si === 0 ? 1.5 : 2.2;
    ctx.beginPath();
    s.pts.forEach((p, idx) => {{
      const x = pad.l + pw * (idx / (s.pts.length - 1));
      const y = pad.t + ph * (1 - (p[1] - minY) / Math.max(maxY - minY, 1));
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }});
    ctx.stroke();
  }});
  let lx = pad.l;
  series.forEach(s => {{
    ctx.fillStyle = s.color; ctx.fillRect(lx, 8, 12, 8);
    ctx.fillStyle = '#e8eefc'; ctx.font = '11px sans-serif';
    ctx.fillText(s.name, lx + 16, 16);
    lx += ctx.measureText(s.name).width + 32;
  }});
}}

function render() {{
  const m = DATA.markets[CUR_MKT];
  document.getElementById('btnKR').className = 'tab' + (CUR_MKT === 'KR' ? ' active' : '');
  document.getElementById('btnUS').className = 'tab' + (CUR_MKT === 'US' ? ' active' : '');

  let h = '<thead><tr><th>전략</th><th>4.5년 수익</th><th>CAGR</th><th>샤프</th><th>MDD</th><th>비용1.5x</th><th>1위제외</th><th>3년 수익</th><th>1년 수익</th><th>거래수</th><th>승률</th><th>+50%↑</th><th>+100%↑</th><th>평균보유</th></tr></thead><tbody>';
  h += '<tr><td><b>벤치마크 (' + (CUR_MKT === 'KR' ? 'KOSPI' : 'SPY') + ')</b></td><td>' + fmtPct(m.bench_45_pct) + '</td><td>-</td><td>-</td><td>' + fmtPct(m.bench_45_mdd) + '</td><td>-</td><td>-</td><td>' + fmtPct(m.bench_3y_pct) + '</td><td>' + fmtPct(m.bench_1y_pct) + '</td><td>-</td><td>-</td><td>-</td><td>-</td><td>-</td></tr>';
  m.models.forEach(row => {{
    const p = row.p45;
    h += '<tr><td><b>' + row.label + '</b></td><td>' + fmtPct(p.total_return_pct) + '</td><td>' + fmtPct(p.cagr_pct) + '</td><td>' + p.sharpe.toFixed(2) + '</td><td>' + fmtPct(p.mdd_pct) + '</td><td>' + fmtPct(row.cost15_45_pct) + '</td><td>' + fmtPct(p.ex_top1_return_pct) + '</td><td>' + fmtPct(row.p3y.total_return_pct) + '</td><td>' + fmtPct(row.p1y.total_return_pct) + '</td><td>' + p.n_trades + '</td><td>' + p.win_rate_pct.toFixed(1) + '%</td><td><b>' + p.baggers_50pct + '</b></td><td><b class="pos">' + p.baggers_100pct + '</b></td><td>' + p.avg_hold_days.toFixed(0) + '일</td></tr>';
  }});
  h += '</tbody>';
  document.getElementById('tblSummary').innerHTML = h;
  drawEquity(m.models, m.bench_curve);

  let sh = '<thead><tr><th>산업 / 섹터</th><th>등급</th><th>종합점수</th><th>실적전망</th><th>자금·RS</th><th>매집밀도</th><th>중앙 OpYoY</th><th>중앙 ROE</th><th>거래대금배수</th><th>초과RS</th></tr></thead><tbody>';
  m.scanner.sector_ranking.forEach(s => {{
    sh += '<tr><td><b>' + s.sector + '</b> (' + s.count + ')</td><td class="left">' + gradeBadge(s.grade) + '</td><td><b>' + s.outlook_score.toFixed(1) + '</b></td><td>' + s.fund_score.toFixed(1) + '</td><td>' + s.flow_score.toFixed(1) + '</td><td>' + s.seed_score.toFixed(1) + '</td><td>' + fmtPct(s.median_op_yoy_pct) + '</td><td>' + fmtPct(s.median_roe_pct) + '</td><td>' + (s.dvol_expansion_x !== null ? s.dvol_expansion_x.toFixed(2) + 'x' : '-') + '</td><td>' + fmtPct(s.excess_rs_pct) + '</td></tr>';
  }});
  sh += '</tbody>';
  document.getElementById('tblSectors').innerHTML = sh;

  let eh = '<thead><tr><th>종목</th><th>산업</th><th>신호일</th><th>엔진</th><th>진입시가</th><th>산업점수</th><th>이후 180일 최고</th></tr></thead><tbody>';
  DATA.education_audit.forEach(e => {{
    if (!e.hits || e.hits.length === 0) {{
      eh += '<tr><td><b>' + e.name + '</b> (' + e.symbol + ')</td><td class="left">' + e.sector + '</td><td colspan="5" class="left">미포착</td></tr>';
    }} else {{
      e.hits.forEach(hit => {{
        eh += '<tr><td><b>' + e.name + '</b> (' + e.symbol + ')</td><td class="left">' + e.sector + '</td><td>' + hit.signal_date + '</td><td class="left"><span class="badge b-info">' + hit.engines + '</span></td><td>' + hit.entry_open.toLocaleString() + '</td><td>' + hit.sector_score.toFixed(1) + '</td><td>' + fmtPct(hit.fwd_180d_peak_pct) + '</td></tr>';
      }});
    }}
  }});
  eh += '</tbody>';
  document.getElementById('tblEdu').innerHTML = eh;

  let ch = '<thead><tr><th>종목</th><th>산업 (전망점수)</th><th>엔진</th><th>신호일</th><th>현재가</th><th>손절선</th><th>1개월</th><th>거래량배수</th><th>52주대비</th><th>PBR</th><th>PER</th><th>ROE</th><th>OpYoY</th></tr></thead><tbody>';
  if (!m.scanner.candidates || m.scanner.candidates.length === 0) {{
    ch += '<tr><td colspan="13" class="left">현재 조건 충족 후보 0건 (현금 대기)</td></tr>';
  }} else {{
    m.scanner.candidates.forEach(c => {{
      ch += '<tr><td><b>' + c.name + '</b> (' + c.symbol + ')</td><td class="left">' + c.sector + ' <b>(' + c.sector_outlook.toFixed(0) + ')</b></td><td class="left"><span class="badge b-good">' + c.engines + '</span></td><td>' + c.signal_date + '</td><td>' + c.close.toLocaleString() + '</td><td>' + c.stop_loss.toLocaleString() + ' (' + c.sl_pct + '%)</td><td>' + fmtPct(c.ret_1m_pct) + '</td><td>' + c.vol_ratio_6m.toFixed(2) + 'x</td><td>' + fmtPct(c.dd_from_52w_pct) + '</td><td>' + (c.pbr !== null ? c.pbr.toFixed(2) : '-') + '</td><td>' + (c.per !== null ? c.per.toFixed(1) : '-') + '</td><td>' + fmtPct(c.roe_pct) + '</td><td>' + fmtPct(c.op_yoy_pct) + '</td></tr>';
    }});
  }}
  ch += '</tbody>';
  document.getElementById('tblCands').innerHTML = ch;
}}

function switchMarket(m) {{ CUR_MKT = m; render(); }}
render();
</script>
</body>
</html>
"""
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(html, encoding="utf-8")


def run_full_study() -> dict:
    OUT_STUDY_DIR.mkdir(parents=True, exist_ok=True)
    OUT_REPORT_DIR.mkdir(parents=True, exist_ok=True)

    kr_panel, kr_meta = load_expanded_kr_panel()
    us_panel, us_meta = load_expanded_us_panel()
    kr_fund_raw = load_fundamentals("KR")
    us_fund_raw = load_fundamentals("US")
    kr_fp = build_causal_fundamental_panel(kr_panel, kr_fund_raw)
    us_fp = build_causal_fundamental_panel(us_panel, us_fund_raw)

    kr_smap = build_sector_map("KR", kr_panel.symbols, kr_meta)
    us_smap = build_sector_map("US", us_panel.symbols, us_meta)
    kr_sctx = compute_causal_sector_outlook(kr_panel, kr_smap, kr_fp)
    us_sctx = compute_causal_sector_outlook(us_panel, us_smap, us_fp)
    kr_eng = build_four_surge_engines(kr_panel, kr_sctx, kr_fp)
    us_eng = build_four_surge_engines(us_panel, us_sctx, us_fp)

    # KR trade mask: 대형우량주 + 중형주 (309 stocks >= 100억/일; includes 한화엔진, 안랩, HD현대중공업, 지니언스!)
    kr_mask_309 = np.array([kr_meta[s]["tier"] in ("대형우량주", "중형주") for s in kr_panel.symbols], dtype=bool)
    kr_mask_158 = np.array([kr_meta[s]["tier"] == "대형우량주" for s in kr_panel.symbols], dtype=bool)
    us_mask_all = np.ones(len(us_panel.symbols), dtype=bool)

    periods = {
        "p45": ("2022-07-01", "2026-12-18"),
        "p3y": ("2023-12-19", "2026-12-18"),
        "p1y": ("2025-12-19", "2026-12-18"),
    }

    study_out: dict = {
        "generated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "as_of_date": kr_panel.dates[-1],
        "markets": {},
    }

    csv_rows: List[dict] = []
    for mkt, panel, meta, smap, sctx, eng, fp, main_mask in [
        ("KR", kr_panel, kr_meta, kr_smap, kr_sctx, kr_eng, kr_fp, kr_mask_309),
        ("US", us_panel, us_meta, us_smap, us_sctx, us_eng, us_fp, us_mask_all),
    ]:
        def _bench_stats(sd: str, ed: str) -> Tuple[float, float]:
            i0 = next((i for i, d in enumerate(panel.dates) if d >= sd), 0)
            i1 = next((i for i in range(len(panel.dates) - 1, -1, -1) if panel.dates[i] <= ed), len(panel.dates) - 1)
            arr = panel.bench_close[i0 : i1 + 1]
            arr = arr[np.isfinite(arr) & (arr > 0)]
            if len(arr) < 2:
                return 0.0, 0.0
            ret = float(arr[-1] / arr[0] - 1.0) * 100.0
            pk = np.maximum.accumulate(arr)
            mdd = float(np.min(arr / pk - 1.0)) * 100.0
            return round(ret, 1), round(mdd, 1)

        b45_ret, b45_mdd = _bench_stats(*periods["p45"])
        b3y_ret, _ = _bench_stats(*periods["p3y"])
        b1y_ret, _ = _bench_stats(*periods["p1y"])
        s45_i = next(i for i, d in enumerate(panel.dates) if d >= periods["p45"][0])
        b0 = float(panel.bench_close[s45_i])
        b_curve = [
            (panel.dates[i], round(float(panel.bench_close[i]) / b0 * 100.0, 2))
            for i in range(s45_i, len(panel.dates), 5)
        ] + [(panel.dates[-1], round(float(panel.bench_close[-1]) / b0 * 100.0, 2))]

        specs = [
            ("S0_차트단독_4엔진", ("E1", "E2", "E3", "E4"), 0.0, False, False, main_mask),
            ("S1_산업전망55+4엔진", ("E1", "E2", "E3", "E4"), 55.0, False, False, main_mask),
            ("S2_산업전망55+대추세(E1~E3)", ("E1", "E2", "E3"), 55.0, True, False, main_mask),
            ("S2R_산업전망55+대추세+장세방어", ("E1", "E2", "E3"), 55.0, True, True, main_mask),
            ("S3_산업전망55+대하락되돌림(E4)", ("E4",), 55.0, True, False, main_mask),
            ("S3R_산업전망55+대하락되돌림+장세방어", ("E4",), 55.0, True, True, main_mask),
        ]
        if mkt == "KR":
            specs.append(("S5_대형158_산업전망+대추세+장세방어", ("E1", "E2", "E3"), 55.0, True, True, kr_mask_158))

        models_res = []
        for label, engines, min_so, fg, reg_on, tmask in specs:
            r45 = run_surge_portfolio_backtest(
                panel, smap, sctx, eng, *periods["p45"],
                allowed_engines=engines, min_sector_outlook=min_so,
                use_fund_guard=fg, use_regime_sizing=reg_on, trade_sym_mask=tmask, cost_mult=1.0,
            )
            r45_c15 = run_surge_portfolio_backtest(
                panel, smap, sctx, eng, *periods["p45"],
                allowed_engines=engines, min_sector_outlook=min_so,
                use_fund_guard=fg, use_regime_sizing=reg_on, trade_sym_mask=tmask, cost_mult=1.5,
            )
            r3y = run_surge_portfolio_backtest(
                panel, smap, sctx, eng, *periods["p3y"],
                allowed_engines=engines, min_sector_outlook=min_so,
                use_fund_guard=fg, use_regime_sizing=reg_on, trade_sym_mask=tmask, cost_mult=1.0,
            )
            r1y = run_surge_portfolio_backtest(
                panel, smap, sctx, eng, *periods["p1y"],
                allowed_engines=engines, min_sector_outlook=min_so,
                use_fund_guard=fg, use_regime_sizing=reg_on, trade_sym_mask=tmask, cost_mult=1.0,
            )
            models_res.append({
                "label": label,
                "p45": r45,
                "cost15_45_pct": r45_c15["total_return_pct"],
                "p3y": {k: v for k, v in r3y.items() if k != "equity_curve"},
                "p1y": {k: v for k, v in r1y.items() if k != "equity_curve"},
            })
            csv_rows.append({
                "market": mkt, "strategy": label,
                "ret_45y": r45["total_return_pct"], "cagr_45y": r45["cagr_pct"],
                "sharpe_45y": r45["sharpe"], "mdd_45y": r45["mdd_pct"],
                "cost15_45y": r45_c15["total_return_pct"], "ex_top1_45y": r45["ex_top1_return_pct"],
                "ret_3y": r3y["total_return_pct"], "ret_1y": r1y["total_return_pct"],
                "n_trades": r45["n_trades"], "win_rate": r45["win_rate_pct"],
                "baggers_50": r45["baggers_50pct"], "baggers_100": r45["baggers_100pct"],
                "avg_hold_days": r45["avg_hold_days"],
            })

        scanner = scan_current_surge_candidates(panel, meta, smap, sctx, eng, fp, main_mask)
        study_out["markets"][mkt] = {
            "bench_45_pct": b45_ret,
            "bench_45_mdd": b45_mdd,
            "bench_3y_pct": b3y_ret,
            "bench_1y_pct": b1y_ret,
            "bench_curve": b_curve,
            "models": models_res,
            "scanner": scanner,
        }

    study_out["education_audit"] = audit_five_education_cases(
        kr_panel, kr_smap, kr_sctx, kr_eng, us_panel, us_smap, us_sctx, us_eng
    )

    # Save JSON, summary CSV, candidates CSV, markdown analysis, and interactive HTML dashboard
    (OUT_STUDY_DIR / "sector_surge_study.json").write_text(
        json.dumps(study_out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with (OUT_REPORT_DIR / "summary.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(csv_rows[0].keys()))
        w.writeheader()
        w.writerows(csv_rows)

    all_cands = study_out["markets"]["KR"]["scanner"]["candidates"] + study_out["markets"]["US"]["scanner"]["candidates"]
    if all_cands:
        with (OUT_REPORT_DIR / "candidates.csv").open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(all_cands[0].keys()))
            w.writeheader()
            w.writerows(all_cands)

    render_dashboard_html(study_out, OUT_REPORT_DIR / "index.html")
    _write_markdown_report(study_out, OUT_REPORT_DIR / "analysis.md")
    return study_out


def _write_markdown_report(study: dict, out_md: Path) -> None:
    lines = [
        "# 산업별 전망 기반 4대 급등초입 엔진 백테스트 및 미래 급등주 발굴 보고서 (PAPER ONLY)",
        "",
        f"- 생성 시각: `{study['generated_at_kst']}` · 기준 확정일: `{study['as_of_date']}`",
        "- 교육 차트 5종 정량화: `한화엔진(082740)` · `안랩(053800)` · `HD현대중공업(329180)` · `지니언스(263860)` · `테슬라(TSLA)`",
        "- 엄격 무누수 검증: 익일 시가 체결 · 국내 왕복 0.33% / 미국 0.13% 비용 · OpenDART/Yahoo Point-in-Time 재무만 사용.",
        "",
    ]
    for mkt in ("KR", "US"):
        m = study["markets"][mkt]
        lines.append(f"## {mkt} 백테스트 요약 (벤치마크 4.5년 {m['bench_45_pct']:+.1f}%, 3년 {m['bench_3y_pct']:+.1f}%, 1년 {m['bench_1y_pct']:+.1f}%)")
        lines.append("")
        lines.append("| 전략 | 4.5년 | CAGR | 샤프 | MDD | 비용1.5x | 1위제외 | 3년 | 1년 | 거래수 | 승률 | +50%↑ | +100%↑ |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for row in m["models"]:
            p = row["p45"]
            lines.append(
                f"| {row['label']} | {p['total_return_pct']:+.1f}% | {p['cagr_pct']:+.1f}% | {p['sharpe']:.2f} | "
                f"{p['mdd_pct']:+.1f}% | {row['cost15_45_pct']:+.1f}% | {p['ex_top1_return_pct']:+.1f}% | "
                f"{row['p3y']['total_return_pct']:+.1f}% | {row['p1y']['total_return_pct']:+.1f}% | "
                f"{p['n_trades']} | {p['win_rate_pct']:.1f}% | {p['baggers_50pct']} | {p['baggers_100pct']} |"
            )
        lines.append("")
        lines.append(f"### {mkt} 현재 시점 산업별 전망 TOP 6 ({m['scanner']['as_of_date']})")
        for s in m["scanner"]["sector_ranking"][:6]:
            lines.append(
                f"- **{s['sector']}** [{s['grade']} · 종합 {s['outlook_score']}점] "
                f"(실적 {s['fund_score']} · 자금/RS {s['flow_score']} · 매집밀도 {s['seed_score']} · 거래대금 {s['dvol_expansion_x']}x)"
            )
        lines.append("")
        lines.append(f"### {mkt} 최신 급등 초입 후보 TOP 8")
        for c in m["scanner"]["candidates"][:8]:
            lines.append(
                f"- **{c['name']}({c['symbol']})** · `{c['sector']}`({c['sector_outlook']}점) · `{c['engines']}` · "
                f"신호일 `{c['signal_date']}` · 현재가 `{c['close']:,.1f}` · 손절 `{c['stop_loss']:,.1f}({c['sl_pct']}%)` · "
                f"PBR `{c['pbr']}` / ROE `{c['roe_pct']}%` / OpYoY `{c['op_yoy_pct']}%`"
            )
        lines.append("")

    lines.append("## 5개 교육 차트 수식 적중 검증")
    for e in study["education_audit"]:
        hit_str = ", ".join(
            f"{h['signal_date']}({h['engines']} @ {h['entry_open']:,.1f}, 산업{h['sector_score']}점 -> 180일 최고 {h['fwd_180d_peak_pct']:+.1f}%)"
            for h in e["hits"]
        ) or "미포착"
        lines.append(f"- **{e['name']}({e['symbol']}, {e['sector']})**: {hit_str}")

    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    res = run_full_study()
    print("=== SECTOR SURGE STUDY COMPLETE ===")
    for mkt in ("KR", "US"):
        m = res["markets"][mkt]
        print(f"\n[{mkt}] Bench 4.5y={m['bench_45_pct']:+.1f}% (MDD {m['bench_45_mdd']:+.1f}%) | 3y={m['bench_3y_pct']:+.1f}% | 1y={m['bench_1y_pct']:+.1f}%")
        for row in m["models"]:
            p = row["p45"]
            print(
                f"  {row['label']:<34} | 4.5y={p['total_return_pct']:+7.1f}% (Sh {p['sharpe']:4.2f}, MDD {p['mdd_pct']:+6.1f}%, "
                f"c1.5x {row['cost15_45_pct']:+7.1f}%, ex1 {p['ex_top1_return_pct']:+7.1f}%) | "
                f"3y={row['p3y']['total_return_pct']:+6.1f}% | 1y={row['p1y']['total_return_pct']:+6.1f}% | "
                f"N={p['n_trades']:3d} W={p['win_rate_pct']:4.1f}% | +50%:{p['baggers_50pct']} +100%:{p['baggers_100pct']}"
            )
        print(f"  Top 5 Sectors ({m['scanner']['as_of_date']}):", [(s["sector"], s["outlook_score"], s["grade"]) for s in m["scanner"]["sector_ranking"][:5]])
        print(f"  Top 5 Candidates:", [(c["name"], c["symbol"], c["sector"], c["engines"], c["signal_date"], c["close"]) for c in m["scanner"]["candidates"][:5]])
    print("\n=== 5 EDUCATION CHART AUDIT ===")
    for e in res["education_audit"]:
        print(f"  {e['name']}({e['symbol']}): {len(e['hits'])} hits ->", [(h["signal_date"], h["engines"], h["entry_open"], h["fwd_180d_peak_pct"]) for h in e["hits"]])
