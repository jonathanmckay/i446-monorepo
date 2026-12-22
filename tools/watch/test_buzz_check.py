"""buzz_check: per-slot verdicts from the watch's diag reports, and one
Todoist task per failing cause (JM 2026-12-22). Todoist is always faked."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import buzz_check as bc  # noqa: E402

OK = {"permission": "allowed", "alerts": "on", "sound": "on", "time_sensitive": "on",
      "pending": 60, "delivered": 0, "build": "1"}


def _row(at, **kw):
    r = {**OK, **kw, "at": at}
    r["_at"] = datetime.fromisoformat(at)
    return r


def _t(s):
    return datetime.fromisoformat(s)


def test_nudge_times_are_the_20_minute_grid_inside_0400_to_2200():
    ts = bc.nudge_times(_t("2026-12-15T00:00"), _t("2026-12-15T23:59"))
    assert ts[0] == _t("2026-12-15T04:00") and ts[-1] == _t("2026-12-15T21:40")
    assert len(ts) == 9 * 6


def test_armed_when_a_nudge_was_pending_for_the_slot():
    # 18:40:08Z = 10:40:08 LA: `next` drifts a few seconds past the grid
    v = bc.judge([_row("2026-12-15T10:35:02", next="2026-12-15T18:40:08Z")], _t("2026-12-15T10:40"))
    assert v["verdict"] == "armed" and v["pending"] == 60


def test_next_minutes_late_is_floored_to_the_grid_not_called_skipped():
    v = bc.judge([_row("2026-12-15T10:38:26", next="2026-12-15T18:51:35Z")], _t("2026-12-15T10:40"))
    assert v["verdict"] == "armed"


def test_skipped_when_the_plan_resumes_only_in_the_next_block():
    v = bc.judge([_row("2026-12-15T10:35:00", next="2026-12-15T20:00:05Z")], _t("2026-12-15T10:40"))
    assert v["verdict"] == "skipped"


def test_an_old_report_still_covers_later_slots_as_armed_stale():
    rows = [_row("2026-12-15T06:15:00", next="2026-12-15T14:20:04Z")]
    v = bc.judge(rows, _t("2026-12-15T09:00"))
    assert v["verdict"] == "armed-stale"


def test_denied_permission_is_a_settings_failure_naming_what_is_off():
    v = bc.judge([_row("2026-12-22T10:55:39", permission="denied", alerts="off", sound="off",
                       time_sensitive="off", pending=0, error="Schedule: not authorized")],
                 _t("2026-12-22T11:00"))
    assert v["verdict"] == "fail:settings"
    assert "permission denied" in v["reason"] and "time-sensitive off" in v["reason"]


def test_schedule_error_empty_plan_expired_plan_and_silence():
    t = _t("2026-12-15T10:40")
    assert bc.judge([_row("2026-12-15T10:35:00", error="Schedule: boom", next="2026-12-15T18:40:00Z")],
                    t)["verdict"] == "fail:schedule"
    assert bc.judge([_row("2026-12-15T10:35:00", pending=0)], t)["verdict"] == "fail:empty"
    # 3 pending from 04:00 reach 04:40 at the least; 10:40 is past the plan
    assert bc.judge([_row("2026-12-15T03:58:00", pending=3, next="2026-12-15T12:00:03Z")],
                    t)["verdict"] == "fail:expired"
    assert bc.judge([], t)["verdict"] == "no-report"
    assert bc.judge([_row("2026-12-14T10:00:00", next="2026-12-14T18:00:00Z")], t)["verdict"] == "no-report"


def test_delivered_after_is_evidence_only():
    rows = [_row("2026-12-15T10:35:00", next="2026-12-15T18:40:05Z"),
            _row("2026-12-15T10:55:00", next="2026-12-15T19:00:05Z", delivered=0)]
    v = bc.judge(rows, _t("2026-12-15T10:40"))
    assert v["verdict"] == "armed" and v["delivered_after"] == 0


class FakeTodoist:
    def __init__(self):
        self.created, self.comments, self.closed = [], [], set()

    def create_task(self, content, **kw):
        self.created.append((content, kw))
        return {"id": f"t{len(self.created)}"}

    def get_task(self, tid):
        return {"id": tid, "checked": tid in self.closed}

    def add_comment(self, tid, content):
        self.comments.append((tid, content))


def _denied_rows(day):
    return [_row(f"{day}T{h:02d}:{m:02d}:30", permission="denied", alerts="off", sound="off",
                 time_sensitive="off", pending=0) for h in range(4, 22) for m in (15, 35, 55)]


def test_one_task_per_cause_then_a_comment_a_day_then_a_new_task_once_closed():
    td, state = FakeTodoist(), {}
    rows = _denied_rows("2026-12-21") + _denied_rows("2026-12-22")
    v, acts = bc.run(_t("2026-12-22T11:05"), rows, state, td)
    assert len(td.created) == 1 and "permission denied" in td.created[0][0]
    assert td.created[0][1]["project_id"] == bc.PROJECT_ID and v[-1]["slot"] == "2026-12-22T10:40"
    # same day, later slots: nothing new
    bc.run(_t("2026-12-22T12:05"), rows, state, td)
    assert len(td.created) == 1 and td.comments == []
    # next day, still failing: one comment
    rows += _denied_rows("2026-12-23")
    bc.run(_t("2026-12-23T08:05"), rows, state, td)
    bc.run(_t("2026-12-23T09:05"), rows, state, td)
    assert len(td.created) == 1 and len(td.comments) == 1
    # JM closes the task, the failure continues: a fresh task
    td.closed.add("t1")
    bc.run(_t("2026-12-23T10:05"), rows, state, td)
    assert len(td.created) == 2


def test_healthy_slots_file_nothing_and_slots_are_not_judged_twice():
    td, state = FakeTodoist(), {}
    # a report before the 24 h backfill window, so no slot in it is "no-report"
    rows = [_row("2026-12-14T08:55:00", next="2026-12-14T17:00:05Z"),
            _row("2026-12-15T03:58:00", next="2026-12-15T12:00:05Z")]
    v, _ = bc.run(_t("2026-12-15T09:05"), rows, state, td)
    assert [x["slot"] for x in v][-1] == "2026-12-15T08:40" and td.created == []
    v2, _ = bc.run(_t("2026-12-15T09:25"), rows, state, td)
    assert [x["slot"] for x in v2] == ["2026-12-15T09:00"]
    assert bc.run(_t("2026-12-15T09:26"), rows, state, td) == ([], [])


def test_dry_run_judges_but_never_files():
    td, state = FakeTodoist(), {}
    v, acts = bc.run(_t("2026-12-22T11:05"), _denied_rows("2026-12-22"), state, td, dry=True)
    assert v and acts == [] and td.created == []
