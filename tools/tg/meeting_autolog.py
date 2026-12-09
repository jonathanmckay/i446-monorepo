#!/usr/bin/env python3
"""meeting_autolog — meeting timers and points with no keypress.

JM 2026-12-09: "I have like 10-30s between meetings. Even waiting for an LLM
turn is really too long" ... "start the timer at the beginning of a meeting,
and record the points at the end". Opt-out instead of opt-in: every minute
(launchd com.jm.meeting-autolog on Ix, scripts/launchd/):

START  a meeting under way gets a timer backdated to its start (tg-fast,
       "HHMM title @code #auto"), which stops whatever was running. Not when
       JM already runs a same-titled timer (→ tracked), and not when he
       started or logged anything after the meeting began (→ user-timer: his
       choice stands).
END    an ended meeting's own entry (same title) gets its points via did-fast
       --points-only: still running → stopped at the scheduled end first, then
       credited start→end; stopped early → what actually ran. Speedy 25/50-min
       meetings keep 30/60 when the entry reached the scheduled end (within
       END_SLACK_MIN; a b2b's next start trims it 1 min short). Entries JM has
       already been paid for (⌥↵, d357 finalize: entry_points) are skipped.
       No own entry but another entry overlaps → covered (nothing credited).
       Nothing overlaps at all (job was down) → the whole event is backfilled.

JM ^X's what he skipped in janus, which reverses the points (undo-fast
journal, lib/meeting_autolog_ledger.py). Never a past day, never d357, never
reclaims (carves) an entry JM made. Skipped outright, left for manual: declined
invites, "Canceled:" titles, placeholder blocks (SKIP_TITLE), events with no
mapped project, double-booked overlaps. Calendar or Toggl read failure, or a
Toggl 402 cooldown → the tick does nothing. Each event reaches a terminal
ledger status once; a failed did-fast is never retried (it may have half-landed).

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


TERMINAL = {"logged", "covered", "overlap", "deleted", "refund-failed", "error",
            "timeout", "paid"}
END_SLACK_MIN = 2            # a b2b's backdated start trims the previous entry 1 min short
TRACKED_EARLY_MIN = 15       # a same-titled timer started this early is the meeting's


def plan(events: list[dict], now: dt.datetime, ledger: dict) -> tuple[list, list, list]:
    """(starts, ends, overlapping) among today's real, project-mapped events."""
    import janus as J
    real = [e for e in events if is_real(e)]
    cutoff = now - dt.timedelta(minutes=ENDED_GRACE_MIN)
    starts, ends, overlap = [], [], []
    for ev in real:
        if ev["start_dt"].date() != now.date() or not J.gcal_project_code(ev):
            continue
        status = (ledger.get(L.event_key(ev["title"], ev["start_dt"], ev["end_dt"])) or {}).get("status")
        if status in TERMINAL:
            continue
        if any(o is not ev and o["start_dt"] < ev["end_dt"] and o["end_dt"] > ev["start_dt"]
               for o in real):
            if ev["end_dt"] <= cutoff or ev["start_dt"] <= now:
                overlap.append(ev)
            continue
        if ev["end_dt"] <= cutoff:
            ends.append(ev)
        elif ev["start_dt"] <= now < ev["end_dt"] and status is None:
            starts.append(ev)
    return starts, ends, overlap


def candidates(events, now, ledger):
    """Ended events only (kept for the backfill tests)."""
    _s, ends, overlap = plan(events, now, ledger)
    return ends, overlap


def fetch_entries(day: dt.date) -> list[dict]:
    """Fresh Toggl entries overlapping `day` (yesterday's start included for
    overnight clocks). Raises on any failure — never a cached/empty fallback."""
    import janus as J
    if J._toggl_blocked("user"):
        raise RuntimeError("toggl 402 cooldown")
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
                    "id": e.get("id"), "running": not e.get("stop")})
    return out


def same_title(entry: dict, ev: dict) -> bool:
    import janus as J
    d = J._norm_meeting_title(entry.get("desc") or "")
    return bool(d) and d in (J._norm_meeting_title(ev.get("title") or ""),
                             J._norm_meeting_title(clean_title(ev.get("title") or "")))


def own_entry(ev: dict, entries: list[dict]) -> dict | None:
    """The meeting's own entry: same title, overlapping the event (or running
    and started up to TRACKED_EARLY_MIN before it). Latest wins."""
    early = ev["start_dt"] - dt.timedelta(minutes=TRACKED_EARLY_MIN)
    mine = [e for e in entries if same_title(e, ev)
            and e["start_dt"] < ev["end_dt"] and e["end_dt"] > early]
    return max(mine, key=lambda e: e["start_dt"]) if mine else None


