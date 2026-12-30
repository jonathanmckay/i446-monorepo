#!/usr/bin/env python3
"""-1g block-goal form: three optional lines, saved straight into the current
2-hour block without a Claude subprocess.

Opened by dtd's Enter on the `😈 -1g` ritual card (2026-10-16: "hitting enter
on that sort of task from dtd will open the form in that cmd line"). Each line
takes the same shorthand as /-1g: `@code` picks the domain, `{N}` the bonus
points (default {10}), `(N)` minutes; a `[N]`-only line is a plain todo, not a
block goal (the /-1g rule). Enter/Tab on the last line, Esc or ^S save; ^Q/^C
discard. All three blank = nothing written.

Save = the /-1g skill's steps, locally:
  1. append the goals under the current 地支 block of build-order.md ON IX
     (single writer, locked; off-ix callers delegate over ssh, falling back
     to an unlocked local write that Syncthing carries, same as did-fast)
  2. create the Todoist tasks (project 0g, labels #-1g + domain, p1, today)
  3. did-fast --refresh-cache (foreground), then --ritual -1g (closes the card)

--daily flips the form to 0g mode (2026-10-18: "0g should also go to a form
like -1g does from dtd"): same three lines, but goals land flush-left under
`## 0₲` (before `### 以后的目标`), a lone `[N]` is CONVERTED to `{N}` instead of
marking a plain todo (/0g rule, bug 2026-07-11: daily-goal points belong in the
0g column), default is {15}, and `@code` stays in the text. Save = the /0g
skill's steps, locally:
  1. append under ## 0₲ of build-order.md ON IX (same single-writer rule)
  2. scripts/0g_log.py — the set-time archive that survives the 04:00 reset
  3. scripts/0g-sync.py sync — the canonical MD→Todoist path (it owns the
     state file, labels and adopt/dedup; creating tasks here directly would
     let its cron double-create one completed before the next sync)
  4. did-fast "0g" (marks the 0₦ habit, closes the card) + --refresh-cache

Usage:
  python3 -1g-form.py                 # the -1g form
  python3 -1g-form.py --daily         # the 0g form
  python3 -1g-form.py --from-json f   # {"goals": ["...", "..."]} instead of the form
  python3 -1g-form.py --dry-run       # print what would be written, write nothing
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

LIB = Path.home() / "i446-monorepo" / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))
import neon_blocks as nb  # noqa: E402
import goal_history  # noqa: E402  -1g suggestion pool (0₲ + own history)
import dtd_hide  # noqa: E402  optimistic dtd row-hide (DTD_TASK_ID / DTD_HIDE_IDS_FILE)
import form_detach  # noqa: E402  header repaint request for the detached child

DID_FAST = Path.home() / "i446-monorepo" / "tools" / "did" / "did-fast.py"
ZEROG_SYNC = Path.home() / "i446-monorepo" / "scripts" / "0g-sync.py"
ZEROG_LOG = Path.home() / "i446-monorepo" / "scripts" / "0g_log.py"
TODOIST_TOKEN_FILE = Path.home() / ".config" / "todoist" / "token"
GOALS_PROJECT = "6XfvCQ3p8Gq6fhGR"   # Todoist project "0g"
GOAL_LABEL = "#-1g"
FIELDS = ["goal 1", "goal 2", "goal 3"]


def _local_hour() -> int:
    try:
        import daytime
        return daytime.local_now().hour
    except Exception:  # noqa: BLE001
        import datetime as dt
        return dt.datetime.now().hour


def _on_ix() -> bool:
    import socket
    host = socket.gethostname().lower()
    return host in ("ix", "ix.local") or host.startswith("ix.") or "mac-mini" in host


def plan(lines: list[str], block: str) -> dict:
    """Pure: the three typed lines -> what gets written where.
    {"goals": [{"text", "domain"}], "todos": [{"text", "domain"}]}"""
    goals, todos = [], []
    for line in lines:
        for item in nb.parse_goals_text(line or ""):
            text, dom = nb.split_goal_domain(item, block)
            if not text:
                continue
            if nb.is_plain_todo(text):
                todos.append({"text": text, "domain": dom})
            else:
                goals.append({"text": nb.ensure_goal_points(text), "domain": dom})
    return {"goals": goals, "todos": todos}


_BRACE_RE = re.compile(r"\{\d+\}")
_SQUARE_RE = re.compile(r"\[(\d+)\]")


def plan_daily(lines: list[str]) -> list[str]:
    """Pure: the typed lines -> 0₲ goal texts. Every line is a goal — no
    plain-todo split: /0g converts a lone [N] to {N} because daily-goal points
    belong in the 0g column (bug 2026-07-11). @code stays in the text;
    0g-sync's own label detection reads it from the MD line."""
    goals = []
    for line in lines:
        for item in nb.parse_goals_text(line or ""):
            if not _BRACE_RE.search(item):
                item = _SQUARE_RE.sub(r"{\1}", item)
            goals.append(nb.ensure_goal_points(item, default=15))
    return goals


