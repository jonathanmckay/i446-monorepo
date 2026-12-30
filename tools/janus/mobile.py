#!/usr/bin/env python3
"""
janus mobile — iPhone-first mirror of the `janus` timeline TUI.

Same data source (Toggl + gcal/outlook), same domain colors, same 地支 block
structure — as a swipeable web list of today's timeline. Right-swipe actions
(the ⌥↵ desktop gesture, ported piecemeal by row type):

  · UNTRACKED GAP    → dialog with start/end prefilled; saving creates the
    Toggl entry (optional @code picks the project, like /tg).
  · TIME ENTRY       → logs its minutes through the real /did (did-fast.py
    "<desc> <minutes> [@code]"), which routes exactly like the desktop: 0n
    habit → minutes to its 0n column; variable/1n+ → base+rate; Todoist
    word-overlap match → its [N]; otherwise the variable path writes
    minutes-as-points to the inferred domain column + a posthoc task. A
    per-day ledger prevents double-logging the same entry.
  · CALENDAR EVENT   → not yet ended: starts a live tg-fast timer (backdated
    if the meeting already began). Already ended: backfills a completed
    Toggl entry AND grants its points in one did-fast call. Events already
    covered/tracked by a real Toggl entry never show (2026-08-14).
  · RUNNING TIMER (the pinned open entry) → stops it AND grants its points
    in one shot (did-fast's completed-range trim_range() closes the still-
    open entry itself — mirrors desktop's _run_current_timer_done, minus
    its d357-recording-finalize branch and interactive "no resolvable
    points" prompt, both left to the desktop timer per 2026-08-14 request).

Left-swipe an entry to edit/split (desc/time/project) — gaps, events, and
the running row have nothing left-swipeable.

Run:   python3 mobile.py           (binds 0.0.0.0:5561)
Open:  http://ix:5561              (from the phone, same as dtd/dashboard)
"""
from __future__ import annotations

import concurrent.futures
import datetime as _dt
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

# JM Dash source dimension (lib/jmsource): writes made through this phone UI,
# including did-fast/tg-fast subprocesses it spawns, are 1p-app, not cli.
os.environ["JMSOURCE"] = "1p-app"
os.environ["JMSOURCE_VIA"] = "janus-mobile"
from zoneinfo import ZoneInfo

# Toggl API key: env first, else the MCP config (same fallback toggl_cli uses —
# a launchd agent has a bare environment).
def _load_api_key() -> str:
    try:
        d = json.loads((Path.home() / ".claude.json").read_text())
        return (d.get("mcpServers", {}).get("toggl_server", {})
                 .get("env", {}).get("TOGGL_API_KEY", ""))
    except Exception:
        return ""

if not os.environ.get("TOGGL_API_KEY"):
    os.environ["TOGGL_API_KEY"] = _load_api_key()
os.environ.setdefault("TOGGL_WORKSPACE_ID", "2092616")

sys.path.insert(0, str(Path.home() / "i446-monorepo"))
sys.path.insert(0, str(Path.home() / "i446-monorepo/lib"))
sys.path.insert(0, str(Path.home() / "i446-monorepo/tools/tg"))

from flask import Flask, jsonify, render_template_string, request  # noqa: E402

from mcp.toggl_server import toggl_api  # noqa: E402
from mcp.toggl_server.config import PROJECT_MAP, PROJECT_NAMES, SUBPROJECTS, kid_alias, split_subproject, with_subproject_tag  # noqa: E402
from neon.rates import meeting_points, speedy_meeting_points  # noqa: E402
import janus_done  # noqa: E402  /done points paths, shared with desktop janus
import janus_ate  # noqa: E402  /ate grammar + write, shared with desktop janus

# Calendar clients (2026-08-14): both self-contained (gcal_client reads OAuth
# tokens straight off disk, no MCP server needed at runtime; outlook_client
# needs agency_mcp from tools/ibx/, already optional inside outlook_client
# itself). Neither import may take the whole daemon down — wrap both, not
# just outlook's (a missing googleapiclient in this venv used to be able to
# kill every timeline request, calendar-related or not).
try:
    import gcal_client  # noqa: E402
except Exception as _e:  # noqa: BLE001
    gcal_client = None
    print("WARN gcal_client import failed:", _e, file=sys.stderr)
try:
    import outlook_client  # noqa: E402
except Exception as _e:  # noqa: BLE001
    outlook_client = None
    print("WARN outlook_client import failed:", _e, file=sys.stderr)

PORT = 5561
import daytime  # noqa: E402  shared "now"/"today" resolution — see lib/daytime.py


def _tz() -> ZoneInfo:
    """Live-resolved active timezone — see lib/daytime.py. Not cached: an
    in-progress /travel change or an OS TZ change must be picked up on the
    next call, not frozen at import."""
    return daytime.active_zone()


def __getattr__(name):
    # PEP 562 module __getattr__: `mobile.TZ` used to be a constant frozen
    # at import. Tests and any external caller that still reach for `.TZ`
    # get the same live-resolved zone as every internal `_tz()` call.
    if name == "TZ":
        return daytime.active_zone()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


DID_FAST = Path.home() / "i446-monorepo/tools/did/did-fast.py"
TG_FAST = Path.home() / "i446-monorepo/tools/tg/tg-fast.py"
STATE_DIR = Path.home() / ".local/state/jm"
MIN_GAP_MIN = 5          # gaps shorter than this are not shown
DAY_START_HOUR = 0       # timeline from midnight (睡觉 entries live there)

# Calendar → project resolution — mirrors tools/tg/janus.py's own copies
# (CALENDAR_PROJECT_MAP / EVENT_KEYWORDS / gcal_project_code) verbatim.
# Not imported directly: janus.py is a prompt_toolkit TUI whose top-level
# code builds an Application/key-bindings at import time — importing it into
# this Flask daemon would try to do all of that too.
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

# Neon domain palette — mirrors tools/dtd/dtd.py / tools/did/dtd.sh COLORS.
COLORS = {
    "g245": "#00e676", "h335": "#00e676", "epcn": "#00bfa5", "s897": "#1b5e20", "hcmc2": "#ffd600",
    "xk87": "#fd6c1d", "xk88": "#e65100", "hci": "#63ede0", "i9": "#2979ff",
    "n156": "#1249b4", "hcmc": "#0d3b66", "m5x2": "#d50032", "m828": "#9b0023",
    "hcb": "#f81d78",
    "hcbp": "#ff4081", "infra": "#9e9e9e", "i444": "#616161", "i447": "#a89c8a",
    # 家 = family: Pool Party teal, same as tools/tg/janus.py (was #ff4136,
    # an orange that clashed with xk87/xk88 — user report 2026-10-04).
    "hcm": "#aa00ff", "hcmp": "#7c4dff", "hcmr": "#bda6ff", "家": "#00b8d4",
    "睡觉": "#666666",
}
DEFAULT_COLOR = "#bdbdbd"

# Tag chips (2026-12-26, JM: a tag "should match the color of what that tag
# represent (i.e. it will be different than project color)"). Mirrors
# tools/tg/janus.py _tag_chip_style, same precedence and ink; the parity test
# is tools/tg/test_janus_tag_chip_parity.py. The server resolves the chip so
# the web page and the iOS app only draw it.
VALUE_TAG_COLORS = {"-1": "#00bfa5", "-2": "#2979ff", "-3": "#0d3b66"}
DISPLAY_TAG_COLORS = {"自然": "#2e7d32", "其他人": "#673ab7"}
KID_TAG_COLORS = {"xk20": "#ff9100", "xk22": "#ffab40", "xk26": "#ffcc80"}
_KID_TAG_FALLBACK = "#ffcc80"
HABIT_TAG_COLOR = "#6d4c41"
TAG_GLYPHS = {"auto": "😈"}
_HABIT_CHIP_TAGS = None


def _habit_chip_tags() -> frozenset:
    """did-fast's TAG_1N_HABITS, read once; an import error means no habit
    chips, never a broken timeline."""
    global _HABIT_CHIP_TAGS
    if _HABIT_CHIP_TAGS is None:
        try:
            _HABIT_CHIP_TAGS = frozenset(_load_df_mod().TAG_1N_HABITS)
        except Exception:
            _HABIT_CHIP_TAGS = frozenset()
    return _HABIT_CHIP_TAGS


def tag_chip(tag: str) -> dict:
    """{"text", "bg", "ink"} for one entry tag. bg "" = a tag that stands for
    nothing with a colour: the client draws it dim, as "#tag"."""
    tag = str(tag)
    text = TAG_GLYPHS.get(tag, tag)
    hexv = VALUE_TAG_COLORS.get(tag) or COLORS.get(tag) or DISPLAY_TAG_COLORS.get(tag)
    if hexv:
        return {"text": text, "bg": hexv, "ink": "#ffffff"}
    if tag.lower() in SUBPROJECTS or tag.lower() in KID_TAG_COLORS:
        return {"text": text, "bg": KID_TAG_COLORS.get(tag.lower(), _KID_TAG_FALLBACK), "ink": "#000000"}
    if tag in _habit_chip_tags():
        return {"text": text, "bg": HABIT_TAG_COLOR, "ink": "#ffffff"}
    # A glyph tag (auto → 😈, or the agent's literal 😈 tag) needs no "#".
    bare = tag in TAG_GLYPHS or tag in TAG_GLYPHS.values()
    return {"text": text if bare else "#" + tag, "bg": "", "ink": ""}

BLOCKS = [(4, "卯"), (6, "辰"), (8, "巳"), (10, "午"), (12, "未"),
          (14, "申"), (16, "酉"), (18, "戌"), (20, "亥"), (22, "子")]

# Per-block 分 lives in 0分 G:O (headed 卯..亥; 子 has no column) — the same
# cells tools/tg/janus.py's fetch_points mirrors into its block headers.
BLOCK_PTS_COLS = dict(zip(["卯", "辰", "巳", "午", "未", "申", "酉", "戌", "亥"],
                          "GHIJKLMNO"))
BUILD_ORDER = Path.home() / "vault/g245/5e-1/build-order.md"
RITUALS_CFG = Path.home() / "i446-monorepo/config/block-rituals.json"
_RITUAL_PTS_FALLBACK = {"☀️": 1, "📧": 3, "🎯": 3, "⏱️": 3, "✅": 3}

_AT = re.compile(r"\s*@(\S+)")


def _parse_tags(raw) -> list[str]:
    """Free-typed tags → clean Toggl tag list. Accepts a list or one string
    split on commas/whitespace (no existing Toggl tag contains a space);
    a leading '#' is dropped so '#-1' lands as the real value tag '-1'
    (tag_credits.VALUE_TAGS) rather than minting a look-alike. Order kept,
    duplicates dropped."""
    parts = raw if isinstance(raw, list) else re.split(r"[,\s]+", raw or "")
    out: list[str] = []
    for t in parts:
        t = str(t).strip().lstrip("#").strip()
        if t and t not in out:
            out.append(t)
    return out


def _resolve_project(code: str) -> tuple[int | None, str]:
    """Free-text project → (Toggl project id, canonical code). Exact
    PROJECT_MAP code first, then case-insensitive, then a live Toggl
    project NAME match (catches projects not in the static map). Unknown
    text returns (None, "") — callers refuse rather than silently creating
    a project from a typo."""
    code = (code or "").strip().lstrip("@").strip()
    if not code:
        return None, ""
    code = split_subproject(code)[0]  # @xk20 → xk87; callers add the tag
    if code in PROJECT_MAP:
        return PROJECT_MAP[code], code
    low = code.lower()
    for k, v in PROJECT_MAP.items():
        if k.lower() == low:
            return v, k
    try:
        for p in toggl_api.get_projects() or []:
            name = (p.get("name") or "").strip()
            if p.get("active", True) and name.lower() == low and p.get("id"):
                return p["id"], name
    except Exception as e:  # offline / rate-limited
        print("WARN get_projects:", e, file=sys.stderr)
    return None, ""

sys.path.insert(0, str(Path.home() / "i446-monorepo/lib"))
import state_paths  # noqa: E402
import fen_split  # noqa: E402  "[N] @code [N] @code" totals, shared with janus.py
import neon_hand_edit  # noqa: E402  "set SHEET!COL VALUE [M/D]", shared with janus.py
import entry_points  # noqa: E402  分 per entry, shared across clients and hosts
import stale_cuts  # noqa: E402  entries auto-sleep ended, not the user (2026-12-14)
import event_shorts  # noqa: E402  Haiku short names for event titles, shared with the TUI (2026-11-12)

# Event titles wider than this get a Haiku short name (lib/event_shorts.py), the
# same budget as the TUI's narrow pane; the phone row has about the same room.
EVENT_SHORT_COLS = event_shorts.DEFAULT_COLS


# ---------------------------------------------------------------------------
# Read caches (2026-12-16, "janus mobile: /api/log and /api/done-current take
# 3.5-4.5s, past-day timeline 6.5s"). Profile that day: a full today build was
# 1.1 s (Toggl 0.22, calendar subprocesses 0.12 warm, ten serial 0分 reads
# 0.37, habit strip 0.29), a past day 3.8-4.2 s whenever gcal's 5-minute file
# cache had lapsed (the whole cold cost is that one calendar fetch), and the
# page's lite + full pair each paid its own Toggl read out of a shared
# 1-token/s bucket. Rules:
#   - every POST /api/* this server handles drops everything (_invalidate_reads,
#     before the handler and again after it), so a build that overlapped a
#     write is never stored and never joined by a later request;
#   - a TTL bounds what a write made elsewhere (dtd, the terminal) can hide;
#   - a payload that is degraded or behind a queued write is never stored.
# Off under pytest unless a test turns it on: the suites monkeypatch the
# fetchers and expect two GETs in one test to differ.
# ---------------------------------------------------------------------------
READ_CACHE_ON: bool | None = None       # None = on outside pytest
TL_TTL_TODAY_SEC = 5.0
TL_TTL_PAST_SEC = 20.0
TOGGL_WINDOW_TTL_SEC = 5.0


def _read_cache_on() -> bool:
    if READ_CACHE_ON is not None:
        return READ_CACHE_ON
    return "pytest" not in sys.modules


class _Flight:
    """TTL cache + single flight. get(key, ttl, build): a stored value younger
    than `ttl` (aged from when its build STARTED, since that is how old its
    data is) is returned; otherwise concurrent callers of one key share one
    build() and its exception. invalidate() starts a new generation: nothing
    stored before it is served, a build in flight across it is not stored,
    and a caller arriving after it never joins that build."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._gen = 0
        self._done: dict = {}      # key -> (started monotonic, value)
        self._flying: dict = {}    # (gen, key) -> Future

    def invalidate(self) -> None:
        with self._lock:
            self._gen += 1
            self._done.clear()

    def get(self, key, ttl: float, build, keep=None):
        if not _read_cache_on():
            return build()
        with self._lock:
            hit = self._done.get(key)
            if hit is not None and time.monotonic() - hit[0] < ttl:
                return hit[1]
            gen = self._gen
            fut = self._flying.get((gen, key))
            owner = fut is None
            if owner:
                fut = self._flying[(gen, key)] = concurrent.futures.Future()
        if not owner:
            return fut.result()
        started = time.monotonic()
        try:
            val = build()
        except BaseException as e:
            with self._lock:
                self._flying.pop((gen, key), None)
            fut.set_exception(e)
            raise
        try:
            ok = ttl > 0 and (keep is None or bool(keep(val)))
        except Exception:  # noqa: BLE001 -- a failed check just means "do not store"
            ok = False
        with self._lock:
            self._flying.pop((gen, key), None)
            if ok and self._gen == gen:
                self._done[key] = (started, val)
        fut.set_result(val)
        return val


_READS = _Flight()       # timeline payloads + raw Toggl windows; dropped on every write
_CAL_FLIGHT = _Flight()  # one synchronous calendar fetch per day at a time (never stores)
_BG = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="janus-bg")


def _invalidate_reads() -> None:
    _READS.invalidate()


def _shorten_events(events: list[dict]) -> None:
    """Attach ev["short"] to wide-titled events (2026-11-12, JM: "make it so that
    haiku will shorten the event titles ... serverside so it's common across CLI
    and iOS"). Cached shorts apply now; misses fill on a daemon thread so this
    request never waits on Haiku — the phone polls every 60 s and the web page
    refreshes, so they show up on the next pass. Keyed on raw_title, exactly
    what the TUI hashes, so both surfaces agree."""
    try:
        event_shorts.shorten_async(events, EVENT_SHORT_COLS, title_key="raw_title")
    except Exception as e:  # noqa: BLE001 -- decoration; the timeline must still ship
        print("WARN event shorts:", e, file=sys.stderr)
TASK_QUEUE = state_paths.TASK_QUEUE
_POINTS_BRACKET_RE = re.compile(r"\[(\d+)\]")


def _clean_annotations(s: str) -> str:
    """Strip dtd/Todoist annotations: (30) time, [40] points, {60} estimate,
    and any trailing @project tag — leaving the bare task name. Mirrors
    tools/tg/janus.py's own copy."""
    s = re.sub(r"\s*\(\d+\)", "", s)
    s = re.sub(r"\s*\[\d+\]", "", s)
    s = re.sub(r"\s*\{\d+\}", "", s)
    s = re.sub(r"\s*@\S+", "", s)
    return s.strip()


def _norm_key(s: str) -> str:
    """Normalization key tolerant of dash/whitespace/case drift between the
    Toggl timer name and the task content. Mirrors janus.py's own copy and
    did-fast's _norm."""
    return re.sub(r"[\s\-—–]+", " ", _clean_annotations(s)).strip().lower()


# None = STATE_DIR/completed-today.json, resolved per call (tests move STATE_DIR).
COMPLETED_TODAY: Path | None = None


def _dtd_done_points(today: _dt.date) -> dict[str, int]:
    """{normalized name: 分} for everything closed today via dtd/did-fast
    (completed-today.json): its recorded points, else a plain 0₦ habit's
    row-2 weight. Lets a timer entry whose task was completed in dtd show as
    logged with its 分 instead of minutes, and stops a second swipe-log
    double-crediting it (JM 2026-10-26)."""
    try:
        data = json.loads((COMPLETED_TODAY or STATE_DIR / "completed-today.json").read_text())
    except Exception:
        return {}
    if data.get("date") != today.isoformat():
        return {}
    pts = data.get("points") or {}
    out: dict[str, int] = {}
    for n in data.get("names") or []:
        v = pts.get(n)
        if not isinstance(v, (int, float)) or not v:
            try:
                from neon.rates import zero_n_done_points
                v = zero_n_done_points(n)
            except Exception:
                v = None
        if v:
            out[_norm_key(n)] = int(v)
    return out


def _dtd_done_times(today: _dt.date) -> dict[str, float]:
    """{normalized name: completion epoch} from completed-today.json."""
    try:
        data = json.loads((COMPLETED_TODAY or STATE_DIR / "completed-today.json").read_text())
    except Exception:
        return {}
    if data.get("date") != today.isoformat():
        return {}
    return {_norm_key(n): t for n, t in (data.get("done_at") or {}).items()}


def _resolvable_points(desc: str, registered: set[str] | None = None) -> int | None:
    """The points value did-fast would resolve for `desc` on its own — an
    inline [N] already in `desc` itself, or a [N] on a matching OPEN task in
    the cached task queue (same file did-fast's own Todoist-content lookup
    reads). None when neither exists, meaning did-fast would fall back to
    minutes-as-points (the variable-task path) rather than the task's real
    value. Mirrors tools/tg/janus.py's own _resolvable_points verbatim —
    2026-08-15: mobile's swipe-to-log lacked this pre-check entirely, so a
    dtd-started task worth e.g. [30] silently risked being credited by raw
    elapsed minutes instead, if did-fast's own fuzzy Todoist word-overlap
    match (Step 5, threshold 0.6/0.4) didn't independently re-find the same
    task. This exact-normalized-key match against the SAME cache dtd itself
    populates is strictly more reliable than re-deriving the match via fuzzy
    text search after the fact.

    GUARD (2026-08-15, caught before ever shipping): a registered 0n/1n+
    habit (e.g. "0l", "0g") routes through did-fast's REGISTRY match (Steps
    1-4 / 1n) entirely by name — [N]/points are not part of that path at
    all, and a habit's own 0neon/1neon Todoist reminder card can carry an
    unrelated [N] of its own (verified live: "0l"'s cached card resolved to
    20, which is not what its 0n column write means). Passing that [N]
    through would get stripped as an annotation before did-fast's registry
    lookup, silently swapping the real elapsed-minutes duration for nothing
    useful. So: never resolve/override for a description that names a
    registered habit — pass `registered` (registered_habit_names()) to skip
    recomputing it per call from build_timeline's per-row loop; computed
    fresh here if omitted (log_entry/done_current's single-call use)."""
    if registered is None:
        registered = registered_habit_names()
    if _norm_key(desc) in registered:
        return None
    # A split task ("[30] @h335 [10] @i9", lib/fen_split.py) resolves to its
    # TOTAL here; did-fast itself splits the credit per domain.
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


def _ledger_path(day: _dt.date) -> Path:
    return STATE_DIR / f"janus-mobile-logged-{day.isoformat()}.json"


def _ledger(day: _dt.date) -> dict:
    try:
        return json.loads(_ledger_path(day).read_text())
    except Exception:
        return {}


def _ledger_add(day: _dt.date, entry_id: str, note: str) -> None:
    d = _ledger(day)
    d[str(entry_id)] = note
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _ledger_path(day).with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False))
    tmp.replace(_ledger_path(day))


def _points_path(day: _dt.date) -> Path:
    return STATE_DIR / f"janus-mobile-points-{day.isoformat()}.json"


def _logged_points(day: _dt.date) -> dict:
    """Sidecar to the ledger (2026-10-26, iOS "once it is logged the right
    should show number of points"): entry id → {"points": Σ分 credited,
    "credits": [{"col", "points"}]}. Kept apart from the ledger so its
    id → note format (membership checks everywhere) stays untouched."""
    try:
        return json.loads(_points_path(day).read_text())
    except Exception:
        return {}


def _logged_view(day: _dt.date) -> tuple[dict, dict]:
    """(ledger, points) with lib/entry_points.py on top: an entry logged in
    dtd, the terminal or on the other machine reads as logged here, and an
    undone one reads as open. For display and the double-credit guard; the
    edit checks stay on the plain ledger, this host's own."""
    ledger, pts = dict(_ledger(day)), dict(_logged_points(day))
    # The terminal janus's own per-entry record (its _entry_pts, same dir):
    # rows it logged before lib/entry_points.py existed carry points only
    # here, and the CLI shows them (JM 2026-11-07: "the log to work like it
    # does in cli"). The shared ledger still wins below.
    for eid, v in _cli_entry_points(day).items():
        if isinstance(v, (int, float)):
            ledger.setdefault(eid, "logged in janus")
            pts[eid] = {"points": int(v), "credits": (pts.get(eid) or {}).get("credits") or []}
    # A dtd split's part shows its 分 on the row but is not a completion
    # (lib/entry_points.py): only a base record ledgers the entry.
    base = entry_points.logged_for_day(day)
    for eid, v in entry_points.for_day(day).items():
        if v is None:
            ledger.pop(eid, None)
            pts.pop(eid, None)
        else:
            if base.get(eid) is not None:
                ledger.setdefault(eid, "logged elsewhere")
            elif eid in base:
                ledger.pop(eid, None)      # undone; its split parts remain
            pts[eid] = {"points": v, "credits": (pts.get(eid) or {}).get("credits") or []}
    return ledger, pts


