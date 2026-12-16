#!/usr/bin/env python3
"""Read caches (2026-12-16): the timeline payload cache and its invalidation
on every write this server handles, single flight for concurrent builds, the
calendar's stale-while-revalidate copy and the one-range 0分 read."""
import datetime as dt
import threading
import time

import pytest

from test_mobile import jm  # noqa: F401  (fixture: fresh module, no live I/O)


@pytest.fixture()
def cached(jm, monkeypatch):
    monkeypatch.setattr(jm, "READ_CACHE_ON", True)
    return jm


def _payload(n, **kw):
    return {"rows": [], "points": n, "pending_writes": 0, "is_today": True, "lite": False, **kw}


def _counting_build(jm, monkeypatch, make=_payload, delay=0.0):
    calls = []

    def build(day=None, lite=False):
        calls.append((day, lite))
        if delay:
            time.sleep(delay)
        return make(len(calls), lite=lite)
    monkeypatch.setattr(jm, "build_timeline", build)
    return calls


# --- _Flight ---------------------------------------------------------------

def test_flight_hit_then_expiry_then_invalidate(cached):
    f, n = cached._Flight(), []
    build = lambda: n.append(1) or len(n)
    assert f.get("k", 60, build) == 1
    assert f.get("k", 60, build) == 1 and len(n) == 1          # hit
    assert f.get("k", 0, build) == 2                           # ttl 0: never a hit
    assert f.get("other", 60, build) == 3                      # keys are separate
    f.invalidate()
    assert f.get("k", 60, build) == 4                          # dropped by the write


def test_flight_is_a_passthrough_when_the_cache_is_off(jm):
    f, n = jm._Flight(), []
    assert not jm._read_cache_on()                             # pytest: off by default
    assert [f.get("k", 60, lambda: n.append(1) or len(n)) for _ in range(3)] == [1, 2, 3]


def test_flight_concurrent_builds_share_one_computation(cached):
    f, n, gate = cached._Flight(), [], threading.Event()

    def build():
        n.append(1)
        gate.wait(5)
        return "v%d" % len(n)
    out = []
    ts = [threading.Thread(target=lambda: out.append(f.get("k", 60, build))) for _ in range(6)]
    for t in ts:
        t.start()
    for _ in range(200):                                       # all six inside get()
        if len(n) == 1 and len(f._flying) == 1:
            break
        time.sleep(0.01)
    time.sleep(0.05)
    gate.set()
    for t in ts:
        t.join(5)
    assert out == ["v1"] * 6 and len(n) == 1


def test_flight_build_overlapping_a_write_is_not_stored_or_joined(cached):
    f, n, gate = cached._Flight(), [], threading.Event()

    def slow():
        n.append("slow")
        gate.wait(5)
        return "pre-write"
    first = []
    t = threading.Thread(target=lambda: first.append(f.get("k", 60, slow)))
    t.start()
    while not n:
        time.sleep(0.01)
    f.invalidate()                                             # the write lands mid-build
    # A request after the write builds its own answer instead of joining.
    assert f.get("k", 60, lambda: "post-write") == "post-write"
    gate.set()
    t.join(5)
    assert first == ["pre-write"]                              # its own caller still gets it
    assert f.get("k", 60, lambda: "x") == "post-write"         # and it did not overwrite


def test_flight_keep_false_and_exceptions_are_not_stored(cached):
    f, n = cached._Flight(), []
    build = lambda: n.append(1) or len(n)
    assert f.get("k", 60, build, keep=lambda v: False) == 1
    assert f.get("k", 60, build, keep=lambda v: 1 / 0) == 2    # a failing check = do not store
    with pytest.raises(ZeroDivisionError):
        f.get("k", 60, lambda: 1 / 0)
    assert f.get("k", 60, build) == 3 and not f._flying


# --- /api/timeline ---------------------------------------------------------

