from __future__ import annotations

import shlex
import subprocess
from pathlib import Path


_PREFERRED_BINARIES = {
    "ffmpeg": Path("/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg"),
    "ffprobe": Path("/opt/homebrew/opt/ffmpeg-full/bin/ffprobe"),
}


def _resolve_cmd(cmd: list[str]) -> list[str]:
    if not cmd:
        return cmd
    preferred = _PREFERRED_BINARIES.get(cmd[0])
    if preferred and preferred.exists():
        return [str(preferred), *cmd[1:]]
    return cmd


def run_cmd(cmd: list[str]) -> None:
    cmd = _resolve_cmd(cmd)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError as exc:
        missing = cmd[0] if cmd else "<empty>"
        raise RuntimeError(
            f"Required command not found: {missing}. "
            f"Install it and ensure it is available on PATH."
        ) from exc
    if proc.returncode != 0:
        quoted = " ".join(shlex.quote(part) for part in cmd)
        raise RuntimeError(
            f"Command failed: {quoted}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )


def run_cmd_output(cmd: list[str]) -> str:
    cmd = _resolve_cmd(cmd)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError as exc:
        missing = cmd[0] if cmd else "<empty>"
        raise RuntimeError(
            f"Required command not found: {missing}. "
            f"Install it and ensure it is available on PATH."
        ) from exc
    if proc.returncode != 0:
        quoted = " ".join(shlex.quote(part) for part in cmd)
        raise RuntimeError(
            f"Command failed: {quoted}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
    return proc.stdout
