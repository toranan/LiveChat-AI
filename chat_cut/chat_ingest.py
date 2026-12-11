from __future__ import annotations

import asyncio
import json
from collections import Counter
from pathlib import Path
from typing import AsyncIterator, Callable

from .models import ChatEvent, ModerationEvent
from .soop import is_soop_websocket_url, parse_soop_chat_message_frame


SOOP_FIELD_SEPARATOR = b"\x0c"
SOOP_PREFIX = b"\x1b\t"


def load_events_from_file(path: str | Path) -> list[ChatEvent]:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)

    if path.suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [_to_event(item) for item in data]

    events: list[ChatEvent] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        events.append(_to_event(json.loads(line)))
    return events


def _to_event(item: dict) -> ChatEvent:
    return ChatEvent(
        timestamp=float(item.get("ts", item.get("timestamp"))),
        message=str(item.get("message", "")),
        user_id=item.get("user") or item.get("user_id"),
    )


async def websocket_events(
    url: str,
    chat_no: str = "",
    ftk: str = "",
    stop_requested: Callable[[], bool] | None = None,
    idle_timeout_sec: float = 1.0,
) -> AsyncIterator[ChatEvent]:
    try:
        import websockets
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("Install websockets package to use websocket mode") from exc

    loop = asyncio.get_running_loop()
    started_at = loop.time()
    is_soop = is_soop_websocket_url(url)
    connect_kwargs: dict[str, object] = {}
    if is_soop:
        connect_kwargs["subprotocols"] = ["chat"]
        connect_kwargs["max_size"] = None
        # SOOP chat sockets often don't respond reliably to client keepalive pings.
        connect_kwargs["ping_interval"] = None
        connect_kwargs["ping_timeout"] = None
        connect_kwargs["additional_headers"] = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36",
            "Origin": "https://play.sooplive.co.kr",
            "Referer": "https://play.sooplive.co.kr/",
        }

    async with websockets.connect(url, **connect_kwargs) as ws:
        ping_task: asyncio.Task[None] | None = None
        try:
            if is_soop and chat_no:
                await ws.send(build_soop_connect_packet())
                await ws.recv()
                await asyncio.sleep(0.2)
                await ws.send(build_soop_join_packet(chat_no))
                ping_task = asyncio.create_task(_send_soop_ping(ws))

            while True:
                if stop_requested and stop_requested():
                    break
                try:
                    payload = await asyncio.wait_for(ws.recv(), timeout=idle_timeout_sec)
                except TimeoutError:
                    continue
                if is_soop:
                    parsed = parse_soop_chat_message_frame(payload)
                    if parsed is None:
                        continue
                    message, user_id = parsed
                    yield ChatEvent(
                        timestamp=loop.time() - started_at,
                        message=message,
                        user_id=user_id,
                    )
                    continue
                item = json.loads(payload)
                yield _to_event(item)
        finally:
            if ping_task is not None:
                ping_task.cancel()
                try:
                    await ping_task
                except asyncio.CancelledError:
                    pass


async def collect_websocket_events(
    url: str, seconds: int, chat_no: str = "", ftk: str = ""
) -> list[ChatEvent]:
    events: list[ChatEvent] = []
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    event_iter = websocket_events(url, chat_no=chat_no, ftk=ftk)
    while loop.time() < deadline:
        remaining = deadline - loop.time()
        try:
            event = await asyncio.wait_for(anext(event_iter), timeout=remaining)
        except StopAsyncIteration:
            break
        except TimeoutError:
            break
        events.append(event)
    return events