def _cli_entry_points(day: _dt.date) -> dict:
    """{Toggl id: 分} the terminal janus recorded for `day`
    (tools/tg/janus.py _entry_pts_path: janus-entry-points-<day>.json)."""
    try:
        d = json.loads((STATE_DIR / f"janus-entry-points-{day.isoformat()}.json").read_text())
    except Exception:
        return {}
    return {str(k): v for k, v in d.items()} if isinstance(d, dict) else {}


def _logged_points_add(day: _dt.date, entry_id: str, points: int | None,
                       credits: list[dict]) -> None:
    d = _logged_points(day)
    d[str(entry_id)] = {"points": points, "credits": credits}
    # did-fast's own record wins: this total can be a minutes fallback.
    if points is not None and str(entry_id) not in entry_points.logged_for_day(day):
        entry_points.record(day, {str(entry_id): points}, "mobile")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _points_path(day).with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False))
    tmp.replace(_points_path(day))


# 0分 column letter → the domain name the toast shows ("+12 hcb · +5 0g").
# Same letters as did-fast's LABEL_TO_0FEN; names as the dashboard's FEN_COLS.
FEN_COL_LABELS = {"P": "-1n", "Q": "0g", "R": "i9", "S": "m5x2", "T": "个",
                  "U": "hcmc", "V": "hcm", "W": "hcb", "X": "xk", "Y": "s897"}


def _credits(data: dict | None) -> list[dict]:
    """Where did-fast says the 分 went, merged per column, in order:
    [{"col": "hcb", "points": 12}, {"col": "0g", "points": 5}]. Reads the
    per-result "0fen" (0分 append), "curly_q" ({N} → 0g), "hcbi" (hcbp pts /
    hcbi-habit minutes, both summed into 0分!W) and, for a bare 0₦ habit
    whose credit is Excel's own formula, the habit's rate points (or its
    written value) under the habit's name."""
    out: dict[str, int] = {}

    def add(col: str, pts) -> None:
        try:
            n = int(pts)
        except (TypeError, ValueError):
            return
        if n:
            out[col] = out.get(col, 0) + n

    for r in (data or {}).get("results") or []:
        if not isinstance(r, dict):
            continue
        got = False
        fen = r.get("0fen")
        if isinstance(fen, dict):
            col = str(fen.get("col") or "")
            add(FEN_COL_LABELS.get(col, col), (fen.get("points") or 0) + (fen.get("bonus") or 0))
            # A multi-domain split's other columns (lib/fen_split.py).
            for x in fen.get("extra") or []:
                if isinstance(x, dict):
                    xc = str(x.get("col") or "")
                    add(FEN_COL_LABELS.get(xc, xc), x.get("points") or 0)
            got = True
        if r.get("curly_q"):
            add("0g", r["curly_q"])
            got = True
        hc = r.get("hcbi")
        # hcbi-routed points ("pts") always count: an @hcbp #xk87 item also
        # carries a 0fen bonus (did-fast XK87_TAG, the #xk87 1分/min). Only
        # an hcbi MINUTES write (bball) is already priced by its 0fen.
        if isinstance(hc, dict) and hc.get("pts") is not None:
            add("hcb", hc["pts"]); got = True
        elif isinstance(hc, dict) and not got and hc.get("mins") is not None:
            add("hcb", hc["mins"]); got = True
        if not got and r.get("step") == "0n" and r.get("value") is not None:
            name = str(r.get("name") or "0n")
            v = r.get("value")
            try:
                rate = _habit_rate_points(name, int(v))
            except Exception:
                rate = None
            add(name, rate if rate is not None else v)
    return [{"col": c, "points": p} for c, p in out.items()]


def _credited_total(credits: list[dict], fallback: int | None) -> int | None:
    return sum(c["points"] for c in credits) if credits else fallback


def _parse_day(s) -> _dt.date | None:
    """The client's "date" (YYYY-MM-DD) on a past-day write; None = today."""
    if not s:
        return None
    try:
        d = _dt.date.fromisoformat(str(s)[:10])
    except ValueError:
        return None
    return None if d >= _dt.datetime.now(_tz()).date() else d


def _parse_iso(s: str) -> _dt.datetime:
    return _dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(_tz())


def _fetch_today(day: _dt.date | None = None) -> list[dict]:
    """Entries clipped to one day — today by default, or `day` for the
    back/forward day navigation (2026-10-18)."""
    now = _dt.datetime.now(_tz())
    today = day or now.date()
    # Toggl's start_date/end_date filter is UTC-based and end-exclusive, so
    # a [today-1, today+1) window ends at 00:00 UTC = 17:00 PDT / 16:00 PST
    # and silently drops every later entry INCLUDING the running timer (bug
    # 2026-09-24: the timeline showed nothing after 15:45 while five real
    # entries and the live timer existed). Same +2 widening _get_entry and
    # toggl_api.trim_range already use; the date clip below discards the
    # extra day's entries.
    # One Toggl read serves the page's concurrent lite + full builds
    # (2026-12-16): each used to spend its own token from the shared 1/s
    # bucket. Read-only below; _get_entry (mutations) always asks Toggl.
    raw = _READS.get(("toggl", today), TOGGL_WINDOW_TTL_SEC, lambda: toggl_api.get_entries(
        start_date=(today - _dt.timedelta(days=1)).isoformat(),
        end_date=(today + _dt.timedelta(days=2)).isoformat()) or [])
    day_start = _dt.datetime.combine(today, _dt.time(0, 0), _tz())
    # Live edge on today; a past day is complete, so clip at its midnight.
    clip_end = min(now, day_start + _dt.timedelta(days=1))
    out = []
    for e in raw:
        try:
            st = _parse_iso(e["start"])
        except Exception:
            continue
        running = (e.get("duration") or 0) < 0 or not e.get("stop")
        en = now if running else _parse_iso(e["stop"])
        # keep the part that falls inside the viewed day
        if en.date() < today or st.date() > today:
            continue
        st_c, en_c = max(st, day_start), min(en, clip_end)
        if en_c <= st_c:
            continue
        code = PROJECT_NAMES.get(e.get("project_id") or 0, "")
        out.append({
            "id": str(e.get("id")),
            "desc": e.get("description") or "(no description)",
            "project": code,
            "color": COLORS.get(code, DEFAULT_COLOR),
            "tags": list(e.get("tags") or []),   # a copy: `raw` may be shared
            "at": e.get("at"),
            "start": st_c, "end": en_c, "running": running,
        })
    out.sort(key=lambda r: r["start"])
    entry_points.link(out)
    return out


def _safe_title(title: str) -> str:
    """did-fast.py and tg-fast.py both split multi-item input on
    [,;，；] — an event title with a comma ("CosmosDB Deprecation, Part 3")
    would otherwise silently become two bogus items (the exact bug
    tools/tg/janus.py's _safe_event_title fixed 2026-07-29). Mirrors that
    function verbatim."""
    return re.sub(r"\s+", " ", re.sub(r"[,;，；]", " ", title or "")).strip()


def gcal_project_code(event: dict) -> str:
    """Mirrors tools/tg/janus.py's gcal_project_code verbatim."""
    title_lower = (event.get("title") or "").lower()
    if "m5x2" in title_lower:
        return "m5x2"
    code = CALENDAR_PROJECT_MAP.get(event.get("calendar", ""))
    if code:
        return code
    for keywords, kw_code in EVENT_KEYWORDS:
        if any(kw in title_lower for kw in keywords):
            return kw_code
    return ""


def _norm_meeting_title(s: str) -> str:
    return _safe_title(s).lower()


TRACKED_EARLY_START_MIN = 15  # mirrors janus.py's own constant


def _event_covered(ev: dict, entries: list[dict]) -> bool:
    """True if ANY Toggl entry today overlaps this event's window at all —
    mirrors janus.py's _event_covered. Deliberately NOT porting janus.py's
    fuller _event_reclaimable (a covered-but-swallowed-by-a-runaway-clock
    recovery path) — out of scope for the mobile MVP; a covered event just
    stays hidden here rather than offering to reclaim it."""
    return any(e["start"] < ev["end_dt"] and e["end"] > ev["start_dt"] for e in entries)


def _event_tracked(ev: dict, entries: list[dict]) -> bool:
    """A same-titled Toggl entry is already tracking THIS event instance —
    mirrors janus.py's _event_tracked. Without this, an event you already
    started a running timer for up to TRACKED_EARLY_START_MIN early still
    shows as untracked; swiping it would fire an un-backdated tg-fast start
    that stops your real running timer and starts a duplicate."""
    t = _norm_meeting_title(ev.get("title") or "")
    if not t:
        return False
    for e in entries:
        if _norm_meeting_title(e.get("desc") or "") != t:
            continue
        if e["start"] < ev["end_dt"] and e["end"] > ev["start_dt"]:
            return True
        if (e.get("running")
                and 0 <= (ev["start_dt"] - e["start"]).total_seconds()
                <= TRACKED_EARLY_START_MIN * 60):
            return True
    return False


CAL_FETCH_TIMEOUT_SEC = 10  # per source; see _fetch_calendar_source
CAL_FAIL_COOLDOWN_SEC = 120  # after a timeout/failure, skip retrying this
# source for this long — outlook_client has been observed FAILING EVERY
# CALL from ix's daemon environment (2026-08-14), and this app's timeline
# reloads on every swipe action, so without a cooldown a known-broken
# source taxes every single page load with the full CAL_FETCH_TIMEOUT_SEC
# wait for nothing. Cleared immediately on the next success, so a source
# that recovers isn't held back by a stale cooldown.
_CAL_FAIL_UNTIL: dict[str, float] = {}


def _fetch_calendar_source(client_name: str, day_start: _dt.datetime,
                           day_end: _dt.datetime) -> list[dict]:
    """Fetch one calendar source (gcal_client or outlook_client) in a
    SEPARATE PROCESS with a hard kill-on-timeout.

    Discovered live (2026-08-14): outlook_client.list_events()'s own
    internal `mcp.call_tool(..., timeout=15)` does NOT reliably enforce that
    timeout from this daemon's environment — a direct call hung 25s+ with no
    error, which took the ENTIRE daemon down (its dev-server default is
    single-threaded, so one wedged request blocks every other endpoint
    behind it, gap-fill/log/edit included, not just calendar rows). A Python
    thread can't be forcibly killed once it's stuck in a hung network call,
    so a thread-based timeout would just abandon the hang in place — it
    would stop blocking THIS request but the leaked thread (and, at
    high-enough request volume, eventually every thread in the pool) stays
    stuck forever. A subprocess CAN be killed outright: subprocess.run's own
    `timeout=` reliably terminates the child, so a hang here costs at most
    CAL_FETCH_TIMEOUT_SEC and leaks nothing. Records/clears a cooldown on
    failure/success (see CAL_FAIL_COOLDOWN_SEC) — _fetch_calendar_raw is the
    one that actually SKIPS a source during its cooldown, so this function
    can still be called directly (e.g. from tests) without that gate."""
    script = (
        "import sys, json, datetime\n"
        f"import {client_name}\n"
        f"s = datetime.datetime.fromisoformat({day_start.isoformat()!r})\n"
        f"e = datetime.datetime.fromisoformat({day_end.isoformat()!r})\n"
        f"evs = {client_name}.list_events(s, e)\n"
        "for ev in evs:\n"
        "    ev['start_dt'] = ev['start_dt'].isoformat()\n"
        "    ev['end_dt'] = ev['end_dt'].isoformat()\n"
        "print(json.dumps(evs))\n"
    )
    try:
        proc = subprocess.run(
            ["/usr/bin/python3", "-c", script],
            capture_output=True, text=True, timeout=CAL_FETCH_TIMEOUT_SEC,
            cwd=str(Path.home() / "i446-monorepo/tools/tg"))
    except subprocess.TimeoutExpired:
        print(f"WARN {client_name} fetch timed out after {CAL_FETCH_TIMEOUT_SEC}s",
              file=sys.stderr)
        _CAL_FAIL_UNTIL[client_name] = time.time() + CAL_FAIL_COOLDOWN_SEC
        return []
    if proc.returncode != 0:
        print(f"WARN {client_name} fetch failed:", proc.stderr.strip()[-300:], file=sys.stderr)
        _CAL_FAIL_UNTIL[client_name] = time.time() + CAL_FAIL_COOLDOWN_SEC
        return []
    try:
        raw = json.loads(proc.stdout)
    except Exception as e:
        print(f"WARN {client_name} fetch: bad output ({e}):", proc.stdout[:200], file=sys.stderr)
        _CAL_FAIL_UNTIL[client_name] = time.time() + CAL_FAIL_COOLDOWN_SEC
        return []
    for ev in raw:
        ev["start_dt"] = _parse_iso(ev["start_dt"])
        ev["end_dt"] = _parse_iso(ev["end_dt"])
    _CAL_FAIL_UNTIL.pop(client_name, None)
    return raw


def _fetch_calendar_raw(day_start: _dt.datetime, day_end: _dt.datetime) -> list[dict]:
    """Both calendar sources, fetched concurrently (each in its own
    subprocess — see _fetch_calendar_source) so a slow/hung one doesn't
    double the wait, deduped by (title, start, end) to collapse the same
    meeting mirrored across gcal and outlook. Best-effort: a source that's
    unavailable or fails just contributes nothing. A source still inside its
    post-failure cooldown (CAL_FAIL_COOLDOWN_SEC) is skipped outright — no
    subprocess spawned, no wait — rather than re-paying the full
    CAL_FETCH_TIMEOUT_SEC on every single timeline reload for a source
    that's already known to be down right now."""
    now = time.time()
    sources = [n for n, mod in (("gcal_client", gcal_client),
                                ("outlook_client", outlook_client))
              if mod is not None and _CAL_FAIL_UNTIL.get(n, 0) <= now]
    raw: list[dict] = []
    if sources:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(sources)) as pool:
            futs = {pool.submit(_fetch_calendar_source, name, day_start, day_end): name
                   for name in sources}
            for fut in concurrent.futures.as_completed(futs):
                try:
                    raw += fut.result()
                except Exception as e:
                    print(f"WARN {futs[fut]} fetch:", e, file=sys.stderr)
    raw.sort(key=lambda e: e["start_dt"])
    seen = set()
    deduped = []
    for e in raw:
        k = ((e.get("title") or "").strip().lower(), e["start_dt"], e["end_dt"])
        if k in seen:
            continue
        seen.add(k)
        deduped.append(e)
    return deduped


# In-process copy of the raw calendar, stale-while-revalidate (2026-12-16).
# gcal_client's own file cache lasts 5 minutes; once it lapses the fetch is a
# live Google call in a fresh interpreter, 3.4 s measured, and a past day paid
# it on nearly every visit. (fresh, stale-ok) seconds: younger than fresh is
# served as is; younger than stale-ok is served and refreshed behind the
# request; older or absent is fetched in line, once per day at a time.
# Today's stale-ok equals gcal's own TTL, so an idle phone still gets a fresh
# calendar on its first load. Hidden events are filtered after this, so a
# swipe-delete shows at once; no write on this server changes the raw list.
CAL_SWR_TODAY_SEC = (60.0, 300.0)
CAL_SWR_PAST_SEC = (1800.0, 86400.0)
_CAL_CACHE: dict = {}          # day -> (fetched epoch, raw events)
_CAL_REFRESHING: set = set()
_CAL_LOCK = threading.Lock()


def _cal_cooling() -> bool:
    now = time.time()
    return any(until > now for until in _CAL_FAIL_UNTIL.values())


def _calendar_refresh(day: _dt.date, day_start: _dt.datetime, day_end: _dt.datetime) -> list[dict]:
    raw = _fetch_calendar_raw(day_start, day_end)
    # A source that failed or is cooling down gave nothing: not worth keeping.
    if not _cal_cooling():
        with _CAL_LOCK:
            _CAL_CACHE[day] = (time.time(), raw)
            cutoff = time.time() - CAL_SWR_PAST_SEC[1]
            for k in [k for k, v in _CAL_CACHE.items() if v[0] < cutoff]:
                del _CAL_CACHE[k]
    return raw


def _calendar_raw_cached(day: _dt.date, day_start: _dt.datetime,
                         day_end: _dt.datetime) -> list[dict]:
    if not _read_cache_on():
        return _fetch_calendar_raw(day_start, day_end)
    fresh, stale_ok = (CAL_SWR_TODAY_SEC if day >= _dt.datetime.now(_tz()).date()
                       else CAL_SWR_PAST_SEC)
    with _CAL_LOCK:
        hit = _CAL_CACHE.get(day)
        age = time.time() - hit[0] if hit else None
        refresh = hit is not None and fresh <= age < stale_ok and day not in _CAL_REFRESHING
        if refresh:
            _CAL_REFRESHING.add(day)
    if refresh:
        def bg():
            try:
                _calendar_refresh(day, day_start, day_end)
            except Exception as e:  # noqa: BLE001 -- the stale copy stays
                print("WARN calendar refresh:", e, file=sys.stderr)
            finally:
                with _CAL_LOCK:
                    _CAL_REFRESHING.discard(day)
        _BG.submit(bg)
    if hit is not None and age < stale_ok:
        return hit[1]
    return _CAL_FLIGHT.get(("cal", day), 0, lambda: _calendar_refresh(day, day_start, day_end))


# Deleted/hidden calendar events (2026-10-25: "I should be able to swipe left
# on calendar events as well to delete them"). Same store and key as the
# terminal janus (tools/tg/janus.py HIDDEN_EVENTS / _hidden_event_key), so a
# hide from either surface hides it on both: (title lower, start iso, end iso).
HIDDEN_EVENTS = Path.home() / ".local/state/jm/janus-hidden-events.json"
HIDDEN_EVENTS_KEEP_DAYS = 30

# Outlook "Do Not Schedule" holds ("DNS", "Dns - Work") are calendar hygiene,
# not meetings: never a row, never a meeting title. Mirrors tools/tg/janus.py's
# _is_dns_hold verbatim (JM 2026-11-09). Not a prefix match — "DNS migration
# review" would be a real meeting.
_DNS_HOLD = re.compile(r"^\s*dns(?:\s*[-–—:·|]\s*\S.*)?\s*$", re.IGNORECASE)


def _is_dns_hold(title: str | None) -> bool:
    return bool(_DNS_HOLD.match(title or ""))


def _hidden_event_keys() -> set:
    try:
        data = json.loads(HIDDEN_EVENTS.read_text())
    except (OSError, ValueError):
        return set()
    return {tuple(k) for k in data.get("hidden", []) if isinstance(k, list) and len(k) == 3}


def _event_key(title: str, start_iso: str, end_iso: str) -> tuple:
    return ((title or "").strip().lower(), start_iso, end_iso)


def _hide_event_key(key: tuple) -> None:
    keys = _hidden_event_keys() | {key}
    cutoff = (_dt.datetime.now(_tz()).date() - _dt.timedelta(days=HIDDEN_EVENTS_KEEP_DAYS)).isoformat()
    keep = [list(k) for k in sorted(keys) if k[1] >= cutoff]
    HIDDEN_EVENTS.parent.mkdir(parents=True, exist_ok=True)
    HIDDEN_EVENTS.write_text(json.dumps({"hidden": keep}))


def delete_calendar_event(title: str, start_iso: str, end_iso: str,
                          event_id: str = "", calendar_id: str = "",
                          hide_only: bool = False) -> dict:
    """Swipe-left delete on an event row. Google-hosted events (an id and a
    calendar that isn't the read-only Outlook ICS import) are deleted from the
    calendar via the API, sendUpdates='none' like the terminal's ^X; Outlook
    rows can't be deleted from here, so they're hidden from janus only. Either
    way the hide key is written, so the row leaves at once even while the
    calendar fetch is cached and a mirrored copy can't resurface it.

    hide_only=True (2026-11-12: JM "swipe left should hide from janis only")
    is the iOS swipe: never touches the calendar, just writes the hide key
    and reports mode "hidden" even for a Google-hosted event. The terminal
    janus and the web page keep the default (real delete)."""
    if not title or not start_iso or not end_iso:
        return {"ok": False, "error": "title, start_iso, end_iso required"}
    mode = "hidden"
    if not hide_only and event_id and calendar_id \
            and not calendar_id.endswith("@import.calendar.google.com") \
            and gcal_client is not None:
        try:
            gcal_client.delete_event(calendar_id, event_id)
            mode = "deleted"
        except Exception as e:  # noqa: BLE001 -- fall back to the local hide
            print(f"WARN delete_event {event_id}: {e}", file=sys.stderr)
    _hide_event_key(_event_key(title, start_iso, end_iso))
    return {"ok": True, "mode": mode}


def _filter_events(raw: list[dict], entries: list[dict]) -> list[dict]:
    """Raw calendar events → ones actually worth showing as a convertible
    row: not all-day, not transparent ("free" holds), not already
    covered/tracked by a real Toggl entry. Pure — no I/O — so it's testable
    without touching the calendar sources at all."""
    now = _dt.datetime.now(_tz())
    hidden = _hidden_event_keys()
    out = []
    for ev in raw:
        if ev.get("all_day") or ev.get("transparency") == "transparent":
            continue
        if _is_dns_hold(ev.get("title")):
            continue
        if _event_key(ev.get("title") or "", ev["start_dt"].isoformat(), ev["end_dt"].isoformat()) in hidden:
            continue
        if _event_covered(ev, entries) or _event_tracked(ev, entries):
            continue
        code = gcal_project_code(ev)
        out.append({
            "title": _safe_title(ev.get("title") or "(no title)"),
            "start_dt": ev["start_dt"], "end_dt": ev["end_dt"],
            "code": code, "color": COLORS.get(code, DEFAULT_COLOR),
            "is_past": ev["end_dt"] <= now,
            "started": ev["start_dt"] <= now,
            "raw_title": ev.get("title") or "",
            "event_id": ev.get("id") or "", "calendar_id": ev.get("calendar_id") or "",
        })
    return out


def _fetch_events_today(entries: list[dict], day: _dt.date | None = None) -> list[dict]:
    today = day or _dt.datetime.now(_tz()).date()
    day_start = _dt.datetime.combine(today, _dt.time(0, 0), _tz())
    day_end = day_start + _dt.timedelta(days=1)
    raw = _calendar_raw_cached(today, day_start, day_end)
    # Remember the day's meeting titles BEFORE tracked ones are filtered out:
    # an entry titled like one is a meeting for the speedy-meeting rule.
    _MEETING_TITLES[today] = {_norm_meeting_title(ev.get("title") or "")
                              for ev in raw if not ev.get("all_day")
                              and ev.get("transparency") != "transparent"
                              and not _is_dns_hold(ev.get("title"))} - {""}
    return _filter_events(raw, entries)


# {day: normalized calendar-event titles} from the last full timeline fetch
# (2026-10-22). log_entry/done_current only get a description, and re-fetching
# both calendars per swipe would cost up to CAL_FETCH_TIMEOUT_SEC; the phone
# always loads the timeline before it can swipe, so this is already warm.
_MEETING_TITLES: dict = {}


def _is_meeting(desc: str, day: _dt.date | None = None) -> bool:
    day = day or _dt.datetime.now(_tz()).date()
    t = _norm_meeting_title(desc or "")
    return bool(t) and t in _MEETING_TITLES.get(day, set())


def _speedy_meeting_pts(desc: str, minutes, is_meeting: bool | None = None,
                        day: _dt.date | None = None) -> int | None:
    """30 / 60 for a 25 / 50-min MEETING (Outlook speedy meetings end 5 min
    early; JM 2026-10-22: "logging a 25m meeting should be marked as worth
    30"), else None. The rule itself is lib/neon/rates.py, shared with the
    CLI; this only decides "is it a meeting": a calendar event (callers pass
    is_meeting=True) or an entry titled like one of the day's events."""
    pts = speedy_meeting_points(minutes)
    if pts is None:
        return None
    if is_meeting is None:
        is_meeting = _is_meeting(desc, day)
    return pts if is_meeting else None


