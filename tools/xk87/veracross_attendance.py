#!/usr/bin/env python3
"""Port CAIS Veracross attendance (Recent Updates page text) into the vault.

Usage:
  veracross_attendance.py ingest --child Theo --text-file page.txt
  veracross_attendance.py render

ingest: parse the page text that Chrome's get_page_text returns for
  https://portals.veracross.com/cais/parent/student/<id>/recent-updates
  and merge new records into the log doc (idempotent: keyed by child+date+type).
render: rewrite the weekly summary block inside the Morning Routine section
  of independence-agency-enterprise.md (between sentinel comments).

The portal needs a logged-in browser, so fetching is done by the /attendance
skill through the Claude in Chrome extension; this script only parses and writes.
"""
from __future__ import annotations

import argparse
import re
import statistics
import sys
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

CURR = Path.home() / "vault" / "xk87" / "xk23-mckay-curriculum"
LOG = CURR / "cais-attendance.md"
DOC = CURR / "independence-agency-enterprise.md"
START, END = "<!-- attendance:start -->", "<!-- attendance:end -->"
SCHOOL_YEAR_START = date(2026, 8, 24)
# CAIS's public Google calendar: every "No School" event (holidays, breaks,
# in-service, conference days) comes off the weekday count. Cached so a
# network blip still gives a rate (2026-12-01, JM: "late rate for the year,
# week and month after the survey").
CAIS_ICS = ("https://calendar.google.com/calendar/ical/"
            "cais.org_9a73uipke087r1vmo86s73ekkk%40group.calendar.google.com/public/basic.ics")
ICS_CACHE = Path.home() / ".cache" / "cais-calendar.ics"
# Grade band per child: a "K-8th" no-school day (conferences) still has
# preschool, so it only comes off the K-8 child's count.
BAND = {"Theo": "K-8", "Ren": "Preschool"}

LOG_HEADER = """---
title: "CAIS Attendance Log"
date: 2026-10-05
type: log
tags: [xk87, attendance]
source: veracross
status: active
---

Raw daily attendance from the Veracross parent portal (Recent Updates), one row per event. Written by `tools/xk87/veracross_attendance.py`; summarized in [[independence-agency-enterprise#Morning Routine]].

| Date | Child | Type | Detail | Time | Notes |
|---|---|---|---|---|---|
"""

DAY_RE = re.compile(r"^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), ([A-Z][a-z]{2}) (\d{1,2})$")


def _infer_date(mon: str, day: int, today: date) -> date:
    d = datetime.strptime(f"{mon} {day} {today.year}", "%b %d %Y").date()
    return d.replace(year=d.year - 1) if d > today + timedelta(days=7) else d


def parse(text: str, today: date | None = None) -> list[dict]:
    today = today or date.today()
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    recs, cur = [], None
    i = 0
    while i < len(lines):
        m = DAY_RE.match(lines[i])
        if m:
            cur = {"date": _infer_date(m.group(2), int(m.group(3)), today)}
            i += 1
            continue
        if cur and lines[i] == "DAILY ATTENDANCE" and i + 2 < len(lines):
            rec = {"date": cur["date"], "type": lines[i + 1].title(), "detail": lines[i + 2],
                   "time": "", "notes": ""}
            j = i + 3
            while j + 1 < len(lines) and lines[j] in ("ARRIVAL TIME", "DISMISSAL TIME", "NOTES"):
                if lines[j] == "NOTES":
                    rec["notes"] = lines[j + 1]
                else:
                    rec["time"] = lines[j + 1]
                j += 2
            recs.append(rec)
            i = j
            continue
        i += 1
    return recs


def read_log() -> list[dict]:
    if not LOG.exists():
        return []
    rows = []
    for line in LOG.read_text().splitlines():
        if not re.match(r"^\| \d{4}-\d{2}-\d{2} \|", line):
            continue
        c = [x.strip() for x in line.strip("|").split("|")]
        rows.append({"date": date.fromisoformat(c[0]), "child": c[1], "type": c[2],
                     "detail": c[3], "time": c[4], "notes": c[5]})
    return rows


def write_log(rows: list[dict]) -> None:
    rows = sorted(rows, key=lambda r: (r["date"], r["child"]), reverse=True)
    body = "".join(f"| {r['date'].isoformat()} | {r['child']} | {r['type']} | {r['detail']} | {r['time']} | {r['notes']} |\n"
                   for r in rows)
    LOG.write_text(LOG_HEADER + body)


