"""n156 → 霓虹 rulebook: what a named Toggl entry is worth, read from the 分 doc.

JM 2026-12-31, after pricing 12/30 by hand: "make this into a n156 -> neon
rulebook tied to the 分 doc so you can automatically assign points for
completed time entries."

The rulebook is a Markdown table in the canonical 分 doc
(~/vault/g245/neon-habit-principles/fen.md) under a heading that names
"n156" and "rulebook". The doc is the only copy: this module parses it at
run time and holds no rules itself.

    | Entry      | Project | 分  | Set        | Note |
    | kids time  | xk87    | 1/m | 2026-12-31 |      |
    | unsure     |         | 0   | 2026-12-31 |      |

  Entry    the Toggl description, matched whole after normalize() (case,
           spacing, (N) [N] {N} @code #tag ignored). No wildcards: a rule
           prices one named activity, never a whole project.
  Project  the entry's project code; blank = any project. A row that names
           the project beats one that does not.
  分       `0`, a flat total (`40`), or a per-minute rate (`1/m`, `.5/m`):
           exactly what lib/janus_done.points_from_answer accepts, because
           the value is sent to janus's log route as the answer JM would type.

It prices only the entry itself. Tags stack on top by did-fast's own rules
(#家 #s897 #xk87 at 1分/min, #放松 → relax, #自然 under xk87 → 1 kids nature).

An entry longer than MAX_MINUTES matches nothing: a timer left running must
be asked about, not paid by rule. A missing doc or section is an empty
rulebook (everything is asked), never an error. Bad rows are skipped and
returned as warnings.

Python 3.9-clean (runs on Ix).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

DOC = Path.home() / "vault" / "g245" / "neon-habit-principles" / "fen.md"
MAX_MINUTES = 240

_HEADING_RE = re.compile(r"^#{1,6}\s+(.*)$")
_VALUE_RE = re.compile(r"^(?:\d+|\d*\.?\d+\s*/\s*m)$", re.IGNORECASE)
_ANNOT_RE = re.compile(r"\(\d*\)|[\[【]\d*G?[\]】]|\{\d*\}|(?<!\S)[@#]\S+")
_SEPARATOR_RE = re.compile(r"^[\s:\-|]+$")


@dataclass(frozen=True)
class Rule:
    entry: str      # normalized description
    project: str    # "" = any
    value: str      # "0", "40", "1/m"
    shown: str      # the Entry cell as written, for reports

    @property
    def label(self) -> str:
        return f"{self.shown}{' @' + self.project if self.project else ''} = {self.value}"


def normalize(desc) -> str:
    """A description as the rulebook compares it."""
    return " ".join(_ANNOT_RE.sub(" ", str(desc or "")).lower().split())


def _is_rulebook_heading(title: str) -> bool:
    low = title.lower()
    return "n156" in low and "rulebook" in low


def parse(text: str) -> Tuple[List[Rule], List[str]]:
    """(rules, warnings) from the doc's text."""
    rules: List[Rule] = []
    warnings: List[str] = []
    seen = set()
    inside = False
    header_skipped = False
    for raw in (text or "").splitlines():
        line = raw.strip()
        m = _HEADING_RE.match(line)
        if m:
            if inside:
                break
            inside = _is_rulebook_heading(m.group(1))
            continue
        if not inside or not line.startswith("|"):
            continue
        if _SEPARATOR_RE.match(line):
            continue
        cells = [c.strip().strip("`").strip() for c in line.strip("|").split("|")]
        if not header_skipped:          # the first table row is the header
            header_skipped = True
            continue
        if len(cells) < 3 or not any(cells):
            continue
        shown, project, value = cells[0], cells[1].lstrip("@"), cells[2].replace(" ", "")
        entry = normalize(shown)
        if not entry or "*" in shown:
            warnings.append(f"rulebook row skipped (entry must be a name, no wildcard): {line}")
            continue
        if not _VALUE_RE.match(value):
            warnings.append(f"rulebook row skipped (分 must be 0, a total or N/m): {line}")
            continue
        key = (entry, project)
        if key in seen:
            warnings.append(f"rulebook row skipped (duplicate of an earlier row): {line}")
            continue
        seen.add(key)
        rules.append(Rule(entry=entry, project=project, value=value, shown=shown))
    return rules, warnings


def load(path: Optional[Path] = None) -> Tuple[List[Rule], List[str]]:
    """The rulebook in the 分 doc. No doc or no section: ([], [])."""
    try:
        return parse(Path(path or DOC).read_text(encoding="utf-8"))
    except OSError:
        return [], []


def match(rules, desc, project, minutes) -> Optional[Rule]:
    """The rule for this entry, or None (ask JM)."""
    try:
        mins = int(minutes or 0)
    except (TypeError, ValueError):
        return None
    if mins <= 0 or mins > MAX_MINUTES:
        return None
    name, code = normalize(desc), str(project or "")
    if not name:
        return None
    any_project = None
    for r in rules or []:
        if r.entry != name:
            continue
        if r.project and r.project == code:
            return r
        if not r.project and any_project is None:
            any_project = r
    return any_project
