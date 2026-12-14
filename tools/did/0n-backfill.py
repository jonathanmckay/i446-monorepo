#!/usr/bin/env python3
"""0n-backfill.py — /0n: mark a 0₦ habit done on its own row (past, today, or
tomorrow during 戌/亥), credit the points TODAY.

Usage:
    0n-backfill.py <habit> <date> [value] [--move-only] [--dry-run]

    <date>   09.18 | 9/18 | 9.18 | 2026-09-18 | yesterday | tomorrow
             Usually a past date. TODAY is also fine: the mark lands on
             today's row and Excel credits today directly, so nothing moves.
             TOMORROW is allowed only during 戌/亥 (18:00-22:00 local), so the
             next day's row can be pre-marked at wind-down with the points
             still landing today (2026-10-17, per JM). Points ALWAYS land on
             today, whichever day the mark goes to.
    [value]  cell value to write (default 1). Variable / cumulative habits
             (hiit, 冥想, 问学, xk20, ...) take minutes: '+N' adds to the cell,
             '=N' sets it, bare N adds for CUMULATIVE_0N and sets otherwise
             (same as /did). Whatever 0分 change Excel makes on that row is
             measured and moved; none (points only via weekly 1n+) = nothing
             moves. Habit and date may come in either order.
    --move-only  the 0n cell is ALREADY marked (by hand, or by an earlier run
             whose 0分 half failed): skip the 0n write and only relocate the
             row-2 weight from the past day to today.
    --dry-run    read everything, write nothing, print the plan.

Why a dedicated tool: Excel derives 0分 points from 0n by formula
(0n!BF = SUMPRODUCT(marks, row 2) → 0分!T 个, and similar chains for 媒/m5/i9/
xk/思). Marking a past row therefore credits the PAST day. The user's manual
fix was "mark the row, then subtract from that day and add to today". This
script does exactly that, atomically enough:

  1. Read through the excel-http daemon (read_pre_image): 0n row-2 weight +
     the target cell, and the 0分 P..Z values on the past row.
     Measure on the book (measure_on_book, 2026-12-12): load the Neon book
     (lib/neon/book.py, the store the daemon writes since the book became
     primary), apply the mark with bookops, let neon.calc recompute, and
     diff 0分 P..Z. Deltas = post - pre, per column. That captures every
     routing the formulas apply (个 for most habits, 媒 for hcmc columns, m5
     for m5x2 columns, and 0g's extra +9 on 0分!Q) without hard-coding them.
     Excel is not asked: in book mode it is a lagging mirror, so a
     `calculate full` there measured 0 and the mark was reverted.
  2. Sanity, BEFORE anything is written: Σdeltas must equal weight × value
     (0g may add exactly +9 on Q); variable habits must move every column
     the way the cell moved. Anything else → nothing written, nothing moves.
     Then the 0n cell is set through the daemon (daemon_set, journaled); an
     echo that differs from what the book measured (a write raced in) is
     reverted through the daemon. No half-states.
  3. Through the excel-http daemon (ledger `src: "0n backfill <habit> <date>"`):
     batch_append "-N" per changed column on the past date, "+N" on today.
     0分!D (Σ), E/F, G:O are never touched: D sums P:Y, today's live block
     formula absorbs the +N, and the past row's locked block cells are
     unaffected because the past row nets to zero.
  4. Refresh the dashboard points cache (same refresher /0t uses), print
     JSON. No `save workbook`: the book needs none.

Never stamps the 0l/0t "N color" time (0n!AF) — that is a same-day ritual
stamp and would drag the 111-point all-colors bonus with it.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

# --- project imports ---------------------------------------------------------
sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
from neon import excel as neon_excel  # noqa: E402
from neon import book as neon_book, bookops  # noqa: E402
import blocks  # noqa: E402
import daytime  # noqa: E402

_DID_PATH = Path(__file__).resolve().parent / "did-fast.py"

FEN_COLS = list(range(16, 27))  # 0分 P..Z
FEN_NAMES = {16: "-1₦", 17: "0g", 18: "i9", 19: "m5", 20: "个", 21: "媒",
             22: "思", 23: "hcb", 24: "xk", 25: "社", 26: "n156"}
# 0n column range → 0分 column that its row-2 weight flows to (used only for
# --move-only, where nothing is written to 0n and so no delta can be measured).
RANGE_TO_FEN = [((4, 13), 20), ((17, 20), 20),   # D:M, Q:T → 个
                ((14, 16), 21),                   # N:P   → 媒
                ((27, 29), 19),                   # AA:AC → m5
                ((21, 26), 18),                   # U:Z   → i9
                ((36, 41), 24),                   # AJ:AO → xk
                ((42, 45), 22)]                   # AP:AS → 思


def _did():
    spec = importlib.util.spec_from_file_location("did_fast_for_0n", _DID_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["did_fast_for_0n"] = mod
    spec.loader.exec_module(mod)
    return mod


# --- pure helpers (unit-tested) ---------------------------------------------
def col_letter(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def parse_target_date(raw: str, today: date) -> date:
    """'09.18' | '9/18' | '9.18' | '2026-09-18' | 'today' | 'yesterday' | 'tomorrow' → date.
    M/D with no year: tomorrow's own M/D means tomorrow (advance marking,
    gated to 戌/亥 in main); any other M/D after today picks last year.
    Last year's tomorrow-date needs the ISO form."""
    raw = raw.strip().lower()
    if raw == "today":
        return today
    if raw == "yesterday":
        return today - timedelta(days=1)
    if raw == "tomorrow":
        return today + timedelta(days=1)
    if len(raw) == 10 and raw[4] == "-":
        return date.fromisoformat(raw)
    sep = "." if "." in raw else "/"
    m, d = (int(p) for p in raw.split(sep))
    tomorrow = today + timedelta(days=1)
    if (m, d) == (tomorrow.month, tomorrow.day):
        return tomorrow
    y = today.year
    if (m, d) > (today.month, today.day):
        y -= 1
    return date(y, m, d)


