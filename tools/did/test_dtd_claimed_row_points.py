#!/usr/bin/env python3
"""Regression (2026-12-29): a claimed row keeps its (N) [N] in a narrow pane.

JM: "These tasks are getting around the code that does the haiku shortener."
Rows a Claude session had claimed read 'ds + 😈 dtd: swipe animation acros… (15)·'
while unclaimed rows in the same pane kept both estimates. The list generator
truncated the name against cols - 7 BEFORE the claim prefix existed (spinner +
pane + 😈, pane + 🕐, pane + ✅, the running timer's 'Nm · 🧮'), so the row came
out wider than the pane by the width of that lead and fzf cut the tail, which
is where [points] sits.

Runs the real list-gen payload with HOME pointed at a temp dir whose
agent-claims store holds one working, one waiting and one done claim.
DTD_SH=<path> points the test at another copy of dtd.sh (used to show it
fails on the pre-fix script).
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
MONO = Path(os.environ.get("DTD_MONO") or HERE.parents[1])
DTD = Path(os.environ.get("DTD_SH") or HERE / "dtd.sh")
DAY = "2026-12-29"
WIDTHS = (40, 50, 70)


def _payload() -> str:
    lines = DTD.read_text().splitlines()
    i0 = next(i for i, l in enumerate(lines)
              if l.strip() == "cat > \"$DTD_LIST\" << 'LISTEOF'")
    ps = next(i for i in range(i0, len(lines))
              if lines[i].strip().startswith('python3 -c "'))
    pe = next(i for i in range(ps + 1, len(lines)) if lines[i].startswith('" "$1"'))
    return "\n".join(lines[ps + 1:pe])


def _dwidth(s: str) -> int:
    """Same rule as dtd.sh's _dwidth: Wide/Fullwidth 2 cells, combining 0."""
    return sum(0 if unicodedata.combining(c)
               else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def _task(tid, content, short=None):
    t = {"id": tid, "content": content, "labels": ["i447"], "due": DAY, "recurring": False}
    if short:
        t["short"] = short
    return t


# Names and Haiku shorts from the report; the tails are what each row must keep.
TASKS = [
    _task("W1", "dtd: swipe animation should travel all the way across (15) [2]",
          "dtd: swipe animation across screen (15) [2]"),
    _task("I1", "janus ios: can't edit the currently running entry (15) [2]",
          "janus ios: can't edit running entry (15) [2]"),
    _task("D1", "\U0001F608 dtd: fix web POST /api/where -> 500 (5) [2]"),
    _task("R1", "neon ledger: reconcile weekly strict cutover rows (20) [6]"),
    _task("N1", "Review draft: Sheshawar memo for the fund partners (5) [10]",
          "Review draft: Sheshawar memo for partners (5) [10]"),
    _task("N3", "short one (5) [1]"),
]
TAIL = {"W1": "(15) [2]", "I1": "(15) [2]", "D1": "(5) [2]", "R1": "(20) [6]"}
CLAIMS = {"W1": "working", "I1": "idle", "D1": "done"}
# cmux pane numbers: one digit on the working row, two on the waiting one.
PANES = {"s-W1": 4, "s-I1": 12}
# Unclaimed rows as the pre-fix generator printed them (row code included).
UNCLAIMED = {
    40: {"N1": "rd Review draft: Sheshaw… (5) [10]",
         "N3": "so short one             (5) [1]"},
    50: {"N1": "rd Review draft: Sheshawar memo fo… (5) [10]",
         "N3": "so short one                       (5) [1]"},
    70: {"N1": "rd Review draft: Sheshawar memo for partners          (5) [10]",
         "N3": "so short one                                           (5) [1]"},
}


def _rows(cols: int, timer_id: str = "") -> dict:
    """task id -> the visible row (ANSI stripped, row code kept) at `cols`."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        home = tmp / "home"
        claims = home / "vault/z_ibx/agent-claims"
        claims.mkdir(parents=True)
        (home / "i446-monorepo").symlink_to(MONO)
        now = int(time.time())
        for tid, state in CLAIMS.items():
            (claims / f"{tid}.json").write_text(json.dumps({"task_id": tid, "session": "s-" + tid}))
            (claims / f"{tid}.state").write_text(f"{state} {now}\n")
        (claims / "panes.json").write_text(json.dumps(PANES))
        state = home / ".local/state"
        (state / "jm").mkdir(parents=True)

        def w(name, text):
            (tmp / name).write_text(text)
            return str(tmp / name)
        args = [w("cache.json", json.dumps({"updated": DAY + "T10:00:00", "today": TASKS})),
                w("done.json", json.dumps({"date": DAY, "names": [], "ids": {}})),
                w("removed", ""), DAY, str(cols), w("skipped", ""),
                w("timer", f"x\t{now - 300}\t{timer_id}" if timer_id else ""), w("view", "")]
        (tmp / "removed.ids").write_text("")
        (tmp / "lg.py").write_text(_payload())
        env = {k: v for k, v in os.environ.items()
               if k not in ("DTD_EVENTS", "DTD_ID", "DTD_ORDER", "DTD_LIFECYCLE", "AGENT_CLAIMS_DIR")}
        env.update(HOME=str(home), XDG_STATE_HOME=str(state))
        r = subprocess.run([sys.executable, str(tmp / "lg.py"), *args],
                           capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        out = {}
        for line in r.stdout.splitlines():
            vis, tid = line.rsplit("\t", 1)
            out[tid] = re.sub(r"\x1b\[[0-9;]*m", "", vis)
        return out


@pytest.mark.parametrize("cols", WIDTHS)
def test_claimed_rows_keep_estimates_and_fit(cols):
    rows = _rows(cols, timer_id="R1")
    assert "4\U0001F608" in rows["W1"] and "12\U0001F550" in rows["I1"] and "✅" in rows["D1"], rows
    assert "m · \U0001F9EE" in rows["R1"], rows["R1"]
    # An unclaimed row cut by the fallback truncation is cols - 6 cells wide
    # with its row code; a top-tier row must not reach past that.
    budget = cols - 6
    for tid, tail in TAIL.items():
        row = rows[tid]
        assert row.endswith(tail), f"{tid} lost its estimates at {cols} cols: {row!r}"
        assert _dwidth(row) <= budget, f"{tid} is {_dwidth(row)} cells, budget {budget} at {cols} cols: {row!r}"


@pytest.mark.parametrize("cols", WIDTHS)
def test_unclaimed_rows_render_as_before(cols):
    rows = _rows(cols, timer_id="R1")
    for tid, want in UNCLAIMED[cols].items():
        assert rows[tid] == want, (cols, tid, rows[tid])


def test_wide_pane_claimed_row_is_not_truncated():
    """A row that fits is left alone: full short name, estimates in the column."""
    rows = _rows(120)
    assert "dtd: swipe animation across screen" in rows["W1"] and "…" not in rows["W1"]
    assert "janus ios: can't edit running entry" in rows["I1"] and "…" not in rows["I1"]
    assert _dwidth(rows["W1"]) == _dwidth(rows["I1"]) == _dwidth(rows["N3"]) == 120 - 3 - 8 + 3
