"""Generate Interactive Regime, Buy-Rationale & Candlestick Entry/Exit Chart Dashboard."""
from __future__ import annotations

import json
import sys
from pathlib import Path

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from regime_study import REGIME_REPORT_DIR, REGIME_STUDY_DIR  # noqa: E402


def _fp(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v:+.2f}%"


def build_markdown(payload: dict) -> str:
    cr = payload["current_regimes"]
    comp = payload["comparison"]
    diag = payload["position_diagnostics"]
    plan = payload["tomorrow_plan"]

    lines = [
        "# 4단계 시장 국면 판별 · 매수 근거 · 진입 위치(바닥 vs 꼭대기) 검증 보고서",
        "",
        "2026년 12월 20일 · [대화형 차트 대시보드 열기](index.html) · [비교 CSV](comparison.csv)",
        "",
        "## 1. 현재 시장 장세 진단 (`2026-12-18` 종가 확정 기준)",
        "",
        "| 시장 | 현재 장세 | 적용 비중 | 지수 종가 | 20일선 이격 | 60일선 이격 | 20일선 상회비중 | 60일선 상회비중 | 판단 근거 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for m in ("KR", "US"):
        g = cr[m]
        lines.append(
            f"| {m} | **{g['regime_label']}** | **{g['size_pct']}%** | {g['bench_close']:,.2f} | "
            f"{g['bench_vs_ma20_pct']:+.2f}% | {g['bench_vs_ma60_pct']:+.2f}% | {g['breadth_ma20_pct']:.1f}% | "
            f"{g['breadth_ma60_pct']:.1f}% | {g['reason']} |"
        )

    lines.extend([
        "",
        "## 2. 기존 2단계(ON/OFF) vs 신규 4단계(강세 100% / 횡보 50% / 하락·충격 0%) 백테스트 (`4.5년`)",
        "",
        "| 시장 | 전략 | 국면 방식 | 누적수익률 | CAGR | 샤프 | MDD | 거래수 | 승률 | 손익비 | 비용1.5배 |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for r in comp:
        if r["period"] == "full_4.5y":
            bh = r["regime_mode"] == "벤치마크"
            tr_s = "—" if bh else f"{r['n_trades']}건"
            wr_s = "—" if bh else f"{r['win_rate_pct']:.1f}%"
            po_s = "—" if bh else f"{r['payoff_ratio']:.2f}"
            lines.append(
                f"| {r['market']} | {r['strategy']} | {r['regime_mode']} | **{_fp(r['cum_ret_pct'])}** | "
                f"{_fp(r['cagr_pct'])} | {r['sharpe']:.2f} | **{r['mdd_pct']:.1f}%** | "
                f"{tr_s} | {wr_s} | {po_s} | {_fp(r['cost_1.5x_pct'])} |"
            )

    lines.extend([
        "",
        "## 3. 과거 백테스트 진입 위치 정량 진단 ('바닥에 들어갔나, 꼭대기에서 물렸나?')",
        "",
        "- **사전 진입 위치(과거 60일 고저 대비):** 평균 **85~89%** — 즉 추세 돌파 전략이므로 60일 신고가 근처 돌파 지점에서 진입한다.",
        "- **사후 결과 분포(진입 전 40일~청산 후 15일 주가 범위 내 진입 위치):**",
        "",
        "| 전략 | 진입 위치 구간 | 거래수 | 승률 | 평균 순수익률 | 보유 중 최고 상승(MFE) | 보유 중 최대 하락(MAE) |",
        "|---|---|---:|---:|---:|---:|---:|",
    ])
    for strat, st in diag.items():
        for lbl, v in st["by_position_bucket"].items():
            lines.append(
                f"| {strat} | {lbl} | {v['count']}건 | **{v['win_rate_pct']:.1f}%** | **{_fp(v['avg_ret_pct'])}** | "
                f"+{v['avg_mfe_pct']:.1f}% | {v['avg_mae_pct']:.1f}% |"
            )

    lines.extend([
        "",
        "## 4. 내일(`2026-12-21`) 4단계 장세 적용 모의 진입 예정 및 매수 근거",
        "",
    ])
    for strat, cands in plan.items():
        lines.append(f"### {strat}")
        if not cands:
            lines.append("- 진입 예정 없음 (하락/충격 장세로 신규 진입 보류 · 현금 대기)")
        else:
            for i, c in enumerate(cands[:5], start=1):
                tag = "진입 예정" if i <= c["max_positions"] else "예비"
                lines.append(
                    f"- **{i}위 `{c['symbol']}` {c['name']}** ({tag} · 1종목 투입 비중 **{c['slot_weight_pct']}%** · 직전종가 {c['last_close']:,.0f} · 60일 고저 위치 {c['pos60_pct']}%)"
                )
                for line in c["rationale"]["summary_lines"]:
                    lines.append(f"  - {line}")
        lines.append("")

    lines.extend([
        "> **시각 차트 확인:** [대화형 차트 대시보드](index.html)에서 TOP 수익 / WORST 손실 / 최근 거래의 일봉 캔들 + 20/60일선 + 매수(▲)·매도(▼) 지점을 직접 확인할 수 있다.",
    ])
    return "\n".join(lines) + "\n"


def build_html(payload: dict) -> str:
    data_json = json.dumps(payload, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>JEV 스윙 대시보드 · 4단계 장세 · 매수 근거 · 매매 차트</title>
<style>
  :root {{
    --bg:#0b1120; --card:#131c31; --card2:#1b2640; --ink:#e2e8f0; --muted:#94a3b8;
    --border:#263354; --accent:#38bdf8; --bull:#22c55e; --side:#f59e0b; --bear:#ef4444; --shock:#e11d48;
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Segoe UI",sans-serif; background:var(--bg); color:var(--ink); padding:20px; line-height:1.5; }}
  .wrap {{ max-width:1380px; margin:0 auto; }}
  h1 {{ font-size:22px; margin:0 0 4px; }}
  .sub {{ color:var(--muted); font-size:13px; margin-bottom:16px; }}
  .grid2 {{ display:grid; grid-template-columns:1fr 1fr; gap:14px; margin-bottom:16px; }}
  @media (max-width:900px) {{ .grid2 {{ grid-template-columns:1fr; }} }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; margin-bottom:16px; }}
  .card h2 {{ font-size:16px; margin:0 0 10px; display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; }}
  .regime-card {{ border-left:5px solid var(--accent); }}
  .regime-BULL {{ border-left-color:var(--bull); }}
  .regime-SIDEWAYS {{ border-left-color:var(--side); }}
  .regime-BEAR {{ border-left-color:var(--bear); }}
  .regime-SHOCK {{ border-left-color:var(--shock); }}
  .pill {{ display:inline-block; padding:4px 10px; border-radius:999px; font-size:12px; font-weight:700; }}
  .p-BULL {{ background:#22c55e25; color:#4ade80; border:1px solid #22c55e66; }}
  .p-SIDEWAYS {{ background:#f59e0b25; color:#fbbf24; border:1px solid #f59e0b66; }}
  .p-BEAR {{ background:#ef444425; color:#f87171; border:1px solid #ef444466; }}
  .p-SHOCK {{ background:#e11d4833; color:#fb7185; border:1px solid #e11d4888; }}
  .kpi-row {{ display:grid; grid-template-columns:repeat(5,1fr); gap:8px; margin:10px 0; }}
  .kpi {{ background:var(--card2); padding:8px 10px; border-radius:8px; }}
  .kpi .k {{ font-size:11px; color:var(--muted); }}
  .kpi .v {{ font-size:14px; font-weight:700; margin-top:2px; }}
  .reason-box {{ background:#0d1526; border:1px solid var(--border); border-radius:8px; padding:10px 12px; font-size:12.5px; color:#cbd5e1; }}
  .reason-box ul {{ margin:4px 0 0 18px; padding:0; }}
  .reason-box li {{ margin:3px 0; }}
  .tabs {{ display:flex; gap:7px; flex-wrap:wrap; margin-bottom:10px; }}
  .btn {{ background:var(--card2); color:var(--ink); border:1px solid var(--border); padding:6px 12px; border-radius:8px; cursor:pointer; font-size:12.5px; }}
  .btn.active {{ background:var(--accent); color:#0b1120; border-color:var(--accent); font-weight:700; }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
  th, td {{ padding:7px 8px; border-bottom:1px solid var(--border); text-align:right; white-space:nowrap; }}
  th:nth-child(1), td:nth-child(1), th:nth-child(2), td:nth-child(2), th:nth-child(3), td:nth-child(3) {{ text-align:left; }}
  th {{ color:var(--muted); font-weight:600; }}
  .pos {{ color:#4ade80; font-weight:600; }}
  .neg {{ color:#f87171; font-weight:600; }}
  .chart-layout {{ display:grid; grid-template-columns:360px 1fr; gap:14px; }}
  @media (max-width:1020px) {{ .chart-layout {{ grid-template-columns:1fr; }} }}
  .trade-list {{ max-height:470px; overflow-y:auto; border:1px solid var(--border); border-radius:8px; background:#0d1526; }}
  .trade-item {{ padding:9px 11px; border-bottom:1px solid var(--border); cursor:pointer; font-size:12.5px; }}
  .trade-item:hover {{ background:#18243d; }}
  .trade-item.sel {{ background:#1e3a5f; border-left:3px solid var(--accent); }}
  .t-top {{ display:flex; justify-content:space-between; font-weight:700; }}
  .t-sub {{ display:flex; justify-content:space-between; font-size:11.5px; color:var(--muted); margin-top:3px; }}
  canvas {{ width:100%; height:340px; display:block; background:#090f1d; border-radius:8px; border:1px solid var(--border); }}
  .meter-wrap {{ margin-top:8px; }}
  .meter-bar {{ height:10px; background:linear-gradient(90deg, #22c55e 0%, #f59e0b 55%, #ef4444 100%); border-radius:999px; position:relative; margin:6px 0; }}
  .meter-dot {{ position:absolute; top:-4px; width:14px; height:18px; border-radius:4px; transform:translateX(-50%); border:2px solid #fff; }}
  .plan-grid {{ display:grid; grid-template-columns:repeat(auto-fill, minmax(360px, 1fr)); gap:12px; }}
  .plan-card {{ background:var(--card2); border:1px solid var(--border); border-radius:10px; padding:12px; }}
  .tag {{ display:inline-block; background:#38bdf822; color:#7dd3fc; border:1px solid #38bdf844; padding:1px 6px; border-radius:4px; font-size:11px; margin-right:4px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>JEV 스윙 대시보드 · 4단계 시장 장세 · 매수 근거 · 백테스트 매매 차트</h1>
  <div class="sub">기준일: 2026-12-18 확정 종가 → 다음 거래일: 2026-12-21 · PAPER 전용 (실주문 잠금) · 익일 시가 체결 & 갭하락 보수 손절</div>

  <!-- 1. TOP MARKET REGIME BANNER -->
  <div class="grid2" id="regimeBanner"></div>

  <!-- 2. TOMORROW PAPER BUY PLAN & RATIONALE -->
  <div class="card">
    <h2>
      <span>내일(2026-12-21) 모의 진입 예정 종목 및 매수 근거</span>
      <div class="tabs" id="planTabs" style="margin:0"></div>
    </h2>
    <div id="planContent"></div>
  </div>

  <!-- 3. INTERACTIVE BACKTEST TRADE CHART VIEWER (바닥 vs 꼭대기) -->
  <div class="card">
    <h2>
      <span>과거 백테스트 매매 차트 위치 확인 (바닥 진입 vs 꼭대기 진입)</span>
      <div class="tabs" style="margin:0">
        <button class="btn active" id="st_KR_A2" onclick="setChartStrat('KR_A2_고변동2종목')">KR A2 (2종목집중)</button>
        <button class="btn" id="st_KR_B1" onclick="setChartStrat('KR_B1_5종목분산')">KR B1 (5종목분산)</button>
        <button class="btn" id="st_US_B1" onclick="setChartStrat('US_B1_5종목스윙')">US B1 (5종목스윙)</button>
        <span style="width:8px"></span>
        <button class="btn active" id="cat_ALL" onclick="setChartCat('ALL')">전체</button>
        <button class="btn" id="cat_TOP" onclick="setChartCat('TOP 수익')">TOP 수익</button>
        <button class="btn" id="cat_WORST" onclick="setChartCat('WORST 손실')">WORST 손실</button>
        <button class="btn" id="cat_LAST" onclick="setChartCat('최근 거래')">최근 거래</button>
      </div>
    </h2>
    <div id="posSummary" style="margin-bottom:12px;overflow-x:auto"></div>
    <div class="chart-layout">
      <div class="trade-list" id="tradeList"></div>
      <div>
        <canvas id="candleCanvas" width="900" height="340"></canvas>
        <div id="tradeDetail" style="margin-top:10px"></div>
      </div>
    </div>
  </div>

  <!-- 4. 2-STATE vs 4-STATE BACKTEST TABLE -->
  <div class="card">
    <h2>
      <span>2단계(ON/OFF) vs 4단계(강세100/횡보50/하락·충격0) 백테스트 비교</span>
      <div class="tabs" style="margin:0">
        <button class="btn active" id="cp4" onclick="setCompPeriod('full_4.5y')">전체 4.5년</button>
        <button class="btn" id="cp3" onclick="setCompPeriod('recent_3y')">최근 3년</button>
      </div>
    </h2>
    <div style="overflow-x:auto"><table id="compTable"></table></div>
  </div>
</div>

<script>
const DATA = {data_json};
let curPlanKey = 'KR_A2_고변동2종목';
let curChartStrat = 'KR_A2_고변동2종목';
let curChartCat = 'ALL';
let curTradeId = null;
let curCompPeriod = 'full_4.5y';

function fp(v) {{
  if (v === null || v === undefined) return '—';
  return `<span class="${{v>=0?'pos':'neg'}}">${{v>=0?'+':''}}${{v.toFixed(2)}}%</span>`;
}}

function renderRegimeBanner() {{
  const el = document.getElementById('regimeBanner');
  let html = '';
  for (const m of ['KR', 'US']) {{
    const g = DATA.current_regimes[m];
    const cnt = DATA['regime_day_counts_4.5y'][m];
    html += `<div class="card regime-card regime-${{g.regime}}" style="margin:0">
      <h2>
        <span>${{m === 'KR' ? '국내 (KOSPI)' : '미국 (SPY)'}} 현재 장세</span>
        <span class="pill p-${{g.regime}}">${{g.regime_label}} · 투입비중 ${{g.size_pct}}%</span>
      </h2>
      <div class="kpi-row">
        <div class="kpi"><div class="k">지수 종가</div><div class="v">${{g.bench_close.toLocaleString()}}</div></div>
        <div class="kpi"><div class="k">20일선 이격</div><div class="v">${{fp(g.bench_vs_ma20_pct)}}</div></div>
        <div class="kpi"><div class="k">60일선 이격</div><div class="v">${{fp(g.bench_vs_ma60_pct)}}</div></div>
        <div class="kpi"><div class="k">20일선 상회</div><div class="v">${{g.breadth_ma20_pct.toFixed(1)}}%</div></div>
        <div class="kpi"><div class="k">전일 / 20일변동</div><div class="v">${{g.bench_ret_1d_pct >= 0 ? '+' : ''}}${{g.bench_ret_1d_pct}}% / ${{g.bench_vol_20d_pct}}%</div></div>
      </div>
      <div class="reason-box">
        <b>판단 근거 (${{g.date}} 확정):</b> ${{g.reason}}<br/>
        <span style="color:#94a3b8;font-size:11.5px">최근 4.5년 분포 — 강세 ${{cnt.BULL}}일 · 횡보 ${{cnt.SIDEWAYS}}일 · 하락 ${{cnt.BEAR}}일 · 충격 ${{cnt.SHOCK}}일</span>
      </div>
    </div>`;
  }}
  el.innerHTML = html;
}}

function renderPlanTabs() {{
  const keys = Object.keys(DATA.tomorrow_plan);
  document.getElementById('planTabs').innerHTML = keys.map(k =>
    `<button class="btn ${{k===curPlanKey?'active':''}}" onclick="setPlanKey('${{k}}')">${{k}}</button>`
  ).join('');
  const cands = DATA.tomorrow_plan[curPlanKey] || [];
  const el = document.getElementById('planContent');
  if (!cands.length) {{
    el.innerHTML = `<div class="reason-box">현재 장세가 <b>하락장(BEAR) / 충격장(SHOCK)</b> 또는 조건 충족 종목이 없어 <b>신규 매수를 보류하고 현금을 유지</b>합니다.</div>`;
    return;
  }}
  el.innerHTML = `<div class="plan-grid">` + cands.slice(0, 6).map((c, idx) => {{
    const active = idx < c.max_positions;
    const r = c.rationale;
    return `<div class="plan-card" style="border-color:${{active?'#38bdf8':'#263354'}}">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
        <div><b>#${{idx+1}} ${{c.name}}</b> <span style="color:#94a3b8">(${{c.symbol}})</span></div>
        <span class="pill ${{active?'p-BULL':'p-SIDEWAYS'}}">${{active ? '진입 예정 · 비중 ' + c.slot_weight_pct + '%' : '예비 후보'}}</span>
      </div>
      <div style="font-size:12px;color:#cbd5e1;margin-bottom:6px">
        직전종가 <b>${{c.last_close.toLocaleString()}}</b> · 손절가 <b class="neg">${{r.stop_price.toLocaleString()}}</b> · 트레일링 활성 <b class="pos">${{r.trail_activate_price.toLocaleString()}}</b>
      </div>
      <div style="margin-bottom:6px">${{r.matched_tags.map(t=>`<span class="tag">${{t}}</span>`).join('')}}</div>
      <div class="meter-wrap">
        <div style="display:flex;justify-content:space-between;font-size:11px;color:#94a3b8">
          <span>60일 바닥(0%)</span><span>현재 60일 고저 위치: <b>${{c.pos60_pct}}%</b></span><span>60일 꼭대기(100%)</span>
        </div>
        <div class="meter-bar"><div class="meter-dot" style="left:${{Math.min(100,c.pos60_pct)}}%;background:#38bdf8"></div></div>
      </div>
      <div class="reason-box" style="margin-top:8px">
        <b>정확한 매수 근거</b>
        <ul>${{r.summary_lines.map(l=>`<li>${{l}}</li>`).join('')}}</ul>
      </div>
    </div>`;
  }}).join('') + `</div>`;
}}
function setPlanKey(k) {{ curPlanKey = k; renderPlanTabs(); }}

function setChartStrat(s) {{
  curChartStrat = s;
  ['KR_A2','KR_B1','US_B1'].forEach(id => {{
    const map = {{KR_A2:'KR_A2_고변동2종목', KR_B1:'KR_B1_5종목분산', US_B1:'US_B1_5종목스윙'}};
    document.getElementById('st_' + id).classList.toggle('active', map[id] === s);
  }});
  curTradeId = null;
  renderChartSection();
}}
function setChartCat(c) {{
  curChartCat = c;
  const map = {{ALL:'ALL', TOP:'TOP 수익', WORST:'WORST 손실', LAST:'최근 거래'}};
  Object.keys(map).forEach(k => document.getElementById('cat_' + k).classList.toggle('active', map[k] === c));
  curTradeId = null;
  renderChartSection();
}}

function renderChartSection() {{
  // Position bucket summary table
  const diag = DATA.position_diagnostics[curChartStrat];
  if (diag) {{
    let th = `<table><thead><tr><th>진입 위치 구간 (전후 주가창 기준)</th><th>거래수</th><th>승률</th><th>평균 순수익률</th><th>보유중 최고상승(MFE)</th><th>보유중 최대하락(MAE)</th></tr></thead><tbody>`;
    for (const [lbl, v] of Object.entries(diag.by_position_bucket)) {{
      th += `<tr><td><b>${{lbl}}</b></td><td>${{v.count}}건</td><td>${{v.win_rate_pct.toFixed(1)}}%</td><td>${{fp(v.avg_ret_pct)}}</td><td class="pos">+${{v.avg_mfe_pct.toFixed(1)}}%</td><td class="neg">${{v.avg_mae_pct.toFixed(1)}}%</td></tr>`;
    }}
    th += `</tbody></table><div style="font-size:12px;color:#94a3b8;margin-top:6px">※ 전체 ${{diag.n_trades}}건 평균: 매수 당시 과거 60일 고저 위치 <b>${{diag.avg_pos60_prior_pct}}%</b> (신고가 돌파형) · 사후 전후 주가창 진입 위치 <b>${{diag.avg_entry_in_window_pct}}%</b> → 매도 위치 <b>${{diag.avg_exit_in_window_pct}}%</b></div>`;
    document.getElementById('posSummary').innerHTML = th;
  }}

  const list = DATA.chart_trades.filter(t => t.strategy.startsWith(curChartStrat) && (curChartCat === 'ALL' || t.category === curChartCat));
  if (!curTradeId && list.length) curTradeId = list[0].id;
  document.getElementById('tradeList').innerHTML = list.map(t => `
    <div class="trade-item ${{t.id===curTradeId?'sel':''}}" onclick="selectTrade(${{t.id}})">
      <div class="t-top">
        <span>[${{t.category}}] ${{t.name}} (${{t.symbol}})</span>
        <span class="${{t.net_ret_pct>=0?'pos':'neg'}}">${{t.net_ret_pct>=0?'+':''}}${{t.net_ret_pct.toFixed(1)}}%</span>
      </div>
      <div class="t-sub">
        <span>${{t.entry_date}} → ${{t.exit_date}} (${{t.hold_days}}일)</span>
        <span>${{t.pos_label.split(' ')[0]}} · ${{t.rationale.regime}}</span>
      </div>
    </div>
  `).join('');

  const sel = list.find(t => t.id === curTradeId) || list[0];
  if (sel) drawCandles(sel);
}}

function selectTrade(id) {{ curTradeId = id; renderChartSection(); }}

function drawCandles(tr) {{
  const cv = document.getElementById('candleCanvas'), ctx = cv.getContext('2d');
  ctx.clearRect(0, 0, cv.width, cv.height);
  const bars = tr.bars || [];
  if (!bars.length) return;

  let minP = Infinity, maxP = -Infinity;
  for (const b of bars) {{
    if (b.l < minP) minP = b.l;
    if (b.h > maxP) maxP = b.h;
    if (b.m20 && b.m20 < minP) minP = b.m20;
    if (b.m20 && b.m20 > maxP) maxP = b.m20;
    if (b.m60 && b.m60 < minP) minP = b.m60;
    if (b.m60 && b.m60 > maxP) maxP = b.m60;
  }}
  const margin = (maxP - minP) * 0.08 || 1;
  minP -= margin; maxP += margin;
  const pad = {{l:66, r:20, t:26, b:28}};
  const W = cv.width - pad.l - pad.r, H = cv.height - pad.t - pad.b;
  const xAt = i => pad.l + (i + 0.5) / bars.length * W;
  const yAt = p => pad.t + H - (p - minP) / (maxP - minP) * H;

  // Grid
  ctx.strokeStyle = '#1b2640'; ctx.lineWidth = 1; ctx.fillStyle = '#94a3b8'; ctx.font = '11px sans-serif';
  for (let k = 0; k <= 4; k++) {{
    const p = minP + (maxP - minP) * k / 4;
    const y = yAt(p);
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(pad.l + W, y); ctx.stroke();
    ctx.fillText(p >= 1000 ? Math.round(p).toLocaleString() : p.toFixed(1), 6, y + 4);
  }}

  const ei = bars.findIndex(b => b.d === tr.entry_date);
  const xi = bars.findIndex(b => b.d === tr.exit_date);

  // Shaded holding window
  if (ei >= 0 && xi >= 0) {{
    const x1 = xAt(ei), x2 = xAt(xi);
    ctx.fillStyle = tr.net_ret_pct >= 0 ? 'rgba(34,197,94,0.10)' : 'rgba(239,68,68,0.10)';
    ctx.fillRect(x1, pad.t, Math.max(x2 - x1, 4), H);
  }}

  // Candlesticks
  const cw = Math.max(2, Math.min(9, W / bars.length * 0.65));
  bars.forEach((b, i) => {{
    const x = xAt(i);
    const up = b.c >= b.o;
    ctx.strokeStyle = up ? '#4ade80' : '#f87171';
    ctx.fillStyle = up ? '#4ade80' : '#f87171';
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x, yAt(b.h)); ctx.lineTo(x, yAt(b.l)); ctx.stroke();
    const yTop = yAt(Math.max(b.o, b.c)), yBot = yAt(Math.min(b.o, b.c));
    ctx.fillRect(x - cw/2, yTop, cw, Math.max(yBot - yTop, 1.5));
  }});

  // MA20 & MA60 lines
  const drawMA = (key, col) => {{
    ctx.strokeStyle = col; ctx.lineWidth = 1.6; ctx.beginPath();
    let started = false;
    bars.forEach((b, i) => {{
      if (b[key] !== null) {{
        const x = xAt(i), y = yAt(b[key]);
        if (!started) {{ ctx.moveTo(x, y); started = true; }} else ctx.lineTo(x, y);
      }}
    }});
    ctx.stroke();
  }};
  drawMA('m20', '#38bdf8');
  drawMA('m60', '#f59e0b');

  // Entry & Exit markers
  if (ei >= 0) {{
    const ex = xAt(ei), ey = yAt(tr.entry_price);
    ctx.fillStyle = '#22c55e'; ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.moveTo(ex, ey); ctx.lineTo(ex - 7, ey + 13); ctx.lineTo(ex + 7, ey + 13); ctx.closePath();
    ctx.fill(); ctx.stroke();
    ctx.fillStyle = '#86efac'; ctx.font = 'bold 11.5px sans-serif';
    ctx.fillText(`▲ 매수 ${{tr.entry_price.toLocaleString()}}`, Math.min(ex - 20, pad.l + W - 120), Math.min(ey + 26, pad.t + H - 4));
  }}
  if (xi >= 0) {{
    const xx = xAt(xi), xy = yAt(tr.exit_price);
    ctx.fillStyle = '#ef4444'; ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.moveTo(xx, xy); ctx.lineTo(xx - 7, xy - 13); ctx.lineTo(xx + 7, xy - 13); ctx.closePath();
    ctx.fill(); ctx.stroke();
    ctx.fillStyle = '#fca5a5'; ctx.font = 'bold 11.5px sans-serif';
    ctx.fillText(`▼ 매도 ${{tr.exit_price.toLocaleString()}} (${{tr.exit_reason}})`, Math.max(pad.l + 4, Math.min(xx - 40, pad.l + W - 190)), Math.max(xy - 18, pad.t + 12));
  }}

  // Title + Legend inside canvas
  ctx.fillStyle = '#e2e8f0'; ctx.font = 'bold 12.5px sans-serif';
  ctx.fillText(`${{tr.name}} (${{tr.symbol}}) · ${{tr.entry_date}} → ${{tr.exit_date}} (${{tr.hold_days}}일) · 순수익 ${{tr.net_ret_pct>=0?'+':''}}${{tr.net_ret_pct.toFixed(2)}}%`, pad.l, 16);
  ctx.fillStyle = '#38bdf8'; ctx.fillText('— MA20', pad.l + W - 130, 16);
  ctx.fillStyle = '#f59e0b'; ctx.fillText('— MA60', pad.l + W - 65, 16);

  // X-axis date ticks
  ctx.fillStyle = '#94a3b8'; ctx.font = '10.5px sans-serif';
  [0, Math.floor(bars.length/2), bars.length - 1].forEach(idx => {{
    ctx.fillText(bars[idx].d, Math.max(pad.l, Math.min(xAt(idx) - 28, pad.l + W - 62)), cv.height - 8);
  }});

  // Detail & Entry Rationale Box
  const r = tr.rationale;
  document.getElementById('tradeDetail').innerHTML = `
    <div class="reason-box">
      <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:6px">
        <div>
          <b>매매 위치 진단:</b> <span class="pill ${{tr.entry_in_window_pct<35?'p-BULL':(tr.entry_in_window_pct<70?'p-SIDEWAYS':'p-BEAR')}}">${{tr.pos_label}}</span>
          &nbsp;사후 주가창 진입 <b>${{tr.entry_in_window_pct}}%</b> → 매도 <b>${{tr.exit_in_window_pct}}%</b>
          &nbsp;| 보유중 최고 <b class="pos">+${{tr.mfe_pct}}%</b> / 최저 <b class="neg">${{tr.mae_pct}}%</b>
        </div>
        <div>사전 60일 고저 위치: <b>${{tr.pos60_prior_pct}}%</b></div>
      </div>
      <div class="meter-bar" style="margin:6px 0 10px">
        <div class="meter-dot" title="매수 위치" style="left:${{tr.entry_in_window_pct}}%;background:#22c55e"></div>
        <div class="meter-dot" title="매도 위치" style="left:${{tr.exit_in_window_pct}}%;background:#ef4444"></div>
      </div>
      <b>당시 매수 진입 근거 (${{tr.entry_date}} 시가 체결 · 직전 신호일 기준):</b>
      <ul>${{r.summary_lines.map(s=>`<li>${{s}}</li>`).join('')}}</ul>
    </div>
  `;
}}

function setCompPeriod(p) {{
  curCompPeriod = p;
  document.getElementById('cp4').classList.toggle('active', p === 'full_4.5y');
  document.getElementById('cp3').classList.toggle('active', p === 'recent_3y');
  renderCompTable();
}}

function renderCompTable() {{
  const rows = DATA.comparison.filter(r => r.period === curCompPeriod);
  let h = `<thead><tr><th>시장</th><th>전략</th><th>국면 방식</th><th>누적수익</th><th>CAGR</th><th>샤프</th><th>MDD</th><th>거래수</th><th>승률</th><th>손익비</th><th>비용1.5x</th></tr></thead><tbody>`;
  for (const r of rows) {{
    const bh = r.regime_mode === '벤치마크';
    const hi = r.regime_mode.startsWith('신규') ? 'style="background:#172542"' : '';
    h += `<tr ${{hi}}>
      <td>${{r.market}}</td><td><b>${{r.strategy}}</b></td><td>${{r.regime_mode}}</td>
      <td>${{fp(r.cum_ret_pct)}}</td><td>${{fp(r.cagr_pct)}}</td><td>${{r.sharpe.toFixed(2)}}</td>
      <td><b>${{r.mdd_pct.toFixed(1)}}%</b></td><td>${{bh?'—':r.n_trades+'건'}}</td>
      <td>${{bh?'—':r.win_rate_pct.toFixed(1)+'%'}}</td><td>${{bh?'—':r.payoff_ratio.toFixed(2)}}</td>
      <td>${{fp(r['cost_1.5x_pct'])}}</td>
    </tr>`;
  }}
  document.getElementById('compTable').innerHTML = h + '</tbody>';
}}

renderRegimeBanner();
renderPlanTabs();
renderChartSection();
renderCompTable();
</script>
</body>
</html>
"""


def main() -> None:
    payload = json.loads((REGIME_STUDY_DIR / "regime_study.json").read_text(encoding="utf-8"))
    REGIME_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REGIME_REPORT_DIR / "analysis.md").write_text(build_markdown(payload), encoding="utf-8")
    (REGIME_REPORT_DIR / "index.html").write_text(build_html(payload), encoding="utf-8")
    print(f"Wrote {REGIME_REPORT_DIR / 'analysis.md'} and {REGIME_REPORT_DIR / 'index.html'}")


if __name__ == "__main__":
    main()
