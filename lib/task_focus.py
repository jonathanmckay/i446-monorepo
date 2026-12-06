#!/usr/bin/env python3
"""task_focus — dtd's project focus mode (JM 2026-12-06).

One domain at a time: dtd (terminal, web, iPhone) shows only that domain's
tasks until the current 2-hour block ends, so a forgotten focus can't bury
another domain's p1 for a day. Typing a code into fzf matched title text;
this matches the task's DOMAIN (the same lookup that colours the row).

Always kept while focused, whatever their domain:
  - the block rituals (-1neon: ibx, -1g, -1l, ...): they hold the day together;
    daily and weekly habits carry a domain label and filter like any task;
  - the running timer's task and anything a Claude session has claimed;
  - tasks with a time of day due within the next hour (meetings).
Filtering is in place: nothing is re-sorted, and a group block (an outcome
and its inputs) shows or hides as one.

State: ~/vault/z_ibx/jm-focus.json {"domain", "until"}, Syncthing-shared like
jm-context.json, so every host's dtd and the phone focus together.

CLI:
    task_focus.py set <domain> [hours]   (default: to the end of this block)
    task_focus.py clear
    task_focus.py get                    → domain, or nothing
    task_focus.py toggle <domain>        → off if focused, else focus <domain>
    task_focus.py toggle-id <id> <map>   → same, the domain read from a
                                           {id: domain} JSON (terminal ctrl-f)
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sys
import time
from pathlib import Path

STATE_FILE = Path(os.path.expanduser("~/vault/z_ibx/jm-focus.json"))
KEEP_LABELS = ("-1neon",)   # block rituals only; habits carry a domain label and filter by it
SOON_SECS = 3600
MIN_LEFT_SECS = 600   # under 10 min left in the block → run to the next one


def block_end(now: float | None = None) -> float:
    """End of the current Earthly-branch block: blocks start at odd hours
    (子 23:00, 丑 01:00, … 酉 17:00), so the end is the next odd hour."""
    now = time.time() if now is None else now
    t = _dt.datetime.fromtimestamp(now).replace(minute=0, second=0, microsecond=0)
    t += _dt.timedelta(hours=1)
    if t.hour % 2 == 0:
        t += _dt.timedelta(hours=1)
    end = t.timestamp()
    if end - now < MIN_LEFT_SECS:
        end += 2 * 3600
    return end


def _read() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def state(now: float | None = None) -> dict:
    """{"domain", "until"} while a focus is live, else {}."""
    now = time.time() if now is None else now
    st = _read()
    if st.get("domain") and float(st.get("until") or 0) > now:
        return {"domain": str(st["domain"]), "until": float(st["until"])}
    return {}


def current(now: float | None = None) -> str:
    return state(now).get("domain", "")


def _write(st: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_FILE)


def set_focus(domain: str, hours: float | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    until = now + hours * 3600 if hours else block_end(now)
    st = {"domain": domain, "until": until, "set": time.strftime("%Y-%m-%dT%H:%M:%S")}
    _write(st)
    return st


def clear() -> None:
    _write({})


def toggle(domain: str, now: float | None = None) -> dict:
    """Focused → off (whatever row it came from); off → focus `domain`.
    An empty domain (an unlabelled row) only ever turns focus off."""
    if current(now) or not domain:
        clear()
        return {}
    return set_focus(domain, now=now)


def _due_soon(t: dict, now: float) -> bool:
    dt = t.get("due_datetime") or ""
    if not dt:
        return False
    try:
        d = _dt.datetime.fromisoformat(str(dt).replace("Z", "+00:00"))
        ts = d.timestamp() if d.tzinfo else d.replace(tzinfo=None).timestamp()
    except Exception:
        return False
    return ts <= now + SOON_SECS


def apply(tasks: list[dict], domain: str, domain_of, protected=(), now: float | None = None):
    """(kept, hidden_count), filtered IN PLACE: order is untouched, so the
    phone and terminal lists stay row-for-row and group blocks stay intact.
    Run it on the rows that survived every other hide (after dtd_groups
    layout), so the count is only what focus took away. A group block moves
    as one: an input shows when its outcome does, an outcome when any of its
    inputs does. No domain → tasks unchanged, 0 hidden."""
    if not domain:
        return list(tasks), 0
    now = time.time() if now is None else now
    prot = {str(p) for p in protected if p}
    tid = lambda t: str(t.get("id", ""))
    pid = lambda t: str(t.get("parent_id") or "")

    def base(t):
        return (domain_of(t) == domain
                or any(l in KEEP_LABELS for l in t.get("labels") or [])
                or tid(t) in prot or _due_soon(t, now))

    keep = {tid(t) for t in tasks if base(t)}
    keep |= {pid(t) for t in tasks if pid(t) and tid(t) in keep}       # outcome of a kept input
    keep |= {tid(t) for t in tasks if pid(t) and pid(t) in keep}       # inputs of a kept outcome
    kept = [t for t in tasks if tid(t) in keep]
    return kept, len(tasks) - len(kept)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__.strip())
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd == "get":
        d = current()
        if d:
            print(d)
        return 0
    if cmd == "clear":
        clear()
        return 0
    if cmd == "set" and args:
        st = set_focus(args[0], float(args[1]) if len(args) > 1 else None)
        print(f"focus {st['domain']} until {time.strftime('%H:%M', time.localtime(st['until']))}")
        return 0
    if cmd == "toggle":
        toggle(args[0] if args else "")
        return 0
    if cmd == "toggle-id" and len(args) >= 2:
        try:
            dom = json.load(open(args[1])).get(args[0], "")
        except Exception:
            dom = ""
        toggle(dom)
        return 0
    print(f"usage: {__doc__.strip().splitlines()[-6]}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
