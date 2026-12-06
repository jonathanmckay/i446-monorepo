"""Tests for events.py, JM Dash's points/time event table and /slice query."""
from datetime import date, timezone
from zoneinfo import ZoneInfo

import events

COLS = {"P": "-1₦", "R": "i9", "T": "个"}
PT = ZoneInfo("America/Los_Angeles")


def _e(**kw):
    base = {"sheet": "0分", "row": 276, "date": "10/5", "ts": "2026-10-05T09:00:00"}
    base.update(kw)
    return base


def _by(rows, key="source"):
    out = {}
    for r in rows:
        out[r[key]] = round(out.get(r[key], 0) + r["value"], 6)
    return out


def test_row_and_date_addressed_writes_share_a_cell():
    # Ritual -1n writes are row-addressed (date null); the block-turnover
    # write is date-addressed. Same cell: deltas chain across both.
    rows = events.points_events([
        _e(kind="write", col="P", after_value="1.0", value="=1"),
        _e(kind="write", col="P", date=None, after_value="4.0", value="=1+3", src="ritual 辰 -1n"),
        _e(kind="write", col="P", after_value="4.0", value="=1+3", src="block-turnover"),
        _e(kind="write", col="P", date=None, after_value="7.0", value="=1+3+3", src="ritual 巳 -1n"),
    ], COLS)
    assert [r["value"] for r in rows] == [1.0, 3.0, 3.0]
    assert all(r["day"] == "2026-10-05" for r in rows)  # row-addressed day from the row


def test_append_without_history_uses_literal_not_template_value():
    # W-style cells start with a template formula worth 65; the first ledger
    # append "+30" must count 30, not 95.
    rows = events.points_events([
        _e(kind="append", col="T", after_value="95.0", value="+30", src="did x"),
    ], COLS)
    assert [r["value"] for r in rows] == [30.0]


def test_baseline_sets_start_without_points():
    rows = events.points_events([
        _e(kind="baseline", col="T", after_value="65.0"),
        _e(kind="append", col="T", after_value="95.0", value="+30", src="did x"),
    ], COLS)
    assert [(r["source"], r["value"]) for r in rows] == [("unknown", 30.0)]  # no index to match


def test_reconcile_with_no_formula_write_is_auto():
    rows = events.points_events([
        _e(kind="append", col="T", after_value="123.0", value="+10", src="did x", source="cli", via="janus-mobile"),
        _e(kind="reconcile", col="T", before_value="123.0", after_value="170.0", source="3p-app", via="excel"),
    ], COLS)
    assert _by(rows) == {"iOS": 10.0, "auto": 47.0}
    assert rows[-1]["via"] == "formula"


def _log(via, local_ts, host="straylight-refit", **kw):
    # `ts` stays absent so _naive_local falls back to `local` (host-tz-free test)
    return {"local": local_ts + "-07:00", "metric": "skill", "via": via, "host": host, **kw}


def test_broken_chain_is_a_formula_recalc_split_across_its_writers():
    # 0分!R reads 0n: two 0n habit marks (Straylight did-fast, phone janus)
    # move it 40 → 60 with no 0分 write; then a did-fast append +10.
    idx = events.SurfaceIndex([_log("did-fast", "2026-10-05T09:01:00"),
                               _log("janus-mobile", "2026-10-05T09:02:00", host="ix")])
    rows = events.points_events([
        _e(kind="write", col="R", after_value="40.0", value="=40", after="='0n'!BK306+0"),
        _e(kind="write", sheet="0n", col="BK", row=306, after_value="1", ts="2026-10-05T09:01:30", via="did-fast"),
        _e(kind="write", sheet="hcbi", col="X", row=9, after_value="1", ts="2026-10-05T09:01:40", via="plan2"),
        _e(kind="write", sheet="0n", col="BL", row=306, after_value="1", ts="2026-10-05T09:02:10", via="janus-mobile"),
        _e(kind="append", col="R", before_value="60.0", after_value="70.0", value="+10",
           chain="broken", via="did-fast", ts="2026-10-05T09:03:00"),
    ], COLS, idx)
    # hcbi isn't referenced by R's formula, so plan2 (auto) takes no share.
    # =40 seed has no via (unknown); gap 20 splits 10/10; the +10 is Straylight did-fast.
    assert _by(rows) == {"unknown": 40.0, "CLI (Straylight)": 20.0, "iOS": 10.0}


