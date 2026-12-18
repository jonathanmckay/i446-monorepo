"""Every dtd test runs with error_notes pointed at a temp dir.

dtd's after_request hook (_note_server_error) turns a 5xx from any route into
a `dtd error` line in ~/vault/z_ibx/new-notes.md, which the morning run then
files as a bug. A test that exercises a failing route with the real paths
therefore reports a bug that never happened: 2026-12-17 10:20,
test_dtd_delete.py's mocked Todoist 500 became "web POST /api/delete -> 502
(Todoist HTTP 500)" (6jCMHJhFcx7CPf46); the server log has no such request.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "lib"))
import error_notes  # noqa: E402


@pytest.fixture(autouse=True)
def _error_notes_in_tmp(tmp_path_factory, monkeypatch):
    d = tmp_path_factory.mktemp("error-notes")
    monkeypatch.setattr(error_notes, "NEW_NOTES", d / "new-notes.md")
    monkeypatch.setattr(error_notes, "STATE", d / "state" / "error-notes.json")
    yield d
