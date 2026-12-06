"""Which Toggl entry was started for which Todoist task (data architecture
item 1, 2026-12-06: "persist the task <-> time-entry link").

agent_claims keeps the link in a <tid>.timer sidecar that the next timer
deletes, and Toggl entries carry no task id, so the link was lost as soon as
JM switched. This is its permanent record: one append-only file per host in
the Syncthing-synced vault, as entry_points does it,
~/vault/z_meta/events/task-entries.<host>.jsonl, rows

    {"ts": UTC ISO with offset, "task": <Todoist id>, "entry": <Toggl id>,
     "src": who linked it, "host": <host>}

Each host writes only its own file; a reader unions them. A link is a fact
that does not get undone (an entry deleted in Toggl simply never shows up
again), so there is no tombstone. An entry can be relinked: task_for() takes
the newest row. record() never raises: a link must not cost a timer start.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

HOST = os.uname().nodename.split(".")[0].lower()   # same as entry_points.HOST
_cache: dict = {"key": None, "rows": []}
_seen: set = set()   # (task, entry) already recorded by this process


def _dir() -> Path | None:
    env = os.environ.get("TASK_ENTRIES_DIR")
    if env:
        return Path(env)
    if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    return Path.home() / "vault" / "z_meta" / "events"


def record(task, entry, src: str = "") -> bool:
    """Append {task, entry}. -> True when a row was written. A pair this
    process already wrote is skipped (toggl_cli's start and link_timer both
    see the same start)."""
    try:
        task, entry = str(task or "").strip(), str(entry or "").strip()
        d = _dir()
        if d is None or not task or not entry or task == "None" or entry == "None":
            return False
        if (task, entry) in _seen:
            return False
        row = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
               "task": task, "entry": entry, "src": src, "host": HOST}
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"task-entries.{HOST}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        _seen.add((task, entry))
        return True
    except Exception:  # noqa: BLE001 -- bookkeeping, never fail the caller
        return False


def load() -> list[dict]:
    """Every host's rows, oldest first. Re-read only when a file changed."""
    d = _dir()
    if d is None:
        return []
    try:
        files = sorted(d.glob("task-entries.*.jsonl"))
        key = (str(d), tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in files))
    except OSError:
        return []
    if key == _cache["key"]:
        return _cache["rows"]
    rows = []
    for p in files:
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for ln in lines:
            try:
                r = json.loads(ln)
            except ValueError:
                continue     # a half-synced last line
            if isinstance(r, dict) and r.get("task") and r.get("entry"):
                r["task"], r["entry"] = str(r["task"]), str(r["entry"])
                rows.append(r)
    rows.sort(key=lambda r: str(r.get("ts") or ""))
    _cache.update(key=key, rows=rows)
    return rows


def entries_for(task) -> list[str]:
    """The Toggl entry ids linked to `task`, first link first, no repeats."""
    t, out = str(task), []
    for r in load():
        if r["task"] == t and r["entry"] not in out:
            out.append(r["entry"])
    return out


def task_for(entry) -> str | None:
    """The task `entry` was last linked to, or None."""
    e, hit = str(entry), None
    for r in load():
        if r["entry"] == e:
            hit = r["task"]
    return hit
