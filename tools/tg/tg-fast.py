#!/usr/bin/env python3
"""tg-fast.py — Fast /tg dispatcher. Resolves shortcodes and calls toggl_cli.

Usage:
    python3 tg-fast.py "stats"           # start timer
    python3 tg-fast.py "stop"            # stop timer
    python3 tg-fast.py "today"           # show today
    python3 tg-fast.py "current"         # show current
    python3 tg-fast.py "del 12345"       # delete entry
    python3 tg-fast.py "work 9-10"       # create completed entry
    python3 tg-fast.py "1823 o314"       # backdated start
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
import daytime  # noqa: E402  shared "now"/"today" resolution — see lib/daytime.py


def _tz() -> ZoneInfo:
    """Live-resolved active timezone — see lib/daytime.py. Not cached: an
    in-progress /travel change or an OS TZ change must be picked up on the
    next call, not frozen at import."""
    return daytime.active_zone()
# Set by main() from a `--date YYYY-MM-DD` arg (janus viewing a past day);
# only ever a NON-today date. Range creates honor it; live-timer forms error.
_DATE_OVERRIDE: date | None = None
_AM_CONFIRMED = False   # input carried "!!": skip the past-day AM overwrite check
_TASK_ID: str | None = None   # --task <todoist id>: the task a live start is FOR (→ toggl_cli start --task)
# Entry ids created earlier in THIS invocation. A multi-item command with
# overlapping ranges ("1427-1447 冥想 #xk26, 1427-1652 hcm #-1", 2026-07-31)
# had item 2's MECE trim silently DELETE the entry item 1 just created —
# deliberate overlaps between the user's own batch items must survive.
_CREATED_IDS: set = set()
CLI = str(Path.home() / "i446-monorepo/mcp/toggl_server/toggl_cli.py")


def _toggl_api():
    """Load toggl_cli.py's own toggl_api handle (importlib — same trick
    did-fast.py uses) instead of duplicating its API-key loading and
    sys.path setup here. Lazy: only paid by callers that actually touch
    Toggl directly (the trim-overlap check), not the ordinary _run_cli
    subprocess path every other command already uses."""
    spec = importlib.util.spec_from_file_location("toggl_cli_lib", CLI)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod.toggl_api
CACHE = str(Path.home() / ".claude/skills/tg/cache.json")
DO_SESSION = Path.home() / ".claude/skills/do/active.json"
DID_FAST = str(Path.home() / "i446-monorepo/tools/did/did-fast.py")
import sys as _sys; _sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib")); import state_paths as _sp
TASK_QUEUE = str(_sp.TASK_QUEUE)
import time_shorthand  # noqa: E402  (lib/: the "835-" running-entry grammar)
import janus_done  # noqa: E402  (lib/: the 中文 kid-tag warning, shared with mobile.py)
JANUS_PID = Path.home() / ".cache" / "janus.pid"

# ── Shortcode table ──────────────────────────────────────────────────────────

SHORTCODES = {
    # High frequency
    "الفاتحة": ("hcm", []), "睡觉": ("睡觉", []), "fall asleep": ("hcmc", ["-1"]),
    "0t": ("n156", []), "新闻": ("hcmc", ["-3"]), "work": ("i9", []),
    "family time": ("xk87", []), "read": ("xk87", ["-3"]), "0l": ("g245", []),
    "math": ("xk87", []), "english": ("xk87", []), "中文": ("xk87", []),
    "冥想": ("hcm", []), "day hci": ("hci", []), "大洗": ("hci", []), "小洗": ("hci", []),
    "wake up": ("infra", []), "bball": ("hcbp", []), "其他人": ("hcm", []),
    "-1l": ("g245", []), "o314": ("hcm", []), "hiit": ("hcbp", ["-2"]),
    "vibing": ("i9", []), "hcmr": ("hcm", []), "kn47 daily": ("m5x2", []),
    "0g": ("g245", []), "epcn": ("epcn", []), "h lunch": ("hcb", []),
    "meetings": ("i9", []), "tasks": ("i9", []), "ren to sleep": ("xk87", []),
    "1s": ("g245", []), "get up": ("infra", []), "词汇": ("hcmc", ["-3"]),
    "doze": ("hcmc", ["-1"]), "youtube": ("hcmc2", ["2"]), "stats": ("i9", []),
    "out the door": ("infra", []),
    # f694 (org strategy) is i9 work; untagged before 2026-10-05.
    "1 f694": ("i9", []), "f694": ("i9", []),
    "1 f694 i9": ("i9", []), "1 f694 m5x2": ("m5x2", []),
    # Medium frequency
    "h breakfast": ("hcb", []), "breakfast": ("hcb", []), "早餐": ("hcb", []), "dinner": ("xk87", []),
    "lunch": ("hcb", []), "h dinner": ("hcb", []), "dad call": ("家", []),
    "lx walk": ("xk88", []), "r203 weekly": ("m5x2", []), "r202 weekly": ("m5x2", []),
    "kids to sleep": ("xk87", []), "lego": ("xk87", []), "notes": ("i9", []),
    "业写": ("i9", []),
    "-1t": ("n156", []), "starcraft": ("hcmc2", ["2"]),
    "im|jm 1|1": ("m5x2", []), "الشمس": ("hcm", []), "news": ("hcmc", ["-3"]),
    "teams": ("i9", []), "m5x2 people": ("m5x2", []),
    "m5x2 strat (1|1|1)": ("m5x2", []), "return home": ("xk87", []),
    "bio": ("infra", []), "lx chat": ("xk88", []), "lx call": ("xk88", []),
    "mom call": ("s897", []), "1 hcme": ("hcm", []), "day": ("hci", []),
    "snack": ("hcb", []), "m5x2 accounting & analytics": ("m5x2", []),
    "slt": ("i9", []), "exp meeting": ("i9", []),
    "w225 + l912 weekly": ("m5x2", []), "coffee": ("epcn", []),
    "stuart call": ("s897", []), "family breakfast": ("xk87", []),
    "family dinner": ("xk87", []), "weekly update": ("i9", []),
    "f693": ("i9", []), "shower": ("hci", []), "slt prep": ("i9", []),
    "-1g": ("g245", []), "النور": ("hcm", []), "pack": ("i444", []),
    "1 xk87": ("xk87", []), "1 -1n": ("g245", []), "ana 1|1": ("i9", []),
    "1 -2g": ("g245", []), "to uber": ("i444", []), "lx checkin": ("xk88", []),
    "metrics meeting": ("i9", []), "carolina 1|1": ("i9", []),
    "fix computer": ("i9", []), "through airport": ("i444", []),
    "ibx": ("m5x2", []), "plan weekend": ("xk87", []),
    "hospital time": ("xk87", []), "generic placeholder": ("infra", []),
    "unsure": ("infra", []),
    "stats m5x2": ("m5x2", []),
    # Kid-time (Theo/Ren/Rori) → family project
    # The kid code itself, not xk87: toggl_cli files it under xk87 + the
    # kid tag, and an explicit #tag can't drop it (2026-11-07).
    "xk20": ("xk20", []), "xk22": ("xk22", []), "xk26": ("xk26", []),
}

# Kid nicknames (熙熙 → xk26) resolve like the kid code (2026-11-07).
sys.path.insert(0, str(Path.home() / "i446-monorepo"))
from mcp.toggl_server.config import KID_ALIASES  # noqa: E402
SHORTCODES.update({n: (k, []) for n, k in KID_ALIASES.items()})

# Domain-only shortcodes
DOMAINS = {
    "hcm", "hcmc", "hcb", "hcbp", "hci", "i9", "m5x2", "xk87", "xk88",
    "s897", "epcn", "g245", "n156", "i444", "infra", "家", "睡觉",
}

# Pattern: "1 <domain>" maps to that domain
_ONE_PREFIX = re.compile(r'^1\s+(\S+)$', re.IGNORECASE)

# Valid Toggl project codes (loaded once from config)
_TOGGL_PROJECTS = None

def _get_toggl_projects():
    global _TOGGL_PROJECTS
    if _TOGGL_PROJECTS is not None:
        return _TOGGL_PROJECTS
    try:
        cfg = Path(__file__).resolve().parent.parent.parent / "mcp/toggl_server/config.py"
        ns = {}
        exec(cfg.read_text(), ns)
        _TOGGL_PROJECTS = set(ns.get("PROJECT_MAP", {}).keys())
    except Exception:
        _TOGGL_PROJECTS = set()
    return _TOGGL_PROJECTS


_ANNOTATION_RE = re.compile(r' *\(\d*\)| *\[\d*\]| *\{\d*\}')


def _norm_time(t: str) -> str:
    """Normalize a loose time token to HH:MM. Accepts HH:MM (passthrough),
    HHMM (4-digit, e.g. '2200' -> '22:00'), or a bare 1-2 digit hour
    ('9' -> '09:00')."""
    if ":" in t:
        return t
    if len(t) == 4:
        return t[:2] + ":" + t[2:]
    if len(t) == 3:
        return "0" + t[0] + ":" + t[1:]
    return t.zfill(2) + ":00"


def _strip_annotations(s: str) -> str:
    return re.sub(r'  +', ' ', _ANNOTATION_RE.sub('', s)).strip()


def _search_task_cache(content: str, valid: set) -> str:
    """Search task-queue.json for content, return first label that's a valid Toggl project."""
    try:
        data = json.loads(Path(TASK_QUEUE).read_text())
    except Exception:
        return ""
    section_tags = {"0neon", "1neon", "夜neon", "关键路径", "#0g", "#-1g"}
    clean = _strip_annotations(content).lower()
    for section in data.values():
        if not isinstance(section, list):
            continue
        for task in section:
            if not isinstance(task, dict):
                continue
            task_clean = _strip_annotations(task.get("content", "")).lower()
            if task_clean == clean:
                for label in task.get("labels", []):
                    if label in valid and label not in section_tags:
                        return label
                return ""
    return ""


