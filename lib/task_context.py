#!/usr/bin/env python3
"""task_context — what a task physically needs, and what JM can do right now.

JM 2026-12-05: "delineate computer and embodied tasks ... eventually you know
what state I'm in and prioritize". Four contexts, carried as Todoist labels:

    💻  keyboard + big screen   (the DEFAULT: an untagged task is 💻)
    📱  one thumb, under 5 min  (texts, approvals, quick replies, calls)
    🖐️  hands, at home          (chores, fixing, cooking, packing)
    🚶  being somewhere         (errands, store, property visits)

dtd reorders by it, it never hides: within a priority tier, tasks that fit the
current state (see CAN; 📱 fits everywhere) sort before those that don't.

A task's context is its label (📱/🖐️/🚶, or 💻 to overrule a guess), else
infer() on its text, else 💻. Two labels = it fits either state.

State = a manual override (`ctx home`, Syncthing-shared so every host's dtd
sees it) while unexpired, else the surface's default: the terminal dtd means
JM is at a keyboard (💻), the web/iOS dtd means the phone (📱).

CLI:
    task_context.py infer "<task text>"     → label or nothing
    task_context.py set home|out|phone|desk|clear [hours]   (default 2h)
    task_context.py get [tui|web]
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

DESK, PHONE, HANDS, OUT = "💻", "📱", "🖐️", "🚶"
CONTEXTS = (DESK, PHONE, HANDS, OUT)
LABELS = (PHONE, HANDS, OUT)          # 💻 needs no label; a 💻 label overrides a wrong guess
ALIASES = {
    "desk": DESK, "computer": DESK, "💻": DESK,
    "phone": PHONE, "📱": PHONE,
    "home": HANDS, "hands": HANDS, "embodied": HANDS, "emb": HANDS, "body": HANDS, "🖐️": HANDS, "🖐": HANDS,
    "out": OUT, "errand": OUT, "errands": OUT, "🚶": OUT,
}
SURFACE_DEFAULT = {"tui": DESK, "web": PHONE}
# Syncthing-shared between Ix and Straylight; vault/.gitignore keeps autopush
# from committing every switch. Not ~/files/i447: on Ix that is an external
# volume the launchd-run web dtd may not read, so it silently fell back to 💻.
STATE_FILE = Path(os.path.expanduser("~/vault/z_ibx/jm-context.json"))
DEFAULT_HOURS = 2.0

# Keyword routing, checked in order; first hit wins. Word-boundary matches on
# the lowercased task text. Deliberately short: a wrong guess costs a mis-sort,
# a missing guess costs nothing (the task stays 💻).
# Verbs that are just as often screen work (fix, clean up, install, organize,
# walk through, schedule, sign) are left out on purpose: "fix bug" must stay 💻.
_RULES: list[tuple[str, re.Pattern]] = [
    (OUT, re.compile(r"\b(buy|pick ?up|drop ?off|return (the|a|my)|errands?|costco|"
                     r"home depot|pharmacy|post office|fedex|site visit|haircut|dmv|"
                     r"grocer(y|ies)|hardware store)\b")),
    (HANDS, re.compile(r"\b(cook|bake|pack|unpack|laundry|fold|tidy|declutter|dishes|"
                       r"vacuum|mop|water (the )?plants|assemble|"
                       # the weekly "1 xk87 kids clean" card (JM 2026-12-17)
                       r"kids clean|"
                       r"clean (the |up the )?(kitchen|house|room|garage|car|closet|fridge|"
                       r"bathroom|desk|toys)|"
                       r"(fix|repair|hang|mount) (the|a) (?!bug|test|script|build|page|card))\b")),
    (PHONE, re.compile(r"\b(call|text|venmo|rsvp|invites?|reply to)\b")),
]


def infer(text: str) -> str | None:
    t = (text or "").lower()
    for label, rx in _RULES:
        if rx.search(t):
            return label
    return None


def _norm(lbl: str) -> str:
    """Todoist may hand an emoji label back with or without the U+FE0F
    variation selector; compare without it."""
    return lbl.replace("️", "")


_LABEL_BY_NORM = {_norm(l): l for l in LABELS + (DESK,)}
_URL = re.compile(r"\]\([^)]*\)|https?://\S+")


def label_for(tag: str) -> str:
    """A typed @word as the label to store: a context word (`@embodied`,
    `@home`, `@out`, `@phone`, `@desk`; JM 2026-12-26) becomes its emoji, so
    dtd draws it; anything else is returned unchanged."""
    t = str(tag).strip()
    return ALIASES.get(_norm(t).lower()) or ALIASES.get(t) or t


def map_labels(labels) -> list:
    """label_for over typed @labels, deduped in order (`@home @hands` → one 🖐️).
    For the hand-typed add paths only (dtd add, /d, todo-fast), never for
    labels a tool passes programmatically."""
    out, seen = [], set()
    for l in labels or []:
        m = label_for(l)
        if _norm(m) not in seen:
            seen.add(_norm(m)); out.append(m)
    return out


def contexts_of(task: dict) -> tuple[str, ...]:
    """Every context a task carries, in CONTEXTS order. A task may hold two
    labels (JM 2026-12-12: "1 kids nature" is both 🖐️ and 🚶) and then fits
    either state. No label: guess from the text, else 💻."""
    hits = {_LABEL_BY_NORM.get(_norm(str(lbl))) for lbl in task.get("labels") or []}
    found = tuple(c for c in CONTEXTS if c in hits)
    if found:
        return found
    # No label: guess from the text (2026-12-05, JM saw no glyphs because
    # nothing set labels). Links stripped so a URL can't trigger "buy"/"call".
    return (infer(_URL.sub(" ", str(task.get("content") or ""))) or DESK,)


def context_of(task: dict) -> str:
    """The task's first context; contexts_of() when it may have several."""
    return contexts_of(task)[0]


