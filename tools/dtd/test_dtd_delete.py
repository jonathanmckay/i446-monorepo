#!/usr/bin/env python3
"""2026-12-08 (6j84M5CJPWPvHHPc): POST /api/delete deletes a Todoist task from
the phone and drops it from the task-queue cache at once. Todoist is mocked;
nothing here touches the network."""
import importlib.util
import io
import json
import urllib.error
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location("dtd_delete", Path(__file__).parent / "dtd.py")
dtd = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(dtd)


class _Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def _setup(tmp_path, monkeypatch, urlopen):
    tok = tmp_path / "token"; tok.write_text("t")
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps({"tasks": [{"id": "6a", "content": "keep"},
                                           {"id": "6b", "content": "kill"}],
                                 "fetched_at": 1}))
    monkeypatch.setattr(dtd, "TODOIST_TOKEN_FILE", tok)
    monkeypatch.setattr(dtd, "CACHE", cache)
    calls = []

    def fake(req, timeout=0):
        calls.append(req)
        return urlopen(req)
    monkeypatch.setattr(dtd.urllib.request, "urlopen", fake)
    return cache, calls


def test_delete_calls_todoist_and_drops_cache_row(tmp_path, monkeypatch):
    cache, calls = _setup(tmp_path, monkeypatch, lambda req: _Resp(b""))
    r = dtd.app.test_client().post("/api/delete", json={"id": "6b"})
    assert r.status_code == 200 and r.json["ok"] and not r.json["already"]
    assert len(calls) == 1
    assert calls[0].get_method() == "DELETE"
    assert calls[0].full_url == "https://api.todoist.com/api/v1/tasks/6b"
    assert calls[0].get_header("Authorization") == "Bearer t"
    ids = [t["id"] for t in json.loads(cache.read_text())["tasks"]]
    assert ids == ["6a"]


def test_delete_404_is_already_gone(tmp_path, monkeypatch):
    def gone(req):
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
    cache, _ = _setup(tmp_path, monkeypatch, gone)
    r = dtd.app.test_client().post("/api/delete", json={"id": "6b"})
    assert r.status_code == 200 and r.json["ok"] and r.json["already"]
    assert [t["id"] for t in json.loads(cache.read_text())["tasks"]] == ["6a"]


def test_delete_failure_keeps_cache_row(tmp_path, monkeypatch):
    def boom(req):
        raise urllib.error.HTTPError(req.full_url, 500, "err", {}, None)
    cache, _ = _setup(tmp_path, monkeypatch, boom)
    r = dtd.app.test_client().post("/api/delete", json={"id": "6b"})
    assert r.status_code == 502 and not r.json["ok"]
    assert [t["id"] for t in json.loads(cache.read_text())["tasks"]] == ["6a", "6b"]


def test_failing_delete_never_writes_the_real_new_notes(tmp_path, monkeypatch):
    """6jCMHJhFcx7CPf46: the test above, run 2026-12-17 10:20, wrote "dtd error
    ...: web POST /api/delete -> 502  (Todoist HTTP 500)" into the real
    new-notes through dtd's after_request hook, and it was filed as a bug.
    conftest.py now points error_notes at a temp dir for every dtd test."""
    import error_notes
    home = Path.home()
    assert home / "vault" not in error_notes.NEW_NOTES.parents
    assert home / ".local" not in error_notes.STATE.parents

    def boom(req):
        raise urllib.error.HTTPError(req.full_url, 500, "err", {}, None)
    _setup(tmp_path, monkeypatch, boom)
    assert dtd.app.test_client().post("/api/delete", json={"id": "6b"}).status_code == 502
    # the hook did fire; its line went to the temp file
    assert "web POST /api/delete -> 502  (Todoist HTTP 500)" in error_notes.NEW_NOTES.read_text()


def test_delete_needs_id(tmp_path, monkeypatch):
    _, calls = _setup(tmp_path, monkeypatch, lambda req: _Resp(b""))
    r = dtd.app.test_client().post("/api/delete", json={})
    assert r.status_code == 400 and not calls
