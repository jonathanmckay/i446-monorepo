#!/usr/bin/env python3
"""
excel-http — tiny localhost daemon on ix that fronts AppleScript writes to Neon.

Cuts the per-write cost from ~2-3s (ssh+osascript cold spawn each time) to
~200-400ms (skip SSH; one osascript spawn per request, but the interpreter
warms up after a few hits).

Endpoints (POST JSON bodies):

  POST /append   {sheet, col, date, value, src?, idem?}  # value like "+10" or "+'1n+'!S20"
  POST /write    {sheet, col, date|row, value, src?}  # set cell to value (literal or =formula)
  POST /read     {sheet, col, date|row}           # → {value, formula}
  POST /lookup   {sheet, date}                    # → {row}
  POST /batch    {sheet, date|row, appends:[{col,value,src?}], src?}  # N appends, one row lookup
  POST /ack      {sheet, col, date|row, note}     # bless the cell's CURRENT formula as the new ledger baseline
  POST /reconcile {sheet, date|row, cols:[...]}   # journal outside (Excel) edits as source 3p-app
  POST /observe  {sheet, ts, cells:[...]}          # manual edits from the Neon audit macro (no Excel call)
  GET  /health                                    # → {ok: true, version}

Sheet date-column resolution is hardcoded to match neon-cols.json:
  0分 → B,  0n → C,  1n+ → B,  hcbi → B

Bind to 127.0.0.1:9876 by default. Skills SSH to ix and curl localhost.

Audit ledger: every successful /append and /write is journaled as one JSONL
line in ~/vault/g245/neon-ledger/YYYY-MM.jsonl with the cell formula BEFORE
and AFTER the write, plus the caller-supplied `src` label. Entries chain: a
write whose observed before-formula doesn't match the ledger's last
after-formula for that cell means something wrote to the cell outside the
daemon (manual edit, stray osascript, sync clobber). The write still proceeds,
but the response carries "chain": "broken" plus "chain_expected" so callers
surface it immediately; scripts/neon-ledger-audit.py does the nightly replay.
Cells are keyed (sheet, col, date) — never raw row — so row insertions don't
poison history. /ack (with a mandatory note) blesses a deliberate manual edit.
"""

from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.19.0"
ADDR = ("127.0.0.1", 9876)
EXCEL_LOCK = threading.Lock()  # serialize actual Excel/osascript calls across threads
# Book primary: a write never touches Excel, so it must not wait behind one
# that does. The mirror, the save loop and a read forced to Excel take this
# lock instead, and EXCEL_LOCK then only orders book commits. 2026-12-14: Excel
# hung on AppleEvents, the mirror held EXCEL_LOCK through its 15 s timeouts and
# a book write (/out) was reported "queued, Excel is not answering".
EXCEL_SIDE_LOCK = threading.Lock()


def side_lock() -> threading.Lock:
    """The lock for background Excel work: its own under the book, EXCEL_LOCK
    while Excel is primary (there it must exclude the request path)."""
    return EXCEL_SIDE_LOCK if BOOK_PRIMARY else EXCEL_LOCK


TIMEOUT = 15  # osascript hard timeout
WORKBOOK = "Neon分v12.2.xlsx"
# Regression (2026-07-19, 07-20, 08-13, 08-14/15): every /write and /append
# kept returning 200 OK — cells really were updating in the open workbook —
# while Excel's AutoSave-to-OneDrive silently wedged for up to a full day.
# Nothing in this daemon ever called Save; it relied entirely on AutoSave, so
# a stalled AutoSave meant writes never reached disk/cloud until a human
# noticed the workbook's mtime hadn't moved. Force an explicit save on a
# timer so a wedge is bounded to SAVE_INTERVAL, not "however long until
# someone checks".
SAVE_INTERVAL = 120  # seconds

DATE_COL = {"0分": "B", "0n": "C", "1n+": "B", "hcbi": "B",
            # 2026-10-19 (step 2c): review sheets. 0s897!B holds real dates
            # spanning 2026-01-01..2027-01-11 (callers pass M/D/YY); the two
            # weekly sheets hold unique float week labels in col A ("10.3").
            "0s897": "B", "1分+1s": "A", "i9+m5x2": "A"}
# Sheets addressed by a week label rather than a date: journal row-anchored
# (chain_key r<row>) with the label kept as `week`, never as `date`.
LABEL_SHEETS = {"1n+", "1分+1s", "i9+m5x2"}

LEDGER_DIR = os.path.expanduser("~/vault/g245/neon-ledger")
LEDGER_LOCK = threading.Lock()
# Neon-off-Excel step 1 (2026-10-19): every journaled entry is ALSO recorded
# in the semantic SQLite ledger (lib/neon/ledger.py, ~/.local/share/neon).
# Guarded import: a broken ledger module must never take the daemon down,
# but the failure is loud (stderr + /health "ledger" field) so a silently
# disabled double-write can't go unnoticed.
_REPO_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "lib")
sys.path.insert(0, os.path.normpath(_REPO_LIB))
try:
    from neon import ledger as neon_ledger  # noqa: E402
    LEDGER_DB_STATE: dict = {"ok": True, "db": str(neon_ledger.DB_PATH), "errors": 0}
except Exception as _e:  # pragma: no cover - import environment
    neon_ledger = None
    LEDGER_DB_STATE = {"ok": False, "error": f"{type(_e).__name__}: {_e}", "errors": 0}
    sys.stderr.write(f"semantic ledger import failed: {_e}\n")
try:
    from neon import replay as neon_replay  # noqa: E402  — the shared replay model
except Exception as _e:  # pragma: no cover - import environment
    neon_replay = None
    sys.stderr.write(f"replay model import failed: {_e}\n")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intents as intents_store  # noqa: E402

# ── Reads from the book (Neon off Excel, 2026-11-25) ─────────────────────────
# NEON_READ_BACKEND=shadow: Excel answers every read as before, and each
# successful /read, /read_range and /lookup is also answered from the book
# (read_backend.py) and compared. Measurement only; unset = nothing changes.
# NEON_READ_BACKEND=book (1.16.0, 2026-11-29): those three are answered FROM
# the book. Excel still answers a request carrying {"source": "excel"} (the
# audit tools) and whatever the book cannot answer.
READ_BACKEND = (os.environ.get("NEON_READ_BACKEND") or "").strip().lower()
READ_SHADOW = None
READ_SERVED = None
if READ_BACKEND in ("shadow", "book"):
    try:
        import read_backend  # noqa: E402
        if READ_BACKEND == "shadow":
            READ_SHADOW = read_backend.Shadow()
        else:
            READ_SERVED = read_backend.Served()
    except Exception as _e:  # pragma: no cover - import environment
        sys.stderr.write(f"read backend {READ_BACKEND} unavailable: {_e}\n")

# ── Writes judged against the book (Neon off Excel, write backend, 2026-12-12) ─
# NEON_WRITE_BACKEND=shadow: Excel stays primary and every reply is unchanged.
# Each write request is also answered by the book (write_backend.py: the book
# loaded before the handler runs, the handler's journaled entries applied to
# it with bookops) and the four echoes + row compared. Unset = nothing changes.
WRITE_BACKEND = (os.environ.get("NEON_WRITE_BACKEND") or "").strip().lower()
WRITE_SHADOW = None
if WRITE_BACKEND == "shadow":
    try:
        import write_backend  # noqa: E402
        WRITE_SHADOW = write_backend.Shadow()
    except Exception as _e:  # pragma: no cover - import environment
        sys.stderr.write(f"write backend {WRITE_BACKEND} unavailable: {_e}\n")
elif WRITE_BACKEND and WRITE_BACKEND != "book":
    sys.stderr.write(f"NEON_WRITE_BACKEND={WRITE_BACKEND!r} unknown; Excel stays primary\n")
# NEON_WRITE_BACKEND=book (built 2026-12-12, OFF until the shadow is clean):
# the book is primary. A write request is applied to the book (lib/neon
# bookops on a freshly loaded book) and committed to the semantic SQLite
# ledger FIRST, in one transaction per request, which is the store book.load()
# replays; a failure there fails the whole request with nothing recorded.
# Only then the JSONL line and the chain/idem/applied indexes. Excel is not
# touched on the request path; NEON_EXCEL_MIRROR=1 copies each result into
# it afterwards, best effort.
BOOK_PRIMARY = WRITE_BACKEND == "book"
try:
    from neon import book as neon_book, bookops as neon_bookops  # noqa: E402
except Exception as _e:  # pragma: no cover - import environment
    neon_book = neon_bookops = None
    if BOOK_PRIMARY:
        # 1.19.0: fail closed. This used to fall back to Excel-primary with
        # one stderr line; with v12.2 retired that would send every write to
        # a dead workbook. launchd restarts the daemon; the log says why.
        sys.stderr.write(f"book backend unavailable ({_e}); refusing to start as Excel-primary\n")
        raise SystemExit(1)
EXCEL_MIRROR = os.environ.get("NEON_EXCEL_MIRROR") == "1"
# 1.19.0 (2026-12-19): v12.2 is retired. With the book primary for writes AND
# reads and no mirror, nothing on this daemon may touch Excel: no save loop,
# no Excel answer for a read the book declines, no {"source": "excel"} read.
# NEON_EXCEL_FALLBACK=1 puts the old behaviour back (Excel must then be open).
EXCEL_RETIRED = (BOOK_PRIMARY and READ_BACKEND == "book" and not EXCEL_MIRROR
                 and os.environ.get("NEON_EXCEL_FALLBACK") != "1")
OBSERVE_IGNORED = os.path.expanduser("~/.cache/neon-rules/observe-ignored.jsonl")
MIRROR_POS = os.environ.get("NEON_EXCEL_MIRROR_POS",
                            os.path.expanduser("~/.local/share/neon/excel-mirror.json"))
# Entries journal() writes on this thread while a write shadow is collecting
# them. Thread-local: /observe journals outside EXCEL_LOCK on other threads.
_CAPTURE = threading.local()

# ── Write queue (Neon off Excel step 4b, 2026-11-19) ─────────────────────────
# With NEON_WRITE_QUEUE=1 every write request is recorded durably BEFORE Excel
# is touched (intents.py), applied at once when Excel is healthy (callers see
# exactly today's response), and replayed in order by drain_locked() when it
# is not. Off by default: with the flag unset nothing below changes behaviour.
QUEUE_ENABLED = os.environ.get("NEON_WRITE_QUEUE") == "1"
INTENTS_PATH = os.environ.get("NEON_WRITE_INTENTS",
                              os.path.expanduser("~/.local/share/neon/write-intents.jsonl"))
INTENTS: "intents_store.Intents | None" = None
WRITE_PATHS = {"/append", "/write", "/batch", "/batch_write"}
# (intent id, item index) of every journaled entry that carries an intent: the
# one authoritative "this request already reached Excel" test.
APPLIED: set[tuple[str, int]] = set()
MAX_ATTEMPTS = 4        # dispatches before an intent is set aside (held) with an alert
STABLE_DELAY = 1.5      # seconds between the two reads that must agree before a replay decision
DRAIN_INTERVAL = 20     # seconds between idle drain passes
DRAIN_BUDGET = 25       # seconds one drain pass may hold EXCEL_LOCK
# While Excel is known not to be answering, a new write behind queued ones is
# answered "queued" at once instead of waiting on EXCEL_LOCK for another 15 s
# osascript timeout: did-fast sends three or four writes per completion and
# its 60 s watchdog must not expire on them (a killed did-fast is retried by
# dtd with new request ids). The idle drain keeps probing.
DOWN_GRACE = 45         # seconds a failed dispatch/probe counts as "Excel is down"
EXCEL_DOWN_AT = 0.0     # time.monotonic() of the last failure; 0 = answering
ALERT_SH = os.path.expanduser("~/bin/cron-alert.sh")
HERE = os.path.dirname(os.path.abspath(__file__))
# osascript failures that mean "Excel is not answering", as opposed to a bad
# request: the intent stays pending instead of being rejected.
_TRANSIENT = re.compile(r"-600\b|-609\b|-1712\b|-1728\b|not running|Connection is invalid|"
                        r"timed out|Can.t get workbook|echo_mismatch", re.I)

# (sheet, col, anchor) → last after_formula the ledger recorded for that cell.
CHAIN_INDEX: dict[tuple[str, str, str], str] = {}
# idem key → after-formula of the append that first carried it. A caller that
# can be killed after its write lands (did-fast's 60s watchdog) and is then
# retried by dtd sends the same key again; see idem_dup().
IDEM_INDEX: dict[str, str] = {}


