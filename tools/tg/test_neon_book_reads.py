"""neon_book_reads: janus's Excel replies rebuilt from the Neon book."""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
import neon_book_reads as nbr  # noqa: E402
from neon import calc  # noqa: E402
from neon.calc import col_index as ci  # noqa: E402

DAY = dt.date(2026, 11, 22)
S = calc.serial(DAY)


def _book(extra=None):
    cells = {("0分", ci("B"), 324): S, ("0分", ci("D"), 324): "=SUM(P324:Y324)",
             ("0分", ci("G"), 324): 16.0, ("0分", ci("H"), 324): "=D324-SUM(G324)",
             ("0分", ci("P"), 324): "=13+4", ("0分", ci("R"), 324): 40.0,
             ("0n", ci("C"), 327): S, ("0n", ci("D"), 1): "睡觉", ("0n", ci("E"), 1): "cpap", ("0n", ci("AP"), 1): "ص",
             ("0n", ci("E"), 327): 0.0, ("0n", ci("AP"), 327): 3.0,
             ("0n", ci("AQ"), 375): 156.0, ("0n", ci("AR"), 375): 299.0, ("0n", ci("AS"), 375): "=80+9",
             ("hcbi", ci("B"), 328): S, ("hcbi", ci("U"), 328): "=SUM(AL328,AO328)", ("hcbi", ci("AL"), 328): "=480",
             ("hcbi", ci("B"), 380): "Q4", ("hcbi", ci("E"), 380): -56.0, ("hcbi", ci("F"), 381): -21.0,
             ("hcbi", ci("Y"), 380): 755.0,
             ("hcbi", ci("B"), 376): "Q3", ("hcbi", ci("E"), 376): -112.0,
             ("hcbi", ci("B"), 384): 2026.0, ("hcbi", ci("E"), 384): -301.0,
             # Sun 11/22 is day four of the Thu-Wed hcb week: the week segment is rows 325..328
             ("hcbi", ci("E"), 328): 2.0, ("hcbi", ci("O"), 328): 3.0,
             ("hcbi", ci("Y"), 328): 40.0, ("hcbi", ci("AA"), 328): 90.5,
             ("hcbi", ci("X"), 388): -1552.7}
    cells.update(extra or {})
    return calc.Book(cells)


def test_points_reply_has_the_shape_fetch_points_parses():
    parts = nbr.raw_points(_book(), DAY).split("|")
    assert len(parts) == 1 + 9 + 10 + 9
    assert float(parts[0]) == 57.0                                  # D
    assert parts[1] == "16.0" and parts[2] == "=D324-SUM(G324)"     # a lock is a literal, the residual a formula
    assert [float(p) for p in parts[10:20] if p] == [17.0, 40.0]
    assert float(parts[20]) == 16.0 and float(parts[21]) == 41.0    # G:O values: the residual is Σ − locks


def test_habits_reply_segments():
    raw = nbr.raw_habits(_book(), DAY, ["AQ375", "AR375", "AS375"], "X388")
    body, kcal = raw.rsplit("||kcal=", 1)
    assert float(kcal) == 480.0
    row, ytd, dozen = body.split("||")
    assert row.startswith("睡觉\t|cpap\t0.0|") and "ص\t3.0|" in row
    assert ytd.split("|")[:3] == ["156.0", "299.0", "89.0"]
    dozen, total = dozen.split("#")
    assert float(total) == -1552.7
    assert "~" not in dozen                       # the annual block is retired (2026-12-12)
    dozen, week = dozen.split("^")
    cur, prev = dozen.split(";")
    r1, r2 = cur.split("|")
    assert r1.split(",")[0] == "-56.0" and r1.split(",")[20] == "755.0" and r2.split(",")[1] == "-21.0"
    assert prev.split("|")[0].split(",")[0] == "-112.0"
    # this hcb week's day rows, "E..O,Y,Z,AA,W," each: Thu 11/19 .. Sun 11/22
    # (W, the day's caffeine, last since 2026-12-14)
    assert week.split("/") == [",,,,,,,,,,,,,,,"] * 3 + ["2.0,,,,,,,,,,3.0,40.0,,90.5,,"]


