"""Line-based three-way merge for the phone's full-text edits of new-notes.

2026-10-21: a put from the phone carried a base the desktop had since moved
past (/notes cleared the inbox); the server kept the desktop copy as a
conflict file and let the phone's stale text win, so the live file lost the
clear. Now the server merges: base = the version the phone edited (kept in
the snapshot store), ours = the file on ix, theirs = the phone's text.

Rules, per region of the base that differs: changed on one side only takes
that side; identical changes apply once; where both sides touched the same
region, lines one side merely ADDED are kept after the other side's version
(an inbox is append-mostly, so "desktop cleared, phone appended" yields just
the appended lines); anything else keeps ix's version plus the lines the
phone typed or edited (2026-12-11, was conflict markers, which resurrected a
/notes clear whenever the phone had edited a stale copy).
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Dict, List, Optional, Tuple


def _inserts_only(base: List[str], side: List[str]) -> Optional[List[str]]:
    """If `side` differs from `base` only by added lines, return them in order."""
    ins: List[str] = []
    for tag, _i1, _i2, j1, j2 in SequenceMatcher(None, base, side, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if tag != "insert":
            return None
        ins.extend(side[j1:j2])
    return ins


def _nl(text: str) -> str:
    return text if not text or text.endswith("\n") else text + "\n"


_DATE_HDR = re.compile(r"^\s*\d{4}[.\-/]\d{1,2}[.\-/]\d{1,2}\s*$")


def _phone_additions(base: List[str], side: List[str], keep: List[str]) -> List[str]:
    """Lines `side` inserted or rewrote relative to `base`, in order. A date
    header the phone kept above an addition travels with
    it (the nearest one above; skipped when `keep` already has it), so new
    lines never lose their day."""
    out: List[str] = []
    for tag, _i1, _i2, j1, j2 in SequenceMatcher(None, base, side, autojunk=False).get_opcodes():
        if tag in ("insert", "replace"):
            hdr = next((side[k] for k in range(j1 - 1, -1, -1) if _DATE_HDR.match(side[k])), None)
            if hdr is not None and hdr not in keep and hdr not in out:
                out.append(hdr)
            out.extend(side[j1:j2])
    return out


def drop_delivered(base: str, theirs: str, delivered: str) -> Tuple[str, int]:
    """Take out of the phone's text the lines it is re-sending from a stale
    buffer. 2026-12-12: a put queued offline carried a base two puts behind
    the phone's last landed one; /notes had since filed those lines into
    Todoist and cleared the inbox, and the merge read them as newly typed and
    put a filed request back. `delivered` is the text this phone last sent
    that the server took. A line `theirs` adds relative to `base` which
    `delivered` already held (beyond what `base` holds) reached ix before:
    ix has it or has deleted it, and either way the phone must not add it
    again. Blank lines stay. A date header stays unless every line it heads
    was dropped. Returns (text, lines dropped); `theirs` untouched when 0."""
    b = _nl(base).splitlines(keepends=True)
    c = _nl(theirs).splitlines(keepends=True)
    have: Dict[str, int] = {}
    for ln in _nl(delivered).splitlines(keepends=True):
        if ln.strip():
            have[ln] = have.get(ln, 0) + 1
    for ln in b:
        if have.get(ln):
            have[ln] -= 1
    out: List[str] = []
    dropped = 0
    for tag, _i1, _i2, j1, j2 in SequenceMatcher(None, b, c, autojunk=False).get_opcodes():
        if tag == "equal":
            out.extend(c[j1:j2])
            continue
        run = c[j1:j2]
        gone = [False] * len(run)
        for k, ln in enumerate(run):
            if ln.strip() and not _DATE_HDR.match(ln) and have.get(ln):
                have[ln] -= 1
                gone[k] = True
        for k, ln in enumerate(run):
            if not (_DATE_HDR.match(ln) and have.get(ln)):
                continue
            end = next((m for m in range(k + 1, len(run)) if _DATE_HDR.match(run[m])), len(run))
            under = range(k + 1, end)
            if any(gone[m] for m in under) and not any(run[m].strip() and not gone[m] for m in under):
                have[ln] -= 1
                gone[k] = True
        dropped += sum(gone)
        out.extend(ln for k, ln in enumerate(run) if not gone[k])
    if not dropped:
        return theirs, 0
    return "".join(out), dropped


def merge3(base: str, ours: str, theirs: str, ours_label: str = "ix", theirs_label: str = "phone",
           info: Optional[dict] = None) -> Tuple[str, bool]:
    """Returns (merged_text, had_conflict). Output always ends in a newline.
    had_conflict is always False since 2026-12-11 (no more markers); `info`,
    when given, gets lossy=True if a region rewritten on both sides was
    resolved by dropping base lines the phone kept but ix deleted."""
    b = _nl(base).splitlines(keepends=True)
    a = _nl(ours).splitlines(keepends=True)
    c = _nl(theirs).splitlines(keepends=True)
    a_of: Dict[int, int] = {}
    c_of: Dict[int, int] = {}
    for blk in SequenceMatcher(None, b, a, autojunk=False).get_matching_blocks():
        for k in range(blk.size):
            a_of[blk.a + k] = blk.b + k
    for blk in SequenceMatcher(None, b, c, autojunk=False).get_matching_blocks():
        for k in range(blk.size):
            c_of[blk.a + k] = blk.b + k
    out: List[str] = []
    conflict = False
    bi = ai = ci = 0
    n = len(b)
    while True:
        # base lines stable on both sides pass straight through
        while bi < n and a_of.get(bi) == ai and c_of.get(bi) == ci:
            out.append(b[bi])
            bi += 1
            ai += 1
            ci += 1
        if bi >= n and ai >= len(a) and ci >= len(c):
            break
        # the region up to the next line stable on both sides
        bj = bi
        while bj < n and not (bj in a_of and bj in c_of and a_of[bj] >= ai and c_of[bj] >= ci):
            bj += 1
        aj, cj = (a_of[bj], c_of[bj]) if bj < n else (len(a), len(c))
        bchunk, achunk, cchunk = b[bi:bj], a[ai:aj], c[ci:cj]
        if achunk == cchunk:
            out.extend(achunk)
        elif achunk == bchunk:
            out.extend(cchunk)
        elif cchunk == bchunk:
            out.extend(achunk)
        else:
            c_ins = _inserts_only(bchunk, cchunk)
            a_ins = _inserts_only(bchunk, achunk)
            if c_ins is not None and a_ins is not None:
                # both only added: one side's additions may extend the other's
                if c_ins[: len(a_ins)] == a_ins:
                    out.extend(cchunk)
                elif a_ins[: len(c_ins)] == c_ins:
                    out.extend(achunk)
                else:
                    out.extend(achunk)
                    out.extend(c_ins)
            elif c_ins is not None:
                out.extend(achunk)
                out.extend(c_ins)
            elif a_ins is not None:
                out.extend(cchunk)
                out.extend(a_ins)
            else:
                # Both sides rewrote the region (2026-12-11: the phone kept
                # typing on a stale copy while /notes cleared the inbox, and
                # conflict markers here put 44 sorted lines back). Ours wins
                # whole; the phone adds only what it typed or edited. Base
                # lines it merely kept were deleted on ix and stay deleted
                # (the server archives its pre-merge copy). Nothing typed is
                # lost; the cost is a possible near-duplicate line.
                if info is not None:
                    info["lossy"] = True
                out.extend(achunk)
                out.extend(_phone_additions(bchunk, cchunk, achunk))
        bi, ai, ci = bj, aj, cj
    return "".join(out), conflict
