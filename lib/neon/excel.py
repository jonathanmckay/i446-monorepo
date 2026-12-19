"""Client for the excel-http daemon on ix.

Tries the daemon first (via `ssh ix curl localhost:9876`); falls back to
the legacy `ssh ix osascript ...` path if the daemon isn't reachable.
"""

from __future__ import annotations

import datetime
import json
import os
import shlex
import socket
import subprocess
import sys
import time
import uuid
from typing import Any

DAEMON_HOST = "ix"
DAEMON_PORT = 9876
# The daemon binds 127.0.0.1 on ix; when this client is already running ON ix
# (build-order-daemon, janus-mobile, dtd-web) an ssh hop to ourselves is pure
# waste and can wedge on a stale MagicSock — curl localhost directly instead.
# Hostname was "mac-mini.local" historically, then renamed to "ix.local" —
# the old substring check silently stopped matching (confirmed 2026-08-15:
# every call from ix's own janus-mobile daemon was paying a needless
# ssh-to-self round trip, ~4.2s vs ~30ms direct, the dominant cost behind a
# ~30s mobile page-load report).
_HOSTNAME = socket.gethostname().lower()
IS_IX = _HOSTNAME == DAEMON_HOST or _HOSTNAME == f"{DAEMON_HOST}.local"
LEDGER_DIR = "/Users/mckay/vault/g245/neon-ledger"
# Covers a fresh ssh handshake on a congested tailnet path (~10s observed
# 2026-07-20 at ~630ms RTT) plus curl's own -m 20. At 5s every call fell
# through to the (then-broken) osascript fallback whenever no connection
# was already warm.
#
# curl's own -m must stay comfortably BELOW both python timeouts below, or
# python kills the subprocess before curl's timeout ever fires cleanly.
# 2026-08-09: curl -m 10 was too tight for genuine (non-network) Excel
# write latency — a legitimate daemon append took ~12s, curl gave up at
# 10s, the caller fell back to a non-idempotent ssh+osascript write, and
# the original daemon request landed a few seconds later anyway. Result:
# the append happened twice (100pts instead of 50 in 0分 col Q that
# morning). Raised curl's -m to 20 and both python timeouts to match, so
# a slow-but-successful Excel write no longer races the fallback.
CURL_TIMEOUT = 20
DAEMON_TIMEOUT = 25
WORKBOOK = "Neon分v12.2.xlsx"


def _guard_tests() -> None:
    """A unit test that forgets to monkeypatch this module must never reach
    the live workbook. 2026-10-19: test_undo_fast mocked read/write but not
    the new batch_write, and its fake "undo" cleared two real cells on Ix.
    pytest sets PYTEST_CURRENT_TEST; a test that genuinely wants the
    transport (with subprocess faked) sets NEON_TEST_TRANSPORT_OK=1."""
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("NEON_TEST_TRANSPORT_OK"):
        raise RuntimeError("neon.excel: live Neon call from a test — monkeypatch "
                           "neon.excel (read/write/append/batch_append/batch_write) "
                           "or set NEON_TEST_TRANSPORT_OK=1 with subprocess faked")


# 2026-11-04: a TIMEOUT is not "daemon down". Excel lagging 45s+ made the
# client give up while the daemon's request was still running; the append
# fell back to ssh+osascript and the daemon's copy landed too (hcbi BD
# =550+550 from one /ate). Same bug as 2026-08-09, which only raised the
# timeouts. Now a timed-out non-idempotent write is never retried.
# curl exit codes after which the request may have reached the daemon: 28
# timed out, 52 empty reply, 56 receive failure (ssh passes them through).
CURL_AMBIGUOUS = {28, 52, 56}
TIMEOUT_ERROR = ("excel-http timed out; the write may have landed, so it was not "
                 "retried (a retry would apply it twice). Check the cell before rerunning.")


