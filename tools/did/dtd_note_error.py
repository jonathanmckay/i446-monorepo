#!/usr/bin/env python3
"""dtd_note_error.py: a failure dtd showed in its header also lands in new-notes.

    dtd_note_error.py [--dtd-id ID] "<header text>"

JM 2026-12-17: "can we make it so that dtd send error logs to new-notes so
that they get automatically triaged and fixed?" dtd's header repaint
(dtd.sh's HDRGEN) calls this, detached, the first time a failure text shows;
the worker calls it when it gives up on a completion. One line per distinct
error (lib/error_notes.py owns the once-an-hour and still-in-the-inbox gates):

    dtd error 12-17 09:41: ✗ edit form exited 1: Traceback …  (last action: enter 6j4r…; stderr: KeyError: 'due')

Context is what a fixing agent needs to find the evidence: this dtd's last
action from dtd-events.tsv when it is under two minutes old, and the last line
of its worker stderr when that file changed in the last minute.

The line's message is a stable CLASS ("✗ completion gave up after retries"),
with the task name and tool output moved into the context: keyed on the raw
text, every task would be its own error and one network outage would fill the
inbox (dtd-events.tsv held 22 failed completions on 12-17).

Not errors, never noted: a cancel, a mistyped defer target, an unreachable
host (the claim is kept and retried), a completion did-fast will auto-retry
(only the give-up is an error), a form closed with ctrl-c, and /1hcme's 0l
gate (it exits 1 on purpose). Nor is a defer whose first read of the task
never reached Todoist (DNS, no route, connection refused): defer-fast had
already retried, nothing was written, the task is back on the list, the header
says why and the record log keeps it. Nor is a header that only announces an
action on a task ("⏳ completing: …", "▶ Started: …"), or a "? … failed" that
is not at the head of the header: those words are then the task's own name.

DTD_ERROR_NOTES points the write at another file (tests).
"""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
import error_notes  # noqa: E402

STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "jm"
EVENTS = Path(os.environ.get("DTD_EVENTS") or STATE / "dtd-events.tsv")
LABEL = "dtd error"
ACTION_WITHIN = 120.0
STDERR_WITHIN = 60.0
# "? … failed" is a verdict only where dtd writes it, at the head of the header.
# Anywhere else it is a task's own name (12-29 12:12: done on the card
# 😈 dtd: fix "? defer failed" painted "⏳ completing: 😈 dtd: fix "? defer
# failed"", which was filed as a defer failure whose whole detail was `"`).
FAIL = re.compile(r"✗|\bTraceback\b|NOT logged|^\? (?:defer|delete|undo) failed")
# Headers that only announce an action and echo the task's name: nothing in
# them is dtd's own verdict, whatever the name says. (✓ is not here: a ✓
# summary can carry a real ✗ part.)
ANNOUNCE = re.compile(r"^(?:⏳|▶|⏭|↻|🗑|🤖|＋|⬆) ")
# Expected states and JM's own slips, not bugs.
NOT_A_BUG = re.compile(
    r"✗ cancel|invalid defer target|\(cancelled\)|Ix unreachable, claim kept"
    r"|\(did-fast exit \d+, no output\)|did-fast exit \d+; will retry"   # auto-retried
    r"|exited 130\b|1hcme\.py exited 1\b", re.I)
# The network was away, not a dtd bug (12-29 11:03: Straylight's tailscale
# watchdog was restarting Tailscale, which owns the system resolver, for 100s
# after a wake; one defer in that window became a bug report and an agent run).
# Same causes janus stopped noting for its polls on 12-24 (_NET_TRANSIENT in
# tools/tg/janus.py). Only the opening GET ("task id X fetch failed") and only
# urllib's connect-phase wrapper ("<urlopen error"): a status from Todoist, or
# a failure after the reschedule started, is still noted.
NET_BLIP = re.compile(
    r"\? defer failed.*\bfetch failed: <urlopen error [^>]*(?:"
    r"nodename nor servname|Name or service not known"
    r"|Temporary failure in name resolution|Network is (?:unreachable|down)"
    r"|No route to host|Connection refused|timed out)", re.I)
# The -1g / 0g form could not reach Ix at all, even after its own retries
# (tools/-1g/-1g-form.py _append_or_wait): the laptop was offline (12-29 12:27,
# a hotspot down for six minutes, two notes). The header keeps the ✗ and the
# path of the saved goals; only ssh's own no-network wordings, so a refusal
# from Ix (block header missing, a traceback) is still noted.
GOALS_OFFLINE = re.compile(
    r"g FAILED: build-order write \(ssh ix failed: (?:no answer in \d+s|ssh: (?:"
    r"Could not resolve hostname|connect to host \S+ port \d+: (?:"
    r"Network is (?:unreachable|down)|No route to host|Operation timed out)))", re.I)
