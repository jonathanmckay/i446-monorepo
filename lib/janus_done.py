"""How /done on a time entry earns 分 — the one rule set behind desktop janus
(tools/tg/janus.py) and mobile janus (tools/janus/mobile.py, which serves the
web UI and the iOS janus app). Change the decision here, never in one client
(JM 2026-10-28: "if I make changes to CLI the behavior stays the same across
iOS as well").

Paths (JM 2026-10-28):
  "task"     — an open Todoist task (or an inline) [N]: the task's points
  "time"     — a known variable habit or category (fen.md rates): points
               from the minutes, priced by Neon / did-fast
  "credited" — already crossed off today (e.g. in dtd) and not time-based:
               its task points are in, the entry adds nothing
  "ask"      — none of the above: ask for a total ("40") or a rate (".5/m")
Time-based beats "credited", so a repeatable habit (xk22, hiit) still
credits a second session's minutes.
"""
from __future__ import annotations

import math
import os
import re
from typing import Callable

TASK, TIME, CREDITED, ASK = "task", "time", "credited", "ask"

# 0n kid-time columns (Theo / Ren / Rori), 1分 a minute via 0n!AZ.
KID_TIME_0N = {"xk20", "xk22", "xk26"}
# 0n habits whose cell holds 分 (did-fast's POINT_0N_DEFAULT): NVC, 3 by
# default; ontime (kids ready on time), 15 or 20.
POINT_0N = {"nvc", "ontime"}

# Independent study (JM 2026-11-24): a kid tag on an entry that is not an xk87
# entry ("hiit @hcbp #xk26") means the kid worked alone while JM did something
# else. It counts toward the kid's column at the facilitation rate, since the
# presence half of teaching is missing. Shared by both janus clients (the
# secondary-tag log) and tools/0t/kid_time.py (the day-close reconcile).
INDEPENDENT_RATE = 0.5


def kid_weight(code: str | None) -> float:
    """1.0 for an xk87 / kid-coded / project-less entry, else INDEPENDENT_RATE."""
    c = (code or "").lower()
    return 1.0 if c in ("", "xk87") or c in KID_TIME_0N else INDEPENDENT_RATE


def secondary_minutes(tag, minutes, code: str | None):
    """Minutes a secondary habit tag logs: a kid tag on a non-xk87 entry gets
    the independent rate, everything else its full minutes."""
    if str(tag).lower() in KID_TIME_0N and kid_weight(code) != 1.0:
        return max(1, round(minutes * kid_weight(code)))
    return minutes


# Block attribution (JM 2026-11-01): a finished entry that crosses a 地支
# block boundary credits the block it ENDED in. A per-minute entry worth more
# than SPLIT_MIN_POINTS is split at each boundary instead: one Toggl entry
# per block, same name, each block credited its own minutes. did-fast owns
# the split (infer_range_blocks / split_results_by_block); the clients only
# need to hand it the HHMM-HHMM range, and the --rate flag when the points
# came from a typed rate (".5/m"), so a rate-priced total still splits.
SPLIT_MIN_POINTS = 100

# Largest single credit taken without explicit points ([N], {N}, +N, a typed
# answer). Above it, inferred minutes-as-points is a parse slip or a forgotten
# timer: did-fast refuses it (result step "refused"), and both janus clients
# surface the refusal instead of logging. 2026-10-22: a year in task text
# ("... readjustment 2028") was credited as +2028 分.
MAX_INFERRED_POINTS = 500


