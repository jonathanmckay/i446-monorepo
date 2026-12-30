#!/usr/bin/env python3
"""agent_claims — tie a dtd task to the Claude session working on it.

/claim <task>[: prompt] links the CURRENT Claude session to a task (2026-10-05).
While that session is mid-turn, dtd greys the task out with 😈 and its top
line shows a spinner; when the turn ends the task looks normal again.

Store: ~/vault/z_ibx/agent-claims/ (Syncthing carries it to Ix, where dtd runs)
  <task_id>.json          {task_id, task, session, host, cwd, claimed_at}
  <task_id>.state         "working <epoch>" | "idle <epoch>" | "released <epoch>" | "done <epoch>"
  by-session/<session>    the task_id(s) this session holds, one per line (a
                          plain claim holds one; `claim --also` adds more,
                          2026-10-22, for work fanned out to subagents)
  panes.json              {session: n} the session's cmux number (dtd 1, janus 2,
                          Claude panes 3+), written by cs.py's cmux_panes() on
                          every prompt/stop via the session-title hook; load()
                          attaches it as 'pane' so dtd can draw "3😈" (2026-10-21)

Writers: this CLI (claim/release) and agent-claim-hook.sh (UserPromptSubmit →
working, Stop → idle, SessionEnd → release). Every write is tmp + rename so the
directory mtime advances; dtd's watcher reloads on that.

Usage:
  agent_claims.py claim <query>   fuzzy-match a task in the dtd cache, claim it
  agent_claims.py dt [<query>]    /d semantics, plus start the claimed task's timer
  agent_claims.py hook            UserPromptSubmit fast path for `/d <task>: ...`
  agent_claims.py new <task>      create a today task and claim it
  agent_claims.py claim --also <query>   claim another task WITHOUT releasing this session's others
  agent_claims.py done [<query>]  the agent thinks it's finished: ✅ on the left in dtd
                                  (default: every task this session holds), until JM completes it
  agent_claims.py regrab          UserPromptSubmit: a follow-up in the thread that ✅'d a task
                                  claims it back (see "regrab" below)
  agent_claims.py release         hand this session's task back (stays at the top of dtd, 🕐)
  agent_claims.py waiting <query> ONE task is stopped on JM (a decision, a credential, a step
                                  only he can take): 🕐 on that row, other claims kept
  agent_claims.py list            JSON of claims (+ derived working flag)
  agent_claims.py note            Stop hook: post a two-sentence 😈 summary of the turn
                                  as a Todoist comment on each task the session holds
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

# AGENT_CLAIMS_DIR: tests that run dtd's generated scripts point the CLI at a
# temp store (2026-11-15); everything else uses the vault's.
CLAIMS_DIR = Path(os.environ.get("AGENT_CLAIMS_DIR") or Path.home() / "vault" / "z_ibx" / "agent-claims")
# A turn with no Stop for this long is a crashed/killed session, not work.
STALE_SECS = 3600
# A released claim keeps the task at the TOP of dtd (2026-10-21, "when an
# agent releases a task, it should remain at the top"): the record stays with
# state 'released' so the list generator still sorts it into the claimed tier
# (🕐, waiting on JM) until JM completes or defers it. Pruned after this long.
RELEASED_TTL = 86400


def _dirs(root: Path) -> list[Path]:
    """The store's root (claims made on this host) plus remote/<host>/, where
    each other host mirrors its own store (scripts/agent-claims-push.sh). The
    push used to rsync --delete into the root and wiped Ix-local claims on
    every Straylight hook fire (2026-10-25); now every reader merges these."""
    try:
        return [root] + sorted(d for d in (root / "remote").iterdir() if d.is_dir())
    except OSError:
        return [root]


# --- store ---------------------------------------------------------------
def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def set_state(task_id: str, state: str, now: float | None = None,
              root: Path = CLAIMS_DIR) -> None:
    _write(root / f"{task_id}.state", f"{state} {int(now or time.time())}\n")


def held(session: str, root: Path = CLAIMS_DIR) -> list[str]:
    """Task ids this session holds (the by-session index, one per line)."""
    try:
        return [l.strip() for l in (root / "by-session" / session).read_text().splitlines() if l.strip()]
    except OSError:
        return []


def _set_held(session: str, ids: list[str], root: Path) -> None:
    idx = root / "by-session" / session
    if ids:
        _write(idx, "".join(i + "\n" for i in dict.fromkeys(ids)))
    else:
        try:
            idx.unlink()
        except OSError:
            pass


def release(session: str, root: Path = CLAIMS_DIR, now: float | None = None) -> str | None:
    """Hand the task(s) back to JM: the session index goes, each claim record
    stays as 'released' so dtd keeps the row at the top (see RELEASED_TTL).
    Returns the first id released."""
    ids = held(session, root)
    # A task the session only holds because a follow-up re-grabbed it (regrab)
    # goes back to ✅, not 🕐: the agent had already called it finished. Both
    # markers go either way, so `/d off` and `/d <other>` end the re-grabbing.
    back = set(_marker_ids(session, "regrab", root))
    _drop_markers(session, root)
    if not ids:
        return None
    for tid in ids:
        if (root / f"{tid}.json").exists():
            set_state(tid, "done" if tid in back else "released", now, root)
        else:
            try:
                (root / f"{tid}.state").unlink()
            except OSError:
                pass
    _set_held(session, [], root)
    return ids[0]


def mark_done(session: str, ids: list[str] | None = None, root: Path = CLAIMS_DIR,
              now: float | None = None) -> list[str]:
    """The agent believes the task is finished (2026-10-22: "if the agent or
    subagent thinks it is done with a claimed task, it should put a checkmark
    emoji on the left"). State 'done' → dtd draws ✅ on the left and keeps the
    row in the claimed tier until JM completes it (his ⌥↵ is the real close;
    pruned after RELEASED_TTL like a release). The id leaves the session index
    so later turns' hooks don't flip it back to working/idle."""
    mine = held(session, root)
    targets = ids if ids else mine
    for tid in targets:
        if (root / f"{tid}.json").exists():
            set_state(tid, "done", now, root)
    _set_held(session, [i for i in mine if i not in targets], root)
    if targets:
        # What a follow-up prompt in this thread grabs back (regrab). Only the
        # latest ✅; a repeat bare `done` with nothing held must not wipe it.
        _write(root / "by-session" / f"{session}.done", "".join(i + "\n" for i in dict.fromkeys(targets)))
        left = [i for i in _marker_ids(session, "regrab", root) if i not in targets]
        if left:
            _write(root / "by-session" / f"{session}.regrab", "".join(i + "\n" for i in left))
        else:
            _unlink(root / "by-session" / f"{session}.regrab")
    # The turn that finishes a task is the one most worth a note, but the id
    # just left the session index; queue it so this turn's Stop still notes it.
    pend = root / "by-session" / f"{session}.note"
    try:
        old = pend.read_text().split()
    except OSError:
        old = []
    _write(pend, "".join(i + "\n" for i in dict.fromkeys(old + list(targets))))
    return targets


def mark_waiting(session: str, ids: list[str], root: Path = CLAIMS_DIR,
                 now: float | None = None) -> list[str]:
    """The agent has stopped on JM (2026-12-29: "if the agent reaches a
    stopping point or where it needs my input there should be an emoji for
    that"): a decision, a credential, a step only he can take. State
    'released', the one dtd already draws as 🕐, for the named tasks only;
    the session keeps its other claims, which `release` would hand back too.
    The id leaves the session index so later turns' hooks don't flip it back
    to working, and it is queued for this turn's note, which should say what
    is needed from him. A later `claim --also <id>` takes it back."""
    mine = held(session, root)
    targets = [t for t in ids if (root / f"{t}.json").exists()]
    for tid in targets:
        set_state(tid, "released", now, root)
    _set_held(session, [i for i in mine if i not in targets], root)
    if targets:
        pend = root / "by-session" / f"{session}.note"
        try:
            old = pend.read_text().split()
        except OSError:
            old = []
        _write(pend, "".join(i + "\n" for i in dict.fromkeys(old + targets)))
    return targets


# --- regrab (2026-11-21) ---------------------------------------------------
# "Is there any good way to have a thread automatically grab back a task when
# I ask for followups?" `done` takes the task out of the session index on
# purpose, so JM's next message in the thread used to leave the card at ✅
# with nobody on it. Now mark_done leaves by-session/<sid>.done, and the next
# ORDINARY prompt in that session (agent-claim-hook.sh; not a slash command or
# a bare [N]) claims those tasks back, provided each is still this session's ✅
# and still open in dtd's cache. by-session/<sid>.regrab remembers which ones,
# so releasing them (/d off, /d <other task>, SessionEnd) restores ✅ instead
# of 🕐. The markers go on any claim or release: one /d and the thread has
# moved on.

def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _marker_ids(session: str, kind: str, root: Path = CLAIMS_DIR) -> list[str]:
    try:
        return (root / "by-session" / f"{session}.{kind}").read_text().split()
    except OSError:
        return []


def _drop_markers(session: str, root: Path = CLAIMS_DIR) -> None:
    for kind in ("done", "regrab"):
        _unlink(root / "by-session" / f"{session}.{kind}")


def regrab(payload: str, root: Path = CLAIMS_DIR, now: float | None = None, open_ids=None) -> str:
    """UserPromptSubmit: a follow-up in the thread that ✅'d a task takes it
    back. Returns the context line for the model ('' = nothing grabbed)."""
    try:
        d = json.loads(payload)
    except ValueError:
        return ""
    session = d.get("session_id") or ""
    if not session:
        return ""
    ids = _marker_ids(session, "done", root)
    _unlink(root / "by-session" / f"{session}.done")
    if not ids or held(session, root):
        return ""
    if open_ids is None:
        # A card JM closed on another host keeps its local ✅ record for a day
        # (clear_task only reaches the closing host), so the record alone is
        # not proof the task is still open; dtd's cache is.
        open_ids = {str(t["id"]) for t in all_tasks(_task_queue())}
    got = []
    for tid in ids:
        try:
            rec = json.loads((root / f"{tid}.json").read_text())
            state = (root / f"{tid}.state").read_text().split()[0]
        except (OSError, ValueError, IndexError):
            continue
        if rec.get("session") == session and state == "done" and tid in open_ids:
            set_state(tid, "working", now, root)
            got.append((tid, rec.get("task", "")))
    if not got:
        return ""
    _set_held(session, [t for t, _ in got], root)
    _write(root / "by-session" / f"{session}.regrab", "".join(t + "\n" for t, _ in got))
    clear_free(session, root)
    names = "; ".join(f"{name} (id {tid})" for tid, name in got)
    return (f"[claim hook] 😈 re-claimed for this follow-up: {names}. It was ✅; when the follow-up is "
            "handled, or if it needs no work on that task, run `python3 ~/i446-monorepo/tools/did/agent_claims.py done` "
            "again so the card returns to ✅. Unrelated to that task? `/d off` (restores ✅) or `/d <task>`.")


def clear_task(tid: str, root: Path = CLAIMS_DIR) -> bool:
    """The task was completed (did-fast closed it): drop its claim, whatever its
    state. JM's close is the real close, so nothing about the claim is left to
    show. Without this a REPEATING card kept its id, and the next day's card
    inherited yesterday's released claim as 🧮 🕐 (2026-10-24: "notes had the
    abacus as if I'm working on it, but it was long since stale"). Returns
    whether a claim existed."""
    existed = False
    for d in _dirs(root):
        existed |= (d / f"{tid}.json").exists()
        _forget(str(tid), d)
    return existed


# --- unpin (2026-11-15) ---------------------------------------------------
# dtd's ⌥↓: "sometimes I get started on a task accidentally or I want to move
# it back to regular spot in the list". The rows JM meant were held at the top
# by RELEASED claims (see RELEASED_TTL), so ⌥↓ drops the claim as well as the
# started-today entry. Decided per directory, because the same card can be
# released in one store and working in another:
#   - a claim mid-turn (working, fresh) is left alone: the agent is on it;
#   - anything else (released, ✅ done, idle) goes. A ✅ record is not in its
#     session's index, so `/d off` cannot clear it, and an idle one has no TTL;
#   - only .json and .state go: <tid>.timer is the Toggl link did-fast needs
#     to stop the right timer on close.
# A copy mirrored from Ix (remote/ix/, re-pulled every ~2 s by dtd's watcher)
# is dropped ON Ix first, synchronously over ssh, and locally only once that
# succeeded; otherwise the next pull would put the row back after the header
# said it moved. On Ix a copy another host pushed (remote/<host>/) cannot be
# reached (Straylight blocks inbound ssh) and comes back with its next push,
# so it is reported as held elsewhere instead.
UNPIN_SSH_CMD = "python3 ~/i446-monorepo/tools/did/agent_claims.py unpin {ids}"


def _copy_state(d: Path, tid: str, now: float) -> str | None:
    """'working' for a claim mid-turn, 'idle' | 'released' | 'done' for one
    that can go, None when this directory holds no claim for the task."""
    if not (d / f"{tid}.json").exists() and not (d / f"{tid}.state").exists():
        return None
    try:
        s, t = (d / f"{tid}.state").read_text().split()[:2]
        if s == "working" and now - int(t) >= STALE_SECS:
            return "idle"   # a turn with no Stop for an hour: crashed, not work
        return s
    except (OSError, ValueError):
        return "idle"


def _drop_copy(d: Path, tid: str) -> None:
    for p in (d / f"{tid}.json", d / f"{tid}.state"):
        try:
            p.unlink()
        except OSError:
            pass


def unpin(ids: list[str], root: Path = CLAIMS_DIR, now: float | None = None,
          run=subprocess.run, host: str | None = None) -> dict[str, list[str]]:
    """Drop the claims that pin these tasks to the top of dtd. Returns
    {dropped, live, failed, elsewhere}: live = an agent is mid-turn on it,
    failed = Ix could not be reached so its mirrored claim stays, elsewhere =
    the claim lives on a host this one cannot reach."""
    now = now or time.time()
    me = host or _host()
    ids = [str(i) for i in ids if TID_RE.fullmatch(str(i))]
    out: dict[str, list[str]] = {"dropped": [], "live": [], "failed": [], "elsewhere": []}

    def note(key: str, tid: str) -> None:
        if tid not in out[key]:
            out[key].append(tid)

    ix_dir = root / "remote" / "ix"
    via_ix = [t for t in ids if me != "ix" and _copy_state(ix_dir, t, now) not in (None, "working")]
    ix_dropped: set[str] = set()
    ix_live: set[str] = set()
    if via_ix:
        try:
            r = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "ix",
                     UNPIN_SSH_CMD.format(ids=" ".join(via_ix))],
                    capture_output=True, text=True, timeout=8)
            res = json.loads(r.stdout) if r.returncode == 0 else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            res = None
        if isinstance(res, dict):
            ix_live = {str(t) for t in res.get("live") or []}
            # Not live on Ix = gone from Ix (dropped now, or already absent).
            ix_dropped = set(via_ix) - ix_live
        else:
            for t in via_ix:
                note("failed", t)

    pushed = False
    for tid in ids:
        for d in _dirs(root):
            state = _copy_state(d, tid, now)
            if state is None:
                continue
            if state == "working" or (d == ix_dir and tid in ix_live):
                note("live", tid)
            elif d == root:
                if state == "idle":   # its session still indexes it: let go cleanly
                    try:
                        _detach(json.loads((d / f"{tid}.json").read_text()), tid, root)
                    except (OSError, ValueError):
                        pass
                _drop_copy(d, tid)
                note("dropped", tid)
                pushed = True
            elif d == ix_dir and me != "ix":
                if tid in ix_dropped:
                    _drop_copy(d, tid)
                    note("dropped", tid)
            else:
                note("elsewhere", tid)
    for key in ("live", "failed", "elsewhere"):   # one verdict per task, the blocking one
        out["dropped"] = [t for t in out["dropped"] if t not in out[key]]
    if pushed and me != "ix":
        push()   # this host's root → Ix's remote/<host>/ (rsync --delete)
    return out


def _detach(rec: dict, tid: str, root: Path) -> None:
    """A claim is being forgotten behind its session's back (load() pruning a
    recurring card that rolled on): take the id out of that session's index and,
    when it holds nothing else, mark it free so its tab reads ~~. Bug
    2026-11-15: the 1s survey closed the card through run.py, load() forgot the
    record, and the index still named it with no .free marker, so the tab fell
    to ❔. Only a session that still holds the id is touched (a released claim's
    session has ended or moved on), and the tab is retitled only when the claim
    names its tmux session: without a target title_tiers paints the caller's
    own tab, which here is dtd's. No /clear is typed: load() runs on every dtd
    render."""
    sid = str(rec.get("session") or "")
    if not sid or tid not in held(sid, root):
        return
    rest = [t for t in held(sid, root) if t != tid]
    _set_held(sid, rest, root)
    if not rest:
        set_free(sid, root)
    if rec.get("tmux"):
        _retitle(sid, target=str(rec["tmux"]))


def _forget(tid: str, root: Path) -> None:
    for p in (root / f"{tid}.json", root / f"{tid}.state", root / f"{tid}.timer"):
        try:
            p.unlink()
        except OSError:
            pass


# --- timer links (2026-11-14) -------------------------------------------------
# JM: "make the claim record the join row" / "stop matching timers by
# description". <tid>.timer = {entry_id, due, started_at, desc}: the Toggl entry
# started FOR this task (toggl_cli start --task <tid>, passed by dtd's start
# bindings, tg-fast and /do). Toggl runs one timer at a time, so a new link
# clears every other sidecar and stopping an entry removes its own. load()
# merges it into the claim record as toggl_entry_id. Readers that stop a timer
# key on the RUNNING entry: linked to task X → stop iff X is being closed;
# unlinked (phone, MCP toggl_start, old janus) → by name as before. A stale
# link (JM restarted the same timer from the phone) therefore never matters.
TID_RE = re.compile(r"[A-Za-z0-9]{10,}")


def _due_str(d) -> str:
    """Todoist due as YYYY-MM-DD: the queue stores a string (sometimes with a
    time), the raw API a dict with 'date'."""
    if isinstance(d, dict):
        d = d.get("date") or ""
    return str(d or "")[:10]


def link_timer(tid: str, entry_id, due=None, desc: str = "", root: Path = CLAIMS_DIR,
               now: float | None = None) -> bool:
    tid = str(tid or "")
    if not TID_RE.fullmatch(tid) or not entry_id:
        return False
    try:
        eid = int(entry_id)
    except (TypeError, ValueError):
        return False
    for p in root.glob("*.timer"):
        if p.stem != tid:
            try:
                p.unlink()
            except OSError:
                pass
    _write(root / f"{tid}.timer", json.dumps({"entry_id": eid, "due": _due_str(due),
                                              "started_at": int(now or time.time()), "desc": desc}) + "\n")
    _record_task_entry(tid, eid, "link_timer")
    return True


def _record_task_entry(tid: str, eid, src: str) -> None:
    """The sidecar above is replaced by the next timer; lib/task_entries keeps
    the link for good (data architecture item 1, 2026-12-06). Never raises."""
    try:
        lib = str(Path(__file__).resolve().parents[2] / "lib")
        if lib not in sys.path:
            sys.path.insert(0, lib)
        import task_entries
        task_entries.record(tid, eid, src)
    except Exception:  # noqa: BLE001 -- bookkeeping, never fail a link
        pass


def timer_link(tid: str, root: Path = CLAIMS_DIR) -> dict | None:
    for d in _dirs(root):
        try:
            return json.loads((d / f"{tid}.timer").read_text())
        except (OSError, ValueError):
            continue
    return None


def task_for_entry(entry_id, root: Path = CLAIMS_DIR) -> str | None:
    """The task a Toggl entry was started for, or None (an unlinked timer)."""
    try:
        eid = int(entry_id)
    except (TypeError, ValueError):
        return None
    for d in _dirs(root):
        try:
            sidecars = list(d.glob("*.timer"))
        except OSError:
            continue
        for p in sidecars:
            try:
                if int(json.loads(p.read_text()).get("entry_id", 0)) == eid:
                    return p.stem
            except (OSError, ValueError, TypeError):
                continue
    return None


def unlink_timer(entry_id=None, tid: str | None = None, root: Path = CLAIMS_DIR) -> None:
    tid = tid or (task_for_entry(entry_id, root) if entry_id else None)
    if tid:
        try:
            (root / f"{tid}.timer").unlink()
        except OSError:
            pass


def _host() -> str:
    return socket.gethostname().split(".")[0]


def _tmux_session_name() -> str:
    """Name of the tmux session holding this process's pane ('' outside tmux)."""
    pane = os.environ.get("TMUX_PANE")
    if not pane or not os.environ.get("TMUX"):
        return ""
    try:
        return subprocess.run(["tmux", "display-message", "-p", "-t", pane, "#S"],
                              capture_output=True, text=True, timeout=2).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


# --- reverse /fin (2026-11-14) ---------------------------------------------
# "Closing a task runs /fin on any attached claude session." did-fast calls
# fin_holders(tid) before clear_task(tid) for every task it closes. The task is
# already closed, so what is left of /fin is the `/clear` JM would type into the
# session that held it. Typing into a session mid-turn is unsafe (the Enter
# would answer a pending permission prompt), so only an idle session is typed
# into here; a working one gets by-session/<sid>.fin, which its own Stop hook
# (scripts/agent-claim-hook.sh idle) consumes once the turn has ended and the
# input is free. Sessions on Ix closed from elsewhere are handled on Ix over
# ssh (`agent_claims.py fin <tid>`); a session on a host Ix cannot reach gets
# fin/<sid> in Ix's root, which that host's dtd pulls into remote/ix/ for its
# hook (agent-claims-pull.sh). The session that closes its own task (/fin via
# done_session.py) is skipped: the skill hands off with its own "→ /clear".
FIN_SSH_CMD = "python3 ~/i446-monorepo/tools/did/agent_claims.py fin {tid}"


def set_free(session: str, root: Path = CLAIMS_DIR) -> None:
    """The task this session held is closed and nothing new has started: its
    tab reads ~~ (title_tiers.FREE_INIT) until the next ordinary prompt or
    claim removes the marker (2026-11-14: "I finished that task, so I want the
    tab to be ~~ so I know I can start something new there")."""
    if session:
        _write(root / "by-session" / f"{session}.free", f"{int(time.time())}\n")


def clear_free(session: str, root: Path = CLAIMS_DIR) -> None:
    try:
        (root / "by-session" / f"{session}.free").unlink()
    except OSError:
        pass


def type_clear(target: str, run=subprocess.run) -> bool:
    """Type `/clear⏎` into a tmux session by exact name. -l sends the text
    literally; Enter goes separately once the slash popup has settled."""
    try:
        if run(["tmux", "has-session", "-t", f"={target}"], capture_output=True, timeout=2).returncode != 0:
            return False
        run(["tmux", "send-keys", "-t", f"={target}", "-l", "/clear"], capture_output=True, timeout=2)
        time.sleep(0.3)
        run(["tmux", "send-keys", "-t", f"={target}", "Enter"], capture_output=True, timeout=2)
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False


def fin_holders(tid: str, root: Path = CLAIMS_DIR, run=subprocess.run,
                self_session: str | None = None, spawn=subprocess.Popen) -> list[str]:
    """Finish every session still attached to a task that has just been closed.
    Returns what it did: typed:<sid>, marked:<sid>, ssh:ix, marked-remote:<sid>."""
    me = _host()
    me_sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "") if self_session is None else self_session
    out: list[str] = []
    for d in _dirs(root):
        try:
            rec = json.loads((d / f"{tid}.json").read_text())
        except (OSError, ValueError):
            continue
        sid, host = str(rec.get("session") or ""), str(rec.get("host") or "")
        if not sid or sid == me_sid:
            continue
        state = "idle"
        try:
            state = (d / f"{tid}.state").read_text().split()[0]
        except (OSError, IndexError):
            pass
        if state in ("released", "done"):
            continue   # the session already let go of it
        if host == me:
            if tid not in held(sid, root):
                continue   # by-session is this host's own index: the session moved on
            if state == "idle" and rec.get("tmux") and type_clear(str(rec["tmux"]), run):
                _set_held(sid, [t for t in held(sid, root) if t != tid], root)
                set_free(sid, root)
                _retitle(sid, target=str(rec["tmux"]))
                out.append(f"typed:{sid}")
            else:
                _write(root / "by-session" / f"{sid}.fin", f"{tid}\n")
                out.append(f"marked:{sid}")
        elif host == "ix":
            try:
                spawn(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "ix", FIN_SSH_CMD.format(tid=tid)],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                out.append("ssh:ix")
            except OSError:
                pass
        elif me == "ix":
            _write(root / "fin" / sid, f"{tid}\n")
            out.append(f"marked-remote:{sid}")
    return out


