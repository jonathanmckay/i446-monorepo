"""Dictated "what I did for the last two hours" -> Toggl fills (2026-12-29).

JM, on the Neon Watch's -1t / -1l mic: "I want the voice input to be a way to
describe what I did for the last two hours". tools/watch/neg1n_status.py's
POST /api/neg1n/describe hands the text to handle() here, which does one of:

  logged   the text was turned into entries, written only inside the window's
           untracked holes (never over an entry that exists), one activity per
           entry, a project on each, tagged 😈 like every /auton156 fill
  saved    the text could not be turned into entries safely; nothing was
           written to Toggl
  nothing  the window has no untracked minute

Every non-empty text is appended to STORE first, whatever the outcome.
tools/auton156/evidence.py prints the ones not yet logged as `voice` lines,
so the next /-1t sweep reads them as its first evidence (see /auton156's fill
table). No model call happens here: what the rules below cannot place is left
to that sweep.

The window is the nearest 2-hour slot on the even-hour grid (the Earthly
Branch blocks, carried round the clock): under an hour into a slot it is the
whole previous slot, otherwise this slot up to now. 00:00 is a slot edge, so
a window never spans midnight; at 00:30 it is yesterday's 22:00-24:00.

Datetimes are naive, in this machine's zone, as evidence.find_holes returns
them and as neg1n_status.current_block reads the clock.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
STORE = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state")) / "jm" / "voice-log.jsonl"
# scripts/run-skill.sh's lock: one headless writer of Toggl fills at a time.
FILL_LOCK = Path.home() / ".cache" / "skill-runs" / "toggl-fill.lock"

SLOT_HOURS = 2
REPEAT_WITHIN = dt.timedelta(minutes=30)   # same words for the same window = one dictation
MAX_TEXT = 600
MAX_SEGMENTS = 6
MIN_OPEN_MIN = 5         # a segment with no stated length needs at least this much room
COVER_AT_LEAST = 0.75    # stated lengths must account for this share of the free time
DESC_MAX = 30            # /auton156: 3-30 characters of lowercase shorthand
LINE_MAX = 70            # the watch shows `line` as one toast


# ── window ────────────────────────────────────────────────────────────────────

def window(now: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
    """(lo, hi) of the stretch a description said at `now` is about."""
    now = now.replace(second=0, microsecond=0)
    slot = now.replace(hour=now.hour - now.hour % SLOT_HOURS, minute=0)
    if now - slot < dt.timedelta(hours=SLOT_HOURS) / 2:
        return slot - dt.timedelta(hours=SLOT_HOURS), slot
    return slot, now


def block_domain(lo: dt.datetime) -> str | None:
    """The /-1g default domain of the block starting at `lo` (None 22:00-04:00)."""
    import blocks
    import neon_blocks as nb
    glyph = next((g for g, h in blocks.BLOCK_SCHEDULE if h == lo.hour), None)
    return nb.BLOCK_DOMAIN.get(glyph)


# ── text -> segments ──────────────────────────────────────────────────────────

class Unsafe(Exception):
    """The text cannot be turned into entries by rule. str(e) is shown on the
    watch after "saved for -1t: ", so keep it under ~30 characters."""


_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
          "forty five": 45, "forty-five": 45, "fifty": 50, "sixty": 60, "ninety": 90,
          "a couple": 2, "a couple of": 2, "a few": 3}
_NUM = r"(?:\d+(?:\.\d+)?|" + "|".join(sorted(map(re.escape, _WORDS), key=len, reverse=True)) + r")"
_HOUR, _MIN = r"(?:hours?|hrs?|h)\b", r"(?:minutes?|mins?|m)\b"
_DURATION = re.compile(
    r"(?:\b(?:for|about|around|roughly|maybe|like|almost|nearly|approximately|probably|another)\s+)*"
    r"(?:(?P<half>\bhalf\s+an?\s+hour\b)"
    rf"|(?<![\w.])(?P<hn>{_NUM})(?P<h1>\s+and\s+a\s+half)?\s*-?\s*{_HOUR}(?P<h2>\s+and\s+a\s+half)?"
    rf"(?:\s*(?:and\s+)?(?P<hm>{_NUM})\s*-?\s*{_MIN})?"
    rf"|(?<![\w.])(?P<mn>{_NUM})\s*-?\s*{_MIN})", re.I)

# Anything that pins the description to the clock or to another day is the
# sweep's to place: it may name time outside the window.
_CLOCK = re.compile(
    r"\b\d{1,2}:\d{2}\b|\b\d{1,2}\s*(?:a\.?m\.?|p\.?m\.?)(?!\w)|\bo'?clock\b|\b(?:noon|midnight)\b"
    r"|\b(?:at|until|till|til|by|from|since|around|before|after)\s+\d{1,2}\b"
    rf"(?!\s*-?\s*(?:{_HOUR}|{_MIN}))", re.I)
_DAY = re.compile(
    r"\b(?:yesterday|tomorrow|last night|tonight|this morning|this afternoon|this evening|earlier today"
    r"|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I)
_SPLIT = re.compile(
    r"\s*(?:\.(?!\d)|[;!?\n，。；]|,|\band then\b|\bthen\b|\bafter that\b|\bfollowed by\b|\bafterwards?\b)\s*", re.I)
_LEAD = re.compile(
    r"^(?:(?:and|so|um|uh|well|i|we|i've|was|were|have|been|just|mostly|also|first|finally|did|had|got|took"
    r"|doing|spent|some|time|on|the|a|an|my|worked|working)\s+)+", re.I)
_TAIL = re.compile(
    r"\s+(?:for\s+(?:a\s+)?(?:while|bit)|(?:for\s+)?the\s+rest(?:\s+of\s+(?:it|the\s+time))?|and|for)$", re.I)
_STOP = {"the", "and", "with", "for", "some", "then", "from", "about", "that", "this", "was", "were", "had"}

# Time-log words the /-1g keyword table lacks (toggl_server's domain mapping).
# A trailing $ = the whole word only ("ren", not "rental").
_TIME_KEYWORDS = [
    ("睡觉", ("nap$", "napped", "slept", "sleep", "睡觉")),
    ("xk87", ("kid", "theo$", "ren$", "rori$", "aurora", "family", "dishes", "cook", "groceries", "errand",
              "laundry", "chores", "bedtime", "bath$")),
    ("hcmc", ("reading", "read$", "novel", "tv$", "movie", "show$")),   # /-1g files "reading" under the kids
    ("i447", ("janus", "neon", "dtd", "inkwell", "monorepo")),
]


def _number(s: str) -> float:
    s = " ".join(s.lower().split())
    return float(_WORDS[s]) if s in _WORDS else float(s)


def _minutes(m: re.Match) -> int:
    if m.group("half"):
        return 30
    if m.group("mn"):
        return int(round(_number(m.group("mn"))))
    total = _number(m.group("hn")) * 60 + (30 if m.group("h1") or m.group("h2") else 0)
    if m.group("hm"):
        total += _number(m.group("hm"))
    return int(round(total))


def shorthand(text: str) -> str:
    """A segment as an entry description: lowercase, filler and commas gone,
    cut to DESC_MAX at a word."""
    s = " ".join(text.lower().replace(",", " ").split()).strip(" .-")
    for _ in range(3):
        s = _TAIL.sub("", _LEAD.sub("", s + " ").strip()).strip(" .-")
    if len(s) > DESC_MAX:
        s = s[:DESC_MAX + 1].rsplit(" ", 1)[0].strip()
    return s


def project_for(desc: str, default: str | None) -> str | None:
    """Keyword at a word start (_TIME_KEYWORDS, then the /-1g table), else the
    block's default domain."""
    import neon_blocks as nb
    low = desc.lower()
    for dom, kws in _TIME_KEYWORDS + list(nb._DOMAIN_KEYWORDS):
        for k in kws:
            k = k.strip()
            whole = r"(?![a-z0-9])" if k.endswith("$") else ""
            hit = (re.search(r"(?<![a-z0-9])" + re.escape(k.rstrip("$")) + whole, low)
                   if k.isascii() else k in low)
            if hit:
                return dom
    return default


