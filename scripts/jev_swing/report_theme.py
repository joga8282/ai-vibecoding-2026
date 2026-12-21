"""Generate Markdown report and interactive HTML dashboard for Theme Rotation study."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
THEME_STUDY_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-theme-v1" / "theme_study.json"
THEME_REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-theme"


def _fmt_pct(val: float | None, signed: bool = True) -> str:
    if val is None:
        return "—"
    if signed:
        return f"{val:+.2f}%"
    return f"{val:.1f}%"


def _build_md_theme_table(themes: List[dict]) -> str:
    lines = [
        "| 순위 | 테마 (종목수) | 상태 | 열기점수 | 5일 수익 | 20일 수익 | 20일선 상회 | 거래대금 배수 | 대장주 (20일) | 바닥·덜 오른 후발주 (60일 위치) |",
        "|---:|---|:---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for idx, t in enumerate(themes, start=1):
        status = "★ 주도" if t["is_hot"] else "관망"
        leader = t["leader"]
        leader_txt = f"{leader['name']} ({leader['ret20_pct']:+.1f}%)"
        lag_parts = []
        for lg in t["laggards"][:3]:
            tag = " **[TH2신호]**" if lg["triggered_th2"] else ""
            lag_parts.append(f"{lg['name']}({lg['pos60_pct']:.0f}%, vol {lg['vol_ratio']:.1f}x){tag}")
        lag_txt = ", ".join(lag_parts) if lag_parts else "—"
        lines.append(
            f"| {idx} | **{t['theme']}** ({t['n_stocks']}) | {status} | {t['heat_score']:.1f} | "
            f"{t['ret5_pct']:+.2f}% | {t['ret20_pct']:+.2f}% | {t['breadth20_pct']:.1f}% | "
            f"{t['dvol_ratio']:.2f}x | {leader_txt} | {lag_txt} |"
        )
    return "\n".join(lines)


def _build_md_backtest_table(rows: List[dict], market: str, period: str) -> str:
    subset = [r for r in rows if r["market"] == market and r["period"] == period]
    lines = [
        "| 구분 | 전략 | 누적수익 | CAGR | 샤프 | MDD | 거래수 | 승률 | 손익비 | 평균보유 | 비용1.5x | 1위종목제외 |",
        "|:---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in subset:
        c15 = _fmt_pct(r["cost_1.5x_pct"])
        ex1 = _fmt_pct(r["ex_top_sym_pct"]) if r["n_trades"] > 0 else "—"
        wr = f"{r['win_rate_pct']:.1f}%" if r["n_trades"] > 0 else "—"
        po = f"{r['payoff_ratio']:.2f}" if r["n_trades"] > 0 else "—"
        hd = f"{r['avg_hold_days']:.1f}일" if r["n_trades"] > 0 else "—"
        lines.append(
            f"| {r['horizon']} | **{r['strategy']}** | {r['cum_ret_pct']:+.2f}% | {r['cagr_pct']:+.2f}% | "
            f"{r['sharpe']:.2f} | -{r['mdd_pct']:.1f}% | {r['n_trades']} | {wr} | {po} | {hd} | {c15} | {ex1} |"
        )
    return "\n".join(lines)


def build_markdown(data: dict) -> str:
    kr_reg = data["current_regimes"]["KR"]
    us_reg = data["current_regimes"]["US"]
    kr_asof = data["latest_themes"]["KR"]["as_of_date"]
    us_asof = data["latest_themes"]["US"]["as_of_date"]

    kr_theme_tbl = _build_md_theme_table(data["latest_themes"]["KR"]["themes"])
    us_theme_tbl = _build_md_theme_table(data["latest_themes"]["US"]["themes"])
    kr_45_tbl = _build_md_backtest_table(data["rows"], "KR", "full_4.5y")
    kr_3y_tbl = _build_md_backtest_table(data["rows"], "KR", "recent_3y")
    us_45_tbl = _build_md_backtest_table(data["rows"], "US", "full_4.5y")
    us_3y_tbl = _build_md_backtest_table(data["rows"], "US", "recent_3y")

    return f"""# 테마 순환매(주도 테마 열기 · 대장주 vs 바닥 후발주 키맞추기) 정량 검증 보고서

