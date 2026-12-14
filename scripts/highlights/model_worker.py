"""Keeps the speech models loaded between pipeline steps, on 127.0.0.1 only.

short_pipeline.py starts one worker per environment when it first needs it:
  .venv-cohere  port 8811  cohere_words.py (Cohere Transcribe 2: transcription and alignment)
  .venv-qwen    port 8812  align_chunks.py, asr_chunks.py (FuseAlign, Scicom, Whisper)
A job runs the script's main() in this process, so models stay loaded (model_cache.py). Jobs run one at a time.
The worker exits after IDLE_EXIT seconds without a job, which frees the GPU memory.

usage: python model_worker.py PORT
  POST /run   {"script": "cohere_words", "argv": [...]}  -> {"ok": bool, "out": "printed text"}
  POST /warm  {"script": "align_chunks", "backend": "fusealign"}  -> loads that model in the background
"""
import contextlib
import importlib
import io
import json
import os
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
SCRIPTS = {"cohere_words", "align_chunks", "asr_chunks"}
IDLE_EXIT = 600

_job = threading.Lock()
_last = time.time()


def _call(script: str, argv: list) -> str:
    mod = importlib.import_module(script)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        mod.main(argv) if script == "cohere_words" else mod.main(*argv)
    return buf.getvalue()


def _warm(script: str, backend: str) -> None:
    """Load a model ahead of its job by running it once on a second of silence."""
    import numpy as np
    silence = np.zeros(16000, dtype=np.float32)
    with _job:
        try:
            if script == "cohere_words":
                importlib.import_module("cohere_words").load()
            elif script == "align_chunks":
                importlib.import_module("align_compare").BACKENDS[backend]([(silence, "아")])
            elif script == "asr_chunks":
                importlib.import_module("asr_compare").BACKENDS[backend]([silence])
        except Exception:
            traceback.print_exc()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _send(self, code: int, obj) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(200, {"ok": True, "pid": os.getpid()})

    def do_POST(self):
        global _last
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        script = req.get("script")
        if script not in SCRIPTS:
            return self._send(400, {"ok": False, "out": f"unknown script {script!r}"})
        if self.path == "/warm":
            threading.Thread(target=_warm, args=(script, req.get("backend")), daemon=True).start()
            return self._send(200, {"ok": True})
        with _job:
            _last = time.time()
            try:
                out = _call(script, [str(a) for a in req.get("argv", [])])
                res = {"ok": True, "out": out}
            except BaseException:  # SystemExit from a script is a failed job, not a reason to stop the worker
                res = {"ok": False, "out": traceback.format_exc()}
            _last = time.time()
        self._send(200, res)


def _idle_watch(server) -> None:
    while True:
        time.sleep(15)
        if time.time() - _last > IDLE_EXIT and not _job.locked():
            server.shutdown()
            return


def main(port: str) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", int(port)), Handler)
    threading.Thread(target=_idle_watch, args=(server,), daemon=True).start()
    print(f"model worker {os.getpid()} on 127.0.0.1:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main(sys.argv[1])
