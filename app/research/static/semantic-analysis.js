(() => {
  let activeBatch=null, activeRun=null, currentPage=1, runCache=null, refreshing=false;
  const statuses={queued:"분석 대기",waiting:"추출·분석 대기",running:"분석 중",waiting_model:"로컬 모델 연결 대기",completed:"완료",partial:"일부 완료·검토 필요",failed:"실패"};
  const errors={local_model_unavailable:"로컬 모델 서버를 실행하세요.",local_model_missing:"설치된 모델을 선택하세요.",local_model_digest_changed:"모델 버전이 변경됐습니다. 설정을 다시 확인하고 새 분석을 실행하세요.",local_model_timeout:"모델 응답 시간이 초과됐습니다.",invalid_model_output:"모델 응답 형식이 올바르지 않습니다.",model_output_truncated:"모델 출력이 길이 제한으로 잘렸습니다.",source_extraction_failed:"PDF 수집 또는 추출 실패",document_has_no_usable_text:"분석 가능한 텍스트가 없습니다.",evidence_changed_during_analysis:"분석 중 원문 검토 내용이 변경됐습니다. 새 분석을 실행하세요.",analysis_paused:"분석 중지됨",all_document_chunks_failed:"모든 분석 단위가 실패했습니다."};
  const showError=error=>{$("#semantic-message").textContent=errors[error.message]||error.message||String(error);};

  async function settings() {
    const [saved,available]=await Promise.all([call("/semantic/settings"),call("/semantic/models")]);
    const form=$("#semantic-settings-form"), select=$("#semantic-model");
    select.innerHTML='<option value="">로컬 모델 선택</option>'+available.models.map(x=>'<option value="'+esc(x.name)+'">'+esc(x.name)+'</option>').join('');
    if (available.models.some(x=>x.name===saved.settings.model)) select.value=saved.settings.model;
    form.elements.enabled.checked=saved.configured?saved.settings.enabled:true;
    form.elements.cpu_only.checked=saved.settings.cpu_only;
    $("#semantic-status").textContent=available.available?"로컬 모델 준비됨 · "+available.models.length+"개 · "+(saved.configured?"설정 저장됨":"모델을 선택하고 설정을 저장하세요."):"로컬 모델 서버가 연결되지 않았습니다. 설치·실행 후 새로고침하세요.";
    showControl(saved.control);
  }
  function showControl(control) {
    $("#semantic-pause").disabled=control.paused;
    $("#semantic-resume").disabled=!control.paused;
    if (control.paused) $("#semantic-message").textContent="분석이 중지됐습니다. 현재 분석 단위가 끝난 뒤 대기하며 완료된 단위는 재사용합니다.";
  }
  async function batchList() {
    const {items}=await call("/folder-batches");
    const select=$("#semantic-batch");
    select.innerHTML='<option value="">폴더 작업 선택</option>'+items.map(x=>'<option value="'+esc(x.id)+'">'+esc(x.created_at)+' · '+Number(x.summary.total)+'개 PDF</option>').join('');
    if (activeBatch && items.some(x=>x.id===activeBatch)) select.value=activeBatch;
    else if (items.length) { activeBatch=items[0].id;select.value=activeBatch; }
  }
  function renderRun(run) {
    const pages=Math.max(1,Math.ceil(run.files.length/10));
    currentPage=Math.max(1,Math.min(currentPage,pages));
    const done=run.files.filter(x=>["completed","partial","failed"].includes(x.status)).length;
    const progress=run.files.reduce((sum,x)=>sum+x.completed_chunks,0), total=run.files.reduce((sum,x)=>sum+x.total_chunks,0);
    const pager='<nav class="folder-pagination"><button class="button" data-semantic-page="'+(currentPage-1)+'" '+(currentPage===1?'disabled':'')+'>이전</button><span>'+currentPage+' / '+pages+' 페이지</span><button class="button" data-semantic-page="'+(currentPage+1)+'" '+(currentPage===pages?'disabled':'')+'>다음</button></nav>';
    $("#semantic-run-detail").innerHTML='<article class="record"><strong>'+esc(run.paused?'분석 중지됨':statuses[run.status]||run.status)+'</strong><p>파일 '+done+'/'+run.files.length+' · 분석 단위 '+progress+'/'+total+'</p><small>'+esc(run.config.model)+' · '+esc(errors[run.error_code]||run.error_code||'')+'</small>'+
      (run.report_ready?'<div class="button-row"><a class="button primary" target="_blank" rel="noopener" href="/api/research/semantic-runs/'+encodeURIComponent(run.id)+'/report.html">종합 보고서 열기</a><a class="button" href="/api/research/semantic-runs/'+encodeURIComponent(run.id)+'/report.json">전체 JSON</a><a class="button" href="/api/research/semantic-runs/'+encodeURIComponent(run.id)+'/report.csv">산업 비교 CSV</a></div>':'')+
      pager+run.files.slice((currentPage-1)*10,currentPage*10).map(x=>'<div class="record"><strong>'+esc(x.relative_path)+'</strong><small>'+esc(statuses[x.status]||x.status)+' · '+Number(x.completed_chunks)+'/'+Number(x.total_chunks)+' · '+esc(errors[x.error_code]||x.error_code||'')+'</small></div>').join('')+pager+'</article>';
  }
  async function refreshRuns() {
    if (refreshing) return;
    refreshing=true;
    try {
      showControl(await call("/semantic/control"));
      if (!activeBatch) return;
      const requestedBatch=activeBatch;
      const {items}=await call("/folder-batches/"+encodeURIComponent(requestedBatch)+"/analysis-runs");
      if (requestedBatch!==activeBatch) return;
      $("#semantic-run").innerHTML='<option value="">분석 실행 선택</option>'+items.map(x=>'<option value="'+esc(x.id)+'">'+esc(x.created_at)+' · '+esc(statuses[x.status]||x.status)+'</option>').join('');
      if (!items.some(x=>x.id===activeRun)) { activeRun=items[0]?.id||null;currentPage=1; }
      $("#semantic-run").value=activeRun||'';
      if (activeRun) {
        const requestedRun=activeRun;
        const {run}=await call("/semantic-runs/"+encodeURIComponent(requestedRun));
        if (requestedRun!==activeRun||requestedBatch!==activeBatch) return;
        runCache=run;renderRun(run);
      } else $("#semantic-run-detail").innerHTML='<p class="muted">이 폴더 작업의 분석 실행이 없습니다. 분석을 시작하면 추출 완료된 문서부터 처리합니다.</p>';
    } finally { refreshing=false; }
  }
  function selectBatch(id) {
    if (activeBatch===id) return;
    activeBatch=id;activeRun=null;currentPage=1;
    $("#semantic-batch").value=id;
    refreshRuns().catch(showError);
  }
  globalThis.researchSemantic={selectBatch};
  $("#semantic-settings-form").addEventListener("submit",async event=>{
    event.preventDefault();const form=event.currentTarget,button=event.submitter;button.disabled=true;
    try {
      const result=await call("/semantic/settings",{method:"POST",body:{enabled:form.elements.enabled.checked,model:$("#semantic-model").value,cpu_only:form.elements.cpu_only.checked}});
      $("#semantic-status").textContent="설정 저장됨 · "+result.settings.model+" · 새 폴더 자동 분석 "+(result.settings.enabled?"켜짐":"꺼짐");
    } catch(error) { showError(error); } finally { button.disabled=false; }
  });
  $("#semantic-start").addEventListener("click",async event=>{
    const button=event.currentTarget;button.disabled=true;
    try {
      if (!activeBatch) throw new Error("분석할 폴더 작업을 선택하세요.");
      const result=await call("/folder-batches/"+encodeURIComponent(activeBatch)+"/analyze",{method:"POST",body:{idempotency_key:idempotency("semantic")}});
      activeRun=result.run.id;currentPage=1;$("#semantic-message").textContent="자동 분석과 보고서 생성 작업을 등록했습니다.";
      await refreshRuns();
    } catch(error) { showError(error); } finally { button.disabled=false; }
  });
  $("#semantic-batch").addEventListener("change",event=>selectBatch(event.currentTarget.value));
  $("#semantic-run").addEventListener("change",event=>{activeRun=event.currentTarget.value;currentPage=1;refreshRuns().catch(showError);});
  for (const action of ['pause','resume']) $("#semantic-"+action).addEventListener("click",async event=>{
    const button=event.currentTarget;button.disabled=true;
    try { showControl(await call('/semantic/control',{method:'POST',body:{action}}));$("#semantic-message").textContent=action==='pause'?'분석 중지를 요청했습니다. 현재 분석 단위 완료 후 중지합니다.':'분석을 재개했습니다.';await refreshRuns(); }
    catch(error){showError(error);button.disabled=false;}
  });
  $("#semantic-run-detail").addEventListener("click",event=>{if(event.target.dataset.semanticPage&&runCache){currentPage=Number(event.target.dataset.semanticPage);renderRun(runCache);}});
  $("#semantic-refresh").addEventListener("click",async()=>{try{await Promise.all([settings(),batchList()]);await refreshRuns();}catch(error){showError(error);}});
  Promise.all([settings(),batchList()]).then(refreshRuns).catch(showError);
  setInterval(()=>{if(!document.hidden)refreshRuns().catch(showError);},5000);
})();
