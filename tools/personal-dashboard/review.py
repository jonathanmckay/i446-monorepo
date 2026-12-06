"""/review: JM Dash's retrospective page (2026-12-06, JM: "I want to use [the
dashboard] mainly for retrospectives, when I can't fit everything in my
brain: What did I do, what did I accomplish?").

Pure functions over plain inputs (facts rows, Todoist completions, goal docs,
Neon day values), so every section is testable without Excel, Toggl, Todoist
or the vault. dashboard.py does the loading and calls build().

Sections, top to bottom: accomplished (completed tasks grouped under the
period's 1g goals), goals (with /1g's verdict), time (minutes by project vs
the same span of the previous period), balances (how far each 2026 Cache row
moved), slipped (repeat deferrals, missed 0n habits, goals with no activity),
words (0s answers, journal, meetings, review docs) and return (分 per hour).
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

VAULT = Path.home() / "vault"
NARRATIVE_DIR = VAULT / "g245" / "5e2"
JOURNAL_DIR = VAULT / "hcmp" / "o314"
MEETING_DIRS = (VAULT / "d357", VAULT / "d358")
REVIEWS_DIR = VAULT / "g245" / "reviews"
DEFER_DIR = VAULT / "z_ibx"
MARK = "<!--1g-->"

PERIODS = ("day", "week", "month", "jmmonth", "quarter")


def _label_month(today: date, offset: int) -> tuple[date, date, date, str]:
    """JM's 4-4-5 label-month (lib/neon/weeks, the month /2s reviews):
    offset 1 = the last complete one, 0 = the one in progress, N = N back.
    → (start Sunday, end Saturday, previous month's start, label)."""
    import sys
    lib = str(Path.home() / "i446-monorepo" / "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    from neon import weeks
    y, m = weeks.last_complete_label_month(today)
    step = 1 - offset          # +1 forward for 0, back offset-1 for N
    for _ in range(abs(step)):
        if step > 0:
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        else:
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    sundays = weeks.label_month_sundays(y, m)
    py, pm = (y - 1, 12) if m == 1 else (y, m - 1)
    return (sundays[0], sundays[-1] + timedelta(days=6),
            weeks.label_month_sundays(py, pm)[0], f"{date(y, m, 1):%b %Y} (4-4-5)")

# Recurring ritual / habit cards: folded into one count, not listed one by one.
HABIT_TAGS = ("@0neon", "@1neon", "@-1neon", "@夜neon", "@5^2₦", "@posthoc")

# Aliases a goal doc or a task label may use for the same domain.
CANON = {"m5c7": "m5x2", "hcbp": "hcb", "hcmp": "hcm", "f693": "i9", "f694": "i9",
         "f695": "i9", "0g": "g245"}

# Toggl project code → 0分 point column label (dashboard POINTS_COLS), for 分/h.
TOGGL_TO_LABEL = {"i9": "i9", "m5x2": "m5", "g245": "个", "hcmc": "媒", "hcmc2": "媒",
                  "hcm": "思", "hcb": "hcb", "hcbp": "hcb", "xk87": "xk", "xk88": "xk",
                  "s897": "社"}

# 2026 Cache rows in 0n whose year formula is Σ daily − target × days
# (0n rows 372/373, read 2026-12-06). ص halves the net and charges only
# logged days; the others charge every past day, and today once logged.
ZERO_N_BALANCES = [
    {"label": "xk88", "sheet": "0n", "col": "AN", "target": 30},
    {"label": "ص", "sheet": "0n", "col": "AP", "target": 50, "scale": 0.5, "logged_only": True},
    {"label": "o314", "sheet": "0n", "col": "AQ", "target": 15},
    {"label": "冥想", "sheet": "0n", "col": "AR", "target": 10},
    {"label": "其他人", "sheet": "0n", "col": "AS", "target": 5},
]
# 0n habit columns checked for misses (row 1 = name, row 2 = 分).
HABIT_COLS = ["D", "E", "F", "G", "H", "I", "J", "K", "L", "M", "N", "O", "P", "Q", "R",
              "S", "T", "U", "V", "W", "X", "Y", "Z", "AA", "AB", "AC", "AD", "AE"]

STOPWORDS = {"thing", "need", "needed", "with", "that", "this", "from", "have", "done",
             "make", "more", "less", "good", "week", "days", "before", "after", "into",
             "sent", "send", "each", "every", "until", "about", "their", "them", "then",
             "than", "what", "when", "will", "your", "today", "tomorrow"}
POINTS_GOAL_RX = re.compile(r"^\s*(\d[\d,]*)\s*分\s*$")
VALUE_RX = re.compile(r"\[(\d+)\]")


# ── windows ──────────────────────────────────────────────────────────────────

def week_start(d: date) -> date:
    return d - timedelta(days=(d.weekday() + 1) % 7)  # Sunday-start, like /1s


def _add_month(d: date, n: int) -> date:
    m0 = d.month - 1 + n
    return date(d.year + m0 // 12, m0 % 12 + 1, 1)


def window(period: str, offset: int, today: date, start: date | None = None,
           end: date | None = None) -> dict:
    """The period `offset` steps back from the one holding `today` (0 = this
    one), or an explicit [start, end] (for /2s's 4-4-5 months). `prev_*` is
    the same number of elapsed days at the start of the previous period, so a
    period still in progress is compared like for like."""
    offset = max(0, int(offset or 0))
    if start and end and start <= end:
        s, e = start, end
        prev_s = s - timedelta(days=(e - s).days + 1)
        label = f"{s:%-m/%-d} – {e:%-m/%-d/%y}"
    elif period == "day":
        s = e = today - timedelta(days=offset)
        prev_s = s - timedelta(days=1)
        label = f"{s:%a %-m/%-d/%y}"
    elif period == "jmmonth":
        s, e, prev_s, label = _label_month(today, offset)
    elif period == "month":
        s = _add_month(today.replace(day=1), -offset)
        e = _add_month(s, 1) - timedelta(days=1)
        prev_s = _add_month(s, -1)
        label = f"{s:%b %Y}"
    elif period == "quarter":
        q0 = today.replace(day=1, month=3 * ((today.month - 1) // 3) + 1)
        s = _add_month(q0, -3 * offset)
        e = _add_month(s, 3) - timedelta(days=1)
        prev_s = _add_month(s, -3)
        label = f"{s.year} Q{(s.month - 1) // 3 + 1}"
    else:  # week
        s = week_start(today) - timedelta(weeks=offset)
        e = s + timedelta(days=6)
        prev_s = s - timedelta(days=7)
        label = f"{s:%-m/%-d} – {e:%-m/%-d/%y}"
    last = min(e, today)
    elapsed = max(0, (last - s).days)
    return {"period": period, "offset": offset, "start": s.isoformat(), "end": e.isoformat(),
            "last": last.isoformat(), "label": label, "in_progress": e > today,
            "prev_start": prev_s.isoformat(),
            "prev_end": (prev_s + timedelta(days=elapsed)).isoformat()}


def days_between(start: str, end: str) -> list[str]:
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    return [(s + timedelta(days=i)).isoformat() for i in range((e - s).days + 1)]


# ── goals (2g+1g narrative doc) ──────────────────────────────────────────────

def _indent(line: str) -> int:
    x = line.expandtabs(4)
    return len(x) - len(x.lstrip())


def _heading_rx(sun: date, sat: date) -> re.Pattern:
    a, b = f"{sun:%b} {sun.day}", f"{sat:%b} {sat.day}"
    return re.compile(rf"^\s*-\s*\**\s*{re.escape(a)}\s*[–—-]+\s*{re.escape(b)}\b")


def parse_week(lines: list[str], sun: date) -> list[dict]:
    """[{domain, text, verdict, week}] for one Sun-Sat block of a narrative
    doc (same shape tools/1g/1g_review.parse_week_goals reads), with /1g's
    `<!--1g-->` verdict sub-bullet attached to the goal above it."""
    sat = sun + timedelta(days=6)
    rx = _heading_rx(sun, sat)
    start = next((i for i, l in enumerate(lines) if rx.search(l)), None)
    if start is None:
        return []
    base = _indent(lines[start])
    goals, domain, dom_indent = [], None, None
    for l in lines[start + 1:]:
        if not l.strip():
            continue
        ind = _indent(l)
        if ind <= base or l.lstrip().startswith("#"):
            break
        text = l.strip().lstrip("-*").strip()
        if MARK in l:
            if goals and ind > goals[-1]["_ind"]:
                goals[-1]["verdict"] = text.replace(MARK, "").strip()
            continue
        if domain is None or ind <= dom_indent:
            domain, dom_indent = (text.split()[0] if text else ""), ind
            continue
        if text:
            goals.append({"domain": CANON.get(domain, domain), "text": text, "verdict": None,
                          "week": sun.isoformat(), "_ind": ind})
    for g in goals:
        g.pop("_ind")
    return goals


def goals_for(start: str, end: str, read_doc=None) -> list[dict]:
    """Goals of every Sun-Sat week overlapping [start, end], each from the
    narrative doc of the month its Sunday falls in (as /1g files them)."""
    read_doc = read_doc or _read_doc
    out = []
    sun = week_start(date.fromisoformat(start))
    while sun <= date.fromisoformat(end):
        lines = read_doc(NARRATIVE_DIR / f"{sun:%Y-%m}-2g-1g-narrative.md")
        if lines:
            out += parse_week(lines, sun)
        sun += timedelta(days=7)
    return out


def _read_doc(p: Path) -> list[str]:
    try:
        return p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def words_of(text: str) -> set[str]:
    """Significant words: lowercase latin words of 4+ letters minus stopwords
    and annotations, plus CJK runs of 2+."""
    text = re.sub(r"\{\d+\}|\(\d+\)|\[\d+\]|@[\w#^₦-]+|<!--.*?-->", " ", text or "").lower()
    latin = {w for w in re.findall(r"[a-z][a-z0-9']{3,}", text) if w not in STOPWORDS}
    cjk = set(re.findall(r"[一-鿿]{2,}", text))
    return latin | cjk


def task_domains(content: str, project: str = "") -> set[str]:
    doms = {project} | set(re.findall(r"@([\w#^₦-]+)", content or ""))
    return {CANON.get(d, d) for d in doms if d and d.lower() != "inbox"}


def is_points_goal(text: str) -> bool:
    return bool(POINTS_GOAL_RX.match(text or ""))


def match_goal(task: dict, goals: list[dict]) -> int | None:
    """Index of the goal a task serves: a keyword in common within the same
    domain, or two in common across domains; else the domain's 分 goal;
    else None."""
    tw, doms = words_of(task["name"]), task.get("domains") or set()
    best, best_score = None, 0
    for i, g in enumerate(goals):
        if is_points_goal(g["text"]):
            continue
        common = len(tw & g["_words"])
        same = g["domain"] in doms
        if (same and common >= 1) or common >= 2:
            score = common + (2 if same else 0)
            if score > best_score:
                best, best_score = i, score
    if best is not None:
        return best
    for i, g in enumerate(goals):
        if is_points_goal(g["text"]) and g["domain"] in doms:
            return i
    return None


# ── accomplished ─────────────────────────────────────────────────────────────

def is_habit(content: str) -> bool:
    return any(t in (content or "") for t in HABIT_TAGS)


def clean_name(content: str) -> str:
    """Display name: labels and (min) / [分] / {0g} annotations dropped."""
    s = re.sub(r"\s*@[\w#^₦-]+", "", content or "")
    s = re.sub(r"\s*(\(\d+\)|\[\d+\]|\{\d+\})", "", s)
    return " ".join(s.split())


def accomplished(completions: list[dict], facts: list[dict], goals: list[dict]) -> dict:
    """Completed tasks with their 分 (Σ points facts carrying the task id,
    else the [N] in the name) and minutes (time facts linked to the task),
    grouped under the goal each serves, groups and tasks sorted by 分."""
    fen, mins = defaultdict(float), defaultdict(float)
    for f in facts:
        if not f.get("task"):
            continue
        if f["kind"] == "points":
            fen[f["task"]] += f.get("fen") or 0
        elif f["kind"] == "time":
            mins[f["task"]] += f.get("minutes") or 0
    for g in goals:
        g["_words"] = words_of(g["text"])
    tasks, habits = {}, {"count": 0, "fen": 0.0}
    for c in completions:
        content = c.get("content") or ""
        if content.startswith("deferred:"):
            continue
        tid = str(c.get("task_id") or c.get("id") or "")
        if is_habit(content):
            habits["count"] += 1
            continue
        t = tasks.get(tid)
        if t is None:
            m = VALUE_RX.search(content)
            t = tasks[tid] = {"task": tid, "name": clean_name(content),
                              "domains": task_domains(content, c.get("project") or ""),
                              "fen": None, "minutes": round(mins.get(tid, 0)), "n": 0,
                              "_value": int(m.group(1)) if m else 0, "day": c.get("day")}
        t["n"] += 1
    habit_ids = {str(c.get("task_id") or c.get("id") or "") for c in completions
                 if is_habit(c.get("content") or "")}
    habits["fen"] = round(sum(fen[t] for t in habit_ids if t in fen))
    for tid, t in tasks.items():
        t["fen"] = round(fen[tid]) if tid in fen else t["_value"] * t["n"]
        t["fen_source"] = "ledger" if tid in fen else "name"
    groups: dict = {}
    for t in tasks.values():
        gi = match_goal(t, goals)
        if gi is not None:
            key, title, dom = f"g{gi}", goals[gi]["text"], goals[gi]["domain"]
        else:
            dom = sorted(t["domains"])[0] if t["domains"] else ""
            key, title = "other", "other"
        grp = groups.setdefault(key, {"goal": title, "domain": dom if key != "other" else "",
                                      "goal_index": gi, "tasks": [], "fen": 0, "minutes": 0})
        grp["tasks"].append(t)
        grp["fen"] += t["fen"]
        grp["minutes"] += t["minutes"]
    for grp in groups.values():
        grp["tasks"].sort(key=lambda t: (-t["fen"], t["name"]))
        for t in grp["tasks"]:
            t["domains"] = sorted(t["domains"])
            t.pop("_value", None)
    ordered = sorted(groups.values(), key=lambda g: (g["goal"] == "other", -g["fen"]))
    for g in goals:
        g.pop("_words", None)
    return {"groups": ordered, "habits": habits, "count": len(tasks),
            "fen": round(sum(t["fen"] for t in tasks.values())),
            "minutes": round(sum(t["minutes"] for t in tasks.values()))}


# ── time, return ─────────────────────────────────────────────────────────────

def _sum_by(facts, kind, field, start, end, key="project"):
    out = defaultdict(float)
    for f in facts:
        if f["kind"] == kind and start <= f["day"] <= end:
            out[f.get(key) or "?"] += f.get(field) or 0
    return out


def time_delta(cur: list[dict], prev: list[dict], w: dict) -> list[dict]:
    a = _sum_by(cur, "time", "minutes", w["start"], w["end"])
    b = _sum_by(prev, "time", "minutes", w["prev_start"], w["prev_end"])
    rows = [{"project": p, "minutes": round(a.get(p, 0)), "prev": round(b.get(p, 0)),
             "delta": round(a.get(p, 0) - b.get(p, 0))} for p in set(a) | set(b)]
    return sorted((r for r in rows if r["minutes"] or r["prev"]), key=lambda r: -r["minutes"])


def returns(cur: list[dict], prev: list[dict], w: dict) -> list[dict]:
    """分 per hour by 0分 label: points facts over the label's Toggl minutes."""
    def one(facts, s, e):
        pts = _sum_by(facts, "points", "fen", s, e)
        mins = defaultdict(float)
        for p, m in _sum_by(facts, "time", "minutes", s, e).items():
            if p in TOGGL_TO_LABEL:
                mins[TOGGL_TO_LABEL[p]] += m
        return pts, mins
    pa, ma = one(cur, w["start"], w["end"])
    pb, mb = one(prev, w["prev_start"], w["prev_end"])

    def rate(p, m):
        return round(p / (m / 60)) if m >= 1 else None
    rows = []
    for lab in sorted(set(pa) | set(pb), key=lambda k: -pa.get(k, 0)):
        rows.append({"label": lab, "fen": round(pa.get(lab, 0)), "hours": round(ma.get(lab, 0) / 60, 1),
                     "rate": rate(pa.get(lab, 0), ma.get(lab, 0)),
                     "prev_rate": rate(pb.get(lab, 0), mb.get(lab, 0))})
    return rows


# ── balances ─────────────────────────────────────────────────────────────────

def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def balance_delta(values: dict, card: dict, start: str, end: str, today: str):
    """How far a Cache balance (Σ logged − target × counted days) moved over
    [start, end]: same day-counting as dashboard._target_balance (and 0n's
    year formulas). Days before the card's first logged day (or `since`)
    are not charged. None when nothing in the window can be computed."""
    days = sorted(d for d in values if start <= d <= min(end, today))
    if not days:
        return None
    since = card.get("since") or next((d for d in sorted(values) if _num(values[d])), None)
    if since is None:
        return 0.0
    total, n = 0.0, 0
    for d in days:
        if d < since:
            continue
        v = _num(values.get(d))
        if card.get("workdays") and date.fromisoformat(d).weekday() >= 5:
            total += v or 0.0
            continue
        if card.get("logged_only"):
            n += 1 if v is not None else 0
        elif d < today or v:
            n += 1
        total += v or 0.0
    return round((total - card["target"] * n) * card.get("scale", 1), 1)


# ── slipped ──────────────────────────────────────────────────────────────────

def read_defer_rows(log_dir: Path = DEFER_DIR) -> list[list[dict]]:
    out = []
    for p in sorted(log_dir.glob("defer-log-*.jsonl")):
        rows = []
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get("id"):
                    rows.append(r)
        except OSError:
            continue
        out.append(rows)
    return out


def repeat_deferrals(files: list[list[dict]], start: str, end: str, min_n: int = 2) -> list[dict]:
    """Tasks defer-fast moved `min_n`+ times with the move dated in [start,
    end]. An undo tombstone takes back that task's latest deferral in the
    same host file (lib/defer_log: undo writes on the host that deferred)."""
    by_id: dict = defaultdict(list)
    for rows in files:
        live: dict = defaultdict(list)
        for r in rows:
            tid = str(r["id"])
            if r.get("undo"):
                if live[tid]:
                    live[tid].pop()
                continue
            live[tid].append(r)
        for tid, l in live.items():
            by_id[tid] += l
    out = []
    for tid, l in by_id.items():
        inw = [r for r in l if start <= (r.get("day") or "") <= end]
        if len(inw) >= min_n:
            inw.sort(key=lambda r: r.get("day") or "")
            out.append({"task": tid, "name": clean_name(inw[-1].get("content") or ""),
                        "n": len(inw), "target": inw[-1].get("target")})
    return sorted(out, key=lambda r: (-r["n"], r["name"]))


ACTIVE_LOOKBACK = 28


def missed_habits(rows: dict, names: dict, worth: dict, days: list[str], today: str) -> list[dict]:
    """0n habit columns left blank (or 0) on past days of the window. `rows`
    may reach ACTIVE_LOOKBACK days further back: a habit with no mark at all
    in that span is dormant (cpap, i444 in 2026-12) and not reported."""
    past = [d for d in days if d < today and d in rows]
    out = []
    for col, name in names.items():
        if not any(_num(r.get(col)) for r in rows.values()):
            continue
        miss = [d for d in past if not _num(rows[d].get(col))]
        if miss and name:
            w = _num(worth.get(col)) or 0
            out.append({"habit": str(name).strip(), "missed": len(miss), "of": len(past),
                        "fen": round(len(miss) * w)})
    return sorted(out, key=lambda r: (-r["fen"], -r["missed"]))


# ── words ────────────────────────────────────────────────────────────────────

_FM_RX = re.compile(r"^(\w+):\s*(.*)$")


def frontmatter(p: Path) -> dict:
    try:
        with open(p, encoding="utf-8") as f:
            head = [next(f, "") for _ in range(20)]
    except OSError:
        return {}
    if not head or head[0].strip() != "---":
        return {}
    out = {}
    for line in head[1:]:
        if line.strip() == "---":
            break
        m = _FM_RX.match(line.strip())
        if m:
            out[m.group(1)] = m.group(2).strip().strip('"')
    return out


def journal_entries(start: str, end: str, root: Path = JOURNAL_DIR) -> list[dict]:
    out = []
    for y in range(int(start[:4]), int(end[:4]) + 1):
        for p in sorted((root / str(y)).glob("*.md")):
            if p.stem == str(y):
                continue
            fm = frontmatter(p)
            d = str(fm.get("date") or "")[:10]
            if start <= d <= end:
                out.append({"day": d, "title": fm.get("title") or p.stem, "path": str(p)})
    return sorted(out, key=lambda r: r["day"])


_MEETING_RX = re.compile(r"^(\d{4})\.(\d{2})\.(\d{2})-")


def meetings(start: str, end: str, roots=MEETING_DIRS) -> list[dict]:
    out = []
    for root in roots:
        if not root.is_dir():
            continue
        for p in root.rglob("*.md"):
            m = _MEETING_RX.match(p.name)
            if not m:
                continue
            d = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
            if start <= d <= end:
                title = frontmatter(p).get("title") or p.stem[11:].replace("-", " ")
                out.append({"day": d, "title": title, "path": str(p)})
    return sorted(out, key=lambda r: (r["day"], r["title"]))


_RANGE_RX = re.compile(r"(\d{4}-\d{2}-\d{2})\s*[–—-]+\s*(\d{4}-\d{2}-\d{2})")


def review_docs(start: str, end: str, root: Path = REVIEWS_DIR) -> list[dict]:
    """g245/reviews files about the window: a `week:`/`month:` range that
    overlaps it, else a `date:` inside it."""
    out = []
    for p in sorted(root.glob("*.md")) if root.is_dir() else []:
        fm = frontmatter(p)
        span = _RANGE_RX.search(fm.get("week") or fm.get("month") or "")
        if span:
            hit = span.group(1) <= end and span.group(2) >= start
        else:
            hit = start <= str(fm.get("date") or "")[:10] <= end
        if hit:
            out.append({"title": fm.get("title") or p.stem, "path": str(p), "name": p.stem})
    return out


def zero_s(rows: dict) -> list[dict]:
    """0s897 answers by day: E title, G gratitude, H win, I learning."""
    out = []
    for d in sorted(rows):
        r = rows[d] or {}
        vals = {k: str(r.get(c) or "").strip() for k, c in
                (("title", "E"), ("gratitude", "G"), ("win", "H"), ("learning", "I"))}
        if any(vals.values()):
            out.append({"day": d, **vals})
    return out


# ── assemble ─────────────────────────────────────────────────────────────────

def goal_status(goals: list[dict], acc: dict) -> list[dict]:
    hits = defaultdict(lambda: [0, 0])
    for grp in acc["groups"]:
        if grp.get("goal_index") is not None:
            hits[grp["goal_index"]][0] += len(grp["tasks"])
            hits[grp["goal_index"]][1] += grp["fen"]
    out = []
    for i, g in enumerate(goals):
        n, fen = hits.get(i, (0, 0))
        out.append({**g, "tasks": n, "fen": fen})
    return out


def detail(facts: list[dict], metric: str, grain: str, bucket: str, group_by: str,
           key: str | None, filters: dict | None, bucket_of) -> list[dict]:
    """The facts behind one bar segment of the slice chart: same metric,
    bucket and group value, same project/source filters."""
    kind = "points" if metric == "points" else "time"
    dim = {"project": lambda f: f.get("project"), "source": lambda f: f.get("surface"),
           "tool": lambda f: f.get("via") or "?"}
    filters = {k: set(v) for k, v in (filters or {}).items() if v}
    out = []
    for f in facts:
        if f["kind"] != kind:
            continue
        if bucket and bucket_of({"day": f["day"], "ts": f.get("ts")}, grain) != bucket:
            continue
        if key is not None and key != "" and dim[group_by](f) != key:
            continue
        if any(dim[k](f) not in allowed for k, allowed in filters.items()):
            continue
        out.append(f)
    return sorted(out, key=lambda f: (f["day"], f.get("ts") or ""))