def test_timeline_second_get_is_a_cache_hit(cached, monkeypatch):
    calls = _counting_build(cached, monkeypatch)
    c = cached.app.test_client()
    a, b = c.get("/api/timeline").get_json(), c.get("/api/timeline").get_json()
    assert a["ok"] and a == b and a["points"] == 1 and len(calls) == 1
    # lite and a past day are their own entries
    assert c.get("/api/timeline?lite=1").get_json()["lite"] is True
    c.get("/api/timeline?offset=-1")
    assert len(calls) == 3 and calls[2][0] is not None


def test_timeline_is_rebuilt_after_any_write_this_server_handles(cached, monkeypatch):
    calls = _counting_build(cached, monkeypatch)
    monkeypatch.setattr(cached, "delete_entry", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(cached, "log_entry", lambda *a, **k: {"ok": True, "points": 30})
    c = cached.app.test_client()
    assert c.get("/api/timeline").get_json()["points"] == 1
    assert c.post("/api/log", json={"id": "1", "desc": "x", "minutes": 5}).get_json()["ok"]
    assert c.get("/api/timeline").get_json()["points"] == 2    # fresh Σ, not the cached one
    c.post("/api/delete", json={"id": "7"})
    assert c.get("/api/timeline").get_json()["points"] == 3
    c.post("/api/log", json={})                                # a refused write (400) still drops it
    assert c.get("/api/timeline").get_json()["points"] == 4
    c.post("/api/where", json={"tz": "x"})                     # the beacon is not a write
    assert c.get("/api/timeline").get_json()["points"] == 4 and len(calls) == 4


def test_timeline_write_that_raises_still_invalidates(cached, monkeypatch):
    _counting_build(cached, monkeypatch)
    monkeypatch.setattr(cached, "delete_entry", lambda *a, **k: 1 / 0)
    c = cached.app.test_client()
    c.get("/api/timeline")
    assert c.post("/api/delete", json={"id": "7"}).status_code == 500
    assert c.get("/api/timeline").get_json()["points"] == 2


def test_timeline_build_that_overlaps_a_write_is_not_served_afterwards(cached, monkeypatch):
    started, gate, n = threading.Event(), threading.Event(), []

    def build(day=None, lite=False):
        n.append(1)
        if len(n) == 1:
            started.set()
            gate.wait(5)
        return _payload(len(n))
    monkeypatch.setattr(cached, "build_timeline", build)
    monkeypatch.setattr(cached, "delete_entry", lambda *a, **k: {"ok": True})
    t = threading.Thread(target=lambda: cached.app.test_client().get("/api/timeline"))
    t.start()
    assert started.wait(5)
    cached.app.test_client().post("/api/delete", json={"id": "7"})
    gate.set()
    t.join(5)
    assert cached.app.test_client().get("/api/timeline").get_json()["points"] == 2


def test_timeline_concurrent_gets_share_one_build(cached, monkeypatch):
    calls = _counting_build(cached, monkeypatch, delay=0.3)
    out = []
    ts = [threading.Thread(target=lambda: out.append(
        cached.app.test_client().get("/api/timeline?offset=-3").get_json()["points"])) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(5)
    assert out == [1, 1, 1, 1] and len(calls) == 1


@pytest.mark.parametrize("bad", [{"points": None}, {"pending_writes": 2}])
def test_timeline_degraded_or_pending_payload_is_never_stored(cached, monkeypatch, bad):
    calls = _counting_build(cached, monkeypatch, make=lambda n, **kw: _payload(n, **{**kw, **bad}))
    c = cached.app.test_client()
    c.get("/api/timeline"), c.get("/api/timeline")
    assert len(calls) == 2


def test_timeline_not_stored_while_a_calendar_source_cools_down_or_a_past_write_is_queued(cached, monkeypatch):
    calls = _counting_build(cached, monkeypatch, make=lambda n, **kw: _payload(n, **{**kw, "is_today": False}))
    c = cached.app.test_client()
    monkeypatch.setattr(cached, "_CAL_FAIL_UNTIL", {"gcal_client": time.time() + 60})
    c.get("/api/timeline?offset=-1"), c.get("/api/timeline?offset=-1")
    assert len(calls) == 2
    monkeypatch.setattr(cached, "_CAL_FAIL_UNTIL", {})
    from neon import view as nview
    monkeypatch.setattr(nview, "pending_writes", lambda: 1)    # a queued write, past day
    c.get("/api/timeline?offset=-1"), c.get("/api/timeline?offset=-1")
    assert len(calls) == 4
    monkeypatch.setattr(nview, "pending_writes", lambda: 0)
    c.get("/api/timeline?offset=-1"), c.get("/api/timeline?offset=-1")
    assert len(calls) == 5


def test_timeline_ttl_bounds_changes_made_elsewhere(cached, monkeypatch):
    calls = _counting_build(cached, monkeypatch)
    monkeypatch.setattr(cached, "TL_TTL_TODAY_SEC", 0.05)
    c = cached.app.test_client()
    c.get("/api/timeline")
    time.sleep(0.1)
    c.get("/api/timeline")
    assert len(calls) == 2


def test_today_key_is_not_reused_for_the_same_date_as_a_past_day(cached, monkeypatch):
    calls = _counting_build(cached, monkeypatch)
    today = dt.datetime.now(cached._tz()).date()
    cached._timeline_cached(None, False)
    cached._timeline_cached(today, False)                      # same key: is_today both
    assert len(calls) == 1
    assert ("tl", today, True, False) in cached._READS._done
    assert ("tl", today, False, False) not in cached._READS._done


# --- Toggl window ----------------------------------------------------------

def test_lite_and_full_share_one_toggl_read_until_a_write(cached, monkeypatch):
    n = []
    monkeypatch.setattr(cached.toggl_api, "get_entries", lambda **kw: n.append(kw) or [])
    cached._fetch_today(), cached._fetch_today()
    assert len(n) == 1
    cached._invalidate_reads()
    cached._fetch_today()
    assert len(n) == 2
    cached._get_entry("1"), cached._get_entry("1")             # mutations always ask Toggl
    assert len(n) == 4


# --- calendar --------------------------------------------------------------

def _cal(jm, monkeypatch):
    n = []
    monkeypatch.setattr(jm, "_CAL_FAIL_UNTIL", {})
    monkeypatch.setattr(jm, "_fetch_calendar_raw", lambda s, e: n.append(1) or [{"n": len(n)}])
    day = dt.datetime.now(jm._tz()).date() - dt.timedelta(days=2)
    s = dt.datetime.combine(day, dt.time(0, 0), jm._tz())
    return n, day, s, s + dt.timedelta(days=1)


def test_calendar_fresh_copy_is_served_without_a_fetch(cached, monkeypatch):
    n, day, s, e = _cal(cached, monkeypatch)
    assert cached._calendar_raw_cached(day, s, e) == [{"n": 1}]
    assert cached._calendar_raw_cached(day, s, e) == [{"n": 1}] and len(n) == 1


def test_calendar_stale_copy_is_served_and_refreshed_behind_the_request(cached, monkeypatch):
    n, day, s, e = _cal(cached, monkeypatch)
    cached._calendar_raw_cached(day, s, e)
    fresh, stale_ok = cached.CAL_SWR_PAST_SEC
    with cached._CAL_LOCK:
        cached._CAL_CACHE[day] = (time.time() - fresh - 1, cached._CAL_CACHE[day][1])
    assert cached._calendar_raw_cached(day, s, e) == [{"n": 1}]        # stale, at once
    for _ in range(200):
        if len(n) == 2 and day not in cached._CAL_REFRESHING:
            break
        time.sleep(0.01)
    assert cached._calendar_raw_cached(day, s, e) == [{"n": 2}] and len(n) == 2
    with cached._CAL_LOCK:                                              # past stale-ok: fetch in line
        cached._CAL_CACHE[day] = (time.time() - stale_ok - 1, [])
    assert cached._calendar_raw_cached(day, s, e) == [{"n": 3}]


def test_calendar_result_is_not_kept_while_a_source_is_cooling_down(cached, monkeypatch):
    n, day, s, e = _cal(cached, monkeypatch)
    monkeypatch.setattr(cached, "_CAL_FAIL_UNTIL", {"outlook_client": time.time() + 60})
    cached._calendar_raw_cached(day, s, e), cached._calendar_raw_cached(day, s, e)
    assert len(n) == 2 and day not in cached._CAL_CACHE


# --- 0分 D..O in one range ---------------------------------------------------

def _range_excel(monkeypatch, row_cells, lookup=348):
    from neon import excel
    seen = []
    monkeypatch.setattr(excel, "lookup_row", lambda sheet, ds: seen.append(("lookup", sheet)) or lookup)
    monkeypatch.setattr(excel, "read_range",
                        lambda sheet, rng: seen.append((sheet, rng)) or {"ok": True, "rows": [row_cells]})
    monkeypatch.setattr(excel, "read", lambda sheet, col, **kw: seen.append(("read", col)) or {"ok": False})
    return seen


def test_points_and_blocks_come_from_one_range_read(jm, monkeypatch):
    #        D        E      F      G(卯)   H(辰)  I    J    K    L    M    N    O
    cells = ["255.7", "0.0", "0.0", "160.4", "300", "",  "0", "0.0", "", "", "", ""]
    seen = _range_excel(monkeypatch, cells)
    monkeypatch.setattr(jm, "_fetch_today", lambda *a: [])
    tl = jm.build_timeline(dt.datetime.now(jm._tz()).date() - dt.timedelta(days=1), lite=True)
    assert tl["points"] is None and not seen                   # lite: no Neon reads at all
    row = jm._day_points_row(dt.date.today())
    assert row["D"] == "255.7" and row["G"] == "160.4" and row["O"] == ""
    assert ("0分", "D348:O348") in seen and not any(s[0] == "read" for s in seen)
    # same truncation and clamp as the per-column path
    assert jm._block_points(dt.date.today(), 255, row) == {"卯": 160, "辰": 255}
    assert jm._block_points(dt.date.today(), None, row) == {}


@pytest.mark.parametrize("cells,lookup", [(["255", "x"], 348), ([], 348), (["1"] * 13, 348),
                                          (["255"], None)])
def test_unexpected_range_falls_back_to_per_column_reads(jm, monkeypatch, cells, lookup):
    _range_excel(monkeypatch, cells, lookup=lookup)
    assert jm._day_points_row(dt.date.today()) is None


def test_full_build_uses_the_range_and_matches_the_per_column_answer(jm, monkeypatch):
    now = dt.datetime.now(jm._tz())
    if now.hour < 6:
        pytest.skip("needs the 卯 and 辰 dividers to have been emitted")
    from neon import excel
    monkeypatch.setattr(jm, "_fetch_today", lambda *a: [])
    monkeypatch.setattr(jm, "_fetch_events_today", lambda *a: [])
    monkeypatch.setattr(jm, "_habit_strip", lambda today: None)

    def divs(tl):
        return {r["block"]: r["pts"] for r in tl["rows"] if r["type"] == "divider"}
    monkeypatch.setattr(excel, "read", lambda sheet, col, **kw:
                        {"ok": True, "value": {"D": "400.9", "G": "75.5", "H": "900"}.get(col, "")})
    old = jm.build_timeline()                                  # fixture: lookup_row -> None
    seen = _range_excel(monkeypatch, ["400.9", "", "", "75.5", "900"] + [""] * 7)
    new = jm.build_timeline()
    assert not any(s[0] == "read" and s[1] in "DGHIJKLMNO" for s in seen)
    assert new["points"] == old["points"] == 400
    assert divs(new) == divs(old) and divs(new)["卯"] == 76 and divs(new)["辰"] == 400