def _hhmm_span_min(start: _dt.datetime, end: _dt.datetime) -> int:
    """Minutes as did-fast reads the HHMM-HHMM range it is handed."""
    return ((end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)) % 1440


def _split_gaps_around_events(gaps: list[dict], events: list[dict]) -> list[dict]:
    """Carve each event's own window out of any gap it falls inside —
    mirrors tools/tg/janus.py's _split_gaps_around_events. Operates on plain
    (start_dt, end_dt) gap dicts (see _raw_gaps), same shape the caller
    builds."""
    if not events:
        return gaps
    out = []
    for g in gaps:
        segments = [(g["start_dt"], g["end_dt"])]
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
        out += [{"start_dt": s, "end_dt": e} for s, e in segments]
    return out


def _split_gap_at_boundaries(start_dt: _dt.datetime, end_dt: _dt.datetime,
                             day0: _dt.datetime) -> list[tuple]:
    """Split [start_dt, end_dt) at every 地支 block boundary it crosses, so
    a divider can land BETWEEN the pieces instead of the whole span
    rendering as one gap with dividers stacked before/after it."""
    cuts = sorted(day0 + _dt.timedelta(hours=h) for h, _ in BLOCKS
                 if start_dt < day0 + _dt.timedelta(hours=h) < end_dt)
    pts = [start_dt] + cuts + [end_dt]
    return [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]


def _ritual_pts() -> dict[str, int]:
    try:
        rj = json.loads(RITUALS_CFG.read_text())
        return {r["emoji"]: int(r["points"]) for r in rj["rituals"]}
    except Exception:
        return dict(_RITUAL_PTS_FALLBACK)


_HABIT_HEADER_CACHE: dict[str, list] = {}


def _habit_strip(today: _dt.date) -> dict | None:
    """The janus habit strip for the phone (JM 2026-11-10: "for janus CLI
    and iOS ... only show the -1n tasks that are not done, as well as ...
    the total number of calories eaten today on the hcb line"), as two
    lines of {"text","bg"} chips the web page and the iOS app draw as-is:
    line 1 = YTD standings owed, the year's hcb:io standing, still-pending
    0₦ habit names, "ص N";
    line 2 = Daily Dozen categories behind, the hcb standing, "kcal N".
    Rules live in lib/habit_strip.py (the terminal's own loop is
    test-pinned; lib/test_habit_strip.py keeps the two in parity).

    Seven excel-http round trips (0n row lookup, header once per process,
    today's row, YTD cells, the hcbi row lookup, this week's hcbi E:AA
    block and hcbi!X388) plus the hcbi!U kcal read, all
    on the non-lite today pass only. Any failure drops the whole strip
    (None) rather than a partial one. Divergence from the terminal, on
    purpose for v1: no deferred-card / block-snooze hiding of pending names
    (that needs the dtd task cache's card ids, which this server has no
    use for otherwise)."""
    try:
        from neon import excel
        import habit_strip as hs
        ds = f"{today.month}/{today.day}"
        row = excel.lookup_row("0n", ds)
        if not row:
            return None
        hdr = _HABIT_HEADER_CACHE.get("0n")
        if hdr is None:
            r = excel.read_range("0n", "D1:AS1")
            if not r.get("ok"):
                return None
            hdr = (r.get("rows") or [[]])[0]
            _HABIT_HEADER_CACHE["0n"] = hdr
        r = excel.read_range("0n", f"D{row}:AS{row}")
        if not r.get("ok"):
            return None
        parsed = hs.parse_habit_row(hdr, (r.get("rows") or [[]])[0])
        ytd: dict[str, float | None] = {}
        r = excel.read_range("0n", "AQ375:AS375")
        if r.get("ok"):
            for name, v in zip(hs.HABIT_YTD_NAMES, (r.get("rows") or [[]])[0]):
                ytd[name] = hs._num(v)
        # This hcb week's (Thu..today) hcbi day rows, E:AA in one block: the Daily
        # Dozen and the hcb:io chip are weekly sums (JM 2026-12-12), computed
        # by hs.week_standing as the sheet's own formulas would over the
        # week. Day rows are contiguous, so Thursday is `dow` rows up.
        dozen, hcb_total, hcb_year, caf = [], None, None, None
        hrow = excel.lookup_row("hcbi", ds)
        if hrow:
            dow = (today - hs.week_start(today)).days
            r = excel.read_range("hcbi", f"E{max(hs.FIRST_DAY_ROW, hrow - dow)}:AA{hrow}")
            if r.get("ok"):
                days = hs.week_days_from_e_aa(r.get("rows") or [], today)
                wk, hcb_total, _ = hs.week_standing(days, _dt.datetime.now(_tz()).date())
                caf = hs.week_caf(days)                 # its own chip, out of hcb:io (JM 2026-12-14)
                dozen = hs.dozen_owed(wk, len(days))      # numbered chips, gone once the week is met (JM 2026-12-16)
                # The year's hcb:io standing for line 1 (JM 2026-12-12), only
                # beside a week figure, as in the terminal.
                r = excel.read_range("hcbi", "X388:X388")
                if r.get("ok") and hcb_total is not None:
                    hcb_year = hs._num(((r.get("rows") or [[]])[0] or [""])[0])
        kcal = None
        r = excel.read("hcbi", "U", date=ds)
        if r.get("ok"):
            kcal = hs.kcal_int(r.get("value"))
        strip = hs.strip_chips(parsed, colors=COLORS, ytd=ytd, dozen=dozen,
                               hcb_total=hcb_total, kcal=kcal, hcb_year=hcb_year, caf=caf)
        # One-line plain-text digest for the iOS second line (2026-11-12: JM
        # "the second line of janus should show the status of neon habits"):
        # "0₦ done/total · pending names" from the same parsed row, pending in
        # line1's order. Wrapped on its own: a bad summary must not drop the
        # chips, which already shipped before it existed.
        try:
            strip["summary"] = _habit_summary(parsed)
        except Exception as e:  # noqa: BLE001 -- summary is a sub-decoration
            print("WARN habit summary:", e, file=sys.stderr)
        return strip
    except Exception as e:  # noqa: BLE001 -- the strip is decoration; the timeline must still ship
        print("WARN habit strip:", e, file=sys.stderr)
        return None


def _habit_summary(parsed: dict) -> str:
    """`0₦ {done}/{total} · {pending names}` (total = done + pending, pending
    space-separated in row order); `0₦ {done}/{total} · all done` when nothing
    is pending. Pure; the input is hs.parse_habit_row's dict."""
    pending = [str(n) for n in parsed.get("pending", [])]
    done = len(parsed.get("done", []))
    total = done + len(pending)
    tail = " ".join(pending) if pending else "all done"
    return f"0₦ {done}/{total} · {tail}"


def _block_ritual_scores(now: _dt.datetime) -> dict[str, int]:
    """{branch: -1₦ score} from the build order's -1₲ section: the sum of the
    stamped ritual emojis' points (config/block-rituals.json). Mirrors
    tools/tg/janus.py's _read_block_emojis + _ritual_pts_label, including
    its guard that a block whose start hour is still ahead never scores
    (the build order can carry pre-stamped future headers)."""
    try:
        text = BUILD_ORDER.read_text()
    except Exception:
        return {}
    pts = _ritual_pts()
    start = {name: h for h, name in BLOCKS}
    out: dict[str, int] = {}
    in_section = False
    for line in text.splitlines():
        if line.strip().startswith("## -1₲"):
            in_section = True
            continue
        if in_section and line.startswith("## "):
            break
        if not in_section or not line.startswith("- "):
            continue
        tail = line[2:].strip()
        if not tail or start.get(tail[0]) is None or start[tail[0]] > now.hour:
            continue
        score = sum(p for e, p in pts.items() if e in tail)
        if score:
            out[tail[0]] = score
    return out


def _day_points_row(today: _dt.date) -> dict[str, str] | None:
    """{column letter: value} for 0分 D..O on `today`'s row in two daemon
    round trips (row lookup + one range) instead of ten per-column reads
    (0.37 s -> 0.07 s, 2026-12-16; same strings as excel.read, checked live).
    None on anything unexpected, and the caller reads per column as before."""
    try:
        from neon import excel
        row = excel.lookup_row("0分", "%d/%d" % (today.month, today.day))
        if not isinstance(row, int) or row <= 0:
            return None
        r = excel.read_range("0分", f"D{row}:O{row}")
        rows = r.get("rows") if isinstance(r, dict) and r.get("ok") else None
        if not rows or len(rows) != 1 or not isinstance(rows[0], list) or not 1 <= len(rows[0]) <= 12:
            return None
        cells = [str(c if c is not None else "") for c in rows[0]] + [""] * 12
        for c in cells[:12]:
            if c.strip():
                float(c)        # anything non-numeric: not the row we expect
        return dict(zip("DEFGHIJKLMNO", cells))
    except Exception:  # noqa: BLE001 -- the per-column path is the fallback
        return None


def _block_points(today: _dt.date, total: int | None,
                  values: dict[str, str] | None = None) -> dict[str, int]:
    """{branch: 分} straight from 0分 G:O's computed values (a locked
    literal or the live residual formula — both are what Neon shows).
    Clamped to the day's Σ like janus.py's _block_display_pts: a block is a
    residual of D, so a torn read above Σ is impossible and gets capped.
    Skipped entirely when the Σ read already failed — with the daemon down,
    each read would fall back to a multi-second ssh+osascript round trip."""
    if total is None:
        return {}
    from neon import excel
    date = "%d/%d" % (today.month, today.day)
    out: dict[str, int] = {}
    for name, col in BLOCK_PTS_COLS.items():
        try:
            if values is not None:      # prefetched by _day_points_row
                v = str(values.get(col) or "").strip()
            else:
                r = excel.read("0分", col, date=date)
                v = str(r.get("value") or "").strip() if r.get("ok") else ""
            if v:
                n = int(round(float(v)))
                if n:
                    out[name] = min(n, total) if total > 0 else n
        except Exception as e:
            print(f"WARN block pts {name}:", e, file=sys.stderr)
    return out


