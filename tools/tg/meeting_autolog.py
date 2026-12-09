#!/usr/bin/env python3
"""meeting_autolog — log ended calendar meetings to Toggl + Neon, no keys.

JM 2026-12-09: "I have like 10-30s between meetings. Even waiting for an LLM
turn is really too long." Opt-out instead of opt-in: every few minutes (launchd
com.jm.meeting-autolog on Ix, scripts/launchd/) this logs each of TODAY's
meetings that has ENDED and that no Toggl entry overlaps, as the same did-fast
command janus's ⌥↵ would run, plus a #auto Toggl tag. JM ^X's the ones he
skipped in janus, which also reverses their points (undo-fast journal).

Past only ("I only want you to log things in the past"): never starts a timer,
never touches a current or future event, never a past day, never d357.

Conservative on purpose — anything ambiguous is left for a manual ⌥↵:
- Only UNCOVERED events. janus's reclaim (carving a runaway entry around the
  meeting) edits a real entry, which only a human should trigger.
- Only after a fresh Toggl read that succeeded. A failed read would make
  every meeting look uncovered.
- Skipped: declined invites (gcal), "Canceled:" titles, placeholder blocks
  (SKIP_TITLE), events with no mapped project, and double-booked overlaps
  (no way to know which one JM attended).
- did-fast runs with --points-only: no Todoist matching, so a meeting title
  can never close an unrelated open task.
- Every handled event goes into the ledger once, whatever happened, so a
  deleted entry is never re-logged and a failed did-fast is never retried
  (it may have half-landed).

Usage: meeting_autolog.py [--dry-run]
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "lib"))

import meeting_autolog_ledger as L  # noqa: E402

ENDED_GRACE_MIN = 2          # Outlook ends speedy meetings early; let it settle
OUTLOOK_MAX_AGE_MIN = 90     # Straylight pushes every 5 min; older = asleep/stale
DID_TIMEOUT = 120

# Placeholder blocks, not meetings: "Lunch hold", "Wednesday Hold", "Focus
# time", OOF, commute. A bare "<word> hold" only — "Hold with Jacob Andreou"
# (2026-12-08) was a real meeting.
SKIP_TITLE = re.compile(
    r"^\s*(?:[\w'-]+\s+)?hold\s*$|^\s*cancel+ed\b|\blunch\b|\bfocus\b|\bOOF\b"
    r"|\bout of office\b|\bcommute\b|\bblock(?:ed)?\s*$", re.I)


def log(msg: str) -> None:
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def clean_title(title: str) -> str:
    """janus's comma-safe title, minus @ and # so a title can never pick the
    project or add a tag ahead of the appended @code / #auto."""
    import janus as J
    return re.sub(r"\s+", " ", re.sub(r"[@#]", " ", J._safe_event_title(title))).strip()


def fetch_events(day_start: dt.datetime) -> list[dict]:
    """Today's events, deduped/hidden-filtered like janus.fetch_gcal, but any
    calendar failure RAISES (fetch_gcal only flashes, which would make a missing
    Outlook feed read as a meeting-free day and defeat the overlap check)."""
    import janus as J
    import gcal_client
    import outlook_client
    day_end = day_start + dt.timedelta(days=1)
    cache = outlook_client.CACHE_DIR / f"outlook-{day_start:%Y-%m-%d}.json"
    if not cache.exists() or time.time() - cache.stat().st_mtime > OUTLOOK_MAX_AGE_MIN * 60:
        raise RuntimeError(f"outlook cache stale or missing: {cache}")
    combined = (gcal_client.list_events(day_start, day_end)
                + outlook_client.list_events(day_start, day_end))
    combined.sort(key=lambda e: e["start_dt"])
    seen, out = set(), []
    hidden = J._load_hidden_events()
    for e in combined:
        k = ((e.get("title") or "").strip().lower(), e["start_dt"], e["end_dt"])
        if k in seen:
            continue
        seen.add(k)
        if J._hidden_event_key(e) in hidden or J._is_dns_hold(e.get("title")):
            continue
        out.append(e)
    return out


def is_real(ev: dict) -> bool:
    """Counts as a meeting at all (for both logging and the overlap test)."""
    return not (ev.get("all_day") in (True, "True", "true")
                or ev.get("transparency") == "transparent"
                or ev.get("self_response") == "declined"
                or SKIP_TITLE.search(ev.get("title") or ""))


def candidates(events: list[dict], now: dt.datetime, ledger: dict) -> tuple[list, list]:
    """(to_check, overlapping): ended real events of today not yet in the
    ledger. Overlapping ones are returned separately to be recorded as such."""
    import janus as J
    real = [e for e in events if is_real(e)]
    cutoff = now - dt.timedelta(minutes=ENDED_GRACE_MIN)
    todo, overlap = [], []
    for ev in real:
        if ev["end_dt"] > cutoff or ev["start_dt"].date() != now.date():
            continue
        if L.event_key(ev["title"], ev["start_dt"], ev["end_dt"]) in ledger:
            continue
        if not J.gcal_project_code(ev):
            continue
        if any(o is not ev and o["start_dt"] < ev["end_dt"] and o["end_dt"] > ev["start_dt"]
               for o in real):
            overlap.append(ev)
            continue
        todo.append(ev)
    return todo, overlap