def test_surface_of_hosts_and_tags():
    so = events.surface_of
    assert so({"host": "straylight-refit", "via": "janus"}) == "CLI (Straylight)"
    assert so({"host": "ix", "via": "janus", "ssh_from": "100.1.1.1"}) == "CLI (Ix)"
    assert so({"host": "ix", "via": "dtd-web", "source": "1p-app"}) == "iOS"
    assert so({"host": "ix", "via": "build-order-daemon"}) == "auto"
    assert so({"host": "ix", "via": "did-fast", "source": "copilot"}) == "Copilot (Straylight)"
    # untagged Ix did-fast, no ssh/tty: before the tag cutover the hour decides
    assert so({"host": "ix", "via": "did-fast", "local": "2026-12-01T05:10:00-08:00"}) == "auto"
    assert so({"host": "ix", "via": "did-fast", "local": "2026-12-01T16:10:00-08:00"}) == "iOS"


def test_unlogged_write_falls_back_to_the_claude_session():
    idx = events.SurfaceIndex([_log("claude", "2026-10-05T08:50:00", host="ix", ssh_from="100.1.1.1")])
    rows = events.points_events([
        _e(kind="append", col="R", after_value="5.0", value="+5", via="0n-backfill"),
    ], COLS, idx)
    assert rows[0]["source"] == "CLI (Ix)"


def test_entry_source_and_via_carry_through():
    rows = events.points_events([
        _e(kind="append", col="R", after_value="5.0", value="+5", source="1p-app", via="janus-mobile"),
    ], COLS)
    assert (rows[0]["source"], rows[0]["via"]) == ("iOS", "janus-mobile")


def test_ignores_other_sheets_and_columns():
    rows = events.points_events([
        _e(kind="append", sheet="hcbi", col="R", after_value="5.0", value="+5"),
        _e(kind="append", col="G", after_value="5.0", value="+5"),
    ], COLS)
    assert rows == []


def test_unattributed_makes_totals_match_cache():
    rows = events.points_events([_e(kind="append", col="R", after_value="5.0", value="+5")], COLS)
    rest = events.unattributed_points(rows, {"2026-10-05": {"i9": 12, "个": 7}}, ["i9", "个"], ["2026-10-05"])
    assert _by(rows + rest, "project") == {"i9": 12.0, "个": 7.0}
    assert {r["source"] for r in rest} == {"unknown"}


def _toggl(id_, start, dur, pid=1):
    return {"id": id_, "start": start, "duration": dur, "project_id": pid}


def test_time_source_from_log_or_unknown():
    entries = [_toggl(1, "2026-10-05T16:00:00Z", 1800), _toggl(2, "2026-10-05T17:00:00Z", 600),
               _toggl(3, "2026-10-04T17:00:00Z", 600), _toggl(4, "2026-10-05T18:00:00Z", -1)]
    log = {"1": {"source": "1p-app", "via": "janus-mobile", "host": "ix"},
           "2": {"source": "cli", "via": "janus", "host": "straylight-refit"}}
    rows = events.time_events(entries, log, "2026-10-05T00:00:00+00:00", lambda pid: "i9", PT)
    assert [(r["source"], r["value"]) for r in rows] == [("iOS", 30.0), ("CLI (Straylight)", 10.0), ("unknown", 10.0)]
    assert rows[0]["ts"].startswith("2026-10-05T09:00")  # local time


def test_time_without_cutover_is_unknown():
    rows = events.time_events([_toggl(2, "2026-10-05T17:00:00Z", 600)], {}, None, lambda p: "i9", PT)
    assert rows[0]["source"] == "unknown"


