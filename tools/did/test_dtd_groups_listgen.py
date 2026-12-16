#!/usr/bin/env python3
"""Task groups in the terminal dtd list (2026-11-23, lib/dtd_groups.py).

A Todoist parent with one level of subtasks renders as ONE block: the outcome
row with a box, then its due inputs indented beneath it, densest first; an
input is hidden only on positive evidence that its parent is not due. Runs
the real list generator extracted from dtd.sh.
"""
import subprocess

import pytest
import tempfile
from pathlib import Path

from test_dtd_stable_render_order import (DTD_PATH, _ids_in_order, _listgen_payload,
                                          _run_listgen, _task)

TODAY = "2026-08-06"


@pytest.fixture(autouse=True)
def _expanded(tmp_path, monkeypatch):
    """The block-layout tests below read an EXPANDED group: outcome P is
    ctrl-o'd open. Collapsed rendering (2026-12-08) has its own tests, which
    rewrite this file. Each test gets its own files, never /tmp/dtd-x."""
    exp, heads = tmp_path / "expanded", tmp_path / "heads"
    exp.write_text("P\n")
    monkeypatch.setenv("DTD_EXPANDED", str(exp))
    monkeypatch.setenv("DTD_HEADS", str(heads))
    return exp, heads


def _child(task_id, content, parent="P", **stamps):
    t = _task(task_id, content)
    t.update(parent_id=parent, parent_due=TODAY, parent_content="purchase l912 [1360]",
             parent_recurring=False, parent_closed=False)
    t.update(stamps)
    return t


def _render(tasks):
    with tempfile.TemporaryDirectory() as d:
        out = _run_listgen(Path(d), {"updated": "t", "关键路径": [], "today": tasks})
    ids = {t["id"] for t in tasks}
    return out, [i for i in _ids_in_order(out) if i in ids]


BOX, ROBOT, BELL, CORNER = "\U0001F4E6", "\U0001F916", "\U0001F514", "\u2514"


def _row(out, task_id):
    return next(l for l in out.splitlines() if l.endswith("\t" + task_id))


def _all_ids(out):
    return _ids_in_order(out)


def test_group_is_one_block_outcome_then_inputs_densest_first():
    tasks = [_task("P", "purchase l912 (240) [1360]"),
             _child("A", "agree funding accounts (10) [30]"),
             _child("B", "send Ticor reply (5) [40]"),
             _child("C", "send broker withdrawal (15) [30]"),
             _task("X", "unrelated (5) [5]")]
    out, order = _render(tasks)
    i = order.index("P")
    assert order[i:i + 4] == ["P", "B", "A", "C"]            # contiguous, densest first
    assert BOX in _row(out, "P") and BOX not in _row(out, "X")
    for c in "ABC":
        assert CORNER in _row(out, c) and BOX not in _row(out, c)
    assert CORNER not in _row(out, "X")
    # estimates stay at the right edge on input rows (the box is two cells
    # wide, so only same-prefix rows are compared by length)
    ends = {len(_row(out, c).rsplit("\t", 1)[0]) for c in "BAC"}
    assert len(ends) == 1 and "(5) [40]" in _row(out, "B")


def test_lone_input_sits_under_its_boxed_outcome():
    out, order = _render([_task("P", "outcome (60) [100]"), _child("A", "only input (30) [30]")])
    assert order == ["P", "A"] and BOX in _row(out, "P") and CORNER in _row(out, "A")


def test_children_hidden_while_parent_is_due_later_or_closed():
    tasks = [_child("A", "x (5) [10]", parent="P1", parent_due="2026-08-20"),
             _child("B", "y (5) [10]", parent="P2", parent_closed=True),
             _task("X", "unrelated (5) [5]")]
    assert _render(tasks)[1] == ["X"]


def test_child_with_no_parent_stamps_still_shows():
    orphan = _task("A", "x (5) [10]")
    orphan["parent_id"] = "P"
    assert _render([orphan])[1] == ["A"]


