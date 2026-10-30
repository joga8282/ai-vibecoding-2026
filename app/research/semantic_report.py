"""Source-linked provisional assessments and passive local HTML/CSV reports."""
from __future__ import annotations

from collections import defaultdict
import csv
from html import escape
from io import StringIO
from statistics import fmean
from urllib.parse import quote as urlquote
from app.research.semantic_models import ASSESSMENT_VERSION, PROMPT_VERSION
from app.research.semantic_validation import normalize
from app.research.taxonomy import INDUSTRIES, RUBRIC


def build_report(run):
    documents={}
    failures=[]
    aliases=defaultdict(list)
    for file in run["files"]:
        if file["result"]:
            documents[file["document_id"]]=file["result"]
            aliases[file["document_id"]].append(file["relative_path"])
        else:
            failures.append({"file":file["relative_path"],"error":file["error_code"] or file["status"]})
    grouped=defaultdict(list)
    unique={}
    duplicates=0
    companies=[]
    for document_id,result in documents.items():
        for company in result["accepted"]["companies"]:
            companies.append(company)
            for industry in company["industry_ids"]:
                grouped[industry]
        for claim in result["accepted"]["claims"]:
            key=(claim["industry_id"],claim["dimension"],normalize(claim["quote"])[0].casefold())
            if key in unique:
                duplicates+=1
                continue
            unique[key]=claim
            grouped[claim["industry_id"]].append(claim)
    industries=[]
    for industry_id,claims in sorted(grouped.items()):
        dimension_scores={x["dimension"]:None for x in RUBRIC}
        conflicts=[]
        unaligned=[]
        for dimension in dimension_scores:
            subset=[x for x in claims if x["dimension"]==dimension]
            by_document=defaultdict(list)
            for item in subset:
                score={"positive":1,"negative":-1,"neutral":0,"mixed":None}[item["direction"]]
                if item["score_eligible"] and score is not None:
                    by_document[item["citation"]["document_id"]].append(score)
            if by_document:
                dimension_scores[dimension]=round(fmean(fmean(scores) for scores in by_document.values()),4)
            aligned=defaultdict(list)
            for item in subset:
                aligned[(item["period"],item["metric"])].append(item)
            for (period,metric),items in aligned.items():
                directions={x["direction"] for x in items}
                if {"positive","negative"}<=directions:
                    entry={"dimension":dimension,"period":period,"metric":metric,"evidence":[x["citation"] for x in items]}
                    (conflicts if period and metric else unaligned).append(entry)
        available=[x for x in dimension_scores.values() if x is not None]
        industries.append({"industry_id":industry_id,"name":next(x["name"] for x in INDUSTRIES if x["id"]==industry_id),
                           "dimension_scores":dimension_scores,"coverage":len(available),"dimension_count":len(RUBRIC),
                           "provisional_score":round(fmean(available),4) if available else None,
                           "growth_score":round(fmean(available),4) if len(available)==len(RUBRIC) else None,
                           "source_document_count":len({x["citation"]["document_id"] for x in claims}),
                           "independent_source_count":None,"conflicts":conflicts,"unaligned_outlooks":unaligned,"claims":claims})
    return {"run_id":run["id"],"batch_id":run["batch_id"],"model":run["config"]["model"],
            "model_digest":run["config"]["model_digest"],"config_hash":run["config_hash"],
            "assessment_version":ASSESSMENT_VERSION,"prompt_version":PROMPT_VERSION,
            "human_verified":False,"external_transmission":False,
            "score_policy":"모델 방향 해석을 +1/0/-1로 변환한 잠정 연구 점수. 혼재·근거 부족·미검토 OCR은 점수에서 제외. 차원별 문서 평균 후 집계.",
            "source_policy":"동일 내용 문서와 동일 인용 중복을 제외. 서로 다른 문서가 독립 원자료인지는 확인되지 않았음.",
            "summary":{"source_files":len(run["files"]),"analyzed_documents":len(documents),"failed_files":len(failures),
                       "partial_documents":sum(bool(x.get("partial")) for x in documents.values()),
                       "rejected_items":sum(len(x["rejected"]) for x in documents.values()),"deduplicated_claims":duplicates,
                       "industry_count":len(industries),"company_mentions":len(companies)},
            "industries":industries,"companies":companies,"documents":[{**value,"source_files":aliases[key]} for key,value in documents.items()],
            "failures":failures,"limitations":["인용·수치 검사는 원문 일치 검사이며 문맥 판단의 정확성을 보증하지 않습니다.",
                "원문에 없는 종목코드·공개 시각은 추정하지 않습니다. 이 결과는 기존 추천·거래·학습 승인에 자동 투입되지 않습니다."]}


def _source(citation):
    url=f"/api/research/documents/{urlquote(citation['document_id'],safe='')}/pages/{int(citation['page'])}/preview"
    return '<a target="_blank" rel="noopener" href="'+escape(url,quote=True)+'">'+str(citation["page"])+"쪽 원문</a> — "+escape(citation["quote"])