def build_timeline(day: _dt.date | None = None, lite: bool = False) -> dict:
    """The timeline payload for one day — today (live) by default, or `day`
    for the back/forward navigation (2026-10-18), the mobile mirror of the
    CLI's ctrl+/ / ctrl+= day_offset view. Past-day calls keep _fetch_today /
    _fetch_events_today arg-less on the today path so the existing tests'
    zero-arg monkeypatched stand-ins keep working.

    lite=True (2026-10-18, first-paint speed): Toggl entries + gaps only —
    skips the calendar subprocesses (up to CAL_FETCH_TIMEOUT_SEC each) and
    every Neon/Excel read (Σ分 + 9 block columns), which together dominate the
    full build's latency. The page renders this in well under a second, then
    the full payload replaces it when it lands."""
    now = _dt.datetime.now(_tz())
    today = day or now.date()
    is_today = today == now.date()
    # The habit strip's eight daemon reads (0.29 s) depend on nothing below:
    # start them now and collect at the end (2026-12-16).
    habits_fut = _BG.submit(_habit_strip, today) if (not lite and is_today) else None
    entries = _fetch_today() if is_today else _fetch_today(today)
    if lite:
        events = []
    else:
        events = _fetch_events_today(entries) if is_today else _fetch_events_today(entries, today)
        _shorten_events(events)
    logged, logged_pts = _logged_view(today)
    # A task closed in dtd marks the timer entry it was closed in as logged
    # (one completion = one entry; another same-name session can still be
    # swiped). The rule is janus_done.done_entry_claims.
    dtd_done = _dtd_done_points(today) if is_today else {}
    dtd_times = _dtd_done_times(today) if dtd_done else {}
    dtd_entry = janus_done.done_entry_claims(
        [(e["id"], e.get("desc"), e["start"].timestamp(), e["end"].timestamp())
         for e in sorted(entries, key=lambda e: e["start"])],
        {k: dtd_times.get(k) for k in dtd_done},
        # An entry holding a split part is spoken for: the later close of that
        # name was not earned in it (JM 2026-11-23).
        {str(i) for i in logged} | set(entry_points.parts_for_day(today)), _norm_key)
    known_habits = registered_habit_names()  # computed once, not per row
    day0 = _dt.datetime.combine(today, _dt.time(0, 0), _tz())
    # The timeline's "live edge": gaps and dividers run to now on today, but a
    # past day is complete — they run to its midnight (the CLI anchors a
    # past-day view to the day's end the same way).
    edge = now if is_today else day0 + _dt.timedelta(days=1)

    def hhmm(dt: _dt.datetime) -> str:
        return dt.strftime("%H:%M")

    # 1. Raw untracked spans from Toggl entries alone (events don't count as
    # "tracked" — the whole point of showing them is to nudge conversion).
    raw_gaps = []
    cursor = day0
    for e in entries:
        if e["start"] > cursor:
            raw_gaps.append({"start_dt": cursor, "end_dt": e["start"]})
        cursor = max(cursor, e["end"])
    if edge > cursor:
        raw_gaps.append({"start_dt": cursor, "end_dt": edge})

    # 2. Carve each event's window out of whatever gap it falls inside, then
    # 3. split what's left at 地支 boundaries, dropping anything now under
    # MIN_GAP_MIN.
    leaf_gaps = []
    for g in _split_gaps_around_events(raw_gaps, events):
        for s, e in _split_gap_at_boundaries(g["start_dt"], g["end_dt"], day0):
            mins = int((e - s).total_seconds() // 60)
            if mins >= MIN_GAP_MIN:
                leaf_gaps.append({"start_dt": s, "end_dt": e, "minutes": mins})

    # 4. Merge entries + leaf gaps + events into one time-ordered stream, then
    # walk it inserting a 地支 divider row wherever a block boundary is
    # crossed between one item and the next (uniform regardless of WHY
    # there's a time gap between them — entry→gap, gap→event, event→gap...).
    stream = ([{"kind": "gap", "start_dt": g["start_dt"], "data": g} for g in leaf_gaps]
             + [{"kind": "entry", "start_dt": e["start"], "data": e} for e in entries]
             + [{"kind": "event", "start_dt": ev["start_dt"], "data": ev} for ev in events])
    stream.sort(key=lambda it: it["start_dt"])

    rows: list[dict] = []
    tracked_min = 0
    bidx = 0

    def emit_dividers_before(t: _dt.datetime):
        nonlocal bidx
        while bidx < len(BLOCKS):
            h, name = BLOCKS[bidx]
            bdt = day0 + _dt.timedelta(hours=h)
            if bdt > t or bdt > edge:
                break
            rows.append({"type": "divider", "label": f"{name} {h:02d}:00",
                         "block": name})
            bidx += 1

    for it in stream:
        emit_dividers_before(it["start_dt"])
        if it["kind"] == "gap":
            g = it["data"]
            rows.append({"type": "gap", "start": hhmm(g["start_dt"]), "end": hhmm(g["end_dt"]),
                         "minutes": g["minutes"]})
        elif it["kind"] == "entry":
            e = it["data"]
            mins = int(round((e["end"] - e["start"]).total_seconds() / 60))
            tracked_min += mins
            rows.append({"type": "entry", "id": e["id"], "desc": e["desc"],
                         "project": e["project"], "color": e["color"],
                         "tags": e.get("tags") or [],
                         "tag_chips": [tag_chip(t) for t in (e.get("tags") or [])],
                         "start": hhmm(e["start"]), "end": ("now" if e["running"] else hhmm(e["end"])),
                         "minutes": mins, "running": e["running"],
                         "logged": e["id"] in logged,
                         # A resolved dtd-task point value, if this entry's
                         # description exact-matches one (see
                         # _resolvable_points) — lets the swipe label show
                         # what will ACTUALLY be credited (2026-08-15) rather
                         # than always implying "minutes = points".
                         "points": _resolvable_points(e["desc"], known_habits),
                         "rate_points": _habit_rate_points(e["desc"], mins)})
            # What a swipe-log would credit, speedy-meeting rounding included
            # (2026-10-22): resolved [N] > habit rate > 25→30/50→60 meeting >
            # minutes. None once logged.
            r = rows[-1]
            _k = _norm_key(e["desc"] or "")
            if not r["logged"] and dtd_entry.get(_k) == str(e["id"]) and not e["running"]:
                r["logged"] = True
                r["done_in"] = "dtd"
                # A per-minute habit's row is worth its own minutes, not the
                # flat row-2 weight (a 22m hiit showed 7).
                logged_pts.setdefault(str(e["id"]), {"points": r["rate_points"]
                                                     if r["rate_points"] is not None
                                                     else dtd_done[_k]})
            would = next(v for v in (r["points"], r["rate_points"],
                                     _speedy_meeting_pts(e["desc"], mins, day=today), mins)
                         if v is not None)
            r["preview_points"] = None if r["logged"] else would
            # 分 actually credited, for the logged row's right column
            # (2026-10-26): the sidecar's did-fast total, else (an entry
            # logged before the sidecar existed) what the log would credit.
            if r["logged"]:
                lp = (logged_pts.get(str(e["id"])) or {}).get("points")
                # No sidecar (logged before it existed): a habit's real 分 is
                # its 0n weight, not minutes (0g logged 07:09 showed "1").
                if lp is None:
                    lp = dtd_done.get(_k)
                # A recorded 0 on a per-minute 0n habit (o314: 1分/min) is the
                # sheet's own credit, which did-fast reports as 0: price it
                # from the minutes, as the CLI's _row_points does (bug
                # 2026-11-03: a 69m o314 showed [0]).
                if lp == 0:
                    try:
                        from neon.rates import zero_n_points
                        sheet = zero_n_points(_norm_key(e["desc"] or "") or e["desc"], mins)
                    except Exception:
                        sheet = None
                    if sheet:
                        lp = sheet
                r["logged_points"] = lp if lp is not None else would
        else:  # event
            ev = it["data"]
            mins = int(round((ev["end_dt"] - ev["start_dt"]).total_seconds() / 60))
            # Display title = the Haiku short when one is cached; raw_title below
            # stays the real one (hide key, convert, "already tracked" matching).
            rows.append({"type": "event", "title": _safe_title(ev.get("short") or ev["title"]),
                         "project": ev["code"],
                         "color": ev["color"], "start": hhmm(ev["start_dt"]),
                         "end": hhmm(ev["end_dt"]), "minutes": mins,
                         "is_past": ev["is_past"], "started": ev["started"],
                         "start_iso": ev["start_dt"].isoformat(),
                         "end_iso": ev["end_dt"].isoformat(),
                         # swipe-left delete (2026-10-25): what /api/delete-event needs
                         "raw_title": ev.get("raw_title", ev["title"]),
                         "event_id": ev.get("event_id", ""), "calendar_id": ev.get("calendar_id", ""),
                         # convert_event's credit: 25m → 30, 50m → 60 (2026-10-22)
                         "preview_points": _resolvable_points(ev["title"], known_habits)
                         or meeting_points(mins)})
    emit_dividers_before(edge)

    # Σ points for the header (same source as mobile dtd: 0分 col D on Ix).
    # Skipped on the lite pass — every excel.read is a daemon/ssh round trip.
    points = None
    prow = None if lite else _day_points_row(today)   # D..O in one range read
    if not lite:
        try:
            if prow is not None:
                if prow["D"].strip():
                    points = int(float(prow["D"]))
            else:
                from neon import excel
                r = excel.read("0分", "D", date="%d/%d" % (today.month, today.day))
                if r.get("ok") and str(r.get("value") or "").strip():
                    points = int(float(r["value"]))
        except Exception as e:
            print("WARN points:", e, file=sys.stderr)

    # Per-block Σ分 and -1₦ ritual score on each divider (user request
    # 2026-10-04: "show both sum of points and -1 sum for every block").
    block_pts = {} if lite else _block_points(today, points, prow)

    # Ledger view alongside Excel (Neon off Excel step 4a, 2026-11-11): Σ and
    # per-block 分 derived from the ledger alone (blocks = daemon lock
    # snapshots + live residual). Carried as ledger_points / ledger_blocks and
    # on each divider as lpts; they replace the Excel values only under
    # NEON_READ_SOURCE=ledger. Disagreements → ~/.cache/neon-rules/reader-diff.jsonl.
    ledger_points, ledger_blocks = None, {}
    pending_writes = 0
    if not lite:
        try:
            from neon import view as nview
            lv = nview.day_view(today.isoformat())
            # Writes queued for Excel (step 4b): shown as ⏳n beside the Σ.
            pending_writes = int(((lv or {}).get("pending_writes") if lv
                                  else nview.pending_writes()) or 0) if is_today else 0
            if lv and lv.get("total") is not None:
                ledger_points = int(float(lv["total"]))  # truncate, like the Excel path
                ledger_blocks = {k: int(round(v)) for k, v in (lv.get("blocks") or {}).items()}
                nview.log_reader_diff("janus", today.isoformat(), points, ledger_points)
                points = nview.pick(points, ledger_points)
                # Blocks stay on Excel's G:O even under NEON_READ_SOURCE=ledger
                # (2026-11-25): the ledger has no lock snapshot for 戌/亥 on a
                # finished day (11-24: Excel 88.5 / 3, ledger absent), and only
                # Σ is covered by the reader-diff log. lpts still carries them.
        except Exception as e:
            print("WARN ledger view:", e, file=sys.stderr)
    # The -1₲ ritual stamps in the build order are today's only — a past-day
    # view would misattribute them, so it just shows none.
    rituals = _block_ritual_scores(now) if is_today else {}
    for row in rows:
        if row["type"] == "divider":
            row["pts"] = block_pts.get(row["block"])
            row["lpts"] = ledger_blocks.get(row["block"])
            row["n1"] = rituals.get(row["block"])

    since, since_min = untracked_since(entries, now) if is_today else (None, None)
    payload = {"rows": rows, "tracked_min": tracked_min, "points": points,
               "ledger_points": ledger_points, "ledger_blocks": ledger_blocks,
               "pending_writes": pending_writes,
               "date": today.isoformat(), "is_today": is_today, "lite": lite,
               "untracked_since": since, "untracked_min": since_min}
    # Habit strip (2026-11-10): today's full pass only -- the lite pass has
    # no Excel reads, and the strip describes the live day alone.
    if habits_fut is not None:
        habits = habits_fut.result()
        if habits:
            payload["habits"] = habits
    return payload


UNTRACKED_BANNER_MIN = 30


def untracked_since(entries: list[dict], now: _dt.datetime,
                    threshold_min: int = UNTRACKED_BANNER_MIN) -> tuple[str | None, int | None]:
    """("HH:MM", minutes) of the latest completed entry's end when NO timer
    is running and that end is >= threshold_min ago; (None, None) otherwise
    — the red "untracked since" banner (2026-10-17). The phone always views
    today, so there is no past-day case; a day with no entries at all has
    no "since" to point at and shows nothing."""
    if any(e.get("running") for e in entries):
        return None, None
    ends = [e["end"] for e in entries if not e.get("running")]
    if not ends:
        return None, None
    last = max(ends)
    mins = int((now - last).total_seconds() // 60)
    if mins < threshold_min:
        return None, None
    return last.strftime("%H:%M"), mins


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------
def _hhmm_parts(s: str) -> tuple[int, int]:
    """Parse a user-typed time to (hour, minute), accepting BOTH 'HH:MM' and a
    bare 'HHMM'/'HMM' (plus their short-hour 'H:MM' forms).

    The edit/gap dialogs use inputmode="numeric": iOS shows a number pad with NO
    colon key, so once the prefilled colon is deleted it can't be retyped and a
    colon-less '1512' was reaching _dt.time(*map(int, "1512".split(":"))) →
    time(1512) → ValueError → "bad time format" (bug 2026-08-21, user report:
    "it allows me to delete the colon, but then is a number pad so I can't add
    it back then it doesn't parse"). Raising ValueError on a genuinely invalid
    time keeps the callers' existing "bad time" guards intact."""
    m = re.fullmatch(r"\s*(\d{1,2}):?([0-5]\d)\s*", s or "")
    if not m:
        raise ValueError(f"bad time: {s!r}")
    h = int(m.group(1))
    if h > 23:
        raise ValueError(f"hour out of range: {s!r}")
    return h, int(m.group(2))


def fill_gap(desc: str, start_hhmm: str, end_hhmm: str,
             tags: list[str] | None = None, project: str = "",
             day: _dt.date | None = None, kid_ask: bool = False) -> dict:
    """`day` (2026-10-26): a gap on a past-day view fills that day; only a
    closed range — a running timer can't start in the past. `kid_ask`: the
    client shows the 中文 "which kid?" dialog (see _zhongwen_warn)."""
    m = _AT.search(desc)
    code = project or (m.group(1) if m else "")
    desc_clean = _AT.sub("", desc).strip()
    if not code:
        code = kid_alias(desc_clean) or ""   # "熙熙" → xk26 (2026-11-07)
    pid = None
    raw_code = code
    if code:
        pid, code = _resolve_project(code)
        if pid is None:
            return {"ok": False, "error": f"unknown project @{project or m.group(1)}"}
    tags = with_subproject_tag(raw_code, _parse_tags(tags or [])) or []
    # 中文 with no kid is created all the same, then warned about
    # (2026-12-29, same rule as tg-fast).
    no_kid = janus_done.zhongwen_missing_kid(desc_clean, raw_code, tags)
    today = day or _dt.datetime.now(_tz()).date()

    # No end time -> start a live, still-running Toggl timer instead of a
    # fixed completed block. This is the "start task now" path (the add-entry
    # dialog defaults here); filling a specific timeline gap always supplies
    # both times and is unaffected.
    if not end_hhmm or end_hhmm == "now":
        if day is not None:
            return {"ok": False, "error": "past day — give an end time"}
        if not start_hhmm or start_hhmm == "now":
            start_iso = None  # let Toggl stamp "now" server-side
        else:
            try:
                st = _dt.datetime.combine(today, _dt.time(*_hhmm_parts(start_hhmm)), _tz())
            except Exception:
                return {"ok": False, "error": "bad time format (HH:MM)"}
            start_iso = _toggl_iso(st)
        try:
            r = toggl_api.start_timer(desc_clean, project_id=pid, tags=tags or None,
                                     start_time=start_iso)
            return {"ok": bool(r), "project": code, "running": True,
                    **(_zhongwen_warn(r, kid_ask, f"中文 {start_hhmm or 'now'}-") if no_kid else {})}
        except Exception as e:
            return {"ok": False, "error": str(e)[:200]}

    try:
        st = _dt.datetime.combine(today, _dt.time(*_hhmm_parts(start_hhmm)), _tz())
        en = _dt.datetime.combine(today, _dt.time(*_hhmm_parts(end_hhmm)), _tz())
    except Exception:
        return {"ok": False, "error": "bad time format (HH:MM)"}
    if en <= st:
        return {"ok": False, "error": "end must be after start"}
    dur = int((en - st).total_seconds())
    try:
        r = toggl_api.create_entry(desc_clean, _toggl_iso(st), _toggl_iso(en), dur,
                                   project_id=pid, tags=tags or None)
        return {"ok": bool(r), "project": code,
                **(_zhongwen_warn(r, kid_ask, f"中文 {start_hhmm}-{end_hhmm}") if no_kid else {})}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def _kid_warn(entry_id) -> dict:
    """What a client needs to ask "which kid?" about one untagged 中文."""
    return {"kid_warn": {"id": str(entry_id), "prompt": janus_done.ZHONGWEN_KID_PROMPT,
                         "kids": [{"code": "xk20", "name": "Theo"}, {"code": "xk22", "name": "Ren"}]}}


def _zhongwen_warn(entry, kid_ask: bool, what: str) -> dict:
    """An untagged 中文 was just created (JM 2026-12-29: a warning, not a
    refusal). A client that asks (kid_ask) gets `kid_warn` and the new-notes
    line waits for its answer (/api/kid-tag) or the grace; any other caller
    (an older iOS build, a queued offline write) gets the line now."""
    eid = entry.get("id") if isinstance(entry, dict) else None
    if not eid:
        return {}
    if kid_ask:
        janus_done.zhongwen_pending_add(eid, what)
        return _kid_warn(eid)
    janus_done.zhongwen_note(janus_done.zhongwen_stamp(what))
    return {"warning": "中文 has no kid tag · noted in new-notes"}


def kid_tag(entry_id: str, kid: str | None) -> dict:
    """The dialog's answer: a kid tags the entry; none (dismissed) writes the
    new-notes line."""
    if not kid:
        janus_done.zhongwen_dismiss(entry_id)
        return {"ok": True, "msg": "中文 left untagged · noted in new-notes"}
    ok, line = janus_done.zhongwen_tag(entry_id, kid, api=toggl_api)
    return {"ok": True, "msg": line} if ok else {"ok": False, "error": line.removeprefix("err:").strip()}


def _toggl_iso(d: _dt.datetime) -> str:
    """RFC3339 with a COLON in the UTC offset (…-07:00) — the format Toggl's
    v9 API requires. strftime('%z') emits '-0700' (no colon) and Toggl 400s
    on it: "Invalid time format" (bug 2026-09-27). isoformat() supplies the
    colon; drop microseconds to keep the old second-granularity serialization.
    Requires an aware datetime — every caller here builds one via _tz()."""
    return d.replace(microsecond=0).isoformat()


def _get_entry(entry_id: str, day: _dt.date | None = None) -> dict | None:
    """True (un-clipped) entry from Toggl by id — the timeline's own rows are
    clipped to [midnight, now] for display (see _fetch_today), so any mutation
    must re-fetch the real record rather than trust a client-submitted HH:MM
    built from a clipped row (bug 2026-08-06: a 睡觉 entry starting 23:30
    yesterday displays as start=00:00 today; blindly resubmitting that would
    silently delete the real overnight minutes). `day` widens the search
    window around a past day (2026-10-26, swipes on previous days)."""
    today = day or _dt.datetime.now(_tz()).date()
    entries = toggl_api.get_entries(
        start_date=(today - _dt.timedelta(days=1)).isoformat(),
        end_date=(today + _dt.timedelta(days=2)).isoformat()) or []
    for e in entries:
        if str(e.get("id")) == str(entry_id):
            return e
    return None


def _split_chunk_minutes(duration_min: float) -> int:
    """Fixed split-chunk size, scaled down for short entries so a 6-minute
    entry doesn't refuse to split just because 10 doesn't fit."""
    if duration_min < 5:
        return 1
    if duration_min < 10:
        return 5
    return 10


def _would_touch_logged(entry_id: str, start_dt: _dt.datetime, end_dt: _dt.datetime,
                        ledger: dict) -> bool:
    """True if retiming `entry_id` to [start_dt, end_dt) would make
    trim_range() delete/shrink another entry that's already been credited.
    trim_range replaces whatever it trims with brand-new ids (create_entry
    for the surviving remainder) that are absent from the ledger — silently
    re-swipeable/re-loggable minutes that were already counted once (bug
    2026-08-06, the same mechanism that tripled the quarterly-checkin task)."""
    day = start_dt.date()
    entries = toggl_api.get_entries(
        start_date=(day - _dt.timedelta(days=1)).isoformat(),
        end_date=(day + _dt.timedelta(days=2)).isoformat()) or []
    for e in entries:
        eid = str(e.get("id"))
        if eid == str(entry_id) or eid not in ledger:
            continue
        try:
            e_start = _parse_iso(e["start"])
        except Exception:
            continue
        running = (e.get("duration") or 0) < 0
        e_end = _dt.datetime.now(_tz()) if running else (
            _parse_iso(e["stop"]) if e.get("stop") else None)
        if e_end is None or e_end <= start_dt or e_start >= end_dt:
            continue
        return True
    return False


def edit_entry(entry_id: str, desc: str, start_hhmm: str, end_hhmm: str,
               project_code: str, tags: list[str] | None = None,
               day: _dt.date | None = None) -> dict:
    """Edit description/project/time. `day` = a past-day view's date
    (2026-10-26): the entry and any retime must lie on that day. Time changes go through the same
    trim_range() MECE-keeping path the desktop TUI uses. Guards (2026-08-06
    review): refuses to touch a cross-midnight entry's clipped time (can't
    safely reconstruct which calendar day a bare HH:MM belongs to), refuses
    to retime an already-logged entry, and refuses a retime that would bump
    trim_range into deleting/shrinking a DIFFERENT already-logged entry."""
    e = _get_entry(entry_id, day)
    if not e:
        return {"ok": False, "error": "entry not found (may have changed elsewhere)"}
    today = day or _dt.datetime.now(_tz()).date()
    true_start = _parse_iso(e["start"])
    running = (e.get("duration") or 0) < 0 or not e.get("stop")
    true_end = None if running else _parse_iso(e["stop"])

    desc = (desc or "").strip()
    if not desc:
        return {"ok": False, "error": "description required"}
    fields: dict = {"description": desc}
    if project_code:
        pid, _code = _resolve_project(project_code)
        if pid is None:
            return {"ok": False, "error": f"unknown project @{project_code}"}
        fields["project_id"] = pid
    # tags=None leaves them untouched; a list (even empty) is the full new
    # set — the dialog field is prefilled with the current tags.
    if tags is not None:
        fields["tags"] = _parse_tags(tags)
    if split_subproject(project_code.lstrip("@") if project_code else "")[1]:
        fields["tags"] = with_subproject_tag(
            project_code.lstrip("@"), fields.get("tags", e.get("tags") or [])) or []

    # Normalize colon-less numpad input to canonical HH:MM up front (see
    # _hhmm_parts): the inputmode=numeric fields can't retype a deleted colon,
    # so '1512' must read as 15:12. Normalizing here also keeps the
    # change-detection below honest — a colon-less resubmit of an unchanged time
    # collapses to the same HH:MM and is correctly seen as "unchanged".
    if start_hhmm and start_hhmm not in ("now",):
        try:
            start_hhmm = "%02d:%02d" % _hhmm_parts(start_hhmm)
        except ValueError:
            return {"ok": False, "error": "bad start time (HH:MM)"}
    if end_hhmm and end_hhmm not in ("now",):
        try:
            end_hhmm = "%02d:%02d" % _hhmm_parts(end_hhmm)
        except ValueError:
            return {"ok": False, "error": "bad end time (HH:MM)"}

    cur_start_hhmm = true_start.strftime("%H:%M")
    cur_end_hhmm = "now" if running else true_end.strftime("%H:%M")
    start_changed = bool(start_hhmm) and start_hhmm != cur_start_hhmm
    end_changed = bool(end_hhmm) and end_hhmm not in ("", "now") and end_hhmm != cur_end_hhmm

    if start_changed or end_changed:
        if true_start.date() != today or (true_end is not None and true_end.date() != today):
            return {"ok": False, "error": "cross-midnight entry — retime from desktop"}
        try:
            new_start = (_dt.datetime.combine(today, _dt.time(*map(int, start_hhmm.split(":"))), _tz())
                        if start_changed else true_start)
        except Exception:
            return {"ok": False, "error": "bad start time (HH:MM)"}

        if running:
            now = _dt.datetime.now(_tz())
            if new_start >= now:
                return {"ok": False, "error": "start must be in the past"}
            if start_changed:
                fields["start"] = _toggl_iso(new_start)
            if end_changed:
                # An end typed on the running entry stops it at that time
                # (2026-12-29: JM "janus ios won't let me edit currently
                # running event"; the phone had sent end=1600 twice on 12-26
                # and got "still running — stop it first"). Same as desktop
                # janus's retime; toggl_api.update_entry treats a stop on the
                # running entry as a stop. It only shrinks the entry, so no
                # trim: nothing else can sit inside a running entry's span.
                # 分 are not logged here; swipe the stopped row for that.
                try:
                    new_end = _dt.datetime.combine(today, _dt.time(*map(int, end_hhmm.split(":"))), _tz())
                except Exception:
                    return {"ok": False, "error": "bad end time (HH:MM)"}
                if new_end <= new_start:
                    return {"ok": False, "error": "end must be after start"}
                if new_end > now:
                    return {"ok": False, "error": "end is in the future — leave it blank to keep the timer running"}
                fields["stop"] = _toggl_iso(new_end)
                fields["duration"] = int((new_end - new_start).total_seconds())
        else:
            try:
                new_end = (_dt.datetime.combine(today, _dt.time(*map(int, end_hhmm.split(":"))), _tz())
                          if end_changed else true_end)
            except Exception:
                return {"ok": False, "error": "bad end time (HH:MM)"}
            if new_end <= new_start:
                return {"ok": False, "error": "end must be after start"}
            ledger = _ledger(today)
            if str(entry_id) in ledger:
                return {"ok": False, "error": "already logged — can't retime a logged entry"}
            if _would_touch_logged(entry_id, new_start, new_end, ledger):
                return {"ok": False, "error": "would overlap an already-logged entry — refusing"}
            try:
                toggl_api.trim_range(new_start, new_end, exclude_ids={e.get("id")})
            except Exception as ex:
                return {"ok": False, "error": f"trim failed (entry not yet moved): {ex}"[:200]}
            fields["start"] = _toggl_iso(new_start)
            fields["stop"] = _toggl_iso(new_end)
            fields["duration"] = int((new_end - new_start).total_seconds())

    try:
        toggl_api.update_entry(e.get("id"), **fields)
        return {"ok": True}
    except Exception as ex:
        return {"ok": False, "error": str(ex)[:200]}


def split_entry(entry_id: str, mode: str, day: _dt.date | None = None) -> dict:
    """Split into a fixed chunk (see _split_chunk_minutes) + remainder.
    `mode="top"` carves the chunk off the START; `mode="bottom"` carves it
    off the END. Id-ownership always follows the EARLIER piece (matches the
    desktop TUI's ^P split convention) — the original id shrinks to become
    whichever piece comes first chronologically, and a new entry is created
    for whichever piece comes second. The new (later) piece is created
    BEFORE the original is shrunk (2026-08-06 review): if the shrink call
    then fails, the worst case is a transient overlap, not a permanently
    lost chunk of time."""
    if mode not in ("top", "bottom"):
        return {"ok": False, "error": "bad mode"}
    e = _get_entry(entry_id, day)
    if not e:
        return {"ok": False, "error": "entry not found (may have changed elsewhere)"}
    running = (e.get("duration") or 0) < 0 or not e.get("stop")
    if running:
        return {"ok": False, "error": "still running — stop it first"}
    today = day or _dt.datetime.now(_tz()).date()
    start = _parse_iso(e["start"])
    end = _parse_iso(e["stop"])
    if start.date() != today or end.date() != today:
        return {"ok": False, "error": "cross-midnight entry — split from desktop"}

    duration_min = (end - start).total_seconds() / 60
    chunk = _split_chunk_minutes(duration_min)
    if duration_min <= chunk:
        return {"ok": False, "error": f"too short to split (need > {chunk}m)"}

    if str(entry_id) in _ledger(today):
        return {"ok": False, "error": "already logged — can't split a logged entry"}

    cut = (start + _dt.timedelta(minutes=chunk) if mode == "top"
          else end - _dt.timedelta(minutes=chunk))
    desc = e.get("description") or ""
    proj_id = e.get("project_id")
    tags = e.get("tags") or None

    try:
        created = toggl_api.create_entry(desc, _toggl_iso(cut), _toggl_iso(end),
                                         int((end - cut).total_seconds()), proj_id, tags)
        toggl_api.update_entry(e.get("id"), stop=_toggl_iso(cut),
                               duration=int((cut - start).total_seconds()))
    except Exception as ex:
        return {"ok": False, "error": str(ex)[:200]}
    # new_id = the later piece (2026-12-25: iOS opens its edit sheet after a
    # keep-top split, JM "split keep top doesn't show me the new time entry").
    new_id = (created or {}).get("id") if isinstance(created, dict) else None
    return {"ok": True, "chunk_minutes": chunk, "new_id": str(new_id) if new_id else ""}


def delete_entry(entry_id: str, day: _dt.date | None = None) -> dict:
    """Delete a Toggl entry (2026-10-25, iOS janus left-swipe 🗑; the
    terminal janus's ^X on a tracked entry). Same guards as ^X plus the
    mobile ones: a running timer is refused ("stop it first", as ^X does);
    an already-logged entry is refused because its 分 stay credited in Neon
    and the ledger would keep pointing at a vanished id (credit with no
    time behind it); a cross-midnight entry is refused like split/edit,
    since a delete would silently take yesterday's half with it. Not
    logged ⇒ nothing in the ledger, so no ledger write is needed. `day` =
    a past-day view's date (2026-10-26): the entry must lie on that day."""
    e = _get_entry(entry_id, day)
    if not e:
        return {"ok": False, "error": "entry not found (may have changed elsewhere)"}
    if (e.get("duration") or 0) < 0 or not e.get("stop"):
        return {"ok": False, "error": "can't delete a running timer — stop it first"}
    today = day or _dt.datetime.now(_tz()).date()
    if str(entry_id) in _ledger(today):
        return {"ok": False, "error": "already logged — can't delete a logged entry"}
    try:
        if _parse_iso(e["start"]).date() != today or _parse_iso(e["stop"]).date() != today:
            return {"ok": False, "error": "cross-midnight entry — delete from desktop"}
    except Exception:
        return {"ok": False, "error": "unreadable entry times — delete from desktop"}
    try:
        if not toggl_api.delete_entry(e.get("id")):
            return {"ok": False, "error": "toggl refused the delete"}
    except Exception as ex:
        return {"ok": False, "error": str(ex)[:200]}
    return {"ok": True, "desc": e.get("description") or ""}


_DF_MOD = None  # lazy did-fast module (for habit-name lookups only)


def _load_df_mod():
    global _DF_MOD
    if _DF_MOD is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("df_tags", DID_FAST)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["df_tags"] = mod
        spec.loader.exec_module(mod)
        _DF_MOD = mod
    return _DF_MOD


def registered_habit_names() -> set[str]:
    """Every 0n/1n+ habit's header + alias, normalized — habits that route
    through did-fast's registry match (Steps 1-4 / 1n), NOT the Todoist-
    task-match/variable path (Step 5/6) _resolvable_points targets. Shared
    by habit_tags (existing) and _resolvable_points's guard (2026-08-15,
    see there for why the guard exists). Best-effort: an import/read
    failure returns an empty set (the guard just no-ops, same tolerance
    habit_tags already had)."""
    try:
        df = _load_df_mod()
        h = df.load_headers()
        known = {df.header_normalize(k)
                 for k in list(h.get("0n", {})) + list(h.get("1n", {}))}
        known |= {df.header_normalize(a) for a in df.ONENEON_ALIASES}
        # did-fast's plain ALIASES ("hit" → hiit, ...) also route by name.
        known |= {df.header_normalize(a) for a in df.ALIASES}
        return known
    except Exception as e:
        print("WARN registered_habit_names:", e, file=sys.stderr)
        return set()


def _habit_rate_points(desc: str, minutes: int) -> int | None:
    """分 Neon will credit for a multiplied 0n habit entry (hiit: 2×min via
    hcbi!Y) or a base + 1分/min session (中文, 一起饭), resolving did-fast's
    aliases first so "hit" counts too. Display only — the swipe still sends
    minutes and the sheet or did-fast prices them."""
    from neon.rates import session_points, zero_n_points
    key = _norm_key(desc)
    try:
        df = _load_df_mod()
        key = df.ALIASES.get(key, key)
        key = df.ONENEON_ALIASES.get(key, key)
    except Exception:
        pass
    pts = zero_n_points(key, minutes)
    return pts if pts is not None else session_points(key, minutes)


def habit_tags(tags: list[str]) -> list[str]:
    """The subset of a Toggl entry's tags that name known habits (0n or 1n+
    headers/aliases) — those get a secondary minutes log on swipe (user
    request 2026-07-27: a run tagged 其他人 should credit both ledgers).
    Meta tags (-1/-2/-3/2, project codes, …) resolve to nothing and are
    ignored. Best-effort: an import failure just skips secondaries."""
    if not tags:
        return []
    try:
        known = registered_habit_names()
        df = _load_df_mod()
        return [t for t in tags if df.header_normalize(str(t)) in known]
    except Exception as e:
        print("WARN habit_tags:", e, file=sys.stderr)
        return []


def _run_did_fast(text: str, flags: tuple[str, ...] = (), task: str | None = None) -> dict:
    """Shell did-fast.py and parse its JSON-in-stdout result. Shared by
    log_entry, convert_event (past-event branch) and done_current — all
    three just build a different did-fast command string. `flags` go before
    the text (did-fast's trailing-date parse reads the last token), e.g.
    --past-ok for a past-day write, as the desktop janus's _did_argv does.
    "credits" (2026-10-26) is where the 分 went, for the phone's toast."""
    try:
        proc = subprocess.run(["/usr/bin/python3", str(DID_FAST), *flags, text],
                              capture_output=True, text=True, env=janus_done.did_env(task),
                              timeout=janus_done.DID_TIMEOUT_SECS)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "did-fast timeout"}
    out = proc.stdout.strip()
    data = None
    brace = out.find("{")
    if brace >= 0:
        try:
            data = json.loads(out[brace:])
        except Exception:
            data = None
    step = None
    tag_steps = []
    segments: list[dict] = []
    if data and data.get("results"):
        step = data["results"][0].get("step")
        # The 2nd..nth segments of a per-block split (did-fast
        # split_results_by_block) are the same item, not habit-tag items.
        tag_steps = [f"{r.get('name')}→{r.get('step')}"
                     for r in data["results"][1:] if not r.get("split")]
        for r in data["results"]:
            tg = r.get("toggl") or {}
            if tg.get("ids"):
                # Every Toggl entry did-fast created for this command (the
                # original was trimmed away): mobile ledgers them by id.
                segments.append({"ids": list(tg["ids"]), "block": r.get("block"),
                                 "credits": _credits({"results": [r]})})
    needs_agent = bool(data and data.get("agent_needed"))
    refused = janus_done.refusal(data)  # inferred 分 over the cap (lib/janus_done.py)
    ok = proc.returncode == 0 and step is not None and refused is None
    out = {"ok": ok, "step": step, "tag_steps": tag_steps,
           "credits": _credits(data) if ok else [],
           "segments": segments if ok else [],
           "needs_agent": needs_agent,
           "stderr_tail": proc.stderr.strip()[-200:]}
    if refused:
        out["error"] = refused
    return out


def _crossed_off_today(desc: str, today: _dt.date) -> bool:
    """`desc` is in today's completed-today.json names (crossed off in dtd
    or anywhere else before this entry was logged). Only a completion that
    closed a Todoist task counts (janus_done.crossed_off)."""
    try:
        data = json.loads((COMPLETED_TODAY or STATE_DIR / "completed-today.json").read_text())
    except Exception:
        return False
    if data.get("date") != today.isoformat():
        return False
    return janus_done.crossed_off(data, desc, _norm_key)


def _done_path(desc: str, task_pts: int | None, today: _dt.date | None) -> str:
    """task / time / credited / ask — the shared rule (lib/janus_done.py),
    same as desktop janus. `today` None = a past day: nothing can be
    "crossed off" there (completed-today is today-only)."""
    name = _norm_key(re.sub(r"\s@\S+", " ", desc or ""))
    try:
        df = _load_df_mod()
        habits = registered_habit_names()
        time_based = janus_done.is_time_based(
            name, is_habit=lambda n: df.header_normalize(n) in habits, df=df)
    except Exception:
        time_based = False
    return janus_done.classify(task_points=task_pts, time_based=time_based,
                               crossed_off=bool(today) and _crossed_off_today(desc, today))


def _stale_cut_refusal(entry_id: str, desc: str, day: _dt.date) -> str:
    """Why this entry cannot be logged yet, or "": auto-sleep ended it at
    22:00 and it still ends there, so its minutes are not a session
    (lib/stale_cuts.py; 12/12: an 8-minute 冥想 credited as 217)."""
    if stale_cuts.cut_for([entry_id]) is None:
        return ""
    try:
        e = _get_entry(entry_id, day)
        end = _parse_iso(e["stop"]) if e and e.get("stop") else None
    except Exception:  # noqa: BLE001 - a failed lookup refuses nothing
        return ""
    cut = stale_cuts.blocked([entry_id], end)
    return stale_cuts.message(desc, cut) if cut is not None else ""


def log_entry(entry_id: str, desc: str, minutes: int, project: str,
              tags: list[str] | None = None, day: _dt.date | None = None,
              points: str | None = None, kid_ask: bool = False,
              kid: str | None = None) -> dict:
    """`day` (2026-10-26, swipes on previous days): a past-day entry logs
    with the viewed M/D appended and --past-ok, so the 分 land on THAT day
    (the desktop janus's past-day rule, 2026-09-28) and it ledgers there."""
    today = day or _dt.datetime.now(_tz()).date()
    entry_points.claim(entry_id, desc, today)   # a task closed before this entry existed
    if str(entry_id) in _logged_view(today)[0]:
        return {"ok": True, "already": True}
    refusal = _stale_cut_refusal(entry_id, desc, today)
    if refusal:
        return {"ok": False, "error": refusal}
    # The entry's own HHMM-HHMM range rides the command (JM 2026-11-01, the
    # desktop janus's ⌥↵ form): did-fast credits the 地支 block the entry
    # ENDED in and splits a >100分 per-minute entry per block, each block
    # its own Toggl entry (lib/janus_done.py SPLIT_MIN_POINTS). did-fast
    # replaces the original entry when it gets a range, so the tags ride
    # too (#tag) and the new ids are ledgered below. An entry that started
    # on another day (overnight 睡觉) or is still running keeps the old
    # minutes-only form, as does a lookup failure.
    time_range, entry_tags = _entry_range_and_tags(entry_id, today)
    # A dtd-started task carries its OWN point value (e.g. [30]), which is
    # generally NOT the same number as the entry's elapsed minutes. Passing
    # a bare number here only ever means anything to did-fast's Step 6
    # (variable, points=minutes) — a real Todoist-task match (Step 5)
    # ignores it entirely and re-derives points from whatever task its own
    # fuzzy word-overlap search happens to land on. Resolving it explicitly
    # here (exact match against the same task-queue cache dtd populates,
    # strictly more reliable than re-deriving via fuzzy search after the
    # fact) and passing it as an explicit [N] makes crediting deterministic
    # instead of dependent on did-fast re-finding the identical task
    # (2026-08-15 user report: dtd-started points weren't reliably landing).
    pts = _resolvable_points(desc)
    if pts is None:
        pts = _speedy_meeting_pts(desc, minutes)  # 25m meeting → [30] (2026-10-22)
    # Same three paths as desktop janus (lib/janus_done.py, JM 2026-10-28):
    # a crossed-off task adds nothing; an unknown entry asks for a total or
    # a rate instead of crediting the minutes at 1x. `points` is the answer.
    path = _done_path(desc, pts, None if day is not None else today)
    # xk87 + kid tag → "@xk20": minutes to the kid's 0n column (2026-11-05).
    kid_code, _ = janus_done.kid_route(project, list(tags or []) + list(entry_tags or []), desc)
    if kid_code and kid_code != project:
        project = kid_code
        path = janus_done.TASK if pts is not None else janus_done.TIME
    elif (kid_ask or kid is not None) and janus_done.needs_kid(
            desc, project, list(tags or []) + list(entry_tags or [])):
        # math / english / 中文 with no kid tag (JM 2026-11-07). Only a client
        # that sends kid_ask gets the question; the iOS app predates it.
        if kid is None:
            return {"ok": True, "needs_kid": True, "desc": desc, "minutes": minutes,
                    "prompt": janus_done.KID_PROMPT}
        kid_code = janus_done.kid_from_answer(kid)
        if kid_code is None:
            return {"ok": False, "error": f"not a kid (20/22/26): {kid!r}"}
        project, path = kid_code, janus_done.TIME
        entry_tags = list(entry_tags or []) + [kid_code]
    if path == janus_done.CREDITED:
        _ledger_add(today, entry_id, f"{desc} already crossed off — no extra 分")
        return {"ok": True, "already": True, "credited": True}
    rate_answer = False
    if path == janus_done.ASK:
        if points is None:
            return {"ok": True, "needs_points": True, "desc": desc, "minutes": minutes}
        pts = janus_done.points_from_answer(points, minutes)
        if pts is None:
            return {"ok": False, "error": f"not a number or rate: {points!r}"}
        rate_answer = janus_done.is_rate_answer(points)
    if time_range:
        text = f"{_safe_title(desc)} {time_range}" + (f" [{pts}]" if pts is not None else "")
    else:
        text = f"{_safe_title(desc)} [{pts}]" if pts is not None else f"{_safe_title(desc)} {minutes}"
    if project:
        text += f" @{project}"
    text += _tag_tokens(entry_tags)
    # Habit tags ride along as extra comma-separated /did items — did-fast
    # processes each independently (其他人 61 → 其他人 0n column, etc.).
    # These are always minutes (0n habit columns track time, not the
    # matched task's points), regardless of the main item's resolution.
    # A tag naming the entry's own project pays nothing more (did-fast's
    # domain-tag rule, 2026-12-26): "@s897 #s897" is s897 once.
    extra = [t for t in habit_tags(janus_done.kid_route(project, tags)[1]) if t != project]
    for t in extra:
        text += f", {t} {janus_done.secondary_minutes(t, minutes, project)}"
    flags: tuple[str, ...] = ()
    if day is not None:
        text += f" {day.month}/{day.day}"
        flags = ("--past-ok",)
    if rate_answer:
        flags += ("--rate",)  # a rate-priced total is still per-minute: split-eligible
    flags += ("--no-credit",)  # this row is the task's entry: no credit to leave open
    if time_range:
        # The range is this entry's own: did-fast rewrites it in place (one
        # Toggl PUT, same id) instead of delete + create (2026-12-16).
        flags += ("--replace-entry", str(entry_id))
    r = _run_did_fast(text, flags, task=janus_done.task_for_entries([entry_id]))
    if r["ok"]:
        note = f"{desc} {pts if pts is not None else minutes} → {r['step']}"
        if r["tag_steps"]:
            note += " + " + ", ".join(r["tag_steps"])
        _ledger_add(today, entry_id, note)
        r["points"] = _credited_total(r.get("credits") or [], pts if pts is not None else minutes)
        _logged_points_add(today, entry_id, r["points"], r.get("credits") or [])
        _ledger_segments(today, r, note)
        # did-fast replaced the swiped entry: its split parts follow.
        new_ids = [i for seg in r.get("segments") or [] for i in seg.get("ids") or []]
        if new_ids:
            entry_points.move_parts(today, [entry_id], new_ids[0], "mobile")
    return r


def _entry_range_and_tags(entry_id: str, today: _dt.date) -> tuple[str | None, list[str]]:
    """("HHMM-HHMM", tags) for a finished Toggl entry that lies within
    `today`, else (None, []) — see log_entry."""
    try:
        e = _get_entry(entry_id, today)
        if not e or (e.get("duration") or 0) < 0 or not e.get("stop"):
            return None, []
        start, end = _parse_iso(e["start"]), _parse_iso(e["stop"])
        if start.date() != today or end.date() != today or end <= start:
            return None, []
        return f"{start:%H%M}-{end:%H%M}", [str(t) for t in (e.get("tags") or [])]
    except Exception as ex:  # noqa: BLE001 — the range is an upgrade, never a blocker
        print(f"[janus-mobile] entry {entry_id}: no range ({ex})", file=sys.stderr)
        return None, []


_TAG_TOKEN_RE = re.compile(r"^(?:-?\w+|😈)$")  # 😈: the agent marker rides along too (2026-12-25)


def _tag_tokens(tags: list[str]) -> str:
    """" #tag" tokens for did-fast (it recreates the Toggl entry from the
    command, so the entry's own tags must ride along or they are lost).
    Only single-word tags: a space inside a tag would leak into the name."""
    return "".join(f" #{t}" for t in tags if _TAG_TOKEN_RE.match(t))


def _ledger_segments(today: _dt.date, r: dict, note: str) -> None:
    """Ledger every Toggl entry did-fast created for a logged command (the
    swiped entry was replaced; a per-block split made several), so the
    timeline shows them logged and a second swipe is refused."""
    for seg in r.get("segments") or []:
        credits = seg.get("credits") or []
        pts = _credited_total(credits, None)
        for eid in seg.get("ids") or []:
            _ledger_add(today, str(eid), note + (f" →{seg['block']}" if seg.get("block") else ""))
            _logged_points_add(today, str(eid), pts, credits)


# In-flight guard for the two actions below: did-fast's point-writing is an
# ACCUMULATING formula append (not idempotent like log_entry's pre-check
# against the ledger, since there's no natural id to ledger a not-yet-
# existing Toggl entry against before the call completes) — a double-tap
# or retry landing while the first request is still in flight would credit
# points twice. Keyed per action+identity; removed in a finally so a failed
# call doesn't wedge future attempts.
_INFLIGHT: set[str] = set()


def convert_event(title: str, start_iso: str, end_iso: str, code: str, is_past: bool,
                  day: _dt.date | None = None) -> dict:
    """Convert a calendar event into Toggl — mirrors tools/tg/janus.py's
    _convert_selected_event. An ALREADY-ENDED event backfills as a
    completed Toggl entry AND grants its points in one did-fast call (its
    Step 5.5 Toggl-entry-creation is keyed off the HHMM-HHMM range). A
    still-open/future event just starts a live tg-fast timer instead —
    there's nothing to grant points for yet."""
    # Sanitize independently of _fetch_events_today's own _safe_title call —
    # this is a public POST endpoint, not guaranteed to only ever receive a
    # title this server already cleaned.
    title = _safe_title(title)
    # A client echoes the title it SAW, which since 2026-11-12 may be the Haiku
    # short; map it back so the Toggl description, _event_tracked and the
    # speedy-meeting title match all keep working on the raw title.
    raw = event_shorts.raw_for(title)
    if raw:
        title = _safe_title(raw)
    key = f"event:{title}|{start_iso}|{end_iso}"
    if key in _INFLIGHT:
        return {"ok": False, "error": "already converting"}
    _INFLIGHT.add(key)
    try:
        start_dt = _parse_iso(start_iso)
        suffix = f" @{code}" if code else ""
        if is_past:
            end_dt = _parse_iso(end_iso)
            text = f"{title} {start_dt:%H%M}-{end_dt:%H%M}{suffix}"
            # A 25/50-min speedy meeting credits its 30/60 slot (2026-10-22),
            # unless a dtd task's own [N] already resolves for the title.
            sp = _speedy_meeting_pts(title, _hhmm_span_min(start_dt, end_dt), is_meeting=True)
            if sp is not None and _resolvable_points(title) is None:
                text += f" [{sp}]"
            flags: tuple[str, ...] = ()
            if day is not None:  # past-day view (2026-10-26): credit that day
                text += f" {day.month}/{day.day}"
                flags = ("--past-ok",)
            r = _run_did_fast(text, flags)
            return {"ok": r["ok"], "mode": "logged", "step": r.get("step"),
                    "credits": r.get("credits") or [],
                    "needs_agent": r.get("needs_agent"), "stderr_tail": r.get("stderr_tail")}
        if day is not None:
            return {"ok": False, "error": "past day — only an ended event can be logged"}
        now = _dt.datetime.now(_tz())
        text = (f"{start_dt:%H%M} {title}{suffix}" if start_dt <= now
               else f"{title}{suffix}")
        try:
            proc = subprocess.run(["/usr/bin/python3", str(TG_FAST), text],
                                  capture_output=True, text=True, timeout=30)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "tg-fast timeout"}
        return {"ok": proc.returncode == 0, "mode": "started",
                "stderr_tail": proc.stderr.strip()[-200:]}
    finally:
        _INFLIGHT.discard(key)


