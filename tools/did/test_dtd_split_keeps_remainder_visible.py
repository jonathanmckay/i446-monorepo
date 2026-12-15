#!/usr/bin/env python3
"""Regression (2026-10-23): "when I went to split a task, after I was done it
does not appear in dtd (even though it's in the todo list)". split.sh's
optimistic background-write hide (2026-10-19) appended the task name to the
session's REMOVED list unconditionally, so a remainder kept on TODAY (same
name) was name-hidden for the rest of the session. The hide must fire only
when the task leaves today: closed (keep 0) or remainder due later.

Runs the real block, cut out of the split.sh heredoc in dtd.sh, under zsh."""
import datetime as dt
import re
import subprocess
from pathlib import Path

DTD = (Path(__file__).parent / "dtd.sh").read_text()
BODY = DTD.split("cat > \"$DTD_SPLIT\" << 'SPLITEOF'", 1)[1].split("\nSPLITEOF", 1)[0]
HIDE = re.search(r"(if \[\[ \"\$keep_rem\" == 0 .*?\nfi\n)", BODY, re.S).group(1)


def _run(tmp_path, keep, due):
    removed = tmp_path / "removed"
    removed.write_text("")
    script = f'clean="Get appraisal, buy units"; keep_rem="{keep}"; rem_due="{due}"; REMOVED="{removed}"\n' + HIDE
    subprocess.run(["zsh", "-c", script], check=True)
    return removed.read_text()


def test_remainder_kept_today_is_not_hidden(tmp_path):
    assert _run(tmp_path, "1", "") == ""
    assert _run(tmp_path, "1", dt.date.today().isoformat()) == ""


def test_closed_or_deferred_split_still_hides_at_once(tmp_path):
    assert _run(tmp_path, "0", "") == "get appraisal, buy units\n"
    tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    assert _run(tmp_path, "1", tomorrow) == "get appraisal, buy units\n"


def test_no_unconditional_name_hide_left_in_split():
    for line in BODY.splitlines():
        if ">> \"$REMOVED\"" in line:
            assert line.startswith("  "), f"unguarded REMOVED write: {line!r}"


def _run_id(tmp_path, keep, due):
    removed = tmp_path / "removed"
    removed.write_text("")
    ids = tmp_path / "removed.ids"
    ids.write_text("")
    script = (f'task_id="T42"; clean="300 fen"; keep_rem="{keep}"; rem_due="{due}"; '
              f'REMOVED="{removed}"\n' + HIDE)
    subprocess.run(["zsh", "-c", script], check=True)
    return removed.read_text(), ids.read_text()


def test_closed_split_hides_by_id_not_by_name(tmp_path):
    """Bug 2026-12-15: "I split a task and didn't leave the remainder, but
    then it took off both tasks of the same name". The hide named the task,
    and the list drops every row whose name starts with a REMOVED entry."""
    assert _run_id(tmp_path, "0", "") == ("", "T42\n")
    tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    assert _run_id(tmp_path, "1", tomorrow) == ("", "T42\n")
    assert _run_id(tmp_path, "1", "") == ("", "")


def test_split_writer_hides_and_ties_by_id():
    # the background writer must not re-add the name hide a moment later
    assert "f.write(clean.lower()" not in BODY
    assert "open(removed_file + '.ids', 'a')" in BODY
    # no remainder: the done name is tied to the closed task's own id
    assert "if keep_rem else tid" in BODY
    assert "if posthoc and keep_rem and (didfast_out or didfast_bonus):" not in BODY