def looks_like_date(raw: str) -> bool:
    try:
        parse_target_date(raw, date(2026, 6, 15))
        return True
    except (ValueError, TypeError):
        return False


def order_args(a: str, b: str) -> tuple[str, str]:
    """(habit, date) in either order: '/0n 11.02 hiit +15' works like
    '/0n hiit 11.02 +15' (2026-11-03). Habit headers never parse as dates."""
    if looks_like_date(a) and not looks_like_date(b):
        return b, a
    return a, b


def split_args(a: str, b: str, value: str | None) -> tuple[str, str, str]:
    """(habit, date, value). '/0n nvc 15' has no date: a bare whole number can't
    be one (dates carry . / or -), so it is the value, for today (2026-11-06:
    it landed in the date slot and crashed, so nothing was written)."""
    if value is None:
        for habit, raw in ((a, b), (b, a)):
            if re.fullmatch(r"[+=]?\d+", raw):
                return habit, "today", raw
    habit, day = order_args(a, b)
    # A cell that holds 分: marking it done is its default (did-fast
    # POINT_0N_DEFAULT): NVC 3, ontime 15.
    done = {"nvc": "3", "ontime": "15"}.get(habit.strip().lower(), "1")
    return habit, day, done if value is None else value


def parse_value(raw: str, cumulative: bool) -> tuple[str, float]:
    """'+N' → add, '=N' → set, bare N → add for CUMULATIVE_0N habits (same
    as /did, which adds for them) and set for everything else."""
    s = raw.strip()
    if s.startswith("+"):
        mode, s = "add", s[1:]
    elif s.startswith("="):
        mode, s = "set", s[1:]
    else:
        mode = "add" if cumulative else "set"
    try:
        n = float(s)
    except ValueError:
        raise ValueError(f"value {raw!r} is not numeric") from None
    return mode, (int(n) if n.is_integer() else n)


def deltas_follow_change(deltas: dict[int, float], change: float) -> bool:
    """Variable habits have no row-2 model to check against, so the measured
    0分 change is moved as-is. Guard: every column moved the same way the cell
    did (a stray recalc of an unrelated column shows up as a wrong sign)."""
    if change == 0:
        return not deltas
    return all((v > 0) == (change > 0) for v in deltas.values())


