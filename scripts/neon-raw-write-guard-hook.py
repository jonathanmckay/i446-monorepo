#!/usr/bin/env python3
"""neon-raw-write-guard-hook — Claude Code PreToolUse hook (Bash) that blocks a
raw AppleScript WRITE to the Neon workbook.

Why (2026-11-26): a session answered "+15 hcbp" with
`osascript … set formula of range "Y332" of ws to (f & "+15")`. The write
landed in Excel and nowhere else: the ledger never saw it, that day's strict
check failed, and the book the readers use was 15 short until it was adopted.
Every Neon write goes through the excel-http daemon (lib/neon/excel.py:
write / batch_write / append / batch_append, always with a `src`); a typed 分
log goes through `tools/did/did-fast.py "+15 @hcbp <what>"`.

Blocks a Bash command that runs AppleScript (osascript, ix-osa.sh) against
Microsoft Excel and sets a cell's value or formula, unless it names only
another workbook (xk887, 计分卡, scorecard: the daemon does not serve those).
Reads, `save workbook`, `calculate` and anything inside a tool script are not
touched: the hook only sees the command text an agent typed.
Exit 2 + stderr = Claude Code refuses the call and shows why.
"""
from __future__ import annotations

import json
import re
import sys

_RUNS_APPLESCRIPT = re.compile(r"\bosascript\b|ix-osa(?:\.sh)?\b")
_WRITES_A_CELL = re.compile(r"\bset\s+(?:the\s+)?(?:value|formula|formula\s+r1c1|value2)\s+of\b", re.I)
_OTHER_WORKBOOKS = re.compile(r"xk887|计分卡|scorecard", re.I)

REASON = ("Blocked: a raw AppleScript write to the Neon workbook. It bypasses the ledger "
          "(2026-11-26: a raw `+15` on hcbi!Y failed that day's strict check). Write through the "
          "excel-http daemon instead: `tools/did/did-fast.py \"+15 @hcbp <what>\"` for a 分 log, or "
          "`from neon import excel; excel.batch_write(sheet, [{\"col\": …, \"value\": …, \"mode\": "
          "\"set\"|\"add\"|\"append\"|\"text\"}], date=\"M/D\", src=\"…\")` (lib/neon/excel.py). "
          "If the daemon write fails, stop and report it; do not go around it.")


def blocked(command: str) -> str | None:
    """Reason string if `command` is a raw AppleScript cell write to Neon, else None."""
    if not command or not _RUNS_APPLESCRIPT.search(command):
        return None
    if "Microsoft Excel" not in command or not _WRITES_A_CELL.search(command):
        return None
    if _OTHER_WORKBOOKS.search(command) and "Neon" not in command:
        return None
    return REASON


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    if data.get("tool_name") != "Bash":
        return 0
    reason = blocked((data.get("tool_input") or {}).get("command", ""))
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