def test_completed_input_leaves_the_rest_of_the_block():
    tasks = [_task("P", "outcome (240) [1360]"),
             _child("A", "funding (10) [30]"),
             _child("B", "ticor (5) [40]")]
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        out = _run_listgen(tmp, {"updated": "t", "关键路径": [], "today": tasks})
        assert [i for i in _ids_in_order(out) if i in "PAB"] == ["P", "B", "A"]
        (tmp / "removed.ids").write_text("B\n")      # B optimistically hidden
        r = subprocess.run(
            ["python3", str(tmp / "lg.py"), str(tmp / "cache.json"), str(tmp / "done.json"),
             str(tmp / "removed"), TODAY, "120", str(tmp / "skipped"), str(tmp / "timer"),
             str(tmp / "view"), str(tmp / "blockpick")], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert [i for i in _ids_in_order(r.stdout) if i in "PAB"] == ["P", "A"]


def test_recurring_parent_is_left_ungrouped():
    parent = _task("P", "weekly thing (30) [50]")
    parent["recurring"] = True
    tasks = [parent,
             _child("A", "x (5) [10]", parent_recurring=True),
             _child("B", "y (5) [20]", parent_recurring=True)]
    out, order = _render(tasks)
    assert sorted(order) == ["A", "B", "P"] and CORNER not in out and BOX not in out


def test_outcome_with_no_due_inputs_is_a_boxed_row():
    labelled = _task("L", "purchase l912 (240) [1360]")
    labelled["labels"] = ["m5x2", "grp"]
    hidden_kid = [_task("P", "outcome (60) [100]"), _child("A", "x (5) [10]", parent_closed=True)]
    out, order = _render([labelled, _task("X", "plain task (5) [5]")] + hidden_kid)
    assert sorted(order) == ["L", "P", "X"]
    assert BOX in _row(out, "L") and BOX in _row(out, "P") and BOX not in _row(out, "X")


def test_agent_input_is_dimmed_last_and_waiting_shows_a_bell():
    agent = _child("A", "agent drafts (5) [90]")
    agent["labels"] = ["i9", "agent"]
    out, order = _render([_task("P", "outcome (60) [100]"), agent, _child("B", "send it (5) [20]")])
    assert order == ["P", "B", "A"] and ROBOT in _row(out, "A") and CORNER in _row(out, "A")
    w = _task("W", "follow up Jesus on calls (10) [8]")
    w["labels"] = ["m5x2", "waiting"]
    out, order = _render([w])
    assert order == ["W"] and BELL in _row(out, "W")


def test_payload_stays_safe_inside_the_zsh_double_quoted_string():
    """The generator is the body of python3 -c "..." in zsh: a double quote or
    backtick in it truncates or executes. The file-based runs above do not go
    through zsh, so pin it here."""
    body = _listgen_payload()
    assert '"' not in body
    assert "`" not in body
    assert DTD_PATH.exists()


def test_inputs_follow_an_outcome_that_leaves_the_list_for_the_running_tier():
    """JM 2026-11-24: 'cl is on top but m1 is still in place like 50'. The
    running timer's row prints first; when that row is an outcome, its inputs
    print right under it instead of staying where the block ranked."""
    import test_dtd_running_highlight_by_id as rh
    day = "2026-07-19"

    def task(i, content, **kw):
        t = {"id": i, "content": content, "labels": ["i9"], "priority": 1,
             "due": day, "recurring": False}
        t.update(kw)
        return t

    kid = dict(parent_id="P", parent_due=day, parent_content="outcome (100) {60}",
               parent_recurring=False, parent_closed=False)
    cache = {"updated": "t", "today": [
        task("X", "dense unrelated (1) [90]"),
        task("Y", "another unrelated (1) [80]"),
        task("P", "outcome (100) {60}"),
        task("A", "day card 11.16 (30) [15]", **kid),
        task("B", "day card 11.03 (2) [15]", **kid)]}
    with tempfile.TemporaryDirectory() as d:
        idle = _ids_in_order(rh._run_listgen(Path(d), cache, ""))
    assert idle == ["X", "Y", "P", "B", "A"]                 # the block where P ranks
    with tempfile.TemporaryDirectory() as d:
        out = rh._run_listgen(Path(d), cache, f"outcome\t{9999999999}\tP")
    assert _ids_in_order(out) == ["P", "B", "A", "X", "Y"]   # the block moved as one
    assert CORNER in _row(out, "A") and CORNER in _row(out, "B")


def test_ticked_input_lowers_parent_at_once():
    """2026-12-03: the parent kept its old [N] ~10s after an input was ticked,
    until did-fast's rewrite reached the cache. done.sh notes the id in
    removed.paid; the generator shows the parent lowered on the next reload."""
    import json, sys
    tasks = [_task("P", "purchase l912 (240) [1360]"), _child("A", "send Ticor reply (5) [40]")]
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _w = lambda n, t: ((tmp / n).write_text(t), str(tmp / n))[1]
        cache = _w("cache.json", json.dumps({"updated": "t", "关键路径": [], "today": tasks}))
        done = _w("done.json", json.dumps({"date": TODAY, "names": [], "ids": {}}))
        removed = _w("removed", "")
        (tmp / "removed.ids").write_text("A\n")
        (tmp / "removed.paid").write_text("A\n")
        args = [_w(n, "") for n in ("skipped", "timer", "view", "blockpick")]
        payload = tmp / "lg.py"
        payload.write_text(_listgen_payload())
        r = subprocess.run([sys.executable, str(payload), cache, done, removed, TODAY, "120",
                            *args], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        row = _row(r.stdout, "P")
        assert "[1320]" in row and "[1360]" not in row
        assert "A" not in _ids_in_order(r.stdout)


# ---------------------------------------------------------------------------
# Collapsed by default (JM 2026-12-08): the 📦 row alone, with its subtask
# count after the name and the block's overall time and value; ctrl-o opens it
# ---------------------------------------------------------------------------

def test_collapsed_outcome_hides_inputs_and_shows_count_and_rollup(_expanded):
    exp, heads = _expanded
    exp.write_text("")
    tasks = [_task("P", "Spokane trip prep (15) [294]"),
             _child("A", "book childcare (20) [40]"),
             _child("B", "book reservations (20) [25]"),
             _child("C", "find who is in town (15) [20]"),
             _task("X", "unrelated (5) [5]")]
    out, order = _render(tasks)
    assert order == ["P", "X"] or order == ["X", "P"]
    row = _row(out, "P")
    assert BOX in row
    assert "Spokane trip prep 3" in row
    assert "(55)" in row and "[294]" in row and "(15)" not in row
    assert heads.read_text().split() == ["P"]


def test_rollup_points_take_the_inputs_when_they_sum_higher(_expanded):
    exp, _ = _expanded
    exp.write_text("")
    tasks = [_task("P", "watch v2 (50) [0]"),
             _child("A", "prayer complication (20) [2]"),
             _child("B", "inbox counters (20) [2]")]
    out, order = _render(tasks)
    assert order == ["P"]
    row = _row(out, "P")
    assert "watch v2 2" in row and "(50)" in row and "[4]" in row


def test_expanded_outcome_keeps_its_count_and_shows_inputs(_expanded):
    tasks = [_task("P", "purchase l912 (240) [1360]"),
             _child("A", "agree funding accounts (10) [30]")]
    out, order = _render(tasks)
    assert order == ["P", "A"]
    assert "purchase l912 1" in _row(out, "P")


def test_plain_task_shows_no_count(_expanded):
    out, _ = _render([_task("X", "unrelated (5) [5]")])
    assert "unrelated (5)" in _row(out, "X") or "unrelated" in _row(out, "X")
    assert " 0 " not in _row(out, "X")


def test_pinned_goal_shows_in_its_tier_and_under_its_outcome():
    """JM 2026-12-16: a #-1g block goal filed under an outcome is listed twice,
    once in the goal tier and once as an input of the expanded block."""
    goal = _child("G", "realtalk asha {10}")
    goal["labels"] = ["#-1g", "i9"]
    tasks = [_task("P", "get revenue aligned (90) [130]"), _child("C", "write the doc (5) [45]"), goal]
    out, _ = _render(tasks)
    ids = [i for i in _all_ids(out) if i in ("P", "C", "G")]
    assert ids.count("G") == 2 and ids.count("P") == 1 and ids.count("C") == 1
    assert ids.index("G") < ids.index("P"), "the goal keeps its tier above the block"
    assert ids[ids.index("P") + 1:] == ["C", "G"] or ids[ids.index("P") + 1:] == ["G", "C"]
    rows = [l for l in out.splitlines() if l.endswith("\tG")]
    assert all(CORNER in l for l in rows) and len(rows) == 2, "both rows wear the corner"
    assert sum(("  " + CORNER) in l for l in rows) == 1, "only the block copy is indented"
    assert "get revenue aligned 2 " in _row(out, "P")