def kid_route(code: str | None, tags, desc: str | None = None) -> tuple[str | None, list]:
    """(code for did-fast's @, habit tags still to log as secondaries).

    JM 2026-11-05: xk20 / xk22 / xk26 are sub-projects of xk87
    (mcp/toggl_server/config.SUBPROJECTS): the Toggl entry is xk87 + a kid
    tag, but the 分 belong in the kid's own 0n column. An xk87 (or
    project-less) entry tagged with a kid code logs as "@xk20", and that tag
    is dropped from the secondary habit items — logging it twice would
    double-count, since 0n!AZ (the kid columns) already feeds 0分!X."""
    tags = [str(t) for t in (tags or [])]
    try:
        from mcp.toggl_server.config import SUBPROJECTS, kid_alias
    except Exception:
        SUBPROJECTS = {"xk20": "xk87", "xk22": "xk87", "xk26": "xk87"}
        kid_alias = {"熙熙": "xk26"}.get
    # A kid nickname entry ("熙熙", 2026-11-07) with no kid tag of its own.
    nick = kid_alias(_ANNOT_RE.sub(" ", desc or "").strip()) if desc else None
    if nick and (code or "").lower() in ("", "xk87", nick) \
            and not any(t.lower() in SUBPROJECTS for t in tags):
        return nick, tags
    if (code or "").lower() in SUBPROJECTS:
        kid = code.lower()
    else:
        kid = next((t.lower() for t in tags if t.lower() in SUBPROJECTS
                    and (not code or SUBPROJECTS[t.lower()] == code)), None)
    if not kid:
        return code, tags
    return kid, [t for t in tags if t.lower() != kid]



# Teaching sessions whose minutes belong to one kid (fen.md xk87: Math,
# English, 中文). Untagged, a janus client asks which kid (JM 2026-11-07).
KID_PROMPT = "which kid? 20 Theo · 22 Ren · 26 Rori"
_KID_ANSWERS = {
    "xk20": ("xk20", "20", "theo", "t"),
    "xk22": ("xk22", "22", "ren", "r"),
    "xk26": ("xk26", "26", "rori", "aurora", "a"),
}


def needs_kid(desc: str | None, code: str | None, tags) -> bool:
    """A math / english / 中文 entry with no kid tag (#xk20/#xk22/#xk26):
    its minutes have no kid column yet, so the client asks."""
    from neon.rates import VARIABLE_SESSION_BONUS
    name = " ".join(_ANNOT_RE.sub(" ", desc or "").split()).lower()
    if name not in VARIABLE_SESSION_BONUS:
        return False
    return kid_route(code, tags)[0] not in KID_TIME_0N


def kid_from_answer(text) -> str | None:
    """"20" / "xk20" / "theo" / "t" → "xk20" (likewise Ren, Rori); else None."""
    t = str(text or "").strip().lower().lstrip("#@")
    return next((k for k, alts in _KID_ANSWERS.items() if t in alts), None)


# 中文 is a lesson with Theo or Ren (JM 2026-12-28: "we should make it so that
# 中文 requires a tag of xk20, xk22"). It was a refusal for a day; JM
# 2026-12-29: "make this a warning that comes into new-notes rather than a
# blocking error, and wherever I input it there should be a dismissable
# dialog". So the entry is always created. Where it is created (tg-fast:
# desktop janus's typed line, /tg, the phone's command bar; mobile.py
# fill_gap: the add dialog) the untagged one is either noted in new-notes at
# once (a caller with no dialog) or parked as pending while the client asks
# "which kid?". A pick tags the entry; a dismissal, or ZHONGWEN_GRACE seconds
# with no answer (page closed, janus restarted, marker lost in a multi-part
# command), writes the note. needs_kid() above still asks at /done.
ZHONGWEN_KIDS = ("xk20", "xk22")
ZHONGWEN_KID_PROMPT = "中文 has no kid tag. Which kid? 20 Theo · 22 Ren"
# Ends a tg-fast output line for a client that said it will ask
# ($JM_KID_DIALOG=1), followed by " [kid:<entry id>]".
ZHONGWEN_MARK = "⚠ 中文: no kid tag"
ZHONGWEN_MARK_RE = re.compile(r"\s*" + re.escape(ZHONGWEN_MARK) + r" \[kid:(\d+)\]")
# /notes leaves a "janus needs you" line for JM; "janus error" would be filed
# as a bug for an agent to fix (skills/claude-skills/notes, Step 1a).
ZHONGWEN_NOTE_LABEL = "janus needs you"
ZHONGWEN_GRACE = 600.0


