#!/usr/bin/env python3
"""0l coverage: how well one day's tasks, time and agent notes line up.

JM 2026-12-08: "Can we make it so that 0l also runs a report on coverage -
tasks -> time, time -> tasks, tasks -> ai notes / link".

Three directions for one local day (default: yesterday, the day 0s reviews):

  tasks→time   every non-recurring Todoist task completed that day: did it get
               Toggl time? Covered by a task_entries link, an estimate-ledger
               close with jm_min > 0, or a same-day entry whose description
               matches the task name.
  time→tasks   every Toggl entry that day, minus 睡觉 and ritual entries: does
               it map to a task? Covered by a task_entries link, or a name
               match against that day's completed tasks, completed habits
               (z_ibx/completed-archive) or any open task. Weighted by minutes.
  tasks→notes  every completed task: a 😈 comment (agent_claims' Stop-hook
               turn note) or a URL in its name or description.

Excluded everywhere: defer markers ("deferred: ..."), points-log cards
("250 分 ...") and ritual cards/entries (RITUALS). "😈 1g: ..." weekly-goal
cards are kept for tasks→notes but not for tasks→time: their time is booked
under the work, not the goal. Recurring habits never reach Todoist's completed
list, so they are not in the task side at all (they do count as targets for
time→tasks).

Read-only on Todoist and Toggl. Writes only the vault report:
~/vault/i156/daily/YYYY/MM-DD-coverage.md (beside the 0r time record).

  coverage.py [YYYY-MM-DD] [--summary] [--no-write] [--json]
"""
from __future__ import annotations

import argparse
import ast
import concurrent.futures as _cf
import datetime as _dt
import importlib.util
import json
import os
import re
import sys
import urllib.parse
from pathlib import Path

MONO = Path.home() / "i446-monorepo"
VAULT = Path.home() / "vault"
LIB = MONO / "lib"
REPORT_DIR = VAULT / "i156" / "daily"
ARCHIVE_DIR = VAULT / "z_ibx" / "completed-archive"
SLACK_H = 3                           # match across midnight within this many hours
DEADLINE_S = 60                       # the child the 0s form spawns kills itself after this
SLEEP_PROJECT_ID = 108358083          # 睡觉
NOTE_PREFIX = "😈"                    # agent_claims.NOTE_PREFIX, stripped
URL_RE = re.compile(r"https?://\S+")
POINTS_LOG_RE = re.compile(r"^\s*\d+(?:\.\d+)?\s*分")
DEFER_RE = re.compile(r"^\s*deferred:", re.I)
GOAL_RE = re.compile(r"^\s*(?:😈\s*)?\d?g:", re.I)        # "😈 1g: ..." goal cards
WEEKDAY = "MTWKFSS"                   # JM: one letter, Thursday is K
RITUALS = {"-1g", "-1l", "-1t", "-1ibx", "-1n", "-2n", "-2g", "0l", "0g", "0t", "0s", "0r",
           "s سمش", "ص", "salah"}
STOP = {"a", "an", "the", "to", "for", "of", "and", "in", "on", "with", "my", "at", "is",
        "or", "by", "from", "up", "it", "do", "be", "jm"}
TOP = 3                               # misses per direction in the summary


# ── matching ──────────────────────────────────────────────────────────────
_ANNOT_RE = re.compile(r"[\[\(\{「][^\]\)\}」]*[\]\)\}」]")
_TOKEN_RE = re.compile(r"(?<!\S)[@#]\S+")


def key(s: str) -> str:
    """estimate_ledger.key(): no (N) [N] {N}, 😈, @code, #tag; lowercased,
    whitespace squeezed. Plus 「N」 and a leading "1g:" goal prefix."""
    s = _ANNOT_RE.sub("", (s or "").replace("😈", ""))
    s = re.sub(r"^\s*\d?g:\s*", "", s, flags=re.I)
    return " ".join(_TOKEN_RE.sub("", s).split()).lower()


