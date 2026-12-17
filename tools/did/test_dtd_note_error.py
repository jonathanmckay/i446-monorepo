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
