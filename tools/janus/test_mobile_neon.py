"""JM (new-notes 2026-12-11, cut off): "Janis iOS needs to show the rest of the
neon views with a" -- the TUI's Neon tabs on the phone. /api/neon hands over
the TUI's own layout (tools/tg/neon_tabs) as lines of [style, text, cells]
runs for the asking width: no tab strip or terminal hint, the pinned header as
its own block, today's line named, "+" in a sheet name surviving the query
string."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tg"))

import neon_grid as ng  # noqa: E402
import neon_mobile as nm  # noqa: E402
import neon_tabs as nt  # noqa: E402

from test_mobile import jm  # noqa: E402,F401


def _sheet(name="wk", nrows=60, ncols=12, today=50, tab="#123456"):
    styles = [[None, None, 0, "r"], ["#ff0000", "#ffffff", 1, "r"], [None, None, 0, "l"]]
    rows = [[["H%d" % c, 2] for c in range(ncols)]]
    for r in range(1, nrows):
        rows.append([["w%d" % r if c == 0 else "d%d" % r if c == 1 else str(r * 100 + c), 1 if c == 3 else 0]
                     for c in range(ncols)])
    return {"name": name, "tab": tab, "header_rows": 1, "frozen_cols": 2, "today_row": today,
            "cols": [chr(65 + c) for c in range(ncols)], "row_nums": list(range(1, nrows + 1)),
            "widths": [5, 6] + [5] * (ncols - 2), "styles": styles, "rows": rows, "skipped_rules": 0}


def _tabs(tmp_path, sheets=None):
    grid = tmp_path / "grid.json"
    grid.write_text(json.dumps({"version": ng.VERSION, "hash": "h1", "built": 1, "src_mtime": 1,
                                "sheets": sheets or [_sheet(), _sheet("i9+m5x2", today=None, tab=None),
                                                     _sheet("hcbi", nrows=5, today=None)]}))
    return nm.make_tabs(grid_file=grid, src=tmp_path / "neon.xlsx")


def _text(line):
    return "".join(f[1] for f in line)


def test_payload_is_the_tui_layout_without_its_chrome(tmp_path):
    d = nm.payload("wk", 80, t=_tabs(tmp_path))
    assert d["ok"] and d["tab"] == "wk" and d["pages"] == 1
    assert [t["name"] for t in d["tabs"]] == ["wk", "i9+m5x2", "hcbi"]
    assert d["tabs"][0]["color"] == "#123456" and d["tabs"][2]["label"] == "hcb"   # the strip's own label
    assert [_text(l).split() for l in d["head"]] == [["H%d" % c for c in range(12)]]   # pinned header, apart
    body = [_text(l) for l in d["lines"]]
    assert not any("janus" in l for l in body)              # the TUI's tab strip is gone
    assert body[-1].strip()                                 # and the padding under the last row
    assert body[d["today_line"]].lstrip().startswith("w50")
    assert "^T" not in d["status"] and "⎋" not in d["status"]
    assert all(sum(f[2] for f in l) <= 80 for l in d["head"] + d["lines"])
    assert d["lines"][d["today_line"]][0][0] < len(d["styles"])
    assert "background:#c3fc0d" in " ".join(d["styles"])    # today's date cell keeps its lime fill


def test_a_narrow_phone_wraps_and_pages_like_the_tui(tmp_path):
    t = _tabs(tmp_path, [_sheet(ncols=40)])
    d = nm.payload("wk", 31, t=t)
    assert d["pages"] > 1 and d["page"] == 0 and len(d["head"]) == nt.WRAP_LINES
    assert nm.payload("wk", 31, page=1, t=t)["page"] == 1
    assert nm.payload("wk", 31, page=99, t=t)["page"] == d["pages"] - 1     # clamped, not an error
    assert nm.payload("wk", "junk", page="x", t=t)["cols"] == 58


def test_tab_names_survive_the_query_string(tmp_path):
    t = _tabs(tmp_path)
    assert nm.payload("i9 m5x2", 60, t=t)["tab"] == "i9+m5x2"   # an unescaped "+" reaches Flask as a space
    assert nm.payload("hcb", 60, t=t)["tab"] == "hcbi"          # the strip label
    assert nm.payload("", 60, t=t)["tab"] == "wk"               # nothing asked: the first sheet
    assert nm.payload("nope", 60, t=t)["tab"] == "wk"
    assert nm.payload("i9+m5x2", 60, t=t)["today_line"] is None  # a sheet with no today row opens at the top


def test_requests_do_not_leak_tab_or_scroll_into_each_other(tmp_path):
    t = _tabs(tmp_path, [_sheet(ncols=40), _sheet("other", ncols=40)])
    a = nm.payload("wk", 31, page=1, t=t)
    nm.payload("other", 31, t=t)
    assert nm.payload("wk", 31, page=1, t=t) == a
    assert not (tmp_path / "tab.json").exists() and not nm.STATE_FILE.with_suffix(".tmp").exists()


def test_no_snapshot_says_so(tmp_path):
    t = nm.make_tabs(grid_file=tmp_path / "none.json", src=tmp_path / "neon.xlsx")
    d = nm.payload("0n", 60, t=t)
    assert d["ok"] and d["tab"] is None and d["lines"] == [] and "snapshot" in d["status"]


def test_wide_glyphs_get_two_cells_each():
    assert nm._runs("ab分分c") == [("ab", 2), ("分分", 4), ("c", 1)]
    lines, styles = nm.to_lines([("bold bg:#112233 #ffffff", "分1"), ("", "\n"), ("#bcbcbc", "x")])
    assert lines == [[[0, "分", 2], [0, "1", 1]], [[1, "x", 1]]]
    assert [nm.css(s) for s in styles] == ["color:#ffffff;background:#112233;font-weight:700", "color:#bcbcbc"]


def test_a_stale_snapshot_is_rebuilt_into_a_private_file_then_swapped_in(tmp_path, monkeypatch):
    """The TUI on Ix builds the same snapshot through `<out>.tmp`; the phone's
    build must not share that name."""
    t = _tabs(tmp_path)
    (tmp_path / "neon.xlsx").write_text("x")
    assert nm._stale(t)                                     # workbook saved after src_mtime 1
    seen = {}

    def run(cmd, **kw):
        out = Path(cmd[cmd.index("--out") + 1])
        seen["out"] = out
        snap = json.loads((tmp_path / "grid.json").read_text())
        snap.update(hash="h2", src_mtime=int((tmp_path / "neon.xlsx").stat().st_mtime) + 1,
                    sheets=[_sheet("fresh")])
        out.write_text(json.dumps(snap))
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setitem(nm._BUILD, "running", True)
    nm._build(t, run=run)
    assert seen["out"] != tmp_path / "grid.json" and seen["out"].parent == tmp_path
    assert not seen["out"].exists()                         # moved over the shared file
    assert [s["name"] for s in t.sheets()] == ["fresh"] and not nm._stale(t)
    assert nm._BUILD["running"] is False and nm._BUILD["error"] == ""


def test_routes(jm, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(nm, "_TABS", _tabs(tmp_path))
    c = jm.app.test_client()
    d = c.get("/api/neon?tab=i9%2Bm5x2&cols=60").get_json()
    assert d["ok"] and d["tab"] == "i9+m5x2" and d["cols"] == 60
    assert [t["label"] for t in c.get("/api/neon/tabs").get_json()["tabs"]] == ["wk", "i9+m5x2", "hcb"]
    page = c.get("/neon?tab=wk&embed=1")
    assert page.status_code == 200 and b"/api/neon?tab=" in page.data and b"position:sticky" in page.data


def test_a_build_launchd_may_not_do_goes_through_sshd(tmp_path, monkeypatch):
    """2026-12-12: the LaunchAgent's python got PermissionError opening the
    workbook in OneDrive (TCC); the build retries as `ssh localhost ...`."""
    t = _tabs(tmp_path)
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[0] != "ssh":
            return type("R", (), {"returncode": 1, "stdout": "",
                                  "stderr": "PermissionError: [Errno 1] Operation not permitted: 'x'"})()
        snap = json.loads((tmp_path / "grid.json").read_text())
        snap.update(hash="h3", sheets=[_sheet("viassh")])
        (tmp_path / "grid.mobile-build.json").write_text(json.dumps(snap))
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    nm._build(t, run=run)
    assert [c[0] == "ssh" for c in calls] == [False, True]
    assert calls[1][-2] == "localhost" and "neon_grid.py build --src" in calls[1][-1]
    assert [s["name"] for s in t.sheets()] == ["viassh"] and nm._BUILD["error"] == ""