def words(s: str) -> set[str]:
    return {w for w in re.findall(r"\w+", key(s)) if w not in STOP}


_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]+")


def _contains(short: str, long: str) -> bool:
    if _CJK_RE.fullmatch(short):    # Chinese has no word boundaries
        return short in long
    return bool(re.search(r"(?<!\w)" + re.escape(short) + r"(?!\w)", long))


def matches(a: str, b: str) -> bool:
    """Same work? Exact key; or the shorter key (4+ chars) inside the longer
    at word boundaries; or 2+ shared content words covering 60% of the
    shorter name. Deliberately strict: a false hit hides a real miss."""
    ka, kb = key(a), key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    short, long = (ka, kb) if len(ka) <= len(kb) else (kb, ka)
    if (len(short) >= 4 or (len(short) >= 2 and _CJK_RE.fullmatch(short))) and _contains(short, long):
        return True
    wa, wb = words(a), words(b)
    shared = wa & wb
    return len(shared) >= 2 and len(shared) >= 0.6 * min(len(wa), len(wb))


def is_ritual(name: str) -> bool:
    return key(name) in RITUALS


def task_excluded(name: str) -> bool:
    return bool(DEFER_RE.match(name or "") or POINTS_LOG_RE.match(key(name) or "")
                or is_ritual(name))


def is_goal(name: str) -> bool:
    return bool(GOAL_RE.match(name or ""))


def entry_excluded(e: dict) -> bool:
    return e.get("project_id") == SLEEP_PROJECT_ID or is_ritual(e.get("description") or "")


def entry_minutes(e: dict, now: float | None = None) -> float:
    d = int(e.get("duration") or 0)
    if d < 0:   # running: -start_epoch
        d = max(0, int((now or _dt.datetime.now().timestamp()) + d))
    return d / 60


def has_note(comments) -> bool:
    return any((c.get("content") or "").lstrip().startswith(NOTE_PREFIX) for c in comments or [])


def has_link(t: dict) -> bool:
    return bool(URL_RE.search((t.get("content") or "") + " " + (t.get("description") or "")))


