#!/usr/bin/env python3
"""1 f693 — weekly people stoplight + "what do I owe each person" todos.

The weekly ritual (g245/5e1/1-neon-meta.md › Specific Rituals › f693):
stoplight every person on the org diagram, then add a todo for what *I* need
to do to make each of them more successful. This script is the survey half,
runnable straight from dtd (Enter on the `1 f693` card) or via `/1f693`:

  1. opens last week's org chart (the newest generated SVG, org_chart.py)
  2. full-screen prompt_toolkit form: one row per person on the newest
     stoplight table:  <who>  <text>
     - plain text is a todo for JM (may carry `(N)` minutes / `[N]` value;
       defaults (15) [10]) and becomes that person's note on the chart
     - text starting `mark green|yellow|orange|red|grey` (or the emoji) is a
       status change: it recolours the person and the rest becomes the note.
       No Todoist task (2026-12-15: "mark green" was filed as a todo for JM)
  3. on save: one Todoist task per todo row, due today, labels i9 + f693,
     content `f693 <WHO>: <todo> (N) [N]`
  4. prepends a dated entry to vault/h335/f693/f693.md › ## Current Org: the
     new stoplight table (last week's carried forward with this week's
     changes), the chart built from it (Excalidraw + SVG in z_asts), the todos
  5. marks the `1 f693` habit done (did run.py → 1n+ points), refreshes dtd
  6. opens the doc in Obsidian

Usage:
  1f693.py                       interactive (what dtd runs)
  1f693.py --from-json f.json    non-interactive: [{"initials": "AB", "task": "..."}]
  1f693.py --dry-run             print the tasks + entry, write nothing
  1f693.py --no-browser --no-mark --no-launch   skip side effects
  1f693.py --open-diagram        just open the diagram and exit
  1f693.py --detach              dtd: file the todos in a detached child and
                                 return at once (see "--detach" below)
  1f693.py --from-json ~/.cache/1f693-recovery/pending-….json
                                 finish a --detach save that failed part-way
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path.home() / "i446-monorepo/lib"))
import dtd_hide  # noqa: E402  optimistic dtd row-hide for the card --detach closes
import form_detach  # noqa: E402  dtd status line + detached child (--detach)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import org_chart  # noqa: E402  stoplight table → Excalidraw + SVG

CHART_DIR = org_chart.ASSETS           # where the chart files go (tests point it elsewhere)
VAULT = Path.home() / "vault"
F693_DOC = VAULT / "h335/f693/f693.md"
ANCHOR = "## Current Org"
HABIT = "1 f693"
LABELS = ["i9", "f693"]
DEFAULT_MIN, DEFAULT_VAL = 15, 10
SLOTS = 6
DID_RUN = Path.home() / "i446-monorepo/tools/did/run.py"
DID_FAST = Path.home() / "i446-monorepo/tools/did/did-fast.py"
TODOIST_BASE = "https://api.todoist.com/api/v1"
# --detach: the slots wait here until the child has filed them, and stay here
# (with what is already done) if it could not. Not /tmp: macOS reaps it.
RECOVERY_DIR = Path.home() / ".cache/1f693-recovery"
LOG = Path.home() / ".cache/1f693.log"     # the --detach child's stdout/stderr


# ── pure helpers (tested) ───────────────────────────────────────────────────
def parse_task_spec(text: str) -> tuple[str, int, int]:
    """'call X (20) [15]' → ('call X', 20, 15); missing → defaults."""
    minutes, value = DEFAULT_MIN, DEFAULT_VAL
    m = re.search(r"\((\d+)\)", text)
    if m:
        minutes = int(m.group(1)); text = text.replace(m.group(0), "")
    v = re.search(r"\[(\d+)\]", text)
    if v:
        value = int(v.group(1)); text = text.replace(v.group(0), "")
    return re.sub(r"\s{2,}", " ", text).strip(), minutes, value


def task_content(initials: str, task: str) -> str:
    desc, minutes, value = parse_task_spec(task)
    ini = initials.strip().upper()
    head = f"f693 {ini}: {desc}" if ini else f"f693 {desc}"
    return f"{head} ({minutes}) [{value}]"


def clean_slots(slots: list[dict]) -> list[dict]:
    """Drop blank rows; keep order; normalise whitespace."""
    out = []
    for s in slots:
        task = (s.get("task") or "").strip()
        if not task:
            continue
        out.append({"initials": (s.get("initials") or "").strip().upper(), "task": task})
    return out


COLOURS = {"green": "🟢", "yellow": "🟡", "orange": "🟠", "red": "🔴",
           "grey": "⚪", "gray": "⚪", "white": "⚪"}
_DIRECTIVE = re.compile(
    r"^\s*(?:mark|make|set|turn)\s+(?:(?:as|it|to|her|him|them)\s+){0,2}(%s)\b[\s.,:;-]*" % "|".join(COLOURS), re.I)
_EMOJI = re.compile(r"^\s*(🟢|🟡|🟠|🔴|⚪)[\s.,:;-]*")


def split_directive(text: str) -> tuple[str | None, str]:
    """'Mark as orange. Took offense' → ('🟠', 'Took offense'); a leading
    status emoji counts too. Anything else → (None, text). A directive is an
    instruction to recolour the chart, not a todo for JM."""
    m = _DIRECTIVE.match(text or "")
    if m:
        return COLOURS[m.group(1).lower()], text[m.end():].strip()
    m = _EMOJI.match(text or "")
    if m:
        return m.group(1), text[m.end():].strip()
    return None, (text or "").strip()


def find_row(rows: list[dict], who: str) -> dict | None:
    """The table row a form `who` means: the whole name or its first word,
    case-insensitive ('ELDON' → 'Eldon Lei', 'LX' → 'LX')."""
    w = (who or "").strip().lower()
    if not w:
        return None
    for r in rows:
        name = r["person"].lower()
        if w == name or w == name.split()[0]:
            return r
    return None


def plan_week(slots: list[dict], rows: list[dict], d: _dt.date | None = None) -> tuple[list[int], list[dict]]:
    """What a saved form means. slots are clean_slots() output; rows is last
    week's table (org_chart.parse_table). Returns (indexes of the slots that
    are Todoist tasks, this week's table rows).

    A slot recolours its person when it starts with a directive and the person
    is on the table; every slot about a person on the table replaces that
    person's note. A directive about nobody on the table stays a task, so it
    is never silently dropped. People with no slot keep status and note."""
    label = entry_date(d)
    new = [dict(r) for r in rows]
    tasks = []
    for i, s in enumerate(slots):
        emoji, rest = split_directive(s["task"])
        row = find_row(new, s["initials"])
        if emoji and row is not None:
            row["status"] = emoji
            rest = parse_task_spec(rest)[0] if rest else ""    # a stray (N) [N] is not part of the note
            if rest:
                row["note"] = f"{label}: {rest}"
            continue
        tasks.append(i)
        if row is not None:
            row["note"] = f"{label}: {parse_task_spec(s['task'])[0]}"
    return tasks, new


def roster(doc: str) -> list[tuple[str, str]]:
    """[(who, status emoji)] from the newest stoplight table in the doc (the
    first `| Group | Person | Status |` table under ## Current Org), in diagram
    order. ⚪ rows (TBH / to start) are not people yet and are skipped. `who`
    is the first name, or the whole name when it is one word (LX, Gi).
    2026-12-10: "prefill with one of each of the people in my reports list"."""
    start = doc.find(ANCHOR)
    lines = doc[start if start >= 0 else 0:].splitlines()
    out, in_table = [], False
    for ln in lines:
        cells = [c.strip() for c in ln.strip().strip("|").split("|")] if ln.lstrip().startswith("|") else None
        if not in_table:
            if cells and len(cells) >= 3 and cells[1].lower() == "person" and cells[2].lower() == "status":
                in_table = True
            continue
        if cells is None:
            break
        if len(cells) < 3 or set(cells[1]) <= set("-: "):
            continue
        name, status = cells[1], cells[2]
        if not name or "⚪" in status:
            continue
        out.append((name.split()[0], status))
    return out


def prefill_slots(doc: str) -> list[tuple[str, str]]:
    """Form rows: one per roster person, then two blank rows for anything
    else; never fewer than SLOTS rows."""
    rows = roster(doc)
    rows += [("", "")] * max(2, SLOTS - len(rows))
    return rows


def entry_date(d: _dt.date | None = None) -> str:
    d = d or _dt.date.today()
    return f"{d.month}.{d.day:02d}"


def render_entry(slots: list[dict], d: _dt.date | None = None, doc: str = "") -> str:
    """This week's entry. doc is f693.md as it stands (last week's table is
    carried forward from it); without one there is no table to draw."""
    d = d or _dt.date.today()
    slots = clean_slots(slots)
    tasks, rows = plan_week(slots, org_chart.parse_table(doc), d)
    lines = [entry_date(d)]
    if rows:
        exc, svg = org_chart.chart_paths(d, CHART_DIR)
        lines += [f"![[{svg.name}]]",
                  f"[Edit the chart (Excalidraw)](../../z_asts/{exc.name})",
                  "", "**Stoplight:**", "", org_chart.render_table(rows)]
    else:
        lines += ["", "**Stoplight:** _no earlier table to carry forward; add one, then run `org_chart.py`_"]
    lines += ["", "**Next steps:**"]
    lines += [f"* {task_content(slots[i]['initials'], slots[i]['task'])}" for i in tasks]
    if not tasks:
        lines.append("* _(none recorded)_")
    return "\n".join(lines) + "\n"


def insert_entry(doc: str, entry: str) -> str:
    """Newest entry goes right under the ## Current Org heading."""
    idx = doc.find(ANCHOR)
    if idx < 0:
        return doc.rstrip("\n") + "\n\n" + ANCHOR + "\n\n" + entry
    end = doc.find("\n", idx)
    end = len(doc) if end < 0 else end + 1
    return doc[:end] + "\n" + entry + "\n" + doc[end:]


