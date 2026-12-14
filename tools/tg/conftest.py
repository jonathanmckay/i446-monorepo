"""Keep tg-fast's project inference (toggl.sqlite history + a Haiku call) out
of every test in this directory; test_project_infer.py re-enables it with
mocks."""
import pytest


@pytest.fixture(autouse=True)
def _no_project_inference(monkeypatch):
    monkeypatch.setenv("TG_NO_INFER", "1")


@pytest.fixture(autouse=True)
def _excel_read_fallback(monkeypatch):
    """janus's fetch tests drive the Excel-reply parsers through a faked
    AppleScript read; the fallback is off in production since 2026-12-12."""
    monkeypatch.setenv("NEON_EXCEL_READ_FALLBACK", "1")


@pytest.fixture(autouse=True)
def _current_event_loop():
    """Sync tests call key handlers that build an asyncio.Queue; on Python 3.9
    that needs a current loop. Any earlier test that used asyncio.run() leaves
    the main thread with none, so those tests passed alone and failed in the
    full run (2026-12-14). Give each test a loop when there is none."""
    import asyncio
    import warnings
    made = None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            asyncio.get_event_loop()
        except RuntimeError:
            made = asyncio.new_event_loop()
            asyncio.set_event_loop(made)
    yield
    if made is not None and not made.is_running():
        made.close()
        try:
            if asyncio.get_event_loop_policy()._local._loop is made:   # still ours: leave none behind
                asyncio.set_event_loop(None)
        except Exception:  # noqa: BLE001
            pass
