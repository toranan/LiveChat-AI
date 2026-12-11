from __future__ import annotations

import sqlite3

import pytest

from chat_cut.moderation_db import (
    _connect,
    init_moderation_db,
    insert_raw_chat_message,
    mark_raw_chat_operator_block,
)


def test_connect_closes_connection_after_success(tmp_path):
    db_path = tmp_path / "moderation.db"

    with _connect(db_path) as conn:
        conn.execute("CREATE TABLE messages (body TEXT)")
        conn.execute("INSERT INTO messages VALUES ('hello')")

    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        conn.execute("SELECT 1")

    with sqlite3.connect(db_path) as check_conn:
        assert check_conn.execute("SELECT body FROM messages").fetchone()[0] == "hello"


def test_connect_rolls_back_and_closes_connection_after_error(tmp_path):
    db_path = tmp_path / "moderation.db"

    with sqlite3.connect(db_path) as setup_conn:
        setup_conn.execute("CREATE TABLE messages (body TEXT)")

    with pytest.raises(RuntimeError, match="boom"):
        with _connect(db_path) as conn:
            conn.execute("INSERT INTO messages VALUES ('not committed')")
            raise RuntimeError("boom")

    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        conn.execute("SELECT 1")

    with sqlite3.connect(db_path) as check_conn:
        assert check_conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


def test_operator_action_marks_matching_raw_chat_as_block(tmp_path):
    db_path = tmp_path / "moderation.db"
    init_moderation_db(db_path)
    raw_id = insert_raw_chat_message(db_path, "aflol", "viewer1", "누나 만세좀 해주세요", 12.5)

    matched_id = mark_raw_chat_operator_block(
        db_path,
        "aflol",
        "viewer1",
        "누나 만세좀 해주세요",
        12.5,
        "kick",
    )

    assert matched_id == raw_id
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT label, label_source, moderation_level FROM raw_chat_messages WHERE id = ?",
            (raw_id,),
        ).fetchone()
    assert row == (1, "operator_kick", "block")


def test_operator_action_does_not_invent_raw_chat_label(tmp_path):
    db_path = tmp_path / "moderation.db"
    init_moderation_db(db_path)

    matched_id = mark_raw_chat_operator_block(
        db_path,
        "aflol",
        "missing-viewer",
        "연결되지 않은 문장",
        99.0,
        "mute",
    )

    assert matched_id is None
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM raw_chat_messages").fetchone()[0] == 0
