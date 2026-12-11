const $ = (selector) => document.querySelector(selector);
const elements = {
  start: $("[data-start]"),
  status: $(".run-status"),
  statusText: $("[data-status-text]"),
  modelRun: $("[data-model-run]"),
  threshold: $("[data-threshold]"),
  batchSize: $("[data-batch-size]"),
  device: $("[data-device]"),
  fingerprint: $("[data-fingerprint]"),
  datasetPath: $("[data-dataset-path]"),
  phase: $("[data-phase]"),
  processed: $("[data-processed]"),
  total: $("[data-total]"),
  elapsed: $("[data-elapsed]"),
  throughput: $("[data-throughput]"),
  progress: $("[data-progress]"),
  progressHead: $("[data-progress-head]"),
  macroF1: $("[data-macro-f1]"),
  precision: $("[data-precision]"),
  recall: $("[data-recall]"),
  fpr: $("[data-fpr]"),
  tn: $("[data-tn]"), fp: $("[data-fp]"), fn: $("[data-fn]"), tp: $("[data-tp]"),
  decisionList: $("[data-decision-list]"),
  filteredList: $("[data-filtered-list]"),
  hiddenCount: $("[data-hidden-count]"),
  terminal: $("[data-terminal]"),
  complete: $("[data-complete]"),
};

let running = false;
let visibleRows = [];
let filteredRows = [];

