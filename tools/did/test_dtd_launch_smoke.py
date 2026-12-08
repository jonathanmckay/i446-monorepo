#!/usr/bin/env python3
"""Launch smoke test: dtd.sh must actually come up and every action script it
generates must be non-empty and parse.

Why (2026-09-24): dtd.sh is a script GENERATOR -- it writes ~18 zsh action
scripts to /tmp via heredocs at startup, and fzf binds keys to those files.
A typo inside an unquoted heredoc (that day: backticks in a comment, which
zsh ran as command substitution) makes the write fail, leaves the file at
0 bytes and dtd never reaches fzf. `zsh -n dtd.sh` cannot catch it: it
parses the outer file and never expands heredoc bodies. Only a real launch
does, so this test sources dtd.sh in a pty, waits for the scripts to appear
and checks them WHILE dtd is alive (it rm -f's them on exit).

Integration test: needs zsh + fzf on PATH and dtd's cache to exist. Skips
cleanly when they do not, never silently passes.
"""
import glob
import re
import os
import pty
import select
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Optional

import pytest

_HERE = Path(__file__).resolve().parent
DTD = _HERE / "dtd.sh"

# Every heredoc-generated action script dtd.sh writes (basename suffixes).
EXPECTED = {
    "agent", "blockapply", "blockarm", "defer", "delete", "domainsearch",
    "done-hide", "done-router", "done", "edit", "enter", "list", "refresh",
    "skip", "split", "start", "undo", "view-toggle", "pickenter", "back", "form",
}


def _wait_for(pattern_fn, timeout: float):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = pattern_fn()
        if v:
            return v
        time.sleep(0.1)
    return None


OUT = bytearray()  # everything dtd painted this run, shown on failure


def _drain(fd, seconds: float):
    """Read pty output (keeping it for diagnostics) so the child never blocks
    on a full buffer."""
    end = time.time() + seconds
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.1)
        if not r:
            continue
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            return
        if not chunk:
            return
        OUT.extend(chunk)


def _tail() -> str:
    return "dtd output tail:\n" + bytes(OUT[-1500:]).decode("utf-8", "replace")


