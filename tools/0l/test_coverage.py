"""Tests for the 0l coverage report. No network: everything is injected."""
import datetime as dt
import importlib.util
import os
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("coverage_0l", Path(__file__).parent / "coverage.py")
cov = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cov)

DAY = dt.date(2026, 12, 7)   # a Monday


def _t(tid, content, notes=0, desc=""):
    return {"id": tid, "content": content, "description": desc, "note_count": notes}


def _e(eid, desc, minutes, pid=1, start="2026-12-07T10:00:00-08:00"):
    return {"id": eid, "description": desc, "duration": minutes * 60, "project_id": pid, "start": start}


# ── matching ──────────────────────────────────────────────────────────────
def test_key_strips_annotations_and_goal_prefix():
    assert cov.key("😈 1g: Ship it (30) [10] {5} @i447") == "ship it"
    assert cov.key("250 分 「10」 {10}") == "250 分"


@pytest.mark.parametrize("a,b,want", [
    ("fup on hours tracker (20) [10]", "fup on hours tracker", True),        # exact key
    ("Signals / Culture check in: Jonathan/Asha (virtual)", "Signals / Culture check in", True),
    ("register for Tennis", "Tennis", True),                                  # contained, 4+ chars
    ("bball", "bball game", True),
    ("i9", "i9 standup", False),                                              # too short to contain
    ("一起饭", "一起饭 with kids", True),                                      # CJK, no word boundary
    ("中文", "中文课", True),
    ("operating metrics + po goals", "xbox data squads review", False),
    ("make a trip planning agent", "trip planning agent work", True),       # 3/3 shared words
    ("dave call", "josh call", False),                                        # one shared word
    ("", "anything", False),
])
def test_matches(a, b, want):
    assert cov.matches(a, b) is want


def test_exclusions():
    assert cov.task_excluded("deferred: wow revenue split (30) [10] → 2026-12-09")
    assert cov.task_excluded("250 分 「10」 {10}")
    assert cov.task_excluded("117分 -1n + watch v2 done (10) {40}")
    assert cov.task_excluded("😈 -1g") and cov.task_excluded("😈 s سمش")
    assert not cov.task_excluded("Josh catch up")
    assert cov.entry_excluded({"project_id": cov.SLEEP_PROJECT_ID, "description": "睡觉"})
    assert cov.entry_excluded({"project_id": 1, "description": "-1l"})
    assert not cov.entry_excluded({"project_id": 1, "description": ""})


# ── build ─────────────────────────────────────────────────────────────────
def _build(**kw):
    base = dict(completed=[], entries=[])
    base.update(kw)
    return cov.build(DAY, **base)


def test_tasks_to_time_by_link_ledger_and_name():
    r = _build(completed=[_t("a", "linked one"), _t("b", "ledger one"), _t("c", "named one [5]"),
                          _t("d", "nothing here [10]"), _t("g", "😈 1g: a goal")],
               entries=[_e(1, "named one", 30)],
               links={"a": ["99"]}, ledger={"b": 12})
    how = {x["id"]: x["how"] for x in r["t2t"]}
    assert how == {"a": "link", "b": "ledger", "c": "name", "d": None}   # goal card skipped
    assert r["tasks_time"] == 75


def test_near_midnight_entry_counts_for_tasks_to_time_only():
    r = _build(completed=[_t("a", "late night work")],
               entries=[], near_entries=[_e(5, "late night work", 20, start="2026-12-08T00:10:00-08:00")])
    assert r["t2t"][0]["how"] == "name"
    assert r["tt"] == [] and r["time_tasks"] is None


def test_time_to_tasks_weighted_by_minutes_and_exclusions():
    r = _build(completed=[_t("a", "Josh catch up")],
               habits=["新闻"],
               open_tasks=[_t("o", "dave call"), _t("p", "eat lunch with the team")],
               entries=[_e(1, "Josh catch up", 30), _e(2, "新闻", 10), _e(3, "dave call", 20),
                        _e(4, "eat", 40), _e(5, "睡觉", 400, pid=cov.SLEEP_PROJECT_ID),
                        _e(6, "-1l", 5), _e(7, "", 10), _e(8, "linked", 10)],
               entry_tasks={"8": "zz"})
    how = {x["id"]: x["how"] for x in r["tt"]}
    assert how == {"1": "done", "2": "habit", "3": "open", "4": None, "7": None, "8": "link"}
    # open tasks match only on the exact key: "eat" does not hit "eat lunch with the team"
    assert r["time_min"] == 120 and r["time_cov_min"] == 70 and r["time_tasks"] == 58
    assert r["excluded"]["entries"] == 2
    assert [x["desc"] for x in r["tt"] if x["id"] == "7"] == ["(no description)"]


def test_tasks_to_notes_devil_comment_or_url():
    r = _build(completed=[_t("a", "agent work", notes=1), _t("b", "has url", desc="see https://x.y/z"),
                          _t("c", "other comment", notes=1), _t("d", "bare"),
                          _t("g", "😈 1g: goal")],
               comments={"a": [{"content": "😈 I did it"}], "c": [{"content": "dtd-short:abc:😈 x"}]})
    how = {x["id"]: x["how"] for x in r["tn"]}
    assert how == {"a": "😈", "b": "link", "c": None, "d": None, "g": None}   # goal kept here
    assert r["tasks_notes"] == 40


