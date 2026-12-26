#!/usr/bin/env python3
"""janus_ate: /ate typed into janus's input box (JM 2026-11-26).

Same grammar as the /ate skill:
    /ate [<branch>] <name>[, <kcal>[, <protein_g>]] [(<group> <count>, ...)]
    /早餐 ...                      (the 辰 band)
The write is tools/ate/ate.py's single batch. What the line leaves out (kcal,
protein, or the groups; `help` in a slot means the same) is estimated first by
a headless `claude -p` that returns JSON and touches nothing; a typed value is
never overridden. A bare name made only of presets (config/ate-presets.json:
"/ate mocha", "/ate tea x 2 + apple") takes their numbers and skips the estimate. `()` says "no groups" without asking for an estimate.
No prompt_toolkit here: janus.py only routes the line.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ATE = str(Path.home() / "i446-monorepo" / "tools" / "ate" / "ate.py")
BRANCHES = "卯辰巳午未申戌"
ALIASES = {"/ate": None, "/早餐": "辰"}
GROUPS = "beans, berries, fruit, cruciferous, greens, vegetables, flax, grains, nuts, spices, water"
ESTIMATE_MODEL = "haiku"   # 2026-12-11: sonnet took 10-20 s of a 20 s /ate; a portion guess needs no more
ESTIMATE_TIMEOUT_S = 90
WRITE_TIMEOUT_S = 45
_NUM = re.compile(r"^[\d.+\-*/ ()x]*\d[\d.+\-*/ ()x]*$")
# A standalone day token anywhere in the line ("/ate 12/24 mocha", "... greens
# yesterday"; 2026-12-26: "12/24" landed in the name, and on the phone the
# whole line became timers). M/D must be a real month/day, so "60/2" kcal
# arithmetic stays a number.
_DATE_TOK = re.compile(r"(?<!\S)(?:(\d{1,2})/(\d{1,2})|yesterday)(?=[\s,)]|$)", re.I)


def _take_date(rest: str) -> tuple[str, str | None]:
    """(rest without its day token, "M/D" or None)."""
    import datetime as _dt
    for m in _DATE_TOK.finditer(rest):
        if m.group(1):
            mo, d = int(m.group(1)), int(m.group(2))
            if not (1 <= mo <= 12 and 1 <= d <= 31):
                continue
            day = "%d/%d" % (mo, d)
        else:
            y = _dt.date.today() - _dt.timedelta(days=1)
            day = "%d/%d" % (y.month, y.day)
        rest = (rest[:m.start()] + rest[m.end():]).strip()
        return re.sub(r"\s{2,}", " ", rest).strip(" ,"), day
    return rest, None


def _slot(text: str):
    """A kcal / protein slot: its text, or None for blank or `help`."""
    text = text.strip()
    return None if not text or text.lower() == "help" else text


def _is_slot(text: str) -> bool:
    text = text.strip()
    return text.lower() == "help" or bool(_NUM.match(text))


_ate_mod = None


def _ate():
    """tools/ate/ate.py as a module: its group parser and its presets, so the two never drift."""
    global _ate_mod
    if _ate_mod is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("ate_groups", ATE)
        _ate_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_ate_mod)
    return _ate_mod


def _is_group(text: str) -> bool:
    """A Daily Dozen item as ate.py reads it ("flax x2", "bean x 3",
    "spice", "water")."""
    try:
        return bool(_ate().parse_groups(text))
    except ValueError:
        return False


def preset(spec: dict) -> dict | None:
    """`spec` priced from config/ate-presets.json, or None. Only a bare name
    whose every part is a preset ("/ate mocha", "/ate mocha + 2 apples"; JM
    2026-12-17): a typed number or group means the portion is not the
    preset's, and a part the presets do not know still needs the estimate."""
    if len(missing(spec)) != 3:
        return None
    try:
        got = _ate().resolve_presets(spec["name"])
    except Exception:                                       # noqa: BLE001
        return None
    if got["unknown"] or not got["known"]:
        return None
    return dict(spec, kcal="%g" % got["kcal"], protein="%g" % got["protein"], groups=got["groups"])


