"""Late rate (2026-12-01): tardy days / days attended, school days from the
CAIS calendar's "No School" events, K-8-only days still count for preschool."""
from datetime import date

import veracross_attendance as va

ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART;VALUE=DATE:20261123
DTEND;VALUE=DATE:20261128
SUMMARY:Thanksgiving Break 2026 (No School\\, No Childcare)
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20261106
DTEND;VALUE=DATE:20261107
SUMMARY:Conferences for K-8th Grade (No School\\, Mini Camp is Available)
END:VEVENT
END:VCALENDAR
"""


def _row(d, child, typ, t=""):
    return {"date": d, "child": child, "type": typ, "detail": "", "time": t, "notes": ""}


def test_week_rate_excludes_absences_and_holidays():
    rows = [_row(date(2026, 11, 16), "Theo", "Tardy", "8:40am"),
            _row(date(2026, 11, 17), "Theo", "Absence")]
    rs = {(r["child"], r["period"]): r for r in va.rates(date(2026, 11, 15), rows, ICS)}
    wk = rs[("Theo", "week")]
    assert (wk["tardy"], wk["attended"]) == (1, 4)
    assert rs[("Theo", "week")]["avg"] == "8:40"


def test_thanksgiving_week_is_no_school():
    rs = va.rates(date(2026, 11, 22), [], ICS)
    assert all(r["attended"] == 0 for r in rs if r["period"] == "week")
    assert "no school" in va.rates_text(date(2026, 11, 22), [], ICS)


def test_k8_conference_day_still_counts_for_preschool():
    off_theo = va.no_school_days("Theo", ICS)
    off_ren = va.no_school_days("Ren", ICS)
    assert date(2026, 11, 6) in off_theo and date(2026, 11, 6) not in off_ren