def end_command(ev: dict, start: dt.datetime, end: dt.datetime, reached_end: bool) -> str:
    """Credit the meeting's own entry over [start, end]. Points: the speedy
    slot of the SCHEDULED length when the entry reached the scheduled end,
    else 1分/min of what ran (janus MEETING_RATE)."""
    import janus as J
    from neon.rates import speedy_meeting_points
    ran = J._hhmm_span_min(start, end)
    sched = J._hhmm_span_min(ev["start_dt"], ev["end_dt"])
    pts = (speedy_meeting_points(sched) if reached_end else None) or \
        speedy_meeting_points(ran) or ran
    code = J.gcal_project_code(ev)
    return (f"{clean_title(ev['title'])} {start:%H%M}-{end:%H%M}"
            f"{f' @{code}' if code else ''} [{pts}] #{L.AUTO_TAG}")


def start_command(ev: dict) -> str:
    import janus as J
    code = J.gcal_project_code(ev)
    return f"{ev['start_dt']:%H%M} {clean_title(ev['title'])}{f' @{code}' if code else ''} #{L.AUTO_TAG}"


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


def log_event(cmd: str, day: dt.date, n: int) -> dict:
    import janus as J
    import janus_done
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


def already_paid(day: dt.date, entry: dict) -> bool:
    import entry_points
    return str(entry.get("id")) in entry_points.base_for_day(day)


def stop_at(entry: dict, end: dt.datetime) -> None:
    import janus as J
    J.toggl_api.update_entry(entry["id"], stop=end.astimezone(dt.timezone.utc)
                             .strftime("%Y-%m-%dT%H:%M:%SZ"))


def handle_end(ev, entries, day, n, dry) -> dict:
    import janus as J
    mine = own_entry(ev, entries)
    if mine:
        if already_paid(day, mine):
            return {"status": "paid", "ids": [str(mine["id"])]}
        if mine["running"]:
            if not dry:
                stop_at(mine, ev["end_dt"])   # no junk tail, no orphan restart
            end, reached = ev["end_dt"], True
        else:
            end = mine["end_dt"]
            reached = end >= ev["end_dt"] - dt.timedelta(minutes=END_SLACK_MIN)
        start = mine["start_dt"]
        cmd = end_command(ev, start, end, reached)
    elif J._event_covered(ev, entries):
        return {"status": "covered"}
    else:
        cmd = end_command(ev, ev["start_dt"], ev["end_dt"], True)
    if dry:
        return {"status": "dry", "cmd": cmd}
    return log_event(cmd, day, n)


def handle_start(ev, entries, dry) -> dict:
    import janus as J
    if any(e["running"] and same_title(e, ev) for e in entries):
        return {"status": "tracked"}
    after = ev["start_dt"] + dt.timedelta(minutes=1)
    if any(e["start_dt"] > after for e in entries):
        return {"status": "user-timer"}
    cmd = start_command(ev)
    if dry:
        return {"status": "dry", "cmd": cmd}
    return {"status": "started", "cmd": cmd, "summary": J.run_tg_fast(cmd)}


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
    starts, ends, overlap = plan(events, now, ledger)
    for ev in overlap:
        k = L.event_key(ev["title"], ev["start_dt"], ev["end_dt"])
        log(f"overlap, left for manual: {k}")
        if not dry:
            L.mark(day, k, status="overlap")
    if not starts and not ends:
        return 0
    try:
        entries = fetch_entries(day)
    except Exception as e:  # noqa: BLE001
        log(f"skip: toggl read failed: {e}")
        return 1
    jdir = L.ROOT / day.isoformat()
    n = len(list(jdir.glob("*.jsonl"))) if jdir.exists() else 0
    # Ends first: a b2b's ending meeting is credited before the next starts.
    for kind, evs in (("end", ends), ("start", starts)):
        for ev in evs:
            k = L.event_key(ev["title"], ev["start_dt"], ev["end_dt"])
            if kind == "end":
                n += 1
                rec = handle_end(ev, entries, day, n, dry)
            else:
                rec = handle_start(ev, entries, dry)
            log(f"{kind} {rec['status']}: {k} {rec.get('cmd', '')} {rec.get('summary', '')}".rstrip())
            if not dry:
                L.mark(day, k, at=dt.datetime.now().isoformat(timespec="seconds"), **rec)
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