def _project_from_task_cache(content: str) -> str:
    """Look up task content in task-queue.json, return first label that's a valid Toggl project.
    On cache miss, refreshes the cache once and retries."""
    valid = _get_toggl_projects()
    if not valid:
        return ""
    result = _search_task_cache(content, valid)
    if result:
        return result
    # Cache miss: refresh and retry once
    try:
        subprocess.run(
            ["python3", DID_FAST, "--refresh-cache"],
            capture_output=True, timeout=30,
            stdin=subprocess.DEVNULL,
        )
    except Exception:
        return ""
    return _search_task_cache(content, valid)


def _run_cli(*args):
    r = subprocess.run(
        ["python3", CLI, *args],
        capture_output=True, text=True, timeout=30,
        stdin=subprocess.DEVNULL,
    )
    out = (r.stdout.strip() + "\n" + r.stderr.strip()).strip()
    return out


def _update_cache(running=None):
    try:
        cache = {}
        if Path(CACHE).exists():
            cache = json.loads(Path(CACHE).read_text())
        cache["running"] = running
        Path(CACHE).parent.mkdir(parents=True, exist_ok=True)
        Path(CACHE).write_text(json.dumps(cache))
    except Exception:
        pass


def resolve_do_session():
    """If a /do session is active, resolve it: stop timer, compute duration, run /did."""
    if not DO_SESSION.exists():
        return
    try:
        session = json.loads(DO_SESSION.read_text())
        task = session.get("task", "")
        started = session.get("started_at", "")
        if not task or not started:
            DO_SESSION.unlink(missing_ok=True)
            return

        duration_min = None

        # Check if the /do timer is still running
        cur = _run_cli("current")
        if "Running:" in cur and task.lower() in cur.lower():
            stop_out = _run_cli("stop")
            _update_cache(None)
            # Parse "Stopped: desc (42min)" or similar
            m = re.search(r'\((\d+)\s*min', stop_out)
            if m:
                duration_min = int(m.group(1))

        if duration_min is None:
            # Timer already stopped elsewhere; fall back to started_at → now
            started_dt = datetime.fromisoformat(started)
            duration_min = max(1, int((datetime.now() - started_dt).total_seconds() / 60))

        # Run did-fast.py with task + duration as points
        result = subprocess.run(
            ["python3", DID_FAST, f"{task} {duration_min}"],
            capture_output=True, text=True, timeout=30,
            stdin=subprocess.DEVNULL,
        )
        print(f"Resolved /do: {task} → {duration_min}min", file=sys.stderr)
        DO_SESSION.unlink(missing_ok=True)
    except Exception as e:
        print(f"WARN: /do session resolve failed: {e}", file=sys.stderr)


