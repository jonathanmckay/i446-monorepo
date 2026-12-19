#!/usr/bin/env python3
"""The janus habit strip's data rules, shared by the phone clients.

tools/tg/janus.py renders the two-line strip under its header from an
AppleScript read of the 0n and hcbi sheets; tools/janus/mobile.py (the web
mirror and the iOS app's /api/timeline feed) builds the same strip from the
excel-http daemon (2026-11-10, JM: "for janus CLI and iOS ... only show the
-1n tasks that are not done, as well as ... the total number of calories
eaten today on the hcb line"). The terminal keeps its own, test-pinned parse
loop in fetch_habits_today; this module is the phone-side twin of those
rules, and lib/test_habit_strip.py holds a parity test that feeds both the
same rows.

Pure: no I/O, no Excel. Callers hand in the header row and today's row.
"""
from __future__ import annotations

# Mirrors janus.py's HABIT_COLOR_DOMAIN / _HABIT_STRIP_SKIP / HABIT_YTD_CELLS
# keys. A habit not listed here still renders, in a neutral chip.
HABIT_COLOR_DOMAIN = {
    "睡觉": "睡觉", "cpap": "hcb", "wake up": "hcb", "i444": "i444", "i447": "i447",
    "charge": "infra", "tmrw": "g245", "2nd hci": "hci", "1st hci": "hci", "小洗": "hci", "大洗": "hci",
    "ibx s897": "s897", "新闻": "hcmc", "词汇": "hcmc", "night hcmc": "hcmc",
    "0t": "n156", "₦156": "n156", "0l": "g245", "0g": "g245",
    "stats i9": "i9", "notes": "i9", "ibx i9": "i9", "push": "g245", "teams": "i9",
    "slack github": "i9", "slack m5x2": "m5x2", "ibx m5x2": "m5x2", "m5x2 stats": "m5x2",
    "早餐": "hcb", "hiit": "hcb", "问学": "家", "xk20": "xk88", "xk22": "xk88",
    "xk26": "xk88", "qft": "hcm", "ontime": "xk87", "xk88": "xk88", "nvc": "xk87", "nvc + e": "xk87", "ص": "hcm",
    "o314": "hcm", "冥想": "hcm", "其他人": "hcm",
}
HABIT_STRIP_SKIP = {
    "mee", "日", "n color", "⎣∀clr", "#",
    # User-requested exclusions (2026-07-20): tracked in Neon, not wanted here.
    "词汇", "slack github", "问学",
    # Retired 0n column (2026-11-24).
    "qft",
    # Kid time sums, not a daily need (JM 2026-11-30).
    "xk20", "xk22",
}
# Minimum-commitment habits: a ±N YTD standing (0n!AQ375:AS375), never a
# daily done/pending chip.
HABIT_YTD_NAMES = ("o314", "冥想", "其他人")
HABIT_YTD_COLORS = {"o314": "#7c4dff", "冥想": "#aa00ff", "其他人": "#673ab7"}
PRAYER = "ص"

# hcbi Daily Dozen categories, E:O header order (one per day row; the
# quarter/annual blocks below the days split them across two rows).
DAILY_DOZEN_ORDER = ["bn", "br", "fr", "cr", "gr", "vg", "fx", "g", "nt", "sp", "wtr"]
DAILY_DOZEN_COLORS = {
    "bn": "#880e4f", "br": "#ff1744", "fr": "#ff4136", "cr": "#1b5e20", "gr": "#00e676",
    "vg": "#ff6d00", "fx": "#fec4a4", "g": "#ffd600", "nt": "#8b3a00", "sp": "#e65100",
    "wtr": "#2979ff",
}
# Servings a day per category, the sheet's own: each quarter cell is
# =SUM(E<q>)-(COUNT(E<q>)*target) (hcbi!E380:O381). A logged day counts; a
# blank (unlogged) cell does not, as with Excel's COUNT.
DAILY_DOZEN_TARGETS = {"bn": 2, "br": 1, "fr": 3, "cr": 1, "gr": 2, "vg": 2,
                       "fx": 1, "g": 1, "nt": 1, "sp": 1, "wtr": 2}
# hcb:io ledger constants, the sheet's own (hcbi!C<day>, X380:Y380): food 分
# (AA) over par 86, an unlogged day's AA of -50 counts 0, and hcbp is charged
# 45 a day once the day has passed (or today, once today has any hcbp).
FOOD_PAR, UNLOGGED_FOOD, HCBP_PAR = 86, -50, 45
# Caffeine 分 (hcbi W) ride in ∑c (AA ends "+W") but are no part of hcb:io:
# the ledger's food is X (=AA-W), and caffeine is its own weekly chip (JM
# 2026-12-14: "separate the caffeine scores and sum from the overall io sum").
CAF_COLOR = "#6f4e37"
# Day rows start at hcbi row 3 (row 2 holds sheet-level totals).
FIRST_DAY_ROW = 3