# ── Ledger ────────────────────────────────────────────────────────────────────

def chain_key(sheet: str, col: str, date: str | None, row: int | None) -> tuple[str, str, str]:
    """Ledger identity of a cell. Date-addressed writes key on the date so a
    row insertion in the sheet doesn't remap history; row-addressed writes
    (1n+ week cells) fall back to the row number."""
    anchor = date if date else f"r{row}"
    return (sheet, col, str(anchor))


def entry_key(e: dict) -> tuple[str, str, str]:
    return chain_key(e.get("sheet", ""), e.get("col", ""), e.get("date"), e.get("row"))


def ledger_path(when: datetime.datetime | None = None) -> str:
    when = when or datetime.datetime.now()
    return os.path.join(LEDGER_DIR, when.strftime("%Y-%m") + ".jsonl")


def iter_ledger(path: str):
    """Yield parsed entries, tolerating a torn/partial trailing line."""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue
    except FileNotFoundError:
        return


def seed_chain_index() -> None:
    """Rebuild the in-memory chain index from the previous + current month
    files (previous month covers restarts right after rollover)."""
    now = datetime.datetime.now()
    prev = (now.replace(day=1) - datetime.timedelta(days=1))
    CHAIN_INDEX.clear()
    IDEM_INDEX.clear()
    APPLIED.clear()
    for p in (ledger_path(prev), ledger_path(now)):
        for e in iter_ledger(p):
            if e.get("intent"):
                APPLIED.add((e["intent"], int(e.get("item") or 0)))
            after = e.get("after")
            if after is not None:
                CHAIN_INDEX[entry_key(e)] = after
                if e.get("idem"):
                    IDEM_INDEX[e["idem"]] = after


def check_chain(key: tuple[str, str, str], before: str) -> tuple[str, str | None]:
    """→ (state, expected). state ∈ ok|broken|new. A miss rescans the current
    month file first: a fallback write (daemon was unreachable, client
    journaled directly) legitimately advances the chain behind our back."""
    expected = CHAIN_INDEX.get(key)
    if expected is None:
        return "new", None
    if before == expected:
        return "ok", None
    for e in iter_ledger(ledger_path()):
        if entry_key(e) == key and e.get("after") is not None:
            expected = e["after"]
    CHAIN_INDEX[key] = expected
    return ("ok", None) if before == expected else ("broken", expected)


def journal(entry: dict) -> None:
    """Append one ledger line and advance the chain index. Never raises."""
    try:
        with LEDGER_LOCK:
            os.makedirs(LEDGER_DIR, exist_ok=True)
            with open(ledger_path(), "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if entry.get("after") is not None:
            CHAIN_INDEX[entry_key(entry)] = entry["after"]
            if entry.get("idem"):
                IDEM_INDEX[entry["idem"]] = entry["after"]
        if entry.get("intent"):
            APPLIED.add((entry["intent"], int(entry.get("item") or 0)))
    except Exception as e:
        sys.stderr.write(f"ledger journal failed: {e}\n")
    cap = getattr(_CAPTURE, "entries", None)
    if cap is not None:
        cap.append(dict(entry))
    double_write(entry)


def double_write(entry: dict) -> None:
    """Mirror a journaled entry into the semantic SQLite ledger. Runs after
    the Excel write and the JSONL append have both landed, so it can only
    ever log — a DB hiccup must not turn an already-applied write into a
    500 (the caller would retry and double-credit)."""
    if neon_ledger is None:
        return
    try:
        neon_ledger.record(entry)
    except Exception as e:
        LEDGER_DB_STATE["errors"] = LEDGER_DB_STATE.get("errors", 0) + 1
        LEDGER_DB_STATE["last_error"] = f"{type(e).__name__}: {e}"
        sys.stderr.write(f"semantic ledger write failed: {e}\n")


QUIET_LOCK = "/tmp/neon-osa-quiet.lock"  # shared with scripts/neon-osa-quiet.sh
_EVENTS = 'tell application "Microsoft Excel" to set enable events to {}'


def _is_write(script: str) -> bool:
    return "set value" in script or "set formula" in script


@contextlib.contextmanager
def quiet_excel():
    """Excel events off for a pipeline write, so the Neon audit macro (VBA
    SheetChange) only logs edits made in Excel itself. Holds the same lock as
    scripts/neon-osa-quiet.sh so no other writer can re-enable events
    mid-write, and re-enables from Python even if osascript is killed."""
    with open(QUIET_LOCK, "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            subprocess.run(["osascript", "-e", _EVENTS.format("false")],
                           capture_output=True, timeout=TIMEOUT)
            yield
        finally:
            subprocess.run(["osascript", "-e", _EVENTS.format("true")],
                           capture_output=True, timeout=TIMEOUT)
            fcntl.flock(lk, fcntl.LOCK_UN)


def osascript(script: str) -> tuple[int, str, str]:
    ctx = quiet_excel() if _is_write(script) else contextlib.nullcontext()
    with ctx:
        r = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=TIMEOUT,
        )
    # Only the trailing newline comes off. A full strip() ate the leading
    # "\t\t" that /write and /batch_write echo for a blank cell (old formula
    # and old value both ""), shifting every field left: the ledger recorded
    # before=<new value>, after="", and did-fast's verify saw "" for the value
    # it had just written. Every first mark of the day failed and only the
    # retry passed (2026-10-21, every 0n habit column that morning).
    return r.returncode, r.stdout.rstrip("\r\n"), r.stderr.strip()


# Neon audit macro liveness, reported on /health. last_ping comes from the
# watchdog's `run VB macro "NeonAuditPing"` round trip.
MACRO_STATE: dict[str, str | None] = {"last_ping": None, "last_observe": None}
MACRO_INSTALLED = os.path.expanduser("~/.config/neon-audit/installed")


def ping_macro() -> None:
    """Re-arm the audit macro (a VBA reset leaves it dead) and have it ping
    back through /observe, proving the whole Excel → AppleScriptTask → curl
    path works. Gated on MACRO_INSTALLED: calling a macro Excel doesn't have
    can raise a modal error dialog, which would wedge every write."""
    if not os.path.exists(MACRO_INSTALLED):
        return
    subprocess.run(["osascript", "-e",
                    'tell application "Microsoft Excel" to run VB macro "NeonAuditPing"'],
                   capture_output=True, timeout=TIMEOUT)


def ensure_events_on() -> None:
    """Watchdog: a writer killed mid-write (or a crash) can leave Excel events
    off for the whole app, silently disabling the audit macro. Re-enable under
    the writer lock so it can't fire in the middle of someone's quiet write."""
    try:
        with open(QUIET_LOCK, "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            try:
                subprocess.run(["osascript", "-e", _EVENTS.format("true")],
                               capture_output=True, timeout=TIMEOUT)
            finally:
                fcntl.flock(lk, fcntl.LOCK_UN)
    except Exception as e:
        sys.stderr.write(f"ensure_events_on: {e}\n")


def save_workbook() -> tuple[int, str, str]:
    script = f'''
tell application "Microsoft Excel"
    save workbook "{WORKBOOK}"
end tell
'''
    return osascript(script)


def recalc_guard() -> str:
    """Catch Excel's dependency recalculation stalling (2026-10-22): from ~14:17
    to 19:47 every write landed in its own cell (0分!R climbed 454 → 661) but
    nothing downstream recalculated, so Σ (D) sat at 1099 while P:Y summed to
    1382, Janus showed no points after 申, and the 18:00 block lock recorded 酉
    as an empty block. `calculate` did nothing; `calculate full` fixed it.
    D is =SUM(P:Y) by definition, so today's D disagreeing with the live sum
    is a cheap, exact stall signal. Returns 'ok', 'skip', or 'STALE d s'."""
    now = datetime.datetime.now()
    row = lookup_row_cached("0分", f"{now.month}/{now.day}")
    if not row:
        return "skip"
    script = f'''
tell application "Microsoft Excel"
    set ws to sheet "0分" of workbook "{WORKBOOK}"
    if (formula of cell "D{row}" of ws) is not "=SUM(P{row}:Y{row})" then return "skip"
    set d to value of cell "D{row}" of ws
    set vals to value of range "P{row}:Y{row}" of ws
    set row1 to item 1 of vals
    set s to 0
    -- indexed, not `repeat with v in`: that yields references and `v as real` fails
    repeat with i from 1 to count of row1
        try
            set s to s + ((item i of row1) as real)
        end try
    end repeat
    if (d - s) > 0.5 or (s - d) > 0.5 then
        calculate full
        return "STALE " & (d as string) & " " & (s as string)
    end if
    return "ok"
end tell
'''
    rc, out, err = osascript(script)
    return out.strip() if rc == 0 else f"error {err.strip()[:120]}"


def save_loop() -> None:
    """Background watchdog, started as a daemon thread from main(). Forces an
    explicit save every SAVE_INTERVAL seconds instead of trusting AutoSave."""
    while True:
        time.sleep(SAVE_INTERVAL)
        # Nothing may escape this body (bug 2026-10-22): one save that ran past
        # osascript's 15 s timeout raised TimeoutExpired, killed this thread,
        # and with it every later save. Excel on Ix kept taking writes but its
        # co-authoring upload stopped at 13:26, so the web copy went stale while
        # the daemon looked healthy. A failed pass just waits for the next one.
        try:
            with side_lock():
                rc, _, err = save_workbook()
                ensure_events_on()
                try:
                    ping_macro()
                except Exception as e:
                    sys.stderr.write(f"ping_macro: {e}\n")
                try:
                    g = recalc_guard()
                    if g.startswith("STALE"):
                        sys.stderr.write(f"recalc_guard: Σ stale, ran calculate full ({g})\n")
                except Exception as e:
                    sys.stderr.write(f"recalc_guard: {e!r}\n")
            if rc != 0:
                sys.stderr.write(f"save_loop: save failed: {err}\n")
        except Exception as e:
            sys.stderr.write(f"save_loop: pass failed, retrying next interval: {e!r}\n")


_DATE_FORMS = (
    re.compile(r"^(\d{1,2})/(\d{1,2})$"),                       # M/D
    re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})$"),         # M/D/YY, M/D/YYYY
    re.compile(r"^(\d{4})-(\d{2})-(\d{2})$"),                   # YYYY-MM-DD
)


def date_target(date_str) -> tuple[str, int | None]:
    """("M/D", year|None) for a date-shaped target; anything else (a week
    label like "10.3") comes back unchanged with year None. A year makes a
    real-date cell match only in that year (0s897!B spans two Januaries)."""
    s = str(date_str).strip()
    m = _DATE_FORMS[0].match(s)
    if m:
        return f"{int(m.group(1))}/{int(m.group(2))}", None
    m = _DATE_FORMS[1].match(s)
    if m:
        y = int(m.group(3))
        return f"{int(m.group(1))}/{int(m.group(2))}", (2000 + y if y < 100 else y)
    m = _DATE_FORMS[2].match(s)
    if m:
        return f"{int(m.group(2))}/{int(m.group(3))}", int(m.group(1))
    return s, None


def _date_match_as(md: str, year: int | None, text_target: str) -> str:
    """AppleScript predicate body: `cv` already bound; sets `hit` to true/false."""
    year_test = f" and ((year of cv) as integer) = {year}" if year else ""
    return (f'if ((class of cv) as text) is "date" then\n'
            f'            set md to (((month of cv) as integer) as text) & "/" & ((day of cv) as text)\n'
            f'            set hit to (md = "{safe_str(md)}"{year_test})\n'
            f'        else\n'
            f'            set hit to ((cv as text) = "{safe_str(text_target)}")\n'
            f'        end if')


class ExcelError(Exception):
    """Excel didn't answer a row lookup; do_POST maps it to `excel_error`."""


