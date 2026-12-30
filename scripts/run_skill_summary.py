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
    # A past-day /-1t (label carries a date) has no block card to close.
    if "-1t" in label and not re.search(r"\d{4}-\d{2}-\d{2}|yesterday|\d{1,2}/\d{1,2}", label):
        closed = re.search(r"-1t closed", low) and not re.search(r"not closed|left open", low)
        parts.append("card closed" if closed else "card still open")
    if re.search(r"no holes|no data", low) and not rows:
        parts[1] = "no holes"
    cost = d.get("total_cost_usd")
    if cost:
        parts.append(f"${float(cost):.2f}")
    return "ok", " · ".join(parts)


def neg1l(label: str, time_msg: str, sweep_raw: str) -> tuple[str, str]:
    """The headless /-1l flash: the /-1t sweep's summary, then the pricing
    counts from `unpointed.py sweep` (JSON). Entries only JM can price are
    named by start time, never by description: an entry called "cannot sleep"
    would style the whole flash as a failure (janus.py _FLASH_FAIL)."""
    try:
        d = json.loads(sweep_raw)
    except ValueError:
        d = {}
    if not d.get("ok"):
        why = re.sub(r"\s+", " ", str(d.get("error") or "no reply"))[:100]
        return "fail", f"{label} failed: time logged, 分 not assigned ({why})"
    # "✓ /-1t · 2 entries logged · card closed · $0.40" → keep the entry count only.
    time_part = next((x for x in time_msg.split(" · ")[1:] if "logged" in x or "proposed" in x
                      or x == "no holes"), "")
    parts = [f"✓ {label}"] + ([f"time: {time_part}"] if time_part else [])
    priced = d.get("priced") or []
    pts = sum(int(round(float(x.get("points") or 0))) for x in priced)
    if not d.get("dry"):
        parts.append(f"{len(priced)} priced" + (f" (+{pts}分)" if pts else ""))
    needs = (d.get("needs") or []) + (d.get("failed") or [])
    if needs:
        times = ", ".join(str(n.get("start") or "?") for n in needs[:4])
        what = "unpointed" if d.get("dry") else "need 分"
        parts.append(f"{len(needs)} {what} ({times}{', …' if len(needs) > 4 else ''})")
    elif not d.get("dry"):
        parts.append("all priced")
    # Companion top-up (s+hcbp): minutes the week cell was short, now added.
    for hdr, add in sorted((d.get("companions") or {}).items()):
        if hdr != "error" and add:
            parts.append(f"{hdr} +{add}")
    if d.get("closed"):
        parts.append("✅ closed")
    return "ok", " · ".join(parts)


if __name__ == "__main__":
    if len(sys.argv) > 3 and sys.argv[1] == "--neg1l":
        print("\t".join(neg1l(sys.argv[2], sys.argv[3], sys.stdin.read())))
        sys.exit(0)
    status, msg = summarize(sys.argv[1] if len(sys.argv) > 1 else "/skill",
                            sys.stdin.read(), int(os.environ.get("RC") or 0))
    print(f"{status}\t{msg}")
