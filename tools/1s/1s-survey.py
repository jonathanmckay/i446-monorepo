#!/usr/bin/env python3
"""1s-survey — weekly strategic review survey (the manual questions of the
Neon `1分+1s` tab), as a full-screen form like 0s.py.

Above each question the form surfaces the week's DAILY answers to the
analogous 0s897 question (titles, wins, learnings, proud/regret w/others,
⌈/⌊/x̄), so answering is selecting/condensing rather than composing de novo:
type a day digit (1-7, comma-lists ok: "2,5") as the whole answer and it
expands to that day's text on save. The High/Low/Avg fields come prefilled
from the week's daily ⌈/⌊/x̄ (max/min/mean); edit or accept.

Week rows in `1分+1s` are keyed by col A's M.W label (Sunday-anchored:
M = sunday.month, W = which Sunday of M), e.g. Sun 7/12 → 7.2.

Usage:
  python3 1s-survey.py                # review the last completed Sun-Sat week
  python3 1s-survey.py 2026-07-15     # review the week containing that date
  python3 1s-survey.py --from-json F  # non-interactive write (tests/scripting)
  python3 1s-survey.py --print-script --from-json F   # print the daemon write plan only
  python3 1s-survey.py --print-context                # dump fetched context
  python3 1s-survey.py --detach       # (dtd) save in a detached child, exit at once
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as _dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path.home() / "i446-monorepo/lib"))
from neon import excel as neon_excel  # noqa: E402  excel-http daemon client (journaled writes)
from review_form_writer import BackgroundWriter, run_bounded  # noqa: E402
import dtd_hide  # noqa: E402  optimistic dtd row-hide when --detach will close the card
import form_detach  # noqa: E402  dtd status line + detached child (--detach)

SHEET = "1分+1s"
DAILY_SHEET = "0s897"
# Recovery dump for answers that fail to reach Excel -- 1s had NO durability
# here before 2026-08-11, same gap 0s had. Same shape as xk887's.
RECOVERY_DIR = Path.home() / ".cache/1s-recovery"
_writer = BackgroundWriter(recovery_dir=RECOVERY_DIR)
# --detach: the saver child's stdout/stderr (its result goes to dtd's status line).
LOG = Path.home() / ".cache/1s-survey.log"
RUN_PY = Path.home() / "i446-monorepo/tools/did/run.py"
# Key the --detach answers file carries next to the answers: the review week's
# Sunday (ISO), so a replay with a bare `--from-json F` lands in the week the
# answers were typed for, not whichever week is "last completed" by then.
WEEK_KEY = "_week"

# (key, label, column in 1分+1s, kind, context_key)
# kind: text | textml | num. context_key names the daily-answer list shown
# above the field (None = no daily analog).
#
# Rating (P), High (W), Low (X), Avg (Y) are DELIBERATELY absent: those cells
# hold live formulas (P pulls 'i9'!B{row}; W/X/Y are MAX/MIN/AVERAGE over the
# week's 0s897 ⌈/⌊/x̄ rows) — they compute themselves from the daily surveys,
# and a form write would clobber the formulas (user decision 2026-07-21).
FIELDS = [
    ("title",         "Title for the Week",         "R",  "text",   "titles"),
    ("win",           "Biggest Win",                "S",  "textml", "wins"),
    ("missed",        "Biggest missed opportunity", "T",  "textml", "learnings"),
    ("proud_others",  "Proud of w/others",          "U",  "textml", "proud"),
    ("regret_others", "Regret w/others",            "V",  "textml", "learn_others"),
]

# 0s897 columns backing each context list (see tools/0s/0s.py FIELDS).
DAILY_COLS = {"titles": "E", "wins": "H", "learnings": "I", "proud": "S",
              "learn_others": "T", "ceil": "P", "floor": "Q", "mean": "R"}

DAY_ABBR = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"]


def week_range(arg: str | None, today: _dt.date | None = None) -> tuple[_dt.date, _dt.date]:
    """Sun-Sat range of the review week. No arg → the most recent COMPLETED
    week; a date arg → the week containing it."""
    today = today or _dt.date.today()
    if arg:
        d = _dt.date.fromisoformat(arg)
        sunday = d - _dt.timedelta(days=(d.weekday() + 1) % 7)
    else:
        this_sunday = today - _dt.timedelta(days=(today.weekday() + 1) % 7)
        sunday = this_sunday - _dt.timedelta(days=7)
    return sunday, sunday + _dt.timedelta(days=6)


# Fixed sequential quota of week-rows per label-month (Jan..Dec): every
# 3rd month of a quarter gets 5, every other month gets 4 (sums to 52).
# Sundays fill these slots in pure chronological order for the year —
# NOT by which real calendar month a Sunday happens to fall in. So a
# calendar month with 5 real Sundays (when it isn't itself a quarter-end
# month) doesn't get its own '.5' row: its 5th Sunday consumes slot 1 of
# the next label-month, and that next month's own native Sundays shift
# down to fill the remaining slots (e.g. 2026-08-30 → '9.1', then
# 2026-09-06 → '9.2', ... '9.5' — not two Sundays both claiming '9.1').
_WEEK_QUOTA = [4, 4, 5, 4, 4, 5, 4, 4, 5, 4, 4, 5]


def _first_sunday_of_year(year: int) -> _dt.date:
    d = _dt.date(year, 1, 1)
    return d + _dt.timedelta(days=(6 - d.weekday()) % 7)


def week_row_label(sunday: _dt.date) -> str:
    """Col A's M.W label for the week starting at `sunday`, per the fixed
    sequential quota in _WEEK_QUOTA — e.g. 2026-07-12 → '7.2'."""
    year = sunday.year
    first = _first_sunday_of_year(year)
    if sunday < first:
        year -= 1
        first = _first_sunday_of_year(year)
    ordinal = (sunday - first).days // 7 + 1  # 1-indexed Sunday-of-year
    cum = 0
    for month, quota in enumerate(_WEEK_QUOTA, start=1):
        if ordinal <= cum + quota:
            return "%d.%d" % (month, ordinal - cum)
        cum += quota
    return "1.1"  # 53rd-Sunday overflow year: rolls into next year's week 1


def _mdy(d: _dt.date) -> str:
    return "%d/%d/%s" % (d.month, d.day, d.strftime("%y"))


def _ymd(d: _dt.date) -> str:
    """Key matched against col B's date VALUE (year-month-day, no padding), so
    lookups don't depend on the column's display format (2026-11-03: B moved
    from m/d/yy to yyyy.mm.dd)."""
    return "%d-%d-%d" % (d.year, d.month, d.day)


def _is_num(s: str) -> bool:
    try:
        float(s)
        return True
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Context fetch: the week's daily 0s897 answers
# ---------------------------------------------------------------------------

# read_range returns cell VALUES as text; a real date cell comes back in
# AppleScript's long form ("Wednesday, November 25, 2026 at 12:00:00\u202fAM").
_LONG_DATE_RE = re.compile(r"^[A-Za-z]+, ([A-Za-z]+) (\d{1,2}), (\d{4}) at ")
_MONTH_NUM = {n: i for i, n in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], 1)}


def _cell_date(text: str) -> _dt.date | None:
    """A real date cell as read_range returns it, else None."""
    m = _LONG_DATE_RE.match(text or "")
    if not m or m.group(1) not in _MONTH_NUM:
        return None
    try:
        return _dt.date(int(m.group(3)), _MONTH_NUM[m.group(1)], int(m.group(2)))
    except ValueError:
        return None


CONTEXT_RANGE = "B3:T600"   # col B = the day (real date cells), E:T = the answers


def context_raw(dates: list[_dt.date]) -> str | None:
    """One daemon read of 0s897: each date's row (col B matched on the date
    VALUE, year included: the sheet spans two years) with its E:T cells, in
    the <<ROW n>>/<<F>> form parse_context reads. None when the read fails."""
    r = neon_excel.read_range(DAILY_SHEET, CONTEXT_RANGE)
    rows = r.get("rows") if r.get("ok") else None
    if not isinstance(rows, list):
        return None
    want = {d: i for i, d in enumerate(dates)}
    out, seen_date = [], False
    for cells in rows:
        d = _cell_date(str(cells[0])) if cells else None
        seen_date = seen_date or d is not None
        if d in want:
            out.append("<<ROW %d>>" % want[d] + "".join("<<F>>" + str(v) for v in cells[3:19]))
    # No date in col B at all = the dates did not come back as dates (not "no
    # surveys this week"): a failed read, never seven missing days.
    return "".join(out) if seen_date else None


def parse_context(raw: str, dates: list[_dt.date]) -> dict[str, list[tuple[int, str]]]:
    """→ {context_key: [(day_index, text), ...]} with blanks dropped.
    E:T is 16 cells; offsets: E=0 H=3 I=4 P=11 Q=12 R=13 S=14 T=15."""
    off = {"titles": 0, "wins": 3, "learnings": 4, "ceil": 11, "floor": 12,
           "mean": 13, "proud": 14, "learn_others": 15}
    ctx: dict[str, list[tuple[int, str]]] = {k: [] for k in off}
    for chunk in raw.split("<<ROW ")[1:]:
        head, _, rest = chunk.partition("<<F>>")
        try:
            di = int(head.rstrip(">> \n"))
        except ValueError:
            continue
        cells = rest.split("<<F>>")
        for key, o in off.items():
            v = cells[o].strip() if o < len(cells) else ""
            if v and v != "missing value":
                ctx[key].append((di, v))
    return ctx


def fetch_context(dates: list[_dt.date]) -> dict[str, list[tuple[int, str]]]:
    raw = context_raw(dates)
    if raw is None:
        return {k: [] for k in DAILY_COLS}
    return parse_context(raw, dates)


def expand_selections(answers: dict, ctx: dict) -> dict:
    """'Selecting rather than creating': a text answer that is ONLY day
    digits/commas (e.g. '3' or '2,5') expands to those days' context texts
    joined with '; '. Days without a context answer are ignored; a selection
    that matches nothing is kept verbatim."""
    out = dict(answers)
    for key, _label, _col, kind, ckey in FIELDS:
        if kind == "num" or not ckey:
            continue
        val = (out.get(key) or "").strip()
        if not val or not all(c in "1234567, " for c in val):
            continue
        by_day = dict(ctx.get(ckey, []))
        picks = [by_day[int(c) - 1] for c in val.replace(",", " ").split()
                 if c.isdigit() and (int(c) - 1) in by_day]
        if picks:
            out[key] = "; ".join(picks)
    return out


# ---------------------------------------------------------------------------
# Week-completeness gate (user decision 2026-07-21: missing daily surveys /
# time recording / 0l must be backfilled BEFORE 1s can run)
# ---------------------------------------------------------------------------

# A day with less than this many tracked Toggl minutes counts as a recording
# gap. Tracking here is near-total (sleep included), so a real day is ~24h;
# 20h leaves slack for edge entries without letting a half-recorded day pass.
MIN_TRACKED_MIN = 20 * 60


ZERO_L_ROWS = (3, 500)      # 0n data rows scanned for the week's days


def read_0l_done(dates: list[_dt.date]) -> set[int] | None:
    """Indexes into `dates` whose 0n row has 0l marked (a number > 0). 0n col
    C holds real date cells, matched on month/day; the 0l column is resolved
    via neon-cols. None when the daemon read fails."""
    try:
        from neon import cols as _cols
        col = _cols.maybe_col("0n", "0l") or "S"
    except Exception:
        col = "S"
    first, last = ZERO_L_ROWS
    days = neon_excel.read_range("0n", f"C{first}:C{last}")
    marks = neon_excel.read_range("0n", f"{col}{first}:{col}{last}")
    if not (days.get("ok") and marks.get("ok")):
        return None
    drows, mrows = days.get("rows"), marks.get("rows")
    if not isinstance(drows, list) or not isinstance(mrows, list):
        return None
    want = {(d.month, d.day): i for i, d in enumerate(dates)}
    done: set[int] = set()
    seen_date = False
    for k, cells in enumerate(drows):
        d = _cell_date(str(cells[0])) if cells else None
        seen_date = seen_date or d is not None
        if d is None or (d.month, d.day) not in want:
            continue
        vv = str(mrows[k][0]) if k < len(mrows) and mrows[k] else ""
        try:
            if float(vv.strip() or 0) > 0:
                done.add(want[(d.month, d.day)])
        except ValueError:
            pass
    return done if seen_date else None     # no date in col C = a failed read


def _toggl_minutes_by_day(dates: list[_dt.date]) -> dict[_dt.date, int]:
    """Tracked minutes per local day for the week, via the Toggl v9 API.
    Empty dict on any failure (the gate then skips the tracking check
    rather than false-blocking on a network error)."""
    try:
        cj = json.loads((Path.home() / ".claude.json").read_text())
        key = cj["mcpServers"]["toggl_server"]["env"]["TOGGL_API_KEY"]
        # Shared client (throttle, per-bucket cooldown, request log) instead
        # of a raw GET (2026-10-20). get_entries sends local-midnight bounds;
        # the per-day loop below buckets by local start date.
        import os
        os.environ.setdefault("TOGGL_API_KEY", key)
        root = str(Path.home() / "i446-monorepo")
        if root not in sys.path:
            sys.path.insert(0, root)
        from mcp.toggl_server import toggl_api  # noqa: E402
        entries = toggl_api.get_entries(
            dates[0].isoformat(), (dates[-1] + _dt.timedelta(days=1)).isoformat(),
            include_running=False) or []
    except Exception:
        return {}
    mins: dict[_dt.date, int] = {d: 0 for d in dates}
    for e in entries:
        dur = e.get("duration", 0)
        if dur <= 0:
            continue
        try:
            d = _dt.datetime.fromisoformat(
                e["start"].replace("Z", "+00:00")).astimezone().date()
        except (KeyError, ValueError):
            continue
        if d in mins:
            mins[d] += dur // 60
    return mins


def check_week(dates: list[_dt.date], ctx: dict | None = None) -> dict:
    """Blockers for running 1s: {'missing_0s': [date...], 'missing_0l':
    [date...], 'low_tracking': [(date, minutes)...]}. Empty lists = clear."""
    ctx = ctx if ctx is not None else fetch_context(dates)
    filled = {di for di, _t in ctx.get("titles", [])}
    missing_0s = [dates[i] for i in range(7) if i not in filled]

    missing_0l = list(dates)
    done = read_0l_done(dates)
    if done is not None:
        missing_0l = [dates[i] for i in range(7) if i not in done]

    mins = _toggl_minutes_by_day(dates)
    low_tracking = [(d, m) for d, m in sorted(mins.items())
                    if m < MIN_TRACKED_MIN]
    return {"missing_0s": missing_0s, "missing_0l": missing_0l,
            "low_tracking": low_tracking}


def format_blockers(blockers: dict) -> str:
    lines = []
    for d in blockers.get("missing_0s", []):
        lines.append("  0s survey missing for %s → /0s %s" % (_mdy(d), d.isoformat()))
    for d in blockers.get("missing_0l", []):
        lines.append("  0l not marked for %s → /did 0l %d/%d" % (_mdy(d), d.month, d.day))
    for d, m in blockers.get("low_tracking", []):
        lines.append("  only %dh%02dm tracked on %s → backfill via /tg" % (m // 60, m % 60, _mdy(d)))
    return "\n".join(lines)


# Blocker cards (2026-11-30, JM: "populate these tasks that are blocking in
# the same way that 1hcme does"). Every 0s/0l blocker becomes a dated 0l card
# through 1hcme's ensure_0l_cards: the 0l habit on day H is the 0s survey
# about H-1, so a missing 0s on D and a blank 0l on D+1 are one card, `0l
# D+1`. Enter on it in dtd opens the 0s form for D; completing it marks 0l on
# its own day and credits today. A day short on Toggl gets a plain backfill
# card. Today's 0l is the live recurring card and never gets a copy.
HCME_PY = Path(__file__).resolve().parent.parent / "1hcme" / "1hcme.py"
TOGGL_CARD = "Toggl backfill %d.%d (10) [5]"
TOGGL_LABELS = ["g245"]


def _hcme():
    import importlib.util
    spec = importlib.util.spec_from_file_location("hcme_for_1s", HCME_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def ensure_blocker_cards(blockers: dict, today: _dt.date | None = None) -> list[str]:
    """Create (or find open) one Todoist card per blocker, due today. Returns
    display lines. Never raises: a failure is reported in its line."""
    today = today or _dt.date.today()
    one = _dt.timedelta(days=1)
    habit_days = sorted({d + one for d in blockers.get("missing_0s", [])}
                        | set(blockers.get("missing_0l", [])))
    habit_days = [h for h in habit_days if h < today]
    lines = []
    try:
        hcme = _hcme()
    except Exception as e:  # noqa: BLE001
        return ["  ✗ could not load 1hcme's card helper: %s" % str(e)[:120]]
    for day, st in hcme.ensure_0l_cards(habit_days, today):
        lines.append("  %-26s %s" % (hcme.ZERO_L_CARD % (day.month, day.day), st))
    low = [d for d, _m in blockers.get("low_tracking", [])]
    if low:
        have, df, created = hcme._open_task_names(), None, False
        for day in low:
            content = TOGGL_CARD % (day.month, day.day)
            if content in have:
                st = "exists"
            else:
                try:
                    if df is None:
                        import importlib.util
                        spec = importlib.util.spec_from_file_location("defer_fast_1s", hcme.DEFER_FAST)
                        df = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(df)
                    df.create_task(content, TOGGL_LABELS, None, today.isoformat())
                    st, created = "created", True
                except Exception as e:  # noqa: BLE001
                    st = "error: " + str(e)[:120]
            lines.append("  %-26s %s" % (content, st))
        if created:
            hcme._refresh_cache()
    return lines


def report_blocked(blockers: dict) -> None:
    print("1s blocked — backfill the week first:")
    print(format_blockers(blockers))
    cards = ensure_blocker_cards(blockers)
    if cards:
        print("cards in dtd (due today; Enter on a 0l card opens that day's 0s form):")
        print("\n".join(cards))


# ---------------------------------------------------------------------------
# Write to 1分+1s
# ---------------------------------------------------------------------------

def daemon_writes(answers: dict) -> list:
    """/batch_write items for the filled answers. Only non-empty fields are
    written, so blanks never clobber cells; prose goes as mode "text" so it
    never becomes a formula."""
    items = []
    for key, _label, col, kind, _ckey in FIELDS:
        val = (answers.get(key) or "").strip()
        if not val:
            continue
        if kind == "num":
            if _is_num(val):
                items.append({"col": col, "value": float(val)})
        else:
            items.append({"col": col, "value": val, "mode": "text"})
    return items


# Same size as 0s.py: four prose cells is what one osascript call fits in the
# daemon's 15 s cap on a slow Excel.
WRITE_CHUNK = 4


def _batch_write_retry(items: list, label: str, src: str) -> dict:
    r = neon_excel.batch_write(SHEET, items, date=label, src=src, fallback=False)
    if not r.get("ok") and not neon_excel.is_queued(r) and any(k in str(r.get("error", "")) for k in ("timeout", "excel_error")):
        r = neon_excel.batch_write(SHEET, items, date=label, src=src, fallback=False)
    return r


def _neon_write_ok(tag: str) -> bool:
    """Did the queued write with this tag succeed? The mark runs after it on
    the same serial writer, so the result is already in."""
    with _writer._results_lock:
        return any(t == tag and ok for t, ok, *_ in _writer._results)


def write_answers(answers: dict, sunday: _dt.date) -> str:
    """Through the excel-http daemon only (Neon-off-Excel step 2, 2026-11-06;
    no raw ix-osa script behind it since 2026-11-29). The week label resolves
    through the daemon's 1分+1s col-A lookup. A chunk the daemon queued (Excel
    not answering) is recorded and will land: that is a save. Any other
    failure raises; plain sets, so a rerun after a partial failure is harmless."""
    items = daemon_writes(answers)
    if not items:
        return "OK: nothing to write"
    label = week_row_label(sunday)
    src = "1s survey %s" % label
    wrote, queued, row = 0, 0, None
    for i in range(0, len(items), WRITE_CHUNK):
        chunk = items[i:i + WRITE_CHUNK]
        r = _batch_write_retry(chunk, label, src)
        if neon_excel.is_queued(r):
            queued += len(chunk)
            continue
        if not r.get("ok") or r.get("fallback"):
            raise RuntimeError("%s write failed: %s" % (SHEET, r.get("error") or r))
        wrote += len(r.get("results") or []); row = r.get("row")
    if queued:
        return "QUEUED: week %s wrote=%d queued=%d (recorded by excel-http; lands when Excel answers)" % (
            label, wrote, queued)
    return "OK: weekRow=%s wrote=%d" % (row, wrote)


def _mark_1s_done(confirm: dict | None = None) -> str:
    """Close the weekly 1s card through run.py (dtd's own done path), only
    after a successful Neon write. `confirm` (the --detach child) also
    records whether the close was CONFIRMED, so the caller can put the dtd
    row back when it was not; that path uses run_bounded, because a hung
    grandchild in a detached process has nobody to press ^C."""
    if not _neon_write_ok(SHEET):
        return "1s not marked: Neon write failed"
    if confirm is None:
        subprocess.run(["/usr/bin/python3",
                        str(Path.home() / "i446-monorepo/tools/did/run.py"), "1s"],
                       capture_output=True, text=True, timeout=120)
        return "1s marked done"
    proc = run_bounded(["/usr/bin/python3", str(RUN_PY), "1s"], timeout=120)
    out = (proc.stdout or "") + (proc.stderr or "")
    tail = out.strip().splitlines()
    confirm["line"] = tail[-1].strip() if tail else "exit %s" % proc.returncode
    # run_1n prints "+ todoist closed" on a close and "already done this
    # week" for a card that already rolled forward; both mean it is not open.
    confirm["closed"] = proc.returncode == 0 and any(
        k in out for k in ("todoist closed", "already done this week", "already closed"))
    return "1s marked done" if confirm["closed"] else "1s NOT closed: %s" % confirm["line"]


def queue_save(answers: dict, sunday: _dt.date, no_mark: bool,
               confirm: dict | None = None) -> None:
    """Queue the Neon write, then (unless no_mark) the 1s mark, on the one
    serial writer. Completing the survey IS completing the weekly 1s task
    (user decision 2026-07-21); the two stay serialized, not concurrent
    (JM 2026-08-11, see 0s.py). RECOVERY_DIR is re-read each call so tests
    that monkeypatch it after module load still take effect."""
    _writer.recovery_dir = RECOVERY_DIR
    _writer.queue(write_answers, answers, sunday, tag=SHEET,
                  recovery_payload=answers)
    if not no_mark:
        # A closure, not an argument: queue() deep-copies its args, and the
        # caller reads `confirm` back after drain().
        _writer.queue(lambda: _mark_1s_done(confirm), tag="1s-mark")


def _neon_saved() -> bool:
    """After drain(): did the Neon write POSITIVELY succeed? Not `all_ok`:
    drain() is also True when the worker died without recording a result."""
    return any(t == SHEET and ok for t, ok, *_ in _writer.last_results)


# ---------------------------------------------------------------------------
# --detach (dtd, 2026-11-17): "move saving ... (all surveys) to the background
# so that the UI is more snappy, and then we can have the bottom notification
# letting me know when it is saved." The form used to stay up through the
# whole Neon write (+1.5s to show the tick), then main() slept another second.
# With --detach the form process does no Excel/Todoist work at all: it writes
# the answers to RECOVERY_DIR, starts ONE detached child (this script,
# --from-json ... --report-hdr) and exits; the child does today's writes in
# today's order and reports in dtd's status line (lib/form_detach.py).
# ---------------------------------------------------------------------------

def pending_path(sunday: _dt.date) -> Path:
    return RECOVERY_DIR / ("pending-%s-%d.json" % (week_row_label(sunday), os.getpid()))


def detach_save(answers: dict, sunday: _dt.date, no_mark: bool) -> tuple[bool, Path | None]:
    """Hand the save to a detached child. (True, file) once the child is
    running; (False, file or None) when the hand-off failed and the caller
    must save inline (the file, if written, still holds the answers)."""
    path = pending_path(sunday)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(dict(answers, **{WEEK_KEY: sunday.isoformat()}),
                                  ensure_ascii=False, indent=1))
        os.replace(tmp, path)
    except OSError:
        return False, None
    # Hide the dtd row only when this save closes the card dtd opened the
    # form from, and BEFORE the spawn so the child's unhide can never run
    # ahead of it (lib/dtd_hide.py). dtd's own route passes --no-mark.
    hid = (not no_mark) and dtd_hide.hide_card()
    argv = [sys.executable, str(Path(__file__).resolve()), sunday.isoformat(),
            "--from-json", str(path), "--unlink-json", "--expanded", "--report-hdr"]
    if no_mark:
        argv.append("--no-mark")
    try:
        form_detach.spawn_detached(argv, LOG)
    except OSError:
        if hid:
            dtd_hide.unhide_card()
        return False, path
    # The clock keeps the text different from whatever the header held when
    # the form opened: dtd's wrapper overwrites an UNCHANGED header with its
    # generic tick. The child's own line comes later (announce() waits for
    # this process to exit).
    form_detach.hdr("⏳ 1s week %s: saving in the background … (%s)"
                    % (week_row_label(sunday), time.strftime("%H:%M:%S")), poke=False)
    return True, path


def run_from_json(args, sunday: _dt.date, dates: list[_dt.date]) -> int:
    """--from-json: the non-interactive write, and (with the hidden
    --expanded/--unlink-json/--report-hdr) the --detach child."""
    src = Path(args.from_json)
    answers = json.loads(src.read_text())
    week = answers.pop(WEEK_KEY, None) if isinstance(answers, dict) else None
    if week and not args.date:
        sunday, _sat = week_range(week)
        dates = [sunday + _dt.timedelta(days=i) for i in range(7)]
    if not args.expanded:
        ctx = fetch_context(dates) if not args.print_script else {k: [] for k in DAILY_COLS}
        answers = expand_selections(answers, ctx)

    if args.print_script:
        print(json.dumps({"sheet": SHEET, "date": week_row_label(sunday),
                          "writes": daemon_writes(answers)}, ensure_ascii=False, indent=2))
        return 0

    filled = sum(1 for k, _l, _c, _kind, _ck in FIELDS if (answers.get(k) or "").strip())
    confirm = {} if args.report_hdr else None
    queue_save(answers, sunday, args.no_mark, confirm)

    all_ok = _writer.drain()
    saved = _neon_saved()
    label = week_row_label(sunday)
    if all_ok and (saved or not args.report_hdr):
        print("✓ 1s saved to Neon — %s week %s, %d field%s written" % (
            SHEET, label, filled, "" if filled == 1 else "s"))
    if not args.report_hdr:
        if args.unlink_json and saved:
            src.unlink(missing_ok=True)
        return 0 if all_ok else 1

    # --- the --detach child's report ---
    closed = bool(confirm.get("closed"))
    if not args.no_mark and not closed:
        dtd_hide.unhide_card()   # still open in Todoist: show the row again
    if saved:
        if args.unlink_json:
            src.unlink(missing_ok=True)
        if args.no_mark or closed:
            msg = "✓ 1s week %s saved (%d field%s)%s" % (
                label, filled, "" if filled == 1 else "s", "" if args.no_mark else " · 1s closed")
        else:
            why = confirm.get("line") or next(
                (m for t, ok, m, _r in _writer.last_results if t == "1s-mark" and not ok), "no result")
            msg = "✗ 1s week %s save FAILED (1s card NOT closed: %s) answers are in Neon" % (label, why)
    else:
        rec = next((r for t, ok, _m, r in _writer.last_results if t == SHEET and not ok and r), None)
        why = next((m for t, ok, m, _r in _writer.last_results if t == SHEET and not ok),
                   "writer died without a result")
        if rec and args.unlink_json:
            src.unlink(missing_ok=True)   # the recovery dump is the replayable copy
        msg = "✗ 1s week %s save FAILED (%s: %s) answers in %s" % (
            label, SHEET, " ".join(str(why).split())[:120], rec or src)
    print("1s saver → " + msg, flush=True)
    form_detach.announce(msg)
    return 0 if msg.startswith("✓") else 1


# ---------------------------------------------------------------------------
# Full-screen form (prompt_toolkit) — same interaction grammar as 0s.py
# ---------------------------------------------------------------------------

def _ctx_lines(ctx_list: list[tuple[int, str]], dates: list[_dt.date]) -> str:
    lines = []
    for di, text in ctx_list:
        d = dates[di]
        one = " / ".join(t.strip() for t in text.splitlines() if t.strip())
        lines.append("%d %s %d/%d · %s" % (di + 1, DAY_ABBR[di], d.month, d.day, one))
    return "\n".join(lines)


def run_form(sunday: _dt.date, dates: list[_dt.date], ctx: dict,
             no_mark: bool = False, detach: bool = False) -> dict | None:
    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, ScrollablePane, VSplit, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style
    from prompt_toolkit.widgets import Frame, TextArea

    areas = {}
    rows = []
    for key, label, _col, kind, ckey in FIELDS:
        ml = kind == "textml"
        area = TextArea(multiline=ml, height=(3 if ml else 1), wrap_lines=True,
                        style="class:input", scrollbar=ml)
        areas[key] = (area, kind, label)
        tag = " #" if kind == "num" else (" (digit=pick day)" if ckey else "")
        lbl = Window(FormattedTextControl(label + tag), width=28,
                     style="class:label", dont_extend_width=True)
        if ckey and ctx.get(ckey):
            hint = _ctx_lines(ctx[ckey], dates)
            rows.append(Window(FormattedTextControl(hint), style="class:ctx",
                               height=len(hint.splitlines()), wrap_lines=False))
        rows.append(VSplit([lbl, Window(width=1, char=" "), area]))

    msg = {"text": ""}
    status = Window(FormattedTextControl(
        lambda: msg["text"] or "digits pick day answers · Enter/Tab next · "
                                "Tab/Esc/blank-Enter on last field saves · ^Q cancel"),
        height=1, style="class:status")

    body = HSplit(rows, padding=0)
    root = HSplit([Frame(ScrollablePane(body),
                         title="1s · week %s (%s–%s)" % (
                             week_row_label(sunday), _mdy(sunday), _mdy(dates[-1]))),
                   status])

    ordered = [(k, areas[k][0], areas[k][1]) for k, *_ in FIELDS]
    last_idx = len(ordered) - 1

    def _focused_idx(app):
        cc = app.layout.current_control
        for i, (_k, a, _kind) in enumerate(ordered):
            if a.control is cc:
                return i
        return None

    submitting = {"active": False}

    async def _submit(app):
        bad = [lbl for _k, (a, kind, lbl) in areas.items()
               if kind == "num" and a.text.strip() and not _is_num(a.text.strip())]
        if bad:
            msg["text"] = "Not a number: " + ", ".join(bad)
            return

        # The form stays alive (and listening for keys) through the whole
        # write below, so a second Escape/^S/Enter while "Saving to Neon…"
        # is showing would otherwise re-run this and double-write.
        if submitting["active"]:
            return
        submitting["active"] = True

        answers = expand_selections(
            {k: a.text.strip() for k, (a, _kind, _lbl) in areas.items()}, ctx)
        filled = sum(1 for k, _l, _c, _kind, _ck in FIELDS
                     if (answers.get(k) or "").strip())

        if detach:
            # --detach: no write here at all. main() hands the answers to a
            # detached child and exits; "pending" tells it nothing is saved.
            app.exit(result={"answers": answers, "all_ok": None,
                             "filled": filled, "pending": True})
            return

        # Keep the form on screen through the whole write instead of exiting
        # immediately: exiting drops back to the plain terminal (which can be
        # showing anything left over from before this pane's shell started —
        # a login MOTD, a stray "You have mail.", whatever) and the AppleScript
        # round trip to Ix can take 15s+, so a blank/stale-looking screen sat
        # there with no sign anything was happening (JM 2026-08-16: saved 1s,
        # screen just showed "you have mail", no indication of what was going
        # on or whether the Neon write actually succeeded).
        msg["text"] = "Saving to Neon…"
        app.invalidate()

        def _do_write():
            queue_save(answers, sunday, no_mark)
            # report=False: a background thread printing while this
            # full-screen Application still owns the terminal corrupts the
            # display (see review_form_writer.py) — the status line above is
            # this form's report instead. main() prints the detailed
            # per-write lines from _writer.last_results once the app exits.
            return _writer.drain(report=False)

        loop = asyncio.get_running_loop()
        all_ok = await loop.run_in_executor(None, _do_write)

        if all_ok:
            msg["text"] = "✓ saved to Neon — %d field%s written" % (
                filled, "" if filled == 1 else "s")
        else:
            msg["text"] = "✗ save FAILED — details after this closes"
        app.invalidate()
        await asyncio.sleep(1.5 if all_ok else 3.0)
        app.exit(result={"answers": answers, "all_ok": all_ok, "filled": filled})

    kb = KeyBindings()

    @kb.add("tab", eager=True)
    async def _(e):
        if _focused_idx(e.app) == last_idx:
            await _submit(e.app)
        else:
            e.app.layout.focus_next()

    @kb.add("s-tab", eager=True)
    def _(e):
        e.app.layout.focus_previous()

    @kb.add("enter", eager=True)
    async def _(e):
        idx = _focused_idx(e.app)
        if idx is None:
            return
        kind = ordered[idx][2]
        if kind == "textml":
            if idx == last_idx:
                # blank line (Enter on an already-empty line) on the last
                # field finishes the form instead of adding another newline
                before = e.current_buffer.document.text_before_cursor.split("\n")
                if len(before) >= 2 and before[-1] == "" and before[-2] == "":
                    await _submit(e.app)
                    return
            e.current_buffer.insert_text("\n")
        elif idx == last_idx:
            await _submit(e.app)
        else:
            e.app.layout.focus_next()

    @kb.add("escape")   # not eager: Opt+Backspace (ESC DEL) must reach backward-kill-word
    async def _(e):
        await _submit(e.app)

    @kb.add("c-s")
    async def _(e):
        await _submit(e.app)

    @kb.add("c-q")
    @kb.add("c-c")
    def _(e):
        e.app.exit(result=None)

    style = Style([
        ("label", "fg:#7c7c7c"),
        ("input", "bg:#1b1b1b fg:#cfcfcf"),
        ("ctx", "fg:#5f875f"),
        ("status", "bg:#111111 fg:#00e676"),
        ("frame.border", "fg:#333333"),
    ])

    app = Application(layout=Layout(root, focused_element=areas[FIELDS[0][0]][0]),
                      key_bindings=kb, full_screen=True, style=style,
                      mouse_support=True)
    app.timeoutlen = 0.05   # lone Esc fires after 50ms instead of the 1s chord wait
    # None on cancel (^Q/^C); on submit, _submit() has already written to
    # Neon (and printed live progress in the status line) before exiting, so
    # this returns {"answers", "all_ok", "filled"} rather than a bare marker.
    return app.run()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("date", nargs="?", help="any date in the review week (default: last completed week)")
    ap.add_argument("--from-json", help="write answers from a JSON file instead of the form")
    ap.add_argument("--print-script", action="store_true", help="print the daemon write plan (JSON), do not write")
    ap.add_argument("--print-context", action="store_true", help="dump the fetched daily context")
    ap.add_argument("--check-week", action="store_true",
                    help="report week-completeness blockers and exit (3 = blockers found)")
    ap.add_argument("--force", action="store_true",
                    help="open the form even with week-completeness blockers")
    ap.add_argument("--no-mark", action="store_true",
                    help="do not mark the 1s task done after a successful save")
    ap.add_argument("--detach", action="store_true",
                    help="after the form, save in a detached child and exit at once (dtd)")
    ap.add_argument("--unlink-json", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--expanded", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--report-hdr", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    sunday, saturday = week_range(args.date)
    dates = [sunday + _dt.timedelta(days=i) for i in range(7)]

    if args.print_context:
        print(json.dumps(fetch_context(dates), ensure_ascii=False, indent=2))
        return 0

    if args.check_week:
        blockers = check_week(dates)
        if any(blockers.values()):
            report_blocked(blockers)
            return 3
        print("week %s complete — 1s clear to run" % week_row_label(sunday))
        return 0

    if args.from_json:
        if not args.report_hdr:
            return run_from_json(args, sunday, dates)
        try:
            return run_from_json(args, sunday, dates)
        except BaseException as e:  # noqa: BLE001  the child has no screen: say it in dtd
            if not args.no_mark:
                dtd_hide.unhide_card()
            form_detach.announce("✗ 1s save FAILED (%s: %s) answers in %s" % (
                type(e).__name__, " ".join(str(e).split())[:120], args.from_json))
            raise

    ctx = fetch_context(dates)
    # Hard gate (user decision 2026-07-21): the weekly review may not run
    # on an incomplete week — missing daily surveys / time recording / 0l
    # must be backfilled first. --force is the deliberate escape hatch.
    if not args.force:
        blockers = check_week(dates, ctx)
        if any(blockers.values()):
            report_blocked(blockers)
            print("(rerun with --force to fill the survey anyway)")
            return 3

    # run_form() writes to Neon (and marks 1s done) itself, from inside the
    # still-live full-screen app — see _submit() there. That's what puts
    # "Saving to Neon…" and the ✓/✗ result on screen for the whole AppleScript
    # round trip, instead of exiting to a blank/stale terminal and leaving the
    # user guessing whether anything happened (JM 2026-08-16).
    result = run_form(sunday, dates, ctx, no_mark=args.no_mark, detach=args.detach)
    if result is None:
        print("1s survey cancelled.")
        return 1

    if result.get("pending"):
        # --detach: nothing has been written yet (see _submit).
        if not result["filled"]:
            # Esc on an untouched form: no child, no round trip.
            print("1s → nothing filled, nothing written.")
            return 0
        spawned, pending = detach_save(result["answers"], sunday, args.no_mark)
        if spawned:
            print("1s → week %s: saving in the background (log: %s)" % (
                week_row_label(sunday), LOG))
            return 0
        # The child could not start: save here, as the form always did. The
        # answers file (if it was written) stays until Neon has them.
        print("1s → background save unavailable, saving inline …", flush=True)
        queue_save(result["answers"], sunday, args.no_mark)
        result["all_ok"] = _writer.drain(report=False)
        if pending is not None and _neon_saved():
            pending.unlink(missing_ok=True)

    all_ok = result["all_ok"]
    filled = result["filled"]

    # The form suppressed its own report (report=False, to avoid a
    # background thread printing over a live full-screen Application) — print
    # the per-write detail now that the screen is back to normal.
    for tag, ok, msg_, rec_path in _writer.last_results:
        label = tag or "write"
        if ok:
            print("→ %s ✓ %s" % (label, msg_))
        else:
            print("→ %s ✗ FAILED: %s" % (label, msg_))
            if rec_path:
                print("→ answers saved to %s -- replay once fixed" % rec_path)

    # Belt-and-braces: run_form() already drained the writer while the form
    # was still on screen, so this is normally a fast no-op — but it's the
    # same guard the interactive path has always had against closing the
    # pane while a queued write might still need the terminal to report its
    # result.
    _writer.drain()

    if all_ok:
        print("✓ 1s saved to Neon — %s week %s, %d field%s written" % (
            SHEET, week_row_label(sunday), filled, "" if filled == 1 else "s"))
        if args.detach:
            # Inline fallback inside dtd: the pane is dtd's, never close it.
            return 0
        # Interactive runs close their own cmux tab after a successful save,
        # so the survey doesn't leave a stray pane sitting at a shell prompt
        # (user decision 2026-08-02).
        time.sleep(1.0)
        try:
            subprocess.run(["cmux", "close-surface"], capture_output=True,
                            text=True, timeout=10)
        except Exception:  # noqa: BLE001
            pass  # not running in a cmux pane, or cmux unavailable — fine
    else:
        # Leave the pane open on failure so the recovery-file path above
        # (and the raw AppleScript error) stay readable instead of vanishing
        # with the tab.
        print("→ leaving this pane open — close it once you've handled the failure.")

    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
