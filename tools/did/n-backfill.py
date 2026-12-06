#!/usr/bin/env python3
"""n-backfill.py — /n: backfill a 0₦ daily OR 1₦+ weekly habit, credit TODAY.

Usage:
    n-backfill.py <habit> <when> [value] [flags...]     (habit/when either order;
                  multi-word habits unquoted: `1 xk88 9.5` works)

Routes on the habit name alone: a 0n row-1 header goes to 0n-backfill.py
(<when> is a date: 11.3 = Nov 3), a 1n+ header or 1n alias goes to
1n-backfill.py (<when> is a week: 11.3 = fiscal week label 11.3, or any date
in that week). The two header sets are disjoint (checked 2026-12-06); if a
name ever lands in both, this refuses rather than guess. Flags pass through
untouched (--move-only for daily; --points/--domain/--credit-only for weekly;
--dry-run for both). Replaces the separate /0n entry point, 2026-12-06.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _did():
    spec = importlib.util.spec_from_file_location("did_fast_for_n", HERE / "did-fast.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["did_fast_for_n"] = mod
    spec.loader.exec_module(mod)
    return mod


def kinds(df, headers, name: str) -> set[str]:
    out = set()
    if df.header_normalize(name) in headers["0n"]:
        out.add("0n")
    raw = df.ONENEON_ALIASES.get(name.lower(), name.lower())
    if df.header_normalize(raw) in headers["1n"]:
        out.add("1n")
    return out


def route(df, headers, pos: list[str]) -> tuple[str, list[str]]:
    """→ (script kind, [habit, when, *rest]). Multi-word habits need no quotes:
    tokens are rejoined and the longest run that names a header wins, either
    leading (`1 xk88 9.5`) or right after the date (`9.5 1 xk88`)."""
    # Two-word week phrases are one token: "groceries last week" → week "last week".
    low = [t.lower() for t in pos]
    for i in range(len(pos) - 1):
        if low[i] in ("last", "this") and low[i + 1] == "week":
            pos = pos[:i] + [f"{low[i]} week"] + pos[i + 2:]
            break
    if len(pos) < 2:
        raise SystemExit("ERROR: usage: /n <habit> <date|week> [value]")
    for k in range(len(pos), 0, -1):          # longest habit first
        for start in (0, 1):
            end = start + k
            if end > len(pos) or (start == 0 and end == len(pos)):
                continue                       # leave room for the date
            name = " ".join(pos[start:end])
            kind = kinds(df, headers, name)
            if len(kind) > 1:
                raise SystemExit(f"ERROR: {name!r} is both a 0n and a 1n+ header; "
                                 "run 0n-backfill.py or 1n-backfill.py directly")
            if kind:
                rest = pos[:start] + pos[end:]
                return kind.pop(), [name] + rest
    return "", pos


def main() -> int:
    argv = sys.argv[1:]
    pos = [a for a in argv if not a.startswith("--")]
    flags = [a for a in argv if a.startswith("--")]
    # --points / --domain take a value: keep it with its flag, not as a positional.
    for f in ("--points", "--domain"):
        if f in argv:
            v = argv[argv.index(f) + 1]
            pos.remove(v)
            flags.insert(flags.index(f) + 1, v)

    df = _did()
    headers = {k: {df.header_normalize(h): c for h, c in v.items()}
               for k, v in df.load_headers().items() if k in ("0n", "1n")}
    kind, ordered = route(df, headers, pos)
    if not kind:
        headers = {k: {df.header_normalize(h): c for h, c in v.items()}
                   for k, v in df.refresh_headers().items() if k in ("0n", "1n")}
        kind, ordered = route(df, headers, pos)
    if not kind:
        raise SystemExit(f"ERROR: no 0n or 1n+ header in {' '.join(pos)!r}")

    script = HERE / f"{kind}-backfill.py"
    print(f"/n → {kind} backfill", file=sys.stderr)
    os.execv(sys.executable, [sys.executable, str(script), *ordered, *flags])


if __name__ == "__main__":
    sys.exit(main())
