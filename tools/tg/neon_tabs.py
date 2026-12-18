#!/usr/bin/env python3
"""neon_tabs: janus's Neon tabs, minus prompt_toolkit.

2026-11-21, "neon frontend -> CLI". Tab 0 is janus's own timeline; tabs 1..N
are the Neon sheets in the snapshot neon_grid.py writes. This module owns the
tab state (which tab, each sheet's scroll position, persisted so a janus
self-restart comes back where it was), decides when the snapshot needs a
rebuild, and turns a sheet into formatted-text fragments for a pane of a given
size: a tab strip, the pinned header rows, a window of body rows with the
frozen columns on the left, and a status line.

2026-11-25, "2-3 lines per day": a sheet wider than the pane is not scrolled
sideways any more. Each row (a day, a week) wraps onto up to WRAP_LINES lines
that use the whole pane width, the header wrapping the same way above it; what
still does not fit is a further PAGE of columns (left/right).

2026-11-26: hcbi opens with the current week (hcb / hcbp sums, a headerless
Daily Dozen block with its sums, each day's meals) above the full log, which
keeps one line a day there (ONE_LINE) and pages sideways.

janus.py holds the glue (key bindings, the render_all branch, the ticker).
Everything here is plain data in / plain tuples out, so tests need no tty.
"""
from __future__ import annotations

import datetime as dt
import math
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import neon_grid  # noqa: E402

STATE_FILE = Path.home() / ".cache" / "janus" / "neon-tab.json"
HOME_TAB = "janus"
REBUILD_MIN_S = 90          # never rebuild more often than this
REMOTE_EVERY_S = 45         # off Ix: refetch the snapshot from Ix this often while a Neon tab shows
REMOTE_HOST = os.environ.get("IX_HOST", "ix")
REMOTE_CMD = "/usr/bin/python3 ~/i446-monorepo/tools/tg/neon_grid.py emit"


def on_ix() -> bool:
    """This process runs on Ix, the one Mac whose workbook, ledger and book
    are current (same test as did-fast's _on_ix)."""
    import socket
    host = socket.gethostname().lower()
    return host in ("ix", "ix.local") or host.startswith("ix.") or "mac-mini" in host

BUILD_TIMEOUT_S = 120
WRITE_MARGIN_S = 30         # ledger writes this long before the save still overlay (a save in flight)
TODAY_FROM_BOTTOM = 3       # a sheet opens with today's row this far above the last line
# The daily sheets open with two weeks of room under today (JM 2026-12-03:
# "show the current day about 14 rows from the bottom (and that's how it should
# look for hcbi, and 0分").
TODAY_FROM_BOTTOM_BY = {"0n": 14, "hcbi": 14, "0分": 14}


