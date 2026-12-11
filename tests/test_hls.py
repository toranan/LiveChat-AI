from chat_cut.hls import Segment, select_time_range


def test_select_time_range_overlap() -> None:
    segments = [
        Segment(uri="a.ts", start=0.0, duration=10.0),
        Segment(uri="b.ts", start=10.0, duration=10.0),
        Segment(uri="c.ts", start=20.0, duration=10.0),
    ]

    selected = select_time_range(segments, 8.0, 22.0)
    assert [s.uri for s in selected] == ["a.ts", "b.ts", "c.ts"]
