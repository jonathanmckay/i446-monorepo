#!/usr/bin/env python3
"""Load an Apple Health export.zip into the health store.

    ingest_export.py /path/to/export.zip [--db PATH]

Streams the export XML straight out of the zip (never unpacked to disk, never
held whole in memory). Every <Record>, <Workout> and <ActivitySummary> is
loaded; re-running over a newer export adds only what is new.
"""
from __future__ import annotations

import argparse
import calendar
import json
import re
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.etree.ElementTree import iterparse
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import store  # noqa: E402

ZONE = ZoneInfo("America/Los_Angeles")
BATCH = 20000
_PREFIX = re.compile(r"^HK(Quantity|Category|Data)TypeIdentifier")
_WORKOUT_PREFIX = "HKWorkoutActivityType"
_NUM = re.compile(r"^-?\d+(\.\d+)?([eE]-?\d+)?$")

_day_cache: dict[int, str] = {}


def parse_ts(s: str) -> int:
    """'2026-12-19 13:38:00 -0800' -> epoch seconds. Hand-rolled: strptime is
    ~20x slower and an export holds millions of these."""
    t = calendar.timegm((int(s[0:4]), int(s[5:7]), int(s[8:10]),
                         int(s[11:13]), int(s[14:16]), int(s[17:19])))
    off = s[20:25]
    if len(off) == 5:
        secs = int(off[1:3]) * 3600 + int(off[3:5]) * 60
        t -= secs if off[0] == "+" else -secs
    return t


def local_date(ts: int) -> str:
    """LA calendar date of an epoch second, cached per UTC hour."""
    h = ts // 3600
    d = _day_cache.get(h)
    if d is None:
        d = datetime.fromtimestamp(ts, timezone.utc).astimezone(ZONE).strftime("%Y-%m-%d")
        if len(_day_cache) > 200000:
            _day_cache.clear()
        _day_cache[h] = d
    return d


def is_watch(attrs: dict) -> int:
    dev = attrs.get("device") or ""
    if "model:Watch" in dev or "hardware:Watch" in dev:
        return 1
    return 1 if (not dev and "watch" in (attrs.get("sourceName") or "").lower()) else 0


def record_row(a: dict):
    raw = a.get("value")
    if raw is None or "startDate" not in a:
        return None
    start = parse_ts(a["startDate"])
    end = parse_ts(a.get("endDate") or a["startDate"])
    return (_PREFIX.sub("", a.get("type", "")), start, end, local_date(start),
            float(raw) if _NUM.match(raw) else None, raw, a.get("unit"),
            a.get("sourceName") or "?", is_watch(a))


def _qty(text: str | None) -> tuple[float | None, str]:
    """'12345 cm' -> (12345.0, 'cm')."""
    m = re.match(r"\s*(-?\d+(?:\.\d+)?)\s*(\S*)", text or "")
    return (float(m.group(1)), m.group(2)) if m else (None, "")


def workout_row(el):
    a = el.attrib
    if "startDate" not in a:
        return None
    start = parse_ts(a["startDate"])
    end = parse_ts(a.get("endDate") or a["startDate"])
    dur = float(a["duration"]) if a.get("duration") else float(end - start)
    dur *= {"min": 60.0, "hr": 3600.0, "s": 1.0}.get(a.get("durationUnit", "min"), 60.0) if a.get("duration") else 1.0
    dist = energy = elev = avg_hr = max_hr = None
    if a.get("totalDistance"):               # exports before iOS 16
        dist = float(a["totalDistance"]) * store.TO_METERS.get(a.get("totalDistanceUnit", "m"), 1.0)
    if a.get("totalEnergyBurned"):
        energy = float(a["totalEnergyBurned"]) * store.TO_KCAL.get(a.get("totalEnergyBurnedUnit", "kcal"), 1.0)
    route = None
    for ch in el.iter():
        if ch.tag == "WorkoutStatistics":
            t, c = ch.get("type", ""), ch.attrib
            if "Distance" in t and c.get("sum"):
                dist = float(c["sum"]) * store.TO_METERS.get(c.get("unit", "m"), 1.0)
            elif t.endswith("ActiveEnergyBurned") and c.get("sum"):
                energy = float(c["sum"]) * store.TO_KCAL.get(c.get("unit", "kcal"), 1.0)
            elif t.endswith("IdentifierHeartRate"):
                avg_hr = float(c["average"]) if c.get("average") else None
                max_hr = float(c["maximum"]) if c.get("maximum") else None
        elif ch.tag == "MetadataEntry" and ch.get("key") == "HKElevationAscended":
            v, u = _qty(ch.get("value"))
            if v is not None:
                elev = v * store.TO_METERS.get(u or "cm", 0.01)
        elif ch.tag == "FileReference" and ch.get("path"):
            route = ch.get("path")
    kind = a.get("workoutActivityType", "")
    if kind.startswith(_WORKOUT_PREFIX):
        kind = kind[len(_WORKOUT_PREFIX):]
    return (kind, start, end, local_date(start), dur, dist, energy, elev, avg_hr, max_hr,
            a.get("sourceName") or "?", route)