# ── the report ────────────────────────────────────────────────────────────
def build(day: _dt.date, *, completed: list, entries: list, open_tasks: list = (),
          habits: list = (), links: dict | None = None, entry_tasks: dict | None = None,
          ledger: dict | None = None, comments: dict | None = None,
          near_completed: list = (), near_entries: list = (),
          now: float | None = None) -> dict:
    """Pure: everything fetched is passed in.

    completed     Todoist completed items {id, content, description, note_count}
    entries       Toggl entries that started on `day` (v9 shape)
    open_tasks    open Todoist tasks {id, content}
    habits        names of habits completed that day (completed-archive)
    links         task id -> [Toggl entry ids]   (task_entries)
    entry_tasks   Toggl entry id -> task id       (task_entries)
    ledger        task id -> jm_min               (estimate_ledger, > 0 only)
    comments      task id -> [comment dicts]      (only tasks with note_count)
    near_*        completions / entries within SLACK_H of either midnight:
                  match targets only (work split at 23:59/00:00, a task
                  closed at 00:30), never counted in the denominators
    open tasks match on the exact key only: hundreds of them would make any
    fuzzy rule map nearly every entry.
    """
    links, entry_tasks = links or {}, entry_tasks or {}
    ledger, comments = ledger or {}, comments or {}
    tasks = [t for t in completed if not task_excluded(t.get("content") or "")]
    kept = [e for e in entries if not entry_excluded(e)]

    # tasks → time
    t2t_rows = []
    for t in tasks:
        if is_goal(t.get("content") or ""):
            continue
        tid = str(t.get("id"))
        how = None
        if links.get(tid):
            how = "link"
        elif (ledger.get(tid) or 0) > 0:
            how = "ledger"
        else:
            hit = next((e for e in list(entries) + list(near_entries) if not entry_excluded(e)
                        and matches(t.get("content") or "", e.get("description") or "")), None)
            if hit:
                how = "name"
        t2t_rows.append({"id": tid, "task": key(t.get("content") or "") or t.get("content"),
                         "fen": _fen(t.get("content") or ""), "how": how})

    # time → tasks
    targets = ([("done", t.get("content") or "") for t in list(completed) + list(near_completed)]
               + [("habit", h) for h in habits])
    open_keys = {key(t.get("content") or "") for t in open_tasks} - {""}
    tt_rows = []
    for e in kept:
        desc = e.get("description") or ""
        how = None
        if entry_tasks.get(str(e.get("id"))):
            how = "link"
        else:
            how = next((kind for kind, name in targets if matches(desc, name)), None)
            if not how and key(desc) in open_keys:
                how = "open"
        tt_rows.append({"id": str(e.get("id")), "desc": desc or "(no description)",
                        "start": _hhmm(e.get("start")), "min": entry_minutes(e, now), "how": how})

    # tasks → notes
    tn_rows = []
    for t in tasks:
        tid = str(t.get("id"))
        how = "😈" if has_note(comments.get(tid)) else ("link" if has_link(t) else None)
        tn_rows.append({"id": tid, "task": key(t.get("content") or "") or t.get("content"),
                        "fen": _fen(t.get("content") or ""), "how": how})

    tmin = sum(r["min"] for r in tt_rows)
    tcov = sum(r["min"] for r in tt_rows if r["how"])
    return {
        "day": day.isoformat(),
        "tasks_time": _pct(sum(1 for r in t2t_rows if r["how"]), len(t2t_rows)),
        "time_tasks": _pct(tcov, tmin),
        "tasks_notes": _pct(sum(1 for r in tn_rows if r["how"]), len(tn_rows)),
        "t2t": t2t_rows, "tt": tt_rows, "tn": tn_rows,
        "time_min": round(tmin), "time_cov_min": round(tcov),
        "excluded": {"tasks": len(completed) - len(tasks), "entries": len(entries) - len(kept)},
    }


def _fen(content: str) -> int:
    m = re.findall(r"\[(\d+)\]", content or "")
    return sum(int(v) for v in m)


def _pct(num, den) -> int | None:
    return round(100 * num / den) if den else None


def _hhmm(iso) -> str:
    try:
        return _dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone().strftime("%H:%M")
    except (TypeError, ValueError):
        return "--:--"


def _hm(minutes: float) -> str:
    m = int(round(minutes))
    return "%dh%02dm" % divmod(m, 60) if m >= 60 else "%dm" % m


def _p(v) -> str:
    return "  —" if v is None else "%3d%%" % v


def day_label(day: _dt.date) -> str:
    return "%s %d/%d" % (WEEKDAY[day.weekday()], day.month, day.day)


def summary(r: dict, top: int = TOP) -> str:
    """The few lines the 0s form shows above its fields."""
    day = _dt.date.fromisoformat(r["day"])
    t2t_miss = [x for x in r["t2t"] if not x["how"]]
    agg: dict = {}
    for x in r["tt"]:
        if not x["how"]:
            agg[x["desc"]] = agg.get(x["desc"], 0) + x["min"]   # four "vibing" rows read as one
    tt_miss = sorted(({"desc": d, "min": m} for d, m in agg.items()), key=lambda x: -x["min"])
    tn_miss = [x for x in r["tn"] if not x["how"]]
    n_t2t = len(r["t2t"])

    def _names(xs, f):
        s = " · ".join(f(x) for x in xs[:top])
        if not xs or top <= 0:
            return ""
        return "  " + s + (" +%d" % (len(xs) - top) if len(xs) > top else "")

    miss_fen = sum(x["fen"] for x in t2t_miss)
    lines = [
        "coverage %s" % day_label(day),
        "tasks→time  %s  %d/%d%s%s" % (_p(r["tasks_time"]), n_t2t - len(t2t_miss), n_t2t,
                                       " (%d 分 untimed)" % miss_fen if miss_fen else "",
                                       _names(t2t_miss, lambda x: _short(x["task"]))),
        "time→tasks  %s  %s/%s%s" % (_p(r["time_tasks"]), _hm(r["time_cov_min"]), _hm(r["time_min"]),
                                     _names(tt_miss, lambda x: "%s %s" % (_short(x["desc"]), _hm(x["min"])))),
        "tasks→notes %s  %d/%d" % (_p(r["tasks_notes"]), len(r["tn"]) - len(tn_miss), len(r["tn"])),
    ]
    if r.get("warn"):
        lines.append("! " + "; ".join(r["warn"]))
    return "\n".join(lines)


