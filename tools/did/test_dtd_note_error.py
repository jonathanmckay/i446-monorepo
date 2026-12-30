"""JM 2026-12-17: "can we make it so that dtd send error logs to new-notes so
that they get automatically triaged and fixed?" The helper decides what is an
error, keys it on a stable class, and writes one line."""
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("dtd_note_error", HERE / "dtd_note_error.py")
ne = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ne)


def test_what_counts_as_an_error():
    for t in ["✗ edit form exited 1: KeyError: 'due'", "✗ gave up on call mom after 3 retries",
              "✗ todo failed: HTTP 500", "⚠ split: 30 of 60 NOT logged", "? undo failed",
              "? delete failed (HTTP 502)", "Traceback (most recent call last): File x KeyError: 'id'",
              "\x1b[33m✗ p1 failed for 3 task(s) — will revert on next refresh\x1b[0m"]:
        assert ne.is_error(t), t
    for t in ["✓ 12 [340]", "✗ cancel", "✗ invalid defer target: xx (cancelled)",
              "moved 3 · ✗ 2 not moved: Ix unreachable, claim kept",
              "✗ call mom (did-fast exit 1, no output)",      # auto-retried; only the give-up counts
              "✗ 1hcme.py exited 1", "✗ 1s-survey.py exited 130", "? call mom (restored to list)", ""]:
        assert not ne.is_error(t), t


def test_class_is_stable_and_the_task_name_is_context():
    a = ne.classify("✗ gave up on call mom after 3 retries")
    b = ne.classify("✗ gave up after 2 retries: file the taxes (30) [30]")
    assert a[0] == b[0] == "✗ completion gave up after retries"
    assert a[1] == "call mom" and b[1].startswith("file the taxes")
    assert ne.classify("✗ edit form exited 1: KeyError: 'due'") == ("✗ edit form exited", "KeyError: 'due'")
    assert ne.classify("✗ 1s-survey.py exited 1") == ("✗ form 1s-survey.py exited", "rc 1")
    assert ne.classify("Traceback (most recent call last): x KeyError: 'id'")[0] == "✗ traceback KeyError"


def test_context_reads_this_dtds_recent_action_only(tmp_path):
    ev, now = tmp_path / "ev.tsv", time.time()
    ev.write_text(f"{now - 500}\tA\taction\tdone\t6old\t\n{now - 5}\tB\taction\tdefer\t6other\t\n"
                  f"{now - 3}\tA\toutcome\tfail\t6x\t\n{now - 10}\tA\taction\tenter\t6j4r\tname\n")
    assert ne.last_action("A", now, ev) == "enter 6j4r"
    assert ne.last_action("A", now + 600, ev) == "" and ne.last_action("", now, ev) == ""


def test_cli_writes_one_line_to_the_given_notes_file(tmp_path):
    notes = tmp_path / "new-notes.md"
    notes.write_text("note: header\n")
    env = dict(os.environ, DTD_ERROR_NOTES=str(notes), XDG_STATE_HOME=str(tmp_path / "state"),
               DTD_EVENTS=str(tmp_path / "none.tsv"))
    run = lambda *a: subprocess.run([sys.executable, str(HERE / "dtd_note_error.py"), *a], env=env, timeout=20)  # noqa: E731
    assert run("--dtd-id", "T1", "✗ gave up on call mom after 3 retries").returncode == 0
    run("--dtd-id", "T1", "✗ gave up on file the taxes after 3 retries")     # same class: no second line
    run("--dtd-id", "T1", "✗ cancel")
    run("--dtd-id", "T1", "✓ 3 [40]")
    lines = notes.read_text().splitlines()
    assert len(lines) == 2, lines
    assert lines[1].startswith("dtd error ") and lines[1].endswith(": ✗ completion gave up after retries  (call mom)")


_DNS = ("? defer failed: xk26 (restored to list) — task id 6h7FMGjMGMRXXrmw fetch failed: "
        "<urlopen error [Errno 8] nodename nor servname provided, or not known>")


def test_a_defer_that_never_reached_todoist_is_not_a_bug():
    """12-29 11:03: Tailscale (the system resolver) was mid-restart; the defer
    failed on DNS after its retries, the task went back on the list, and the
    line dtd filed in new-notes cost an agent run to find no bug."""
    for cause in ["[Errno 8] nodename nor servname provided, or not known",
                  "[Errno -2] Name or service not known", "[Errno 51] Network is unreachable",
                  "[Errno 65] No route to host", "[Errno 61] Connection refused", "timed out"]:
        t = f"? defer failed: xk26 (restored to list) — task id 6h7F fetch failed: <urlopen error {cause}>"
        assert not ne.is_error(t), t
    assert not ne.is_error("\x1b[33m" + _DNS + "\x1b[0m")
    # Todoist answered, or the failure came after the reschedule began: still a report.
    for t in ["? defer failed: xk26 (restored to list) — task id 6h7F fetch failed: HTTP Error 500: Internal Server Error",
              "? defer failed: xk26 (restored to list) — task id 6h7F not found",
              "? defer failed: xk26 (restored to list) — <urlopen error [Errno 8] nodename nor servname provided, or not known>",
              "? defer failed: xk26 (restored to list) — The read operation timed out",
              "? defer failed: xk26 (restored to list)",
              "? delete failed (<urlopen error [Errno 8] nodename nor servname provided, or not known>)"]:
        assert ne.is_error(t), t