def find_export_xml(zf: zipfile.ZipFile) -> str:
    """The main export file. Its name is localised (export.xml, 导出.xml), so
    take the largest .xml that is not the clinical CDA document."""
    xmls = [i for i in zf.infolist() if i.filename.lower().endswith(".xml")
            and "cda" not in i.filename.lower() and "/workout-routes/" not in i.filename]
    if not xmls:
        raise ValueError("no export xml in zip")
    return max(xmls, key=lambda i: i.file_size).filename


def ingest(zip_path: Path | str, db_path: Path | str | None = None) -> dict:
    t0 = time.time()
    con = store.connect(db_path)
    before = con.execute("SELECT (SELECT COUNT(*) FROM samples), (SELECT COUNT(*) FROM workouts)").fetchone()
    seen = {"records": 0, "workouts": 0, "summaries": 0}
    recs: list = []
    export_date = None

    def flush():
        if recs:
            con.executemany("INSERT OR IGNORE INTO samples(type,start_utc,end_utc,local_date,value,value_raw,"
                            "unit,source,is_watch) VALUES(?,?,?,?,?,?,?,?,?)", recs)
            con.commit()
            recs.clear()

    with zipfile.ZipFile(zip_path) as zf:
        name = find_export_xml(zf)
        with zf.open(name) as fh:
            depth = 0
            root = None
            for ev, el in iterparse(fh, events=("start", "end")):
                if ev == "start":
                    depth += 1
                    if root is None:
                        root = el
                    continue
                depth -= 1
                if depth != 1:              # only act when a direct child of the root closes,
                    continue                # so a Workout still has its children when read
                tag = el.tag
                if tag == "Record":
                    row = record_row(el.attrib)
                    if row:
                        recs.append(row)
                        seen["records"] += 1
                        if len(recs) >= BATCH:
                            flush()
                elif tag == "Workout":
                    row = workout_row(el)
                    if row:
                        con.execute("INSERT INTO workouts(type,start_utc,end_utc,local_date,duration_s,distance_m,"
                                    "energy_kcal,elevation_m,avg_hr,max_hr,source,route_file) "
                                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(type,start_utc,source) DO UPDATE SET "
                                    "end_utc=excluded.end_utc, duration_s=excluded.duration_s, "
                                    "distance_m=excluded.distance_m, energy_kcal=excluded.energy_kcal, "
                                    "elevation_m=excluded.elevation_m, avg_hr=excluded.avg_hr, "
                                    "max_hr=excluded.max_hr, route_file=excluded.route_file", row)
                        seen["workouts"] += 1
                elif tag == "ActivitySummary":
                    a = el.attrib
                    if a.get("dateComponents"):
                        con.execute("INSERT INTO activity_summary(local_date,active_kcal,exercise_min,stand_hours) "
                                    "VALUES(?,?,?,?) ON CONFLICT(local_date) DO UPDATE SET "
                                    "active_kcal=excluded.active_kcal, exercise_min=excluded.exercise_min, "
                                    "stand_hours=excluded.stand_hours",
                                    (a["dateComponents"], float(a.get("activeEnergyBurned") or 0),
                                     float(a.get("appleExerciseTime") or 0), float(a.get("appleStandHours") or 0)))
                        seen["summaries"] += 1
                elif tag == "ExportDate":
                    export_date = el.get("value")
                root.clear()                # drop the finished child; the root never grows
    flush()
    if export_date:
        store.set_meta(con, "export_date", export_date)
    store.set_meta(con, "last_export_ingest", datetime.now(ZONE).isoformat(timespec="seconds"))
    con.commit()
    after = con.execute("SELECT (SELECT COUNT(*) FROM samples), (SELECT COUNT(*) FROM workouts)").fetchone()
    con.close()
    return {"ok": True, "file": name, "export_date": export_date, **seen,
            "new_samples": after[0] - before[0], "new_workouts": after[1] - before[1],
            "seconds": round(time.time() - t0, 1)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("zip")
    ap.add_argument("--db")
    args = ap.parse_args()
    print(json.dumps(ingest(args.zip, args.db), ensure_ascii=False))
