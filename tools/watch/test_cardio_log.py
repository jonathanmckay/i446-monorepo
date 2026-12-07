"""cardio_log: VO2max + resting HR log for the quarterly hcbp check."""
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cardio_log as cl  # noqa: E402


def ms(y, m, d, h=12):
    return int(datetime(y, m, d, h, tzinfo=cl.ZONE).timestamp() * 1000)


def test_latest_reading_per_kind_per_local_day():
    days = cl.readings_by_day([
        {"kind": "vo2max", "time_ms": ms(2026, 12, 7, 8), "value": 44.0},
        {"kind": "vo2max", "time_ms": ms(2026, 12, 7, 20), "value": 44.6},
        {"kind": "rhr", "time_ms": ms(2026, 12, 7, 6), "value": 57},
        # 23:30 LA is the next day in UTC: must stay on the 7th
        {"kind": "rhr", "time_ms": ms(2026, 12, 6, 23), "value": 59},
    ])
    assert days["2026-12-07"]["vo2max"] == 44.6
    assert days["2026-12-07"]["rhr"] == 57
    assert days["2026-12-06"]["rhr"] == 59


def test_implausible_and_malformed_readings_are_dropped():
    days = cl.readings_by_day([
        {"kind": "vo2max", "time_ms": ms(2026, 12, 7), "value": 4400},
        {"kind": "rhr", "time_ms": "x", "value": 60},
        {"kind": "steps", "time_ms": ms(2026, 12, 7), "value": 50},
        "junk",
    ])
    assert days == {}


def test_baseline_is_set_once_per_quarter():
    daily = {"2026-12-06": {"vo2max": 44.0, "rhr": 58}, "2026-12-07": {"vo2max": 44.6, "rhr": 57},
             "2026-09-30": {"vo2max": 43.0, "rhr": 60}}
    b = cl.update_baselines({}, daily)
    assert b["2026-Q4"] == {"date": "2026-12-06", "vo2max": 44.0, "rhr": 58}
    assert b["2026-Q3"]["date"] == "2026-09-30"
    daily["2026-12-01"] = {"vo2max": 46.0, "rhr": 55}  # older day arriving later
    assert cl.update_baselines(b, daily)["2026-Q4"]["date"] == "2026-12-06"


def test_baseline_needs_a_vo2max():
    assert cl.update_baselines({}, {"2026-12-07": {"vo2max": None, "rhr": 57}}) == {}


def test_render_parse_round_trip():
    base = {"2026-Q4": {"date": "2026-12-07", "vo2max": 44.6, "rhr": 57.0}}
    daily = {"2026-12-07": {"vo2max": 44.6, "rhr": 57.0}, "2026-12-06": {"vo2max": None, "rhr": 59.0}}
    text = cl.render(base, daily, "2026-12-07", "2026-12-07")
    assert "| 2026-12-07 | 44.6 | 57 |" in text
    assert "| 2026-12-06 |  | 59 |" in text
    b2, d2, created = cl.parse(text)
    assert b2 == base and d2 == daily and created == "2026-12-07"


def test_apply_upload_merges_and_keeps_old_days(tmp_path):
    p = tmp_path / "cardio-fitness.md"
    today = date(2026, 12, 7)
    r1 = cl.apply_upload([{"kind": "vo2max", "time_ms": ms(2026, 12, 6), "value": 44.0},
                          {"kind": "rhr", "time_ms": ms(2026, 12, 6), "value": 58}], p, today)
    assert r1["baselines_added"] == ["2026-Q4"]
    r2 = cl.apply_upload([{"kind": "vo2max", "time_ms": ms(2026, 12, 7), "value": 45.0}], p, today)
    assert r2["baselines_added"] == []
    b, d, _ = cl.parse(p.read_text())
    assert d["2026-12-06"] == {"vo2max": 44.0, "rhr": 58.0}
    assert d["2026-12-07"]["vo2max"] == 45.0
    assert b["2026-Q4"]["date"] == "2026-12-06"


def test_empty_upload_writes_nothing(tmp_path):
    p = tmp_path / "cardio-fitness.md"
    assert cl.apply_upload([], p)["days_logged"] == 0
    assert not p.exists()
