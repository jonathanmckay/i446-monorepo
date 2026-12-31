#!/usr/bin/env python3
"""trip.py: lay a trip's prep tasks into Todoist on the right days (/trip).

    python3 trip.py plan "Whistler ski" 2027-01-20 2027-01-25 --label xk87 \
        [--intl] [--kids] [--solo] [--no-childcare] [--tz Vancouver] \
        [--skip id,id] [--parent TASK_ID] [--value N] [--doc PATH] [--dry-run]
    python3 trip.py candidates          # open tasks that look like trip prep

The rows come from the Timeline table in ~/vault/g245/5e0/5e0-travel-protocol.md
(edit them there, not here). Each applicable row becomes a subtask of the
trip's prep task (a /grp group), due S+offset. One trip is one group: a
rerun reuses the doc's trip_parent, and a recurring --parent is replaced by a
one-off outcome with its name and [N] (choose_parent); a day already past lands
today. `daily` rows become one standalone hcbp card per trip day.

The trip doc (i447/i444/<year>/<slug>.md) is created from a template when
missing, and its frontmatter `trip_rows` records every row already created,
so a rerun (say, adding --kids) never recreates a task JM already finished
or deleted.
"""
from __future__ import annotations

import argparse
import datetime as dt
import math
import re
import sys
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
import todoist  # noqa: E402
import task_context  # noqa: E402

VAULT = Path.home() / "vault"
PROTOCOL = VAULT / "g245/5e0/5e0-travel-protocol.md"
TRIP_DIR = VAULT / "i447/i444"
PACKING = "i447/i444/travel-packing-checklist"
TEMPLATE = HERE / "trip-doc-template.md"
DAILY_LABEL = "hcbp"          # domain label and project of the daily check-in
GROUP_LABEL = "grp"
_VALUE = re.compile(r"\[(\d+)\]")


# ---------------------------------------------------------------- timeline

def load_rows(text: str) -> list[dict]:
    """Rows of the '## Timeline' table: id, when, task, n, v, cond."""
    m = re.search(r"^## Timeline.*?$(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m:
        raise SystemExit(f"no '## Timeline' section in {PROTOCOL}")
    rows = []
    for line in m.group(1).splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 6 or cells[0] in ("id", "") or set(cells[0]) <= set("-: "):
            continue
        rid, when, task, n, v, cond = cells
        rows.append({"id": rid, "when": when, "task": task,
                     "n": int(n), "v": int(v), "cond": cond})
    if not rows:
        raise SystemExit(f"Timeline table in {PROTOCOL} has no rows")
    return rows


def resolve_when(when: str, start: dt.date, end: dt.date) -> list[dt.date]:
    """'S-28' / 'S' / 'E' / 'E+1' -> [date]; 'S..E' -> every trip day."""
    w = when.replace(" ", "")
    if w == "S..E":
        return [start + dt.timedelta(d) for d in range((end - start).days + 1)]
    m = re.fullmatch(r"([SE])([+-]\d+)?", w)
    if not m:
        raise SystemExit(f"bad 'when' {when!r} in the Timeline table")
    base = start if m.group(1) == "S" else end
    return [base + dt.timedelta(int(m.group(2) or 0))]


def applies(row: dict, a) -> bool:
    c = row["cond"]
    return {"": True, "daily": True, "intl": a.intl, "tz": bool(a.tz),
            "childcare": not a.no_childcare, "party": not a.solo}.get(c, True)


# ---------------------------------------------------------------- trip doc

def slugify(name: str, year: int) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s if s.startswith(str(year)) else f"{year}-{s}"


def obsidian_url(vault_rel: str) -> str:
    rel = vault_rel[:-3] if vault_rel.endswith(".md") else vault_rel
    return "obsidian://open?vault=vault&file=" + urllib.parse.quote(rel, safe="")


def read_fm(text: str) -> tuple[dict, str, str]:
    """(raw frontmatter lines as dict-ish, fm block, body)."""
    m = re.match(r"^---\n(.*?)\n---\n?", text, re.S)
    if not m:
        return {}, "", text
    fm = {}
    for line in m.group(1).splitlines():
        k, _, v = line.partition(":")
        fm[k.strip()] = v.strip()
    return fm, m.group(1), text[m.end():]


def done_rows(text: str) -> set[str]:
    fm, _, _ = read_fm(text)
    raw = fm.get("trip_rows", "").strip("[] ")
    return {r.strip() for r in raw.split(",") if r.strip()}


def set_fm(text: str, updates: dict) -> str:
    """Set (or add) frontmatter keys, keeping every other line as it was."""
    m = re.match(r"^---\n(.*?)\n---\n?", text, re.S)
    lines = m.group(1).splitlines() if m else []
    for k, v in updates.items():
        for i, line in enumerate(lines):
            if line.split(":", 1)[0].strip() == k:
                lines[i] = f"{k}: {v}"
                break
        else:
            lines.append(f"{k}: {v}")
    body = text[m.end():] if m else text
    return "---\n" + "\n".join(lines) + "\n---\n" + body


def new_doc(name: str, start: dt.date, end: dt.date, label: str, a) -> str:
    today = dt.date.today().isoformat()
    who = "solo" if a.solo else ("with kids" if a.kids else "party: TBD")
    body = TEMPLATE.read_text().format(
        name=name, start=start.isoformat(), end=end.isoformat(),
        days=(end - start).days + 1, who=who,
        scope="international" if a.intl else "domestic")
    return (f"---\ntitle: \"{name}\"\ndate: {today}\ntype: doc\n"
            f"tags: [{', '.join(dict.fromkeys(['i444', label]))}]\nsource: manual\nstatus: active\n"
            f"updated: {today}\n---\n" + body)


# ---------------------------------------------------------------- todoist

def project_id_for(label: str) -> str | None:
    cursor, path = None, "/projects?limit=200"
    while True:
        page = todoist._request("GET", path + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else ""))
        for p in page.get("results", []):
            if p.get("name") == label and not p.get("is_archived"):
                return p["id"]
        cursor = page.get("next_cursor")
        if not cursor:
            return None