def zhongwen_missing_kid(desc: str | None, code: str | None, tags) -> bool:
    """True for an entry named exactly 中文 that names neither kid, as a tag
    (#xk20 / #xk22) or as the project code (@xk20 / @xk22)."""
    name = " ".join(_ANNOT_RE.sub(" ", desc or "").split()).lower()
    if name != "中文":
        return False
    named = {str(t).lower().lstrip("#") for t in (tags or [])} | {(code or "").lower().lstrip("@")}
    return not (named & set(ZHONGWEN_KIDS))


def zhongwen_kid_from_answer(text) -> str | None:
    """"20" / "theo" / "xk22" ... → the kid, Theo or Ren only; else None."""
    kid = kid_from_answer(text)
    return kid if kid in ZHONGWEN_KIDS else None


def _zh_pending_path():
    from pathlib import Path
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "jm" / "zhongwen-pending.json"


def _zh_pending(change: Callable[[dict], object]):
    """Run change(pending) under a lock and save. pending: {entry id: {"what", "at"}}."""
    import fcntl
    import json
    path = _zh_pending_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            data = {}
        before = json.dumps(data, sort_keys=True)
        out = change(data)
        if json.dumps(data, sort_keys=True) != before:
            tmp = path.with_suffix(".tmp%d" % os.getpid())
            tmp.write_text(json.dumps(data, ensure_ascii=False))
            tmp.replace(path)
        return out


def zhongwen_stamp(what: str = "") -> str:
    """What the note says about one untagged entry: when it was logged and,
    if known, what was typed."""
    import datetime as _dt
    what = " ".join(str(what or "").split())
    return f"{_dt.datetime.now():%m-%d %H:%M}" + (f" ({what})" if what else "")


def zhongwen_note(stamp: str) -> bool:
    """The new-notes line for one untagged 中文. Never raises."""
    try:
        import error_notes
        return error_notes.note(
            ZHONGWEN_NOTE_LABEL,
            f"中文 logged {stamp} has no kid tag: add #xk20 (Theo) or #xk22 (Ren) to the entry",
            exact=True)
    except Exception:  # noqa: BLE001
        return False


def zhongwen_pending_add(entry_id, what: str = "") -> None:
    """A client is about to ask which kid: hold the note until it answers."""
    import time
    try:
        _zh_pending(lambda d: d.__setitem__(str(entry_id), {"stamp": zhongwen_stamp(what), "at": time.time()}))
    except Exception:  # noqa: BLE001 - the hold failed: say it now
        zhongwen_note(zhongwen_stamp(what))


def zhongwen_dismiss(entry_id) -> bool:
    """The dialog was dismissed: write the note now. False if nothing was pending."""
    try:
        rec = _zh_pending(lambda d: d.pop(str(entry_id), None))
    except Exception:  # noqa: BLE001
        rec = None
    if not rec:
        return False
    zhongwen_note(rec.get("stamp") or zhongwen_stamp())
    return True


def zhongwen_sweep(now: float | None = None) -> int:
    """Note every question nobody answered within ZHONGWEN_GRACE. Cheap when
    nothing is pending (one stat); called by tg-fast, mobile.py and janus."""
    import time
    try:
        if not _zh_pending_path().exists():
            return 0
        now = time.time() if now is None else now

        def take(d):
            old = [k for k, v in d.items() if now - float((v or {}).get("at") or 0) >= ZHONGWEN_GRACE]
            return [d.pop(k) for k in old]
        due = _zh_pending(take)
    except Exception:  # noqa: BLE001
        return 0
    for rec in due:
        zhongwen_note((rec or {}).get("stamp") or zhongwen_stamp())
    return len(due)


