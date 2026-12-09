"""Apple Watch sleep → fill-only 睡觉 (lib/sleep_sync.py, 2026-12-09)."""
import datetime as dt
import json

import pytest

import sleep_sync as S

TZ = S.TZ


def t(day, h, m=0):
    return dt.datetime(2026, 12, day, h, m, tzinfo=TZ)


def smp(a, b, value="asleepCore", product="Watch7,1"):
    return {"start": a.isoformat(), "end": b.isoformat(), "value": value, "product": product}


def ent(a, b, desc="x", id=1, running=False, pid=None):
    return {"start": a, "end": b, "desc": desc, "id": id, "running": running, "project_id": pid}


@pytest.fixture(autouse=True)
def tmp_root(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "ROOT", tmp_path)
    monkeypatch.setattr(S, "AUTO_SLEEP_STATE", tmp_path / "auto.json")
    monkeypatch.setattr(S, "WRITE_PAUSE", 0)
    return tmp_path


def test_sessions_merge_short_wakes_and_split_long_ones():
    p = {"samples": [smp(t(8, 22, 30), t(9, 1)), smp(t(9, 1, 20), t(9, 3)),   # 20m awake: same
                     smp(t(9, 4), t(9, 6, 30))]}                               # 60m awake: split
    ss = S.sessions(S.parse(p))
    assert [(s["start"], s["end"]) for s in ss] == [(t(8, 22, 30), t(9, 3)), (t(9, 4), t(9, 6, 30))]


def test_watch_samples_win_over_phone():
    p = {"samples": [smp(t(8, 22), t(9, 7), product="iPhone16,1"), smp(t(8, 23), t(9, 6))]}
    (s,) = S.sessions(S.parse(p))
    assert (s["start"], s["end"]) == (t(8, 23), t(9, 6))


def test_in_bed_gives_fall_asleep_start():
    p = {"samples": [smp(t(8, 22, 10), t(9, 6, 40), "inBed", "iPhone16,1"), smp(t(8, 22, 40), t(9, 6, 30))]}
    (s,) = S.sessions(S.parse(p))
    assert s["bed"] == t(8, 22, 10)


def test_plan_fills_empty_night_split_at_midnight():
    sess = {"start": t(8, 22, 40), "end": t(9, 6, 30), "bed": t(8, 22, 10)}
    dels, cr = S.plan(sess, [])
    assert dels == []
    assert [(d, a.strftime("%d %H%M"), b.strftime("%d %H%M%S")) for d, a, b in cr] == [
        ("fall asleep", "08 2210", "08 224000"),
        ("睡觉", "08 2240", "08 235959"),
        ("睡觉", "09 0000", "09 063000")]


def test_plan_never_touches_jms_entries():
    sess = {"start": t(8, 23), "end": t(9, 6, 30)}
    mine = [ent(t(8, 22, 30), t(9, 0, 15), "睡觉", 5),        # his typed bedtime
            ent(t(9, 3), t(9, 3, 30), "xk26 feed", 6)]       # a night waking
    dels, cr = S.plan(sess, mine)
    assert dels == []
    assert [(a.strftime("%H%M"), b.strftime("%H%M")) for _d, a, b in cr] == [("0015", "0300"), ("0330", "0630")]


def test_plan_replaces_only_janus_guess():
    sess = {"start": t(8, 23), "end": t(9, 6, 30)}
    guess = ent(t(9, 0), t(9, 7), "睡觉", 77)
    dels, cr = S.plan(sess, [guess], guess_id=77)
    assert dels == [77] and cr[-1][2] == t(9, 6, 30)


def test_running_timer_counts_as_occupied():
    sess = {"start": t(8, 23), "end": t(9, 6)}
    dels, cr = S.plan(sess, [ent(t(8, 21), t(9, 6), "vibing", 3, running=True)])
    assert cr == [] and dels == []


class FakeToggl:
    def __init__(self, entries):
        self.entries = entries
        self.created, self.deleted, self.reads = [], [], 0

    def get_entries(self, start_date=None, end_date=None):
        self.reads += 1
        return [{"id": e["id"], "start": e["start"].isoformat(), "description": e["desc"],
                 "stop": None if e.get("running") else e["end"].isoformat(),
                 "project_id": e.get("project_id")} for e in self.entries]

    def create_entry(self, desc, a, b, dur, pid, tags):
        nid = 1000 + len(self.created)
        self.created.append((desc, a, b, pid, tags))
        self.entries.append({"id": nid, "start": dt.datetime.fromisoformat(a),
                             "end": dt.datetime.fromisoformat(b), "desc": desc})
        return {"id": nid}

    def delete_entry(self, eid):
        self.deleted.append(eid)
        self.entries = [e for e in self.entries if e["id"] != eid]


def payload(a, b):
    return {"samples": [smp(a, b)]}


def test_sync_is_idempotent_and_ledgered(tmp_root):
    tg = FakeToggl([])
    now = t(9, 9)
    S.sync(payload(t(8, 23), t(9, 6)), tg, now=now)
    assert len(tg.created) == 2 and all(c[4] == ["😈"] for c in tg.created)
    S.sync(payload(t(8, 23), t(9, 6)), tg, now=now)
    assert len(tg.created) == 2 and tg.reads == 1
    led = json.loads((tmp_root / "2026-12-09.json").read_text())
    assert len(next(iter(led["sessions"].values()))["ids"]) == 2


def test_revised_night_redoes_only_own_pieces(tmp_root):
    tg = FakeToggl([ent(t(9, 6, 30), t(9, 7), "kids up", 9)])
    S.sync(payload(t(8, 23), t(9, 6)), tg, now=t(9, 9))
    S.sync(payload(t(8, 23, 20), t(9, 6, 10)), tg, now=t(9, 10))
    assert sorted(tg.deleted) == [1000, 1001]           # only the sync's own
    assert any(e["id"] == 9 for e in tg.entries)


def test_unsettled_session_waits():
    tg = FakeToggl([])
    S.sync(payload(t(8, 23), t(9, 6)), tg, now=t(9, 6, 5))
    assert tg.created == [] and tg.reads == 0


def test_dock_deferred_until_night_lands(tmp_root, monkeypatch):
    (tmp_root / "2026-12-08.json").write_text("{}")       # feed is live
    assert S.expected_but_missing(dt.date(2026, 12, 9), today=dt.date(2026, 12, 9))
    S.dock_marker(dt.date(2026, 12, 9)).write_text("x")
    ran = []
    monkeypatch.setattr(S.subprocess, "run", lambda args, **kw: ran.append(args)
                        or type("R", (), {"returncode": 0, "stdout": "ok", "stderr": ""})())
    S.sync(payload(t(8, 23), t(9, 6)), FakeToggl([]), now=t(9, 9))
    assert ran and ran[0][-1] == "2026-12-09"
    assert not S.dock_marker(dt.date(2026, 12, 9)).exists()
    assert not S.expected_but_missing(dt.date(2026, 12, 9), today=dt.date(2026, 12, 9))


def test_feed_not_live_never_defers(tmp_root):
    assert not S.expected_but_missing(dt.date(2026, 12, 9), today=dt.date(2026, 12, 9))