- 기준 데이터: 215종목(국내 108종목 13개 테마 · 미국 107종목 12개 테마), 일봉 2021-04/05 ~ {kr_asof}
- 평가 원칙: **엄격한 무누수(t일 종가 기준 테마 열기·대장주·후발주 산출 → t+1일 시가 체결)**, 4상태 장세 비중 조절(`BULL 100% / SIDEWAYS 50% / BEAR·SHOCK 0%`), 국내 왕복 0.33% · 미국 왕복 0.13% 비용 반영, 과거 백테스트(생존 편향 포함)이며 수익을 보장하지 않음.

## 1. 오늘({kr_asof} 종가) 장세 및 주도 테마 순위

### 국내장 현재 장세: `{kr_reg['regime_label']}` (비중 {kr_reg['size_pct']}%)
> {kr_reg['reason']}

{kr_theme_tbl}

### 미국장 현재 장세: `{us_reg['regime_label']}` (비중 {us_reg['size_pct']}%)
> {us_reg['reason']} (※ 미국장은 현재 하락장 구간이므로 주도 테마·후발주 신호는 **관측 참고용**이며 신규 매수는 장세 회복 전까지 차단됩니다.)

{us_theme_tbl}

## 2. 4.5년 · 3년 테마 전략 백테스트 비교 (기존 비테마 전략 대비)

### 국내장 (KR) — 전체 4.5년
{kr_45_tbl}

### 국내장 (KR) — 최근 3년
{kr_3y_tbl}

### 미국장 (US) — 전체 4.5년
{us_45_tbl}

### 미국장 (US) — 최근 3년
{us_3y_tbl}

## 3. 정직한 진단: 국내와 미국에서 정반대로 나타난 핵심 결과

1. **미국장에서는 "주도 테마 바닥 후발주(TH2)"가 대장주 추격(TH1)을 압도했습니다.**
   - 미국 중기 스윙 4.5년 기준 `TH2_주도테마_바닥후발주`는 **+47.45% (샤프 0.77, MDD -12.8%, 손익비 2.25, 비용1.5x +45.21%)**를 기록한 반면, `TH1_주도테마_대장주돌파`는 **-9.82% (MDD -30.0%)**로 큰 손실이 났습니다.
   - 미국 대형주는 테마 전체가 20일 이상 달궈진 뒤 대장주를 추격하면 단기 평균회귀(차익실현)에 걸리기 쉽지만, 이미 자금이 확인된 테마 안에서 덜 오른 우량 후발주에 거래량이 붙을 때 진입하는 키맞추기는 훨씬 낮은 낙폭(-12.8%)으로 안정적으로 작동했습니다.
2. **국내장에서는 순수 테마 후발주(TH2)가 부진(+0.78% / 3년 -6.96%)했고, 대장주·통합형(TH1/TH4)이 유리했습니다.**
   - 국내 대형·중형주에서는 주도 테마 안에서도 대장주 대비 5%p 이상 뒤처진 종목이 펀더멘털 열위·만년 소외주인 경우가 많았고, `KR_BOT5`(+79.34%, MDD -14.8%)의 핵심 안전장치였던 **장기 추세선(`종가 > 120일선`) 확인**이 빠졌기 때문입니다.
3. **단기 3~5일 후발주 매매는 한·미 모두 마이너스(KR -18.62%, US -2.15%)였습니다.**
   - 테마 키맞추기 순환매는 하루이틀 반짝 반등이 아니라 평균 10~17거래일 스윙 보유 시에만 손익비(2.0~2.25)가 확보되었습니다.
