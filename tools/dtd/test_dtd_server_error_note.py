"""JM 2026-12-17: "can we make it so that dtd send error logs to new-notes so
that they get automatically triaged and fixed?" Web dtd: a 500 from any route
is one `dtd error` line, keyed on the route; network blips are not bugs."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dtd  # noqa: E402


def test_which_responses_are_worth_a_note():
    f = dtd._server_error_note
    assert f("POST", "/api/done", 500, "KeyError: 'due'") == ("web POST /api/done -> 500", "KeyError: 'due'")
    assert f("GET", "/api/tasks", 200, "") is None
    assert f("POST", "/api/done", 400, "missing id") is None                 # validation, not a bug
    for blip in ("HTTP Error 503: Service Unavailable", "<urlopen error timed out>",
                 "Todoist 429", "Connection reset by peer", "ssh: ix unreachable"):
        assert f("GET", "/api/tasks", 500, blip) is None, blip


def test_a_failing_route_writes_one_line(tmp_path, monkeypatch):
    import error_notes
    notes = tmp_path / "new-notes.md"
    notes.write_text("note: header\n")
    monkeypatch.setattr(error_notes, "NEW_NOTES", notes)
    monkeypatch.setattr(error_notes, "STATE", tmp_path / "state" / "error-notes.json")

    def boom(force_refresh=False):
        raise KeyError("due")
    monkeypatch.setattr(dtd, "build_tasks", boom)
    c = dtd.app.test_client()
    assert c.get("/api/tasks").status_code == 500
    assert c.get("/api/tasks").status_code == 500                            # the phone retries
    lines = notes.read_text().splitlines()
    assert len(lines) == 2, lines
    assert lines[1].startswith("dtd error ") and "web GET /api/tasks -> 500  ('due')" in lines[1]