def glyphs(task: dict) -> str:
    """What dtd draws beside the task: every non-💻 context, joined."""
    return "".join(c for c in contexts_of(task) if c != DESK)


def _read_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def current(surface: str = "tui", now: float | None = None) -> str:
    st = _read_state()
    now = time.time() if now is None else now
    ctx = st.get("ctx")
    if ctx in CONTEXTS and float(st.get("until") or 0) > now:
        return ctx
    return SURFACE_DEFAULT.get(surface, DESK)


# What each state can do. A phone goes everywhere, so 📱 fits every state; a
# four-step rank would sink a p1 call under seventy desk tasks at the desk.
CAN = {DESK: {DESK, PHONE}, HANDS: {HANDS, PHONE}, OUT: {OUT, PHONE}, PHONE: {PHONE}}


def fits(task: dict, state: str) -> bool:
    can = CAN.get(state, {DESK, PHONE})
    return any(c in can for c in contexts_of(task))


def unfit(task: dict, state: str) -> bool:
    """Sort key: False (fits) sorts first. Goes AFTER priority, so a p1 bump
    still wins over context."""
    return not fits(task, state)


def set_state(ctx: str | None, hours: float = DEFAULT_HOURS) -> dict:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    st = {} if ctx is None else {"ctx": ctx, "until": time.time() + hours * 3600,
                                  "set": time.strftime("%Y-%m-%dT%H:%M:%S")}
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_FILE)
    return st


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__.strip())
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd == "label":
        print(label_for(" ".join(args)))
        return 0
    if cmd == "infer":
        lbl = infer(" ".join(args))
        if lbl:
            print(lbl)
        return 0
    if cmd == "set":
        if not args:
            print("usage: set home|out|phone|desk|clear [hours]", file=sys.stderr)
            return 2
        if args[0] in ("clear", "off", "auto"):
            set_state(None)
            print("context: auto (terminal 💻, phone 📱)")
            return 0
        ctx = ALIASES.get(args[0].lower())
        if not ctx:
            print(f"unknown context {args[0]!r}: use home, out, phone, desk or clear", file=sys.stderr)
            return 2
        hours = float(args[1]) if len(args) > 1 else DEFAULT_HOURS
        set_state(ctx, hours)
        print(f"context: {ctx} for {hours:g}h")
        return 0
    if cmd == "get":
        print(current(args[0] if args else "tui"))
        return 0
    print(f"unknown command {cmd!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
