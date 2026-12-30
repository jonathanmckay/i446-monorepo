#!/usr/bin/env python3
"""Tests for janus mobile (tools/janus/mobile.py) — timeline building,
gap splitting at 地支 boundaries, and the double-log ledger guard."""
import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent


def _load():
    spec = importlib.util.spec_from_file_location("janus_mobile", HERE / "mobile.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_mobile"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def jm(tmp_path, monkeypatch):
    mod = _load()
    monkeypatch.setattr(mod, "STATE_DIR", tmp_path)
    # Isolate from the REAL ~/.local/state/jm/task-queue.json (2026-08-15:
    # _resolvable_points reads it directly) — without this every test using
    # log_entry/done_current implicitly depended on today's live task queue
    # NOT happening to contain a matching description, which is exactly the
    # kind of coincidental-pass this suite shouldn't rely on. Points at a
    # nonexistent path by default (_resolvable_points treats a read failure
    # as "no match", same as an empty queue); tests that need a real match
    # write their own file at this path.
    monkeypatch.setattr(mod, "TASK_QUEUE", tmp_path / "task-queue.json")
    # Never touch the live Neon workbook: build_timeline reads 0分 D plus
    # the G:O block cells (2026-10-04), each a real ssh round trip from a
    # dev box. Tests that need values patch excel.read themselves.
    from neon import excel
    monkeypatch.setattr(excel, "read", lambda *a, **k: {"ok": False})
    # The habit strip (2026-11-10) adds lookup_row + read_range round trips
    # on every non-lite today build; stub them too or the suite hits the
    # live daemon.
    monkeypatch.setattr(excel, "lookup_row", lambda *a, **k: None)
    monkeypatch.setattr(excel, "read_range", lambda *a, **k: {"ok": False})
    # log_entry looks the swiped entry up for its HHMM-HHMM range
    # (2026-11-01); no network here — tests that want a range stub their own.
    monkeypatch.setattr(mod.toggl_api, "get_entries", lambda **kw: [])
    return mod


def _entry(jm, sh, sm, eh, em, desc="work", code="i9", eid="1"):
    today = dt.datetime.now(jm.TZ).date()
    mk = lambda h, m: dt.datetime.combine(today, dt.time(h, m), jm.TZ)
    return {"id": eid, "desc": desc, "project": code,
            "color": jm.COLORS.get(code, jm.DEFAULT_COLOR),
            "start": mk(sh, sm), "end": mk(eh, em), "running": False}


def test_gap_splits_at_block_boundaries(jm, monkeypatch):
    """A long untracked stretch must be split into per-block gaps with the
    地支 dividers BETWEEN the pieces, not stacked above one huge gap."""
    e = _entry(jm, 7, 0, 7, 30)
    monkeypatch.setattr(jm, "_fetch_today", lambda: [e])
    monkeypatch.setattr(jm._dt, "datetime", jm._dt.datetime)  # no-op, keep real now

    now = dt.datetime.now(jm.TZ)
    if now.hour < 8:
        pytest.skip("needs the 巳 boundary to have passed for a stable assert")
    tl = jm.build_timeline()
    rows = tl["rows"]
    kinds = [(r["type"], r.get("label") or r.get("start")) for r in rows]
    # gap 00:00-04:00, divider 卯, gap 04:00-06:00, divider 辰, gap 06:00-07:00,
    # then the entry.
    assert kinds[0] == ("gap", "00:00")
    assert kinds[1] == ("divider", "卯 04:00")
    assert kinds[2] == ("gap", "04:00")
    assert kinds[3] == ("divider", "辰 06:00")
    assert kinds[4] == ("gap", "06:00")
    entry_idx = next(i for i, r in enumerate(rows) if r["type"] == "entry")
    assert rows[entry_idx]["minutes"] == 30
    assert rows[entry_idx - 1]["type"] in ("gap", "divider")


def test_short_gaps_hidden(jm, monkeypatch):
    e1 = _entry(jm, 6, 0, 6, 30, eid="1")
    e2 = _entry(jm, 6, 32, 7, 0, eid="2")  # 2-min gap < MIN_GAP_MIN
    monkeypatch.setattr(jm, "_fetch_today", lambda: [e1, e2])
    tl = jm.build_timeline()
    gaps = [r for r in tl["rows"] if r["type"] == "gap"
            and r["start"] == "06:30"]
    assert not gaps, "sub-threshold gaps must not render"


def test_ledger_blocks_double_log(jm, monkeypatch):
    calls = []
    def fake_run(cmd, **kw):
        calls.append(cmd)
        class P:
            returncode = 0
            stdout = json.dumps({"results": [{"step": "0n"}]})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    r1 = jm.log_entry("e1", "新闻", 25, "hcmc")
    assert r1["ok"] and r1["step"] == "0n" and len(calls) == 1
    r2 = jm.log_entry("e1", "新闻", 25, "hcmc")
    assert r2.get("already") is True and len(calls) == 1, \
        "second swipe on the same entry must not re-run did-fast"


def test_log_entry_strips_separators_from_desc(jm, monkeypatch):
    """2026-12-08: an entry named "Book remaining flights," went to did-fast
    as "Book remaining flights, 1657-1714 @i444 [20]"; did-fast split on the
    comma and the second item ("1657-1714 @i444 [20]") had no name."""
    seen = {}
    def fake_run(cmd, **kw):
        seen["text"] = cmd[-1]
        class P:
            returncode = 0
            stdout = json.dumps({"results": [{"step": "variable"}]})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    jm.log_entry("e9", "Book remaining flights,", 17, "i444", points="20")
    assert seen["text"] == "Book remaining flights [20] @i444"


def test_log_entry_passes_minutes_and_project(jm, monkeypatch):
    seen = {}
    def fake_run(cmd, **kw):
        seen["text"] = cmd[-1]
        class P:
            returncode = 0
            stdout = json.dumps({"results": [{"step": "variable"}]})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    # An entry that is neither a task nor time-based asks first (JM
    # 2026-10-28, lib/janus_done.py); the answer rides as [N].
    r = jm.log_entry("e9", "leadership offsite", 83, "i9")
    assert r == {"ok": True, "needs_points": True, "desc": "leadership offsite", "minutes": 83}
    assert "text" not in seen, "must not run did-fast before the answer"
    jm.log_entry("e9", "leadership offsite", 83, "i9", points="2/m")
    assert seen["text"] == "leadership offsite [166] @i9"


def test_fill_gap_rejects_bad_times(jm):
    assert jm.fill_gap("x", "10:00", "09:00")["ok"] is False
    assert jm.fill_gap("x", "junk", "09:00")["ok"] is False


def test_fill_gap_no_end_starts_running_timer(jm, monkeypatch):
    """The add-entry dialog's default (start now, ongoing) must hit
    start_timer, not create_entry — no fixed duration to compute."""
    seen = {}
    def fake_start(description, project_id=None, tags=None, start_time=None):
        seen["description"] = description
        seen["project_id"] = project_id
        seen["start_time"] = start_time
        return {"id": 1}
    monkeypatch.setattr(jm.toggl_api, "start_timer", fake_start)
    r = jm.fill_gap("standup @i9", "now", "")
    assert r["ok"] is True
    assert r["running"] is True
    assert r["project"] == "i9"
    assert seen["description"] == "standup"
    assert seen["start_time"] is None  # "now" -> let Toggl stamp server-side


def test_fill_gap_no_end_with_explicit_start_backdates_running_timer(jm, monkeypatch):
    seen = {}
    def fake_start(description, project_id=None, tags=None, start_time=None):
        seen["start_time"] = start_time
        return {"id": 1}
    monkeypatch.setattr(jm.toggl_api, "start_timer", fake_start)
    r = jm.fill_gap("x", "09:15", "")
    assert r["ok"] is True
    assert seen["start_time"] is not None
    assert "T09:15:00" in seen["start_time"]


def test_habit_tags_filters_to_known_habits(jm):
    """Only tags naming real habits get secondary logs; Toggl meta tags and
    junk resolve to nothing (feature 2026-07-27: run tagged 其他人 credits
    both ledgers)."""
    got = jm.habit_tags(["其他人", "-3", "冥想", "not-a-habit"])
    assert "其他人" in got and "冥想" in got
    assert "-3" not in got and "not-a-habit" not in got


def test_log_entry_appends_habit_tag_items(jm, monkeypatch):
    seen = {}
    def fake_run(cmd, **kw):
        seen["text"] = cmd[-1]
        class P:
            returncode = 0
            stdout = __import__("json").dumps({"results": [
                {"name": "run", "step": "variable"},
                {"name": "其他人", "step": "0n"}]})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    monkeypatch.setattr(jm, "habit_tags", lambda tags: [t for t in tags if t == "其他人"])
    r = jm.log_entry("e2", "run", 61, "hcbp", tags=["其他人", "-3"])
    assert seen["text"] == "run 61 @hcbp, 其他人 61"
    assert r["ok"] and r["tag_steps"] == ["其他人→0n"]


# ---------------------------------------------------------------------------
# edit_entry / split_entry (2026-08-06 feature — swipe-left edit, split top/bottom)
# ---------------------------------------------------------------------------

def _raw_entry(jm, sh, sm, eh, em, desc="work", pid=None, eid=1, tags=None):
    """A raw Toggl API entry dict (the true, un-clipped shape get_entries
    returns), today, [sh:sm, eh:em)."""
    today = dt.datetime.now(jm.TZ).date()
    st = dt.datetime.combine(today, dt.time(sh, sm), jm.TZ)
    en = dt.datetime.combine(today, dt.time(eh, em), jm.TZ)
    return {"id": eid, "description": desc, "start": st.isoformat(),
            "stop": en.isoformat(), "duration": int((en - st).total_seconds()),
            "project_id": pid, "tags": tags or []}


def _raw_running(jm, sh, sm, desc="work", pid=None, eid=1):
    today = dt.datetime.now(jm.TZ).date()
    st = dt.datetime.combine(today, dt.time(sh, sm), jm.TZ)
    return {"id": eid, "description": desc, "start": st.isoformat(),
            "stop": None, "duration": -1, "project_id": pid, "tags": []}


def _raw_cross_midnight(jm, desc="睡觉", eid=1, pid=None):
    """Starts 23:30 yesterday, ends 06:00 today — the nightly 睡觉 case the
    2026-08-06 review flagged: the timeline row displays a clipped
    start="00:00" (see _fetch_today), which does NOT match this entry's true
    start, so any edit that resubmits that clipped value must be refused."""
    today = dt.datetime.now(jm.TZ).date()
    yesterday = today - dt.timedelta(days=1)
    st = dt.datetime.combine(yesterday, dt.time(23, 30), jm.TZ)
    en = dt.datetime.combine(today, dt.time(6, 0), jm.TZ)
    return {"id": eid, "description": desc, "start": st.isoformat(),
            "stop": en.isoformat(), "duration": int((en - st).total_seconds()),
            "project_id": pid, "tags": []}


def test_edit_desc_only_does_not_touch_time(jm, monkeypatch):
    e = _raw_entry(jm, 9, 0, 9, 30, desc="old", eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    calls = []
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: calls.append((eid, f)))
    monkeypatch.setattr(jm.toggl_api, "trim_range",
                        lambda *a, **kw: pytest.fail("trim_range must not run for a desc-only edit"))
    r = jm.edit_entry("1", "new desc", "09:00", "09:30", "")
    assert r["ok"]
    assert calls == [(1, {"description": "new desc"})]


def test_edit_time_change_trims_then_updates(jm, monkeypatch):
    e = _raw_entry(jm, 9, 0, 9, 30, eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    order = []
    monkeypatch.setattr(jm.toggl_api, "trim_range",
                        lambda s, en, exclude_ids=None: order.append(("trim", s, en, exclude_ids)))
    monkeypatch.setattr(jm.toggl_api, "update_entry",
                        lambda eid, **f: order.append(("update", eid, f)))
    r = jm.edit_entry("1", "work", "09:00", "10:00", "")
    assert r["ok"]
    assert [c[0] for c in order] == ["trim", "update"]
    assert order[0][3] == {1}  # excludes the entry's own id from being trimmed against itself
    assert order[1][2]["duration"] == 3600


def test_edit_rejects_cross_midnight_time_change(jm, monkeypatch):
    """The timeline shows this row's start as a clipped '00:00' — resubmitting
    that value (unchanged, from the user's perspective) must not be treated
    as a no-op; it differs from the true start (23:30 yesterday) and must be
    refused rather than silently truncating real overnight minutes."""
    e = _raw_cross_midnight(jm, eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    monkeypatch.setattr(jm.toggl_api, "trim_range",
                        lambda *a, **kw: pytest.fail("must not trim a cross-midnight entry"))
    monkeypatch.setattr(jm.toggl_api, "update_entry",
                        lambda *a, **kw: pytest.fail("must not move a cross-midnight entry's time"))
    r = jm.edit_entry("1", "睡觉", "00:00", "06:00", "")
    assert not r["ok"] and "cross-midnight" in r["error"]


def test_edit_rejects_retime_of_already_logged_entry(jm, monkeypatch):
    e = _raw_entry(jm, 9, 0, 9, 30, eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    jm._ledger_add(dt.datetime.now(jm.TZ).date(), "1", "already credited")
    r = jm.edit_entry("1", "work", "09:00", "10:00", "")
    assert not r["ok"] and "logged" in r["error"]


def test_edit_rejects_retime_that_would_overlap_a_logged_entry(jm, monkeypatch):
    """Retiming entry 1 into entry 2's span would make trim_range() delete/
    shrink entry 2 (already credited) and hand its remainder a brand-new,
    unlogged id — the exact mechanism behind the 2026-08-06 xk87 triple-credit
    bug, just via edit instead of the comma-split parser."""
    target = _raw_entry(jm, 9, 0, 9, 30, eid=1)
    other = _raw_entry(jm, 9, 45, 10, 15, eid=2)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [target, other])
    jm._ledger_add(dt.datetime.now(jm.TZ).date(), "2", "already credited")
    r = jm.edit_entry("1", "work", "09:00", "10:00", "")
    assert not r["ok"] and "overlap" in r["error"]


def test_edit_running_entry_allows_start_change_only(jm, monkeypatch):
    # 00:10 start moved to 00:05, not 09:00 to 08:45: a start later than the
    # wall clock is refused, so the old times failed on any run before 09:00.
    e = _raw_running(jm, 0, 10, eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    calls = []
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: calls.append((eid, f)))
    monkeypatch.setattr(jm.toggl_api, "trim_range",
                        lambda *a, **kw: pytest.fail("must not trim a running entry"))
    r = jm.edit_entry("1", "work", "00:05", "now", "")
    assert r["ok"]
    assert len(calls) == 1
    eid, fields = calls[0]
    assert eid == 1 and set(fields) == {"description", "start"}


def _running_since(jm, minutes_ago, eid=1):
    """A running entry that started `minutes_ago` back; skips the minutes
    after midnight when that would be yesterday (cross-midnight is its own rule)."""
    now = dt.datetime.now(jm.TZ).replace(second=0, microsecond=0)
    st = now - dt.timedelta(minutes=minutes_ago)
    if st.date() != now.date():
        pytest.skip("too close to midnight for a same-day running entry")
    return now, st, {"id": eid, "description": "work", "start": st.isoformat(),
                     "stop": None, "duration": -1, "project_id": None, "tags": []}


def test_edit_running_entry_end_time_stops_it(jm, monkeypatch):
    """2026-12-29 (JM: "janus ios won't let me edit currently running
    event"): the phone sent end=1600 on a running entry twice on 12-26 and
    got "still running — stop it first". An end now stops the entry there,
    with the description change kept, and without a trim."""
    now, st, e = _running_since(jm, 60)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    calls = []
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: calls.append((eid, f)))
    monkeypatch.setattr(jm.toggl_api, "trim_range",
                        lambda *a, **kw: pytest.fail("must not trim when stopping the running entry"))
    end = now - dt.timedelta(minutes=20)
    r = jm.edit_entry("1", "lego", st.strftime("%H:%M"), end.strftime("%H%M"), "")
    assert r["ok"], r
    (eid, fields), = calls
    assert eid == 1 and set(fields) == {"description", "stop", "duration"}
    assert fields["description"] == "lego"
    assert jm._parse_iso(fields["stop"]) == end and fields["duration"] == 40 * 60


def test_edit_running_entry_end_and_start_together(jm, monkeypatch):
    now, st, e = _running_since(jm, 60)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    calls = []
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: calls.append((eid, f)))
    new_st, end = st + dt.timedelta(minutes=10), now - dt.timedelta(minutes=20)
    r = jm.edit_entry("1", "work", new_st.strftime("%H:%M"), end.strftime("%H:%M"), "")
    assert r["ok"], r
    fields = calls[0][1]
    assert jm._parse_iso(fields["start"]) == new_st and jm._parse_iso(fields["stop"]) == end
    assert fields["duration"] == 30 * 60


def test_edit_running_entry_rejects_end_before_start_or_in_future(jm, monkeypatch):
    now, st, e = _running_since(jm, 60)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    monkeypatch.setattr(jm.toggl_api, "update_entry",
                        lambda *a, **kw: pytest.fail("a refused edit must not write"))
    r = jm.edit_entry("1", "work", st.strftime("%H:%M"), (st - dt.timedelta(minutes=5)).strftime("%H:%M"), "")
    assert not r["ok"] and "after start" in r["error"]
    future = now + dt.timedelta(minutes=30)
    if future.date() == now.date():
        r = jm.edit_entry("1", "work", st.strftime("%H:%M"), future.strftime("%H:%M"), "")
        assert not r["ok"] and "future" in r["error"]


def test_edit_running_entry_blank_end_keeps_it_running(jm, monkeypatch):
    now, st, e = _running_since(jm, 60)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    calls = []
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: calls.append((eid, f)))
    r = jm.edit_entry("1", "renamed", st.strftime("%H:%M"), "", "")
    assert r["ok"] and calls == [(1, {"description": "renamed"})]


