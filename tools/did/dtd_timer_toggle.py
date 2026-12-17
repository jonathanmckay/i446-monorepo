#!/usr/bin/env python3
"""dtd ctrl-s on the row whose timer is running stops the timer.

JM 2026-12-17: "if I hit ctrl+s on an active task in dtd it should stop the
timer ... It didn't happen". ctrl-s only ever stopped whatever ran and started
the selected row, so on the running row it restarted the same timer.

    dtd_timer_toggle.py <timer file> <task id> <clean name>

Prints one line for dtd's start script:
    STOPPED <minutes>   the row was the running one; its timer is stopped
    IDLE                the row looked running but Toggl had nothing to stop
    START               any other row: start it, as before

Which row is "running" is decided exactly as the list generator in dtd.sh
decides which row to mark: this pane's timer file, then the janus hint when
newer (under 4h), then the shared Toggl observation when it is newer still.
By id; by name only when no id is known. Any failure answers START, which is
the old behaviour.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
HINT = HOME / ".local/state/jm/dtd-running-hint"
TOGGL_CLI = HOME / "i446-monorepo/mcp/toggl_server/toggl_cli.py"
HINT_MAX_AGE_S = 4 * 3600


def _fields(path):
    try:
        raw = Path(path).read_text().strip()
    except OSError:
        return []
    return raw.split("\n")[0].split("\t") if raw else []


def _observed():
    sys.path.insert(0, str(HOME / "i446-monorepo/lib"))
    import running_timer
    return running_timer.observed()


def running(timer_file, hint_path=HINT, obs=None, now=None):
    """(clean name lowercased, start epoch, task id) of the row dtd shows as
    running; ('', 0, '') when none."""
    now = time.time() if now is None else now
    clean, started, tid = "", 0, ""
    f = _fields(timer_file)
    if f:
        clean = f[0].strip().lower()
        started = int(f[1]) if len(f) > 1 and f[1].isdigit() else 0
        tid = f[2].strip() if len(f) > 2 else ""
    h = _fields(hint_path)
    if len(h) > 2 and h[1].isdigit():
        hs = int(h[1])
        if hs > started and now - hs < HINT_MAX_AGE_S:
            clean, started, tid = h[0].strip().lower(), hs, h[2].strip()
    if obs and obs.get("ts", 0) > started:
        clean = (obs.get("desc") or "").strip().lower()
        started = int(obs.get("started") or 0)
        tid = str(obs.get("task_id") or "")
    return clean, started, tid


def is_row(run, task_id, clean):
    r_clean, _started, r_id = run
    if r_id:
        return r_id == task_id
    return bool(r_clean) and r_clean == (clean or "").strip().lower()


def decide(timer_file, task_id, clean, hint_path=HINT, obs=None, now=None, stop=None):
    now = time.time() if now is None else now
    run = running(timer_file, hint_path, obs, now)
    if not is_row(run, task_id, clean):
        return "START"
    out = (stop or _stop)()
    h = _fields(hint_path)
    if len(h) > 2 and h[2].strip() == task_id:
        try:
            Path(hint_path).write_text("")
        except OSError:
            pass
    if not out.startswith("Stopped:"):
        return "IDLE"
    mins = max(0, int(round((now - run[1]) / 60))) if run[1] else 0
    return f"STOPPED {mins}"


def _stop():
    cli = os.environ.get("DTD_TOGGL_CLI") or str(TOGGL_CLI)
    p = subprocess.run([sys.executable, cli, "stop"], capture_output=True, text=True, timeout=30)
    return (p.stdout or "").strip()


def main(argv):
    if len(argv) < 3:
        print("START")
        return 0
    try:
        try:
            obs = _observed()
        except Exception:  # noqa: BLE001  cold cache or import trouble: local state decides
            obs = None
        print(decide(argv[0], argv[1], argv[2], obs=obs))
    except Exception:  # noqa: BLE001
        print("START")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
