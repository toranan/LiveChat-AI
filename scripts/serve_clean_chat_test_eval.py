#!/usr/bin/env python3
"""Serve the CleanChat dashboard and stream a real held-out model evaluation."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from chat_cut.ax_moderation import AXModerationClassifier


ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "browser_extension/soop-clean-chat/dist"
DEFAULT_RUN = ROOT / "models/kcelectra_current_only_20260831/aflol/20260912T112334Z"
DEFAULT_TEST = ROOT / "data/kcelectra_direct_20260912/aflol/test.jsonl"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def metrics(tn: int, fp: int, fn: int, tp: int) -> dict:
    block_precision = tp / max(1, tp + fp)
    block_recall = tp / max(1, tp + fn)
    block_f1 = 2 * tp / max(1, 2 * tp + fp + fn)
    allow_f1 = 2 * tn / max(1, 2 * tn + fp + fn)
    return {
        "macro_f1": (allow_f1 + block_f1) / 2,
        "block_precision": block_precision,
        "block_recall": block_recall,
        "block_f1": block_f1,
        "false_positive_rate": fp / max(1, fp + tn),
    }


def load_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


class EvaluationServer(ThreadingHTTPServer):
    def __init__(self, address, handler, *, run_dir: Path, test_data: Path, batch_size: int):
        super().__init__(address, handler)
        self.run_dir = run_dir
        self.test_data = test_data
        self.batch_size = batch_size
        self.evaluation_lock = threading.Lock()


class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST), **kwargs)

    @property
    def evaluation_server(self) -> EvaluationServer:
        return self.server  # type: ignore[return-value]

    def log_message(self, format: str, *args) -> None:
        print(f"[eval-web] {format % args}", flush=True)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            payload = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if self.path.startswith("/api/evaluate"):
            self.stream_evaluation()
            return
        super().do_GET()

    def write_event(self, payload: dict) -> None:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        self.wfile.write(line)
        self.wfile.flush()

    def stream_evaluation(self) -> None:
        server = self.evaluation_server
        if not server.evaluation_lock.acquire(blocking=False):
            self.send_error(409, "An evaluation is already running")
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            rows = load_rows(server.test_data)
            config = json.loads((server.run_dir / "moderation_config.json").read_text(encoding="utf-8"))
            threshold = float(config["block_threshold"])
            self.write_event(
                {
                    "type": "meta",
                    "model_run": server.run_dir.name,
                    "model_name": config["model_name"],
                    "dataset": str(server.test_data.relative_to(ROOT)),
                    "dataset_sha256": sha256(server.test_data),
                    "dataset_fingerprint": config["dataset_fingerprint"],
                    "total": len(rows),
                    "allow": sum(row["label"] == "allow" for row in rows),
                    "block": sum(row["label"] == "block" for row in rows),
                    "threshold": threshold,
                    "batch_size": server.batch_size,
                    "device": "cpu",
                }
            )
            classifier = AXModerationClassifier(server.run_dir, device="cpu")
            tn = fp = fn = tp = 0
            started = time.perf_counter()
            batch_total = math.ceil(len(rows) / server.batch_size)
            for batch_index, start in enumerate(range(0, len(rows), server.batch_size), start=1):
                batch = rows[start : start + server.batch_size]
                predictions = classifier.predict_batch([str(row["text"]) for row in batch])
                public_rows: list[dict] = []
                for source, prediction in zip(batch, predictions, strict=True):
                    probability = float(prediction["block_probability"])
                    gold = int(source["label"] == "block")
                    predicted = int(probability >= threshold)
                    if gold == 0 and predicted == 0: tn += 1
                    elif gold == 0 and predicted == 1: fp += 1
                    elif gold == 1 and predicted == 0: fn += 1
                    else: tp += 1
                    public_rows.append(
                        {
                            "text": str(source["message"]),
                            "gold": gold,
                            "predicted": predicted,
                            "block_probability": round(probability, 6),
                        }
                    )
                elapsed = time.perf_counter() - started
                completed = min(start + server.batch_size, len(rows))
                self.write_event(
                    {
                        "type": "batch",
                        "batch_index": batch_index,
                        "batch_total": batch_total,
                        "start_index": start,
                        "completed": completed,
                        "total": len(rows),
                        "elapsed_seconds": elapsed,
                        "messages_per_second": completed / max(elapsed, 1e-9),
                        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
                        "metrics": metrics(tn, fp, fn, tp),
                        "rows": public_rows,
                    }
                )
                if batch_index % 10 == 0 or completed == len(rows):
                    print(f"[eval-web] batch {batch_index}/{batch_total} · {completed}/{len(rows)}", flush=True)
            elapsed = time.perf_counter() - started
            self.write_event(
                {
                    "type": "complete",
                    "total": len(rows),
                    "inference_seconds": elapsed,
                    "messages_per_second": len(rows) / max(elapsed, 1e-9),
                    "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
                    "metrics": metrics(tn, fp, fn, tp),
                }
            )
        except (BrokenPipeError, ConnectionResetError):
            print("[eval-web] client disconnected", flush=True)
        except Exception as error:
            try:
                self.write_event({"type": "error", "message": str(error)})
            except (BrokenPipeError, ConnectionResetError):
                pass
            raise
        finally:
            server.evaluation_lock.release()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8776)
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_RUN)
    parser.add_argument("--test-data", type=Path, default=DEFAULT_TEST)
    parser.add_argument("--batch-size", type=int, default=64)
    args = parser.parse_args()
    if not (DIST / "eval.html").exists():
        raise SystemExit("Run the browser extension build first.")
    server = EvaluationServer(
        (args.host, args.port),
        Handler,
        run_dir=args.run_dir.resolve(),
        test_data=args.test_data.resolve(),
        batch_size=args.batch_size,
    )
    print(f"[eval-web] http://{args.host}:{args.port}/eval.html", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
