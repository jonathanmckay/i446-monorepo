"""cardio_log — VO2max (cardio fitness score) and resting HR log for the
quarterly hcbp outcome check (vault g245/neon-habit-principles/fen-hiit.md).

Apple Watch -> iPhone HealthKit -> janus (inkwell-ios App/CardioSync.swift,
since 2026-12-10; before that Pixel Watch -> Health Connect -> the Android
Neon Watch phone app, phone/CardioSync.kt) -> POST /api/cardio on
neg1n_status.py -> this module -> ~/vault/hcbi/hcbp/cardio-fitness.md.

The markdown file is the store: it is parsed back on every upload, merged,
and rewritten whole (atomic replace under a lock). Two tables:

- Quarter baselines: one row per calendar quarter, written once, the first
  time an upload carries a VO2max dated in that quarter (the oldest such
  day in that upload, since uploads back-fill ~5 weeks), never overwritten.
  The quarterly check compares baseline to baseline.
- Daily: one row per local (America/Los_Angeles) date, latest reading of
  each kind that day, newest first. A day's VO2max that never changes over
  weeks of walks and runs is itself the answer to "does it update".

Pure except load/save/apply_upload. No Neon writes.
"""
from __future__ import annotations

import fcntl
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("America/Los_Angeles")
LOG_PATH = Path.home() / "vault" / "hcbi" / "hcbp" / "cardio-fitness.md"
KINDS = ("vo2max", "rhr")
# Plausibility bounds: a corrupt or unit-confused record must not become the
# quarter's baseline (VO2max in ml/kg/min, RHR in bpm).
BOUNDS = {"vo2max": (10.0, 95.0), "rhr": (25.0, 140.0)}

FRONTMATTER = """---
title: "cardio fitness log"
date: {created}
type: log
tags: [hcbi, hcbp]
source: "janus (Apple Watch HealthKit; Pixel Health Connect before 2026-12-10) via tools/watch/cardio_log.py"
updated: {updated}
---
VO2max (cardio fitness score, ml/kg/min) and resting heart rate (bpm) from the Apple Watch via iPhone HealthKit (the Pixel Watch via Health Connect before 2026-12-10). Written automatically on every sync; do not edit by hand (the next upload rewrites the file). Used by the quarterly outcome check in [[fen-hiit]].
"""


def quarter_of(d: date) -> str:
    return f"{d.year}-Q{(d.month - 1) // 3 + 1}"


def _fmt(kind: str, v) -> str:
    if v is None:
        return ""
    return f"{v:.1f}" if kind == "vo2max" else f"{int(round(v))}"


def readings_by_day(readings: list[dict]) -> dict[str, dict]:
    """{iso date: {"vo2max": v, "rhr": v, "_t": {kind: time_ms}}}: the latest
    plausible reading of each kind per local date. Bad items are skipped."""
    out: dict[str, dict] = {}
    for r in readings or []:
        if not isinstance(r, dict):
            continue
        kind = r.get("kind")
        try:
            t = int(r["time_ms"])
            v = float(r["value"])
        except (KeyError, TypeError, ValueError):
            continue
        lo_hi = BOUNDS.get(kind)
        if lo_hi is None or not (lo_hi[0] <= v <= lo_hi[1]):
            continue
        day = datetime.fromtimestamp(t / 1000, tz=timezone.utc).astimezone(ZONE).date().isoformat()
        rec = out.setdefault(day, {"_t": {}})
        if t >= rec["_t"].get(kind, -1):
            rec[kind] = v
            rec["_t"][kind] = t
    return out


def merge(daily: dict[str, dict], new: dict[str, dict]) -> dict[str, dict]:
    """New values win per day and kind (an upload re-reads the last weeks, and
    Google Health can revise a day); a kind absent from the upload keeps its
    old value."""
    out = {d: dict(v) for d, v in daily.items()}
    for d, rec in new.items():
        cur = out.setdefault(d, {})
        for k in KINDS:
            if rec.get(k) is not None:
                cur[k] = rec[k]
    for rec in out.values():
        rec.pop("_t", None)
    return out