def segments(text: str) -> list[dict]:
    """[{"desc", "minutes" | None}] in spoken order, or Unsafe."""
    t = " ".join(text.split())
    if len(re.findall(r"\w+", t)) < 2:
        raise Unsafe("one word")
    if _CLOCK.search(t):
        raise Unsafe("names a clock time")
    if _DAY.search(t):
        raise Unsafe("names another time of day")
    out = []
    for part in _SPLIT.split(t):
        if not part.strip():
            continue
        m = _DURATION.search(part)
        minutes = _minutes(m) if m else None
        desc = shorthand(part[:m.start()] + " " + part[m.end():] if m else part)
        if len(desc) < 3:
            if out and minutes and out[-1]["minutes"] is None:
                out[-1]["minutes"] = minutes      # "lunch, about 30 minutes"
                continue
            raise Unsafe("a part names no activity")
        if minutes is not None and minutes < 1:
            raise Unsafe("a zero length")
        out.append({"desc": desc, "minutes": minutes})
    if not out:
        raise Unsafe("names no activity")
    if len(out) > MAX_SEGMENTS:
        raise Unsafe("too many parts")
    return out


def _tokens(s: str) -> set:
    return {w for w in re.findall(r"[^\W_]+", s.lower()) if len(w) >= 3 and w not in _STOP}