# ── side effects ────────────────────────────────────────────────────────────
TOKEN_FILE = Path.home() / ".config/todoist/token"


def _todoist_token() -> str:
    """Same source as did-fast: ~/.config/todoist/token, else $TODOIST_TOKEN.
    (Until 2026-12-10 this scraped a literal out of did-fast.py, which broke
    every save once did-fast stopped hard-coding the secret on 2026-11-08.)"""
    tok = TOKEN_FILE.read_text().strip() if TOKEN_FILE.exists() else os.environ.get("TODOIST_TOKEN", "")
    if not tok:
        raise RuntimeError(f"no Todoist token: {TOKEN_FILE} missing and $TODOIST_TOKEN unset")
    return tok


def create_task(content: str, token: str) -> str:
    body = json.dumps({"content": content, "due_string": "today", "labels": LABELS}).encode()
    req = urllib.request.Request(f"{TODOIST_BASE}/tasks", data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode())["id"]


def open_diagram() -> None:
    """Last week's chart, to look at while filling the form. Nothing to open
    before the first chart exists."""
    svg = org_chart.newest_svg(CHART_DIR)
    if svg is None:
        return
    subprocess.Popen(["open", str(svg)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_doc_in_obsidian() -> None:
    rel = str(F693_DOC.relative_to(VAULT))
    subprocess.Popen(["open", "obsidian://open?path=" + urllib.parse.quote(rel, safe="")],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def mark_habit() -> tuple[bool, str]:
    """Complete the `1 f693` habit through run.py and refresh dtd's cache.
    (confirmed, run.py's last line): confirmed only when run.py says the
    Todoist card was closed (or was already), the rule xk887's close_card
    uses. Raises what subprocess.run raises (a timeout)."""
    proc = subprocess.run(["/usr/bin/python3", str(DID_RUN), HABIT], capture_output=True, text=True, timeout=120)
    out = (proc.stdout or "") + (proc.stderr or "")
    msg = (proc.stdout or proc.stderr or "").strip().splitlines()
    try:
        subprocess.run(["/usr/bin/python3", str(DID_FAST), "--refresh-cache"], capture_output=True, timeout=60)
    except Exception:  # noqa: BLE001
        pass
    ok = proc.returncode == 0 and ("todoist closed" in out or "already closed" in out)
    return ok, (msg[-1] if msg else "(no output from did run.py)")


def mark_done() -> str:
    return mark_habit()[1]


def report(line: str) -> None:
    """Print, and show in dtd's status line. No repaint request: the form
    still owns the screen here, the wrapper's return repaints."""
    print(line, flush=True)
    form_detach.hdr(line, poke=False)


def append_entry(slots: list[dict], d: _dt.date | None = None) -> None:
    """Chart files first, then the doc: a failure leaves no entry behind, so
    the retry (the --detach child, a replay) cannot write it twice, and an
    entry never embeds a chart that was not drawn."""
    d = d or _dt.date.today()
    doc = F693_DOC.read_text()
    _, rows = plan_week(clean_slots(slots), org_chart.parse_table(doc), d)
    if rows:
        org_chart.build(rows, d, CHART_DIR)
    F693_DOC.write_text(insert_entry(doc, render_entry(slots, d, doc)))


def task_indexes(slots: list[dict], d: _dt.date | None = None) -> list[int]:
    """Which cleaned slots are Todoist tasks, judged against the doc as it is
    NOW. Call it before the entry is written, and keep the answer: the three
    save paths (inline, --detach child, replay) must agree."""
    try:
        doc = F693_DOC.read_text()
    except OSError:
        doc = ""
    return plan_week(clean_slots(slots), org_chart.parse_table(doc), d)[0]


# ---------------------------------------------------------------------------
# --detach (dtd, 2026-11-17): "move saving ... all surveys ... to the
# background so that the UI is more snappy, and then we can have the bottom
# notification letting me know when it is saved." After Esc the form used to
# hold dtd's screen through up to six Todoist POSTs and run.py (Excel +
# Todoist). With --detach:
#
#   form   appends the entry to f693.md and draws the chart (local files:
#          Obsidian is about to open onto them, so they have to be there
#          first), writes the pending file, hides the card, starts the child,
#          then opens Obsidian as always. No network.
#   child  this script, --from-json <pending file> --report-hdr: the Todoist
#          tasks, then the habit, and one line in dtd's status line.
#
# The pending file is the whole state: every slot, which ones are already in
# Todoist (rewritten after each task, so a replay never files one twice),
# whether the doc has the entry, whether run.py was called. It is deleted
# when nothing is left to file; `1f693.py --from-json <it>` finishes the rest.
# ---------------------------------------------------------------------------

def pending_path(d: _dt.date) -> Path:
    return RECOVERY_DIR / f"pending-{d.isoformat()}-{os.getpid()}.json"


def write_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def is_state_file(path: str) -> bool:
    """A --detach pending file (a dict), not a plain slots list."""
    try:
        return isinstance(json.loads(Path(path).read_text()), dict)
    except (OSError, ValueError):
        return False


def detach(state: dict) -> bool:
    """Hand the Todoist tasks and the habit to a detached child. False = the
    hand-off failed and no child runs: the caller saves inline, skipping the
    doc entry if state["doc_done"] says this already wrote it."""
    d = _dt.date.fromisoformat(state["date"])
    state["tasks"] = task_indexes(state["slots"], d)    # before the entry lands in the doc
    try:
        append_entry(state["slots"], d)
        state["doc_done"] = True
    except Exception:  # noqa: BLE001  the child (or the inline save) tries again and reports
        pass
    path = pending_path(d)
    try:
        write_state(path, state)
    except OSError:
        return False
    # The child closes the `1 f693` card: hide its dtd row BEFORE the spawn,
    # so the child's unhide can never run ahead of it (lib/dtd_hide.py).
    hid = (not state["no_mark"]) and dtd_hide.hide_card()
    try:
        form_detach.spawn_detached(
            [sys.executable, str(Path(__file__).resolve()), "--from-json", str(path),
             "--report-hdr", "--no-browser", "--no-launch"], LOG)
    except OSError:
        if hid:
            dtd_hide.unhide_card()
        try:
            path.unlink()
        except OSError:
            pass
        return False
    # The only header this process writes: the child's final line must never
    # be overwritten by a later one from here (the cmux calls below can take
    # seconds, and the child may finish first).
    form_detach.hdr(f"⏳ 1 f693 {entry_date(d)}: saving in the background …", poke=False)
    print(f"1 f693 → saving in the background (log {LOG})", flush=True)
    return True


def run_saved(path: Path, report_hdr: bool = False, no_mark: bool = False) -> int:
    """Finish what a pending file still owes: Todoist tasks not yet created,
    the doc entry if the form could not write it, the habit. The --detach
    child (report_hdr: the outcome goes to dtd's status line) and the replay
    of a failed save are the same code."""
    def say(msg: str) -> None:
        print(msg, flush=True)
        if report_hdr:
            # Waits for the form to exit (it may still be opening Obsidian)
            # so the repaint request reaches an fzf that has the screen back.
            form_detach.announce(msg, timeout=30)

    def keep() -> None:
        try:
            write_state(path, state)
        except OSError:
            pass

    try:
        state = json.loads(path.read_text())
        slots = clean_slots(state["slots"])
        d = _dt.date.fromisoformat(state["date"])
        created = {int(i) for i in state.get("created") or []}
        no_mark = no_mark or bool(state.get("no_mark"))
        # Which slots are tasks was settled when the form saved. A pending
        # file from before 2026-12-15 has no list: every slot was a task then.
        if state.get("tasks") is not None:
            wanted = [int(i) for i in state["tasks"]]
        elif state.get("doc_done"):
            wanted = list(range(len(slots)))
        else:
            wanted = task_indexes(slots, d)
            state["tasks"] = wanted
    except Exception as e:  # noqa: BLE001  missing / unreadable / not a pending file
        dtd_hide.unhide_card()
        say(f"✗ 1 f693: save FAILED (answers file unreadable: {type(e).__name__}) answers in {path}")
        return 1
    label = entry_date(d)
    closes = not no_mark and not state.get("marked")

    todo = [i for i in wanted if i not in created and i < len(slots)]
    failed, ok = [], 0
    if todo:
        try:
            token = _todoist_token()
        except Exception as e:  # noqa: BLE001  inline, this stops the save before the habit too
            if closes:
                dtd_hide.unhide_card()
            say(f"✗ 1 f693 {label}: save FAILED (todoist token: {str(e).strip()[:80]}) answers in {path}")
            return 1
        for i in todo:
            content = task_content(slots[i]["initials"], slots[i]["task"])
            try:
                create_task(content, token)
            except Exception as e:  # noqa: BLE001
                failed.append(i)
                print(f"✗ todoist: {content} ({e})", flush=True)
                continue
            ok += 1
            created.add(i)
            state["created"] = sorted(created)
            keep()          # after EACH task: a replay must not file it twice
    done = [f"+{ok} todoist"] if todo else []

    if not state.get("doc_done"):
        try:
            append_entry(slots, d)
        except Exception as e:  # noqa: BLE001  inline, this stops the save before the habit too
            if closes:
                dtd_hide.unhide_card()
            say(f"✗ 1 f693 {label}: save FAILED (f693.md: {str(e).strip()[:80]}) answers in {path}")
            return 1
        state["doc_done"] = True
        keep()
    done.append("f693.md ✓")

    not_closed = ""
    if closes:
        try:
            closed, line = mark_habit()
        except Exception as e:  # noqa: BLE001  timeout, missing interpreter
            closed, line = False, type(e).__name__
        print("habit: " + line, flush=True)
        state["marked"] = True      # run.py was called: a replay must not credit it twice
        if not closed:
            dtd_hide.unhide_card()  # still open in Todoist: show the row again
            not_closed = f" · NOT closed: {line.strip()[:120]}"

    if failed:
        keep()
        say(f"✗ 1 f693 {label}: save FAILED (todoist: {len(failed)} of {len(wanted)} tasks not created; "
            f"{' · '.join(done)}) answers in {path}{not_closed}")
        return 1
    try:
        path.unlink()
    except OSError:
        pass
    say(f"✓ 1 f693 {label} saved ({' · '.join(done)}){not_closed}")
    return 1 if not_closed else 0


# ── form ────────────────────────────────────────────────────────────────────
def run_form() -> list[dict] | None:
    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, VSplit, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style
    from prompt_toolkit.widgets import Frame, TextArea

    try:
        slots_in = prefill_slots(F693_DOC.read_text())
    except OSError:
        slots_in = [("", "")] * SLOTS
    who_w = max([6] + [len(w) + 1 for w, _ in slots_in])
    areas: list[tuple[TextArea, TextArea]] = []
    rows = [VSplit([Window(FormattedTextControl("  # "), width=5, style="class:label"),
                    Window(FormattedTextControl("who "), width=who_w + 1, style="class:label"),
                    Window(FormattedTextControl("what I need to do so they succeed · or `mark green|yellow|orange|red …` · blank = skip"),
                           style="class:label")])]
    for i, (name, status) in enumerate(slots_in):
        who = TextArea(text=name, multiline=False, height=1, style="class:input")
        what = TextArea(multiline=False, height=1, wrap_lines=True, style="class:input")
        areas.append((who, what))
        # last week's stoplight beside the number (emoji is 2 cells wide)
        rows.append(VSplit([Window(FormattedTextControl(f"{i + 1:>2} {status or ' '}"), width=5,
                                   style="class:label"),
                            who, Window(width=1, char=" "), what]))
        for a in (who, what):
            a.window.width = None
        who.window.width = who_w

    msg = {"text": ""}
    status = Window(FormattedTextControl(
        lambda: msg["text"] or "Enter next person · Tab next field · S-Tab back · Esc/^S save → Todoist + f693 doc · ^Q cancel"),
        height=1, style="class:status")
    root = HSplit([Frame(HSplit(rows, padding=0), title=f"1 f693 · stoplight todos · {entry_date()}"), status])

    order = [a for pair in areas for a in pair]

    def _idx(app):
        cc = app.layout.current_control
        for i, a in enumerate(order):
            if a.control is cc:
                return i
        return None

    kb = KeyBindings()

    @kb.add("tab", eager=True)
    def _(e):
        i = _idx(e.app)
        if i is None or i == len(order) - 1:
            e.app.exit(result="submit")
        else:
            e.app.layout.focus_next()

    @kb.add("enter", eager=True)
    def _(e):
        # the who column is prefilled: Enter jumps to the next row's todo
        i = _idx(e.app)
        row = len(areas) - 1 if i is None else i // 2
        if row >= len(areas) - 1:
            e.app.exit(result="submit")
        else:
            e.app.layout.focus(areas[row + 1][1])

    @kb.add("s-tab", eager=True)
    def _(e):
        e.app.layout.focus_previous()

    @kb.add("escape")   # not eager: Opt+Backspace (ESC DEL) must reach backward-kill-word
    @kb.add("c-s")
    def _(e):
        e.app.exit(result="submit")

    @kb.add("c-q")
    @kb.add("c-c")
    def _(e):
        e.app.exit(result=None)

    style = Style([("label", "fg:#7c7c7c"), ("input", "bg:#1b1b1b fg:#cfcfcf"),
                   ("status", "bg:#111111 fg:#00e676"), ("frame.border", "fg:#333333")])
    app = Application(layout=Layout(root, focused_element=areas[0][1]), key_bindings=kb,
                      full_screen=True, style=style, mouse_support=True)
    app.timeoutlen = 0.05   # lone Esc fires after 50ms instead of the 1s chord wait
    if app.run() != "submit":
        return None
    return [{"initials": who.text, "task": what.text} for who, what in areas]


# ── main ────────────────────────────────────────────────────────────────────
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from-json", help="slots JSON file instead of the form")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-mark", action="store_true")
    ap.add_argument("--no-launch", action="store_true", help="don't open Obsidian")
    ap.add_argument("--open-diagram", action="store_true")
    ap.add_argument("--detach", action="store_true",
                    help="after the form, file the todos in a detached child and return at once (dtd)")
    ap.add_argument("--report-hdr", action="store_true", help=argparse.SUPPRESS)   # the --detach child
    a = ap.parse_args(argv)

    if a.open_diagram:
        open_diagram(); return 0
    if a.from_json and not a.dry_run and (a.report_hdr or is_state_file(a.from_json)):
        path = Path(a.from_json)
        try:
            return run_saved(path, report_hdr=a.report_hdr, no_mark=a.no_mark)
        except Exception as e:  # noqa: BLE001
            # Whatever went wrong, a hidden card and a "⏳ saving" header must
            # not be what is left behind: the file still holds the slots.
            dtd_hide.unhide_card()
            msg = f"✗ 1 f693: save FAILED ({type(e).__name__}: {str(e).strip()[:80]}) answers in {path}"
            print(msg, flush=True)
            if a.report_hdr:
                form_detach.announce(msg, timeout=30)
            return 1
    if not a.no_browser and not a.dry_run:
        open_diagram()

    if a.from_json:
        slots = json.loads(Path(a.from_json).read_text())
        if isinstance(slots, dict):     # a pending file, --dry-run
            slots = slots.get("slots") or []
    else:
        slots = run_form()
        if slots is None:
            report("1 f693 cancelled"); return 0
    slots = clean_slots(slots)
    try:
        doc_now = F693_DOC.read_text()
    except OSError:
        doc_now = ""
    tasks = plan_week(slots, org_chart.parse_table(doc_now))[0]    # before any entry is written
    entry = render_entry(slots, doc=doc_now)

    if a.dry_run:
        for i in tasks:
            print("todoist:", task_content(slots[i]["initials"], slots[i]["task"]))
        print("--- f693.md entry ---"); print(entry, end="")
        return 0

    # dtd: no Todoist / run.py in this process. An empty form has nothing to
    # hand over, and a hand-off that cannot start saves inline, below.
    doc_done = False
    if a.detach and slots and not a.from_json:
        state = {"date": _dt.date.today().isoformat(), "slots": slots, "created": [],
                 "doc_done": False, "no_mark": bool(a.no_mark)}
        if detach(state):
            if not a.no_launch:
                open_doc_in_obsidian()
            return 0
        doc_done = state["doc_done"]

    lines = []
    if tasks:
        token = _todoist_token()
        ok = 0
        for i in tasks:
            content = task_content(slots[i]["initials"], slots[i]["task"])
            try:
                create_task(content, token); ok += 1
            except (urllib.error.URLError, OSError, KeyError) as e:
                lines.append(f"✗ todoist: {content} ({e})")
        lines.append(f"+{ok} todoist")
    if not doc_done:
        append_entry(slots)
    lines.append("f693.md + chart ✓")
    if not a.no_mark:
        lines.append(mark_done())
    if not a.no_launch:
        open_doc_in_obsidian()
    report("1 f693 · " + " · ".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
