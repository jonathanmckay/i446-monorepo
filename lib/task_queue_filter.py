"""Rows that must never reach task-queue.json, whoever writes it.

`posthoc` records (a defer's "deferred: X → date (2) [0]" stub, a split's done
portion, an ad-hoc completion) are created open and closed a few hundred ms
later, and they inherit the source task's labels (1neon, 0neon, ...). A label
or "today | overdue" fetch that lands in that window, or is served from
Todoist's lagging index, returns the stub as open, and the writers' keep-old
fallbacks then re-serve it (bug 2026-11-24: "deferred: 1 对身 11.7 (60) [30]
→ 2026-11-25 (2) [0]" listed in dtd as a task 13 s after it was closed).
No flow leaves a posthoc task open on purpose, so both cache writers
(tools/did/refresh-cache.py, did-fast.py --refresh-cache) drop them here.
"""
from __future__ import annotations

import sys

POSTHOC_LABEL = "posthoc"


def drop_posthoc(cache: dict) -> list[str]:
    """Remove posthoc-labelled rows from every list bucket, in place.

    Returns the dropped ids and names them on stderr: a stub whose close call
    failed is still open in Todoist, and this filter is now the only place
    that would otherwise notice it.
    """
    dropped: list[str] = []
    for key, rows in list(cache.items()):
        if not isinstance(rows, list):
            continue
        kept = []
        for t in rows:
            if isinstance(t, dict) and POSTHOC_LABEL in (t.get("labels") or []):
                dropped.append(str(t.get("id")))
            else:
                kept.append(t)
        cache[key] = kept
    if dropped:
        ids = ", ".join(sorted(set(dropped)))
        print(f"WARN: dropped posthoc row(s) from task queue: {ids}", file=sys.stderr)
    return dropped


def fresh_due(buckets: dict) -> dict[str, str]:
    """id -> due date (YYYY-MM-DD) for every row of the label buckets fetched
    THIS run. Call it before a writer's keep-old fallback swaps an empty fetch
    for the previous cache: an old bucket can say "due tomorrow" for a card
    since un-deferred to today, and only a live answer may hide a row."""
    out: dict[str, str] = {}
    for rows in buckets.values():
        if not isinstance(rows, list):
            continue
        for t in rows:
            if isinstance(t, dict) and t.get("id") is not None and t.get("due"):
                out[str(t["id"])] = str(t["due"])[:10]
    return out


def drop_moved_on(today_rows: list, fresh: dict, today_iso: str) -> list:
    """Drop "today" rows whose own label bucket, fetched this run, already has
    the card due after today.

    A recurring habit finished outside did-fast (the Todoist app) advances in
    its 0neon/1neon bucket at once, but its "today" row lives on: the periodic
    writer keeps that bucket verbatim and Todoist's "today | overdue" index
    lags a close by minutes, so a full refresh can write the old row back.
    Readers test only a row's own due, so the finished card stayed listed
    (2026-12-26: "family (120) [40]" due 12-26 in today, 2027-01-02 in 1neon).
    A row no fresh bucket mentions, or one still due today or earlier, is
    kept: never drop on uncertainty.
    """
    return [t for t in today_rows
            if not (isinstance(t, dict)
                    and fresh.get(str(t.get("id")), "") > today_iso)]
