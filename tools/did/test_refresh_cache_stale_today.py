"""A habit finished outside did-fast must leave the cache's "today" bucket.

Bug (2026-12-26, second layer of "i keep marking 1st hci done but it comes
back"): a recurring card completed in the Todoist app advanced in its label
bucket but stayed in "today" with its old due. refresh-cache.py preserved that
row verbatim and did-fast's full refresh could write it back off Todoist's
lagging "today | overdue" index, so the phone and terminal kept listing a
finished card (seen: "family (120) [40]" due 12-26 in today, 2027-01-02 in
1neon). Both writers now drop a "today" row whose label bucket, fetched this
run, has it due after today.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent.parent / "lib"))
import task_queue_filter as tqf  # noqa: E402

TODAY = "2026-12-26"


def _row(i, due, labels=("1neon",), content="family (120) [40]"):
    return {"id": i, "content": content, "labels": list(labels), "due": due,
            "recurring": True}


def test_moved_on_row_is_dropped_and_the_rest_kept():
    today_rows = [_row("A", TODAY), _row("B", TODAY, content="nails (3) [3]"),
                  _row("C", "2026-12-24", labels=(), content="one-off, overdue"),
                  _row("D", TODAY, labels=("0neon",), content="hiit")]
    fresh = tqf.fresh_due({
        "1neon": [_row("A", "2027-01-02"), _row("B", TODAY)],
        "0neon": [_row("D", "2026-12-27T07:00:00", labels=("0neon",))],
    })
    kept = [t["id"] for t in tqf.drop_moved_on(today_rows, fresh, TODAY)]
    # A and D moved on (D by a datetime due); B is still due; C is in no bucket.
    assert kept == ["B", "C"]


def test_only_buckets_fetched_this_run_count():
    """An empty or failed fetch says nothing: the writers' keep-old fallback
    must not be what hides a card (an old bucket can hold a stale later due)."""
    assert tqf.fresh_due({"1neon": [], "0neon": None, "updated": "x"}) == {}
    rows = [_row("A", TODAY)]
    assert tqf.drop_moved_on(rows, {}, TODAY) == rows


def _load():
    spec = importlib.util.spec_from_file_location("refresh_cache_stale", HERE / "refresh-cache.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _run_refresh(m, tmp_path, monkeypatch, label_rows):
    cache = tmp_path / "task-queue.json"
    cache.write_text(json.dumps({
        "updated": "2026-12-26T08:00:00",
        "1neon": [_row("A", TODAY)],
        "today": [_row("A", TODAY), _row("C", TODAY, labels=(), content="one-off")],
    }))
    monkeypatch.setattr(m, "CACHE", cache)
    monkeypatch.setattr(m, "_nudge_janus", lambda: None)
    monkeypatch.setattr(m.daytime, "today_iso", lambda: TODAY)

    def find_tasks(labels=None, limit=200, **_kw):
        return [dict(t, due={"date": t["due"], "is_recurring": True})
                for t in label_rows.get((labels or [""])[0], [])]
    monkeypatch.setattr(m.todoist, "find_tasks", find_tasks)
    monkeypatch.setattr(m.todoist, "get_task", lambda _id: None)
    assert m.main() == 0
    return json.loads(cache.read_text())


def test_periodic_refresh_drops_the_stale_today_row(tmp_path, monkeypatch):
    m = _load()
    out = _run_refresh(m, tmp_path, monkeypatch, {"1neon": [_row("A", "2027-01-02")]})
    assert [t["id"] for t in out["today"]] == ["C"]
    assert out["1neon"][0]["due"] == "2027-01-02"


def test_periodic_refresh_keeps_the_row_when_the_label_fetch_is_empty(tmp_path, monkeypatch):
    """Rate-limited empty fetch: the guard re-serves the old 1neon bucket, and
    the today row must survive with it."""
    m = _load()
    out = _run_refresh(m, tmp_path, monkeypatch, {})
    assert [t["id"] for t in out["today"]] == ["A", "C"]


def test_full_refresh_applies_the_same_guard():
    """did-fast's writer fetches "today | overdue" itself; it must reconcile
    against the label dues it read before its keep-old fallback."""
    src = (HERE / "did-fast.py").read_text()
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "_refresh_task_queue_inner")
    body = ast.get_source_segment(src, fn)
    fresh = body.index("task_queue_filter.fresh_due(results)")
    keep_old = body.index("fetch empty, keeping")
    drop = body.index("task_queue_filter.drop_moved_on(")
    write = body.index("# Atomic file write")
    assert fresh < keep_old < drop < write
