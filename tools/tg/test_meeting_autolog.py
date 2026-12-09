"""JM 2026-12-09: ended meetings log themselves (opt-out), past only; ^X on an
auto row reverses its points. See meeting_autolog.py's docstring."""
import asyncio
import datetime as dtm
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "lib"))
TZ = ZoneInfo("America/Los_Angeles")

import janus as J  # noqa: E402
import meeting_autolog as M  # noqa: E402
import meeting_autolog_ledger as L  # noqa: E402

NOW = dtm.datetime.now(TZ).replace(hour=12, minute=0, second=0, microsecond=0)


def ev(title, h, m=0, dur=30, cal="Outlook", **kw):
    s = NOW.replace(hour=h, minute=m)
    return {"title": title, "start_dt": s, "end_dt": s + dtm.timedelta(minutes=dur),
            "calendar": cal, "transparency": "opaque", "all_day": False, **kw}


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "ROOT", tmp_path)
    return tmp_path


# ─── candidate selection ────────────────────────────────────────────────────

def test_only_ended_events_are_candidates():
    todo, _ = M.candidates([ev("Past 1:1", 10), ev("Now sync", 11, 45), ev("Later", 14)], NOW, {})
    assert [e["title"] for e in todo] == ["Past 1:1"]


def test_grace_window_holds_a_just_ended_meeting():
    todo, _ = M.candidates([ev("Just ended", 11, 29)], NOW, {})   # ends 11:59
    assert todo == []


@pytest.mark.parametrize("title", ["Lunch hold ", "Wednesday Hold", "Focus time",
                                   "Canceled: Sync", "OOF", "Commute"])
def test_placeholders_skipped(title):
    todo, overlap = M.candidates([ev(title, 9)], NOW, {})
    assert todo == [] and overlap == []


def test_real_hold_meeting_is_kept():
    todo, _ = M.candidates([ev("Hold with Jacob Andreou", 9)], NOW, {})
    assert len(todo) == 1


def test_declined_and_transparent_and_all_day_skipped():
    evs = [ev("Declined", 8, self_response="declined"),
           ev("Free", 9, transparency="transparent"),
           ev("Allday", 10, all_day="True")]
    assert M.candidates(evs, NOW, {}) == ([], [])


def test_double_booked_left_for_manual():
    todo, overlap = M.candidates([ev("A", 9), ev("B", 9, 15)], NOW, {})
    assert todo == [] and {e["title"] for e in overlap} == {"A", "B"}


def test_lunch_hold_does_not_block_a_real_meeting():
    todo, _ = M.candidates([ev("Lunch hold", 9), ev("Real", 9)], NOW, {})
    assert [e["title"] for e in todo] == ["Real"]


def test_ledger_entries_never_reconsidered():
    e = ev("Past 1:1", 10)
    led = {L.event_key(e["title"], e["start_dt"], e["end_dt"]): {"status": "deleted"}}
    assert M.candidates([e], NOW, led) == ([], [])


def test_unmapped_calendar_skipped(monkeypatch):
    monkeypatch.setattr(J, "gcal_project_code", lambda e: None)
    assert M.candidates([ev("x", 9)], NOW, {}) == ([], [])


def test_yesterday_event_never_logged():
    e = ev("Old", 9)
    e["start_dt"] -= dtm.timedelta(days=1)
    e["end_dt"] -= dtm.timedelta(days=1)
    assert M.candidates([e], NOW, {}) == ([], [])


# ─── command ────────────────────────────────────────────────────────────────

def test_command_strips_at_and_hash_and_tags_auto():
    c = M.did_command(ev("Sync @foo #3, part 2", 9, dur=25))
    assert c.startswith("Sync foo 3 part 2 0900-0925 @i9")
    assert c.endswith("[30] #auto")


# ─── run(): reads and writes ────────────────────────────────────────────────

def _patch_run(monkeypatch, events, entries=None, toggl_err=None):
    monkeypatch.setattr(M, "fetch_events", lambda ds: events)
    calls = {"toggl": 0, "did": []}

    def fe(day):
        calls["toggl"] += 1
        if toggl_err:
            raise toggl_err
        return entries or []
    monkeypatch.setattr(M, "fetch_entries", fe)
    monkeypatch.setattr(M, "log_event", lambda e, d, n: calls["did"].append(e["title"])
                        or {"status": "logged", "cmd": "x", "ids": ["1"]})

    class FakeDT(dtm.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz else NOW.replace(tzinfo=None)
    monkeypatch.setattr(M.dt, "datetime", FakeDT)
    return calls


def test_no_candidates_means_no_toggl_call(monkeypatch):
    calls = _patch_run(monkeypatch, [ev("Later", 14)])
    assert M.run() == 0 and calls["toggl"] == 0


def test_failed_toggl_read_logs_nothing(monkeypatch, ledger_dir):
    calls = _patch_run(monkeypatch, [ev("Past", 9)], toggl_err=RuntimeError("402"))
    assert M.run() == 1
    assert calls["did"] == [] and L.load(NOW.date()) == {}


def test_covered_recorded_uncovered_logged(monkeypatch):
    covered, free = ev("Covered", 9), ev("Free", 10)
    entry = {"start_dt": covered["start_dt"], "end_dt": covered["end_dt"], "desc": "x", "id": 5}
    calls = _patch_run(monkeypatch, [covered, free], entries=[entry])
    M.run()
    assert calls["did"] == ["Free"]
    led = L.load(NOW.date())
    assert led[L.event_key("Covered", covered["start_dt"], covered["end_dt"])]["status"] == "covered"
    assert led[L.event_key("Free", free["start_dt"], free["end_dt"])]["status"] == "logged"


def test_second_run_is_idempotent(monkeypatch):
    calls = _patch_run(monkeypatch, [ev("Free", 10)])
    M.run()
    M.run()
    assert calls["did"] == ["Free"]


# ─── janus ^X refund ────────────────────────────────────────────────────────

def test_ctrl_x_on_auto_entry_queues_undo(monkeypatch, ledger_dir):
    day = NOW.date()
    L.mark(day, "0900-0930 x", status="logged", ids=["42"], journal="/j/001.jsonl", pts=30)
    jobs = []
    monkeypatch.setattr(J, "_enqueue_work", lambda app, label, job, key=None: jobs.append(job))
    ran = []
    monkeypatch.setattr(J.subprocess, "run", lambda args, **kw: ran.append(args)
                        or subprocess.CompletedProcess(args, 0, "{}", ""))
    monkeypatch.setattr(J, "_request_refresh", lambda *a: None)

    class App:
        def invalidate(self):
            pass
    J._refund_auto_meeting(App(), {"start_dt": NOW}, [42])
    assert len(jobs) == 1
    asyncio.run(jobs[0]())
    assert ran and ran[0][-2:] == ["--undo", "/j/001.jsonl"]
    assert L.load(day)["0900-0930 x"]["status"] == "deleted"


def test_ctrl_x_on_manual_entry_does_nothing(monkeypatch):
    jobs = []
    monkeypatch.setattr(J, "_enqueue_work", lambda *a, **k: jobs.append(a))
    J._refund_auto_meeting(None, {"start_dt": NOW}, [99])
    assert jobs == []


def test_auto_tag_shows_as_chip():
    assert J._visible_tags(["auto"]) == ["auto"]