def _strip_tag_tokens(s: str) -> str:
    """Drop #tag and @project tokens from a description fallback. resolve()
    empties the desc for domain-only items ("hcm"), and the raw-text
    fallback at the range call sites was reinstating the tokens verbatim —
    the 2026-07-31 "hcm #-1" entry was literally named "hcm #-1", and
    "0725-0734 @i9" (2026-08-01) created an entry NAMED "@i9"."""
    return re.sub(r'\s*(?:#-?\w+|@\w+)', '', s).strip()


_INFERRED = ""  # project the last infer=True resolve() guessed (for the output line)
_KID_WARN = False  # the last infer=True resolve() saw a 中文 with no kid (lib/janus_done)


class EntryRefused(Exception):
    """resolve(infer=True) will not create this entry; the message is the
    "err: ..." line. Raised before any Toggl call."""


def _infer_project(desc: str) -> str:
    """History map, then Haiku (tools/tg/project_infer.py). "" on any miss."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import project_infer  # noqa: PLC0415
        proj, _src = project_infer.infer(desc, _get_toggl_projects())
        return proj
    except Exception:  # noqa: BLE001 -- inference never blocks an entry
        return ""


def resolve(raw: str, infer: bool = False):
    """Return (description, project, tags). infer=True (new entries only, via
    _process_entry) asks project_infer when nothing else gave a project."""
    global _INFERRED, _KID_WARN
    desc = raw.strip()
    project = ""
    tags = []
    override = False

    # Extract #tag tokens (anywhere in the string) → Toggl tags
    tag_matches = re.findall(r'#(-?\w+)', desc)
    explicit_tags = bool(tag_matches)
    if tag_matches:
        tags = tag_matches
        desc = re.sub(r'\s*#-?\w+', '', desc).strip()

    # Extract @project override (anywhere in the string)
    m = re.search(r'@(\w+)', desc)
    if m:
        project = m.group(1)
        desc = re.sub(r'\s*' + re.escape(m.group(0)), '', desc, count=1).strip()
        override = True

    if not override:
        key = desc.lower()
        # Exact shortcode match
        if key in SHORTCODES:
            sc_project, sc_tags = SHORTCODES[key]
            project = sc_project
            if not explicit_tags:
                tags = sc_tags
        # Domain-only
        elif key in DOMAINS:
            project = key
            desc = ""
        # "1 <domain>" pattern
        else:
            pm = _ONE_PREFIX.match(desc)
            if pm and pm.group(1).lower() in DOMAINS:
                project = pm.group(1).lower()

    # Fallback: check task-queue.json labels for a valid Toggl project
    if not project and not override:
        project = _project_from_task_cache(raw)

    # Still nothing: infer from Toggl history, then Haiku (task 6hqxfpPgRG33qM9c).
    inferred = False
    if infer and not project and not override and desc:
        project = _infer_project(desc)
        inferred = bool(project)

    # hcmc entries whose description STARTS with "review" are review/critique
    # work, not consumption -- route them to hcmr instead (2026-07-31 user
    # request). Only when hcmc was inferred, never when the user explicitly
    # forced it with @hcmc -- an explicit override always wins as-is.
    desc_words = desc.split()
    if not override and project == "hcmc" and desc_words and desc_words[0].lower() == "review":
        project = "hcmr"

    if inferred:
        _INFERRED = project
    # New entries only: 中文 with no kid is created all the same, and
    # _process_entry warns about it (a refusal for one day, 2026-12-29).
    if infer and janus_done.zhongwen_missing_kid(desc, project, tags):
        _KID_WARN = True
    return desc, project, tags


def cmd_start(desc, project, tags):
    # toggl_cli's start reads positionally: desc, [project], [tags...]. project
    # must occupy slot 1 whenever ANYTHING follows it (a real project code, or
    # tags with no project) — otherwise a tag like "-2" slides into the project
    # slot and toggl_cli's _resolve_project falls back to int("-2") = -2, a
    # bogus project id that 400s against the API (regression 2026-08-10: "/tg
    # prep bball #-2" — passthrough desc, no shortcode project, explicit tag).
    # Domain-only shortcodes (desc="") need the SAME slot-1 placement for
    # project, not project substituting for desc — the old `else` branch put
    # the domain code in the description slot instead of the project slot.
    args = ["start", desc, project] if (project or tags) else ["start", desc]
    if tags:
        args.extend(tags)
    if _TASK_ID:
        args.extend(["--task", _TASK_ID])
    out = _run_cli(*args)
    _update_cache({"desc": desc or project, "project": project})
    return out


def cmd_stop():
    out = _run_cli("stop")
    _update_cache(None)
    return out


def cmd_create_range(desc, project, tags, start_t, end_t):
    """Create a completed entry for an explicit "<desc> <start>-<end>" range.

    Trims/splits/deletes any existing entry that overlaps the new range
    first (user request 2026-07-19: editing/creating time entries must stay
    MECE — shorten an overlapping entry to make room, or delete it outright
    on full overlap). This mirrors did-fast.py's identical fix for /did
    time-range items (2026-07-16, the "asha"/"asha prep" double-count) —
    both now delegate to the same toggl_api.trim_range.

    A `--date YYYY-MM-DD` in the input (janus viewing a past day) retargets
    the whole thing — trim window and created entry — to that date."""
    today = _DATE_OVERRIDE or datetime.now(_tz()).date()

    def _parse(t):
        h, m = int(t[:2]), int(t[3:5])
        return datetime(today.year, today.month, today.day, h, m, tzinfo=_tz())

    start_dt, end_dt = _parse(start_t), _parse(end_t)
    if end_dt <= start_dt:
        end_dt += timedelta(days=1)
    if _DATE_OVERRIDE and not _AM_CONFIRMED:
        try:
            warn = _toggl_api().am_overwrite_warning(start_dt, end_dt)
        except Exception:  # noqa: BLE001 — a failed check never blocks the entry
            warn = None
        if warn:
            return f"err: {warn}"
    try:
        # exclude_ids: never trim an entry created by an EARLIER item of the
        # same invocation — overlapping batch items are deliberate.
        trim_lines = _toggl_api().trim_range(start_dt, end_dt,
                                             exclude_ids=_CREATED_IDS)
    except Exception as e:  # noqa: BLE001 — never block entry creation on a trim failure
        trim_lines = [f"trim failed: {e}"]

    args = ["create", desc, start_t, end_t]
    if project:
        args.append(project)
    for tag in tags:
        args.extend(["--tag", tag])
    if _DATE_OVERRIDE:
        args.extend(["--date", _DATE_OVERRIDE.isoformat()])
    out = _run_cli(*args)
    id_m = re.search(r"\[id:(\d+)\]", out or "")
    if id_m:
        _CREATED_IDS.add(int(id_m.group(1)))
    if trim_lines:
        out = "\n".join(trim_lines) + ("\n" + out if out else "")
    return out


# A backdated start shortens whatever it lands on by deleting the entry and
# creating it again with an earlier end. The copy was built from toggl_cli's
# one-line text, which has no tags, so it came back untagged (2026-12-14:
# "1705 bball" over a running hiit #其他人 left hiit 16:40-17:04 with no tag).
# The tags are now read from the entry itself BEFORE it is deleted and handed
# to `create` as --tag. (toggl_api.trim_range, the range path, always did.)

def _running_tags(entry_id):
    """Tag names of the running entry `entry_id`, or None when they cannot be
    read. `current --json` is the shared cache: no extra Toggl request."""
    try:
        cur = json.loads(_run_cli("current", "--json") or "{}")
        if isinstance(cur, dict) and str(cur.get("id")) == str(entry_id):
            return [str(t) for t in cur.get("tags") or []]
    except Exception:  # noqa: BLE001
        pass
    return None


def _entry_tags(entry_id):
    """Tag names of one of today's completed entries, or None when unreadable."""
    try:
        for e in _toggl_api().get_entries() or []:
            if str(e.get("id")) == str(entry_id):
                return [str(t) for t in e.get("tags") or []]
    except Exception:  # noqa: BLE001
        pass
    return None


