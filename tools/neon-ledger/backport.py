#!/usr/bin/env python3
"""backport: JM's edits to Neon分v14-export.xlsx, brought back into the book.

Write backend, 2026-12-12: the book is (or will be) the only store, and v14 is
the Excel JM opens when he wants Excel. export_xlsx.py records what it
published (BASE: every cell, the ledger's max events.id, the file's mtime);
anything in the saved file that differs from BASE is JM's.

  backport.py diff             what JM changed, and what each change would do
                               (dry run; the default)
  backport.py apply            write the clean cell edits through the daemon
                               (/write, /batch_write text), journaled as source
                               3p-app via excel-v14; then release the file if
                               nothing is left
  backport.py release          let the next export overwrite v14 (edits not
                               applied are dropped)
  backport.py reseed           structural edits (rows/columns inserted, sheets
                               added, the 2027 book): the edited file becomes
                               the book's seed. Refused unless NOTHING was
                               journaled after the export.

Conflict rules (per cell):
  clean      the book still holds what was exported → the edit is applied
  same       the book already holds JM's new content → nothing to do
  conflict   the book changed that cell since the export (a write landed
             while the file was open) → reported, never overwritten; JM
             re-types it with `set` in janus or edits a fresh export
A diff with sheets added/removed, or more than MAX_CELLS edits, is treated
as structural: `apply` refuses and points at `reseed`.

Read-only except `apply` (daemon writes), `release` (BASE's mtime) and
`reseed` (the shared seed, book.seed(force=True)). Python 3.9-clean (Ix).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pickle
import shutil
import sqlite3
import sys
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from neon import book, bookops, calc, ledger, replay  # noqa: E402

if "export_xlsx" in sys.modules:
    ex = sys.modules["export_xlsx"]
else:     # by path: this directory has its own neon.py, which must not shadow lib/neon
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("export_xlsx", Path(__file__).resolve().parent / "export_xlsx.py")
    ex = _ilu.module_from_spec(_spec)
    sys.modules["export_xlsx"] = ex
    _spec.loader.exec_module(ex)

DAEMON = os.environ.get("NEON_DAEMON_URL", "http://127.0.0.1:9876")
LOG = Path(os.environ.get("NEON_BACKPORT_LOG") or Path.home() / ".cache/neon-rules/backport.jsonl")
MAX_CELLS = 300
MIN_FORMULA_SHARE = 0.8


def _same(a, b) -> bool:
    if isinstance(a, str) and isinstance(b, str) and a.startswith("=") and b.startswith("="):
        # Excel's save writes newer functions as _xlfn.NAME; same formula.
        return replay.same(a.replace("_xlfn.", ""), b.replace("_xlfn.", ""))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(b)))
    return a == b


def _cell(k) -> str:
    return "%s!%s%d" % (k[0], calc.col_letter(k[1]), k[2])


def read_xlsx(path: Path) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="neon-backport-"))
    try:
        copy = tmp / "v14.xlsx"
        shutil.copy2(path, copy)                 # never hand openpyxl a file Excel may hold
        b, _cached = calc.load_xlsx(copy)
        return b.cells
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def journaled_after(event_id: int, db_path=None) -> int:
    p = Path(db_path or ledger.DB_PATH)
    if not p.exists():
        return 0
    conn = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=30.0)
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM events WHERE id > ? AND row IS NOT NULL AND (kind IN (%s) OR jsonl_kind = 'excel-edit')"
            % ",".join("?" * len(book._WRITE_KINDS)), (event_id,) + tuple(book._WRITE_KINDS)).fetchone()[0]
    finally:
        conn.close()


def diff(edited: dict, base: dict, live: dict) -> dict:
    """Classify every cell JM changed. → {"structural": [...], "edits": [
    {"cell", "key", "base", "new", "book", "verdict"}]}"""
    sheets_e = {k[0] for k in edited}
    sheets_b = {k[0] for k in base}
    out = {"structural": [], "edits": []}
    if sheets_e != sheets_b:
        out["structural"].append("sheets added %s, removed %s" % (sorted(sheets_e - sheets_b), sorted(sheets_b - sheets_e)))
    for k in sorted(set(edited) | set(base), key=lambda t: (t[0], t[2], t[1])):
        if k[0] not in sheets_b or k[0] not in sheets_e:
            continue
        new, old = edited.get(k), base.get(k)
        if _same(new, old):
            continue
        cur = live.get(k)
        verdict = ("same" if _same(cur, new) else "clean" if _same(cur, old) else "conflict")
        out["edits"].append({"cell": _cell(k), "key": k, "base": old, "new": new, "book": cur, "verdict": verdict})
    if len(out["edits"]) > MAX_CELLS:
        out["structural"].append("%d cells differ (more than %d): rows or columns moved?" % (len(out["edits"]), MAX_CELLS))
    return out


def _post(path: str, body: dict) -> dict:
    req = urllib.request.Request(DAEMON + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except ValueError:
            return {"ok": False, "error": "http %d" % e.code}


def request_for(k, content, rid: str) -> tuple:
    """(daemon path, body) that leaves the cell holding `content`."""
    sheet, col, row = k[0], calc.col_letter(k[1]), k[2]
    tag = {"src": "backport-v14", "source": "3p-app", "via": "excel-v14", "rid": rid}
    if isinstance(content, str) and not (content.startswith("=") and len(content) > 1):
        # text: as a value, never parsed as a number or a formula
        return "/batch_write", {"sheet": sheet, "row": row, "writes": [{"col": col, "value": content, "mode": "text"}],
                                **tag}
    value = "" if content is None else content if isinstance(content, str) else bookops.formula_text(content)
    return "/write", {"sheet": sheet, "col": col, "row": row, "value": value, **tag}


def _paths(args):
    return Path(args.xlsx), Path(args.base)


def _report(d: dict) -> dict:
    by = {}
    for e in d["edits"]:
        by[e["verdict"]] = by.get(e["verdict"], 0) + 1
    return {"structural": d["structural"], "counts": by,
            "edits": [{k: (repr(v)[:60] if k in ("base", "new", "book") else v) for k, v in e.items() if k != "key"}
                      for e in d["edits"][:200]]}


def _log(res: dict) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": dt.datetime.now().isoformat(timespec="seconds"), **res}, ensure_ascii=False,
                               default=str) + "\n")
    except OSError:
        pass


def base_for(xlsx: Path, base_path: Path):
    """The base of the export this file came from, by the id the export
    stamped into it. A file JM kept open while a later export replaced the
    published one still diffs against ITS base, not the latest (else every
    cell journaled in between would look like his edit and be reverted)."""
    sid = ex.stamp_of(xlsx)
    if not sid:
        raise SystemExit("%s carries no export id (Excel dropped the document Keywords?); cannot tell which "
                         "export it came from" % xlsx)
    p = ex.bases_dir(base_path) / ("%s.pickle" % sid)
    base = ex.read_base(p)
    if base is None:
        latest = ex.read_base(base_path)
        if latest is not None and latest.get("export_id") == sid:
            return latest
        raise SystemExit("no base for export %s (older than the %d kept?)" % (sid, ex.BASES_KEPT))
    return base


def load_state(xlsx: Path, base_path: Path, db_path=None):
    base = base_for(xlsx, base_path)
    if base.get("out") != str(xlsx):
        raise SystemExit("the base is for %s, not %s" % (base.get("out"), xlsx))
    live = book.load(db_path=db_path)
    if live is None:
        raise SystemExit("no book")
    return base, live


def cmd_diff(xlsx: Path, base_path: Path, db_path=None) -> dict:
    base, live = load_state(xlsx, base_path, db_path)
    edited_file = xlsx.stat().st_mtime > float(base.get("out_mtime") or 0) + ex.EDIT_SLACK_S
    d = diff(read_xlsx(xlsx), base["cells"], live.cells)
    return {"cmd": "diff", "file_edited": edited_file, "exported": base.get("exported"), **_report(d)}, d, base


def cmd_apply(xlsx: Path, base_path: Path, db_path=None, post=_post) -> dict:
    res, d, base = cmd_diff(xlsx, base_path, db_path)
    res["cmd"] = "apply"
    if d["structural"]:
        res["error"] = "structural edits: nothing applied; use reseed (only if nothing was journaled since the export)"
        return res
    stamp = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    done, failed = 0, []
    for n, e in enumerate(d["edits"]):
        if e["verdict"] != "clean":
            continue
        path, body = request_for(e["key"], e["new"], "backport-%s-%d" % (stamp, n))
        r = post(path, body)
        if r.get("ok") or r.get("queued"):
            done += 1
        else:
            failed.append({"cell": e["cell"], "error": str(r.get("error"))[:120]})
    res.update(applied=done, failed=failed)
    left = [e for e in d["edits"] if e["verdict"] == "conflict"]
    if not failed and not left:
        release(base_path, xlsx)
        res["released"] = True
    return res


def release(base_path: Path, xlsx: Path) -> None:
    base = ex.read_base(base_path)
    base["out_mtime"] = xlsx.stat().st_mtime
    base["released"] = dt.datetime.now().isoformat(timespec="seconds")
    part = Path(base_path).with_suffix(".part")
    with open(part, "wb") as f:
        pickle.dump(base, f, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(part, base_path)


def last_ts_upto(event_id: int, db_path=None):
    p = Path(db_path or ledger.DB_PATH)
    if not p.exists():
        return None
    conn = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=30.0)
    try:
        r = conn.execute("SELECT MAX(ts) FROM events WHERE id <= ?", (event_id,)).fetchone()
        return r[0] if r else None
    finally:
        conn.close()


def cmd_reseed(xlsx: Path, base_path: Path, db_path=None, seed_path: Path = None,
               template: Path = None) -> dict:
    try:
        base = base_for(xlsx, base_path)
    except SystemExit as e:
        return {"cmd": "reseed", "error": str(e)}
    n = journaled_after(int(base.get("max_event_id") or 0), db_path)
    if n:
        return {"cmd": "reseed", "error": "%d write(s) journaled since the export; backport cell edits or redo the "
                                          "structure on a fresh export" % n}
    # A values-only file (the reader, or an edit copy pasted as values) would
    # seed every formula as a constant. The stamp check above already refuses
    # the reader; this refuses anything that lost most of its formulas.
    had = sum(1 for v in base["cells"].values() if isinstance(v, str) and v.startswith("=") and len(v) > 1)
    tmpd = Path(tempfile.mkdtemp(prefix="neon-reseed-"))
    try:
        probe = tmpd / "probe.xlsx"
        shutil.copy2(xlsx, probe)
        got_book, _cached = calc.load_xlsx(probe)
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)
    has = sum(1 for v in got_book.cells.values() if isinstance(v, str) and v.startswith("=") and len(v) > 1)
    if had and has < had * MIN_FORMULA_SHARE:
        return {"cmd": "reseed", "error": "the file holds %d formulas, the export it came from held %d; "
                                          "refusing to seed constants over formulas" % (has, had)}
    # Replay from just after the export's last write: earlier writes are in
    # the file already and, replayed by row, would land on moved rows.
    last = last_ts_upto(int(base.get("max_event_id") or 0), db_path)
    as_of = (dt.datetime.fromisoformat(last).timestamp() + book.MARGIN_S) if last else None
    meta = book.seed(xlsx, seed_path or book.SEED, force=True, as_of=as_of)
    n2 = journaled_after(int(base.get("max_event_id") or 0), db_path)
    res = {"cmd": "reseed", "seeded": meta["saved"], "cells": meta["cells"]}
    if n2:
        res["warning"] = "%d write(s) arrived during the reseed; they replay on top (journaled after %s)" % (n2, meta["saved"])
    # The reader draws its styles from a template with the old structure; a
    # reseed changed the structure, so the edited file becomes the template.
    if template is not None:
        try:
            part = Path(template).with_suffix(".part")
            shutil.copyfile(xlsx, part)
            os.replace(part, template)
            res["template"] = str(template)
        except OSError as e:
            res["warning"] = (res.get("warning", "") + " template not refreshed: %s" % e).strip()
    release(base_path, xlsx)
    return res


# ── auto (2026-12-12): JM saves v14, Ix brings it back on its own ───────────
# JM: "I'll definitely forget that." So launchd (com.jm.neon-v14-backport,
# every 5 min) runs `auto`: once the book is primary and v14 has been saved
# since its export, Excel no longer has it open and the save has settled,
# apply the clean edits. A conflict, a structural edit, a missing export id
# or a failed write is never guessed at: it becomes ONE dtd card per saved
# version of the file, and nothing else is written.
PRIMARY_MARKER = Path.home() / ".local/share/neon/book-primary"
AUTO_STATE = Path(os.environ.get("NEON_BACKPORT_STATE") or Path.home() / ".local/share/neon/v14-backport-auto.json")
SETTLE_S = 10 * 60      # a save on Straylight reaches Ix through OneDrive; JM may still be mid-edit


def _card(title: str, detail: str, create=None) -> None:
    try:
        if create is None:
            from todoist import create_task as create
        create("Neon v14 backport: %s (10) [5]" % title, labels=["i447"], due_string="today",
               description=detail + "\n\nOn Ix: `python3 ~/i446-monorepo/tools/neon-ledger/backport.py diff` "
               "to see every cell; `apply` for the clean ones, `release` to drop the rest, `reseed` for "
               "structural edits. Log: ~/.cache/neon-rules/export-v14.jsonl")
    except Exception as e:                                   # noqa: BLE001
        print("backport auto: card failed: %s" % e, file=sys.stderr)


def cmd_auto(xlsx: Path, base_path: Path, db_path=None, post=_post, create=None, now=None,
             marker: Path = None, state_path: Path = None) -> dict:
    now = time_now() if now is None else now
    marker = PRIMARY_MARKER if marker is None else marker
    state_path = AUTO_STATE if state_path is None else state_path
    if not marker.exists():
        return {"cmd": "auto", "skip": "book not primary (v14 is replaced whole at each export)"}
    base = ex.read_base(base_path)
    if base is None or not xlsx.exists():
        return {"cmd": "auto", "skip": "no export yet"}
    mtime = xlsx.stat().st_mtime
    if mtime <= float(base.get("out_mtime") or 0) + ex.EDIT_SLACK_S:
        return {"cmd": "auto", "skip": "not edited since the export"}
    if ex.excel_has_it_open(xlsx):
        return {"cmd": "auto", "skip": "open in Excel"}
    if now - mtime < SETTLE_S:
        return {"cmd": "auto", "skip": "saved %ds ago, settling" % int(now - mtime)}
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        state = {}
    if state.get("carded_mtime") == mtime:
        return {"cmd": "auto", "skip": "already carded this version"}
    try:
        res = cmd_apply(xlsx, base_path, db_path, post)
    except SystemExit as e:                     # no export id, no base, no book
        res = {"cmd": "apply", "error": str(e)}
    res["cmd"] = "auto"
    conflicts = [e for e in res.get("edits", []) if e.get("verdict") == "conflict"]
    problem = res.get("error") or res.get("failed") or conflicts
    if problem:
        lines = []
        if res.get("error"):
            lines.append("Nothing applied: %s" % res["error"])
        else:
            lines.append("Applied %d clean edit(s)." % res.get("applied", 0))
        for f in res.get("failed") or []:
            lines.append("FAILED %s: %s" % (f["cell"], f["error"]))
        for e in conflicts[:20]:
            lines.append("CONFLICT %s: you typed %s, the book has %s since the export" % (e.get("cell"), e.get("new"), e.get("book")))
        _card("needs a look (%s)" % ("structural" if res.get("structural") else
                                     "%d conflict(s)" % len(conflicts) if conflicts else "error"),
              "\n".join(lines), create)
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps({"carded_mtime": mtime, "at": now}))
        except OSError:
            pass
    return res


def time_now() -> float:
    import time
    return time.time()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", nargs="?", default="diff", choices=["diff", "apply", "release", "reseed", "auto"])
    ap.add_argument("--xlsx", default=str(ex.OUT))
    ap.add_argument("--base", default=str(ex.BASE))
    a = ap.parse_args(argv)
    xlsx, base_path = _paths(a)
    if a.cmd == "diff":
        res = cmd_diff(xlsx, base_path)[0]
    elif a.cmd == "apply":
        res = cmd_apply(xlsx, base_path)
    elif a.cmd == "auto":
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
        res = cmd_auto(xlsx, base_path)
        if res.get("skip"):
            print(json.dumps(res, ensure_ascii=False))
            return 0
    elif a.cmd == "release":
        release(base_path, xlsx)
        res = {"cmd": "release", "released": True}
    else:
        res = cmd_reseed(xlsx, base_path, template=ex.TEMPLATE)
    if a.cmd != "diff":
        _log({k: v for k, v in res.items() if k != "edits"})
    print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
    return 1 if res.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