def lookup_row(sheet: str, date_str: str) -> int | None:
    """Find the row in `sheet` whose date column matches `date_str` (M/D,
    M/D/YY, YYYY-MM-DD, or a week label).

    The date column may hold EITHER an `M/D` text string (0分, hcbi, 1n+) OR a
    real Excel date value (0n col C), which AppleScript's `string value` renders
    as a long locale string like "Tuesday, June 30, 2026 …" — a plain `=`
    against "6/30" misses it. So compare a real date by its month/day and fall
    back to a text compare otherwise; empty cells are skipped."""
    dc = DATE_COL.get(sheet)
    if not dc:
        return None
    md, year = date_target(date_str)
    # Bulk-fetch the whole date column in ONE Apple Event, then match locally
    # in the AppleScript interpreter (no further IPC to Excel per row).
    # The old version did `value of cell` in a `repeat ... to 800` loop — up
    # to 799 separate Apple Event round trips, one per row. At row 225 (a
    # typical mid-year date row) that alone cost ~4.2s and dominated janus
    # mobile's ~30s page-load report (confirmed 2026-08-15). Bulk-range read
    # + local scan resolves the same row in ~0.18s.
    script = f'''
tell application "Microsoft Excel"
    set theSheet to sheet "{sheet}" of workbook "{WORKBOOK}"
    set colVals to value of range ("{dc}2:{dc}800") of theSheet
    repeat with i from 1 to count of colVals
        set cv to item 1 of item i of colVals
        if cv is not missing value then
        {_date_match_as(md, year, str(date_str).strip())}
            if hit then return (i + 1)
        end if
    end repeat
    return 0
end tell
'''
    rc, out, err = osascript(script)
    # An osascript failure (Excel busy mid-save, wedged, workbook closed) is
    # NOT "date not found": returning None here made /1s897 report a row that
    # existed as missing (2026-11-04, 0s897 10/28 during a stalled save).
    if rc != 0:
        raise ExcelError(err.strip() or f"osascript rc={rc}")
    try:
        n = int(out)
    except ValueError:
        raise ExcelError(f"unparseable lookup output: {out!r}")
    return n if n > 0 else None


# (sheet, date_str) -> row. Every /append and /write re-ran lookup_row's full
# ~800-row bulk-range scan (~0.18s) even for the SAME date as the previous
# call in the same burst (e.g. /ate's four writes, /-1g's build-order +
# Todoist + cache-refresh flow, janus's new +N posthoc command) — the exact
# repeat-call pattern this daemon's callers actually produce. Safe without
# its own lock: do_POST already holds EXCEL_LOCK around the whole handler
# call, so only one request's body ever executes at a time.
_ROW_CACHE: dict[tuple[str, str], int] = {}


def _row_still_matches(sheet: str, row: int, date_str: str) -> bool:
    """Single-cell re-check that `row`'s date cell still reads as `date_str`
    — cheap (one cell, not an 800-row range) insurance against a cached row
    going stale if a row got inserted/deleted in the sheet between calls.
    Mirrors lookup_row's own real-date-vs-text comparison."""
    dc = DATE_COL.get(sheet)
    if not dc:
        return False
    md, year = date_target(date_str)
    script = f'''
tell application "Microsoft Excel"
    set theSheet to sheet "{sheet}" of workbook "{WORKBOOK}"
    set cv to value of cell ("{dc}" & {row}) of theSheet
    if cv is missing value then return "0"
        {_date_match_as(md, year, str(date_str).strip())}
    if hit then return "1"
    return "0"
end tell
'''
    rc, out, _ = osascript(script)
    return rc == 0 and out.strip() == "1"


def lookup_row_cached(sheet: str, date_str: str) -> int | None:
    """lookup_row, but skipping the full range-scan on a cache hit — one
    cheap single-cell verify instead. Populates/evicts _ROW_CACHE."""
    key = (sheet, date_str)
    cached = _ROW_CACHE.get(key)
    if cached is not None:
        if _row_still_matches(sheet, cached, date_str):
            return cached
        del _ROW_CACHE[key]
    row = lookup_row(sheet, date_str)
    if row is not None:
        _ROW_CACHE[key] = row
    return row


def safe_str(s: str) -> str:
    """Escape backslashes and double quotes for embedding inside an AS string literal."""
    return str(s).replace("\\", "\\\\").replace('"', '\\"')


def as_literal(s) -> str:
    """Prose-safe AppleScript string literal body: CRLF/CR normalised to LF,
    each line escaped, lines joined with `" & linefeed & "` (Excel for Mac
    cells use LF; raw newlines inside a literal also work, this is just
    explicit). Used for review-sheet text (0s897, 1分+1s, i9+m5x2)."""
    text = str(s).replace("\r\n", "\n").replace("\r", "")
    return '" & linefeed & "'.join(safe_str(line) for line in text.split("\n"))


def cell_addr(req: dict) -> tuple[str, int] | None:
    """Resolve the (col, row) target from the request body."""
    sheet = req.get("sheet")
    col = req.get("col")
    if not sheet or not col:
        return None
    if "row" in req and req["row"]:
        return col, int(req["row"])
    if "date" in req and req["date"]:
        r = lookup_row_cached(sheet, req["date"])
        if r is None:
            return None
        return col, r
    return None


def _journal_and_respond(kind: str, req: dict, row: int,
                         before: str, value: str, formula: str,
                         before_value: str | None = None) -> dict:
    """Common post-write path: chain-check the observed before-formula,
    journal the entry, and build the response."""
    entry, resp = _build_entry(kind, req, row, before, value, formula, before_value)
    journal(entry)
    return resp


def _build_entry(kind: str, req: dict, row: int,
                 before: str, value: str, formula: str,
                 before_value: str | None = None) -> tuple[dict, dict]:
    """The ledger entry and the reply for one landed cell write, journaled
    by the caller: _journal_and_respond at once (Excel), or book_commit for a
    whole request in one ledger transaction (book backend)."""
    sheet, col = req["sheet"], req["col"]
    date = req.get("date")
    key = chain_key(sheet, col, date, row)
    state, expected = check_chain(key, before)
    if state != "ok":
        # The cell may have last been written under its other key (ritual
        # -1n writes are row-addressed, did-fast date-addressed): judge it
        # against the newest entry across both keys.
        last = latest_entry(sheet, col, date, row)
        if last is not None:
            if last.get("after") == before:
                state, expected = "ok", None
            else:
                state, expected = "broken", last.get("after")
    entry = {
        "ts": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        # One clock across stores (2026-12-06, data-architecture item 5):
        # `ts` stays host-local naive for every existing reader; ts_utc is
        # the unambiguous one, matching source-log and survives /travel/DST.
        "ts_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "kind": kind, "sheet": sheet, "col": col, "row": row, "date": date,
        "value": str(req.get("value", "")), "before": before, "after": formula,
        "after_value": value, "src": req.get("src"), "chain": state,
    }
    if before_value is not None:
        # With the previous entry's after_value, a broken chain's
        # before_value - expected value is the outside (Excel) edit in points.
        entry["before_value"] = before_value
    # source/via + host/ssh_from/tty/claude/task (2026-12-06): JM Dash's
    # source dimension (lib/jmsource.write_context). Facts the dashboard
    # derives the surface from, and the Todoist task the write belongs to.
    for k in ("source", "via", "idem", "week", "mode") + _CTX_KEYS:
        if req.get(k) not in (None, ""):
            entry[k] = req[k]
    if req.get("_intent"):
        # Write queue: which request this entry applied (APPLIED), when it was
        # asked for if the drain applied it later, and whether it was recorded
        # after the fact because the original attempt had landed unjournaled.
        entry["intent"], entry["item"] = req["_intent"], int(req.get("_item") or 0)
        for k, v in (("requested_ts", req.get("_requested_ts")), ("recovered", req.get("_recovered"))):
            if v:
                entry[k] = v
        if state == "broken" and (req.get("_reapply") or req.get("_recovered")):
            # A set re-applied after a timed-out attempt finds its own value
            # already in the cell: that is the queue's doing, not an outside edit.
            state = entry["chain"] = "ok"
            entry["recovered"] = True
    if state == "broken":
        entry["chain_expected"] = expected
    if req.get("_backend"):
        entry["backend"] = req["_backend"]
    resp = {"ok": True, "row": row, "col": col, "value": value,
            "formula": formula, "chain": state}
    if state == "broken":
        resp["chain_expected"] = expected
        resp["chain_hint"] = "cell was modified outside the daemon since its last ledger entry; if deliberate, POST /ack with a note"
    return entry, resp


def do_batch(req: dict) -> dict:
    """N appends to one sheet/date in one HTTP round-trip:
    {sheet, date|row, appends: [{col, value, src?}], src?}. The row is
    resolved once; each append is journaled and chain-checked individually.
    Exists so did-fast's batch completion writes stay one network call."""
    sheet = req.get("sheet")
    appends = req.get("appends")
    if not sheet or not isinstance(appends, list) or not appends:
        return {"ok": False, "error": "missing_sheet_or_appends"}
    if req.get("row"):
        row = int(req["row"])
    else:
        row = lookup_row_cached(sheet, req.get("date", ""))
        if row is None:
            return {"ok": False, "error": "date_not_found_or_missing_target"}
    results = []
    for n, item in enumerate(appends):
        sub = {"sheet": sheet, "col": item.get("col"), "row": row,
               "date": req.get("date"), "value": item.get("value"),
               "idem": item.get("idem"),
               "src": item.get("src") or req.get("src"),
               "source": req.get("source"), "via": req.get("via"),
               **_ctx(req, item),
               "_intent": req.get("_intent"), "_item": n,
               "_requested_ts": req.get("_requested_ts"), "_reapply": req.get("_reapply")}
        if not sub["col"]:
            results.append({"ok": False, "error": "missing_col"})
            continue
        results.append(do_append(sub))
    ok = all(r.get("ok") for r in results)
    broken = [r["col"] for r in results if r.get("chain") == "broken"]
    out = {"ok": ok, "row": row, "results": results}
    if broken:
        out["chain_broken_cols"] = broken
    return out


def _as_setter(value) -> str:
    """AppleScript RHS + setter for a /batch_write value: JSON numbers land as
    numbers (0n habit marks: 1, minutes, HHMM), "=..." as formulas, anything
    else as a quoted string."""
    if isinstance(value, bool):
        return f'set value of theCell to {str(value).lower()}'
    if isinstance(value, (int, float)):
        return f'set value of theCell to {value}'
    sval = str(value)
    if sval.startswith("="):
        return f'set formula of theCell to "{safe_str(sval)}"'
    return f'set value of theCell to "{as_literal(sval)}"'


def _as_text_setter(value) -> str:
    """mode "text": always a value, never a formula (prose may start with
    "=" or "-"); never routed through the append branch."""
    return f'set value of theCell to "{as_literal(value)}"'


def do_batch_write(req: dict) -> dict:
    """N value/formula writes to one sheet/date in ONE osascript call:
    {sheet, date|row, writes: [{col, value, mode?: "set"|"add"|"append", src?}], src?}.
    `mode: "add"` adds to a numeric cell (0n cumulative habits: 问学, xk20…),
    first write on a blank/0 cell behaves like "set"; `mode: "append"` is
    /append's formula concatenation ("+45" → `=old+45`, journaled as kind
    append) for 1n+ minutes and hcbi. Each cell is journaled
    (and double-written to the semantic ledger) individually, with its
    pre-image, and echoed back so the caller can verify what landed.
    Exists so did-fast's habit completions (previously a raw ix-osa
    AppleScript, unjournaled: Neon-off-Excel step 2, 2026-10-19) stay one
    round-trip while gaining the ledger."""
    sheet = req.get("sheet")
    writes = req.get("writes")
    if not sheet or not isinstance(writes, list) or not writes:
        return {"ok": False, "error": "missing_sheet_or_writes"}
    if req.get("row"):
        row = int(req["row"])
    else:
        row = lookup_row_cached(sheet, req.get("date", ""))
        if row is None:
            return {"ok": False, "error": "date_not_found_or_missing_target"}
    items = []
    for w in writes:
        col = w.get("col")
        if not col or not re.fullmatch(r"[A-Za-z]{1,3}", str(col)):
            return {"ok": False, "error": f"bad_col:{col!r}"}
        items.append((str(col).upper(), w.get("value", ""), (w.get("mode") or "set"), w))
    index = list(range(len(items)))
    if req.get("_intent"):
        # A replayed batch skips the cells its first attempt already journaled.
        index = [k for k in index if (req["_intent"], k) not in APPLIED]
        if not index:
            return {"ok": True, "row": row, "results": [], "skipped": "applied"}
        items = [items[k] for k in index]
    blocks = []
    for col, value, mode, _ in items:
        setter = _as_setter(value)
        if mode == "add" and isinstance(value, (int, float)) and not isinstance(value, bool):
            setter = (f'if oldValue = "" or oldValue = "0" then\n'
                      f'        set value of theCell to {value}\n'
                      f'    else\n'
                      f'        set value of theCell to (oldValue as number) + {value}\n'
                      f'    end if')
        elif mode == "text":
            setter = _as_text_setter(value)
        elif mode == "append":
            # Formula append with /append's exact normalization (shared
            # fragment): 1n+ cumulative/variable minutes, hcbi "+N".
            empty_set, nonempty_set = _append_setters(str(value))
            setter = (f'if oldFormula = "" or oldFormula = "0" then\n'
                      f'        {empty_set}\n'
                      f'    else\n'
                      f'        {nonempty_set}\n'
                      f'    end if')
        blocks.append(f'''
    set theCell to cell ("{col}{row}") of theSheet
    set oldFormula to formula of theCell
    set oldValue to (value of theCell) as string
    {setter}
    set out to out & oldFormula & (character id 9) & oldValue & (character id 9) & ((value of theCell) as string) & (character id 9) & (formula of theCell) & (character id 30)''')
    script = f'''
tell application "Microsoft Excel"
    set theSheet to sheet "{sheet}" of workbook "{WORKBOOK}"
    set out to ""{"".join(blocks)}
    return out
end tell
'''
    rc, out, err = osascript(script)
    if rc != 0:
        return {"ok": False, "error": err}
    cells = [c for c in out.split("\x1e") if c != ""]
    if len(cells) != len(items):
        return {"ok": False, "error": f"echo_mismatch:{len(cells)}/{len(items)}", "raw": out[:200]}
    results = []
    for k, ((col, value, mode, w), cell) in zip(index, zip(items, cells)):
        before, before_value, new_value, formula = (cell.split("\t", 3) + ["", "", ""])[:4]
        sub = {"sheet": sheet, "col": col, "row": row, "date": req.get("date"),
               "value": value, "src": w.get("src") or req.get("src"),
               "source": req.get("source"), "via": req.get("via"),
               **_ctx(req, w),
               "_intent": req.get("_intent"), "_item": k,
               "_requested_ts": req.get("_requested_ts"), "_reapply": req.get("_reapply")}
        if mode in ("add", "text"):
            # Journal the write mode (2026-11-19, Neon off Excel 4b): a mode
            # "add" request for N lands as old + N, so without the mode the
            # journal cannot be replayed (tools/neon-ledger/replay_check.py
            # "needs_mode"). "set" and "append" are already told apart by kind.
            sub["mode"] = mode
        if sheet in LABEL_SHEETS:
            # The "date" that resolved the row is a week label ("10.3"), not
            # an M/D: journal row-anchored like every existing 1n+ entry
            # (chain_key r<row>) and keep the label as `week`.
            sub["date"], sub["week"] = None, req.get("date")
        r = _journal_and_respond("append" if mode == "append" else "write",
                                 sub, row, before, new_value, formula, before_value)
        r["before"] = before
        r["before_value"] = before_value
        r["mode"] = mode
        results.append(r)
    resp = {"ok": all(r.get("ok") for r in results), "row": row, "results": results}
    broken = [r["col"] for r in results if r.get("chain") == "broken"]
    if broken:
        resp["chain_broken_cols"] = broken
    return resp


