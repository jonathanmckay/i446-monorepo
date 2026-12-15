"""Regression test (2026-12-14): a Toggl-side outage came back as
`POST /workspaces/…/time_entries -> 400: "Post \\"http://warehouse-api.track.svc
.cluster.local/…\\": dial tcp 10.129.127.54:80: connect: connection refused"`
and janus dropped the entry ("1717-1752 unsure @infra"). _request now retries a
5xx, and a 400 whose body is an upstream connection failure, a bounded number
of times. A create is only resent after a live look for the entry it was
making, so a POST that landed despite the error is never doubled. A genuine
validation 400 still raises at once.
"""
import io
import sys
import urllib.error
from pathlib import Path

import pytest

MCP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MCP_DIR))
from toggl_server import toggl_api  # noqa: E402

OUTAGE = ('"Post \\"http://warehouse-api.track.svc.cluster.local/api/warehouse/aggregations/'
          'project-time/projects\\": dial tcp 10.129.127.54:80: connect: connection refused"')
START, STOP = "2026-12-14T17:17:00-08:00", "2026-12-14T17:52:00-08:00"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(toggl_api.throttle, "acquire", lambda *a, **k: 0.0)
    monkeypatch.setattr(toggl_api, "_mark_store_dirty", lambda *a, **k: None)
    monkeypatch.setattr(toggl_api, "_record_create", lambda *a, **k: None)
    monkeypatch.setattr(toggl_api, "_notify_tui", lambda *a, **k: None)
    slept = []
    monkeypatch.setattr(toggl_api.time, "sleep", lambda s: slept.append(s))
    return slept


class _Resp:
    status = 200

    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return toggl_api.json.dumps(self._payload).encode()


def _err(code, body=""):
    return urllib.error.HTTPError("u", code, "msg", {}, io.BytesIO(body.encode()))


def _script(monkeypatch, steps):
    """urlopen fake: each step is an Exception to raise or a payload to return.
    Records (method, path-ish url) per call."""
    calls = []

    def fake(req, *a, **k):
        calls.append((req.get_method(), req.full_url))
        step = steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return _Resp(step)

    monkeypatch.setattr(toggl_api.urllib.request, "urlopen", fake)
    return calls


def _create():
    return toggl_api.create_entry("unsure", START, STOP, 35 * 60, project_id=120844877)


def test_upstream_400_on_create_is_retried_after_checking_it_did_not_land(monkeypatch, _isolate):
    calls = _script(monkeypatch, [_err(400, OUTAGE), [], {"id": 7}])
    assert _create() == {"id": 7}
    assert [m for m, _ in calls] == ["POST", "GET", "POST"]
    assert _isolate == [0.5]


def test_create_that_landed_despite_the_error_is_not_posted_twice(monkeypatch):
    landed = {"id": 9, "description": "unsure", "project_id": 120844877,
              "start": "2026-12-15T01:17:00+00:00", "stop": "2026-12-15T01:52:00Z", "duration": 2100}
    other = dict(landed, id=8, description="something else")
    calls = _script(monkeypatch, [_err(400, OUTAGE), [other, landed]])
    assert _create() == landed
    assert [m for m, _ in calls] == ["POST", "GET"]


@pytest.mark.parametrize("near_miss", [
    {"description": "unsure", "project_id": None},                         # other project
    {"description": "unsure", "project_id": 120844877, "stop": "2026-12-15T01:53:00Z"},   # other stop
    {"description": "unsure", "project_id": 120844877, "start": "2026-12-15T01:18:00Z"},  # other start
])
def test_a_similar_entry_is_not_mistaken_for_the_one_being_created(monkeypatch, near_miss):
    e = {"id": 9, "start": "2026-12-15T01:17:00Z", "stop": "2026-12-15T01:52:00Z", "duration": 2100, **near_miss}
    calls = _script(monkeypatch, [_err(400, OUTAGE), [e], {"id": 7}])
    assert _create() == {"id": 7}
    assert [m for m, _ in calls] == ["POST", "GET", "POST"]


def test_create_is_not_resent_when_toggl_cannot_be_read(monkeypatch):
    """Cannot tell whether the first POST landed: the first error stands."""
    calls = _script(monkeypatch, [_err(400, OUTAGE), _err(401, "nope")])
    with pytest.raises(RuntimeError, match="connection refused"):
        _create()
    assert [m for m, _ in calls] == ["POST", "GET"]


def test_retries_are_bounded(monkeypatch, _isolate):
    calls = _script(monkeypatch, [_err(503), [], _err(502), [], _err(400, OUTAGE)])
    with pytest.raises(RuntimeError, match="-> 400"):
        _create()
    assert [m for m, _ in calls].count("POST") == 3          # first send + 2 retries, no more
    assert _isolate == [0.5, 1.0]


@pytest.mark.parametrize("body", ['"Invalid project_id"', '"start must be before stop"', ""])
def test_validation_400_is_not_retried(monkeypatch, body, _isolate):
    calls = _script(monkeypatch, [_err(400, body)])
    with pytest.raises(RuntimeError, match="-> 400"):
        _create()
    assert len(calls) == 1 and _isolate == []


def test_get_and_put_retry_on_5xx_without_a_check(monkeypatch):
    calls = _script(monkeypatch, [_err(502), {"id": 1}])
    assert toggl_api.get_current() == {"id": 1}
    assert len(calls) == 2
    monkeypatch.setattr(toggl_api, "_read_current_cache", lambda *a, **k: (True, None))
    calls = _script(monkeypatch, [_err(400, OUTAGE), {"id": 5, "duration": 60}])
    assert toggl_api.update_entry(5, description="x")["id"] == 5
    assert [m for m, _ in calls] == ["PUT", "PUT"]


def test_stop_patch_is_never_resent(monkeypatch):
    calls = _script(monkeypatch, [_err(503)])
    with pytest.raises(RuntimeError):
        toggl_api.stop_timer(5)
    assert len(calls) == 1


def test_start_timer_that_landed_is_found_running_not_started_twice(monkeypatch):
    running = {"id": 3, "description": "run", "project_id": None, "start": "2026-12-14T17:00:00Z", "duration": -1}
    calls = _script(monkeypatch, [_err(500), running])
    got = toggl_api.start_timer("run", start_time="2026-12-14T17:00:00Z")
    assert got["id"] == 3 and [m for m, _ in calls] == ["POST", "GET"]
    # a different timer running is not it: the start is resent
    calls = _script(monkeypatch, [_err(500), dict(running, description="other"), dict(running, id=4)])
    assert toggl_api.start_timer("run", start_time="2026-12-14T17:00:00Z")["id"] == 4
    assert [m for m, _ in calls] == ["POST", "GET", "POST"]
