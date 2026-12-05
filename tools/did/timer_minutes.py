#!/usr/bin/env python3
"""Minutes on the running Toggl timer, if that timer is this task.

    timer_minutes.py <task id> <base name>

Prints whole minutes (>= 1) and exits 0 when the shared Toggl observation
(lib/running_timer.py, no network) says a timer is running for the task:
matched by the dtd task id it resolves to, or by its annotation-stripped
name equal to <base name> (a deferred copy "xk26 12.04" still times as
"xk26"). Prints nothing otherwise. dtd's value prompt (xk20/xk22/xk26 and
the other minute habits) offers it as the default so Enter accepts the
timer (2026-12-05, "prefill the number of minutes with the time on the
timer").
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path.home() / "i446-monorepo/lib"))
import running_timer  # noqa: E402

_DATED = re.compile(r" \d{1,2}\.\d{1,2}$")


def minutes(task_id: str, base: str, obs=None, now=None) -> int | None:
    if obs is None:
        obs = running_timer.observed()
    if not obs or not obs.get("desc") or not obs.get("started"):
        return None
    same = (task_id and obs.get("task_id") == task_id) or (
        base and _DATED.sub("", running_timer.norm(obs["desc"])) == running_timer.norm(base))
    if not same:
        return None
    now = time.time() if now is None else now
    return max(1, round((now - obs["started"]) / 60))


if __name__ == "__main__":
    try:
        m = minutes(sys.argv[1] if len(sys.argv) > 1 else "",
                    sys.argv[2] if len(sys.argv) > 2 else "")
    except Exception:  # noqa: BLE001 -- a prefill must never block the prompt
        m = None
    if m:
        print(m)
