"""Generate Markdown analysis and interactive HTML dashboard for 6-trader vs custom styles x 3 horizons."""
from __future__ import annotations

import json
import sys
from pathlib import Path

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from compare_all import COMPARE_REPORT_DIR, COMPARE_STUDY_DIR  # noqa: E402


def _fp(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v:+.2f}%"


def build_markdown(payload: dict) -> str:
    rows = payload["rows"]
    orig_ref = payload["orig_intraday_ref"]

    def _tbl_a(market: str) -> str:
        sub = [r for r in rows if r["axis"] == "A_real_1m_12sym" and r["market"] == market]
        lines = [
            "| 전략 | 보유 방식 | 누적수익률 | 샤프 | MDD | 거래수 | 승률 | 손익비 | 평균보유 | 비용 1.5배 |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for r in sub:
            bh = r["horizon"] == "benchmark"
            tr_s = "—" if bh else f"{r['n_trades']}건"
            wr_s = "—" if bh else f"{r['win_rate_pct']:.1f}%"
            po_s = "—" if bh else f"{r['payoff_ratio']:.2f}"
            hd_s = "—" if bh else f"{r['avg_hold_days']:.1f}일"
            lines.append(
                f"| {r['strategy']} | {r['horizon']} | **{_fp(r['cum_ret_pct'])}** | {r['sharpe']:.2f} | "
                f"{r['mdd_pct']:.1f}% | {tr_s} | {wr_s} | {po_s} | {hd_s} | {_fp(r['cost_1.5x_pct'])} |"
            )
        return "\n".join(lines)

    def _tbl_b(market: str, period: str) -> str:
        sub = [r for r in rows if r["axis"] == "B_daily_215sym" and r["period"] == period and r["market"] == market]
        lines = [
            "| 전략 | 보유 방식 | 누적수익률 | CAGR | 샤프 | MDD | 거래수 | 승률 | 손익비 | 평균보유 | 비용 1.5배 | 최고종목 제외 |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for r in sub:
            bh = r["horizon"] == "benchmark"
            tr_s = "—" if bh else f"{r['n_trades']}건"
            wr_s = "—" if bh else f"{r['win_rate_pct']:.1f}%"
            po_s = "—" if bh else f"{r['payoff_ratio']:.2f}"
            hd_s = "—" if bh else f"{r['avg_hold_days']:.1f}일"
            ex_s = "—" if bh else _fp(r["ex_top_sym_pct"])
            lines.append(
                f"| {r['strategy']} | {r['horizon']} | **{_fp(r['cum_ret_pct'])}** | {_fp(r['cagr_pct'])} | "
                f"{r['sharpe']:.2f} | {r['mdd_pct']:.1f}% | {tr_s} | {wr_s} | {po_s} | {hd_s} | "
                f"{_fp(r['cost_1.5x_pct'])} | {ex_s} |"
            )
        return "\n".join(lines)

    def _orig_tbl(market: str) -> str:
        sub = [r for r in orig_ref if r["market"] == market]
        lines = [
            "| 기존 6명 원규칙 (1분봉 당일 +1.5%/−1% 보호청산) | 신호 수 | 비용 전(Gross) | 거래비용 | 순손익(Net) | 초기자본 대비 |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for r in sub:
            unit = "원" if market == "KR" else "달러"
            fmt = "{:+,.0f}" if market == "KR" else "{:+,.2f}"
            lines.append(
                f"| {r['strategy']} | {r['signals']}건 | {fmt.format(r['orig_gross'])}{unit} | "
                f"{fmt.format(-r['orig_costs'])}{unit} | **{fmt.format(r['orig_net'])}{unit}** | {_fp(r['orig_cum_pct_vs_init'])} |"
            )
        return "\n".join(lines)

    md = [
        "# 6명 트레이더 스타일 vs 커스텀 스윙 스타일 × 3가지 보유 기간 통합 비교",
        "",
        "2026년 12월 20일 · [대화형 비교 대시보드](index.html) · [전체 비교 CSV](compare.csv)",
        "",
        "지정된 6명 트레이더(래리·VWAP B·마하세븐·홍인기·오닐·김민겸형)와 커스텀 스윙 스타일(`My_S2_RS규칙`, `My_M2_하이브리드AI`)을 "
        "**동일한 비용(국내 왕복 0.33%, 미국 0.13%, 1.5배 스트레스)·익일 시가 체결·갭하락 보수 손절** 규칙 아래 **3가지 보유 기간(당일 / 2~3일 단기 / 1~3주 중기)**으로 비교했다.",
        "",
        "- **축 A (핵심 12종목 · 1년 연속 `2025-12-19 ~ 2026-12-18`):** `opportunities.csv`에 저장된 **기존 6명의 실제 1분봉 진입 시각·가격(9,879건)**을 그대로 두고 청산 기간만 당일 / 2~3일 / 1~3주로 바꿔 비교.",
        "- **축 B (215종목 · 최근 3년 `2023-12-19 ~ 2026-12-18` 및 전체 4.5년 `2022-07-01 ~ 2026-12-18`):** 6명의 핵심 아이디어를 일봉 규칙으로 옮겨 커스텀 2종과 3가지 보유 기간을 동일 조건(지수·시장폭 국면 필터 ON)에서 비교.",
        "",
        "---",
        "",
        "## 1. 축 A · 기존 6명 실제 1분봉 진입 신호 × 보유 기간 비교 (`핵심 12종목, 1년`)",
        "",
        "### 참고: 기존 1분봉 당일 규칙(+1.5%/−1% 보호청산) 원본 누적 합계 (국내)",
        _orig_tbl("KR"),
        "",
        "### 국내 (KR · 핵심 6종목 · 1년)",
        _tbl_a("KR"),
        "",
        "### 참고: 기존 1분봉 당일 규칙(+1.5%/−1% 보호청산) 원본 누적 합계 (미국)",
        _orig_tbl("US"),
        "",
        "### 미국 (US · 핵심 6종목 · 1년)",
        _tbl_a("US"),
        "",
        "---",
        "",
        "## 2. 축 B · 215종목 최근 3년 일봉 비교 (`2023-12-19 ~ 2026-12-18`)",
        "",
        "### 국내 (KR · 108종목 · 최근 3년)",
        _tbl_b("KR", "recent_3y"),
        "",
        "### 미국 (US · 107종목 · 최근 3년)",
        _tbl_b("US", "recent_3y"),
        "",
        "---",
        "",
        "## 3. 축 B · 215종목 전체 4.5년 일봉 비교 (`2022-07-01 ~ 2026-12-18`)",
        "",
        "### 국내 (KR · 108종목 · 4.5년)",
        _tbl_b("KR", "full_4.5y"),
        "",
        "### 미국 (US · 107종목 · 4.5년)",
        _tbl_b("US", "full_4.5y"),
        "",
        "---",
        "",
        "## 4. 해석 시 유의사항",
        "- VWAP B·마하세븐·홍인기는 본래 장중 분봉·수급 전략이므로, 축 A가 실제 1분봉 원신호 비교이며 축 B는 일봉 근사형 비교다.",
        "- 축 B의 215종목은 현재 기준 주요 대형·유동주 목록이므로 생존 편향(Survivorship Bias)이 존재한다.",
        "- 오프라인 연구 전용이며 운영 서버·API·DB·보유분·주문·위험 한도는 변경하지 않았다.",
    ]
    return "\n".join(md) + "\n"


def build_html(payload: dict) -> str:
    data_json = json.dumps(payload, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>6명 트레이더 vs 커스텀 스윙 × 3가지 보유 기간 통합 비교</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --ink:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; --pos:#4ade80; --neg:#f87171; --border:#334155; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Segoe UI",sans-serif; background:var(--bg); color:var(--ink); padding:24px; }}
  .wrap {{ max-width:1320px; margin:0 auto; }}
  h1 {{ font-size:22px; margin:0 0 6px; }}
  .sub {{ color:var(--muted); font-size:13px; margin-bottom:16px; }}
  .controls {{ display:flex; gap:8px; flex-wrap:wrap; margin-bottom:16px; }}
  .btn {{ background:var(--card); color:var(--ink); border:1px solid var(--border); padding:8px 13px; border-radius:8px; cursor:pointer; font-size:13px; }}
  .btn.active {{ background:var(--accent); color:#0f172a; border-color:var(--accent); font-weight:700; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:18px; margin-bottom:16px; overflow-x:auto; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ padding:8px 9px; border-bottom:1px solid var(--border); text-align:right; white-space:nowrap; }}
  th:nth-child(1), td:nth-child(1), th:nth-child(2), td:nth-child(2) {{ text-align:left; }}
  th {{ color:var(--muted); }}
  .pos {{ color:var(--pos); font-weight:600; }}
  .neg {{ color:var(--neg); font-weight:600; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>6명 트레이더 스타일 vs 커스텀 스타일 × 3가지 보유 기간 비교</h1>
  <div class="sub">국내 왕복 0.33% · 미국 0.13% · 익일 시가 체결 · 갭하락 보수 손절 · 오프라인 연구용</div>
  <div class="controls">
    <button class="btn active" id="mKR" onclick="setM('KR')">국내 (KR)</button>
    <button class="btn" id="mUS" onclick="setM('US')">미국 (US)</button>
    <span style="width:10px"></span>
    <button class="btn active" id="aB3" onclick="setView('B_daily_215sym','recent_3y')">축 B · 215종목 최근 3년</button>
    <button class="btn" id="aB4" onclick="setView('B_daily_215sym','full_4.5y')">축 B · 215종목 전체 4.5년</button>
    <button class="btn" id="aA" onclick="setView('A_real_1m_12sym','1y_2026')">축 A · 실제 1분봉 신호 1년 (12종목)</button>
    <span style="width:10px"></span>
    <button class="btn active" id="hAll" onclick="setH('ALL')">전체 보유기간</button>
    <button class="btn" id="h0" onclick="setH('H0')">당일(0일)</button>
    <button class="btn" id="h1" onclick="setH('H1')">단기(2~3일)</button>
    <button class="btn" id="h2" onclick="setH('H2')">중기(1~3주)</button>
  </div>
  <div class="card">
    <table id="tbl"></table>
  </div>
</div>
<script>
const DATA = {data_json};
let M='KR', AX='B_daily_215sym', PER='recent_3y', HF='ALL';
function fp(v) {{
  if (v === null || v === undefined) return '—';
  return `<span class="${{v>=0?'pos':'neg'}}">${{v>=0?'+':''}}${{v.toFixed(2)}}%</span>`;
}}
function setM(m) {{ M=m; ['mKR','mUS'].forEach(id=>document.getElementById(id).classList.toggle('active', id==='m'+m)); render(); }}
function setView(ax, per) {{
  AX=ax; PER=per;
  document.getElementById('aB3').classList.toggle('active', ax==='B_daily_215sym' && per==='recent_3y');
  document.getElementById('aB4').classList.toggle('active', ax==='B_daily_215sym' && per==='full_4.5y');
  document.getElementById('aA').classList.toggle('active', ax==='A_real_1m_12sym');
  render();
}}
function setH(h) {{
  HF=h;
  document.getElementById('hAll').classList.toggle('active', h==='ALL');
  document.getElementById('h0').classList.toggle('active', h==='H0');
  document.getElementById('h1').classList.toggle('active', h==='H1');
  document.getElementById('h2').classList.toggle('active', h==='H2');
  render();
}}
function render() {{
  let rows = DATA.rows.filter(r => r.market===M && r.axis===AX && r.period===PER);
  if (HF !== 'ALL') rows = rows.filter(r => r.horizon==='benchmark' || r.horizon.startsWith(HF));
  rows.sort((a,b) => (a.horizon==='benchmark'?-1:b.horizon==='benchmark'?1:b.cum_ret_pct - a.cum_ret_pct));
  let h = `<thead><tr><th>전략</th><th>보유 방식</th><th>누적수익</th><th>CAGR</th><th>샤프</th><th>MDD</th><th>거래수</th><th>승률</th><th>손익비</th><th>평균보유</th><th>비용1.5x</th><th>최고종목제외</th><th>비고</th></tr></thead><tbody>`;
  for (const r of rows) {{
    const bh = r.horizon==='benchmark';
    h += `<tr>
      <td><b>${{r.strategy}}</b></td><td>${{r.horizon}}</td>
      <td>${{fp(r.cum_ret_pct)}}</td><td>${{fp(r.cagr_pct)}}</td>
      <td>${{r.sharpe.toFixed(2)}}</td><td>${{r.mdd_pct.toFixed(1)}}%</td>
      <td>${{bh?'—':r.n_trades+'건'}}</td><td>${{bh?'—':r.win_rate_pct.toFixed(1)+'%'}}</td>
      <td>${{bh?'—':r.payoff_ratio.toFixed(2)}}</td><td>${{bh?'—':r.avg_hold_days.toFixed(1)+'일'}}</td>
      <td>${{fp(r['cost_1.5x_pct'])}}</td><td>${{bh?'—':fp(r.ex_top_sym_pct)}}</td>
      <td style="text-align:left;color:#94a3b8">${{r.note}}</td>
    </tr>`;
  }}
  document.getElementById('tbl').innerHTML = h + '</tbody>';
}}
render();
</script>
</body>
</html>
"""


def main() -> None:
    payload = json.loads((COMPARE_STUDY_DIR / "compare.json").read_text(encoding="utf-8"))
    COMPARE_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (COMPARE_REPORT_DIR / "analysis.md").write_text(build_markdown(payload), encoding="utf-8")
    (COMPARE_REPORT_DIR / "index.html").write_text(build_html(payload), encoding="utf-8")
    print(f"Wrote {COMPARE_REPORT_DIR / 'analysis.md'} and {COMPARE_REPORT_DIR / 'index.html'}")


if __name__ == "__main__":
    main()
