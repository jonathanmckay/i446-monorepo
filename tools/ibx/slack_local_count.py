#!/usr/bin/env python3
"""XBOX Slack, Outlook and Teams unread counts for dtd, read locally on Straylight.

Outlook ("ibx i9") and Teams ("teams") come from their Dock badges; see DOCK_APPS.

2026-12-08. There is no XBOX Slack token (a Microsoft-approved app would be
needed), and driving the work Chrome with Claude in Chrome would ship XBOX
messages to an outside service. The Slack desktop app already keeps a
per-workspace unread state in its own root-state.json
(webapp.teams.<team_id>.unreads.{unreads,unreadHighlights}); this reads only
those numbers plus workspace names, never channels or message text.

Writes ~/vault/z_ibx/inbox-counts-<host>-slack.json in inbox_counts' snapshot
format with one habit, "slack i9"; dtd's read_badges merges it with the other
hosts' files. Also writes ~/files/i447/slack-probe.txt (workspace ids, names,
values, file age) whenever it changes, so Ix can check the mapping and whether
`unreads` is a real count or a 0/1 flag.

Stdlib only, runs under macOS /usr/bin/python3. LaunchAgent com.jm.slack-i9-count
(scripts/install-slack-i9-count.sh) runs it every 60 s.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
STATE_PATHS = [
    HOME / "Library/Application Support/Slack/storage/root-state.json",
    HOME / "Library/Containers/com.tinyspeck.slackmacgap/Data/Library/Application Support/Slack/storage/root-state.json",
]
Z_IBX = HOME / "vault/z_ibx"
DIAG = HOME / "files/i447/slack-probe.txt"
CONFIG = HOME / ".config/ibx/slack-local.json"  # {"slack i9": "<team_id>"} pins the team
XBOX_RE = re.compile(r"xbox", re.I)
NAME_KEYS = ("name", "team_name", "domain", "url", "enterprise_name", "enterprise_domain")


def host_slug() -> str:
    return re.sub(r"[^a-z0-9-]+", "-", socket.gethostname().split(".")[0].lower()).strip("-")


def load_state() -> tuple[dict, Path] | tuple[None, None]:
    for p in STATE_PATHS:
        if p.is_file():
            with open(p, encoding="utf-8") as f:
                return json.load(f), p
    return None, None


def team_names(state: dict, team_ids: list[str]) -> dict[str, list[str]]:
    """Name-ish strings for each team id: under webapp.teams.<id> itself, and in
    any dict elsewhere whose id/team_id/enterprise_id equals the team id."""
    out: dict[str, list[str]] = {t: [] for t in team_ids}

    def add(tid, d):
        for k in NAME_KEYS:
            v = d.get(k)
            if isinstance(v, str) and v and f"{k}={v}" not in out[tid]:
                out[tid].append(f"{k}={v[:80]}")

    teams = ((state.get("webapp") or {}).get("teams") or {})
    for tid in team_ids:
        if isinstance(teams.get(tid), dict):
            add(tid, teams[tid])

    def walk(x, depth=0):
        if depth > 8:
            return
        if isinstance(x, dict):
            for idk in ("id", "team_id", "teamId", "enterprise_id", "enterpriseId"):
                v = x.get(idk)
                if isinstance(v, str) and v in out:
                    add(v, x)
            for v in x.values():
                walk(v, depth + 1)
        elif isinstance(x, list):
            for v in x[:200]:
                walk(v, depth + 1)

    walk(state)
    return out


def slack_running() -> bool:
    return subprocess.run(["/usr/bin/pgrep", "-x", "Slack"], capture_output=True).returncode == 0


def pick_team(unreads: dict, names: dict) -> tuple[str | None, str]:
    try:
        pinned = json.loads(CONFIG.read_text()).get("slack i9")
        if pinned:
            return (pinned, "config") if pinned in unreads else (None, f"config team {pinned} not in root-state")
    except FileNotFoundError:
        pass
    except Exception as e:
        return None, f"bad config: {e}"
    hits = [t for t in unreads if any(XBOX_RE.search(s) for s in names.get(t, []))]
    if len(hits) == 1:
        return hits[0], "name match"
    return None, f"{len(hits)} teams match /xbox/; pin one in {CONFIG}"


# Outlook and Teams (2026-12-08): their Dock badges, read with lsappinfo. The
# Agency / WorkIQ fetch ibx uses had been failing on Straylight since 12/3; the
# badge is local, carries only a number, and needs no Microsoft login. Outlook's
# badge is its Inbox unread count; new Teams' is unread chats + activity.
DOCK_APPS = {
    "ibx i9": ("com.microsoft.Outlook",),
    "teams": ("com.microsoft.teams2", "com.microsoft.teams"),
}

# Badges that say "something is unread" but are not a pending count. Teams'
# Dock number folds in the Activity feed (reactions, channel posts), so it read
# 11 with zero unread chats (2026-12-08, JM: "teams number says 11 but it's
# actually 0"). A nonzero badge shows as a dot ("✉0•"); no badge stays "✉0".
DOCK_PRESENCE_ONLY = frozenset({"teams"})


def parse_status_label(out: str) -> str | None:
    """lsappinfo `-only StatusLabel` output -> the badge text ('' = no badge)."""
    m = re.search(r'"label"\s*=\s*"([^"]*)"', out)
    return m.group(1) if m else ""


def dock_record(label: str | None, counted: bool = True) -> dict | None:
    """Badge text -> habit record. None (app not running) -> None (left off).
    '7' -> 7; '' -> 0; '•' or other non-numeric -> unread without a count.
    counted=False treats any badge (digits included) as unread without a count."""
    if label is None:
        return None
    digits = re.sub(r"\D", "", label)
    if digits and not counted:
        digits = "" if int(digits) else digits
    if digits:
        return {"count": int(digits), "ok": True}
    if label.strip():
        return {"count": 1, "ok": True, "badge_count": 0, "badge_ok": True, "dot": True}
    return {"count": 0, "ok": True}


def dock_label(bundle_ids: tuple[str, ...]) -> str | None:
    """Badge text of the first running app among bundle_ids, None if none runs."""
    for bid in bundle_ids:
        asn = subprocess.run(["/usr/bin/lsappinfo", "find", f"bundleid={bid}"],
                             capture_output=True, text=True).stdout.strip().split()
        if not asn:
            continue
        out = subprocess.run(["/usr/bin/lsappinfo", "info", "-only", "StatusLabel", asn[0]],
                             capture_output=True, text=True).stdout
        return parse_status_label(out)
    return None


def write_atomic(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)


def main() -> int:
    now = time.time()
    host = f"{host_slug()}-slack"
    state, path = load_state()
    running = slack_running()
    lines = [f"== slack_local_count {host}  slack_running={running}"]
    unreads: dict[str, dict] = {}
    if state is None:
        lines.append("no root-state.json found")
        names = {}
    else:
        age = int(now - path.stat().st_mtime)
        lines.append(f"root-state: {path}  age_s={age}")
        for tid, t in ((state.get("webapp") or {}).get("teams") or {}).items():
            u = (t or {}).get("unreads") if isinstance(t, dict) else None
            if isinstance(u, dict):
                unreads[tid] = {k: v for k, v in u.items() if isinstance(v, (int, float, bool))}
        names = team_names(state, list(unreads))
        for tid, u in sorted(unreads.items()):
            lines.append(f"{tid}  {json.dumps(u, sort_keys=True)}  {' | '.join(names.get(tid, [])) or '(no name found)'}")

    team, why = pick_team(unreads, names) if unreads else (None, "no per-team unreads")
    habits = {}
    if team:
        u = unreads[team]
        # `unreads` is a 0/1 flag, not a count (2026-12-08: m5x2 had 182 unread
        # messages across 6 channels with unreads=1). The real count Slack keeps
        # is unreadHighlights (mentions + DMs, its Dock number), shown as the
        # badge; the raw count stays the flag so 0 still means nothing unread.
        # `dot`: channels unread but nothing addressed to JM -> "si:0•".
        # ok only while Slack runs: a quit app leaves a frozen file behind.
        flag = 1 if u.get("unreads") else 0
        hl = int(u.get("unreadHighlights", 0))
        habits["slack i9"] = {"count": flag, "ok": running,
                              "badge_count": hl, "badge_ok": running,
                              "dot": bool(flag and hl == 0), "team": team}
    lines.append(f"slack i9 -> {habits.get('slack i9')}  ({why})")

    for habit, bids in DOCK_APPS.items():
        try:
            label = dock_label(bids)
        except Exception as e:  # never let one app break the Slack count
            label = None
            lines.append(f"{habit}: lsappinfo failed: {e}")
        rec = dock_record(label, counted=habit not in DOCK_PRESENCE_ONLY)
        if rec:
            habits[habit] = rec
        lines.append(f"{habit} dock badge={label!r} -> {rec}")

    write_atomic(Z_IBX / f"inbox-counts-{host}.json",
                 json.dumps({"ts": now, "host": host, "habits": habits},
                            ensure_ascii=False, separators=(",", ":")))

    # Diagnostic: rewrite only when the content (minus age) changes, plus a
    # max-age line refreshed hourly, so Syncthing isn't churned every minute.
    def stable(text: str) -> list[str]:
        return [l for l in text.splitlines() if l and not l.startswith(("== 20", "root-state:"))]

    full = "\n".join(lines) + "\n"
    old = DIAG.read_text(encoding="utf-8") if DIAG.exists() else ""
    old_age = now - DIAG.stat().st_mtime if DIAG.exists() else 1e9
    if stable(full) != stable(old) or old_age > 3600:
        write_atomic(DIAG, f"== {time.strftime('%Y-%m-%d %H:%M:%S')}\n{full}")
    if "-v" in sys.argv:
        print(full, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
