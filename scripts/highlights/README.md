# VOD highlight shorts (prototype)

Prototype pipeline that turns a SOOP replay (다시보기) into vertical highlight shorts,
using chat reactions to find funny moments. First target: 김민교 (`phonics1`), VOD 214675441.
These scripts were developed interactively and still take a working directory (`SCRATCH_DIR`)
that holds downloaded VOD metadata, chat XML caches, audio and intermediate files.

## Steps

| Step | Script | What it does |
|---|---|---|
| 1 | `vod_laugh_peaks.py` | Ranks moments by ㅋㅋ flood over a local baseline; STRONG = 3+ distinct users saying 웃기네/레전드 |
| 2 | `reaction_span.py` | Chat reaction onset/fade around a peak |
| 3 | `cut_compare_claude.py` | Claude picks start/end from frames + transcript + chat (writes `cut_compare_claude.json`) |
| 4 | `make_shorts.py`, `render_titled.py` | 9:16 render, two-line title (white/yellow, Pretendard Black) |
| 5 | `whisper_words*.py`, `gapfill.py` | WhisperX words + re-transcribe gaps the VAD dropped |
| 6 | `v6_prep.py` | Dedupe gap-fill, restore Latin tokens (ZS, W), multi-candidate proofread, user corrections |
| 7 | `v7_build.py` | Resolve each word's time (aligner vs whisper DTW), then group into subtitle lines |
| 8 | `render_from_cues.py`, `add_subtitles.py` | Burn subtitles as PNG overlays (this ffmpeg has no libass) |

Other files: `sync_check.py`, `local_realign.py` (timing experiments), `user_corrections_short3.json`
(lines confirmed by listening; they always win), `short3_cues_v7.json` (final cues for short #3).

## Rules confirmed with the user

- Title: one flowing sentence, ㅋ 3-4 times, two lines, e.g. "0:3에서 한 골 넣고 이 악물고 팔돌하는 공방 아재 ㅋㅋㅋㅋ".
- Subtitles keep profanity as spoken; 존나 is written ㅈㄴ. The proofreader must not add, remove or smooth words.

Requires `ANTHROPIC_API_KEY` in `.env`. Not yet wired into `chat_cut` / the web app.
