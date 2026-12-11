import { mkdir, readFile, rm } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { spawn } from "node:child_process";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const manifest = JSON.parse(await readFile(join(root, "dist/manifest.json"), "utf8"));
const release = join(root, "release");
const archive = join(release, `soop-clean-chat-v${manifest.version}.zip`);

await mkdir(release, { recursive: true });
await rm(archive, { force: true });

await new Promise((resolve, reject) => {
  const child = spawn("zip", ["-qr", archive, "."], {
    cwd: join(root, "dist"),
    stdio: "inherit",
  });
  child.once("error", reject);
  child.once("exit", (code) => {
    if (code === 0) resolve();
    else reject(new Error(`zip exited with code ${code}`));
  });
});

console.log(`Packaged Chrome Web Store ZIP: ${archive}`);
