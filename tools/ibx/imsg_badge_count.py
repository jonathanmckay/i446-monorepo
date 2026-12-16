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

Threads, not messages (2026-12-16, JM: "said 14m but I saw 4 new threads").
The Dock badge counts unread MESSAGES; the card should say how many
conversations are waiting. A second Accessibility read counts the rows of the
Messages conversation list that offer "Mark as Read" (read rows offer "Mark as
Unread"); only action names are looked at, never a sender or a preview. The
list is virtualized, so only on-screen rows exist: new threads sort to the top
and are counted, an old unread thread below the fold is not. resolve() turns
badge + rows into the record:
  rows show N unread threads      -> count N                       (m:4)
  badge > 0, no unread row shown  -> count 1, bound "min"          (m:1+)
  rows unreadable (no window, a row with neither action), badge B
                                  -> count B, bound "max" if B > 1 (m:≤14)
"messages" keeps the raw badge. The "Mark as Read" name is inferred from the
read rows; no unread row was on screen to confirm it when this was written. If
it is wrong the rows read as unreadable and the card shows the ≤ form.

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
# Counts conversation rows by the read/unread action they offer. Prints
# "threads=U read=R other=O" or "nolist windows=N". Reads role, identifier and
# action names only. The transcript subtree is skipped: it is large and never
# holds the list.
THREADS_JXA = r"""
function run() {
  var p = Application("System Events").processes.byName("Messages");
  function attr(e, n) { try { var v = e.attributes.byName(n).value(); return v == null ? "" : String(v); } catch (x) { return ""; } }
  var list = null;
  function find(e, d) {
    if (list || d > 18) return;
    if (attr(e, "AXIdentifier") === "ConversationList") { list = e; return; }
    var kids = []; try { kids = e.uiElements(); } catch (x) {}
    for (var i = 0; i < kids.length && !list; i++) {
      if (attr(kids[i], "AXIdentifier") === "TranscriptCollectionView") continue;
      find(kids[i], d + 1);
    }
  }
  var wins = []; try { wins = p.windows(); } catch (x) {}
  for (var w = 0; w < wins.length && !list; w++) find(wins[w], 0);
  if (!list) return "nolist windows=" + wins.length;
  var unread = 0, read = 0, other = 0, kids = list.uiElements();
  for (var i = 0; i < kids.length; i++) {
    if (attr(kids[i], "AXRole") !== "AXGenericElement") continue;
    var a = ""; try { a = kids[i].actions.name().join("\n"); } catch (x) {}
    if (/Name:Mark as Read\b/.test(a)) unread++;
    else if (/Name:Mark as Unread\b/.test(a)) read++;
    else other++;
  }
  return "threads=" + unread + " read=" + read + " other=" + other;
}
"""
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


def parse_threads(out: str | None) -> int | None:
    """THREADS_JXA output -> unread threads on screen, or None when the rows
    cannot be trusted: no list, no rows, or a row offering neither action
    (the "Mark as Read" inference is then wrong, or Messages changed)."""
    mt = re.fullmatch(r"threads=(\d{1,4}) read=(\d{1,4}) other=(\d{1,4})", (out or "").strip())
    if not mt:
        return None
    unread, read, other = (int(x) for x in mt.groups())
    if other or unread + read == 0:
        return None
    return unread


def resolve(badge: int, threads: int | None) -> dict:
    """Badge (unread messages) + on-screen unread rows -> the imsg record.
    See the module docstring for the three cases."""
    rec = {"count": badge, "ok": True, "messages": badge}
    if badge == 0:
        return rec
    if threads is None:
        if badge > 1:           # one message is one thread
            rec["bound"] = "max"
        return rec
    if threads == 0:
        rec.update(count=1)
        if badge > 1:
            rec["bound"] = "min"
        return rec
    # Each unread thread holds at least one unread message.
    rec.update(count=min(threads, badge))
    return rec


def _tmux() -> str | None:
    for p in TMUX_CANDIDATES:
        if os.access(p, os.X_OK):
            return p
    return None


def via_tmux(script: str, jxa: bool = False) -> tuple[str | None, str]:
    """Run one AppleScript line (or, with jxa, a JavaScript source) under the
    tmux server. -> (stdout+stderr, why); the text is None when the hop itself
    failed (no tmux, no server, timeout). JXA goes through a temp file:
    run-shell expands tmux #-formats in its command, which a script would hit."""
    tmux = _tmux()
    if not tmux:
        return None, "tmux not found"
    fd, tmp = tempfile.mkstemp(prefix="imsg-badge-", suffix=".out")
    os.close(fd)
    marker = "__imsg_badge_done__"
    src = None
    if jxa:
        fd, src = tempfile.mkstemp(prefix="imsg-badge-", suffix=".js")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(script)
        what = "-l JavaScript '%s'" % src
    else:
        what = "-e '%s'" % script.replace("'", "'\\''")
    # The alarm lives inside the shelled command: run-shell's job belongs to
    # the tmux server, so killing this client would leave a hung osascript.
    inner = ("/usr/bin/perl -e 'alarm %d; exec @ARGV' /usr/bin/osascript %s > '%s' 2>&1; "
             "echo %s >> '%s'") % (INNER_TIMEOUT_S, what, tmp, marker, tmp)
    env = {k: v for k, v in os.environ.items() if k != "TMUX"}
    try:
        p = subprocess.run([tmux, "run-shell", inner], capture_output=True, text=True,
                           timeout=RUN_TIMEOUT_S, env=env)
        text = Path(tmp).read_text(encoding="utf-8", errors="replace")
    except Exception as e:  # timeout, unreadable temp file
        return None, "tmux run-shell failed: %s" % e
    finally:
        for f in (tmp, src):
            try:
                if f:
                    os.unlink(f)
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
    rows = None
    if count or verbose:
        # A failed or slow second read never fails the record: resolve()
        # falls back to the badge.
        rows, _ = via_tmux(THREADS_JXA, jxa=True)
    if verbose:
        wins, _ = via_tmux(WINDOWS_SCRIPT)
        print("badge=%r -> %r (%s); rows=%r; Messages windows=%r" % (out, count, why, rows, wins))
    if count is None:
        # Written, not skipped: dtd draws a failed record as m:? at once,
        # where a missing file would take MAX_AGE_S to show.
        rec = {"count": 0, "ok": False, "why": (why if out is None else out)[:200]}
    else:
        rec = resolve(count, parse_threads(rows))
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