def do_ack(req: dict) -> dict:
    """Bless the cell's current formula as the new chain baseline. `note` is
    mandatory — an ack without a reason is how real corruption gets laundered."""
    note = (req.get("note") or "").strip()
    if not note:
        return {"ok": False, "error": "ack_requires_note"}
    addr = cell_addr(req)
    if not addr:
        return {"ok": False, "error": "date_not_found_or_missing_target"}
    col, row = addr
    sheet = req["sheet"]
    script = f'''
tell application "Microsoft Excel"
    set theCell to cell ("{col}{row}") of sheet "{sheet}" of workbook "{WORKBOOK}"
    return ((value of theCell) as string) & (character id 9) & (formula of theCell)
end tell
'''
    rc, out, err = osascript(script)
    if rc != 0:
        return {"ok": False, "error": err}
    value, formula = (out.split("\t", 1) + [""])[:2]
    key = chain_key(sheet, col, req.get("date"), row)
    entry = {
        "ts": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "kind": "ack", "sheet": sheet, "col": col, "row": row,
        "date": req.get("date"), "value": None,
        "before": CHAIN_INDEX.get(key), "after": formula,
        "after_value": value, "src": req.get("src"), "note": note,
    }
    journal(entry)
    return {"ok": True, "row": row, "col": col, "value": value,
            "formula": formula, "superseded": entry["before"]}


def idem_dup(idem: str | None, formula: str, value: str) -> bool:
    """True when an append carrying `idem` already landed and is still in the
    cell, i.e. this request is a replay, not a new credit.

    Regression 2026-10-12: a dtd ⌥↵ on "validate no yt [25]" ran did-fast
    while Excel was slow; the +25 landed at 56s, the 60s watchdog then killed
    did-fast (exit 124), and dtd's retry queue re-drove the "failed"
    completion twice: +25 three times in 0分!U. "Still in the cell" = the
    current formula extends the formula that append produced, without the
    negation undo-fast appends when it can't strip the tail. So ctrl-z
    (strip or negate) followed by a re-complete credits again."""
    prev = IDEM_INDEX.get(idem) if idem else None
    if prev is None or not formula.startswith(prev):
        return False
    neg = "-" + value.lstrip("+")
    return neg not in formula[len(prev):]


def _read_cell(sheet: str, col: str, row: int) -> tuple[str, str] | None:
    """(value, formula) of one cell, or None if Excel didn't answer."""
    rc, out, _ = osascript(f'''
tell application "Microsoft Excel"
    set theCell to cell ("{col}{row}") of sheet "{sheet}" of workbook "{WORKBOOK}"
    return ((value of theCell) as string) & (character id 9) & (formula of theCell)
end tell
''')
    if rc != 0:
        return None
    value, formula = (out.split("\t", 1) + [""])[:2]
    return value, formula


def _append_setters(val: str) -> tuple[str, str]:
    """(empty_set, nonempty_set) AppleScript for appending `val` to theCell
    whose current formula is `oldFormula`. ONE implementation for /append and
    /batch_write mode "append" so the 2026-07-14 bare-number normalization
    can never drift between them."""
    val_esc = safe_str(val)
    # "-" is a formula term like "+" (e.g. the 0t sleep dock appends "-7.5");
    # without it a negative append takes the string branch and produces
    # non-computing text on bare-number cells (same class as the 2026-07-14
    # "+2" regression below).
    is_numeric = val.lstrip().startswith(("+", "=", "-"))
    if is_numeric:
        empty_set = f'set formula of theCell to "={val_esc.lstrip("+")}"'
        # The existing cell may hold a bare number with no leading "="
        # (e.g. a plain value-set "2", not a formula). Concatenating "+2"
        # onto that directly produces the TEXT "2+2" instead of a formula,
        # so it silently stops summing (observed live 2026-07-14 on hcbi
        # Daily Dozen count cells). Normalize to a formula before appending.
        nonempty_set = (
            f'if oldFormula does not start with "=" then\n'
            f'        set formula of theCell to "=" & oldFormula & "{val_esc}"\n'
            f'    else\n'
            f'        set formula of theCell to oldFormula & "{val_esc}"\n'
            f'    end if'
        )
    else:
        clean_esc = safe_str(val.lstrip(", "))
        empty_set = f'set value of theCell to "{clean_esc}"'
        nonempty_set = f'set formula of theCell to oldFormula & "{val_esc}"'
    return empty_set, nonempty_set


def _already_applied(req: dict) -> bool:
    return bool(req.get("_intent")) and (req["_intent"], int(req.get("_item") or 0)) in APPLIED


def do_append(req: dict) -> dict:
    if _already_applied(req):
        return {"ok": True, "col": req.get("col"), "skipped": "applied"}
    addr = cell_addr(req)
    if not addr:
        return {"ok": False, "error": "date_not_found_or_missing_target"}
    col, row = addr
    sheet = req["sheet"]
    idem = req.get("idem")
    if idem and idem in IDEM_INDEX:
        cur = _read_cell(sheet, col, row)
        if cur and idem_dup(idem, cur[1], str(req.get("value", ""))):
            sys.stderr.write(f"idem dup skipped: {idem}\n")
            return {"ok": True, "row": row, "col": col, "value": cur[0],
                    "formula": cur[1], "chain": "ok", "dup": True}
    val = str(req.get("value", ""))
    empty_set, nonempty_set = _append_setters(val)
    script = f'''
tell application "Microsoft Excel"
    set theSheet to sheet "{sheet}" of workbook "{WORKBOOK}"
    set theCell to cell ("{col}{row}") of theSheet
    set oldFormula to formula of theCell
    set oldValue to (value of theCell) as string
    if oldFormula = "" or oldFormula = "0" then
        {empty_set}
    else
        {nonempty_set}
    end if
    return oldFormula & (character id 9) & oldValue & (character id 9) & ((value of theCell) as string) & (character id 9) & (formula of theCell)
end tell
'''
    rc, out, err = osascript(script)
    if rc != 0:
        return {"ok": False, "error": err}
    before, before_value, value, formula = (out.split("\t", 3) + ["", "", ""])[:4]
    return _journal_and_respond("append", req, row, before, value, formula, before_value)


def do_write(req: dict) -> dict:
    if _already_applied(req):
        return {"ok": True, "col": req.get("col"), "skipped": "applied"}
    addr = cell_addr(req)
    if not addr:
        return {"ok": False, "error": "date_not_found_or_missing_target"}
    col, row = addr
    sheet = req["sheet"]
    val = str(req.get("value", ""))
    val_esc = safe_str(val)
    is_formula = val.startswith("=")
    setter = "formula" if is_formula else "value"
    script = f'''
tell application "Microsoft Excel"
    set theCell to cell ("{col}{row}") of sheet "{sheet}" of workbook "{WORKBOOK}"
    set oldFormula to formula of theCell
    set oldValue to (value of theCell) as string
    set {setter} of theCell to "{val_esc}"
    return oldFormula & (character id 9) & oldValue & (character id 9) & ((value of theCell) as string) & (character id 9) & (formula of theCell)
end tell
'''
    rc, out, err = osascript(script)
    if rc != 0:
        return {"ok": False, "error": err}
    before, before_value, value, formula = (out.split("\t", 3) + ["", "", ""])[:4]
    return _journal_and_respond("write", req, row, before, value, formula, before_value)


def latest_entry(sheet: str, col: str, date: str | None, row: int) -> dict | None:
    """Newest ledger entry (prev + current month) for this cell under either
    its date key or its row key, or None if the ledger has never seen it."""
    keys = {chain_key(sheet, col, None, row)}
    if date:
        keys.add(chain_key(sheet, col, date, row))
    now = datetime.datetime.now()
    prev = now.replace(day=1) - datetime.timedelta(days=1)
    found = None
    for p in (ledger_path(prev), ledger_path(now)):
        for e in iter_ledger(p):
            if entry_key(e) in keys and e.get("after") is not None:
                found = e  # file order is time order
    return found


def do_reconcile(req: dict) -> dict:
    """Journal outside edits the pipeline never wrote over: {sheet, date, cols}.

    Reads each cell once. A cell whose formula differs from the ledger's last
    after-formula gets a `reconcile` entry attributed to source 3p-app / via
    excel. A cell the ledger has never seen gets a sourceless `baseline` entry
    instead (its origin is unknown: row-template formulas look the same as
    edits), so run it early each morning too, before the day's edits. That records the
    Excel edit with before_value/after_value so JM Dash can count its points,
    and advances the chain so the next pipeline write isn't flagged broken for
    an edit that's already accounted for. Run nightly (scripts/neon-reconcile.sh)."""
    cols = req.get("cols") or []
    sheet = req.get("sheet")
    if not sheet or not cols:
        return {"ok": False, "error": "missing_sheet_or_cols"}
    addr = cell_addr({"sheet": sheet, "col": cols[0], "date": req.get("date"), "row": req.get("row")})
    if not addr:
        return {"ok": False, "error": "date_not_found_or_missing_target"}
    row = addr[1]
    reads = "\n".join(
        f'    set c to cell ("{safe_str(c)}{row}") of theSheet\n'
        f'    set out to out & ((value of c) as string) & (character id 9) & (formula of c) & (character id 30)'
        for c in cols)
    script = f'''
tell application "Microsoft Excel"
    set theSheet to sheet "{sheet}" of workbook "{WORKBOOK}"
    set out to ""
{reads}
    return out
end tell
'''
    rc, out, err = osascript(script)
    if rc != 0:
        return {"ok": False, "error": err}
    cells = out.split("\x1e")
    changes = []
    for col, cell in zip(cols, cells):
        value, formula = (cell.split("\t", 1) + [""])[:2]
        # A cell is chained under its date key (date-addressed writes) or its
        # row key (row-addressed writes, e.g. ritual -1n); compare against the
        # newest of the two and journal under that same addressing so the
        # next write on either path chains cleanly.
        last = latest_entry(sheet, col, req.get("date"), row)
        if last is not None and last.get("after") == formula:
            # Same formula. With "snapshot": true, still journal a VALUE change
            # (kind snapshot): a formula cell like ='0n'!BK292 moves whenever a
            # habit is marked, and nothing else ever records that value (the
            # rule-engine parallel run needs it, 2026-10-19). Never kind
            # reconcile: JM Dash scores reconcile deltas as Excel-edit points.
            if not req.get("snapshot") or (last.get("after_value") or "") == (value or ""):
                continue
            journal({
                "ts": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                "kind": "snapshot", "sheet": sheet, "col": col, "row": row,
                "date": last.get("date") or req.get("date"), "value": None,
                "before": formula, "before_value": last.get("after_value"),
                "after": formula, "after_value": value, "src": req.get("src") or "snapshot",
            })
            changes.append({"col": col, "kind": "snapshot",
                            "before_value": last.get("after_value"), "after_value": value})
            continue
        entry = {
            "ts": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "sheet": sheet, "col": col, "row": row,
            "date": last.get("date") if last is not None else req.get("date"),
            "value": None,
            "before": last.get("after") if last is not None else None,
            "before_value": last.get("after_value") if last is not None else None,
            "after": formula, "after_value": value,
        }
        if last is None:
            # Unknown history (row template formulas, pre-ledger values):
            # record a sourceless starting point, never an Excel edit.
            entry.update(kind="baseline", src=req.get("src") or "baseline")
        else:
            entry.update(kind="reconcile", src=req.get("src") or "reconcile",
                         source="3p-app", via="excel")
        journal(entry)
        changes.append({"col": col, "kind": entry["kind"],
                        "before_value": entry["before_value"], "after_value": value})
    return {"ok": True, "row": row, "changes": changes}


