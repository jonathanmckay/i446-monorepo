"""⌥↵ on a row that is already logged credits the habit tags added since.

2026-12-19: "Tennis @hcbp" was logged on 12/18 with no tags (+60). The next
morning JM added #xk88 #其他人 and pressed ⌥↵: "already logged [60]: not
re-running". The guard refused the whole row, so the two tag items could
never be credited, and nothing recorded which tags an entry had been paid
for. Now the tags paid at log time are recorded (lib/entry_points
record_tags) and a later press runs only the ones still owed."""
import asyncio
import datetime as dt
import importlib.util
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
TZ = ZoneInfo("America/Los_Angeles")
DAY = dt.date(2026, 12, 18)


class _App:
    def invalidate(self):
        pass


def _load(tmp_path, monkeypatch, logged=True, paid=None, result=None):
    monkeypatch.setenv("ENTRY_POINTS_DIR", str(tmp_path / "events"))
    spec = importlib.util.spec_from_file_location("janus_tags_later", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_tags_later"] = mod
    spec.loader.exec_module(mod)
    mod.TASK_QUEUE = tmp_path / "no-task-queue.json"
    sent, flashes = [], []
    data = result if result is not None else {"results": [
        {"name": "xk88", "step": "0n", "value": 54}, {"name": "其他人", "step": "0n", "value": 54}]}
    monkeypatch.setattr(mod, "_DONE_CMDS_TODAY", tmp_path / "done-cmds.json")
    monkeypatch.setattr(mod, "run_did_fast_data",
                        lambda text, flags=None, task=None: (sent.append((text, flags)), ("ok", data))[1])
    monkeypatch.setattr(mod, "_enqueue_work", lambda app, label, job, key=None: asyncio.run(job()) or True)
    for name in ("_request_refresh", "_arm_sel_heal", "_entry_pts_add"):
        monkeypatch.setattr(mod, name, lambda *a, **k: None)
    monkeypatch.setattr(mod, "flash", lambda msg, *a, **k: flashes.append(msg))
    monkeypatch.setattr(mod, "ask", lambda msg: None)
    monkeypatch.setattr(mod, "_entry_logged", lambda day, ids: logged)
    monkeypatch.setattr(mod, "_recorded_entry_pts", lambda day, ids: 60)
    monkeypatch.setattr(mod.entry_points, "claim", lambda *a, **k: None)
    monkeypatch.setattr(mod.stale_cuts, "blocked", lambda ids, end: None)
    monkeypatch.setattr(mod.janus_done, "task_for_entries", lambda ids: None)
    monkeypatch.setattr(mod.janus_done, "did_points", lambda r: r.get("value") or 0)
    monkeypatch.setattr(mod, "_habit_tags", lambda tags: [t for t in tags if t in ("xk88", "其他人", "xk26")])
    monkeypatch.setattr(mod, "toggl_project_code", lambda pid, desc=None: "hcbp")
    monkeypatch.setattr(mod, "_speedy_meeting_tag", lambda desc, start, end: "")
    monkeypatch.setattr(mod, "_done_points_path", lambda desc: "time")
    monkeypatch.setattr(mod, "_did_flags", lambda: ("--past-ok",))
    mod.STATE.day_offset = -1
    mod.STATE.entries = []
    if paid is not None:
        mod.entry_points.record_tags(DAY, 7, paid, "test")
    return mod, sent, flashes


def _row(tags):
    return {"kind": "entry", "raw_desc": "Tennis", "dur_min": 54, "entry_ids": [7], "project_id": 1,
            "start_dt": dt.datetime(2026, 12, 18, 16, 8, tzinfo=TZ)}, tags


def test_tags_added_after_the_log_are_credited_without_the_entry_item(tmp_path, monkeypatch):
    mod, sent, _ = _load(tmp_path, monkeypatch, paid=[])
    item, tags = _row(["xk88", "其他人"])
    mod._done_entry_row(_App(), item, tags=tags, day=DAY)
    ((text, flags),) = sent
    assert text == "xk88 54 12/18, 其他人 54 12/18", text       # no "Tennis 1608-1702": that was paid
    assert "--no-stop" in flags and "--past-ok" in flags
    assert mod.entry_points.tags_for_day(DAY)["7"] == {"xk88", "其他人"}
    assert mod.entry_points.parts_for_day(DAY)["7"] == {"tag:xk88": 54, "tag:其他人": 54}


def test_a_second_press_adds_nothing(tmp_path, monkeypatch):
    mod, sent, flashes = _load(tmp_path, monkeypatch, paid=[])
    item, tags = _row(["xk88", "其他人"])
    mod._done_entry_row(_App(), item, tags=tags, day=DAY)
    mod._done_entry_row(_App(), item, tags=tags, day=DAY)
    assert len(sent) == 1
    assert "not re-running" in flashes[-1]


def test_only_the_tag_not_yet_paid_runs(tmp_path, monkeypatch):
    mod, sent, _ = _load(tmp_path, monkeypatch, paid=["xk88"],
                         result={"results": [{"name": "其他人", "step": "0n", "value": 54}]})
    item, tags = _row(["xk88", "其他人"])
    mod._done_entry_row(_App(), item, tags=tags, day=DAY)
    assert [t for t, _ in sent] == ["其他人 54 12/18"]


def test_a_row_with_no_tag_record_asks_for_a_second_press(tmp_path, monkeypatch):
    """Logged before the record existed, or by another client: the tags may
    have been paid, so the first press only says so."""
    mod, sent, flashes = _load(tmp_path, monkeypatch, paid=None)
    item, tags = _row(["xk88", "其他人"])
    mod._done_entry_row(_App(), item, tags=tags, day=DAY)
    assert sent == [] and "xk88, 其他人" in flashes[-1] and "again" in flashes[-1]
    mod._done_entry_row(_App(), item, tags=tags, day=DAY)
    assert [t for t, _ in sent] == ["xk88 54 12/18, 其他人 54 12/18"]


def test_a_kid_tag_the_day_close_sweep_pays_is_never_offered_unrecorded(tmp_path, monkeypatch):
    """0t kid-time pays a #xk26 on any project and marks the entry logged: with
    no tag record, a second press must not pay those minutes again."""
    mod, sent, flashes = _load(tmp_path, monkeypatch, paid=None)
    item, tags = _row(["xk26"])
    mod._done_entry_row(_App(), item, tags=tags, day=DAY)
    mod._done_entry_row(_App(), item, tags=tags, day=DAY)
    assert sent == [] and "not re-running" in flashes[-1]


def test_first_log_records_the_tags_it_paid(tmp_path, monkeypatch):
    mod, sent, _ = _load(tmp_path, monkeypatch, logged=False)
    item, tags = _row(["xk88"])
    mod._done_entry_row(_App(), item, tags=tags, day=DAY)
    assert sent[0][0] == "Tennis 1608-1702 @hcbp #xk88 12/18, xk88 54 12/18"
    assert mod.entry_points.tags_for_day(DAY)["7"] == {"xk88"}


def test_first_log_with_no_tags_is_recorded_as_none_paid(tmp_path, monkeypatch):
    mod, _, _ = _load(tmp_path, monkeypatch, logged=False)
    item, tags = _row([])
    mod._done_entry_row(_App(), item, tags=tags, day=DAY)
    assert mod.entry_points.tags_for_day(DAY)["7"] == set()


def test_a_tag_did_fast_hands_back_stays_owed(tmp_path, monkeypatch):
    """The real run, 2026-12-19: "xk88 54 12/18, 其他人 54 12/18" credited 其他人
    and returned xk88 as agent_needed (no route for a bare xk88 item). Only
    其他人 is recorded as paid; xk88 is named in the flash, not hidden."""
    mod, sent, flashes = _load(tmp_path, monkeypatch, paid=[], result={
        "results": [{"name": "其他人", "step": "0n", "value": 54}],
        "agent_needed": [{"name": "xk88 54 12/18", "reason": "no match, needs domain disambiguation"}]})
    item, tags = _row(["xk88", "其他人"])
    mod._done_entry_row(_App(), item, tags=tags, day=DAY)
    assert mod.entry_points.tags_for_day(DAY)["7"] == {"其他人"}
    assert mod.entry_points.parts_for_day(DAY)["7"] == {"tag:其他人": 54}
    assert "not credited: xk88" in flashes[-1]
