#!/usr/bin/env python3
"""dtd-open-link.py: open a task's link in the task's Chrome profile (dtd ctrl-l).

    dtd-open-link.py <task_id> <cache_file> [header_file]

2026-10-13: "if there is a link in the task, can you show it as (link) and
then that link should open the url in chrome, in the profile related to the
task: (m5x2, i9, everything else goes to 个)". The list shows every link as
(link); this opens the first one. Profile by domain label: m5x2 -> m5c7.com,
i9 -> MSFT, anything else -> 个 (same directories as ibx0's _CHROME_PROFILES).

Clicking the (link) can't work when dtd runs on ix: mosh does not carry OSC 8
hyperlinks to cmux. So this runs Chrome on straylight over ssh when it's
called on ix, and locally otherwise. The result goes to dtd's header file.
"""
from __future__ import annotations

import json
import re
import shlex
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dtd_link  # noqa: E402  profiles + new-window open (2026-10-22)

STRAYLIGHT = "straylight-refit"


def find_task(cache: dict, task_id: str) -> dict | None:
    for v in cache.values():
        if isinstance(v, list):
            for t in v:
                if isinstance(t, dict) and str(t.get("id")) == task_id:
                    return t
    return None


def first_url(task: dict) -> str | None:
    urls = dtd_link.urls_in(task.get("content") or "", task.get("description") or "")
    # Description and obsidian:// links ride in the row's link field (2026-12-02).
    return urls[0] if urls else (task.get("link") or None)


def ritual_link(task: dict) -> tuple[str, list[str]] | None:
    """The -1ibx card's link: whichever inbox has the most unread right now
    (inbox_counts.ritual_link, 2026-12-16). None for any other task."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ibx"))
        import inbox_counts as ic
        if not ic.is_ritual_ibx(task.get("content") or ""):
            return None
        return ic.ritual_link(task.get("content") or "",
                              ic.read_badges(prefer_host=ic.host_slug()))
    except Exception:  # noqa: BLE001
        return None


def profile_for(task: dict) -> tuple[str, str]:
    return dtd_link.profile_for(task.get("labels"))


open_cmd = dtd_link.open_cmd


def on_ix() -> bool:
    return socket.gethostname().lower().split(".")[0] == "ix"


def open_url(url: str, labels) -> tuple[bool, str]:
    """Open url in the labels' Chrome profile (over ssh to straylight on ix).
    Shared with edit-form.py's ctrl-l on the details screen (2026-11-08)."""
    pdir, pname = dtd_link.profile_for(labels)
    app = dtd_link.app_for(url)
    cmd = ["open", url] if app else open_cmd(url, pdir)
    if on_ix():
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", STRAYLIGHT,
               " ".join(shlex.quote(c) for c in cmd)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except Exception as e:  # noqa: BLE001
        return False, f"✗ link: {e}"
    if r.returncode != 0:
        return False, f"✗ link: {(r.stderr or r.stdout).strip()[:120]}"
    return True, (f"🔗 opened in {app}" if app else f"🔗 opened in Chrome · {pname}")


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: dtd-open-link.py <task_id> <cache_file> [header_file]")
        return 2
    task_id, cache_file = argv[0], argv[1]
    hdr = argv[2] if len(argv) > 2 else None

    def say(msg: str) -> None:
        if hdr:
            try:
                with open(hdr, "w") as f:
                    f.write(msg + "\n")
            except OSError:
                pass
        print(msg)

    try:
        cache = json.load(open(cache_file))
    except (OSError, ValueError) as e:
        say(f"✗ link: cache unreadable ({e})")
        return 1
    task = find_task(cache, task_id)
    url = first_url(task) if task else None
    labels = task.get("labels") if task else None
    if task and not url:
        rl = ritual_link(task)
        if rl:
            url, labels = rl
    if not url:
        say("no link on this task")
        return 1
    ok, msg = open_url(url, labels)
    say(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