def advance_window_open(now: datetime) -> bool:
    """Tomorrow may be marked early only during 戌/亥 — the two evening
    wind-down blocks (18:00-22:00 local on the 04:00-wake schedule)."""
    return blocks.BLOCK_START["戌"] <= now.hour < blocks.BLOCK_START["亥"] + 2


def fmt_num(x: float) -> str:
    """26.0 → '26', 7.5 → '7.5' (formula-append hygiene: no '26.0', no '--')."""
    return str(int(round(x))) if abs(x - round(x)) < 1e-9 else f"{x:g}"


def signed(x: float) -> str:
    return ("+" if x >= 0 else "-") + fmt_num(abs(x))


def already_credited(pre0n: str) -> bool:
    """True when the 0n cell already holds a mark: any value other than blank
    or 0 (2026-09-28, per JM: /0n on an already-marked day just reports that
    credit was taken -- no need to check Neon first)."""
    txt = (pre0n or "").strip()
    if txt == "":
        return False
    try:
        return float(txt) != 0
    except ValueError:
        return True  # non-numeric text in the cell still counts as marked


def parse_num(s: str) -> float:
    s = (s or "").strip()
    if s in ("", "missing value"):
        return 0.0
    try:
        return float(s)
    except ValueError as e:  # '#REF!', '#VALUE!', text
        raise ValueError(f"non-numeric cell value {s!r}") from e


def compute_deltas(pre: dict[int, float], post: dict[int, float]) -> dict[int, float]:
    out = {}
    for c in FEN_COLS:
        d = round(post.get(c, 0.0) - pre.get(c, 0.0), 2)
        if abs(d) >= 0.005:
            out[c] = d
    return out


def deltas_match_expected(deltas: dict[int, float], expected: float,
                          habit_col: int) -> bool:
    """Σdeltas == weight × value, except the 0g habit (0n!T = col 20) which also
    adds exactly +9 on 0分!Q via IF('0n'!T<>0,9,0)."""
    total = round(sum(deltas.values()), 2)
    if abs(total - expected) < 0.005:
        return True
    if habit_col == 20 and deltas.get(17) == 9 and abs(total - expected - 9) < 0.005:
        return True
    return False


def fen_col_for_habit(habit_col: int) -> int:
    for (lo, hi), fen in RANGE_TO_FEN:
        if lo <= habit_col <= hi:
            return fen
    return 20


def week_start(d: date) -> date:
    """Sunday-anchored week (matches did-fast calc_week_mw)."""
    return d - timedelta(days=(d.weekday() + 1) % 7)


class ExcelReadError(Exception):
    """A read through excel-http that did not come back usable. main() turns
    it into the same "ERROR: excel read failed: ..." exit a failed osascript
    read produced."""


# Date rows the old AppleScript lookup scanned on both sheets. Kept so the
# daemon lookup accepts exactly the rows it did: 0分's first date (1/4, row 2)
# stays "not found", as before. Widen here if that date should ever work.
DATE_ROW_FIRST, DATE_ROW_LAST = 3, 500


def _cell_text(v) -> str:
    """A daemon cell value as the old script printed it: blank for an empty
    cell, else the text Excel's AppleScript value coerces to ("1.0")."""
    v = "" if v is None else str(v)
    return "" if v == "missing value" else v


def _date_row(sheet: str, md: str) -> int:
    """Row of `md` ('M/D') on `sheet` via excel-http /lookup: the same lookup
    daemon_set and batch_append resolve their rows with, so the row read here
    is the row written later."""
    resp = neon_excel.lookup(sheet, md)
    if isinstance(resp, dict) and resp.get("ok") is True:
        try:
            row = int(resp.get("row"))
        except (TypeError, ValueError):
            row = 0
        if DATE_ROW_FIRST <= row <= DATE_ROW_LAST:
            return row
        raise ExcelReadError(f"ERROR: date {md} not found in {sheet}")
    err = str((resp or {}).get("error") or "excel-http unreachable")
    if err == "date_not_found":
        raise ExcelReadError(f"ERROR: date {md} not found in {sheet}")
    detail = (resp or {}).get("detail")
    raise ExcelReadError(f"{sheet} row lookup for {md}: {err}" + (f" ({detail})" if detail else ""))


