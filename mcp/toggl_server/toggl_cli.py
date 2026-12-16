#!/usr/bin/env python3
"""Standalone Toggl CLI — used by /tg skill to avoid MCP overhead.

Usage:
  toggl_cli.py start <description> [project] [tag1 tag2 ...]
  toggl_cli.py stop
  toggl_cli.py current
  toggl_cli.py today
  toggl_cli.py create <description> <HH:MM> <HH:MM> [project] [--date YYYY-MM-DD]
  toggl_cli.py delete <entry_id>
"""
import sys
import os
import json
import signal
import datetime

# Self-locating: guarantees `daytime` resolves regardless of the caller's
# own sys.path — see lib/daytime.py, the shared "now"/"today" resolution
# every DTD/Janus TZ read must go through (this file used to hardcode
# ZoneInfo("America/Los_Angeles") for the day-barrier midnight split, wrong
# the moment the device follows local time while traveling).
sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "lib"))
import daytime  # noqa: E402

# Load API key from ~/.claude.json MCP config if not already set
def _load_api_key():
    try:
        claude_json = os.path.expanduser("~/.claude.json")
        with open(claude_json) as f:
            d = json.load(f)
        key = (d.get("mcpServers", {})
                 .get("toggl_server", {})
                 .get("env", {})
                 .get("TOGGL_API_KEY", ""))
        if key:
            return key
    except Exception:
        pass
    return ""

if not os.environ.get("TOGGL_API_KEY"):
    os.environ["TOGGL_API_KEY"] = _load_api_key()
os.environ.setdefault("TOGGL_WORKSPACE_ID", "2092616")

# Add parent dir so `from toggl_server.x import ...` works
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from toggl_server.config import PROJECT_MAP, PROJECT_NAMES, split_subproject, with_subproject_tag  # noqa: E402
from toggl_server import toggl_api  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

def _tz():
    """Live-resolved active timezone — see lib/daytime.py. Not cached: an
    in-progress /travel change or an OS TZ change must be picked up on the
    next call, not frozen at import. Governs the day-barrier midnight split
    in cmd_create and the 'today' window in cmd_today."""
    return daytime.active_zone()


def __getattr__(name):
    # PEP 562 module __getattr__: `toggl_cli.TZ` used to be a constant
    # frozen at import. Anything (tests included) that still reaches for
    # `.TZ` gets the same live-resolved zone as every internal call.
    if name == "TZ":
        return daytime.active_zone()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _resolve_project(code):
    if not code:
        return None
    c = code.lower().strip()
    c = split_subproject(c)[0]
    if c in PROJECT_MAP:
        return PROJECT_MAP[c]
    try:
        return int(code)
    except ValueError:
        return None


def _fmt(e):
    desc = e.get("description", "(no description)")
    proj_id = e.get("project_id")
    proj = PROJECT_NAMES.get(proj_id, str(proj_id) if proj_id else "")
    dur = e.get("duration", 0)
    start = e.get("start", "")
    stop = e.get("stop") or ""
    try:
        start = datetime.datetime.fromisoformat(start).astimezone(_tz()).strftime("%H:%M")
    except Exception:
        pass
    try:
        stop = datetime.datetime.fromisoformat(stop).astimezone(_tz()).strftime("%H:%M")
    except Exception:
        stop = "running"
    proj_str = f" @{proj}" if proj else ""
    dur_str = f"{abs(dur) // 60}min" if dur > 0 else "running"
    return f"{start}-{stop} {desc}{proj_str} ({dur_str}) [id:{e['id']}]"


