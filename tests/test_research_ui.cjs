const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const {randomUUID} = require("node:crypto");

const source = fs.readFileSync("app/research/static/research.js", "utf8");
const elements = new Map();
const listeners = new Map();
const requests = [];
const responses = new Map();

function element(selector) {
  if (!elements.has(selector)) {
    const result = {
      value: "",
      textContent: "",
      innerHTML: "",
      className: "",
      disabled: false,
      checked: false,
      files: [],
      addEventListener(type, callback) { listeners.set(`${selector}:${type}`, callback); },
      reset() { this.resetCount = (this.resetCount || 0) + 1; },
    };
    if (selector.endsWith("-form")) {
      result.elements = new Proxy({}, {get: (_target, key) => element(`${selector}.${String(key)}`)});
    }
    elements.set(selector, result);
  }
  return elements.get(selector);
}

const context = {
  document: {querySelector: element},
  Headers,
  Blob,
  URL,
  Date,
  Math,
  Number,
  String,
  Set,
  Object,
  JSON,
  Error,
  crypto: {randomUUID},
  setInterval() { return 1; },
  fetch: async (url, options = {}) => {
    const method = options.method || "GET";
    requests.push({url, method, body:options.body});
    const items = responses.get(method+" "+url) || (url.endsWith("/status")
      ? {ocr_available: true, worker_running: true}
      : {items: []});
    return {ok: true, status: 200, text: async () => JSON.stringify(items)};
  },
};
vm.runInNewContext(source, context, {filename: "research.js"});
vm.runInNewContext(fs.readFileSync("app/research/static/folder-ingestion.js", "utf8"), context, {filename:"folder-ingestion.js"});
responses.set("GET /api/research/semantic/settings",{configured:false,settings:{model:"mock-local-model",enabled:false,cpu_only:true},control:{paused:false}});
responses.set("GET /api/research/semantic/models",{available:true,models:[{name:"mock-local-model",digest:"mock-digest"}]});
responses.set("GET /api/research/semantic/control",{paused:false});
vm.runInNewContext(fs.readFileSync("app/research/static/semantic-analysis.js", "utf8"), context, {filename:"semantic-analysis.js"});

async function submitPriceFile(file) {
  element("#price-file").files = [file];
  element("#financial-file").files = [];
  element("#dataset-form.rights_confirmed").checked = true;
  element("#dataset-form.name").value = "synthetic";
  element("#dataset-form.source_label").value = "local test";
  element("#dataset-form.rights_note").value = "Synthetic local verification only.";
  const callback = listeners.get("#dataset-form:submit");
  assert.ok(callback, "price CSV submit handler is registered");
  await callback({
    preventDefault() {},
    submitter: {disabled: false},
    currentTarget: element("#dataset-form"),
  });
  return element("#dataset-message").textContent;
}