# zerog_prefill / _goal_key live in lib/neon_blocks.py since 2026-11-09 so
# dtd's list generator can show the same prefill on the 😈 -1g card.
_TRAILING_POINTS_RE = nb._TRAILING_POINTS_RE
_goal_key = nb._goal_key
zerog_prefill = nb.zerog_prefill


RECOVERY_DIR = Path.home() / ".cache" / "1g-form-recovery"


def _append_on_ix(block: str, goals: list[str], daily: bool = False) -> list[str]:
    """Append under `block` (or, daily, under ## 0₲) on ix's build-order (the
    single writer) and return the goals actually added. Off-ix, delegate over
    ssh; if ix is unreachable raise -- NEVER fall back to a local write: ix's
    goal-less copy would sync back over it the moment --ritual's own ssh stamp
    succeeds (the 2026-08-11 clobber). The caller dumps the goals to
    RECOVERY_DIR instead, and the detached child retries (_append_or_wait)."""
    call = (f"nb.append_daily_goals({goals!r})" if daily
            else f"nb.append_block_goals({block!r}, {goals!r})")
    if _on_ix():
        return nb.append_daily_goals(goals) if daily else nb.append_block_goals(block, goals)
    py = (
        "import sys, json; sys.path.insert(0, '/Users/mckay/i446-monorepo/lib')\n"
        "import neon_blocks as nb\n"
        f"print(json.dumps({call}))\n"
    )
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                            "ix", "python3", "-"], input=py, capture_output=True,
                           text=True, timeout=20)
    except subprocess.TimeoutExpired:
        raise IxUnreachable("ssh ix failed: no answer in 20s") from None
    if r.returncode != 0:
        # 255 is ssh's own exit (no route, no DNS, refused, auth): the write
        # never started. Anything else is the remote python's verdict.
        kind = IxUnreachable if r.returncode == 255 else RuntimeError
        raise kind(f"ssh ix failed: {(r.stderr or '').strip()[-200:]}")
    return json.loads(r.stdout.strip().splitlines()[-1])


class IxUnreachable(RuntimeError):
    """ssh never reached ix, so nothing was written there: safe to try again."""


# 2026-12-29 12:27: Straylight's hotspot had dropped for six minutes. Both
# forms failed on their one ssh attempt, the goals went to RECOVERY_DIR, and
# nothing ever read that directory: the 0g goal was never written, the -1g
# goal was retyped by hand 24 minutes later. The detached child now keeps
# trying while ix is unreachable. Only the child waits (a foreground caller
# still fails at once), only for an unreachable ix (a refusal from ix's own
# python would repeat), and never past the block or the day the goals were
# for. JM_1G_RETRY_S / JM_1G_RETRY_EVERY_S override (tests, 0 = no retry).
RETRY_FOR = 30 * 60
RETRY_EVERY = 20


def _retry_window() -> float:
    if not os.environ.get(form_detach.ENV_PARENT):
        return 0.0
    try:
        return max(0.0, float(os.environ.get("JM_1G_RETRY_S", RETRY_FOR)))
    except ValueError:
        return float(RETRY_FOR)


def _local_day():
    try:
        import daytime
        return daytime.local_now().date()
    except Exception:  # noqa: BLE001
        import datetime as dt
        return dt.date.today()