def _claims():
    """tools/did/agent_claims.py by path (timer ↔ task links, 2026-11-14)."""
    import importlib.util
    path = os.path.join(os.path.expanduser("~"), "i446-monorepo", "tools", "did", "agent_claims.py")
    spec = importlib.util.spec_from_file_location("agent_claims_for_toggl", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _take_flag(args, flag):
    """Remove `flag <value>` from args; returns (value or None, args)."""
    if flag in args:
        i = args.index(flag)
        if i + 1 < len(args):
            return args[i + 1], args[:i] + args[i + 2:]
        return None, args[:i]
    return None, args


def cmd_start(args):
    if not args:
        sys.exit("Usage: start <description> [project] [tags...] [--at HH:MM] [--task <todoist id> [--due YYYY-MM-DD]]")
    # --task <id>: the Todoist task this timer is FOR (dtd start, tg-fast, /do).
    # Recorded as <id>.timer in the claim store so closing the task stops the
    # timer by id, not by description (agent_claims.link_timer, 2026-11-14).
    task_id, args = _take_flag(args, "--task")
    task_due, args = _take_flag(args, "--due")
    # Extract --at flag if present
    start_time = None
    if "--at" in args:
        at_idx = args.index("--at")
        if at_idx + 1 < len(args):
            from datetime import timezone
            hhmm = args[at_idx + 1]
            if ":" not in hhmm and len(hhmm) == 4:
                hhmm = hhmm[:2] + ":" + hhmm[2:]
            today = datetime.datetime.now(_tz()).strftime("%Y-%m-%d")
            local_dt = datetime.datetime.fromisoformat(f"{today}T{hhmm}:00")
            local_dt = local_dt.replace(tzinfo=_tz())
            start_time = local_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            args = args[:at_idx] + args[at_idx + 2:]
    desc = args[0]
    project = args[1] if len(args) > 1 else ""
    tags = with_subproject_tag(project, args[2:])
    project_id = _resolve_project(project)
    entry = toggl_api.start_timer(desc, project_id, tags, start_time=start_time,
                                  **({"task_id": task_id} if task_id else {}))
    proj_name = PROJECT_NAMES.get(project_id, project) if project_id else ""
    proj_str = f" → {proj_name}" if proj_name else ""
    print(f"Started: {desc}{proj_str} [id:{entry['id']}]")
    if task_id:
        try:
            _claims().link_timer(task_id, entry["id"], task_due, desc)
        except Exception:  # noqa: BLE001 — the link is bookkeeping, never fail a start
            pass
    _maybe_agent_triage(desc)


# Starting an ibx timer kicks off the agent pre-filter for that inbox
# (tools/ibx/agent_triage.py), detached so the start stays instant.
_AGENT_TRIAGE = {"ibx i9": "i9", "ibx m5x2": "m5x2", "ibx s897": "jbm"}


def _maybe_agent_triage(desc):
    import re
    import subprocess
    from pathlib import Path
    key = re.sub(r"\s*-\s*", " ", desc).strip().lower()  # "ibx - i9" → "ibx i9"
    source = _AGENT_TRIAGE.get(key)
    if not source:
        return
    import socket
    script = Path.home() / "i446-monorepo/tools/ibx/agent_triage.py"
    log = Path.home() / ".config/ibx/agent_triage.log"
    cmd = ["/usr/bin/python3", str(script), source]
    # Agency (Outlook) and the logged-in claude CLI live on Straylight only;
    # a start from dtd/janus on Ix hands the run over ssh.
    if not socket.gethostname().lower().startswith("straylight"):
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "straylight",
               f"mkdir -p ~/.config/ibx; /usr/bin/python3 ~/i446-monorepo/tools/ibx/agent_triage.py {source}"
               " >> ~/.config/ibx/agent_triage.log 2>&1"]
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(cmd, stdout=open(log, "a"), stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, cwd="/tmp", start_new_session=True)
    except Exception:
        pass


def _stop_running():
    """Stop whatever is running, trusting the shared current cache first
    (/me/current is a 30/hr user-bucket read, 2026-10-20). A cached "idle"
    or a stop that fails because the cached id is stale (timer changed from
    the phone) costs ONE live read, then retries once."""
    current = toggl_api.get_current_cached()
    if current:
        try:
            return toggl_api.stop_timer(current["id"])
        except RuntimeError as e:
            if "402" in str(e):
                raise
    current = toggl_api.get_current()
    if not current:
        return None
    return toggl_api.stop_timer(current["id"])


