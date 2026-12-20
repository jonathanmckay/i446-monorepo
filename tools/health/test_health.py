"""tools/health: export ingest, watch/phone dedup, inbox runner, Shortcut push.
Every test uses a tmp DB; none touches ~/health."""
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ingest_export  # noqa: E402
import ingest_inbox  # noqa: E402
import q  # noqa: E402
import store  # noqa: E402

WATCH = '&lt;&lt;HKDevice: 0x1&gt;, name:Apple Watch, manufacturer:Apple Inc., model:Watch, hardware:Watch7,5&gt;'
PHONE = '&lt;&lt;HKDevice: 0x2&gt;, name:iPhone, manufacturer:Apple Inc., model:iPhone, hardware:iPhone17,1&gt;'


def rec(kind, start, end, value, src="JM’s Apple Watch", dev=WATCH, unit="count"):
    return (f'<Record type="HKQuantityTypeIdentifier{kind}" sourceName="{src}" unit="{unit}" '
            f'startDate="{start} -0800" endDate="{end} -0800" value="{value}" device="{dev}">'
            f'<MetadataEntry key="k" value="v"/></Record>')


XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_US">
 <ExportDate value="2026-12-20 12:30:00 -0800"/>
 <Me HKCharacteristicTypeIdentifierBiologicalSex="x"/>
 {rec("StepCount", "2026-12-19 13:40:00", "2026-12-19 13:50:00", 1000)}
 {rec("StepCount", "2026-12-19 13:50:00", "2026-12-19 14:00:00", 900)}
 {rec("StepCount", "2026-12-19 13:42:00", "2026-12-19 13:55:00", 1100, "JM’s iPhone", PHONE)}
 {rec("StepCount", "2026-12-19 08:00:00", "2026-12-19 08:05:00", 300, "JM’s iPhone", PHONE)}
 {rec("StepCount", "2026-12-19 23:58:00", "2026-12-20 00:03:00", 50)}
 {rec("DistanceWalkingRunning", "2026-12-19 13:40:00", "2026-12-19 14:00:00", 1.5, unit="mi")}
 {rec("HeartRate", "2026-12-19 13:45:00", "2026-12-19 13:45:00", 132, unit="count/min")}
 {rec("HeartRate", "2026-12-19 13:46:00", "2026-12-19 13:46:00", 140, unit="count/min")}
 <Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="JM’s Apple Watch" startDate="2026-12-19 00:10:00 -0800" endDate="2026-12-19 06:00:00 -0800" value="HKCategoryValueSleepAnalysisAsleepCore"/>
 <Workout workoutActivityType="HKWorkoutActivityTypeHiking" duration="164.2" durationUnit="min" sourceName="JM’s Apple Watch" startDate="2026-12-19 13:38:00 -0800" endDate="2026-12-19 16:22:12 -0800">
  <MetadataEntry key="HKElevationAscended" value="31000 cm"/>
  <WorkoutStatistics type="HKQuantityTypeIdentifierDistanceWalkingRunning" startDate="x" endDate="y" sum="5.2" unit="mi"/>
  <WorkoutStatistics type="HKQuantityTypeIdentifierActiveEnergyBurned" startDate="x" endDate="y" sum="640" unit="Cal"/>
  <WorkoutStatistics type="HKQuantityTypeIdentifierHeartRate" startDate="x" endDate="y" average="118" minimum="80" maximum="151" unit="count/min"/>
  <WorkoutRoute sourceName="w"><FileReference path="/workout-routes/route_2026-12-19.gpx"/></WorkoutRoute>
 </Workout>
 <ActivitySummary dateComponents="2026-12-19" activeEnergyBurned="910" appleExerciseTime="171" appleStandHours="11"/>
