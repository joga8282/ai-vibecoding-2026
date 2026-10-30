const api = "/api/research";
const MAX_CSV_BYTES = 12 * 1024 * 1024;
const $ = (selector, root = document) => root.querySelector(selector);
const esc = value => String(value == null ? "" : value).replace(/[&<>"]/g, char => (
  {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[char]
));
async function call(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.body && typeof options.body !== "string" && !(options.body instanceof Blob)) {
    headers.set("Content-Type", "application/json"); options.body = JSON.stringify(options.body);
  }
  const response = await fetch(api + path, Object.assign({}, options, {headers, credentials: "same-origin"}));
  const raw = await response.text(); let result = {};
  try { result = raw ? JSON.parse(raw) : {}; } catch { result = {detail: raw}; }
  if (!response.ok) throw new Error(result.detail || "HTTP " + response.status);
  return result;
}
const idempotency = prefix => prefix + "-" + crypto.randomUUID();
const error = value => { $("#analysis-result").textContent = value.message || String(value); };
const display = value => { $("#analysis-result").textContent = JSON.stringify(value, null, 2); };

function parseCsv(text) {
  const records = []; let row = [], cell = "", quoted = false;
  text = text.replace(/^\uFEFF/, "");
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (c === '"' && quoted && text[i + 1] === '"') { cell += '"'; i++; }
    else if (c === '"') quoted = !quoted;
    else if (c === "," && !quoted) { row.push(cell.trim()); cell = ""; }
    else if ((c === "\n" || c === "\r") && !quoted) {
      if (c === "\r" && text[i + 1] === "\n") i++;
      row.push(cell.trim()); cell = "";
      if (row.some(v => v !== "")) records.push(row);
      row = [];
    } else cell += c;
  }
  if (quoted) throw new Error("CSV 따옴표가 닫히지 않았습니다.");
  row.push(cell.trim()); if (row.some(v => v !== "")) records.push(row);
  if (!records.length) throw new Error("CSV가 비어 있습니다.");
  if (records.length - 1 > 50000) throw new Error("CSV 데이터 행은 최대 50,000개까지 등록할 수 있습니다.");
  const keys = records.shift().map(v => v.toLowerCase());
  if (new Set(keys).size !== keys.length) throw new Error("CSV 열 이름이 중복됩니다.");
  return records.map((values, i) => {
    if (values.length !== keys.length) throw new Error((i + 2) + "행의 열 수가 다릅니다.");
    return Object.fromEntries(keys.map((key, j) => [key, values[j]]));
  });
}
async function readCsv(file) {
  if (!file) throw new Error("CSV 파일을 선택하세요.");
  if (file.size > MAX_CSV_BYTES) throw new Error("CSV 파일은 12MB 이하여야 합니다.");
  return parseCsv(await file.text());
}
function number(value, label, row, optional = false, integer = false, min = -Infinity) {
  if ((value == null || value === "") && optional) return null;
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || (integer && !Number.isSafeInteger(parsed)) || parsed < min) {
    throw new Error(row + "행 " + label + " 값이 올바르지 않습니다.");
  }
  return parsed;
}
function boolean(value) {
  if (!value) return false;
  if (["true", "1", "yes", "y"].includes(value.toLowerCase())) return true;
  if (["false", "0", "no", "n"].includes(value.toLowerCase())) return false;
  throw new Error("참/거짓 값이 올바르지 않습니다: " + value);
}
async function priceRows(file) {
  const rows = await readCsv(file);
  const required = ["symbol", "industry_id", "day", "close", "available_at"];
  if (rows.length < 3 || rows.length > 50000 || required.some(k => !(k in rows[0]))) {
    throw new Error("가격 CSV 필수 열은 " + required.join(", ") + "이며 데이터는 3~50,000행이어야 합니다.");
  }
  return rows.map((x, i) => {
    const n = i + 2, out = {symbol:x.symbol, industry_id:x.industry_id, day:x.day,
      available_at:x.available_at, close:number(x.close,"close",n,false,false,Number.MIN_VALUE)};
    ["adjusted_close","volume","open","high","low"].forEach(k => {
      if (k in x && x[k] !== "") out[k] = number(x[k],k,n,k==="adjusted_close"||["open","high","low"].includes(k),k==="volume",k==="volume"?0:Number.MIN_VALUE);
    });
    ["suspended","delisted","limit_up","limit_down","is_benchmark"].forEach(k => { if (k in x) out[k] = boolean(x[k]); });
    if (x.dividend_per_share) out.dividend_per_share = number(x.dividend_per_share,"dividend_per_share",n,false,false,0);
    return out;
  });
}
async function financialRows(file, symbols) {
  if (!file) return [];
  const rows = await readCsv(file);
  const required = ["symbol","period_end","available_at","net_income","operating_cash_flow","debt_to_equity","price_to_earnings"];
  if (required.some(k => !(k in rows[0]))) throw new Error("재무 CSV 필수 열: " + required.join(", "));
  return rows.map((x,i) => {
    const n=i+2; if (!symbols.has(x.symbol)) throw new Error(n+"행 종목이 가격 자료에 없습니다.");
    return {symbol:x.symbol,period_end:x.period_end,available_at:x.available_at,
      net_income:number(x.net_income,"net_income",n),operating_cash_flow:number(x.operating_cash_flow,"operating_cash_flow",n),
      debt_to_equity:number(x.debt_to_equity,"debt_to_equity",n,false,false,0),
      price_to_earnings:number(x.price_to_earnings,"price_to_earnings",n,false,false,Number.MIN_VALUE)};
  });
}
async function refreshStatus() {
  const node=$("#status");
  try {
    const r=await call("/status");
    node.textContent="준비됨 · OCR "+(r.ocr_available?"사용 가능":"미설치")+" · worker "+(r.worker_running?"실행":"중지");
    node.className="badge ok";
  } catch(e) { node.textContent="연결 실패 · "+e.message; node.className="badge error"; }
}
async function refreshDocuments() {
  if ($("#documents details[open]")) return;
  const r=await call("/documents"), box=$("#documents");
  if(!r.items.length){box.innerHTML='<p class="muted">등록된 PDF가 없습니다.</p>';return;}
  box.innerHTML=r.items.map(d=>'<details class="record" data-doc="'+esc(d.id)+'"><summary>'+
    esc(d.title||d.id.slice(0,12))+' · '+Number(d.page_count)+'쪽 · '+esc(d.status)+
    (d.status==="processing"?' · '+Number(d.job_progress||0)+'%':'')+'</summary>'+
    '<small>문서 '+esc(d.id)+' · '+esc(d.created_at)+' · 발행기관 '+esc(d.publisher||"미입력")+'</small>'+
    (d.status==="failed"||d.status==="cancelled"?'<button class="button" data-retry-job="'+esc(d.job_id)+'">PDF 추출 재시도</button>':'')+
    (d.status==="queued"?'<button class="button" data-cancel-job="'+esc(d.job_id)+'">대기 작업 취소</button>':'')+
    '<div class="form-grid"><label>발행기관<input data-publisher value="'+esc(d.publisher||"")+'"></label>'+
    '<label>발행 시각<input data-published type="datetime-local" value="'+esc(d.published_at?d.published_at.slice(0,16):"")+'"></label>'+
    '<label>이용 가능 시각<input data-available type="datetime-local" value="'+esc(d.available_at?d.available_at.slice(0,16):"")+'"></label></div>'+
    '<button class="button" data-save-meta>발행 정보 저장</button><button class="button" data-load-evidence>페이지 근거 열기</button>'+
    '<div data-evidence></div></details>').join("");
}
async function loadEvidence(details) {
  const r=await call("/documents/"+encodeURIComponent(details.dataset.doc)+"/evidence");
  $("[data-evidence]",details).innerHTML=r.items.map(x=>'<article class="record"><strong>페이지 '+Number(x.page)+
    ' · '+esc(x.review_status)+' · evidence '+Number(x.id)+'</strong><small>발행 '+esc(x.published_at||"미확인")+
    ' · 이용 '+esc(x.available_at||"미확인")+'</small><details><summary>원본 PDF 페이지 미리보기</summary><img class="pdf-page-preview" loading="lazy" alt="PDF '+Number(x.page)+'페이지 원문" src="/api/research/documents/'+encodeURIComponent(details.dataset.doc)+'/pages/'+Number(x.page)+'/preview"></details><details><summary>PDF page coordinates · '+Number(x.layout?.text_regions?.length||0)+' regions · '+esc(x.layout?.method||"not available")+'</summary><pre>'+esc(JSON.stringify(x.layout||{},null,2))+'</pre></details>'+
    '<details><summary>자동 표 후보 · '+Number(x.layout?.table_candidates?.length||0)+'개 · 모두 원문 확인 필요</summary><pre>'+esc(JSON.stringify(x.layout?.table_candidates||[],null,2))+'</pre></details><textarea data-evidence-text rows="5">'+esc(x.current_text)+'</textarea>'+
    '<label>검토 상태<select data-review-status><option value="needs_review">검토 필요</option><option value="verified">확인 완료</option><option value="rejected">제외</option></select></label>'+
    '<label>검토 메모<input data-review-note value="'+esc(x.review_note||"")+'"></label>'+
    '<button class="button" data-save-evidence="'+Number(x.id)+'">페이지 검토 저장</button><small>OCR 페이지는 원문 대조 뒤에만 확인 완료로 표시하세요.</small></article>').join("")||
    '<p class="muted">추출된 페이지 근거가 없습니다.</p>';
  r.items.forEach(x=>{const card=$("[data-save-evidence=\""+x.id+"\"]",details)?.closest(".record");if(card)$("[data-review-status]",card).value=x.review_status;});
}
async function refreshDatasets() {
  const r=await call("/datasets/price-snapshots"), select=$("#dataset-select"), old=select.value;
  select.innerHTML='<option value="">스냅샷 선택</option>'+r.items.map(x=>'<option value="'+esc(x.id)+'">'+esc(x.name)+' · '+Number(x.row_count).toLocaleString()+'행</option>').join("");
  if(r.items.some(x=>x.id===old))select.value=old;
}
async function refreshRuns() {
  const r=await call("/analysis-runs"), box=$("#runs");
  box.innerHTML=r.items.length?r.items.map(x=>'<details class="record" data-run="'+esc(x.id)+'"><summary>'+esc(x.kind)+' · '+esc(x.created_at)+'</summary>'+
    '<small>자료 '+esc(x.dataset_id)+' · 입력 SHA-256 '+esc(x.input_sha256)+'</small><pre>결과를 여세요.</pre></details>').join(""):'<p class="muted">저장된 분석 실행이 없습니다.</p>';
}
async function refreshAll(){await Promise.all([refreshStatus(),refreshDocuments(),refreshDatasets(),refreshRuns()]);}
function selectedDataset(){if(!$("#dataset-select").value)throw new Error("가격 스냅샷을 선택하세요.");return $("#dataset-select").value;}
function costs(){const v=Number($("#cost-rate").value);return{fee_rate:v/2,slippage_rate:v/2};}

