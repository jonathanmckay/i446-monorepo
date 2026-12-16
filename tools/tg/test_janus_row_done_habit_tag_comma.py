"""⌥↵ on a finished row keeps the habit tag's own did-fast item.

2026-12-15: "1736-1808 tennis @hcbp #xk88", then ⌥↵, re-created the entry as
"tennis   xk88 32". _done_entry_row appends ", xk88 32" (the tag's minutes, a
second did-fast item) and _run_row_did ran the WHOLE command through
_safe_event_title (added 2026-12-08 for a comma inside an entry's name), which
turned that separator into a space. The name is sanitised where the command
is built; the separators janus adds itself are left alone."""
import asyncio
import datetime as dt
import importlib.util
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
TZ = ZoneInfo("America/Los_Angeles")


class _App:
    def invalidate(self):
        pass


def _load(tmp_path, monkeypatch, path="time"):
    spec = importlib.util.spec_from_file_location("janus_row_done_comma", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_row_done_comma"] = mod
    spec.loader.exec_module(mod)
    mod.TASK_QUEUE = tmp_path / "no-task-queue.json"
    sent = []
    monkeypatch.setattr(mod, "_DONE_CMDS_TODAY", tmp_path / "done-cmds.json")
    monkeypatch.setattr(mod, "run_did_fast_data",
                        lambda text, flags=None, task=None: (sent.append(text), ("ok", {}))[1])
    monkeypatch.setattr(mod, "_enqueue_work", lambda app, label, job, key=None: asyncio.run(job()) or True)
    for name in ("_request_refresh", "flash", "_arm_sel_heal", "_entry_pts_add"):
        monkeypatch.setattr(mod, name, lambda *a, **k: None)
    monkeypatch.setattr(mod, "ask", lambda msg: None)
    monkeypatch.setattr(mod, "_entry_logged", lambda day, ids: False)
    monkeypatch.setattr(mod.entry_points, "claim", lambda *a, **k: None)
    monkeypatch.setattr(mod.entry_points, "move_parts", lambda *a, **k: None)
    monkeypatch.setattr(mod.stale_cuts, "blocked", lambda ids, end: None)
    monkeypatch.setattr(mod.janus_done, "task_for_entries", lambda ids: None)
    monkeypatch.setattr(mod, "_habit_tags", lambda tags: [t for t in tags if t in ("xk88", "其他人")])
    monkeypatch.setattr(mod, "toggl_project_code", lambda pid, desc=None: "hcbp")
    monkeypatch.setattr(mod, "_speedy_meeting_tag", lambda desc, start, end: "")
    monkeypatch.setattr(mod, "_done_points_path", lambda desc: path)
    monkeypatch.setattr(mod, "_did_flags", lambda: ())
    mod.STATE.day_offset = 0
    mod.STATE.entries = []
    return mod, sent


def _row(desc, tags, minutes=32):
    return {"kind": "entry", "raw_desc": desc, "dur_min": minutes, "entry_ids": [7], "project_id": 1,
            "start_dt": dt.datetime(2026, 12, 15, 17, 36, tzinfo=TZ)}, tags


def test_row_done_sends_the_habit_tag_as_its_own_item(tmp_path, monkeypatch):
    mod, sent = _load(tmp_path, monkeypatch)
    item, tags = _row("tennis", ["xk88"])
    mod._done_entry_row(_App(), item, tags=tags, day=dt.datetime.now(TZ).date())
    (text,) = sent
    assert text == "tennis 1736-1808 @hcbp #xk88, xk88 32", text
    # what did-fast would name the entry: the first item, minus its tokens
    assert text.split(",")[0].split(" 1736-1808")[0] == "tennis"


def test_row_done_still_drops_a_comma_inside_the_name(tmp_path, monkeypatch):
    """The 2026-12-08 case stays fixed: 'Book remaining flights,' is one item."""
    mod, sent = _load(tmp_path, monkeypatch)
    item, tags = _row("Book remaining flights, part 2", [])
    mod._done_entry_row(_App(), item, tags=tags, day=dt.datetime.now(TZ).date())
    (text,) = sent
    assert "," not in text and text.startswith("Book remaining flights part 2 1736-1808"), text


def test_answered_points_keep_the_habit_item_too(tmp_path, monkeypatch):
    mod, sent = _load(tmp_path, monkeypatch)
    start = dt.datetime(2026, 12, 15, 17, 36, tzinfo=TZ)
    dtgt = {"desc": "tennis, doubles", "start_dt": start, "end_dt": start + dt.timedelta(minutes=32),
            "code": "hcbp", "suffix": ", xk88 32", "entry_ids": [7],
            "row_key": "tennis doubles 1736-1808 @hcbp #xk88, xk88 32"}
    mod._done_with_answer(_App(), dtgt, "40")
    (text,) = sent
    assert text == "tennis doubles 1736-1808 @hcbp [40], xk88 32", text


def test_kid_answer_command_carries_the_suffix_once(tmp_path, monkeypatch):
    """row_key already ends in the suffix; the kid command used to append it
    again, which the whole-command sanitiser had been hiding."""
    mod, _sent = _load(tmp_path, monkeypatch)
    start = dt.datetime(2026, 12, 15, 17, 0, tzinfo=TZ)
    end = start + dt.timedelta(minutes=30)
    dtgt = {"desc": "math", "start_dt": start, "end_dt": end, "code": "xk87",
            "head": "math 1700-1730 @xk87 #其他人", "suffix": ", 其他人 30",
            "row_key": "math 1700-1730 @xk87 #其他人, 其他人 30"}
    assert mod._kid_done_cmd(dtgt, "xk20", end) == "math 1700-1730 @xk20 #其他人 #xk20, 其他人 30"
    # the running timer: no row, no code
    assert mod._kid_done_cmd({"desc": "math, again", "start_dt": start}, "xk22", end) \
        == "math again 1700-1730 @xk22 #xk22"
