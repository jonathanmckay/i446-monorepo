"""JM 2026-12-14: a weekly card finished late marks the week it was for.

Two incidents the same day. nails, due Sat 12-12, was closed Mon 12-14 and
marked 12.3 with 12.2 left blank (nails is EXEMPT from the fill-last-week
rule, so nothing pulled it back). And a card delayed in dtd becomes a one-off
copy named "nails 12.12 (3) [3]": the stamp keeps it off the 1n+ column, so
finishing it closed the task and marked no week at all.

Both now hand week_fill the occurrence the card stood for. Nothing here
reaches Excel or Todoist.
"""
import importlib.util
import sys
from datetime import date
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "lib"))
from neon import week_fill as wf  # noqa: E402

MON = date(2026, 12, 14)      # week 12.3; last week 12.2 (12-06..12-12)
SAT_LAST = date(2026, 12, 12)
T = "T"


def sheet(prev="", cur=""):
    def row(label, t):
        r = [""] * 37
        r[0], r[18] = label, t
        return r
    head = [""] * 37
    head[18] = "3"
    return wf.Sheet([head, row("12.2", prev), row("12.3", cur)])


@pytest.fixture(autouse=True)
def memo(tmp_path, monkeypatch):
    monkeypatch.setattr(wf, "MEMO", tmp_path / "memo.json")


@pytest.fixture(scope="module")
def df():
    spec = importlib.util.spec_from_file_location("did_fast_delayed_week", HERE / "did-fast.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules["did_fast_delayed_week"] = m
    spec.loader.exec_module(m)
    return m


# ── week_fill: an EXEMPT card with a known occurrence ───────────────────────

def test_exempt_card_due_last_week_fills_last_week():
    t = wf.resolve("nails", T, MON, sheet(), now=1000, occurrence=SAT_LAST)
    assert (t.label, t.open, t.shifted) == ("12.2", True, True)


def test_exempt_card_without_an_occurrence_keeps_the_natural_week():
    assert wf.resolve("nails", T, MON, sheet(), now=1000) is None


def test_exempt_card_with_a_stale_or_current_occurrence_is_not_moved():
    # 1 hpm sat with a due date of 11-09 for a month: only last week counts.
    assert wf.resolve("nails", T, MON, sheet(), now=1000, occurrence=date(2026, 11, 9)) is None
    assert wf.resolve("nails", T, MON, sheet(), now=1000, occurrence=date(2026, 12, 13)) is None


def test_exempt_card_due_last_week_but_already_marked_takes_this_week():
    t = wf.resolve("nails", T, MON, sheet(prev="1.0"), now=1000, occurrence=SAT_LAST)
    assert (t.label, t.shifted) == ("12.3", False)


def test_retry_after_the_late_close_landed_hits_the_same_cell():
    first = wf.resolve("nails", T, MON, sheet(), now=1000, occurrence=SAT_LAST)
    retry = wf.resolve("nails", T, MON, sheet(prev="1.0"), now=1100, occurrence=SAT_LAST)
    assert retry.label == first.label == "12.2" and not retry.open


def test_this_week_cards_ignore_the_occurrence():
    assert wf.resolve("1 xk88", T, MON, sheet(), now=1000, occurrence=SAT_LAST) is None


# ── did-fast: reading the occurrence off the card ───────────────────────────

def test_card_occurrence_is_the_due_date_unless_it_is_ahead(df):
    assert df.card_occurrence({"due": "2026-12-12"}, MON) == SAT_LAST
    assert df.card_occurrence({"due": {"date": "2026-12-12T09:00:00"}}, MON) == SAT_LAST
    assert df.card_occurrence({"due": "2026-12-19"}, MON) is None      # closed early
    assert df.card_occurrence({"due": ""}, MON) is None
    assert df.card_occurrence(None, MON) is None


H1N = {"nails": "AE", "1 hpm": "E", "family": "AF"}


def copy(content, labels=("1neon", "hci"), recurring=False):
    return {"id": "c1", "content": content, "labels": list(labels), "recurring": recurring}


def test_delayed_copy_names_its_card_and_day(df):
    assert df.dated_1n_copy(copy("nails 12.12 (3) [3]"), H1N, MON) == ("nails", "AE", SAT_LAST)
    assert df.dated_1n_copy(copy("😈 1 hpm 12.13 (60) [60]"), H1N, MON) == ("1 hpm", "E", date(2026, 12, 13))
    assert df.dated_1n_copy(copy("nails 12.12"), H1N, MON) == ("nails", "AE", SAT_LAST)


def test_january_copy_can_name_december(df):
    assert df.dated_1n_copy(copy("nails 12.26 (3) [3]"), H1N, date(2027, 1, 4))[2] == date(2026, 12, 26)


def test_not_a_delayed_weekly_copy(df):
    assert df.dated_1n_copy(copy("nails (3) [3]"), H1N, MON) is None               # the live card
    assert df.dated_1n_copy(copy("nails 12.12 (3) [3]", recurring=True), H1N, MON) is None
    assert df.dated_1n_copy(copy("nails 12.12 (3) [3]", labels=("hci",)), H1N, MON) is None
    assert df.dated_1n_copy(copy("buy gift 12.12 (3) [3]"), H1N, MON) is None      # no such column
    assert df.dated_1n_copy(copy("family 12.12 (30) []"), H1N, MON) is None        # per-minute card
    assert df.dated_1n_copy(copy("nails 13.40 (3) [3]"), H1N, MON) is None         # impossible date
    assert df.dated_1n_copy(copy("nails 6.12 (3) [3]"), H1N, MON) is None          # older than 90 days
    assert df.dated_1n_copy(None, H1N, MON) is None


# ── wiring ──────────────────────────────────────────────────────────────────

def test_did_fast_passes_the_occurrence_to_the_resolver():
    fast = (HERE / "did-fast.py").read_text()
    assert "occurrence=card_occurrence(r.todoist_task))" in fast
    assert "neon_week_fill.resolve(_hdr, _col, _today2, _sheet2, occurrence=_occ)" in fast
    assert 'dated_1n_copy(r.todoist_task, _h1n) if r.step == "todoist" else None' in fast
    assert "if not points_only and not past_target:" in fast


def test_allcolors_does_not_read_an_exempt_late_close_as_this_week():
    src = (HERE.parent / "allcolors" / "allcolors.py").read_text()
    assert "ac.norm(name) not in week_fill.EXEMPT" in src