def already_logged(desc: str, existing: list[dict]) -> bool:
    """A segment that names an entry the window already holds is not logged
    twice: most of its words are that entry's description."""
    want = _tokens(desc)
    return bool(want) and any(len(want & _tokens(e.get("desc", ""))) / len(want) >= 0.6 for e in existing)


# ── holes -> entries ──────────────────────────────────────────────────────────

def _ceil_min(t: dt.datetime) -> dt.datetime:
    f = t.replace(second=0, microsecond=0)
    return f if f == t else f + dt.timedelta(minutes=1)


def free_time(lo: dt.datetime, hi: dt.datetime, holes: list, entries: list[dict]) -> list[tuple]:
    """Whole-minute stretches of [lo, hi) that are in a hole and under no
    entry at all (find_holes calls a placeholder entry a hole; here it is an
    entry, since this path deletes nothing). Starts are rounded up and ends
    down, so a fill can share a boundary with an entry and never cross it."""
    out = []
    for h_lo, h_hi in holes:
        spans = [(max(h_lo, lo), min(h_hi, hi))]
        for e in entries:
            nxt = []
            for s, t in spans:
                if e["end"] <= s or e["start"] >= t:
                    nxt.append((s, t))
                    continue
                if e["start"] > s:
                    nxt.append((s, e["start"]))
                if e["end"] < t:
                    nxt.append((e["end"], t))
            spans = nxt
        for s, t in spans:
            s, t = _ceil_min(s), t.replace(second=0, microsecond=0)
            if t - s >= dt.timedelta(minutes=1):
                out.append((s, t))
    return sorted(out)