def _append_or_wait(block: str, goals: list[str], lines: list[str], *,
                    daily: bool = False, out=sys.stdout) -> list[str]:
    """_append_on_ix, retried while ix is unreachable (see RETRY_FOR). The
    goals sit in a RECOVERY_DIR file for as long as they are unwritten; the
    file is removed once they land. An exception raised after the wait
    carries that file as `.recovery`."""
    def attempt() -> list[str]:
        return _append_on_ix("", goals, daily=True) if daily else _append_on_ix(block, goals)
    try:
        return attempt()
    except IxUnreachable as e:
        wait = _retry_window()
        if wait <= 0:
            raise
        last = e
    label = "0g" if daily else f"-1g → {block}"
    rec = _dump_recovery("0₲" if daily else block, lines)
    try:
        every = float(os.environ.get("JM_1G_RETRY_EVERY_S", RETRY_EVERY))
    except ValueError:
        every = float(RETRY_EVERY)
    day, mins = _local_day(), max(1, round(wait / 60))
    # No ✗ and no "failed": this is a wait, not yet an error (dtd_note_error).
    msg = (f"⏳ {label}: Ix unreachable, {len(goals)} goal(s) not written yet; "
           f"retrying for {mins} min, kept in {rec}")
    print(msg, file=out, flush=True)
    _hdr(msg)
    # Wall clock on purpose: a laptop asleep through the window wakes past the
    # deadline, makes the one attempt below, and stops.
    deadline = time.time() + wait
    while True:
        time.sleep(max(0.0, min(every, deadline - time.time())))
        why = None
        if daily and _local_day() != day:
            why = "the day ended"
        elif not daily and nb.current_block(_local_hour()) != block:
            why = f"block {block} ended"
        if why is None:
            try:
                added = attempt()
            except IxUnreachable as e:
                last = e
            except Exception as e:  # noqa: BLE001 -- ix answered and refused
                e.recovery = rec
                raise
            else:
                try:
                    rec.unlink()
                except OSError:
                    pass
                print(f"{label}: Ix back, goals written", file=out, flush=True)
                return added
            if time.time() < deadline:
                continue
            why = f"still unreachable after {mins} min"
        err = IxUnreachable(f"{last}; {why}")
        err.recovery = rec
        raise err


def _dump_recovery(block: str, lines: list[str]) -> Path:
    RECOVERY_DIR.mkdir(parents=True, exist_ok=True)
    import datetime as dt
    p = RECOVERY_DIR / f"{dt.datetime.now().isoformat(timespec='seconds')}.json"
    p.write_text(json.dumps({"block": block, "goals": lines}, ensure_ascii=False, indent=1))
    return p


LOG = Path.home() / ".cache" / "1g-form.log"


def _hdr(msg: str) -> None:
    """Show `msg` in dtd's header line when launched from dtd (DTD_HDR_FILE)."""
    hdr = os.environ.get("DTD_HDR_FILE")
    if hdr:
        try:
            Path(hdr).write_text(msg + "\n")
        except OSError:
            pass
        # Nothing watches the header file: from the detached child, once the
        # form is gone, ask fzf to repaint so "saved" shows without a keypress
        # (2026-11-17). Never while the form owns the screen.
        _pp = form_detach.parent_pid()
        if _pp and not form_detach.pid_alive(_pp):
            form_detach.poke_dtd()


def detach(lines: list[str], block: str, daily: bool = False) -> None:
    """Run save() in a detached child and return at once, so dtd's list is
    back on screen immediately instead of after ~5s of Todoist + Excel +
    cache refresh (user report 2026-10-17: "exiting the -1g dialog and
    getting back to dtd was a bit too slow"). The child reports into dtd's
    header via DTD_HDR_FILE and logs to LOG; dtd's cache watcher hides the
    card once the refresh lands."""
    # The child WILL close the card (did-fast --ritual -1g / 0g) whenever a
    # goal was entered, so drop the row from dtd's list now, BEFORE the fork:
    # the child's unhide-on-failure must never run ahead of this hide
    # (2026-11-12: "I see the task at the top of the list flash before it
    # disappears"). Todos-only input closes nothing, so it hides nothing.
    _closes = bool(plan_daily(lines) if daily else plan(lines, block)["goals"])
    if _closes:
        dtd_hide.hide_card()
    tmp = Path(tempfile.mkstemp(prefix="1g-form-", suffix=".json")[1])
    tmp.write_text(json.dumps({"goals": lines}, ensure_ascii=False))
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "ab") as log:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--from-json", str(tmp),
                          "--block", block, "--unlink-json"] + (["--daily"] if daily else []),
                         stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True,
                         env=dict(os.environ, **{form_detach.ENV_PARENT: str(os.getpid())}))
    n = sum(1 for l in lines if l.strip())
    _hdr(f"⏳ 0g: saving {n} goal(s)…" if daily else f"⏳ -1g → {block}: saving {n} goal(s)…")


