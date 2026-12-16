#!/usr/bin/env python3
"""del.py: delegate a task to a person and schedule JM's check-in (/del).

JM 2026-12-16. `/del jc>EL 14` = hand dtd row `jc` to Eldon Lei, I check in
14 days. The outcome stays the main task: it keeps the points and only JM
closes it. What /del does to it:

  marker     the person's emoji (staff) or `>EL` (everyone else) leads the name
  follow-up  a subtask `follow up with Eldon (5) [10]`, labelled `waiting` +
             `d359/<slug>` + the parent's domain labels
  dates      the day typed is JM's check-in. Parent and follow-up both get it,
             because dtd shows an input only when it and its parent are due
  points     completing an input takes its 分 off the parent (lib/dtd_groups),
             so the parent's [N] goes up by 10 with each follow-up created:
             check-ins are paid on top of the outcome, not out of it
  record     the person's d359 file gets a `## Delegated` section (Open /
             Landed tables) between del:start / del:end markers, rebuilt from
             Todoist on every run

People come from the "## People emoji" table in h335/f693/f693.md.

Usage (one argument string, as JM typed it after /del):
    del.py "jc>EL 14"            row jc to EL, check in 14 days (default 7)
    del.py "jc>EL 12/30"         check on a date
    del.py "jc>chris 14 by 1/4"  staff by name or emoji; their deadline 1/4
    del.py "jc 7"                next check on a task already delegated
    del.py ">EL draft the handover doc [60] 14"   new outcome, then delegate
    del.py ""  |  del.py ">EL"   list open delegations (all / one person)
    del.py --add-person "Eldon Lei" EL [--group i9] [--slug eldon-lei]
Flags: --dry-run (no writes), --no-git.
Prints one JSON object; `status` is ok / list / ask / error.

Not here on purpose: no hook creates the next follow-up when one is closed.
The parent is due that day, so it sits in dtd with its marker until JM closes
it or runs `/del <code> <days>` again.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

HOME = Path.home()
REPO = HOME / "i446-monorepo"
sys.path.insert(0, str(REPO / "lib"))

VAULT = HOME / "vault"
PEOPLE_DOC = VAULT / "h335" / "f693" / "f693.md"
PEOPLE_HEAD = "## People emoji"
D359 = VAULT / "d359"
TASK_URL = "https://app.todoist.com/app/task/{}"
FOLLOW_MIN, FOLLOW_PTS, DEFAULT_DAYS = 5, 10, 7
WAITING, GROUP, NOHUB = "waiting", "grp", "nohub"
HUB_LABELS = {"m5x2", "hub"}                       # hubsync mirrors these; the follow-up must opt out
NOT_DOMAIN = {WAITING, GROUP, NOHUB, "agent", "hub", "posthoc"}
START, END = "<!-- del:start (written by /del; edit in Todoist, not here) -->", "<!-- del:end -->"
DEL_LINE = re.compile(r"^del: (?P<name>.+?) \((?P<marker>[^)]+)\) · asked (?P<asked>\d{4}-\d\d-\d\d)"
                      r" · check (?P<check>\d+)(?: · deadline (?P<deadline>\d{4}-\d\d-\d\d))?\s*$", re.M)
CODE_MARK = re.compile(r"^>([A-Z0-9]{2})\s+")
FOLLOW_RE = re.compile(r"^follow up with\b", re.I)
DATED = re.compile(r"^(?:#{1,3}\s*)?\d{4}[.\-]\d\d[.\-]\d\d\b")


# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------

def read_people(doc: str) -> list[dict]:
    """Rows of the People table: name, emoji, code, group, slug."""
    if PEOPLE_HEAD not in doc:
        return []
    out = []
    for ln in doc[doc.index(PEOPLE_HEAD):].splitlines()[1:]:
        if ln.startswith("## "):
            break
        if not ln.startswith("|"):
            continue
        c = [x.strip() for x in ln.strip().strip("|").split("|")]
        if len(c) < 5 or c[0].lower() == "person" or set(c[0]) <= set("-: "):
            continue
        out.append({"name": c[0], "emoji": c[1], "code": c[2].upper(), "group": c[3], "slug": c[4]})
    return out


def marker_of(p: dict) -> str:
    return p["emoji"] or (f">{p['code']}" if p["code"] else "")


def first_name(p: dict) -> str:
    return p["name"].split()[0]


def kebab(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def find_person(token: str, people: list[dict]) -> list[dict]:
    """People a token names: emoji, two-letter code, slug, full or first name,
    then a unique first-name prefix. [] unknown, 2+ ambiguous."""
    t = token.strip().lstrip(">").replace("️", "")
    if not t:
        return []
    low = t.lower()
    for test in (lambda p: p["emoji"] and p["emoji"].replace("️", "") == t,
                 lambda p: p["code"] and p["code"] == t.upper(),
                 lambda p: p["slug"] and p["slug"] == low,
                 lambda p: p["name"].lower() == low,
                 lambda p: first_name(p).lower() == low,
                 lambda p: len(low) >= 3 and first_name(p).lower().startswith(low)):
        hits = [p for p in people if test(p)]
        if hits:
            return hits
    return []


def strip_marker(content: str, people: list[dict]) -> tuple[str, dict | None]:
    """(content without a leading person marker, the person it named)."""
    s = content.lstrip()
    m = CODE_MARK.match(s)
    if m:
        who = next((p for p in people if p["code"] == m.group(1)), None)
        return s[m.end():], who
    for p in people:
        e = p["emoji"]
        if e and s.startswith(e):
            return s[len(e):].lstrip("️").lstrip(), p
    return content, None


def add_person_row(doc: str, name: str, mark: str, group: str, slug: str) -> str:
    emoji, code = ("", mark.upper()) if re.fullmatch(r"[A-Za-z0-9]{2}", mark) else (mark, "")
    row = f"| {name} | {emoji} | {code} | {group} | {slug} |"
    i = doc.index(PEOPLE_HEAD)
    lines = doc[i:].splitlines()
    last = max(n for n, ln in enumerate(lines) if ln.startswith("|"))
    lines.insert(last + 1, row)
    return doc[:i] + "\n".join(lines) + "\n"


def set_person_slug(doc: str, name: str, slug: str) -> str:
    out = []
    for ln in doc.splitlines():
        c = [x.strip() for x in ln.strip().strip("|").split("|")] if ln.startswith("|") else []
        if len(c) >= 5 and c[0] == name and not c[4]:
            ln = f"| {c[0]} | {c[1]} | {c[2]} | {c[3]} | {slug} |"
        out.append(ln)
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# d359 file
# ---------------------------------------------------------------------------

def file_slug(path: Path) -> str:
    s = re.sub(r"[-\s]d359$", "", path.stem, flags=re.I)
    return re.sub(r"[\s_]+", "-", s.strip()).lower()


def person_files(root: Path = D359) -> list[Path]:
    """Every person's main doc: top-level files and folder notes."""
    out = [p for p in root.glob("*.md") if re.search(r"d359$", p.stem, re.I)]
    out += [p for p in root.glob("*/*.md") if p.stem == p.parent.name]
    return out


