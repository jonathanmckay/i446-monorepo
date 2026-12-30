#!/usr/bin/env python3
"""error_notes: a tool's failures land in new-notes, JM's inbox for errors to fix.

    error_notes.note("dtd error", "✗ edit form exited 1", context="last action: done")

appends one line to ~/vault/z_ibx/new-notes.md:

    dtd error 12-17 09:41: ✗ edit form exited 1  (last action: done)

janus's _note_error (tools/tg/janus.py) is the model and keeps its own copy;
this is the same contract for callers that are short-lived scripts and so
cannot hold janus's in-memory gate:

  * one line per message KEY (digits and URLs ignored), at most once an hour,
    remembered in ~/.local/state/jm/error-notes.json;
  * no line at all while new-notes still holds one for the same label and key,
    so an error repeating all day is one line until /notes files it.

It only ever appends, and never raises: a note that cannot be written must not
break the thing that failed.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import time
from pathlib import Path

NEW_NOTES = Path.home() / "vault" / "z_ibx" / "new-notes.md"
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "jm" / "error-notes.json"
EVERY = 3600.0
MSG_CAP = 300
CONTEXT_CAP = 300


def key(msg: str) -> str:
    """What makes two failure lines the same: digits and URLs ignored."""
    return re.sub(r"\d+", "#", re.sub(r"https?://\S+", "<url>", msg))[:160]


def _line_re(label: str) -> "re.Pattern[str]":
    return re.compile(r"^" + re.escape(label) + r" \d\d-\d\d \d\d:\d\d: (.*?)(?:  \(.*\))?$")


def _one(text, cap: int) -> str:
    return " ".join(str(text or "").split())[:cap]


def note(label: str, msg: str, context: str = "", *, notes: Path | None = None,
         state: Path | None = None, now: float | None = None, exact: bool = False) -> bool:
    """Append the failure. True when a line was written. `exact` (2026-12-29):
    the message is about one thing (it names an entry and a time), so only a
    byte-identical message is a repeat; digits are not folded."""
    try:
        notes, state = notes or NEW_NOTES, state or STATE
        now = time.time() if now is None else now
        msg = _one(msg, MSG_CAP)
        if not msg:
            return False
        same = (lambda t: t) if exact else key
        k = label + "|" + same(msg)
        # Several dtds run at once: one writer at a time through both gates.
        state.parent.mkdir(parents=True, exist_ok=True)
        lock = open(state.with_suffix(".lock"), "w")
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            seen = json.loads(state.read_text())
        except (OSError, ValueError):
            seen = {}
        if now - float(seen.get(k) or 0) < EVERY:
            return False
        old = notes.read_text(encoding="utf-8") if notes.exists() else ""
        rx = _line_re(label)
        for ln in old.splitlines():
            m = rx.match(ln)
            if m and same(m.group(1)) == same(msg):
                return False
        seen = {a: b for a, b in seen.items() if now - float(b or 0) < 7 * 86400}
        seen[k] = now
        tmp = state.with_suffix(".tmp%d" % os.getpid())
        tmp.write_text(json.dumps(seen, ensure_ascii=False))
        tmp.replace(state)
        ctx = _one(context, CONTEXT_CAP)
        line = f"{label} {dt.datetime.fromtimestamp(now):%m-%d %H:%M}: {msg}" + (f"  ({ctx})" if ctx else "")
        with open(notes, "a", encoding="utf-8") as f:
            f.write(("" if not old or old.endswith("\n") else "\n") + line + "\n")
        return True
    except Exception:  # noqa: BLE001
        return False
