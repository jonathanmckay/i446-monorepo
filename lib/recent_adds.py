"""Tasks created moments ago, kept visible in dtd while Todoist catches up.

dtd's subtask mode (ctrl-n, 2026-12-06: "when a task is created, it should
show under the task way faster") puts the new row straight into the task
cache (insert_row) instead of waiting for a full refetch. The today|overdue
filter index lags minutes behind a create, so a refresh seconds later would
drop that row again; both refreshers keep any id recorded here for MAX_AGE
(did-fast via union_claimed_tasks' direct GET, refresh-cache.py by carrying
the row over from the cache it is about to overwrite).
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from pathlib import Path
from typing import Optional

import state_paths

PATH = state_paths.STATE_DIR / "recent-adds.json"
MAX_AGE = 600          # seconds; the filter lag is minutes, not hours


def _load(path: Path) -> dict:
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def ids(now: Optional[float] = None, path: Path = PATH, max_age: float = MAX_AGE) -> list[str]:
    now = time.time() if now is None else now
    return [k for k, ts in _load(path).items()
            if isinstance(ts, (int, float)) and now - ts <= max_age]


def record(task_id: str, now: Optional[float] = None, path: Path = PATH) -> None:
    now = time.time() if now is None else now
    d = {k: v for k, v in _load(path).items()
         if isinstance(v, (int, float)) and now - v <= MAX_AGE}
    d[str(task_id)] = now
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d))
    os.replace(tmp, path)


def carry(new_today: list, old_today: list, now: Optional[float] = None, path: Path = PATH) -> int:
    """Append to new_today the recent-add rows old_today has and it lacks."""
    keep = set(ids(now, path))
    have = {str(t.get("id")) for t in new_today if isinstance(t, dict)}
    n = 0
    for t in old_today or []:
        if isinstance(t, dict) and str(t.get("id")) in keep and str(t.get("id")) not in have:
            new_today.append(t)
            n += 1
    return n


def insert_row(row: dict, cache_path: Path = state_paths.TASK_QUEUE, wait: float = 3.0) -> bool:
    """Put `row` into the cache's "today" bucket now, under the refreshers'
    lock (gives up after `wait` s: a refresh is running and the recent-adds
    union brings the row in on its way out). Parent stamps come from the
    parent's own cached row. dtd's watcher compares fractional mtimes, so no
    bump is needed. Returns whether the row landed."""
    if not cache_path.exists():
        return False
    with open(cache_path.with_suffix(".lock"), "w") as lk:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.1)
        try:
            cache = json.loads(cache_path.read_text())
            today = cache.setdefault("today", [])
            if any(isinstance(t, dict) and str(t.get("id")) == str(row["id"]) for t in today):
                return True
            today.append(row)
            try:
                import dtd_groups
                dtd_groups.attach_parents(cache)
            except Exception:                    # noqa: BLE001 — an unstamped row beats none
                pass
            tmp = cache_path.with_name(f"{cache_path.name}.add{os.getpid()}.tmp")
            tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n")
            os.replace(tmp, cache_path)
            return True
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def parent_labels(parent_id: str, cache_path: Path = state_paths.TASK_QUEUE) -> Optional[list]:
    """The parent's labels from the cache, or None when it isn't cached."""
    try:
        cache = json.loads(cache_path.read_text())
    except (OSError, ValueError):
        return None
    for v in cache.values():
        if isinstance(v, list):
            for t in v:
                if isinstance(t, dict) and str(t.get("id")) == str(parent_id):
                    return list(t.get("labels") or [])
    return None