def week_start(day):
    """The Thursday that opens the hcb week (Thu-Wed, the /1hcb week)
    containing `day`. Was Sun-Sat for a few hours on 2026-12-12; JM the same
    day: "the current week delta ... -3 for berries, -4 for fruit", which is
    the Thursday week with today counted."""
    import datetime as _dt
    return day - _dt.timedelta(days=(day.weekday() - 3) % 7)


def week_days_from_e_aa(rows: list, last_day) -> list:
    """hcbi E:AA read_range rows, oldest first and ending on `last_day`, ->
    week_standing's (date, [E..O], Y, Z, AA, W) days."""
    import datetime as _dt
    out, n = [], len(rows)
    for i, r in enumerate(rows):
        r = list(r) + [""] * (23 - len(r))
        out.append((last_day - _dt.timedelta(days=n - 1 - i), r[0:11], r[20], r[21], r[22], r[18]))
    return out


def week_caf(days: list) -> float | None:
    """The week's caffeine 分: SUM of the days' hcbi!W (the 6th field of
    week_standing's day tuples). None when no day carries a figure, so the
    chip stays off rather than showing a 0 nobody logged."""
    vals = [v for v in (_num(d[5]) for d in days if len(d) > 5) if v is not None]
    return sum(vals) if vals else None


def week_standing(days: list, today) -> tuple[list[tuple[str, float]], float | None, float | None]:
    """This week's nutrition bar (JM 2026-12-12: "should show the weekly sums
    not annual sums") from the week's hcbi day rows: `days` = [(date, [E..O],
    Y, Z, AA[, W])], Thursday through the viewed day; `today` is the real date
    (the sheet's TODAY()). W, the day's caffeine 分, comes off ∑c before the
    food part is taken (hcbi!X, JM 2026-12-14); a day without it is read as
    before. Returns:
      dozen: [(category, SUM - DAYS*target)] for every category: the week's
             delta against target for each day so far, the viewed day
             included and a blank cell counting 0 (JM 2026-12-12: Thu-Sat
             with fruit 4, 1, blank reads -4, not the logged days' -1);
      hcb:   the week's hcb:io ledger movement, SUM of each day's hcbi!C
             (food part + hcbp part), recomputed here rather than read
             because C uses N(), which the Neon book cannot evaluate;
      hcbp:  the hcbp part alone: Z (Y before Z existed) minus 45 a charged day.
    hcb/hcbp are None for an empty week."""
    sums = {k: 0.0 for k in DAILY_DOZEN_ORDER}
    food = hcbp = 0.0
    for day, servings, y, z, aa, *caf in days:
        for key, v in zip(DAILY_DOZEN_ORDER, list(servings) + [""] * 11):
            f = _num("" if v is None else v)
            if f is not None:
                sums[key] += f
        a = _num("" if aa is None else aa)
        if a is not None:
            a -= (_num(caf[0]) if caf else None) or 0.0          # ∑c less caffeine: the sheet's food (X)
        food += -FOOD_PAR if a is None else (0.0 if abs(a - UNLOGGED_FOOD) < 1e-9 else a - FOOD_PAR)
        yv = _num("" if y is None else y) or 0.0
        zv = _num("" if z is None else z)
        charged = day < today or (day == today and yv != 0)
        hcbp += (yv if zv is None else zv) - (HCBP_PAR if charged else 0)
    if not days:
        return [], None, None
    dozen = [(k, sums[k] - len(days) * DAILY_DOZEN_TARGETS[k]) for k in DAILY_DOZEN_ORDER]
    return dozen, food + hcbp, hcbp


# A Daily Dozen chip is the week's delta on the category's fill. It was a
# bare colour block for three days (2026-12-16, a misreading of "show the
# color if the delta is <1"); JM 2026-12-19: "chips with colors but no
# numbers populated". The <1 rule picks which chips show (dozen_owed), it
# never meant an empty chip.
def dozen_text(v: float) -> str:
    """A chip's number: "-3", "-3.2", "0" (never "-0")."""
    return f"{round(v, 1) + 0.0:g}"


WEEK_DAYS = 7