def do_observe(req: dict) -> dict:
    """Manual Excel edits reported by the Neon audit macro (VBA SheetChange →
    AppleScriptTask → curl): {sheet, ts, structural?, cells: [{row, col,
    date, formula, value, before_formula?, before_value?}]}.

    Never touches Excel (the macro's Excel is waiting on nothing, but keep it
    that way) and runs outside EXCEL_LOCK. Pipeline writes run with events
    off, so everything arriving here was done in Excel: source 3p-app, via
    excel. An observe that arrives after a newer ledger entry for the same
    cell (a pipeline write raced it) is journaled with `observed_after`
    instead of `after`, so it can't roll the chain back."""
    if req.get("ping"):
        MACRO_STATE["last_ping"] = datetime.datetime.now().isoformat(timespec="seconds")
        return {"ok": True, "ping": True}
    sheet = req.get("sheet")
    if not sheet:
        return {"ok": False, "error": "missing_sheet"}
    now = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    client_ts = req.get("ts") or now
    MACRO_STATE["last_observe"] = now
    if BOOK_PRIMARY:
        # v12.2 is a mirror that may lag: a cell typed there carries the
        # mirror's stale content plus the edit, and replayed into the book it
        # would overwrite newer writes. Not journaled; kept for JM to re-enter
        # with `set` in janus or through the v14 backport, and alerted.
        try:
            os.makedirs(os.path.dirname(OBSERVE_IGNORED), exist_ok=True)
            with open(OBSERVE_IGNORED, "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": now, "client_ts": client_ts, **req}, ensure_ascii=False) + "\n")
        except OSError:
            pass
        alert("observe_ignored", f"{sheet}: {len(req.get('cells') or [])} cell(s) typed into v12.2 while the book "
                                 f"is primary; not journaled (see {OBSERVE_IGNORED})")
        return {"ok": True, "ignored": "book_primary", "journaled": 0}
    if req.get("structural"):
        _ROW_CACHE.clear()  # inserted/deleted rows shift every row lookup
        journal({"ts": now, "client_ts": client_ts, "kind": "structural",
                 "sheet": sheet, "rows": req.get("rows"), "after": None,
                 "source": "3p-app", "via": "excel"})
        return {"ok": True, "structural": True}
    cells = req.get("cells") or []
    latest = latest_entries(sheet, cells)
    n = 0
    for c in cells:
        col, row = c.get("col"), c.get("row")
        if not col or not row:
            continue
        formula = c.get("formula", "")
        last = latest.get((col, int(row)))
        before = c.get("before_formula", last.get("after") if last else None)
        if before == formula:
            continue  # re-entered the same thing; nothing changed
        entry = {
            "ts": now, "client_ts": client_ts, "kind": "excel-edit",
            "sheet": sheet, "col": col, "row": int(row),
            "date": (last.get("date") if last else None) or c.get("date"),
            "value": None, "before": before,
            "before_value": c.get("before_value", last.get("after_value") if last else None),
            "after_value": c.get("value"),
            "src": "excel", "source": "3p-app", "via": "excel",
        }
        if last is not None and (last.get("ts") or "") > client_ts:
            entry["after"], entry["observed_after"] = None, formula
        else:
            entry["after"] = formula
        journal(entry)
        n += 1
    return {"ok": True, "journaled": n, "truncated": bool(req.get("truncated"))}


def latest_entries(sheet: str, cells: list) -> dict:
    """{(col, row): newest ledger entry} for many cells in one ledger pass,
    matching each cell under its row key or (if the macro sent one) date key."""
    want = {}
    for c in cells:
        if c.get("col") and c.get("row"):
            r = int(c["row"])
            want[chain_key(sheet, c["col"], None, r)] = (c["col"], r)
            if c.get("date"):
                want[chain_key(sheet, c["col"], c["date"], r)] = (c["col"], r)
    now = datetime.datetime.now()
    prev = now.replace(day=1) - datetime.timedelta(days=1)
    found = {}
    for p in (ledger_path(prev), ledger_path(now)):
        for e in iter_ledger(p):
            cell = want.get(entry_key(e))
            if cell and e.get("after") is not None:
                found[cell] = e
    return found


def do_read(req: dict) -> dict:
    addr = cell_addr(req)
    if not addr:
        return {"ok": False, "error": "date_not_found_or_missing_target"}
    col, row = addr
    sheet = req["sheet"]
    script = f'''
tell application "Microsoft Excel"
    set theCell to cell ("{col}{row}") of sheet "{sheet}" of workbook "{WORKBOOK}"
    return ((value of theCell) as string) & (character id 31) & (formula of theCell)
end tell
'''
    rc, out, err = osascript(script)
    if rc != 0:
        return {"ok": False, "error": err}
    # US (0x1f) separator (2026-10-19): a "|" inside prose used to truncate
    # the value and leak the rest into `formula`.
    value, formula = (out.split("\x1f", 1) + [""])[:2]
    return {"ok": True, "row": row, "col": col, "value": value, "formula": formula}


_RANGE_RE = re.compile(r"^([A-Z]{1,3})([0-9]{1,5}):([A-Z]{1,3})([0-9]{1,5})$")
MAX_RANGE_CELLS = 20000


