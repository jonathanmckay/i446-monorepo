#!/usr/bin/env python3
"""Review JM's thumbs on jm reads brief items, to decide what the brief carries.

2026-12-07, JM: "give me a thumbs up thumbs down mechanism for JM reads so I
can give feedback and we can review what should go in that". The phone posts
votes to vault-mobile POST /brief/feedback, which appends to
~/.local/state/jmreads/feedback.jsonl; the last vote per (story, key) wins and
a 0 means the thumb was cleared.

Prints, per source, the up/down counts and the voted titles over the window,
which is the input to editing techmeme_brief.py (TOP_N, the prompt, filters).

Usage: feedback_report.py [--days N] [--file PATH]
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

LEDGER = Path.home() / ".local" / "state" / "jmreads" / "feedback.jsonl"


def latest(path: Path) -> dict:
    out: dict = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
            out[(e["story"], e["key"])] = e
        except (ValueError, KeyError):
            continue
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--file", type=Path, default=LEDGER)
    a = ap.parse_args()
    floor = (date.today() - timedelta(days=a.days - 1)).isoformat()
    votes = [e for e in latest(a.file).values() if e.get("vote") and e.get("date", "") >= floor]
    if not votes:
        print(f"No votes in the last {a.days} days ({a.file}).")
        return
    by_src: dict = defaultdict(list)
    for e in votes:
        by_src[e.get("source") or "?"].append(e)
    print(f"jm reads feedback, last {a.days} days (since {floor})\n")
    for src, es in sorted(by_src.items()):
        up = [e for e in es if e["vote"] > 0]
        down = [e for e in es if e["vote"] < 0]
        print(f"## {src}: {len(up)} 👍  {len(down)} 👎")
        for mark, group in (("👍", up), ("👎", down)):
            for e in sorted(group, key=lambda e: e.get("date", "")):
                sec = f" [{e['section']}]" if e.get("section") and e["section"] != src else ""
                print(f"  {mark} {e.get('date', '')}{sec} {e.get('title', '')}")
        print()


if __name__ == "__main__":
    main()
