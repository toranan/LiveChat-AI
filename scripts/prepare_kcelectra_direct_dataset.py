#!/usr/bin/env python3
"""Prepare a compact, leakage-safe binary dataset from direct chat decisions.

This deliberately excludes ``caution`` rows: they are useful for review queues,
but are not reliable binary ground truth.  Every deduplicated block example is
kept, while allow examples are deterministically capped to a configurable ratio.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from chat_cut.ax_moderation import (
    LABEL_TO_ID,
    _assign_group_splits,
    _stable_digest,
    _write_jsonl,
    load_labeled_examples,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    parser.add_argument("--streamer-id", default="aflol")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--cutoff", default="2026-09-12T00:00:00+00:00")
    parser.add_argument("--allow-ratio", type=int, default=15)
    parser.add_argument("--seed", type=int, default=42)
    return parser.parse_args()


_BORDERLINE_RE = re.compile(
    r"병신|ㅂㅅ|씨발|시발|ㅅㅂ|존나|ㅈㄴ|좆|ㅈ같|개못|못|밀리|지네|졌다|"
    r"노답|폐급|똥|벤치|버러지|무관|범인|고혈|버스|먹튀|시치|찢|운지|여경|"
    r"롤알못|강퇴|핥"
)
_LAUGH_OR_SYMBOL_RE = re.compile(r"^[ㅋㅎㅠㅜ!?.,~\s]+$")
_GAME_CONTEXT_RE = re.compile(
    r"궁|스킬|플|점멸|딜|킬|데스|라인|미드|탑|정글|바텀|서폿|용|바론|"
    r"한타|운영|수성|오브젝트|챔프|픽|밴|이니시|교전|솔킬|캐리|경기|게임|"
    r"아칼리|사일러스|루시안|요네|제리|바드|카르마|뽀삐|오른"
)
_HARD_SAFE_EXCLUDE_RE = re.compile(
    r"병신|ㅂㅅ|씨발|시발|ㅅㅂ|좆|ㅈ같|벤치|버러지|무관|범인|고혈|버스|"
    r"먹튀|시치|찢|운지|여경|롤알못|강퇴|핥|팬|뭘안다고|쟤뭐|저새끼|새끼"
)


def allow_tier(message: str) -> str | None:
    """Return clean, game_safe, or None for low-signal/borderline allow rows."""
    text = message.strip()
    compact = re.sub(r"\s+", "", text)
    if len(compact) < 2 or _LAUGH_OR_SYMBOL_RE.fullmatch(text):
        return None
    if not re.search(r"[가-힣A-Za-z0-9]", text):
        return None
    risk_text = re.sub(r"\s+", "", text)
    if _HARD_SAFE_EXCLUDE_RE.search(risk_text):
        return None
    if not _BORDERLINE_RE.search(risk_text):
        return "clean"
    # Keep a small hard-negative slice only when the sentence is plainly about
    # in-game mechanics. It protects allowed game criticism from false blocks.
    if _GAME_CONTEXT_RE.search(text) and not _HARD_SAFE_EXCLUDE_RE.search(risk_text):
        return "game_safe"
    return None


def main() -> None:
    args = parse_args()
    if args.allow_ratio < 1:
        raise ValueError("--allow-ratio must be at least 1")

    # Current-message only matches the browser extension's production input.
    examples, source_stats = load_labeled_examples(
        args.db,
        args.streamer_id,
        same_user_context_size=0,
        global_context_size=0,
        max_per_group_label=1,
    )
    examples = [item for item in examples if item.created_at < args.cutoff]
    blocks = [item for item in examples if item.label == "block"]
    block_groups = {item.group_key for item in blocks}

    clean_allows_by_group: dict[str, list] = defaultdict(list)
    game_safe_allows_by_group: dict[str, list] = defaultdict(list)
    for item in examples:
        if item.label == "allow" and item.group_key not in block_groups:
            tier = allow_tier(item.message)
            if tier == "clean":
                clean_allows_by_group[item.group_key].append(item)
            elif tier == "game_safe":
                game_safe_allows_by_group[item.group_key].append(item)

    target_allows = len(blocks) * args.allow_ratio

    def select_groups(groups: dict[str, list], target: int, salt: str) -> list:
        selected_rows: list = []
        for group_key in sorted(groups, key=lambda value: _stable_digest(args.seed, f"{salt}:{value}")):
            if len(selected_rows) >= target:
                break
            selected_rows.extend(groups[group_key])
        return selected_rows[:target]

    # At most one block-count of hard negatives; fill the rest with unambiguously
    # clean examples so the final ratio remains exact without lowering quality.
    selected_game_safe = select_groups(game_safe_allows_by_group, len(blocks), "game_safe")
    selected_clean = select_groups(
        clean_allows_by_group,
        target_allows - len(selected_game_safe),
        "clean",
    )
    selected_allows = selected_clean + selected_game_safe

    selected = blocks + selected_allows
    split_by_group = _assign_group_splits(
        selected,
        validation_ratio=0.15,
        test_ratio=0.15,
        seed=args.seed,
    )
    splits = {"train": [], "validation": [], "test": []}
    for item in selected:
        splits[split_by_group[item.group_key]].append(item)

    output_dir = args.output_dir / args.streamer_id
    output_dir.mkdir(parents=True, exist_ok=True)
    counts: dict[str, dict[str, int]] = {}
    for split, rows in splits.items():
        rows.sort(key=lambda item: item.raw_id)
        _write_jsonl(output_dir / f"{split}.jsonl", rows)
        counts[split] = {
            "allow": sum(item.label == "allow" for item in rows),
            "caution": 0,
            "block": sum(item.label == "block" for item in rows),
            "total": len(rows),
        }

    fingerprint_input = "\n".join(
        f"{item.raw_id}\t{item.group_key}\t{item.label_id}"
        for item in sorted(selected, key=lambda item: item.raw_id)
    )
    manifest = {
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "db_path": str(args.db.resolve()),
        "streamer_id": args.streamer_id,
        "cutoff": args.cutoff,
        "labels": LABEL_TO_ID,
        "training_labels": ["allow", "block"],
        "allow_ratio": args.allow_ratio,
        "seed": args.seed,
        "same_user_context_size": 0,
        "global_context_size": 0,
        "max_per_group_label": 1,
        "counts": counts,
        "source_stats": source_stats,
        "selected": {
            "blocks": len(blocks),
            "allows": len(selected_allows),
            "clean_allows": len(selected_clean),
            "game_safe_allows": len(selected_game_safe),
            "excluded_cautions": sum(item.label == "caution" for item in examples),
            "allow_groups_excluded_for_label_conflict": sum(
                1 for item in examples if item.label == "allow" and item.group_key in block_groups
            ),
        },
        "fingerprint": hashlib.sha256(fingerprint_input.encode("utf-8")).hexdigest(),
        "leakage_rule": "normalized current-message groups stay in one split",
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({"dataset": str(output_dir), **manifest["selected"], "counts": counts}, ensure_ascii=False))


if __name__ == "__main__":
    main()