def parse_soop_moderation_frame(payload: bytes | str, timestamp: float = 0.0) -> ModerationEvent | None:
    if isinstance(payload, str):
        payload = payload.encode("utf-8", errors="ignore")
    if not payload.startswith(SOOP_PREFIX) or len(payload) < 14:
        return None

    service_code = payload[2:6].decode("ascii", errors="ignore")
    parts = payload.split(SOOP_FIELD_SEPARATOR)

    if service_code == "0076":  # KICK_AND_CANCEL
        if len(parts) < 3:
            return None
        status = parts[1].decode("utf-8", errors="ignore").strip()
        if status != "0":  # 1 = unkick, skip
            return None
        user_id = parts[2].decode("utf-8", errors="ignore").strip()
        if not user_id:
            return None
        nickname = parts[3].decode("utf-8", errors="ignore").strip() if len(parts) > 3 else None
        return ModerationEvent(
            timestamp=timestamp,
            action="kick",
            target_user_id=user_id,
            target_nickname=nickname or None,
        )

    if service_code == "0004":  # CHUSER: join/leave/kick user-list update
        if len(parts) < 6:
            return None
        status = parts[1].decode("utf-8", errors="ignore").strip()
        user_id = parts[2].decode("utf-8", errors="ignore").strip()
        nickname = parts[3].decode("utf-8", errors="ignore").strip()
        quit_flag = parts[4].decode("utf-8", errors="ignore").strip()
        # SOOP's player treats quitFlag == 1 as a normal departure and every
        # other known moderation value (2..5) as a forced kick.  parts[5] is
        # opaque etcInfo and changes between broadcasts, so it must not be
        # used to decide whether the user was kicked.
        if status == "-1" and quit_flag in {"2", "3", "4", "5"} and user_id:
            return ModerationEvent(
                timestamp=timestamp,
                action="kick",
                target_user_id=user_id,
                target_nickname=nickname or None,
            )

    if service_code == "0008":  # SETDUMB (채금/mute)
        if len(parts) < 4:
            return None
        user_id = parts[1].decode("utf-8", errors="ignore").strip()
        if not user_id:
            return None
        try:
            duration = int(parts[3].decode("utf-8", errors="ignore").strip() or "0")
        except ValueError:
            duration = 0
        nickname = parts[8].decode("utf-8", errors="ignore").strip() if len(parts) > 8 else None
        return ModerationEvent(
            timestamp=timestamp,
            action="mute",
            target_user_id=user_id,
            target_nickname=nickname or None,
            duration_sec=duration,
        )

    return None


def get_soop_service_code(payload: bytes | str) -> str | None:
    if isinstance(payload, str):
        payload = payload.encode("utf-8", errors="ignore")
    if not payload.startswith(SOOP_PREFIX) or len(payload) < 6:
        return None
    return payload[2:6].decode("ascii", errors="ignore") or None


async def websocket_events_with_moderation(
    url: str,
    chat_no: str = "",
    ftk: str = "",
    stop_requested: Callable[[], bool] | None = None,
    idle_timeout_sec: float = 1.0,
) -> AsyncIterator[ChatEvent | ModerationEvent]:
    """Same as websocket_events() but also yields ModerationEvent for kick/mute frames."""
    try:
        import websockets
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("Install websockets package to use websocket mode") from exc

    loop = asyncio.get_running_loop()
    started_at = loop.time()
    is_soop = is_soop_websocket_url(url)
    connect_kwargs: dict[str, object] = {}
    if is_soop:
        connect_kwargs["subprotocols"] = ["chat"]
        connect_kwargs["max_size"] = None
        connect_kwargs["ping_interval"] = None
        connect_kwargs["ping_timeout"] = None
        connect_kwargs["additional_headers"] = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36",
            "Origin": "https://play.sooplive.co.kr",
            "Referer": "https://play.sooplive.co.kr/",
        }

    async with websockets.connect(url, **connect_kwargs) as ws:
        ping_task: asyncio.Task[None] | None = None
        try:
            if is_soop and chat_no:
                await ws.send(build_soop_connect_packet())
                await ws.recv()
                await asyncio.sleep(0.2)
                await ws.send(build_soop_join_packet(chat_no))
                ping_task = asyncio.create_task(_send_soop_ping(ws))

            while True:
                if stop_requested and stop_requested():
                    break
                try:
                    payload = await asyncio.wait_for(ws.recv(), timeout=idle_timeout_sec)
                except TimeoutError:
                    continue

                now = loop.time() - started_at
                if is_soop:
                    chat = parse_soop_chat_message_frame(payload)
                    if chat is not None:
                        message, user_id = chat
                        yield ChatEvent(timestamp=now, message=message, user_id=user_id)
                        continue
                    mod = parse_soop_moderation_frame(payload, timestamp=now)
                    if mod is not None:
                        yield mod
                    continue
                item = json.loads(payload)
                yield _to_event(item)
        finally:
            if ping_task is not None:
                ping_task.cancel()
                try:
                    await ping_task
                except asyncio.CancelledError:
                    pass


