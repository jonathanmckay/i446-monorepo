#!/usr/bin/env python3
"""One-off: seed task-entries.<host>.jsonl (lib/task_entries) with the
task <-> Toggl entry links that already exist elsewhere (2026-12-06).

Sources:
  1. entry-credits.*.jsonl `kind: link` rows: credit "<tid>@<day>" -> entry id
  2. agent-claims <tid>.timer sidecars (root + remote/<host>/): tid -> entry_id
  3. entry-points.*.jsonl rows whose src names a task: "credit <tid>@<day>",
     "split <tid>[@<epoch>]" (a split's key is its posthoc task id or tid@epoch)

Pairs already in the log are skipped, so a re-run adds nothing. Dry run by
default; --apply appends (src "backfill:<source>", ts = the source row's time).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

LIB = Path(__file__).resolve().parents[2] / "lib"
sys.path.insert(0, str(LIB))
import task_entries  # noqa: E402

EVENTS = Path.home() / "vault" / "z_meta" / "events"
CLAIMS = Path.home() / "vault" / "z_ibx" / "agent-claims"
TID = r"[A-Za-z0-9]{10,}"
SRC_RE = re.compile(rf"^(?:credit|split) ({TID})(?:@|\s|$)")


def _rows(paths):
    for p in paths:
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for ln in lines:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if isinstance(r, dict):
                yield r


def _iso(ts) -> str:
    """Epoch float or naive local ISO -> UTC ISO with offset ('' if unknown)."""
    try:
        if isinstance(ts, (int, float)):
            t = dt.datetime.fromtimestamp(ts, dt.timezone.utc)
        else:
            t = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.astimezone()   # naive = this host's local time
        return t.astimezone(dt.timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return ""


def from_credits(events: Path) -> list[dict]:
    out = []
    for r in _rows(sorted(events.glob("entry-credits.*.jsonl"))):
        if r.get("kind") != "link" or not r.get("id"):
            continue
        tid = str(r.get("credit") or "").split("@", 1)[0]
        if re.fullmatch(TID, tid):
            out.append({"task": tid, "entry": str(r["id"]), "ts": _iso(r.get("ts")),
                        "source": "entry-credits"})
    return out


def from_sidecars(claims: Path) -> list[dict]:
    out = []
    dirs = [claims]
    try:
        dirs += sorted(d for d in (claims / "remote").iterdir() if d.is_dir())
    except OSError:
        pass
    for d in dirs:
        for p in sorted(d.glob("*.timer")):
            try:
                rec = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            if re.fullmatch(TID, p.stem) and rec.get("entry_id"):
                out.append({"task": p.stem, "entry": str(rec["entry_id"]),
                            "ts": _iso(rec.get("started_at")), "source": "timer-sidecar"})
    return out


def from_entry_points(events: Path) -> list[dict]:
    out = []
    for r in _rows(sorted(events.glob("entry-points.*.jsonl"))):
        m = SRC_RE.match(str(r.get("src") or ""))
        if m and r.get("id") and r.get("pts") is not None:
            out.append({"task": m.group(1), "entry": str(r["id"]), "ts": _iso(r.get("ts")),
                        "source": "entry-points"})
    return out


def plan(events: Path, claims: Path) -> tuple[list[dict], dict]:
    have = {(r["task"], r["entry"]) for r in task_entries.load()}
    counts: dict = {}
    new: list[dict] = []
    for src in (from_credits(events), from_sidecars(claims), from_entry_points(events)):
        for r in src:
            c = counts.setdefault(r["source"], {"found": 0, "new": 0})
            c["found"] += 1
            k = (r["task"], r["entry"])
            if k in have:
                continue
            have.add(k)
            c["new"] += 1
            new.append(r)
    return new, counts


def apply(rows: list[dict], events: Path) -> int:
    events.mkdir(parents=True, exist_ok=True)
    path = events / f"task-entries.{task_entries.HOST}.jsonl"
    with open(path, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps({"ts": r["ts"] or dt.datetime.now(dt.timezone.utc)
                                .isoformat(timespec="seconds"),
                                "task": r["task"], "entry": r["entry"],
                                "src": f"backfill:{r['source']}", "host": task_entries.HOST},
                               ensure_ascii=False) + "\n")
    return len(rows)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="append (default: dry run)")
    ap.add_argument("--events", type=Path, default=EVENTS)
    ap.add_argument("--claims", type=Path, default=CLAIMS)
    a = ap.parse_args(argv)
    import os
    os.environ.setdefault("TASK_ENTRIES_DIR", str(a.events))
    new, counts = plan(a.events, a.claims)
    for src, c in counts.items():
        print(f"{src:14} found {c['found']:4}  new {c['new']:4}")
    print(f"{'total':14} new links {len(new)} across {len({r['task'] for r in new})} tasks")
    if a.apply:
        print(f"appended {apply(new, a.events)}")
    else:
        print("dry run: --apply to write")
    return 0


if __name__ == "__main__":
    sys.exit(main())
