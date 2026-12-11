from chat_cut.chat_ingest import (
    build_soop_connect_packet,
    build_soop_join_packet,
    build_soop_ping_packet,
    parse_soop_moderation_frame,
)
from chat_cut.soop import (
    build_soop_m3u8_url,
    build_soop_ws_url,
    extract_soop_bj_id,
    parse_soop_chat_message_frame,
)


def test_extract_soop_bj_id() -> None:
    assert extract_soop_bj_id("https://play.sooplive.co.kr/tjrdbs999") == "tjrdbs999"
    assert extract_soop_bj_id("https://play.sooplive.co.kr/tjrdbs999/292160821") == "tjrdbs999"


def test_build_soop_ws_url() -> None:
    url = build_soop_ws_url("chat-DEE93642.sooplive.co.kr", "tjrdbs999", chat_port=8001)
    assert url == "wss://chat-dee93642.sooplive.co.kr:8001/Websocket/tjrdbs999"


def test_build_soop_m3u8_url() -> None:
    view_url = "https://live-pcweb-kr-cdn-z02.sooplive.co.kr/live-stm-03/auth_master_playlist.m3u8"
    aid = ".A32.example"
    assert build_soop_m3u8_url(view_url, aid) == f"{view_url}?aid={aid}"


def test_parse_soop_chat_message_frame() -> None:
    payload = (
        b"\x1b\t000500012100\x0c"
        b"\xec\x8a\xb5\xea\xb8\xb0 \xec\x98\xa4\xeb\x8a\x98 \xec\x96\xbc\xea\xb5\xb4 \xec\x99\x9c"
        b"\xec\xba\x90 \xeb\xb6\x80\xec\x9d\x80\xea\xb1\xb0 \xea\xb0\x99\xec\xa7\x80\x0c"
        b"3art108\x0c0\x0c0\x0c3\x0c\xec\x88\x9c\xec\x88\x98\xed\x95\x9c\xec\x84\x9d\xec\x9c\xa4"
        b"\xec\x9d\xb4\x0c269041696|294912\x0c4\x0cEB500D\x0cDB6743\x0c4\x0c-1\x0c\x0c-1\x0c"
    )

    parsed = parse_soop_chat_message_frame(payload)
    assert parsed == ("습기 오늘 얼굴 왜캐 부은거 같지", "3art108")


def test_build_soop_connect_packet() -> None:
    assert build_soop_connect_packet() == b"\x1b\t000100000600\x0c\x0c\x0c16\x0c"


def test_build_soop_join_packet() -> None:
    assert build_soop_join_packet("1401") == b"\x1b\t000200001000\x0c1401\x0c\x0c\x0c\x0c\x0c"


def test_build_soop_ping_packet() -> None:
    assert build_soop_ping_packet() == b"\x1b\t000000000100\x0c"


def test_parse_soop_kick_frame() -> None:
    payload = b"\x1b\t007600001900\x0c0\x0cbaduser\x0c\xeb\x82\x98\xec\x81\x9c\xec\x9d\xb4\x0c"

    parsed = parse_soop_moderation_frame(payload, timestamp=12.5)

    assert parsed is not None
    assert parsed.action == "kick"
    assert parsed.target_user_id == "baduser"
    assert parsed.target_nickname == "나쁜이"
    assert parsed.timestamp == 12.5


def test_parse_soop_kick_from_user_list_removal_frame() -> None:
    payload = (
        b"\x1b\t000400004900\x0c-1\x0c"
        b"ktodagi2011\x0cktodagi2011\x0c2\x0c1\x0c8471040|33554432\x0c"
    )

    parsed = parse_soop_moderation_frame(payload, timestamp=31.0)

    assert parsed is not None
    assert parsed.action == "kick"
    assert parsed.target_user_id == "ktodagi2011"
    assert parsed.target_nickname == "ktodagi2011"


def test_parse_soop_kick_when_opaque_etc_info_changes() -> None:
    payload = (
        b"\x1b\t000400004900\x0c-1\x0c"
        b"baduser\x0cbadnick\x0c2\x0c-1\x0c81920|33554432\x0c"
    )

    parsed = parse_soop_moderation_frame(payload, timestamp=32.0)

    assert parsed is not None
    assert parsed.action == "kick"
    assert parsed.target_user_id == "baduser"
    assert parsed.target_nickname == "badnick"


def test_parse_soop_normal_user_departure_is_not_a_kick() -> None:
    payload = (
        b"\x1b\t000400004900\x0c-1\x0c"
        b"normaluser\x0cnormalnick\x0c1\x0c-1\x0c81920|33554432\x0c"
    )

    assert parse_soop_moderation_frame(payload, timestamp=33.0) is None


def test_parse_soop_staff_forced_departure_is_a_kick() -> None:
    payload = (
        b"\x1b\t000400004900\x0c-1\x0c"
        b"baduser\x0cbadnick\x0c3\x0cstaff\x0c81920|33554432\x0c"
    )

    parsed = parse_soop_moderation_frame(payload, timestamp=34.0)

    assert parsed is not None
    assert parsed.action == "kick"


def test_parse_soop_mute_frame() -> None:
    payload = (
        b"\x1b\t000800003000\x0c"
        b"baduser\x0c0\x0c60\x0c0\x0c0\x0c0\x0c0\x0c"
        b"\xeb\x82\x98\xec\x81\x9c\xec\x9d\xb4\x0c"
    )

    parsed = parse_soop_moderation_frame(payload, timestamp=15.0)

    assert parsed is not None
    assert parsed.action == "mute"
    assert parsed.target_user_id == "baduser"
    assert parsed.target_nickname == "나쁜이"
    assert parsed.duration_sec == 60
