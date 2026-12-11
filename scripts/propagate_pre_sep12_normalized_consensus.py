#!/usr/bin/env python3
"""Conservatively propagate stable normalized review groups before 2026-09-12."""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from chat_cut.ax_moderation import normalize_group_text
from chat_cut.moderation_db import get_raw_chat_message, upsert_raw_chat_review
from chat_cut.mod_webapp import _set_raw_moderation_level

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "moderation.db"
CUTOFF = "2026-09-12T00:00:00+00:00"
STABLE_BLOCK = ("bench", "myeongje", "politic", "sexual", "appearance", "gender", "fandom", "chat_user", "direct", "player_derogatory", "lane_diff_superlative", "career", "person_threat", "insult", "national", "disparagement")


def candidates() -> list[dict]:
    conn = sqlite3.connect(DB, timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        reviewed = conn.execute("SELECT m.message,r.decision,r.categories,r.reason FROM raw_chat_reviews r JOIN raw_chat_messages m ON m.id=r.raw_id").fetchall()
        pending = conn.execute(
            """
            SELECT m.id,m.message FROM raw_chat_messages m LEFT JOIN raw_chat_reviews r ON r.raw_id=m.id
            WHERE m.streamer_id='aflol' AND m.created_at < ? AND m.moderation_level IS NULL AND r.raw_id IS NULL
            """, (CUTOFF,)
        ).fetchall()
    finally:
        conn.close()
    groups: dict[str, dict] = defaultdict(lambda: {"decisions": set(), "categories": [], "reasons": []})
    for row in reviewed:
        key = normalize_group_text(str(row["message"]))
        if key:
            groups[key]["decisions"].add(str(row["decision"]))
            groups[key]["categories"].append(str(row["categories"] or "[]"))
            groups[key]["reasons"].append(str(row["reason"] or ""))
    result = []
    for row in pending:
        group = groups.get(normalize_group_text(str(row["message"])))
        if not group or len(group["decisions"]) != 1:
            continue
        decision = next(iter(group["decisions"]))
        if decision not in {"block", "caution", "hold"}:
            continue
        categories = str(group["categories"][0]).casefold()
        if decision == "block" and not any(term in categories for term in STABLE_BLOCK):
            continue
        result.append({"id": int(row["id"]), "decision": decision, "categories": group["categories"][0], "reason": group["reasons"][0]})
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    rows = candidates()
    counts = Counter(row["decision"] for row in rows)
    print(json.dumps({"candidates": counts, "total": len(rows)}, ensure_ascii=False))
    if not args.apply:
        return
    applied = Counter()
    for item in rows:
        raw = get_raw_chat_message(DB, item["id"])
        if raw is None or raw.get("moderation_level") is not None:
            continue
        try:
            categories = json.loads(item["categories"])
        except (TypeError, ValueError):
            categories = []
        categories = [str(value) for value in categories] + ["normalized_variant_pre_sep12"]
        if item["decision"] == "block":
            _set_raw_moderation_level(raw, "block")
        upsert_raw_chat_review(DB, item["id"], categories, "high" if item["decision"] == "block" else "low", 0.995, item["decision"], f"검수된 표기 변형 묶음 전파: {item['reason']}", "normalized_consensus_pre_sep12")
        applied[item["decision"]] += 1
    print(json.dumps({"applied": applied, "total": sum(applied.values())}, ensure_ascii=False))


if __name__ == "__main__":
    main()
