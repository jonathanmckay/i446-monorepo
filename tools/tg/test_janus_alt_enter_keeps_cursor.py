"""JM 2026-12-07: "when I opt+enter a task, can we leave the cursor there? (I
usually want to go next to it)". ⌥↵ used to drop the selection, and did-fast
recreates the entry under a new id anyway, so the old key went stale. Now
⌥↵ arms STATE.sel_heal and _heal_selection re-selects the row that starts in
the same minute: only a finished "entry" row, never the running one.
"""
import datetime as dtm
import importlib.util
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
TZ = ZoneInfo("America/Los_Angeles")


def _load():
    spec = importlib.util.spec_from_file_location("janus_keepcursor", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_keepcursor"] = mod
    spec.loader.exec_module(mod)
    return mod


def _entry(start, ids, desc="write memo", **kw):
    return {"kind": "entry", "start_dt": start, "entry_ids": list(ids),
            "raw_desc": desc, "dur_min": 30, **kw}


START = dtm.datetime(2026, 12, 7, 9, 47, 23, tzinfo=TZ)


def test_heal_moves_cursor_onto_the_recreated_entry():
    mod = _load()
    old = _entry(START, [1])
    mod.STATE.visible_events = [old]
    mod.STATE.event_sel = mod._sel_key(old)
    mod._arm_sel_heal(START, "write memo")
    # did-fast deleted id 1 and recreated it as id 9, start truncated to HHMM
    new = _entry(START.replace(second=0), [9])
    nxt = _entry(START.replace(hour=10), [5], desc="email")
    mod.STATE.visible_events = [new, nxt]
    mod._heal_selection()
    assert mod.STATE.event_sel == mod._sel_key(new)
    # and Tab from there goes to the next row, not back to "latest past"
    keys = [mod._sel_key(it) for it in mod.STATE.visible_events]
    assert mod._cursor_index(keys) == 0


def test_heal_never_lands_on_the_running_row():
    mod = _load()
    mod._arm_sel_heal(START, "write memo")
    placeholder = {"kind": "current", "start_dt": START.replace(second=50),
                   "entry_ids": [7], "raw_desc": "generic placeholder", "running": True}
    mod.STATE.event_sel = None
    mod.STATE.visible_events = [placeholder]
    mod._heal_selection()
    assert mod.STATE.event_sel is None
    finished = _entry(START.replace(second=0), [9])
    mod.STATE.visible_events = [finished, placeholder]
    mod._heal_selection()
    assert mod.STATE.event_sel == mod._sel_key(finished)


def test_heal_waits_for_an_open_points_prompt():
    mod = _load()
    mod._arm_sel_heal(START, "write memo")
    mod.STATE.event_sel = None
    mod.STATE.done_target = {"desc": "write memo"}
    row = _entry(START, [1])
    mod.STATE.visible_events = [row]
    mod._heal_selection()
    assert mod.STATE.event_sel is None, "Esc must still cancel the prompt"
    mod.STATE.done_target = None
    mod._heal_selection()
    assert mod.STATE.event_sel == mod._sel_key(row)


def test_heal_prefers_the_same_description_in_a_shared_minute():
    mod = _load()
    mod._arm_sel_heal(START, "write memo")
    other = _entry(START.replace(second=5), [3], desc="coffee")
    mine = _entry(START.replace(second=0), [9])
    mod.STATE.visible_events = [mine, other]
    mod._heal_selection()
    assert mod.STATE.event_sel == mod._sel_key(mine)


def test_manual_move_and_expiry_drop_the_hint():
    mod = _load()
    mod._arm_sel_heal(START, "write memo")
    mod.STATE.sel_heal["until"] = time.monotonic() - 1
    mod.STATE.event_sel = None
    mod.STATE.visible_events = [_entry(START, [1])]
    mod._heal_selection()
    assert mod.STATE.event_sel is None and mod.STATE.sel_heal is None

    mod._arm_sel_heal(START, "write memo")
    a, b = _entry(START, [1]), _entry(START.replace(hour=10), [2], desc="email")
    mod.STATE.visible_events = [a, b]
    mod.STATE.event_sel = mod._sel_key(a)
    down = next(b_ for b_ in mod.kb.bindings
                if tuple(getattr(k, "value", k) for k in b_.keys) == ("down",))
    down.handler(type("E", (), {"app": None})())
    assert mod.STATE.sel_heal is None
    assert mod.STATE.event_sel == mod._sel_key(b)
    mod._heal_selection()
    assert mod.STATE.event_sel == mod._sel_key(b), "the user's move wins"