def open_children(parent_id: str) -> list:
    page = todoist._request("GET", f"/tasks?parent_id={parent_id}&limit=200")
    return page.get("results", []) if isinstance(page, dict) else (page or [])


def value_of(content: str) -> int:
    return sum(int(v) for v in _VALUE.findall(content or ""))


# ---------------------------------------------------------------- parent

def is_recurring(task: dict | None) -> bool:
    return bool(((task or {}).get("due") or {}).get("is_recurring"))


def is_open(task: dict | None) -> bool:
    return bool(task) and not task.get("checked") and not task.get("is_deleted")


def choose_parent(doc_parent: dict | None, arg_parent: dict | None) -> tuple[dict | None, dict | None]:
    """(parent to attach to, recurring task a new one-off stands in for).

    One trip is ONE dtd group (JM 2026-12-31: "make bundling the standard"):
      1. the group this trip already has (the doc's trip_parent), while it is
         open and not recurring, so a rerun never makes a second outcome;
      2. else the task passed as --parent;
      3. else a new outcome.
    A recurring task is never the parent: dtd does not treat one as a group
    (lib/dtd_groups.py), so the Dad Spa rows hung under an annual reminder
    showed as ten loose cards. It is returned as the second value and the
    caller creates a one-off outcome carrying its name and [N] instead."""
    if is_open(doc_parent) and not is_recurring(doc_parent):
        return doc_parent, None
    if is_open(arg_parent):
        return (None, arg_parent) if is_recurring(arg_parent) else (arg_parent, None)
    return None, None


# ---------------------------------------------------------------- plan

def day(d: dt.date) -> str:
    """'K 1.21': JM's one-letter weekday (Thursday is K), then M.D."""
    return f"{'MTWKFSS'[d.weekday()]} {d.month}.{d.day}"


def build_plan(rows, a, start, end, today, already: set[str]) -> list[dict]:
    """Tasks to create: {id, date, content, n, v, daily, late}."""
    out = []
    skip = {s.strip() for s in (a.skip or "").split(",") if s.strip()}
    for r in rows:
        if r["id"] in skip or r["id"] in already or not applies(r, a):
            continue
        task = r["task"].replace("{tz}", a.tz or "")
        for d in resolve_when(r["when"], start, end):
            if r["cond"] == "daily":
                if d < today:
                    continue            # a trip day already gone: nothing to check in on
                task_d = f"{task} {d.month}.{d.day}"
            else:
                task_d = task
            out.append({"id": r["id"], "date": max(d, today), "late": d < today,
                        "task": task_d, "n": r["n"], "v": r["v"],
                        "daily": r["cond"] == "daily"})
    return out


