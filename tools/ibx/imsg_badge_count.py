#!/usr/bin/env python3
"""Apple Messages unread count for dtd, read from the Dock badge on Ix.

2026-12-15. Ix may not read chat.db (JM: Full Disk Access is a non-starter),
and `lsappinfo -only StatusLabel` answers NULL for Messages while the Dock
shows a number, so the count comes from the Dock itself through Accessibility:
the AXStatusLabel of the Messages Dock item. That is the unread count only,
no senders and no text.

Accessibility is granted to tmux on Ix, not to python or osascript, and a
launchd job has no tmux ancestor, so the read hops through the tmux server
(`tmux run-shell`). Its output goes to a temp file: run-shell shows any stdout
in a pane, so the command must print nothing.

Writes ~/vault/z_ibx/inbox-counts-<host>-imsg.json in inbox_counts' snapshot
format with one record, "imsg"; inbox_counts.card_badge draws it as `m:N` on
the -1ibx ritual card and after the envelope on ibx s897. A failed read, or Messages
not running, writes the record with ok false, and dtd draws m:? (a dead
counter shows the same once its file goes stale): never a misleading 0 and
never silently blank.

The badge is only as fresh as Messages on Ix: with no Messages window open it
sat at 5 while the phone showed 1, and matched once a window was opened
(2026-12-15, one observation). `-v` prints the window count next to the badge.

Stdlib only, runs under macOS /usr/bin/python3. LaunchAgent
com.jm.imsg-badge-count (scripts/install-imsg-badge-count.sh), every 60 s.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inbox_counts as _ic  # noqa: E402

KEY = "imsg"
TMUX_CANDIDATES = ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/usr/bin/tmux")
BADGE_SCRIPT = ('tell application "System Events" to tell process "Dock" to return '
                'value of attribute "AXStatusLabel" of UI element "Messages" of list 1')
WINDOWS_SCRIPT = 'tell application "System Events" to tell process "Messages" to return count of windows'
# Rewrite an unchanged count only this often: every write makes terminal dtd
# reload and Syncthing ship the file (same reasoning as ibx0.UNCHANGED_REWRITE_S).
UNCHANGED_REWRITE_S = 270
INNER_TIMEOUT_S = 15
RUN_TIMEOUT_S = 25


def messages_running() -> bool:
    """A quit Messages keeps its Dock icon but shows no badge: that is not a 0."""
    return subprocess.run(["/usr/bin/pgrep", "-x", "Messages"], capture_output=True).returncode == 0


def parse_badge(out: str) -> int | None:
    """osascript output -> unread count. '3' -> 3; 'missing value' or '' (no
    badge on the Dock item) -> 0; an error line or anything else -> None."""
    s = (out or "").strip()
    if s in ("", "missing value"):
        return 0
    if re.fullmatch(r"\d{1,5}", s):
        return int(s)
    return None


def _tmux() -> str | None:
    for p in TMUX_CANDIDATES:
        if os.access(p, os.X_OK):
            return p
    return None


def via_tmux(applescript: str) -> tuple[str | None, str]:
    """Run one AppleScript line under the tmux server. -> (stdout+stderr, why);
    the text is None when the hop itself failed (no tmux, no server, timeout)."""
    tmux = _tmux()
    if not tmux:
        return None, "tmux not found"
    fd, tmp = tempfile.mkstemp(prefix="imsg-badge-", suffix=".out")
    os.close(fd)
    marker = "__imsg_badge_done__"
    # The alarm lives inside the shelled command: run-shell's job belongs to
    # the tmux server, so killing this client would leave a hung osascript.
    inner = ("/usr/bin/perl -e 'alarm %d; exec @ARGV' /usr/bin/osascript -e '%s' > '%s' 2>&1; "
             "echo %s >> '%s'") % (INNER_TIMEOUT_S, applescript.replace("'", "'\\''"), tmp, marker, tmp)
    env = {k: v for k, v in os.environ.items() if k != "TMUX"}
    try:
        p = subprocess.run([tmux, "run-shell", inner], capture_output=True, text=True,
                           timeout=RUN_TIMEOUT_S, env=env)
        text = Path(tmp).read_text(encoding="utf-8", errors="replace")
    except Exception as e:  # timeout, unreadable temp file
        return None, "tmux run-shell failed: %s" % e
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    if marker not in text:
        # tmux exits 0 with no server; the marker proves the command ran.
        return None, "tmux server did not run it: %s" % (p.stderr.strip() or "no output")
    return text.replace(marker, "").strip(), "ok"


def main() -> int:
    verbose = "-v" in sys.argv[1:]
    now = time.time()
    host = "%s-imsg" % _ic.host_slug()
    path = _ic.snapshot_path(host)
    if messages_running():
        out, why = via_tmux(BADGE_SCRIPT)
    else:
        out, why = None, "Messages is not running"
    count = parse_badge(out) if out is not None else None
    if verbose:
        wins, _ = via_tmux(WINDOWS_SCRIPT)
        print("badge=%r -> %r (%s); Messages windows=%r" % (out, count, why, wins))
    if count is None:
        # Written, not skipped: dtd draws a failed record as m:? at once,
        # where a missing file would take MAX_AGE_S to show.
        rec = {"count": 0, "ok": False, "why": (why if out is None else out)[:200]}
    else:
        rec = {"count": count, "ok": True}
    try:
        prev = json.loads(path.read_text(encoding="utf-8"))
        if (prev.get("habits") == {KEY: rec}
                and 0 <= now - float(prev.get("ts", 0)) < UNCHANGED_REWRITE_S):
            print(json.dumps({"skipped": "unchanged", KEY: rec}))
            return 0
    except Exception:
        pass
    _ic.write_snapshot({"ts": now, "host": host, "habits": {KEY: rec}})
    print(json.dumps({"path": str(path), KEY: rec}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
