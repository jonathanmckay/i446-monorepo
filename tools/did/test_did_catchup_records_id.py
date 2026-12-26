#!/usr/bin/env python3
"""Regression: an overdue daily habit finished through the catch-up path must
record its Todoist id in completed-today, like a plain close does.

Bug (JM 2026-12-26): "i keep marking 1st hci done but it comes back". On
2026-12-25 大洗 (due 12-23, so overdue) was ticked on the phone at 11:52, and
again at 14:48, 14:50, 14:56 and 14:57 (neon-ledger: five `did 大洗` writes to
0n!L360 via dtd-web, the last four 1 -> 1). did-fast fast-forwards an overdue
daily habit with catch_up_recurring instead of /close, and Step 7 built the
name -> id map from close_results alone, so the completion was recorded by
name with no id (vault snapshots of completed-today-ix-local.json that day:
大洗, i447, cpap, night hcmc, i444, 新闻 without ids; wake up and charge,
plain closes, with). The phone hides by id only (dtd.py _completed_ids), so
nothing hid the card while the cache's `today` bucket still held its stale
overdue row (refresh-cache.py keeps that bucket verbatim), and /api/done's
idempotency check let did-fast run again each time.

Fix: completed_id_map() counts an ok catch-up as a finished card.
"""
import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod          # dataclasses resolve cls.__module__
    spec.loader.exec_module(mod)
    return mod


df = _load("did_fast_catchup_ids", HERE / "did-fast.py")

TODAY = dt.date.today().isoformat()
TOMORROW = (dt.date.today() + dt.timedelta(days=1)).isoformat()
STALE = (dt.date.today() - dt.timedelta(days=2)).isoformat()
HABIT = "FAKEcatchup0001"      # never a real Todoist id
PLAIN = "FAKEplain00002"


def test_catch_up_completion_records_its_id():
    ids = df.completed_id_map({HABIT: "大洗", PLAIN: "wake up"},
                              {PLAIN: (True, None)},
                              {HABIT: (True, None)})
    assert ids == {"wake up": PLAIN, "大洗": HABIT}


def test_failed_catch_up_or_close_records_no_id():
    # No id = the close is still owed (_reclose_owed re-drives it on a re-tap).
    ids = df.completed_id_map({HABIT: "大洗", PLAIN: "wake up"},
                              {PLAIN: (False, "503")},
                              {HABIT: (False, "timeout")})
    assert ids == {}


def test_main_passes_catch_up_results():
    src = (HERE / "did-fast.py").read_text()
    assert "completed_id_map(id_to_name, close_results, catch_up_results)" in src


def _phone_rows(tmp_path, done):
    dtd = _load("dtd_catchup_ids", HERE.parent / "dtd" / "dtd.py")
    row = {"id": HABIT, "content": "大洗 (15) [26]", "labels": ["0neon", "hci"],
           "recurring": True}
    cache = {"updated": dt.datetime.now().isoformat(),
             # label bucket: refreshed, Todoist due already moved to tomorrow
             "0neon": [{**row, "due": TOMORROW}], "1neon": [], "夜neon": [], "关键路径": [],
             # today bucket: kept verbatim by refresh-cache.py, still overdue
             "today": [{**row, "due": STALE, "priority": 2, "due_datetime": "",
                        "due_string": "every day"}]}
    (tmp_path / "task-queue.json").write_text(json.dumps(cache))
    (tmp_path / "completed-today.json").write_text(json.dumps(done))
    dtd.CACHE = tmp_path / "task-queue.json"
    dtd.DONE_FILE = tmp_path / "completed-today.json"
    dtd.MIRROR_DIR = tmp_path            # no other host's mirror
    dtd._refresh_cache_if_stale = lambda force=False: None
    return [t["id"] for t in dtd.build_tasks()]


def test_phone_hides_a_caught_up_habit_whose_today_row_is_stale(tmp_path):
    ids = df.completed_id_map({HABIT: "大洗"}, {}, {HABIT: (True, None)})
    done = {"date": TODAY, "names": ["大洗"], "ids": ids}
    assert HABIT not in _phone_rows(tmp_path, done)


def test_name_only_record_is_what_brought_it_back(tmp_path):
    # The 2026-12-25 record shape: name, no id. The phone lists the card.
    done = {"date": TODAY, "names": ["大洗"], "ids": {}}
    assert HABIT in _phone_rows(tmp_path, done)