(async () => {
  const oversized = await submitPriceFile({
    size: 12 * 1024 * 1024 + 1,
    async text() { throw new Error("Oversized input must be rejected before reading."); },
  });
  assert.match(oversized, /12MB/);

  const rows = ["symbol,industry_id,day,close,available_at"];
  for (let i = 0; i < 50001; i++) rows.push("A,sector,2024-01-01,1,2024-01-01");
  const tooManyRows = await submitPriceFile({
    size: Buffer.byteLength(rows.join("\n")),
    async text() { return rows.join("\n"); },
  });
  assert.match(tooManyRows, /50,000/);
  assert.equal(requests.filter(item => item.method === "POST" && item.url.endsWith("/datasets/price-snapshots")).length, 0);
  await new Promise(setImmediate);

  // Browser dispatch clears currentTarget before asynchronous work finishes.
  responses.set("POST /api/research/documents", {status:"queued",page_count:1,job_id:"synthetic-job"});
  element("#pdf-file").files=[new Blob(["%PDF-1.7 synthetic"] ,{type:"application/pdf"})];
  const pdfButton={disabled:false};
  const pdfEvent={preventDefault(){},currentTarget:element("#pdf-form"),submitter:pdfButton};
  const pdfSubmit=listeners.get("#pdf-form:submit")(pdfEvent);
  pdfEvent.currentTarget=null;
  await pdfSubmit;
  assert.equal(element("#pdf-form").resetCount,1);
  assert.equal(pdfButton.disabled,false);
  assert.match(element("#pdf-message").textContent,/synthetic-job/);

  const folderPath="D:\\synthetic-input";
  responses.set("POST /api/research/folder-sources",{source:{id:"synthetic-folder"}});
  responses.set("GET /api/research/folder-sources",{items:[{id:"synthetic-folder",root_path:folderPath,recursive:true}]});
  element("#folder-source-form.path").value=folderPath;
  element("#folder-source-form.recursive").checked=true;
  const folderButton={disabled:false};
  const folderEvent={preventDefault(){},currentTarget:element("#folder-source-form"),submitter:folderButton};
  const registration=listeners.get("#folder-source-form:submit")(folderEvent);
  folderEvent.currentTarget=null;
  await registration;
  assert.equal(folderButton.disabled,false);
  assert.equal(element("#folder-source-select").value,"synthetic-folder");
  const folderRequest=requests.find(x=>x.url==="/api/research/folder-sources"&&x.method==="POST");
  assert.deepEqual(JSON.parse(folderRequest.body),{path:folderPath,recursive:true});

  const batch={id:"synthetic-batch",status:"completed",summary:{total:0,registered:0,duplicate:0,failed:0,waiting:0,extracted:0,needs_review:0,extraction_failed:0},scan:{linked_skipped:0,ignored:0,errors:[]},files:[]};
  responses.set("POST /api/research/folder-sources/synthetic-folder/scan",{batch});
  responses.set("GET /api/research/folder-batches/synthetic-batch",{batch});
  const collectButton={disabled:false};
  const collectEvent={currentTarget:collectButton};
  const collect=listeners.get("#folder-collect:click")(collectEvent);
  collectEvent.currentTarget=null;
  await collect;
  assert.equal(collectButton.disabled,false);
  assert.match(element("#folder-message").textContent,/0.*PDF/);
  batch.files=Array.from({length:23},(_,i)=>({relative_path:`synthetic-file-${i+1}.pdf`,status:"registered",document_status:"queued",document_id:`doc-${i+1}`,extraction_progress:0}));
  batch.summary.total=23;
  responses.set("GET /api/research/extraction-control",{paused:false,queued:23,running:0});
  await listeners.get("#folder-refresh:click")();
  const fileCount=()=> (element("#folder-batch-detail").innerHTML.match(/data-folder-file>/g)||[]).length;
  assert.equal(fileCount(),10);
  assert.match(element("#folder-batch-detail").innerHTML,/1 \/ 3/);
  assert.doesNotMatch(element("#folder-batch-detail").innerHTML,/synthetic-file-11\.pdf/);
  await listeners.get("#folder-batch-detail:click")({target:{dataset:{folderPage:"2"}}});
  assert.equal(fileCount(),10);
  assert.match(element("#folder-batch-detail").innerHTML,/synthetic-file-11\.pdf/);
  await listeners.get("#folder-refresh:click")();
  assert.match(element("#folder-batch-detail").innerHTML,/2 \/ 3/);
  await listeners.get("#folder-batch-detail:click")({target:{dataset:{folderPage:"3"}}});
  assert.equal(fileCount(),3);
  assert.match(element("#folder-batch-detail").innerHTML,/synthetic-file-23\.pdf/);

  for (const [action,paused] of [["pause",true],["resume",false]]) {
    const state={paused,queued:23,running:0};
    responses.set("POST /api/research/extraction-control",state);
    responses.set("GET /api/research/extraction-control",state);
    const controlEvent={currentTarget:{disabled:false}};
    const control=listeners.get(`#extraction-${action}:click`)(controlEvent);
    controlEvent.currentTarget=null;
    await control;
    assert.equal(element("#extraction-pause").disabled,paused);
    assert.equal(element("#extraction-resume").disabled,!paused);
    const sent=requests.filter(x=>x.url==="/api/research/extraction-control"&&x.method==="POST").at(-1);
    assert.equal(JSON.parse(sent.body).action,action);
  }
  await new Promise(setImmediate);
  const savedSettings={enabled:true,model:"mock-local-model",cpu_only:true,model_digest:"mock-digest"};
  responses.set("POST /api/research/semantic/settings",{settings:savedSettings,configured:true});
  element("#semantic-model").value="mock-local-model";
  element("#semantic-settings-form.enabled").checked=true;
  element("#semantic-settings-form.cpu_only").checked=true;
  const settingsEvent={preventDefault(){},currentTarget:element("#semantic-settings-form"),submitter:{disabled:false}};
  const saving=listeners.get("#semantic-settings-form:submit")(settingsEvent);
  settingsEvent.currentTarget=null;
  await saving;
  assert.equal(settingsEvent.submitter.disabled,false);
  const semanticRun={id:"synthetic-semantic-run",status:"completed",paused:false,report_ready:true,config:savedSettings,files:[]};
  responses.set("POST /api/research/folder-batches/synthetic-batch/analyze",{run:semanticRun});
  responses.set("GET /api/research/folder-batches/synthetic-batch/analysis-runs",{items:[{id:semanticRun.id,status:"completed",created_at:"2026-10-30"}]});
  responses.set("GET /api/research/semantic-runs/"+semanticRun.id,{run:semanticRun});
  const semanticEvent={currentTarget:{disabled:false}};
  const starting=listeners.get("#semantic-start:click")(semanticEvent);
  semanticEvent.currentTarget=null;
  await starting;
  assert.equal(element("#semantic-message").textContent.includes("보고서"),true);
  assert.match(element("#semantic-run-detail").innerHTML,/synthetic-semantic-run\/report\.html/);
  assert.match(element("#semantic-run-detail").innerHTML,/report\.csv/);
  for (const [action,paused] of [["pause",true],["resume",false]]) {
    responses.set("POST /api/research/semantic/control",{paused});
    responses.set("GET /api/research/semantic/control",{paused});
    await listeners.get(`#semantic-${action}:click`)({currentTarget:{disabled:false}});
    assert.equal(element("#semantic-pause").disabled,paused);
  }
  process.stdout.write("Research UI: async forms, pagination, extraction control, semantic setup/run/report/control: OK\n");
})().catch(error => {
  process.stderr.write(`${error.stack || error}\n`);
  process.exitCode = 1;
});
