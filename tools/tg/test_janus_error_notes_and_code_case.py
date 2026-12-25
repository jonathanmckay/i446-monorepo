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


def test_one_full_disk_is_one_line_whatever_the_call_site(tmp_path, monkeypatch):
    """12/19: Straylight's disk filled and each fetch that tripped on it
    (toggl today, toggl current, gcal) wrote its own inbox line."""
    notes = tmp_path / "new-notes.md"
    notes.write_text("note: header\n")
    monkeypatch.setattr(J, "ERROR_NOTES", notes)
    monkeypatch.setattr(J, "ERROR_NOTES_FORCE", True)
    monkeypatch.setattr(J, "_ERROR_NOTED", {})
    monkeypatch.setattr(J.HIST, "added_at", float("-inf"))
    J.flash("toggl today err: [Errno 28] No space left on device")
    J.flash("toggl current err: [Errno 28] No space left on device")
    J.flash("gcal err: [Errno 28] No space left on device: '/Users/mckay/.cache/janus/gcal-2026-12-19.json'")
    J.flash("toggl today err: <urlopen error [Errno 53] Software caused connection abort>")
    lines = notes.read_text().splitlines()
    assert len(lines) == 3, lines
    assert "toggl today err: [Errno 28]" in lines[1]
    assert "Errno 53" in lines[2]            # a different failure is still its own line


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


# ── 12/14: a waiting Microsoft sign-in is a state that needs JM, not a crash ──

SIGNIN = ("outlook fetch failed: not calling calendar/ListCalendarView: a Microsoft sign-in tab is "
          "already waiting in a browser (https://login.microsoftonline.com/72f988bf/oauth2/v2.0/authorize?"
          "client_id=abc&state=%s...) - finish that sign-in instead of opening another")


def _notes(tmp_path, monkeypatch, text="note: header\n"):
    notes = tmp_path / "new-notes.md"
    notes.write_text(text)
    monkeypatch.setattr(J, "ERROR_NOTES", notes)
    monkeypatch.setattr(J, "ERROR_NOTES_FORCE", True)
    monkeypatch.setattr(J, "_ERROR_NOTED", {})
    monkeypatch.setattr(J, "_OUTLOOK_SIGNIN_TOLD", False)
    monkeypatch.setattr(J.HIST, "items", ["1717-1752 unsure @infra"])
    monkeypatch.setattr(J.HIST, "added_at", J.time.monotonic())      # typed just now: still not blamed
    return notes


def test_waiting_signin_is_one_needs_you_line_until_it_clears(tmp_path, monkeypatch):
    notes = _notes(tmp_path, monkeypatch)
    monkeypatch.setattr(J.gcal_client, "list_events", lambda *a, **k: [])
    state = {"n": 0, "fail": True}

    def outlook(*a, **k):
        state["n"] += 1
        if state["fail"]:
            raise RuntimeError(SIGNIN % ("x%dy" % state["n"]))
        return []

    monkeypatch.setattr(J.outlook_client, "list_events", outlook)
    J.STATE.flash = ""
    J.fetch_gcal()
    assert J.STATE.flash == J.SIGNIN_NOTE and not J._FLASH_FAIL.search(J.STATE.flash)   # not an error flash
    J.STATE.flash = ""
    for _ in range(3):                                   # hourly refreshes while it waits
        monkeypatch.setattr(J, "_ERROR_NOTED", {})      # (an hour passed)
        J.fetch_gcal()
    assert J.STATE.flash == ""                          # told once, then quiet
    lines = notes.read_text().splitlines()
    assert len(lines) == 2, lines
    assert lines[1].startswith("janus needs you ") and lines[1].endswith(J.SIGNIN_NOTE)
    assert "last typed" not in lines[1] and "janus error" not in lines[1]

    state["fail"] = False                               # JM finished the sign-in
    J.fetch_gcal()
    state["fail"] = True                                # a new episode, the old line still in new-notes
    J.fetch_gcal()
    assert J.STATE.flash == J.SIGNIN_NOTE               # told again on screen
    assert len(notes.read_text().splitlines()) == 2     # but new-notes already says so
    notes.write_text("note: header\n")                  # /notes cleared it, sign-in still waiting
    J.fetch_gcal()
    assert len(notes.read_text().splitlines()) == 1     # same episode: not written again


