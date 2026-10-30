async function refreshExperiments() {
  if ($("#experiments details[open]")) return;
  const result = await call("/model-experiments");
  $("#experiments").innerHTML = result.items.length
    ? result.items.map(item => '<details class="record" data-experiment="' + esc(item.id) + '"><summary>' +
      esc(item.name) + ' · ' + esc(item.status) + '</summary><small>' + esc(item.id) +
      ' · ' + esc(item.task) + ' · SHA-256 ' + esc(item.input_sha256) + '</small><pre>평가 결과를 열어 보세요.</pre></details>').join("")
    : '<p class="muted">사전 등록한 실험이 없습니다.</p>';
}
async function refreshModels() {
  const result = await call("/models");
  $("#models").innerHTML = result.items.length
    ? result.items.map(item => '<article class="record"><strong>' + esc(item.model_version || item.run_id) +
      '</strong><small>' + esc(item.run_id) + ' · 검토 ' + esc(item.review_status || '대기') +
      ' · ' + (item.active ? '활성' : '비활성') + ' · 특징 ' + esc(item.feature_names || '') +
      '</small><button class="button" data-pick-model="' + esc(item.run_id) + '">후보 선택</button></article>').join("")
    : '<p class="muted">등록된 ML 후보가 없습니다.</p>';
}
async function refreshExperimentDatasets() {
  const result = await call("/datasets/price-snapshots");
  const select = $("#experiment-datasets");
  const selected = new Set(Array.from(select.selectedOptions).map(item => item.value));
  select.innerHTML = result.items.map(item => '<option value="' + esc(item.id) + '">' +
    esc(item.name) + ' · ' + Number(item.row_count).toLocaleString() + '행</option>').join("");
  Array.from(select.options).forEach(item => { item.selected = selected.has(item.value); });
}
async function refreshModelWorkspace() {
  try { await Promise.all([refreshExperiments(), refreshModels(), refreshExperimentDatasets()]); }
  catch (failure) { $("#experiment-message").textContent = failure.message; }
}
$("#experiment-register").addEventListener("click", async event => {
  const button = event.currentTarget; button.disabled = true;
  try {
    const dataset_ids = Array.from($("#experiment-datasets").selectedOptions).map(item => item.value);
    if (dataset_ids.length < 2) throw new Error("겹치지 않는 기간의 가격 스냅샷을 2개 이상 선택하세요.");
    const variants = ["baseline"];
    if ($("#experiment-pdf").checked) variants.push("pdf_industry");
    const totalCost = Number($("#cost-rate").value);
    const result = await call("/model-experiments", {method:"POST", body:{
      name:$("#experiment-name").value, task:$("#task").value, dataset_ids, variants,
      lookback:Number($("#lookback").value), horizon:Number($("#horizon").value),
      minimum_train_samples:30, minimum_evaluation_samples:10,
      fee_rate:totalCost/2, slippage_rate:totalCost/2,
      leaders_per_industry:Number($("#recovery-leaders").value),
      minimum_test_samples:Number($("#experiment-min-samples").value),
      minimum_test_accuracy:Number($("#experiment-min-accuracy").value),
      minimum_test_top_k_precision:Number($("#experiment-min-precision").value),
      minimum_pdf_top_k_precision_lift:Number($("#experiment-min-lift").value),
    }});
    $("#experiment-id").value = result.experiment.id;
    $("#experiment-message").textContent = "기준 잠금 완료 · " + result.experiment.id +
      " · SHA-256 " + result.experiment.input_sha256;
    await refreshExperiments();
  } catch (failure) { $("#experiment-message").textContent = failure.message; }
  finally { button.disabled = false; }
});
$("#experiments").addEventListener("toggle", async event => {
  const details = event.target;
  if (!details.matches("details[data-experiment]") || !details.open) return;
  try {
    const result = await call("/model-experiments/" + encodeURIComponent(details.dataset.experiment));
    $("pre", details).textContent = JSON.stringify(result.experiment, null, 2);
  } catch (failure) { $("pre", details).textContent = failure.message; }
}, true);
$("#models").addEventListener("click", event => {
  const button = event.target.closest("[data-pick-model]");
  if (button) $("#model-run-id").value = button.dataset.pickModel;
});
$("#refresh-models").addEventListener("click", () => refreshModelWorkspace());
$("#model-review").addEventListener("click", async event => {
  const button = event.currentTarget; button.disabled = true;
  try {
    const id = $("#model-run-id").value.trim();
    const result = await call("/models/" + encodeURIComponent(id) + "/review", {method:"POST", body:{
      reviewer:$("#model-reviewer").value, note:$("#model-review-note").value,
    }});
    display(result); await refreshModels();
  } catch (failure) { error(failure); }
  finally { button.disabled = false; }
});
for (const [selector, action] of [["#model-activate","activate"],["#model-restore","restore"]]) {
  $(selector).addEventListener("click", async event => {
    const button = event.currentTarget; button.disabled = true;
    try {
      const result = await call("/models/" + encodeURIComponent($("#model-run-id").value.trim()) + "/" + action, {
        method:"POST", body:{actor:$("#model-reviewer").value,note:$("#model-action-note").value},
      });
      display(result); await refreshModels();
    } catch (failure) { error(failure); }
    finally { button.disabled = false; }
  });
}
$("#model-score").addEventListener("click", async event => {
  const button = event.currentTarget; button.disabled = true;
  try {
    const features = JSON.parse($("#model-score-features").value);
    const result = await call("/models/" + encodeURIComponent($("#model-run-id").value.trim()) + "/score", {
      method:"POST", body:{features},
    });
    display(result);
  } catch (failure) { error(failure); }
  finally { button.disabled = false; }
});
$("#model-predict").addEventListener("click", async event => {
  const button = event.currentTarget; button.disabled = true;
  try {
    const result = await call("/models/" + encodeURIComponent($("#model-run-id").value.trim()) + "/predict", {
      method:"POST", body:{
        dataset_id:selectedDataset(), symbol:$("#model-predict-symbol").value.trim(),
        as_of:$("#model-predict-date").value,
        idempotency_key:"model-predict-" + crypto.randomUUID(),
      },
    });
    display(result);
  } catch (failure) { error(failure); }
  finally { button.disabled = false; }
});
refreshModelWorkspace();
setInterval(() => refreshModelWorkspace(), 7000);
