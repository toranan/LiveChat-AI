#!/usr/bin/env python3
"""Run the selected CleanChat model on the frozen group-split test set.

The output intentionally excludes user IDs so it can be embedded in a public
portfolio evaluation replay without exposing account identifiers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

from sklearn.metrics import confusion_matrix, f1_score, precision_score, recall_score

from chat_cut.ax_moderation import AXModerationClassifier


ROOT = Path(__file__).resolve().parent.parent


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--run-dir",
        type=Path,
        default=ROOT / "models/kcelectra_current_only_20260831/aflol/20260912T112334Z",
    )
    parser.add_argument(
        "--test-data",
        type=Path,
        default=ROOT / "data/kcelectra_direct_20260912/aflol/test.jsonl",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "reports/kcelectra_test_predictions_20260913.json",
    )
    parser.add_argument("--device", choices=("auto", "cpu", "mps", "cuda"), default="mps")
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--limit", type=int, default=None)
    return parser.parse_args()


def read_rows(path: Path, limit: int | None) -> list[dict]:
    rows: list[dict] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
                if limit is not None and len(rows) >= limit:
                    break
    return rows


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    args = parse_args()
    rows = read_rows(args.test_data, args.limit)
    classifier = AXModerationClassifier(args.run_dir, device=args.device)
    threshold = float(classifier.config["block_threshold"])
    compact_rows: list[dict] = []

    started = time.perf_counter()
    for start in range(0, len(rows), args.batch_size):
        batch = rows[start : start + args.batch_size]
        predictions = classifier.predict_batch([str(row["text"]) for row in batch])
        for source, prediction in zip(batch, predictions, strict=True):
            probability = float(prediction["block_probability"])
            gold = int(source["label"] == "block")
            predicted = int(probability >= threshold)
            compact_rows.append(
                {
                    "raw_id": int(source["raw_id"]),
                    "text": str(source["message"]),
                    "gold": gold,
                    "predicted": predicted,
                    "block_probability": round(probability, 6),
                }
            )
        completed = min(start + args.batch_size, len(rows))
        if completed % (args.batch_size * 10) == 0 or completed == len(rows):
            elapsed = time.perf_counter() - started
            print(
                f"[test] {completed}/{len(rows)} "
                f"({completed / max(elapsed, 1e-9):.1f} examples/s)",
                flush=True,
            )
    inference_seconds = time.perf_counter() - started

    labels = [row["gold"] for row in compact_rows]
    predictions = [row["predicted"] for row in compact_rows]
    tn, fp, fn, tp = confusion_matrix(labels, predictions, labels=[0, 1]).ravel().tolist()
    payload = {
        "metadata": {
            "model_run": args.run_dir.name,
            "model_name": classifier.config["model_name"],
            "dataset": str(args.test_data.relative_to(ROOT)),
            "dataset_sha256": sha256(args.test_data),
            "dataset_fingerprint": classifier.config.get("dataset_fingerprint"),
            "split": "group-separated test",
            "threshold": threshold,
            "device": classifier.device,
            "batch_size": args.batch_size,
            "inference_seconds": round(inference_seconds, 3),
            "messages_per_second": round(len(rows) / max(inference_seconds, 1e-9), 2),
        },
        "summary": {
            "n": len(labels),
            "allow": labels.count(0),
            "block": labels.count(1),
            "macro_f1": round(float(f1_score(labels, predictions, average="macro")), 6),
            "block_precision": round(float(precision_score(labels, predictions)), 6),
            "block_recall": round(float(recall_score(labels, predictions)), 6),
            "block_f1": round(float(f1_score(labels, predictions)), 6),
            "false_positive_rate": round(fp / max(1, fp + tn), 6),
            "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
        },
        "rows": compact_rows,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(payload["summary"], ensure_ascii=False, indent=2), flush=True)
    print(f"[test] artifact={args.output}", flush=True)


if __name__ == "__main__":
    main()