def _reap(pid: int, fd: int, timeout: float) -> bool:
    """Poll waitpid(WNOHANG) while draining the pty; True once the child is gone."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if os.waitpid(pid, os.WNOHANG) != (0, 0):
                return True
        except ChildProcessError:
            return True
        _drain(fd, 0.1)
    return False


@pytest.mark.skipif(shutil.which("fzf") is None or shutil.which("zsh") is None,
                    reason="needs zsh + fzf on PATH")
def test_dtd_launches_and_generates_every_action_script():
    before = set(glob.glob("/tmp/dtd-*.start.sh"))
    pid, fd = pty.fork()
    if pid == 0:  # pragma: no cover - child
        os.execvp("zsh", ["zsh", "-c", f"source {DTD}"])
    stem = None
    try:
        new = None
        for _ in range(100):
            _drain(fd, 0.1)
            new = set(glob.glob("/tmp/dtd-*.start.sh")) - before
            if new:
                break
        assert new, "dtd never wrote its start.sh -- launch failed before script generation\n" + _tail()
        stem = sorted(new)[0][: -len(".start.sh")]
        # fzf publishes its --listen port on its start binding; once that file
        # is non-empty every heredoc above the fzf call has been written.
        up = False
        for _ in range(250):
            _drain(fd, 0.1)
            if os.path.exists(stem + ".port") and os.path.getsize(stem + ".port") > 0:
                up = True
                break
        if not up:
            empties = sorted(os.path.basename(f) for f in glob.glob(stem + ".*.sh") if os.path.getsize(f) == 0)
            pytest.fail("fzf never came up (no .port file) -- dtd launch failed. "
                        f"0-byte action scripts (a heredoc write failed): {empties}\n" + _tail())
        found = {}
        for path in glob.glob(stem + ".*.sh"):
            name = os.path.basename(path)[len(os.path.basename(stem)) + 1 : -3]
            found[name] = path
        missing = EXPECTED - set(found)
        assert not missing, f"action scripts never generated: {sorted(missing)}"
        empty = [n for n, p in found.items() if os.path.getsize(p) == 0]
        assert not empty, f"0-byte action scripts (heredoc write failed): {sorted(empty)}"
        bad = []
        for n, p in found.items():
            r = subprocess.run(["zsh", "-n", p], capture_output=True, text=True)
            if r.returncode != 0:
                bad.append(f"{n}: {r.stderr.strip()}")
        assert not bad, "generated scripts fail zsh -n:\n" + "\n".join(bad)
        # DTD_WARM=1 must make every script exit 0 at line 2, before any side
        # effect: dtd execs each one that way at launch so Defender's
        # first-exec scan happens in the background, not on the first keypress.
        slow = []
        for _ in range(60):   # the two warm lanes finish in ~2-3 s; marker = done
            if os.path.exists(stem + ".warm"):
                break
            _drain(fd, 0.25)
        else:
            pytest.fail("dtd's warm-up never wrote its done marker (.warm)")
        for n, p in found.items():
            t0 = time.time()
            r = subprocess.run([p], env=dict(os.environ, DTD_WARM="1"), capture_output=True, text=True,
                               stdin=subprocess.DEVNULL, timeout=10)
            if r.returncode != 0 or r.stdout or r.stderr:
                bad.append(f"{n}: rc={r.returncode} out={r.stdout[:60]!r} err={r.stderr[:60]!r}")
            if time.time() - t0 > 0.1:
                slow.append(n)   # the launch-time warm loop should already have paid the scan
        assert not bad, "DTD_WARM=1 did not short-circuit:\n" + "\n".join(bad)
        assert not slow, f"scripts still slow to exec after dtd's own warm-up (scan not pre-paid?): {slow}"
        _check_usage_event_hooks(found, stem)
    finally:
        # Exit the way a user does (ESC aborts fzf, dtd's loop breaks and it
        # rm -f's its own files). Always keep draining the pty while waiting:
        # a child blocked on a full pty output buffer can never finish exiting,
        # and a bare waitpid() then hangs forever (first draft did exactly that).
        try:
            os.write(fd, b"\x1b")
        except OSError:
            pass
        if not _reap(pid, fd, 4.0):
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(os.getpgid(pid), sig)
                except (OSError, ProcessLookupError):
                    pass
                if _reap(pid, fd, 2.0):
                    break
        os.close(fd)
        if stem:  # never leave this session's files behind, whatever exit path ran
            for leftover in glob.glob(stem + ".*"):
                try:
                    os.remove(leftover)
                except OSError:
                    pass


# Usage-event hooks (2026-10-10): each action script's first command appends
# one TSV line to $DTD_EVENTS. Run ONLY that hook line (never the handler body,
# which would touch real Todoist tasks), redirected to a temp file.
HOOKS = [  # (script, args, key, ids, extra); None = no line expected
    ("done-router", ["ID1"], "done", "ID1", ""),
    ("pickenter", ["ID1", "my q"], "enter", "ID1", "my q"),
    ("start", ["ID1"], "start", "ID1", ""),
    ("defer", ["A", "B"], "defer", "A,B", ""),
    ("blockarm", ["A", "B"], "arm:delay", "A,B", ""),
    ("blockapply", ["BLOCK:戌"], "apply", None, "戌"),
    ("edit", ["ID1"], "edit", "ID1", ""),
    ("bump", ["A", "B"], "bump", "A,B", ""),
    ("delete", ["ID1"], "delete", "ID1", ""),
    ("undo", [], "undo", "", ""),
    ("refresh", [], "refresh", "", ""),
    ("back", ["q"], "back", "", "q"),
    ("split", ["ID1"], "split", "ID1", ""),
    ("agent", ["ID1"], "agent", "ID1", ""),
    ("form", ["ID1", "/x/0s.py"], "form", "ID1", "0s.py"),
]


def _check_usage_event_hooks(found, stem):
    import tempfile
    sid = os.path.basename(stem)[len("dtd-"):]
    real = os.path.expanduser("~/.local/state/jm/dtd-events.tsv")
    problems = []
    for name, args, key, ids, extra in HOOKS + [("delete", ["A", "B"], None, None, None)]:
        lines = [l for l in Path(found[name]).read_text().splitlines()
                 if "action" in l and "dtd-events.tsv" in l]
        if len(lines) != 1:
            problems.append(f"{name}: expected one hook line, found {len(lines)}")
            continue
        with tempfile.NamedTemporaryFile("r", suffix=".tsv") as tf:
            hook = lines[0].replace(real, tf.name)
            subprocess.run(["zsh", "-c", hook, name, *args], capture_output=True, text=True, timeout=5)
            rows = [r.split("\t") for r in Path(tf.name).read_text().splitlines()]
        if key is None:
            if rows:
                problems.append(f"{name} {args}: multi-select parent must not log, got {rows}")
            continue
        if len(rows) != 1 or len(rows[0]) != 6:
            problems.append(f"{name}: malformed event rows {rows}")
            continue
        ts, rsid, ev, rkey, rids, rextra = rows[0]
        float(ts)
        want = (sid, "action", key, extra) + (() if ids is None else (ids,))
        got = (rsid, ev, rkey, rextra) + (() if ids is None else (rids,))
        if got != want:
            problems.append(f"{name}: got {got}, want {want}")
    assert not problems, "usage-event hooks:\n" + "\n".join(problems)
    assert os.path.exists(stem + ".lastrender"), "list generator never wrote a render event"


def test_every_generated_script_has_the_warm_guard_on_line_two():
    src = DTD.read_text()
    starts = re.findall(r'^cat > "\$DTD_[A-Z_]*" <<\s*\'?[A-Z]*EOF\'?\n#!/bin/zsh\n(.*)$', src, re.M)
    assert len(starts) == 27, len(starts)   # +1: unstart.sh (2026-11-15); +1 subarm.sh (2026-12-06); +1 ctrlo.sh (2026-12-08)
    for line in starts:
        assert line.startswith('[[ -n "') and 'DTD_WARM:-}" ]] && exit 0' in line, line
    assert 'DTD_WARM=1 "$_s" </dev/null' in src
