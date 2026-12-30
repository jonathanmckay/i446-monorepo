#!/usr/bin/env python3
"""weekly_time.py: day-close BACKSTOP for the per-minute 1n+ week cells.

JM 2026-12-06. On 12-05 a 209m "cais event" (project s897) was closed as a
Todoist task: its 分 were paid, but the 1n+ "s897" cell for week 12.1 stayed
at 2. Points still come in realtime through janus / did-fast; this is a second
check that only catches what those missed.

Habits (minutes in the week cell, 1分/min unless RATES says otherwise):
  s897        <- entries on project s897
  family      <- entries on project 家
  relax {60}  <- entries tagged relax / 放松
  业写        <- entries tagged 业写 (4/3 分/min, did-fast VARIABLE_1N_RATES)
  s+hcbp      <- LOGGED entries on project hcbp carrying a person tag
                 (did-fast SOCIAL_HCBP_TAGS); a companion habit, see below
Not 长冥想 / 长o314 / 一起饭 / aos: their cells hold points, not minutes.

Rule, per Sun-Sat week touched by the sweep days, per habit:
  * toggl = the habit's minutes Sun..min(Sat, last swept day);
  * the cell is never lowered: add = toggl - max(cell, floor) when positive,
    appended to the week cell. `floor` is the last target this module wrote
    (state file), so a write the daemon queued is not added again on the next
    run from a stale read;
  * 分 only for entries no client logged (lib/entry_points.py), capped at the
    cell delta, at the habit rate, on each entry's own day, oldest first. An
    entry pays once across habits (a 家 entry tagged relax pays family only).
    Logged entries (a closed task, a janus swipe) are cell-only: their 分 were
    paid already;
  * every fresh entry of the week is recorded in entry_points (0 when the cap
    left it nothing), so janus refuses a later swipe of it.

Companion habits (s+hcbp, JM 2026-12-29: two ski days with the kids were
logged through the "1 kids nature" card, so did-fast's s+hcbp companion never
fired and 490 of the week's 697 minutes were missing from the cell). The
habit's minutes are a second credit on top of the entry's own 分, so its rule
differs (plan_companion):
  * only entries a client already logged count. An unlogged entry may still be
    swiped, and that swipe pays the companion itself; counting it here first
    would pay it twice;
  * 分 = the cell delta, at the habit rate, newest day first, capped at each
    day's logged minutes (runs are daily or per block, so what is missing is
    almost always the latest day's);
  * nothing is written to entry_points: the entry's own points are untouched.
Safe to run mid-day (after /-1l has priced the block), unlike the habits above.

Known limit: minutes in the cell that are not in Toggl (a "/did s897 60" with
no timer) mask a separate Toggl session of the same week: the week gets the
larger of the two, not their sum. Same trade as kid_time.

plan_week() is pure. run() does the reads and writes and never raises.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "lib"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

SRC = "0t weekly-time"

# header -> Toggl source. Keep "rate" in step with did-fast VARIABLE_1N_RATES
# and "tags" with did-fast TAG_1N_HABITS (test_weekly_time checks both).
HABITS = (
    {"header": "s897", "project": "s897"},
    {"header": "family", "project": "家"},
    {"header": "relax {60}", "tags": ("relax", "放松")},
    {"header": "业写", "tags": ("业写",), "rate": 4 / 3},
    # Keep "project" / "tags" in step with did-fast SOCIAL_HCBP_PROJECT /
    # SOCIAL_HCBP_TAGS (test_weekly_time checks both).
    {"header": "s+hcbp", "project": "hcbp", "tags": ("xk88", "xk20", "xk22", "s897", "家"),
     "companion": True},
)


def _minutes(e: dict) -> float:
    return max(0, int(e.get("duration") or 0)) / 60.0


def matches(habit: dict, e: dict, code_of) -> bool:
    if _minutes(e) <= 0:
        return False
    if habit.get("project") and (code_of(e.get("project_id")) or "") != habit["project"]:
        return False
    if not habit.get("tags"):
        return bool(habit.get("project"))
    tags = {str(t).lower() for t in (e.get("tags") or [])}
    return any(t.lower() in tags for t in habit["tags"])   # with a project: both must hold


def plan_week(habit: dict, entries_by_day: dict, cell: float, floor: float,
              logged_by_day: dict, paid: set, code_of) -> dict:
    """One habit, one week. entries_by_day = {date: [entries]}; logged_by_day =
    {date: set of entry ids a client already logged}; `paid` = ids another
    habit paid this run (updated in place). Returns {"toggl", "cell", "add",
    "credits": {date: 分}, "record": {date: {id: 分}}}."""
    rate = habit.get("rate", 1.0)
    total = 0.0
    fresh = []
    for day in sorted(entries_by_day):
        logged = logged_by_day.get(day, set())
        for e in entries_by_day[day]:
            if not matches(habit, e, code_of):
                continue
            total += _minutes(e)
            eid = str(e.get("id"))
            if eid not in logged and eid not in paid:
                fresh.append((day, str(e.get("start") or ""), eid, _minutes(e)))
    toggl = round(total)
    have = max(round(float(cell or 0)), round(float(floor or 0)))
    add = max(0, toggl - have)
    left = add
    credits: dict = {}
    record: dict = {}
    for day, _start, eid, mins in sorted(fresh):
        take = min(round(mins), left)
        left -= take
        pts = round(rate * take)
        record.setdefault(day, {})[eid] = pts
        if pts > 0:
            credits[day] = credits.get(day, 0) + pts
            paid.add(eid)
    return {"toggl": toggl, "cell": round(float(cell or 0)), "add": add,
            "credits": credits, "record": record}


def plan_companion(habit: dict, entries_by_day: dict, cell: float, floor: float,
                   logged_by_day: dict, code_of) -> dict:
    """One companion habit, one week (module docstring). Same return shape as
    plan_week; "toggl" is the LOGGED matching minutes and "record" is empty."""
    rate = habit.get("rate", 1.0)
    by_day: dict = {}
    for day, entries in entries_by_day.items():
        logged = logged_by_day.get(day, set())
        mins = sum(_minutes(e) for e in entries
                   if matches(habit, e, code_of) and str(e.get("id")) in logged)
        if mins > 0:
            by_day[day] = round(mins)
    toggl = sum(by_day.values())
    have = max(round(float(cell or 0)), round(float(floor or 0)))
    add = max(0, toggl - have)
    left = add
    credits: dict = {}
    for day in sorted(by_day, reverse=True):
        take = min(by_day[day], left)
        left -= take
        if round(rate * take) > 0:
            credits[day] = round(rate * take)
    return {"toggl": toggl, "cell": round(float(cell or 0)), "add": add,
            "credits": credits, "record": {}}


def weeks_for(last: dt.date, days: int) -> list[tuple[dt.date, list[dt.date]]]:
    """[(week Sunday, [Sun..min(Sat, last)])] for each week the sweep touches."""
    from neon.weeks import week_sunday
    suns = sorted({week_sunday(last - dt.timedelta(days=b)) for b in range(days)})
    out = []
    for s in suns:
        end = min(s + dt.timedelta(days=6), last)
        out.append((s, [s + dt.timedelta(days=i) for i in range((end - s).days + 1)]))
    return out


# ── state: last target written per week+habit (queued-write guard) ──────────

def _state_dir() -> Path | None:
    env = os.environ.get("WEEKLY_TIME_STATE_DIR")
    if env:
        return Path(env)
    if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    return Path.home() / "vault" / "z_meta" / "events"


def _host() -> str:
    return os.uname().nodename.split(".")[0].lower()


def load_floors() -> dict:
    """{"<sunday>|<header>": target}, max across hosts' files."""
    d = _state_dir()
    out: dict = {}
    if d is None:
        return out
    for p in sorted(d.glob("weekly-time.*.json")):
        try:
            for k, v in json.loads(p.read_text(encoding="utf-8")).items():
                out[k] = max(out.get(k, 0), int(v))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return out