def allot(segs: list[dict], free_min: int) -> list[int]:
    """Minutes per segment, summing to `free_min`, or Unsafe. Stated lengths
    are kept when an open-ended segment can take the rest; with none, they are
    read as proportions ("about an hour" of 75 free minutes)."""
    stated = sum(s["minutes"] or 0 for s in segs)
    open_ = [i for i, s in enumerate(segs) if s["minutes"] is None]
    if free_min < len(segs):
        raise Unsafe("less room than parts")
    if open_:
        if free_min - stated < min(MIN_OPEN_MIN, free_min // len(segs)) * len(open_):
            raise Unsafe("lengths leave no room")
        share, extra = divmod(free_min - stated, len(open_))
        out = [s["minutes"] if s["minutes"] is not None else share for s in segs]
        out[open_[-1]] += extra
        return out
    if stated < COVER_AT_LEAST * free_min:
        raise Unsafe(f"covers {stated} of {free_min}m")
    out = [max(1, s["minutes"] * free_min // stated) for s in segs]
    out[-1] += free_min - sum(out)
    if out[-1] < 1:
        raise Unsafe("less room than parts")
    return out


def carve(segs: list[dict], minutes: list[int], free: list[tuple]) -> list[dict]:
    """Walk the free stretches in time order, giving each segment its minutes.
    A segment that meets an existing entry continues after it as a second
    entry with the same description."""
    out, stretches = [], [list(f) for f in free]
    for seg, need in zip(segs, minutes):
        while need > 0 and stretches:
            s, t = stretches[0]
            take = min(need, int((t - s).total_seconds() // 60))
            end = s + dt.timedelta(minutes=take)
            out.append({"desc": seg["desc"], "project": seg["project"], "start": s, "end": end})
            need -= take
            if end >= t:
                stretches.pop(0)
            else:
                stretches[0][0] = end
    return out


def overlaps(e: dict, entries: list[dict]) -> bool:
    return any(e["start"] < x["end"] and e["end"] > x["start"] for x in entries)


def plan(text: str, lo: dt.datetime, hi: dt.datetime, holes: list, entries: list[dict],
         default_project: str | None) -> dict:
    """{"entries": [...], "skipped": [descs already logged]}; Unsafe when the
    text cannot be placed by rule; entries == [] when there is no free minute."""
    segs = segments(text)
    free = free_time(lo, hi, holes, entries)
    if not free:
        return {"entries": [], "skipped": []}
    inside = [e for e in entries if e["end"] > lo and e["start"] < hi]
    skipped = [s["desc"] for s in segs if already_logged(s["desc"], inside)]
    segs = [s for s in segs if s["desc"] not in skipped]
    if not segs:
        raise Unsafe("already in the log")
    for s in segs:
        s["project"] = project_for(s["desc"], default_project)
        if not s["project"]:
            raise Unsafe("no project for " + s["desc"][:14])
    free_min = sum(int((t - s).total_seconds() // 60) for s, t in free)
    out = carve(segs, allot(segs, free_min), free)
    for e in out:      # the guarantee, checked rather than assumed
        if e["end"] <= e["start"] or e["start"] < lo or e["end"] > hi or overlaps(e, entries):
            raise Unsafe("would overlap an entry")
    return {"entries": out, "skipped": skipped}


# ── store ─────────────────────────────────────────────────────────────────────

def _read(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-400:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _append(path: Path, rec: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _key(text: str, lo: dt.datetime) -> str:
    norm = " ".join(re.findall(r"\w+", text.lower()))
    return hashlib.sha1(f"{lo.isoformat()}|{norm}".encode()).hexdigest()[:16]


def _earlier(records: list[dict], nonce: str, key: str, now: dt.datetime) -> dict | None:
    """The latest record of the same dictation: same nonce, or the same words
    for the same window inside REPEAT_WITHIN."""
    for r in reversed(records):
        if nonce and r.get("nonce") == nonce:
            return r
        try:
            recent = now - dt.datetime.fromisoformat(r["at"]) <= REPEAT_WITHIN
        except (KeyError, ValueError):
            continue
        if r.get("key") == key and recent:
            return r
    return None


@contextmanager
def _locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def pending(day: dt.date, ranges: list, path: Path | None = None) -> list[tuple]:
    """(window start, text) for each dictation on `day` not yet turned into
    entries whose window touches one of `ranges` (the sweep's holes). The
    latest record of a dictation wins; once its window has no hole left it is
    no longer listed."""
    latest: dict = {}
    for r in _read(path or STORE):
        latest[r.get("id")] = r
    out = []
    for r in latest.values():
        try:
            lo, hi = dt.datetime.fromisoformat(r["lo"]), dt.datetime.fromisoformat(r["hi"])
        except (KeyError, ValueError):
            continue
        if r.get("state") not in ("saved", "partial", "writing") or lo.date() != day:
            continue
        if any(lo < r_hi and hi > r_lo for r_lo, r_hi in ranges):
            said = r.get("at", "")[11:16]
            out.append((lo, f"[{lo:%H:%M}-{hi:%H:%M}, said {said}] {r.get('text', '')}"))
    return sorted(out)


# ── Toggl ─────────────────────────────────────────────────────────────────────

class LiveToggl:
    """The real thing, through the modules /-1t's own hole finder uses
    (tools/auton156/evidence.py -> tools/0t/time_checksum.py -> /2n's
    coverage) and the Toggl helpers' agent tag."""

    def __init__(self):
        spec = importlib.util.spec_from_file_location("auton156_evidence", REPO / "tools/auton156/evidence.py")
        self.ev = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.ev)
        spec = importlib.util.spec_from_file_location("time_checksum", REPO / "tools/0t/time_checksum.py")
        tc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tc)
        import daytime
        self.cov = tc.load_coverage(daytime.active_zone())

    def day(self, day: dt.date):
        """(entries, holes) with naive local times; holes is None when Toggl
        has nothing for the day (an outage must not read as one long hole)."""
        # Live, as evidence.toggl_holes: the nightly store would hide entries
        # made today. Restored after: this runs inside a long-lived server
        # whose other reads (sleep sync) should stay on the store.
        was = os.environ.get("TOGGL_LIVE")
        os.environ["TOGGL_LIVE"] = "1"
        try:
            raw = self.cov.fetch_entries(day, day)
        finally:
            if was is None:
                os.environ.pop("TOGGL_LIVE", None)
            else:
                os.environ["TOGGL_LIVE"] = was
        holes = self.ev.find_holes(day, dt.datetime.now(self.cov.TZ), raw, self.cov, 1)
        entries = [{**e, "start": self.ev._naive(e["start"]), "end": self.ev._naive(e["end"])} for e in raw]
        return entries, None if holes is None else [(h["lo"], h["hi"]) for h in holes]

    def create(self, desc: str, start: dt.datetime, end: dt.datetime, project: str) -> dict:
        if str(REPO) not in sys.path:
            sys.path.insert(0, str(REPO))
        from mcp.toggl_server import toggl_api
        from mcp.toggl_server.config import PROJECT_MAP, split_subproject, with_agent_tag, with_subproject_tag
        s, e = start.astimezone(), end.astimezone()
        parent, _ = split_subproject(project)
        return toggl_api.create_entry(desc, s.isoformat(), e.isoformat(), int((e - s).total_seconds()),
                                      PROJECT_MAP[parent], with_agent_tag(with_subproject_tag(project, None)))


@contextmanager
def fill_lock(lock: Path | None = None):
    """Hold run-skill.sh's lock (shlock, same file) while writing, so a
    headless sweep started meanwhile reports "already running" instead of
    filling the same hole. Yields False when a live sweep already has it.
    Sweeps run inside a Claude session take no lock; against those the only
    guard is that both sides write into holes read moments before."""
    lock = lock or FILL_LOCK
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        got = subprocess.run(["shlock", "-f", str(lock), "-p", str(os.getpid())],
                             capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        got, lock = True, None           # no shlock on this machine: nothing to honour or remove
    try:
        yield got
    finally:
        if got and lock is not None:
            try:
                lock.unlink()
            except OSError:
                pass


# ── the route's body ──────────────────────────────────────────────────────────

def _hm(t: dt.datetime) -> str:
    return f"{t:%H:%M}"


def _line(outcome: str, win: str, entries: list[dict], reason: str) -> str:
    if outcome == "logged":
        totals: dict = {}
        for e in entries:
            totals[e["desc"]] = totals.get(e["desc"], 0) + e["minutes"]
        s = f"logged {len(entries)}: " + ", ".join(f"{d} {m}m" for d, m in totals.items())
        if reason:
            s += f" ({reason})"
    elif outcome == "nothing":
        s = f"nothing to fill {win}"
    else:
        s = f"saved for -1t: {reason}"
    return s if len(s) <= LINE_MAX else s[:LINE_MAX - 1].rstrip() + "…"


def _stored(e: dict) -> dict:
    return {**e, "start": e["start"].isoformat(), "end": e["end"].isoformat()}


def _loaded(e: dict) -> dict:
    return {**e, "start": dt.datetime.fromisoformat(e["start"]), "end": dt.datetime.fromisoformat(e["end"])}


def handle(text, nonce: str = "", now: dt.datetime | None = None, toggl=None,
           path: Path | None = None, lock: Path | None = None) -> tuple[dict, int]:
    """(reply, HTTP status) for one dictation. See the module docstring.

    A repeat of a dictation (the watch resends with the same nonce) returns
    the first reply and writes nothing. If the first try stopped part-way (a
    Toggl error, or the process died between two creates), the repeat resumes
    the plan stored before the first create instead of planning again."""
    text = " ".join(str(text or "").split())[:MAX_TEXT]
    nonce = str(nonce or "")[:64]
    if not re.search(r"\w", text):
        return {"ok": False, "error": "empty description", "line": "heard nothing"}, 400
    lib = str(REPO / "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    path = path or STORE
    now = (now or dt.datetime.now()).replace(microsecond=0)
    lo, hi = window(now)
    win, key = f"{_hm(lo)}-{'24:00' if hi.date() != lo.date() else _hm(hi)}", _key(text, lo)
    with _locked(path):
        before = _earlier(_read(path), nonce, key, now)
        resume = None
        if before and before.get("state") in ("writing", "partial") and before.get("plan"):
            resume = [_loaded(e) for e in before["plan"]]
            lo, hi = dt.datetime.fromisoformat(before["lo"]), dt.datetime.fromisoformat(before["hi"])
        elif before and isinstance(before.get("reply"), dict):
            return {**before["reply"], "repeat": True}, 200
        rec = {"id": (before or {}).get("id") or nonce or f"{now:%Y%m%dT%H%M%S}-{key[:6]}",
               "nonce": nonce, "key": key, "at": now.isoformat(),
               "lo": lo.isoformat(), "hi": hi.isoformat(), "text": text}

        def planned(entries: list[dict]) -> None:   # on disk before the first create
            rec["plan"] = [_stored(e) for e in entries]
            _append(path, {**rec, "state": "writing"})

        outcome, reason, written = _apply(text, lo, hi, toggl, lock, resume, planned)
        reply = {"ok": True, "outcome": outcome, "date": lo.date().isoformat(), "window": win,
                 "entries": written, "reason": reason, "line": _line(outcome, win, written, reason),
                 "repeat": False}
        # "partial": Toggl failed part-way. The sweep still reads the text, and
        # a repeat resumes the plan.
        state = "partial" if reason and rec.get("plan") else outcome
        _append(path, {**rec, "state": state, "reply": reply})
    return reply, 200


def _apply(text, lo, hi, toggl, lock, resume, planned) -> tuple[str, str, list[dict]]:
    """(outcome, reason, entries now in Toggl from this dictation). Never raises."""
    if resume is None:
        try:
            segments(text)                   # cheap refusals before any Toggl call
        except Unsafe as e:
            return "saved", str(e), []
    with fill_lock(lock) as mine:
        if not mine:
            return "saved", "a sweep is running", []
        try:
            toggl = toggl or LiveToggl()
            entries, holes = toggl.day(lo.date())
        except Exception as e:  # noqa: BLE001 -- quota, network, auth: the text is kept either way
            return "saved", "Toggl unreadable: " + type(e).__name__, []
        if holes is None:
            return "saved", "Toggl has no entries today", []
        if resume is None:
            try:
                todo = plan(text, lo, hi, holes, entries, block_domain(lo))["entries"]
            except Unsafe as e:
                return "saved", str(e), []
            if not todo:
                return "nothing", "", []
            planned(todo)
        else:
            todo = resume
        written, lost = [], 0
        for e in todo:
            row = {"desc": e["desc"], "project": e["project"], "start": _hm(e["start"]), "end": _hm(e["end"]),
                   "minutes": int((e["end"] - e["start"]).total_seconds() // 60)}
            # A create that timed out may have landed: same name, same start.
            twin = next((x for x in entries if x.get("desc") == e["desc"]
                         and abs((x["start"] - e["start"]).total_seconds()) < 60), None)
            if twin:
                written.append({"id": twin.get("id"), **row})
                continue
            if overlaps(e, entries):         # something else took the hole since the plan
                lost += 1
                continue
            try:
                made = toggl.create(e["desc"], e["start"], e["end"], e["project"]) or {}
            except Exception as err:  # noqa: BLE001
                reason = f"{len(written)} of {len(todo)}, Toggl: {type(err).__name__}"
                return ("logged" if written else "saved"), reason, written
            written.append({"id": made.get("id"), **row})
        if not written:
            return "saved", "the holes were filled meanwhile", []
        return "logged", (f"{lost} no longer fit" if lost else ""), written