def resolve_file(p: dict, root: Path = D359) -> tuple[Path | None, str, list[Path]]:
    """(file, slug, candidates). A known slug must match exactly; without one,
    the kebab name, then a unique last-name match. Ambiguity returns candidates
    and no file, so nothing is ever created beside an existing doc."""
    files = person_files(root)
    want = p["slug"] or kebab(p["name"])
    hits = [f for f in files if file_slug(f) == want]
    if not hits and not p["slug"]:
        last = kebab(p["name"].split()[-1])
        hits = [f for f in files if last and last in file_slug(f).split("-")]
        if len(hits) > 1:
            return None, want, hits
    if hits:
        notes = [f for f in hits if f.stem == f.parent.name]
        f = (notes or hits)[0]
        return f, file_slug(f), []
    return None, want, []


def new_person_doc(p: dict, today: str) -> str:
    ctx = {"i9": "i9", "m5x2": "m5x2", "xk": "xk87"}.get(p["group"].split(",")[0].strip().lower(), "i9")
    tags = "[d359, h335, i9]" if ctx == "i9" else f"[d359, {ctx}]"
    return (f'---\ntitle: "{p["name"]}"\ndate: {today}\ntype: meeting-note\ntags: {tags}\n'
            f"context: {ctx}\nsource: manual\nstatus: active\nupdated: {today}\n---\n\n")