def test_cli_writes_nothing_for_a_dns_failed_defer(tmp_path):
    notes = tmp_path / "new-notes.md"
    notes.write_text("note: header\n")
    env = dict(os.environ, DTD_ERROR_NOTES=str(notes), XDG_STATE_HOME=str(tmp_path / "state"),
               DTD_EVENTS=str(tmp_path / "none.tsv"))
    run = lambda *a: subprocess.run([sys.executable, str(HERE / "dtd_note_error.py"), *a], env=env, timeout=20)  # noqa: E731
    assert run("--dtd-id", "T1", _DNS).returncode == 0
    assert notes.read_text() == "note: header\n"
    run("--dtd-id", "T1", _DNS.replace("<urlopen error [Errno 8] nodename nor servname provided, or not known>",
                                       "HTTP Error 500: Internal Server Error"))
    lines = notes.read_text().splitlines()
    assert len(lines) == 2 and ": ? defer failed  (" in lines[1], lines


_CARD = '😈 dtd: fix "? defer failed"'


def test_a_task_named_after_an_error_is_not_that_error():
    """12-29 12:12: JM pressed done on the card 😈 dtd: fix "? defer failed".
    The header "⏳ completing: <name>" was filed as `dtd error 12-29 12:12:
    ? defer failed  ("; last action: done 6jH37r7fW7mvjGW6)`: no defer had
    run, and the detail was the name's closing quote."""
    for t in [f"⏳ completing: {_CARD}", f"✓ {_CARD} → done ✓", f"▶ Started: {_CARD} → i447",
              f"⏭ {_CARD} → 01-02", f"⏳ deferring (3d): {_CARD}", f"🗑 deleting: {_CARD}",
              "⏳ completing: fix ✗ gave up after 3 retries", "🤖 agent → fix the Traceback in dtd (cmux)",
              "\x1b[33m⏳ completing: " + _CARD + "\x1b[0m"]:
        assert not ne.is_error(t), t
    # dtd's own verdicts on that same card are still errors, and say which task.
    for t in [f"? defer failed: {_CARD} (restored to list) — task id 6jH3 not found",
              f"✗ gave up on {_CARD} after 3 retries", f"? delete failed (HTTP 502): {_CARD} (restored to list)"]:
        assert ne.is_error(t), t
    assert ne.classify(f"? defer failed: {_CARD} (restored to list) — task id 6jH3 not found") == (
        "? defer failed", f"{_CARD} (restored to list) — task id 6jH3 not found")


def test_cli_writes_nothing_when_done_is_pressed_on_that_card(tmp_path):
    notes, ev = tmp_path / "new-notes.md", tmp_path / "ev.tsv"
    notes.write_text("note: header\n")
    ev.write_text(f"{time.time() - 0.1}\tT1\taction\tdone\t6jH37r7fW7mvjGW6\t\n")
    env = dict(os.environ, DTD_ERROR_NOTES=str(notes), XDG_STATE_HOME=str(tmp_path / "state"), DTD_EVENTS=str(ev))
    run = lambda *a: subprocess.run([sys.executable, str(HERE / "dtd_note_error.py"), *a], env=env, timeout=20)  # noqa: E731
    run("--dtd-id", "T1", f"⏳ completing: {_CARD}")
    run("--dtd-id", "T1", f"✓ {_CARD} → done ✓")
    assert notes.read_text() == "note: header\n"
    run("--dtd-id", "T1", f"? defer failed: {_CARD} (restored to list) — task id 6jH3 not found")
    lines = notes.read_text().splitlines()
    assert len(lines) == 2 and f": ? defer failed  ({_CARD} (restored to list) — task id 6jH3 not found; last action: done" in lines[1], lines


_GOALS = ("✗ 0g FAILED: build-order write (ssh ix failed: ssh: Could not resolve hostname ix.local: "
          "nodename nor servname provided, or not known; still unreachable after 30 min); "
          "goals saved to /Users/mckay/.cache/1g-form-recovery/2026-12-29T12:27:55.json")


def test_goals_form_offline_is_not_a_bug_and_a_refusal_keeps_its_path():
    """12-29 12:27/12:28: the hotspot was down, both goal forms could not ssh
    to Ix, and two notes were filed with the recovery path cut at /Users/mc."""
    assert not ne.is_error(_GOALS) and not ne.is_error(_GOALS.replace("0g", "-1g"))
    assert not ne.is_error("⏳ 0g: Ix unreachable, 1 goal(s) not written yet; retrying for 30 min, kept in /x/y.json")
    assert not ne.is_error("✗ -1g FAILED: build-order write (ssh ix failed: ssh: connect to host ix.local port 22: "
                           "No route to host); goals saved to /x/y.json")
    refused = "✗ -1g FAILED: build-order write (no '未' block header in build-order.md); goals saved to /Users/mckay/.cache/1g-form-recovery/a.json"
    assert ne.is_error(refused)
    assert ne.is_error("✗ 0g FAILED: build-order write (ssh ix failed: Permission denied (publickey)); goals saved to /x/y.json")
    cls, detail = ne.classify(refused)
    assert cls == "✗ goals form: build-order write failed"
    assert detail.endswith("goals saved to /Users/mckay/.cache/1g-form-recovery/a.json")
