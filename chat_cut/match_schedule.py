from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .moderation_db import _connect, init_moderation_db

KST = timezone(timedelta(hours=9))
NAVER_SCHEDULE_URL = (
    "https://esports-api.game.naver.com/service/v2/schedule/month"
    "?month={month}&topLeagueId={league}&relay=false"
)
DEFAULT_LEAGUES = (
    "lck",
    "lck_cl",
    "msi",
    "world_championship",
    "first_stand",
    "ewc",
    "asian_games",
    "kespa_cup",
)
# 경기 시작 전 대기 화면 채팅도 해당 경기로 묶는다.
PRE_MATCH = timedelta(minutes=30)
# 다음 경기가 없을 때 경기 구간을 닫는 최대 길이 (BoN별 추정치).
MAX_DURATION = {1: timedelta(minutes=75), 3: timedelta(hours=3, minutes=30), 5: timedelta(hours=5, minutes=30)}


def fetch_month_matches(month: str, league: str) -> list[dict]:
    req = urllib.request.Request(
        NAVER_SCHEDULE_URL.format(month=month, league=league),
        headers={"Referer": "https://game.naver.com/"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.load(resp)
    return list((payload.get("content") or {}).get("matches") or [])


def _chat_days(db_path: str | Path, streamer_id: str) -> set[str]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT substr(datetime(created_at, '+9 hours'), 1, 10) AS d
            FROM raw_chat_messages WHERE streamer_id = ?
            """,
            (streamer_id,),
        ).fetchall()
    return {row["d"] for row in rows if row["d"]}


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def sync_matches(
    db_path: str | Path,
    streamer_id: str,
    leagues: tuple[str, ...] = DEFAULT_LEAGUES,
    log_fn=print,
) -> int:
    """채팅이 있는 날짜의 공식 경기 일정을 가져와 broadcast_matches에 저장한다."""
    init_moderation_db(db_path)
    days = _chat_days(db_path, streamer_id)
    months = sorted({d[:7] for d in days})
    found: dict[str, dict] = {}
    for league in leagues:
        for month in months:
            try:
                matches = fetch_month_matches(month, league)
            except Exception as exc:  # 리그가 없는 달은 404 등으로 실패한다.
                log_fn(f"[skip] {league} {month}: {exc}")
                continue
            for m in matches:
                start = datetime.fromtimestamp(m["startDate"] / 1000, KST)
                if start.strftime("%Y-%m-%d") in days:
                    found[m["gameId"]] = {**m, "_start": start}

    ordered = sorted(found.values(), key=lambda m: m["_start"])
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        for i, m in enumerate(ordered):
            start = m["_start"]
            best_of = int(m.get("maxMatchCount") or 3)
            end = start + MAX_DURATION.get(best_of, MAX_DURATION[3])
            if i + 1 < len(ordered):
                end = min(end, ordered[i + 1]["_start"])
            conn.execute(
                """
                INSERT INTO broadcast_matches(
                    game_id, league_id, title, home_team, away_team, home_score, away_score,
                    best_of, start_at, window_end_at, updated_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(game_id) DO UPDATE SET
                    league_id = excluded.league_id,
                    title = excluded.title,
                    home_team = excluded.home_team,
                    away_team = excluded.away_team,
                    home_score = excluded.home_score,
                    away_score = excluded.away_score,
                    best_of = excluded.best_of,
                    start_at = excluded.start_at,
                    window_end_at = excluded.window_end_at,
                    updated_at = excluded.updated_at
                """,
                (
                    m["gameId"],
                    m.get("leagueId") or "",
                    m.get("title") or "",
                    m["homeTeam"]["nameAcronym"],
                    m["awayTeam"]["nameAcronym"],
                    m.get("homeScore"),
                    m.get("awayScore"),
                    best_of,
                    _utc_iso(start),
                    _utc_iso(end),
                    now,
                ),
            )
        conn.commit()
    log_fn(f"경기 {len(ordered)}개 저장 (채팅 날짜 {len(days)}일)")
    return len(ordered)


def assign_chat_matches(db_path: str | Path, streamer_id: str) -> dict[int, int]:
    """경기 시간 구간에 들어오는 채팅에 match_id를 붙인다. 구간 밖 채팅은 NULL로 둔다."""
    with _connect(db_path) as conn:
        matches = conn.execute(
            "SELECT id, start_at, window_end_at FROM broadcast_matches ORDER BY start_at"
        ).fetchall()
        conn.execute("UPDATE raw_chat_messages SET match_id = NULL WHERE streamer_id = ?", (streamer_id,))
        counts: dict[int, int] = {}
        prev_end = ""
        for m in matches:
            start = datetime.fromisoformat(m["start_at"])
            pre_start = _utc_iso(start - PRE_MATCH)
            if prev_end and pre_start < prev_end:
                pre_start = prev_end
            cur = conn.execute(
                """
                UPDATE raw_chat_messages SET match_id = ?
                WHERE streamer_id = ? AND created_at >= ? AND created_at < ?
                """,
                (m["id"], streamer_id, pre_start, m["window_end_at"]),
            )
            counts[m["id"]] = cur.rowcount
            prev_end = m["window_end_at"]
        conn.commit()
    return counts