def ingest(child: str, text: str) -> tuple[int, int]:
    rows = read_log()
    have = {(r["child"], r["date"], r["type"]) for r in rows}
    new = 0
    for r in parse(text):
        key = (child, r["date"], r["type"])
        if key not in have:
            rows.append({**r, "child": child})
            have.add(key)
            new += 1
    write_log(rows)
    return new, len(rows)


def _minutes(t: str) -> int | None:
    try:
        dt = datetime.strptime(t.replace(" ", "").lower(), "%I:%M%p")
        return dt.hour * 60 + dt.minute
    except ValueError:
        return None


def _fmt(m: float) -> str:
    m = round(m)
    h, mm = divmod(m, 60)
    return f"{(h - 1) % 12 + 1}:{mm:02d}"


def summary(rows: list[dict]) -> str:
    children = sorted({r["child"] for r in rows}, key=lambda c: {"Theo": 0, "Ren": 1}.get(c, 9))
    out = ["#### School arrival (CAIS Veracross, weekly)", "",
           "Unlisted school days = on time. Source: [[cais-attendance]] (updated weekly by `/attendance`, run from `/xk887`).", ""]
    today = date.today()
    last_sun = today - timedelta(days=(today.weekday() + 1) % 7 + 7)
    try:
        out += ["**Late rate** (tardy days / days attended; school days from the CAIS calendar):", "",
                *[f"- {line}" for line in rates_text(last_sun, rows).splitlines()], ""]
    except Exception as e:  # a rate is a nicety; never block the table
        out += [f"_late rate unavailable: {e}_", ""]
    for child in children:
        cr = [r for r in rows if r["child"] == child]
        weeks: dict[date, list[dict]] = {}
        for r in cr:
            wk = r["date"] - timedelta(days=r["date"].weekday())
            weeks.setdefault(wk, []).append(r)
        tardy = [r for r in cr if r["type"] == "Tardy"]
        out += [f"**{child}:** {len(tardy)} tardies, "
                f"{sum(1 for r in cr if r['type'] == 'Absence')} absences, "
                f"{sum(1 for r in cr if r['type'] == 'Early Dismissal')} early dismissals this school year.", "",
                "| Week of | Tardies | Avg late arrival | Latest | Absences | Other |",
                "|---|---|---|---|---|---|"]
        for wk in sorted(weeks, reverse=True):
            w = weeks[wk]
            mins = [m for m in (_minutes(r["time"]) for r in w if r["type"] == "Tardy") if m]
            other = ", ".join(f"{r['type'].lower()} {r['time']}".strip() for r in w if r["type"] not in ("Tardy", "Absence"))
            notes = "; ".join(sorted({r["notes"] for r in w if r["type"] == "Absence" and r["notes"]}))
            ab = sum(1 for r in w if r["type"] == "Absence")
            out.append(f"| {wk.strftime('%b %-d')} | {len(mins) or 0} | {_fmt(statistics.mean(mins)) if mins else '—'} | "
                       f"{_fmt(max(mins)) if mins else '—'} | {ab}{' (' + notes + ')' if ab and notes else ''} | {other or ''} |")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def _ics_text() -> str | None:
    try:
        with urllib.request.urlopen(CAIS_ICS, timeout=10) as r:
            t = r.read().decode("utf-8", "replace")
        if "BEGIN:VEVENT" in t:
            ICS_CACHE.parent.mkdir(parents=True, exist_ok=True)
            ICS_CACHE.write_text(t)
            return t
    except Exception:
        pass
    return ICS_CACHE.read_text() if ICS_CACHE.exists() else None


def no_school_days(child: str, ics: str | None) -> set[date] | None:
    """Dates with no school for `child`, from the CAIS calendar's all-day
    "No School" events (DTEND exclusive). None when the calendar is unreadable."""
    if ics is None:
        return None
    t = ics.replace("\r\n ", "").replace("\n ", "")
    out: set[date] = set()
    for ev in t.split("BEGIN:VEVENT")[1:]:
        m = re.search(r"^SUMMARY:(.*)$", ev, re.M)
        summ = m.group(1).strip() if m else ""
        if "no school" not in summ.lower():
            continue
        if BAND.get(child) == "Preschool" and "K-8" in summ and "Preschool" not in summ:
            continue
        ds = re.search(r"^DTSTART[^:]*:(\d{8})", ev, re.M)
        if not ds:
            continue
        de = re.search(r"^DTEND[^:]*:(\d{8})", ev, re.M)
        d0 = datetime.strptime(ds.group(1), "%Y%m%d").date()
        d1 = datetime.strptime(de.group(1), "%Y%m%d").date() if de else d0 + timedelta(days=1)
        while d0 < d1:
            out.add(d0)
            d0 += timedelta(days=1)
    return out