def test_split_top_shrinks_original_to_earlier_chunk(jm, monkeypatch):
    """id-ownership must follow the desktop TUI's ^P convention: the id
    always stays with the temporally EARLIER piece. For split-top, the chunk
    (first 10m) IS the earlier piece, so the original id shrinks to become
    it; the remainder is the new entry."""
    e = _raw_entry(jm, 9, 0, 9, 30, pid=5, eid=1, tags=["t"])  # 30min → chunk=10
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    calls = []
    monkeypatch.setattr(jm.toggl_api, "create_entry", lambda *a: calls.append(("create", a)))
    monkeypatch.setattr(jm.toggl_api, "update_entry",
                        lambda eid, **f: calls.append(("update", eid, f)))
    r = jm.split_entry("1", "top")
    assert r["ok"] and r["chunk_minutes"] == 10
    assert [c[0] for c in calls] == ["create", "update"], \
        "the new (later) piece must be created BEFORE the original is shrunk"
    _, (desc, start_iso, stop_iso, dur, pid, tags) = calls[0]
    assert dur == 1200 and pid == 5 and tags == ["t"]  # remainder: 09:10-09:30, 20min
    assert calls[1][1] == 1 and calls[1][2]["duration"] == 600  # original → 09:00-09:10


def test_split_returns_new_entry_id(jm, monkeypatch):
    """iOS opens the new (later) piece's edit sheet after a keep-top split
    (2026-12-25), so the response carries its id."""
    e = _raw_entry(jm, 9, 0, 9, 30, eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    monkeypatch.setattr(jm.toggl_api, "create_entry", lambda *a: {"id": 4242})
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: None)
    assert jm.split_entry("1", "top")["new_id"] == "4242"