def claim(task: dict, session: str, root: Path = CLAIMS_DIR,
          now: float | None = None, also: bool = False) -> dict:
    """One task per session: an earlier claim by this session is released —
    unless `also` (2026-10-22: one session fanning several tasks out to
    subagents), which adds this task to the ones the session already holds."""
    if not also:
        release(session, root)
    clear_free(session, root)
    tid = str(task["id"])
    rec = {"task_id": tid, "task": task.get("content", ""), "session": session,
           "host": _host(), "cwd": os.getcwd(),
           "claimed_at": int(now or time.time())}
    tmux = _tmux_session_name()   # where fin_holders() types /clear (2026-11-14)
    if tmux:
        rec["tmux"] = tmux
    due = _due_str(task.get("due"))   # which occurrence of a recurring card (load() prunes older)
    if due:
        rec["due"] = due
    _write(root / f"{tid}.json", json.dumps(rec, ensure_ascii=False) + "\n")
    set_state(tid, "working", now, root)   # /claim itself runs mid-turn
    _set_held(session, (held(session, root) if also else []) + [tid], root)
    return rec


def pane_numbers(root: Path = CLAIMS_DIR) -> dict[str, int]:
    """session -> cmux pane number, from panes.json (empty when cs never wrote it).
    A remote host's map wins: cmux runs there, so its map is the live one."""
    out: dict[str, int] = {}
    for root_dir in _dirs(root):
        try:
            d = json.loads((root_dir / "panes.json").read_text())
            if isinstance(d, dict):
                out.update({str(k): int(v) for k, v in d.items()})
        except (OSError, ValueError, TypeError):
            pass
    return out


