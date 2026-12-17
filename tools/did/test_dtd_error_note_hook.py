"""JM 2026-12-17: "can we make it so that dtd send error logs to new-notes so
that they get automatically triaged and fixed?" dtd's header repaint (HDRGEN)
hands a failure text to dtd_note_error.py: once per text, without changing
what the header prints, and again after the header has moved on."""
import importlib.util
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("hdr_harness", HERE / "test_dtd_stale_code_header.py")
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)


def _env(tmp_path):
    calls = tmp_path / "calls.txt"
    stub = tmp_path / "note_stub.py"     # stands in for dtd_note_error.py: records its argv
    stub.write_text("import sys\nopen(%r, 'a').write('\\t'.join(sys.argv[1:]) + '\\n')\n" % str(calls))
    return calls, {"DTD_NOTED": str(tmp_path / "noted"), "DTD_NOTE_ERR": str(stub), "DTD_ID": "T1"}


def _calls(calls, want):
    for _ in range(40):                  # the helper is spawned detached
        if calls.exists() and len(calls.read_text().splitlines()) >= want:
            break
        time.sleep(0.05)
    time.sleep(0.15)                     # a wrong extra spawn would land here
    return calls.read_text().splitlines() if calls.exists() else []


def _paint(tmp_path, env, hdr):
    now = time.time()
    return H._run_hdrgen(tmp_path, self_mtime=now, live_mtime=now, dtd_hdr=hdr, env_extra=dict(env))


def test_failure_is_handed_over_once_and_the_header_is_unchanged(tmp_path):
    calls, env = _env(tmp_path)
    out1 = _paint(tmp_path, env, "✗ edit form exited 1: KeyError\n")
    out2 = _paint(tmp_path, env, "✗ edit form exited 1: KeyError\n")       # a repaint
    assert out1 == out2 and "✗ edit form exited 1: KeyError" in out1 and "enter: start" in out1
    assert _calls(calls, 1) == ["--dtd-id\tT1\t✗ edit form exited 1: KeyError"]


def test_it_rearms_once_the_header_moves_on_and_ignores_ordinary_messages(tmp_path):
    calls, env = _env(tmp_path)
    _paint(tmp_path, env, "✓ done\n")
    assert _calls(calls, 0) == []
    _paint(tmp_path, env, "? undo failed\n")
    _paint(tmp_path, env, "✓ done\n")                                     # header moved on
    _paint(tmp_path, env, "? undo failed\n")                              # the same failure again
    got = _calls(calls, 2)
    assert got == ["--dtd-id\tT1\t? undo failed"] * 2, got


def test_without_the_baked_paths_the_hook_is_inert(tmp_path):
    """The other header tests run this script with no DTD_NOTED/DTD_NOTE_ERR:
    nothing may be spawned or written, and the header still prints."""
    now = time.time()
    out = H._run_hdrgen(tmp_path, self_mtime=now, live_mtime=now, dtd_hdr="✗ boom\n")
    assert "✗ boom" in out and not (tmp_path / "noted").exists()