def _short(s: str, n: int = 22) -> str:
    s = s or ""
    return s if len(s) <= n else s[:n - 1] + "…"


def full(r: dict) -> str:
    """Terminal report: the summary, then every miss."""
    out = [summary(r, top=0)]
    t2t_miss = [x for x in r["t2t"] if not x["how"]]
    tt_miss = sorted((x for x in r["tt"] if not x["how"]), key=lambda x: x["start"])
    tn_miss = [x for x in r["tn"] if not x["how"]]
    if t2t_miss:
        out += ["", "tasks with no time (%d)" % len(t2t_miss)]
        out += ["  %s%s" % (x["task"], "  [%d 分]" % x["fen"] if x["fen"] else "") for x in t2t_miss]
    if tt_miss:
        out += ["", "time with no task (%d)" % len(tt_miss)]
        out += ["  %s %6s  %s" % (x["start"], _hm(x["min"]), x["desc"]) for x in tt_miss]
    if tn_miss:
        out += ["", "tasks with no 😈 note or link (%d)" % len(tn_miss)]
        out += ["  %s" % x["task"] for x in tn_miss]
    ex = r.get("excluded") or {}
    out += ["", "excluded: %d tasks (defer markers, 分 logs, rituals), %d entries (睡觉, rituals)"
            % (ex.get("tasks", 0), ex.get("entries", 0))]
    return "\n".join(out)


def markdown(r: dict) -> str:
    day = _dt.date.fromisoformat(r["day"])
    fm = ["---", "title: coverage %s" % r["day"], "date: %s" % r["day"], "type: report",
          "tags: [i156, 0l, coverage]", "source: tools/0l/coverage.py"]
    for k in ("tasks_time", "time_tasks", "tasks_notes"):
        fm.append("%s: %s" % (k, "null" if r[k] is None else r[k]))
    fm.append("---")
    return "\n".join(fm) + "\n\n```\n" + summary(r) + "\n```\n\n```\n" + full(r) + "\n```\n" + (
        "\nDay %s. Generated %s.\n" % (day_label(day), _dt.datetime.now().strftime("%Y-%m-%d %H:%M")))


def report_path(day: _dt.date, root: Path | None = None) -> Path:
    return (root or REPORT_DIR) / str(day.year) / ("%02d-%02d-coverage.md" % (day.month, day.day))