function formatNumber(value) { return Number(value).toLocaleString("ko-KR"); }
function formatPercent(value) { return value == null ? "—" : `${(value * 100).toFixed(2)}%`; }
function formatElapsed(seconds) {
  const minutes = Math.floor(seconds / 60);
  return `${String(minutes).padStart(2, "0")}:${(seconds % 60).toFixed(1).padStart(4, "0")}`;
}
function resultCode(row) {
  if (row.gold === 1 && row.predicted === 1) return ["TP", "정확히 숨김", "tp"];
  if (row.gold === 0 && row.predicted === 1) return ["FP", "정상 오탐", "fp"];
  if (row.gold === 1 && row.predicted === 0) return ["FN", "제재 누락", "fn"];
  return ["TN", "정상 표시", "tn"];
}
function makeDecisionRow(row) {
  const [, description, code] = resultCode(row);
  const article = document.createElement("article");
  article.className = "decision-row";
  article.innerHTML = `
    <span></span><strong class="decision-text"></strong>
    <span class="label-pill ${row.gold ? "block" : "allow"}">${row.gold ? "제재" : "허용"}</span>
    <span class="probability"><b></b><i></i></span>
    <span class="label-pill ${row.predicted ? "block" : "allow"}">${row.predicted ? "숨김" : "표시"}</span>
    <span class="result-code ${code}">${description}</span>`;
  article.children[0].textContent = `#${formatNumber(row.index)}`;
  article.querySelector(".decision-text").textContent = row.text;
  article.querySelector(".probability b").textContent = row.block_probability.toFixed(3);
  article.querySelector(".probability i").style.setProperty("--prob", `${row.block_probability * 100}%`);
  article.querySelector(".probability i").style.setProperty("--bar", row.predicted ? "#ee7180" : "#4f93ea");
  return article;
}
function renderDecisions() {
  elements.decisionList.replaceChildren(...visibleRows.slice(-8).map(makeDecisionRow));
}
function renderFiltered() {
  elements.filteredList.replaceChildren();
  filteredRows.slice(-7).reverse().forEach((row) => {
    const item = document.createElement("article");
    item.className = "filtered-row";
    item.innerHTML = "<p><strong></strong><small></small></p><span></span>";
    item.querySelector("strong").textContent = row.text;
    item.querySelector("small").textContent = `정답 ${row.gold ? "제재" : "허용"} · ${row.gold ? "TP" : "FP"}`;
    item.querySelector("span").textContent = `${(row.block_probability * 100).toFixed(1)}%`;
    elements.filteredList.append(item);
  });
}
function updateMetrics(event) {
  const { metrics, confusion_matrix: matrix } = event;
  elements.macroF1.textContent = formatPercent(metrics.macro_f1);
  elements.precision.textContent = formatPercent(metrics.block_precision);
  elements.recall.textContent = formatPercent(metrics.block_recall);
  elements.fpr.textContent = formatPercent(metrics.false_positive_rate);
  elements.tn.textContent = formatNumber(matrix.tn);
  elements.fp.textContent = formatNumber(matrix.fp);
  elements.fn.textContent = formatNumber(matrix.fn);
  elements.tp.textContent = formatNumber(matrix.tp);
}
function handleMeta(event) {
  elements.modelRun.textContent = event.model_run;
  elements.threshold.textContent = Number(event.threshold).toFixed(2);
  elements.batchSize.textContent = event.batch_size;
  elements.device.textContent = String(event.device).toUpperCase();
  elements.fingerprint.textContent = `${event.dataset_fingerprint.slice(0, 12)}…`;
  elements.datasetPath.textContent = event.dataset;
  elements.total.textContent = formatNumber(event.total);
  elements.phase.textContent = "모델 체크포인트 로딩";
  elements.status.dataset.runStatus = "loading";
  elements.statusText.textContent = "LOADING MODEL";
  elements.terminal.innerHTML = `<i>$</i> verified dataset sha256 ${event.dataset_sha256.slice(0, 20)}…`;
}
function chooseDisplayRows(rows) {
  const priority = rows.filter((row) => row.predicted || row.gold);
  const selected = priority.slice(0, 3);
  if (selected.length < 2) selected.push(...rows.filter((row) => !selected.includes(row)).slice(0, 2 - selected.length));
  return selected;
}
function handleBatch(event) {
  document.body.dataset.evaluationRunning = "true";
  elements.status.dataset.runStatus = "running";
  elements.statusText.textContent = "INFERENCE RUNNING";
  elements.phase.textContent = `Batch ${formatNumber(event.batch_index)} · 실제 PyTorch 추론`;
  elements.processed.textContent = formatNumber(event.completed);
  elements.elapsed.textContent = formatElapsed(event.elapsed_seconds);
  elements.throughput.textContent = event.messages_per_second.toFixed(1);
  const progress = Math.min(100, (event.completed / event.total) * 100);
  elements.progress.style.width = `${progress}%`;
  elements.progressHead.style.left = `${progress}%`;
  const indexed = event.rows.map((row, offset) => ({ ...row, index: event.start_index + offset + 1 }));
  visibleRows.push(...chooseDisplayRows(indexed));
  visibleRows = visibleRows.slice(-8);
  filteredRows.push(...indexed.filter((row) => row.predicted));
  filteredRows = filteredRows.slice(-12);
  elements.hiddenCount.textContent = formatNumber(event.confusion_matrix.tp + event.confusion_matrix.fp);
  renderDecisions();
  renderFiltered();
  updateMetrics(event);
  const notable = indexed.find((row) => row.predicted || row.gold) ?? indexed[0];
  elements.terminal.innerHTML = `<i>$</i> batch ${event.batch_index}/${event.batch_total} · p(block)=${notable.block_probability.toFixed(6)} · ${notable.predicted ? "HIDE" : "SHOW"} · ${notable.text}`;
}
function handleComplete(event) {
  running = false;
  document.body.dataset.evaluationRunning = "false";
  elements.status.dataset.runStatus = "complete";
  elements.statusText.textContent = "TEST COMPLETE";
  elements.phase.textContent = "고정 테스트셋 검증 완료";
  elements.processed.textContent = formatNumber(event.total);
  elements.progress.style.width = "100%";
  elements.progressHead.style.left = "100%";
  elements.elapsed.textContent = formatElapsed(event.inference_seconds);
  elements.throughput.textContent = event.messages_per_second.toFixed(1);
  updateMetrics(event);
  elements.terminal.innerHTML = `<i>$</i> complete · TN=${event.confusion_matrix.tn} FP=${event.confusion_matrix.fp} FN=${event.confusion_matrix.fn} TP=${event.confusion_matrix.tp} · block_f1=${event.metrics.block_f1.toFixed(6)}`;
  elements.start.innerHTML = "✓ 평가 완료";
  elements.complete.setAttribute("aria-hidden", "false");
  document.body.dataset.evalComplete = "true";
}
function handleError(message) {
  running = false;
  document.body.dataset.evaluationRunning = "false";
  elements.status.dataset.runStatus = "idle";
  elements.statusText.textContent = "ERROR";
  elements.phase.textContent = "평가 실행 실패";
  elements.terminal.innerHTML = `<i>$</i> error · ${message}`;
  elements.start.disabled = false;
}
function handleEvent(event) {
  if (event.type === "meta") handleMeta(event);
  else if (event.type === "batch") handleBatch(event);
  else if (event.type === "complete") handleComplete(event);
  else if (event.type === "error") handleError(event.message);
}
async function runEvaluation() {
  if (running) return;
  running = true;
  visibleRows = [];
  filteredRows = [];
  elements.start.disabled = true;
  elements.start.innerHTML = "<span>◌</span> 모델 로딩 중";
  elements.complete.setAttribute("aria-hidden", "true");
  document.body.dataset.evalComplete = "false";
  try {
    const response = await fetch("/api/evaluate", { cache: "no-store" });
    if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value ?? new Uint8Array(), { stream: !done });
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";
      lines.filter(Boolean).forEach((line) => handleEvent(JSON.parse(line)));
      if (done) break;
    }
  } catch (error) {
    handleError(error instanceof Error ? error.message : String(error));
  }
}
elements.start.addEventListener("click", runEvaluation);
if (new URLSearchParams(location.search).get("autostart") === "1") setTimeout(runEvaluation, 900);