def test_habits_week_segment_spans_thursday_to_the_day():
    """Tue 11/24: rows 323..328 are Thu 11/19..Tue; row 326 is Sunday."""
    tue = dt.date(2026, 11, 24)
    b = _book({("hcbi", ci("B"), 328): calc.serial(tue), ("hcbi", ci("B"), 327): calc.serial(tue) - 1,
               ("hcbi", ci("B"), 326): calc.serial(tue) - 2, ("hcbi", ci("E"), 326): 1.0,
               ("0n", ci("C"), 327): calc.serial(tue)})
    raw = nbr.raw_habits(b, tue, ["AQ375", "AR375", "AS375"], "X388")
    week = raw.split("||")[2].split("#")[0].split("^")[1]
    rows = week.split("/")
    assert len(rows) == 6 and rows[3].startswith("1.0,") and rows[5].startswith("2.0,")


def test_blanks_and_errors_read_empty():
    b = _book({("0分", ci("R"), 324): "=1/0"})
    parts = nbr.raw_points(b, DAY).split("|")
    assert parts[0] == "" and parts[12] == "" and parts[13] == ""      # D and R are errors, S is blank


def test_no_row_for_the_day_means_no_answer():
    assert nbr.raw_points(_book(), dt.date(2025, 1, 1)) is None
    assert nbr.raw_habits(_book(), dt.date(2025, 1, 1), [], "X388") is None


def test_under_pytest_the_live_book_is_never_read(monkeypatch):
    monkeypatch.delenv("NEON_TEST_DB_OK", raising=False)
    assert nbr.live_book() is None and nbr.points(DAY) is None


class _P:
    def __init__(self, rc, out):
        self.returncode, self.stdout, self.stderr = rc, out, ""


def test_off_ix_the_reply_is_asked_of_ix(monkeypatch):
    """A janus on Straylight has no seed and no ledger: Ix's book answers."""
    monkeypatch.delenv("NEON_TEST_DB_OK", raising=False)       # live_book() is None, as on Straylight
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        return _P(0, "OK\t57.0|16.0\n")
    assert nbr.points(DAY, run) == "57.0|16.0"
    assert seen[0][0] == "ssh" and seen[0][-1].endswith("neon_book_reads.py points 2026-11-22")
    assert nbr.habits(DAY, ["AQ375", "AR375"], "X388", run) == "57.0|16.0"
    assert seen[1][-1].endswith("habits 2026-11-22 AQ375,AR375 X388")
    assert nbr.points(DAY, lambda cmd, **kw: _P(255, "")) is None            # ix unreachable: the caller falls back
    assert nbr.points(DAY, lambda cmd, **kw: _P(0, "Last login: Sun")) is None
    assert nbr.points(DAY) is None                                           # pytest never opens an ssh connection


# --- strip snapshot (2026-12-08): Ix publishes, janus off Ix reads ---------

def test_snapshot_round_trip(tmp_path):
    p = tmp_path / "neon-strip.json"
    nbr.write_snapshot(nbr.build_snapshot(DAY, book=_book()), path=p)
    hit, pts = nbr._snapshot_reply("points", DAY, path=p)
    assert hit and pts == nbr.raw_points(_book(), DAY)
    hit, hab = nbr._snapshot_reply("habits", DAY, nbr.YTD_CELLS, nbr.TOTAL_CELL, path=p)
    assert hit and hab.endswith("||kcal=480.0")
    assert not (tmp_path / ".syncthing.neon-strip.json.tmp").exists()


def test_snapshot_misses_on_other_day_cells_or_age(tmp_path, monkeypatch):
    p = tmp_path / "neon-strip.json"
    nbr.write_snapshot(nbr.build_snapshot(DAY, book=_book()), path=p)
    assert nbr._snapshot_reply("points", DAY + dt.timedelta(days=1), path=p) == (False, None)
    assert nbr._snapshot_reply("habits", DAY, ["AQ375"], nbr.TOTAL_CELL, path=p) == (False, None)
    monkeypatch.setattr(nbr.time, "time", lambda: 10 ** 12)
    assert nbr._snapshot_reply("points", DAY, path=p) == (False, None)


def test_tombstone_is_a_hit_with_no_reply(tmp_path, monkeypatch):
    # Ix's book could not answer: janus must take its Excel path, not serve
    # an older snapshot and not ask Ix over ssh for the same no.
    p = tmp_path / "neon-strip.json"
    monkeypatch.setattr(nbr, "live_book", lambda: None)
    nbr.write_snapshot(nbr.build_snapshot(DAY), path=p)
    assert nbr._snapshot_reply("points", DAY, path=p) == (True, None)


