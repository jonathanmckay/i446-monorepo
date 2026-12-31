"""Tests for /trip: timeline parsing, date math, row gating, dedup, value fit."""
import datetime as dt
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("trip_t", HERE / "trip.py")
trip = importlib.util.module_from_spec(spec)
sys.modules["trip_t"] = trip
spec.loader.exec_module(trip)

TABLE = """---
title: x
---
## Timeline (read by /trip)

| id | when | task | (N) | [N] | if |
|---|---|---|---|---|---|
| intl-flights | S-120 | Book intl | 45 | 60 | intl |
| bookings | S-28 | Book stuff | 30 | 40 | |
| circulate | S-3 | Circulate | 10 | 10 | party |
| tz-out | S | Switch dtd timezone: /travel {tz} | 2 | 2 | tz |
| hcbp | S..E | hcbp check-in | 5 | 15 | daily |
| retro | E+1 | Retro | 20 | 30 | |

## Pre-Trip
* not a row | x | y | 1 | 2 | |
"""
S, E = dt.date(2027, 1, 20), dt.date(2027, 1, 22)


def args(**kw):
    base = dict(intl=False, kids=False, solo=False, no_childcare=False, tz=None, skip=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_load_rows_stops_at_next_section():
    rows = trip.load_rows(TABLE)
    assert [r["id"] for r in rows] == ["intl-flights", "bookings", "circulate", "tz-out", "hcbp", "retro"]
    assert rows[1]["n"] == 30 and rows[1]["v"] == 40


def test_real_protocol_table_parses():
    rows = trip.load_rows(trip.PROTOCOL.read_text())
    assert {"pack", "retro", "hcbp"} <= {r["id"] for r in rows}
    assert all(r["v"] >= r["n"] for r in rows), "[N] must be >= (N)"


def test_resolve_when():
    assert trip.resolve_when("S-28", S, E) == [dt.date(2026, 12, 23)]
    assert trip.resolve_when("E+1", S, E) == [dt.date(2027, 1, 23)]
    assert trip.resolve_when("S..E", S, E) == [S, S + dt.timedelta(1), E]


def test_gating_domestic_solo_no_tz():
    plan = trip.build_plan(trip.load_rows(TABLE), args(solo=True), S, E, dt.date(2026, 12, 1), set())
    ids = [p["id"] for p in plan]
    assert "intl-flights" not in ids and "circulate" not in ids and "tz-out" not in ids
    assert ids.count("hcbp") == 3


def test_late_rows_land_today_and_past_trip_days_drop():
    today = dt.date(2027, 1, 21)
    plan = trip.build_plan(trip.load_rows(TABLE), args(intl=True, tz="Tokyo"), S, E, today, set())
    by = {(p["id"], p["task"]): p for p in plan}
    assert by[("intl-flights", "Book intl")]["date"] == today and by[("intl-flights", "Book intl")]["late"]
    assert ("tz-out", "Switch dtd timezone: /travel Tokyo") in by
    assert [p["task"] for p in plan if p["daily"]] == ["hcbp check-in 1.21", "hcbp check-in 1.22"]


def test_already_created_rows_are_not_recreated():
    plan = trip.build_plan(trip.load_rows(TABLE), args(), S, E, dt.date(2026, 12, 1), {"bookings", "hcbp"})
    assert {p["id"] for p in plan} == {"circulate", "retro"}


def test_fit_values_scales_but_keeps_floor():
    plan = [{"daily": False, "n": 10, "v": 100}, {"daily": False, "n": 5, "v": 100},
            {"daily": True, "n": 5, "v": 15}]
    trip.fit_values(plan, 101)
    assert sum(p["v"] for p in plan if not p["daily"]) < 101
    assert all(p["v"] >= p["n"] for p in plan)
    with pytest.raises(SystemExit):
        trip.fit_values([{"daily": False, "n": 50, "v": 60}], 40)


def test_frontmatter_round_trip():
    text = "---\ntitle: \"x\"\ntrip_rows: [a, b]\n---\nbody\n"
    assert trip.done_rows(text) == {"a", "b"}
    out = trip.set_fm(text, {"trip_rows": "[a, b, c]", "trip_parent": "123"})
    assert trip.done_rows(out) == {"a", "b", "c"} and "trip_parent: 123" in out and out.endswith("body\n")


def test_slug_and_obsidian_url():
    assert trip.slugify("Whistler Ski", 2027) == "2027-whistler-ski"
    assert trip.obsidian_url("i447/i444/2027/a b.md").endswith("file=i447%2Fi444%2F2027%2Fa%20b")


def test_pack_row_is_embodied_on_departure_day():
    """JM 2026-12-26: pack is a 🖐️ task, due the day he leaves."""
    import task_context
    text = trip.PROTOCOL.read_text()
    row = next(r for r in trip.load_rows(text) if r["id"] == "pack")
    assert row["when"] == "S" and (row["n"], row["v"]) == (15, 15)
    assert task_context.infer(row["task"].split(";")[0]) == "🖐️"


# ── one trip, one group (2026-12-31) ──

def _task(i, recurring=False, **kw):
    t = {"id": i, "content": f"{i} prep (30) [200]", "due": {"date": "2027-01-18", "is_recurring": recurring}}
    t.update(kw)
    return t


def test_a_rerun_reuses_the_group_the_trip_already_has():
    doc, arg = _task("doc"), _task("arg")
    assert trip.choose_parent(doc, arg) == (doc, None)
    assert trip.choose_parent(doc, None) == (doc, None)


def test_a_recurring_task_is_never_the_parent_a_one_off_stands_in():
    rec = _task("rec", recurring=True)
    assert trip.choose_parent(None, rec) == (None, rec)
    # the doc still naming the recurring card (the Dad Spa state) is not a group either
    assert trip.choose_parent(rec, rec) == (None, rec)
    assert trip.choose_parent(rec, None) == (None, None)


def test_a_closed_or_deleted_group_is_not_reused():
    arg = _task("arg")
    assert trip.choose_parent(_task("doc", checked=True), arg) == (arg, None)
    assert trip.choose_parent(_task("doc", is_deleted=True), None) == (None, None)
    assert trip.choose_parent(None, None) == (None, None)