def test_split_bottom_shrinks_original_to_earlier_remainder(jm, monkeypatch):
    e = _raw_entry(jm, 9, 0, 9, 30, eid=1)  # 30min → chunk=10
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    calls = []
    monkeypatch.setattr(jm.toggl_api, "create_entry", lambda *a: calls.append(("create", a)))
    monkeypatch.setattr(jm.toggl_api, "update_entry",
                        lambda eid, **f: calls.append(("update", eid, f)))
    r = jm.split_entry("1", "bottom")
    assert r["ok"]
    _, (desc, start_iso, stop_iso, dur, pid, tags) = calls[0]
    assert dur == 600  # new entry = the LATER chunk: 09:20-09:30
    assert calls[1][1] == 1 and calls[1][2]["duration"] == 1200  # original → remainder 09:00-09:20


def test_split_chunk_scales_down_for_short_entries(jm, monkeypatch):
    e = _raw_entry(jm, 9, 0, 9, 7, eid=1)  # 7min → chunk=5 per _split_chunk_minutes
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    monkeypatch.setattr(jm.toggl_api, "create_entry", lambda *a: None)
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda *a, **k: None)
    r = jm.split_entry("1", "top")
    assert r["ok"] and r["chunk_minutes"] == 5


def test_split_refuses_when_duration_equals_its_own_chunk(jm, monkeypatch):
    e = _raw_entry(jm, 9, 0, 9, 1, eid=1)  # 1min entry → chunk=1 → refuse (0 remainder)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    r = jm.split_entry("1", "top")
    assert not r["ok"] and "too short" in r["error"]


