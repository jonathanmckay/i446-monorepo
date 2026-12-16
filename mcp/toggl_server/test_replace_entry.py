"""Replace-in-place for a logged range (2026-12-16).

janus mobile logs a swiped, completed Toggl entry by handing did-fast that
entry's own HHMM-HHMM range. did-fast used to delete the entry and create it
again (GET, DELETE, POST against a shared 1/s token bucket). With
`--replace-entry <id>` the entry is kept out of the trim and rewritten by one
PUT, keeping its id. Only that id, and only while Toggl still shows it
completed on that range; anything else is the old trim + create."""
import importlib.util
import io
import sys
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
from toggl_server import toggl_api  # noqa: E402
from toggl_server.test_toggl_api_trim_range import _Recorder, _entry, _patch  # noqa: E402

_spec = importlib.util.spec_from_file_location("toggl_cli_replace_t", HERE / "toggl_cli.py")
cli = importlib.util.module_from_spec(_spec)
sys.modules["toggl_cli_replace_t"] = cli
_spec.loader.exec_module(cli)

TZ = ZoneInfo("America/Los_Angeles")
DAY = datetime(2026, 12, 15, tzinfo=TZ)


def _at(h, m, s=0):
    return DAY.replace(hour=h, minute=m, second=s)


def test_the_named_entry_is_kept_and_other_overlaps_are_still_trimmed(monkeypatch):
    mine = _entry(11, "write memo", _at(20, 31, 17), _at(20, 54, 2))     # seconds, as Toggl stores a timer
    other = _entry(12, "stray", _at(20, 40), _at(20, 50))
    rec = _Recorder([mine, other])
    _patch(monkeypatch, rec)
    lines, kept = toggl_api.trim_range_keeping(_at(20, 31), _at(20, 54), "11")   # id arrives as a string
    assert kept is True
    assert rec.deleted == [12] and rec.created == []


def test_an_entry_that_moved_is_running_or_is_gone_is_not_kept(monkeypatch):
    for entries in ([_entry(11, "write memo", _at(20, 0), _at(20, 54))],          # start is 31 min off
                    [_entry(11, "write memo", _at(20, 31), None)],                # still running
                    [_entry(12, "someone else", _at(20, 31), _at(20, 54))]):      # same range, different id
        rec = _Recorder(entries)
        _patch(monkeypatch, rec)
        lines, kept = toggl_api.trim_range_keeping(_at(20, 31), _at(20, 54), 11)
        assert kept is False


def test_plain_trim_range_is_unchanged(monkeypatch):
    mine = _entry(11, "write memo", _at(20, 31, 17), _at(20, 54, 2))
    rec = _Recorder([mine])
    _patch(monkeypatch, rec)
    toggl_api.trim_range(_at(20, 31), _at(20, 54))
    assert rec.deleted == [11]


def test_replace_entry_sends_one_put_that_clears_what_a_create_would_not_set(monkeypatch):
    sent = []
    monkeypatch.setattr(toggl_api, "_mark_store_dirty", lambda *a, **k: None)
    monkeypatch.setattr(toggl_api, "_request",
                        lambda method, path, body=None, **k: sent.append((method, path, body)) or {"id": 11})
    toggl_api.replace_entry(11, "write memo", "s", "e", 1380)
    (method, path, body), = sent
    assert method == "PUT" and path.endswith("/time_entries/11")
    assert body["project_id"] is None and body["tags"] == [] and body["duration"] == 1380


class _Api:
    def __init__(self, put_fails=False, delete_fails=False):
        self.calls, self.put_fails, self.delete_fails = [], put_fails, delete_fails

    def replace_entry(self, entry_id, desc, start, stop, dur, project_id=None, tags=None):
        self.calls.append(("replace", entry_id, desc, dur, tags))
        if self.put_fails:
            raise RuntimeError("404")
        # Toggl answers a PUT in UTC "Z" form (seen live 2026-12-16)
        return {"id": entry_id, "description": desc, "start": "2026-12-16T04:31:00Z",
                "stop": "2026-12-16T04:54:00Z", "duration": dur}

    def delete_entry(self, entry_id):
        self.calls.append(("delete", entry_id))
        if self.delete_fails:
            raise RuntimeError("404")

    def create_entry(self, desc, start, stop, dur, project_id=None, tags=None, **kw):
        self.calls.append(("create", desc, dur))
        return {"id": 77, "description": desc, "start": start, "stop": stop, "duration": dur}


def _create(monkeypatch, api, *args):
    monkeypatch.setattr(cli, "toggl_api", api)
    monkeypatch.setattr(cli, "_resolve_project", lambda p: None)
    buf = io.StringIO()
    with redirect_stdout(buf):
        cli.cmd_create(["write memo", "20:31", "20:54", "--date", "2026-12-15", *args])
    return buf.getvalue()


def test_cli_replace_rewrites_in_place_and_reports_the_same_id(monkeypatch):
    api = _Api()
    out = _create(monkeypatch, api, "--replace", "11")
    assert [c[0] for c in api.calls] == ["replace"] and api.calls[0][1] == 11 and api.calls[0][3] == 23 * 60
    assert "Created:" in out and "[id:11]" in out          # did-fast reads ids off this line
    assert "20:31-20:54" in out and "running" not in out


def test_cli_replace_that_fails_deletes_then_creates_so_nothing_is_doubled_or_lost(monkeypatch):
    api = _Api(put_fails=True)
    out = _create(monkeypatch, api, "--replace", "11")
    assert [c[0] for c in api.calls] == ["replace", "delete", "create"] and "[id:77]" in out
    api = _Api(put_fails=True, delete_fails=True)          # already gone: the create still happens
    out = _create(monkeypatch, api, "--replace", "11")
    assert [c[0] for c in api.calls] == ["replace", "delete", "create"] and "[id:77]" in out


def test_cli_without_replace_is_a_plain_create(monkeypatch):
    api = _Api()
    _create(monkeypatch, api)
    assert [c[0] for c in api.calls] == ["create"]
