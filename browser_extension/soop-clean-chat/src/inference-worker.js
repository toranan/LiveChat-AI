import {
  AutoModelForSequenceClassification,
  AutoTokenizer,
  env,
} from "@huggingface/transformers";

const EXTENSION_ROOT = new URL("./", self.location.href).href;
const MODEL_ID = "model";
const MODEL_OPTIONS = {
  dtype: "fp16",
  local_files_only: true,
  subfolder: "onnx",
};

env.allowLocalModels = true;
env.allowRemoteModels = false;
env.localModelPath = EXTENSION_ROOT;
env.useBrowserCache = false;
env.backends.onnx.wasm.wasmPaths = `${EXTENSION_ROOT}wasm/`;
env.backends.onnx.wasm.numThreads = 1;
env.backends.onnx.wasm.proxy = false;

let tokenizer;
let model;
let backend = "loading";
let initialization;
let work = Promise.resolve();
let lastProgressAt = 0;

function serializeError(error) {
  return error instanceof Error ? `${error.name}: ${error.message}` : String(error);
}

async function chooseBackend() {
  if (!navigator.gpu) return "wasm";
  try {
    const adapter = await navigator.gpu.requestAdapter({ powerPreference: "high-performance" });
    return adapter ? "webgpu" : "wasm";
  } catch {
    return "wasm";
  }
}

function reportProgress(progress) {
  const now = performance.now();
  if (now - lastProgressAt < 150 && progress?.status === "progress") return;
  lastProgressAt = now;
  self.postMessage({
    type: "progress",
    file: progress?.file ?? "model",
    progress: Number.isFinite(progress?.progress) ? progress.progress : null,
  });
}

async function loadWithBackend(device) {
  tokenizer = await AutoTokenizer.from_pretrained(MODEL_ID, {
    local_files_only: true,
  });
  model = await AutoModelForSequenceClassification.from_pretrained(MODEL_ID, {
    ...MODEL_OPTIONS,
    device,
    progress_callback: reportProgress,
  });

  const warmupInputs = await tokenizer(["클린채팅 준비"], {
    padding: true,
    truncation: true,
    max_length: 96,
  });
  await model(warmupInputs);
  backend = device;
}

async function initialize() {
  if (initialization) return initialization;
  initialization = (async () => {
    const preferred = await chooseBackend();
    try {
      await loadWithBackend(preferred);
    } catch (error) {
      if (preferred !== "webgpu") throw error;
      self.postMessage({
        type: "fallback",
        reason: serializeError(error),
      });
      model = null;
      tokenizer = null;
      await loadWithBackend("wasm");
    }
    self.postMessage({ type: "ready", backend });
  })().catch((error) => {
    self.postMessage({ type: "error", error: serializeError(error) });
    throw error;
  });
  return initialization;
}

async function classify(requestId, items) {
  await initialize();
  const validItems = items.filter((item) => typeof item.text === "string");
  if (!validItems.length) {
    self.postMessage({ type: "result", requestId, results: [] });
    return;
  }

  const started = performance.now();
  const inputs = await tokenizer(
    validItems.map((item) => item.text),
    { padding: true, truncation: true, max_length: 96 },
  );
  const output = await model(inputs);
  const logits = output.logits.data;
  const results = validItems.map((item, index) => {
    const allowLogit = Number(logits[index * 2]);
    const blockLogit = Number(logits[index * 2 + 1]);
    const blockProbability = 1 / (1 + Math.exp(allowLogit - blockLogit));
    return { id: item.id, blockProbability };
  });

  self.postMessage({
    type: "result",
    requestId,
    results,
    elapsedMs: performance.now() - started,
    backend,
  });
}

self.addEventListener("message", (event) => {
  const message = event.data;
  if (message?.type === "initialize") {
    void initialize();
    return;
  }
  if (message?.type !== "classify" || !Array.isArray(message.items)) return;
  work = work
    .then(() => classify(message.requestId, message.items))
    .catch((error) => {
      self.postMessage({
        type: "request-error",
        requestId: message.requestId,
        error: serializeError(error),
      });
    });
});