def _col_num(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def do_read_range(req: dict) -> dict:
    """Values of a rectangular range in ONE Apple Event (2026-10-30, the 1hcb
    report: ~100 cells as single /read calls cost a round trip each). Rows
    come back as lists of strings; an empty cell is "" and AppleScript renders
    reals in its own text form (1.2345E+4), so callers parse numbers."""
    sheet, rng = req.get("sheet"), str(req.get("range") or "").upper()
    m = _RANGE_RE.match(rng)
    if not sheet or not m:
        return {"ok": False, "error": "missing_sheet_or_bad_range"}
    c1, r1, c2, r2 = m.group(1), int(m.group(2)), m.group(3), int(m.group(4))
    if r2 < r1 or _col_num(c2) < _col_num(c1):
        return {"ok": False, "error": "bad_range"}
    if (r2 - r1 + 1) * (_col_num(c2) - _col_num(c1) + 1) > MAX_RANGE_CELLS:
        return {"ok": False, "error": "range_too_large"}
    # Unit (0x1f) between cells, record (0x1e) between rows, as in do_read.
    script = f'''
tell application "Microsoft Excel"
    set v to value of range ("{rng}") of sheet "{safe_str(sheet)}" of workbook "{WORKBOOK}"
end tell
if class of v is not list then set v to {{{{v}}}}
set out to {{}}
set AppleScript's text item delimiters to (character id 31)
repeat with r in v
    set end of out to ((contents of r) as text)
end repeat
set AppleScript's text item delimiters to (character id 30)
return out as text
'''
    rc, out, err = osascript(script)
    if rc != 0:
        return {"ok": False, "error": err}
    rows = [[("" if c == "missing value" else c) for c in ln.split("\x1f")]
            for ln in out.split("\x1e")]
    return {"ok": True, "range": rng, "row": r1, "rows": rows}


def do_lookup(req: dict) -> dict:
    sheet = req.get("sheet")
    date_str = req.get("date")
    if not sheet or not date_str:
        return {"ok": False, "error": "missing_sheet_or_date"}
    r = lookup_row_cached(sheet, date_str)
    return {"ok": True, "row": r} if r else {"ok": False, "error": "date_not_found"}


# ── Write queue: intent first, Excel when it answers ─────────────────────────

def alert(reason: str, detail: str) -> None:
    """One line in the alert sink (vault/z_ibx/alerts.jsonl). Never raises."""
    try:
        subprocess.Popen([ALERT_SH, "excel_http_queue", reason, detail],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"queue alert failed: {e}\n")


def lost_write(intent: dict, why: str) -> None:
    """A write the caller was told is queued (its task is closed, its points
    are promised) ended held or rejected: nothing else will notice, so put a
    card in front of JM as well as the alert line. Never raises."""
    detail = (f"{intent['path']} intent {intent['id']} (asked {intent.get('ts')}): {why}; "
              f"body {json.dumps(intent['body'], ensure_ascii=False)[:300]}")
    alert("lost_write", detail)
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return                      # a test must never file a real card (2026-11-20: three did)
    try:
        subprocess.Popen([sys.executable, os.path.join(HERE, "queue_card.py"), detail],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"queue card failed: {e}\n")


def _queued(intent: dict, error: str, **extra) -> dict:
    """Body for "recorded, not in Excel yet". ok stays False and the HTTP
    status stays today's 504/503 on purpose: callers that predate the queue
    read ok:true-without-an-echo as "fall back to raw AppleScript" (did-fast),
    which would apply the write twice once the drain replays it."""
    return {"ok": False, "error": error, "queued": True, "intent": intent["id"], **extra}


def _errors(result: dict) -> list[str]:
    out = [str(result.get("error") or "")]
    out += [str(r.get("error") or "") for r in result.get("results") or [] if isinstance(r, dict)]
    return [e for e in out if e]


def _attempt(intent: dict, replay: bool = False) -> tuple[int, dict]:
    """Dispatch one intent to its handler. Caller holds EXCEL_LOCK.
    → (HTTP status, body). 200/400 mean the intent reached a terminal state;
    503/504 mean it is still pending."""
    iid = intent["id"]
    attempts = INTENTS.attempting(iid)                    # durable, before Excel is touched
    body = dict(intent["body"])
    body["_intent"] = iid
    if replay:
        body["_requested_ts"] = intent["ts"]
    if attempts > 1:
        body["_reapply"] = True
    global EXCEL_DOWN_AT
    try:
        result = _run_write(intent["path"], body)
    except subprocess.TimeoutExpired:
        EXCEL_DOWN_AT = time.monotonic()
        return 504, _queued(intent, "osascript_timeout")
    except ExcelError as e:
        EXCEL_DOWN_AT = time.monotonic()
        return 503, _queued(intent, "excel_error", detail=str(e))
    except LedgerDown as e:
        # Book backend: nothing was recorded, so a replay is safe. Pending.
        EXCEL_DOWN_AT = time.monotonic()
        return 503, _queued(intent, "ledger_error", detail=str(e))
    except Exception as e:  # noqa: BLE001 — a handler bug must not replay forever
        result = {"ok": False, "error": f"{type(e).__name__}: {e}", "intent": iid}
        INTENTS.finish(iid, "rejected", f"{type(e).__name__}: {e}", result)
        return 500, result
    if result.get("ok"):
        EXCEL_DOWN_AT = 0.0
        INTENTS.finish(iid, "done", result=result)
        return 200, result
    errs = _errors(result)
    if any(_TRANSIENT.search(e) for e in errs):
        return 503, {**result, "queued": True, "intent": iid}
    # A bad request (unknown column, date not in the sheet, …): final. Items of
    # a batch that did land are journaled and stay applied.
    INTENTS.finish(iid, "rejected", "; ".join(errs)[:300], result)
    return 400, result


# ── Book backend (NEON_WRITE_BACKEND=book, built 2026-12-12, off) ─────────────

class LedgerDown(Exception):
    """The semantic ledger refused a book-primary write: nothing was recorded."""


def book_commit(entries: list[dict]) -> None:
    """Record a whole request's entries: SQLite first, one transaction, and
    raise on any failure so the request fails with nothing recorded (the
    JSONL line, CHAIN/IDEM/APPLIED and the book all depend on this order: a
    JSONL-first write whose DB insert failed would make a retry look like a
    duplicate while the book never saw it). Then the JSONL lines through
    journal(), whose own double_write is a no-op on the same line hash."""
    if not entries:
        return
    if neon_ledger is None:
        raise LedgerDown("semantic ledger unavailable")
    try:
        conn = neon_ledger.connect()
    except Exception as e:  # noqa: BLE001
        raise LedgerDown(f"{type(e).__name__}: {e}") from e
    try:
        for e in entries:
            neon_ledger.record(e, conn)
        conn.commit()
    except Exception as e:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        LEDGER_DB_STATE["errors"] = LEDGER_DB_STATE.get("errors", 0) + 1
        LEDGER_DB_STATE["last_error"] = f"{type(e).__name__}: {e}"
        raise LedgerDown(f"{type(e).__name__}: {e}") from e
    finally:
        conn.close()
    for e in entries:
        # Recorded: from here a replay of this intent must be a no-op even if
        # the JSONL line below fails (journal() swallows that).
        if e.get("intent"):
            APPLIED.add((e["intent"], int(e.get("item") or 0)))
        journal(e)


def seed_applied_from_ledger(days: int = 62) -> int:
    """Book backend: APPLIED from the store of record too (events.intent),
    so a crash between the SQLite commit and the JSONL line cannot make the
    queue replay a write twice. → intents added."""
    if neon_ledger is None:
        return 0
    since = (datetime.datetime.now() - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    conn = neon_ledger.connect()
    try:
        rows = conn.execute("SELECT intent, item FROM events WHERE intent IS NOT NULL AND ts > ?",
                            (since,)).fetchall()
    finally:
        conn.close()
    n = len(APPLIED)
    APPLIED.update((i, int(k or 0)) for i, k in rows)
    return len(APPLIED) - n


class _Overlay:
    """Within one book request, CHAIN_INDEX and IDEM_INDEX as if the items
    before had been journaled (Excel mode journals per item), restored if the
    commit fails so a failed request leaves no trace."""

    def __init__(self):
        self.saved: list = []

    def note(self, entry: dict) -> None:
        k = entry_key(entry)
        self.saved.append((CHAIN_INDEX, k, CHAIN_INDEX.get(k)))
        CHAIN_INDEX[k] = entry["after"]
        if entry.get("idem"):
            self.saved.append((IDEM_INDEX, entry["idem"], IDEM_INDEX.get(entry["idem"])))
            IDEM_INDEX[entry["idem"]] = entry["after"]

    def undo(self) -> None:
        for d, k, v in reversed(self.saved):
            if v is None:
                d.pop(k, None)
            else:
                d[k] = v


def _book_commit_overlay(entries: list, ov: "_Overlay") -> None:
    try:
        book_commit(entries)
    except BaseException:
        ov.undo()
        raise


def _book_load():
    b = neon_book.load()
    if b is None:
        raise LedgerDown("no book seed")
    return b


def _book_row(b, req: dict) -> int | None:
    if req.get("row"):
        return int(req["row"])
    if req.get("date") and req.get("sheet"):
        return neon_bookops.find_row(b, req["sheet"], req["date"])
    return None


def _book_cell(b, req: dict, row: int, kind: str, value, mode: str | None = None):
    """Apply one cell write to the book → (entry, reply). Mirrors the
    AppleScript handlers' echo: before formula, before value, after value,
    after formula, in Excel's text forms (bookops)."""
    sheet, col = req["sheet"], str(req["col"]).upper()
    if sheet not in b._extent:
        raise ValueError(f"unknown sheet {sheet!r}")
    before, before_value, new_value, formula = neon_bookops.apply(
        b, sheet, col, row, kind, value, None if mode in (None, "set", "append") else mode)
    return _build_entry(kind, {**req, "col": col, "_backend": "book"}, row, before, new_value, formula,
                        before_value)


def _book_append_items(b, req: dict, row: int, sub: dict):
    """One append, with /append's idem rule read from the book. → (entry|None, reply)."""
    idem = sub.get("idem")
    if idem and idem in IDEM_INDEX:
        v, f = neon_bookops.read(b, sub["sheet"], str(sub["col"]).upper(), row)
        if idem_dup(idem, f, str(sub.get("value", ""))):
            return None, {"ok": True, "row": row, "col": sub["col"], "value": v, "formula": f,
                          "chain": "ok", "dup": True}
    return _book_cell(b, sub, row, "append", str(sub.get("value", "")))


def book_append(req: dict) -> dict:
    if _already_applied(req):
        return {"ok": True, "col": req.get("col"), "skipped": "applied"}
    b = _book_load()
    row = _book_row(b, req)
    if not row or not req.get("col"):
        return {"ok": False, "error": "date_not_found_or_missing_target"}
    entry, resp = _book_append_items(b, req, row, req)
    book_commit([entry] if entry else [])
    return resp


def book_write(req: dict) -> dict:
    if _already_applied(req):
        return {"ok": True, "col": req.get("col"), "skipped": "applied"}
    b = _book_load()
    row = _book_row(b, req)
    if not row or not req.get("col"):
        return {"ok": False, "error": "date_not_found_or_missing_target"}
    entry, resp = _book_cell(b, req, row, "write", str(req.get("value", "")))
    book_commit([entry])
    return resp


def book_batch(req: dict) -> dict:
    sheet, appends = req.get("sheet"), req.get("appends")
    if not sheet or not isinstance(appends, list) or not appends:
        return {"ok": False, "error": "missing_sheet_or_appends"}
    b = _book_load()
    row = _book_row(b, req)
    if row is None:
        return {"ok": False, "error": "date_not_found_or_missing_target"}
    entries, results, ov = [], [], _Overlay()
    for n, item in enumerate(appends):
        sub = {"sheet": sheet, "col": item.get("col"), "row": row, "date": req.get("date"),
               "value": item.get("value"), "idem": item.get("idem"), "src": item.get("src") or req.get("src"),
               "source": req.get("source"), "via": req.get("via"), **_ctx(req, item),
               "_intent": req.get("_intent"), "_item": n, "_requested_ts": req.get("_requested_ts")}
        if not sub["col"]:
            results.append({"ok": False, "error": "missing_col"})
            continue
        if _already_applied(sub):
            results.append({"ok": True, "col": sub["col"], "skipped": "applied"})
            continue
        entry, r = _book_append_items(b, sub, row, sub)
        if entry:
            entries.append(entry)
            ov.note(entry)
        results.append(r)
    _book_commit_overlay(entries, ov)
    out = {"ok": all(r.get("ok") for r in results), "row": row, "results": results}
    broken = [r["col"] for r in results if r.get("chain") == "broken"]
    if broken:
        out["chain_broken_cols"] = broken
    return out


def book_batch_write(req: dict) -> dict:
    sheet, writes = req.get("sheet"), req.get("writes")
    if not sheet or not isinstance(writes, list) or not writes:
        return {"ok": False, "error": "missing_sheet_or_writes"}
    for w in writes:
        if not w.get("col") or not re.fullmatch(r"[A-Za-z]{1,3}", str(w.get("col"))):
            return {"ok": False, "error": f"bad_col:{w.get('col')!r}"}
    b = _book_load()
    row = _book_row(b, req)
    if row is None:
        return {"ok": False, "error": "date_not_found_or_missing_target"}
    entries, results, ov = [], [], _Overlay()
    for k, w in enumerate(writes):
        if req.get("_intent") and (req["_intent"], k) in APPLIED:
            continue
        col, value, mode = str(w["col"]).upper(), w.get("value", ""), (w.get("mode") or "set")
        sub = {"sheet": sheet, "col": col, "row": row, "date": req.get("date"), "value": value,
               "src": w.get("src") or req.get("src"), "source": req.get("source"), "via": req.get("via"),
               **_ctx(req, w), "_intent": req.get("_intent"), "_item": k,
               "_requested_ts": req.get("_requested_ts")}
        if mode in ("add", "text"):
            sub["mode"] = mode
        if sheet in LABEL_SHEETS:
            sub["date"], sub["week"] = None, req.get("date")
        if mode == "set" and not isinstance(value, (bool, int, float)):
            value = "" if value is None else str(value)
        try:
            entry, r = _book_cell(b, sub, row, "append" if mode == "append" else "write",
                                  str(value) if mode == "append" else value, mode)
        except ValueError as e:                 # mode add on a text cell: the script errors there too
            ov.undo()
            return {"ok": False, "error": f"{col}: {e}"}
        ov.note(entry)
        bv = entry.get("before_value")
        r.update(before=entry["before"], before_value=bv, mode=mode)
        entries.append(entry)
        results.append(r)
    if not results:
        return {"ok": True, "row": row, "results": [], "skipped": "applied"}
    _book_commit_overlay(entries, ov)
    resp = {"ok": all(r.get("ok") for r in results), "row": row, "results": results}
    broken = [r["col"] for r in results if r.get("chain") == "broken"]
    if broken:
        resp["chain_broken_cols"] = broken
    return resp


def book_ack(req: dict) -> dict:
    """/ack with the book primary: bless what the BOOK holds."""
    note = (req.get("note") or "").strip()
    if not note:
        return {"ok": False, "error": "ack_requires_note"}
    b = _book_load()
    row = _book_row(b, req)
    col = str(req.get("col") or "").upper()
    if not row or not col or req.get("sheet") not in b._extent:
        return {"ok": False, "error": "date_not_found_or_missing_target"}
    value, formula = neon_bookops.read(b, req["sheet"], col, row)
    key = chain_key(req["sheet"], col, req.get("date"), row)
    entry = {"ts": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "kind": "ack",
             "sheet": req["sheet"], "col": col, "row": row, "date": req.get("date"), "value": None,
             "before": CHAIN_INDEX.get(key), "after": formula, "after_value": value,
             "src": req.get("src"), "note": note, "backend": "book"}
    book_commit([entry])
    return {"ok": True, "row": row, "col": col, "value": value, "formula": formula,
            "superseded": entry["before"]}


def book_reconcile(req: dict) -> dict:
    """/reconcile with the book primary: {sheet, date|row, cols, snapshot?},
    answered from the BOOK, never from Excel (a mirror that may lag; its lag
    would be journaled as edits that win).

    What is left of the job is the observations the rule engine and the
    readers live on (2026-12-12: with /reconcile simply off, no day after the
    flip would have had a baseline, so ledger.has_baseline stayed false: no
    G:O freeze, no ledger value for dtd / janus / the watch, nothing judged
    by the shadow apply):
      - a cell the ledger has never seen → `baseline` (the day's opening state)
      - same formula, value moved, "snapshot": true → `snapshot`
      - the book's content differs from the chain → NOT journaled. Nothing
        writes the book but this daemon, so it is not an outside edit: either
        a structural reseed moved the columns under the chain or a JSONL line
        was lost after its SQLite commit. Listed under `mismatch`, alerted;
        /ack blesses what the book holds.
    One ledger transaction per request (book_commit)."""
    cols = [str(c).upper() for c in (req.get("cols") or [])]
    sheet = req.get("sheet")
    if not sheet or not cols:
        return {"ok": False, "error": "missing_sheet_or_cols"}
    b = _book_load()
    row = _book_row(b, req)
    if not row or sheet not in b._extent:
        return {"ok": False, "error": "date_not_found_or_missing_target"}
    lasts = latest_entries(sheet, [{"col": c, "row": row, "date": req.get("date")} for c in cols])
    ts = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    entries, changes, mismatch = [], [], []
    for col in cols:
        value, formula = neon_bookops.read(b, sheet, col, row)
        last = lasts.get((col, row))
        if last is None:
            entries.append({"ts": ts, "kind": "baseline", "sheet": sheet, "col": col, "row": row,
                            "date": req.get("date"), "value": None, "before": None, "before_value": None,
                            "after": formula, "after_value": value,
                            "src": req.get("src") or "baseline", "backend": "book"})
            changes.append({"col": col, "kind": "baseline", "before_value": None, "after_value": value})
        elif last.get("after") != formula:
            mismatch.append({"col": col, "ledger": last.get("after"), "book": formula})
        elif req.get("snapshot") and (last.get("after_value") or "") != (value or ""):
            entries.append({"ts": ts, "kind": "snapshot", "sheet": sheet, "col": col, "row": row,
                            "date": last.get("date") or req.get("date"), "value": None,
                            "before": formula, "before_value": last.get("after_value"),
                            "after": formula, "after_value": value,
                            "src": req.get("src") or "snapshot", "backend": "book"})
            changes.append({"col": col, "kind": "snapshot",
                            "before_value": last.get("after_value"), "after_value": value})
    book_commit(entries)
    resp = {"ok": True, "row": row, "changes": changes}
    if mismatch:
        resp["mismatch"] = mismatch
        alert("reconcile_mismatch",
              f"{sheet} r{row} {','.join(m['col'] for m in mismatch)}: the book differs from the "
              "ledger chain (structural reseed or a lost journal line); /ack to bless the book")
    return resp


BOOK_ROUTES = {"/append": book_append, "/write": book_write, "/batch": book_batch,
               "/batch_write": book_batch_write, "/ack": book_ack, "/reconcile": book_reconcile}


# ── Excel mirror (NEON_EXCEL_MIRROR=1, book backend only) ─────────────────────
MIRROR_STATE: dict = {"enabled": False}
MIRROR_INTERVAL = 10    # seconds between passes
MIRROR_BATCH = 200      # cells per pass


def _mirror_pos_load() -> dict | None:
    try:
        with open(MIRROR_POS) as f:
            d = json.load(f)
        return d if isinstance(d, dict) and d.get("file") else None
    except (OSError, ValueError):
        return None


def _mirror_pos_save(pos: dict) -> None:
    os.makedirs(os.path.dirname(MIRROR_POS), exist_ok=True)
    part = MIRROR_POS + ".part"
    with open(part, "w") as f:
        json.dump(pos, f)
    os.replace(part, MIRROR_POS)


def _mirror_pending(pos: dict, limit: int = MIRROR_BATCH) -> tuple[list, dict]:
    """[(entry, pos after it)] for the book writes journaled since `pos`,
    this month's file and the next ones, oldest first."""
    out, cur = [], dict(pos)
    names = sorted(n for n in os.listdir(LEDGER_DIR) if re.fullmatch(r"\d{4}-\d{2}\.jsonl", n)) \
        if os.path.isdir(LEDGER_DIR) else []
    for name in names:
        if name < cur["file"]:
            continue
        if name != cur["file"]:
            cur = {"file": name, "offset": 0}
        with open(os.path.join(LEDGER_DIR, name), "rb") as f:
            f.seek(cur["offset"])
            while len(out) < limit:
                line = f.readline()
                if not line or not line.endswith(b"\n"):
                    break
                cur = {"file": name, "offset": cur["offset"] + len(line)}
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("backend") == "book" and e.get("kind") in ("write", "append") and e.get("row"):
                    out.append((e, dict(cur)))
        if len(out) >= limit:
            break
    return out, cur


def _mirror_error(what: str) -> None:
    """last_error is never cleared (a pass that later succeeds says so through
    `behind` and `through`), so it carries its own time: on 2026-12-12 a
    timeout from before the flip read as a current fault."""
    MIRROR_STATE["last_error"] = str(what)[:200]
    MIRROR_STATE["last_error_ts"] = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def mirror_cell(e: dict) -> bool:
    """Set one cell's whole content in Excel to the book's result. Idempotent.
    Events off (osascript's quiet_excel), so the audit macro ignores it."""
    after = str(e.get("after") or "")
    if after.startswith("=") and len(after) > 1:
        setter = f'set formula of theCell to "{safe_str(after)}"'
    else:
        setter = f'set value of theCell to "{as_literal(after)}"'
    rc, _, err = osascript(f'''
tell application "Microsoft Excel"
    set theCell to cell ("{safe_str(e["col"])}{int(e["row"])}") of sheet "{safe_str(e["sheet"])}" of workbook "{WORKBOOK}"
    {setter}
end tell
''')
    if rc != 0:
        _mirror_error(err)
    return rc == 0


def mirror_pass() -> int:
    """One pass: copy book writes into Excel from the saved position. Stops at
    the first failure (the position stays there). → cells mirrored."""
    pos = _mirror_pos_load()
    if pos is None:
        # First start: mirror from now on, never the history.
        name = ledger_path().rsplit("/", 1)[-1]
        p = os.path.join(LEDGER_DIR, name)
        pos = {"file": name, "offset": os.path.getsize(p) if os.path.exists(p) else 0}
        _mirror_pos_save(pos)
    todo, end = _mirror_pending(pos)
    n = 0
    for e, after_pos in todo:
        try:
            with side_lock():
                ok = mirror_cell(e)
        except Exception as ex:  # noqa: BLE001 — timeouts included: retry next pass
            _mirror_error(f"{type(ex).__name__}: {ex}")
            ok = False
        if not ok:
            MIRROR_STATE["behind"] = len(todo) - n
            return n
        _mirror_pos_save(after_pos)
        MIRROR_STATE["through"] = e.get("ts")
        n += 1
    if not todo or n == len(todo):
        _mirror_pos_save(end)          # skip past the non-book lines too
    MIRROR_STATE["behind"] = 0
    return n


def mirror_loop() -> None:
    while True:
        time.sleep(MIRROR_INTERVAL)
        try:
            mirror_pass()
        except Exception as e:  # noqa: BLE001 — never let the thread die
            _mirror_error(f"{type(e).__name__}: {e}")


def _run_write(path: str, body: dict) -> dict:
    """Run a request's handler. Caller holds EXCEL_LOCK. With the write
    shadow on, a write request is also judged against the book: loaded
    before the handler, compared with what the handler journaled after it.
    The handler's reply and exceptions pass through untouched."""
    if BOOK_PRIMARY and path in BOOK_ROUTES:
        return BOOK_ROUTES[path](body)
    handler = ROUTES[path]
    if WRITE_SHADOW is None or path not in WRITE_PATHS:
        return handler(body)
    ctx = WRITE_SHADOW.begin()
    _CAPTURE.entries = []
    try:
        result = handler(body)
    except BaseException as e:
        _CAPTURE.entries = None
        WRITE_SHADOW.failed(path, body, e)
        raise
    entries, _CAPTURE.entries = _CAPTURE.entries, None
    seen = result
    if isinstance(result, dict) and not result.get("ok") and any(_TRANSIENT.search(e) for e in _errors(result)):
        seen = {**result, "queued": True}      # Excel did not answer: the shadow counts excel_fail
    WRITE_SHADOW.judge(path, body, seen, entries, ctx)
    return result


def excel_probe() -> bool:
    """Is Excel answering AppleEvents with the workbook open?"""
    try:
        rc, _, _ = osascript(f'tell application "Microsoft Excel" to return name of workbook "{WORKBOOK}"')
    except subprocess.TimeoutExpired:
        return False
    return rc == 0


def _stable_read(sheet: str, col: str, row: int) -> tuple[str, str] | None:
    """(value, formula) once two reads STABLE_DELAY apart agree, else None. A
    timed-out osascript can leave one AppleEvent in flight; a replay decision
    on a cell that is still moving would be made against the wrong content."""
    a = _read_cell(sheet, col, row)
    if a is None:
        return None
    if STABLE_DELAY:
        time.sleep(STABLE_DELAY)
    b = _read_cell(sheet, col, row)
    return a if b is not None and a == b else None


_CTX_KEYS = ("host", "ssh_from", "tty", "claude", "task")


def _ctx(req: dict, item: dict) -> dict:
    """Write-context fields for one batch item: the request's, with the
    item's own task (per-cell Todoist task) winning."""
    out = {k: req.get(k) for k in _CTX_KEYS if req.get(k) not in (None, "")}
    if (item or {}).get("task"):
        out["task"] = item["task"]
    return out

def _gap_items(intent: dict) -> list[tuple[int, dict, str]]:
    """Non-idempotent items of an intent that are not journaled yet:
    [(item index, single-cell request, "append" | "add")]. Sets and text
    writes are left out: re-applying them is harmless."""
    path, body, iid = intent["path"], intent["body"], intent["id"]
    base = {k: body.get(k) for k in ("sheet", "date", "row", "source", "via") + _CTX_KEYS}
    out = []
    if path == "/append":
        out.append((0, dict(body), "append"))
    elif path == "/batch":
        for n, item in enumerate(body.get("appends") or []):
            out.append((n, {**base, "col": item.get("col"), "value": item.get("value"),
                            "idem": item.get("idem"), "src": item.get("src") or body.get("src")}, "append"))
    elif path == "/batch_write":
        for n, w in enumerate(body.get("writes") or []):
            mode = w.get("mode") or "set"
            if mode in ("append", "add"):
                out.append((n, {**base, "col": str(w.get("col") or "").upper(), "value": w.get("value"),
                                "mode": mode if mode == "add" else None,
                                "src": w.get("src") or body.get("src")}, mode))
    return [(n, sub, mode) for n, sub, mode in out if (iid, n) not in APPLIED and sub.get("col")]


def resolve_gaps(intent: dict) -> tuple[str, str]:
    """An intent that was dispatched before but not finished may have reached
    Excel without being journaled (timeout, crash between the set and the
    journal line). Decide per non-idempotent item, against live Excel:

      cell still holds the last journaled content     → not applied; replay it
      cell holds that content + this request          → it landed; journal it now
      anything else                                   → cannot tell; hold the intent

    → ("apply" | "wait" | "held", note). "wait": Excel did not answer or the
    cell is still changing; try again on the next pass."""
    if neon_replay is None:
        return "held", "replay model unavailable"
    for n, sub, mode in _gap_items(intent):
        sheet = sub["sheet"]
        try:
            addr = cell_addr(sub)
            if not addr:
                return "apply", ""            # the handler will reject it with the real error
            col, row = addr
            cur = _stable_read(sheet, col, row)
        except (subprocess.TimeoutExpired, ExcelError):
            return "wait", ""
        if cur is None:
            return "wait", ""
        value, formula = cur
        last = latest_entry(sheet, col, sub.get("date"), row)
        if last is None:
            return "held", f"{sheet}!{col}{row}: no journaled content to compare against"
        expected = last.get("after") or ""
        if neon_replay.same(formula, expected):
            continue                           # untouched: the replay applies it
        if mode == "append":
            landed = neon_replay.same(formula, neon_replay.apply(expected, "append", sub.get("value")))
        else:
            landed = neon_replay.added(expected, sub.get("value"), formula)
        if not landed:
            return "held", (f"{sheet}!{col}{row}: holds `{formula}`, journal expects `{expected}`; "
                            f"cannot tell whether {sub.get('value')!r} landed")
        req = {**{k: v for k, v in sub.items() if v is not None}, "_intent": intent["id"], "_item": n,
               "_requested_ts": intent["ts"], "_recovered": True}
        _journal_and_respond("append" if mode == "append" else "write", req, row,
                             expected, value, formula, last.get("after_value"))
    return "apply", ""


def drain_locked(before_seq: int | None = None) -> int:
    """Replay pending intents, oldest first. Caller holds EXCEL_LOCK. Stops as
    soon as Excel stops answering; an intent that cannot be resolved or keeps
    failing while Excel is up is held (set aside with an alert) so it cannot
    wedge the queue. → number of intents that reached a terminal state."""
    if INTENTS is None:
        return 0
    global EXCEL_DOWN_AT
    pending = INTENTS.pending(before_seq)
    if not pending:
        return 0
    if not BOOK_PRIMARY and not excel_probe():
        EXCEL_DOWN_AT = time.monotonic()
        return 0
    settled, deadline = 0, time.monotonic() + DRAIN_BUDGET
    for it in pending:
        if time.monotonic() > deadline:
            break
        if it["attempts"] >= MAX_ATTEMPTS:
            INTENTS.finish(it["id"], "held", f"{it['attempts']} attempts while Excel was answering")
            lost_write(it, f"held after {it['attempts']} attempts while Excel was answering")
            settled += 1
            continue
        if it["attempts"] > 0 and not BOOK_PRIMARY:
            # (Book backend: a request commits to the ledger in one
            # transaction, so an unfinished attempt recorded nothing and is
            # replayed as is. Excel gap checks do not apply.)
            verdict, note = resolve_gaps(it)
            if verdict == "wait":
                break
            if verdict == "held":
                INTENTS.finish(it["id"], "held", note)
                lost_write(it, f"held: {note}")
                settled += 1
                continue
        status, res = _attempt(it, replay=True)
        if status in (503, 504):
            if BOOK_PRIMARY or not excel_probe():
                break                          # Excel went away again
            continue                           # Excel is up, this intent is the problem: next pass counts it
        if status != 200:
            # Rejected on replay: the caller already took "queued" as accepted.
            lost_write(it, "rejected on replay: " + ("; ".join(_errors(res)) or str(status))[:200])
        settled += 1
    return settled


def _stored_reply(intent: dict, dup: bool = False) -> tuple[int, dict] | None:
    """The answer a finished intent already gave, or None while it is pending.
    ``dup`` marks a reply to a repeated request."""
    extra = {"intent": intent["id"], **({"dup": True} if dup else {})}
    state = intent.get("state")
    if state == "done":
        return 200, {**(intent.get("result") or {"ok": True}), **extra}
    if state == "rejected":
        return 400, {**(intent.get("result") or {"ok": False, "error": intent.get("note") or "rejected"}), **extra}
    if state == "held":
        return 503, {"ok": False, "error": "held", "detail": intent.get("note") or "", "held": True, **extra}
    return None


def queued_write(path: str, body: dict) -> tuple[int, dict]:
    """A write request with the queue on: record it, then apply it now if
    nothing older is waiting and Excel answers."""
    intent, dup = INTENTS.add(path, body)
    if dup:
        # Same request id (a resend of one call) or same idem keys as a
        # pending intent. A finished one answers with what it answered then.
        return _stored_reply(intent, dup=True) or (
            503, _queued(intent, "excel_error", detail="already queued (same request)", dup=True))
    if (EXCEL_DOWN_AT and time.monotonic() - EXCEL_DOWN_AT < DOWN_GRACE
            and INTENTS.pending(before_seq=intent["seq"])):
        return 503, _queued(intent, "excel_error", detail="queued: Excel has not been answering")
    with EXCEL_LOCK:
        drain_locked(before_seq=intent["seq"])
        if INTENTS.pending(before_seq=intent["seq"]):
            return 503, _queued(intent, "excel_error", detail="queued behind earlier writes Excel has not taken")
        # The intent is recorded before EXCEL_LOCK is taken, so another thread's
        # drain (drain_loop, a read, a later write) may have applied it while
        # this one waited. Dispatching it again got the caller the handler's
        # "already applied" stub with no cells (2026-12-14 20:34, intent
        # 20261214T203404-004695: did xk22 +25 read as an echo mismatch).
        # Answer with what that first run answered.
        return _stored_reply(INTENTS.get(intent["id"]) or intent) or _attempt(intent)


STUCK_AFTER = 30 * 60   # seconds a write may stay queued before it is worth an alert
STUCK_EVERY = 60 * 60   # at most one such alert per hour
_stuck_alerted = 0.0


def _alert_if_stuck(now: datetime.datetime | None = None) -> bool:
    """Reads and snapshots are refused while anything is queued, so a queue
    that does not drain (Excel down for long, or an intent that can never be
    resolved because its cell keeps changing) silences every reader. Say so."""
    global _stuck_alerted
    pend = INTENTS.pending() if INTENTS is not None else []
    if not pend:
        return False
    try:
        age = ((now or datetime.datetime.now())
               - datetime.datetime.strptime(pend[0]["ts"], "%Y-%m-%dT%H:%M:%S")).total_seconds()
    except (TypeError, ValueError):
        return False
    if age < STUCK_AFTER or time.monotonic() - _stuck_alerted < STUCK_EVERY and _stuck_alerted:
        return False
    _stuck_alerted = time.monotonic()
    alert("stuck", f"{len(pend)} write(s) queued, oldest since {pend[0]['ts']} "
                   f"({pend[0]['path']} intent {pend[0]['id']}); reads and snapshots are refused until it drains")
    return True


def drain_loop() -> None:
    """Idle drain: a queued write is normally replayed by the next request
    (queued_write / do_POST drain first); this covers a quiet stretch."""
    while True:
        time.sleep(DRAIN_INTERVAL)
        try:
            if INTENTS is not None and INTENTS.pending():
                with EXCEL_LOCK:
                    drain_locked()
                _alert_if_stuck()
        except Exception as e:  # noqa: BLE001 — never let the thread die
            sys.stderr.write(f"drain_loop: {e!r}\n")


def do_intent(req: dict) -> dict:
    """What became of a write request: {rid} → {state, result?}. Never touches
    Excel and never waits on EXCEL_LOCK, so it answers while a write is stuck.
    state: pending | done | rejected | held | unknown (never recorded: the
    request did not reach the daemon, or the queue is off)."""
    if not QUEUE_ENABLED or INTENTS is None:
        return {"ok": True, "enabled": False, "state": "unknown"}
    it = INTENTS.by_rid(str(req.get("rid") or ""))
    if it is None:
        return {"ok": True, "enabled": True, "state": "unknown"}
    out = {"ok": True, "enabled": True, "state": it["state"] or "pending",
           "intent": it["id"], "note": it.get("note") or ""}
    if it.get("result") is not None:
        out["result"] = it["result"]
    return out


def pending_count() -> int:
    return len(INTENTS.pending()) if QUEUE_ENABLED and INTENTS is not None else 0


def queue_state() -> dict:
    if not QUEUE_ENABLED or INTENTS is None:
        return {"enabled": False}
    return {"enabled": True, **INTENTS.stats()}


ROUTES = {
    "/append": do_append,
    "/write":  do_write,
    "/read":   do_read,
    "/read_range": do_read_range,
    "/lookup": do_lookup,
    "/batch":  do_batch,
    "/batch_write": do_batch_write,
    "/ack":    do_ack,
    "/reconcile": do_reconcile,
    "/observe": do_observe,
    "/intent": do_intent,
}
NO_EXCEL = {"/observe", "/intent"}  # handlers that never touch Excel: skip EXCEL_LOCK
# Requests that look at cell content are refused (503 queue_pending) while
# writes are still queued after a drain attempt, i.e. while Excel is behind
# what callers were told is recorded:
#   /reconcile          a snapshot would journal a queued write's absence, and
#                       later its arrival, as hand edits
#   /read, /read_range  nearly every reader is half of a read-then-write
#                       (run.py's old+N, the block lock's residual, undo's
#                       strip, the ritual P set); a stale read turns into a
#                       whole-cell write queued BEHIND the pending ones, which
#                       then erases them
# This is what those callers already get when Excel is down, which is the only
# time writes stay queued. {"allow_stale": true} reads anyway (diagnostics).
NEEDS_DRAINED = {"/reconcile", "/read", "/read_range"}


class Handler(BaseHTTPRequestHandler):
    # Regression (2026-07-15, recurred twice same day): the server was
    # single-threaded with no socket timeout. A stalled client connection
    # (e.g. our own curl hitting its own --max-time and giving up client-side
    # while the server's blocking rfile.read() waited forever for bytes that
    # were never coming) wedged the ONE request-handling thread permanently —
    # every subsequent request queued forever, looking identical to "daemon
    # down" even though the process was alive and the port was LISTENing.
    # `timeout` makes a stalled read give up instead of hanging forever.
    timeout = 20

    def log_message(self, fmt, *args):  # quieter logs
        sys.stderr.write(f"{self.address_string()} {fmt % args}\n")

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            return self._send(200, {"ok": True, "version": VERSION, "macro": MACRO_STATE,
                                    "ledger": LEDGER_DB_STATE, "queue": queue_state(),
                                    **({"reads": (READ_SHADOW or READ_SERVED).state()}
                                       if (READ_SHADOW or READ_SERVED) is not None else {}),
                                    **({"writes": WRITE_SHADOW.state()} if WRITE_SHADOW is not None else {}),
                                    **({"writes": {"mode": "book"}, "mirror": MIRROR_STATE} if BOOK_PRIMARY else {})})
        return self._send(404, {"ok": False, "error": "not_found"})

    def do_POST(self):  # noqa: N802
        handler = ROUTES.get(self.path)
        if not handler:
            return self._send(404, {"ok": False, "error": "not_found"})
        n = int(self.headers.get("Content-Length", "0"))
        try:
            body = json.loads(self.rfile.read(n)) if n else {}
        except json.JSONDecodeError:
            return self._send(400, {"ok": False, "error": "bad_json"})
        try:
            # Threads must not send concurrent AppleEvents to Excel — serialize
            # the actual Excel-touching call; the HTTP layer above stays
            # threaded so a stalled connection can't block other requests.
            if self.path in NO_EXCEL:
                result = handler(body)
            elif QUEUE_ENABLED and INTENTS is not None and self.path in WRITE_PATHS:
                status, result = queued_write(self.path, body)
                return self._send(status, result)
            else:
                excel_read = False
                with EXCEL_LOCK:
                    if QUEUE_ENABLED and INTENTS is not None:
                        # A read must not see Excel without the writes still
                        # queued for it: replay them first if Excel answers.
                        drain_locked()
                        n = pending_count()
                        if n and self.path in NEEDS_DRAINED and not body.get("allow_stale"):
                            return self._send(503, {"ok": False, "error": "queue_pending", "pending": n,
                                                    "detail": "Excel is behind %d queued write(s)" % n})
                    result = None
                    if READ_SERVED is not None and self.path in read_backend.PATHS:
                        # Inside EXCEL_LOCK and past the drain: every write a
                        # caller was told is recorded has been journaled, so
                        # the book holds it.
                        if body.get("source") == "excel":
                            READ_SERVED.forced()
                        else:
                            result = READ_SERVED.answer(self.path, body)
                    if result is None and EXCEL_RETIRED and self.path in read_backend.PATHS:
                        result = _book_only_read(self.path, body)
                    elif result is None and BOOK_PRIMARY and self.path in read_backend.PATHS:
                        # A read Excel must answer (source "excel", or one the
                        # book declined): not under the lock book writes need.
                        excel_read = True
                    elif result is None:
                        result = _run_write(self.path, body)
                        if READ_SHADOW is not None and self.path in read_backend.PATHS:
                            # Still inside EXCEL_LOCK: every write Excel holds is
                            # journaled, so the book is at the same point.
                            READ_SHADOW.judge(self.path, body, result)
                if excel_read:
                    with EXCEL_SIDE_LOCK:
                        result = _run_write(self.path, body)
        except subprocess.TimeoutExpired:
            return self._send(504, {"ok": False, "error": "osascript_timeout"})
        except ExcelError as e:
            return self._send(503, {"ok": False, "error": "excel_error", "detail": str(e)})
        except Exception as e:
            return self._send(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})
        return self._send(200 if result.get("ok") else 400, result)


def _book_only_read(path: str, body: dict) -> dict:
    """EXCEL_RETIRED: the reply for a read the book did not answer. A caller
    asking for Excel itself is told it is gone; otherwise the book's own
    not-ok reply (date_not_found, unknown_sheet, ...) goes back as is."""
    if body.get("source") == "excel":
        return {"ok": False, "error": "excel_retired",
                "detail": "Neon is the book; there is no Excel copy to read (v12.2 retired 2026-12-19)"}
    try:
        b = neon_book.load()
        out = read_backend.answer(path, body, b) if b is not None else {"ok": False, "error": "no_book"}
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "error": "book_read_failed", "detail": f"{type(e).__name__}: {e}"}
    if not isinstance(out, dict):
        out = {"ok": False, "error": "book_declined"}
    if out.get("ok"):
        return out                                # raced a write in; the book has it now
    out.setdefault("backend", "book")
    return out


