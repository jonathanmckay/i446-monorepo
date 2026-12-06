"""Tests for /2s's month: the 4-4-5 label-month (lib/neon/weeks.py) and 2s-month.py."""
import datetime as dt
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "lib"))
from neon import weeks  # noqa: E402

_spec = importlib.util.spec_from_file_location("m2s", HERE / "2s-month.py")
m2s = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m2s)

D = dt.date.fromisoformat


def test_november_2026_is_four_weeks_ending_before_the_29th():
    assert weeks.label_month_sundays(2026, 11) == [D("2026-11-01"), D("2026-11-08"),
                                                   D("2026-11-15"), D("2026-11-22")]


def test_quarter_end_month_has_five_weeks():
    s = weeks.label_month_sundays(2026, 12)
    assert (s[0], s[-1], len(s)) == (D("2026-11-29"), D("2026-12-27"), 5)


def test_ladder_matches_fiscal_week_label_and_skips_a_53rd_sunday():
    for y in (2026, 2027, 2028):
        for m in range(1, 13):
            for s in weeks.label_month_sundays(y, m):
                assert weeks.fiscal_week_label(s).startswith(f"{m}.")
    # 2028 has 53 Sundays; 12-31 belongs to no 2028 month and never to January
    assert D("2028-12-31") not in weeks.label_month_sundays(2028, 12)
    assert D("2028-12-31") not in weeks.label_month_sundays(2028, 1)


def test_default_is_the_last_month_whose_final_week_has_ended():
    f = weeks.last_complete_label_month
    assert f(D("2026-12-06")) == (2026, 11)   # 12.1 is done, December is not
    assert f(D("2026-11-29")) == (2026, 11)   # 11.4 ended Sat 11-28
    assert f(D("2026-11-28")) == (2026, 10)   # its last day is still running
    assert f(D("2026-10-02")) == (2026, 8)    # 9.5 runs to 10-03
    assert f(D("2027-01-02")) == (2026, 11)   # 12.5 runs to 01-02
    assert f(D("2027-01-03")) == (2026, 12)


def test_bare_month_in_january_means_last_december():
    assert m2s.parse_month("12", D("2027-01-10")) == (2026, 12)
    assert m2s.parse_month("11", D("2026-12-06")) == (2026, 11)
    assert m2s.parse_month("2026-09", D("2026-12-06")) == (2026, 9)


def test_recurring_counts_days_not_block_splits_and_drops_rituals():
    sundays = weeks.label_month_sundays(2026, 11)
    toggl = []
    for s in sundays:                      # 中文 twice a day in each week, split per block
        day = s.isoformat()
        toggl += [(day, "xk87", "中文", 20), (day, "xk87", "中文", 20)]
        toggl += [(day, "g245", "-1g", 30), (day, "infra", "unsure", 40)]
    toggl.append((sundays[0].isoformat(), "m5x2", "once", 300))
    rows = m2s.recurring(toggl, [], [{"src": "did 中文", "points": 80}], sundays, 13)
    assert [r["name"] for r in rows] == ["中文"]
    r = rows[0]
    assert (r["minutes"], r["days"], r["weeks"], r["min_per_week"], r["points"]) == (160, 4, 4, 40, 80)
