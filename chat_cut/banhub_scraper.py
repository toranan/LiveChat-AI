from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator
from urllib.request import Request, urlopen

from .chat_filter import should_skip
from .moderation_db import init_moderation_db, insert_labeled_message, labeled_message_exists


BANHUB_BASE = "https://banhub.xyz/soop/streamer"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36"
)


@dataclass
class BanRecord:
    ban_id: int
    created_at: str          # ISO timestamp
    action_type: int         # 0=강퇴 추정
    user_id: str
    user_name: str
    moderator_id: str
    moderator_name: str
    trigger_message: str     # 첫 번째(가장 최근) 메시지


def fetch_rsc(streamer_id: str, max_seconds: float = 8.0) -> str:
    """
    밴허브 RSC payload 가져오기.
    응답이 streaming이라 명시적으로 끝나지 않아서 max_seconds 후 끊고 받은 만큼 사용.
    """
    import socket, time as _time
    url = f"{BANHUB_BASE}/{streamer_id}"
    req = Request(url, headers={"User-Agent": USER_AGENT, "RSC": "1"})
    chunks: list[bytes] = []
    deadline = _time.monotonic() + max_seconds
    with urlopen(req, timeout=10) as resp:
        resp.fp.raw._sock.settimeout(2.0)
        try:
            while _time.monotonic() < deadline:
                try:
                    chunk = resp.read(8192)
                except (socket.timeout, TimeoutError):
                    break
                if not chunk:
                    break
                chunks.append(chunk)
        except Exception:
            pass
    return b"".join(chunks).decode("utf-8", errors="replace")


def parse_records(rsc_text: str) -> Iterator[BanRecord]:
    """
    RSC payload에서 강퇴 레코드 추출.
    각 레코드의 messages 배열에서 첫 번째 메시지만 사용 (가장 최근 = 강퇴 사유).
    """
    # 각 ban record는 {"id":...,"createdAt":...,"messages":[...]} 구조
    # messages 배열 내부에 escape 처리된 메시지가 있어서 신중하게 파싱

    # id로 시작하는 레코드 위치 찾기
    record_start_pattern = re.compile(
        r'\{"id":(\d+),"createdAt":"([^"]+)","actionType":(\d+),'
        r'"userId":"([^"]+)","userName":"([^"]+)"'
    )

    for m in record_start_pattern.finditer(rsc_text):
        ban_id = int(m.group(1))
        created_at = m.group(2)
        action_type = int(m.group(3))
        user_id = m.group(4)
        user_name = m.group(5)

        # 이 레코드 끝(다음 레코드 시작 전까지) 슬라이스
        rec_end = rsc_text.find('{"id":', m.end())
        if rec_end == -1:
            rec_end = len(rsc_text)
        rec_slice = rsc_text[m.start():rec_end]

        # moderator 정보
        mod_match = re.search(
            r'"moderatorId":"([^"]+)","moderatorName":"([^"]+)"',
            rec_slice,
        )
        moderator_id = mod_match.group(1) if mod_match else ""
        moderator_name = mod_match.group(2) if mod_match else ""

        # 첫 번째 message 추출 (가장 최근, 강퇴 사유)
        msg_match = re.search(r'"message":"((?:[^"\\]|\\.)*)"', rec_slice)
        if not msg_match:
            continue

        raw_msg = msg_match.group(1)
        # JSON 이스케이프 복원
        try:
            trigger = json.loads(f'"{raw_msg}"')
        except json.JSONDecodeError:
            trigger = raw_msg

        if not trigger.strip():
            continue

        yield BanRecord(
            ban_id=ban_id,
            created_at=created_at,
            action_type=action_type,
            user_id=user_id,
            user_name=user_name,
            moderator_id=moderator_id,
            moderator_name=moderator_name,
            trigger_message=trigger,
        )


def import_to_db(
    db_path: Path,
    streamer_id: str,
    records: list[BanRecord],
    skip_noise: bool = True,
    dedupe: bool = True,
) -> tuple[int, int]:
    """
    레코드를 labeled_messages 테이블에 NG(1) 라벨로 저장.
    Returns: (저장됨, 스킵됨)
    """
    init_moderation_db(db_path)
    saved = skipped = 0
    for r in records:
        if skip_noise and should_skip(r.trigger_message):
            skipped += 1
            continue
        # ISO timestamp → unix ts
        try:
            from datetime import datetime
            dt = datetime.fromisoformat(r.created_at.replace("Z", "+00:00"))
            ts = dt.timestamp()
        except Exception:
            ts = 0.0

        source = f"banhub_{r.action_type}"
        if dedupe and labeled_message_exists(
            db_path,
            streamer_id=streamer_id,
            user_id=r.user_id,
            message=r.trigger_message,
            label=1,
            source=source,
        ):
            skipped += 1
            continue

        insert_labeled_message(
            db_path,
            streamer_id=streamer_id,
            user_id=r.user_id,
            message=r.trigger_message,
            label=1,
            source=source,
            ts=ts,
        )
        saved += 1
    return saved, skipped


def import_streamer(
    streamer_id: str,
    db_path: Path,
    log_fn=print,
) -> dict:
    """한 스트리머의 밴허브 데이터를 DB로 import."""
    log_fn(f"[banhub] {streamer_id} RSC 가져오는 중...")
    rsc = fetch_rsc(streamer_id)
    records = list(parse_records(rsc))
    log_fn(f"[banhub] {len(records)}건 강퇴 레코드 파싱됨")

    if not records:
        return {"records": 0, "saved": 0, "skipped": 0}

    saved, skipped = import_to_db(db_path, streamer_id, records)
    log_fn(f"[banhub] DB 저장: {saved}건  (노이즈 스킵: {skipped}건)")

    return {
        "records": len(records),
        "saved": saved,
        "skipped": skipped,
    }
