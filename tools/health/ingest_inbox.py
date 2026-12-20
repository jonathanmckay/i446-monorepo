#!/usr/bin/env python3
"""Ingest every Health export waiting in ~/health/inbox, then delete it.

Run by the com.jm.health-ingest LaunchAgent (WatchPaths on the inbox plus a
daily tick). launchd fires when the file is CREATED, which for scp is long
before it is complete, so a zip is only read once its size has stopped
changing and its central directory opens; until then this waits. A zip is
deleted only after a successful ingest. A failed one is left in place.
"""
from __future__ import annotations

import fcntl
import json
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ingest_export  # noqa: E402

HOME = Path.home() / "health"
INBOX = HOME / "inbox"
LOG = HOME / "ingest.log"
WAIT_S = 45 * 60      # how long to wait for an upload to finish
POLL_S = 10


def log(msg: str, path: Path) -> None:
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    try:
        with path.open("a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def complete(p: Path, poll_s: float = POLL_S) -> bool:
    """Size unchanged across one poll and the zip directory readable."""
    try:
        a = p.stat().st_size
        time.sleep(poll_s)
        if p.stat().st_size != a or a == 0:
            return False
        with zipfile.ZipFile(p) as zf:
            zf.infolist()
        return True
    except (OSError, zipfile.BadZipFile):
        return False


def run(inbox: Path = INBOX, db=None, wait_s: float = WAIT_S, poll_s: float = POLL_S) -> int:
    inbox.mkdir(parents=True, exist_ok=True)
    logp = inbox.parent / LOG.name      # beside the inbox, so a test never writes ~/health
    lock = (inbox.parent / ".ingest.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0                      # another run has it
    failed = 0
    deadline = time.time() + wait_s
    while True:
        zips = sorted(p for p in inbox.iterdir() if p.suffix.lower() == ".zip" and not p.name.startswith("."))
        if not zips:
            break
        progressed = False
        for p in zips:
            if not complete(p, poll_s):
                continue
            try:
                res = ingest_export.ingest(p, db)
                log(f"ingested {p.name}: {json.dumps(res, ensure_ascii=False)}", logp)
                p.unlink()
            except Exception as e:  # noqa: BLE001
                failed += 1
                bad = p.with_suffix(p.suffix + ".failed")
                p.rename(bad)         # out of the loop's way, kept for inspection
                log(f"FAILED {p.name}: {e!r} (kept as {bad.name})", logp)
            progressed = True
        if not progressed and time.time() > deadline:
            log(f"gave up waiting on {[p.name for p in zips]} (still incomplete)", logp)
            return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run())
