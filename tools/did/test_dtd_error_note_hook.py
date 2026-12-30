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


def test_done_on_a_card_named_after_an_error_files_nothing_end_to_end(tmp_path):
    """12-29 12:12, the real HDRGEN with the real dtd_note_error.py: done on
    the card 😈 dtd: fix "? defer failed" painted "⏳ completing: <name>", the
    zsh gate saw " failed", and the note read `? defer failed  ("; last
    action: done 6jH37r7fW7mvjGW6)`. A real defer failure still files."""
    notes, ev = tmp_path / "new-notes.md", tmp_path / "ev.tsv"
    notes.write_text("note: header\n")
    ev.write_text(f"{time.time()}\tT1\taction\tdone\t6jH37r7fW7mvjGW6\t\n")
    env = {"DTD_NOTED": str(tmp_path / "noted"), "DTD_NOTE_ERR": str(HERE / "dtd_note_error.py"), "DTD_ID": "T1",
           "DTD_ERROR_NOTES": str(notes), "DTD_EVENTS": str(ev), "XDG_STATE_HOME": str(tmp_path / "state")}
    card = '😈 dtd: fix "? defer failed"'
    out = _paint(tmp_path, env, f"⏳ completing: {card}\n")
    assert f"⏳ completing: {card}" in out
    _paint(tmp_path, env, f"✓ {card} → done ✓\n")
    time.sleep(1.0)                       # the helper is detached
    assert notes.read_text() == "note: header\n"
    _paint(tmp_path, env, f"? defer failed: {card} (restored to list) — task id 6jH3 not found\n")
    for _ in range(60):
        if len(notes.read_text().splitlines()) > 1:
            break
        time.sleep(0.05)
    lines = notes.read_text().splitlines()
    assert len(lines) == 2 and f": ? defer failed  ({card} (restored to list) — task id 6jH3 not found; last action: done" in lines[1], lines