PINS_FILE = Path(__file__).resolve().parent.parent / "cs" / "pins"
PIN_STATE = Path.home() / ".local" / "state" / "jm" / "pins"


def _pins() -> tuple[set[str], dict[str, str]]:
    """Pinned threads (tools/cs/pin.py, 2026-12-08): their tmux names (synced list) and, on the
    host that runs them, session id -> pin name. dtd draws 📌 for a claim held in one."""
    try:
        names = {l.split("#")[0].strip() for l in PINS_FILE.read_text().splitlines()} - {""}
    except OSError:
        names = set()
    sids = {}
    for n in names:
        try:
            sid = (PIN_STATE / n).read_text().strip()
        except OSError:
            continue
        if sid:
            sids[sid] = n
    return names, sids


def load(root: Path = CLAIMS_DIR, now: float | None = None, *, queue: dict | None = None) -> dict[str, dict]:
    """task_id -> claim record with 'state', derived 'working', 'pane' (the
    session's cmux number, or None when unknown) and 'toggl_entry_id' (the
    timer started for it, when linked). `queue` is dtd's task cache (read from
    disk when None; tests pass {}): a claim on a RECURRING card whose due has
    rolled past the claim's own is pruned, since the card keeps its id from one
    occurrence to the next (2026-11-14: the 0l thread stayed claimed after the
    card was closed). One-off tasks are not pruned on a reschedule."""
    now = now or time.time()
    out: dict[str, dict] = {}
    if queue is None:
        queue = _task_queue()
    cur_due: dict[str, str] = {}
    try:
        for t in all_tasks(queue) if queue else []:
            if t.get("recurring"):
                cur_due[str(t.get("id"))] = _due_str(t.get("due"))
    except Exception:  # noqa: BLE001 — the cache is advisory
        cur_due = {}
    files = []
    for d in _dirs(root):
        try:
            files += [f for f in d.glob("*.json") if f.name != "panes.json"]
        except OSError:
            pass
    panes = pane_numbers(root)
    pin_names, pin_sids = _pins()
    for f in files:
        here = f.parent
        try:
            rec = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        tid = str(rec.get("task_id") or f.stem)
        state, ts = "idle", 0
        try:
            s, t = (here / f"{tid}.state").read_text().split()[:2]
            state, ts = s, int(t)
        except (OSError, ValueError):
            pass
        if state in ("released", "done") and now - ts > RELEASED_TTL:
            _forget(tid, here)   # kept its top slot for a day; JM never closed it
            continue
        rd = _due_str(rec.get("due"))
        if rd and cur_due.get(tid) and rd < cur_due[tid]:
            if here == root:
                _detach(rec, tid, root)
            _forget(tid, here)   # a recurring card rolled past this claim's occurrence
            continue
        try:
            rec["toggl_entry_id"] = int(json.loads((here / f"{tid}.timer").read_text()).get("entry_id"))
        except (OSError, ValueError, TypeError):
            rec["toggl_entry_id"] = None
        if tid in out and out[tid]["state_ts"] >= ts:
            continue   # the same card claimed on two hosts: the newer state wins
        rec["state"] = state
        rec["state_ts"] = ts
        rec["working"] = state == "working" and now - ts < STALE_SECS
        # A released claim's session is gone or elsewhere: no pane number. A
        # done one keeps it while its session is still numbered, so dtd draws
        # "6✅" and JM can see which tab finished it (2026-10-22).
        rec["done"] = state == "done"
        rec["pane"] = None if state == "released" else panes.get(str(rec.get("session", "")))
        rec["pin"] = (None if state == "released" else
                      pin_sids.get(str(rec.get("session", "")))
                      or (rec.get("tmux") if rec.get("tmux") in pin_names else None))
        out[tid] = rec
    return out