# The client's own ssh+osascript WRITE path, used when the daemon does not
# answer. Off since 2026-11-29: the daemon is the only writer. With its write
# queue on, an Excel that is not answering is a `queued` reply, so what is
# left is a dead daemon (launchd restarts it), and a raw write then lands
# outside the queue's order and beside whatever the daemon replays. A write
# that cannot reach the daemon fails; the caller reports it. NEON_WRITE_FALLBACK=1
# turns the old behaviour back on for an emergency. Reads no longer fall back
# either (2026-12-19: v12.2 is retired).
WRITE_FALLBACK = os.environ.get("NEON_WRITE_FALLBACK") == "1"


def _unreachable() -> dict[str, Any]:
    """A write that did not reach the daemon and was not applied by anyone.
    fallback=True is kept as the "the daemon did not answer" marker callers
    already test."""
    return {"ok": False, "error": "daemon_unreachable", "fallback": True}


def _timeout_result() -> dict[str, Any]:
    return {"ok": False, "timeout": True, "error": TIMEOUT_ERROR}


def _curl(path: str, body: dict | None = None, *, method: str = "POST") -> dict | None:
    """Invoke the daemon (over SSH, or locally when already on ix). Returns parsed JSON, or None on failure."""
    return _curl_ex(path, body, method=method)[0]


