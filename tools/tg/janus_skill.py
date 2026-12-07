#!/usr/bin/env python3
"""janus_skill: a /skill typed into janus's input box opens a Claude session (JM 2026-12-07).

    /-1l                -> claude-tracked "/-1l"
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


def launch(name: str, args: str = "") -> str:
    """Open the session; returns the line for janus to flash."""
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
