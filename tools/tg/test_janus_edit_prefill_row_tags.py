"""JM 2026-12-05: "in janus when I select a time entry, I lose the tags
associated with it". The 12-04 fix taught _entry_edit_prefill to emit "#tag"
tokens from item["tags"], but the rows the renderer registers in
STATE.visible_events (what Enter actually edits) never carried "tags", so the
edit line came up tagless. These tests go through the real render path.

Merged rows (several same-desc entries) stay tagless on purpose: their tags
are the union of the sub-entries', and the apply side writes one tag set to
every id, so prefilling it would spread A's tags onto B."""
import datetime as dtm
import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
TZ = ZoneInfo("America/Los_Angeles")


def _load_tui():
    spec = importlib.util.spec_from_file_location("janus_prefill_row_tags", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_prefill_row_tags"] = mod
    spec.loader.exec_module(mod)
    return mod


def _entry(desc, start, end, eid, tags):
    return {"start_dt": start, "end_dt": end, "desc": desc, "project_id": None,
            "running": False, "id": eid, "tags": tags}


def _render(mod, entries):
    today = dtm.datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    mod.STATE.entries = entries
    mod.STATE.entries_yday = []
    mod.STATE.events = []
    mod.STATE.block_points = {}
    mod.STATE.entries_known = True
    mod.STATE.visible_events = []
    mod.detail_window = lambda: (today.replace(hour=10), today.replace(hour=14))
    with patch.object(mod, "_COMPLETED_TODAY", Path("/nonexistent/completed-today.json")):
        mod.render_morning()
    return [it for it in mod.STATE.visible_events
            if isinstance(it, dict) and it.get("kind") == "entry"]


def _t(h, m):
    return dtm.datetime.now(TZ).replace(hour=h, minute=m, second=0, microsecond=0)


def test_selected_entry_prefill_keeps_its_tags():
    mod = _load_tui()
    items = _render(mod, [
        _entry("swim", _t(8, 0), _t(8, 40), 1, ["xk20", "-1"]),
        _entry("email", _t(9, 0), _t(9, 20), 2, ["业写"]),
    ])
    by_id = {it["entry_ids"][0]: it for it in items if len(it["entry_ids"]) == 1}
    assert {1, 2} <= set(by_id), items
    assert "#xk20" in mod._entry_edit_prefill(by_id[1])
    assert "#-1" in mod._entry_edit_prefill(by_id[1])
    assert "#业写" in mod._entry_edit_prefill(by_id[2])


def test_merged_row_prefill_does_not_spread_tags():
    mod = _load_tui()
    items = _render(mod, [
        _entry("中文", _t(8, 10), _t(8, 33), 1, ["xk22"]),
        _entry("中文", _t(8, 33), _t(9, 10), 2, ["xk22", "-2"]),
    ])
    merged = [it for it in items if len(it["entry_ids"]) > 1]
    assert merged, items
    assert "#" not in mod._entry_edit_prefill(merged[0])