def build_soop_connect_packet() -> bytes:
    return SOOP_PREFIX + b"000100000600" + SOOP_FIELD_SEPARATOR * 3 + b"16" + SOOP_FIELD_SEPARATOR


def build_soop_join_packet(chat_no: str) -> bytes:
    body = chat_no.encode("utf-8") + SOOP_FIELD_SEPARATOR * 5
    header = f"0002{len(body) + 1:06d}00".encode("ascii")
    return SOOP_PREFIX + header + SOOP_FIELD_SEPARATOR + body


def build_soop_ping_packet() -> bytes:
    return SOOP_PREFIX + b"000000000100" + SOOP_FIELD_SEPARATOR


async def _send_soop_ping(ws: object) -> None:
    while True:
        await asyncio.sleep(60)
        await ws.send(build_soop_ping_packet())


async def probe_soop_events(
    url: str,
    seconds: int,
    chat_no: str = "",
    ftk: str = "",
    show_raw: bool = False,
    summary_only: bool = False,
    log_fn: Callable[[str], None] = print,
) -> dict[str, int]:
    try:
        import websockets
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("Install websockets package to use websocket mode") from exc

    connect_kwargs: dict[str, object] = {
        "subprotocols": ["chat"],
        "max_size": None,
        "ping_interval": None,
        "ping_timeout": None,
        "additional_headers": {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36",
            "Origin": "https://play.sooplive.co.kr",
            "Referer": "https://play.sooplive.co.kr/",
        },
    }

    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    stats: Counter[str] = Counter()
    code_counts: Counter[str] = Counter()

    async with websockets.connect(url, **connect_kwargs) as ws:
        ping_task: asyncio.Task[None] | None = None
        try:
            if chat_no:
                await ws.send(build_soop_connect_packet())
                stats["connect_ack"] += 1
                await ws.recv()
                await asyncio.sleep(0.2)
                await ws.send(build_soop_join_packet(chat_no))
                ping_task = asyncio.create_task(_send_soop_ping(ws))

            while loop.time() < deadline:
                try:
                    payload = await asyncio.wait_for(ws.recv(), timeout=1.0)
                except TimeoutError:
                    stats["idle_ticks"] += 1
                    continue

                stats["frames"] += 1
                code = get_soop_service_code(payload) or "unknown"
                code_counts[code] += 1

                chat = parse_soop_chat_message_frame(payload)
                if chat is not None:
                    message, user_id = chat
                    stats["chat"] += 1
                    if not summary_only:
                        log_fn(f"[chat] user={user_id or 'anon'} msg={message[:80]}")
                    continue

                mod = parse_soop_moderation_frame(payload)
                if mod is not None:
                    stats["moderation"] += 1
                    stats[mod.action] += 1
                    nickname = f" nick={mod.target_nickname}" if mod.target_nickname else ""
                    duration = f" duration={mod.duration_sec}" if mod.duration_sec else ""
                    log_fn(f"[mod] action={mod.action} user={mod.target_user_id}{nickname}{duration}")
                    continue

                if show_raw:
                    if isinstance(payload, str):
                        raw = payload.encode("utf-8", errors="replace")
                    else:
                        raw = payload
                    preview = raw[:120].hex()
                    log_fn(f"[raw] code={code} bytes={len(raw)} hex={preview}")

        finally:
            if ping_task is not None:
                ping_task.cancel()
                try:
                    await ping_task
                except asyncio.CancelledError:
                    pass

    for code, count in sorted(code_counts.items()):
        stats[f"code_{code}"] = count
    return dict(stats)
