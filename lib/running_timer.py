#!/usr/bin/env python3
"""One answer to "which timer is running right now", shared by janus and dtd.

Toggl is the truth, and ``~/.cache/toggl-current.json`` is the single shared
observation of it that every Toggl writer in this repo already write-throughs
(see ``mcp/toggl_server/toggl_api.py``: each live ``get_current()`` persists
here, and any mutation invalidates it). janus polls it; the dtd ticker polls
it; tg-fast and did-fast go through the same module.

Before this, each dtd pane kept its OWN ``/tmp/dtd-<id>.timer`` file and
believed it, so a pane that had not itself started the current task showed a
stale running row while janus had it right (bug 2026-10-19: "dtd is still
showing teams while Janus CLI has it right"). The earlier patch for that
class of bug had janus writing into dtd's own state files, which only papers
over the split brain one writer at a time. Both ends now READ this module
instead ("ideally the same helper function calls both rather than janus
calling dtd"), so a new reader gets the same answer for free.

This module never touches the network. A reader that finds no usable
observation falls back to whatever local state it already had, so nothing
regresses when the cache is cold.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import time
from pathlib import Path

CURRENT_CACHE = Path.home() / ".cache" / "toggl-current.json"
# Older than this and the reading is ignored. Nothing refreshes the cache
# while janus and every dtd ticker are closed, and a long-dead reading must
# never drive the UI -- better to fall back to the reader's own state.
MAX_AGE_S = 600.0

# Cross-host readings (2026-12-05, shared dtd order: the running task must top
# the terminal and the phone alike). Every write of the cache above is also
# mirrored to TOGGL_SHARED/<host>.json, which dtd-shared-push.sh / agent-claims-
# pull.sh carry between hosts in about a second, and readers take the newest
# reading from any host. Only for the real cache path: a test that points
# CURRENT_CACHE (here or in toggl_api) elsewhere never sees live mirrors.
_DEFAULT_CACHE = CURRENT_CACHE
TOGGL_SHARED = Path.home() / "vault" / "z_ibx" / "dtd-shared" / "toggl"
# Written by toggl_api._invalidate_current_cache: mirror readings taken before
# it describe the timer before a local edit, so they are ignored.
INVALIDATED = Path.home() / ".cache" / "toggl-current.invalidated"
_PUSH = Path(__file__).resolve().parents[1] / "scripts" / "dtd-shared-push.sh"


def host_slug() -> str:
    """Same slug as tools/did/dtd_started.host_slug (file names must match)."""
    import socket
    s = os.environ.get("DTD_HOSTSLUG")
    if s:
        return s
    return re.sub(r"[^a-z0-9]+", "-", socket.gethostname().lower()).strip("-")[:24] or "host"


def _shared_on(path) -> bool:
    return Path(path) == _DEFAULT_CACHE and CURRENT_CACHE == _DEFAULT_CACHE


def newest_raw(path=None):
    """The newest {ts, entry} reading: the local cache file plus, for the real
    cache only, every host's mirror. None when nothing is readable."""
    p = Path(path or CURRENT_CACHE)
    best = None
    try:
        best = json.loads(p.read_text())
        float(best.get("ts") or 0)
    except Exception:  # noqa: BLE001
        best = None
    if not _shared_on(p):
        return best
    try:
        floor = float(INVALIDATED.read_text().strip() or 0)
    except Exception:  # noqa: BLE001
        floor = 0.0
    try:
        files = list(TOGGL_SHARED.glob("*.json"))
    except OSError:
        files = []
    for f in files:
        try:
            raw = json.loads(f.read_text())
            ts = float(raw.get("ts") or 0)
        except Exception:  # noqa: BLE001
            continue
        if ts <= floor:
            continue
        if best is None or ts > float(best.get("ts") or 0):
            best = raw
    return best


