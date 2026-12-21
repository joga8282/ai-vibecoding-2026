"""Generate Markdown analysis and interactive HTML dashboard for Direction A vs Direction B."""
from __future__ import annotations

import json
import sys
from pathlib import Path

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from ab_compare import AB_REPORT_DIR, AB_STUDY_DIR  # noqa: E402


def _fp(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v:+.2f}%"


def build_markdown(payload: dict) -> str:
    rows = payload["rows"]

    def _tbl(market: str, period: str) -> str:
        sub = [r for r in rows if r["market"] == market and r["period"] == period]
        lines = [
            "| 방향 | 전략 | 누적수익률 | CAGR | 샤프 | 칼마(CAGR/MDD) | MDD | 최악의달 | 최악의해 | 거래수 | 최대연패 | 비용1.5배 |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for r in sub:
            bh = r["direction"] == "B_기준"
            tr_s = "—" if bh else f"{r['n_trades']}건"
            cl_s = "—" if bh else f"{r['max_consec_loss']}연패"
            lines.append(
                f"| {r['direction']} | {r['strategy']} | **{_fp(r['cum_ret_pct'])}** | {_fp(r['cagr_pct'])} | "
                f"{r['sharpe']:.2f} | {r['calmar']:.2f} | {r['mdd_pct']:.1f}% | {_fp(r['worst_month_pct'])} | "
                f"{_fp(r['worst_year_pct'])} | {tr_s} | {cl_s} | {_fp(r['cost_1.5x_pct'])} |"
            )
        return "\n".join(lines)

    md = [
        "# 방향 A(고변동성 집중·고회전) vs 방향 B(핵심-위성·저회전 안정복리) 백테스트 비교",
        "",
        "2026년 12월 20일 · [대화형 대시보드](index.html) · [결과 CSV](ab.csv)",
        "",
        "- **방향 A (공격적 고회전·집중):** 당일 기준 변동성 상위(`ATR14% >= 3.0%` 또는 상위 40%)·유동성 상위 종목만 동적 선별해 **2종목(50%) 또는 1종목(100%) 집중**, 단기 3일·5일 및 공격적 트레일링 스윙 검증.",
        "- **방향 B (안정 복리·핵심-위성):** 5종목 분산 스윙(`B1`), 지수 60%+스윙 40% 반기 리밸런싱(`B2`), 120일선 추세방어 지수 50%+스윙 50%(`B3`), 월간 저회전 우량모멘텀 5종목(`B4`)을 지수 단순보유(`B0`)와 비교.",
        "- **공통 검증 규칙:** 익일 시가 체결, 갭하락 보수 손절, 국내 왕복 0.33%/미국 0.13% 비용(1.5배 스트레스 포함), 23거래일 퍼징 워크포워드.",
        "",
        "---",
        "",
        "## 1. 전체 4.5년 Out-of-Sample 비교 (`2022-07-01 ~ 2026-12-18`)",
        "",
        "### 국내 (KR · 108종목)",
        _tbl("KR", "full_4.5y"),
        "",
        "### 미국 (US · 107종목)",
        _tbl("US", "full_4.5y"),
        "",
        "---",
        "",
        "## 2. 최근 3년 Out-of-Sample 비교 (`2023-12-19 ~ 2026-12-18`)",
        "",
        "### 국내 (KR · 108종목)",
        _tbl("KR", "recent_3y"),
        "",
        "### 미국 (US · 107종목)",
        _tbl("US", "recent_3y"),
        "",
        "---",
        "",
        "## 3. 한계 및 주의",
        "- 215종목 고정 목록에는 코스닥 초소형 상한가·테마주가 포함되지 않으며, 대형·중형 생존 종목 편향(Survivorship Bias)이 남아 있다.",
        "- 오프라인 연구 전용이며 운영 앱·DB·API·보유분·주문·위험 한도는 변경하지 않았다.",
    ]
    return "\n".join(md) + "\n"


def build_html(payload: dict) -> str:
    data_json = json.dumps(payload, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>방향 A vs 방향 B 백테스트 비교 대시보드</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --ink:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; --pos:#4ade80; --neg:#f87171; --border:#334155; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Segoe UI",sans-serif; background:var(--bg); color:var(--ink); padding:24px; }}
  .wrap {{ max-width:1340px; margin:0 auto; }}
  h1 {{ font-size:22px; margin:0 0 6px; }}
  .sub {{ color:var(--muted); font-size:13px; margin-bottom:16px; }}
  .tabs {{ display:flex; gap:8px; flex-wrap:wrap; margin-bottom:16px; }}
  .btn {{ background:var(--card); color:var(--ink); border:1px solid var(--border); padding:8px 13px; border-radius:8px; cursor:pointer; font-size:13px; }}
  .btn.active {{ background:var(--accent); color:#0f172a; border-color:var(--accent); font-weight:700; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:18px; margin-bottom:16px; overflow-x:auto; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ padding:8px 9px; border-bottom:1px solid var(--border); text-align:right; white-space:nowrap; }}
  th:nth-child(1), td:nth-child(1), th:nth-child(2), td:nth-child(2) {{ text-align:left; }}
  th {{ color:var(--muted); }}
  .pos {{ color:var(--pos); font-weight:600; }}
  .neg {{ color:var(--neg); font-weight:600; }}
  .badge {{ display:inline-block; padding:2px 6px; border-radius:4px; font-size:11px; }}
  .b-a {{ background:#f43f5e33; color:#fb7185; }}
  .b-b {{ background:#10b98133; color:#34d399; }}
  .b-bm {{ background:#f59e0b33; color:#fbbf24; }}
  canvas {{ width:100%; height:340px; display:block; background:#0b1220; border-radius:8px; }}
  .legend {{ display:flex; flex-wrap:wrap; gap:14px; margin-top:10px; font-size:12px; color:var(--muted); }}
  .dot {{ display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:5px; vertical-align:middle; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>방향 A(고변동 집중·고회전) vs 방향 B(핵심-위성·저회전 안정복리)</h1>
  <div class="sub">익일 시가 체결 · 갭하락 보수 손절 · 국내 왕복 0.33% / 미국 0.13% · 23거래일 퍼징 워크포워드</div>
  <div class="tabs">
    <button class="btn active" id="mKR" onclick="setM('KR')">국내 (KR)</button>
    <button class="btn" id="mUS" onclick="setM('US')">미국 (US)</button>
    <span style="width:10px"></span>
    <button class="btn active" id="p4" onclick="setP('full_4.5y')">전체 4.5년</button>
    <button class="btn" id="p3" onclick="setP('recent_3y')">최근 3년</button>
  </div>
  <div class="card"><table id="tbl"></table></div>
  <div class="card">
    <h2 style="margin:0 0 10px;font-size:16px">4.5년 누적 자산 곡선 (초기=100 정규화)</h2>
    <canvas id="cv" width="1220" height="340"></canvas>
    <div class="legend" id="leg"></div>
  </div>
</div>
<script>
const DATA = {data_json};
let M='KR', P='full_4.5y';
const COLORS = ['#fb7185','#f97316','#ef4444','#eab308','#94a3b8','#38bdf8','#4ade80','#a78bfa','#2dd4bf'];
function fp(v) {{
  if (v === null || v === undefined) return '—';
  return `<span class="${{v>=0?'pos':'neg'}}">${{v>=0?'+':''}}${{v.toFixed(2)}}%</span>`;
}}
function setM(m) {{ M=m; ['mKR','mUS'].forEach(i=>document.getElementById(i).classList.toggle('active',i==='m'+m)); render(); }}
function setP(p) {{ P=p; document.getElementById('p4').classList.toggle('active',p==='full_4.5y'); document.getElementById('p3').classList.toggle('active',p==='recent_3y'); render(); }}
function render() {{
  const rows = DATA.rows.filter(r => r.market===M && r.period===P);
  let h = `<thead><tr><th>방향</th><th>전략</th><th>누적수익</th><th>CAGR</th><th>샤프</th><th>칼마</th><th>MDD</th><th>최악의달</th><th>최악의해</th><th>거래수</th><th>최대연패</th><th>비용1.5x</th></tr></thead><tbody>`;
  for (const r of rows) {{
    const bh = r.direction==='B_기준';
    const bcls = bh ? 'b-bm' : (r.direction.startsWith('A') ? 'b-a' : 'b-b');
    h += `<tr>
      <td><span class="badge ${{bcls}}">${{r.direction}}</span></td><td><b>${{r.strategy}}</b></td>
      <td>${{fp(r.cum_ret_pct)}}</td><td>${{fp(r.cagr_pct)}}</td>
      <td>${{r.sharpe.toFixed(2)}}</td><td>${{r.calmar.toFixed(2)}}</td>
      <td>${{r.mdd_pct.toFixed(1)}}%</td><td>${{fp(r.worst_month_pct)}}</td><td>${{fp(r.worst_year_pct)}}</td>
      <td>${{bh?'—':r.n_trades+'건'}}</td><td>${{bh?'—':r.max_consec_loss+'연패'}}</td>
      <td>${{fp(r['cost_1.5x_pct'])}}</td>
    </tr>`;
  }}
  document.getElementById('tbl').innerHTML = h + '</tbody>';
  drawChart();
}}
function drawChart() {{
  const cv = document.getElementById('cv'), ctx = cv.getContext('2d');
  ctx.clearRect(0,0,cv.width,cv.height);
  const ser = DATA.equity_curves[M] || {{}}, names = Object.keys(ser);
  if (!names.length) return;
  const initV = M==='KR' ? 30000000 : 20000;
  let minV=100, maxV=100; const norm={{}};
  for (const n of names) {{
    norm[n] = ser[n].equity.map(v => v/initV*100);
    for (const v of norm[n]) {{ if(v<minV) minV=v; if(v>maxV) maxV=v; }}
  }}
  const pad={{l:56,r:20,t:18,b:28}}, w=cv.width-pad.l-pad.r, h=cv.height-pad.t-pad.b, rng=Math.max(maxV-minV,1);
  ctx.strokeStyle='#1e293b'; ctx.fillStyle='#94a3b8'; ctx.font='11px sans-serif';
  for(let i=0;i<=4;i++){{ const v=minV+rng*i/4, y=pad.t+h-(v-minV)/rng*h; ctx.beginPath(); ctx.moveTo(pad.l,y); ctx.lineTo(pad.l+w,y); ctx.stroke(); ctx.fillText(v.toFixed(0),8,y+4); }}
  const leg=document.getElementById('leg'); leg.innerHTML='';
  names.forEach((n,idx)=>{{
    const arr=norm[n], col=COLORS[idx%COLORS.length];
    ctx.strokeStyle=col; ctx.lineWidth=(n.startsWith('B2')||n.startsWith('B3')||n.startsWith('A2'))?2.6:1.7;
    ctx.beginPath();
    arr.forEach((v,i)=>{{ const x=pad.l+i/Math.max(arr.length-1,1)*w, y=pad.t+h-(v-minV)/rng*h; i===0?ctx.moveTo(x,y):ctx.lineTo(x,y); }});
    ctx.stroke();
    leg.innerHTML += `<span><span class="dot" style="background:${{col}}"></span>${{n}} (${{arr[arr.length-1].toFixed(1)}})</span>`;
  }});
}}
render();
</script>
</body>
</html>
"""


def main() -> None:
    payload = json.loads((AB_STUDY_DIR / "ab.json").read_text(encoding="utf-8"))
    AB_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (AB_REPORT_DIR / "analysis.md").write_text(build_markdown(payload), encoding="utf-8")
    (AB_REPORT_DIR / "index.html").write_text(build_html(payload), encoding="utf-8")
    print(f"Wrote {AB_REPORT_DIR / 'analysis.md'} and {AB_REPORT_DIR / 'index.html'}")


if __name__ == "__main__":
    main()
