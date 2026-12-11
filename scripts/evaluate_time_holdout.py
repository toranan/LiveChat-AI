#!/usr/bin/env python3
"""Evaluate one or more binary moderation models on a frozen time holdout.

Thresholds are read from each run's validation-calibrated config and are never
tuned on the holdout. Policy-generated labels and human-gold labels must be
reported separately; this script records label sources to make that explicit.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    balanced_accuracy_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)

from chat_cut.ax_moderation import AXModerationClassifier, normalize_group_text


ROOT = Path(__file__).resolve().parent.parent


def parse_model(value: str) -> tuple[str, Path]:
    if "=" not in value:
        raise argparse.ArgumentTypeError("--model은 name=/path/to/run 형식이어야 합니다")
    name, path = value.split("=", 1)
    if not name.strip() or not path.strip():
        raise argparse.ArgumentTypeError("모델 이름과 실행 경로가 모두 필요합니다")
    return name.strip(), Path(path).expanduser().resolve()


def load_training_groups(dataset_dir: Path) -> set[str]:
    groups: set[str] = set()
    for split in ("train", "validation", "test"):
        path = dataset_dir / f"{split}.jsonl"
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    groups.add(str(json.loads(line)["group_key"]))
    return groups


def expected_calibration_error(labels: list[int], probabilities: list[float], bins: int = 15) -> float:
    total = len(labels)
    if total == 0:
        return 0.0
    error = 0.0
    for index in range(bins):
        lower = index / bins
        upper = (index + 1) / bins
        members = [
            row
            for row, probability in enumerate(probabilities)
            if lower <= probability < upper or (index == bins - 1 and probability == 1.0)
        ]
        if not members:
            continue
        confidence = sum(probabilities[row] for row in members) / len(members)
        frequency = sum(labels[row] for row in members) / len(members)
        error += (len(members) / total) * abs(confidence - frequency)
    return float(error)


def metrics(labels: list[int], probabilities: list[float], threshold: float) -> dict:
    predictions = [int(probability >= threshold) for probability in probabilities]
    tn, fp, fn, tp = confusion_matrix(labels, predictions, labels=[0, 1]).ravel().tolist()
    return {
        "n": len(labels),
        "allow_count": labels.count(0),
        "block_count": labels.count(1),
        "block_prevalence": sum(labels) / max(1, len(labels)),
        "threshold_from_validation": threshold,
        "accuracy": float(accuracy_score(labels, predictions)),
        "balanced_accuracy": float(balanced_accuracy_score(labels, predictions)),
        "macro_f1": float(f1_score(labels, predictions, average="macro", zero_division=0)),
        "block_precision": float(precision_score(labels, predictions, zero_division=0)),
        "block_recall": float(recall_score(labels, predictions, zero_division=0)),
        "block_f1": float(f1_score(labels, predictions, zero_division=0)),
        "false_positive_rate": fp / max(1, fp + tn),
        "average_precision": float(average_precision_score(labels, probabilities)),
        "roc_auc": float(roc_auc_score(labels, probabilities)),
        "brier_score": float(brier_score_loss(labels, probabilities)),
        "expected_calibration_error_15_bins": expected_calibration_error(labels, probabilities),
        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "moderation.db")
    parser.add_argument("--streamer-id", default="aflol")
    parser.add_argument("--start", default="2026-09-12T00:00:00+00:00")
    parser.add_argument("--snapshot-max-id", type=int, default=336_949)
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        default=ROOT / "data" / "kcelectra_direct_20260912" / "aflol",
    )
    parser.add_argument("--model", action="append", type=parse_model, required=True)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--device", choices=("auto", "cpu", "mps", "cuda"), default="cpu")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "reports" / "time_holdout_model_comparison_20260912.json",
    )
    parser.add_argument(
        "--predictions-output",
        type=Path,
        default=ROOT / "reports" / "time_holdout_predictions_20260912.jsonl",
    )
    args = parser.parse_args()

    connection = sqlite3.connect(args.db)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(
            """
            SELECT id, message, moderation_level, label_source, created_at
            FROM raw_chat_messages
            WHERE streamer_id = ? AND created_at >= ? AND id <= ?
              AND moderation_level IN ('allow', 'block')
            ORDER BY id
            """,
            (args.streamer_id, args.start, args.snapshot_max_id),
        ).fetchall()
    finally:
        connection.close()

    training_groups = load_training_groups(args.dataset_dir)
    examples = [
        {
            "raw_id": int(row["id"]),
            "text": str(row["message"]),
            "label": str(row["moderation_level"]),
            "label_id": int(row["moderation_level"] == "block"),
            "label_source": str(row["label_source"] or "unknown"),
            "created_at": str(row["created_at"]),
            "normalized_novel": normalize_group_text(str(row["message"])) not in training_groups,
            "predictions": {},
        }
        for row in rows
    ]
    labels = [int(row["label_id"]) for row in examples]
    novel_indices = [index for index, row in enumerate(examples) if row["normalized_novel"]]

    report = {
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "evaluation_design": {
            "streamer_id": args.streamer_id,
            "start": args.start,
            "snapshot_max_id": args.snapshot_max_id,
            "binary_rule": "exclude caution",
            "threshold_rule": "use each model's validation-selected threshold; never tune on holdout",
            "holdout_label_quality": "policy labels; not a fully human-adjudicated gold set",
            "normalized_novel_rule": "normalize_group_text(message) absent from all training dataset splits",
        },
        "rows": {
            "full": len(examples),
            "normalized_novel": len(novel_indices),
            "label_sources": dict(Counter(str(row["label_source"]) for row in examples)),
        },
        "models": {},
    }

    for model_name, run_dir in args.model:
        print(f"[holdout] loading {model_name}: {run_dir}", flush=True)
        classifier = AXModerationClassifier(run_dir, device=args.device)
        threshold = float(classifier.config["block_threshold"])
        probabilities: list[float] = []
        for start in range(0, len(examples), args.batch_size):
            batch = examples[start : start + args.batch_size]
            predictions = classifier.predict_batch([str(row["text"]) for row in batch])
            batch_probabilities = [float(row["block_probability"]) for row in predictions]
            probabilities.extend(batch_probabilities)
            for example, probability in zip(batch, batch_probabilities, strict=True):
                example["predictions"][model_name] = {
                    "block_probability": probability,
                    "predicted_label": "block" if probability >= threshold else "allow",
                    "threshold": threshold,
                }
            completed = min(start + args.batch_size, len(examples))
            if completed % (args.batch_size * 50) == 0 or completed == len(examples):
                print(f"[holdout] {model_name} {completed}/{len(examples)}", flush=True)

        novel_labels = [labels[index] for index in novel_indices]
        novel_probabilities = [probabilities[index] for index in novel_indices]
        report["models"][model_name] = {
            "run_dir": str(run_dir),
            "dataset_fingerprint": classifier.config.get("dataset_fingerprint"),
            "full": metrics(labels, probabilities, threshold),
            "normalized_novel": metrics(novel_labels, novel_probabilities, threshold),
        }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    with args.predictions_output.open("w", encoding="utf-8") as handle:
        for row in examples:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    print(f"[holdout] report={args.output}", flush=True)
    print(f"[holdout] predictions={args.predictions_output}", flush=True)


if __name__ == "__main__":
    main()
