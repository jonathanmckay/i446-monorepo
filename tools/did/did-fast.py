#!/usr/bin/env python3
"""did-fast.py — Fast /did pipeline replacing agent-based execution.

Handles parsing, routing, batched Excel writes, parallel Todoist closes,
and completed-today tracking. Prints JSON results to stdout.

Usage:
    python3 did-fast.py "新闻 10, hcmc 35, push"
    python3 did-fast.py --refresh-headers
    python3 did-fast.py --refresh-cache
"""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

# Phase timing (2026-12-16): one TSV line per run in ~/.cache/did-fast-timing.tsv
# (time, pid, total ms, "phase=ms ..." keyed by main()'s step numbers, argv),
# so a slow janus-mobile log can be attributed to a step instead of guessed
# at. "load" is import time up to main(). Never fails a run; off under pytest.
import atexit as _atexit
import time as _time
_PHASE_T0 = _time.perf_counter()
_PHASES: list = [("load", _PHASE_T0)]


def _phase(name: str) -> None:
    _PHASES.append((name, _time.perf_counter()))


def _write_phase_timing() -> None:
    try:
        if len(_PHASES) < 3 or os.environ.get("PYTEST_CURRENT_TEST"):
            return
        end = _time.perf_counter()
        marks = _PHASES + [("", end)]
        parts = ["%s=%d" % (marks[k][0], round((marks[k + 1][1] - marks[k][1]) * 1000))
                 for k in range(len(_PHASES))]
        line = "\t".join([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), str(os.getpid()),
                          str(round((end - _PHASE_T0) * 1000)), " ".join(parts),
                          " ".join(sys.argv[1:])[:200].replace("\t", " ").replace("\n", " ")])
        path = Path.home() / ".cache" / "did-fast-timing.tsv"
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


_atexit.register(_write_phase_timing)

# ---------------------------------------------------------------------------
# Paths & constants
# ---------------------------------------------------------------------------

HEADERS_PATH = Path.home() / ".claude/skills/did/headers.json"
_REAL_HEADERS_PATH = HEADERS_PATH   # refresh_headers never writes this one under pytest
import sys as _sys; _sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib")); import state_paths as _sp
import daytime as _daytime  # noqa: E402  shared "now"/"today" resolution — see lib/daytime.py
TASK_QUEUE_PATH = _sp.TASK_QUEUE


def _tz() -> ZoneInfo:
    """Live-resolved active timezone — see lib/daytime.py. Replaces the old
    TZ = ZoneInfo("America/Los_Angeles") constant, which stayed PT-anchored
    even when the device followed local time while traveling. Every
    date.today()/datetime.now() call in this file also routes through
    _daytime (today()/local_now()) for the same reason: a naive call
    reads whichever machine's OS clock actually executes it — correct on
    the traveler's own laptop if its OS TZ follows location, but wrong
    for any call that happens to run on ix (the home server, which never
    travels and stays on Pacific time) — e.g. janus-mobile invoking
    did-fast.py locally on ix. Found live 2026-08-26: Neon writes and
    /did defer-date resolution were landing on Ix's Pacific "today"
    instead of the traveler's actual current day."""
    return _daytime.active_zone()
_TOKEN_FILE = Path.home() / ".config/todoist/token"  # never hard-code: the old literal leaked via the public repo (2026-11-08)
TODOIST_TOKEN = _TOKEN_FILE.read_text().strip() if _TOKEN_FILE.exists() else os.environ.get("TODOIST_TOKEN", "")
TODOIST_BASE = "https://api.todoist.com/api/v1"
HEADERS_MAX_AGE_HOURS = 24
HEADERS_EMPTY_RETRY_SECS = 300  # a cache with no habits retries this often, not per call


def _due_datetime(task: dict) -> str:
    """RFC3339 datetime of a Todoist task's due WHEN it carries a time-of-day,
    else "". The unified v1 API puts the time either in a dedicated `datetime`
    field or inline in `date` (a value containing "T"); a plain YYYY-MM-DD has
    no time. dtd/web hide a timed due until that moment arrives today
    (later-today defer); `due` (date-only) still drives the <= today ordering,
    so this is a separate, additive field."""
    due = task.get("due") or {}
    dt = due.get("datetime")
    if dt:
        return str(dt)
    date = str(due.get("date") or "")
    return date if "T" in date else ""

# Import ix_osa (hyphenated filename → importlib)
_IX_PATH = Path.home() / ".claude/skills/_lib/ix-osa.py"
_IX_SPEC = importlib.util.spec_from_file_location("ix_osa", _IX_PATH)
_ix_mod = importlib.util.module_from_spec(_IX_SPEC)
sys.modules["ix_osa"] = _ix_mod  # register so dataclass resolution works
_IX_SPEC.loader.exec_module(_ix_mod)  # type: ignore[union-attr]
ix_run = _ix_mod.run

# All 0分 writes go through the excel-http daemon (localhost:9876 on ix) via
# lib/neon/excel so they land in the audit ledger with a `src` label and get
# chain-checked. Raw AppleScript 0分 writes are banned (2026-07-28 migration
# after the batch AppleScript path wrote +15+10 to 0分!R invisibly on 7/27);
# the no-raw-0fen regression test scans this file to enforce the ban. Since
# 2026-11-29 no sheet is written by a raw script: 0n, 1n+ and hcbi go through
# the daemon too, and a failed write fails.
from neon import excel as neon_excel  # noqa: E402 (path inserted above)
from neon import cols as neon_cols  # noqa: E402
from neon.rates import VARIABLE_1N_BASES, VARIABLE_SESSION_BONUS  # noqa: E402
import fen_split  # noqa: E402  "[N] @code [N] @code": one task, several domains
from neon import weeks as neon_weeks  # noqa: E402
from neon import week_fill as neon_week_fill  # noqa: E402
from blocks import BLOCK_START, is_future_block  # noqa: E402 (path inserted above)

# Import mark-completed
_MC_PATH = Path(__file__).parent / "mark-completed.py"
_MC_SPEC = importlib.util.spec_from_file_location("mark_completed", _MC_PATH)
mc = importlib.util.module_from_spec(_MC_SPEC)
_MC_SPEC.loader.exec_module(mc)  # type: ignore[union-attr]

# Import defer-fast (hyphenated filename → importlib) — reused for its
# create_task()/_dated_copy_content() helpers so an overdue-habit catch-up
# (below) can leave the same dated-child audit trail an explicit /defer
# would, instead of silently discarding the skipped occurrence. main() is
# guarded by `if __name__ == "__main__":` there, so importing it this way
# never touches sys.argv or runs its CLI.
_DF_PATH = Path(__file__).parent / "defer-fast.py"
_DF_SPEC = importlib.util.spec_from_file_location("defer_fast", _DF_PATH)
_df = importlib.util.module_from_spec(_DF_SPEC)
_DF_SPEC.loader.exec_module(_df)  # type: ignore[union-attr]

# ---------------------------------------------------------------------------
# Routing constants (from test_did_routing.py)
# ---------------------------------------------------------------------------

STOPWORDS = {"the", "a", "an", "to", "with", "and", "of"}
ALIASES = {"stats m5x2": "stats m5x2",
           # 0n headers renamed 2026-12-08 (JM): 1st hci → 大洗, 2nd hci → 小洗.
           # Old names still route, for muscle memory.
           "1st hci": "大洗", "2nd hci": "小洗",
           # The daily 夜neon card is named "evening hcmc"; the 0n header is
           # "night hcmc" (registry alias since 2026-07-25 — mirrored here so
           # DIRECT did-fast invocations, e.g. dtd's worker, route it too).
           "evening hcmc": "night hcmc",
           # The daily card was renamed "m5x2 stats and dashboard" on 11-10;
           # the 0n header stayed "m5x2 stats". Unaliased, the card closed as
           # a one-off: 0n!AC blank, [15] to 0分!T (bug 2026-11-15).
           "m5x2 stats and dashboard": "m5x2 stats",
           # "hit" is the habitual shorthand for hiit; without this it fell
           # to needs_agent (or, with @hcb, the variable path at 1x into
           # 0分!W) instead of 0n!AE, which hcbi!Y credits at 2x
           # (user report 2026-10-04).
           "hit": "hiit",
           # ontime (2026-12-12): the 0n header is one token so janus's
           # "<habit> N" direct write matches; the long names still route.
           "on time": "ontime", "kids on time": "ontime", "kids ontime": "ontime",
           "kids ready": "ontime", "准时": "ontime"}
# xk20/xk22/xk26 (kid-time with Theo/Ren/Rori) can legitimately fire several
# times a day (multiple play sessions) — each write must add to the day's
# running total, not overwrite it (bug 2026-08-16: a second same-day xk22
# completion was clobbering the first instead of accumulating).
CUMULATIVE_0N = {"问学", "xk20", "xk22", "xk26"}
# 0₦ habits whose cell holds 分, not minutes or a done mark (JM 2026-12-03,
# the daily NVC card: "marking it done gives 3 points, or if I say more points
# in the prompt then more are given"). 0n!AO (NVC) sums into 0分!X at 1分 a
# unit, so the cell IS the credit: a typed [N] or bare N sets it, the default
# otherwise. Never Toggl minutes or a timer's range (a 12-minute reflection is
# not 12分), never the past-day 1. Keyed by the normalized 0n header. Keep
# these names out of HABIT_PROJECT, or a typed [N] would also land in 0分.
# ontime (JM 2026-12-12, "kids dressed and ready on time"): 0n!AM, same
# SUM. The card is worth 15; its one-question form (tools/ontime/ontime.py)
# sends "ontime 20" when they were on time.
POINT_0N_DEFAULT = {"nvc": 3, "ontime": 15}
# Habits whose typed minutes are split in half across two 0n columns (odd
# minute to the first). "bigs" = generic time with both big kids.
# 琪琪中文 / 轩轩中文 = the per-kid daily Chinese cards (2026-11-08, replaced
# the shared 大孩子文学时间 card): a one-column "split" routes every minute
# to that kid's 0n column and closes the card itself.
SPLIT_HABITS = {"bigs": ("xk20", "xk22"), "琪琪中文": ("xk22",), "轩轩中文": ("xk20",)}
CUMULATIVE_1N = {}  # fixed increment per occurrence

# Variable tasks: points derived from timer duration, not fixed row-3 values
VARIABLE_0N = {"xk20", "xk22", "xk26", "xk88", "冥想", "o314", "hcmr", "其他人", "新闻",
               "night hcmc", "evening hcmc", "hiit"}  # evening hcmc = the card's name
# 0₦ habits exempt from the past-date→posthoc-flow rule (Step 0.1 below):
# every legitimate completion of these IS for the previous evening -- the
# user is asleep when the habit happens, so there's no same-day path at all.
# Forcing them through the generic past-date caution (designed to stop
# silent writes to old, possibly-forgotten rows) would make the ONLY way to
# log them the raw-AppleScript bypass 0t-fast.py's mark_night_hcmc already
# needed for exactly this reason (2026-08-19).
PAST_DATE_ALLOWED_0N = {"night hcmc", "evening hcmc"}
VARIABLE_1N = {"s897", "family", "relax {60}", "s+hcbp", "一起饭", "业写",
               "长冥想", "长o314", "aos", "1 kids nature"}
# Toggl tag → per-minute 1n+ habit it also earns (JM 2026-11-19: "make it so
# the tag is worth additional points when the did command is run"). An item
# typed "strategy deck 1955-2145 @i9 #业写 [100]" keeps its own [100] AND
# credits 业写 for the 110 minutes, as if ", 业写 110" had been typed with it.
# See tag_habit_companions.
# #relax (JM 2026-11-23): 1分/min to the weekly relax habit (个 column). The
# value is the ALIAS, never the header "relax {60}": the name is echoed in a
# "log it with ..." hint and a typed {60} would fire the 0g bonus.
# #放松 (JM 2026-11-30) is the same habit under its Chinese name, so it pays
# exactly what #relax pays, to the same 个 column.
TAG_1N_HABITS: dict[str, str] = {"业写": "业写", "relax": "relax", "放松": "relax"}
# A shared meal filed under an outside project (JM 2026-11-24: "一起饭 if it's
# in the s897 or 家 projects but has the xk87 tag gets the points it would for
# a family dinner together and also the 家 or family points"). 一起饭 already
# pays its own 15+1/m whatever the @project; with #xk87 the project's weekly
# habit is credited for the same minutes as well, as a companion (see
# tag_habit_companions). habit (alias-resolved) → {@project → companion habit}.
PROJECT_1N_COMPANIONS: dict[str, dict[str, str]] = {
    "一起饭": {"s897": "s897", "家": "family"},
}
PROJECT_COMPANION_TAG = "xk87"
# Exercise with someone (JM 2026-12-04, after tennis with Louisa: "counts as
# s+hcbp ... should also apply to xk20, xk22, s897, 家 tags as well on an hcbp
# time entry"). An @hcbp item carrying one of these tags keeps its own points
# and credits the weekly s+hcbp habit for the same minutes (1/m, hcb column).
# One credit per item however many of the tags it carries.
SOCIAL_HCBP_PROJECT = "hcbp"
SOCIAL_HCBP_TAGS = {"xk88", "xk20", "xk22", "s897", "家"}
SOCIAL_HCBP_HABIT = "s+hcbp"
# Domain tags stack (JM 2026-12-26: "the tags stack" ... "you should make that
# a single rule", after a movie @hcmc #家 #s897 #xk87 paid nothing for xk87).
# One rule for every entry, whatever its @project: each domain tag pays
# 1分/min to its own domain, on top of the entry's own points.
#   #家, #s897  the domain's weekly habit for the minutes (week cell + its 0分
#               column), as a companion: DOMAIN_TAG_HABITS.
#   #xk87       xk87 has no weekly habit: a points-only 1分/min in the xk87 0分
#               column, as an extra column on the item itself (fen_extra).
# A tag that names the entry's OWN domain adds nothing (#s897 on @s897, #xk87
# on @xk87 or a kid code, either tag on a split that already pays that code).
# The xk87 bonus is for task / ad-hoc entries only: a 0n or 1n habit (一起饭,
# family, a meal) pays through its own rule and its column.
# This replaced three special cases of 2026-12-06 (@hcbp #xk87 → s897 habit +
# xk87 bonus; @s897 #xk87 → bonus; nothing anywhere else): exercise tagged
# #xk87 no longer pays s897 unless it is tagged #s897 too.
DOMAIN_TAG_HABITS: dict[str, str] = {"家": "family", "s897": "s897"}
XK87_TAG = "xk87"
XK87_OWN_PROJECTS = {"xk87", "xk20", "xk22", "xk26"}
# Nature time with the kids (JM 2026-12-06, biking @xk87 #自然 showed 1x): an
# item tagged #自然 under @xk87 or a kid code keeps its own points and credits
# the weekly "1 kids nature" habit for the same minutes. Not on other projects
# (a solo hike is not kids' outdoor time). That header has no 0分 column of its
# own, so as a companion its points go to xk87 (X); a typed "1 kids nature"
# is unchanged.
NATURE_TAG = "自然"
NATURE_PROJECTS = {"xk87", "xk20", "xk22", "xk26"}
NATURE_HABIT = "1 kids nature"
COMPANION_FEN_COL = {"1 kids nature": "X"}
# Points formulas from 1n+ row 5 ("expected points"): value = base + rate×min.
# Default rate is 1/min ("1/m"); entries here override (".5/m", "15+1/m").
# Keys are header_normalize()d (lowercase).
# 业写 is 4/3 a minute (60 min → 80分; JM 2026-11-19, sheet row 5 "1.3333/m").
VARIABLE_1N_RATES: dict[str, float] = {"长冥想": 0.5, "长o314": 0.5, "业写": 4 / 3}
# Habits whose 1n+ week cell records the BASE points per occurrence, not the
# minutes (2026-10-24, JM: "if I do /did on 一起饭 I want 15分 to go to the 1n
# ... and then the number of minutes goes direct on the day in the xk87
# general column"). The day still gets base + minutes, written as two terms
# ("+15+30") so the 0分 formula shows which part came from the 1n habit.
BASE_IN_CELL_1N = {"一起饭"}
# Default points when completed with no minutes at all (falls back to base).
VARIABLE_1N_DEFAULTS: dict[str, int] = {}
# 长 ("long") habits: duration-based with a MINIMUM THRESHOLD (2026-07-30).
# Minutes come from today's Toggl entries for the BASE activity (o314 / 冥想,
# not the 长-name). Below `min` minutes the habit does not credit at all
# (result step "skipped"). At/above it, points = rate×minutes (the .5/m in
# VARIABLE_1N_RATES → minutes/2) and the POINTS append to BOTH the 1n+ week
# cell (unlike other variable habits, which record minutes there) and the
# 0分 domain column.
# "toggl" may be a single name or a tuple of names whose Toggl minutes are
# summed together (2026-07-31: hcmr entries count toward 长o314's same
# 30-minute bucket as o314 itself — see ZERO_N_ALIASES, hcmr is treated as
# the same underlying activity as o314, just a different Toggl description).
THRESHOLD_1N: dict[str, dict] = {
    "长o314": {"toggl": ("o314", "hcmr"), "min": 30},
    "长冥想": {"toggl": "冥想", "min": 30},
}
# Kid nicknames are the kid habit itself: "/did 熙熙 20" = "/did xk26 20"
# (2026-11-07). Rewritten at parse, so cumulative/variable checks see xk26.
_sys.path.insert(0, str(Path.home() / "i446-monorepo"))
from mcp.toggl_server.config import KID_ALIASES  # noqa: E402
ALIASES.update(KID_ALIASES)

# 0₦ habit name aliases (2026-07-31): "hcmr" is the same underlying activity
# as "o314", just a different Toggl description -- a /did completion on an
# hcmr entry writes into o314's own 0n column (AQ) rather than needing a
# column of its own. Resolved once, right before the 0n header lookup;
# toggl_minutes_for(item.name) (which records THIS entry's own duration)
# still uses the unaliased name so hcmr's actual minutes get read from its
# own Toggl entries, not o314's.
ZERO_N_ALIASES: dict[str, str] = {"hcmr": "o314"}

# o314 and hcmr are one activity, so AQ holds the DAY's total of both
# (2026-11-03, lib/neon/long_bonus.py): a bare completion SETS it to today's
# Toggl o314+hcmr minutes; a typed value or HHMM-HHMM range is one session
# and ADDS to it. (Before this an hcmr completion overwrote AQ with hcmr's
# own minutes and a second session overwrote the first.)
O314_FAMILY = {"o314", "hcmr"}
# 冥想's AR works the same way (JM 2026-11-06): sessions of 10, 18 and 17 left
# AR at 17, and the day's 45m never reached the 30m 长冥想 bonus.
DAY_TOTAL_0N = O314_FAMILY | {"冥想"}
# A long-session weekly habit is earned from its base 0n habit's day total
# (JM 2026-11-03): "/did long o314" is "/did o314", and the 长o314 bonus
# follows from AQ's before/after change (_long_bonus_results), so the two
# paths can never credit the same minutes twice.
LONG_TO_BASE_0N: dict[str, str] = {"长o314": "o314", "长冥想": "冥想"}


def _adds_0n(w) -> bool:
    """True when this 0n write ADDS to the cell instead of setting it."""
    name = w.item.name
    if name in CUMULATIVE_0N:
        return True
    return (name.lower() in DAY_TOTAL_0N
            and (w.item.time_range is not None or w.item.time_value is not None))


def variable_1n_points(resolved_1n: str, minutes: int) -> int:
    """Points for a variable 1n+ habit given minutes: base + rate×minutes."""
    base = VARIABLE_1N_BASES.get(resolved_1n, 0)
    rate = VARIABLE_1N_RATES.get(resolved_1n, 1.0)
    return base + int(round(rate * minutes))

# 0₦ habit → Toggl project code (for time_range Toggl entries)
HABIT_PROJECT: dict[str, str] = {
    "wake up": "hcb", "hiit": "hcb", "bio": "hcb",
    "新闻": "hcmc", "hcmc": "hcmc", "night hcmc": "hcmc",
    "词汇": "hcmc",
    "冥想": "hcm", "o314": "hcm", "hcmr": "hcm", "其他人": "hcm",
    "早餐": "家", "问学": "家",
    # Kid time files under xk87 + the kid tag (toggl_cli, 2026-11-07).
    "xk88": "xk88", "xk20": "xk20", "xk22": "xk22", "xk26": "xk26",
    "睡觉": "睡觉",
    "startup": "g245", "0g": "g245", "tmrw": "g245",
    "i444": "i9", "teams": "i9", "slack github": "i9", "ibx i9": "i9", "stats i9": "i9",
    "m5x2 stats": "m5x2", "ibx m5x2": "m5x2", "slack m5x2": "m5x2",
}

# Variable task keyword → (domain label, 0分 column)
VARIABLE_DOMAIN: dict[str, tuple[str, str]] = {
    "bio": ("hcb", "W"),
    "startup": ("g245", "T"),
    "walk": ("hcb", "W"),
    "run": ("hcb", "W"),
    "nap": ("hcb", "W"),
    "lunch": ("家", "X"),
    "dinner": ("家", "X"),
    "bball": ("hcbp", "W"),
    "math": ("xk87", "X"),
    "english": ("xk87", "X"),
    "中文": ("xk87", "X"),
}
# Teaching sessions (VARIABLE_SESSION_BONUS, lib/neon/rates.py) skip the by-name
# Todoist match: "math" would otherwise fully overlap "goodnight math & lights
# out [15]" and close that card instead of pricing the session.

# Habits that also write to the hcbi sheet (append +N to formula).
# key = habit name (lowercase), value = hcbi column letter
HCBI_HABITS: dict[str, str] = {
    "bball": "Y",
}
# 1n+ header aliases: map variant names to actual 1n+ headers
ONENEON_ALIASES: dict[str, str] = {
    "1 hcbp": "1 hcb",
    "家": "family",
    "relax": "relax {60}",
    "放松": "relax {60}",   # Chinese name for relax (JM 2026-11-30), like 业写 / 其他人
    "一起吃": "一起饭",
    "一起发": "一起饭",   # IME slip: janus asked for points, Haiku filed it under 家
    "long o314": "长o314",
    # Card is "1 groceries" but the 1n+ header is bare "groceries" — without
    # this the completion closed the card and silently skipped the column
    # write (found by neon-task-checksum's first run, 2026-07-26).
    "1 groceries": "groceries",
    # NOT here: "schedule 社+hcbp" / "社+hcbp". That weekly card is the
    # SCHEDULING of social exercise; "s+hcbp" is the doing (minutes, 1/m).
    # Aliased together 12-10 to 12-17, closing the scheduling card wrote the
    # 1n+ s+hcbp week cell and dtd asked it for minutes. JM 2026-12-17:
    # "decouple the 'sh' task from s+hcbp, since one is scheduling the other
    # is doing"; its [N] goes to the hcb column as an ordinary task's does.
}

ANNOT_RE = re.compile(r"[\[\(\{][^\]\)\}]*[\]\)\}]")


def time_range_minutes(start: str, end: str) -> int:
    """Compute duration in minutes from HHMM-HHMM."""
    sh, sm = int(start[:2]), int(start[2:])
    eh, em = int(end[:2]), int(end[2:])
    return (eh * 60 + em) - (sh * 60 + sm)


def target_date_iso(target_date: Optional[str], today: date) -> str:
    """Resolve a parsed "M/D" target_date (or None, meaning today) to an ISO
    date string, picking last year when that M/D hasn't happened yet this
    year (e.g. parsing "12/31" on 1/2 means last New Year's Eve, not a date
    11 months in the future)."""
    if not target_date:
        return today.isoformat()
    month, day = (int(p) for p in target_date.split("/"))
    year = today.year
    if (month, day) > (today.month, today.day):
        year -= 1
    return date(year, month, day).isoformat()
PUNCT_RE = re.compile(r"[^\w\s一-鿿]+", re.UNICODE)
TIME_RANGE_RE = re.compile(r"(\d{4})-(\d{4})")
# A single credit above this is only taken when explicit ([N], {N}, +N, a 分
# log): inferred minutes-as-points this large is a parse slip or a forgotten
# timer (2026-10-22: +2028 from a year in the task text). Shared with janus.
try:
    from janus_done import MAX_INFERRED_POINTS  # noqa: E402
except Exception:  # noqa: BLE001
    MAX_INFERRED_POINTS = 500
# SQUARE brackets only. {N} is the 0g bonus and flows via item.curly_points →
# column Q; matching braces here made every completed {N} goal credit its
# DOMAIN column too — a silent double-count on top of the Q credit (bug
# 2026-07-27: "what earned me the +30+20+20+10 in hcb?" — three of the four
# were {N} duplicates).
POINTS_RE = re.compile(r"\[(\d+)\]")
# "[1/m]" / "[.5/m]" / "[15+1/m]" — display-only rate markers on variable 1n+
# cards. Stripped before routing (the rates themselves live in
# VARIABLE_1N_RATES/BASES, keyed by header).
RATE_ANNOT_RE = re.compile(r"\s*\[[0-9.+]*/m\]")

# 1n+ task name → 0分 column mapping (updated 2026.04.28 after 9-column removal)
ONENEON_TO_0FEN: dict[str, str] = {
    "1s": "T", "1g": "T", "1 hpm": "R", "s+hcbp": "W",
    "1 f692": "Z", "1 f693": "R", "1 m7": "R", "1 i9": "R",
    # 1 -1n was "P" until 2026-10-25: P is the -1₦ ritual column, which the
    # build-order daemon's block-turnover reconcile REWRITES every block from
    # ritual scores, so the weekly card's +15 vanished at the next turnover
    # (10-19: appended 07:16, wiped 08:00). Weekly g245 reviews credit T.
    "1 -2g": "T", "1 vm+li+msgr": "R", "1 -1n": "T",
    "1 f694 i9": "R", "1 f694 m5x2": "S", "1 xk88": "Y", "1 xk87": "X",
    "1 xk87 wknd": "X", "1 s897": "Y", "1 hcbc": "W", "1 hcme": "V",
    "一起饭": "X", "family": "X", "s897": "Y",
    "relax {60}": "T", "业写": "R",
    "长冥想": "V", "长o314": "V",
    "groceries": "W",  # hcb (user choice 2026-10-05, first /1n backfill)
    "1 cal": "T",      # g245 (Todoist label; 2026-10-21 "1 cal didn't give points")
}


def calc_week_mw(d: date) -> str:
    """M.W label of the 1n+ row for the Sun-Sat week containing `d`.

    2026-10-01 fix: the 1n+ sheet's col B is a 4-4-5 fiscal-week ladder
    (Sundays fill 52 slots chronologically; months 3/6/9/12 hold 5 rows),
    NOT "which Sunday of the calendar month". The old calendar count
    diverged after any non-quarter-end month with 5 Sundays: from
    2026-08-30 every weekly habit landed one row above its real week
    (Sep 27 week → '9.4' instead of '9.5'). See lib/neon/weeks.py.
    """
    return neon_weeks.fiscal_week_label(d)

# Project tag → 0分 column mapping (updated 2026.04.28 after 9-column
# removal). Stored as Todoist "labels" in the API, but functionally these
# are project/domain codes (i9, m5x2, ...) — call them "project tags" or
# "projects" in prose, not "labels", to match how every other tool here
# (dtd, /tg, /todo's @code) already talks about them.
# Leading signed points token of the 分 log form (see ParsedItem.points_log).
POINTS_LOG_RE = re.compile(r"^([+-]\d+)(?=\s|$)")


def points_log_records(fast: list, names: list, points: dict) -> tuple:
    """(names, points, log_points) for completed-today: every 分-log item moves
    from its plain note to mc.points_log_key(note), so the record can never
    equal a card's name. log_points ADD to the day's (two "+15" with one note
    are 30). A log with no note records nothing."""
    logs = {r.item.name for r in fast if r.item.points_log}
    if not logs:
        return names, points, {}
    points = dict(points)
    log_points = {}
    for n in logs:
        pts, key = points.pop(n, None), mc.points_log_key(n)
        if pts and key:
            log_points[key] = pts
    names = [k for k in (mc.points_log_key(n) if n in logs else n for n in names) if k]
    return names, points, log_points


def is_points_log_run(items: list) -> bool:
    """True when EVERY parsed item is a bare 分 log — the whole run then
    behaves as --points-only (no rituals/Todoist/posthoc) and never stops a
    running Toggl timer (a points log is not a task completion)."""
    return bool(items) and all(getattr(it, "points_log", False) for it in items)


def _fen_pts_ok(r) -> bool:
    """A 分 log may be negative ("-15 @m5x2"); everything else must be > 0."""
    return r.fen_points != 0 if r.item.points_log else r.fen_points > 0


LABEL_TO_0FEN = {
    "0g": "Q",   # the 0g column itself — reachable from a 分 log ("-10 0g")
    "i9": "R", "i447": "R", "f693": "R", "f694": "R",
    "m5x2": "S",
    "g245": "T", "infra": "T", "cc": "T",
    # h335 (career) credits 个 (JM 2026-10-26: "note that it maps to 个 in neon").
    "h335": "T",
    # m828 (non-profit) had no column: @m828 items fell to needs_agent and
    # dtd web silently dropped them. Credited to 个 (user choice 2026-10-05).
    "m828": "T",
    "hcmc": "U",
    "hcm": "V", "hci": "V",
    "hcb": "W",
    # hcbp points are NOT appended to 0分!W directly: they go to hcbi!Y (the
    # sheet's own hcbp column), which 0分!W's formula already sums
    # (=hcbi!AA+hcbi!Y+...). Same reason HCBI_HABITS skip the 0分 append
    # (bug 2026-08-10). The "hcbi:" prefix marks the route; step 5 of main()
    # diverts it into the hcbi append batch (user request 2026-09-28: "if I
    # mention hcbp as the category, it should go to hcbi column Y, not the
    # main hcb column").
    "hcbp": "hcbi:Y",
    "xk87": "X", "xk88": "X",
    # xk20 / xk22 (time with Theo / Ren) as DOMAINS (user request
    # 2026-10-02): a Todoist card labelled xk20, or "... @xk20", logs its
    # MINUTES into the kid's own 0n column (header "xk20" -> AJ, "xk22" ->
    # AK — resolved by header, never a hardcoded letter), cumulatively,
    # exactly like "/did xk20 20" does. 0n!AZ sums those columns and 0分!X
    # is ='0n'!AZ, so the minutes already reach the xk points column at a
    # point per minute — the card's [N] is therefore NOT appended to 0分
    # (that would double count; see synth_kid_time_writes for how [N] is
    # used as a minutes fallback instead). The "0n:" prefix marks the route;
    # main() gates the 0分 append off for it, same as the "hcbi:" route.
    # xk26 (Rori) joined 2026-11-05 with janus @xk20/22/26 (config.SUBPROJECTS).
    "xk20": "0n:xk20", "xk22": "0n:xk22", "xk26": "0n:xk26",
    "s897": "Y",
    # 家 (extended family) had no column: "thanksgiving [120] @家 [180] @s897
    # [120] @xk87" typed into janus fell to needs_agent because the first
    # pair's code is the item's domain (JM 2026-11-29). Credited to xk (X),
    # the column the `family` habit and lunch/dinner already use.
    "家": "X",
}

def _habit_domain(name: str) -> Optional[str]:
    """Domain code of the habit `name` names (config/tasks.json via
    lib/registry), or None. Never raises."""
    try:
        import registry  # noqa: PLC0415  lib/ is on sys.path above
        h = registry.get_habit(name.strip())
        return h.domain if h and h.domain else None
    except Exception:  # noqa: BLE001
        return None


HCBI_ROUTE_PREFIX = "hcbi:"
ZERO_N_ROUTE_PREFIX = "0n:"


def _hcbi_item_credits(r) -> list:
    """What one routed item adds to the hcbi sheet: [(col, amount, kind)],
    kind "pts" for an hcbi-routed domain's points (hcbp -> Y) or "mins" for
    an HCBI_HABITS minutes log (bball -> Y). At most one credit per column:
    "bball 60 @hcbp" is both at once, and writing both put +60+60 in hcbi!Y
    (2026-12-16, the phone's swipe adds the entry's @project). The habit's
    amount is the typed or timed minutes, else the item's points (a bball
    point is a minute); never write_value, whose default 1 is a done mark and
    landed as a stray +1 from a bare "bball"."""
    out = []
    dom_col = _hcbi_domain_col(r.fen_col)
    if (dom_col and _fen_pts_ok(r)
            and not (r.step == "1n" and not r.is_variable_1n)):
        out.append((dom_col, r.fen_points, "pts"))
    hcbi_col = HCBI_HABITS.get(r.item.name.lower())
    if hcbi_col and all(c != hcbi_col for c, _, _ in out):
        mins = r.item.time_value or (r.fen_points if _fen_pts_ok(r) else 0) or 0
        if mins > 0:
            out.append((hcbi_col, mins, "mins"))
    return out


def _0n_domain_header(fen_col) -> Optional[str]:
    """0n header name when `fen_col` is a "0n:<header>" route (a domain
    whose credit is MINUTES in a 0n column, e.g. xk20 -> AJ), else None."""
    if isinstance(fen_col, str) and fen_col.startswith(ZERO_N_ROUTE_PREFIX):
        return fen_col[len(ZERO_N_ROUTE_PREFIX):]
    return None


def _hcbi_domain_col(fen_col) -> Optional[str]:
    """hcbi column letter when `fen_col` is an "hcbi:<col>" route (a domain
    whose points live on the hcbi sheet, e.g. hcbp -> Y), else None."""
    if isinstance(fen_col, str) and fen_col.startswith(HCBI_ROUTE_PREFIX):
        return fen_col[len(HCBI_ROUTE_PREFIX):]
    return None


def _project_fen_col(labels) -> str:
    """0分 column for a matched Todoist task's project tag(s). Falls back to
    个 (self/personal — the catch-all for a task with NO project tag
    attached at all) when none of the task's tags resolve, so an untagged
    task's points still land somewhere instead of silently vanishing
    (2026-08-15 user report: "add ability to right swipe time entries [30]"
    had zero project tags — Todoist closed fine, but the 30 points were
    never written to Neon, no error, nothing, because fen_col stayed None
    and the write was just skipped). The fallback's column is resolved via
    neon_cols.domain_col — never hardcode it: this exact file already got
    burned once hardcoding a 0分 letter (the 2026-08-13 "[20] landed in
    dead column AA instead of i9's real column R" bug)."""
    for lbl in labels:
        if lbl in LABEL_TO_0FEN:
            return LABEL_TO_0FEN[lbl]
    return neon_cols.domain_col("0分", "个")


def _first_fen_label(labels) -> Optional[str]:
    """The task's own domain: its first project tag that resolves to a 0分
    column (None when none does -> _project_fen_col's 个 fallback)."""
    for lbl in labels or []:
        if lbl in LABEL_TO_0FEN:
            return lbl
    return None


def _known_code(code: Optional[str]) -> bool:
    """A @code that resolves to a 0分 column (project-tag map or
    neon-cols.json's domain aliases). "@posthoc", "@2026-10-31" and typos
    are not codes: a [N] bound to one is credited like a bare [N]."""
    if not code:
        return False
    if code in LABEL_TO_0FEN:
        return True
    try:
        neon_cols.domain_col("0分", code)
        return True
    except (KeyError, Exception):  # noqa: BLE001
        return False


def _code_fen_col(code: Optional[str]) -> str:
    """0分 column for one @code of a split: the project-tag map first, then
    neon-cols.json's domain aliases, then 个 (the same catch-all an untagged
    task gets). Never a hardcoded letter (see _project_fen_col)."""
    if code and code in LABEL_TO_0FEN:
        return LABEL_TO_0FEN[code]
    if code and _known_code(code):
        return neon_cols.domain_col("0分", code)
    return neon_cols.domain_col("0分", "个")


def _split_credit(splits, default_code: Optional[str]) -> tuple[str, int, list]:
    """(fen_col, fen_points, fen_extra) for a per-domain split: the first
    domain's column and points, then [(col, pts)] for the others. Merged by
    COLUMN, not by code (i9 and i447 both credit R): the excel-http
    idempotency key is per task+day+column, so two appends to one column
    would have had the second dropped as a replay. An unknown code falls back
    to the task's own domain, with a warning."""
    merged: dict[str, int] = {}
    for n, code in splits:
        if code is not None and not _known_code(code):
            print(f"⚠ @{code}: not a 分 domain; its {n} go to the task's own domain",
                  file=sys.stderr)
            code = None
        col = _code_fen_col(code if code is not None else default_code)
        merged[col] = merged.get(col, 0) + n
    cols = list(merged.items())
    if not cols:
        return _code_fen_col(default_code), 0, []
    (first_col, first_pts), rest = cols[0], cols[1:]
    return first_col, first_pts, rest


GROUP_JOURNAL = _sp.STATE_DIR / "group-decrements.jsonl"


def _group_live_content(task: dict) -> None:
    """A group parent's [N] is its REMAINING value and is rewritten every time
    one of its subtasks is paid (lib/dtd_groups.py, 2026-11-23), so the cached
    content can be stale by the time JM closes the parent. Re-read it once,
    in place, before any points are worked out from it. Only for tasks
    carrying the group label; a failed read keeps the cached content."""
    try:
        import dtd_groups
        if dtd_groups.GROUP_LABEL not in (task.get("labels") or []) or task.get("_group_live"):
            return
        live = _fetch_task_by_id(str(task.get("id")))
        if live and live.get("content"):
            task["content"] = live["content"]
        task["_group_live"] = True
    except Exception:  # noqa: BLE001 — never block a completion on this
        pass


