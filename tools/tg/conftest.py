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
