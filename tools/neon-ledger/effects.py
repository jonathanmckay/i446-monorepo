#!/usr/bin/env python3
"""effects: what each Neon write did to 0分 (lib/neon/effects.py).

  effects.py build [--since DATE] [--rebuild] [--dry-run]
        judge every write since DATE (default 2026-10-01) not yet judged and
        store its 0分 moves in neon.db `effects` (incremental, idempotent)
  effects.py validate [--days 14]
        per day and 0分 point column, walk Excel's own observations of the
        cell (each 0分 write's before/after value, baselines, snapshots, the
        book's value now) and check that every gap between two of them is
        the sum of the effects journaled in between
  effects.py status

Read-only towards Excel, the workbook, the ledger JSONL and the seed; the
only thing written is the effects store.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from neon import book, calc, effects, ledger  # noqa: E402

TOL = 0.5


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def validate(days: int = 14, db_path=None, ledger_dir=None) -> dict:
    end = dt.date.today()
    start = end - dt.timedelta(days=days - 1)
    lo = (start - dt.timedelta(days=1)).isoformat()
    obs = defaultdict(list)            # (col, row) → [(ts, before_value, after_value, kind)]
    d = Path(ledger_dir or ledger.JSONL_DIR)
    m = start.replace(day=1) - dt.timedelta(days=1)
    for month in sorted({m.strftime("%Y-%m"), start.strftime("%Y-%m"), end.strftime("%Y-%m")}):
        for e in ledger.iter_jsonl(d / (month + ".jsonl")):
            if e.get("sheet") != effects.POINTS or e.get("col") not in effects.POINT_COLS or e.get("row") is None:
                continue
            if (e.get("ts") or "") < lo:
                continue
            a = _f(e.get("after_value"))
            if a is None:
                continue
            obs[(e["col"], int(e["row"]))].append((e["ts"], _f(e.get("before_value")), a, e.get("kind")))
    eff = defaultdict(list)
    for r in effects.load_effects(start, end, db_path):
        if not r["direct"]:
            eff[(r["cell_col"], r["cell_row"])].append((r["ts"], r["delta"], r["day"]))
    b = book.load()
    cells = {k for k in obs} | set(eff)
    per = {}
    gaps_n = gaps_ok = 0
    sum_abs = sum_ok = 0.0
    for col, row in sorted(cells):
        day = effects._day(b, row) if b else None
        if not day or not (start.isoformat() <= day <= end.isoformat()):
            continue
        ob = sorted(obs.get((col, row), []))
        ef = sorted(eff.get((col, row), []))
        now = effects._num(b.value(effects.POINTS, calc.col_index(col), row)) if b else None
        ok = True
        prev_ts, prev_v = None, None
        steps = [(ts, bv if bv is not None and k in ("write", "append", "reconcile") else a, a)
                 for ts, bv, a, k in ob]
        steps.append(("9999", now, now))
        for ts, want_before, after in steps:
            if prev_ts is not None and want_before is not None:
                gap = want_before - prev_v
                got = sum(dv for t, dv, _ in ef if prev_ts < t <= ts)
                if abs(gap) > 1e-6 or abs(got) > 1e-6:
                    gaps_n += 1
                    sum_abs += abs(gap)
                    if abs(gap - got) <= TOL:
                        gaps_ok += 1
                        sum_ok += abs(gap)
                    else:
                        ok = False
            if after is not None:
                prev_ts, prev_v = ts, after
        if ob:
            per[(day, col)] = per.get((day, col), True) and ok
    n = len(per)
    k = sum(1 for v in per.values() if v)
    bad = sorted(dc for dc, v in per.items() if not v)
    return {"days": days, "day_cols": n, "day_cols_ok": k, "match_rate": round(k / n, 4) if n else None,
            "gaps": gaps_n, "gaps_ok": gaps_ok, "gap_points": round(sum_abs, 1),
            "gap_points_explained": round(sum_ok, 1), "mismatched": ["%s %s" % x for x in bad]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--since", default=None)
    b.add_argument("--rebuild", action="store_true")
    b.add_argument("--dry-run", action="store_true")
    v = sub.add_parser("validate")
    v.add_argument("--days", type=int, default=14)
    sub.add_parser("status")
    a = ap.parse_args(argv)
    if a.cmd == "build":
        s = effects.build(since=a.since, rebuild=a.rebuild, dry_run=a.dry_run)
        s.pop("rows", None)
        print(json.dumps(s, ensure_ascii=False))
        return 0 if s.get("ok") else 2
    if a.cmd == "validate":
        print(json.dumps(validate(a.days), ensure_ascii=False, indent=1))
        return 0
    print(json.dumps(effects.status(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