def done_current(entry_id: str, desc: str, project: str, points: str | None = None,
                 kid_ask: bool = False, kid: str | None = None) -> dict:
    """The /done action for the running timer: stop it AND grant its points
    in one shot — mirrors tools/tg/janus.py's _run_current_timer_done. A
    completed HHMM-nowHHMM did-fast command's Toggl-creation step calls
    trim_range() under the hood, which finds the still-open running entry
    covering that exact window and closes/trims it — no separate stop call
    needed. (Desktop's d357-recording-finalize branch is not ported. The
    points prompt is, since 2026-10-28: an unresolvable entry answers
    needs_points and the client re-sends with `points`, per
    lib/janus_done.py.) When
    the running entry DOES match a dtd task (_resolvable_points, see
    log_entry for why this is more reliable than did-fast's own re-match),
    its [N] rides the command explicitly — 2026-08-15 fix, same reasoning
    as log_entry."""
    key = f"done:{entry_id}"
    if key in _INFLIGHT:
        return {"ok": False, "error": "already logging"}
    _INFLIGHT.add(key)
    try:
        e = _get_entry(entry_id)
        if not e:
            return {"ok": False, "error": "entry not found (may have changed elsewhere)"}
        running = (e.get("duration") or 0) < 0 or not e.get("stop")
        if not running:
            return {"ok": False, "error": "not running anymore — reload"}
        try:
            start = _parse_iso(e["start"])
        except Exception:
            return {"ok": False, "error": "bad start time"}
        now = _dt.datetime.now(_tz())
        if (now - start).total_seconds() < 60:
            return {"ok": False, "error": "just started — give it a minute"}
        pts = _resolvable_points(desc)
        if pts is None:  # 25m meeting → [30] (2026-10-22)
            pts = _speedy_meeting_pts(desc, _hhmm_span_min(start, now), day=now.date())
        path = _done_path(desc, pts, now.date())
        e_tags = [str(t) for t in (e.get("tags") or [])]
        kid_code, _ = janus_done.kid_route(project, e_tags, desc)
        if kid_code and kid_code != project:  # xk87 + kid tag → "@xk20" (2026-11-05)
            project = kid_code
            path = janus_done.TASK if pts is not None else janus_done.TIME
        elif (kid_ask or kid is not None) and janus_done.needs_kid(desc, project, e_tags):
            # Untagged math / english / 中文: which kid? (JM 2026-11-07)
            if kid is None:
                return {"ok": True, "needs_kid": True, "desc": desc,
                        "minutes": int((now - start).total_seconds() // 60),
                        "prompt": janus_done.KID_PROMPT}
            kid_code = janus_done.kid_from_answer(kid)
            if kid_code is None:
                return {"ok": False, "error": f"not a kid (20/22/26): {kid!r}"}
            project, path = kid_code, janus_done.TIME
            e_tags.append(kid_code)
        if path == janus_done.CREDITED:
            # Crossed off in dtd first: just stop the timer, no extra 分.
            try:
                proc = subprocess.run(["/usr/bin/python3", str(TG_FAST), "stop"],
                                      capture_output=True, text=True, timeout=30)
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": "tg-fast timeout"}
            _ledger_add(now.date(), entry_id, f"{desc} stopped, already crossed off")
            return {"ok": proc.returncode == 0, "credited": True, "stopped": True,
                    "stderr_tail": proc.stderr.strip()[-200:]}
        flags: tuple[str, ...] = ()
        if path == janus_done.ASK:
            mins = int((now - start).total_seconds() // 60)
            if points is None:
                return {"ok": True, "needs_points": True, "desc": desc, "minutes": mins}
            pts = janus_done.points_from_answer(points, mins)
            if pts is None:
                return {"ok": False, "error": f"not a number or rate: {points!r}"}
            if janus_done.is_rate_answer(points):
                flags = ("--rate",)  # per-minute: split-eligible (SPLIT_MIN_POINTS)
        text = f"{_safe_title(desc)} {start:%H%M}-{now:%H%M}"
        if pts is not None:
            text += f" [{pts}]"
        if project:
            text += f" @{project}"
        text += _tag_tokens(e_tags)
        r = _run_did_fast(text, flags, task=janus_done.task_for_entries([entry_id]))
        if r["ok"]:
            note = f"{desc} done {start:%H%M}-{now:%H%M} → {r['step']}"
            _ledger_add(_dt.datetime.now(_tz()).date(), entry_id, note)
            r["points"] = _credited_total(r.get("credits") or [], pts)
            _logged_points_add(_dt.datetime.now(_tz()).date(), entry_id, r["points"],
                               r.get("credits") or [])
            _ledger_segments(_dt.datetime.now(_tz()).date(), r, note)
        return r
    finally:
        _INFLIGHT.discard(key)


def adjust_points(entry_id: str, desc: str, project: str, answer: str,
                  day: _dt.date | None = None) -> dict:
    """"These points were wrong" (JM 2026-10-28, desktop janus ^G): set a
    logged entry's 分 to `answer` (a total, or a rate like ".5/m") by
    appending the signed difference as a did-fast 分 log in the entry's own
    block (lib/janus_done.adjust_cmd, shared with desktop janus)."""
    today = day or _dt.datetime.now(_tz()).date()
    key = f"adjust:{entry_id}"
    if key in _INFLIGHT:
        return {"ok": False, "error": "already adjusting"}
    _INFLIGHT.add(key)
    try:
        if not project:
            return {"ok": False, "error": "entry has no project code — edit it first"}
        cur = (_logged_view(today)[1].get(str(entry_id)) or {}).get("points")
        closed_in_dtd = cur is None
        if cur is None:
            cur = _dtd_done_points(today).get(_norm_key(desc)) if day is None else None
        if cur is None:
            return {"ok": False, "error": "not logged yet — swipe right to log it"}
        e = _get_entry(entry_id, day=day)
        if not e or not e.get("stop"):
            return {"ok": False, "error": "entry not found or still running"}
        start, end = _parse_iso(e["start"]), _parse_iso(e["stop"])
        minutes = int((end - start).total_seconds() // 60)
        if closed_in_dtd:       # what the row shows, not a flat row-2 weight
            rate = _habit_rate_points(desc, minutes)
            cur = rate if rate is not None else cur
        new = janus_done.points_from_answer(answer, minutes)
        if new is None:
            return {"ok": False, "error": f"not a number or rate: {answer!r}"}
        delta = new - int(cur)
        if delta == 0:
            return {"ok": True, "unchanged": True, "points": new}
        cmd = janus_done.adjust_cmd(desc, project, delta, start, end, past_day=day is not None)
        r = _run_did_fast(cmd, ("--past-ok",) if day is not None else (),
                          task=janus_done.task_for_entries([entry_id]))
        if r["ok"]:
            _logged_points_add(today, entry_id, new, r.get("credits") or [])
            entry_points.record(      # `new` is the shown total: parts stay parts
                today, {str(entry_id): new - entry_points.parts_sum(today, [entry_id])},
                "mobile adjust")
            _ledger_add(today, entry_id, f"{desc} points {cur} → {new} ({delta:+d})")
            r.update(points=new, delta=delta)
        return r
    finally:
        _INFLIGHT.discard(key)


# ---------------------------------------------------------------------------
# Flask
# ---------------------------------------------------------------------------
app = Flask(__name__)

# Usage events in dtd's TSV format (tools/tg/janus_events.py): one action + one
# outcome line per mutating API call, latency in the outcome. Session id is per
# server process; the client's address is on the action line.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tg"))
import janus_events as JE  # noqa: E402
JE.emit("session", "start", (), f"{os.uname().nodename.split('.')[0]} mobile")


def _is_write_request() -> bool:
    """Every POST /api/* may change what the timeline shows; /api/where is a
    location beacon and does not."""
    return (request.method == "POST" and request.path.startswith("/api/")
            and request.path != "/api/where")


@app.teardown_request
def _drop_reads_after_write(_exc=None):
    # teardown, not after_request: it also runs when the handler raised.
    try:
        if _is_write_request():
            _invalidate_reads()
    except Exception:  # noqa: BLE001
        pass


@app.before_request
def _ev_start():
    request._ev_t0 = time.monotonic()
    if _is_write_request():
        _invalidate_reads()
    if request.method == "POST" and request.path.startswith("/api/"):
        body = request.get_json(silent=True) or {}
        ids = [body[k] for k in ("id", "entry_id") if body.get(k)]
        extra = " ".join(str(body[k]) for k in ("desc", "cmd", "start", "end", "project", "minutes") if body.get(k))
        JE.emit("action", request.path[5:], ids, f"{request.remote_addr} {extra}")


@app.after_request
def _ev_end(resp):
    if request.method == "POST" and request.path.startswith("/api/"):
        secs = time.monotonic() - getattr(request, "_ev_t0", time.monotonic())
        JE.emit("outcome", request.path[5:], (), f"{secs:.1f}s http={resp.status_code}")
    return resp


# ── replay-safe writes (2026-12-29, janus iOS airplane mode) ─────────────────
# The phone queues writes while it has no usable internet and replays them
# later. A replay can repeat a write the server already did (the answer was
# lost: timeout, connection cut after the handler ran), and /api/run and
# /api/fill create a new Toggl entry every time. So a queued POST carries
# "client_id" (the outbox item's UUID) and the server does each id once:
#   first time      → run the handler, keep its JSON answer under the id
#   same id again   → return the kept answer, the handler does not run
#   same id, first one still running → wait for it, then return its answer
# Only a JSON answer below 500 is kept; a crash or a non-JSON reply frees the
# id so the retry runs. The in-flight claim is in memory: a server killed
# between doing a write and saving its answer would redo it on replay (a
# narrow window, and the loss-free side of the trade). A POST without
# client_id (the CLI, the web UI, an older app) is untouched.
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{7,63}$")
CLIENT_ID_KEEP_SEC = 14 * 86400     # a queue can sit through a long trip
CLIENT_ID_WAIT_SEC = 40             # under the phone's 45 s request timeout
_CID_LOCK = threading.Lock()
_CID_PENDING: dict[str, threading.Event] = {}


def _client_ids_path() -> Path:
    return STATE_DIR / "janus-mobile-client-ids.json"


def _client_ids_load() -> dict:
    try:
        d = json.loads(_client_ids_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _client_id_of_request() -> str:
    if not _is_write_request():
        return ""
    cid = (request.get_json(force=True, silent=True) or {}).get("client_id")
    return cid if isinstance(cid, str) and CLIENT_ID_RE.match(cid) else ""


def _client_id_replay(rec: dict):
    resp = jsonify(rec.get("body"))
    resp.status_code = int(rec.get("status") or 200)
    resp.headers["X-Janus-Replayed"] = "1"
    return resp


@app.before_request
def _client_id_begin():
    cid = _client_id_of_request()
    if not cid:
        return None
    deadline = time.monotonic() + CLIENT_ID_WAIT_SEC
    while True:
        with _CID_LOCK:
            rec = _client_ids_load().get(cid)
            if rec and rec.get("path") == request.path:
                return _client_id_replay(rec)
            if rec:
                # One id on two routes is a client bug: answer, never guess.
                return jsonify({"ok": False, "error": "client_id reused on another route"}), 409
            running = _CID_PENDING.get(cid)
            if running is None:
                _CID_PENDING[cid] = threading.Event()
                request._client_id = cid
                return None
        left = deadline - time.monotonic()
        if left <= 0 or not running.wait(left):
            # Still running: no verdict yet. 503 + retry tells the phone to
            # keep the write queued and ask again.
            return jsonify({"ok": False, "retry": True, "error": "still running, retry"}), 503


@app.after_request
def _client_id_keep(resp):
    cid = getattr(request, "_client_id", "")
    if cid and resp.status_code < 500 and resp.is_json:
        body = resp.get_json(silent=True)
        if isinstance(body, dict):
            now = time.time()
            with _CID_LOCK:
                d = {k: v for k, v in _client_ids_load().items()
                     if isinstance(v, dict) and now - float(v.get("at") or 0) < CLIENT_ID_KEEP_SEC}
                d[cid] = {"at": now, "path": request.path, "status": resp.status_code, "body": body}
                try:
                    STATE_DIR.mkdir(parents=True, exist_ok=True)
                    tmp = _client_ids_path().with_suffix(".json.tmp")
                    tmp.write_text(json.dumps(d, ensure_ascii=False))
                    os.replace(tmp, _client_ids_path())
                except OSError as e:
                    print(f"client_id ledger write failed: {e}", file=sys.stderr, flush=True)
    return resp


@app.teardown_request
def _client_id_end(_exc=None):
    # teardown: also runs when the handler raised, so a claim never leaks.
    cid = getattr(request, "_client_id", "")
    if cid:
        with _CID_LOCK:
            ev = _CID_PENDING.pop(cid, None)
        if ev is not None:
            ev.set()


@app.route("/api/ping")
def api_ping():
    """The phone's "is janus reachable" probe (airplane mode): no Toggl, no
    Excel, answers in a millisecond."""
    return jsonify({"ok": True, "pong": True})


def _timeline_storable(p: dict) -> bool:
    """Only a clean payload is kept: a full one needs its Σ, no write still
    queued for Excel (it lands later with no request here to drop the copy;
    the payload's own pending_writes is today-only, so ask the daemon) and
    no calendar source in cooldown. The lite pass is Toggl alone."""
    if p.get("lite"):
        return True
    if p.get("points") is None or p.get("pending_writes") or _cal_cooling():
        return False
    if p.get("is_today"):
        return True
    from neon import view as nview
    return not nview.pending_writes()


def _timeline_cached(day: _dt.date | None, lite: bool) -> dict:
    """build_timeline through _READS: concurrent requests for one day share a
    build, and a clean payload answers repeats for a few seconds. is_today is
    in the key, so a today payload is never served as yesterday's after
    midnight. Callers must not mutate the result."""
    today = _dt.datetime.now(_tz()).date()
    d = day or today
    is_today = d == today
    return _READS.get(("tl", d, is_today, lite),
                      TL_TTL_TODAY_SEC if is_today else TL_TTL_PAST_SEC,
                      lambda: build_timeline(day, lite=lite), keep=_timeline_storable)


@app.route("/api/timeline")
def api_timeline():
    try:
        # ?offset=-N views N days back (the CLI's ctrl+/ / ctrl+=). Clamped
        # to the past: the future has no entries and offset>0 would just
        # render a confusing empty day.
        off = request.args.get("offset", type=int) or 0
        day = None
        if off:
            off = max(-366, min(0, off))
            day = _dt.datetime.now(_tz()).date() + _dt.timedelta(days=off)
        # ?lite=1: Toggl-only fast pass for first paint (no calendar, no Neon).
        lite = request.args.get("lite") == "1"
        janus_done.zhongwen_sweep()  # an unanswered 中文 "which kid?" becomes its new-notes line
        return jsonify({"ok": True, **_timeline_cached(day, lite)})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


def _run_tg_cmd(text: str, kid_ask: bool = False) -> dict:
    """One tg-fast.py call → {"ok", "msg"} / {"ok": False, "error"} (the
    web command bar's result shape; the last output line is the flash).
    `kid_ask`: the client shows the 中文 "which kid?" dialog, so tg-fast marks
    its line instead of writing the new-notes warning ($JM_KID_DIALOG)."""
    env = {**os.environ, "JM_KID_DIALOG": "1"} if kid_ask else None
    try:
        proc = subprocess.run(["/usr/bin/python3", str(TG_FAST), text],
                              capture_output=True, text=True, timeout=30, env=env)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "tg-fast timed out"}
    lines = (proc.stdout or proc.stderr or "").strip().splitlines()
    msg = lines[-1] if lines else ""
    if proc.returncode != 0:
        return {"ok": False, "error": msg or f"tg-fast exit {proc.returncode}"}
    if msg.startswith("err:"):
        # tg-fast prints a failure as "err: ..." and exits 0. Seen in
        # headless Chrome 2026-12-29: the bar showed it as a green
        # "err: ... ✓" and cleared the typed text. Same test as /ate below.
        return {"ok": False, "error": msg[4:].strip()}
    m = janus_done.ZHONGWEN_MARK_RE.search(msg)
    if m:
        return {"ok": True, "msg": janus_done.ZHONGWEN_MARK_RE.sub("", msg).strip(), **_kid_warn(m.group(1))}
    return {"ok": True, "msg": msg}


def _did_summary(stdout_text: str) -> str:
    """One toast-able line from did-fast's JSON blob — mirrors desktop
    janus._did_summary (the last stdout line of a did-fast run is literally
    "}"): points granted, agent-needed reasons, already-done skips."""
    try:
        data = json.loads(stdout_text[stdout_text.index("{"):])
    except Exception:
        lines = stdout_text.strip().splitlines()
        return lines[-1] if lines else "(no output)"
    bits = []
    for r in data.get("results", []):
        name = r.get("name", "?")
        if r.get("step") == "refused":
            bits.append(f"✋ {r.get('reason') or name + ': refused'}")
            continue
        fen = r.get("0fen") or {}
        pts = (fen.get("points", 0) or 0) + (fen.get("bonus", 0) or 0)
        # A multi-domain split's other columns (lib/fen_split.py).
        pts += sum((x.get("points") or 0) for x in (fen.get("extra") or []))
        pts += (r.get("hcbi") or {}).get("pts", 0) or 0
        if not pts and r.get("variable_1n"):
            pts = r.get("variable_value") or 0
        closed = " · todoist ✓" if (r.get("todoist") or {}).get("closed") else ""
        bits.append(f"✓ {name} +{pts}分{closed}" if pts else f"✓ {name}{closed}")
    for a in data.get("agent_needed", []):
        bits.append(f"⚠ {a.get('name', '?')}: {a.get('reason', 'needs agent')}")
    for fs in data.get("future_skipped", []):
        bits.append(f"⚠ {fs.get('name', '?')}: {fs.get('warning', 'skipped')}")
    return "  ".join(bits) if bits else "(no results)"


def _run_did_cmd(text: str) -> dict:
    """One did-fast.py call for a typed command (bonus points / [N] range),
    same result shape as _run_tg_cmd. did-fast is the heavy one (Excel
    write over ssh + Todoist), hence the longer timeout (see _run_did_fast)."""
    try:
        proc = subprocess.run(["/usr/bin/python3", str(DID_FAST), text],
                              capture_output=True, text=True, env=janus_done.did_env(),
                              timeout=janus_done.DID_TIMEOUT_SECS)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "did-fast timed out"}
    if proc.stdout and "{" in proc.stdout:
        msg = _did_summary(proc.stdout)
    else:
        lines = (proc.stdout or proc.stderr or "").strip().splitlines()
        msg = lines[-1] if lines else ""
    if proc.returncode != 0 or msg.startswith("✋"):
        return {"ok": False, "error": msg or f"did-fast exit {proc.returncode}"}
    return {"ok": True, "msg": msg}


# ─── Typed-command routing (mirrors desktop janus.py _on_enter) ─────────────
# A trailing " @code" is stripped before the range test so "@m5x2-1" style
# codes can't be mistaken for a range; a `[N]` after the @code is harmless.
_COMPLETED_RANGE_RE = re.compile(r"(?:^|\s)\d{1,4}(?::\d{2})?\s*-\s*\d{1,4}(?::\d{2})?(?=\s|$)")
_TRAILING_AT_RE = re.compile(r"\s@\S+\s*$")
_BONUS_LEAD_RE = re.compile(r"^[+-]\d+(?=\s|$)")   # "+15 @i9", "-10 0g"
_BONUS_ANY_RE = re.compile(r"(?:^|\s)\+\d+\b")      # "read COD deck +10"
_POINTS_ANNOT_RE = re.compile(r"\[-?\d+\]")
# did-fast's TIME_RANGE_RE is strictly HHMM-HHMM; the typed grammar also
# accepts "600-607" and "9:07-9:30", so a did-bound part is normalized.
_RANGE_NORM_RE = re.compile(r"(?<![\d:])(\d{1,2}):?(\d{2})\s*-\s*(\d{1,2}):?(\d{2})(?![\d:])")


def _has_completed_range(part: str) -> bool:
    """True if `part` types an explicit HH:MM-HH:MM / HHMM-HHMM completed
    range (as opposed to a bare description or a backdated "HHMM desc"
    start with no end yet). Same regex as desktop janus."""
    return bool(_COMPLETED_RANGE_RE.search(_TRAILING_AT_RE.sub("", part)))


def _has_bonus_points(part: str) -> bool:
    """True if `part` carries a bare `+N` / leading `-N` points token —
    did-fast's own no-timer immediate-grant syntax ("+10 @i9 read COD
    deck", "-10 0g"). Only a LEADING -N counts, so "-1t"/"-1g" habit names
    and "1815-1843" ranges never match."""
    return bool(_BONUS_LEAD_RE.match(part.strip()) or _BONUS_ANY_RE.search(part))


def _normalize_range(part: str) -> str:
    return _RANGE_NORM_RE.sub(
        lambda m: f"{m.group(1):0>2}{m.group(2)}-{m.group(3):0>2}{m.group(4)}", part)


def resolve_part(part: str) -> tuple[str, bool]:
    """(command, use_did) for one comma-separated part of a typed command —
    the did-vs-tg decision of desktop janus's _resolve_part, minus its
    past-day-view branch (the phone always views today). A bare `+N`/`-N`
    bonus token ALWAYS goes to did-fast (tg-fast would start a live timer
    literally named "+15 @i9"); a completed range carrying `[N]` goes to
    did-fast too (its Step 5.5 creates the same Toggl entry AND writes the
    points). A backdated start with `[N]` but no end ("1823 desc [30]") is
    not done yet, so it stays on tg-fast like everything else."""
    part = part.strip()
    use_did = _has_bonus_points(part) or (
        _has_completed_range(part) and bool(_POINTS_ANNOT_RE.search(part)))
    if use_did:
        part = _normalize_range(part)
    return part, use_did


def split_parts(text: str) -> list[str]:
    """Comma splits multiple commands (desktop convention); run in order.
    Splits on ASCII , ; AND their fullwidth forms ，； — a fullwidth comma
    from a CJK IME (e.g. "0000-0744 睡觉，0744-0810 xk22") otherwise left both
    commands lumped into one bogus part, so the 睡觉 entry never logged. Same
    separator set as did-fast / tg-fast / desktop janus (all split on [,;，；])."""
    return [p.strip() for p in re.split(r"[,;，；]", text) if p.strip()] or [text.strip()]


def _is_plain_switch(cmd: str) -> bool:
    """A tg-fast part that leaves a NEW timer running (a bare description)
    or none at all ("stop") — either way the timer has moved off any /d
    task, so the dtd running hint must go (desktop clears it the same way)."""
    bare = cmd.strip()
    return bare.lower() == "stop" or not re.search(r"\d{3,4}", bare)


# ─── /d <task>: todo + timer in one (mirrors desktop parse_d_command) ───────
_D_CMD_RE = re.compile(r"^/d\s+(\S.*)$", re.S)
_D_TRAIL_RE = re.compile(r"^(\S.*?)\s+/d$", re.S)   # phone-only: "cook ... @xk87 /d"
_ANNOT_RE = re.compile(r"\s*[\[({]-?\d+[\])}]")
DTD_RUNNING_HINT = (Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
                    / "jm" / "dtd-running-hint")
AGENT_CLAIMS = Path.home() / "i446-monorepo/tools/did/agent_claims.py"


def parse_d_command(text: str) -> tuple[str, str] | None:
    """`/d <task>` (or `<task> /d`, accepted here because a phone keyboard
    makes the suffix easier): add <task> to the todo list AND start working
    on it now. Returns (todoist_content, timer_command): the content keeps
    (N)/[N] and @code (agent_claims.new_task turns @code into the label);
    the timer drops the bracketed annotations so tg-fast doesn't name a
    timer "... [20]". None when the text isn't a /d command."""
    t = text.strip()
    m = _D_CMD_RE.match(t) or _D_TRAIL_RE.match(t)
    if not m:
        return None
    content = m.group(1).strip()
    timer = " ".join(_ANNOT_RE.sub("", content).split())
    if not timer or not [w for w in timer.split() if not w.startswith("@")]:
        return None
    return content, timer


def write_dtd_running_hint(task: dict) -> None:
    """Tell every dtd this task's timer is running so it floats to the top —
    same file and name<TAB>epoch<TAB>id format as desktop janus."""
    name = _ANNOT_RE.sub("", task.get("content", "")).strip().lower()
    try:
        DTD_RUNNING_HINT.parent.mkdir(parents=True, exist_ok=True)
        tmp = DTD_RUNNING_HINT.with_suffix(".tmp")
        tmp.write_text(f"{name}\t{int(time.time())}\t{task.get('id', '')}")
        tmp.replace(DTD_RUNNING_HINT)
    except OSError:
        pass


def clear_dtd_running_hint() -> None:
    try:
        DTD_RUNNING_HINT.unlink()
    except OSError:
        pass


def _new_task(content: str) -> dict:
    """agent_claims.new_task(content) — a due-today Todoist task, @code →
    label (the same path as Claude's `/d new`). Loaded by path, like
    desktop janus does: tools/did isn't a package."""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("janus_mobile_agent_claims", AGENT_CLAIMS)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.new_task(content)


def create_todo_task(content: str) -> str:
    try:
        task = _new_task(content)
        write_dtd_running_hint(task)
        return f"+todo {task.get('content', content)}"
    except Exception as e:  # noqa: BLE001 — the timer still starts
        return f"todo err: {e}"


def run_d_command(content: str, timer: str) -> dict:
    todo = create_todo_task(content)
    tg = _run_tg_cmd(timer)
    msg = f"{todo} | {tg.get('msg') or tg.get('error') or ''}"
    return {"ok": True, "msg": msg} if tg.get("ok") else {"ok": False, "error": msg}


# /s: the prayer counter, same grammar as desktop janus's parse_s_command
# (tools/tg/janus.py, 2026-12-04). "/s" = +1, "/s N" = set today's ص cell to N;
# "/ص" works too. Before this, the phone's "/s" fell through to tg-fast and
# started a Toggl timer literally named "/s".
SALAT_FAST = Path.home() / "i446-monorepo/tools/did/salat-fast.py"
_S_CMD_RE = re.compile(r"^/(?:s|ص)(?:\s+(\S+))?$")


def parse_s_command(text: str) -> str | None:
    """"" for /s (+1), the count text for /s N, None when not a /s command.
    The count passes through as typed: salat-fast.py normalizes ٣/三."""
    m = _S_CMD_RE.match(text.strip())
    if not m:
        return None
    return m.group(1) or ""


def run_salat_fast(count: str) -> dict:
    """salat-fast.py → {"ok", "msg": "ص: N"} / {"ok": False, "error"}."""
    try:
        proc = subprocess.run(["/usr/bin/python3", str(SALAT_FAST), *([count] if count else [])],
                              capture_output=True, text=True, timeout=30,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "salat-fast timed out"}
    lines = (proc.stdout or proc.stderr or "").strip().splitlines()
    msg = lines[-1] if lines else ""
    if proc.returncode != 0:
        return {"ok": False, "error": msg or f"salat-fast exit {proc.returncode}"}
    return {"ok": True, "msg": msg or "ص ✓"}


# /out /caf /hiit (2026-12-11, "a value other than s"): same grammar as desktop
# janus's parse_value_command. One hcbi cell each via tools/ate/<name>.py
# ("<number> [when]", SET). The phone's command bar is today-relative, so a
# date phrase ("/out 10 yesterday") passes through for the script to resolve.
# Bare /out and /caf are not values (fall through); bare /hiit means 1.
ATE_DIR = Path.home() / "i446-monorepo/tools/ate"
_VALUE_CMD_RE = re.compile(r"^/(out|caf|hiit)(?:\s+(.+))?$")
_VALUE_NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")


def parse_value_command(text: str) -> tuple[str, str] | None:
    """(name, arg) for /out|/caf|/hiit with a value, None otherwise."""
    m = _VALUE_CMD_RE.match(text.strip())
    if not m:
        return None
    name, arg = m.group(1), (m.group(2) or "").strip()
    if not _VALUE_NUM_RE.search(arg):
        if name != "hiit":
            return None if not arg else (name, arg)
        arg = f"1 {arg}".strip()
    return name, arg


def run_value_cmd(name: str, arg: str) -> dict:
    """tools/ate/<name>.py → {"ok", "msg"} / {"ok": False, "error"}."""
    try:
        proc = subprocess.run(["/usr/bin/python3", str(ATE_DIR / f"{name}.py"), arg],
                              capture_output=True, text=True, timeout=30,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"/{name} timed out"}
    lines = (proc.stdout or proc.stderr or "").strip().splitlines()
    msg = lines[-1] if lines else ""
    if proc.returncode != 0:
        return {"ok": False, "error": msg or f"/{name} exit {proc.returncode}"}
    return {"ok": True, "msg": msg or f"{name} ✓"}


def run_command(text: str, kid_ask: bool = False) -> dict:
    """The CLI's typed-command path, for the web command bar (2026-10-05),
    routed like desktop janus's Enter handler (2026-10-17): `/d <task>`
    creates the todo and starts its timer; each comma-separated part then
    goes to did-fast (bonus `+N`, or a completed range with `[N]`) or
    tg-fast (everything else: "coffee @epcn", "1400 coffee", "0000-0550
    睡觉"), sequentially, one subprocess at a time."""
    # `set SHEET!COL VALUE [M/D]`: a hand edit through the daemon, same
    # grammar as desktop janus (lib/neon_hand_edit.py, 2026-11-29). The iOS
    # app's command bar posts here too.
    edited = neon_hand_edit.run(text, _dt.datetime.now(_tz()).date())
    if edited is not None:
        return edited
    s_count = parse_s_command(text)
    if s_count is not None:
        return run_salat_fast(s_count)
    value_cmd = parse_value_command(text)
    if value_cmd is not None:
        return run_value_cmd(*value_cmd)
    # /ate (2026-12-26): a food entry for hcbi, routed before split_parts.
    # Without this the phone comma-split "/ate mocha, 580, 21, berries" into
    # four live timers (desktop janus routes it the same way, janus_ate).
    ate = janus_ate.parse(text)
    if ate:
        line = janus_ate.run_ate(ate)
        if line.startswith("err:"):
            return {"ok": False, "error": line[4:].strip()}
        return {"ok": True, "msg": line}
    d_cmd = parse_d_command(text)
    if d_cmd:
        return run_d_command(*d_cmd)
    pairs = [resolve_part(p) for p in split_parts(text)]
    results = []
    for cmd, use_did in pairs:
        r = _run_did_cmd(cmd) if use_did else _run_tg_cmd(cmd, kid_ask)
        if r.get("ok") and not use_did and _is_plain_switch(cmd):
            clear_dtd_running_hint()  # the timer moved off any /d task
        results.append(r)
    if len(results) == 1:
        return results[0]
    msgs = [r.get("msg") or r.get("error") or "" for r in results]
    joined = " | ".join(msgs)
    # One dialog at most; a second untagged 中文 in the same line is noted
    # in new-notes when its grace runs out.
    warn = next(({"kid_warn": r["kid_warn"]} for r in results if r.get("kid_warn")), {})
    if all(r.get("ok") for r in results):
        return {"ok": True, "msg": joined, **warn}
    return {"ok": False, "error": joined, **warn}


@app.route("/api/run", methods=["POST"])
def api_run():
    b = request.get_json(force=True, silent=True) or {}
    text = fen_split.fullwidth_points((b.get("text") or "").strip())
    if not text:
        return jsonify({"ok": False, "error": "nothing to run"}), 400
    return jsonify(run_command(text, kid_ask=bool(b.get("kid_ask"))))


@app.route("/api/kid-tag", methods=["POST"])
def api_kid_tag():
    """Answer to the 中文 "which kid?" dialog: {"id", "kid": "xk20"|"xk22"},
    or {"id", "dismiss": true}."""
    b = request.get_json(force=True, silent=True) or {}
    if not b.get("id"):
        return jsonify({"ok": False, "error": "id required"}), 400
    return jsonify(kid_tag(str(b["id"]), None if b.get("dismiss") else str(b.get("kid") or "")))


@app.route("/api/fill", methods=["POST"])
def api_fill():
    b = request.get_json(force=True, silent=True) or {}
    desc = fen_split.fullwidth_points((b.get("desc") or "").strip())
    if not desc:
        return jsonify({"ok": False, "error": "no description"}), 400
    return jsonify(fill_gap(desc, b.get("start") or "", b.get("end") or "",
                            tags=b.get("tags") or [], project=(b.get("project") or "").strip(),
                            day=_parse_day(b.get("date")), kid_ask=bool(b.get("kid_ask"))))


@app.route("/api/log", methods=["POST"])
def api_log():
    b = request.get_json(force=True, silent=True) or {}
    if not b.get("id") or not b.get("desc"):
        return jsonify({"ok": False, "error": "id+desc required"}), 400
    return jsonify(log_entry(str(b["id"]), fen_split.fullwidth_points(b["desc"].strip()),
                             int(b.get("minutes") or 0), (b.get("project") or "").strip(),
                             tags=b.get("tags") or [], day=_parse_day(b.get("date")),
                             points=None if b.get("points") is None else str(b["points"]),
                             kid_ask=bool(b.get("kid_ask")),
                             kid=None if b.get("kid") is None else str(b["kid"])))


@app.route("/api/edit", methods=["POST"])
def api_edit():
    b = request.get_json(force=True, silent=True) or {}
    if not b.get("id"):
        return jsonify({"ok": False, "error": "id required"}), 400
    r = edit_entry(str(b["id"]), fen_split.fullwidth_points(b.get("desc") or ""),
                   (b.get("start") or "").strip(), (b.get("end") or "").strip(),
                   (b.get("project") or "").strip(),
                   tags=b.get("tags") if "tags" in b else None, day=_parse_day(b.get("date")))
    if not r.get("ok"):
        # A refused edit only ever surfaced as a phone toast, which is gone
        # by the time anyone asks "what did it say?" (2026-09-24). One line
        # on stderr (the launchd .err file) keeps it diagnosable.
        print(f"EDIT REFUSED id={b.get('id')} desc={b.get('desc')!r} "
              f"start={b.get('start')!r} end={b.get('end')!r} "
              f"project={b.get('project')!r}: {r.get('error')}",
              file=sys.stderr, flush=True)
    return jsonify(r)


@app.route("/api/delete-event", methods=["POST"])
def api_delete_event():
    b = request.get_json(force=True, silent=True) or {}
    # hide_only (2026-11-12: JM "swipe left should hide from janis only"):
    # any truthy JSON value hides without deleting; absent/false = old delete.
    r = delete_calendar_event((b.get("title") or "").strip(), b.get("start_iso") or "",
                              b.get("end_iso") or "", str(b.get("event_id") or ""),
                              str(b.get("calendar_id") or ""),
                              hide_only=bool(b.get("hide_only")))
    return jsonify(r), (200 if r.get("ok") else 400)


@app.route("/api/adjust-points", methods=["POST"])
def api_adjust_points():
    b = request.get_json(force=True, silent=True) or {}
    if not b.get("id") or not b.get("desc") or b.get("points") is None:
        return jsonify({"ok": False, "error": "id+desc+points required"}), 400
    return jsonify(adjust_points(str(b["id"]), fen_split.fullwidth_points(b["desc"].strip()), (b.get("project") or "").strip(),
                                 str(b["points"]), day=_parse_day(b.get("date"))))


@app.route("/api/split", methods=["POST"])
def api_split():
    b = request.get_json(force=True, silent=True) or {}
    if not b.get("id") or b.get("mode") not in ("top", "bottom"):
        return jsonify({"ok": False, "error": "id+mode(top|bottom) required"}), 400
    return jsonify(split_entry(str(b["id"]), b["mode"], day=_parse_day(b.get("date"))))


@app.route("/api/delete", methods=["POST"])
def api_delete():
    b = request.get_json(force=True, silent=True) or {}
    if not b.get("id"):
        return jsonify({"ok": False, "error": "id required"}), 400
    return jsonify(delete_entry(str(b["id"]), day=_parse_day(b.get("date"))))


@app.route("/api/convert-event", methods=["POST"])
def api_convert_event():
    b = request.get_json(force=True, silent=True) or {}
    if not b.get("title") or not b.get("start_iso") or not b.get("end_iso"):
        return jsonify({"ok": False, "error": "title+start_iso+end_iso required"}), 400
    return jsonify(convert_event(fen_split.fullwidth_points(b["title"]), b["start_iso"], b["end_iso"],
                                 (b.get("code") or "").strip(), bool(b.get("is_past")),
                                 day=_parse_day(b.get("date"))))


@app.route("/api/done-current", methods=["POST"])
def api_done_current():
    b = request.get_json(force=True, silent=True) or {}
    if not b.get("id") or not b.get("desc"):
        return jsonify({"ok": False, "error": "id+desc required"}), 400
    return jsonify(done_current(str(b["id"]), fen_split.fullwidth_points(b["desc"].strip()), (b.get("project") or "").strip(),
                                points=None if b.get("points") is None else str(b["points"]),
                                kid_ask=bool(b.get("kid_ask")),
                                kid=None if b.get("kid") is None else str(b["kid"])))


@app.route("/api/where", methods=["POST"])
def api_where():
    """Phone beacon (lib/where.py), same as dtd web's: browser zone,
    attributed to the Tailscale device behind the request IP."""
    import where
    tz = (request.get_json(silent=True) or {}).get("tz", "")
    dev = where.record_peer(_peer_ip(), str(tz))
    return jsonify({"ok": bool(dev), "device": dev})

def _peer_ip() -> str:
    """Same as dtd's: behind `tailscale serve` (https://…:5561) the proxy
    connects from loopback and the phone's tailnet IP is in X-Forwarded-For;
    only loopback is trusted to forward."""
    ip = request.remote_addr or ""
    if ip in ("127.0.0.1", "::1"):
        fwd = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        if fwd:
            ip = fwd
    return ip


# The edit dialog's one-tap tags (2026-12-30), the same list as the iOS sheet
# (InkwellCore TagEdit.quickPicks): value tiers, then the kids.
TAG_QUICK_PICKS = ["-1", "-2", "-3", "xk20", "xk22", "xk26"]


@app.route("/api/projects")
def api_projects():
    """Project codes, plus what the web edit dialog needs to draw in colour
    (2026-12-30): each code's colour, the quick-pick tags, and the chip for
    every tag that stands for something (tag_chip), so the page only draws."""
    codes = sorted(PROJECT_MAP.keys())
    named = set(codes) | set(COLORS) | set(TAG_QUICK_PICKS) | set(DISPLAY_TAG_COLORS) | set(SUBPROJECTS)
    chips = {t: tag_chip(t) for t in sorted(named)}
    return jsonify({"ok": True, "codes": codes,
                    "colors": {c: COLORS.get(c, DEFAULT_COLOR) for c in codes},
                    "tag_picks": TAG_QUICK_PICKS,
                    "tag_chips": {t: c for t, c in chips.items() if c["bg"]}})


# Neon tabs (2026-12-12): the TUI's ^T sheets, laid out by tools/tg/neon_tabs
# for the asking phone's width. All of it is in neon_mobile.py; read-only.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import neon_mobile  # noqa: E402


@app.route("/api/neon")
def api_neon():
    try:
        return jsonify(neon_mobile.payload(request.args.get("tab", ""),
                                           request.args.get("cols", 58),
                                           request.args.get("page", 0)))
    except Exception as e:  # noqa: BLE001 -- the page shows the reason, not a 500
        return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}"}), 500


@app.route("/api/neon/tabs")
def api_neon_tabs():
    try:
        return jsonify(neon_mobile.tab_list())
    except Exception as e:  # noqa: BLE001
        return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}"}), 500