def _group_decrements(fast: list, close_results: dict, defer_results: dict,
                      uncredited: set, day: str, *, journal=None,
                      get_task=None, update_task=None) -> dict:
    """After the 分 batch landed: for every paid subtask, take what was paid
    off its parent's remaining [N]. Returns {task id: record} for the ones
    that changed the parent (so the output can carry them to undo-fast).
    Idempotent per (child, day), so a retried run cannot take twice."""
    out: dict = {}
    try:
        import dtd_groups
        import todoist as _tdl
    except Exception as e:  # noqa: BLE001
        print(f"WARN groups unavailable: {e}", file=sys.stderr)
        return out
    get_task = get_task or _tdl.get_task
    update_task = update_task or (lambda i, body: _tdl._request("POST", f"/tasks/{i}", body))
    for r in fast:
        tt = r.todoist_task or {}
        tid, pid = str(tt.get("id") or ""), str(tt.get("parent_id") or "")
        if not tid or not pid or tid in out or r.item.name in uncredited:
            continue
        closed = close_results.get(tt.get("id"), (False, None))[0]
        deferred = defer_results.get(tt.get("id"), (False, None))[0]
        if not (closed or deferred):
            continue
        paid = int(round(sum((x.fen_points or 0) + sum(p for _, p in x.fen_extra)
                             for x in fast
                             if str((x.todoist_task or {}).get("id") or "") == tid
                             and x.item.name not in uncredited)))
        try:
            rec = dtd_groups.decrement_parent(
                tid, pid, paid, day if closed else f"{day}:defer",
                journal=journal or GROUP_JOURNAL, get_task=get_task, update_task=update_task)
        except Exception as e:  # noqa: BLE001
            print(f"WARN group decrement {tid}: {e}", file=sys.stderr)
            continue
        if rec.get("status") == "ok":
            out[tid] = {"parent": rec["parent"], "key": rec["key"], "taken": rec["taken"],
                        "parent_content": rec.get("after", "")}
        elif rec.get("status") == "error":
            print(f"WARN group decrement {tid}: {rec.get('why')}", file=sys.stderr)
    return out


def _task_credit(item, task: dict) -> tuple[int, str, list]:
    """(fen_points, fen_col, fen_extra) for a matched Todoist task: the
    typed split wins, then a typed [N] total (one column), then the task's
    own content, which may itself be a "[N] @code [N] @code" split."""
    _group_live_content(task)
    default_code = _first_fen_label(task.get("labels", []))
    content = task.get("content", "")
    # An explicit kid route (@xk20/@xk22/@xk26) beats the card's own label
    # (JM 2026-11-05): "playground with theo @xk20" fuzzy-matching an xk87
    # card still puts its minutes in Theo's 0n column, not 0分!X.
    if _0n_domain_header(LABEL_TO_0FEN.get(item.project_override or "")):
        return (item.points_override or sum(n for n, _ in fen_split.parse_points(content)),
                LABEL_TO_0FEN[item.project_override], [])
    if item.points_split:
        col, pts, extra = _split_credit(item.points_split, item.project_override or default_code)
        return pts, col, extra
    pairs = fen_split.parse_points(content)
    if item.points_override:
        if len(pairs) >= 2 and item.defer_date:
            # Partial completion of a split task: credit exactly the shares
            # that defer_todoist_task's deduction takes off (pairs in
            # order), never the label's column for another domain's share.
            _, taken = fen_split.take_points(content, item.points_override)
            if taken:
                col, pts, extra = _split_credit(taken, default_code)
                return pts, col, extra
        if len(pairs) >= 2 and item.points_override == sum(n for n, _ in pairs):
            # The task's own total typed back (mobile janus appends
            # "[total] @project" to every /done): keep the content's split.
            col, pts, extra = _split_credit(pairs, default_code)
            return pts, col, extra
        return item.points_override, _project_fen_col(task.get("labels", [])), []
    if len(pairs) <= 1:
        pts = pairs[0][0] if pairs else 0
        return pts, _project_fen_col(task.get("labels", [])), []
    col, pts, extra = _split_credit(pairs, default_code)
    return pts, col, extra


# ---------------------------------------------------------------------------
# Tokenization & matching
# ---------------------------------------------------------------------------

def tokenize(text: str) -> list[str]:
    text = text.lower()
    text = ANNOT_RE.sub(" ", text)
    text = text.replace("'", "").replace("\u2019", "")
    text = PUNCT_RE.sub(" ", text)
    return [t for t in text.split() if t and t not in STOPWORDS]


def dash_normalize(s: str) -> str:
    return s.replace(" - ", " ")


def header_normalize(s: str) -> str:
    """Normalize a habit name for header lookup: collapse hyphens, dashes, and
    runs of whitespace into a single space; lowercase. So `wake-up`, `Wake Up`,
    and `wake — up` all map to `wake up`."""
    import re as _re
    return _re.sub(r"[\s\-—–]+", " ", s).strip().lower()


_TOGGL_TODAY: Optional[list] = None  # one fetch per invocation


def _ensure_toggl_key() -> None:
    """toggl_api reads TOGGL_API_KEY from env at import; only toggl_cli.py
    self-loads it from ~/.claude.json. When did-fast imports toggl_api
    directly in a shell without the env var (Claude sessions, launchd), every
    request 403s and toggl_minutes_for silently returns None (found
    2026-07-30 — 长o314 read as 0m despite 36m of entries). Replicate the
    CLI's loader before the import."""
    import os
    if os.environ.get("TOGGL_API_KEY"):
        return
    try:
        import json as _json
        cfg = _json.load(open(os.path.expanduser("~/.claude.json")))
        key = (cfg.get("mcpServers", {}).get("toggl_server", {})
               .get("env", {}).get("TOGGL_API_KEY", ""))
        if key:
            os.environ["TOGGL_API_KEY"] = key
        os.environ.setdefault("TOGGL_WORKSPACE_ID", "2092616")
    except Exception:
        pass


def toggl_minutes_for(name) -> Optional[int]:
    """Sum today's Toggl minutes for entries whose description matches `name`
    (header-normalized equality), including the running entry's elapsed time.
    `name` may be a single string or an iterable of strings/aliases whose
    minutes are summed together (2026-07-31: 长o314's threshold sums both
    "o314" and "hcmr" entries as the same underlying activity).

    Feature (2026-07-24): completing a 0₦ habit in dtd with no typed value
    should record how long it actually took — the user usually has a Toggl
    entry with the same name — instead of a flat 1. Returns None when Toggl
    is unreachable or nothing matches (caller falls back to 1), so dtd keeps
    working offline.
    """
    global _TOGGL_TODAY
    try:
        if _TOGGL_TODAY is None:
            sys.path.insert(0, str(Path.home() / "i446-monorepo"))
            _ensure_toggl_key()
            from mcp.toggl_server import toggl_api
            today = _daytime.today()
            _TOGGL_TODAY = toggl_api.get_entries(
                start_date=today.isoformat(),
                end_date=(today + timedelta(days=1)).isoformat()) or []
        names = (name,) if isinstance(name, str) else tuple(name)
        targets = {header_normalize(n) for n in names}
        secs = 0.0
        for e in _TOGGL_TODAY:
            if header_normalize(e.get("description") or "") not in targets:
                continue
            dur = e.get("duration") or 0
            if dur < 0:  # running entry: elapsed = now - start
                st = datetime.fromisoformat(
                    e["start"].replace("Z", "+00:00"))
                dur = (datetime.now(st.tzinfo) - st).total_seconds()
            secs += max(0, dur)
        minutes = round(secs / 60)
        return minutes if minutes > 0 else None
    except Exception:
        return None


def overlap_ratio(query_tokens: list[str], task_tokens: list[str]) -> float:
    if not query_tokens:
        return 0.0
    task_set = set(task_tokens)
    return sum(1 for t in query_tokens if t in task_set) / len(query_tokens)


def match_todoist_task(query: str, tasks: list[dict],
                       preferred_id: str | None = None,
                       require_labels: set[str] | None = None) -> Optional[dict]:
    """Find best Todoist task match using word overlap.

    preferred_id (dtd's collision-proof path): if given and a task in `tasks`
    carries that id, return it directly — the EXACT row the user selected, so a
    duplicate task name can't complete the wrong instance (2026-07-12).

    require_labels: when preferred_id isn't in `tasks` (stale cache, or a
    different bucket), the fetched-by-id fallback below only counts as a
    match if it actually carries one of these labels. Without this check, a
    caller searching a NARROW bucket (e.g. Step 0.2's 1neon-only tasks) would
    accept ANY task with that id as "found" — including one from a totally
    unrelated bucket. That happened for real (2026-07-30): completing a
    one-off `/-1g` goal card literally named "1 s897 {5}" (project 0g, label
    `#-1g`) also matched the 1n+ habit header "1 s897" by name; Step 0.2 asked
    match_todoist_task to find the matching *1neon* card to close, the
    goal-card id wasn't in that bucket, and the unconditional id-fetch
    fallback returned the goal card anyway — so did-fast believed it had
    found and closed the weekly 1neon card and never searched for the real
    one, which sat open/overdue forever. Falling through to the name search
    below (instead of trusting an out-of-bucket id) finds the real one.
    """
    if preferred_id:
        for task in tasks:
            if str(task.get("id")) == str(preferred_id):
                return task
        # Not in this bucket (stale task-queue cache, or the row came from a
        # different bucket): fetch the exact task rather than dropping to the
        # name match below, which can pick a DIFFERENT same-named instance
        # (2026-07-24: completing an overdue "AoS" one-off copy name-matched
        # the recurring parent instead — wrong task, and its future due date
        # then tripped the already-done-today close guard).
        fetched = _fetch_task_by_id(preferred_id)
        if fetched and (require_labels is None
                        or set(fetched.get("labels") or []) & require_labels):
            return fetched
    queries = [query]
    alias = ALIASES.get(query.strip().lower())
    if alias and alias != query.strip().lower():
        queries.append(alias)

    best_score, best_task = (0.0, 0.0), None
    for q in queries:
        q_tokens = tokenize(dash_normalize(q))
        if not q_tokens:
            continue
        q_set = set(q_tokens)
        for task in tasks:
            c_tokens = tokenize(dash_normalize(task["content"]))
            ratio = overlap_ratio(q_tokens, c_tokens)
            # Tiebreak on task-side coverage: when two tasks share the query's
            # tokens equally (e.g. "stats" matches both "stats" and "m5x2
            # stats"), prefer the task with fewer leftover tokens — the exact
            # match — instead of whichever happened to be iterated first.
            task_cov = (sum(1 for t in c_tokens if t in q_set) / len(c_tokens)
                        if c_tokens else 0.0)
            score = (ratio, task_cov)
            if score > best_score:
                best_score, best_task = score, task

    threshold = 0.4 if len(tasks) == 1 else 0.6
    return best_task if best_score[0] >= threshold else None


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

@dataclass
class ParsedItem:
    raw: str
    name: str
    time_value: Optional[int] = None
    target_date: Optional[str] = None  # M/D
    points_override: Optional[int] = None
    curly_points: Optional[int] = None  # {N} triggers 0g bonus
    # Typed "[N] @code [N] @code" (JM 2026-11-01, lib/fen_split.py): the
    # per-domain split, in order; a (n, None) entry is a bare [N] that takes
    # the item's own domain. points_override holds the total when set.
    points_split: Optional[list] = None
    # "+10 Neon off ledger (5)" (JM 2026-11-01): a task typed into janus
    # with its 分 and the minutes just spent on it. Not a 分 log: it gets a
    # Toggl entry for the last (M) minutes, a posthoc record and the points,
    # and with no @code the points go to 个.
    quick_task: bool = False
    time_range: Optional[tuple[str, str]] = None  # (HHMM, HHMM)
    project_override: Optional[str] = None
    defer_date: Optional[str] = None  # ISO date (YYYY-MM-DD) for partial completion
    toggl_tags: list = None  # #tag tokens → Toggl tags
    bonus_points: Optional[int] = None  # +N bonus points added on top of computed value
    block_override: Optional[str] = None  # explicit 地支 block (e.g. "巳") this completion happened in
    block_inferred: bool = False  # block_override came from the HHMM-HHMM range, not a typed glyph
    # Per-block split of a long per-minute entry (JM 2026-11-01, see
    # split_results_by_block): split_of = the parent's full (HHMM, HHMM)
    # range, split_part = (index, count) of this segment.
    split_of: Optional[tuple] = None
    split_part: Optional[tuple] = None
    # --rate: the [N] on this run came from a typed per-minute rate (".5/m"
    # at janus's points prompt), so it is still a per-minute credit.
    rate_based: bool = False
    # "+90 @m5x2 monthly sync" / "-15 @m5x2 late fee": a bare 分 log — signed
    # points to a domain column with a free-text note. The note goes ONLY
    # into the 分 log (neon ledger src + completed-today); no Todoist task,
    # no posthoc card, no timer stop (user request 2026-09-18).
    points_log: bool = False
    # Set on the 1n+ habit item synthesized from a #tag (TAG_1N_HABITS): the
    # name of the tagged item whose minutes it carries. It shares that item's
    # range but must never create, trim or stop a Toggl entry of its own.
    tag_companion_of: Optional[str] = None


def parse_input(raw: str) -> list[ParsedItem]:
    """Split on comma/semicolon, parse each item."""
    # A once-only value ("{30}!", see ONCE_VALUE_RE) reads as the plain value.
    raw = re.sub(r"(\{\d+\}|\[\d+\])!", r"\1", raw or "")
    today = _daytime.today()
    today_md = f"{today.month}/{today.day}"

    # Check for trailing date
    parts = raw.rstrip().split()
    target_date = today_md
    if parts and parts[-1] == "yesterday":
        yesterday = today - timedelta(days=1)
        target_date = f"{yesterday.month}/{yesterday.day}"
        raw = " ".join(parts[:-1])
    elif parts and re.fullmatch(r"\d{1,2}/\d{1,2}", parts[-1]):
        target_date = parts[-1]
        raw = " ".join(parts[:-1])

    items = []
    # Split on ASCII , ; AND their fullwidth forms ，； — a fullwidth comma from
    # CJK input used to leave two items lumped into one (e.g. "睡觉，0744 xk22").
    for chunk in re.split(r"[,;，；]", raw):
        chunk = chunk.strip()
        if not chunk:
            continue

        item = ParsedItem(raw=chunk, name=chunk, target_date=target_date)

        # 分 log form: a LEADING signed points token ("+90 …", "-15 …").
        # Consumed here, before the bonus (+N) regex below can see it, so
        # the sign survives and the rest of the chunk is the note.
        pl = POINTS_LOG_RE.match(chunk)
        if pl:
            item.points_log = True
            item.points_override = int(pl.group(1))
            chunk = chunk[pl.end():].strip()
            item.name = chunk
            # Quick task (JM 2026-11-01): "+10 Neon off ledger (5)" = I did
            # this for the last 5 minutes and it is worth 10分. A trailing
            # (M) turns the 分 log into a real completion over now-M..now:
            # Toggl entry, posthoc record, points (个 unless @code).
            qm = re.search(r"\((\d+)\)\s*$", chunk)
            if qm and item.points_override > 0 and int(qm.group(1)) > 0:
                _now = _daytime.local_now()
                _start = _now - timedelta(minutes=int(qm.group(1)))
                if _start.date() != _now.date():
                    _start = _now.replace(hour=0, minute=0)  # never cross midnight
                item.time_range = (_start.strftime("%H%M"), _now.strftime("%H%M"))
                item.points_log = False
                item.quick_task = True
                chunk = chunk[:qm.start()].strip()
                item.name = chunk

        # Extract --defer flag (--tmrw, --tomorrow, --Mon, --Jun 15, etc.)
        defer_match = re.search(r"--(\S+(?:\s+\d{1,2})?)\s*$", chunk)
        if defer_match:
            defer_raw = defer_match.group(1).strip()
            chunk = chunk[:defer_match.start()].strip()
            # Resolve defer date
            _today = _daytime.today()
            dl = defer_raw.lower()
            if dl in ("tmrw", "tomorrow"):
                item.defer_date = (_today + timedelta(days=1)).isoformat()
            elif dl in ("mon", "monday"):
                days_ahead = (0 - _today.weekday()) % 7 or 7
                item.defer_date = (_today + timedelta(days=days_ahead)).isoformat()
            elif dl in ("tue", "tuesday"):
                days_ahead = (1 - _today.weekday()) % 7 or 7
                item.defer_date = (_today + timedelta(days=days_ahead)).isoformat()
            elif dl in ("wed", "wednesday"):
                days_ahead = (2 - _today.weekday()) % 7 or 7
                item.defer_date = (_today + timedelta(days=days_ahead)).isoformat()
            elif dl in ("thu", "thursday"):
                days_ahead = (3 - _today.weekday()) % 7 or 7
                item.defer_date = (_today + timedelta(days=days_ahead)).isoformat()
            elif dl in ("fri", "friday"):
                days_ahead = (4 - _today.weekday()) % 7 or 7
                item.defer_date = (_today + timedelta(days=days_ahead)).isoformat()
            else:
                # Try "Mon DD" or "Month DD" (e.g. "Jun 15", "Jan 3")
                try:
                    from dateutil import parser as _dp
                    parsed = _dp.parse(defer_raw, default=datetime(_today.year, 1, 1))
                    if parsed.date() <= _today:
                        parsed = parsed.replace(year=_today.year + 1)
                    item.defer_date = parsed.date().isoformat()
                except Exception:
                    # Last resort: try as ISO date
                    try:
                        datetime.fromisoformat(defer_raw)
                        item.defer_date = defer_raw
                    except ValueError:
                        pass  # ignore unparseable defer

        # Extract #tag tokens → Toggl tags (e.g. #-2, #focus). #😈 too: the
        # agent marker on an entry a sweep created must survive the log that
        # prices it (2026-12-25: a priced /-1t fill read as JM's own entry).
        tag_matches = re.findall(r"#(-?\w+|😈)", chunk)
        if tag_matches:
            item.toggl_tags = tag_matches
            chunk = re.sub(r"\s*#(?:-?\w+|😈)", "", chunk).strip()

        # Extract "[N] @code" pairs (a multi-domain split, lib/fen_split.py)
        # BEFORE the lone-@project step below: that step would otherwise eat
        # the first pair's @code and leave "[30] [10] @i9". The first pair's
        # code is the item's domain (same as today's "[30] @i9"); a bare
        # @code elsewhere in the chunk still wins below.
        # Only a REAL split (two or more [N]) takes this path: a lone
        # "[40] @家" is today's "points + project override" form (mobile janus
        # sends the task TOTAL that way) and must keep crediting the task's
        # own label, exactly as before.
        _pairs = list(fen_split.TYPED_PAIR_RE.finditer(chunk))
        if _pairs and len(re.findall(r"\[\d+\]", chunk)) >= 2:
            item.points_split = [(int(m.group(1)), m.group(2)) for m in _pairs]
            item.project_override = _pairs[0].group(2)
            chunk = " ".join(fen_split.TYPED_PAIR_RE.sub(" ", chunk).split())

        # Extract @project override
        at_match = re.search(r"@(\w+)", chunk)
        if at_match:
            item.project_override = at_match.group(1)
            chunk = chunk[:at_match.start()] + chunk[at_match.end():]
            chunk = chunk.strip()
        # Any further @token (a split task's codes ride along in the Toggl
        # description, e.g. "x @h335 @i9 1000-1030") is not part of the name.
        if "@" in chunk:
            chunk = " ".join(re.sub(r"(?<!\S)@\S+", "", chunk).split())

        # Extract {N} curly points
        curly_match = re.search(r"\{(\d+)\}", chunk)
        if curly_match:
            item.curly_points = int(curly_match.group(1))
            item.points_override = item.curly_points
            chunk = chunk[:curly_match.start()] + chunk[curly_match.end():]
            chunk = chunk.strip()

        # Extract [N] points override
        bracket_match = re.search(r"\[(\d+)\]", chunk)
        if bracket_match:
            item.points_override = int(bracket_match.group(1))
            chunk = chunk[:bracket_match.start()] + chunk[bracket_match.end():]
            chunk = chunk.strip()
            if item.points_split is not None:
                # A bare [N] next to "[N] @code" pairs: its own share, to the
                # item's domain. points_override becomes the total.
                item.points_split.append((item.points_override, None))
        if item.points_split is not None:
            item.points_override = sum(n for n, _ in item.points_split)

        # Extract an explicit block override: a bare, standalone trailing
        # 地支 glyph (e.g. "1 kids nature 巳") means "this happened in 巳,
        # not whichever block is current" — points get credited to that
        # block's 0分!G:O cell instead of defaulting to the current block.
        # Standalone-token only, matching /todo's identical block-glyph rule
        # (see tools/did/*.py callers of this field) — never pull the glyph
        # out of a word that merely contains one of these characters.
        _chunk_words = chunk.split()
        if _chunk_words and _chunk_words[-1] in "卯辰巳午未申酉戌亥" and len(_chunk_words[-1]) == 1:
            item.block_override = _chunk_words[-1]
            chunk = " ".join(_chunk_words[:-1]).strip()

        # Drop display-only "[1/m]" rate markers so they can't ride into the
        # habit name and break header matching (feature 2026-07-25).
        chunk = RATE_ANNOT_RE.sub("", chunk).strip()

        # Extract +N bonus points
        bonus_match = re.search(r"\+(\d+)\b", chunk)
        if bonus_match:
            item.bonus_points = int(bonus_match.group(1))
            chunk = chunk[:bonus_match.start()] + chunk[bonus_match.end():]
            chunk = chunk.strip()

        # Extract HHMM-HHMM time range
        tr_match = TIME_RANGE_RE.search(chunk)
        if tr_match:
            item.time_range = (tr_match.group(1), tr_match.group(2))
            chunk = chunk[:tr_match.start()] + chunk[tr_match.end():]
            chunk = chunk.strip()

        # Extract trailing number as time value. Not when a HHMM-HHMM range
        # was given: the range IS the time, so a trailing number left over is
        # part of the task's own text (2026-10-22: janus /done sent "set up
        # quarterly readjustment 2028 1922-1956 @i9" and the year was
        # credited as +2028 分 to 0分!R).
        name_parts = chunk.split()
        if item.time_range is not None:
            pass
        elif len(name_parts) >= 2 and name_parts[-1].isdigit():
            num = int(name_parts[-1])
            remaining_name = " ".join(name_parts[:-1]).lower()
            # 4-digit HHMM for variable 0₦ habits (e.g. "xk22 1823" = started at 18:23)
            # Only for VARIABLE_0N habits where the number is always minutes, not points
            if (len(name_parts[-1]) == 4
                    and 0 <= num // 100 <= 23 and 0 <= num % 100 <= 59
                    and ALIASES.get(remaining_name, remaining_name)
                    in {v.lower() for v in VARIABLE_0N}):
                now = _daytime.local_now()
                start_h, start_m = num // 100, num % 100
                start_min = start_h * 60 + start_m
                now_min = now.hour * 60 + now.minute
                delta_min = now_min - start_min
                if delta_min < 0:  # crossed midnight since the HHMM was typed
                    delta_min += 24 * 60
                item.time_value = max(1, delta_min)
            else:
                item.time_value = num
            chunk = " ".join(name_parts[:-1])
        # Extract leading number as time value (e.g. "46 xk88") but only
        # when the remainder is a known variable 0₦ column — otherwise
        # "1 xk88" would wrongly strip the "1" instead of matching the
        # 1n+ header "1 xk88".
        elif len(name_parts) >= 2 and name_parts[0].isdigit():
            remainder = " ".join(name_parts[1:]).lower()
            if ALIASES.get(remainder, remainder) in {v.lower() for v in VARIABLE_0N}:
                num = int(name_parts[0])
                if len(name_parts[0]) == 4 and 0 <= num // 100 <= 23 and 0 <= num % 100 <= 59:
                    now = _daytime.local_now()
                    start_h, start_m = num // 100, num % 100
                    start_min = start_h * 60 + start_m
                    now_min = now.hour * 60 + now.minute
                    delta_min = now_min - start_min
                    if delta_min < 0:  # crossed midnight since the HHMM was typed
                        delta_min += 24 * 60
                    item.time_value = max(1, delta_min)
                else:
                    item.time_value = num
                chunk = " ".join(name_parts[1:])

        # Apply aliases
        lower = chunk.strip().lower()
        if lower in ALIASES:
            chunk = ALIASES[lower]

        item.name = chunk.strip()
        items.append(item)

    return items


# ---------------------------------------------------------------------------
# Header cache
# ---------------------------------------------------------------------------

def load_headers() -> dict:
    """Load headers.json, auto-refresh if stale or missing."""
    import time as _time
    if HEADERS_PATH.exists():
        data = json.loads(HEADERS_PATH.read_text())
        refreshed = data.get("refreshed", "")
        if refreshed:
            try:
                age = _daytime.local_now() - datetime.fromisoformat(refreshed)
                if age.total_seconds() < HEADERS_MAX_AGE_HOURS * 3600 and (
                        (data.get("0n") and data.get("1n"))
                        or _time.time() - HEADERS_PATH.stat().st_mtime < HEADERS_EMPTY_RETRY_SECS):
                    return data
            except (ValueError, TypeError):
                # TypeError: an existing headers.json on disk may still carry
                # a naive "refreshed" timestamp written before this file's
                # datetime.now() calls were switched to the tz-aware
                # _daytime.local_now() — naive minus aware raises TypeError,
                # not ValueError. Treat it as stale (falls through to a
                # refresh) rather than crashing the caller.
                pass
    return refresh_headers()


# Row-1 header ranges: 0n columns 1..62 (keyed by 1-based column number) and
# 1n+ columns C..AN (keyed by letter). Same cells the old AppleScript walked.
HEADERS_0N_RANGE = "A1:BJ1"
HEADERS_1N_RANGE = "C1:AO1"
HEADERS_1N_FIRST_COL = 3  # C


def _header_name(cell) -> str:
    """Header text as the old AppleScript reader kept it: the first line only
    (its per-line output parser dropped whatever followed a line break inside
    a cell), trailing whitespace removed, leading whitespace kept."""
    return re.split(r"[\r\n]", str(cell or ""), maxsplit=1)[0].rstrip()


def _read_header_row(sheet: str, rng: str, width: int) -> list:
    """Row 1 of `sheet` over `rng` as at most `width` cell texts, via
    excel-http. Raises RuntimeError when the daemon does not answer with that
    one row (unreachable, Excel error, reads refused behind queued writes)."""
    resp = neon_excel.read_range(sheet, rng)
    if not isinstance(resp, dict) or resp.get("ok") is not True:
        err = resp.get("error") if isinstance(resp, dict) else None
        raise RuntimeError(f"{sheet}!{rng}: {err or 'no usable reply from excel-http'}")
    rows = resp.get("rows") or []
    if len(rows) != 1 or not isinstance(rows[0], list):
        raise RuntimeError(f"{sheet}!{rng}: expected 1 row, got {len(rows)}")
    # Cells are indexed from the range's first column, so a row that stops
    # early still maps every header it has to the right column.
    return rows[0][:width]


def refresh_headers() -> dict:
    """Read 0n and 1n+ row 1 headers through the excel-http daemon (two
    /read_range calls; 2026-11-25, was one raw AppleScript)."""
    try:
        row_0n = _read_header_row("0n", HEADERS_0N_RANGE, 62)
        row_1n = _read_header_row("1n+", HEADERS_1N_RANGE, 38)
    except Exception as e:  # noqa: BLE001 — same exit the failed osascript took
        print(f"ERROR: refresh_headers failed: {e}", file=sys.stderr)
        sys.exit(3)

    headers_0n: dict[str, int] = {}
    headers_1n: dict[str, str] = {}
    for col_num, cell in enumerate(row_0n, start=1):
        name = _header_name(cell)
        if name:
            headers_0n[name.lower()] = col_num
    for col_num, cell in enumerate(row_1n, start=HEADERS_1N_FIRST_COL):
        name = _header_name(cell)
        if name:
            headers_1n[name.lower()] = neon_cols.col_letter(col_num)  # column letter

    # Exit 0 with nothing read must not replace good headers: for 24 h every
    # habit would look unknown (bug 2026-11-05: janus asked for points on 一起饭).
    if not (headers_0n and headers_1n):
        print("ERROR: refresh_headers read no headers; keeping the last good set",
              file=sys.stderr)
        try:
            prev = json.loads(HEADERS_PATH.read_text())
        except (OSError, ValueError):
            prev = {}
        headers_0n, headers_1n = prev.get("0n") or {}, prev.get("1n") or {}

    # A read that comes back with under half the headers the last good set
    # had is not the sheet: keep the old set (2026-12-29: a janus test's
    # mocked read_range answered this refresh once the cache passed 24 h, and
    # five fixture cells replaced 56 habit columns here and, by Syncthing, on Ix).
    try:
        prev = json.loads(HEADERS_PATH.read_text())
    except (OSError, ValueError):
        prev = {}
    p0, p1 = prev.get("0n") or {}, prev.get("1n") or {}
    if (len(headers_0n) * 2 < len(p0)) or (len(headers_1n) * 2 < len(p1)):
        print(f"ERROR: refresh_headers read {len(headers_0n)}+{len(headers_1n)} headers, "
              f"under half the last good {len(p0)}+{len(p1)}; keeping the last good set",
              file=sys.stderr)
        headers_0n, headers_1n = p0, p1

    data = {
        "refreshed": _daytime.local_now().isoformat(),
        "0n": headers_0n,
        "1n": headers_1n,
    }
    # A test run never writes the real cache: only a path a test redirected.
    if os.environ.get("PYTEST_CURRENT_TEST") and HEADERS_PATH == _REAL_HEADERS_PATH:
        return data
    HEADERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    HEADERS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return data


# ---------------------------------------------------------------------------
# Task queue cache
# ---------------------------------------------------------------------------

def load_task_queue() -> dict:
    if not TASK_QUEUE_PATH.exists():
        return {}
    return json.loads(TASK_QUEUE_PATH.read_text())


def _defer_refresh() -> bool:
    """True when the caller will refresh the task cache itself, debounced.

    dtd's FIFO worker sets DIDFAST_DEFER_REFRESH=1: it runs did-fast once per
    completion, strictly serially, and the ~4s blocking refresh_task_queue()
    inside every ritual / d359 close was dead time on that queue (measured
    2026-10-02: a ritual landed 5-9s after the keypress, the next queued one
    19s). The worker fires ONE backgrounded --refresh-cache once the FIFO
    goes idle instead. Every other caller (/did, /inbound, janus) keeps the
    inline refresh, so a goal/ritual still surfaces at once for them."""
    return os.environ.get("DIDFAST_DEFER_REFRESH", "") == "1"


def refresh_task_queue(block: bool = False) -> dict:
    """Fetch 0neon + 1neon + 夜neon + 関键路径 from Todoist, rebuild cache.
    Uses a file lock to prevent concurrent refreshes from clobbering each other.

    block=False (opportunistic callers): if another refresh holds the lock, skip
    and return the existing cache — piling up redundant refreshes is pointless.

    block=True (an EXPLICIT 'refresh now' — the --refresh-cache CLI that /0g,
    /-1g etc. rely on to surface a just-created goal): WAIT for the in-flight
    refresh, then run. Skipping here silently returned the stale cache, so a goal
    created moments earlier didn't reach dtd until the periodic daemon's next
    cycle (~3min) — the 'I did 0g but it didn't show at once' bug (2026-07-01)."""
    import fcntl
    lock_path = TASK_QUEUE_PATH.with_suffix(".lock")
    lock_fd = open(lock_path, "w")
    if block:
        # Bounded wait instead of an unbounded LOCK_EX: if the current holder
        # is itself stalled (e.g. a prior refresh stuck on a dead network),
        # an infinite block here makes every explicit refresh pile up behind
        # it forever (observed: 6+ did-fast processes jammed on this one lock).
        # Poll non-blocking up to a cap, then give up and return the existing
        # cache rather than wedge the caller.
        import time
        try:
            wait_cap = int(os.environ.get("DIDFAST_LOCK_WAIT_SECS", "20"))
        except ValueError:
            wait_cap = 20
        deadline = time.monotonic() + max(1, wait_cap)
        got = False
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except (IOError, OSError):
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.25)
        if not got:
            print("WARN: refresh_task_queue gave up waiting for the lock "
                  f"(> {wait_cap}s) -- returning existing cache", file=sys.stderr)
            lock_fd.close()
            if TASK_QUEUE_PATH.exists():
                return json.loads(TASK_QUEUE_PATH.read_text())
            return {}
    else:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (IOError, OSError):
            # Non-blocking: another refresh is already running → return existing.
            print("WARN: refresh_task_queue skipped (lock held by another process)", file=sys.stderr)
            lock_fd.close()
            if TASK_QUEUE_PATH.exists():
                return json.loads(TASK_QUEUE_PATH.read_text())
            return {}
    try:
        return _refresh_task_queue_inner()
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        lock_fd.close()

CLAIMS_ROOT = Path.home() / "vault" / "z_ibx" / "agent-claims"
CLAIM_UNION_MAX = 12   # direct GETs per refresh; a claim storm must not stall it


def _live_claim_ids(root: Path) -> list[str]:
    """Ids of claims an agent is still on (not released, not agent-done), in
    this host's store and every remote/<host>/ mirror."""
    out: list[str] = []
    try:
        dirs = [root] + sorted(d for d in (root / "remote").iterdir() if d.is_dir())
    except OSError:
        dirs = [root]
    for d in dirs:
        try:
            files = sorted(d.glob("*.json"))
        except OSError:
            continue
        for f in files:
            if f.name == "panes.json" or f.stem in out:
                continue
            try:
                state = (d / f"{f.stem}.state").read_text().split()[0]
            except (OSError, IndexError):
                state = "idle"
            if state not in ("released", "done"):
                out.append(f.stem)
    return out


def _pid(t: dict) -> dict:
    """{"parent_id": id} for a Todoist subtask, {} for a top-level task, to
    splat into a shaped row. Groups (lib/dtd_groups.py, 2026-11-23) need the
    parent on every row; top-level rows stay byte-identical to before."""
    pid = (t or {}).get("parent_id")
    return {"parent_id": str(pid)} if pid else {}


def _link(t: dict) -> dict:
    """{"link": url} from content or description (dtd_link.task_link), to
    splat into a shaped row next to _pid (bug 2026-12-02)."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from dtd_link import task_link
        return task_link(t)
    except Exception:  # noqa: BLE001  a row without its link beats no row
        return {}


def union_claimed_tasks(today: list, known_ids: set, today_iso: str,
                        root: Path | None = None, get=None, extra_ids=None) -> list:
    """Append to `today` every task a session is working on that the fetch did
    not return, read straight from /tasks/{id}. Returns what was added.

    Bug 2026-11-15: `/d <new task>` on Ix created an unlabeled task due today;
    the today|overdue FILTER index lags minutes behind creation (same lag the
    -1neon union works around), so a refresh seconds later missed it, and on
    Straylight nothing refetched `today` at all. The claim record names the id,
    and the single-task endpoint is fresh at once. Only open tasks due today or
    earlier join: a claimed backlog task stays out of today's list."""
    live = root is None
    root = root or CLAIMS_ROOT
    get = get or _todoist_request
    added = []
    # Just-created tasks (lib/recent_adds.py, dtd subtask mode 2026-12-06) go
    # first, before the cap, so a claim storm cannot crowd them out.
    try:
        import recent_adds
        # Live file only on the real path (root unset); tests pass extra_ids.
        _recent = list(extra_ids) if extra_ids is not None else (recent_adds.ids() if live else [])
    except Exception:  # noqa: BLE001
        _recent = []
    _ids = list(dict.fromkeys(_recent + _live_claim_ids(root)))
    for tid in [i for i in _ids if i not in known_ids][:CLAIM_UNION_MAX]:
        try:
            status, body = get(f"{TODOIST_BASE}/tasks/{tid}", "GET")
            t = json.loads(body) if status == 200 else {}
        except Exception:  # noqa: BLE001 — unreachable or gone: leave it out
            continue
        due = (t.get("due") or {}).get("date", "") if t.get("due") else ""
        if not t.get("id") or t.get("checked") or not due or due[:10] > today_iso:
            continue
        row = {"id": t["id"], "content": t.get("content", ""),
               "labels": t.get("labels", []), "priority": t.get("priority", "p4"),
               "due": due, "due_datetime": _due_datetime(t),
               "due_string": (t.get("due") or {}).get("string", "") or "",
               "recurring": bool((t.get("due") or {}).get("is_recurring")),
               **_pid(t), **_link(t)}
        today.append(row)
        known_ids.add(t["id"])
        added.append(row)
    return added


