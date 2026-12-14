"""Cut evaluation clips from a SOOP VOD for ASR / alignment tests.

For each START-END (VOD seconds, across multi-part VODs) it downloads 16 kHz mono audio of that span and splits it
into chunks of at most 30 s at the quietest point, so every aligner can take them.

usage: python eval_clips.py VIEW_JSON OUT_DIR NAME=START-END [NAME=START-END ...]
  e.g. eval_clips.py view_215037747.json clips A=2595-2640 B=4755-4800
writes OUT_DIR/NAME_1.wav, NAME_2.wav, ... and OUT_DIR/clips.json ({name: {"start", "chunks": [[file, t0, t1]]}})
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

UA = "Mozilla/5.0"
REF = "https://vod.sooplive.co.kr/"
SR = 16000
MAX = 29.5


def ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    # winget installs ffmpeg without refreshing PATH for already-open shells
    hits = sorted(Path.home().glob("AppData/Local/Microsoft/WinGet/Packages/Gyan.FFmpeg*/*/bin/ffmpeg.exe"))
    if hits:
        return str(hits[-1])
    raise SystemExit("ffmpeg not found")


def locate(files, t):
    """VOD time -> (part url, time inside the part)."""
    off = 0.0
    for f in files:
        dur = f["duration"] / 1000.0
        if t < off + dur:
            return f["file"], t - off
        off += dur
    raise ValueError(f"{t}s is past the VOD end ({off}s)")


def split_points(audio, max_sec=MAX):
    """Cut at the quietest 0.2 s frame inside each window so no chunk is longer than max_sec."""
    cuts, start, n = [], 0, len(audio)
    frame = int(0.2 * SR)
    while n - start > max_sec * SR:
        lo, hi = start + int(max_sec * SR * 0.55), start + int(max_sec * SR)
        energies = [float(np.mean(audio[i:i + frame] ** 2)) for i in range(lo, hi - frame, frame // 2)]
        k = lo + int(np.argmin(energies)) * (frame // 2) + frame // 2
        cuts.append(k)
        start = k
    return cuts


def main(view_path, out_dir, specs):
    view = json.loads(Path(view_path).read_text(encoding="utf-8"))["data"]
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    meta = {}
    for spec in specs:
        name, span = spec.split("=")
        t0, t1 = (float(x) for x in span.split("-"))
        url, local = locate(view["files"], t0)
        # Same rendition as the rendered video: on later VOD parts the master playlist's default rendition can be
        # seconds off the best video variant (215248689 part 2: 2.0 s), which would shift every subtitle.
        from make_shorts import best_variant
        src = best_variant(url)
        raw = out / f"{name}_full.wav"
        subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-user_agent", UA,
                        "-headers", f"Referer: {REF}\r\n", "-ss", f"{local:.2f}", "-t", f"{t1 - t0:.2f}", "-i", src,
                        "-vn", "-ac", "1", "-ar", str(SR), str(raw)], check=True)
        audio, _ = sf.read(raw, dtype="float32")
        bounds = [0] + split_points(audio) + [len(audio)]
        chunks = []
        for k in range(len(bounds) - 1):
            p = out / f"{name}_{k + 1}.wav"
            sf.write(p, audio[bounds[k]:bounds[k + 1]], SR)
            chunks.append([p.name, round(bounds[k] / SR, 2), round(bounds[k + 1] / SR, 2)])
        meta[name] = {"title_no": view.get("title_no"), "start": t0, "end": t1, "chunks": chunks}
        print(name, f"{t0:.0f}-{t1:.0f}s", [f"{a}-{b}s" for _, a, b in chunks])
    (out / "clips.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3:])