def school_days(start: date, end: date, off: set[date]) -> list[date]:
    start = max(start, SCHOOL_YEAR_START)
    days, d = [], start
    while d <= end:
        if d.weekday() < 5 and d not in off:
            days.append(d)
        d += timedelta(days=1)
    return days


def rates(sunday: date, rows: list[dict] | None = None, ics: str | None = None) -> list[dict]:
    """Late rate per child for the review week (Sun-Sat from `sunday`), that
    week's calendar month up to its Saturday, and the school year to date.
    Rate = tardy days / days attended (school days minus absences)."""
    rows = read_log() if rows is None else rows
    ics = _ics_text() if ics is None else ics
    sat = sunday + timedelta(days=6)
    periods = [("week", sunday, sat), ("month", sat.replace(day=1), sat),
               ("year", SCHOOL_YEAR_START, sat)]
    out = []
    for child in sorted({r["child"] for r in rows} | set(BAND), key=lambda c: {"Theo": 0, "Ren": 1}.get(c, 9)):
        off = no_school_days(child, ics)
        cr = [r for r in rows if r["child"] == child]
        for name, a, b in periods:
            days = set(school_days(a, b, off or set()))
            absent = {r["date"] for r in cr if r["type"] == "Absence" and r["date"] in days}
            tardy = {r["date"] for r in cr if r["type"] == "Tardy" and r["date"] in days} - absent
            att = len(days) - len(absent)
            mins = [m for m in (_minutes(r["time"]) for r in cr
                                if r["type"] == "Tardy" and r["date"] in tardy) if m]
            out.append({"child": child, "period": name, "start": max(a, SCHOOL_YEAR_START), "end": b,
                        "attended": att, "tardy": len(tardy),
                        "rate": (len(tardy) / att) if att else None,
                        "avg": _fmt(statistics.mean(mins)) if mins else None,
                        "calendar": off is not None})
    return out


def rates_text(sunday: date, rows: list[dict] | None = None, ics: str | None = None) -> str:
    rs = rates(sunday, rows, ics)
    lines = []
    for child in dict.fromkeys(r["child"] for r in rs):
        parts = []
        for r in (x for x in rs if x["child"] == child):
            label = {"week": "week of %s" % r["start"].strftime("%b %-d"),
                     "month": r["end"].strftime("%b"), "year": "school year"}[r["period"]]
            if not r["attended"]:
                parts.append(f"{label}: no school")
                continue
            parts.append(f"{label}: {r['rate']:.0%} late ({r['tardy']}/{r['attended']} days"
                         + (f", avg {r['avg']}" if r["avg"] else "") + ")")
        lines.append(f"{child}: " + " · ".join(parts))
    if rs and not rs[0]["calendar"]:
        lines.append("(CAIS calendar unreadable: holidays not excluded, rates run low)")
    return "\n".join(lines)


def render() -> None:
    rows = read_log()
    block = f"{START}\n{summary(rows)}{END}"
    s = DOC.read_text()
    if START in s and END in s:
        s = s[:s.index(START)] + block + s[s.index(END) + len(END):]
    else:
        anchor = s.index("### Morning Routine")
        nxt = s.find("\n#", anchor + 5)
        nxt = len(s) if nxt == -1 else nxt
        s = s[:nxt].rstrip("\n") + "\n\n" + block + "\n" + s[nxt:]
    s = re.sub(r"^updated: .*$", f"updated: {date.today().isoformat()}", s, count=1, flags=re.M)
    DOC.write_text(s)


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("ingest")
    i.add_argument("--child", required=True)
    i.add_argument("--text-file", required=True)
    sub.add_parser("render")
    rp = sub.add_parser("rates", help="late rate for a review week, its month, and the school year")
    rp.add_argument("--week", help="any date in the review week (default: last completed Sun-Sat week)")
    a = ap.parse_args()
    if a.cmd == "rates":
        d = date.fromisoformat(a.week) if a.week else date.today() - timedelta(days=7)
        print(rates_text(d - timedelta(days=(d.weekday() + 1) % 7)))
        return 0
    if a.cmd == "ingest":
        new, total = ingest(a.child, Path(a.text_file).read_text())
        print(f"{a.child}: +{new} new records ({total} in log)")
    else:
        render()
        print(f"rendered summary into {DOC.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