def main():
    seed_chain_index()
    print(f"ledger chain index seeded: {len(CHAIN_INDEX)} cells", flush=True)
    if EXCEL_RETIRED:
        print("Excel retired: no save loop, reads and writes from the book only", flush=True)
    else:
        threading.Thread(target=save_loop, daemon=True).start()
    if QUEUE_ENABLED:
        global INTENTS
        INTENTS = intents_store.Intents(INTENTS_PATH)
        threading.Thread(target=drain_loop, daemon=True).start()
        print(f"write queue ON: {INTENTS_PATH} ({INTENTS.stats()})", flush=True)
    # ThreadingHTTPServer so one stuck/slow request (a stalled client, a slow
    # Excel call) can't block every other request behind it — see Handler.timeout.
    if BOOK_PRIMARY:
        print(f"write backend: BOOK is primary ({seed_applied_from_ledger()} applied intents from the ledger)",
              flush=True)
        if EXCEL_MIRROR:
            MIRROR_STATE["enabled"] = True
            threading.Thread(target=mirror_loop, daemon=True).start()
            print(f"Excel mirror ON from {MIRROR_POS}", flush=True)
    srv = ThreadingHTTPServer(ADDR, Handler)
    srv.daemon_threads = True
    print(f"excel-http v{VERSION} listening on {ADDR[0]}:{ADDR[1]}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.server_close()


if __name__ == "__main__":
    main()
