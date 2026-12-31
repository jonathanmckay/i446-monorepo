#!/usr/bin/env python3
"""unpointed.py: the Toggl entries /-1l still has to price, and the one way it prices them.

JM 2026-12-25: "-1l should now record the time and assign points up to the
most recent block and ask me questions if it needs inputs."

    unpointed.py list [--date D]                      finished entries before the cutoff with no 分 on record
    unpointed.py log <id> [--points P] [--kid K] [--date D]   credit one through janus's /api/log
    unpointed.py zero <id> [--date D]                 record 0 分 so it is not asked about again
                                                      (an entry with domain tags is logged at 0 instead,
                                                      so 家 / s897 / xk87 still pay their 1分/min)
    unpointed.py sweep [--date D] [--dry] [--close-card]   price every entry that needs no answer; report the rest

`sweep` is the headless /-1l (JM 2026-12-26: "running /-1l in janus opens
another terminal window? ... it should work headless"): scripts/run-skill.sh
runs it after the /-1t time sweep. It logs each entry that is not a 😈 fill,
asks nothing, and reports what is left for JM (needs_points, needs_kid, fills).
--close-card completes the ✅ -1l ritual when nothing is left (today only,
04:00-22:00). No model in the loop: the same calls every time.

`log` (with no --points) and `sweep` consult the n156 → 霓虹 rulebook, a table
in the 分 doc (lib/neon/entry_rules.py): an entry janus answers `needs_points`
for, whose name has a row there, is re-posted with that row's 0 / total /
rate, and the reply carries `rule`. No row, a 😈 fill, or an entry longer
than the rulebook's ceiling is still asked about.

Beyond that lookup this file prices nothing itself. `log` posts the row to the janus-mobile
server on Ix (tools/janus/mobile.py log_entry, the phone's swipe), which owns
every double-credit guard: open credits, crossed-off tasks, kid routing, the
stale-cut refusal and the shared ledger (lib/entry_points.py). Its reply is
printed as is: needs_points / needs_kid mean "ask JM", already means paid.

Cutoff: today, the start of the current 2-hour block (even hours), so only
finished blocks are swept; a past day is taken whole. 睡觉 is left to /0t.
`fill` marks an entry a sweep invented (the 😈 tag): the skill asks about
those and never prices them on its own.

select() and cutoff_for() are pure. Never raises on a network error: prints
{"ok": false, "error": ...} and exits 1.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(_ROOT / "lib"))

BASE = os.environ.get("JANUS_MOBILE_URL", "http://127.0.0.1:5561")
AGENT_TAG = "😈"
SKIP_PROJECTS = {"睡觉"}


def cutoff_for(now: dt.datetime, day: dt.date | None) -> str:
    """"HH:MM" an entry must have ended by. A past day: "24:00"."""
    if day is not None and day < now.date():
        return "24:00"
    return f"{now.hour - now.hour % 2:02d}:00"


def select(rows: list, cutoff: str, logged_ids=()) -> list:
    """The rows still owed 分: finished entries that ended by `cutoff`, not
    logged (the server's flag, or an id in `logged_ids`), not 睡觉, not 0m."""
    held = {str(i) for i in logged_ids}
    out = []
    for r in rows or []:
        if r.get("type") != "entry" or r.get("running") or r.get("logged"):
            continue
        if not r.get("id") or str(r["id"]) in held:
            continue
        start, end = str(r.get("start") or ""), str(r.get("end") or "")
        if not end or (r.get("project") or "") in SKIP_PROJECTS:
            continue
        if int(r.get("minutes") or 0) <= 0:   # a 0m marker (a ritual tap) has no time to price
            continue
        # An entry that ran past midnight ends "before" it starts: not this day's to price.
        if end < start or end > cutoff:
            continue
        tags = list(r.get("tags") or [])
        out.append({"id": str(r["id"]), "desc": r.get("desc") or "", "start": start, "end": end,
                    "minutes": int(r.get("minutes") or 0), "project": r.get("project") or "",
                    "tags": tags, "fill": AGENT_TAG in tags})
    return out


STACKING_TAGS = {"家", "s897", "xk87"}   # did-fast DOMAIN_TAG_HABITS + XK87_TAG


def stacking_tags(row: dict) -> list:
    """The row's domain tags that pay 1分/min by themselves (did-fast's
    domain-tag rule): not the entry's own project."""
    own = (row.get("project") or "")
    return [t for t in (row.get("tags") or []) if t in STACKING_TAGS and t != own]


def log_body(row: dict, day: dt.date | None, points: str | None = None,
             kid: str | None = None, kid_ask: bool = True) -> dict:
    """One /api/log request for a timeline row (or a select() entry)."""
    body = {"id": str(row.get("id")), "desc": row.get("desc") or "",
            "minutes": int(row.get("minutes") or 0), "project": row.get("project") or "",
            "tags": list(row.get("tags") or [])}
    if kid_ask:
        body["kid_ask"] = True
    if day is not None:
        body["date"] = day.isoformat()
    if points is not None:
        body["points"] = points
    if kid is not None:
        body["kid"] = kid
    return body


def _zero(row: dict, day: dt.date | None, target: dt.date) -> dict:
    """0 分 for the entry. With domain tags it goes through the log route at
    0 so did-fast's tag rule still credits each domain (JM 2026-12-26, a
    movie @hcmc #家 #s897 #xk87); otherwise the ledger alone records it."""
    if stacking_tags(row):
        return _http("/api/log", log_body(row, day, points="0", kid_ask=False))
    import entry_points
    entry_points.record(target, {str(row.get("id")): 0}, "-1l")
    return {"ok": True, "points": 0, "zero": True}


def apply_rules(row: dict, reply: dict, post_fn, zero_fn, rules=None) -> dict:
    """The n156 → 霓虹 rulebook (the table in the 分 doc, lib/neon/entry_rules.py;
    JM 2026-12-31): an entry janus cannot price (`needs_points`) whose name
    has a row there is answered with that row instead of being asked about.
    `post_fn(row, points)` re-posts with the answer, `zero_fn(row)` records 0.
    Everything else is returned untouched: a priced / already / needs_kid /
    failed reply, a 😈 fill (never priced unasked), an entry with no rule or
    one longer than the rulebook's ceiling. The reply gains `rule`."""
    if not (isinstance(reply, dict) and reply.get("ok") and reply.get("needs_points")):
        return reply
    if AGENT_TAG in (row.get("tags") or []):
        return reply
    try:
        from neon import entry_rules
        if rules is None:
            rules = entry_rules.load()[0]
        rule = entry_rules.match(rules, row.get("desc"), row.get("project"), row.get("minutes"))
    except Exception:  # noqa: BLE001 - an unreadable rulebook means ask, as before
        return reply
    if rule is None:
        return reply
    out = zero_fn(row) if rule.value == "0" else post_fn(row, rule.value)
    if isinstance(out, dict):
        out["rule"] = rule.label
    return out


def _http(path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(BASE + path, method="POST" if body is not None else "GET",
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode())


def _day(arg: str | None, today: dt.date) -> dt.date | None:
    """None for today (the server then sees crossed-off tasks), else the past date."""
    if not arg:
        return None
    low = arg.strip().lower()
    if low == "today":
        return None
    if low == "yesterday":
        d = today - dt.timedelta(days=1)
    elif "/" in low:
        m, dd = (int(x) for x in low.split("/", 1))
        d = dt.date(today.year, m, dd)
        if d > today:                           # 12/30 typed in January
            d = dt.date(today.year - 1, m, dd)
    else:
        d = dt.date.fromisoformat(arg)
    if d > today:
        raise SystemExit(f"unpointed.py: {arg} is in the future")
    return None if d == today else d


def _rows(day: dt.date | None, today: dt.date) -> list:
    off = f"&offset={(day - today).days}" if day is not None else ""
    data = _http(f"/api/timeline?lite=1{off}")
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or "timeline failed")
    return data.get("rows") or []


def _logged_ids(day: dt.date) -> set:
    try:
        import entry_points
        return set(entry_points.base_for_day(day))
    except Exception:  # noqa: BLE001 - the server's own flag still applies
        return set()


def sweep(entries: list, log_fn, relist_fn=None) -> dict:
    """Price what needs no answer. `log_fn(entry)` is one /api/log reply.
    Returns counts plus `needs`: the entries only JM can price, in time order."""
    priced, already, needs, failed = [], 0, [], []
    for e in entries:
        brief = {"id": e["id"], "start": e["start"], "end": e["end"], "desc": e["desc"]}
        if e.get("fill"):                       # never price a 😈 fill unasked
            needs.append({**brief, "why": "fill"})
            continue
        try:
            r = log_fn(e)
        except Exception as ex:  # noqa: BLE001 - one bad entry must not stop the sweep
            r = {"ok": False, "error": str(ex)}
        if not r.get("ok"):
            failed.append({**brief, "error": str(r.get("error") or "")[:120]})
        elif r.get("needs_points") or r.get("needs_kid"):
            needs.append({**brief, "why": "kid" if r.get("needs_kid") else "points"})
        elif r.get("already"):
            already += 1
        else:
            priced.append({**brief, "points": r.get("points"),
                           **({"rule": r["rule"]} if r.get("rule") else {})})
    left = len(relist_fn()) if relist_fn else len(needs) + len(failed)
    return {"ok": True, "priced": priced, "already": already, "needs": needs,
            "failed": failed, "left": left}


def may_close_card(now: dt.datetime, day: dt.date | None, left: int) -> bool:
    """The ✅ -1l card closes only on today's sweep, inside 04:00-22:00, with
    nothing left to price (the skill's close_card rule)."""
    return day is None and left == 0 and 4 <= now.hour < 22


def _close_card() -> bool:
    import subprocess
    df = str(_ROOT / "tools" / "did" / "did-fast.py")
    try:
        r = subprocess.run([sys.executable, df, "--ritual", "-1l"], capture_output=True, timeout=120)
        subprocess.run([sys.executable, df, "--refresh-cache"], capture_output=True, timeout=120)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def companions_cmd(day: dt.date | None) -> list:
    """The companion-habit top-up for `day` (None = today, still in progress):
    0t-fast's weekly-time backstop limited to companions (s+hcbp). It counts
    only entries already logged, so it runs after the sweep has priced them
    (JM 2026-12-29: skiing with the kids was logged but its s+hcbp minutes
    never reached the week cell)."""
    cmd = [sys.executable, str(Path(__file__).resolve().parents[1] / "0t" / "0t-fast.py"),
           "--weekly-time", "--companions"]
    return cmd + (["--today"] if day is None else [day.isoformat()])


def _companions(day: dt.date | None) -> dict:
    """{habit: minutes added}, or {"error": ...}. Never raises: the top-up is
    a backstop and /0t runs it again at day close."""
    import subprocess
    try:
        r = subprocess.run(companions_cmd(day), capture_output=True, text=True, timeout=120)
        weeks = (json.loads(r.stdout or "{}").get("weekly_time") or {})
        if "error" in weeks:
            return {"error": str(weeks["error"])[:200]}
        out: dict = {}
        for wk in weeks.values():
            for hdr, res in wk.items():
                if not isinstance(res, dict):
                    continue
                if res.get("error"):
                    out.setdefault("error", f"{hdr}: {res['error']}"[:200])
                elif res.get("add"):
                    out[hdr] = out.get(hdr, 0) + int(res["add"])
        return out
    except Exception as ex:  # noqa: BLE001
        return {"error": str(ex)[:200]}


def main(argv: list) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["list", "log", "zero", "sweep"])
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--close-card", action="store_true")
    ap.add_argument("id", nargs="?")
    ap.add_argument("--date")
    ap.add_argument("--points")
    ap.add_argument("--kid")
    a = ap.parse_args(argv)
    now = dt.datetime.now()
    today = now.date()
    try:
        day = _day(a.date, today)
        target = day or today
        if a.cmd == "list":
            cutoff = cutoff_for(now, day)
            out = {"ok": True, "date": target.isoformat(), "cutoff": cutoff,
                   "entries": select(_rows(day, today), cutoff, _logged_ids(target))}
        elif a.cmd == "sweep":
            cutoff = cutoff_for(now, day)
            relist = lambda: select(_rows(day, today), cutoff, _logged_ids(target))  # noqa: E731
            entries = relist()
            if a.dry:
                out = {"ok": True, "dry": True, "priced": [], "already": 0, "failed": [],
                       "needs": [{"id": e["id"], "start": e["start"], "end": e["end"],
                                  "desc": e["desc"], "why": "dry"} for e in entries],
                       "left": len(entries)}
            else:
                def _log(e):
                    return apply_rules(
                        e, _http("/api/log", log_body(e, day)),
                        lambda r, pts: _http("/api/log", log_body(r, day, points=pts)),
                        lambda r: _zero(r, day, target))
                out = sweep(entries, _log, relist)
                out["companions"] = _companions(day)
                out["closed"] = bool(a.close_card and may_close_card(now, day, out["left"])
                                     and _close_card())
            out.update(date=target.isoformat(), cutoff=cutoff)
        elif not a.id:
            raise SystemExit(f"unpointed.py {a.cmd}: an entry id is required")
        else:
            row = next((r for r in _rows(day, today)
                        if str(r.get("id")) == str(a.id) and r.get("type") == "entry"), None)
            if row is None:
                out = {"ok": False, "error": f"no entry {a.id} on {target.isoformat()}"}
            elif row.get("running"):
                out = {"ok": False, "error": "entry is still running"}
            elif row.get("logged") or str(a.id) in _logged_ids(target):
                out = {"ok": True, "already": True}
            elif a.cmd == "zero":
                out = _zero(row, day, target)
            else:
                out = _http("/api/log", log_body(row, day, points=a.points, kid=a.kid))
                if a.points is None and a.kid is None:
                    out = apply_rules(
                        row, out,
                        lambda r, pts: _http("/api/log", log_body(r, day, points=pts)),
                        lambda r: _zero(r, day, target))
    except (urllib.error.URLError, OSError, RuntimeError, ValueError) as e:
        print(json.dumps({"ok": False, "error": f"janus-mobile on {BASE}: {e}"}, ensure_ascii=False))
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=1 if a.cmd == "list" else None))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