def test_off_ix_reads_the_snapshot_before_ssh(tmp_path, monkeypatch):
    p = tmp_path / "neon-strip.json"
    nbr.write_snapshot(nbr.build_snapshot(DAY, book=_book()), path=p)
    monkeypatch.setattr(nbr, "SNAPSHOT", p)
    monkeypatch.setenv("NEON_TEST_SNAPSHOT_OK", "1")
    monkeypatch.setattr(nbr, "live_book", lambda: None)
    asked = []
    monkeypatch.setattr(nbr, "_ask_ix", lambda *a, **k: asked.append(a))
    assert nbr.points(DAY) == nbr.raw_points(_book(), DAY)
    assert asked == []


# --- past days in the snapshot (2026-12-26) --------------------------------
# Bug: "why does it take multiple seconds longer to load the header of janus
# than the content in CLI?" The snapshot held today only, so every past-day
# view off Ix cost two fresh ssh connections to Ix for the header while the
# timeline painted from the local Toggl cache.

def _week_book():
    """_book() plus a 0分 and a 0n row for each of the seven days before DAY."""
    extra = {}
    for k in range(1, 8):
        extra[("0分", ci("B"), 324 - k)] = S - k
        extra[("0分", ci("R"), 324 - k)] = 10.0 + k
        extra[("0n", ci("C"), 327 - k)] = S - k
        extra[("0n", ci("AP"), 327 - k)] = float(k)
    return _book(extra)


def test_snapshot_serves_past_days_without_ssh(tmp_path, monkeypatch):
    p = tmp_path / "neon-strip.json"
    nbr.write_snapshot(nbr.build_snapshot(DAY, book=_week_book()), path=p)
    for back in (1, nbr.SNAPSHOT_PAST_DAYS):
        past = DAY - dt.timedelta(days=back)
        assert nbr.raw_points(_week_book(), past) is not None, "fixture must hold this day"
        assert nbr._snapshot_reply("points", past, path=p) == (True, nbr.raw_points(_week_book(), past))
        assert nbr._snapshot_reply("habits", past, nbr.YTD_CELLS, nbr.TOTAL_CELL, path=p) == (
            True, nbr.raw_habits(_week_book(), past, nbr.YTD_CELLS, nbr.TOTAL_CELL))
        assert nbr.snapshot_covers(past, path=p)
    monkeypatch.setattr(nbr, "SNAPSHOT", p)
    monkeypatch.setenv("NEON_TEST_SNAPSHOT_OK", "1")
    monkeypatch.setattr(nbr, "live_book", lambda: None)
    asked = []
    monkeypatch.setattr(nbr, "_ask_ix", lambda *a, **k: asked.append(a))
    past = DAY - dt.timedelta(days=2)
    assert nbr.points(past) == nbr.raw_points(_week_book(), past)
    assert nbr.habits(past, nbr.YTD_CELLS, nbr.TOTAL_CELL) == nbr.raw_habits(_week_book(), past, nbr.YTD_CELLS, nbr.TOTAL_CELL)
    assert asked == []


def test_snapshot_past_day_outside_the_window_or_old_shape_still_asks_ix(tmp_path):
    p = tmp_path / "neon-strip.json"
    body = nbr.build_snapshot(DAY, book=_week_book())
    nbr.write_snapshot(body, path=p)
    far = DAY - dt.timedelta(days=nbr.SNAPSHOT_PAST_DAYS + 1)
    assert nbr._snapshot_reply("points", far, path=p) == (False, None)
    assert not nbr.snapshot_covers(far, path=p)
    # A snapshot from a publisher that predates this (no "days"): today still
    # answers, a past day is a miss, never a tombstone.
    old = {k: v for k, v in body.items() if k != "days"}
    nbr.write_snapshot(old, path=p)
    assert nbr._snapshot_reply("points", DAY, path=p)[0] is True
    assert nbr._snapshot_reply("points", DAY - dt.timedelta(days=1), path=p) == (False, None)
    assert nbr.snapshot_covers(DAY, path=p) and not nbr.snapshot_covers(DAY - dt.timedelta(days=1), path=p)


def test_a_past_day_that_cannot_be_read_never_tombstones_today(tmp_path, monkeypatch):
    real = nbr.raw_points
    bad = DAY - dt.timedelta(days=3)

    def flaky(book, day):
        if day == bad:
            raise RuntimeError("no such row")
        return real(book, day)
    monkeypatch.setattr(nbr, "raw_points", flaky)
    body = nbr.build_snapshot(DAY, book=_week_book())
    assert body["points"] is not None and body["habits"] is not None
    assert bad.isoformat() not in body["days"]
    assert (DAY - dt.timedelta(days=1)).isoformat() in body["days"]
    p = tmp_path / "neon-strip.json"
    nbr.write_snapshot(body, path=p)
    assert nbr._snapshot_reply("points", bad, path=p) == (False, None)      # a miss: ssh may still answer


