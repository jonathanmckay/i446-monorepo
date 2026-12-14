"""JM 2026-12-14, two requests:

1. "if I hit an error in janus, can you record the error in new-notes so I
   can figure out how to work around it?": a failure flash appends one line
   to new-notes, once an hour per message; ordinary flashes and test runs
   write nothing.
2. "can we make the project codes agnostic of case?": @HCB / @Xk87 resolve
   to the stored code, silently.
"""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load():
    spec = importlib.util.spec_from_file_location("janus_err_notes", HERE / "janus.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


J = _load()


def test_failure_flash_is_appended_to_new_notes_once(tmp_path, monkeypatch):
    notes = tmp_path / "new-notes.md"
    notes.write_text("note: header")            # no trailing newline
    monkeypatch.setattr(J, "ERROR_NOTES", notes)
    monkeypatch.setattr(J, "ERROR_NOTES_FORCE", True)
    monkeypatch.setattr(J, "_ERROR_NOTED", {})
    monkeypatch.setattr(J.HIST, "items", ["lunch @hcb 1200-1230"])
    monkeypatch.setattr(J.HIST, "added_at", J.time.monotonic())
    J.flash("RuntimeError: Toggl API -> 402 (resets in 2169s)")
    J.flash("RuntimeError: Toggl API -> 402 (resets in 1800s)")   # same error, other digits
    J.flash("stopped + logged")                                     # not a failure
    J.flash("write failed")
    lines = notes.read_text().splitlines()
    assert lines[0] == "note: header"
    assert len(lines) == 3, lines
    assert lines[1].startswith("janus error ") and "402 (resets in 2169s)" in lines[1]
    assert lines[1].endswith("(last typed: lunch @hcb 1200-1230)")
    assert "write failed" in lines[2]


def test_an_error_still_in_new_notes_is_not_written_again(tmp_path, monkeypatch):
    """12/14: a dead Outlook sign-in wrote the same line every hour, each
    blaming whatever had been typed last."""
    notes = tmp_path / "new-notes.md"
    notes.write_text("note: header\n")
    monkeypatch.setattr(J, "ERROR_NOTES", notes)
    monkeypatch.setattr(J, "ERROR_NOTES_FORCE", True)
    monkeypatch.setattr(J, "_ERROR_NOTED", {})
    monkeypatch.setattr(J.HIST, "items", ["1145-1200 unsure @infra"])
    monkeypatch.setattr(J.HIST, "added_at", J.time.monotonic() - 3600)   # typed an hour ago
    J.flash("outlook err: outlook fetch failed at 09:19")
    monkeypatch.setattr(J, "_ERROR_NOTED", {})          # an hour later, or after a restart
    J.flash("outlook err: outlook fetch failed at 10:19")
    lines = notes.read_text().splitlines()
    assert len(lines) == 2, lines
    assert "last typed" not in lines[1]                 # a background failure blames no command
    notes.write_text("note: header\n")                  # /notes cleared the inbox
    monkeypatch.setattr(J, "_ERROR_NOTED", {})
    J.flash("outlook err: outlook fetch failed at 11:19")
    assert len(notes.read_text().splitlines()) == 2


def test_nothing_is_written_outside_the_live_app(tmp_path, monkeypatch):
    notes = tmp_path / "new-notes.md"
    monkeypatch.setattr(J, "ERROR_NOTES", notes)
    monkeypatch.setattr(J, "_ERROR_NOTED", {})
    assert not J.HIST.persist and not J.ERROR_NOTES_FORCE
    J.flash("write failed")
    assert not notes.exists()


def test_project_codes_ignore_case():
    known = {"hcb", "xk87", "i9", "m5x2", "家"}
    assert J._fix_project_codes("run @HCB", known) == ("run @hcb", [], [])
    assert J._fix_project_codes("dinner @Xk87 1800-1830", known) == ("dinner @xk87 1800-1830", [], [])
    assert J._fix_project_codes("@I9", known) == ("@i9", [], [])
    assert J._fix_project_codes("call @家 @m5x2", known) == ("call @家 @m5x2", [], [])
    # a near miss in the wrong case is still fixed, and still reported
    assert J._fix_project_codes("sync @M5X", known) == ("sync @m5x2", [("M5X", "m5x2")], [])