def test_old_crash_style_signin_lines_suppress_the_new_one(tmp_path, monkeypatch):
    old = "janus error 12-14 09:19: outlook err: " + SIGNIN % "aaa" + "  (last typed: 0900 standup @i9)\n"
    notes = _notes(tmp_path, monkeypatch, "note: header\n" + old)
    J._outlook_fetch_failed(RuntimeError(SIGNIN % "bbb"))
    assert notes.read_text() == "note: header\n" + old


def test_other_outlook_failures_are_still_errors_and_urls_do_not_defeat_dedup(tmp_path, monkeypatch):
    notes = _notes(tmp_path, monkeypatch)
    J._outlook_fetch_failed(RuntimeError("outlook fetch failed: agency timeout at https://x.example/a1b"))
    monkeypatch.setattr(J, "_ERROR_NOTED", {})
    J._outlook_fetch_failed(RuntimeError("outlook fetch failed: agency timeout at https://x.example/zzq"))
    lines = notes.read_text().splitlines()
    assert len(lines) == 2 and lines[1].startswith("janus error ") and "outlook err:" in lines[1]


# ── 12/25: a poll that could not reach the network is not filed as a bug ──

def test_transient_network_poll_errors_are_flashed_but_not_noted(tmp_path, monkeypatch):
    """12/22-12/24: six "janus error" inbox lines, all a host off the network
    (laptop off wifi, Ix mid-reboot, one slow TLS handshake), each filed as a
    Todoist bug. The flash and the event-log outcome stay; the note goes."""
    notes = _notes(tmp_path, monkeypatch)
    monkeypatch.setattr(J.HIST, "added_at", float("-inf"))
    emitted = []
    monkeypatch.setattr(J.JE, "emit", lambda *a, **k: emitted.append(a))
    reported = [
        "gcal err: _ssl.c:1112: The handshake operation timed out",
        "gcal err: Unable to find the server at www.googleapis.com",
        "toggl today err: The read operation timed out",
        "toggl today err: <urlopen error [Errno 8] nodename nor servname provided, or not known>",
        "toggl current err: <urlopen error timed out>",
        "toggl current err: <urlopen error [Errno 8] nodename nor servname provided, or not known>",
        "toggl current err: <urlopen error [Errno 51] Network is unreachable>",
        "toggl today err: <urlopen error [Errno 61] Connection refused>",
    ]
    for msg in reported:
        J.flash(msg)
        assert J.STATE.flash == msg                                   # still on screen
        assert J.STATE.flash_until - J.time.monotonic() > J.ERROR_FLASH_SECS - 1
    assert len(emitted) == len(reported) and all(a[:2] == ("outcome", "error") for a in emitted)
    assert notes.read_text() == "note: header\n"


def test_other_failures_of_the_same_polls_and_network_failures_of_commands_are_noted(tmp_path, monkeypatch):
    notes = _notes(tmp_path, monkeypatch)
    monkeypatch.setattr(J.HIST, "added_at", float("-inf"))
    kept = [
        "toggl today err: HTTP Error 500: Internal Server Error",     # the poll, not the network
        "gcal err: 'NoneType' object has no attribute 'get'",
        "toggl current err: Expecting value: line 1 column 1 (char 0)",
        "err: tg-fast timed out",                                     # a command JM typed
        "err: did-fast timed out, points may have landed: check before redoing",
        "outlook err: outlook fetch failed: timed out",               # Agency, not a plain socket
    ]
    for msg in kept:
        J.flash(msg)
    lines = notes.read_text().splitlines()[1:]
    assert len(lines) == len(kept), lines
    for msg, ln in zip(kept, lines):
        assert ln.startswith("janus error ") and ln.endswith(msg)