def fetch_entries(day: dt.date) -> list[dict]:
    """Fresh Toggl entries overlapping `day` (yesterday's start included for
    overnight clocks). Raises on any failure — never a cached/empty fallback."""
    import janus as J
    raw = J.toggl_api.get_entries(start_date=(day - dt.timedelta(days=1)).isoformat(),
                                  end_date=(day + dt.timedelta(days=1)).isoformat())
    if raw is None:
        raise RuntimeError("toggl returned None")
    now = dt.datetime.now(J._tz())
    out = []
    for e in raw:
        st = dt.datetime.fromisoformat(e["start"]).astimezone(J._tz())
        en = (dt.datetime.fromisoformat(e["stop"]).astimezone(J._tz())
              if e.get("stop") else now)
        out.append({"start_dt": st, "end_dt": en, "desc": e.get("description") or "",
                    "id": e.get("id")})
    return out


def did_command(ev: dict) -> str:
    import janus as J
    return J._event_to_did_command({**ev, "title": clean_title(ev["title"])}) + f" #{L.AUTO_TAG}"


def run_did(cmd: str) -> tuple[str, dict | None]:
    import janus as J
    import janus_done
    proc = subprocess.run(J._did_argv(cmd, ("--points-only",)), env=janus_done.did_env(None),
                          capture_output=True, text=True, timeout=DID_TIMEOUT,
                          stdin=subprocess.DEVNULL)
    data = None
    if proc.stdout and "{" in proc.stdout:
        try:
            data = json.loads(proc.stdout[proc.stdout.index("{"):])
        except Exception:
            data = None
    return proc.stdout or "", data


def log_event(ev: dict, day: dt.date, n: int) -> dict:
    import janus as J
    import janus_done
    cmd = did_command(ev)
    try:
        stdout, data = run_did(cmd)
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "cmd": cmd}
    ids = [str(i) for r in (data or {}).get("results") or []
           for i in ((r.get("toggl") or {}).get("ids") or [])]
    rec = {"status": "logged" if ids else "error", "cmd": cmd, "ids": ids,
           "summary": J._did_summary(stdout) if data else stdout.strip()[-200:]}
    if data:
        jp = L.journal_path(day, n)
        jp.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["python3", str(HERE.parent / "did" / "undo-fast.py"),
                        "--journal-done", str(jp)],
                       input=stdout[stdout.index("{"):], text=True, capture_output=True, timeout=30)
        rec["journal"] = str(jp)
        pts = janus_done.entry_points_by_id(data, ids)
        rec["pts"] = sum(pts.values())
        if pts:
            J._entry_pts_add(day, pts)   # janus shows the 分 on the row
    return rec


def run(dry: bool = False) -> int:
    import janus as J
    now = dt.datetime.now(J._tz())
    day = now.date()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    ledger = L.load(day)
    try:
        events = fetch_events(day_start)
    except Exception as e:  # noqa: BLE001
        log(f"skip: calendar read failed: {e}")
        return 1
    todo, overlap = candidates(events, now, ledger)
    for ev in overlap:
        k = L.event_key(ev["title"], ev["start_dt"], ev["end_dt"])
        log(f"overlap, left for manual: {k}")
        if not dry:
            L.mark(day, k, status="overlap")
    if not todo:
        return 0
    try:
        entries = fetch_entries(day)
    except Exception as e:  # noqa: BLE001
        log(f"skip: toggl read failed: {e}")
        return 1
    n = len(list(L.ROOT.joinpath(day.isoformat()).glob("*.jsonl"))) if L.ROOT.joinpath(
        day.isoformat()).exists() else 0
    for ev in todo:
        k = L.event_key(ev["title"], ev["start_dt"], ev["end_dt"])
        if J._event_covered(ev, entries):
            log(f"covered: {k}")
            if not dry:
                L.mark(day, k, status="covered")
            continue
        if dry:
            log(f"would log: {did_command(ev)}")
            continue
        n += 1
        rec = log_event(ev, day, n)
        L.mark(day, k, at=dt.datetime.now().isoformat(timespec="seconds"), **rec)
        log(f"{rec['status']}: {rec['cmd']} -> {rec.get('summary', '')}")
    return 0


def main() -> int:
    dry = "--dry-run" in sys.argv
    lock = Path.home() / ".local/state/jm/meeting-autolog.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "w") as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0   # previous run still going
        return run(dry)


if __name__ == "__main__":
    sys.exit(main())
