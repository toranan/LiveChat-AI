import { access, readFile, stat } from "node:fs/promises";
import { constants } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const dist = join(root, "dist");
const required = [
  "manifest.json",
  "background.js",
  "content.js",
  "content.css",
  "popup.html",
  "popup.js",
  "preview.html",
  "preview.css",
  "preview.js",
  "demo.html",
  "demo.css",
  "demo.js",
  "eval.html",
  "eval.css",
  "eval.js",
  "inference-worker.js",
  "runtime.html",
  "runtime.js",
  "model/config.json",
  "model/tokenizer.json",
  "model/model_metadata.json",
  "model/onnx/model_fp16.onnx",
  "wasm/ort-wasm-simd-threaded.wasm",
  "wasm/ort-wasm-simd-threaded.jsep.wasm",
];

for (const file of required) await access(join(dist, file), constants.R_OK);
const manifest = JSON.parse(await readFile(join(dist, "manifest.json"), "utf8"));
if (manifest.manifest_version !== 3) throw new Error("Manifest V3가 아닙니다.");
const model = await stat(join(dist, "model/onnx/model_fp16.onnx"));
if (model.size < 200 * 1024 * 1024) throw new Error("FP16 모델 파일이 비정상적으로 작습니다.");
console.log(
  JSON.stringify(
    {
      manifestVersion: manifest.manifest_version,
      extensionVersion: manifest.version,
      modelMiB: Number((model.size / 1024 / 1024).toFixed(2)),
      requiredFiles: required.length,
    },
    null,
    2,
  ),
);
