#!/usr/bin/env python3
"""Scoreboard for the task-centric data architecture (vault
i447/i446/i446-data-architecture.md): how much of the week's 分 and Toggl
time hangs off a Todoist task, and how much carries its own surface facts.

    python3 task_coverage.py [days=7]

Read-only. Points come from the Neon ledger through events.py (so formula
credits and the end-of-day remainder count against coverage); time from the
Toggl entries the dashboard already fetches, joined to the source log and the
entry-points / entry-credits task links.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import warnings  # noqa: E402

warnings.filterwarnings("ignore")
import dashboard as d  # noqa: E402
import events  # noqa: E402

EVENTS_DIR = Path.home() / "vault" / "z_meta" / "events"


def _linked_entry_ids() -> set[str]:
    """Toggl entry ids some task is linked to (entry-credits link rows)."""
    out = set()
    for p in EVENTS_DIR.glob("entry-credits.*.jsonl"):
        for line in p.read_text(errors="replace").splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("kind") == "link" and r.get("id"):
                out.add(str(r["id"]))  # {"kind": "link", "credit": "<tid>@day", "id": <entry>}
    return out


def main(days: int = 7) -> None:
    end = date.today()
    start = end - timedelta(days=days - 1)
    rows = [r for r in d._slice_rows(days) if start.isoformat() <= r["day"] <= end.isoformat()]

    pts = [r for r in rows if r["metric"] == "points"]
    tot = sum(abs(r["value"]) for r in pts) or 1
    by = defaultdict(float)
    for r in pts:
        if r.get("task"):
            by["task id on the write"] += abs(r["value"])
        if r["via"] in ("formula", events.UNATTRIBUTED_VIA):
            by["formula / remainder (no write of its own)"] += abs(r["value"])
        if r["source"] not in (events.S_UNKNOWN,):
            by["surface known"] += abs(r["value"])

    entries = d._fetch_toggl_entries(days, end=end)
    log = events.jmsource_index("time")
    linked = _linked_entry_ids()
    mins = defaultdict(float)
    all_min = 0.0
    for e in entries:
        m = (e.get("duration") or 0) / 60
        if m <= 0:
            continue
        all_min += m
        eid = str(e.get("id"))
        if eid in log:
            mins["creator logged (surface)"] += m
            if log[eid].get("task"):
                mins["task id on the create"] += m
        if eid in linked:
            mins["linked to a task (entry-credits)"] += m
    all_min = all_min or 1

    print(f"Task coverage, {start} .. {end}")
    print(f"  分 (|value|) {round(tot)}")
    for k, v in by.items():
        print(f"    {k:<42} {v / tot:6.1%}")
    print(f"  Toggl minutes {round(all_min)}")
    for k, v in mins.items():
        print(f"    {k:<42} {v / all_min:6.1%}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 7)
