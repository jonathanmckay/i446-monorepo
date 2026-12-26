#!/usr/bin/env python3
"""buzz_check.py -- was the Apple Watch's -1n nudge armed at each 20-minute
slot, and a Todoist task when it was not (JM 2026-12-22: "an end to end test
that actually logs whether or not my watch buzzed every 20 minutes as planned,
and then files a task if it doesn't").

What this can and cannot know. watchOS gives no receipt that a haptic played,
and the report's `delivered` is only what still sits in Notification Center.
So a slot is judged on what the watch last told Ix (POST /api/watch/diag ->
~/Library/Logs/neonwatch-diag.jsonl): was a nudge pending for that time, with
permission, alerts, sound and time-sensitive on. "armed" therefore means
"should have buzzed", never "was felt": a Focus that does not list Neon
(2026-12-14) still reads armed.

Verdict per nudge time T (blocks 04:00-22:00 LA, +0/+20/.../+100), from the
latest report before T, whatever its age (the watch lays ~20 h of
notifications ahead and they fire with no app runtime):

  armed            a nudge was pending for T, settings on
  armed-stale      the same, but that report is over 45 min old
  skipped          the plan had nothing at T: prayer and -1g were done, or the
                   block was on a delay (nudge page, 2026-12-26)
  fail:settings    permission not allowed, or alerts / sound / time-sensitive off
  fail:schedule    the watch reported a scheduling error
  fail:empty       nothing pending at all
  fail:expired     the last report's plan ran out before T
  no-report        no report in the 20 h before T

Every slot is one line in ~/Library/Logs/neonwatch-buzz.jsonl. A fail:* or
no-report slot files ONE Todoist task per cause; while that task is open,
later slots add at most one comment a day. A cause that clears and returns
after its task was closed files a new one.

Usage: buzz_check.py [--dry-run] [-v]
Schedule: launchd com.jm.watch-buzz-check on Ix, every 20 min
(scripts/install-watch-buzz-check.sh).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HOME = Path.home()
DIAG_LOG = HOME / "Library/Logs/neonwatch-diag.jsonl"
LEDGER = HOME / "Library/Logs/neonwatch-buzz.jsonl"
STATE = HOME / ".local/state/jm/watch-buzz.json"

TZ = ZoneInfo("America/Los_Angeles")     # NeonConfig.zone: blocks are LA-anchored
BLOCK_STARTS = range(4, 22, 2)           # NeonConfig.blockHours, 2 h each
INTERVAL_MIN = 20                        # NudgeLogic.intervalMinutes
STALE_AFTER = timedelta(minutes=45)
PLAN_HORIZON = timedelta(hours=20)       # 60 pending nudges, a little under a day
SETTLE = timedelta(minutes=22)           # judge T once the next pre-sync report can be in
BACKFILL = timedelta(hours=24)
PROJECT_ID = "6Crfmq5Pqm2PFQFc"          # i447 tools

FIX = {
    "fail:settings": "On the iPhone: Watch app > Notifications > Neon > allow, with sound and "
                     "Time Sensitive on. Then open Neon on the watch once so it re-plans.",
    "fail:schedule": "The watch could not schedule its nudges. Open Neon on the watch and read "
                     "the Reminders screen; the error text is in the evidence below.",
    "fail:empty": "The watch has no nudges pending. Open Neon on the watch so it re-plans.",
    "fail:expired": "The watch has not re-planned for most of a day and its laid-down nudges ran "
                    "out. Open Neon on the watch; check it can reach Ix.",
    "no-report": "No report from the watch for 20 h. Is it on, on the wrist and online? Open "
                 "Neon on the watch.",
}


def nudge_times(start: datetime, end: datetime) -> list[datetime]:
    """Naive-local nudge times T with start < T <= end."""
    out = []
    day = start.date()
    while day <= end.date():
        for h in BLOCK_STARTS:
            for m in range(0, 120, INTERVAL_MIN):
                t = datetime(day.year, day.month, day.day, h) + timedelta(minutes=m)
                if start < t <= end:
                    out.append(t)
        day += timedelta(days=1)
    return out


def _at(row: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(str(row.get("at")))
    except ValueError:
        return None


def _next_local(row: dict) -> datetime | None:
    """The report's next fire time as naive LA time, floored to the 20-minute
    grid: nextTriggerDate() is computed at call time and drifts late (seconds,
    occasionally minutes), never early."""
    raw = row.get("next")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(TZ).replace(tzinfo=None)
    return local.replace(minute=local.minute - local.minute % INTERVAL_MIN, second=0, microsecond=0)


def judge(rows: list[dict], t: datetime) -> dict:
    """Verdict for nudge time `t` from diag rows (each with a parsed `_at`,
    ascending)."""
    pre = None
    for r in rows:
        if r["_at"] < t:
            pre = r
        else:
            break
    out: dict = {"slot": t.isoformat(timespec="minutes")}
    after = [r.get("delivered") for r in rows
             if t < r["_at"] <= t + timedelta(minutes=25) and isinstance(r.get("delivered"), int)]
    if after:
        out["delivered_after"] = max(after)     # evidence only, never a verdict
    if pre is None or t - pre["_at"] > PLAN_HORIZON:
        return {**out, "verdict": "no-report", "reason": "no report from the watch in the 20 h before"}
    out.update(report_at=pre["_at"].isoformat(timespec="seconds"), pending=pre.get("pending"),
               build=pre.get("build"))
    off = [k for k in ("alerts", "sound", "time_sensitive") if pre.get(k) != "on"]
    if pre.get("permission") != "allowed" or off:
        bits = ([f"permission {pre.get('permission')}"] if pre.get("permission") != "allowed" else []) \
            + [f"{k.replace('_', '-')} {pre.get(k)}" for k in off]
        return {**out, "verdict": "fail:settings", "reason": ", ".join(bits)}
    if pre.get("error"):
        return {**out, "verdict": "fail:schedule", "reason": str(pre["error"])[:200]}
    pending = pre.get("pending") if isinstance(pre.get("pending"), int) else 0
    nxt = _next_local(pre)
    if pending <= 0 or nxt is None:
        return {**out, "verdict": "fail:empty", "reason": "no nudges pending"}
    if nxt > t:
        return {**out, "verdict": "skipped", "reason": "nothing planned for this time (prayer and -1g done, or the block is on a delay)"}
    # Pending nudges are 20 min apart at the closest, so the plan reaches at
    # least this far; skipped (done) blocks only push it further out.
    if t > nxt + timedelta(minutes=INTERVAL_MIN * (pending - 1)):
        return {**out, "verdict": "fail:expired", "reason": "the last reported plan ended before this time"}
    stale = t - pre["_at"] > STALE_AFTER
    return {**out, "verdict": "armed-stale" if stale else "armed",
            "reason": "nudge pending, settings on" + ("; report over 45 min old" if stale else "")}


def load_rows(path: Path = DIAG_LOG) -> list[dict]:
    rows = []
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return rows
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        at = _at(r) if isinstance(r, dict) else None
        if at is not None:
            r["_at"] = at
            rows.append(r)
    rows.sort(key=lambda r: r["_at"])
    return rows


def file_failures(verdicts: list[dict], state: dict, todoist, today: str) -> list[str]:
    """One open task per failing cause; a comment a day while it stays open.
    Mutates state["tasks"]; returns what it did, for the log."""
    done: list[str] = []
    tasks = state.setdefault("tasks", {})
    by_cause: dict[str, list[dict]] = {}
    for v in verdicts:
        if v["verdict"].startswith("fail:") or v["verdict"] == "no-report":
            by_cause.setdefault(v["verdict"], []).append(v)
    for cause, vs in by_cause.items():
        rec = tasks.get(cause)
        if rec:
            t = todoist.get_task(rec["id"])
            if t is None or t.get("checked") or t.get("is_deleted"):
                rec = None                      # closed: a continuing failure files afresh
        last = vs[-1]
        evidence = (f"{len(vs)} slot(s), {vs[0]['slot']} to {last['slot']}: {last['reason']}"
                    + (f" (last report {last['report_at']}, build {last.get('build')})"
                       if last.get("report_at") else ""))
        if rec is None:
            t = todoist.create_task(
                f"😈 watch: -1n nudges not buzzing: {last['reason'][:70]} (5) [2]",
                labels=["i447"], due_string="today", project_id=PROJECT_ID,
                description=f"{FIX.get(cause, '')}\n\nEvidence: {evidence}\n\n"
                            f"Per-slot log on Ix: {LEDGER}\nFiled by tools/watch/buzz_check.py.")
            tasks[cause] = {"id": t["id"], "commented": today}
            done.append(f"filed {cause} -> {t['id']}")
        elif rec.get("commented") != today:
            todoist.add_comment(rec["id"], f"Still failing {today}: {evidence}")
            rec["commented"] = today
            tasks[cause] = rec
            done.append(f"commented {cause} -> {rec['id']}")
    return done


def run(now: datetime, rows: list[dict], state: dict, todoist, dry: bool = False) -> tuple[list[dict], list[str]]:
    last = state.get("last_slot")
    start = max(datetime.fromisoformat(last), now - BACKFILL) if last else now - BACKFILL
    verdicts = [judge(rows, t) for t in nudge_times(start, now - SETTLE)]
    if not verdicts:
        return [], []
    actions = [] if dry else file_failures(verdicts, state, todoist, now.date().isoformat())
    state["last_slot"] = verdicts[-1]["slot"]
    return verdicts, actions


def main(argv: list[str]) -> int:
    dry, verbose = "--dry-run" in argv, "-v" in argv
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
    import todoist
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}
    now = datetime.now(TZ).replace(tzinfo=None)
    verdicts, actions = run(now, load_rows(), state, todoist, dry=dry)
    if dry or verbose:
        for v in verdicts:
            print(v["slot"], v["verdict"], "-", v["reason"])
    for a in actions:
        print(now.isoformat(timespec="seconds"), a)
    if dry or not verdicts:
        return 0
    with LEDGER.open("a") as f:
        for v in verdicts:
            f.write(json.dumps(v, ensure_ascii=False) + "\n")
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