def parse_section(text: str) -> tuple[list[dict], list[str]]:
    """(open rows as {id, name, asked}, landed table rows verbatim) from an
    existing Delegated section."""
    if START not in text or END not in text:
        return [], []
    body = text[text.index(START):text.index(END)]
    opens, landed, part = [], [], ""
    for ln in body.splitlines():
        if ln.startswith("**Open"):
            part = "open"
        elif ln.startswith("**Landed"):
            part = "landed"
        elif ln.startswith("|") and not set(ln) <= set("|-: ") and not ln.startswith("| Task"):
            if part == "landed":
                landed.append(ln)
            elif part == "open":
                m = re.search(r"\[(.+?)\]\(https://app\.todoist\.com/app/task/(\w+)\)", ln)
                c = [x.strip() for x in ln.strip().strip("|").split("|")]
                if m:
                    opens.append({"id": m.group(2), "name": m.group(1), "asked": c[1] if len(c) > 1 else ""})
    return opens, landed


def render_section(opens: list[dict], landed: list[str]) -> str:
    out = ["## Delegated", START, "**Open**"]
    if opens:
        out += ["| Task | Asked | Next check | Their deadline | Checks |", "|---|---|---|---|---|"]
        out += [f"| [{o['name']}]({TASK_URL.format(o['id'])}) | {o['asked']} | {o['next']} | "
                f"{o['deadline']} | {o['checks']} |" for o in opens]
    else:
        out.append("Nothing open.")
    if landed:
        out += ["", "**Landed**", "| Task | Asked | Landed | Days | Checks |", "|---|---|---|---|---|"] + landed
    out.append(END)
    return "\n".join(out) + "\n"


