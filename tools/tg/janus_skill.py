#!/usr/bin/env python3
"""janus_skill: a /skill typed into janus's input box opens a Claude session (JM 2026-12-07).

    /-1l, /-1t          -> scripts/run-skill.sh  (headless, see HEADLESS)
    /1hcb some args     -> claude-tracked "/1hcb some args"

Any /name that is a skill in ~/.claude/skills qualifies, except the ones janus
answers itself (/d, /s, /ate, /早餐). Before this, such a line fell through to
the timer path and became a Toggl entry literally named "/-1l".

Janus runs on Ix inside tmux (session `janus`, reached over mosh), where there
is no cmux; scripts/open-tui.sh picks the surface: a new window in this tmux
session (closes when Claude exits, back to janus), else a cmux tab, else a
Terminal tab. Inside tmux claude-tracked runs inline rather than nesting its
own session. No prompt_toolkit here: janus.py only routes the line.
"""
from __future__ import annotations

import re
import shlex
import socket
import subprocess
from pathlib import Path

SKILLS_DIR = Path.home() / ".claude" / "skills"
OPEN_TUI = str(Path.home() / "i446-monorepo" / "scripts" / "open-tui.sh")
WRAPPER = str(Path.home() / "vault" / "i447" / "i446" / "claude-tracked")
JANUS_NATIVE = {"d", "s", "ص", "ate", "早餐"}
_RE = re.compile(r"^/(\S+)(?:\s+(.*))?$", re.S)


def parse(text: str, skills_dir: Path | None = None) -> tuple[str, str] | None:
    """(skill, args) when `text` is `/skill [args]` for an installed skill, else None."""
    m = _RE.match((text or "").strip())
    if not m:
        return None
    name, args = m.group(1), (m.group(2) or "").strip()
    if name in JANUS_NATIVE or "/" in name or name.startswith("."):
        return None
    if not ((skills_dir or SKILLS_DIR) / name / "SKILL.md").is_file():
        return None
    return name, args


def command(name: str, args: str = "") -> str:
    prompt = f"/{name}" + (f" {args}" if args else "")
    return f"{shlex.quote(WRAPPER)} {shlex.quote(prompt)}"


# Skills that ask JM nothing run headless on Ix instead (JM 2026-12-08:
# "running a script with a new window is not going to work. I want it to run
# automatically"). scripts/run-skill.sh owns PATH, the cross-machine lock, the
# tool allowlist and the result line; janus only starts it, detached, so a
# 1-15 minute run never holds janus's write guard or survives its execv.
# /-1l (JM 2026-12-26: "running /-1l in janus opens another terminal window?
# ... it should work headless"): for one day after the 2026-12-25 split it
# opened a session, because it asks JM for points. From janus it now runs the
# /-1t sweep and then prices what needs no answer (run-skill.sh, unpointed.py
# sweep); the flash names what is left. Asking stays with /-1l in a session.
HEADLESS = {"-1t", "-1l", "auton156"}
# Skills that take the viewed day as a leading argument.
DAY_AWARE = HEADLESS
RUN_SKILL = "~/i446-monorepo/scripts/run-skill.sh"
EVENTS_DIR = Path.home() / "vault" / "z_meta" / "events"
_seen: dict[str, int] = {}


_DAY_TOKEN = re.compile(r"^(\d{4}-\d{2}-\d{2}|yesterday|today|\d{1,2}/\d{1,2})$", re.I)


def with_day(name: str, args: str, day=None) -> str:
    """Prefix a day-aware skill's args with the day janus is viewing (JM
    2026-12-09: "pass the day and we run -1l for that day"). `day` is None on
    today's view; args that already name a day are left alone."""
    if day is None or name not in DAY_AWARE:
        return args
    if any(_DAY_TOKEN.match(t) for t in args.split()):
        return args
    return f"{day.isoformat()} {args}".strip()


def _on_ix() -> bool:
    return socket.gethostname().lower().startswith("ix")


def run_headless(name: str, args: str = "") -> str:
    remote = " ".join([RUN_SKILL, shlex.quote(name), *map(shlex.quote, args.split())])
    detached = f"nohup {remote} >/dev/null 2>&1 &"
    argv = (["bash", "-c", detached.replace("~", str(Path.home()), 1)] if _on_ix() else
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "ix", detached])
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=20,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"/{name}: could not reach ix ({e})"
    if r.returncode:
        return f"/{name}: could not reach ix ({(r.stderr or '').strip()[-80:]})"
    return f"/{name} running on ix; the result shows here when it finishes"


def new_results(events_dir: Path | None = None) -> list[str]:
    """Summaries run-skill.sh appended since the last call (none on the first:
    janus must not replay old runs at start-up)."""
    out: list[str] = []
    for f in sorted((events_dir or EVENTS_DIR).glob("skill-runs.*.tsv")):
        try:
            size = f.stat().st_size
        except OSError:
            continue
        prev = _seen.get(str(f))
        _seen[str(f)] = size
        if prev is None or size <= prev:
            continue
        with f.open("rb") as fh:
            fh.seek(prev)
            for ln in fh.read().decode("utf-8", "replace").splitlines():
                cols = ln.split("\t")
                if len(cols) >= 4:
                    out.append(cols[3] if cols[2] == "ok" else
                               (cols[3] if cols[3].startswith(cols[1]) else f"{cols[1]}: {cols[3]}"))
    return out


def launch(name: str, args: str = "") -> str:
    """Open the session; returns the line for janus to flash."""
    if name in HEADLESS:
        return run_headless(name, args)
    try:
        r = subprocess.run([OPEN_TUI, f"/{name}", command(name, args)],
                           capture_output=True, text=True, timeout=15,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"/{name}: could not open a session ({e})"
    out = (r.stdout or r.stderr or "").strip().splitlines()
    if r.returncode == 0:
        return out[-1] if out else f"/{name} opened"
    return f"/{name}: no surface to open it in — run it in cc" + (f" ({out[-1]})" if out else "")