def test_running_entry_counts_to_now():
    e = {"id": 1, "description": "x", "duration": -1000, "project_id": 1}
    assert cov.entry_minutes(e, now=1000 + 600) == 10


# ── rendering ─────────────────────────────────────────────────────────────
def _sample():
    return _build(completed=[_t("a", "Josh catch up [10]"), _t("b", "fup on hours tracker (20) [10]")],
                  entries=[_e(1, "Josh catch up", 30), _e(2, "vibing", 95)])


def test_summary_is_compact_with_one_letter_weekday_and_integer_fen():
    s = cov.summary(_sample())
    lines = s.splitlines()
    assert lines[0] == "coverage M 12/7"
    assert "tasks→time   50%  1/2 (10 分 untimed)" in s
    assert "vibing 1h35m" in s
    assert "$" not in s and len(lines) <= 5


def test_full_lists_every_miss_and_no_overflow_marker():
    f = cov.full(_sample())
    assert "fup on hours tracker  [10 分]" in f
    assert "vibing" in f and "+1" not in f.splitlines()[1]


def test_write_and_cached_reads(tmp_path):
    r = _sample()
    p = cov.write(r, root=tmp_path)
    assert p == tmp_path / "2026" / "12-07-coverage.md"
    text = p.read_text()
    assert "tasks_time: 50" in text and "time_tasks: 24" in text
    summ, mtime = cov.cached_summary(DAY, root=tmp_path)
    assert summ.startswith("coverage M 12/7") and mtime > 0
    assert cov.cached_line(DAY, root=tmp_path) == \
        "coverage M 12/7: tasks→time 50% · time→tasks 24% · tasks→notes 0%"
    assert not list(p.parent.glob(".*.tmp"))
    assert cov.cached_summary(DAY + dt.timedelta(days=1), root=tmp_path) is None


def test_split_day_partitions_with_slack():
    items = [{"t": "2026-12-07T12:00:00-08:00"}, {"t": "2026-12-08T01:00:00-08:00"},
             {"t": "2026-12-08T05:00:00-08:00"}, {"t": None}]
    import time
    old = os.environ.get("TZ")
    os.environ["TZ"] = "America/Los_Angeles"
    time.tzset()
    try:
        on, near = cov.split_day(items, DAY, "t")
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()
    assert on == [items[0]] and near == [items[1]]


def test_gather_injects_fetchers(monkeypatch):
    monkeypatch.setattr(cov, "fetch_completed", lambda d: [
        {**_t("a", "Josh catch up", notes=1), "completed_at": "2026-12-07T19:00:00Z"}])
    monkeypatch.setattr(cov, "fetch_open", lambda: [])
    monkeypatch.setattr(cov, "fetch_entries", lambda d: [_e(1, "Josh catch up", 30)])
    monkeypatch.setattr(cov, "fetch_comments", lambda ts: {"a": [{"content": "😈 ok"}]})
    monkeypatch.setattr(cov, "fetch_links", lambda: ({}, {}))
    monkeypatch.setattr(cov, "fetch_ledger", lambda: {})
    monkeypatch.setattr(cov, "fetch_habits", lambda d: [])
    r = cov.gather(DAY)
    assert (r["tasks_time"], r["time_tasks"], r["tasks_notes"]) == (100, 100, 100)
    assert "no completed-archive for 2026-12-07" in r["warn"]


def test_gather_degrades_when_optional_sources_fail(monkeypatch):
    def boom(*a):
        raise RuntimeError("down")
    monkeypatch.setattr(cov, "fetch_completed", lambda d: [])
    monkeypatch.setattr(cov, "fetch_entries", lambda d: [])
    for name in ("fetch_open", "fetch_comments", "fetch_links", "fetch_ledger"):
        monkeypatch.setattr(cov, name, boom)
    monkeypatch.setattr(cov, "fetch_habits", lambda d: ["x"])
    r = cov.gather(DAY)
    assert any("open tasks unavailable" in w for w in r["warn"])
    assert "task_entries unavailable" in r["warn"] and "estimate ledger unavailable" in r["warn"]


def test_main_no_write_prints_summary(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(cov, "gather", lambda d: _sample())
    monkeypatch.setattr(cov, "REPORT_DIR", tmp_path)
    assert cov.main(["2026-12-07", "--summary", "--no-write"]) == 0
    assert capsys.readouterr().out.startswith("coverage M 12/7")
    assert not list(tmp_path.rglob("*.md"))


def test_phone_form_help_carries_cached_line(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "dtd_forms_cov", Path(__file__).parent.parent / "dtd" / "dtd_forms.py")
    forms = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(forms)
    monkeypatch.setattr(forms, "coverage_line", lambda d: "coverage M 12/7: tasks→time 50%")
    s = forms.spec("0s", today=dt.date(2026, 12, 8))
    pc = [f for f in s["fields"] if f["key"] == "points_checked"][0]
    assert pc["help"].endswith("· coverage M 12/7: tasks→time 50%")
    monkeypatch.setattr(forms, "coverage_line", lambda d: None)
    pc = [f for f in forms.spec("0s", today=dt.date(2026, 12, 8))["fields"] if f["key"] == "points_checked"][0]
    assert pc["help"] == "1 marks 0l done (did-fast), as in the terminal form"