def zhongwen_tag(entry_id, kid: str, api=None) -> tuple[bool, str]:
    """Add the kid tag to the entry the dialog was about → (ok, line to show).
    By id only: an entry that was since replaced is left alone, and its note
    is written, since the question can no longer be answered here."""
    kid = zhongwen_kid_from_answer(kid)
    if not kid or not entry_id:
        return False, "not a 中文 kid (20 Theo / 22 Ren)"
    try:
        if api is None:
            from mcp.toggl_server import toggl_api as api  # type: ignore
        import datetime as _dt
        today = _dt.date.today()
        entries = api.get_entries(start_date=(today - _dt.timedelta(days=2)).isoformat(),
                                  end_date=(today + _dt.timedelta(days=2)).isoformat()) or []
        e = next((x for x in entries if str(x.get("id")) == str(entry_id)), None)
        if e is None:
            raise LookupError("entry not found (changed elsewhere)")
        tags = [str(t) for t in (e.get("tags") or [])]
        if kid not in [t.lower() for t in tags]:
            api.update_entry(e["id"], tags=tags + [kid])
    except Exception as exc:  # noqa: BLE001
        zhongwen_dismiss(entry_id)
        return False, f"err: 中文 not tagged ({str(exc)[:120]}) · noted in new-notes"
    try:
        _zh_pending(lambda d: d.pop(str(entry_id), None))
    except Exception:  # noqa: BLE001
        pass
    return True, f"中文 → #{kid} ({'Theo' if kid == 'xk20' else 'Ren'})"

# did-fast's own watchdog (default 120s, sized for dtd's worker) exits it mid-run,
# whatever the caller's timeout says. Janus runs it off the UI, so a slow Excel
# may take longer: killing a run after the 分 land leaves the rest undone
# (2026-11-05: 19分 credited, row blank, entry duplicated). The caller's timeout
# stays just above the watchdog so did-fast is the one that gives up.
DID_WATCHDOG_SECS = 300
DID_TIMEOUT_SECS = DID_WATCHDOG_SECS + 10


def did_env(task: str | None = None) -> dict:
    """Environment for a did-fast run from a janus client. `task`: the Todoist
    task the run is for (a row's linked task), journaled on its Neon writes
    via $JMSOURCE_TASK (lib/jmsource.write_context, 2026-12-06). None drops
    any inherited one: a row with no link must not take another's task."""
    env = {**os.environ, "DIDFAST_WATCHDOG_SECS": str(DID_WATCHDOG_SECS)}
    env.pop("JMSOURCE_TASK", None)
    if task:
        env["JMSOURCE_TASK"] = str(task)
    return env


def task_for_entries(entry_ids) -> str | None:
    """The task a row's Toggl entries were started for (lib/task_entries),
    newest link of the first linked id. Never raises."""
    try:
        import task_entries
        for i in entry_ids or []:
            t = task_entries.task_for(i)
            if t:
                return t
    except Exception:  # noqa: BLE001 -- a tag, never a failure
        pass
    return None


def refusal(did_fast_output: dict | None) -> str | None:
    """The reason text when did-fast refused an item (step "refused"), else
    None. Both janus clients treat a refusal as a failed log."""
    for r in (did_fast_output or {}).get("results") or []:
        if r.get("step") == "refused":
            return r.get("reason") or f"{r.get('name', '?')}: refused"
    return None


def write_failures(did_fast_output: dict | None) -> list[str]:
    """'<key>: <error>' for every *_write block did-fast reported with ok
    False (0fen_write, hcbi_write, 0n_write, …) — the same rule as did-fast's
    own _write_failures, for the clients. A run with any of these exited 2
    and credited nothing to that sheet, however many ✓ its results carry
    (2026-11-12: "Jon/Sarah connect [100]" flashed ✓ +100分 while the 0分
    write never reached the daemon)."""
    out = []
    for k, v in (did_fast_output or {}).items():
        if k.endswith("_write") and isinstance(v, dict) and v.get("ok") is False:
            out.append(f"{k}: {v.get('error') or 'failed'}")
    return out


def classify(*, task_points: int | None, time_based: bool, crossed_off: bool) -> str:
    if task_points is not None:
        return TASK
    if time_based:
        return TIME
    if crossed_off:
        return CREDITED
    return ASK