def from_bottom(name: str, body_h: int | None = None) -> int:
    """Rows kept under today when sheet `name` opens; in a pane too short for
    that, at most two thirds of it, so the days just before today still show."""
    n = TODAY_FROM_BOTTOM_BY.get(name, TODAY_FROM_BOTTOM)
    return n if body_h is None else min(n, max(0, body_h * 2 // 3))
WRAP_LINES = 3              # lines one row may wrap onto; columns past that are the next page (←/→)
TODAY_STYLE = "bg:#c3fc0d #000000 bold"     # today's date cell (janus's NEON_ACCENT)
DATE_STYLE = "#bcbcbc"      # every frozen (week / date) body cell: one colour down the gutter, no fills, no
                            # stripes (JM 2026-11-25: "keep the colors constant ... so I don't get a headache")
ZEBRA_BG = "#262626"        # every other wrapped row, so a 3-line day reads as one block
# A row's second and third lines hang under the frozen columns, leaving the
# date column a clear gutter to scan down (JM 2026-11-25, 0n: "everything is
# indented after the first line so I can navigate", then "on 0s897 and hcbi
# etc also"). Costs that width per line. Not on the lists whose frozen columns
# are a long task label rather than a date.
FLUSH = {"2n", "3n", "4n"}
# One line a day, the rest of the columns on further pages (JM 2026-11-26, hcbi:
# "each day can have a row and I'm willing to scroll for it").
ONE_LINE = {"hcbi"}
# Tab strip labels that differ from the sheet name (JM 2026-12-04: "for hcbi in
# janus ... rename to hcb"). Display only: the sheet, snapshot and saved tab
# state keep the workbook's name.
TAB_LABEL = {"hcbi": "hcb"}
# Columns the log grid leaves out (JM 2026-12-07, hcbi: "in the main section,
# let's hide the hcb columns, as well as the food, ∑ c columns": food X, hcbp
# Y, hcbp≤315 Z, ∑c AA, hcbc AB, hcbp AC). The grid only: the hcbi panel above
# it still reads them from the snapshot.
HIDE_COLS = {"hcbi": frozenset({"X", "Y", "Z", "AA", "AB", "AC"})}
# Fixed lines instead of greedy wrapping (JM 2026-11-29, 0分: "1: 分 / block
# 2: 分 / category, and then they are both indented past the 分 sum for the
# day, which will fill both lines with its color"). `span` columns open every
# line; a column already drawn earlier on the page keeps its fill but not its
# text, so the Σ reads as one cell two lines tall.
LINE_GROUPS = {"0分": {"span": ("D",), "lines": (("G", "O"), ("P", "Y"))}}
# Missing-habits view (JM 2026-11-30, 0n: "it's the ones I didn't do that are
# most important, so maybe just show a list of habits that weren't complete for
# that day", then "there are the ones (hcmp, xk87) that are the amount that
# I've done ... we should put the number, then there are the others which is
# whether I did the habit or not, that is the list"). Each day: its date, the
# amount habits (AMOUNT_FROM .. LAST_HABIT) as aligned numbers under a one-line
# header, then a chip per did-or-didn't habit still blank or 0, each in the fill
# Neon gives that habit. The habits run from the first column after the date to
# LAST_HABIT, minus NOT_HABITS; hidden ones (词汇, qft) count too. Today opens
# on the first line with FUTURE_DAYS of open rows after it.
# 2026-11-30 later: 问学 is out (unused); cpap is a 0-3 rating recorded every
# day (its number shows, 0 included, and a blank day lists it as missing); i444
# is a number too and sits at the start of a day's second line.
MISSING = {"0n", "1n"}
# 1n the same way, one row per week (JM 2026-12-04: "make the 1n more like the
# 0n - for habits that record an amount leave it in, otherwise just show me
# habits that are not done for a week"; the location column A goes, which the
# missing layout already leaves out). Its amount columns are the minute-priced
# ones -- "/m" in the sheet's rate row (B = "[]") -- plus kids nature, which has
# held minutes since 2026-10. The Target and rate rows are header rows
# (neon_grid's 1n split, header_rows 5). No delayed-habit hiding and no 1n card
# chips: those are 0n's (a card due Saturday is not "delayed" this week).
# "floors": amount habits that count as not done below a weekly minimum: the
# long-session bonus 分 (JM 2026-12-05: "if it's below 15 that means it wasn't
# done for the week"), so they also list as an undone chip; 2n1 uses the same
# 15. "prefix": dropped from chip labels, since every 1n habit starts "1 " and
# the doubled spaces read as gaps between chips (JM 2026-12-05: "reduce the
# whitespace between the undone habit tags").
WEEKLY_SPEC = {"last": "1 kids nature", "amount_rate": "/m", "amounts": ("1 kids nature",),
               "not_habits": {"", "∑", "avg"}, "future": 2, "width": 4, "queue": False,
               "floors": {"长o314": 15, "长冥想": 15}, "prefix": "1 ", "due_row": "Day of Week"}
# "due_row": the header row (frozen label) holding each habit's due weekday,
# 1=Sunday .. 7=Saturday. The current week leaves out the habits not due yet
# (JM 2026-12-10: "1n in 12.2 that are not due yet ... shouldn't show up in
# the 'not done' habits yet"); they still block "all done", like 0n's delayed.
LAST_HABIT = "其他人"
AMOUNT_FROM = "xk20"
RATINGS = ("cpap",)
NUMBERS = ("cpap", "i444", "hiit", "新闻")  # did-or-didn't columns that show their number instead (minutes)
# The xk87 amounts (kid / couple time, NVC) always take the column's own orange,
# a different shade each (JM 2026-11-30, then 2026-12-03: "for each of the xk87
# fields, let's make it a different shade of orange"); a 0 or blank day stays
# black ("if the val is 0 we can leave it as black"). xk20/22/26/88 are janus's
# KID_TAG_COLORS and PROJECT_COLORS["xk88"].
XK_FILL = {"xk20": "#ff9100", "xk22": "#ffab40", "xk26": "#ffcc80", "xk88": "#e65100", "NVC": "#bf360c",
           "ontime": "#ffb74d"}
# No whitespace between the number columns (JM 2026-12-03: "tighten it further.
# no whitespace, CPAP should be 1 char. no whitespace in the hcmp cats"): a
# column is as wide as its widest recent value and no wider. What keeps two
# full-width neighbours apart is their fill, so a cell Neon leaves unfilled or
# grey takes the first of these pairs in an even number column and the second
# in an odd one.
NEUTRAL_FILL = {None: (None, "#3a3a3a"), "#d9d9d9": ("#d9d9d9", "#a6a6a6"), "#bfbfbf": ("#d9d9d9", "#a6a6a6")}
HEADER_LINES = 3            # number-column names stagger over this many lines
SECOND_ROW = ()            # i444 moved into the numbers (JM 2026-11-30: "i444 should be a header")
NOT_HABITS = {"N color", "⎣∀clr", "#", "", "问学", "词汇", "qft"}   # 问学, 词汇, qft: not shown (JM 2026-11-30)
MISSING_STYLE = "bg:#ffffff #000000"        # a habit with no fill on record
ALL_DONE_STYLE = "#5faf5f"
# A missing habit's chip: its code, no padding, a plain space between chips (JM
# 2026-11-30: "let's try and shorten them, and put them on the same row - like
# 2h rather than 2nd hci"). Habits not listed show their header name.
SHORT = {"睡觉": "睡", "wake up": "wak", "i447": "447", "charge": "chg", "i446": "446", "tmrw": "tmr",
         "2nd hci": "2h", "1st hci": "1h", "小洗": "小", "大洗": "大", "ibx s897": "ibs", "night hcmc": "nhc", "₦156": "156",
         "stats i9": "st9", "notes": "nts", "ibx i9": "ib9", "teams": "tms", "slack i9": "sl9",
         "slack m5x2": "slm", "ibx m5x2": "ibm", "m5x2 stats": "stm", "早餐": "早", "cpap": "cp"}
MISSING_LINES = 3           # lines one day may wrap onto; the rest is "+N"
FUTURE_DAYS = 14


def _spec(sh: dict) -> dict:
    """The missing-view settings of sheet sh: 0n's constants, or WEEKLY_SPEC."""
    if sh.get("name") == "1n":
        return WEEKLY_SPEC
    return {"last": LAST_HABIT, "amount_from": AMOUNT_FROM, "numbers": NUMBERS, "ratings": RATINGS,
            "second": SECOND_ROW, "not_habits": NOT_HABITS, "future": FUTURE_DAYS, "width": 3, "queue": True}
FILL_DAYS = 60             # habit fills are read from this many recent days
_GREYS = {"#d9d9d9", "#bfbfbf", "#7f7f7f", "#808080", "#000000", "#ffffff", "#222222"}
# One line a day when the pane is wide enough (JM 2026-11-30, 0分: "if you
# stagger the titles ... you can get it all to fit on one line"): every column
# as wide as its widest value near today (capped), a one-cell gap, and the
# titles staggered over as few header lines as keep them apart. A narrower
# pane keeps the LINE_GROUPS layout.
STAGGER = {"0分": {"cap": 4, "caps": {"D": 4}, "needs": ("D", "G", "Y")}}
STAGGER_ROWS = (60, 15)     # rows before / after today whose values set the widths
STRIP_STYLE = "bg:#303030 #9a9a9a"
STATUS_STYLE = "#8a8a8a"


class Tabs:
    def __init__(self, state_file: Path | None = None, grid_file: Path | None = None,
                 src: Path | None = None, remote: bool | None = None):
        # Off Ix the local workbook is somebody's OneDrive copy (Straylight's
        # stopped syncing on 2026-10-12 and the tabs showed zeros from then
        # on): the snapshot is fetched from Ix instead, never built here.
        # Explicit files (tests, tools) and pytest always stay local.
        if remote is None:
            env = os.environ.get("NEON_GRID_REMOTE", "")
            if env in ("0", "1"):
                remote = env == "1"
            else:
                remote = (grid_file is None and src is None and not on_ix()
                          and not os.environ.get("PYTEST_CURRENT_TEST"))
        self.remote = remote
        self.state_file = state_file or STATE_FILE
        self.grid_file = grid_file or neon_grid.OUT
        self.src = src or neon_grid.SRC
        self.tab = 0                    # 0 = janus timeline, i = sheets[i-1]
        self.scroll: dict = {}          # sheet name -> [top body row, page of columns]
        self.cols = 80                  # pane width last rendered / asked about (wrapping depends on it)
        self.snap: dict | None = None
        self.snap_mtime = 0.0
        self.building = False
        self.last_build = 0.0           # monotonic, when a build last STARTED
        self.built_src_mtime = 0.0      # workbook mtime the last finished build saw
        self.error = ""
        self._memo: tuple | None = None
        # {sheet name: callable() -> ({col letter: value}, "HH:MM:SS" | None)}:
        # a fresher source for a sheet's today row than the saved workbook
        # (janus wires 0分 to the Neon ledger). Applied after every snapshot
        # load and on refresh_live(); the status line names it.
        self.live_sources: dict = {}
        self.live_through: dict = {}
        # callable(since_epoch) -> {(sheet, excel row, col): (value, "…THH:MM:SS")}:
        # the cell writes journaled since the workbook was saved (janus wires
        # the Neon ledger). Every sheet WITHOUT a live source gets its today
        # (or this-week) row repainted from it, so a write shows within a tick
        # instead of after Excel's next save plus a rebuild. Formula cells that
        # depend on the written cell still wait for the save.
        self.write_source = None
        self.write_through: dict = {}
        # callable(sheet name, excel row, [column letters]) -> ({col: value}, "HH:MM:SS" | None):
        # the WHOLE live row as the Neon book computes it (seed + ledger writes,
        # formulas re-evaluated, so a total that depends on a written cell moves
        # too). When it answers for a sheet, it replaces both sources above for
        # that sheet; (None, None) falls back to them.
        self.row_source = None
        self.book_through: dict = {}
        # {sheet name: (snapshot mtime, book "through")} when the rows around
        # today were last repainted from row_source: once per snapshot and per
        # book write, not on every tick
        self._others_at: dict = {}
        # callable(habit name) -> bool: the habit is delayed (its card pushed
        # past today, or snoozed in dtd to later today), so 0n's today row
        # does not list it as missing, the same as janus's habit strip (JM
        # 2026-12-03). Past days are never asked about.
        self.hide_today = None
        # callable() -> {"M/D": [(label, style), ...]}: extra chips for a day's
        # queue; janus wires the open weekly (1n) cards by due date (JM
        # 2026-12-03: "add the 1n tasks that were due that day if they are not
        # complete"). Days after today never show them.
        self.day_chips = None
        self._restore()

    # --- state ---------------------------------------------------------------
    def sheets(self) -> list:
        return (self.snap or {}).get("sheets") or []

    def names(self) -> list:
        return [HOME_TAB] + [s["name"] for s in self.sheets()]

    def sheet(self) -> dict | None:
        sh = self.sheets()
        return sh[self.tab - 1] if 1 <= self.tab <= len(sh) else None

    def _restore(self) -> None:
        try:
            d = json.loads(self.state_file.read_text())
            self.scroll = {k: [None if v[0] is None or k in MISSING else int(v[0]), int(v[1])]
                           for k, v in (d.get("scroll") or {}).items()}
            self._want = d.get("tab_name") or HOME_TAB
        except (OSError, ValueError, TypeError, IndexError):
            self._want = HOME_TAB
        self.load()
        names = self.names()
        self.tab = names.index(self._want) if self._want in names else 0

    def save(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"tab_name": self.names()[self.tab] if self.tab < len(self.names()) else HOME_TAB,
                                       "scroll": self.scroll}, ensure_ascii=False))
            os.replace(tmp, self.state_file)
        except OSError:
            pass

    def load(self) -> bool:
        """(Re)read the snapshot if the file changed. Keeps the current tab on
        the same SHEET when the sheet list changes under it."""
        try:
            m = self.grid_file.stat().st_mtime
        except OSError:
            return False
        if self.snap is not None and m == self.snap_mtime:
            return False
        snap = neon_grid.load_snapshot(self.grid_file)
        if snap is None:
            return False
        current = self.names()[self.tab] if self.snap is not None and self.tab < len(self.names()) else None
        _tidy_hcbi(snap)
        self.snap, self.snap_mtime, self._memo = snap, m, None
        if current is not None:
            names = self.names()
            self.tab = names.index(current) if current in names else 0
        self.refresh_live()
        return True

    def refresh_live(self) -> bool:
        """Repaint each sheet's today row from its live source. Cheap (a local
        sqlite read for the ledger); a source that fails or has nothing leaves
        the workbook's own values in place. True when something changed."""
        if (self.snap or {}).get("host"):
            # fetched from Ix with the book's rows already painted there: this
            # host has no ledger worth overlaying (at best a stale copy)
            book = dict((self.snap or {}).get("book") or {})
            if book == self.book_through and not self.live_through and not self.write_through:
                return False
            self.book_through, self.live_through, self.write_through = book, {}, {}
            self._memo = None
            return True
        if not self._current_day():
            return False                # yesterday's snapshot: its "today" row is the wrong row
        changed = False
        writes = {}
        if self.write_source is not None:
            try:
                writes = self.write_source((self.snap or {}).get("src_mtime", 0) - WRITE_MARGIN_S) or {}
            except Exception:
                writes = {}
        for sh in self.sheets():
            if self._book_row(sh):
                changed = True
            if sh["name"] in self.book_through:
                continue
            fn = self.live_sources.get(_source(sh))
            if fn is None:
                row = (sh.get("live") or {}).get("excel_row")
                mine = {k[2]: v for k, v in writes.items() if k[0] == _source(sh) and k[1] == row}
                through = max((str(v[1])[11:19] for v in mine.values()), default="") or None
                if mine and neon_grid.overlay(sh, {c: v[0] for c, v in mine.items()}, zeros=True):
                    changed = True
                if self.write_through.get(sh["name"]) != through:
                    changed = True
                    if through:
                        self.write_through[sh["name"]] = through
                    else:
                        self.write_through.pop(sh["name"], None)
                continue
            try:
                values, through = fn()
            except Exception:
                values, through = None, None
            if not values:
                if self.live_through.pop(sh["name"], None) is not None:
                    changed = True
                continue
            if neon_grid.overlay(sh, values) or self.live_through.get(sh["name"]) != through:
                changed = True
            self.live_through[sh["name"]] = through
        if changed:
            self._memo = None
        return changed

    def _book_row(self, sh: dict) -> bool:
        """Repaint `sh`'s live row from row_source. True when the grid or its
        status changed; the sheet is in book_through while the book answers."""
        live = sh.get("live") or {}
        values, through = None, None
        if self.row_source is not None and live.get("excel_row"):
            try:
                values, through = self.row_source(_source(sh), live["excel_row"], list(sh["cols"]))
            except Exception:
                values, through = None, None
        if values is None:
            return self.book_through.pop(sh["name"], None) is not None
        row = sh["rows"][live["row"]]
        # a blank stays out unless the grid shows something there (a cleared cell)
        paint = {c: v for c, v in values.items()
                 if c in sh["cols"] and not (v == "" and row[sh["cols"].index(c)][0] == "")}
        changed = bool(paint and neon_grid.overlay(sh, paint, zeros=True))
        through = through or ""
        at = (self.snap_mtime, through)
        if self._others_at.get(sh["name"]) != at:
            # a write to another day (or one that moves another day's cells)
            self._others_at[sh["name"]] = at
            if neon_grid.repaint_others(sh, self.row_source):
                changed = True
        if self.book_through.get(sh["name"]) != through:
            self.book_through[sh["name"]] = through
            changed = True
        return changed

    def _current_day(self) -> bool:
        """The snapshot was built for today (older snapshots carry no day)."""
        day = (self.snap or {}).get("day")
        if day is None or day == dt.date.today().isoformat():
            return True
        # a snapshot Ix emitted moments ago is current even if the two clocks
        # sit on either side of midnight
        return time.time() - ((self.snap or {}).get("emitted") or 0) < 2 * REMOTE_EVERY_S

    def select(self, i: int) -> None:
        n = len(self.names())
        self.tab = i if 0 <= i < n else 0
        sh = self.sheet()
        if sh is not None and sh["name"] in self.scroll:
            # entering a tab lands on today's row again (a position scrolled to weeks
            # ago must not be what "today" looks like); the column scroll is kept
            self.scroll[sh["name"]][0] = None
        self.save()

    def next(self, step: int = 1) -> None:
        self.select((self.tab + step) % max(1, len(self.names())))

    # --- rebuilds ------------------------------------------------------------
    def needs_build(self, now: float | None = None) -> bool:
        """Only while a Neon tab is showing (or nothing has ever been built):
        the workbook moved on since the last build (or the snapshot is from
        another day), and the last build is not too recent. Excel's forced save bumps the mtime every ~2 minutes, so
        this is at most one ~2 s subprocess per REBUILD_MIN_S."""
        now = time.monotonic() if now is None else now
        if self.remote:
            if self.building or (self.last_build and now - self.last_build < REMOTE_EVERY_S):
                return False
            return self.snap is None or not (self.snap or {}).get("host") or self.tab != 0
        if self.building or (self.last_build and now - self.last_build < REBUILD_MIN_S):
            return False
        try:
            src_m = self.src.stat().st_mtime
        except OSError:
            return False
        if self.snap is None:
            return True
        return self.tab != 0 and (src_m > self.built_src_mtime or not self._current_day())

    def build(self, run=subprocess.run) -> None:
        """Blocking: run neon_grid.py build in a subprocess, then reload.
        Call from a worker thread."""
        if self.remote:
            return self._fetch(run)
        self.building, self.last_build = True, time.monotonic()
        try:
            src_m = self.src.stat().st_mtime
            r = run([sys.executable, str(HERE / "neon_grid.py"), "build", "--src", str(self.src),
                     "--out", str(self.grid_file)], capture_output=True, text=True,
                    timeout=BUILD_TIMEOUT_S, stdin=subprocess.DEVNULL)
            if r.returncode == 0:
                self.error, self.built_src_mtime = "", src_m
                self.load()
            else:
                self.error = (r.stderr or r.stdout or "build failed").strip().splitlines()[-1][:200]
        except Exception as e:                      # timeout, missing file, …
            self.error = "%s: %s" % (type(e).__name__, str(e)[:160])
        finally:
            self.building = False
            self._memo = None

    def _fetch(self, run=subprocess.run) -> None:
        """Remote mode's build: ask Ix for its snapshot (neon_grid.py emit)
        and keep it as this host's grid file. A failure leaves the last
        fetched snapshot on screen with the reason in the status line."""
        self.building, self.last_build = True, time.monotonic()
        try:
            r = run(["ssh", "-C", "-o", "ConnectTimeout=3", "-o", "BatchMode=yes",
                     "-o", "StrictHostKeyChecking=accept-new", REMOTE_HOST, REMOTE_CMD],
                    capture_output=True, text=True, timeout=BUILD_TIMEOUT_S, stdin=subprocess.DEVNULL)
            if r.returncode != 0:
                tail = (r.stderr or r.stdout or "").strip().splitlines()
                self.error = "ix: " + (tail[-1][:160] if tail else "ssh exit %d" % r.returncode)
                return
            snap = json.loads(r.stdout)
            if not isinstance(snap, dict) or snap.get("version") != neon_grid.VERSION or not snap.get("host"):
                self.error = "ix sent snapshot v%s, this janus reads v%s" % (
                    snap.get("version") if isinstance(snap, dict) else "?", neon_grid.VERSION)
                return
            self.grid_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.grid_file.with_suffix(".fetch.%d.tmp" % os.getpid())
            tmp.write_text(r.stdout, encoding="utf-8")
            os.replace(tmp, self.grid_file)
            self.error = ""
            self.load()
        except Exception as e:                      # timeout, bad JSON, no ssh, …
            self.error = "ix: %s: %s" % (type(e).__name__, str(e)[:140])
        finally:
            self.building = False
            self._memo = None

    # --- scrolling -----------------------------------------------------------
    def _body(self, sh: dict) -> int:
        if sh["name"] in MISSING and sh.get("today_row") is not None:
            end = min(len(sh["rows"]), sh["today_row"] + 1 + _spec(sh)["future"])
            return max(0, end - sh["header_rows"])                       # two weeks of open space after today
        return max(0, len(sh["rows"]) - sh["header_rows"])

    def _pos(self, sh: dict, body_h: int) -> list:
        pos = self.scroll.get(sh["name"])
        if pos is None or pos[0] is None:
            top = 0
            if sh.get("today_row") is not None:
                top = sh["today_row"] - sh["header_rows"] - max(0, body_h - 1 - from_bottom(sh["name"], body_h))
                if sh["name"] in MISSING:
                    # a day takes as many lines as its chips need, so count
                    # lines back from today until the room above it is used
                    first, used = sh["today_row"], _day_lines(sh, sh["today_row"], self.cols)
                    budget = body_h - from_bottom(sh["name"], body_h)
                    while first > sh["header_rows"]:
                        need = _day_lines(sh, first - 1, self.cols)
                        if used + need > budget:
                            break
                        first, used = first - 1, used + need
                    top = first - sh["header_rows"]
            pos = self.scroll[sh["name"]] = [top, pos[1] if pos else 0]
        hi = max(0, self._body(sh) - body_h)
        if sh["name"] in MISSING and sh.get("today_row") is not None:
            hi = max(hi, sh["today_row"] - sh["header_rows"])       # today may open on the first line
        pos[0] = max(0, min(pos[0], hi))
        pos[1] = max(0, min(pos[1], len(_pages(sh, self.cols)) - 1))
        return pos

    def move(self, drow: int = 0, dcol: int = 0, body_h: int = 20) -> None:
        """`drow` rows down; `dcol` PAGES of columns right (a page is what
        WRAP_LINES lines hold at this pane width)."""
        sh = self.sheet()
        if sh is None:
            return
        pos = self._pos(sh, body_h)
        pos[0] += drow
        pos[1] += dcol
        self._pos(sh, body_h)
        self.save()

    def home(self, body_h: int = 20) -> None:
        """Back to today's row (and the first page of columns)."""
        sh = self.sheet()
        if sh is None:
            return
        self.scroll.pop(sh["name"], None)
        self._pos(sh, body_h)
        self.save()

    def end(self, body_h: int = 20) -> None:
        sh = self.sheet()
        if sh is not None:
            self._pos(sh, body_h)[0] = self._body(sh)
            self._pos(sh, body_h)
            self.save()

    # --- rendering -----------------------------------------------------------
    def _layout(self, sh: dict, cols: int, lines: int) -> tuple:
        """(pages, lines per row, panel fragments-by-line, body rows that fit).
        The lines per row are the same on every page of columns (the widest
        page's), so paging sideways never changes how many rows fit."""
        if sh["name"] in MISSING:
            return [[[]]], 1, [], max(1, lines - 2 - HEADER_LINES)   # a day takes only the lines it needs
        st = _staggered(sh, cols)
        if st:
            return [[list(range(len(sh["cols"])))]], 1, [], max(1, lines - 2 - len(st[1]))
        pages = _pages(sh, cols)
        per = max(len(p) for p in pages)
        fixed = 2 + sh["header_rows"] * per                 # strip + status line + pinned header
        panel = hcbi_panel(sh, cols) if sh["name"] == "hcbi" else []
        if panel and lines - fixed - len(panel) < HCBI_GRID_MIN * per:
            panel = hcbi_panel(sh, cols, wrap=False)        # tight: one line of meals a day
        if panel and lines - fixed - len(panel) < 3 * per:
            panel = []                                      # short pane: the grid wins
        return pages, per, panel, max(1, (lines - fixed - len(panel)) // per)

    def body_height(self, lines: int, cols: int | None = None) -> int:
        """Body ROWS (days, weeks) that fit in a pane `lines` tall: each takes
        as many lines as the sheet wraps onto at `cols` wide."""
        if cols:
            self.cols = max(20, cols)
        sh = self.sheet()
        return self._layout(sh, self.cols, max(4, lines))[3] if sh else max(1, lines - 2)

    def _hidden_today(self, sh: dict | None) -> frozenset:
        """Names of the habits delayed right now, stored on the sheet for
        missing() to leave off today's row. Asked on every paint (a delay ends
        at a clock time); part of the render memo key."""
        if sh is None or sh["name"] not in MISSING or not _spec(sh)["queue"]:
            return frozenset()
        hidden = frozenset()
        if self.hide_today is not None:
            try:
                hidden = frozenset(n for n in (_name(sh, j) for j in habit_cols(sh)) if self.hide_today(n))
            except Exception:
                hidden = frozenset()        # a broken delay lookup must not blank the tab
        sh["_hidden_today"] = hidden
        return hidden

    def _day_chips(self, sh: dict | None) -> tuple:
        """The extra chips by day, stored on the sheet for the 0n queue;
        returned hashable for the render memo key."""
        if sh is None or sh["name"] not in MISSING or not _spec(sh)["queue"]:
            return ()
        chips = {}
        if self.day_chips is not None:
            try:
                chips = {k: [(str(a), str(b)) for a, b in v] for k, v in (self.day_chips() or {}).items() if v}
            except Exception:
                chips = {}                  # a broken lookup must not blank the tab
        sh["_day_chips"] = chips
        return tuple(sorted((k, tuple(v)) for k, v in chips.items()))

    def render(self, cols: int, lines: int, handler=None) -> list:
        """Fragments for a `cols` x `lines` pane. `handler` (optional) is
        attached to every fragment so the mouse wheel can scroll the grid."""
        cols, lines = max(20, cols), max(4, lines)
        self.cols = cols
        sh = self.sheet()
        hidden = (self._hidden_today(sh), self._day_chips(sh))
        key = (self.tab, cols, lines, (self.snap or {}).get("hash"), self.building, self.error,
               tuple(self.scroll.get(sh["name"], ())) if sh else (), handler, hidden)
        if self._memo and self._memo[0] == key:
            return self._memo[1]
        out = self._strip(cols)
        if sh is None:
            msg = "building the Neon snapshot…" if self.building or not self.error else "Neon snapshot failed: " + self.error
            out.append(("", "\n " + msg + "\n"))
        else:
            pages, per, panel, body_h = self._layout(sh, cols, lines)
            top, page = self._pos(sh, body_h)
            st = None if sh["name"] in MISSING else _staggered(sh, cols)
            if st:
                key = key[:6] + (tuple(self.scroll[sh["name"]]), handler, hidden)
                narrow, header = st
                out += header
                hdr = sh["header_rows"]
                today = sh.get("today_row")
                mark = (today, sh["frozen_cols"] - 1) if today is not None and sh["frozen_cols"] else None
                last = min(len(sh["rows"]), hdr + top + body_h)
                allc = list(range(len(sh["cols"])))
                for r in range(hdr + top, last):
                    out += _row(narrow, r, allc, cols, hdr + top, False, mark)
                out += [("", "\n")] * max(0, lines - 2 - len(header) // 2 - (last - hdr - top))
                out.append((STATUS_STYLE, self._status(sh, top, body_h, allc, cols)))
                if handler is not None:
                    out = [(f[0], f[1], handler) for f in out]
                self._memo = (key, out)
                return out
            if sh["name"] in MISSING:
                key = key[:6] + (tuple(self.scroll[sh["name"]]), handler, hidden)
                hdr = sh["header_rows"]
                out += _amount_header(sh, cols)
                room, r = lines - 2 - HEADER_LINES, hdr + top
                while r < hdr + self._body(sh) and room > 0:
                    need = min(room, _day_lines(sh, r, cols))
                    out += _missing_row(sh, r, cols, need)
                    room -= need
                    r += 1
                out += [("", "\n")] * room
                out.append((STATUS_STYLE, self._status(sh, top, body_h, [], cols)))
                if handler is not None:
                    out = [(f[0], f[1], handler) for f in out]
                self._memo = (key, out)
                return out
            # recompute the key now that _pos may have initialised the scroll
            key = key[:6] + (tuple(self.scroll[sh["name"]]), handler, hidden)
            segs = pages[page] + [[]] * (per - len(pages[page]))
            hdr = sh["header_rows"]
            today = sh.get("today_row")
            mark = (today, sh["frozen_cols"] - 1) if today is not None and sh["frozen_cols"] else None
            for line in panel:
                out += line
            hang = _hang(sh, cols)
            # a column drawn again lower on the page (a LINE_GROUPS span) keeps its fill, not its text
            blanks = [{c for prev in segs[:i] for c in prev} for i in range(len(segs))]
            for i, seg in enumerate(segs):                  # each wrapped line's labels sit above its values
                for r in range(hdr):
                    out += _row(sh, r, seg, cols, r, indent=hang if i else 0, blank=blanks[i])
            last = min(len(sh["rows"]), hdr + top + body_h)
            for r in range(hdr + top, last):
                zebra = per > 1 and r % 2 == 1
                for i, seg in enumerate(segs):
                    out += _row(sh, r, seg, cols, hdr + top, zebra, mark, hang if i else 0, blanks[i])
            body_lines = lines - 2 - len(panel) - hdr * per
            out += [("", "\n")] * max(0, body_lines - per * (last - hdr - top))
            out.append((STATUS_STYLE, self._status(sh, top, body_h, [c for seg in segs for c in seg], cols,
                                                   page, len(pages))))
        if handler is not None:
            out = [(f[0], f[1], handler) for f in out]
        self._memo = (key, out)
        return out

    def _strip(self, cols: int) -> list:
        """The tab strip, scrolled so the current tab is always in view."""
        names = self.names()
        tabs = self.sheets()
        cells = []
        for i, name in enumerate(names):
            label = " %s " % TAB_LABEL.get(name, name)
            if i == self.tab:
                color = tabs[i - 1].get("tab") if i else None
                style = "bold bg:%s %s" % (color or "#d0d0d0", _ink(color or "#d0d0d0"))
            else:
                style = STRIP_STYLE
            cells.append((style, label, neon_grid.cwidth(label)))
        start = 0
        while start < self.tab and sum(c[2] for c in cells[start:self.tab + 1]) > cols:
            start += 1
        out, used = [], 0
        if start:
            out.append((STRIP_STYLE, "‹"))
            used = 1
        for style, label, w in cells[start:]:
            if used + w > cols:
                out.append((STRIP_STYLE, "›"))
                used += 1
                break
            out.append((style, label))
            used += w
        if used < cols:
            out.append((STRIP_STYLE, " " * (cols - used)))
        out.append(("", "\n"))
        return out

    def _status(self, sh: dict, top: int, body_h: int, shown: list, cols: int,
                page: int = 0, npages: int = 1) -> str:
        body = self._body(sh)
        scrolling = [c for c in shown if c >= sh["frozen_cols"]]
        span = "%s–%s" % (sh["cols"][scrolling[0]], sh["cols"][scrolling[-1]]) if scrolling else "-"
        if npages > 1:
            span += " %s%d/%d%s" % ("←" if page else "", page + 1, npages, "→" if page < npages - 1 else "")
        saved_at = time.localtime((self.snap or {}).get("src_mtime", 0))
        built = time.strftime("%H:%M", saved_at)
        if ((self.snap or {}).get("src_mtime") or 0) > 1e9 and saved_at[:3] != time.localtime()[:3]:
            # a save from another day is not "current as of HH:MM" (2026-11-22:
            # a workbook copy six weeks stale read "saved 12:34")
            built = time.strftime("%m-%d %H:%M", saved_at) + " ⚠ stale"
        bits = ["%d–%d/%d" % (top + 1, min(body, top + body_h), body), span, "saved " + built]
        host = (self.snap or {}).get("host")
        if self.remote and not host:
            bits.append("⚠ this Mac's copy, not ix")
        elif host and self.remote:
            bits.insert(1, host)
        if self.live_through.get(sh["name"]):
            bits.append("today ledger " + str(self.live_through[sh["name"]])[:5])
        if sh["name"] in self.book_through:
            bits = [b for b in bits if not b.startswith(("saved ", "today ledger ", "ledger write "))]
            bits.insert(1 if bits else 0, "book " + (self.book_through[sh["name"]][:5] or "= save"))
        elif self.write_through.get(sh["name"]):
            bits.append("ledger write " + self.write_through[sh["name"]][:5])
        if self.building:
            bits.append("refreshing…")
        if self.error:
            bits.append("! " + self.error)
        if sh.get("skipped_rules"):
            bits.append("%d colour rules skipped" % sh["skipped_rules"])
        line = " " + " · ".join(bits)
        hint = " · ^T tab · ⎋ janus"                 # the hint goes first when the pane is narrow
        if neon_grid.cwidth(line + hint) <= cols:
            line += hint
        return _clip(line, cols)


def _ink(bg: str) -> str:
    """Black or white text, whichever reads on `bg`."""
    return "#000000" if neon_grid._lum(bg.lstrip("#")) > 0.5 else "#ffffff"


def _clip(text: str, width: int) -> str:
    out, used = "", 0
    for ch in text:
        w = neon_grid.cwidth(ch)
        if used + w > width:
            break
        out += ch
        used += w
    return out


def _source(sh: dict) -> str:
    """The workbook sheet a tab reads from: its own name, or for a part of a
    split sheet (1n / 2n / 3n / 4n) the sheet it was cut out of."""
    return sh.get("source") or sh["name"]


def _pages(sh: dict, cols: int, max_lines: int | None = None) -> list:
    """How a sheet's columns lay out in a pane `cols` wide: a list of pages,
    each a list of lines, each a list of column indexes. A page's first line
    starts with the frozen columns; the scrolling columns then fill up to
    `max_lines` lines greedily (a column is never drawn partly unless it is
    wider than the pane), and whatever is left over starts the next page. A
    ONE_LINE sheet keeps each row on a single line."""
    if max_lines is None:
        max_lines = 1 if sh["name"] in ONE_LINE else WRAP_LINES
    grouped = _grouped_pages(sh, cols, max_lines)
    if grouped:
        return grouped
    widths = sh["widths"]
    n, frozen = len(widths), min(sh["frozen_cols"], len(widths))
    head, head_w = [], 0
    for c in range(frozen):
        if head_w + widths[c] > cols:
            break
        head.append(c)
        head_w += widths[c]
    hang = head_w if sh["name"] not in FLUSH and head_w < cols // 2 else 0
    hidden = HIDE_COLS.get(sh["name"], frozenset())
    pages, c = [], frozen
    while c < n or not pages:
        page, line, used, placed = [], list(head), head_w, 0
        while c < n:
            if sh["cols"][c] in hidden:
                c += 1
                continue
            if used + widths[c] <= cols or not line:        # an empty line always takes one column
                line.append(c)
                used += widths[c]
                c += 1
                placed += 1
                continue
            if len(page) + 1 >= max_lines:
                if not placed:                              # frozen columns alone fill the page: show one anyway
                    line.append(c)
                    c += 1
                break
            page.append(line)
            line, used = [], hang
        page.append(line)
        pages.append(page)
    return pages


def _grouped_pages(sh: dict, cols: int, max_lines: int) -> list | None:
    """A LINE_GROUPS sheet's pages: one line per group, each opening with the
    span columns (the first also with the frozen ones), max_lines groups a
    page; columns no group names go on a last page behind the same lead. None
    (greedy wrapping instead) when a named column is missing or a line does
    not fit the pane."""
    spec = LINE_GROUPS.get(sh["name"])
    if not spec:
        return None
    letters, widths = sh["cols"], sh["widths"]
    if any(x not in letters for x in spec["span"]) or any(
            a not in letters or b not in letters for a, b in spec["lines"]):
        return None
    head = list(range(min(sh["frozen_cols"], len(widths))))
    span = [letters.index(x) for x in spec["span"]]
    groups = [list(range(letters.index(a), letters.index(b) + 1)) for a, b in spec["lines"]]
    hang = _hang(sh, cols)
    covered = set(head) | set(span) | {c for g in groups for c in g}
    rest = [c for c in range(len(widths)) if c not in covered]
    pages, page = [], []
    for g in groups:
        line = (head if not page else []) + span + g
        lead = 0 if not page else hang
        if lead + sum(widths[c] for c in line) > cols:
            return None
        page.append(line)
        if len(page) >= max_lines:
            pages.append(page)
            page = []
    if page:
        pages.append(page)
    if rest:
        line, used = head + span, sum(widths[c] for c in head + span)
        extra = []
        for c in rest:
            if used + widths[c] > cols and len(line) > len(head) + len(span):
                if len(extra) + 1 >= max_lines:
                    break
                extra.append(line)
                line, used = list(span), hang + sum(widths[c] for c in span)
            line.append(c)
            used += widths[c]
        extra.append(line)
        pages.append(extra)
    return pages


# --- hcbi: the current week above the full log --------------------------------
# JM 2026-11-26: "at the top should be my overall sum on hcbp, then a section
# for daily dozen, but I don't need headers. Just date and day of week and the
# color fill will tell me which color it is. I don't need padding between these
# columns either. Then one row for sums. Then a section for the same days the
# meals that I had, listed with a block prefix (卯 mocha 390 12, 申 …)."
HCBI_DOZEN = ("E", "F", "G", "H", "I", "J", "K", "L", "M", "N", "O")   # bn br fr cr gr vg fx g nt sp wtr
# Daily targets, tools/1hcb/1hcb.py's (FOOD_GROUPS, PROTEIN_TARGET, CAL_CEILING);
# test_neon_tabs holds the two in step. Grains and caffeine have no goal.
HCBI_DOZEN_TARGETS = (3, 1, 3, 1, 2, 2, 1, None, 1, 1, 2)  # water 2 (JM 2026-12-07)
# protein g, kcal (a ceiling), caf, hcbp 分 (JM 2026-11-26: "can you show the hcbp column?")
HCBI_EXTRA = (("P", 140, ">="), ("U", 1800, "<="), ("W", None, None), ("Y", 45, ">="))
HCBI_MET = "bg:#5fd75f #000000"     # on pace / reached, in a column the sheet left unfilled all week
HCBI_MISSED = "bg:#ff5f5f #000000"  # a Δ behind its pace, in such a column
HCBI_BLOCKS = "卯辰巳午未申戌"     # header glyphs of the meal triads: name, kcal, protein g
HCBI_HCBP = "Y"
# The day's net hcb 分, between the weekday and beans (JM 2026-12-01: "the net
# number of points that I got for the day ... to the left of daily beans, to
# the right of the DoW"): ∑c (AA, the food / dozen composite) + hcbp (Y), what
# 0分 W credits (=hcbi!AA<r>+hcbi!Y<r>; a literal credit typed onto W is not
# in the snapshot and is not counted). Off when the sheet has no AA.
# Shown against the day's target (JM 2026-12-01: "we count 86 as the daily
# target ... each day - 86. Then if it's above zero it should be filled in
# with the fill color for hcb"). 131, not the sheet ledger's 86 food target
# (tools/1hcb FOOD_TARGET): the net includes hcbp, so the hurdle carries the
# physical-activity share too (JM 2026-12-03: "the hurdle for every day ...
# should be +131 not just 86 (that includes physical activity)").
HCBI_NET = ("AA", HCBI_HCBP)
# Caffeine (W) is its own tally, out of every io figure (JM 2026-12-14: "can we
# separate the caffeine scores and sum from the overall io sum"). ∑c (AA) ends
# "+W", so the io side reads food (X, =AA-W) wherever the sheet has it; the
# sheet's own C and its quarter cells were moved onto X the same day. The caf
# column carries a week ∑, a Δ against its target of 0 and the year's sum, and
# the log shows the K-W caffeine sum in 周 on the row above the Wednesday's io
# sum ("above the wednesday weekly sum, put the caffeine sum").
HCBI_CAF = "W"
HCBI_FOOD = "X"
HCBI_CAF_FILL = "bg:#6f4e37 #ffffff bold"     # at or above 0: coffee
HCBI_CAF_SHORT = "bold #6f4e37"               # below it
# hcbi Z (from 2026-12-10): the hcbp 0分 W reads in Y's place. Capped at 315
# per Thu-Wed week until 2026-12-16, when JM removed the cap; Z is now =Y. The net and the week sum use it on rows
# that have it; the hcbp column itself still shows what was done (Y).
HCBI_HCBP_CAPPED = "Z"
HCBI_NET_TARGET = 131
HCBI_NET_FILL = "bg:#f81d78 #ffffff bold"     # janus PROJECT_COLORS["hcb"]
# Grains have no target: one grey for the day cells, the ∑ and the year (JM
# 2026-12-07: "grains should just be grey both in the week and the longer term view")
HCBI_GRAINS = "L"
HCBI_GREY = "bg:#bfbfbf #000000"
HCBI_TOTAL = (388, "X")         # the sheet's combined hcbc+hcbp cell (janus.HCBI_HCB_TOTAL_CELL)
# Column C's weekday of the first day of an hcb week, /1hcb's Th-W frame. A
# Thursday is summed with the week it closes, Thursday through Thursday, eight
# days (JM 2026-11-26: "the sum row ... not just copy the Thursday", then
# "1hcb is the right frame. So it should show Thursday through Thursday (i.e.
# 8 days)"); its own week shows from Friday.
HCBI_WEEK_STARTS = "K"
HCBI_WEEK = 7
HCBI_WINDOW = 8                 # days shown: a Thursday's Th-Th sum fills it, any other day leaves history above
HCBI_GRID_MIN = 8               # grid rows the panel must leave before its meals stop wrapping
MEAL_SEP = " · "                # not ", ": meal names carry commas
_DIM, _GLYPH = "#6c6c6c", "bold #d7af00"


def _num(text: str):
    try:
        return float(text.replace(",", "").strip())
    except ValueError:
        return None


def _big(v: float) -> str:
    """A sum or a target: 13260 reads 13.3k (JM 2026-11-26: "for the big
    numbers of total, show 13.3k rather than 13260, same with target")."""
    return "%.1fk" % (v / 1000) if abs(v) >= 10000 else "%g" % v


def _whole(v: float) -> int:
    """Nearest whole number, a half away from zero as Excel shows it (2.5 is 3)."""
    return int(math.floor(abs(v) + 0.5)) * (-1 if v < 0 else 1)


def _rpad(text: str, width: int) -> str:
    return " " * max(0, width - neon_grid.cwidth(text)) + text


def _cell_style(sh: dict, cell: list) -> str:
    bg, fg, bold = sh["styles"][cell[1]][:3]
    return " ".join(x for x in (("bg:" + bg) if bg else "", fg or "", "bold" if bold else "") if x)


# One letter a day (JM 2026-12-05): Thursday is K, for يوم الخميس.
_DOW = ("M", "T", "W", "K", "F", "S", "S")
_DOW_OLD = {"Th": "K", "Tu": "T", "Su": "S"}   # the sheet's old column-C spellings


def _hcbi_dow(sh: dict, r: int) -> str:
    """Row r's weekday as the sheet used to spell it in column C (Th, F, S..).
    Column C held that label until 2026-12-05, when it became the day's hcb:io
    net (header "d"); then the weekday comes from the date in B instead (m/d,
    the year that puts it nearest today). Without this the Th-W week lost its
    anchor and janus fell back to the last 7 days."""
    c = sh["cols"].index("C")
    lab = sh["rows"][r][c][0].strip()
    # a weekday label (the sheet before 2026-12-05, test sheets), or the net
    # displayed with its weekday after it ("-81 Th", the cell's number format
    # since 2026-12-05: matching the whole text lost the Thursday anchor and
    # the panel fell back to the last 8 days)
    tok = lab.split()[-1] if lab else ""
    if tok.isalpha():
        return _DOW_OLD.get(tok, tok)
    import datetime as _dt
    try:
        m, d = (int(x) for x in sh["rows"][r][sh["cols"].index("B")][0].strip().split("/")[:2])
    except ValueError:
        return ""
    today = _dt.date.today()
    best = None
    for y in (today.year - 1, today.year, today.year + 1):
        try:
            cand = _dt.date(y, m, d)
        except ValueError:
            continue
        if best is None or abs((cand - today).days) < abs((best - today).days):
            best = cand
    return _DOW[best.weekday()] if best else ""


def _hcbi_day_net(sh: dict, r: int):
    """Row r's net in column C ("-20 Th" -> -20.0); None when C holds no net."""
    t = sh["rows"][r][sh["cols"].index("C")][0].split()
    return _num(t[0]) if len(t) == 2 and t[1].isalpha() else None


def _hcbi_kw_rows(sh: dict, wed: int):
    """The day rows, Thursday through Wednesday, of the hcb week the Wednesday
    on row `wed` closes; None when `wed` is not a Wednesday or has no Thursday
    six day rows above it."""
    if any(x not in sh["cols"] for x in ("B", "C")):
        return None
    rows, b = sh["rows"], sh["cols"].index("B")
    start = wed - (HCBI_WEEK - 1)
    if start < sh["header_rows"] or wed >= len(rows) or any("/" not in rows[r][b][0] for r in range(start, wed + 1)):
        return None
    if _hcbi_dow(sh, wed) != "W" or _hcbi_dow(sh, start) != HCBI_WEEK_STARTS:
        return None
    return range(start, wed + 1)


def _hcbi_caf_kw_sum(sh: dict, wed: int):
    """The caffeine 分 (W) of the K-W week the Wednesday on row `wed` closes;
    None when it is no such Wednesday or the week holds no caffeine figure."""
    week = _hcbi_kw_rows(sh, wed) if HCBI_CAF in sh["cols"] else None
    if week is None:
        return None
    w = sh["cols"].index(HCBI_CAF)
    vals = [v for v in (_num(sh["rows"][r][w][0]) for r in week) if v is not None]
    return sum(vals) if vals else None


def _hcbi_kw_sum(sh: dict, wed: int):
    """The hcb week's sum (Thursday through Wednesday, /1hcb's frame) that the
    Wednesday on row `wed` closes: the days' nets in column C. None when `wed`
    is not a Wednesday, has no Thursday six day rows above it, or no day of
    the week holds a net. The week in progress reads the sheet's own "wk +69"
    (C under the header) when it is there: the nets on screen are rounded and
    their sum can sit a point off it. One helper for the 周 column and the
    panel's "week", so the two agree (JM 2026-12-12: "show on day W of the
    week, and represent the K-W sum, not the Su-Sa sum")."""
    if _hcbi_kw_rows(sh, wed) is None:
        return None
    rows, hdr = sh["rows"], sh["header_rows"]
    b, c = sh["cols"].index("B"), sh["cols"].index("C")
    start = wed - (HCBI_WEEK - 1)
    today = sh.get("today_row")
    if today is not None and start <= today <= wed and "/" not in rows[hdr][b][0]:
        m = re.match(r"wk\s*([+-]?[\d,.]+)$", rows[hdr][c][0].strip())
        if m and _num(m.group(1)) is not None:
            return _num(m.group(1))
    nets = [n for n in (_hcbi_day_net(sh, r) for r in range(start, wed + 1)) if n is not None]
    return sum(nets) if nets else None


def _hcbi_week_sum(sh: dict):
    """The panel's "week": the K-W sum of the hcb week the panel shows. A
    Thursday reads the week it closed yesterday (as _hcbi_window sums it); any
    other day the week in progress, the figure on the coming Wednesday's 周
    cell. None when there is none."""
    today = sh.get("today_row")
    if today is None or "C" not in sh["cols"]:
        return None
    if _hcbi_dow(sh, today) == HCBI_WEEK_STARTS:
        return _hcbi_kw_sum(sh, today - 1)
    for r in range(today, min(len(sh["rows"]), today + HCBI_WEEK)):
        if _hcbi_dow(sh, r) == "W":
            return _hcbi_kw_sum(sh, r)
    return None


def _tidy_hcbi(snap: dict) -> None:
    """The log's "d" column (hcbi C) as "Σ", 2 characters narrower (JM
    2026-12-07: "too much whitespace in column d, we should be able to reduce it
    by 2. We should also just call that the sum"). Done once per snapshot load."""
    sheets = (snap or {}).get("sheets") or []
    for sh in (sheets.values() if isinstance(sheets, dict) else sheets):
        if sh.get("name") == "hcbi" and "C" in sh.get("cols", []):
            c = sh["cols"].index("C")
            sh["widths"][c] = max(1, sh["widths"][c] - 2)
            if sh.get("header_rows") and sh["rows"]:
                sh["rows"][0][c][0] = "Σ"
        if sh.get("name") == "hcbi" and "A" in sh.get("cols", []):
            # the sheet's own Sun-Sat sum (A, under each "12.2" label) is not
            # shown: the 周 column carries the K-W sum on Wednesdays instead
            # (_hcbi_net_cell, JM 2026-12-12)
            a, rows = sh["cols"].index("A"), sh["rows"]
            for r in range(sh.get("header_rows", 0) + 1, len(rows)):
                if _WEEK_LABEL.match(rows[r - 1][a][0].strip()) and _num(rows[r][a][0]) is not None:
                    rows[r][a] = [""] + list(rows[r][a][1:])


def _hcbi_window(sh: dict) -> tuple:
    """(rows shown, rows summed), oldest first. Summed: the hcb week so far,
    from the last Thursday BEFORE today (HCBI_WEEK_STARTS; column A's Sunday
    weeks are not it). A Thursday shows Thursday through Thursday but sums
    only the K-W week it closes; its own week starts counting on Friday. Shown: that week, then its days still to come through
    Wednesday, blank (JM 2026-11-30: "show the hcbp week, not last 7 days, so
    it should start at Thursday, and then show blanks for Tuesday and
    Wednesday upcoming"; was the last HCBI_WINDOW days)."""
    today, hdr = sh["today_row"], sh["header_rows"]
    b, c = sh["cols"].index("B"), sh["cols"].index("C")
    start = today
    for r in range(today - 1, max(hdr, today - HCBI_WEEK) - 1, -1):
        start = r
        if _hcbi_dow(sh, r) == HCBI_WEEK_STARTS:
            break
    summed = list(range(start, today + 1))
    shown = list(summed)
    if _hcbi_dow(sh, start) == HCBI_WEEK_STARTS and _hcbi_dow(sh, today) == HCBI_WEEK_STARTS:
        # A Thursday opens a new week but shows the one that just closed: its
        # ∑ and Δ are last week's K-W only, today on screen but not counted
        # (JM 2026-12-10: "the deltas should be for the K - W period only ...
        # Tomorrow it will show 'this week' which is today and the next 6 days").
        return shown, summed[:-1]
    if _hcbi_dow(sh, start) == HCBI_WEEK_STARTS:
        for r in range(today + 1, min(len(sh["rows"]), start + HCBI_WEEK)):
            if "/" not in sh["rows"][r][b][0]:
                break                                   # past the day rows (a quarter label)
            shown.append(r)
    return shown, summed


def _meals(sh: dict, r: int) -> list:
    """[(block glyph, name, "kcal protein")] for the meals logged on row `r`."""
    out, n = [], len(sh["cols"])
    for c, head in enumerate(sh["rows"][0]):
        glyph = head[0].strip()
        if len(glyph) != 1 or glyph not in HCBI_BLOCKS:
            continue
        parts = [sh["rows"][r][i][0].strip() for i in range(c, min(n, c + 3))]
        if parts[0]:
            out.append((glyph, parts[0], " ".join(x for x in parts[1:] if x)))
    return out


def hcbi_panel(sh: dict, cols: int, wrap: bool = True) -> list:
    """The current week, as lines (each a list of fragments ending in a
    newline): the hcb / hcbp sums; a headerless Daily Dozen block, one line a
    day, the cells flush against each other in the sheet's own fills; their
    sums, the week's targets and the year's standing; then each day's meals
    behind their block glyph. `wrap` False keeps a
    day's meals to one clipped line. [] when the sheet lacks the columns or a
    today row."""
    today = sh.get("today_row")
    if today is None or any(c not in sh["cols"] for c in HCBI_DOZEN + (HCBI_HCBP, "B", "C")):
        return []
    rows, ci = sh["rows"], sh["cols"].index
    days, week = _hcbi_window(sh)
    b, c_, y = ci("B"), ci("C"), ci(HCBI_HCBP)
    labels = [_rpad(rows[r][b][0].strip(), 5) + " " + _hcbi_dow(sh, r).ljust(2) + " " for r in days]
    gutter = 9

    def date(i, r):                                         # days still to come sit back
        return (TODAY_STYLE if r == today else DATE_STYLE if r in week else _DIM, labels[i])

    # 1. the sums
    bits = []
    if HCBI_TOTAL[0] in sh.get("row_nums", []) and HCBI_TOTAL[1] in sh["cols"]:
        v = _num(rows[sh["row_nums"].index(HCBI_TOTAL[0])][ci(HCBI_TOTAL[1])][0])
        if v is not None:
            bits.append("hcb:io %+d" % round(v))   # food in / exercise out only (JM 2026-12-05)
    m = _num(rows[today][b][0].split("/")[0])
    quarter = "Q%d" % ((int(m) - 1) // 3 + 1) if m else ""
    for r in range(today + 1, len(rows)):
        if quarter and rows[r][b][0].strip() == quarter:
            v = _num(rows[r][y][0])
            if v is not None:
                bits.append("hcbp %s %+d" % (quarter, round(v)))
            break
    # "week" is the K-W sum the 周 column shows on the week's Wednesday (was
    # the sheet's Sun-Sat sum until 2026-12-12), so the header agrees with the
    # log below it (JM 2026-12-07:
    # "the week line at the top does not agree with what is in the 12.2 on the
    # 周 column"); no sign, pink above 0. The separate "net N" line is gone
    # (JM 2026-12-07: "that should not be on its own line").
    line = [("bold", " " + MEAL_SEP.join(bits))]
    wk = _hcbi_week_sum(sh)
    if wk is not None:
        line += [("bold", (MEAL_SEP if bits else "") + "week "),
                 (HCBI_NET_FILL if round(wk) > 0 else "bold", "%d" % round(wk))]
    out = []
    if sum(neon_grid.cwidth(t) for _, t in line) > cols:
        # A pane too narrow for the line wraps it by whole items, so no figure
        # is cut off its label (JM 2026-12-18, a 35-column pane: "why don't I
        # see the health for this week": the line ended "· week", the -32
        # clipped away). Only an item wider than the pane itself still clips.
        items = [[("bold", t)] for t in bits]
        if wk is not None:
            items.append([("bold", "week "), line[-1]])
        line, used = [("bold", " ")], 1
        for it in items:
            need = sum(neon_grid.cwidth(t) for _, t in it)
            sep = neon_grid.cwidth(MEAL_SEP) if len(line) > 1 else 0
            if sep and used + sep + need > cols:
                out.append(line + [("", "\n")])
                line, used, sep = [("bold", " ")], 1, 0
            if sep:
                line.append(("bold", MEAL_SEP))
            line += it
            used += sep + need
    room, clipped = cols, []
    for st, t in line:
        t = _clip(t, max(0, room))
        room -= neon_grid.cwidth(t)
        clipped.append((st, t))
    out.append(clipped + [("", "\n")])

    # 2. the dozen, then protein / kcal / caf / hcbp as the sheet fills them, every
    # column as wide as its total; 3. the hcb week's sums, coloured (like the
    # column's best day) only when on pace for this many days of the week,
    # over the week's targets, coloured once reached
    plan = [(col, t, ">=") for col, t in zip(HCBI_DOZEN, HCBI_DOZEN_TARGETS)]
    plan += [m for m in HCBI_EXTRA if m[0] in sh["cols"]]
    # A serving is logged in fractions and shown whole (JM 2026-12-17: "I want
    # to show integers, but system should track decimals"): the sums are of
    # the values behind the cells (the snapshot's "exact" table, where a text
    # is rounded), and only the figure shown is rounded. Summing the texts
    # read 2.5 beans as 2 and 0.4 vegetables as 0.
    exact = sh.get("exact") or {}

    def val(r, col):
        v = _num(rows[r][ci(col)][0])
        return v if v is None else (exact.get(col) or {}).get(str(r), v)

    sums, goals, texts, misses = [], [], [], []
    for col, target, kind in plan:
        cells = [(val(r, col), rows[r][ci(col)]) for r in week]
        cells = [x for x in cells if x[0] is not None]
        total = sum(x[0] for x in cells)
        fill = _cell_style(sh, max(cells, key=lambda x: x[0])[1]) if cells else ""
        # the Δ row marks what was missed, not what was hit (JM 2026-12-16:
        # "I want it to highlight the ones that I've missed"): the column's
        # own fill when behind, plain bold when on pace. The ∑ row is unchanged.
        miss = fill if "bg:" in fill else HCBI_MISSED
        fill = fill if "bg:" in fill else HCBI_MET
        misses.append(miss)
        if target is None:
            sums.append((_big(_whole(total)), HCBI_GREY if col == HCBI_GRAINS else "bold"))
            # caffeine's target is 0, so its Δ is the week's sum, filled below it
            goals.append(("%d" % _whole(total), miss if total < 0 else "bold")
                         if col == HCBI_CAF and cells else ("", ""))
            texts.append([rows[r][ci(col)][0].strip().replace(",", "") if r <= today else "" for r in days])
            continue
        # a goal is the 7-day week's however many days are summed; a ceiling
        # (kcal) grows with them, or a Thursday's eighth day would be eaten free
        n = len(week)
        # on pace or behind by the whole figures shown, so a Δ of 0 is never lit as a miss
        if kind == ">=":
            pace = target * min(n, HCBI_WEEK)
            delta = _whole(total - pace)
            on_pace, missed = delta >= 0, delta < 0
        else:
            pace = target * n
            delta = _whole(total - pace)
            on_pace, missed = total > 0 and delta <= 0, delta > 0
        sums.append((_big(_whole(total)), (fill + " bold") if on_pace else "bold"))
        # Δ: over (+) or under (-) the pace for the days so far, whole numbers
        # (JM 2026-12-07: "beans should be -11 (15 for 5 days so far in the
        # week) - 4 eaten this week"); filled when behind a goal or over a
        # ceiling. Replaces the week's flat targets.
        goals.append(("%d" % delta, miss if missed else "bold"))
        texts.append([rows[r][ci(col)][0].strip().replace(",", "") if r <= today else "" for r in days])
    # 3b. the year's standing against its targets (JM 2026-11-26: "also show
    # the annual total targets below target but above the food area"): the
    # sheet's block under the first year label below today, which splits the
    # dozen across two rows (odd columns on the label row, even on the next).
    # Coloured as the Δ row is (JM 2026-12-17: "follow the color scheme for
    # the delta row (i.e. if 0 or positive don't highlight"): a standing below
    # 0 takes the fill its Δ would, anything else is plain bold. It kept the
    # sheet's own fills before, so every cell was lit and none stood out.
    def behind(v, miss):
        return miss if v is not None and v < 0 else "bold"
    year, annual, year_pts, caf_year = "", [], None, None
    for r in range(today + 1, len(rows) - 1):
        label = rows[r][b][0].strip()
        if len(label) == 4 and label.isdigit():
            if HCBI_TOTAL[1] in sh["cols"]:
                year_pts = _num(rows[r][ci(HCBI_TOTAL[1])][0])
            for k, (col, _t, _k) in enumerate(plan):
                cell = next((x for x in (rows[r][ci(col)], rows[r + 1][ci(col)]) if x[0].strip()), None)
                annual.append((cell[0].strip().replace(",", ""),
                               HCBI_GREY if col == HCBI_GRAINS else behind(_num(cell[0]), misses[k]))
                              if cell and col in HCBI_DOZEN else ("", ""))
            if HCBI_CAF in sh["cols"]:
                # the year's caffeine: every day row's, the sheet's own block has no cell for it
                caf = [_num(rows[q][ci(HCBI_CAF)][0]) for q in range(sh["header_rows"], r) if "/" in rows[q][b][0]]
                caf = [v for v in caf if v is not None]
                caf_year = sum(caf) if caf else None
            year = label
            break
    nd = len(HCBI_DOZEN)
    # the days' own texts count too: the ∑ is shown whole, so it no longer covers a "0.5" above it
    w = 1 + max([neon_grid.cwidth(x[0]) for x in sums[:nd] + goals[:nd]]
                + [neon_grid.cwidth(t) for k in range(nd) for t in texts[k]])
    # one width across the dozen; a column is wider only where its year figure needs it
    widths = [max(w, 1 + neon_grid.cwidth(annual[k][0]) if annual else 0) for k in range(nd)]
    widths += [1 + max(neon_grid.cwidth(t) for t in texts[k] + [sums[k][0], goals[k][0]])
               for k in range(nd, len(plan))]
    if caf_year is not None:
        # in thousands when the column has no room for it (JM 2026-12-14:
        # "measured in thousands if it's too big for the space")
        k = next(i for i, m in enumerate(plan) if m[0] == HCBI_CAF)
        # whole thousands: a decimal ("-1.0k") is never narrower than the figure itself
        text = "%d" % round(caf_year)
        if neon_grid.cwidth(text) >= widths[k]:
            text = "%dk" % round(caf_year / 1000)
        widths[k] = max(widths[k], 1 + neon_grid.cwidth(text))
        annual[k] = (text, behind(caf_year, misses[k]))
    # the day's net 分, its own column between the weekday and beans: the
    # sheet's own column C ("-17 M": AA-86+hcbp, less the 45 hcbp hurdle once
    # the day is over or has hcbp), so it agrees with the log below (JM
    # 2026-12-07: "why do points for today disagree?"). Was AA+hcbp-131, which
    # charged today's hurdle before any exercise. No sign; pink at 0 or above.
    def day_net(r):
        t = rows[r][c_][0].split()
        return _num(t[0]) if r <= today and len(t) == 2 and t[1].isalpha() else None
    vals = [day_net(r) for r in days]
    net, nw = None, 0
    net_sum = net_delta = net_year = ("", "")
    if any(v is not None for v in vals):
        net = [("", "") if v is None else ("%d" % round(v), HCBI_NET_FILL if round(v) >= 0 else "bold")
               for v in vals]
        # the same column on the three rows under the days (JM 2026-12-12:
        # "also show sum, delta and 2026 points (the column) which right now
        # just has dates"). ∑: the week's hcb 分 as 0分 W credits them (∑c +
        # hcbp, capped where the sheet caps it). Δ: those against the daily
        # hurdle, the header's "week" and the 周 column's K-W figure. The
        # year: the sheet's hcb:io standing on its year row, filled when behind as the Δ is.
        cols_ = sh["cols"]
        if HCBI_NET[0] in cols_:
            capped = ci(HCBI_HCBP_CAPPED) if HCBI_HCBP_CAPPED in cols_ else None
            pts = []
            for r in week:
                # food (X) where the row has it: ∑c less caffeine, which is its own column
                food = _num(rows[r][ci(HCBI_FOOD)][0]) if HCBI_FOOD in cols_ else None
                food = _num(rows[r][ci(HCBI_NET[0])][0]) if food is None else food
                hcbp = _num(rows[r][capped][0]) if capped is not None else None
                hcbp = _num(rows[r][y][0]) if hcbp is None else hcbp
                if food is not None or hcbp is not None:
                    pts.append((food or 0) + (hcbp or 0))
            if pts:
                net_sum = ("%d" % round(sum(pts)), "bold")
        if wk is not None:                                   # the Δ row: filled when the week is behind
            net_delta = ("%d" % round(wk), HCBI_NET_FILL if round(wk) < 0 else "bold")
        if year_pts is not None:
            net_year = ("%d" % round(year_pts), HCBI_NET_FILL if round(year_pts) < 0 else "bold")
        nw = 1 + max(neon_grid.cwidth(t) for t, _ in net + [net_sum, net_delta, net_year])
    fit, used = 0, gutter + nw                              # a pane too narrow drops the last columns
    while fit < len(plan) and used + widths[fit] <= cols:
        used += widths[fit]
        fit += 1

    def cells_line(lead, items, n=("", "")):
        mid = [(n[1], _rpad(n[0], nw))] if nw else []
        return [lead] + mid + [(st, _rpad(t, widths[k])) for k, (t, st) in enumerate(items[:fit])] + [("", "\n")]

    out.append([("", "\n")])
    for i, r in enumerate(days):
        out.append(cells_line(date(i, r), [(texts[k][i], "" if r > today else HCBI_GREY if plan[k][0] == HCBI_GRAINS
                                            else _cell_style(sh, rows[r][ci(plan[k][0])]))
                                           for k in range(len(plan))],
                              net[i] if net else ("", "")))
    out.append(cells_line((_DIM, "∑".ljust(gutter)), sums, net_sum))
    out.append(cells_line((_DIM, "Δ".ljust(gutter)), goals, net_delta))
    if year:
        out.append(cells_line((_DIM, year.ljust(gutter)), annual, net_year))
    out.append([("", "\n")])

    # 4. the meals
    room = max(8, cols - gutter)
    for i, r in enumerate(days):
        if r > today:
            break                                           # the meals stop at today
        line, used, first = [date(i, r)], 0, True
        for glyph, name, tail in _meals(sh, r) or [("", "·", "")]:
            # a meal wider than the pane loses the end of its name, never its numbers
            keep = room - 3 - (neon_grid.cwidth(tail) + 1 if tail else 0)
            text = _clip(name, max(4, keep)) + (" " + tail if tail else "")
            need = neon_grid.cwidth(glyph) + 1 + neon_grid.cwidth(text) if glyph else 1
            sep = 0 if first else neon_grid.cwidth(MEAL_SEP)
            if not first and used + sep + need > room:
                if not wrap:
                    break
                out.append(line + [("", "\n")])
                line, used, sep = [("", " " * gutter)], 0, 0
            if sep:
                line.append((_DIM, MEAL_SEP))
            if glyph:
                line += [(_GLYPH, glyph + " "), ("", text)]
            else:
                line.append((_DIM, text))
            used += sep + need
            first = False
        out.append(line + [("", "\n")])
    out.append([("", "\n")])
    return out


# --- staggered one-line sheets (0分) -----------------------------------------
def stagger_lines(names: list, widths: list, lead: int, cols: int, nlines: int) -> list | None:
    """Header text lines naming columns in turn over `nlines` lines, each name
    ending at its column's right edge. None when two names on one line would
    touch (the caller tries more lines)."""
    out = []
    for line in range(nlines):
        text, cursor, edge = "", 0, lead
        for k, (name, w) in enumerate(zip(names, widths)):
            edge += w
            if k % nlines != line or not name:
                continue
            start = edge - neon_grid.cwidth(name)
            if cursor and start < cursor + 1:
                return None
            text += " " * (start - cursor) + name
            cursor = start + neon_grid.cwidth(name)
        out.append(_clip(text, cols))
    return out


def _staggered(sh: dict, cols: int):
    """(sheet copy with compact widths, header fragments) when sheet `sh` is a
    STAGGER sheet and one line a day fits `cols`; else None."""
    spec = STAGGER.get(sh["name"])
    if not spec or not sh["rows"] or any(c not in sh["cols"] for c in spec.get("needs", ())):
        return None
    today = sh.get("today_row")
    today = len(sh["rows"]) - 1 if today is None else today
    lo, hi = max(sh["header_rows"], today - STAGGER_ROWS[0]), min(len(sh["rows"]), today + STAGGER_ROWS[1])
    # a one-cell gap before each column when that fits; else none: the cells'
    # own fills keep neighbours apart (JM 2026-11-30: "let's get rid of some of
    # the whitespace", a ~78-column pane)
    for gap in (1, 0):
        widths = []
        for j, col in enumerate(sh["cols"]):
            if j < sh["frozen_cols"]:
                widths.append(sh["widths"][j])
                continue
            cap = spec.get("caps", {}).get(col, spec.get("cap", 4))
            vals = [neon_grid.cwidth(sh["rows"][r][j][0].strip().replace(",", "")) for r in range(lo, hi)]
            widths.append(min(cap, max(vals + [1])) + gap)
        if sum(widths) <= cols:
            break
    else:
        return None
    names = [""] * sh["frozen_cols"] + [sh["rows"][0][j][0].strip() for j in range(sh["frozen_cols"], len(sh["cols"]))]
    lead = 0
    for n in (1, 2, 3):
        lines = stagger_lines(names, widths, lead, cols, n)
        if lines is not None:
            break
    else:
        return None
    header = []
    for ln in lines:
        header += [(STATUS_STYLE, ln), ("", "\n")]
    # right-aligned, so a centred 3-digit value cannot butt into its neighbour
    styles = [list(s[:3]) + ["r"] for s in sh["styles"]]
    return dict(sh, widths=widths, styles=styles), header


# --- 0n: amounts as numbers, the other habits listed when not done ------------
def habit_cols(sh: dict) -> list:
    """Indices into sh["cols"] of the habit columns: from the first column
    after the frozen ones up to LAST_HABIT's, minus NOT_HABITS headers."""
    spec = _spec(sh)
    out = []
    for j in range(sh["frozen_cols"], len(sh["cols"])):
        name = sh["rows"][0][j][0].strip()
        if name not in spec["not_habits"]:
            out.append(j)
        if name == spec["last"]:
            break
    return out


def _split(sh: dict) -> tuple:
    """(did-or-didn't columns, first-line number columns, second-line number columns)."""
    spec = _spec(sh)
    hab = habit_cols(sh)
    names = [sh["rows"][0][j][0].strip() for j in hab]
    if "amount_rate" in spec:           # 1n: the rate row marks the amount columns
        rate = next((row for row in sh["rows"][:sh["header_rows"]]
                     if sh["frozen_cols"] and row[sh["frozen_cols"] - 1][0].strip() == "[]"), None)
        amounts = [j for j, n in zip(hab, names)
                   if n in spec["amounts"] or (rate and spec["amount_rate"] in rate[j][0])]
        return [j for j in hab if j not in amounts], amounts, []
    k = names.index(spec["amount_from"]) if spec["amount_from"] in names else len(hab)
    rating = [j for j, n in zip(hab, names) if n in spec["numbers"]]
    second = [j for j, n in zip(hab, names) if n in spec["second"]]
    binary = [j for j in hab[:k] if j not in rating and j not in second]
    return binary, rating + hab[k:], second


def _name(sh: dict, j: int) -> str:
    return sh["rows"][0][j][0].strip()


def _done(text: str) -> bool:
    return text.strip() not in ("", "0")


def _label(sh: dict, name: str) -> str:
    """A missing habit's chip text: SHORT's code, minus the sheet's prefix."""
    pre = _spec(sh).get("prefix")
    if pre and name.startswith(pre) and len(name) > len(pre):
        return name[len(pre):]
    return SHORT.get(name, name)


def _shown(sh: dict, j: int, text: str) -> bool:
    """A number cell has something to show: a rating shows its 0 too; every
    other column, the xk87 ones included, is blank at 0."""
    return bool(text.strip()) if _name(sh, j) in _spec(sh).get("ratings", ()) else _done(text)


def missing(sh: dict, r: int, delayed: bool = False) -> list:
    """Header names of the did-or-didn't habits row `r` has blank or 0, and
    of the ratings it has blank. Today's row leaves out the delayed ones
    unless `delayed`."""
    binary, amounts, _ = _split(sh)
    unrated = [_name(sh, j) for j in amounts               # first: a long day's tail is cut to "+N"
               if _name(sh, j) in _spec(sh).get("ratings", ()) and not sh["rows"][r][j][0].strip()]
    names = unrated + [_name(sh, j) for j in binary if not _done(sh["rows"][r][j][0])]
    floors = _spec(sh).get("floors", {})
    names += [_name(sh, j) for j in amounts
              if _name(sh, j) in floors and (_num(sh["rows"][r][j][0]) or 0) < floors[_name(sh, j)]]
    if not delayed and r == sh.get("today_row") and sh.get("_hidden_today"):
        names = [n for n in names if n not in sh["_hidden_today"]]      # delayed: not asked for today
    if not delayed and r == sh.get("today_row") and _spec(sh).get("due_row"):
        due = _due_days(sh)
        wd = sh.get("_weekday") or dt.date.today().isoweekday() % 7 + 1   # 1=Sunday
        names = [n for n in names if (due.get(n) or 0) <= wd]           # not due yet this week
    return names


def _due_days(sh: dict) -> dict:
    """{habit: due weekday (1=Sunday)} from the spec's due_row header row."""
    label = _spec(sh)["due_row"]
    f = sh["frozen_cols"]
    row = next((row for row in sh["rows"][:sh["header_rows"]]
                if f and row[f - 1][0].strip() == label), None)
    if row is None:
        return {}
    out = {}
    for j in range(f, len(sh["cols"])):
        d = _num(row[j][0])
        if d is not None:
            out[_name(sh, j)] = d
    return out


def day_extras(sh: dict, r: int) -> list:
    """[(label, style)] of the extra chips (open 1n cards) due on day r."""
    today = sh.get("today_row")
    if not sh.get("_day_chips") or not sh["frozen_cols"] or (today is not None and r > today):
        return []
    return sh["_day_chips"].get(sh["rows"][r][sh["frozen_cols"] - 1][0].strip(), [])


def habit_fill(sh: dict, j: int) -> str:
    """The fill Neon gives habit column j when done: the commonest coloured
    background among its done cells, else its row-2 header fill, else white."""
    cache = sh.setdefault("_fills", {})
    if j not in cache:
        seen = {}
        end = sh.get("today_row")
        end = len(sh["rows"]) - 1 if end is None else end
        # recent days only: a column's colours drift over a year (slack i9 read
        # pink from its old rows, JM 2026-11-30: "should be blue not pink")
        for r in range(max(sh["header_rows"], end - FILL_DAYS), end + 1):
            cell = sh["rows"][r][j]
            bg = sh["styles"][cell[1]][0]
            if _done(cell[0]) and bg and bg.lower() not in _GREYS:
                seen[bg] = seen.get(bg, 0) + 1
        head = sh["styles"][sh["rows"][1][j][1]][0] if sh["header_rows"] > 1 else None
        bg = max(seen, key=seen.get) if seen else head
        cache[j] = "bg:%s %s" % (bg, _ink(bg)) if bg else MISSING_STYLE
    return cache[j]


def _amount_w(sh: dict, j: int) -> int:
    """A number column: its widest value of the last FILL_DAYS days (1-3
    chars), with no gap. The header is staggered over HEADER_LINES lines, so
    the name does not set the width (JM 2026-11-30: "each column really only
    needs like 2-3 chars")."""
    cache = sh.setdefault("_numw", {})
    if j not in cache:
        end = sh.get("today_row")
        end = len(sh["rows"]) - 1 if end is None else end
        vals = [sh["rows"][r][j][0].strip() for r in range(max(sh["header_rows"], end - FILL_DAYS), end + 1)]
        cache[j] = max(1, min(_spec(sh)["width"], max((len(v) for v in vals if v), default=1)))
    return cache[j]


def _amount_bg(sh: dict, k: int, j: int, r: int):
    """Fill of number column j (the k-th) on row r: an xk87 column's own
    orange, else Neon's, with the neutral ones told apart by column parity."""
    fixed = XK_FILL.get(_name(sh, j))
    if fixed:
        return fixed
    bg = sh["styles"][sh["rows"][r][j][1]][0]
    key = bg.lower() if bg else None
    return NEUTRAL_FILL[key][k % 2] if key in NEUTRAL_FILL else bg


def _lead_w(sh: dict) -> int:
    return 9


def _missing_lead(sh: dict, r: int) -> str:
    """'S 11/29 ' from the day-letter and date columns (the frozen ones after A)."""
    bits = [sh["rows"][r][j][0].strip() for j in range(1, sh["frozen_cols"])]
    bits = [_DOW_OLD.get(b, b) for b in bits]       # Thursday is K (style guide, 2026-12-06)
    return " ".join(b for b in bits if b).ljust(_lead_w(sh))


def _amounts_w(sh: dict) -> int:
    return sum(_amount_w(sh, j) for j in _split(sh)[1])


def _amount_header(sh: dict, cols: int) -> list:
    """HEADER_LINES lines naming the number columns in turn, each name ending
    at its column's right edge (it may run left over its neighbours, whose
    names are on the other lines)."""
    out = []
    for line in range(HEADER_LINES):
        text, cursor, edge = "", 0, _lead_w(sh)
        for k, j in enumerate(_split(sh)[1]):
            edge += _amount_w(sh, j)
            if k % HEADER_LINES != line:
                continue
            name = re.sub(r"\s*\{[^}]*\}", "", _name(sh, j))
            start = max(cursor + (1 if cursor else 0), edge - neon_grid.cwidth(name))
            text += " " * (start - cursor) + name
            cursor = start + neon_grid.cwidth(name)
        out += [(STATUS_STYLE, _clip(text, cols)), ("", "\n")]
    return out


def _second_cells(sh: dict, r: int) -> list:
    """[(style, text)] for the second-line numbers of row r ("i444 2")."""
    out = []
    for j in _split(sh)[2]:
        cell = sh["rows"][r][j]
        if _done(cell[0]):
            bg = sh["styles"][cell[1]][0]
            out.append((("bg:%s %s" % (bg, _ink(bg))) if bg else MISSING_STYLE,
                        " %s %s " % (_name(sh, j), cell[0].strip())))
    return out


def _missing_lines(sh: dict, r: int, cols: int) -> list:
    """Row r's did-or-didn't chips laid out as lines: [[name, ...], ...]. The
    first line starts after the numbers; the second after the second-line
    numbers; the rest under the date. Always at least two lines when there
    are second-line columns."""
    lead = _lead_w(sh)
    starts = [lead + _amounts_w(sh), lead + sum(neon_grid.cwidth(x[1]) + 1 for x in _second_cells(sh, r))]
    lines, cur, used = [], [], starts[0]
    for name in missing(sh, r) + [label for label, _ in day_extras(sh, r)]:
        w = neon_grid.cwidth(_label(sh, name)) + 1   # chip + a gap
        if used + w > cols and (cur or used > lead):
            lines.append(cur)
            cur = []
            used = starts[len(lines)] if len(lines) < len(starts) else lead
        cur.append(name)
        used += w
    lines.append(cur)
    if _second_cells(sh, r) and len(lines) < 2:
        lines.append([])
    return lines


def _day_lines(sh: dict, r: int, cols: int) -> int:
    """Lines day r takes: one after today, else what its chips need (capped)."""
    today = sh.get("today_row")
    if today is not None and r > today:
        return 1
    return max(1, min(MISSING_LINES, len(_missing_lines(sh, r, cols))))


def _missing_per(sh: dict, cols: int) -> int:
    """Lines per day: what the busiest of the last 30 days needs, at most MISSING_LINES."""
    end = sh.get("today_row")
    end = len(sh["rows"]) - 1 if end is None else end
    start = max(sh["header_rows"], end - 30)
    need = max((len(_missing_lines(sh, r, cols)) for r in range(start, end + 1)), default=1)
    return max(1, min(MISSING_LINES, need))


def _missing_row(sh: dict, r: int, cols: int, per: int) -> list:
    """`per` lines for day r: date, the numbers, then a chip per habit not
    done; the second line opens with the second-line numbers. Days after
    today show only their date."""
    lead = _missing_lead(sh, r)
    today = sh.get("today_row")
    out = [(TODAY_STYLE if r == today else DATE_STYLE, lead)]
    if today is not None and r > today:
        return out + [("", "\n")] * per
    binary, amounts, _ = _split(sh)
    for k, j in enumerate(amounts):
        cell = sh["rows"][r][j]
        w = _amount_w(sh, j)
        if _shown(sh, j, cell[0]):
            bg = _amount_bg(sh, k, j, r)
            style = ("bg:%s %s" % (bg, _ink(bg))) if bg else ""
            out.append((style, _clip(cell[0].strip(), w).rjust(w)))
        else:
            out.append(("", " " * w))
    lines = _missing_lines(sh, r, cols)
    names = {_name(sh, j): j for j in binary + amounts}
    extra = dict(day_extras(sh, r))
    shown = lines[:per]
    rest = sum(len(l) for l in lines[per:])
    for i, chips in enumerate(shown):
        if i:
            out.append(("", " " * _lead_w(sh)))
        if i == 1:
            for style, text in _second_cells(sh, r):
                out += [(style, text), ("", " ")]
        # No gap between chips whose fills differ, a space only where two
        # neighbours would merge (JM 2026-12-06: "still unnecessary spacing
        # between the tags on the right"). The first chip keeps its space off
        # the numbers.
        prev = None
        for k, name in enumerate(chips):
            if name in names:
                style, text = habit_fill(sh, names[name]), _label(sh, name)
            else:
                style, text = extra.get(name, MISSING_STYLE), name     # a 1n card due that day
            if k == 0 or style == prev:
                out.append(("", " "))
            out.append((style, text))
            prev = style
        if i == 0 and not any(lines) and not missing(sh, r, delayed=True):
            out.append((ALL_DONE_STYLE, " all done"))       # not when the rest is only delayed
        if i == len(shown) - 1 and rest:
            out.append((STATUS_STYLE, " +%d" % rest))
        out.append(("", "\n"))
    return out + [("", "\n")] * (per - len(shown))


_WEEK_LABEL = re.compile(r"^(1[0-2]|[1-9])\.[1-6]$")   # 周 labels: month.week ("12.2"), never a sum like 111.4


def _hcbi_net_cell(sh: dict, r: int, c: int, text: str):
    """(number, tail, style) for the hcbi log's two net cells, or None for any
    other cell. Only the number is highlighted and it has no sign, because the
    pink already marks a positive value.
    - "d" (C, =AA+Y-131, with the weekday in its number format, "-71 Th"): pink once
      the day hit HCBI_NET_TARGET, bold black short of it, unstyled after
      today; tail = the weekday, Th spelled K (JM 2026-12-07: "should follow
      the week summary (black or pink, not grey and green), and K for
      thursday", "the highlight shouldn't cover the day").
    - the hcb week's K-W sum in A, on its Wednesday (computed here, not the
      sheet's Sun-Sat cell; JM 2026-12-12): pink if positive, bold black at 0
      or below (JM 2026-12-07)."""
    if sh["name"] != "hcbi" or r < sh["header_rows"]:
        return None
    col = sh["cols"][c]
    if col == "A":
        if text.strip():
            # the sheet's Sun-Sat sum under its label: _tidy_hcbi blanks it at
            # load, but the book repaints today's row, so on a Monday it came
            # back, right above the caffeine and io sums
            if r and _num(text) is not None and _WEEK_LABEL.match(sh["rows"][r - 1][c][0].strip()):
                return "", "", ""
            return None
        v = _hcbi_kw_sum(sh, r)
        if v is not None:
            return "%d" % round(v), "", HCBI_NET_FILL if round(v) > 0 else "bold"
        v = _hcbi_caf_kw_sum(sh, r + 1)                 # the Tuesday: the week's caffeine, above its io sum
        if v is None:
            return None
        return "%d" % round(v), "", HCBI_CAF_FILL if round(v) >= 0 else HCBI_CAF_SHORT
    if col != "C":
        return None
    parts = text.split()
    if len(parts) != 2 or not parts[1].isalpha() or _num(parts[0]) is None:
        return None
    v = round(_num(parts[0]))
    today = sh.get("today_row")
    style = "" if today is None or r > today else HCBI_NET_FILL if v >= 0 else "bold"
    return "%d" % v, " " + _DOW_OLD.get(parts[1], parts[1]), style


def _hang(sh: dict, cols: int) -> int:
    """Blank cells in front of a row's continuation lines (0 on a FLUSH sheet)."""
    if sh["name"] in FLUSH:
        return 0
    w = 0
    for c in range(min(sh["frozen_cols"], len(sh["widths"]))):
        if w + sh["widths"][c] > cols:
            break
        w += sh["widths"][c]
    return w if w < cols // 2 else 0


def _cell_text(sh: dict, r: int, c: int, first_visible: int) -> str:
    cell = sh["rows"][r][c]
    if not cell[0] and len(cell) > 2 and r == first_visible and r - cell[2] >= 0:
        return sh["rows"][r - cell[2]][c][0]     # top of a merge is off-screen: show its label here
    return cell[0]


def _row(sh: dict, r: int, shown: list, cols: int, first_visible: int,
         zebra: bool = False, mark: tuple | None = None, indent: int = 0,
         blank: set | frozenset = frozenset()) -> list:
    """One line of row `r`: the columns in `shown`. `zebra` tints the unfilled
    cells (and the rest of the line); `mark` = (row, column) of today's date
    cell, drawn in TODAY_STYLE. `indent` blank cells lead a continuation line;
    the columns in `blank` draw their fill with no text."""
    out, used = ([("", " " * indent)], indent) if indent else ([], 0)
    styles, widths = sh["styles"], sh["widths"]
    for c in shown:
        cell = sh["rows"][r][c]
        bg, fg, bold, align = styles[cell[1]]
        w = min(widths[c], cols - used)
        if w <= 0:
            break
        text = "" if c in blank else _cell_text(sh, r, c, first_visible)
        net = _hcbi_net_cell(sh, r, c, text)
        if net and neon_grid.cwidth(net[0] + net[1]) <= w:
            plain = ("bg:" + ZEBRA_BG) if zebra else ""
            pad = " " * (w - neon_grid.cwidth(net[0] + net[1]))
            out += [(plain, pad), (net[2] or plain, net[0])] + ([(plain, net[1])] if net[1] else [])
            used += w
            continue
        if neon_grid.cwidth(text) > w and "," in text:
            text = text.replace(",", "")                      # 1,744 -> 1744 before clipping
        if neon_grid.cwidth(text) > w and text.lstrip("-").isdigit():
            text = "#" * w                                    # Excel's way: a cut-off integer reads as a wrong number
        text = _clip(text, w)
        pad = w - neon_grid.cwidth(text)
        if align == "r":
            text = " " * pad + text
        elif align == "c":
            text = " " * (pad // 2) + text + " " * (pad - pad // 2)
        elif pad:
            text = " " + text + " " * (pad - 1)               # Excel's cell padding: text never touches the cell to its left
        if zebra and not bg:
            bg = ZEBRA_BG
        style = " ".join(x for x in (("bg:" + bg) if bg else "", fg or "", "bold" if bold else "") if x)
        if c < sh["frozen_cols"] and r >= sh["header_rows"]:
            style = DATE_STYLE
        out.append((TODAY_STYLE if mark == (r, c) else style, text))
        used += w
    if zebra and used < cols:
        out.append(("bg:" + ZEBRA_BG, " " * (cols - used)))
    out.append(("", "\n"))
    return out
