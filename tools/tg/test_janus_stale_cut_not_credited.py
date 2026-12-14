"""JM 2026-12-14: "selecting 冥想 for 12/12 ... miscredited the points,
because it should have given like 8 points and it gave 300".

A 冥想 timer started from the phone at 18:22 on 12/12 was never stopped. The
auto-sleep stale rule ended it at 22:00, and ⌥↵ two days later credited the
resulting 217-minute entry as a session (217 minutes + a 109分 长冥想 bonus).
An entry janus ended is now recorded (lib/stale_cuts.py) and ⌥↵ refuses it
until its end is retimed.
"""
import datetime as dtm
import importlib.util
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
TZ = ZoneInfo("America/Los_Angeles")
sys.path.insert(0, str(HERE.parents[1] / "lib"))
import stale_cuts  # noqa: E402


def _load():
    spec = importlib.util.spec_from_file_location("janus_stale_cut_mod", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_stale_cut_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


MOD = _load()
START = dtm.datetime(2026, 12, 12, 18, 22, 54, tzinfo=TZ)
CUT = dtm.datetime(2026, 12, 12, 22, 0, tzinfo=TZ)


def _row(ids, minutes):
    return {"kind": "entry", "raw_desc": "冥想", "start_dt": START.replace(second=0),
            "dur_min": minutes, "entry_ids": list(ids), "project_id": None, "running": False}


def test_a_cut_entry_blocks_until_its_end_is_retimed(tmp_path, monkeypatch):
    monkeypatch.setenv("STALE_CUTS_DIR", str(tmp_path))
    assert stale_cuts.blocked([4651623614], CUT) is None            # nothing recorded
    stale_cuts.record(4651623614, CUT, "冥想")
    # the row end is start + whole minutes: 18:22 + 217m = 21:59
    assert stale_cuts.blocked([4651623614], START.replace(second=0) + dtm.timedelta(minutes=217)) == CUT
    assert stale_cuts.blocked([9, 4651623614], CUT) == CUT          # merged row, stale id not first
    assert stale_cuts.blocked([4651623614], START.replace(minute=30, second=0)) is None   # retimed to 18:30
    assert stale_cuts.blocked([4653101824], CUT) is None            # recreated: a new id


def test_alt_enter_refuses_an_entry_auto_sleep_ended(tmp_path, monkeypatch):
    monkeypatch.setenv("STALE_CUTS_DIR", str(tmp_path))
    stale_cuts.record(4651623614, CUT, "冥想")
    said, ran = [], []
    monkeypatch.setattr(MOD, "flash", lambda msg, *a, **k: said.append(msg))
    monkeypatch.setattr(MOD, "ask", lambda msg: ran.append(("ask", msg)))
    monkeypatch.setattr(MOD, "_run_row_did", lambda *a, **k: ran.append(("did", a)))
    monkeypatch.setattr(MOD, "_done_with_answer", lambda *a, **k: ran.append(("answer", a)))
    MOD._done_entry_row(object(), _row([4651623614], 217))
    assert not ran, ran
    assert len(said) == 1 and "never stopped" in said[0] and "22:00" in said[0]
    # the armed-edit chain keeps only ids[0] on the row: guard_ids carries the rest
    said.clear()
    row = _row([9], 217)
    row["guard_ids"] = [9, 4651623614]
    MOD._done_entry_row(object(), row)
    assert not ran and "never stopped" in said[0]


class _FakeToggl:
    def __init__(self):
        self.calls, self._next = [], 500

    def update_entry(self, eid, **f):
        self.calls.append(("update", eid, f))

    def create_entry(self, *a):
        self._next += 1
        return {"id": self._next}


def test_auto_sleep_records_the_entry_it_cuts(tmp_path, monkeypatch):
    monkeypatch.setenv("STALE_CUTS_DIR", str(tmp_path))
    monkeypatch.setattr(MOD, "AUTO_SLEEP_STATE", tmp_path / "auto-sleep.json")
    monkeypatch.setattr(MOD, "toggl_api", _FakeToggl())
    monkeypatch.setattr(MOD.JE, "emit", lambda *a, **k: None)
    monkeypatch.setattr(MOD, "PROJECT_MAP", {"睡觉": 108358083}, raising=False)
    now = dtm.datetime.now(TZ).replace(hour=1, minute=2, second=0, microsecond=0)
    yday = now.replace(hour=0, minute=0) - dtm.timedelta(days=1)
    timer = {"desc": "冥想", "start_dt": yday.replace(hour=18, minute=22), "end_dt": None,
             "id": 77, "running": True, "project_id": None, "tags": []}
    kind, plan = MOD._auto_sleep_plan([], [timer], now, {})
    assert kind == "stale"
    MOD._auto_sleep_apply_stale(plan, now.date().isoformat())
    assert stale_cuts.blocked([77], yday.replace(hour=22, minute=0)) == yday.replace(hour=22, minute=0)
