"""neon-review-write.py: row checks before a journaled /batch_write."""
import importlib.util
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent


@pytest.fixture()
def w(monkeypatch):
    spec = importlib.util.spec_from_file_location("neon_review_write", HERE / "neon-review-write.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["neon_review_write"] = mod
    spec.loader.exec_module(mod)
    calls = []

    def fake_bw(sheet, items, *, date=None, row=None, src=None, fallback=True):
        calls.append(dict(sheet=sheet, items=list(items), date=date, row=row, src=src,
                          fallback=fallback))
        return {"ok": True, "row": row, "results": [{"col": i["col"], "chain": "ok"} for i in items]}
    monkeypatch.setattr(mod.excel, "batch_write", fake_bw)
    monkeypatch.setattr(mod.excel, "read",
                        lambda sheet, col, row=None, date=None: {"ok": True, "value": "10.3"})
    monkeypatch.setattr(mod.excel, "lookup", lambda sheet, key: {"ok": True, "row": 295})
    monkeypatch.setattr(mod, "LOOKUP_RETRY_WAIT", 0)
    mod._calls = calls
    return mod


def test_parse_cell(w, tmp_path):
    f = tmp_path / "t.txt"
    f.write_text('line one\nline "two"\n', encoding="utf-8")
    assert w.parse_cell(f"D=@{f}") == {"col": "D", "value": 'line one\nline "two"', "mode": "text"}
    assert w.parse_cell("F=2134") == {"col": "F", "value": 2134}
    assert w.parse_cell("f=1.5") == {"col": "F", "value": 1.5}
    assert w.parse_cell("B=MA") == {"col": "B", "value": "MA", "mode": "text"}
    assert w.parse_cell("B==SUM(A1)") == {"col": "B", "value": "=SUM(A1)", "mode": "text"}
    with pytest.raises(ValueError):
        w.parse_cell("nocol")


def test_label_row_write(w):
    assert w.main(["--sheet", "i9+m5x2", "--row", "44", "--label", "10.3", "--src", "1i9",
                   "B=MA", "F=10"]) == 0
    (c,) = w._calls
    assert c["row"] == 44 and c["date"] == "10.3" and c["src"] == "1i9" and c["fallback"] is False     # the daemon is the only writer
    assert c["items"] == [{"col": "B", "value": "MA", "mode": "text"}, {"col": "F", "value": 10}]


def test_label_mismatch_writes_nothing(w):
    assert w.main(["--sheet", "i9+m5x2", "--row", "45", "--label", "10.4", "--src", "1i9",
                   "B=MA"]) == 1
    assert w._calls == []


def test_same_label_tolerates_float_noise(w):
    assert w.same_label("10.299999999999", "10.3")
    assert not w.same_label("10.2", "10.3")


def test_date_write_with_merge_check(w, monkeypatch):
    monkeypatch.setattr(w, "merge_top", lambda sheet, col, row: 295)
    assert w.main(["--sheet", "0s897", "--date", "2026-10-21", "--merge-col", "Z",
                   "--src", "1s897", "Z=340"]) == 0
    (c,) = w._calls
    assert c["row"] == 295 and c["date"] == "10/21/26"


def test_merge_mismatch_writes_nothing(w, monkeypatch):
    monkeypatch.setattr(w, "merge_top", lambda sheet, col, row: 294)
    assert w.main(["--sheet", "0s897", "--date", "2026-10-21", "--merge-col", "Z",
                   "--src", "1s897", "Z=340"]) == 1
    assert w._calls == []


def test_chunks_and_refuses_fallback_for_formula_like_prose(w):
    cells = ["B=a", "D=b", "E=c", "F=1", "G==oops"]
    assert w.main(["--sheet", "i9+m5x2", "--row", "44", "--src", "x", *cells]) == 0
    assert [len(c["items"]) for c in w._calls] == [4, 1]
    assert all(c["fallback"] is False for c in w._calls)


def test_excel_busy_retries_then_writes(w, monkeypatch):
    resp = iter([{"ok": False, "error": "excel_error", "detail": "busy"}, {"ok": True, "row": 302}])
    monkeypatch.setattr(w.excel, "lookup", lambda sheet, key: next(resp))
    monkeypatch.setattr(w, "merge_top", lambda sheet, col, row: row)
    assert w.main(["--sheet", "0s897", "--date", "2026-10-28", "--merge-col", "Z",
                   "--src", "1s897", "Z=460"]) == 0
    assert w._calls[0]["row"] == 302


def test_excel_busy_twice_is_not_reported_as_missing(w, monkeypatch, capsys):
    monkeypatch.setattr(w.excel, "lookup",
                        lambda sheet, key: {"ok": False, "error": "excel_error", "detail": "busy"})
    assert w.main(["--sheet", "0s897", "--date", "2026-10-28", "--src", "1s897", "Z=460"]) == 1
    err = capsys.readouterr().err
    assert "Excel busy" in err and "not found" not in err and w._calls == []


def test_genuine_missing_date_still_says_not_found(w, monkeypatch, capsys):
    monkeypatch.setattr(w.excel, "lookup",
                        lambda sheet, key: {"ok": False, "error": "date_not_found"})
    assert w.main(["--sheet", "0s897", "--date", "2027-03-01", "--src", "1s897", "Z=1"]) == 1
    assert "not found in 0s897" in capsys.readouterr().err


# --- 2026-12-12: the merge probe reads the v14 export's layout, not Excel -------

def _xlsx(tmp_path):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "0s897"
    ws.merge_cells("Z295:Z301")
    ws.merge_cells("Z302:Z307")                  # a 6-row week
    p = tmp_path / "v14.xlsx"
    wb.save(p)
    return p


def test_merge_top_reads_the_export_layout(w, tmp_path):
    p = _xlsx(tmp_path)
    assert w.merge_top("0s897", "Z", 295, p) == 295
    assert w.merge_top("0s897", "Z", 301, p) == 295
    assert w.merge_top("0s897", "Z", 303, p) == 302
    assert w.merge_top("0s897", "Z", 400, p) == 400            # not merged: its own top
    assert w.merge_top("0s897", "Y", 300, p) == 300


def test_merge_top_missing_export_or_sheet_is_an_error(w, tmp_path):
    with pytest.raises(RuntimeError, match="no nope.xlsx"):
        w.merge_top("0s897", "Z", 295, tmp_path / "nope.xlsx")
    with pytest.raises(RuntimeError, match="no sheet"):
        w.merge_top("hcbi", "Z", 295, _xlsx(tmp_path))


# --- 2026-12-29: off Ix the probe reads Ix's export, never the local OneDrive mirror ---

def test_export_path_off_ix_fetches_from_ix_and_never_reads_the_local_mirror(w, tmp_path, monkeypatch):
    src = _xlsx(tmp_path)
    local = tmp_path / "local-mirror.xlsx"
    local.write_text("stale")                                  # would break openpyxl if it were read
    monkeypatch.setattr(w, "V14_EXPORT", local)
    monkeypatch.setattr(w.socket, "gethostname", lambda: "Straylight-Refit.local")
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        Path(cmd[-1]).write_bytes(src.read_bytes())
        return w.subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(w.subprocess, "run", fake_run)
    assert w.merge_top("0s897", "Z", 301) == 295
    assert seen and seen[0][0] == "scp" and seen[0][-2] == "ix:" + w.IX_EXPORT
    assert Path(seen[0][-1]) != local


def test_export_path_fetch_failure_is_an_error_not_a_local_read(w, tmp_path, monkeypatch):
    local = _xlsx(tmp_path)                                    # a readable local copy exists
    monkeypatch.setattr(w, "V14_EXPORT", local)
    monkeypatch.setattr(w.socket, "gethostname", lambda: "Straylight-Refit.local")
    monkeypatch.setattr(w.subprocess, "run",
                        lambda cmd, **kw: w.subprocess.CompletedProcess(cmd, 1, "", "ssh: connect to host ix: timed out"))
    with pytest.raises(RuntimeError, match="could not fetch .* from ix"):
        w.merge_top("0s897", "Z", 301)


def test_export_path_on_ix_is_its_own_file(w, monkeypatch):
    monkeypatch.setattr(w.socket, "gethostname", lambda: "ix.local")
    monkeypatch.setattr(w.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no fetch on Ix")))
    assert w.export_path() == w.V14_EXPORT


def test_no_applescript_left(w):
    src = Path(w.__file__).read_text()
    # "subprocess" was banned here as a stand-in for osascript until 2026-12-29,
    # when the off-Ix probe began fetching Ix's export with scp (its one use).
    assert "Microsoft Excel" not in src and "IX_OSA" not in src
    assert src.count("subprocess.") == 2 and 'subprocess.run(["scp"' in src   # run, SubprocessError, nothing else
