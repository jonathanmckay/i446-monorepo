"""-1g suggestions from JM's own goal history (2026-12-26).

The -1g form offered a pool of one, the 0₲ ghost, and the 0₲ section is now
usually empty: of 144 goals typed into the form Nov 16 - Dec 26 the pool
covered 2. Across 232 archived build orders (898 block goals, 72% checked) the
goals are dominated by a few recurring templates ("300分 「15」", "200分",
"-1n", "tasks to 75"); a ranker over that history covered 47 of the same 144
(top 3) and the top pick matched about a quarter of block goals since July.

Two sources, logged under their own names so suggest_eval.py scores them:
  hist   goals typed in this block (and, at 0.3 weight, the neighbouring
         blocks) over the last HISTORY_DAYS days, recency-weighted (21-day
         half-life) and multiplied by the smoothed completion rate. One per
         template family, so 200分 / 300分 / 250 分 do not fill all three slots.
  carry  the latest goal left unchecked in the last CARRY_DAYS days (or in an
         earlier block today).

block_pool() is the pool the form, the -2n card and dtd's 😈 -1g card share:
the 0₲ prefill first when there is one (JM asked for it, 2026-11-02), then
hist, then carry. Pure stdlib and read-only: a full read of 120 snapshots is
~35 ms, so no cache. Archive roots resolve from $HOME at call time and can be
replaced with JM_1G_HISTORY_ROOTS (os.pathsep-separated) so tests never read
the vault.
"""
from __future__ import annotations

import datetime as dt
import os
import re
import sys as _sys
from collections import defaultdict
from pathlib import Path

_sys.path.insert(0, str(Path(__file__).resolve().parent))
import neon_blocks as nb  # noqa: E402

HISTORY_DAYS = 120
HALF_LIFE_DAYS = 21.0
ADJACENT_WEIGHT = 0.3
CARRY_DAYS = 3
POOL_MAX = 4

_CHECKBOX_RE = re.compile(r"^\s*- \[([ xX])\]\s*(\S.*)$")
# What makes two goals "the same goal": no {N} [N] (N) 「N」 ｛N｝ @code, no
# whitespace, casefolded (suggest_eval.normalize_goal plus JM's 「N」 marks).
_KEY_STRIP_RE = re.compile(r"\{\d+\}|\[\d+\]|「\d+」|｛\d+｝|\(\d{1,2}:\d{2}\)|\(\d+\)|@\w+|[✓✔]|\s+")
_TRAILING_RE = re.compile(r"(\s*(\{\d+\}?|\[\d+\]|｛\d+｝))+\s*$")


def goal_key(text: str) -> str:
    return _KEY_STRIP_RE.sub("", (text or "").casefold())


def goal_family(key: str) -> str:
    """Template family: digits collapsed, pts/points read as 分."""
    return re.sub(r"\d+", "#", key).replace("points", "分").replace("pts", "分")


def display_text(text: str) -> str:
    """The goal as offered: trailing {N}/[N] dropped (the form adds {10})."""
    return _TRAILING_RE.sub("", text).strip()


def history_roots() -> list[Path]:
    env = os.environ.get("JM_1G_HISTORY_ROOTS")
    if env is not None:
        return [Path(p).expanduser() for p in env.split(os.pathsep) if p]
    g = Path.home() / "vault" / "g245"
    return [g / "5e-1" / "v_logs", g / "archive", g / "v_logs"]


def _day_file(roots: list[Path], day: dt.date) -> Path | None:
    stamp = day.strftime("%Y.%m.%d")
    for r in roots:
        for p in (r / f"{stamp}-build-order.md", r / str(day.year) / stamp / "build-order.md"):
            if p.is_file():
                return p
    return None


def block_goals(text: str) -> dict[str, list[tuple[bool, str]]]:
    """{block: [(done, goal_text), ...]} from the `## -1₲` section; blank
    checkboxes skipped."""
    out: dict[str, list[tuple[bool, str]]] = defaultdict(list)
    if nb.NEG1_SECTION not in text:
        return out
    block = None
    for line in text[text.index(nb.NEG1_SECTION):].split("\n"):
        if line.startswith("## ") and line.strip() != nb.NEG1_SECTION:
            break
        if line.startswith("- "):
            block = nb._block_line_name(line) or None
            continue
        m = _CHECKBOX_RE.match(line)
        if block and m:
            out[block].append((m.group(1).lower() == "x", m.group(2).strip()))
    return out


def load_history(today: dt.date, days: int = HISTORY_DAYS,
                 roots: list[Path] | None = None) -> list[tuple[dt.date, str, bool, str]]:
    """[(date, block, done, text)] for the `days` days before `today`."""
    roots = history_roots() if roots is None else roots
    out = []
    for age in range(1, days + 1):
        day = today - dt.timedelta(days=age)
        p = _day_file(roots, day)
        if not p:
            continue
        try:
            goals = block_goals(p.read_text(encoding="utf-8"))
        except OSError:
            continue
        for block, items in goals.items():
            for done, text in items:
                out.append((day, block, done, text))
    return out