@app.route("/neon")
def neon_page():
    return neon_mobile.PAGE


@app.route("/")
def index():
    return render_template_string(PAGE)


# ---------------------------------------------------------------------------
# Frontend — same terminal styling as mobile dtd, single file, no deps
# ---------------------------------------------------------------------------
PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, user-scalable=no">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>janus</title>
<style>
  :root { --bg:#1b1b1b; --dim:#777; --go:#00e676; --gap:#555; }
  * { box-sizing:border-box; -webkit-tap-highlight-color:transparent; }
  html,body { margin:0; height:100%; background:var(--bg); color:#cfcfcf;
    font:15px/1.2 ui-monospace,"SF Mono",Menlo,Monaco,"Cascadia Mono",monospace;
    -webkit-font-smoothing:antialiased; }
  header { position:sticky; top:0; z-index:5;
    padding:calc(env(safe-area-inset-top) + 9px) 14px 8px;
    background:#1b1b1bee; backdrop-filter:blur(6px);
    display:flex; align-items:center; justify-content:space-between;
    border-bottom:1px solid #2a2a2a; }
  header { flex-wrap:wrap; row-gap:7px; }
  #untracked { flex-basis:100%; order:-1; display:none; background:#e53935; color:#fff;
    font-weight:700; padding:6px 10px; border-radius:6px; }
  #untracked.show { display:block; }
  #cmdbar { flex-basis:100%; display:flex; }
  #cmd { flex:1; background:#111; color:inherit; border:1px solid #333; border-radius:8px;
    padding:8px 10px; font:inherit; font-size:16px; }
  header .brand { font-weight:700; letter-spacing:1px; }
  header .brand b { color:var(--go); }
  .tally { color:var(--dim); font-variant-numeric:tabular-nums; }
  .tally b { color:var(--go); }
  #reload, .navb { background:none; border:1px solid #333; color:var(--dim);
    border-radius:6px; padding:3px 9px; font-family:inherit; font-size:15px; }
  .hbtns { display:flex; gap:6px; }
  .navb:disabled { opacity:.3; }
  #dayBadge { display:none; color:#e5a000; font-weight:700; }
  main { padding:2px 0 calc(env(safe-area-inset-bottom) + 60px); }
  .div { color:var(--dim); padding:8px 14px 2px; font-size:12px; letter-spacing:1px;
    border-top:1px solid #242424; display:flex; justify-content:space-between; align-items:center; }
  .div .bp { letter-spacing:0; font-variant-numeric:tabular-nums; }
  .div .bp b { color:var(--go); }
  .div .n1 { background:#b3261e; color:#fff; font-weight:700; border-radius:4px;
    padding:0 5px; margin-left:6px; }
  /* Habit strip (2026-11-10): the terminal's two chip lines under the header
     -- pending habits / YTD owed / prayer, then Daily Dozen behind / hcb / kcal. */
  #hstrip { display:none; padding:4px 14px 2px; border-bottom:1px solid #242424; }
  #hstrip.show { display:block; }
  #hstrip .hs { display:flex; flex-wrap:wrap; gap:3px 4px; margin:2px 0; }
  #hstrip .hs span { color:#fff; font-weight:700; font-size:12px; line-height:18px;
    padding:0 6px; border-radius:4px; white-space:nowrap; }
  .tags { font-size:11px; color:var(--dim); white-space:nowrap; overflow:hidden;
    text-overflow:ellipsis; max-width:30%; }
  .tags .chip { font-weight:700; padding:0 4px; border-radius:3px; }
  .row { position:relative; overflow:hidden; }
  .row .track { position:absolute; inset:0; background:var(--go); color:#003;
    font-weight:800; display:flex; align-items:center; padding-left:16px; opacity:0; }
  .row .track.edit { background:#2979ff; color:#001a3d;
    justify-content:flex-end; padding-left:0; padding-right:16px; }
  .line { position:relative; display:flex; align-items:center; gap:10px;
    padding:9px 14px; background:var(--bg); min-height:38px;
    transform:translateX(0); transition:transform .05s linear; will-change:transform;
    touch-action:pan-y; }
  .line.snap { transition:transform .22s cubic-bezier(.2,.7,.2,1); }
  .ttl { flex:1; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .meta { white-space:nowrap; font-variant-numeric:tabular-nums; color:var(--dim); }
  .gaprow .ttl { color:var(--gap); font-style:italic; }
  .logged .ttl::after { content:" ✓"; color:var(--go); }
  .running .ttl::before { content:"▶ "; color:var(--go); }
  .eventrow { border-left:2px dashed currentColor; padding-left:12px; }
  .eventrow .ttl::before { content:"◇ "; }
  .converting { opacity:.45; pointer-events:none; }
  .empty,.loading { text-align:center; color:var(--dim); padding:60px 20px; }
  .toast { position:fixed; left:50%; bottom:calc(env(safe-area-inset-bottom) + 20px);
    transform:translateX(-50%) translateY(16px); background:var(--go); color:#003;
    font-weight:700; padding:9px 18px; border-radius:8px; opacity:0; transition:.22s;
    z-index:20; pointer-events:none; }  /* faded out it still sat over the dialog's save button (2026-12-29) */
  .toast.show { opacity:1; transform:translateX(-50%) translateY(0); }
  .toast.err { background:#ff4081; color:#2a0010; }
  #dlg, #editDlg { position:fixed; inset:0; background:#000a; z-index:10; display:none;
    align-items:flex-end; }
  #dlg.show, #editDlg.show { display:flex; }
  #dlg .card, #editDlg .card { background:#232323; width:100%; padding:16px 16px
    calc(env(safe-area-inset-bottom) + 16px); border-radius:14px 14px 0 0; }
  #dlg h3, #editDlg h3 { margin:0 0 12px; font-size:15px; color:#cfcfcf; font-weight:700; }
  #dlg input, #editDlg input { width:100%; background:#1b1b1b; border:1px solid #333;
    color:#cfcfcf; font:15px ui-monospace,Menlo,monospace; border-radius:8px; padding:10px 12px;
    margin-bottom:10px; }
  #dlg .times, #editDlg .times { display:flex; gap:10px; }
  #dlg .times input, #editDlg .times input { flex:1; text-align:center; }
  .ongoing-row { display:flex; align-items:center; gap:6px; font-size:.9em; margin:4px 0; }
  #dlg .btns, #editDlg .btns { display:flex; gap:10px; margin-top:4px; }
  #dlg button, #editDlg button { flex:1; font:700 15px ui-monospace,Menlo,monospace; border:none;
    border-radius:8px; padding:12px; }
  #dlg .save, #editDlg .save { background:var(--go); color:#003; }
  #dlg .cancel, #editDlg .cancel { background:#333; color:#aaa; }
  #editDlg .split { background:#2979ff; color:#001a3d; }
  /* Tags box (2026-12-30): the current tags as chips and the add field in
     one box; the placeholder says "no tags" when there are none. Chips are
     spans, not buttons, so the dialog's button rule leaves them alone. */
  #editDlg .tagbox { display:flex; flex-wrap:wrap; gap:6px; align-items:center; background:#1b1b1b;
    border:1px solid #333; border-radius:8px; padding:6px 8px; margin-bottom:10px; }
  #editDlg .tagbox input { flex:1; min-width:120px; width:auto; border:none; margin:0;
    padding:4px; background:transparent; outline:none; }
  #editDlg #e-chips { display:contents; }
  #editDlg .tchip { font:700 12px ui-monospace,Menlo,monospace; padding:3px 7px; border-radius:4px;
    background:#444; color:#cfcfcf; white-space:nowrap; cursor:pointer; border:2px solid transparent; }
  #editDlg .tchip.sel { border-color:#e6e6e0; }
  #editDlg .chiprow { display:flex; gap:6px; overflow-x:auto; margin-bottom:10px; scrollbar-width:none; }
  #editDlg .chiprow:empty { display:none; }
  /* 中文 "which kid?" (2026-12-29): a sheet over the timeline. A tap on the
     dim backdrop or "not now" dismisses it; the entry already exists. */
  #kidDlg { position:fixed; inset:0; background:#000a; z-index:12; display:none; align-items:flex-end; }
  #kidDlg.show { display:flex; }
  #kidDlg .card { background:#232323; width:100%; padding:16px 16px
    calc(env(safe-area-inset-bottom) + 16px); border-radius:14px 14px 0 0; }
  #kidDlg h3 { margin:0 0 4px; font-size:15px; color:#ffb300; font-weight:700; }
  #kidDlg p { margin:0 0 12px; font-size:13px; color:#999; }
  #kidDlg .btns { display:flex; gap:10px; }
  #kidDlg button { flex:1; font:700 15px ui-monospace,Menlo,monospace; border:none;
    border-radius:8px; padding:12px; }
  #kidDlg .kid { background:var(--go); color:#003; }
  #kidDlg .cancel { background:#333; color:#aaa; }
  #editDlg input:disabled { opacity:.4; }
  .fab { position:fixed; right:16px; bottom:calc(env(safe-area-inset-bottom) + 16px);
    width:52px; height:52px; border-radius:50%; border:none; background:var(--go);
    color:#003; font:700 26px/1 ui-monospace,Menlo,monospace; box-shadow:0 2px 10px #0008;
    z-index:8; display:flex; align-items:center; justify-content:center; }
  .fab:active { transform:scale(.94); }
  .fab.quick { right:78px; background:#2979ff; color:#001a3d; font-size:22px; }
</style>
</head>
<body>
<header>
  <div id="untracked"></div>
  <div class="brand">jan<b>u</b>s</div>
  <span id="dayBadge"></span>
  <div class="tally"><b id="pts">–</b> 分<span id="lpts" style="opacity:.6"></span> · <span id="trk">0:00</span></div>
  <div class="hbtns">
    <button class="navb" id="dprev" title="previous day">‹</button>
    <button class="navb" id="dnext" title="next day" disabled>›</button>
    <button id="reload">↻</button>
  </div>
  <form id="cmdbar" onsubmit="runCmd(event)">
    <input id="cmd" placeholder="coffee 1400-1415 @epcn · same as the CLI" autocomplete="off"
      autocapitalize="off" autocorrect="off" spellcheck="false" enterkeyhint="go">
  </form>
</header>
<div id="hstrip"></div>
<main id="list"><div class="loading">loading…</div></main>

<div id="dlg">
  <div class="card">
    <h3 id="dlgTitle">fill gap</h3>
    <input id="d-desc" placeholder="description (@code for project)" autocomplete="off">
    <input id="d-tags" placeholder="tags (comma or space separated)" autocomplete="off" autocapitalize="off">
    <label id="d-ongoing-row" class="ongoing-row">
      <input type="checkbox" id="d-ongoing" onchange="toggleOngoing()"> ongoing (no end yet)
    </label>
    <div class="times">
      <input id="d-start" type="time" step="60">
      <input id="d-end" type="time" step="60">
    </div>
    <div class="btns">
      <button class="cancel" onclick="closeDlg()">cancel</button>
      <button class="save" onclick="saveDlg()">save</button>
    </div>
  </div>
</div>

<div id="editDlg">
  <div class="card">
    <h3>edit entry</h3>
    <input id="e-desc" placeholder="description" autocomplete="off">
    <div class="times">
      <input id="e-start" type="time" step="60">
      <input id="e-end" type="time" step="60">
    </div>
    <input id="e-project" list="projlist" placeholder="project (free text)" autocomplete="off" autocapitalize="off">
    <datalist id="projlist"></datalist>
    <div id="e-codes" class="chiprow"></div>
    <div class="tagbox" onclick="if(event.target===this) document.getElementById('e-tags').focus()">
      <span id="e-chips"></span>
      <input id="e-tags" placeholder="no tags · add tag (# optional)" autocomplete="off" autocapitalize="off">
    </div>
    <div id="e-picks" class="chiprow"></div>
    <div class="btns">
      <button class="cancel" onclick="closeEditDlg()">cancel</button>
      <button class="save" onclick="saveEdit()">save</button>
    </div>
    <div class="btns" style="margin-top:8px">
      <button class="split" onclick="doSplit('top')">split top</button>
      <button class="split" onclick="doSplit('bottom')">split bottom</button>
    </div>
  </div>
</div>
<div id="kidDlg" onclick="if(event.target===this) answerKid(null)">
  <div class="card">
    <h3>⚠ 中文 has no kid tag</h3>
    <p>It is logged. Whose lesson was it?</p>
    <div class="btns">
      <button class="kid" id="kid-xk20" onclick="answerKid('xk20')">Theo</button>
      <button class="kid" id="kid-xk22" onclick="answerKid('xk22')">Ren</button>
      <button class="cancel" id="kid-none" onclick="answerKid(null)">not now</button>
    </div>
  </div>
</div>
<button class="fab quick" id="fabQuick" onclick="quickPlaceholder()" title="quick placeholder — starts now, no details">⚡</button>
<button class="fab" id="fab" onclick="openAddDlg()">+</button>
<div class="toast" id="toast"></div>

<script>
// where beacon (lib/where.py): this phone's zone decides "today" everywhere.
function whereBeacon(){ try { fetch('/api/where', {method:'POST', headers:{'Content-Type':'application/json'},
  body: JSON.stringify({tz: Intl.DateTimeFormat().resolvedOptions().timeZone})}).catch(()=>{}); } catch(e){} }
whereBeacon();
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible') return;
  whereBeacon();
  load();  // the page has no interval poll: re-opening the phone IS the poll
});
const list = document.getElementById('list');
const toastEl = document.getElementById('toast');
const dlg = document.getElementById('dlg');