def test_snapshot_ignored_under_pytest(monkeypatch):
    monkeypatch.delenv("NEON_TEST_SNAPSHOT_OK", raising=False)
    assert nbr.snapshot_key() is None
    assert nbr._snapshot_reply("points", DAY) == (False, None)


def test_publish_loop_writes_on_settled_change_and_skips_repeats(tmp_path, monkeypatch):
    keys = iter([1, 1, 1, 2, 2, 2])
    monkeypatch.setattr(nbr, "ledger_key", lambda: next(keys))
    monkeypatch.setattr(nbr, "loaded_key", lambda: None)
    bodies = iter([{"day": DAY.isoformat(), "points": "a"}, {"day": DAY.isoformat(), "points": "a"},
                   {"day": DAY.isoformat(), "points": "b"}] + [{"day": DAY.isoformat(), "points": "b"}] * 5)
    monkeypatch.setattr(nbr, "build_snapshot", lambda day: next(bodies))
    wrote = []
    monkeypatch.setattr(nbr, "write_snapshot", lambda body: wrote.append(body["points"]))
    nbr.publish_loop(today=lambda: DAY, sleep=lambda _: None, iterations=6)
    assert wrote == ["a", "b"]


def test_publish_loop_exits_when_its_parent_is_gone(monkeypatch):
    """2026-12-12: launchd runs the loop under `ssh localhost`; a loop whose
    ssh had been restarted on 12-08 lived on as an orphan and kept overwriting
    the snapshot in its old shape, so the bar off Ix never got the weekly
    Daily Dozen. The loop stops at the first tick after its parent changes."""
    monkeypatch.setattr(nbr, "ledger_key", lambda: 1)
    monkeypatch.setattr(nbr, "loaded_key", lambda: None)
    monkeypatch.setattr(nbr, "build_snapshot", lambda day: {"day": DAY.isoformat(), "points": "a"})
    wrote = []
    monkeypatch.setattr(nbr, "write_snapshot", lambda body: wrote.append(body["points"]))
    parents = iter([500, 500, 500, 1, 1, 1, 1])              # start, two ticks, then orphaned
    ticks = []
    nbr.publish_loop(today=lambda: DAY, sleep=lambda _: ticks.append(1), iterations=6, ppid=lambda: next(parents))
    assert len(ticks) == 2 and wrote == ["a"]


# --- 2026-12-12: book-primary --------------------------------------------------

def test_excel_fallback_is_off_unless_asked_for(monkeypatch):
    monkeypatch.delenv("NEON_EXCEL_READ_FALLBACK", raising=False)
    assert nbr.excel_fallback_ok() is False
    monkeypatch.setenv("NEON_EXCEL_READ_FALLBACK", "1")
    assert nbr.excel_fallback_ok() is True


def _live(monkeypatch, tmp_path, primary: bool, lag_s: float):
    from neon import book
    monkeypatch.setenv("NEON_TEST_DB_OK", "1")
    monkeypatch.delenv("NEON_BOOK_READS", raising=False)
    b = _book()
    b.meta, b.unknown = {"src_mtime": 1000.0}, []
    src = tmp_path / "v12.2.xlsx"
    src.write_text("x")
    import os
    os.utime(src, (1000.0 + lag_s, 1000.0 + lag_s))
    monkeypatch.setattr(book, "SRC", src)
    monkeypatch.setattr(book, "load", lambda *a, **k: b)
    monkeypatch.setattr(book, "book_primary", lambda: primary)
    monkeypatch.setattr(nbr, "ledger_key", lambda: ("k", primary, lag_s))
    nbr._cache.update(key=None, book=None, at=0.0)
    return b


def test_a_mirror_saved_after_the_checkpoint_does_not_silence_the_book(monkeypatch, tmp_path):
    """Book primary: v12.2's saves are always newer than the nightly
    checkpoint. That used to read as "seed behind the workbook" → None →
    janus asked the lagging Excel."""
    b = _live(monkeypatch, tmp_path, primary=True, lag_s=6 * 3600)
    assert nbr.live_book() is b
    _live(monkeypatch, tmp_path, primary=False, lag_s=6 * 3600)
    assert nbr.live_book() is None                 # Excel primary: still refused, as before
