#!/usr/bin/env python3
"""order_parity.py — does the phone's dtd list start the way terminal dtd's does?

Shared list order (2026-12-05, JM: "the tasks at the top are the same between
iOS and CLI"). Terminal dtd publishes its top 20 ids to
~/vault/z_ibx/dtd-order-<host>.json on every change (heartbeat 10 min, default
view and no domain scope only); this holds GET /api/tasks (what the phone
draws) against the freshest one (any host: JM's terminal dtd runs on Ix, in
the mosh/tmux `dtd` session, next to the server).

    order_parity.py [-n 8] [--host straylight] [--url http://localhost:5560]
    order_parity.py --watch            re-check every 3 s, print only changes

Exit 0 when the top N match, 1 when they differ, 2 when there is nothing
fresh to compare (no terminal dtd open on another host).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

ORDER_GLOB = Path.home() / "vault" / "z_ibx"
STALE_S = 15 * 60


def terminal_order(host: str = "") -> dict | None:
    """Freshest published order. Not ~/.local/state/jm/dtd-order.json: that
    one is written in every ctrl-t view too, and a project/time view is the
    pane's lens, not the shared order (2026-12-05: a false DIFFER)."""
    best = None
    for p in ORDER_GLOB.glob("dtd-order-*.json"):
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        h = str(d.get("host", ""))
        if host and host not in h:
            continue
        if not d.get("ids") or time.time() - float(d.get("ts", 0)) > STALE_S:
            continue
        if best is None or d["ts"] > best["ts"]:
            best = d
    return best


def phone_order(url: str) -> list[dict]:
    with urllib.request.urlopen(url.rstrip("/") + "/api/tasks", timeout=30) as r:
        return json.load(r)["tasks"]


def compare(n: int, host: str, url: str) -> tuple[int, str]:
    term = terminal_order(host)
    if not term:
        return 2, "no fresh dtd-order-*.json (terminal dtd closed, or in a ctrl-t project/time view for 10+ min)"
    rows = phone_order(url)
    title = {str(r["id"]): r.get("title", "") for r in rows}
    phone_ids = [str(r["id"]) for r in rows]
    # Rows the terminal shows but the server has already hidden (a completion
    # or delay still syncing) are noise, not order: compare the common rows.
    common = set(phone_ids)
    t_ids = [i for i in term["ids"] if i in common][:n]
    p_ids = [i for i in phone_ids if i in set(term["ids"])][:n]
    age = int(time.time() - float(term["ts"]))
    lines = [f"terminal {term['host']} ({age}s ago)  vs  phone {url}"]
    for k in range(max(len(t_ids), len(p_ids))):
        a = t_ids[k] if k < len(t_ids) else ""
        b = p_ids[k] if k < len(p_ids) else ""
        mark = "  " if a == b else "≠ "
        lines.append(f"{mark}{k + 1:>2}  {title.get(a, a)[:34]:<34}  {title.get(b, b)[:34]}")
    only_t = [i for i in term["ids"][:n] if i not in common]
    if only_t:
        lines.append("  (terminal-only, hidden on the server: " + ", ".join(only_t) + ")")
    return (0 if t_ids == p_ids else 1), "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-n", type=int, default=8)
    ap.add_argument("--host", default="")
    ap.add_argument("--url", default="http://localhost:5560")
    ap.add_argument("--watch", action="store_true")
    a = ap.parse_args()
    if not a.watch:
        rc, out = compare(a.n, a.host, a.url)
        print(out)
        print("MATCH" if rc == 0 else "DIFFER" if rc == 1 else "NO DATA")
        return rc
    last = None
    while True:
        rc, out = compare(a.n, a.host, a.url)
        if out.split("\n", 1)[-1] != last:
            print(time.strftime("%H:%M:%S"), "MATCH" if rc == 0 else "DIFFER" if rc == 1 else "NO DATA")
            print(out, flush=True)
            last = out.split("\n", 1)[-1]
        time.sleep(3)


if __name__ == "__main__":
    sys.exit(main())
