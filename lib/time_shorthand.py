"""Running-entry time shorthand: "835-", "0835-", "835 - lego", "lego 835-".

A start time, a dash and no end means "started then, still running". One
grammar for every janus client (JM 2026-12-28: "notation for currently
running events (ie 835- ) seems to be misparsed"): tg-fast (the typed-command
path of desktop janus and of the phone's /api/run) and desktop janus's edit
line call this module; the iOS app mirrors it in InkwellCore/TimeShorthand.swift.

The misparse: every pattern wanted exactly four digits, so the three-digit
"835-" fell through and became part of the description, on a timer started
now.

Rules
  - A time is 3 or 4 digits, HMM or HHMM, 00:00-23:59 ("860" is not a time).
  - With a dash, 3 or 4 digits both read as a time; spaces around the dash
    are fine ("835 - lego").
  - Without a dash only 4 digits do ("0835 lego"): "100 pushups" stays a name.
"""
from __future__ import annotations

import re

_TOK = r"\d{3,4}"


def hhmm4(tok) -> str | None:
    """"835" / "0835" / "8:35" -> "0835"; None when it is not a time of day."""
    m = re.fullmatch(r"(\d{1,2}):?([0-5]\d)", str(tok or "").strip())
    if not m or int(m.group(1)) > 23:
        return None
    return f"{int(m.group(1)):02d}{m.group(2)}"


_BARE_RE = re.compile(rf"^({_TOK})\s*-$")
_LEAD_DASH_RE = re.compile(rf"^({_TOK})\s*-\s*(\D.*)$", re.S)
_LEAD_SPACE_RE = re.compile(r"^(\d{4})\s+(.+)$", re.S)
# Trailing: "desc 0835", "desc 0835-", "desc 835-", each optionally before
# final "@code" / "#tag" tokens ("中文 835- #xk22", 2026-12-29: with only
# "@code" allowed there, a tag after the time kept the time in the name).
# Three digits need the dash.
_TRAIL_RE = re.compile(rf"\s(?:(\d{{4}})(?:\s*-)?|(\d{{3}})\s*-)(?=(?:\s+[@#]\S+)*\s*$)")
# Anywhere in an edit line: "0930-1000", "930-1000", "0930-", "930 - ".
_EDIT_RE = re.compile(rf"(?<![\w:])({_TOK})\s*-\s*({_TOK})?(?=\s|$)")


def bare_start(text: str) -> str | None:
    """"835-" alone -> "0835": the start of whatever is running now."""
    m = _BARE_RE.match((text or "").strip())
    return hhmm4(m.group(1)) if m else None


def leading_start(text: str) -> tuple[str, str] | None:
    """"835- lego" / "0835-lego" / "835 - lego" / "0835 lego" -> ("0835",
    "lego"). None when the text does not open with a start time."""
    t = (text or "").strip()
    for rx in (_LEAD_DASH_RE, _LEAD_SPACE_RE):
        m = rx.match(t)
        if m:
            at = hhmm4(m.group(1))
            if at and m.group(2).strip():
                return at, m.group(2).strip()
    return None


def trailing_start(text: str) -> tuple[str, str] | None:
    """"lego 835-" / "lego 0835" / "lego 835 - @xk87" -> ("0835", "lego
    [@xk87]"). None when the text does not end with a start time."""
    t = (text or "").strip()
    m = _TRAIL_RE.search(t)
    if not m:
        return None
    at = hhmm4(m.group(1) or m.group(2))
    rest = (t[:m.start()] + t[m.end():]).strip()
    return (at, rest) if at and rest else None


def edit_range(text: str) -> tuple[str, str | None, str] | None:
    """The time token of an edit line: (start "HHMM", end "HHMM" or None for
    still running, the text without the token). None when there is none, or
    when the digits are not times (they stay in the description)."""
    m = _EDIT_RE.search(text or "")
    if not m:
        return None
    start = hhmm4(m.group(1))
    end = hhmm4(m.group(2)) if m.group(2) else None
    if not start or (m.group(2) and not end):
        return None
    rest = (text[:m.start()] + " " + text[m.end():]).strip()
    return start, end, rest