def test_split_refuses_running(jm, monkeypatch):
    e = _raw_running(jm, 9, 0, eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    r = jm.split_entry("1", "top")
    assert not r["ok"] and "running" in r["error"]


def test_split_refuses_cross_midnight(jm, monkeypatch):
    e = _raw_cross_midnight(jm, eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    r = jm.split_entry("1", "top")
    assert not r["ok"] and "cross-midnight" in r["error"]


def test_split_refuses_already_logged(jm, monkeypatch):
    e = _raw_entry(jm, 9, 0, 9, 30, eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    jm._ledger_add(dt.datetime.now(jm.TZ).date(), "1", "already credited")
    r = jm.split_entry("1", "top")
    assert not r["ok"] and "logged" in r["error"]


# ---------------------------------------------------------------------------
# Calendar events → convertible rows (2026-08-14 feature: ports janus.py's
# ⌥↵ branches 1 and 3 — "convert a calendar event" and "stop + log the
# running timer" — to a swipe gesture. Branch 2 (d357 recording finalize)
# stays desktop-only per user request.)
# ---------------------------------------------------------------------------

def _ev(jm, sh, sm, eh, em, title="Meeting", calendar="Outlook",
       all_day=False, transparency="opaque"):
    today = dt.datetime.now(jm.TZ).date()
    mk = lambda h, m: dt.datetime.combine(today, dt.time(h, m), jm.TZ)
    return {"title": title, "start_dt": mk(sh, sm), "end_dt": mk(eh, em),
            "calendar": calendar, "all_day": all_day, "transparency": transparency}


def test_event_covered_by_any_overlapping_entry(jm):
    ev = _ev(jm, 10, 0, 10, 30)
    entries = [_entry(jm, 10, 10, 10, 20, desc="unrelated")]
    assert jm._event_covered(ev, entries)


def test_event_not_covered_when_no_overlap(jm):
    ev = _ev(jm, 10, 0, 10, 30)
    entries = [_entry(jm, 11, 0, 11, 30, desc="later")]
    assert not jm._event_covered(ev, entries)


def test_event_tracked_by_same_title_overlap(jm):
    ev = _ev(jm, 10, 0, 10, 30, title="Standup")
    entries = [_entry(jm, 10, 5, 10, 25, desc="Standup")]
    assert jm._event_tracked(ev, entries)


def test_event_tracked_by_early_running_start(jm):
    """A running timer started up to TRACKED_EARLY_START_MIN before the
    event's own start still counts as tracking it — without this, swiping
    the still-shown event would fire an un-backdated tg-fast start that
    stops the real running timer and starts a duplicate."""
    ev = _ev(jm, 10, 0, 10, 30, title="Standup")
    e = _entry(jm, 9, 50, 9, 50, desc="Standup")
    e["running"] = True
    assert jm._event_tracked(ev, [e])


def test_event_not_tracked_when_running_started_too_early(jm):
    ev = _ev(jm, 10, 0, 10, 30, title="Standup")
    e = _entry(jm, 9, 40, 9, 40, desc="Standup")  # 20min early > 15min threshold
    e["running"] = True
    assert not jm._event_tracked(ev, [e])


def test_filter_events_drops_all_day_and_transparent(jm):
    """Pure filtering logic — no calendar I/O involved (see
    _fetch_calendar_source for why the fetch itself is subprocess-isolated
    and not exercised by this unit test)."""
    all_day = _ev(jm, 0, 0, 23, 59, title="Someone's Birthday", all_day=True)
    free = _ev(jm, 9, 0, 10, 0, title="Focus block", transparency="transparent")
    real = _ev(jm, 11, 0, 11, 30, title="Standup")
    out = jm._filter_events([all_day, free, real], [])
    assert len(out) == 1 and out[0]["title"] == "Standup"


def test_filter_events_excludes_covered_and_tracked(jm):
    covered = _ev(jm, 10, 0, 10, 30, title="Covered mtg")
    tracked = _ev(jm, 11, 0, 11, 30, title="Standup")
    entries = [
        _entry(jm, 10, 5, 10, 20, desc="unrelated"),   # overlaps `covered`
        _entry(jm, 11, 0, 11, 30, desc="Standup"),      # same title as `tracked`
    ]
    assert jm._filter_events([covered, tracked], entries) == []


def test_fetch_calendar_raw_dedupes_gcal_outlook_mirror(jm, monkeypatch):
    """Same meeting mirrored across both calendar sources collapses to one
    (title, start, end) match — each source fetched via its own isolated
    subprocess (_fetch_calendar_source), stubbed out here so the test
    doesn't spawn real processes or touch real credentials."""
    ev = _ev(jm, 13, 0, 13, 30, title="Sync")

    def fake_fetch(client_name, day_start, day_end):
        return [dict(ev)]

    monkeypatch.setattr(jm, "gcal_client", object())     # just needs to be non-None
    monkeypatch.setattr(jm, "outlook_client", object())
    monkeypatch.setattr(jm, "_fetch_calendar_source", fake_fetch)
    today = dt.datetime.now(jm.TZ).date()
    day0 = dt.datetime.combine(today, dt.time(0, 0), jm.TZ)
    out = jm._fetch_calendar_raw(day0, day0 + dt.timedelta(days=1))
    assert len(out) == 1


def test_fetch_calendar_source_kills_hung_subprocess_on_timeout(jm, monkeypatch):
    """2026-08-14 incident: outlook_client's own internal timeout did not
    reliably fire from this daemon's environment, and a hung request wedged
    the entire (single-threaded dev-server) app — not just calendar rows.
    _fetch_calendar_source must return [] rather than propagate/hang when
    the underlying subprocess.run times out."""
    def fake_run(cmd, **kw):
        assert kw.get("timeout") == jm.CAL_FETCH_TIMEOUT_SEC
        raise jm.subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    today = dt.datetime.now(jm.TZ).date()
    day0 = dt.datetime.combine(today, dt.time(0, 0), jm.TZ)
    out = jm._fetch_calendar_source("outlook_client", day0, day0 + dt.timedelta(hours=1))
    assert out == []


def test_fetch_calendar_source_records_and_clears_cooldown(jm, monkeypatch):
    monkeypatch.setattr(jm, "_CAL_FAIL_UNTIL", {})
    monkeypatch.setattr(jm.subprocess, "run",
                        lambda cmd, **kw: (_ for _ in ()).throw(
                            jm.subprocess.TimeoutExpired(cmd, kw.get("timeout"))))
    today = dt.datetime.now(jm.TZ).date()
    day0 = dt.datetime.combine(today, dt.time(0, 0), jm.TZ)
    jm._fetch_calendar_source("outlook_client", day0, day0 + dt.timedelta(hours=1))
    assert "outlook_client" in jm._CAL_FAIL_UNTIL, "a timeout must start a cooldown"

    class _OKProc:
        returncode = 0
        stdout = "[]"
        stderr = ""
    monkeypatch.setattr(jm.subprocess, "run", lambda cmd, **kw: _OKProc())
    jm._fetch_calendar_source("outlook_client", day0, day0 + dt.timedelta(hours=1))
    assert "outlook_client" not in jm._CAL_FAIL_UNTIL, "a success must clear the cooldown"


def test_fetch_calendar_raw_skips_source_during_cooldown(jm, monkeypatch):
    """A source still inside CAL_FAIL_COOLDOWN_SEC of its last failure must
    not be re-fetched at all — 2026-08-14: without this, a known-broken
    source (outlook_client hung on every single call from ix) taxed every
    timeline reload with the full CAL_FETCH_TIMEOUT_SEC wait for nothing."""
    monkeypatch.setattr(jm, "gcal_client", None)
    monkeypatch.setattr(jm, "outlook_client", object())
    monkeypatch.setattr(jm, "_CAL_FAIL_UNTIL", {"outlook_client": jm.time.time() + 100})
    called = []
    monkeypatch.setattr(jm, "_fetch_calendar_source",
                        lambda *a: called.append(a) or [])
    today = dt.datetime.now(jm.TZ).date()
    day0 = dt.datetime.combine(today, dt.time(0, 0), jm.TZ)
    out = jm._fetch_calendar_raw(day0, day0 + dt.timedelta(days=1))
    assert out == [] and called == [], "cooling-down source must not be fetched at all"


def test_split_gaps_around_events_carves_out_event_window(jm):
    today = dt.datetime.now(jm.TZ).date()
    mk = lambda h, m: dt.datetime.combine(today, dt.time(h, m), jm.TZ)
    gap = {"start_dt": mk(9, 0), "end_dt": mk(11, 0)}
    ev = {"start_dt": mk(9, 45), "end_dt": mk(10, 15)}
    out = jm._split_gaps_around_events([gap], [ev])
    assert [(g["start_dt"], g["end_dt"]) for g in out] == [
        (mk(9, 0), mk(9, 45)), (mk(10, 15), mk(11, 0))]


def test_split_gaps_around_events_drops_fully_covered_gap(jm):
    today = dt.datetime.now(jm.TZ).date()
    mk = lambda h, m: dt.datetime.combine(today, dt.time(h, m), jm.TZ)
    gap = {"start_dt": mk(9, 0), "end_dt": mk(9, 30)}
    ev = {"start_dt": mk(8, 0), "end_dt": mk(10, 0)}  # fully swallows the gap
    assert jm._split_gaps_around_events([gap], [ev]) == []


def test_split_gap_at_boundaries(jm):
    today = dt.datetime.now(jm.TZ).date()
    day0 = dt.datetime.combine(today, dt.time(0, 0), jm.TZ)
    mk = lambda h, m: dt.datetime.combine(today, dt.time(h, m), jm.TZ)
    out = jm._split_gap_at_boundaries(mk(3, 0), mk(7, 0), day0)
    assert out == [(mk(3, 0), mk(4, 0)), (mk(4, 0), mk(6, 0)), (mk(6, 0), mk(7, 0))]


def test_convert_past_event_shells_did_fast_with_time_range(jm, monkeypatch):
    seen = {}
    def fake_run(cmd, **kw):
        seen["text"] = cmd[-1]
        class P:
            returncode = 0
            stdout = json.dumps({"results": [{"step": "variable"}]})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    today = dt.datetime.now(jm.TZ).date()
    mk = lambda h, m: dt.datetime.combine(today, dt.time(h, m), jm.TZ)
    r = jm.convert_event("Standup", mk(9, 0).isoformat(), mk(9, 30).isoformat(), "i9", True)
    assert r["ok"] and r["mode"] == "logged" and r["step"] == "variable"
    assert seen["text"] == "Standup 0900-0930 @i9"


def test_convert_past_event_sanitizes_comma_in_title(jm, monkeypatch):
    """did-fast splits multi-item input on [,;，；] — an event title with a
    comma must not silently become two bogus items (same bug janus.py's
    _safe_event_title fixed on desktop, 2026-07-29)."""
    seen = {}
    def fake_run(cmd, **kw):
        seen["text"] = cmd[-1]
        class P:
            returncode = 0
            stdout = json.dumps({"results": [{"step": "variable"}]})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    today = dt.datetime.now(jm.TZ).date()
    mk = lambda h, m: dt.datetime.combine(today, dt.time(h, m), jm.TZ)
    jm.convert_event("CosmosDB Deprecation, Part 3", mk(9, 0).isoformat(),
                     mk(9, 30).isoformat(), "", True)
    assert "," not in seen["text"]


def test_convert_started_event_backdates_tg_fast(jm, monkeypatch):
    """An event already in progress (start <= now) backdates the tg-fast
    start — mirrors janus.py's _event_to_tg_command."""
    seen = {}
    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        class P:
            returncode = 0
            stdout = ""
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    now = dt.datetime.now(jm.TZ)
    start = now - dt.timedelta(minutes=5)
    end = now + dt.timedelta(minutes=25)
    r = jm.convert_event("Standup", start.isoformat(), end.isoformat(), "i9", False)
    assert r["ok"] and r["mode"] == "started"
    assert str(jm.TG_FAST) in seen["cmd"]
    assert seen["cmd"][-1] == f"{start:%H%M} Standup @i9"


def test_convert_future_event_not_yet_started_omits_backdate(jm, monkeypatch):
    seen = {}
    def fake_run(cmd, **kw):
        seen["text"] = cmd[-1]
        class P:
            returncode = 0
            stdout = ""
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    now = dt.datetime.now(jm.TZ)
    start = now + dt.timedelta(minutes=10)
    end = now + dt.timedelta(minutes=40)
    jm.convert_event("Standup", start.isoformat(), end.isoformat(), "i9", False)
    assert seen["text"] == "Standup @i9"


def test_convert_event_inflight_guard_rejects_concurrent_duplicate(jm):
    """did-fast's point write is an accumulating formula append, not
    idempotent like log_entry's ledger pre-check — a double-tap before the
    first call returns must not fire did-fast twice."""
    today = dt.datetime.now(jm.TZ).date()
    mk = lambda h, m: dt.datetime.combine(today, dt.time(h, m), jm.TZ)
    key = f"event:Standup|{mk(9, 0).isoformat()}|{mk(9, 30).isoformat()}"
    jm._INFLIGHT.add(key)
    try:
        r = jm.convert_event("Standup", mk(9, 0).isoformat(), mk(9, 30).isoformat(), "", True)
        assert not r["ok"] and "already" in r["error"]
    finally:
        jm._INFLIGHT.discard(key)


# ---------------------------------------------------------------------------
# done_current — /done for the pinned running timer (2026-08-14)
# ---------------------------------------------------------------------------

def test_done_current_not_found(jm, monkeypatch):
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [])
    r = jm.done_current("999", "work", "i9")
    assert not r["ok"] and "not found" in r["error"]


def test_done_current_refuses_when_not_actually_running(jm, monkeypatch):
    e = _raw_entry(jm, 9, 0, 9, 30, eid=1)  # a completed entry, not running
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    r = jm.done_current("1", "work", "i9")
    assert not r["ok"] and "not running" in r["error"]


def test_done_current_refuses_just_started(jm, monkeypatch):
    now = dt.datetime.now(jm.TZ)
    e = _raw_running(jm, now.hour, now.minute, eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    r = jm.done_current("1", "work", "i9")
    assert not r["ok"] and "just started" in r["error"]


def test_done_current_stops_and_logs(jm, monkeypatch):
    now = dt.datetime.now(jm.TZ)
    start = now - dt.timedelta(minutes=5)
    e = _raw_running(jm, start.hour, start.minute, desc="deep work", eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    seen = {}
    def fake_run(cmd, **kw):
        seen["text"] = cmd[-1]
        class P:
            returncode = 0
            stdout = json.dumps({"results": [{"step": "variable"}]})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    assert jm.done_current("1", "deep work", "i9")["needs_points"]
    r = jm.done_current("1", "deep work", "i9", points="30")
    assert r["ok"] and r["step"] == "variable"
    assert "[30]" in seen["text"]
    assert seen["text"].startswith("deep work ") and seen["text"].endswith("@i9")
    assert "1" in jm._ledger(dt.datetime.now(jm.TZ).date())


def test_done_current_inflight_guard(jm):
    jm._INFLIGHT.add("done:1")
    try:
        r = jm.done_current("1", "work", "i9")
        assert not r["ok"] and "already" in r["error"]
    finally:
        jm._INFLIGHT.discard("done:1")


# ---------------------------------------------------------------------------
# _resolvable_points — dtd-task point value carried through to the swipe
# (2026-08-15 user report: "we are not passing the number of points that a
# task is worth when I start them in dtd" — a dtd-started task's [N] wasn't
# reliably landing, since the swipe just sent raw elapsed minutes and hoped
# did-fast's own fuzzy Todoist re-match happened to find the same task and
# override it).
# ---------------------------------------------------------------------------

def _write_task_queue(jm, contents):
    jm.TASK_QUEUE.parent.mkdir(parents=True, exist_ok=True)
    jm.TASK_QUEUE.write_text(json.dumps(
        {"today": [{"id": str(i), "content": c} for i, c in enumerate(contents)]}))


def test_resolvable_points_reads_inline_bracket_without_touching_queue(jm):
    assert jm._resolvable_points("write recap [12]") == 12


def test_resolvable_points_matches_task_queue_by_exact_normalized_key(jm):
    _write_task_queue(jm, ["Odyssey Prep [30]", "unrelated task [5]"])
    assert jm._resolvable_points("odyssey prep") == 30
    # tolerant of dash/whitespace drift, same as did-fast's own _norm
    assert jm._resolvable_points("Odyssey  -  Prep") == 30


def test_resolvable_points_none_when_no_match(jm):
    _write_task_queue(jm, ["something else entirely [30]"])
    assert jm._resolvable_points("odyssey prep") is None


def test_resolvable_points_none_when_matched_task_has_no_bracket(jm):
    _write_task_queue(jm, ["odyssey prep"])  # no [N] at all
    assert jm._resolvable_points("odyssey prep") is None


def test_log_entry_uses_resolved_points_not_elapsed_minutes(jm, monkeypatch):
    """The whole point of this fix: a dtd task worth [30] must be credited
    30, not however many minutes the Toggl entry happened to run for."""
    _write_task_queue(jm, ["odyssey prep [30]"])
    seen = {}
    def fake_run(cmd, **kw):
        seen["text"] = cmd[-1]
        class P:
            returncode = 0
            stdout = json.dumps({"results": [{"step": "variable"}]})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    jm.log_entry("e1", "odyssey prep", 83, "i9")
    assert seen["text"] == "odyssey prep [30] @i9", \
        "must send the resolved [30], not the 83 elapsed minutes"


def test_log_entry_still_falls_back_to_minutes_when_unresolved(jm, monkeypatch):
    seen = {}
    def fake_run(cmd, **kw):
        seen["text"] = cmd[-1]
        class P:
            returncode = 0
            stdout = json.dumps({"results": [{"step": "variable"}]})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    assert jm.log_entry("e2", "unmatched activity", 40, "i9")["needs_points"]
    jm.log_entry("e2", "bball", 40, "hcbp")  # a time-based category keeps its minutes
    assert seen["text"] == "bball 40 @hcbp"


def test_done_current_uses_resolved_points_explicitly(jm, monkeypatch):
    _write_task_queue(jm, ["odyssey prep [30]"])
    now = dt.datetime.now(jm.TZ)
    start = now - dt.timedelta(minutes=5)
    e = _raw_running(jm, start.hour, start.minute, desc="odyssey prep", eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    seen = {}
    def fake_run(cmd, **kw):
        seen["text"] = cmd[-1]
        class P:
            returncode = 0
            stdout = json.dumps({"results": [{"step": "variable"}]})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    r = jm.done_current("1", "odyssey prep", "i9")
    assert r["ok"]
    assert "[30]" in seen["text"]


def test_build_timeline_surfaces_resolved_points_on_entry_row(jm, monkeypatch):
    _write_task_queue(jm, ["odyssey prep [30]"])
    e = _entry(jm, 9, 0, 9, 30, desc="odyssey prep")
    monkeypatch.setattr(jm, "_fetch_today", lambda: [e])
    monkeypatch.setattr(jm, "_fetch_events_today", lambda entries: [])
    tl = jm.build_timeline()
    row = next(r for r in tl["rows"] if r["type"] == "entry")
    assert row["points"] == 30


def test_resolvable_points_never_overrides_a_registered_habit(jm, monkeypatch):
    """Caught live (2026-08-15) before this ever shipped: "0l" is a
    registered 0n habit — did-fast routes it entirely by REGISTRY match
    (Steps 1-4), where [N]/points play no part at all. Its own 0neon
    Todoist reminder card can still carry an unrelated [N] (verified live:
    resolved to 20, meaningless for the 0n column write) — if that were
    passed through, did-fast would strip it as an annotation before the
    registry lookup, silently losing the real elapsed-minutes duration.
    A description that names a registered habit must never resolve here,
    inline bracket or not, regardless of what's cached in the task queue."""
    _write_task_queue(jm, ["0l reminder card [20]"])
    monkeypatch.setattr(jm, "registered_habit_names", lambda: {"0l"})
    assert jm._resolvable_points("0l") is None
    # even an inline bracket on a registered habit's own description
    assert jm._resolvable_points("0l [20]") is None


def test_build_timeline_points_none_when_unresolved(jm, monkeypatch):
    e = _entry(jm, 9, 0, 9, 30, desc="unmatched activity")
    monkeypatch.setattr(jm, "_fetch_today", lambda: [e])
    monkeypatch.setattr(jm, "_fetch_events_today", lambda entries: [])
    tl = jm.build_timeline()
    row = next(r for r in tl["rows"] if r["type"] == "entry")
    assert row["points"] is None


# _fetch_today window (2026-09-24 regression)
# ---------------------------------------------------------------------------

def test_fetch_today_widens_window_past_utc_midnight(jm):
    """Toggl's end_date filter is UTC-based and exclusive: a today+1 window
    ends at 17:00 PDT and drops every later entry plus the running timer
    (2026-09-24: timeline blank after 15:45 while five entries existed).
    Structural, like mcp/toggl_server/test_trim_range_window.py."""
    src = (HERE / "mobile.py").read_text()
    body = src[src.index("def _fetch_today"):]
    body = body[:body.index("\ndef ", 10)]
    assert "today + _dt.timedelta(days=2)" in body, "window must end a day late"
    assert "today + _dt.timedelta(days=1)" not in body, "the UTC-midnight-clipped window must be gone"


def test_fetch_today_keeps_evening_entry_and_running_timer(jm, monkeypatch):
    """Behavioral: an entry starting after 17:00 local and the running timer
    both survive _fetch_today's clip as long as get_entries returns them."""
    seen = {}
    def fake_get_entries(start_date=None, end_date=None):
        seen["window"] = (start_date, end_date)
        return [_raw_entry(jm, 17, 56, 18, 8, desc="late", eid=1),
                _raw_running(jm, 18, 29, desc="live", eid=2)]
    monkeypatch.setattr(jm.toggl_api, "get_entries", fake_get_entries)
    today = dt.datetime.now(jm.TZ).date()
    rows = jm._fetch_today()
    assert seen["window"] == ((today - dt.timedelta(days=1)).isoformat(),
                              (today + dt.timedelta(days=2)).isoformat())
    now = dt.datetime.now(jm.TZ)
    kept = {r["desc"] for r in rows}
    expected = {d for d, h, m in (("late", 17, 56), ("live", 18, 29))
                if dt.datetime.combine(today, dt.time(h, m), jm.TZ) < now}
    assert kept == expected


# ---------------------------------------------------------------------------
# 2026-10-04 batch: tags, free-text project, family teal, hiit 2x, undimmed
# done rows, per-block Σ分 + -1₦ on dividers
# ---------------------------------------------------------------------------

def test_family_project_is_teal_like_desktop(jm):
    assert jm.COLORS["家"] == "#00b8d4"


def test_parse_tags_splits_strips_hash_and_dedupes(jm):
    assert jm._parse_tags("xk87, #-1  其他人 xk87") == ["xk87", "-1", "其他人"]
    assert jm._parse_tags(["#-2", " out "]) == ["-2", "out"]
    assert jm._parse_tags("") == []


def test_resolve_project_free_text(jm, monkeypatch):
    monkeypatch.setattr(jm.toggl_api, "get_projects",
                        lambda: [{"id": 999, "name": "NewThing", "active": True}])
    assert jm._resolve_project("@xk87") == (jm.PROJECT_MAP["xk87"], "xk87")
    assert jm._resolve_project("HCBP") == (jm.PROJECT_MAP["hcbp"], "hcbp")
    assert jm._resolve_project("newthing") == (999, "NewThing")
    assert jm._resolve_project("typo") == (None, "")


def test_edit_entry_sets_tags_and_free_text_project(jm, monkeypatch):
    e = _raw_entry(jm, 3, 0, 3, 30, eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    calls = []
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: calls.append(f))
    r = jm.edit_entry("1", "work", "", "", "Xk87", tags="#-1, xk20")
    assert r["ok"], r
    assert calls[0]["tags"] == ["-1", "xk20"]
    assert calls[0]["project_id"] == jm.PROJECT_MAP["xk87"]


def test_edit_entry_without_tags_key_leaves_tags_alone(jm, monkeypatch):
    e = _raw_entry(jm, 3, 0, 3, 30, eid=1, tags=["keep"])
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    calls = []
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: calls.append(f))
    assert jm.edit_entry("1", "work", "", "", "")["ok"]
    assert "tags" not in calls[0]


def test_edit_entry_empty_tags_clears_the_last_tag(jm, monkeypatch):
    """2026-12-29 (iOS edit sheet tags section): removing the last chip sends
    an empty list, which must reach Toggl as [] rather than "leave alone"."""
    e = _raw_entry(jm, 3, 0, 3, 30, eid=1, tags=["-2"])
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    calls = []
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: calls.append(f))
    assert jm.edit_entry("1", "work", "", "", "", tags=[])["ok"]
    assert calls[0]["tags"] == []


def test_api_edit_tags_key_absent_keeps_present_replaces(jm, monkeypatch):
    """The /api/edit contract the clients rely on: no "tags" key = tags not
    sent to Toggl at all; a list (or the web's string) = the full new set."""
    e = _raw_entry(jm, 3, 0, 3, 30, eid=1, tags=["-2", "deep"])
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    calls = []
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: calls.append(f))
    c = jm.app.test_client()
    base = {"id": "1", "desc": "work", "start": "", "end": "", "project": ""}
    assert c.post("/api/edit", json=base).get_json()["ok"]
    assert "tags" not in calls[-1]
    assert c.post("/api/edit", json={**base, "tags": ["-2", "#xk20"]}).get_json()["ok"]
    assert calls[-1]["tags"] == ["-2", "xk20"]
    assert c.post("/api/edit", json={**base, "tags": []}).get_json()["ok"]
    assert calls[-1]["tags"] == []
    assert c.post("/api/edit", json={**base, "tags": ""}).get_json()["ok"]
    assert calls[-1]["tags"] == []


def test_edit_entry_kid_project_keeps_its_tag(jm, monkeypatch):
    """A kid sub-project (@xk20 = xk87 + tag xk20) puts its tag back even
    when the sheet sends none, and adds it to the kept tags when the tags
    key is absent: the project field, not the chip, is what drops it."""
    e = _raw_entry(jm, 3, 0, 3, 30, eid=1, tags=["-1"])
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    calls = []
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: calls.append(f))
    assert jm.edit_entry("1", "math", "", "", "xk20", tags=[])["ok"]
    assert calls[-1]["tags"] == ["xk20"]
    assert jm.edit_entry("1", "math", "", "", "xk20")["ok"]
    assert calls[-1]["tags"] == ["-1", "xk20"]


def test_edit_entry_rejects_unknown_project(jm, monkeypatch):
    e = _raw_entry(jm, 3, 0, 3, 30, eid=1)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [e])
    monkeypatch.setattr(jm.toggl_api, "get_projects", lambda: [])
    monkeypatch.setattr(jm.toggl_api, "update_entry",
                        lambda *a, **k: pytest.fail("must not write"))
    r = jm.edit_entry("1", "work", "", "", "nope")
    assert not r["ok"] and "unknown project" in r["error"]


