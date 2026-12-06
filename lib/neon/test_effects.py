"""lib/neon/effects.py: each write's change to 0分, from seed + reverted log."""
from __future__ import annotations

import datetime as dt
import json
import pickle

import pytest

from neon import calc, effects
from neon.calc import col_index as ci

D = calc.serial(dt.date(2026, 11, 22))


def _seed(tmp_path, cells):
    meta = {"version": 1, "src": "x", "saved": "2026-11-22T12:00:00",
            "src_mtime": dt.datetime(2026, 11, 22, 12, 0, 0).timestamp(), "cells": len(cells), "formulas": 0}
    p = tmp_path / "seed.pickle"
    p.write_bytes(pickle.dumps({"meta": meta, "cells": cells, "arrays": {}, "cached": {}}))
    return p


def _log(tmp_path, entries):
    d = tmp_path / "ledger"
    d.mkdir(exist_ok=True)
    (d / "2026-11.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))
    return d


@pytest.fixture()
def world(tmp_path):
    # Seed = the save at 12:00, after both 0n marks and the 0分 append.
    cells = {("0分", ci("B"), 5): D, ("0分", ci("R"), 5): "='0n'!E9+3",
             ("0分", ci("T"), 5): "=IF('0n'!F9=1,20,0)",
             ("0n", ci("C"), 9): D, ("0n", ci("D"), 2): 7.0, ("0n", ci("E"), 9): "=D9*D$2",
             ("0n", ci("D"), 9): 1.0, ("0n", ci("F"), 9): 1.0}
    entries = [
        {"ts": "2026-11-22T08:00:00", "kind": "write", "sheet": "0n", "col": "D", "row": 9, "before": None,
         "after": "1", "via": "did-fast", "host": "ix", "task": "T1"},
        {"ts": "2026-11-22T08:00:05", "kind": "baseline", "sheet": "0n", "col": "F", "row": 9, "after": ""},
        {"ts": "2026-11-22T09:00:00", "kind": "append", "sheet": "0分", "col": "R", "row": 5,
         "before": "='0n'!E9", "after": "='0n'!E9+3", "via": "did-fast"},
        {"ts": "2026-11-22T10:00:00", "kind": "write", "sheet": "0n", "col": "F", "row": 9, "before": None,
         "after": "1", "via": "janus-mobile"},
        {"ts": "2026-11-22T13:00:00", "kind": "write", "sheet": "0n", "col": "D", "row": 9, "before": "1",
         "after": "", "via": "did-fast"},                  # after the seed: an undo
    ]
    return tmp_path, _seed(tmp_path, cells), _log(tmp_path, entries)


def test_build_reverts_to_the_start_and_replays_each_write(world):
    tmp, seed, log = world
    s = effects.build(since="2026-11-22", db_path=tmp / "n.db", seed_path=seed, ledger_dir=log)
    assert s["ok"] and s["new"] == 4 and s["drift"] == 0
    rows = effects.load_effects("2026-11-22", "2026-11-22", tmp / "n.db")
    # 08:00 habit mark: weight 7 via '0n'!E9; 09:00 the append's own delta;
    # 10:00 the IF switches on; 13:00 (after the seed) the mark undone.
    got = sorted((r["ts"][11:16], r["cell_col"], r["delta"], r["direct"]) for r in rows)
    assert got == [("08:00", "R", 7.0, 0), ("09:00", "R", 3.0, 1), ("10:00", "T", 20.0, 0),
                   ("13:00", "R", -7.0, 0)]
    first = [r for r in rows if r["ts"].endswith("08:00:00")][0]
    assert (first["task"], first["host"], first["via"], first["day"]) == ("T1", "ix", "did-fast", "2026-11-22")


def test_build_is_incremental_and_idempotent(world):
    tmp, seed, log = world
    effects.build(since="2026-11-22", db_path=tmp / "n.db", seed_path=seed, ledger_dir=log)
    again = effects.build(since="2026-11-22", db_path=tmp / "n.db", seed_path=seed, ledger_dir=log)
    assert again["new"] == 0
    with open(log / "2026-11.jsonl", "a") as f:
        f.write(json.dumps({"ts": "2026-11-22T14:00:00", "kind": "write", "sheet": "0n", "col": "D", "row": 9,
                            "before": None, "after": "1", "via": "dtd-web"}) + "\n")
    s = effects.build(since="2026-11-22", db_path=tmp / "n.db", seed_path=seed, ledger_dir=log)
    assert s["new"] == 1 and s["effects"] == 1
    rows = effects.load_effects("2026-11-22", "2026-11-22", tmp / "n.db")
    assert len(rows) == 5 and rows[-1]["via"] == "dtd-web" and rows[-1]["delta"] == 7.0
    assert effects.build(since="2026-11-22", db_path=tmp / "n.db", seed_path=seed, ledger_dir=log,
                         rebuild=True)["new"] == 5
    assert len(effects.load_effects("2026-11-22", "2026-11-22", tmp / "n.db")) == 5


def test_a_before_the_log_never_saw_is_drift_not_the_writes(world):
    tmp, seed, log = world
    with open(log / "2026-11.jsonl", "a") as f:       # D9 hand-set to 2 at some point, then written 1
        f.write(json.dumps({"ts": "2026-11-22T15:00:00", "kind": "write", "sheet": "0n", "col": "D", "row": 9,
                            "before": "2", "after": "1", "via": "did-fast"}) + "\n")
    s = effects.build(since="2026-11-22", db_path=tmp / "n.db", seed_path=seed, ledger_dir=log)
    assert s["drift"] == 1
    late = [r for r in effects.load_effects("2026-11-22", "2026-11-22", tmp / "n.db") if r["ts"] > "2026-11-22T14"]
    assert sorted((r["kind"], r["delta"]) for r in late) == [("drift", 14.0), ("write", -7.0)]


def test_no_store_reads_empty(tmp_path):
    assert effects.load_effects("2026-11-01", "2026-11-30", tmp_path / "none.db") == []
