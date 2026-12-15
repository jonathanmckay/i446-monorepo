"""Regression test (2026-12-14, JM: "somehow the tag got lost on hiit when i
overrode with bball"). A backdated start ("1705 bball") over a running
"hiit #其他人" stops the timer, deletes it and re-creates it ending at 17:04.
The copy was built from toggl_cli's one-line text (no tags), so it came back
untagged. The same held for a completed entry the backdate time lands in.
The re-created piece must carry the original's tags and project.

No Toggl here: _run_cli and _toggl_api are faked.
"""
import importlib.util
import json
from pathlib import Path

SRC = Path(__file__).resolve().parent / "tg-fast.py"


def _load():
    spec = importlib.util.spec_from_file_location("tg_fast_backdated_tags", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _wire(mod, monkeypatch, replies, entries=None):
    calls = []

    def fake_run_cli(*args):
        calls.append(args)
        for key, out in replies.items():
            if args[:len(key)] == key:
                return out
        return ""

    class _Api:
        @staticmethod
        def get_entries(*a, **k):
            if entries is None:
                raise RuntimeError("toggl down")
            return entries

    monkeypatch.setattr(mod, "_run_cli", fake_run_cli)
    monkeypatch.setattr(mod, "_toggl_api", lambda: _Api)
    monkeypatch.setattr(mod, "_update_cache", lambda *a, **k: None)
    return calls


RUNNING = "Running: 16:40-running hiit @hcbp (running) [id:4653365114]"


def test_running_entry_cut_by_a_backdated_start_keeps_its_tags(monkeypatch):
    mod = _load()
    calls = _wire(mod, monkeypatch, {
        ("current", "--json"): json.dumps({"id": 4653365114, "description": "hiit", "tags": ["其他人"]}),
        ("current",): RUNNING,
        ("stop",): "Stopped: 16:40-17:44 hiit @hcbp (64min) [id:4653365114]",
        ("today",): "",
    })
    out = mod.cmd_backdated("1705", "bball", "hcbp", [])
    create = next(c for c in calls if c[0] == "create")
    assert create == ("create", "hiit", "16:40", "17:04", "hcbp", "--tag", "其他人")
    order = [c[0] for c in calls]
    assert order.index("current") < order.index("stop") < order.index("delete") < order.index("create")
    assert ("current", "--json") in calls and calls.index(("current", "--json")) < calls.index(("stop",))
    assert "Trimmed: hiit 16:40-17:04 @hcbp" in out and "warn:" not in out
    assert calls[-1][:3] == ("start", "bball", "hcbp")             # the new timer has its own tags only


def test_untagged_running_entry_is_recreated_without_tags_and_without_a_warning(monkeypatch):
    mod = _load()
    calls = _wire(mod, monkeypatch, {
        ("current", "--json"): json.dumps({"id": 4653365114, "tags": None}),
        ("current",): RUNNING, ("today",): "",
    })
    out = mod.cmd_backdated("1705", "bball", "hcbp", [])
    assert next(c for c in calls if c[0] == "create") == ("create", "hiit", "16:40", "17:04", "hcbp")
    assert "warn:" not in out


def test_unreadable_tags_still_trim_but_say_so(monkeypatch):
    mod = _load()
    calls = _wire(mod, monkeypatch, {
        ("current", "--json"): "Traceback: boom",                    # or another entry's json
        ("current",): RUNNING, ("today",): "",
    })
    out = mod.cmd_backdated("1705", "bball", "hcbp", [])
    assert any(c[0] == "create" for c in calls)
    assert "warn: could not read the tags of hiit 16:40-17:04" in out


def test_completed_entry_under_the_backdate_time_keeps_its_tags(monkeypatch):
    mod = _load()
    calls = _wire(mod, monkeypatch, {
        ("current",): "No timer running.",
        ("today",): "  16:40-17:50 hiit @hcbp (70min) [id:77]\n  15:00-16:00 中文 @xk87 (60min) [id:78]",
    }, entries=[{"id": 77, "tags": ["其他人", "-1"]}, {"id": 78, "tags": ["xk22"]}])
    out = mod.cmd_backdated("1705", "bball", "hcbp", [])
    creates = [c for c in calls if c[0] == "create"]
    assert creates == [("create", "hiit", "16:40", "17:04", "hcbp", "--tag", "其他人", "--tag", "-1")]
    assert [c for c in calls if c[0] == "delete"] == [("delete", "77")]
    assert "warn:" not in out


def test_completed_entry_tags_unreadable_warns(monkeypatch):
    mod = _load()
    _wire(mod, monkeypatch, {
        ("current",): "No timer running.",
        ("today",): "  16:40-17:50 hiit @hcbp (70min) [id:77]",
    }, entries=None)
    assert "warn: could not read the tags of hiit" in mod.cmd_backdated("1705", "bball", "hcbp", [])