def test_fill_gap_passes_tags_to_timer_and_entry(jm, monkeypatch):
    seen = {}
    monkeypatch.setattr(jm.toggl_api, "start_timer",
                        lambda d, project_id=None, tags=None, start_time=None:
                        seen.setdefault("start", (d, project_id, tags)) or {"id": 1})
    monkeypatch.setattr(jm.toggl_api, "create_entry",
                        lambda d, s, e, dur, project_id=None, tags=None:
                        seen.setdefault("create", (d, project_id, tags)) or {"id": 2})
    assert jm.fill_gap("run @hcbp", "now", "", tags="out, #-1")["ok"]
    assert seen["start"] == ("run", jm.PROJECT_MAP["hcbp"], ["out", "-1"])
    assert jm.fill_gap("lunch", "01:00", "01:30", tags=["家"])["ok"]
    assert seen["create"] == ("lunch", None, ["家"])


def test_hiit_and_hit_rows_show_2x_points(jm, monkeypatch):
    assert jm._habit_rate_points("hiit", 27) == 54
    assert jm._habit_rate_points("HIT", 27) == 54
    assert jm._habit_rate_points("work", 27) is None
    # session habits preview what did-fast credits (2026-11-05): 18m of 中文
    # showed 18, credits 23.
    assert jm._habit_rate_points("中文", 18) == 23
    assert jm._habit_rate_points("math", 40) == 45
    assert jm._habit_rate_points("english", 23) == 28
    assert jm._habit_rate_points("一起饭", 20) == 35
    assert jm._habit_rate_points("一起发", 20) == 35