# (pattern, class). First hit wins; group 1, when present, joins the context.
CLASSES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"✗ gave up (?:on (.*?) )?after \d+ retries(?:: (.*))?"), "✗ completion gave up after retries"),
    (re.compile(r"✗ edit form exited \d+:?\s*(.*)"), "✗ edit form exited"),
    (re.compile(r"✗ (\S+) exited (\d+)"), "✗ form exited"),
    (re.compile(r"✗ subtask failed:?\s*(.*)"), "✗ subtask failed"),
    (re.compile(r"✗ todo failed:?\s*(.*)"), "✗ todo failed"),
    (re.compile(r"✗ p1 failed for (\d+ task\(s\))"), "✗ p1 failed"),
    (re.compile(r"⚠ split:?\s*(.*NOT logged.*)"), "⚠ split NOT logged"),
    (re.compile(r"^\? defer failed[:\s]*(.*)"), "? defer failed"),
    (re.compile(r"^\? delete failed[:\s]*(.*)"), "? delete failed"),
    (re.compile(r"^\? undo failed[:\s]*(.*)"), "? undo failed"),
    (re.compile(r"✗ block delay failed\s*(.*)"), "✗ block delay failed"),
    (re.compile(r"✗ edit failed\s*(.*)"), "✗ edit failed"),
    # Keyed on the raw text, the 160-character key cut the saved-goals path
    # off at "/Users/mc"; as a class, the path stays whole in the context.
    (re.compile(r"✗ (-?\dg) FAILED: build-order write (.*)"), "✗ goals form: build-order write failed"),
]
_EXC = re.compile(r"\b(\w+(?:Error|Exception))\b")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def clean(text: str) -> str:
    return " ".join(_ANSI.sub("", text or "").split())


def is_error(text: str) -> bool:
    t = clean(text)
    if ANNOUNCE.match(t):
        return False
    return bool(FAIL.search(t)) and not (NOT_A_BUG.search(t) or NET_BLIP.search(t)
                                         or GOALS_OFFLINE.search(t))


def classify(text: str) -> tuple[str, str]:
    """(class, detail) for a failure text: the class is what the note is keyed
    on, the detail (task name, tool output) goes to the context."""
    t = clean(text)
    for rx, cls in CLASSES:
        m = rx.search(t)
        if m:
            detail = " ".join(g for g in m.groups() if g)
            if cls == "✗ form exited":                 # the form's name is part of the class
                return f"✗ form {m.group(1)} exited", f"rc {m.group(2)}"
            return cls, detail[:200]
    if "Traceback" in t:
        exc = _EXC.findall(t)
        return ("✗ traceback" + (f" {exc[-1]}" if exc else "")), t[-200:]
    return t[:160], ""


def last_action(dtd_id: str, now: float, events: Path = EVENTS) -> str:
    """"<verb> <ids>" of this dtd's newest action event, if recent."""
    if not dtd_id:
        return ""
    try:
        with open(events, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 65536))
            tail = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for ln in reversed(tail):
        p = ln.split("\t")
        if len(p) >= 4 and p[1] == dtd_id and p[2] == "action":
            try:
                if now - float(p[0]) > ACTION_WITHIN:
                    return ""
            except ValueError:
                return ""
            return " ".join(x for x in (p[3], p[4] if len(p) > 4 else "") if x)[:120]
    return ""


def last_stderr(dtd_id: str, now: float, tmp: Path = Path("/tmp")) -> str:
    if not dtd_id:
        return ""
    for name in (f"dtd-{dtd_id}.log.err", f"dtd-{dtd_id}.edit.err"):
        p = tmp / name
        try:
            if not p.is_file() or now - p.stat().st_mtime > STDERR_WITHIN:
                continue
            with open(p, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 4096))
                lines = [l for l in f.read().decode("utf-8", "replace").splitlines() if l.strip()]
        except OSError:
            continue
        if lines:
            return clean(lines[-1])[:160]
    return ""


def context(dtd_id: str, now: float, detail: str = "") -> str:
    parts = [detail] if detail else []
    act, err = last_action(dtd_id, now), last_stderr(dtd_id, now)
    if act:
        parts.append(f"last action: {act}")
    if err:
        parts.append(f"stderr: {err}")
    return "; ".join(parts)


def main(argv: list[str]) -> int:
    dtd_id = os.environ.get("DTD_ID", "")
    if len(argv) >= 2 and argv[0] == "--dtd-id":
        dtd_id, argv = argv[1], argv[2:]
    text = clean(" ".join(argv))
    if not is_error(text):
        return 0
    now = time.time()
    cls, detail = classify(text)
    notes = os.environ.get("DTD_ERROR_NOTES")
    error_notes.note(LABEL, cls, context(dtd_id, now, detail), now=now,
                     notes=Path(notes) if notes else None)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception:  # noqa: BLE001 - never surface in dtd
        sys.exit(0)
