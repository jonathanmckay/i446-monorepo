#!/usr/bin/env python3
"""ontime — the one-question form on the daily `ontime` card.

JM 2026-12-12: "Kids dressed and ready on-time ... a survey after whether they
were ontime or not, if ontime [20], if not [15]".

The card is worth 15. 0n!AM (`ontime`) holds 分 and sums into 0分!X with the
other xk columns (0n!AZ = SUM(AJ:AO)), so the cell is the credit: did-fast
writes 15 on a bare completion (POINT_0N_DEFAULT) and whatever number follows
the name otherwise. This form only chooses the number:

    yes -> did-fast "ontime 20"      no -> did-fast "ontime 15"

and did-fast sets the cell and closes the card, as for any 0n habit.

    ontime.py                  ask on the tty (y / n, Esc cancels), save detached
    ontime.py --answer yes|no  no prompt (phone form, tests of the CLI)
    ontime.py --dry-run ...    print the did-fast call, write nothing

Opened when the card is marked DONE, never on Enter (JM 2026-12-16: "only pop
the survey when it's done"): terminal dtd's alt-enter (dtd.sh DONE_ROUTER; Enter
just starts the timer) and the phone's done swipe (tools/dtd/dtd_forms.py). Under dtd the save runs in a detached child so the
list comes back at once; the result lands in dtd's status line.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "lib"))
import dtd_hide  # noqa: E402  optimistic dtd row-hide for the card the save closes
import form_detach  # noqa: E402  dtd status line + detached child

DID_FAST = ROOT / "tools" / "did" / "did-fast.py"
LOG = Path.home() / ".cache" / "jm" / "ontime.log"
HABIT = "ontime"
QUESTION = "Kids dressed and ready on time?"
POINTS = {"yes": 20, "no": 15}
_YES = {"y", "yes", "1", "true", "on time", "ontime"}
_NO = {"n", "no", "0", "false", "late"}


def parse_answer(raw: str) -> str | None:
    """'yes' / 'no' for anything that reads as one, else None."""
    s = (raw or "").strip().lower()
    return "yes" if s in _YES else "no" if s in _NO else None


def did_fast_args(answer: str, task_id: str | None = None) -> list[str]:
    args = ["/usr/bin/python3", str(DID_FAST)]
    if task_id:
        args += ["--task-id", str(task_id)]
    return args + ["%s %d" % (HABIT, POINTS[answer])]


def ask() -> str | None:
    """One keypress on the tty: y / n, or None for Esc / q / Ctrl-C."""
    import termios
    import tty
    sys.stdout.write("\033[2J\033[H\n  %s\n\n  [y] on time  +%d      [n] late  +%d      [Esc] cancel\n\n  > "
                     % (QUESTION, POINTS["yes"], POINTS["no"]))
    sys.stdout.flush()
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        while True:
            ch = sys.stdin.read(1)
            if ch in ("y", "Y"):
                return "yes"
            if ch in ("n", "N"):
                return "no"
            if ch in ("\x1b", "q", "Q", "\x03", "\x04", ""):
                return None
    except KeyboardInterrupt:
        return None
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def save(answer: str, task_id: str | None, report: bool = False) -> int:
    """Run did-fast; 0 when it wrote the cell. An unconfirmed close puts the
    card's dtd row back."""
    def say(msg: str) -> None:
        print(msg, flush=True)
        if report:
            form_detach.announce(msg)

    env = dict(os.environ)
    if task_id:
        env["JMSOURCE_TASK"] = str(task_id)
    try:
        proc = subprocess.run(did_fast_args(answer, task_id), capture_output=True,
                              text=True, timeout=130, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        dtd_hide.unhide_card(task_id)
        say("✗ ontime not saved: %s" % (" ".join(str(e).split())[:120] or type(e).__name__))
        return 1
    out = proc.stdout or ""
    brace = out.find("{")
    closed = dtd_hide.did_fast_closed(out[brace:] if brace >= 0 else "")
    if not closed:
        dtd_hide.unhide_card(task_id)
    if proc.returncode != 0:
        tail = [l for l in (proc.stderr or out).splitlines() if l.strip()]
        say("✗ ontime not saved: %s" % (tail[-1][:160] if tail else "did-fast exit %d" % proc.returncode))
        return 1
    say("✓ ontime %s: +%d%s" % ("on time" if answer == "yes" else "late", POINTS[answer],
                               "" if closed else " (card not closed)"))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--answer", help="yes | no (skips the prompt)")
    p.add_argument("--task-id", default=os.environ.get("DTD_TASK_ID") or None)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--report-hdr", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args(argv)

    if a.answer is not None:
        answer = parse_answer(a.answer)
        if answer is None:
            print("✗ ontime: --answer must be yes or no", file=sys.stderr)
            return 2
    else:
        if not sys.stdin.isatty():
            print("✗ ontime: no tty; pass --answer yes|no", file=sys.stderr)
            return 2
        answer = ask()
        if answer is None:
            form_detach.hdr("ontime: cancelled, nothing written", poke=False)
            return 0

    if a.dry_run:
        print(" ".join(did_fast_args(answer, a.task_id)))
        return 0

    # Prompted under dtd: hide the row and save in a detached child, so fzf
    # gets the screen back now and the child reports in the status line.
    if a.answer is None and form_detach.in_dtd():
        hid = dtd_hide.hide_card(a.task_id)
        argv2 = [sys.executable, str(Path(__file__).resolve()), "--answer", answer, "--report-hdr"]
        if a.task_id:
            argv2 += ["--task-id", a.task_id]
        try:
            form_detach.spawn_detached(argv2, LOG)
            form_detach.hdr("⏳ ontime %s: saving …" % ("on time" if answer == "yes" else "late"),
                            poke=False)
            return 0
        except OSError:
            if hid:
                dtd_hide.unhide_card(a.task_id)
    return save(answer, a.task_id, report=a.report_hdr)


if __name__ == "__main__":
    sys.exit(main())
