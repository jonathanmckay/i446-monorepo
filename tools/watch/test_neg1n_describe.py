"""POST /api/neg1n/describe and the goal reply's `line` (2026-12-29): the
Neon Watch's voice paths. The planning rules are lib/test_voice_log.py's;
here, the route hands the body to lib/voice_log and returns its reply."""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import neg1n_status as ns  # noqa: E402
import voice_log  # noqa: E402  (lib/, put on sys.path by neg1n_status)


class _Toggl:
    def __init__(self):
        self.created = []

    def day(self, day):
        d = lambda h, m=0: dt.datetime.combine(day, dt.time(h, m))  # noqa: E731
        return [{"id": 1, "desc": "kn47 standup", "start": d(10), "end": d(10, 30)}], [(d(10, 30), d(12))]

    def create(self, desc, start, end, project):
        self.created.append((desc, f"{start:%H:%M}", f"{end:%H:%M}", project))
        return {"id": 7}


def _wire(monkeypatch, tmp_path, toggl):
    real = voice_log.handle
    now = dt.datetime.combine(dt.date(2026, 12, 29), dt.time(12, 5))
    monkeypatch.setattr(voice_log, "handle", lambda text, nonce="": real(
        text, nonce, now, toggl, tmp_path / "v.jsonl", tmp_path / "fill.lock"))


def test_describe_logs_into_the_hole_and_a_resend_writes_nothing_more(monkeypatch, tmp_path):
    toggl = _Toggl()
    _wire(monkeypatch, tmp_path, toggl)
    c = ns.app.test_client()
    body = {"text": "worked on the reorg draft for about an hour then lunch with the kids", "nonce": "1767038700000"}
    r = c.post("/api/neg1n/describe", json=body)
    j = r.get_json()
    assert r.status_code == 200 and j["outcome"] == "logged" and j["repeat"] is False
    assert toggl.created == [("reorg draft", "10:30", "11:30", "i9"), ("lunch with the kids", "11:30", "12:00", "xk87")]
    assert j["line"] == "logged 2: reorg draft 60m, lunch with the kids 30m"
    again = c.post("/api/neg1n/describe", json=body).get_json()
    assert again["repeat"] is True and len(toggl.created) == 2


def test_describe_says_saved_when_the_text_cannot_be_placed(monkeypatch, tmp_path):
    toggl = _Toggl()
    _wire(monkeypatch, tmp_path, toggl)
    j = ns.app.test_client().post("/api/neg1n/describe", json={"text": "standup at 9am then taxes"}).get_json()
    assert j["ok"] and j["outcome"] == "saved" and j["line"] == "saved for -1t: names a clock time"
    assert toggl.created == []


def test_describe_refuses_empty_text(monkeypatch, tmp_path):
    _wire(monkeypatch, tmp_path, _Toggl())
    for body in ({}, {"text": "  "}, {"text": None}):
        r = ns.app.test_client().post("/api/neg1n/describe", json=body)
        assert r.status_code == 400 and r.get_json()["ok"] is False


def test_goal_line_says_what_was_written():
    line = ns._goal_line
    assert line("午", {"written": ["a {10}", "b {10}"], "todoist": [{"id": "1"}, {"id": "2"}], "warnings": []}) \
        == "午: 2 goals set"
    assert line("午", {"written": ["a {10}"], "warnings": [],
                      "todoist": [{"id": "1"}, {"id": "2", "plain_todo": True}]}) == "午: 1 goal + 1 todo set"
    assert line("午", {"written": [], "todoist": [{"content": "a", "skipped": "exists"}], "warnings": []}) \
        == "午: already set"
    assert line("午", {"written": ["a {10}"], "todoist": [], "warnings": ["todoist create failed"]}) \
        == "午: 1 goal set (1 warning)"