def mirror(payload: dict, path=None) -> None:
    """Copy a reading just written to the real cache into this host's mirror
    and push it to Ix (detached). Best-effort, never raises."""
    if not _shared_on(path or CURRENT_CACHE):
        return
    try:
        TOGGL_SHARED.mkdir(parents=True, exist_ok=True)
        slug = host_slug()
        tmp = TOGGL_SHARED / f".{slug}.tmp"
        tmp.write_text(json.dumps(payload))
        tmp.replace(TOGGL_SHARED / f"{slug}.json")
    except Exception:  # noqa: BLE001
        return
    try:
        import subprocess
        if _PUSH.exists():
            subprocess.Popen(["/bin/zsh", str(_PUSH)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    except Exception:  # noqa: BLE001
        pass


def invalidated(path=None) -> None:
    """A local edit made every earlier reading stale: drop this host's mirror
    and ignore any older one from other hosts."""
    if not _shared_on(path or CURRENT_CACHE):
        return
    try:
        INVALIDATED.parent.mkdir(parents=True, exist_ok=True)
        INVALIDATED.write_text(str(time.time()))
        (TOGGL_SHARED / f"{host_slug()}.json").unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


_ANNOT_RE = re.compile(r" *\(\d*\)| *\[\d*\]| *\{\d*\}| *\[[0-9.+]*/m\]")


def _queue_path() -> Path:
    state = Path(os.environ.get("XDG_STATE_HOME")
                 or (Path.home() / ".local" / "state")) / "jm"
    return state / "task-queue.json"


def norm(s: str) -> str:
    """Annotation-stripped, dash/whitespace-folded, lowercased task name --
    the key a Toggl timer description and a Todoist task content are compared
    on (mirrors did-fast's _norm and janus's _norm_key)."""
    return re.sub(r"[\s\-—–]+", " ", _ANNOT_RE.sub("", s or "")).strip().lower()


def _bare(s: str) -> str:
    """Annotation-stripped, 😈-stripped, lowercased name with its dashes
    intact: the exact-match key, where '-1g' and '1g' are different names."""
    return _ANNOT_RE.sub("", (s or "").replace("\U0001F608", "")).strip().lower()


def task_for_desc(desc, queue_path=None):
    """The dtd/Todoist task whose content matches this timer description, from
    the task-queue cache. None when nothing matches (a timer that names no
    task is a perfectly ordinary thing)."""
    target = norm(desc)
    if not target:
        return None
    try:
        data = json.loads(Path(queue_path or _queue_path()).read_text())
    except Exception:  # noqa: BLE001 -- no cache is just "no match"
        return None
    # Exact (annotation-stripped, lowercased) name first, then norm()'s
    # dash-folded key. norm() strips a leading dash, so '-1g' == '1g' and the
    # walk returned whichever came first: the -1g ritual timer resolved to the
    # weekly 1g card, and dtd's running row lost its spinner (2026-10-22).
    # The fallback keeps a leading dash significant (2026-11-09: saving the
    # -1g form closes the 😈 -1g card, so the exact pass found nothing and the
    # fallback lit the weekly 1g card as running, "puts me directly into 1g").
    # The 😈 ritual marker is not part of the name on either side: dtd's
    # start.sh strips it from the Toggl description (the card reads '😈 -1g').
    exact = _bare(desc)
    signed = exact.startswith("-")
    found = None

    def walk(o, key):
        nonlocal found
        if found is not None:
            return
        if isinstance(o, dict):
            if o.get("id") and o.get("content") and key(o["content"]):
                found = o
                return
            for v in o.values():
                walk(v, key)
        elif isinstance(o, list):
            for v in o:
                walk(v, key)

    walk(data, lambda c: _bare(c) == exact)
    if found is None:
        walk(data, lambda c: norm(c) == target and _bare(c).startswith("-") == signed)
    return found


def _epoch(iso):
    """Toggl's ISO start -> epoch seconds. 0 when unparseable. Python 3.9's
    fromisoformat rejects a trailing Z, which the API does sometimes send."""
    if not iso:
        return 0
    try:
        return int(_dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError):
        return 0


def observed(now=None, max_age=MAX_AGE_S, cache=None, queue_path=None):
    """The newest shared reading of Toggl, or None when there is no usable one
    (missing, unreadable, or older than ``max_age``).

    ``{'ts': when Toggl was observed, 'desc': running description,
    'started': its start epoch, 'task_id': the dtd task it names}``. An empty
    desc with ts set means the observation says *nothing* is running, which is
    exactly as useful to a caller as a running entry: it is what lets a stale
    local timer row be cleared.
    """
    now = time.time() if now is None else now
    raw = newest_raw(cache or CURRENT_CACHE)   # this host's cache or a newer host's
    if not isinstance(raw, dict):   # cold cache: the caller keeps its own state
        return None
    try:
        ts = float(raw.get("ts") or 0)
    except (TypeError, ValueError):
        return None
    if not ts or now - ts > max_age:
        return None
    entry = raw.get("entry") or None
    if not isinstance(entry, dict):
        return {"ts": ts, "desc": "", "started": 0, "task_id": ""}
    desc = (entry.get("description") or "").strip()
    task = task_for_desc(desc, queue_path) if desc else None
    return {"ts": ts, "desc": desc, "started": _epoch(entry.get("start")),
            "task_id": str((task or {}).get("id", "") or "")}
