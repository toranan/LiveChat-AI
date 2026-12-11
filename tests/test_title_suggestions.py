from pathlib import Path

from chat_cut.subtitle import generate_title_candidates_from_srt, generate_title_from_srt


def test_generate_title_candidates_from_srt_uses_heuristics(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)

    srt_path = tmp_path / "sample.srt"
    srt_path.write_text(
        "1\n"
        "00:00:00,000 --> 00:00:02,000\n"
        "썩은 중고차인 줄 알았는데 진짜 반전이 시작됐다\n\n"
        "2\n"
        "00:00:02,100 --> 00:00:04,000\n"
        "결국 엔진 열어보는 순간 다들 여기서 멈췄다\n",
        encoding="utf-8",
    )

    candidates = generate_title_candidates_from_srt(srt_path, count=3)

    assert len(candidates) == 3
    assert all(title.strip() for title in candidates)
    assert any("반전" in title or "멈췄" in title or "중고차" in title for title in candidates)
    assert generate_title_from_srt(srt_path) == candidates[0]
