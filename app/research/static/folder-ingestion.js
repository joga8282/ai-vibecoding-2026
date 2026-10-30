(() => {
  let activeBatch = null;
  let refreshing = false;
  let filePage = 1;
  let detailCache = null;
  let detailRequest = 0;
  let changingControl = false;
  const pageSize = 10;
  const messages = {
    absolute_local_folder_required: "절대 경로로 로컬 폴더를 입력하세요.",
    linked_folder_not_allowed: "바로가기·심볼릭 링크·junction 폴더는 사용할 수 없습니다.",
    select_a_specific_folder: "드라이브 전체 대신 분석할 폴더를 선택하세요.",
    research_storage_is_not_a_source: "연구 원본 저장 폴더는 수집 대상으로 선택할 수 없습니다.",
    folder_not_accessible: "폴더에 접근할 수 없습니다.", file_not_accessible: "파일에 접근할 수 없습니다.",
    folder_entry_limit_exceeded: "폴더 항목이 너무 많습니다. 더 작은 폴더를 선택하세요.",
    folder_pdf_limit_exceeded: "한 작업에서 PDF는 최대 2,000개까지 처리합니다.",
    waiting_for_stable_file: "파일 복사가 끝나기를 기다리는 중", file_never_stabilized: "파일이 계속 변경되어 보류됐습니다. 복사 후 다시 수집하세요.",
    pdf_too_large: "PDF 크기가 32MB를 초과합니다.", invalid_pdf_signature: "PDF 파일 형식이 올바르지 않습니다.",
    pdf_parse_failed: "손상되었거나 암호화된 PDF입니다.", stored_pdf_integrity_error: "보관 원본의 해시가 일치하지 않습니다.",
    pdf_import_failed: "PDF 수집 중 오류가 발생했습니다.", linked_file_not_allowed: "링크 파일은 처리하지 않습니다.",
  };
  const label = code => messages[code] || code || "";
  const statusNames = {collecting:"수집 중", extracting:"페이지 추출 중", paused:"추출 중지됨", completed:"완료", partial:"일부 완료", failed:"실패", needs_review:"추출 완료·검토 필요", cancelled:"수집 취소"};
  const notify = error => { $("#folder-message").textContent = label(error.message || String(error)); };

  async function sources() {
    const result = await call("/folder-sources");
    const select = $("#folder-source-select"), previous = select.value;
    select.innerHTML = '<option value="">폴더 선택</option>' + result.items.map(x =>
      '<option value="'+esc(x.id)+'">'+esc(x.root_path)+(x.recursive?' · 하위 폴더 포함':'')+'</option>').join("");
    if (result.items.some(x => x.id === previous)) select.value = previous;
  }

  async function detail(id) {
    const request = ++detailRequest;
    const {batch} = await call("/folder-batches/"+encodeURIComponent(id));
    if (id !== activeBatch || request !== detailRequest) return;
    detailCache = batch;
    renderDetail(batch);
    globalThis.researchSemantic?.selectBatch(id);
  }

  function renderDetail(batch) {
    const s = batch.summary;
    const pages = Math.max(1, Math.ceil(batch.files.length/pageSize));
    filePage = Math.max(1,Math.min(filePage,pages));
    const start = (filePage-1)*pageSize;
    const pagination = '<nav class="folder-pagination" aria-label="PDF 파일 목록 페이지">'+
      '<button class="button" data-folder-page="'+(filePage-1)+'" '+(filePage===1?'disabled':'')+'>이전</button>'+
      '<span>'+filePage+' / '+pages+' 페이지 · 전체 '+batch.files.length+'개'+(batch.files.length?' ('+(start+1)+'~'+Math.min(start+pageSize,batch.files.length)+')':'')+'</span>'+
      '<button class="button" data-folder-page="'+(filePage+1)+'" '+(filePage===pages?'disabled':'')+'>다음</button></nav>';
    $("#folder-batch-detail").innerHTML = '<article class="record"><strong>'+esc(statusNames[batch.status]||batch.status)+
      ' · '+s.total+'개 PDF</strong><p class="muted">신규 '+s.registered+' · 중복 '+s.duplicate+' · 수집 실패 '+s.failed+
      ' · 안정화 대기 '+s.waiting+' · 추출 완료 '+s.extracted+' · 검토 필요 '+s.needs_review+' · 추출 실패 '+s.extraction_failed+'</p>'+
      (batch.status==='collecting'?'<button class="button" data-folder-cancel="'+esc(batch.id)+'">수집 취소</button>':'')+
      '<small>제외된 링크 '+batch.scan.linked_skipped+' · 기타 항목 '+batch.scan.ignored+'</small>'+
      batch.scan.errors.map(x=>'<p class="error-text">'+esc(x.relative_path)+' · '+esc(label(x.code))+'</p>').join('')+
      pagination+batch.files.slice(start,start+pageSize).map(x=>'<div class="record" data-folder-file><strong>'+esc(x.relative_path)+'</strong><small>'+esc(x.document_status||x.status)+
        (x.extraction_progress!=null?' · '+Number(x.extraction_progress)+'%':'')+' '+esc(label(x.error_code||x.extraction_error))+'</small>'+
        (x.document_id?'<button class="button" data-folder-document="'+esc(x.document_id)+'" data-filename="'+esc(x.relative_path)+'">추출 페이지 보기</button>':'')+'</div>').join('')+pagination+'</article>';
  }

  function showControl(state) {
    $("#extraction-pause").disabled = state.paused;
    $("#extraction-resume").disabled = !state.paused;
    $("#extraction-control-status").textContent = state.paused
      ? '전체 추출 중지됨 · 대기 '+state.queued+'개. 처리 중 문서는 현재 페이지 후 중지합니다. 재개 시 중단 문서는 처음부터 추출합니다.'
      : '추출 실행 중 · 대기 '+state.queued+'개 · 처리 중 '+state.running+'개';
  }

  async function refreshControl() {
    const state = await call("/extraction-control");
    if (!changingControl) showControl(state);
  }

  async function batches() {
    if (refreshing) return;
    refreshing = true;
    try {
      const result = await call("/folder-batches");
      await refreshControl();
      $("#folder-batches").innerHTML = result.items.length ? result.items.map(x =>
        '<button class="button" data-folder-batch="'+esc(x.id)+'">'+esc(x.created_at)+' · '+esc(statusNames[x.status]||x.status)+' · '+Number(x.summary.total)+'개</button>').join("") : '<p class="muted">아직 폴더 수집 작업이 없습니다.</p>';
      if (activeBatch) await detail(activeBatch);
    } finally { refreshing = false; }
  }

  $("#folder-source-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget, button = event.submitter;
    button.disabled = true;
    try {
      const result = await call("/folder-sources", {method:"POST", body:{path:form.elements.path.value.trim(), recursive:form.elements.recursive.checked}});
      await sources(); $("#folder-source-select").value = result.source.id;
      $("#folder-message").textContent = "폴더가 등록됐습니다. 수집·추출 버튼을 누르면 PDF 처리를 시작합니다.";
    } catch (error) { notify(error); } finally { button.disabled = false; }
  });
  $("#folder-collect").addEventListener("click", async event => {
    const button = event.currentTarget; button.disabled = true;
    try {
      const id = $("#folder-source-select").value;
      if (!id) throw new Error("등록된 폴더를 선택하세요.");
      const result = await call("/folder-sources/"+encodeURIComponent(id)+"/scan", {method:"POST",body:{idempotency_key:idempotency("folder-scan")}});
      activeBatch = result.batch.id; filePage=1; await batches();
      $("#folder-message").textContent = result.batch.summary.total+"개 PDF를 수집 작업에 등록했습니다.";
    } catch(error) { notify(error); } finally { button.disabled = false; }
  });
  $("#folder-refresh").addEventListener("click", () => Promise.all([sources(), batches()]).catch(notify));
  $("#folder-batches").addEventListener("click", event => {
    const id = event.target.dataset.folderBatch;
    if (id) { if (activeBatch!==id) filePage=1; activeBatch = id; detail(id).catch(notify); }
  });
  for (const [selector, action] of [["#extraction-pause","pause"],["#extraction-resume","resume"]]) {
    $(selector).addEventListener("click", async event => {
      const button=event.currentTarget;
      changingControl=true; button.disabled=true;
      try {
        const state=await call("/extraction-control",{method:"POST",body:{action}});
        showControl(state);
        $("#folder-message").textContent = state.paused ? "전체 추출 중지를 요청했습니다. 대기 목록과 완료된 결과는 보존됩니다." : "추출을 재개했습니다.";
      } catch(error) { notify(error); button.disabled=false; }
      finally { changingControl=false; }
      await batches().catch(notify);
    });
  }
  $("#folder-batch-detail").addEventListener("click", async event => {
    const target = event.target;
    try {
      if (target.dataset.folderPage && detailCache) {
        filePage=Number(target.dataset.folderPage);
        renderDetail(detailCache);
        return;
      }
      if (target.dataset.folderCancel) {
        await call("/folder-batches/"+encodeURIComponent(target.dataset.folderCancel)+"/cancel",{method:"POST"});
        $("#folder-message").textContent = "다음 파일 수집을 취소했습니다. 진행 중인 파일과 등록된 문서의 추출은 완료될 수 있습니다.";
        await batches();
      }
      if (target.dataset.folderDocument) {
        const id = target.dataset.folderDocument;
        let record = $("#documents").querySelector('[data-doc="'+id+'"]');
        if (!record) {
          record = document.createElement("details"); record.className="record"; record.dataset.doc=id;
          record.innerHTML='<summary>'+esc(target.dataset.filename)+'</summary><div data-evidence></div>';
          $("#documents").prepend(record);
        }
        record.open=true; await loadEvidence(record); record.scrollIntoView({behavior:"smooth"});
      }
    } catch(error) { notify(error); }
  });
  Promise.all([sources(), batches()]).catch(notify);
  setInterval(() => { if (!document.hidden) batches().catch(notify); }, 5000);
})();