def place_section(text: str, section: str) -> str:
    """Replace the existing section, or insert it below the profile: before the
    first dated note header (or the `---` rule leading one), else at the end."""
    if START in text and END in text:
        a = text.rfind("## Delegated", 0, text.index(START))
        a = a if a >= 0 else text.index(START)
        b = text.index(END) + len(END)
        return text[:a] + section.rstrip("\n") + text[b:]
    lines = text.splitlines()
    body = 0
    if lines and lines[0].strip() == "---":
        body = next((i + 1 for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)
    at = next((i for i in range(body, len(lines)) if DATED.match(lines[i].strip())), None)
    if at is None:
        return text.rstrip("\n") + "\n\n" + section
    while at > body and lines[at - 1].strip() in ("", "---"):
        at -= 1
    return "\n".join(lines[:at] + ["", section.rstrip("\n"), ""] + lines[at:]) + "\n"


def bump_updated(text: str, today: str) -> str:
    return re.sub(r"(?m)^updated: .*$", f"updated: {today}", text, count=1)


# ---------------------------------------------------------------------------
# Arguments and content
# ---------------------------------------------------------------------------

def parse_when(tok: str, today: date) -> date | None:
    """A bare integer is days from today; M/D or M.D the next such date; ISO as is."""
    tok = tok.strip()
    if re.fullmatch(r"\d{1,3}", tok):
        return today + timedelta(days=int(tok))
    m = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", tok)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.fullmatch(r"(\d{1,2})[/.](\d{1,2})", tok)
    if m:
        try:
            d = date(today.year, int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None
        return d if d >= today else date(today.year + 1, d.month, d.day)
    return None


def parse_args(arg: str, today: date) -> dict:
    """mode: list | delegate | recheck | new, with row, who, text, check, deadline."""
    s = " ".join((arg or "").split())
    out = {"mode": "list", "row": "", "who": "", "text": "", "check": None, "deadline": None, "error": ""}
    if not s:
        return out
    m = re.search(r"\s+by\s+(\S+)$", s)
    if m:
        out["deadline"] = parse_when(m.group(1), today)
        if not out["deadline"] or re.fullmatch(r"\d{1,3}", m.group(1)):
            out["error"] = f"can't read the deadline '{m.group(1)}' (use M/D or YYYY-MM-DD)"
            return out
        s = s[:m.start()]
    head, _, rest = s.partition(" ")
    if head.startswith(">"):
        out["who"] = head[1:]
        if not rest:
            return out if out["who"] else dict(out, error="who? (/del >EL)")
        out["mode"] = "new"
        toks = rest.split(" ")
        when = parse_when(toks[-1], today) if len(toks) > 1 else None
        out["text"] = " ".join(toks[:-1]) if when else rest
        out["check"] = when or today + timedelta(days=DEFAULT_DAYS)
        return out
    if ">" in head:
        out["row"], _, out["who"] = head.partition(">")
        out["mode"] = "delegate"
        if not out["row"] or not out["who"]:
            out["error"] = "usage: /del <row>><person> [days]"
            return out
    else:
        out["row"], out["mode"] = head, "recheck"
    if rest:
        out["check"] = parse_when(rest, today)
        if not out["check"]:
            out["error"] = f"can't read the check-in '{rest}' (days, M/D or YYYY-MM-DD)"
    else:
        out["check"] = today + timedelta(days=DEFAULT_DAYS)
    return out


def child_labels(parent_labels, slug: str) -> list[str]:
    """waiting + the person + the parent's domain labels; opted out of the hub
    mirror when the domain is one hubsync copies (it strips `waiting` there)."""
    dom = [l for l in (parent_labels or [])
           if l and not (l[0].isdigit() or l[0] == "-") and l not in NOT_DOMAIN and not l.startswith("d359/")]
    out = [WAITING, f"d359/{slug}"] + dom
    if HUB_LABELS & set(parent_labels or []):
        out.append(NOHUB)
    return out


def del_line(p: dict, asked: str, check: int, deadline: str | None) -> str:
    return (f"del: {p['name']} ({marker_of(p)}) · asked {asked} · check {check}"
            + (f" · deadline {deadline}" if deadline else ""))


def set_del_line(description: str, line: str) -> str:
    d = description or ""
    if DEL_LINE.search(d):
        return DEL_LINE.sub(line, d, count=1)
    return (d.rstrip() + "\n\n" if d.strip() else "") + line


def short(d: date | str | None) -> str:
    if not d:
        return ""
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return f"{'MTWKFSS'[d.weekday()]} {d.month}/{d.day:02d}"


def display_name(content: str, people: list[dict]) -> str:
    """Task name for the d359 table: no marker, no (N)/[N], no links, no pipes."""
    s, _ = strip_marker(content, people)
    s = re.sub(r"\[\(link\)\]\([^)]*\)|\(\(?\d+\)?\)|[\[【]\d+[\]】](?:\s*@\S+)?|\{\d+\}", "", s)
    return " ".join(s.replace("|", "/").split())


# ---------------------------------------------------------------------------
# Todoist
# ---------------------------------------------------------------------------

class Api:
    """The Todoist calls /del makes; tests pass a fake."""

    def __init__(self):
        import todoist
        self.t = todoist

    def get(self, tid):
        return self.t.get_task(str(tid))

    def update(self, tid, body):
        return self.t._request("POST", f"/tasks/{tid}", body)

    def create(self, **kw):
        return self.t.create_task(**kw)

    def children(self, tid):
        page = self.t._request("GET", f"/tasks?parent_id={tid}&limit=100")
        return page.get("results", []) if isinstance(page, dict) else (page or [])

    def waiting(self):
        return self.t.find_tasks(labels=[WAITING], limit=300)


def resolve_row(row: str) -> tuple[list[str], str]:
    """Task ids a dtd code (or a raw Todoist id) names."""
    if re.fullmatch(r"[A-Za-z0-9]{12,}", row):
        return [row], ""
    import dtd_codes
    import state_paths
    try:
        tasks = dtd_codes.queue_tasks(json.loads(Path(state_paths.TASK_QUEUE).read_text()))
    except (OSError, ValueError) as e:
        return [], f"task queue unreadable: {e}"
    return dtd_codes.lookup(row, tasks), ""


def due_of(t: dict) -> str:
    return ((t or {}).get("due") or {}).get("date", "")[:10]


def open_follow_ups(api: Api, slug: str | None = None) -> list[dict]:
    """Open `waiting` tasks carrying a d359 label (one fetch, filtered here:
    the API only honours the first of two label filters)."""
    out = []
    for t in api.waiting():
        labs = [l for l in t.get("labels", []) if l.startswith("d359/")]
        if labs and (slug is None or f"d359/{slug}" in labs):
            out.append(t)
    return out


def outcome_of(api: Api, follow: dict) -> dict | None:
    """The task a follow-up is about: its parent, or itself when the delegated
    task was already an input (marked in place, no follow-up subtask)."""
    if FOLLOW_RE.match(follow.get("content", "")) and follow.get("parent_id"):
        return api.get(follow["parent_id"])
    return follow


# ---------------------------------------------------------------------------
# The d359 record
# ---------------------------------------------------------------------------

def sync_person(api: Api, p: dict, people: list[dict], today: date, dry: bool) -> dict:
    """Rebuild the person's Delegated section from Todoist. Returns
    {file, slug, created, open, landed, ask?}."""
    path, slug, cands = resolve_file(p)
    if cands:
        return {"ask": f"which d359 file is {p['name']}?", "candidates": [str(c) for c in cands]}
    created = path is None
    if created:
        path = D359 / f"{slug}-d359.md"
    text = new_person_doc(p, today.isoformat()) if created else path.read_text()
    old_open, landed = parse_section(text)
    opens, seen = [], set()
    for f in open_follow_ups(api, slug):
        o = outcome_of(api, f)
        if not o or str(o["id"]) in seen or o.get("checked"):
            continue
        seen.add(str(o["id"]))
        m = DEL_LINE.search(o.get("description") or "")
        opens.append({"id": str(o["id"]), "name": display_name(o["content"], people),
                      "asked": short(m.group("asked")) if m else short((f.get("added_at") or "")[:10] or None),
                      "next": short(due_of(f)), "deadline": short(m.group("deadline")) if m and m.group("deadline") else "",
                      "checks": m.group("check") if m else "1"})
    for r in old_open:                       # rows that left the open set: landed, dropped, or awaiting a re-run
        if r["id"] in seen:
            continue
        o = api.get(r["id"])
        if o is None:
            landed.insert(0, f"| {r['name']} | {r['asked']} | dropped |  |  |")
            continue
        m = DEL_LINE.search(o.get("description") or "")
        checks = m.group("check") if m else ""
        if o.get("checked"):
            done = (o.get("completed_at") or today.isoformat())[:10]
            days = (date.fromisoformat(done) - date.fromisoformat(m.group("asked"))).days if m else ""
            landed.insert(0, f"| {r['name']} | {r['asked']} | {short(done)} | {days} | {checks} |")
        else:
            opens.append({"id": r["id"], "name": r["name"], "asked": r["asked"], "next": "none scheduled",
                          "deadline": short(m.group("deadline")) if m and m.group("deadline") else "",
                          "checks": checks})
    new = bump_updated(place_section(text, render_section(opens, landed)), today.isoformat())
    if not dry and new != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new)
    return {"file": str(path), "slug": slug, "created": created, "open": len(opens), "landed": len(landed),
            "changed": new != text}


def obsidian(path: str) -> str:
    from urllib.parse import quote
    rel = str(Path(path).relative_to(VAULT)).removesuffix(".md")
    return f"obsidian://open?vault=vault&file={quote(rel, safe='')}"


def git_push(paths: list[str], msg: str) -> str:
    """Commit just these files and push. autopush commits the same tree every
    few minutes, so a lock or 'nothing to commit' is normal, never an error."""
    rel = [str(Path(p).relative_to(VAULT)) for p in paths]
    for _ in range(3):
        r = subprocess.run(["git", "-C", str(VAULT), "add", "--"] + rel, capture_output=True, text=True)
        if "index.lock" not in r.stderr:
            break
        time.sleep(2)
    r = subprocess.run(["git", "-C", str(VAULT), "commit", "-q", "-m", msg, "--"] + rel,
                       capture_output=True, text=True)
    if r.returncode != 0:
        return "left for autopush"
    r = subprocess.run(["git", "-C", str(VAULT), "push", "-q"], capture_output=True, text=True)
    return "pushed" if r.returncode == 0 else "committed, push left for autopush"


def hide_today(ids: list[str], check: date, today: date) -> str:
    """Take the rows out of every dtd now. A dtd on another host (JM's runs on
    Straylight, this script on Ix) keeps drawing its own task cache until its
    next Todoist fetch, and the today filter lags minutes behind a due-date
    move; the ctrl-v snooze file is mirrored through the vault and read by dtd
    cli and web on every host, so the rows go at once. Until midnight only: by
    tomorrow the caches agree with Todoist."""
    if check <= today:
        return "due today: left in dtd"
    try:
        sys.path.insert(0, str(REPO / "tools" / "did"))
        import done_session
        now = datetime.now()
        done_session.snooze_until([i for i in ids if i], now.replace(hour=23, minute=59, second=59, microsecond=0), now=now)
        nudge_dtd()
        return "hidden"
    except Exception as e:  # noqa: BLE001 - the delegation itself already landed
        return f"not hidden ({e})"


def nudge_dtd() -> None:
    """Make every dtd re-render now. Its watcher reloads when any file under
    z_ibx/dtd-shared/*/ changes, and scripts/agent-claims-pull.sh copies Ix's
    <host>-prefixed files there every ~2 s (after the snooze mirror, so the
    reload already sees the hidden ids)."""
    import socket
    slug = re.sub(r"[^a-z0-9]+", "-", socket.gethostname().lower()).strip("-")[:24]
    d = VAULT / "z_ibx" / "dtd-shared" / "nudge"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{slug}.txt").write_text(f"{time.time():.3f}\n")


def refresh_dtd() -> None:
    try:
        subprocess.Popen([sys.executable, str(REPO / "tools" / "did" / "did-fast.py"), "--refresh-cache"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def ensure_slug(p: dict, doc: str, dry: bool) -> tuple[str, str]:
    """The person's d359 slug, written back to the People table when it was blank."""
    path, slug, cands = resolve_file(p)
    if cands:
        return "", doc
    if not p["slug"]:
        doc = set_person_slug(doc, p["name"], slug)
        p["slug"] = slug
        if not dry:
            PEOPLE_DOC.write_text(doc)
    return slug, doc


def delegate(api: Api, task: dict, p: dict, people: list[dict], check: date, deadline: date | None,
             today: date, dry: bool) -> dict:
    import dtd_groups
    tid = str(task["id"])
    if (task.get("due") or {}).get("is_recurring"):
        return {"status": "error", "why": "that task is recurring; a recurring task cannot hold a follow-up. Delegate a one-off copy."}
    if task.get("checked"):
        return {"status": "error", "why": "that task is already closed"}
    slug = p["slug"]
    bare, prev = strip_marker(task["content"], people)
    m = DEL_LINE.search(task.get("description") or "")
    asked = m.group("asked") if m and prev and prev["name"] == p["name"] else today.isoformat()
    n_check = int(m.group("check")) if m and prev and prev["name"] == p["name"] else 0
    dl = deadline.isoformat() if deadline else (m.group("deadline") if m else None)
    cd = check.isoformat()
    label = f"d359/{slug}"
    writes: list[str] = []

    if task.get("parent_id"):                # already an input: groups are one level deep, mark it in place
        labels = list(dict.fromkeys(list(task.get("labels") or []) + [WAITING, label]))
        body = {"content": f"{marker_of(p)} {bare}", "labels": labels, "due_date": cd,
                "description": set_del_line(task.get("description") or "", del_line(p, asked, max(n_check, 1), dl))}
        if not dry:
            api.update(tid, body)
        return {"status": "ok", "mode": "in_place", "task": body["content"], "id": tid, "check": cd,
                "person": p["name"], "marker": marker_of(p)}

    kids = [k for k in api.children(tid) if not k.get("checked")]
    mine = [k for k in kids if WAITING in k.get("labels", []) and label in k.get("labels", [])]
    content = f"{marker_of(p)} {bare}"
    if mine:                                  # a check is already scheduled: move it, pay nothing more
        body = {"content": content, "due_date": cd,
                "description": set_del_line(task.get("description") or "", del_line(p, asked, max(n_check, 1), dl))}
        if not dry:
            api.update(tid, body)
            for k in mine:
                api.update(str(k["id"]), {"due_date": cd})
        return {"status": "ok", "mode": "moved", "task": content, "id": tid, "check": cd,
                "person": p["name"], "marker": marker_of(p), "follow_up": str(mine[0]["id"])}

    content = dtd_groups.add_points(content, [(FOLLOW_PTS, None)])
    labels = list(task.get("labels") or [])
    if GROUP not in labels:
        labels.append(GROUP)                  # so the parent's [N] is read live when JM closes it
    body = {"content": content, "labels": labels, "due_date": cd,
            "description": set_del_line(task.get("description") or "", del_line(p, asked, n_check + 1, dl))}
    f_path, _, _ = resolve_file(p)
    f_desc = f"[{p['name']} d359]({obsidian(str(f_path or D359 / (slug + '-d359.md')))})"
    if dl:
        f_desc += f"\nTheir deadline: {dl}"
    follow = {"content": f"follow up with {first_name(p)} ({FOLLOW_MIN}) [{FOLLOW_PTS}]", "parent_id": tid,
              "labels": child_labels(task.get("labels"), slug), "due_date": cd, "description": f_desc}
    fid = ""
    if not dry:
        api.update(tid, body)
        fid = str(api.create(**follow)["id"])
    return {"status": "ok", "mode": "delegated", "task": content, "id": tid, "check": cd,
            "person": p["name"], "marker": marker_of(p), "follow_up": fid, "follow_up_labels": follow["labels"],
            "check_no": n_check + 1, "deadline": dl or ""}


def list_open(api: Api, people: list[dict], who: dict | None) -> dict:
    rows = []
    for f in open_follow_ups(api, who["slug"] if who and who["slug"] else None):
        o = outcome_of(api, f) or f
        slug = next(l[5:] for l in f["labels"] if l.startswith("d359/"))
        p = next((x for x in people if x["slug"] == slug), None)
        if who and p is not who:
            continue
        rows.append({"person": p["name"] if p else slug, "marker": marker_of(p) if p else "",
                     "task": display_name(o["content"], people), "id": str(o["id"]),
                     "check": due_of(f), "check_short": short(due_of(f) or None)})
    rows.sort(key=lambda r: (r["person"], r["check"]))
    return {"status": "list", "rows": rows}


def run(arg: str, *, dry: bool = False, git: bool = True, api: Api | None = None, today: date | None = None) -> dict:
    import daytime
    today = today or daytime.today()
    a = parse_args(arg, today)
    if a["error"]:
        return {"status": "error", "why": a["error"]}
    doc = PEOPLE_DOC.read_text()
    people = read_people(doc)
    api = api or Api()

    who = None
    if a["who"]:
        hits = find_person(a["who"], people)
        if len(hits) != 1:
            return {"status": "ask", "ask": "person", "token": a["who"],
                    "candidates": [f"{marker_of(h)} {h['name']}" for h in hits],
                    "why": (f"'{a['who']}' matches several people" if hits else
                            f"nobody in the People table matches '{a['who']}'. Add them with "
                            f"del.py --add-person \"<Full Name>\" <CODE or emoji> --group <i9|m5x2|XK>, then rerun.")}
        who = hits[0]
    if a["mode"] == "list":
        res = list_open(api, people, who)
        # Listing is also when the d359 records catch up: an outcome JM closed
        # in dtd moves to Landed here, since nothing hooks the close itself.
        touched = []
        for p in ([who] if who else people):
            f, _, _ = resolve_file(p)
            has_rows = any(r["person"] == p["name"] for r in res["rows"])
            if (f and START in f.read_text()) or (has_rows and p["slug"]):
                rec = sync_person(api, p, people, today, dry)
                if rec.get("changed") and rec.get("file"):
                    touched.append(rec["file"])
        if touched and git and not dry:
            res["git"] = git_push(touched, "del: sync delegated records")
        return res

    if a["mode"] == "new":
        spec = importlib.util.spec_from_file_location("todo_fast", REPO / "tools" / "did" / "todo-fast.py")
        tf = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tf)
        parsed = tf.parse(a["text"])
        if not parsed["content"]:
            return {"status": "error", "why": "no task text"}
        if dry:
            task = {"id": "NEW", "content": parsed["content"], "labels": parsed["labels"], "description": ""}
        else:
            task = api.create(content=parsed["content"], labels=parsed["labels"], due_date=a["check"].isoformat())
    else:
        ids, err = resolve_row(a["row"])
        if err:
            return {"status": "error", "why": err}
        if len(ids) != 1:
            return {"status": "ask", "ask": "row", "token": a["row"], "candidates": ids,
                    "why": f"no dtd row has the code '{a['row']}'" if not ids else f"'{a['row']}' is on two rows"}
        task = api.get(ids[0])
        if not task:
            return {"status": "error", "why": f"task {ids[0]} not found in Todoist"}
        if a["mode"] == "recheck":
            _, who = strip_marker(task["content"], people)
            if not who:
                return {"status": "error", "why": "that task has no delegate yet; use /del <row>><person> [days]"}

    slug, doc = ensure_slug(who, doc, dry)
    if not slug:
        _, _, cands = resolve_file(who)
        return {"status": "ask", "ask": "d359", "why": f"which d359 file is {who['name']}?",
                "candidates": [str(c) for c in cands]}
    if dry and a["mode"] == "new":
        res = {"status": "ok", "mode": "delegated", "task": f"{marker_of(who)} {task['content']}", "id": "NEW",
               "check": a["check"].isoformat(), "person": who["name"], "marker": marker_of(who)}
    else:
        res = delegate(api, task, who, people, a["check"], a["deadline"], today, dry)
    if res["status"] != "ok":
        return res
    res["check_short"] = short(res["check"])
    res["dry_run"] = dry
    rec = sync_person(api, who, people, today, dry)
    res["d359"] = rec
    if rec.get("file"):
        res["d359_link"] = obsidian(rec["file"])
    if not dry:
        res["dtd"] = hide_today([res.get("id", ""), res.get("follow_up", "")], date.fromisoformat(res["check"]), today)
        refresh_dtd()
        if git and rec.get("file"):
            res["git"] = git_push([rec["file"], str(PEOPLE_DOC)], f"del: {who['name']} · {display_name(res['task'], people)[:60]}")
    return res


def main(argv: list[str]) -> int:
    dry, git = "--dry-run" in argv, "--no-git" not in argv
    argv = [x for x in argv if x not in ("--dry-run", "--no-git")]
    if argv and argv[0] == "--add-person":
        opts = {"--group": "i9", "--slug": ""}
        rest = argv[1:]
        for k in list(opts):
            if k in rest:
                i = rest.index(k)
                opts[k] = rest[i + 1]
                del rest[i:i + 2]
        if len(rest) != 2:
            print(json.dumps({"status": "error", "why": 'usage: --add-person "Full Name" <CODE or emoji> [--group g] [--slug s]'}))
            return 2
        name, mark = rest
        doc = PEOPLE_DOC.read_text()
        people = read_people(doc)
        code = mark.upper() if re.fullmatch(r"[A-Za-z0-9]{2}", mark) else ""
        clash = [p for p in people if p["name"].lower() == name.lower() or (code and p["code"] == code)
                 or (not code and p["emoji"] == mark)]
        if clash:
            print(json.dumps({"status": "error", "why": f"already taken by {clash[0]['name']}"}, ensure_ascii=False))
            return 2
        if not dry:
            PEOPLE_DOC.write_text(add_person_row(doc, name, mark, opts["--group"], opts["--slug"]))
            if git:
                git_push([str(PEOPLE_DOC)], f"del: add {name}")
        print(json.dumps({"status": "ok", "added": name, "marker": f">{code}" if code else mark}, ensure_ascii=False))
        return 0
    res = run(" ".join(argv), dry=dry, git=git)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["status"] in ("ok", "list") else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
