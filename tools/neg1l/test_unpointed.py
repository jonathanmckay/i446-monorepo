import datetime as dt

import unpointed as u


def _row(i, start, end, **kw):
    r = {"type": "entry", "id": str(i), "desc": f"e{i}", "start": start, "end": end,
         "minutes": 10, "project": "i9", "tags": [], "logged": False, "running": False}
    r.update(kw)
    return r


def test_cutoff_is_the_start_of_the_current_two_hour_block():
    assert u.cutoff_for(dt.datetime(2026, 12, 25, 15, 47), None) == "14:00"
    assert u.cutoff_for(dt.datetime(2026, 12, 25, 14, 0), None) == "14:00"
    assert u.cutoff_for(dt.datetime(2026, 12, 25, 1, 30), None) == "00:00"


def test_a_past_day_is_taken_whole():
    now = dt.datetime(2026, 12, 25, 15, 47)
    assert u.cutoff_for(now, dt.date(2026, 12, 24)) == "24:00"
    assert u.cutoff_for(now, dt.date(2026, 12, 25)) == "14:00"


def test_only_finished_unlogged_entries_before_the_cutoff_are_owed():
    rows = [
        _row(1, "09:30", "10:25"),
        _row(2, "10:25", "10:50", logged=True),          # janus already logged it
        _row(3, "13:14", "13:54"),
        _row(4, "13:54", "14:09"),                       # ends inside the current block
        _row(5, "14:10", "", running=True),
        _row(6, "00:00", "07:40", project="睡觉"),        # /0t owns sleep
        {"type": "gap", "start": "10:50", "end": "11:22"},
        {"type": "meeting", "id": "m1", "start": "09:00", "end": "09:30"},
    ]
    assert [e["id"] for e in u.select(rows, "14:00")] == ["1", "3"]


def test_an_id_on_the_shared_ledger_is_not_owed_even_if_the_server_view_is_stale():
    rows = [_row(1, "09:30", "10:25"), _row(2, "10:25", "10:50")]
    assert [e["id"] for e in u.select(rows, "14:00", logged_ids={"1"})] == ["2"]


def test_a_sweep_fill_is_flagged_so_it_is_asked_about_not_priced():
    rows = [_row(1, "09:30", "09:33", tags=["😈"]), _row(2, "09:33", "10:25", tags=["家"])]
    got = u.select(rows, "14:00")
    assert [(e["id"], e["fill"]) for e in got] == [("1", True), ("2", False)]


def test_a_zero_minute_marker_is_not_owed():
    assert u.select([_row(1, "10:50", "10:50", minutes=0)], "14:00") == []


def test_an_entry_that_ran_past_midnight_is_not_this_days():
    assert u.select([_row(1, "23:40", "00:20")], "24:00") == []


def test_day_is_none_for_today_so_the_server_keeps_crossed_off_detection():
    today = dt.date(2026, 12, 25)
    assert u._day(None, today) is None
    assert u._day("2026-12-25", today) is None
    assert u._day("2026-12-24", today) == dt.date(2026, 12, 24)
