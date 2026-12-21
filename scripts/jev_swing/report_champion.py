"""Generate Markdown report and Interactive Equity-Curve HTML Dashboard for Champion Model Study."""
from __future__ import annotations

import json
from pathlib import Path
from typing import List

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
STUDY_JSON = ROOT_DIR / ".ai-observer" / "studies" / "jev-swing" / "20261220-champion-v1" / "champion_study.json"
REPORT_DIR = ROOT_DIR / "docs" / "reports" / "2026-12-20-jev-champion"


def _md_table(rows: List[dict], period: str) -> str:
    sub = [r for r in rows if r["period"] == period]
    lines = [
        "| 모델 | 유니버스 | 누적수익 | CAGR | 샤프 | MDD | 칼마 | 거래수 | 승률 | 손익비 | 비용1.5x | 1위제외 | **신규종목OOS** |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sub:
        ht = r["n_trades"] > 0
        wr = f"{r['win_rate_pct']:.1f}%" if ht else "—"
        po = f"{r['payoff_ratio']:.2f}" if ht else "—"
        ex1 = f"{r['ex_top_sym_pct']:+.2f}%" if ht else "—"
        uns = f"{r['unseen_ret_pct']:+.1f}% (-{r['unseen_mdd_pct']:.1f}%)" if r["unseen_ret_pct"] is not None else "—"
        lines.append(
            f"| **{r['model']}** | {r['universe']} | {r['cum_ret_pct']:+.2f}% | {r['cagr_pct']:+.2f}% | "
            f"{r['sharpe']:.2f} | -{r['mdd_pct']:.1f}% | {r['calmar']:.2f} | {r['n_trades']} | "
            f"{wr} | {po} | {r['cost_1.5x_pct']:+.2f}% | {ex1} | {uns} |"
        )
    return "\n".join(lines)


def _md_yearly(yearly: List[dict]) -> str:
    models = list(dict.fromkeys(r["model"] for r in yearly))
    years = ["2022H2", "2023", "2024", "2025", "2026"]
    lines = [
        "| 모델 | " + " | ".join(years) + " |",
        "|---|" + "|".join(["---:"] * len(years)) + "|",
    ]
    for m in models:
        cells = []
        for y in years:
            hit = next((r for r in yearly if r["model"] == m and r["year"] == y), None)
            cells.append(f"{hit['cum_ret_pct']:+.1f}% (-{hit['mdd_pct']:.1f}%)" if hit else "—")
        lines.append(f"| **{m}** | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def build_markdown(data: dict) -> str:
    kr, us = data["KR"], data["US"]
    lines = [
        "# 확장 유니버스(국내 543 · 미국 284) 최고 수익률 챔피언 모델 검증 보고서",
        "",
        "- 검증 규모:",
        f"  - **국내(KR):** 543종목 횡단면 10·20일 2D LightGBM 앙상블 (실제 매수: 대형우량주 `{kr['n_large']}`종목 / 대형+중형 `{kr['n_large_mid']}`종목, 중소형주 234종목 제외 · 완전 신규 OOS 검증 풀 `{kr['n_unseen_309']}`종목)",
        f"  - **미국(US):** 기존 107 → 확장 **`{us['n_expanded']}`종목** (S&P500·나스닥100·AI/반도체/전력/보안/로봇/바이오 우량주 · 완전 신규 OOS 검증 풀 `{us['n_unseen']}`종목)",
        "- 검증 원칙: **23거래일 퍼징 Walk-Forward + 4단계 장세(`BULL 100% / SIDEWAYS 50% / BEAR·SHOCK 0%`) + 왕복 비용(KR 0.33%, US 0.13%) 및 1.5배 스트레스 + 1위 종목 제외 + 완전 신규 종목 단독 OOS 검증**.",
        "- **면책:** 과거 일봉 백테스트(생존 편향 포함)이며 미래 수익을 보장하지 않습니다. 실거래 전환 전 PAPER 전진 관측이 필수입니다.",
        "",
        "---",
        "## 1. 국내장 (KR) 챔피언 모델 비교",
        "",
        "### 전체 4.5년 (`2022-07-01 ~ 2026-12-18`)",
        _md_table(kr["rows"], "full_4.5y"),
        "",
        "### 최근 3년 (`2023-12-19 ~ 2026-12-18`)",
        _md_table(kr["rows"], "recent_3y"),
        "",
        "### 최근 1년 (`2025-12-19 ~ 2026-12-18`)",
        _md_table(kr["rows"], "recent_1y"),
        "",
        "### 국내 연도별 수익률 / MDD (`2022H2 ~ 2026`)",
        _md_yearly(kr["yearly"]),
        "",
        "---",
        "## 2. 미국장 (US) 챔피언 모델 비교",
        "",
        "### 전체 4.5년 (`2022-07-01 ~ 2026-12-18`)",
        _md_table(us["rows"], "full_4.5y"),
        "",
        "### 최근 3년 (`2023-12-19 ~ 2026-12-18`)",
        _md_table(us["rows"], "recent_3y"),
        "",
        "### 최근 1년 (`2025-12-19 ~ 2026-12-18`)",
        _md_table(us["rows"], "recent_1y"),
        "",
        "### 미국 연도별 수익률 / MDD (`2022H2 ~ 2026`)",
        _md_yearly(us["yearly"]),
        "",
    ]
    return "\n".join(lines)


def build_html(data: dict) -> str:
    payload_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>확장 유니버스 챔피언 모델 · 4.5년 수익곡선 &amp; OOS 검증 대시보드</title>
<style>
  :root {{
    --bg: #0b1020; --panel: #131a2e; --panel2: #19223c; --border: #263252;
    --text: #e6ecff; --muted: #93a3c7; --green: #22c55e; --red: #ef4444;
    --amber: #f59e0b; --blue: #3b82f6; --cyan: #06b6d4; --purple: #a855f7;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 24px; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Pretendard", sans-serif;
    line-height: 1.5;
  }}
  .wrap {{ max-width: 1420px; margin: 0 auto; }}
  .topbar {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 16px; }}
  h1 {{ margin: 0; font-size: 22px; }}
  .sub {{ color: var(--muted); font-size: 13px; margin-top: 4px; }}
  .nav a {{
    color: var(--text); text-decoration: none; font-size: 12px; background: var(--panel);
    border: 1px solid var(--border); padding: 6px 12px; border-radius: 8px; margin-left: 6px;
  }}
  .nav a:hover {{ border-color: var(--blue); }}
  .controls {{ display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 16px; }}
  .seg {{ display: inline-flex; background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 3px; gap: 4px; }}
  .seg button {{
    background: transparent; border: none; color: var(--muted); padding: 7px 14px;
    border-radius: 7px; cursor: pointer; font-weight: 600; font-size: 13px;
  }}
  .seg button.active {{ background: var(--blue); color: #fff; }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 18px; margin-bottom: 18px; }}
  .card h2 {{ margin: 0 0 6px 0; font-size: 17px; }}
  .hint {{ color: var(--muted); font-size: 12px; margin-bottom: 12px; }}
  .table-wrap {{ overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12.8px; }}
  th, td {{ padding: 9px 9px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: middle; }}
  th {{ color: var(--muted); font-weight: 600; font-size: 11.8px; background: var(--panel2); white-space: nowrap; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  tr.champ {{ background: rgba(34,197,94,0.08); }}
  tr.bench {{ background: rgba(147,163,199,0.06); }}
  .pos {{ color: #4ade80; font-weight: 600; }}
  .neg {{ color: #f87171; font-weight: 600; }}
  .legend {{ display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 10px; font-size: 12px; }}
  .leg-item {{ display: inline-flex; align-items: center; gap: 6px; }}
  .leg-dot {{ width: 12px; height: 4px; border-radius: 2px; display: inline-block; }}
  svg.chart {{ width: 100%; height: 340px; background: #0d1426; border: 1px solid var(--border); border-radius: 10px; display: block; }}
  .kpi-row {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin-bottom: 16px; }}
  .kpi {{ background: var(--panel2); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; }}
  .kpi .lbl {{ color: var(--muted); font-size: 11.5px; }}
  .kpi .val {{ font-size: 20px; font-weight: 700; margin-top: 3px; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div>
      <h1>확장 유니버스 챔피언 모델 · 4.5년 수익곡선 &amp; 과적합 검증 대시보드</h1>
      <div class="sub">국내 543종목(우량158·대형+중형309) &amp; 미국 284종목 · 10·20일 Purged 2D LightGBM 앙상블 · 완전 신규종목 OOS 검증 포함</div>
    </div>
    <div class="nav">
      <a href="../2026-12-20-jev-regime/paper-dashboard.html">PAPER 계좌</a>
      <a href="../2026-12-20-jev-regime/index.html">장세·진입 차트</a>
      <a href="../2026-12-20-jev-theme/index.html">테마 순위</a>
    </div>
  </div>

  <div class="controls">
    <div class="seg" id="mktSeg">
      <button data-mkt="KR" class="active">국내장 (KR · 543 확장)</button>
      <button data-mkt="US">미국장 (US · 284 확장)</button>
    </div>
    <div class="seg" id="perSeg">
      <button data-per="full_4.5y" class="active">전체 4.5년</button>
      <button data-per="recent_3y">최근 3년</button>
      <button data-per="recent_1y">최근 1년</button>
    </div>
  </div>

  <div class="kpi-row" id="kpiRow"></div>

  <div class="card">
    <h2 id="chartTitle">4.5년 누적 수익률 곡선 비교 (비용 + 4단계 장세 반영)</h2>
    <div class="legend" id="chartLegend"></div>
    <svg class="chart" id="eqChart" viewBox="0 0 1100 340" preserveAspectRatio="none"></svg>
  </div>

  <div class="card">
    <h2 id="tblTitle">모델별 성과 및 과적합 방지 검증표</h2>
    <div class="hint">
      <strong>신규종목 OOS</strong>: 기존 108(KR)/107(US) 종목을 완전히 제외한 '처음 보는 신규 확장 종목'만으로 동일 전략을 돌린 100% Out-of-Universe 성과입니다.
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>모델</th>
            <th>유니버스</th>
            <th class="num">누적수익</th>
            <th class="num">CAGR</th>
            <th class="num">샤프</th>
            <th class="num">MDD</th>
            <th class="num">칼마</th>
            <th class="num">거래수</th>
            <th class="num">승률</th>
            <th class="num">손익비</th>
            <th class="num">비용 1.5x</th>
            <th class="num">1위제외</th>
            <th class="num">신규종목 OOS</th>
          </tr>
        </thead>
        <tbody id="perfBody"></tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <h2 id="yrTitle">연도별 수익률 / MDD 분해 (2022H2 ~ 2026)</h2>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>모델</th>
            <th class="num">2022H2</th>
            <th class="num">2023</th>
            <th class="num">2024</th>
            <th class="num">2025</th>
            <th class="num">2026</th>
          </tr>
        </thead>
        <tbody id="yrBody"></tbody>
      </table>
    </div>
    <div class="hint" style="margin-top:10px;">※ 본 결과는 과거 데이터 기반 오프라인 백테스트(생존 편향 포함)이며 미래 수익을 보장하지 않습니다.</div>
  </div>
</div>

<script>
const DATA = {payload_json};
let curMkt = 'KR';
let curPer = 'full_4.5y';

const PALETTE = ['#94a3b8', '#64748b', '#22c55e', '#38bdf8', '#f59e0b', '#a855f7', '#fb7185', '#2dd4bf', '#facc15'];

function fmtP(v) {{
  if (v === null || v === undefined) return '—';
  return (v > 0 ? '+' : '') + Number(v).toFixed(2) + '%';
}}
function clsP(v) {{
  if (v === null || v === undefined) return '';
  return v > 0 ? 'pos' : (v < 0 ? 'neg' : '');
}}

function drawChart(curvesMap) {{
  const svg = document.getElementById('eqChart');
  const leg = document.getElementById('chartLegend');
  const keys = Object.keys(curvesMap);
  let minY = 0, maxY = 10;
  let maxLen = 1;
  keys.forEach(function(k) {{
    const pts = curvesMap[k];
    if (pts.length > maxLen) maxLen = pts.length;
    pts.forEach(function(p) {{
      if (p['r'] < minY) minY = p['r'];
      if (p['r'] > maxY) maxY = p['r'];
    }});
  }});
  const pad = Math.max((maxY - minY) * 0.08, 5);
  minY -= pad; maxY += pad;
  const W = 1100, H = 340, L = 58, R = 20, T = 18, B = 28;
  const xOf = function(i, n) {{ return L + (i / Math.max(n - 1, 1)) * (W - L - R); }};
  const yOf = function(v) {{ return T + (1 - (v - minY) / Math.max(maxY - minY, 1)) * (H - T - B); }};

  let html = '';
  for (let g = 0; g <= 4; g++) {{
    const val = minY + (maxY - minY) * (g / 4);
    const y = yOf(val);
    html += '<line x1="' + L + '" y1="' + y + '" x2="' + (W - R) + '" y2="' + y + '" stroke="#1e293b" stroke-width="1"/>';
    html += '<text x="' + (L - 6) + '" y="' + (y + 4) + '" fill="#93a3c7" font-size="11" text-anchor="end">' + val.toFixed(0) + '%</text>';
  }}
  const y0 = yOf(0);
  html += '<line x1="' + L + '" y1="' + y0 + '" x2="' + (W - R) + '" y2="' + y0 + '" stroke="#475569" stroke-dasharray="4,4" stroke-width="1"/>';

  let legHtml = '';
  keys.forEach(function(k, idx) {{
    const pts = curvesMap[k];
    const col = PALETTE[idx % PALETTE.length];
    const isBench = k.indexOf('벤치마크') >= 0 || k.indexOf('BASE') >= 0;
    const sw = isBench ? 1.6 : 2.5;
    const dash = isBench ? ' stroke-dasharray="5,4"' : '';
    const dStr = pts.map(function(p, i) {{
      return (i === 0 ? 'M' : 'L') + xOf(i, pts.length).toFixed(1) + ',' + yOf(p['r']).toFixed(1);
    }}).join(' ');
    html += '<path d="' + dStr + '" fill="none" stroke="' + col + '" stroke-width="' + sw + '"' + dash + '/>';
    const lastR = pts.length ? pts[pts.length - 1]['r'] : 0;
    legHtml += '<span class="leg-item"><span class="leg-dot" style="background:' + col + ';"></span><span>' + k + ' (' + (lastR > 0 ? '+' : '') + lastR.toFixed(1) + '%)</span></span>';
  }});

  // Date axis ticks
  const refPts = curvesMap[keys[0]] || [];
  if (refPts.length > 1) {{
    [0, 0.25, 0.5, 0.75, 1].forEach(function(frac) {{
      const i = Math.min(refPts.length - 1, Math.round(frac * (refPts.length - 1)));
      const x = xOf(i, refPts.length);
      html += '<text x="' + x + '" y="' + (H - 8) + '" fill="#93a3c7" font-size="11" text-anchor="middle">' + refPts[i]['d'] + '</text>';
    }});
  }}
  svg.innerHTML = html;
  leg.innerHTML = legHtml;
}}

function render() {{
  const m = DATA[curMkt];
  const rows = m['rows'].filter(function(r) {{ return r['period'] === curPer; }});
  const active = rows.filter(function(r) {{ return r['model'].indexOf('벤치마크') < 0; }});
  const bestRet = active.slice().sort(function(a, b) {{ return b['cum_ret_pct'] - a['cum_ret_pct']; }})[0];
  const bestSh = active.slice().sort(function(a, b) {{ return b['sharpe'] - a['sharpe']; }})[0];
  const bestCal = active.slice().sort(function(a, b) {{ return b['calmar'] - a['calmar']; }})[0];

  const perLbl = curPer === 'full_4.5y' ? '전체 4.5년' : (curPer === 'recent_3y' ? '최근 3년' : '최근 1년');
  document.getElementById('kpiRow').innerHTML =
    '<div class="kpi"><div class="lbl">확장 유니버스 (' + curMkt + ')</div><div class="val">' + m['n_expanded'] + '종목</div></div>' +
    '<div class="kpi"><div class="lbl">' + perLbl + ' 최고 수익률 모델</div><div class="val pos">' + fmtP(bestRet['cum_ret_pct']) + '</div><div class="lbl">' + bestRet['model'] + '</div></div>' +
    '<div class="kpi"><div class="lbl">' + perLbl + ' 최고 샤프 모델</div><div class="val" style="color:#38bdf8;">' + bestSh['sharpe'].toFixed(2) + '</div><div class="lbl">' + bestSh['model'] + ' (MDD -' + bestSh['mdd_pct'].toFixed(1) + '%)</div></div>' +
    '<div class="kpi"><div class="lbl">' + perLbl + ' 최고 칼마(수익/낙폭)</div><div class="val" style="color:#fbbf24;">' + bestCal['calmar'].toFixed(2) + '</div><div class="lbl">' + bestCal['model'] + '</div></div>';

  drawChart(m['curves_45']);

  document.getElementById('tblTitle').textContent = curMkt + ' 모델별 성과 및 과적합 검증표 (' + perLbl + ')';
  const pb = document.getElementById('perfBody');
  pb.innerHTML = '';
  rows.forEach(function(r) {{
    const tr = document.createElement('tr');
    if (r['model'] === bestCal['model'] || r['model'] === bestRet['model']) tr.className = 'champ';
    else if (r['model'].indexOf('벤치마크') >= 0) tr.className = 'bench';
    const ht = r['n_trades'] > 0;
    const uns = r['unseen_ret_pct'] !== null && r['unseen_ret_pct'] !== undefined
      ? '<span class="' + clsP(r['unseen_ret_pct']) + '">' + fmtP(r['unseen_ret_pct']) + '</span> <span style="color:#93a3c7;">(-' + r['unseen_mdd_pct'].toFixed(1) + '%)</span>'
      : '—';
    tr.innerHTML =
      '<td><strong>' + r['model'] + '</strong><div style="color:#93a3c7;font-size:11px;">' + r['desc'] + '</div></td>' +
      '<td>' + r['universe'] + '</td>' +
      '<td class="num ' + clsP(r['cum_ret_pct']) + '">' + fmtP(r['cum_ret_pct']) + '</td>' +
      '<td class="num ' + clsP(r['cagr_pct']) + '">' + fmtP(r['cagr_pct']) + '</td>' +
      '<td class="num">' + Number(r['sharpe']).toFixed(2) + '</td>' +
      '<td class="num neg">-' + Number(r['mdd_pct']).toFixed(1) + '%</td>' +
      '<td class="num">' + Number(r['calmar']).toFixed(2) + '</td>' +
      '<td class="num">' + r['n_trades'] + '</td>' +
      '<td class="num">' + (ht ? r['win_rate_pct'].toFixed(1) + '%' : '—') + '</td>' +
      '<td class="num">' + (ht ? r['payoff_ratio'].toFixed(2) : '—') + '</td>' +
      '<td class="num ' + clsP(r['cost_1.5x_pct']) + '">' + fmtP(r['cost_1.5x_pct']) + '</td>' +
      '<td class="num ' + (ht ? clsP(r['ex_top_sym_pct']) : '') + '">' + (ht ? fmtP(r['ex_top_sym_pct']) : '—') + '</td>' +
      '<td class="num">' + uns + '</td>';
    pb.appendChild(tr);
  }});

  document.getElementById('yrTitle').textContent = curMkt + ' 연도별 수익률 / MDD 분해 (2022H2 ~ 2026)';
  const yb = document.getElementById('yrBody');
  yb.innerHTML = '';
  const yModels = [];
  m['yearly'].forEach(function(r) {{ if (yModels.indexOf(r['model']) < 0) yModels.push(r['model']); }});
  const yrs = ['2022H2', '2023', '2024', '2025', '2026'];
  yModels.forEach(function(mn) {{
    const tr = document.createElement('tr');
    if (mn.indexOf('벤치마크') >= 0) tr.className = 'bench';
    let tds = '<td><strong>' + mn + '</strong></td>';
    yrs.forEach(function(y) {{
      const hit = m['yearly'].find(function(x) {{ return x['model'] === mn && x['year'] === y; }});
      if (!hit) tds += '<td class="num">—</td>';
      else tds += '<td class="num"><span class="' + clsP(hit['cum_ret_pct']) + '">' + (hit['cum_ret_pct'] > 0 ? '+' : '') + hit['cum_ret_pct'].toFixed(1) + '%</span> <span style="color:#93a3c7;font-size:11px;">(-' + hit['mdd_pct'].toFixed(1) + '%)</span></td>';
    }});
    tr.innerHTML = tds;
    yb.appendChild(tr);
  }});
}}

document.querySelectorAll('#mktSeg button').forEach(function(b) {{
  b.addEventListener('click', function() {{
    document.querySelectorAll('#mktSeg button').forEach(function(x) {{ x.classList.remove('active'); }});
    b.classList.add('active');
    curMkt = b.getAttribute('data-mkt');
    render();
  }});
}});
document.querySelectorAll('#perSeg button').forEach(function(b) {{
  b.addEventListener('click', function() {{
    document.querySelectorAll('#perSeg button').forEach(function(x) {{ x.classList.remove('active'); }});
    b.classList.add('active');
    curPer = b.getAttribute('data-per');
    render();
  }});
}});
render();
</script>
</body>
</html>
"""


def main() -> None:
    data = json.loads(STUDY_JSON.read_text(encoding="utf-8"))
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    md_p = REPORT_DIR / "analysis.md"
    html_p = REPORT_DIR / "index.html"
    md_p.write_text(build_markdown(data), encoding="utf-8")
    html_p.write_text(build_html(data), encoding="utf-8")
    print(f"Wrote {md_p}")
    print(f"Wrote {html_p}")


if __name__ == "__main__":
    main()
