"""Generate Markdown analysis and interactive HTML dashboard for the daily swing study."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Dict, List

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from data import MARKET_CONFIG, REPORT_DIR, STUDY_DIR  # noqa: E402


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{val:+.2f}%"


def _fmt_money(market: str, val: float) -> str:
    if market == "KR":
        return f"{val:+,.0f}원"
    return f"{val:+,.2f}달러"


def build_markdown(payload: dict) -> str:
    rows = payload["summary"]
    folds = payload["folds"]

    def _table(market: str, period: str, scope: str) -> str:
        subset = [r for r in rows if r["market"] == market and r["period"] == period and r["scope"] == scope]
        lines = [
            "| 전략 | 누적수익률 | 연복리(CAGR) | 샤프 | 최대낙폭(MDD) | 거래수 | 승률 | 손익비 | 평균보유 | 비용 1.5배 | 최고종목 제외 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for r in subset:
            is_bh = r["strategy"].startswith("B&H")
            trades_str = "—" if is_bh else f"{r['n_trades']}건"
            win_str = "—" if is_bh else f"{r['win_rate_pct']:.1f}%"
            pay_str = "—" if is_bh else f"{r['payoff_ratio']:.2f}"
            hold_str = "—" if is_bh else f"{r['avg_hold_days']:.1f}일"
            ex_str = "—" if is_bh else _fmt_pct(r["ex_top_sym_pct"])
            lines.append(
                f"| {r['strategy']} | **{_fmt_pct(r['cum_ret_pct'])}** | {_fmt_pct(r['cagr_pct'])} | "
                f"{r['sharpe']:.2f} | {r['mdd_pct']:.1f}% | {trades_str} | {win_str} | {pay_str} | "
                f"{hold_str} | {_fmt_pct(r['cost_1.5x_cum_ret_pct'])} | {ex_str} |"
            )
        return "\n".join(lines)

    def _cost_table(market: str, period: str) -> str:
        subset = [
            r for r in rows
            if r["market"] == market and r["period"] == period and r["scope"] == "all_universe"
            and not r["strategy"].startswith("B&H")
        ]
        lines = [
            "| 전략 | 거래수 | 비용 전 손익(Gross) | 거래비용 | 최종 순손익(Net) | 비용/총수익 비중 |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for r in subset:
            g = r["gross_pnl"]
            c = r["total_costs"]
            n = r["net_pnl"]
            ratio = f"{(c / abs(g) * 100.0):.1f}%" if abs(g) > 1e-6 else "—"
            lines.append(
                f"| {r['strategy']} | {r['n_trades']}건 | {_fmt_money(market, g)} | "
                f"{_fmt_money(market, -c)} | **{_fmt_money(market, n)}** | {ratio} |"
            )
        return "\n".join(lines)

    def _annual_table(market: str) -> str:
        subset = [
            r for r in rows
            if r["market"] == market and r["period"] == "full_4.5y" and r["scope"] == "all_universe"
        ]
        years = sorted({y for r in subset for y in r.get("annual_pct", {})})
        header = "| 전략 | " + " | ".join(years) + " |"
        sep = "|---|" + "|".join(["---:"] * len(years)) + "|"
        lines = [header, sep]
        for r in subset:
            ann = r.get("annual_pct", {})
            vals = " | ".join(_fmt_pct(ann.get(y)) for y in years)
            lines.append(f"| {r['strategy']} | {vals} |")
        return "\n".join(lines)

    md = [
        "# 215종목 5.5년 일봉 스윙 백테스트 및 2D LightGBM 기준선 검증",
        "",
        "2026년 12월 20일 · [대화형 대시보드](index.html) · [전체 결과 CSV](summary.csv)",
        "",
        "기존 1분봉 당일 단타 백테스트가 거래비용과 고정 +1.5% 익절로 인해 전 구간 마이너스를 기록한 문제를 검증하기 위해, "
        "보유 중인 **국내 108종목·미국 107종목 × 약 5.5년 연속 일봉(2021~2026-12-18)**으로 시간축을 다일 스윙으로 전환하고 "
        "**상대강도(RS) + 지수 국면 필터 + 트레일링 청산 + 퍼징(Purged) 워크포워드 2D LightGBM**을 동일 비용·체결 규칙에서 비교했다.",
        "",
        "> **실행 계약 (미래 정보 차단):** 모든 지표·국면·모델 예측은 `t`일 종가 확정 자료만 사용한다. "
        "매수·일일 추세 이탈 청산은 **`t+1`일 시가**에 체결한다. 갭하락 손절은 시가 체결로 보수 처리하고, 거래량 0(거래정지)일은 체결을 건너뛴다. "
        "비용은 기존 연구와 동일하게 **국내 왕복 0.33%(수수료 0.03% + 슬리피지 0.10% + 매도세 0.20%)**, **미국 왕복 0.13%**를 적용하며 1.5배 스트레스 테스트를 병행한다.",
        "",
        "---",
        "",
        "## 1. 최근 3년 Out-of-Sample 성과 (`2023-12-19 ~ 2026-12-18`, 전체 종목군)",
        "",
        "### 국내 (KR · 108종목 · 초기 3,000만 원 · 최대 5종목)",
        _table("KR", "recent_3y", "all_universe"),
        "",
        "### 미국 (US · 107종목 · 초기 20,000달러 · 최대 5종목)",
        _table("US", "recent_3y", "all_universe"),
        "",
        "---",
        "",
        "## 2. 전체 4.5년 Out-of-Sample 성과 (`2022-07-01 ~ 2026-12-18`, 전체 종목군)",
        "",
        "### 국내 (KR · 4.5년)",
        _table("KR", "full_4.5y", "all_universe"),
        "",
        "### 미국 (US · 4.5년)",
        _table("US", "full_4.5y", "all_universe"),
        "",
        "---",
        "",
        "## 3. 비용 차감 전(Gross) vs 거래비용 vs 순손익(Net) (`최근 3년`)",
        "",
        "### 국내 (KR)",
        _cost_table("KR", "recent_3y"),
        "",
        "### 미국 (US)",
        _cost_table("US", "recent_3y"),
        "",
        "---",
        "",
        "## 4. 연도별 수익률 분해 (`2022H2 ~ 2026`, 전체 종목군)",
        "",
        "### 국내 (KR)",
        _annual_table("KR"),
        "",
        "### 미국 (US)",
        _annual_table("US"),
        "",
        "---",
        "",
        "## 5. 미학습 종목군 홀드아웃 검증 (`24개 제외 종목`, 최근 3년)",
        "",
        "LightGBM 학습에서 완전히 제외한 바스켓 14~17(시장별 24종목)에서만 매매한 **Out-of-Time + Out-of-Symbol** 동시 검증 결과다.",
        "",
        "### 국내 미학습 24종목",
        _table("KR", "recent_3y", "unseen_24_symbols"),
        "",
        "### 미국 미학습 24종목",
        _table("US", "recent_3y", "unseen_24_symbols"),
        "",
        "---",
        "",
        "## 6. 워크포워드 학습 구조와 한계",
        "",
        f"- **반년 주기 확장창 워크포워드:** 국내 {len(folds['KR']['all_symbols'])}개 폴드, 미국 {len(folds['US']['all_symbols'])}개 폴드. "
        "예측 대상은 `t+1 시가 → t+21 시가`(20거래일) 비용 차감 후 순수익률이며, 학습·검증 경계와 테스트 시작일 사이에 **23거래일 퍼징(Purging)**을 적용해 라벨 겹침을 원천 차단했다.",
        "- **한계 및 주의:**",
        "  1. 본 215종목 목록은 현재 시점 기준 주요 대형·유동주 편의 표본이므로 **생존 편향(Survivorship Bias)**이 존재한다. 과거 상장폐지·대형 하락 종목이 빠졌을 수 있어 절대 수익률을 미래 기댓값으로 해석하면 안 된다.",
        "  2. 수정주가 기준 일봉 시뮬레이션이며, 배당 재투자·호가 잔량·장중 급변동 체결 지연은 반영되지 않았다.",
        "  3. 이 연구는 **오프라인 1단계 기준선 검증**이며, 운영 서버·API·DB·보유분·주문·위험 한도는 변경하지 않았다. 실제 운영 반영 및 실거래 전환에는 별도 미사용 기간 검증과 사용자 승인이 필요하다.",
        "",
        "## 7. 재현 방법",
        "",
        "```sh",
        ".tools/jev-ml/bin/python -B scripts/jev_swing/run.py",
        ".tools/jev-ml/bin/python -B scripts/jev_swing/report.py",
        ".tools/jev-ml/bin/python -B -m unittest scripts/jev_swing/test_swing_study.py -v",
        "```",
    ]
    return "\n".join(md) + "\n"


def build_html(payload: dict) -> str:
    data_json = json.dumps(payload, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>JEV 215종목 5.5년 일봉 스윙 백테스트 대시보드</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --ink:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; --pos:#4ade80; --neg:#f87171; --border:#334155; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Segoe UI",sans-serif; background:var(--bg); color:var(--ink); padding:24px; line-height:1.5; }}
  .wrap {{ max-width:1280px; margin:0 auto; }}
  h1 {{ font-size:22px; margin:0 0 6px; }}
  .sub {{ color:var(--muted); font-size:13px; margin-bottom:18px; }}
  .tabs {{ display:flex; gap:8px; margin-bottom:16px; flex-wrap:wrap; }}
  .btn {{ background:var(--card); color:var(--ink); border:1px solid var(--border); padding:8px 14px; border-radius:8px; cursor:pointer; font-size:13px; }}
  .btn.active {{ background:var(--accent); color:#0f172a; border-color:var(--accent); font-weight:700; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:18px; margin-bottom:18px; }}
  .card h2 {{ font-size:16px; margin:0 0 12px; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ padding:8px 10px; border-bottom:1px solid var(--border); text-align:right; }}
  th:first-child, td:first-child {{ text-align:left; }}
  th {{ color:var(--muted); font-weight:600; }}
  .pos {{ color:var(--pos); font-weight:600; }}
  .neg {{ color:var(--neg); font-weight:600; }}
  canvas {{ width:100%; height:320px; display:block; background:#0b1220; border-radius:8px; }}
  .legend {{ display:flex; flex-wrap:wrap; gap:14px; margin-top:10px; font-size:12px; color:var(--muted); }}
  .dot {{ display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:5px; vertical-align:middle; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>215종목 5.5년 일봉 스윙 백테스트 · 2D LightGBM 기준선</h1>
  <div class="sub">익일 시가 체결 · 국내 왕복 0.33% / 미국 0.13% · 23거래일 퍼징 워크포워드 · 생존편향 주의(오프라인 연구용)</div>
  <div class="tabs">
    <button class="btn active" onclick="setFilter('KR', curPeriod, curScope, this)">국내 (KR · 108종목)</button>
    <button class="btn" onclick="setFilter('US', curPeriod, curScope, this)">미국 (US · 107종목)</button>
    <span style="width:12px"></span>
    <button class="btn active" id="p3" onclick="setPeriod('recent_3y')">최근 3년 (2023-12~2026-12)</button>
    <button class="btn" id="p4" onclick="setPeriod('full_4.5y')">전체 4.5년 (2022-07~2026-12)</button>
    <span style="width:12px"></span>
    <button class="btn active" id="sAll" onclick="setScope('all_universe')">전체 종목군</button>
    <button class="btn" id="sUnseen" onclick="setScope('unseen_24_symbols')">미학습 24종목 홀드아웃</button>
  </div>
  <div class="card">
    <h2 id="tblTitle">전략별 성과 비교</h2>
    <div style="overflow-x:auto;"><table id="summaryTable"></table></div>
  </div>
  <div class="card">
    <h2 id="chartTitle">누적 자산 곡선 (4.5년 전체 OOS, 지수=100 정규화)</h2>
    <canvas id="eqCanvas" width="1200" height="320"></canvas>
    <div class="legend" id="legend"></div>
  </div>
</div>
<script>
const DATA = {data_json};
let curMarket = 'KR', curPeriod = 'recent_3y', curScope = 'all_universe';
const COLORS = ['#94a3b8','#f87171','#fb923c','#4ade80','#38bdf8','#c084fc','#facc15'];

function fmtPct(v) {{
  if (v === null || v === undefined) return '—';
  const cls = v >= 0 ? 'pos' : 'neg';
  return `<span class="${{cls}}">${{v >= 0 ? '+' : ''}}${{v.toFixed(2)}}%</span>`;
}}

function setFilter(m, p, s, el) {{
  curMarket = m;
  document.querySelectorAll('.tabs .btn').forEach((b, idx) => {{
    if (idx < 2) b.classList.toggle('active', b === el);
  }});
  render();
}}
function setPeriod(p) {{
  curPeriod = p;
  document.getElementById('p3').classList.toggle('active', p === 'recent_3y');
  document.getElementById('p4').classList.toggle('active', p === 'full_4.5y');
  render();
}}
function setScope(s) {{
  curScope = s;
  document.getElementById('sAll').classList.toggle('active', s === 'all_universe');
  document.getElementById('sUnseen').classList.toggle('active', s === 'unseen_24_symbols');
  render();
}}

function renderTable() {{
  const rows = DATA.summary.filter(r => r.market === curMarket && r.period === curPeriod && r.scope === curScope);
  document.getElementById('tblTitle').textContent = `${{curMarket}} · ${{curPeriod === 'recent_3y' ? '최근 3년' : '전체 4.5년'}} · ${{curScope === 'all_universe' ? '전체 종목군' : '미학습 24종목'}}`;
  let html = `<thead><tr><th>전략</th><th>누적수익</th><th>CAGR</th><th>샤프</th><th>MDD</th><th>거래수</th><th>승률</th><th>손익비</th><th>평균보유</th><th>비용1.5x</th><th>최고종목제외</th></tr></thead><tbody>`;
  for (const r of rows) {{
    const bh = r.strategy.startsWith('B&H');
    html += `<tr>
      <td><b>${{r.strategy}}</b></td>
      <td>${{fmtPct(r.cum_ret_pct)}}</td>
      <td>${{fmtPct(r.cagr_pct)}}</td>
      <td>${{r.sharpe.toFixed(2)}}</td>
      <td>${{r.mdd_pct.toFixed(1)}}%</td>
      <td>${{bh ? '—' : r.n_trades + '건'}}</td>
      <td>${{bh ? '—' : r.win_rate_pct.toFixed(1) + '%'}}</td>
      <td>${{bh ? '—' : r.payoff_ratio.toFixed(2)}}</td>
      <td>${{bh ? '—' : r.avg_hold_days.toFixed(1) + '일'}}</td>
      <td>${{fmtPct(r['cost_1.5x_cum_ret_pct'])}}</td>
      <td>${{bh ? '—' : fmtPct(r.ex_top_sym_pct)}}</td>
    </tr>`;
  }}
  html += '</tbody>';
  document.getElementById('summaryTable').innerHTML = html;
}}

function renderChart() {{
  const canvas = document.getElementById('eqCanvas');
  const ctx = canvas.getContext('2d');
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  const series = DATA.equity_series[curMarket] || {{}};
  const names = Object.keys(series);
  if (!names.length) return;
  const initVal = curMarket === 'KR' ? 30000000 : 20000;
  let minV = 100, maxV = 100;
  const norm = {{}};
  for (const n of names) {{
    norm[n] = series[n].equity.map(v => v / initVal * 100);
    for (const v of norm[n]) {{ if (v < minV) minV = v; if (v > maxV) maxV = v; }}
  }}
  const pad = {{l:54, r:20, t:18, b:28}};
  const w = canvas.width - pad.l - pad.r, h = canvas.height - pad.t - pad.b;
  const range = Math.max(maxV - minV, 1);
  // Grid & 100 baseline
  ctx.strokeStyle = '#1e293b'; ctx.lineWidth = 1;
  ctx.fillStyle = '#94a3b8'; ctx.font = '11px sans-serif';
  for (let i = 0; i <= 4; i++) {{
    const v = minV + range * i / 4;
    const y = pad.t + h - (v - minV) / range * h;
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(pad.l + w, y); ctx.stroke();
    ctx.fillText(v.toFixed(0), 8, y + 4);
  }}
  const y100 = pad.t + h - (100 - minV) / range * h;
  ctx.strokeStyle = '#475569'; ctx.setLineDash([4,4]);
  ctx.beginPath(); ctx.moveTo(pad.l, y100); ctx.lineTo(pad.l + w, y100); ctx.stroke();
  ctx.setLineDash([]);

  const legend = document.getElementById('legend');
  legend.innerHTML = '';
  names.forEach((n, idx) => {{
    const arr = norm[n];
    const col = COLORS[idx % COLORS.length];
    ctx.strokeStyle = col; ctx.lineWidth = n.startsWith('B&H') ? 2.5 : 2;
    ctx.beginPath();
    arr.forEach((v, i) => {{
      const x = pad.l + (i / Math.max(arr.length - 1, 1)) * w;
      const y = pad.t + h - (v - minV) / range * h;
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }});
    ctx.stroke();
    legend.innerHTML += `<span><span class="dot" style="background:${{col}}"></span>${{n}} (${{arr[arr.length-1].toFixed(1)}})</span>`;
  }});
}}

function render() {{ renderTable(); renderChart(); }}
render();
</script>
</body>
</html>
"""


def main() -> None:
    res_path = STUDY_DIR / "results.json"
    payload = json.loads(res_path.read_text(encoding="utf-8"))
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "analysis.md").write_text(build_markdown(payload), encoding="utf-8")
    (REPORT_DIR / "index.html").write_text(build_html(payload), encoding="utf-8")
    print(f"Wrote {REPORT_DIR / 'analysis.md'} and {REPORT_DIR / 'index.html'}")


if __name__ == "__main__":
    main()