def cmd_stop(_args):
    entry = _stop_running()
    if not entry:
        print("No timer running.")
        return
    print(f"Stopped: {_fmt(entry)}")
    for line in entry.get("_tag_credits") or []:
        print(f"Credited: {line}")
    try:
        _claims().unlink_timer(entry_id=entry.get("id"))
    except Exception:  # noqa: BLE001
        pass


def cmd_current(args):
    current = toggl_api.get_current_cached()
    if "--json" in args:
        # Raw entry (real ISO "start", not a reconstructed HH:MM) for
        # callers that need to compute elapsed time correctly across a
        # midnight crossing or a backward clock jump (e.g. wakeup_server.py's
        # freshness check) — parsing _fmt's human text loses the timestamp's
        # actual date and can't tell "started earlier today" from "the clock
        # moved backward since it started."
        print(json.dumps(current or {}))
        return
    if not current:
        print("No timer running.")
        return
    print(f"Running: {_fmt(current)}")


def cmd_today(_args):
    today = datetime.datetime.now(_tz()).date()
    raw = toggl_api.get_entries(
        start_date=(today - datetime.timedelta(days=1)).isoformat(),
        end_date=(today + datetime.timedelta(days=2)).isoformat(),
    ) or []
    entries = []
    for e in raw:
        try:
            st = datetime.datetime.fromisoformat(e.get("start", "")).astimezone(_tz())
        except Exception:
            continue
        if st.date() == today:
            entries.append(e)
        elif st.date() < today:
            # Cross-midnight entry (e.g. an overnight 睡觉 timer stopped this
            # morning): started before today but ends today / still running.
            # Include it clipped to 00:00 — the day-barrier view — so today's
            # coverage (gap checks, etc.) sees the morning portion.
            stop_raw = e.get("stop")
            try:
                en = (datetime.datetime.fromisoformat(stop_raw).astimezone(_tz())
                      if stop_raw else datetime.datetime.now(_tz()))
            except Exception:
                continue
            if en.date() >= today:
                midnight = datetime.datetime.combine(today, datetime.time(0, 0), tzinfo=_tz())
                clipped = dict(e)
                clipped["start"] = midnight.isoformat()
                if e.get("duration", 0) > 0:
                    clipped["duration"] = max(0, int((en - midnight).total_seconds()))
                entries.append(clipped)
    entries.sort(key=lambda e: e.get("start", ""))
    total = sum(e.get("duration", 0) for e in entries if e.get("duration", 0) > 0)
    for e in entries:
        print(_fmt(e))
    h, m = total // 3600, (total % 3600) // 60
    print(f"Total: {h}h {m}min across {len(entries)} entries")