function toast(msg, err){
  toastEl.textContent = msg;
  toastEl.classList.toggle('err', !!err);
  toastEl.classList.add('show');
  clearTimeout(toastEl._t);
  toastEl._t = setTimeout(()=>toastEl.classList.remove('show'), 1800);
}

// Red pinned banner (2026-10-17): no timer running and the last entry ended
// >= 30 min ago. Server-computed (untracked_since/untracked_min), refreshed
// with every timeline load — including the visibility reload below.
function untrackedBanner(since, mins){
  const el = document.getElementById('untracked');
  if(!since){ el.classList.remove('show'); el.textContent = ''; return; }
  el.textContent = 'untracked since '+since+' · '+mins+'m';
  el.classList.add('show');
}

// Day navigation (2026-10-18): ‹ / › view past days, the mobile mirror of the
// CLI's ctrl+/ / ctrl+=. Past days are VIEW-ONLY — fill/log/edit/cmdbar all
// target today on the server, so their entry points hide/unbind off today.
let dayOffset = 0, viewingToday = true;

function dayBadge(iso){
  const el = document.getElementById('dayBadge');
  if(viewingToday){ el.style.display = 'none'; el.textContent = ''; }
  else {
    const dt = new Date(iso + 'T12:00:00');
    el.textContent = '◀ ' + dt.toLocaleDateString(undefined, {weekday:'short', month:'numeric', day:'numeric'});
    el.style.display = '';
  }
  document.getElementById('dnext').disabled = dayOffset === 0;
  for(const id of ['fab','fabQuick','cmdbar'])
    document.getElementById(id).style.display = viewingToday ? '' : 'none';
}

function apply(d){
  viewingToday = d.is_today !== false;
  dayBadge(d.date);
  // lite pass has no Neon read — keep the dash rather than flashing it empty
  if(!d.lite || d.points != null)
    document.getElementById('pts').textContent = (d.points==null?'–':d.points);
  // Ledger Σ shown only when it disagrees with what's displayed (step 4a shadow).
  if(!d.lite){
    var lp=document.getElementById('lpts');
    if(lp) lp.textContent=((d.ledger_points==null||d.ledger_points==d.points)?'':' ⌁'+d.ledger_points)
      +(d.pending_writes?' ⏳'+d.pending_writes:'');
  }
  document.getElementById('trk').textContent =
    Math.floor(d.tracked_min/60)+':'+String(d.tracked_min%60).padStart(2,'0');
  untrackedBanner(d.untracked_since, d.untracked_min);
  // Habit strip rides the full pass only; the lite pass keeps whatever is
  // up (same rule as the 分 tally above). A past day or a failed read clears it.
  if(!d.lite) renderStrip(d.habits || null);
  render(d.rows);
}

function renderStrip(h){
  const el = document.getElementById('hstrip');
  el.textContent = '';
  const lines = h ? [h.line1 || [], h.line2 || []].filter(l => l.length) : [];
  for(const line of lines){
    const row = document.createElement('div'); row.className = 'hs';
    for(const c of line){
      const sp = document.createElement('span');
      sp.textContent = c.text; sp.style.background = c.bg || '#444';
      row.appendChild(sp);
    }
    el.appendChild(row);
  }
  el.classList.toggle('show', lines.length > 0);
}

// Two-phase load (2026-10-18, TTFT): a lite pass (Toggl entries + gaps only,
// no calendar subprocesses, no Neon/Excel reads) paints the timeline fast;
// the full payload replaces it when it lands. A stale response from an
// outdated load (day switched mid-flight) is dropped via loadSeq.
let loadSeq = 0;
async function load(){
  const seq = ++loadSeq;
  list.innerHTML = '<div class="loading">loading…</div>';
  const url = lite => '/api/timeline?' +
    [lite ? 'lite=1' : '', dayOffset ? 'offset=' + dayOffset : ''].filter(Boolean).join('&');
  let fullDone = false, litePainted = false;
  fetch(url(true)).then(r => r.json()).then(d => {
    if(seq === loadSeq && !fullDone && d.ok){ litePainted = true; apply(d); }
  }).catch(()=>{});
  try {
    const r = await fetch(url(false));
    const d = await r.json();
    if(seq !== loadSeq) return;
    if(!d.ok) throw new Error(d.error||'fetch failed');
    fullDone = true;
    apply(d);
  } catch(e){
    if(seq !== loadSeq) return;
    if(litePainted) toast('full load failed: '+e.message, true);
    else list.innerHTML = '<div class="empty">⚠ '+e.message+'</div>';
  }
}

let dayRows = [];
function render(rows){
  dayRows = rows;
  if(!rows.length){ list.innerHTML = '<div class="empty">no entries yet</div>'; return; }
  list.innerHTML = '';
  for(const r of rows){
    if(r.type === 'divider'){
      const d = document.createElement('div');
      d.className = 'div';
      const lab = document.createElement('span'); lab.textContent = r.label;
      d.appendChild(lab);
      // Block Σ分 (0分 G:O) + -1₦ ritual score chip, like desktop janus.
      if(r.pts != null || r.n1 != null){
        const bp = document.createElement('span'); bp.className = 'bp';
        if(r.pts != null){ const b = document.createElement('b'); b.textContent = r.pts;
          bp.appendChild(b); bp.appendChild(document.createTextNode('分')); }
        if(r.n1 != null){ const n = document.createElement('span'); n.className = 'n1';
          n.textContent = r.n1; bp.appendChild(n); }
        d.appendChild(bp);
      }
      list.appendChild(d);
    } else {
      list.appendChild(makeRow(r));
    }
  }
  list.scrollIntoView(false);
  window.scrollTo(0, document.body.scrollHeight);
}