def _run_did_fast(args: list[str], msgs: list[str], *, closes_card: bool) -> None:
    """Run did-fast; when this call is the one that closes the dtd card,
    anything short of a CONFIRMED close (nonzero rc, timeout, exception,
    rc 0 but todoist.closed false) unhides the row detach() hid, so a card
    Todoist still shows open never stays hidden for the whole dtd session."""
    closed = False
    try:
        r = subprocess.run([sys.executable, str(DID_FAST), *args],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            msgs.append(f"did-fast {' '.join(args)} FAILED rc={r.returncode}: "
                        f"{(r.stderr or r.stdout).strip()[-160:]}")
        elif closes_card:
            closed = dtd_hide.did_fast_closed(r.stdout)
            if not closed:
                msgs.append(f"did-fast {' '.join(args)}: card not closed")
    except (subprocess.TimeoutExpired, OSError) as e:
        msgs.append(f"did-fast {' '.join(args)} FAILED: {type(e).__name__}")
    if closes_card and not closed:
        dtd_hide.unhide_card()


def save(lines: list[str], *, block: str | None = None, dry_run: bool = False,
         out=sys.stdout) -> int:
    block = block or nb.current_block(_local_hour())
    p = plan(lines, block)
    if not p["goals"] and not p["todos"]:
        print("-1g: nothing entered, nothing written", file=out)
        return 0
    if dry_run:
        print(json.dumps({"block": block, **p}, ensure_ascii=False, indent=1), file=out)
        return 0
    import todoist
    msgs = []
    added: list[str] = []
    if p["goals"]:
        try:
            added = _append_or_wait(block, [g["text"] for g in p["goals"]], lines, out=out)
            msgs.append(f"build-order {block}: +{len(added)}")
        except Exception as e:  # noqa: BLE001 -- ssh down, block header missing, ...
            rec = getattr(e, "recovery", None) or _dump_recovery(block, lines)
            msg = f"✗ -1g FAILED: build-order write ({e}); goals saved to {rec}"
            print(msg, file=out)
            _hdr(msg)
            dtd_hide.unhide_card()   # the card was never closed; detach() hid it
            return 1
        # Todoist only for goals the build-order didn't already hold, so an
        # Esc reflex / resubmit never duplicates tasks.
        for g in p["goals"]:
            if g["text"] not in added:
                continue
            try:
                todoist.create_task(g["text"], labels=[GOAL_LABEL, g["domain"]],
                                    due_string="today", priority=4, project_id=GOALS_PROJECT)
            except Exception as e:  # noqa: BLE001
                msgs.append(f"todoist FAILED {g['text']!r}: {e}")
    for t in p["todos"]:
        try:
            todoist.create_task(t["text"], labels=[t["domain"]], due_string="today")
        except Exception as e:  # noqa: BLE001
            msgs.append(f"todoist FAILED {t['text']!r}: {e}")
    # --ritual -1g closes the card AND refreshes the task cache itself (one
    # blocking refresh, not two); todos-only just needs the refresh.
    args = ["--ritual", "-1g"] if p["goals"] else ["--refresh-cache"]
    _run_did_fast(args, msgs, closes_card=bool(p["goals"]))
    failed = any("FAILED" in m for m in msgs)
    summary = f"-1g → {block}: {len(added)} goals, {len(p['todos'])} todos · " + " · ".join(msgs)
    print(summary, file=out)
    _hdr(("✗ " if failed else "✓ ") + summary)
    return 1 if failed else 0


def _zerog_sync() -> subprocess.CompletedProcess:
    """Run 0g-sync where the goals were just written. It reads build-order.md
    from disk, and the goals were appended on IX; run here (Straylight) it read
    the local copy before Syncthing delivered them, logged "Found 0 unchecked
    tasks in 0₲", created no Todoist tasks, and still reported "todoist
    synced" (bug 2026-10-24: 0g goals never appeared in dtd). Off ix it runs
    over ssh against ix's copy; on ix, locally. Same token handling as the
    cron: TODOIST_API_KEY from the env, else lib/todoist's token file."""
    if _on_ix():
        env = dict(os.environ)
        if "TODOIST_API_KEY" not in env:
            try:
                env["TODOIST_API_KEY"] = TODOIST_TOKEN_FILE.read_text().strip()
            except OSError:
                pass
        return subprocess.run([sys.executable, str(ZEROG_SYNC), "sync"],
                              capture_output=True, text=True, timeout=120, env=env)
    remote = ('TODOIST_API_KEY="${TODOIST_API_KEY:-$(cat ~/.config/todoist/token)}" '
              'python3 ~/i446-monorepo/scripts/0g-sync.py sync')
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "ix", remote],
                          capture_output=True, text=True, timeout=150)


