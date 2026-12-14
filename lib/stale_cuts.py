"""Entries whose end time janus invented (2026-12-14).

The auto-sleep stale-timer rule (tools/tg/janus.py _auto_sleep_apply_stale)
ends a forgotten evening timer at 22:00. The entry that leaves in Toggl looks
like a real session: on 12/12 a 冥想 timer started at 18:22 and never stopped
became 18:22-22:00, and ⌥↵ two days later credited 217 minutes plus a 109分
长冥想 bonus for what had been eight minutes.

Each cut is recorded here, one line per entry, in
~/vault/z_meta/events/stale-cuts.<host>.jsonl (Syncthing: every host and
client reads every host's file). A completion asks `blocked(ids, end)` before
crediting: while the entry still ends at the recorded cut it is refused, and
the user sets the real end first. A retime (or a delete and recreate, which
changes the id) clears it; nothing has to be unmarked.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

HOST = os.uname().nodename.split(".")[0].lower()
SAME_END_S = 90     # a row's end is start + whole minutes: up to 60s short of the cut


def _dir() -> Path | None:
    env = os.environ.get("STALE_CUTS_DIR")
    if env:
        return Path(env)
    if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
        return None     # tests never touch the vault
    return Path.home() / "vault" / "z_meta" / "events"


def record(entry_id, cut: dt.datetime, desc: str = "") -> None:
    """Note that `entry_id` was ended at `cut` by janus, not by the user."""
    d = _dir()
    if d is None or not entry_id:
        return
    line = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "id": str(entry_id),
            "cut": cut.isoformat(), "desc": desc}
    try:
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"stale-cuts.{HOST}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _load() -> dict:
    d = _dir()
    out: dict = {}
    if d is None:
        return out
    for p in sorted(d.glob("stale-cuts.*.jsonl")):
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            continue
        for ln in text.splitlines():
            try:
                rec = json.loads(ln)
                out[str(rec["id"])] = dt.datetime.fromisoformat(rec["cut"])
            except (ValueError, KeyError, TypeError):
                continue
    return out


def cut_for(entry_ids) -> dt.datetime | None:
    """The recorded cut of the first of `entry_ids` janus ended, else None."""
    ids = [str(i) for i in (entry_ids or []) if i]
    if not ids:
        return None
    cuts = _load()
    return next((cuts[i] for i in ids if i in cuts), None)


def blocked(entry_ids, end: dt.datetime | None) -> dt.datetime | None:
    """The cut time when one of `entry_ids` was ended by janus and the row
    still ends there; None when it is fine to credit."""
    cut = cut_for(entry_ids)
    if cut is None or end is None:
        return None
    try:
        same = abs((end - cut).total_seconds()) < SAME_END_S
    except TypeError:       # naive vs aware: compare wall clocks
        same = abs((end.replace(tzinfo=None) - cut.replace(tzinfo=None)).total_seconds()) < SAME_END_S
    return cut if same else None


def message(desc: str, cut: dt.datetime) -> str:
    return (f'"{desc}" was never stopped: janus cut it at {cut:%H:%M}. '
            "Set its real end time first, then log it")