def working_ids(root: Path = CLAIMS_DIR, now: float | None = None) -> set[str]:
    return {tid for tid, r in load(root, now).items() if r["working"]}


# --- turn notes (2026-10-25) -----------------------------------------------
# "when the agent finishes a turn on a claimed task, give a two sentence
# summary from the perspective of the LLM (with demon icon) in task notes, so I
# have more context." The Stop hook runs `note` detached; it reads the turn out
# of the transcript, has Haiku write two first-person sentences, and posts them
# as a Todoist comment ("notes" in Todoist's API) prefixed 😈. dtd's details
# screen shows the newest comments.
NOTE_PREFIX = "😈 "
NOTE_KEY_FILE = Path.home() / ".config" / "anthropic" / "key"
NOTE_MODEL = "claude-haiku-4-5-20251001"
NOTE_MAX_CHARS = 6000   # of turn text handed to the summarizer


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or []
                     if isinstance(b, dict) and b.get("type") == "text")


def turn_text(transcript: Path) -> tuple[str, str, list[str]]:
    """(prompt, reply, tools) for the last turn: the last real user prompt,
    every assistant text block after it, and the tools it called."""
    try:
        lines = transcript.read_text(errors="replace").splitlines()
    except OSError:
        return "", "", []
    entries = []
    for l in lines:
        try:
            e = json.loads(l)
        except ValueError:
            continue
        if e.get("type") in ("user", "assistant") and not e.get("isSidechain"):
            entries.append(e)
    start = None
    for i in range(len(entries) - 1, -1, -1):
        e = entries[i]
        c = (e.get("message") or {}).get("content")
        if e["type"] == "user" and not e.get("isMeta") and (
                isinstance(c, str) or any(isinstance(b, dict) and b.get("type") == "text" for b in c or [])):
            start = i
            break
    if start is None:
        return "", "", []
    prompt = _text_of(entries[start]["message"]["content"]).strip()
    reply, tools = [], []
    for e in entries[start + 1:]:
        if e["type"] != "assistant":
            continue
        for b in (e.get("message") or {}).get("content") or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and b.get("text", "").strip():
                reply.append(b["text"].strip())
            elif b.get("type") == "tool_use":
                inp = b.get("input") or {}
                hint = inp.get("description") or inp.get("file_path") or ""
                tools.append(f"{b.get('name')}: {hint}"[:120])
    return prompt, "\n\n".join(reply), tools


def note_prompt(task: str, prompt: str, reply: str, tools: list[str]) -> str:
    body = (f"User's request:\n{prompt[:1500]}\n\nTools used:\n" + "\n".join(tools[-40:])
            + f"\n\nYour final reply:\n{reply}")[:NOTE_MAX_CHARS]
    return ("You are the AI coding agent that just finished a turn of work on the task "
            f"\"{task}\". Write exactly two sentences, first person (\"I ...\"), "
            "saying what you did and where it stands (done, blocked, or what is next). "
            "Concrete: name files, numbers or outcomes. No preamble, no quotes, under 60 words.\n\n"
            + body)


def summarize(text: str) -> str | None:
    """Haiku via the API (~1s), else `claude -p --model haiku` (thread_translator's pattern)."""
    out = None
    try:
        import anthropic
        resp = anthropic.Anthropic(api_key=NOTE_KEY_FILE.read_text().strip()).messages.create(
            model=NOTE_MODEL, max_tokens=200, messages=[{"role": "user", "content": text}])
        out = resp.content[0].text
    except Exception:  # noqa: BLE001
        import shutil
        import subprocess
        cli = shutil.which("claude") or str(Path.home() / ".local/bin/claude")
        try:
            r = subprocess.run([cli, "-p", "--model", "haiku", text], capture_output=True,
                               text=True, timeout=120, cwd="/tmp",
                               env={**os.environ, "DTD_NOTE_CHILD": "1"})
            out = r.stdout if r.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            out = None
    out = " ".join((out or "").split()).strip().strip('"')
    if not out or "Not logged in" in out:
        return None
    return out


