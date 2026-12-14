"""Start one live kick collector (live_collect.py) per streamer, skipping streamers whose collector is still running.

Meant to be run by Windows Task Scheduler every day and at logon, so collection restarts on its own after each
broadcast ends. Each collector waits up to --wait-hours for its streamer to go live, collects that broadcast, and
exits 15 minutes after it ends.

usage: pythonw scripts/moderation/start_collectors.py [BJ_ID ...] [--wait-hours 23.5]
  Without BJ_IDs it uses STREAMERS below. Launcher log: data/live/_launcher.log
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[2]
COLLECTOR = Path(__file__).resolve().parent / "live_collect.py"
# 김민교, 감스트, 봉준, 이상호, 우정잉, 우왁굳
STREAMERS = ["phonics1", "devil0108", "khm11903", "lshooooo", "nanajam", "ecvhao"]
LOG = ROOT / "data" / "live" / "_launcher.log"


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")


def running_collectors() -> dict[str, int]:
    found = {}
    for p in psutil.process_iter(["pid", "cmdline"]):
        cmd = p.info["cmdline"] or []
        for i, arg in enumerate(cmd):
            if arg.replace("\\", "/").endswith("live_collect.py") and i + 1 < len(cmd):
                found[cmd[i + 1]] = p.info["pid"]
    return found


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("bj_ids", nargs="*")
    ap.add_argument("--wait-hours", type=float, default=23.5)
    a = ap.parse_args()
    running = running_collectors()
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    for bj in a.bj_ids or STREAMERS:
        if bj in running:
            log(f"{bj}: already running (pid {running[bj]})")
            continue
        out = ROOT / "data" / "live" / bj / "_collector.out"
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("a", encoding="utf-8") as f:
            p = subprocess.Popen([str(python), str(COLLECTOR), bj, "--wait-hours", str(a.wait_hours)],
                                 cwd=ROOT, stdout=f, stderr=subprocess.STDOUT,
                                 creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
        log(f"{bj}: started pid {p.pid} (waits up to {a.wait_hours} h)")


if __name__ == "__main__":
    main()
