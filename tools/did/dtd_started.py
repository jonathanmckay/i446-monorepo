#!/usr/bin/env python3
"""dtd_started — the "started today" tier, shared between terminal dtd and the
phone (JM 2026-12-05: "lets keep order state between cli and ios, since i tend
to work off the top of the list").

Terminal dtd keeps every task started today and not yet done at the top of its
list (tier A2, tools/did/dtd.sh), read from ~/.local/state/jm/dtd-started:
    <date>\t<id>\t<epoch>          a start (Enter / ctrl-s / phone start)
    <date>\t<id>\tx\t<epoch>       a tombstone (⌥↓ "move it back")
That file is per host, and JM's dtd runs on Straylight while the phone talks to
dtd.py on Ix, so the two lists put different tasks on top. Every writer now
also appends the same line to its host's file in a Syncthing folder outside
git (~/vault/z_ibx/dtd-shared/started/<host>.tsv; one file per host, so two hosts never
write the same file), and every reader folds all of them in, ordered by epoch.
Lives in ~/vault/z_ibx/dtd-shared/started (2026-12-05): ~/files is an external
volume on Ix the launchd dtd server cannot write (macOS privacy), and Syncthing
takes ~55 s, so the folder is in .stignore/.gitignore and moves like the claim
store: scripts/dtd-shared-push.sh sends this host's files to Ix the moment one
is written, and dtd's watcher pulls Ix's every few seconds (agent-claims-pull.sh).

CLI:
    dtd_started.py record <id> [x]   append a start (or a tombstone) here
    dtd_started.py live              ids with a live start today, one per line
    dtd_started.py skip <name>       share a ctrl-k skip (see SKIP_DIR)
"""
from __future__ import annotations

import os
import re
import socket
import sys
import time
from datetime import date
from pathlib import Path

LOCAL = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "jm" / "dtd-started"
SHARED_DIR = Path(os.environ.get("DTD_STARTED_SHARED") or Path.home() / "vault" / "z_ibx" / "dtd-shared" / "started")
_DEFAULT_ROOT = Path.home() / "vault" / "z_ibx" / "dtd-shared"
PUSH = Path(__file__).resolve().parents[2] / "scripts" / "dtd-shared-push.sh"


def push(directory: Path) -> None:
    """Send this host's shared files to Ix now (detached; no-op on Ix). Only
    for the real folder, so tests that point SHARED_DIR elsewhere never ssh."""
    try:
        if directory.parent != _DEFAULT_ROOT or not PUSH.exists():
            return
        import subprocess
        subprocess.Popen(["/bin/zsh", str(PUSH)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except Exception:  # noqa: BLE001 — the pull or the next push catches up
        pass


def host_slug() -> str:
    """Same slug as lib/dtd_codes.host_slug (DTD_HOSTSLUG, else hostname)."""
    s = os.environ.get("DTD_HOSTSLUG")
    if s:
        return s
    return re.sub(r"[^a-z0-9]+", "-", socket.gethostname().lower()).strip("-")[:24] or "host"


def _files() -> list[Path]:
    out = [LOCAL]
    try:
        out += sorted(SHARED_DIR.glob("*.tsv"))
    except OSError:
        pass
    return out


def started_at(today: str | None = None) -> dict[str, int]:
    """id -> latest start epoch today, minus ids tombstoned after their last
    start. Events from every host are replayed in epoch order (a file's own
    order breaks ties), so a ⌥↓ on one host undoes a start made on another."""
    today = today or date.today().isoformat()
    events: list[tuple[int, int, str, str]] = []   # (epoch, seq, id, kind)
    seq = 0
    for p in _files():
        try:
            lines = p.read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            f = line.strip().split("\t")
            if len(f) < 3 or f[0] != today:
                continue
            seq += 1
            if f[2] == "x":
                ep = f[3] if len(f) > 3 else ""
                if ep.isdigit():
                    events.append((int(ep), seq, f[1], "x"))
            elif f[2].isdigit():
                events.append((int(f[2]), seq, f[1], "s"))
    out: dict[str, int] = {}
    for ep, _, tid, kind in sorted(events):
        if kind == "x":
            out.pop(tid, None)
        else:
            out[tid] = max(out.get(tid, 0), ep)
    return out


def _prune(p: Path, day: str) -> None:
    """Only today's lines are ever read: drop the rest so the synced file
    stays a few lines long."""
    try:
        lines = p.read_text().splitlines(keepends=True)
    except OSError:
        return
    keep = [l for l in lines if l.startswith(day + "\t")]
    if len(keep) != len(lines):
        try:
            tmp = p.with_suffix(".tmp")
            tmp.write_text("".join(keep))
            tmp.replace(p)
        except OSError:
            pass


def record(task_id: str, tombstone: bool = False, now: int | None = None,
           local: bool = True) -> None:
    """Append one event to this host's shared file (and the local file unless
    the caller already wrote it there, as dtd.sh's start.sh does)."""
    now = int(now or time.time())
    day = date.today().isoformat()
    line = f"{day}\t{task_id}\tx\t{now}\n" if tombstone else f"{day}\t{task_id}\t{now}\n"
    shared = SHARED_DIR / f"{host_slug()}.tsv"
    _prune(shared, day)
    targets = [shared] + ([LOCAL] if local else [])
    for p in targets:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a") as fh:
                fh.write(line)
        except OSError as e:
            # Loud, not silent: a lost write is a list out of step (2026-12-05).
            print(f"dtd_started: cannot write {p}: {e}", file=sys.stderr)
    push(SHARED_DIR)


# Skipped tier (ctrl-k, 2026-12-05): terminal dtd sends a skipped task to the
# bottom for the rest of the day. That list lived only in the host's
# dtd-skipped-today.txt, so the phone kept a task on top the terminal had
# skipped. Same shape as the starts: one Syncthing file per host,
# <date>\t<lowercased clean name>, folded together by every reader.
SKIP_DIR = Path(os.environ.get("DTD_SKIPPED_SHARED") or SHARED_DIR.parent / "skipped")


def record_skip(name: str) -> None:
    name = " ".join((name or "").split()).lower()
    if not name:
        return
    day = date.today().isoformat()
    p = SKIP_DIR / f"{host_slug()}.tsv"
    _prune(p, day)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a") as fh:
            fh.write(f"{day}\t{name}\n")
    except OSError as e:
        print(f"dtd_started: cannot write {p}: {e}", file=sys.stderr)
    push(SKIP_DIR)


def skipped(today: str | None = None) -> set[str]:
    """Lowercased clean names skipped today on any host."""
    today = today or date.today().isoformat()
    out: set[str] = set()
    try:
        files = sorted(SKIP_DIR.glob("*.tsv"))
    except OSError:
        files = []
    for p in files:
        try:
            lines = p.read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            f = line.split("\t", 1)
            if len(f) == 2 and f[0] == today and f[1].strip():
                out.add(f[1].strip())
    return out


def main(argv: list[str]) -> int:
    if argv[:1] == ["skip"] and len(argv) >= 2:
        record_skip(" ".join(argv[1:]))
        return 0
    if argv[:1] == ["record"] and len(argv) >= 2:
        # dtd.sh already appended to the local file; mirror only.
        record(argv[1], tombstone=argv[2:3] == ["x"], local=False)
        return 0
    if argv[:1] == ["live"]:
        for tid in started_at():
            print(tid)
        return 0
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
