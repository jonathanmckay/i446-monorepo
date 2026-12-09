"""A meeting's /done is 1分 a minute without the points prompt (JM
2026-12-06: "if it's a meeting and I do enter on the meeting entry or the
currently running timer I want the rate to be 1分 / minute"). Before, a
meeting of any length but 25/50 min fell to the "ask" path, whose ⏎ = 0, so
JM typed the minutes by hand (2026-12-06, IM|JM 1|1: 35 for 35 min)."""
import datetime as dt
import importlib.util
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
TZ = ZoneInfo("America/Los_Angeles")


def _load(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("janus_meeting_rate", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_meeting_rate"] = mod
    spec.loader.exec_module(mod)
    mod.TASK_QUEUE = tmp_path / "no-task-queue.json"
    calls = []
    monkeypatch.setattr(mod, "_run_done_command", lambda app, cmd, flags=None: calls.append((cmd, flags)))
    monkeypatch.setattr(mod, "_run_row_did", lambda app, cmd, key, flags=None, **kw: calls.append((cmd, flags)))
    monkeypatch.setattr(mod, "_done_points_path", lambda desc: "ask")
    monkeypatch.setattr(mod, "toggl_project_code", lambda pid, desc=None: "m5x2")
    monkeypatch.setattr(mod, "_did_flags", lambda: ())
    monkeypatch.setattr(mod, "ask", lambda msg: calls.append(("ASK", msg)))
    return mod, calls


def test_running_meeting_done_credits_calendar_length(tmp_path, monkeypatch):
    """JM 2026-12-09: points are the CALENDAR length, not the time spent, so
    a 30-min meeting run for 35 min (or ended at 20) is worth 30."""
    mod, calls = _load(tmp_path, monkeypatch)
    start = dt.datetime.now(TZ) - dt.timedelta(minutes=35, seconds=10)
    mod.STATE.events = [{"title": "IM|JM 1|1", "start_dt": start, "end_dt": start + dt.timedelta(minutes=30)}]
    mod.STATE.current = {"description": "IM|JM 1|1", "start": start.isoformat(), "project_id": 1}
    mod.STATE.recording = None
    mod._run_current_timer_done(app=None)
    assert mod.STATE.done_target is None, "a meeting must not open the points prompt"
    (cmd, _flags), = calls
    assert cmd.endswith("@m5x2 [30]"), cmd


def test_running_meeting_ended_early_still_calendar_length(tmp_path, monkeypatch):
    mod, calls = _load(tmp_path, monkeypatch)
    start = dt.datetime.now(TZ) - dt.timedelta(minutes=20, seconds=10)
    mod.STATE.events = [{"title": "Staff", "start_dt": start, "end_dt": start + dt.timedelta(minutes=50)}]
    mod.STATE.current = {"description": "Staff", "start": start.isoformat(), "project_id": 1}
    mod.STATE.recording = None
    mod._run_current_timer_done(app=None)
    (cmd, _flags), = calls
    assert cmd.endswith("@m5x2 [60]"), cmd          # 50-min speedy slot


def test_running_non_meeting_still_asks(tmp_path, monkeypatch):
    mod, calls = _load(tmp_path, monkeypatch)
    start = dt.datetime.now(TZ) - dt.timedelta(minutes=35)
    mod.STATE.events = []
    mod.STATE.current = {"description": "read fy2027 plan", "start": start.isoformat(), "project_id": 1}
    mod.STATE.recording = None
    mod._run_current_timer_done(app=None)
    assert mod.STATE.done_target is not None
    assert calls and calls[0][0] == "ASK"


def test_finished_meeting_row_is_answered_with_the_meeting_rate(tmp_path, monkeypatch):
    mod, calls = _load(tmp_path, monkeypatch)
    start = dt.datetime(2026, 12, 6, 10, 0, tzinfo=TZ)
    end = start + dt.timedelta(minutes=40)
    mod._done_with_answer(None, {"desc": "Staff", "start_dt": start, "end_dt": end, "code": "m5x2",
                                 "row_key": "Staff 1000-1040 @m5x2", "entry_ids": [1]}, mod.MEETING_RATE)
    (cmd, flags), = calls
    assert cmd == "Staff 1000-1040 @m5x2 [40]" and "--rate" in flags


def test_finished_row_branch_checks_for_a_meeting_before_asking():
    # The ⌥↵ row path (not unit-callable without a key event): the meeting
    # test must sit right before its "ask" prompt.
    src = (HERE / "janus.py").read_text()
    i = src.index('ask(f\'points for "{desc}" ({item["dur_min"]}m)?')
    head = src[:i]
    j = head.rindex('if path == "ask" and _matches_calendar_event(desc, start, end):')
    assert "MEETING_RATE" in head[j:]