def crossed_off(completed: dict, desc: str, norm: Callable[[str], str]) -> bool:
    """`desc` was crossed off today: a completed-today name (`completed`, the
    already date-checked file) that CLOSED A TODOIST TASK, i.e. has an entry
    in its "ids" map. A name-only completion is an earlier entry's points
    log (an "ask"-priced janus /done records no task id), so a second
    same-name session still asks instead of reading as "credited" (JM
    2026-11-01: three interview prep entries, only the first earned 分)."""
    target = norm(desc or "")
    if not target:
        return False
    ids = {norm(k) for k, v in (completed.get("ids") or {}).items() if v}
    return target in ids and any(norm(n) == target for n in completed.get("names") or [])


def done_entry_claims(rows, done_at: dict, logged_ids, norm: Callable[[str], str]) -> dict[str, str]:
    """{name key: entry id} for tasks closed outside janus: one completion
    marks one row, the entry it happened in (JM 2026-11-05: "it should be when
    I did it"), else the latest one started before it, else the first (typed
    in afterwards). No recorded time: the latest. Other same-name sessions stay
    open, and a name janus already logged today claims nothing. `rows` is
    (id, desc, start epoch, end epoch) in start order; `done_at` is {name key:
    completion epoch or None}."""
    out: dict[str, str] = {}
    for key, at in done_at.items():
        same = [r for r in rows if norm(r[1] or "") == key]
        if not same or any(str(r[0]) in logged_ids for r in same):
            continue
        if at is None:
            pick = same[-1]
        else:
            during = [r for r in same if r[2] <= at <= r[3]]
            before = [r for r in same if r[2] <= at]
            pick = (during or before or same[:1])[-1]
        out[key] = str(pick[0])
    return out


def is_time_based(name: str, *, is_habit: Callable[[str], bool], df) -> bool:
    """`name` (normalized, no @code) is a 0n/1n+ habit (`is_habit`, each
    client's own header lookup) or one of did-fast's time-priced names:
    VARIABLE_0N or a VARIABLE_DOMAIN keyword (bball, walk, …), after
    did-fast's ALIASES ("hit" → hiit)."""
    name = (name or "").strip().lower()
    if not name:
        return False
    if is_habit(name):
        return True
    resolved = getattr(df, "ALIASES", {}).get(name, name)
    return (resolved in getattr(df, "VARIABLE_0N", ()) or resolved in getattr(df, "VARIABLE_DOMAIN", {})
            or (resolved != name and is_habit(resolved)))


_RATE_ANSWER_RE = re.compile(r"^(\d*\.?\d+)\s*/\s*m(?:in)?$", re.IGNORECASE)


def is_rate_answer(text) -> bool:
    """True when the points prompt was answered with a per-minute rate
    (".5/m", "2/min") rather than a total. Clients pass did-fast --rate for
    these so a long entry still splits per block (SPLIT_MIN_POINTS)."""
    return bool(_RATE_ANSWER_RE.match(str(text or "").strip()))


def points_from_answer(text, minutes: int) -> int | None:
    """The points prompt's answer: "40" = 40 total, ".5/m" or "2/min" = a
    rate times the entry's minutes, blank = 0. None = unparseable."""
    text = str(text or "").strip()
    if not text:
        return 0
    m = _RATE_ANSWER_RE.match(text)
    if m:
        return int(round(float(m.group(1)) * max(int(minutes or 0), 0)))
    try:
        return int(text)
    except ValueError:
        return None


# ── ^G points correction (JM 2026-10-28) ──────────────────────────────────
_ANNOT_RE = re.compile(r"[\[\(\{][^\]\)\}]*[\]\)\}]")


def entry_blocks(start, end) -> list[str]:
    """The 地支 blocks an entry touches, in order (one per block boundary
    crossed; a zero-length entry still names its start block)."""
    import datetime as _dt
    import neon_blocks as nb
    out: list[str] = []
    t = start
    while t < end:
        b = nb.current_block(t.hour)
        if not out or out[-1] != b:
            out.append(b)
        t += _dt.timedelta(minutes=1)
    return out or [nb.current_block(start.hour)]