def render_report_html(report):
    e=lambda value:escape(str(value if value is not None else "자료 부족"))
    parts=['<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
           '<title>자동 산업·기업 분석 보고서</title><style>body{font:15px/1.65 system-ui;margin:32px auto;padding:0 24px;max-width:1100px;color:#183326}table{border-collapse:collapse;width:100%;margin:16px 0}td,th{border:1px solid #cbd7cf;padding:9px;text-align:left}small,.muted{color:#627267}details{border:1px solid #dce5df;padding:12px;margin:12px 0}li{margin:12px 0;overflow-wrap:anywhere}a{color:#17633d}.notice{background:#fff8e8;padding:16px}</style>',
           '<h1>자동 산업·기업 분석 보고서</h1><p class="notice">자동 분석 결과입니다. 점수는 잠정 연구 평가이며 원문과 문맥의 사람 검토를 대신하지 않습니다.</p>',
           '<p>모델: '+e(report['model'])+' · 문서 '+str(report['summary']['analyzed_documents'])+'개 · 실패 파일 '+str(report['summary']['failed_files'])+'개</p>',
           '<small>실행 '+e(report['run_id'])+' · 모델 해시 '+e(report['model_digest'])+'</small>',
           '<p>'+e(report['score_policy'])+'</p><p>'+e(report['source_policy'])+'</p>',
           '<h2>산업 비교</h2><table><tr><th>산업</th><th>잠정 점수</th><th>충족 차원</th><th>문서 수</th><th>상충 전망</th></tr>']
    for industry in report['industries']:
        parts.append('<tr><td>'+e(industry['name'])+'</td><td>'+e(industry['provisional_score'])+'</td><td>'+str(industry['coverage'])+'/6</td><td>'+str(industry['source_document_count'])+'</td><td>'+str(len(industry['conflicts']))+'</td></tr>')
    parts.append('</table>')
    for industry in report['industries']:
        parts.append('<details><summary>'+e(industry['name'])+' 근거와 차원별 평가</summary><ul>')
        for dimension in RUBRIC:
            parts.append('<li>'+e(dimension['name'])+': '+e(industry['dimension_scores'][dimension['dimension']])+'</li>')
        parts.append('</ul><ul>')
        for item in industry['claims'][:100]:
            parts.append('<li><strong>'+e(item['direction'])+'</strong> · 모델 요약: '+e(item['statement'])+'<br>'+_source(item['citation'])+'</li>')
        parts.append('</ul><p>동일 기간·지표에서 상충 '+str(len(industry['conflicts']))+'건 · 기간/지표 미확인으로 비교 보류 '+str(len(industry['unaligned_outlooks']))+'건</p></details>')
    parts.append('<h2>기업과 사업 연결 후보</h2><ul>')
    for company in report['companies'][:100]:
        parts.append('<li><strong>'+e(company['name'])+'</strong> · 종목 코드 '+e(company['symbol'])+' · '+e(company['relationship'])+'<br>'+_source(company['citation'])+'</li>')
    parts.append('</ul><h2>문서별 메타데이터·수치·품질</h2>')
    for doc in report['documents']:
        parts.append('<details><summary>'+e(' / '.join(doc['source_files']))+'</summary><p>공개 시각 '+e(doc['metadata'].get('available_at'))+' · 빈 페이지 '+str(doc['quality']['empty_pages'])+' · 미검토 OCR '+str(doc['quality']['ocr_unreviewed_pages'])+' · 실패 분석 단위 '+str(len(doc['chunk_errors']))+'</p><ul>')
        for item in doc['accepted']['metadata']:
            parts.append('<li>'+e(item['field'])+': '+e(item['value'])+'<br>'+_source(item['citation'])+'</li>')
        for item in doc['accepted']['numbers'][:100]:
            parts.append('<li>'+e(item['description'])+': '+e(item['raw_value'])+' '+e(item['unit'])+' · '+e(item['period'])+'<br>'+_source(item['citation'])+'</li>')
        parts.append('</ul><p>입력 해시 '+e(doc['input_hash'])+'</p></details>')
    parts.append('<p class="muted">화면은 각 목록 최대 100개를 표시합니다. 전체 결과는 JSON에서 확인할 수 있습니다.</p><h2>실패 파일</h2><ul>')
    parts.extend('<li>'+e(x['file'])+': '+e(x['error'])+'</li>' for x in report['failures'])
    parts.append('</ul>'+''.join('<p>'+e(x)+'</p>' for x in report['limitations'])+'</html>')
    return ''.join(parts)


def render_report_csv(report):
    output=StringIO(newline='')
    writer=csv.writer(output)
    writer.writerow(['industry_id','industry','provisional_score','coverage','source_documents','conflicts'])
    def safe(value):
        if isinstance(value,str) and value.lstrip().startswith(('=','+','-','@','\t','\r')):
            return "'"+value
        return value
    for industry in report['industries']:
        writer.writerow([safe(x) for x in [industry['industry_id'],industry['name'],industry['provisional_score'],industry['coverage'],industry['source_document_count'],len(industry['conflicts'])]])
    return '\ufeff'+output.getvalue()
