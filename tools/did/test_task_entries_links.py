"""Call sites that persist the task <-> Toggl entry link (lib/task_entries,
2026-12-06): agent_claims.link_timer, an entry-credit taken by an entry,
dtd web's start, and the backfill script."""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
LIB = HERE.parents[1] / "lib"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(LIB))
import agent_claims as ac  # noqa: E402
import entry_points  # noqa: E402
import task_entries  # noqa: E402

TID = "6ghxxj7hhCWQgvqc"


@pytest.fixture
def ev(tmp_path, monkeypatch):
    d = tmp_path / "events"
    monkeypatch.setenv("TASK_ENTRIES_DIR", str(d))
    monkeypatch.setenv("ENTRY_POINTS_DIR", str(d))
    monkeypatch.setattr(task_entries, "_seen", set())
    monkeypatch.setattr(task_entries, "_cache", {"key": None, "rows": []})
    return d


def test_link_timer_outlives_its_sidecar(ev, tmp_path):
    claims = tmp_path / "claims"
    assert ac.link_timer(TID, 111, "2026-12-06", "0l", claims)
    assert ac.link_timer("6ghxxjGgqpmq6MPc", 222, "2026-12-06", "0t", claims)
    assert not (claims / f"{TID}.timer").exists()      # the sidecar is gone...
    assert task_entries.entries_for(TID) == ["111"]      # ...the link is not
    assert task_entries.task_for(222) == "6ghxxjGgqpmq6MPc"


def test_rejected_link_records_nothing(ev, tmp_path):
    assert not ac.link_timer("short", 111, root=tmp_path / "claims")
    assert task_entries.load() == []


def test_claimed_credit_links_its_task(ev, monkeypatch):
    monkeypatch.setattr(entry_points, "_credit_cache", {"key": None, "credits": {}})
    day = dt.date.today()
    entry_points.record_credit(f"{TID}@{day.isoformat()}", ["1 i447"], 25, day, day, "t")
    assert entry_points.claim(777, "1 i447 (20) [25]", day) == 25
    assert task_entries.task_for(777) == TID


def test_dtd_web_start_passes_the_task(monkeypatch):
    sys.path.insert(0, str(HERE.parent / "dtd"))
    import dtd
    calls = []

    class P:
        returncode, stdout, stderr = 0, "", ""
    monkeypatch.setattr(dtd.subprocess, "run", lambda args, **kw: calls.append((args, kw)) or P())
    dtd.start_timer("😈 -1g (15) [15]", TID)
    start = next(a for a, _ in calls if "start" in a)
    assert start[-2:] == ["--task", TID]
    calls.clear()
    dtd.start_timer("😈 -1g (15) [15]", "T9")      # not a Todoist id: no link
    assert "--task" not in next(a for a, _ in calls if "start" in a)
    calls.clear()
    dtd.complete("notes (3) [8]", TID)
    (_, kw), = calls
    assert kw["env"]["JMSOURCE_TASK"] == TID


def test_backfill_dry_run_counts_and_skips_known(ev, tmp_path):
    ev.mkdir(parents=True)
    (ev / "entry-credits.ix.jsonl").write_text(
        json.dumps({"ts": 1764000000.0, "kind": "link", "credit": f"{TID}@2026-12-01",
                    "id": "9", "day": "2026-12-01"}) + "\n")
    (ev / "entry-points.ix.jsonl").write_text(
        json.dumps({"ts": "2026-12-01T10:00:00", "day": "2026-12-01", "id": "10",
                    "pts": 3, "src": f"split {TID}@1764000000"}) + "\n"
        + json.dumps({"ts": "2026-12-01T10:00:00", "day": "2026-12-01", "id": "11",
                      "pts": 3, "src": "did-fast"}) + "\n")
    claims = tmp_path / "claims"
    claims.mkdir()
    (claims / "6hC7WHcWpFpxFjrc.timer").write_text(json.dumps({"entry_id": 12, "started_at": 1764000000}))
    import importlib.util
    spec = importlib.util.spec_from_file_location("bte", HERE / "backfill_task_entries.py")
    bte = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bte)
    new, counts = bte.plan(ev, claims)
    assert {(r["task"], r["entry"]) for r in new} == {(TID, "9"), (TID, "10"), ("6hC7WHcWpFpxFjrc", "12")}
    assert all(r["ts"].endswith("+00:00") for r in new)
    task_entries.record(TID, 9, "x")
    new, counts = bte.plan(ev, claims)
    assert counts["entry-credits"] == {"found": 1, "new": 0}
    assert bte.apply(new, ev) == 2
    assert len(task_entries.entries_for(TID)) == 2
