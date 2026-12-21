"""Generate Markdown analysis and interactive HTML dashboard for the Synergy Ensemble validation."""
from __future__ import annotations

import json
import sys
from pathlib import Path

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from synergy import SYN_REPORT_DIR, SYN_STUDY_DIR  # noqa: E402


def _fp(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v:+.2f}%"


def build_markdown(payload: dict) -> str:
    rows = payload["rows"]
    folds = payload["folds"]

    def _tbl(market: str, scope: str, period: str) -> str:
        sub = [r for r in rows if r["market"] == market and r["scope"] == scope and r["period"] == period]
        lines = [
            "| 구분 | 전략 | 누적수익률 | CAGR | 샤프 | MDD | 거래수 | 승률 | 손익비 | 보유일 | 비용1.5배 | 최고종목제외 |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for r in sub:
            bh = r["group"] == "benchmark"
            tag = "벤치마크" if bh else ("개선안" if r["group"] == "synergy" else "기존")
            tr_s = "—" if bh else f"{r['n_trades']}건"
            wr_s = "—" if bh else f"{r['win_rate_pct']:.1f}%"
            po_s = "—" if bh else f"{r['payoff_ratio']:.2f}"
            hd_s = "—" if bh else f"{r['avg_hold_days']:.1f}일"
            ex_s = "—" if bh else _fp(r["ex_top_sym_pct"])
            lines.append(
                f"| {tag} | {r['strategy']} | **{_fp(r['cum_ret_pct'])}** | {_fp(r['cagr_pct'])} | "
                f"{r['sharpe']:.2f} | {r['mdd_pct']:.1f}% | {tr_s} | {wr_s} | {po_s} | {hd_s} | "
                f"{_fp(r['cost_1.5x_pct'])} | {ex_s} |"
            )
        return "\n".join(lines)

    def _ann_tbl(market: str) -> str:
        sub = [
            r for r in rows
            if r["market"] == market and r["scope"] == "all_universe" and r["period"] == "full_4.5y"
        ]
        years = sorted({y for r in sub for y in r.get("annual_pct", {})})
        lines = [
            "| 전략 | " + " | ".join(years) + " |",
            "|---|" + "|".join(["---:"] * len(years)) + "|",
        ]
        for r in sub:
            ann = r.get("annual_pct", {})
            vals = " | ".join(_fp(ann.get(y)) for y in years)
            lines.append(f"| {r['strategy']} | {vals} |")
        return "\n".join(lines)

    md = [
        "# 통합 시너지 전략 검증: 초과수익 2D LightGBM + 절대모멘텀 가드 + 6명·커스텀 결합",
        "",
        "2026년 12월 20일 · [대화형 대시보드](index.html) · [전체 CSV](synergy.csv)",
        "",
        "직전 비교에서 확인된 두 가지 약점—① 절대수익률 라벨 LightGBM의 하락장 직후 무거래 편향, ② 비주도 종목군(국내 미학습 24종목)에서의 억지 매수 손실—을 보완하기 위해 "
        "**벤치마크 대비 초과수익률(Excess Return) 2D LightGBM**, **절대 모멘텀 가드**(`ret_60d > +5%`, `ret_20d > 0%`, `excess_60d > 0%`, `MA60 상승`), "
        "그리고 **시장별 시너지 결합안(SYN1~SYN4)**을 동일 비용·익일 시가 체결·23거래일 퍼징 워크포워드로 검증했다.",
        "",
        "---",
        "",
        "## 1. 최근 3년 Out-of-Sample 비교 (`2023-12-19 ~ 2026-12-18`, 전체 종목군)",
        "",
        "### 국내 (KR · 108종목)",
        _tbl("KR", "all_universe", "recent_3y"),
        "",
        "### 미국 (US · 107종목)",
        _tbl("US", "all_universe", "recent_3y"),
        "",
        "---",
        "",
        "## 2. 전체 4.5년 Out-of-Sample 비교 (`2022-07-01 ~ 2026-12-18`, 전체 종목군)",
        "",
        "### 국내 (KR · 4.5년)",
        _tbl("KR", "all_universe", "full_4.5y"),
        "",
        "### 미국 (US · 4.5년)",
        _tbl("US", "all_universe", "full_4.5y"),
        "",
        "---",
        "",
        "## 3. 연도별 수익률 분해 (`2022H2 ~ 2026`)",
        "",
        "### 국내 (KR)",
        _ann_tbl("KR"),
        "",
        "### 미국 (US)",
        _ann_tbl("US"),
        "",
        "---",
        "",
        "## 4. 미학습 24종목 홀드아웃 검증 (`Out-of-Time + Out-of-Symbol`, 최근 3년)",
        "",
        "### 국내 미학습 24종목",
        _tbl("KR", "unseen_24_symbols", "recent_3y"),
        "",
        "### 미국 미학습 24종목",
        _tbl("US", "unseen_24_symbols", "recent_3y"),
        "",
        "---",
        "",
        "## 5. 폴드별 학습 안정성 (절대수익 vs 초과수익 LightGBM)",
        "",
        f"- **KR best_iter:** 기존 절대수익 `{folds['KR']['raw_lgbm_iters']}` → 신규 초과수익 `{[f['best_iter'] for f in folds['KR']['excess_lgbm_folds']]}`",
        f"- **US best_iter:** 기존 절대수익 `{folds['US']['raw_lgbm_iters']}` → 신규 초과수익 `{[f['best_iter'] for f in folds['US']['excess_lgbm_folds']]}`",
        "",
        "## 6. 한계 및 안전 경계",
        "- 215종목 고정 목록의 생존 편향(Survivorship Bias)이 남아 있으므로, 실제 성과 검증은 2026-12-21 이후 미사용(Out-of-Sample) 기간에서 별도로 수행해야 한다.",
        "- 운영 앱·DB·API·보유분·주문·위험 한도 변경 없음. 실거래 전환은 별도 검증과 사용자 승인 대상이다.",
    ]
    return "\n".join(md) + "\n"


def build_html(payload: dict) -> str:
    data_json = json.dumps(payload, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>통합 시너지 전략 검증 대시보드</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --ink:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; --pos:#4ade80; --neg:#f87171; --border:#334155; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Segoe UI",sans-serif; background:var(--bg); color:var(--ink); padding:24px; }}
  .wrap {{ max-width:1320px; margin:0 auto; }}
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
  .b-syn {{ background:#0ea5e933; color:#38bdf8; }}
  .b-base {{ background:#64748b33; color:#cbd5e1; }}
  .b-bm {{ background:#f59e0b33; color:#fbbf24; }}
  canvas {{ width:100%; height:320px; display:block; background:#0b1220; border-radius:8px; }}
  .legend {{ display:flex; flex-wrap:wrap; gap:14px; margin-top:10px; font-size:12px; color:var(--muted); }}
  .dot {{ display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:5px; vertical-align:middle; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>통합 시너지 전략 검증 (초과수익 2D LightGBM + 절대모멘텀 + 6명·커스텀 결합)</h1>
  <div class="sub">익일 시가 체결 · 국내 왕복 0.33% / 미국 0.13% · 23거래일 퍼징 워크포워드 · 오프라인 연구용</div>
  <div class="tabs">
    <button class="btn active" id="mKR" onclick="setM('KR')">국내 (KR)</button>
    <button class="btn" id="mUS" onclick="setM('US')">미국 (US)</button>
    <span style="width:10px"></span>
    <button class="btn active" id="p3" onclick="setP('recent_3y')">최근 3년</button>
    <button class="btn" id="p4" onclick="setP('full_4.5y')">전체 4.5년</button>
    <span style="width:10px"></span>
    <button class="btn active" id="sAll" onclick="setS('all_universe')">전체 종목군</button>
    <button class="btn" id="sUn" onclick="setS('unseen_24_symbols')">미학습 24종목</button>
  </div>
  <div class="card"><table id="tbl"></table></div>
  <div class="card">
    <h2 style="margin:0 0 10px;font-size:16px">4.5년 누적 자산 곡선 (초기=100 정규화)</h2>
    <canvas id="cv" width="1200" height="320"></canvas>
    <div class="legend" id="leg"></div>
  </div>
</div>
<script>
const DATA = {data_json};
let M='KR', P='recent_3y', S='all_universe';
const COLORS = ['#94a3b8','#fb923c','#c084fc','#4ade80','#38bdf8','#facc15','#f472b6'];
function fp(v) {{
  if (v === null || v === undefined) return '—';
  return `<span class="${{v>=0?'pos':'neg'}}">${{v>=0?'+':''}}${{v.toFixed(2)}}%</span>`;
}}
function setM(m) {{ M=m; ['mKR','mUS'].forEach(i=>document.getElementById(i).classList.toggle('active',i==='m'+m)); render(); }}
function setP(p) {{ P=p; document.getElementById('p3').classList.toggle('active',p==='recent_3y'); document.getElementById('p4').classList.toggle('active',p==='full_4.5y'); render(); }}
function setS(s) {{ S=s; document.getElementById('sAll').classList.toggle('active',s==='all_universe'); document.getElementById('sUn').classList.toggle('active',s==='unseen_24_symbols'); render(); }}
function render() {{
  const rows = DATA.rows.filter(r => r.market===M && r.period===P && r.scope===S);
  let h = `<thead><tr><th>구분</th><th>전략</th><th>누적수익</th><th>CAGR</th><th>샤프</th><th>MDD</th><th>거래수</th><th>승률</th><th>손익비</th><th>보유일</th><th>비용1.5x</th><th>최고종목제외</th></tr></thead><tbody>`;
  for (const r of rows) {{
    const bh = r.group==='benchmark';
    const bcls = bh ? 'b-bm' : (r.group==='synergy' ? 'b-syn' : 'b-base');
    const btxt = bh ? '벤치마크' : (r.group==='synergy' ? '개선안' : '기존');
    h += `<tr>
      <td><span class="badge ${{bcls}}">${{btxt}}</span></td><td><b>${{r.strategy}}</b></td>
      <td>${{fp(r.cum_ret_pct)}}</td><td>${{fp(r.cagr_pct)}}</td>
      <td>${{r.sharpe.toFixed(2)}}</td><td>${{r.mdd_pct.toFixed(1)}}%</td>
      <td>${{bh?'—':r.n_trades+'건'}}</td><td>${{bh?'—':r.win_rate_pct.toFixed(1)+'%'}}</td>
      <td>${{bh?'—':r.payoff_ratio.toFixed(2)}}</td><td>${{bh?'—':r.avg_hold_days.toFixed(1)+'일'}}</td>
      <td>${{fp(r['cost_1.5x_pct'])}}</td><td>${{bh?'—':fp(r.ex_top_sym_pct)}}</td>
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
  const pad={{l:54,r:20,t:18,b:28}}, w=cv.width-pad.l-pad.r, h=cv.height-pad.t-pad.b, rng=Math.max(maxV-minV,1);
  ctx.strokeStyle='#1e293b'; ctx.fillStyle='#94a3b8'; ctx.font='11px sans-serif';
  for(let i=0;i<=4;i++){{ const v=minV+rng*i/4, y=pad.t+h-(v-minV)/rng*h; ctx.beginPath(); ctx.moveTo(pad.l,y); ctx.lineTo(pad.l+w,y); ctx.stroke(); ctx.fillText(v.toFixed(0),8,y+4); }}
  const leg=document.getElementById('leg'); leg.innerHTML='';
  names.forEach((n,idx)=>{{
    const arr=norm[n], col=COLORS[idx%COLORS.length];
    ctx.strokeStyle=col; ctx.lineWidth=n.startsWith('SYN')?2.5:1.8;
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
    payload = json.loads((SYN_STUDY_DIR / "synergy.json").read_text(encoding="utf-8"))
    SYN_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (SYN_REPORT_DIR / "analysis.md").write_text(build_markdown(payload), encoding="utf-8")
    (SYN_REPORT_DIR / "index.html").write_text(build_html(payload), encoding="utf-8")
    print(f"Wrote {SYN_REPORT_DIR / 'analysis.md'} and {SYN_REPORT_DIR / 'index.html'}")


if __name__ == "__main__":
    main()
