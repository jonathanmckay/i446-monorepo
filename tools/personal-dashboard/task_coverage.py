#!/usr/bin/env python3
"""Scoreboard for the task-centric data architecture (vault
i447/i446/i446-data-architecture.md): how much of the week's 分 and Toggl
time hangs off a Todoist task, and how much carries its own surface facts.

    python3 task_coverage.py [days=7] [--json]

--json prints {"points": {...shares}, "minutes": {...shares}, "targets",
"short"} for /1-i446's task-coverage check (tools/vault/vault_health.py).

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
sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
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


# Where the framework wants to be; /1-i446 warns below these.
TARGETS = {"points": {"surface known": 0.95, "task id on the write": 0.60},
           "minutes": {"creator logged (surface)": 0.95, "linked to a task": 0.60}}


def measure(days: int = 7) -> dict:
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
            # a recalculation: traced to its causing write (lib/neon/effects)
            # or still split by inference
            key = "formula, cause traced" if r.get("cause") else "formula, inferred"
            by[key] += abs(r["value"])
        if r["source"] not in (events.S_UNKNOWN,):
            by["surface known"] += abs(r["value"])

    try:
        import task_entries  # lib/task_entries.py (data-architecture item 1)
        linked_te = {str(r.get("entry")) for r in task_entries.load()}
    except Exception:
        linked_te = set()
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
        if eid in linked or eid in linked_te:
            mins["linked to a task"] += m
    all_min = all_min or 1
    out = {"start": start.isoformat(), "end": end.isoformat(),
           "points_total": round(tot), "minutes_total": round(all_min),
           "points": {k: round(v / tot, 4) for k, v in by.items()},
           "minutes": {k: round(v / all_min, 4) for k, v in mins.items()},
           "targets": TARGETS}
    out["short"] = [f"{k} {out[m].get(k, 0):.0%} < {t:.0%}"
                    for m in ("points", "minutes") for k, t in TARGETS[m].items()
                    if out[m].get(k, 0) < t]
    return out


def main(argv: list[str]) -> None:
    as_json = "--json" in argv
    args = [a for a in argv if a != "--json"]
    r = measure(int(args[0]) if args else 7)
    if as_json:
        print(json.dumps(r, ensure_ascii=False))
        return
    print(f"Task coverage, {r['start']} .. {r['end']}")
    print(f"  分 (|value|) {r['points_total']}")
    for k, v in r["points"].items():
        print(f"    {k:<42} {v:6.1%}")
    print(f"  Toggl minutes {r['minutes_total']}")
    for k, v in r["minutes"].items():
        print(f"    {k:<42} {v:6.1%}")
    if r["short"]:
        print("  below target: " + "; ".join(r["short"]))


if __name__ == "__main__":
    main(sys.argv[1:])
