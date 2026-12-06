"""Shared list order between terminal dtd and the phone (2026-12-05, JM: "lets
keep order state between cli and ios, since i tend to work off the top of the
list"). The server lifts the terminal's tiers (running, started today, agent
claims) itself, and the started tier is shared across hosts through
tools/did/dtd_started.py, so both lists put the same task on top."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("dtd_web_shared_order", HERE / "dtd.py")
dtd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dtd)

sys.path.insert(0, str(HERE.parent / "did"))
import dtd_started  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_skips(tmp_path, monkeypatch):
    """Never read or write the real Syncthing skip folder."""
    monkeypatch.setattr(dtd_started, "SKIP_DIR", tmp_path / "dtd-skipped")


def _row(i, **kw):
    r = {"id": i, "running": False, "agent": False, "groupChild": False}
    r.update(kw)
    return r


def _ids(rows):
    return [r["id"] for r in rows]


def test_tiers_match_terminal_order():
    rows = [_row("a"), _row("b"), _row("c"), _row("d", agent=True), _row("e"),
            _row("f", running=True), _row("g")]
    out = dtd.cli_tiers(rows, started={"b": 100, "e": 200}, claim_ids={"d", "g"}, heads=set())
    # running, started (newest first), working claim, idle claim, rest
    assert _ids(out) == ["f", "e", "b", "d", "g", "a", "c"]


def test_running_beats_started_and_idle_claim():
    rows = [_row("a"), _row("b", running=True)]
    assert _ids(dtd.cli_tiers(rows, {"b": 1}, {"b"}, set())) == ["b", "a"]


def test_group_inputs_follow_a_started_outcome():
    rows = [_row("x"), _row("P", groupParent=True), _row("c1", groupChild=True),
            _row("c2", groupChild=True), _row("y")]
    out = dtd.cli_tiers(rows, {"P": 5}, set(), heads={"P"})
    assert _ids(out) == ["P", "c1", "c2", "x", "y"]


def test_group_inputs_stay_put_when_outcome_does():
    rows = [_row("P", groupParent=True), _row("c1", groupChild=True), _row("c2", groupChild=True)]
    out = dtd.cli_tiers(rows, {"c2": 5}, set(), heads={"P"})
    assert _ids(out) == ["c2", "P", "c1"]


@pytest.fixture
def started_files(tmp_path, monkeypatch):
    local = tmp_path / "state" / "dtd-started"
    shared = tmp_path / "shared"
    monkeypatch.setattr(dtd_started, "LOCAL", local)
    monkeypatch.setattr(dtd_started, "SHARED_DIR", shared)
    return local, shared


def test_started_folds_every_host_in_epoch_order(started_files):
    local, shared = started_files
    day = "2026-12-05"
    local.parent.mkdir(parents=True)
    shared.mkdir()
    local.write_text(f"{day}\tA\t100\n{day}\tB\t300\n2026-12-04\tOLD\t1\n")
    # the phone (Ix) started C, and Straylight's ⌥↓ moved A back after its start
    (shared / "ix-local.tsv").write_text(f"{day}\tC\t400\n")
    (shared / "straylight.tsv").write_text(f"{day}\tA\tx\t150\n")
    assert dtd_started.started_at(day) == {"B": 300, "C": 400}


def test_restart_after_tombstone_counts(started_files):
    local, shared = started_files
    day = "2026-12-05"
    shared.mkdir(parents=True)
    (shared / "h1.tsv").write_text(f"{day}\tA\tx\t150\n")
    (shared / "h2.tsv").write_text(f"{day}\tA\t100\n{day}\tA\t200\n")
    assert dtd_started.started_at(day) == {"A": 200}


def test_record_writes_this_hosts_file_and_prunes_old_days(started_files, monkeypatch):
    local, shared = started_files
    monkeypatch.setenv("DTD_HOSTSLUG", "ix-local")
    today = dtd_started.date.today().isoformat()
    shared.mkdir(parents=True)
    (shared / "ix-local.tsv").write_text("2000-01-01\tOLD\t1\n")
    dtd_started.record("T1", now=500)
    dtd_started.record("T1", tombstone=True, now=600, local=False)
    assert (shared / "ix-local.tsv").read_text() == f"{today}\tT1\t500\n{today}\tT1\tx\t600\n"
    assert local.read_text() == f"{today}\tT1\t500\n"
    assert dtd_started.started_at(today) == {}


def test_phone_start_records_the_started_tier(started_files, monkeypatch):
    local, shared = started_files
    monkeypatch.setenv("DTD_HOSTSLUG", "ix-local")
    monkeypatch.setattr(dtd, "start_timer", lambda raw: {"ok": True, "clean": raw, "project": ""})
    client = dtd.app.test_client()
    r = client.post("/api/start", json={"content": "eat lunch (10) [5]", "id": "T9"})
    assert r.get_json()["ok"]
    assert "\tT9\t" in (shared / "ix-local.tsv").read_text()


def test_build_tasks_puts_started_task_on_top(tmp_path, monkeypatch):
    monkeypatch.setattr(dtd, "CACHE", tmp_path / "task-queue.json")
    monkeypatch.setattr(dtd, "_refresh_cache_if_stale", lambda force=False: None)
    monkeypatch.setattr(dtd, "_completed_ids", lambda: set())
    monkeypatch.setattr(dtd, "_snoozed_ids", lambda: set())
    monkeypatch.setattr(dtd, "_deferred_habit_ids", lambda: set())
    monkeypatch.setattr(dtd, "_running_task", lambda now=None: ("", ""))
    monkeypatch.setattr(dtd, "_started_at", lambda: {"S": 100})
    today = dtd._today().isoformat()
    rows = [{"id": i, "content": c, "due": today, "labels": ["i9"], "priority": 1, "recurring": False}
            for i, c in (("F", "fast (5) [50]"), ("S", "slow (60) [5]"))]
    dtd.CACHE.write_text(json.dumps({"updated": "t", "today": rows}))
    assert [r["id"] for r in dtd.build_tasks()] == ["S", "F"]


def test_same_tier_rows_follow_id_order_like_terminal(tmp_path, monkeypatch):
    """Terminal dtd id-sorts every cache bucket on load; the server must too,
    or habits in one tier come out in Todoist's fetch order (2026-12-05: the
    1neon rows were shuffled between phone and terminal)."""
    monkeypatch.setattr(dtd, "CACHE", tmp_path / "task-queue.json")
    monkeypatch.setattr(dtd, "_refresh_cache_if_stale", lambda force=False: None)
    monkeypatch.setattr(dtd, "_completed_ids", lambda: set())
    monkeypatch.setattr(dtd, "_snoozed_ids", lambda: set())
    monkeypatch.setattr(dtd, "_deferred_habit_ids", lambda: set())
    monkeypatch.setattr(dtd, "_running_task", lambda now=None: ("", ""))
    monkeypatch.setattr(dtd, "_started_at", lambda: {})
    today = dtd._today().isoformat()
    rows = [{"id": i, "content": f"habit {i} (10) [10]", "due": today, "labels": ["1neon", "hcm"],
             "priority": 1, "recurring": True} for i in ("6z", "6b", "6m")]
    dtd.CACHE.write_text(json.dumps({"updated": "t", "1neon": rows, "today": []}))
    assert [r["id"] for r in dtd.build_tasks()] == ["6b", "6m", "6z"]


def test_skipped_rows_sink_below_the_rest_like_terminal():
    """ctrl-k in terminal dtd sends a row to the bottom; the phone must too
    (2026-12-05: "changing the order in one triggers a change in the other")."""
    rows = [_row("a", raw="Alpha (5) [5]"), _row("b", raw="Beta (5) [5]"), _row("c", raw="Gamma [2]")]
    out = dtd.cli_tiers(rows, {}, set(), set(), skipped={"alpha"})
    assert _ids(out) == ["b", "c", "a"]


def test_started_or_claimed_beats_skipped():
    rows = [_row("a", raw="Alpha"), _row("b", raw="Beta"), _row("c", raw="Gamma")]
    out = dtd.cli_tiers(rows, {"a": 1}, {"b"}, set(), skipped={"alpha", "beta", "gamma"})
    assert _ids(out) == ["a", "b", "c"]


def test_skip_shared_across_hosts(monkeypatch):
    monkeypatch.setenv("DTD_HOSTSLUG", "straylight")
    dtd_started.record_skip("  Pay   Rent ")
    monkeypatch.setenv("DTD_HOSTSLUG", "ix-local")
    dtd_started.record_skip("call bank")
    today = dtd_started.date.today().isoformat()
    assert dtd_started.skipped(today) == {"pay rent", "call bank"}
    assert dtd_started.skipped("2000-01-01") == set()