def _recreate_shorter(entry_id, desc, start_s, trim_end, proj, tags, results):
    """Replace entry `entry_id` with a copy ending at `trim_end`, keeping its
    project and tags. `tags` None = they could not be read: the trim still
    happens (the new entry needs the room) and the output says so."""
    _run_cli("delete", entry_id)
    create_args = ["create", desc, start_s, trim_end]
    if proj:
        create_args.append(proj)
    for tag in tags or []:
        create_args.extend(["--tag", tag])
    _run_cli(*create_args)
    results.append("Trimmed: %s %s-%s @%s" % (desc, start_s, trim_end, proj or ""))
    if tags is None:
        results.append("warn: could not read the tags of %s %s-%s; retag it if it had any"
                       % (desc, start_s, trim_end))


def _trim_overlapping(back_min, results):
    """Find and trim any completed entries that overlap the backdate time."""
    today_out = _run_cli("today")
    # Parse entries: "HH:MM-HH:MM <desc> @<project> (Nm) [id:NNN]"
    for line in today_out.split("\n"):
        m = re.match(r'\s*(\d{2}:\d{2})-(\d{2}:\d{2})\s+(.+?)(?:\s+@(\S+))?\s+\(\d+', line)
        if not m:
            continue
        start_s, end_s, e_desc, e_proj = m.group(1), m.group(2), m.group(3).strip(), m.group(4) or ""
        s_min = int(start_s[:2]) * 60 + int(start_s[3:])
        e_min = int(end_s[:2]) * 60 + int(end_s[3:])
        # Entry overlaps if it starts before backdate and ends after backdate
        if s_min < back_min and e_min > back_min:
            id_match = re.search(r'\[id:(\d+)\]', line)
            if not id_match:
                continue
            entry_id = id_match.group(1)
            trim_end_min = back_min - 1
            trim_end = "%02d:%02d" % (trim_end_min // 60, trim_end_min % 60)
            _recreate_shorter(entry_id, e_desc, start_s, trim_end, e_proj,
                              _entry_tags(entry_id), results)


def cmd_backdated(backtime, desc, project, tags):
    """Stop current, trim overlapping entries, start backdated."""
    results = []
    hhmm = backtime[:2] + ":" + backtime[2:]
    back_h, back_m = int(backtime[:2]), int(backtime[2:])
    back_min = back_h * 60 + back_m

    # Handle running timer first
    cur = _run_cli("current")
    if "Running:" in cur:
        id_match = re.search(r'\[id:(\d+)\]', cur)
        time_match = re.search(r'(\d{2}:\d{2})-running', cur)
        desc_match = re.search(r'\d{2}:\d{2}-running\s+(.+?)(?:\s+@(\S+))?\s+\(', cur)

        old_id = id_match.group(1) if id_match else None
        old_start = time_match.group(1) if time_match else None
        old_desc = desc_match.group(1).strip() if desc_match else None
        old_proj = desc_match.group(2) if desc_match and desc_match.group(2) else None

        old_tags = _running_tags(old_id) if old_id else None   # before the stop: afterwards nothing is "current"
        stop_out = _run_cli("stop")
        results.append(stop_out)

        # Trim the just-stopped entry
        if old_id and old_start:
            old_h, old_m = int(old_start.split(":")[0]), int(old_start.split(":")[1])
            old_min = old_h * 60 + old_m
            if old_min < back_min:
                trim_end = "%02d:%02d" % ((back_min - 1) // 60, (back_min - 1) % 60)
                _recreate_shorter(old_id, old_desc or "unknown", old_start, trim_end, old_proj,
                                  old_tags, results)

    # Also trim any completed entries that overlap the backdate time
    _trim_overlapping(back_min, results)

    # Start backdated
    args = ["start", desc or project]
    if project and desc:
        args.append(project)
    if tags:
        args.extend(tags)
    args.extend(["--at", hhmm])
    if _TASK_ID:
        args.extend(["--task", _TASK_ID])
    start_out = _run_cli(*args)
    results.append(start_out)
    _update_cache({"desc": desc or project, "project": project})
    return "\n".join(results)


def _now():
    return datetime.now(_tz())


def cmd_retime_running(backtime):
    """Bare "835-": the entry running now started at 08:35. Its start moves,
    it keeps running, and anything it now covers is trimmed (MECE, the same
    toggl_api.trim_range every range create uses). Before 2026-12-28 this
    text started a new timer named "835-"."""
    try:
        cur = json.loads(_run_cli("current", "--json") or "{}")
    except Exception:  # noqa: BLE001
        cur = {}
    if not isinstance(cur, dict) or not cur.get("id"):
        return (f"err: nothing is running: '{backtime}-' moves the running entry's start "
                f"(to start something then, type '{backtime}- <desc>')")
    now = _now()
    start_dt = now.replace(hour=int(backtime[:2]), minute=int(backtime[2:]), second=0, microsecond=0)
    if start_dt >= now:
        return f"err: {backtime[:2]}:{backtime[2:]} is not in the past yet"
    api = _toggl_api()
    try:
        old_start = datetime.fromisoformat(str(cur.get("start")).replace("Z", "+00:00"))
    except ValueError:
        old_start = now
    lines = []
    if start_dt < old_start:
        try:
            lines = list(api.trim_range(start_dt, min(old_start, now), exclude_ids={cur["id"]}) or [])
        except Exception as e:  # noqa: BLE001
            return f"err: trim failed, start not moved: {e}"
    try:
        # duration = -start epoch: Toggl's own shape for a live entry.
        api.update_entry(cur["id"], start=start_dt.isoformat(), duration=-int(start_dt.timestamp()))
    except Exception as e:  # noqa: BLE001
        return f"err: retime failed: {e}"
    name = cur.get("description") or "running entry"
    lines.append(f"Retimed: {name} now runs from {backtime[:2]}:{backtime[2:]}")
    return "\n".join(lines)


def main():
    if len(sys.argv) < 2:
        print("Usage: tg-fast.py <args>")
        sys.exit(1)

    raw = " ".join(sys.argv[1:]).strip()

    # --task <todoist id> (/do task mode, 2026-11-14): stripped here, before any
    # parsing, so it never reaches the description; forwarded by the live-start
    # builders so toggl_cli links the entry to the task.
    global _TASK_ID
    task_m = re.search(r"\s*--task\s+([A-Za-z0-9]{10,})\b", raw)
    if task_m:
        _TASK_ID = task_m.group(1)
        raw = (raw[:task_m.start()] + raw[task_m.end():]).strip()

    # "!!" anywhere: yes, the morning time on a past day is meant
    # (toggl_api.am_overwrite_warning). Stripped before any parsing.
    global _AM_CONFIRMED
    if re.search(r"(?<!\S)!!(?!\S)", raw):
        _AM_CONFIRMED = True
        raw = re.sub(r"\s*(?<!\S)!!(?!\S)", "", raw).strip()

    # --date YYYY-MM-DD (janus viewing a past day): range creates land on
    # that date. Live-timer forms make no sense in the past and error below.
    global _DATE_OVERRIDE
    date_m = re.search(r"\s*--date\s+(\d{4}-\d{2}-\d{2})\b", raw)
    if date_m:
        try:
            d = date.fromisoformat(date_m.group(1))
        except ValueError:
            print(f"err: bad --date {date_m.group(1)}")
            sys.exit(1)
        raw = (raw[:date_m.start()] + raw[date_m.end():]).strip()
        if d != datetime.now(_tz()).date():
            _DATE_OVERRIDE = d

    # 'yesterday' (bare word, case-insensitive, leading OR trailing) is
    # shorthand for --date <yesterday's ISO date>. Stripped and applied here,
    # BEFORE the comma-split below, so it covers every entry in a multi-entry
    # command — not just the one it happens to sit in. Bug (2026-08-14):
    # "yesterday run @hcbp #其他人 2005-2045， 2045-2058 1st hci @hci" had no
    # handling for this word at all, so it stayed stuck in the first entry's
    # description via resolve() and BOTH entries silently landed on today's
    # date instead of yesterday's.
    #
    # Trailing form added 2026-08-17: /did's own convention is a TRAILING
    # "yesterday" (last token of the whole command), and a user moving
    # between the two skills by habit had no reason to expect the position
    # to matter in one but not the other. Checked as a whole trailing word
    # (\byesterday\b\s*$), matching /did's parts[-1] == "yesterday" check —
    # never a substring inside a longer word.
    if not date_m:
        yesterday_m = re.match(r"(?i)^yesterday\b\s*", raw)
        if yesterday_m:
            raw = raw[yesterday_m.end():].strip()
            _DATE_OVERRIDE = datetime.now(_tz()).date() - timedelta(days=1)
        else:
            yesterday_trailing_m = re.search(r"(?i)\byesterday\b\s*$", raw)
            if yesterday_trailing_m:
                raw = raw[:yesterday_trailing_m.start()].strip()
                _DATE_OVERRIDE = datetime.now(_tz()).date() - timedelta(days=1)

    # Simple commands
    if raw.lower().startswith("--resolve "):
        _, project, _ = resolve(raw[10:])
        print(project)
        return
    if raw.lower() == "stop":
        print(cmd_stop())
        return
    if raw.lower() == "today":
        print(_run_cli("today"))
        return
    if raw.lower() == "current":
        print(_run_cli("current"))
        return
    if raw.lower().startswith("del "):
        entry_id = raw[4:].strip()
        print(_run_cli("delete", entry_id))
        return

    # Resolve orphaned /do session before starting any new timer
    resolve_do_session()

    # Multiple entries separated by , ; or their fullwidth CJK forms ，；  →
    # create each independently. Time ranges (9-10, 9:30-10:15) and backdates
    # never contain these, so the split is safe. A fullwidth comma from CJK
    # input used to leave the whole string as one bogus entry.
    entries = [e.strip() for e in re.split(r"[,;，；]", raw) if e.strip()]
    print("\n".join(_process_entry(e) for e in entries))


def _process_entry(raw: str) -> str:
    """_process_entry_inner plus an "→ code (inferred)" note on the last
    output line when the project was inferred (the CLI and the phone toast
    both show the last line)."""
    global _INFERRED, _KID_WARN
    _INFERRED = ""
    _KID_WARN = False
    janus_done.zhongwen_sweep()
    try:
        out = _process_entry_inner(raw)
    except EntryRefused as e:
        return f"err: {e}"
    if _INFERRED and out and not out.startswith("err"):
        out = f"{out} → {_INFERRED} (inferred)"
    if _KID_WARN:
        out = _kid_warning(raw, out)
    return out


def _kid_warning(raw: str, out: str) -> str:
    """An untagged 中文 was created (its id is in the output; no id, nothing
    was created and nothing is said). A caller that will ask "which kid?"
    ($JM_KID_DIALOG=1: desktop janus, mobile.py) gets the marker and the note
    waits for its answer; anyone else gets the new-notes line now."""
    ids = re.findall(r"\[id:(\d+)\]", out or "")
    if not ids or (out or "").startswith("err"):
        return out
    if os.environ.get("JM_KID_DIALOG") == "1":
        janus_done.zhongwen_pending_add(ids[-1], raw)
        return f"{out} {janus_done.ZHONGWEN_MARK} [kid:{ids[-1]}]"
    janus_done.zhongwen_note(janus_done.zhongwen_stamp(raw))
    return f"{out} ⚠ 中文 has no kid tag: add #xk20 (Theo) or #xk22 (Ren) · noted in new-notes"


def _process_entry_inner(raw: str) -> str:
    """Resolve and create/start a single timer entry; return the CLI output line."""
    # Peel off a trailing @project override BEFORE range detection. Every
    # range regex below anchors the range to the very start or very end of
    # the string, so "desc TIME-TIME @project" (the documented <desc>
    # <start>-<end> @<project> syntax) previously matched NEITHER range
    # pattern — @project sits after the range, breaking the trailing-range
    # anchor — and silently fell through to "start a timer with the whole
    # raw string as description". Since Toggl auto-stops the current running
    # entry on any new start, that corrupted an unrelated timer (2026-07-13).
    # Trailing #tags are peeled with it (2026-12-29): "lego 835-915 #xk22",
    # "lego 0835-0915 @xk87 #xk22" and "lego 20 #xk22" each started a timer
    # NOW with the time left in its name, because the tag sat after the time.
    at_override = re.search(r'(?:\s+[@#]\S+)+\s*$', raw)
    project_suffix = ""
    if at_override:
        project_suffix = " " + at_override.group(0).strip()
        raw = raw[:at_override.start()].rstrip()

    # Check for time range: "desc HH:MM-HH:MM" or "HH:MM-HH:MM desc" or "desc H-H"
    # Try range at end first, then at start
    range_match = re.search(r'(\d{1,4}(?::\d{2})?)\s*-\s*(\d{1,4}(?::\d{2})?)\s*$', raw)
    if not range_match:
        range_match_start = re.match(r'^(\d{1,4}(?::\d{2})?)\s*-\s*(\d{1,4}(?::\d{2})?)\s+(.+)$', raw)
        if range_match_start:
            s, e = range_match_start.group(1), range_match_start.group(2)
            # Validate as HHMM-HHMM / HMM-HMM (no colon) or HH:MM-HH:MM.
            # Three digits too (2026-12-28): "835-915 lego" is 08:35-09:15.
            if ":" not in s and len(s) in (3, 4):
                s = _norm_time(s)
            if ":" not in e and len(e) in (3, 4):
                e = _norm_time(e)
            if ":" in s and ":" in e:
                desc_part = (range_match_start.group(3).strip() + project_suffix).strip()
                desc, project, tags = resolve(desc_part, infer=True)
                return cmd_create_range(desc or _strip_tag_tokens(desc_part),
                                        project, tags, s, e)
    if range_match:
        start_t = _norm_time(range_match.group(1))
        end_t = _norm_time(range_match.group(2))
        desc_part = (raw[:range_match.start()].strip() + project_suffix).strip()
        desc, project, tags = resolve(desc_part, infer=True)
        return cmd_create_range(desc or _strip_tag_tokens(desc_part),
                                project, tags, start_t, end_t)

    # Bare trailing N, 1-99, no unit: "I've been doing this for the last N
    # minutes" (2026-08-18 user request) -- a completed entry from (now - N)
    # to now, via the same cmd_create_range/trim_range path as an explicit
    # range, so it correctly trims/stops whatever's currently running.
    # Exactly 1-2 digits only, so this can never collide with the 4-digit
    # HHMM backdate below ("1823 o314") or the dash-based ranges above.
    duration_match = re.search(r'(?<!\S)(\d{1,2})$', raw)
    if duration_match:
        n = int(duration_match.group(1))
        desc_part = (raw[:duration_match.start()].strip() + project_suffix).strip()
        if 1 <= n <= 99 and desc_part:
            desc, project, tags = resolve(desc_part, infer=True)
            now_dt = datetime.now(_tz())
            start_dt = now_dt - timedelta(minutes=n)
            return cmd_create_range(desc or _strip_tag_tokens(desc_part), project, tags,
                                    start_dt.strftime("%H:%M"), now_dt.strftime("%H:%M"))

    # No range matched — restore the @project suffix for the backdate/default
    # paths below, which already handle @ anywhere in the string via resolve().
    raw = raw + project_suffix

    # A live timer (plain start or HHMM backdate) can't run on a past day —
    # only completed ranges can target one.
    if _DATE_OVERRIDE:
        return (f"err: viewing {_DATE_OVERRIDE:%-m/%-d} — use '<desc> HHMM-HHMM' "
                "to log an entry on that day (start/stop act on today)")

    # Running-entry notation (lib/time_shorthand.py): a start time with no
    # end means "started then, still running".
    #   "835-"                      -> the entry running now started at 08:35
    #   "0646 lego" / "0646- lego" / "835 - lego" -> start lego, backdated
    #   "lego 1626" / "lego 1626-" / "lego 835- @xk87" -> the same, time last
    # Any dash WITH digits on both sides already matched (and returned via)
    # the range regexes above. History: "0646- lego" kept the time in the
    # name until 2026-09-06, "biking lesson 1626-" until 2026-10-25, and
    # every three-digit form ("835- lego") until 2026-12-28, each time
    # starting a timer NOW with the time left in its description.
    bare = time_shorthand.bare_start(raw)
    if bare:
        return cmd_retime_running(bare)
    for found in (time_shorthand.leading_start(raw), time_shorthand.trailing_start(raw)):
        if found:
            backtime, rest = found
            desc, project, tags = resolve(rest, infer=True)
            return cmd_backdated(backtime, desc, project, tags)

    # Default: start timer
    desc, project, tags = resolve(raw, infer=True)
    return cmd_start(desc, project, tags)


def notify_tui():
    """Signal janus to refresh immediately via SIGUSR1."""
    try:
        pid = int(JANUS_PID.read_text().strip())
        os.kill(pid, signal.SIGUSR1)
    except (FileNotFoundError, ValueError, ProcessLookupError, PermissionError):
        pass


if __name__ == "__main__":
    main()
    notify_tui()
