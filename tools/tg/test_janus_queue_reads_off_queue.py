"""Queued writes don't wait on the previous job's re-reads (JM 2026-12-06:
"writes block further actions"). Each queued job used to await its own
fetch_today + fetch_points (Excel over ssh, 4-15 s on Straylight) before the
queue moved on. Jobs now mark what's stale and return; one refresher reads,
never overlapping itself, and reads Neon only once no write is in flight."""
import asyncio
import importlib.util
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).parent


def _load(tmp_path):
    spec = importlib.util.spec_from_file_location("janus_queue_reads", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_queue_reads"] = mod
    spec.loader.exec_module(mod)
    mod.TASK_QUEUE = tmp_path / "no-task-queue.json"
    return mod


class _App:
    def create_background_task(self, coro):
        return asyncio.get_running_loop().create_task(coro)

    def invalidate(self):
        pass


def test_second_write_starts_before_first_jobs_reads_finish(tmp_path, monkeypatch):
    mod = _load(tmp_path)
    log, live, lock = [], [0], threading.Lock()

    def did(cmd, flags=None, task=None):
        log.append(("did", cmd, time.monotonic()))
        time.sleep(0.05)
        return "ok", {"results": []}

    def slow_points():
        with lock:
            live[0] += 1
            assert live[0] == 1, "fetch_points must never overlap itself"
        log.append(("points", None, time.monotonic()))
        time.sleep(0.6)  # Excel over ssh
        with lock:
            live[0] -= 1

    monkeypatch.setattr(mod, "run_did_fast_data", did)
    monkeypatch.setattr(mod, "_mark_cmd_done_today", lambda key: None)
    monkeypatch.setattr(mod, "flash", lambda *a, **k: None)
    monkeypatch.setitem(mod._REFRESH_FNS, "today", (lambda: time.sleep(0.6),))
    monkeypatch.setitem(mod._REFRESH_FNS, "points", (slow_points,))

    async def go():
        app = _App()
        t0 = time.monotonic()
        mod._run_row_did(app, "a 1000-1010", "a 1000-1010", flags=())
        mod._run_row_did(app, "b 1010-1020", "b 1010-1020", flags=())
        await mod.STATE.work_q.join()
        writes_done = time.monotonic() - t0
        for _ in range(60):  # let the refresher finish its pass
            await asyncio.sleep(0.05)
            if not mod.STATE.refresh_busy and not mod.STATE.refresh_dirty:
                break
        return writes_done

    writes_done = asyncio.run(go())
    dids = [t for k, _, t in log if k == "did"]
    points = [t for k, _, t in log if k == "points"]
    assert len(dids) == 2 and writes_done < 0.5, f"writes waited on reads: {writes_done:.2f}s"
    assert points and min(points) >= max(dids), "Neon read while a write was in flight"


def test_neon_reads_are_held_while_a_write_is_in_flight(tmp_path):
    mod = _load(tmp_path)
    mod.STATE.refresh_dirty = {"today", "points", "habits"}
    mod.STATE.conversion_in_flight = True
    assert mod._refresh_batch() == {"today"}
    assert mod.STATE.refresh_dirty == {"points", "habits"}
    mod.STATE.conversion_in_flight = False
    assert mod._refresh_batch() == {"points", "habits"}