4. **결론 및 실전 활용 권장안**
   - 모든 매매를 테마 전용 필터로 강제 제한하면(테마 전체가 20일 동안 달궈지길 기다리느라 진입이 늦어짐), 기존 215종목 전체 기준 전략(`KR_A2`, `KR_BOT5`, `US_B1`, `US_BOT1`)보다 총수익·샤프가 낮았습니다.
   - 따라서 **기존 6개 PAPER 스윙 전략은 그대로 유지**하고, 본 **테마 열기·대장주·바닥 후발주 순위판**을 대시보드의 **장세 상황판 및 종목 확신 보조 레이어**로 활용하는 것이 가장 실용적입니다.
   - 보안·로봇·바이오 등 중소형 테마 종목을 직접 추가 관찰하고 싶다면 `scripts/jev_swing/themes.json`에 테마명과 종목코드를 추가하면 즉시 반영됩니다.

## 4. 검증 한계
- 215개 시가총액·거래대금 상위 종목 기준의 정적 테마 분류(`themes.json`)를 사용하므로 중소형 급등 테마주 효과나 상장폐지 종목은 반영되지 않았습니다(생존 편향 존재).
- 뉴스·공시 감성 점수나 실시간 수급 주체(외국인/기관 순매수)는 아직 미포함이며, 가격·거래대금·확산도(Breadth) 기반의 순수 정량 지표로만 테마 열기를 측정했습니다.
"""


def build_html(data: dict) -> str:
    payload_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>테마 순환매 · 주도 테마 &amp; 바닥 후발주 대시보드</title>
<style>
  :root {{
    --bg: #0b1020;
    --panel: #131a2e;
    --panel2: #19223c;
    --border: #263252;
    --text: #e6ecff;
    --muted: #93a3c7;
    --green: #22c55e;
    --red: #ef4444;
    --amber: #f59e0b;
    --blue: #3b82f6;
    --purple: #a855f7;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 24px;
    background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Pretendard", "Noto Sans KR", sans-serif;
    line-height: 1.5;
  }}
  .wrap {{ max-width: 1380px; margin: 0 auto; }}
  .topbar {{
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
    margin-bottom: 18px;
  }}
  h1 {{ margin: 0; font-size: 22px; font-weight: 700; }}
  .sub {{ color: var(--muted); font-size: 13px; margin-top: 4px; }}
  .nav-links {{ display: flex; gap: 8px; flex-wrap: wrap; }}
  .nav-links a {{
    color: var(--text); text-decoration: none; font-size: 12px;
    background: var(--panel); border: 1px solid var(--border);
    padding: 6px 12px; border-radius: 8px;
  }}
  .nav-links a:hover {{ border-color: var(--blue); }}
  .controls {{
    display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 16px;
  }}
  .seg {{
    display: inline-flex; background: var(--panel); border: 1px solid var(--border);
    border-radius: 10px; padding: 3px; gap: 4px;
  }}
  .seg button {{
    background: transparent; border: none; color: var(--muted);
    padding: 7px 14px; border-radius: 7px; cursor: pointer; font-weight: 600; font-size: 13px;
  }}
  .seg button.active {{ background: var(--blue); color: #fff; }}
  .regime-banner {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    padding: 14px 18px; margin-bottom: 18px;
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
  }}
  .regime-pill {{
    display: inline-flex; align-items: center; gap: 8px;
    padding: 5px 12px; border-radius: 999px; font-weight: 700; font-size: 13px;
  }}
  .reg-BULL {{ background: rgba(34,197,94,0.18); color: #4ade80; border: 1px solid rgba(34,197,94,0.4); }}
  .reg-SIDEWAYS {{ background: rgba(245,158,11,0.18); color: #fbbf24; border: 1px solid rgba(245,158,11,0.4); }}
  .reg-BEAR {{ background: rgba(239,68,68,0.18); color: #f87171; border: 1px solid rgba(239,68,68,0.4); }}
  .reg-SHOCK {{ background: rgba(168,85,247,0.22); color: #c084fc; border: 1px solid rgba(168,85,247,0.5); }}
  .card {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    padding: 18px; margin-bottom: 18px;
  }}
  .card h2 {{ margin: 0 0 6px 0; font-size: 17px; }}
  .card .hint {{ color: var(--muted); font-size: 12px; margin-bottom: 12px; }}
  .table-wrap {{ overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ padding: 10px 10px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: middle; }}
  th {{ color: var(--muted); font-weight: 600; font-size: 12px; white-space: nowrap; background: var(--panel2); }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  tr.hot-row {{ background: rgba(59,130,246,0.06); }}
  tr.base-row {{ background: rgba(168,85,247,0.06); }}
  .badge {{
    display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; white-space: nowrap;
  }}
  .badge-hot {{ background: rgba(245,158,11,0.2); color: #fbbf24; border: 1px solid rgba(245,158,11,0.45); }}
  .badge-wait {{ background: rgba(147,163,199,0.12); color: var(--muted); }}
  .badge-th2 {{ background: rgba(34,197,94,0.2); color: #4ade80; border: 1px solid rgba(34,197,94,0.45); margin-left: 4px; }}
  .heat-bar {{
    display: inline-block; width: 64px; height: 7px; background: #23304f; border-radius: 4px;
    overflow: hidden; vertical-align: middle; margin-right: 6px;
  }}
  .heat-fill {{ height: 100%; border-radius: 4px; }}
  .pill-list {{ display: flex; flex-wrap: wrap; gap: 5px; }}
  .stock-pill {{
    background: var(--panel2); border: 1px solid var(--border); border-radius: 6px;
    padding: 3px 7px; font-size: 11.5px; white-space: nowrap;
  }}
  .stock-pill.sig {{ border-color: rgba(34,197,94,0.55); background: rgba(34,197,94,0.10); }}
  .pos {{ color: #4ade80; font-weight: 600; }}
  .neg {{ color: #f87171; font-weight: 600; }}
  .grid2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 14px; }}
  .insight {{
    background: var(--panel2); border: 1px solid var(--border); border-radius: 10px; padding: 14px;
    font-size: 13px;
  }}
  .insight h3 {{ margin: 0 0 6px 0; font-size: 14px; color: #93c5fd; }}
  .footer-note {{ color: var(--muted); font-size: 12px; margin-top: 10px; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div>
      <h1>테마 순환매 · 주도 테마 열기 &amp; 바닥 후발주 대시보드</h1>
      <div class="sub">215종목(국내 13테마 · 미국 12테마) 엄격 무누수 일봉 검증 · PAPER 관측 전용</div>
    </div>
    <div class="nav-links">
      <a href="../2026-12-20-jev-regime/paper-dashboard.html">PAPER 6개 스윙 계좌 대시보드</a>
      <a href="../2026-12-20-jev-regime/index.html">장세·진입 차트 대시보드</a>
    </div>
  </div>

  <div class="controls">
    <div class="seg" id="mktSeg">
      <button data-mkt="KR" class="active">국내장 (KR · 13테마)</button>
      <button data-mkt="US">미국장 (US · 12테마)</button>
    </div>
    <div class="seg" id="perSeg">
      <button data-per="full_4.5y" class="active">백테스트: 전체 4.5년</button>
      <button data-per="recent_3y">백테스트: 최근 3년</button>
    </div>
  </div>

  <div class="regime-banner" id="regimeBanner"></div>

  <div class="card">
    <h2 id="themeTitle">오늘의 주도 테마 열기 순위 · 대장주 vs 바닥 후발주</h2>
    <div class="hint">
      열기점수 = 20일 수익률 순위(35%) + 5일 수익률 순위(25%) + 20일선 상회 확산도(25%) + 거래대금 급증 순위(15%).
      초록 테두리(<span class="pos">TH2 신호</span>)는 주도 테마 내 대장주 대비 덜 오른 바닥·중하단(60일 위치 15~68%)에서 20일선 상회 + 양봉 + 거래량 1.2배+ 수급이 확인된 종목입니다.
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th class="num">#</th>
            <th>테마 (종목수)</th>
            <th>상태</th>
            <th class="num">열기점수</th>
            <th class="num">5일 수익</th>
            <th class="num">20일 수익</th>
            <th class="num">20일선 상회</th>
            <th class="num">거래대금</th>
            <th>대장주 (20일)</th>
            <th>바닥·덜 오른 후발주 (60일 위치 · 거래량배수)</th>
          </tr>
        </thead>
        <tbody id="themeBody"></tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <h2 id="btTitle">테마 전략 vs 기존 비테마 전략 백테스트 비교</h2>
    <div class="hint">
      모든 전략에 동일한 4상태 장세 비중 조절(BULL 100% / SIDEWAYS 50% / BEAR·SHOCK 0%) 및 거래비용(KR 0.33%, US 0.13%)을 적용했습니다.
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>구분</th>
            <th>전략</th>
            <th class="num">누적수익</th>
            <th class="num">CAGR</th>
            <th class="num">샤프</th>
            <th class="num">MDD</th>
            <th class="num">거래수</th>
            <th class="num">승률</th>
            <th class="num">손익비</th>
            <th class="num">평균보유</th>
            <th class="num">비용 1.5x</th>
            <th class="num">1위종목제외</th>
          </tr>
        </thead>
        <tbody id="btBody"></tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <h2>검증 핵심 인사이트 &amp; 활용 가이드</h2>
    <div class="grid2">
      <div class="insight">
        <h3>미국장: 테마 대장 추격(-9.8%)보다 바닥 후발주 키맞추기(+47.5%, MDD -12.8%)가 압도적 우위</h3>
        미국 대형주는 테마가 20일간 달궈진 뒤 대장주(TH1)를 추격하면 평균회귀에 걸리지만, 이미 주도 테마로 확인된 섹터 안에서 덜 오른 후발주에 수급이 붙을 때 진입하는 중기 스윙(TH2, 평균 17.5일 보유)은 낙폭 -12.8%·손익비 2.25로 안정적이었습니다.
      </div>
      <div class="insight">
        <h3>국내장: 순수 후발주(TH2 +0.8%) 부진 → 장기 추세선(MA120) 및 비테마 기준 전략 우세</h3>
        국내 대형주에서 주도 테마 대비 뒤처진 종목은 실적·수급 열위인 만년 소외주가 섞여 있어, 장기 상승 추세(120일선 상회) 필터가 들어간 기존 바닥탈출(`KR_BOT5` 3년 +79.3%, MDD -14.8%)과 고변동 돌파(`KR_A2` 4.5년 +338.3%)가 훨씬 우수했습니다.
      </div>
      <div class="insight">
        <h3>단기 3~5일 테마 후발주는 한·미 모두 마이너스</h3>
        테마 순환매 키맞추기는 3~5일 단타(KR -18.6%, US -2.2%)로는 거래비용과 흔들기를 이기기 어려웠고, 최소 2~3주 스윙 호흡에서만 기대값이 플러스로 전환되었습니다.
      </div>
      <div class="insight">
        <h3>실전 권장 활용법 및 테마 커스터마이징</h3>
        기존 6개 PAPER 스윙 계좌의 규칙을 테마로 강제 축소하지 말고, 이 화면을 <strong>매일 장 마감 후 주도 섹터·대장주·후발주 수급 확인용 상황판</strong>으로 활용하세요. 중소형 보안·로봇·바이오 종목을 추가하려면 <code>scripts/jev_swing/themes.json</code>만 수정하면 됩니다.
      </div>
    </div>
    <div class="footer-note">
      ※ 본 대시보드는 과거 215종목 일봉 데이터 기반의 오프라인 연구·모의 관측 자료입니다(생존 편향 포함). 미래 수익을 보장하지 않으며 실거래 주문과 완전히 분리되어 있습니다.
    </div>
  </div>
</div>

<script>
const DATA = {payload_json};
let curMarket = 'KR';
let curPeriod = 'full_4.5y';

function fmtPct(v, signed) {{
  if (v === null || v === undefined || Number.isNaN(v)) return '—';
  const sign = signed && v > 0 ? '+' : '';
  return sign + Number(v).toFixed(2) + '%';
}}

function clsVal(v) {{
  if (v === null || v === undefined) return '';
  return v > 0 ? 'pos' : (v < 0 ? 'neg' : '');
}}

function render() {{
  const reg = DATA['current_regimes'][curMarket];
  const regCls = 'reg-' + reg['regime'];
  const warnUs = reg['size_pct'] === 0 ? ' · <strong style="color:#f87171;">신규 매수 중단(테마 신호는 관측 전용)</strong>' : '';
  document.getElementById('regimeBanner').innerHTML =
    '<div><span class="regime-pill ' + regCls + '">' + curMarket + ' 현재 장세: ' + reg['regime_label'] + ' (비중 ' + reg['size_pct'] + '%)</span>' +
    '<div class="sub" style="margin-top:6px;">기준일 ' + reg['date'] + ' · ' + reg['reason'] + warnUs + '</div></div>' +
    '<div style="text-align:right;font-size:12px;color:#93a3c7;">' +
    '벤치마크 종가: <strong style="color:#e6ecff;">' + reg['bench_close'] + '</strong> · 20일 ' + fmtPct(reg['bench_ret_20d_pct'], true) + '<br/>' +
    '20일선 상회 종목: <strong style="color:#e6ecff;">' + reg['breadth_ma20_pct'] + '%</strong> · 60일선 상회: ' + reg['breadth_ma60_pct'] + '%' +
    '</div>';

  const snap = DATA['latest_themes'][curMarket];
  document.getElementById('themeTitle').textContent =
    curMarket + ' 주도 테마 열기 순위 · 대장주 vs 바닥 후발주 (' + snap['as_of_date'] + ' 종가 기준)';

  const tBody = document.getElementById('themeBody');
  tBody.innerHTML = '';
  snap['themes'].forEach(function(t, i) {{
    const tr = document.createElement('tr');
    if (t['is_hot']) tr.className = 'hot-row';
    const heatColor = t['heat_score'] >= 70 ? '#f59e0b' : (t['heat_score'] >= 50 ? '#3b82f6' : '#64748b');
    const statusHtml = t['is_hot']
      ? '<span class="badge badge-hot">★ 주도</span>'
      : '<span class="badge badge-wait">관망</span>';
    const ld = t['leader'];
    const ldHtml = '<span class="stock-pill"><strong>' + ld['name'] + '</strong> <span class="' + clsVal(ld['ret20_pct']) + '">' +
      (ld['ret20_pct'] > 0 ? '+' : '') + ld['ret20_pct'].toFixed(1) + '%</span></span>';
    let lgHtml = '<div class="pill-list">';
    if (!t['laggards'] || t['laggards'].length === 0) {{
      lgHtml += '<span style="color:#93a3c7;">—</span>';
    }} else {{
      t['laggards'].forEach(function(lg) {{
        const sigCls = lg['triggered_th2'] ? ' sig' : '';
        const sigTag = lg['triggered_th2'] ? '<span class="badge badge-th2">TH2</span>' : '';
        lgHtml += '<span class="stock-pill' + sigCls + '">' + lg['name'] +
          ' <span style="color:#93a3c7;">60일 ' + lg['pos60_pct'].toFixed(0) + '% · vol ' + lg['vol_ratio'].toFixed(1) + 'x</span>' +
          sigTag + '</span>';
      }});
    }}
    lgHtml += '</div>';

    tr.innerHTML =
      '<td class="num">' + (i + 1) + '</td>' +
      '<td><strong>' + t['theme'] + '</strong> <span style="color:#93a3c7;font-size:11px;">(' + t['n_stocks'] + ')</span></td>' +
      '<td>' + statusHtml + '</td>' +
      '<td class="num"><span class="heat-bar"><span class="heat-fill" style="width:' + Math.min(100, Math.max(0, t['heat_score'])) + '%;background:' + heatColor + ';"></span></span>' + t['heat_score'].toFixed(1) + '</td>' +
      '<td class="num ' + clsVal(t['ret5_pct']) + '">' + fmtPct(t['ret5_pct'], true) + '</td>' +
      '<td class="num ' + clsVal(t['ret20_pct']) + '">' + fmtPct(t['ret20_pct'], true) + '</td>' +
      '<td class="num">' + t['breadth20_pct'].toFixed(1) + '%</td>' +
      '<td class="num">' + t['dvol_ratio'].toFixed(2) + 'x</td>' +
      '<td>' + ldHtml + '</td>' +
      '<td>' + lgHtml + '</td>';
    tBody.appendChild(tr);
  }});

  const perLabel = curPeriod === 'full_4.5y' ? '전체 4.5년' : '최근 3년';
  document.getElementById('btTitle').textContent = curMarket + ' 테마 전략 vs 기존 비테마 전략 백테스트 비교 (' + perLabel + ')';
  const btBody = document.getElementById('btBody');
  btBody.innerHTML = '';
  const rows = DATA['rows'].filter(function(r) {{
    return r['market'] === curMarket && r['period'] === curPeriod;
  }});
  rows.forEach(function(r) {{
    const tr = document.createElement('tr');
    if (r['horizon'] === '기존기준') tr.className = 'base-row';
    const hasTrades = r['n_trades'] > 0;
    const c15 = r['cost_1.5x_pct'];
    tr.innerHTML =
      '<td>' + r['horizon'] + '</td>' +
      '<td><strong>' + r['strategy'] + '</strong></td>' +
      '<td class="num ' + clsVal(r['cum_ret_pct']) + '">' + fmtPct(r['cum_ret_pct'], true) + '</td>' +
      '<td class="num ' + clsVal(r['cagr_pct']) + '">' + fmtPct(r['cagr_pct'], true) + '</td>' +
      '<td class="num">' + Number(r['sharpe']).toFixed(2) + '</td>' +
      '<td class="num neg">-' + Number(r['mdd_pct']).toFixed(1) + '%</td>' +
      '<td class="num">' + r['n_trades'] + '</td>' +
      '<td class="num">' + (hasTrades ? Number(r['win_rate_pct']).toFixed(1) + '%' : '—') + '</td>' +
      '<td class="num">' + (hasTrades ? Number(r['payoff_ratio']).toFixed(2) : '—') + '</td>' +
      '<td class="num">' + (hasTrades ? Number(r['avg_hold_days']).toFixed(1) + '일' : '—') + '</td>' +
      '<td class="num ' + clsVal(c15) + '">' + fmtPct(c15, true) + '</td>' +
      '<td class="num ' + (hasTrades ? clsVal(r['ex_top_sym_pct']) : '') + '">' + (hasTrades ? fmtPct(r['ex_top_sym_pct'], true) : '—') + '</td>';
    btBody.appendChild(tr);
  }});
}}

document.querySelectorAll('#mktSeg button').forEach(function(btn) {{
  btn.addEventListener('click', function() {{
    document.querySelectorAll('#mktSeg button').forEach(function(b) {{ b.classList.remove('active'); }});
    btn.classList.add('active');
    curMarket = btn.getAttribute('data-mkt');
    render();
  }});
}});

document.querySelectorAll('#perSeg button').forEach(function(btn) {{
  btn.addEventListener('click', function() {{
    document.querySelectorAll('#perSeg button').forEach(function(b) {{ b.classList.remove('active'); }});
    btn.classList.add('active');
    curPeriod = btn.getAttribute('data-per');
    render();
  }});
}});

render();
</script>
</body>
</html>
"""


def main() -> None:
    data = json.loads(THEME_STUDY_JSON.read_text(encoding="utf-8"))
    THEME_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    md_path = THEME_REPORT_DIR / "analysis.md"
    html_path = THEME_REPORT_DIR / "index.html"
    md_path.write_text(build_markdown(data), encoding="utf-8")
    html_path.write_text(build_html(data), encoding="utf-8")
    print(f"Wrote {md_path}")
    print(f"Wrote {html_path}")


if __name__ == "__main__":
    main()