def _curl_ex(path: str, body: dict | None = None, *,
             method: str = "POST") -> tuple[dict | None, bool]:
    """(parsed JSON or None, timed_out). timed_out = the request may still be
    running on the daemon; anything else (refused, ssh down, bad JSON) is a
    plain failure the caller may fall back from."""
    _guard_tests()
    if body is None:
        cmd = f"curl -sS -m {CURL_TIMEOUT} http://localhost:{DAEMON_PORT}{path}"
    else:
        payload = json.dumps(body, ensure_ascii=False)
        cmd = (
            f"curl -sS -m {CURL_TIMEOUT} -X {method} -H 'Content-Type: application/json' "
            f"-d {shlex.quote(payload)} http://localhost:{DAEMON_PORT}{path}"
        )
    argv = ["sh", "-c", cmd] if IS_IX else ["ssh", DAEMON_HOST, cmd]
    try:
        r = subprocess.run(
            argv,
            capture_output=True, text=True,
            timeout=DAEMON_TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return None, True
    if r.returncode in CURL_AMBIGUOUS:
        return None, True
    if r.returncode != 0 or not r.stdout.strip():
        return None, False          # refused / ssh down / nothing sent
    try:
        return json.loads(r.stdout), False
    except json.JSONDecodeError:
        return None, True           # a reply came back mangled: the request was processed


def health() -> bool:
    out = _curl("/health", method="GET")
    return bool(out and out.get("ok"))


# ── Write queue (Neon off Excel step 4b stage 2, 2026-11-20) ──────────────────
# With NEON_WRITE_QUEUE=1 on the daemon, a write Excel cannot take right now is
# recorded and replayed later. The reply is then either {"queued": true} or,
# more often, nothing at all: the request sits behind the drain on the
# daemon's Excel lock until curl gives up. Both used to end in a retry or a raw
# AppleScript fallback, and both are a double write once the drain replays the
# original. So every write carries a request id, and after a queued reply or
# a timeout the client asks the daemon what became of that id (POST /intent,
# which never waits on Excel):
#   done / rejected → the handler's real reply, as if nothing had happened
#   pending / held  → {"ok": False, "queued": True, …}: accepted, not in Excel
#                      yet. NEVER fall back or rerun on this.
#   unknown         → the request never reached the daemon, or the queue is
#                      off: exactly the pre-queue behaviour.
QUEUE_WAIT = 8.0        # seconds to wait for a queued write to land before reporting it queued
QUEUE_POLL = 2.0
_seen_queued = False
QUEUED_ERROR = ("queued: Excel is not answering, so excel-http recorded this write and will apply "
                "it when Excel is back. Do not rerun it and do not write the cell another way.")


def is_queued(resp: Any) -> bool:
    """True for a write the daemon accepted but has not applied to Excel yet."""
    return bool(isinstance(resp, dict) and resp.get("queued"))


def queue_state() -> dict:
    """The daemon's /health queue block: {"enabled": bool, "pending": n,
    "held": n, "oldest_ts": ts}. {} when the daemon is unreachable."""
    out = _curl("/health", method="GET")
    q = (out or {}).get("queue")
    return q if isinstance(q, dict) else {}


def queue_pending() -> int:
    """Writes recorded but not in Excel yet (0 when the queue is off or the
    daemon is unreachable: callers gate on this to refuse work that needs
    Excel current, and an unreachable daemon fails them anyway)."""
    q = queue_state()
    return int(q.get("pending") or 0) if q.get("enabled") else 0


def intent_status(rid: str) -> dict:
    """What became of a queued write: {"state": pending | done | rejected |
    held | unknown, "result": the handler's reply once finished}. {} when the
    daemon is unreachable."""
    return _curl("/intent", {"rid": rid}) or {}


def _queued_result(rid: str, st: dict | None = None) -> dict[str, Any]:
    out = {"ok": False, "queued": True, "rid": rid, "error": QUEUED_ERROR}
    if st:
        out["intent"] = st.get("intent")
        if st.get("state") == "held":
            out["held"] = True
            out["error"] = ("held: excel-http set this write aside (%s). It will not be applied "
                            "without help; do not rerun it blindly." % (st.get("note") or "see alerts"))
    return out


def _replay_stub(out: Any) -> bool:
    """True for the daemon's reply to a re-dispatched intent whose cells an
    earlier dispatch already wrote: {"ok": True, "skipped": "applied"} with no
    (or fewer) cell results. The write landed; the echo is elsewhere."""
    if not isinstance(out, dict):
        return False
    if out.get("skipped") == "applied":
        return True
    return any(isinstance(r, dict) and r.get("skipped") == "applied" for r in out.get("results") or [])


def _send_write(path: str, body: dict) -> tuple[dict | None, bool]:
    """POST a write with a request id and settle what happened to it.
    → (reply or None, timed_out), same contract as _curl_ex, except that a
    queued write comes back as _queued_result() and a write that landed late
    comes back with its real reply."""
    rid = uuid.uuid4().hex
    body["rid"] = rid
    out, timed_out = _curl_ex(path, body)
    if out is not None and not is_queued(out) and not out.get("held"):
        if _replay_stub(out):
            # The daemon dispatched this intent twice (bug 2026-12-14: a read
            # holding the Excel lock drained the just-recorded write, then the
            # write's own thread ran it again) and this is the second run's
            # "already applied" stub: ok, no cells. The first run's reply, with
            # the cells, is on the intent. Asking is read-only: nothing is
            # written again.
            st = _curl("/intent", {"rid": rid}) or {}
            real = st.get("result")
            if st.get("state") in ("done", "rejected") and isinstance(real, dict) and not _replay_stub(real):
                return real, False
        return out, False
    if out is None and not timed_out:
        return None, False                  # refused / ssh down: nothing was sent
    # One wait per process: once a write has been reported queued, Excel is
    # down for this run and the next writes are simply queued behind it.
    global _seen_queued
    deadline = time.monotonic() + (0 if _seen_queued else QUEUE_WAIT)
    st: dict | None = None
    while True:
        st = _curl("/intent", {"rid": rid})
        state = (st or {}).get("state")
        if state in ("done", "rejected") and isinstance((st or {}).get("result"), dict):
            return st["result"], False
        if state not in ("pending",) or time.monotonic() >= deadline:
            break
        time.sleep(QUEUE_POLL)
    state = (st or {}).get("state")
    if state in ("pending", "held", "done", "rejected"):
        _seen_queued = True
        return _queued_result(rid, st), False
    if is_queued(out):
        # The daemon said queued and then could not be asked again: still queued.
        _seen_queued = True
        return _queued_result(rid), False
    return out, timed_out                   # unknown: the pre-queue outcome


# ── Public API ────────────────────────────────────────────────────────────────

def _surface() -> dict[str, Any]:
    """Where this write came from, for the ledger (JM Dash's source
    dimension, lib/jmsource): source/via, plus since 2026-12-06 the raw facts
    the dashboard derives the surface from at read time (host, ssh_from,
    tty, claude) and the Todoist task in $JMSOURCE_TASK when a caller sets
    it. Facts, not labels, so the taxonomy can change without a backfill.
    Best-effort: a missing jmsource just leaves the fields off."""
    try:
        lib = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if lib not in sys.path:
            sys.path.insert(0, lib)
        import jmsource
        return jmsource.write_context()
    except Exception:
        return {}


def append(sheet: str, col: str, *, date: str | None = None,
           row: int | None = None, value: str, src: str | None = None) -> dict[str, Any]:
    """Append `value` (e.g. '+10', "+'1n+'!S20") to a cell formula.

    Pass either `date` (M/D) for date-row lookup, or `row` for direct addressing.
    `src` labels the write in the neon ledger (who/what earned it).
    """
    body = {"sheet": sheet, "col": col, "value": value}
    if date is not None:
        body["date"] = date
    if row is not None:
        body["row"] = row
    if src:
        body["src"] = src
    body.update(_surface())
    out, timed_out = _send_write("/append", body)
    if out:
        return out
    if timed_out:
        return _timeout_result()
    if not WRITE_FALLBACK:
        return _unreachable()
    return _ssh_fallback("append", sheet, col, date, row, value, src=src)


def write(sheet: str, col: str, *, date: str | None = None,
          row: int | None = None, value: str, src: str | None = None) -> dict[str, Any]:
    body = {"sheet": sheet, "col": col, "value": value}
    if date is not None:
        body["date"] = date
    if row is not None:
        body["row"] = row
    if src:
        body["src"] = src
    body.update(_surface())
    # A timeout with the queue off still falls back (a set is idempotent);
    # with the queue on, _send_write has already turned it into "queued".
    out, _ = _send_write("/write", body)
    if out:
        return out
    if not WRITE_FALLBACK:
        return _unreachable()
    return _ssh_fallback("write", sheet, col, date, row, value, src=src)


def batch_append(sheet: str, appends: list, *, date: str | None = None,
                 row: int | None = None, src: str | None = None) -> dict[str, Any]:
    """N formula-appends to one sheet/date in a single daemon round-trip.
    `appends` = [(col, value), ...] or [{"col":…, "value":…, "src":…}, …].
    Daemon down: fails with daemon_unreachable (see WRITE_FALLBACK)."""
    items = [a if isinstance(a, dict) else {"col": a[0], "value": a[1]} for a in appends]
    # The daemon pastes the value onto the formula as-is: a bare 80 after "+52"
    # became "+5280" (2026-11-08). Sign numbers here.
    items = [{**i, "value": f"{i['value']:+g}"} if isinstance(i.get("value"), (int, float))
             and not isinstance(i.get("value"), bool) else i for i in items]
    body = {"sheet": sheet, "appends": items}
    if date is not None:
        body["date"] = date
    if row is not None:
        body["row"] = row
    if src:
        body["src"] = src
    body.update(_surface())
    out, timed_out = _send_write("/batch", body)
    if out:
        return out
    if timed_out:
        return _timeout_result()
    if not WRITE_FALLBACK:
        return _unreachable()
    results = [_ssh_fallback("append", sheet, it["col"], date, row, it["value"],
                             src=it.get("src") or src, idem=it.get("idem")) for it in items]
    return {"ok": all(r.get("ok") for r in results), "results": results, "fallback": True}


def batch_write(sheet: str, writes: list, *, date: str | None = None,
                row: int | None = None, src: str | None = None,
                fallback: bool = True) -> dict[str, Any]:
    """N value/formula writes to one sheet/date in a single daemon round-trip
    (POST /batch_write). `writes` = [{"col": "AE", "value": 1, "mode": "set"|"add"}, …];
    numbers stay numbers, "=…" is a formula, "add" accumulates onto a numeric
    cell. Each cell comes back with before_value / value / formula / chain.

    Daemon down: fails with daemon_unreachable and writes nothing (see
    WRITE_FALLBACK; `fallback` only matters while that is switched on)."""
    body: dict[str, Any] = {"sheet": sheet, "writes": list(writes)}
    if date is not None:
        body["date"] = date
    if row is not None:
        body["row"] = row
    if src:
        body["src"] = src
    body.update(_surface())
    out, timed_out = _send_write("/batch_write", body)
    if out:
        return out
    if timed_out and any((w.get("mode") or "set") in ("add", "append") for w in writes):
        # add/append are not idempotent: the daemon may still apply this.
        return _timeout_result()
    if not fallback or not WRITE_FALLBACK:
        return _unreachable()
    results = []
    for w in writes:
        mode = w.get("mode") or "set"
        if mode == "add":
            results.append({"ok": False, "col": w.get("col"), "error": "add_mode_needs_daemon",
                            "fallback": True})
            continue
        op = "append" if mode == "append" else "write"
        r = _ssh_fallback(op, sheet, w["col"], date, row, w.get("value"),
                          src=w.get("src") or src)
        r["mode"] = mode
        results.append(r)
        if row is None and r.get("row"):
            row = r["row"]  # one lookup, reused for the rest of the batch
    return {"ok": all(r.get("ok") for r in results), "row": row,
            "results": results, "fallback": True}


def read(sheet: str, col: str, *, date: str | None = None,
         row: int | None = None, source: str | None = None) -> dict[str, Any]:
    """source="excel": ask Excel itself even when the daemon answers reads
    from the book (NEON_READ_BACKEND=book). Only for tools whose job is to
    compare Excel with the ledger; everything else leaves it unset."""
    body = {"sheet": sheet, "col": col}
    if source:
        body["source"] = source
    if date is not None:
        body["date"] = date
    if row is not None:
        body["row"] = row
    out = _curl("/read", body)
    if out:
        return out
    # 2026-12-19: no raw-AppleScript read of v12.2 when the daemon is down.
    # The workbook is retired and stale; an old number is worse than an
    # error the caller reports. NEON_WRITE_FALLBACK=1 (the emergency switch
    # that also needs Excel open) brings it back with the write fallback.
    if not WRITE_FALLBACK:
        return _unreachable()
    return _ssh_fallback("read", sheet, col, date, row, None)


def read_range(sheet: str, rng: str, *, source: str | None = None) -> dict[str, Any]:
    """Values of `rng` ("B297:AA400") as {"ok", "row": first row, "rows":
    [[str, ...], ...]}, one daemon round trip. No osascript fallback: callers
    that need a block of cells degrade on their own when this fails."""
    out = _curl("/read_range", {"sheet": sheet, "range": rng, **({"source": source} if source else {})})
    return out or {"ok": False, "error": "excel-http unreachable"}


def lookup_row(sheet: str, date_str: str) -> int | None:
    out = _curl("/lookup", {"sheet": sheet, "date": date_str})
    if out and out.get("ok"):
        return out.get("row")
    return None


def lookup(sheet: str, date_str: str) -> dict | None:
    """Raw /lookup response, so callers can tell `date_not_found` from
    `excel_error` (Excel busy). None = daemon unreachable."""
    return _curl("/lookup", {"sheet": sheet, "date": date_str})


# ── ssh+osascript fallback ────────────────────────────────────────────────────

_DATE_COL = {"0分": "B", "0n": "C", "1n+": "B", "hcbi": "B",
             "0s897": "B", "1分+1s": "A", "i9+m5x2": "A"}   # mirror of the daemon's DATE_COL


# The pre-write value, returned after the formula behind a separator no cell
# text uses, so the "value|formula" split stays as it was.
_PRE_SEP = "\x1f"
_PRE_VALUE = ('  set pre to ""\n'
              '  try\n'
              '    set pre to (value of theCell) as string\n'
              '  end try\n')
_RETURN_WITH_PRE = ('  return ((value of theCell) as string) & "|" & (formula of theCell)'
                    ' & (character id 31) & pre\n')


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except (TypeError, ValueError):
        return False


def _journal_fallback(op: str, sheet: str, col: str, row: int | None,
                      date: str | None, value: str | None,
                      after_formula: str, src: str | None, idem: str | None = None,
                      before_value: str | None = None,
                      after_value: str | None = None) -> None:
    """Best-effort ledger entry for a write that bypassed the daemon.

    The daemon couldn't journal it (it was down), so append the JSONL line
    ourselves on ix. before_formula is unknown (null) — the audit treats
    fallback entries as warn-only chain links, not breaks. before_value /
    after_value give a credit_ref its points in the ledger; idem needs a real
    `after`, because the daemon's idem_dup treats an empty one as matching
    every replay.
    """
    now = datetime.datetime.now()
    entry = {
        "ts": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "kind": op, "sheet": sheet, "col": col, "row": row, "date": date,
        "value": value, "before": None, "after": after_formula,
        "src": src, "fallback": True, "host": socket.gethostname(),
        **_surface(),
    }
    if idem and after_formula:
        entry["idem"] = idem
    if before_value is not None:
        entry["before_value"] = before_value
    if after_value is not None:
        entry["after_value"] = after_value
    line = json.dumps(entry, ensure_ascii=False)
    path = f"{LEDGER_DIR}/{now.strftime('%Y-%m')}.jsonl"
    cmd = f"mkdir -p {shlex.quote(LEDGER_DIR)} && printf '%s\\n' {shlex.quote(line)} >> {shlex.quote(path)}"
    argv = ["sh", "-c", cmd] if IS_IX else ["ssh", DAEMON_HOST, cmd]
    try:
        subprocess.run(argv, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    except Exception:
        pass  # journaling must never fail the write it describes


def _ssh_fallback(op: str, sheet: str, col: str,
                  date: str | None, row: int | None,
                  value: Any, src: str | None = None,
                  idem: str | None = None) -> dict[str, Any]:
    """If the daemon is unreachable, fall back to one-shot ssh+osascript."""
    _guard_tests()
    if row is None and date is not None:
        dc = _DATE_COL.get(sheet, "B")
        # Match an M/D text cell OR a real Excel date cell (0n col C) by month/day
        # — see lookup_row() in services/excel-http/server.py for the rationale.
        lookup_script = (
            f'tell application "Microsoft Excel"\n'
            f'  set ws to sheet "{sheet}" of workbook "{WORKBOOK}"\n'
            f'  repeat with i from 2 to 800\n'
            f'    set cv to value of cell ("{dc}" & i) of ws\n'
            f'    if cv is not missing value then\n'
            f'      if ((class of cv) as text) is "date" then\n'
            f'        set md to (((month of cv) as integer) as text) & "/" & ((day of cv) as text)\n'
            f'        if md = "{date}" then return i\n'
            f'      else\n'
            f'        if (cv as text) = "{date}" then return i\n'
            f'      end if\n'
            f'    end if\n'
            f'  end repeat\n'
            f'  return 0\n'
            f'end tell'
        )
        # ssh joins argv with spaces for the remote shell — the script MUST be
        # shell-quoted or the remote zsh parses its parens/quotes and dies
        # ("parse error near ')'", found 2026-07-20: the fallback had never
        # actually worked).
        r = subprocess.run(
            ["ssh", DAEMON_HOST, f"osascript -e {shlex.quote(lookup_script)}"],
            capture_output=True, text=True, timeout=45,
            stdin=subprocess.DEVNULL,
        )
        try:
            row = int(r.stdout.strip())
        except ValueError:
            row = 0
        if not row:
            return {"ok": False, "error": "date_not_found_fallback", "fallback": True}

    if op == "read":
        script = (
            f'tell application "Microsoft Excel" to '
            f'return ((value of cell "{col}{row}" of sheet "{sheet}" of workbook "{WORKBOOK}") as string) '
            f'& "|" & (formula of cell "{col}{row}" of sheet "{sheet}" of workbook "{WORKBOOK}")'
        )
    elif op == "append":
        v = (value or "").replace("\\", "\\\\").replace('"', '\\"')
        # "-" is a formula term like "+" (e.g. the 0t sleep dock appends "-7.5");
        # without it a negative append took the string branch and produced
        # non-computing text on bare-number cells (same class as the 2026-07-14
        # "+2" regression below).
        is_numeric = (value or "").lstrip().startswith(("+", "=", "-"))
        if is_numeric:
            empty_set = f'set formula of theCell to "={v.lstrip("+")}"\n'
            # The existing cell may hold a bare number with no leading "="
            # (e.g. a plain value-set "2", not a formula). Concatenating
            # "+2" onto that directly produces the TEXT "2+2" instead of a
            # formula, so it never computes (observed live 2026-07-14: a
            # Daily Dozen count cell silently stopped summing). Normalize
            # to a formula before appending.
            nonempty_set = (
                f'if f does not start with "=" then\n'
                f'      set formula of theCell to "=" & f & "{v}"\n'
                f'    else\n'
                f'      set formula of theCell to f & "{v}"\n'
                f'    end if\n'
            )
        else:
            # String value: strip leading ", " for empty cells, set as value not formula
            clean = v.lstrip(", ")
            empty_set = f'set value of theCell to "{clean}"\n'
            nonempty_set = f'set formula of theCell to f & "{v}"\n'
        script = (
            f'tell application "Microsoft Excel"\n'
            f'  set theCell to cell "{col}{row}" of sheet "{sheet}" of workbook "{WORKBOOK}"\n'
            f'  set f to formula of theCell\n'
            f'{_PRE_VALUE}'
            f'  if f = "" or f = "0" then\n'
            f'    {empty_set}'
            f'  else\n'
            f'    {nonempty_set}'
            f'  end if\n'
            f'{_RETURN_WITH_PRE}'
            f'end tell'
        )
    else:  # write
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            # A JSON number (0n minutes / HHMM / habit mark) must land as a
            # NUMBER on the fallback path too: 0分!E and the sub-1000 checks
            # compare 0n!AF numerically (same rule as the daemon's _as_setter).
            set_line = f'  set value of theCell to {value}\n'
        else:
            v = str(value or "").replace("\\", "\\\\").replace('"', '\\"')
            setter = "formula" if str(value or "").startswith("=") else "value"
            set_line = f'  set {setter} of theCell to "{v}"\n'
        script = (
            f'tell application "Microsoft Excel"\n'
            f'  set theCell to cell "{col}{row}" of sheet "{sheet}" of workbook "{WORKBOOK}"\n'
            f'{_PRE_VALUE}'
            f'{set_line}'
            f'{_RETURN_WITH_PRE}'
            f'end tell'
        )
    osa = f"osascript -e {shlex.quote(script)}"
    if op in ("append", "write"):
        # Excel events off for the write, so the Neon audit macro only logs
        # edits made in Excel itself (scripts/neon-osa-quiet.sh).
        osa = ('Q="$HOME/i446-monorepo/scripts/neon-osa-quiet.sh"; '
               f'if [ -x "$Q" ]; then "$Q" -e {shlex.quote(script)}; else {osa}; fi')
    r = subprocess.run(
        ["sh", "-c", osa] if IS_IX else ["ssh", DAEMON_HOST, osa],
        capture_output=True, text=True, timeout=45,
        stdin=subprocess.DEVNULL,
    )
    if r.returncode != 0:
        return {"ok": False, "error": r.stderr.strip(), "fallback": True}
    out, _, before = r.stdout.partition(_PRE_SEP)
    parts = out.strip().split("|", 1)
    val, formula = (parts + [""])[:2]
    if op in ("append", "write"):
        before = before.strip()
        if op == "append" and not _is_number(before):
            before = "0"    # an append onto an empty cell starts from 0
        _journal_fallback(op, sheet, col, row, date, value, formula, src, idem=idem,
                          before_value=before if _is_number(before) else None,
                          after_value=val if _is_number(val) else None)
    return {"ok": True, "row": row, "col": col, "value": val,
            "formula": formula, "fallback": True}
