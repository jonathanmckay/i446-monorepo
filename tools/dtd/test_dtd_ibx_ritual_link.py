#!/usr/bin/env python3
"""😈 -1ibx on the phone says where the unread is (JM 2026-12-17: "-1ibx
should tell me where it is"). /api/tasks rows carry the per-inbox `badge`
and, new, `link` / `linkName`: the busiest inbox, the same pick as terminal
dtd's ctrl-l (inbox_counts.ritual_link). A plain task that only names
"-1ibx" in its title gets neither. Reads no real inbox snapshot and writes
nothing outside tmp_path.
"""
import datetime as dt
import importlib.util
import json
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location("dtd_ibxlink", Path(__file__).parent / "dtd.py")
dtd = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(dtd)

TODAY = dt.date.today().isoformat()
BADGES = {
    "ibx m5x2": {"count": 1, "ok": True},
    "ibx s897": {"count": 0, "ok": True},
    "slack m5x2": {"count": 0, "ok": True},
    "slack i9": {"count": 2, "ok": True},
    "ibx i9": {"count": 3, "ok": True},
}


def _rows(tmp_path, monkeypatch, badges):
    cache = {"updated": dt.datetime.now().isoformat(), "today": [
        {"id": "R1", "content": "😈 -1ibx", "due": TODAY, "recurring": False, "labels": ["-1neon"]},
        {"id": "T1", "content": "dtd ios: -1ibx card shows unread (15) [2]", "due": TODAY,
         "recurring": False, "labels": ["i447"]},
        {"id": "H1", "content": "ibx i9 (4) [20]", "due": TODAY, "recurring": True, "labels": ["i9"]},
    ]}
    cf = tmp_path / "task-queue.json"
    cf.write_text(json.dumps(cache))
    monkeypatch.setattr(dtd, "CACHE", cf)
    monkeypatch.setattr(dtd, "DONE_FILE", tmp_path / "completed-today.json")
    monkeypatch.setattr(dtd, "SNOOZE_FILE", tmp_path / "dtd-block-snooze.json")
    monkeypatch.setattr(dtd, "DEFERRED_DIR", tmp_path)
    monkeypatch.setattr(dtd, "MIRROR_DIR", tmp_path / "z_ibx")
    monkeypatch.setattr(dtd, "_refresh_cache_if_stale", lambda force=False: None)
    monkeypatch.setattr(dtd._inbox_counts, "read_badges", lambda **kw: badges)
    monkeypatch.setattr(dtd._tf, "state", lambda: None)   # no project focus hiding rows
    return {t["id"]: t for t in dtd.build_tasks()}


def test_ritual_card_carries_badge_and_busiest_link(tmp_path, monkeypatch):
    rows = _rows(tmp_path, monkeypatch, BADGES)
    r = rows["R1"]
    assert r["badge"] == "em:1 e个:0 m:? sm:0 si:2"
    assert r["link"] == "slack://open" and r["linkName"] == "si"


def test_inbox_zero_has_no_link_and_does_not_crash(tmp_path, monkeypatch):
    zero = {k: {"count": 0, "ok": True} for k in BADGES}
    r = _rows(tmp_path, monkeypatch, zero)["R1"]
    assert r["link"] == "" and r["linkName"] == ""
    assert r["badge"].startswith("em:0")


def test_no_snapshot_means_no_badge_and_no_link(tmp_path, monkeypatch):
    r = _rows(tmp_path, monkeypatch, {})["R1"]
    assert (r["badge"], r["link"], r["linkName"]) == ("", "", "")


def test_plain_task_naming_the_card_gets_neither(tmp_path, monkeypatch):
    rows = _rows(tmp_path, monkeypatch, BADGES)
    t = rows["T1"]
    assert (t["badge"], t["link"]) == ("", "")
    assert rows["H1"]["badge"] == "✉3", "an inbox habit keeps its envelope count"
    assert rows["H1"]["link"] == ""


def test_lifted_marks_started_and_claimed_rows_only():
    rows = [{"id": i, "raw": i} for i in ("run", "st", "cl", "n")]
    rows[0]["running"] = True
    out = dtd.cli_tiers(rows, {"st": 5.0}, {"cl"}, set())
    assert {r["id"]: r["lifted"] for r in out} == {"run": False, "st": True, "cl": True, "n": False}
