#!/usr/bin/env python3
"""2s-month.py — evidence for /2s, the monthly strategic review (JM 2026-12-06).

The month is JM's: the Sun–Sat weeks of one label-month on the 4-4-5 fiscal
ladder (lib/neon/weeks.py), the same weeks /3s, the 1n+ sheet and the
1分+1s M.1 aggregates use. Four weeks, five in label-months 3/6/9/12. Not the
calendar month: 2026-11 is Sun 11-01 – Sat 11-28; 11-29 opens 12.1.

Prints, for the month against the trailing label-months (per week, so a
5-week month compares fairly): the week-by-week shape, domain totals, where
points came from, 分 per hour by domain and activity, zero-point time, ritual
overhead, and the recurring work the delegation and scaling section ranks
(same work in 3+ weeks of the month, with its trend). Evidence only; the
skill does the judging.

Read-only, the same three local sources as 1s-causes.py (points cache,
neon ledger, Toggl store), whose helpers it reuses.

Usage:
    2s-month.py [M | YYYY-MM] [--trailing N] [--json]

No month → the label-month of the most recent completed week.
Python 3.9-clean (Ix /usr/bin/python3).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
MONO = HERE.parent.parent
sys.path.insert(0, str(MONO / "lib"))

from neon import weeks  # noqa: E402

_spec = importlib.util.spec_from_file_location("causes1s", MONO / "tools" / "1s" / "1s-causes.py")
c1s = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(c1s)  # type: ignore[union-attr]

DOMAINS = c1s.DOMAINS
SLEEP = c1s.SLEEP
RECUR_MIN_WEEKS = 3        # in 3+ of the month's weeks = a recurring job, not a one-off
RECUR_MIN_MINUTES = 60     # and at least an hour across the month
MONTH_ACTIVITY_MIN = 60


# ── month resolution (pure) ──────────────────────────────────────────────────

month_sundays = weeks.label_month_sundays
default_month = weeks.last_complete_label_month


def parse_month(arg: str | None, today: _dt.date) -> tuple:
    if not arg:
        return default_month(today)
    m = re.fullmatch(r"(\d{4})-(\d{1,2})", arg)
    if m:
        return int(m.group(1)), int(m.group(2))
    if re.fullmatch(r"\d{1,2}", arg) and 1 <= int(arg) <= 12:
        # the latest label-month M that has started: in January, "12" is last December
        y = today.year
        return (y, int(arg)) if month_sundays(y, int(arg))[0] <= today else (y - 1, int(arg))
    raise SystemExit(f"bad month {arg!r}: want M or YYYY-MM (fiscal label-month)")


def days_of(sundays: list) -> list:
    return [s + _dt.timedelta(days=i) for s in sundays for i in range(7)]


def prev_month(year: int, month: int) -> tuple:
    return (year - 1, 12) if month == 1 else (year, month - 1)


# ── month analysis (pure) ────────────────────────────────────────────────────

def week_rows(cache: dict, sundays: list, toggl: list) -> list:
    awake = defaultdict(float)
    for day, project, _d, m in toggl:
        if project != SLEEP:
            awake[day] += m / 60
    out = []
    for s in sundays:
        days = c1s.week_days(s)
        tot = c1s.domain_totals(cache, days)
        out.append({"week": weeks.fiscal_week_label(s), "start": s.isoformat(),
                    "total": sum(tot.values()), "per_day": sum(tot.values()) / 7,
                    "domains": tot, "awake_h": sum(awake.get(d.isoformat(), 0) for d in days)})
    return out


def per_week(cache: dict, sundays: list) -> dict:
    tot = c1s.domain_totals(cache, days_of(sundays))
    return {d: v / len(sundays) for d, v in tot.items()} if sundays else {d: 0.0 for d in DOMAINS}


def recurring(toggl: list, prior_toggl: list, credits: list, sundays: list, prior_weeks: int) -> list:
    """Work done again and again, biggest first. Joined by norm_name and
    counted in distinct days, so janus's per-block splits of one sitting are
    one day, not several entries. Rituals and zero-point projects have their
    own sections and stay out. 分 is credited under the same name only: 0
    means "credited under another name or by a habit formula", never
    "worthless"."""
    week_of = {d.isoformat(): s for s in sundays for d in c1s.week_days(s)}
    mins, days, wk, proj = defaultdict(float), defaultdict(set), defaultdict(set), {}
    for day, project, desc, m in toggl:
        if project == SLEEP or project in c1s.ZERO_PROJECTS or day not in week_of:
            continue
        k = c1s.norm_name(desc)
        if not k or c1s.OVERHEAD_RE.match(k):
            continue
        mins[k] += m
        days[k].add(day)
        wk[k].add(week_of[day])
        proj[k] = project
    prior = defaultdict(float)
    for _day, project, desc, m in prior_toggl:
        if project != SLEEP:
            prior[c1s.norm_name(desc)] += m
    pts = defaultdict(float)
    for c in credits:
        pts[c1s.norm_name(c["src"])] += c["points"]
    need = min(RECUR_MIN_WEEKS, len(sundays))
    rows = []
    for k, m in mins.items():
        if len(wk[k]) >= need and m >= RECUR_MIN_MINUTES:
            p = pts.get(k, 0)
            rows.append({"name": k, "project": proj[k], "minutes": round(m), "weeks": len(wk[k]),
                         "days": len(days[k]), "min_per_week": round(m / len(sundays)), "points": round(p), "per_hour": round(p / m * 60) if m else 0,
                         "prior_min_per_week": round(prior.get(k, 0) / prior_weeks) if prior_weeks else None})
    return sorted(rows, key=lambda r: -r["minutes"])


def build(year: int, month: int, sundays: list, prior_sundays: list, cache: dict,
          toggl: list, prior_toggl: list, settled, credits: list) -> dict:
    days = days_of(sundays)
    points = c1s.domain_totals(cache, days)
    total = sum(points.values())
    pw = per_week(cache, sundays)
    prior_pw = per_week(cache, prior_sundays)
    hours = c1s.hours_by_project(toggl)
    waking = sum(h for p, h in hours.items() if p != SLEEP)
    real, corrected = c1s.split_corrections(credits)
    led = c1s.ledger_by_domain(credits)
    act, unmatched = c1s.activity_yield(toggl, real)
    return {
        "month": f"{year}-{month:02d}", "label": str(month), "weeks": len(sundays),
        "start": sundays[0].isoformat(), "end": days[-1].isoformat(),
        "trailing_weeks": len(prior_sundays),
        "trailing_from": prior_sundays[0].isoformat() if prior_sundays else None,
        "total": total, "per_day": total / len(days), "per_week": sum(pw.values()),
        "prior_per_week": sum(prior_pw.values()),
        "domains": [(d, points[d], pw[d], prior_pw[d], led.get(d, 0), points[d] - led.get(d, 0)) for d in DOMAINS],
        "by_week": week_rows(cache, sundays, toggl),
        "waking_hours": waking, "avg_per_waking_hour": total / waking if waking else 0.0,
        "top_items": sorted(((round(c["points"]), c["field"], c["date"][5:], c["src"][:60]) for c in real),
                            reverse=True)[:20],
        "corrected": sorted(((round(c["points"]), c["field"], c["date"][5:], c["src"][:60]) for c in corrected),
                            key=lambda r: -abs(r[0]))[:12],
        "domain_yield": c1s.domain_yield(points, hours),
        "other_hours": sorted(((p, h) for p, h in hours.items()
                               if p != SLEEP and not any(p in v for v in c1s.DOMAIN_PROJECTS.values())),
                              key=lambda r: -r[1]),
        "activity": [r for r in act if r[1] >= MONTH_ACTIVITY_MIN],
        "unmatched": unmatched[:25],
        "recurring": recurring(toggl, prior_toggl, real, sundays, len(prior_sundays)),
        "zero_time": c1s.zero_point_time(toggl),
        "overhead": c1s.overhead(toggl, real),
        "zero_hcb_days": [d.isoformat()[5:] for d in days if (cache.get(d.isoformat(), {}).get("hcb", 0) or 0) <= 0],
        "toggl_settled_until": settled.isoformat() if settled else None,
    }


def _pct(this: float, base: float) -> str:
    return f"{(this - base) / base * 100:+.0f}%" if base else "n/a"


def render(r: dict) -> str:
    L = [f"### Month evidence ({r['month']}: {r['weeks']} weeks, {r['start']} to {r['end']}; "
         f"vs trailing {r['trailing_weeks']} weeks from {r['trailing_from']})", ""]
    if r["toggl_settled_until"] and r["toggl_settled_until"] < r["end"]:
        L += [f"> Toggl store settled only through {r['toggl_settled_until']}: hours after that may be short.", ""]
    L += [f"**Total** {r['total']:,.0f}分 ({r['per_day']:,.0f}/d). Per week {r['per_week']:,.0f} vs trailing "
          f"{r['prior_per_week']:,.0f} ({_pct(r['per_week'], r['prior_per_week'])}). "
          f"Average {r['avg_per_waking_hour']:.0f}分 per waking hour ({r['waking_hours']:.0f}h tracked awake).", "",
          "**By week**", "", "| Week | Sun | ∑分 | 分/d | awake h | " + " | ".join(DOMAINS) + " |",
          "|---|---|---|---|---|" + "---|" * len(DOMAINS)]
    for w in r["by_week"]:
        L.append(f"| {w['week']} | {w['start'][5:]} | {w['total']:,.0f} | {w['per_day']:,.0f} | {w['awake_h']:.0f} | "
                 + " | ".join(f"{w['domains'][d]:,.0f}" for d in DOMAINS) + " |")
    L += ["", "| Domain | month 分 | per week | trailing/wk | Δ | ledger | habit/unattributed |",
          "|---|---|---|---|---|---|---|"]
    for d, p, pw, prior, led, gap in r["domains"]:
        L.append(f"| {d} | {p:,.0f} | {pw:,.0f} | {prior:,.0f} | {_pct(pw, prior)} | {led:,.0f} | {gap:,.0f} |")
    L += ["", "**Recurring work** (same name in 3+ weeks, ≥60m, rituals and zero-point projects excluded; "
          "the delegation and scaling candidates. 分 counts credits under this name only):", "",
          "| min | min/wk | trailing min/wk | wks | days | 分 | 分/hr | project | work |",
          "|---|---|---|---|---|---|---|---|---|"]
    for x in r["recurring"][:30]:
        L.append(f"| {x['minutes']} | {x['min_per_week']} | {x['prior_min_per_week']} | {x['weeks']} | "
                 f"{x['days']} | {x['points']} | {x['per_hour']} | {x['project']} | {x['name']} |")
    L += ["", "**Largest credited items:**"]
    L += [f"- {p}分 {f} {d}: {s}" for p, f, d, s in r["top_items"]]
    if r["corrected"]:
        L += ["", "**Corrections and negative rows** (exclude from causes):"]
        L += [f"- {p}分 {f} {d}: {s}" for p, f, d, s in r["corrected"]]
    L += ["", "| Domain | 分 | hours | 分/hr |", "|---|---|---|---|"]
    for d, p, h, y in r["domain_yield"]:
        L.append(f"| {d} | {p:,.0f} | {h:.1f} | {y:.0f} |")
    L += ["", "Hours outside the point domains: " + ", ".join(f"{p} {h:.1f}h" for p, h in r["other_hours"]), "",
          "**Activity yield** (Toggl ≥60m joined to credits by name; 0 = no credit under that name):", "",
          "| 分/hr | min | 分 | project | activity |", "|---|---|---|---|---|"]
    L += [f"| {y:.0f} | {m} | {p} | {pr} | {k} |" for y, m, p, pr, k in r["activity"]]
    L += ["", "**Credited with no Toggl entry of that name:** " +
          "; ".join(f"{k} {p}" for p, k in r["unmatched"]), "", "**Zero-point time:**"]
    for proj, items in r["zero_time"].items():
        tot = sum(m for m, _d, _c in items)
        L.append(f"- {proj} {tot / 60:.1f}h: " + "; ".join(f"{d} {m}m" + (f"×{c}" if c > 1 else "")
                                                         for m, d, c in items[:12]))
    L += ["", "**Ritual and planning overhead** (minutes, entries, net 分 under that name):"]
    L += [f"- {k}: {m}m ×{c}, {p}分" for k, m, c, p in r["overhead"]]
    L += ["", "**Zero-hcb days:** " + (", ".join(r["zero_hcb_days"]) or "none")]
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("month", nargs="?", help="fiscal label-month: M or YYYY-MM (default: last completed)")
    ap.add_argument("--trailing", type=int, default=3, help="label-months to compare against (default 3)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    year, month = parse_month(a.month, _dt.date.today())
    sundays = month_sundays(year, month)
    if not sundays:
        raise SystemExit(f"no weeks for label-month {year}-{month:02d}")
    end = sundays[-1] + _dt.timedelta(days=6)
    if end >= _dt.date.today():
        print(f"note: {year}-{month:02d} is not finished (runs to {end}); figures are partial", file=sys.stderr)
    prior_sundays: list = []
    y, m = year, month
    for _ in range(a.trailing):
        y, m = prev_month(y, m)
        prior_sundays = month_sundays(y, m) + prior_sundays
    import toggl_store
    if not toggl_store.covers(sundays[0], min(end, _dt.date.today() - _dt.timedelta(days=1)), ignore_dirty=True):
        print("note: the Toggl store is not settled for the whole month; hours may be short "
              "(tools/toggl-db/toggl_db.py sync --days 200 --export)", file=sys.stderr)
    elif toggl_store.dirty_days() & set(days_of(sundays)):
        print("note: Toggl entries were edited after the store last pulled some of these days", file=sys.stderr)
    toggl, settled = c1s.load_toggl(sundays[0], end)
    prior_toggl, _ = (c1s.load_toggl(prior_sundays[0], sundays[0] - _dt.timedelta(days=1))
                      if prior_sundays else ([], None))
    r = build(year, month, sundays, prior_sundays, c1s.load_points(), toggl, prior_toggl, settled,
              c1s.load_credits(sundays[0], end))
    print(json.dumps(r, ensure_ascii=False, indent=1, default=str) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
