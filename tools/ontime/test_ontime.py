"""tools/ontime/ontime.py: the answer picks the number did-fast writes."""
import importlib.util
import sys
from pathlib import Path

_HERE = Path(__file__).parent
_spec = importlib.util.spec_from_file_location("ontime_form", _HERE / "ontime.py")
ot = importlib.util.module_from_spec(_spec)
sys.modules["ontime_form"] = ot
_spec.loader.exec_module(ot)

_fspec = importlib.util.spec_from_file_location("dtd_forms_ontime", _HERE.parent / "dtd" / "dtd_forms.py")
forms = importlib.util.module_from_spec(_fspec)
_fspec.loader.exec_module(forms)


def test_points():
    assert ot.POINTS == {"yes": 20, "no": 15}


def test_parse_answer():
    assert ot.parse_answer("Y") == "yes" and ot.parse_answer(" yes ") == "yes"
    assert ot.parse_answer("n") == "no" and ot.parse_answer("late") == "no"
    assert ot.parse_answer("") is None and ot.parse_answer("maybe") is None


def test_did_fast_args():
    assert ot.did_fast_args("yes")[-1] == "ontime 20"
    assert ot.did_fast_args("no", "6abcDEF12345")[-3:] == ["--task-id", "6abcDEF12345", "ontime 15"]


def test_dry_run_writes_nothing(capsys, monkeypatch):
    monkeypatch.setattr(ot.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran")))
    assert ot.main(["--answer", "yes", "--dry-run"]) == 0
    assert capsys.readouterr().out.strip().endswith("ontime 20")
    assert ot.main(["--answer", "meh"]) == 2


def test_save_reports_failure_and_success(monkeypatch):
    class P:
        def __init__(self, rc, out, err=""):
            self.returncode, self.stdout, self.stderr = rc, out, err
    said = []
    monkeypatch.setattr(ot.form_detach, "announce", said.append)
    monkeypatch.setattr(ot.subprocess, "run",
                        lambda *a, **k: P(0, 'x\n{"results": [{"todoist": {"closed": true}}]}'))
    assert ot.save("yes", None, report=True) == 0 and said[-1] == "✓ ontime on time: +20"
    monkeypatch.setattr(ot.subprocess, "run", lambda *a, **k: P(1, "", "boom"))
    assert ot.save("no", None, report=True) == 1 and said[-1].startswith("✗ ontime not saved: boom")


def test_phone_form():
    assert forms.form_for("ontime (5) [15]") == "ontime"
    sp = forms.spec("ontime")
    assert [f["key"] for f in sp["fields"]] == ["answer"]
    assert sp["fields"][0]["type"] == "choice" and sp["fields"][0]["options"] == ["yes", "no"]
    assert forms.validate("ontime", {"answer": ""}) is not None
    assert forms.validate("ontime", {"answer": "yes"}) is None
    assert forms.closes_card("ontime", {"answer": "no"})