def fit_values(plan: list[dict], budget: int) -> None:
    """Scale group inputs down so they sum below `budget` (the parent's
    unpaid value), never below their own (N). Raises if even that is over."""
    group = [p for p in plan if not p["daily"]]
    total = sum(p["v"] for p in group)
    if total < budget:
        return
    k = (budget - 1) / total if total else 1
    for p in group:
        p["v"] = max(p["n"], math.floor(p["v"] * k))
    if sum(p["v"] for p in group) >= budget:
        raise SystemExit(
            f"inputs need {sum(p['v'] for p in group)}分 but the prep task has only "
            f"{budget}分 left. Raise its [N] yourself or pass --skip.")


def description(p: dict, doc_rel: str, a) -> str:
    lines = [f"[Trip doc]({obsidian_url(doc_rel)})"]
    if p["id"] == "pack":
        lines.append(f"[Packing checklist]({obsidian_url(PACKING)})")
        if a.intl:
            lines.append("- Passports, foreign plug adaptors (more than one)")
        if a.kids:
            lines.append("- Kids: swim gear, an easy and a hard workbook each, "
                         "prefilled milk bottles for the youngest")
    if p["id"] in ("exec-block", "hcbp", "retro", "trip-doc"):
        lines.append(f"[Travel Protocol]({obsidian_url('g245/5e0/5e0-travel-protocol')})")
    if p["late"]:
        lines.append("Due date had passed when the trip was planned; landed today.")
    lines.append(f"trip-row: {p['id']}")
    return "\n".join(lines)


