#!/usr/bin/env python3
"""neon_book_reads: janus's two Neon reads, answered without Excel.

2026-11-22, "running without using excel". fetch_points and
fetch_habits_today each sent one AppleScript to Excel on Ix and parsed its
text reply. These functions build the SAME reply from the Neon book
(lib/neon/book: the seeded workbook + every write the ledger journaled since,
computed by lib/neon/calc), so janus's parsing, its torn-read guards and its
tests stay exactly as they are and only the transport changes.

Each returns None when the book cannot answer (no seed on this host, the seed
is behind a workbook Excel is still saving, a journaled write whose content is
unknown, the day's row not found). Since 2026-12-12 the book is where writes
land and v12.2 is a lagging mirror, so janus no longer falls back to the
AppleScript: the read fails and the points chip shows ⚠ (excel_fallback_ok;
NEON_EXCEL_READ_FALLBACK=1 brings the fallback back while reverting the flip).

No prompt_toolkit, no Excel, no daemon. `raw_*` take a book so tests need no
ledger.
"""
from __future__ import annotations

import datetime as dt
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))

# The seed may trail the saved workbook by this much before the book is
# considered behind (the reseed job runs every 30 min; a hand edit typed into
# Excel is invisible to the ledger until then).
MAX_SEED_LAG_S = 2 * 3600
_cache: dict = {"key": None, "book": None, "at": 0.0}
# One book, several janus threads (points, habits, the tabs' ticker): a Book
# memoises and tracks its evaluation stack, so readers take turns.
_lock = threading.RLock()
RELOAD_S = 2.0


def ledger_key():
    """(seed mtime, neon.db mtime, -wal mtime): what live_book() reloads on,
    and what janus's ticker_ledger watches. None when the seed or ledger is
    not on this host. Stats only (-shm is ignored: reads touch it)."""
    try:
        from neon import book, ledger
        wal = Path(str(ledger.DB_PATH) + "-wal")
        return (book.SEED.stat().st_mtime, ledger.DB_PATH.stat().st_mtime,
                wal.stat().st_mtime if wal.exists() else 0)
    except (OSError, ImportError):
        return None


def loaded_key():
    """The ledger_key() the cached book was built from (None before a load)."""
    return _cache["key"]


def live_book():
    """The current book, or None (see the module docstring). Reloaded when
    the seed or the ledger changed, at most every RELOAD_S."""
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("NEON_TEST_DB_OK"):
        return None
    if os.environ.get("NEON_BOOK_READS", "1") in ("0", "off"):
        return None
    try:
        from neon import book, ledger
        now = time.monotonic()
        key = ledger_key()
        if key is None:
            return None
        if _cache["book"] is not None and (key == _cache["key"] or now - _cache["at"] < RELOAD_S):
            return _cache["book"]
        b = book.load()
        if b is None or b.unknown:
            return None
        try:
            lag = book.SRC.stat().st_mtime - b.meta["src_mtime"]
        except OSError:
            lag = 0                                # no workbook on disk: the book is the workbook
        if lag > MAX_SEED_LAG_S and not book.book_primary():
            # Behind a save only matters while Excel is primary: with the book
            # primary, the mirror's saves are newer than every checkpoint and
            # carry nothing the ledger lacks (2026-12-12).
            return None
        _cache.update(key=key, book=b, at=now)
        return b
    except Exception:
        return None


def excel_fallback_ok() -> bool:
    """Whether janus may ask Excel when the book does not answer. Off since
    2026-12-12 (book-primary writes; v12.2 lags and retires 12-19): a stale
    answer would look current. NEON_EXCEL_READ_FALLBACK=1 turns it back on."""
    return os.environ.get("NEON_EXCEL_READ_FALLBACK") == "1"


def _txt(v) -> str:
    """A cell value the way the AppleScript's `as text` handed it over:
    numbers parse with float(), blanks and errors are empty."""
    from neon import calc
    if v is None or isinstance(v, calc.Err):
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return repr(v)
    return str(v)


