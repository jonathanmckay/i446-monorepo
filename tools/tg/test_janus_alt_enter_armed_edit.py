"""Regression (user report 2026-12-06): Enter on a tracked row arms an edit
and prefills the ❯ box ("christmas cais thing @s897 1448-1552 #xk87");
⌥↵ then flashed "nothing selected" because arming the edit clears the
selection and the typed-text branch skipped any armed edit. ⌥↵ on an armed
edit now applies the edit and runs /did on the rewritten row, built from the
edit's own values (not the refetch, which may be stale).
"""
import datetime as dtm
import importlib.util
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
TZ = ZoneInfo("America/Los_Angeles")


def _load():
    spec = importlib.util.spec_from_file_location("janus_altedit", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_altedit"] = mod
    spec.loader.exec_module(mod)
    return mod


def _binding(mod, keys):
    hits = [b for b in mod.kb.bindings if b.keys == keys]
    assert hits
    return hits[0]


class _App:
    def create_background_task(self, coro):
        import asyncio
        asyncio.run(coro)

    def invalidate(self):
        pass


class _Event:
    app = _App()


def _arm(mod, monkeypatch, text):
    today = dtm.datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today.replace(hour=14, minute=48)
    mod.STATE.entries = [{"id": 111, "desc": "christmas thing", "start_dt": start,
                          "end_dt": today.replace(hour=15, minute=40),
                          "project_id": mod.PROJECT_MAP["xk87"], "running": False,
                          "tags": []}]
    mod.STATE.entries_yday = []
    mod.STATE.current = None
    mod.STATE.recording = None
    mod.STATE.day_offset = 0
    mod.STATE.event_sel = None
    mod.STATE.done_target = mod.STATE.split_target = mod.STATE.points_edit_target = None
    calls = []

    class _Toggl:
        def trim_range(self, s, e, exclude_ids=None):
            return []

        def update_entry(self, entry_id, **fields):
            calls.append(("update", entry_id, fields))

    monkeypatch.setattr(mod, "toggl_api", _Toggl())
    for name in ("fetch_current", "fetch_today", "fetch_points"):
        monkeypatch.setattr(mod, name, lambda *a, **k: None)
    monkeypatch.setattr(mod, "_done_entry_row",
                        lambda app, item, tags=None, day=None: calls.append(("did", item, tags, day)))
    mod.STATE.edit_target = {"ids": [111], "date": today.date(), "start_dt": start,
                             "contiguous": True}
    mod.input_buffer.text = text
    return calls, today


def test_alt_enter_on_armed_edit_applies_edit_then_dids_row(monkeypatch):
    mod = _load()
    calls, today = _arm(mod, monkeypatch, "christmas cais thing @s897 1448-1552 #xk87")
    _binding(mod, ("escape", "c-m")).handler(_Event())

    assert [c[0] for c in calls] == ["update", "did"], calls
    _, item, tags, day = calls[1]
    assert item["raw_desc"] == "christmas cais thing"
    assert item["entry_ids"] == [111]
    assert item["start_dt"] == today.replace(hour=14, minute=48)
    assert item["dur_min"] == 64
    assert item["project_id"] == mod.PROJECT_MAP["s897"]
    assert "xk87" in tags
    assert day == today.date()
    assert mod.STATE.edit_target is None and mod.STATE.did_after_edit is False


def test_plain_enter_on_armed_edit_does_not_did(monkeypatch):
    mod = _load()
    calls, _ = _arm(mod, monkeypatch, "christmas cais thing @s897 1448-1552")
    _binding(mod, ("c-m",)).handler(_Event())
    assert [c[0] for c in calls] == ["update"], calls


def test_alt_enter_edit_without_closed_range_saves_only(monkeypatch):
    mod = _load()
    calls, _ = _arm(mod, monkeypatch, "christmas cais thing @s897")
    _binding(mod, ("escape", "c-m")).handler(_Event())
    assert [c[0] for c in calls] == ["update"], calls