def save_floor(key: str, target: int) -> None:
    d = _state_dir()
    if d is None:
        return
    p = d / f"weekly-time.{_host()}.json"
    try:
        cur = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, ValueError):
        cur = {}
    cur[key] = max(int(cur.get(key, 0)), int(target))
    try:
        d.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=0), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass


# ── live run ────────────────────────────────────────────────────────────────

def _cell_number(resp) -> float:
    try:
        return float((resp or {}).get("value") or 0)
    except (TypeError, ValueError):
        return 0.0


def _col_1n(neon_cols, header: str) -> str:
    c = neon_cols.maybe_col("1n+", header)
    if c:
        return c
    for h, letter in neon_cols._cfg()["sheets"]["1n+"]["headers"].items():
        if " ".join(h.split()) == header:     # header carries a trailing space
            return letter
    raise KeyError(f"no 1n+ column for {header!r}")


def _md(d: dt.date) -> str:
    return f"{d.month}/{d.day}"


def _landed(resp) -> bool:
    """Applied, or accepted by the daemon's queue."""
    from neon import excel as neon_excel
    return bool(neon_excel.is_queued(resp) or ((resp or {}).get("ok") and not (resp or {}).get("fallback")))


def run(last: dt.date, days: int, fetch, dry: bool = False, only=None) -> dict:
    """Reconcile every week touched by `last` and the `days`-1 days before it.
    `fetch(day)` returns that local day's finished Toggl entries. `only` = a
    set of headers: just those habits (/-1l runs the companions alone)."""
    try:
        from neon import cols as neon_cols, excel as neon_excel
        from neon.weeks import fiscal_week_label
        import entry_points
        from mcp.toggl_server.config import PROJECT_NAMES
    except Exception as e:   # noqa: BLE001
        return {"error": f"imports: {e}"}
    out: dict = {}
    floors = load_floors()
    for sunday, wdays in weeks_for(last, days):
        label = fiscal_week_label(sunday)
        wk: dict = {"days": f"{wdays[0].isoformat()}..{wdays[-1].isoformat()}"}
        out[label] = wk
        try:
            entries = {d: fetch(d) for d in wdays}
            logged = {d: {str(k) for k, v in entry_points.logged_for_day(d).items() if v is not None}
                      for d in wdays}
        except Exception as e:   # noqa: BLE001
            wk["error"] = f"read: {e}"
            continue
        paid: set = set()
        for h in HABITS:
            hdr = h["header"]
            if only and hdr not in only:
                continue
            key = f"{sunday.isoformat()}|{hdr}"
            try:
                col = _col_1n(neon_cols, hdr)
                fen = neon_cols.to_0fen_col(hdr)
                resp = neon_excel.read("1n+", col, date=label)
                if not resp or resp.get("error") or resp.get("ok") is False:
                    raise RuntimeError((resp or {}).get("error") or "read failed")
                cell = _cell_number(resp)
            except Exception as e:   # noqa: BLE001
                wk[hdr] = {"error": f"read: {e}"}
                continue
            if h.get("companion"):
                p = plan_companion(h, entries, cell, floors.get(key, 0), logged, PROJECT_NAMES.get)
            else:
                p = plan_week(h, entries, cell, floors.get(key, 0), logged, paid, PROJECT_NAMES.get)
            res = {"toggl": p["toggl"], "cell": p["cell"], "add": p["add"],
                   "fen": {d.isoformat(): v for d, v in p["credits"].items()},
                   "fen_col": fen}
            if floors.get(key):
                res["floor"] = floors[key]
            wk[hdr] = res
            if dry:
                res["dry_run"] = True
                continue
            if p["add"] > 0:
                r = neon_excel.batch_write("1n+", [{"col": col, "value": f"+{p['add']}", "mode": "append"}],
                                           date=label, src=SRC, fallback=False)
                if (r or {}).get("timeout"):
                    save_floor(key, p["toggl"])   # may still apply: never add twice
                    res["error"] = f"1n+ write timed out: {r.get('error')}"
                    continue
                if not _landed(r):
                    res["error"] = f"1n+ write failed: {(r or {}).get('error') or r}"
                    continue
                save_floor(key, p["toggl"])
                res["written"] = p["add"] if not neon_excel.is_queued(r) else f"queued +{p['add']}"
            for d, pts in sorted(p["credits"].items()):
                r = neon_excel.append("0分", fen, date=_md(d), value=f"+{pts}", src=SRC)
                if not _landed(r):
                    res["error"] = f"0分 {d.isoformat()} +{pts} failed: {(r or {}).get('error') or r}"
                    break
            # Recorded even when a 分 append failed: the cell holds the minutes
            # now, so a later janus swipe of the entry would pay them twice.
            for d, rec in p["record"].items():
                entry_points.record(d, rec, SRC)
    return out