def rank_history(history, block: str, today: dt.date, exclude: set[str] = frozenset(),
                 k: int = 3) -> list[dict]:
    """Top `k` hist suggestions for `block`; `exclude` holds goal keys."""
    if block not in nb.BRANCHES:
        return []
    bi = nb.BRANCHES.index(block)
    score: dict[str, float] = defaultdict(float)
    n: dict[str, int] = defaultdict(int)
    done_n: dict[str, int] = defaultdict(int)
    latest: dict[str, tuple[dt.date, int, str]] = {}
    for day, b, done, text in history:
        if b not in nb.BRANCHES:
            continue
        dist = abs(nb.BRANCHES.index(b) - bi)
        w = 1.0 if dist == 0 else ADJACENT_WEIGHT if dist == 1 else 0.0
        key = goal_key(text)
        if not w or not key or key in exclude:
            continue
        age = (today - day).days
        score[key] += w * 0.5 ** (age / HALF_LIFE_DAYS)
        n[key] += 1
        done_n[key] += done
        stamp = (day, -dist)
        if key not in latest or stamp > latest[key][:2]:
            latest[key] = (day, -dist, text)
    ranked = sorted(score, key=lambda kk: (-score[kk] * (done_n[kk] + 1) / (n[kk] + 2), kk))
    out, families = [], set()
    for key in ranked:
        fam = goal_family(key)
        if fam in families:
            continue
        families.add(fam)
        out.append({"content": display_text(latest[key][2]), "source": "hist", "domain": ""})
        if len(out) >= k:
            break
    return out


def carry_goal(history, live_text: str, block: str, today: dt.date,
               exclude: set[str] = frozenset()) -> dict | None:
    """Most recent unchecked goal: earlier blocks today first, then the last
    CARRY_DAYS days, latest block first."""
    bi = nb.BRANCHES.index(block) if block in nb.BRANCHES else len(nb.BRANCHES)
    cands = []
    for b, items in block_goals(live_text or "").items():
        if b in nb.BRANCHES and nb.BRANCHES.index(b) < bi:
            cands += [(today, b, done, t) for done, t in items]
    cands += [r for r in history if (today - r[0]).days <= CARRY_DAYS]
    cands.sort(key=lambda r: (r[0], nb.BRANCHES.index(r[1]) if r[1] in nb.BRANCHES else -1),
               reverse=True)
    for day, b, done, text in cands:
        key = goal_key(text)
        if not done and key and key not in exclude:
            return {"content": display_text(text), "source": "carry", "domain": ""}
    return None


def _zerog_day() -> dt.date:
    return dt.date.fromisoformat(nb.zerog_day())


def block_pool(text: str, block: str, today: dt.date | None = None,
               history=None, skip: set[str] | None = None,
               include_zerog: bool = True, k: int = POOL_MAX) -> list[dict]:
    """The -1g pool for `block`: [0₲ prefill] + hist + carry, deduped, ≤ k.
    `text` is today's live build order. Goals already in the block and
    today's twice-rejected prefills are left out. Never raises."""
    try:
        today = today or _zerog_day()
        if skip is None:
            skip = nb.rejected_prefill_keys()
        # skip holds nb._goal_key strings (the rejection store's format);
        # goal_key() of one equals goal_key() of the goal it came from.
        skip_keys = {goal_key(s) for s in skip}
        present = {goal_key(t) for _, t in block_goals(text or "").get(block, [])}
        exclude = present | skip_keys
        pool: list[dict] = []
        seen: set[str] = set()

        def add(s):
            key = goal_key(s["content"]) if s else ""
            if key and key not in seen and len(pool) < k:
                seen.add(key)
                pool.append(s)

        if include_zerog:
            z = nb.zerog_prefill(text or "", block, skip=skip)
            if z:
                add({"content": z, "source": "0g", "domain": ""})
        hist = load_history(today) if history is None else history
        carry = carry_goal(hist, text, block, today, exclude)
        n_hist = max(0, k - len(pool) - (1 if carry else 0))
        carry_key = {goal_key(carry["content"])} if carry else set()
        for s in rank_history(hist, block, today, exclude | seen | carry_key, k=n_hist + 1):
            if len(pool) >= k - (1 if carry else 0):
                break
            add(s)
        if carry:
            add(carry)
        return pool
    except Exception:  # noqa: BLE001 - suggestions must never break a render
        return []


_DIGIT_RE = re.compile(r"[1-9]")
# A leading "- " bullet only; str.lstrip("- ") would also eat the "-" of "-1n".
_BULLET_RE = re.compile(r"^-\s+")


def resolve_lines(out: list[str], pool: list[dict], ghost_on: bool):
    """Pure: the form's raw lines -> (lines, picks, custom, rejected).

    Line 1 left empty with the ghost showing takes pool item 1. A bare digit
    1..len(pool) on any line takes that item (a bare digit is never a goal;
    "10" stays a goal). Expanded items get a "- " bullet so parse_goals_text
    does not split them on commas. A line typed equal to a pool item counts as
    its pick and is kept as typed. An item taken twice is kept once.
    `rejected` is pool item 1 when it was offered and not taken (the caller
    feeds it to note_prefill_rejected), else None."""
    lines = list(out)
    picks: list[int] = []
    custom: list[str] = []
    keys = [nb._goal_key(s["content"]) for s in pool]
    for i, raw in enumerate(out):
        t = (raw or "").strip()
        n = None
        if i == 0 and not t and ghost_on and pool:
            n = 1
        elif _DIGIT_RE.fullmatch(t) and int(t) <= len(pool):
            n = int(t)
        elif t and nb._goal_key(_BULLET_RE.sub("", t)) in keys:
            n = keys.index(nb._goal_key(_BULLET_RE.sub("", t))) + 1
            if n in picks:
                lines[i] = ""
            else:
                picks.append(n)
            continue
        if n is None:
            if t:
                custom.append(t)
            continue
        if n in picks:
            lines[i] = ""
            continue
        picks.append(n)
        lines[i] = "- " + pool[n - 1]["content"]
    rejected = pool[0]["content"] if pool and 1 not in picks else None
    return lines, picks, custom, rejected


def block_prefill(text: str, block: str, **kw) -> str | None:
    """Line-1 ghost for the form and the 😈 -1g card: the head of the pool."""
    pool = block_pool(text, block, **kw)
    return pool[0]["content"] if pool else None