def _cell_value(sheet: str, col: str, row: int) -> str:
    resp = neon_excel.read(sheet, col, row=row)
    if not isinstance(resp, dict) or resp.get("ok") is not True:
        err = resp.get("error") if isinstance(resp, dict) else None
        raise ExcelReadError(f"{sheet}!{col}{row}: {err or 'read failed'}")
    return _cell_text(resp.get("value"))


def read_pre_image(habit_col: int, month: int, day: int) -> dict:
    """The read half of /0n through excel-http (2026-11-25, was one raw
    AppleScript): both date rows, the habit's row-2 weight, the 0n cell before
    the write and the 0分 P..Z pre-image. Same dict parse_script_output gave
    for that script: {"n_row", "f_row", "WEIGHT", "PRE0N", "PRE": {16..26:
    float}, "POST": {}}. Reads only. Raises ExcelReadError when any of it is
    missing or refused; a non-numeric 0分 cell raises ValueError, as it did."""
    md = f"{month}/{day}"
    col = col_letter(habit_col)
    try:
        n_row = _date_row("0n", md)
        f_row = _date_row("0分", md)
        weight = _cell_value("0n", col, 2)
        pre0n = _cell_value("0n", col, n_row)
        rng = f"{col_letter(FEN_COLS[0])}{f_row}:{col_letter(FEN_COLS[-1])}{f_row}"
        fen = neon_excel.read_range("0分", rng)
    except ExcelReadError:
        raise
    except Exception as e:  # noqa: BLE001 — transport errors are read failures
        raise ExcelReadError(str(e) or type(e).__name__) from e
    if not isinstance(fen, dict) or fen.get("ok") is not True:
        err = fen.get("error") if isinstance(fen, dict) else None
        raise ExcelReadError(f"0分!{rng}: {err or 'read failed'}")
    rows = fen.get("rows") or []
    if len(rows) != 1 or len(rows[0]) != len(FEN_COLS):
        # A short row would shift every column's pre-image.
        raise ExcelReadError(f"0分!{rng}: expected 1 row of {len(FEN_COLS)} cells, got "
                             f"{len(rows)} row(s) of {len(rows[0]) if rows else 0}")
    return {"n_row": n_row, "f_row": f_row, "WEIGHT": weight, "PRE0N": pre0n,
            "PRE": {c: parse_num(_cell_text(v)) for c, v in zip(FEN_COLS, rows[0])},
            "POST": {}}


def _fen_values(b, f_row: int) -> dict[int, float]:
    """0分 P..Z on one row of the book, as numbers (blank = 0). An error cell
    is refused: a #REF! read as 0 would be moved as points."""
    out = {}
    for c in FEN_COLS:
        v = b.value("0分", c, f_row)
        if v is None:
            out[c] = 0.0
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out[c] = float(v)
        else:
            raise ExcelReadError(f"book 0分!{col_letter(c)}{f_row} is {v!r}, not a number")
    return out


def measure_on_book(habit_col: int, md: str, nv, rows: tuple[int, int], pre0n: str) -> dict:
    """The 0分 change the mark makes, measured on the Neon book (2026-12-12):
    load it, read 0分 P..Z, apply the 0n set with bookops (what the daemon's
    book handler does), let neon.calc recompute, read P..Z again. Nothing is
    written anywhere; the loaded book is thrown away.
    → {"PRE", "POST": {16..26: float}, "after": 0n value text after the set}.
    Raises ExcelReadError when there is no book, its rows are not the ones the
    daemon resolved, or its 0n cell is not the one the daemon read."""
    b = neon_book.load()
    if b is None:
        raise ExcelReadError("no Neon book on this host (no seed)")
    n_row, f_row = bookops.find_row(b, "0n", md), bookops.find_row(b, "0分", md)
    if (n_row, f_row) != tuple(rows):
        raise ExcelReadError(f"book rows {n_row}/{f_row} for {md} != daemon rows {rows[0]}/{rows[1]}")
    pre = _fen_values(b, f_row)
    col = col_letter(habit_col)
    _, before_value, after_value, _ = bookops.apply(b, "0n", col, n_row, "write", nv)
    if parse_num(_cell_text(before_value)) != parse_num(pre0n):
        raise ExcelReadError(f"book 0n!{col}{n_row} = {before_value!r}, daemon read {pre0n!r}")
    return {"PRE": pre, "POST": _fen_values(b, f_row), "after": _cell_text(after_value)}


