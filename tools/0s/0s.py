#!/usr/bin/env python3
"""0s — daily social/reflection review.

A full-screen form (prompt_toolkit) that shows all questions at once so you can
fill them one after the next, then writes each answer to the matching column of
the REVIEWED DAY's row in the Neon `0s897` tab. 0s is accrual/retrospective: you
fill it the next day about the day before, so the reviewed day defaults to
YESTERDAY. The forward-looking "motivation" field is written to the FOLLOWING
day's row (today, by default) — it's the motivation you're setting for the day
after the one you're reviewing.

Column map (0s897 tab, one row per day; col B holds real dates shown as
yyyy.mm.dd, matched by value, never by display):
  E Title of the Day        K 霓虹 (num)      P ⌈ (num)   S proud of / others
  F Who did I notice        L 帮助 (num)      Q ⌊ (num)   T learnings / others
  G thankful for            M 身体 (num)      R x̄ (num)   V ⌈ (num)
  H biggest win             N Body Notes                  W ⌊ (num)
  I learning for tomorrow
  D motivation  -> written to TOMORROW's row (forward-looking)

Usage:
  python3 0s.py                 # interactive full-screen form, then writes Excel
  python3 0s.py --from-json F   # non-interactive: write answers from JSON file
  python3 0s.py --print-script  # print the daemon write plan for given --from-json, no write
  python3 0s.py [YYYY-MM-DD]    # review a specific day (default: yesterday)
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / "i446-monorepo/lib"))
from review_form_writer import BackgroundWriter, run_bounded  # noqa: E402
import state_paths  # noqa: E402  TASK_QUEUE: dtd's task cache
import dtd_hide  # noqa: E402  optimistic dtd row-hide (DTD_TASK_ID / DTD_HIDE_IDS_FILE)
import form_detach  # noqa: E402  header repaint request for the detached child
from neon import excel as neon_excel  # noqa: E402  excel-http daemon client (journaled writes)

DID_FAST = Path.home() / "i446-monorepo/tools/did/did-fast.py"
SHEET = "0s897"
# Recovery dump for answers that fail to reach Excel -- 0s had NO durability
# here before 2026-08-11 (an ix-osa hiccup meant an unhandled RuntimeError
# and the user's typed answers were just gone). Same shape as xk887's.
RECOVERY_DIR = Path.home() / ".cache/0s-recovery"
# --detach (dtd, 2026-10-26): the form exits right after Save and a detached
# child does the writes, logging here and reporting into dtd's header.
LOG = Path.home() / ".cache/0s-save.log"
_writer = BackgroundWriter(recovery_dir=RECOVERY_DIR)

# (key, label, column, target, kind)   kind: text | textml (multiline) | num
FIELDS = [
    ("title",        "Title of the Day",            "E", "today",    "text"),
    ("notice",       "Who did I notice",            "F", "today",    "text"),
    ("thankful",     "Gratitude of the moment",     "G", "today",    "textml"),
    ("win",          "Biggest win today",           "H", "today",    "textml"),
    ("learn",        "Learning for tomorrow",       "I", "today",    "text"),
    ("neon",         "霓虹",                         "K", "today",    "num"),
    ("help",         "帮助",                         "L", "today",    "num"),
    ("body",         "身体",                         "M", "today",    "num"),
    ("bodynotes",    "Body Notes",                  "N", "today",    "textml"),
    ("ceil1",        "⌈  ceiling",                  "P", "today",    "num"),
    ("floor1",       "⌊  floor",                    "Q", "today",    "num"),
    ("mean",         "x̄  mean",                     "R", "today",    "num"),
    ("proud_others", "Proud of (others)",           "S", "today",    "textml"),
    ("learn_others", "Learnings (others)",          "T", "today",    "textml"),
    ("ceil2",        "⌈  ceiling (others)",         "V", "today",    "num"),
    ("floor2",       "⌊  floor (others)",           "W", "today",    "num"),
    # NVC (JM 2026-12-04, replaces the daily "NVC (3) [3]" card): points, not a
    # 0s897 column -- did-fast writes them to the REVIEWED day's 0n!AO, which
    # 0分!X sums, so the credit lands on the day the NVC happened. Blank/0 = skip.
    ("nvc",          "NVC 分",                       None, None,      "num"),
    ("nvc_better",   "NVC · do better",             "AC", "today",    "textml"),
    ("motivation",   "Motivation (for today)",      "D", "tomorrow", "text"),
    # Not a neon column (col=None → never written to Excel). 1 marks 0l done via
    # did-fast; 0 or blank leaves it. Kept last so Enter/Tab on it saves.
    ("points_checked", "Points checked? (1 = mark 0l done)", None, None, "num"),
]


# hcbi readings the 0l review checks (JM 2026-12-06: "have /0l check for
# readings on caf and out, i.e. if nothing is in it should ask me"). A field
# appears in the form only when the reviewed day's cell is blank; an answer
# is written with the /caf and /out scripts (tools/ate), dated that day.
ATE = Path.home() / "i446-monorepo" / "tools" / "ate"
HCBI_READINGS = [
    # (answer key, form label, neon-cols hcbi header, script)
    ("caf", "caf 分 (blank)",          "caf", "caf.py"),
    ("out", "out: 10 / -1 (blank)",    "AI",  "out.py"),
]


def blank_readings(target: _dt.date, reader=None) -> list:
    """HCBI_READINGS whose cell on `target` is empty, as FIELDS rows. Read
    from the Neon book (tools/tg/neon_book_reads); when the book can't
    answer, ask for both rather than skip the check."""
    try:
        if reader is None:
            tg = str(Path.home() / "i446-monorepo" / "tools" / "tg")
            if tg not in sys.path:
                sys.path.append(tg)
            import neon_book_reads as reader
        from neon import cols as _cols
        letters = {k: _cols.col("hcbi", h) for k, _l, h, _s in HCBI_READINGS}
        rows = reader.date_rows("hcbi", [target], list(letters.values())) or {}
        vals = rows.get(target.isoformat())
    except Exception:
        vals = None
    out = []
    for k, label, _h, _s in HCBI_READINGS:
        v = None if vals is None else vals.get(letters[k])
        if vals is None or v is None or (isinstance(v, str) and not v.strip()):
            out.append((k, label, None, None, "num"))
    return out


def reading_cmds(answers: dict, target: _dt.date) -> list:
    """[(key, argv)] for the hcbi readings answered on the form."""
    cmds = []
    for k, _l, _h, script in HCBI_READINGS:
        v = (answers.get(k) or "").strip()
        if v and _is_num(v):
            cmds.append((k, ["/usr/bin/python3", str(ATE / script), "%s %d/%d" % (v, target.month, target.day)]))
    return cmds


# Coverage report above the form (JM 2026-12-08: "0l also runs a report on
# coverage - tasks -> time, time -> tasks, tasks -> ai notes / link"). The
# form never waits for it: a cached report shows at once, and a detached
# child (tools/0l/coverage.py, self-killed after COVERAGE_DEADLINE) refreshes
# the vault file, which a poller thread picks up. The child's output goes to
# /dev/null: dtd runs this form with stdout/stderr on its own tty. Any
# failure leaves a one-line note; it can never break the form.
COVERAGE = Path.home() / "i446-monorepo" / "tools" / "0l" / "coverage.py"
COVERAGE_DEADLINE = 60


def _coverage_mod():
    import importlib.util
    spec = importlib.util.spec_from_file_location("coverage_0l", COVERAGE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def start_coverage(target: _dt.date, on_change=lambda: None, spawn=None,
                   poll: float = 0.5) -> dict:
    """{"text": ...} the form's header reads; updated from a daemon thread,
    calling on_change() (the app's invalidate) after each update."""
    import threading
    import time as _time
    state = {"text": ""}
    if os.environ.get("COVERAGE_OFF"):
        return state
    try:
        cov = _coverage_mod()
        cached = cov.cached_summary(target)
        state["text"] = (cached[0] + "\n(cached %s, refreshing…)"
                         % _dt.datetime.fromtimestamp(cached[1]).strftime("%H:%M")
                         if cached else "coverage %s: computing…" % _mdy(target))
        t0 = _time.time()
        if spawn is None:
            def spawn():
                return subprocess.Popen(
                    [sys.executable, str(COVERAGE), target.isoformat(), "--summary",
                     "--deadline", str(COVERAGE_DEADLINE)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=True)
        proc = spawn()
    except Exception:  # noqa: BLE001
        state["text"] = "coverage unavailable"
        return state

    def _watch():
        try:
            while _time.time() - t0 < COVERAGE_DEADLINE + 5:
                got = cov.cached_summary(target)
                if got and got[1] >= t0 - 1:
                    state["text"] = got[0]
                    on_change()
                    return
                if proc.poll() is not None:
                    got = cov.cached_summary(target)
                    if got and got[1] >= t0 - 1:
                        state["text"] = got[0]
                    else:
                        state["text"] = (state["text"].replace("refreshing…", "refresh failed")
                                         if "refreshing" in state["text"] else "coverage unavailable")
                    on_change()
                    return
                _time.sleep(poll)
            state["text"] = "coverage timed out"
            on_change()
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_watch, daemon=True).start()
    return state


def _mdy(d: _dt.date) -> str:
    """Match col B's display format, e.g. 7/14/26 (no leading zeros, 2-digit year)."""
    return "%d/%d/%s" % (d.month, d.day, d.strftime("%y"))


def _parse_date(s: str) -> _dt.date:
    """Accepts YYYY-MM-DD (ISO), YYYY.MM.DD, or MM.DD.YYYY — the two dot-
    separated forms are disambiguated by which segment is 4 digits (the
    year), so there's no MM/DD ambiguity between them."""
    s = s.strip()
    parts = s.split(".")
    if len(parts) == 3:
        y, m, d = parts if len(parts[0]) == 4 else (parts[2], parts[0], parts[1])
        return _dt.date(int(y), int(m), int(d))
    return _dt.date.fromisoformat(s)


def _review_date(arg: str | None) -> _dt.date:
    """The day the survey is ABOUT. 0s is accrual/retrospective — filled the next
    day about the day before — so with no arg it defaults to YESTERDAY. The main
    fields land in this row; the forward-looking motivation lands in the next
    day's row (this date + 1)."""
    if arg:
        return _parse_date(arg)
    return _dt.date.today() - _dt.timedelta(days=1)


# A dated 0l catch-up card ("0l 11.16 (8) [20]", made by /1hcme for a day
# whose 0l was skipped, or by a defer) stands for the 0l habit on 11/16,
# i.e. the survey ABOUT 11/15 (JM 2026-11-19).
_DATED_0L_RE = re.compile(r"^\s*(?:😈\s*)?0l\s+(\d{1,2})\.(\d{1,2})(?=\s|$)", re.I)
LATE_0L_TIMEOUT = 420   # did-fast's dated-0l path runs 0n-backfill (up to ~330s)


def dated_card_review_date(today: _dt.date | None = None) -> _dt.date | None:
    """Opened from dtd on a dated 0l card (DTD_TASK_ID): the day that card's
    survey is about, the day before its stamp. None for the live 0l card, no
    dtd, or an unreadable cache; the caller then reviews yesterday as usual.
    Read from dtd's own task cache: no network before the form paints."""
    tid = os.environ.get("DTD_TASK_ID")
    if not tid:
        return None
    today = today or _dt.date.today()
    try:
        cache = json.loads(state_paths.TASK_QUEUE.read_text())
    except (OSError, ValueError):
        return None
    for bucket in cache.values():
        if not isinstance(bucket, list):
            continue
        for t in bucket:
            if not isinstance(t, dict) or str(t.get("id")) != str(tid):
                continue
            m = _DATED_0L_RE.match(t.get("content") or "")
            if not m:
                return None
            for year in (today.year, today.year - 1):
                try:
                    day = _dt.date(year, int(m.group(1)), int(m.group(2)))
                except ValueError:
                    return None
                if 0 < (today - day).days <= 90:
                    return day - _dt.timedelta(days=1)
            return None
    return None


def late_0l_args(target: _dt.date, today: _dt.date | None = None) -> list[str]:
    """did-fast arguments that mark 0l for a survey filled LATE. The habit day
    is the day after the reviewed one; when that is already past, did-fast's
    dated path marks that day's 0n row and credits today (and closes the
    dated card, by dtd's row id when there is one). [] = the normal run:
    plain `did-fast 0l` marks today."""
    today = today or _dt.date.today()
    habit_day = target + _dt.timedelta(days=1)
    if habit_day >= today:
        return []
    args = ["0l %d.%d" % (habit_day.month, habit_day.day)]
    if os.environ.get("DTD_TASK_ID"):
        args += ["--task-id", os.environ["DTD_TASK_ID"]]
    return args


def nvc_args(answers: dict, target: _dt.date) -> list[str]:
    """did-fast arguments that put the NVC 分 on the reviewed day's 0n row.
    --past-ok writes that date's cell with none of today's side effects; a
    target that is did-fast's today just runs the plain `/did nvc N` path,
    which is what the old card did. [] = nothing to write (blank, 0, junk)."""
    val = (answers.get("nvc") or "").strip()
    if not _is_num(val) or float(val) <= 0:
        return []
    n = float(val)
    n = int(n) if n == int(n) else n
    return ["nvc %s %d/%d" % (n, target.month, target.day), "--past-ok"]


def _is_num(s: str) -> bool:
    try:
        float(s)
        return True
    except (TypeError, ValueError):
        return False


def daemon_writes(answers: dict) -> tuple[list, list]:
    """(today_items, tomorrow_items) for excel.batch_write: numbers stay
    numbers, prose goes as mode "text" (never a formula, newlines kept)."""
    today, tomorrow = [], []
    for key, _label, col, tgt, kind in FIELDS:
        val = (answers.get(key) or "").strip()
        if not val or not col:
            continue
        if kind == "num":
            if not _is_num(val):
                continue
            item = {"col": col, "value": float(val)}
        else:
            item = {"col": col, "value": val, "mode": "text"}
        (tomorrow if tgt == "tomorrow" else today).append(item)
    return today, tomorrow


WRITE_CHUNK = 4


def _batch_write_retry(items: list, date: str, src: str) -> dict:
    r = neon_excel.batch_write(SHEET, items, date=date, src=src, fallback=False)
    if not r.get("ok") and not neon_excel.is_queued(r) and any(k in str(r.get("error", "")) for k in ("timeout", "excel_error")):
        r = neon_excel.batch_write(SHEET, items, date=date, src=src, fallback=False)
    return r


def write_answers(answers: dict, target: _dt.date) -> str:
    """Through the excel-http daemon only (Neon-off-Excel step 2c, 2026-10-19;
    no raw ix-osa script behind it since 2026-11-29): one /batch_write per
    row, M/D/YY so 0s897!B's two Januaries can't collide. A chunk the daemon
    queued (Excel not answering) is recorded and will land: that is a save.
    Any other failure raises and nothing is written another way. A missing
    next-day row (year end) is not fatal."""
    today, tomorrow = daemon_writes(answers)
    src = "0s %s" % target.isoformat()
    wrote, queued, rows = 0, 0, {}
    # In chunks, each retried once on a timeout (2026-10-26): a slow Excel
    # took 7-17s per few cells, so one 17-cell batch overran the daemon's
    # osascript limit and the whole save failed. Writes are plain sets, so a
    # retry after a timed-out chunk is harmless.
    for i in range(0, len(today), WRITE_CHUNK):
        chunk = today[i:i + WRITE_CHUNK]
        r = _batch_write_retry(chunk, _mdy(target), src)
        if neon_excel.is_queued(r):
            queued += len(chunk)
            continue
        if not r.get("ok") or r.get("fallback"):
            raise RuntimeError("0s897 write failed: %s" % (r.get("error") or r))
        wrote += len(r.get("results") or []); rows["todayRow"] = r.get("row")
    if tomorrow:
        r = _batch_write_retry(tomorrow, _mdy(target + _dt.timedelta(days=1)), src)
        if neon_excel.is_queued(r):
            queued += len(tomorrow)
        elif r.get("ok") and not r.get("fallback"):
            wrote += len(r.get("results") or []); rows["tomRow"] = r.get("row")
        elif "date_not_found" not in str(r.get("error", "")):
            raise RuntimeError("0s897 next-day write failed: %s" % (r.get("error") or r))
    if queued:
        return "QUEUED: wrote=%d queued=%d (recorded by excel-http; lands when Excel answers)" % (wrote, queued)
    return "OK: todayRow=%s tomRow=%s wrote=%d" % (rows.get("todayRow", 0), rows.get("tomRow", 0), wrote)


# ---------------------------------------------------------------------------
# Full-screen form (prompt_toolkit)
# ---------------------------------------------------------------------------
def run_form(target: _dt.date, extra: list | None = None) -> dict | None:
    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, ScrollablePane, VSplit, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style
    from prompt_toolkit.widgets import Frame, TextArea

    # blank hcbi readings go just before the last field (points_checked)
    if extra is None:
        extra = blank_readings(target)
    fields = FIELDS[:-1] + list(extra) + FIELDS[-1:]
    areas = {}
    rows = []
    for key, label, _col, _target, kind in fields:
        ml = kind == "textml"
        area = TextArea(multiline=ml, height=(3 if ml else 1), wrap_lines=True,
                        style="class:input", scrollbar=ml)
        areas[key] = (area, kind, label)
        tag = " #" if kind == "num" else ""
        lbl = Window(FormattedTextControl(label + tag), width=24, style="class:label",
                     dont_extend_width=True)
        rows.append(VSplit([lbl, Window(width=1, char=" "), area]))

    msg = {"text": ""}
    status = Window(FormattedTextControl(
        lambda: msg["text"] or "Enter/Tab next · Enter or Tab on last field saves · S-Tab back · ^S save · ^Q cancel"),
        height=1, style="class:status")

    body = HSplit(rows, padding=0)
    app_ref = {}
    cov = start_coverage(target, on_change=lambda: app_ref["app"].invalidate() if "app" in app_ref else None)
    header = Window(FormattedTextControl(lambda: cov["text"]), style="class:coverage",
                    height=lambda: (cov["text"].count("\n") + 1) if cov["text"] else 0)
    root = HSplit([header, Frame(ScrollablePane(body), title="0s · reviewing %s" % _mdy(target)), status])

    ordered = [(k, areas[k][0], areas[k][1]) for k, *_ in fields]  # (key, area, kind) in field order
    last_idx = len(ordered) - 1

    def _focused_idx(app):
        cc = app.layout.current_control
        for i, (_k, a, _kind) in enumerate(ordered):
            if a.control is cc:
                return i
        return None

    def _submit(app):
        bad = [lbl for _k, (a, kind, lbl) in areas.items()
               if kind == "num" and a.text.strip() and not _is_num(a.text.strip())]
        if bad:
            msg["text"] = "Not a number: " + ", ".join(bad)
            return
        app.exit(result="submit")

    kb = KeyBindings()

    @kb.add("tab", eager=True)
    def _(e):
        # Tab on the last field saves + exits; elsewhere it advances.
        if _focused_idx(e.app) == last_idx:
            _submit(e.app)
        else:
            e.app.layout.focus_next()

    @kb.add("s-tab", eager=True)
    def _(e):
        e.app.layout.focus_previous()

    @kb.add("enter", eager=True)
    def _(e):
        idx = _focused_idx(e.app)
        if idx is None:
            return
        kind = ordered[idx][2]
        if kind == "textml":
            e.current_buffer.insert_text("\n")   # multiline fields: newline
        elif idx == last_idx:
            _submit(e.app)                        # last field: save + exit
        else:
            e.app.layout.focus_next()             # single-line: next field

    @kb.add("escape")   # not eager: Opt+Backspace (ESC DEL) must reach backward-kill-word
    @kb.add("c-s")
    def _(e):
        _submit(e.app)

    @kb.add("c-q")
    @kb.add("c-c")
    def _(e):
        e.app.exit(result=None)

    style = Style([
        ("label", "fg:#7c7c7c"),
        ("input", "bg:#1b1b1b fg:#cfcfcf"),
        ("status", "bg:#111111 fg:#00e676"),
        ("frame.border", "fg:#333333"),
        ("coverage", "fg:#8a8a8a"),
    ])

    app = Application(layout=Layout(root, focused_element=areas[FIELDS[0][0]][0]),
                      key_bindings=kb, full_screen=True, style=style, mouse_support=True)
    app_ref["app"] = app
    app.timeoutlen = 0.05   # lone Esc fires after 50ms instead of the 1s chord wait
    if app.run() != "submit":
        return None
    return {k: a.text.strip() for k, (a, _kind, _lbl) in areas.items()}


def _hdr(msg: str) -> None:
    """Show `msg` in dtd's header line when launched from dtd (DTD_HDR_FILE)."""
    hdr = os.environ.get("DTD_HDR_FILE")
    if hdr:
        try:
            Path(hdr).write_text(msg + "\n")
        except OSError:
            pass
        # Nothing watches the header file: from the detached child, once the
        # form is gone, ask fzf to repaint so "saved" shows without a keypress
        # (2026-11-17). Never while the form owns the screen.
        _pp = form_detach.parent_pid()
        if _pp and not form_detach.pid_alive(_pp):
            form_detach.poke_dtd()


def detach(answers: dict, target: _dt.date) -> None:
    """Save in a detached child and return at once (user report 2026-10-26:
    "when I save 0s, can we do that in the background and get back to dtd
    faster? This time it either hung or took > 10 seconds"). The child is
    this script with --from-json; a failed write still lands in RECOVERY_DIR
    and the header says so."""
    import tempfile
    # points_checked=1 means the child will run did-fast 0l and close the 0l
    # card: hide its dtd row NOW, before the fork, so the list that comes back
    # after the form never shows it (2026-11-12 flash report). Unchecked
    # leaves the card open, so nothing is hidden.
    if (answers.get("points_checked") or "").strip() == "1":
        dtd_hide.hide_card()
    fd, name = tempfile.mkstemp(prefix="0s-answers-", suffix=".json")
    os.close(fd)
    Path(name).write_text(json.dumps(answers, ensure_ascii=False))
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "ab") as log:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), target.isoformat(),
                          "--from-json", name, "--unlink-json", "--report-hdr"],
                         stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True,
                         env=dict(os.environ, **{form_detach.ENV_PARENT: str(os.getpid())}))
    _hdr("0s saving in the background%s …"
         % (" (0l first)" if (answers.get("points_checked") or "").strip() == "1" else ""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("date", nargs="?",
                     help="YYYY-MM-DD, YYYY.MM.DD, or MM.DD.YYYY (default: yesterday)")
    ap.add_argument("--from-json", help="write answers from a JSON file instead of the form")
    ap.add_argument("--print-script", action="store_true", help="print the daemon write plan (JSON), do not write")
    ap.add_argument("--detach", action="store_true",
                    help="after the form, save in a detached child and exit at once (dtd)")
    ap.add_argument("--unlink-json", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--report-hdr", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    target = _review_date(args.date)  # default: yesterday (accrual/retrospective)
    if not args.date and not args.from_json:
        target = dated_card_review_date() or target   # Enter on a dated 0l card

    if args.from_json:
        answers = json.loads(Path(args.from_json).read_text())
        if args.unlink_json:
            Path(args.from_json).unlink(missing_ok=True)
    elif args.print_script:
        answers = {}  # empty demo
    else:
        answers = run_form(target)
        if answers is None:
            print("0s cancelled.")
            return 1

    if args.print_script:
        today, tomorrow = daemon_writes(answers)
        print(json.dumps({"sheet": SHEET,
                          "today": {"date": _mdy(target), "writes": today},
                          "tomorrow": {"date": _mdy(target + _dt.timedelta(days=1)), "writes": tomorrow}},
                         ensure_ascii=False, indent=2))
        return 0

    filled = sum(1 for k, _l, col, *_ in FIELDS if col and (answers.get(k) or "").strip())
    if (not filled and not answers.get("points_checked", "").strip() and not nvc_args(answers, target)
            and not reading_cmds(answers, target)):
        # Esc on an untouched form (opened by accident from dtd): no ssh
        # round trip, no "writing 0 fields" (2026-10-16).
        print("0s → nothing filled, nothing written.")
        return 0
    # The Excel write runs over ssh to Ix and can take many seconds; after the
    # full-screen form restores the shell, silence here reads as a frozen
    # terminal (user report 2026-07-25). Say what's happening, immediately.
    if args.detach and not args.from_json:
        detach(answers, target)
        print("0s → saving in the background (log: %s)" % LOG)
        return 0
    print("0s → writing %d fields to Neon %s (%s) …" % (filled, SHEET, target),
          flush=True)

    # "Points checked" is not a neon column: 1 marks 0l done via did-fast;
    # 0/blank leaves it alone. Queued BEFORE the 0s897 write (JM 2026-11-08:
    # the 0l card sat in dtd ~10s behind the 17-cell batch, so it looked
    # like 0l still needed doing). Same background writer as the Neon write
    # below (serialized, not concurrent, per JM 2026-08-11 — both
    # ultimately touch the same open workbook, just via different paths
    # (raw AppleScript here vs. did-fast's daemon-routed writes), so true
    # parallelism between them isn't proven race-safe).
    if (answers.get("points_checked") or "").strip() == "1":
        print("0s → marking 0l done …", flush=True)

        def _mark_0l():
            # 0l's did-fast path does two sequential Excel round-trips (0n
            # write + 0l-completion-time write, ~30s+15s budget) plus a
            # Todoist search/close — 60s left too little margin and was
            # timing out (2026-08-04 bug report). Bumping THIS timeout to 120
            # wasn't enough on its own (2026-08-11 bug report): did-fast.py
            # also self-kills via a 60s SIGALRM watchdog (DIDFAST_WATCHDOG_SECS,
            # os._exit(124)) meant to stop a hung dtd worker from wedging —
            # that internal ceiling still cut 0l off before it finished, so
            # stdout came back empty. Override it to match this call's budget.
            env = dict(os.environ, DIDFAST_WATCHDOG_SECS="110")
            late = late_0l_args(target)   # [] unless the survey is for an older day
            try:
                if late:
                    proc = run_bounded(["/usr/bin/python3", str(DID_FAST), *late],
                                       timeout=LATE_0L_TIMEOUT,
                                       env=dict(env, DIDFAST_WATCHDOG_SECS=str(LATE_0L_TIMEOUT - 10)))
                else:
                    proc = run_bounded(["/usr/bin/python3", str(DID_FAST), "0l"],
                                       timeout=120, env=env)
            except BaseException:
                # Timeout (run_bounded raises TimeoutExpired -- the historical
                # 0l failure, 2026-08-04/11) or any other blow-up: the card is
                # still open, so put its dtd row back before re-raising.
                dtd_hide.unhide_card()
                raise
            if not dtd_hide.did_fast_closed(proc.stdout):
                # 0n may still have been written (checked below); the Todoist
                # card was not closed, so it must come back in dtd.
                dtd_hide.unhide_card()
            # did-fast always exits 0 and reports per-write ok/error in its
            # JSON stdout — a clean subprocess return does NOT mean the 0n
            # write actually succeeded, so it must be checked explicitly
            # rather than assumed from the absence of an exception.
            wrote_ok = False
            try:
                on_write = json.loads(proc.stdout).get("0n_write") or {}
                wrote_ok = bool(on_write.get("ok"))
                fail_reason = on_write.get("error")
            except (json.JSONDecodeError, AttributeError):
                fail_reason = (proc.stderr or proc.stdout or "unknown").strip()[:200]
            if wrote_ok:
                if args.report_hdr:
                    _hdr("0s → 0l ✓ · saving answers …")
                return "0l marked done"
            dtd_hide.unhide_card()
            raise RuntimeError(fail_reason)

        _writer.queue(_mark_0l, tag="0l")

    nvc = nvc_args(answers, target)
    if nvc:
        def _mark_nvc():
            proc = run_bounded(["/usr/bin/python3", str(DID_FAST), *nvc], timeout=120,
                               env=dict(os.environ, DIDFAST_WATCHDOG_SECS="110"))
            try:
                on_write = json.loads(proc.stdout).get("0n_write") or {}
            except (json.JSONDecodeError, AttributeError):
                raise RuntimeError((proc.stderr or proc.stdout or "unknown").strip()[:200])
            if not on_write.get("ok"):
                raise RuntimeError(on_write.get("error") or "nvc 0n write failed")
            return "NVC %s → 0n %s" % (nvc[0].split()[1], _mdy(target))

        _writer.queue(_mark_nvc, tag="nvc")

    for key, argv in reading_cmds(answers, target):
        def _reading(argv=argv, key=key):
            proc = run_bounded(argv, timeout=120)
            line = (proc.stdout or "").strip().splitlines()[-1:] or [(proc.stderr or "no output").strip()[:200]]
            if proc.returncode != 0:
                raise RuntimeError(line[0])
            return line[0]

        _writer.queue(_reading, tag=key)

    def _write_neon():
        return write_answers(answers, target)

    # Re-reads RECOVERY_DIR each call (rather than trusting whatever _writer
    # was constructed with) so tests that monkeypatch it after module load
    # still take effect — same reasoning as xk887-survey.py's queue_write.
    _writer.recovery_dir = RECOVERY_DIR
    _writer.queue(_write_neon, tag=SHEET, recovery_payload=answers)

    all_ok = _writer.drain()
    if args.report_hdr:
        failed = [(t, rec) for t, ok, _m, rec in _writer.last_results if not ok]
        _hdr("0s ✓ saved %s" % target if not failed else
             "0s ✗ save FAILED (%s)%s" % (", ".join(t for t, _ in failed),
                                          "".join(" answers in %s" % r for _, r in failed if r)))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