def _formula_txt(book, sheet, ci, row) -> str:
    c = book.content(sheet, ci, row)
    return "" if c is None else (c if isinstance(c, str) else _txt(c))


def raw_points(book, day: dt.date):
    """fetch_points' reply: D | G:O formulas | P:Y values | G:O values."""
    from neon import book as nb, calc
    row = nb.row_for_date(book, "0分", day)
    if row is None:
        return None
    ci = calc.col_index
    parts = [_txt(book.value("0分", ci("D"), row))]
    parts += [_formula_txt(book, "0分", c, row) for c in range(ci("G"), ci("O") + 1)]
    parts += [_txt(book.value("0分", c, row)) for c in range(ci("P"), ci("Y") + 1)]
    parts += [_txt(book.value("0分", c, row)) for c in range(ci("G"), ci("O") + 1)]
    return "|".join(parts)


def _two_rows(book, row: int) -> str:
    from neon import calc
    ci = calc.col_index
    return "|".join("".join(_txt(book.value("hcbi", c, r)) + "," for c in range(ci("E"), ci("Y") + 1))
                    for r in (row, row + 1))


def _label_row(book, test):
    from neon import calc
    for r in range(300, 451):
        if test(book.value("hcbi", calc.col_index("B"), r)):
            return r
    return None


def raw_habits(book, day: dt.date, ytd_cells, total_cell: str):
    """fetch_habits_today's reply:
    <hdr>\\t<val>| ... || <ytd>| ... || <dozen>[;<prev>][^<week days>][#<total>] ||kcal=<N>"""
    from neon import book as nb, calc
    ci = calc.col_index
    row = nb.row_for_date(book, "0n", day)
    if row is None:
        return None
    out = "".join(_txt(book.value("0n", c, 1)) + "\t" + _txt(book.value("0n", c, row)) + "|"
                  for c in range(ci("D"), ci("AS") + 1))
    out += "|"
    for cell in ytd_cells:
        col = cell.rstrip("0123456789")
        out += _txt(book.value("0n", ci(col), int(cell[len(col):]))) + "|"
    out += "|"
    qn = (day.month - 1) // 3 + 1
    q_row = _label_row(book, lambda v: v == f"Q{qn}")
    if q_row:
        out += _two_rows(book, q_row)
    if qn > 1:
        p_row = _label_row(book, lambda v: v == f"Q{qn - 1}")
        if p_row:
            out += ";" + _two_rows(book, p_row)
    k_row = nb.row_for_date(book, "hcbi", day)
    if k_row:
        # This hcb week's day rows, Thursday (clamped to the first day row) through
        # the day: "E..O,Y,Z,AA,W," each, "/" between (JM 2026-12-12, weekly
        # nutrition bar; replaced the "~" annual E384:P385 block). W, the
        # day's caffeine, rides last (2026-12-14) so an older reader, which
        # takes the first 14 fields, is unmoved.
        import habit_strip as hs
        start = max(hs.FIRST_DAY_ROW, k_row - (day - hs.week_start(day)).days)
        cols = list(range(ci("E"), ci("O") + 1)) + [ci("Y"), ci("Z"), ci("AA"), ci("W")]
        out += "^" + "/".join("".join(_txt(book.value("hcbi", c, r)) + "," for c in cols)
                              for r in range(start, k_row + 1))
    tcol = total_cell.rstrip("0123456789")
    out += "#" + _txt(book.value("hcbi", ci(tcol), int(total_cell[len(tcol):])))
    out += "||kcal=" + (_txt(book.value("hcbi", ci("U"), k_row)) if k_row else "")
    return out


def row(sheet: str, excel_row: int, cols):
    """({column letter: value}, "HH:MM:SS" of the newest write applied) for
    one row as the book computes it, for the Neon tabs; (None, None) when the
    book cannot answer. Blanks are "", errors their code (#REF!); the sheet's
    date column is left out (it never changes and the grid formats it)."""
    with _lock:
        b = live_book()
        if b is None:
            return None, None
        try:
            from neon import book as nb, calc
            skip = nb.DATE_COL.get(sheet)
            out = {}
            for c in cols:
                if c == skip:
                    continue
                v = b.value(sheet, calc.col_index(c), excel_row)
                out[c] = "" if v is None else v.code if isinstance(v, calc.Err) else v
            return out, (b.through or "")[11:19] or None
        except Exception:
            return None, None