def revert_landed(stdout: str, pre_raw: str) -> bool:
    """True when the revert script reports the cell back at its pre-value."""
    for line in stdout.splitlines():
        parts = line.split("\t")
        if parts[0] == "REVERTED":
            now = parts[1].strip() if len(parts) > 1 else ""
            if pre_raw in ("", "0", "0.0"):
                return now in ("", "0", "0.0")
            return parse_num(now) == parse_num(pre_raw)
    return False


def revert_or_die(habit_col: int, n_row: int, pre_raw: str, why: str, where: str,
                  src: str = "0n backfill revert") -> None:
    ok, now, err = daemon_set(habit_col, where, pre_raw, f"{src} (revert)")
    landed = ok and (parse_num(now) == parse_num(pre_raw) if pre_raw not in ("", "0", "0.0")
                     else now in ("", "0", "0.0"))
    if landed:
        raise SystemExit(f"ERROR: {why}; 0n write reverted, nothing moved")
    raise SystemExit(f"ERROR: {why}; REVERT DID NOT LAND ({(err or now)[:160]}): "
                     f"0n!{col_letter(habit_col)} on {where} may still hold the mark and its points "
                     "sit on that day. Check the cell; if it is marked, rerun with --move-only.")


# --- side effects --------------------------------------------------------------
def planned_value(pre_raw: str, value: float, vmode: str | None) -> float | None:
    """The 0n cell's new value, or None when a plain mark is already there
    (same guard the AppleScript used to apply: a set mark is never
    overwritten). vmode 'add' = cumulative minutes, 'set' = replace."""
    if vmode is None:
        return None if already_credited(pre_raw) else value
    if vmode == "add":
        return parse_num(pre_raw) + value
    return value