def cmd_plan(a) -> int:
    start, end = dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end)
    if end < start:
        raise SystemExit("end is before start")
    today = dt.date.today()
    rows = load_rows(PROTOCOL.read_text())

    doc = Path(a.doc).expanduser() if a.doc else \
        TRIP_DIR / str(start.year) / f"{slugify(a.name, start.year)}.md"
    doc_rel = str(doc.relative_to(VAULT))
    doc_text = doc.read_text() if doc.exists() else None
    already = done_rows(doc_text) if doc_text else set()
    plan = build_plan(rows, a, start, end, today, already)

    # The outcome: an existing prep task (keep its [N]) or a new one.
    arg_parent = todoist.get_task(a.parent) if a.parent else None
    if a.parent and not arg_parent:
        raise SystemExit(f"no task {a.parent}")
    doc_pid = read_fm(doc_text)[0].get("trip_parent", "") if doc_text else ""
    doc_parent = todoist.get_task(doc_pid) if doc_pid else None
    parent, stands_for = choose_parent(doc_parent, arg_parent)
    group = [p for p in plan if not p["daily"]]
    if parent:
        budget = value_of(parent["content"]) - sum(value_of(c["content"]) for c in open_children(parent["id"]))
        if value_of(parent["content"]) and group:
            fit_values(plan, budget)
        p_name = parent["content"]
    elif stands_for:
        # A fresh one-off with the recurring task's name and JM's [N]: no
        # children yet, so the whole value is the budget.
        p_name = stands_for["content"]
        if value_of(p_name) and group:
            fit_values(plan, value_of(p_name))
    else:
        v = a.value or math.ceil(sum(p["v"] for p in group) * 1.25)
        p_name = f"{a.name} trip prep (15) [{v}]"
        if group:
            fit_values(plan, v)
    first_due = min((p["date"] for p in group), default=today)

    print(f"trip   {a.name}  {day(start)} – {day(end)}  "
          f"label {a.label}  doc {doc_rel}{'' if doc_text else ' (new)'}")
    pdue = (parent.get("due") or {}).get("date", "-") if parent else day(first_due)
    print(f"parent {'existing: ' if parent else 'new: '}{p_name}  due {pdue}")
    if stands_for:
        print(f"  ! {stands_for['id']} is recurring ({(stands_for.get('due') or {}).get('string', '')}) "
              f"and cannot be a group: a one-off outcome takes its name and [N]. "
              f"The recurring card is left as it is; skip this year's occurrence so its [N] is not paid twice.")
    if parent and (parent.get("due") or {}).get("date", "") > first_due.isoformat():
        print(f"  ! parent is due {(parent['due'] or {})['date']}, after its first input "
              f"({first_due}); dtd hides inputs until the parent is due. Not moving it.")
    if already:
        print(f"skipped (already created): {', '.join(sorted(already))}")
    for p in sorted(plan, key=lambda p: p["date"]):
        tag = " (late→today)" if p["late"] else ""
        where = "·" if p["daily"] else "└"
        print(f"  {day(p['date']):<8} {where} {p['task']} ({p['n']}) [{p['v']}]{tag}")
    if not plan:
        print("nothing to create")
        return 0
    if a.dry_run:
        return 0

    # Doc first, so a Todoist failure part-way still leaves the record of
    # what did get created.
    if doc_text is None:
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc_text = new_doc(a.name, start, end, a.label, a)
        doc.write_text(doc_text)

    if not parent:
        pid = project_id_for(a.label)
        parent = todoist.create_task(
            p_name, labels=[a.label, GROUP_LABEL], due_date=first_due.isoformat(),
            project_id=pid, description=f"[Trip doc]({obsidian_url(doc_rel)})\n"
                                        f"{start} to {end}"
                                        + (f"\nOne-off group standing in for the recurring card "
                                           f"{stands_for['id']}." if stands_for else ""))
        print(f"+ {p_name}")
    daily_pid = project_id_for(DAILY_LABEL)

    made, bad, failed = set(), set(), []
    for p in sorted(plan, key=lambda p: p["date"]):
        content = f"{p['task']} ({p['n']}) [{p['v']}]"
        where = (dict(labels=[DAILY_LABEL], project_id=daily_pid) if p["daily"]
                 else dict(labels=[a.label], parent_id=parent["id"]))
        # Context label (JM 2026-12-26: pack is an embodied task): 🖐️ / 🚶 / 📱
        # from the row's text, so dtd sorts and filters trip prep by state.
        # The first clause is the main action: "Pack ...; buy plane snacks" is 🖐️, not 🚶.
        ctx = task_context.infer(p["task"].split(";")[0])
        if ctx:
            where["labels"] = where["labels"] + [ctx]
        try:
            todoist.create_task(content, due_date=p["date"].isoformat(),
                                description=description(p, doc_rel, a), **where)
            made.add(p["id"])
        except RuntimeError as e:
            bad.add(p["id"])
            failed.append(f"{content}: {e}")
    made -= bad    # a daily row counts only when every one of its days landed

    doc.write_text(set_fm(doc.read_text(), {
        "trip_start": start.isoformat(), "trip_end": end.isoformat(),
        "trip_parent": parent["id"],
        "trip_rows": "[" + ", ".join(sorted(already | made)) + "]",
        "updated": today.isoformat()}))
    print(f"+{len(plan) - len(failed)} tasks → {doc_rel}")
    # Tasks made through the API skip todo-fast's cache insert: refresh this
    # host's dtd cache in the foreground so an open dtd shows them at once.
    import subprocess
    subprocess.run([sys.executable, str(HERE.parent / "did" / "did-fast.py"), "--refresh-cache"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
    for f in failed:
        print(f"✗ {f}")
    return 1 if failed else 0


def cmd_candidates(_a) -> int:
    for t in todoist.find_tasks(content_contains="trip", limit=50):
        print(f"{t['id']}  {t['content']}  @{','.join(t.get('labels') or [])}  "
              f"due {(t.get('due') or {}).get('date', '-')}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="trip")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("name")
    p.add_argument("start")
    p.add_argument("end")
    p.add_argument("--label", default="i447")
    p.add_argument("--intl", action="store_true")
    p.add_argument("--kids", action="store_true")
    p.add_argument("--solo", action="store_true")
    p.add_argument("--no-childcare", action="store_true")
    p.add_argument("--tz")
    p.add_argument("--skip")
    p.add_argument("--parent")
    p.add_argument("--value", type=int)
    p.add_argument("--doc")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(fn=cmd_plan)
    sub.add_parser("candidates").set_defaults(fn=cmd_candidates)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
