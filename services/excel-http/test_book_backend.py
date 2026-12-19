"""Book-primary writes (NEON_WRITE_BACKEND=book) and the Excel mirror, built
2026-12-12 and OFF in production. The book is a real lib/neon/book.load()
over a temp seed and a temp SQLite ledger; Excel is a fake that raises if a
request ever reaches it. Nothing here touches Excel or the real ledger."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import pickle
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "..", "lib")))

ROW = 321


def _load_server(tmp_path, monkeypatch, env=None):
    monkeypatch.setenv("NEON_DB", str(tmp_path / "neon.db"))
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    for k in [k for k in sys.modules if k == "neon" or k.startswith("neon.")]:
        del sys.modules[k]
    spec = importlib.util.spec_from_file_location("excel_http_server_bk", os.path.join(HERE, "server.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture()
def bk(tmp_path, monkeypatch):
    m = _load_server(tmp_path, monkeypatch, {"NEON_WRITE_BACKEND": "book"})
    from neon import book, calc
    assert m.BOOK_PRIMARY
    today = dt.date.today()
    d = calc.serial(today)
    cells = {("0分", 2, ROW - 1): d - 1, ("0分", 2, ROW): d, ("0分", 4, ROW): "=SUM(P321:Y321)",
             ("0分", 18, ROW): "='0n'!BK324", ("0n", 3, 324): d, ("0n", 63, 324): 40.0,
             ("1n+", 2, 50): 11.3, ("1n+", 3, 50): 20.0}
    then = dt.datetime.now() - dt.timedelta(hours=1)
    seed = tmp_path / "seed.pickle"
    seed.write_bytes(pickle.dumps({"meta": {"version": book.SEED_VERSION, "src": "t", "src_mtime": then.timestamp(),
                                            "saved": then.isoformat(timespec="seconds")},
                                   "cells": cells, "arrays": {}, "cached": {}}))
    real_load = book.load
    monkeypatch.setattr(m.neon_book, "load", lambda *a, **k: real_load(seed, db_path=tmp_path / "neon.db"))
    m.LEDGER_DIR = str(tmp_path / "jsonl")
    m.CHAIN_INDEX.clear(); m.IDEM_INDEX.clear(); m.APPLIED.clear()

    def no_excel(script):
        raise AssertionError("a book-primary request touched Excel")
    monkeypatch.setattr(m, "osascript", no_excel)
    m.md = f"{today.month}/{today.day}"
    m.tmp = tmp_path
    return m


def jsonl(m):
    d = m.LEDGER_DIR
    out = []
    for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        out += [json.loads(x) for x in open(os.path.join(d, n)) if x.strip()]
    return out


def events(m):
    import sqlite3
    if not (m.tmp / "neon.db").exists():
        return []
    c = sqlite3.connect(str(m.tmp / "neon.db"))
    try:
        return c.execute("SELECT col, after_formula FROM events ORDER BY id").fetchall()
    finally:
        c.close()


def test_defaults_are_off(tmp_path, monkeypatch):
    monkeypatch.delenv("NEON_WRITE_BACKEND", raising=False)
    monkeypatch.delenv("NEON_EXCEL_MIRROR", raising=False)
    m = _load_server(tmp_path, monkeypatch)
    assert (m.BOOK_PRIMARY, m.EXCEL_MIRROR, m.WRITE_SHADOW) == (False, False, None)
    m = _load_server(tmp_path, monkeypatch, {"NEON_WRITE_BACKEND": "shadow"})
    assert not m.BOOK_PRIMARY and m.WRITE_SHADOW is not None


def test_append_goes_to_the_book_and_the_ledger_not_excel(bk):
    r = bk._run_write("/append", {"sheet": "0分", "col": "R", "date": bk.md, "value": "+15", "src": "t"})
    assert r == {"ok": True, "row": ROW, "col": "R", "value": "55.0", "formula": "='0n'!BK324+15", "chain": "new"}
    r = bk._run_write("/append", {"sheet": "0分", "col": "R", "date": bk.md, "value": "+5", "src": "t"})
    assert r["formula"] == "='0n'!BK324+15+5" and r["value"] == "60.0" and r["chain"] == "ok"
    e = jsonl(bk)[-1]
    assert (e["backend"], e["before"], e["after"], e["before_value"]) == ("book", "='0n'!BK324+15",
                                                                          "='0n'!BK324+15+5", "55.0")
    assert [x[1] for x in events(bk)] == ["='0n'!BK324+15", "='0n'!BK324+15+5"]
    assert bk.neon_book.load().value("0分", 4, ROW) == 60.0            # the total moved


def test_write_batch_write_and_week_labels(bk):
    assert bk._run_write("/write", {"sheet": "0分", "col": "P", "row": ROW, "value": "12"})["value"] == "12.0"
    r = bk._run_write("/batch_write", {"sheet": "0分", "date": bk.md, "writes": [
        {"col": "P", "value": 3, "mode": "add"}, {"col": "Q", "value": "=1+1"},
        {"col": "S", "value": "fine", "mode": "text"}, {"col": "T", "value": "+4", "mode": "append"}]})
    assert r["ok"] and [x["formula"] for x in r["results"]] == ["15", "=1+1", "fine", "=4"]
    assert r["results"][0]["before_value"] == "12.0" and r["results"][0]["mode"] == "add"
    assert bk.neon_book.load().value("0分", 4, ROW) == 15 + 2 + 4 + 40
    r = bk._run_write("/batch_write", {"sheet": "1n+", "date": "11.3", "writes": [{"col": "C", "value": "+5",
                                                                                 "mode": "append"}]})
    assert r["row"] == 50 and r["results"][0]["formula"] == "=20+5"
    e = jsonl(bk)[-1]
    assert e["date"] is None and e["week"] == "11.3"
    assert bk._run_write("/write", {"sheet": "0分", "col": "P", "date": "2/30", "value": "1"})["error"] \
        == "date_not_found_or_missing_target"


def test_idem_duplicate_is_read_from_the_book(bk):
    body = {"sheet": "0分", "col": "R", "date": bk.md, "value": "+25", "idem": "k1"}
    first = bk._run_write("/append", dict(body))
    again = bk._run_write("/append", dict(body))
    assert again["dup"] and again["formula"] == first["formula"]
    assert len(events(bk)) == 1


def test_store_order_a_ledger_failure_records_nothing(bk, monkeypatch):
    """The 12-12 critique: the SQLite ledger (what the book replays) goes
    first, in one transaction per request. If it fails, no JSONL line, no
    chain/idem/applied index entry, no event: the request is cleanly retryable."""
    real = bk.neon_ledger.record
    calls = {"n": 0}

    def flaky(entry, conn=None):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("database is locked")
        return real(entry, conn)
    monkeypatch.setattr(bk.neon_ledger, "record", flaky)
    body = {"sheet": "0分", "date": bk.md, "appends": [{"col": "R", "value": "+1", "idem": "a"},
                                                       {"col": "S", "value": "+2"}]}
    with pytest.raises(bk.LedgerDown):
        bk._run_write("/batch", body)
    assert jsonl(bk) == [] and events(bk) == [] and not bk.IDEM_INDEX and not bk.CHAIN_INDEX
    r = bk._run_write("/batch", body)                    # the retry applies both, once
    assert r["ok"] and [x["formula"] for x in r["results"]] == ["='0n'!BK324+1", "=2"]
    assert len(events(bk)) == 2 and len(jsonl(bk)) == 2


def test_queue_keeps_a_ledger_failure_pending_and_drains_it(bk, monkeypatch):
    bk.QUEUE_ENABLED = True
    bk.INTENTS = bk.intents_store.Intents(str(bk.tmp / "intents.jsonl"))
    real = bk.neon_ledger.record
    state = {"down": True}

    def gate(entry, conn=None):
        if state["down"]:
            raise RuntimeError("disk I/O error")
        return real(entry, conn)
    monkeypatch.setattr(bk.neon_ledger, "record", gate)
    status, res = bk.queued_write("/append", {"sheet": "0分", "col": "R", "date": bk.md, "value": "+9", "rid": "x"})
    assert status == 503 and res["queued"] and res["error"] == "ledger_error"
    assert bk.INTENTS.stats()["pending"] == 1
    state["down"] = False
    assert bk.drain_locked() == 1
    assert bk.INTENTS.stats()["pending"] == 0 and [x[1] for x in events(bk)] == ["='0n'!BK324+9"]
    assert jsonl(bk)[-1]["intent"]


def test_ack_reads_the_book(bk):
    bk._run_write("/write", {"sheet": "0分", "col": "P", "row": ROW, "value": "7"})
    r = bk._run_write("/ack", {"sheet": "0分", "col": "P", "row": ROW, "note": "checked"})
    assert r["ok"] and r["formula"] == "7" and r["value"] == "7.0"
    assert bk._run_write("/ack", {"sheet": "0分", "col": "P", "row": ROW})["error"] == "ack_requires_note"


def _kinds(m):
    return [(e["kind"], e["col"]) for e in jsonl(m) if e["kind"] in ("baseline", "snapshot", "reconcile")]


def test_reconcile_gives_the_day_its_baseline_from_the_book(bk):
    """2026-12-12: /reconcile answered `book_primary`, so no day after the
    flip would have had a baseline: ledger.has_baseline false → no G:O
    freeze, no ledger value for the readers. It reads the book now (the
    fixture's osascript raises if Excel is touched)."""
    from neon import ledger
    iso = dt.date.today().isoformat()
    assert not ledger.has_baseline(iso)
    r = bk._run_write("/reconcile", {"sheet": "0分", "date": bk.md, "cols": ["D", "R", "P"], "snapshot": True})
    assert r["ok"] and r["row"] == ROW and "mismatch" not in r
    assert [(c["col"], c["kind"]) for c in r["changes"]] == [("D", "baseline"), ("R", "baseline"), ("P", "baseline")]
    by = {e["col"]: e for e in jsonl(bk)}
    assert by["R"]["after"] == "='0n'!BK324" and by["R"]["after_value"] == "40.0"
    assert by["R"]["backend"] == "book" and by["R"]["src"] == "baseline" and by["R"]["before"] is None
    assert ledger.has_baseline(iso)
    # a second run journals nothing: every cell is known and nothing moved
    r = bk._run_write("/reconcile", {"sheet": "0分", "date": bk.md, "cols": ["D", "R", "P"], "snapshot": True})
    assert r["ok"] and r["changes"] == []
    assert len(_kinds(bk)) == 3


def test_reconcile_snapshots_a_value_that_moved_under_the_same_formula(bk):
    req = {"sheet": "0分", "date": bk.md, "cols": ["D", "R"], "snapshot": True}
    bk._run_write("/reconcile", req)
    bk._run_write("/write", {"sheet": "0n", "col": "BK", "row": 324, "value": "55"})
    assert bk._run_write("/reconcile", {**req, "snapshot": False})["changes"] == []     # formulas only
    r = bk._run_write("/reconcile", req)
    assert r["changes"] == [{"col": "D", "kind": "snapshot", "before_value": "40.0", "after_value": "55.0"},
                            {"col": "R", "kind": "snapshot", "before_value": "40.0", "after_value": "55.0"}]
    snap = [e for e in jsonl(bk) if e["kind"] == "snapshot"][-1]
    assert snap["before"] == snap["after"] == "='0n'!BK324" and snap["backend"] == "book"
    # row-addressed (0n row 2, 1n+ row 5) works the same way
    r = bk._run_write("/reconcile", {"sheet": "1n+", "row": 50, "cols": ["C"], "snapshot": True})
    assert r["ok"] and r["changes"][0]["kind"] == "baseline"


def test_reconcile_never_journals_a_book_that_differs_from_the_chain(bk, monkeypatch):
    """Nothing but the daemon writes the book, so a difference is not an
    outside edit (it used to become a `reconcile` line, which JM Dash scores
    as hand-typed points): report and alert, journal nothing."""
    alerts = []
    monkeypatch.setattr(bk, "alert", lambda reason, detail: alerts.append((reason, detail)))
    bk._run_write("/write", {"sheet": "0分", "col": "P", "row": ROW, "value": "7"})
    # the chain's newest line for the cell says something the book does not hold
    bk.journal({"ts": "2026-12-12T00:00:00", "kind": "ack", "sheet": "0分", "col": "P", "row": ROW,
                "date": None, "after": "=1+1", "after_value": "2.0"})
    n = len(jsonl(bk))
    r = bk._run_write("/reconcile", {"sheet": "0分", "date": bk.md, "cols": ["P"], "snapshot": True})
    assert r["ok"] and r["changes"] == []
    assert r["mismatch"] == [{"col": "P", "ledger": "=1+1", "book": "7"}]
    assert len(jsonl(bk)) == n and "reconcile" not in [e["kind"] for e in jsonl(bk)]
    assert alerts and alerts[0][0] == "reconcile_mismatch"
    assert bk._run_write("/reconcile", {"sheet": "0分", "cols": ["P"], "date": "1/1/99"})["error"] == \
        "date_not_found_or_missing_target"
    assert bk._run_write("/reconcile", {"sheet": "0分", "date": bk.md})["error"] == "missing_sheet_or_cols"


# ── mirror ───────────────────────────────────────────────────────────────────

def test_mirror_copies_book_writes_from_its_position_and_stops_on_failure(bk, monkeypatch):
    bk.MIRROR_POS = str(bk.tmp / "mirror.json")
    bk._run_write("/append", {"sheet": "0分", "col": "R", "date": bk.md, "value": "+1"})   # before the mirror existed
    sent = []
    fail = {"on": False}

    def fake(script):
        if fail["on"]:
            return 1, "", "Microsoft Excel got an error (-1712)"
        sent.append(script)
        return 0, "", ""
    monkeypatch.setattr(bk, "osascript", fake)
    assert bk.mirror_pass() == 0                          # first start: history is not replayed
    monkeypatch.setattr(bk, "osascript", lambda s: (_ for _ in ()).throw(AssertionError("no Excel")))
    bk._run_write("/append", {"sheet": "0分", "col": "R", "date": bk.md, "value": "+2"})
    bk._run_write("/write", {"sheet": "0分", "col": "S", "row": ROW, "value": 'say "hi"'})
    bk.journal({"ts": "2026-12-12T07:00:00", "kind": "baseline", "sheet": "0分", "col": "Z", "row": 1, "after": "x"})
    monkeypatch.setattr(bk, "osascript", fake)
    fail["on"] = True
    assert bk.mirror_pass() == 0 and bk.MIRROR_STATE["behind"] == 2
    fail["on"] = False
    assert bk.mirror_pass() == 2
    assert 'set formula of theCell to "=\'0n\'!BK324+1+2"' in sent[0] and 'cell ("R321")' in sent[0]
    assert 'set value of theCell to "say \\"hi\\""' in sent[1]
    assert bk.mirror_pass() == 0 and len(sent) == 2        # idempotent position: nothing twice


def test_a_lost_jsonl_line_does_not_replay_the_write(bk, monkeypatch):
    """Review 12-12: SQLite committed, the JSONL line lost (journal() swallows
    it, or the daemon died between the two). APPLIED comes from the ledger
    too, so the queue's replay of that intent is a no-op."""
    bk.QUEUE_ENABLED = True
    bk.INTENTS = bk.intents_store.Intents(str(bk.tmp / "intents.jsonl"))
    real_journal = bk.journal
    monkeypatch.setattr(bk, "journal", lambda e: None)          # the line never lands (crash after the commit)
    status, res = bk.queued_write("/append", {"sheet": "0分", "col": "R", "date": bk.md, "value": "+3", "rid": "r1"})
    assert status == 200, res
    assert [x[1] for x in events(bk)] == ["='0n'!BK324+3"]
    iid = res.get("intent") or next(iter(bk.INTENTS._items))
    # the daemon restarts: indexes from JSONL (empty) and then from the ledger
    monkeypatch.setattr(bk, "journal", real_journal)
    bk.APPLIED.clear()
    bk.seed_chain_index()
    assert bk.seed_applied_from_ledger() == 1 and (iid, 0) in bk.APPLIED
    again = bk.book_append({"sheet": "0分", "col": "R", "date": bk.md, "value": "+3", "_intent": iid, "_item": 0})
    assert again.get("skipped") == "applied" and len(events(bk)) == 1


def test_observe_is_not_journaled_while_the_book_is_primary(bk, monkeypatch):
    bk.OBSERVE_IGNORED = str(bk.tmp / "ignored.jsonl")
    seen = []
    monkeypatch.setattr(bk, "alert", lambda r, d: seen.append(r))
    r = bk.do_observe({"sheet": "0分", "ts": "2026-12-12T08:00:00",
                       "cells": [{"row": ROW, "col": "R", "formula": "=7", "value": "7"}]})
    assert r["ignored"] == "book_primary" and jsonl(bk) == [] and events(bk) == []
    assert seen == ["observe_ignored"] and (bk.tmp / "ignored.jsonl").read_text().strip()
    assert bk.do_observe({"ping": True})["ping"]


def test_same_column_twice_in_one_batch_chains_and_dedupes(bk):
    r = bk._run_write("/batch", {"sheet": "0分", "date": bk.md, "appends": [
        {"col": "S", "value": "+1", "idem": "k"}, {"col": "S", "value": "+2"}, {"col": "S", "value": "+1", "idem": "k"}]})
    assert [x.get("chain") for x in r["results"]] == ["new", "ok", "ok"] and r["results"][2]["dup"]
    assert r["results"][1]["formula"] == "=1+2" and len(events(bk)) == 2


def test_a_failed_batch_leaves_no_index_behind(bk, monkeypatch):
    monkeypatch.setattr(bk.neon_ledger, "record", lambda e, c=None: (_ for _ in ()).throw(RuntimeError("locked")))
    with pytest.raises(bk.LedgerDown):
        bk._run_write("/batch_write", {"sheet": "0分", "date": bk.md, "writes": [{"col": "P", "value": 1},
                                                                               {"col": "Q", "value": 2}]})
    assert not bk.CHAIN_INDEX and not bk.IDEM_INDEX and not bk.APPLIED


def test_a_book_write_does_not_wait_behind_a_hung_excel_mirror(bk):
    """2026-12-14: Excel hung on AppleEvents; the mirror held the lock book
    writes take through its osascript timeouts, and `/out 10` came back
    "queued, Excel is not answering" although the write needs no Excel."""
    import threading
    bk.QUEUE_ENABLED = True
    bk.INTENTS = bk.intents_store.Intents(str(bk.tmp / "intents.jsonl"))
    assert bk.side_lock() is not bk.EXCEL_LOCK
    out = {}

    def write():
        out["r"] = bk.queued_write("/append", {"sheet": "0分", "col": "R", "date": bk.md,
                                              "value": "+4", "rid": "hung"})
    with bk.side_lock():                       # the mirror, stuck in osascript
        t = threading.Thread(target=write, daemon=True)
        t.start()
        t.join(5)
        assert not t.is_alive(), "the book write waited on the mirror's lock"
    assert out["r"][0] == 200 and out["r"][1]["ok"]


# ── 1.19.0 (2026-12-19): v12.2 retired, the daemon never touches Excel ──────
def test_retired_means_book_for_reads_and_writes_and_no_mirror(tmp_path, monkeypatch):
    book_all = {"NEON_WRITE_BACKEND": "book", "NEON_READ_BACKEND": "book"}
    assert _load_server(tmp_path, monkeypatch, book_all).EXCEL_RETIRED
    assert not _load_server(tmp_path, monkeypatch, {**book_all, "NEON_EXCEL_MIRROR": "1"}).EXCEL_RETIRED
    assert not _load_server(tmp_path, monkeypatch, {**book_all, "NEON_EXCEL_FALLBACK": "1"}).EXCEL_RETIRED
    assert not _load_server(tmp_path, monkeypatch, {"NEON_WRITE_BACKEND": "book"}).EXCEL_RETIRED


def test_a_read_that_asks_for_excel_is_told_it_is_gone(bk):
    out = bk._book_only_read("/read", {"sheet": "0分", "col": "R", "date": bk.md, "source": "excel"})
    assert out == {"ok": False, "error": "excel_retired", "detail": out["detail"]}


def test_a_read_the_book_declines_gets_the_books_own_error_not_excel(bk):
    out = bk._book_only_read("/read", {"sheet": "0分", "col": "R", "date": "1/1/1999"})
    assert out["ok"] is False and out.get("backend") == "book" and out.get("error")
    out = bk._book_only_read("/read", {"sheet": "nope", "col": "A", "row": 1})
    assert out["ok"] is False and out.get("error")