def note_targets(session: str, root: Path = CLAIMS_DIR) -> list[str]:
    """Held tasks plus any this turn marked done; consumes the done queue."""
    pend = root / "by-session" / f"{session}.note"
    try:
        queued = pend.read_text().split()
        pend.unlink()
    except OSError:
        queued = []
    return list(dict.fromkeys(held(session, root) + queued))


def note_turn(payload: str, root: Path = CLAIMS_DIR, post=None, summarizer=summarize) -> list[str]:
    try:
        j = json.loads(payload or "{}")
    except ValueError:
        return []
    session = j.get("session_id") or ""
    if not session or j.get("stop_hook_active"):
        return []
    tids = note_targets(session, root)
    if not tids:
        return []
    prompt, reply, tools = turn_text(Path(j.get("transcript_path") or "/nonexistent"))
    reply = (j.get("last_assistant_message") or "").strip() if not reply else reply
    if not reply and not tools:
        return []
    if post is None:
        sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
        import todoist
        post = todoist.add_comment
    claims = load(root)
    posted = []
    for tid in tids:
        task = (claims.get(tid) or {}).get("task", "")
        s = summarizer(note_prompt(task, prompt, reply, tools))
        if not s:
            continue
        try:
            post(tid, NOTE_PREFIX + s)
            posted.append(tid)
        except Exception:  # noqa: BLE001
            pass
    return posted


