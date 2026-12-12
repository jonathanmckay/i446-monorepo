"""tools/neon-ledger/backport.py: JM's v14 edits back into the book
(write backend, 2026-12-12). Temp workbook, temp seed, temp ledger; the
daemon is a fake. Nothing touches Excel, the real seed or the real ledger."""
from __future__ import annotations

import datetime as dt
import importlib.util
import os
import sys
from pathlib import Path

import openpyxl
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from neon import book, ledger  # noqa: E402


def _mod(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


ex = _mod("export_xlsx")
bp = _mod("backport")
SAVED = dt.datetime(2026, 11, 22, 7, 50, 45)


def _w(dbp, ts, col, row, after):
    db = ledger.connect(dbp)
    ledger.record({"ts": ts, "kind": "write", "sheet": "0分", "col": col, "row": row, "date": "11/22",
                   "value": after, "before": "", "after": after, "after_value": "", "before_value": "",
                   "src": "t", "chain": "ok"}, db)
    db.commit()
    db.close()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "0分"
    ws["B6"], ws["P6"], ws["Q6"], ws["R6"], ws["D6"] = dt.datetime(2026, 11, 22), 13, 4, 7, "=SUM(P6:R6)"
    src = tmp_path / "Neon分v12.2.xlsx"
    wb.save(src)
    os.utime(src, (SAVED.timestamp(), SAVED.timestamp()))
    dbp = tmp_path / "neon.db"
    _w(dbp, "2026-11-22T09:00:00", "P", 6, "=13+20")
    seed = tmp_path / "seed.pickle"
    book.seed(src, seed)
    real_load = book.load
    monkeypatch.setattr(book, "load", lambda *a, **k: real_load(seed, db_path=dbp))
    monkeypatch.setattr(book, "PRIMARY_MARKER", tmp_path / "book-primary")
    monkeypatch.setattr(ex, "LOG", tmp_path / "export.jsonl")
    monkeypatch.setattr(bp, "LOG", tmp_path / "backport.jsonl")
    out, base = tmp_path / "Neon分v14-export.xlsx", tmp_path / "base.pickle"
    res = ex.export(src, out, db_path=dbp, base_path=base)
    assert res["published"] and res["base"]["max_event_id"] == 1, res
    return {"tmp": tmp_path, "src": src, "out": out, "base": base, "db": dbp, "seed": seed}


def _edit(path, **cells):
    wb = openpyxl.load_workbook(path)
    for k, v in cells.items():
        wb["0分"][k] = v
    wb.save(path)
    st = path.stat().st_mtime + 10
    os.utime(path, (st, st))


def test_clean_edits_apply_conflicts_are_kept_and_the_export_waits(env):
    _edit(env["out"], Q6=9, R6=8, A9="a note", D6="=SUM(P6:R6)")
    _w(env["db"], "2026-11-22T10:00:00", "R", 6, "=7+1")     # the book moved R6 while the file was open
    res, d, _ = bp.cmd_diff(env["out"], env["base"], env["db"])
    v = {e["cell"]: e["verdict"] for e in d["edits"]}
    assert v == {"0分!Q6": "clean", "0分!R6": "conflict", "0分!A9": "clean"}, v
    assert res["file_edited"] and not res["structural"]
    # a file the export would now overwrite: refused once the book is primary
    (env["tmp"] / "book-primary").touch()
    again = ex.export(env["src"], env["out"], db_path=env["db"], base_path=env["base"])
    assert not again["published"] and again["edited"]
    sent = []
    res = bp.cmd_apply(env["out"], env["base"], env["db"], post=lambda p, b: sent.append((p, b)) or {"ok": True})
    assert res["applied"] == 2 and not res.get("released")      # the conflict keeps the file
    bodies = {b.get("col") or b["writes"][0]["col"]: (p, b) for p, b in sent}
    assert bodies["Q"][0] == "/write" and bodies["Q"][1]["value"] == "9" and bodies["Q"][1]["row"] == 6
    assert bodies["A"][0] == "/batch_write" and bodies["A"][1]["writes"][0] == {"col": "A", "value": "a note",
                                                                                "mode": "text"}
    assert all(b["via"] == "excel-v14" and b["source"] == "3p-app" and b["rid"] for _, b in sent)
    bp.release(env["base"], env["out"])
    assert ex.export(env["src"], env["out"], db_path=env["db"], base_path=env["base"])["published"]


def test_no_conflicts_releases_the_file(env):
    _edit(env["out"], Q6=5)
    res = bp.cmd_apply(env["out"], env["base"], env["db"], post=lambda p, b: {"ok": True})
    assert res["applied"] == 1 and res["released"]
    assert not ex.edited_since_export(env["out"], env["base"])


def test_structural_edits_refuse_apply_and_reseed_needs_a_quiet_journal(env, monkeypatch):
    wb = openpyxl.load_workbook(env["out"])
    wb.create_sheet("2027")["A1"] = "new year"
    wb.save(env["out"])
    res = bp.cmd_apply(env["out"], env["base"], env["db"], post=lambda p, b: pytest.fail("must not write"))
    assert "structural" in res["error"]
    _w(env["db"], "2026-11-22T11:00:00", "Q", 6, "=4+1")
    r = bp.cmd_reseed(env["out"], env["base"], env["db"], seed_path=env["tmp"] / "new-seed.pickle")
    assert "journaled since the export" in r["error"]
    assert not (env["tmp"] / "new-seed.pickle").exists()


def test_reseed_with_a_quiet_journal(env):
    wb = openpyxl.load_workbook(env["out"])
    wb["0分"].insert_rows(3)
    wb.save(env["out"])
    r = bp.cmd_reseed(env["out"], env["base"], env["db"], seed_path=env["tmp"] / "new-seed.pickle")
    assert "error" not in r and r["cells"] > 0
    assert book.read_seed(env["tmp"] / "new-seed.pickle")["cells"]


def test_requests_for_numbers_formulas_and_clears():
    assert bp.request_for(("0分", 16, 6), 12.0, "r")[1]["value"] == "12"
    assert bp.request_for(("0分", 16, 6), "=1+2", "r")[1]["value"] == "=1+2"
    assert bp.request_for(("0分", 16, 6), None, "r")[1]["value"] == ""


def test_a_file_kept_open_across_a_later_export_diffs_against_its_own_base(env, tmp_path):
    """Review 12-12: JM opens v14, the next block's export publishes a new
    one (base N+1), then Excel saves his copy. Against base N+1 every cell
    journaled in between would look like his edit and be reverted."""
    import shutil
    held = tmp_path / "held.xlsx"
    shutil.copy2(env["out"], held)                               # what Excel has open
    _w(env["db"], "2026-11-22T12:00:00", "Q", 6, "=4+100")       # a write between the exports
    import time
    time.sleep(1.1)                                              # a distinct export id
    res = ex.export(env["src"], env["out"], db_path=env["db"], base_path=env["base"])
    assert res["published"]
    shutil.copy2(held, env["out"])                               # Excel saves the stale copy over it
    _edit(env["out"], R6=70)
    res, d, base = bp.cmd_diff(env["out"], env["base"], env["db"])
    v = {e["cell"]: e["verdict"] for e in d["edits"]}
    assert v == {"0分!R6": "clean"}, v                           # Q6 is not his, and not reverted
    assert base["max_event_id"] == 1


def test_a_file_without_an_export_id_is_refused(env):
    wb = openpyxl.load_workbook(env["out"])
    wb.properties.keywords = None
    wb.properties.identifier = None
    wb.save(env["out"])
    with pytest.raises(SystemExit):
        bp.cmd_diff(env["out"], env["base"], env["db"])


def test_reseed_replays_only_writes_after_the_export(env):
    wb = openpyxl.load_workbook(env["out"])
    wb["0分"].insert_rows(3)                                      # P6's write now sits on row 7
    wb.save(env["out"])
    r = bp.cmd_reseed(env["out"], env["base"], env["db"], seed_path=env["tmp"] / "new-seed.pickle")
    assert "error" not in r
    real = book.read_seed(env["tmp"] / "new-seed.pickle")
    from neon import calc
    b = calc.Book(dict(real["cells"]))
    # the pre-export write (P6 "=13+20") is NOT replayed onto the shifted row 6
    since = dt.datetime.fromtimestamp(real["meta"]["src_mtime"] - book.MARGIN_S).isoformat(timespec="seconds")
    assert since >= "2026-11-22T09:00:00"
    assert b.content("0分", 16, 7) in ("=13+20", 33)


def test_the_export_does_not_replace_a_file_open_in_excel(env):
    (env["tmp"] / "book-primary").touch()
    (env["tmp"] / "~$Neon分v14-export.xlsx").write_text("owner")
    res = ex.export(env["src"], env["out"], db_path=env["db"], base_path=env["base"])
    assert not res["published"] and res["open"]


# ── auto (2026-12-12) ────────────────────────────────────────────────────────

def _auto(env, **kw):
    cards = []
    kw.setdefault("post", lambda p, b: {"ok": True})
    kw.setdefault("now", env["out"].stat().st_mtime + bp.SETTLE_S + 1)
    res = bp.cmd_auto(env["out"], env["base"], env["db"], create=lambda c, **k: cards.append((c, k)),
                      marker=env["tmp"] / "book-primary", state_path=env["tmp"] / "auto.json", **kw)
    return res, cards


def test_auto_waits_until_the_book_is_primary_and_the_save_settles(env):
    _edit(env["out"], Q6=5)
    res, cards = _auto(env)
    assert "not primary" in res["skip"] and not cards
    (env["tmp"] / "book-primary").touch()
    res, cards = _auto(env, now=env["out"].stat().st_mtime + 30)
    assert "settling" in res["skip"] and not cards


def test_auto_applies_clean_edits_without_a_card(env):
    (env["tmp"] / "book-primary").touch()
    _edit(env["out"], Q6=5)
    res, cards = _auto(env)
    assert res["applied"] == 1 and res["released"] and not cards
    res, cards = _auto(env)
    assert "not edited" in res["skip"]


def test_auto_cards_a_conflict_once_per_saved_version(env):
    (env["tmp"] / "book-primary").touch()
    _edit(env["out"], Q6=9, R6=8)
    _w(env["db"], "2026-11-22T10:00:00", "R", 6, "=7+1")
    res, cards = _auto(env)
    assert res["applied"] == 1 and len(cards) == 1 and "1 conflict" in cards[0][0]
    assert "CONFLICT 0分!R6" in cards[0][1]["description"]
    res, cards = _auto(env)
    assert "already carded" in res["skip"] and not cards


def test_auto_cards_a_file_it_cannot_place(env, monkeypatch):
    (env["tmp"] / "book-primary").touch()
    _edit(env["out"], Q6=5)
    monkeypatch.setattr(ex, "stamp_of", lambda p: "")
    res, cards = _auto(env)
    assert res["error"] and len(cards) == 1 and "Nothing applied" in cards[0][1]["description"]