def test_query_groups_filters_and_buckets():
    rows = [
        {"metric": "points", "ts": "2026-10-05T09:10:00", "day": "2026-10-05", "project": "i9", "source": "cli", "via": "", "value": 10},
        {"metric": "points", "ts": "2026-10-05T11:00:00", "day": "2026-10-05", "project": "个", "source": "3p-app", "via": "excel", "value": 5},
        {"metric": "points", "ts": None, "day": "2026-10-04", "project": "i9", "source": "unknown", "via": "", "value": 2},
        {"metric": "time", "ts": "2026-10-05T09:00:00", "day": "2026-10-05", "project": "i9", "source": "cli", "via": "", "value": 60},
    ]
    d0, d1 = date(2026, 10, 4), date(2026, 10, 5)
    q = events.query(rows, "points", d0, d1, "day", group_by="source")
    assert q["labels"] == ["2026-10-04", "2026-10-05"]
    assert q["series"] == {"cli": [0, 10], "3p-app": [0, 5], "unknown": [2, 0]}

    q = events.query(rows, "points", d0, d1, "day", {"project": ["i9"]}, "source")
    assert q["totals"] == {"cli": 10, "unknown": 2}

    q = events.query(rows, "points", d0, d1, "block", group_by="project")
    assert q["series"]["i9"][q["labels"].index("2026-10-05 巳")] == 10
    assert q["dropped"] == 2  # no time of day

    q = events.query(rows, "time", d0, d1, "week", group_by="project")
    assert q["labels"] == ["2026-10-04"] and q["series"] == {"i9": [60]}


def test_dimension_values():
    rows = [{"metric": "time", "project": "i9", "source": "cli", "via": "tg-fast"},
            {"metric": "time", "project": "i9", "source": "3p-app", "via": "toggl"},
            {"metric": "points", "project": "个", "source": "3p-app", "via": "excel"}]
    assert events.dimension_values(rows, "time") == {
        "project": ["i9"], "source": sorted({"3p-app", "cli", *events.SURFACES}),
        "tool": ["tg-fast", "toggl"]}


def test_source_menu_includes_surfaces_without_events():
    assert events.dimension_values([], "points") == {
        "project": [], "source": sorted(events.SURFACES), "tool": []}
    day = date(2026, 12, 6)
    result = events.query([], "points", day, day,
                          filters={"source": [events.S_COPILOT]}, group_by="source")
    assert result["series"] == {} and result["totals"] == {}


def test_count_measure_and_tool_grouping():
    rows = events.points_events([
        _e(kind="append", col="R", after_value="5.0", value="+5", source="cli", via="did-fast"),
        _e(kind="append", col="R", after_value="8.0", value="+3", source="cli", via="did-fast"),
        _e(kind="reconcile", col="R", before_value="8.0", after_value="10.0"),
    ], COLS)
    rows += events.unattributed_points(rows, {"2026-10-05": {"i9": 15}}, ["i9"], ["2026-10-05"])
    d = date(2026, 10, 5)
    s = events.query(rows, "points", d, d, "day", group_by="source")
    c = events.query(rows, "points", d, d, "day", group_by="source", measure="count")
    assert s["totals"] == {"unknown": 13, "auto": 2}
    assert c["totals"] == {"unknown": 2, "auto": 1}  # remainder is not an event
    t = events.query(rows, "points", d, d, "day", {"source": ["auto"]}, "tool")
    assert t["totals"] == {"formula": 2}


def test_excel_edit_and_structural_kinds():
    rows = events.points_events([
        _e(kind="append", col="R", after_value="5.0", value="+5"),
        _e(kind="structural", col="R", after_value="999"),
        _e(kind="excel-edit", col="R", before_value="5.0", after_value="25.0", after="=5+20"),
        # late report: counted, but the cell's latest value stays 25
        _e(kind="excel-edit", col="R", before_value="1.0", after_value="3.0", after=None, observed_after="=3"),
        _e(kind="append", col="R", after_value="35.0", value="+10"),
    ], COLS)
    assert [(r["source"], r["value"]) for r in rows] == [
        ("unknown", 5.0), ("auto", 20.0), ("auto", 2.0), ("unknown", 10.0)]


def test_journaled_host_wins_over_log_matching():
    rows = events.points_events([
        _e(kind="append", col="R", after_value="5.0", value="+5", via="did-fast",
           host="ix", claude=True, task="T9"),
        _e(kind="append", col="R", after_value="8.0", value="+3", via="dtd-web", source="1p-app", host="ix"),
        _e(kind="append", col="R", after_value="9.0", value="+1", via="janus", host="straylight-refit"),
    ], COLS, events.SurfaceIndex([]))
    assert [(r["source"], r["task"]) for r in rows] == [
        ("CLI (Ix)", "T9"), ("iOS", None), ("CLI (Straylight)", None)]