$("#refresh").addEventListener("click",()=>refreshAll().catch(error));
$("#refresh-runs").addEventListener("click",()=>refreshRuns().catch(error));
$("#pdf-form").addEventListener("submit",async e=>{
  e.preventDefault();const form=e.currentTarget,button=e.submitter,file=$("#pdf-file").files[0];if(!file)return;button.disabled=true;
  try{const r=await call("/documents",{method:"POST",headers:{"Content-Type":"application/pdf"},body:file});
    $("#pdf-message").textContent="등록 완료 · "+r.status+" · "+r.page_count+"쪽 · 작업 "+r.job_id+(r.duplicate?" · 기존 자료":"");
    form.reset();await refreshDocuments();
  }catch(err){$("#pdf-message").textContent=err.message;}finally{button.disabled=false;}
});
$("#documents").addEventListener("click",async e=>{
  const d=e.target.closest("[data-doc]");if(!d)return;
  try{
    if(e.target.matches("[data-load-evidence]"))await loadEvidence(d);
    if(e.target.matches("[data-retry-job]")){
      const result=await call("/jobs/"+encodeURIComponent(e.target.dataset.retryJob)+"/retry",{
        method:"POST",body:{idempotency_key:idempotency("pdf-retry")},
      });
      d.open=false;await refreshDocuments();
      $("#pdf-message").textContent="PDF 추출 재시도 작업이 등록됐습니다 · "+result.job_id;
    }
    if(e.target.matches("[data-cancel-job]")){
      const result=await call("/jobs/"+encodeURIComponent(e.target.dataset.cancelJob)+"/cancel",{
        method:"POST",
      });
      d.open=false;await refreshDocuments();
      $("#pdf-message").textContent="대기 중인 PDF 작업을 취소했습니다 · "+result.job_id;
    }
    if(e.target.matches("[data-save-meta]")){
      const p=$("[data-published]",d).value,a=$("[data-available]",d).value;if(!p||!a)throw new Error("발행·이용 시각을 입력하세요.");
      await call("/documents/"+encodeURIComponent(d.dataset.doc)+"/metadata",{method:"PATCH",body:{publisher:$("[data-publisher]",d).value,published_at:new Date(p).toISOString(),available_at:new Date(a).toISOString()}});
      await refreshDocuments();
    }
    if(e.target.matches("[data-save-evidence]")){
      const card=e.target.closest(".record");
      await call("/evidence/"+e.target.dataset.saveEvidence,{method:"PATCH",body:{validation_status:$("[data-review-status]",card).value,
        corrected_text:$("[data-evidence-text]",card).value,note:$("[data-review-note]",card).value}});
      await loadEvidence(d);
    }
  }catch(err){error(err);}
});
$("#claim-form").addEventListener("submit",async e=>{
  e.preventDefault();const x=Object.fromEntries(new FormData(e.currentTarget));x.evidence_id=Number(x.evidence_id);x.score=Number(x.score);
  try{await call("/industry/claims",{method:"POST",body:x});$("#assessment-form").elements.industry_id.value=x.industry_id;$("#industry-result").textContent="산업 근거 저장 완료\n"+JSON.stringify(x,null,2);}
  catch(err){error(err);}
});
$("#assessment-form").addEventListener("submit",async e=>{
  e.preventDefault();const f=e.currentTarget;
  try{const r=await call("/industry/"+encodeURIComponent(f.elements.industry_id.value)+"/assessments",{method:"POST",body:{as_of:new Date(f.elements.as_of.value).toISOString(),rubric_version:"manual-equal-weight-v1"}});
    $("#industry-result").textContent=JSON.stringify(r,null,2);
  }catch(err){error(err);}
});
$("#mapping-form").addEventListener("submit",async e=>{
  e.preventDefault();const f=e.currentTarget;
  try{
    const exposure=f.elements.disclosed_exposure_ratio.value;
    const exposureEvidence=f.elements.exposure_evidence_id.value;
    const r=await call("/company-mappings",{method:"POST",body:{
      symbol:f.elements.symbol.value,industry_id:f.elements.industry_id.value,reviewed_status:f.elements.reviewed_status.value,
      evidence_ids:f.elements.evidence_ids.value.split(",").map(x=>Number(x.trim())).filter(Number.isFinite),
      as_of:new Date(f.elements.as_of.value).toISOString(),
      disclosed_exposure_ratio:exposure===""?null:Number(exposure),
      exposure_evidence_id:exposureEvidence===""?null:Number(exposureEvidence),
    }});
    $("#mapping-id").value=r.mapping_id;
    $("#mapping-message").textContent="연결 저장 · "+r.mapping_id+" · "+(r.decision.eligible?"적격":"미적격: "+r.decision.reason_codes.join(", "));
  }catch(err){$("#mapping-message").textContent=err.message;}
});
$("#universe-save").addEventListener("click",async e=>{
  const button=e.currentTarget;button.disabled=true;
  try{
    const mappingId=$("#mapping-id").value.trim();if(!mappingId)throw new Error("먼저 저장된 기업 연결 ID를 입력하세요.");
    const value=key=>{const x=$('[data-universe="'+key+'"]').value;return x==="null"?null:x==="true";};
    const available=$("#universe-available").value;if(!available)throw new Error("자료 공개 시각을 입력하세요.");
    const r=await call("/universes/snapshots",{method:"POST",body:{
      as_of:new Date($("#universe-date").value).toISOString(),rule_version:"eligibility-v1",limit:100,
      candidates:[{mapping_id:mappingId,investable:value("investable"),liquidity_pass:value("liquidity_pass"),
        listing_history_pass:value("listing_history_pass"),not_suspended:value("not_suspended"),
        financials_pass:value("financials_pass"),data_available_at:available?new Date(available).toISOString():null}],
    }});
    $("#mapping-message").textContent="후보 스냅샷 저장 · "+r.snapshot_id+" · 적격 "+JSON.stringify(r.snapshot.eligible_symbols||[]);
  }catch(err){$("#mapping-message").textContent=err.message;}
  finally{button.disabled=false;}
});
$("#dataset-form").addEventListener("submit",async e=>{
  e.preventDefault();const f=e.currentTarget,b=e.submitter;b.disabled=true;
  try{
    const bars=await priceRows($("#price-file").files[0]);const financials=await financialRows($("#financial-file").files[0],new Set(bars.map(x=>x.symbol)));
    if(!f.elements.rights_confirmed.checked)throw new Error("자료 이용 권리를 확인해야 합니다.");
    const r=await call("/datasets/price-snapshots",{method:"POST",body:{name:f.elements.name.value,source_label:f.elements.source_label.value,
      rights_confirmed:true,rights_note:f.elements.rights_note.value,bars,financials}});
    $("#dataset-message").textContent="저장 완료 · "+r.dataset.row_count+"행 · SHA-256 "+r.dataset.sha256;
    f.reset();await refreshDatasets();$("#dataset-select").value=r.dataset.id;
  }catch(err){$("#dataset-message").textContent=err.message;}finally{b.disabled=false;}
});
$("#backtest").addEventListener("click",async e=>{
  const button=e.currentTarget;button.disabled=true;
  try{const r=await call("/backtests",{method:"POST",body:{dataset_id:selectedDataset(),idempotency_key:idempotency("backtest"),
    initial_cash:Number($("#cash").value),lookback:Number($("#lookback").value),hold_days:Number($("#hold-days").value),top_k:Number($("#top-k").value),
    strategy:$("#strategy").value,...costs(),execution_model:$("#execution").value,max_volume_participation:Number($("#participation").value)/100,
    sell_tax_rate:Number($("#sell-tax").value),entry_delay_sessions:Number($("#entry-delay").value)}});
    display(r);await refreshRuns();
  }catch(err){error(err);}finally{button.disabled=false;}
});
$("#train").addEventListener("click",async e=>{
  const button=e.currentTarget;button.disabled=true;
  try{const r=await call("/training-runs",{method:"POST",body:{dataset_id:selectedDataset(),idempotency_key:idempotency("candidate"),
    lookback:Number($("#lookback").value),horizon:Number($("#horizon").value),task:$("#task").value,
    leaders_per_industry:Number($("#recovery-leaders").value),
    include_pdf_features:$("#pdf-features").checked,
    experiment_id:$("#experiment-id").value.trim()||null,...costs()}});
    display(r);await refreshRuns();
  }catch(err){error(err);}finally{button.disabled=false;}
});
$("#recovery-labels").addEventListener("click",async e=>{
  const button=e.currentTarget;button.disabled=true;
  try{const r=await call("/recovery-labels/runs",{method:"POST",body:{dataset_id:selectedDataset(),
    idempotency_key:idempotency("recovery-label"),lookback:Number($("#recovery-lookback").value),
    horizon:Number($("#recovery-horizon").value),leaders_per_industry:Number($("#recovery-leaders").value),...costs()}});
    display(r);await refreshRuns();
  }catch(err){error(err);}finally{button.disabled=false;}
});
$("#observe").addEventListener("click",async e=>{
  const button=e.currentTarget;button.disabled=true;
  try{const r=await call("/paper-observations",{method:"POST",body:{dataset_id:selectedDataset(),as_of:$("#observe-date").value,
    lookback:Number($("#observe-lookback").value),top_k:Number($("#observe-top-k").value),
    model_run_id:$("#observe-model-run-id").value.trim()||null,
    initial_budget:Number($("#observe-budget").value),allocation_ratio:Number($("#observe-allocation-ratio").value)}});
    $("#observation-id").value=r.observation_id;display(r);
  }catch(err){error(err);}finally{button.disabled=false;}
});
$("#outcome").addEventListener("click",async e=>{
  const button=e.currentTarget;button.disabled=true;
  try{const id=$("#observation-id").value.trim();if(!id)throw new Error("관측 ID를 입력하세요.");
    const r=await call("/paper-observations/"+encodeURIComponent(id)+"/outcomes",{method:"POST",body:{horizon:Number($("#outcome-horizon").value),...costs()}});
    display(r);
  }catch(err){error(err);}finally{button.disabled=false;}
});
$("#runs").addEventListener("toggle",async e=>{
  const d=e.target;if(!d.matches("details[data-run]")||!d.open)return;
  try{const r=await call("/analysis-runs/"+encodeURIComponent(d.dataset.run));$("pre",d).textContent=JSON.stringify(r,null,2);}
  catch(err){$("pre",d).textContent=err.message;}
},true);
$("#observe-date").value=new Date().toISOString().slice(0,10);
const nowLocal=()=>{const d=new Date(Date.now()-new Date().getTimezoneOffset()*60000);return d.toISOString().slice(0,16);};
$("#mapping-form").elements.as_of.value=nowLocal();
$("#assessment-form").elements.as_of.value=nowLocal();
$("#universe-date").value=nowLocal();
refreshAll().catch(error);setInterval(()=>{refreshStatus().catch(()=>{});refreshDocuments().catch(()=>{});},5000);