def save_daily(lines: list[str], *, dry_run: bool = False, out=sys.stdout) -> int:
    goals = plan_daily(lines)
    if not goals:
        print("0g: nothing entered, nothing written", file=out)
        return 0
    if dry_run:
        print(json.dumps({"goals": goals}, ensure_ascii=False, indent=1), file=out)
        return 0
    msgs = []
    try:
        added = _append_or_wait("", goals, lines, daily=True, out=out)
        msgs.append(f"build-order 0₲: +{len(added)}")
    except Exception as e:  # noqa: BLE001 -- ssh down, section missing, ...
        rec = getattr(e, "recovery", None) or _dump_recovery("0₲", lines)
        msg = f"✗ 0g FAILED: build-order write ({e}); goals saved to {rec}"
        print(msg, file=out)
        _hdr(msg)
        dtd_hide.unhide_card()   # the card was never closed; detach() hid it
        return 1
    # Set-time archive: goals must reach 0g-log.md the moment they're set so
    # they survive the 04:00 reset / 0₲→以后的目标 move (regression 2026-06-26).
    if added:
        r = subprocess.run([sys.executable, str(ZEROG_LOG), *added],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            msgs.append(f"0g-log FAILED: {(r.stderr or r.stdout).strip()[-120:]}")
    # Todoist via 0g-sync, the canonical MD→Todoist path: it owns the state
    # file, label detection and adopt/dedup. Creating tasks here directly
    # would let its cron re-create any goal completed before the next sync
    # adopts it. The cron passes TODOIST_API_KEY explicitly; hand it the same
    # token lib/todoist uses when the env/Keychain doesn't have one.
    r = _zerog_sync()
    if r.returncode != 0:
        msgs.append(f"0g-sync FAILED rc={r.returncode}: {(r.stderr or r.stdout).strip()[-160:]}")
    else:
        msgs.append("todoist synced")
    # Plain "0g" marks the 0₦ habit and closes the card but (unlike --ritual)
    # does not refresh the task cache itself, so refresh separately.
    for args in (["0g"], ["--refresh-cache"]):
        _run_did_fast(args, msgs, closes_card=(args == ["0g"]))
    failed = any("FAILED" in m for m in msgs)
    summary = f"0g: {len(added)} goals · " + " · ".join(msgs)
    print(summary, file=out)
    _hdr(("✗ " if failed else "✓ ") + summary)
    return 1 if failed else 0


# ── active goals panel (2026-12-01, JM: "the -1g survey screen shows 0g goals
# and 1g goals that are active; 0g survey screen shows 1g goals") ───────────
ONE_G_CACHE = Path.home() / ".cache" / "1g-active-goals.json"
_GOAL_TAIL_RE = re.compile(r"(\s*(\(\d+\)|\[\d+\]))+\s*$")


def open_zerog_goals(text: str) -> list[str]:
    """Unchecked goals under `## 0₲`, above its `###` subsections (indented or
    flush-left; today's goals are written indented)."""
    lines = text.split("\n")
    try:
        start = next(i for i, l in enumerate(lines) if l.startswith(nb.DAILY_SECTION))
    except StopIteration:
        return []
    out = []
    for l in lines[start + 1:]:
        if l.startswith("#"):
            break
        m = re.match(r"^\s*- \[ \]\s*(.+)$", l)
        if m and m.group(1).strip():   # blank `- [ ]` placeholders aren't goals
            out.append(m.group(1).strip())
    return out


# Goal colors by domain (2026-12-08). The palette's source is janus.py's
# PROJECT_COLORS; slice the literal out rather than import a 10k-line TUI
# (same trick as tools/did/test_dtd_colors.py). Domain = explicit @code, else
# the card's Todoist label; never the keyword table, whose substring matches
# ("rent" in "current") would paint a goal the wrong color, worse than grey.
JANUS = Path.home() / "i446-monorepo" / "tools" / "tg" / "janus.py"
_PREFIX_DOMAIN = (("xk2", "xk87"), ("hcb", "hcb"), ("i15", "i447"))


def _palette() -> dict[str, str]:
    import ast
    try:
        src = JANUS.read_text(encoding="utf-8")
        i = src.index("PROJECT_COLORS = {")
        lit = src[src.index("{", i):src.index("}", i) + 1]
        return {k: _lift(v) for k, v in ast.literal_eval(lit).items()}
    except Exception:  # noqa: BLE001 - no palette = grey goals, never a crash
        return {}


def _lift(hexv: str, floor: float = 0.45) -> str:
    """Mix a dark color toward white until it reads on the form's near-black
    background (hcmc's Deep Sea #0d3b66 is otherwise invisible)."""
    r, g, b = (int(hexv[i:i + 2], 16) for i in (1, 3, 5))
    lum = lambda r, g, b: (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
    t = 0.0
    while lum(r + (255 - r) * t, g + (255 - g) * t, b + (255 - b) * t) < floor and t < 1:
        t += 0.05
    return "#%02x%02x%02x" % tuple(round(c + (255 - c) * t) for c in (r, g, b))


def goal_domain(text: str, labels=(), palette: dict | None = None) -> str | None:
    pal = palette or {}
    m = nb._GOAL_AT_RE.search(text)
    for code in ([m.group(1)] if m else []) + list(labels):
        if code in pal:
            return code
        for pre, dom in _PREFIX_DOMAIN:
            if code.startswith(pre) and dom in pal:
                return dom
    return None


def _clean_1g(content: str) -> str:
    c = re.sub(r"^\W*1g:\s*", "", content).strip()
    # keep the {N} bonus, drop (N) minutes and [N] values wherever they trail
    tail = re.findall(r"\{\d+\}", c)
    c = re.sub(r"\s*(\(\d+\)|\[\d+\]|\{\d+\})", "", c).strip()
    return c + (" " + tail[-1] if tail else "")


def open_onegee_goals(timeout: float = 4.0) -> list[str]:
    """Open "😈 1g: <goal>" Todoist cards, any due date, soonest first. Falls
    back to the last good fetch (cache) when Todoist is slow or unreachable."""
    import urllib.request
    from urllib.parse import quote
    try:
        tok = TODOIST_TOKEN_FILE.read_text().strip()
        url = ("https://api.todoist.com/api/v1/tasks/filter?query=%s&limit=200"
               % quote("search: 😈 1g:"))
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + tok})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            res = json.loads(r.read()).get("results", [])
        res = [t for t in res if t.get("content", "").startswith("😈 1g:")]
        res.sort(key=lambda t: ((t.get("due") or {}).get("date") or "9999"))
        pal = _palette()
        goals = [[_clean_1g(t["content"]), goal_domain(t["content"], t.get("labels") or [], pal)]
                 for t in res]
        try:
            ONE_G_CACHE.parent.mkdir(parents=True, exist_ok=True)
            ONE_G_CACHE.write_text(json.dumps(goals, ensure_ascii=False))
        except OSError:
            pass
        return goals
    except Exception:  # noqa: BLE001 - the panel is context, never a blocker
        try:
            # pre-2026-12-08 cache held bare strings
            return [g if isinstance(g, list) else [g, None]
                    for g in json.loads(ONE_G_CACHE.read_text())]
        except Exception:  # noqa: BLE001
            return []