# ── effects: formula credits from the book's replay (lib/neon/effects) ──────

def _fx(ts, delta, col="R", row=276, day="2026-10-05", **kw):
    f = {"hash": "h" + ts[-5:] + col, "ts": ts, "sheet": "0n", "col": "BK", "row": 306, "kind": "write",
         "via": "did-fast", "source": "cli", "task": None, "idem": None, "host": None, "ssh_from": None,
         "tty": None, "claude": None, "cell_col": col, "cell_row": row, "day": day,
         "delta": delta, "direct": 0}
    f.update(kw)
    return f


def _chain():
    return [
        _e(kind="write", col="R", after_value="40.0", value="=40", after="='0n'!BK306+0"),
        _e(kind="write", sheet="0n", col="BK", row=306, after_value="1", ts="2026-10-05T09:01:30", via="did-fast"),
        _e(kind="write", sheet="0n", col="BL", row=306, after_value="1", ts="2026-10-05T09:02:10", via="janus-mobile"),
        _e(kind="append", col="R", before_value="60.0", after_value="70.0", value="+10",
           via="did-fast", ts="2026-10-05T09:03:00"),
    ]


def test_effects_hand_a_chain_gap_to_the_writes_that_caused_it():
    # The same 20-point gap as above, but the book says the Ix write moved R
    # by 15 and the phone's by 5: no even split, and the task comes along.
    fx = events.Effects([
        _fx("2026-10-05T09:01:30", 15.0, host="ix", claude=1, task="T1"),
        _fx("2026-10-05T09:02:10", 5.0, via="janus-mobile"),
        _fx("2026-10-05T09:03:00", 10.0, direct=1),              # the append itself: a ledger row already
    ])
    rows = events.points_events(_chain(), COLS, None, None, fx)
    f = [r for r in rows if r["via"] == "formula"]
    assert [(r["source"], r["value"], r["task"]) for r in f] == [("CLI (Ix)", 15.0, "T1"), ("iOS", 5.0, None)]
    assert all(r["cause"] for r in f)
    assert round(sum(r["value"] for r in rows), 6) == 70.0


def test_effects_short_of_the_gap_leave_the_rest_to_the_inference():
    fx = events.Effects([_fx("2026-10-05T09:01:30", 12.0, host="ix", claude=1),
                         _fx("2026-10-05T09:02:00", 3.0, kind="drift", via="excel")])  # drift: never used
    rows = events.points_events(_chain(), COLS, None, None, fx)
    f = [r for r in rows if r["via"] == "formula"]
    assert [(r["source"], r["value"], bool(r["cause"])) for r in f] == [("CLI (Ix)", 12.0, True),
                                                                         ("iOS", 4.0, False),
                                                                         ("unknown", 4.0, False)]


def test_unused_effects_take_the_remainder_before_the_split():
    # A habit mark after the day's last 0分 write: no gap reveals it, the
    # cache total does. It is the mark's own row, not a guessed share.
    rows = events.points_events([_e(kind="append", col="R", after_value="5.0", value="+5")], COLS)
    fx = events.Effects([_fx("2026-10-05T21:00:00", 6.0, host="ix", tty=1, task="T9"),
                         _fx("2026-10-05T21:00:00", 9.0, col="T"),
                         _fx("2026-10-06T08:00:00", 4.0, day="2026-10-06")])
    rest = events.unattributed_points(rows, {"2026-10-05": {"i9": 12, "个": 7}}, ["i9", "个"],
                                      ["2026-10-05"], None, COLS, fx)
    assert _by(rows + rest, "project") == {"i9": 12.0, "个": 7.0}
    got = sorted((r["project"], r["via"], r["source"], r["value"], r["task"]) for r in rest)
    assert got == [("i9", "formula", "CLI (Ix)", 6.0, "T9"), ("i9", "unattributed", "unknown", 1.0, None),
                   ("个", "formula", "unknown", 9.0, None), ("个", "unattributed", "unknown", -2.0, None)]
