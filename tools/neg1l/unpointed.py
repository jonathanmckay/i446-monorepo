#!/usr/bin/env python3
"""unpointed.py: the Toggl entries /-1l still has to price, and the one way it prices them.

JM 2026-12-25: "-1l should now record the time and assign points up to the
most recent block and ask me questions if it needs inputs."

    unpointed.py list [--date D]                      finished entries before the cutoff with no 分 on record
    unpointed.py log <id> [--points P] [--kid K] [--date D]   credit one through janus's /api/log
    unpointed.py zero <id> [--date D]                 record 0 分 so it is not asked about again

This file prices nothing itself. `log` posts the row to the janus-mobile
server on Ix (tools/janus/mobile.py log_entry, the phone's swipe), which owns
every double-credit guard: open credits, crossed-off tasks, kid routing, the
stale-cut refusal and the shared ledger (lib/entry_points.py). Its reply is
printed as is: needs_points / needs_kid mean "ask JM", already means paid.

Cutoff: today, the start of the current 2-hour block (even hours), so only
finished blocks are swept; a past day is taken whole. 睡觉 is left to /0t.
`fill` marks an entry a sweep invented (the 😈 tag): the skill asks about
those and never prices them on its own.

select() and cutoff_for() are pure. Never raises on a network error: prints
{"ok": false, "error": ...} and exits 1.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(_ROOT / "lib"))

BASE = os.environ.get("JANUS_MOBILE_URL", "http://127.0.0.1:5561")
AGENT_TAG = "😈"
SKIP_PROJECTS = {"睡觉"}


def cutoff_for(now: dt.datetime, day: dt.date | None) -> str:
    """"HH:MM" an entry must have ended by. A past day: "24:00"."""
    if day is not None and day < now.date():
        return "24:00"
    return f"{now.hour - now.hour % 2:02d}:00"


def select(rows: list, cutoff: str, logged_ids=()) -> list:
    """The rows still owed 分: finished entries that ended by `cutoff`, not
    logged (the server's flag, or an id in `logged_ids`), not 睡觉, not 0m."""
    held = {str(i) for i in logged_ids}
    out = []
    for r in rows or []:
        if r.get("type") != "entry" or r.get("running") or r.get("logged"):
            continue
        if not r.get("id") or str(r["id"]) in held:
            continue
        start, end = str(r.get("start") or ""), str(r.get("end") or "")
        if not end or (r.get("project") or "") in SKIP_PROJECTS:
            continue
        if int(r.get("minutes") or 0) <= 0:   # a 0m marker (a ritual tap) has no time to price
            continue
        # An entry that ran past midnight ends "before" it starts: not this day's to price.
        if end < start or end > cutoff:
            continue
        tags = list(r.get("tags") or [])
        out.append({"id": str(r["id"]), "desc": r.get("desc") or "", "start": start, "end": end,
                    "minutes": int(r.get("minutes") or 0), "project": r.get("project") or "",
                    "tags": tags, "fill": AGENT_TAG in tags})
    return out


def _http(path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(BASE + path, method="POST" if body is not None else "GET",
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode())


def _day(arg: str | None, today: dt.date) -> dt.date | None:
    """None for today (the server then sees crossed-off tasks), else the past date."""
    if not arg:
        return None
    d = dt.date.fromisoformat(arg)
    if d > today:
        raise SystemExit(f"unpointed.py: {arg} is in the future")
    return None if d == today else d


def _rows(day: dt.date | None, today: dt.date) -> list:
    off = f"&offset={(day - today).days}" if day is not None else ""
    data = _http(f"/api/timeline?lite=1{off}")
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or "timeline failed")
    return data.get("rows") or []


def _logged_ids(day: dt.date) -> set:
    try:
        import entry_points
        return set(entry_points.base_for_day(day))
    except Exception:  # noqa: BLE001 - the server's own flag still applies
        return set()


def main(argv: list) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["list", "log", "zero"])
    ap.add_argument("id", nargs="?")
    ap.add_argument("--date")
    ap.add_argument("--points")
    ap.add_argument("--kid")
    a = ap.parse_args(argv)
    now = dt.datetime.now()
    today = now.date()
    try:
        day = _day(a.date, today)
        target = day or today
        if a.cmd == "list":
            cutoff = cutoff_for(now, day)
            out = {"ok": True, "date": target.isoformat(), "cutoff": cutoff,
                   "entries": select(_rows(day, today), cutoff, _logged_ids(target))}
        elif not a.id:
            raise SystemExit(f"unpointed.py {a.cmd}: an entry id is required")
        else:
            row = next((r for r in _rows(day, today)
                        if str(r.get("id")) == str(a.id) and r.get("type") == "entry"), None)
            if row is None:
                out = {"ok": False, "error": f"no entry {a.id} on {target.isoformat()}"}
            elif row.get("running"):
                out = {"ok": False, "error": "entry is still running"}
            elif row.get("logged") or str(a.id) in _logged_ids(target):
                out = {"ok": True, "already": True}
            elif a.cmd == "zero":
                import entry_points
                entry_points.record(target, {str(a.id): 0}, "-1l")
                out = {"ok": True, "points": 0, "zero": True}
            else:
                body = {"id": str(a.id), "desc": row.get("desc") or "",
                        "minutes": int(row.get("minutes") or 0), "project": row.get("project") or "",
                        "tags": list(row.get("tags") or []), "kid_ask": True}
                if day is not None:
                    body["date"] = day.isoformat()
                if a.points is not None:
                    body["points"] = a.points
                if a.kid is not None:
                    body["kid"] = a.kid
                out = _http("/api/log", body)
    except (urllib.error.URLError, OSError, RuntimeError, ValueError) as e:
        print(json.dumps({"ok": False, "error": f"janus-mobile on {BASE}: {e}"}, ensure_ascii=False))
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=1 if a.cmd == "list" else None))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
