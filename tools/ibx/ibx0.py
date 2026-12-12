#!/usr/bin/env python3
"""
ibx0 — Unified inbox: Gmail + iMessages + Slack in one queue.
Fetches from all sources, sorts by timestamp, presents as a single card stream.
"""

import json
import os
import queue
import re
import readline  # enables line editing (backspace, arrows) in input()
import select
import subprocess
import sys
import termios  # single-keypress reader for instant action keys
import threading
import time
import warnings
warnings.filterwarnings("ignore")
from datetime import datetime, timedelta
from pathlib import Path

# ── Import source modules ─────────────────────────────────────────────────────
sys.path.insert(0, os.path.dirname(__file__))
import ibx as _ibx
import imsg as _imsg
import slack as _slack
# Use the same response-time clamp as the personal dashboard so /ibx
# stats match what the project blocking dashboard reports.
sys.path.insert(0, str(Path(__file__).parent.parent / "personal-dashboard"))
try:
    from comms_response_clamp import clamp_response_hours_unix as _clamp_response_hours_unix
except (Exception, SystemExit):
    _clamp_response_hours_unix = None
try:
    import outlook_agency as _outlook
    _outlook_imported = True
except (Exception, SystemExit):
    try:
        import outlook_workiq as _outlook
        _outlook_imported = True
    except ImportError:
        _outlook = None
        _outlook_imported = False

try:
    import teams_agency as _teams
    _teams_imported = True
except (Exception, SystemExit):
    try:
        import teams_workiq as _teams
        _teams_imported = True
    except ImportError:
        _teams = None
        _teams_imported = False

# Single source of truth for cross-host source gating. Combines hostname
# detection, env-var overrides, and cred-presence checks. Always re-evaluated
# (no module-level cache) so tests can monkeypatch socket.gethostname / env.
import inbound_sources as _sources


def _outlook_active():
    return _outlook_imported and _sources.is_available("outlook")


def _teams_active():
    return _teams_imported and _sources.is_available("teams")


# Back-compat aliases used in legacy call-sites and external tests. These
# evaluate at module import time, then again at each fetch site via the
# helpers above.
_outlook_available = _outlook_imported
_teams_available = _teams_imported

import anthropic
from rich import box
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.rule import Rule
from rich.text import Text

console = Console()
ai = anthropic.Anthropic()


# ── /-2n module loader (filename has leading dash, can't import normally) ────
def _load_two_n():
    import importlib.util
    p = Path(__file__).parent / "-2n.py"
    spec = importlib.util.spec_from_file_location("_two_n_mod", p)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


_two_n = _load_two_n()


# ── Per-habit pending counts + auto-close (2026-11-12) ───────────────────────
# Replaces the first-inbox-zero-of-the-day batch close of all six inbox habits.
# Each fetcher records whether its channel(s) answered; after every completed
# fetch cycle the TUI writes a snapshot of what is still pending per habit to
# the synced vault (dtd badges the cards from it, ``ibx i9 (4) [20] ✉3``) and
# closes only the habits whose channels all answered and came back empty.
# Rules from the rubber-duck review: the queue is windowed to the previous 地支
# block, so a bare zero means "nothing in the last few hours", not "inbox
# empty" — therefore
#   * headless --counts never closes anything (a 00:05 cron tick would have
#     credited every habit for the new day),
#   * timer-driven wrapper re-runs (IBX_AUTORUN=1) never close anything,
#   * nothing closes before the 卯 block (04:00),
#   * a channel counts as answered only when its fetcher returned inside the
#     cycle timeout AND reported success (Outlook/Teams return [] on a dead
#     Agency binary, so they carry an explicit last_fetch_ok sentinel).
import inbox_counts as _ic

_DID_FAST = Path.home() / "i446-monorepo/tools/did/did-fast.py"
_AUTODONE_JSON = Path.home() / ".claude/skills/ibx0/.autodone.json"
_LEGACY_AUTODONE = Path.home() / ".claude/skills/ibx0/.last-autodone-date"  # /ibx0 skill: all done today
_AUTOCLOSE_EARLIEST_HOUR = 4  # 卯 block start

# channel -> True/False, written by the fetchers (each thread its own keys).
_chan_flags: dict = {}
# {"ok": {channel: True/False/None}} for the most recent COMPLETED cycle;
# replaced wholesale (one dict assignment) so readers never see a half-built map.
_latest_cycle = {"ok": {}}
_snap_dirty = threading.Event()


def _slack_workspaces():
    try:
        with open(_slack.CONFIG_FILE) as f:
            return list(json.load(f).keys())
    except Exception:
        return []


def _source_channels(source):
    if source == "email":
        return [f"gmail:{a['name']}" for a in _ibx.ACCOUNTS]
    if source == "slack":
        return [f"slack:{ws}" for ws in _slack_workspaces()]
    return [source]  # imsg / outlook / teams


def _cycle_channel_ok(returned_sources):
    """channel_ok for one fetch cycle: only sources whose future returned in
    time contribute; a channel whose fetcher never set a flag stays None.
    A fetcher that finishes AFTER its timeout still writes _chan_flags, but
    its source is not in returned_sources, so that late True is never read."""
    ok = {}
    for src in returned_sources:
        for ch in _source_channels(src):
            ok[ch] = _chan_flags.get(ch)
    return ok


def _autoclose_allowed(now=None):
    """Only an interactive, user-initiated run after the 卯 block may close."""
    if os.environ.get("IBX_AUTORUN") == "1" or os.environ.get("IBX_NO_AUTOCLOSE") == "1":
        return False
    try:
        if not sys.stdin.isatty():
            return False
    except Exception:
        return False
    return (now or datetime.now()).hour >= _AUTOCLOSE_EARLIEST_HOUR


def _autodone_today():
    today = datetime.now().date().isoformat()
    done = set()
    try:
        if _LEGACY_AUTODONE.read_text().strip() == today:
            done.update(_ic.HABIT_CHANNELS)
    except OSError:
        pass
    try:
        d = json.loads(_AUTODONE_JSON.read_text())
        if d.get("date") == today:
            done.update(d.get("habits", []))
    except Exception:
        pass
    return done


def _write_autodone(habits):
    try:
        _AUTODONE_JSON.parent.mkdir(parents=True, exist_ok=True)
        _AUTODONE_JSON.write_text(json.dumps(
            {"date": datetime.now().date().isoformat(), "habits": sorted(habits)}))
    except OSError:
        pass