def test_logged_rows_are_not_dimmed(jm):
    assert ".logged { opacity" not in jm.PAGE


def test_block_ritual_scores_skip_future_blocks(jm, monkeypatch, tmp_path):
    bo = tmp_path / "build-order.md"
    bo.write_text("## -1₲\n- 卯 ☀️ 📧 ✅ 🎯 ⏱️ 😈\n- 辰 ☀️ 🎯\n- 巳 ☀️ 📧\n## other\n- 午 ☀️\n")
    monkeypatch.setattr(jm, "BUILD_ORDER", bo)
    monkeypatch.setattr(jm, "_ritual_pts", lambda: dict(jm._RITUAL_PTS_FALLBACK))
    now = dt.datetime.combine(dt.date.today(), dt.time(7, 30), jm.TZ)
    # 卯 all five = 13, 辰 = 4, 巳 (08:00) hasn't started, 午 is outside -1₲
    assert jm._block_ritual_scores(now) == {"卯": 13, "辰": 4}


def test_block_points_read_g_to_o_and_clamp_to_total(jm, monkeypatch):
    from neon import excel
    vals = {"G": "75.4", "H": "300", "I": "", "J": "0"}
    monkeypatch.setattr(excel, "read",
                        lambda sheet, col, date=None, row=None:
                        {"ok": True, "value": vals.get(col, "")})
    assert jm._block_points(dt.date.today(), 200) == {"卯": 75, "辰": 200}
    assert jm._block_points(dt.date.today(), None) == {}


def test_dividers_carry_block_points_and_ritual_score(jm, monkeypatch):
    now = dt.datetime.now(jm.TZ)
    if now.hour < 6:
        pytest.skip("needs the 卯 and 辰 dividers to have been emitted")
    from neon import excel
    monkeypatch.setattr(excel, "read",
                        lambda sheet, col, date=None, row=None:
                        {"ok": True, "value": {"D": "400", "G": "75"}.get(col, "")})
    monkeypatch.setattr(jm, "_block_ritual_scores", lambda now: {"卯": 13})
    monkeypatch.setattr(jm, "_fetch_today", lambda: [])
    monkeypatch.setattr(jm, "_fetch_events_today", lambda entries: [])
    tl = jm.build_timeline()
    divs = {r["block"]: r for r in tl["rows"] if r["type"] == "divider"}
    assert divs["卯"]["pts"] == 75 and divs["卯"]["n1"] == 13
    assert divs["辰"]["pts"] is None and divs["辰"]["n1"] is None


def test_past_day_view_runs_to_midnight(jm, monkeypatch):
    """build_timeline(past day) is the view-only back/forward navigation
    (2026-10-18): is_today False, gaps and dividers run to the day's END
    (not to now), no untracked banner."""
    yesterday = dt.datetime.now(jm.TZ).date() - dt.timedelta(days=1)
    mk = lambda h, m: dt.datetime.combine(yesterday, dt.time(h, m), jm.TZ)
    e = {"id": "1", "desc": "work", "project": "i9",
         "color": jm.COLORS.get("i9", jm.DEFAULT_COLOR),
         "start": mk(7, 0), "end": mk(7, 30), "running": False}
    monkeypatch.setattr(jm, "_fetch_today", lambda day=None: [e])
    monkeypatch.setattr(jm, "_fetch_events_today", lambda entries, day=None: [])
    tl = jm.build_timeline(yesterday)
    assert tl["is_today"] is False
    assert tl["date"] == yesterday.isoformat()
    assert (tl["untracked_since"], tl["untracked_min"]) == (None, None)
    gaps = [r for r in tl["rows"] if r["type"] == "gap"]
    assert gaps[-1]["end"] == "00:00", "last gap must run to the day's midnight"
    divs = [r["label"] for r in tl["rows"] if r["type"] == "divider"]
    assert divs[-1] == "子 22:00", "every block divider of a finished day shows"


def test_today_view_is_today_flag(jm, monkeypatch):
    e = _entry(jm, 7, 0, 7, 30)
    monkeypatch.setattr(jm, "_fetch_today", lambda: [e])
    tl = jm.build_timeline()
    assert tl["is_today"] is True


def test_lite_timeline_skips_calendar_and_neon(jm, monkeypatch):
    """lite=True (first-paint TTFT, 2026-10-18) must never touch the calendar
    subprocesses or the Neon reads — Toggl entries + gaps only."""
    e = _entry(jm, 7, 0, 7, 30)
    monkeypatch.setattr(jm, "_fetch_today", lambda day=None: [e])
    def boom(*a, **k):
        raise AssertionError("lite build must not fetch calendar events")
    monkeypatch.setattr(jm, "_fetch_events_today", boom)
    from neon import excel
    def boom_read(*a, **k):
        raise AssertionError("lite build must not read Neon")
    monkeypatch.setattr(excel, "read", boom_read)
    tl = jm.build_timeline(lite=True)
    assert tl["lite"] is True and tl["points"] is None
    assert any(r["type"] == "entry" for r in tl["rows"])
    assert all(r.get("pts") is None for r in tl["rows"] if r["type"] == "divider")


# ---------------------------------------------------------------------------
# Speedy meetings (2026-10-22): a 25/50-min MEETING credits 30/60
# ---------------------------------------------------------------------------

def _capture_did(jm, monkeypatch):
    seen = {}
    def fake_run(cmd, **kw):
        seen["text"] = cmd[-1]
        class P:
            returncode = 0
            stdout = json.dumps({"results": [{"step": "variable"}]})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    return seen


def test_convert_25m_past_event_credits_30(jm, monkeypatch):
    seen = _capture_did(jm, monkeypatch)
    today = dt.datetime.now(jm.TZ).date()
    mk = lambda h, m: dt.datetime.combine(today, dt.time(h, m), jm.TZ)
    jm.convert_event("Sync w/ Asha", mk(14, 5).isoformat(), mk(14, 30).isoformat(), "i9", True)
    assert seen["text"] == "Sync w/ Asha 1405-1430 @i9 [30]"
    jm.convert_event("Staff", mk(10, 0).isoformat(), mk(10, 50).isoformat(), "i9", True)
    assert seen["text"].endswith("[60]")