def cmd_create(args):
    if len(args) < 3:
        sys.exit("Usage: create <description> <HH:MM|HHMM> <HH:MM|HHMM> [project] [tags...] [--tag TAG]... [--date YYYY-MM-DD] [--task <todoist id>] [--replace <entry id>]")
    # --task <id>: the Todoist task this entry is FOR (did-fast's ranges):
    # logged on the create (lib/task_entries), 2026-12-06.
    task_id, args = _take_flag(list(args), "--task")
    task_kw = {"task_id": task_id} if task_id else {}
    # --replace <id>: the completed entry this range stands for (did-fast
    # --replace-entry, 2026-12-16). Rewritten in place, keeping its id, instead
    # of created anew; the caller has NOT deleted it.
    replace_id, args = _take_flag(args, "--replace")
    desc, start_str, end_str = args[0], args[1], args[2]
    project = ""
    project_consumed = False
    tags = []
    ref_date = datetime.datetime.now(_tz()).date()
    i = 3
    while i < len(args):
        if args[i] == "--date" and i + 1 < len(args):
            ref_date = datetime.date.fromisoformat(args[i + 1])
            i += 2
        elif args[i] == "--tag" and i + 1 < len(args):
            # Unambiguous tag flag — use this when passing tags without a
            # project, since bare positional args always fill project first.
            tags.append(args[i + 1])
            i += 2
        elif not project_consumed:
            project = args[i]
            project_consumed = True
            i += 1
        else:
            tags.append(args[i])
            i += 1

    def parse_t(t):
        t = t.replace(":", "")
        h, m = int(t[:2]), int(t[2:4])
        return datetime.datetime(ref_date.year, ref_date.month, ref_date.day, h, m, tzinfo=_tz())

    start_dt = parse_t(start_str)
    end_dt = parse_t(end_str)
    if end_dt <= start_dt:
        end_dt += datetime.timedelta(days=1)

    # Split at midnight if needed
    midnight = datetime.datetime(start_dt.year, start_dt.month, start_dt.day, 23, 59, tzinfo=_tz())
    next_min = midnight + datetime.timedelta(minutes=1)
    project_id = _resolve_project(project)
    tag_list = with_subproject_tag(project, tags)

    if replace_id and start_dt.date() == end_dt.date():
        dur = int((end_dt - start_dt).total_seconds())
        try:
            entry = toggl_api.replace_entry(int(replace_id), desc, start_dt.isoformat(), end_dt.isoformat(),
                                            dur, project_id, tag_list)
        except Exception as e:  # noqa: BLE001
            print(f"replace {replace_id} failed ({e}); recreating", file=sys.stderr)
        else:
            if task_id:
                # The task link only: the entry's source row (jmsource) stays
                # its creator's.
                try:
                    from pathlib import Path
                    lib = str(Path.home() / "i446-monorepo" / "lib")
                    if lib not in sys.path:
                        sys.path.insert(0, lib)
                    import task_entries
                    task_entries.record(task_id, entry["id"], "toggl_api")
                except Exception:  # noqa: BLE001
                    pass
            # The PUT reply gives times as "...Z", which _fmt cannot read on
            # Python 3.9 (it printed "<iso>-running"): show the range as sent.
            print(f"Created: {_fmt({**entry, 'start': start_dt.isoformat(), 'stop': end_dt.isoformat()})}")
            return
    if replace_id:
        # Not replaced (PUT failed, or the range crosses midnight): the old
        # entry must not survive next to the new one. A delete that fails
        # (already gone) must not stop the create.
        try:
            toggl_api.delete_entry(int(replace_id))
        except Exception as e:  # noqa: BLE001
            print(f"delete {replace_id} failed ({e})", file=sys.stderr)

    if start_dt.date() != end_dt.date():
        dur1 = int((midnight - start_dt).total_seconds())
        dur2 = int((end_dt - next_min).total_seconds())
        e1 = toggl_api.create_entry(desc, start_dt.isoformat(), midnight.isoformat(), dur1, project_id, tag_list, **task_kw)
        e2 = toggl_api.create_entry(desc, next_min.isoformat(), end_dt.isoformat(), dur2, project_id, tag_list, **task_kw)
        print(f"Created (split): {_fmt(e1)}")
        print(f"          cont.: {_fmt(e2)}")
    else:
        dur = int((end_dt - start_dt).total_seconds())
        entry = toggl_api.create_entry(desc, start_dt.isoformat(), end_dt.isoformat(), dur, project_id, tag_list, **task_kw)
        print(f"Created: {_fmt(entry)}")


def cmd_delete(args):
    if not args:
        sys.exit("Usage: delete <entry_id>")
    toggl_api.delete_entry(int(args[0]))
    print(f"Deleted: {args[0]}")


COMMANDS = {
    "start": cmd_start,
    "stop": cmd_stop,
    "current": cmd_current,
    "today": cmd_today,
    "create": cmd_create,
    "delete": cmd_delete,
}

def _notify_tui():
    """Signal janus to refresh via SIGUSR1 after timer state changes."""
    try:
        from pathlib import Path
        pid = int((Path.home() / ".cache" / "janus.pid").read_text().strip())
        os.kill(pid, signal.SIGUSR1)
    except (FileNotFoundError, ValueError, ProcessLookupError, PermissionError):
        pass


# Commands that change timer state and should trigger janus refresh
_MUTATING_COMMANDS = {"start", "stop", "create", "delete"}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(f"Usage: toggl_cli.py <{'|'.join(COMMANDS)}> [args...]")
        sys.exit(1)
    COMMANDS[sys.argv[1]](sys.argv[2:])
    if sys.argv[1] in _MUTATING_COMMANDS:
        _notify_tui()