function trackLabel(r){
  if(r.type === 'gap') return '+ fill';
  if(r.type === 'event') return r.is_past ? 'log 分 ('+r.minutes+'m)' : (r.started ? 'resume tracking' : 'start tracking');
  // r.points is set when this entry's description exact-matches a real
  // dtd/Todoist task's [N] — show what will ACTUALLY be credited, not the
  // elapsed minutes (2026-08-15: those two numbers are frequently
  // different, and the swipe used to always imply minutes = points).
  if(r.running) return r.points != null ? 'done ✓ ('+r.points+'分)' : 'done ✓ (stop + log)';
  if(r.points != null) return 'log '+r.points+'分';
  // Multiplied 0n habit (hiit = 2×min in Neon) — show the real credit.
  if(r.rate_points != null) return 'log '+r.rate_points+'分 ('+r.minutes+'m)';
  return 'neon log 分 ('+r.minutes+'m)';
}

function makeRow(r){
  const row = document.createElement('div');
  row.className = 'row';
  const track = document.createElement('div');
  track.className = 'track';
  track.textContent = trackLabel(r);
  row.appendChild(track);

  // Left-swipe reveal (edit) — entries only; gaps and calendar events have
  // nothing to edit (an event isn't a Toggl entry yet).
  let trackEdit = null;
  if(r.type === 'entry'){
    trackEdit = document.createElement('div');
    trackEdit.className = 'track edit';
    trackEdit.textContent = 'edit';
    row.appendChild(trackEdit);
  }

  const line = document.createElement('div');
  line.className = 'line' + (r.type==='gap'?' gaprow':'') + (r.type==='event'?' eventrow':'') +
    (r.logged?' logged':'') + (r.running?' running':'');
  if(r.type==='entry' || r.type==='event') line.style.color = r.color;
  const ttl = document.createElement('span');
  ttl.className = 'ttl';
  ttl.textContent = r.type==='gap' ? '· empty ·' : (r.type==='event' ? r.title : r.desc);
  const meta = document.createElement('span');
  meta.className = 'meta';
  meta.textContent = r.start+'–'+r.end+' · '+r.minutes+'m';
  line.appendChild(ttl);
  if(r.tags && r.tags.length){
    const tg = document.createElement('span');
    tg.className = 'tags';
    // One chip per tag, in the tag's own colour as the server resolved it
    // (tag_chip, 2026-12-26); a tag with no colour stays dim.
    (r.tag_chips || r.tags.map(t=>({text:'#'+t, bg:'', ink:''}))).forEach(c=>{
      const s = document.createElement('span');
      s.textContent = c.text;
      if(c.bg){ s.className = 'chip'; s.style.background = c.bg; s.style.color = c.ink || '#fff'; }
      tg.appendChild(s); tg.appendChild(document.createTextNode(' '));
    });
    line.appendChild(tg);
  }
  line.appendChild(meta);
  row.appendChild(line);
  if(viewingToday) bindSwipe(row, line, track, trackEdit, r);
  return row;
}

function bindSwipe(row, line, track, trackEdit, r){
  let x0=null, dx=0, dragging=false;
  const W = () => row.offsetWidth;
  const start = x=>{ x0=x; dx=0; dragging=true; line.classList.remove('snap'); };
  const move = x=>{
    if(!dragging) return;
    dx = x - x0;
    if(!trackEdit) dx = Math.max(0, dx);  // gap rows: right-swipe only
    line.style.transform = 'translateX('+dx+'px)';
    if(dx >= 0){
      track.style.opacity = Math.min(1, dx/(W()*0.4));
      if(trackEdit) trackEdit.style.opacity = 0;
    } else {
      track.style.opacity = 0;
      trackEdit.style.opacity = Math.min(1, -dx/(W()*0.4));
    }
  };
  const end = ()=>{
    if(!dragging) return; dragging=false;
    line.classList.add('snap');
    line.style.transform='translateX(0)';
    track.style.opacity=0; if(trackEdit) trackEdit.style.opacity=0;
    if(dx > W()*0.42) act(row, line, r);
    else if(trackEdit && dx < -W()*0.42) openEdit(r);
  };
  line.addEventListener('touchstart', e=>start(e.touches[0].clientX), {passive:true});
  line.addEventListener('touchmove',  e=>move(e.touches[0].clientX),  {passive:true});
  line.addEventListener('touchend', end);
  line.addEventListener('mousedown', e=>{start(e.clientX);
    const mm=ev=>move(ev.clientX), mu=()=>{end();
      document.removeEventListener('mousemove',mm);document.removeEventListener('mouseup',mu);};
    document.addEventListener('mousemove',mm); document.addEventListener('mouseup',mu);});
}

let gapCtx = null;
function act(row, line, r){
  if(r.type === 'gap'){
    gapCtx = r;
    document.getElementById('dlgTitle').textContent = 'fill gap';
    document.getElementById('d-desc').value = '';
    document.getElementById('d-tags').value = '';
    document.getElementById('d-start').value = r.start;
    document.getElementById('d-end').value = r.end;
    document.getElementById('d-ongoing-row').style.display = 'none';
    document.getElementById('d-ongoing').checked = false;
    document.getElementById('d-end').disabled = false;
    dlg.classList.add('show');
    setTimeout(()=>document.getElementById('d-desc').focus(), 60);
    return;
  }
  if(r.type === 'event'){ commitConvert(line, r); return; }
  if(r.running){ commitDone(line, r); return; }
  if(r.logged){ adjustPoints(r); return; }
  commitLog(line, r);
}

// Swipe a logged row again = "these points were wrong" (desktop janus ^G,
// JM 2026-10-28): the server appends the difference in the entry's block.
async function adjustPoints(r){
  const cur = (r.logged_points != null) ? r.logged_points : (r.points != null ? r.points : '');
  const a = prompt('points for "'+r.desc+'" ('+r.minutes+'m) — now '+cur+'. Right total (or .5/m)?', String(cur));
  if(a === null || a.trim() === '' || a.trim() === String(cur)) return;
  try {
    const resp = await fetch('/api/adjust-points', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({id:r.id, desc:r.desc, project:r.project, points:a})});
    const d = await resp.json();
    if(!d.ok){ toast(d.error||'adjust failed', true); return; }
    toast(d.unchanged ? 'points unchanged' : ('points → '+d.points+' ('+(d.delta>0?'+':'')+d.delta+') ✓'));
    load();
  } catch(e){ toast('offline', true); }
}

async function commitConvert(line, r){
  line.classList.add('converting');  // lock immediately — did-fast's point
                                      // write isn't idempotent like commitLog's ledger pre-check
  try {
    const resp = await fetch('/api/convert-event', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({title:r.raw_title || r.title, start_iso:r.start_iso, end_iso:r.end_iso,
        code:r.project, is_past:r.is_past})});  // raw_title: r.title may be the Haiku short (2026-11-12)
    const d = await resp.json();
    if(!d.ok){
      line.classList.remove('converting');
      toast(d.needs_agent ? 'no route — use /did on desktop' : (d.error||'convert failed'), true);
      return;
    }
    toast(d.mode === 'logged' ? ('+'+r.minutes+'m → '+(d.step||'neon')+' ✓') : 'tracking started ✓');
    load();  // the event's slot is now covered by a real Toggl entry
  } catch(e){ line.classList.remove('converting'); toast('offline', true); }
}

// needs_points (lib/janus_done.py, same as desktop janus): ask for a total
// or a per-minute rate, then re-send. null = cancelled.
function askPoints(r, d){
  return prompt('points for "'+r.desc+'" ('+d.minutes+'m)? total (40) or rate (.5/m)', '');
}

// needs_kid (JM 2026-11-07): untagged math / english / 中文 — which kid?
function askKid(r, d){
  return prompt('"'+r.desc+'" ('+d.minutes+'m): '+(d.prompt||'which kid? 20 / 22 / 26'), '');
}

async function commitDone(line, r, points, kid){
  line.classList.add('converting');
  try {
    const body = {id:r.id, desc:r.desc, project:r.project, kid_ask:true};
    if(points !== undefined) body.points = points;
    if(kid !== undefined) body.kid = kid;
    const resp = await fetch('/api/done-current', {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
    const d = await resp.json();
    if(d.needs_kid){
      line.classList.remove('converting');
      const k = askKid(r, d);
      if(k === null){ toast('not logged', true); return; }
      return commitDone(line, r, points, k);
    }
    if(d.needs_points){
      line.classList.remove('converting');
      const a = askPoints(r, d);
      if(a === null){ toast('not logged', true); return; }
      return commitDone(line, r, a, kid);
    }
    if(d.credited){ toast('stopped · already crossed off ✓'); load(); return; }
    if(!d.ok){
      line.classList.remove('converting');
      toast(d.needs_agent ? 'no route — use /did on desktop' : (d.error||'done failed'), true);
      return;
    }
    toast('stopped + logged → '+(d.step||'neon')+' ✓');
    load();  // the running row is now a completed, logged entry
  } catch(e){ line.classList.remove('converting'); toast('offline', true); }
}

async function commitLog(line, r, points, kid){
  line.classList.add('logged');
  try {
    const body = {id:r.id, desc:r.desc, minutes:r.minutes, project:r.project, tags:r.tags||[],
                  kid_ask:true};
    if(points !== undefined) body.points = points;
    if(kid !== undefined) body.kid = kid;
    const resp = await fetch('/api/log', {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
    const d = await resp.json();
    if(d.needs_kid){
      line.classList.remove('logged');
      const k = askKid(r, d);
      if(k === null){ toast('not logged', true); return; }
      return commitLog(line, r, points, k);
    }
    if(d.needs_points){
      line.classList.remove('logged');
      const a = askPoints(r, d);
      if(a === null){ toast('not logged', true); return; }
      return commitLog(line, r, a, kid);
    }
    if(d.credited){ toast('already crossed off — no extra 分'); return; }
    if(d.already){ toast('already logged'); return; }
    if(!d.ok){
      line.classList.remove('logged');
      toast(d.needs_agent ? 'no route — use /did on desktop' : 'log failed', true);
      return;
    }
    let msg = (r.rate_points != null ? '+'+r.rate_points+'分' : '+'+r.minutes+'m')+' → '+(d.step||'neon');
    if(d.tag_steps && d.tag_steps.length) msg += ' + '+d.tag_steps.join(', ');
    toast(msg+' ✓');
  } catch(e){ line.classList.remove('logged'); toast('offline', true); }
}

function toggleOngoing(){
  const on = document.getElementById('d-ongoing').checked;
  const endEl = document.getElementById('d-end');
  const startEl = document.getElementById('d-start');
  endEl.disabled = on;
  if(on){
    endEl.value = '';
  } else {
    // Switching to a fixed completed block — replace the "now" sentinel
    // with real HH:MM values (start 15m ago) so there's something sane to
    // edit rather than a literal "now" the time parser would reject.
    const pad = n => String(n).padStart(2,'0');
    const hhmm = d => pad(d.getHours())+':'+pad(d.getMinutes());
    const now = new Date();
    if(!startEl.value.trim() || startEl.value.trim().toLowerCase() === 'now') startEl.value = hhmm(new Date(now - 15*60000));
    if(!endEl.value.trim()) endEl.value = hhmm(now);
  }
}

function openAddDlg(){
  gapCtx = null;  // not filling a specific gap — /api/fill just needs desc/start/end
  document.getElementById('dlgTitle').textContent = 'add entry';
  document.getElementById('d-desc').value = '';
  document.getElementById('d-tags').value = '';
  // Default: start now, ongoing (no end) — the common case is "starting
  // something right now", not backfilling a finished block. Un-checking
  // "ongoing" still allows logging a specific past completed span.
  // type=time can't hold a "now" sentinel: prefill the current minute.
  { const pad = n => String(n).padStart(2,'0'), n = new Date();
    document.getElementById('d-start').value = pad(n.getHours())+':'+pad(n.getMinutes()); }
  document.getElementById('d-ongoing-row').style.display = '';
  document.getElementById('d-ongoing').checked = true;
  toggleOngoing();
  dlg.classList.add('show');
  setTimeout(()=>document.getElementById('d-desc').focus(), 60);
}

function closeDlg(){ dlg.classList.remove('show'); gapCtx=null; }

// 中文 with no kid tag (JM 2026-12-29): the entry is already created; the
// server's kid_warn opens this sheet. A kid tags the entry (/api/kid-tag);
// "not now" or a tap outside leaves it and the warning goes to new-notes.
const kidDlg = document.getElementById('kidDlg');
let kidWarn = null;
function askZhongwenKid(w){ kidWarn = w; kidDlg.classList.add('show'); }
async function answerKid(kid){
  const w = kidWarn; kidWarn = null;
  kidDlg.classList.remove('show');
  if(!w) return;
  try {
    const r = await fetch('/api/kid-tag', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(kid ? {id:w.id, kid} : {id:w.id, dismiss:true})});
    const d = await r.json();
    if(!d.ok){ toast(d.error||'tag failed', true); return; }
    toast(d.msg||'ok');
    if(kid) load();
  } catch(e){ toast('offline · 中文 left untagged', true); }
}
async function saveDlg(){
  const desc = document.getElementById('d-desc').value.trim();
  const start = document.getElementById('d-start').value.trim();
  const ongoing = document.getElementById('d-ongoing').checked;
  const end = ongoing ? '' : document.getElementById('d-end').value.trim();
  const tags = document.getElementById('d-tags').value.trim();
  if(!desc){ toast('need a description', true); return; }
  closeDlg();
  try {
    const r = await fetch('/api/fill', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({desc, start, end, tags, kid_ask:true})});
    const d = await r.json();
    if(!d.ok){ toast(d.error||'create failed', true); return; }
    // No toast under the kid sheet: it sat on the Theo / Ren buttons for 1.8s.
    if(d.kid_warn) askZhongwenKid(d.kid_warn);
    else toast(d.running ? 'started ✓'+(d.project?' → '+d.project:'') : 'tracked ✓'+(d.project?' → '+d.project:''));
    load();
  } catch(e){ toast('offline', true); }
}

async function quickPlaceholder(){
  // One press, no dialog: start a live "?" timer right now so a transition
  // gets recorded even when there's no time to describe it. Edit later via
  // the row's left-swipe edit gesture.
  try {
    const r = await fetch('/api/fill', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({desc:'?', start:'now', end:''})});
    const d = await r.json();
    if(!d.ok){ toast(d.error||'create failed', true); return; }
    toast('placeholder started ✓ — edit later');
    load();
  } catch(e){ toast('offline', true); }
}

// Time fields (2026-10-05): native iOS time wheel (type=time) instead of a
// number pad, and a tap CLEARS the field so you pick fresh instead of first
// deleting the old HH:MM. Dismissing the wheel without picking restores the
// old value, so a stray tap never blanks a time (blank is "unchanged"/"now"
// to the server anyway).
function timePicker(el){
  el.addEventListener('focus', ()=>{ el.dataset.prev = el.value; el.value = ''; });
  el.addEventListener('blur', ()=>{ if(!el.value && el.dataset.prev) el.value = el.dataset.prev; });
}
['d-start','d-end','e-start','e-end'].forEach(id => timePicker(document.getElementById(id)));

// Command bar (2026-10-05): the CLI's "type to run" line. Routed server-side
// (/api/run → run_command) like desktop janus's Enter: /d, bonus +N and
// [N] ranges → did-fast, everything else → tg-fast; syntax is the CLI's.
async function runCmd(ev){
  ev.preventDefault();
  const el = document.getElementById('cmd');
  const text = el.value.trim();
  if(!text) return;
  el.value = ''; el.blur();
  try {
    const r = await fetch('/api/run', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({text, kid_ask:true})});
    const d = await r.json();
    if(d.kid_warn) askZhongwenKid(d.kid_warn);   // even when another part of the line failed
    if(!d.ok){ toast(d.error||'failed', true); el.value = text; return; }
    if(!d.kid_warn) toast((d.msg||'done')+' ✓');
    load();
  } catch(e){ toast('offline', true); el.value = text; }
}

let projectCodes = [], projColors = {}, tagChips = {};
let tagPicks = ['-1','-2','-3','xk20','xk22','xk26'];
async function loadProjects(){
  try {
    const r = await fetch('/api/projects');
    const d = await r.json();
    if(d.ok){
      projectCodes = d.codes; projColors = d.colors || {};
      tagChips = d.tag_chips || {}; tagPicks = d.tag_picks || tagPicks;
    }
    document.getElementById('projlist').innerHTML =
      projectCodes.map(c=>'<option value="'+c+'">').join('');
  } catch(e){ /* suggestions just stay empty — free text still works */ }
}

const editDlg = document.getElementById('editDlg');
let editCtx = null;

function openEdit(r){
  editCtx = r;
  document.getElementById('e-desc').value = r.desc;
  document.getElementById('e-start').value = r.start;
  const endEl = document.getElementById('e-end');
  // A running entry has no end yet: the field starts blank, and a time
  // typed into it stops the timer there (2026-12-29, same as the iOS sheet).
  endEl.value = r.running ? '' : r.end;
  endEl.disabled = false;
  document.getElementById('e-project').value = r.project || '';
  editTags = (r.tags||[]).slice();
  document.getElementById('e-tags').value = '';
  renderEditTags(); renderEditCodes();
  editDlg.classList.add('show');
}

// ── Edit dialog colour (2026-12-30, JM: "have the add tag be the same textbox
// as no-tags ... they should be the color of the project they are associated
// with (right now everything on the edit page is black and white)"). Same
// behaviour as the iOS sheet (EditSheet.tagsSection / codeChips).
let editTags = [];
// mobile.py _parse_tags, client side: split on commas / whitespace, drop "#".
function cleanTags(raw){
  const out = [];
  (raw||'').split(/[\s,，]+/).forEach(p=>{
    const t = p.replace(/^#+/, '').trim();
    if(t && !out.includes(t)) out.push(t);
  });
  return out;
}
// The chip for a tag: the server's own (off any row that carries it), else
// the palette /api/projects sent, else a grey "#tag".
function chipFor(t){
  for(const r of dayRows){
    const i = (r.tags||[]).indexOf(t);
    if(i >= 0 && r.tag_chips && r.tag_chips.length === r.tags.length) return r.tag_chips[i];
  }
  return tagChips[t] || {text:'#'+t, bg:'', ink:''};
}
// Black or white, whichever reads on this fill (project chips: navy to yellow).
function inkOn(hex){
  const v = parseInt((hex||'').slice(1), 16);
  if(isNaN(v)) return '#fff';
  return (0.299*(v>>16&255) + 0.587*(v>>8&255) + 0.114*(v&255)) > 150 ? '#000' : '#fff';
}
function tagChipEl(t, label, onTap){
  const c = chipFor(t), s = document.createElement('span');
  s.className = 'tchip'; s.dataset.tag = t;
  s.textContent = label(c.text);
  if(c.bg){ s.style.background = c.bg; s.style.color = c.ink || '#fff'; }
  s.onclick = onTap;
  return s;
}
function addEditTags(raw){
  cleanTags(raw).forEach(t=>{ if(!editTags.includes(t)) editTags.push(t); });
  document.getElementById('e-tags').value = '';
  renderEditTags();
}
function renderEditTags(){
  const chips = document.getElementById('e-chips'), picks = document.getElementById('e-picks');
  chips.innerHTML = ''; picks.innerHTML = '';
  editTags.forEach(t => chips.appendChild(tagChipEl(t, x => x+' ✕', ()=>{
    editTags = editTags.filter(x => x !== t); renderEditTags();
  })));
  document.getElementById('e-tags').placeholder = editTags.length ? 'add tag' : 'no tags · add tag (# optional)';
  const offer = tagPicks.slice();
  dayRows.forEach(r => (r.type === 'entry' ? r.tags||[] : []).forEach(t => { if(!offer.includes(t)) offer.push(t); }));
  offer.filter(t => !editTags.includes(t)).forEach(t =>
    picks.appendChild(tagChipEl(t, x => '+ '+x, ()=> addEditTags(t))));
}
function renderEditCodes(){
  const box = document.getElementById('e-codes'), inp = document.getElementById('e-project');
  const cur = inp.value.trim();
  inp.style.color = projColors[cur] || '';
  box.innerHTML = '';
  projectCodes.forEach(c=>{
    const s = document.createElement('span'), hex = projColors[c] || '#bdbdbd';
    s.className = 'tchip' + (c === cur ? ' sel' : ''); s.dataset.code = c;
    s.textContent = c; s.style.background = hex; s.style.color = inkOn(hex);
    s.onclick = ()=>{ inp.value = c; renderEditCodes(); };
    box.appendChild(s);
  });
}
document.getElementById('e-project').addEventListener('input', renderEditCodes);
document.getElementById('e-tags').addEventListener('input', e=>{
  if(/[\s,，]$/.test(e.target.value)) addEditTags(e.target.value);
});
document.getElementById('e-tags').addEventListener('keydown', e=>{
  if(e.key === 'Enter'){ e.preventDefault(); addEditTags(e.target.value); }
  else if(e.key === 'Backspace' && !e.target.value && editTags.length){ editTags.pop(); renderEditTags(); }
});

function closeEditDlg(){ editDlg.classList.remove('show'); editCtx = null; }

async function saveEdit(){
  if(!editCtx) return;
  const desc = document.getElementById('e-desc').value.trim();
  const start = document.getElementById('e-start').value.trim();
  const endEl = document.getElementById('e-end');
  const end = endEl.value.trim();
  const project = document.getElementById('e-project').value.trim();
  // The chips, plus whatever is still sitting in the field.
  const tags = editTags.concat(cleanTags(document.getElementById('e-tags').value)
    .filter(t => !editTags.includes(t))).join(' ');
  if(!desc){ toast('need a description', true); return; }
  const id = editCtx.id;
  closeEditDlg();
  try {
    const r = await fetch('/api/edit', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({id, desc, start, end, project, tags})});
    const d = await r.json();
    if(!d.ok){ toast(d.error||'edit failed', true); return; }
    toast('saved ✓');
    load();
  } catch(e){ toast('offline', true); }
}

async function doSplit(mode){
  if(!editCtx) return;
  const id = editCtx.id;
  closeEditDlg();
  try {
    const r = await fetch('/api/split', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({id, mode})});
    const d = await r.json();
    if(!d.ok){ toast(d.error||'split failed', true); return; }
    toast('split ✓ ('+d.chunk_minutes+'m)');
    load();
  } catch(e){ toast('offline', true); }
}

document.getElementById('reload').onclick = load;
document.getElementById('dprev').onclick = ()=>{ dayOffset--; load(); };
document.getElementById('dnext').onclick = ()=>{ if(dayOffset < 0){ dayOffset++; load(); } };
loadProjects();
load();
</script>
</body>
</html>"""

if __name__ == "__main__":
    # threaded=True: Werkzeug's dev server is single-threaded by default, so a
    # 10–45 s /api/log (did-fast over ssh + Excel) would block /api/timeline
    # for every other client — the native app's refresh-on-appear would hang
    # behind a swipe. did-fast's own writes stay serialized server-side.
    app.run(host="0.0.0.0", port=PORT, debug=False, threaded=True)
