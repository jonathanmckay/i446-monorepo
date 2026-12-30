"""JM 2026-12-17: "can we make it so that dtd send error logs to new-notes so
that they get automatically triaged and fixed?" The shared writer keeps
janus's contract: one line per distinct error, none while it is still there."""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("error_notes", Path(__file__).with_name("error_notes.py"))
en = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(en)

T0 = 1797530000.0


def _paths(tmp_path):
    notes = tmp_path / "new-notes.md"
    notes.write_text("note: header")                      # no trailing newline
    return notes, tmp_path / "state" / "error-notes.json"


def test_one_line_with_context_after_whatever_is_there(tmp_path):
    notes, state = _paths(tmp_path)
    assert en.note("dtd error", "✗ edit form\n exited 1", "last action: done 6j4r", notes=notes, state=state, now=T0)
    lines = notes.read_text().splitlines()
    assert lines[0] == "note: header" and len(lines) == 2
    assert lines[1].startswith("dtd error ") and lines[1].endswith(": ✗ edit form exited 1  (last action: done 6j4r)")


def test_same_error_is_not_repeated_while_its_line_is_there_or_within_the_hour(tmp_path):
    notes, state = _paths(tmp_path)
    assert en.note("dtd error", "✗ foo (did-fast exit 1, no output)", notes=notes, state=state, now=T0)
    assert not en.note("dtd error", "✗ foo (did-fast exit 2, no output)", notes=notes, state=state, now=T0 + 60)
    assert not en.note("dtd error", "✗ foo (did-fast exit 1, no output)", notes=notes, state=state, now=T0 + 7200)  # line still there
    notes.write_text("note: header\n")                    # /notes filed it
    assert not en.note("dtd error", "✗ foo (did-fast exit 1, no output)", notes=notes, state=state, now=T0 + 1800)
    assert en.note("dtd error", "✗ foo (did-fast exit 1, no output)", notes=notes, state=state, now=T0 + 7200)
    assert en.note("dtd error", "✗ another thing failed", notes=notes, state=state, now=T0 + 7201)
    assert len(notes.read_text().splitlines()) == 3


def test_labels_do_not_suppress_each_other_and_nothing_raises(tmp_path):
    notes, state = _paths(tmp_path)
    assert en.note("janus error", "write failed", notes=notes, state=state, now=T0)
    assert en.note("dtd error", "write failed", notes=notes, state=state, now=T0)
    assert not en.note("dtd error", "   ", notes=notes, state=state, now=T0)
    assert not en.note("dtd error", "x", notes=tmp_path / "no" / "dir" / "n.md", state=state, now=T0)


def test_exact_keeps_two_messages_that_differ_only_in_digits(tmp_path):
    """2026-12-29, the 中文 kid-tag warning: each line names one entry by its
    time, so the digit-folding that makes "exited 1" and "exited 2" one error
    would swallow the second entry's warning."""
    import error_notes as en
    notes, state = tmp_path / "n.md", tmp_path / "s.json"
    kw = dict(notes=notes, state=state, exact=True)
    assert en.note("janus needs you", "中文 logged 12-29 16:35 has no kid tag", **kw)
    assert en.note("janus needs you", "中文 logged 12-29 17:40 has no kid tag", **kw)
    assert not en.note("janus needs you", "中文 logged 12-29 17:40 has no kid tag", **kw)
    assert len(notes.read_text().splitlines()) == 2