def write(r: dict, root: Path | None = None) -> Path:
    p = report_path(_dt.date.fromisoformat(r["day"]), root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(".%s.%d.tmp" % (p.name, os.getpid()))
    tmp.write_text(markdown(r), encoding="utf-8")
    os.replace(tmp, p)
    return p


def cached_summary(day: _dt.date, root: Path | None = None) -> tuple[str, float] | None:
    """(summary block, file mtime) from a written report, or None."""
    p = report_path(day, root)
    try:
        text, mtime = p.read_text(encoding="utf-8"), p.stat().st_mtime
    except OSError:
        return None
    m = re.search(r"^```\n(.*?)\n```", text, re.S | re.M)
    return (m.group(1), mtime) if m else None


def cached_line(day: _dt.date, root: Path | None = None) -> str | None:
    """One line from a written report's frontmatter, or None (phone form)."""
    try:
        text = report_path(day, root).read_text(encoding="utf-8")
    except OSError:
        return None
    vals = {}
    for k in ("tasks_time", "time_tasks", "tasks_notes"):
        m = re.search(r"^%s: (\S+)$" % k, text, re.M)
        vals[k] = None if not m or m.group(1) == "null" else int(m.group(1))
    return "coverage %s: tasks→time %s · time→tasks %s · tasks→notes %s" % (
        day_label(day), *(("—" if v is None else "%d%%" % v) for v in vals.values()))


# ── fetching (everything below touches the network or the vault) ─────────
def _todoist():
    if str(LIB) not in sys.path:
        sys.path.insert(0, str(LIB))
    import todoist
    return todoist


def day_window(day: _dt.date, slack_h: float = 0) -> tuple[_dt.datetime, _dt.datetime]:
    """Local midnight to local midnight (system zone, each date's own UTC
    offset, so DST days are 23/25h), widened by slack_h on both sides."""
    start = _dt.datetime(day.year, day.month, day.day).astimezone()
    end = (_dt.datetime(day.year, day.month, day.day) + _dt.timedelta(days=1)).astimezone()
    pad = _dt.timedelta(hours=slack_h)
    return start - pad, end + pad


def _utc(t: _dt.datetime) -> str:
    return t.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _at(iso) -> _dt.datetime | None:
    try:
        t = _dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        return t if t.tzinfo else t.astimezone()
    except (TypeError, ValueError):
        return None


def split_day(items: list, day: _dt.date, field: str) -> tuple[list, list]:
    """(on `day`, near it) by the timestamp in `field`; anything else dropped."""
    lo, hi = day_window(day)
    slo, shi = day_window(day, SLACK_H)
    on, near = [], []
    for it in items:
        t = _at(it.get(field))
        if t is None:
            continue
        if lo <= t < hi:
            on.append(it)
        elif slo <= t < shi:
            near.append(it)
    return on, near


def fetch_completed(day: _dt.date) -> list:
    """Completions in the day widened by SLACK_H; split_day() partitions."""
    td = _todoist()
    since, until = (_utc(t) for t in day_window(day, SLACK_H))
    out, cursor = [], None
    while True:
        path = "/tasks/completed/by_completion_date?since=%s&until=%s&limit=200" % (since, until)
        if cursor:
            path += "&cursor=" + urllib.parse.quote(cursor)
        page = td._request("GET", path) or {}
        out += page.get("items") or []
        cursor = page.get("next_cursor")
        if not cursor:
            return out


def fetch_open() -> list:
    td = _todoist()
    out, cursor = [], None
    for _ in range(20):
        path = "/tasks?limit=200" + ("&cursor=" + urllib.parse.quote(cursor) if cursor else "")
        page = td._request("GET", path) or {}
        out += page.get("results") or []
        cursor = page.get("next_cursor")
        if not cursor:
            break
    return out


def fetch_comments(tasks: list) -> dict:
    td = _todoist()
    want = [str(t["id"]) for t in tasks if (t.get("note_count") or 0) > 0]
    out = {}
    with _cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(td.get_comments, tid): tid for tid in want}
        for f in _cf.as_completed(futs):
            try:
                out[futs[f]] = f.result()
            except Exception:  # noqa: BLE001 -- one bad task is a miss, not a crash
                out[futs[f]] = []
    return out


def fetch_habits(day: _dt.date) -> list:
    try:
        raw = json.loads((ARCHIVE_DIR / ("%s.json" % day.isoformat())).read_text())
        names = raw.get("names")
        return list(ast.literal_eval(names) if isinstance(names, str) else names or [])
    except (OSError, ValueError, SyntaxError, AttributeError):
        return []


