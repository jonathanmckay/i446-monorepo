#!/usr/bin/env python3
"""run_skill_summary.py <label>  (claude -p JSON on stdin, RC in env)

Prints "ok<TAB>summary" or "fail<TAB>reason" for scripts/run-skill.sh. The
summary is built from counts, not the model's prose: janus styles any flash
containing "error", "cannot", "not a" ... as a failure (janus.py _FLASH_FAIL),
and a successful report's last line often says "card left open: cannot ..."."""
import json
import os
import re
import sys


def summarize(label: str, raw: str, rc: int) -> tuple[str, str]:
    try:
        d = json.loads(raw)
    except ValueError:
        return "fail", f"{label} failed: claude exit {rc}, no JSON"
    text = str(d.get("result") or "")
    if rc or d.get("is_error"):
        first = text.strip().splitlines()[0][:120] if text.strip() else f"exit {rc}"
        return "fail", f"{label} failed: {first}"
    denied = d.get("permission_denials") or []
    if denied:
        names = sorted({str(x.get("tool_name", "?")) for x in denied})
        return "fail", f"{label} failed: blocked tool {', '.join(names)}"
    rows = [ln for ln in text.splitlines() if re.match(r"\s*\|\s*\d{1,2}:\d{2}\s*[-–—]\s*\d{1,2}:\d{2}\s*\|", ln)]
    verb = "proposed" if re.search(r"\bdry\b", label) else "logged"
    parts = [f"✓ {label}", f"{len(rows)} {'entry' if len(rows) == 1 else 'entries'} {verb}"]
    low = text.lower()
    # A past-day /-1l (label carries a date) has no block card to close.
    if "-1l" in label and not re.search(r"\d{4}-\d{2}-\d{2}|yesterday|\d{1,2}/\d{1,2}", label):
        closed = re.search(r"-1l closed", low) and not re.search(r"not closed|left open", low)
        parts.append("card closed" if closed else "card still open")
    if re.search(r"no holes|no data", low) and not rows:
        parts[1] = "no holes"
    cost = d.get("total_cost_usd")
    if cost:
        parts.append(f"${float(cost):.2f}")
    return "ok", " · ".join(parts)


if __name__ == "__main__":
    status, msg = summarize(sys.argv[1] if len(sys.argv) > 1 else "/skill",
                            sys.stdin.read(), int(os.environ.get("RC") or 0))
    print(f"{status}\t{msg}")