def dozen_owed(dozen: list, n_days: int | None = None) -> list:
    """The categories worth a chip, from week_standing's [(category, delta)]
    over `n_days` days so far (JM 2026-12-16: "have it disappear if it is
    satisfied for the week ... show the color if the delta is <1"): a
    category shows while its delta is under 1 (0 included: tomorrow's serving
    is still owed) and the whole week's quota, 7 * target, is not yet eaten.
    Without `n_days` (the terminal's quarter fallback, whose figures are not
    weekly) only a category behind (< 0) shows."""
    out = []
    for k, v in dozen:
        if n_days is None:
            if v < 0:
                out.append((k, v))
            continue
        t = DAILY_DOZEN_TARGETS.get(k, 0)
        if v < 1 and v + n_days * t < WEEK_DAYS * t:
            out.append((k, v))
    return out


def _num(s) -> float | None:
    try:
        return float(str(s).strip())
    except (ValueError, AttributeError, TypeError):
        return None


def parse_habit_row(headers: list, values: list) -> dict:
    """Today's 0n row -> {"pending": [name], "done": [(name, value)],
    "prayer": float | None}. The terminal's rules (fetch_habits_today):
    blank or unparseable = pending; an EXPLICIT 0 = marked N/A today, off
    both lists; ص is a counter, not a habit; bookkeeping/skip-listed/YTD
    columns never appear. A blank ص cell is 0 prayers, not unknown."""
    pending: list[str] = []
    done: list[tuple[str, float]] = []
    prayer: float | None = 0.0
    for h, v in zip(headers, values):
        name = str(h or "").strip()
        val = str(v if v is not None else "").strip()
        if not name:
            continue
        if name == PRAYER:
            p = _num(val)
            if p is not None:
                prayer = p
            continue
        if name.lower() in HABIT_STRIP_SKIP or name.lower() in HABIT_YTD_NAMES:
            continue
        if not val:
            pending.append(name)
            continue
        f = _num(val)
        if f is None:
            pending.append(name)
            continue
        if f == 0:
            continue
        done.append((name, f))
    return {"pending": pending, "done": done, "prayer": prayer}


def kcal_int(raw) -> int | None:
    """hcbi!U as whole kcal; None when blank/unreadable, so the chip stays
    off rather than showing a 0 the sheet doesn't hold."""
    v = _num(raw)
    return int(round(v)) if v is not None else None


def strip_chips(parsed: dict, *, colors: dict, ytd: dict | None = None,
                dozen: list | None = None, hcb_total=None, kcal=None,
                hcb_year=None, caf=None) -> dict:
    """The two lines as [{"text", "bg"}] chips, the terminal's order:
    line 1 = YTD standings at or below zero, the year's "hcb:io ±N"
    (`hcb_year`, hcbi!X388; JM 2026-12-12), pending names (domain fill),
    "ص N"; line 2 = one chip per Daily Dozen category in `dozen` (the
    caller's dozen_owed pick), its weekly delta on the category's fill, "hcb ±N" (always, signed),
    the week's "caf ±N" (`caf`, week_caf; JM 2026-12-14), "kcal N". `colors`
    is the client's PROJECT_COLORS."""
    def dom(name):
        return colors.get(HABIT_COLOR_DOMAIN.get(name.lower(), ""), "#444444")
    # YTD standings lead line 1, as in the terminal (JM 2026-12-05).
    line1 = [{"text": f"{name} {v:+g}", "bg": HABIT_YTD_COLORS.get(name, "#7c4dff")}
             for name, v in (ytd or {}).items() if v is not None and v <= 0]
    if hcb_year is not None:
        line1.append({"text": f"hcb:io {int(round(hcb_year)):+d}", "bg": colors.get("hcb", "#f81d78")})
    line1 += [{"text": n, "bg": dom(n)} for n in parsed.get("pending", [])]
    if parsed.get("prayer") is not None:
        line1.append({"text": f"{PRAYER} {parsed['prayer']:g}", "bg": dom(PRAYER)})
    line2 = [{"text": dozen_text(v), "bg": DAILY_DOZEN_COLORS.get(k, "#444444")} for k, v in (dozen or [])]
    if hcb_total is not None:
        line2.append({"text": f"hcb {int(round(hcb_total)):+d}", "bg": colors.get("hcb", "#f81d78")})
    if caf is not None:
        line2.append({"text": f"caf {int(round(caf)):+d}", "bg": CAF_COLOR})
    if kcal is not None:
        line2.append({"text": f"kcal {kcal:d}", "bg": colors.get("hcb", "#f81d78")})
    return {"line1": line1, "line2": line2}
