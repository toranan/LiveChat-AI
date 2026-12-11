import { cp, mkdir, readdir, rm } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const dist = join(root, "dist");

await rm(dist, { recursive: true, force: true });
await mkdir(dist, { recursive: true });

await Promise.all([
  build({
    entryPoints: [join(root, "src/background.js")],
    outfile: join(dist, "background.js"),
    bundle: true,
    format: "iife",
    platform: "browser",
    target: "chrome121",
    minify: true,
  }),
  build({
    entryPoints: [join(root, "src/content.js")],
    outfile: join(dist, "content.js"),
    bundle: true,
    format: "iife",
    platform: "browser",
    target: "chrome121",
    minify: true,
  }),
  build({
    entryPoints: [join(root, "src/popup.js")],
    outfile: join(dist, "popup.js"),
    bundle: true,
    format: "iife",
    platform: "browser",
    target: "chrome121",
    minify: true,
  }),
  build({
    entryPoints: [join(root, "src/preview.js")],
    outfile: join(dist, "preview.js"),
    bundle: true,
    format: "iife",
    platform: "browser",
    target: "chrome121",
    minify: true,
  }),
  build({
    entryPoints: [join(root, "src/demo.js")],
    outfile: join(dist, "demo.js"),
    bundle: true,
    format: "iife",
    platform: "browser",
    target: "chrome121",
    minify: true,
  }),
  build({
    entryPoints: [join(root, "src/eval.js")],
    outfile: join(dist, "eval.js"),
    bundle: true,
    format: "iife",
    platform: "browser",
    target: "chrome121",
    minify: true,
  }),
  build({
    entryPoints: [join(root, "src/inference-worker.js")],
    outfile: join(dist, "inference-worker.js"),
    bundle: true,
    format: "esm",
    platform: "browser",
    target: "chrome121",
    conditions: ["default", "browser"],
    minify: true,
    define: { "process.env.NODE_ENV": '"production"' },
  }),
]);

await cp(join(root, "static"), dist, { recursive: true });

const modelSource = join(root, "public/model");
await cp(modelSource, join(dist, "model"), {
  recursive: true,
  filter: (source) => !source.endsWith("model_q8.onnx"),
});

const wasmSource = join(root, "node_modules/onnxruntime-web/dist");
const wasmTarget = join(dist, "wasm");
await mkdir(wasmTarget, { recursive: true });
for (const name of await readdir(wasmSource)) {
  if (/^ort-wasm-simd-threaded(?:\.jsep)?\.(?:wasm|mjs)$/.test(name)) {
    await cp(join(wasmSource, name), join(wasmTarget, name));
  }
}

console.log(`Built unpacked extension: ${dist}`);