def fetch_entries(day: _dt.date) -> list:
    """Through toggl_api.get_entries (store for settled days, live otherwise)."""
    spec = importlib.util.spec_from_file_location(
        "toggl_cli_for_coverage", MONO / "mcp" / "toggl_server" / "toggl_cli.py")
    tc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tc)
    return tc.toggl_api.get_entries(start_date=(day - _dt.timedelta(days=1)).isoformat(),
                                    end_date=(day + _dt.timedelta(days=2)).isoformat()) or []


def fetch_links() -> tuple[dict, dict]:
    if str(LIB) not in sys.path:
        sys.path.insert(0, str(LIB))
    import task_entries
    t2e, e2t = {}, {}
    for r in task_entries.load():
        t2e.setdefault(r["task"], []).append(r["entry"])
        e2t[r["entry"]] = r["task"]
    return t2e, e2t


def fetch_ledger() -> dict:
    spec = importlib.util.spec_from_file_location("estimate_ledger_for_coverage",
                                                  MONO / "tools" / "did" / "estimate_ledger.py")
    el = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(el)
    out = {}
    for r in el.load():
        if r.get("id") and (r.get("jm_min") or 0) > 0:
            out[str(r["id"])] = max(out.get(str(r["id"]), 0), r["jm_min"])
    return out


def gather(day: _dt.date) -> dict:
    """Fetch everything; a failed source becomes a warning, never a crash.
    Todoist completed and Toggl entries are required: without them the
    directions are meaningless, so they raise."""
    warn = []
    with _cf.ThreadPoolExecutor(max_workers=4) as ex:
        f_done = ex.submit(fetch_completed, day)
        f_open = ex.submit(fetch_open)
        f_ent = ex.submit(fetch_entries, day)
        completed, near_completed = split_day(f_done.result(), day, "completed_at")
        f_cmt = ex.submit(fetch_comments, completed)
        entries, near_entries = split_day(f_ent.result(), day, "start")
        try:
            open_tasks = f_open.result()
        except Exception as e:  # noqa: BLE001
            open_tasks, _ = [], warn.append("open tasks unavailable (%s)" % type(e).__name__)
        try:
            comments = f_cmt.result()
        except Exception as e:  # noqa: BLE001
            comments, _ = {}, warn.append("comments unavailable (%s)" % type(e).__name__)
    try:
        links, entry_tasks = fetch_links()
    except Exception:  # noqa: BLE001
        links, entry_tasks = {}, {}
        warn.append("task_entries unavailable")
    try:
        ledger = fetch_ledger()
    except Exception:  # noqa: BLE001
        ledger = {}
        warn.append("estimate ledger unavailable")
    habits = fetch_habits(day)
    if not habits:
        warn.append("no completed-archive for %s" % day.isoformat())
    if day >= _dt.date.today():
        warn.append("day not over")
    r = build(day, completed=completed, entries=entries, open_tasks=open_tasks, habits=habits,
              links=links, entry_tasks=entry_tasks, ledger=ledger, comments=comments,
              near_completed=near_completed, near_entries=near_entries)
    r["warn"] = warn
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="0l coverage report (read-only on Todoist/Toggl)")
    ap.add_argument("date", nargs="?", help="YYYY-MM-DD (default: yesterday)")
    ap.add_argument("--summary", action="store_true", help="print the short summary only")
    ap.add_argument("--no-write", action="store_true", help="do not write the vault report")
    ap.add_argument("--json", action="store_true", help="print the raw result")
    ap.add_argument("--deadline", type=int, default=0,
                    help="kill self after N seconds (the 0s form's background child)")
    a = ap.parse_args(argv)
    if a.deadline > 0:
        import signal
        signal.alarm(a.deadline)   # SIGALRM's default action ends the process
    day = _dt.date.fromisoformat(a.date) if a.date else _dt.date.today() - _dt.timedelta(days=1)
    r = gather(day)
    if not a.no_write:
        try:
            write(r)
        except OSError as e:
            r.setdefault("warn", []).append("report not written (%s)" % e)
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    else:
        print(summary(r) if a.summary else full(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