def goals_panel_lines(daily: bool, zerog: list[str] | None, onegee: list[str] | None) -> list[str]:
    """Context shown above the form, one goal per line: -1g sees 0₲ + 1₲,
    the 0g form sees 1₲."""
    out = []
    if not daily:
        out += [" 0₲"] + ([f"   · {g}" for g in zerog] if zerog else ["   none open"])
    out.append(" 1₲")
    if onegee is None:
        out.append("   …")
    else:
        out += [f"   · {g[0] if isinstance(g, (list, tuple)) else g}" for g in onegee] \
            if onegee else ["   none open"]
    return out


def _wrap(text: str, width: int | None, indent: str = "     ") -> str:
    """Word-wrap `text` to `width` display columns (CJK = 2), continuation
    lines hanging under the goal text. A word longer than a line is left for
    the Window's own char wrap (which hangs it the same way)."""
    if not width or width < 20:
        return text
    from prompt_toolkit.utils import get_cwidth
    lead = text[:len(text) - len(text.lstrip(" "))]
    lines, cur = [], lead
    for w in text.lstrip(" ").split(" "):
        cand = f"{cur} {w}" if cur.strip() else cur + w
        if cur.strip() and get_cwidth(cand) > width:
            lines.append(cur)
            cur = indent + w
        else:
            cur = cand
    lines.append(cur)
    return "\n".join(lines)