def _refresh_task_queue_inner() -> dict:
    """Inner refresh logic, called under file lock."""
    labels = ["0neon", "1neon", "%E5%A4%9Cneon", "%E5%85%B3%E9%94%AE%E8%B7%AF%E5%BE%84"]
    keys = ["0neon", "1neon", "夜neon", "关键路径"]
    results = {}

    # Cross-host completions (2026-08-21 bug: "dtd on ix web still shows daily
    # tasks I finished in dtd on Straylight"). A task closed in dtd on ANOTHER
    # machine mirrors its completed-today record into the synced vault; pull
    # those in NOW, before closed_today_ids is computed below, so a habit closed
    # on one host is hidden in dtd served from another. Without this, ix's
    # closed_today_ids only ever holds ix-local completions, and a recurring
    # habit (whose Todoist due merely advances to tomorrow on close — it's never
    # marked `checked`) is caught by neither the id-hide nor the due-hide.
    try:
        mc.absorb_remote()
    except Exception as e:  # noqa: BLE001 — a sync-merge miss must not fail refresh
        print(f"WARN: absorb_remote skipped: {e}", file=sys.stderr)

    def fetch_label(label):
        url = f"{TODOIST_BASE}/tasks?label={label}&limit=200"
        req = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {TODOIST_TOKEN}",
        })
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read())
                tasks = data.get("results", data) if isinstance(data, dict) else data
                return [{"id": t["id"], "content": t["content"],
                         "labels": t.get("labels", []),
                         "priority": t.get("priority", "p4"),
                         "due": t.get("due", {}).get("date", "") if t.get("due") else "",
                         "due_datetime": _due_datetime(t),
                         "due_string": (t.get("due") or {}).get("string", "") or "",
                         "recurring": bool((t.get("due") or {}).get("is_recurring")),
                         **_pid(t), **_link(t)}
                        for t in tasks]
        except Exception as e:
            print(f"WARN: fetch {label}: {e}", file=sys.stderr)
            return []

    def fetch_today():
        """Fetch all tasks due today or overdue (no label filter), with pagination and retry."""
        from urllib.parse import quote
        all_tasks = []
        filt = "today | overdue"
        cursor = None
        for _ in range(5):  # max 5 pages
            url = f"{TODOIST_BASE}/tasks/filter?query={quote(filt)}&limit=200"
            if cursor:
                url += f"&cursor={cursor}"
            req = urllib.request.Request(url, headers={
                "Authorization": f"Bearer {TODOIST_TOKEN}",
            })
            success = False
            for attempt in range(3):  # retry each page up to 3 times
                try:
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        raw = json.loads(resp.read())
                    success = True
                    break
                except Exception as e:
                    print(f"WARN: fetch today page (attempt {attempt+1}): {e}", file=sys.stderr)
                    if attempt < 2:
                        import time; time.sleep(1)
            if not success:
                return None  # signal total failure
            tasks = raw if isinstance(raw, list) else raw.get("results", [])
            for t in tasks:
                all_tasks.append({
                    "id": t.get("id", ""),
                    "content": t.get("content", ""),
                    "labels": t.get("labels", []),
                    "priority": t.get("priority", "p4"),
                    "due": t.get("due", {}).get("date", "") if t.get("due") else "",
                    "due_datetime": _due_datetime(t),
                    "due_string": (t.get("due") or {}).get("string", "") or "",
                    "recurring": bool(t.get("due", {}).get("is_recurring")) if t.get("due") else False,
                    **_pid(t), **_link(t),
                })
            cursor = raw.get("next_cursor") if isinstance(raw, dict) else None
            if not cursor:
                break
        return all_tasks

    # Fetch labels in parallel, then fetch today AFTER (not concurrent).
    # Running all 6+ requests simultaneously triggers Todoist rate limiting,
    # which intermittently returns empty results for fetch_today.
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {pool.submit(fetch_label, lbl): key for lbl, key in zip(labels, keys)}
        for future in as_completed(futures):
            results[futures[future]] = future.result()
    # Live label dues, read before the keep-old guard below can swap an empty
    # fetch for the previous cache (lib/task_queue_filter.drop_moved_on).
    import task_queue_filter
    fresh_label_due = task_queue_filter.fresh_due(results)
    # Now fetch today sequentially (no rate-limit contention)
    today_result = fetch_today()
    # Filter out tasks with due date in the future — Todoist's "today | overdue"
    # returns recurring tasks whose next occurrence is future, inflating the count.
    if today_result:
        today_iso = _daytime.local_now().strftime("%Y-%m-%d")
        today_result = [t for t in today_result
                        if t.get("due") and t["due"] <= today_iso]

    # Atomic write: only update "today" if the fetch fully succeeded
    # Protect "today": if fetch returned empty/None but old cache had data, retry once then keep old
    old_cache: dict = {}
    if TASK_QUEUE_PATH.exists():
        try:
            old_cache = json.loads(TASK_QUEUE_PATH.read_text())
        except Exception:
            pass
    old_today = old_cache.get("today", [])

    # Ids already completed today (e.g. -1neon rituals closed via run_ritual,
    # which records into completed-today.json). Computed once here and reused
    # below by the -1neon union's own candidate check. Applied to old_today
    # BEFORE it can become a blind fallback (below): unlike the -1neon
    # union's carry-forward, which re-verifies each candidate's live status,
    # a flaky/empty fetch_today() previously fell back to old_today wholesale
    # with no such check, silently resurrecting already-closed tasks —
    # including -1neon rituals — every refresh thereafter (2026-08-11 bug:
    # "-1n tasks rendering in dtd web even though I've done them").
    _today_str = _daytime.local_now().strftime("%Y-%m-%d")
    closed_today_ids: set = set()
    try:
        _ctj = mc._load(mc.COMPLETED)
        if _ctj.get("date") == _today_str:
            closed_today_ids = {str(v) for v in (_ctj.get("ids") or {}).values()}
    except Exception:
        pass
    if closed_today_ids:
        old_today = [t for t in old_today if str(t.get("id")) not in closed_today_ids]

    # Keep-old guard for the label buckets (2026-07-26): under rate limiting
    # Todoist intermittently returns EMPTY results with a 200 — the exact
    # failure mode fetch_today already guards. An empty label bucket written
    # here wiped every row of that tier from dtd until the next refresh
    # (user report: "complete one -1n task, the others disappear for ~10s" —
    # same class, see the -1neon union guard below). An empty fetch with a
    # non-empty old bucket is far more likely a flake than a real all-closed.
    for _k in keys:
        if not results.get(_k) and old_cache.get(_k):
            print(f"WARN: {_k} fetch empty, keeping {len(old_cache[_k])} cached", file=sys.stderr)
            results[_k] = old_cache[_k]

    if today_result and len(today_result) > 0:
        results["today"] = today_result
    elif old_today:
        # Retry once before giving up
        print(f"WARN: fetch_today returned {len(today_result) if today_result is not None else 'None'}, retrying...", file=sys.stderr)
        import time; time.sleep(2)
        retry_result = fetch_today()
        if retry_result and len(retry_result) > 0:
            results["today"] = retry_result
            print(f"  retry succeeded: {len(retry_result)} tasks", file=sys.stderr)
        else:
            results["today"] = old_today
            print(f"  retry also failed, keeping {len(old_today)} from cache", file=sys.stderr)
    else:
        results["today"] = today_result or []

    # Union the -1neon block-ritual cards in via the DIRECT label endpoint.
    # The daemon (re)creates these 5 cards at each 2h boundary; they reach the
    # cache ONLY through fetch_today's "today | overdue" FILTER query, whose
    # index lags minutes behind task creation — so a boundary refresh fired
    # ~30-90s after the daemon made the cards returned stale results and the new
    # block's -1n cards didn't surface in dtd until the next ~3min daemon cycle
    # (the "dtd won't auto-refresh at block turnover" bug, 2026-07-09). The
    # /tasks?label=-1neon endpoint is fresh within seconds, so fetching it
    # directly and merging (dedup by id, due<=today) closes the gap. -1neon is
    # deliberately NOT a top-level cache key (dtd reads ritual cards from
    # `today`), so union rather than add a bucket.
    try:
        today_iso = _daytime.local_now().strftime("%Y-%m-%d")
        # Block-boundary gate for BOTH carry-forward paths below (empty and
        # partial fetch): cards the daemon retired at a boundary must never
        # outlive their block, no matter how the flaky fetch failed. Originally
        # added 2026-07-28 for the partial-fetch branch only; the empty-fetch
        # branch below stayed ungated and could resurrect an already
        # deleted/closed previous-block card indefinitely (each refresh's
        # carry-forward becomes the next refresh's old_cache) — the
        # "dupe -1n tasks in dtd" bug (2026-07-30), where a fully empty
        # -1neon fetch right after a boundary carried the just-retired
        # (and separately auto-triage-mangled) previous block's -1g/-1ibx/-1l
        # forward alongside the new block's freshly created bare cards.
        _now = _daytime.local_now()
        try:
            _upd = datetime.fromisoformat(old_cache.get("updated", ""))
            same_block = (_upd.date() == _now.date()
                          and _upd.hour // 2 == _now.hour // 2)
        except (ValueError, TypeError):
            same_block = False
        neg1 = fetch_label("-1neon")
        missing_reason = "empty" if not neg1 else "partial"
        # A card in old_today but absent from a fresh fetch is ambiguous: a
        # genuine 5xx/rate flake (undercounted, still open) or a card the
        # daemon legitimately deleted/closed at this block's boundary. Blindly
        # trusting "missing = flake" (the pre-2026-07-30 behavior of both
        # branches below) meant a single flaky fetch right after a boundary
        # permanently resurrected an already-retired card: every subsequent
        # refresh's carry-forward became the NEXT refresh's old_cache, so the
        # duplicate never healed for the rest of the block ("dupe -1n tasks in
        # dtd" bug, 2026-07-30 — screenshot showed bare current-block -1g/
        # -1ibx/-1t alongside stale, auto-triage-mangled previous-block -1g/
        # -1ibx/-1l that Todoist itself had already deleted). Resolve the
        # ambiguity directly with a per-card re-GET instead of guessing from
        # the aggregate count, and only within the same 2h block (a retired
        # card must never outlive its block regardless of verification).
        if same_block and old_today:
            closed_ids: set = set()
            try:
                _ctj = mc._load(mc.COMPLETED)
                if _ctj.get("date") == today_iso:
                    closed_ids = {str(v) for v in (_ctj.get("ids") or {}).values()}
            except Exception:
                pass
            _have_neg1 = {t.get("id") for t in neg1}
            candidates = [t for t in old_today
                          if "-1neon" in (t.get("labels") or [])
                          and t.get("id") not in _have_neg1
                          and str(t.get("id")) not in closed_ids]
            carried = []
            for t in candidates:
                try:
                    status, body = _todoist_request(f"{TODOIST_BASE}/tasks/{t['id']}", "GET")
                    live = json.loads(body) if status == 200 else {}
                    # Missing from the label fetch is also what a task looks
                    # like once something strips its -1neon label (observed
                    # live 2026-07-30: 3 auto-triage-mangled cards were still
                    # OPEN but had labels=[] on re-GET) -- unchecked alone
                    # isn't ritual-card proof, the label has to still be there.
                    if status == 200 and not live.get("checked") and "-1neon" in (live.get("labels") or []):
                        carried.append(t)
                except Exception:
                    pass  # gone, closed, unlabeled, or unreachable — don't resurrect on ambiguity
            if carried:
                print(f"WARN: -1neon fetch {missing_reason} ({len(neg1)}), carrying "
                      f"{len(carried)} more cached card(s) (verified still open)", file=sys.stderr)
                neg1 = neg1 + carried
        have = {t.get("id") for t in results["today"]}
        for t in neg1:
            if t.get("id") in have:
                continue
            if t.get("due") and t["due"] <= today_iso:
                results["today"].append(t)
                have.add(t.get("id"))
    except Exception as e:
        print(f"WARN: -1neon union skipped: {e}", file=sys.stderr)

    # Tasks a session has claimed but the lagging filter has not returned yet
    # (2026-11-15): see union_claimed_tasks.
    try:
        _known = {t.get("id") for v in results.values() if isinstance(v, list) for t in v}
        _cl = union_claimed_tasks(results["today"], _known,
                                  _daytime.local_now().strftime("%Y-%m-%d"))
        if _cl:
            print(f"  claimed-task union: +{len(_cl)}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001
        print(f"WARN: claimed-task union skipped: {e}", file=sys.stderr)

    # Final -1neon verification pass (2026-08-11 bug: "dtd web shows -1n
    # tasks when they are already finished in the main dtd"). Reproduced
    # live: a ritual closed via run_ritual at 08:48 was STILL coming back
    # from fetch_today (and/or the -1neon label fetch above) as open an
    # entire HOUR later — worse than the "minutes" of index lag the union
    # logic above was built to tolerate, and this time on tasks that were
    # NEVER carry-forward candidates (they came straight from a "healthy",
    # non-empty fetch, so none of the carry-forward guards above ever ran).
    # completed-today.json couldn't have caught it either: it only held an
    # EARLIER block's ritual ids — completions from a later block are a
    # different id generation entirely (cards are deleted+recreated every 2h)
    # and there's no guarantee every completion path re-populates it.
    # -1neon cards are always few (usually <=5/day), so unconditionally
    # re-verifying each one individually right before the cache write is
    # cheap and removes the dependency on any list-style endpoint being
    # fresh — mirrors the per-card re-GET already used above for carry-
    # forward candidates, just applied to every -1neon card, not only those.
    try:
        verified_today = []
        for t in results["today"]:
            if "-1neon" not in (t.get("labels") or []):
                verified_today.append(t)
                continue
            try:
                status, body = _todoist_request(f"{TODOIST_BASE}/tasks/{t['id']}", "GET")
                live = json.loads(body) if status == 200 else {}
                if status == 200 and not live.get("checked"):
                    verified_today.append(t)
                # else: confirmed closed — drop it
            except Exception:
                verified_today.append(t)  # can't verify — don't drop on ambiguity
        results["today"] = verified_today
    except Exception as e:
        print(f"WARN: -1neon verification pass skipped: {e}", file=sys.stderr)

    # General already-done guard (2026-08-21 bug: "dtd showing daily tasks I've
    # already done"). closed_today_ids is applied above ONLY to old_today (the
    # flaky-fetch fallback), and the verification pass just above re-checks ONLY
    # -1neon ritual cards. A plain daily/recurring task completed today (its id
    # recorded in completed-today.json — this host's OR, via absorb_remote
    # above, another host's) can still come back from a fresh fetch: fetch_today
    # under today|overdue index lag, or the 0neon/夜neon label buckets holding a
    # recurring habit whose Todoist due only just advanced. Drop every rendered
    # bucket's rows whose id is in today's completed set, matching how dtd's own
    # list-gen already hides by completed id — but on the refresh host, so it
    # works cross-host and for the daily-habit buckets, not just `today`.
    if closed_today_ids:
        for _bk, _bv in list(results.items()):
            if isinstance(_bv, list):
                results[_bk] = [t for t in _bv
                                if not (isinstance(t, dict)
                                        and str(t.get("id")) in closed_today_ids)]

    # Moved-on guard (2026-12-26): "today | overdue" lags a close by minutes,
    # so a habit finished in the Todoist app can come back here due today
    # while its label bucket, fetched moments ago, already has it due later.
    # The label bucket is the fresher witness; without this the full refresh
    # writes back the row refresh-cache.py just dropped.
    if isinstance(results.get("today"), list):
        results["today"] = task_queue_filter.drop_moved_on(
            results["today"], fresh_label_due, _daytime.today_iso())

    # Atomic file write: write to temp, then rename
    tmp_path = TASK_QUEUE_PATH.with_suffix(".tmp")
    cache = {"updated": _daytime.local_now().isoformat()}
    cache.update(results)
    # Posthoc stubs are closed on creation and are never tasks (2026-11-24).
    task_queue_filter.drop_posthoc(cache)
    # Attach Haiku short names so a ctrl-r / startup refresh keeps the compact
    # display instead of reverting to the long names (which overflow the border).
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import shorten
        shorten.attach_to_cache(cache)
    except Exception as e:
        print(f"shorten skipped: {e}", file=sys.stderr)
    # Groups: stamp each subtask row with its parent's due/content so dtd can
    # apply "child shows only when its parent is due" without a second fetch.
    try:
        import dtd_groups
        import todoist as _td_groups
        dtd_groups.attach_parents(cache, get_task=_td_groups.get_task)
    except Exception as e:  # noqa: BLE001 — never fail a refresh over grouping
        print(f"groups skipped: {e}", file=sys.stderr)
    tmp_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n")
    tmp_path.rename(TASK_QUEUE_PATH)
    return cache


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

@dataclass
class RouteResult:
    item: ParsedItem
    step: str  # "0n", "1n", "todoist", "variable", "needs_agent"
    col_num: Optional[int] = None  # 0n column number
    col_letter: Optional[str] = None  # 1n column letter
    todoist_task: Optional[dict] = None
    write_value: int | float = 1
    fen_col: Optional[str] = None  # 0分 column for points
    fen_points: int = 0
    # A multi-domain split ("[30] @h335 [10] @i9", lib/fen_split.py): the
    # 2nd..nth columns as [(col, pts)]; fen_col/fen_points are the first.
    fen_extra: list = field(default_factory=list)
    tag_bonus: list = field(default_factory=list)   # the #xk87 share of fen_extra (divisible per block)
    fen_cell_ref: Optional[str] = None  # 1n+ cell ref like "'1n+'!D20"
    is_cumulative_1n: bool = False
    session_minutes: Optional[int] = None  # this run's minutes when write_value is a day total
    cumulative_increment: int = 0
    is_variable_1n: bool = False
    variable_value: Optional[int] = None
    # Ready-made 0分 append string ("+15+30") that replaces "+fen_points"
    # (BASE_IN_CELL_1N habits); the total is still fen_points.
    fen_expr: Optional[str] = None
    error: Optional[str] = None
    # Set on a 0n result synthesized by synth_kid_time_writes: the name of
    # the task (card / ad-hoc item) whose minutes this write carries.
    kid_time_for: Optional[str] = None


def route_items(items: list[ParsedItem], headers: dict, tq: dict,
                skip_todoist: bool = False,
                preferred_id: str | None = None,
                past_ok: bool = False) -> list[RouteResult]:
    """Route each item through 0₦ → 1n+ → Todoist → variable.

    past_ok=True (the --past-ok flag; Janus passes it while viewing a past
    day, 2026-09-28) means a 0₦ habit with a PAST target_date is written
    straight onto that date's 0n row -- Excel's own formulas then credit
    that day -- instead of Step 0.1's posthoc detour (a Todoist card and no
    Neon write). Only the explicitly typed value (or 1) is written, never
    today's Toggl minutes, and today's recurring 0neon card is left alone:
    nothing about TODAY may change when the user is deliberately editing
    another day. /0n's credit-to-today policy is the opposite of this and
    stays for the agent flow.

    skip_todoist=True bypasses the Todoist match/close and build-order steps
    (0.3/0.35/0.37) and routes straight to the variable path. Used by dtd's
    split flow, which has already handled the Todoist task itself and only
    wants the points logged — matching here would re-find the just-renamed
    remainder task and close it.
    """
    h0n = headers.get("0n", {})
    h1n = headers.get("1n", {})
    # Build hyphen/space-tolerant lookups so `wake-up` matches header `wake up`
    # (and vice versa). Headers may already be stored lowercased; we re-normalize
    # the keys so any internal hyphens or extra whitespace also collapse.
    h0n_norm = {header_normalize(k): v for k, v in h0n.items()}
    h1n_norm = {header_normalize(k): v for k, v in h1n.items()}
    all_tasks = tq.get("0neon", []) + tq.get("夜neon", []) + tq.get("1neon", [])
    results = []
    # Same-task-matched-twice-in-one-batch guard (bug 2026-08-06): parse_input
    # splits raw input on every comma/semicolon with no awareness that a
    # single task's own content can legitimately contain one (e.g. "quarterly
    # checkin with theo, ren, ashan feedback and Ashan feedback [60]" split
    # into 3 fragments — "...theo", "ren", "ashan feedback..." — each of
    # which independently word-overlap-matched the SAME task and each
    # credited its own +60, tripling the payout to +180 for one completion).
    # Once a task id is matched anywhere in this batch, later items in the
    # SAME batch may not match it again — the fragment falls through to
    # later routing steps (usually landing as needs_agent) instead of
    # silently re-crediting it.
    #
    # Seeded with today's already-completed task ids (bug 2026-08-31: dtd's
    # auto-retry loop re-invokes did-fast as a brand-new process for a
    # completion it believes failed to land — each retry gets a FRESH,
    # empty claimed_task_ids, so nothing stopped it from re-matching and
    # re-crediting a task_id an EARLIER, already-successful attempt had
    # already closed and recorded. "1 groceries 8.20" got its +20 fen credit
    # 9 times over one real Todoist completion before the retry cap kicked
    # in. completed-today.json's `ids` map (name → task_id, written at Step 7
    # of every successful run) is the one piece of state that actually
    # survives across separate did-fast.py invocations, so it closes the
    # same gap across processes that claimed_task_ids already closed within
    # one. See test_did_fast_retry_no_double_credit.py.
    _today_str = _daytime.today().isoformat()
    _ct_seed = mc._load(mc.COMPLETED)
    claimed_task_ids: set[str] = (
        {str(tid) for tid in _ct_seed.get("ids", {}).values()}
        if _ct_seed.get("date") == _today_str else set())

    # "bigs" = time with both big kids → split the minutes between xk20 (Theo)
    # and xk22 (Ren), then let the normal 0₦ path handle each. Odd minute goes
    # to xk20. e.g. `did bigs 26` → xk20 +13, xk22 +13.
    # 2026-11-08: 琪琪中文 / 轩轩中文 are one-column splits (all minutes to
    # xk22 / xk20); their own 0neon card is closed via the first result (see
    # split_parents below). A trailing "(N)" estimate from the card text is
    # dropped from the key so "琪琪中文 (15)" still routes.
    expanded: list[ParsedItem] = []
    split_parents: dict[int, str] = {}   # id(first split item) → original habit name
    for item in items:
        key = re.sub(r"\s*\(\d+\)$", "", item.name.strip()).lower()
        if key in SPLIT_HABITS:
            cols = SPLIT_HABITS[key]
            if item.time_range:
                total = time_range_minutes(item.time_range[0], item.time_range[1])
            elif item.time_value is not None:
                total = item.time_value
            else:
                total = 1
            n = len(cols)
            parts = [ParsedItem(raw=item.raw, name=col, time_value=total // n + (1 if i < total % n else 0),
                                target_date=item.target_date)
                     for i, col in enumerate(cols)]
            expanded.extend(parts)
            if key != "bigs":
                split_parents[id(parts[0])] = re.sub(r"\s*\(\d+\)$", "", item.name.strip())
        else:
            expanded.append(item)
    items = expanded

    for item in items:
        _base_0n = LONG_TO_BASE_0N.get(header_normalize(
            ONENEON_ALIASES.get(item.name.lower(), item.name.lower())))
        if _base_0n:
            item.name = _base_0n
        # A card's own text keeps its "(N)" estimate ("1g (20) [20]" parses to
        # the name "1g (20)"), and /fin passes the card text. Drop the
        # estimate when what is left is a habit column. Bug 2026-11-15: /fin
        # on the 1g card credited 20 as a plain task and never marked 1n+.
        _bare = re.sub(r"\s*\(\d+\)$", "", item.name.strip())
        if _bare != item.name:
            _bl = _bare.lower()
            if (header_normalize(ZERO_N_ALIASES.get(_bl, _bare)) in h0n_norm
                    or header_normalize(ONENEON_ALIASES.get(_bl, _bl)) in h1n_norm):
                item.name = _bare
        name_lower = item.name.lower()

        # 分 log ("+90 @m5x2 monthly sync", "-10 0g"): straight to a domain
        # column. Never a habit/1n+/Todoist match — "-10 0g" must dock the
        # 0g column, not complete the 0g habit (user request 2026-09-19).
        # Domain = @code, else the note itself when it IS a domain code.
        if item.points_log:
            code = item.project_override or (name_lower if name_lower in LABEL_TO_0FEN else None)
            if not code:
                # A habit name as the note ("+4 o314", JM 2026-12-02) takes
                # the habit's registry domain (o314 → hcm) instead of
                # bouncing to needs_agent.
                code = _habit_domain(item.name)
            if code and code in LABEL_TO_0FEN:
                r = RouteResult(item=item, step="variable",
                                fen_col=LABEL_TO_0FEN[code],
                                fen_points=item.points_override or 0)
                r.todoist_task = None
                r.error = code
                results.append(r)
            else:
                results.append(RouteResult(item=item, step="needs_agent",
                                           error="分 log needs a domain (@code or bare code)"))
            continue

        # 0₦ header lookup only -- ZERO_N_ALIASES resolves e.g. "hcmr" to
        # "o314"'s column; toggl_minutes_for(item.name) below stays on the
        # UNaliased name so it reads this entry's own Toggl minutes, not
        # o314's.
        name_norm = header_normalize(ZERO_N_ALIASES.get(name_lower, item.name))

        # A card's bare NAME can collide with a 0₦ daily header while the
        # card itself is actually the WEEKLY 1n+ habit of the same name
        # (e.g. "i447" is both the daily 0n column AND a bare 1n+ header) --
        # name-based routing below would always send it through the 0₦
        # branch, whose own Todoist-close only accepts 0neon/夜neon labels
        # (see Step 0.1), so the weekly card's close silently never happened
        # and it sat open forever, resurfacing every time it was "completed"
        # (bug 2026-08-01: "marked i447 done 3 times today, not staying
        # done"). If dtd's preferred_id says the selected task is actually
        # in the 1neon bucket, this item isn't a 0₦ completion no matter
        # what its name collides with -- skip straight to the 1n+ match.
        pref_is_1neon = preferred_id is not None and any(
            str(t.get("id")) == str(preferred_id) for t in tq.get("1neon", []))

        # Step 0.1: 0₦ match (hyphen/space-insensitive)
        if name_norm in h0n_norm and not pref_is_1neon:
            today_md = item.target_date or f"{_daytime.today().month}/{_daytime.today().day}"
            today_date = _daytime.today()
            # Past date → needs agent (posthoc flow), UNLESS dtd passed a
            # specific task_id (preferred_id): that means the user is
            # completing an EXACT, already-open Todoist task they're looking
            # at (e.g. a manually-created "<habit> M/D" catch-up placeholder
            # whose bare name happens to collide with a 0₦ header once the
            # date suffix is parsed off) — not asking to abstractly log the
            # habit for some date. dtd's worker calls this CLI directly with
            # no live agent to catch needs_agent, so that path just sat there
            # forever no matter how many times it was "completed" (bug
            # 2026-07-19: "ibx i9 tasks marked done twice, still here" — 5
            # stray one-off catch-up tasks that could never close). Resolve
            # and close that specific task instead; no Neon write (same as
            # the agent's Step 6b) since it's not today's occurrence.
            target_parts = today_md.split("/")
            is_past_date = False
            if len(target_parts) == 2 and name_lower not in PAST_DATE_ALLOWED_0N:
                t_month, t_day = int(target_parts[0]), int(target_parts[1])
                is_past_date = (t_month, t_day) != (today_date.month, today_date.day)
                if is_past_date and not past_ok:
                    fetched = _fetch_task_by_id(preferred_id) if preferred_id else None
                    if fetched:
                        r = RouteResult(item=item, step="variable",
                                        fen_col=None, fen_points=0)
                        r.todoist_task = fetched
                        results.append(r)
                    elif preferred_id:
                        # preferred_id was given (a specific stray task dtd
                        # wanted closed) but fetching it failed -- network
                        # error or the task is gone. Fail safe to needs_agent
                        # rather than fabricating an unrelated fresh posthoc
                        # task for content we couldn't actually read.
                        r = RouteResult(item=item, step="needs_agent",
                                        error="past date requires posthoc flow")
                        results.append(r)
                    else:
                        # No preferred_id at all -- this is a fresh habit
                        # occurrence for a past date (Step 6b: posthoc, no
                        # Neon write), not a specific existing task to look
                        # up. Used to bail to step="needs_agent" here, but
                        # did-fast.py is ALWAYS called headless (dtd's worker,
                        # Janus's mobile UI) -- no live agent is ever watching
                        # to catch that and run the posthoc flow by hand, so
                        # the item just silently never completed (bug
                        # 2026-09-05: "recording an event from a previous
                        # date" surfaced the raw "past date requires posthoc
                        # flow" error instead of doing anything). Fix:
                        # create+close the posthoc Todoist task directly, same
                        # fix class as the preferred_id branch above
                        # (2026-07-19). error="0neon" is a sentinel read by
                        # _create_posthoc to build Step 6b's
                        # ["posthoc", "0neon"] labels instead of Step 6's
                        # ["posthoc", "<domain>"].
                        r = RouteResult(item=item, step="variable",
                                        fen_col=None, fen_points=0)
                        r.todoist_task = None
                        r.error = "0neon"
                        results.append(r)
                    continue

            col = h0n_norm[name_norm]
            if name_norm in POINT_0N_DEFAULT:
                val = (item.points_override or item.time_value
                       or POINT_0N_DEFAULT[name_norm])
            elif item.time_range:
                val = time_range_minutes(item.time_range[0], item.time_range[1])
            elif item.time_value is not None:
                val = item.time_value
            elif past_ok and is_past_date:
                # A past day's habit (Janus past-day view): today's Toggl
                # entries say nothing about that day, so mark it done (1)
                # unless a value was typed.
                val = 1
            else:
                # No typed value: record how long the habit actually took,
                # from today's same-named Toggl entries (2026-07-24).
                val = toggl_minutes_for(
                    tuple(sorted(O314_FAMILY)) if name_lower in O314_FAMILY
                    else item.name) or 1
            # Cumulative columns: add to existing (handled in AppleScript)
            is_cumulative = item.name in CUMULATIVE_0N

            r = RouteResult(item=item, step="0n", col_num=col, write_value=val)

            # Find matching Todoist task to close -- never for a past-day
            # write (past_ok): the open card is TODAY's occurrence.
            neon_tasks = [] if (past_ok and is_past_date) else tq.get("0neon", []) + tq.get("夜neon", [])
            matched = match_todoist_task(item.name, neon_tasks, preferred_id=preferred_id,
                                        require_labels={"0neon", "夜neon"})
            if matched and str(matched.get("id")) in claimed_task_ids:
                matched = None  # already closed by an earlier item this batch
            if matched:
                claimed_task_ids.add(str(matched.get("id")))
                r.todoist_task = matched
                # By default, 0n habits do NOT write to 0分: Excel's own
                # formulas roll up 0n data into 0分, and writing here
                # would double-count.

            # +N bonus points: write duration + bonus to 0分
            if item.bonus_points:
                proj = HABIT_PROJECT.get(name_lower)
                fen_col_bonus = LABEL_TO_0FEN.get(proj) if proj else None
                if fen_col_bonus:
                    r.fen_col = fen_col_bonus
                    r.fen_points = val + item.bonus_points

            # Exception: explicit [N] override on a 0₦ habit appends +N
            # to that habit's domain column in 0分 — a deliberate boost
            # on top of the rollup. Triggered ONLY by [N], not {N}: {N}
            # already has its own 0g-column path (col Z) and would
            # double-write here.
            if item.points_override and item.curly_points is None:
                proj = HABIT_PROJECT.get(name_lower)
                fen_col_override = LABEL_TO_0FEN.get(proj) if proj else None
                if fen_col_override:
                    r.fen_col = fen_col_override
                    r.fen_points = item.points_override

            results.append(r)
            continue

        # Step 0.2: 1n+ match (now handled in fast path)
        # Check aliases first (e.g. "1 hcbp" → "1 hcb", "家" → "family")
        resolved_1n_raw = ONENEON_ALIASES.get(name_lower, name_lower)
        resolved_1n = header_normalize(resolved_1n_raw)
        if resolved_1n in h1n_norm:
            col_letter = h1n_norm[resolved_1n]
            # Map keys are raw headers ("1 -2g"); resolved_1n is normalized
            # ("1 2g"), so a hyphenated header never matched and its points
            # never reached 0分 (found 2026-10-05 building /1n backfill).
            fen_col = {header_normalize(k): v for k, v in
                       ONENEON_TO_0FEN.items()}.get(resolved_1n)
            if fen_col is None:
                # Generic fallback (bug 2026-07-27: "1 m5x2" missing from the
                # hand-kept map → its points never reached 0分): "1 <domain>"
                # names resolve via the domain token, same as route.py does
                # through the registry.
                fen_col = LABEL_TO_0FEN.get(resolved_1n.split()[-1])
            is_cumul = resolved_1n in CUMULATIVE_1N
            is_var = resolved_1n in VARIABLE_1N
            # 2026-07-27 redesign: the WEEK CELL records MINUTES for
            # VARIABLE (per-minute) habits (explicit value/range > today's
            # matching Toggl entries > 1); a STANDARD habit is not time-
            # dependent, so its cell is a 1 (2026-10-21: "1 cal" with a 12 m
            # timer had written 12). The habit's POINTS go to today's 0分
            # domain column instead (row-5 expected points for standard
            # habits, base+rate×minutes for variable).
            if fen_col is None and item.tag_companion_of:
                fen_col = COMPANION_FEN_COL.get(resolved_1n)
            if fen_col is None:
                print(f"⚠ {item.name}: 1n+ header matched but no 0分 column is mapped "
                      f"(ONENEON_TO_0FEN) — its points will NOT be credited", file=sys.stderr)
            threshold = THRESHOLD_1N.get(resolved_1n)
            minutes = None
            if item.time_range:
                minutes = time_range_minutes(*item.time_range)
            elif item.time_value is not None:
                minutes = item.time_value
            elif threshold:
                # 长 habits: minutes live under the BASE activity's Toggl name
                minutes = toggl_minutes_for(threshold["toggl"])
            else:
                minutes = toggl_minutes_for(item.name)
            # On the dtd split/timer path (skip_todoist) Toggl minutes arrive
            # later via apply_timer_minutes, which re-checks the threshold
            # there — but explicit user-typed minutes are checked right here.
            explicit_time = (item.time_range is not None
                             or item.time_value is not None)
            if threshold and (explicit_time or not skip_todoist) \
                    and (minutes or 0) < threshold["min"]:
                results.append(RouteResult(
                    item=item, step="skipped",
                    error=f"{item.name}: {minutes or 0}m today < "
                          f"{threshold['min']}m threshold — no credit"))
                continue
            # Long-session threshold habits (长冥想/长o314) also credit the
            # BASE 0₦ habit (冥想/o314) with the same minutes. The base habit
            # has no daily Todoist card of its own -- the weekly "长" card is
            # the only real-world reminder -- so without this, completing
            # only that card leaves the base habit's own 0n column at 0 even
            # after a real, threshold-clearing session (bug 2026-08-14:
            # "neon shows +30 points 冥想, jm dash shows -4" -- the
            # dashboard's 冥想 tile sums the base habit's 0n column, which
            # stayed empty all day despite a 35-minute session and the long
            # bonus firing correctly).
            if threshold and minutes and minutes >= threshold["min"]:
                base_toggl = threshold["toggl"]
                base_name = base_toggl[0] if isinstance(base_toggl, tuple) else base_toggl
                base_norm = header_normalize(ZERO_N_ALIASES.get(base_name, base_name))
                if base_norm in h0n_norm:
                    base_item = ParsedItem(raw=base_name, name=base_name,
                                            target_date=item.target_date)
                    base_r = RouteResult(item=base_item, step="0n",
                                          col_num=h0n_norm[base_norm],
                                          write_value=minutes)
                    base_neon_tasks = tq.get("0neon", []) + tq.get("夜neon", [])
                    base_matched = match_todoist_task(
                        base_name, base_neon_tasks,
                        require_labels={"0neon", "夜neon"})
                    if base_matched and str(base_matched.get("id")) not in claimed_task_ids:
                        claimed_task_ids.add(str(base_matched.get("id")))
                        base_r.todoist_task = base_matched
                    results.append(base_r)
            # Variable habits with no base points ("1/m": family, s897, 业写,
            # ...) must not complete without minutes: there is nothing to
            # credit, and the old fallback referenced the row-5 RATE TEXT
            # from 0分 (bug 2026-10-03, "+'1n+'!AF5"). Ask instead. An
            # explicit 0 is an answer; None means no range, no typed value
            # and no Toggl match (or Toggl offline). The dtd split/timer
            # path (skip_todoist) gets its minutes later from the timer.
            if (is_var and not threshold and minutes is None
                    and not item.points_override and not skip_todoist
                    and not VARIABLE_1N_BASES.get(resolved_1n)
                    and not VARIABLE_1N_DEFAULTS.get(resolved_1n)):
                results.append(RouteResult(
                    item=item, step="needs_agent",
                    error=f"{item.name}: how many minutes? (points are a "
                          f"per-minute rate; no typed minutes, no Toggl match)"))
                continue
            cell_minutes = minutes if minutes else 1
            var_val = None
            if is_var:
                if item.points_override:
                    var_val = item.points_override
                elif minutes is not None:
                    var_val = variable_1n_points(resolved_1n, minutes)
                else:
                    var_val = (VARIABLE_1N_DEFAULTS.get(resolved_1n)
                               or VARIABLE_1N_BASES.get(resolved_1n) or None)
                if var_val and item.bonus_points:
                    var_val += item.bonus_points
            if resolved_1n in BASE_IN_CELL_1N:
                cell_value = VARIABLE_1N_BASES[resolved_1n]   # the 15, not the minutes
            elif threshold:
                # threshold habits append POINTS to the week cell, not minutes
                cell_value = var_val or 1
            else:
                cell_value = cell_minutes if is_var else 1
            r = RouteResult(item=item, step="1n", col_letter=col_letter,
                            fen_col=fen_col,
                            write_value=cell_value,
                            is_cumulative_1n=is_cumul,
                            cumulative_increment=CUMULATIVE_1N.get(resolved_1n, 0),
                            is_variable_1n=is_var,
                            variable_value=var_val)
            # Find matching Todoist 1neon task to close
            neon_1n_tasks = tq.get("1neon", [])
            matched = match_todoist_task(item.name, neon_1n_tasks, preferred_id=preferred_id,
                                        require_labels={"1neon"})
            if matched and str(matched.get("id")) in claimed_task_ids:
                matched = None  # already closed by an earlier item this batch
            if matched:
                claimed_task_ids.add(str(matched.get("id")))
                r.todoist_task = matched
            results.append(r)
            continue

        # Step 0.3: Todoist match
        session_only = name_lower in VARIABLE_SESSION_BONUS and not preferred_id
        matched = (None if skip_todoist or session_only
                   else match_todoist_task(item.name, all_tasks, preferred_id=preferred_id))
        if matched and str(matched.get("id")) in claimed_task_ids:
            # Same task already matched+credited by an earlier item in this
            # batch (e.g. a comma inside the task's own name split it into
            # multiple fragments) — do not credit it again.
            results.append(RouteResult(
                item=item, step="skipped",
                error=f"{item.name}: already matched+credited to "
                      f"\"{matched['content']}\" earlier in this batch "
                      f"or in a previous attempt today"))
            continue
        if matched:
            claimed_task_ids.add(str(matched.get("id")))
            # Extract points. {N} curly points already flow to column Q via
            # item.curly_points (see the fen_appends loop below) — crediting
            # the label's domain column here too would double-count, same
            # class as the 2026-07-27 bug the item.curly_points is None guard
            # above (Step 0.2's 0₦-habit branch) exists to prevent. That
            # guard was never applied here.
            points = 0
            fen_col = None
            fen_extra: list = []
            if item.curly_points is None:
                points, fen_col, fen_extra = _task_credit(item, matched)

            r = RouteResult(item=item, step="todoist", todoist_task=matched,
                            fen_col=fen_col, fen_points=points, fen_extra=fen_extra)
            results.append(r)
            continue

        # Step 0.35: Live Todoist search (fallback when cache misses)
        # Searches all open tasks by text, not just neon-labeled ones.
        live_matched = None if skip_todoist or session_only else _live_todoist_search(item.name)
        if live_matched and str(live_matched.get("id")) in claimed_task_ids:
            results.append(RouteResult(
                item=item, step="skipped",
                error=f"{item.name}: already matched+credited to "
                      f"\"{live_matched['content']}\" earlier in this batch"))
            continue
        if live_matched:
            claimed_task_ids.add(str(live_matched.get("id")))
            # See the matching guard in Step 0.3 above: {N} curly points
            # already credit column Q via item.curly_points, so skip the
            # domain-column credit here to avoid double-counting.
            points = 0
            fen_col = None
            fen_extra = []
            if item.curly_points is None:
                points, fen_col, fen_extra = _task_credit(item, live_matched)
            r = RouteResult(item=item, step="todoist", todoist_task=live_matched,
                            fen_col=fen_col, fen_points=points, fen_extra=fen_extra)
            results.append(r)
            continue

        # Step 0.37: Build order -1₲ goal match
        # If the input matches an unchecked goal in the build order, flip it
        # and write {N} bonus points to 0分 column Z.
        bo_path = Path.home() / "vault/g245/5e-1/build-order.md"
        if not skip_todoist and bo_path.exists():
            bo_text = bo_path.read_text()
            if "## -1₲" in bo_text:
                bo_lines = bo_text.split("\n")
                in_1g = False
                for bi, bline in enumerate(bo_lines):
                    if bline.strip() == "## -1₲":
                        in_1g = True
                        continue
                    if in_1g and bline.startswith("## "):
                        break
                    if not in_1g:
                        continue
                    if re.match(r"^    - \[ \] .+", bline):
                        goal_text = bline.strip()[6:]  # strip "- [ ] "
                        # Extract {N} from goal
                        curly = re.search(r"\{(\d+)\}", goal_text)
                        bare_goal = re.sub(r"\s*\{(\d+)\}", "", goal_text).strip()
                        q_tokens = tokenize(item.name)
                        g_tokens = tokenize(bare_goal)
                        ratio = overlap_ratio(q_tokens, g_tokens) if q_tokens else 0
                        if ratio >= 0.6 or bare_goal.lower().startswith(item.name.lower()):
                            # Flip checkbox
                            bo_lines[bi] = bline.replace("- [ ]", "- [x]", 1)
                            bo_path.write_text("\n".join(bo_lines))
                            bonus = int(curly.group(1)) if curly else 0
                            r = RouteResult(item=item, step="build_order",
                                            fen_col="Z" if bonus else None,
                                            fen_points=bonus)
                            results.append(r)
                            break
                else:
                    pass  # no match; fall through to step 0.4
                if results and results[-1].item is item:
                    continue  # matched in build order

        # Step 0.4: Variable task
        # Resolve domain from @project override, keyword map, or bail
        domain_label, fen_col = None, None
        if item.project_override and item.project_override in LABEL_TO_0FEN:
            domain_label = item.project_override
            fen_col = LABEL_TO_0FEN[item.project_override]
        elif name_lower in VARIABLE_DOMAIN:
            domain_label, fen_col = VARIABLE_DOMAIN[name_lower]
        else:
            # Try "N domain" pattern: e.g. "1 hcbp", "5 i9"
            var_parts = name_lower.split()
            if (len(var_parts) == 2 and var_parts[0].isdigit()
                    and var_parts[1] in LABEL_TO_0FEN):
                domain_label = var_parts[1]
                fen_col = LABEL_TO_0FEN[var_parts[1]]
                item.points_override = int(var_parts[0])
            elif item.curly_points and item.points_override == item.curly_points:
                # Only a {N} 0g bonus, no [N] and no domain (2026-10-23: a dtd
                # ctrl-p split of a 0g goal sends just `name {N}`; it fell to
                # needs_agent and the bonus never reached 0分!Q). The bonus
                # needs no domain: route with no column and let the {N} →
                # Q append below credit it.
                results.append(RouteResult(item=item, step="variable"))
                continue
            elif item.quick_task:
                # "+10 Neon off ledger (5)" with no @code: janus has no agent
                # to ask, so the points go to 个, the same catch-all an
                # untagged Todoist task gets (never a hardcoded letter).
                domain_label, fen_col = None, neon_cols.domain_col("0分", "个")
            else:
                r = RouteResult(item=item, step="needs_agent",
                                error="no match, needs domain disambiguation")
                results.append(r)
                continue

        # Compute points: explicit [N] > typed minutes (e.g. "bball 30") >
        # time_range duration > 0. Honoring time_value here keeps the manual
        # path ("bball 30") and the timer path (apply_timer_minutes) in sync.
        # An explicit [0] means 0, not "fall back to the minutes" (janus's
        # points prompt sends [0] for a deliberate zero, 2026-10-28).
        if item.points_override is not None:
            pts = item.points_override
        else:
            pts = item.time_value or 0
            if pts == 0 and item.time_range:
                pts = time_range_minutes(item.time_range[0], item.time_range[1])
            pts += VARIABLE_SESSION_BONUS.get(name_lower, 0)
            if pts > MAX_INFERRED_POINTS:
                # Sanity guard: an inferred (minutes-as-points) credit this
                # large is a parse slip or a forgotten timer, never a real
                # session. Explicit [N] / {N} / +N still go through.
                results.append(RouteResult(
                    item=item, step="refused",
                    error=(f"{item.name}: inferred {pts}分 > {MAX_INFERRED_POINTS} "
                           f"— refused; give the points explicitly as [N]")))
                continue
        if item.bonus_points:
            pts += item.bonus_points

        r = RouteResult(item=item, step="variable",
                        fen_col=fen_col, fen_points=pts)
        if item.points_split:
            # A typed split on a one-off ("x [30] @h335 [10] @i9"): the
            # first domain is this item's (fen_col), the rest are extras.
            r.fen_col, r.fen_points, r.fen_extra = _split_credit(item.points_split, domain_label)
            if item.bonus_points:
                r.fen_points += item.bonus_points
        r.todoist_task = None  # will create posthoc in main
        r.error = domain_label  # stash domain label for posthoc creation
        results.append(r)

    # Close the split habit's own 0neon card (e.g. 琪琪中文) through its
    # first column — the halves matched xk20/xk22 by header, so without this the
    # parent card would stay open (Step 3 must always close Todoist).
    if split_parents and not skip_todoist:
        neon_tasks_all = tq.get("0neon", []) + tq.get("夜neon", [])
        for r in results:
            parent = split_parents.get(id(r.item))
            if parent and r.todoist_task is None:
                r.todoist_task = match_todoist_task(parent, neon_tasks_all, preferred_id=preferred_id)
    return results


# ---------------------------------------------------------------------------
# Batched Neon writes (through the excel-http daemon)
# ---------------------------------------------------------------------------

def _queued_proc(path: str, resp: dict, what: str):
    """CompletedProcess for a write excel-http accepted but has not applied
    (Excel is not answering; the daemon's write queue replays it in order).
    rc 0 on purpose: the write is recorded and WILL land, so the completion
    must go through and must not be retried by dtd, and the raw AppleScript
    fallback must not run (either would apply it twice). There is no echo:
    no row, no pre-image. undo-fast gets those from the daemon by `queued_rid`
    once the write has landed, and refuses to undo before that."""
    print(f"⏳ {what} queued: Excel is not answering, excel-http will apply it", file=sys.stderr)
    proc = subprocess.CompletedProcess(args=["excel-http", path], returncode=0,
                                       stdout=f"QUEUED:{resp.get('rid') or ''}", stderr="")
    proc.queued_rid = resp.get("rid") or ""
    return proc


def _queued_rid(proc) -> Optional[str]:
    """The request id of a queued write's CompletedProcess, else None."""
    return getattr(proc, "queued_rid", None) if proc is not None else None


def _daemon_failed(path: str, what: str, why: str):
    """CompletedProcess for a daemon write that did not land. rc 1, and no
    raw-script takeover (removed 2026-11-29): the script wrote outside the
    ledger, and after a mid-batch error, an echo mismatch or an unflagged
    timeout it wrote on top of whatever the daemon had already applied.
    With the write queue on, an Excel that is not answering is a `queued`
    reply, so what reaches here is a refused request or a dead daemon."""
    print(f"✗ {what} failed: {why}; nothing was written outside the daemon", file=sys.stderr)
    return subprocess.CompletedProcess(args=["excel-http", path], returncode=1,
                                       stdout="", stderr=f"{what} failed: {why}")


def _mismatch_hint(resp: dict, where: str) -> str:
    """What to do about a reply with fewer cells than writes. A reply marked
    skipped=applied is the daemon saying an earlier dispatch of this same
    request already wrote the cells (2026-12-14: xk22 +25 landed, came back
    0/1 cells and was reported NOT credited): rerunning it would add twice."""
    if (resp or {}).get("skipped") == "applied":
        return f"the daemon says it ALREADY applied this write: do not rerun, check the {where} by hand"
    return f"check the {where} by hand"


def write_0n_via_daemon(writes: list[RouteResult], target_date: str,
                        src: Optional[str] = None):
    """0n habit writes through the excel-http daemon (POST /batch_write), one
    round-trip, journaled + double-written to the semantic ledger
    (Neon-off-Excel step 2, 2026-10-19). Returns a CompletedProcess-shaped
    object whose stdout is the echo verify_0n_output and parse_pre_lines
    (ctrl-z pre-images) read ("OK:row=N|<col>=<val>|...\nPRE\t<col>\t<prev>").
    A write the daemon did not apply comes back rc 1 (_daemon_failed); None
    only when there is nothing to write. Cumulative habits (CUMULATIVE_0N)
    use mode "add"."""
    if not writes:
        return None
    body = []
    for w in writes:
        body.append({"col": neon_cols.col_letter(w.col_num), "value": w.write_value,
                     "mode": "add" if _adds_0n(w) else "set", **_task_field(w)})
    try:
        # fallback=False: with the daemon unreachable the client must not write
        # on its own (its per-cell ssh fallback is a second, unjournaled
        # writer). The daemon is the only writer.
        resp = neon_excel.batch_write(
            "0n", body, date=target_date,
            src=src or ("did " + ", ".join(w.item.name for w in writes)),
            fallback=False)
    except Exception as e:  # noqa: BLE001
        return _daemon_failed("/batch_write", "0n write", f"{type(e).__name__}: {e}")
    if neon_excel.is_queued(resp):
        return _queued_proc("/batch_write", resp, "0n write")
    if resp and resp.get("timeout"):
        # The daemon may still apply it (2026-11-04): the raw-script retry
        # would double an add/append. Fail the write; no fallback.
        print(f"0n daemon write timed out ({resp.get('error')}); not retried", file=sys.stderr)
        return subprocess.CompletedProcess(args=["excel-http", "/batch_write"], returncode=1,
                                           stdout="", stderr=resp.get("error") or "timeout")
    if not resp or not resp.get("ok") or resp.get("fallback"):
        return _daemon_failed("/batch_write", "0n write", str((resp or {}).get("error") or "daemon unreachable"))
    results = resp.get("results") or []
    if len(results) != len(writes):
        return _daemon_failed("/batch_write", "0n write",
                              f"echo mismatch ({len(results)}/{len(writes)} cells), "
                              + _mismatch_hint(resp, "row"))
    echo = f"OK:row={resp.get('row')}|"
    pre_lines = []
    for w, r in zip(writes, results):
        echo += f"{w.col_num}={r.get('value', '')}|"
        prev = r.get("before_value") or ""
        if prev == "missing value":
            prev = ""
        pre_lines.append(f"PRE\t{w.col_num}\t{prev}")
    broken = resp.get("chain_broken_cols")
    if broken:
        print(f"0n ledger chain broken on {broken} (edited outside the daemon)", file=sys.stderr)
    return subprocess.CompletedProcess(args=["excel-http", "/batch_write"], returncode=0,
                                       stdout=echo + "\n" + "\n".join(pre_lines) + "\n",
                                       stderr="")


def _long_bonus_results(on_writes: list, stdout: str, tq: dict,
                        past_target: bool = False) -> list:
    """1n RouteResults for the long-session bonus earned by these 0n writes,
    from each cell's value before (PRE line) and after (echo) the write; the
    daemon and raw-script paths print the same shape.

    A past-day write (janus past-day view, --past-ok) earns the bonus too
    (bug 2026-11-14: yesterday's 62m o314 logged today got no 长o314 credit):
    the 1n path already puts the minutes in THAT day's week row and the
    points on that day. The open 1neon card is only attached when the
    target day falls in the card's current week; an older week's bonus
    must not close this week's card."""
    from neon import long_bonus
    pre = parse_pre_lines(stdout)
    after: dict[str, str] = {}
    head = stdout.splitlines()[0] if stdout else ""
    for seg in head.split("|")[1:]:
        if "=" in seg:
            k, v = seg.split("=", 1)
            after[k.strip()] = v.strip()
    out = []
    for w in on_writes:
        base = ZERO_N_ALIASES.get(w.item.name.lower(), w.item.name.lower())
        weekly = long_bonus.weekly_header(base)
        col = str(w.col_num)
        if not weekly or col not in after:
            continue
        d = long_bonus.bonus_delta(base, pre.get(col, ""), after[col])
        if d is None:
            continue
        minutes, pts = d
        if pts <= 0:
            print(f"⚠ {base}: day total went {pre.get(col) or 0} → {after[col]}; "
                  f"{weekly} bonus not reduced ({pts:+g}分), fix by hand if needed",
                  file=sys.stderr)
            continue
        try:
            col_letter = neon_cols.col("1n+", weekly)
        except KeyError:
            print(f"⚠ {weekly}: no 1n+ column, bonus +{pts:g} not credited", file=sys.stderr)
            continue
        item = ParsedItem(raw=f"{weekly} bonus", name=weekly, time_value=int(minutes),
                          target_date=w.item.target_date)
        r = RouteResult(item=item, step="1n", col_letter=col_letter,
                        fen_col=LABEL_TO_0FEN.get(HABIT_PROJECT.get(base, "hcm"), "V"),
                        write_value=pts, is_variable_1n=True, variable_value=pts)
        # The card is named by the alias ("long o314"), the column by the
        # header ("长o314"); try both. Past day: only if it is this week's card.
        card = None
        same_week = True
        if past_target:
            _td = date.fromisoformat(target_date_iso(w.item.target_date, _daytime.today()))
            same_week = (neon_weeks.habit_week_label(weekly, _td)
                         == neon_weeks.habit_week_label(weekly, _daytime.today()))
        for nm in ([weekly] + [k for k, v in ONENEON_ALIASES.items() if v == weekly]) if same_week else []:
            card = match_todoist_task(nm, tq.get("1neon", []), require_labels={"1neon"})
            if card:
                break
        if card:
            r.todoist_task = card
        print(f"  ⤷ {weekly} +{pts:g}分 ({base} day total {after[col]}m)", file=sys.stderr)
        out.append(r)
    return out


def _pre_image_text(r: dict) -> str:
    """Restore-safe pre-image for a PRE line from a /batch_write result: the
    formula when the cell held one, else the numeric value, else blank. A
    plain-number 1n+ cell can echo formula "" with value "1" (ledger
    2026-10-02..13), so `before` alone would let ctrl-z wipe a real mark."""
    before = (r.get("before") or "").strip()
    if before.startswith("="):
        return before
    bv = (r.get("before_value") or "").strip()
    if bv in ("", "missing value"):
        return ""
    return bv


def write_1n_via_daemon(writes: list[RouteResult], week_mw: str,
                        src: Optional[str] = None):
    """1n+ week-cell writes through the daemon (POST /batch_write, one
    round-trip, journaled row-anchored with `week`, double-written):
    cumulative → append "+inc", variable → append "+minutes", standard → set
    minutes (1 when unknown). Echoes "weekRow=N|<col>=<val>|…" + PRE lines
    for the week_row regex and parse_pre_lines. A write the daemon did not
    apply (unreachable, week row missing) comes back rc 1 (_daemon_failed);
    None only when there is nothing to write."""
    if not writes:
        return None
    body = []
    for w in writes:
        if w.is_cumulative_1n:
            body.append({"col": w.col_letter, "value": f"+{w.cumulative_increment}", "mode": "append"})
        elif w.is_variable_1n:
            body.append({"col": w.col_letter, "value": f"+{w.write_value or 1}", "mode": "append"})
        else:
            body.append({"col": w.col_letter, "value": w.write_value or 1, "mode": "set"})
        body[-1].update(_task_field(w))
    try:
        # fallback=False (bug 2026-11-25): with the daemon unreachable the
        # client's own ssh fallback appended each cell, and the caller's raw
        # script then appended the minutes a second time. The client writes
        # nothing in that case and there is no raw script any more.
        resp = neon_excel.batch_write(
            "1n+", body, date=week_mw,
            src=src or ("did " + ", ".join(w.item.name for w in writes)),
            fallback=False)
    except Exception as e:  # noqa: BLE001
        return _daemon_failed("/batch_write", "1n+ write", f"{type(e).__name__}: {e}")
    if neon_excel.is_queued(resp):
        return _queued_proc("/batch_write", resp, "1n+ write")
    if resp and resp.get("timeout"):
        # The daemon may still apply it (2026-11-04): the raw-script retry
        # would double an add/append. Fail the write; no fallback.
        print(f"1n+ daemon write timed out ({resp.get('error')}); not retried", file=sys.stderr)
        return subprocess.CompletedProcess(args=["excel-http", "/batch_write"], returncode=1,
                                           stdout="", stderr=resp.get("error") or "timeout")
    if not resp or not resp.get("ok") or resp.get("fallback"):
        return _daemon_failed("/batch_write", "1n+ write", str((resp or {}).get("error") or "daemon unreachable"))
    results = resp.get("results") or []
    if len(results) != len(writes):
        return _daemon_failed("/batch_write", "1n+ write",
                              f"echo mismatch ({len(results)}/{len(writes)} cells), "
                              + _mismatch_hint(resp, "week row"))
    echo = f"weekRow={resp.get('row')}|"
    pre_lines = []
    for w, r in zip(writes, results):
        echo += f"{w.col_letter}={r.get('value', '')}|"
        pre_lines.append(f"PRE\t{w.col_letter}\t{_pre_image_text(r)}")
    broken = resp.get("chain_broken_cols")
    if broken:
        print(f"1n+ ledger chain broken on {broken} (edited outside the daemon)", file=sys.stderr)
    return subprocess.CompletedProcess(args=["excel-http", "/batch_write"], returncode=0,
                                       stdout="OK:" + echo + "\n" + "\n".join(pre_lines) + "\n",
                                       stderr="")


def verify_0n_output(stdout: str, writes: list) -> Optional[str]:
    """None when the 0n AppleScript's verify echo ("OK:row=N|<col>=<val>|...")
    confirms every write; otherwise why not. rc 0 alone is not proof: on
    2026-10-17 the ix-osa helper was mid-edit while dtd retried seven
    completions on ix, every run returned 0 with no OK echo, did-fast
    reported "0n ✓", and nothing had been written. Cumulative habits echo
    old+new, so only their presence is checked."""
    text = (stdout or "").strip()
    first = text.splitlines()[0] if text else ""
    if not first.startswith("OK:row="):
        return f"0n verify: no OK:row echo ({first[:80]!r})"
    echoed = {}
    for seg in first.split("|")[1:]:
        if "=" in seg:
            k, v = seg.split("=", 1)
            echoed[k.strip()] = v.strip()
    for w in writes:
        col, want = str(w.col_num), w.write_value
        got = echoed.get(col)
        if got is None:
            return f"0n verify: column {col} missing from echo"
        if _adds_0n(w):
            continue
        try:
            if abs(float(got) - float(want)) > 1e-6:
                return f"0n verify: column {col} reads {got}, wrote {want}"
        except (TypeError, ValueError):
            if str(got) != str(want):
                return f"0n verify: column {col} reads {got!r}, wrote {want!r}"
    return None


def _did_src(names: list[str]) -> str:
    """Ledger `src` label for a /did credit: the habit/task names earning it."""
    uniq = list(dict.fromkeys(n for n in names if n))
    if not uniq:
        return "did"
    if len(uniq) == 1:
        return f"did {uniq[0]}"
    return "did batch: " + ",".join(uniq)


def _warn_chain_broken(resp: dict, sheet: str = "0分") -> None:
    """Warn-only chain feedback from the excel-http daemon: "broken" means the
    cell was modified outside the daemon since its last ledger entry. Surface
    it on stderr; never fail the write it accompanies."""
    cols: list[str] = []
    if resp.get("chain") == "broken" and resp.get("col"):
        cols.append(resp["col"])
    for c in resp.get("chain_broken_cols") or []:
        if c not in cols:
            cols.append(c)
    for item in resp.get("results") or []:
        if isinstance(item, dict) and item.get("chain") == "broken":
            c = item.get("col")
            if c and c not in cols:
                cols.append(c)
    for c in cols:
        print(f"⚠ {sheet}!{c} chain broken — cell modified outside daemon",
              file=sys.stderr)


def _kid_time_block_minutes(r) -> Optional[int]:
    """Minutes a kid-time result (xk20/xk22/xk26 habit, or a card/item on
    the 0n:xk20 / 0n:xk22 domain route) adds to 0分!X, a point per minute
    via 0n!AZ — the block credit a range-inferred completion of it earns.
    None for anything else."""
    if not r.item.block_inferred:
        return None
    if _0n_domain_header(r.fen_col) and r.item.time_range:
        return time_range_minutes(*r.item.time_range) or None
    if r.step == "0n" and r.item.name.lower() in KID_TIME_0N:
        return int(r.write_value or 0) or None
    return None


def resolve_block_credit(block: str, cur_block: str,
                         now: datetime) -> tuple[str, Optional[str]]:
    """Decide what a /did block-override (e.g. "...  巳") should do.

    Returns (action, detail):
      ("skip", None)   — `block` IS the current block. 0分!G:O's current-
                          block cell is a live "=D-SUM(locked)" formula (see
                          scripts/build-order-daemon.py), so an ordinary
                          domain-column write already lands there for free —
                          nothing extra to write.
      ("future", why)  — `block` has not started yet today. Nothing
                          meaningful to credit; caller should warn and fall
                          back to the current-block default rather than
                          write to a cell that doesn't represent elapsed
                          time.
      ("credit", col)  — `block` is an earlier, already-locked block today.
                          `col` is its 0分 column letter (G:O) to append the
                          points to directly. Safe against double-crediting
                          the current block: bumping a locked block's literal
                          increases SUM(locked), which the current block's
                          live formula subtracts — so its residual nets back
                          to unchanged (D also rose by the same amount from
                          the ordinary domain write) even though this credit
                          runs in the same batch.
    """
    if block == cur_block:
        return ("skip", None)
    if is_future_block(BLOCK_START[block], now=now):
        return ("future", f"block {block} hasn't happened yet today")
    return ("credit", neon_cols.col("0分", block))


_RESIDUAL_RE = re.compile(r"\bD\$?\d+|SUM\(", re.IGNORECASE)
_past_block_formulas: dict[tuple[str, str], Optional[str]] = {}


def resolve_past_block_credit(block: str, target_date: str) -> tuple[str, Optional[str]]:
    """Block credit on a PAST day's row (JM 2026-11-02). By then
    build-order-daemon has locked every G:O cell to a literal, so the block's
    column takes the points directly: ("credit", col). If a missed lock left
    the cell as the live "=D-SUM(locked)" residual, it already counts them
    (D rose with the domain write), so appending would double-count:
    ("residual", why). An unreadable cell is treated the same way."""
    col = neon_cols.col("0分", block)
    key = (target_date, col)
    if key not in _past_block_formulas:
        try:
            resp = neon_excel.read("0分", col, date=target_date) or {}
        except Exception:  # noqa: BLE001
            resp = {}
        _past_block_formulas[key] = str(resp.get("formula") or "") if resp.get("ok") else None
    formula = _past_block_formulas[key]
    if formula is None or _RESIDUAL_RE.search(formula):
        return ("residual", f"0分!{col} on {target_date} is still a live formula or unreadable")
    return ("credit", col)


def _idem_key(tag: str, r, target_date: str, col: str) -> Optional[str]:
    """excel-http idempotency key for one 0分 append: a Todoist task credits a
    column at most once per target day per append kind. dtd retries a
    completion whose did-fast was watchdog-killed AFTER its append landed;
    the daemon drops the replay (bug 2026-10-12: +25 x3 in 0分!U). Name-only
    items (no task id) get none: repeats of those are legitimate."""
    tid = (r.todoist_task or {}).get("id") if r is not None else None
    _comp_of = getattr(getattr(r, "item", None), "tag_companion_of", None)
    if tid and _comp_of:
        # A tag companion (TAG_1N_HABITS) credits once per tagged SESSION, not
        # once per card per day: two tagged tasks on one day are two credits,
        # and the weekly card they share must not make the second a "replay".
        _rng = "-".join(r.item.time_range) if r.item.time_range else r.item.time_value
        return f"{tag}:{tid}@{target_date}:{col}#{_comp_of}:{_rng}"
    return f"{tag}:{tid}@{target_date}:{col}" if tid else None


def _idem_task(key: str) -> str:
    """The Todoist task id inside an _idem_key ("tag:<tid>@day:col...")."""
    return key.split(":", 1)[-1].split("@", 1)[0]


def _task_field(r) -> dict:
    """{"task": <Todoist id>} for a routed write whose card is known, else {}.
    Journaled per cell so the Neon ledger hangs off tasks (2026-12-06)."""
    tid = ((getattr(r, "todoist_task", None) or {}).get("id")) if r is not None else None
    return {"task": str(tid)} if tid else {}


def _batch_landed(result) -> bool:
    """A batch CompletedProcess means "written" only on rc 0 AND no ERROR
    echo: append_0fen_batch returns rc 0 with stdout "ERROR: date … not
    found" for a missing day row (the old AppleScript shape), so rc alone
    reported that miss as a success. None (no batch) counts as landed."""
    if result is None:
        return True
    return result.returncode == 0 and not (result.stdout or "").lstrip().startswith("ERROR")


def append_0fen_batch(appends: list[tuple[str, object]], target_date: str,
                      src_names: list[str], tag: str,
                      idem: Optional[list] = None) -> subprocess.CompletedProcess:
    """Batch 0分 appends via the excel-http daemon — ONE round-trip (the row
    is resolved once server-side; each append is journaled + chain-checked).

    `appends` = [(col, value)] where value is a numeric point count (→ "+N")
    or a ready-made append string (e.g. "+'1n+'!K5"), passed through as-is.
    Empty-cell / bare-number / formula normalization happens server-side.

    Returns a CompletedProcess shaped like the old ix_run(osascript) result so
    the output builder and error handling downstream stay unchanged:
      rc 0, stdout "OK:<tag> row=N"                — all appends landed
      rc 0, stdout "ERROR: date … not found in 0分" — same string the old
                                                     AppleScript returned
      rc 1, stderr <error>                          — daemon/transport failure
    """
    values = [(col, v if isinstance(v, str) else (f"+{v}" if v >= 0 else f"{v}"))
              for col, v in appends]
    if idem and any(idem):
        # The idem key embeds the Todoist task id (_idem_key): journal it as
        # the write's task too (JM Dash: everything hangs off tasks).
        values = [{"col": c, "value": v, **({"idem": k, "task": _idem_task(k)} if k else {})}
                  for (c, v), k in zip(values, idem)]
    try:
        resp = neon_excel.batch_append("0分", values, date=target_date,
                                       src=_did_src(src_names))
    except Exception as e:  # noqa: BLE001 — surface as the old rc!=0 path
        return subprocess.CompletedProcess("excel-http", 1, stdout="", stderr=str(e))
    if neon_excel.is_queued(resp):
        return _queued_proc("/batch", resp, f"0分 append ({tag})")
    _warn_chain_broken(resp)
    sub_results = [r for r in resp.get("results") or [] if isinstance(r, dict)]
    if resp.get("ok"):
        row = resp.get("row")
        if row is None:  # ssh fallback: per-cell results carry the row
            row = next((r.get("row") for r in sub_results if r.get("row")), "?")
        return subprocess.CompletedProcess("excel-http", 0,
                                           stdout=f"OK:{tag} row={row}", stderr="")
    err = str(resp.get("error")
              or next((r.get("error") for r in sub_results if r.get("error")), "")
              or "excel-http batch append failed")
    if "date_not_found" in err:
        return subprocess.CompletedProcess(
            "excel-http", 0,
            stdout=f"ERROR: date {target_date} not found in 0分", stderr="")
    return subprocess.CompletedProcess("excel-http", 1, stdout="", stderr=err)


def append_hcbi_via_daemon(appends: list[dict], target_date: str, src: str):
    """hcbi "+N" appends through the daemon (POST /batch, one round-trip).
    appends = [{"col", "value": "+N", "idem"?}]. Returns a CompletedProcess-
    shaped object with the old script's "OK:hcbi row=N" echo (undo-fast and
    the output JSON key off returncode/stdout), rc 1 + stderr on failure."""
    items = [{k: v for k, v in a.items() if v is not None} for a in appends]
    try:
        resp = neon_excel.batch_append("hcbi", items, date=target_date, src=src)
    except Exception as e:  # noqa: BLE001
        return subprocess.CompletedProcess(args=["excel-http", "/batch"], returncode=1,
                                           stdout="", stderr=f"hcbi daemon append failed: {e}")
    if neon_excel.is_queued(resp):
        return _queued_proc("/batch", resp, "hcbi append")
    if not resp or not resp.get("ok"):
        err = (resp or {}).get("error") or "; ".join(
            str(r.get("error")) for r in (resp or {}).get("results", []) if not r.get("ok"))
        return subprocess.CompletedProcess(args=["excel-http", "/batch"], returncode=1,
                                           stdout="", stderr=f"hcbi daemon append failed: {err}")
    row = resp.get("row") or ((resp.get("results") or [{}])[0].get("row"))
    broken = resp.get("chain_broken_cols")
    if broken:
        print(f"hcbi ledger chain broken on {broken} (edited outside the daemon)", file=sys.stderr)
    return subprocess.CompletedProcess(args=["excel-http", "/batch"], returncode=0,
                                       stdout=f"OK:hcbi row={row}", stderr="")


def parse_pre_lines(stdout: str) -> dict[str, str]:
    """Parse 'PRE\\t<col>\\t<value>' pre-image lines emitted by the 0n/1n+
    write scripts. Returns {col_key: prev_value_text}; missing value → ''."""
    pre: dict[str, str] = {}
    for line in stdout.splitlines():
        if line.startswith("PRE\t"):
            parts = line.split("\t", 2)
            if len(parts) >= 2:
                pre[parts[1]] = parts[2] if len(parts) > 2 else ""
    return pre


# ---------------------------------------------------------------------------
# Toggl timer stop
# ---------------------------------------------------------------------------

TOGGL_CLI = Path.home() / "i446-monorepo/mcp/toggl_server/toggl_cli.py"


def _toggl_api():
    """Load toggl_cli.py's own toggl_api handle (importlib, same pattern as the
    ix_osa/mark-completed imports above) instead of duplicating its API-key
    loading and sys.path setup here. Lazy: only paid by callers that actually
    touch Toggl (trim/overlap checks), not --refresh-cache/--ritual runs."""
    spec = importlib.util.spec_from_file_location("toggl_cli_lib", TOGGL_CLI)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod.toggl_api


def am_overwrite_refusals(items, now: Optional[datetime] = None, entries=None) -> list[dict]:
    """One refused result per range item that looks like a PM time typed as AM
    for an earlier day (toggl_api.am_overwrite_warning, shared with tg-fast).
    Empty when nothing is suspect or the check itself fails: a broken check
    must never block a completion."""
    out: list[dict] = []
    today = _daytime.today()
    for it in items:
        tr, td = it.time_range, it.target_date
        if not tr or not td or getattr(it, "tag_companion_of", None):
            continue
        try:
            mo, dy = (int(x) for x in td.split("/"))
            day = date(today.year, mo, dy)
            if day >= today:
                continue
            start_dt = datetime(day.year, day.month, day.day, int(tr[0][:2]), int(tr[0][2:4]), tzinfo=_tz())
            end_dt = datetime(day.year, day.month, day.day, int(tr[1][:2]), int(tr[1][2:4]), tzinfo=_tz())
            warn = _toggl_api().am_overwrite_warning(start_dt, end_dt, now=now, entries=entries)
        except Exception as e:  # noqa: BLE001
            print(f"am-overwrite check failed: {e}", file=sys.stderr)
            continue
        if warn:
            out.append({"name": it.name, "step": "refused", "reason": warn})
    return out


def _trim_toggl_range(start_dt: datetime, end_dt: datetime) -> list[str]:
    """Ensure no existing Toggl entry keeps covering [start_dt, end_dt)
    before a new entry lands there. Thin delegate to toggl_api.trim_range
    (promoted out of here 2026-07-19 once janus.py's entry-edit-to-a-new-
    time feature needed the identical overlap-cleanup logic — originally
    added here 2026-07-16 after backfilling "asha" then "asha prep" over the
    same half hour double-counted both time and points)."""
    return _toggl_api().trim_range(start_dt, end_dt)


def _trim_toggl_range_keeping(start_dt: datetime, end_dt: datetime, keep_id) -> tuple:
    """_trim_toggl_range for a range that replaces one known entry
    (--replace-entry). -> (log lines, kept); see toggl_api.trim_range_keeping."""
    return _toggl_api().trim_range_keeping(start_dt, end_dt, keep_id)


def _parse_stop_minutes(output: str) -> Optional[int]:
    """Parse duration minutes from toggl_cli stop output.

    Handles '(39m)', '(48min)', '(1h03m)', '(2h)'. Returns None if absent.
    """
    m = re.search(r"\((?:(\d+)h)?(\d+)m(?:in)?\)", output)
    if m:
        return int(m.group(1) or 0) * 60 + int(m.group(2))
    m = re.search(r"\((\d+)h\)", output)
    if m:
        return int(m.group(1)) * 60
    return None


def _range_in_toggl(name: str, tr: tuple, day: date) -> bool:
    """An entry named `name` already overlaps the HHMM-HHMM range `tr` (run
    toggl_minutes_for first: it fills _TOGGL_TODAY)."""
    lo = datetime(day.year, day.month, day.day, int(tr[0][:2]), int(tr[0][2:]), tzinfo=_tz())
    hi = datetime(day.year, day.month, day.day, int(tr[1][:2]), int(tr[1][2:]), tzinfo=_tz())
    for e in _TOGGL_TODAY or []:
        if header_normalize(e.get("description") or "") != header_normalize(name):
            continue
        start = datetime.fromisoformat(e["start"].replace("Z", "+00:00")).astimezone(_tz())
        stop = (datetime.fromisoformat(e["stop"].replace("Z", "+00:00")).astimezone(_tz())
                if e.get("stop") else datetime.now(_tz()))
        if start < hi and stop > lo:
            return True
    return False


def hiit_day_minutes(session, typed: Optional[int], tr, toggl_total: int, cell: float,
                     in_toggl: bool) -> int:
    """The day's hiit minutes for 0n. JM does several sessions a day, and the
    cell is SET so a retry or a second log of one session can't double it:
    the day's Toggl total, plus a range Toggl doesn't have yet, or a typed
    value when Toggl has nothing. Never below the cell: a bare close with Toggl
    down must not wipe it (and a hand edit there survives)."""
    total = toggl_total
    if tr and not in_toggl:
        total += time_range_minutes(tr[0], tr[1])
    elif not toggl_total and typed:
        total = typed
    return int(max(total, cell, 1))


def apply_hiit_day_total(results: list, target_date: str) -> None:
    """Runs after the timer stop, so the session just ended is in the total."""
    for r in results:
        if r.step != "0n" or r.item.name.lower() != "hiit":
            continue
        typed = r.item.time_value
        if r.item.time_range or typed is not None:
            r.session_minutes = r.write_value
        toggl_total = toggl_minutes_for("hiit") or 0
        tr = r.item.time_range
        in_toggl = bool(tr) and _range_in_toggl("hiit", tr, _daytime.today())
        cur = neon_excel.read("0n", neon_cols.col_letter(r.col_num), date=target_date)
        try:
            cell = float(cur.get("value") or 0)
        except (TypeError, ValueError):
            cell = 0.0
        r.write_value = hiit_day_minutes(r.write_value, typed, tr, toggl_total, cell, in_toggl)


def apply_timer_minutes(results: list, toggl_stop: Optional[dict]) -> None:
    """Backfill variable-task values from the stopped Toggl timer.

    Variable tasks picked without an explicit time (e.g. from dtd) default to
    1 minute (0n) or a static default (1n+). If the timer we just stopped
    matches the task, its elapsed minutes are the time the user would have
    typed — use them. Explicit user-provided values always win.
    """
    if not toggl_stop or not toggl_stop.get("minutes"):
        return
    mins = toggl_stop["minutes"]
    desc = _timer_key(toggl_stop.get("description", ""))
    var_0n = {v.lower() for v in VARIABLE_0N}
    for r in results:
        if _timer_key(r.item.name) != desc:
            continue
        explicit = (r.item.time_value is not None
                    or r.item.points_override is not None
                    or r.item.time_range)
        if explicit:
            continue
        if r.step == "0n" and r.item.name.lower() in var_0n and r.write_value == 1:
            r.write_value = mins
            r.item.time_value = mins
        elif r.step == "1n" and getattr(r, "is_variable_1n", False):
            # Same base + rate×minutes formula as the routing path — raw
            # minutes would over/under-credit rated habits (长冥想 .5/m,
            # AoS 15+1/m). The week CELL takes the raw minutes (write_value,
            # 2026-07-27 redesign); the computed points go to 0分.
            resolved = header_normalize(
                ONENEON_ALIASES.get(r.item.name.lower(), r.item.name.lower()))
            if resolved in THRESHOLD_1N and mins < THRESHOLD_1N[resolved]["min"]:
                # 长 habits: timer below the minimum → no credit at all
                r.step = "skipped"
                r.error = (f"{r.item.name}: {mins}m < "
                           f"{THRESHOLD_1N[resolved]['min']}m threshold — no credit")
                continue
            r.variable_value = (variable_1n_points(resolved, mins)
                                + (r.item.bonus_points or 0))
            # Threshold (长) habits append POINTS to the week cell, not
            # minutes; BASE_IN_CELL_1N habits append their base points.
            if resolved in BASE_IN_CELL_1N:
                r.write_value = VARIABLE_1N_BASES[resolved]
            else:
                r.write_value = (r.variable_value or 1) if resolved in THRESHOLD_1N else mins
            r.item.time_value = mins
        elif r.step == "variable" and r.item.name.lower() in VARIABLE_DOMAIN:
            # bball/run/walk/nap/etc.: points = elapsed minutes (+ any bonus).
            # Without this they log 0 when completed from dtd with a timer up.
            r.fen_points = (mins + VARIABLE_SESSION_BONUS.get(r.item.name.lower(), 0)
                            + (r.item.bonus_points or 0))
            r.item.time_value = mins


_TIME_EST_RE = re.compile(r"\((\d+)\)")


def synth_kid_time_writes(results: list, toggl_stop: Optional[dict],
                          headers: dict) -> list:
    """0n minute writes for results whose domain is a "0n:<header>" route
    (xk20 / xk22, user request 2026-10-02). For each Todoist-matched or
    ad-hoc item carrying such a route, return a synthesized step="0n"
    RouteResult on that header's column, cumulative (xk20/xk22 are in
    CUMULATIVE_0N) — the same write "/did xk20 <minutes>" makes. Minutes,
    in order: an explicit HHMM-HHMM range; the Toggl timer just stopped for
    this task (toggl_stop.description == the item name); the card's "(N)"
    estimate; the card's [N] (a point per minute, since 0n!AZ -> 0分!X
    credits minutes at that rate anyway); else 1, with a warning.
    Never marks the kid habit itself complete (completed-today skips
    kid_time_for results) and closes no Todoist task of its own."""
    h0n_norm = {header_normalize(k): v for k, v in headers.get("0n", {}).items()}
    out = []
    for r in results:
        header = _0n_domain_header(r.fen_col)
        if not header or r.step not in ("todoist", "variable"):
            continue
        col = h0n_norm.get(header_normalize(header))
        if col is None:
            print(f"⚠ {r.item.name}: no 0n column headed {header!r} — kid minutes not written",
                  file=sys.stderr)
            continue
        minutes = None
        if r.item.time_range:
            minutes = time_range_minutes(*r.item.time_range)
        elif (toggl_stop and toggl_stop.get("minutes")
                and _timer_key(toggl_stop.get("description", "")) == _timer_key(r.item.name)):
            minutes = toggl_stop["minutes"]
        elif r.todoist_task and _TIME_EST_RE.search(r.todoist_task.get("content", "")):
            minutes = int(_TIME_EST_RE.search(r.todoist_task["content"]).group(1))
        elif r.item.points_override:
            minutes = r.item.points_override
        elif r.fen_points > 0:
            minutes = r.fen_points
        if not minutes or minutes <= 0:
            minutes = 1
            print(f"⚠ {r.item.name}: no minutes (range/timer/(N)/[N]) — {header} +1",
                  file=sys.stderr)
        kid_item = ParsedItem(raw=header, name=header, target_date=r.item.target_date,
                              time_value=minutes)
        out.append(RouteResult(item=kid_item, step="0n", col_num=col,
                               write_value=minutes, kid_time_for=r.item.name))
    return out


def _timer_key(s: str) -> str:
    """Normalized task/timer name: no 😈, no (N)/[N]/{N} annotations,
    single-spaced, lowercase."""
    return " ".join(ANNOT_RE.sub("", s.replace("😈", "")).split()).lower()


_AGENT_CLAIMS_MOD = None


def _agent_claims():
    """tools/did/agent_claims.py, loaded once by path (timer ↔ task links)."""
    global _AGENT_CLAIMS_MOD
    if _AGENT_CLAIMS_MOD is None:
        spec = importlib.util.spec_from_file_location(
            "agent_claims_for_timers", Path(__file__).resolve().parent / "agent_claims.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _AGENT_CLAIMS_MOD = mod
    return _AGENT_CLAIMS_MOD


def stop_matching_toggl(item_names: list[str], task_ids: Optional[list[str]] = None) -> Optional[dict]:
    """If a running Toggl timer matches any item name, stop it.

    Returns dict with timer info (including parsed duration "minutes")
    if stopped, None otherwise.

    By id first (2026-11-14): a timer started with `toggl_cli start --task
    <id>` is linked to its task (agent_claims.task_for_entry). When the RUNNING
    entry is linked, it stops iff its task is among `task_ids`; an unlinked
    entry (phone, MCP toggl_start) matches by name as before. `task_ids=None`
    (ritual paths) is a pure name match.
    """
    try:
        proc = subprocess.run(
            ["python3", str(TOGGL_CLI), "current"],
            capture_output=True, text=True, timeout=10,
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None

        # Parse "Running: HH:MM-running <desc> @<project> (running) [id:NNN]"
        line = proc.stdout.strip()
        if not line.startswith("Running:"):
            return None

        # Strip "Running: " prefix and time prefix like "07:34-running "
        desc_part = line[len("Running:"):].strip()
        time_prefix = re.match(r"\d{2}:\d{2}-running\s+", desc_part)
        if time_prefix:
            desc_part = desc_part[time_prefix.end():]

        # Extract description (before " @")
        at_idx = desc_part.find(" @")
        desc = desc_part[:at_idx].strip() if at_idx >= 0 else desc_part.split("(")[0].strip()

        # Check if any item matches the timer description. Compared on the
        # annotation-free form: a timer started from janus/tg keeps "[15]" or
        # "(30)" in its description ("post babyssiter ad [15]", 2026-10-11)
        # and a ritual card's name carries 😈 while its timer reads "-1g", so
        # an exact compare left those timers running after a dtd ⌥⏎.
        linked = None
        _rid = re.search(r"\[id:(\d+)\]", line)
        if _rid and task_ids is not None:
            try:
                linked = _agent_claims().task_for_entry(_rid.group(1))
            except Exception:  # noqa: BLE001 — the link store is advisory
                linked = None
        if linked:
            matched = str(linked) in {str(t) for t in task_ids}
        else:
            desc_key = _timer_key(desc)
            matched = bool(desc_key) and any(_timer_key(n) == desc_key for n in item_names)
        if not matched:
            return None

        # Stop the timer
        stop_proc = subprocess.run(
            ["python3", str(TOGGL_CLI), "stop"],
            capture_output=True, text=True, timeout=10,
            stdin=subprocess.DEVNULL,
        )
        _id = re.search(r"\[id:(\d+)\]", line)
        return {"description": desc, "stopped": stop_proc.returncode == 0,
                "id": _id.group(1) if _id else None,
                "output": stop_proc.stdout.strip(),
                "minutes": _parse_stop_minutes(stop_proc.stdout)}
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Todoist close
# ---------------------------------------------------------------------------

def _todoist_request(url: str, method: str = "GET", timeout: float = 15.0):
    """Wrapped HTTP call returning (status, body_bytes) or raising."""
    req = urllib.request.Request(url, method=method, headers={
        "Authorization": f"Bearer {TODOIST_TOKEN}",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read()


def _classify_error(e: Exception) -> tuple[str, bool]:
    """Return (error_string, is_transient). Transient → retry once."""
    import socket
    if isinstance(e, urllib.error.HTTPError):
        try:
            body = e.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            body = ""
        # 429 = rate limit: Todoist did nothing, so a retry is the right answer
        # (2026-11-24; it used to fail the close outright with no second try).
        is_transient = e.code >= 500 or e.code == 429
        return f"HTTP {e.code}: {body}".strip(), is_transient
    if isinstance(e, urllib.error.URLError):
        return f"URLError: {e.reason!r}", True
    if isinstance(e, socket.timeout):
        return "timeout", True
    return repr(e), False


def _fetch_task_by_id(task_id: str) -> Optional[dict]:
    """Fetch a single task by id, shaped like the other task dicts in this
    file (id/content/labels/due/due_string/recurring). None on any failure."""
    try:
        status, body = _todoist_request(f"{TODOIST_BASE}/tasks/{task_id}")
        if status != 200:
            return None
        t = json.loads(body)
        due = t.get("due") or {}
        return {
            "id": t.get("id", ""),
            "content": t.get("content", ""),
            "labels": t.get("labels", []),
            "due": due.get("date", ""),
            "due_string": due.get("string", "") or "",
            "recurring": bool(due.get("is_recurring")),
            **_pid(t), **_link(t),
        }
    except Exception:
        return None


def completed_id_map(id_to_name: dict, close_results: dict,
                     catch_up_results: Optional[dict] = None) -> dict:
    """name -> Todoist id for every card this run finished in Todoist, for
    completed-today's `ids` (the id-hide in dtd, the phone and the refresh).

    An overdue daily habit is finished by catch_up_recurring, not /close, and
    used to be left out: recorded by name with no id. The phone hides by id
    only, so the card stayed listed off the cache's stale `today` row and each
    tap ran did-fast again (bug 2026-12-26, "i keep marking 1st hci done but
    it comes back": five `did 大洗` on 12-25). A failed close or catch-up
    records no id, which is what lets _reclose_owed re-drive it."""
    out = {}
    for results in (close_results, catch_up_results or {}):
        for tid, (ok, _err) in results.items():
            if ok and tid in id_to_name:
                out[id_to_name[tid]] = tid
    return out


def _reclose_owed(task: dict, done_ids: set, today_str: str, fetch=None) -> Optional[dict]:
    """A recurring card whose NAME is already in completed-today: is its
    Todoist close still owed? Returns the live task (due sliced to a date)
    when it is, else None (= skip the re-close, the old behaviour).

    completed-today records the name whether or not the close landed (Step 7),
    and only an ok close records the id. Bug 2026-11-23: "1 vm+li+msgr" got
    its 1n+ mark and 分 at 13:55, the close did not land, and the name alone
    made every later run that day skip the close; the card came back the next
    morning still due 11-23. So the name is not proof. Proof the close landed
    is the id in completed-today, or a live due date past today. A task that
    cannot be read is left alone: a second close on a recurrence that did
    advance skips an occurrence (the 2026-06-27 drift)."""
    tid = str(task.get("id") or "")
    if not tid or tid in done_ids:
        return None
    live = (fetch or _fetch_task_by_id)(tid)
    if not live:
        return None
    due = (live.get("due") or "")[:10]
    if not due or due > today_str:
        return None
    return {**live, "due": due}


def _retryable_close_failures(fast: list, close_results: dict) -> list[tuple[str, str, str]]:
    """(name, task id, error) for every Todoist close that was attempted,
    failed, and is safe to re-drive by running the whole completion again.

    A failed close used to exit 0: dtd showed a tick and the card came back
    the next morning (2026-11-23, "1 vm+li+msgr"). These now fail the run, so
    dtd's retry queue re-runs it and _reclose_owed lets the close through.
    Only done/not-done completions qualify (JM 2026-11-24): a plain Todoist
    task or a binary 1n+ card re-runs harmlessly (the cell is set, the 0分
    append carries an idem key). Anything that records minutes (0₦ habits,
    variable and cumulative 1n+, a time range or minutes on the item) would
    count them twice, so those keep the old quiet behaviour; the failure is
    still printed to stderr. A close that was never attempted (a guard skip)
    is not a failure."""
    out = []
    for r in fast:
        tid = (r.todoist_task or {}).get("id")
        if not tid or tid not in close_results:
            continue
        ok, err = close_results[tid]
        if ok:
            continue
        it = r.item
        if (it.time_range or it.time_value is not None
                or getattr(it, "tag_companion_of", None) or getattr(r, "kid_time_for", None)):
            continue
        if r.step == "todoist" or (r.step == "1n" and not r.is_variable_1n
                                   and not r.is_cumulative_1n):
            out.append((it.name, tid, err or "close failed"))
    return out


def _verify_closed(task_id: str) -> tuple[bool, str | None]:
    """Read back the task; return (closed_ok, error). 404 = closed (archived).

    Recurring tasks are tricky: completing one increments due date instead of
    archiving, so `checked` may stay false. We treat those as ok if the GET
    succeeds and `due.is_recurring` is true.
    """
    try:
        status, body = _todoist_request(f"{TODOIST_BASE}/tasks/{task_id}", "GET")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return True, None  # archived
        msg, _ = _classify_error(e)
        return False, f"verify_failed: {msg}"
    except Exception as e:
        msg, _ = _classify_error(e)
        return False, f"verify_failed: {msg}"

    try:
        data = json.loads(body)
    except Exception as e:
        return False, f"verify_failed: bad json {e!r}"

    if data.get("checked") is True:
        return True, None
    due = data.get("due") or {}
    if due.get("is_recurring"):
        return True, None  # recurring tasks reschedule, not archive
    return False, "verify_failed: task still open after close"


def _live_todoist_search(query: str) -> Optional[dict]:
    """Search all open Todoist tasks by text. Returns best match or None.

    Used as a fallback when the neon-labeled task cache misses. Paginates
    through today + overdue + upcoming (7 days) tasks and applies the same
    word-overlap matching as the cache path to avoid false positives.
    """
    try:
        from urllib.parse import quote
        all_tasks: list[dict] = []
        # Fetch today+overdue and next 7 days in two calls
        for filt in ("today | overdue", "7 days"):
            cursor = None
            for _ in range(3):  # max 3 pages per filter
                url = f"{TODOIST_BASE}/tasks/filter?query={quote(filt)}&limit=100"
                if cursor:
                    url += f"&cursor={cursor}"
                req = urllib.request.Request(url, headers={
                    "Authorization": f"Bearer {TODOIST_TOKEN}",
                })
                with urllib.request.urlopen(req, timeout=10) as resp:
                    raw = json.loads(resp.read())
                tasks = raw if isinstance(raw, list) else raw.get("results", [])
                for t in tasks:
                    all_tasks.append({
                        "id": t.get("id", ""),
                        "content": t.get("content", ""),
                        "labels": t.get("labels", []),
                        # Carry due info so the future-due close guard in main()
                        # works for live-search matches too (it reads .due).
                        "due": (t.get("due") or {}).get("date", ""),
                        "due_string": (t.get("due") or {}).get("string", "") or "",
                        "recurring": bool((t.get("due") or {}).get("is_recurring")),
                        **_pid(t), **_link(t),
                    })
                cursor = raw.get("next_cursor") if isinstance(raw, dict) else None
                if not cursor:
                    break
        if not all_tasks:
            return None
        # Deduplicate by id
        seen = set()
        unique = []
        for t in all_tasks:
            if t["id"] not in seen:
                seen.add(t["id"])
                unique.append(t)
        best = match_todoist_task(query, unique)
        return best
    except Exception:
        return None


def defer_todoist_task(task_id: str, defer_date: str, points_claimed: int,
                       current_content: str) -> tuple[bool, str | None]:
    """Reschedule a task and deduct claimed points from its [N] value."""
    # 1. Reschedule to defer_date
    try:
        body = json.dumps({"due_date": defer_date}).encode()
        req = urllib.request.Request(
            f"{TODOIST_BASE}/tasks/{task_id}",
            data=body,
            headers={
                "Authorization": f"Bearer {TODOIST_TOKEN}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        urllib.request.urlopen(req, timeout=15)
    except Exception as e:
        return False, f"reschedule failed: {e}"

    # 2. Deduct points from [N] in the task content (a split's pairs are
    # walked in order, each clamped at 0: lib/fen_split.deduct_points)
    if points_claimed > 0:
        new_content = fen_split.deduct_points(current_content, points_claimed)
        if new_content != current_content:
            try:
                body = json.dumps({"content": new_content}).encode()
                req = urllib.request.Request(
                    f"{TODOIST_BASE}/tasks/{task_id}",
                    data=body,
                    headers={
                        "Authorization": f"Bearer {TODOIST_TOKEN}",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=15)
            except Exception:
                pass  # content update is best-effort

    return True, None


def _close_landed(task_id: str, expected_due: str | None) -> bool:
    """After a transient failure on POST /close: did the close go through
    anyway? True when the task reads back checked, or (recurring) its due
    date is no longer the one the caller saw before closing. Unknown (GET
    failed, or no expected_due to compare) -> False, i.e. retry as before."""
    try:
        _s, body = _todoist_request(f"{TODOIST_BASE}/tasks/{task_id}", "GET")
        data = json.loads(body)
    except urllib.error.HTTPError as e:
        return e.code == 404   # archived = closed
    except Exception:
        return False
    if data.get("checked") is True:
        return True
    due = (data.get("due") or {}).get("date")
    return bool(expected_due) and due is not None and due != expected_due


DUP_CLOSE_WINDOW_S = 120


def _recent_recurring_close(task_id: str, window_s: int = DUP_CLOSE_WINDOW_S,
                            now: datetime | None = None) -> str | None:
    """Server-side duplicate check: the event_date of a 'completed' event on
    this RECURRING task within the last `window_s` seconds, else None.

    Bug 2026-11-25: weekly "1 s897" was closed twice 14s apart (06:57:10,
    06:57:24) by a Python-urllib client; the second close ate the 12/2
    occurrence and the card never showed that week. Every local guard here
    (completed-today, cached due) is per-host and per-cache, so the check has
    to ask Todoist. The activity log, not the live due date: a due date that
    moved forward can also be a legit reschedule in the app with dtd's cache
    a few minutes stale, and skipping that close would be silent. A
    reschedule logs 'updated', never 'completed'. Fails open (None)."""
    try:
        _s, body = _todoist_request(
            f"{TODOIST_BASE}/activities?object_type=item&object_id={task_id}"
            f"&event_type=completed&limit=1", "GET", timeout=5.0)
        events = (json.loads(body) or {}).get("results") or []
    except Exception:
        return None
    if not events:
        return None
    ev = events[0]
    if not (ev.get("extra_data") or {}).get("is_recurring"):
        return None
    try:
        when = datetime.fromisoformat(ev["event_date"].replace("Z", "+00:00"))
    except Exception:
        return None
    now = now or datetime.now(timezone.utc)
    return ev["event_date"] if 0 <= (now - when).total_seconds() <= window_s else None


def close_todoist_task(task_id: str, _retry: bool = True,
                       expected_due: str | None = None) -> tuple[str, bool, str | None]:
    """POST /tasks/{id}/close, then verify. Returns (id, ok, error).

    The close is NOT idempotent for a recurring task: every POST advances the
    recurrence one occurrence. A client-side timeout on a POST the server had
    processed, followed by the blind retry this used to do, closed 0g twice
    21s apart (2026-10-15 07:33:38 and 07:33:59), so its due jumped two days
    and the card was missing from dtd all of 2026-10-16. Before retrying, read
    the task back (_close_landed) and skip the retry when the first close
    evidently went through. `expected_due` is the due date the caller saw
    before closing (the cache's), which is what makes that check exact for a
    recurring task.

    Before the first POST, _recent_recurring_close asks Todoist whether this
    recurring task was completed in the last DUP_CLOSE_WINDOW_S seconds by
    anyone (another did-fast run, another host, the app); if so the POST is
    skipped and the close reported ok, so dtd does not retry it."""
    url = f"{TODOIST_BASE}/tasks/{task_id}/close"
    if _retry:
        prior = _recent_recurring_close(task_id)
        if prior:
            print(f"did-fast: skipped duplicate close of {task_id}: recurring task "
                  f"already completed at {prior} (within {DUP_CLOSE_WINDOW_S}s)",
                  file=sys.stderr)
            return task_id, True, None
    try:
        _todoist_request(url, method="POST")
    except Exception as e:
        msg, transient = _classify_error(e)
        if transient and _retry:
            if _close_landed(task_id, expected_due):
                return task_id, True, None   # the timed-out POST went through
            import time
            time.sleep(0.5)
            return close_todoist_task(task_id, _retry=False, expected_due=expected_due)
        return task_id, False, msg

    ok, verr = _verify_closed(task_id)
    if ok:
        _strip_once_bonus(task_id)
    return task_id, ok, verr


# "{30}!" / "[30]!" (JM 2026-12-04: "giving {30} to each of the tasks, this
# time but not on the repeat"): a value that belongs to one occurrence of a
# recurring task. It is credited like any {N} / [N]; once the close has moved
# the task to its next occurrence, the marked value is taken off the name.
ONCE_VALUE_RE = re.compile(r"\s*(?:\{\d+\}|\[\d+\])!")


def strip_once_values(content: str) -> str:
    return " ".join(ONCE_VALUE_RE.sub("", content or "").split())


def _strip_once_bonus(task_id: str) -> None:
    """Best effort, after a close that landed: never fails the close."""
    try:
        _status, body = _todoist_request(f"{TODOIST_BASE}/tasks/{task_id}", "GET")
        data = json.loads(body)
        content = data.get("content") or ""
        if data.get("checked") or not ONCE_VALUE_RE.search(content):
            return
        req = urllib.request.Request(
            f"{TODOIST_BASE}/tasks/{task_id}", method="POST",
            data=json.dumps({"content": strip_once_values(content)}).encode(),
            headers={"Authorization": f"Bearer {TODOIST_TOKEN}",
                     "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as e:  # noqa: BLE001
        print(f"did-fast: could not strip once-only value from {task_id}: {e}",
              file=sys.stderr)


def close_todoist_tasks(task_ids: list[str],
                        due_by_id: dict[str, str | None] | None = None) -> dict[str, tuple[bool, str | None]]:
    """`due_by_id`: each task's due date as the caller last saw it, so a retry
    after a timeout can tell a recurring close that already landed."""
    if not task_ids:
        return {}
    results = {}
    due_by_id = due_by_id or {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(close_todoist_task, tid, True, due_by_id.get(tid)): tid
                   for tid in task_ids}
        for future in as_completed(futures):
            tid, ok, err = future.result()
            results[tid] = (ok, err)
    return results


# ---------------------------------------------------------------------------
# d359 outreach tasks: completing one via /did means contact happened.
# ---------------------------------------------------------------------------

S897_UPDATE = Path.home() / "i446-monorepo/tools/d359/s897_update.py"
D359_AUTO_MARK = "😈"


def d359_outreach_slug(task: dict) -> str | None:
    """The d359/<slug> label on `task`, but ONLY if it's a daemon-created
    outreach reminder (content starts with the same 😈 marker stale-contacts
    uses) — a hand-written task that happens to carry the label is never
    diverted. None when it isn't one of these."""
    content = task.get("content") or ""
    if not content.startswith(D359_AUTO_MARK):
        return None
    for lbl in task.get("labels") or []:
        if lbl.startswith("d359/"):
            return lbl[len("d359/"):]
    return None


def run_d359_met(item_name: str, slug: str) -> dict:
    """Route a completed outreach task through the same 'met' flow /s897
    uses: last_contact -> today, robot task DELETED (not completed — no
    points claimed for a task a daemon invented, matching /s897's own
    policy). slug -> name reconstruction is safe because both s897_update's
    _slug() and _bare() collapse hyphens/spaces/underscores to the same
    space-joined lowercase key before matching."""
    name_guess = slug.replace("-", " ")
    try:
        proc = subprocess.run(
            ["python3", str(S897_UPDATE), f"{name_guess} met"],
            capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        ok = proc.returncode == 0
        out = (proc.stdout or proc.stderr or "").strip()
    except Exception as e:  # noqa: BLE001
        ok, out = False, str(e)
    return {"name": item_name, "step": "d359_met",
            "d359": {"slug": slug, "ok": ok, "output": out}}


def _is_daily_recurrence(due_string: str) -> bool:
    """True for DAILY recurrences only, where the next occurrence == tomorrow.
    Weekly/monthly recurrences have their own next-occurrence math (next matching
    weekday / next month), so fast-forwarding them to 'tomorrow' would break the
    cadence — a plain /close (advances one interval) is the right catch-up there
    for a single miss."""
    s = (due_string or "").lower()
    return ("every day" in s or "daily" in s
            or bool(re.search(r"\bevery (morning|afternoon|evening|night)\b", s)))


def catch_up_recurring(task_id: str, due_string: str, target_iso: str,
                        content: str = "", labels: list | None = None,
                        stale_due: str = "") -> tuple[bool, str | None]:
    """Reschedule an OVERDUE recurring task forward to `target_iso`, preserving
    its recurrence, instead of a plain /close.

    /close advances a recurrence by ONE interval from the task's (stale) due
    date, so a daily habit that fell behind can never catch up — it stays
    overdue and lingers in the Todoist mobile Today view forever (2026-07-13:
    '2nd hci' stuck at 2026-06-29). Passing due_date + the bare recurrence
    due_string re-anchors the date to the next occurrence without dropping the
    repeat (same shape defer-fast uses for recurring parents).

    Completing an OVERDUE daily habit through /did means the stale occurrence
    really did happen — the previous version of this function silently
    discarded it with zero record (2026-08-11 bug: the due date just jumped
    forward with nothing to show for the skipped day, e.g. xk20 8/12→8/16 in
    one call). It now leaves a dated, already-closed CHILD copy of the stale
    occurrence behind first — the same one-off-copy shape an explicit /defer
    creates (defer-fast.py's handle_recurring/_dated_copy_content, reused
    directly), just closed immediately instead of left open, since the habit
    really was done. Only that CHILD is ever closed here: the parent is only
    ever rescheduled via the due_date POST below, never completed, so even if
    a stray child from an earlier explicit defer already exists for this
    habit, this call can't touch it or the parent — it only closes the copy
    it itself just created."""
    child_ok, child_err = True, None
    if content and stale_due:
        try:
            occurrence = date.fromisoformat(stale_due[:10])
            copy_content = _df._dated_copy_content(content, occurrence)
            # Full GET for project_id/priority — the trimmed task dicts used
            # elsewhere in this file don't carry them, but the child should
            # land in the same project as the parent, same as /defer would.
            project_id, priority = None, None
            try:
                status, raw = _todoist_request(f"{TODOIST_BASE}/tasks/{task_id}")
                if status == 200:
                    src = json.loads(raw)
                    project_id = src.get("project_id")
                    priority = src.get("priority")
            except Exception:
                pass
            copy = _df.create_task(copy_content, labels or [], project_id,
                                    stale_due, priority)
            close_todoist_task(copy["id"])
        except Exception as e:  # noqa: BLE001
            child_ok, child_err = False, str(e)

    body = {"due_date": target_iso}
    if due_string:
        body["due_string"] = due_string
    try:
        req = urllib.request.Request(
            f"{TODOIST_BASE}/tasks/{task_id}",
            data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": f"Bearer {TODOIST_TOKEN}",
                     "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=15)
    except Exception as e:  # noqa: BLE001
        return False, str(e)
    return child_ok, child_err


def _on_ix() -> bool:
    """True when this process runs on Ix (the Mac Mini) — the single writer for
    build-order stamps. Ix's hostname was renamed from Jonathans-Mac-mini.local
    to ix.local at some point before 2026-09-27; until this was widened, every
    on-Ix ritual took the ssh-to-self `_stamp_on_ix` path (worked, but slower,
    and its failure fallback is an UNLOCKED write)."""
    import socket
    host = socket.gethostname().lower()
    return host in ("ix", "ix.local") or host.startswith("ix.") or "mac-mini" in host


def _stamp_current_block(emoji: str) -> None:
    """Stamp `emoji` on the CURRENT 地支 block header from a 0n habit mark
    (☀️ from ص, 📧 from the inbox habits). Single-writer + lock-protected,
    same as run_ritual's stamp (2026-08-02): this used to read-modify-write
    build-order.md unconditionally on WHATEVER machine did-fast.py runs on,
    with no lock at all -- the exact same lost-update exposure run_ritual had
    before its own fix. Never raises: a habit mark must not fail on a stamp."""
    try:
        import sys as _s3
        _s3.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
        import neon_blocks as _nb3
        _bname = _nb3.current_block(_daytime.local_now().hour)
        if _on_ix():
            _bo = Path.home() / "vault/g245/5e-1/build-order.md"
            if _bo.exists():
                with _nb3.build_order_lock():
                    _t = _bo.read_text(encoding="utf-8")
                    _nt, _ch = _nb3.stamp_emoji(_t, _bname, emoji)
                    if _ch:
                        _bo.write_text(_nt, encoding="utf-8")
        else:
            _stamp_on_ix(_bname, emoji)
    except Exception:
        pass  # non-critical


def _stamp_on_ix(block: str, emoji: str) -> Optional[tuple[bool, str]]:
    """Apply a block-header stamp on IX's build-order copy (single writer).
    Returns (changed, resulting_text): changed=True means freshly stamped,
    False means already present; resulting_text is Ix's own canonical
    post-stamp file content. None = ssh failed (caller falls back to the
    local write).

    Multiple rituals are routinely completed within seconds of each other
    (dtd batch-completions), each spawning its OWN ssh call here. Without a
    lock, concurrent read-modify-write cycles race: each reads the same
    pre-stamp text, and whichever call's write lands last silently discards
    every other call's stamp (2026-07-29: 4 of 申's 5 rituals were completed
    within a 4-second window and only one -- the one call that happened to
    run in isolation -- survived). flock serializes the read-modify-write so
    concurrent stamps queue and accumulate instead of clobbering each other.

    Returning the text (not just the bool) matters just as much as the lock:
    run_ritual's step 4 recomputes the day's P total from a text snapshot,
    and it used to reuse the STALE pre-ssh local copy read on the caller's
    own machine even after this call succeeded remotely. Two rituals 8s
    apart on 2026-08-16 (巳's 🎯 then ✅) exposed it live: the second call's
    local copy hadn't synced the first call's just-landed stamp yet, so its
    recompute silently dropped one ritual's points from the day's P write —
    invisible because ☀️/📧/⏱️/🎯/✅ are 1/3/3/3/3, so a 4-emoji undercount
    can coincidentally equal the true prior total and slide past the
    `computed_total >= live_total` guard. Handing back Ix's own fresh read
    (same ssh round trip, no extra cost) closes the gap."""
    py = (
        "import sys, fcntl; sys.path.insert(0, '/Users/mckay/i446-monorepo/lib')\n"
        "import neon_blocks as nb\n"
        "from pathlib import Path\n"
        "bo = Path.home() / 'vault/g245/5e-1/build-order.md'\n"
        "lock_path = bo.with_suffix('.lock')\n"
        "with open(lock_path, 'a') as lf:\n"
        "    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)\n"
        "    try:\n"
        "        t = bo.read_text(encoding='utf-8')\n"
        f"        nt, ch = nb.stamp_emoji(t, {block!r}, {emoji!r})\n"
        "        if ch: bo.write_text(nt, encoding='utf-8')\n"
        "        else: nt = t\n"
        "    finally:\n"
        "        fcntl.flock(lf.fileno(), fcntl.LOCK_UN)\n"
        "print('CH' if ch else 'NC')\n"
        "print(nt)\n"
    )
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
             "ix", "python3", "-"],
            input=py, capture_output=True, text=True, timeout=15)
    except Exception:
        return None
    out = r.stdout or ""
    token, _, text = out.partition("\n")
    token = token.strip()
    if r.returncode != 0 or token not in ("CH", "NC"):
        return None
    return token == "CH", text


def _flip_checkboxes_on_ix(bare_matches: list[str]) -> Optional[bool]:
    """Same single-writer + lock pattern as _stamp_on_ix, for flipping -1₲
    goal checkboxes (did-fast step 5e) instead of stamping a ritual emoji.
    Returns True = at least one line flipped, False = no match found, None
    = ssh failed (caller falls back to the local write)."""
    py = (
        "import sys; sys.path.insert(0, '/Users/mckay/i446-monorepo/lib')\n"
        "import neon_blocks as nb\n"
        "from pathlib import Path\n"
        "bo = Path.home() / 'vault/g245/5e-1/build-order.md'\n"
        f"bares = {bare_matches!r}\n"
        "with nb.build_order_lock(bo):\n"
        "    t = bo.read_text(encoding='utf-8')\n"
        "    nt, ch = nb.flip_goal_checkboxes(t, bares)\n"
        "    if ch: bo.write_text(nt, encoding='utf-8')\n"
        "print('CH' if ch else 'NC')\n"
    )
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
             "ix", "python3", "-"],
            input=py, capture_output=True, text=True, timeout=15)
    except Exception:
        return None
    outp = (r.stdout or "").strip().splitlines()
    tokenized = outp[-1] if outp else ""
    if r.returncode != 0 or tokenized not in ("CH", "NC"):
        return None
    return tokenized == "CH"


def _log_ritual(out: dict) -> None:
    """Append the full run_ritual() result to a durable per-day log (2026-08-04).
    This is a recurring, hard-to-reproduce bug class (undocumented losses on
    2026-07-29, 2026-08-02, 2026-08-04 so far, each a different survivor set
    among near-simultaneous completions) and `out` — which already carries
    `stamp_fallback_local`, `stamped`, `p_credit`/`p_credit_error`, etc. —
    was never persisted anywhere, so every prior investigation had to
    reconstruct what happened after the fact from the Todoist API and the
    Neon ledger instead of just reading it. Best-effort: a logging failure
    must never fail the ritual itself."""
    try:
        log_dir = Path.home() / ".cache" / "jm"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"ritual-completions-{_daytime.local_now():%Y-%m-%d}.jsonl"
        entry = dict(out)
        entry["ts"] = _daytime.local_now().isoformat(timespec="seconds")
        with open(log_path, "a") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 — logging must never block a ritual
        pass


def run_ritual(tag: str) -> dict:
    """Complete one block ritual (-1neon card): close its open Todoist task,
    stamp the ritual emoji on the CURRENT 地支 block in build-order.md, and
    credit 0分!P immediately.

    All 5 rituals now earn their points on manual completion, including ⏱️/✅
    (auto rituals) — see the note in the body for the OR semantics with the
    daemon's automatic Toggl/Todoist validation.
    """
    import sys as _s
    _s.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
    import neon_blocks as nb

    cfg = nb.load_config()
    rituals = nb.ritual_by_tag()
    if tag not in rituals:
        return {"error": f"unknown ritual tag {tag!r}", "known": list(rituals)}
    r = rituals[tag]
    emoji = r["emoji"]
    label = cfg["label"]
    marker = cfg.get("auto_marker", "")
    out: dict = {"ritual": tag, "emoji": emoji, "points": r["points"]}

    # 1. Close the matching open -1neon Todoist task (content minus 😈 == tag).
    from urllib.parse import quote
    closed_id = None
    try:
        url = f"{TODOIST_BASE}/tasks?label={quote(label)}&limit=200"
        req = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {TODOIST_TOKEN}"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
        tasks = data.get("results", data) if isinstance(data, dict) else data
        match = None
        for t in tasks:
            bare = (t.get("content") or "").replace(marker, "").strip()
            if bare == tag or tag in bare.split():
                match = t
                break
        if match:
            tid = match["id"]
            _id, ok, err = close_todoist_task(tid)
            out["todoist"] = {"id": tid, "content": match.get("content", ""),
                              "closed": ok}
            if ok:
                closed_id = tid
            if err:
                out["todoist"]["error"] = err
        else:
            out["todoist"] = {"closed": False, "note": "no open -1neon task matched"}
    except Exception as e:  # noqa: BLE001
        out["todoist"] = {"closed": False, "error": str(e)}

    # Auto rituals (-1t/-1l): OR semantics (2026-07-13 redesign) — completing
    # the card is now an independent, equally-valid path to earning the marker,
    # alongside the daemon's automatic Toggl/Todoist validation at block close.
    is_auto = r.get("mode") == "auto"

    # 2. Stamp the emoji on the CURRENT block header (local build-order.md).
    #    ALL 5 rituals target the current block, matching the daemon's own
    #    convention: evaluate_and_mark_block's ⏱️/✅ CHECK looks at the
    #    PREVIOUS block's window (hour-4..hour-2 — you can't know a block's
    #    Toggl/task coverage is complete until it's over), but the resulting
    #    STAMP always lands on `block_name`, the block currently being scored
    #    — never on the block that was checked. (2026-07-13: an earlier cut
    #    of this fix stamped the previous block instead, which put the
    #    manual credit on the wrong header vs. what the user — and the
    #    daemon — actually see as "this block's" ⏱️/✅.)
    bo = Path.home() / "vault/g245/5e-1/build-order.md"
    # Heal Syncthing-conflict stamp losses BEFORE stamping: Ix's daemon
    # rewrites this file on its own schedule and the losing side of a race
    # lands in a local .sync-conflict copy — without this, a fresh stamp
    # writes onto a file that just lost earlier stamps (2026-07-29: 辰
    # earned 7/13 because 🎯/✅ lived only in a conflict copy).
    try:
        import build_order_heal
        healed = build_order_heal.heal(bo)
        if any(m["added"] for m in healed.get("merged", [])):
            out["healed_stamps"] = healed["merged"]
    except Exception as e:  # noqa: BLE001 — healing must never block a ritual
        out["heal_error"] = str(e)
    block = nb.current_block(_daytime.local_now().hour)
    out["block"] = block
    if not bo.exists():
        out["error"] = "build-order.md not found"
        return out
    # SINGLE-WRITER stamps (2026-07-27): completions run on both Straylight
    # (dtd/skills) and Ix (mobile dtd/daemon), and each used to stamp its OWN
    # build-order copy — Syncthing last-writer-wins then dropped whichever
    # side synced second (bug: all 5 午 rituals completed across the two
    # machines, header merged to ☀️📧✅, P showed 7/13). All stamps now land
    # on Ix's copy (where the daemon reconciles); Syncthing brings them back.
    # Ix unreachable → old local write as a loud, noted fallback.
    text = bo.read_text(encoding="utf-8")
    new_text, changed = nb.stamp_emoji(text, block, emoji)
    if _on_ix():
        # Same flock _stamp_on_ix uses for the remote (Straylight->Ix) path
        # below — this local branch (hit by ix-local callers like mobile
        # dtd) read-modify-wrote build-order.md with NO lock at all, so two
        # rituals completed within a couple seconds of each other here could
        # still race exactly like _stamp_on_ix's docstring describes: both
        # read the same pre-stamp text, and whichever write landed last
        # silently discarded the other's stamp (2026-08-02: 戌 lost ⏱️/✅
        # this way — three rituals completed within 2s, only 📧 survived).
        # Re-read+recompute fresh under the lock rather than trusting the
        # pre-lock `text`/`new_text` above, which could itself be stale by
        # the time the lock is acquired.
        import fcntl
        lock_path = bo.with_suffix(".lock")
        with open(lock_path, "a") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                text = bo.read_text(encoding="utf-8")
                new_text, changed = nb.stamp_emoji(text, block, emoji)
                if changed:
                    bo.write_text(new_text, encoding="utf-8")
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    else:
        remote = _stamp_on_ix(block, emoji)
        if remote is None:
            # Fallback path (2026-08-04 fix): ix was unreachable or slow
            # enough that _stamp_on_ix's ssh call (timeout=15) never
            # returned CH/NC -- either the known Tailscale MagicSock wedge
            # (see reference_tailscale_magicsock_ix memory; auto-fixed by a
            # watchdog within 5min, but not fast enough to help a ritual
            # completed mid-wedge) or plain ssh contention from several
            # rituals completing within seconds of each other. This branch
            # used to write `new_text` computed from `text` read BEFORE the
            # (up to 15s) ssh attempt, completely unlocked -- two rituals
            # racing into this same fallback together, or one racing a
            # since-synced ix update, silently discarded each other's stamp
            # with nothing to serialize them, and the stale pre-attempt
            # `text` could itself already be missing stamps ix had applied
            # moments earlier. Confirmed live 2026-08-04: block 未's ✅/📧
            # rituals were both closed in Todoist ~1-4s apart, and neither's
            # stamp nor P-credit ever landed (findable in the neon ledger:
            # no "ritual 未 -1n" entry for either). Lock (the SAME local
            # .lock file the on-ix branch above already uses -- this only
            # serializes against OTHER Straylight-local fallbacks racing
            # each other, not against ix itself; flock has no cross-machine
            # reach, see neon_blocks.build_order_lock's docstring) and
            # re-read fresh under it, instead of trusting a stale
            # pre-ssh-attempt snapshot.
            out["stamp_fallback_local"] = True
            import fcntl
            lock_path = bo.with_suffix(".lock")
            with open(lock_path, "a") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                try:
                    text = bo.read_text(encoding="utf-8")
                    new_text, changed = nb.stamp_emoji(text, block, emoji)
                    if changed:
                        bo.write_text(new_text, encoding="utf-8")
                finally:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        else:
            # Ix's copy is the truth: credit points only if IX stamped fresh
            # (a local-stale "would change" must not double-credit a ritual
            # another machine already stamped and credited). Also adopt Ix's
            # own post-stamp text for step 4's score recompute below — NOT
            # the pre-ssh `new_text` from line ~2454, which can be Syncthing-
            # stale and silently undercount a ritual another call just
            # stamped on Ix moments earlier (see _stamp_on_ix's docstring).
            changed, new_text = remote
    out["stamped"] = changed
    out["auto"] = is_auto

    # 3. Record the completion in completed-today so dtd hides the card at once.
    #    dtd hides a cached task when its id is in completed-today's id map; the
    #    ritual card lives in dtd's 'today' cache bucket, so without this record
    #    a ritual completed in /inbound lingers in dtd until a full cache refresh
    #    (regression 2026-06-29). Keyed by id → collision-proof.
    if closed_id:
        try:
            name = (out.get("todoist", {}).get("content") or f"{marker} {tag}").strip()
            mc.append_names([name], ids={name: closed_id})
            out["completed_today"] = True
        except Exception as e:  # noqa: BLE001 — never fail the ritual on a log write
            out["completed_today_error"] = str(e)

    # 4. Credit 0分!P IMMEDIATELY: one term per block, always (2026-07-13).
    #
    #    Prefer a full recompute from `new_text` (score_day: one term per
    #    currently-stamped block, in chronological order) — this is what
    #    keeps P readable, since positional append/merge can't tell "the
    #    previous block" apart from "the current block's own later term"
    #    (⏱️/✅ target the former, manual rituals credit the latter, and
    #    once both exist in the same formula neither position is reliably
    #    "the last term" for a given block). This is a best-effort immediate
    #    credit only — the daemon's own boundary reconcile is still the
    #    periodic validating checksum, independent of what did-fast does here.
    #
    #    Guard against the 2026-07-11 clobber: that bug was a recompute off a
    #    build-order.md copy that can lag Ix's over Syncthing, so it could
    #    UNDERCOUNT and SET P below what the daemon (self-contained on Ix) had
    #    already correctly written moments earlier. The guard is simple and
    #    sufficient — read the CURRENT live P total first; only SET the
    #    recomputed formula if its total is >= the live total. Our own
    #    just-written stamp on `new_text` means the common case recomputes
    #    to something >= live (an improvement: more merged, same or higher
    #    total). In the rare race (a daemon marker landed on Ix moments ago
    #    and hasn't synced to us yet), the recompute would be LOWER than
    #    live — the guard skips the SET and falls back to a plain `+N`
    #    append instead, so P can still grow but never drops.
    pts = int(r.get("points") or 0)
    if pts and changed:
        out.update(_credit_ritual_p(new_text, pts, block, nb))
    _log_ritual(out)
    return out


def _credit_ritual_p(new_text: str, pts: int, block: str, nb) -> dict:
    """Step 4 of run_ritual: SET 0分!P (today's row) to the guarded
    recompute, or a safe `+pts` append. Returns {"p_credit": ...} or
    {"p_credit_error": ...}; never raises.

    The write is addressed by row (the row the read just resolved) AND
    carries the date. The excel-http daemon chains a cell under its date key
    when the request has one, else under r<row>; the block-turnover -1n
    reconcile writes P date-addressed, so a row-only ritual write was
    chain-checked against the previous RITUAL entry (r-key) and flagged
    "broken" on the first ritual of nearly every block, even though the
    before-formula matched the reconcile's after exactly (2026-10-24..30:
    e.g. 申 =13+13+13+7+13+1, chain_expected the prior ritual's =…+7+10).
    With the date on the request both writers share one chain key."""
    now = _daytime.local_now()
    p_date = f"{now.month}/{now.day}"
    _, computed_total, computed_formula = nb.score_day(new_text)
    # Read + write via the excel-http daemon (audit ledger + chain check)
    # — never raw AppleScript against 0分 (2026-07-28 migration).
    try:
        read_res = neon_excel.read("0分", "P", date=p_date)
        if not read_res.get("ok") or not read_res.get("row"):
            raise RuntimeError(
                str(read_res.get("error") or "ERR: no 0分 row")[:120])
        p_row = int(read_res["row"])
        f = str(read_res.get("formula") or "")
        v = read_res.get("value")
        live_total = float(v or 0)

        if computed_total >= live_total:
            new_formula = computed_formula
            regrouped = True
        else:
            # Fall back to a safe append — never decreases P.
            # No literal leading "0" term (see neon_blocks.score_day) —
            # each block gets exactly one term, so term-count == block-count.
            if f in ("", "0", "=0"):
                terms = []
            elif f.startswith("="):
                inner = f[1:]
                terms = inner.split("+") if inner else []
                if terms == ["0"]:
                    terms = []
            else:
                terms = [f]
            terms.append(str(pts))
            new_formula = "=" + "+".join(terms)
            regrouped = False

        # SET the composed formula (recompute or safe append) on col P.
        write_res = neon_excel.write("0分", "P", row=p_row, date=p_date,
                                     value=new_formula,
                                     src=f"ritual {block} -1n")
        if neon_excel.is_queued(write_res):
            # Accepted, not in Excel yet: the credit will land (and the block
            # fire re-SETs P from the markers anyway). Not a failed credit.
            return {"p_credit": {"points": pts, "ok": True, "queued": write_res.get("rid") or True,
                                 "regrouped": regrouped, "excel": "P queued"}}
        _warn_chain_broken(write_res)
        return {"p_credit": {"points": pts, "ok": bool(write_res.get("ok")),
                             "regrouped": regrouped,
                             "excel": (f"P={write_res.get('value')}"
                                       if write_res.get("ok")
                                       else str(write_res.get("error") or ""))[:60]}}
    except Exception as e:  # noqa: BLE001 — never fail the ritual on a P write
        return {"p_credit_error": str(e)}


# ---------------------------------------------------------------------------
# Dated 0l catch-up cards ("0l 11.16"), JM 2026-11-19
# Dated inbox-backlog cards ("ibx m5x2 11.16"), JM 2026-11-24: one card per
# day of unanswered m5x2 mail; completing it marks THAT day's ibx m5x2 cell
# and credits its weight today. Make these cards WITHOUT the 0neon label: a
# 0neon copy can be closed unmarked by a plain "ibx m5x2" completion (fuzzy
# match) or by ibx0's auto-close.
# ---------------------------------------------------------------------------

ON_BACKFILL = Path(__file__).with_name("0n-backfill.py")
# 0n-backfill budgets 60s read + 90s recalc + 15s save + 120s dashboard
# refresh; the 120s default watchdog would kill it between the mark and the
# move, leaving the past day marked with its points still on that day.
DATED_0L_BUDGET_SECS = 330
# Fixed 0n habits (cell = 1, points = row-2 weight) whose dated copies backfill.
DATED_HABITS = ("0l", "ibx m5x2")
_DATED_0L_RE = re.compile(
    r"^\s*(?:😈\s*)?(" + "|".join(re.escape(h).replace(r"\ ", r"\s+") for h in DATED_HABITS)
    + r")\s+(\d{1,2})\.(\d{1,2})(?=\s|$)", re.I)


def dated_habit_day(name: str, today: Optional[date] = None) -> Optional[tuple]:
    """(habit, day) a dated card stands for: "0l 11.16 (8) [20]" → ("0l", the
    most recent Nov 16 in the last 90 days) (so a January card can name
    December); "ibx m5x2 11.16 (10) [15]" → ("ibx m5x2", that day). None for
    the live card ("0l"), a habit not in DATED_HABITS, an impossible date,
    today (the recurring card's job) or a date not in that window."""
    m = _DATED_0L_RE.match(name or "")
    if not m:
        return None
    habit = " ".join(m.group(1).lower().split())
    today = today or _daytime.today()
    for year in (today.year, today.year - 1):
        try:
            d = date(year, int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
        if 0 < (today - d).days <= 90:   # a stale card must not mark last year's row
            return habit, d
    return None


_DATED_1N_RE = re.compile(
    r"^\s*(?:😈\s*)?(.+?)\s+(\d{1,2})\.(\d{1,2})\s*(?=[\(\[\{]|$)")


def card_occurrence(task: Optional[dict], today: Optional[date] = None) -> Optional[date]:
    """The day a routed card stood for: its due date, when that is today or
    earlier (None for an early close or a card with no date). The dict is the
    one captured at route time, so the close has not advanced it yet."""
    due = (task or {}).get("due")
    if isinstance(due, dict):
        due = due.get("date")
    try:
        d = date.fromisoformat(str(due or "")[:10])
    except ValueError:
        return None
    return d if d <= (today or _daytime.today()) else None


def dated_1n_copy(task: Optional[dict], h1n_norm: dict,
                  today: Optional[date] = None) -> Optional[tuple]:
    """(header, 1n+ column, occurrence) when `task` is the one-off copy a
    delay makes of a weekly card ("nails 12.12 (3) [3]", defer-fast's
    _dated_copy_content): a 1neon task, not recurring, whose name is a 1n+
    header plus an M.D stamp from the last 90 days. None for anything else,
    and for per-minute, cumulative and threshold cards, whose cell is not a
    done mark."""
    if not task or task.get("recurring") or "1neon" not in (task.get("labels") or []):
        return None
    m = _DATED_1N_RE.match(task.get("content") or "")
    if not m:
        return None
    base = " ".join(m.group(1).lower().split())
    header = header_normalize(ONENEON_ALIASES.get(base, base))
    col = h1n_norm.get(header)
    if (not col or header in VARIABLE_1N or header in CUMULATIVE_1N
            or header in THRESHOLD_1N):
        return None
    today = today or _daytime.today()
    for year in (today.year, today.year - 1):
        try:
            d = date(year, int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
        if 0 <= (today - d).days <= 90:
            return header, col, d
    return None


def dated_0l_day(name: str, today: Optional[date] = None) -> Optional[date]:
    """The day of a dated 0l card only (None for every other habit)."""
    hd = dated_habit_day(name, today)
    return hd[1] if hd and hd[0] == "0l" else None


def _dated_0l_task(day: date, tq: dict, task_id: Optional[str],
                   habit: str = "0l") -> Optional[dict]:
    """The open Todoist card for this exact habit and day. Never a fuzzy match:
    match_todoist_task scores "0l 11.16" against a sibling "0l 11.18" at 2/3
    and would close the wrong day's card. By id when dtd gave one (and its
    content names the same day), else an exact name in the cache."""
    if task_id:
        t = _fetch_task_by_id(task_id)
        if t and dated_habit_day(t.get("content", "")) == (habit, day):
            return t
    for bucket in (tq or {}).values():
        if not isinstance(bucket, list):
            continue
        for t in bucket:
            if isinstance(t, dict) and dated_habit_day(t.get("content", "")) == (habit, day):
                if not task_id or str(t.get("id")) != str(task_id):
                    return t
    return None


def run_dated_0l(name: str, day: date, tq: dict, task_id: Optional[str] = None,
                 habit: str = "0l") -> dict:
    """Complete a dated habit card: mark the habit on ITS day's 0n row and credit the
    points today (0n-backfill, the /0n primitive), then close that card.
    Replaces the generic "[N] to 0分 today" credit a dated copy used to get,
    which never marked the past row. The card closes only when the mark
    landed (or was already there); a failed or half-done backfill leaves it
    open with the error. Never raises."""
    out: dict = {"name": name, "step": "0n_backfill", "date": day.isoformat(),
                 "0n_write": {"ok": False}, "todoist": {"closed": False}}
    try:
        signal.alarm(DATED_0L_BUDGET_SECS + 60)   # replaces the 120s watchdog
    except (ValueError, OSError, AttributeError):
        pass
    try:
        proc = subprocess.run(
            [sys.executable, str(ON_BACKFILL), habit, day.isoformat()],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=DATED_0L_BUDGET_SECS)
    except Exception as e:  # noqa: BLE001 — timeout or spawn failure
        out["0n_write"]["error"] = out["error"] = f"0n-backfill did not finish: {e}"[:200]
        return out
    try:
        bf = json.loads(proc.stdout or "")
    except ValueError:
        bf = {}
    out["backfill"] = bf
    if proc.returncode != 0:
        # rc 1: nothing landed (or was reverted). rc 2: the mark landed and the
        # move of its points to today failed; its `recovery` says how to finish.
        why = (bf.get("recovery") or bf.get("error") or proc.stderr or proc.stdout
               or f"exit {proc.returncode}")
        out["0n_write"]["error"] = out["error"] = (
            f"0n-backfill {habit} {day.month}/{day.day} failed (rc {proc.returncode}): "
            + str(why).strip()[:300])
        return out
    out["0n_write"] = {"ok": True, "already": bool(bf.get("already_credited"))}
    out["points"] = bf.get("points_awarded", sum(
        (m.get("pts") or 0) for m in (bf.get("moves") or []) if isinstance(m, dict)))
    task = _dated_0l_task(day, tq, task_id, habit)
    if task:
        tid = str(task["id"])
        _tid, ok, err = close_todoist_task(tid, expected_due=task.get("due") or None)
        # No top-level todoist.id on purpose (same reason as ritual entries):
        # undo-fast would reopen the card without unmarking the 0n row.
        out["todoist"] = {"closed": bool(ok), "content": task.get("content", name)}
        if err:
            out["todoist"]["error"] = err
        if ok:
            try:
                mc.append_names([task.get("content", name)],
                                ids={task.get("content", name): tid})
            except Exception as e:  # noqa: BLE001 — never fail on a log write
                out["completed_today_error"] = str(e)
    else:
        out["todoist"]["note"] = "no open card for this day"
    return out



# ---------------------------------------------------------------------------
# Main orchestrator
# ---------------------------------------------------------------------------

def _install_watchdog():
    """Hard wall-clock ceiling on EVERY did-fast invocation. did-fast runs
    inside dtd's single-threaded completion worker: if any call here blocks
    without bound (a DNS/getaddrinfo stall that urllib's socket timeout does
    NOT cover, an ssh that hangs past ConnectTimeout, a flock held by another
    stalled process), the worker freezes and NOTHING else in the queue clears
    until the process is killed by hand -- the recurring "dtd hangs / stopped
    clearing tasks / invariant fired" incident. A SIGALRM watchdog converts any
    such hang into a fast, clean non-zero exit; the worker then logs "✗ ..." and
    moves on to the next item instead of wedging. Tune/disable with
    DIDFAST_WATCHDOG_SECS (0 disables). 120s (was 60, 2026-11-05): Excel at 8s
    a write can need more than 60, and a kill after the 分 land leaves the
    entry and its record undone."""
    try:
        secs = int(os.environ.get("DIDFAST_WATCHDOG_SECS", "120"))
    except ValueError:
        secs = 120
    if secs <= 0:
        return

    def _bail(signum, frame):
        sys.stderr.write(
            f"FATAL: did-fast watchdog fired after {secs}s -- aborting so the "
            f"dtd worker keeps draining its queue instead of hanging\n")
        sys.stderr.flush()
        os._exit(124)

    try:
        signal.signal(signal.SIGALRM, _bail)
        signal.alarm(secs)
    except (ValueError, OSError):
        # not on the main thread / platform without SIGALRM -- best effort
        pass


def skip_threshold_zero(r, task_id: Optional[str]) -> Optional[str]:
    """An EXPLICIT 0 minutes on a 长 threshold habit ("long o314 0", what dtd's
    minutes prompt sends when JM types 0) means "not this week": skip the
    recurring card to its next occurrence, like dtd's delay 0, and return that
    date. Bug 2026-10-12: it only logged "0m < 30m threshold, no credit" and
    left the card untouched, so "long o314" (due Thu 10/08) came back in dtd
    every day. Blank / no minutes and nonzero-below-threshold leave the card
    open (more minutes may follow). Never raises."""
    if r.item.time_value != 0 or r.item.time_range:
        return None
    try:
        task = (_df.find_task_by_id(task_id) if task_id
                else _df.find_task(r.item.name))
        if not (task.get("due") or {}).get("is_recurring"):
            return None
        res = _df.handle_recurring(task, _daytime.today().isoformat(), 0,
                                   skip_copy=True)
        return res.get("target_date")
    except (Exception, SystemExit) as e:  # noqa: BLE001
        print(f"⚠ {r.item.name}: skip to next occurrence failed: {e}",
              file=sys.stderr)
        return None


def infer_range_blocks(items: list) -> None:
    """Accrual, not cash (JM 2026-10-28): a completion with an HHMM-HHMM
    range credits the block the work happened in, not the block it was
    logged in. Sets block_override to the 地支 block the range ENDED in (JM
    2026-11-01: "if they span a block boundary, mark the points in the block
    that the task ended"; before that, the block holding most of the
    minutes), for today's and past days' items with no typed glyph (JM
    2026-11-02: a past-day log from janus credits that day's block too).
    Step 5a then credits that block's 0分 G:O cell; a range in the current
    block is a no-op there ("skip"). Long per-minute ranges are split per
    block afterwards, see split_results_by_block."""
    for it in items:
        if it.block_override or not it.time_range or _is_future_md(it.target_date):
            continue
        segs = range_block_segments(*it.time_range)
        if segs:
            it.block_override = segs[-1][0]
            it.block_inferred = True


def _is_future_md(target_date: Optional[str]) -> bool:
    """`target_date` ("M/D", None = today) is tomorrow's row (the 戌/亥
    next-day write), where block credit means nothing yet."""
    tomorrow = _daytime.today() + timedelta(days=1)
    return target_date == f"{tomorrow.month}/{tomorrow.day}"


def _is_past_md(target_date: Optional[str]) -> bool:
    """`target_date` is a day before today (any M/D that is neither today
    nor tomorrow; target_date_iso reads it as this year or last)."""
    today = _daytime.today()
    return (bool(target_date) and target_date != f"{today.month}/{today.day}"
            and not _is_future_md(target_date))


def range_block_segments(start: str, end: str) -> list[tuple[str, str, str]]:
    """Split an HHMM-HHMM range at 地支 block boundaries: [(block, HHMM,
    HHMM), ...] in order, one per block touched (an overnight range wraps
    past 24:00 and its post-midnight minutes clamp to 卯 like
    neon_blocks.current_block does). Empty on an unparseable range."""
    import neon_blocks as nb
    try:
        sm = int(start[:2]) * 60 + int(start[2:])
        em = int(end[:2]) * 60 + int(end[2:])
    except ValueError:
        return []
    if em < sm:
        em += 24 * 60  # overnight range
    segs: list[list] = []
    for m in range(sm, em):
        b = nb.current_block((m // 60) % 24)
        if not segs or segs[-1][0] != b:
            segs.append([b, m, m + 1])
        else:
            segs[-1][2] = m + 1
    return [(b, f"{(a // 60) % 24:02d}{a % 60:02d}", f"{(z // 60) % 24:02d}{z % 60:02d}")
            for b, a, z in segs]


# Points above which a per-minute completion spanning several blocks is
# split into one completion per block (lib/janus_done.SPLIT_MIN_POINTS).
try:
    from janus_done import SPLIT_MIN_POINTS  # noqa: E402
except Exception:  # noqa: BLE001 — lib not importable: keep the documented default
    SPLIT_MIN_POINTS = 100

# 0n habits whose minutes ARE their 0分 points (0n!AZ sums xk20/xk22/xk26 and
# 0分!X is ='0n'!AZ, a point per minute): block credit can be computed from
# the minutes even though the points reach 0分 through a formula.
KID_TIME_0N = {"xk20", "xk22", "xk26"}


def _per_minute_total(r) -> Optional[int]:
    """The points a result spreads over its range minutes, or None when it
    is not splittable: typed minutes, a fixed-points habit, a 长
    threshold habit (splitting could drop a segment under its minimum), a
    BASE_IN_CELL_1N habit (its base is per occurrence, not per minute) or a
    formula-routed domain whose points-per-minute is not known here (hcbi
    habits like bball). An explicit [N] on a range counts too (JM
    2026-11-02: "if more than 100分 we split the time entry ... and record
    the points per block"), pro rata by minutes, unless it is a multi-domain
    split or a {N} bonus, whose extra columns cannot be divided per segment."""
    it = r.item
    if not it.time_range or it.time_value:
        return None
    if it.points_override is not None and not it.rate_based:
        if (r.step in ("variable", "todoist") and not it.points_split
                and not it.curly_points
                and list(r.fen_extra) == list(getattr(r, "tag_bonus", []) or [])
                and not _0n_domain_header(r.fen_col) and not _hcbi_domain_col(r.fen_col)):
            return r.fen_points
        return None
    name = it.name.lower()
    if r.step == "variable":
        return r.fen_points if not _hcbi_domain_col(r.fen_col) else None
    if r.step == "todoist":
        # A card's [N] is a fixed value, unless it is a kid-time card whose
        # credit is its minutes (0n:xk20 / 0n:xk22) or a --rate total.
        if _0n_domain_header(r.fen_col):
            return time_range_minutes(*it.time_range)
        return r.fen_points if it.rate_based else None
    if r.step == "1n" and r.is_variable_1n:
        resolved = header_normalize(ONENEON_ALIASES.get(name, name))
        if resolved in THRESHOLD_1N or resolved in BASE_IN_CELL_1N:
            return None
        return r.variable_value or 0
    if r.step == "0n" and name in KID_TIME_0N:
        return int(r.write_value or 0)
    return None


def _toggl_key(r) -> tuple:
    """Step 6b's per-result key: (name, range) — same-name segments of a
    per-block split each get their own Toggl entry and report."""
    return (r.item.name, tuple(r.item.time_range) if r.item.time_range else None)


def _is_later_split_part(r) -> bool:
    """A 2nd..nth segment of a per-block split: it carries its own Toggl
    entry and block credit, but the Todoist task and the posthoc record
    belong to the first segment only."""
    return bool(r.item.split_part and r.item.split_part[0] > 0)


def _split_codes(it) -> set:
    """The @codes a multi-domain split already pays ("[30] @s897 [10] @xk87")."""
    return {str(c).lower() for _, c in (it.points_split or []) if c}


def _xk87_tag_bonus(r) -> None:
    """The 1分/min a #xk87 tag adds to a task / ad-hoc entry of another domain
    (XK87_TAG), put on the item's own fen_extra so step 5 appends it to the
    xk87 0分 column and the block total counts it. tag_habit_companions runs
    once per batch, so this is one bonus per item; split_results_by_block
    prorates it across its per-block clones (r.tag_bonus marks it as
    divisible). When the item's own points already go to X (a matched card
    labelled xk87, an @家 entry), the bonus merges into fen_points instead: a
    second (X, n) would share the 0fen:{tid}@{date}:X idempotency key and the
    daemon would drop it as a replay (rubber duck 2026-12-06)."""
    it = r.item
    minutes = (time_range_minutes(*it.time_range) if it.time_range
               else it.time_value)
    col = LABEL_TO_0FEN[XK87_TAG]
    if not minutes or minutes <= 0:
        print(f"⚠ {it.name}: #{XK87_TAG} @{it.project_override} earns a 1分/min xk87 "
              f"bonus but this item has no range or minutes — bonus NOT "
              f"credited", file=sys.stderr)
        return
    if r.fen_col == col:
        r.fen_points = (r.fen_points or 0) + int(minutes)
        return
    r.fen_extra = list(r.fen_extra) + [(col, int(minutes))]
    r.tag_bonus = [(col, int(minutes))]


def _family_hcbp_bonus(r) -> None:   # the 2026-12-06 name, kept for callers
    _xk87_tag_bonus(r)


def tag_habit_companions(routes: list, headers: dict, tq: dict, *,
                         skip_todoist: bool = False, past_ok: bool = False,
                         past_target: bool = False) -> list:
    """Extra 1n+ results for items tagged with a TAG_1N_HABITS tag.

    Each tagged item that LANDED (a refused / needs_agent / skipped parent
    earns nothing, so neither does its tag) and has minutes (its HHMM-HHMM
    range, else typed minutes) gets one companion routed exactly like a typed
    "<habit> <minutes>": minutes into the week cell, rate×minutes into the
    habit's 0分 column, the weekly card closed. Skipped when the batch
    already holds that habit: janus's log_entry appends ", <tag> <minutes>"
    itself (mobile.py habit_tags), and crediting both would double it.
    No minutes (a timer whose length arrives later from the Toggl stop) means
    no companion, with a warning: the stop is matched by the parent's name
    and never reaches a second item."""
    have = {header_normalize(ONENEON_ALIASES.get(r.item.name.lower(), r.item.name.lower()))
            for r in routes}
    out: list = []
    for r in routes:
        it = r.item
        if r.step not in ("0n", "todoist", "1n", "variable") or it.tag_companion_of:
            continue
        earners = [(tag, TAG_1N_HABITS.get(tag)) for tag in it.toggl_tags or []]
        # @project companion (PROJECT_1N_COMPANIONS): 一起饭 @家 #xk87 → family.
        _own = header_normalize(ONENEON_ALIASES.get(it.name.lower(), it.name.lower()))
        _proj_habit = PROJECT_1N_COMPANIONS.get(_own, {}).get(it.project_override or "")
        if _proj_habit and PROJECT_COMPANION_TAG in (it.toggl_tags or []):
            earners.append((f"{PROJECT_COMPANION_TAG} @{it.project_override}", _proj_habit))
        _social = [t for t in it.toggl_tags or [] if t in SOCIAL_HCBP_TAGS]
        if _social and (it.project_override or "").lower() == SOCIAL_HCBP_PROJECT:
            earners.append((f"{_social[0]} @{SOCIAL_HCBP_PROJECT}", SOCIAL_HCBP_HABIT))
        # Domain tags stack (DOMAIN_TAG_HABITS / XK87_TAG): 1分/min to the
        # tag's own domain on any entry, never to the entry's own domain.
        _proj = (it.project_override or "").lower()
        _paid = _split_codes(it)
        for _tag, _habit in DOMAIN_TAG_HABITS.items():
            if (_tag in (it.toggl_tags or []) and _proj != _tag.lower()
                    and _tag.lower() not in _paid):
                earners.append((_tag, _habit))
        if (XK87_TAG in {str(t).lower() for t in it.toggl_tags or []}
                and r.step in ("variable", "todoist")
                and _proj not in XK87_OWN_PROJECTS and not (_paid & XK87_OWN_PROJECTS)):
            _xk87_tag_bonus(r)
        if (NATURE_TAG in (it.toggl_tags or [])
                and (it.project_override or "").lower() in NATURE_PROJECTS):
            earners.append((f"{NATURE_TAG} @{it.project_override}", NATURE_HABIT))
        for tag, habit in earners:
            # `have` holds alias-RESOLVED headers ("relax {60}"), so resolve
            # the habit the same way or "x #relax, relax 90" (janus's shape)
            # and "relax 60 #relax" would each credit twice.
            habit_key = (header_normalize(ONENEON_ALIASES.get(habit.lower(), habit))
                         if habit else None)
            if not habit or habit_key in have:
                continue
            minutes = (time_range_minutes(*it.time_range) if it.time_range
                       else it.time_value)
            if not minutes or minutes <= 0:
                print(f"⚠ {it.name}: #{tag} earns {habit} per minute but this "
                      f"item has no range or minutes — {habit} NOT credited; "
                      f"log it with `{habit} <minutes>`", file=sys.stderr)
                continue
            comp = ParsedItem(raw=f"#{tag} ← {it.name}", name=habit,
                              target_date=it.target_date,
                              time_range=it.time_range,
                              time_value=None if it.time_range else minutes,
                              tag_companion_of=it.name)
            infer_range_blocks([comp])
            routed = route_items([comp], headers, tq, skip_todoist=skip_todoist,
                                 past_ok=past_ok)
            landed = [c for c in routed if c.step == "1n"]
            if not landed:
                print(f"⚠ {it.name}: #{tag} → {habit} did not route "
                      f"({'; '.join(c.error or c.step for c in routed)})",
                      file=sys.stderr)
                continue
            if past_target and it.target_date:
                # A past WEEK's session must not close this week's card.
                _td = date.fromisoformat(target_date_iso(it.target_date, _daytime.today()))
                if (neon_weeks.habit_week_label(habit, _td)
                        != neon_weeks.habit_week_label(habit, _daytime.today())):
                    for c in landed:
                        c.todoist_task = None
            have.add(habit_key)
            out.extend(landed)
    return out


def split_results_by_block(fast: list) -> list:
    """JM 2026-11-01: "if it is >100 points and a per-minute task, break it
    up per block, so that there are multiple time blocks with the same name,
    and the points from each block get recorded into their respective
    block." A today result whose points come from its HHMM-HHMM minutes,
    worth more than SPLIT_MIN_POINTS and crossing a 地支 boundary, becomes
    one clone per block segment: own range (-> its own Toggl entry in 6b,
    the parent entry trimmed once), own block_override (-> its own G:O
    credit in 5a), its share of the points (pro rata by minutes, remainder
    on the last segment so the total is unchanged). The Todoist task and the
    posthoc record stay with the first segment only. Past days split the
    same way (JM 2026-11-02), so a past-day log matches a same-day one."""
    out: list = []
    for r in fast:
        it = r.item
        total = _per_minute_total(r)
        if (total is None or total <= SPLIT_MIN_POINTS
                or _is_future_md(it.target_date)
                or (it.block_override and not it.block_inferred)):
            out.append(r)
            continue
        segs = range_block_segments(*it.time_range)
        if len(segs) < 2:
            out.append(r)
            continue
        total_min = time_range_minutes(*it.time_range) or 1
        given = 0
        for i, (block, a, z) in enumerate(segs):
            seg_min = time_range_minutes(a, z)
            last = i == len(segs) - 1
            seg_pts = total - given if last else total * seg_min // total_min
            given += seg_pts
            c_item = copy.copy(it)
            c_item.time_range = (a, z)
            c_item.block_override = block
            c_item.block_inferred = True
            c_item.split_of = it.time_range
            c_item.split_part = (i, len(segs))
            if it.points_override is not None:
                c_item.points_override = seg_pts
            c = copy.copy(r)
            c.item = c_item
            # Prorate the extra columns like seg_pts (the last segment takes
            # the remainder): a copied list paid an @s897 #xk87 bonus once
            # per block (rubber duck 2026-12-06).
            c.fen_extra = [(col, pts - sum(pts * time_range_minutes(*s_[1:]) // total_min
                                           for s_ in segs[:-1]) if last
                            else pts * seg_min // total_min)
                           for col, pts in r.fen_extra]
            if r.step in ("variable", "todoist"):
                if not _0n_domain_header(r.fen_col):
                    c.fen_points = seg_pts
            elif r.step == "1n":
                c.variable_value = seg_pts
                c.write_value = seg_min
            elif r.step == "0n":
                c.write_value = seg_min
            if i > 0:
                c.todoist_task = None
            out.append(c)
        print(f"  ⇶ {it.name}: {total}分 over {len(segs)} blocks → "
              + ", ".join(f"{b} {a}-{z}" for b, a, z in segs), file=sys.stderr)
    return out


def _past_target(items: list, past_ok: bool) -> bool:
    """True when --past-ok was given AND the batch's target_date is not
    today: the signal that today-scoped side effects must be skipped."""
    if not past_ok or not items:
        return False
    t = _daytime.today()
    td = items[0].target_date or f"{t.month}/{t.day}"
    return td != f"{t.month}/{t.day}"


_JSON_OUT = None  # file object on the real stdout, set by _redirect_stdout_to_stderr


def _redirect_stdout_to_stderr() -> None:
    """Save the real stdout for _emit() and point fd 1 (Python and any child
    process) at stderr. Idempotent."""
    global _JSON_OUT
    if _JSON_OUT is not None:
        return
    sys.stdout.flush()
    _JSON_OUT = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)


def _emit(obj) -> None:
    """Write the run's JSON result to the real stdout (see main())."""
    if _JSON_OUT is None:
        print(json.dumps(obj, ensure_ascii=False, indent=2))
        return
    _JSON_OUT.write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
    _JSON_OUT.flush()


def _ledger_closes(fast, close_results, completed_points) -> list[dict]:
    """Payload for estimate_ledger.py: every Todoist task this run closed."""
    out, seen = [], set()
    for r in fast:
        t = getattr(r, "todoist_task", None)
        if not t:
            continue
        tid = str(t.get("id") or "")
        ok = (close_results.get(t.get("id")) or close_results.get(tid) or (False, None))[0]
        if not tid or not ok or tid in seen:
            continue
        seen.add(tid)
        out.append({"id": tid, "content": t.get("content") or r.item.name,
                    "labels": list(t.get("labels") or []),
                    "points": completed_points.get(r.item.name, 0)})
    return out


def _spawn_estimate_ledger(closes: list[dict], popen=subprocess.Popen) -> bool:
    if not closes:
        return False
    try:
        popen([sys.executable, str(Path(__file__).resolve().parent / "estimate_ledger.py"),
               "record", json.dumps(closes, ensure_ascii=False)],
              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
              stdin=subprocess.DEVNULL, start_new_session=True)
        return True
    except Exception:
        return False


def main():
    _install_watchdog()
    if len(sys.argv) < 2:
        print("usage: did-fast.py <items> | --refresh-headers | --refresh-cache",
              file=sys.stderr)
        sys.exit(1)

    if sys.argv[1] == "--refresh-headers":
        data = refresh_headers()
        print(json.dumps({"status": "ok", "0n_count": len(data["0n"]),
                          "1n_count": len(data["1n"])}, indent=2))
        return

    if sys.argv[1] == "--refresh-cache":
        # Explicit refresh: block on the lock so a concurrent daemon/dtd refresh
        # can't make this silently no-op (goals must reach dtd immediately).
        data = refresh_task_queue(block=True)
        counts = {k: len(v) for k, v in data.items() if isinstance(v, list)}
        print(json.dumps({"status": "ok", "counts": counts}, indent=2))
        return

    if sys.argv[1] == "--ritual":
        if len(sys.argv) < 3:
            print("usage: did-fast.py --ritual <tag>", file=sys.stderr)
            sys.exit(1)
        result = run_ritual(sys.argv[2])
        # Rebuild the task cache so the just-closed ritual drops from the 'today'
        # bucket AND the cache mtime advances — that mtime bump is the only thing
        # dtd's auto-reload watcher polls, so an open dtd updates live instead of
        # showing the completed ritual until a manual ctrl-r (regression 2026-06-29).
        try:
            refresh_task_queue(block=True)  # explicit: must not skip on lock
            result["cache_refreshed"] = True
        except Exception as e:  # noqa: BLE001 — never fail the ritual on a refresh
            result["cache_refresh_error"] = str(e)
        # Stop the ritual's own timer, as the ⌥⏎ done path does (ritual-only
        # branch, same refresh-then-stop order). dtd.sh's form launcher starts the card's
        # timer before the -1g/0g form and the save closes the card HERE, so
        # "-1g @g245" kept running and dtd showed -1g as the active row after
        # every save (2026-11-12; 28m of "-1g" the day before).
        if "error" not in result:
            try:
                stopped = stop_matching_toggl([sys.argv[2]])
            except Exception as e:  # noqa: BLE001 — never fail the ritual on Toggl
                stopped = None
                result["toggl_stop_error"] = str(e)
            if stopped:
                result["toggl_stopped"] = stopped
        print(json.dumps(result, ensure_ascii=False, indent=2))
        # Regression (2026-07-19): p_credit_error (e.g. ix unreachable over ssh)
        # was recorded in the result dict but this handler always exited 0, and
        # every skill invoking --ritual redirects with `>/dev/null 2>&1` — so a
        # totally failed point-credit was silently reported to the user as a
        # successful ritual completion. Exit nonzero so a caller checking $?
        # (or a human re-running with output visible) can tell.
        if result.get("p_credit_error"):
            sys.exit(1)
        return

    argv = sys.argv[1:]
    # Skill usage (2026-11-01): count /did runs that bypass Claude (dtd, janus,
    # phone) for the AI dashboard's skill chart. Runs inside Claude are already
    # counted from the session transcripts, so skip them to avoid doubling.
    if not os.environ.get("CLAUDECODE"):
        import jmsource
        jmsource.record("skill", "did")
    # Stdout is a JSON protocol here (dtd's worker, undo-fast's journal and
    # Janus all parse it). Anything else that reaches fd 1 during the run, a
    # stray print in an imported module or a child process inheriting fd 1,
    # turns the output into invalid JSON, and dtd then reports a completion
    # that DID land as "? restored to list" (2026-10-10: 15 of 54 in one
    # session, habits all present in completed-today.json, none journaled).
    # Point fd 1 at stderr for the whole run; _emit() writes the result to the
    # saved real stdout, so stray text shows up in dtd's .err log instead.
    # Script runs only (see __main__): in-process callers keep sys.stdout.
    # --points-only: log points to 0分/completed-today but skip all Todoist
    # side effects (match/close/posthoc/build-order). Used by dtd's split.
    # --no-credit: a janus row log that has its own entry but no range, so an
    # open credit must not outlive it and take the next session's points.
    no_credit = "--no-credit" in argv
    if no_credit:
        argv = [a for a in argv if a != "--no-credit"]
    points_only = "--points-only" in argv
    if points_only:
        argv = [a for a in argv if a != "--points-only"]
    # --past-ok: the caller is deliberately writing a PAST day (Janus's
    # past-day view, 2026-09-28). 0₦ habits then write that day's 0n row
    # instead of the posthoc detour, and every TODAY-scoped side effect
    # (timer stop, 0l time stamp, this week's 1n+ row, completed-today) is
    # skipped -- see route_items' docstring and _past_target().
    past_ok = "--past-ok" in argv
    if past_ok:
        argv = [a for a in argv if a != "--past-ok"]
    # --no-stop: never stop a running timer (step 3b's name match). The meeting
    # auto-logger (tools/tg/meeting_autolog.py) stops its own entry itself; on
    # 2026-12-09 crediting "Deep Dive (1)" fuzzy-matched and stopped the
    # running "Deep Dive (2)" meeting timer.
    no_stop = "--no-stop" in argv
    if no_stop:
        argv = [a for a in argv if a != "--no-stop"]
    # --rate: the [N] was computed from a typed per-minute rate (janus points
    # prompt ".5/m"), so the credit is still per-minute and may be split per
    # block (split_results_by_block) like an inferred minutes credit.
    rate_based = "--rate" in argv
    if rate_based:
        argv = [a for a in argv if a != "--rate"]
    # --task-id <id>: dtd passes the fzf row id so completion closes the EXACT
    # selected task, not a name match (duplicate names would close the wrong
    # instance). Only honoured for a single-item completion — a batch has no
    # single target. Habits/rituals still route by name; the id only wins when
    # it's present in the matched candidate list (see match_todoist_task).
    # --replace-entry <toggl id> (janus mobile, 2026-12-16): the completed
    # entry the item's range was read from. It is rewritten in place (one PUT,
    # same id) instead of deleted and recreated, when the run has exactly one
    # unsplit same-day range and Toggl still shows that entry on that range.
    # Anything else falls back to trim + create.
    replace_entry_id = None
    if "--replace-entry" in argv:
        _i = argv.index("--replace-entry")
        replace_entry_id = argv[_i + 1] if _i + 1 < len(argv) else None
        del argv[_i:_i + 2]
    task_id_override = None
    if "--task-id" in argv:
        _i = argv.index("--task-id")
        task_id_override = argv[_i + 1] if _i + 1 < len(argv) else None
        del argv[_i:_i + 2]
    raw = " ".join(argv)
    # "!!" anywhere: yes, the morning time on a past day is meant (see
    # am_overwrite_refusals). Stripped before parsing so it never names a task.
    am_confirmed = bool(re.search(r"(?<!\S)!!(?!\S)", raw))
    if am_confirmed:
        raw = re.sub(r"\s*(?<!\S)!!(?!\S)", "", raw).strip()

    _phase("1")
    # 1. Parse
    items = parse_input(raw)
    # Neon writes name their task ($JMSOURCE_TASK -> lib/jmsource.write_context,
    # 2026-12-06): a single item closed by id is that task; a batch takes none
    # from the env, since one env var can't name each item (routed writes carry
    # a per-item "task" instead, _task_field).
    if len(items) == 1 and task_id_override:
        os.environ["JMSOURCE_TASK"] = str(task_id_override)
    elif len(items) > 1:
        os.environ.pop("JMSOURCE_TASK", None)
    if rate_based:
        for _it in items:
            _it.rate_based = True
    infer_range_blocks(items)
    if not items:
        _emit({"error": "no items parsed"})
        sys.exit(1)
    _phase("1a")
    # 1a. Past-day morning range over existing entries with the evening
    # empty: ask before anything is written (no points, no trim, no close).
    if not am_confirmed:
        am_refused = am_overwrite_refusals(items)
        if am_refused:
            _emit({"error": am_refused[0]["reason"], "results": am_refused})
            sys.exit(1)
    points_log_run = is_points_log_run(items)
    if points_log_run:
        points_only = True  # 分 log: note → ledger/completed-today only
    past_target = _past_target(items, past_ok)

    _phase("1b")
    # 1b. Ritual cards: a daemon-created -1neon card (`😈 <tag>`) completed BY
    # NAME — dtd's enter/alt-enter worker pipes the card content here verbatim —
    # must go through run_ritual (header emoji stamp + instant -1₦ credit), not
    # the generic Todoist close below. The generic path closes the card without
    # the stamp, and the daemon's turnover reconcile scores manual rituals FROM
    # the header stamps, so the points were silently lost (2026-07-03: -1ibx
    # completed in dtd left 辰/巳 with no 📧, -1₦ 3 short per block). Skipped
    # under --points-only: the split flow promises no Todoist side effects and
    # run_ritual is all side effects.
    ritual_entries: list[dict] = []
    if not points_only:
        # Tag resolution is pure; only IT gets the fallback-to-generic except.
        # A failure AFTER a run_ritual must not re-feed that item to the
        # generic path (it would double-close and double-credit).
        try:
            sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
            import neon_blocks as nb
            _r_cfg = nb.load_config()
            resolved = [(it, nb.ritual_card_tag(it.name, _r_cfg)) for it in items]
        except Exception as e:  # noqa: BLE001 — no side effects yet
            print(f"ritual-card resolution failed: {e}", file=sys.stderr)
            resolved = [(it, None) for it in items]
        items = [it for it, _tag in resolved if _tag is None]
        for it, _tag in resolved:
            if _tag is None:
                continue
            try:
                res = run_ritual(_tag)
            except Exception as e:  # noqa: BLE001 — surface, never reroute
                res = {"error": str(e)}
            td = res.get("todoist") or {}
            # Deliberately NO Todoist id in THIS top-level dict: undo-fast's
            # generic reversal reopens any results entry carrying todoist.id,
            # and doing that here (without ALSO un-stamping the header and
            # reversing the P credit) would be a half-undo — the card reopens
            # but the header stays stamped and the points stay credited (bug
            # 2026-07-31: "ctrl+z didn't work after I completed -1l" — looked
            # like it undid, silently didn't). The full state a CORRECT undo
            # needs (id, block, emoji, stamped, p_credit) lives one level
            # down in `res` itself (the "ritual" key below); undo-fast's
            # dedicated step=="ritual" handler (_reverse_ritual_entry) reads
            # from there to do all three reversals together.
            ritual_entries.append({
                "name": it.name, "step": "ritual",
                "todoist": {"closed": bool(td.get("closed")),
                            "content": td.get("content", it.name)},
                "ritual": res,
            })
        if ritual_entries and not _defer_refresh():
            # The cache mtime bump is dtd's only reload signal (2026-06-29), so
            # refresh even in a mixed batch, not just the all-ritual early return.
            try:
                refresh_task_queue(block=True)
            except Exception as e:  # noqa: BLE001
                print(f"cache refresh failed: {e}", file=sys.stderr)
        if not items:
            # Ritual-only completion: stop its timer too (the generic stop in
            # 3b below is never reached on this early return).
            if not past_target:
                stop_matching_toggl([e["name"] for e in ritual_entries])
            _emit({"results": ritual_entries, "agent_needed": []})
            return

    _phase("1c")
    # 1c. Dated 0l catch-up cards ("0l 11.16", made by /1hcme or a defer):
    # mark THAT day's 0n row and credit today, instead of the generic credit
    # below, which closes the card without ever marking the row.
    dated_entries: list[dict] = []
    if not points_only and not past_ok:
        _dated = [(it, dated_habit_day(it.name)) for it in items]
        if any(d for _it, d in _dated):
            _tq0 = load_task_queue()
            _only = len(_dated) == 1
            for it, d in _dated:
                if d:
                    dated_entries.append(run_dated_0l(
                        it.name, d[1], _tq0, task_id_override if _only else None,
                        habit=d[0]))
            items = [it for it, d in _dated if not d]
            if not _defer_refresh():
                try:
                    refresh_task_queue(block=True)
                except Exception as e:  # noqa: BLE001
                    print(f"cache refresh failed: {e}", file=sys.stderr)
            if not items:
                try:
                    stop_matching_toggl([e["name"] for e in dated_entries])
                except Exception as e:  # noqa: BLE001 — never fail on Toggl
                    print(f"toggl stop failed: {e}", file=sys.stderr)
                _emit({"results": ritual_entries + dated_entries, "agent_needed": [],
                       "0n_write": dated_entries[0]["0n_write"]})
                if any(e.get("error") for e in dated_entries):
                    sys.exit(1)
                return

    _phase("2")
    # 2. Load caches
    headers = load_headers()
    tq = load_task_queue()

    _phase("3")
    # 3. Route
    routes = route_items(items, headers, tq, skip_todoist=points_only,
                         preferred_id=(task_id_override if len(items) == 1 else None),
                         past_ok=past_ok)
    # #业写 on a task also earns the 业写 weekly habit for its minutes.
    routes += tag_habit_companions(routes, headers, tq, skip_todoist=points_only,
                                   past_ok=past_ok, past_target=past_target)

    # Separate fast-path from agent-required
    fast = [r for r in routes if r.step in ("0n", "todoist", "1n", "variable")]
    fast = split_results_by_block(fast)  # long per-minute ranges, one clone per block
    agent_needed = [r for r in routes if r.step == "needs_agent"]
    threshold_skipped = [r for r in routes if r.step == "skipped"]
    refused = [r for r in routes if r.step == "refused"]

    # 3a-ii. d359 outreach tasks (😈-labelled `d359/<slug>`): completing one
    # via /did (and hence dtd) means contact happened — divert to the same
    # 'met' flow /s897 uses (last_contact -> today, robot task DELETED) BEFORE
    # the generic close/point-credit paths below ever see it. Points are
    # deliberately never credited here, matching /s897's own policy ("no
    # points are claimed for a task a daemon invented"). Gated on points_only
    # for the same reason ritual cards are (see 1b. above): --points-only
    # promises no Todoist side effects, and this is all side effects.
    d359_met_entries: list[dict] = []
    if not points_only:
        remaining = []
        for r in fast:
            slug = d359_outreach_slug(r.todoist_task) if r.todoist_task else None
            if slug:
                d359_met_entries.append(run_d359_met(r.item.name, slug))
            else:
                remaining.append(r)
        fast = remaining
        if d359_met_entries and not _defer_refresh():
            try:
                refresh_task_queue(block=True)
            except Exception as e:  # noqa: BLE001
                print(f"cache refresh failed: {e}", file=sys.stderr)

    _phase("3b")
    # 3b. Stop matching Toggl timer; backfill variable-task values from
    # the timer's elapsed minutes (dtd: no need to type the time when a
    # matching timer is running)
    all_names = ([r.item.name for r in fast if not r.item.tag_companion_of]
                 + [e["name"] for e in ritual_entries + dated_entries])
    all_ids = [str(r.todoist_task["id"]) for r in fast
               if getattr(r, "todoist_task", None) and r.todoist_task.get("id")]
    toggl_stop = (stop_matching_toggl(all_names, all_ids)
                  if all_names and not points_log_run and not past_target
                  and not no_stop else None)
    apply_timer_minutes(fast, toggl_stop)
    target_date = items[0].target_date or f"{_daytime.today().month}/{_daytime.today().day}"
    if not past_target:
        apply_hiit_day_total(fast, target_date)
    _phase("3c")
    # 3c. xk20 / xk22 domain cards -> kid-time minutes in their 0n column
    # (joins the step-4 0n batch below; see synth_kid_time_writes).
    fast.extend(synth_kid_time_writes(fast, toggl_stop, headers))

    _phase("4")
    # 4. Batch 0₦ writes
    on_writes = [r for r in fast if r.step == "0n" and r.col_num]

    on_result = None
    if on_writes:
        # The daemon is the only writer (journaled + semantic ledger). A
        # failed write is rc 1; there is no raw-script fallback (2026-11-29).
        on_result = write_0n_via_daemon(on_writes, target_date)

    # 4a-ii'. Long-session bonus (JM 2026-11-03): an o314 write that puts
    # AQ's day total at 30m+ earns 0.5分 for every minute of the day,
    # credited to the weekly 长o314 habit. Added as a 1n result so steps
    # 4b-6 write the week cell, append the 0分 points and close the card
    # exactly as for any 1neon completion. Past-day writes included
    # (2026-11-14): the 1n path routes them to that day's week and that
    # day's 0分 row; only the card close is week-gated.
    if on_result and on_result.returncode == 0 and _queued_rid(on_result):
        # No echo for a queued write, so the day total before/after is unknown
        # and the long-session bonus cannot be judged. Say so, never silently.
        from neon import long_bonus as _lb
        for _w in on_writes:
            _b = ZERO_N_ALIASES.get(_w.item.name.lower(), _w.item.name.lower())
            if _lb.weekly_header(_b):
                print(f"⚠ {_b}: write is queued, so the long-session bonus was not evaluated; "
                      f"log it by hand if the day total reached the threshold", file=sys.stderr)
    elif on_result and on_result.returncode == 0:
        fast.extend(_long_bonus_results(on_writes, on_result.stdout, tq,
                                        past_target=past_target))

    # 4a-i. "night hcmc" side effect: carve a real Toggl entry for the
    # pre-sleep audiobook listening out of the 睡觉/"generic placeholder"
    # block it's currently buried inside (2026-08-19). Only after a
    # confirmed successful 0n write, and never allowed to fail the habit
    # completion itself -- a Toggl-side miss just means the placement
    # didn't happen this time, reported in the result, not an error.
    #
    # The habit is completed the MORNING AFTER the listening (JM: "I record
    # it as today since this is the only time I could record it" -- no
    # "yesterday" suffix, target_date defaults to today). So the Neon write
    # correctly lands on target_date's row (the recording day), but the
    # sleep/placeholder block to carve from is always the EVENING BEFORE
    # that -- one calendar day earlier than target_date, never target_date
    # itself (which, searched same-morning, is an evening that hasn't
    # happened yet).
    night_hcmc_results: dict[str, dict] = {}
    if on_result and on_result.returncode == 0:
        for r in on_writes:
            if r.item.name.lower() != "night hcmc" or not r.write_value:
                continue
            try:
                import night_hcmc_toggl as _nh
                td_parts = target_date.split("/")
                td = (date(_daytime.today().year, int(td_parts[0]), int(td_parts[1]))
                      - timedelta(days=1))
                night_hcmc_results[r.item.name] = _nh.apply_placement(
                    int(r.write_value), td)
            except Exception as e:  # noqa: BLE001 — best-effort, never fail the habit
                night_hcmc_results[r.item.name] = {"ok": False, "reason": str(e)}

    _phase("4b")
    # 4b. Batch 1n+ writes
    one_n_writes = [r for r in fast if r.step == "1n" and r.col_letter]
    one_n_result = None
    week_row = None
    pre_1n: dict = {}
    week_row_by_col: dict = {}  # a batch can span weeks: 1n+ col → its row
    queued_1n_cols: set = set()   # 1n+ cols whose week-cell write is queued (no row echo)
    queued_1n_rids: list = []
    filled_prev_week: dict = {}  # col → label, when a blank last week took it
    if one_n_writes:
        # A past-day write (past_ok) belongs to THAT date's week, which may
        # not be this week.
        _week_date = (date.fromisoformat(target_date_iso(items[0].target_date, _daytime.today()))
                      if past_target else _daytime.today())
        # Grouped by row (2026-10-26): a card on its own cycle
        # (neon_weeks.CYCLE_START_WEEKDAY, e.g. 1 -2g / 1 -1n run Monday to
        # Sunday) belongs to its cycle's week, so a Sunday run lands in the
        # week that is ending rather than the one that Sunday opens.
        # A blank last week takes the completion first (lib/neon/week_fill.py).
        by_week: dict[str, list] = {}
        _fill_sheet = None if past_target else neon_week_fill.load()
        for r in one_n_writes:
            _hname = ONENEON_ALIASES.get(r.item.name.lower(), r.item.name)
            _week = neon_weeks.habit_week_label(_hname, _week_date)
            if _fill_sheet and not (r.is_variable_1n or r.is_cumulative_1n):
                _target = neon_week_fill.resolve(_hname, r.col_letter, _week_date, _fill_sheet,
                                                 occurrence=card_occurrence(r.todoist_task))
                if _target:
                    _week = _target.label
                    if _target.shifted:
                        filled_prev_week[r.col_letter] = _week
            by_week.setdefault(_week, []).append(r)
        for week_mw, group in by_week.items():
            # The daemon is the only writer; a failed write is rc 1, with no
            # raw-script fallback (2026-11-29).
            _group_result = write_1n_via_daemon(group, week_mw)
            if _group_result is not None:
                # A failed group must stay visible past later successes.
                if one_n_result is None or one_n_result.returncode == 0:
                    one_n_result = _group_result
                if _queued_rid(_group_result):
                    queued_1n_rids.append(_queued_rid(_group_result))
                    queued_1n_cols.update(_w.col_letter for _w in group)
                # Parse weekRow from output for 0分 cell references
                if _group_result.returncode == 0:
                    pre_1n.update(parse_pre_lines(_group_result.stdout))
                    import re as _re
                    m = _re.search(r"weekRow=(\d+)", _group_result.stdout)
                    if m:
                        week_row = m.group(1)
                        for _w in group:
                            week_row_by_col[_w.col_letter] = week_row

    # 4b2. A delayed weekly card (JM 2026-12-14). dtd's delay leaves a one-off
    # copy named "<card> M.D"; the stamp keeps it off the 1n+ column, so it
    # routes as a plain task: closed and credited from its own [N], with no
    # week mark at all. Mark the week here, chosen as a late close of the
    # recurring card would be (week_fill, with the stamp as the occurrence).
    # Points are untouched. A retry routes as "skipped" (claimed id), so it
    # never reaches this; the mark is a set, so a repeat cannot add to it.
    dated_1n_marks: dict = {}   # id(route) → {"week", "week_row", "col_letter"}
    if not points_only and not past_target:
        _h1n = {header_normalize(k): v for k, v in headers.get("1n", {}).items()}
        _taken = {r.col_letter for r in one_n_writes}
        _sheet2 = None
        for r in fast:
            _copy = dated_1n_copy(r.todoist_task, _h1n) if r.step == "todoist" else None
            if not _copy or _copy[1] in _taken:
                continue
            _hdr, _col, _occ = _copy
            _taken.add(_col)
            _today2 = _daytime.today()
            _wk = neon_weeks.habit_week_label(_hdr, _today2)
            _sheet2 = _sheet2 or neon_week_fill.load()
            _t2 = (neon_week_fill.resolve(_hdr, _col, _today2, _sheet2, occurrence=_occ)
                   if _sheet2 else None)
            if _t2:
                _wk = _t2.label
            _mark = RouteResult(item=r.item, step="1n", col_letter=_col,
                                write_value=1, todoist_task=r.todoist_task)
            _res2 = write_1n_via_daemon([_mark], _wk, src=f"did {_hdr} (delayed {_occ.month}.{_occ.day})")
            _info = {"week": _wk, "col_letter": _col}
            if _res2 is None or _res2.returncode != 0:
                _info["error"] = ((_res2.stderr if _res2 else "") or "1n+ write failed").strip()[-200:]
                print(f"⚠ {r.item.name}: week {_wk} not marked on 1n+ ({_info['error']})",
                      file=sys.stderr)
            else:
                _m2 = re.search(r"weekRow=(\d+)", _res2.stdout or "")
                if _m2:
                    _info["week_row"] = _m2.group(1)
            dated_1n_marks[id(r)] = _info

    _phase("4c")
    # 4c. Batch 1n+ → 0分 appends (via the excel-http daemon, one round-trip).
    # The week cell holds MINUTES (2026-07-27 redesign), so 0分 must NOT
    # reference it: standard habits reference the column's ROW-5 expected
    # points (a constant), variable habits and [N] overrides append literal
    # points via step 5's fen_appends.
    one_n_fen_result = None
    # A queued week-cell write has no row echo, but its 0分 credit references
    # row 5 (not the week row), so it is appended (and queued behind it) too.
    if one_n_writes and (week_row or queued_1n_cols):
        ref_appends = []
        ref_names = []
        ref_idem = []
        for r in one_n_writes:
            if not r.fen_col or (r.col_letter not in week_row_by_col
                                 and r.col_letter not in queued_1n_cols):
                continue
            if r.is_variable_1n:
                # Row 5 is a RATE string ("1/m") for these, never a number:
                # credit the computed points (0 -> nothing) and never
                # reference the cell (bug 2026-10-03, "+'1n+'!AF5").
                r.fen_points = r.item.points_override or r.variable_value or 0
                _res = header_normalize(ONENEON_ALIASES.get(r.item.name.lower(), r.item.name.lower()))
                _base = VARIABLE_1N_BASES.get(_res, 0)
                if (_res in BASE_IN_CELL_1N and not r.item.points_override
                        and r.fen_points > _base > 0):
                    r.fen_expr = f"+{_base}+{r.fen_points - _base}"
            elif r.item.points_override:
                r.fen_points = r.item.points_override
            elif r.col_letter:
                ref_appends.append((r.fen_col, f"+'1n+'!{r.col_letter}5"))
                ref_names.append(r.item.name)
                ref_idem.append(_idem_key("1n_0fen", r, target_date, r.fen_col))
        if ref_appends:
            one_n_fen_result = append_0fen_batch(ref_appends, target_date,
                                                 ref_names, "1n_0fen", ref_idem)

    _phase("5")
    # 5. Batch 0分 appends via the excel-http daemon (for 0n, todoist, and
    # variable 1n+ items with direct points)
    fen_appends = []
    fen_names = []
    fen_idem = []
    for r in fast:
        is_hcbi_habit = r.item.name.lower() in HCBI_HABITS
        # A domain routed to the hcbi sheet (hcbp -> hcbi!Y) is the same
        # case: its points land in step 5b and reach 0分!W via the formula.
        is_hcbi_domain = _hcbi_domain_col(r.fen_col) is not None
        # A "0n:<header>" domain (xk20 -> AJ) credits MINUTES via the 0n
        # batch; 0n!AZ -> 0分!X already turns them into points.
        is_0n_domain = _0n_domain_header(r.fen_col) is not None
        # HCBI_HABITS items (e.g. "bball") already reach their 0分 column
        # through the hcbi write below (step 5b): 0分!W is a FORMULA
        # (=hcbi!AA224+hcbi!Y224+...), not a plain accumulator, and this
        # item's own minutes just landed in hcbi!Y224 — one of that formula's
        # own terms. Raw-appending fen_points onto W too would double-count
        # the same session (bug 2026-08-10: "did bball" put +52 in BOTH
        # hcbi!Y and directly on 0分!W, whose formula already sums hcbi!Y).
        # {N} curly points (0g bonus, column Q) are a separate, unrelated
        # mechanism and still apply regardless of HCBI_HABITS membership.
        if (not is_hcbi_habit and not is_hcbi_domain and not is_0n_domain
                and r.fen_col and _fen_pts_ok(r)
                and not (r.step == "1n" and not r.is_variable_1n)):
            fen_appends.append((r.fen_col, r.fen_expr or r.fen_points))
            fen_names.append(r.item.name)
            fen_idem.append(_idem_key("0fen", r, target_date, r.fen_col))
        # The other domains of a split ("[30] @h335 [10] @i9"): one append
        # per column, same guards as the first (an hcbi/0n-routed domain
        # can't take a raw 0分 append, so it is reported, not written).
        for _xcol, _xpts in r.fen_extra:
            if _xpts <= 0:
                continue
            if _hcbi_domain_col(_xcol) or _0n_domain_header(_xcol):
                print(f"⚠ {r.item.name}: split share {_xpts} to {_xcol} skipped "
                      f"(that domain's points go through a formula, not 0分)",
                      file=sys.stderr)
                continue
            fen_appends.append((_xcol, _xpts))
            fen_names.append(r.item.name)
            fen_idem.append(_idem_key("0fen", r, target_date, _xcol))
        # {N} curly points → 0分 column Q (0g bonus)
        if r.item.curly_points and r.item.curly_points > 0:
            fen_appends.append(("Q", r.item.curly_points))
            fen_names.append(r.item.name)
            fen_idem.append(_idem_key("0fen", r, target_date, "Q"))

    fen_result = None
    if fen_appends:
        fen_result = append_0fen_batch(fen_appends, target_date, fen_names, "0fen",
                                       fen_idem)

    _phase("5a")
    # 5a. Block-override credits (2026-09-16 feature) — see
    # resolve_block_credit()'s docstring for the "why doesn't this
    # double-count" math. Default (no override) needs no code here.
    #
    # A separate pass over `fast` (not folded into step 5's loop above):
    # G:O tracks the aggregate across ALL domains, so this needs each
    # item's TOTAL D-contribution (fen_col points + curly Q bonus), not one
    # column — recomputing that here, from the same already-finalized
    # RouteResult fields step 5 read, keeps this loop's own hcbi exclusion
    # logic (an unrelated guard: hcbi-routed items have no appendable
    # column for step 5a to redirect) textually separate from step 5's.
    block_override_totals: list[tuple[str, str, int, object]] = []  # (name, block, pts, r)
    for r in fast:
        if not r.item.block_override:
            continue
        kid_minutes = _kid_time_block_minutes(r)
        habit_routes_via_formula = (r.item.name.lower() in HCBI_HABITS
                                    or _hcbi_domain_col(r.fen_col) is not None
                                    or _0n_domain_header(r.fen_col) is not None)
        if habit_routes_via_formula and kid_minutes is None:
            if r.item.block_inferred:
                continue  # range-inferred: no glyph was typed, nothing to warn about
            print(f"⚠ {r.item.name}: block override ({r.item.block_override}) "
                  f"ignored — hcbi habits route points through a formula, "
                  f"not an appendable column", file=sys.stderr)
            continue
        if kid_minutes is not None:
            # xk20/xk22 minutes reach 0分!X through 0n!AZ at a point per
            # minute, so the block's share is the segment's minutes.
            block_override_totals.append((r.item.name, r.item.block_override, kid_minutes, r))
            continue
        item_pts = 0
        if (r.fen_col and _fen_pts_ok(r)
                and not (r.step == "1n" and not r.is_variable_1n)):
            item_pts += r.fen_points
        item_pts += sum(p for c, p in r.fen_extra
                        if p > 0 and not _hcbi_domain_col(c) and not _0n_domain_header(c))
        if r.item.curly_points and r.item.curly_points > 0:
            item_pts += r.item.curly_points
        # A signed 分 log (janus ^G correction, 2026-10-28) moves its block
        # either way; everything else only ever adds.
        if item_pts > 0 or (r.item.points_log and item_pts != 0):
            block_override_totals.append((r.item.name, r.item.block_override, item_pts, r))

    if block_override_totals:
        import neon_blocks as _nb_override
        now = _daytime.local_now()
        cur_block = _nb_override.current_block(now.hour)
        block_col_appends = []
        block_col_names = []
        block_col_idem = []
        past_day = _is_past_md(target_date)
        for name, block, pts, r in block_override_totals:
            if past_day:
                action, detail = resolve_past_block_credit(block, target_date)
            else:
                action, detail = resolve_block_credit(block, cur_block, now)
            if action == "residual":
                print(f"⚠ {name}: {detail} — left to that formula", file=sys.stderr)
                continue
            if action == "skip":
                continue
            if action == "future":
                print(f"⚠ {name}: {detail} — points stayed on the current "
                      f"block ({cur_block}) instead", file=sys.stderr)
                continue
            block_col_appends.append((detail, pts))
            block_col_names.append(f"{name} →{block}")
            block_col_idem.append(_idem_key("block_override", r, target_date, detail))
        if block_col_appends:
            block_result = append_0fen_batch(block_col_appends, target_date,
                                             block_col_names, "block_override",
                                             block_col_idem)
            if block_result.returncode != 0:
                print(f"⚠ block-override credit failed: {block_result.stderr}",
                      file=sys.stderr)

    _phase("5b")
    # 5b. hcbi writes (habits that log minutes to the hcbi sheet)
    hcbi_appends = []
    for r in fast:
        # An HCBI_HABITS minutes log and/or the hcbi-routed DOMAIN points
        # step 5 skipped for this item (hcbp -> hcbi!Y), one per column.
        for _hcol, _hamt, _ in _hcbi_item_credits(r):
            hcbi_appends.append({"col": _hcol, "value": f"+{_hamt}",
                                 "idem": _idem_key("hcbi", r, target_date, _hcol)})
    hcbi_result = None
    if hcbi_appends:
        # Daemon /batch (journaled, idempotent, double-written; the client's
        # own ssh fallback covers daemon-down). Replaced the raw
        # build_hcbi_script AppleScript 2026-10-19 (Neon-off-Excel step 2b).
        hcbi_result = append_hcbi_via_daemon(hcbi_appends, target_date,
                                             src="did " + ", ".join(r.item.name for r in fast))

    _phase("5c")
    # 5c. Prayer marker: write ☀️ to build order for current block.
    # ☀️ is the صلاة prayer marker: -2n/inbound, wakeup, and the 1-1n heatmap
    # all read it as "prayer logged for this block" and suppress the salah card
    # when present. Only the actual prayer habit (ص) may stamp it. Mindfulness
    # habits (冥想/o314/其他人) used to stamp ☀️, which falsely suppressed the
    # inbound prayer card for any block where you meditated but hadn't prayed.
    PRAYER_HABITS = {"ص"}
    prayer_done = any(r.item.name.lower() in PRAYER_HABITS for r in fast if r.step == "0n")
    if prayer_done:
        _stamp_current_block("☀️")

    # 5c-bis. Inbox marker (2026-11-09, 1-1n idea 3): marking any daily inbox
    # habit (/ibx0, /did ibx i9, ...) stamps 📧 on the current block the way ص
    # stamps ☀️. The daemon trusts 📧 on header presence and credits the block's
    # -1ibx 3 分 at reconcile, so processing the inbox earns the ritual without
    # a separate 😈 -1ibx close (a later close is idempotent on the stamp). The
    # 1-1n heatmap reads the same stamp. Names go through header_normalize, the
    # path 0n routing uses, so "ibx - s897" and "ibx s897" both match.
    INBOX_HABITS = {"ibx s897", "ibx i9", "ibx m5x2", "slack i9", "slack m5x2",
                    "slack github", "teams"}
    inbox_done = any(
        header_normalize(ZERO_N_ALIASES.get(r.item.name.lower(), r.item.name)) in INBOX_HABITS
        for r in fast if r.step == "0n")
    if inbox_done:
        _stamp_current_block("📧")

    # 5d. (removed) The -1l task marker (✅) is daemon-owned. It used to be
    # stamped here on the *current* in-progress block on every task completion,
    # but -1t/-1l are retrospective rituals: they belong to the most-recently-
    # completed block and are evaluated at its closing fire by the build-order
    # daemon's evaluate_and_mark_block (which validates that the block's in-window
    # completions were all pointed). Eager-stamping the live block both mis-
    # attributed the marker (current block, not the completed one) and over-
    # stamped it (any completion, pointed or not), so it was removed.

    _phase("5e")
    # 5e. Flip build order checkboxes for completed tasks
    # Matches closed Todoist tasks and build_order items against -1₲ goals.
    # Single-writer + lock-protected (2026-08-02), same reasoning as 5c above
    # — the matching logic itself (which bare strings to look for) stays
    # local since it only needs `fast`, already in memory; only the actual
    # build-order.md read-modify-write is delegated to Ix when off-Ix.
    try:
        bare_matches = []
        for r in fast:
            if r.step in ("todoist", "build_order"):
                content = ""
                if r.todoist_task:
                    content = r.todoist_task.get("content", "")
                elif r.step == "build_order":
                    content = r.item.name
                if not content:
                    continue
                bare_matches.append(
                    re.sub(r"\s*[\[\(\{][^\]\)\}]*[\]\)\}]", "", content).strip().lower())
        if bare_matches:
            import sys as _s4
            _s4.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
            import neon_blocks as _nb4
            if _on_ix():
                _bo = Path.home() / "vault/g245/5e-1/build-order.md"
                if _bo.exists():
                    with _nb4.build_order_lock():
                        _t = _bo.read_text(encoding="utf-8")
                        _nt, _ch = _nb4.flip_goal_checkboxes(_t, bare_matches)
                        if _ch:
                            _bo.write_text(_nt, encoding="utf-8")
            else:
                _flip_checkboxes_on_ix(bare_matches)
    except Exception:
        pass  # non-critical

    _phase("6")
    # 6. Close or defer Todoist tasks in parallel
    task_ids = []
    due_by_id = {}  # tid → due date as cached, for close_todoist_task's retry check
    defer_items = {}  # tid → (defer_date, points_claimed, content)
    id_to_name = {}
    future_skipped = []  # tasks skipped because due date is in the future
    catch_up = []  # (tid, due_string) for OVERDUE recurring habits to fast-forward
    # 0neon recurring tasks that may be completed in advance
    ADVANCE_ALLOWED = {"新闻", "stats i9", "m5x2 stats", "push", "hiit"}
    today_str = _daytime.today().isoformat()
    tomorrow_str = (_daytime.today() + timedelta(days=1)).isoformat()
    # Idempotency source of truth: a recurring habit already in today's
    # completed-today.json must NOT be closed again. Each close advances an
    # "every day" recurrence by a day, so a same-day double-tap drifts the due
    # date past today and the habit silently vanishes from dtd (regression
    # 2026-06-27: 0t drifted to due-tomorrow). completed-today is authoritative
    # regardless of cache/Todoist due-date lag, which the due-date guard below
    # can miss. Date-gated so a stale file can't suppress a fresh day.
    _ct = mc._load(mc.COMPLETED)
    done_today = ({mc._normalize(n) for n in _ct.get("names", [])}
                  if _ct.get("date") == today_str else set())
    done_ids_today = ({str(v) for v in (_ct.get("ids") or {}).values()}
                      if _ct.get("date") == today_str else set())
    for r in fast:
        if r.todoist_task:
            tid = r.todoist_task["id"]
            id_to_name[tid] = r.item.name
            # Already completed today + recurring → skip the re-close so the
            # recurrence doesn't advance a second time. Unless the earlier
            # close never landed (name recorded, id not, Todoist still due):
            # then the close is owed (_reclose_owed, bug 2026-11-23).
            if (r.todoist_task.get("recurring")
                    and mc._normalize(r.item.name) in done_today):
                _live = _reclose_owed(r.todoist_task, done_ids_today, today_str)
                if _live is None:
                    future_skipped.append({
                        "id": tid,
                        "name": r.item.name,
                        "content": r.todoist_task.get("content", ""),
                        "due": r.todoist_task.get("due", ""),
                        "warning": "already done today (skipped re-close to avoid recurrence drift)",
                    })
                    continue
                print(f"did-fast: {r.item.name} is recorded done today but Todoist "
                      f"still has it due {_live['due']}; closing it now", file=sys.stderr)
                r.todoist_task = {**r.todoist_task, **_live}
            # Guard: don't close tasks due in the future (prevents double-tap on recurring)
            task_due = r.todoist_task.get("due", "")
            if task_due and task_due > today_str:
                # Allow advance-completion for specific 0neon tasks, but ONLY one
                # day ahead (due == tomorrow). Without the ceiling, an
                # advance-allowed daily habit (新闻/push/hiit/...) advances one
                # more day on every re-complete and drifts arbitrarily far into
                # the future, dropping off dtd's today list entirely (2026-07-14:
                # hiit reached due+2 and vanished). completed-today can't backstop
                # it because advance-completion is exactly the "not yet done for
                # this occurrence" case.
                is_0neon = "0neon" in r.todoist_task.get("labels", [])
                name_lower = r.item.name.lower()
                advance_ok = (is_0neon and name_lower in ADVANCE_ALLOWED
                              and task_due <= tomorrow_str)
                if not advance_ok:
                    future_skipped.append({
                        "id": tid,
                        "name": r.item.name,
                        "content": r.todoist_task.get("content", ""),
                        "due": task_due,
                        "warning": "already done today",
                    })
                    continue
            if r.item.defer_date:
                pts = r.item.points_override or (r.fen_points + sum(p for _, p in r.fen_extra)) or 0
                defer_items[tid] = (r.item.defer_date, pts, r.todoist_task["content"])
            elif (r.todoist_task.get("recurring") and task_due and task_due < today_str
                  and _is_daily_recurrence(r.todoist_task.get("due_string", ""))):
                # OVERDUE *daily* habit: a plain /close advances only +1 interval
                # from the stale due date, so a multi-day-behind daily task can
                # never catch up and lingers overdue on mobile forever
                # (2026-07-13: '2nd hci' stuck at 2026-06-29). Fast-forward it to
                # tomorrow instead. Scoped to daily because tomorrow is only the
                # correct next occurrence for a daily recurrence; weekly/monthly
                # tasks self-heal via a normal /close (advances one interval).
                catch_up.append((tid, r.todoist_task))
            else:
                task_ids.append(tid)
                due_by_id[tid] = r.todoist_task.get("due") or None

    close_results = close_todoist_tasks(task_ids, due_by_id)
    # A close that did not land used to leave no trace (2026-11-23: the reason
    # "1 vm+li+msgr" stayed open was gone by the next morning). dtd appends
    # stderr to its .err log.
    for _tid, (_ok, _err) in close_results.items():
        if not _ok:
            print(f"did-fast: Todoist close FAILED for {id_to_name.get(_tid, _tid)} "
                  f"({_tid}): {_err}", file=sys.stderr)

    # Fast-forward OVERDUE recurring habits to their next occurrence, leaving
    # a closed dated child behind for the stale occurrence (see
    # catch_up_recurring) so they stop lingering overdue in Todoist mobile
    # AND the real catch-up completion leaves an audit trail instead of
    # silently vanishing.
    catch_up_results = {}
    for _tid, _task in catch_up:
        catch_up_results[_tid] = catch_up_recurring(
            _tid, _task.get("due_string", ""), tomorrow_str,
            content=_task.get("content", ""),
            labels=_task.get("labels", []),
            stale_due=_task.get("due", ""))

    # Defer tasks (reschedule + deduct points)
    defer_results = {}
    for tid, (dd, pts, content) in defer_items.items():
        ok, err = defer_todoist_task(tid, dd, pts, content)
        defer_results[tid] = (ok, err)

    _phase("6b")
    # 6b. Create Toggl entries for items with time_range (parallel)
    toggl_created = {}
    def _resolve_toggl_project(r):
        """Resolve Toggl project code: explicit override > habit map > Todoist labels."""
        if r.item.project_override:
            return r.item.project_override
        habit = HABIT_PROJECT.get(r.item.name.lower())
        if habit:
            return habit
        # Fall back to Todoist task labels
        if r.todoist_task:
            for lbl in r.todoist_task.get("labels", []):
                if lbl in LABEL_TO_0FEN:
                    return lbl
        return None
    # Keyed per result (name + range), not per name: a per-block split
    # (split_results_by_block) creates several same-name entries.
    # The task each range entry is FOR (toggl_cli create --task -> task-entries).
    toggl_task = {_toggl_key(r): str((r.todoist_task or {}).get("id") or "")
                  for r in fast if r.item.time_range}
    toggl_items = [(_toggl_key(r), r.item.name, r.item.time_range,
                    _resolve_toggl_project(r),
                    r.item.target_date,
                    r.item.toggl_tags or [],
                    r.item.split_of)
                   for r in fast if r.item.time_range and not r.item.tag_companion_of]
    if toggl_items:
        def _range_dts(tr, td):
            today_str = _daytime.today_iso()
            # If target_date differs from today, compute ISO date
            if td:
                parts = td.split("/")
                if len(parts) == 2:
                    today_str = f"{_daytime.today().year}-{int(parts[0]):02d}-{int(parts[1]):02d}"
            ref_date = date.fromisoformat(today_str)
            def _parse_hhmm(t):
                h, m = int(t[:2]), int(t[2:4])
                return datetime(ref_date.year, ref_date.month, ref_date.day, h, m, tzinfo=_tz())
            start_dt, end_dt = _parse_hhmm(tr[0]), _parse_hhmm(tr[1])
            if end_dt <= start_dt:
                end_dt += timedelta(days=1)
            return today_str, start_dt, end_dt

        # A split's segments abut exactly and all overlap the ONE parent
        # entry: trim the parent range once, serially, before the pool —
        # four workers trimming the same original concurrently would delete
        # an already-deleted id and leave duplicate remainders.
        pre_trim: dict[tuple, list[str]] = {}
        for _key, _name, _tr, _proj, _td, _tags, _split_of in toggl_items:
            if _split_of and (_td, _split_of) not in pre_trim:
                _, _s, _e = _range_dts(_split_of, _td)
                try:
                    pre_trim[(_td, _split_of)] = _trim_toggl_range(_s, _e)
                except Exception as e:  # noqa: BLE001
                    pre_trim[(_td, _split_of)] = [f"trim failed: {e}"]

        _unsplit = [t for t in toggl_items if not t[6]]
        keep_id = replace_entry_id if (replace_entry_id and len(toggl_items) == 1 and _unsplit) else None

        def _create_toggl(args):
            key, name, tr, proj, td, tags, split_of = args
            today_str, start_dt, end_dt = _range_dts(tr, td)
            kept = False
            if split_of:
                # Parent range already trimmed above; the first segment
                # reports those lines.
                trim_lines = pre_trim.get((td, split_of), []) if tr[0] == split_of[0] else []
            else:
                try:
                    if keep_id and start_dt.date() == end_dt.date():
                        trim_lines, kept = _trim_toggl_range_keeping(start_dt, end_dt, keep_id)
                    else:
                        trim_lines = _trim_toggl_range(start_dt, end_dt)
                except Exception as e:  # noqa: BLE001 — never block entry creation on a trim failure
                    trim_lines = [f"trim failed: {e}"]
                    if keep_id:
                        # The entry may still be there: let the CLI replace it
                        # (or delete it and recreate) so it is not doubled.
                        kept = True
            cmd = ["python3", str(TOGGL_CLI), "create", name,
                   f"{tr[0][:2]}:{tr[0][2:]}", f"{tr[1][:2]}:{tr[1][2:]}"]
            if proj:
                cmd.append(proj)
            for tag in tags:
                cmd.extend(["--tag", tag])
            cmd.extend(["--date", today_str])
            if toggl_task.get(key):
                cmd.extend(["--task", toggl_task[key]])
            if kept:
                cmd.extend(["--replace", str(keep_id)])
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
                out = proc.stdout.strip()
                # The entry id(s) the CLI printed ("[id:N]"; two across
                # midnight) — mobile janus ledgers them (its logged-entry
                # ledger is keyed by Toggl id, and the original was just
                # replaced).
                ids = [int(m) for m in re.findall(r"\[id:(\d+)\]", out)]
                if trim_lines:
                    out = "\n".join(trim_lines) + ("\n" + out if out else "")
                return key, proc.returncode == 0, out, ids
            except Exception as e:
                return key, False, str(e), []

        with ThreadPoolExecutor(max_workers=4) as pool:
            for key, ok, out, ids in pool.map(_create_toggl, toggl_items):
                toggl_created[key] = {"ok": ok, "output": out, "ids": ids}

    _phase("6c")
    # 6c. Create posthoc Todoist tasks for variable items (parallel)
    # Skipped under --points-only: the caller (split) makes its own posthoc.
    # Also skipped for a "variable" item that already carries a real
    # todoist_task (the past-date-with-preferred_id fast path above): that
    # item references an EXISTING task being closed directly, not a fresh
    # activity that needs a brand-new posthoc record fabricated for it.
    posthoc_results = {}
    variable_items = [] if points_only else [
        r for r in fast if r.step == "variable" and r.todoist_task is None
        and not _is_later_split_part(r)]
    if variable_items:
        today = _daytime.today()

        def _create_posthoc(r):
            domain_label = r.error  # stashed domain label ("0neon" for Step 6b)
            # Each item keeps its OWN target_date (a batch can mix a today
            # variable task with a past-date 0n habit) -- tagging every
            # posthoc task with today's date regardless of the item's actual
            # date defeated the point of recording something for a past date
            # (bug 2026-09-05, alongside the needs_agent fix above).
            item_iso = target_date_iso(r.item.target_date, today)
            content = f"{r.item.name} @posthoc @{item_iso}"
            labels = ["posthoc"]
            if domain_label:
                labels.append(domain_label)
            body = json.dumps({
                "content": content,
                "labels": labels,
                "due_date": item_iso,
            }).encode()
            req = urllib.request.Request(
                f"{TODOIST_BASE}/tasks",
                data=body,
                headers={
                    "Authorization": f"Bearer {TODOIST_TOKEN}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    task = json.loads(resp.read())
                    tid = task["id"]
                    # Immediately close it
                    close_req = urllib.request.Request(
                        f"{TODOIST_BASE}/tasks/{tid}/close",
                        method="POST",
                        headers={"Authorization": f"Bearer {TODOIST_TOKEN}"},
                    )
                    urllib.request.urlopen(close_req, timeout=15)
                    return r.item.name, {"id": tid, "closed": True}
            except Exception as e:
                return r.item.name, {"error": str(e)}

        with ThreadPoolExecutor(max_workers=4) as pool:
            for name, result in pool.map(_create_posthoc, variable_items):
                posthoc_results[name] = result

    _phase("7")
    # 7. Update completed-today (with points for build order enrichment)
    # Synthesized kid-time writes (kid_time_for) carry a CARD's minutes into
    # xk20/xk22's column; they must not mark the habit "xk20" itself done.
    completed_names = [r.item.name for r in fast if not r.kid_time_for]
    completed_points = {}
    for r in fast:
        if r.fen_points or r.fen_extra:
            # Summed, not assigned: a per-block split lists one result per
            # segment under the same name.
            completed_points[r.item.name] = (completed_points.get(r.item.name, 0)
                                             + r.fen_points + sum(p for _, p in r.fen_extra))
    # Points whose 0分/hcbi batch did NOT land are not credited: recording
    # them here made janus show "logged 100" for a write the daemon never
    # received (2026-11-12, "Jon/Sarah connect [100]": Excel write lost in
    # transit, completed-today said 100, 巳 showed 98). Names stay recorded —
    # the Todoist task did close — only the 分 claim is dropped.
    fen_ok = _batch_landed(fen_result)
    hcbi_ok = _batch_landed(hcbi_result)
    uncredited = set(fen_names) if not fen_ok else set()
    if not hcbi_ok:
        uncredited |= {r.item.name for r in fast
                       if _hcbi_domain_col(r.fen_col) or r.item.name.lower() in HCBI_HABITS}
    completed_points = {k: v for k, v in completed_points.items() if k not in uncredited}
    # Record the Todoist id of every task we actually closed, so dtd hides by id
    # (collision-proof) and a completed task can't suppress a different open task
    # sharing its annotation-stripped name.
    completed_ids = completed_id_map(id_to_name, close_results, catch_up_results)
    # Task groups: a paid subtask comes off its parent's remaining [N].
    group_recs = _group_decrements(fast, close_results, defer_results, uncredited,
                                   _daytime.today_iso())
    # Estimate ledger (2026-11-23): one retrospective row per closed task,
    # (N) vs JM's Toggl minutes and [N] vs 分 credited. Background, because
    # the Toggl lookup takes about a second; never fails or slows the close.
    _spawn_estimate_ledger(_ledger_closes(fast, close_results, completed_points))
    # A closed task's agent claim goes with it (2026-10-24): a repeating card
    # keeps its id, so a leftover released/done claim showed on the next day's
    # card as if an agent were still on it.
    try:
        _acs = importlib.util.spec_from_file_location(
            "agent_claims_for_close", Path(__file__).resolve().parent / "agent_claims.py")
        _ac = importlib.util.module_from_spec(_acs)
        _acs.loader.exec_module(_ac)
        # catch_up (an overdue daily habit fast-forwarded) is a close too; a
        # defer only clears the claim, as done_session does (no /clear typed
        # into a thread whose task JM merely rescheduled). 2026-11-14.
        _closed = [str(t) for t, (ok, _e) in close_results.items() if ok] + \
                  [str(t) for t, (ok, _e) in catch_up_results.items() if ok]
        for _tid in _closed:
            try:   # reverse /fin (2026-11-14): the holding session gets its /clear
                _ac.fin_holders(_tid)
            except Exception:
                pass
            try:
                _ac.clear_task(_tid)
            except Exception:
                pass
        for _tid, (_ok, _e) in defer_results.items():
            if _ok:
                try:
                    _ac.clear_task(str(_tid))
                except Exception:
                    pass
    except Exception:
        pass
    # A past-day write is not a TODAY completion: recording it here would
    # hide today's same-named dtd card and block today's real close.
    # A 分 log is not a completion: its note goes in under points_log_key so it
    # cannot hide or block a card of the same name (2026-12-15: "+15 @i9"
    # riding the ibx i9 timer hid the ibx i9 habit card in dtd). Renamed only
    # here; everything above keys on the plain name.
    completed_names, completed_points, _log_points = points_log_records(
        fast, completed_names, completed_points)
    if completed_names and not past_target:
        mc.append_names(completed_names, points=completed_points,
                        ids=completed_ids or None, points_add=_log_points or None)

    _phase("8")
    # 8. Build output (ritual-card entries from step 1b lead the list)
    output = {"results": list(ritual_entries) + dated_entries + d359_met_entries, "agent_needed": []}

    # Pre-image maps for undo (captured by the write scripts themselves)
    pre_0n = parse_pre_lines(on_result.stdout) if on_result and on_result.returncode == 0 else {}

    for r in fast:
        entry = {
            "name": r.item.name,
            "step": r.step,
            "value": r.write_value if r.step == "0n" else None,
            "col": r.col_num,
        }
        if r.item.points_log:
            # What step 7 recorded it as; undo removes this, never the plain
            # name (that is a card's completion).
            entry["completed_key"] = mc.points_log_key(r.item.name)
        # Only attach pre-images when the write script actually captured them
        # (a failed/ERROR script emits no PRE lines — undo must not guess).
        if r.step == "0n" and r.col_num is not None and str(r.col_num) in pre_0n:
            entry["undo"] = {"prev_0n": pre_0n[str(r.col_num)]}
        if r.step == "1n" and r.col_letter:
            entry["col_letter"] = r.col_letter
            entry["week_row"] = week_row_by_col.get(r.col_letter, week_row)
            entry["fen_col"] = r.fen_col
            if r.col_letter in filled_prev_week:
                entry["filled_prev_week"] = filled_prev_week[r.col_letter]
            if r.col_letter in pre_1n:
                entry["undo"] = {"prev_1n_formula": pre_1n[r.col_letter]}
        if id(r) in dated_1n_marks:
            entry["week_mark"] = dated_1n_marks[id(r)]
        if r.item.curly_points and r.item.curly_points > 0:
            entry["curly_q"] = r.item.curly_points
        # Same credits step 5b wrote; undo-fast strips "+pts" or "+mins"
        # from hcbi!<col>. Minutes first, so a points credit wins the key.
        for _hcol, _hamt, _hkind in reversed(_hcbi_item_credits(r)):
            entry["hcbi"] = {"col": _hcol, _hkind: _hamt}
        if r.session_minutes is not None:
            entry["session_value"] = r.session_minutes   # value is the day's total
        if r.is_variable_1n:
            entry["variable_1n"] = True
            entry["variable_value"] = r.variable_value
        if r.todoist_task:
            tid = r.todoist_task["id"]
            if tid in defer_results:
                ok, err = defer_results[tid]
                td_entry = {
                    "id": tid,
                    "content": r.todoist_task["content"],
                    "closed": False,
                    "deferred": r.item.defer_date,
                    "deferred_ok": ok,
                }
                if err:
                    td_entry["error"] = err
            else:
                ok, err = close_results.get(tid, (False, "no_attempt"))
                td_entry = {
                    "id": tid,
                    "content": r.todoist_task["content"],
                    "closed": ok,
                }
                if not ok and err:
                    td_entry["error"] = err
            # Pre-close state for undo: recurring closes advance the due date
            # instead of archiving, so undo needs the original due to restore.
            td_entry["prev_due"] = r.todoist_task.get("due", "")
            td_entry["due_string"] = r.todoist_task.get("due_string", "")
            td_entry["recurring"] = r.todoist_task.get("recurring", False)
            entry["todoist"] = td_entry
            if str(tid) in group_recs:
                entry["group"] = group_recs[str(tid)]   # undo-fast adds it back
        if (r.step == "variable" and r.item.name in posthoc_results
                and not _is_later_split_part(r)):
            entry["posthoc"] = posthoc_results[r.item.name]
        if r.item.split_part:
            # One segment of a per-block split (split_results_by_block).
            entry["split"] = {"part": r.item.split_part[0], "of": r.item.split_part[1],
                              "range": f"{r.item.time_range[0]}-{r.item.time_range[1]}"}
        if r.item.block_override:
            entry["block"] = r.item.block_override
        if r.kid_time_for:
            entry["kid_time_for"] = r.kid_time_for
        if r.fen_col and not _hcbi_domain_col(r.fen_col):
            # A "0n:<header>" route (xk20/xk22) wrote minutes, not 0分 points.
            if not _0n_domain_header(r.fen_col):
                fen_entry = {"col": r.fen_col, "points": r.fen_points}
                if r.item.bonus_points:
                    fen_entry["bonus"] = r.item.bonus_points
                if r.fen_extra:
                    # The split's other columns (undo-fast strips each).
                    fen_entry["extra"] = [{"col": c, "points": p} for c, p in r.fen_extra if p > 0]
                    fen_entry["total"] = r.fen_points + sum(p for _, p in r.fen_extra)
                entry["0fen"] = fen_entry
        elif _hcbi_domain_col(r.fen_col) and any(p > 0 for _, p in r.fen_extra):
            # An hcbi-routed item's extra 0分 columns (the @hcbp #xk87 bonus,
            # XK87_TAG): its own points sit under "hcbi", the extras
            # here so undo-fast strips them and janus counts them.
            _xs = [(c, p) for c, p in r.fen_extra if p > 0]
            entry["0fen"] = {"col": _xs[0][0], "points": _xs[0][1]}
            if len(_xs) > 1:
                entry["0fen"]["extra"] = [{"col": c, "points": p} for c, p in _xs[1:]]
        if r.item.time_range and _toggl_key(r) in toggl_created:
            entry["toggl"] = toggl_created[_toggl_key(r)]
        if r.item.name in night_hcmc_results:
            entry["night_hcmc_toggl"] = night_hcmc_results[r.item.name]
        output["results"].append(entry)
        _note_entry_points(output, entry, toggl_stop,
                           target_date_iso(r.item.target_date, _daytime.today()),
                           companion_of=r.item.tag_companion_of)
        _note_task_entry(entry, r, toggl_stop)
        if not (points_only or past_target or no_credit):
            _note_open_credit(output, entry, r,
                              target_date_iso(r.item.target_date, _daytime.today()), toggl_stop)

    for r in threshold_skipped:
        entry = {"name": r.item.name, "step": "skipped", "reason": r.error}
        nxt = (None if points_only or past_target else
               skip_threshold_zero(r, task_id_override
                                   if len(threshold_skipped) == 1 else None))
        if nxt:
            entry["skipped_to"] = nxt
            print(f"  ⏭ {r.item.name}: 0m, skipped to next occurrence {nxt}",
                  file=sys.stderr)
        else:
            print(f"  ⏸ {r.error}", file=sys.stderr)
        output["results"].append(entry)

    for r in refused:
        print(f"  ✋ {r.error}", file=sys.stderr)
        output["results"].append({"name": r.item.name, "step": "refused",
                                  "reason": r.error})

    for r in agent_needed:
        output["agent_needed"].append({
            "name": r.item.name,
            "raw": r.item.raw,
            "reason": r.error,
            # target_date was already resolved (incl. a trailing "yesterday"/
            # M-D on the original command) at parse time -- surface it here
            # too, or an agent picking up this deferred item has nothing but
            # `raw` (the date token is already stripped out of it) to go on
            # and can silently default to today (bug found 2026-08-17: a
            # 5-item /did with a trailing "yesterday" deferred 4 items to
            # Step 5/6 with no date field at all in this payload).
            "target_date": r.item.target_date,
        })

    if future_skipped:
        output["future_skipped"] = future_skipped
        # Also emit to stderr so dtd/callers see the warning
        for fs in future_skipped:
            warn = fs.get("warning", "future")
            print(f"⚠ SKIPPED: \"{fs['name']}\" — {warn} (due {fs['due']}, not closing Todoist)",
                  file=sys.stderr)

    if toggl_stop:
        output["toggl_stopped"] = toggl_stop

    if one_n_result:
        output["1n_write"] = {
            "ok": one_n_result.returncode == 0,
            "output": one_n_result.stdout.strip(),
        }
        if queued_1n_rids:
            output["1n_write"]["queued"] = queued_1n_rids
        if one_n_result.returncode != 0:
            output["1n_write"]["error"] = one_n_result.stderr.strip() or f"ix-osa exit {one_n_result.returncode}"
    if one_n_fen_result:
        output["1n_0fen_write"] = {
            "ok": one_n_fen_result.returncode == 0,
            "output": one_n_fen_result.stdout.strip(),
        }
        if _queued_rid(one_n_fen_result):
            output["1n_0fen_write"]["queued"] = _queued_rid(one_n_fen_result)
        if one_n_fen_result.returncode != 0:
            output["1n_0fen_write"]["error"] = one_n_fen_result.stderr.strip() or f"ix-osa exit {one_n_fen_result.returncode}"

    _close_fails = _retryable_close_failures(fast, close_results)
    if _close_fails:
        # A *_write block with ok False makes the run exit 2 (_write_failures),
        # which is what puts the item on dtd's retry queue.
        output["todoist_close_write"] = {
            "ok": False,
            "error": "; ".join(f"{n} ({t}): {e}" for n, t, e in _close_fails),
            "ids": [t for _n, t, _e in _close_fails],
        }

    if on_result:
        on_verr = (verify_0n_output(on_result.stdout, on_writes)
                   if on_result.returncode == 0 and not _queued_rid(on_result) else None)
        output["0n_write"] = {
            "ok": on_result.returncode == 0 and on_verr is None,
            "output": on_result.stdout.strip(),
        }
        if _queued_rid(on_result):
            output["0n_write"]["queued"] = _queued_rid(on_result)
        if on_result.returncode != 0:
            output["0n_write"]["error"] = on_result.stderr.strip() or f"ix-osa exit {on_result.returncode}"
        elif on_verr:
            output["0n_write"]["error"] = on_verr
    if fen_result:
        output["0fen_write"] = {
            "ok": fen_ok,
            "output": fen_result.stdout.strip(),
        }
        if _queued_rid(fen_result):
            output["0fen_write"]["queued"] = _queued_rid(fen_result)
        if not fen_ok:
            output["0fen_write"]["error"] = (fen_result.stderr.strip() or fen_result.stdout.strip()
                                             or f"ix-osa exit {fen_result.returncode}")
    if hcbi_result:
        output["hcbi_write"] = {
            "ok": hcbi_ok,
            "output": hcbi_result.stdout.strip(),
        }
        if _queued_rid(hcbi_result):
            output["hcbi_write"]["queued"] = _queued_rid(hcbi_result)
        if not hcbi_ok:
            output["hcbi_write"]["error"] = (hcbi_result.stderr.strip() or hcbi_result.stdout.strip()
                                             or f"ix-osa exit {hcbi_result.returncode}")

    # Fire-and-forget: invalidate personal-dashboard's 300s API cache so the
    # neon-fed cache cards (其他人, ص, o314, 冥想, hcbp, hcbc, xk88) reflect
    # this write on the next render instead of up to 5 minutes later.
    wrote_neon = any(
        r is not None and r.returncode == 0
        for r in (on_result, fen_result, one_n_result, one_n_fen_result, hcbi_result)
    )
    if wrote_neon:
        try:
            subprocess.Popen(
                ["curl", "-fsS", "-X", "POST", "--max-time", "2",
                 "http://ix:5558/api/refresh"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
            )
        except Exception:
            pass

    # Fire-and-forget: stamp 0n!AG (all colors) the moment a same-day habit
    # write crosses the handicap threshold (tools/allcolors, JM 2026-11-03),
    # and 0n!AF (N color) once 0t and 0l are both done (JM 2026-11-06).
    if not past_target and any(
        r is not None and r.returncode == 0 for r in (on_result, one_n_result)
    ):
        try:
            with open("/tmp/allcolors-live.log", "a") as _aclog:
                subprocess.Popen(
                    [sys.executable,
                     str(Path(__file__).resolve().parents[1] / "allcolors" / "allcolors.py"),
                     "--live"],
                    stdout=_aclog, stderr=_aclog, start_new_session=True,
                    stdin=subprocess.DEVNULL,
                )
        except Exception:
            pass

    # Fire-and-forget: closing today's 0t from ANY client (dtd, janus, CLI)
    # runs the full 0t pass (睡觉 to 0n D, sleep dock, kid time, checksum)
    # through bin/run_0t.sh on Ix (JM 2026-11-30: 0t closed at 13:15, 睡觉 left
    # blank; dtd.sh's own hook covered only dtd and ran unlocked on Straylight).
    # Always on Ix: one shlock, one log (~/.cache/0t), and its claude -p
    # fallback never runs on Straylight. Not before 05:00, so a half-slept
    # night is never written as final. 0t-fast's own did-fast call sets
    # DIDFAST_FROM_0T, which keeps this from recursing.
    _today_d = _daytime.today()
    if (target_date == f"{_today_d.month}/{_today_d.day}"
            and os.environ.get("DIDFAST_FROM_0T") != "1"
            and _daytime.local_now().hour >= 5
            and on_result is not None and on_result.returncode == 0
            and any(r.step == "0n" and r.item.name.lower() == "0t" for r in fast)):
        # ZEROT_ALREADY_CLOSED: this run just closed 0t; 0t-fast must not close
        # it again from Ix's not-yet-synced completed-today (bug 2026-12-02).
        _run0t = "ZEROT_ALREADY_CLOSED=1 nohup $HOME/bin/run_0t.sh >/dev/null 2>&1 &"
        try:
            subprocess.Popen(
                ["bash", "-c", _run0t] if neon_excel.IS_IX else
                ["ssh", "-o", "ConnectTimeout=20", "-o", "BatchMode=yes", "ix", _run0t],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, stdin=subprocess.DEVNULL,
            )
            output["run_0t"] = "spawned on ix"
        except Exception as e:  # noqa: BLE001 -- the 14:00 cron is the backstop
            output["run_0t"] = f"spawn failed: {e}"

    # Fire-and-forget: 1st hci photo proof (JM 2026-11-09). When today's
    # `1st hci` 0neon card actually closed in this run, check Photos for a
    # selfie in the last 2h and dock -5 on 0分!个 if there is none
    # (tools/hci/selfie_check.py; it logs to ~/.local/state/jm/1st-hci-selfie.jsonl
    # and never docks when the library has no recent assets to judge from).
    # Gated on target_date == today, not past_target: `/did 1st hci yesterday`
    # still closes today's recurring card, and must not dock today.
    _today_md = f"{_daytime.today().month}/{_daytime.today().day}"
    if target_date == _today_md:
        for r in fast:
            td = r.todoist_task or {}
            if (r.step == "todoist"
                    and td.get("content", "").lower().startswith(("大洗", "1st hci"))
                    and close_results.get(td.get("id"), (False, None))[0]):
                try:
                    with open("/tmp/1st-hci-selfie.log", "a") as _sl:
                        subprocess.Popen(
                            [sys.executable,
                             str(Path(__file__).resolve().parents[1] / "hci" / "selfie_check.py"),
                             "--apply"],
                            stdout=_sl, stderr=_sl, start_new_session=True,
                            stdin=subprocess.DEVNULL,
                        )
                except Exception:
                    pass
                break

    _emit(output)
    failed = _write_failures(output)
    # A dated card whose backfill failed in a MIXED batch must fail the run too
    # (the dated-only return above already exits 1); else dtd logs it as done.
    failed += [str(e.get("error")) for e in dated_entries if e.get("error")]
    if not failed:
        _record_entry_points(output)
    if failed:
        # A completion whose Excel write did not land is a failed completion:
        # exit nonzero so dtd's worker queues the item for its idle-tick retry
        # (rc 0 made it log "✓ … → 0n" and move on, 2026-10-17) and so a skill
        # that redirects did-fast's output can still see something went wrong.
        print("did-fast: " + "; ".join(failed), file=sys.stderr)
        sys.exit(2)


def _entry_point_id(entry: dict, toggl_stop: Optional[dict]) -> Optional[str]:
    """The Toggl entry a result's 分 belong to: the one did-fast created for
    its range, else the timer it just stopped for this name."""
    toggl = entry.get("toggl") or {}
    if toggl.get("ok") and toggl.get("ids"):
        return str(toggl["ids"][0])
    if (toggl_stop and toggl_stop.get("stopped") and toggl_stop.get("id")
            and _timer_key(toggl_stop.get("description", "")) == _timer_key(entry.get("name", ""))):
        return str(toggl_stop["id"])
    return None


def _note_entry_points(output: dict, entry: dict, toggl_stop: Optional[dict], day_iso: str,
                       companion_of: Optional[str] = None) -> None:
    """output["entry_points"] = {day: {entry id: 分}}; undo-fast reads it back
    from the journal. Zero stays out: a sheet-priced habit reports no points
    here and its clients price it from the minutes.

    A tag companion ("业写" earned by "data org v2 proposal #业写") has no
    entry of its own: its 分 go on the tagged task's entry (bug 2026-12-01:
    the +68 业写 never showed on the data org entry, which got only its 45)."""
    try:
        from janus_done import did_points
        pts, eid = did_points(entry), _entry_point_id(entry, toggl_stop)
        if companion_of:
            parent = next((e for e in output.get("results", [])
                           if e.get("name") == companion_of), {"name": companion_of})
            eid = _entry_point_id(parent, toggl_stop)
        if pts > 0 and eid and entry.get("step") not in ("refused", "skipped"):
            day = output.setdefault("entry_points", {}).setdefault(day_iso, {})
            day[eid] = day.get(eid, 0) + pts
    except Exception:  # noqa: BLE001 -- a record must not cost the completion
        pass


def _card_points(content: str) -> int:
    """A card's [N]. A fixed 1n+ card credits a sheet reference, so did-fast
    holds no number for it; its [N] matches 1n+ row 5."""
    m = re.search(r"\[(\d+)\]", content or "")
    return int(m.group(1)) if m else 0


def _credit_until(labels: list, day: date) -> date:
    """A weekly card's credit lasts to the Saturday its fiscal week ends, a
    daily task's to the end of the day: next cycle's session is a new one."""
    return day + timedelta(days=(5 - day.weekday()) % 7) if "1neon" in labels else day


def _note_open_credit(output: dict, entry: dict, r, day_iso: str,
                      toggl_stop: Optional[dict]) -> None:
    """A fixed-value task closed with no entry: output["unlinked"], so a
    post-hoc entry of that name can take its 分 and undo-fast can void it."""
    try:
        from janus_done import did_points
        td = entry.get("todoist") or {}
        fixed = entry.get("step") == "todoist" or (entry.get("step") == "1n"
                                                   and not entry.get("variable_1n"))
        if not (fixed and td.get("closed") and td.get("id") and not r.item.time_range
                and not _entry_point_id(entry, toggl_stop)):
            return
        pts = did_points(entry) or _card_points(td.get("content"))
        if pts > 0:
            name = r.item.name
            output.setdefault("unlinked", []).append({
                "id": f"{td['id']}@{day_iso}", "names": [name, td.get("content", ""),
                                                         ONENEON_ALIASES.get(name.lower(), name)],
                "pts": pts, "day": day_iso,
                "until": _credit_until((r.todoist_task or {}).get("labels") or [],
                                       date.fromisoformat(day_iso)).isoformat()})
    except Exception:  # noqa: BLE001 -- a record must not cost the completion
        pass


_TASK_ENTRIES: list = []   # (task id, entry id) pairs, recorded once the writes landed


def _note_task_entry(entry: dict, r, toggl_stop: Optional[dict]) -> None:
    """The entry this result's task was worked in (the range did-fast created,
    or the timer it stopped for this name): lib/task_entries keeps the link."""
    try:
        if entry.get("step") in ("refused", "skipped") or r.item.tag_companion_of:
            return
        tid = (entry.get("todoist") or {}).get("id") or (r.todoist_task or {}).get("id")
        eid = _entry_point_id(entry, toggl_stop)
        if tid and eid:
            _TASK_ENTRIES.append((str(tid), str(eid)))
    except Exception:  # noqa: BLE001 -- a record must not cost the completion
        pass


def _record_entry_points(output: dict) -> None:
    try:
        import task_entries
        for tid, eid in _TASK_ENTRIES:
            task_entries.record(tid, eid, "did-fast")
    except Exception:  # noqa: BLE001
        pass
    try:
        import entry_points
        for day, pts in (output.get("entry_points") or {}).items():
            entry_points.record(day, pts, "did-fast")
        for c in output.get("unlinked") or []:
            entry_points.record_credit(c["id"], c["names"], c["pts"], c["day"], c["until"], "did-fast")
    except Exception:  # noqa: BLE001
        pass


def _write_failures(output: dict) -> list[str]:
    """'<key>: <error>' for every *_write block in the result whose ok is False."""
    out = []
    for k, v in output.items():
        if k.endswith("_write") and isinstance(v, dict) and v.get("ok") is False:
            out.append(f"{k}: {v.get('error') or 'failed'}")
    return out


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("--refresh") and sys.argv[1] != "--ritual":
        _redirect_stdout_to_stderr()
    main()
