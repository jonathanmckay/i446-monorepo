"""Ledger of meetings tools/tg/meeting_autolog.py has already handled.

One JSON file per day in a Syncthing'd folder, so janus on Straylight and Ix
both see it: {event_key: {"status", "ids", "journal", "pts", "cmd", ...}}.
Every handled event is recorded exactly once, whatever the outcome, so a
meeting JM deletes with ^X is never logged again.

`journal` is an undo-fast journal holding the did-fast output, so ^X on an
auto-logged entry reverses exactly the points that run appended
(undo-fast.py --undo <journal>), wherever they went.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

ROOT = Path(os.environ.get("MEETING_AUTOLOG_DIR")
            or Path.home() / "vault" / "z_meta" / "meeting-autolog")
AUTO_TAG = "auto"


def day_path(day: dt.date) -> Path:
    return ROOT / f"{day.isoformat()}.json"


def journal_path(day: dt.date, n: int) -> Path:
    return ROOT / day.isoformat() / f"{n:03d}.jsonl"


def load(day: dt.date) -> dict:
    try:
        return json.loads(day_path(day).read_text())
    except Exception:
        return {}


def save(day: dt.date, data: dict) -> None:
    p = day_path(day)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    tmp.replace(p)


def event_key(title: str, start: dt.datetime, end: dt.datetime) -> str:
    return f"{start:%H%M}-{end:%H%M} {(title or '').strip().lower()}"


def record_for_ids(day: dt.date, entry_ids) -> dict | None:
    """The ledger record that created any of `entry_ids` (Toggl ids), with
    its key under "key"; None if no auto-log made them."""
    want = {str(i) for i in entry_ids or []}
    for k, rec in load(day).items():
        if want & {str(i) for i in rec.get("ids") or []}:
            return {**rec, "key": k}
    return None


def mark(day: dt.date, key: str, **fields) -> None:
    data = load(day)
    data[key] = {**data.get(key, {}), **fields}
    save(day, data)
