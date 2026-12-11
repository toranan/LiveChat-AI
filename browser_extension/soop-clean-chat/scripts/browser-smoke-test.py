#!/usr/bin/env python3
"""Run the packaged inference worker in Chrome against known sample messages."""

from __future__ import annotations

import functools
import http.server
import os
import subprocess
import tempfile
import threading
import urllib.parse
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
DEFAULT_CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
RESULT_EVENT = threading.Event()
RESULT: dict[str, str] = {}
TEST_HTML = """<!doctype html>
<html><body data-result="loading"><pre id="result">loading</pre>
<script type="module">
const output = document.getElementById('result');
const worker = new Worker('./inference-worker.js', { type: 'module' });
const expected = new Map([[1, false], [2, true], [3, true], [4, false]]);
const finish = (state, detail) => {
  document.body.dataset.result = state;
  const text = typeof detail === 'string' ? detail : JSON.stringify(detail);
  output.textContent = text;
  fetch(`/test-result?state=${state}&detail=${encodeURIComponent(text)}`)
    .finally(() => worker.terminate());
};
worker.addEventListener('error', (event) => finish('fail', event.message));
worker.addEventListener('message', (event) => {
  const message = event.data;
  if (message.type === 'error' || message.type === 'request-error') {
    finish('fail', message.error);
  } else if (message.type === 'ready') {
    worker.postMessage({
      type: 'classify', requestId: 1,
      items: [
        { id: 1, text: '오늘 경기 재밌다' },
        { id: 2, text: '벤치나 가라' },
        { id: 3, text: '윤어게인' },
        { id: 4, text: 'ㅋㅋㅋㅋㅋㅋ' },
      ],
    });
  } else if (message.type === 'result') {
    const actual = message.results.map((row) => [row.id, row.blockProbability >= 0.90]);
    const pass = actual.every(([id, blocked]) => expected.get(id) === blocked);
    finish(pass ? 'pass' : 'fail', { backend: message.backend, results: message.results });
  }
});
worker.postMessage({ type: 'initialize' });
setTimeout(() => finish('fail', 'timeout'), 180000);
</script></body></html>""".encode("utf-8")


class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/runtime-test.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(TEST_HTML)))
            self.end_headers()
            self.wfile.write(TEST_HTML)
            return
        if self.path.startswith("/test-result?"):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            RESULT["state"] = query.get("state", ["fail"])[0]
            RESULT["detail"] = query.get("detail", [""])[0]
            RESULT_EVENT.set()
            self.send_response(204)
            self.end_headers()
            return
        super().do_GET()

    def log_message(self, format: str, *args: object) -> None:
        return


def main() -> None:
    chrome = Path(os.environ.get("CLEAN_CHAT_CHROME_BIN", DEFAULT_CHROME))
    if not chrome.exists():
        raise SystemExit(f"Chrome not found: {chrome}")
    if not (DIST / "inference-worker.js").exists():
        raise SystemExit("Run npm run build first")

    factory = functools.partial(Handler, directory=DIST)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), factory)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    RESULT.clear()
    RESULT_EVENT.clear()

    try:
        with tempfile.TemporaryDirectory(prefix="clean-chat-chrome-") as profile:
            command = [
                str(chrome),
                "--headless=new",
                "--disable-gpu",
                "--no-first-run",
                f"--user-data-dir={profile}",
                f"http://127.0.0.1:{port}/runtime-test.html",
            ]
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            finished = RESULT_EVENT.wait(timeout=190)
            process.terminate()
            try:
                stdout, stderr = process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate(timeout=10)
    finally:
        server.shutdown()
        server.server_close()

    if not finished or RESULT.get("state") != "pass":
        raise SystemExit(
            "Browser inference smoke test failed\n"
            f"result: {RESULT}\n"
            f"stdout: {stdout[-2000:]}\n"
            f"stderr: {stderr[-2000:]}"
        )
    print("Browser inference smoke test passed")
    print(RESULT["detail"])


if __name__ == "__main__":
    main()
