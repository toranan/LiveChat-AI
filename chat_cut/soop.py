from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlsplit, urlunsplit
from urllib.request import Request, urlopen


_USER_AGENT = "chat-cut/0.1"
_BROAD_NO_RE = re.compile(r"window\.nBroadNo\s*=\s*(\d+);")
_SOOP_HOST_SUFFIXES = ("sooplive.co.kr", "sooplive.com")


def _is_soop_host(host: str) -> bool:
    normalized = host.strip().lower()
    return any(normalized.endswith(suffix) for suffix in _SOOP_HOST_SUFFIXES)


@dataclass(slots=True)
class SoopLiveEndpoints:
    broadcast_url: str
    bj_id: str
    broad_no: int
    ws_url: str
    m3u8_url: str
    chat_no: str
    ftk: str
    chat_port: int



def looks_like_soop_broadcast_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return _is_soop_host(host)


def extract_soop_bj_id(url: str) -> str:
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    if not parts:
        raise ValueError("SOOP broadcast URL must include a broadcaster id in the path")
    return parts[0]


def build_soop_ws_url(chat_domain: str, bj_id: str, chat_port: int = 8001) -> str:
    host = chat_domain.strip().lower()
    if not host:
        raise ValueError("SOOP chat domain is empty")
    if chat_port <= 0:
        raise ValueError("SOOP chat port must be positive")
    return f"wss://{host}:{chat_port}/Websocket/{bj_id}"


def build_soop_m3u8_url(view_url: str, aid: str) -> str:
    if not view_url:
        raise ValueError("SOOP stream manager returned an empty view_url")
    if not aid:
        raise ValueError("SOOP player aid is empty")

    split = urlsplit(view_url)
    query = parse_qsl(split.query, keep_blank_values=True)
    query.append(("aid", aid))
    return urlunsplit((split.scheme, split.netloc, split.path, urlencode(query), split.fragment))


def is_soop_websocket_url(url: str) -> bool:
    parsed = urlparse(url)
    return _is_soop_host(parsed.hostname or "") and "/Websocket/" in parsed.path


def parse_soop_chat_message_frame(payload: bytes | str) -> tuple[str, str | None] | None:
    if isinstance(payload, str):
        payload = payload.encode("utf-8", errors="ignore")

    if not payload.startswith(b"\x1b\t") or len(payload) < 6:
        return None

    service_code = payload[2:6].decode("ascii", errors="ignore")
    if service_code != "0005":
        return None

    parts = payload.split(b"\x0c")
    if len(parts) < 3:
        return None

    message = parts[1].decode("utf-8", errors="ignore").strip()
    user_id = parts[2].decode("utf-8", errors="ignore").strip() or None
    if not message:
        return None
    return message, user_id


def resolve_soop_live_endpoints(broadcast_url: str) -> SoopLiveEndpoints:
    if not looks_like_soop_broadcast_url(broadcast_url):
        raise ValueError("Only SOOP broadcast URLs are supported")

    bj_id = extract_soop_bj_id(broadcast_url)
    broad_no = _extract_broad_no(broadcast_url, bj_id)
    channel = _fetch_live_channel(bj_id, broad_no)
    aid = _fetch_aid(bj_id, broad_no)

    chat_domain = str(channel.get("CHDOMAIN") or channel.get("CTIP") or "").strip()
    chat_port = int(channel.get("CHPT") or 8000) + 1
    ws_url = build_soop_ws_url(chat_domain, bj_id, chat_port=chat_port)

    rmd = str(channel.get("RMD") or "").rstrip("/")
    if not rmd:
        raise ValueError("SOOP live API did not return a resource manager URL")

    return_type = _stream_manager_return_type(str(channel.get("CDN") or ""))
    broad_key = f"{broad_no}-common-master-hls"
    manager_query = urlencode(
        {
            "return_type": return_type,
            "use_cors": "true",
            "cors_origin_url": "play.sooplive.co.kr",
            "broad_key": broad_key,
            "time": f"{random.random() * 10000:.0f}",
        }
    )
    manager = _http_json(f"{rmd}/broad_stream_assign.html?{manager_query}")
    if str(manager.get("result")) != "1":
        raise ValueError(f"SOOP stream manager failed: {manager}")

    view_url = str(manager.get("view_url") or "").strip()
    m3u8_url = build_soop_m3u8_url(view_url, aid)
    chat_no = str(channel.get("CHATNO") or "")
    ftk = str(channel.get("FTK") or "")

    return SoopLiveEndpoints(
        broadcast_url=broadcast_url,
        bj_id=bj_id,
        broad_no=broad_no,
        ws_url=ws_url,
        m3u8_url=m3u8_url,
        chat_no=chat_no,
        ftk=ftk,
        chat_port=chat_port,
    )


def _extract_broad_no(broadcast_url: str, bj_id: str) -> int:
    parsed = urlparse(broadcast_url)
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) >= 2 and parts[1].isdigit():
        return int(parts[1])

    page = _http_text(f"https://play.sooplive.co.kr/{quote(bj_id)}")
    match = _BROAD_NO_RE.search(page)
    if not match:
        raise ValueError("Could not extract broad number from the SOOP player page")
    return int(match.group(1))


def _fetch_live_channel(bj_id: str, broad_no: int) -> dict[str, object]:
    response = _http_json(
        f"https://live.sooplive.co.kr/afreeca/player_live_api.php?bjid={quote(bj_id)}",
        data={
            "bid": bj_id,
            "bno": str(broad_no),
            "type": "live",
            "pwd": "",
            "player_type": "html5",
            "stream_type": "common",
            "quality": "HD",
            "mode": "landing",
            "from_api": "0",
            "is_revive": "false",
        },
    )
    channel = response.get("CHANNEL")
    if not isinstance(channel, dict):
        raise ValueError("SOOP live API returned an invalid payload")
    if int(channel.get("RESULT", 0)) != 1:
        raise ValueError(f"SOOP live API returned RESULT={channel.get('RESULT')}")
    return channel


def _fetch_aid(bj_id: str, broad_no: int) -> str:
    response = _http_json(
        f"https://live.sooplive.co.kr/afreeca/player_live_api.php?bjid={quote(bj_id)}",
        data={
            "bid": bj_id,
            "bno": str(broad_no),
            "type": "aid",
            "pwd": "",
            "player_type": "html5",
            "stream_type": "common",
            "quality": "HD",
            "mode": "landing",
            "from_api": "0",
            "is_revive": "false",
        },
    )
    channel = response.get("CHANNEL")
    if not isinstance(channel, dict):
        raise ValueError("SOOP aid API returned an invalid payload")
    if int(channel.get("RESULT", 0)) != 1:
        raise ValueError(f"SOOP aid API returned RESULT={channel.get('RESULT')}")
    aid = str(channel.get("AID") or "").strip()
    if not aid:
        raise ValueError("SOOP aid API returned an empty AID")
    return aid


def _stream_manager_return_type(cdn_type: str) -> str:
    cdn = cdn_type.lower()
    if cdn.startswith("gs_cdn"):
        return "gs_cdn_pc_web"
    if cdn.startswith("lg_cdn"):
        return "lg_cdn_pc_web"
    return cdn or "lg_cdn_pc_web"


def _http_text(url: str, data: dict[str, str] | None = None) -> str:
    body = None
    headers = {"User-Agent": _USER_AGENT}
    if data is not None:
        body = urlencode(data).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"

    req = Request(url, data=body, headers=headers)
    with urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _http_json(url: str, data: dict[str, str] | None = None) -> dict[str, object]:
    text = _http_text(url, data=data)
    return json.loads(text)
