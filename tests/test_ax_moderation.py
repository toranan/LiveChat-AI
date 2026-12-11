from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from chat_cut.ax_moderation import (
    _binary_only_rows,
    _class_sample_weights,
    _tune_binary_threshold,
    load_labeled_examples,
    normalize_group_text,
    prepare_dataset,
)
from chat_cut.moderation_db import init_moderation_db


def test_explicit_class_mix_controls_total_sampling_mass() -> None:
    labels = [0] * 100 + [1] * 10 + [2] * 5
    weights, class_mix = _class_sample_weights(labels, 1.0, (0.5, 0.25, 0.25))

    mass = [sum(weight for weight, label in zip(weights, labels) if label == label_id) for label_id in range(3)]
    assert class_mix == [0.5, 0.25, 0.25]
    assert mass == [0.5, 0.25, 0.25]


def test_binary_rows_exclude_caution_and_remap_block() -> None:
    rows = [
        {"text": "허용", "label_id": 0},
        {"text": "주의", "label_id": 1},
        {"text": "제재", "label_id": 2},
    ]

    binary_rows = _binary_only_rows(rows)

    assert [(row["label"], row["label_id"]) for row in binary_rows] == [
        ("allow", 0),
        ("block", 1),
    ]


def test_binary_threshold_is_tuned_on_probabilities() -> None:
    labels = [0, 0, 1, 1]
    probabilities = [[0.9, 0.1], [0.7, 0.3], [0.6, 0.4], [0.2, 0.8]]

    threshold, metrics = _tune_binary_threshold(labels, probabilities)

    assert 0.31 <= threshold <= 0.4
    assert metrics["per_class"]["block"]["f1-score"] == 1.0


def _insert_raw(
    db_path: Path,
    raw_id: int,
    user_id: str,
    message: str,
    level: str | None,
) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO raw_chat_messages(
                id, streamer_id, user_id, message, ts, moderation_level, created_at
            ) VALUES(?, 'aflol', ?, ?, ?, ?, ?)
            """,
            (raw_id, user_id, message, float(raw_id), level, f"2026-01-{raw_id:02d}T00:00:00Z"),
        )


def test_normalize_group_text_collapses_spacing_punctuation_and_repetition() -> None:
    assert normalize_group_text("국 대-미드!!!") == normalize_group_text("국대미드")
    assert normalize_group_text("ㅋㅋㅋㅋㅋㅋ") == normalize_group_text("ㅋㅋㅋ")


def test_context_uses_only_earlier_messages(tmp_path: Path) -> None:
    db_path = tmp_path / "moderation.db"
    init_moderation_db(db_path)
    _insert_raw(db_path, 1, "u1", "첫 채팅", None)
    _insert_raw(db_path, 2, "u2", "주변 채팅", None)
    _insert_raw(db_path, 3, "u1", "현재 채팅", "caution")
    _insert_raw(db_path, 4, "u1", "미래 채팅", None)

    examples, _stats = load_labeled_examples(db_path, "aflol")

    assert len(examples) == 1
    assert "첫 채팅" in examples[0].text
    assert "주변 채팅" in examples[0].text
    assert "현재 채팅" in examples[0].text
    assert "미래 채팅" not in examples[0].text
    assert examples[0].context_ids == [1, 2]


def test_prepare_keeps_equivalent_messages_in_one_split(tmp_path: Path) -> None:
    db_path = tmp_path / "moderation.db"
    init_moderation_db(db_path)
    rows = [
        (1, "u1", "국대미드", "allow"),
        (2, "u2", "국 대 미드", "block"),
        (3, "u3", "오늘 잘하네", "allow"),
        (4, "u4", "경기 좋다", "allow"),
        (5, "u5", "조금 아쉽다", "caution"),
        (6, "u6", "벤치가 답", "block"),
        (7, "u7", "정말 잘한다", "allow"),
        (8, "u8", "폼이 아쉽네", "caution"),
        (9, "u9", "꺼져라", "block"),
    ]
    for raw_id, user_id, message, level in rows:
        _insert_raw(db_path, raw_id, user_id, message, level)

    prepared = prepare_dataset(db_path, "aflol", tmp_path / "dataset", seed=7)
    seen: dict[str, str] = {}
    for split in ("train", "validation", "test"):
        path = prepared.output_dir / f"{split}.jsonl"
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            previous = seen.setdefault(row["group_key"], split)
            assert previous == split

    assert prepared.conflict_groups == 1
