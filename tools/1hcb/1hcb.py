#!/usr/bin/env python3
"""1hcb — weekly health/body survey, runnable from dtd (`1 hcb` card).

Asks three questions and writes them to the hcbi tab of Neon on the row of
the hcb week's Thursday (the hcb week runs Thu-Wed; every weekly entry since
2026-01-01 sits on a Thursday row):

    1. lowest weight this week   -> BG (Weight)
    2. what did you learn        -> BH (Notes)
    3. goals for this week       -> BJ (Goals (w/hci))

then completes the `1 hcb` habit through the normal /did path. The /1hcb
skill runs the same survey (via --weight/--learned/--goals) before its food
log analysis.

Above the survey it prints a report on the week just ended (the previous
Thursday through yesterday's Wednesday): hcbp vs 45分/day, days moved,
s+hcbp (social) vs 60, calories vs 1800, food groups vs the Daily Dozen,
and the year's hcb ledger (hcbi X384) at the start and end of that week
(2026-10-30), then a 1-4 sentence read on the week with suggestions for this
one (2026-11-05).

Usage:
  python3 1hcb.py                    # this hcb week (Thursday on/before today)
  python3 1hcb.py 2026-10-15         # the hcb week containing that date
  python3 1hcb.py --print-context    # show last week's answers, write nothing
  python3 1hcb.py --weight 191.4 --learned "..." --goals "..." [--no-mark]
  python3 1hcb.py --detach           # dtd: save in a detached child, exit at once
  python3 1hcb.py --from-json FILE   # write a saved answers file (the --detach
                                     # child; also how a failed save is replayed)
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path.home() / "i446-monorepo/lib"))
from neon import excel  # noqa: E402
from neon.weeks import fiscal_week_label  # noqa: E402
from review_form_writer import run_bounded  # noqa: E402
from survey_input import read_line, read_multiline  # noqa: E402
import dtd_hide  # noqa: E402  optimistic dtd row-hide for the card --detach closes
import form_detach  # noqa: E402  dtd status line + detached child (--detach)

SHEET = "hcbi"
COLS = {"weight": "BG", "learned": "BH", "goals": "BJ"}
HABIT = "1 hcb"
DID_RUN = Path.home() / "i446-monorepo/tools/did/run.py"
DID_FAST = Path.home() / "i446-monorepo/tools/did/did-fast.py"
CLAIMS = Path.home() / "i446-monorepo/tools/did/agent_claims.py"
# --detach: the answers wait here until the child has written them, and stay
# here if it could not (not /tmp: macOS reaps it, and nothing else holds them).
RECOVERY_DIR = Path.home() / ".cache/1hcb-recovery"
LOG = Path.home() / ".cache/1hcb.log"      # the --detach child's stdout/stderr
DIM, BOLD, RESET = "\033[2m", "\033[1m", "\033[0m"
GREEN, RED = "\033[32m", "\033[31m"

# ── weekly report ────────────────────────────────────────────────────────────
# Targets are the sheet's own: the year ledger (hcbi X384) is, per quarter,
# SUMIF(food,"<>-50") - COUNTIF(food,"<>-50")*86 + SUM(hcbp) -
# COUNTIF(hcbp,"<>0")*45. Food 分 is col X (=AA-W: ∑c less the day's caffeine)
# on every row; Q3 and Q4 (rows 188 on) read AA, caffeine and all, until
# 2026-12-14, when JM took caffeine out of hcb:io and the sheet's C and quarter
# cells went back onto X. -50 is an unlogged day. AA's score penalizes calories
# over 1800 and scores servings out of 21 a day, and protein against 140g
# (100g before 2026-12-10).
FOOD_TARGET, HCBP_TARGET, CAL_CEILING, PROTEIN_TARGET = 86, 45, 1800, 140  # protein 100 -> 140 from 2026-12-10 (hcbi AA rows 346+)
SOCIAL_TARGET = 60          # 1n+ s+hcbp weekly target (the /1s reviews' x/60)
# From this day the ledger charges hcbp's 45 on every elapsed day; before it
# exercise 分 often sat on 0分!W instead of Y, so only active days are charged.
CHARGE_ALL_FROM = _dt.date(2026, 9, 28)
REPORT_LAST_ROW = 400       # day rows end at 369, the ledger rows sit below
# hcbi E..O, Daily Dozen order, codes as in /ate: gr is greens, g is grains.
# Grains have no goal (JM 2026-11-05), but AA still scores their servings, so
# the report's total keeps them; the goals sum to 17 of AA's 21.
FOOD_GROUPS = (("bn", "beans", 3), ("br", "berries", 1), ("fr", "fruit", 3),
               ("cr", "cruciferous", 1), ("gr", "greens", 2), ("vg", "vegetables", 2),
               ("fx", "flax", 1), ("g", "grains", None), ("nt", "nuts", 1),
               ("sp", "spices", 1), ("wtr", "water", 2))  # water 3 -> 2 (JM 2026-12-07)
ANALYSIS_MODEL = "claude-opus-5-5"
ANALYSIS_TIMEOUT = 30       # s; the survey must not wait on it for long
KEY_FILES = (Path.home() / "vault" / ".env", Path.home() / ".zshrc")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
WEEKDAYS = {"M", "T", "W", "Th", "F", "S"}
# Offsets inside a B:AA read_range row.
_B, _C, _E, _P, _U, _X, _Y, _Z, _AA = 0, 1, 3, 14, 19, 22, 23, 24, 25
# hcbi Z (2026-12-10 on) is the hcbp that counts. It was Y capped at
# HCBP_TARGET*7 per Thu-Wed week (JM 2026-12-05) until JM removed the cap
# 2026-12-16 ("if I burn more calories it still counts against food eaten");
# Z is now =Y, so the "capped" note below no longer fires. 0分!W
# and the ledger read Z from that row on; earlier rows have no Z, so Y.
_BULLET = re.compile(r"^\s*[•*\-]\s*")


def week_thursday(d: _dt.date) -> _dt.date:
    """The Thursday that starts the Thu-Wed hcb week containing d."""
    return d - _dt.timedelta(days=(d.weekday() - 3) % 7)


def md(d: _dt.date) -> str:
    return f"{d.month}/{d.day}"


def bullets(text: str) -> str:
    """One '• ' bullet per non-blank line (the sheet's existing style)."""
    lines = [_BULLET.sub("", ln).strip() for ln in (text or "").splitlines()]
    return "\n".join("• " + ln for ln in lines if ln)


def parse_weight(text: str) -> float | None:
    try:
        w = float((text or "").strip())
    except ValueError:
        return None
    return w if 80 <= w <= 400 else None


def _clean(v) -> str:
    s = str(v or "").strip()
    return "" if s == "missing value" else s


def read_week(thursday: _dt.date) -> dict:
    out = {}
    for key, col in COLS.items():
        r = excel.read(SHEET, col, date=md(thursday))
        if not r.get("ok"):
            raise RuntimeError(f"read {SHEET}!{col} {md(thursday)}: {r.get('error')}")
        out[key] = _clean(r.get("value"))
    return out


def write_week(thursday: _dt.date, weight: float, learned: str, goals: str) -> None:
    for key, val in (("weight", f"{weight:g}"), ("learned", learned), ("goals", goals)):
        if key != "weight" and not val:
            continue
        r = excel.write(SHEET, COLS[key], date=md(thursday), value=val, src="1hcb survey")
        if not r.get("ok"):
            raise RuntimeError(f"write {SHEET}!{COLS[key]} {md(thursday)}: {r.get('error')}")


def num(v) -> float | None:
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _food_raw(row: list, abs_row: int):
    return row[_X]                      # caffeine-free on every row (2026-12-14); abs_row kept for callers


def counted_hcbp(row: list) -> float:
    """The day's hcbp as 0分 and the ledger count it: capped Z, else raw Y."""
    z = num(row[_Z]) if len(row) > _Z else None
    return z if z is not None else (num(row[_Y]) or 0)


def ledger_contrib(row: list, abs_row: int, *, charged: bool | None = None) -> float:
    """One day row's share of the year ledger, with Excel's semantics: COUNTIF
    "<>-50" also counts text and blanks, which SUMIF skips.

    hcbp: the counted figure less 45 on every charged day. Since 2026-12-05
    the sheet charges every elapsed day from 9/28 on (when hcbp started
    landing in Y), and today once it is active (`charged`; None keeps the old
    "Y <> 0" rule, still the sheet's rule before 9/28). The ledger is hcb:io,
    food in and exercise out only: hcb 分 typed onto 0分!W outside hcbi do
    not count in it (JM 2026-12-05)."""
    food = _food_raw(row, abs_row)
    hcbp = counted_hcbp(row)
    t = 0.0
    if num(food) != -50:
        t += (num(food) or 0) - FOOD_TARGET
    if charged is None:
        charged = num(row[_Y]) != 0
    t += hcbp - (HCBP_TARGET if charged else 0)
    return t


def build_report(rows: list, first_row: int, social: dict | None = None,
                 first_date: _dt.date | None = None, today: _dt.date | None = None) -> list[str]:
    """Report lines for the 7 day rows starting at rows[0] (sheet row
    `first_row`). `rows` is a B:AA read_range that runs on past the day rows
    to the year-ledger row. `social` maps a 1n+ week label to its s+hcbp.
    `first_date` (rows[0]'s date) and `today` give the ledger's charged days."""
    def pad(r):
        return list(r) + [""] * (_AA + 1 - len(r))
    rows = [pad(r) for r in rows]
    week = rows[:7]
    logged_i = [i for i, r in enumerate(week) if num(_food_raw(r, first_row + i)) != -50]
    logged = [week[i] for i in logged_i]
    n = len(logged)
    out = []

    def mark(ok: bool, text: str) -> str:
        return (GREEN if ok else RED) + text + RESET

    hcbp = [num(r[_Y]) or 0 for r in week]
    counted = sum(counted_hcbp(r) for r in week)
    moved = sum(1 for v in hcbp if v > 0)
    raw = f" (did {sum(hcbp):.0f}, capped)" if sum(hcbp) > counted + 0.5 else ""
    line = (f"hcbp   {mark(counted >= HCBP_TARGET * 7, f'{counted:.0f}分')} / "
            f"{HCBP_TARGET * 7} ({HCBP_TARGET}/day){raw} · moved {mark(moved == 7, f'{moved}/7')} days")
    if social:
        line += " · social " + " ".join(
            f"{wk} {mark((num(v) or 0) >= SOCIAL_TARGET, f'{num(v) or 0:g}')}/{SOCIAL_TARGET}"
            for wk, v in social.items())
    out.append(line)

    cals = [num(r[_U]) for r in week if (num(r[_U]) or 0) > 0]
    if cals:
        avg = sum(cals) / len(cals)
        over = sum(1 for c in cals if c > CAL_CEILING)
        prot = [num(r[_P]) or 0 for r in logged]
        pavg = sum(prot) / len(prot) if prot else 0
        out.append(f"cal    avg {mark(avg <= CAL_CEILING, f'{avg:.0f}')} ({len(cals)} days logged) · "
                   f"over {CAL_CEILING} on {mark(over == 0, str(over))} · "
                   f"protein {mark(pavg >= PROTEIN_TARGET, f'{pavg:.0f}g')}/{PROTEIN_TARGET}")
    else:
        out.append("cal    no calories logged")

    if n:
        food = sum(num(_food_raw(week[i], first_row + i)) or 0 for i in logged_i) / n
        avgs = [(code, name, tgt, sum(num(r[_E + k]) or 0 for r in logged) / n)
                for k, (code, name, tgt) in enumerate(FOOD_GROUPS)]
        total = sum(a for *_, a in avgs)
        out.append(f"food   {mark(food >= FOOD_TARGET, f'{food:.0f}分')}/day vs {FOOD_TARGET} · "
                   f"Daily Dozen {mark(total >= 21, f'{total:.1f}')}/21 per day ({n} days)")
        goals = sorted((a / tgt, name, a, tgt) for code, name, tgt, a in avgs if tgt)
        out += [f"       {name:<12}{mark(a >= tgt, f'{a:>4.1f}')} / {tgt}"
                for _, name, a, tgt in goals]
    else:
        out.append("food   nothing logged")

    day_idx = []
    for i, r in enumerate(rows):
        if str(r[_C]).strip() not in WEEKDAYS:
            break
        day_idx.append(i)
    total = next((num(r[_X]) for r in rows[len(day_idx):]
                  if (num(r[_B]) or 0) >= 2000 and num(r[_X]) is not None), None)
    if total is not None:
        def contrib(i):
            charged = None
            if first_date is not None and today is not None:
                d = first_date + _dt.timedelta(days=i)
                if d >= CHARGE_ALL_FROM:
                    charged = d < today or (d == today and num(rows[i][_Y]) != 0)
            return ledger_contrib(rows[i], first_row + i, charged=charged)
        tail = lambda k: sum(contrib(i) for i in day_idx if i >= k)
        start, end = total - tail(0), total - tail(7)
        out.append(f"ledger {start:,.0f} → {mark(end >= start, f'{end:,.0f}')} "
                   f"({end - start:+,.0f} this week; year now {total:,.0f})")
    else:
        out.append("ledger not found below the day rows")
    return out


def week_report(thu: _dt.date) -> list[str]:
    """Report on the hcb week before `thu` (prev Thursday..Wednesday)."""
    prev, wed = thu - _dt.timedelta(days=7), thu - _dt.timedelta(days=1)
    row = excel.lookup_row(SHEET, md(prev))
    if not row:
        raise RuntimeError(f"no hcbi row for {md(prev)}")
    r = excel.read_range(SHEET, f"B{row}:AA{max(REPORT_LAST_ROW, row + 30)}")
    if not r.get("ok"):
        raise RuntimeError(f"read hcbi B{row}:AA: {r.get('error')}")
    social = {}
    for wk in dict.fromkeys((fiscal_week_label(prev), fiscal_week_label(wed))):
        s = excel.read("1n+", "F", date=wk)
        social[wk] = _clean(s.get("value")) if s.get("ok") else "?"
    head = f"{BOLD}week {prev:%a %-m/%-d} – {wed:%a %-m/%-d}{RESET}"
    return [head] + build_report(r["rows"], row, social, first_date=prev,
                                 today=_dt.date.today())


def _api_key() -> str | None:
    """ANTHROPIC_API_KEY from the env, else ~/vault/.env or ~/.zshrc (dtd's
    forms don't source .zshrc). Same lookup as tools/did/shorten.py."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        return key
    for path in KEY_FILES:
        try:
            m = re.search(r"^(?:export\s+)?ANTHROPIC_API_KEY=[\"']?([^\"'\s]+)",
                          path.read_text(), re.M)
        except OSError:
            continue
        if m:
            return m.group(1)
    return None


def analysis_prompt(report: list[str], last_goals: str) -> str:
    body = "\n".join(_ANSI.sub("", ln) for ln in report)
    return (
        "This is one person's weekly health report: exercise points (hcbp), calories, "
        "protein, daily servings by food group against goals, and a running score "
        f"ledger.\n\n{body}\n\nLast week's goals:\n{last_goals or '(none recorded)'}\n\n"
        "Write 1-4 sentences in total: what actually drove this week, whether last "
        "week's goals held, and the one or two specific changes most worth making this "
        "week. Use the report's numbers. Plain prose, no headers, no bullets, no preamble."
    )


def week_analysis(report: list[str], last_goals: str, client=None) -> str:
    """The 1-4 sentence read on the week, "" if it can't be had: this sits in
    front of the survey and must never block it."""
    try:
        if client is None:
            import anthropic
            key = _api_key()
            client = anthropic.Anthropic(api_key=key, timeout=ANALYSIS_TIMEOUT, max_retries=0) \
                if key else anthropic.Anthropic(timeout=ANALYSIS_TIMEOUT, max_retries=0)
        resp = client.beta.messages.create(
            model=ANALYSIS_MODEL, max_tokens=2000, output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"], extra_body={"fallbacks": "default"},
            messages=[{"role": "user", "content": analysis_prompt(report, last_goals)}])
        if resp.stop_reason == "refusal":
            return ""
        return "".join(b.text for b in resp.content if b.type == "text").strip()
    except Exception:  # noqa: BLE001 -- an extra, never a blocker
        return ""


def mark_habit() -> tuple[bool, str]:
    """Complete the `1 hcb` habit through run.py and refresh dtd's cache.
    (confirmed, run.py's last line): confirmed only when run.py says the
    Todoist card was closed (or was already), the rule xk887's close_card
    uses. Raises what run_bounded raises (a timeout)."""
    proc = run_bounded(["/usr/bin/python3", str(DID_RUN), HABIT], timeout=120)
    out = (proc.stdout or "") + (proc.stderr or "")
    msg = (proc.stdout or proc.stderr or "").strip().splitlines()
    try:
        run_bounded(["/usr/bin/python3", str(DID_FAST), "--refresh-cache"], timeout=60)
    except Exception:  # noqa: BLE001
        pass
    ok = proc.returncode == 0 and ("todoist closed" in out or "already closed" in out)
    return ok, (msg[-1] if msg else "(no output from did run.py)")


def mark_done() -> str:
    return mark_habit()[1]


def release_claim() -> None:
    try:
        run_bounded([sys.executable, str(CLAIMS), "release"], timeout=30)
    except Exception:  # noqa: BLE001
        pass


def written_cols(learned: str, goals: str) -> str:
    return ", ".join(COLS[k] for k, v in (("weight", 1), ("learned", learned), ("goals", goals)) if v)


# ---------------------------------------------------------------------------
# --detach (dtd, 2026-11-17): "move saving ... all surveys ... to the
# background so that the UI is more snappy, and then we can have the bottom
# notification letting me know when it is saved." After the third answer the
# form used to hold dtd's screen through three Excel writes, run.py (Excel +
# Todoist), a cache refresh and the claim release. With --detach it writes
# the answers to RECOVERY_DIR, starts this script again as a detached child
# (--from-json FILE --report-hdr) and exits; the child does those same steps
# in the same order and reports in dtd's status line (lib/form_detach.py).
# The file is deleted only once Excel has the answers, so a failed save can
# be replayed with `1hcb.py --from-json FILE`.
# ---------------------------------------------------------------------------

def pending_path(thu: _dt.date) -> Path:
    return RECOVERY_DIR / f"pending-{thu.isoformat()}-{os.getpid()}.json"


def detach(thu: _dt.date, weight: float, learned: str, goals: str, no_mark: bool) -> bool:
    """Hand the save to a detached child. False = the hand-off failed and
    nothing was started: the caller saves inline, as without --detach."""
    path = pending_path(thu)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"week": thu.isoformat(), "weight": weight, "learned": learned,
                                   "goals": goals, "no_mark": bool(no_mark)},
                                  ensure_ascii=False, indent=1))
        os.replace(tmp, path)
    except OSError:
        return False
    # The child closes the `1 hcb` card: hide its dtd row BEFORE the spawn, so
    # the child's unhide can never run ahead of it (lib/dtd_hide.py).
    hid = (not no_mark) and dtd_hide.hide_card()
    try:
        form_detach.spawn_detached(
            [sys.executable, str(Path(__file__).resolve()), "--from-json", str(path), "--report-hdr"],
            LOG)
    except OSError:
        if hid:
            dtd_hide.unhide_card()
        try:
            path.unlink()
        except OSError:
            pass
        return False
    form_detach.hdr(f"⏳ 1 hcb week {md(thu)}: saving in the background …", poke=False)
    print(f"1 hcb → week {md(thu)}: saving in the background (log {LOG})")
    return True


def save_from_file(path: Path, report_hdr: bool = False, no_mark: bool = False) -> int:
    """(--from-json) Write a saved answers file: Excel, then the habit, the
    cache refresh and the claim release, as the inline path does. With
    report_hdr (the --detach child) the outcome goes to dtd's status line."""
    def say(msg: str) -> None:
        print(msg, flush=True)
        if report_hdr:
            # After the form has exited and dtd's wrapper has handed the
            # screen back to fzf, or the repaint request is dropped.
            form_detach.announce(msg)

    try:
        data = json.loads(path.read_text())
        thu = _dt.date.fromisoformat(data["week"])
        weight = float(data["weight"])
        learned, goals = str(data.get("learned") or ""), str(data.get("goals") or "")
        no_mark = no_mark or bool(data.get("no_mark"))
    except Exception as e:  # noqa: BLE001  missing / unreadable / not an answers file
        dtd_hide.unhide_card()
        say(f"✗ 1 hcb: save FAILED (answers file unreadable: {type(e).__name__}) answers in {path}")
        return 1
    try:
        write_week(thu, weight, learned, goals)
    except Exception as e:  # noqa: BLE001
        if not no_mark:
            dtd_hide.unhide_card()      # nothing was closed: show the row again
        say(f"✗ 1 hcb week {md(thu)}: save FAILED (Excel: {str(e).strip()[:120]}) answers in {path}")
        return 1
    try:
        path.unlink()                   # Excel has them now
    except OSError:
        pass
    msg = f"✓ 1 hcb week {md(thu)} saved ({written_cols(learned, goals)})"
    if no_mark:
        say(msg)
        return 0
    try:
        closed, line = mark_habit()
    except Exception as e:  # noqa: BLE001  run_bounded timeout, missing interpreter
        closed, line = False, type(e).__name__
    if not closed:
        dtd_hide.unhide_card()          # still open in Todoist: show the row again
        msg += f" · NOT closed: {line.strip()[:120]}"
    print("habit: " + line, flush=True)
    release_claim()
    say(msg)
    return 0 if closed else 1


def ask_multiline(question: str) -> str:
    print(BOLD + question + RESET)
    print(DIM + "(one item per line; blank line to finish)" + RESET)
    return read_multiline()


def show(label: str, text: str) -> None:
    if text:
        print(DIM + label + RESET)
        for ln in text.splitlines():
            print(DIM + "  " + ln + RESET)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="weekly 1 hcb survey")
    ap.add_argument("date", nargs="?", help="YYYY-MM-DD: the hcb week containing it")
    ap.add_argument("--print-context", action="store_true", help="show context only")
    ap.add_argument("--weight"), ap.add_argument("--learned"), ap.add_argument("--goals")
    ap.add_argument("--no-mark", action="store_true", help="don't complete the 1 hcb habit")
    ap.add_argument("--detach", action="store_true",
                    help="after the survey, save in a detached child and exit at once (dtd)")
    ap.add_argument("--from-json", help="write a saved answers file (no survey, no Neon reads)")
    ap.add_argument("--report-hdr", action="store_true", help=argparse.SUPPRESS)   # the --detach child
    args = ap.parse_args(argv)

    if args.from_json:
        path = Path(args.from_json)
        try:
            return save_from_file(path, report_hdr=args.report_hdr, no_mark=args.no_mark)
        except Exception as e:  # noqa: BLE001
            # Whatever went wrong, a hidden card and a "⏳ saving" header must
            # not be what is left behind: the file may still hold the answers.
            dtd_hide.unhide_card()
            msg = f"✗ 1 hcb: save FAILED ({type(e).__name__}: {str(e).strip()[:80]}) answers in {path}"
            print(msg, flush=True)
            if args.report_hdr:
                form_detach.announce(msg)
            return 1

    thu = week_thursday(_dt.date.fromisoformat(args.date) if args.date else _dt.date.today())
    prev = thu - _dt.timedelta(days=7)
    print(DIM + f"loading hcb week {thu}..{thu + _dt.timedelta(days=6)} from Neon…" + RESET, flush=True)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(3) as pool:
        f_cur, f_last = pool.submit(read_week, thu), pool.submit(read_week, prev)
        f_rep = pool.submit(week_report, thu) if not args.weight else None
        try:
            cur, last = f_cur.result(), f_last.result()
        except Exception as e:  # noqa: BLE001
            print(f"✗ could not read hcbi: {str(e).strip()[:300]}")
            return 1
        try:
            report = f_rep.result() if f_rep else []
        except Exception as e:  # noqa: BLE001 -- the survey still runs
            report = [DIM + f"(report unavailable: {str(e).strip()[:200]})" + RESET]

    print(f"{BOLD}1 hcb · week of {thu:%a %-m/%-d}{RESET}  (hcbi row {md(thu)})")
    if last["weight"]:
        print(DIM + f"last week's lowest weight: {last['weight']}" + RESET)
    show("last week's goals:", last["goals"])
    if report:
        print()
        for ln in report:
            print("  " + ln)
        print()
        if not args.weight:
            print(DIM + "reading the week…" + RESET, flush=True)
            read = week_analysis(report, last["goals"])
            if read:
                print(textwrap.fill(read, width=88, initial_indent="  ", subsequent_indent="  "))
                print()
    if any(cur.values()):
        print(DIM + "already recorded this week:" + RESET)
        for key in COLS:
            if cur[key]:
                print(DIM + f"  {COLS[key]}: {cur[key][:80]}" + RESET)
    if args.print_context:
        return 0

    scripted = args.weight is not None
    if scripted:
        weight = parse_weight(args.weight)
        if weight is None:
            print(f"✗ weight must be a number in pounds: {args.weight!r}")
            return 1
        learned, goals = bullets(args.learned or ""), bullets(args.goals or "")
    else:
        if any(cur.values()) and read_line("overwrite this week's answers? [y/N] ").lower() != "y":
            print("nothing written")
            return 2
        while True:
            raw = read_line(BOLD + "1. What was your lowest weight this week? " + RESET)
            if not raw:
                print("aborted: no weight, nothing written")
                return 2
            weight = parse_weight(raw)
            if weight is not None:
                break
            print("   a number in pounds, e.g. 191.4")
        learned = bullets(ask_multiline("2. What did you learn from this week?"))
        goals = bullets(ask_multiline("3. Goals for this week?"))
        # dtd: nothing below (Excel, run.py, the claim) runs in this process.
        # A hand-off that cannot start falls through to the inline save.
        if args.detach and detach(thu, weight, learned, goals, args.no_mark):
            return 0

    try:
        write_week(thu, weight, learned, goals)
    except Exception as e:  # noqa: BLE001
        print(f"✗ Excel write failed: {str(e).strip()[:300]}")
        print(f"answers: weight={weight:g}\nlearned:\n{learned}\ngoals:\n{goals}")
        return 1
    print(f"written to {SHEET} row {md(thu)} ({written_cols(learned, goals)})")
    if not args.no_mark:
        print("habit: " + mark_done())
        release_claim()
    return 0


if __name__ == "__main__":
    sys.exit(main())