def entry_block(start, end) -> str:
    """The 地支 block an entry ENDED in (the block of its last minute), the
    same rule as did-fast's infer_range_blocks. JM 2026-11-01: "if they span
    a block boundary, mark the points in the block that the task ended"
    (before that, the block holding most of the minutes)."""
    return entry_blocks(start, end)[-1]


def adjust_cmd(desc: str, code: str, delta: int, start, end, past_day: bool) -> str:
    """did-fast 分-log line for a points correction: the signed difference to
    the entry's domain, noted "<desc> adj", in the entry's own block. A past
    day also carries its M/D after the block (callers add --past-ok): did-fast
    credits a past day's block too (JM 2026-11-02)."""
    note = re.sub(r"[\[\]{}()+@,;，；]|\b\d{4}-\d{4}\b", " ", _ANNOT_RE.sub(" ", desc or ""))
    note = " ".join(note.split()) or "entry"
    cmd = f"{delta:+d} {note} adj @{code} {entry_block(start, end)}"
    return cmd + (f" {start.month}/{start.day}" if past_day else "")


def did_points(result: dict) -> int:
    """分 one did-fast result credited: its 0分 points + bonus + a split's
    other columns + hcbi-routed points, else a variable 1n+ value. The sum
    janus shows after a log and records against the entry."""
    fen = result.get("0fen") or {}
    pts = (fen.get("points") or 0) + (fen.get("bonus") or 0)
    pts += sum((x.get("points") or 0) for x in (fen.get("extra") or []))
    pts += (result.get("hcbi") or {}).get("pts", 0) or 0
    if not fen and result.get("step") == "0n":
        # A per-minute 0n habit (o314: 1分/min) is credited by the sheet
        # formula, so did-fast reports no 0分 points for it; price the
        # minutes it wrote (bug 2026-11-03: a 69m o314 showed [0]).
        from neon.rates import zero_n_points
        minutes = result.get("session_value", result.get("value")) or 0
        pts += zero_n_points(result.get("name") or "", minutes) or 0
        # Kid time (xk20/xk22/xk26) reaches 0分!X through 0n!AZ at 1分/min.
        # Kept out of ZERO_N_MULTIPLIERS, which dtd also uses to reprice
        # cards (bug 2026-11-07: a 26m "math #xk20" showed [0]).
        if (result.get("name") or "").strip().lower() in KID_TIME_0N:
            pts += minutes
        # A point-valued 0n habit (NVC): the cell is the credit, same route.
        if (result.get("name") or "").strip().lower() in POINT_0N:
            pts += result.get("value") or 0
    if not pts and result.get("variable_1n"):
        pts = result.get("variable_value") or 0
    return int(math.floor(pts + 0.5))   # half points (0.5/m bonuses) round up


def entry_points_by_id(did_fast_output: dict | None, fallback_ids) -> dict[str, int]:
    """{Toggl id: 分} for a did-fast run on a finished entry. A ranged result
    carries the Toggl entry did-fast recreated (one per block segment), and
    its points go to that id. Points from results with no Toggl entry, like
    habit-tag extras, go to the first recreated id, or to `fallback_ids[0]`
    (the row's own entry) when nothing was recreated."""
    out: dict[str, int] = {}
    loose = 0
    for r in (did_fast_output or {}).get("results") or []:
        if r.get("step") in ("refused", "skipped"):
            continue
        pts = did_points(r)
        ids = (r.get("toggl") or {}).get("ids") or []
        if (r.get("toggl") or {}).get("ok") and ids:
            out[str(ids[0])] = out.get(str(ids[0]), 0) + pts
        else:
            loose += pts
    if loose or not out:
        target = next(iter(out), None) or (str(fallback_ids[0]) if fallback_ids else None)
        if target is not None:
            out[target] = out.get(target, 0) + loose
    return out