def update_baselines(baselines: dict[str, dict], daily: dict[str, dict]) -> dict[str, dict]:
    """Fill each quarter that has no baseline yet from its OLDEST day with a
    VO2max: an upload back-fills weeks, and a first upload on Jan 10 must not
    stamp Q4 with late-December numbers. Existing baselines are never
    touched."""
    out = {q: dict(v) for q, v in baselines.items()}
    for d in sorted(daily):
        rec = daily[d]
        if rec.get("vo2max") is None:
            continue
        q = quarter_of(date.fromisoformat(d))
        if q not in out:
            out[q] = {"date": d, "vo2max": rec["vo2max"], "rhr": rec.get("rhr")}
    return out


def _num(s: str):
    try:
        return float(s) if s.strip() else None
    except ValueError:
        return None


def parse(text: str) -> tuple[dict, dict, str | None]:
    """(baselines, daily, created date) from the file's text."""
    baselines: dict[str, dict] = {}
    daily: dict[str, dict] = {}
    m = re.search(r"^date:\s*(\S+)", text, re.MULTILINE)
    created = m.group(1) if m else None
    section = None
    for line in text.splitlines():
        if line.startswith("## "):
            section = "base" if "baseline" in line.lower() else "daily" if "daily" in line.lower() else None
            continue
        if not line.startswith("|") or set(line) <= set("|-: "):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if section == "base" and len(cells) >= 4 and re.fullmatch(r"\d{4}-Q[1-4]", cells[0]):
            baselines[cells[0]] = {"date": cells[1], "vo2max": _num(cells[2]), "rhr": _num(cells[3])}
        elif section == "daily" and len(cells) >= 3 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[0]):
            daily[cells[0]] = {"vo2max": _num(cells[1]), "rhr": _num(cells[2])}
    return baselines, daily, created


def render(baselines: dict, daily: dict, created: str, updated: str) -> str:
    lines = [FRONTMATTER.format(created=created, updated=updated).rstrip("\n"), "",
             "## Quarter baselines", "",
             "| quarter | date | VO2max | RHR |", "|---|---|---|---|"]
    for q in sorted(baselines, reverse=True):
        b = baselines[q]
        lines.append(f"| {q} | {b['date']} | {_fmt('vo2max', b.get('vo2max'))} | {_fmt('rhr', b.get('rhr'))} |")
    lines += ["", "## Daily", "", "| date | VO2max | RHR |", "|---|---|---|"]
    for d in sorted(daily, reverse=True):
        r = daily[d]
        lines.append(f"| {d} | {_fmt('vo2max', r.get('vo2max'))} | {_fmt('rhr', r.get('rhr'))} |")
    return "\n".join(lines) + "\n"


def apply_upload(readings: list[dict], path: Path = LOG_PATH, today: date | None = None) -> dict:
    """Merge one upload into the log file. Returns a summary for the HTTP
    answer. Locked, so two uploads cannot interleave a read-modify-write."""
    today = today or datetime.now(ZONE).date()
    new = readings_by_day(readings)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name("." + path.name + ".lock")
    with open(lock, "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        baselines, daily, created = parse(text)
        daily = merge(daily, new)
        new_baselines = update_baselines(baselines, daily)
        if daily:
            body = render(new_baselines, daily, created or today.isoformat(), today.isoformat())
            if body != text:
                tmp = path.with_suffix(".md.tmp")
                tmp.write_text(body, encoding="utf-8")
                os.replace(tmp, path)
    latest = max(daily) if daily else None
    return {
        "days_in_upload": len(new),
        "days_logged": len(daily),
        "latest": {"date": latest, **daily[latest]} if latest else None,
        "baselines_added": sorted(set(new_baselines) - set(baselines)),
    }
