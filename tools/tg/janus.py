#!/usr/bin/env python3
"""janus — narrow Toggl + Calendar TUI.

Sits next to dtd in the right half of a terminal. Three jobs:
  1. Switch / stop the running Toggl entry (press `c`, type as if /tg)
  2. Show ±2h around now in 15-min detail (Toggl past + gcal future)
  3. Show rest-of-day overview (morning = Toggl, evening = gcal)

Keys: c=change  s=stop  r=refresh  j/k=scroll detail  ^_/^= prev/next day  q=quit
"""
from __future__ import annotations

import asyncio
import datetime as dt
import socket
import difflib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

# Toggl API import
sys.path.insert(0, str(Path("~/i446-monorepo").expanduser()))
os.environ.setdefault("TOGGL_WORKSPACE_ID", "2092616")

# Load Toggl API key from claude.json (mirrors toggl_cli behaviour)
if not os.environ.get("TOGGL_API_KEY"):
    try:
        import json
        cj = json.loads(Path("~/.claude.json").expanduser().read_text())
        os.environ["TOGGL_API_KEY"] = (
            cj.get("mcpServers", {})
              .get("toggl_server", {})
              .get("env", {})
              .get("TOGGL_API_KEY", "")
        )
    except Exception:
        pass

from mcp.toggl_server import toggl_api  # noqa: E402
from mcp.toggl_server import throttle as toggl_throttle  # noqa: E402
from mcp.toggl_server.config import PROJECT_NAMES  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

from prompt_toolkit import Application  # noqa: E402
from prompt_toolkit.output import ColorDepth  # noqa: E402
from prompt_toolkit.buffer import Buffer  # noqa: E402
from prompt_toolkit.document import Document  # noqa: E402
from prompt_toolkit.filters import Condition  # noqa: E402
from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES  # noqa: E402
from prompt_toolkit.key_binding import KeyBindings  # noqa: E402
from prompt_toolkit.keys import Keys  # noqa: E402
from prompt_toolkit.layout import Layout, Window, HSplit  # noqa: E402
from prompt_toolkit.layout.controls import FormattedTextControl, BufferControl  # noqa: E402
from prompt_toolkit.layout.dimension import Dimension  # noqa: E402
from prompt_toolkit.styles import Style  # noqa: E402
from prompt_toolkit.mouse_events import MouseEventType  # noqa: E402

# Usage events in dtd's TSV format (janus_events.py). did-fast / tg-fast run as
# children inherit JMSOURCE_VIA, so the source ledger credits janus, not did-fast.
os.environ.setdefault("JMSOURCE_VIA", "janus")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import janus_events as JE  # noqa: E402
from prompt_toolkit.application.current import get_app  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path("~/i446-monorepo/lib").expanduser()))
import gcal_client  # noqa: E402
from neon import excel as neon_excel  # noqa: E402
import habit_strip as _hs  # noqa: E402  weekly nutrition-bar math, shared with mobile.py
from neon.rates import meeting_points, speedy_meeting_points  # noqa: E402  meetings: calendar length, 25m→30 / 50m→60
import entry_points  # noqa: E402  分 per entry, shared across clients and hosts
import janus_done  # noqa: E402  /done points paths, shared with mobile.py
import stale_cuts  # noqa: E402  entries auto-sleep ended, not the user (2026-12-14)
import meeting_autolog_ledger  # noqa: E402  auto-logged meetings (^X refunds)
import fen_split  # noqa: E402  "[N] @code [N] @code" totals, shared with mobile.py
import time_shorthand  # noqa: E402  "835-" running-entry grammar, shared with tg-fast
import neon_hand_edit  # noqa: E402  "set SHEET!COL VALUE [M/D]", shared with mobile.py
import outlook_client  # noqa: E402
from blocks import is_future_block, BLOCK_SCHEDULE  # noqa: E402  shared future-block gate
import daytime  # noqa: E402  shared "now"/"today" resolution — see lib/daytime.py

# Haiku short names for long calendar event titles: lib/event_shorts.py, the
# one implementation shared with the phone/web server (2026-11-12, JM: "this
# should happen serverside so it's common across CLI and iOS"). Optional:
# janus must still boot if lib/state_paths is broken.
try:
    import event_shorts  # noqa: E402
except Exception:
    event_shorts = None

def _tz() -> ZoneInfo:
    """The active timezone for every 'now'/'today' computation in this file.
    Live call, not a cached constant — see lib/daytime.py. Resolves to an
    explicit /travel override if one is active, else the OS's own local
    zone (so the tool follows wherever the laptop physically is, the common
    case), never a hardcoded home zone."""
    return daytime.active_zone()


def __getattr__(name):
    # PEP 562 module __getattr__: `janus.TZ` used to be a constant frozen at
    # import (ZoneInfo("America/Los_Angeles")). Tests and any external
    # caller that still reach for `.TZ` get the same live-resolved zone as
    # every internal `_tz()` call, instead of a stale/wrong hardcoded one.
    if name == "TZ":
        return daytime.active_zone()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


TG_FAST = str(Path("~/i446-monorepo/tools/tg/tg-fast.py").expanduser())
DID_FAST = str(Path("~/i446-monorepo/tools/did/did-fast.py").expanduser())
UNDO_FAST = str(Path("~/i446-monorepo/tools/did/undo-fast.py").expanduser())
SALAT_FAST = str(Path("~/i446-monorepo/tools/did/salat-fast.py").expanduser())
ATE_DIR = Path("~/i446-monorepo/tools/ate").expanduser()  # /out /caf /hiit scripts
# Layout widths track the actual pane. janus is the narrow companion to dtd:
# on a tty we measure the real column count so a wider 1/8-XDR pane shows fuller
# descriptions (and a narrower one never overflows the pane — the old fixed 50
# could), capped so it stays narrow. Off-tty (pytest, pipes) we keep the legacy
# fixed values so the layout-snapshot tests stay deterministic.
def _pane_cols() -> int:
    try:
        if sys.stdout.isatty():
            return shutil.get_terminal_size().columns
    except Exception:
        pass
    return 0

def _apply_width(cols: int) -> None:
    global WIDTH_HINT, DESC_MAX, EVENT_SHORT_COLS
    if cols >= 40:
        WIDTH_HINT = min(cols - 1, 64)      # fill the pane; cap keeps it narrow
        DESC_MAX = max(24, WIDTH_HINT - 16)  # descriptions scale with available width
        EVENT_SHORT_COLS = max(33, WIDTH_HINT - 8)  # Haiku-shorten only titles wider than this
    else:
        WIDTH_HINT = 50  # informs collapse logic, not strict
        DESC_MAX = 24    # max display width for task/event descriptions
        EVENT_SHORT_COLS = 33  # event titles wider than this get a Haiku short name


_cols = _pane_cols()
_apply_width(_cols)


def _sync_width() -> None:
    """Re-size the layout to the live pane before each repaint. WIDTH_HINT used
    to be fixed at startup, so a pane narrowed after launch kept the old width
    and every right-edge number — the block 分 — was clipped off-screen (bug
    2026-10-28: "I don't see block points in Janus": a 50-col layout in a
    45-col pane showed `7 1` for `7 133分`). Headless (tests) keeps its width."""
    global _cols
    cols = _pane_cols()
    if cols and cols != _cols:
        _cols = cols
        _apply_width(cols)
GAP_MIN = 5  # untracked minutes in a past block before the gap earns a row
BLOCK_VIEW_GAP_MIN = 2  # same, on the ^G block view
NO_TIMER_FLASH_DELAY = 15  # s with no running timer before the idle nag starts
# flashing (user request 2026-08-11: switching tasks always has a beat of no
# timer running between stop and the next start, and the whole-screen invert
# firing instantly during that beat felt like the UI panicking over a normal
# transition rather than an actual "you forgot to start a timer" nag).
# Sidecar shared with mobile.py on the same host (lib/state_paths.EVENT_SHORTNAMES);
# the old ~/.cache/janus/event-shortnames.json held task-prompt shorts and is abandoned.
EVENT_SHORTS = event_shorts.PATH if event_shorts else Path("~/.local/state/jm/event-shortnames.json").expanduser()
# Earthly branch blocks (name, start_hour, end_hour inclusive). Local table:
# carries end-hours and the 子 sleep block for layout. Canonical start schedule
# + the future-block gate live in lib/blocks.py (is_future_block).
BLOCKS = [
    ("卯", 4, 5),
    ("辰", 6, 7),
    ("巳", 8, 9),
    ("午", 10, 11),
    ("未", 12, 13),
    ("申", 14, 15),
    ("酉", 16, 17),
    ("戌", 18, 19),
    ("亥", 20, 21),
    ("子", 22, 23),
]


def hour_to_block(h: int) -> tuple[str, int, int] | None:
    """Return (name, start_hour, end_hour) for the block containing hour h."""
    for name, sh, eh in BLOCKS:
        if sh <= h <= eh:
            return name, sh, eh
    return None


def _same_block(a: dt.datetime, b: dt.datetime) -> bool:
    """True when `a` and `b` fall in the same Earthly-Branch block.

    Used to gate the same-desc entry merge in render_morning/
    _current_block_lines: without this, two genuinely separate Toggl entries
    with the same desc (e.g. two distinct xk22 kid-time sessions, one ending
    right before a block boundary and the next starting right after it) get
    glued into a single span whose block attribution is decided by the
    EARLIER entry's hour alone — so the later entry's own block loses it
    entirely (not picked as "started here", not caught by the spill-clip
    logic either, since neither raw entry individually straddles the
    boundary). Bug 2026-08-11: "at the 辰/巳 boundary, janus should be
    showing the xk22 time entry... not sure why it's not" — a 07:50-07:59
    xk22 entry and a 08:00-08:29 xk22 entry merged into one 辰-attributed
    span, and 巳's real 29-minute entry never rendered anywhere."""
    return hour_to_block(a.hour) == hour_to_block(b.hour)


def prev_block(h: int) -> tuple[str, int, int] | None:
    """Return the block before the one containing hour h."""
    for i, (name, sh, eh) in enumerate(BLOCKS):
        if sh <= h <= eh:
            return BLOCKS[i - 1] if i > 0 else None
    return None


def next_block(h: int) -> tuple[str, int, int] | None:
    """Return the block after the one containing hour h."""
    for i, (name, sh, eh) in enumerate(BLOCKS):
        if sh <= h <= eh:
            if i + 1 < len(BLOCKS):
                return BLOCKS[i + 1]
            return None
    # Before first block or after last: return first/None
    if h < BLOCKS[0][1]:
        return BLOCKS[0]
    return None
SLOT_MIN = 15
DETAIL_MIN = 5      # focus band: entries shorter than this are absorbed (no row)
DETAIL_ROWS = 8     # old detail band (dormant, kept for its tests): target rows per block
FOCUS_ROWS = 8      # current+next block compact cards: body rows (vs. 3 elsewhere)
TOGGL_MIN_INTERVAL = 20   # s — coalesce bursty non-forced fetch_today calls
RATE_LIMIT_COOLDOWN = 60  # s — back off all Toggl reads after a 402

# Staleness self-check: a long-lived janus keeps running the code it loaded at
# launch, so a shipped fix is invisible until restart — which has repeatedly
# masked fixes (stuck 4227 block points, old residual reconstruction, …). Capture
# the source mtime at import; render_header warns when the file on disk is newer.
try:
    _SRC = Path(__file__).resolve()
    _SRC_MTIME = _SRC.stat().st_mtime
except (OSError, NameError):
    _SRC, _SRC_MTIME = None, 0.0
_stale_state = {"checked": 0.0, "stale": False}


def _code_is_stale(now=None) -> bool:
    """True when janus.py on disk is newer than this running process loaded.
    Cached ~5s so the 0.1s repaint doesn't stat the file every frame."""
    if _SRC is None:
        return False
    t = now if now is not None else time.monotonic()
    if t - _stale_state["checked"] > 5.0:
        _stale_state["checked"] = t
        try:
            _stale_state["stale"] = (_SRC.stat().st_mtime > _SRC_MTIME + 1.0
                                     or _module_is_stale())
        except OSError:
            _stale_state["stale"] = False
    return _stale_state["stale"]


# The modules janus imports from the monorepo (neon_tabs, neon_grid, lib/…)
# count too (bug 2026-12-06: the hcb tab's "Thursday is K" fix lived in
# neon_tabs.py; janus.py never changed, so a janus started the day before
# kept showing "Th"). Each file's mtime is taken the first time it is seen
# and compared on later checks.
_MONO_ROOT = str(Path(__file__).resolve().parents[2]) if "__file__" in globals() else ""
_MOD_MTIMES: dict = {}


def _module_is_stale() -> bool:
    if not _MONO_ROOT:
        return False
    for mod in list(sys.modules.values()):
        f = getattr(mod, "__file__", None) or ""
        if not f.endswith(".py"):
            continue
        try:
            rf = str(Path(f).resolve())
            if not rf.startswith(_MONO_ROOT):
                continue
            m = os.stat(rf).st_mtime
        except OSError:
            continue
        first = _MOD_MTIMES.setdefault(rf, m)
        if m > first + 1.0:
            return True
    return False


# Idle self-restart (2026-09-29). The red "⚠ RESTART" header above was the
# whole mechanism, and it kept being missed: the placeholder-prefill fix
# shipped 2026-09-28 sat on disk for a day while the running janus (started
# 09-27) showed the old behaviour ("I thought I added code yesterday").
# So once the file has been newer for STALE_RESTART_SETTLE_S (long enough
# for a Syncthing delivery or an editor save to settle) AND the UI is idle
# (nothing typed, no edit/split armed, nothing selected, no recording in
# flight), the app exits cleanly and re-execs itself. State that matters
# survives on disk: the PID file is re-asserted, a live d357 recording is
# re-adopted, the day cache is re-read. Nothing is lost that a manual
# restart wouldn't also drop.
_RESTART = {"want": False, "stale_since": 0.0, "sel": None}
STALE_RESTART_SETTLE_S = 15.0
STALE_RESTART_POLL_S = 5
# A row selection blocks the restart only while it is FRESH. Tab-selecting a
# row and walking away is common (2026-09-29: a stale janus sat for 10+
# minutes with the red header up, empty input, no edit armed — the only
# thing holding it was a forgotten selection), and losing a selection that
# nobody has touched for this long costs nothing.
STALE_RESTART_SEL_IDLE_S = 120.0


def _should_self_restart(stale: bool, now: float, *, input_text: str,
                         edit_target, split_target, event_sel, recording,
                         state: dict | None = None) -> bool:
    """Pure decision: restart only after `stale` has held for the settle
    window and the UI is idle. Resets the settle clock whenever the code
    stops reading as stale (a restart already happened, or the mtime
    guard was a false alarm)."""
    st = _RESTART if state is None else state
    # Track how long the CURRENT selection has been sitting unchanged; a
    # selection that changes restarts its own clock.
    prev = st.get("sel")
    if event_sel is None:
        st["sel"] = None
    elif prev is None or prev[0] != event_sel:
        st["sel"] = (event_sel, now)
    if not stale:
        st["stale_since"] = 0.0
        return False
    if not st["stale_since"]:
        st["stale_since"] = now
        return False
    if now - st["stale_since"] < STALE_RESTART_SETTLE_S:
        return False
    if input_text or edit_target is not None or split_target is not None or recording:
        return False
    if st["sel"] is not None and now - st["sel"][1] < STALE_RESTART_SEL_IDLE_S:
        return False
    return True


async def ticker_skill_results(app):
    """Flash what a headless /-1t (janus_skill.HEADLESS) reported when it
    finished: run-skill.sh appends one line to a synced events file."""
    janus_skill.new_results()  # baseline: never replay earlier runs
    while True:
        await asyncio.sleep(10)
        for msg in await asyncio.to_thread(janus_skill.new_results):
            flash(msg, 12.0)
            app.invalidate()


async def ticker_self_restart(app):
    while True:
        await asyncio.sleep(STALE_RESTART_POLL_S)
        janus_done.zhongwen_sweep()  # an unanswered 中文 "which kid?" becomes its new-notes line
        if _should_self_restart(_code_is_stale(), time.monotonic(),
                                input_text=input_buffer.text,
                                edit_target=STATE.edit_target,
                                split_target=STATE.split_target,
                                event_sel=STATE.event_sel,
                                recording=STATE.recording):
            _RESTART["want"] = True
            app.exit()  # run_async() returns → __main__ re-execs (terminal restored first)
            return
BUILD_ORDER = Path.home() / "vault/g245/5e-1/build-order.md"
BLOCK_EMOJIS = ["☀️", "📧", "🎯", "⏱️", "✅", "😈"]

# Ritual emoji → -1₦ points, from the canonical config (fallback matches its
# 2026-07 values). 😈 is the auto-card marker, not a ritual — never scores.
_RITUAL_PTS_FALLBACK = {"☀️": 1, "📧": 3, "🎯": 3, "⏱️": 3, "✅": 3}
try:
    _rj = json.loads((Path.home() / "i446-monorepo/config/block-rituals.json").read_text())
    RITUAL_PTS = {r["emoji"]: r["points"] for r in _rj["rituals"]}
except Exception:
    RITUAL_PTS = dict(_RITUAL_PTS_FALLBACK)


def _ritual_pts_label(emojis: str) -> str:
    """Block-header -1₦ score: sum of the stamped rituals' points, as a BARE
    number (``7``, ``13`` = all five) — the ₦ glyph was dropped because it
    costs a character (user request 2026-07-21); the red-on-white chip style
    (NEON_PTS_STYLE) is what marks it as the -1n score now. Replaces the raw
    emoji string in headers (user request 2026-07-20). Empty when nothing
    scored, so an unstamped header stays bare like before."""
    pts = sum(p for e, p in RITUAL_PTS.items() if e in emojis)
    return f"{pts}" if pts else ""

# Project code lookup (id -> code) using inverse of PROJECT_MAP if present
PROJECT_CODE = {}
try:
    from mcp.toggl_server.config import PROJECT_MAP  # type: ignore
    from mcp.toggl_server.config import SUBPROJECTS, split_subproject  # type: ignore
    PROJECT_CODE = {v: k for k, v in PROJECT_MAP.items()}
except Exception:
    pass

# Neon palette → vault/i447/neon-color-pallette.md
PROJECT_COLORS = {
    "g245": "#00e676",   # Matrix
    "h335": "#00e676",   # Matrix, same as g245 (JM 2026-10-26; credits 个 in neon)
    "epcn": "#00bfa5",   # Miami Vice
    "s897": "#1b5e20",   # Emerald Shadow
    "hcmc2": "#ffd600",  # Lightning
    "xk87": "#fd6c1d",   # Tangerine Dream
    "xk88": "#e65100",   # Molten
    "hci":  "#63ede0",   # Vaporwave
    "i9":   "#2979ff",   # Electric Blue
    "n156": "#1249b4",   # Sapphire
    "hcmc": "#0d3b66",   # Deep Sea
    "m5x2": "#d50032",   # Crimson
    "m828": "#9b0023",   # Velvet (darker than m5x2's Crimson, user request 2026-08-07)
    "hcb":  "#f81d78",   # Bubblegum Shock
    "hcbp": "#ff4081",   # Flamingo
    "infra":"#9e9e9e",   # Concrete
    "i444": "#616161",   # Graphite
    "i447": "#a89c8a",   # Shadow (lightened from #303030 for readability on dark)
    "睡觉": "#666666",    # Abyss (lightened from #0a0a0a)
    "hcm":  "#aa00ff",   # Purple Haze (no map entry; reasonable fit for hcm parent)
    "hcmp": "#7c4dff",   # Lavender Lightning
    "hcmr": "#bda6ff",   # Weak-sauce Purple
    "家":   "#00b8d4",    # Pool Party (family)
}

# Today's 分 by domain (0分 P:Y), third line of the habit strip (user
# request 2026-09-17: "a row ... below the row showing hcb points, that
# shows points by category for today", styled like the sheet's own colored
# row). Order and fills follow the sheet's column order; 社 covers s897+家.
DOMAIN_PTS_ROW = [
    ("-1₦", "#b3261e"), ("0g", "#424242"), ("i9", PROJECT_COLORS["i9"]),
    ("m5", PROJECT_COLORS["m5x2"]), ("个", PROJECT_COLORS["g245"]),
    ("媒", PROJECT_COLORS["hcmc"]), ("思", PROJECT_COLORS["hcm"]),
    ("hcb", PROJECT_COLORS["hcb"]), ("xk", PROJECT_COLORS["xk87"]),
    ("社", PROJECT_COLORS["s897"]),
]

# Value-tag (-1/-2/-3 media-minute tiers) chip colors — fixed neon-palette
# backgrounds, independent of PROJECT_COLORS (user request 2026-08-10).
# White text throughout, same chip language as NEON_PTS_STYLE.
VALUE_TAG_COLORS = {
    "-1": "#00bfa5",  # Miami Vice (teal)
    "-2": "#2979ff",  # Electric Blue
    "-3": "#0d3b66",  # Deep Sea (dark blue)
}

# Daily Dozen (hcbi sheet, Q<n> summary rows) → chip color. User-specified
# 2026-08-07, logical food-association mapping over vault/i447/
# neon-color-pallette.md swatches (reusing already-assigned domain colors
# where they're the best visual fit, same precedent as HABIT_YTD_COLORS
# below reusing hcmp's/qz12's hues for an unrelated display context — a
# swatch's "owner" domain doesn't leak into a different line's meaning).
# Order matches the hcbi sheet's E:O header order (bn,br,fr,cr,gr,vg,fx,g,
# nt,sp,wtr) — the row/row+1 alternating-column read in fetch_habits_today
# reassembles them back into this single logical order.
DAILY_DOZEN_COLORS = {
    "bn":  "#880e4f",  # Plum — beans (dark red/maroon)
    "br":  "#ff1744",  # Hot Rod — berries (bright red)
    "fr":  "#ff4136",  # Ferrari — fruit (red)
    "cr":  "#1b5e20",  # Emerald Shadow — cruciferous (dark green)
    "gr":  "#00e676",  # Matrix — greens (green)
    "vg":  "#ff6d00",  # Lava — other vegetables (orange)
    "fx":  "#fec4a4",  # Tangerine Weak-sauce — flax (cream)
    "g":   "#ffd600",  # Lightning — grains (gold)
    "nt":  "#8b3a00",  # Rust — nuts/seeds (brown)
    "sp":  "#e65100",  # Molten — spices (dark orange)
    "wtr": "#2979ff",  # Electric Blue — water (blue)
}
DAILY_DOZEN_ORDER = ["bn", "br", "fr", "cr", "gr", "vg", "fx", "g", "nt", "sp", "wtr"]
# hcbi columns X (food 分) / Y (hcbp) hold each domain's running Q<n>
# total, in that domain's own PROJECT_COLORS hue. "hcbp" is a labeled
# "behind" chip shown only when negative (same "only show what's owed"
# convention as HABIT_YTD_COLORS below). "hcb" is the OVERALL hcb standing
# and is always shown, signed (HCBI_ALWAYS_SHOWN — bug 2026-10-01 "janus
# still not showing overall hcb points": the total had gone positive, so
# the negative-only filter hid the one chip meant to be persistent). Its
# value is the sheet's own combined cell HCBI_HCB_TOTAL_CELL (hcbi!X388,
# "Q2+Q3" = SUM(X378,X375) as of 2026-10-01 — JM edits that formula when
# the window moves; the jm dashboard's hcbp+hcbc card is the same number).
# janus used to derive Q<n-1>+Q<n> from the quarter rows itself, which
# disagreed with the sheet (+264 vs -928) — per JM 2026-10-01, read X388.
# 2026-12-12 (JM: "should show the weekly sums not annual sums"): the dozen,
# hcb and hcbp chips are now this hcb week's (Thu-Wed) deltas, computed from the
# week's day rows (_parse_dozen_segment's week_raw); the quarter rows and
# X388 above are only the fallback when that read fails.
HCBI_BEHIND_DOMAINS = {"hcb": "#f81d78", "hcbp": PROJECT_COLORS["hcbp"]}
HCBI_ALWAYS_SHOWN = {"hcb"}
# Chip text: the X388 ledger is calories in / out only (hcbc + hcbp), not every
# hcb 分, so it reads "hcb:io" (JM 2026-12-05).
HCBI_CHIP_LABEL = {"hcb": "hcb:io"}
# JM 2026-12-12: "show the week total on the second line, and the year total
# on the first line (hcb:io)". Line 2's chip is the week (above); line 1 gets
# a second hcb:io chip, the sheet's year standing (HCBI_HCB_TOTAL_CELL), after
# the YTD standings. Same label and fill: the line tells them apart.
HCBI_HCB_TOTAL_CELL = "X388"

# Radioactive — the palette's one unassigned signature neon. The ₦ accent:
# block-header -1₦ scores render in it (user request 2026-07-21: "the neon
# colors in Janus (0n or -1n)... both").
NEON_ACCENT = "#c3fc0d"
# Block-line -1n score chip: red background, white text (user request
# 2026-07-21, replacing the lime ₦N accent).
NEON_PTS_STYLE = "bold bg:#b3261e #ffffff"


CALENDAR_PROJECT_MAP = {
    "m5x2 Cal": "m5x2",
    "3494 House": "m5x2",
    "CAIS School": "xk87",
    "Habits": "hcm",
    "lx@m5c7.com": "xk88",
    "lxu888": "xk88",
    "Calendar": "infra",
    "jonathan.b.mckay@gmail.com": "infra",
    "Outlook": "i9",
}

EVENT_KEYWORDS = [
    (["1:1", "1|1", "standup", "sprint", "retro", "slt", "metrics"], "i9"),
    (["m5x2", "property", "tenant", "lease", "appfolio"], "m5x2"),
    (["school", "cais", "pta", "ptc"], "xk87"),
    (["bball", "basketball", "gym", "hiit"], "hcbp"),
]

# Title keywords that win over CALENDAR_PROJECT_MAP's blanket per-calendar
# default — for one specific recurring/known event whose calendar is right
# in general but wrong for this particular entry. Checked BEFORE the
# calendar map (which otherwise short-circuits before EVENT_KEYWORDS is ever
# reached), first match wins. THIS is the place to add the next one of
# these — a single ordered list, not a scattered per-case `if` (2026-09-07:
# "not sure how to systemetize this so you get it right every time").
TITLE_OVERRIDE_KEYWORDS = [
    # lx@m5c7.com carries BOTH Louisa's personal invites (→ xk88) and m5x2
    # business meetings (she's on the m5x2 team), so the calendar-level
    # default can't tell them apart — "m5x2 Strat (1|1|1)" rendered xk88-
    # orange despite saying "m5x2" right in its name (regression 2026-07-12).
    ("m5x2", "m5x2"),
    # lxu888 (Louisa's personal calendar) defaults to xk88 (marriage/social)
    # — right for a date night, wrong for the standing whole-family weekly
    # dinner, which is family time (xk87), not couple time (user report
    # 2026-09-07: "sunday dinner is the wrong color on Janus - it's xk87").
    ("sunday dinner", "xk87"),
]


def gcal_project_code(event: dict) -> str:
    """Resolve a gcal event to a Neon project code."""
    title_lower = event.get("title", "").lower()
    for kw, code in TITLE_OVERRIDE_KEYWORDS:
        if kw in title_lower:
            return code
    cal = event.get("calendar", "")
    code = CALENDAR_PROJECT_MAP.get(cal)
    if code:
        return code
    for keywords, kw_code in EVENT_KEYWORDS:
        if any(kw in title_lower for kw in keywords):
            return kw_code
    return ""


def project_style(pid_or_code) -> str:
    """Return a prompt_toolkit style string for a project id or code."""
    code = pid_or_code if isinstance(pid_or_code, str) else proj_code(pid_or_code)
    hexv = PROJECT_COLORS.get(code)
    return f"fg:{hexv}" if hexv else ""


def toggl_project_code(pid, desc: str | None = None) -> str:
    """Resolve a Toggl entry's project code, with the same literal-title
    override gcal_project_code already applies to calendar events: "m5x2" in
    the description wins even when the entry has no (or the wrong) project
    attached. Without this, a continued/restarted Toggl entry that drops its
    project (observed live 2026-08-02: "m5x2 Strat" losing @m5x2 on
    continuation) renders uncolored despite saying "m5x2" right in its name —
    same regression class as gcal_project_code's 2026-07-12 fix, just never
    applied on the Toggl-entry side."""
    if desc and "m5x2" in desc.lower():
        return "m5x2"
    return proj_code(pid)


# ─── State ─────────────────────────────────────────────────────────────────

class State:
    def __init__(self):
        self.current = None  # running entry
        self.optimistic = None  # see _optimistic_set
        # Whether STATE.current reflects a CONFIRMED Toggl read. False until the
        # first successful fetch, and reset whenever a fetch fails (e.g. the
        # free-tier 402 rate limit). The idle nag (whole-screen flash + red NO
        # TIME ENTRY) only fires when we've confirmed no timer — never when we
        # simply couldn't reach Toggl, which used to flash over a live timer.
        self.current_known = False
        # monotonic() timestamp of the first confirmed "no timer running"
        # observation since the last time a timer WAS running; None while a
        # timer is running or before that's ever been confirmed. Gates the
        # idle-nag flash's NO_TIMER_FLASH_DELAY grace period.
        self.no_timer_since: float | None = None
        self.boot_time = time.monotonic()  # refreshed in main(); gates the
        # enter handler so tty text queued before startup (e.g. the command
        # line cmux types when respawning the pane) can't start a junk timer
        self.entries: list[dict] = []  # today's entries
        # Whether STATE.entries reflects a CONFIRMED Toggl read — same idea as
        # current_known. False until the first successful fetch_today, and
        # reset on a failed one (402 rate limit, network error). Gates gap
        # ("empty → HH:MM") flashing: an unconfirmed/never-fetched entries
        # list is EMPTY, same as a genuinely tracked-nothing block, and
        # without this flag the two are indistinguishable — a cold-start 402
        # right after restart rendered a confident "empty" gap over time
        # Toggl actually had filled (2026-07-15).
        self.entries_known = False
        self.entries_yday: list[dict] = []  # yesterday's (for 卯 sleep total)
        self.entries_day = None  # date STATE.entries belongs to (None = unloaded)
        self.events: list[dict] = []  # today's combined calendar events (gcal + outlook)
        self.scroll_min = 0  # detail band scroll (minutes offset from now)
        self.day_offset = 0  # 0=today, -1=yesterday, … (≤0; for filling gaps)
        self.flash = ""  # one-line status
        self.flash_until = 0.0
        self.flash_style = ""  # optional override style for flash
        # A question janus is WAITING on (the /done points ask, ^G re-point):
        # shown in the footer, wrapped, for as long as its target is armed --
        # unlike a flash it never expires (bug 2026-11-01: "did is asking me
        # questions but not enough space"; the 64-col one-line footer clipped
        # the ask and dropped it after 8s while the ❯ box still expected an
        # answer). Cleared by render_footer once no target is armed.
        self.pending_ask = ""
        self.today_points = 0  # 分 earned today
        self.neon_read_source = None  # "book" | "excel" | "none" (no answer): who answered the last fetch_points
        self.block_points: dict[str, int] = {}  # per-block 分, straight from Neon's G:O cells
        # Today's per-domain 分 straight from 0分 P:Y, keyed by DOMAIN_PTS_ROW
        # label; empty until the first clean read (third habit-strip line).
        self.domain_points: dict[str, int] = {}
        # Today's nonzero 0₦ (Neon habits) row: [(habit_name, value), ...] in
        # sheet column order — the two-line habit strip under the header
        # (user request 2026-07-20: "show the neon habits for today... render
        # them similar to the way I do in neon itself").
        # value is None for a blank (not-yet-done) cell -- an EXPLICIT zero is
        # excluded from this list entirely at fetch time (deliberately marked
        # N/A, distinct from "not done yet").
        self.habits_today: list[tuple[str, float | None]] = []
        # YTD standing for minimum-commitment habits (o314/冥想/其他人):
        # {name: signed value}, read from the same 0n summary cells the jm
        # dashboard header cards use. Rendered as ±N chips instead of daily
        # done/pending chips (user request 2026-07-21: "not about doing every
        # day per se, but holding up a minimum commitment").
        self.habits_ytd: dict[str, float] = {}
        # Today's ص (prayer) count from the 0n row — rendered as its own
        # labeled "ص N" counter chip, never a bare done/pending chip
        # (user request 2026-07-27). None until a successful fetch.
        self.prayer_count: float | None = None
        # Today's-quarter Daily Dozen line (hcbi sheet): [(category, value), ...]
        # in DAILY_DOZEN_ORDER, categories with no value yet omitted. Third
        # line of the habit strip (user request 2026-08-07).
        self.daily_dozen: list[tuple[str, float]] = []
        # {"hcb": v, "hcbp": v} Q<n> running totals (hcbi!X row2/Y), rendered as
        # a "behind" chip only when negative — see HCBI_BEHIND_DOMAINS.
        self.hcbi_behind: dict[str, float] = {}
        # The year's hcb:io standing (hcbi!X388) for the line 1 chip. None
        # when that read failed, or when the week read failed and line 2 is
        # already showing X388 (one year figure, not two).
        self.hcbi_year: float | None = None
        # This hcb week's caffeine 分 (SUM of the days' hcbi!W), its own chip
        # after the week's hcb:io, which no longer carries it (JM 2026-12-14).
        # None when the week holds no caffeine figure.
        self.hcbi_caf: float | None = None
        # Today's calories so far (hcbi!U, the sheet's live =SUM over the
        # seven 地支 band kcal cells), a labeled "kcal N" chip closing the hcb
        # line (JM 2026-11-10). None until a successful fetch.
        self.hcbi_kcal: int | None = None
        self.last_toggl_fetch = 0.0
        self.last_gcal_fetch = 0.0
        self.last_current_fetch = 0.0
        self.last_points_fetch = 0.0
        self.points_day = None  # date the points state belongs to (cross-day guard)
        # Day whose G:O row block_points was last adopted from. A closed block
        # reads "0分" only when this matches the viewed day: before that read,
        # 0 means "unknown", not "earned nothing" (2026-12-07).
        self.block_points_day = None
        # When Toggl returns a 402 (free-tier rate limit), back off until this
        # monotonic time instead of hammering every tick/keypress — continuing to
        # call during the limit only prolongs it.
        # Per quota bucket (2026-10-20): "user" = /me/current reads (30/hr on
        # every plan), "ws" = entries reads/writes (600/hr). A user-bucket 402
        # must not stop the timeline refreshing or writes going out.
        self.toggl_blocked_until = {"user": 0.0, "ws": 0.0}
        self.day_reload_token = 0  # debounce guard for Ctrl+←/→ day scrubbing
        self.sigusr1_token = 0  # debounce guard for a burst of mutation nudges
        # janus's OWN multi-write sequences (edit/retime over another entry,
        # split, ^X of a merged row, typed commands, queued did jobs) each
        # SIGUSR1 janus once per Toggl write, so a nudge-driven refresh landed
        # between the DELETE of the overlapped entry and the PUT of the edit:
        # a blank gap plus the ☀️ flash for 3-5s before the real result (bug
        # 2026-11-07, "when I do an overwrite it first shows as blank and
        # flashes at me"). While own_writes > 0 nudges are deferred into one
        # refresh after the sequence; see _own_writes.
        self.own_writes = 0
        self.usr1_deferred = False
        self.own_loud = False       # a non-quiet flow ran: deferred pass may ☀️
        self.own_base = 0           # entry count when the sequence began
        # Event cursor (dtd-style highlight, scoped to the current block's
        # gcal event rows — "turn a calendar event into a time entry with one
        # shortcut", user request 2026-07-15). visible_events is the exact
        # list _compact_block_lines rendered for the current block (populated
        # from its own post-slice `rows`, so Tab can never land on an event
        # that got trimmed by the row cap). event_sel is a (start_dt, title)
        # KEY, not an index — an index would silently point at a different
        # event after the list resizes (block rollover, day-nav, an event
        # ending and dropping out of the "not yet ended" filter); a key that
        # goes missing just reads as "nothing selected," never "wrong thing
        # selected." No selection is armed by default — the user must Tab
        # first, so a bare Enter on an empty input line never surprises with
        # an unintended timer start.
        self.visible_events: list[dict] = []
        self.event_sel: tuple | None = None
        # Where the cursor goes back to after ⌥↵ (JM 2026-12-07: "leave the
        # cursor there, I usually want to go next to it"). did-fast recreates
        # the entry under a new id, so event_sel's key goes stale; this hint
        # ({"start": minute, "desc": str, "until": monotonic}) re-attaches it
        # to the recreated row. See _heal_selection.
        self.sel_heal: dict | None = None
        # MOUSE_DOWN column on the pinned current-timer row, while a
        # swipe-right gesture is in progress; None between gestures. Read by
        # _current_row_click's MOUSE_UP branch to measure the drag distance
        # (user request 2026-08-08: "swipe right on the current time entry"
        # = the same /done action as opt+enter).
        self.current_swipe_start: int | None = None
        # Auto-scroll-into-view (user request 2026-08-07: "select a line, and
        # scroll within that box", comparing to dtd's fzf list). A monotonic
        # deadline, not a one-shot bool: main_window is focusable=False with
        # no cursor of its own, so scrolling it at all means emitting a
        # "[SetCursorPosition]" fragment at the selected row — but doing that
        # on EVERY render would re-snap the view every ~0.1s
        # (refresh_interval) and make manual mouse-wheel scrolling (which
        # already works for free via prompt_toolkit's default Window mouse
        # handler) unusable the instant something is selected. Tab/Shift-Tab
        # set this to "now + 0.3s"; _compact_block_lines only emits the
        # cursor marker for the selected row while still inside that window,
        # so the view snaps to a fresh selection once, then leaves the user's
        # scroll position alone. A plain click never sets this — the clicked
        # row is already on screen by definition.
        self.scroll_to_selection_until: float = 0.0
        # Armed by Enter on a selected real-entry row: {"ids": [...], "date":
        # the pick's own date} for the NEXT Enter to update (rename/
        # reproject/retime) instead of creating something new (user request
        # 2026-07-17: "select toggl time entries as well... edit description/
        # project"; 2026-07-18: a retyped HHMM-HHMM must retime, not get
        # swallowed into the description). `date` anchors an edited HHMM-HHMM
        # to the entry's OWN day (a past day being browsed via day-nav), not
        # whatever day janus happens to render on next. Consumed
        # unconditionally at the very top of the enter handler — the one
        # chokepoint that keeps a stale target from ever leaking into an
        # unrelated later submission (cancel via empty text, Escape, or a
        # day-nav all clear it the same way event_sel already does).
        self.edit_target: dict | None = None
        # ^G "these points were wrong": the row being re-pointed (Enter applies).
        self.points_edit_target: dict | None = None
        # ^G block view (JM 2026-11-02): (branch, start_hour) of the block
        # shown full-screen with EVERY entry in it; None = the main timeline.
        self.block_view: tuple[str, int] | None = None
        # Armed by ^P on a selected completed entry: {"id", "date", "desc",
        # "project_id", "tags", "start_dt", "end_dt"}. The next Enter reads
        # the input line as the HHMM split point and cuts the entry in two.
        self.split_target: dict | None = None
        # Armed by ⌥↵/swipe-right on the current-timer row when no points
        # could be resolved for it (no inline [N], no matching Todoist task
        # carrying one): {"desc", "start_dt", "code"}. janus is the
        # interactive points-conversion interface (user request 2026-08-09)
        # — did-fast/batch flows keep silently defaulting to 0 per
        # [[zero-points-default]], but this one high-intent gesture asks
        # instead of guessing. The next Enter reads the input line as the
        # point value (blank = 0) and completes the /done. Consumed first,
        # same chokepoint discipline as edit_target/split_target.
        self.done_target: dict | None = None
        # An untagged 中文 was just created and the footer asks which kid
        # (2026-12-29): {"id": Toggl entry id}. The next Enter answers it.
        self.kid_tag_target: dict | None = None
        # True only while ⌥↵ replays a TYPED command through the Enter
        # path: every completed range goes to did-fast (Toggl entry +
        # points in one shot) instead of tg-fast (2026-10-12).
        self.force_did: bool = False
        # True only while ⌥↵ submits an ARMED edit through the Enter path:
        # the edit lands, then the rewritten row gets /did (2026-12-06).
        self.did_after_edit: bool = False
        # True while a past-event → did-fast conversion subprocess is running
        # (Enter on a selected ALREADY-ENDED event). did-fast is a ~10-45s,
        # Excel-writing call — unlike tg-fast's plain Toggl start, a second
        # concurrent invocation could double-create the entry/points and race
        # on the same ix-osa Excel write. True while the serial work queue's
        # consumer is mid-job; tells ticker_points to skip a beat so it
        # doesn't read Neon mid-write.
        self.conversion_in_flight = False
        # Post-write re-reads, coalesced (2026-12-06): queued jobs mark what
        # went stale here and return as soon as their write lands; one
        # refresher task (_refresher) does the reads. See _request_refresh.
        self.refresh_dirty: set = set()
        self.refresh_evt = None
        self.refresh_loop = None
        self.refresh_busy = False
        # Serial FIFO queue for did/tg jobs (user request 2026-07-30: "I want
        # it to be able to enqueue tasks" — pressing ⌥↵ on a second row used
        # to bounce with "still converting the last one"). Jobs still run one
        # at a time (the Excel-write race the old gate guarded against is
        # real); they just wait their turn instead of being rejected.
        self.work_q = None          # asyncio.Queue, created on first use
        self.queued_cmds = set()    # dedupe keys of queued + running jobs
        # Active d357 meeting recording started from janus (user request
        # 2026-08-02): {"desc": toggl/meeting title, "start_dt": datetime}.
        # None = not recording. Mirrors ~/.local/state/jm/d357-state.json.
        self.recording = None


STATE = State()

# --- Neon tabs (2026-11-21, "neon frontend -> CLI") ---------------------------
# JM: "access the views of neon in janus. That means tabs of some sort (still
# within one CLI window)". Tab 0 is this timeline; the others are the Neon
# sheets, drawn from the snapshot tools/tg/neon_grid.py builds from the .xlsx
# (values + Excel's colours; nothing here talks to Excel). All the tab logic is
# in neon_tabs.py; janus only routes keys and hands over the pane.
#   ^T next tab · ⌥1-⌥0 jump (⌥1 = timeline) · Esc back to the timeline
#   on a Neon tab, input empty: ↑↓ scroll rows, ←→ page columns, PgUp/PgDn page, Home = today
# Headless (pytest) gets a throwaway state file and no snapshot, so a tab JM
# left open can never change what render_all() returns under test.
import neon_tabs  # noqa: E402
import janus_ate  # noqa: E402  /ate from the input box
import janus_skill  # noqa: E402  /<skill> from the input box opens a Claude session
import neon_book_reads  # noqa: E402
if sys.stdout.isatty():
    NEON = neon_tabs.Tabs()
else:
    _neon_tmp = Path(os.environ.get("TMPDIR", "/tmp")) / f"janus-neon-headless-{os.getpid()}"
    NEON = neon_tabs.Tabs(state_file=_neon_tmp / "tab.json", grid_file=_neon_tmp / "grid.json")


def _neon_ledger_today() -> tuple:
    """0分's today row from the Neon ledger (lib/neon/view.day_view): Σ, the
    block columns and the domain columns, keyed by Excel column letter. The
    saved workbook trails Excel by minutes; the ledger has every applied write
    (JM 2026-11-21: "this doesn't seem to be using the ledger, as it's an out
    of date version"). (None, None) when the ledger has no view of today."""
    from neon import view as _nview, rules as _nrules
    v = _nview.day_view(dt.date.today().isoformat())
    if not v:
        return None, None
    values = dict(v.get("cols") or {})
    if v.get("total") is not None:
        values["D"] = v["total"]
    glyph_col = {g: c for c, g in _nrules.BLOCK_COLS.items()}
    for glyph, pts in (v.get("blocks") or {}).items():
        if glyph in glyph_col:
            values[glyph_col[glyph]] = pts
    return values, (v.get("through") or "")[11:19] or None


def _neon_ledger_writes(since_epoch: float) -> dict:
    """Cell writes the Neon ledger journaled since the workbook was last saved
    (lib/neon/ledger.writes_since), for every sheet. JM 2026-11-22: the other
    tabs "should go through today (like right now even)": they showed the
    saved file only, up to a save interval plus a rebuild behind. {} when the
    ledger is not on this host, and under pytest (never the live ledger)."""
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("NEON_TEST_DB_OK"):
        return {}
    from neon import ledger as _nledger
    since = dt.datetime.fromtimestamp(max(0, since_epoch)).isoformat(timespec="seconds")
    return _nledger.writes_since(since)


NEON.live_sources["0分"] = _neon_ledger_today
NEON.write_source = _neon_ledger_writes
# The whole live row from the Neon book, dependents included (2026-11-22): when
# it answers, the two ledger overlays above stand down for that sheet.
NEON.row_source = neon_book_reads.row
NEON.refresh_live()


def _neon_pane() -> tuple[int, int]:
    """(cols, lines) the Neon grid may fill: the whole pane width (the 64-col
    cap is for the timeline's prose, not a table) and main_window's height."""
    cols = _pane_cols() or WIDTH_HINT
    info = getattr(globals().get("main_window"), "render_info", None)
    lines = int(getattr(info, "window_height", 0) or 0)
    if not lines:
        lines = (shutil.get_terminal_size((0, 0)).lines - 6) if _pane_cols() else 40
    return cols, max(4, lines)


def _neon_wheel(mouse_event):
    """The grid fills the window exactly, so the Window has nothing to scroll:
    the wheel moves our own row offset instead."""
    from prompt_toolkit.mouse_events import MouseEventType
    step = {MouseEventType.SCROLL_DOWN: 3, MouseEventType.SCROLL_UP: -3}.get(mouse_event.event_type)
    if step is None:
        return NotImplemented
    NEON.move(drow=step, body_h=_neon_body_h())
    return None


def render_neon_tab() -> list:
    cols, lines = _neon_pane()
    return NEON.render(cols, lines, _neon_wheel)


# ─── Data fetchers ─────────────────────────────────────────────────────────

def _toggl_blocked(bucket: str = "user") -> bool:
    """True while inside a post-402 cooldown for `bucket` — skip that read.
    Honors BOTH this process's own back-off AND the shared cross-process
    cooldown, so a 402 tripped by any /tg/0t backfill silences janus's pollers
    for the window (instead of them dribbling GETs through and re-tripping the
    limit). Buckets (2026-10-20): "user" for the running-timer read, "ws" for
    entries; an exhausted user bucket no longer blocks the timeline."""
    return (time.monotonic() < STATE.toggl_blocked_until.get(bucket, 0.0)
            or toggl_throttle.cooling_down(bucket))


def _note_rate_limit(bucket: str = "user"):
    """Enter the back-off window for `bucket` and tell the user how long we're
    holding off. The shared throttle knows the server's own reset estimate
    (the hourly-cap 402 says "reset in N seconds"); hold off for the longer of
    that and the local default, and keep the reason on screen for the whole
    wait. Before 2026-10-16 this flashed for 60s, then every ticker re-polled
    into the cap and the screen just stopped updating with no explanation."""
    secs = max(RATE_LIMIT_COOLDOWN, toggl_throttle.cooldown_remaining(bucket))
    STATE.toggl_blocked_until[bucket] = time.monotonic() + secs
    _flash_cooldown(secs)


def _flash_cooldown(secs: float) -> None:
    reset_at = dt.datetime.now(_tz()) + dt.timedelta(seconds=secs)
    flash(f"toggl: rate limited — resets {reset_at:%H:%M} ({int(secs) // 60}m{int(secs) % 60:02d}s), ^R to retry", secs)


def _show_shared_cooldown() -> None:
    """A cooldown armed by ANOTHER process (tg-fast, dtd, 0t) blocks our fetches
    too; say so instead of silently skipping, once the previous flash has run out."""
    left = toggl_throttle.cooldown_remaining()
    if left > 0 and time.monotonic() >= STATE.flash_until:
        _flash_cooldown(left)


# ── Optimistic current-timer view (2026-10-04) ───────────────────────────────
# Janus used to repaint the timer row only after the whole job finished
# (did-fast 4-11s, then serial Toggl re-reads), so a stop/done/switch looked
# frozen. Now the handler sets the row it EXPECTS immediately; fetch_current
# keeps that view while Toggl still reports the old timer (its /current lags,
# and the 30s shared cache can be older still), and lets reality win once
# it differs or the hold expires. dtd's equivalent is fzf's `exclude`.
OPTIMISTIC_HOLD_S = 20.0


def _optimistic_set(expected: dict | None, stale_id) -> None:
    """Show `expected` (None = no timer) as the current timer right now, and
    ignore fetched states still showing timer `stale_id` for a while."""
    STATE.current = expected
    STATE.current_known = True
    if expected is None and STATE.no_timer_since is None:
        STATE.no_timer_since = time.monotonic()
    STATE.optimistic = {"stale_id": stale_id,
                        "until": time.monotonic() + OPTIMISTIC_HOLD_S}


def _optimistic_holds(fetched) -> bool:
    opt = getattr(STATE, "optimistic", None)
    if not opt:
        return False
    if time.monotonic() > opt["until"]:
        STATE.optimistic = None
        return False
    fid = (fetched or {}).get("id")
    if fid == opt["stale_id"]:
        # Toggl still shows the pre-action state: the timer we just ended or
        # replaced, or (stale_id None) still no timer after a start.
        return True
    STATE.optimistic = None  # Toggl caught up (or changed some other way)
    return False


def _optimistic_stop() -> None:
    clear_dtd_running_hint()
    cur = STATE.current or {}
    _optimistic_set(None, cur.get("id"))


_TG_MOD = None  # lazy tg-fast module, project-inference tables only


def _guess_project_code(raw: str) -> str:
    """Resolve the project a just-typed timer command WILL get, locally and
    instantly, so the optimistic row is painted in its color from the first
    frame (bug 2026-10-19: the row came up uncolored and only took its project
    once Toggl's /current caught up, seconds later -- "makes me think it's
    wrong every time"). Same precedence as tg-fast.resolve(): explicit @code,
    then its shortcode/domain tables, then the task-queue label; the one
    thing skipped is tg-fast's cache-miss subprocess refresh, which has no
    place on a paint path. Never raises; "" when nothing matches."""
    try:
        m = re.search(r"(?<!\S)@(\S+)", raw or "")
        if m and m.group(1) in _known_project_codes():
            return m.group(1)
        global _TG_MOD
        if _TG_MOD is None:
            import importlib.util as _ilu
            _spec = _ilu.spec_from_file_location("tg_fast_tables", TG_FAST)
            _mod = _ilu.module_from_spec(_spec)
            _spec.loader.exec_module(_mod)
            _TG_MOD = _mod
        key = " ".join(w for w in (raw or "").split()
                       if not w.startswith(("@", "#"))
                       and not re.fullmatch(r"[+\[({]\d+[\])}]?", w)).lower()
        if key in _TG_MOD.SHORTCODES:
            return _TG_MOD.SHORTCODES[key][0]
        if key in _TG_MOD.DOMAINS:
            return key
        pm = _TG_MOD._ONE_PREFIX.match(key)
        if pm and pm.group(1) in _TG_MOD.DOMAINS:
            return pm.group(1)
        hit = _TG_MOD._search_task_cache(raw or "", _known_project_codes())
        if hit:
            return hit
        # tg-fast's history tier (cached map only: no sqlite rebuild, no Haiku
        # on the paint path); the Haiku tier lands when /current catches up.
        if os.environ.get("TG_NO_INFER"):
            return ""
        if str(Path(TG_FAST).parent) not in sys.path:
            sys.path.insert(0, str(Path(TG_FAST).parent))
        import project_infer  # noqa: PLC0415
        return project_infer.from_history(
            key, project_infer.load_map(rebuild=False), _known_project_codes()) or ""
    except Exception:  # noqa: BLE001 -- inference is a nicety, never a blocker
        return ""


def _optimistic_start(desc: str, raw: str | None = None) -> None:
    """`raw` is the command as typed (with any @code) so the row's project
    can be guessed up front; defaults to the description."""
    cur = STATE.current or {}
    code = _guess_project_code(raw if raw is not None else desc)
    pid = (globals().get("PROJECT_MAP") or {}).get(code)
    _optimistic_set({"description": desc, "id": None, "project_id": pid,
                     "start": dt.datetime.now(_tz()).isoformat(),
                     "tags": [], "_optimistic": True}, cur.get("id"))


async def _refresh_parallel(*fns) -> None:
    """Run the post-command re-reads concurrently instead of back to back
    (each is an independent network read; serial they added ~1s per action)."""
    await asyncio.gather(*(asyncio.to_thread(*(f if isinstance(f, tuple) else (f,)))
                           for f in fns))


async def _confirm_after_tg(app) -> None:
    """After a tg-fast switch/stop: one re-read pair at 1.0s, and a second at
    2.5s only if Toggl still showed the stale timer. Was 3 live /current reads
    + 1 entries read per command (0.4/0.8/1.5s), which fed the hourly quota
    that 402'd on 2026-10-01."""
    for delay in (1.0, 1.5):
        await asyncio.sleep(delay)
        await _refresh_parallel(fetch_current, (fetch_today, True))
        app.invalidate()
        if not getattr(STATE, "optimistic", None):
            return


# One Toggl fetch at a time (2026-11-10). fetch_current / fetch_today used to
# run inside the asyncio loop from their tickers, so a stalled request froze
# the whole TUI (Straylight, 2h, flapping hotel link). They now run on daemon
# threads like fetch_gcal, serialized by this lock so a late-finishing ticker
# can never overwrite the entries a forced post-command fetch just loaded, and
# two fetch_today threads can never double-fire the auto-睡觉 writes. Tickers
# take it non-blocking and skip the tick when a fetch is already in flight
# (no thread pile-up on a dead link); forced callers block and run after.
_FETCH_LOCK = threading.RLock()


def _ticker_fetch(fn, *args):
    """Ticker entry point: run fn under _FETCH_LOCK, or skip if it is held."""
    if not _FETCH_LOCK.acquire(blocking=False):
        return False
    try:
        fn(*args)
        return True
    finally:
        _FETCH_LOCK.release()


def fetch_current(cached=True):
    with _FETCH_LOCK:
        return _fetch_current_impl(cached)


def _fetch_current_impl(cached=True):
    """Refresh the running timer. cached=True (default) rides the shared current
    cache, which every mutation in toggl_api now write-throughs from its own
    response (2026-10-20), so a post-command refresh sees the new state with
    no network read at all; janus and every open dtd picker share ~one live
    /me/current read per 5-minute window (12/hr against the 30/hr user
    bucket). cached=False forces a live read: startup and ^R only.

    Skipped entirely during a user-bucket cooldown so a 402 isn't made worse
    by the 30s ticker continuing to poll."""
    if _toggl_blocked("user"):
        _show_shared_cooldown()
        return
    try:
        fetched = (toggl_api.get_current_cached() if cached
                   else toggl_api.get_current())
        if _optimistic_holds(fetched):
            return  # keep the optimistic view until Toggl reflects the action
        STATE.current = fetched
        STATE.current_known = True
        STATE.last_current_fetch = time.monotonic()
        if STATE.current:
            STATE.no_timer_since = None
        elif STATE.no_timer_since is None:
            STATE.no_timer_since = time.monotonic()
    except Exception as e:
        # Fetch failed → we no longer know the timer state. Leave STATE.current
        # as-is (last known) but mark it unconfirmed so the idle nag stays off.
        STATE.current_known = False
        if "402" in str(e):
            _note_rate_limit("user")
        else:
            flash(f"toggl current err: {e}")


# Persisted per-day entries cache -- survives a rate-limited (402) refetch
# by falling back to the last CONFIRMED read for the specific day being
# viewed, instead of leaving STATE.entries pointing at whatever OTHER day it
# last successfully held (which then silently rendered as a confident empty
# day once the viewed day changed -- user report 2026-09-07: "when I check a
# previous day and time entries are not loaded, it flashes as if there's
# nothing there"). Keyed by ISO date; only the most recent DAY_CACHE_KEEP
# dates are kept, since Toggl's free-tier hourly cap (the thing this exists
# to ride out) resets within the hour and today/yesterday are what the user
# actually asked to be able to ride out, not a long-term local mirror.
DAY_CACHE_PATH = Path.home() / ".cache" / "janus-day-entries.json"
DAY_CACHE_KEEP = 2


def _write_day_cache(date_iso: str, entries: list[dict]) -> None:
    """Persist one day's CONFIRMED entries (fetch_today's out/yout shape --
    datetimes serialized to isoformat). Best-effort: a write failure just
    means no fallback later, not a broken fetch now."""
    try:
        data = json.loads(DAY_CACHE_PATH.read_text())
    except (OSError, ValueError):
        data = {}
    data[date_iso] = [
        {**e, "start_dt": e["start_dt"].isoformat(), "end_dt": e["end_dt"].isoformat()}
        for e in entries]
    for stale in sorted(data.keys())[:-DAY_CACHE_KEEP]:
        del data[stale]
    try:
        DAY_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = DAY_CACHE_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(DAY_CACHE_PATH)
    except OSError:
        pass


def _read_day_cache(date_iso: str) -> list[dict] | None:
    """A previously-cached day's entries (datetimes restored), or None if
    that date was never cached (or the cache file doesn't exist yet)."""
    try:
        data = json.loads(DAY_CACHE_PATH.read_text())
    except (OSError, ValueError):
        return None
    raw = data.get(date_iso)
    if raw is None:
        return None
    return [{**e, "start_dt": dt.datetime.fromisoformat(e["start_dt"]),
             "end_dt": dt.datetime.fromisoformat(e["end_dt"])} for e in raw]


def _load_viewed_day_cache(force=False) -> None:
    """Point STATE.entries at the VIEWED day's last-confirmed cache when no
    live fetch can run. force=False is the skipped-fetch path: a no-op while
    the loaded entries already belong to the viewed day. With no cache, clear
    and mark unconfirmed, so gap flashing (and render_morning's warning)
    don't read "haven't fetched yet" as "confirmed empty" -- and so another
    day's entries are never drawn at their clock times on this one."""
    viewed = view_now().date()
    if not force and STATE.entries_day == viewed:
        return
    cached = _read_day_cache(viewed.isoformat())
    cached_yday = _read_day_cache((viewed - dt.timedelta(days=1)).isoformat())
    if cached is not None:
        STATE.entries = cached
        STATE.entries_yday = cached_yday or []
        STATE.entries_known = True
    else:
        if STATE.entries_day != viewed:
            STATE.entries = []
            STATE.entries_yday = cached_yday or []
        STATE.entries_known = False
    STATE.entries_day = viewed


def fetch_today(force=False):
    with _FETCH_LOCK:
        return _fetch_today_impl(force)


def _fetch_today_impl(force=False):
    """Reload the viewed day's Toggl entries.

    force=True is a deliberate single action (just ran a command, ctrl-r, SIGUSR1)
    and bypasses the burst throttle. force=False (the 5-min ticker, day-nav keys)
    coalesces: it's skipped if another fetch landed within TOGGL_MIN_INTERVAL, so
    rapid Ctrl+←/→ scrubbing or back-to-back commands don't each hit the API. All
    fetches are skipped during a /me-bucket post-402 cooldown (entries and the
    running timer are both /me reads; writes have their own bucket)."""
    if _toggl_blocked("user"):
        # Skipped, not failed: still never leave ANOTHER day's entries on
        # screen (2026-10-06: a 402 cooldown spanning midnight kept showing
        # 10/5's entries at their clock times on 10/6, and a restart during
        # the cooldown showed none at all, despite a confirmed 10/6 cache).
        _load_viewed_day_cache()
        return
    # Coalesce bursts — but a 0 sentinel means "never fetched", so the first
    # (startup) read always runs even when monotonic() is still small.
    if (not force and STATE.last_toggl_fetch
            and (time.monotonic() - STATE.last_toggl_fetch) < TOGGL_MIN_INTERVAL):
        return
    try:
        today = view_now().date()  # the viewed day (today, or a past day)
        raw = toggl_api.get_entries(
            start_date=(today - dt.timedelta(days=1)).isoformat(),
            end_date=(today + dt.timedelta(days=2)).isoformat(),
        ) or []
        yday = today - dt.timedelta(days=1)
        out = []
        yout = []
        for e in raw:
            try:
                st = dt.datetime.fromisoformat(e.get("start", "")).astimezone(_tz())
            except Exception:
                continue
            if st.date() != today and st.date() != yday:
                continue
            stop_raw = e.get("stop")
            if stop_raw:
                en = dt.datetime.fromisoformat(stop_raw).astimezone(_tz())
            else:
                en = dt.datetime.now(_tz())
            (out if st.date() == today else yout).append({
                "start_dt": st,
                "end_dt": en,
                "desc": e.get("description") or "",
                "project_id": e.get("project_id"),
                "running": stop_raw is None,
                "id": e.get("id"),
                "tags": e.get("tags") or [],
                "at": e.get("at"),
            })
        out.sort(key=lambda x: x["start_dt"])
        entry_points.link(out)
        STATE.entries = out
        STATE.entries_day = today
        STATE.entries_known = True
        STATE.entries_yday = yout
        STATE.last_toggl_fetch = time.monotonic()
        _write_day_cache(today.isoformat(), out)
        _write_day_cache(yday.isoformat(), yout)
        try:
            _resolve_pending_tag_credits()
        except Exception:  # noqa: BLE001 — credits never break the fetch
            pass
        try:
            _auto_sleep_tick(out, yout)
        except Exception as e:  # noqa: BLE001 — a 睡觉 convenience never breaks the fetch
            flash(f"auto-睡觉 err: {e}", 6.0)
    except Exception as e:
        # Fetch failed. STATE.entries may currently hold a DIFFERENT day's
        # data (e.g. today's, from before a day-nav) -- rendering it against
        # the newly-viewed day's cutoff filters almost everything out and
        # reads as a confident empty day (user report 2026-09-07). Fall back
        # to the specific viewed day's own last-CONFIRMED cache instead, if
        # one exists, rather than leaving mismatched-day data in place.
        _load_viewed_day_cache(force=True)
        if "402" in str(e):
            _note_rate_limit("user")
        else:
            flash(f"toggl today err: {e}")


# ── ^X event delete / hide (user request 2026-07-30) ───────────────────────
# Google-hosted events (m5x2/m5c7 calendars) are really deleted via the API;
# Outlook-sourced rows (Agency fetch, or the read-only "MSFT (Slow Sync)"
# ICS import) can't be — they're hidden locally instead, keyed the same way
# fetch_gcal's cross-calendar dedupe is so both copies of a mirrored meeting
# stay gone.

HIDDEN_EVENTS = Path.home() / ".local/state/jm/janus-hidden-events.json"
HIDDEN_EVENTS_KEEP_DAYS = 30

# Outlook "Do Not Schedule" holds (JM 2026-11-09: "make it so that DNS (Dns)
# blocks don't show up"). Titled exactly "DNS" or "Dns - Work" / "DNS: …";
# they are calendar hygiene, not meetings, so they are dropped at the fetch
# and never reach the timeline, the gutter busy-bar or the block heads.
# Deliberately NOT a prefix match: "DNS migration review" is a real meeting.
_DNS_HOLD = re.compile(r"^\s*dns(?:\s*[-–—:·|]\s*\S.*)?\s*$", re.IGNORECASE)


def _is_dns_hold(title: str | None) -> bool:
    return bool(_DNS_HOLD.match(title or ""))
_hidden_ev_cache: dict = {"mtime": None, "keys": set()}


def _hidden_event_key(ev: dict) -> tuple[str, str, str]:
    return ((ev.get("title") or "").strip().lower(),
            ev["start_dt"].isoformat(), ev["end_dt"].isoformat())


def _load_hidden_events() -> set:
    """mtime-cached — checked on every fetch_gcal."""
    try:
        mtime = HIDDEN_EVENTS.stat().st_mtime
    except OSError:
        return set()
    if _hidden_ev_cache["mtime"] != mtime:
        try:
            data = json.loads(HIDDEN_EVENTS.read_text())
            _hidden_ev_cache["keys"] = {tuple(k) for k in data.get("hidden", [])
                                        if isinstance(k, list) and len(k) == 3}
        except Exception:
            _hidden_ev_cache["keys"] = set()
        _hidden_ev_cache["mtime"] = mtime
    return _hidden_ev_cache["keys"]


def _hide_event(ev: dict) -> None:
    """Persist the event's hide key; prunes entries older than
    HIDDEN_EVENTS_KEEP_DAYS so the file can't grow without bound."""
    keys = set(_load_hidden_events())
    keys.add(_hidden_event_key(ev))
    cutoff = (dt.datetime.now(_tz()).date() - dt.timedelta(days=HIDDEN_EVENTS_KEEP_DAYS)).isoformat()
    keep = [list(k) for k in sorted(keys) if k[1] >= cutoff]
    HIDDEN_EVENTS.parent.mkdir(parents=True, exist_ok=True)
    HIDDEN_EVENTS.write_text(json.dumps({"hidden": keep}))
    _hidden_ev_cache["mtime"] = None  # force reload next read


def _event_gcal_deletable(ev: dict) -> bool:
    """True when the event lives on a Google calendar the API can delete
    from: it carries an id (fresh fetch — pre-2026-07-30 caches don't), and
    its calendar isn't a read-only ICS import (the Outlook mirror)."""
    cid = ev.get("calendar_id") or ""
    return bool(ev.get("id")) and bool(cid) and \
        not cid.endswith("@import.calendar.google.com")


def fetch_gcal(force=False):
    try:
        now = view_now()  # viewed day's calendar
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + dt.timedelta(days=1)
        gcal_events = gcal_client.list_events(day_start, day_end, force=force)
        outlook_events = []
        try:
            outlook_events = outlook_client.list_events(day_start, day_end, force=force)
            _outlook_fetch_ok()
        except Exception as e:
            _outlook_fetch_failed(e)
        # Merge and sort by start time
        combined = gcal_events + outlook_events
        combined.sort(key=lambda e: e["start_dt"])
        # Dedupe cross-calendar copies: the same meeting arrives from BOTH
        # Outlook (Agency) and the "MSFT (Slow Sync)" Google import. Hidden
        # while covered events were suppressed; the reclaim feature surfaced
        # them as triple rows (2026-07-29: "Potrero PT" ×3 filled 巳's card).
        seen_ev = set()
        deduped = []
        for e in combined:
            k = ((e.get("title") or "").strip().lower(), e["start_dt"], e["end_dt"])
            if k in seen_ev:
                continue
            seen_ev.add(k)
            deduped.append(e)
        hidden = _load_hidden_events()
        deduped = [e for e in deduped if _hidden_event_key(e) not in hidden
                   and not _is_dns_hold(e.get("title"))]
        STATE.events = deduped
        STATE.last_gcal_fetch = time.monotonic()
        _shorten_events(combined)
    except Exception as e:
        flash(f"gcal err: {e}")


# ── Event title shortening (dtd's Haiku shortener, sidecar-cached) ──────────

_event_shorts_failed: set[str] = set()  # titles Haiku failed on; skip until restart


def event_title(ev: dict) -> str:
    """Display title: the Haiku short name when one exists, else the raw title."""
    return ev.get("short") or ev.get("title") or ""


def _event_key(ev: dict):
    """Stable identity for the event cursor: (start_dt, raw title). Gcal
    events aren't guaranteed a usable id through this pipeline, and a
    (start, title) pair is unique enough in practice — collisions would
    require two same-titled events at the identical start time, which
    Google Calendar doesn't produce for one person's merged view."""
    return (ev.get("start_dt"), ev.get("title"))


def _sel_key(item: dict):
    """Stable identity for ANY selectable row in STATE.visible_events — a
    calendar event (the original, unwrapped shape — kept exactly as
    _event_key already returns it, so every existing event-cursor call site
    and test keeps working untouched), a real tracked Toggl entry ("kind":
    "entry", wrapping one or more merged entry ids), an untracked gap
    ("kind": "empty", wrapping the gap's own start/duration), or the pinned
    running-timer row ("kind": "current"). The shapes can never collide: an
    event key's first element is always a datetime, never the literal
    string "entry"/"empty"/"current".

    "current" is keyed on the running entry's own start_dt + entry_ids,
    exactly like "entry" — NOT a content-independent singleton (bug report
    2026-09-07: selected a time entry to edit, but got a DIFFERENT one,
    "generic placeholder" started at 19:01, imported instead). A bare
    ("current",) singleton stays equal to whatever is CURRENTLY running,
    with no way to tell "the entry I selected" from "whatever happens to be
    running now" — select the current row while entry A runs, have entry A
    stop and a new entry B start before acting (e.g. a habit completion
    auto-starts a "generic placeholder" filler), and the stale selection
    silently still matches, retargeting the pending edit onto B."""
    kind = item.get("kind")
    if kind == "entry":
        return ("entry", item["start_dt"], tuple(item["entry_ids"]))
    if kind == "empty":
        return ("empty", item["start_dt"])
    if kind == "current":
        # Keyed on the entry id when Toggl has told us one -- the identity
        # that survives an optimistic-vs-fetched start_dt differing by a few
        # seconds (bug 2026-10-20: the cursor could never leave the running
        # row -- its key changed between presses, so every ↑/↓ was a "fresh"
        # selection that re-landed on the most recent row). Before the id is
        # known, the start floored to the minute. A switch A→B still changes
        # the key (different id / start), which is what 2026-09-07 needed.
        ids = tuple(item.get("entry_ids") or [])
        if ids:
            return ("current", ids)
        st = item.get("start_dt")
        return ("current", st.replace(second=0, microsecond=0) if st else None)
    return _event_key(item)


def _row_click(key) -> object | None:
    """Mouse handler factory for a selectable row (dtd-style click-to-select,
    user request 2026-08-07: "dtd has the tasks list that I can... click to
    select. That's what I want from janus as well"). key is whatever
    _sel_key() would produce for this row — the SAME identity Tab/Enter
    already use, so a click just sets STATE.event_sel directly instead of
    Tab-cycling to it. None key -> None handler (an unselectable row, e.g. a
    synthetic sleep-spillover pick with no real entry behind it, or a
    meeting-free bar that was never added to STATE.visible_events — clicking
    it must do nothing, not silently select something else).

    MOUSE_UP, not MOUSE_DOWN: matches prompt_toolkit's own Button/RadioList
    click idiom (widgets/base.py) — robust against a drag that starts on
    this row but releases elsewhere, which MOUSE_DOWN would wrongly select.

    Every other event type — critically SCROLL_UP/SCROLL_DOWN — returns
    NotImplemented, not None (bug fix 2026-08-08: "I still can't scroll in
    the window"). FormattedTextControl.mouse_handler() returns exactly
    whatever this handler returns; a bare `None` reads as "handled, stop
    here" and swallows the event, which meant Window's own default
    _scroll_up/_scroll_down fallback (the thing that makes the mouse wheel
    work at all — prompt_toolkit supplies it for free, no code of ours
    invokes it directly) never ran on any row with a click handler attached,
    i.e. almost every visible row after click-to-select landed."""
    if key is None:
        return None

    def handler(mouse_event):
        if mouse_event.event_type == MouseEventType.MOUSE_UP:
            _mouse_log(f"row hit {key!r}")
            STATE.event_sel = key
            STATE.sel_heal = None
            get_app().invalidate()
            return None
        return NotImplemented
    return handler


SWIPE_RIGHT_COLS = 4  # MOUSE_UP.x - MOUSE_DOWN.x threshold that reads as a swipe, not a click


def _current_row_click(key) -> object | None:
    """Mouse handler for the pinned current-timer row (render_current_bottom)
    — a superset of _row_click's plain click-to-select, plus swipe-right-to-
    /done (user request 2026-08-08). MOUSE_DOWN records its column in
    STATE.current_swipe_start; MOUSE_UP measures the drag distance against
    it. Past SWIPE_RIGHT_COLS reads as a swipe and runs the same stop+grant
    action as ⌥↵ on this row; short of that, it's an ordinary click-to-
    select, same as any other row. MOUSE_UP (not MOUSE_DOWN) still owns the
    select-only path so a drag that started here but released elsewhere
    never wrongly selects it — mirrors _row_click's own reasoning."""
    if key is None:
        return None

    def handler(mouse_event):
        if mouse_event.event_type == MouseEventType.MOUSE_DOWN:
            STATE.current_swipe_start = mouse_event.position.x
            return None
        if mouse_event.event_type == MouseEventType.MOUSE_UP:
            start = STATE.current_swipe_start
            STATE.current_swipe_start = None
            if start is not None and mouse_event.position.x - start >= SWIPE_RIGHT_COLS:
                _run_current_timer_done(get_app())
                return None
            STATE.event_sel = key
            STATE.sel_heal = None
            get_app().invalidate()
            return None
        return NotImplemented
    return handler


def _frag(style: str, text: str, handler=None) -> tuple:
    """One formatted-text fragment, with an optional click mouse_handler —
    prompt_toolkit fragments are plain (style, text) 2-tuples normally, and
    (style, text, handler) 3-tuples only when a handler is attached; this
    keeps that shape decision out of every individual append call."""
    return (style, text, handler) if handler is not None else (style, text)


# Kid tags (2026-11-21): kid time is Toggl project xk87 + a kid tag
# (config.SUBPROJECTS), so the tag is the only thing telling Theo's 中文 from
# Ren's. They get their own chips (light oranges in xk87's family, dark text)
# and keep two same-named entries apart in the merge loops (_kid_tags).
KID_TAG_COLORS = {"xk20": "#ff9100", "xk22": "#ffab40", "xk26": "#ffcc80"}
_KID_TAG_FALLBACK = "#ffcc80"


def _kid_codes() -> set:
    return set(globals().get("SUBPROJECTS") or {}) | set(KID_TAG_COLORS)


def _kid_tags(tags) -> frozenset:
    """The kid codes among an entry's tags. Two same-desc entries merge into
    one row only when these match: "中文 #xk20" then "中文 #xk22" are two
    sessions, not a stop/resume split (JM 2026-11-21). Other tags (-1, a
    habit tag added to one fragment) never block a merge."""
    kids = _kid_codes()
    return frozenset(t.lower() for t in (tags or []) if str(t).lower() in kids)


# Habit tags (2026-11-22, JM: "I don't see the 业写 tag on the time entries
# for writing in 酉"): a tag in did-fast's TAG_1N_HABITS earns a weekly habit
# for the entry's minutes, so whether it is on the entry decides points. It
# was on the Toggl entries but matched none of the chip families and stayed
# hidden. Read once from did-fast so a new habit tag needs no change here.
HABIT_TAG_COLOR = "#6d4c41"
_HABIT_CHIP_TAGS = None

# Display-only tags (JM 2026-12-06: "can we have the #自然 and #放松 tags show
# up in janus?"): tags worth seeing on a row that earn nothing by themselves.
# 放松 already shows via _habit_chip_tags (it pays relax). 自然 pays 1 kids
# nature only under @xk87 / a kid code (did-fast NATURE_TAG), so it stays here.
# 其他人 added the same day.
DISPLAY_TAG_COLORS = {"自然": "#2e7d32", "其他人": "#673ab7"}  # its habit-strip color
# Tags drawn as a glyph instead of their name (JM 2026-12-09: "use the demon
# icon, not an #auto tag"): meeting_autolog.py rows, ^X if skipped.
TAG_GLYPHS = {"auto": "😈"}


def _habit_chip_tags() -> frozenset:
    global _HABIT_CHIP_TAGS
    if _HABIT_CHIP_TAGS is None:
        try:
            _HABIT_CHIP_TAGS = frozenset(_df_tags_mod().TAG_1N_HABITS)
        except Exception:
            _HABIT_CHIP_TAGS = frozenset()
    return _HABIT_CHIP_TAGS


def _visible_tags(tags) -> list[str]:
    """Entry tags worth showing as a chip on a block row: the -1/-2/-3
    media-value tiers (VALUE_TAG_COLORS), any tag that's itself a
    project/domain code (credit-sharing tags like xk87/家 on a swim that
    also counts toward family time) — colored via PROJECT_COLORS — and the
    kid codes (KID_TAG_COLORS), and the habit tags that earn a 1n+ habit
    (_habit_chip_tags). Anything else (e.g. incidental Toggl tags with no
    display color) stays hidden."""
    kids = _kid_codes()
    habits = _habit_chip_tags()
    return [t for t in (tags or [])
            if t in VALUE_TAG_COLORS or t in PROJECT_COLORS
            or str(t).lower() in kids or t in habits
            or t in DISPLAY_TAG_COLORS or t in TAG_GLYPHS]


def _tag_chip_style(tag: str) -> str:
    hexv = (VALUE_TAG_COLORS.get(tag) or PROJECT_COLORS.get(tag)
            or DISPLAY_TAG_COLORS.get(tag))
    if hexv:
        return f"bold bg:{hexv} #ffffff"
    if str(tag).lower() in _kid_codes():
        return f"bold bg:{KID_TAG_COLORS.get(str(tag).lower(), _KID_TAG_FALLBACK)} #000000"
    if tag in _habit_chip_tags():
        return f"bold bg:{HABIT_TAG_COLOR} #ffffff"
    return ""


def _tag_chips_width(tags: list[str]) -> int:
    """Display width of `tags` rendered via _tag_chip_frags (each tag
    carries its own leading space, no more '#' prefix)."""
    return sum(dwidth(TAG_GLYPHS.get(t, t)) + 1 for t in tags)


def _tag_chip_frags(tags: list[str], handler=None, row_style: str = "") -> list[tuple]:
    """Tag chips, each in the colour of what the TAG stands for
    (_tag_chip_style: value tier, the project the tag names, kid, habit),
    never the entry's own project colour. 2026-12-25 painted every chip with
    the row's project colour, a misreading of "the tag color should be the
    color of the project"; JM 2026-12-26: "it should match the color of what
    that tag represent (i.e. it will be different than project color)".
    `row_style` is accepted and ignored so the call sites stay put."""
    return [_frag(_tag_chip_style(t), f" {TAG_GLYPHS.get(t, t)}", handler) for t in tags]


def _cursor_marker(is_sel: bool) -> list[tuple]:
    """A "[SetCursorPosition]" fragment for the selected row, but ONLY while
    STATE.scroll_to_selection_until hasn't expired (see State's docstring on
    that field) — prompt_toolkit auto-scrolls main_window to keep this
    position in view even though it's focusable=False, which is the whole
    scroll-into-view mechanism; emitting it on every render instead of just
    the one right after a selection change would refuse to let the user
    manually scroll away from the current selection at all."""
    if is_sel and time.monotonic() < STATE.scroll_to_selection_until:
        return [("[SetCursorPosition]", "")]
    return []


def _main_scroll() -> int:
    """main_window's current vertical scroll, or 0 before the layout exists
    (module-level tests that call render_all() directly)."""
    win = globals().get("main_window")
    return int(getattr(win, "vertical_scroll", 0) or 0)


def _hold_scroll(parts: list, vertical_scroll: int) -> list:
    """Pin main_window's scroll where it is when no row carries the cursor.

    prompt_toolkit scrolls a Window to keep its content's cursor visible on
    EVERY render, and a FormattedTextControl with no "[SetCursorPosition]"
    fragment reports the cursor at line 0 (Window._scroll_without_
    linewrapping: `cursor_position or Point(0, 0)`). So once _cursor_marker's
    0.3s window expired, every 0.1s refresh snapped the view back to the top
    -- which, on a terminal too short for the whole day, made the bottom
    rows unselectable: Tab scrolled the last entry into view for a third of
    a second, then the pane jumped to the top and the selection sat off-
    screen (user report 2026-09-28: "if the window is too short, it won't
    let me select the last available entry, it will just rescroll back to
    the top"). Mouse-wheel scrolling was pinned the same way.

    Fix: when no fragment already positions the cursor, put an empty
    "[SetCursorPosition]" fragment at the start of the line currently at the
    top of the viewport. The cursor is then neither above nor below the
    visible part, so prompt_toolkit leaves vertical_scroll alone; the
    selection-time marker (still emitted for 0.3s by _cursor_marker) keeps
    winning while it lasts. Clamped to the last line so a shrunken document
    can't point past its end."""
    if any("[SetCursorPosition]" in str(f[0]) for f in parts):
        return parts
    line_count = 1 + sum(str(f[1]).count("\n") for f in parts)
    target = max(0, min(int(vertical_scroll), line_count - 1))
    if target == 0:
        return [("[SetCursorPosition]", "")] + list(parts)
    line = 0
    for i, f in enumerate(parts):
        text = str(f[1])
        n = text.count("\n")
        if line + n >= target:
            # The target line starts right after the (target - line)-th
            # newline inside this fragment: split it there.
            k = target - line
            idx = -1
            for _ in range(k):
                idx = text.index("\n", idx + 1)
            head, tail = text[: idx + 1], text[idx + 1:]
            out = list(parts[:i])
            if head:
                out.append((f[0], head) + tuple(f[2:]))
            out.append(("[SetCursorPosition]", ""))
            out.append((f[0], tail) + tuple(f[2:]))
            out.extend(parts[i + 1:])
            return out
        line += n
    return list(parts)


def _row_selection(key) -> tuple[bool, object | None, list[tuple]]:
    """(is_selected, click_handler, cursor_marker) for a selectable row —
    every branch in _compact_block_lines needs exactly these three things
    for whatever key identifies its row (None for an unselectable synthetic
    pick), and previously recomputed each of them separately with its own
    "is this row selected" comparison; collapsed here so the key expression
    is the only thing that varies per branch (cleanup 2026-08-08)."""
    is_sel = key is not None and STATE.event_sel == key
    return is_sel, _row_click(key), _cursor_marker(is_sel)


def _entry_edit_prefill(item: dict) -> str:
    """The editable text Enter loads into the input line for a selected real
    entry: "<desc> @<code> HHMM-HHMM" for a single completed entry, or
    "<desc> @<code> HHMM-" (open-ended — blank end means "now" on submit) for
    the running one — a merged row spanning a real GAP gets no range at all,
    since there's no single well-defined time to retime all of it to (a
    genuinely contiguous merge — every sub-entry butting directly against
    the next, e.g. a recurring filler like "generic placeholder" started
    right as the previous one stopped — DOES have one: its own overall
    start/end, same as a single entry; bug report 2026-09-10: "select a
    generic placeholder... doesn't pull in the time" traced to this blanking
    on entry_ids length alone, even when gapless). Matches what the user
    would type to recreate it via the ordinary typed-command path. Having the
    CURRENT times in the line makes retiming a matter of editing digits (user
    request 2026-07-28: "change the start / end times of a task"); resubmitting
    unchanged re-applies the same range, which is a harmless no-op (trim
    excludes the entry's own ids).

    The open-ended form (2026-08-11) replaces the old running-entry behavior
    of showing no range at all: "<desc> @<code>" alone read exactly like a
    brand-new command line, with nothing to signal "you are editing what's
    running now" (bug report: "prefills the text bar as if I'm doing a new
    task"). A start time with a dangling dash carries that signal without
    needing an end that doesn't exist yet."""
    code = proj_code(item.get("project_id"))
    suffix = f" @{code}" if code else ""
    rng = ""
    ids_len = len(item.get("entry_ids") or [])
    # Default matches the apply-side guard below: only trust "contiguous"
    # when a caller explicitly set it (the real render pipeline always
    # does); an item that doesn't know either way fails closed to the old
    # len==1 rule, same as before this fix.
    single_or_contiguous = item.get("contiguous", ids_len == 1)
    if single_or_contiguous:
        if item.get("running"):
            rng = f" {item['start_dt']:%H%M}-"
        elif item.get("dur_min"):
            end = item["start_dt"] + dt.timedelta(minutes=item["dur_min"])
            rng = f" {item['start_dt']:%H%M}-{end:%H%M}"
    # A placeholder ("generic placeholder", "?") is by definition text the
    # user is about to REPLACE, so handing it back only makes them delete
    # it first (user request 2026-09-28: "just put the time and the cursor
    # after that so I can fill in the project and task"). Prefill the time
    # range alone, trailing space, cursor at the end: typing "desc @code"
    # and Enter goes through _parse_edit_text unchanged (range is found
    # anywhere in the line; the rest is the new description + code). Only
    # when a range exists — with none, the bare "" would read like an
    # empty new command line, so fall back to the full form.
    if rng and _is_placeholder(item.get("raw_desc") or ""):
        return rng.strip() + " "
    # The entry's tags ride along as "#tag" tokens (JM 2026-12-04: "when I
    # select a task to edit in janus it loses tags"), as the phone's edit
    # dialog already does. The apply side reads them back as the full set, so
    # deleting one here removes it. The agent marker is not his to edit.
    tags = "".join(f" #{t}" for t in (item.get("tags") or []) if t != AGENT_TAG)
    return f"{item['raw_desc']}{suffix}{rng}{tags}"


AGENT_TAG = "😈"


def _edit_row_tags(row: dict) -> list:
    """Tags a selectable entry row hands to _entry_edit_prefill (bug
    2026-12-05: "when I select a time entry, I lose the tags" — the row
    items never carried them, so the 12-04 prefill had nothing to show).
    Single-entry rows only: a merged row's tags are the UNION of its
    sub-entries', and the apply side writes one tag set to every id, so
    prefilling it would spread A's tags onto B on any edit (and re-credit
    B's value tags under A's id). Merged rows stay tagless, as before."""
    return list(row.get("tags") or []) if len(row.get("entry_ids") or []) == 1 else []
_EDIT_TAG_RE = re.compile(r"(?:^|\s)#(\S+)")


def _edit_final_tags(existing: list, prefilled: list, typed: list) -> list | None:
    """The tag set an edit leaves on an entry, or None for "leave them alone".
    `prefilled` are the tags Enter put in the line: one still there stays, one
    deleted is removed, anything new is added. Tags the line never showed
    (the agent marker) are kept."""
    final = sorted((set(existing) - set(prefilled)) | set(typed))
    return None if final == sorted(set(existing)) else final


def _empty_gap_prefill(item: dict) -> str:
    """The editable text Enter loads for a selected untracked gap: a
    "HHMM-HHMM " time-range prefix spanning the gap's own tracked-empty
    window, ready for the user to just type a description (and optional
    @code) and hit Enter — the EXISTING typed time-range path (tg-fast.py's
    "<desc> <start>-<end> @<project>") creates it, so this needs no new
    backend at all."""
    end = item["start_dt"] + dt.timedelta(minutes=item["dur_min"])
    return f"{item['start_dt']:%H%M}-{end:%H%M} "


# Group 2 is optional: a dangling "HHMM-" (nothing after the dash) means
# open-ended — "now" — the form _entry_edit_prefill hands back for the
# running entry (2026-08-11). Can't close the optional group with \b since
# "-" and whitespace/end-of-string are both non-word chars (no boundary
# between them); a lookahead for whitespace-or-end does the same job for
# both the full and open-ended forms.
_TIME_RANGE_RE = re.compile(r"\b(\d{4})-(\d{4})?(?=\s|$)")


def _parse_edit_text(text: str) -> tuple[str | None, str | None,
                                         tuple[str, str | None] | None, list[str]]:
    """Parse retyped edit text into (description, project_code, time_range,
    tags) — the first three can be None, meaning "leave that field alone"
    (user request 2026-07-18: "if I edit an event with a new time series
    [HHMM-HHMM] it updates the time not the description" — a bare time range
    must NOT get swallowed into the description text).

    "#tag" tokens are pulled out first (user request 2026-07-28: "add -2 tag
    ... to the current 'eat' entry" — value tags -1/-2/-3 also trigger the
    媒分 credit, see TAG_POINTS). A trailing "@code" is stripped next (only
    ever the last token — an entry edit doesn't need tg-fast's fuller
    shortcode grammar). An embedded "HHMM-HHMM" (or open-ended "HHMM-") is
    then pulled out of whatever remains, from anywhere in the string, since
    the natural retype is either "0930-1000" alone (time only) or "new desc
    0930-1000" (both) — same for the open-ended "0930-" form. time_range's
    second element is None for the open-ended case, meaning "now" once
    applied. Whatever text is left is the new description — empty means
    "unchanged", not "clear the description"."""
    tags = re.findall(r"(?:^|\s)#(\S+)", text)
    text = re.sub(r"(?:^|\s)#\S+", "", text).strip()
    # Range BEFORE the trailing-@code match: the retime prefill is
    # "desc @code HHMM-HHMM", which leaves @code mid-string — matching the
    # code first would swallow it into the description.
    time_range = None
    # Three-digit and spaced forms first ("835-", "835 - ", "930-1000"), the
    # same grammar tg-fast reads (lib/time_shorthand.py). Before 2026-12-29
    # only four digits counted here, so retyping the running row's "0850-" as
    # "835-" renamed the entry "deep work @i9 835-" and moved nothing.
    found = time_shorthand.edit_range(text)
    m_time = None if found else _TIME_RANGE_RE.search(text)
    if found:
        time_range = (found[0], found[1])  # end None → open-ended
        text = found[2].strip()
    elif m_time:
        time_range = (m_time.group(1), m_time.group(2))  # group(2) None → open-ended
        text = (text[:m_time.start()] + " " + text[m_time.end():]).strip()
    # "@i9" alone (no leading space) must still be a project code: it's how
    # you re-project a row without retyping its name. The old pattern needed
    # whitespace before "@", so a bare "@i9" became the DESCRIPTION and no
    # project was set (bug 2026-10-05: "I can't assign the 1 f694 task to i9").
    m_code = re.match(r"^(.*?)(?:(?:^|\s+)@(\S+))?$", text.strip())
    body = (m_code.group(1) or "").strip() if m_code else text.strip()
    code = m_code.group(2) if m_code else None
    return (body or None), code, time_range, tags


_EDIT_POINTS_RE = re.compile(r"(?<!\S)\[(\d+)\](?=\s|$)")


def _split_edit_points(text: str) -> tuple[str, int | None]:
    """Pull a "[N]" 分 annotation out of retyped edit text, returning
    (text_without_it, N) — N is None when there is none. Runs BEFORE
    _parse_edit_text: left in, "[17]" after the @code made the code
    mid-string, so it was swallowed into the description along with the
    bracket (bug 2026-10-21: editing the running "lx chat @xk88 0947-" to
    "lx chat @xk88 0947-1002 [17]" renamed the entry to "lx chat @xk88
    [17]" and credited nothing). The edit handler turns N into a /done
    (closed range) or a pending inline value (still running)."""
    m = _EDIT_POINTS_RE.search(text)
    if not m:
        return text, None
    rest = text[:m.start()] + " " + text[m.end():]
    return " ".join(rest.split()), int(m.group(1))


def _split_edit_pairs(text: str) -> tuple[str, str | None]:
    """Pull a multi-domain split ("[102] @xk87 [102] @家", lib/fen_split.py)
    out of retyped edit text: (text_without_it, canonical split string), or
    (text, None) when the text carries no real split. Same rule as did-fast's
    parse_input: two or more [N], at least one bound to an @code; a bare [N]
    beside the pairs rides along as the entry's own-domain share.

    _split_edit_points reads the first bracket only, so a split typed on an
    edit lost every pair but one and the rest was written into the Toggl
    description (bug 2026-11-26: "GGP lightshow @家 [140]  @xk87 [140] @家
    1640-1900" renamed the entry "GGP lightshow @家   @xk87 [140]")."""
    pairs = list(fen_split.TYPED_PAIR_RE.finditer(text))
    if not pairs or len(re.findall(r"\[\d+\]", text)) < 2:
        return text, None
    parts = [f"[{m.group(1)}] @{m.group(2)}" for m in pairs]
    rest = " ".join(fen_split.TYPED_PAIR_RE.sub(" ", text).split())
    rest, bare = _split_edit_points(rest)
    if bare is not None:
        parts.append(f"[{bare}]")
    return rest, " ".join(parts)


# ── Value-tag media-minute credits (user request 2026-07-28) ────────────────
# Media-tier Toggl tags (-1/-2/-3) each have their OWN minutes column in the
# 0n sheet (AV/AW/AX as of 2026-07-28) whose formulas apply the ratio
# (0.1/m, 0.5/m, 1/m) to turn minutes into 分 — so janus writes MINUTES to
# the tag's column, never points ("put the number of minutes in column AW,
# which will then apply the multiplier"). Credits fire ONLY for tags added
# through janus's edit flow — /tg shortcodes auto-tag some entries (睡觉 -3,
# hiit -2) and blanket-crediting every tagged entry would hand sleep
# ~400m/day of media minutes. A tag on a RUNNING entry queues until the
# timer stops (minutes unknown until then); fetch_today resolves the queue.
# Credited (id, tag) pairs are journaled date-gated so a re-edit can't
# double-credit.
VALUE_TAGS = ("-1", "-2", "-3")
TAG_CREDITS = Path.home() / ".local/state/jm/janus-tag-credits.json"


def _tag_credit_load() -> dict:
    try:
        d = json.loads(TAG_CREDITS.read_text())
        if d.get("date") == dt.datetime.now(_tz()).date().isoformat():
            return d
    except Exception:
        pass
    return {"date": dt.datetime.now(_tz()).date().isoformat(), "credited": [], "pending": []}


def _tag_credit_save(d: dict) -> None:
    try:
        TAG_CREDITS.parent.mkdir(parents=True, exist_ok=True)
        TAG_CREDITS.write_text(json.dumps(d, ensure_ascii=False))
    except OSError:
        pass


def _tag_col(tag: str) -> str:
    """0n column letter for a value tag's minutes, via neon-cols (never
    hardcoded — the 2026-04-28 reshuffle rule). Falls back to the
    AppleScript-stringified key ("-2.0") for configs regenerated before the
    numeric-header normalization landed in regen-neon-cols.py."""
    from neon import cols as neon_cols
    try:
        return neon_cols.col("0n", tag)
    except KeyError:
        return neon_cols.col("0n", f"{tag}.0")


def _apply_tag_credit(tag: str, mins: int, day: dt.date) -> int | None:
    """Append the entry's MINUTES to the tag's own 0n column for the entry's
    day — the sheet's formulas apply the tag ratio to produce the 分."""
    if mins <= 0:
        return None
    neon_excel.append("0n", _tag_col(tag), date=f"{day.month}/{day.day}",
                      value=f"+{mins}")
    return mins


def _live_edit_ids(ids: list, start: dt.datetime | None, entries: list) -> list | None:
    """The ids an armed edit should write to NOW.

    did-fast's /done deletes an entry and recreates it under a new id; an
    edit armed on the row before janus re-read Toggl kept the dead id, so
    its trim cut the recreated copy as an "overlap" and the PUT 404'd
    (2026-12-04, twice). A single missing id maps to the one entry that now
    starts at the same minute; no such entry → None (refuse, touch nothing)."""
    live = {e.get("id") for e in entries}
    if all(i in live for i in ids):
        return ids
    if len(ids) != 1 or start is None:
        return None
    same = [e for e in entries if e.get("start_dt") is not None
            and abs((e["start_dt"] - start).total_seconds()) < 60]
    return [same[0]["id"]] if len(same) == 1 else None


def _nearest_sub_entry(ids: list, day: dt.date, time_range: tuple,
                       entries: list):
    """Of a gapped merge's ids, the one a retime to `time_range` means: most
    overlap with the new span, else nearest to it, ties to the latest. An
    open end ("HHMM-") runs to now. None if none of the ids is in memory."""
    subs = [e for e in entries if e.get("id") in ids and e.get("start_dt")]
    if not subs:
        return None
    new_s = _hhmm_to_dt(day, time_range[0])
    if time_range[1] is None:
        new_e = dt.datetime.now(_tz())
    else:
        new_e = _hhmm_to_dt(day, time_range[1])
        if new_e <= new_s:
            new_e += dt.timedelta(days=1)

    def score(e):
        s, t = e["start_dt"], e.get("end_dt") or dt.datetime.now(_tz())
        overlap = (min(t, new_e) - max(s, new_s)).total_seconds()
        return (max(overlap, 0), -max(-overlap, 0), s)

    return max(subs, key=score)["id"]


def _find_entry(entry_ids: list) -> dict | None:
    for e in STATE.entries + STATE.entries_yday:
        if e.get("id") in entry_ids:
            return e
    return None


def _resolve_pending_tag_credits() -> None:
    """Credit queued value tags whose entry has since stopped. Runs at the
    tail of fetch_today (already off the event loop). An entry that vanished
    (deleted) drops its pending credit; a still-running one stays queued."""
    st = _tag_credit_load()
    if not st.get("pending"):
        return
    remaining = []
    for p in st["pending"]:
        ent = _find_entry([p.get("id")])
        if ent is None:
            continue
        if ent.get("running"):
            remaining.append(p)
            continue
        mins = int((ent["end_dt"] - ent["start_dt"]).total_seconds() // 60)
        try:
            credited = _apply_tag_credit(p["tag"], mins, ent["start_dt"].date())
        except Exception:
            remaining.append(p)  # ix unreachable etc. — retry next fetch
            continue
        if credited:
            st["credited"].append(p["key"])
            flash(f"#{p['tag']} +{credited}m → 0n ({display_desc(ent['desc'])})", 6.0)
    st["pending"] = remaining
    _tag_credit_save(st)


def _hhmm_to_dt(ref_date: dt.date, hhmm: str) -> dt.datetime:
    return dt.datetime(ref_date.year, ref_date.month, ref_date.day,
                       int(hhmm[:2]), int(hhmm[2:]), tzinfo=_tz())


def _open_ended_fields(start_dt: dt.datetime, reopen: bool = False) -> dict:
    """Toggl fields for an open-ended ("HHMM-") edit. duration follows
    Toggl's own convention for a live entry (negative start-epoch) so the
    record stays correct in Toggl itself, not just in janus's display.
    `reopen` (a COMPLETED entry becoming the running one, 2026-09-24) must
    also null its stop — PUT keeps an omitted field, so without this the
    entry would carry a negative duration AND a stop time."""
    fields = {"start": start_dt.isoformat(), "duration": -int(start_dt.timestamp())}
    if reopen:
        fields["stop"] = None
    return fields


def _norm_hhmm(text: str) -> str | None:
    """Normalize a lone user-typed time token to canonical 'HHMM', or None if
    it isn't a valid time-of-day. Accepts colon and short-hour forms so a
    single-time input isn't locked to exactly four bare digits — a half-asleep
    thumb typing '9:07', '907', or '0907' all mean 09:07 (bug: the ^P split
    cut-point flashed "not an HHMM time" on anything but HHMM, and an
    out-of-range 4-digit like '2599' reached _hhmm_to_dt and crashed the key
    handler with an uncaught ValueError). Deliberately validates the range
    (00-23 / 00-59) so a bad time is a clean cancel, never a crash. Lone-token
    only: this is NOT wired into the entry-retime range grammar, which stays
    4-digit to keep a colon like the '1:1' in a description out of the time
    field (see _parse_edit_text / test_parse_edit_text_splits_trailing_code)."""
    m = re.fullmatch(r"(\d{1,2}):?([0-5]\d)", text.strip())
    if not m:
        return None
    h = int(m.group(1))
    if h > 23:
        return None
    return f"{h:02d}{m.group(2)}"


def _load_event_shorts() -> dict:
    return event_shorts.load(EVENT_SHORTS) if event_shorts else {}


def _shorten_events(events: list[dict]) -> None:
    """Attach 'short' to events whose title is too wide for a detail row.

    Cached names apply synchronously (lib/event_shorts.apply_cached); misses go
    to a daemon thread because each is a Haiku round-trip — both fetch_gcal
    entry points (refresh ticker thread, ctrl-r to_thread) must return without
    waiting on the network."""
    if event_shorts is None:
        return
    misses = event_shorts.apply_cached(events, EVENT_SHORT_COLS, EVENT_SHORTS,
                                       failed_titles=_event_shorts_failed)
    if misses:
        threading.Thread(target=_fill_event_shorts, args=(misses,), daemon=True).start()


def _fill_event_shorts(by_hash: dict[str, list[dict]], max_new: int = 6) -> None:
    """Haiku-shorten up to max_new uncached titles, persist, repaint."""
    if event_shorts is None:
        return
    event_shorts.fill(by_hash, EVENT_SHORT_COLS, EVENT_SHORTS, max_new=max_new,
                      failed_titles=_event_shorts_failed)
    try:
        app.invalidate()
    except Exception:
        pass


# Module-level so tests can monkeypatch it to a tmp_path instead of appending
# to the real shared file (bug 2026-07-30: test_janus_points_total_guard.py's
# torn-read fixtures -- literally D=-46/4351/1523 -- wrote straight into this
# hardcoded path, so every test run polluted live diagnostics with fake
# "rejected read" entries indistinguishable from genuine production torn
# reads, e.g. three lines at the SAME wall-clock second with wildly different
# candidates).
POINTS_REJECTED_LOG = Path("/tmp/janus-points-rejected.log")


def fetch_points():
    """Read today's 分 from Neon 0分: Σ total (col D) + per-block points (G:O).

    The topline total is the Σ column (D) — the authoritative grand total the
    personal dashboard also reads (see dashboard.py /api/points-today). Reading
    the same cell keeps the two toplines in lockstep. Summing per-domain columns
    (R:Y) here undercounts: it omits Q (g245/infra/0g), Z (n156), and the -1₦
    penalty in P, which is exactly why the numbers used to diverge.

    Per-block points come from columns G:O (headed 卯辰巳午未申酉戌亥) in the
    same row, read as FORMULAS. Blocks lock sequentially to literals; an
    unlocked block is the residual `=D-SUM(locked)`, which dumps the whole
    unallocated day into the first unlocked block. Those `=…` cells are skipped
    so only locked literal earnings show (the "everything piles into 巳" bug).
    The completed-today.json timestamp reconstruction is a fallback only: it
    attributes points to the block they were logged in, which piles batch-logged
    work into the current block (the "everything shows in 申" bug).
    """
    try:
        now = view_now()  # viewed day's 0分 row
        today_md = f"{now.month}/{now.day}"

        # Cross-day guard: points state from another day's row must never
        # display as this day's. "Keep last good on a rejected read" is right
        # WITHIN a day, but every read of a new day can be rejected for hours
        # (torn D during active writes), which kept YESTERDAY's Σ and blocks
        # on screen until mid-afternoon (990 shown at 16:11 on a 323分 day,
        # 2026-07-07). On rollover/day-nav, blank the state; empty renders as
        # no points until the first clean read of the new day's row.
        if STATE.points_day is not None and STATE.points_day != now.date():
            STATE.today_points = 0
            STATE.block_points = {}
            STATE.block_points_day = None
            STATE.domain_points = {}
        STATE.points_day = now.date()

        # Read the Σ total (column D) AND the per-block columns (G:O, headed
        # 卯辰巳午未申酉戌亥) for today's row in one ix-osa call. G:O is the
        # authoritative per-block distribution — reconstructing blocks from
        # completed-today.json logging timestamps lumps batch-logged points
        # into whichever block they were *recorded* in, not earned in.
        bp_excel: dict[str, int] = {}
        read_ok = False
        total_ok = False
        raw_out = ""
        try:
            import subprocess as _sp
            IX_OSA = str(Path.home() / ".claude/skills/_lib/ix-osa.sh")
            # Bulk range reads, one Apple Event each (bug 2026-10-12: "I still
            # don't see neon points for the day"). The old script fetched B2..B500
            # and then 28 G:Y cells ONE CELL PER EVENT; with Excel busy on ix that
            # took ~80s, blew the 15s timeout below every time, and the abandoned
            # remote osascript kept Excel loaded for the next read. Same output
            # format: D | G:O formulas | P:Y values | G:O values.
            script = f'''tell application "Microsoft Excel"
    set ws to sheet "0分" of workbook "Neon分v12.2.xlsx"
    set colB to string value of range "B1:B500" of ws
    set todayRow to 0
    repeat with i from 2 to 500
        if (item 1 of item i of colB) = "{today_md}" then
            set todayRow to i
            exit repeat
        end if
    end repeat
    if todayRow = 0 then return "ERR"
    set r to todayRow as text
    set out to ""
    try
        set out to (value of range ("D" & r) of ws) as text
    end try
    set gf to item 1 of (get formula of range ("G" & r & ":O" & r) of ws)
    set pv to item 1 of (get value of range ("P" & r & ":Y" & r) of ws)
    set gv to item 1 of (get value of range ("G" & r & ":O" & r) of ws)
    repeat with v in gf
        set out to out & "|" & (v as text)
    end repeat
    repeat with v in pv
        set out to out & "|" & (v as text)
    end repeat
    repeat with v in gv
        set out to out & "|" & (v as text)
    end repeat
    return out
end tell'''
            # The Neon book answers first (2026-11-22, "running without using
            # excel"): the same reply text, built from the seeded workbook plus
            # the ledger's writes, no Excel involved. None = the book cannot
            # answer here (no seed on this host, seed behind the workbook), so
            # the AppleScript still runs.
            _book_reply = neon_book_reads.points(now.date())
            if _book_reply is not None:
                r = _sp.CompletedProcess([], 0, _book_reply, "")
                STATE.neon_read_source = "book"
            elif not neon_book_reads.excel_fallback_ok():
                # 2026-12-12: writes go to the book and v12.2 is a lagging
                # mirror, so Excel's answer would be stale. Fail visibly.
                r = _sp.CompletedProcess([], 1, "", "no book answer")
                STATE.neon_read_source = "none"
            else:
                r = _sp.run([IX_OSA], input=script,
                            capture_output=True, text=True, timeout=15)
                STATE.neon_read_source = "excel"
            # Stale-view guard: day-nav spawns a _bg_fetch per settled press,
            # and two presses ~1s apart leave two of these racing over ssh.
            # Whichever finished LAST used to win, so day −1's numbers could
            # land while day −2 was on screen (bug 2026-07-24: "going back
            # two days, header doesn't fully update"). If the viewed day
            # changed while we were reading, this result is for a day no
            # longer shown — drop it; the newer fetch owns the header.
            if view_now().date() != now.date():
                return
            if r.returncode == 0 and r.stdout.strip() not in ("", "ERR"):
                read_ok = True
                raw_out = r.stdout.strip()
                parts = raw_out.split("|")
                val = parts[0].strip()
                # Handle formula strings like "70+12" defensively. Keep the
                # unrounded float (cand_f) so the current-block residual rounds
                # exactly once (see the adoption gate below).
                candidate = None
                try:
                    cand_f = float(val)
                except ValueError:
                    try:
                        cand_f = float(eval(val))  # safe: digits and +
                    except Exception:
                        cand_f = None
                if cand_f is not None:
                    candidate = int(round(cand_f))
                # Commit the Σ total only when the read is trustworthy. Col D
                # (=SUM(P:Y)) is read mid-recalc during did/daemon writes and
                # transiently returns garbage — the rejection log has shown D=-46
                # and high spikes (4351, 1523) on a settled ~750分 day. A fixed cap
                # can't catch a spike that lands under it (1523 < cap), so cross-
                # check D against its own input range P:Y (read as values in the
                # same pass, parts[10:20]): a torn snapshot has the formula cache
                # disagreeing with the freshly-read cells. This poisoned the
                # current-block 分 reconstruction (Σ − locked); keep the last good
                # total on an untrustworthy read.
                sum_py = None
                py_parts = parts[10:20]
                if len(py_parts) == 10:
                    try:
                        sum_py = int(round(sum(float(p) for p in py_parts if p.strip())))
                    except ValueError:
                        sum_py = None  # non-numeric cell → torn; fall back to cap
                # Evaluated on every read (not short-circuited) so an in-cap
                # read in between clears a pending over-cap sighting.
                high_ok = _high_total_confirmed(candidate, sum_py, now.date())
                total_ok = _total_trustworthy(candidate, sum_py) or high_ok
                if total_ok:
                    STATE.today_points = candidate
                    # The same P:Y cells, kept per domain for the habit strip's
                    # points-by-category line. Only alongside a trusted total
                    # (a torn read would show one domain's stale value next to
                    # another's fresh one).
                    dp: dict[str, int] = {}
                    for (label, _c), raw_v in zip(DOMAIN_PTS_ROW, py_parts):
                        try:
                            dp[label] = int(round(float(raw_v))) if raw_v.strip() else 0
                        except ValueError:
                            dp[label] = 0
                    STATE.domain_points = dp
                branches = ["卯", "辰", "巳", "午", "未", "申", "酉", "戌", "亥"]
                # G:O are read as FORMULAS so a locked literal can be told apart
                # from the live residual `=D-SUM(locked)`; the cells' computed
                # VALUES are read in the same pass (parts[20:29]) so the residual
                # block can be mirrored straight from Neon.
                gio_vals = parts[20:29]
                for idx, (bname, raw) in enumerate(zip(branches, parts[1:10])):
                    raw = raw.strip()
                    if not raw:
                        continue
                    if raw.startswith("="):
                        # Residual cell: not a locked literal, but its VALUE is
                        # exactly what Neon shows for this block. Blocks lock
                        # sequentially, so the first unlocked block carries the
                        # running unallocated total and later residuals resolve to
                        # 0. Read it straight from the sheet instead of pinning
                        # Σ−locked to the *clock* block — that left 申 at 0 while
                        # Neon showed 90 because 未 locked ahead of the clock.
                        try:
                            rvv = float(gio_vals[idx].strip())
                        except (ValueError, IndexError, AttributeError):
                            continue
                        vv = int(round(rvv))
                        if vv > 0:
                            bp_excel[bname] = vv
                        continue
                    try:
                        rv = float(raw)
                    except ValueError:
                        continue
                    v = int(round(rv))
                    if v:
                        bp_excel[bname] = v
        except Exception:
            pass

        # Only overwrite block_points when the Neon read SUCCEEDED. G:O is the
        # sole source of truth; if Excel is unreachable we keep the last good
        # values rather than substituting completed-today.json timestamps,
        # which attribute batch-logged points to the block they were *logged*
        # in (the 313-in-酉 bug: 33 earned there, 280 logged there in a batch).
        if read_ok:
            STATE.last_points_fetch = time.monotonic()
            # Only adopt fresh blocks alongside a freshly-accepted total — never
            # pair new blocks with a stale total kept from a torn read.
            if (total_ok and _blocks_consistent(STATE.today_points, bp_excel)
                    and _blocks_plausible(bp_excel)):
                STATE.block_points = bp_excel
                STATE.block_points_day = now.date()
            else:
                # Torn read (implausible total, or daemon lock / did-fast append
                # in flight): keep last good values and leave evidence for diagnosis.
                try:
                    with open(POINTS_REJECTED_LOG, "a") as fh:
                        fh.write(f"{dt.datetime.now(_tz()):%F %T} total_ok={total_ok} "
                                 f"cand={candidate} D={STATE.today_points} "
                                 f"bp={bp_excel} raw={raw_out!r}\n")
                except OSError:
                    pass
    except Exception:
        pass


# Backstop only — used when P:Y can't be read for the cross-check below. Negative
# is torn. Was 2000 until 2026-11-15, when a real 2173分 day crossed it and every
# read was rejected; JM set 3000. Above it, see _high_total_confirmed.
_MAX_PLAUSIBLE_TOTAL = 3000


def _total_trustworthy(candidate: int | None, sum_py: int | None) -> bool:
    """Whether a col-D read may be committed as today's Σ total.

    D is defined as =SUM(P:Y). A trustworthy read is non-negative AND equals its
    own input range (sum_py, the P:Y cells read in the same pass). A torn mid-
    recalc snapshot has the formula cache disagreeing with the freshly-read cells
    — that catches spikes a fixed cap can't (1523 on a 758分 day). When P:Y is
    unreadable (sum_py is None) fall back to the loose cap so obvious garbage
    (D=-46, D=4351) is still rejected."""
    if candidate is None:
        return False
    # Absolute ceiling FIRST, before the sum_py cross-check: a mid-recalc snapshot
    # can tear D and its own P:Y input range to the SAME spike (both read from the
    # poisoned formula cache), so agreement alone isn't proof — D=5064 with sum_py
    # =5064 passed the ±1 check and set Σ=5064, which the cold-start current-block
    # reconstruction (Σ−locked) then showed as 5064分 (2026-07-03). No real day
    # tops _MAX_PLAUSIBLE_TOTAL, so reject above it whether or not sum_py agrees.
    # Symmetric floor: no real day goes further negative than that either.
    if abs(candidate) > _MAX_PLAUSIBLE_TOTAL:
        return False
    if sum_py is not None:
        # A NEGATIVE Σ is legitimate when P:Y agrees: the -1₦ penalty in P can
        # outweigh a light day's earnings (9/23/2026: P=-50 vs 25 earned, D=-25).
        # The old unconditional `candidate < 0 → torn` rejected that real row on
        # every read, so navigating back to such a day showed 0分 forever (bug
        # 2026-09-24: "janus doesn't show neon points for a previous day when I
        # navigate back"). D=-46-style torn reads still fail the ±1 cross-check
        # because their P:Y cells don't sum to the torn D.
        return abs(candidate - sum_py) <= 1  # ±1 for float rounding
    # No P:Y cross-check available (loose-cap fallback): a negative D with
    # nothing to corroborate it is still treated as torn.
    return candidate >= 0


# (day, candidate) of the last over-cap read whose P:Y agreed, awaiting a repeat.
_HIGH_TOTAL_SEEN: tuple | None = None


def _high_total_confirmed(candidate: int | None, sum_py: int | None, day) -> bool:
    """Whether a Σ above _MAX_PLAUSIBLE_TOTAL may be committed after all.

    The cap exists because a mid-recalc snapshot can tear D and P:Y to the same
    spike (5064/5064, 2026-07-03), so one agreeing read over the cap proves
    nothing. But a real day can top it: on 2026-11-15 Σ reached 2173 against a
    cap of 2000 and every read was rejected from 19:23 on, freezing the header
    at 1975 and leaving a freshly started janus with no points at all ("janus
    is showing no points for the day or per block"). The cap is 3000 now; this
    keeps a day beyond it from freezing again. A torn spike is transient; a real total is
    still there on the next poll. So accept an over-cap Σ only when P:Y agrees
    AND the previous read of the same day returned the same value."""
    global _HIGH_TOTAL_SEEN
    if (candidate is None or sum_py is None
            or abs(candidate) <= _MAX_PLAUSIBLE_TOTAL
            or abs(candidate - sum_py) > 1):
        _HIGH_TOTAL_SEEN = None
        return False
    prev, _HIGH_TOTAL_SEEN = _HIGH_TOTAL_SEEN, (day, candidate)
    return prev == (day, candidate)


def _blocks_consistent(total: int, bp: dict[str, int]) -> bool:
    """Reject 0分 block reads that claim more points than the day's Σ total.

    While any residual formula (=D-SUM(locked)) is live in G:O, sum(blocks)
    == Σ exactly, so sum > Σ means the row was sampled mid-write (2026-06-12:
    未 read 975 of a 728分 day and stuck on screen). After the 22:00 lock all
    blocks are literals and Σ may legitimately exceed their sum, so only the
    sum > Σ direction is rejected."""
    # No blocks at all is trivially consistent — on a negative-Σ day (penalty
    # in P outweighs earnings) `0 <= total + 2` is false with an EMPTY bp, which
    # logged every clean read of that day as torn (2026-09-24, same bug as the
    # negative-total rejection in _total_trustworthy).
    #
    # Tolerance scales with the block count: every block value is rounded to
    # an int individually (the sheet holds fractions like 67.64 / 214.29 from
    # minutes/7 variable tasks), so a perfectly consistent row can read up to
    # 0.5 × len(bp) above the rounded Σ. A fixed +2 rejected FIVE consecutive
    # clean reads on 2026-09-28 23:54-23:59 (Σ 1367 vs eight rounded blocks
    # summing to 1370), and a janus started inside such a window shows no
    # block points at all until the sheet happens to change (user report
    # 2026-09-29: "janus showing nothing from neon"). A real torn read is
    # hundreds over (975 of 728), never a few.
    return not bp or sum(bp.values()) <= total + 2 + (len(bp) + 1) // 2


def _blocks_plausible(bp: dict[str, int]) -> bool:
    """No single block may exceed the heaviest realistic DAY total.

    The first-unlocked block's G:O cell is the residual =D-SUM(locked); when D is
    read mid-recalc and spikes, that residual spikes with it (辰 read 4227 on a
    429分 day, 2026-06-30). _blocks_consistent can't catch it — the residual makes
    sum==Σ by construction — and if the torn Σ slipped past _total_trustworthy too,
    the spike stuck on screen. A single block topping _MAX_PLAUSIBLE_TOTAL is
    impossible on a real day, so reject the whole read and keep the last good."""
    return all(v <= _MAX_PLAUSIBLE_TOTAL for v in bp.values())


# ─── Helpers ───────────────────────────────────────────────────────────────

# `\berror` could not match RuntimeError/ValueError (no word boundary inside
# the word), so an exception flash was never classified as a failure: not
# logged as an error outcome, not styled, not held on screen (bug 2026-10-20).
_FLASH_FAIL = re.compile(r"\b(failed|refus|not a|invalid|couldn|can't|cannot)|error|err:", re.I)
# A failure the user cannot read is a failure they cannot report. Errors stay
# up long enough to screenshot instead of expiring in the default 4s.
ERROR_FLASH_SECS = 30.0


# Every failure flash also lands in new-notes (JM 2026-12-14: "if I hit an
# error in janus, record the error in new-notes so I can figure out how to
# work around it"): one line with the time, the message and the last command
# typed. The same message (digits ignored) is written once an hour, and not
# at all while new-notes still holds a line for it, so an error repeating at
# every refresh is one line until /notes clears it (12/14: a dead Outlook
# sign-in wrote the same line every hour). The last command is named only
# when it was typed within ERROR_NOTE_TYPED_WITHIN seconds: a background
# refresh failing hours later is not that command's doing. Only the
# live app writes (HIST.persist, as for the history file); tests point
# ERROR_NOTES at a temp file and set ERROR_NOTES_FORCE.
ERROR_NOTES = Path.home() / "vault" / "z_ibx" / "new-notes.md"
ERROR_NOTES_FORCE = False
ERROR_NOTE_EVERY = 3600.0
ERROR_NOTE_TYPED_WITHIN = 120.0
_ERROR_NOTE_LINE = re.compile(
    r"^janus (?:error|needs you) \d\d-\d\d \d\d:\d\d: (.*?)(?:  \(last typed: .*\))?$")

# An unfinished Microsoft sign-in is a state that needs JM, not a crash
# (12/14: three identical hourly "janus error … outlook err …" lines). The
# Agency guard refuses to open a second sign-in tab and says so; janus says
# it once, as "janus needs you", and stays quiet until a fetch gets through.
# janus never tries to complete the sign-in.
_SIGNIN_WAITING = "sign-in tab is already waiting"
SIGNIN_NOTE = ("Outlook calendar is off: a Microsoft sign-in tab is already waiting in a browser. "
               "Finish that sign-in; janus will not open another.")
_OUTLOOK_SIGNIN_TOLD = False


def _error_note_key(msg: str) -> str:
    """What makes two failure lines "the same": digits and URLs ignored (a
    sign-in URL differs per attempt), and every wording of the waiting
    sign-in is one key, so the old crash-style lines suppress the new one."""
    if _SIGNIN_WAITING in msg:
        return "outlook sign-in waiting"
    if "[Errno 28]" in msg or "No space left on device" in msg:
        return "disk full"  # one line per incident, not one per call site (2026-12-19)
    return re.sub(r"\d+", "#", re.sub(r"https?://\S+", "<url>", msg))[:160]
_ERROR_NOTED: dict = {}

# A background poll that could not reach the network is not a janus bug
# (12/22-12/24: six inbox lines, each filed as a bug: a laptop off wifi for an
# hour, Ix mid-reboot, one slow TLS handshake). It is still flashed and still
# in the event log; it just is not written to new-notes. Only the three
# polls, and only these causes: a typed command that fails, or a poll that
# fails any other way (disk full, a 4xx, a traceback), is noted as before.
_NET_POLL_ERR = re.compile(r"^(?:toggl current|toggl today|gcal) err: ")
_NET_TRANSIENT = re.compile(
    r"timed out|nodename nor servname|Name or service not known"
    r"|Temporary failure in name resolution|Unable to find the server at"
    r"|Network is (?:unreachable|down)|No route to host"
    r"|Connection (?:refused|reset)", re.I)


def _transient_network_poll(msg: str) -> bool:
    msg = msg or ""
    return bool(_NET_POLL_ERR.match(msg) and _NET_TRANSIENT.search(msg))


def _outlook_fetch_failed(exc: Exception) -> None:
    """Surface a failed Outlook fetch. A waiting sign-in is told once per
    episode (flash + one new-notes line); anything else is an error flash."""
    global _OUTLOOK_SIGNIN_TOLD
    if _SIGNIN_WAITING not in str(exc):
        flash(f"outlook err: {exc}", 10.0)
        return
    if _OUTLOOK_SIGNIN_TOLD:
        return
    _OUTLOOK_SIGNIN_TOLD = True
    JE.emit("outcome", "needs_user", (), SIGNIN_NOTE)
    _note_error(SIGNIN_NOTE, label="janus needs you", blame=False, hourly=False)
    flash(SIGNIN_NOTE, 10.0)


def _outlook_fetch_ok() -> None:
    global _OUTLOOK_SIGNIN_TOLD
    _OUTLOOK_SIGNIN_TOLD = False


def _note_error(msg: str, label: str = "janus error", blame: bool = True, hourly: bool = True) -> None:
    """Append a failure flash to new-notes. Never raises. `blame` names the
    last command typed; `hourly`=False leaves the once-an-hour gate to the
    caller (which then owns "once")."""
    try:
        hist = globals().get("HIST")
        if not (ERROR_NOTES_FORCE or getattr(hist, "persist", False)):
            return
        msg = " ".join((msg or "").split())
        key = _error_note_key(msg)
        now = time.monotonic()
        if hourly and key in _ERROR_NOTED and now - _ERROR_NOTED[key] < ERROR_NOTE_EVERY:
            return
        _ERROR_NOTED[key] = now
        old = ERROR_NOTES.read_text() if ERROR_NOTES.exists() else ""
        for ln in old.splitlines():
            m = _ERROR_NOTE_LINE.match(ln)
            if m and _error_note_key(m.group(1)) == key:
                return
        last = (getattr(hist, "items", None) or [""])[-1]
        if not blame or now - getattr(hist, "added_at", float("-inf")) > ERROR_NOTE_TYPED_WITHIN:
            last = ""
        line = f"{label} {dt.datetime.now():%m-%d %H:%M}: {msg}" + (f"  (last typed: {last})" if last else "")
        with open(ERROR_NOTES, "a") as f:
            f.write(("" if not old or old.endswith("\n") else "\n") + line + "\n")
    except Exception:  # noqa: BLE001 - a note that cannot be written must not break the flash
        pass


def flash(msg: str, secs: float = 4.0, style: str = ""):
    if _FLASH_FAIL.search(msg or ""):
        JE.emit("outcome", "error", (), msg)
        if not _transient_network_poll(msg):
            _note_error(msg)
        secs = max(secs, ERROR_FLASH_SECS)
    elif "cancel" in (msg or "").lower():
        JE.emit("outcome", "cancel", (), msg)
    STATE.flash = msg
    STATE.flash_until = time.monotonic() + secs
    STATE.flash_style = style or ""


def ask(msg: str) -> None:
    """Pose a question whose answer is the next Enter in the ❯ box. Stays
    in the footer (wrapping onto up to ASK_MAX_LINES lines) until the armed
    target is consumed or cancelled -- a flash is the wrong tool for this:
    it times out and is clipped to one line."""
    JE.emit("action", "ask", (), msg)
    STATE.pending_ask = msg
    STATE.flash = ""


def _ask_armed() -> bool:
    """True while some input-consuming target is waiting on the ❯ box."""
    return any(t is not None for t in (STATE.done_target, STATE.points_edit_target,
                                       STATE.split_target, STATE.edit_target,
                                       STATE.kid_tag_target))


def pending_ask() -> str:
    """The live question, or "" -- and self-heal: a question whose target
    was consumed/cancelled elsewhere is dropped here."""
    if STATE.pending_ask and not _ask_armed():
        STATE.pending_ask = ""
    return STATE.pending_ask


_PROJECTS_FETCHED = False


def _extend_codes_from_api():
    """One-shot fallback: map unknown project ids to codes by project NAME.

    Catches duplicate/recreated Toggl projects (e.g. a second project named
    'xk87' created via the mobile picker) that aren't in the static
    PROJECT_MAP — without this they render uncolored (white)."""
    global _PROJECTS_FETCHED
    _PROJECTS_FETCHED = True
    try:
        known = set(PROJECT_COLORS) | set(PROJECT_CODE.values())
        for p in toggl_api.get_projects() or []:
            pid, name = p.get("id"), (p.get("name") or "").strip()
            if pid and name and pid not in PROJECT_CODE and name in known:
                PROJECT_CODE[pid] = name
    except Exception:
        pass  # offline / rate-limited: keep static mapping


def _idle_since(now):
    """Latest end-time among today's completed entries at/before now, or None.
    Used to show how long there's been NO running timer."""
    ends = [e["end_dt"] for e in STATE.entries
            if not e.get("running") and e["end_dt"] <= now]
    return max(ends) if ends else None


def proj_code(pid):
    if not pid:
        return ""
    code = PROJECT_CODE.get(pid) or PROJECT_NAMES.get(pid, "")
    if not code and not _PROJECTS_FETCHED:
        _extend_codes_from_api()
        code = PROJECT_CODE.get(pid, "")
    return code or ""


def fmt_dur(minutes: int) -> str:
    # All durations denominated in minutes (95m, not 1h35m)
    return f"{minutes}m"


def fmt_dur_live(total_seconds: int) -> str:
    """Live elapsed with seconds, for the running timer. Minutes-denominated."""
    m, s = divmod(max(0, total_seconds), 60)
    return f"{m}m{s:02d}s"


def view_now() -> dt.datetime:
    """Reference 'now' for the day currently being viewed. day_offset 0 = today
    (live now); a negative offset views a past day, anchored to its end (23:59)
    so the whole day reads as elapsed — every block past, gaps visible — which is
    the layout for filling in missed time entries. Only the day-view fetch +
    render use this; the live clock and running-timer mirror keep real now."""
    if STATE.day_offset == 0:
        return dt.datetime.now(_tz())
    base = dt.datetime.now(_tz()) + dt.timedelta(days=STATE.day_offset)
    return base.replace(hour=23, minute=59, second=59, microsecond=0)


def detail_window():
    """Return (start, end) for detail band: current+next block, or prev+current if no next."""
    now = view_now() + dt.timedelta(minutes=STATE.scroll_min)
    cur = hour_to_block(now.hour)
    nxt = next_block(now.hour)
    prv = prev_block(now.hour)
    if nxt:
        # current + next
        start_h = cur[1] if cur else nxt[1]
        end_h = nxt[2] + 1
    elif prv:
        # prev + current (no next block available)
        start_h = prv[1]
        end_h = (cur[2] + 1) if cur else (prv[2] + 1)
    elif cur:
        start_h = cur[1]
        end_h = cur[2] + 1
    else:
        start_h = max(0, now.hour - 2)
        end_h = min(24, now.hour + 2)
    start = now.replace(hour=start_h, minute=0, second=0, microsecond=0)
    end = now.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(hours=end_h)
    return start, end


try:
    from wcwidth import wcswidth as _wcswidth, wcwidth as _wcwidth
except ImportError:
    def _wcswidth(s):
        return len(s)
    def _wcwidth(c):
        return 1


def dwidth(s: str) -> int:
    """Display width accounting for CJK double-width chars."""
    w = _wcswidth(s)
    return w if w >= 0 else len(s)


def truncate(s: str, n: int) -> str:
    """Truncate to display width n (not codepoints)."""
    if dwidth(s) <= n:
        return s
    out = ""
    used = 0
    for c in s:
        cw = _wcwidth(c) or 1
        if used + cw > n - 1:
            break
        out += c
        used += cw
    return out + "…"


def pad(s: str, n: int) -> str:
    """Left-pad to display width n."""
    return s + " " * max(0, n - dwidth(s))


# ─── Short (Haiku) task names, shared with dtd ──────────────────────────────
# dtd displays AI-abbreviated task names from the `short` field of the task
# cache; janus shows the same labels so a timer reads identically in both. The
# Toggl description is the task content minus (N)/[N]/{N} annotations, so we map
# normalized-cleaned content → cleaned short and look entries up by description.

import sys as _sys; _sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib")); import state_paths as _sp
TASK_QUEUE = _sp.TASK_QUEUE
SHORT_NAMES: dict[str, str] = {}  # normalized cleaned content → cleaned short
# 0neon (daily habit) card due dates from the same cache: normalized cleaned
# content → [due ISO strings]. Matched by CONTENT, not labels — card labels
# are mostly domain codes ('i447' rides the charge card too), so a label
# match would tie one habit's deferral to another habit's card.
HABIT_DUES: dict[str, list[str]] = {}
# Same 0neon cards keyed the same way, but carrying (todoist id, due) — the
# id is what dtd-block-snooze.json is keyed by (same-day block delays).
HABIT_CARDS: dict[str, list[tuple[str, str]]] = {}
# Open 1neon (weekly) cards from the same cache: (todoist id, cleaned name,
# due ISO, labels). The 0n tab lists each on the day it was due.
WEEKLY_CARDS: list[tuple[str, str, str, tuple]] = []


def _clean_annotations(s: str) -> str:
    """Strip dtd/Todoist annotations: (30) time, [40] points, {60} estimate,
    and any trailing @project tag — leaving the bare task name."""
    s = re.sub(r"\s*\(\d+\)", "", s)
    s = re.sub(r"\s*\[\d+\]", "", s)
    s = re.sub(r"\s*\{\d+\}", "", s)
    s = re.sub(r"\s*@\S+", "", s)
    return s.strip()


def _norm_key(s: str) -> str:
    """Normalization key tolerant of dash/whitespace/case drift between the
    Toggl timer name and the task content (mirrors did-fast's _norm)."""
    return re.sub(r"[\s\-—–]+", " ", _clean_annotations(s)).strip().lower()


def fetch_short_names():
    """(Re)load dtd's short names from the task cache. Cheap local file read;
    refreshed at startup and on SIGUSR1 (when /did rewrites the cache)."""
    try:
        data = json.loads(TASK_QUEUE.read_text())
    except Exception:
        return
    out: dict[str, str] = {}

    def walk(o):
        if isinstance(o, dict):
            c, sh = o.get("content"), o.get("short")
            if c and sh:
                out[_norm_key(c)] = _clean_annotations(sh)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)
    if out:
        SHORT_NAMES.clear()
        SHORT_NAMES.update(out)
    # Same read also refreshes the 0neon due-date map (deferral detection for
    # the habit strip). A card without a due date maps to "" so it can never
    # satisfy the strictly-after-today test — it blocks hiding instead.
    dues: dict[str, list[str]] = {}
    cards: dict[str, list[tuple[str, str]]] = {}
    for t in data.get("0neon", []) or []:
        c = t.get("content")
        if c:
            dues.setdefault(_norm_key(c), []).append(t.get("due") or "")
            cards.setdefault(_norm_key(c), []).append(
                (str(t.get("id") or ""), t.get("due") or ""))
    HABIT_DUES.clear()
    HABIT_DUES.update(dues)
    HABIT_CARDS.clear()
    HABIT_CARDS.update(cards)
    WEEKLY_CARDS[:] = [(str(t.get("id") or ""), _clean_annotations(t["content"]).strip(),
                        t.get("due") or "", tuple(t.get("labels") or ()))
                       for t in data.get("1neon", []) or [] if t.get("content")]


def display_desc(desc: str) -> str:
    """Map a Toggl description to dtd's short name when one exists, else the
    description unchanged (habits and ad-hoc timers have no cached short)."""
    if not desc:
        return desc
    return SHORT_NAMES.get(_norm_key(desc), desc)


# ─── Renderers ─────────────────────────────────────────────────────────────

def _live_width() -> int:
    """Usable line width RIGHT NOW. WIDTH_HINT is fixed at startup, so a pane
    narrowed afterwards kept getting 64-column lines and the right-edge clock
    fell off (bug 2026-10-03: "make sure the time shows even if the window is
    small"). Never wider than WIDTH_HINT; narrower when the pane is."""
    try:
        if sys.stdout.isatty():
            cols = shutil.get_terminal_size().columns
            if cols > 1:
                return min(WIDTH_HINT, cols - 1)
    except Exception:
        pass
    return WIDTH_HINT


def _fit_clock_line(left: str, rights: list[str], width: int, fill: str = "─") -> str:
    """left + fill + right on one line of `width` display columns, where the
    right edge (the clock) is the part that must survive. `rights` runs from
    the fullest form to the minimal one (e.g. "Sat 10/3 08:58:48 " then
    "08:58:48 "): the first that fits beside an untruncated left wins;
    otherwise the minimal right is kept and the LEFT is truncated."""
    for right in rights:
        if dwidth(left) + dwidth(right) <= width:
            return left + fill * max(0, width - dwidth(left) - dwidth(right)) + right
    right = rights[-1]
    room = max(0, width - dwidth(right))
    left = truncate(left, room)
    return left + fill * max(0, room - dwidth(left)) + right


def _rel_day_label(offset: int) -> str:
    """The viewed day relative to today: 0 "today", -1 "yesterday", -3 "3d ago"."""
    if offset == 0:
        return "today"
    return "yesterday" if offset == -1 else f"{-offset}d ago"


_LOCAL_TAG: str | None = None


def _local_tag() -> str:
    """" · LOCAL <host>" when this janus is not the one on Ix (2026-11-22: a
    local fallback ran unnoticed for two days, reading that Mac's stale Neon
    file). janus normally lives in Ix's tmux; a local run still works (reads
    and writes go to Ix over ssh) but should never be mistaken for it."""
    global _LOCAL_TAG
    if _LOCAL_TAG is None:
        try:
            import socket
            _LOCAL_TAG = "" if neon_tabs.on_ix() else " · LOCAL " + socket.gethostname().split(".")[0].lower()[:14]
        except Exception:
            _LOCAL_TAG = ""
    return _LOCAL_TAG


def render_header() -> list[tuple[str, str]]:
    now = dt.datetime.now(_tz())
    # int(round()) at every 分 render site: the sheet now carries fractional
    # cells (variable-task minutes/7 → D=695.357142857143 live 2026-07-07), and
    # a float leaking into an f-string prints its full repr next to 分 — which
    # reads as concatenated garbage digits on the rule line.
    pts = STATE.today_points
    # Points chip leads the line (upper-left corner, 2026-08-17 per user
    # request) — the number you care about most gets first billing, ahead of
    # even the "janus" label.
    #
    # Gate on last_points_fetch, not on pts itself: `today_points` defaults to
    # 0 and stays there whenever fetch_points() has never completed a
    # successful Neon read (e.g. Excel unreachable on ix) — "if pts" treated
    # that identically to a genuine 0分 day and hid the chip either way, so a
    # standing fetch failure looked exactly like "no points yet," with no
    # visible sign anything was wrong (bug 2026-09-16: points chip missing
    # all morning while ix's Excel session was down; a confirmed 0分 read
    # should still render "0分", not vanish).
    pts_str = f"{int(round(pts))}分 · " if STATE.last_points_fetch else ""
    if STATE.neon_read_source == "none":         # the book did not answer, no Excel fallback (2026-12-12)
        pts_str = (f"{int(round(pts))}分" if STATE.last_points_fetch else "") + "⚠no book · "
    # Date sits immediately left of the wall clock at the right edge
    # (2026-08-17 per user request: date moved off the left side entirely,
    # paired with the clock instead of standing alone next to "janus").
    clock = f"{now:%H:%M:%S} "
    # The running process is behind the file on disk → tell the user to restart;
    # the whole header goes red so it can't be missed.
    # The clock is the part that must survive a narrow pane: the date drops
    # first, then the left text truncates (_fit_clock_line). A past-day view
    # keeps its viewed date, which is the point of that badge.
    width = _live_width()
    if _code_is_stale():
        left = f" {pts_str}janus · ⚠ RESTART — code updated "
        line = _fit_clock_line(left, [f"{now:%a %-m/%-d} " + clock, clock], width)
        return [("class:no_entry", line + "\n")]
    if STATE.day_offset == 0:
        left = f" {pts_str}janus{_local_tag()} "
        line = _fit_clock_line(left, [f"{now:%a %-m/%-d} " + clock, clock], width)
        return [("class:header", line + "\n")]
    # Viewing a past day: badge it with the RELATIVE day ("◀ yesterday",
    # "◀ 3d ago") so it's never mistaken for today; the viewed date itself
    # rides the right edge with the clock. The old badge read "◀ ⎋ today"
    # (a hint that Esc returns to today), which read as "this is today"
    # (JM 2026-11-26).
    viewed = view_now()
    left = f" {pts_str}janus · ◀ {_rel_day_label(STATE.day_offset)} ⎋ "
    line = _fit_clock_line(left, [f"{viewed:%a %-m/%-d} " + clock], width)
    return [("class:no_entry", line + "\n")]


# 0₦ (Neon habit) column → domain code, for coloring the habit strip the
# same way the rest of janus colors everything else (project_style/
# PROJECT_COLORS). This map is the color SOURCE — do not "fix" it by reading
# fills from the workbook: the only colored 0n row is row 2 (⊖分), whose red
# fills are penalty markers, not habit colors (tried 2026-07-21, turned
# 0l/0g red; user: "obviously green"). Seeded from did-fast.py's
# HABIT_PROJECT (the canonical 0₦→Toggl-project map) and extended with the
# rest of the 0n sheet's real columns; a few purely-internal bookkeeping
# columns (N color, ⎣∀clr, #) are skipped entirely rather than guessed at.
HABIT_COLOR_DOMAIN = {
    "睡觉": "睡觉", "cpap": "hcb", "wake up": "hcb", "i444": "i444", "i447": "i447",
    "charge": "infra", "tmrw": "g245", "2nd hci": "hci", "1st hci": "hci", "小洗": "hci", "大洗": "hci",
    "ibx s897": "s897", "新闻": "hcmc", "词汇": "hcmc", "night hcmc": "hcmc",
    "0t": "n156", "₦156": "n156", "0l": "g245", "0g": "g245",
    "stats i9": "i9", "notes": "i9", "ibx i9": "i9", "push": "i447", "teams": "i9",
    "slack github": "i9", "slack m5x2": "m5x2", "ibx m5x2": "m5x2", "m5x2 stats": "m5x2",
    "早餐": "hcb", "hiit": "hcb", "问学": "家", "xk20": "xk88", "xk22": "xk88",
    "xk26": "xk88", "qft": "hcm", "ontime": "xk87", "xk88": "xk88", "nvc": "xk87", "nvc + e": "xk87", "ص": "hcm",
    "o314": "hcm", "冥想": "hcm", "其他人": "hcm",
}
_HABIT_STRIP_SKIP = {
    "mee", "日", "n color", "⎣∀clr", "#",
    # User-requested exclusions (2026-07-20) — tracked in Neon, just not
    # wanted on this strip.
    "词汇", "slack github", "问学",
    # Retired 0n column (2026-11-24).
    "qft",
    # Kid time sums, not a daily need (JM 2026-11-30).
    "xk20", "xk22",
}

# Minimum-commitment habits: shown as a YTD standing (±N) instead of daily
# done/pending chips (user request 2026-07-21). The cells are the 0n summary
# cells the jm dashboard "2026" header cards read — keep in sync with
# CACHE_CARDS in tools/personal-dashboard/dashboard.py.
HABIT_YTD_CELLS = {
    "o314": "AQ375",
    "冥想": "AR375",
    "其他人": "AS375",
}
# Chip backgrounds: each its own purple, the same hues as the dashboard's
# cards (user request 2026-07-21: "different shades of purple", not
# standing-red/green).
HABIT_YTD_COLORS = {
    "o314": "#7c4dff",
    "冥想": "#aa00ff",
    "其他人": "#673ab7",
}


def _ytd_applescript_lines() -> str:
    """AppleScript snippet reading each HABIT_YTD_CELLS summary cell; appended
    to fetch_habits_today's script after a '||' marker, one '|'-terminated
    value per cell in dict order (a failed read contributes an empty field)."""
    lines = []
    for cell in HABIT_YTD_CELLS.values():
        lines.append(f'''    set yv to ""
    try
        set yv to (value of range "{cell}" of ws) as text
    end try
    set out to out & yv & "|"''')
    return "\n".join(lines)


def _dozen_applescript_lines(q_label: str, prev_q_label: str = "", week_dow: int = -1) -> str:
    """AppleScript appended to fetch_habits_today's script (after a third
    '||' marker): finds the hcbi sheet's row labeled q_label in column B —
    the current quarter's Daily Dozen summary row — and reads E:Y of that
    row plus the row below. The sheet splits the 11 Daily Dozen categories'
    Q<n> values across the two rows (odd E:O columns on the label row, even
    E:O columns on the row below); column Y on the label row holds the
    hcbp running Q<n> total, while column X's row BELOW the label
    (=SUM(X<label>:Y<label>), the combined hcbc+hcbp total) is read as
    "hcb" (HCBI_BEHIND_DOMAINS) — the label row's own X cell is the
    food-only subtotal and is deliberately not used here. Best-effort:
    a missing/renamed row just leaves this segment empty, same tolerance as
    the rest of this fetch.

    If prev_q_label is non-empty, a second independent search finds THAT
    quarter's row pair and appends its E:Y two-row block after a ";" (same
    "row1|row2" shape as the current quarter) so "hcb" (2026-09-06 per JM,
    matching the jm dashboard's CACHE_CARDS), the Daily Dozen deficits and
    "hcbp" (2026-10-01: on day one of Q4 the dozen read all-zero so no
    category showed, and hcbp showed Q4's lone -86 instead of the running
    1323-86) all carry Q<n-1>+Q<n> instead of resetting to zero at every
    quarter boundary. Kept as a separate try/search rather than
    folding into the block above so a missing prior-quarter row (e.g. Q1,
    with no Q0) degrades to "just this quarter" instead of losing the
    whole segment.

    If week_dow >= 0 (days since the hcb week's Thursday, 0-6), a third search finds the
    viewed day's hcbi row (B2:B500 by month/day, same match as the kcal read)
    and appends "^" + the week's day rows, Thursday (clamped to the first day
    row, 3) through that row, each "E,..,O,Y,Z,AA,W," and joined by "/" (W, the
    day's caffeine, last since 2026-12-14: it comes off the hcb:io chip and is
    its own). The
    nutrition bar's Daily Dozen, hcb:io and hcbp chips are this week's sums
    computed from those rows (JM 2026-12-12: "should show the weekly sums
    not annual sums"; see _parse_dozen_segment). It replaced the annual
    E384:P385 block that the Daily Dozen read from 2026-10-23, which went
    out after a "~"; a fresh marker so an old Ix publisher's "~annual" is
    never read as week rows.

    A final try appends "#" + the value of HCBI_HCB_TOTAL_CELL (hcbi!X388,
    the sheet's own combined hcb total) — "hcb" is read from there, never
    derived from the quarter rows (per JM 2026-10-01)."""
    prev_block = ""
    if prev_q_label:
        prev_block = f'''
    try
        set wsP to sheet "hcbi" of workbook "Neon分v12.2.xlsx"
        set pRow to 0
        set bValsP to value of range "B300:B450" of wsP
        repeat with i from 1 to (count of bValsP)
            set bv to ""
            try
                set bv to (item 1 of (item i of bValsP)) as text
            end try
            if bv is "{prev_q_label}" then
                set pRow to i + 299
                exit repeat
            end if
        end repeat
        if pRow > 0 then
            set tmpP to value of range ("E" & pRow & ":Y" & (pRow + 1)) of wsP
            set pRow1 to item 1 of tmpP
            set pRow2 to item 2 of tmpP
            set out to out & ";"
            repeat with i from 1 to (count of pRow1)
                set dv to ""
                try
                    set dv to (item i of pRow1) as text
                end try
                set out to out & dv & ","
            end repeat
            set out to out & "|"
            repeat with i from 1 to (count of pRow2)
                set dv to ""
                try
                    set dv to (item i of pRow2) as text
                end try
                set out to out & dv & ","
            end repeat
        end if
    end try'''
    week_block = ""
    if week_dow >= 0:
        # Day rows are contiguous, so Thursday is week_dow rows up. Only the
        # columns week_standing needs go over the wire (E..O, Y, Z, AA, W), so a
        # text cell elsewhere in the row can never shift them.
        week_block = f'''
    try
        set wsW to sheet "hcbi" of workbook "Neon分v12.2.xlsx"
        set wDates to value of range "B2:B500" of wsW
        set wRow to 0
        repeat with i from 1 to (count of wDates)
            set wc to item 1 of (item i of wDates)
            if wc is not missing value then
                try
                    if (month of wc as integer) = targetMonth and (day of wc) = targetDay then
                        set wRow to i + 1
                        exit repeat
                    end if
                end try
            end if
        end repeat
        if wRow > 0 then
            set wStart to wRow - {week_dow}
            if wStart < {_hs.FIRST_DAY_ROW} then set wStart to {_hs.FIRST_DAY_ROW}
            set tmpW to value of range ("E" & wStart & ":AA" & wRow) of wsW
            set out to out & "^"
            repeat with r from 1 to (count of tmpW)
                set wr to item r of tmpW
                if r > 1 then set out to out & "/"
                repeat with c in {{1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 21, 22, 23, 19}}
                    set dv to ""
                    try
                        set dv to (item (contents of c) of wr) as text
                    end try
                    set out to out & dv & ","
                end repeat
            end repeat
        end if
    end try'''
    return f'''    try
        set wsD to sheet "hcbi" of workbook "Neon分v12.2.xlsx"
        set qRow to 0
        -- A vertical B300:B450 range returns a list of ROWS (each a
        -- 1-element list, since it's one column wide) -- the same 2-level
        -- unwrap fetch_habits_today's own C3:C500 date search above uses,
        -- NOT a flat list of values (that shape only applies to a single
        -- ROW range like the header/data reads below).
        set bVals to value of range "B300:B450" of wsD
        repeat with i from 1 to (count of bVals)
            set bv to ""
            try
                set bv to (item 1 of (item i of bVals)) as text
            end try
            if bv is "{q_label}" then
                set qRow to i + 299
                exit repeat
            end if
        end repeat
        if qRow > 0 then
            set tmpD to value of range ("E" & qRow & ":Y" & (qRow + 1)) of wsD
            set dRow1 to item 1 of tmpD
            set dRow2 to item 2 of tmpD
            repeat with i from 1 to (count of dRow1)
                set dv to ""
                try
                    set dv to (item i of dRow1) as text
                end try
                set out to out & dv & ","
            end repeat
            set out to out & "|"
            repeat with i from 1 to (count of dRow2)
                set dv to ""
                try
                    set dv to (item i of dRow2) as text
                end try
                set out to out & dv & ","
            end repeat
        end if
    end try{prev_block}{week_block}
    try
        set wsT to sheet "hcbi" of workbook "Neon分v12.2.xlsx"
        set out to out & "#" & ((value of range "{HCBI_HCB_TOTAL_CELL}" of wsT) as text)
    end try'''


def _dozen_rows(raw: str) -> tuple[list[str], list[str]]:
    rows = raw.split("|")
    r1 = rows[0].split(",") if len(rows) > 0 else []
    r2 = rows[1].split(",") if len(rows) > 1 else []
    return r1, r2


def _dozen_cell(r1: list[str], r2: list[str], offset: int) -> str:
    """offset is 1-based within E:Y (E=1 .. Y=21); the value lives on
    whichever of the two rows is non-blank for that column."""
    v1 = r1[offset - 1].strip() if offset - 1 < len(r1) else ""
    v2 = r2[offset - 1].strip() if offset - 1 < len(r2) else ""
    return v1 or v2


def _num(s: str) -> float | None:
    try:
        return float(s.strip())
    except (ValueError, AttributeError):
        return None


def _kcal_int(raw: str | None) -> int | None:
    """hcbi!U as a whole number of kcal; None when unread/blank/not a number
    (the chip then stays off rather than showing a 0 the sheet doesn't)."""
    v = _num(raw) if raw is not None else None
    return int(round(v)) if v is not None else None


def _week_days(week_raw: str, day: dt.date) -> list:
    """The "^" week segment ("E..O,Y,Z,AA,W," per day, "/" between days, oldest
    first, ending on `day`) as habit_strip.week_standing's day tuples. A
    pre-2026-12-14 publisher sends no W: read as blank."""
    rows = [r.split(",") for r in week_raw.split("/")] if week_raw.strip() else []
    out = []
    for i, r in enumerate(rows):
        r = r + [""] * (15 - len(r))
        out.append((day - dt.timedelta(days=len(rows) - 1 - i), r[0:11], r[11], r[12], r[13], r[14]))
    return out


def _parse_dozen_segment(cur_raw: str, prev_raw: str = "", total_raw: str = "",
                         week_raw: str = "", day: dt.date | None = None,
                         today: dt.date | None = None) -> tuple[list[tuple[str, float]], dict[str, float]]:
    """(daily_dozen, hcbi_behind) from the hcbi segment.

    week_raw (JM 2026-12-12: "the nutrition bar ... should show the weekly
    sums not annual sums"): the "^" segment, this Thu-Wed hcb week's day rows
    through `day` (the viewed day; `today` is the real date, for the sheet's
    TODAY()-based hcbp charge). When present, every chip on the bar is a
    weekly figure from habit_strip.week_standing: each Daily Dozen category
    is SUM - DAYS*target over the week so far, blanks counting 0,
    "hcb" is the week's hcb:io ledger movement (SUM of the days' hcbi!C) and
    "hcbp" its hcbp part. The quarter rows and total_raw are then unused.

    Without it (the week read failed, or an older reply) the bar falls back
    to the pre-2026-12-12 sources: the current quarter's "row1|row2" E:Y
    block plus, when present, the previous quarter's block in the same
    shape, every figure the RUNNING Q<n-1>+Q<n> value — a category/domain
    counts as present when either quarter has a value. "hcbp" is column Y
    on either row. "hcb" is total_raw, the value of HCBI_HCB_TOTAL_CELL
    (hcbi!X388) — absent when that read failed, so the chip disappears
    rather than showing a number the sheet doesn't. A legacy prev segment
    that is a bare number (pre-2026-10-01 scripts emitted just the prior
    row-below X) is ignored."""
    if week_raw.strip() and day is not None:
        dozen, hcb, hcbp = _hs.week_standing(_week_days(week_raw, day), today or day)
        behind: dict[str, float] = {}
        if hcb is not None:
            behind["hcb"], behind["hcbp"] = hcb, hcbp
        return dozen, behind
    c1, c2 = _dozen_rows(cur_raw)
    if prev_raw and "|" not in prev_raw and "," not in prev_raw:
        p1, p2 = [], []
    else:
        p1, p2 = _dozen_rows(prev_raw) if prev_raw else ([], [])
    dozen: list[tuple[str, float]] = []
    for offset, key in enumerate(DAILY_DOZEN_ORDER, start=1):
        cur, prev = _num(_dozen_cell(c1, c2, offset)), _num(_dozen_cell(p1, p2, offset))
        if cur is None and prev is None:
            continue
        dozen.append((key, (cur or 0.0) + (prev or 0.0)))
    behind = {}
    hcb_total = _num(total_raw)
    if hcb_total is not None:
        behind["hcb"] = hcb_total
    hcbp_cur, hcbp_prev = _num(_dozen_cell(c1, c2, 21)), _num(_dozen_cell(p1, p2, 21))
    if hcbp_cur is not None or hcbp_prev is not None:
        behind["hcbp"] = (hcbp_cur or 0.0) + (hcbp_prev or 0.0)
    return dozen, behind


def fetch_habits_today():
    """Read today's 0₦ (Neon habits) row: EVERY habit (done and not-yet-done
    alike), in column order, for the two-row habit strip under the header
    (user request 2026-07-20). Best-effort: any failure just leaves the
    strip empty/stale, same tolerance as fetch_points."""
    try:
        now = view_now()
        q_label = f"Q{(now.month - 1) // 3 + 1}"
        # "hcb" is a running Q<n-1>+Q<n> total (2026-09-06 per JM) — no prior
        # quarter to add for Q1 (no "Q0" row on the sheet).
        _q_num = (now.month - 1) // 3 + 1
        prev_q_label = f"Q{_q_num - 1}" if _q_num > 1 else ""
        IX_OSA = str(Path.home() / ".claude/skills/_lib/ix-osa.sh")
        # BULK range reads only — the old shape (a per-row date loop up to
        # r500 + per-cell header/value reads) was ~580 individual AppleEvents
        # over ssh, which is the "habit strip takes ~2 minutes" class of slow
        # (same disease the ص skill had; fixed the same way 2026-07-21). This
        # shape is ~6 AppleEvents and returns in about a second.
        script = f'''tell application "Microsoft Excel"
    set ws to sheet "0n" of workbook "Neon分v12.2.xlsx"
    set targetMonth to {now.month}
    set targetDay to {now.day}
    set dateVals to value of range "C3:C500" of ws
    set todayRow to 0
    repeat with i from 1 to (count of dateVals)
        set cv to item 1 of (item i of dateVals)
        if cv is not missing value then
            try
                if (month of cv as integer) = targetMonth and (day of cv) = targetDay then
                    set todayRow to i + 2
                    exit repeat
                end if
            on error
                try
                    if (cv as text) = (targetMonth as text) & "/" & (targetDay as text) then
                        set todayRow to i + 2
                        exit repeat
                    end if
                end try
            end try
        end if
    end repeat
    if todayRow = 0 then return "ERR"
    -- Two-step unwrap on purpose: `item 1 of (value of range ... of ws)`
    -- compiles as an element specifier dispatched TO Excel and errors; a
    -- local temporary keeps the `item 1 of` in plain AppleScript.
    set tmpH to value of range "D1:AS1" of ws
    set hdrVals to item 1 of tmpH
    set tmpR to value of range ("D" & todayRow & ":AS" & todayRow) of ws
    set rowVals to item 1 of tmpR
    set out to ""
    repeat with i from 1 to (count of hdrVals)
        set hv to ""
        try
            set hv to (item i of hdrVals) as text
        end try
        set vv to ""
        try
            set vv to (item i of rowVals) as text
        end try
        set out to out & hv & "\\t" & vv & "|"
    end repeat
    set out to out & "|"
{_ytd_applescript_lines()}
    set out to out & "|"
{_dozen_applescript_lines(q_label, prev_q_label, (now.date() - _hs.week_start(now.date())).days)}
    -- Today's kcal (hcbi!U). Emitted as a TAGGED tail ("||kcal=N"), never
    -- a positional segment: the YTD cells above emit "v|" each, so one blank
    -- cell already yields "||" and shifts anything indexed by segment.
    set kv to ""
    try
        set wsK to sheet "hcbi" of workbook "Neon分v12.2.xlsx"
        set kDates to value of range "B2:B500" of wsK
        set kRow to 0
        repeat with i from 1 to (count of kDates)
            set kc to item 1 of (item i of kDates)
            if kc is not missing value then
                try
                    if (month of kc as integer) = targetMonth and (day of kc) = targetDay then
                        set kRow to i + 1
                        exit repeat
                    end if
                on error
                    try
                        if (kc as text) = (targetMonth as text) & "/" & (targetDay as text) then
                            set kRow to i + 1
                            exit repeat
                        end if
                    end try
                end try
            end if
        end repeat
        if kRow > 0 then
            set kv to (value of range ("U" & kRow) of wsK) as text
        end if
    end try
    set out to out & "||kcal=" & kv
    return out
end tell'''
        # The Neon book answers first, same as fetch_points (2026-11-22).
        _book_reply = neon_book_reads.habits(now.date(), list(HABIT_YTD_CELLS.values()), HCBI_HCB_TOTAL_CELL)
        if _book_reply is not None:
            proc = subprocess.CompletedProcess([], 0, _book_reply, "")
        elif not neon_book_reads.excel_fallback_ok():
            return                                   # stale Excel mirror (2026-12-12): keep the strip, points show ⚠
        else:
            proc = subprocess.run([IX_OSA], input=script, capture_output=True, text=True, timeout=15)
        # Stale-view guard (same race as fetch_points, 2026-07-24): if the
        # user navigated to another day while this ssh read was in flight,
        # committing would overwrite the newer day's strip with this one's.
        if view_now().date() != now.date():
            return
        if proc.returncode != 0 or proc.stdout.strip() in ("", "ERR"):
            return
        stdout = proc.stdout.strip()
        # Tagged kcal tail (2026-11-10): peeled off BEFORE the positional
        # split so it can never shift the ytd/dozen segment indexes.
        kcal_raw = None
        _km = re.search(r"\|\|kcal=([^|]*)$", stdout)
        if _km:
            kcal_raw, stdout = _km.group(1), stdout[:_km.start()]
        segs = stdout.split("||")
        raw = segs[0] if len(segs) > 0 else ""
        ytd_raw = segs[1] if len(segs) > 1 else ""
        dozen_raw = segs[2] if len(segs) > 2 else ""
        # Segment shape: <cur rows>[;<prev-quarter rows>][^<week day rows>][#<hcbi!X388>] (see
        # _dozen_applescript_lines) — peel the "#" total and the ";" prev
        # block off before the "|"-delimited dRow1/dRow2 parsing below.
        hcb_total_raw = ""
        if "#" in dozen_raw:
            dozen_raw, hcb_total_raw = dozen_raw.split("#", 1)
        week_raw = ""
        if "^" in dozen_raw:  # this week's day rows (2026-12-12)
            dozen_raw, week_raw = dozen_raw.split("^", 1)
        if "~" in dozen_raw:  # retired annual block (2026-10-23..12-12): an old publisher's, dropped
            dozen_raw = dozen_raw.split("~", 1)[0]
        prev_hcb_raw = ""
        if ";" in dozen_raw:
            dozen_raw, prev_hcb_raw = dozen_raw.split(";", 1)
        ytd: dict[str, float] = {}
        for name, val in zip(HABIT_YTD_CELLS, ytd_raw.split("|")):
            try:
                ytd[name] = float(val.strip())
            except ValueError:
                pass
        STATE.habits_ytd = ytd
        dozen, behind = _parse_dozen_segment(dozen_raw, prev_hcb_raw, hcb_total_raw, week_raw,
                                             now.date(), dt.datetime.now(_tz()).date())
        # Only what is still owed reaches the bar (JM 2026-12-16): weekly
        # figures drop a category whose week quota is met or that is a serving
        # ahead; the quarter fallback keeps its behind-only rule.
        n_week = len(_week_days(week_raw, now.date())) if week_raw.strip() else None
        STATE.daily_dozen = _hs.dozen_owed(dozen, n_week)
        STATE.hcbi_behind = behind
        STATE.hcbi_year = _num(hcb_total_raw) if week_raw.strip() else None
        STATE.hcbi_caf = _hs.week_caf(_week_days(week_raw, now.date()))
        STATE.hcbi_kcal = _kcal_int(kcal_raw)
        habits = []
        prayer: float | None = 0.0  # blank cell = 0 prayers so far, not "unknown"
        for chunk in raw.split("|"):
            if not chunk.strip():
                continue
            name, _, val = chunk.partition("\t")
            name = name.strip()
            # ص is a COUNTER (prayers so far today), not a done/pending
            # habit: captured for its own labeled "ص N" chip instead.
            if name == "ص":
                try:
                    prayer = float(val.strip())
                except ValueError:
                    pass
                continue
            # YTD-standing habits render as ±N chips (render_habits_today),
            # never as daily done/pending chips.
            if not name or name.lower() in _HABIT_STRIP_SKIP or name.lower() in HABIT_YTD_CELLS:
                continue
            val = val.strip()
            if not val:
                habits.append((name, None))  # blank -> not done yet (pending row)
                continue
            try:
                v = float(val)
            except ValueError:
                habits.append((name, None))  # unparseable -> treat as pending, not done
                continue
            if v == 0:
                # An EXPLICIT zero (as opposed to a blank cell) means the habit
                # was deliberately marked N/A today -- distinct from "not done
                # yet" (user request 2026-07-20: "if CPAP is marked zero in
                # neon (not blank) it shouldn't show up"). Excluded from BOTH
                # rows entirely, not just the done row.
                continue
            habits.append((name, v))
        STATE.habits_today = habits
        STATE.prayer_count = prayer
    except Exception:
        pass


def _habit_chip_style(name: str) -> str:
    """Solid background chip, white text — the color alone (no name label)
    is the identifier, so ~20-30 habits fit across two lines instead of ~10
    (user request 2026-07-20: "don't want... the names... make the color
    the background color... white [text]... fit the ~20-30 categories").
    Fills come from the DOMAIN map (0l/0g green as g245, etc.), NOT the
    workbook: the 0n sheet's row-2 (⊖分) red fills looked like per-habit
    colors but are penalty markers — sourcing them turned 0l/0g red (tried
    and reverted 2026-07-21). An unmapped habit still gets a visible
    (neutral gray) chip rather than no background at all — a value with no
    chip around it would read as plain text, breaking the "everything here
    is a colored chip" scan."""
    hexv = PROJECT_COLORS.get(HABIT_COLOR_DOMAIN.get(name.lower(), ""))
    return f"bold bg:{hexv or '#444444'} #ffffff"


# 0n habit columns whose Todoist card carries a different name, so a lookup by
# the column name finds no card and a delay on the card never hid the chip
# (2026-11-22: xk20/xk22 stayed up with 轩轩中文/琪琪中文 delayed to 14:00).
# Mirrors the one-column entries of did-fast.py's SPLIT_HABITS (a parity test
# pins the two together). `bigs` is left out: it fed both columns and has no
# card any more.
HABIT_CARD_ALIASES: dict[str, tuple[str, ...]] = {
    "xk20": ("轩轩中文",),
    "xk22": ("琪琪中文",),
}


def _habit_card_keys(name: str) -> list[str]:
    """Normalized HABIT_DUES / HABIT_CARDS keys for a habit column: its own
    name plus any differently-named card that feeds it."""
    key = _norm_key(name)
    return [key] + [_norm_key(a) for a in HABIT_CARD_ALIASES.get(key, ())]


def _habit_deferred(name: str) -> bool:
    """True when the habit's 0neon Todoist card(s) have ALL been pushed past
    today — i.e. the habit was deferred, so it can't be completed today and
    shouldn't clutter the pending row (user request 2026-07-21: "if a task
    has been deferred (such as xk22, xk20 today) it doesn't show up").

    Only the strictly-after-today direction hides: a card due today or
    overdue is still doable. A habit with a VALUE today never reaches this
    check (it renders in the done row regardless). Recurring cards completed
    today also sit at due=tomorrow, but their habit has a value by then, so
    the pending row never asks about them. Cards match by cleaned content;
    the deferred one-off copy ("xk22 7.21") drops out of the match, which is
    fine — the advanced parent card carries the decision. Past-day views
    skip the check: the cache only describes today."""
    if STATE.day_offset != 0:
        return False
    return _card_deferred(name)


def _card_deferred(name: str) -> bool:
    """_habit_deferred's test, whatever day the timeline is showing."""
    dues = [d for k in _habit_card_keys(name) for d in HABIT_DUES.get(k, [])]
    if not dues:
        return False
    today = dt.datetime.now(_tz()).date().isoformat()
    return all(d[:10] > today for d in dues)


BLOCK_SNOOZE = Path.home() / ".local/state/jm/dtd-block-snooze.json"
# Every host mirrors its own snooze file here (Syncthing); dtd unions them
# (tools/dtd/dtd.py _snoozed_ids) and so must this, or a delay made in dtd on
# one Mac never reaches a janus running on another (2026-11-22: 1st hci and
# both 中文 cards delayed on Straylight, all three still on Ix's strip).
SNOOZE_MIRROR_DIR = Path.home() / "vault" / "z_ibx"
SNOOZE_TTL = 2.0   # seconds between directory scans; this runs on every repaint
_snooze_cache: dict = {"sig": None, "at": 0.0, "docs": []}


def _snooze_docs() -> list[dict]:
    """Raw {date, snoozes} dicts from this host's snooze file and every
    host's mirror. Cached on each file's (mtime_ns, size) and rescanned at
    most every SNOOZE_TTL. The date is NOT judged here: a janus left running
    past midnight would otherwise keep yesterday's delays hiding today's
    habits, so _snoozed_card_ids gates on it at read time."""
    now_m = time.monotonic()
    if _snooze_cache["sig"] is not None and now_m - _snooze_cache["at"] < SNOOZE_TTL:
        return _snooze_cache["docs"]
    paths = [BLOCK_SNOOZE]
    try:
        paths += sorted(SNOOZE_MIRROR_DIR.glob("dtd-block-snooze-*.json"))
    except OSError:
        pass
    sig = []
    for path in paths:
        try:
            st = path.stat()
        except OSError:
            continue
        sig.append((str(path), st.st_mtime_ns, st.st_size))
    sig = tuple(sig)
    if sig != _snooze_cache["sig"]:
        docs = []
        for spath, _m, _sz in sig:
            try:
                data = json.loads(Path(spath).read_text())
            except Exception:
                continue          # mid-sync or partial mirror: skip it
            if isinstance(data, dict):
                docs.append(data)
        _snooze_cache["docs"] = docs
        _snooze_cache["sig"] = sig
    _snooze_cache["at"] = now_m
    return _snooze_cache["docs"]


def _snoozed_card_ids(now: dt.datetime | None = None) -> set[str]:
    """Todoist card ids still delayed right now, on any host. dtd stores a
    block delay as an hour of day and a minute or free-form delay as an
    absolute epoch; anything over 24 is the epoch. A card is hidden while ANY
    host still holds it, the same union dtd's own list applies."""
    now = now or dt.datetime.now(_tz())
    today = now.date().isoformat()
    out: set[str] = set()
    for data in _snooze_docs():
        if data.get("date") != today:
            continue
        for cid, v in (data.get("snoozes") or {}).items():
            try:
                still = now.timestamp() < float(v) if float(v) > 24 else now.hour < int(v)
            except (TypeError, ValueError):
                continue
            if still:
                out.add(str(cid))
    return out


def _habit_block_snoozed(name: str) -> bool:
    """True when every one of the habit's cards still due today is delayed in
    dtd (ctrl-v block, minute or free-form delay, on any host) to a time that
    hasn't come yet: the same hide-until-then rule dtd's own list applies,
    mirrored onto the habit strip (user request 2026-07-27: "tasks that are
    delayed for a different block don't show up in the 1st few rows"; widened
    2026-11-22 to other hosts' delays, epoch delays and aliased cards).
    Reappears on its own once the time arrives."""
    if STATE.day_offset != 0:
        return False
    return _card_snoozed(name)


def _card_snoozed(name: str) -> bool:
    """_habit_block_snoozed's test, whatever day the timeline is showing."""
    now = dt.datetime.now(_tz())
    today = now.date().isoformat()
    todays = [cid for k in _habit_card_keys(name)
              for cid, due in HABIT_CARDS.get(k, [])
              if cid and (due or "")[:10] <= today]
    if not todays:
        return False
    snoozed = _snoozed_card_ids(now)
    return all(cid in snoozed for cid in todays)


def _habit_delayed_today(name: str) -> bool:
    """The habit's card is pushed past today or delayed in dtd to a later
    time today: what keeps a chip off the strip's pending line. The 0n tab's
    today row asks the same question (JM 2026-12-03: "mirror the way it shows
    on the main page, if a habit is delayed, then it doesn't show up on
    current day"); its today is always today, so the timeline's day offset
    does not apply."""
    return _card_deferred(name) or _card_snoozed(name)


NEON.hide_today = _habit_delayed_today


def _neon_weekly_chips() -> dict:
    """{"M/D": [(name, style)]} for the 0n tab: every open 1n card on the day
    it was due, today or earlier (JM 2026-12-03: "add the 1n tasks that were
    due that day if they are not complete"). Open cards only, so a completed
    one is gone; an overdue one stays on its own day. A card due today and
    delayed in dtd to later today is left out, as the daily habits are. The
    chip takes its domain's colour from the card's labels."""
    now = dt.datetime.now(_tz())
    today = now.date()
    snoozed = _snoozed_card_ids(now)
    out: dict = {}
    for cid, name, due, labels in WEEKLY_CARDS:
        try:
            d = dt.date.fromisoformat(due[:10])
        except ValueError:
            continue
        if d > today or (today - d).days > 300 or (d == today and cid in snoozed):
            continue
        hexv = next((PROJECT_COLORS[l] for l in labels if l in PROJECT_COLORS), "#444444")
        out.setdefault(f"{d.month}/{d.day}", []).append((name, f"bg:{hexv} {neon_tabs._ink(hexv)}"))
    return out


NEON.day_chips = _neon_weekly_chips


def _habit_row(chips: list[tuple[str, str]], budget: int = WIDTH_HINT) -> list[tuple[str, str]]:
    """Fit as many chips as `budget` allows onto ONE row; drop the rest
    (each of the two habit rows is its own single line, not a wrap group)."""
    row: list[tuple[str, str]] = []
    w = 0
    for sty, text in chips:
        cw = dwidth(text)
        if w + cw > budget:
            break
        row.append((sty, text))
        w += cw
    return row


def _pack_number_chips(chips: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """A row of bare-number chips renders back to back with NO gap when
    adjacent chips differ in color — the color change itself is the visual
    separator — but keeps a single space between adjacent chips that share a
    color (a domain covering multiple habits, e.g. i9: stats/notes/push/
    teams all render blue), else two same-color numbers read as one merged
    number (user request 2026-08-07: "push=3" next to "teams=45" must not
    become "345")."""
    out: list[tuple[str, str]] = []
    prev_style = None
    for sty, text in chips:
        if prev_style is not None and sty == prev_style:
            text = " " + text
        out.append((sty, text))
        prev_style = sty
    return out


def render_habits_today(bo_emojis: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """Two-line strip under the header, today's Neon habits (2026-07-20),
    reworked 2026-08-07:
    - line 1: every habit with a value today, as solid-background chips —
      just the number, packed via _pack_number_chips (no gap between
      differently-colored numbers, one space between same-colored ones) —
      immediately followed (same line, no separator) by every habit WITHOUT
      a value yet, as the bare habit NAME in its domain-colored chip style
      ("still open").
      2026-12-12: the year's "hcb:io ±N" standing (hcbi!X388) sits between
      the YTD standings and the pending names.
    - line 2: this week's Daily Dozen (hcbi sheet) — the weekly delta on
      the category's fill, for each category still owed (delta under 1 and
      the week's quota not yet met; 2026-12-16), followed by the labeled
      overall "hcb" standing (always, signed — HCBI_ALWAYS_SHOWN) and a
      "behind" chip for any other HCBI_BEHIND_DOMAINS total that's negative.
    - line 3 (2026-09-17): today's 分 by domain, one padded cell per 0分
      column P:Y in sheet order/fills — see _domain_pts_chips — closed by
      the ص prayer counter (2026-11-22).
    2026-11-22: line 1 lost its leading -1n score chip and the prayer
    counter, and hides habits whose card is delayed in dtd on any host.
    Each line independently drops whatever doesn't fit in WIDTH_HINT."""
    if not (STATE.habits_today or STATE.habits_ytd or STATE.daily_dozen
            or STATE.hcbi_behind or STATE.hcbi_year is not None
            or STATE.domain_points):
        return []
    # An explicit zero is already filtered out at fetch time -- here it's
    # just "has a value" (done) vs. "blank" (v is None, pending) that split
    # the two rows.
    # No -1n score chip here any more (JM 2026-11-22: "What is the remaining
    # '1'? Not sure we need that"): it was the current block's ritual score, a
    # bare number that read as noise, and the block line already shows it.
    # `bo_emojis` stays in the signature for the callers that pass it.
    # Done habits don't render either (JM 2026-11-10: "only show the -1n tasks
    # that are not done"), so line 1 is purely what is still open.
    # Minimum-commitment habits: one ±N YTD-standing chip each (same numbers
    # as the jm dashboard "2026" header cards) on the pending line BEFORE the
    # pending 0neon names, each in its own purple (HABIT_YTD_COLORS —
    # user-requested order + palette 2026-07-21). Only shown while the queue
    # is at or below zero — a positive standing means nothing is owed, and
    # hiding it keeps this a pure "what's left to do" list (user request
    # 2026-07-24).
    # The YTD chips lead line 1 (JM 2026-12-05: "add the cache for 其他人，
    # 冥想，and o314 to the top of the list"), so a crowded line drops a
    # pending name before it drops a standing.
    pending_chips = [(f"bold bg:{HABIT_YTD_COLORS.get(name, '#7c4dff')} #ffffff",
                      f"{name} {v:+g} ")
                     for name, v in STATE.habits_ytd.items() if v <= 0]
    # The year's hcb:io standing, always and signed, as line 2's week chip is.
    if STATE.hcbi_year is not None:
        pending_chips.append((f"bold bg:{HCBI_BEHIND_DOMAINS['hcb']} #ffffff",
                              f"{HCBI_CHIP_LABEL['hcb']} {int(round(STATE.hcbi_year)):+d} "))
    pending_chips += [(_habit_chip_style(name), f"{name} ")
                      for name, v in STATE.habits_today
                      if v is None and not _habit_deferred(name)
                      and not _habit_block_snoozed(name)]
    # ص prayer counter: always-visible labeled chip ("ص 3"), a count rather
    # than a done/pending habit (user request 2026-07-27). It closes line 3,
    # the 分-by-domain row (JM 2026-11-22: "for the prayers, we can put that
    # down in the third row"), which leaves line 1 as only what is still
    # open. Its width is reserved below so a full row drops a domain cell
    # before it drops the counter (the 2026-08-30 "always-visible silently
    # wasn't" bug, when it was packed last on a crowded line 1).
    prayer_chip = None
    if STATE.prayer_count is not None:
        prayer_chip = (_habit_chip_style("ص"), f"ص {STATE.prayer_count:g} ")
    # One chip per category still owed: the week's delta on the category's
    # fill (JM 2026-12-16: "show the color if the delta is <1"; the bare
    # blocks that followed were a misreading, numbers back 2026-12-19). A
    # category a serving or more ahead is dropped. A blank cell follows each
    # chip, since two of the fills are near-identical reds and "-3-6" back to
    # back would read as one number.
    dozen_chips = []
    for key, v in STATE.daily_dozen:
        if v < 1:
            dozen_chips += [(f"bold bg:{DAILY_DOZEN_COLORS.get(key, '#444444')} #ffffff", _hs.dozen_text(v)), ("", " ")]
    # "hcb" is the overall standing and stays up whatever its sign
    # (HCBI_ALWAYS_SHOWN); "hcbp" is a behind chip, negative only.
    dozen_chips += [(f"bold bg:{color} #ffffff", f"{HCBI_CHIP_LABEL.get(name, name)} {int(round(STATE.hcbi_behind[name])):+d} ")
                    for name, color in HCBI_BEHIND_DOMAINS.items()
                    if name in STATE.hcbi_behind
                    and (name in HCBI_ALWAYS_SHOWN or STATE.hcbi_behind[name] < 0)]
    # The week's caffeine, signed, beside the io it used to sit inside (JM
    # 2026-12-14: "add a caffeine sum that goes on the main janus chip").
    if STATE.hcbi_caf is not None:
        dozen_chips.append((f"bold bg:{_hs.CAF_COLOR} #ffffff", f"caf {int(round(STATE.hcbi_caf)):+d} "))
    habit_row = _habit_row(pending_chips)
    # Today's calories close the hcb line as a labeled chip (JM 2026-11-10).
    # Its width is reserved like the prayer chip's: appended last and packed
    # with the rest, a crowded dozen row would drop it first (the 2026-08-30
    # prayer-chip bug).
    kcal_chip = None
    if STATE.hcbi_kcal is not None:
        kcal_chip = (f"bold bg:{PROJECT_COLORS['hcb']} #ffffff", f"kcal {STATE.hcbi_kcal:d} ")
    reserve2 = dwidth(kcal_chip[1]) if kcal_chip else 0
    dozen_row = _habit_row(dozen_chips, budget=max(0, WIDTH_HINT - reserve2))
    if kcal_chip:
        dozen_row.append(kcal_chip)
    reserve3 = dwidth(prayer_chip[1]) if prayer_chip else 0
    pts_row = _habit_row(_domain_pts_chips(), budget=max(0, WIDTH_HINT - reserve3))
    if prayer_chip:
        pts_row.append(prayer_chip)
    out: list[tuple[str, str]] = []
    for chips in (habit_row, dozen_row, pts_row):
        if chips:
            out.extend(chips)
            out.append(("", "\n"))
    return out


def _domain_pts_chips() -> list[tuple[str, str]]:
    """Line 3 of the habit strip: today's 分 per domain as one padded cell
    each, in the sheet's own P:Y order and fills (DOMAIN_PTS_ROW) — the
    same look as the 0分 row in Excel. Every domain is drawn, zeros and
    negatives included, so the row is positionally readable; nothing until
    the first trusted read of the day."""
    dp = STATE.domain_points
    if not dp:
        return []
    return [(f"bold bg:{color} #ffffff", f" {dp.get(label, 0):d} ")
            for label, color in DOMAIN_PTS_ROW]


def render_current() -> list[tuple[str, str]]:
    cur = STATE.current
    if not cur:
        return [("class:idle", " (no timer running)\n")]
    desc = cur.get("description") or "(no description)"
    pid = cur.get("project_id")
    code = toggl_project_code(pid, desc)
    try:
        st = dt.datetime.fromisoformat(cur.get("start", "")).astimezone(_tz())
        elapsed_s = int((dt.datetime.now(_tz()) - st).total_seconds())
    except Exception:
        elapsed_s = 0
    line = f" ▶ {desc}"
    if code:
        line += f"  · {code}"
    line += f"   {fmt_dur_live(elapsed_s)}\n"
    style = project_style(code) or "class:running"
    return [(f"bold {style}".strip(), line)]


def section_rule(label: str, focus: bool = False, pts: int = 0) -> list[tuple[str, str]]:
    """Full-width rule line. If pts is given, render it right-justified in
    bold white so the day's 分 are scannable at a glance."""
    s = f"─ {label} "
    cls = "class:focus_rule" if focus else "class:rule"
    pts_str = f" {int(round(pts))}分" if pts else ""  # never print a float repr
    trail = max(0, WIDTH_HINT - dwidth(s) - dwidth(pts_str))
    out: list[tuple[str, str]] = [(cls, s + "─" * trail)]
    if pts_str:
        out.append(("bold #ffffff", pts_str))
    out.append((cls, "\n"))
    return out


def _read_block_emojis(now: dt.datetime | None = None) -> dict[str, str]:
    """Read build order file, return {branch_char: ``₦N`` points label} for
    today's blocks (the stamped rituals' -1₦ score — see _ritual_pts_label).

    The build order pre-stamps future block headers (☀️ prayer, 🎯 goal, ✅ done,
    etc.) for the whole day, so a ritual cannot legitimately be "done" in a block
    that hasn't started yet. Drop any block whose start hour is still in the
    future, keeping the in-progress block (start_hour <= now). Without this,
    render_evening() shows prayer/tasks completed for obviously-future blocks."""
    try:
        text = BUILD_ORDER.read_text()
    except Exception:
        return {}
    now = now or view_now()
    block_start = {name: sh for name, sh, _eh in BLOCKS}
    result = {}
    in_section = False
    for line in text.splitlines():
        if line.strip().startswith("## -1₲"):
            in_section = True
            continue
        if in_section and line.startswith("## "):
            break
        if not in_section:
            continue
        if line.startswith("- ") and not line.startswith("    "):
            tail = line[2:].strip()
            if tail:
                branch = tail[0]
                sh = block_start.get(branch)
                if sh is not None and is_future_block(sh, now):
                    continue  # block hasn't started yet
                emojis = "".join(ch for ch in BLOCK_EMOJIS if ch in tail)
                label = _ritual_pts_label(emojis)
                if label:
                    result[branch] = label
    return result


def _gap_alarm_on(now: dt.datetime | None = None) -> bool:
    """Half-second on/off toggle for the past-untracked-time alarm. Animated by
    the app's 0.1s refresh_interval — same cadence as the NO TIME ENTRY cursor.
    Past empty stretches pulse a solid red block↔plain red text on this so
    untracked time nags."""
    t = (now or dt.datetime.now(_tz())).timestamp()
    return int(t * 2) % 2 == 0


def _gap_label(end_dt: dt.datetime, dur_min: int) -> str:
    """'empty → HH:MM (Nm)': says the word "empty" and states the gap's END
    time explicitly, so a gap row is never just inferred from dash texture
    (user report 2026-07-11: "doesn't tell me when the empty block began or
    end, just infers with flashing"). The START time is deliberately omitted —
    every caller's own time column/prefix already shows it, and repeating it
    ate the label's width budget in narrow panes, truncating away the one new
    fact (the end time) this label exists to add."""
    return f"empty → {end_dt:%H:%M} ({fmt_dur(dur_min)})"


def _gap_fill(label: str, width: int) -> str:
    """The gap label, truncated to width, then a ┄ dash fill for the
    remainder — not blank padding. The 2026-07-11 redesign (see _gap_label)
    dropped the dash fill entirely, and the label sitting in an otherwise
    blank row read as floating text rather than a highlighted bar (user
    report 2026-07-12: "add back the lines for each block"). Restores the
    dash texture while keeping the explicit "empty → HH:MM (Nm)" wording."""
    t = truncate(label, width)
    rem = width - dwidth(t)
    if rem <= 1:
        return t + " " * max(0, rem)
    return t + " " + "┄" * (rem - 1)


# Placeholder timer labels — tracked time the user hasn't actually categorized.
# These nag (pulse red↔grey, exactly like empty/gap time) until relabelled.
_PLACEHOLDER_LABELS = {"generic placeholder", "?"}

# Descriptions that are NEVER merged with a same-desc neighbour: each "?" is
# a distinct unknown to be identified on its own (user report 2026-09-19:
# two "?" entries of 33m and 44m rendered as one 78m row). "generic
# placeholder" too (user request 2026-10-12): back-to-back placeholders are
# on-the-go markers, each to be filled in separately afterwards.
_NO_MERGE_LABELS = _PLACEHOLDER_LABELS


def _mergeable_desc(desc: str | None) -> bool:
    return (desc or "").strip().lower() not in _NO_MERGE_LABELS


def _is_placeholder(label: str) -> bool:
    """Whether a timer label is an uncategorized placeholder. Tolerates the
    trailing ' · code' suffix and (N)/[N] annotations so it matches however the
    label was formatted for display."""
    if not label:
        return False
    base = label.split(" · ")[0].strip()
    return _clean_annotations(base).lower() in _PLACEHOLDER_LABELS


def _placeholder_style(now: dt.datetime | None = None) -> str:
    """The same red↔grey pulse empty time uses, for placeholder rows."""
    return "class:no_entry" if _gap_alarm_on(now) else "class:idle"


def _gutter(hh: int, mm: int, slot_min: int) -> tuple[str, str]:
    """1-char busy-bar cell for a row's slot: ▍ when an opaque calendar
    event covers any of it, blank when meeting-free — the day's meeting load
    as a scannable barcode down the left of every card (user request
    2026-07-27, "suggestion 3"). Replaces the single space that always sat
    between the time column and the row body, so no width budget changes."""
    try:
        s = view_now().replace(hour=hh, minute=mm, second=0, microsecond=0)
    except ValueError:
        return ("class:time", " ")
    e = s + dt.timedelta(minutes=slot_min)
    busy = any(ev["start_dt"] < e and ev["end_dt"] > s
               for ev in STATE.events
               if not (ev.get("transparency") == "transparent" or ev.get("all_day")))
    return ("class:gutter_busy", "▍") if busy else ("class:time", " ")


def _abbrev_tcol(hh: int, mm: int, prev_hour: int | None) -> tuple[str, int]:
    """Time column for a body row, abbreviated. Full ``HH:MM`` when the hour
    differs from the row above; otherwise minutes-only ``  :MM`` indented two so
    the colon aligns under the hour column. No leading pad (col 0). Returns
    (text, hour-to-carry-forward)."""
    if prev_hour is not None and hh == prev_hour:
        return f"  :{mm:02d}", prev_hour
    return f"{hh:02d}:{mm:02d}", hh


def _compact_block_lines(blk_name, blk_sh, picks, pts, emojis, cont=None,
                         is_future=False, max_rows: int = 3,
                         track_selection: bool = False) -> list[tuple[str, str]]:
    """Render one block as a header (``午:00``) + ``max_rows`` body rows.

    Header is the block's :00 slot. A FUTURE block carries its dominant upcoming
    event inline with the duration as ``(N)`` minutes (``午:00 standup (60)``);
    a PAST block shows points right-aligned and keeps the header bare. The
    block's -1₦ score (``₦N``, Radioactive) rides the RIGHT edge — beside the
    分 on a past block, after the duration on a future head. Body rows
    are the block's later slot marks (30-min at the default max_rows=3, matching
    the original 3-row card; 15-min when max_rows > 3 — the focus band's wider
    cards, which also include the :00 slot in the marks since a real entry there
    no longer has the header to lean on): each shows an entry (label + duration)
    when one starts in that slot, else just the faint time. The
    hour prints only when it rolls over (``13:00`` then ``  :30``). Future
    durations read ``(N)``, past ones ``Nm``. Labels arrive Haiku-shortened
    (event_title / dtd short names); truncate is only the width fallback.

    picks: normalized items {start_dt, time_str, label, style, dur_min[, is_gap]},
    chronological. cont is accepted for signature compatibility but no longer
    drawn — empty marks render as just the time (per the block redesign).
    """
    out: list[tuple[str, str]] = []
    # 15/30-min grid resolution — needed by the busy-bar gutter cells on the
    # header rows too, so computed before either header branch.
    slot_min = 15 if max_rows > 3 else 30
    # Set by the past-block branch below when its head0 rides the header from
    # a slot other than :00 (2026-08-06); stays None/blk_sh on the is_future
    # branch, which never vacates :00. Must default here (not just in that
    # branch) — the body/mark-fill section past the header if/else, and the
    # prev_hour seed for body-row abbreviation, are both shared by both
    # branches.
    vacated_00 = None
    header_hour = blk_sh
    # Start (minutes past midnight) of a head0 promoted from a later slot;
    # empty marks before it are dropped so the card stays chronological.
    head_floor = None

    # ── header: the block's :00 slot ──
    # Free rows never ride the header: the header's event slot belongs to the
    # block's dominant MEETING; a fully-free future block keeps its bare
    # header and shows its free stretch as an ordinary body row.
    non_free = [p for p in picks if not p.get("is_free")] if is_future else []
    if is_future and non_free:
        head = non_free[0]
        body_picks = [p for p in picks if p is not head]
        left = f"{blk_name}:00 "
        neon_tail = f" {emojis}" if emojis else ""
        dur = f"({head['dur_min']})"
        # The header row is labelled :00, but the dominant event riding it may
        # start later in the block — without its own time an 11:00 meeting
        # reads as filling 午 from 10:00. Print the full start time whenever
        # the event isn't exactly at the block's :00.
        hs = head["start_dt"]
        tpfx = "" if (hs.hour, hs.minute) == (blk_sh, 0) else f"{hs:%H:%M} "
        avail = max(1, WIDTH_HINT - dwidth(left) - dwidth(tpfx) - dwidth(dur)
                    - dwidth(neon_tail) - 1)
        label = truncate(head["label"], avail)
        # The event cursor must reach the HEAD pick too, not just body rows:
        # a future block's single/dominant event is riding the header line
        # (this branch), never `rows` — without this it was structurally
        # unselectable (user report 2026-07-15: "still can't select... future
        # calendar entries", since the next focus block's only event is
        # almost always its head).
        head_key = _event_key(head["event"]) if track_selection and head.get("is_event") else None
        head_selected, head_click, head_marker = _row_selection(head_key)
        if track_selection and head.get("is_event"):
            STATE.visible_events.append(head["event"])
        if head_selected:
            head_sty = f"bold {head['style']}".strip() + " bg:#3a3a3a" if head["style"] else "class:selected_bg"
            left_sty = "class:selected_accent"
            time_sty = "class:selected_accent"
            dur_sty = "class:selected_bg"
        else:
            head_sty = _placeholder_style() if _is_placeholder(head["label"]) else (head["style"] or "class:future")
            left_sty = "class:dim"
            time_sty = "class:time"
            dur_sty = "class:dim"
        # Duration sits right after the label: `午:00 11:00 GamePass sync (60)`.
        # ₦N trails at the line's end in Radioactive — right side with the
        # numbers, not after the block name (user request 2026-07-21), and it
        # keeps its accent even under the selected-header styling.
        # The gutter cell replaces the space after "巳:00" (budgeted via
        # dwidth(left), which still includes it — same 1-char width).
        out.extend(head_marker)
        out.append(_frag(left_sty, f"{blk_name}:00", head_click))
        out.append(_frag(*_gutter(blk_sh, 0, slot_min), head_click))
        # Header-riding events right-justify like every other calendar row
        # (user request 2026-07-28): block name left, event at the right edge.
        out.append(_frag("class:selected_bg" if head_selected else "",
                         " " * max(0, avail - dwidth(label)), head_click))
        if tpfx:
            out.append(_frag(time_sty, tpfx, head_click))
        out.append(_frag(head_sty, label, head_click))
        out.append(_frag(dur_sty, f" {dur}", head_click))
        if neon_tail:
            out.append(_frag(NEON_PTS_STYLE, neon_tail, head_click))
        out.append(_frag(dur_sty, "\n", head_click))
    else:
        body_picks = picks
        pts_str = f"{int(round(pts))}分" if pts else ""  # never print a float repr
        zero = not pts and _block_zero_closed(blk_name, blk_sh)
        if zero:
            pts_str = "0分"
        # The -1n score sits at the RIGHT edge beside the block's 分, not after the block
        # name (user request 2026-07-21: "in the block lines... not in the
        # header"): `辰:00              ₦9 73分`.
        right = f"{emojis} {pts_str}" if emojis and pts_str else (emojis or pts_str)
        # The FIRST real item in the block rides the header line instead of
        # duplicating a body row right under it (user request 2026-07-30:
        # "Shouldn't XBOX Developer be on the 未 line rather than repeating
        # it?"; widened 2026-08-06: "every hour/block :00 doesn't need to be
        # its own line" — a block whose :00 slot was a now-deleted calendar
        # event used to leave a bare "未:00" header AND demote the real next
        # entry (e.g. -1g at 12:15) to an abbreviated "  :15" body row two
        # lines down. Now the header adopts whichever real entry is
        # chronologically first (picks arrive pre-sorted), labelled with ITS
        # OWN start time (`未:15`, or `未 13:05` if it falls in the block's
        # second hour) instead of always the literal `blk:00`. Deliberately
        # NOT the is_future branch's "blk:00 HH:MM label" convention above —
        # the user's own example was explicit that the block name's own
        # suffix changes, not an inline time prefix.
        # Free/gap bars keep their own body rows — the header's slot belongs
        # to a tracked entry, a meeting, or the sleep-spillover item.
        # A non-sleep spillover (_block_spill_items, is_spill) is EXCLUDED
        # from this promotion too (user report 2026-08-07): it already rode
        # the header/a row of the block it actually started in, so letting it
        # win here just duplicates that entry — the header should promote to
        # the first genuinely NEW entry of this block instead (e.g. 戌:10
        # 冥想, not 戌:00 bball when bball is really 酉:47's spillover).
        # 2026-09-17 ("the first time entry in this block should be 未:10"):
        # the header takes the block's chronologically FIRST row of any
        # kind — a tracked entry, a meeting, an untracked gap, a free
        # stretch — except a spill (see below). A gap/free head renders in
        # its own bar style on the header line (the branch under this one).
        # (A FUTURE block keeps its earlier rule — free stretches never ride
        # its header, which belongs to the dominant meeting — but a future
        # block only reaches this branch when it has no meeting at all.)
        head0 = next((p for p in picks if not p.get("is_spill")
                      and not (is_future and p.get("is_free"))), None)
        # A spill item still renders as an ordinary (chronological) body row
        # below the header — if one starts EARLIER than the head0 just
        # picked, promoting head0 would draw a later time above an earlier
        # one (bug 2026-08-13: "未:05 ▶ -1t" heading a card whose very next
        # line reads "  :00 XTECH huddle", the huddle's spilled-in tail).
        # Fall back to a bare header instead, so every real item — the spill
        # AND head0's own entry — renders in true chronological body order.
        earlier_spills = [] if head0 is None else [
            p for p in picks if p.get("is_spill") and p["start_dt"] < head0["start_dt"]]
        if earlier_spills:
            # …but only if that spill will actually SURVIVE the body cap
            # below. Bug 2026-09-17: 辰 had a 6m 0t tail spilling in at :00,
            # four real entries, and a 3-row body — the header was vacated
            # for the spill, the cap then trimmed the spill (shortest by
            # duration), and the 14m "take photos…" entry was squeezed out
            # too: a bare header over a card that never showed the row it
            # was kept bare for. If the spill can't make the cut, drop it
            # here instead and let head0 ride the header as usual, so all
            # four lines describe the block.
            others = [p for p in picks if p is not head0]
            if len(others) > max_rows:
                survivors = sorted(
                    others, key=lambda p: (not p.get("is_running"),
                                           bool(p.get("is_event")),
                                           bool(p.get("is_spill")),
                                           -(p.get("dur_min") or 0)))[:max_rows]
                if not any(sp in survivors for sp in earlier_spills):
                    picks = [p for p in picks if p not in earlier_spills]
                    body_picks = picks
                    earlier_spills = []
        spill_wait = bool(earlier_spills)
        if earlier_spills:
            head0 = None
        # A finished entry flowing in from the previous block covers :00 —
        # it no longer gets a spill row, so when the block's first item is
        # past the first slot the header stays the block's own :00 and draws
        # its ◇ │ instead of promoting that item over the covered stretch
        # (2026-10-26). A short tail (first item inside the first half hour) still
        # lets that item ride the header, as before.
        hc0 = (cont or {}).get((blk_sh, 0))
        if (head0 is not None and hc0 is not None and not isinstance(hc0, tuple)
                and head0["start_dt"].hour * 60 + head0["start_dt"].minute
                >= blk_sh * 60 + 30):
            head0 = None
        # Tracks the block's own :00 slot when head0 was promoted from a
        # LATER slot, so the mark-fill grid below (FOCUS_ROWS' include_00)
        # doesn't re-materialize a phantom "  :00" row under a header that
        # now displays a later time — the exact "duplicate :00 line" class
        # the head0 mechanism exists to prevent, just from the other side.
        # (vacated_00/header_hour both default at the top of the function.)
        if head0 is not None:
            hs0 = head0["start_dt"]
            if (hs0.hour, hs0.minute) == (blk_sh, 0):
                left = f"{blk_name}:00"
            elif hs0.hour == blk_sh:
                left = f"{blk_name}:{hs0.minute:02d}"
                vacated_00 = (blk_sh, 0)
            else:
                left = f"{blk_name} {hs0.hour:02d}:{hs0.minute:02d}"
                vacated_00 = (blk_sh, 0)
            header_hour = hs0.hour
            if vacated_00 is not None:
                head_floor = hs0.hour * 60 + hs0.minute
        elif spill_wait:
            # Bare because the block is still waiting on a spill tail from
            # the previous block (its running entry is the first body row):
            # say so — `未:xx`, not a `未:00` that pairs with the spill's own
            # `:00` row (user request 2026-09-17: "make it clear that I'm
            # waiting for a spill-tail, in this case make it like X:xx").
            left = f"{blk_name}:xx"
        else:
            left = f"{blk_name}:00"
        if head0 is not None and (head0.get("is_gap") or head0.get("is_free")):
            # An untracked gap (red) or free stretch (green) as the block's
            # first row rides the header in its own bar style — same ink as
            # the body rows below, just on the `未:10` line, with the block's
            # -1₦/分 still at the right edge.
            body_picks = [p for p in picks if p is not head0]
            end = head0["start_dt"] + dt.timedelta(minutes=head0["dur_min"])
            tail_w = (dwidth(right) + 1) if right else 0
            space = max(1, WIDTH_HINT - dwidth(left) - 1 - tail_w)
            gsty, gch = _gutter(hs0.hour, hs0.minute, slot_min)
            if head0.get("is_gap"):
                label = _gap_label(end, head0["dur_min"])
                gap_key = _sel_key({"kind": "empty", "start_dt": head0["start_dt"]})
                if track_selection:
                    STATE.visible_events.append({"kind": "empty", "start_dt": head0["start_dt"],
                                                 "dur_min": head0["dur_min"]})
                is_sel, hclick, hmarker = _row_selection(gap_key)
                if is_sel:
                    fill_cls, time_sty, gsty = "class:selected_bg", "class:selected_accent", f"{gsty} bg:#3a3a3a"
                else:
                    fill_cls = "class:no_entry_bg" if _gap_alarm_on() else "class:no_entry"
                    time_sty = "class:dim"
                out.extend(hmarker)
                out.append(_frag(time_sty, left, hclick))
                out.append(_frag(gsty, gch, hclick))
                out.append(_frag(fill_cls, _gap_fill(label, space), hclick))
            else:
                label = f"free → {end:%H:%M} ({fmt_dur(head0['dur_min'])})"
                ft = truncate(label, space)
                rem = space - dwidth(ft)
                fill = ("┄" * (rem - 1) + " ") if rem > 1 else " " * max(0, rem)
                out.append(("class:dim", left))
                out.append((gsty, gch))
                out.append(("class:free", fill + ft))
            if right:
                out.append(("class:dim", " "))
                if emojis:
                    out.append((NEON_PTS_STYLE, emojis))
                    if pts_str:
                        out.append(("class:dim", " "))
                if pts_str:
                    out.append((ZERO_PTS_STYLE if zero else "bold #ffffff", pts_str))
            out.append(("class:dim", "\n"))
        elif head0 is not None:
            body_picks = [p for p in picks if p is not head0]
            running = bool(head0.get("is_running"))
            if head0.get("is_event"):
                my_key = _sel_key(head0["event"])
                if track_selection:
                    STATE.visible_events.append(head0["event"])
            elif head0.get("entry_ids"):
                reg = {"kind": "entry", "start_dt": head0["start_dt"],
                       "entry_ids": head0["entry_ids"],
                       "raw_desc": head0["raw_desc"],
                       "project_id": head0["project_id"],
                       "dur_min": head0.get("dur_min"), "running": running,
                       "contiguous": head0.get("contiguous", True),
                       "tags": _edit_row_tags(head0)}
                my_key = _sel_key(reg)
                if track_selection:
                    STATE.visible_events.append(reg)
            else:
                my_key = None  # synthetic pick (sleep spillover) — unselectable
            is_sel, head0_click, head0_marker = _row_selection(my_key)
            dur = (f"({head0['dur_min']})" if head0.get("is_event")
                   else _entry_dur_display(head0["dur_min"], head0.get("raw_desc"),
                                           head0.get("entry_ids") or [head0.get("id")]))
            prefix = "▶ " if running else ""
            # d357 recording live → 🎙 rides RIGHT of the task name
            # (user request 2026-08-02: "move the mic to be to the right
            # of the task"). A doc already filed for this entry → 📝 instead
            # (mutually exclusive in practice: a doc isn't filed until well
            # after the live recording ends).
            if running and _rec_active_for(head0.get("raw_desc")):
                rec_sfx = " 🎙"
            elif _has_d357_doc(head0.get("raw_desc")):
                rec_sfx = " 📝"
            else:
                rec_sfx = ""
            vtag_list = _visible_tags(head0.get("tags"))
            vtags_w = _tag_chips_width(vtag_list)
            base_sty = head0.get("style") or ""
            if running:
                base_sty = f"bold {base_sty}".strip() if base_sty else "bold class:running"
            elif _is_placeholder(head0["label"]):
                base_sty = _placeholder_style()
            if is_sel:
                sty = f"{base_sty} bg:#3a3a3a".strip() if base_sty else "class:selected_bg"
                left_sty = "class:selected_accent"
                dur_sty = "class:selected_bg"
            else:
                sty = base_sty
                left_sty = "class:dim"
                dur_sty = "class:dim"
            # head0's OWN slot, not always the block's :00 (2026-08-06) — the
            # busy-bar cell must reflect whatever 15/30-min window the header
            # is actually displaying now that it can ride a later slot.
            gsty, gch = _gutter(hs0.hour, hs0.minute, slot_min)
            if is_sel:
                gsty = f"{gsty} bg:#3a3a3a"
            tail_w = (dwidth(right) + 1) if right else 0
            space = max(1, WIDTH_HINT - dwidth(left) - 1 - dwidth(prefix)
                        - dwidth(dur) - 1 - vtags_w
                        - tail_w)
            out.extend(head0_marker)
            out.append(_frag(left_sty, left, head0_click))
            out.append(_frag(gsty, gch, head0_click))
            txt = truncate(head0["label"], max(1, space - dwidth(rec_sfx))) + rec_sfx
            if head0.get("is_event"):
                out.append(_frag(sty, " " * max(0, space - dwidth(txt)) + txt, head0_click))
            else:
                # Tags hug the label (left-justified) instead of the old
                # trailing-padding placement, which pushed them toward the
                # right edge with a gap for any short label (user request
                # 2026-09-11: "left justify rather than right justify").
                # Filler moves to AFTER the tags so duration/points still
                # land in the same column as before.
                out.append(_frag(sty, prefix + txt, head0_click))
            out.extend(_tag_chip_frags(vtag_list, head0_click, head0.get("style") or ""))
            if not head0.get("is_event"):
                filler = max(0, space - dwidth(txt))
                if filler:
                    out.append(_frag(sty, " " * filler, head0_click))
            out.append(_frag(dur_sty, f" {dur}", head0_click))
            if right:
                out.append(_frag("class:dim", " ", head0_click))
                if emojis:
                    out.append(_frag(NEON_PTS_STYLE, emojis, head0_click))
                    if pts_str:
                        out.append(_frag("class:dim", " ", head0_click))
                if pts_str:
                    out.append(_frag(ZERO_PTS_STYLE if zero else "bold #ffffff", pts_str, head0_click))
            out.append(_frag("class:dim", "\n", head0_click))
        else:
            trail = max(1, WIDTH_HINT - dwidth(left) - dwidth(right))
            out.append(("class:dim", left))
            out.append(_gutter(blk_sh, 0, slot_min))
            # An entry flowing in from the previous block covers this :00:
            # the header draws its ◇ │ (2026-10-26), and the body grid must
            # not repeat the :00 mark under it.
            hc = (cont or {}).get((blk_sh, 0))
            hc_sty, hc_event = hc if isinstance(hc, tuple) else (hc, False)
            if hc is not None and not hc_event:
                out.append((hc_sty or "class:future", "◇ │"))
                trail -= dwidth("◇ │")
                vacated_00 = (blk_sh, 0)
            out.append(("class:dim", " " * max(0, trail - 1)))
            if emojis:
                out.append((NEON_PTS_STYLE, emojis))
                if pts_str:
                    out.append(("class:dim", " "))
            if pts_str:
                out.append((ZERO_PTS_STYLE if zero else "bold #ffffff", pts_str))
            out.append(("class:dim", "\n"))

    # ── body: later slot marks after :00, entries on their slots ──
    # Empty marks always render (this is what fixes a future block like 午
    # dropping its 10:30 / 11:00 rows: the old code blank-padded partially-filled
    # blocks instead of showing the remaining grid). At the default max_rows=3
    # this is 30-min marks AFTER :00 (matching the 4-line card exactly as
    # before); max_rows > 3 (the focus band's wider cards) switches to 15-min
    # marks and includes :00 too — a real entry landing there no longer has
    # the header's bare-pts line to fall back on for visibility.
    include_00 = max_rows > 3

    def _slot(p):
        mm = (p["start_dt"].minute // slot_min) * slot_min
        return (p["start_dt"].hour, mm)
    # Entries (and gaps) win the rows; empty marks only fill what's left, so a
    # real entry is never crowded out by a gridline.
    entry_rows = sorted(
        ((p["start_dt"].hour * 60 + p["start_dt"].minute,
          p["start_dt"].hour, p["start_dt"].minute, p) for p in body_picks),
        key=lambda r: r[0])
    if len(entry_rows) > max_rows:
        # Over-full block: keep the IMPORTANT rows (running first, then by
        # duration), not the chronologically-first ones — the old [:max_rows]
        # slice dropped a 23m run in favor of two sub-10m entries because it
        # started latest (user report 2026-07-27). Chronological order is
        # restored after the cut.
        # A spill tail ranks below every real entry of the same block: the
        # entry it belongs to already rode the previous block's card.
        keep = sorted(entry_rows,
                      key=lambda r: (not r[3].get("is_running"),
                                     bool(r[3].get("is_event")),
                                     bool(r[3].get("is_spill")),
                                     -(r[3].get("dur_min") or 0)))[:max_rows]
        rows = sorted(keep, key=lambda r: r[0])
    else:
        rows = entry_rows
    if len(rows) < max_rows:
        # Occupied slots come from ALL picks (not just body_picks): a pick
        # that moved up to ride the header must not leave a grid mark (·/◇ │)
        # re-materializing in the :00 row it vacated (user report 2026-07-30:
        # "the :00 line gets duplicated in a lot of places").
        occupied = {_slot(p) for p in picks}
        # head0 promoted from a LATER slot (2026-08-06): its own real slot is
        # already in `occupied` via the loop above, but the block's :00 slot
        # it vacated is not — without this, FOCUS_ROWS' include_00 grid
        # re-materializes a phantom "  :00" mark under a header that now
        # reads a later time (the mirror image of the bug this whole
        # mechanism exists to prevent).
        if vacated_00 is not None:
            occupied.add(vacated_00)
        offsets = range(0 if include_00 else slot_min, 120, slot_min)
        mark_slots = [(blk_sh + off // 60, off % 60) for off in offsets]
        # Bug 2026-10-12 ("these time entries are obviously not in order"):
        # 卯 promoted 05:47 find jacket to the header (the 00:00-05:47 sleep
        # was dropped as a redundant spill), then filled the empty 04:30 and
        # 05:00 marks UNDER it, so earlier times read below a later header.
        marks = [(hh * 60 + mm, hh, mm, None)
                 for hh, mm in mark_slots if (hh, mm) not in occupied
                 and (head_floor is None or hh * 60 + mm > head_floor)]
        rows = rows + marks[:max_rows - len(rows)]
        rows.sort(key=lambda r: r[0])

    if track_selection:
        # The cursor's selectable set is exactly what's ON SCREEN — computed
        # from `rows` (post-slice), so Tab can never land on something the
        # max_rows cap trimmed away. EXTEND, not assign: render_focus_compact
        # calls this for both the current AND next block with
        # track_selection=True, and clears visible_events once up front — an
        # assignment here would let the second call silently wipe out the
        # first block's items (regression 2026-07-15: "still can't
        # select... future calendar entries").
        #
        # Three kinds share this one list (user request 2026-07-17: select
        # real time entries too, and empty/untracked stretches): a raw gcal
        # event dict (unwrapped, exactly as before — every existing
        # event-cursor call site keeps working untouched), a real tracked
        # entry ("kind": "entry", only when it actually carries entry_ids —
        # a synthetic pick like the sleep-spillover row has none and stays
        # unselectable), and an untracked gap ("kind": "empty").
        for _, _, _, p in rows:
            if p is None:
                continue
            if p.get("is_event"):
                STATE.visible_events.append(p["event"])
            elif p.get("is_gap"):
                STATE.visible_events.append({"kind": "empty", "start_dt": p["start_dt"],
                                             "dur_min": p["dur_min"]})
            elif p.get("entry_ids"):
                STATE.visible_events.append({"kind": "entry", "start_dt": p["start_dt"],
                                             "entry_ids": p["entry_ids"],
                                             "raw_desc": p["raw_desc"],
                                             "project_id": p["project_id"],
                                             "dur_min": p.get("dur_min"),
                                             "running": bool(p.get("is_running")),
                                             "contiguous": p.get("contiguous", True),
                                             "tags": _edit_row_tags(p)})

    # The header established THIS hour (2026-08-06: not always blk_sh — a
    # promoted head0 in the block's second hour shifts it), so a body row in
    # the same hour abbreviates instead of redundantly repeating it.
    prev_hour = header_hour
    for _, hh, mm, p in rows:
        tcol, prev_hour = _abbrev_tcol(hh, mm, prev_hour)
        if p is None:
            if cont and (hh, mm) in cont:
                # A meeting started earlier flows through this slot: keep the
                # ◇ │ continuation rather than a bare time. Calendar coverage
                # renders at the RIGHT edge, matching the right-justified
                # event rows it continues; Toggl/sleep coverage stays left
                # (user request 2026-07-30).
                csty = cont[(hh, mm)]
                csty, c_event = csty if isinstance(csty, tuple) else (csty, False)
                out.append(("class:time", tcol))
                out.append(_gutter(hh, mm, slot_min))
                glyph = "◇ │"
                if c_event:
                    space = max(0, WIDTH_HINT - dwidth(tcol) - 1 - dwidth(glyph))
                    out.append((csty or "class:future", " " * space + "│ ◇\n"))
                else:
                    out.append((csty or "class:future", glyph + "\n"))
            else:
                # Genuinely empty: the time, then a faint "·" placeholder —
                # restoring the marker the old detail-band gcal-preview grid
                # used for an empty slot (user report 2026-07-15: "add back
                # the lines for each of the blocks... not sure why you
                # removed that"), so an empty row still reads as "checked,
                # nothing here" rather than a bare, easy-to-miss timestamp.
                out.append(("class:time", tcol))
                out.append(_gutter(hh, mm, slot_min))
                out.append(("class:idle", "·\n"))
            continue
        if p.get("is_gap"):
            # Untracked past stretch (≥ GAP_MIN): a solid-red-block↔plain-red-text
            # label pulse, filled out with a ┄ dash line (not blank padding) so
            # the row still reads as a highlighted bar. Labelled "empty → HH:MM
            # (Nm)" so the block's end time and the word "empty" are stated
            # outright, never inferred. Selectable (user request 2026-07-17:
            # "select empty components and fill them with a time entry") —
            # Enter prefills a ready-made "HHMM-HHMM " range from this exact
            # gap, no new backend needed (the typed-command path already
            # creates ranged entries).
            end = p["start_dt"] + dt.timedelta(minutes=p["dur_min"])
            label = _gap_label(end, p["dur_min"])
            gap_key = _sel_key({"kind": "empty", "start_dt": p["start_dt"]})
            gap_selected, gap_click, gap_marker = _row_selection(gap_key)
            if gap_selected:
                fill_cls = "class:selected_bg"
                time_sty = "class:selected_accent"
            else:
                fill_cls = "class:no_entry_bg" if _gap_alarm_on() else "class:no_entry"
                time_sty = "class:time"
            space = max(1, WIDTH_HINT - dwidth(tcol) - 1)
            gsty, gch = _gutter(hh, mm, slot_min)
            if gap_selected:
                gsty = f"{gsty} bg:#3a3a3a"
            out.extend(gap_marker)
            out.append(_frag(time_sty, tcol, gap_click))
            out.append(_frag(gsty, gch, gap_click))
            out.append(_frag(fill_cls, _gap_fill(label, space) + "\n", gap_click))
            continue
        if p.get("is_free"):
            # Meeting-free future stretch: a calm green bar — the mirror of
            # the red "empty" past-gap rows, making free time first-class ink
            # instead of negative space (user request 2026-07-27: "at a
            # glance it's hard to tell how much time I have free").
            end = p["start_dt"] + dt.timedelta(minutes=p["dur_min"])
            label = f"free → {end:%H:%M} ({fmt_dur(p['dur_min'])})"
            space = max(1, WIDTH_HINT - dwidth(tcol) - 1)
            out.append(("class:time", tcol))
            out.append(_gutter(hh, mm, slot_min))
            # Right-justified like calendar rows (user request 2026-07-28) —
            # free time and the plan share the right column; tracked reality
            # keeps the left. The ┄ texture leads instead of trailing.
            ft = truncate(label, space)
            rem = space - dwidth(ft)
            fill = ("┄" * (rem - 1) + " ") if rem > 1 else " " * max(0, rem)
            out.append(("class:free", fill + ft + "\n"))
            continue
        if p.get("is_running"):
            # The live task: same row shape as any entry, but a bold "▶ "
            # marker and bold style so it still reads distinctly even though
            # it's otherwise a plain compact row (no sub-second ticking —
            # the whole-minute duration just recomputes on each repaint).
            # Selectable like any other entry — editing a running timer's
            # description/project doesn't require stopping it first.
            dur = _running_dur_display(p["dur_min"], p.get("entry_ids"))
            prefix = "▶ "
            # 🎙 sits right of the task name (user request 2026-08-02); a
            # filed doc for this entry gets 📝 instead (see _has_d357_doc).
            if _rec_active_for(p.get("raw_desc")):
                rec_sfx = " 🎙"
            elif _has_d357_doc(p.get("raw_desc")):
                rec_sfx = " 📝"
            else:
                rec_sfx = ""
            vtag_list = _visible_tags(p.get("tags"))
            space = max(1, WIDTH_HINT - dwidth(tcol) - 1 - dwidth(prefix) - dwidth(dur) - 1
                        - _tag_chips_width(vtag_list))
            running_key = ({"kind": "entry", "start_dt": p["start_dt"], "entry_ids": p["entry_ids"]}
                          if p.get("entry_ids") else None)
            running_key = _sel_key(running_key) if running_key else None
            running_selected, running_click, running_marker = _row_selection(running_key)
            if running_selected:
                sty = (f"bold {p['style']}".strip() if p["style"] else "bold class:running") + " bg:#3a3a3a"
                time_sty = "class:selected_accent"
                dur_sty = "class:selected_bg"
            else:
                sty = f"bold {p['style']}".strip() if p["style"] else "bold class:running"
                time_sty = "class:time"
                dur_sty = "class:dim"
            gsty, gch = _gutter(hh, mm, slot_min)
            if running_selected:
                gsty = f"{gsty} bg:#3a3a3a"
            out.extend(running_marker)
            out.append(_frag(time_sty, tcol, running_click))
            out.append(_frag(gsty, gch, running_click))
            _txt = truncate(p["label"], max(1, space - dwidth(rec_sfx))) + rec_sfx
            # Tags left-justified against the label — see the head0 branch
            # above for the full rationale (user request 2026-09-11).
            out.append(_frag(sty, prefix + _txt, running_click))
            out.extend(_tag_chip_frags(vtag_list, running_click, p["style"]))
            _filler = max(0, space - dwidth(_txt))
            if _filler:
                out.append(_frag(sty, " " * _filler, running_click))
            out.append(_frag(dur_sty, f" {dur}\n", running_click))
            continue
        # A gcal event mixed into a non-future (current-block) card via its own
        # is_event flag still reads as "scheduled" (parenthesized duration),
        # not "tracked" (fmt_dur) — the block-level is_future flag alone can't
        # express "elapsed portion is real, remaining portion is a plan".
        if p.get("is_spill"):
            # No duration at all (user report 2026-09-11: "still showing two
            # lines for things that happen on the hour"): _block_spill_items
            # always clips a spill's start to exactly the block's own :00,
            # so this row sits right under an otherwise-bare ":00" header
            # that already carries the block's own info (emoji/分). The
            # spill's clipped minutes are only the fragment inside THIS
            # block, not the entry's real total — a second, redundant
            # number for the same entry already shown with its full
            # duration in the block it actually started in. Dropping it
            # turns the row into a bare "still going" title instead of a
            # second measurement, without touching header promotion (a
            # spill still must never itself ride the header — see
            # test_spill_item_never_rides_the_header).
            dur = ""
        elif is_future or p.get("is_event"):
            dur = f"({p['dur_min']})"
        else:
            dur = _entry_dur_display(p["dur_min"], p.get("raw_desc"),
                                     p.get("entry_ids") or [p.get("id")])
        # Value/credit tags (-1/-2/-3, or a domain code like xk87/家) ride the
        # right edge just before the minutes (user request 2026-07-28,
        # colored chips 2026-08-10).
        vtag_list = _visible_tags(p.get("tags"))
        # A filed d357 doc for this (past, non-running) entry → 📝 right of
        # the task name, same convention as the head0/is_running rows above.
        doc_sfx = " 📝" if (not p.get("is_event")
                            and _has_d357_doc(p.get("raw_desc"))) else ""
        space = max(1, WIDTH_HINT - dwidth(tcol) - 1 - dwidth(dur) - 1
                    - _tag_chips_width(vtag_list))
        if p.get("is_event"):
            my_key = _sel_key(p["event"])
        elif p.get("entry_ids"):
            # A real (non-running) tracked entry — selectable for edit, same
            # as the is_running branch above.
            my_key = _sel_key({"kind": "entry", "start_dt": p["start_dt"], "entry_ids": p["entry_ids"]})
        else:
            my_key = None  # e.g. the synthetic sleep-spillover pick — no real entry behind it
        is_selected, row_click, row_marker = _row_selection(my_key)
        if is_selected:
            # The event cursor's highlight, dtd-style: a flat background band
            # across the WHOLE row (not ANSI reverse, which just inverts
            # whatever fg/bg happen to be in play and looked inconsistent
            # row to row) plus an accent color on the leading time column,
            # echoing dtd's left-edge marker. Same characters, same widths,
            # same pad()/space math as an unselected row — only the colors
            # change, so the row's horizontal position never shifts (user
            # report 2026-07-15: wanted the per-block column alignment kept).
            sty = f"bold {p['style']}".strip() + " bg:#3a3a3a" if p["style"] else "class:selected_bg"
            time_sty = "class:selected_accent"
            dur_sty = "class:selected_bg"
        else:
            sty = _placeholder_style() if _is_placeholder(p["label"]) else p["style"]
            time_sty = "class:time"
            dur_sty = "class:dim"
        gsty, gch = _gutter(hh, mm, slot_min)
        if is_selected:
            gsty = f"{gsty} bg:#3a3a3a"
        out.extend(row_marker)
        out.append(_frag(time_sty, tcol, row_click))
        out.append(_frag(gsty, gch, row_click))
        body_txt = truncate(p["label"], max(1, space - dwidth(doc_sfx))) + doc_sfx
        if p.get("is_event"):
            # Calendar entries right-justified, Toggl entries left (user
            # request 2026-07-28) — the two sources read as separate columns
            # at a glance instead of interleaving mid-line.
            out.append(_frag(sty, " " * max(0, space - dwidth(body_txt)) + body_txt, row_click))
        else:
            # Tags left-justified against the label — see the head0 branch
            # above for the full rationale (user request 2026-09-11).
            out.append(_frag(sty, body_txt, row_click))
        out.extend(_tag_chip_frags(vtag_list, row_click, p["style"]))
        if not p.get("is_event"):
            filler = max(0, space - dwidth(body_txt))
            if filler:
                out.append(_frag(sty, " " * filler, row_click))
        out.append(_frag(dur_sty, f" {dur}\n" if dur else "\n", row_click))

    # Pad to exactly max_rows body rows so every block stays a consistent height.
    for _ in range(max_rows - len(rows)):
        out.append(("class:idle", "\n"))
    return out


def _past_block_picks(blk_name, merged, limit: int = 4) -> list[dict]:
    """Top-``limit`` Toggl entries (by duration) starting in this block,
    chronological. The RUNNING entry (if merged carries one — the focus
    band's current-block call includes it, clipped to now) always survives
    the cut regardless of its duration-so-far: it's the live task, not a
    candidate to be crowded out by longer finished ones."""
    items = []
    for m in merged:
        blk = hour_to_block(m["start_dt"].hour)
        if not blk or blk[0] != blk_name:
            continue
        mins = int((m.get("dur_end", m["end_dt"]) - m["start_dt"]).total_seconds() // 60)
        is_running = bool(m.get("running"))
        if mins < 1 and not is_running:
            continue
        is_sleep = (m["desc"] or "").strip() == "睡觉"
        # Project shows via row COLOR alone (user 2026-07-29: "I use colors
        # to show project, so you don't need to include project names").
        label = display_desc(m["desc"]) or "(blank)"
        items.append({
            "start_dt": m["start_dt"],
            "time_str": f"{m['end_dt']:%H:%M}" if is_sleep else f"{m['start_dt']:%H:%M}",
            "label": label,
            "style": project_style(toggl_project_code(m["project_id"], m["desc"])),
            "dur_min": mins,
            "is_running": is_running,
            # The real Toggl entry id(s) this display row was merged from —
            # empty for synthetic picks (e.g. _block_sleep_item) that don't
            # come from a real entry. A merged span (contiguous same-desc
            # entries) carries ALL of its ids: the row is visually ONE unit,
            # so an edit (rename/reproject) applies to every entry behind it,
            # not an arbitrarily-chosen first/last one.
            "entry_ids": m.get("ids", []),
            "tags": m.get("tags") or [],
            # Raw (undecorated) description + project id — for the entry-edit
            # prefill, which must retype the actual editable value, not the
            # Haiku-shortened/code-suffixed display `label` above.
            "raw_desc": m["desc"],
            "project_id": m["project_id"],
            # Whether every sub-entry behind a multi-id merge butts
            # directly against the next with no gap — only then is there
            # one well-defined span to retime to. Defaults True: a
            # synthetic pick (e.g. _block_sleep_item) with no real `merged`
            # dict behind it is trivially "contiguous" (nothing to merge).
            "contiguous": m.get("contiguous", True),
        })
    items.sort(key=lambda x: x["dur_min"], reverse=True)
    running = [x for x in items if x["is_running"]]
    rest = [x for x in items if not x["is_running"]]
    items = running + rest[:max(0, limit - len(running))]
    items.sort(key=lambda x: x["start_dt"])
    return items


def _block_sleep_item(blk_sh, blk_eh, cutoff) -> dict | None:
    """Sleep spillover into a past block, as a synthetic pick.

    The overnight 睡觉 entry starts at 00:00 (day-barrier split), which is
    outside every block, so on a late wake-up the 6:00→wake stretch of 辰 (and
    any fully-slept later block) would silently vanish. Clip the entry to the
    block window so those blocks read 睡觉 instead. Wake time rides the time
    column via the sleep end-time convention."""
    blk_start = cutoff.replace(hour=blk_sh, minute=0, second=0, microsecond=0)
    blk_end = blk_start + dt.timedelta(hours=blk_eh + 1 - blk_sh)
    for e in STATE.entries:
        if (e["desc"] or "").strip() != "睡觉":
            continue
        if e["start_dt"] < blk_start < e["end_dt"]:
            end = min(e["end_dt"], blk_end, cutoff)
            mins = int((end - blk_start).total_seconds() // 60)
            if mins >= 1:
                return {"start_dt": blk_start, "time_str": f"{end:%H:%M}",
                        "label": "睡觉", "style": project_style(e["project_id"]),
                        "dur_min": mins}
    return None


def _block_spill_items(blk_sh, blk_eh, cutoff) -> list[dict]:
    """Non-sleep entries that STARTED in an earlier block and flow across
    this block's start, clipped to the block window as synthetic picks —
    the general case of _block_sleep_item, which only ever handled 睡觉.
    Without this the spilled portion renders as anonymous ◇ │ continuation
    marks with no title (user report 2026-07-27: a 19:59-21:00 run showed
    NOTHING in 亥 — "the title is missing"). Carries the real entry id, so
    the row is selectable and ⌥↵ can grant the spilled portion's points."""
    blk_start = cutoff.replace(hour=blk_sh, minute=0, second=0, microsecond=0)
    blk_end = blk_start + dt.timedelta(hours=blk_eh + 1 - blk_sh)
    out = []
    for e in STATE.entries:
        if (e["desc"] or "").strip() == "睡觉":
            continue  # _block_sleep_item's job
        if not (e["start_dt"] < blk_start < e["end_dt"]):
            continue
        # A FINISHED entry already has its titled row, full duration, in the
        # block it started in; here it is just ◇ │ continuation (user request
        # 2026-10-26: "happy hour on the :28 line, then just ◇ │ through").
        # Only the live, running entry still earns a titled spill row.
        if not e.get("running"):
            continue
        end = min(e["end_dt"], blk_end, cutoff)
        mins = int((end - blk_start).total_seconds() // 60)
        if mins < 1:
            continue
        label = display_desc(e["desc"]) or "(blank)"  # color carries the project
        out.append({
            "start_dt": blk_start,
            "time_str": f"{blk_start:%H:%M}",
            "label": label,
            "style": project_style(toggl_project_code(e["project_id"], e["desc"])),
            "dur_min": mins,
            "is_running": bool(e.get("running")),
            "tags": list(e.get("tags") or []),
            "entry_ids": [e["id"]],
            "raw_desc": e["desc"],
            "project_id": e["project_id"],
            # Excluded from header (head0) promotion in _compact_block_lines
            # (user report 2026-08-07): this entry already got its own row in
            # the PREVIOUS block with its full duration — repeating it as
            # THIS block's header too is a double entry. Still rendered as a
            # body row here (that's this function's whole point, see the
            # docstring), just never the thing the header promotes to.
            "is_spill": True,
        })
    return out


def _drop_redundant_spill(spill_items: list[dict], real_picks: list[dict]) -> list[dict]:
    """Drop a spill item whose clipped end lines up exactly with a real
    pick's start — that pick's own timestamp already proves the earlier
    entry ran right up until then, so the spill row would just restate it
    (user report 2026-08-10). A spill ending mid-gap (nothing else in the
    block starts right there) is kept — that's the original 2026-07-27 case
    this whole mechanism exists for.

    Compared at MINUTE precision, not exact datetime equality: dur_min
    (from _block_spill_items) is itself minute-truncated
    (int(total_seconds // 60)), so reconstructing the clipped end as
    start_dt + dur_min undershoots the entry's true end by up to 59s
    whenever it carries seconds — normal for real Toggl timestamps, which
    are almost never exactly on the minute. An exact-datetime comparison
    against a real pick's full-precision start_dt then never matched, so
    an entry that already got its own titled row in the block it started
    in showed AGAIN as a spill duplicate in the very next block, right
    before the real entry it was supposedly deduped against (user report
    2026-09-06: "shows multiple entries when a time entry goes across a
    block... should just show 1")."""
    real_starts = {p["start_dt"].replace(second=0, microsecond=0) for p in real_picks}
    return [s for s in spill_items
            if (s["start_dt"] + dt.timedelta(minutes=s["dur_min"])).replace(second=0, microsecond=0)
               not in real_starts]


def _drop_spills_covered_by(picks: list[dict], others: list[dict]) -> list[dict]:
    """Second pass of _drop_redundant_spill once the block's gap / event
    rows exist (they are built after the picks). A FINISHED spill whose
    clipped end lines up with the start of ANY later row — a real entry, an
    untracked gap, a calendar event — is redundant: that row's own start
    time already says when the earlier entry stopped, and the entry itself
    was shown with its full duration in the block it started in (user
    report 2026-09-17: "there should not be two time entries with :00 …
    there should be zero"). A RUNNING spill is never dropped: it is the
    live task, and the whole spill mechanism exists for it (2026-07-27)."""
    spills = [p for p in picks if p.get("is_spill") and not p.get("is_running")]
    rows = list(others) + [p for p in picks if not p.get("is_spill")]
    if not spills or not rows:
        return picks
    # "Starts where it ends" at minute precision, OR within GAP_MIN after —
    # a sliver too short to earn a gap row (2026-09-19: "?" ending 18:11,
    # chinese starting 18:12 still left a "戌:xx / :00 ?" pair).
    starts = [r["start_dt"] for r in rows]

    def covered(sp):
        end = sp["start_dt"] + dt.timedelta(minutes=sp["dur_min"])
        return any(0 <= (st - end).total_seconds() < GAP_MIN * 60 + 60 for st in starts)
    return [p for p in picks
            if not p.get("is_spill") or p.get("is_running") or not covered(p)]


def _block_gaps(blk_sh, blk_eh, cutoff) -> list[dict]:
    """Untracked stretches >= GAP_MIN minutes inside a block's window,
    chronological. Sweeps raw STATE.entries (not the merged display spans,
    which join same-desc neighbours and would hide stop/resume gaps). A gap
    straddling a block boundary is split, each block reporting its share.

    The trailing gap (after the last entry) stops at min(blk_end, cutoff),
    not the bare block end: for a fully-elapsed past block cutoff is always
    >= blk_end, so this is a no-op there — but for the CURRENT, still-in-
    progress block (cutoff = now < blk_end), a bare blk_end would flash
    FUTURE, not-yet-elapsed minutes as "untracked".

    Returns nothing at all when STATE.entries isn't a CONFIRMED read
    (STATE.entries_known False — never fetched yet, or the last fetch
    failed/402'd): an empty STATE.entries is indistinguishable from a
    genuinely tracked-nothing block, and without this gate a cold-start rate
    limit rendered a confident "empty → HH:MM" flash over time Toggl had
    actually filled (2026-07-15)."""
    if not STATE.entries_known:
        return []
    blk_start = cutoff.replace(hour=blk_sh, minute=0, second=0, microsecond=0)
    blk_end = blk_start + dt.timedelta(hours=blk_eh + 1 - blk_sh)

    def gap_item(start, end):
        mins = int((end - start).total_seconds() // 60)
        if mins < GAP_MIN:
            return None
        return {"start_dt": start, "time_str": f"{start:%H:%M}", "label": "",
                "style": "", "dur_min": mins, "is_gap": True}

    items = []
    pos = blk_start
    for e in STATE.entries:  # sorted by start_dt
        # A running entry's end_dt froze at the last fetch_today (up to
        # 5min+cooldowns ago) — sweeping with that stale end flashed the
        # minutes since the fetch as "empty" while a timer was live (user
        # report 2026-07-21: offsite running, "1402-1424 flashing as
        # empty"). While STATE.current confirms a timer is running, a
        # running entry covers through the cutoff; when current is None
        # (confirmed idle) the stale end is the best available estimate
        # and the gap flash is legitimate.
        s = e["start_dt"]
        en = cutoff if (e.get("running") and STATE.current) else min(e["end_dt"], cutoff)
        if en <= pos:
            continue
        if s >= blk_end:
            break
        if s > pos and (g := gap_item(pos, min(s, blk_end))):
            items.append(g)
        pos = max(pos, en)
        if pos >= blk_end:
            return items
    if (g := gap_item(pos, min(blk_end, cutoff))):
        items.append(g)
    return items


FREE_MIN = 15  # meeting-free stretches shorter than this aren't worth a row


def _future_free_gaps(blk_sh, blk_eh, now) -> list[dict]:
    """Meeting-free stretches >= FREE_MIN inside a block's NOT-yet-elapsed
    window, chronological — _block_gaps' mirror for time that hasn't happened
    yet (user request 2026-07-27: "at a glance it's hard to tell how much
    time I have free"). Busy = opaque, non-all-day calendar events; the
    window starts at max(block start, now) so the current block only counts
    its remaining minutes, and a fully-elapsed block yields nothing."""
    blk_start = now.replace(hour=blk_sh, minute=0, second=0, microsecond=0)
    blk_end = blk_start + dt.timedelta(hours=blk_eh + 1 - blk_sh)
    pos = max(blk_start, now)
    if pos >= blk_end:
        return []

    def free_item(start, end):
        mins = int((end - start).total_seconds() // 60)
        if mins < FREE_MIN:
            return None
        return {"start_dt": start, "time_str": f"{start:%H:%M}", "label": "",
                "style": "", "dur_min": mins, "is_free": True}

    busy = sorted(
        ((ev["start_dt"], ev["end_dt"]) for ev in STATE.events
         if not (ev.get("transparency") == "transparent" or ev.get("all_day"))
         and ev["end_dt"] > pos and ev["start_dt"] < blk_end),
        key=lambda t: t[0])
    items = []
    for s, e in busy:
        if s > pos and (f := free_item(pos, min(s, blk_end))):
            items.append(f)
        pos = max(pos, e)
        if pos >= blk_end:
            return items
    if (f := free_item(pos, blk_end)):
        items.append(f)
    return items


def _split_gaps_around_events(gaps: list[dict], events: list[dict]) -> list[dict]:
    """Carve an uncovered event's own window out of any gap it falls inside.

    _block_gaps only ever looks at real Toggl data, so an uncovered calendar
    event sitting inside an otherwise-untracked stretch didn't shrink the
    gap at all — a lone 11-min meeting inside a 45-min gap still flashed the
    WHOLE 45 minutes as "empty" (label "(Nm)", both parenthesized AND
    minute-suffixed — neither the tracked nor the scheduled convention)
    right next to the meeting's own correctly-labelled "(11)" row (user
    report 2026-07-20: "old events... rather than list '11m' just list
    (11)"). Splits each gap into 0-2 remaining sub-gaps (before/after the
    event), dropping whatever falls back under GAP_MIN."""
    if not events:
        return gaps
    out = []
    for g in gaps:
        segments = [(g["start_dt"], g["start_dt"] + dt.timedelta(minutes=g["dur_min"]))]
        for ev in events:
            next_segments = []
            for s, e in segments:
                ev_s, ev_e = max(ev["start_dt"], s), min(ev["end_dt"], e)
                if ev_s >= ev_e:
                    next_segments.append((s, e))
                    continue
                if ev_s > s:
                    next_segments.append((s, ev_s))
                if ev_e < e:
                    next_segments.append((ev_e, e))
            segments = next_segments
        for s, e in segments:
            mins = int((e - s).total_seconds() // 60)
            if mins >= GAP_MIN:
                out.append({**g, "start_dt": s, "time_str": f"{s:%H:%M}", "dur_min": mins})
    return out


def _future_block_picks(blk_name, events, limit: int = 4) -> list[dict]:
    """Top-``limit`` gcal events (by duration) starting in this block, chronological."""
    items = []
    for ev in events:
        blk = hour_to_block(ev["start_dt"].hour)
        if not blk or blk[0] != blk_name:
            continue
        if ev.get("transparency") == "transparent" or ev.get("all_day"):
            continue
        if _event_tracked(ev, STATE.entries):
            continue
        mins = max(1, int((ev["end_dt"] - ev["start_dt"]).total_seconds() // 60))
        items.append({
            "start_dt": ev["start_dt"],
            "time_str": f"{ev['start_dt']:%H:%M}",
            "label": event_title(ev),
            "style": project_style(gcal_project_code(ev)),
            "dur_min": mins,
            "is_event": True,
            "event": ev,  # raw event, for the event-cursor "convert to timer" action
        })
    items.sort(key=lambda x: x["dur_min"], reverse=True)
    items = items[:limit]
    items.sort(key=lambda x: x["start_dt"])
    return items


def _event_covered(ev: dict, entries: list[dict]) -> bool:
    """True if some raw (unclipped) Toggl entry overlaps this event's window
    at all. Checked against STATE.entries directly, never the per-block
    CLIPPED `merged`/`picks` lists — clipping a long entry to a 2h block
    window would make its true (possibly multi-hour) span invisible, which
    is exactly the "long running generic timer hides three real meetings"
    case this feature exists to fix."""
    return any(e["start_dt"] < ev["end_dt"] and e["end_dt"] > ev["start_dt"]
               for e in entries)


RECLAIM_MIN_ENTRY_MIN = 60  # a covering entry this long smells like a runaway clock
RECLAIM_SLACK_MIN = 30      # ...and must exceed the event by this much
TRACKED_EARLY_START_MIN = 15  # running same-title entry this early = tracking the meeting


def _norm_meeting_title(s: str) -> str:
    """Comparison key for entry-desc vs event-title matching. Routed through
    _safe_event_title on BOTH sides: a converted entry's desc already had its
    commas/whitespace collapsed at creation, and calendar copies of the same
    meeting can differ by stray double spaces (2026-07-30: running entry
    'Huddle: XBOX Developer' vs event 'Huddle:  XBOX Developer' rendered as
    a dup pair)."""
    return _safe_event_title(s).lower()


def _event_tracked(ev: dict, entries: list[dict]) -> bool:
    """A same-titled Toggl entry is already tracking THIS event instance, so
    its calendar row is a duplicate and stays hidden. Title match (normalized)
    plus time proximity: the entry overlaps the event window, or is running
    and started up to TRACKED_EARLY_START_MIN before the event starts (timers
    are usually started a few minutes early). Scoped to the instance, never
    the title globally — a recurring meeting later in the day still shows.

    Keyed on title-match rather than looser overlap so it composes with
    _event_reclaimable instead of fighting it: hanger entries with unrelated
    names still surface their swallowed meetings."""
    t = _norm_meeting_title(ev.get("title") or "")
    if not t:
        return False
    pool = list(entries) + list(getattr(STATE, "entries_yday", []))
    for e in pool:
        if _norm_meeting_title(e.get("desc") or "") != t:
            continue
        if e["start_dt"] < ev["end_dt"] and e["end_dt"] > ev["start_dt"]:
            return True
        if (e.get("running")
                and 0 <= (ev["start_dt"] - e["start_dt"]).total_seconds()
                <= TRACKED_EARLY_START_MIN * 60):
            return True
    return False


def _same_day_dup(e, pool) -> bool:
    """The covering entry RESTARTS a description already used earlier the
    same day (an earlier ≥1m entry with the same desc that ended before it
    started) — the "resumed my reading timer and it ran through the
    meeting" pattern (user request 2026-07-29: a 57m `read fy2027
    priorities` dup fell under the 60m runaway floor and hid the CosmosDB
    meeting). A dup is its own overrun signal: nobody names a meeting's
    dedicated entry after an activity they already timed that morning, so
    no size guard applies on this path."""
    d = (e.get("desc") or "").strip().lower()
    if not d:
        return False
    for o in pool:
        if o is e or (o.get("desc") or "").strip().lower() != d:
            continue
        if (o["end_dt"] <= e["start_dt"]
                and o["start_dt"].date() == e["start_dt"].date()
                and (o["end_dt"] - o["start_dt"]).total_seconds() >= 60):
            return True
    return False


def _event_reclaimable(ev, entries, now) -> bool:
    """A COVERED ended event that should still show and be selectable —
    the "clock I didn't turn off swallowed my meetings" case (user request
    2026-07-29): converting it via Enter/⌥↵ carves the covering entry
    around the meeting (did-fast's MECE trim) and grants its points.

    A covering entry counts as overrun when EITHER it is >60m AND at least
    30m longer than the event (runaway clock — a meeting deliberately
    tracked as its own entry is about the meeting's length and stays
    hidden), OR it duplicates an earlier same-day entry (_same_day_dup).
    No recency or same-day cut ("I want it to span days, because often the
    stale toggl entry is from the previous day"): yesterday-started
    overnight clocks count as covering candidates too."""
    ev_min = (ev["end_dt"] - ev["start_dt"]).total_seconds() / 60
    if ev_min <= 0:
        return False
    pool = list(entries) + list(getattr(STATE, "entries_yday", []))
    for e in pool:
        if not (e["start_dt"] < ev["end_dt"] and e["end_dt"] > ev["start_dt"]):
            continue
        # The suspect must cover ≥80% of the meeting BY ITSELF. Granular,
        # deliberate tracking (several distinct entries across the window)
        # never produces a single dominating suspect, so good Toggl data
        # stays the default and the event stays hidden (user 2026-07-29:
        # "if there are good toggl entries, then toggl should be the
        # default, it's only hanger time entries that I want to suppress" —
        # a 13-minute 冥想 dup brushing the tail of a 45m PT session was
        # resurfacing the whole event).
        overlap = ((min(e["end_dt"], ev["end_dt"])
                    - max(e["start_dt"], ev["start_dt"])).total_seconds() / 60)
        if overlap < 0.8 * ev_min:
            continue
        ent_min = (e["end_dt"] - e["start_dt"]).total_seconds() / 60
        if ent_min > RECLAIM_MIN_ENTRY_MIN and ent_min >= ev_min + RECLAIM_SLACK_MIN:
            return True
        if _same_day_dup(e, pool):
            return True
    return False


def _past_event_picks(blk_name, events, entries, now, limit: int = 4) -> list[dict]:
    """Ended gcal events in this block that are either uncovered by any
    Toggl entry (the "Toggl shows nothing/one giant blob" case, 2026-07-17)
    or covered only by a runaway long entry (_event_reclaimable,
    2026-07-29). Shares _future_block_picks' item shape (is_event=True,
    raw event carried) so the existing event-cursor/Enter-conversion
    plumbing treats an uncovered past meeting identically to an upcoming
    one; only the Enter handler's did-fast-vs-tg-fast branch cares about
    past vs. future."""
    ended = [ev for ev in events if ev["end_dt"] <= now
             and (not _event_covered(ev, entries)
                  or _event_reclaimable(ev, entries, now))]
    return _future_block_picks(blk_name, ended, limit=limit)


def _block_cont_slots(blk_sh, slot_min):
    """Every (hour, minute) mark in a 2-hour block at ``slot_min`` resolution,
    starting at :00. Shared by the _block_*_cont helpers so their granularity
    stays in lockstep with _compact_block_lines' own marks (30-min for a
    standard 3-row card, 15-min for an 8-row focus card — a mismatch would
    leave the finer marks with no continuation lookup, reading as bare gaps
    instead of ◇ │ under a long-running entry/event)."""
    return [(blk_sh + off // 60, off % 60) for off in range(0, 120, slot_min)]


def _block_gcal_cont(blk_sh, ref, slot_min: int = 30) -> dict[tuple[int, int], str]:
    """Slot marks of a block covered by a gcal event → project style.

    Block picks only see what STARTS in the block, so an event flowing
    through it (a 4h workshop started two blocks earlier, or one spanning the
    whole block) used to leave the block looking empty. Covered marks instead
    draw the focus band's ◇ │ continuation glyphs — in future blocks and,
    through the event's end, in past blocks too."""
    out: dict[tuple[int, int], str] = {}
    for hh, mm in _block_cont_slots(blk_sh, slot_min):
        t = ref.replace(hour=hh, minute=mm, second=0, microsecond=0)
        for ev in STATE.events:
            if ev.get("transparency") == "transparent" or ev.get("all_day"):
                continue
            if ev["start_dt"] <= t < ev["end_dt"]:
                out[(hh, mm)] = (project_style(gcal_project_code(ev)), True)
                break
    return out


def _block_sleep_cont(blk_sh, ref, slot_min: int = 30) -> dict[tuple[int, int], str]:
    """Slot marks of a past block covered by an overnight 睡觉 entry → style.

    The sleep counterpart to _block_gcal_cont. _block_sleep_item only fills the
    header row, so a late wake-up sleeping clean through a block (e.g. 辰) left
    the rows below it blank. Marking the covered slots lets the compact
    renderer draw the ◇ │ continuation after the spillover header, so the block
    reads as 'still asleep' rather than empty."""
    out: dict[tuple[int, int], str] = {}
    for hh, mm in _block_cont_slots(blk_sh, slot_min):
        t = ref.replace(hour=hh, minute=mm, second=0, microsecond=0)
        for e in STATE.entries:
            if (e["desc"] or "").strip() != "睡觉":
                continue
            if e["start_dt"] <= t < e["end_dt"]:
                out[(hh, mm)] = project_style(e["project_id"])
                break
    return out


def _block_toggl_cont(blk_sh, ref, slot_min: int = 30) -> dict[tuple[int, int], str]:
    """Slot marks of a past block covered by ANY Toggl entry → style.

    Generalizes _block_sleep_cont to every tracked entry: an entry renders one
    row at its start slot, so the marks a >30m entry flows through drew as bare
    gridlines — on a past-day view a 3h entry read as two hours of nothing.
    Covered marks draw the ◇ │ continuation in the entry's project color, the
    same treatment gcal events already get."""
    out: dict[tuple[int, int], str] = {}
    for hh, mm in _block_cont_slots(blk_sh, slot_min):
        t = ref.replace(hour=hh, minute=mm, second=0, microsecond=0)
        for e in STATE.entries:
            if e["start_dt"] <= t < e["end_dt"]:
                out[(hh, mm)] = project_style(e["project_id"])
                break
    return out


def _mao_line(emojis, pts: float = 0) -> list[tuple[str, str]]:
    """卯 layout exception: one line instead of the standard four.

    The 4:00-6:00 block is sleep; the signals worth a row are the wake time,
    rendered with the sleep end-time convention (睡觉 →HH:MM), and the total
    minutes slept right-justified — including last night's pre-midnight
    portion (the day-barrier rule splits overnight sleep at 00:00, so the
    evening half lives in STATE.entries_yday). Wake = latest 睡觉 entry
    ending before noon; naps don't count toward either number.

    pts is the block's 分 (0分!G). It rides the right edge like every other
    block header's 分 (bug 2026-12-11: "卯 doesn't show the number of
    points achieved during that block" — the collapse dropped it).
    `卯:00 睡觉 →06:00      117m ₦4 143分`."""
    wake = None
    style = ""
    sleep_min = 0
    for e in STATE.entries:
        if (e["desc"] or "").strip() == "睡觉" and e["end_dt"].hour < 12:
            sleep_min += max(0, int((e["end_dt"] - e["start_dt"]).total_seconds() // 60))
            if wake is None or e["end_dt"] > wake:
                wake = e["end_dt"]
                style = project_style(e["project_id"])
    for e in STATE.entries_yday:
        if (e["desc"] or "").strip() == "睡觉" and e["start_dt"].hour >= 18:
            sleep_min += max(0, int((e["end_dt"] - e["start_dt"]).total_seconds() // 60))
    # Same shape as every other past block header (user request 2026-12-11:
    # "the same as 辰 (m -1n 分)"): name:00, label, padding, then minutes,
    # ₦N and 分 at the right edge — `卯:00 睡觉 →06:00      345m ₦4 143分`.
    fen_str = f"{int(round(pts))}分" if pts else ""  # never print a float repr
    zero = not pts and _block_zero_closed("卯", 4)
    if zero:
        fen_str = "0分"
    min_str = f" {sleep_min}m" if sleep_min else ""
    neon_str = f" {emojis}" if emojis else ""
    fen_tail = f" {fen_str}" if fen_str else ""
    out: list[tuple[str, str]] = []
    left = "卯:00 "
    out.append(("class:dim", left))
    label = ""
    if wake:
        label = f"睡觉 →{wake:%H:%M}"
        out.append((style, label))
    pad = max(0, WIDTH_HINT - dwidth(left) - dwidth(label)
              - dwidth(min_str) - dwidth(neon_str) - dwidth(fen_tail))
    out.append(("", " " * pad))
    if min_str:
        out.append(("class:dim", min_str))
    if neon_str:
        out.append(("class:dim", " "))
        out.append((NEON_PTS_STYLE, emojis))
    if fen_tail:
        out.append(("class:dim", " "))
        out.append((ZERO_PTS_STYLE if zero else "bold #ffffff", fen_str))
    out.append(("class:dim", "\n"))
    return out


def render_morning(bo_emojis: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """Past blocks (00:00 → detail-band start), Toggl-filled, one row per
    important allocation. Same compact format as the future (evening) view.

    On a PAST-DAY view (STATE.day_offset != 0) this covers the WHOLE day
    instead, all the way through 子 — render_all() skips render_focus_compact()
    entirely there (2026-08-15: that function's "last block of the day"
    fallback, written for TODAY's live view past 22:00, was firing on every
    past-day view too and rendering 亥/子 in the wide "current block" focus
    style — meaningless once the whole day is already elapsed, and it read
    as "亥 becomes the focus block just because it's last"). whole_day drops
    the loop's early-break (which can never reach 子 anyway: its own eh=23
    would need cutoff.hour >= 24) so every block renders through the same
    plain past-card pipeline as the rest of the day."""
    whole_day = STATE.day_offset != 0
    start, _ = detail_window()
    cutoff = view_now() if whole_day else start
    items = [e for e in STATE.entries if e["start_dt"] < cutoff]
    merged: list[dict] = []
    for e in items:
        end = min(e["end_dt"], cutoff)
        # Never merge across a block boundary — see _same_block (bug
        # 2026-08-11: a same-desc entry starting in the NEXT block would
        # otherwise vanish, glued onto the earlier block's span).
        if merged and merged[-1]["desc"] == e["desc"] \
                and _mergeable_desc(e["desc"]) \
                and _kid_tags(merged[-1].get("tags")) == _kid_tags(e.get("tags")) \
                and _same_block(merged[-1]["start_dt"], e["start_dt"]):
            # "contiguous" tracks whether every sub-entry butts directly up
            # against the next with no gap -- true for the common case (a
            # recurring filler like "generic placeholder" started right as
            # the previous one stopped), false if the same desc recurs
            # later with untracked time in between. Only a genuinely
            # contiguous merge has one well-defined span to retime to (see
            # _entry_edit_prefill / the edit-apply guard below, bug report
            # 2026-09-10: "select a generic placeholder... doesn't pull in
            # the time" -- entry_ids length > 1 blanked the prefill even
            # when the merge was gapless and retiming it is unambiguous).
            if e["start_dt"] != merged[-1]["end_dt"]:
                merged[-1]["contiguous"] = False
            merged[-1]["end_dt"] = end
            merged[-1]["ids"].append(e["id"])
            merged[-1]["tags"] = sorted(set(merged[-1].get("tags") or [])
                                        | set(e.get("tags") or []))
        else:
            merged.append({"start_dt": e["start_dt"], "end_dt": end,
                           "desc": e["desc"], "project_id": e["project_id"],
                           "tags": list(e.get("tags") or []),
                           "ids": [e["id"]], "contiguous": True})
        # The row's duration is the entry's REAL length, not the part before
        # the detail band (user report 2026-10-26: a 17:28-20:19 happy hour
        # read 151m because the cutoff was 20:00).
        merged[-1]["dur_end"] = e["end_dt"] if not e.get("running") else end

    bo_emojis = bo_emojis if bo_emojis is not None else _read_block_emojis()
    out: list[tuple[str, str]] = []
    if not STATE.entries_known:
        # A cold-start rate limit (402) leaves STATE.entries at its initial
        # empty list, same as a genuinely tracked-nothing morning -- without
        # this flag the two are indistinguishable, and every block below
        # would silently render as empty. _block_gaps already guards its own
        # "empty → HH:MM" flash against exactly this (2026-07-15), but this
        # function's actual entry listing never got the same guard, so a
        # cold-started janus (process restart mid-rate-limit) rendered a
        # confidently blank morning that read as "my entries are gone"
        # (user report 2026-09-05) instead of "not fetched yet."
        out.append(("class:dim", "⚠ Toggl unconfirmed — entries below may be incomplete\n"))
    for blk_name, blk_sh, blk_eh in BLOCKS:
        if not whole_day and blk_eh + 1 > cutoff.hour:
            break  # rest handled by the detail band
        pts = _block_display_pts(blk_name)  # clamped to Σ, same as the focus rules
        if blk_name == "卯":
            # Layout exception: the sleep block normally collapses to a single
            # wake-time line. But on an early wake you work through part of 卯
            # (prayer, ibx, …), and collapsing would HIDE those entries — the
            # "-1n prayer during 卯 isn't showing" bug (2026-07-03). Collapse
            # only when 卯 is genuinely all-sleep (no non-睡觉 tracked activity);
            # otherwise fall through and render it as a normal block.
            kmao_picks = _past_block_picks("卯", merged)
            if not any("睡觉" not in (p.get("label") or "") for p in kmao_picks):
                out += _mao_line(bo_emojis.get(blk_name, ""), pts)
                continue
        picks = _past_block_picks(blk_name, merged)
        # Entries that started in an EARLIER block and flow into this one
        # get a clipped, titled row here too — not just anonymous ◇ │ marks
        # (user report 2026-07-27) — UNLESS the spill's clipped end lines up
        # exactly with a real pick already in this block: that pick's own
        # start time already tells the reader the earlier entry ran right up
        # until then, so a second row repeating it is just noise (user
        # report 2026-08-10: "I don't need to show the :00 row since I know
        # lunch started at 未:43"). A spill that ends mid-gap (nothing lines
        # up with it) still gets its row — dropping it there would resurrect
        # the original anonymous-◇ bug.
        picks = _drop_redundant_spill(_block_spill_items(blk_sh, blk_eh, cutoff), picks) + picks
        sleep = _block_sleep_item(blk_sh, blk_eh, cutoff)
        # Same redundancy check as the spill items just above (user report
        # 2026-09-07): the sleep spillover is its own synthetic pick, built
        # by a separate function that never went through _drop_redundant_
        # spill, so a wake time landing exactly on the next real entry's
        # start (e.g. sleep clipped to 08:00-08:09, "generic placeholder"
        # starting 08:09) still duplicated it as an extra "巳:00 睡觉" row.
        if sleep and _drop_redundant_spill([sleep], picks):
            # No chronological [:4] slice here (bug 2026-09-17: 卯 showed the
            # 2m -1t at :54 and dropped the 8m 0t at :56 because the slice
            # cut whatever started LAST). _compact_block_lines already caps
            # the body by importance (running, then duration), so hand it
            # every pick and let it choose.
            picks = [sleep] + picks
        # Meetings that actually happened but never got a Toggl entry (or got
        # swallowed by one giant undifferentiated timer) — "turn a calendar
        # event into a time entry" for PAST meetings too, not just the
        # current/next block (user report 2026-07-17). Only events with no
        # overlapping raw entry show; one already covered by real Toggl data
        # renders normally via `picks` above, not duplicated here.
        event_picks = _past_event_picks(blk_name, STATE.events, STATE.entries, cutoff)
        # An uncovered event's own window must be carved OUT of the gap it
        # sits inside — else it flashes as both a correctly-labelled "(11)"
        # event row AND (redundantly) part of a generic "(Nm)" untracked-gap
        # row covering the same minutes (user report 2026-07-20).
        gaps = _split_gaps_around_events(_block_gaps(blk_sh, blk_eh, cutoff),
                                         [p["event"] for p in event_picks])
        full_block = (blk_eh + 1 - blk_sh) * 60
        # Drop a single gap that spans the whole (untracked) block — it would
        # just restate the empty grid the body already draws.
        if len(gaps) == 1 and gaps[0]["dur_min"] >= full_block:
            gaps = []
        # A finished spill that a gap or event row starts right after is
        # redundant too, not just one followed by a real pick (2026-09-17).
        picks = _drop_spills_covered_by(picks, gaps + event_picks)
        # The header is now the bare :00 slot, so every entry and gap is a body
        # row. _compact_block_lines merges them with the empty half-hour marks
        # and caps at 3 rows.
        body = picks + gaps + event_picks
        body.sort(key=lambda x: x["start_dt"])
        # Tracked reality (Toggl, incl. sleep) wins over the gcal plan on
        # elapsed blocks; merge order = ascending authority.
        cont = {**_block_sleep_cont(blk_sh, cutoff),
                **_block_gcal_cont(blk_sh, cutoff),
                **_block_toggl_cont(blk_sh, cutoff)}
        out += _compact_block_lines(blk_name, blk_sh, body, pts,
                                    bo_emojis.get(blk_name, ""), cont=cont,
                                    is_future=False, track_selection=True)
    return out


def _block_display_pts(name: str) -> int:
    """Per-block 分, mirrored directly from Neon's 0分 G:O cells — no
    reconstruction, no arithmetic guessing. fetch_points reads every block's
    VALUE straight from the sheet (a locked block's literal, or the live
    residual formula's own computed value), so block_points holds every
    nonzero block, current one included, and the displayed number always
    matches what Neon shows. A block the sheet shows empty returns 0.

    This used to also carry a SEPARATE "Σ − locked" arithmetic
    reconstruction (STATE.block_running_pts) as a cold-start fallback,
    before the first successful Neon read landed. That reconstruction was
    the actual source of at least two "impossible" block values shown on
    screen (5064分 on 2026-07-03, 6932分 on 2026-07-20) — a torn/mid-recalc
    read could poison the subtraction even when the direct-value read for
    every block individually stayed sane. User feedback (2026-07-20): "all
    you have to do is pull from neon" — so now there IS no other path:
    before the first successful read, this returns 0 (a blank header for a
    few seconds), never a guess.

    A block is a residual of the day's Σ (=D-SUM(locked) ≤ D), so it can
    NEVER exceed today_points. block_points and today_points update on
    different gates, so a stuck/torn block value can momentarily outrun Σ
    (666 shown on a 272分 day, 2026-07-02) — clamp to Σ as a second,
    independent line of defense (a block over the whole-day total is
    impossible, and capping it is strictly better than displaying nonsense)."""
    v = STATE.block_points.get(name, 0)
    return (min(v, STATE.today_points) if STATE.today_points > 0
            else min(v, _MAX_PLAUSIBLE_TOTAL))


# Blocks with a 0分 G:O cell (卯..亥); 子 is never scored.
_SCORED_BLOCKS = ("卯", "辰", "巳", "午", "未", "申", "酉", "戌", "亥")
ZERO_PTS_STYLE = "bold #ff5f5f"


def _block_zero_closed(name: str, blk_sh: int) -> bool:
    """A scored block that has ENDED with 0分 on a confirmed Neon read (JM
    2026-12-07: "when I get 0 points can you surface that for the block?").
    Blank stays blank for the in-progress block and before the viewed day's
    G:O row has been read."""
    if name not in _SCORED_BLOCKS or _block_display_pts(name):
        return False
    now = view_now()
    if STATE.block_points_day != now.date():
        return False
    end = now.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(hours=blk_sh + 2)
    return now >= end


def _detail_merge_past(win_start, win_end) -> list[dict]:
    """Toggl entries overlapping [win_start, win_end), clipped to the window and
    with consecutive same-desc fragments (stop/resume splits ≤60s apart) merged
    into one span. Chronological."""
    segs: list[dict] = []
    for e in sorted(STATE.entries, key=lambda x: x["start_dt"]):
        if e.get("running"):
            continue  # the live timer is the now-row's tail, not a past span
        s = max(e["start_dt"], win_start)
        en = min(e["end_dt"], win_end)
        if en <= s:
            continue
        desc = display_desc(e["desc"]) or "(blank)"
        # This band draws no chips, so a kid tag rides in the text: it keeps
        # Theo's and Ren's 中文 apart and says which is which.
        desc += "".join(f" #{k}" for k in sorted(_kid_tags(e.get("tags"))))
        if (segs and segs[-1]["desc"] == desc and _mergeable_desc(e["desc"])
                and (s - segs[-1]["end"]).total_seconds() <= 60):
            segs[-1]["end"] = en
        else:
            segs.append({"start": s, "end": en, "desc": desc, "pid": e["project_id"]})
    return segs


def _detail_entry_row(s, body_cls, body_text) -> list[tuple[str, str]]:
    """A focus-band row keyed by its real START time only — the end is implied by
    the next row's start (entries are tracked MECE / back-to-back), so we don't
    print a redundant end time."""
    prefix = f" {s:%H:%M} │ "
    space = max(1, WIDTH_HINT - dwidth(prefix) - 1)
    return [("class:time", prefix), (body_cls, truncate(body_text, space) + "\n")]


def _detail_gap_row(s, end) -> list[tuple[str, str]]:
    """A flashing untracked-time row, keyed by the gap's start (shown via the
    HH:MM prefix) and its real end (``end``, the next row's start — or the
    window/tail boundary for a trailing gap). Labelled "empty → HH:MM (Nm)",
    same solid-red-block↔plain-red-text pulse as the compact block view."""
    dur_min = max(0, int((end - s).total_seconds() // 60))
    label = _gap_label(end, dur_min)
    fill_cls = "class:no_entry_bg" if _gap_alarm_on() else "class:no_entry"
    prefix = f" {s:%H:%M} │ "
    space = max(1, WIDTH_HINT - dwidth(prefix) - 1)
    return [("class:time", prefix), (fill_cls, _gap_fill(label, space) + "\n")]


def _detail_rule_row(s, label, cls) -> list[tuple[str, str]]:
    """The 'you are here' now-row, anchored to its real start time, drawn as a
    full-width rule so it stands out from the rows above."""
    prefix = f" {s:%H:%M} │ "
    trail = max(0, WIDTH_HINT - dwidth(prefix) - dwidth(label) - 1)
    return [("class:time", prefix), (cls, f"{label} " + "─" * trail + "\n")]


def _detail_cap_per_block(shown, gap_starts) -> list[dict]:
    """Keep the focus band near DETAIL_ROWS lines per 地支 block: within each
    block keep the longest entries (gaps in the block count against the budget),
    absorbing the rest into their neighbours' implied spans."""
    gaps_in: dict = {}
    for gs in gap_starts:
        b = hour_to_block(gs.hour)
        key = b[0] if b else None
        gaps_in[key] = gaps_in.get(key, 0) + 1
    by_block: dict = {}
    for seg in shown:
        b = hour_to_block(seg["start"].hour)
        by_block.setdefault(b[0] if b else None, []).append(seg)
    keep: list[dict] = []
    for key, segs in by_block.items():
        budget = max(1, DETAIL_ROWS - gaps_in.get(key, 0))
        segs.sort(key=lambda s: (s["end"] - s["start"]).total_seconds(), reverse=True)
        keep.extend(segs[:budget])
    return keep


def _detail_past_rows(win_start, win_end, now, live) -> list[tuple[str, str]]:
    """The focus band's elapsed region, keyed by real START times (end implied by
    the next row). Tiny entries (< DETAIL_MIN) are absorbed rather than given a
    line; each block is held near DETAIL_ROWS lines by keeping its longest
    entries. Untracked stretches ≥ GAP_MIN render an explicit "empty → HH:MM
    (Nm)" label that pulses solid-red-block↔plain-red-text. When ``live`` the
    tail is the now-row (running timer at its real start, or the idle alarm)."""
    full = _detail_merge_past(win_start, win_end)  # all entries = coverage

    # Gaps come from FULL coverage, so an absorbed tiny entry never reads as a
    # gap. Trailing gap (after the last entry) is the live/past-day tail's job.
    # gap_ends is keyed by start and computed here (against FULL coverage, not
    # the display-filtered `shown`), so a gap's stated end time is always the
    # true closing entry's start — even when that entry itself gets absorbed or
    # capped out of `shown` and never appears as its own row.
    gap_starts: list = []
    gap_ends: dict = {}
    cursor = win_start
    for seg in full:
        if (seg["start"] - cursor).total_seconds() >= GAP_MIN * 60:
            gap_starts.append(cursor)
            gap_ends[cursor] = seg["start"]
        cursor = max(cursor, seg["end"])
    tail_cursor = cursor

    shown = [s for s in full
             if (s["end"] - s["start"]).total_seconds() >= DETAIL_MIN * 60]
    shown = _detail_cap_per_block(shown, gap_starts)

    rows = ([(s["start"], "e", s) for s in shown]
            + [(g, "g", None) for g in gap_starts])
    rows.sort(key=lambda r: r[0])

    out: list[tuple[str, str]] = []
    for tstart, kind, seg in rows:
        if kind == "g":
            out += _detail_gap_row(tstart, gap_ends[tstart])
            continue
        code = proj_code(seg["pid"])
        label = seg["desc"] + (f"  · {code}" if code else "")
        sty = (_placeholder_style() if _is_placeholder(seg["desc"])
               else (project_style(seg["pid"]) or "class:past"))
        out += _detail_entry_row(seg["start"], sty, label)

    if not live:
        if (win_end - tail_cursor).total_seconds() >= GAP_MIN * 60:
            out += _detail_gap_row(tail_cursor, win_end)
        return out

    # Live tail (today, now inside the window).
    if STATE.current:
        try:
            rs = dt.datetime.fromisoformat(STATE.current.get("start", "")).astimezone(_tz())
        except Exception:
            rs = tail_cursor
        rs = max(rs, win_start)
        if (rs - tail_cursor).total_seconds() >= GAP_MIN * 60:
            out += _detail_gap_row(tail_cursor, rs)
        desc = display_desc(STATE.current.get("description") or "")
        code = proj_code(STATE.current.get("project_id"))
        el = max(0.0, (now - rs).total_seconds())
        m, s = divmod(int(el), 60)
        label = f"▶ {desc}" + (f" · {code}" if code else "") + f"  {m}m{s:02d}.{int((el % 1) * 10)}s"
        cls = (f"bold {_placeholder_style(now)}" if _is_placeholder(desc)
               else (f"bold {project_style(STATE.current.get('project_id'))}".strip() or "class:running"))
        out += _detail_rule_row(rs, label, cls)
    elif STATE.current_known:
        since = _idle_since(now) or tail_cursor
        el = max(0.0, (now - since).total_seconds())
        m, s = divmod(int(el), 60)
        curblk = "█" if int(now.timestamp() * 2) % 2 == 0 else " "
        label = f"{curblk} NO TIME ENTRY  {m}m{s:02d}.{int((el % 1) * 10)}s"
        out += _detail_rule_row(since, label, "class:no_entry")
    # else: timer state unconfirmed (rate-limited fetch) → no alarm row.
    return out


def render_detail() -> list[tuple[str, str]]:
    start, end = detail_window()
    now = view_now()
    viewing_today = STATE.day_offset == 0
    effective_hour = now.hour + STATE.scroll_min // 60
    cur = hour_to_block(effective_hour)
    nxt = next_block(effective_hour)
    prv = prev_block(effective_hour)

    scroll_suffix = f" (+{STATE.scroll_min}m)" if STATE.scroll_min else ""
    bo_emojis = _read_block_emojis()

    if nxt:
        # Normal: current block header at top
        top_name = cur[0] if cur else "?"
    else:
        # No next block: show prev block header at top, current at bottom
        top_name = prv[0] if prv else "?"

    top_emojis = bo_emojis.get(top_name, "")
    top_pts = _block_display_pts(top_name)
    top_label = f"{top_name}{' ' + top_emojis if top_emojis else ''}"
    top_label += scroll_suffix
    out: list[tuple[str, str]] = section_rule(top_label, focus=True, pts=top_pts)

    # Elapsed region: real entry spans + flashing gap rows (+ the live now-row
    # tail). Today renders [start, now]; a past day renders the whole window.
    now_in = start <= now <= end
    past_win_end = min(now, end) if viewing_today else end
    out += _detail_past_rows(start, past_win_end, now, live=(viewing_today and now_in))

    # Future region keeps the 15-min gcal preview grid, from the next slot
    # boundary at/after now (skipped entirely on a past-day view).
    gcal_shown: set[str] = set()
    if viewing_today:
        fut = max(now, start)
        slot = fut.replace(minute=(fut.minute // SLOT_MIN) * SLOT_MIN,
                           second=0, microsecond=0)
        if slot < fut:
            slot += dt.timedelta(minutes=SLOT_MIN)
        while slot < end:
            slot_end = slot + dt.timedelta(minutes=SLOT_MIN)
            label, gcal_sty = _slot_label_gcal(slot, slot_end)
            # Show a gcal title only on its first slot, then just the color bar.
            if label and label.startswith("◇ "):
                raw_title = label[2:].strip()
                if raw_title in gcal_shown:
                    label = "◇ │"
                else:
                    gcal_shown.add(raw_title)
            time_str = f"{slot:%H:%M}"
            full = max(1, WIDTH_HINT - len(time_str) - 4)
            space = full if label.startswith("◇ ") else min(DESC_MAX, full)
            content = f" │ {truncate(label or '·', space)}\n"
            out.append(("class:time", f" {time_str}"))
            out.append((gcal_sty or "class:future", content))
            slot = slot_end
    # Bottom block header
    if nxt:
        bot_name, bot_sh, bot_eh = nxt
    elif cur:
        bot_name, bot_sh, bot_eh = cur
    else:
        bot_name = None
    if bot_name:
        bot_emojis = bo_emojis.get(bot_name, "")
        bot_pts = _block_display_pts(bot_name)
        bot_label = f"{bot_name}{' ' + bot_emojis if bot_emojis else ''}"
        out += section_rule(bot_label, focus=True, pts=bot_pts)
    return out


def _slot_label_toggl(slot_s, slot_e):
    overlapping = [e for e in STATE.entries if e["start_dt"] < slot_e and e["end_dt"] > slot_s]
    if not overlapping:
        return "", None
    if len(overlapping) == 1:
        e = overlapping[0]
        code = proj_code(e["project_id"])
        return (f"{display_desc(e['desc']) or '(blank)'}" + (f"  · {code}" if code else ""), e["project_id"])
    descs = ", ".join(dict.fromkeys(display_desc(e["desc"]) or "?" for e in overlapping))
    # Use the longest-overlap entry's project for color
    dominant = max(overlapping, key=lambda e: (min(e["end_dt"], slot_e) - max(e["start_dt"], slot_s)).total_seconds())
    return f"{len(overlapping)}× {descs}", dominant["project_id"]


def _slot_label_gcal(slot_s, slot_e):
    """Return (label, style_str) for a gcal slot. style_str may be empty."""
    overlapping = [
        ev for ev in STATE.events
        if ev["start_dt"] < slot_e and ev["end_dt"] > slot_s
        and ev.get("transparency") != "transparent"
        and not ev.get("all_day")
    ]
    if not overlapping:
        return "", ""
    if len(overlapping) == 1:
        ev = overlapping[0]
        sty = project_style(gcal_project_code(ev))
        # Exact start time: slots are 15-min, so a 09:05 start would otherwise
        # read as 09:00 off the time column.
        return f"◇ {ev['start_dt']:%H:%M} {event_title(ev)}", sty
    dominant = max(overlapping, key=lambda ev: (min(ev["end_dt"], slot_e) - max(ev["start_dt"], slot_s)).total_seconds())
    sty = project_style(gcal_project_code(dominant))
    titles = ", ".join(event_title(ev) for ev in overlapping)
    return f"◇ {len(overlapping)}× {titles}", sty


def render_evening(bo_emojis: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """Future blocks (detail-band end → 22:00), gcal-filled, in the same
    compact format as the past (morning) view."""
    start, end = detail_window()
    # When the detail band already reaches midnight (子 is the current or
    # next block, end_h=24 → end lands on the NEXT day), the day is fully
    # rendered. The old `cutoff.hour` compare saw 0 there and re-rendered
    # 卯–戌 after 子 as phantom next-day blocks (user report 2026-07-27:
    # "one day should not bleed into the next").
    if end.date() != start.date():
        return []
    cutoff = end
    bo_emojis = bo_emojis if bo_emojis is not None else _read_block_emojis()
    out: list[tuple[str, str]] = []
    for name, sh, eh in BLOCKS:
        if eh + 1 <= cutoff.hour:
            continue
        if sh >= 22:
            break
        picks = sorted(
            _future_block_picks(name, STATE.events)
            + _future_free_gaps(sh, eh, view_now()),
            key=lambda p: p["start_dt"])
        cont = _block_gcal_cont(sh, cutoff)
        # track_selection: evening blocks were the one stretch of the day the
        # event cursor could not reach (render_all's reset + EXTEND contract
        # covers morning and the focus band) — Tab stopped dead after the
        # next block (user report 2026-07-30: "I can't select anything after
        # 申"), which also put late-day meetings out of ⌥↵/^X's reach.
        out += _compact_block_lines(name, sh, picks, 0, bo_emojis.get(name, ""),
                                    cont=cont, is_future=True,
                                    track_selection=True)
    return out


def render_current_bottom() -> list[tuple[str, str]]:
    """Mirror of the running timer, pinned above the footer so it's always visible.
    The ticking elapsed timer (tenths heartbeat) leads on the LEFT — where the eye
    looks for it — then the desc; the wall clock is right-justified.

    Selectable (user request 2026-08-08): render_all() appends this row's
    {"kind": "current"} into STATE.visible_events whenever a timer is
    running, so Tab/click select it like any other row. ↵ arms an edit
    (2026-08-09: "hitting enter to edit it is more natural than enter to
    stop" — matches the main pane's own running-entry row); ⌥↵ runs /done
    (stop + grant points); plain stop is ^S, already global. Both fragments
    carry the same click handler — _current_row_click, not the plain
    _row_click — so a swipe-right gesture anywhere on the line (MOUSE_DOWN
    here, MOUSE_UP far enough to the right) runs the /done action directly
    instead of just selecting."""
    now = dt.datetime.now(_tz())
    clock = f"{now:%H:%M:%S} "  # wall clock: no sub-second; heartbeat lives on the task timer
    cur = STATE.current
    width = _live_width()
    # Past-day badge on the pinned bar too (bug 2026-10-12: "I can't see time
    # from 卯 in today's janus"): the header's ◀ badge scrolls off the top on
    # a tall whole-day view, so after filling in yesterday the screen read as
    # today. This bar is always visible, so it carries the viewed day as well.
    badge = f"◀ {view_now():%a %-m/%-d} ⎋ " if STATE.day_offset != 0 else ""
    badge_frag = [("class:no_entry", badge)] if badge else []
    if not cur:
        label, style = " (no timer)", "class:idle"
        since = _untracked_since(now)
        if since is not None:
            # 2.5h and 6.5h holes on 10-13/10-14 before a catch-up burst
            # (2026-10-17): the bar is always visible, so it carries the
            # hole while it is still cheap to fill.
            gap_m = int((now - since).total_seconds() // 60)
            label = f" (no timer) · untracked since {since:%H:%M} ({gap_m}m)"
            style = "class:no_entry"
        pad = max(0, width - dwidth(label) - dwidth(badge) - len(clock))
        return [(style, label + " " * pad), *badge_frag,
                ("class:time", f"{clock}\n")]
    cur_id = cur.get("id")
    try:
        st = dt.datetime.fromisoformat(cur.get("start", "")).astimezone(_tz())
    except Exception:
        st = now
    # Keyed on the running entry's own identity (start_dt + entry_ids) —
    # NOT a bare {"kind": "current"} singleton, which stayed "selected"
    # across a running-entry SWITCH and could retarget a pending edit onto
    # a different entry than the one actually selected (2026-09-07). Must
    # match render_all()'s identical construction of this same item's shape
    # for STATE.visible_events, or Enter's lookup there would never find
    # this row as selected.
    key = _sel_key({"kind": "current", "start_dt": st,
                    "entry_ids": [cur_id] if cur_id is not None else []})
    is_sel = STATE.event_sel == key
    click = _current_row_click(key)  # swipe-aware handler, not _row_click's plain click-to-select
    desc = display_desc(cur.get("description") or "") or "(no description)"
    pid = cur.get("project_id")
    code = toggl_project_code(pid, cur.get("description"))
    elapsed = (now - st).total_seconds()
    m, s = divmod(max(0, int(elapsed)), 60)
    frac = int((elapsed % 1) * 10)  # tenths of a second
    dur = f"{m}m{s:02d}.{frac}s"
    recording = _rec_active_for(cur.get("description"))
    rec_sfx = " 🎙" if recording else ""
    left = f" ▶ {dur}  {desc}{rec_sfx}"
    if code:
        left += f" · {code}"
    style = project_style(code) or "class:running"
    if is_sel:
        style = f"{style} bg:#3a3a3a".strip()
        time_style = "class:selected_accent"
    else:
        time_style = "class:time"
    dot_frags = _rec_level_dot_frags(click) if recording else []
    dots_width = sum(dwidth(t) for _, t, *_ in dot_frags)
    # Narrow pane: truncate the description, never the clock (2026-10-03).
    left = truncate(left, max(0, width - dots_width - dwidth(badge) - len(clock)))
    pad = max(0, width - dwidth(left) - dots_width - dwidth(badge) - len(clock))
    return [
        _frag(f"bold {style}".strip(), left, click),
        *dot_frags,
        _frag(time_style, f"{'':>{pad}}", click),
        *[_frag(st, t, click) for st, t in badge_frag],
        _frag(time_style, f"{clock}\n", click),
    ]


HINT_LINE = " type to run · Tab/↓↑ select · ⌥↓ calendar ⌥↑ input · ↵ edit/fill · ⌥↵ did · ^O block · ^P split · ^X del event/entry · esc cancel · ^_/^= day · ^S stop · ^R refresh · ^J/^K scroll · ^Q quit"


def render_footer() -> list[tuple[str, str]]:
    # One line: the flash when active (auto-expires), otherwise the key hints.
    # Collapsing to a single line keeps the input box pinned tight to the bottom.
    # A long error is truncated here BY DESIGN (2026-10-20): the full text goes
    # to the event log (JE "outcome error"), which is the thing to read when an
    # error needs diagnosing -- the footer never grows to accommodate it.
    #
    # Exception: a pending ASK (see ask()). janus is waiting on the ❯ box,
    # so the question stays up, un-clipped (wrap, up to ASK_MAX_LINES),
    # until the target is consumed. A flash fired meanwhile (e.g. "$ did
    # ...") still wins while it is live, then the question comes back.
    if STATE.flash and time.monotonic() < STATE.flash_until:
        sty = STATE.flash_style or "class:flash"
        return [(sty, f" ▸ {STATE.flash}\n")]
    q = pending_ask()
    if q:
        return [("class:ask", f" ? {q}  · answer in the ❯ box above")]  # no "\n": it would cost a blank wrapped line
    return [("class:hint", HINT_LINE + "\n")]


ASK_MAX_LINES = 3


def footer_height() -> Dimension:
    """One line normally (by design, see render_footer); up to ASK_MAX_LINES
    while a question is pending so it is never clipped."""
    if pending_ask():
        return Dimension(min=1, max=ASK_MAX_LINES)  # preferred = wrapped content height
    return Dimension.exact(1)


def _current_block_lines(blk_name, blk_sh, blk_eh, now, emojis) -> list[tuple[str, str]]:
    """The current (in-progress) block, compact-card style, FOCUS_ROWS body
    rows — same picks/gaps pipeline render_morning uses for a PAST block,
    just clipped to ``now`` instead of a fixed cutoff. The running entry (if
    any) is already in STATE.entries with end_dt continuously extended to
    now by fetch_today, so it flows through the ordinary merge/pick path and
    only needs its "running" flag carried through for the ▶ marker; idle
    time since the last entry falls out of _block_gaps (now cutoff-aware)
    as an ordinary flashing gap row, same as any other block.

    The elapsed portion (real Toggl data) is only half the picture: the
    REST of the block — meetings in progress right now or scheduled later,
    before the block ends — used to be invisible, drawn only as an anonymous
    "◇ │" continuation glyph with no title (user report 2026-07-15: "it
    doesn't seem like janus is showing the other events... specifically the
    other three meetings"). Not-yet-ENDED gcal events within this block
    (end_dt > now — covers both "starting later" and "already in progress",
    the latter matters most for turning a live meeting into a time entry) are
    folded in via _future_block_picks, same source render_evening uses for
    every other future block.

    An event that already ENDED earlier in this still-open block, with no
    covering Toggl entry, used to have neither path catch it: not "upcoming"
    (already ended) and not visited by render_morning (block isn't over yet)
    — it just vanished into the generic untracked-gap row instead, which
    labels its span "(Nm)" (both parenthesized AND minute-suffixed — neither
    of the two real conventions), reading as an anonymous idle stretch
    instead of the actual meeting that happened (user report 2026-07-20:
    "old events... rather than list '11m' just list (11)"). _past_event_picks
    (the same helper render_morning uses) closes that gap here too."""
    items = [e for e in STATE.entries if e["start_dt"] < now]
    merged: list[dict] = []
    for e in items:
        end = min(e["end_dt"], now)
        # Never merge across a block boundary — see _same_block (bug
        # 2026-08-11: a same-desc entry starting in the NEXT block would
        # otherwise vanish, glued onto the earlier block's span).
        if merged and merged[-1]["desc"] == e["desc"] \
                and _mergeable_desc(e["desc"]) \
                and _kid_tags(merged[-1].get("tags")) == _kid_tags(e.get("tags")) \
                and _same_block(merged[-1]["start_dt"], e["start_dt"]):
            # See render_morning's identical merge loop for why this is
            # tracked (bug report 2026-09-10: multi-id merges blanked the
            # edit prefill's time even when genuinely gapless/retimeable).
            if e["start_dt"] != merged[-1]["end_dt"]:
                merged[-1]["contiguous"] = False
            merged[-1]["end_dt"] = end
            merged[-1]["running"] = merged[-1].get("running") or e.get("running")
            merged[-1]["ids"].append(e["id"])
            merged[-1]["tags"] = sorted(set(merged[-1].get("tags") or [])
                                        | set(e.get("tags") or []))
        else:
            merged.append({"start_dt": e["start_dt"], "end_dt": end, "desc": e["desc"],
                           "project_id": e["project_id"], "running": e.get("running", False),
                           "tags": list(e.get("tags") or []),
                           "ids": [e["id"]], "contiguous": True})
    picks = _past_block_picks(blk_name, merged, limit=FOCUS_ROWS)
    # A still-relevant entry that STARTED in the previous block (e.g. a run
    # crossing 20:00 into 亥) gets a clipped, titled, selectable row — not
    # just anonymous ◇ │ continuation marks (user report 2026-07-27), unless
    # it's redundant with a real pick already anchoring this block (user
    # report 2026-08-10; see _drop_redundant_spill / the render_morning gate).
    picks = _drop_redundant_spill(_block_spill_items(blk_sh, blk_eh, now), picks) + picks
    sleep = _block_sleep_item(blk_sh, blk_eh, now)
    # Same redundancy check as the spill items just above (user report
    # 2026-09-07): see render_morning's identical gate for the full story.
    if sleep and _drop_redundant_spill([sleep], picks):
        picks = [sleep] + picks  # no [:N] slice — the body cap ranks by importance
    upcoming = [ev for ev in STATE.events if ev["end_dt"] > now]
    event_picks = _future_block_picks(blk_name, upcoming, limit=FOCUS_ROWS)
    ended_event_picks = _past_event_picks(blk_name, STATE.events, STATE.entries, now, limit=FOCUS_ROWS)
    gaps = _split_gaps_around_events(_block_gaps(blk_sh, blk_eh, now),
                                     [p["event"] for p in ended_event_picks])
    # The block's REMAINING minutes get free rows too (window starts at now),
    # so "how much of this block is still mine" reads directly off the card.
    free_rows = _future_free_gaps(blk_sh, blk_eh, now)
    # Finished spills followed by a gap/event row are redundant (2026-09-17);
    # free rows are deliberately NOT in this list — a running spill's clipped
    # end is `now`, exactly where the first free row starts.
    picks = _drop_spills_covered_by(picks, gaps + event_picks + ended_event_picks)
    body = picks + gaps + event_picks + ended_event_picks + free_rows
    body.sort(key=lambda x: x["start_dt"])
    cont = {**_block_sleep_cont(blk_sh, now, slot_min=15), **_block_gcal_cont(blk_sh, now, slot_min=15),
            **_block_toggl_cont(blk_sh, now, slot_min=15)}
    pts = _block_display_pts(blk_name)
    return _compact_block_lines(blk_name, blk_sh, body, pts, emojis, cont=cont,
                                is_future=False, max_rows=FOCUS_ROWS,
                                track_selection=True)


def render_focus_compact(bo_emojis: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """Current + next block, in the SAME compact-card style as the rest of
    the day (render_morning / render_evening) — just FOCUS_ROWS body rows
    instead of the usual 3. Replaces the old dash-ruled "detail band"
    (section_rule + _detail_past_rows + a 15-min gcal preview grid + a
    ticking timer bar), which the user found visually inconsistent
    (2026-07-15: "I like the way 午 is rendering... but not 巳... render in
    the same style I do for the rest of the day"). The running task still
    gets a distinct ▶ marker (_compact_block_lines' is_running branch) and
    idle time still flashes via the same gap treatment as every other
    block — folded into the ordinary picks pipeline instead of a separate
    live-row/alarm code path.

    The event cursor spans BOTH blocks here (and, via render_all's shared
    reset, the whole day): each _compact_block_lines(track_selection=True)
    call EXTENDS STATE.visible_events — the next block's events were
    previously untrackable at all (Tab could only ever reach the current
    block's), which read as "can't select future calendar entries" (user
    report 2026-07-15)."""
    now = view_now()
    cur = hour_to_block(now.hour)
    nxt = next_block(now.hour)
    bo_emojis = bo_emojis if bo_emojis is not None else _read_block_emojis()
    out: list[tuple[str, str]] = []
    if cur and not nxt:
        # Last block of the day (子): detail_window anchors the band at
        # prev + current, and render_morning stops at the band start
        # trusting the band to cover the rest — but only cur/nxt rendered
        # here, so 亥 vanished entirely after 22:00 and on every past-day
        # view (user report 2026-07-27). Render the fully-elapsed 亥 the
        # same way as the current block; everything inside is clipped to
        # `now`, which is past its end, so it reads as a plain past card.
        prv = prev_block(now.hour)
        if prv:
            name, sh, eh = prv
            out += _current_block_lines(name, sh, eh, now, bo_emojis.get(name, ""))
    if cur:
        name, sh, eh = cur
        out += _current_block_lines(name, sh, eh, now, bo_emojis.get(name, ""))
    if nxt:
        name, sh, eh = nxt
        picks = sorted(
            _future_block_picks(name, STATE.events, limit=FOCUS_ROWS)
            + _future_free_gaps(sh, eh, now),
            key=lambda p: p["start_dt"])
        cont = _block_gcal_cont(sh, now, slot_min=15)
        out += _compact_block_lines(name, sh, picks, 0, bo_emojis.get(name, ""),
                                    cont=cont, is_future=True, max_rows=FOCUS_ROWS,
                                    track_selection=True)
    return out


def _block_of(t: dt.datetime) -> tuple[str, int]:
    """(branch, start_hour) of the 2-hour block holding `t` — the full
    12-branch day (丑/寅 included), unlike BLOCKS' waking-day layout table."""
    sh = (t.hour // 2) * 2
    return next(b for b, h in BLOCK_SCHEDULE if h == sh), sh


def render_block_view() -> list[tuple[str, str]]:
    """^G: one block, full-screen, every raw Toggl entry in it — no merging,
    no 3-row cap, no tiny-entry absorption (JM 2026-11-02: "look at all time
    entries in a block … same way I can look at the details of a task").
    Untracked stretches of 2+ minutes show as gap rows, and rows carry start
    times only, the end being the next row's start (JM 2026-11-05). Every
    row registers in STATE.visible_events, so ↑/↓, ↵, ⌥↵, ^P, ^X and ^G
    (points) act here exactly as on the main timeline. Esc returns."""
    name, sh = STATE.block_view
    day = view_now().replace(hour=0, minute=0, second=0, microsecond=0)
    bs = day + dt.timedelta(hours=sh)
    be = bs + dt.timedelta(hours=2)
    now = view_now()
    entries = sorted((e for e in STATE.entries
                      if e["start_dt"] < be and e["end_dt"] > bs),
                     key=lambda e: e["start_dt"])
    tracked = sum(int((min(e["end_dt"], be, now) - max(e["start_dt"], bs))
                      .total_seconds() // 60) for e in entries)
    pts = _block_display_pts(name)
    left = f"{name} {sh:02d}:00–{(sh + 2) % 24:02d}:00  {day:%a %m/%d}"
    zero = not pts and _block_zero_closed(name, sh)
    right = f"{len(entries)} entries · {fmt_dur(tracked)} tracked" + (
        f" · {int(round(pts))}分" if pts else (" · 0分" if zero else ""))
    out: list[tuple[str, str]] = [
        ("class:header", left),
        ("class:dim", " " * max(1, WIDTH_HINT - dwidth(left) - dwidth(right)) + right + "\n"),
        ("class:rule", "─" * WIDTH_HINT + "\n"),
    ]
    if not STATE.entries_known:
        out.append(("class:dim", "⚠ Toggl unconfirmed — entries below may be incomplete\n"))

    def gap_row(gs, ge):
        mins = int((ge - gs).total_seconds() // 60)
        if mins < BLOCK_VIEW_GAP_MIN:
            return
        item = {"kind": "empty", "start_dt": gs, "dur_min": mins}
        STATE.visible_events.append(item)
        is_sel, click, marker = _row_selection(_sel_key(item))
        tcol = f" {gs:%H:%M}  "
        out.extend(marker)
        out.append(_frag("class:selected_accent" if is_sel else "class:time", tcol, click))
        out.append(_frag("class:selected_bg" if is_sel else "class:no_entry",
                         _gap_fill(f"untracked ({fmt_dur(mins)})",
                                   max(1, WIDTH_HINT - dwidth(tcol))) + "\n", click))

    cursor = bs
    for e in entries:
        if e["start_dt"] > cursor:
            gap_row(cursor, min(e["start_dt"], now))
        running = bool(e.get("running"))
        end = min(e["end_dt"], now) if running else e["end_dt"]
        dur = int((end - e["start_dt"]).total_seconds() // 60)
        item = {"kind": "entry", "start_dt": e["start_dt"], "entry_ids": [e["id"]],
                "raw_desc": e["desc"], "project_id": e["project_id"],
                "dur_min": dur, "running": running, "contiguous": True,
                "tags": list(e.get("tags") or [])}
        STATE.visible_events.append(item)
        is_sel, click, marker = _row_selection(_sel_key(item))
        # Real start even when the entry spills across the block edge;
        # ↳ / ↦ say which side it crosses.
        tcol = (f"{'↳' if e['start_dt'] < bs else ' '}{e['start_dt']:%H:%M}"
                f"{'↦' if end > be else ' '} ")
        tail = ("▶ " if running else "") + _entry_dur_display(dur, e["desc"], [e["id"]])
        tags = _visible_tags(e.get("tags"))
        avail = max(1, WIDTH_HINT - dwidth(tcol) - dwidth(tail) - _tag_chips_width(tags) - 1)
        label = truncate(display_desc(e["desc"]) or "(blank)", avail)
        sty = project_style(toggl_project_code(e["project_id"], e["desc"]))
        if is_sel:
            sty = f"bold {sty} bg:#3a3a3a".strip()
        out.extend(marker)
        out.append(_frag("class:selected_accent" if is_sel else "class:time", tcol, click))
        out.append(_frag(sty or ("class:selected_bg" if is_sel else "class:past"), label, click))
        out.extend(_tag_chip_frags(tags, click, sty))
        out.append(_frag("class:selected_bg" if is_sel else "",
                         " " * (avail - dwidth(label) + 1), click))
        out.append(_frag("class:running" if running else "class:dim", tail + "\n", click))
        cursor = max(cursor, end)
    if cursor < min(be, now):
        gap_row(cursor, min(be, now))
    if not entries and now <= bs:
        out.append(("class:idle", "block hasn't started\n"))
    out.append(("class:hint", "\n esc back · ↑↓ select · ↵ edit/fill · ⌥↵ did · "
                              "^G fix 分 · ^P split · ^X del\n"))
    return out


def render_all() -> list[tuple[str, str]]:
    _sync_width()
    if NEON.tab:
        STATE.visible_events = []
        # Held at line 0: a timeline scrolled halfway down must not carry its
        # vertical_scroll into the grid, which fills the window exactly.
        return _hold_scroll(render_neon_tab(), 0)
    if STATE.block_view is not None:
        STATE.visible_events = []
        return _hold_scroll(render_block_view(), _main_scroll())
    # Event cursor spans the WHOLE day now (past blocks' uncovered meetings,
    # the current + next block) — reset once here, before anything renders,
    # so render_morning's registrations survive render_focus_compact's (each
    # _compact_block_lines(track_selection=True) call only EXTENDs the list).
    STATE.visible_events = []
    # Computed once per render_all() pass rather than once per sub-render —
    # 4 of the day's block-render functions each independently re-read and
    # re-parsed build-order.md from disk before this (2026-09-02 CPU-burn fix).
    bo_emojis = _read_block_emojis()
    parts: list[tuple[str, str]] = []
    parts += render_header()
    parts += render_habits_today(bo_emojis)
    parts += render_morning(bo_emojis)
    # The focus band (divider + render_focus_compact) only means anything on
    # TODAY's live view — "where now is" and the current/next block cards.
    # On a past day render_morning() above already covers the whole day
    # (2026-08-15, see its own docstring), so there's no "now" to mark and
    # nothing left for render_focus_compact to add.
    if STATE.day_offset == 0:
        # The rule that used to mark a fixed 22:00 sleep boundary (removed
        # 2026-07-19 — a clock-time marker made little sense once focus blocks
        # already carry their own visual weight) moves here instead: a plain
        # divider marking where "now" actually is, right before the current/next
        # focus band — the boundary a glance actually needs.
        parts.append(("class:rule", "─" * WIDTH_HINT + "\n"))
        parts += render_focus_compact(bo_emojis)
    parts += render_evening(bo_emojis)
    if STATE.current:
        # The pinned bottom-bar mirror of the running timer (render_current_
        # bottom) is a separate Window from main_window, so it can't reset or
        # populate visible_events itself without an implicit ordering
        # dependency on which window paints first — appended here instead,
        # in the one function that already owns the reset (user request
        # 2026-08-08: make that row selectable; 2026-08-09: ↵ now arms an
        # edit — same as the main pane's own running-entry row — since
        # that's the more natural default; ⌥↵/swipe-right still runs /done;
        # plain stop moved to ^S, already a global unconditional stop so no
        # new binding was needed).
        # entry_ids/start_dt/project_id/running give this item the same
        # shape as a "kind": "entry" row so it can share _entry_edit_prefill
        # and the edit_target arm/apply path verbatim. raw_desc mirrors the
        # shape every other selectable row carries, so the ⌥↵ handler's
        # existing STATE.recording dedup check (which reads
        # item.get("raw_desc")) recognizes this row when it IS the entry
        # being recorded, instead of double-firing did-fast.
        cur_id = STATE.current.get("id")
        try:
            cur_start = dt.datetime.fromisoformat(STATE.current.get("start", "")).astimezone(_tz())
        except Exception:
            cur_start = dt.datetime.now(_tz())
        STATE.visible_events.append({
            "kind": "current",
            "raw_desc": STATE.current.get("description") or "",
            "entry_ids": [cur_id] if cur_id is not None else [],
            "start_dt": cur_start,
            "project_id": STATE.current.get("project_id"),
            "tags": list(STATE.current.get("tags") or []),
            "running": True,
        })
    _heal_selection()  # ⌥↵ keeps the cursor on its row (2026-12-07)
    # Hold the viewport where it is once the selection marker expires —
    # see _hold_scroll (bug 2026-09-28: short terminals snapped to the top).
    return _hold_scroll(parts, _main_scroll())


# NB: the current-timer mirror (render_current_bottom) is pinned ABOVE the input
# box; the key-hint/flash line (render_footer) is pinned BELOW it — mirroring
# Claude Code, where the shortcut hints sit under the prompt. See the root
# HSplit for the ordering.


# ─── Command execution ─────────────────────────────────────────────────────

_POINTS_LOG_CMD_RE = re.compile(r"^[+-]\d+(?=\s|$)")


def _is_points_log_cmd(part: str) -> bool:
    """A typed 分 log: leading signed points, then (usually) @domain and a
    note — "+90 @m5x2 monthly sync", "-15 @m5x2 late fee". Routed straight
    to did-fast, never tg-fast (no timer is involved; 2026-09-18). Only a
    LEADING "-N" counts: "-1t"/"-1g" habit names and "1815-1843" ranges
    never match (the digits must be followed by whitespace or end)."""
    return bool(_POINTS_LOG_CMD_RE.match(part.strip()))


# 0n habits whose cell JM writes as a number, not a timer (2026-10-25: "janus
# won't let me write to 其他人, that's something I should be able to write to
# directly on the 0n page"). "其他人 3" used to reach tg-fast, whose bare
# trailing-N rule made a 3-minute Toggl entry and left the 0n cell untouched;
# it now goes to did-fast, which writes the value into today's 0n cell. The
# bare name with no number still starts a timer.
# NVC (2026-12-03): its cell holds 分, so "nvc 5" is 5 points, not a 5-minute timer.
# ontime (2026-12-12): same, "ontime 20" = kids were ready on time.
DIRECT_0N_HABITS = {"其他人", "nvc", "NVC", "ontime"}
_DIRECT_0N_RE = re.compile(r"^(\S+)\s+\d+(?:\.\d+)?$")


def _is_direct_0n_write(part: str) -> bool:
    m = _DIRECT_0N_RE.match(part.strip())
    return bool(m and m.group(1) in DIRECT_0N_HABITS)


_D_CMD_RE = re.compile(r"^/d\s+(\S.*)$", re.S)
# Trailing form (2026-10-19): "QBR in person [180] /d". Without it the text fell
# through to the plain timer path and the literal "/d" became the Toggl description.
_D_TRAIL_RE = re.compile(r"^(\S.*?)\s+/d$", re.S)
_ANNOT_RE = re.compile(r"\s*[\[({]-?\d+[\])}]")


# ── Project-code typo guard (2026-10-17) ───────────────────────────────────
def _known_project_codes() -> set:
    # Sub-projects (@xk20/22/26, 2026-11-05) are real codes, not typos: the
    # near-miss fixer used to "correct" @xk20 to @xk87/@xk88.
    return set(globals().get("PROJECT_MAP") or {}) | set(globals().get("SUBPROJECTS") or {})


def _fix_project_codes(part: str, known: set | None = None) -> tuple[str, list, list]:
    """Rewrite near-miss `@code` tokens to the project code they meant.
    Returns (text, [(typed, fixed), ...], [unfixable, ...]). A typed code is
    fixed when difflib finds a close match (≥0.6) or it is a substring of
    exactly one known code. Otherwise (JM 2026-11-12: "make your best guess
    rather than rejecting the input") the code is GUESSED from the rest of
    the text via _guess_project_code (shortcodes, task queue, history); when
    even that has nothing, the token is dropped — recorded as (typed, "") —
    so tg-fast/did-fast infer the project from the description downstream.
    A closest-string fallback was rejected on review: on 2-4 char codes it
    is noise, and ties over a set are nondeterministic. The third list is
    only ever non-empty when the fixer is bypassed; callers keep it as a
    guard. Known codes pass through untouched; with no code table at all
    nothing is touched (never block a command on a missing config)."""
    known = _known_project_codes() if known is None else known
    if not known:
        return part, [], []
    fixes: list = []
    bad: list = []
    dropped = False
    folded = {k.casefold(): k for k in sorted(known, reverse=True)}   # two codes one fold: the lowercase one wins

    def _sub(m):
        nonlocal dropped
        code = m.group(1)
        if code in known:
            return m.group(0)
        # Case never matters (JM 2026-12-14): @HCB, @Xk87 and @I9 are the
        # codes they spell, rewritten to the stored case without a fix note.
        cf = code.casefold()
        if cf in folded:
            return "@" + folded[cf]
        cands = [folded[c] for c in difflib.get_close_matches(cf, sorted(folded), n=1, cutoff=0.6)]
        if not cands:
            subs = [k for k in known if cf in k.casefold()]
            cands = subs if len(subs) == 1 else []
        if not cands:
            # Guess from the description alone: every @token stripped so the
            # explicit-code tier of the guesser can't trip on this one.
            rest = re.sub(r"(?<!\S)@\S+", " ", part)
            guess = _guess_project_code(rest)
            cands = [guess] if guess and guess in known else []
        if cands:
            fixes.append((code, cands[0]))
            return "@" + cands[0]
        fixes.append((code, ""))
        dropped = True
        return ""

    out = re.sub(r"(?<!\S)@(\S+)", _sub, part)
    if dropped:
        out = re.sub(r"[ \t]{2,}", " ", out).strip()
    return out, fixes, bad


def _fix_note(code_fixes: list) -> str:
    """"  (@9→@i9, @zzzz→(dropped))" for a flash; "" when nothing changed."""
    if not code_fixes:
        return ""
    return "  (" + ", ".join(f"@{b}→" + (f"@{g}" if g else "(dropped)")
                             for b, g in code_fixes) + ")"


# ── Bonus-points note (2026-10-17) ─────────────────────────────────────────
def _bonus_has_note(part: str) -> bool:
    """True when a ±N 分-log command already says what it is for — anything
    left after the signed token, @code/#tag tokens and a trailing M/D."""
    rest = re.sub(r"(?<!\S)[+-]\d+(?=\s|$)", " ", part)
    rest = re.sub(r"(?<!\S)[@#]\S+", " ", rest)
    rest = re.sub(r"(?<!\S)\d{1,2}/\d{1,2}(?=\s|$)", " ", rest)
    return bool(rest.split())


def _ride_bonus_note(part: str) -> str:
    """"+15 @i9" alone (11 of 15 point grants in the 10-11..10-17 log) left
    the 分 ledger with no idea what the points were for. A leading ±N is
    did-fast's 分-log form — the note goes to the ledger only, no Todoist
    match — so riding on the running or last completed entry's description
    is free (2026-10-17). Only with an explicit @code: did-fast infers the
    domain from the note otherwise, and the note would steer it."""
    if (re.match(r"^[+-]\d+(?=\s|$)", part.strip()) and not _bonus_has_note(part)
            and re.search(r"(?<!\S)@\S+", part)):
        note = _last_entry_desc()
        if note:
            return f"{part} {note}"
    return part


def _last_entry_desc() -> str:
    """The running timer's description, else today's most recently finished
    non-睡觉 entry's — annotations and @codes stripped. "" when nothing."""
    cur = STATE.current
    desc = (cur.get("description") or "") if cur else ""
    if not desc.strip():
        done = [e for e in STATE.entries if not e.get("running") and e.get("end_dt")
                and (e.get("desc") or "").strip() not in ("", "睡觉")]
        if done:
            desc = max(done, key=lambda e: e["end_dt"])["desc"]
    desc = _ANNOT_RE.sub("", desc)
    return " ".join(w for w in desc.split() if not w.startswith("@"))


# ── Long i9 timer: ^S asks for its 分 (2026-10-17) ─────────────────────────
STOP_DONE_MIN = 20
STOP_DONE_CODES = ("i9",)


def _stop_wants_points(cur: dict, now: dt.datetime) -> bool:
    """A running timer on a STOP_DONE_CODES project, ≥ STOP_DONE_MIN old,
    whose description has no 分 recorded today yet: ^S should go through
    /done (resolve or ask) instead of a silent stop."""
    try:
        start = dt.datetime.fromisoformat(cur.get("start", "")).astimezone(_tz())
    except Exception:
        return False
    code = toggl_project_code(cur.get("project_id"), cur.get("description"))
    if code not in STOP_DONE_CODES:
        return False
    if now - start < dt.timedelta(minutes=STOP_DONE_MIN):
        return False
    recorded, _ = _points_recorded_today(cur.get("description") or "")
    return not recorded


def _stop_route(cur: dict | None, now: dt.datetime, pending: dict | None) -> str:
    """What ^S does: "done" (resolve or ask for the 分 first) or "stop".

    A second ^S while the 分 question for the RUNNING timer is up means
    "just stop it" (JM 2026-12-04: "janus won't let me stop a timer without
    putting in points" -- each ^S re-asked, and ⏎ = 0 still logged a credit).
    A finished row's question (it carries a row_key) is not the timer's."""
    if pending is not None and not pending.get("row_key"):
        return "stop"
    if cur and _stop_wants_points(cur, now):
        return "done"
    return "stop"


# ── Untracked-since (2026-10-17) ───────────────────────────────────────────
UNTRACKED_WARN_MIN = 30


def _untracked_since(now: dt.datetime | None = None):
    """When no timer runs on TODAY's view and the latest completed entry
    ended ≥ UNTRACKED_WARN_MIN ago, that end time; else None. An empty day
    (nothing to be "since") and a future end (the auto-睡觉's 06:00 before
    06:00) both read as None."""
    if STATE.day_offset != 0 or STATE.current or not STATE.entries_known:
        return None
    now = now or dt.datetime.now(_tz())
    ends = [e["end_dt"] for e in STATE.entries if not e.get("running") and e.get("end_dt")]
    if not ends:
        return None
    last = max(ends)
    if last > now or now - last < dt.timedelta(minutes=UNTRACKED_WARN_MIN):
        return None
    return last


# ── Auto 睡觉 (2026-10-17) ─────────────────────────────────────────────────
# "default 0000-0600 sleep time, edited to when the first other time log
# entry exists" (user request 2026-10-17; the log showed 0000-HHMM 睡觉 typed
# by hand seven mornings out of seven). One host owns it — the always-on
# one — so two janus instances never both create it; JANUS_AUTO_SLEEP=1/0
# overrides the host gate. State: ~/.local/state/jm/janus-auto-sleep.json
# {"date", "id", "adjusted"}; adjusted=True means this day is settled.
#
# Stale overnight timer (2026-10-19): the empty morning the create path waits
# for almost never happens — the real failure is a forgotten evening timer
# (-1g at 20:51 ran until the 05:54 economist on 10/19). Rule, as specified:
# a yesterday entry still running after midnight that STARTED before 22:00 is
# cut at 22:00 and 睡觉 22:00-23:59 + 00:00-05:30 take its place; the 00:00
# piece then rides the normal first-entry retime. A running 睡觉 is the
# user's own sleep timer and is left alone; a timer started at/after 22:00
# is an evening that legitimately crossed midnight. Gated to 01:00+ so the
# first tick after midnight cannot cut a movie still being watched. Each of
# the three Toggl calls is check-pointed in the state file ("phase":
# "stale") so a crash mid-way resumes instead of half-applying. Known gap:
# if the timer is already stopped-and-split by the morning (Ix janus was
# down overnight), today holds 0000-HHMM <desc> and nothing fires.
AUTO_SLEEP_STATE = Path(os.environ.get("XDG_STATE_HOME")
                        or (Path.home() / ".local" / "state")) / "jm" / "janus-auto-sleep.json"
AUTO_SLEEP_END_H = 6
AUTO_SLEEP_HOSTS = ("ix",)
AUTO_SLEEP_CREATE_BEFORE_H = 12   # an empty day past noon is not a sleep question
AUTO_SLEEP_EXTEND_CAP_H = 10      # never stretch 睡觉 past 10:00 on its own
AUTO_SLEEP_STALE_CUT_H = 22       # a timer running past midnight from before 22:00 ends here
AUTO_SLEEP_STALE_END = (5, 30)    # ...and the morning 睡觉 runs 00:00-05:30 until retimed
AUTO_SLEEP_STALE_AFTER_H = 1      # don't judge a running timer before 01:00
AUTO_SLEEP_STALE_MIN_PIECE_MIN = 5  # no 23:5x-23:59 sliver


def _auto_sleep_enabled() -> bool:
    env = os.environ.get("JANUS_AUTO_SLEEP")
    if env in ("0", "1"):
        return env == "1"
    return os.uname().nodename.split(".")[0].lower() in AUTO_SLEEP_HOSTS


def _auto_sleep_load() -> dict:
    try:
        return json.loads(AUTO_SLEEP_STATE.read_text())
    except Exception:
        return {}


def _auto_sleep_save(d: dict) -> None:
    try:
        AUTO_SLEEP_STATE.parent.mkdir(parents=True, exist_ok=True)
        AUTO_SLEEP_STATE.write_text(json.dumps(d))
    except OSError:
        pass


def _auto_sleep_plan(entries: list, yday_entries: list, now: dt.datetime, st: dict):
    """Pure decision for today. Returns (kind, params) or None:
      create  — the day is empty before noon and nothing is running over
                from yesterday: 睡觉 00:00-06:00.
      adjust  — the auto entry still starts at 00:00 and the first other
                entry starts elsewhere (earlier or later, up to the cap):
                move 睡觉's end to that start.
      delete  — something else starts at 00:00, or a hand-typed 睡觉 from
                00:00 exists: the auto entry is redundant.
      settle  — stop watching this day (entry gone/retimed, first entry
                past the cap, already aligned)."""
    today = now.date().isoformat()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if st.get("date") != today:
        st = {}
    if st.get("phase") == "stale":
        return "stale", st  # resume a check-pointed stale-timer fix
    if not st:
        stale = _auto_sleep_stale(entries, yday_entries, now)
        if stale:
            return "stale", stale
        if entries or any(e.get("running") for e in yday_entries):
            return None
        if now.hour >= AUTO_SLEEP_CREATE_BEFORE_H:
            return None
        return "create", {"start": midnight, "end": midnight.replace(hour=AUTO_SLEEP_END_H)}
    if st.get("adjusted") or not st.get("id"):
        return None
    sleep = next((e for e in entries if e.get("id") == st["id"]), None)
    if sleep is None:
        return "settle", {"reason": "auto 睡觉 entry is gone"}
    if sleep["start_dt"] != midnight:
        return "settle", {"reason": "auto 睡觉 was retimed by hand"}
    others = [e for e in entries if e.get("id") != st["id"]]
    manual_sleep = [e for e in others if (e.get("desc") or "").strip() == "睡觉"
                    and e["start_dt"] <= midnight + dt.timedelta(minutes=5)]
    if manual_sleep:
        return "delete", {"id": st["id"], "reason": "睡觉 typed by hand"}
    others = [e for e in others if (e.get("desc") or "").strip() != "睡觉"]
    if not others:
        return None
    first = min(e["start_dt"] for e in others)
    if first <= midnight + dt.timedelta(minutes=5):
        return "delete", {"id": st["id"], "reason": f"day starts with {first:%H:%M}"}
    if first > midnight + dt.timedelta(hours=AUTO_SLEEP_EXTEND_CAP_H):
        return "settle", {"reason": f"first entry {first:%H:%M} is past the {AUTO_SLEEP_EXTEND_CAP_H}:00 cap"}
    if abs((first - sleep["end_dt"]).total_seconds()) < 60:
        return "settle", {"reason": "already aligned"}
    return "adjust", {"id": st["id"], "start": sleep["start_dt"], "end": first}


def _auto_sleep_stale(entries: list, yday_entries: list, now: dt.datetime):
    """A yesterday entry still running past midnight that started before
    22:00 (and is not 睡觉 itself) → the stale-timer plan, else None.

    cut   — where the timer ends: 22:00, or later if another yesterday entry
            already covers past 22:00 (never overlap a hand-logged evening)
    y_*   — 睡觉 cut→23:59 on yesterday; y_start is None when the piece
            would be a sliver (cut ≥ 23:55)
    t_*   — 睡觉 00:00→05:30 on today, retimed later by the normal path
    Needs: today empty (a hand entry at 00:30 means awake), 01:00 ≤ now < noon."""
    if entries or not (AUTO_SLEEP_STALE_AFTER_H <= now.hour < AUTO_SLEEP_CREATE_BEFORE_H):
        return None
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    y_cut = midnight - dt.timedelta(hours=24 - AUTO_SLEEP_STALE_CUT_H)
    y_end = midnight - dt.timedelta(minutes=1)
    running = sorted((e for e in yday_entries
                      if e.get("running") and e.get("id")
                      and (e.get("desc") or "").strip() != "睡觉"
                      and e["start_dt"] < y_cut),
                     key=lambda e: e["start_dt"])
    if not running:
        return None
    r = running[0]
    later_ends = [e["end_dt"] for e in yday_entries
                  if not e.get("running") and e.get("end_dt") and e["end_dt"] > y_cut]
    cut = min(max([y_cut] + later_ends), y_end)
    piece_ok = (y_end - cut) >= dt.timedelta(minutes=AUTO_SLEEP_STALE_MIN_PIECE_MIN)
    h, m = AUTO_SLEEP_STALE_END
    return {"id": r["id"], "desc": (r.get("desc") or "").strip(), "start": r["start_dt"],
            "cut": cut, "y_start": cut if piece_ok else None, "y_end": y_end,
            "t_start": midnight, "t_end": midnight.replace(hour=h, minute=m)}


_STALE_DT_KEYS = ("start", "cut", "y_start", "y_end", "t_start", "t_end")


def _stale_ser(plan: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, dt.datetime) else v) for k, v in plan.items()}


def _stale_deser(plan: dict) -> dict:
    out = dict(plan)
    for k in _STALE_DT_KEYS:
        if isinstance(out.get(k), str):
            out[k] = dt.datetime.fromisoformat(out[k])
    return out


def _auto_sleep_apply_stale(p: dict, today: str) -> dict:
    """Run (or resume) the three Toggl writes of a stale-timer plan, saving
    the state file after each so a crash between calls resumes rather than
    repeats. Returns the final {"date","id","adjusted"} state."""
    if p.get("phase") == "stale":
        st = p
    else:
        st = {"date": today, "phase": "stale", "plan": _stale_ser(p), "done": {}}
    plan, done = _stale_deser(st["plan"]), st.setdefault("done", {})
    _auto_sleep_save(st)
    pid = (globals().get("PROJECT_MAP") or {}).get("睡觉")
    if not done.get("cut"):
        toggl_api.update_entry(plan["id"], stop=plan["cut"].isoformat(),
                               duration=int((plan["cut"] - plan["start"]).total_seconds()))
        # The 22:00 end is a guess: ⌥↵ must not credit it as a real session
        # (12/12: an 8-minute 冥想 logged as 217). Recorded with the cut so a
        # resume after a crash cannot cut without it.
        stale_cuts.record(plan["id"], plan["cut"], plan.get("desc") or "")
        done["cut"] = True
        _auto_sleep_save(st)
    if plan.get("y_start") and "y" not in done:
        res = toggl_api.create_entry("睡觉", plan["y_start"].isoformat(), plan["y_end"].isoformat(),
                                     int((plan["y_end"] - plan["y_start"]).total_seconds()), pid, None)
        done["y"] = res.get("id") if isinstance(res, dict) else None
        _auto_sleep_save(st)
    if "t" not in done:
        res = toggl_api.create_entry("睡觉", plan["t_start"].isoformat(), plan["t_end"].isoformat(),
                                     int((plan["t_end"] - plan["t_start"]).total_seconds()), pid, None)
        done["t"] = res.get("id") if isinstance(res, dict) else None
        _auto_sleep_save(st)
    final = {"date": today, "id": done.get("t"), "adjusted": done.get("t") is None}
    _auto_sleep_save(final)
    ids = [x for x in (plan["id"], done.get("y"), done.get("t")) if isinstance(x, int)]
    pieces = ([f"{plan['y_start']:%H%M}-2359"] if plan.get("y_start") else []) + \
             [f"0000-{plan['t_end']:%H%M}"]
    JE.emit("action", "auto_sleep", ids,
            f"stale {plan.get('desc', '')} cut {plan['cut']:%H%M}; 睡觉 {' + '.join(pieces)}")
    return final


def _auto_sleep_tick(entries: list, yday_entries: list) -> None:
    """Runs at the end of every successful fetch_today on today's view."""
    if not _auto_sleep_enabled() or STATE.day_offset != 0:
        return
    now = dt.datetime.now(_tz())
    plan = _auto_sleep_plan(entries, yday_entries, now, _auto_sleep_load())
    if not plan:
        return
    kind, p = plan
    today = now.date().isoformat()
    if kind == "stale":
        _auto_sleep_apply_stale(p, today)
        desc = (p.get("plan") or p).get("desc", "")
        flash(f"{desc} ran all night → cut at {AUTO_SLEEP_STALE_CUT_H}:00, 睡觉 added "
              f"to {AUTO_SLEEP_STALE_END[0]:02d}:{AUTO_SLEEP_STALE_END[1]:02d} — the day's first entry retimes it", 8.0)
        STATE.current = None           # the stale timer is stopped; don't show it running
        STATE.last_toggl_fetch = 0.0
        return
    if kind == "create":
        pid = (globals().get("PROJECT_MAP") or {}).get("睡觉")
        res = toggl_api.create_entry("睡觉", p["start"].isoformat(), p["end"].isoformat(),
                                     int((p["end"] - p["start"]).total_seconds()), pid, None)
        eid = res.get("id") if isinstance(res, dict) else None
        _auto_sleep_save({"date": today, "id": eid, "adjusted": eid is None})
        JE.emit("action", "auto_sleep", [eid] if eid else (), f"create 0000-{p['end']:%H%M}")
        flash(f"睡觉 00:00-{p['end']:%H:%M} added — the day's first entry retimes it", 6.0)
        STATE.last_toggl_fetch = 0.0  # next fetch (even a coalesced one) must see it
    elif kind == "adjust":
        toggl_api.update_entry(p["id"], stop=p["end"].isoformat(),
                               duration=int((p["end"] - p["start"]).total_seconds()))
        _auto_sleep_save({"date": today, "id": p["id"], "adjusted": True})
        JE.emit("action", "auto_sleep", [p["id"]], f"adjust →{p['end']:%H%M}")
        flash(f"睡觉 → {p['end']:%H:%M} (first entry of the day)", 6.0)
        STATE.last_toggl_fetch = 0.0
    elif kind == "delete":
        toggl_api.delete_entry(p["id"])
        _auto_sleep_save({"date": today, "id": p["id"], "adjusted": True})
        JE.emit("action", "auto_sleep", [p["id"]], f"delete ({p.get('reason', '')})")
        flash(f"auto 睡觉 removed: {p.get('reason', '')}", 6.0)
        STATE.last_toggl_fetch = 0.0
    else:  # settle
        _auto_sleep_save({"date": today, "id": p.get("id") or _auto_sleep_load().get("id"),
                          "adjusted": True})
        JE.emit("action", "auto_sleep", (), f"settle ({p.get('reason', '')})")


# /s (JM 2026-12-04: "make it so that janus can accept /s commands"): the
# prayer counter, same as the /s skill. "/s" = +1, "/s N" = set today's ص
# cell to N. "/ص" is accepted too (the retired skill name, same script).
_S_CMD_RE = re.compile(r"^/(?:s|ص)(?:\s+(\S+))?$")


def parse_s_command(text: str) -> str | None:
    """"" for /s (+1), the count text for /s N, None when not a /s command.
    The count is passed through as typed: salat-fast.py normalizes ٣/三."""
    m = _S_CMD_RE.match(text.strip())
    if not m:
        return None
    return m.group(1) or ""


def run_salat_fast(count: str) -> str:
    """salat-fast.py's one line ("ص: N"), or an err: line."""
    try:
        proc = subprocess.run(["python3", SALAT_FAST, *([count] if count else [])],
                              capture_output=True, text=True, timeout=30,
                              stdin=subprocess.DEVNULL)
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        return out[-1] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return "err: salat-fast timed out"
    except Exception as e:  # noqa: BLE001
        return f"err: {e}"


# /out /caf /hiit (JM 2026-12-11: "a value other than s"): the other one-cell
# Neon values, same shape as /s. Each is already a skill backed by a script in
# tools/ate/ ("<number> [when]" -> hcbi out/caf/ff, SET not added). Answered
# here instead of opening a Claude session for one cell. Bare /out and /caf
# still fall through to the skill (it asks); bare /hiit means 1 workout.
VALUE_CMDS = ("out", "caf", "hiit")
_VALUE_CMD_RE = re.compile(r"^/(out|caf|hiit)(?:\s+(.+))?$")
_VALUE_NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")


def parse_value_command(text: str) -> tuple[str, str] | None:
    """(name, arg) for /out|/caf|/hiit with a value, None otherwise. hiit
    defaults to 1 when no number is given ("/hiit", "/hiit yesterday")."""
    m = _VALUE_CMD_RE.match(text.strip())
    if not m:
        return None
    name, arg = m.group(1), (m.group(2) or "").strip()
    if not _VALUE_NUM_RE.search(arg):
        if name != "hiit":
            return None if not arg else (name, arg)  # script reports the bad number
        arg = f"1 {arg}".strip()
    return name, arg


def value_arg_for_day(arg: str, viewed) -> str | None:
    """The arg to pass on a past-day view: the viewed day's ISO date appended
    when the arg is just the number; None (refuse) when it names its own date,
    since the script would read "yesterday" from the real today."""
    if viewed is None:
        return arg
    if _VALUE_NUM_RE.fullmatch(arg.strip()):
        return f"{arg.strip()} {viewed.isoformat()}"
    return None


def run_value_cmd(name: str, arg: str) -> str:
    """tools/ate/<name>.py's one line ("out → 10 (…)"), or an err: line."""
    try:
        proc = subprocess.run(["python3", str(ATE_DIR / f"{name}.py"), arg],
                              capture_output=True, text=True, timeout=30,
                              stdin=subprocess.DEVNULL)
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        return out[-1] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return f"err: /{name} timed out"
    except Exception as e:  # noqa: BLE001
        return f"err: {e}"


def parse_d_command(text: str) -> tuple[str, str] | None:
    """`/d <task>` (2026-10-06): add <task> to the todo list AND start working
    on it now. Returns (todoist_content, timer_command): the content keeps
    (N)/[N] and @code (agent_claims.new_task turns @code into the label); the
    timer drops the bracketed annotations so tg-fast doesn't name a timer
    "... [20]". None when the text isn't a /d command."""
    t = text.strip()
    m = _D_CMD_RE.match(t)
    if m:
        content = m.group(1).strip()
    else:
        m = _D_TRAIL_RE.match(t)
        if not m:
            return None
        content = m.group(1).strip()
    timer = " ".join(_ANNOT_RE.sub("", content).split())
    if not timer or not [w for w in timer.split() if not w.startswith("@")]:
        return None
    return content, timer


DTD_RUNNING_HINT = Path(os.environ.get("XDG_STATE_HOME")
                        or (Path.home() / ".local" / "state")) / "jm" / "dtd-running-hint"


def write_dtd_running_hint(task: dict) -> None:
    """Tell every dtd this task's timer is running, so it floats to the top
    of dtd (2026-10-06: "make sure it goes to the top, otherwise I won't see
    it"). dtd's own timer file is per-instance and only written by its own
    start path; this shared hint uses the same name<TAB>epoch<TAB>id format."""
    name = _ANNOT_RE.sub("", task.get("content", "")).strip().lower()
    try:
        DTD_RUNNING_HINT.parent.mkdir(parents=True, exist_ok=True)
        tmp = DTD_RUNNING_HINT.with_suffix(".tmp")
        tmp.write_text(f"{name}\t{int(time.time())}\t{task.get('id', '')}")
        tmp.replace(DTD_RUNNING_HINT)
    except OSError:
        pass


def clear_dtd_running_hint() -> None:
    """The timer moved on (switch/stop): the /d task no longer runs."""
    try:
        DTD_RUNNING_HINT.unlink()
    except OSError:
        pass


def dtd_task_for_desc(desc: str) -> dict | None:
    """The dtd/Todoist task whose content matches this timer description.

    Thin wrapper on lib/running_timer.task_for_desc: dtd's list resolves the
    running timer with that SAME function, so the two ends cannot drift apart
    on what a timer name means (2026-10-19)."""
    try:
        import running_timer as _rt
        return _rt.task_for_desc(desc, queue_path=TASK_QUEUE)
    except Exception:  # noqa: BLE001 -- no resolver is just "no match"
        return None


def mark_dtd_started(desc: str) -> str | None:
    """A timer just started on `desc`. When it names a dtd task, tell dtd it is
    running (the shared hint) AND log it as started today, so the card leads
    with the spinner now and keeps its top slot once the timer moves on (bug 2026-10-19:
    "abacus emoji is not on tasks that I start"). Only dtd's own Enter/ctrl-s
    and janus's /d wrote that log before, so an ordinary janus switch -- how
    most work actually starts -- left the card bare. Unknown description: drop
    the stale hint, exactly as before."""
    task = dtd_task_for_desc(desc)
    if not task:
        clear_dtd_running_hint()
        return None
    write_dtd_running_hint(task)
    record_dtd_started(str(task.get("id", "")))
    return str(task.get("id") or "") or None   # -> the task id, for the timer link


def record_dtd_started(task_id: str) -> None:
    """Log a started-today entry where dtd reads it (dtd-started: date, id,
    epoch). dtd draws the 🧮 abacus from that file; its start.sh writes it on
    Enter/ctrl-s. Janus starts must write it too, or the task loses its abacus
    as soon as the timer moves on (bug 2026-10-19)."""
    if not task_id:
        return
    try:
        state = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state")) / "jm"
        state.mkdir(parents=True, exist_ok=True)
        with open(state / "dtd-started", "a") as f:
            f.write(f"{dt.date.today().isoformat()}\t{task_id}\t{int(time.time())}\n")
    except OSError:
        pass


def create_todo_task(content: str) -> str:
    """Create a due-today Todoist task through agent_claims.new_task (the
    same path as Claude's `/d new`). Returns a short status for the flash."""
    try:
        import importlib.util as _ilu
        _p = Path("~/i446-monorepo/tools/did/agent_claims.py").expanduser()
        _spec = _ilu.spec_from_file_location("janus_agent_claims", _p)
        _mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        task = _mod.new_task(content)
        write_dtd_running_hint(task)
        record_dtd_started(task.get("id", ""))
        return f"+todo {task.get('content', content)}"
    except Exception as e:  # noqa: BLE001 — the timer still starts
        return f"todo err: {e}"


def run_tg_fast(text: str, kid_dialog: bool = False) -> str:
    """A single tg-fast.py call can make several Toggl API requests in
    sequence (e.g. a range create: trim_range's get_entries + the create
    itself; a backdate: current + stop + trim + start). Every request goes
    through toggl_server/throttle.py's shared cross-process leaky bucket,
    which caps EACH request's wait at its own MAX_WAIT (8s default) — so two
    or more requests back to back can legitimately take 15s+ under load or a
    post-429 cooldown, with no bug in tg-fast.py itself. 15s was too tight
    and killed the subprocess mid-transaction (2026-08-07: a comma-delimited
    range create timed out and errored, same failure mode did-fast.py's own
    longer timeout already exists to avoid — see run_did_fast).

    `kid_dialog`: the caller asks "which kid?" for an untagged 中文, so
    tg-fast marks its line (janus_done.ZHONGWEN_MARK) and holds the new-notes
    warning for the answer instead of writing it at once."""
    try:
        proc = subprocess.run(
            ["python3", TG_FAST, text],
            capture_output=True, text=True, timeout=30,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "JM_KID_DIALOG": "1"} if kid_dialog else None,
        )
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        return out[-1] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return "err: tg-fast timed out"
    except Exception as e:
        return f"err: {e}"


_COMPLETED_TODAY = Path(os.environ.get("XDG_STATE_HOME")
                        or (Path.home() / ".local" / "state")) / "jm" / "completed-today.json"
_ANNOT_RE = re.compile(r"[\[\(\{][^\]\)\}]*[\]\)\}]")


def _norm_done_name(s: str) -> str:
    """Match completed-today names against a Toggl desc: annotations
    ((N)/[N]/{N}) stripped, whitespace collapsed, lowercased — a Toggl desc
    rarely equals the Todoist content byte-for-byte."""
    return " ".join(_ANNOT_RE.sub(" ", s).split()).lower()


def _row_0n_minutes(name: str, minutes: int, entry_ids=None) -> int:
    """A row's share of the day's 0n cell. The cell covers every same-name
    session, so a row keeps its own minutes unless the cell is short of the
    day's total; then earlier sessions take theirs first. No ids: the cell caps
    the row, as before (bug 2026-11-04: an 80m hiit with 24 logged showed [160]).
    A 22m hiit with 17 logged from the morning showed that morning's [34]."""
    logged = _logged_0n_minutes(name)
    if logged is None:
        return minutes
    if not entry_ids:
        return min(minutes, logged)
    key = _norm_done_name(name)
    rows = sorted((e for e in STATE.entries if _norm_done_name(e.get("desc") or "") == key),
                  key=lambda e: e["start_dt"])
    mins = [int((e["end_dt"] - e["start_dt"]).total_seconds() // 60) for e in rows]
    if logged >= sum(mins) - 2:      # Toggl's seconds round differently than the cell
        return minutes
    left = logged
    for e, m in zip(rows, mins):
        if e.get("id") in entry_ids:
            return max(0, min(minutes, left))
        left -= m
    return min(minutes, logged)


def _logged_0n_minutes(name: str) -> float | None:
    """Today's 0n cell value for habit `name` from the habit strip's read of
    the row (STATE.habits_today); None when the strip hasn't loaded it."""
    key = _norm_done_name(name)
    for hdr, v in STATE.habits_today or []:
        if v is not None and _norm_done_name(hdr) == key:
            return v
    return None


def _points_recorded_today(desc: str, minutes: int | None = None,
                           entry_ids=None) -> tuple[bool, int]:
    """(recorded, 分) for a desc completed TODAY, from completed-today.json —
    did-fast's own idempotency record. Only meaningful for today's view:
    past days keep no completion record, so callers must treat (False, 0)
    there as "unknown", not "not recorded". `minutes` (the entry's own
    duration) prices a multiplied 0₦ habit (hiit: 2×min via hcbi!Y)."""
    try:
        data = json.loads(_COMPLETED_TODAY.read_text())
    except Exception:
        return False, 0
    if data.get("date") != dt.datetime.now(_tz()).date().isoformat():
        return False, 0
    target = _norm_done_name(desc)
    if not target:
        return False, 0
    points_map = data.get("points", {})
    for n in data.get("names", []):
        if _norm_done_name(n) == target:
            if n not in points_map:
                # did-fast only merges a name into "points" when it actually
                # computed a nonzero fen_points for it (mark-completed.py's
                # `if k and pts:` guard) — most 0₦ habits deliberately get
                # fen_points=0 (Excel's own formula rolls 0n data into 0分;
                # writing a point value here would double-count it), so
                # they're recorded in "names" but never make it into
                # "points" at all. Falling back to .get(n, 0) read that
                # absence as "confirmed worth 0 分" and _entry_dur_display
                # showed a false "[0]" on every plain habit completion (bug
                # 2026-08-11: "everything I've done in 辰 shows [0]").
                # Missing-from-points means "unknown", not "zero". A plain
                # 0₦ habit's real credit is its 0n row-2 weight (2026-10-26:
                # 0g closed in dtd should show its 分, not minutes); anything
                # else stays unrecorded so the caller falls back to duration.
                # A multiplied habit is worth its rate × the entry's minutes,
                # not the flat row-2 weight (bug 2026-10-28: an 18m hiit
                # showed [7] instead of [36]).
                try:
                    from neon.rates import zero_n_done_points, zero_n_points
                    if minutes is not None:
                        # Priced at what the 0n cell holds when that is less
                        # than the entry (bug 2026-11-04: an 80m hiit entry
                        # with 24 logged showed [160]; Neon credited 48).
                        rp = zero_n_points(n, _row_0n_minutes(n, minutes, entry_ids))
                        if rp is not None:
                            return True, rp
                    hp = zero_n_done_points(n)
                except Exception:
                    hp = None
                return (True, hp) if hp else (False, 0)
            pts = points_map.get(n, 0)
            return True, int(pts) if isinstance(pts, (int, float)) else 0
    return False, 0


# Per-COMMAND (desc + exact time range) idempotency for ⌥↵-granting a block
# row's points — deliberately separate from completed-today.json, which only
# tracks by desc and therefore blocks EVERY later occurrence of a repeatable
# shortcode once the first one's been recorded (user report 2026-08-10: hiit
# done a second time that evening, and xk22 done for a different kid-time
# session, both refused as "already recorded today" even though neither was
# actually the same entry). The real risk being guarded against is a literal
# double-press on the SAME row double-granting its points — that's fully
# captured by the did-fast command string itself (desc+HHMM-HHMM[+@code]),
# so keying on the command instead of the bare desc fixes the false positive
# without losing the original protection.
_DONE_CMDS_TODAY = Path.home() / ".local/state/jm/janus-done-cmds.json"


def _cmd_done_today(cmd: str) -> bool:
    try:
        data = json.loads(_DONE_CMDS_TODAY.read_text())
    except Exception:
        return False
    if data.get("date") != dt.datetime.now(_tz()).date().isoformat():
        return False
    return cmd in data.get("cmds", [])


def _mark_cmd_done_today(cmd: str) -> None:
    today = dt.datetime.now(_tz()).date().isoformat()
    try:
        data = json.loads(_DONE_CMDS_TODAY.read_text())
        if data.get("date") != today:
            data = {"date": today, "cmds": []}
    except Exception:
        data = {"date": today, "cmds": []}
    if cmd not in data["cmds"]:
        data["cmds"].append(cmd)
    try:
        _DONE_CMDS_TODAY.parent.mkdir(parents=True, exist_ok=True)
        _DONE_CMDS_TODAY.write_text(json.dumps(data, ensure_ascii=False))
    except OSError:
        pass


_POINTS_ADJ = Path.home() / ".local/state/jm/janus-points-adj.json"


def _points_adj_today() -> dict:
    """{entry id: Σ ^G adjustments} for today (JM 2026-10-28)."""
    try:
        data = json.loads(_POINTS_ADJ.read_text())
    except Exception:
        return {}
    if data.get("date") != dt.datetime.now(_tz()).date().isoformat():
        return {}
    return data.get("adj") or {}


def _points_adj_add(entry_ids, delta: int) -> None:
    today = dt.datetime.now(_tz()).date().isoformat()
    try:
        data = json.loads(_POINTS_ADJ.read_text())
        if data.get("date") != today:
            data = {"date": today, "adj": {}}
    except Exception:
        data = {"date": today, "adj": {}}
    if entry_ids:
        key = str(entry_ids[0])
        data["adj"][key] = int(data["adj"].get(key, 0)) + int(delta)
    try:
        _POINTS_ADJ.parent.mkdir(parents=True, exist_ok=True)
        _POINTS_ADJ.write_text(json.dumps(data))
    except OSError:
        pass


# Per-entry 分 for any day (JM 2026-11-02: a past-day log's points show on
# its row): {Toggl id: 分}, written when ⌥↵ / the points prompt / ^G logs a
# finished row (janus_done.entry_points_by_id maps did-fast's recreated ids).
# Read before the name-keyed completed-today.json, which only covers today.
_ENTRY_PTS_DIR = Path.home() / ".local/state/jm"


def _entry_pts_path(day: dt.date) -> Path:
    return _ENTRY_PTS_DIR / f"janus-entry-points-{day.isoformat()}.json"


def _entry_pts(day: dt.date) -> dict:
    try:
        return json.loads(_entry_pts_path(day).read_text())
    except Exception:
        return {}


def _entry_pts_add(day: dt.date, pts_by_id: dict, add: bool = False) -> None:
    """Record {id: 分} for `day`; `add` sums into what is there (a ^G delta)
    instead of replacing it."""
    if not pts_by_id:
        return
    data = _entry_pts(day)
    shown = entry_points.overlay(data, day)   # a ^G delta sums on the row's real total
    for k, v in pts_by_id.items():
        # A delta lands on the shown total, which includes any split parts
        # (lib/entry_points.py); the record is the base, so take them back out.
        data[str(k)] = ((int(shown.get(str(k), 0)) - entry_points.parts_sum(day, [k]))
                        if add else 0) + int(v)
    entry_points.record(day, {str(k): data[str(k)] for k in pts_by_id}, "janus")
    try:
        _ENTRY_PTS_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _entry_pts_path(day).with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(_entry_pts_path(day))
    except OSError:
        pass


def _entry_pts_pin(day: dt.date, entry_ids, total: int) -> None:
    """Record a row's whole `total` on its first id, dropping its other ids'
    records: a retime collapses a merged row onto ids[0], and a rename loses
    the name-keyed lookup, so the row must not depend on either."""
    if not entry_ids:
        return
    data = _entry_pts(day)
    for i in entry_ids[1:]:
        data.pop(str(i), None)
    # `total` is the whole row, split parts included: they stay on their ids
    # (a tombstone leaves parts showing), so the base is the rest.
    total = int(total) - entry_points.parts_sum(day, entry_ids)
    data[str(entry_ids[0])] = int(total)
    entry_points.record(day, {str(entry_ids[0]): int(total),
                              **{str(i): None for i in entry_ids[1:]}}, "janus pin")
    try:
        _ENTRY_PTS_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _entry_pts_path(day).with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(_entry_pts_path(day))
    except OSError:
        pass


def _recorded_entry_pts(day: dt.date, entry_ids) -> int | None:
    """Σ recorded 分 over a row's entry ids on `day`, None when none of them
    has a record. Any client, any host (lib/entry_points.py)."""
    data = entry_points.overlay(_entry_pts(day), day)
    hits = [int(data[str(i)]) for i in (entry_ids or []) if str(i) in data]
    return sum(hits) if hits else None


def _entry_logged(day: dt.date, entry_ids) -> bool:
    """A completion was already logged on one of a row's entries, here or on
    any client. A dtd split's part is not one: the row shows those 分 and can
    still be completed (2026-11-23)."""
    data = {str(k): v for k, v in _entry_pts(day).items()}
    for k, v in entry_points.logged_for_day(day).items():
        if v is None:
            data.pop(k, None)
        else:
            data[k] = v
    return any(str(i) in data for i in (entry_ids or []))


def _holds_done_claim(desc: str, entry_ids) -> bool:
    """False for a row that must not repeat a completion's flat 分: one
    completion shows on one row (janus_done.done_entry_claims). Per-minute
    habits aren't in "points", so every session keeps its own."""
    try:
        data = json.loads(_COMPLETED_TODAY.read_text())
    except Exception:
        return True
    key = _norm_done_name(desc)
    flat = data.get("points") or {}
    if not entry_ids or key not in {_norm_done_name(n) for n, v in flat.items() if v}:
        return True
    rows = [(e["id"], e.get("desc"), e["start_dt"].timestamp(), e["end_dt"].timestamp())
            for e in sorted(STATE.entries, key=lambda e: e["start_dt"])]
    same = [r[0] for r in rows if _norm_done_name(r[1] or "") == key]
    if not same:
        return True
    logged = {str(i) for i in same if _recorded_entry_pts(view_now().date(), [i]) is not None}
    at = {_norm_done_name(n): t for n, t in (data.get("done_at") or {}).items()}.get(key)
    claim = janus_done.done_entry_claims(rows, {key: at}, logged, _norm_done_name).get(key)
    return claim in {str(i) for i in entry_ids}


def _row_points(raw_desc: str | None, dur_min: int, entry_ids=None) -> tuple[bool, int]:
    """(recorded, 分) for a row on the viewed day: its per-entry record, else
    (today only) completed-today.json plus its ^G adjustments."""
    if not raw_desc:
        return False, 0
    rec = _recorded_entry_pts(view_now().date(), entry_ids)
    if rec == 0:
        # A per-minute 0n habit (o314: 1分/min) is credited by the sheet, so
        # did-fast reported 0 for it and janus recorded that 0 until
        # did_points priced it (bug 2026-11-03: a 69m o314 showed [0]).
        try:
            from neon.rates import zero_n_points
            nm = _norm_done_name(raw_desc) or raw_desc
            sheet = zero_n_points(nm, _row_0n_minutes(nm, dur_min, entry_ids))
        except Exception:
            sheet = None
        if sheet:
            return True, sheet
    if rec is not None:
        return True, rec
    if STATE.day_offset != 0:
        return False, 0
    recorded, pts = _points_recorded_today(raw_desc, dur_min, entry_ids)
    if recorded and not _holds_done_claim(raw_desc, entry_ids):
        recorded, pts = False, 0
    adj = sum(int(v) for k, v in _points_adj_today().items()
              if k in {str(i) for i in (entry_ids or [])})
    return (recorded or bool(adj)), pts + adj


def _edit_shown_points(item: dict) -> int | None:
    """The 分 Enter shows on a selected row (JM 2026-11-04), None when it
    shows none: not logged, still running, a placeholder about to be
    replaced, or a negative total _EDIT_POINTS_RE couldn't read back."""
    desc = item.get("raw_desc") or ""
    if item.get("running") or _is_placeholder(desc):
        return None
    recorded, pts = _row_points(desc, item.get("dur_min") or 0, item.get("entry_ids"))
    return pts if recorded and pts >= 0 else None


def _prefill_with_points(text: str, shown: int | None) -> str:
    """Edit prefill plus the row's [N], replacing any [N] parked in the
    description: _split_edit_points reads the first bracket only."""
    if shown is None:
        return text
    return f"{' '.join(_EDIT_POINTS_RE.sub('', text).split())} [{shown}]"


def _enqueue_points_adjust(app, pe: dict, delta: int) -> None:
    """Log `delta` 分 for a row and record its new total, shared by ^G and an
    edited [N]. Needs desc, code, ids, cur, start_dt, end_dt, past_day."""
    cmd = _points_adjust_cmd(pe["desc"], pe["code"], delta, pe["start_dt"],
                             pe["end_dt"], pe["past_day"])

    async def _run_adjust():
        flash(f"$ did {cmd}")
        app.invalidate()
        res = await asyncio.to_thread(run_did_fast, cmd)
        if not res.startswith("err"):
            day = pe["start_dt"].date()
            if pe["ids"] and not pe.get("delta_mode"):
                _entry_pts_pin(day, pe["ids"], pe["cur"] + delta)
            elif pe["ids"] and _recorded_entry_pts(day, pe["ids"]) is not None:
                _entry_pts_add(day, {pe["ids"][0]: delta}, add=True)
        flash(res, 8.0)
        app.invalidate()
        _request_refresh(app, "today", "points")

    _enqueue_work(app, f"did {cmd}", _run_adjust, key=cmd)


def _entry_dur_display(dur_min: int, raw_desc: str | None, entry_ids=None) -> str:
    """Duration text for a past/current (non-event, non-spill) entry row:
    the ordinary Nm/Nh duration, then its own [N] points once today's
    did-fast run has recorded them (JM 2026-11-05: minutes left of the 分,
    as in dtd). Past-day views have no per-entry points record
    (_points_recorded_today is today-only), so they show points only once
    janus itself logged the row (_entry_pts, JM 2026-11-02)."""
    if raw_desc:
        recorded, pts = _row_points(raw_desc, dur_min, entry_ids)
        if recorded:
            return f"{fmt_dur(dur_min)} [{pts}]"
    return fmt_dur(dur_min)


def _running_dur_display(dur_min: int, entry_ids=None) -> str:
    """Duration text for the running timer's body row. Its 分 so far come only
    from the per-entry record (a dtd split credits a task whose timer is still
    going); the name-keyed completed-today fallback belongs to a finished
    session of that name, not this one. Bug 2026-11-23: this row printed bare
    minutes, so a split's 100分 stayed invisible until the timer stopped."""
    rec = _recorded_entry_pts(view_now().date(), entry_ids)
    return f"{fmt_dur(dur_min)} [{rec}]" if rec else fmt_dur(dur_min)


_POINTS_BRACKET_RE = re.compile(r"\[(\d+)\]")


def _resolvable_points(desc: str) -> int | None:
    """The points value did-fast would resolve for `desc` on its own — an
    inline [N] already in `desc` itself, or a [N] on a matching OPEN task in
    the cached task queue (same file/matching did-fast's own Todoist-content
    lookup reads; see fetch_short_names' walk() for the identical shape).
    None when neither exists, meaning did-fast would silently default to 0 —
    the signal _run_current_timer_done uses to ask instead of guessing.
    A split task ("[30] @h335 [10] @i9", lib/fen_split.py) resolves to its
    TOTAL here; did-fast itself splits the credit per domain."""
    t = fen_split.total_points(desc or "")
    if t is not None:
        return t
    try:
        data = json.loads(TASK_QUEUE.read_text())
    except Exception:
        return None
    target = _norm_key(desc)
    if not target:
        return None
    found = None

    def walk(o):
        nonlocal found
        if found is not None:
            return
        if isinstance(o, dict):
            c = o.get("content")
            if c and _norm_key(c) == target:
                found = c
                return
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)
    if not found:
        return None
    return fen_split.total_points(found)


def _completed_in_dtd_today(desc: str) -> bool:
    """`desc` is in today's completed-today.json names — crossed off (in dtd
    or anywhere else) before its time entry was /done'd. Only a completion
    that closed a Todoist task counts (janus_done.crossed_off)."""
    try:
        data = json.loads(_COMPLETED_TODAY.read_text())
    except Exception:
        return False
    if data.get("date") != dt.datetime.now(_tz()).date().isoformat():
        return False
    return janus_done.crossed_off(data, desc, _norm_done_name)


def _is_time_based(desc: str) -> bool:
    """A known variable habit or category whose 分 come from the minutes —
    the shared rule in lib/janus_done.py, with janus's own habit lookup."""
    name = _norm_done_name(re.sub(r"\s@\S+", " ", desc or ""))
    try:
        return janus_done.is_time_based(name, is_habit=lambda n: bool(_habit_tags([n])),
                                        df=_df_tags_mod())
    except Exception:
        return bool(name and _habit_tags([name]))


def _done_points_path(desc: str) -> str:
    """task / time / credited / ask for a time entry's /done — decided by
    lib/janus_done.py so mobile.py (web + iOS) behaves the same."""
    return janus_done.classify(task_points=_resolvable_points(desc),
                               time_based=_is_time_based(desc),
                               crossed_off=_completed_in_dtd_today(desc))


_points_from_answer = janus_done.points_from_answer


def _did_summary(stdout_text: str) -> str:
    """One flash-able line from did-fast's JSON blob. The old last-line-of-
    output flash literally showed "}" for every successful conversion; pull
    out what the user actually cares about: points granted, agent-needed
    reasons, already-done skips."""
    try:
        data = json.loads(stdout_text[stdout_text.index("{"):])
    except Exception:
        lines = stdout_text.strip().splitlines()
        return lines[-1] if lines else "(no output)"
    bits = []
    # A failed sheet write (did-fast exit 2) means the 分 in the per-result
    # 0fen block were computed but never landed; say so instead of ✓ +N分
    # (2026-11-12: a lost 0分 write flashed "✓ Jon/Sarah connect +100分").
    failures = janus_done.write_failures(data)
    for r in data.get("results", []):
        name = r.get("name", "?")
        if r.get("step") == "refused":  # inferred 分 over janus_done.MAX_INFERRED_POINTS
            bits.append(f"✋ {r.get('reason') or name + ': refused'}")
            continue
        # 0分 + bonus + split columns + hcbi-routed (hcbp -> hcbi!Y) points.
        pts = janus_done.did_points(r)
        td = r.get("todoist") or {}
        closed = " · todoist ✓" if td.get("closed") else ""
        # A per-block split segment (did-fast split_results_by_block): say
        # which block its share landed in.
        blk = f" →{r['block']}" if r.get("split") and r.get("block") else ""
        if pts and failures:
            bits.append(f"✗ {name} +{pts}分 NOT credited{blk}{closed}")
        elif pts:
            bits.append(f"✓ {name} +{pts}分{blk}{closed}")
        else:
            bits.append(f"✓ {name}{blk}{closed}")
    for f in failures:
        bits.append(f"✗ {f}")
    for a in data.get("agent_needed", []):
        bits.append(f"⚠ {a.get('name', '?')}: {a.get('reason', 'needs agent')}")
    for fs in data.get("future_skipped", []):
        bits.append(f"⚠ {fs.get('name', '?')}: {fs.get('warning', 'skipped')}")
    return "  ".join(bits) if bits else "(no results)"


def _did_flags() -> tuple[str, ...]:
    """did-fast flags for the CURRENT view: on a past-day view every did-fast
    run carries --past-ok so the write lands on the viewed day with no
    today-side effects (user request 2026-09-28: "if I add points on a
    previous day, those points accrue to the day I'm viewing")."""
    return ("--past-ok",) if STATE.day_offset != 0 else ()


def _did_argv(text: str, flags: tuple[str, ...] = ()) -> list[str]:
    """Flags are their OWN argv elements, before the command text: did-fast
    parses flags out of sys.argv, and its trailing-token date parse would
    otherwise read a flag appended to the text as the last token and drop
    the M/D date."""
    return ["python3", DID_FAST, *flags, text]


def _is_loggable_on_past_day(part: str) -> bool:
    """A plain typed part (no range, no +N) that did-fast can credit to a
    past day: an open Todoist task carrying [N] points, or a known 0₦/1n+
    habit name. Anything else (an ad-hoc description) would just start a
    timer TODAY, so the caller keeps rejecting it.

    User request 2026-09-28: "if I add points on a previous day, those
    points accrue to the day I'm viewing." _resolve_part routes such a part
    through did-fast with the viewed M/D appended, and run_did_fast adds
    --past-ok (see _did_flags) so a habit's 0n cell lands on that day's row
    -- Excel's formulas credit the day -- with none of today's side effects
    (did-fast skips the timer stop, 0l time stamp, completed-today record
    and this week's 1n+ row under that flag)."""
    bare = re.sub(r"\s@\S+\s*$", "", part).strip()
    if not bare:
        return False
    if _resolvable_points(bare) is not None:
        return True
    name = re.sub(r"\s+\d+\s*$", "", bare).strip()  # "0l 30" -> "0l"
    return bool(_habit_tags([name]))


def run_did_fast(text: str, flags: tuple[str, ...] | None = None, task: str | None = None) -> str:
    global _LAST_AGENT_NEEDED
    _LAST_AGENT_NEEDED = []
    return run_did_fast_data(text, flags, task)[0]


# ── Intent alerts (2026-12-02) ──────────────────────────────────────────────
# A typed command did-fast could not act on alone ("+4 o314" → "分 log needs a
# domain") files an alert for tools/autofix's janus-intent lane, whose headless
# agent infers what JM meant and proposes (held, never applied) the parser fix.
# One file per host: alerts.jsonl is Syncthing-synced and appended on Ix.
_LAST_AGENT_NEEDED: list = []
INTENT_SKIP = ("how many minutes",)   # JM left the minutes out: not a parser gap


def _intent_alerts_path() -> Path:
    host = os.uname().nodename.split(".")[0].lower()
    return Path(os.environ.get("JANUS_INTENT_ALERTS")
                or Path.home() / "vault" / "z_ibx" / f"alerts.{host}.jsonl")


def _file_intent_alert(typed: str, agent_needed: list) -> int:
    """Append one janus-intent alert per did-fast agent_needed item worth an
    agent's look. Returns how many were filed. Never raises."""
    n = 0
    try:
        if ("pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST")) \
                and not os.environ.get("JANUS_INTENT_ALERTS"):
            return 0
        host = os.uname().nodename.split(".")[0].lower()
        path = _intent_alerts_path()
        for a in agent_needed or []:
            reason = str(a.get("reason") or "needs agent")
            if any(k in reason.lower() for k in INTENT_SKIP):
                continue
            line = {"ts": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "host": host, "tool": "janus-intent", "severity": "critical",
                    "reason": reason[:120],
                    "detail": f"JM typed {typed!r} into janus; did-fast item {a.get('name', '?')!r} "
                              f"came back needs_agent: {reason}",
                    "evidence": f"~/vault/z_meta/events/janus-events.{host}.tsv"}
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
            n += 1
    except Exception:  # noqa: BLE001 -- an alert must never cost the UI anything
        pass
    return n


def run_did_fast_data(text: str, flags: tuple[str, ...] | None = None,
                      task: str | None = None) -> tuple[str, dict | None]:
    """run_did_fast's summary line plus did-fast's parsed JSON (None when it
    printed none), for callers that record per-entry points."""
    """Like run_tg_fast, but for did-fast.py — used to convert an ALREADY-
    ENDED calendar event into a completed Toggl entry AND grant its points in
    one shot (the tg-fast path only ever starts a running timer, no points).
    did-fast is a much heavier call: an Excel write over ix-osa plus Todoist
    round-trips, commonly 10-20s and occasionally more — hence the longer
    timeout than run_tg_fast's 15s."""
    if flags is None:
        # Every did-fast run from a past-day view carries --past-ok; the flag
        # is inert when the command targets today (see did-fast _past_target).
        flags = _did_flags()
    try:
        proc = subprocess.run(
            _did_argv(text, flags), env=janus_done.did_env(task),  # task: the row's linked task
            capture_output=True, text=True, timeout=janus_done.DID_TIMEOUT_SECS,
            stdin=subprocess.DEVNULL,
        )
        if proc.stdout and "{" in proc.stdout:
            try:
                data = json.loads(proc.stdout[proc.stdout.index("{"):])
            except Exception:
                data = None
            global _LAST_AGENT_NEEDED
            _LAST_AGENT_NEEDED = list((data or {}).get("agent_needed") or [])
            return _did_summary(proc.stdout), data
        out = (proc.stdout or proc.stderr or "").strip()
        return (out.splitlines()[-1] if out else "(no output)"), None
    except subprocess.TimeoutExpired:
        return "err: did-fast timed out, points may have landed: check before redoing", None
    except Exception as e:
        return f"err: {e}", None


# ─── App ───────────────────────────────────────────────────────────────────

kb = KeyBindings()


def _fullwidth_points(buf: Buffer) -> None:
    """Rewrite 【N】 to [N] as it is typed (a Chinese IME's [ ], JM
    2026-11-08). Same length, so the cursor stays put; the nested change
    event finds nothing left to rewrite."""
    new = fen_split.fullwidth_points(buf.text)
    if new != buf.text:
        buf.document = Document(new, buf.cursor_position)


input_buffer = Buffer(multiline=False, on_text_changed=_fullwidth_points)


# ↑ in the ❯ box recalls earlier commands, shell style (JM 2026-12-12). Only
# plain typed commands are kept (not edit/split/points answers). `recalled`
# is the line ↑/↓ last put in the box: while the box still holds exactly that,
# the arrows walk history; any other text and they navigate rows as before.
HISTORY_PATH = Path.home() / ".cache" / "janus-input-history.json"
HISTORY_MAX = 200


class _InputHistory:
    def __init__(self) -> None:
        self.items: list[str] = []
        self.pos = 0
        self.recalled: str | None = None
        self.persist = False  # set by load(): tests never touch the real file
        self.added_at = float("-inf")  # monotonic time of the last submit (_note_error)

    def load(self) -> None:
        self.persist = True
        try:
            data = json.loads(HISTORY_PATH.read_text())
            self.items = [x for x in data if isinstance(x, str) and x][-HISTORY_MAX:]
        except (OSError, ValueError, TypeError):
            pass

    def add(self, text: str) -> None:
        self.recalled = None
        if text:
            self.added_at = time.monotonic()
        if not text or (self.items and self.items[-1] == text):
            return
        self.items.append(text)
        del self.items[:-HISTORY_MAX]
        if not self.persist:
            return
        try:
            HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = HISTORY_PATH.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self.items, ensure_ascii=False))
            os.replace(tmp, HISTORY_PATH)
        except OSError:
            pass

    def browsing(self) -> bool:
        return self.recalled is not None and input_buffer.text == self.recalled

    def _show(self, text: str | None) -> None:
        self.recalled = text
        input_buffer.text = text or ""
        input_buffer.cursor_position = len(input_buffer.text)

    def back(self) -> None:
        if not self.items:
            return
        self.pos = max(self.pos - 1, 0) if self.browsing() else len(self.items) - 1
        self._show(self.items[self.pos])

    def forward(self) -> None:
        if not self.browsing():
            return
        self.pos += 1
        self._show(self.items[self.pos] if self.pos < len(self.items) else None)


HIST = _InputHistory()


# The input is always focused (Claude/dtd style): you just type a tg command —
# a timer shortcode, "stop", etc. — and press Enter. Controls live on Ctrl-keys
# so plain letters always type into the box. prompt_toolkit runs the terminal in
# raw mode, so Ctrl+S/Ctrl+Q are real key events here, not XOFF/XON flow control.


def _cmux_resume_bind() -> None:
    """cmux resume binding for this tab (2026-11-12, "CMUX on restart"): after a Straylight
    restart cmux restores the layout but not the process, and re-runs an approved binding in
    the tab instead. `zsh -ic janus` goes back through the ix-tui launcher, which picks ix or
    local afresh. Only reaches cmux when janus is the pane's local process (local mode); on ix
    the helper is a silent no-op and scripts/winsize-guard.py registers it from Straylight."""
    helper = Path.home() / "i446-monorepo" / "scripts" / "cmux-resume-bind.sh"
    try:
        subprocess.Popen(["bash", str(helper), "set", "janus", "zsh -ic janus"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def _boot_grace_active(window: float = 2.0) -> bool:
    """True while janus is still booting. The tty can hold queued text from
    the spawning terminal (cmux respawn-pane types the launch command into the
    pane); without this gate that text + newline reaches the enter handler and
    starts a Toggl timer named after the command line (regression 2026-06-11:
    timer 'python3 ~/i446-monorepo/tools/tg/janus.py')."""
    return time.monotonic() - STATE.boot_time < window


def _safe_event_title(title: str) -> str:
    """Conversion commands ride through tg-fast/did-fast, which SPLIT
    multi-item input on [,;，；] — a comma inside an event title
    ("CosmosDB Deprecation, Part 3") therefore became TWO items and created
    a Toggl entry literally named "Part" (2026-07-29). Separators collapse
    to spaces before the title enters a command string."""
    return re.sub(r"\s+", " ", re.sub(r"[,;，；]", " ", title or "")).strip()


def _event_to_tg_command(ev: dict, now: dt.datetime) -> str:
    """The /tg-style command string that converts a calendar event into a
    Toggl entry: backdated to the event's own start if it already began
    (the common case — "usually I'll do that in real time", i.e. mid-
    meeting), otherwise a plain start (it hasn't happened yet). Reuses
    tg-fast.py's own self-contained backdated-start handling (stop-current +
    trim-overlap + start) — nothing about that is reimplemented here."""
    title = _safe_event_title(ev.get("title"))
    code = gcal_project_code(ev)
    suffix = f" @{code}" if code else ""
    if ev["start_dt"] <= now:
        return f"{ev['start_dt']:%H%M} {title}{suffix}"
    return f"{title}{suffix}"


def _hhmm_span_min(start: dt.datetime, end: dt.datetime) -> int:
    """Minutes between two clock times exactly as did-fast reads the
    HHMM-HHMM range it is handed (seconds dropped, wraps past midnight)."""
    return ((end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)) % 1440


def _speedy_meeting_tag(desc: str, start: dt.datetime, end: dt.datetime,
                        is_meeting: bool | None = None) -> str:
    """Suffix ' [N]' crediting a MEETING its CALENDAR length, else "".

    JM 2026-12-09: "the points should be the calendar duration of the
    meeting, not the actual duration" (incentivise ending early; rule in
    g245/neon-habit-principles/fen.md). When the entry matches a calendar
    event (title + overlap, _matching_calendar_event), N = meeting_points of
    that event's scheduled span (25/50 → 30/60 speedy, else its minutes),
    however long the entry ran. With no matching event but is_meeting=True
    (a d357 recording, a converted event), the logged span's speedy slot
    still applies (2026-10-22). Never overrides a value that already
    resolves ([N] inline or a dtd task's own [N])."""
    if _resolvable_points(desc) is not None:
        return ""
    ev = _matching_calendar_event(desc, start, end)
    if ev is not None:
        return f" [{meeting_points(_hhmm_span_min(ev['start_dt'], ev['end_dt']))}]"
    pts = speedy_meeting_points(_hhmm_span_min(start, end))
    return f" [{pts}]" if pts is not None and is_meeting else ""


def _matching_calendar_event(desc: str, start: dt.datetime, end: dt.datetime) -> dict | None:
    """The calendar event this entry is (same title, overlapping); the one
    with the most overlap when several match."""
    desc_l = _norm_meeting_title(desc or "")
    if not desc_l:
        return None
    best, best_ov = None, 0.0
    for ev in STATE.events:
        if ev.get("start_dt") is None or ev.get("end_dt") is None:
            continue
        if _norm_meeting_title(ev.get("title") or "") != desc_l:
            continue
        ov = (min(ev["end_dt"], end) - max(ev["start_dt"], start)).total_seconds()
        if ov > best_ov:
            best, best_ov = ev, ov
    return best


def _matches_calendar_event(desc: str, start: dt.datetime, end: dt.datetime) -> bool:
    desc_l = (desc or "").strip().lower()
    return bool(desc_l) and any(
        (ev.get("title") or "").strip().lower() == desc_l
        and ev.get("start_dt") is not None and ev.get("end_dt") is not None
        and ev["start_dt"] < end and ev["end_dt"] > start
        for ev in STATE.events)


def _event_to_did_command(ev: dict) -> str:
    """The /did-style time-range command that backfills an ALREADY-ENDED
    calendar event as a completed Toggl entry AND grants its points in one
    shot ("grant the points for them at the same time" — user request
    2026-07-17). did-fast's Step 6 variable-task path takes duration-in-
    minutes as the points value for a "<desc> HHMM-HHMM @code" input — the
    exact format already verified manually (2026-07-16, the "asha prep"
    backfill). Never used for a still-in-progress/future event — the enter
    handler only calls this when the event has actually ended (ev["end_dt"]
    <= now); an unfinished meeting has no real end time to encode."""
    title = _safe_event_title(ev.get("title"))
    code = gcal_project_code(ev)
    suffix = f" @{code}" if code else ""
    # A 25/50-min speedy meeting credits its 30/60 slot (2026-10-22).
    pts = _speedy_meeting_tag(title, ev["start_dt"], ev["end_dt"], is_meeting=True)
    return f"{title} {ev['start_dt']:%H%M}-{ev['end_dt']:%H%M}{suffix}{pts}"


# JM 2026-12-06: "writes block further actions". Every queued job used to
# await its own re-reads (a forced fetch_today, fetch_points = Excel over ssh,
# 4-15 s on Straylight) before the queue moved on, so the next ⌥↵ waited on
# the previous one's READS. Jobs now call _request_refresh and return; one
# refresher reads. It never overlaps itself (an older fetch_points can't land
# after a newer one), runs a burst of jobs as one pass, and reads Neon only
# while no write is in flight (the job's end wakes it again).
_REFRESH_FNS = {
    "current": (fetch_current,),
    "today": (fetch_today, True),
    "points": (fetch_points,),
    "habits": (fetch_habits_today,),
}
_NEON_READS = {"points", "habits"}


def _request_refresh(app, *what: str) -> None:
    STATE.refresh_dirty.update(what)
    loop = asyncio.get_running_loop()
    if STATE.refresh_evt is None or STATE.refresh_loop is not loop:
        # One refresher per event loop (a test's asyncio.run is a new loop).
        STATE.refresh_evt, STATE.refresh_loop = asyncio.Event(), loop
        loop.create_task(_refresher(app))
    STATE.refresh_evt.set()


def _refresh_batch() -> set:
    """What the refresher reads now: everything dirty, except Neon reads
    while a queued write is mid-flight (left dirty for after it)."""
    take = set(STATE.refresh_dirty)
    if STATE.conversion_in_flight:
        take -= _NEON_READS
    STATE.refresh_dirty -= take
    return take


async def _refresher(app):
    while True:
        await STATE.refresh_evt.wait()
        STATE.refresh_evt.clear()
        take = _refresh_batch()
        if not take:
            continue
        STATE.refresh_busy = True
        try:
            async with _own_writes(app, quiet=False):
                await _refresh_parallel(*(_REFRESH_FNS[k] for k in sorted(take)))
        except Exception:  # noqa: BLE001 — a failed read must not kill the refresher
            pass
        finally:
            STATE.refresh_busy = False
            app.invalidate()
        if STATE.refresh_dirty and not STATE.conversion_in_flight:
            STATE.refresh_evt.set()


def _enqueue_work(app, label: str, job, key: str | None = None) -> bool:
    """Add a did/tg job to the serial work queue (user request 2026-07-30:
    enqueue instead of the old "still converting the last one…" rejection).

    Jobs are async callables, run strictly one at a time in FIFO order by a
    single consumer — the one-at-a-time discipline the old gate enforced
    (concurrent did-fast runs race ix-osa writes on the same sheet and can
    double-grant points) is kept; only the rejection is gone. `key` dedupes:
    an identical command already queued or running is refused, since running
    it twice is exactly the double-grant the old gate existed to stop."""
    key = key or label
    if key in STATE.queued_cmds:
        flash(f"already queued: {label}", 3.0)
        return False
    if STATE.work_q is None:
        STATE.work_q = asyncio.Queue()
        app.create_background_task(_work_consumer(app))
    STATE.queued_cmds.add(key)
    STATE.work_q.put_nowait((label, key, job))
    waiting = STATE.work_q.qsize() - (0 if STATE.conversion_in_flight else 1)
    if waiting > 0:
        flash(f"queued (#{waiting + 1}): {label}", 3.0)
    else:
        # Idle queue: the job starts on the next loop tick — flash the command
        # NOW so the press feels immediate (the job re-flashes on start, which
        # is what a QUEUED job's turn looks like).
        flash(f"$ {label}")
    return True


async def _work_consumer(app):
    """Single consumer for STATE.work_q — the serialization point for every
    did/tg job janus fires. Lives as one background task for the app's whole
    lifetime (created lazily by the first _enqueue_work)."""
    while True:
        label, key, job = await STATE.work_q.get()
        STATE.conversion_in_flight = True
        try:
            async with _own_writes(app, quiet=False):
                await job()
        except Exception as e:  # noqa: BLE001 — a failed job must not kill the consumer
            flash(f"{label}: {e}", 8.0)
        finally:
            STATE.conversion_in_flight = False
            STATE.queued_cmds.discard(key)
            STATE.work_q.task_done()
            if STATE.refresh_dirty and STATE.refresh_evt is not None:
                STATE.refresh_evt.set()  # Neon reads held for this write
            app.invalidate()


# ── d357 meeting recording (user request 2026-08-02: "hitting 'enter' on a
# meeting will also kick off a d357 recording session ... opt enter, or enter
# on another meeting, means the original one is over: close the meeting,
# finalize the notes, and record the points") ───────────────────────────────

D357_QUICK = str(Path.home() / "i446-monorepo/tools/meet/d357_quick.py")
D357_STATE = Path.home() / ".local/state/jm/d357-state.json"
# Meetings are recorded on the Mac you're sitting at, not wherever Janus runs.
# `ssh janus` runs Janus on Ix and sets JANUS_RECORD_HOST=straylight, so d357
# start/stop are sent back over ssh (2026-10-04). Unset = run locally.
RECORD_HOST = os.environ.get("JANUS_RECORD_HOST", "").strip()


def _d357_argv(*args: str) -> list[str]:
    if not RECORD_HOST:
        return ["python3", D357_QUICK, *args]
    import shlex
    remote = "python3 ~/i446-monorepo/tools/meet/d357_quick.py " + " ".join(shlex.quote(a) for a in args)
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", RECORD_HOST, remote]


def _load_recording_state() -> None:
    """Boot restore: if a janus-started d357 recording is still live (pid
    alive, started today), re-adopt it so a janus restart doesn't orphan the
    🎙 indicator and the finalize-on-next-meeting flow."""
    try:
        st = json.loads(D357_STATE.read_text())
        pid = st.get("pid")
        if not pid:
            return
        os.kill(int(pid), 0)
        started = dt.datetime.fromisoformat(st["started"])
        if started.date() != dt.datetime.now(_tz()).date():
            return
        STATE.recording = {"desc": st.get("name") or "meeting",
                           "start_dt": started.astimezone(_tz()) if started.tzinfo
                           else started.replace(tzinfo=_tz())}
    except Exception:
        pass


def _rec_active_for(desc: str | None) -> bool:
    return bool(STATE.recording and desc
                and desc.strip().lower() == STATE.recording["desc"].strip().lower())


_REC_LEVEL_CACHE = {"checked": float("-inf"), "have_data": False, "mic": None, "call": None}
_REC_LEVEL_TTL = 0.25
_LEVEL_RE = re.compile(r"^LEVEL mic=(\d+)(?: call=(\d+))?$", re.M)
# A channel is "active" (speaking) when its newest sample peaks at or above
# this (int16 peak; mic noise floor sits ~100-800, speech ~1000-4500), and
# "dead" only when EVERY sample in the ~3s tail window is flat zero — a
# single 0 between words is normal digital silence on the call leg, not a
# broken route.
_REC_ACTIVE_THRESH = 800
_REC_DEAD_WINDOW = 12  # samples ≈ 3s at meet.py's 4 Hz LEVEL cadence


def _rec_channel_state(latest: int, window_max: int) -> str:
    if window_max == 0:
        return "dead"
    return "active" if latest >= _REC_ACTIVE_THRESH else "quiet"


def _read_rec_levels() -> tuple[str, str | None] | None:
    """(mic_state, call_state) from the "LEVEL mic=N [call=N]" lines meet.py's
    recording loop prints at 4 Hz (see meet.py record_audio) — answers "is
    the .wav actually receiving bytes right now" without waiting on meet.py's
    own 60-180s periodic warning (user request 2026-08-09, prompted by a
    call-audio channel that sat at zero for 2 minutes before the existing
    warning fired). Each state is "active" (speech on the newest sample —
    the dot visibly flashes with it), "quiet" (alive, no speech), or "dead"
    (flat zero across the whole ~3s window). call_state is None for a
    mic-only session — no second channel to show a dot for. Returns None
    (render nothing) when nothing is recording, or no LEVEL line has landed
    yet (<1s after start)."""
    if not STATE.recording:
        return None
    now = time.monotonic()
    if now - _REC_LEVEL_CACHE["checked"] < _REC_LEVEL_TTL:
        return ((_REC_LEVEL_CACHE["mic"], _REC_LEVEL_CACHE["call"])
                if _REC_LEVEL_CACHE["have_data"] else None)
    _REC_LEVEL_CACHE["checked"] = now
    samples: list[tuple[int, int | None]] = []
    try:
        st = json.loads(D357_STATE.read_text())
        log_path = Path(st.get("log") or "")
        with open(log_path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 4096))
            tail = f.read().decode("utf-8", errors="ignore")
        for m in _LEVEL_RE.finditer(tail):
            samples.append((int(m.group(1)),
                            int(m.group(2)) if m.group(2) is not None else None))
    except Exception:
        samples = []
    if not samples:
        _REC_LEVEL_CACHE["have_data"] = False
        return None
    window = samples[-_REC_DEAD_WINDOW:]
    mic_latest, call_latest = window[-1]
    mic = _rec_channel_state(mic_latest, max(s[0] for s in window))
    call = None
    if call_latest is not None:
        call = _rec_channel_state(call_latest,
                                  max((s[1] or 0) for s in window))
    _REC_LEVEL_CACHE.update(have_data=True, mic=mic, call=call)
    return mic, call


_REC_DOT_STYLE = {
    "active": "bold #00ff5f",   # bright flash: speech on this channel right now
    "quiet": "#2e8b57",         # dim green: channel alive, nobody talking
    "dead": "bold #ff5555",     # flat zero for ~3s: the route is broken
}


def _rec_level_dot_frags(click) -> list[tuple]:
    """● per recording channel (mic in, then call out if the session has
    one). Bright green flashes with speech (4 Hz samples against the app's
    0.1s refresh), dim green = alive but silent, red = dead channel. See
    _read_rec_levels for the log-tailing mechanics."""
    levels = _read_rec_levels()
    if levels is None:
        return []
    mic, call = levels
    frags = [_frag(_REC_DOT_STYLE[mic], " ●", click)]
    if call is not None:
        frags.append(_frag(_REC_DOT_STYLE[call], "●", click))
    return frags


# ── d357 "already filed" indicator (user request 2026-08-02: an emoji for
# Toggl entries that already have a filed d357 doc, distinct from 🎙's
# "recording right now") ────────────────────────────────────────────────────
# Real filed docs live in week subfolders (vault/d357/<M.W>/YYYY.MM.DD-<slug>.md),
# not flat under vault/d357/ — build-order-daemon.py's own D357_DIR.glob is
# flat and (confirmed 2026-08-02) matches zero real files there; this globs
# recursively instead. Time-gated (not mtime-gated): filing into an EXISTING
# week subfolder doesn't bump vault/d357/'s own mtime, so an mtime cache would
# never invalidate in the common case. A doc lands on disk via a manual/Claude
# Code-driven flow well after the janus recording session ends, so this can't
# just read STATE.recording — it has to check the filesystem.
D357_ROOT = Path.home() / "vault/d357"
_D357_DOC_CACHE_TTL = 20.0  # seconds
_d357_doc_cache: dict = {"checked": 0.0, "date": None, "tokens": []}


def _slug_tokens(stem: str) -> list[str]:
    """Meaningful tokens from a d357 file stem, minus its YYYY.MM.DD- prefix.
    Mirrors build-order-daemon.py's _slug_tokens exactly (same matching
    semantics on both ends of the d357 pipeline)."""
    name = re.sub(r'^\d{4}\.\d{2}\.\d{2}-', '', stem)
    return [t.lower() for t in name.split('-') if len(t) >= 3 and not t.isdigit()]


def _load_d357_tokens_for_today() -> list[list[str]]:
    today = dt.datetime.now(_tz()).date()
    now = time.monotonic()
    if (_d357_doc_cache["date"] != today
            or now - _d357_doc_cache["checked"] > _D357_DOC_CACHE_TTL):
        prefix = today.strftime("%Y.%m.%d")
        toks = []
        try:
            for path in D357_ROOT.glob(f"**/{prefix}-*.md"):
                toks.append(_slug_tokens(path.stem))
        except OSError:
            pass
        _d357_doc_cache["tokens"] = toks
        _d357_doc_cache["date"] = today
        _d357_doc_cache["checked"] = now
    return _d357_doc_cache["tokens"]


def _has_d357_doc(raw_desc: str | None) -> bool:
    """True if a d357 doc has been filed today whose slug tokens
    substring-match raw_desc — same title-token-in-description heuristic as
    build-order-daemon.py's _try_name_fallback."""
    if not raw_desc:
        return False
    desc = raw_desc.strip().lower()
    return any(any(t in desc for t in toks) for toks in _load_d357_tokens_for_today())


def _spawn_d357_stop() -> None:
    """Fire-and-forget stop: d357_quick sends one C-c and then babysits the
    (up to 5 min) Whisper + filing wait in its own detached process — the
    serial work queue must never block on transcription."""
    try:
        subprocess.Popen(_d357_argv("stop"),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, stdin=subprocess.DEVNULL)
    except Exception as e:  # noqa: BLE001
        flash(f"d357 stop failed to launch: {e}", 8.0)


def _finalize_recording_cmd(now: dt.datetime) -> str | None:
    """The did-fast command that closes the recorded meeting: completed range
    from the meeting's start to now, project from its running entry. The MECE
    trim inside did-fast carves/stops the still-running timer itself."""
    rec = STATE.recording
    if not rec:
        return None
    desc = rec["desc"]
    start = rec["start_dt"]
    ent = next((e for e in STATE.entries
                if e.get("running") and (e.get("desc") or "").strip().lower() == desc.strip().lower()),
               None)
    if ent:
        start = ent["start_dt"]
    code = proj_code(ent.get("project_id")) if ent else ""
    cmd = f"{desc} {start:%H%M}-{now:%H%M}"
    if code:
        cmd += f" @{code}"
    return cmd + _speedy_meeting_tag(desc, start, now, is_meeting=True)


async def _finalize_recording(app) -> None:
    """Stop the d357 session (detached) and grant the meeting its points via
    did-fast. Runs INSIDE a queued job — callers must already hold the queue."""
    rec = STATE.recording
    if not rec:
        return
    now = dt.datetime.now(_tz())
    did_cmd = _finalize_recording_cmd(now)
    STATE.recording = None
    _spawn_d357_stop()
    flash(f"⏹ {rec['desc']} — finalizing notes, recording points…", 5.0)
    app.invalidate()
    if did_cmd:
        res = await asyncio.to_thread(run_did_fast, did_cmd)
        flash(res, 8.0)
        _request_refresh(app, "today", "points")
    app.invalidate()


# A meeting's /done is worth 1分 a minute without asking (JM 2026-12-06: "if
# it's a meeting and I do enter on the meeting entry or the currently running
# timer I want the rate to be 1分 / minute"). Same as answering the prompt
# "1/m"; speedy 25/50-min meetings still take their 30/60 slot first.
MEETING_RATE = "1/m"


def _done_with_answer(app, dtgt: dict, text: str) -> None:
    """Finish a /done whose points came from the prompt's answer (a total
    "40", a rate ".5/m", blank = 0), or from MEETING_RATE for a meeting."""
    end = dtgt.get("end_dt") or dt.datetime.now(_tz())
    minutes = int((end - dtgt["start_dt"]).total_seconds() // 60)
    pts = _points_from_answer(text, minutes)
    if pts is None:
        flash(f"not a number or rate: {text!r} — done cancelled", 4.0)
        return
    cmd = f"{_safe_event_title(dtgt['desc'])} {dtgt['start_dt']:%H%M}-{end:%H%M}"
    if dtgt.get("code"):
        cmd += f" @{dtgt['code']}"
    cmd += f" [{pts}]" + dtgt.get("suffix", "")
    # A rate answer (".5/m") is still a per-minute credit: --rate lets
    # did-fast split a long entry per block (lib/janus_done.py
    # SPLIT_MIN_POINTS), the same as an inferred minutes credit.
    flags = _did_flags() + (("--rate",) if janus_done.is_rate_answer(text) else ())
    if dtgt.get("row_key"):
        _run_row_did(app, cmd, dtgt["row_key"], flags,
                     entry_ids=dtgt.get("entry_ids"), day=dtgt["start_dt"].date(),
                     paid_tags=dtgt.get("tags"))
    else:
        _run_done_command(app, cmd, flags)


def _kid_done_cmd(dtgt: dict, kid: str, end: dt.datetime) -> str:
    """did-fast command for a /done answered with a kid: the entry's own item
    with @kid and #kid, then the habit-tag items once. A row's `head` is its
    command before those items (row_key already ends in them, and appending
    the suffix to it logged each habit twice, with #kid on the last one)."""
    head = dtgt.get("head") or f"{_safe_event_title(dtgt['desc'])} {dtgt['start_dt']:%H%M}-{end:%H%M}"
    code = dtgt.get("code")
    head = (head.replace(f" @{code}", f" @{kid}", 1) if code and f" @{code}" in head
            else head + f" @{kid}")
    return head + f" #{kid}" + dtgt.get("suffix", "")


def _run_current_timer_done(app) -> None:
    """The /done action for the running timer: stop it AND grant its points
    (close the matching Todoist task) in one shot — the ⌥↵ and swipe-right
    gestures on the pinned current-timer row both call this (user request
    2026-08-08). Mirrors _finalize_recording_cmd's own trick: a completed
    HHMM-nowHHMM did-fast command's MECE trim carves/stops the still-running
    entry itself, so there's no separate "stop" call to sequence first.

    If a d357 recording IS live for this exact entry, defers to
    _finalize_recording instead (same finalize-notes-then-grant flow the
    recording gets everywhere else) rather than racing it with a second,
    plainer did-fast call for the same minutes."""
    cur = STATE.current
    if not cur:
        return
    raw_desc = cur.get("description") or ""
    if (STATE.recording is not None
            and STATE.recording["desc"].strip().lower() == raw_desc.strip().lower()):
        rec_desc = STATE.recording["desc"].strip().lower()
        _enqueue_work(app, f"finalize {STATE.recording['desc']}",
                      lambda: _finalize_recording(app), key=f"finalize:{rec_desc}")
        return
    try:
        start = dt.datetime.fromisoformat(cur.get("start", "")).astimezone(_tz())
    except Exception:
        flash("current timer: bad start time", 4.0)
        return
    now = dt.datetime.now(_tz())
    if (now - start).total_seconds() < 60:
        flash("timer just started — give it a minute before /done", 3.0)
        return
    # Its "current" key dies with the stop; the hint re-selects the finished
    # entry once it lands (2026-12-07). Never the next running row.
    _arm_sel_heal(start, raw_desc)
    code = toggl_project_code(cur.get("project_id"), cur.get("description"))
    speedy = _speedy_meeting_tag(raw_desc, start, now)
    if speedy:
        # A 25/50-min meeting needs no prompt: it's worth its 30/60 slot.
        cmd = f"{raw_desc} {start:%H%M}-{now:%H%M}" + (f" @{code}" if code else "") + speedy
        STATE.event_sel = None
        _run_done_command(app, cmd)
        return
    path = _done_points_path(raw_desc)
    kid, _ = janus_done.kid_route(code, cur.get("tags"), raw_desc)
    if kid and kid != code:  # xk87 + kid tag → "@xk20" (2026-11-05)
        code = kid
        if path in ("ask", "credited"):
            path = "time"
    if janus_done.needs_kid(raw_desc, code, cur.get("tags")):
        # math / english / 中文 with no #xk20/#xk22/#xk26: ask which kid
        # gets the minutes (JM 2026-11-07).
        STATE.event_sel = None
        STATE.done_target = {"desc": raw_desc, "start_dt": start, "code": code,
                             "kid_ask": True}
        input_buffer.text = ""
        ask(f'"{raw_desc}": {janus_done.KID_PROMPT}')
        return
    if path == "ask" and _matches_calendar_event(raw_desc, start, now):
        STATE.event_sel = None
        _done_with_answer(app, {"desc": raw_desc, "start_dt": start, "code": code},
                          MEETING_RATE)
        return
    if path == "ask":
        # Not a task with [N] and not a time-based habit/category: janus is
        # the interactive points-conversion interface (user request
        # 2026-08-09), so ask instead of guessing. The next Enter (top of the
        # enter handler) reads a total ("40") or a rate (".5/m").
        STATE.event_sel = None
        STATE.done_target = {"desc": raw_desc, "start_dt": start, "code": code}
        input_buffer.text = ""
        ask(f'points for "{raw_desc}"? total (40) or rate (.5/m), ⏎ = 0, ^S = stop, no 分')
        return
    if path == "credited":
        # Crossed off in dtd first: its task points are already in, so the
        # entry adds no 分 — just stop the timer (JM 2026-10-28).
        STATE.event_sel = None
        _optimistic_stop()
        _enqueue_work(app, "stop", lambda: _stop_only(app, raw_desc), key="stop")
        return
    cmd = f"{raw_desc} {start:%H%M}-{now:%H%M}"
    if code:
        cmd += f" @{code}"
    STATE.event_sel = None
    _run_done_command(app, cmd)


async def _stop_only(app, desc: str) -> None:
    """Stop the running timer with no did-fast credit (the "credited" path:
    the task was already crossed off in dtd)."""
    flash(f'"{desc}" already crossed off — stopping the timer, no extra 分')
    app.invalidate()
    res = await asyncio.to_thread(run_tg_fast, "stop")
    flash(f"{res}  ({desc}: already credited)", 6.0)
    app.invalidate()
    _request_refresh(app, "current", "today", "points")


def _run_done_command(app, cmd: str, flags: tuple[str, ...] | None = None) -> None:
    """Shared did-fast dispatch for /done — stop the running timer AND grant
    its points in one call (the completed-range MECE trim does the stop).
    `flags` replaces the view's default did-fast flags when given."""
    async def _run():
        flash(f"$ did {cmd}  (stop + done)")
        app.invalidate()
        t0 = time.monotonic()
        res = await asyncio.to_thread(run_did_fast, _safe_event_title(cmd), flags)
        JE.emit("outcome", "done", (), f"{time.monotonic() - t0:.1f}s {cmd} -> {res}")
        flash(res, 8.0)
        app.invalidate()
        _request_refresh(app, "current", "today", "points")

    # Timer row clears NOW; did-fast (Todoist + Excel + Toggl trim) runs in
    # the background queue and the re-reads reconcile afterwards.
    _optimistic_stop()
    app.invalidate()
    _enqueue_work(app, f"did {cmd}", _run, key=cmd)


def _convert_selected_event(ev: dict, app) -> None:
    """Convert a selected calendar event into Toggl — an ENDED event runs
    did-fast (completed entry + its points in one shot, carving any runaway
    covering entry via the MECE trim); a not-yet-ended one starts a tg-fast
    timer backdated to the event's start AND kicks off a d357 recording
    session (user request 2026-08-02), finalizing any previous one first.
    ⌥↵ on a calendar row; plain Enter only loads the text box (2026-11-05)."""
    now = view_now()
    is_past = ev["end_dt"] <= now
    cmd = _event_to_did_command(ev) if is_past else _event_to_tg_command(ev, now)
    if is_past and STATE.day_offset != 0:
        # Viewing a past day: did-fast's trailing M/D token targets the
        # entry + points at the event's own day, not today.
        cmd += f" {ev['start_dt'].month}/{ev['start_dt'].day}"
    STATE.event_sel = None
    label = f"{'did' if is_past else 'tg'} {cmd}"
    title = _safe_event_title(ev.get("title"))
    ev_minutes = max(0, int((ev["end_dt"] - dt.datetime.now(_tz())).total_seconds() // 60))

    async def _run_event_and_refresh():
        flash(f"$ {label}")
        app.invalidate()
        if not is_past:
            # Enter on a NEW meeting while one is recording = the old one is
            # over: finalize it (notes + points) before starting the new one.
            await _finalize_recording(app)
        runner = run_did_fast if is_past else run_tg_fast
        res = await asyncio.to_thread(runner, cmd)
        flash(res, 6.0)
        app.invalidate()
        if is_past:
            # did-fast's own Excel write + Toggl create has already
            # landed by the time the subprocess returns — no need for
            # tg-fast's tight (0.4, 0.8, 1.5) poll against Toggl's
            # propagation lag, just one forced re-read of both.
            _request_refresh(app, "today", "points")
        else:
            # Kick off the recording; the wrapper reports its audio verdict.
            args = _d357_argv("start", title)
            if ev_minutes:
                args = _d357_argv("start", title, "--minutes", str(ev_minutes + 5))
            r = await asyncio.to_thread(
                subprocess.run, args, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
            out = (r.stdout or "").strip().splitlines()
            line = out[-1] if out else ""
            if line.startswith("REC|"):
                STATE.recording = {"desc": title, "start_dt": dt.datetime.now(_tz())}
                flash(f"🎙 recording: {title} — {line.split('|', 2)[2]}", 8.0)
            else:
                flash(f"⚠ d357 did NOT start: {line or 'no output'}", 10.0)
            app.invalidate()
            # Toggl reads only (lock-serialized, newest wins): off the queue.
            app.create_background_task(_confirm_after_tg(app))

    if not is_past:
        _optimistic_start(title)   # the meeting timer shows at once
        app.invalidate()
    _enqueue_work(app, label, _run_event_and_refresh, key=cmd)


def _sel_ids() -> list:
    sel = STATE.event_sel
    item = next((it for it in STATE.visible_events if _sel_key(it) == sel), None) if sel else None
    if not isinstance(item, dict):
        return []
    return list(item.get("entry_ids") or ([item["id"]] if item.get("id") else []))


def _ask_zhongwen_kid(entry_ids) -> None:
    """tg-fast created a 中文 with no kid tag (JM 2026-12-29: a warning with a
    dismissable question, not a refusal). The entry exists either way; the
    footer asks which kid and the next Enter answers (_answer_zhongwen_kid).
    When the ❯ box is busy (another question armed, text typed while tg-fast
    ran) nothing is asked: the hold tg-fast left runs out and the warning
    lands in new-notes (janus_done.zhongwen_sweep). One question at a time."""
    if not entry_ids or _ask_armed() or input_buffer.text.strip():
        return
    STATE.kid_tag_target = {"id": entry_ids[0]}
    ask(f"{janus_done.ZHONGWEN_KID_PROMPT} · ⏎ or Esc = leave it untagged")


def _dismiss_zhongwen_kid() -> None:
    kt, STATE.kid_tag_target = STATE.kid_tag_target, None
    STATE.pending_ask = ""
    if kt:
        janus_done.zhongwen_dismiss(kt["id"])


def _answer_zhongwen_kid(event) -> bool:
    """Enter while the 中文 question is up. True = the Enter was the answer.
    A kid tags the entry; an empty line dismisses; anything else dismisses
    too and is then run as the command it is (False)."""
    text = input_buffer.text.strip()
    kid = janus_done.zhongwen_kid_from_answer(text)
    if not kid:
        _dismiss_zhongwen_kid()
        if text:
            return False
        flash("中文 left untagged · noted in new-notes", 5.0)
        return True
    kt, STATE.kid_tag_target = STATE.kid_tag_target, None
    STATE.pending_ask = ""
    input_buffer.reset()
    app = event.app

    async def _tag():
        _ok, line = await asyncio.to_thread(janus_done.zhongwen_tag, kt["id"], kid, toggl_api)
        flash(line, 5.0)
        await asyncio.to_thread(fetch_current)
        await asyncio.to_thread(fetch_today, True)
        app.invalidate()
    app.create_background_task(_guarded(app, _tag(), quiet=True))
    return True


@kb.add("enter")
def _on_enter(event):
    if STATE.kid_tag_target is not None:
        JE.emit("action", "kid_tag", [STATE.kid_tag_target.get("id")], input_buffer.text.strip())
        if _answer_zhongwen_kid(event):
            return
    _t = input_buffer.text.strip()
    if STATE.done_target is not None:
        JE.emit("action", "done_points", (), _t)
    elif STATE.points_edit_target is not None:
        JE.emit("action", "points_edit", STATE.points_edit_target.get("ids") or [], _t)
    elif STATE.split_target is not None:
        JE.emit("action", "split", [STATE.split_target.get("id")], _t)
    elif STATE.edit_target is not None:
        JE.emit("action", "edit", STATE.edit_target.get("ids") or [], _t)
    elif _t:
        JE.emit("action", "cmd", (), _t)
    else:
        JE.emit("action", "select", _sel_ids(), str(STATE.event_sel or ""))
    if STATE.done_target is not None:
        # Consumed first, unconditionally — same chokepoint discipline as
        # split_target/edit_target below. The input line holds the point
        # value _run_current_timer_done couldn't resolve on its own; blank
        # reads as 0 (same default did-fast itself would've silently used),
        # not cancel — this prompt exists to let the user CHOOSE that
        # default deliberately, not to add a way to abort the /done outright
        # (the timer's a completed range either way once this fires).
        dtgt = STATE.done_target
        STATE.done_target = None
        text = input_buffer.text.strip()
        input_buffer.reset()
        # A finished row carries its own end; the running timer ends now.
        end = dtgt.get("end_dt") or dt.datetime.now(_tz())
        if dtgt.get("kid_ask"):
            kid = janus_done.kid_from_answer(text)
            if kid is None:
                flash(f"not a kid (20 Theo / 22 Ren / 26 Rori): {text!r} — done cancelled", 4.0)
                return
            # Minutes to the kid's 0n column; #kid keeps the tag on the
            # entry did-fast recreates. A row's own command keeps its tags.
            cmd = _kid_done_cmd(dtgt, kid, end)
            if dtgt.get("row_key"):
                _run_row_did(event.app, cmd, dtgt["row_key"], _did_flags(),
                             entry_ids=dtgt.get("entry_ids"), day=dtgt["start_dt"].date(),
                             paid_tags=dtgt.get("tags"))
            else:
                _run_done_command(event.app, cmd)
            return
        _done_with_answer(event.app, dtgt, text)
        return
    if STATE.points_edit_target is not None:
        pe = STATE.points_edit_target
        STATE.points_edit_target = None
        text = input_buffer.text.strip()
        input_buffer.reset()
        if not text:
            flash("points unchanged", 3.0)
            return
        if pe.get("delta_mode"):
            # No per-row record for this past-day row: the answer IS the change.
            try:
                delta = int(text)
            except ValueError:
                flash(f"not a change like +10 / -5: {text!r}", 4.0)
                return
        else:
            new_pts = _points_from_answer(text, pe["minutes"])
            if new_pts is None:
                flash(f"not a number or rate: {text!r}", 4.0)
                return
            delta = new_pts - pe["cur"]
        if delta == 0:
            flash("points unchanged", 3.0)
            return
        _enqueue_points_adjust(event.app, pe, delta)
        return
    if STATE.split_target is not None:
        # Same chokepoint discipline as edit_target below: consumed first,
        # empty submission = cancel. The input line holds the HHMM split
        # point (^P prefills the midpoint — editing digits is the whole UX).
        sp = STATE.split_target
        STATE.split_target = None
        text = input_buffer.text.strip()
        input_buffer.reset()
        norm = _norm_hhmm(text) if text else None
        if not norm:
            flash("split cancelled" if not text else f"not a valid time: {text}", 4.0)
            return
        cut = _hhmm_to_dt(sp["date"], norm)
        if not (sp["start_dt"] < cut < sp["end_dt"]):
            flash(f"split point must be inside {sp['start_dt']:%H%M}-{sp['end_dt']:%H%M}", 5.0)
            return
        flash(f"$ split {sp['desc']} at {cut:%H:%M}")

        async def _split_and_refresh():
            try:
                # First half: shorten the original in place (id, tags, project
                # untouched). Second half: a fresh identical entry from the
                # cut to the original end.
                await asyncio.to_thread(
                    toggl_api.update_entry, sp["id"],
                    stop=cut.isoformat(),
                    duration=int((cut - sp["start_dt"]).total_seconds()))
                await asyncio.to_thread(
                    toggl_api.create_entry, sp["desc"], cut.isoformat(),
                    sp["end_dt"].isoformat(),
                    int((sp["end_dt"] - cut).total_seconds()),
                    sp["project_id"], sp["tags"] or None)
                flash(f"split: {sp['desc']} → {sp['start_dt']:%H:%M}-{cut:%H:%M} + "
                      f"{cut:%H:%M}-{sp['end_dt']:%H:%M}", 6.0)
            except Exception as e:  # noqa: BLE001 — surface, never crash the app
                flash(f"split failed: {e}", 6.0)
            event.app.invalidate()
            await asyncio.to_thread(fetch_today, True)
            event.app.invalidate()

        event.app.create_background_task(_guarded(event.app, _split_and_refresh(), quiet=True))
        return

    if STATE.edit_target is not None:
        # Consumed FIRST, unconditionally, before anything else about this
        # keypress is inspected — the chokepoint that stops a stale edit
        # target from ever leaking into an unrelated later Enter (e.g. the
        # user armed an edit, pressed Escape or a day-nav key instead of
        # submitting... those already clear edit_target, but if they didn't
        # this is the last line of defense: an empty submission here always
        # reads as "cancel", never "fall through to the event-conversion
        # branch below").
        target = STATE.edit_target
        STATE.edit_target = None
        chain_did = STATE.did_after_edit
        ids, edit_date = target["ids"], target["date"]
        if STATE.entries_known and "start_dt" in target:
            # The running timer counts as live even before fetch_today lists it.
            cur = [{"id": STATE.current.get("id")}] if STATE.current else []
            live_ids = _live_edit_ids(ids, target["start_dt"],
                                      STATE.entries + STATE.entries_yday + cur)
            if live_ids is None:
                input_buffer.reset()
                flash("that entry was replaced since you selected it — select it again", 6.0)
                return
            ids = live_ids
        contiguous = target.get("contiguous", len(ids) == 1)
        text = input_buffer.text.strip()
        input_buffer.reset()
        if not text:
            flash("edit cancelled")
            return
        raw_text = text   # as typed: what a failed apply puts back in the box
        # A typed per-domain split ("[102] @xk87 [102] @家") is carried whole
        # to did-fast; points is its total (2026-11-26).
        text, split = _split_edit_pairs(text)
        if split:
            points = fen_split.total_points(split)
        else:
            text, points = _split_edit_points(text)
        if split and target.get("shown_pts") is not None:
            flash(f"this row already has [{target['shown_pts']}] logged: a split can't be "
                  "applied on top of it (undo its points first)", 8.0)
            return
        # A [N] Enter showed (JM 2026-11-04) is the row's existing total, so
        # it is never a fresh credit: unchanged or deleted does nothing,
        # changed logs the difference once the edit lands.
        shown, new_total = target.get("shown_pts"), None
        if shown is not None:
            if points is not None and points != shown:
                new_total = points
            points = None
        desc, code, time_range, tags = _parse_edit_text(text)
        code_note = ""
        if code and code.lower() not in _known_project_codes():
            # Typo guard with the row's description for context (a bare
            # "@zzzz" edit has nothing else to guess from). A dropped code
            # means no project change; the rest of the edit still applies.
            ctx = desc or (_find_entry(ids) or {}).get("desc") or ""
            _fixed, _fixes, _bad = _fix_project_codes(f"{ctx} @{code}".strip())
            if _fixes:
                code = _fixes[0][1] or None
                code_note = _fix_note(_fixes)
        if code and code.lower() in (globals().get("SUBPROJECTS") or {}):
            # @xk20 → Toggl xk87 + tag xk20; code stays xk20 for the 分 route.
            code = code.lower()
            tags = list(tags or []) + ([code] if code not in (tags or []) else [])
            pid = PROJECT_MAP.get(SUBPROJECTS[code])
        else:
            pid = PROJECT_MAP.get(code) if code else None
        # Every rejection below has already cleared STATE.edit_target and
        # wiped input_buffer (lines above) — a stale edit armed by an
        # earlier, possibly-forgotten row selection (Tab/click elsewhere)
        # otherwise silently ate whatever the user typed next, with no sign
        # anything but a plain fresh command was in flight (bug report
        # 2026-09-10: "can't retime a merged multi-entry row? I don't even
        # know what that means, I wanted to add a time entry for 740-750" —
        # the 740-750 they typed had already vanished into input_buffer.
        # reset() by the time they saw that message). Restoring the typed
        # text on every reject here means nothing is lost: the edit target
        # is already cleared, so hitting Enter again submits the SAME text
        # fresh, as an ordinary new command, not a retry of the edit.
        def _reject(msg: str):
            flash(f"{msg} — target cleared, press enter again to log this as new", 6.0)
            input_buffer.text = text
            input_buffer.cursor_position = len(text)
        if code and pid is None:
            _reject(f"unknown project code: {code}")
            return
        if time_range and len(ids) != 1 and not contiguous:
            # A merged row spanning a real GAP (some OTHER untracked stretch
            # between two same-desc occurrences) has no single new time to
            # retime ALL of it to. Retime the ONE occurrence nearest the
            # typed range instead (bug 2026-12-06: "1532- vibing @i9" on the
            # day's merged vibing row was refused; JM: "I should be able to
            # do that time entry"). The others keep their own times; any
            # that fall inside the new range are cut by the MECE trim like
            # any other overlap. Only when the occurrences aren't in memory
            # is there nothing to choose from, so refuse.
            pick = _nearest_sub_entry(ids, edit_date, time_range,
                                      STATE.entries + STATE.entries_yday)
            if pick is None:
                _reject("that selection covered more than one entry with a gap between them, can't retime it")
                return
            ids, contiguous = [pick], True
        # Open-ended ("HHMM-", blank end = now) on a COMPLETED entry re-opens
        # it as the running timer (user request 2026-09-24: "when I tried to
        # enter an open ended time for the current entry it gave me an error
        # rather than just make that open ended time the current entry").
        # Previously rejected as a fat-finger guard; the explicit dangling
        # dash is the user's signal, so honor it. Any OTHER running timer is
        # stopped first (Toggl allows one), then the MECE trim below carves
        # its overlap the same way a full-range retime would.
        reopen = bool(time_range and time_range[1] is None
                      and not (_find_entry(ids) or {}).get("running"))
        if reopen:
            if edit_date != dt.datetime.now(_tz()).date():
                _reject("can only re-open one of today's entries as the running timer")
                return
            if _hhmm_to_dt(edit_date, time_range[0]) > dt.datetime.now(_tz()):
                _reject("open-ended start must be in the past")
                return
        # The same past-day rule for the RUNNING entry (bug 2026-10-24: in
        # yesterday's view, "2112-" on the running timer made it run from
        # 21:12 last night to now, crossing midnight, and the MECE trim below
        # deleted every entry in between, a whole night and morning). An
        # open-ended time runs to now, so it has to start today.
        if (time_range and time_range[1] is None and not reopen
                and edit_date != dt.datetime.now(_tz()).date()):
            _reject("an open-ended time runs to now, so it has to start today; "
                    "give a past day's entry an end time (HHMM-HHMM)")
            return
        fields = {}
        if desc:
            fields["description"] = desc
        if pid is not None:
            fields["project_id"] = pid
        new_value_tags: list[str] = []
        if tags:
            ent = _find_entry(ids)
            existing = list((ent or {}).get("tags") or [])
            new_value_tags = [t for t in tags
                              if t in VALUE_TAGS and t not in existing]
        if tags or target.get("prefill_tags"):
            ent = _find_entry(ids)
            existing = list((ent or {}).get("tags") or [])
            if ent is None:
                # Entry not in memory (a day further back): never drop what
                # can't be seen, only add.
                existing = list(target.get("prefill_tags") or [])
            final = _edit_final_tags(existing, target.get("prefill_tags") or [], tags)
            if final is not None:
                fields["tags"] = final
        if time_range:
            start_dt = _hhmm_to_dt(edit_date, time_range[0])
            if time_range[1] is None:
                # Open-ended: retime the start, leave (or make) it running.
                # See _open_ended_fields for the Toggl live-entry shape.
                end_dt = dt.datetime.now(_tz())
                fields.update(_open_ended_fields(start_dt, reopen))
            else:
                end_dt = _hhmm_to_dt(edit_date, time_range[1])
                if end_dt <= start_dt:
                    end_dt += dt.timedelta(days=1)
                fields["start"] = start_dt.isoformat()
                fields["stop"] = end_dt.isoformat()
                fields["duration"] = int((end_dt - start_dt).total_seconds())
        # "[N]" on an edit (2026-10-21). With a CLOSED range this is the
        # /done gesture typed out — "lx chat @xk88 0947-1002 [17]" on the
        # running timer means "it ended at 10:02, worth 17" — so after the
        # retime below lands, the same did-fast command the ⌥↵ /done path
        # builds ("desc HHMM-HHMM @code [N]") grants the 分: its own trim
        # deletes the just-retimed entry (exact overlap, no fragments) and
        # recreates it with the points recorded. Without a closed range the
        # activity isn't over, so no credit yet (opportunity, not impact):
        # the value is parked inline in the description, which is exactly
        # where _resolvable_points looks when ⌥↵ /done fires later.
        done_cmd = None
        if points is not None:
            ent = _find_entry(ids) or {}
            base_desc = re.sub(r"\s*\[\d+\]", "", desc or ent.get("desc") or "").strip()
            if time_range and time_range[1] is not None and base_desc:
                done_code = code or proj_code(ent.get("project_id"))
                done_cmd = f"{base_desc} {time_range[0]}-{time_range[1]}"
                if done_code:
                    done_cmd += f" @{done_code}"
                done_cmd += f" {split}" if split else f" [{points}]"
                done_cmd += "".join(f" #{t}" for t in (fields["tags"] if "tags" in fields else ent.get("tags") or []))
                if edit_date != dt.datetime.now(_tz()).date():
                    done_cmd += f" {edit_date.month}/{edit_date.day}"
            else:
                fields["description"] = f"{base_desc} {split or f'[{points}]'}".strip()
        if not fields:
            flash("nothing to update" + code_note, 4.0)
            return
        open_ended = bool(time_range and time_range[1] is None)
        chain_item = chain_tags = None
        if chain_did and not done_cmd:
            # Built from what the edit itself says, never from the refetch
            # (a failed or cooldown fetch keeps pre-edit entries, and did-fast
            # recreating from those would silently undo the edit).
            if shown is not None:
                code_note += " · already has points, ⌥↵ /did skipped"
            elif not (time_range and time_range[1] is not None):
                code_note += " · ⌥↵ /did needs a closed HHMM-HHMM range: edit saved only"
            else:
                ent = _find_entry(ids) or {}
                c_start, c_end = start_dt, end_dt
                chain_item = {
                    "kind": "entry", "start_dt": c_start,
                    # A retimed merge collapses onto ids[0] (apply step below).
                    "entry_ids": [ids[0]],
                    "guard_ids": list(ids),   # stale-cut check sees every merged id
                    "raw_desc": desc or ent.get("desc") or "",
                    "project_id": pid if pid is not None else ent.get("project_id"),
                    "dur_min": int((c_end - c_start).total_seconds() // 60),
                    "running": False, "contiguous": True,
                }
                chain_tags = list(fields["tags"] if "tags" in fields else ent.get("tags") or [])
        parts = [desc or "(desc unchanged)"]
        if code:
            parts.append(f"@{code}")
        if time_range:
            parts.append(f"{time_range[0]}-{time_range[1] or 'now'}")
        parts += [f"#{t}" for t in tags]
        if points is not None:
            parts.append((split or f"[{points}]") + ("" if done_cmd else " (pending — ⌥↵ /done logs it)"))
        if new_total is not None:
            parts.append(f"[{shown}] kept (running again)" if open_ended else f"[{shown}]→[{new_total}]")
            if open_ended:
                new_total = None
        flash("$ edit " + " ".join(parts) + code_note)

        async def _apply_edit_and_refresh():
            edit_ok = False
            try:
                if reopen and STATE.current and STATE.current.get("id") not in ids:
                    # One running timer at a time: close the other one at
                    # "now" so trim_range treats it as a completed overlap
                    # (stop-at-start / delete) instead of RESUMING it after
                    # end_dt, which would leave two live timers.
                    await asyncio.to_thread(toggl_api.stop_timer, STATE.current.get("id"))
                if time_range:
                    # MECE: a retimed entry must not leave a stale overlap
                    # behind on some OTHER entry (user request 2026-07-19 —
                    # "shorten it to make room, or delete the old one if
                    # full overlap"). Exclude the entry(ies) being edited
                    # themselves — their own current position shouldn't
                    # trim itself out from under its own edit.
                    await asyncio.to_thread(toggl_api.trim_range, start_dt, end_dt, set(ids))
                if time_range and len(ids) > 1:
                    # Retiming a gapless multi-id merge collapses it to ONE
                    # resulting entry (the new span, wherever it lands, is
                    # already the complete replacement for what all of them
                    # covered): apply the full new fields — desc/project/
                    # tags AND the new start/stop — to the first id, then
                    # delete the rest. Looping update_entry with the SAME
                    # fields over every id (the single-entry path below)
                    # would instead leave len(ids) duplicate entries all
                    # claiming the identical new range.
                    await asyncio.to_thread(toggl_api.update_entry, ids[0], **fields)
                    for eid in ids[1:]:
                        await asyncio.to_thread(toggl_api.delete_entry, eid)
                else:
                    for eid in ids:
                        await asyncio.to_thread(toggl_api.update_entry, eid, **fields)
                # (reopen: update_entry write-throughs the reopened entry as
                # the running one from the PUT response, 2026-10-20.)
                # Value-tag 媒分 credit — completed entry credits at once
                # (minutes known); a running one queues until it stops
                # (fetch_today resolves). Journaled so re-edits can't
                # double-credit.
                if new_value_tags:
                    st = _tag_credit_load()
                    ent = _find_entry(ids)
                    for tag in new_value_tags:
                        key = f"{ids[0]}:{tag}"
                        if (key in st["credited"]
                                or any(p.get("key") == key for p in st["pending"])):
                            continue
                        if ent and not ent.get("running"):
                            mins = int((ent["end_dt"] - ent["start_dt"])
                                       .total_seconds() // 60)
                            credited = await asyncio.to_thread(
                                _apply_tag_credit, tag, mins,
                                ent["start_dt"].date())
                            if credited:
                                st["credited"].append(key)
                                flash(f"#{tag} +{credited}m → 0n", 5.0)
                        else:
                            st["pending"].append(
                                {"key": key, "id": ids[0], "tag": tag})
                            flash(f"#{tag} queued — minutes credit when "
                                  "the timer stops", 5.0)
                    _tag_credit_save(st)
                else:
                    flash("updated", 4.0)
                if done_cmd:
                    flash(f"$ did {done_cmd}  (points)")
                    event.app.invalidate()
                    t0 = time.monotonic()
                    _tid = janus_done.task_for_entries(ids)  # Neon writes name the row's task
                    res = await asyncio.to_thread(run_did_fast, _safe_event_title(done_cmd),
                                                  **({"task": _tid} if _tid else {}))
                    JE.emit("outcome", "done", ids, f"{time.monotonic() - t0:.1f}s {done_cmd} -> {res}")
                    flash(res, 8.0)
                if shown is not None:
                    _entry_pts_pin(edit_date, ids, shown)
                if new_total is not None:
                    row = target["row"]
                    row_start = row["start_dt"]
                    adj_desc = desc or row["raw_desc"]
                    adj_code = code or toggl_project_code(pid or row.get("project_id"), adj_desc)
                    if adj_code:
                        _enqueue_points_adjust(event.app, {
                            "desc": re.sub(r"\s*\[\d+\]", "", adj_desc).strip(), "code": adj_code,
                            "ids": ids, "cur": shown,
                            "start_dt": start_dt if time_range else row_start,
                            "end_dt": end_dt if time_range else row_start + dt.timedelta(minutes=row.get("dur_min") or 0),
                            "past_day": edit_date != dt.datetime.now(_tz()).date(),
                        }, new_total - shown)
                    else:
                        flash("points unchanged: entry has no project code, set one first", 6.0)
                edit_ok = True
            except Exception as e:  # noqa: BLE001 — a stale/deleted id (e.g. trimmed
                # by did-fast's overlap handling since this row rendered) must flash,
                # not crash the app
                if _ask_armed() or input_buffer.text.strip():
                    flash(f"edit failed: {e}", 6.0)   # JM has moved on: leave the box alone
                else:
                    # Nothing typed is lost (the _reject rule above; 12-29
                    # 12:27, hotspot down: "vibing @i9 1200-" and a second
                    # edit failed on "Network is unreachable" and both had
                    # to be selected and typed again). Same row, same text:
                    # Enter retries. The iOS outbox already keeps a failed
                    # edit; mobile.py's web form (saveEdit) still closes
                    # before the POST and drops it.
                    STATE.edit_target = target
                    input_buffer.text = raw_text
                    input_buffer.cursor_position = len(raw_text)
                    flash(f"edit failed: {e} · your edit is back in the box, Enter retries", 6.0)
            event.app.invalidate()
            await asyncio.to_thread(fetch_current)
            await asyncio.to_thread(fetch_today, True)
            if done_cmd:
                await asyncio.to_thread(fetch_points)
            if chain_item is not None and edit_ok:
                if _ask_armed() or input_buffer.text.strip():
                    # The user moved on (armed another edit, typed): don't
                    # clobber the ❯ box or steal their next Enter.
                    flash("edit saved; ⌥↵ /did skipped (you were typing): select the row, ⌥↵", 8.0)
                else:
                    _done_entry_row(event.app, chain_item, tags=chain_tags, day=edit_date)
            event.app.invalidate()

        event.app.create_background_task(_guarded(event.app, _apply_edit_and_refresh(), quiet=True))
        return

    text = input_buffer.text.strip()
    input_buffer.reset()
    if not text:
        # No typed command — if something is armed (Tab/arrow-selected
        # anywhere today: a past block's uncovered meeting, a real tracked
        # entry, an untracked gap, or the current/next block), Enter acts on
        # IT. Resolved synchronously (this handler runs to completion on the
        # event loop before the next 0.1s repaint can touch STATE), so
        # there's no window where visible_events/event_sel could change out
        # from under the lookup.
        sel = STATE.event_sel
        item = next((it for it in STATE.visible_events if _sel_key(it) == sel), None) if sel else None
        if not item:
            return
        kind = item.get("kind") if isinstance(item, dict) else None
        if kind in ("entry", "current"):
            # Arm the edit target and hand the user editable text instead of
            # acting immediately — "loads the description into the input
            # line so you can retype it and re-submit" (user request
            # 2026-07-17). The NEXT Enter (top of this handler) applies it.
            # The pinned current-timer row (kind == "current") shares this
            # path verbatim as of 2026-08-09 — "hitting enter to edit it is
            # more natural than enter to stop" — render_all() gives that
            # item the same entry_ids/start_dt/project_id shape as a real
            # "entry" row so _entry_edit_prefill works unchanged. Stop moved
            # to ^S, already a global unconditional stop, so no new binding
            # was needed. ⌥↵/swipe-right on this row still runs /done — that
            # stays distinct from a plain "entry" row's ⌥↵ (which refuses on
            # a running entry).
            STATE.event_sel = None
            shown = _edit_shown_points(item)
            STATE.edit_target = {"ids": item["entry_ids"], "date": item["start_dt"].date(),
                                 "start_dt": item["start_dt"],
                                 "contiguous": item.get("contiguous", True)}
            if shown is not None:
                STATE.edit_target.update(shown_pts=shown, row=item)
            prefill = _entry_edit_prefill(item)
            if _EDIT_TAG_RE.search(prefill):
                STATE.edit_target["prefill_tags"] = _EDIT_TAG_RE.findall(prefill)
            input_buffer.text = _prefill_with_points(prefill, shown)
            input_buffer.cursor_position = len(input_buffer.text)
            return
        if kind == "empty":
            # Prefill a ready-made time-range and let the ORDINARY typed-
            # command path create it on the next Enter — no new backend.
            STATE.event_sel = None
            input_buffer.text = _empty_gap_prefill(item)
            input_buffer.cursor_position = len(input_buffer.text)
            return
        # Anything else is a raw gcal event dict (kind absent). Enter loads it
        # for editing, like every other row; ⌥↵ is what runs it (JM
        # 2026-11-05). A later Enter or ⌥↵ takes the typed path, which adds
        # the viewed day itself.
        STATE.event_sel = None
        now = view_now()
        input_buffer.text = (_event_to_did_command(item) if item["end_dt"] <= now
                             else _event_to_tg_command(item, now))
        input_buffer.cursor_position = len(input_buffer.text)
        return
    if _boot_grace_active():
        flash(f"ignored startup input: {text[:30]}", 4.0)
        return
    HIST.add(text)
    # A typed command leaves no row selected, so the next ↑ recalls it rather
    # than moving a cursor parked on some earlier row.
    STATE.event_sel = None
    STATE.sel_heal = None

    # /ate (JM 2026-11-26): a food entry for hcbi, not a timer. Routed before
    # the project-code guard and the comma split below, both of which would
    # mangle "name, kcal, protein (groups)". On a past-day view it lands on
    # that day's row.
    ate = janus_ate.parse(text)
    if ate:
        viewed = view_now().date()
        ate_date = f"{viewed.month}/{viewed.day}" if STATE.day_offset else None
        need = janus_ate.missing(ate)
        flash(f"$ /ate {ate['name']}" + (f" · estimating {'/'.join(need)}…" if need else ""), 60.0)
        event.app.invalidate()

        async def _ate_run():
            flash(await asyncio.to_thread(janus_ate.run_ate, ate, ate_date), 8.0)
            event.app.invalidate()

        event.app.create_background_task(_guarded(event.app, _ate_run(), quiet=True))
        return

    # /s: the prayer counter (salat-fast.py). Today's row only -- the script
    # has no date argument -- so a past-day view refuses rather than miscredit.
    s_count = parse_s_command(text)
    if s_count is not None:
        if STATE.day_offset:
            flash("/s counts today's prayers — go back to today first", 5.0)
            return

        async def _s_run():
            flash(await asyncio.to_thread(run_salat_fast, s_count), 6.0)
            event.app.invalidate()
            _request_refresh(event.app, "habits")

        _enqueue_work(event.app, "/s" + (f" {s_count}" if s_count else ""), _s_run)
        return

    # /out /caf /hiit: one hcbi cell each (tools/ate scripts). A past-day view
    # writes that day's row; a typed date phrase there is refused, not guessed.
    value_cmd = parse_value_command(text)
    if value_cmd is not None:
        v_name, v_arg = value_cmd
        v_arg = value_arg_for_day(v_arg, view_now().date() if STATE.day_offset else None)
        if v_arg is None:
            flash(f"/{v_name}: in a past-day view type just the number", 5.0)
            return

        async def _value_run():
            flash(await asyncio.to_thread(run_value_cmd, v_name, v_arg), 6.0)
            event.app.invalidate()
            _request_refresh(event.app, "habits")

        _enqueue_work(event.app, f"/{v_name} {v_arg}", _value_run)
        return

    # /<skill> (JM 2026-12-07, "/-1l from the text box"): an installed Claude
    # skill opens a session in a new tmux window instead of becoming a timer
    # named "/-1l"; the ones in janus_skill.HEADLESS (/-1t, /-1l, /auton156)
    # run on Ix with no window. After /ate and /s, which janus answers itself.
    skill = janus_skill.parse(text)
    if skill:
        # Past-day view: a day-aware skill (/-1t, /-1l) runs on the day shown,
        # not today.
        skill = (skill[0], janus_skill.with_day(
            skill[0], skill[1], view_now().date() if STATE.day_offset else None))
        flash(f"$ /{skill[0]} → " + ("starting on ix…" if skill[0] in janus_skill.HEADLESS
                                     else "opening a Claude session…"), 6.0)
        event.app.invalidate()

        async def _skill_run():
            flash(await asyncio.to_thread(janus_skill.launch, *skill), 6.0)
            event.app.invalidate()

        event.app.create_background_task(_guarded(event.app, _skill_run(), quiet=True))
        return

    # Project-code typo guard (2026-10-17: "@9" cost a Toggl 400 and a
    # retry, "@m5x" went through with no project at all). A near miss is
    # corrected in place and shown in the flash; a code nothing matches is
    # guessed from the description or dropped (2026-11-12), never a reject.
    # `set SHEET!COL VALUE [M/D]` (2026-11-29): a hand edit to a Neon cell,
    # through the daemon so the ledger has it (lib/neon_hand_edit.py; mobile's
    # /api/run takes the same text). In a past-day view it lands on that day.
    edit = neon_hand_edit.parse(text, view_now().date())
    if edit is not None:
        if edit.get("error"):
            flash(edit["error"], 6.0)
            input_buffer.text = text
            input_buffer.cursor_position = len(text)
            return
        label = f"set {edit['sheet']}!{edit['col']} {edit['shown']} ({edit['date']})"

        async def _hand_edit():
            r = await asyncio.to_thread(neon_hand_edit.apply, edit)
            flash(r.get("msg") or r.get("error") or "", 8.0)
            event.app.invalidate()
            _request_refresh(event.app, "points", "habits")

        _enqueue_work(event.app, label, _hand_edit)
        return
    text, code_fixes, bad_codes = _fix_project_codes(text)
    if bad_codes:  # unreachable with a code table; kept as a guard
        flash(f"unknown project @{bad_codes[0]} — not run; fix it and ⏎", 6.0)
        input_buffer.text = text
        input_buffer.cursor_position = len(text)
        return
    fix_note = _fix_note(code_fixes)

    d_cmd = parse_d_command(text)
    if d_cmd:
        if STATE.day_offset:  # any past-day view
            flash("/d starts work now — go back to today first", 5.0)
            return
        content, timer = d_cmd
        _optimistic_start(" ".join(w for w in timer.split() if not w.startswith("@")), raw=timer)
        flash(f"$ /d {content}{fix_note}")
        event.app.invalidate()

        async def _d_run():
            todo, tg = await asyncio.gather(asyncio.to_thread(create_todo_task, content),
                                            asyncio.to_thread(run_tg_fast, timer))
            flash(f"{todo} | {tg}", 6.0)
            event.app.invalidate()
            await _confirm_after_tg(event.app)

        event.app.create_background_task(_d_run())
        return

    # Comma splits multiple /tg calls (2026-08-05 user request) — mirrors
    # /did's own comma/semicolon split convention. Each part gets the SAME
    # day-offset resolution (viewed-day --date append / live-command
    # rejection) a lone command would; a rejected part is flashed and
    # dropped, it doesn't abort the rest. Parts run SEQUENTIALLY (one
    # tg-fast.py call at a time, not concurrently) — the same serial-not-
    # parallel choice made everywhere else timer commands batch, so this
    # doesn't reintroduce the class of race this session already spent real
    # effort closing elsewhere (d357/dtd/-1n ritual stamps): concurrent
    # Toggl calls racing to trim/split each other's entries.
    parts = [p.strip() for p in text.split(",") if p.strip()] or [text]
    parts = [_ride_bonus_note(p) for p in parts]

    def _has_completed_range(part: str) -> bool:
        """True if `part` types an explicit HH:MM-HH:MM / HHMM-HHMM completed
        range, as opposed to a live-start command (bare description, or a
        backdated "HHMM desc" start with no end yet). Shared by the
        day-offset --date routing and the did-vs-tg points routing below —
        both care about the same "is this a completed interval" question."""
        return bool(re.search(r"(?:^|\s)\d{1,4}(?::\d{2})?\s*-\s*\d{1,4}(?::\d{2})?(?=\s|$)",
                              re.sub(r"\s@\S+\s*$", "", part)))

    def _has_bonus_points(part: str) -> bool:
        """True if `part` carries a bare `+N` bonus-points token (e.g.
        "+10 @i9 read COD deck") — did-fast's own immediate-grant/posthoc
        syntax (user request 2026-09-15): no timer, no completed range,
        just "credit N points to this domain for this thing, right now".
        Distinct from a completed-range `[N]` annotation below."""
        # Inlined rather than calling the module-level _is_points_log_cmd:
        # the comma-multi tests exec this nested function in isolation.
        return bool(re.match(r"^[+-]\d+(?=\s|$)", part.strip())
                    or re.search(r"(?:^|\s)\+\d+\b", part))

    def _resolve_part(part: str) -> tuple[str, bool] | None:
        """Returns (resolved_command, use_did) or None to drop the part
        (rejected while viewing a past day). use_did routes a completed
        range carrying an explicit [N] points annotation through did-fast
        instead of tg-fast (user request 2026-08-20): tg-fast has no concept
        of points at all, so a typed "1815-1843 desc [30]" previously
        created a Toggl entry whose description literally contained the
        text "[30]" and silently credited nothing to 0分. did-fast's own
        Step 5.5 already creates the identical Toggl entry AND writes the
        points in one call — mirrors _convert_selected_event's existing
        is_past → did-fast routing for calendar-event conversion, just for
        the plain typed-command path instead. A bare backdated start
        ("1823 desc [30]", no completed end) is deliberately excluded — the
        activity isn't done yet, so crediting points immediately would be
        premature; that still goes through tg-fast exactly as before.

        A bare `+N` bonus token (user request 2026-09-15) ALWAYS routes to
        did-fast regardless of whether a range is present: unlike [N] on an
        in-progress backdated start, +N is did-fast's own no-timer immediate-
        grant syntax (Step 0.4's "variable task" path handles zero time_range
        fine), so there's no "not done yet" case to exclude — tg-fast has no
        concept of it at all and would otherwise start a live timer literally
        named "+10 @i9 read COD deck"."""
        has_range = _has_completed_range(part)
        has_bonus = _has_bonus_points(part)
        force = getattr(STATE, "force_did", False)
        use_did = has_bonus or (has_range and (force or bool(re.search(r"\[-?\d+\]", part))))
        use_did = use_did or _is_direct_0n_write(part)
        if force and not use_did:
            flash(f"⌥↵ /did needs a HHMM-HHMM range: {part}", 6.0)
            return None
        if use_did:
            # did-fast's TIME_RANGE_RE is strictly HHMM-HHMM; janus's own
            # grammar also accepts "600-607" and "9:07-9:30", so normalize.
            part = re.sub(r"(?<![\d:])(\d{1,2}):?(\d{2})\s*-\s*(\d{1,2}):?(\d{2})(?![\d:])",
                          lambda m: f"{m.group(1):0>2}{m.group(2)}-{m.group(3):0>2}{m.group(4)}",
                          part)
        if STATE.day_offset != 0:
            # Viewing another day: typed commands apply to THAT day (user
            # request 2026-07-27 — "tg calls go to yesterday if I'm viewing
            # yesterday"). Only completed HHMM-HHMM ranges (or a +N bonus
            # grant, which needs no range at all) can land on a past day;
            # live-timer actions (stop/current/del) still act on now, and
            # anything else would silently start a timer TODAY, so warn
            # instead of running.
            viewed = view_now().date()
            low = part.lower()
            live_ok = low in ("stop", "today", "current") or low.startswith(("del ", "--resolve "))
            if not (has_range or use_did or live_ok) and _is_loggable_on_past_day(part):
                use_did = True  # credit the viewed day (2026-09-28; see _is_loggable_on_past_day)
            if has_range or use_did:
                # did-fast and tg-fast take the target date in different
                # shapes — did-fast reads a trailing "M/D" token, tg-fast a
                # "--date YYYY-MM-DD" flag.
                part = (f"{part} {viewed.month}/{viewed.day}" if use_did
                        else f"{part} --date {viewed.isoformat()}")
            elif not live_ok:
                flash(f"viewing {viewed:%-m/%-d} — use '<desc> HHMM-HHMM' to log that day "
                      "(start/stop act on today)", 6.0)
                return None
        return part, use_did

    resolved_pairs = [r for r in (_resolve_part(p) for p in parts) if r is not None]
    if not resolved_pairs:
        return
    resolved = [c for c, _ in resolved_pairs]
    labels = [f"{'did' if d else 'tg'} {c}" for c, d in resolved_pairs]
    if fix_note:
        labels[-1] += fix_note
    flash(f"$ {' | '.join(labels)}" if len(labels) > 1 else f"$ {labels[0]}")

    async def _run_and_refresh():
        results = []
        kid_ids = []
        for cmd, is_did in resolved_pairs:
            runner = run_did_fast if is_did else run_tg_fast
            # tg-fast is told janus asks "which kid?" for an untagged 中文.
            out = await asyncio.to_thread(runner, cmd, *(() if is_did else (True,)))
            kid_ids += janus_done.ZHONGWEN_MARK_RE.findall(out)
            results.append(janus_done.ZHONGWEN_MARK_RE.sub("", out))
            if is_did and _LAST_AGENT_NEEDED:
                _file_intent_alert(cmd, _LAST_AGENT_NEEDED)
            event.app.invalidate()
        flash(" | ".join(results) if len(results) > 1 else results[0], 6.0)
        _ask_zhongwen_kid(kid_ids)
        event.app.invalidate()
        if any(d for _, d in resolved_pairs):
            # did-fast's own Excel write + Toggl create has already landed
            # by the time the subprocess returns (mirrors
            # _convert_selected_event's is_past refresh) — no propagation-lag
            # poll needed for those parts, just a forced re-read of both.
            await _refresh_parallel((fetch_today, True), fetch_points)
            event.app.invalidate()
        if any(not d for _, d in resolved_pairs):
            # At least one part went through tg-fast, which still has
            # Toggl's own propagation lag to confirm through.
            await _confirm_after_tg(event.app)

    # Optimistic timer row for a plain switch/stop typed as the LAST part
    # (the one that leaves the timer running): a bare description becomes the
    # new running timer at once; ranges/backdates (digits) wait for Toggl.
    last_cmd, last_did = resolved_pairs[-1]
    if not last_did:
        bare = last_cmd.strip()
        if bare.lower() == "stop":
            _optimistic_stop()
        elif not re.search(r"\d{3,4}", bare):
            desc = " ".join(w for w in bare.split()
                            if not w.startswith("@") and not re.fullmatch(r"[+\[(]\d+[\])]?", w))
            if desc:
                # dtd: spinner + 🧮 on this card now, the old card loses its 🧮
                # (clears the old hint when the name matches no dtd task).
                tid = mark_dtd_started(desc)
                if tid and re.fullmatch(r"[A-Za-z0-9]{10,}", tid):
                    # The timer is FOR that card: tg-fast --task links the
                    # entry (agent_claims.link_timer -> task-entries, 2026-12-06).
                    resolved_pairs[-1] = (f"{last_cmd} --task {tid}", last_did)
                _optimistic_start(desc, raw=bare)
        event.app.invalidate()
    event.app.create_background_task(_guarded(event.app, _run_and_refresh(), quiet=False))


_DF_TAGS_MOD = None  # lazy did-fast module, habit-name lookups only


def _df_tags_mod():
    global _DF_TAGS_MOD
    if _DF_TAGS_MOD is None:
        import importlib.util as _ilu
        _spec = _ilu.spec_from_file_location("df_tags", DID_FAST)
        _mod = _ilu.module_from_spec(_spec)
        sys.modules["df_tags"] = _mod
        _spec.loader.exec_module(_mod)
        _DF_TAGS_MOD = _mod
    return _DF_TAGS_MOD


def _habit_tags(tags: list) -> list:
    """Subset of a Toggl entry's tags that name known habits (0n/1n+ headers
    or aliases). Mirrors tools/janus/mobile.py habit_tags — meta tags (-3, 2,
    project codes…) resolve to nothing. Best-effort: failures return []."""
    if not tags:
        return []
    try:
        df = _df_tags_mod()
        h = df.load_headers()
        known = {df.header_normalize(k)
                 for k in list(h.get("0n", {})) + list(h.get("1n", {}))}
        known |= {df.header_normalize(a) for a in df.ONENEON_ALIASES}
        return [t for t in tags if df.header_normalize(str(t)) in known]
    except Exception:
        return []


def _calendar_fallback_code(desc: str, start: dt.datetime, end: dt.datetime) -> str:
    """Last-resort project code for a tracked Toggl entry whose OWN
    project_id doesn't resolve to anything (missing/stale — the same class
    of gap toggl_project_code's literal-title fallback exists for, just for
    entries whose title doesn't happen to contain "m5x2" literally): if a
    calendar event with the same title overlaps this entry's time range,
    borrow ITS resolved code. The entry usually mirrors a meeting Janus
    already colored correctly on screen via that meeting's calendar (e.g.
    "IM|JM 1|1" lives on "m5x2 Cal" — CALENDAR_PROJECT_MAP resolves that to
    m5x2 via gcal_project_code), so granting its points shouldn't need to
    re-derive that from scratch and fail with "needs domain disambiguation"
    when it's already known (user report 2026-08-16)."""
    desc_l = desc.strip().lower()
    for ev in STATE.events:
        if (ev.get("title") or "").strip().lower() != desc_l:
            continue
        ev_start, ev_end = ev.get("start_dt"), ev.get("end_dt")
        if ev_start is None or ev_end is None or ev_start >= end or ev_end <= start:
            continue
        code = gcal_project_code(ev)
        if code:
            return code
    return ""


@kb.add("escape", "enter")  # opt/alt+enter
def _(event):
    """opt+enter on a selected TRACKED entry: run /did for it — grant its
    points and close the matching Todoist task (plain Enter on the same row
    arms an edit instead). Pre-checked against completed-today.json: if the
    points were already recorded today, say so and DON'T re-run — did-fast
    has no double-append guard for 0分, so a second run would double-award
    (user request 2026-07-27). On a past-day view there's no completion
    record to check, so it runs unconditionally (that's the backfill case)."""
    if (input_buffer.text.strip() and STATE.edit_target is not None
            and STATE.done_target is None and STATE.split_target is None
            and STATE.points_edit_target is None):
        # ⌥↵ on an armed edit (Enter on a row prefilled the ❯ box) = apply
        # the edit, then /did the rewritten row. It used to fall through to
        # the selection path, which arming the edit had cleared, and flash
        # "nothing selected" (user report 2026-12-06).
        STATE.did_after_edit = True
        try:
            _on_enter(event)
        finally:
            STATE.did_after_edit = False
        return
    if (input_buffer.text.strip() and STATE.done_target is None
            and STATE.split_target is None and STATE.edit_target is None
            and STATE.points_edit_target is None):
        # ⌥↵ on a just-TYPED command = Enter + /did in one gesture: the
        # completed range lands in Toggl AND its points are granted via
        # did-fast (user request 2026-10-12; it used to flash "select a
        # tracked entry first" and drop the text).
        STATE.force_did = True
        try:
            _on_enter(event)
        finally:
            STATE.force_did = False
        return
    JE.emit("action", "done_sel", _sel_ids(), "")
    sel = STATE.event_sel
    item = next((it for it in STATE.visible_events if _sel_key(it) == sel), None) if sel else None
    if item is None and STATE.recording is None:
        # 8 of the 12 ⌥↵ presses in the 10-11..10-17 event log had nothing
        # selected and silently did nothing (2026-10-17). Say so, and say
        # what the gesture wants.
        hint = "⌥↵ on the ▶ row = /done" if STATE.current else "type `HHMM-HHMM desc` then ⌥↵"
        flash(f"nothing selected — Tab/click a row first, or {hint}", 5.0)
        return
    if STATE.recording is not None:
        # ⌥↵ while a d357 recording is live = "the meeting is over" (user
        # request 2026-08-02): stop the recording, finalize the notes, and
        # record the meeting's points. If the selection is the recorded
        # meeting itself (its entry or its event) — or nothing is selected —
        # that IS the whole gesture; otherwise fall through and also handle
        # the selected item normally (both run serially on the work queue).
        rec_desc = STATE.recording["desc"].strip().lower()
        sel_desc = ""
        if isinstance(item, dict):
            sel_desc = (item.get("raw_desc") or item.get("title") or "").strip().lower()
        _enqueue_work(event.app, f"finalize {STATE.recording['desc']}",
                      lambda: _finalize_recording(event.app),
                      key=f"finalize:{rec_desc}")
        if item is None or sel_desc == rec_desc:
            return
    if isinstance(item, dict) and item.get("kind") is None and item.get("end_dt"):
        # A raw calendar event: ⌥↵ = "did this meeting" (an ended event
        # did-fasts: Toggl entry + points in one shot; a live one starts a
        # backdated timer and its d357 recording). One gesture for
        # "give me credit" whether the row is an entry or a meeting
        # (user request 2026-07-29).
        _convert_selected_event(item, event.app)
        return
    if isinstance(item, dict) and item.get("kind") == "current":
        # ⌥↵ on the pinned current-timer row = /done: stop it AND grant its
        # points in one shot (user request 2026-08-08). The STATE.recording
        # branch above already handled (and returned for) the case where
        # this exact entry IS the one being recorded — reaching here means
        # either no recording is live, or it's for some other entry, so
        # _run_current_timer_done's own recording check is just a second,
        # harmless line of defense, not the primary path.
        _run_current_timer_done(event.app)
        return
    _done_entry_row(event.app, item)


def _done_entry_row(app, item, tags: list | None = None, day: dt.date | None = None) -> None:
    """⌥↵ /did on one tracked entry row (selected row, or the row an armed
    edit just rewrote: then `tags` and `day` come from the edit itself, not
    a possibly stale fetch)."""
    if not (isinstance(item, dict) and item.get("kind") == "entry"):
        flash("opt+enter: select a tracked entry first", 3.0)
        return
    if item.get("running"):
        # The running entry, selected via its ordinary block-card row rather
        # than the pinned "current" row above -- same underlying live timer
        # (Toggl only ever has one), so it gets the same one-shot stop+grant
        # as that row's ⌥↵ instead of refusing and telling the user to stop
        # it manually first (user report 2026-09-14: "it says I need to stop
        # rather than stopping it and recording for me").
        _run_current_timer_done(app)
        return
    if not item.get("dur_min"):
        flash("no duration on this row", 3.0)
        return
    desc = item["raw_desc"]
    start = item["start_dt"]
    end = start + dt.timedelta(minutes=item["dur_min"])
    cut = stale_cuts.blocked(item.get("guard_ids") or item.get("entry_ids"), end)
    if cut is not None:
        # A forgotten timer auto-sleep ended at 22:00: the minutes are not
        # a session (lib/stale_cuts.py). Retime the row, then ⌥↵.
        flash(stale_cuts.message(desc, cut) + " (Enter edits the row)", 10.0)
        return
    code = toggl_project_code(item.get("project_id"), desc)
    if not code:
        code = _calendar_fallback_code(desc, start, end)
    if day is None:
        date_sfx = f" {start.month}/{start.day}" if STATE.day_offset != 0 else ""
    else:  # pinned by the caller: the view may have moved since (⌥↵ edit chain)
        date_sfx = f" {start.month}/{start.day}" if day != dt.datetime.now(_tz()).date() else ""
    # The name is sanitised here, not the finished command: the ", tag N"
    # items appended below are separators janus means (bug 2026-12-15).
    cmd = f"{_safe_event_title(desc)} {start:%H%M}-{end:%H%M}"
    if code:
        cmd += f" @{code}"
    speedy = _speedy_meeting_tag(desc, start, end)  # 25m meeting → [30] (2026-10-22)
    cmd += speedy
    # Habit TAGS on the Toggl entry (其他人, 冥想, …) ride along as extra
    # comma-separated /did items so both ledgers get the minutes (user
    # request 2026-07-27: a run tagged 其他人 credits hcbp points AND 其他人
    # minutes). Meta tags that aren't habit names are filtered out.
    entry_tags: list = []
    for _e in STATE.entries:
        if _e.get("id") in (item.get("entry_ids") or []):
            entry_tags = _e.get("tags") or []
            break
    if tags is not None:
        entry_tags = list(tags)
    # did-fast recreates the entry from this command (its range trim), so
    # the entry's own single-word tags ride as #tag tokens or they are lost
    # (2026-11-01; same as mobile.py's _tag_tokens).
    cmd += "".join(f" #{_t}" for _t in entry_tags if re.match(r"^(?:-?\w+|😈)$", str(_t)))
    # xk87 + kid tag → "@xk20": minutes to the kid's 0n column, no points
    # prompt, and the tag is not logged again as a habit (2026-11-05).
    kid, sec_tags = janus_done.kid_route(code, entry_tags, desc)
    if kid and kid != code:
        cmd = cmd.replace(f" @{code}", f" @{kid}", 1) if code else cmd + f" @{kid}"
        code = kid
    head = cmd  # the entry's own item, before the habit-tag items
    suffix = date_sfx
    # the tags this log pays, recorded against the entry; a tag naming the
    # entry's own project pays nothing more (did-fast's domain-tag rule, 2026-12-26)
    paid_tags = [t for t in _habit_tags(sec_tags) if t != code]
    for _t in paid_tags:
        suffix += f", {_t} {janus_done.secondary_minutes(_t, item['dur_min'], code)}{date_sfx}"
    cmd += suffix
    # Idempotency is keyed on the exact command (desc + time range), not the
    # bare desc — a repeatable shortcode (hiit, xk22, …) legitimately recurs
    # several times a day, and each occurrence has its own distinct HHMM-HHMM
    # range, so only a literal re-press of THIS row collides here (user
    # report 2026-08-10: desc-only matching refused a second real hiit
    # session and a second xk22 kid-time block as "already recorded").
    # Past-day views are guarded too (2026-09-28): the command already
    # carries the viewed M/D, so the key is distinct per day.
    if _cmd_done_today(cmd):
        flash(_already_recorded_msg(cmd, desc, item.get("dur_min") or 0,
                                    item.get("entry_ids")), 6.0)
        return
    # _cmd_done_today is this host's own memory: the entry's record also
    # covers a log from dtd, mobile or the other machine. A task closed with
    # no entry yet is this row's points too, even before a fetch linked it.
    if item.get("entry_ids"):
        entry_points.claim(item["entry_ids"][0], desc, start.date())
    if _entry_logged(start.date(), item.get("entry_ids") or []):
        rec = _recorded_entry_pts(start.date(), item.get("entry_ids") or [])
        # Tags added since the log are still owed (bug 2026-12-19: Tennis,
        # logged bare, then tagged #xk88 #其他人, was refused whole).
        ids = item.get("entry_ids") or []
        owed, known = _owed_tags(start.date(), ids, paid_tags)
        arm = (tuple(str(i) for i in ids), tuple(owed))
        if owed and (known or (_TAG_CATCHUP_ARMED.get("key") == arm
                               and time.monotonic() - _TAG_CATCHUP_ARMED.get("at", 0) < 15)):
            _TAG_CATCHUP_ARMED.clear()
            _run_tag_catchup(app, owed, item["dur_min"], code, date_sfx, ids, start.date())
            return
        if owed:
            # No record of what this row's log paid (logged before the record
            # existed, or by another client): say so, pay on a second press.
            _TAG_CATCHUP_ARMED.update(key=arm, at=time.monotonic())
            flash(f"already logged [{rec}]; {', '.join(owed)} not on record: ⌥↵ again to credit", 8.0)
            return
        flash(f"already logged [{rec}]: not re-running", 6.0)
        return
    # The cursor stays on the row (JM 2026-12-07) and follows it through
    # did-fast's delete+recreate; the prompts below still drop it so Esc
    # cancels the prompt, not just the selection.
    _arm_sel_heal(start, desc)
    # Same three paths as the running timer's /done (JM 2026-10-28): a task
    # with [N] or a time-based habit/category goes straight to did-fast; a
    # task already crossed off adds nothing; anything else asks instead of
    # silently crediting the minutes at 1x.
    path = "task" if speedy else _done_points_path(desc)
    if kid and path in ("ask", "credited"):
        path = "time"
    if janus_done.needs_kid(desc, code, entry_tags):
        STATE.done_target = {"desc": desc, "start_dt": start, "end_dt": end,
                             "code": code, "suffix": suffix, "row_key": cmd, "head": head,
                             "entry_ids": item.get("entry_ids") or [], "kid_ask": True,
                             "tags": paid_tags}
        STATE.event_sel = None
        input_buffer.text = ""
        ask(f'"{desc}" ({item["dur_min"]}m): {janus_done.KID_PROMPT}')
        return
    if path == "credited":
        _mark_cmd_done_today(cmd)
        flash(f'"{desc}" already crossed off today — no extra 分 for the entry', 6.0)
        return
    if path == "ask" and _matches_calendar_event(desc, start, end):
        _done_with_answer(app, {"desc": desc, "start_dt": start, "end_dt": end,
                                      "code": code, "suffix": suffix, "row_key": cmd,
                                      "entry_ids": item.get("entry_ids") or [], "tags": paid_tags},
                          MEETING_RATE)
        return
    if path == "ask":
        STATE.done_target = {"desc": desc, "start_dt": start, "end_dt": end,
                             "code": code, "suffix": suffix, "row_key": cmd,
                             "entry_ids": item.get("entry_ids") or [], "tags": paid_tags}
        STATE.event_sel = None
        input_buffer.text = ""
        ask(f'points for "{desc}" ({item["dur_min"]}m)? total (40) or rate (.5/m), ⏎ = 0')
        return
    _run_row_did(app, cmd, cmd, entry_ids=item.get("entry_ids") or [],
                 day=start.date(), paid_tags=paid_tags)


def _did_may_have_credited(res: str, data: dict | None) -> bool:
    """Whether a row's retry could double-credit. A crash or refusal credited
    nothing, so it must stay retryable (bug 2026-11-05: a did-fast crash left
    xk88 "already recorded" with no 分); a timeout may have landed."""
    if data is None:
        return res.startswith("err: did-fast timed out")
    return not janus_done.refusal(data)


def _already_recorded_msg(cmd: str, desc: str, dur_min: int, entry_ids) -> str:
    recorded, pts = _row_points(desc, dur_min, entry_ids)
    if recorded:
        return f"already recorded [{pts}]: {cmd}, not re-running"
    return f"already ran, no 分 on record: {cmd}, not re-running"


# Tags the day-close sweeps pay on their own (tools/0t/kid_time.py pays a kid
# tag on any project, weekly_time.py these 1n+ tags) while marking the entry
# logged: never offered on a row that has no tag record.
_SWEPT_TAGS = {"xk20", "xk22", "xk26", "relax", "放松", "业写"}
_TAG_CATCHUP_ARMED: dict = {}


def _owed_tags(day: dt.date, entry_ids, tags: list) -> tuple[list, bool]:
    """(habit tags on a logged row that were not paid with it, whether that
    is on record). Without a record the swept tags are left out."""
    recs = entry_points.tags_for_day(day)
    held = [recs[str(i)] for i in (entry_ids or []) if str(i) in recs]
    if held:
        paid = set().union(*held)
        return [t for t in tags if str(t) not in paid], True
    return [t for t in tags if str(t).lower() not in _SWEPT_TAGS], False


def _tags_credited(tags: list, data: dict | None) -> list:
    """The tags did-fast actually took. One it handed back as agent_needed
    ("xk88 54": no route), refused or skipped stays owed (2026-12-19: a bare
    xk88 item is not routed, and recording it as paid would hide that).
    data None (a timeout) counts them all: it may have landed."""
    if data is None:
        return list(tags)
    lost = [str(a.get("name") or "") for a in data.get("agent_needed") or []]
    lost += [str(r.get("name") or "") for r in data.get("results") or []
             if r.get("step") in ("refused", "skipped", "needs_agent")]
    return [t for t in tags if not any(n == str(t) or n.startswith(f"{t} ") for n in lost)]


def _run_tag_catchup(app, tags: list, minutes: int, code: str | None, date_sfx: str,
                     entry_ids, day: dt.date) -> None:
    """did-fast only the habit-tag items a logged row still owes: no entry
    item and no range, so the Toggl entry is left alone and its own 分 are
    not paid again. --no-stop: a bare item must not stop a running timer of
    the same name."""
    cmd = ", ".join(f"{t} {janus_done.secondary_minutes(t, minutes, code)}{date_sfx}" for t in tags)
    key = f"tags {'/'.join(str(i) for i in entry_ids or [])}: {cmd}"

    async def _run():
        flash(f"$ did {cmd}")
        app.invalidate()
        res, data = await asyncio.to_thread(run_did_fast_data, cmd, _did_flags() + ("--no-stop",),
                                            janus_done.task_for_entries(entry_ids))
        eid = (entry_ids or [None])[0]
        took = _tags_credited(tags, data)
        if _did_may_have_credited(res, data) and eid is not None and took:
            # Recorded on a timeout too: it may have landed, and a rerun would pay twice.
            entry_points.record_tags(day, eid, took, "janus")
        if data and eid is not None and not res.startswith("err") \
                and not janus_done.refusal(data) and not janus_done.write_failures(data):
            by_name = {str(r.get("name") or "").lower(): r for r in data.get("results") or []}
            for t in took:
                pts = janus_done.did_points(by_name[str(t).lower()]) if str(t).lower() in by_name else 0
                if pts:
                    entry_points.record_part(day, eid, f"tag:{t}", pts, "janus")
        left = [t for t in tags if t not in took]
        flash(res + (f" · not credited: {', '.join(left)} (did-fast has no route for it)" if left else ""), 8.0)
        app.invalidate()
        _request_refresh(app, "today", "points")

    _enqueue_work(app, f"did {cmd}", _run, key=key)


def _run_row_did(app, cmd: str, key: str, flags: tuple[str, ...] | None = None,
                 entry_ids=None, day: dt.date | None = None,
                 paid_tags: list | None = None) -> None:
    """did-fast a FINISHED entry row (no timer to stop) and refresh. `key`
    is the row's idempotency command (its points-less form when the points
    were asked for), marked done once did-fast has run. `flags` replaces
    the view's default did-fast flags (callers include _did_flags()). The
    points land in _entry_pts under `day`, keyed by the Toggl ids did-fast
    recreated (else the row's own `entry_ids`), so the row shows them."""
    async def _run_did_and_refresh():
        flash(f"$ did {cmd}")
        app.invalidate()
        res, data = await asyncio.to_thread(run_did_fast_data, cmd, flags,
                                            janus_done.task_for_entries(entry_ids))
        if _did_may_have_credited(res, data):
            _mark_cmd_done_today(key)
        by_id: dict = {}
        # No local 分 record when a sheet write failed: did-fast itself skips
        # _record_entry_points then, and the row would otherwise show [100]
        # for points that never landed (2026-11-12).
        if day is not None and data and not res.startswith("err") \
                and not janus_done.refusal(data) and not janus_done.write_failures(data):
            by_id = janus_done.entry_points_by_id(data, entry_ids or [])
            _entry_pts_add(day, by_id)
            # did-fast replaced the row's entry: its split parts follow.
            entry_points.move_parts(day, entry_ids or [], next(iter(by_id), None), "janus")
        # The habit tags this log paid, under every id the row now has, so a
        # tag added later can be paid once (None = this caller does not know).
        if paid_tags is not None and day is not None and _did_may_have_credited(res, data):
            for _i in (list(by_id) or [str(i) for i in entry_ids or []]):
                entry_points.record_tags(day, _i, _tags_credited(paid_tags, data), "janus")
        flash(res, 8.0)
        app.invalidate()
        _request_refresh(app, "today", "points")

    _enqueue_work(app, f"did {cmd}", _run_did_and_refresh, key=key)


_entry_block = janus_done.entry_block
_points_adjust_cmd = janus_done.adjust_cmd  # shared with mobile.py (web + iOS)


@kb.add("c-g")
def _(event):
    """^G on a logged row: "these points were wrong" (JM 2026-10-28). Prefills
    the row's current 分; Enter appends the difference to its domain via a
    did-fast 分 log, in the block the entry happened in."""
    sel = STATE.event_sel
    item = next((it for it in STATE.visible_events if _sel_key(it) == sel), None) if sel else None
    if not (isinstance(item, dict) and item.get("kind") == "entry"):
        flash("^G: select a logged time entry first", 3.0)
        return
    if item.get("running"):
        flash("^G: stop + log it first (⌥↵), then fix its points", 4.0)
        return
    desc, dur = item.get("raw_desc") or "", item.get("dur_min") or 0
    ids = item.get("entry_ids") or []
    recorded, cur = _row_points(desc, dur, ids)
    # A past-day row janus never logged has no total to correct: type the
    # change instead (delta mode).
    delta_mode = STATE.day_offset != 0 and not recorded
    if not recorded and not delta_mode:
        flash("^G: not logged yet — ⌥↵ logs it", 4.0)
        return
    code = toggl_project_code(item.get("project_id"), desc)
    if not code:
        flash("^G: entry has no project code — set one (Enter to edit) first", 4.0)
        return
    start = item["start_dt"]
    STATE.event_sel = None
    STATE.points_edit_target = {"desc": desc, "code": code, "ids": ids, "cur": cur,
                                "start_dt": start,
                                "end_dt": start + dt.timedelta(minutes=dur),
                                "minutes": dur, "past_day": STATE.day_offset != 0,
                                "delta_mode": delta_mode}
    input_buffer.text = "" if delta_mode else str(cur)
    input_buffer.cursor_position = len(input_buffer.text)
    ask(f'"{desc}" on a past day: type the change (+10 / -5), ⏎'
        if delta_mode else
        f'points for "{desc}": now {cur} — type the right total (or .5/m), ⏎')


@kb.add("c-o")
def _(event):
    """^O: open the block view (JM 2026-11-02) — the selected row's block,
    else the block now is in, every entry listed (see render_block_view);
    Esc goes back. ^O again inside the view jumps to the selected row's block
    (or stays put)."""
    sel = STATE.event_sel
    item = next((it for it in STATE.visible_events if _sel_key(it) == sel), None) if sel else None
    anchor = item.get("start_dt") if isinstance(item, dict) else None
    if anchor is None:
        if STATE.block_view is not None:
            return
        if STATE.day_offset != 0:
            flash("^O: select a row to open its block", 3.0)
            return
        anchor = view_now()
    _cancel_armed_edit_for_nav()
    STATE.block_view = _block_of(anchor)
    STATE.scroll_to_selection_until = time.monotonic() + 0.3
    flash(f"{STATE.block_view[0]} block — esc back", 3.0)


@kb.add("c-p")
def _(event):
    """Split the selected tracked entry in two at a chosen point — ^P to
    match dtd's split binding (user request 2026-07-28). Arms split_target
    and prefills the MIDPOINT HHMM in the input line; edit the digits and
    Enter cuts (first half keeps the entry id; second half is a fresh
    identical entry). v1 scope: single completed entries — a merged row has
    no single well-defined timeline and a running one has no end yet."""
    JE.emit("action", "split_arm", _sel_ids(), "")
    sel = STATE.event_sel
    item = next((it for it in STATE.visible_events if _sel_key(it) == sel), None) if sel else None
    if not (isinstance(item, dict) and item.get("kind") == "entry"):
        flash("^P split: select a tracked entry first", 3.0)
        return
    if item.get("running"):
        flash("can't split a running timer — stop it first", 4.0)
        return
    if len(item.get("entry_ids") or []) != 1 or not item.get("dur_min"):
        flash("can't split a merged multi-entry row", 4.0)
        return
    if item["dur_min"] < 2:
        flash("nothing to split — entry is under 2 minutes", 4.0)
        return
    ent = _find_entry(item["entry_ids"])
    start = item["start_dt"]
    end = start + dt.timedelta(minutes=item["dur_min"])
    mid = start + (end - start) / 2
    STATE.event_sel = None
    STATE.split_target = {
        "id": item["entry_ids"][0], "date": start.date(),
        "desc": item["raw_desc"], "project_id": item.get("project_id"),
        "tags": list((ent or {}).get("tags") or []),
        "start_dt": start, "end_dt": end,
    }
    input_buffer.text = f"{mid:%H%M}"
    input_buffer.cursor_position = len(input_buffer.text)
    flash(f"split {item['raw_desc']} ({start:%H%M}-{end:%H%M}) — edit the "
          "cut point, ⏎ to split", 8.0)


def _refund_auto_meeting(app, item: dict, ids) -> None:
    """^X on an entry tools/tg/meeting_autolog.py created (JM 2026-12-09:
    auto-log is opt-out, ^X is the opt-out): also reverse its points, by
    replaying the did-fast output journaled for it through undo-fast. Without
    this a skipped meeting would keep its 分 after the entry is gone."""
    st = item.get("start_dt")
    day = st.date() if st else view_now().date()
    rec = meeting_autolog_ledger.record_for_ids(day, ids)
    if not rec or not rec.get("journal") or rec.get("status") != "logged":
        return
    journal = rec["journal"]

    async def _refund():
        r = await asyncio.to_thread(
            subprocess.run, ["python3", UNDO_FAST, "--undo", journal],
            capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        ok = r.returncode == 0
        meeting_autolog_ledger.mark(day, rec["key"], status="deleted" if ok else "refund-failed")
        flash(f"↩ points reversed: {rec.get('pts', '?')}分" if ok
              else f"⚠ refund failed, fix by hand: {(r.stdout or r.stderr).strip()[-120:]}", 8.0)
        _request_refresh(app, "points")
        app.invalidate()

    _enqueue_work(app, f"refund {rec['key']}", _refund, key=f"refund {journal}")


def _select_after_delete(item, kinds=None) -> None:
    """Put the cursor on the row after the one ^X just removed, instead of
    dropping back to the command line (JM 2026-12-14: "after I delete an
    entry, I want the focus to go to the next time entry"). The next row of
    one of `kinds` (None = anything but an untracked gap), else the nearest
    one before it, else no selection."""
    items = STATE.visible_events

    def ok(it):
        if not isinstance(it, dict) or it is item:
            return False
        k = it.get("kind")
        return k in kinds if kinds else k != "empty"

    i = next((j for j, it in enumerate(items) if it is item), None)
    nxt = None
    if i is not None:
        nxt = next((it for it in items[i + 1:] if ok(it)), None) \
            or next((it for it in reversed(items[:i]) if ok(it)), None)
    STATE.event_sel = _sel_key(nxt) if nxt else None
    STATE.sel_heal = None
    if nxt:
        STATE.scroll_to_selection_until = time.monotonic() + 0.3


@kb.add("c-x")
def _(event):
    """^X on a selected calendar event: delete it — ctrl+x to match dtd's
    delete binding (user request 2026-07-30). Google-hosted events (m5x2 /
    m5c7 calendars) are deleted for real via the Calendar API; Outlook rows
    (Agency fetch or the read-only MSFT Slow Sync import) only get a local
    hide — "won't affect the calendar for outlook, but will for m5x2". The
    hide is written first either way, so the row vanishes immediately and a
    mirrored copy on the other source can't resurface it.

    Widened 2026-08-06 (user request: "I want ctrl+x to apply to toggl
    entries as well") — on a selected TRACKED entry, deletes it for real via
    the Toggl API instead. A running timer is refused (mirrors ^P split's
    existing guard on the same item kind): deleting your live timer out from
    under you is exactly the kind of accidental-Ctrl+X you don't get to
    undo. A merged multi-entry row (contiguous same-desc Toggl entries
    rendered as one line) deletes every constituent id — unlike split,
    there's no single-timeline ambiguity for a delete."""
    JE.emit("action", "delete", _sel_ids(), "")
    sel = STATE.event_sel
    item = next((it for it in STATE.visible_events if _sel_key(it) == sel), None) if sel else None
    if isinstance(item, dict) and item.get("kind") == "entry":
        if item.get("running"):
            flash("can't delete a running timer — stop it first", 4.0)
            return
        ids = item.get("entry_ids") or []
        if not ids:
            flash("^X delete: entry has no id", 3.0)
            return
        desc = item.get("raw_desc") or "entry"
        STATE.entries = [e for e in STATE.entries if e.get("id") not in ids]
        _select_after_delete(item, ("entry", "current"))
        flash(f"deleting {desc}…", 3.0)
        _refund_auto_meeting(event.app, item, ids)

        async def _delete_toggl_and_refresh():
            try:
                for eid in ids:
                    await asyncio.to_thread(toggl_api.delete_entry, eid)
                flash(f"deleted: {desc}", 6.0)
            except Exception as e:  # noqa: BLE001
                flash(f"toggl delete failed ({e}) — refreshing to resync", 8.0)
            await asyncio.to_thread(fetch_today, True)
            await asyncio.to_thread(fetch_current)
            event.app.invalidate()

        event.app.create_background_task(_guarded(event.app, _delete_toggl_and_refresh(), quiet=True))
        event.app.invalidate()
        return
    if not (isinstance(item, dict) and item.get("kind") is None and item.get("end_dt")):
        flash("^X delete: select a calendar event or tracked entry first", 3.0)
        return
    ev = item
    title = event_title(ev)
    _hide_event(ev)
    STATE.events = [e for e in STATE.events
                    if _hidden_event_key(e) != _hidden_event_key(ev)]
    _select_after_delete(ev)
    if _event_gcal_deletable(ev):
        flash(f"deleting {title}…", 3.0)

        async def _delete_and_refresh():
            try:
                await asyncio.to_thread(gcal_client.delete_event,
                                        ev["calendar_id"], ev["id"])
                flash(f"deleted from {ev.get('calendar')}: {title}", 6.0)
                await asyncio.to_thread(fetch_gcal, True)
            except Exception as e:
                flash(f"calendar delete failed ({e}) — hidden locally", 8.0)
            event.app.invalidate()

        event.app.create_background_task(_delete_and_refresh())
    else:
        flash(f"hidden in janus (Outlook calendar untouched): {title}", 6.0)
    event.app.invalidate()


@kb.add("c-q")
@kb.add("c-c")
def _(event):
    event.app.exit()


@kb.add("c-s")
def _(event):
    pend = STATE.done_target
    route = _stop_route(STATE.current, dt.datetime.now(_tz()), pend)
    if route == "stop" and pend is not None and not pend.get("row_key"):
        # ^S again on the timer's 分 question: drop the question, plain stop.
        STATE.done_target = None
        STATE.pending_ask = ""
        input_buffer.reset()
        JE.emit("action", "stop", (), "no 分 (^S on the points question)")
    elif route == "done":
        # A ≥20m i9 timer stopped plainly is exactly where 分 leaked all
        # week (2026-10-17): route the stop through /done so the points
        # get resolved or asked for. Same stop, one extra question at most.
        JE.emit("action", "stop", (), "→ done (long i9 timer)")
        _run_current_timer_done(event.app)
        return
    else:
        JE.emit("action", "stop", (), "")
    flash("stopping…")

    async def _stop():
        t0 = time.monotonic()
        res = await asyncio.to_thread(run_tg_fast, "stop")
        JE.emit("outcome", "stop", (), f"{time.monotonic() - t0:.1f}s {res}")
        flash(res)
        event.app.invalidate()
        await _confirm_after_tg(event.app)

    _optimistic_stop()
    event.app.invalidate()
    event.app.create_background_task(_stop())


@kb.add("c-r")
def _(event):
    JE.emit("action", "refresh", (), "")
    flash("refreshing…")

    async def _refresh():
        STATE.toggl_blocked_until = {"user": 0.0, "ws": 0.0}  # manual refresh clears any back-off
        await asyncio.to_thread(fetch_current, False)  # ^R: a deliberate live read
        await asyncio.to_thread(fetch_today, True)
        await asyncio.to_thread(fetch_gcal, True)
        flash("refreshed")
        event.app.invalidate()
        _bg_fetch(event.app, fetch_points)  # slowest; repaints itself when done
        _bg_fetch(event.app, fetch_habits_today)

    event.app.create_background_task(_refresh())


@kb.add("c-j")  # scroll the detail band forward (toward later blocks)
def _(event):
    STATE.scroll_min += 30


@kb.add("c-k")  # scroll back (toward earlier blocks)
def _(event):
    STATE.scroll_min -= 30


def _reload_day(app):
    """Re-fetch the viewed day's Toggl entries, calendar, and points after a day
    change, then repaint. Debounced: rapid Ctrl+←/→ scrubbing issues just ONE
    fetch once the keys settle (~0.35s), so holding the key doesn't hammer Toggl.
    The fetch is forced (the day changed, so its data must load)."""
    STATE.day_reload_token += 1
    token = STATE.day_reload_token

    async def _r():
        await asyncio.sleep(0.35)
        if STATE.day_reload_token != token:
            return  # a newer day-nav superseded this one
        await asyncio.to_thread(fetch_today, True)
        await asyncio.to_thread(fetch_gcal, True)
        app.invalidate()
        _bg_fetch(app, fetch_points)  # slowest; repaints itself when done
        _bg_fetch(app, fetch_habits_today)
    app.create_background_task(_r())


# -/= also scrub days: Ctrl+-/Ctrl+= carry no control-char encoding in most
# terminals — they transmit the PLAIN character — so "ctrl+= to go forward"
# silently did nothing (bug 2026-07-05). Gated on an empty command line so
# typing time ranges (`05:00-05:23`) or descriptions is never intercepted.
_input_empty = Condition(lambda: not input_buffer.text)

# cmux/Ghostty actually encode Ctrl+= and Ctrl+- as CSI-u ("fixterms")
# sequences — ESC[61;5u / ESC[45;5u, verified with cat -v on 2026-07-24 —
# which prompt_toolkit doesn't parse, so a real Ctrl press never reached the
# plain-character bindings above (bug: "ctrl+= doesn't go forward one day").
# Alias the two sequences onto spare function keys and bind those too.
ANSI_SEQUENCES["\x1b[61;5u"] = Keys.F23  # Ctrl+=
ANSI_SEQUENCES["\x1b[45;5u"] = Keys.F24  # Ctrl+-
# Ctrl+/ (back), same CSI-u shape (47 = ord("/")) — added 2026-08-18 to
# replace bare "[" as the back-day key (see below) with something that can
# never collide with typed content. F25 doesn't exist in prompt_toolkit
# (F24 is the last spare function key), so this reuses F22 — otherwise
# unused in this file — as the alias target instead. Unverified against a
# live keypress in cmux/Ghostty the way F23/F24 were on 2026-07-24; bound
# alongside the plain "c-_" name below (prompt_toolkit's own name for the
# raw 0x1F byte, which — unlike Ctrl+-/Ctrl+=  — IS a standard control-code
# encoding for Ctrl+/ in many terminals) so whichever encoding this
# terminal actually sends has a matching binding.
ANSI_SEQUENCES["\x1b[47;5u"] = Keys.F22  # Ctrl+/
# Every other modified printable key in CSI-u form is swallowed. Unparsed,
# prompt_toolkit reads the ESC as Escape and types the rest into the command
# line: Ctrl+Shift+T left "[116;6u" in the input box (JM 2026-12-17).
# Modifier field 2..8 = shift/alt/ctrl combinations; setdefault keeps the
# aliases above.
# CSI_U_SWALLOW_BEGIN
for _cp in range(32, 127):
    for _mod in range(2, 9):
        ANSI_SEQUENCES.setdefault(f"\x1b[{_cp};{_mod}u", Keys.Ignore)
# CSI_U_SWALLOW_END


# Bare "-"/"=" are NOT bound: even gated on an empty command line they
# swallowed the FIRST keystroke of any "-"-leading description — typing
# "-1l" or "#-2" into an idle janus navigated a day back instead (user
# report 2026-07-29). Bare "["/"]" had the exact same problem, just never
# reported until it blocked typing "[10]"-style point annotations (user
# request 2026-08-18) — removed for the same reason, replaced by the Ctrl+//
# Ctrl+= chords (f22/c-_/f23 bindings above and below), which can never
# collide with typed text since they're never literal characters. Day nav
# is now Ctrl+←/→ and Ctrl+//Ctrl+= only; plain characters always type.
@kb.add("c-left")   # view the previous day (to fill in missed time entries)
@kb.add("f22")      # Ctrl+/ via CSI-u (see ANSI_SEQUENCES alias above)
@kb.add("c-_")      # Ctrl+/ via the standard raw-byte encoding, if this
                     # terminal sends that instead of the CSI-u sequence
@kb.add("f24")      # Ctrl+- via CSI-u (kept alongside Ctrl+/ — see ANSI_SEQUENCES alias above)
def _day_back(event):
    STATE.day_offset -= 1
    STATE.scroll_min = 0
    STATE.event_sel = None  # a different day has different (or no) events
    if STATE.edit_target is not None or STATE.split_target is not None or STATE.points_edit_target is not None:
        # A different day's rows are about to render — an armed edit/split +
        # prefilled input text from THIS day would otherwise survive the
        # nav and silently update the wrong entries on the next Enter.
        STATE.edit_target = None
        STATE.split_target = None
        STATE.points_edit_target = None
        input_buffer.reset()
    flash(f"◀ {view_now():%a %-m/%-d}")
    JE.emit("view", "prev", (), f"{view_now():%Y-%m-%d}")
    _reload_day(event.app)


@kb.add("c-right")  # view the next day, capped at today
@kb.add("f23")      # Ctrl+= via CSI-u (see ANSI_SEQUENCES alias above)
def _day_forward(event):
    if STATE.day_offset >= 0:
        flash("already on today")
        return
    STATE.day_offset += 1
    STATE.scroll_min = 0
    STATE.event_sel = None
    if STATE.edit_target is not None or STATE.split_target is not None or STATE.points_edit_target is not None:
        STATE.edit_target = None
        STATE.split_target = None
        STATE.points_edit_target = None
        input_buffer.reset()
    flash("today" if STATE.day_offset == 0 else f"◀ {view_now():%a %-m/%-d}")
    JE.emit("view", "next", (), f"{view_now():%Y-%m-%d}")
    _reload_day(event.app)


# An armed edit/split pre-fills the command line, which used to gate ↑/↓
# off entirely: select an entry, ⏎ (edit armed), then no arrow worked until
# Esc -- "janus won't let me use arrows to navigate entries" (2026-10-20).
# Arrows now cancel the armed edit and move. A hand-typed command no longer
# gates them either (JM 2026-12-01: "still use the up arrow to navigate if
# there are inputs in the box"): the single-line buffer keeps no history, so
# ↑/↓ were dead keys there. The typed text stays put; Enter still runs it.
_edit_armed = Condition(lambda: STATE.edit_target is not None or STATE.split_target is not None or STATE.points_edit_target is not None)


def _cancel_armed_edit_for_nav() -> None:
    if STATE.edit_target is not None or STATE.split_target is not None or STATE.points_edit_target is not None:
        STATE.edit_target = None
        STATE.split_target = None
        STATE.points_edit_target = None
        input_buffer.reset()
        flash("edit cancelled")


def _cursor_index(keys: list) -> int | None:
    """Index of the current selection, tolerating a running-row key that
    moved (see _sel_key): a stale ("current", …) selection still counts as
    the running row rather than resetting the cursor."""
    if STATE.event_sel in keys:
        return keys.index(STATE.event_sel)
    sel = STATE.event_sel
    if isinstance(sel, tuple) and sel and sel[0] == "current":
        for j, k in enumerate(keys):
            if isinstance(k, tuple) and k and k[0] == "current":
                return j
    return None



SEL_HEAL_SECS = 30.0


def _arm_sel_heal(start, desc: str) -> None:
    """Remember the ⌥↵'d row so _heal_selection can put the cursor back on
    it once did-fast has recreated the entry."""
    if start is None:
        return
    STATE.sel_heal = {"start": start.replace(second=0, microsecond=0),
                      "desc": (desc or "").strip().lower(),
                      "until": time.monotonic() + SEL_HEAL_SECS}


def _heal_selection() -> None:
    """Re-select the ⌥↵'d row after its refresh (JM 2026-12-07). Only onto a
    finished "entry" row starting in the same minute, never the running row:
    a placeholder auto-started after the stop must not inherit the cursor
    (the 2026-09-07 retarget bug). Waits while a points/kid prompt is open,
    and gives up after SEL_HEAL_SECS or once the user moves the cursor
    (Tab/↑↓/click/Esc clear the hint). Until then it re-pins every render:
    the old row, then the recreated one, keep the same minute."""
    h = STATE.sel_heal
    if h is None:
        return
    if time.monotonic() > h["until"]:
        STATE.sel_heal = None
        return
    if STATE.done_target is not None or not STATE.visible_events:
        return
    keys = [_sel_key(it) for it in STATE.visible_events]
    best = None
    for it, k in zip(STATE.visible_events, keys):
        if it.get("kind") != "entry" or it.get("running") or not _heal_matches(it, h):
            continue
        if best is None or ((it.get("raw_desc") or "").strip().lower() == h["desc"]):
            best = k
    if best is not None and best != STATE.event_sel:
        STATE.event_sel = best


def _heal_matches(item: dict, h: dict) -> bool:
    st = item.get("start_dt")
    return st is not None and st.replace(second=0, microsecond=0) == h["start"]

# --- Neon tab keys (see the NEON block near STATE) ---------------------------
_neon_tab = Condition(lambda: NEON.tab != 0)


def _neon_switch(app, index: int | None = None) -> None:
    """Go to tab `index` (None = the next one). Whatever was selected or armed
    on the timeline is dropped: ^G/^P/^X/⏎ must not act on a row that is no
    longer on screen."""
    STATE.edit_target = STATE.split_target = STATE.points_edit_target = None
    STATE.event_sel = None
    STATE.sel_heal = None
    STATE.block_view = None
    if index is None:
        NEON.next()
    else:
        NEON.select(index)
    if NEON.tab:
        if not NEON.load():
            _bg_fetch(app, NEON.refresh_live)       # ledger writes since the save, now rather than at the next tick
        if NEON.needs_build():
            _bg_fetch(app, NEON.build)
    else:
        STATE.scroll_to_selection_until = time.monotonic() + 0.3


@kb.add("c-t")
def _(event):
    _neon_switch(event.app)


def _bind_neon_jump(digit: str, index: int) -> None:
    @kb.add("escape", digit)        # ⌥1 = timeline, ⌥2.. = sheets, ⌥0 = the tenth
    def _(event):
        if index < len(NEON.names()):
            _neon_switch(event.app, index)


for _i, _d in enumerate("1234567890"):
    _bind_neon_jump(_d, _i)


@kb.add("tab", filter=_input_empty & ~_neon_tab)
@kb.add("down", filter=~_neon_tab)  # arrow-key alias (2026-07-17); ungated on typed text 2026-12-01
def _(event):
    """Move the selection cursor forward (stopping at the last row) through everything currently on
    screen and selectable — calendar events, real tracked entries, and
    untracked gaps alike (user request 2026-07-17: "select toggl time
    entries as well" / "select empty components"). Tab/↓ to arm one, Enter
    to act on it (see the enter handler above).

    A FRESH selection starts at the most recent item (latest start <= now),
    not the day's first: starting at index 0 put the cursor on a 6 AM entry
    at the far top of the screen — ~20 presses from tonight's entries, which
    read as "can't select them at all" (user report 2026-07-27: "two
    meaningful entries in this block and last, but I can't select either")."""
    _cancel_armed_edit_for_nav()
    items = STATE.visible_events
    if not items:
        return
    keys = [_sel_key(it) for it in items]
    cur = _cursor_index(keys)
    if cur is not None:
        # Clamped, not wrapped (user request 2026-10-13): ↓ at the
        # bottom stays put instead of jumping to the day's first row.
        i = min(cur + 1, len(keys) - 1)
    else:
        now = view_now()
        past = [j for j, it in enumerate(items)
                if it.get("start_dt") and it["start_dt"] <= now]
        i = past[-1] if past else 0
    STATE.event_sel = keys[i]
    STATE.sel_heal = None
    # Scroll the newly-selected row into view if it's currently off-screen
    # (user request 2026-08-07) — see State.scroll_to_selection_until.
    STATE.scroll_to_selection_until = time.monotonic() + 0.3


@kb.add("s-tab", filter=_input_empty & ~_neon_tab)
@kb.add("up", filter=~_neon_tab)  # arrow-key alias (2026-07-17); ungated on typed text 2026-12-01
def _(event):
    """Move the selection cursor backward, stopping at the first row. See the "tab" binding above —
    same nearest-to-now start for a fresh selection."""
    _cancel_armed_edit_for_nav()
    items = STATE.visible_events
    if not items:
        return
    keys = [_sel_key(it) for it in items]
    cur = _cursor_index(keys)
    if cur is not None:
        i = max(cur - 1, 0)  # clamped, see tab
    else:
        now = view_now()
        past = [j for j, it in enumerate(items)
                if it.get("start_dt") and it["start_dt"] <= now]
        i = past[-1] if past else len(keys) - 1
    STATE.event_sel = keys[i]
    STATE.sel_heal = None
    STATE.scroll_to_selection_until = time.monotonic() + 0.3


@kb.add("escape", "down")  # ⌥↓ = into the calendar (JM 2026-12-12)
def _(event):
    """Focus the calendar: put the cursor on a row (the one nearest now if
    none is selected) so ↑/↓ walk events instead of command history. From a
    Neon tab it returns to the timeline first. Typed text stays in the box."""
    if NEON.tab:
        _neon_switch(event.app, 0)
    _cancel_armed_edit_for_nav()
    if HIST.browsing():
        HIST.recalled = None
        input_buffer.reset()
    items = STATE.visible_events
    if not items:
        return
    keys = [_sel_key(it) for it in items]
    if _cursor_index(keys) is None:
        now = view_now()
        past = [j for j, it in enumerate(items)
                if it.get("start_dt") and it["start_dt"] <= now]
        STATE.event_sel = keys[past[-1] if past else 0]
    STATE.sel_heal = None
    STATE.scroll_to_selection_until = time.monotonic() + 0.3


@kb.add("escape", "up")  # ⌥↑ = back to the text input (JM 2026-12-12)
def _(event):
    """Leave the calendar: drop the row cursor (and any armed edit) so ↑/↓
    are command history again. Typed text stays."""
    _cancel_armed_edit_for_nav()
    STATE.event_sel = None
    STATE.sel_heal = None


# Neon grid scrolling. Registered AFTER the timeline's own ↑/↓ so those stay
# the first `up`/`down` bindings in kb (their tests look them up by position).
def _neon_body_h() -> int:
    """Rows (days) the grid shows: a row wraps onto up to three lines, so this
    depends on the pane's width as well as its height."""
    cols, lines = _neon_pane()
    return NEON.body_height(lines, cols)


@kb.add("down", filter=_neon_tab & _input_empty)
def _(event):
    NEON.move(drow=1, body_h=_neon_body_h())


@kb.add("up", filter=_neon_tab & _input_empty)
def _(event):
    NEON.move(drow=-1, body_h=_neon_body_h())


# Command history. Registered last so they win over row navigation when
# their filter holds (prompt_toolkit runs the last matching binding).
_hist_up = Condition(lambda: (
    not NEON.tab and STATE.block_view is None and not _ask_armed()
    and bool(HIST.items)
    and (HIST.browsing() or (not input_buffer.text and STATE.event_sel is None))))
_hist_down = Condition(lambda: not NEON.tab and not _ask_armed() and HIST.browsing())


@kb.add("up", filter=_hist_up)
def _(event):
    HIST.back()


@kb.add("down", filter=_hist_down)
def _(event):
    HIST.forward()


@kb.add("right", filter=_neon_tab & _input_empty)
def _(event):
    NEON.move(dcol=1, body_h=_neon_body_h())


@kb.add("left", filter=_neon_tab & _input_empty)
def _(event):
    NEON.move(dcol=-1, body_h=_neon_body_h())


@kb.add("pagedown", filter=_neon_tab)
def _(event):
    NEON.move(drow=max(1, _neon_body_h() - 1), body_h=_neon_body_h())


@kb.add("pageup", filter=_neon_tab)
def _(event):
    NEON.move(drow=-max(1, _neon_body_h() - 1), body_h=_neon_body_h())


@kb.add("home", filter=_neon_tab & _input_empty)
def _(event):
    NEON.home(_neon_body_h())


@kb.add("end", filter=_neon_tab & _input_empty)
def _(event):
    NEON.end(_neon_body_h())


@kb.add("escape")  # snap the detail band back to now; reset to today if browsing;
                    # cancel an armed edit/selection
def _(event):
    if STATE.kid_tag_target is not None:
        # The 中文 "which kid?" question: Esc dismisses it; the entry stays.
        _dismiss_zhongwen_kid()
        flash("中文 left untagged · noted in new-notes", 5.0)
        return
    if NEON.tab:
        # A Neon tab is one level above everything else: Esc returns to the
        # timeline (a half-typed command is left in the input box).
        _neon_switch(event.app, 0)
        return
    if STATE.block_view is not None:
        # Esc backs out one level: an armed edit first, then the block view.
        if _edit_armed():
            _cancel_armed_edit_for_nav()
            return
        STATE.block_view = None
        STATE.scroll_to_selection_until = time.monotonic() + 0.3
        return
    if (STATE.edit_target is not None or STATE.split_target is not None or STATE.points_edit_target is not None
            or STATE.event_sel is not None):
        STATE.edit_target = None
        STATE.split_target = None
        STATE.points_edit_target = None
        STATE.event_sel = None
        STATE.sel_heal = None
        input_buffer.reset()
        flash("cancelled")
        return
    if HIST.browsing():
        HIST.recalled = None
        input_buffer.reset()
        return
    STATE.scroll_min = 0
    if STATE.day_offset != 0:
        STATE.day_offset = 0
        flash("today")
        _reload_day(event.app)


main_window = Window(
    content=FormattedTextControl(render_all, focusable=False),
    wrap_lines=False,
    width=Dimension(preferred=WIDTH_HINT),
)

# Pinned current-timer mirror, just above the input box (never scrolls).
bottom_bar = Window(
    content=FormattedTextControl(render_current_bottom),
    height=1,  # timer line only; key hints render below the input
    wrap_lines=False,
)


def render_input_rule():
    # Horizontal border — used both above AND below the input (boxing it in,
    # user request 2026-07-19), mirroring dtd's --input-border and Claude's
    # boxed prompt. Separates the always-on command line from content above
    # and from the key-hint/flash line below.
    return [("class:rule", "─" * WIDTH_HINT + "\n")]


def render_input_prompt():
    # Permanent "❯ " prompt (Claude Code's own glyph — the explicit source of
    # truth for this box's look, 2026-07-19; dtd's plain "> " was only ever
    # an approximation). The input is always focused, so it reads as a live
    # command box (type a tg shortcode / "stop" and press Enter).
    return [("class:prompt", " ❯ ")]


rule_window = Window(content=FormattedTextControl(render_input_rule), height=1, wrap_lines=False)
rule_window_below = Window(content=FormattedTextControl(render_input_rule), height=1, wrap_lines=False)
input_window = Window(
    content=BufferControl(buffer=input_buffer, focusable=True),
    height=1,
    # Lambda, not a direct function ref: _no_timer_flash_style is defined
    # further down the file, and Window's `style` callable is only invoked
    # at render time — a direct ref would resolve the name (and raise
    # NameError) right here at module-load time instead.
    style=lambda: _no_timer_flash_style(),
)
prompt_window = Window(content=FormattedTextControl(render_input_prompt), height=1,
                       width=Dimension.exact(3), style=lambda: _no_timer_flash_style())

# Key-hint / flash line pinned BELOW the input box (Claude Code style).
footer_window = Window(content=FormattedTextControl(render_footer), height=footer_height,
                       wrap_lines=True)

from prompt_toolkit.layout import VSplit  # noqa: E402

input_row = VSplit([prompt_window, input_window])
root = HSplit([main_window, bottom_bar, rule_window, input_row, rule_window_below, footer_window])

style = Style.from_dict({
    "header": "bold cyan",
    "running": "bold green",
    "idle": "italic #888888",
    "rule": "#666666",
    "focus_rule": "bold #ffffff",
    "dim": "italic #888888",
    "past": "#aaaaaa",
    "future": "#dddddd",
    "time": "#888888",
    "now": "bold #ffffff",
    "no_entry": "bold #ff4444",
    "no_entry_bg": "bold bg:#ff4444 #000000",
    "free": "#7cb87c",
    "gutter_busy": "#5f87af",
    "selected_bg": "bg:#3a3a3a",
    "selected_accent": "bold bg:#3a3a3a #ff2d78",
    "flash": "bold yellow",
    "ask": "bold #ffffff bg:#5f00af",
    "hint": "italic #666666",
    "prompt": "bold cyan",
})

def _no_timer_flash_on() -> bool:
    """Text-entry-box flash cue: true during the first half of each second
    while no Toggl timer is running — a nag to go start one. Only fires once
    we've CONFIRMED no timer (current_known); a rate-limited / failed fetch is
    'unknown', not 'idle', so it must not flash over a live timer. Also holds
    off for NO_TIMER_FLASH_DELAY after the timer stops, so a normal task
    switch (stop, type the next command, start) doesn't trigger it.

    Scoped to just the input row (prompt_window/input_window's `style`
    callable below) since 2026-08-20 — was previously a whole-screen
    StyleTransformation (attrs.reverse on every rendered cell), which the
    user found too intrusive; the entry box itself is the thing you're
    actually meant to look at and use to start a new timer."""
    if STATE.current or not STATE.current_known:
        return False
    if STATE.no_timer_since is None or \
            time.monotonic() - STATE.no_timer_since < NO_TIMER_FLASH_DELAY:
        return False
    return dt.datetime.now(_tz()).microsecond < 500_000


def _no_timer_flash_style() -> str:
    """Window `style` callable (re-evaluated every 0.1s refresh_interval
    tick, same cadence the old whole-screen transform relied on) — reverse
    video only for whichever window uses this, not the whole app."""
    return "reverse" if _no_timer_flash_on() else ""


# mouse_support=True so prompt_toolkit OWNS the terminal mouse mode (enables
# 1000/1006 on start, parses + consumes wheel/click events, disables on exit).
# Without it, the mouse-tracking mode left enabled by the spawning app (Claude
# Code / cmux) leaks raw SGR wheel packets straight into the input buffer on
# scroll — a stream of junk characters (regression 2026-06-27). fzf and Claude
# Code avoid this the same way: by claiming the mouse rather than ignoring it.
app = Application(layout=Layout(root, focused_element=input_window),
                  key_bindings=kb, full_screen=True, style=style,
                  mouse_support=True,
                  # Neon tabs paint Excel's own fills. mosh/tmux advertise 256
                  # colours here, so prompt_toolkit snaps every hex to the
                  # nearest of 256; JANUS_TRUECOLOR=1 sends 24-bit colour for a
                  # terminal chain that passes it through.
                  color_depth=(ColorDepth.TRUE_COLOR if os.environ.get("JANUS_TRUECOLOR") == "1" else None),
                  # 0.25s, not 0.1s (2026-10-11): every animation here flips
                  # on a 0.5s phase, so 4 redraws/s still shows each flip
                  # within a quarter second, and the idle redraw loop was
                  # holding ~20% CPU around the clock.
                  refresh_interval=0.25)

# prompt_toolkit's own enable_mouse_support() (site-packages
# prompt_toolkit/output/vt100.py) turns on mode 1003 ("mouse-drag support"
# per its own comment) alongside 1000/1006 -- xterm's ANY-MOTION tracking,
# which reports every pixel of cursor movement, not just clicks/scrolls.
# janus never reads MOUSE_MOVE (only MOUSE_UP/MOUSE_DOWN, for click-select
# and the swipe gesture -- see _current_row_click), so 1003 is pure
# overhead: it floods stdin with a continuous stream of SGR motion packets
# whenever the mouse so much as twitches while navigating the entries list,
# and a burst can outrun the VT100 parser's escape-sequence disambiguation,
# leaking raw digit/semicolon/M fragments as literal text into whichever
# buffer has focus -- the input box, since it's always focused (bug
# 2026-09-02: "navigate through the list ... in the text input box leads
# to weird results"). Turn 1002/1003 back off right after prompt_toolkit's
# own call turns them on; 1000/1006 (click + SGR extended, which
# wheel-scroll actually uses per prompt_toolkit's default Window handler)
# are left untouched.
_orig_enable_mouse_support = app.output.enable_mouse_support


def _enable_mouse_support_no_motion() -> None:
    _orig_enable_mouse_support()
    app.output.write_raw("\x1b[?1002l\x1b[?1003l")


app.output.enable_mouse_support = _enable_mouse_support_no_motion


# Mouse trace (2026-12-12, "clicking doesn't work"): every mouse report janus
# receives goes to ~/files/i447/janus-mouse-<host>.log, and _row_click logs its hits.
# Reports present but no hits = rows lack handlers; no reports at all = the
# terminal chain (cmux → mosh → tmux) is eating them. Capped at 256 KB.
MOUSE_LOG = Path.home() / "files" / "i447" / f"janus-mouse-{socket.gethostname().split('.')[0]}.log"  # Syncthing: readable from Ix


def _mouse_log(line: str) -> None:
    try:
        if MOUSE_LOG.exists() and MOUSE_LOG.stat().st_size > 256_000:
            MOUSE_LOG.write_text("")
        with MOUSE_LOG.open("a") as f:
            f.write(f"{dt.datetime.now():%H:%M:%S} {line}\n")
    except OSError:
        pass


_orig_read_keys = app.input.read_keys


def _read_keys_traced():
    keys = _orig_read_keys()
    for k in keys:
        if k.key == Keys.Vt100MouseEvent:
            _mouse_log(f"report {k.data!r}")
    return keys


app.input.read_keys = _read_keys_traced


PID_FILE = Path.home() / ".cache" / "janus.pid"


def _owns_pid_file() -> bool:
    try:
        return PID_FILE.read_text().strip() == str(os.getpid())
    except OSError:
        return False


def _assert_pid_file():
    """(Re-)register this instance for SIGUSR1 notifications.

    toggl_cli/tg-fast/did push instant refreshes via the pid in this file; if
    it's missing or stale, every timer change degrades to the 30s poll and the
    idle alarm flashes over a freshly started task. A second instance's exit
    cleanup used to delete the live instance's registration — self-heal by
    re-asserting ownership on every current tick."""
    if _owns_pid_file():
        return
    try:
        PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(os.getpid()))
    except OSError:
        pass


def _release_pid_file():
    """Exit cleanup: unlink only if WE own the registration — never delete
    another live instance's pid file."""
    if _owns_pid_file():
        PID_FILE.unlink(missing_ok=True)


async def ticker_current(app):
    while True:
        await asyncio.sleep(30)
        # Off the event loop (2026-11-10): a stalled Toggl read used to freeze
        # the TUI. Skipped when another fetch is in flight (_ticker_fetch).
        _bg_fetch(app, lambda: _ticker_fetch(fetch_current))  # shared cache; live read ≤ every 5 min
        _assert_pid_file()
        app.invalidate()


async def ticker_today(app):
    while True:
        await asyncio.sleep(300)
        _bg_fetch(app, lambda: _ticker_fetch(fetch_today))
        app.invalidate()


async def ticker_gcal(app):
    while True:
        await asyncio.sleep(300)
        # gcal+outlook can take up to ~15s (subprocess timeouts) — keep it off
        # the event loop (UI freeze) and on a daemon thread (exit block).
        _bg_fetch(app, fetch_gcal)


async def ticker_points(app):
    while True:
        await asyncio.sleep(120)
        if STATE.conversion_in_flight or STATE.refresh_busy:
            # A did-fast conversion is mid-write to the same Neon sheet this
            # ticker reads — skip this beat rather than risk reading it torn.
            continue
        _bg_fetch(app, fetch_points)
        _bg_fetch(app, fetch_habits_today)


LEDGER_TICK_S = 0.5


def _ledger_refresh() -> None:
    """One watcher-driven re-read of the Neon strip, book only. When the book
    cannot answer (unknown journaled write, seed behind the workbook) this is
    a no-op: the Excel fallback stays on ticker_points' 120 s cadence instead
    of firing 2 × 15 s AppleScripts on every ledger write."""
    if neon_book_reads.live_book() is None:
        # Off Ix (2026-12-08): the published strip snapshot stands in for the
        # book. Only for a day the snapshot carries (today and the week before
        # it, 2026-12-26): any other past day would cost two ssh reads per
        # publish.
        if (neon_book_reads.snapshot_key() is None
                or not neon_book_reads.snapshot_covers(view_now().date())):
            return
    fetch_points()
    fetch_habits_today()


async def ticker_ledger(app):
    """Repaint the habit / Daily Dozen / kcal strip within ~1 s of any Neon
    ledger write (2026-12-01: an /ate from Claude Code took up to 120 s to
    show, because only ticker_points re-read and nothing nudged janus). Polls
    the ledger's mtime key; no-op on hosts without the ledger (it lives on Ix).

    A key must hold for one tick before firing (a write can move the db and
    -wal mtimes in separate ticks). `shown` is the key the drawn data really
    reflects — the book's loaded_key() after the fetch — so a read that hit
    live_book()'s RELOAD_S cache fires again on the next tick instead of
    leaving the strip stale."""
    shown = prev = None
    while True:
        await asyncio.sleep(LEDGER_TICK_S)
        try:
            key = await asyncio.to_thread(neon_book_reads.ledger_key)
            if key is None:  # off Ix: watch Ix's published strip snapshot instead
                key = await asyncio.to_thread(neon_book_reads.snapshot_key)
            if key is None:
                continue
            if shown is None:
                shown = prev = key          # boot: the initial fetches cover it
                continue
            stable, prev = key == prev, key
            if key == shown or not stable or STATE.conversion_in_flight or STATE.refresh_busy:
                continue
            await asyncio.to_thread(_ledger_refresh)
            app.invalidate()
            # No book (loaded_key None or behind): stop retrying until the
            # ledger moves again rather than reloading every tick.
            loaded = neon_book_reads.loaded_key()
            shown = loaded if loaded is not None and neon_book_reads.live_book() is not None else key
        except Exception:
            pass


class _own_writes:
    """Hold SIGUSR1 refreshes while janus is mid-way through its own Toggl
    writes; on the outermost exit run ONE deferred refresh if any nudge came
    in. quiet=True (edit, split, ^X) never prayer-flashes; a non-quiet flow
    (commands, queued /did jobs) keeps ☀️, compared against the entry count
    from before the sequence started (its own fetch_today has already
    updated STATE.entries by the time the deferred pass runs)."""

    def __init__(self, app, quiet: bool):
        self.app, self.quiet = app, quiet

    async def __aenter__(self):
        if STATE.own_writes == 0:
            STATE.own_base = len(STATE.entries)
            STATE.own_loud = False
        STATE.own_writes += 1
        if not self.quiet:
            STATE.own_loud = True
        return self

    async def __aexit__(self, *exc):
        STATE.own_writes = max(0, STATE.own_writes - 1)
        if STATE.own_writes == 0 and STATE.usr1_deferred:
            STATE.usr1_deferred = False
            loud = STATE.own_loud
            self.app.create_background_task(_sigusr1_refresh(
                quiet=not loud, base=STATE.own_base if loud else None))
        return False


async def _guarded(app, coro, quiet: bool):
    """Run a janus write-and-refresh coroutine under _own_writes."""
    async with _own_writes(app, quiet):
        await coro


async def _sigusr1_refresh(quiet: bool = False, base: int | None = None):
    """Triggered by SIGUSR1: immediate full refresh (e.g. after /did starts a timer).

    Debounced: a morning backfill fires one SIGUSR1 per /tg, and each refresh does
    two Toggl GETs (fetch_current + forced fetch_today) — 15 rapid entries meant
    ~30 GETs on top of the 15 POSTs, which is what tripped the rate limit. Coalesce
    a burst into ONE refresh ~0.4s after the last nudge (the entries land together
    a heartbeat later instead of one-by-one). Skip entirely during a cooldown.

    Every fetch stays OFF the event loop: fetch_points is Excel-over-ssh
    (4-15s) and the Toggl reads are network calls. Running them inline froze
    repaints exactly when the idle nag was mid-flash — the screen stuck in
    the inverted frame until the refresh finished. fetch_current goes first
    with its own repaint so the nag clears the moment the timer is confirmed."""
    if STATE.own_writes:
        STATE.usr1_deferred = True  # janus's own write sequence refreshes after
        return
    STATE.sigusr1_token += 1
    token = STATE.sigusr1_token
    await asyncio.sleep(0.4)  # debounce: collapse a burst of nudges into one refresh
    if token != STATE.sigusr1_token:
        return  # a newer nudge arrived; let the latest one do the work
    if STATE.own_writes:
        STATE.usr1_deferred = True
        return
    old_count = len(STATE.entries) if base is None else base
    await asyncio.to_thread(fetch_current)
    app.invalidate()
    await asyncio.to_thread(fetch_today, True)
    await asyncio.to_thread(fetch_short_names)  # /did may have rewritten the cache
    # If entry count grew (task completed → new entry, or timer stopped),
    # flash purple as a prayer/mindfulness prompt
    # An error still on the footer outranks the prompt: with no timer running
    # the ☀️ replaced an "err: ..." line within a second (tmux,
    # 2026-12-29), so a refused command looked like nothing had happened.
    _err_showing = (time.monotonic() < STATE.flash_until
                    and bool(_FLASH_FAIL.search(STATE.flash or "")))
    # Nor does it cover the 中文 "which kid?" question: an Enter typed while
    # the ☀️ hid it dismissed a question nobody could see (sandbox, 2026-12-29).
    if (not quiet and not _err_showing and STATE.kid_tag_target is None
            and (len(STATE.entries) != old_count or STATE.current is None)):
        flash("☀️", 6.0, style="bold fg:#aa00ff")
    app.invalidate()
    _bg_fetch(app, fetch_points)  # slowest, repaints itself when done
    _bg_fetch(app, fetch_habits_today)


def _bg_fetch(app, fn):
    """Run a slow fetch on a daemon thread, repaint when done.

    Daemon (not asyncio.to_thread): executor threads are non-daemon, so an
    in-flight 15s gcal fetch would block process exit after 'q'. fetch_* are
    all internally try/except'd; invalidate() is thread-safe."""
    import threading

    def run():
        try:
            fn()
        finally:
            try:
                app.invalidate()
            except Exception:
                pass

    threading.Thread(target=run, daemon=True).start()


NEON_TICK_S = 5     # while a Neon tab is showing: a ledger write shows within this


async def ticker_neon(app):
    """Keep the Neon snapshot current while a Neon tab is showing (and build it
    once if there is none): neon_grid.py in a subprocess, ~2 s, off the UI
    thread. Also picks up a snapshot another process wrote."""
    while True:
        try:
            # the ledger reads are sqlite: off the event loop, so a writer
            # holding the DB can never stall a keystroke
            fresh = NEON.load()
            if not fresh and NEON.tab:
                fresh = await asyncio.get_event_loop().run_in_executor(None, NEON.refresh_live)
            if fresh:
                app.invalidate()
            if NEON.needs_build():
                _bg_fetch(app, NEON.build)
            if neon_book_reads.reseed_due():
                _bg_fetch(app, neon_book_reads.maybe_reseed)    # adopt Excel's saves while it still makes them
        except Exception:
            pass
        await asyncio.sleep(NEON_TICK_S if NEON.tab else 20)


async def _initial_slow_fetches(app):
    """First gcal + points load, off the event loop. These take ~4-15s
    (Excel-over-ssh, gcal/outlook subprocess timeouts); running them before
    first paint left the terminal blank for ~20s — it looked like a hang."""
    _bg_fetch(app, fetch_gcal)
    _bg_fetch(app, fetch_points)
    _bg_fetch(app, fetch_habits_today)


async def main():
    # Reset the terminal tab color on every launch, matching dtd.sh's own
    # startup reset (2026-08-04, "make dtd and janus background the same") —
    # without this, a color set by a PREVIOUS session (an "orange" tool-use
    # failure, or a Claude Code hook's blue/black) stays on the tab
    # indefinitely, so a fresh janus launch could look different from a
    # fresh dtd launch depending on what state the tab was left in.
    # Backgrounded: term-color.sh's TTY walk + AppleScript shouldn't add
    # latency to the first paint.
    try:
        subprocess.Popen(["bash", str(Path.home() / "i446-monorepo/scripts/term-color.sh"), "reset"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except Exception:  # noqa: BLE001
        pass

    # Fast fetches only (sub-second) — enough content for an instant first paint.
    fetch_current(cached=False)  # startup: one live read, then the shared cache
    fetch_today(True)  # forced: the startup load must not be throttled/coalesced
    fetch_short_names()  # dtd's abbreviated labels (local file read)

    # SIGUSR1 → instant refresh (sent by /did, /tg, /done after timer changes)
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGUSR1, lambda: loop.create_task(_sigusr1_refresh()))
    # SIGTERM → clean exit (ix-tui's network switch, 2026-10-08): restores the
    # terminal and releases the pid file instead of dying mid-screen.
    loop.add_signal_handler(signal.SIGTERM, lambda: app.exit() if app.is_running else None)

    # Write PID so other tools can signal us
    _assert_pid_file()

    # Re-adopt a live janus-started d357 recording across restarts
    _load_recording_state()

    # Arm the boot grace from the moment the app actually takes the tty
    STATE.boot_time = time.monotonic()
    HIST.load()
    _cmux_resume_bind()

    app.create_background_task(_initial_slow_fetches(app))
    app.create_background_task(ticker_current(app))
    app.create_background_task(ticker_today(app))
    app.create_background_task(ticker_gcal(app))
    app.create_background_task(ticker_points(app))
    app.create_background_task(ticker_ledger(app))
    app.create_background_task(ticker_self_restart(app))
    app.create_background_task(ticker_skill_results(app))
    app.create_background_task(ticker_neon(app))
    _sz = shutil.get_terminal_size((0, 0))
    JE.emit("session", "start", (), f"{os.uname().nodename.split('.')[0]} {_sz.columns}x{_sz.lines}")
    try:
        await app.run_async()
    finally:
        JE.emit("session", "end", (), "restart" if _RESTART.get("want") else "")
        _release_pid_file()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, EOFError):
        pass
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
    if _RESTART["want"] and _SRC is not None:
        # Idle self-restart (see ticker_self_restart): same interpreter, same
        # file, same args — replaces this process so the pane keeps its tty.
        os.execv(sys.executable, [sys.executable, str(_SRC), *sys.argv[1:]])
