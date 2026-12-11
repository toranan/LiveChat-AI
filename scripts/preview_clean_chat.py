#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path

from chat_cut.ax_moderation import AXModerationClassifier, _format_model_text


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Apply a trained moderation encoder to pending chat and preview a clean-only feed."
    )
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    parser.add_argument("--streamer-id", default="aflol")
    parser.add_argument("--limit", type=int, default=2_000)
    parser.add_argument("--min-id", type=int, default=None)
    parser.add_argument("--max-id", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument(
        "--current-only",
        action="store_true",
        help="Classify only the current message instead of adding recent chat context.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("reports/kcelectra_clean_chat_preview_20260828.json"),
    )
    parser.add_argument("--device", choices=["auto", "cpu", "mps", "cuda"], default="auto")
    parser.add_argument(
        "--write-ai-labels",
        action="store_true",
        help="예측만 ai_label/ai_reason에 기록합니다. 수동 moderation_level은 변경하지 않습니다.",
    )
    return parser.parse_args()


def load_pending_with_context(
    db_path: Path,
    streamer_id: str,
    limit: int,
    min_id: int | None = None,
    max_id: int | None = None,
    same_user_context_size: int = 2,
    global_context_size: int = 3,
) -> list[dict]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        where = "WHERE streamer_id = ? AND moderation_level IS NULL"
        params: list[object] = [streamer_id]
        if min_id is not None:
            where += " AND id >= ?"
            params.append(min_id)
        if max_id is not None:
            where += " AND id <= ?"
            params.append(max_id)
        params.append(max(1, limit))
        targets = conn.execute(
            f"""
            SELECT id
            FROM raw_chat_messages
            {where}
            ORDER BY id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        if not targets:
            return []
        target_ids = {int(row["id"]) for row in targets}
        max_target_id = max(target_ids)
        rows = conn.execute(
            """
            SELECT id, user_id, message, created_at
            FROM raw_chat_messages
            WHERE streamer_id = ? AND id <= ?
            ORDER BY id ASC
            """,
            (streamer_id, max_target_id),
        ).fetchall()
    finally:
        conn.close()

    per_user: dict[str, deque[tuple[int, str]]] = defaultdict(
        lambda: deque(maxlen=max(1, same_user_context_size))
    )
    recent_global: deque[tuple[int, str, str | None]] = deque(
        maxlen=max(10, global_context_size * 4)
    )
    prepared: list[dict] = []
    for row in rows:
        raw_id = int(row["id"])
        user_id = str(row["user_id"]) if row["user_id"] is not None else None
        message = str(row["message"]).strip()
        same_user = (
            list(per_user[user_id])[-same_user_context_size:]
            if user_id and same_user_context_size > 0
            else []
        )
        nearby: list[tuple[int, str]] = []
        for context_id, context_message, context_user in reversed(recent_global):
            if context_user == user_id:
                continue
            nearby.append((context_id, context_message))
            if len(nearby) >= global_context_size:
                break
        nearby.reverse()

        if raw_id in target_ids and message:
            prepared.append(
                {
                    "id": raw_id,
                    "user_id": user_id,
                    "message": message,
                    "created_at": str(row["created_at"] or ""),
                    "model_text": _format_model_text(message, same_user, nearby),
                }
            )

        if message:
            if user_id:
                per_user[user_id].append((raw_id, message))
            recent_global.append((raw_id, message, user_id))
    return prepared


def main() -> None:
    args = parse_args()
    rows = load_pending_with_context(
        args.db,
        args.streamer_id,
        args.limit,
        min_id=args.min_id,
        max_id=args.max_id,
    )
    if args.current_only:
        for row in rows:
            row["model_text"] = row["message"]
    classifier = AXModerationClassifier(args.run_dir, device=args.device)
    predictions: list[dict] = []
    inference_started = time.perf_counter()
    for start in range(0, len(rows), args.batch_size):
        batch = rows[start : start + args.batch_size]
        predictions.extend(classifier.predict_batch([row["model_text"] for row in batch]))
    inference_seconds = time.perf_counter() - inference_started

    results: list[dict] = []
    for row, prediction in zip(rows, predictions):
        results.append(
            {
                "id": row["id"],
                "user_id": row["user_id"],
                "message": row["message"],
                "created_at": row["created_at"],
                "decision": "hide" if prediction["label"] == "block" else "show",
                "block_probability": round(float(prediction["block_probability"]), 6),
            }
        )

    hidden = [row for row in results if row["decision"] == "hide"]
    shown = [row for row in results if row["decision"] == "show"]
    hidden_by_score = sorted(hidden, key=lambda row: row["block_probability"], reverse=True)
    ai_labels_written = 0
    if args.write_ai_labels:
        now = datetime.now(timezone.utc).isoformat()
        conn = sqlite3.connect(str(args.db), timeout=30)
        try:
            conn.execute("BEGIN IMMEDIATE")
            for row in results:
                ai_label = "ng" if row["decision"] == "hide" else "ok"
                changed = conn.execute(
                    """
                    UPDATE raw_chat_messages
                    SET ai_label = ?, ai_reason = ?, ai_labeled_at = ?
                    WHERE id = ? AND streamer_id = ? AND moderation_level IS NULL
                    """,
                    (
                        ai_label,
                        (
                            "KcELECTRA current-only "
                            f"p(block)={row['block_probability']:.6f}, "
                            f"threshold={float(classifier.config['block_threshold']):.2f}"
                        ),
                        now,
                        row["id"],
                        args.streamer_id,
                    ),
                ).rowcount
                ai_labels_written += changed
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    payload = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "run_dir": str(args.run_dir.resolve()),
        "streamer_id": args.streamer_id,
        "input_mode": "current_only" if args.current_only else "with_context",
        "summary": {
            "total": len(results),
            "shown": len(shown),
            "hidden": len(hidden),
            "hidden_ratio": round(len(hidden) / max(1, len(results)), 6),
            "block_threshold": float(classifier.config["block_threshold"]),
            "inference_seconds": round(inference_seconds, 6),
            "messages_per_second": round(len(results) / max(inference_seconds, 1e-9), 3),
            "ai_labels_written": ai_labels_written,
        },
        "hidden": hidden_by_score,
        "clean_feed": shown,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(payload["summary"], ensure_ascii=False, indent=2))
    for row in hidden_by_score[:30]:
        print(f"HIDE {row['block_probability']:.3f} | {row['message']}")
    print(f"report: {args.output}")


if __name__ == "__main__":
    main()
