# VOD highlight shorts (prototype)

Prototype pipeline that turns a SOOP replay (다시보기) into vertical highlight shorts,
using chat reactions to find funny moments. First target: 김민교 (`phonics1`), VOD 214675441.
These scripts were developed interactively and still take a working directory (`SCRATCH_DIR`)
that holds downloaded VOD metadata, chat XML caches, audio and intermediate files.

## Current pipeline: `short_pipeline.py` (Dec 2026)

Three commands, with one proofreading stop in the middle. Run it with the `.venv-qwen` Python; the Cohere steps run
in `.venv-cohere` through a subprocess. Work files go to `outputs/work/TITLE_NO/`, shorts to `outputs/shorts/`.

```
python short_pipeline.py peaks 215037747                 # highlight candidates from chat (prints START END)
python short_pipeline.py draft 215037747 2110 2155       # transcripts, chat digest, frames, short.json template
#   proofread outputs/work/215037747/2110-2155/short.json: start/end, title, every cue's display + spoken
python short_pipeline.py build outputs/work/215037747/2110-2155
```

| Stage | Model | Notes |
|---|---|---|
| Transcribe (draft) | Cohere Transcribe 2.0 | Primary. Whisper large-v3 as a second opinion only: it loops and drops speech on noisy multi-speaker clips |
| Align (build) | Cohere Transcribe 2.0 | Primary, on the whole cut. Best on short #3 (start MAE 0.17 s vs WhisperX 0.62 s) |
| Check | FuseAlign (Zyphra) | On ≤ 29.5 s chunks split between cues |
| Third vote | Scicom Whisper-large-v3 aligner | Only where Cohere and FuseAlign differ by > 0.3 s. CC BY-NC: use `--no-scicom` for commercial work |

A cue start needs two aligners to agree within 0.3 s (`cue_timing.py`); cues where no two agree keep Cohere's time
and are printed at the end of `build` for a listen. In `short.json` each cue has `display` (subtitle: ㅈㄴ, T1, 2대2;
`""` for speech that is not subtitled, e.g. donation TTS) and `spoken` (what was said, in Hangul: 존나, 티원, 이대이).
The spoken words must cover the whole cut in order, because the aligners place exactly those words.

Environments: `.venv-qwen` (Python 3.10, torch cu128, transformers 4.57, fusealign_hub, Pillow, soundfile) and
`.venv-cohere` (Python 3.11+, transformers ≥ 5.27, soundfile). On Windows Cohere needs `use_kernels=False` (no
triton); ffmpeg is found in the winget folder when it is not on PATH.

### Speed

- **Model workers.** `model_worker.py` keeps models loaded between steps:
  - one worker per environment: `.venv-cohere` on port 8811, `.venv-qwen` on port 8812, both on 127.0.0.1 only
  - the pipeline starts a worker when it first needs it, and warms the next model while the current step runs
  - a worker exits after 10 idle minutes, which frees the GPU
  - `model_cache.py` keeps at most one Whisper-sized model per worker
  - set `SHORTS_NO_WORKER=1` to load the models in one-shot processes, as before
- **Rendering.** `build` renders the frame and title (`render_short.render_base`) in parallel with the aligners, then
  burns the subtitles in. It uses NVENC (`h264_nvenc`, cq 19) and falls back to libx264 if NVENC fails.
- **Measured on 2026-12-14, RTX 3060, 45 s cut:**

  | Step | Before | Workers cold | Workers warm |
  |---|---|---|---|
  | `build` | ~70 s | 40 s | 24–27 s |
  | `draft` | 90–120 s | — | ~41 s |

- **DNS.** The Windows resolver on this PC takes about 11 s on the first lookup of the SOOP CDN host (TTL 30 s). A
  direct query to 8.8.8.8 answers in 70 ms. Most of the warm build is that lookup plus the download.

### Web UI: `shorts_web.py` (빵터짐)

`start_shorts_web.bat` (or `.venv-qwen\Scripts\python.exe scripts/highlights/shorts_web.py`) serves
http://127.0.0.1:8800, on localhost only.

**Viewer screen**
- Viewers see only finished shorts: every `outputs/shorts/short_*.mp4` of a registered streamer, as vertical
  video cards. Set a file to `null` in `data/short_titles.json` to hide it. Posters are cached in
  `outputs/shorts/posters/`.
- The home page opens with the latest day that has shorts ("어제의 하이라이트"), streamer chips below the heading
  that filter in place, and older days under it. A closed streamer list above it leads to each streamer's page.
- Each streamer page shows that streamer's latest shorts, then one card per broadcast day ("어제", "3일 전").
  A broadcast that runs past midnight counts as the evening it started (6 am cutoff).
- Raw chat-spike candidates (STRONG, or at least 3× the usual laughter with 25 or more messages) appear only in
  관리 모드.

**Analysis on demand**
- Nothing is analysed automatically, and opening a page never starts analysis. The "😂 하이라이트 찾기" button on
  a broadcast day's page runs `peaks` on that day's replays. It then saves one frame per highlight to
  `outputs/work/<title_no>/thumbs/`.
- Every 15 minutes the server only refreshes the SOOP replay lists. Set `SHORTS_WEB_NO_SCAN=1` to turn that off.
- A failed analysis leaves a `peaks_failed` marker. Clicking the button again retries it.

**관리 모드** (footer link; it sets a cookie) shows the operator tools. The page for each VOD lists all
candidates and has the draft button. The editor shows the Cohere text, the chat digest and the frames, keeps the
previous version as `short.json.bak`, and has the build button. Jobs run `short_pipeline.py` in subprocesses.
Draft and build share one GPU slot. Logs go to `outputs/work/_jobs/`.

## Older WhisperX pipeline (superseded)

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