def date_rows(sheet: str, days, cols):
    """{ISO date: {column letter: value}} for the rows of a date-keyed sheet
    (0分, 0n, hcbi) whose date is in `days`, as the book computes them; None
    when the book cannot answer. One pass over the date column. Blanks are
    None, errors their code. For readers that want a window of days rather
    than one row (the personal dashboard's points charts)."""
    with _lock:
        b = live_book()
        if b is None:
            return None
        try:
            from neon import book as nb, calc
            dcol, ext = nb.DATE_COL.get(sheet), b._extent.get(sheet)
            if dcol is None or ext is None:
                return None
            want = {int(calc.serial(d)): d for d in days}
            dci, out = calc.col_index(dcol), {}
            for r in range(1, ext[1] + 1):
                v = b.value(sheet, dci, r)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and int(v) in want:
                    vals = {}
                    for c in cols:
                        x = b.value(sheet, calc.col_index(c), r)
                        vals[c] = x.code if isinstance(x, calc.Err) else x
                    out[want[int(v)].isoformat()] = vals
            return out
        except Exception:
            return None


_reseed = {"at": 0.0}
RESEED_EVERY_S = 30 * 60


def reseed_due() -> bool:
    """Cheap gate for a ticker: no I/O."""
    return not _reseed["at"] or time.monotonic() - _reseed["at"] >= RESEED_EVERY_S