def test_log_entry_25m_meeting_credits_30_but_plain_25m_stays_minutes(jm, monkeypatch):
    seen = _capture_did(jm, monkeypatch)
    today = dt.datetime.now(jm.TZ).date()
    jm._MEETING_TITLES[today] = {"sync w/ asha"}
    jm.log_entry("m1", "Sync w/ Asha", 25, "i9")
    assert seen["text"] == "Sync w/ Asha [30] @i9"
    jm.log_entry("m2", "新闻", 25, "hcmc")
    assert seen["text"] == "新闻 25 @hcmc"
    assert jm.log_entry("m3", "Sync w/ Asha", 30, "i9")["needs_points"]  # not a speedy length


def test_build_timeline_preview_points_rounds_speedy_meetings(jm, monkeypatch):
    today = dt.datetime.now(jm.TZ).date()
    mk = lambda h, m: dt.datetime.combine(today, dt.time(h, m), jm.TZ)
    meet = _entry(jm, 0, 5, 0, 30, desc="Sync w/ Asha", eid="a")
    plain = _entry(jm, 1, 0, 1, 25, desc="新闻", code="hcmc", eid="b")
    ev = {"title": "Staff", "start_dt": mk(2, 0), "end_dt": mk(2, 50), "code": "i9",
          "color": jm.DEFAULT_COLOR, "is_past": True, "started": True}
    monkeypatch.setattr(jm, "_fetch_today", lambda: [meet, plain])

    def fake_events(entries):
        jm._MEETING_TITLES[today] = {"sync w/ asha", "staff"}
        return [ev]
    monkeypatch.setattr(jm, "_fetch_events_today", fake_events)
    tl = jm.build_timeline()
    by = {r.get("desc") or r.get("title"): r for r in tl["rows"]
          if r["type"] in ("entry", "event")}
    assert by["Sync w/ Asha"]["preview_points"] == 30
    assert by["新闻"]["preview_points"] == 25
    assert by["Staff"]["preview_points"] == 60


def test_fetch_events_today_remembers_meeting_titles_even_when_tracked(jm, monkeypatch):
    """The entry that tracks a meeting hides its event row, yet log_entry still
    has to know it was a meeting — titles are cached from the RAW fetch."""
    today = dt.datetime.now(jm.TZ).date()
    mk = lambda h, m: dt.datetime.combine(today, dt.time(h, m), jm.TZ)
    raw = [{"title": "Sync w/ Asha", "start_dt": mk(14, 5), "end_dt": mk(14, 30)},
           {"title": "OOO", "start_dt": mk(0, 0), "end_dt": mk(23, 59), "all_day": True}]
    monkeypatch.setattr(jm, "_fetch_calendar_raw", lambda s, e: raw)
    e = _entry(jm, 14, 5, 14, 30, desc="Sync w/ Asha")
    assert jm._fetch_events_today([e]) == []
    assert jm._is_meeting("sync w/ asha") and not jm._is_meeting("OOO")


def test_log_entry_crossed_off_in_dtd_adds_nothing(jm, monkeypatch, tmp_path):
    """JM 2026-10-28: a task crossed off in dtd first is credited by its own
    points; logging its time entry must not credit the minutes again."""
    seen = _capture_did(jm, monkeypatch)
    ct = tmp_path / "completed-today.json"
    ct.write_text(json.dumps({"date": dt.datetime.now(jm.TZ).date().isoformat(),
                              "names": ["call steve"], "points": {},
                              "ids": {"call steve": "6abc"}}))
    monkeypatch.setattr(jm, "COMPLETED_TODAY", ct)
    r = jm.log_entry("c1", "call steve", 12, "qz12")
    assert r["credited"] and r["already"] and "text" not in seen


def test_second_same_name_session_asks_not_credited(jm, monkeypatch, tmp_path):
    """JM 2026-11-01: an earlier interview prep's points log (no Todoist id)
    must not mark the next interview prep session "credited"."""
    ct = tmp_path / "completed-today.json"
    ct.write_text(json.dumps({"date": dt.datetime.now(jm.TZ).date().isoformat(),
                              "names": ["interview prep"],
                              "points": {"interview prep": 406}, "ids": {}}))
    monkeypatch.setattr(jm, "COMPLETED_TODAY", ct)
    assert jm._done_path("interview prep", None, dt.datetime.now(jm.TZ).date()) == "ask"


def test_adjust_points_appends_the_difference_in_the_entrys_block(jm, monkeypatch):
    """JM 2026-10-28: swipe a logged row again (desktop ^G) to fix its 分 —
    the signed difference goes in as a did-fast 分 log in the entry's block."""
    seen = _capture_did(jm, monkeypatch)
    today = dt.datetime.now(jm.TZ).date()
    st = dt.datetime.combine(today, dt.time(8, 30), jm.TZ)
    en = dt.datetime.combine(today, dt.time(9, 10), jm.TZ)
    monkeypatch.setattr(jm, "_get_entry", lambda eid, day=None: {
        "id": 5, "start": st.isoformat(), "stop": en.isoformat()})
    jm._logged_points_add(today, "5", 30, [])
    r = jm.adjust_points("5", "write memo", "i9", "18")
    assert r["ok"] and r["points"] == 18 and r["delta"] == -12
    assert seen["text"] == "-12 write memo adj @i9 巳"
    assert jm._logged_points(today)["5"]["points"] == 18
    assert jm.adjust_points("5", "write memo", "i9", "18")["unchanged"]


def test_adjust_points_refuses_an_unlogged_entry(jm, monkeypatch):
    seen = _capture_did(jm, monkeypatch)
    r = jm.adjust_points("77", "never logged", "i9", "10")
    assert not r["ok"] and "not logged" in r["error"] and "text" not in seen


# ── lib/entry_points.py on mobile (2026-11-05) ───────────────────────────────

def test_logged_view_reads_another_clients_record_and_an_undo(jm, tmp_path, monkeypatch):
    monkeypatch.setenv("ENTRY_POINTS_DIR", str(tmp_path / "shared"))
    day = dt.date(2026, 11, 5)
    jm.entry_points.record(day, {"7": 19})
    ledger, pts = jm._logged_view(day)
    assert "7" in ledger and pts["7"]["points"] == 19
    jm.entry_points.record(day, {"7": None})
    ledger, pts = jm._logged_view(day)
    assert "7" not in ledger and "7" not in pts


def test_log_entry_wont_recredit_a_row_logged_elsewhere(jm, tmp_path, monkeypatch):
    monkeypatch.setenv("ENTRY_POINTS_DIR", str(tmp_path / "shared"))
    day = dt.date(2026, 11, 5)
    jm.entry_points.record(day, {"7": 19})
    assert jm.log_entry("7", "一起发", 4, "xk87", day=day) == {"ok": True, "already": True}


def test_did_fast_record_outranks_a_mobile_minutes_fallback(jm, tmp_path, monkeypatch):
    monkeypatch.setenv("ENTRY_POINTS_DIR", str(tmp_path / "shared"))
    monkeypatch.setattr(jm, "STATE_DIR", tmp_path)
    day = dt.date(2026, 11, 5)
    jm.entry_points.record(day, {"7": 19})
    jm._logged_points_add(day, "7", 4, [])
    assert jm.entry_points.for_day(day)["7"] == 19


def test_every_did_fast_run_lifts_the_watchdog():
    """did-fast's 60s watchdog would end the run whatever the timeout says."""
    src = (Path(__file__).parent / "mobile.py").read_text()
    runs = [ln for ln in src.splitlines() if "str(DID_FAST)" in ln and "subprocess.run" in ln]
    assert runs and src.count("env=janus_done.did_env(") == len(runs)


def test_log_entry_claims_a_task_closed_before_the_entry(jm, tmp_path, monkeypatch):
    monkeypatch.setenv("ENTRY_POINTS_DIR", str(tmp_path / "shared"))
    day = dt.date(2026, 11, 5)
    jm.entry_points.record_credit("t", ["1 i447 10.31"], 25, day, "2026-11-07")
    assert jm.log_entry("7", "1 i447", 15, "i447", day=day) == {"ok": True, "already": True}
    assert jm._logged_view(day)[1]["7"]["points"] == 25


def test_a_per_minute_habit_closed_in_dtd_logs_its_rate_not_row_2_weight():
    src = (Path(__file__).parent / "mobile.py").read_text()
    assert 'r["rate_points"]\n' in src and 'closed_in_dtd' in src


def test_filter_events_drops_dns_holds_but_not_dns_meetings(jm):
    """JM 2026-11-09: Outlook 'Do Not Schedule' holds ("DNS", "Dns - Work")
    are calendar hygiene, not meetings — never a row. A real meeting whose
    title merely starts with DNS still shows."""
    hold = _ev(jm, 8, 0, 9, 0, title="Dns - Work")
    bare = _ev(jm, 13, 0, 14, 0, title="DNS")
    real = _ev(jm, 15, 0, 15, 30, title="DNS migration review")
    out = jm._filter_events([hold, bare, real], [])
    assert [o["title"] for o in out] == ["DNS migration review"]
    assert jm._is_dns_hold(" dns ") and jm._is_dns_hold("DNS: focus") and not jm._is_dns_hold("")