def parse(text: str) -> dict | None:
    """{name, kcal, protein, groups, branch} for an /ate line, None for
    anything else. kcal / protein / groups are None when left to estimate;
    groups is "" for an explicit `()`."""
    head, _, rest = text.strip().partition(" ")
    if head not in ALIASES or not rest.strip():
        return None
    branch, rest = ALIASES[head], rest.strip()
    rest, day = _take_date(rest)
    if not rest:
        return None
    first, _, tail = rest.partition(" ")
    if first in BRANCHES and len(first) == 1 and tail.strip():
        branch, rest = first, tail.strip()
    groups = None
    m = re.search(r"\(([^()]*)\)\s*$", rest)
    if m:
        groups = "" if not m.group(1).strip() else m.group(1).strip()
        if groups.lower() == "help":
            groups = None
        rest = rest[:m.start()].rstrip().rstrip(",")
    parts = [p.strip() for p in rest.split(",")]
    if groups is None:
        # Bare trailing groups after the numbers, JM's usual form
        # ("flax x 2, 60, 4, flax x2", "chili, 490, 41, bean x 3, spice";
        # 2026-12-11: unparsed, the whole line became the name, a 20 s
        # claude estimate ran and overrode the typed kcal). Only taken when
        # a number slot precedes them, so "/ate rice, beans" stays a name.
        tail = []
        while len(parts) >= 2 and _is_group(parts[-1]):
            tail.insert(0, parts.pop())
        if tail and _is_slot(parts[-1]):
            groups = ", ".join(tail)
        else:
            parts += tail
    kcal = protein = None
    # the numbers are the trailing slots; commas inside the name stay in it
    if len(parts) >= 3 and _is_slot(parts[-1]) and _is_slot(parts[-2]):
        kcal, protein, parts = _slot(parts[-2]), _slot(parts[-1]), parts[:-2]
    elif len(parts) >= 2 and _is_slot(parts[-1]):
        kcal, parts = _slot(parts[-1]), parts[:-1]
        # "mocha 390,12": the kcal sits on the name, the slot is protein
        m = re.fullmatch(r"(.*[^\d\s].*?)\s+(\d{2,})", parts[-1])
        if kcal is not None and m and int(m.group(2)) >= 20:
            parts[-1], kcal, protein = m.group(1), m.group(2), kcal
    name = ", ".join(p for p in parts if p)
    if not name:
        return None
    return {"name": name, "kcal": kcal, "protein": protein, "groups": groups, "branch": branch,
            "date": day}


def missing(spec: dict) -> list:
    return [k for k in ("kcal", "protein", "groups") if spec[k] is None]


def estimate(spec: dict, run=subprocess.run) -> dict:
    """Fill the None fields of `spec` from a headless Claude; raises
    RuntimeError with a one-line reason when it cannot."""
    need = missing(spec)
    prompt = (
        "Estimate nutrition for one food-log entry. Reply with ONE line of JSON and nothing else: "
        '{"kcal": <int>, "protein": <int grams>, "groups": {"<group>": <servings>, ...}}. '
        "Infer the portion from the wording. Groups are Daily Dozen servings, only from: " + GROUPS
        + "; leave out groups the food does not count toward. Do not use any tools.\n"
        "Entry: " + spec["name"]
        + ("\nKnown kcal: %s" % spec["kcal"] if spec["kcal"] else "")
        + ("\nKnown protein g: %s" % spec["protein"] if spec["protein"] else ""))
    try:
        r = run(["claude", "-p", prompt, "--model", ESTIMATE_MODEL], capture_output=True, text=True,
                timeout=ESTIMATE_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise RuntimeError("no `claude` on this Mac to estimate %s: type them" % "/".join(need))
    except subprocess.TimeoutExpired:
        raise RuntimeError("estimate timed out: nothing written")
    m = re.search(r"\{.*\}", r.stdout or "", re.S)
    try:
        got = json.loads(m.group(0)) if m else None
    except ValueError:
        got = None
    if r.returncode != 0 or not isinstance(got, dict):
        tail = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError("estimate failed: nothing written (%s)" % (tail[-1][:80] if tail else "no reply"))
    out = dict(spec)
    for k in ("kcal", "protein"):
        if out[k] is None:
            if not isinstance(got.get(k), (int, float)) or isinstance(got.get(k), bool):
                raise RuntimeError("estimate gave no %s: nothing written" % k)
            out[k] = "%g" % round(got[k])
    if out["groups"] is None:
        g = got.get("groups") if isinstance(got.get("groups"), dict) else {}
        out["groups"] = ", ".join("%s %g" % (k, v) for k, v in g.items()
                                  if isinstance(v, (int, float)) and v > 0 and k in GROUPS.split(", "))
    return out


def argv(spec: dict, date: str | None = None) -> list:
    out = [sys.executable, ATE, "--name", spec["name"], "--kcal", spec["kcal"], "--protein", spec["protein"]]
    if spec.get("groups"):
        out += ["--groups", spec["groups"]]
    if spec.get("branch"):
        out += ["--branch", spec["branch"]]
    if date:
        out += ["--date", date]
    return out


def run_ate(spec: dict, date: str | None = None, run=subprocess.run) -> str:
    """Blocking (call from a worker thread): estimate what is missing, write
    once, return the line to flash. A day typed in the line beats the
    caller's (desktop passes the viewed day)."""
    date = spec.get("date") or date
    need = missing(spec)
    known = preset(spec)
    if known:
        need = []
    try:
        full = known or (estimate(spec, run) if need else spec)
    except RuntimeError as e:
        return "err: ate: %s" % e
    try:
        r = run(argv(full, date), capture_output=True, text=True, timeout=WRITE_TIMEOUT_S,
                stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return "err: ate timed out, the entry may have landed: check hcbi before redoing"
    except Exception as e:                                  # noqa: BLE001
        return "err: ate: %s" % e
    out = (r.stdout if r.returncode == 0 else r.stderr or r.stdout or "").strip().splitlines()
    line = out[-1] if out else "(no output)"
    if r.returncode != 0:
        return "err: " + line
    return line + (" · est. " + "/".join(need) if need else " · preset" if known else "")