def goals_panel_fragments(daily: bool, zerog: list[str] | None, onegee: list | None,
                          palette: dict[str, str], width: int | None = None) -> list[tuple[str, str]]:
    """goals_panel_lines as prompt_toolkit fragments, each goal in its
    domain's color. 0₲ goals are build-order strings (domain only from an
    @code); 1₲ goals are [text, domain] pairs."""
    frags: list[tuple[str, str]] = []

    def goal(text, dom):
        frags.append((f"fg:{palette[dom]}" if dom in palette else "", _wrap(f"   · {text}", width) + "\n"))

    if not daily:
        frags.append(("", " 0₲\n"))
        for g in zerog or []:
            goal(g, goal_domain(g, (), palette))
        if not zerog:
            frags.append(("", "   none open\n"))
    frags.append(("", " 1₲\n"))
    if onegee is None:
        frags.append(("", "   …\n"))
    elif not onegee:
        frags.append(("", "   none open\n"))
    for g in onegee or []:
        text, dom = (g if isinstance(g, (list, tuple)) else (g, None))
        goal(text, dom)
    if frags:
        frags[-1] = (frags[-1][0], frags[-1][1].rstrip("\n"))
    return frags


def run_form(block: str, daily: bool = False) -> list[str] | None:
    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, VSplit, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style
    from prompt_toolkit.widgets import Frame, TextArea

    from prompt_toolkit.auto_suggest import AutoSuggest, Suggestion
    from prompt_toolkit.application import get_app
    from prompt_toolkit.filters import Condition

    areas = [TextArea(multiline=False, style="class:input", height=1) for _ in FIELDS]
    # Line-1 prefill: the head of the suggestion pool (the top open 0g goal,
    # else the best goal from JM's own block history, 2026-12-26) as a dim
    # ghost. Typing or pasting replaces it natively; Backspace on the empty
    # line dismisses it; left alone it is submitted as goal 1. The rest of the
    # pool is listed numbered; a bare digit on any line takes that item.
    pool: list[dict] = []
    if not daily:
        try:
            pool = goal_history.block_pool(nb.BUILD_ORDER.read_text(encoding="utf-8"), block)
        except Exception:  # noqa: BLE001 - a missing prefill must never block the form
            pool = []
    prefill = pool[0]["content"] if pool else None
    ghost = {"on": bool(prefill)}
    if prefill:
        class _Ghost(AutoSuggest):
            def get_suggestion(self, buffer, document):
                return Suggestion(prefill) if ghost["on"] and not document.text else None
        buf0 = areas[0].buffer
        buf0.auto_suggest = _Ghost()
        buf0.suggestion = Suggestion(prefill)
        buf0.on_text_changed += lambda _b: ghost.update(on=False) if _b.text else None
    rows = [VSplit([Window(FormattedTextControl(f" {lbl:<8}"), width=10, style="class:label"), a])
            for lbl, a in zip(FIELDS, areas)]
    hint = Window(FormattedTextControl(
        " @code domain · {N} pts (default {15}) · (N) min · [N] becomes {N}" if daily else
        " @code domain · {N} bonus (default {10}) · (N) min · [N]-only = plain todo"),
        height=1, style="class:label")
    status = Window(FormattedTextControl(
        " Enter/Tab next · Enter on last, Esc or ^S save · ^Q cancel"), height=1, style="class:status")
    title = "0g · daily goals" if daily else f"-1g · {block} goals"
    # Active-goals panel: 0₲ from build-order.md (instant), 1₲ from Todoist in
    # a background thread so the form opens without waiting on the network.
    try:
        zerog = open_zerog_goals(nb.BUILD_ORDER.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        zerog = []
    palette = _palette()
    panel = {"1g": None}

    def _panel_text():
        # interior of the frame = terminal width minus its two borders
        cols = get_app().output.get_size().columns - 2
        return goals_panel_fragments(daily, zerog, panel["1g"], palette, width=cols)
    # Wrapped goal lines hang under the goal text, not at column 0 (2026-12-08).
    goals_win = Window(FormattedTextControl(_panel_text), wrap_lines=True,
                       dont_extend_height=True, style="class:goals",
                       get_line_prefix=lambda _ln, wrap: "     " if wrap else "")
    sugg = [Window(FormattedTextControl(
        " " + "  ".join(f"{i}·{s['content']}" for i, s in enumerate(pool, 1))
        + "   (type the number)"), wrap_lines=True, dont_extend_height=True,
        style="class:label")] if len(pool) > 1 else []
    root = HSplit([Frame(goals_win, title="active goals"),
                   Frame(HSplit([hint, *sugg, *rows]), title=title), status])
    last = len(areas) - 1

    def _idx(app):
        cc = app.layout.current_control
        return next((i for i, a in enumerate(areas) if a.control is cc), None)

    kb = KeyBindings()

    @kb.add("enter", eager=True)
    @kb.add("tab", eager=True)
    def _(e):
        if _idx(e.app) == last:
            e.app.exit(result="submit")
        else:
            e.app.layout.focus_next()

    @kb.add("s-tab", eager=True)
    def _(e):
        e.app.layout.focus_previous()

    @kb.add("escape")   # not eager: Opt+Backspace (ESC DEL) must reach backward-kill-word
    @kb.add("c-s")
    def _(e):
        e.app.exit(result="submit")

    @kb.add("c-q")
    @kb.add("c-c")
    def _(e):
        e.app.exit(result=None)

    @kb.add("backspace", filter=Condition(
        lambda: ghost["on"] and not areas[0].text
        and get_app().layout.current_control is areas[0].control))
    def _(e):
        ghost["on"] = False
        areas[0].buffer.suggestion = None

    style = Style([("label", "fg:#7c7c7c"), ("input", "bg:#1b1b1b fg:#cfcfcf"),
                   ("status", "bg:#111111 fg:#00e676"), ("auto-suggestion", "fg:#5a5a5a italic"), ("frame.border", "fg:#333333"),
                   ("goals", "fg:#8a8a8a")])
    app = Application(layout=Layout(root, focused_element=areas[0]), key_bindings=kb,
                      full_screen=True, style=style, mouse_support=True)
    app.timeoutlen = 0.05   # lone Esc fires after 50ms instead of the 1s chord wait

    def _load_1g():
        panel["1g"] = open_onegee_goals()   # one assignment; _panel_text reads it whole
        try:
            app.invalidate()
        except Exception:  # noqa: BLE001
            pass
    import threading
    threading.Thread(target=_load_1g, daemon=True).start()
    # Suggestion eval (2026-11-16): one record per render of the block form,
    # the same log the -2n goal card writes (nb.log_1g_suggestions, read by
    # /1-1n's suggest_eval.py). Shown = the pool with each item's source (0g,
    # hist, carry); accepted ghost or a typed number = pick, other text =
    # custom, ^Q = skip. Never raises.
    shown = pool
    if app.run() != "submit":
        if not daily:
            nb.log_1g_suggestions(block, shown, "", [], [], None, mode="form")
        return None
    out = [a.text.strip() for a in areas]
    if daily:
        return out
    out, picks, typed, rejected = goal_history.resolve_lines(out, pool, ghost["on"])
    nb.log_1g_suggestions(block, shown, " | ".join([str(p) for p in picks] + typed),
                          picks, typed, None, mode="form")
    if rejected:
        # Pool item 1 (the ghost) was not taken. After PREFILL_REJECT_LIMIT such
        # submits today the pool moves on to the next goal (2026-11-09). A
        # cancel (^Q) never reaches here, so bailing out is not a rejection.
        try:
            nb.note_prefill_rejected(rejected)
        except Exception:  # noqa: BLE001 - bookkeeping must never lose the goals
            pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-json", help='{"goals": [...]} instead of the form')
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--block", help="地支 block (default: current)")
    ap.add_argument("--daily", action="store_true",
                    help="0g mode: goals go under ## 0₲ instead of the current block")
    ap.add_argument("--detach", action="store_true",
                    help="after the form, save in a detached child and exit at once (dtd)")
    ap.add_argument("--unlink-json", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    block = a.block or nb.current_block(_local_hour())
    if a.from_json:
        lines = json.loads(Path(a.from_json).read_text())["goals"]
        if a.unlink_json:
            Path(a.from_json).unlink(missing_ok=True)
    else:
        lines = run_form(block, daily=a.daily)
        if lines is None:
            print(("0g" if a.daily else "-1g") + ": cancelled")
            return 0
        if a.detach and not a.dry_run and any(l.strip() for l in lines):
            detach(lines, block, daily=a.daily)
            return 0
    if a.daily:
        return save_daily(lines, dry_run=a.dry_run)
    return save(lines, block=block, dry_run=a.dry_run)


if __name__ == "__main__":
    sys.exit(main())
