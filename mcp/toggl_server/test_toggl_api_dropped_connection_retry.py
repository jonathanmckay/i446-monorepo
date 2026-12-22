"""Regression (2026-12-19, 2026-12-21): janus on Straylight reported
`toggl today err: <urlopen error [Errno 53] Software caused connection abort>`
(just after a wake from sleep) and `toggl current err: <urlopen error EOF
occurred in violation of protocol (_ssl.c:1129)>`. Each was one dropped
socket, and _request raised on it at once: it retried 429 and 5xx, nothing at
connection level. A GET whose connection is cut is now resent once. An offline
machine (DNS, unreachable, refused), a timeout and every write still raise at
the first failure.
"""
import http.client
import socket
import ssl
import sys
import urllib.error
from pathlib import Path

import pytest

MCP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MCP_DIR))
from toggl_server import toggl_api  # noqa: E402

ABORT = urllib.error.URLError(OSError(53, "Software caused connection abort"))
SSL_EOF = urllib.error.URLError(ssl.SSLEOFError(8, "EOF occurred in violation of protocol (_ssl.c:1129)"))


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(toggl_api.throttle, "acquire", lambda *a, **k: 0.0)
    monkeypatch.setattr(toggl_api, "_notify_tui", lambda *a, **k: None)
    slept = []
    monkeypatch.setattr(toggl_api.time, "sleep", lambda s: slept.append(s))
    return slept


class _Resp:
    status = 200
    headers = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b'{"id": 1}'


def _script(monkeypatch, steps):
    calls = []

    def fake(req, *a, **k):
        calls.append(req.get_method())
        step = steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    monkeypatch.setattr(toggl_api.urllib.request, "urlopen", fake)
    return calls


@pytest.mark.parametrize("exc", [
    ABORT, SSL_EOF,
    urllib.error.URLError(ConnectionResetError(54, "Connection reset by peer")),
    ConnectionResetError(54, "Connection reset by peer"),  # raw, from resp.read()
    http.client.RemoteDisconnected("Remote end closed connection without response"),
    http.client.IncompleteRead(b""),
])
def test_one_dropped_connection_on_a_read_is_resent(monkeypatch, _isolate, exc):
    calls = _script(monkeypatch, [exc, _Resp()])
    assert toggl_api._request("GET", "/me/time_entries/current") == {"id": 1}
    assert calls == ["GET", "GET"]
    assert _isolate == [toggl_api._TRANSIENT_DELAY]


def test_a_second_drop_raises_the_error_unchanged(monkeypatch):
    calls = _script(monkeypatch, [ABORT, ABORT, _Resp()])
    with pytest.raises(urllib.error.URLError) as ei:
        toggl_api._request("GET", "/me/time_entries/current")
    assert "Software caused connection abort" in str(ei.value)
    assert calls == ["GET", "GET"]


@pytest.mark.parametrize("exc", [
    urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided, or not known")),
    urllib.error.URLError(OSError(51, "Network is unreachable")),
    urllib.error.URLError(ConnectionRefusedError(61, "Connection refused")),
    urllib.error.URLError(socket.timeout("timed out")),
    socket.timeout("The read operation timed out"),
    urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed")),
])
def test_offline_and_timeouts_are_not_resent(monkeypatch, _isolate, exc):
    calls = _script(monkeypatch, [exc, _Resp()])
    with pytest.raises(type(exc)):
        toggl_api._request("GET", "/me/time_entries/current")
    assert calls == ["GET"] and _isolate == []


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_a_write_whose_connection_dropped_is_never_resent(monkeypatch, method):
    calls = _script(monkeypatch, [SSL_EOF, _Resp()])
    with pytest.raises(urllib.error.URLError):
        toggl_api._request(method, "/workspaces/1/time_entries", {"x": 1})
    assert calls == [method]


def test_retries_switched_off_by_env_knob(monkeypatch):
    monkeypatch.setattr(toggl_api, "_TRANSIENT_RETRIES", 0)
    calls = _script(monkeypatch, [ABORT, _Resp()])
    with pytest.raises(urllib.error.URLError):
        toggl_api._request("GET", "/me/time_entries/current")
    assert calls == ["GET"]
