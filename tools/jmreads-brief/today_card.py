#!/usr/bin/env python3
"""Today card for jm reads: weather only (2026-12-17). Facts only.

2026-12-17, JM: "remove cal goals and vocab". main() now builds the card from
ITEMS = ("weather",); calendar() and goals() stay below, tested and unused,
so putting one back is a one-word change to ITEMS.

2026-12-10, JM: jm reads should be the one app he opens morning and evening.
This card leads the day's feed (vault-mobile GET /brief sorts source "Today"
first) and replaces glancing at the weather app, the calendar and the build
order separately.

Items (each skipped, never invented, when its source fails; only those named
in ITEMS are built):
  * Weather, San Francisco 94110: high / low / rain chance / conditions, from
    Open-Meteo (no key).
  * Calendar: today's events on every calendar visible to mckay@m5c7.com,
    through tools/tg/gcal_client.py (janus's reader: the OAuth tokens
    google-calendar-mcp keeps in ~/.config/google-calendar-mcp). Declined
    invites dropped; first MAX_EVENTS timed events, then all-day ones.
  * Goals: today's 0₲ and -1₲ goals from vault/g245/5e-1/build-order.md
    (reset to blank daily at 04:00 by scripts/-1g-cron.py, so whatever is
    there after 04:00 is today's).

Output: ~/.local/state/jmreads/stories/today-YYYY-MM-DD.json. Rewritten on
each run, so a later run picks up goals set after waking.

Usage: today_card.py [--dry-run] [--out DIR]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
STORIES_DIR = Path.home() / ".local" / "state" / "jmreads" / "stories"
BUILD_ORDER = Path.home() / "vault" / "g245" / "5e-1" / "build-order.md"
# San Francisco 94110 (Mission / Bernal).
LAT, LON = 37.7485, -122.4184
MAX_EVENTS = 5
# Cut 2026-12-17 (JM, /1hcmc: "Cut the today card"; every item had drawn a
# thumbs-down). The launchd job stays loaded and does nothing; feed_policy
# hides the files already written.
ENABLED = False
# Which items main() puts on the card, in order. "calendar" and "goals" were
# on it from 2026-12-10 until JM cut them on 2026-12-17.
ITEMS = ("weather",)
WEEKDAY = "MTWKFSS"            # JM's one-letter weekdays, K = Thursday
BRANCHES = "卯辰巳午未申酉戌亥"

WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog",
       51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
       61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
       71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
       80: "showers", 81: "showers", 82: "heavy showers", 85: "snow showers", 86: "snow showers",
       95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail"}


# ── weather ─────────────────────────────────────────────────────────────────

def weather(day: date) -> dict | None:
    url = ("https://api.open-meteo.com/v1/forecast"
           f"?latitude={LAT}&longitude={LON}"
           "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
           "precipitation_sum,weather_code,sunrise,sunset"
           "&temperature_unit=fahrenheit&precipitation_unit=inch"
           f"&timezone=America%2FLos_Angeles&start_date={day}&end_date={day}")
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            d = json.load(r)["daily"]
        hi, lo = round(d["temperature_2m_max"][0]), round(d["temperature_2m_min"][0])
        rain = d["precipitation_probability_max"][0]
        sky = WMO.get(d["weather_code"][0], "")
        rise, sset = d["sunrise"][0][-5:], d["sunset"][0][-5:]
        inches = d["precipitation_sum"][0] or 0
    except Exception as e:
        print(f"weather failed: {e}", file=sys.stderr)
        return None
    text = f"High {hi}°F, low {lo}°F. {sky.capitalize()}." if sky else f"High {hi}°F, low {lo}°F."
    text += f"\nRain chance {rain}%" + (f", {inches:.2f} in expected." if inches >= 0.01 else ".")
    text += f"\nSunrise {rise}, sunset {sset}."
    return {"title": f"Weather · {hi}° / {lo}° · {rain}% rain", "text": text}


# ── calendar ────────────────────────────────────────────────────────────────

def calendar(day: date) -> dict | None:
    try:
        sys.path.insert(0, str(REPO / "tools" / "tg"))
        import gcal_client
        tz = gcal_client._tz()
        start = datetime(day.year, day.month, day.day, tzinfo=tz)
        events = gcal_client.list_events(start, start + timedelta(days=1), force=True)
    except Exception as e:
        print(f"calendar failed: {e}", file=sys.stderr)
        return None
    events = [e for e in events if e.get("self_response") != "declined"]
    timed = [e for e in events if not e.get("all_day")]
    # Colleagues' out-of-office days mirrored from Outlook are noise here.
    allday = [e for e in events if e.get("all_day") and not re.search(r"\bOOF\b|out of office", e.get("title", ""), re.I)]
    lines = [f"{e['start_dt']:%H:%M}–{e['end_dt']:%H:%M}  {e['title']}" for e in timed[:MAX_EVENTS]]
    if len(timed) > MAX_EVENTS:
        lines.append(f"+{len(timed) - MAX_EVENTS} more")
    if allday:
        lines.append("All day: " + "; ".join(e["title"] for e in allday[:3])
                     + (f"; +{len(allday) - 3} more" if len(allday) > 3 else ""))
    title = f"Calendar · {len(timed)} event{'s' if len(timed) != 1 else ''}"
    return {"title": title, "text": "\n".join(lines) or "Nothing scheduled."}


# ── goals ───────────────────────────────────────────────────────────────────

_BOX = re.compile(r"^\s*- \[( |x|X)\]\s*(.*?)\s*$")


def goals(text: str) -> dict:
    """0₲ goals (flush-left boxes under '## 0₲', before '### 以后的目标') and
    -1₲ goals (indented boxes under each 地支 block header)."""
    daily, blocks, sect, block = [], [], None, ""
    for line in text.splitlines():
        if line.startswith("## "):
            sect = line[3:].strip()
            continue
        if line.startswith("### "):
            sect = None if sect == "0₲" else sect
            continue
        if sect == "-1₲" and line.startswith("- ") and line[2:3] in BRANCHES:
            block = line[2:3]
            continue
        m = _BOX.match(line)
        if not m or not m.group(2):
            continue
        mark = "✓ " if m.group(1).lower() == "x" else "· "
        if sect == "0₲" and not line.startswith(" "):
            daily.append(mark + m.group(2))
        elif sect == "-1₲" and block and line.startswith(" "):
            blocks.append(f"{mark}{block} {m.group(2)}")
    lines = (["0₲"] + daily if daily else ["0₲: none set yet."]) + (["", "-1₲"] + blocks if blocks else [])
    return {"title": f"Goals · {len(daily)} for today", "text": "\n".join(lines)}


# ── story ───────────────────────────────────────────────────────────────────

def build_story(day: date, items: list[dict]) -> dict:
    words = sum(len((i["title"] + " " + i["text"]).split()) for i in items)
    label = f"{WEEKDAY[day.weekday()]} · {day:%b} {day.day}"
    return {"source": "Today", "kind": "Today", "title": f"Today · {label}",
            "date": day.isoformat(), "words": words, "minutes": 1,
            "sections": [{"name": "Today", "sub": label, "items": items}], "links": []}


def write_story(story: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"today-{story['date']}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(story, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return path


def _goals_item(day: date) -> dict | None:
    try:
        return goals(BUILD_ORDER.read_text(encoding="utf-8"))
    except OSError as e:
        print(f"build order unreadable: {e}", file=sys.stderr)
        return None


def build_items(day: date, names: tuple = None) -> list[dict]:
    """The card's items, in ITEMS order; a source that fails is left out."""
    makers = {"weather": weather, "calendar": calendar, "goals": _goals_item}
    made = (makers[n](day) for n in (ITEMS if names is None else names))
    return [i for i in made if i]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print, do not write")
    ap.add_argument("--out", type=Path, default=STORIES_DIR)
    ap.add_argument("--force", action="store_true", help="write even though the card is cut")
    a = ap.parse_args(argv)
    if not ENABLED and not a.force and not a.dry_run:
        print("today card is cut (ENABLED = False); --force to write one", file=sys.stderr)
        return 0
    day = date.today()
    items = build_items(day)
    if not items:
        print("nothing to write", file=sys.stderr)
        return 1
    story = build_story(day, items)
    if a.dry_run:
        print(json.dumps(story, ensure_ascii=False, indent=1))
    else:
        print(write_story(story, a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
