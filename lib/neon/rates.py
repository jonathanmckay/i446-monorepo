"""1n+ row-5 "expected points" cells.

Most habits hold a plain number there (points per completion). Variable
habits hold a RATE string instead: "1/m", ".5/m", "15+1/m" (base + rate per
minute). A rate is text, so a 0分 formula must never reference that cell
(bug 2026-10-03: "+'1n+'!AF5" for family broke the 0分 sum); the points are
computed from the minutes instead.
"""
from __future__ import annotations

import re

_RATE_RE = re.compile(r"^\s*(?:(\d+(?:\.\d+)?)\s*\+\s*)?(\d*\.?\d+)\s*/\s*m\s*$", re.IGNORECASE)


def parse_rate(cell) -> tuple[float, float] | None:
    """(base, per_minute) for a rate string like "15+1/m" or ".5/m"; None
    when the cell is a plain number, blank, or anything else."""
    if cell is None:
        return None
    m = _RATE_RE.match(str(cell))
    if not m:
        return None
    return float(m.group(1) or 0), float(m.group(2))


def rate_points(cell, minutes: float) -> int | None:
    """base + per_minute × minutes, rounded; None when `cell` is not a rate."""
    r = parse_rate(cell)
    if r is None:
        return None
    base, per = r
    return int(round(base + per * minutes))


# Base 分 per occurrence of a habit priced at base + 1分/min. did-fast credits
# them; janus previews the same number.
VARIABLE_1N_BASES: dict[str, int] = {"一起饭": 15, "aos": 15}
# Teaching sessions with the kids (fen.md xk87, 2026-10-29). "math" used to
# alias to the retired 问学 0n habit.
VARIABLE_SESSION_BONUS: dict[str, int] = {"math": 5, "english": 5, "中文": 5}


def session_points(name: str, minutes: float) -> int | None:
    """base + 1分/min for a session-priced habit, else None."""
    key = (name or "").strip().lower()
    base = VARIABLE_1N_BASES.get(key, VARIABLE_SESSION_BONUS.get(key))
    return None if base is None else int(round(base + minutes))


# 0n habits whose minutes Neon credits at a multiple (minutes → 分). The
# multiplier lives in a sheet formula, not row 5, so it is mirrored here for
# display only (writes still go through 0n and let the sheet do the math).
#   hiit: hcbi!Y = '0n'!AE*2 + 40  (the +40 is a flat daily hcbp base)
#   o314 / 冥想 / 其他人: 0分!V = '0n'!BA = AP*0.5 + SUM(AQ:AS), 1分 a minute;
#   hcmr writes o314's column (did-fast ZERO_N_ALIASES).
#   xk88: 0分!X = '0n'!AZ = SUM(AJ:AO), 1分 a minute; its row-2 30 isn't applied.
ZERO_N_MULTIPLIERS: dict[str, int] = {"hiit": 2, "o314": 1, "hcmr": 1, "冥想": 1, "其他人": 1,
                                      "xk88": 1}


def zero_n_points(habit: str, minutes: float) -> int | None:
    """分 Neon credits for `minutes` of a multiplied 0n habit, else None."""
    mult = ZERO_N_MULTIPLIERS.get((habit or "").strip().lower())
    return None if mult is None else int(round(mult * minutes))


# Outlook "speedy meetings" end 5 min early, so a 30-min slot shows as 25 and
# a 60-min slot as 50. A MEETING logged at exactly those lengths is credited
# the slot's value (JM 2026-10-22: "logging a 25m meeting should be marked as
# worth 30"). Only these two lengths, and only for meetings — callers decide
# what counts as one (a calendar event, or an entry titled like one) and pass
# the result to did-fast as an explicit [N]; habits/tasks never come here.
SPEEDY_MEETING_POINTS: dict[int, int] = {25: 30, 50: 60}


def speedy_meeting_points(minutes) -> int | None:
    """Points for a meeting of `minutes` when it's a speedy-meeting length
    (25 → 30, 50 → 60), else None (credit stays minutes as before)."""
    try:
        return SPEEDY_MEETING_POINTS.get(int(minutes))
    except (TypeError, ValueError):
        return None


def meeting_points(minutes) -> int:
    """What a logged meeting of `minutes` is worth: the speedy-meeting value
    when it applies, else the minutes themselves.

    Pass the CALENDAR length, not the time spent (JM 2026-12-09: "I want to
    incentivise meetings ending early, so the points should be the calendar
    duration of the meeting, not the actual duration"). Ending early costs
    nothing; running over earns nothing. Rule text: vault
    g245/neon-habit-principles/fen.md (Meta)."""
    return speedy_meeting_points(minutes) or int(minutes or 0)


# 0分!Q's own formula adds +9 whenever the 0g cell (0n!T) is marked.
_ZERO_N_BONUS: dict[str, int] = {"T": 9}
_WEIGHTS_CACHE: dict = {}


def zero_n_done_points(habit: str) -> int | None:
    """分 a plain 0₦ habit earns when marked done: its 0n row-2 weight (plus
    0g's +9 Q bonus). None when `habit` isn't a 0n column. did-fast never
    records these in completed-today.json's "points" (Excel's formula does
    the crediting), so janus used to show minutes for a habit closed in dtd
    (JM 2026-10-26: "set 0g in the timer, mark it done in dtd, janus should
    know the points")."""
    import time
    from neon import cols as neon_cols, rules as neon_rules
    col = neon_cols.maybe_col("0n", habit)
    if not col:
        return None
    if time.time() - _WEIGHTS_CACHE.get("at", 0) > 300:
        _WEIGHTS_CACHE.update(at=time.time(), w=neon_rules.load_weights())
    w = (_WEIGHTS_CACHE.get("w") or {}).get(col)
    if w is None:
        return None
    return int(round(w)) + _ZERO_N_BONUS.get(col, 0)
