"""Regression (2026-12-29 12:27, Straylight's hotspot down for six minutes):
`janus error 12-29 12:27: edit failed: <urlopen error [Errno 51] Network is
unreachable>`. The edit "vibing @i9 1200-" was not applied, which is right,
but the typed text and the armed row were both gone: the row had to be
selected and the edit typed again (twice that outage). A failed apply now
puts the same text back in the box, armed on the same row, so Enter retries.
"""
import datetime as dtm
import importlib.util
import sys
import urllib.error
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
TZ = ZoneInfo("America/Los_Angeles")
OFFLINE = urllib.error.URLError(OSError(51, "Network is unreachable"))


def _load():
    spec = importlib.util.spec_from_file_location("janus_editfail", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_editfail"] = mod
    spec.loader.exec_module(mod)
    return mod


class _App:
    def create_background_task(self, coro):
        import asyncio
        asyncio.run(coro)

    def invalidate(self):
        pass


class _Event:
    app = _App()


def _arm(mod, monkeypatch, text, net):
    """Arm an edit of entry 111; Toggl raises OFFLINE while net["up"] is False."""
    today = dtm.datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today.replace(hour=12, minute=13)
    mod.STATE.entries = [{"id": 111, "desc": "vibing", "start_dt": start,
                          "end_dt": today.replace(hour=12, minute=30),
                          "project_id": mod.PROJECT_MAP["i9"], "running": False, "tags": []}]
    mod.STATE.entries_yday = []
    mod.STATE.current = mod.STATE.recording = mod.STATE.event_sel = None
    mod.STATE.day_offset = 0
    mod.STATE.done_target = mod.STATE.split_target = mod.STATE.points_edit_target = None
    calls = []

    class _Toggl:
        def trim_range(self, s, e, exclude_ids=None):
            if not net["up"]:
                raise OFFLINE
            return []

        def update_entry(self, entry_id, **fields):
            if not net["up"]:
                raise OFFLINE
            calls.append((entry_id, fields))

    monkeypatch.setattr(mod, "toggl_api", _Toggl())
    for name in ("fetch_current", "fetch_today", "fetch_points"):
        monkeypatch.setattr(mod, name, lambda *a, **k: None)
    target = {"ids": [111], "date": today.date(), "start_dt": start, "contiguous": True}
    mod.STATE.edit_target = target
    mod.input_buffer.text = text
    return calls, target


def _enter(mod):
    next(b for b in mod.kb.bindings if b.keys == ("c-m",)).handler(_Event())


def test_failed_edit_comes_back_armed_and_enter_retries_it(monkeypatch):
    mod = _load()
    net = {"up": False}
    calls, target = _arm(mod, monkeypatch, "vibing @i9 1200-1230", net)
    _enter(mod)
    assert calls == []
    assert "edit failed" in mod.STATE.flash and "Network is unreachable" in mod.STATE.flash
    assert "Enter retries" in mod.STATE.flash
    assert mod.input_buffer.text == "vibing @i9 1200-1230"      # the text is back
    assert mod.STATE.edit_target is target                      # on the same row
    net["up"] = True
    _enter(mod)                                                 # nothing retyped
    assert [c[0] for c in calls] == [111] and calls[0][1]["description"] == "vibing"
    assert mod.STATE.edit_target is None and mod.input_buffer.text == ""


def test_failed_edit_does_not_overwrite_what_was_typed_since(monkeypatch):
    mod = _load()
    net = {"up": False}
    calls, _ = _arm(mod, monkeypatch, "vibing @i9 1200-1230", net)

    class _Toggl:
        def trim_range(self, s, e, exclude_ids=None):
            mod.input_buffer.text = "1300-1330 lunch @hcb"      # JM typed on while the PUT hung
            raise OFFLINE
    monkeypatch.setattr(mod, "toggl_api", _Toggl())
    _enter(mod)
    assert mod.input_buffer.text == "1300-1330 lunch @hcb" and mod.STATE.edit_target is None
    assert mod.STATE.flash.startswith("edit failed:") and "Enter retries" not in mod.STATE.flash