# --- task matching ---------------------------------------------------------
def _did():
    spec = importlib.util.spec_from_file_location(
        "did_fast_for_claims", Path(__file__).resolve().parent / "did-fast.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["did_fast_for_claims"] = mod
    spec.loader.exec_module(mod)
    return mod


def all_tasks(tq: dict) -> list[dict]:
    seen, out = set(), []
    for sec in tq.values():
        if not isinstance(sec, list):
            continue
        for t in sec:
            if isinstance(t, dict) and t.get("id") and t["id"] not in seen:
                seen.add(t["id"])
                out.append(t)
    return out


def _dtd_codes():
    lib = str(Path.home() / "i446-monorepo" / "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    import dtd_codes
    return dtd_codes


DTD_ORDER_FILE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "jm" / "dtd-order.json"
ROW_MAX_AGE = 6 * 3600   # an older render is not what JM is looking at


def row_task_id(n: int, path: Path = DTD_ORDER_FILE, now: float | None = None) -> str | None:
    """Task id on row n of dtd's latest render (1 = top), or None. The list
    generator writes the order on every render (2026-10-24), so "/d 5" means
    whatever row 5 shows now, not anything stored on the task."""
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    ids = d.get("ids") or []
    if (now or time.time()) - float(d.get("ts", 0)) > ROW_MAX_AGE or not 1 <= n <= len(ids):
        return None
    return str(ids[n - 1]) or None


def candidates(query: str, tasks: list[dict], df) -> list[dict]:
    """Ranked matches: a dtd row number, exact id, then substring of the
    cleaned name, then did-fast's word-overlap matcher."""
    q = query.strip().lower()
    if q.isdigit() and len(q) <= 3:
        # A row number never falls through to name matching: "5" would
        # otherwise fuzzy-match whatever task happens to contain a 5.
        tid = row_task_id(int(q))
        return [t for t in tasks if str(t["id"]) == tid] if tid else []
    for t in tasks:
        if str(t["id"]).lower() == q:
            return [t]
    # A dtd code (2026-11-15: the two letters dtd leads each row with, in
    # place of the row number). Resolved against the maps the running dtds
    # published (lib/dtd_codes.lookup), so it means the row JM is looking at,
    # whichever host drew it; two dtds that drew the code on different tasks
    # come back as two candidates and the caller asks. Before name matching:
    # `ii` is the ibx i9 card, not the shortest name containing "ii". A
    # two-character card name is its own code.
    ids = _dtd_codes().lookup(q, tasks)
    if ids:
        return [t for tid in ids for t in tasks if str(t["id"]) == tid]
    # Hyphens and spaces are one separator (2026-11-01: `/d 1-i446`, the
    # skill's name, missed the `1 i446` card and substring-matched
    # `1-i446 #14: ...` instead).
    sep = lambda s: __import__("re").sub(r"[\s\-]+", " ", s)
    q = sep(q)
    clean = lambda t: sep(df.ANNOT_RE.sub("", t.get("content", "")).strip().lower())
    exact = [t for t in tasks if clean(t) == q]
    if exact:
        return exact
    subs = [t for t in tasks if q in clean(t)]
    if subs:
        return sorted(subs, key=lambda t: len(clean(t)))
    best = df.match_todoist_task(query, tasks)
    return [best] if best else []


def push() -> None:
    """Mirror the store to Ix now (scripts/agent-claims-push.sh), detached."""
    import subprocess
    try:
        subprocess.Popen([str(Path.home() / "i446-monorepo/scripts/agent-claims-push.sh")],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        pass


HOOK_RE = __import__("re").compile(r"^\s*/(?:d|dt|claim)(?:\s+(.*))?$", __import__("re").S)
# `/d 21 can you look at this?` (2026-10-28): a row number with the request
# run on after it, no colon. A URL's `https:` is not the task/request colon.
ROW_PREFIX_RE = __import__("re").compile(r"^(\d{1,3})\s+\S")
TASK_COLON_RE = __import__("re").compile(r":(?!//)")

# dtd sections that are "surfaced" (visible task rows). The 0neon/1neon/夜neon
# sections are habit cards, never what a Claude thread is working on.
SURFACED_SECTIONS = ("关键路径", "today")
BARE_D_MAX = 40


def surfaced_tasks(tq: dict) -> list[dict]:
    seen, out = set(), []
    for sec in SURFACED_SECTIONS:
        for t in tq.get(sec) or []:
            if isinstance(t, dict) and t.get("id") and t["id"] not in seen:
                seen.add(t["id"])
                out.append(t)
    return out


def bare_d_line(tasks: list[dict], df, tq: dict | None = None) -> str:
    """Context line for a bare `/d`: the surfaced dtd tasks with ids, plus
    the two commands the model can finish with. `tasks` is the fallback when
    the queue has no surfaced sections (tests, odd caches)."""
    rows = surfaced_tasks(tq) if tq is not None else []
    if not rows:
        rows = tasks
    opts = "; ".join(f"{t['id']}: {t.get('content', '')}" for t in rows[:BARE_D_MAX])
    return ("[claim hook] bare /d, nothing claimed yet. Decide what this THREAD as a whole "
            "is producing (not the latest message), then either claim the surfaced dtd task "
            "that IS that work: `python3 ~/i446-monorepo/tools/did/agent_claims.py claim <id>` "
            "or, if none fits, create it: `python3 ~/i446-monorepo/tools/did/agent_claims.py "
            "new \"<thread goal> (N) [N] @code\"`. Surfaced: " + (opts or "(none)"))


# `/d <mid cycle feedback>` (2026-12-08): literal angle brackets mean "you
# figure out which task this is; I'm sure one exists". Name matching would
# miss a paraphrase and then create a duplicate, so the hook claims nothing,
# never creates, and hands the model every open task to pick from.
FUZZY_RE = __import__("re").compile(r"^\s*<([^<>]+)>\s*(?::(?!//)\s*(.*))?$", __import__("re").S)
FUZZY_MAX = 250


def fuzzy_d_line(desc: str, tasks: list[dict], timer) -> str:
    cmd = "dt" if timer is True else ("d" if timer == "if_idle" else "claim")
    opts = "; ".join(f"{t['id']}: {t.get('content', '')}" for t in tasks[:FUZZY_MAX])
    return (f"[claim hook] fuzzy /d <{desc}>, nothing claimed yet. JM is highly certain an EXISTING "
            "task fits this description; it may be paraphrased, abbreviated, or name the person or "
            "deliverable differently. Pick the one task that IS this work and claim it: "
            f"`python3 ~/i446-monorepo/tools/did/agent_claims.py {cmd} <id>`, then confirm "
            "`😈 claimed: <task>`. Never create a task. If two fit equally, show them numbered "
            "and ask; if none fits, say so and list the 3 closest. Open tasks: " + (opts or "(none)"))


def new_task(content: str) -> dict:
    """`/d new <task>`: create it in Todoist, due today, and return it. An
    `@code` token becomes its label (like /todo). dtd's cache refresh runs
    detached, so the row appears on the next watcher reload without making
    the prompt wait for it."""
    import re
    import subprocess
    lib = str(Path.home() / "i446-monorepo" / "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    import todoist
    import task_context
    labels = task_context.map_labels(re.findall(r"(?:^|\s)@(\S+)", content))  # @embodied → 🖐️
    content = re.sub(r"(?:^|\s)@\S+", "", content).strip()
    task = todoist.create_task(content, labels=labels or None, due_string="today")
    try:
        subprocess.Popen(["python3", str(Path(__file__).resolve().parent / "did-fast.py"),
                          "--refresh-cache"], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass
    return task


def _timer_tools():
    base = Path(__file__).resolve().parents[2]
    modules = []
    for name, path in (("tg_for_claims", base / "tools/tg/tg-fast.py"),
                       ("toggl_for_claims", base / "mcp/toggl_server/toggl_cli.py")):
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)
    return modules


def running_timer():
    """The running Toggl entry, LIVE (None when idle). Used by /d's start-if-idle
    check: the shared cache can lag a timer JM just started on the phone, and a
    stale "idle" would replace it. User-bucket read (30/hr)."""
    _tg, cli = _timer_tools()
    return cli.toggl_api.get_current()


def start_task_timer(task: dict, stop: bool = True) -> str:
    """Switch to the resolved task, never parse its title as a /tg command.
    stop=False (/d start-if-idle, 2026-11-30) skips the explicit stop of the
    running entry: the caller has just seen none."""
    import contextlib
    import io

    tg, cli = _timer_tools()
    tid = str(task["id"])
    current = cli.toggl_api.get_current_cached()
    linked = timer_link(tid, root=CLAIMS_DIR)
    if current and linked and str(current["id"]) == str(linked["entry_id"]):
        return f"Timer already running: {current.get('description', '')}"

    clean = " ".join(_did().ANNOT_RE.sub("", task.get("content", "")).replace("😈", "").split())
    if not clean:
        raise ValueError("the task has no timer description")
    labels = [label for label in task.get("labels", []) if label in cli.PROJECT_MAP]
    if not re.search(r"@\w+", clean) and len(labels) == 1:
        clean += f" @{labels[0]}"
    desc, project, tags = tg.resolve(clean)
    args = [desc, project, *tags, "--task", tid]
    due = _due_str(task.get("due"))
    if due:
        args += ["--due", due]
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        if stop:
            cli.cmd_stop([])
            output.seek(0)
            output.truncate()
        cli.cmd_start(args)
    current = cli.toggl_api.get_current_cached()
    if not current:
        raise RuntimeError("Toggl did not return a running timer after start")
    if not link_timer(tid, current["id"], due, desc, root=CLAIMS_DIR):
        raise RuntimeError("the running timer could not be linked to the task")
    return output.getvalue().strip()


def _hook_claim(task: dict, session: str, *, timer, created: bool = False) -> str:
    """timer: True = /dt (always switch), "if_idle" = /d (start only when no
    Toggl timer is running, 2026-11-30: "/d also claims the timer IF it is not
    currently active"), False = claim only."""
    rec = claim(task, session)
    prefix = "created and 😈 claimed" if created else "😈 claimed"
    out = f"[claim hook] {prefix}: {rec['task']} (id {rec['task_id']})."
    if timer == "if_idle":
        try:
            current = running_timer()
        except Exception as e:  # quota (30/hr), network, import: never fail the claim
            current = None
            out += f" Couldn't check Toggl ({e}); timer left alone."
        else:
            if current:
                out += f" Timer left running: {current.get('description', '')}."
            else:
                try:
                    out += " No timer was running; " + start_task_timer(task, stop=False)
                except (OSError, RuntimeError, ValueError, ImportError) as e:
                    out += f" Timer failed: {e}. The claim is held; report the timer failure."
    elif timer:
        try:
            out += " " + start_task_timer(task)
        except (OSError, RuntimeError, ValueError, ImportError) as e:
            out += f" Timer failed: {e}. The claim is held; report the timer failure."
    push()
    _retitle(session)
    return out + " Already done; don't create, claim, or start the timer again."


VALUE_RE = __import__("re").compile(r"^\s*\[(\d+)\]\s*$")
# Skills that claim their own dtd card while they run, as if the prompt were
# `/d <task>`. Never creates: if the card is already gone (done), nothing is
# claimed. Skills in SKILL_RELEASES close the card themselves and then release
# the claim; the rest have a manual part (a survey, a form, a review JM
# finishes), so they keep the claim and JM completes the card in dtd.
# Keep scripts/agent-claim-hook.sh's prefilter in sync (a test enforces it);
# /1-i446's skill-claims check flags new skills that look like they belong here.
SKILL_CLAIMS = {
    "0t": "0t", "0g": "0g", "notes": "notes", "早餐": "早餐",
    "1s": "1s", "1g": "1g", "1s897": "1 s897", "1hcmc": "1 hcmc", "1hcb": "1 hcb",
    "1i9": "1 i9", "1m5x2": "1 m5x2", "xk887": "1 xk88", "1-1n": "1 -1n", "1-2g": "1 -2g",
    "f695": "1 f695", "2n": "2n checksum", "3s": "3s", "moralaudit": "moral audit",
    "2026-4g-checkin": "4g checkin", "1-i446": "1 i446", "1hcme": "1 hcme",
    "1f693": "1 f693", "ibxi9": "ibx i9", "ibxm5x2": "ibx m5x2", "2hci": "2 hci",
    "2n1": "5^2 1 n efficiency clearance", "1cal": "1 cal", "3xk87": "3 xk87",
    "1hpm": "1 hpm",
}
# Skills whose flow closes the card and then releases the claim itself.
# (/xk887's survey closes '1 xk88' from its own cmux tab after the skill's
# turn is over, so the skill can't release; it stays a keeper.)
SKILL_RELEASES = {"0t", "notes", "0g", "早餐", "1i9", "1m5x2", "1hcme", "1hcmc", "1-2g", "2hci", "2n1",
                  "1s897", "1-1n"}
# Skills JM decided NOT to link (2026-10-11), so /1-i446 stops asking.
SKILL_NO_CLAIM = {
    "2neon": "status/audit/sync over every 5^2₦ card; it performs none of them",
    "s": "/salat alias; the '1s' card is the weekly review",
    "s897": "people-db editor; the 's897' / '1 s897' cards are social time and the weekly review",
    "mealplan": "only the planning half of '1 groceries'",
    "ibx0": "closes 8 inbox cards; a session holds one claim",
    "ate": "/早餐 already covers the 早餐 card",
    "inkwelltodo": "files and claims one task per note item itself",
    "closeshell": "hand-off memo at terminal close; it files cards, it is not one",
    "caf": "quick-add to hcbi like /out; no card",
    "hiit": "writes the future-fit count to hcbi; the daily 'hiit' card is /did hiit or /n hiit",
}
SKILL_RE = __import__("re").compile(
    r"^\s*/(" + "|".join(map(__import__("re").escape, SKILL_CLAIMS)) + r")(?:\s.*)?$", __import__("re").S)
_POINTS_RE = __import__("re").compile(r"\s*\[\d+\]")


def set_value(session: str, n: int, root: Path | None = None) -> str:
    """A bare `[N]` while this session holds a claim is the claimed task's
    VALUE (opportunity), not a completion: write it onto the Todoist task so
    dtd's ⌥↵ credits it when JM finishes. Never logs points (2026-10-05: a
    bare [200] got logged as +200 immediately)."""
    root = root or CLAIMS_DIR
    try:
        tid = held(session, root)[0]
    except IndexError:
        return ""   # no claim: leave the prompt to the model
    import subprocess
    lib = str(Path.home() / "i446-monorepo" / "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    import todoist
    try:
        content = (todoist.get_task(tid) or {}).get("content", "")
        new = _POINTS_RE.sub("", content).rstrip() + f" [{n}]"
        todoist._request("POST", f"/tasks/{tid}", {"content": new})
    except Exception as e:
        return f"[claim hook] couldn't set [{n}] on the claimed task ({e}). Do NOT log points."
    try:
        subprocess.Popen(["python3", str(Path(__file__).resolve().parent / "did-fast.py"),
                          "--refresh-cache"], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass
    return (f"[claim hook] set value [{n}] on the claimed task: {new}. This is the task's "
            "value (opportunity), NOT a completion: do NOT log points or run /did. "
            "JM credits it by completing the task in dtd (⌥↵).")


_CMD_NAME_RE = __import__("re").compile(r"<command-name>\s*(/[^<\s]+)\s*</command-name>")
_CMD_ARGS_RE = __import__("re").compile(r"<command-args>(.*?)</command-args>", __import__("re").S)


def _unwrap_command(prompt: str) -> str:
    """A slash command can reach UserPromptSubmit wrapped as
    `<command-message>..</command-message><command-name>/notes</command-name>
    <command-args>..</command-args>` rather than the typed `/notes ...`
    (2026-10-07: `/notes` ran without claiming its card). Rebuild the typed
    form so HOOK_RE / SKILL_RE see `/name args`."""
    m = _CMD_NAME_RE.search(prompt)
    if not m:
        return prompt
    a = _CMD_ARGS_RE.search(prompt)
    args = (a.group(1).strip() if a else "")
    return f"{m.group(1)} {args}".rstrip()


_NEW_TASK_MARK_RE = __import__("re").compile(r"\[\d+\]|(?:^|\s)@\S")


def _runon_code(query: str, tasks: list[dict], df) -> str:
    """The dtd code leading `query` when the rest of the line is a request
    ('' otherwise). All of these must hold:
      - the first word is a code some running dtd published on a task in the
        queue (no recomputed fallback: with no dtd running a prose first word
        like "on" would land on a code JM never saw);
      - the line carries no `[N]` or `@label`, JM's new-task form
        (`/d on call rota [3] @i9` stays a task name);
      - the whole line is not itself a task's name (exact or substring, with
        candidates()' hyphen/space folding), so `/d on call` still reaches the
        "on-call handoff" card."""
    first, _, rest = query.strip().partition(" ")
    first = first.lower()
    if not rest.strip() or _NEW_TASK_MARK_RE.search(query):
        return ""
    dc = _dtd_codes()
    if not dc.is_code(first):
        return ""
    pub = getattr(dc, "published", None)
    if pub is not None and not pub():
        return ""
    if not dc.lookup(first, tasks):
        return ""
    sep = lambda x: __import__("re").sub(r"[\s\-]+", " ", x)
    q = sep(query.strip().lower())
    if any(q in sep(df.ANNOT_RE.sub("", t.get("content", "")).strip().lower()) for t in tasks):
        return ""
    return first


def hook(payload: str) -> str:
    """UserPromptSubmit fast path for `/d <task>[: request]` (and /claim):
    claim before the model even starts, so dtd shows it in ~1s instead of
    after the model has read the skill. Returns the line injected into the
    model's context ('' = not a claim prompt). The skill sees it and skips
    its own claim call."""
    try:
        d = json.loads(payload)
    except ValueError:
        return ""
    prompt = _unwrap_command(d.get("prompt") or "")
    session = d.get("session_id") or os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    v = VALUE_RE.match(prompt)
    if v and session:
        return set_value(session, int(v.group(1)))
    sk = SKILL_RE.match(prompt)
    if sk and session:
        # Exact card name only: no substring / word-overlap fallback, so a
        # weekly or quarterly card that isn't on today's list claims nothing
        # rather than some look-alike (2026-10-11).
        df = _did()
        want = SKILL_CLAIMS[sk.group(1)].lower()
        cands = [t for t in all_tasks(df.load_task_queue())
                 if " ".join(df.ANNOT_RE.sub("", t.get("content", "")).split()).lower() == want]
        if len(cands) != 1:
            return ""
        rec = claim(cands[0], session)
        push()
        _retitle(session)
        tail = ("the skill releases the claim when it closes the card." if sk.group(1) in SKILL_RELEASES
                else "it has a manual part: leave the card open and the claim held; JM completes it in dtd.")
        return f"[claim hook] 😈 claimed: {rec['task']} (id {rec['task_id']}) for /{sk.group(1)}; {tail}"
    m = HOOK_RE.match(prompt)
    if not m or not session:
        return ""
    first = prompt.lstrip().split(None, 1)[0]
    timer = True if first == "/dt" else ("if_idle" if first == "/d" else False)
    arg = (m.group(1) or "").strip()
    # The task is the first line, up to a colon. Anything after (a `:` or a
    # newline) is the request: `/d work offline sync` + a pasted /bug
    # paragraph used to become one long query that matched nothing and was
    # created as a new task (2026-10-22).
    query = TASK_COLON_RE.split(arg.split("\n", 1)[0], 1)[0].strip()
    fz = FUZZY_RE.match(arg.split("\n", 1)[0])
    if fz:
        return fuzzy_d_line(fz.group(1).strip(), all_tasks(_did().load_task_queue()), timer)
    if query.lower() in ("off", "release", "done"):
        release(session)
        push()
        return "[claim hook] released this session's claim."
    df = _did()
    if not query:
        # Bare `/d` (2026-10-19): the task is whatever this THREAD is
        # accomplishing, which only the model knows. Hand it the surfaced
        # list with ids so it can pick (one claim call) or create (one new
        # call) without a second round trip; claim nothing here.
        tq = df.load_task_queue()
        line = bare_d_line(all_tasks(tq), df, tq)
        if timer is True:
            line = (line.replace("bare /d,", "bare /dt,")
                    .replace("agent_claims.py claim <id>", "agent_claims.py dt <id>")
                    .replace('new "<thread goal>', 'dt new "<thread goal>'))
            line += " /dt also starts the selected task's Toggl timer."
        return line
    explicit_new = query.lower().startswith("new ")
    tasks = [] if explicit_new else all_tasks(df.load_task_queue())
    row = None if explicit_new else ROW_PREFIX_RE.match(query)
    if row and not any(query.lower() in df.ANNOT_RE.sub("", t.get("content", "")).lower() for t in tasks):
        # A leading number is the dtd row unless the whole line names a
        # task ("1 hpm"); the rest is the request, never a new task's name.
        query = row.group(1)
    by_code = ""
    if not explicit_new and not row:
        # `/d mt ok I want to migrate ...` (2026-11-23): a leading dtd code
        # followed by words is that row plus a request, the colon optional,
        # as for a row number. Before this the whole line became the query,
        # matched nothing and was created as a task.
        code = _runon_code(query, tasks, df)
        if code:
            by_code, query = code, code
    cands = [] if explicit_new else candidates(query, tasks, df)
    if not explicit_new and not cands and query.isdigit() and len(query) <= 3:
        # "/d 5" with no row 5 in a fresh render: never create a task named "5".
        return (f"[claim hook] no dtd row {query} in the latest render (dtd closed, "
                "or the list is shorter); nothing claimed.")
    if not explicit_new and not cands and _dtd_codes().is_code(query.strip().lower()):
        # "/d fb" with no row showing fb: a mistyped or stale code, never a
        # new task named "fb" (2026-11-15). `/d new fb` still creates one.
        return (f"[claim hook] no dtd row has the code {query.strip()!r} and no task is named that; "
                "nothing claimed.")
    if explicit_new or not cands:
        # No dtd match = new work: create it and claim (default since
        # 2026-10-06, "that should be the default behavior"). `/d new` stays
        # as the explicit form for a name that WOULD match something old.
        name = query[4:].strip() if explicit_new else query
        if not name:
            return ""
        try:
            task = new_task(name)
        except Exception as e:
            return f"[claim hook] couldn't create {name!r} in Todoist ({e}); nothing claimed."
        return _hook_claim(task, session, timer=timer, created=True)
    if len(cands) > 1:
        opts = "; ".join(f"{t['id']}: {t.get('content', '')}" for t in cands[:5])
        tail = (" After selection, run `python3 ~/code/i446/tools/did/agent_claims.py dt <id>`."
                if timer is True else "")
        return f"[claim hook] ambiguous, nothing claimed. Candidates: {opts}" + tail
    line = _hook_claim(cands[0], session, timer=timer)
    if by_code:
        line += (f" Matched by the leading dtd code {by_code!r}; the rest of the line is the request"
                 " (a new task that starts with those letters needs `/d new ...`).")
    return line


# --- auto-claim (2026-11-14) -------------------------------------------------
# "using /d for linking chat sessions to tasks ... seems pretty manual": a
# session's FIRST ordinary prompt is matched to a dtd task by Haiku and claimed,
# so /d becomes the override for a wrong guess rather than the ritual. Match
# only, never create: a first prompt is often a question, and a wrong new
# Todoist task costs more than a missed claim (JM still has `/d new`). The
# zsh hook gates it to interactive cc sessions (CC_SESSION) and runs it once
# per session: the .auto marker is written FIRST, so a Haiku failure or a
# no-match never retries on the next prompt.
AUTOCLAIM_PROMPT_MAX = 600
AUTOCLAIM_MODEL = "claude-haiku-4-5-20251001"


def _auto_marker(session: str, root: Path) -> Path:
    return root / "by-session" / f"{session}.auto"


def _transcript_user_turns(path: str, limit: int = 3) -> int:
    """Human user turns already in the transcript, capped at `limit`. A fork
    (--fork-session) or an in-session /resume carries the whole conversation
    under a new sid: its first prompt here is mid-thread, not a new one."""
    n = 0
    try:
        with open(path, "rb") as f:
            for line in f:
                if b'"type":"user"' in line and b'"tool_result"' not in line:
                    n += 1
                    if n >= limit:
                        break
    except OSError:
        pass
    return n


def _task_queue() -> dict:
    """dtd's task cache, read straight from the file: importing did-fast costs
    ~1 s cold, too much for a synchronous UserPromptSubmit hook."""
    sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
    import state_paths
    try:
        return json.loads(Path(state_paths.TASK_QUEUE).read_text())
    except (OSError, ValueError):
        return {}


def _haiku_match(prompt: str, cands: list[dict]) -> str | None:
    """The id of the one candidate this prompt is clearly work on, else None.
    No retries and a 6 s cap: the user's prompt waits on this call."""
    try:
        import anthropic
        spec = importlib.util.spec_from_file_location("dtd_shorten_for_claims",
                                                      Path(__file__).resolve().parent / "shorten.py")
        sh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sh)
        key = sh._api_key()
        client = anthropic.Anthropic(api_key=key, max_retries=0, timeout=6) if key \
            else anthropic.Anthropic(max_retries=0, timeout=6)
        menu = "\n".join(f"{t['id']}: {t.get('content', '')}" for t in cands)
        resp = client.messages.create(
            model=AUTOCLAIM_MODEL, max_tokens=60,
            messages=[{"role": "user", "content": (
                "A Claude Code session just received its first prompt. Below is the user's "
                "open task list (id: task). If the prompt is clearly the user starting work on "
                "exactly one of these tasks (same deliverable, not merely the same topic), "
                "answer {\"match\": \"<id>\"}; otherwise answer {\"match\": null}. Questions, "
                "chat, and one-off lookups are null. JSON only.\n\n"
                f"Prompt:\n{prompt}\n\nTasks:\n{menu}")}],
        )
        text = resp.content[0].text.strip()
        m = __import__("re").search(r"\{.*\}", text, __import__("re").S)
        tid = json.loads(m.group(0)).get("match") if m else None
        return str(tid) if tid else None
    except Exception:
        return None


def autoclaim(payload: str, compute=None) -> str:
    """UserPromptSubmit: match this session's first prompt to a dtd task and
    claim it. Returns the context line for the model ('' = nothing claimed)."""
    try:
        d = json.loads(payload)
    except ValueError:
        return ""
    session = d.get("session_id") or ""
    prompt = _unwrap_command(d.get("prompt") or "").strip()
    if not session or not prompt or prompt.startswith("/") or VALUE_RE.match(prompt):
        return ""
    root = CLAIMS_DIR
    if held(session, root):
        return ""
    marker = _auto_marker(session, root)
    if marker.exists():
        return ""
    _write(marker, f"{int(time.time())}\n")
    tp = d.get("transcript_path") or ""
    if tp and _transcript_user_turns(tp) > 1:
        return ""
    tq = _task_queue()
    cands = surfaced_tasks(tq) or all_tasks(tq)
    cands = [t for t in cands if not str(t.get("content", "")).lstrip().startswith("😈")]
    if not cands:
        return ""
    tid = (compute or _haiku_match)(prompt[:AUTOCLAIM_PROMPT_MAX], cands[:BARE_D_MAX])
    task = next((t for t in cands if str(t.get("id")) == str(tid)), None) if tid else None
    if not task:
        return ""
    rec = claim(task, session)
    push()
    _retitle(session)
    return (f"[claim hook] 😈 auto-claimed: {rec['task']} (id {rec['task_id']}) from this first "
            "prompt. Wrong task? `/d off` or `/d <task>`; otherwise nothing to do.")


def _retitle(session: str, target: str | None = None) -> None:
    """Push the session's tiers onto its tab (tools/cs/title_tiers.py: the
    initial on @init, "<initial> <short>" on @tab / the cmux tab), generating a
    missing initial. `target` names the tmux session when the caller is not
    inside it. Detached: the hook returns at once."""
    if not session:
        return
    cmd = ["python3", str(Path.home() / "i446-monorepo" / "tools" / "cs" / "title_tiers.py"),
           "apply", session, "--generate"]
    if target:
        cmd += ["--target", target]
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    cmd, rest = argv[0], " ".join(argv[1:]).strip()
    if cmd == "note":
        note_turn(sys.stdin.read())
        return 0
    if cmd == "hook":
        out = hook(sys.stdin.read())
        if out:
            print(out)
        return 0
    if cmd == "regrab":
        out = regrab(sys.stdin.read())
        if out:
            push()
            print(out)
        return 0
    if cmd == "autoclaim":
        out = autoclaim(sys.stdin.read())
        if out:
            print(out)
        return 0
    if cmd == "unpin":   # dtd ⌥↓: these rows go back to their regular spot
        print(json.dumps(unpin(argv[1:])))
        return 0
    if cmd == "fin":   # did-fast on another host closed a task held here
        acted = fin_holders(rest) if rest else []
        if rest:
            clear_task(rest)
        print(json.dumps({"ok": True, "fin": acted}))
        return 0
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if cmd == "list":
        print(json.dumps(load(), ensure_ascii=False, indent=2))
        return 0
    if not session:
        print(json.dumps({"ok": False, "error": "no CLAUDE_CODE_SESSION_ID; run inside Claude"}))
        return 1
    if cmd in ("dt", "d"):   # `d`: claim as `/d` does, timer only if none runs
        out = hook(json.dumps({"session_id": session, "prompt": f"/{cmd} {rest}".rstrip()}))
        print(out)
        return 1 if "Timer failed:" in out else 0
    if cmd == "release":
        print(json.dumps({"ok": True, "released": release(session)}))
        push()
        return 0
    also = False
    if cmd == "claim" and rest.startswith("--also "):
        also, rest = True, rest[len("--also "):].strip()
    if cmd == "done":
        ids = None
        if rest:
            if rest in load():
                ids = [rest]
            else:
                df = _did()
                c = candidates(rest, all_tasks(df.load_task_queue()), df)
                if len(c) != 1:
                    print(json.dumps({"ok": False, "error": f"{len(c)} tasks match {rest!r}"}, ensure_ascii=False))
                    return 2
                ids = [str(c[0]["id"])]
        done = mark_done(session, ids)
        push()
        print(json.dumps({"ok": True, "done": done}))
        return 0
    if cmd == "waiting":
        if not rest:
            print(json.dumps({"ok": False, "error": "usage: waiting <task id | query> (one task; `release` hands back all)"}))
            return 1
        if rest in load():
            ids = [rest]
        else:
            df = _did()
            c = candidates(rest, all_tasks(df.load_task_queue()), df)
            if len(c) != 1:
                print(json.dumps({"ok": False, "error": f"{len(c)} tasks match {rest!r}"}, ensure_ascii=False))
                return 2
            ids = [str(c[0]["id"])]
        waiting = mark_waiting(session, ids)
        push()
        print(json.dumps({"ok": bool(waiting), "waiting": waiting}))
        return 0 if waiting else 2
    if cmd == "new" and rest:
        rec = claim(new_task(rest), session)
        push()
        _retitle(session)
        print(json.dumps({"ok": True, **rec}, ensure_ascii=False))
        return 0
    if cmd != "claim" or not rest:
        print(json.dumps({"ok": False, "error": "usage: claim <query> | release | list"}))
        return 1
    df = _did()
    tasks = all_tasks(df.load_task_queue())
    cands = candidates(rest, tasks, df)
    if not cands:
        print(json.dumps({"ok": False, "error": f"no task matches {rest!r}"}, ensure_ascii=False))
        return 2
    if len(cands) > 1:
        print(json.dumps({"ok": False, "ambiguous": [
            {"id": t["id"], "task": t.get("content", "")} for t in cands[:5]]},
            ensure_ascii=False))
        return 3
    rec = claim(cands[0], session, also=also)
    push()
    _retitle(session)
    print(json.dumps({"ok": True, **rec}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
