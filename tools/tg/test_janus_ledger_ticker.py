"""ticker_ledger (2026-12-01): an /ate from Claude Code took up to 120 s to show
in janus because only ticker_points re-read Neon. The watcher re-reads within
~1 s of a ledger write, book only, and re-fires when a read hit the stale
RELOAD_S cache."""
import asyncio
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import janus  # noqa: E402


class _App:
    def invalidate(self):
        pass


def _run(keys, loaded, book=True, conversion=False):
    """Drive ticker_ledger over a scripted ledger_key() sequence; return how
    many refreshes fired. `loaded` maps refresh number -> loaded_key()."""
    seq = iter(keys)
    fired = []

    class _Stop(Exception):
        pass

    def key():
        try:
            return next(seq)
        except StopIteration:
            raise _Stop

    async def no_sleep(_):
        pass

    async def drive():
        orig = (janus.neon_book_reads.ledger_key, janus.neon_book_reads.loaded_key,
                janus.neon_book_reads.live_book, janus._ledger_refresh, janus.asyncio.sleep)
        janus.neon_book_reads.ledger_key = key
        janus.neon_book_reads.loaded_key = lambda: loaded.get(len(fired))
        janus.neon_book_reads.live_book = lambda: object() if book else None
        janus._ledger_refresh = lambda: fired.append(1)
        janus.asyncio.sleep = no_sleep
        janus.STATE.conversion_in_flight = conversion
        try:
            # ledger_key raising _Stop escapes to_thread; the ticker swallows
            # Exception, so stop via a BaseException subclass instead.
            await janus.ticker_ledger(_App())
        except _Stop:
            pass
        finally:
            (janus.neon_book_reads.ledger_key, janus.neon_book_reads.loaded_key,
             janus.neon_book_reads.live_book, janus._ledger_refresh, janus.asyncio.sleep) = orig
            janus.STATE.conversion_in_flight = False

    _Stop.__bases__ = (BaseException,)
    asyncio.run(drive())
    return len(fired)


def test_no_fire_without_a_write():
    assert _run([1, 1, 1, 1], {}) == 0


def test_fires_once_after_key_settles():
    # boot 1, write -> 2 (unstable), 2 (stable: fire), then quiet
    assert _run([1, 2, 2, 2, 2], {1: 2}) == 1


def test_stale_cache_read_refires():
    # first read reflected the old key (RELOAD_S cache), second the new one
    assert _run([1, 2, 2, 2, 2, 2], {1: 1, 2: 2}) == 2


def test_no_book_stops_until_next_write():
    assert _run([1, 2, 2, 2, 2], {}, book=False) == 1


def test_skips_during_conversion():
    assert _run([1, 2, 2, 2], {}, conversion=True) == 0


def test_off_ix_is_a_noop():
    assert _run([None, None, None], {}) == 0


def test_off_ix_watches_the_published_snapshot(monkeypatch):
    # 2026-12-08: janus on Straylight has no ledger; Ix's strip snapshot
    # (Syncthing) moving must repaint the strip.
    snaps = iter([10, 20, 20, 20])
    monkeypatch.setattr(janus.neon_book_reads, "snapshot_key", lambda: next(snaps, 20))
    assert _run([None, None, None, None], {}, book=False) == 1


def test_off_ix_refreshes_a_past_day_the_snapshot_carries(monkeypatch):
    """2026-12-26: the snapshot now carries a week of past days, so a viewed
    past day is re-read on each publish (a file read). Without this a
    backfill on a past day showed its pre-write header until ticker_points,
    up to 120 s later. A day the snapshot does not carry still waits: that
    re-read would be two ssh connections per publish."""
    import datetime as dt
    calls = []
    monkeypatch.setattr(janus, "fetch_points", lambda: calls.append("p"))
    monkeypatch.setattr(janus, "fetch_habits_today", lambda: calls.append("h"))
    monkeypatch.setattr(janus.neon_book_reads, "live_book", lambda: None)
    monkeypatch.setattr(janus.neon_book_reads, "snapshot_key", lambda: 10)
    viewed = dt.datetime(2026, 12, 24, 13, 0)
    monkeypatch.setattr(janus, "view_now", lambda: viewed)
    monkeypatch.setattr(janus.STATE, "day_offset", -2)
    asked = []
    monkeypatch.setattr(janus.neon_book_reads, "snapshot_covers",
                        lambda day: asked.append(day) or day == dt.date(2026, 12, 24))
    janus._ledger_refresh()
    assert calls == ["p", "h"] and asked == [dt.date(2026, 12, 24)]
    calls.clear()
    viewed = dt.datetime(2026, 12, 1, 13, 0)
    monkeypatch.setattr(janus, "view_now", lambda: viewed)
    janus._ledger_refresh()
    assert calls == []