</HealthData>
"""


def make_zip(path, xml=XML, name="apple_health_export/export.xml"):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(name, xml)
        zf.writestr("apple_health_export/export_cda.xml", "<x>" + "y" * 50000 + "</x>")
        zf.writestr("apple_health_export/workout-routes/route_2026-12-19.gpx", "<gpx/>")
    return path


def test_parse_ts_and_local_date():
    t = ingest_export.parse_ts("2026-12-19 13:38:00 -0800")
    assert t == 1797716280 and ingest_export.local_date(t) == "2026-12-19"
    # 23:30 PDT on the DST side: still that LA day though it is the next UTC day
    assert ingest_export.local_date(ingest_export.parse_ts("2026-07-04 23:30:00 -0700")) == "2026-07-04"
    assert ingest_export.parse_ts("2026-12-19 21:38:00 +0000") == t


def test_ingest_loads_records_workout_and_summary(tmp_path):
    db = tmp_path / "h.db"
    res = ingest_export.ingest(make_zip(tmp_path / "export.zip"), db)
    assert res["file"].endswith("export.xml") and res["records"] == 9 and res["workouts"] == 1
    assert res["new_samples"] == 9 and res["export_date"].startswith("2026-12-20")
    con = store.connect(db, readonly=True)
    d = store.day(con, "2026-12-19")
    w = d["workouts"][0]
    assert w["type"] == "Hiking" and round(w["duration_s"]) == 9852
    assert round(w["distance_m"]) == 8369 and w["energy_kcal"] == 640 and w["elevation_m"] == 310
    assert w["avg_hr"] == 118 and w["max_hr"] == 151 and w["route_file"].endswith(".gpx")
    assert d["apple_summary"]["active_kcal"] == 910
    assert d["readings"]["HeartRate"] == {"n": 2, "min": 132.0, "avg": 136.0, "max": 140.0, "unit": "count/min"}
    # the category sample is kept raw, with no numeric value
    row = con.execute("SELECT value, value_raw FROM samples WHERE type='SleepAnalysis'").fetchone()
    assert row[0] is None and row[1].endswith("AsleepCore")


def test_watch_wins_and_phone_fills_only_the_gaps(tmp_path):
    db = tmp_path / "h.db"
    ingest_export.ingest(make_zip(tmp_path / "export.zip"), db)
    d = store.day(store.connect(db, readonly=True), "2026-12-19")
    steps = d["totals"]["StepCount"]
    # watch 1000 + 900 + 50 (starts 23:58, so it belongs to the 19th); the phone's
    # overlapping 1100 is dropped, its 08:00 walk with no watch data is kept
    assert steps["total"] == 2250
    assert steps["by_source"] == {"JM’s Apple Watch": 1950.0, "JM’s iPhone": 300.0}
    assert d["totals"]["DistanceWalkingRunning"] == {"total": 2414.0, "by_source": {"JM’s Apple Watch": 2414.0},
                                                     "unit": "m"}


def test_reingest_is_idempotent(tmp_path):
    db = tmp_path / "h.db"
    z = make_zip(tmp_path / "export.zip")
    ingest_export.ingest(z, db)
    res = ingest_export.ingest(z, db)
    assert res["new_samples"] == 0 and res["new_workouts"] == 0
    con = store.connect(db, readonly=True)
    assert con.execute("SELECT COUNT(*) FROM samples").fetchone()[0] == 9
    assert con.execute("SELECT COUNT(*) FROM workouts").fetchone()[0] == 1


def test_localised_export_name_is_found(tmp_path):
    db = tmp_path / "h.db"
    res = ingest_export.ingest(make_zip(tmp_path / "e.zip", name="apple_health_export/导出.xml"), db)
    assert res["file"].endswith("导出.xml") and res["records"] == 9


def test_inbox_ingests_then_deletes_and_keeps_a_broken_zip(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    good = make_zip(inbox / "export.zip")
    (inbox / "note.txt").write_text("ignored")
    assert ingest_inbox.run(inbox, tmp_path / "h.db", wait_s=0, poll_s=0.01) == 0
    assert not good.exists() and (inbox / "note.txt").exists()
    assert store.status(store.connect(tmp_path / "h.db", readonly=True))["samples"] == 9
    # a truncated upload is never ingested and never deleted
    whole = make_zip(tmp_path / "w.zip").read_bytes()
    part = inbox / "half.zip"
    part.write_bytes(whole[: len(whole) // 2])
    assert ingest_inbox.run(inbox, tmp_path / "h.db", wait_s=0, poll_s=0.01) == 1
    assert part.exists()


def test_inbox_sets_aside_a_zip_that_fails_to_parse(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    make_zip(inbox / "bad.zip", xml="<HealthData><Record")
    assert ingest_inbox.run(inbox, tmp_path / "h.db", wait_s=0, poll_s=0.01) == 1
    assert (inbox / "bad.zip.failed").exists() and not (inbox / "bad.zip").exists()


def test_push_writes_known_metrics_only_and_last_write_wins(tmp_path):
    con = store.connect(tmp_path / "h.db")
    r = store.apply_push(con, [{"date": "2026-12-19", "steps": "11,234", "distance_mi": "5.2 mi", "bogus": 1,
                                "flights": "n/a", "active_kcal": True},
                               {"date": "tomorrow", "steps": 5}], now=100)
    assert r == {"wrote": 2, "stored": {"2026-12-19": {"steps": 11234.0, "distance_m": 8368.59}}}
    store.apply_push(con, [{"date": "2026-12-19", "steps": 12000}], now=200)
    d = store.day(con, "2026-12-19")
    assert d["pushed"] == {"steps": {"value": 12000.0, "received_utc": 200},
                           "distance_m": {"value": 8368.59, "received_utc": 100}}


def test_q_reads_and_cannot_write(tmp_path, capsys):
    db = tmp_path / "h.db"
    ingest_export.ingest(make_zip(tmp_path / "export.zip"), db)
    assert q.main(["--db", str(db), "day", "2026-12-19"]) == 0
    assert '"start_local": "2026-12-19 13:38"' in capsys.readouterr().out
    assert q.main(["--db", str(db), "range", "2026-12-19", "2026-12-20"]) == 0
    assert '"steps": 2250' in capsys.readouterr().out
    try:
        q.main(["--db", str(db), "sql", "DELETE FROM samples"])
        raise AssertionError("write went through a read-only connection")
    except Exception as e:  # noqa: BLE001
        assert "readonly" in str(e) or "read-only" in str(e)
    assert q.main(["--db", str(tmp_path / "none.db"), "status"]) == 1
