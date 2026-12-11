#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from chat_cut.ax_moderation import AXModerationClassifier


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark clean-chat moderation against newly collected DB rows.")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    parser.add_argument("--streamer-id", default="aflol")
    parser.add_argument("--duration", type=float, default=180.0)
    parser.add_argument("--poll-ms", type=int, default=100)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--device", choices=["auto", "cpu", "mps", "cuda"], default="auto")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("reports/kcelectra_live_clean_chat_benchmark_20260828.json"),
    )
    return parser.parse_args()


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return ordered[index]


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def newest_id(conn: sqlite3.Connection, streamer_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(id), 0) AS id FROM raw_chat_messages WHERE streamer_id = ?",
        (streamer_id,),
    ).fetchone()
    return int(row["id"])


def fetch_rows(
    conn: sqlite3.Connection,
    streamer_id: str,
    after_id: int,
    through_id: int | None = None,
) -> list[sqlite3.Row]:
    if through_id is None:
        return conn.execute(
            """
            SELECT id, user_id, message, created_at
            FROM raw_chat_messages
            WHERE streamer_id = ? AND id > ?
            ORDER BY id ASC
            """,
            (streamer_id, after_id),
        ).fetchall()
    return conn.execute(
        """
        SELECT id, user_id, message, created_at
        FROM raw_chat_messages
        WHERE streamer_id = ? AND id > ? AND id <= ?
        ORDER BY id ASC
        """,
        (streamer_id, after_id, through_id),
    ).fetchall()


def created_epoch(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def main() -> None:
    args = parse_args()
    model_load_started = time.perf_counter()
    classifier = AXModerationClassifier(args.run_dir, device=args.device)
    model_load_seconds = time.perf_counter() - model_load_started

    conn = connect(args.db)
    start_id = newest_id(conn, args.streamer_id)
    last_seen_id = start_id
    started_wall = time.time()
    started_perf = time.perf_counter()
    stop_perf = started_perf + max(1.0, args.duration)
    next_progress = started_perf + 15.0

    processed = 0
    hidden: list[dict] = []
    batch_inference_ms: list[float] = []
    message_latency_ms: list[float] = []
    queue_delay_ms: list[float] = []
    batch_sizes: list[int] = []
    arrivals_per_second: Counter[int] = Counter()

    def process(rows: list[sqlite3.Row]) -> None:
        nonlocal processed, last_seen_id
        for start in range(0, len(rows), args.batch_size):
            batch = rows[start : start + args.batch_size]
            if not batch:
                continue
            inference_started_wall = time.time()
            inference_started_perf = time.perf_counter()
            predictions = classifier.predict_batch([str(row["message"]) for row in batch])
            inference_finished_perf = time.perf_counter()
            inference_finished_wall = time.time()
            batch_inference_ms.append((inference_finished_perf - inference_started_perf) * 1000.0)
            batch_sizes.append(len(batch))
            for row, prediction in zip(batch, predictions):
                arrival_epoch = created_epoch(str(row["created_at"]))
                arrivals_per_second[int(arrival_epoch)] += 1
                queue_delay_ms.append(max(0.0, (inference_started_wall - arrival_epoch) * 1000.0))
                message_latency_ms.append(max(0.0, (inference_finished_wall - arrival_epoch) * 1000.0))
                if prediction["label"] == "block":
                    item = {
                        "id": int(row["id"]),
                        "user_id": row["user_id"],
                        "message": str(row["message"]),
                        "created_at": str(row["created_at"]),
                        "block_probability": round(float(prediction["block_probability"]), 6),
                    }
                    hidden.append(item)
                    print(f"[hide] {item['block_probability']:.3f} {item['message']}", flush=True)
            processed += len(batch)
            last_seen_id = int(batch[-1]["id"])

    try:
        while time.perf_counter() < stop_perf:
            rows = fetch_rows(conn, args.streamer_id, last_seen_id)
            if rows:
                process(rows)
            else:
                time.sleep(max(0.01, args.poll_ms / 1000.0))
            now_perf = time.perf_counter()
            if now_perf >= next_progress:
                elapsed = now_perf - started_perf
                print(
                    f"[live] elapsed={elapsed:.1f}s processed={processed} hidden={len(hidden)} "
                    f"last_id={last_seen_id}",
                    flush=True,
                )
                next_progress += 15.0

        end_id = newest_id(conn, args.streamer_id)
        remaining = fetch_rows(conn, args.streamer_id, last_seen_id, end_id)
        if remaining:
            process(remaining)
    finally:
        conn.close()

    elapsed_seconds = time.perf_counter() - started_perf
    total_inference_seconds = sum(batch_inference_ms) / 1000.0
    summary = {
        "duration_seconds": round(elapsed_seconds, 3),
        "model_load_seconds": round(model_load_seconds, 3),
        "start_id": start_id,
        "end_id": last_seen_id,
        "processed": processed,
        "shown": processed - len(hidden),
        "hidden": len(hidden),
        "hidden_ratio": round(len(hidden) / max(1, processed), 6),
        "incoming_messages_per_second": round(processed / max(1e-9, elapsed_seconds), 3),
        "model_active_messages_per_second": round(processed / max(1e-9, total_inference_seconds), 3),
        "peak_arrivals_in_one_second": max(arrivals_per_second.values(), default=0),
        "microbatches": len(batch_sizes),
        "max_microbatch_size": max(batch_sizes, default=0),
        "batch_inference_ms": {
            "p50": round(percentile(batch_inference_ms, 0.50), 3),
            "p95": round(percentile(batch_inference_ms, 0.95), 3),
            "p99": round(percentile(batch_inference_ms, 0.99), 3),
        },
        "queue_delay_ms": {
            "p50": round(percentile(queue_delay_ms, 0.50), 3),
            "p95": round(percentile(queue_delay_ms, 0.95), 3),
            "p99": round(percentile(queue_delay_ms, 0.99), 3),
            "max": round(max(queue_delay_ms, default=0.0), 3),
        },
        "end_to_end_latency_ms": {
            "p50": round(percentile(message_latency_ms, 0.50), 3),
            "p95": round(percentile(message_latency_ms, 0.95), 3),
            "p99": round(percentile(message_latency_ms, 0.99), 3),
            "max": round(max(message_latency_ms, default=0.0), 3),
        },
        "block_threshold": float(classifier.config["block_threshold"]),
    }
    payload = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "run_dir": str(args.run_dir.resolve()),
        "streamer_id": args.streamer_id,
        "input_mode": "current_only",
        "poll_ms": args.poll_ms,
        "batch_size": args.batch_size,
        "started_at_epoch": started_wall,
        "summary": summary,
        "hidden_messages": hidden,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    print(f"report: {args.output}", flush=True)


if __name__ == "__main__":
    main()