def test_run_command_routes_ate_before_the_comma_split(jm, monkeypatch):
    """2026-12-26: the phone split "/ate ..., 580, 21, berries" into timers."""
    seen = []
    monkeypatch.setattr(jm.janus_ate, "run_ate", lambda spec, date=None: seen.append(spec) or "ate mocha → hcbi")
    monkeypatch.setattr(jm, "_run_tg_cmd", lambda cmd: pytest.fail("timer started: " + cmd))
    monkeypatch.setattr(jm, "_run_did_cmd", lambda cmd: pytest.fail("did-fast: " + cmd))
    r = jm.run_command("/ate 12/24 16oz mocha, 200+310+70, 17+4, grain x 3, berries")
    assert r == {"ok": True, "msg": "ate mocha → hcbi"}
    assert seen[0]["name"] == "16oz mocha" and seen[0]["date"] == "12/24"
    monkeypatch.setattr(jm.janus_ate, "run_ate", lambda spec, date=None: "err: ate: estimate timed out")
    assert jm.run_command("/ate soup") == {"ok": False, "error": "ate: estimate timed out"}


# ── replay-safe writes: client_id (2026-12-29, janus iOS airplane mode) ──────
def _counting_fill(jm, monkeypatch):
    made = []
    monkeypatch.setattr(jm, "fill_gap", lambda desc, *a, **k: made.append(desc) or {"ok": True, "n": len(made)})
    return made


def test_client_id_runs_a_write_once_and_replays_its_answer(jm, monkeypatch):
    """The phone replays a queued POST whose answer it never got: the same
    client_id must not create a second entry, and gets the first answer."""
    made = _counting_fill(jm, monkeypatch)
    c = jm.app.test_client()
    body = {"desc": "juice", "start": "02:00", "end": "02:15", "client_id": "5B0E7C1A-0000-4000-8000-00000000AAAA"}
    first = c.post("/api/fill", json=body)
    again = c.post("/api/fill", json=body)
    assert made == ["juice"]
    assert first.get_json() == again.get_json() == {"ok": True, "n": 1}
    assert again.headers.get("X-Janus-Replayed") == "1" and "X-Janus-Replayed" not in first.headers
    # The ledger is on disk (a server restart between the two must not matter)
    # and inside the test's STATE_DIR, never the real one.
    saved = json.loads((jm.STATE_DIR / "janus-mobile-client-ids.json").read_text())
    assert list(saved) == [body["client_id"]] and saved[body["client_id"]]["path"] == "/api/fill"
    # A different id is a different write.
    c.post("/api/fill", json=dict(body, client_id="5B0E7C1A-0000-4000-8000-00000000BBBB"))
    assert made == ["juice", "juice"]


def test_no_client_id_means_no_dedupe(jm, monkeypatch):
    """The CLI and the web UI send no client_id: every POST runs, as before,
    and nothing is written to the ledger. A malformed id counts as none."""
    made = _counting_fill(jm, monkeypatch)
    c = jm.app.test_client()
    for extra in ({}, {}, {"client_id": "x"}, {"client_id": 7}, {"client_id": "bad id with spaces"}):
        assert c.post("/api/fill", json={"desc": "tea", "start": "01:00", "end": "01:15", **extra}).get_json()["ok"]
    assert len(made) == 5
    assert not (jm.STATE_DIR / "janus-mobile-client-ids.json").exists()


def test_client_id_keeps_a_refusal_but_not_a_crash(jm, monkeypatch):
    """A JSON refusal is the server's verdict and is replayed as is. A handler
    that blew up gave no verdict: the id is freed and the retry runs."""
    c = jm.app.test_client()
    calls = []
    def flaky(desc, *a, **k):
        calls.append(desc)
        if len(calls) == 1:
            raise RuntimeError("toggl fell over")
        return {"ok": True}
    monkeypatch.setattr(jm, "fill_gap", flaky)
    body = {"desc": "soda", "start": "03:00", "end": "03:15", "client_id": "5B0E7C1A-0000-4000-8000-00000000CCCC"}
    assert c.post("/api/fill", json=body).status_code == 500
    assert c.post("/api/fill", json=body).get_json() == {"ok": True}
    assert c.post("/api/fill", json=body).get_json() == {"ok": True}
    assert calls == ["soda", "soda"]
    # 400 "no description" is a verdict: kept, the handler is not asked twice.
    bad = {"desc": "", "client_id": "5B0E7C1A-0000-4000-8000-00000000DDDD"}
    r1, r2 = c.post("/api/fill", json=bad), c.post("/api/fill", json=bad)
    assert r1.status_code == r2.status_code == 400 and r2.headers.get("X-Janus-Replayed") == "1"
    assert r2.get_json() == {"ok": False, "error": "no description"}


def test_client_id_replay_while_the_first_is_still_running_waits_for_it(jm, monkeypatch):
    """The 45 s phone timeout fires while did-fast is still running and the
    phone sends the write again: the second request must wait for the first
    and return its answer, not run the handler beside it."""
    import threading
    started, release, made = threading.Event(), threading.Event(), []
    def slow(desc, *a, **k):
        made.append(desc); started.set(); release.wait(5)
        return {"ok": True, "n": len(made)}
    monkeypatch.setattr(jm, "fill_gap", slow)
    body = {"desc": "juice", "start": "02:00", "end": "02:15", "client_id": "5B0E7C1A-0000-4000-8000-00000000EEEE"}
    out = {}
    def post(name):
        out[name] = jm.app.test_client().post("/api/fill", json=body)
    t1 = threading.Thread(target=post, args=("first",)); t1.start()
    assert started.wait(5)
    t2 = threading.Thread(target=post, args=("second",)); t2.start()
    t2.join(0.3)
    assert t2.is_alive(), "the duplicate waits while the first is in flight"
    release.set(); t1.join(5); t2.join(5)
    assert made == ["juice"]
    assert out["first"].get_json() == out["second"].get_json() == {"ok": True, "n": 1}
    assert not jm._CID_PENDING


def test_client_id_still_running_past_the_wait_says_retry(jm, monkeypatch):
    """No verdict within the wait: 503 + retry, so the phone keeps the write."""
    import threading
    started, release = threading.Event(), threading.Event()
    monkeypatch.setattr(jm, "CLIENT_ID_WAIT_SEC", 0.2)
    monkeypatch.setattr(jm, "fill_gap", lambda *a, **k: (started.set(), release.wait(5), {"ok": True})[2])
    body = {"desc": "juice", "start": "02:00", "end": "02:15", "client_id": "5B0E7C1A-0000-4000-8000-00000000FFFF"}
    t = threading.Thread(target=lambda: jm.app.test_client().post("/api/fill", json=body)); t.start()
    assert started.wait(5)
    r = jm.app.test_client().post("/api/fill", json=body)
    release.set(); t.join(5)
    assert r.status_code == 503 and r.get_json() == {"ok": False, "retry": True, "error": "still running, retry"}
    assert jm.app.test_client().post("/api/fill", json=body).get_json() == {"ok": True}


def test_client_id_expires_and_is_bound_to_its_route(jm, monkeypatch):
    made = _counting_fill(jm, monkeypatch)
    c = jm.app.test_client()
    cid = "5B0E7C1A-0000-4000-8000-000000001111"
    body = {"desc": "tea", "start": "01:00", "end": "01:15", "client_id": cid}
    c.post("/api/fill", json=body)
    monkeypatch.setattr(jm, "run_command", lambda text: pytest.fail("ran: " + text))
    r = c.post("/api/run", json={"text": "tea", "client_id": cid})
    assert r.status_code == 409 and r.get_json()["ok"] is False
    # Older than the keep window: pruned on the next write, so it runs again.
    p = jm.STATE_DIR / "janus-mobile-client-ids.json"
    d = json.loads(p.read_text()); d[cid]["at"] -= jm.CLIENT_ID_KEEP_SEC + 1; p.write_text(json.dumps(d))
    c.post("/api/fill", json=dict(body, client_id="5B0E7C1A-0000-4000-8000-000000002222"))
    assert cid not in json.loads(p.read_text())


def test_ping_answers_without_toggl(jm, monkeypatch):
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: pytest.fail("ping touched Toggl"))
    assert jm.app.test_client().get("/api/ping").get_json() == {"ok": True, "pong": True}


def test_projects_carries_the_edit_dialog_palette(jm):
    """2026-12-30: the web edit dialog draws tags and project codes in colour
    from /api/projects; `codes` is unchanged for the iOS app."""
    d = jm.app.test_client().get("/api/projects").get_json()
    assert d["ok"] and d["codes"] == sorted(jm.PROJECT_MAP.keys())
    assert d["colors"]["m5x2"] == jm.COLORS["m5x2"] and set(d["colors"]) == set(d["codes"])
    assert d["tag_picks"] == ["-1", "-2", "-3", "xk20", "xk22", "xk26"]
    # Each chip is tag_chip's: a project-code tag wears its project's colour.
    assert d["tag_chips"]["m5x2"] == jm.tag_chip("m5x2") == {"text": "m5x2", "bg": jm.COLORS["m5x2"], "ink": "#ffffff"}
    assert d["tag_chips"]["-2"]["bg"] == "#2979ff" and d["tag_chips"]["xk20"]["ink"] == "#000000"
    assert all(c["bg"] for c in d["tag_chips"].values()), "only tags that have a colour are sent"


def test_edit_dialog_has_one_tag_box(jm):
    """The page's edit dialog: chips and the add field share one box whose
    placeholder says "no tags"; there is no second tags input."""
    page = jm.app.test_client().get("/").get_data(as_text=True)
    assert page.count('id="e-tags"') == 1 and 'placeholder="no tags · add tag (# optional)"' in page
    assert 'id="e-chips"' in page and 'id="e-picks"' in page and 'id="e-codes"' in page