def maybe_reseed(run=None) -> bool:
    """Every RESEED_EVERY_S: run the backend shadow over the journal, and when
    the workbook file is newer than the seed, book_check.py check --reseed
    (compare the book with the save, log any hand edit, adopt the save).
    Subprocesses: the openpyxl loads are ~2 s and ~140 MB. True when one ran."""
    if os.environ.get("PYTEST_CURRENT_TEST") and run is None:
        return False
    now = time.monotonic()
    if _reseed["at"] and now - _reseed["at"] < RESEED_EVERY_S:
        return False
    try:
        from neon import book
        _reseed["at"] = now
        if not book.SEED.exists():
            return False
        import subprocess
        tools = Path.home() / "i446-monorepo/tools/neon-ledger"
        ran = False
        # The backend shadow judges every journaled write since its last run
        # against the book; it keeps its own state, so it runs whether or not
        # the workbook moved.
        if (Path.home() / ".local/share/neon/backend-shadow.pickle").exists():
            (run or subprocess.run)(["/usr/bin/python3", str(tools / "backend_shadow.py"), "run"],
                                    capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
            ran = True
        if book.stale():
            (run or subprocess.run)(["/usr/bin/python3", str(tools / "book_check.py"), "check", "--reseed"],
                                    capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
            ran = True
        return ran
    except Exception:
        return False


REMOTE_TIMEOUT_S = 8


def _ask_ix(args: list, run=None):
    """Off Ix there is no book (the seed and the ledger live on Ix): ask Ix's
    copy of this module over ssh. None on any failure, and under pytest."""
    if run is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    if os.environ.get("NEON_BOOK_READS", "1") in ("0", "off"):
        return None
    try:
        import subprocess
        import neon_tabs
        if run is None and neon_tabs.on_ix():
            return None                              # here the local book already said no
        r = (run or subprocess.run)(
            ["ssh", "-o", "ConnectTimeout=3", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
             os.environ.get("IX_HOST", "ix"), "/usr/bin/python3 ~/i446-monorepo/tools/tg/neon_book_reads.py " + " ".join(args)],
            capture_output=True, text=True, timeout=REMOTE_TIMEOUT_S, stdin=subprocess.DEVNULL)
        out = (r.stdout or "").strip("\n")
        if r.returncode != 0 or not out.startswith("OK\t"):
            return None
        return out[3:]
    except Exception:
        return None


# --- Strip snapshot (2026-12-08) ------------------------------------------
# Janus on Straylight has no book and cannot be nudged from Ix, so an /ate
# showed only on its 120 s ssh poll, if at all. Ix now publishes both replies
# into the Syncthing-shared files folder on every ledger write; off Ix,
# points()/habits() read that file first and ticker_ledger watches its mtime.
# Latency is Syncthing's (~10-15 s), not ssh's.
SNAPSHOT = Path.home() / "files" / "i447" / "neon-strip.json"
# Syncthing never syncs ".syncthing.*.tmp": a plain tmp name would be synced
# and deleted mid-flight on the other side.
_SNAPSHOT_TMP = SNAPSHOT.with_name(".syncthing.neon-strip.json.tmp")
# Mirrors janus.HABIT_YTD_CELLS / HCBI_HCB_TOTAL_CELL; a mismatch only means
# the reader falls back to ssh.
YTD_CELLS = ("AQ375", "AR375", "AS375")
TOTAL_CELL = "X388"
HEARTBEAT_S = 10 * 60
SNAPSHOT_MAX_AGE_S = 25 * 60   # > two heartbeats plus Syncthing delay
# Days before today the snapshot also carries (2026-12-26). It held today only,
# so each past-day view off Ix (day navigation, -1l / 0t backfill) cost two
# fresh ssh connections to Ix for the header while the timeline painted from
# the local Toggl cache: "the header loads multiple seconds after the content".
# A week of both replies is ~10 KB and 8 ms to build; older days still ask Ix.
SNAPSHOT_PAST_DAYS = 7


def _testing() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) and not os.environ.get("NEON_TEST_SNAPSHOT_OK")


def snapshot_key():
    """The snapshot's mtime (what janus's ticker_ledger watches off Ix), or
    None when there is none, under pytest, or on Ix itself (Ix watches the
    ledger directly)."""
    if _testing():
        return None
    try:
        import neon_tabs
        if neon_tabs.on_ix():
            return None
    except Exception:
        pass
    try:
        return SNAPSHOT.stat().st_mtime
    except OSError:
        return None


def _snapshot_reply(kind: str, day: dt.date, ytd_cells=None, total_cell=None, path=None):
    """(hit, reply). hit=False: no usable snapshot, ask Ix. hit=True with
    reply None: Ix published that its book cannot answer (a tombstone), so the
    caller must NOT fall back to ssh either; janus takes its Excel path."""
    if path is None and _testing():
        return False, None
    try:
        import json
        d = json.loads((path or SNAPSHOT).read_text())
        if time.time() - float(d["at"]) > SNAPSHOT_MAX_AGE_S:
            return False, None
        today = d.get("day") == day.isoformat()
        past = None if today else (d.get("days") or {}).get(day.isoformat())
        if not today and not isinstance(past, dict):
            return False, None
        if kind == "habits" and (list(ytd_cells) != list(d.get("ytd_cells") or [])
                                 or total_cell != d.get("total_cell")):
            return False, None
        if today:
            return True, d.get(kind)
        # A past day is only ever a hit with a reply: Ix leaves out what its
        # book could not read, and a miss lets ssh ask (tombstones are today's).
        return (True, past[kind]) if past.get(kind) is not None else (False, None)
    except Exception:
        return False, None


def snapshot_covers(day: dt.date, path=None) -> bool:
    """Whether a usable snapshot answers the header's points read for `day`
    off Ix: today, or one of the past days it carries. janus's ledger watcher
    re-reads a viewed past day on each publish only when this holds (the
    re-read is then a file read, not two ssh connections)."""
    return _snapshot_reply("points", day, path=path)[0]


def build_snapshot(day: dt.date, book=None) -> dict:
    """The snapshot body for `day`: both replies, or nulls (a tombstone) when
    the book cannot answer."""
    b = book if book is not None else live_book()
    pts = hab = None
    if b is not None:
        try:
            pts = raw_points(b, day)
            hab = raw_habits(b, day, YTD_CELLS, TOTAL_CELL)
        except Exception:
            pts = hab = None
    # Past days, each read on its own: one unreadable day (a row in last
    # year's sheet) is left out and must never null today's replies above.
    days = {}
    if b is not None and pts is not None:
        for back in range(1, SNAPSHOT_PAST_DAYS + 1):
            d = day - dt.timedelta(days=back)
            try:
                entry = {"points": raw_points(b, d), "habits": raw_habits(b, d, YTD_CELLS, TOTAL_CELL)}
            except Exception:
                continue
            if entry["points"] is not None or entry["habits"] is not None:
                days[d.isoformat()] = entry
    return {"day": day.isoformat(), "ytd_cells": list(YTD_CELLS), "total_cell": TOTAL_CELL,
            "points": pts, "habits": hab, "days": days}


def write_snapshot(body: dict, path=None) -> None:
    import json
    path = path or SNAPSHOT
    tmp = path.with_name(".syncthing." + path.name + ".tmp")
    tmp.write_text(json.dumps(dict(body, at=time.time()), ensure_ascii=False))
    os.replace(tmp, path)


def publish_loop(tick=0.5, today=None, sleep=time.sleep, iterations=None, ppid=os.getppid) -> None:
    """Ix daemon: publish whenever the ledger key settles on a new value, the
    day changes, or the heartbeat is due; skip writes whose content is
    unchanged otherwise (each write is a Syncthing version).

    Exits once its parent is gone. launchd runs it under `ssh localhost`; when
    that ssh was restarted the loop lived on as an orphan, and a loop started
    2026-12-08 kept overwriting the snapshot in its old shape for four days
    (2026-12-12: the bar off Ix stayed on the pre-week Daily Dozen)."""
    today = today or (lambda: dt.date.today())
    parent = ppid()
    last_body = None
    last_at = 0.0
    prev = shown = None
    n = 0
    while iterations is None or n < iterations:
        n += 1
        if ppid() != parent:
            print("neon-strip: parent gone, exiting", file=sys.stderr, flush=True)
            return
        key = ledger_key()
        stable, prev = key == prev, key
        due = time.monotonic() - last_at >= HEARTBEAT_S
        day = today()
        new_day = last_body is None or last_body["day"] != day.isoformat()
        if key is not None and stable and (key != shown or due or new_day):
            with _lock:
                body = build_snapshot(day)
            if body != last_body or due:
                try:
                    write_snapshot(body)
                    last_body, last_at = body, time.monotonic()
                except OSError as e:
                    print("neon-strip: write failed: %s" % e, file=sys.stderr, flush=True)
            # Shown only once the book reflects this key (RELOAD_S cache).
            if body["points"] is None or loaded_key() == key:
                shown = key
        sleep(tick)


def points(day: dt.date, run=None):
    with _lock:
        b = live_book()
        try:
            if b is not None:
                return raw_points(b, day)
        except Exception:
            return None
    hit, reply = _snapshot_reply("points", day)
    if hit:
        return reply
    return _ask_ix(["points", day.isoformat()], run)


def habits(day: dt.date, ytd_cells, total_cell: str, run=None):
    with _lock:
        b = live_book()
        try:
            if b is not None:
                return raw_habits(b, day, ytd_cells, total_cell)
        except Exception:
            return None
    hit, reply = _snapshot_reply("habits", day, ytd_cells, total_cell)
    if hit:
        return reply
    return _ask_ix(["habits", day.isoformat(), ",".join(ytd_cells), total_cell], run)


def main(argv) -> int:
    """points YYYY-MM-DD | habits YYYY-MM-DD AQ375,AR375 X388 → "OK\t<reply>"
    (the reply janus parses), or exit 1 when the book cannot answer."""
    os.environ.setdefault("NEON_TEST_DB_OK", "1")
    if argv and argv[0] == "publish-loop":
        publish_loop()
        return 0
    try:
        day = dt.date.fromisoformat(argv[1])
        b = live_book()
        out = None
        if b is not None:
            out = raw_points(b, day) if argv[0] == "points" else raw_habits(b, day, argv[2].split(","), argv[3])
    except Exception as e:
        print("error: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 1
    if out is None:
        return 1
    sys.stdout.write("OK\t" + out + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
