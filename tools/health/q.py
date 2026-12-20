#!/usr/bin/env python3
"""Ask the health store (read-only).

    q.py status                      what is loaded, how fresh
    q.py day 2026-12-19              totals, readings, workouts for one day
    q.py day yesterday
    q.py range 2026-12-13 2026-12-19 one line per day
    q.py workouts [N]                the last N workouts (default 20)
    q.py sql "SELECT ..."            anything else; tables: samples, workouts,
                                     activity_summary, daily_push, meta

Export-derived figures (samples/workouts) are only as fresh as the last
export; `status` says when that was. daily_push carries the Shortcut's
per-day totals and may be newer.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import store  # noqa: E402

ZONE = ZoneInfo("America/Los_Angeles")


def resolve(s: str) -> str:
    today = datetime.now(ZONE).date()
    if s == "today":
        return today.isoformat()
    if s == "yesterday":
        return (today - timedelta(days=1)).isoformat()
    return datetime.strptime(s, "%Y-%m-%d").date().isoformat()


def local(ts: int) -> str:
    return datetime.fromtimestamp(ts, ZONE).strftime("%Y-%m-%d %H:%M")


def main(argv: list[str]) -> int:
    db = None
    if "--db" in argv:
        i = argv.index("--db")
        db = argv[i + 1]
        del argv[i:i + 2]
    if not argv:
        print(__doc__)
        return 2
    if not Path(db or store.DB_PATH).exists():
        print(json.dumps({"ok": False, "error": "no health store yet: nothing has been ingested"}))
        return 1
    con = store.connect(db, readonly=True)
    cmd = argv[0]
    if cmd == "status":
        out = store.status(con)
    elif cmd == "day":
        out = store.day(con, resolve(argv[1]))
        for w in out["workouts"]:
            w["start_local"], w["end_local"] = local(w["start_utc"]), local(w["end_utc"])
    elif cmd == "range":
        a = datetime.strptime(resolve(argv[1]), "%Y-%m-%d").date()
        b = datetime.strptime(resolve(argv[2]), "%Y-%m-%d").date()
        out = []
        while a <= b:
            d = store.day(con, a.isoformat())
            t = d["totals"]
            out.append({"date": d["date"],
                        "steps": t.get("StepCount", {}).get("total"),
                        "distance_m": t.get("DistanceWalkingRunning", {}).get("total"),
                        "flights": t.get("FlightsClimbed", {}).get("total"),
                        "active_kcal": t.get("ActiveEnergyBurned", {}).get("total"),
                        "apple_active_kcal": (d["apple_summary"] or {}).get("active_kcal"),
                        "workouts": [f"{w['type']} {round((w['duration_s'] or 0) / 60)}m" for w in d["workouts"]],
                        "pushed": {k: v["value"] for k, v in d["pushed"].items()}})
            a += timedelta(days=1)
    elif cmd == "workouts":
        n = int(argv[1]) if len(argv) > 1 else 20
        out = []
        for r in con.execute("SELECT * FROM workouts ORDER BY start_utc DESC LIMIT ?", (n,)):
            w = {k: r[k] for k in r.keys()}
            w["start_local"], w["end_local"] = local(w["start_utc"]), local(w["end_utc"])
            out.append(w)
    elif cmd == "sql":
        cur = con.execute(argv[1])
        out = [dict(zip([c[0] for c in cur.description], row)) for row in cur.fetchmany(2000)]
    else:
        print(__doc__)
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
