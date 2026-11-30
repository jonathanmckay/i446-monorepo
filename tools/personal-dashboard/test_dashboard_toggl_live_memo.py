"""Regression (2026-11-29): "looks like toggl has been rate limited?"

Toggl's GET /me/time_entries quota is 240 an hour, shared by every client on
every machine. The cache warmer rebuilds three payloads every 120 s and each
build made its own live read (4 a cycle, ~118 an hour, around the clock), so
an active janus session ran the quota out and /did could not read entries.
The builders now share one live read, kept for _TOGGL_LIVE_TTL."""
import importlib.util
import sys
from datetime import date, datetime, timedelta
from pathlib import Path


def _load(monkeypatch):
    spec = importlib.util.spec_from_file_location("dashboard_memo", Path(__file__).parent / "dashboard.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dashboard_memo"] = mod
    spec.loader.exec_module(mod)
    monkeypatch.setenv("TOGGL_API_KEY", "x")
    return mod


class _FakeApi:
    """Stands in for toggl_api: one entry at noon on each day of the window."""

    def __init__(self, tz, fail=False):
        self.calls, self.tz, self.fail = [], tz, fail

    def get_entries(self, start, end, include_running=True):
        self.calls.append((start, end))
        if self.fail:
            raise RuntimeError("402 quota")
        d, last, out = date.fromisoformat(start), date.fromisoformat(end), []
        while d < last:
            s = datetime(d.year, d.month, d.day, 12, tzinfo=self.tz)
            out.append({"id": d.toordinal(), "start": s.isoformat(),
                        "stop": (s + timedelta(minutes=30)).isoformat(), "duration": 1800})
            d += timedelta(days=1)
        return out


def _days(entries):
    return sorted(e["start"][:10] for e in entries)


def test_one_live_read_serves_every_builder_in_a_warm_cycle(monkeypatch):
    d = _load(monkeypatch)
    api = _FakeApi(d._tz())
    monkeypatch.setattr(d, "_toggl_api", lambda: api)
    today = date.today()
    three = d._fetch_toggl_entries(3)
    thirty = d._fetch_toggl_entries(30)
    again = d._fetch_toggl_entries(3, end=today)
    assert len(api.calls) == 1, api.calls
    # Each caller still gets exactly the window it asked for.
    assert _days(three) == _days(again) == [(today - timedelta(days=i)).isoformat() for i in (3, 2, 1, 0)]
    assert len(thirty) == 31


def test_memo_expires_and_refresh_clears_it(monkeypatch):
    d = _load(monkeypatch)
    api = _FakeApi(d._tz())
    monkeypatch.setattr(d, "_toggl_api", lambda: api)
    d._fetch_toggl_entries(3)
    d._TOGGL_LIVE_MEMO["ts"] -= d._TOGGL_LIVE_TTL + 1
    d._fetch_toggl_entries(3)
    assert len(api.calls) == 2
    with d.app.test_request_context("/api/refresh"):
        d.api_refresh()
    d._fetch_toggl_entries(3)
    assert len(api.calls) == 3


def test_failed_read_serves_the_last_good_copy(monkeypatch):
    d = _load(monkeypatch)
    api = _FakeApi(d._tz())
    monkeypatch.setattr(d, "_toggl_api", lambda: api)
    good = d._fetch_toggl_entries(3)
    d._TOGGL_LIVE_MEMO["ts"] -= d._TOGGL_LIVE_TTL + 1
    api.fail = True
    assert _days(d._fetch_toggl_entries(3)) == _days(good)


def test_paged_back_window_is_fetched_as_asked(monkeypatch):
    d = _load(monkeypatch)
    api = _FakeApi(d._tz())
    monkeypatch.setattr(d, "_toggl_api", lambda: api)
    end = date.today() - timedelta(days=40)
    got = d._fetch_toggl_entries(7, end=end)
    assert api.calls == [((end - timedelta(days=7)).isoformat(), (end + timedelta(days=1)).isoformat())]
    assert len(got) == 8