def daemon_set(habit_col: int, md: str, value, src: str, with_before: bool = False):
    """Set the 0n cell through the excel-http daemon (journaled, chain intact;
    2026-11-04: the AppleScript write was invisible to the ledger, so the
    strict check read every /0n mark as typed into 0n). '' clears it.
    Returns (ok, value now in the cell, error), plus the cell's value before
    the write when with_before (None when the daemon did not echo it)."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    try:
        r = neon_excel.batch_write("0n", [{"col": col_letter(habit_col), "value": value, "mode": "set"}],
                                   date=md, src=src)
    except Exception as e:  # noqa: BLE001
        return (False, "", str(e), None) if with_before else (False, "", str(e))
    res = (r.get("results") or [{}])[0]
    out = (bool(r.get("ok")), str(res.get("value", "")), str(r.get("error") or ""))
    if with_before:
        bv = res.get("before_value")
        return out + (None if bv is None else _cell_text(bv),)
    return out


REFRESH_LOG = Path.home() / "Library/Logs/refresh-points-cache.log"


def refresh_dashboard() -> str:
    """Start the dashboard points cache refresher and return at once. No
    `save workbook` first (2026-12-12): writes land in the book, which needs
    no save.

    Detached, never waited on (2026-12-14). The refresher reads the live
    workbook through xlwings, so it takes 3 s when Excel answers and its full
    120 s budget when Excel does not, and this call sat at the end of every
    backfill. That day JM saved the 0s survey for 12/12 at 14:14:50; the
    form's 0l step (did-fast -> this script) had its Neon writes in by
    14:14:53 and then waited here until 14:16:53, so the survey's own answers,
    queued behind it, reached Neon at 14:17:18 and /1s's completeness gate
    read the day as missing in between. The cache is cosmetic and the
    */30 cron rebuilds it regardless."""
    script = str(Path.home() / "i446-monorepo/tools/personal-dashboard/refresh-points-cache.sh")
    host_file = Path.home() / ".claude" / ".host-name"
    on_ix = host_file.exists() and host_file.read_text().strip() == "ix"
    cmd = ["bash", script] if on_ix else \
        ["ssh", "-o", "ConnectTimeout=20", "-o", "BatchMode=yes", "ix", f"bash {script}"]
    try:
        REFRESH_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(REFRESH_LOG, "ab") as log:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True)
    except OSError as e:
        return f"ERROR: {e}"
    return "refresh started in the background"


def resolve_habit(df, habit: str) -> tuple[str, int]:
    key = df.header_normalize(habit)
    headers = df.load_headers()["0n"]
    if key not in headers:
        headers = df.refresh_headers()["0n"]
    if key not in headers:
        close = [h for h in headers if key in h or h in key]
        raise SystemExit(f"ERROR: habit {habit!r} not a 0n header"
                         + (f"; close: {close}" if close else ""))
    return key, headers[key]


def main() -> int:
    # Never read stdin (2026-10-22: run inside `while read d; do ... done`, a
    # child here ate the loop's input and dates were silently skipped).
    try:
        os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    except OSError:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("habit")
    ap.add_argument("date")
    ap.add_argument("value", nargs="?")
    ap.add_argument("--move-only", action="store_true")
    ap.add_argument("--no-credit", action="store_true",
                    help="mark the habit done and back its points out of that day, "
                         "but credit nothing today (JM 2026-12-07: done, not earned)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--task", help="Todoist id of the habit card this backfill closes: "
                    "its Neon writes journal it ($JMSOURCE_TASK)")
    a = ap.parse_args()
    if not (a.dry_run or a.move_only) and not neon_excel.IS_IX:
        # The mark is measured on the Neon book, which lives beside the
        # daemon on Ix (seed + ledger are per-host files): run it there.
        r = subprocess.run(["ssh", "-o", "ConnectTimeout=20", "-o", "BatchMode=yes", "ix",
                            " ".join(["python3", shlex.quote(str(Path.home() / "i446-monorepo/tools/did/0n-backfill.py"))]
                                     + [shlex.quote(x) for x in sys.argv[1:]])],
                           stdin=subprocess.DEVNULL, timeout=300)
        return r.returncode
    if a.task:
        os.environ["JMSOURCE_TASK"] = a.task

    a.habit, a.date, a.value = split_args(a.habit, a.date, a.value)
    today = daytime.today()
    try:
        target = parse_target_date(a.date, today)
    except ValueError:
        raise SystemExit(f"ERROR: {a.date!r} isn't a date; use 9/18, 2026-09-18, today or yesterday")
    tomorrow = today + timedelta(days=1)
    if target > tomorrow:
        raise SystemExit(f"ERROR: {target} is more than one day ahead; "
                         "/0n reaches at most tomorrow (during 戌/亥)")
    if target == tomorrow and not advance_window_open(daytime.local_now()):
        raise SystemExit(f"ERROR: {target} is tomorrow; marking tomorrow is only "
                         "allowed during 戌/亥 (18:00-22:00 local)")
    in_place = target == today  # mark today's row: Excel credits today, no move
    if in_place and a.move_only:
        raise SystemExit("ERROR: --move-only with today's date is meaningless; "
                         "the points already sit on today")

    df = _did()
    key, col = resolve_habit(df, a.habit)
    # Variable/cumulative habits (hiit, 冥想, xk20, ...): minutes, not a
    # row-2 mark. Their points reach the day's 0分 through formulas of their
    # own (hiit: 0n!AE*2 → hcbi!Y → 0分!W), so the measured delta is moved
    # as-is (2026-11-03: '/0n 11.02 hiit +15' used to be refused).
    variable = key in df.CUMULATIVE_0N or key in df.VARIABLE_0N
    try:
        if variable:
            vmode, value = parse_value(a.value, key in df.CUMULATIVE_0N)
        else:
            vmode, value = None, parse_value(a.value, False)[1]
    except ValueError as e:
        raise SystemExit(f"ERROR: {e}")
    if variable and a.move_only:
        raise SystemExit(f"ERROR: --move-only can't size a variable habit's points ({key!r} has "
                         "no row-2 weight model); move them with neon.excel.batch_append")

    src = f"0n backfill {key} {target.isoformat()}"
    past_md = f"{target.month}/{target.day}"
    today_md = f"{today.month}/{today.day}"
    out: dict = {"habit": key, "0n_col": col_letter(col), "date": target.isoformat(),
                 "today": today.isoformat(), "value": value, "src": src}
    if variable:
        out["mode"] = vmode
    if week_start(target) != week_start(today):
        out["note"] = (f"cross-week move: {past_md} is in the week of "
                       f"{week_start(target).isoformat()}; that week's 1s totals change")

    # 1. read the weight, the cell and the 0分 pre-image (excel-http, reads only)
    do_write = not (a.move_only or a.dry_run)
    try:
        r = read_pre_image(col, target.month, target.day)
    except ExcelReadError as e:
        raise SystemExit(f"ERROR: excel read failed: {e}")
    weight = parse_num(r.get("WEIGHT", ""))
    pre0n = r.get("PRE0N", "")
    out.update({"weight": weight, "pre_0n": pre0n, "rows": [r["n_row"], r["f_row"]]})

    if weight <= 0 and not variable:
        raise SystemExit(f"ERROR: {key!r} has no row-2 weight ({weight}); nothing to move")

    # 1b. measure the mark's 0分 change on the book, guard it, THEN write the
    # mark through the daemon (2026-12-12: was write, `calculate full` in
    # Excel, re-read; a lagging mirror measured 0 and the mark was reverted)
    if do_write:
        nv = planned_value(pre0n, value, vmode)
        if nv is not None:
            try:
                m = measure_on_book(col, past_md, nv, (r["n_row"], r["f_row"]), pre0n)
            except (ExcelReadError, ValueError) as e:
                raise SystemExit(f"ERROR: book measure failed: {e}; nothing written, nothing moved")
            deltas = compute_deltas(m["PRE"], m["POST"])
            named = {FEN_NAMES[c]: v for c, v in deltas.items()}
            if variable:
                change = parse_num(m["after"]) - parse_num(pre0n)
                if not deltas_follow_change(deltas, change):
                    raise SystemExit(f"ERROR: measured 0分 change {named} doesn't follow the 0n change "
                                     f"{fmt_num(parse_num(pre0n))} → {fmt_num(parse_num(m['after']))} "
                                     f"for {key}; nothing written, nothing moved")
            elif not deltas_match_expected(deltas, weight * value, col):
                raise SystemExit(f"ERROR: measured 0分 change {named} != expected {weight * value} "
                                 f"for {key}; nothing written, nothing moved")
            ok, now, err, before = daemon_set(col, past_md, nv, src, with_before=True)
            if not ok:
                raise SystemExit(f"ERROR: 0n write failed ({err or now}); nothing written, nothing moved")
            if parse_num(now) != parse_num(m["after"]) or (
                    before is not None and parse_num(before) != parse_num(pre0n)):
                # Another write reached the cell between the measure and this
                # one: the measured change is not what landed. Put back what
                # the daemon says was there.
                revert_or_die(col, r["n_row"], pre0n if before is None else before,
                              f"0n!{col_letter(col)} {past_md}: daemon wrote {before!r} → {now!r}, "
                              f"the book measured {pre0n!r} → {m['after']!r}", past_md, src)
            r["POST0N"] = now
            r["DELTAS"] = deltas

    # 2. plan the move
    if variable and a.dry_run:
        pre = parse_num(pre0n)
        out["planned_0n"] = pre + value if vmode == "add" else value
        deltas = {}
        out["basis"] = "unmeasured (variable habit: a real run measures the 0分 change and moves it)"
    elif variable:
        deltas = r.get("DELTAS", {})              # measured and guarded on the book in 1b
        out["basis"] = "measured 0分 delta on the book (variable habit)"
        out["post_0n"] = r.get("POST0N", "")
        if not deltas:
            out["no_daily_points"] = ("no daily 0分 change: this habit's points flow via weekly 1n+, "
                                      "nothing to move")
    elif a.move_only:
        if pre0n == "":
            raise SystemExit(f"ERROR: --move-only but 0n!{col_letter(col)} on {past_md} is empty; "
                             "run without --move-only")
        deltas = {fen_col_for_habit(col): weight * value}
        out["basis"] = "row-2 weight (move-only, no delta measured)"
    elif a.dry_run:
        if already_credited(pre0n):
            out["warning"] = (f"0n cell already = {pre0n}; a real run will report "
                              "'credit already taken' and award nothing (use --move-only to force the move)")
        deltas = {fen_col_for_habit(col): weight * value}
        out["basis"] = "row-2 weight (dry-run estimate)"
    else:
        if already_credited(pre0n):
            # The write was skipped (planned_value). Not an error: the day is already marked, so its points were credited
            # when it was marked. Report and award nothing (2026-09-28).
            out.update({"already_credited": True, "moves": [], "points_awarded": 0,
                        "message": (f"credit already taken: 0n!{col_letter(col)} on {past_md} = {pre0n}; "
                                    "no additional points awarded (--move-only forces the move if "
                                    f"the points still sit on {past_md})")})
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        deltas = r["DELTAS"]                      # measured and guarded on the book in 1b
        out["basis"] = "measured 0分 delta on the book"
        out["post_0n"] = r.get("POST0N", "")

    moves = [{"col": col_letter(c), "name": FEN_NAMES[c], "pts": v} for c, v in deltas.items()]
    out["moves"] = moves
    if a.dry_run:
        out["dry_run"] = True
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if in_place or not moves:
        # Target row IS today: the 0n mark already credited today's 0分 by
        # formula. A back-out/credit pair on the same row would be ledger noise.
        # No moves (variable habit with no daily 0分 change): just refresh.
        if in_place:
            out["in_place"] = True
            out["credit"] = {"date": today_md, "ok": True, "note": "credited by formula, no move"}
        try:
            out["dashboard"] = refresh_dashboard()
        except Exception as e:  # noqa: BLE001
            out["dashboard"] = f"ERROR: {e}"
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    # 3. relocate through the daemon (ledger-journaled)
    back = neon_excel.batch_append("0分", [(col_letter(c), signed(-v)) for c, v in deltas.items()],
                                   date=past_md, src=src)
    out["back_out"] = {"date": past_md, "ok": bool(back.get("ok")), "row": back.get("row"),
                       "error": back.get("error")}
    if not back.get("ok"):
        out["recovery"] = (
            f"0n is marked but points not moved. Append "
            f"{[(m['col'], signed(-m['pts'])) for m in moves]} to 0分 {past_md} and "
            f"{[(m['col'], signed(m['pts'])) for m in moves]} to 0分 {today_md} "
            f"(src {src!r}) via neon.excel.batch_append" if variable else
            f"0n is marked but points not moved. Rerun: 0n-backfill.py "
            f"{key!r} {target.isoformat()} {value} --move-only")
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 2
    if a.no_credit:
        out["credit"] = {"date": today_md, "ok": True, "note": "--no-credit: points backed out, none credited"}
        try:
            out["dashboard"] = refresh_dashboard()
        except Exception as e:  # noqa: BLE001
            out["dashboard"] = f"ERROR: {e}"
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    fwd = neon_excel.batch_append("0分", [(col_letter(c), signed(v)) for c, v in deltas.items()],
                                  date=today_md, src=src)
    out["credit"] = {"date": today_md, "ok": bool(fwd.get("ok")), "row": fwd.get("row"),
                     "error": fwd.get("error")}
    if not fwd.get("ok"):
        out["recovery"] = (f"{past_md} backed out but today's credit failed. Append "
                           f"{[(m['col'], signed(m['pts'])) for m in moves]} to 0分 {today_md} "
                           f"(src {src!r}) via neon.excel.batch_append")
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 2

    # 4. save + dashboard
    try:
        out["dashboard"] = refresh_dashboard()
    except Exception as e:  # noqa: BLE001
        out["dashboard"] = f"ERROR: {e}"
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