def _autoclose_habits(snapshot):
    """Close (via did-fast) every habit the snapshot proves empty and that is
    not yet closed today. Claims them in the state file first so a cycle two
    seconds later cannot double-run did-fast; releases them again on failure
    so a later cycle retries. did-fast runs off the main thread so the TUI
    never waits on an Excel write. Returns the habits it set out to close."""
    if not _autoclose_allowed():
        return []
    done = _autodone_today()
    todo = [h for h in _ic.zero_habits(snapshot) if h not in done]
    if not todo:
        return []
    _write_autodone(done | set(todo))

    def _run():
        try:
            proc = subprocess.run(
                ["python3", str(_DID_FAST), ", ".join(todo)],
                capture_output=True, text=True, timeout=90,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired) as e:
            _write_autodone(_autodone_today() - set(todo))
            console.print(f"[dim]auto-close skipped: {e}[/dim]")
            return
        if proc.returncode == 0:
            console.print(f"[dim]✓ auto-closed (inbox empty): {', '.join(todo)}[/dim]")
            try:
                subprocess.Popen(["python3", str(_DID_FAST), "--refresh-cache"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass
        else:
            _write_autodone(_autodone_today() - set(todo))
            err = (proc.stderr or proc.stdout or "").strip()[:200]
            console.print(f"[dim]auto-close failed for {', '.join(todo)}: {err}[/dim]")

    threading.Thread(target=_run, daemon=True).start()
    return todo


def _publish_snapshot(pending_items, allow_close=True):
    """Once per completed fetch cycle: write the per-habit snapshot for dtd
    from what is STILL pending in the live queue (not from the raw fetch, so
    an item that fell out of the block window while still on screen keeps
    counting), then auto-close the habits the snapshot proves empty."""
    if not _snap_dirty.is_set():
        return None
    _snap_dirty.clear()
    seen, items = set(), []
    for it in pending_items:
        uid = _item_uid(it)
        if uid in seen:
            continue
        seen.add(uid)
        items.append(it)
    snap = _ic.build_snapshot(items, dict(_latest_cycle["ok"]))
    try:
        _ic.write_snapshot(snap)
    except Exception as e:
        console.print(f"[dim]inbox-counts write failed: {e}[/dim]")
    if allow_close:
        _autoclose_habits(snap)
    return snap


def _render_block_status():
    """Print the current 2h block's -1g status panel + response stats (idle screen)."""
    if _two_n is None or not hasattr(_two_n, "render_block_status_panel"):
        return
    try:
        block_replies = _block_reply_count()
        block_archived = _block_archive_count()
        day_avg, day_count = _day_avg_response()
        day_archived = _day_archive_count()
        stats_lines = [f"[dim]📨 {block_replies} replied · 📦 {block_archived} archived this block[/dim]"]
        day_parts = []
        if day_avg is not None:
            day_parts.append(f"📨 {day_count} replied, avg {day_avg:.0f}m")
        day_parts.append(f"📦 {day_archived} archived today")
        stats_lines.append(f"[dim]{' · '.join(day_parts)}[/dim]")
        stats_line = "\n".join(stats_lines)
        console.print(_two_n.render_block_status_panel(stats_line=stats_line))
    except Exception:
        pass

# ── Single-line fetch status ─────────────────────────────────────────────────
_fetch_status: dict[str, str] = {}  # source -> status string
_live: "Live | None" = None  # set during concurrent fetch

_SOURCE_ORDER = ["Gmail", "iMsg", "Slack", "Outlook", "Teams"]

def _status_line() -> Text:
    """Render current fetch status as a single Rich Text line."""
    parts = Text()
    for i, src in enumerate(_SOURCE_ORDER):
        if i > 0:
            parts.append(" | ", style="dim")
        status = _fetch_status.get(src, "")
        if not status:
            parts.append(src, style="dim")
        elif status.startswith("✓"):
            parts.append(f"{src} {status}", style="green")
        elif status.startswith("✗"):
            parts.append(f"{src} {status}", style="yellow")
        else:
            parts.append(f"{src} {status}", style="dim")
    return parts

def _update_status(source: str, status: str):
    """Update a source's status and refresh the live display."""
    _fetch_status[source] = status
    if _live is not None:
        _live.update(_status_line())

# ── Type badge colors ─────────────────────────────────────────────────────────
TYPE_STYLE = {
    "email": "bold green",
    "imsg":  "bold magenta",
    "slack": "bold blue",
    "outlook": "bold cyan",
    "teams": "bold yellow",
}
TYPE_LABEL = {
    "email": "EMAIL",
    "imsg":  "IMSG",
    "slack": "SLACK",
    "outlook": "OUTLOOK",
    "teams": "TEAMS",
}

# ── Archive log (SQLite) — single source of truth for all reply/archive stats ─
_ARCHIVE_DB_PATH = Path.home() / ".config" / "ibx" / "archive_log.db"
_archive_db_conn = None


def _get_archive_db():
    """Lazy-init SQLite connection for archive logging."""
    global _archive_db_conn
    if _archive_db_conn is not None:
        return _archive_db_conn
    import sqlite3
    _ARCHIVE_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    _archive_db_conn = sqlite3.connect(str(_ARCHIVE_DB_PATH))
    _archive_db_conn.execute("""
        CREATE TABLE IF NOT EXISTS archive_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp REAL NOT NULL,
            item_uid TEXT NOT NULL,
            action TEXT NOT NULL,
            message_type TEXT NOT NULL,
            response_min REAL,
            UNIQUE(item_uid, action)
        )
    """)
    # Migrate existing DBs that lack the response_min column
    try:
        _archive_db_conn.execute("ALTER TABLE archive_log ADD COLUMN response_min REAL")
    except Exception:
        pass  # column already exists
    # Prune entries older than 7 days
    _archive_db_conn.execute(
        "DELETE FROM archive_log WHERE timestamp < ?",
        (time.time() - 7 * 86400,),
    )
    _archive_db_conn.commit()
    return _archive_db_conn


def _compute_response_min(item):
    """Compute response time in minutes for an item. Returns None if unavailable."""
    received = item.get("received_at", 0.0)
    if not received:
        return None
    now = time.time()
    if _clamp_response_hours_unix is not None:
        elapsed_min = _clamp_response_hours_unix(now, received) * 60.0
    else:
        elapsed_min = (now - received) / 60
    if elapsed_min < 0 or elapsed_min > 10080:
        return None
    return elapsed_min


def _log_archive(item, action):
    """Record a confirmed archive/delete/reply action. Never raises."""
    try:
        uid = _item_uid(item)
        if not uid:
            return
        uid_str = f"{uid[0]}:{uid[1]}"
        resp_min = _compute_response_min(item) if action == "reply" else None
        db = _get_archive_db()
        db.execute(
            "INSERT OR IGNORE INTO archive_log (timestamp, item_uid, action, message_type, response_min) VALUES (?, ?, ?, ?, ?)",
            (time.time(), uid_str, action, item.get("type", ""), resp_min),
        )
        db.commit()
        _push_archive_db_to_ix()
    except Exception:
        pass


_last_archive_push = 0.0


def _push_archive_db_to_ix():
    """archive_log.db lives under ~/.config (not vault-synced across hosts),
    but the dashboard's Project Bocking chart reads it exclusively on ix,
    where the dashboard server runs. Found 2026-07-21 while adding
    block-granularity Bocking data: ix's copy was over a month stale (last
    write June 20) since nothing ever pushed to it — /inbound normally runs
    on the laptop, not ix, so this silently made the *existing* daily-view
    overlay stale too, not just the new block feature. Throttled to once a
    minute: archiving happens at interactive speed, not worth an scp per
    action."""
    global _last_archive_push
    now = time.time()
    if now - _last_archive_push < 60:
        return
    _last_archive_push = now
    host_file = Path.home() / ".claude" / ".host-name"
    if host_file.exists() and host_file.read_text().strip() == "ix":
        return
    try:
        subprocess.run(
            ["scp", "-q", str(_ARCHIVE_DB_PATH), f"ix:{_ARCHIVE_DB_PATH}"],
            capture_output=True, timeout=15,
        )
    except Exception:
        pass


def _block_archive_count():
    """Count distinct items archived/processed during the current 2h block."""
    if not _two_n:
        return 0
    try:
        _, _, block_start, _ = _two_n.get_current_block()
        now = datetime.now()
        sh, sm = map(int, block_start.split(":"))
        block_start_epoch = now.replace(hour=sh, minute=sm, second=0, microsecond=0).timestamp()
        db = _get_archive_db()
        cursor = db.execute(
            "SELECT COUNT(DISTINCT item_uid) FROM archive_log WHERE timestamp >= ?",
            (block_start_epoch,),
        )
        return cursor.fetchone()[0]
    except Exception:
        return 0


def _block_reply_count():
    """Count distinct replies made during the current 2h block (from archive_log)."""
    if not _two_n:
        return 0
    try:
        _, _, block_start, _ = _two_n.get_current_block()
        now = datetime.now()
        sh, sm = map(int, block_start.split(":"))
        block_start_epoch = now.replace(hour=sh, minute=sm, second=0, microsecond=0).timestamp()
        db = _get_archive_db()
        cursor = db.execute(
            "SELECT COUNT(DISTINCT item_uid) FROM archive_log WHERE timestamp >= ? AND action = 'reply'",
            (block_start_epoch,),
        )
        return cursor.fetchone()[0]
    except Exception:
        return 0


def _day_avg_response():
    """Return (avg_minutes, reply_count) for the day from archive_log. Returns (None, 0) if no replies.
    Count includes ALL replies; avg only uses those with response_min data."""
    try:
        today_midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        db = _get_archive_db()
        cursor = db.execute(
            "SELECT AVG(response_min), "
            "  (SELECT COUNT(DISTINCT item_uid) FROM archive_log WHERE timestamp >= ? AND action = 'reply') "
            "FROM archive_log WHERE timestamp >= ? AND action = 'reply' AND response_min IS NOT NULL",
            (today_midnight, today_midnight),
        )
        row = cursor.fetchone()
        avg, count = row[0], row[1]
        if count == 0:
            return None, 0
        return avg, count
    except Exception:
        return None, 0


def _day_archive_count():
    """Count distinct items archived today (all actions)."""
    try:
        today_midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        db = _get_archive_db()
        cursor = db.execute(
            "SELECT COUNT(DISTINCT item_uid) FROM archive_log WHERE timestamp >= ?",
            (today_midnight,),
        )
        return cursor.fetchone()[0]
    except Exception:
        return 0


def _parse_received_at(item) -> float:
    """Extract received epoch from any item type. Returns 0.0 if unavailable."""
    try:
        t = item["type"]
        if t in ("email", "outlook", "teams"):
            date_str = item.get("_data", {}).get("email", {}).get("date", "")
            if not date_str:
                date_str = item.get("_data", {}).get("date", "")
            if date_str:
                dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
                return dt.timestamp()
        elif t == "slack":
            ts = item.get("ts", 0.0)
            if ts:
                return float(ts)
        elif t == "imsg":
            date_str = item.get("_data", {}).get("thread", {}).get("latest_date", "")
            if date_str:
                # Format like "apr 05, 01:30pm"
                dt = datetime.strptime(date_str, "%b %d, %I:%M%p")
                dt = dt.replace(year=datetime.now().year)
                return dt.timestamp()
    except Exception:
        pass
    return 0.0

def _print_response_stats(item):
    """Print response time for this reply and running day average.
    Data is already persisted in archive_log via _log_archive; this just prints."""
    elapsed_min = _compute_response_min(item)
    if elapsed_min is None:
        return
    # Query running average from archive_log
    day_avg, day_count = _day_avg_response()
    def fmt(m):
        return f"{m:.0f}m"
    if day_count > 1:
        console.print(
            f"[dim]⏱ Response time: {fmt(elapsed_min)} · "
            f"Day avg: {fmt(day_avg)} ({day_count} replies)[/dim]"
        )
    else:
        console.print(
            f"[dim]⏱ Response time: {fmt(elapsed_min)} (1st reply)[/dim]"
        )

# ── Normalize items ───────────────────────────────────────────────────────────

def normalize_email(msg_ref, service, account):
    """Fetch and normalize a Gmail message into a unified item."""
    try:
        email = _ibx.get_email(service, msg_ref["id"])
        email["_account"] = account
    except Exception as e:
        return None
    # Skip messages sent by the user (thread-level inbox can surface sent replies)
    from_addr = re.search(r'<([^>]+)>', email.get("from", ""))
    if from_addr and from_addr.group(1).lower() in MY_EMAILS:
        return None
    item = {
        "type": "email",
        "source": ACCOUNT_DISPLAY.get(account, account),
        "from": email.get("from", ""),
        "to": email.get("to", ""),
        "cc": email.get("cc", ""),
        "preview": email.get("subject", "(no subject)"),
        "body": email.get("body", ""),
        "ts": 0.0,  # Gmail doesn't give easy sort ts; use fetch order
        "_data": {"email": email, "service": service},
    }
    item["received_at"] = _parse_received_at(item)
    return item

def normalize_imsg(thread):
    """Normalize an iMessage thread card into a unified item."""
    try:
        # Parse latest_date like "apr 05, 01:30pm"
        ts = 0.0
    except Exception:
        ts = 0.0
    item = {
        "type": "imsg",
        "source": "iMessage",
        "from": thread.get("display_name", ""),
        "preview": thread.get("last_message", "")[:80],
        "body": thread.get("conversation", ""),
        "ts": ts,
        "_data": {"thread": thread},
    }
    item["received_at"] = _parse_received_at(item)
    return item

def normalize_slack(thread, token, workspace):
    """Normalize a Slack thread into a unified item."""
    try:
        ts = float(thread.get("latest_ts", 0))
    except Exception:
        ts = 0.0
    msgs = thread.get("messages", [])
    body = "\n".join(f"{m['sender']} ({m['time']}): {m['text']}" for m in msgs)
    item = {
        "type": "slack",
        "source": workspace,
        "from": thread.get("display_name", ""),
        "preview": msgs[-1]["text"][:80] if msgs else "",
        "body": body,
        "ts": ts,
        "_data": {"thread": thread, "token": token, "workspace": workspace},
    }
    item["received_at"] = _parse_received_at(item)
    return item

# ── Display ───────────────────────────────────────────────────────────────────

def display_card(item, idx, total):
    console.print()
    t = item["type"]
    badge = f"[{TYPE_STYLE[t]}] {TYPE_LABEL[t]} [/{TYPE_STYLE[t]}]"
    source = f"[dim]{item['source']}[/dim]"
    counter = f"[dim][{idx}/{total}][/dim]"

    header = Text()
    header.append(f"FROM:    ", style="bold dim")
    header.append(item["from"] or "(unknown)", style="bold cyan")
    if item.get("to"):
        header.append(f"\nTO:      ", style="bold dim")
        header.append(item["to"], style="dim white")
    if item.get("cc"):
        header.append(f"\nCC:      ", style="bold dim")
        header.append(item["cc"], style="dim white")
    header.append(f"\nSUBJECT: ", style="bold dim")
    header.append(item["preview"], style="white")
    # Show message count for grouped Teams threads
    msg_count = item.get("_data", {}).get("msg_count", 0)
    if msg_count > 1:
        header.append(f"  ({msg_count} messages)", style="bold yellow")

    # Show received date/time in local time if available
    date_str = item.get("_data", {}).get("date", "")
    if date_str:
        try:
            sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
            import daytime  # noqa: E402  shared "now"/"today" resolution — see lib/daytime.py
        except ImportError:
            daytime = None
        try:
            dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            local_dt = dt.astimezone(daytime.active_zone() if daytime else None)
            header.append(f"\nDATE:    ", style="bold dim")
            header.append(local_dt.strftime("%a %b %d, %I:%M %p %Z"), style="dim white")
        except Exception:
            pass

    title = f"{badge}  {source}  {counter}"
    console.print(Panel(header, title=title, border_style="dim", box=box.SIMPLE_HEAD, padding=(0, 1)))

    # Body — show last ~2000 chars, cap at 20 lines after wrapping
    # Keep the LAST lines (newest messages) when truncating
    raw_body = item["body"][-2000:] if item["body"] else "(no content)"
    import shutil
    term_width = shutil.get_terminal_size().columns - 6  # panel padding + border
    # Wrap long lines manually to control line count
    wrapped = []
    for line in raw_body.splitlines():
        while len(line) > term_width:
            wrapped.append(line[:term_width])
            line = line[term_width:]
        wrapped.append(line)
    # Store full wrapped body for expand; truncate display to last 20 lines
    item["_full_body"] = "\n".join(wrapped)
    if len(wrapped) > 20:
        wrapped = ["…"] + wrapped[-20:]
    body = "\n".join(wrapped)
    console.print(Panel(body, box=box.SIMPLE, border_style="dim", padding=(0, 1)))

def print_help():
    console.print(
        "\n[dim]Commands:[/dim]  "
        "[bold]e[/bold] archive/done  "
        "[bold]d[/bold] delete  "
        "[bold]r <text>[/bold] reply  "
        "[bold]R <text>[/bold] reply-all  "
        "[bold]p <instruction>[/bold] pipe (AI draft)  "
        "[bold]s[/bold] skip  "
        "[bold]t <text>[/bold] todo  "
        "[bold]x[/bold] expand  "
        "[bold]o[/bold] open  "
        "[bold]c[/bold] check now  "
        "[bold]f[/bold] fetch new  "
        "[bold]q[/bold] quit  "
        "[bold]R[/bold] reload  "
        "[dim]single-key actions (no Enter); <text> cmds & free-text → Claude still need Enter[/dim]\n"
    )

# ── Single-keypress reader ───────────────────────────────────────────────────

# Instant action keys fire on ONE keypress (no Enter). Everything else (compose
# commands r/R/p/P/t <text> and free-text → Claude) falls into line mode so the
# user keeps typing. NOTE: a Claude free-text message can no longer START with an
# instant key char (e/x/d/s/o/c/f/q/a); use `p <instruction>` for those.
INSTANT_KEYS = set("aexdsocfq?")


def read_command(prompt: str) -> str:
    """Read a command. Instant keys (INSTANT_KEYS) return on a single keypress;
    any other key enters line mode (echo the char, then read the rest of the line
    with input()) so compose commands and free-text still work. Falls back to a
    plain readline when stdin is not a TTY (tests, pipes)."""
    sys.stdout.write(prompt)
    sys.stdout.flush()
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    new = termios.tcgetattr(fd)
    # Disable canonical mode + echo; KEEP ISIG so Ctrl-C still raises KeyboardInterrupt.
    new[3] = new[3] & ~(termios.ICANON | termios.ECHO)
    new[6][termios.VMIN] = 1
    new[6][termios.VTIME] = 0
    try:
        termios.tcsetattr(fd, termios.TCSANOW, new)
        ch = sys.stdin.read(1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    if ch == "":          # EOF (Ctrl-D)
        raise EOFError
    if ch in ("\r", "\n"):
        sys.stdout.write("\n"); sys.stdout.flush()
        return ""
    if ch in INSTANT_KEYS:
        sys.stdout.write(ch + "\n"); sys.stdout.flush()
        return ch
    # Line mode: echo the first char, then read the remainder cooked.
    sys.stdout.write(ch); sys.stdout.flush()
    try:
        rest = input("")
    except EOFError:
        rest = ""
    return ch + rest


# ── Actions ───────────────────────────────────────────────────────────────────

def do_archive(item):
    t = item["type"]
    if t == "email":
        _ibx.archive(item["_data"]["service"], item["_data"]["email"]["id"])
    elif t == "outlook":
        d = item["_data"]
        _outlook.archive(d["item_id"], d["email"]["subject"], d["email"]["from"])
    elif t == "imsg":
        thread = item["_data"]["thread"]
        proc = _imsg.load_processed()
        proc[thread["chat_identifier"]] = thread.get("latest_apple_ts", 0)
        _imsg.save_processed(proc)
        _imsg.mark_thread_read(thread["chat_identifier"])
    elif t == "slack":
        d = item["_data"]
        _slack.mark_read(d["token"], d["thread"]["channel_id"], d["thread"]["latest_ts"])
    elif t == "teams":
        all_ids = item["_data"].get("all_item_ids")
        if all_ids and hasattr(_teams, 'archive_all'):
            _teams.archive_all(all_ids, chat_id=item["_data"].get("chat_id", ""))
        else:
            _teams.archive(item["_data"]["item_id"], chat_id=item["_data"].get("chat_id", ""))
    _log_archive(item, "archive")

def do_delete(item):
    t = item["type"]
    if t == "email":
        _ibx.delete(item["_data"]["service"], item["_data"]["email"]["id"])
    elif t == "outlook":
        d = item["_data"]
        _outlook.delete(d["item_id"], d["email"]["subject"], d["email"]["from"])
    elif t == "imsg":
        # iMessage has no true delete via our API; just mark processed
        thread = item["_data"]["thread"]
        proc = _imsg.load_processed()
        proc[thread["chat_identifier"]] = thread.get("latest_apple_ts", 0)
        _imsg.save_processed(proc)
        console.print("[dim](iMessage: marked done — delete manually in Messages if needed)[/dim]")
    elif t == "slack":
        # Slack: just mark read (can't delete others' messages)
        d = item["_data"]
        _slack.mark_read(d["token"], d["thread"]["channel_id"], d["thread"]["latest_ts"])
    elif t == "teams":
        all_ids = item["_data"].get("all_item_ids")
        if all_ids and hasattr(_teams, 'delete_all'):
            _teams.delete_all(all_ids, chat_id=item["_data"].get("chat_id", ""))
        else:
            _teams.delete(item["_data"]["item_id"], chat_id=item["_data"].get("chat_id", ""))
    _log_archive(item, "delete")

def do_reply(item, reply_text):
    t = item["type"]
    if t == "email":
        _ibx.send_reply(item["_data"]["service"], item["_data"]["email"], reply_text)
    elif t == "outlook":
        d = item["_data"]
        _outlook.reply(d["item_id"], d["email"]["subject"], d["email"]["from"], reply_text)
    elif t == "imsg":
        _imsg.reply_imessage(item["_data"]["thread"], reply_text)
    elif t == "slack":
        d = item["_data"]
        # A channel-mention card replies in the mention's thread, never as
        # a new top-level channel post.
        _slack.send_reply(d["token"], d["thread"]["channel_id"], reply_text,
                          thread_ts=d["thread"].get("reply_thread_ts"))
    elif t == "teams":
        chat_id = item["_data"].get("chat_id", "")
        if chat_id and hasattr(_teams, 'reply'):
            ok = _teams.reply(item["_data"]["item_id"], chat_id, reply_text)
            if not ok:
                raise RuntimeError("Teams reply failed (SendMessageToChat returned error)")
        else:
            _teams.reply_via_teams(item["_data"].get("link", ""))
            console.print("[dim](Opened Teams for reply)[/dim]")
        # Mark all grouped message IDs as processed
        all_ids = item["_data"].get("all_item_ids", [])
        for iid in all_ids:
            if iid != item["_data"]["item_id"]:
                _teams._mark_processed(iid)
    if t not in ("outlook", "teams"):  # these handle their own archiving
        do_archive(item)
    _log_archive(item, "reply")

def _notify_sent():
    """Play a send sound and show a visual confirmation."""
    console.print("[green]\u2709\ufe0f  Sent + done.[/green]")
    subprocess.Popen(
        ["afplay", "/System/Library/Sounds/Tink.aiff"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

def update_last_contact(item):
    """Update d359 last_contact for the sender. Runs in a background thread."""
    # A channel-mention card's "from" is "#channel": the slug match below
    # would stamp whichever person file contains that word.
    if item.get("_data", {}).get("thread", {}).get("is_mention"):
        return

    def _update():
        try:
            sender = item.get("sender", "") or item.get("from", "")
            if not sender:
                return
            # Strip email addresses, keep just the name
            name = re.sub(r'<[^>]+>', '', sender).strip().strip('"')
            if not name or name.lower() in ("me", "jonathan mckay", "mckay"):
                return
            d359 = Path.home() / "vault" / "d359"
            today = datetime.now().strftime("%Y-%m-%d")
            # Find matching d359 file
            slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
            for p in d359.glob("*.md"):
                stem_lower = p.stem.lower().replace(' d359', '').strip()
                if name.lower() == stem_lower or slug in re.sub(r'[^a-z0-9]+', '-', p.stem.lower()):
                    text = p.read_text()
                    if 'last_contact:' in text:
                        text = re.sub(r'last_contact:.*', f'last_contact: {today}', text)
                    elif '---\n' in text:
                        # Add before closing ---
                        parts = text.split('---\n', 2)
                        if len(parts) >= 3:
                            text = f'---\n{parts[1]}last_contact: {today}\n---\n{parts[2]}'
                    p.write_text(text)
                    break
        except Exception:
            pass  # Never block or crash the UI
    threading.Thread(target=_update, daemon=True).start()


# Chrome profile directories by context
_CHROME_PROFILES = {
    "m5x2": "Profile 11",   # m5c7.com
    "msft": "Profile 1",    # MSFT (Outlook, Teams)
    "jbm":  "Profile 5",    # 个 (personal Gmail)
}


def _open_in_chrome(url, profile_key):
    """Open a URL in Chrome with the specified profile."""
    profile_dir = _CHROME_PROFILES.get(profile_key)
    if profile_dir:
        subprocess.run(
            ["open", "-na", "Google Chrome", "--args",
             f"--profile-directory={profile_dir}", url],
            capture_output=True, timeout=5,
        )
    else:
        subprocess.run(["open", url])


def do_open(item):
    """Open the current item in the browser with the correct Chrome profile."""
    t = item["type"]
    if t == "email":
        msg_id = item["_data"]["email"]["id"]
        acct = item["_data"]["email"].get("_account", "m5c7")
        u = ACCOUNT_GMAIL_INDEX.get(acct, 0)
        url = f"https://mail.google.com/mail/u/{u}/#inbox/{msg_id}"
        profile = "m5x2" if acct == "m5c7" else "jbm"
        _open_in_chrome(url, profile)
        return
    elif t == "outlook":
        url = item["_data"].get("link", "")
        if not url:
            # Fallback: open Outlook web search for this email's subject
            import urllib.parse
            subj = item["_data"].get("email", {}).get("subject", "")
            url = "https://outlook.office.com/mail/0/inbox" + (
                f"?search={urllib.parse.quote(subj)}" if subj else ""
            )
        _open_in_chrome(url, "msft")
        return
    elif t == "imsg":
        # No web URL for iMessage — open Messages app
        subprocess.run(["open", "-a", "Messages"])
        return
    elif t == "slack":
        d = item["_data"]
        ch = d["thread"]["channel_id"]
        url = f"https://app.slack.com/client/T/{ch}"
        # Slack workspace context: m5x2 slack → m5x2, XBOX slack → msft
        ws = d.get("workspace", "")
        if "m5x2" in ws.lower() or "mckay" in ws.lower():
            profile = "m5x2"
        else:
            profile = "msft"
        _open_in_chrome(url, profile)
        return
    elif t == "teams":
        url = item["_data"].get("link", "")
        if url:
            _open_in_chrome(url, "msft")
        return
    else:
        return

# ── Claude ────────────────────────────────────────────────────────────────────

def ask_claude(item, user_input):
    t = item["type"]
    type_label = {"email": "email", "imsg": "iMessage", "slack": "Slack DM", "outlook": "Outlook email", "teams": "Teams DM"}[t]
    if t == "slack" and item.get("_data", {}).get("thread", {}).get("is_mention"):
        type_label = "Slack @mention in a public channel (a reply posts publicly, in that message's thread)"
    prompt = f"""You are a personal assistant for Jonathan McKay.
Given an inbound {type_label} and a user instruction, respond with JSON only.

Schema:
{{"action": "<action>", "message": "<short explanation>", "content": "<optional text>"}}

Actions: "reply" (put reply in content), "archive" (done, no reply), "delete", "task" (put task in content), "skip", "answer" (answer in message)

FROM: {item['from']}
SUBJECT/PREVIEW: {item['preview']}

CONTENT:
{item['body'][-2000:]}

User instruction: {user_input}"""

    msg = ai.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=512,
        messages=[{"role": "user", "content": prompt}],
    )
    text = msg.content[0].text.strip()
    try:
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL).strip()
        return json.loads(text)
    except Exception:
        return {"action": "answer", "message": text}

# ── Fetch all sources ─────────────────────────────────────────────────────────

# Gmail account → /u/ index for web URLs
ACCOUNT_GMAIL_INDEX = {
    "m5c7": 0,
    "gmail": 1,
}

# Display names for each account
ACCOUNT_DISPLAY = {
    "m5c7": "m5x2",
    "gmail": "jbm",
}

# User's own email addresses — skip messages sent by these
MY_EMAILS = {"mckay@m5c7.com", "mckay@m5x2.com", "jonathan.b.mckay@gmail.com"}

def _gmail_token_refreshable(tokens_file):
    try:
        data = json.loads((_ibx.CONFIG_DIR / tokens_file).read_text())
        return bool(data.get("refresh_token"))
    except Exception:
        return False


def fetch_emails(skip_triage=False):
    items = []
    per_account = {}  # display_name -> count
    _update_status("Gmail", "...")
    services = {}
    for acct in _ibx.ACCOUNTS:
        # Headless (--counts under launchd): never fall into the interactive
        # OAuth flow — a missing/unrefreshable token just marks the channel down.
        if os.environ.get("IBX_HEADLESS") == "1" and not _gmail_token_refreshable(acct["tokens"]):
            _chan_flags[f"gmail:{acct['name']}"] = False
            continue
        try:
            svc = _ibx.get_gmail_service(acct["tokens"], acct["creds"])
            services[acct["name"]] = svc
            _ibx._gmail_services[acct["name"]] = svc
        except Exception as e:
            _chan_flags[f"gmail:{acct['name']}"] = False
            console.print(f"  [yellow]Gmail ✗ {acct['name']}: {e}[/yellow]")

    if not services:
        return items, per_account

    # Triage (skip in background fetches — re-triaging removes INBOX labels
    # from queued emails, causing them to appear "resolved elsewhere")
    if not skip_triage:
        for name, svc in services.items():
            total, moved = _ibx.triage_inbox(svc, name)

    # Fetch remaining (cross-account dedup by RFC Message-ID)
    seen_message_ids = set()
    for name, svc in services.items():
        try:
            msgs = _ibx.fetch_inbox(svc, unread_only=False, dedup_threads=True)
        except Exception as e:
            _chan_flags[f"gmail:{name}"] = False
            console.print(f"  [yellow]Gmail ✗ {name}: {e}[/yellow]")
            continue
        _chan_flags[f"gmail:{name}"] = True
        count = 0
        for m in msgs:
            item = normalize_email(m, svc, name)
            if not item:
                continue
            mid = item["_data"]["email"].get("message_id", "")
            if mid and mid in seen_message_ids:
                continue
            if mid:
                seen_message_ids.add(mid)
            items.append(item)
            count += 1
        display = ACCOUNT_DISPLAY.get(name, name)
        per_account[display] = count

    total_email = sum(per_account.values())
    _update_status("Gmail", f"✓ {total_email}")
    return items, per_account

def fetch_imsgs():
    items = []
    _update_status("iMsg", "...")
    if not _imsg.CHAT_DB.exists():
        _update_status("iMsg", "✗ no db")
        _chan_flags["imsg"] = False
        return items

    _imsg._contacts = _imsg.build_contact_cache()
    processed = _imsg.load_processed()

    try:
        conn = _imsg.snapshot_db()
    except Exception as e:
        _update_status("iMsg", "✗")
        _chan_flags["imsg"] = False
        return items

    raw_threads = _imsg.fetch_unread_threads(conn, processed)
    if not raw_threads:
        _update_status("iMsg", "✓ 0")
        _chan_flags["imsg"] = True
        conn.close()
        return items
    threads_to_review, auto_handled = _imsg.triage_threads(raw_threads)

    if auto_handled:
        for t in auto_handled:
            processed[t["chat_identifier"]] = t["latest_date"]
        _imsg.save_processed(processed)

    for t in threads_to_review:
        try:
            card = _imsg.build_thread_card(conn, t)
            items.append(normalize_imsg(card))
        except Exception as e:
            console.print(f"  [yellow]thread error: {e}[/yellow]")

    conn.close()
    _update_status("iMsg", f"✓ {len(items)}")
    _chan_flags["imsg"] = True
    return items

def fetch_slack():
    items = []
    _update_status("Slack", "...")
    if not _slack.CONFIG_FILE.exists():
        _update_status("Slack", "✓ 0")
        return items

    with open(_slack.CONFIG_FILE) as f:
        workspaces = json.load(f)

    for workspace, token in workspaces.items():
        try:
            self_id = _slack.get_self_id(token)
            channels = _slack.fetch_recent_channels(token)
            count = 0
            for ch in channels:
                try:
                    thread = _slack.build_thread(token, ch, self_id)
                    if thread:
                        items.append(normalize_slack(thread, token, workspace))
                        count += 1
                except Exception as e:
                    console.print(f"  [yellow]channel error: {e}[/yellow]")
            # Unread channel @mentions (2026-11-15), as ordinary slack cards.
            # Only the window the queue keeps anyway (_drop_outside_block).
            oldest = max(_block_window_start() or 0.0, time.time() - 7 * 86400)
            for thread in _slack.fetch_mention_threads(token, self_id, oldest):
                items.append(normalize_slack(thread, token, workspace))
                count += 1
            _chan_flags[f"slack:{workspace}"] = True
            _update_status("Slack", f"✓ {len(items)}")
        except Exception as e:
            _chan_flags[f"slack:{workspace}"] = False
            console.print(f"  [yellow]Slack ✗ {workspace}: {e}[/yellow]")

    if "Slack" not in _fetch_status or not _fetch_status["Slack"].startswith("✓"):
        _update_status("Slack", f"✓ {len(items)}")
    return items

def fetch_outlook():
    """Fetch Outlook emails via workiq natural language interface."""
    if not _outlook_active():
        return []
    _update_status("Outlook", "...")
    try:
        items = _outlook.fetch_outlook_items()
        # [] is also what a dead Agency binary returns: trust the sentinel only.
        _chan_flags["outlook"] = getattr(_outlook, "last_fetch_ok", None) is True
        for item in items:
            item["received_at"] = _parse_received_at(item)
        _update_status("Outlook", f"✓ {len(items)}" if _chan_flags["outlook"] else "✗")
        return items
    except Exception as e:
        _chan_flags["outlook"] = False
        _update_status("Outlook", "✗")
        return []

def fetch_teams():
    """Fetch Teams DMs via workiq natural language interface."""
    if not _teams_active():
        return []
    _update_status("Teams", "...")
    try:
        items = _teams.fetch_teams_items()
        _chan_flags["teams"] = getattr(_teams, "last_fetch_ok", None) is True
        for item in items:
            item["received_at"] = _parse_received_at(item)
        _update_status("Teams", f"✓ {len(items)}" if _chan_flags["teams"] else "✗")
        return items
    except Exception as e:
        _chan_flags["teams"] = False
        _update_status("Teams", "✗")
        return []

# ── Background poll ───────────────────────────────────────────────────────────

def _item_uid(item):
    """Stable unique ID for an item, used to track external resolution."""
    if item["type"] == "email":
        # Prefer RFC Message-ID for dedup: same email delivered to multiple
        # accounts or appearing as multiple Gmail messages shares this header.
        mid = item["_data"]["email"].get("message_id", "")
        return ("email", mid if mid else item["_data"]["email"]["id"])
    elif item["type"] == "outlook":
        return ("outlook", item["_data"]["item_id"])
    elif item["type"] == "imsg":
        return ("imsg", item["_data"]["thread"]["chat_identifier"])
    elif item["type"] == "slack":
        return ("slack", item["_data"]["thread"]["channel_id"])
    elif item["type"] == "teams":
        chat_id = item["_data"].get("chat_id", "")
        if chat_id:
            return ("teams_thread", chat_id)
        return ("teams", item["_data"]["item_id"])
    return None


def _drop_stale_imsg(items):
    """Filter out staged iMessage items already archived per processed.json.

    The background fetch snapshots threads before staging them; if the user
    archives a thread between that snapshot and the drain, the stale copy
    would re-enter the queue (regression 2026-06-06: archived iMessages
    reappearing in /inbound). An imsg item survives only if it carries
    inbound messages newer than the processed watermark — so genuinely new
    messages in an archived thread still surface.
    """
    out = []
    proc = None
    for it in items:
        if it.get("type") != "imsg":
            out.append(it)
            continue
        if proc is None:
            try:
                proc = _imsg.load_processed()
            except Exception:
                proc = {}
        th = it.get("_data", {}).get("thread", {})
        watermark = proc.get(th.get("chat_identifier"), -1)
        if th.get("latest_apple_ts", 0) > watermark:
            out.append(it)
    return out


_DAY_SKIPS_FILE = Path.home() / ".config/ibx/day-skips.json"


def _load_day_skips() -> dict:
    """{uid_str: watermark_ts_or_None} of items skipped today. Resets daily."""
    from datetime import date as _date
    try:
        data = json.loads(_DAY_SKIPS_FILE.read_text())
        if data.get("date") == _date.today().isoformat():
            return data.get("skips", {})
    except Exception:
        pass
    return {}


def _save_day_skip(item):
    """Persist a skip for the rest of the day (across sessions).

    For imsg items, store the thread's current latest ts as a watermark so a
    genuinely NEWER message still resurfaces; other types suppress by uid.
    (Regression 2026-06-06: same Family thread shown 4x in one day — skips
    were in-memory per session.)"""
    from datetime import date as _date
    skips = _load_day_skips()
    ts = None
    if item.get("type") == "imsg":
        ts = item.get("_data", {}).get("thread", {}).get("latest_apple_ts")
    skips[str(_item_uid(item))] = ts
    try:
        _DAY_SKIPS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _DAY_SKIPS_FILE.write_text(json.dumps(
            {"date": _date.today().isoformat(), "skips": skips}))
    except Exception:
        pass  # non-fatal: worst case the skip lasts only this session


def _drop_day_skipped(items):
    """Drop items skipped earlier today (any session). An imsg item survives
    only if it carries inbound newer than its skip-time watermark."""
    skips = _load_day_skips()
    if not skips:
        return items
    out = []
    for it in items:
        key = str(_item_uid(it))
        if key not in skips:
            out.append(it)
            continue
        wm = skips[key]
        if it.get("type") == "imsg" and wm is not None:
            ts = it.get("_data", {}).get("thread", {}).get("latest_apple_ts", 0)
            if ts and ts > wm:
                out.append(it)
    return out


def _drop_suppressed(items):
    """Combined drain filter: archived-stale imsg copies + day-skipped items."""
    return _drop_day_skipped(_drop_stale_imsg(items))


def _block_window_start(now=None):
    """Epoch start of the inbound message window.

    Default: the start of the *previous* 地支 block, so the queue always covers
    a full block's worth of backlog. In the first morning blocks (卯/辰) the
    previous block sits in the overnight sleep gap, so we extend back to
    yesterday 20:00 to sweep everything since the prior evening.

    Returns 0.0 when block info is unavailable, which disables filtering.
    """
    if now is None:
        now = datetime.now()
    if not _two_n or not hasattr(_two_n, "get_current_block"):
        return 0.0
    try:
        _, name, _, _ = _two_n.get_current_block()
        if name in ("卯", "辰"):
            y = (now - timedelta(days=1)).replace(
                hour=20, minute=0, second=0, microsecond=0)
            return y.timestamp()
        _, _, start, _ = _two_n.get_previous_block()
        sh, sm = map(int, start.split(":"))
        return now.replace(
            hour=sh, minute=sm, second=0, microsecond=0).timestamp()
    except Exception:
        return 0.0


def _drop_outside_block(items, window_start=None):
    """Keep only items received at/after the current block window's start.

    Items with an unknown timestamp (received_at == 0.0) are kept on purpose:
    better to surface a message than hide it because of an unparseable date.
    """
    if window_start is None:
        window_start = _block_window_start()
    if not window_start:
        return items
    return [it for it in items
            if (it.get("received_at", 0.0) or 0.0) == 0.0
            or (it.get("received_at", 0.0) or 0.0) >= window_start]


def _poll_resolved(items_snapshot, resolved, stop_event, msg_queue, interval=60):
    """
    Background thread: every `interval` seconds, re-check each email item.
    If a message no longer has INBOX label it was handled elsewhere — mark resolved.
    Posts status messages to msg_queue for the main loop to display.
    """
    while not stop_event.wait(interval):
        for item in list(items_snapshot):
            uid = _item_uid(item)
            if uid is None or uid in resolved:
                continue

            try:
                if item["type"] == "email":
                    svc = item["_data"]["service"]
                    msg_id = item["_data"]["email"]["id"]
                    msg = svc.users().messages().get(
                        userId="me", id=msg_id, format="minimal",
                        fields="labelIds",
                    ).execute()
                    if "INBOX" not in msg.get("labelIds", []):
                        resolved.add(uid)

                elif item["type"] == "imsg":
                    # Resolved if the stored processed ts covers this message's latest_apple_ts
                    proc = _imsg.load_processed()
                    cid = item["_data"]["thread"]["chat_identifier"]
                    item_ts = item["_data"]["thread"].get("latest_apple_ts", 0)
                    if proc.get(cid, -1) >= item_ts:
                        resolved.add(uid)

                elif item["type"] == "slack":
                    d = item["_data"]
                    token = d["token"]
                    channel_id = d["thread"]["channel_id"]
                    latest_ts = d["thread"].get("latest_ts", "0")
                    info = _slack.slack_get(token, "conversations.info", channel=channel_id)
                    last_read = info.get("channel", {}).get("last_read", "0")
                    if last_read != "0" and float(latest_ts) <= float(last_read):
                        resolved.add(uid)

            except Exception:
                pass

        msg_queue.put(f"[dim]↻ checked — next in {interval}s (c to check now)[/dim]")


def check_resolved_now(items_snapshot, resolved):
    """Synchronously check all items and update resolved set. Returns count newly resolved."""
    newly = 0
    for item in items_snapshot:
        uid = _item_uid(item)
        if uid is None or uid in resolved:
            continue
        try:
            if item["type"] == "email":
                svc = item["_data"]["service"]
                msg_id = item["_data"]["email"]["id"]
                msg = svc.users().messages().get(
                    userId="me", id=msg_id, format="minimal",
                    fields="labelIds",
                ).execute()
                if "INBOX" not in msg.get("labelIds", []):
                    resolved.add(uid)
                    newly += 1
            elif item["type"] == "imsg":
                proc = _imsg.load_processed()
                cid = item["_data"]["thread"]["chat_identifier"]
                item_ts = item["_data"]["thread"].get("latest_apple_ts", 0)
                if proc.get(cid, -1) >= item_ts:
                    resolved.add(uid)
                    newly += 1
            elif item["type"] == "slack":
                d = item["_data"]
                token = d["token"]
                channel_id = d["thread"]["channel_id"]
                latest_ts = d["thread"].get("latest_ts", "0")
                info = _slack.slack_get(token, "conversations.info", channel=channel_id)
                last_read = info.get("channel", {}).get("last_read", "0")
                if last_read != "0" and float(latest_ts) <= float(last_read):
                    resolved.add(uid)
                    newly += 1
        except Exception:
            pass
    return newly


def _fetch_cycle(skip_triage=True, timeout=30, wait=True):
    """Run every available fetcher once, in parallel. Returns (items, returned)
    where returned is the set of source names whose future finished inside
    the timeout — the only sources whose channel flags this cycle may trust.

    `wait` False returns as soon as every source has answered or timed out,
    leaving a stuck fetcher's thread behind (the caller must then leave with
    os._exit: the interpreter joins worker threads on a normal exit). With
    `wait` the pool is joined, so one hung source holds the cycle for as long
    as it hangs: that is what ran --counts into its 150 s alarm about once an
    hour and raised ibxm5x2-auto step_failed 31 times in the week to
    2026-12-12, each time with Slack missing from the neighbouring cycles."""
    from concurrent.futures import ThreadPoolExecutor
    fetchers = [
        ("email", lambda: fetch_emails(skip_triage=skip_triage)),
        ("imsg", fetch_imsgs),
        ("slack", fetch_slack),
    ]
    if _outlook_active():
        fetchers.append(("outlook", fetch_outlook))
    if _teams_active():
        fetchers.append(("teams", fetch_teams))
    new_items, returned = [], set()
    import time as _time
    pool = ThreadPoolExecutor(max_workers=len(fetchers))
    try:
        futs = {pool.submit(fn): name for name, fn in fetchers}
        deadline = _time.monotonic() + timeout          # one budget for the cycle, not one per source
        for fut, name in futs.items():
            try:
                r = fut.result(timeout=max(0.0, deadline - _time.monotonic()))
            except Exception:
                continue
            new_items.extend(r[0] if isinstance(r, tuple) else r)
            returned.add(name)
    finally:
        pool.shutdown(wait=wait)
    return new_items, returned


def _bg_continuous_fetch(resolved, bg_injected, bg_lock, stop_event, drainer_done_event, interval=120):
    """Background thread: periodically fetch new items from all sources.
    Items are staged in bg_injected for the main loop to pick up.
    Does NOT use seen_uids — the main loop filters against its live queue to allow
    new messages in already-seen Slack/iMessage threads to reappear.
    """
    import io
    drainer_done_event.wait()

    # Quiet console to suppress output from fetch functions in background
    quiet = Console(file=io.StringIO())

    while not stop_event.wait(interval):
        # Swap each source module's console to suppress background output.
        # Do NOT swap ibx0's own console — the main thread uses it for
        # interactive prompts (e.g. "Send? (y/n)") and swapping it races
        # with the main loop, causing hangs.
        modules = [_ibx, _imsg, _slack]
        if _outlook_active():
            modules.append(_outlook)
        if _teams_active():
            modules.append(_teams)
        saved = {mod: mod.console for mod in modules if hasattr(mod, "console")}
        for mod in saved:
            mod.console = quiet

        try:
            new_items, returned = _fetch_cycle(skip_triage=True)

            with bg_lock:
                for it in _drop_outside_block(new_items):
                    uid = _item_uid(it)
                    if uid and uid not in resolved:
                        bg_injected.append(it)
            # Cycle complete: the main thread publishes the per-habit snapshot
            # (and auto-closes) on its next tick, from the live queue.
            _latest_cycle["ok"] = _cycle_channel_ok(returned)
            _snap_dirty.set()
        except Exception:
            pass
        finally:
            for mod, orig in saved.items():
                mod.console = orig
            quiet.file.truncate(0)
            quiet.file.seek(0)


# ── Main ──────────────────────────────────────────────────────────────────────

TERM_COLOR = Path(__file__).parent.parent.parent / "scripts" / "term-color.sh"

def set_term_color(color):
    if TERM_COLOR.exists():
        subprocess.run(["bash", str(TERM_COLOR), color], capture_output=True)

def main():
    global _live
    console.print(Rule("[bold]Inbox 0[/bold]", style="dim"))

    # ── Concurrent fetch: all sources in parallel ────────────────────────────
    # Thread-safe queue for items arriving from any source
    from concurrent.futures import ThreadPoolExecutor, as_completed
    _incoming = queue.Queue()       # items land here as each source finishes
    _source_counts = {}             # source -> count (for status line)
    _per_account = {}               # email account breakdown
    _returned_init = set()          # sources whose initial fetch returned
    _fetch_done = threading.Event() # set when ALL sources have reported

    # Initialize status line
    _fetch_status.clear()
    _live = Live(_status_line(), console=console, refresh_per_second=4, transient=False)
    _live.start()

    def _bg_fetch(name, fn, *args):
        """Run a fetch function and post results to _incoming queue."""
        try:
            result = fn(*args)
            if name == "email":
                items, acct_counts = result
                _per_account.update(acct_counts)
            else:
                items = result
            items = _drop_outside_block(items)
            _source_counts[name] = len(items)
            _returned_init.add(name)
            for it in items:
                _incoming.put(it)
        except Exception as e:
            console.print(f"[dim]  {name} fetch error: {e}[/dim]")
            _source_counts[name] = 0

    # Launch all sources in parallel
    fetch_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="ibx-fetch")
    futures = []
    futures.append(fetch_pool.submit(_bg_fetch, "email", fetch_emails))
    futures.append(fetch_pool.submit(_bg_fetch, "imsg", fetch_imsgs))
    futures.append(fetch_pool.submit(_bg_fetch, "slack", fetch_slack))
    if _outlook_active():
        futures.append(fetch_pool.submit(_bg_fetch, "outlook", fetch_outlook))
    else:
        _source_counts["outlook"] = 0
        reason = _sources.skip_reason("outlook") or "unavailable"
        _update_status("Outlook", f"⊘ {reason}")
    if _teams_active():
        futures.append(fetch_pool.submit(_bg_fetch, "teams", fetch_teams))
    else:
        _source_counts["teams"] = 0
        reason = _sources.skip_reason("teams") or "unavailable"
        _update_status("Teams", f"⊘ {reason}")

    # Wait up to 8s for fast sources, but break immediately if any items arrive
    fast_deadline = time.time() + 8
    while time.time() < fast_deadline:
        if all(n in _source_counts for n in ("email", "imsg", "slack")):
            break
        if not _incoming.empty():
            break
        time.sleep(0.2)

    # Stop the live status display
    if _live is not None:
        _live.stop()
        _live = None
    # Print final status line (persists after Live stops)
    console.print(_status_line())

    # Drain whatever has arrived so far into all_items
    all_items = []
    seen_uids = set()
    while not _incoming.empty():
        it = _incoming.get_nowait()
        uid = _item_uid(it)
        if uid not in seen_uids:
            all_items.append(it)
            seen_uids.add(uid)

    # Sort: Slack by ts desc, then everything else in arrival order
    slack_items_init = [it for it in all_items if it.get("type") == "slack"]
    other_items_init = [it for it in all_items if it.get("type") != "slack"]
    all_items = sorted(slack_items_init, key=lambda x: -x.get("ts", 0)) + other_items_init
    all_items = _drop_day_skipped(all_items)  # day-skips persist across sessions

    # Background drainer: keeps pulling from _incoming as slow sources finish
    _bg_injected = []  # shared list for late items (read from main loop)
    _bg_lock = threading.Lock()
    _drainer_done = threading.Event()
    def _bg_drainer():
        """Continuously drain _incoming queue and stage late items for injection."""
        while not _fetch_done.is_set():
            try:
                it = _incoming.get(timeout=1)
                uid = _item_uid(it)
                with _bg_lock:
                    if uid not in seen_uids:
                        _bg_injected.append(it)
                        seen_uids.add(uid)
            except queue.Empty:
                pass
        # Final drain
        while not _incoming.empty():
            it = _incoming.get_nowait()
            uid = _item_uid(it)
            with _bg_lock:
                if uid not in seen_uids:
                    _bg_injected.append(it)
                    seen_uids.add(uid)
        # Initial cycle complete and fully drained: publish on the next tick.
        # (Set here, not in _bg_wait_all, so a publish can never run between
        # the futures finishing and the last items leaving _incoming.)
        _latest_cycle["ok"] = _cycle_channel_ok(_returned_init)
        _snap_dirty.set()
        _drainer_done.set()
    threading.Thread(target=_bg_drainer, daemon=True).start()

    # Mark fetch done when all futures complete (non-blocking)
    def _bg_wait_all():
        for f in futures:
            try:
                f.result(timeout=180)
            except Exception:
                pass  # a hung source must not leave _fetch_done unset forever
        _fetch_done.set()
    threading.Thread(target=_bg_wait_all, daemon=True).start()

    def _build_status():
        email_parts = "  ".join(
            f"[green]{d}:{c}[/green]" for d, c in _per_account.items()
        ) or f"[green]0 email[/green]"
        ol = _source_counts.get("outlook", "...")
        tm = _source_counts.get("teams", "...")
        im = _source_counts.get("imsg", "...")
        sl = _source_counts.get("slack", "...")
        return (f"({email_parts}  "
                f"[cyan]{ol} outlook[/cyan]  "
                f"[yellow]{tm} teams[/yellow]  "
                f"[magenta]{im} iMsg[/magenta]  "
                f"[blue]{sl} slack[/blue])")

    status_line = _build_status()

    # Only block on slow sources if we have NOTHING to show yet
    if not all_items and not _fetch_done.is_set():
        slow_pending = [n for n in ("outlook", "teams") if n not in _source_counts]
        if slow_pending:
            console.print(f"[dim]  waiting for {', '.join(slow_pending)}...[/dim]")
        _fetch_done.wait(timeout=150)

    # Quick drain of whatever's arrived so far — don't block on slow sources
    _drainer_done.wait(timeout=0.2)
    with _bg_lock:
        for it in _bg_injected:
            uid = _item_uid(it)
            if uid not in seen_uids:
                all_items.append(it)
                seen_uids.add(uid)
        _bg_injected.clear()
    while not _incoming.empty():
        try:
            it = _incoming.get_nowait()
            uid = _item_uid(it)
            if uid not in seen_uids:
                all_items.append(it)
                seen_uids.add(uid)
        except queue.Empty:
            break
    status_line = _build_status()

    def _peek_pending(resolved_set):
        """Background arrivals not yet shown and not resolved — read-only."""
        with _bg_lock:
            return [it for it in _bg_injected if _item_uid(it) not in resolved_set]

    if not all_items:
        set_term_color("black")
        _render_block_status()
        console.print(f"\n[dim]Inbox zero — watching for new items... (q to quit)[/dim]  {status_line}")

        # Start continuous fetch even when starting at zero
        stop_poll = threading.Event()
        resolved = set()
        fetch_thread = threading.Thread(
            target=_bg_continuous_fetch,
            args=(resolved, _bg_injected, _bg_lock, stop_poll, _drainer_done),
            daemon=True,
        )
        fetch_thread.start()

        while True:
            with _bg_lock:
                if _bg_injected:
                    staged = list(_bg_injected)
                    _bg_injected.clear()
                else:
                    staged = []
            fresh = []
            if staged:
                fresh = [it for it in _drop_suppressed(staged)
                         if _item_uid(it) not in resolved]
            # Per-habit snapshot + auto-close, from exactly what is pending now.
            _publish_snapshot(fresh)
            if fresh:
                all_items = fresh
                set_term_color("red")
                console.print(f"[green]  + {len(fresh)} new item(s)[/green]")
                break

            try:
                ready, _, _ = select.select([sys.stdin], [], [], 2.0)
                if ready:
                    line_raw = sys.stdin.readline().strip()
                    line = line_raw.lower()
                    if line == "q":
                        console.print("[dim]Bye.[/dim]")
                        stop_poll.set()
                        return
                    if line_raw == "R":
                        console.print("[dim]Reloading...[/dim]")
                        stop_poll.set()
                        sys.exit(0)
            except (KeyboardInterrupt, EOFError):
                console.print("\n[dim]Bye.[/dim]")
                stop_poll.set()
                return

    set_term_color("red")
    console.print(f"\n[bold]{len(all_items)} item(s)[/bold] to review {status_line}")

    # Background poll: detect items handled outside this TUI
    resolved = set()
    stop_poll = threading.Event()
    poll_msgs = queue.Queue()
    poll_thread = threading.Thread(
        target=_poll_resolved,
        args=(list(all_items), resolved, stop_poll, poll_msgs),
        daemon=True,
    )
    poll_thread.start()

    # Continuous background fetch: poll all sources for new items
    fetch_thread = threading.Thread(
        target=_bg_continuous_fetch,
        args=(resolved, _bg_injected, _bg_lock, stop_poll, _drainer_done),
        daemon=True,
    )
    fetch_thread.start()

    index = 0
    skipped = []

    def filter_resolved(lst):
        """Remove externally-resolved items; return (filtered_list, removed_count)."""
        kept, removed = [], 0
        for it in lst:
            if _item_uid(it) in resolved:
                removed += 1
            else:
                kept.append(it)
        return kept, removed

    while True:
        # Prune any items resolved elsewhere before advancing
        all_items, gone = filter_resolved(all_items)
        skipped, gone_skipped = filter_resolved(skipped)
        total_gone = gone + gone_skipped
        if total_gone:
            console.print(f"[dim]  ↩ {total_gone} item(s) resolved elsewhere — removed[/dim]")
            if index > len(all_items):
                index = len(all_items)

        # Per-habit snapshot from the live queue: cards not yet handled, the
        # day's skipped ones, and background arrivals not yet shown.
        _publish_snapshot(all_items[index:] + skipped + _peek_pending(resolved))

        if index >= len(all_items):
            # Day-skipped items don't cycle back in-session: 's' means "not
            # today". Only skipped imsg threads with NEWER activity than
            # their skip-time watermark return (regression 2026-06-06:
            # Family thread re-shown by the cycle right after skipping).
            skipped = _drop_day_skipped(skipped)
            if skipped:
                console.print(f"\n[dim]Cycling through {len(skipped)} skipped...[/dim]")
                all_items = skipped
                skipped = []
                index = 0
            else:
                # Inbox zero — go blue immediately, let background polling find new items
                set_term_color("black")
                _render_block_status()
                console.print("[dim]Inbox zero — watching for new items... (q to quit)[/dim]")

                while True:
                    # Check for items from continuous background fetch
                    with _bg_lock:
                        if _bg_injected:
                            staged = list(_bg_injected)
                            _bg_injected.clear()
                        else:
                            staged = []
                    if staged:
                        existing_uids_now = {_item_uid(it) for it in all_items + skipped}
                        existing_uids_now.update(resolved)
                        fresh = [it for it in _drop_suppressed(staged)
                                 if _item_uid(it) not in existing_uids_now]
                    else:
                        fresh = []
                    # Queue is empty here; whatever just arrived is all that
                    # is pending. Publish + auto-close from that.
                    _publish_snapshot(fresh)
                    if fresh:
                        all_items = fresh
                        index = 0
                        set_term_color("red")
                        console.print(f"[green]  + {len(fresh)} new item(s)[/green]")
                        break

                    # Wait up to 2s, check for user quit/reload
                    try:
                        ready, _, _ = select.select([sys.stdin], [], [], 2.0)
                        if ready:
                            line_raw = sys.stdin.readline().strip()
                            line = line_raw.lower()
                            if line == "q":
                                console.print("[dim]Bye.[/dim]")
                                stop_poll.set()
                                sys.exit(2)
                            if line_raw == "R":
                                console.print("[dim]Reloading...[/dim]")
                                stop_poll.set()
                                sys.exit(0)
                    except (KeyboardInterrupt, EOFError):
                        console.print("\n[dim]Bye.[/dim]")
                        stop_poll.set()
                        sys.exit(2)

                continue

        # Mark all items before current index as resolved so background
        # fetches don't re-inject them after they leave all_items
        for i in range(index):
            uid = _item_uid(all_items[i])
            if uid:
                resolved.add(uid)

        item = all_items[index]
        display_card(item, index + 1, len(all_items))
        print_help()

        try:
            user_input = read_command("> ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]Bye.[/dim]")
            stop_poll.set()
            set_term_color("black")
            sys.exit(2)

        # After user input: inject background arrivals and print poll messages
        # (done here so they don't interrupt the card display above)
        while not poll_msgs.empty():
            console.print(poll_msgs.get_nowait())
        with _bg_lock:
            if _bg_injected:
                new_late = list(_bg_injected)
                _bg_injected.clear()
            else:
                new_late = []
        if new_late:
            existing_uids_now = {_item_uid(it) for it in all_items + skipped}
            existing_uids_now.update(resolved)
            fresh = [it for it in _drop_suppressed(new_late)
                     if _item_uid(it) not in existing_uids_now]
            if fresh:
                all_items.extend(fresh)
                status_line = _build_status()
                console.print(f"[cyan]  + {len(fresh)} item(s) arrived in background[/cyan]  {status_line}")

        if not user_input:
            index += 1
            continue

        cmd = user_input.lower()

        if cmd == "q":
            console.print("[dim]Bye.[/dim]")
            stop_poll.set()
            set_term_color("black")
            sys.exit(2)

        elif cmd == "r" and user_input == "R":  # capital R only (lowercase r = reply)
            console.print("[dim]Reloading...[/dim]")
            stop_poll.set()
            sys.exit(0)  # exit 0 → wrapper restarts immediately

        elif cmd == "o":
            try:
                do_open(item)
                console.print("[dim]Opened in browser.[/dim]")
            except Exception as e:
                console.print(f"[red]Error: {e}[/red]")

        elif cmd == "e":
            try:
                do_archive(item)
                console.print("[green]Done.[/green]")
            except Exception as e:
                console.print(f"[red]Error: {e}[/red]")
            index += 1

        elif cmd == "a":
            console.print("[dim]archive moved to 'e' (a is unbound)[/dim]")

        elif cmd == "d":
            try:
                do_delete(item)
                console.print("[red]Deleted.[/red]")
            except Exception as e:
                console.print(f"[red]Error: {e}[/red]")
            index += 1

        elif cmd == "x":
            full = item.get("_full_body", item.get("body", ""))
            console.print(Panel(full, box=box.SIMPLE, border_style="dim", padding=(0, 1)))

        elif cmd == "s":
            skipped.append(item)
            _save_day_skip(item)  # persists across sessions for the day
            console.print("[dim]Skipped.[/dim]")
            index += 1

        elif cmd == "c":
            console.print("[dim]Checking...[/dim]")
            newly = check_resolved_now(all_items + skipped, resolved)
            all_items, gone = filter_resolved(all_items)
            skipped, gone_skipped = filter_resolved(skipped)
            total_gone = gone + gone_skipped
            if total_gone:
                console.print(f"[dim]  ↩ {total_gone} item(s) resolved elsewhere — removed[/dim]")
                if index > len(all_items):
                    index = len(all_items)
            else:
                console.print("[dim]  all items still pending[/dim]")

        elif cmd == "f":
            console.print("[dim]Fetching new items...[/dim]")
            existing_uids = {_item_uid(it) for it in all_items + skipped}
            new_emails, new_per = fetch_emails()
            new_imsgs = fetch_imsgs()
            new_slack = fetch_slack()
            new_all = new_emails + new_imsgs + new_slack
            added = [it for it in _drop_suppressed(new_all)
                     if _item_uid(it) not in existing_uids and _item_uid(it) not in resolved]
            if added:
                all_items.extend(added)
                console.print(f"[green]  + {len(added)} new item(s) added to queue[/green]")
            else:
                console.print("[dim]  no new items[/dim]")

        elif cmd == "?":
            print_help()

        elif cmd.startswith("r "):
            reply_text = user_input[2:].strip()
            console.print(Panel(reply_text, title="Reply", border_style="cyan"))
            console.print("[bold cyan]Send? (y/n)[/bold cyan]")
            confirm = input("> ").strip().lower()
            if confirm == "y":
                try:
                    do_reply(item, reply_text)
                    update_last_contact(item)
                    _notify_sent()
                    _print_response_stats(item)
                    index += 1
                except Exception as e:
                    console.print(f"[red]Send failed: {e}[/red]")
            else:
                console.print("[dim]Cancelled.[/dim]")

        elif cmd.startswith("R "):
            # Reply-all (Outlook only for now; others fall back to reply)
            reply_text = user_input[2:].strip()
            console.print(Panel(reply_text, title="Reply All", border_style="magenta"))
            console.print("[bold magenta]Reply-all? (y/n)[/bold magenta]")
            confirm = input("> ").strip().lower()
            if confirm == "y":
                try:
                    t = item["type"]
                    if t == "outlook":
                        d = item["_data"]
                        _outlook.reply_all(d["item_id"], d["email"]["subject"], d["email"]["from"], reply_text)
                        do_archive(item)
                    else:
                        do_reply(item, reply_text)
                    update_last_contact(item)
                    _notify_sent()
                    _print_response_stats(item)
                    index += 1
                except Exception as e:
                    console.print(f"[red]Send failed: {e}[/red]")
            else:
                console.print("[dim]Cancelled.[/dim]")

        elif cmd.startswith("P "):
            # Pipe through reply-all: AI drafts reply from instruction
            instruction = user_input[2:].strip()
            if item["type"] == "outlook":
                console.print(f"[dim]Drafting reply-all: \"{instruction}\"...[/dim]")
                d = item["_data"]
                draft = _outlook.pipe_through(
                    d["item_id"], d["email"]["subject"], d["email"]["from"],
                    item.get("body", ""), instruction, reply_all_flag=True,
                )
                if draft:
                    console.print(Panel(draft, title="AI Draft — Reply All — Sent", border_style="green"))
                    _print_response_stats(item)
                    index += 1
                else:
                    console.print("[red]Draft failed — not sent[/red]")
            else:
                console.print("[yellow]Pipe-through only supported for Outlook.[/yellow]")

        elif cmd.startswith("p "):
            # Pipe through: AI drafts reply from instruction
            instruction = user_input[2:].strip()
            if item["type"] == "outlook":
                console.print(f"[dim]Drafting reply: \"{instruction}\"...[/dim]")
                d = item["_data"]
                draft = _outlook.pipe_through(
                    d["item_id"], d["email"]["subject"], d["email"]["from"],
                    item.get("body", ""), instruction,
                )
                if draft:
                    console.print(Panel(draft, title="AI Draft — Sent", border_style="green"))
                    _print_response_stats(item)
                    index += 1
                else:
                    console.print("[red]Draft failed — not sent[/red]")
            else:
                console.print("[yellow]Pipe-through only supported for Outlook. Use 'r <text>' for other types.[/yellow]")

        elif cmd.startswith("t "):
            task_text = user_input[2:].strip()
            subprocess.run(["pbcopy"], input=task_text.encode())
            console.print(f"[green]Todo:[/green] {task_text} [dim](copied)[/dim]")
            try:
                do_archive(item)
            except Exception:
                pass
            index += 1

        else:
            # Natural language → Claude
            console.print("[dim]...[/dim]")
            result = ask_claude(item, user_input)
            action = result.get("action", "answer")
            message = result.get("message", "")
            content = result.get("content", "")

            if action == "answer":
                console.print(f"\n{message}")

            elif action == "reply":
                console.print(Panel(content, title="Proposed Reply", border_style="cyan"))
                if message:
                    console.print(f"[dim]{message}[/dim]")
                console.print("[bold cyan](y)es / (e)dit / (n)o[/bold cyan]")
                confirm = input("> ").strip().lower()
                if confirm in ("y", "s"):
                    try:
                        do_reply(item, content)
                        _notify_sent()
                        _print_response_stats(item)
                        index += 1
                    except Exception as e:
                        console.print(f"[red]Send failed: {e}[/red]")
                elif confirm == "e":
                    new_text = input("Edit reply: ").strip()
                    if new_text:
                        try:
                            do_reply(item, new_text)
                            _notify_sent()
                            _print_response_stats(item)
                            index += 1
                        except Exception as e:
                            console.print(f"[red]Send failed: {e}[/red]")
                    else:
                        console.print("[dim]Cancelled.[/dim]")
                else:
                    console.print("[dim]Cancelled.[/dim]")

            elif action in ("archive", "done", "mark_read"):
                try:
                    do_archive(item)
                    console.print("[green]Done.[/green]")
                    index += 1
                except Exception as e:
                    console.print(f"[red]Error: {e}[/red]")

            elif action == "delete":
                try:
                    do_delete(item)
                    console.print("[red]Deleted.[/red]")
                    index += 1
                except Exception as e:
                    console.print(f"[red]Error: {e}[/red]")

            elif action == "task":
                task_text = content or message
                subprocess.run(["pbcopy"], input=task_text.encode())
                console.print(f"[green]Todo:[/green] {task_text} [dim](copied)[/dim]")
                try:
                    do_archive(item)
                except Exception:
                    pass
                index += 1

            elif action == "skip":
                skipped.append(item)
                console.print("[dim]Skipped.[/dim]")
                index += 1

            else:
                console.print(f"\n[bold]Proposed:[/bold] {action}")
                if message:
                    console.print(f"[dim]{message}[/dim]")

def _own_snapshot():
    """(snapshot dict, age in seconds) of this host's file, or (None, None)."""
    try:
        p = _ic.snapshot_path()
        snap = json.loads(p.read_text(encoding="utf-8"))
        return snap, time.time() - float(snap["ts"])
    except Exception:
        return None, None


# Rewrite an unchanged snapshot once it is this old. With the 5 min launchd
# tick the file is never older than ~10 min, well inside the 15 min expiry.
UNCHANGED_REWRITE_S = 270


# New-mail triage trigger (JM 2026-12-07: run the inbox filter "based on" new
# mail rather than every 5 min, "but still gives me the right freshness"). The
# 60 s counts cycle already lists each Gmail inbox; when an account shows a
# message id it has not triggered on, it starts scripts/ibxm5x2-auto.sh for
# that account in the background. com.jm.ibxm5x2-auto stays as a 30 min
# safety net for a run that fails after its ids were recorded.
TRIAGE_ACCOUNTS = {"m5c7": "m5x2", "gmail": "jbm"}      # Gmail account -> agent_triage source
TRIAGE_STATE = Path.home() / ".config" / "ibx" / "triage-trigger.json"
TRIAGE_LOCK = Path.home() / ".config" / "ibx" / "agent_triage.{}.lock"   # agent_triage's own
TRIAGE_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ibxm5x2-auto.sh"
TRIAGE_LOG = Path.home() / "Library" / "Logs" / "ibxm5x2-auto.log"
TRIAGE_HOURS = (6, 23)                                   # the script's own gate: 06:00-22:59


def _triage_busy(source):
    """True while agent_triage holds its lock for `source` (a timer, triggered
    or manual /ibxm5x2 run). Probed without blocking, then released."""
    import fcntl
    path = Path(str(TRIAGE_LOCK).format(source))
    if not path.exists():
        return False
    with open(path, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
    return False


def _trigger_triage(items, channel_ok, now=None, spawn=None):
    """Start triage for each Gmail account showing a message id not seen at its
    last trigger. Skips an account whose fetch failed this cycle, one whose
    triage is already running (its ids stay unrecorded, so the next cycle
    retries), and the hours the script itself skips (overnight mail then
    triggers on the first cycle after 06:00). Returns the sources started."""
    now = now or datetime.now()
    if not (TRIAGE_HOURS[0] <= now.hour < TRIAGE_HOURS[1]):
        return []
    ids = {acct: set() for acct in TRIAGE_ACCOUNTS}
    for it in items or []:
        if it.get("type") != "email":
            continue
        em = (it.get("_data") or {}).get("email") or {}
        if em.get("_account") in ids and em.get("id"):
            ids[em["_account"]].add(em["id"])
    try:
        seen = json.loads(TRIAGE_STATE.read_text())
    except Exception:
        seen = {}
    due = [acct for acct, cur in ids.items()
           if channel_ok.get(f"gmail:{acct}") and cur - set(seen.get(acct, []))
           and not _triage_busy(TRIAGE_ACCOUNTS[acct])]
    if not due:
        return []
    sources = [TRIAGE_ACCOUNTS[a] for a in due]
    if spawn is None:
        env = {k: v for k, v in os.environ.items() if k != "IBX_HEADLESS"}
        env["IBX_NO_TRIGGER"] = "1"
        with open(TRIAGE_LOG, "a") as log:
            subprocess.Popen(["/bin/bash", str(TRIAGE_SCRIPT), *sources], stdout=log, stderr=log,
                             stdin=subprocess.DEVNULL, start_new_session=True, env=env)
    else:
        spawn(sources)
    for acct in due:
        seen[acct] = sorted(ids[acct])
    TRIAGE_STATE.parent.mkdir(parents=True, exist_ok=True)
    TRIAGE_STATE.write_text(json.dumps(seen))
    print(json.dumps({"triggered": sources}))
    return sources


def headless_counts(timeout=60, if_older=0):
    """--counts: one quiet fetch cycle, write the per-habit snapshot for dtd,
    never close anything (see the auto-close rules above). Run by launchd on
    ix every 60 s (scripts/launchd/com.jm.ibx-counts.plist; not cron, whose
    install hangs on a macOS permission dialog) so the badges stay fresh while
    no ibx tab is open.

    ``--if-older N`` (2026-11-15): do nothing when this host's snapshot is
    younger than N seconds, so a tick never overwrites what a live ibx tab
    just wrote from its own queue. An unchanged result is skipped only while
    the file is under UNCHANGED_REWRITE_S old: every write makes terminal dtd
    reload and Syncthing ship the file, but waiting until 9 min let a tick
    land at up to 14 min, and with Syncthing lag the badge on Straylight
    expired (15 min) and blanked. An inbox sitting at zero is the longest
    unchanged stretch, so ibx s897 showed nothing instead of 0 (JM
    2026-12-04)."""
    import io
    import signal
    prev, prev_age = _own_snapshot()
    if if_older and prev_age is not None and 0 <= prev_age < if_older:
        print(json.dumps({"skipped": "fresh", "age": round(prev_age)}))
        return
    os.environ["IBX_HEADLESS"] = "1"
    signal.signal(signal.SIGALRM, lambda *_: os._exit(3))
    # Never hang a launchd slot on a stuck source. launchd never starts a job
    # that is still running, so a slow cycle delays the next 60 s tick, no overlap.
    signal.alarm(150)
    quiet = Console(file=io.StringIO())
    mods = [_ibx, _imsg, _slack]
    if _outlook_active():
        mods.append(_outlook)
    if _teams_active():
        mods.append(_teams)
    for mod in mods:
        if hasattr(mod, "console"):
            mod.console = quiet
    global console
    console = quiet
    items, returned = _fetch_cycle(skip_triage=True, timeout=timeout, wait=False)
    raw = items                                 # the trigger sees the whole inbox, day-skips included
    items = _drop_day_skipped(_drop_outside_block(items))
    snap = _ic.carry_forward(_ic.build_snapshot(items, _cycle_channel_ok(returned)), prev)
    signal.alarm(0)
    if not os.environ.get("IBX_NO_TRIGGER"):
        try:
            _trigger_triage(raw, _cycle_channel_ok(returned))
        except Exception as e:                  # the badge must not depend on the trigger
            print(json.dumps({"trigger_error": str(e)}))
    if (prev is not None and prev_age is not None
            and prev.get("habits") == snap["habits"]
            and 0 <= prev_age < UNCHANGED_REWRITE_S):
        print(json.dumps({"skipped": "unchanged", "habits": snap["habits"],
                          "-1ibx": _ritual_badge()}, ensure_ascii=False))
        return
    path = _ic.write_snapshot(snap)
    print(json.dumps({"path": str(path), "returned": sorted(returned),
                      "habits": snap["habits"], "-1ibx": _ritual_badge()},
                     ensure_ascii=False))


def _ritual_badge():
    """What the -1ibx ritual card shows now: the sum dtd draws from the
    snapshot files (same reader, this host preferred), '' when it is blank."""
    try:
        return _ic.card_badge("-1ibx", _ic.read_badges(prefer_host=_ic.host_slug()))
    except Exception:
        return ""


def _flag_int(name, default=0):
    argv = sys.argv[1:]
    try:
        return int(argv[argv.index(name) + 1])
    except (ValueError, IndexError):
        return default


if __name__ == "__main__":
    if "--counts" in sys.argv[1:]:
        headless_counts(if_older=_flag_int("--if-older"))
        # Not a normal exit: that would join a fetcher thread still stuck on
        # its source (see _fetch_cycle) and hold the launchd slot.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
    else:
        main()
