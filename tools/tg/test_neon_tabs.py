"""Neon tabs in janus (2026-11-21): tab state, scrolling, the rendered grid,
and the janus key bindings that drive them. No tty, no Excel."""
import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import neon_grid as ng  # noqa: E402
import neon_tabs as nt  # noqa: E402


def _sheet(name="0分", nrows=60, ncols=12, today=50, tab="#123456"):
    styles = [[None, None, 0, "r"], ["#ff0000", "#ffffff", 1, "r"], [None, None, 0, "l"]]
    rows = [[["H%d" % c, 2] for c in range(ncols)]]
    for r in range(1, nrows):
        rows.append([["w%d" % r if c == 0 else "d%d" % r if c == 1 else str(r * 100 + c), 1 if c == 3 else 0]
                     for c in range(ncols)])
    rows[10][0] = ["11.1", 2]
    for r in range(11, 17):
        rows[r][0] = ["", 2, r - 10]                       # vertical merge under row 10
    return {"name": name, "tab": tab, "header_rows": 1, "frozen_cols": 2, "today_row": today,
            "cols": [chr(65 + c) for c in range(ncols)], "row_nums": list(range(1, nrows + 1)),
            "widths": [5, 6] + [5] * (ncols - 2), "styles": styles, "rows": rows, "skipped_rules": 0}


def _tabs(tmp_path, sheets=None):
    grid = tmp_path / "grid.json"
    grid.write_text(json.dumps({"version": ng.VERSION, "hash": "h1", "built": 1, "src_mtime": 1,
                                "sheets": sheets or [_sheet(), _sheet("0n", today=None, tab=None)]}))
    return nt.Tabs(state_file=tmp_path / "tab.json", grid_file=grid, src=tmp_path / "neon.xlsx")


def _text(frags):
    return "".join(f[1] for f in frags)


def test_tabs_cycle_and_persist(tmp_path):
    t = _tabs(tmp_path)
    assert t.names() == ["janus", "0分", "0n"] and t.tab == 0
    t.next(); t.next()
    assert t.sheet()["name"] == "0n"
    t.next()
    assert t.tab == 0                                       # wraps back to the timeline
    t.select(1)
    t.move(drow=-5, dcol=2, body_h=20)
    again = nt.Tabs(state_file=tmp_path / "tab.json", grid_file=tmp_path / "grid.json")
    assert again.tab == 1 and again.scroll["0分"] == t.scroll["0分"]   # survives a janus self-restart
    again.select(99)
    assert again.tab == 0


def test_sheet_opens_on_today_and_clamps(tmp_path):
    """JM 2026-12-03: "show the current day about 14 rows from the bottom (and
    that's how it should look for hcbi, and 0分"."""
    assert [nt.from_bottom(n) for n in ("0n", "hcbi", "0分", "1n")] == [14, 14, 14, nt.TODAY_FROM_BOTTOM]
    assert nt.from_bottom("0分", 6) == 4                     # a short pane keeps the days before today in view
    t = _tabs(tmp_path, [_sheet(nrows=80)])
    t.select(1)
    lines = _text(t.render(80, 24)).split("\n")             # wide enough for one line per row
    assert len(lines) == 24                                 # exactly fills the pane
    body = lines[2:-1]
    assert body[-1 - nt.from_bottom("0分")].lstrip().startswith("w50")   # today sits a few rows above the bottom
    t.move(drow=999, body_h=t.body_height(24))
    assert "w79" in _text(t.render(80, 24))
    t.move(drow=-9999, body_h=t.body_height(24))
    assert _text(t.render(80, 24)).split("\n")[2].lstrip().startswith("w1")
    t.home(t.body_height(24))
    assert _text(t.render(80, 24)).split("\n")[2:-1][-1 - nt.from_bottom("0分")].lstrip().startswith("w50")


def test_a_wide_sheet_wraps_instead_of_scrolling_sideways(tmp_path):
    """JM 2026-11-25: "2-3 lines (so I get the full horizontal width) per day.
    That way I don't have to h-scroll, which I'll almost never do"."""
    t = _tabs(tmp_path)
    t.select(1)
    lines = _text(t.render(31, 13)).split("\n")
    assert len(lines) == 13
    assert lines[1].split() == ["H0", "H1", "H2", "H3", "H4", "H5"]     # 5+6 frozen, four 5-wide columns
    assert lines[2].split() == ["H6", "H7", "H8", "H9"]     # the rest, hanging under the frozen columns
    assert lines[3].split() == ["H10", "H11"]
    assert t.body_height(13, 31) == 2                       # (13 - strip - status - 3 header lines) // 3
    first, second = lines[4].split(), lines[5].split()
    assert first[0].startswith("w") and len(first) == 6 and len(second) == 4
    assert int(second[0]) == int(first[-1]) + 1             # one row, continued
    assert "C–L" in lines[-1] and "→" not in lines[-1]     # everything is on screen: no pages


def test_columns_past_three_lines_are_a_second_page(tmp_path):
    t = _tabs(tmp_path)
    t.select(1)
    lines = _text(t.render(20, 20)).split("\n")
    assert [ln.split() for ln in lines[1:4]] == [["H0", "H1", "H2"], ["H3", "H4", "H5", "H6"], ["H7", "H8", "H9", "H10"]]
    assert "1/2→" in lines[-1]
    rows = t.body_height(20, 20)
    t.move(dcol=1, body_h=rows)
    lines = _text(t.render(20, 20)).split("\n")
    assert [ln.split() for ln in lines[1:4]] == [["H0", "H1", "H11"], [], []]
    assert t.body_height(20, 20) == rows                    # the short last page keeps three lines per row
    assert "L–L" in lines[-1] and "←2/2" in lines[-1]
    t.move(dcol=99, body_h=rows)
    assert t.scroll["0分"][1] == 1                           # clamped to the last page, not to a column
    t.home(rows)
    assert t.scroll["0分"][1] == 0


def test_today_date_cell_is_highlighted_and_wrapped_rows_striped(tmp_path):
    """JM 2026-11-25: "0分 can we highlight today in the date column? That way I can find it"."""
    t = _tabs(tmp_path)
    t.select(1)
    frags = t.render(80, 24)
    marked = [f for f in frags if f[0] == nt.TODAY_STYLE]
    assert [f[1].strip() for f in marked] == ["d50"]        # the last frozen column of today's row, nothing else
    assert not any(nt.ZEBRA_BG in f[0] for f in frags)      # one line per row: no stripes needed
    t.home(t.body_height(24, 31))                           # fewer rows fit now: back to today
    frags = t.render(31, 24)
    assert [f[1].strip() for f in frags if f[0] == nt.TODAY_STYLE] == ["d50"]
    striped = [f for f in frags if nt.ZEBRA_BG in f[0]]
    assert striped and ("bg:#ff0000 #ffffff bold", " 4903") in frags     # a filled cell keeps its own colour
    t2 = _tabs(tmp_path, [_sheet("0n", today=None)])
    t2.select(1)
    assert not [f for f in t2.render(80, 24) if f[0] == nt.TODAY_STYLE]


def test_cell_styles_and_merge_label(tmp_path):
    t = _tabs(tmp_path)
    t.select(1)
    t.scroll["0分"] = [12, 0]                                # top of the merge (row 10) is off-screen
    frags = t.render(80, 12)
    assert ("bg:#ff0000 #ffffff bold", " 1303") in frags    # coloured cell, right-aligned in 5 chars
    first_body = _text(frags).split("\n")[2]
    assert first_body.startswith(" 11.1")                   # the merged week label shows on the first visible row
    assert _text(frags).split("\n")[3].startswith("     ")


def _hcbi(today=6):
    cols = ["A", "B", "C"] + list(nt.HCBI_DOZEN) + ["P", "U", "W", "X", "Y", "AK", "AL", "AM", "AZ", "BA", "BB"]
    styles = [[None, None, 0, "r"], ["#660200", "#ffffff", 0, "r"], ["#ffc7ce", "#000000", 0, "l"],
              ["#f13df5", "#000000", 0, "r"]]
    head = {"AK": "卯", "AZ": "申"}
    rows = [[[head.get(c, c), 0] for c in cols]]
    for r in range(1, 9):
        rows.append([["", 0], ["11/%d" % (18 + r), 0], [("M", "T", "W", "Th", "F", "S", "S", "M")[r - 1], 0]]
                    + [["", 0] for _ in cols[3:]])
    def put(r, **kw):
        for col, v in kw.items():
            rows[r][cols.index(col)] = list(v) if isinstance(v, tuple) else [v, 0]
    put(3, E="9", Y="500")                                  # last week: outside the panel
    put(4, E=("3", 1), F="1", G="0.5", J="12", P="120", U=("1,810", 3), W="60", Y="45", AK="mocha", AL="390", AM="12")
    put(5, E=("7", 2), F="2", P="130", U=("1,500", 3), W="-60", Y="0", AK="skyr, berries", AL="200", AM="20",
        AZ="面条 and a very long dinner name", BA="900", BB="40")
    put(6, E="", F="1", G="1", P="60", U=("900", 3), Y="64")
    put(7, B="Q4", Y="928")
    put(8, X="-1,334")
    return {"name": "hcbi", "tab": None, "header_rows": 1, "frozen_cols": 2, "today_row": today,
            "cols": cols, "row_nums": [1, 325, 326, 327, 328, 329, 330, 380, 388],
            "widths": [5, 6, 3] + [1] * 11 + [4] * (len(cols) - 14), "styles": styles, "rows": rows,
            "skipped_rules": 0}


def test_hcbi_opens_with_the_current_week_above_the_log(tmp_path):
    """JM 2026-11-26: the hcb / hcbp sums on top, a blank line, a headerless
    Daily Dozen block (date, weekday, the sheet's fills) with protein, kcal
    and caf, padded to line up with the totals; the last eight days are shown
    but the sums are the hcb week's, Thursday on, coloured only when on pace
    for the days so far; under them the week's targets; then the same days'
    meals behind their block glyph. The full log below keeps one line a day."""
    t = _tabs(tmp_path, [_hcbi()])
    t.select(1)
    frags = t.render(70, 40)
    lines = _text(frags).split("\n")
    assert len(lines) == 40 and all(ng.cwidth(ln) <= 70 for ln in lines)
    assert lines[1] == " hcb:io -1334 · hcbp Q4 +928"       # no 周 week label on the sheet: no "week"
    assert lines[2] == ""
    assert [ln[:9] for ln in lines[3:6]] == ["11/22 K  ", "11/23 F  ", "11/24 S  "]   # the hcb week, from Thursday
    assert lines[3] == "11/22 K  " + "   3   1 0.5" + " " * 8 + "  12" + " " * 22 + "120  1810  60"
    assert lines[6] == "∑        " + "  10   4   2   0   0  12" + "   0" * 5 + "  310  4210   0"
    # Δ: over / under the pace for the 3 days so far (JM 2026-12-07: beans 10 - 9 = 1); grains has no target
    # caffeine's target is 0, so its Δ is the week's sum (JM 2026-12-14)
    assert lines[7] == "Δ        " + "   1   1  -8  -3  -6   6  -3      -3  -3  -6" + " -110 -1190   0"
    assert (nt.DATE_STYLE, "11/22 K  ") in frags and "11/21 W" not in "".join(lines[:9])   # last week is not shown
    assert (nt.TODAY_STYLE, "11/24 S  ") in frags
    assert ("bg:#660200 #ffffff", "   3") in frags          # the sheet's own fill
    assert ("bg:#f13df5 #000000", "  1810") in frags        # kcal coloured as the sheet colours it
    # three days in: beans 10 >= 9 wears its best day's fill; berries and vegetables are on pace in
    # columns the sheet left bare; protein 310 < 3 x 140 (target 140 from 2026-12-10), fruit 1.5 < 9 and
    # water 0 < 9 are plain; kcal 4210 is under 3 x 1800
    assert ("bg:#ffc7ce #000000 bold", "  10") in frags and (nt.HCBI_MET + " bold", "   4") in frags
    assert (nt.HCBI_MET + " bold", "  12") in frags and ("bold", "  310") in frags
    assert ("bold", "   2") in frags and ("bold", "   0") in frags
    assert ("bg:#f13df5 #000000 bold", "  4210") in frags
    # the Δ marks the misses (JM 2026-12-16: "highlight the ones that I've missed"): filled when
    # behind, bold when on pace or under the kcal ceiling
    assert ("bg:#ffc7ce #000000", "   1") not in frags and (nt.HCBI_MET, "   1") not in frags
    assert frags.count(("bold", "   1")) == 2 and ("bold", " -1190") in frags
    assert (nt.HCBI_MISSED, "  -8") in frags and (nt.HCBI_MISSED, " -110") in frags
    assert (nt.HCBI_GREY, "   0") in frags                  # grains: grey, whatever the sheet says
    assert lines[8] == ""
    assert lines[9] == "11/22 K  卯 mocha 390 12"
    assert lines[10] == "11/23 F  卯 skyr, berries 200 20"            # the second meal does not fit: next line,
    assert lines[11] == "         申 面条 and a very long dinner name 900 40"      # under the date gutter
    assert lines[12] == "11/24 S  ·" and lines[13] == ""
    assert lines[14].split()[0] == "A" and "BΣEFGHIJKLMNO" in lines[14]   # the log, a line a day; d reads Σ, 2 narrower
    assert len(nt._pages(_hcbi(), 60)[0]) == 1 and len(nt._pages(_hcbi(), 40)) > 1
    assert t.body_height(40, 70) == 40 - 2 - 13 - 1
    narrow = _text(t.render(30, 40)).split("\n")            # a meal wider than the pane keeps its numbers
    assert [ln for ln in narrow if "申" in ln][0].endswith(" 900 40") and all(ng.cwidth(ln) <= 30 for ln in narrow)
    tight = _text(t.render(70, 22)).split("\n")             # under HCBI_GRID_MIN log rows: one meal line a day
    assert len(tight) == 22 and not [ln for ln in tight if ln.startswith("         申")]
    short = _text(t.render(70, 14)).split("\n")
    assert len(short) == 14 and "hcbp Q4" not in "".join(short)      # a short pane keeps the grid
    assert nt._hcbi_window(_hcbi(today=4)) == ([1, 2, 3, 4], [1, 2, 3, 4])    # a Thursday closes the week before it
    assert nt._hcbi_window(_hcbi(today=5))[1] == [4, 5]              # and its own week shows from Friday
    assert nt._hcbi_window(_hcbi(today=3))[1] == [1, 2, 3]           # no Thursday in reach: what there is
    done = _hcbi()
    done["rows"][6][done["cols"].index("E")] = ["12", 1]    # beans 22 for 3 days: 13 ahead of pace
    assert ("bold", "  13") in [f for ln in nt.hcbi_panel(done, 70) for f in ln]    # ahead: the Δ is not filled
    done["rows"][6][done["cols"].index("E")] = ["", 0]
    done["rows"][5][done["cols"].index("E")] = ["0", 1]     # beans 3 for 3 days: 6 behind, in the column's fill
    assert ("bg:#660200 #ffffff", "  -6") in [f for ln in nt.hcbi_panel(done, 70) for f in ln]
    bare = _hcbi()
    bare["cols"], bare["rows"], bare["widths"] = bare["cols"][:5], [r[:5] for r in bare["rows"]], bare["widths"][:5]
    assert nt.hcbi_panel(bare, 60) == []                    # not the hcbi we know: no panel


def test_hcbi_thursday_shows_thursday_through_thursday_sums_last_k_to_w_and_shows_hcbp():
    """JM 2026-11-26 (a Thursday): "the sum row is off ... not just copy the
    Thursday ... Since this is Thursday, the numbers should be equal to target
    if they are going to show color. Also, can you show the hcbp column?", then
    "1hcb is the right frame. So it should show Thursday through Thursday (i.e.
    8 days)". A Thursday used to start its own week, so it summed itself alone
    and was coloured against one day's pace."""
    sh = _hcbi()
    cols, blank = sh["cols"], lambda: [["", 0] for _ in sh["cols"]]
    sh["rows"][7:7] = [blank(), blank()]                    # eight day rows, then Q4 and the X388 row
    sh["row_nums"][7:7] = [331, 332]
    for r, wd in enumerate(("Th", "F", "S", "S", "M", "T", "W", "Th"), 1):
        sh["rows"][r] = blank()
        sh["rows"][r][1], sh["rows"][r][2] = ["11/%d" % (18 + r), 0], [wd, 0]
    def put(r, **kw):
        for col, v in kw.items():
            sh["rows"][r][cols.index(col)] = list(v) if isinstance(v, tuple) else [v, 0]
    for r in range(1, 9):
        put(r, U=("1,800", 3))                              # kcal: at the ceiling all eight days
        if r < 8:
            put(r, E=("3", 1), Y=("45", 2))                 # beans and hcbp: exactly the week's target
        if r < 7:
            put(r, F="1", P="100")                          # berries 6 of 7 and protein 600 of 700: short
    put(8, G="3")                                           # today's fruit alone: one day's worth, not a week's
    sh["today_row"] = 8
    assert nt._hcbi_window(sh) == (list(range(1, 9)), list(range(1, 8)))   # today shown, last K-W summed
    frags = [f for ln in nt.hcbi_panel(sh, 80) for f in ln]
    lines = "".join(f[1] for f in frags).split("\n")
    assert lines[0] == " hcb:io -1334 · hcbp Q4 +928"
    assert lines[2] == "11/19 K     3   1" + " " * 38 + "100  1800    45"       # last Thursday: summed too
    assert lines[9] == "11/26 K             3" + " " * 39 + "1800      "
    assert lines[10] == "∑          21   6   0" + "   0" * 8 + "  600 12.6k 0 315"
    # Δ for the closed K-W week only (JM 2026-12-10): today's fruit and kcal are not in it
    assert lines[11] == "Δ           0  -1 -21  -7 -14 -14  -7      -7  -7 -14 -380     0     0"
    assert (nt.DATE_STYLE, "11/19 K  ") in frags and (nt.TODAY_STYLE, "11/26 K  ") in frags
    # met: the ∑ is filled, the Δ is not (it fills on a miss)
    assert ("bg:#660200 #ffffff bold", "  21") in frags and ("bg:#660200 #ffffff", "   0") not in frags  # beans
    assert ("bg:#ffc7ce #000000 bold", " 315") in frags and ("bg:#ffc7ce #000000", "   0") not in frags  # hcbp
    assert ("bg:#f13df5 #000000 bold", " 12.6k") in frags and ("bg:#f13df5 #000000", "     0") not in frags
    assert (nt.HCBI_MISSED, "  -1") in frags and (nt.HCBI_MISSED, " -21") in frags                      # berries, fruit
    # berries 6 of 7, protein 600 of 700 and a single day's fruit: on a Thursday short of the week is uncoloured
    assert ("bold", "   6") in frags and ("bold", "   0") in frags and ("bold", "  600") in frags
    assert not [f for f in frags if f[0].endswith("bold") and "bg:" in f[0] and f[1].strip() in ("6", "600")]
    put(8, U=("9,999", 3))                                  # today is not in the closed week's sum
    assert ("bg:#f13df5 #000000 bold", " 12.6k") in [f for ln in nt.hcbi_panel(sh, 80) for f in ln]
    put(7, U=("1,801", 3))                                  # one kcal over seven days' ceiling: plain
    assert ("bold", " 12.6k") in [f for ln in nt.hcbi_panel(sh, 80) for f in ln]
    assert (nt._big(13260), nt._big(9999), nt._big(1.5)) == ("13.3k", "9999", "1.5")
    narrow = "".join(f[1] for ln in nt.hcbi_panel(sh, 58) for f in ln).split("\n")
    assert narrow[10].endswith("  600")                     # too narrow: the last columns (kcal, caf, hcbp) drop
    assert not [ln for ln in lines if ln.startswith("2026")]        # no year block on the sheet: no year line


def test_hcbi_year_standing_sits_between_target_and_meals():
    """JM 2026-11-26: "can we also show the annual total targets below target
    but above the food area?" The sheet's year block splits the dozen across
    two rows; they are drawn as one line under `target`, in the sheet's fills."""
    sh = _hcbi()
    cols, blank = sh["cols"], lambda: [["", 0] for _ in sh["cols"]]
    sh["rows"] += [blank(), blank(), blank(), blank()]
    sh["row_nums"] += [384, 385, 386, 387]
    def put(r, **kw):
        for col, v in kw.items():
            sh["rows"][r][cols.index(col)] = list(v) if isinstance(v, tuple) else [v, 0]
    put(9, B="2026", E=("-305", 1), G="-730", K="0", O="0.5", X="-1,398")
    put(10, F="-8", L=("1,324", 2), N="20")
    put(11, B="2025", E="403")                              # last year's block: not this one
    lines = "".join(f[1] for ln in nt.hcbi_panel(sh, 90) for f in ln).split("\n")
    frags = [f for ln in nt.hcbi_panel(sh, 90) for f in ln]
    assert lines[6].startswith("Δ        ") and lines[8] == "" and lines[9].startswith("11/22 K  ")
    #                      bn   br   fr   cr  gr  vg  fx    g   nt  sp  wtr
    assert lines[5] == "∑        " + "   10   4    2   0   0  12   0    0   0   0   0" + "  310  4210   0 109"
    # ... then, past protein and kcal (no year figure), the year's caffeine: 60 - 60
    assert lines[7].rstrip() == "2026     " + " -305  -8 -730" + " " * 12 + "   0 1324      20 0.5" + " " * 11 + "   0"
    # the year row follows the Δ row (JM 2026-12-17: "if 0 or positive don't highlight"): behind is
    # filled as its Δ would be, at or ahead of target is plain bold; grains is grey (JM 2026-12-07)
    year_line = next(ln for ln in nt.hcbi_panel(sh, 90) if ln[0][1].startswith("2026"))
    styles = {t.strip(): st for st, t in year_line[1:] if t.strip()}
    # beans: the fill its Δ takes (the column's best day this week), not the year cell's own #660200
    assert styles["-305"] == "bg:#ffc7ce #000000" and "bg:" in styles["-8"] and "bg:" in styles["-730"]
    assert styles["0"] == styles["20"] == styles["0.5"] == "bold"
    assert (nt.HCBI_GREY, " 1324") in frags
    assert (nt._DIM, "2026     ") in frags and "-1398" not in lines[7]          # the dozen only: hcb is the top line's
    assert len(nt.hcbi_panel(sh, 90)) == len(nt.hcbi_panel(_hcbi(), 90)) + 1


def test_hcbi_targets_match_the_weekly_review():
    spec = importlib.util.spec_from_file_location("hcb1", HERE.parent / "1hcb" / "1hcb.py")
    hcb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hcb)
    assert list(nt.HCBI_DOZEN_TARGETS) == [g[2] for g in hcb.FOOD_GROUPS]
    extra = {m[0]: m[1:] for m in nt.HCBI_EXTRA}
    assert extra["P"] == (hcb.PROTEIN_TARGET, ">=") and extra["U"] == (hcb.CAL_CEILING, "<=")
    assert extra["Y"] == (hcb.HCBP_TARGET, ">=")


def test_a_split_part_reads_its_source_sheet(tmp_path):
    sh = _sheet("2n")                   # 1n itself renders as the weekly missing view
    sh["source"] = "1n+"
    sh["live"] = {"row": 50, "excel_row": 51, "cells": {"D": {"fmt": "0", "base": [None, None, False, None], "rules": []}}}
    t = _tabs(tmp_path, [sh])
    asked = []
    t.row_source = lambda name, row, cols: asked.append((name, row)) or ({"D": 77}, "10:00:00")
    assert t.refresh_live() is True
    assert asked == [("1n+", 51)] and "2n" in t.book_through
    t.select(1)
    assert t.names() == ["janus", "2n"] and "   77" in _text(t.render(80, 24))


def test_strip_marks_current_tab_and_scrolls(tmp_path):
    sheets = [_sheet("sheet%02d" % i, today=None, tab=None) for i in range(12)]
    t = _tabs(tmp_path, sheets)
    t.select(11)
    strip = _text(t.render(40, 10)).split("\n")[0]
    assert "sheet10" in strip and strip.startswith("‹") and len(strip) == 40
    t.select(1)
    frags = t.render(40, 10)
    assert frags[1][0].startswith("bold bg:") and frags[1][1] == " sheet00 "
    assert _text(frags).split("\n")[0].rstrip().endswith("›")


def test_wide_glyph_columns_keep_their_width(tmp_path):
    sh = _sheet()
    sh["rows"][0][2] = ["卯辰巳午", 2]                      # 8 cells wide in a 5-wide column
    t = _tabs(tmp_path, [sh])
    t.select(1)
    head = _text(t.render(40, 10)).split("\n")[1]
    assert ng.cwidth(head) <= 40 and "卯辰" in head and "卯辰巳" not in head


def test_needs_build_only_for_a_visible_stale_tab(tmp_path):
    t = _tabs(tmp_path)
    (tmp_path / "neon.xlsx").write_text("x")
    assert not t.needs_build(now=1000)                      # timeline showing, snapshot exists
    t.select(1)
    assert t.needs_build(now=1000)
    calls = []

    class R:
        returncode, stdout, stderr = 0, "written", ""
    t.build(run=lambda cmd, **kw: calls.append(cmd) or R())
    assert calls and calls[0][2] == "build" and not t.error
    assert not t.needs_build()                              # workbook unchanged since that build
    R.returncode, R.stderr = 1, "error: PermissionError: denied"
    t.built_src_mtime = 0
    t.last_build = 0
    t.build(run=lambda cmd, **kw: R())
    assert "PermissionError" in t.error
    assert "PermissionError" in _text(t.render(80, 10)).split("\n")[-1]   # said in the status line, not hidden


def test_no_snapshot_says_so(tmp_path):
    t = nt.Tabs(state_file=tmp_path / "tab.json", grid_file=tmp_path / "none.json", src=tmp_path / "neon.xlsx")
    assert t.names() == ["janus"] and t.needs_build(now=5) is False     # no workbook either: nothing to build
    (tmp_path / "neon.xlsx").write_text("x")
    assert t.needs_build(now=5) is True


# --- janus glue --------------------------------------------------------------

def _load_janus():
    spec = importlib.util.spec_from_file_location("janus_neon_tabs", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_neon_tabs"] = mod
    spec.loader.exec_module(mod)
    return mod


class _Event:
    def __init__(self, app):
        self.app = app


class _App:
    def invalidate(self):
        pass


def _binding(mod, *keys):
    want = tuple(keys)
    got = [b for b in mod.kb.bindings if tuple(getattr(k, "value", k) for k in b.keys) == want]
    assert got, want
    return got


def test_janus_tab_keys_and_render(tmp_path, monkeypatch):
    mod = _load_janus()
    assert mod.NEON.tab == 0 and mod.NEON.snap is None      # headless never picks up JM's open tab
    timeline = _text(mod.render_all())
    mod.NEON = _tabs(tmp_path)
    monkeypatch.setattr(mod, "_bg_fetch", lambda app, fn: None)
    ev = _Event(_App())
    mod.STATE.event_sel = ("x", 1)
    _binding(mod, "c-t")[0].handler(ev)
    assert mod.NEON.tab == 1 and mod.STATE.event_sel is None   # a hidden selection must not take ^X/⏎
    out = mod.render_all()
    assert out[0] == ("[SetCursorPosition]", "") and " 0分 " in _text(out) and _text(out) != timeline
    assert all(len(f) == 3 for f in out[1:])                # every fragment carries the wheel handler
    assert sum(1 for f in out if f[0] == "[SetCursorPosition]") == 1
    _binding(mod, "escape", "3")[0].handler(ev)             # ⌥3 = second sheet
    assert mod.NEON.sheet()["name"] == "0n"
    _binding(mod, "escape", "0")[0].handler(ev)             # no tenth tab: stays put
    assert mod.NEON.sheet()["name"] == "0n"
    esc = [b for b in _binding(mod, "escape") if b.filter()][0]
    esc.handler(ev)
    assert mod.NEON.tab == 0 and _text(mod.render_all()) == timeline


def test_janus_arrows_scroll_the_grid_not_the_selection(tmp_path, monkeypatch):
    mod = _load_janus()
    mod.NEON = _tabs(tmp_path, [_sheet(ncols=90)])           # wide enough for a second page of columns
    monkeypatch.setattr(mod, "_bg_fetch", lambda app, fn: None)
    ev = _Event(_App())
    live = lambda key: [b for b in _binding(mod, key) if b.filter()]
    assert len(live("down")) == 1 and len(live("c-i")) == 1  # timeline: selection keys
    mod.NEON.select(1)
    mod.render_all()
    assert live("c-i") == []                                # Tab no longer selects timeline rows
    down = live("down")
    assert len(down) == 1
    before = list(mod.NEON.scroll["0分"])
    down[0].handler(ev)
    live("up")[0].handler(ev)
    live("up")[0].handler(ev)
    live("right")[0].handler(ev)
    assert mod.NEON.scroll["0分"] == [before[0] - 1, 1]
    live("home")[0].handler(ev)
    assert mod.NEON.scroll["0分"] == before
    mod.input_buffer.text = "0900-0930 x"
    assert live("down") == []                               # typing: ↓ is the input line's own key again
    mod.input_buffer.reset()


def test_live_source_repaints_today_and_is_named(tmp_path):
    sh = _sheet()
    sh["live"] = {"row": 50, "cells": {"D": {"fmt": "#,##0", "base": [None, None, False, None],
                                             "rules": [[1, "greaterThan", [1000.0], "00ff00", None, None, False]]}}}
    t = _tabs(tmp_path, [sh])
    t.select(1)
    assert "5003" in _text(t.render(40, 24))
    feed = {"v": ({"D": 1236.14}, "18:29:53")}
    t.live_sources["0分"] = lambda: feed["v"]
    assert t.refresh_live() is True
    frags = t.render(58, 24)
    assert ("bg:#00ff00 #000000", "1,236") in frags
    status = _text(frags).split("\n")[-1]
    assert "today ledger 18:29" in status and "^T" not in status      # narrow pane: the key hint yields
    assert t.refresh_live() is False                        # nothing new: no repaint
    feed["v"] = (None, None)                                # ledger has no view (e.g. before 03:50)
    t.refresh_live()
    assert "ledger" not in _text(t.render(58, 24)).split("\n")[-1]
    t.live_sources["0分"] = lambda: 1 / 0                    # a failing source never breaks the tab
    assert t.refresh_live() is False


def test_janus_feeds_0fen_from_the_ledger(monkeypatch):
    mod = _load_janus()
    assert mod.NEON.live_sources["0分"] is mod._neon_ledger_today
    import neon.view as nview
    monkeypatch.setattr(nview, "day_view", lambda iso: {
        "total": 1236.143, "cols": {"P": 42.0, "Y": 70.0}, "blocks": {"卯": 3.0, "戌": 310.0},
        "through": "2026-11-21T18:29:53"})
    values, through = mod._neon_ledger_today()
    assert values == {"D": 1236.143, "P": 42.0, "Y": 70.0, "G": 3.0, "N": 310.0} and through == "18:29:53"
    monkeypatch.setattr(nview, "day_view", lambda iso: None)
    assert mod._neon_ledger_today() == (None, None)


def test_entering_a_tab_lands_on_today_again(tmp_path):
    t = _tabs(tmp_path, [_sheet(ncols=60)])
    t.select(1)
    t.render(58, 12)
    home = list(t.scroll["0分"])
    t.move(-5, 1, body_h=9)
    assert t.scroll["0分"] != home
    t.select(0)
    t.select(1)                                             # back in: today's row, same page of columns
    t.render(58, 12)
    assert t.scroll["0分"] == [home[0], 1]
    again = _tabs(tmp_path, [_sheet(ncols=60)])             # and the pending re-anchor survives a reload
    again.select(1)
    again.load()
    again.render(58, 12)
    assert again.scroll["0分"][0] == home[0]


def test_ledger_writes_since_the_save_repaint_today_on_other_tabs(tmp_path):
    """2026-11-22: only 0分 had a source fresher than the saved workbook. The
    other sheets take the cell writes journaled since the save, on their
    today row only, and never from a snapshot built for another day."""
    import datetime as dt
    recipe = {"fmt": "General", "base": [None, None, False, None], "rules": []}
    zero = _sheet("0分")
    zero["live"] = {"row": 50, "excel_row": 51, "cells": {"D": recipe}}
    other = _sheet("0n", tab=None)
    other["live"] = {"row": 50, "excel_row": 51, "cells": {"D": recipe, "E": recipe}}
    other["rows"][50][4] = ["", 0]
    t = _tabs(tmp_path, [zero, other])
    zero, other = t.sheets()
    t.live_sources["0分"] = lambda: (None, None)
    seen = []
    feed = {("0n", 51, "D"): (7.0, "2026-11-22T07:16:05"), ("0n", 51, "E"): (0.0, "2026-11-22T07:15:00"),
            ("0n", 40, "D"): (9.0, "2026-11-22T07:17:00"),         # another row: waits for the rebuild
            ("0分", 51, "D"): (1.0, "2026-11-22T07:18:00")}         # 0分 has its own source
    t.write_source = lambda since: seen.append(since) or feed
    assert t.refresh_live() is True and seen == [1 - nt.WRITE_MARGIN_S]
    assert other["rows"][50][3][0] == "7" and other["rows"][50][4][0] == "0"     # a written 0 is news here
    assert other["rows"][40][3][0] == "4003" and zero["rows"][50][3][0] == "5003"
    t.select(2)
    assert "ledger write 07:16" in _text(t.render(80, 24)).split("\n")[-1]
    assert t.refresh_live() is False                        # nothing new: no repaint
    t.write_source = lambda since: 1 / 0                    # a failing source never breaks the tab
    assert t.refresh_live() is True and "ledger write" not in _text(t.render(80, 24))
    # a snapshot built yesterday: its today row is yesterday's, so nothing is
    # painted on it and the tab asks for a rebuild though the workbook is unmoved
    t.write_source = lambda since: feed
    other["rows"][50][3] = ["5003", 0]
    t.snap["day"] = "2026-01-01"
    assert t.refresh_live() is False and other["rows"][50][3][0] == "5003"
    (tmp_path / "neon.xlsx").write_text("x")
    t.built_src_mtime = (tmp_path / "neon.xlsx").stat().st_mtime
    assert t.needs_build(now=1000)
    t.snap["day"] = dt.date.today().isoformat()
    assert not t.needs_build(now=1000) and t.refresh_live() is True


def test_janus_feeds_the_other_tabs_from_ledger_writes(monkeypatch):
    mod = _load_janus()
    assert mod.NEON.write_source is mod._neon_ledger_writes
    assert mod._neon_ledger_writes(0) == {}                 # pytest never reads the live ledger
    import neon.ledger as nledger
    monkeypatch.setenv("NEON_TEST_DB_OK", "1")
    got = []
    monkeypatch.setattr(nledger, "writes_since", lambda since: got.append(since) or {"k": 1})
    assert mod._neon_ledger_writes(1795360397) == {"k": 1}
    assert got == [mod.dt.datetime.fromtimestamp(1795360397).isoformat(timespec="seconds")]


def test_row_source_repaints_the_whole_live_row_and_stands_the_ledger_overlays_down(tmp_path):
    """2026-11-22: the Neon book supplies the live row, dependents included."""
    import neon_tabs
    t = neon_tabs.Tabs(state_file=tmp_path / "tab.json", grid_file=tmp_path / "grid.json")
    t.snap = {"day": None, "src_mtime": 0, "sheets": [{
        "name": "0分", "cols": ["B", "D", "P"], "widths": [5, 5, 5], "styles": [[None, None, 0, "r"]],
        "header_rows": 0, "frozen_cols": 1, "today_row": 0, "rows": [[["11.22", 0], ["13", 0], ["", 0]]],
        "live": {"row": 0, "excel_row": 324, "recolor": None,
                 "cells": {c: {"fmt": "General", "base": [None, None, 0, "r"], "rules": []} for c in ("D", "P")}}}]}
    asked = []
    t.write_source = lambda since: asked.append("writes") or {}
    t.live_sources["0分"] = lambda: asked.append("ledger") or ({"D": 1}, "x")
    t.row_source = lambda sheet, row, cols: ({"D": 30.0, "P": ""}, "08:04:25")
    assert t.refresh_live() is True
    row = t.snap["sheets"][0]["rows"][0]
    assert row[1][0] == "30" and row[2][0] == ""          # the total moved; a blank that was blank is left alone
    assert t.book_through == {"0分": "08:04:25"} and "ledger" not in asked
    t.row_source = lambda sheet, row, cols: (None, None)   # the book stops answering: the old sources return
    t.refresh_live()
    assert "0分" not in t.book_through and "ledger" in asked


# ── off Ix: the snapshot comes from Ix (2026-11-22, Straylight's stale OneDrive copy) ──

def _remote_snap(**kw):
    import neon_grid, time as _t
    sh = _sheet()
    sh["live"] = {"row": 50, "excel_row": 324, "cells": {}}
    snap = {"version": neon_grid.VERSION, "hash": "h", "built": 1, "src_mtime": int(_t.time()),
            "day": dt.date.today().isoformat(), "sheets": [sh], "host": "ix", "emitted": int(_t.time()),
            "book": {"0分": "08:12:05"}}
    snap.update(kw)
    return snap


class _Proc:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_remote_mode_fetches_from_ix_and_never_reads_the_local_workbook(tmp_path):
    import neon_tabs
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return _Proc(0, json.dumps(_remote_snap(), ensure_ascii=False))
    t = neon_tabs.Tabs(state_file=tmp_path / "tab.json", grid_file=tmp_path / "grid.json",
                       src=tmp_path / "no-such.xlsx", remote=True)
    t.write_source = lambda since: 1 / 0            # the local ledger overlays must stay out of it
    t.live_sources["0分"] = lambda: 1 / 0
    t.row_source = lambda *a: 1 / 0
    assert t.needs_build() is True                  # no snapshot yet, whatever the local file is
    t.build(run)
    assert calls and calls[0][0] == "ssh" and "ix" in calls[0] and calls[0][-1].endswith("neon_grid.py emit")
    assert t.error == "" and t.names() == ["janus", "0分"]
    assert t.book_through == {"0分": "08:12:05"} and not t.live_through
    t.select(1)
    status = _text(t.render(120, 24)).split("\n")[-1]
    assert " ix " in status and "book 08:12" in status and "stale" not in status
    assert t.needs_build() is False                 # just fetched
    t.last_build -= neon_tabs.REMOTE_EVERY_S + 1
    assert t.needs_build() is True                  # a Neon tab is showing: refetch on the timer
    t.select(0)
    assert t.needs_build() is False                 # timeline showing: no ssh traffic


def test_remote_fetch_failure_keeps_the_last_snapshot_and_says_so(tmp_path):
    import neon_tabs
    t = neon_tabs.Tabs(state_file=tmp_path / "tab.json", grid_file=tmp_path / "grid.json", remote=True)
    t.build(lambda cmd, **kw: _Proc(0, json.dumps(_remote_snap())))
    before = (tmp_path / "grid.json").read_text()
    t.build(lambda cmd, **kw: _Proc(255, "", "ssh: connect to host ix port 22: Operation timed out"))
    assert "timed out" in t.error and (tmp_path / "grid.json").read_text() == before and t.names() == ["janus", "0分"]
    t.build(lambda cmd, **kw: _Proc(0, json.dumps(_remote_snap(version=1))))
    assert "snapshot v1" in t.error and (tmp_path / "grid.json").read_text() == before
    t.build(lambda cmd, **kw: _Proc(0, "Last login: banner, not JSON"))
    assert t.error.startswith("ix: ") and (tmp_path / "grid.json").read_text() == before


def test_a_stale_workbook_save_shows_its_date(tmp_path):
    """The status line read 'saved 12:34' for a copy six weeks old."""
    import neon_tabs, time as _t
    old = _t.mktime((2026, 10, 12, 12, 34, 0, 0, 0, -1))
    t = _tabs(tmp_path, [_sheet()])
    t.snap["src_mtime"] = old
    t.select(1)
    status = _text(t.render(140, 24)).split("\n")[-1]
    assert "saved 10-12 12:34 ⚠ stale" in status


def test_local_mode_is_the_default_under_pytest_and_with_explicit_files(tmp_path, monkeypatch):
    import neon_tabs
    monkeypatch.setattr(neon_tabs, "on_ix", lambda: False)
    assert neon_tabs.Tabs(state_file=tmp_path / "t.json", grid_file=tmp_path / "g.json").remote is False
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    assert neon_tabs.Tabs(state_file=tmp_path / "t.json", grid_file=tmp_path / "g.json").remote is False
    monkeypatch.setenv("NEON_GRID_REMOTE", "1")
    assert neon_tabs.Tabs(state_file=tmp_path / "t.json", grid_file=tmp_path / "g.json").remote is True


def test_janus_header_marks_a_local_run(monkeypatch):
    """A janus that is not the one on Ix says so in its header (2026-11-22)."""
    mod = _load_janus()
    import socket
    monkeypatch.setattr(mod, "_LOCAL_TAG", None)
    monkeypatch.setattr(mod.neon_tabs, "on_ix", lambda: False)
    monkeypatch.setattr(socket, "gethostname", lambda: "Straylight-Refit.local")
    assert mod._local_tag() == " · LOCAL straylight-ref"
    assert "LOCAL straylight-ref" in "".join(f[1] for f in mod.render_header())
    monkeypatch.setattr(mod, "_LOCAL_TAG", None)
    monkeypatch.setattr(mod.neon_tabs, "on_ix", lambda: True)
    assert mod._local_tag() == "" and "LOCAL" not in "".join(f[1] for f in mod.render_header())


def test_continuation_lines_hang_under_the_date_columns(tmp_path):
    """JM 2026-11-25: "For 0n let's do 3 lines / day, but everything is
    indented after the first line so I can navigate", then "on 0s897 and hcbi
    etc also". The task lists (2n, 3n, 4n) stay flush left."""
    flush = _tabs(tmp_path, [_sheet("2n", ncols=14, today=None)])
    flush.select(1)
    assert _text(flush.render(31, 24)).split("\n")[2].split() == ["H6", "H7", "H8", "H9", "H10", "H11"]
    t = _tabs(tmp_path, [_sheet("0s897", ncols=14)])
    t.select(1)
    frags = t.render(31, 24)
    lines = _text(frags).split("\n")
    assert len(lines) == 24
    assert lines[1].split() == ["H0", "H1", "H2", "H3", "H4", "H5"]
    assert lines[2].startswith(" " * 11) and lines[2].split() == ["H6", "H7", "H8", "H9"]   # 31 - 11 = four columns
    assert lines[3].startswith(" " * 11) and lines[3].split() == ["H10", "H11", "H12", "H13"]
    body = lines[4:-1]
    days = [ln for ln in body if ln.strip() and not ln.startswith(" " * 11)]
    assert days and all(ln.lstrip().startswith("w") for ln in days)      # only a day's first line reaches the left edge
    assert len(days) == t.body_height(24, 31) == (24 - 2 - 3) // 3
    assert all(ng.cwidth(ln) <= 31 for ln in lines)


def test_frozen_date_columns_are_one_colour(tmp_path):
    """JM 2026-11-25: "keep the colors constant on the first two columns (i.e.
    with the dates) so I don't get a headache"."""
    sh = _sheet()
    for r in range(1, 60):
        sh["rows"][r][0][1] = sh["rows"][r][1][1] = r % 2  # Excel fills on alternate weeks / dates
    t = _tabs(tmp_path, [sh])
    t.select(1)
    for width in (80, 31):                                  # one line per row, and wrapped with stripes
        t.home(t.body_height(24, width))
        frags = t.render(width, 24)
        gutter = {f[0] for f in frags if f[1].strip()[:1] in ("w", "d") or f[1].strip() == "11.1"}
        assert gutter == {nt.DATE_STYLE, nt.TODAY_STYLE}
        assert ("bg:#ff0000 #ffffff bold", " 4903") in frags          # the data keeps its colours


def _fen_sheet():
    """0分's real shape: date, Σ, nine blocks, ten categories."""
    letters = ["B", "D"] + [chr(c) for c in range(ord("G"), ord("Y") + 1)]
    sh = _sheet("0分", ncols=len(letters))
    sh["cols"], sh["frozen_cols"] = letters, 1
    sh["widths"] = [5, 5] + [3] * (len(letters) - 2)
    for r in range(1, len(sh["rows"])):
        row = sh["rows"][r]
        row[1] = [str(900 + r % 90), 1]                     # Σ, filled
        for c in range(2, len(letters)):
            row[c] = [str(c), 0]
    return sh


def test_0fen_two_lines_blocks_then_categories_under_one_sum(tmp_path, monkeypatch):
    """JM 2026-11-29: "1: 分 / block 2: 分 / category, and then they are both
    indented past the 分 sum for the day, which will fill both lines with
    its color". (The layout a pane too narrow for one staggered line keeps.)"""
    monkeypatch.setattr(nt, "STAGGER", {})
    sh = _fen_sheet()
    t = _tabs(tmp_path, [sh])
    t.select(1)
    assert nt._pages(sh, 80) == [[[0, 1] + list(range(2, 11)), [1] + list(range(11, 21))]]
    frags = t.render(80, 24)
    lines = _text(frags).split("\n")
    assert "".join(lines[1].split()) == "".join("H%d" % c for c in range(11))
    assert lines[2].startswith(" " * 10) and "".join(lines[2].split()) == "".join("H%d" % c for c in range(11, 21))
    i = next(k for k, f in enumerate(frags) if f[0] == nt.TODAY_STYLE)
    assert frags[i + 1] == ("bg:#ff0000 #ffffff bold", "  950")
    rest = frags[i + 1:]
    cont = rest[rest.index(("", "\n")) + 1:]
    assert cont[0] == ("", " " * 5) and cont[1] == ("bg:#ff0000 #ffffff bold", " " * 5)   # Σ fill, no text
    assert cont[2][1].strip() == "11"
    assert t.body_height(24, 80) == (24 - 2 - 2) // 2


def test_0fen_narrow_pane_falls_back_without_blanking(tmp_path):
    sh = _fen_sheet()
    assert nt._grouped_pages(sh, 30, 3) is None
    t = _tabs(tmp_path, [sh])
    t.select(1)
    assert "950" in _text(t.render(30, 24))                # Σ keeps its text wherever greedy puts it


def _habits_sheet(today=5):
    """0n-shaped: A, day letter, date frozen; did-or-didn't habits a, b, c
    (N color between them is computed, not a habit); amount habits 问学 and
    其他人 (the last habit); then a sum column that is not one."""
    heads = ["mee", "日", "2026", "a", "b", "N color", "c", "xk20", "其他人", "∑x"]
    # styles: 0 plain, 1 a's done fill, 2 grey (a low amount), 3 an amount's colour
    styles = [[None, None, 0, "l"], ["#00e776", "#000000", 0, "r"], ["#d9d9d9", "#000000", 0, "r"],
              ["#ff6d00", "#000000", 0, "r"]]
    rows = [[[h, 0] for h in heads]] + [[["", 0] for _ in heads] for _ in range(3)]
    vals = {4: ["", "M", "11/23", "1", "0", "1910", "", "40", "", "9"],
            5: ["", "T", "11/24", "1", "1", "", "1", "5", "1", "9"],
            6: ["", "W", "11/25", "", "", "", "", "", "", ""]}
    for r in range(4, 7):
        rows.append([[v, 1 if c == 3 and v == "1" else 3 if c == 7 and v == "40" else 2 if c == 7 and v else 0]
                     for c, v in enumerate(vals[r])])
    return {"name": "0n", "tab": None, "header_rows": 4, "frozen_cols": 3, "today_row": today,
            "cols": [chr(65 + c) for c in range(len(heads))], "row_nums": list(range(1, 8)),
            "widths": [3] * len(heads), "styles": styles, "rows": rows, "skipped_rules": 0}


def test_0n_lists_the_habits_not_done(tmp_path):
    """JM 2026-11-30: "it's the ones I didn't do that are most important, so
    maybe just show a list of habits that weren't complete for that day", then
    amounts (hcmp, xk87) as numbers, each habit in its Neon fill, and "show
    today by default and about 2 weeks of open space after"."""
    sh = _habits_sheet()
    assert [sh["rows"][0][j][0] for j in nt.habit_cols(sh)] == ["a", "b", "c", "xk20", "其他人"]
    assert nt.missing(sh, 4) == ["b", "c"]            # 0 and blank both count as not done
    assert nt.missing(sh, 5) == []
    assert nt.habit_fill(sh, 3) == "bg:#00e776 #000000"      # a's done colour
    assert nt.habit_fill(sh, 4) == nt.MISSING_STYLE           # b never done: white
    t = _tabs(tmp_path, [sh])
    t.select(1)
    frags = t.render(60, 12)
    text = _text(frags)
    lines = text.split("\n")
    assert lines[1].split() == ["xk20"] and lines[2].split() == ["其他人"] and not lines[3].strip()   # staggered header
    assert lines[4].startswith("M 11/23")                       # the days before today lead up to it
    assert lines[5].startswith("T 11/24") and "all done" in lines[5]
    assert ("bg:#ff9100 #000000", " 5") in frags                # xk20 in its own orange, 2 wide
    assert "W 11/25" in text                                    # open days after today
    assert ("bg:#ff9100 #000000", "40") in frags and (nt.MISSING_STYLE, "b") in frags
    assert all(ng.cwidth(ln) <= 60 for ln in _text(frags).split("\n"))


def test_0n_ratings_numbers_and_second_line(tmp_path):
    """JM 2026-11-30: "CPAP should be a rating 0-3, and recorded every day,
    i444 is also a number (and can go to the second row", "hiit should be a
    number not a binary"; 问学 is dropped."""
    heads = ["mee", "日", "2026", "cpap", "i444", "a", "hiit", "问学", "xk20", "其他人"]
    styles = [[None, None, 0, "l"], ["#fb15ff", "#ffffff", 0, "r"]]
    rows = [[[h, 0] for h in heads]] + [[["", 0] for _ in heads] for _ in range(3)]
    rows.append([[v, 1 if c == 6 and v else 0] for c, v in enumerate(["", "M", "11/23", "0", "2", "", "15", "9", "", ""])])
    rows.append([[v, 0] for v in ["", "T", "11/24", "", "", "1", "", "", "", ""]])
    sh = {"name": "0n", "tab": None, "header_rows": 4, "frozen_cols": 3, "today_row": 5,
          "cols": [chr(65 + c) for c in range(len(heads))], "row_nums": list(range(1, 7)),
          "widths": [3] * len(heads), "styles": styles, "rows": rows, "skipped_rules": 0}
    binary, nums, second = nt._split(sh)
    assert [nt._name(sh, j) for j in binary] == ["a"]
    assert [nt._name(sh, j) for j in nums] == ["cpap", "i444", "hiit", "xk20", "其他人"]     # 问学 gone
    assert second == []
    assert nt.missing(sh, 4) == ["a"]                 # cpap 0 is a rating, not missing
    assert nt.missing(sh, 5) == ["cpap"]              # a blank rating is
    out = nt._missing_row(sh, 4, 80, 2)
    text = "".join(f[1] for f in out)
    first = text.split("\n")[0]
    assert first.split()[:2] == ["M", "11/23"]
    assert [f[1] for f in out[1:4]] == ["0", "2", "15"]            # cpap 0, i444 2, hiit 15: no whitespace between
    i = out.index(("bg:#fb15ff #ffffff", "15"))                     # hiit 15, flush after i444
    assert out[i - 1][1] == "2" and out[i + 1] == ("", " ")         # a blank xk20 stays black


def test_0n_number_columns_have_no_whitespace_and_xk87_its_own_oranges():
    """JM 2026-12-03: "tighten it? Don't need the blank space between", "for
    each of the xk87 fields, let's make it a different shade of orange", then
    "tighten it further. no whitespace, CPAP should be 1 char. no whitespace in
    the hcmp cats" and "for xk87 cats - if the val is 0 we can leave it as black"."""
    heads = ["mee", "日", "2026", "cpap", "hiit", "xk20", "xk22", "xk26", "xk88", "NVC", "o314", "冥想", "其他人"]
    styles = [[None, None, 0, "l"], ["#d9d9d9", "#000000", 0, "r"]]
    rows = [[[h, 0] for h in heads]] + [[["", 0] for _ in heads] for _ in range(3)]
    vals = ["", "M", "11/23", "0", "15", "5", "25", "", "67", "3", "20", "10", "5"]
    rows.append([[v, 1 if c >= 10 else 0] for c, v in enumerate(vals)])      # the hcmp cells: Neon's low-amount grey
    sh = {"name": "0n", "tab": None, "header_rows": 4, "frozen_cols": 3, "today_row": 4,
          "cols": [chr(65 + c) for c in range(len(heads))], "row_nums": list(range(1, 6)),
          "widths": [3] * len(heads), "styles": styles, "rows": rows, "skipped_rules": 0}
    nums = nt._split(sh)[1]
    names = {nt._name(sh, j): j for j in nums}
    assert [nt._amount_w(sh, j) for j in nums] == [1, 2, 1, 2, 1, 2, 1, 2, 2, 1]     # cpap 1 char; the widest value, no gap
    xk = ["xk20", "xk22", "xk26", "xk88", "NVC"]
    assert len({nt.XK_FILL[n] for n in xk}) == len(xk)                  # no two alike
    out = nt._missing_row(sh, 4, 80, 1)
    cells = out[1:1 + len(nums)]                                        # the number cells follow the date directly
    assert "".join(f[1] for f in cells) == "015525 67320105"           # nothing between the columns
    bg = lambda f: f[0].split()[0][3:] if f[0].startswith("bg:") else None
    assert [bg(f) for f in cells[2:7]] == [nt.XK_FILL["xk20"], nt.XK_FILL["xk22"], None,
                                           nt.XK_FILL["xk88"], nt.XK_FILL["NVC"]]
    assert cells[4] == ("", " ")                                        # xk26 blank: black, no 0
    # neutral neighbours differ by column parity: cpap (0) unfilled, hiit (1) tinted; the three greys alternate
    assert bg(cells[0]) is None and bg(cells[1]) == "#3a3a3a"
    assert [bg(f) for f in cells[7:]] == ["#a6a6a6", "#d9d9d9", "#a6a6a6"]
    assert all(bg(a) != bg(b) for a, b in zip(cells, cells[1:]))
    header = "".join(f[1] for f in nt._amount_header(sh, 80)).split("\n")
    edge = nt._lead_w(sh) + sum(nt._amount_w(sh, j) for j in nums[:nums.index(names["xk22"]) + 1])
    line = next(ln for ln in header if "xk22" in ln)
    assert ng.cwidth(line[:line.index("xk22") + 4]) == edge             # a name still ends at its column's right edge


def _long_0n(days=60, today=44):
    heads = ["mee", "日", "2026", "cpap", "charge", "notes", "xk20"]
    rows = [[[h, 0] for h in heads]] + [[["", 0] for _ in heads] for _ in range(3)]
    for d in range(days):
        rows.append([[v, 0] for v in ["", "T", "d%d" % d, "1", "1", "", ""]])      # notes open: one line a day
    return {"name": "0n", "tab": None, "header_rows": 4, "frozen_cols": 3, "today_row": today,
            "cols": [chr(65 + c) for c in range(len(heads))], "row_nums": list(range(1, len(rows) + 1)),
            "widths": [3] * len(heads), "styles": [[None, None, 0, "l"]], "rows": rows, "skipped_rules": 0}


def test_0n_opens_with_today_14_lines_from_the_bottom(tmp_path):
    """JM 2026-12-03: "Let's have it show the current day about 14 rows from the bottom"."""
    t = _tabs(tmp_path, [_long_0n()])
    t.select(1)
    body = _text(t.render(80, 40)).split("\n")[1 + nt.HEADER_LINES:-1]
    assert len(body) == 35
    assert body[-1 - 14].startswith("T d40")                # row 44 is day 40: today, 14 open days under it
    assert body[0].startswith("T d20") and body[-1].startswith("T d54")
    sh = t.sheet()
    for r in range(30, 45):
        sh["rows"][r][5][0] = "1"                           # days with nothing open still take a line
    t.home(t.body_height(40, 80))
    assert _text(t.render(80, 40)).split("\n")[1 + nt.HEADER_LINES:-1][-1 - 14].startswith("T d40")


def test_0n_lists_open_weekly_cards_on_the_day_they_were_due(tmp_path):
    """JM 2026-12-03: "can we add the 1n tasks that were due that day if they
    are not complete?" Chips after the daily ones, in the colour handed in;
    a day with one is not "all done"; days after today show none."""
    sh = _long_0n()
    for r in (43, 44):
        sh["rows"][r][5][0] = "1"                           # d39 and today: every daily habit done
    t = _tabs(tmp_path, [sh])
    t.select(1)
    t.day_chips = lambda: {"d39": [("1 hpm", "bg:#00aaff #000000")], "d40": [("1 hcmc", "bg:#aa00ff #ffffff")],
                           "d38": [("1s", "bg:#111111 #ffffff")], "d41": [("1 cal", "bg:#222222 #ffffff")]}
    frags = t.render(80, 40)
    line = lambda d: next(ln for ln in _text(frags).split("\n") if ln.startswith("T " + d))
    assert ("bg:#00aaff #000000", "1 hpm") in frags and ("bg:#aa00ff #ffffff", "1 hcmc") in frags
    assert line("d39").rstrip().endswith("1 hpm") and "all done" not in line("d39")
    assert line("d38").rstrip().endswith("nts1s")            # after the day's own open habits, flush: fills differ
    t.day_chips = lambda: {"d38": [("1s", "bg:#111111 #ffffff"), ("1x", "bg:#111111 #ffffff")]}
    assert next(ln for ln in _text(t.render(80, 40)).split("\n")
                if ln.startswith("T d38")).rstrip().endswith("1s 1x")   # same fill keeps a space
    t.day_chips = lambda: {"d39": [("1 hpm", "bg:#00aaff #000000")], "d40": [("1 hcmc", "bg:#aa00ff #ffffff")],
                           "d38": [("1s", "bg:#111111 #ffffff")], "d41": [("1 cal", "bg:#222222 #ffffff")]}
    frags = t.render(80, 40)
    assert "1 cal" not in _text(frags)                      # tomorrow: only its date
    t.day_chips = lambda: {}
    assert "all done" in next(ln for ln in _text(t.render(80, 40)).split("\n") if ln.startswith("T d39"))
    t.day_chips = lambda: 1 / 0                             # a broken lookup adds nothing
    assert "1 hpm" not in _text(t.render(80, 40))


def test_0n_today_leaves_out_delayed_habits():
    """JM 2026-12-03: "can we have the current day for janus ->0n mirror the
    way it shows on the main page, if a habit is delayed, then it doesn't show
    up on current day?" Yesterday still lists it; so does today once the delay ends."""
    heads = ["mee", "日", "2026", "cpap", "charge", "notes", "xk20"]
    rows = [[[h, 0] for h in heads]] + [[["", 0] for _ in heads] for _ in range(3)]
    rows.append([[v, 0] for v in ["", "W", "12/2", "", "", "", ""]])
    rows.append([[v, 0] for v in ["", "T", "12/3", "", "", "", ""]])
    sh = {"name": "0n", "tab": None, "header_rows": 4, "frozen_cols": 3, "today_row": 5,
          "cols": [chr(65 + c) for c in range(len(heads))], "row_nums": list(range(1, 7)),
          "widths": [3] * len(heads), "styles": [[None, None, 0, "l"]], "rows": rows, "skipped_rules": 0}
    t = nt.Tabs(state_file=Path("/nonexistent/tab.json"), grid_file=Path("/nonexistent/grid.json"))
    t.snap, t.tab = {"hash": "h", "sheets": [sh]}, 1
    assert nt.missing(sh, 5) == ["cpap", "charge", "notes"]
    delayed = {"charge", "cpap"}
    t.hide_today = lambda name: name in delayed
    text = lambda: "".join(f[1] for f in t.render(80, 12))
    first = text()
    assert nt.missing(sh, 5) == ["notes"]                   # a delayed rating is not asked for either
    assert nt.missing(sh, 4) == ["cpap", "charge", "notes"]         # yesterday is untouched
    today = next(ln for ln in first.split("\n") if "12/3" in ln)
    assert "nts" in today and "chg" not in today and "cp" not in today
    delayed.clear()                                         # the delay ends: same snapshot, new paint
    assert "chg" in next(ln for ln in text().split("\n") if "12/3" in ln)
    delayed.update({"charge", "cpap", "notes"})             # everything open is delayed: an empty
    assert "all done" not in next(ln for ln in text().split("\n") if "12/3" in ln)    # line, not "all done"
    t.hide_today = lambda name: 1 / 0                       # a broken lookup hides nothing
    assert "chg" in next(ln for ln in text().split("\n") if "12/3" in ln)


def test_0n_missing_habits_use_short_codes():
    """JM 2026-11-30: "like 2h rather than 2nd hci"."""
    heads = ["mee", "日", "2026", "2nd hci", "slack i9", "zz"]
    rows = [[[h, 0] for h in heads]] + [[["", 0] for _ in heads] for _ in range(3)]
    rows.append([[v, 0] for v in ["", "M", "11/23", "", "", ""]])
    sh = {"name": "0n", "tab": None, "header_rows": 4, "frozen_cols": 3, "today_row": 4,
          "cols": [chr(65 + c) for c in range(len(heads))], "row_nums": list(range(1, 6)),
          "widths": [3] * len(heads), "styles": [[None, None, 0, "l"]], "rows": rows, "skipped_rules": 0}
    text = "".join(f[1] for f in nt._missing_row(sh, 4, 80, 1))
    assert text.split() == ["M", "11/23", "2h", "sl9", "zz"]


def test_hcbi_shows_the_hcb_week_with_its_days_to_come():
    """JM 2026-11-30: "show the hcbp week, not last 7 days, so it should start
    at Thursday, and then show blanks for Tuesday and Wednesday upcoming (in
    the upper section)"."""
    sh = _hcbi()
    blank = lambda: [["", 0] for _ in sh["cols"]]
    sh["rows"][7:7] = [blank(), blank()]
    sh["row_nums"][7:7] = [331, 332]
    for r, wd in enumerate(("Th", "F", "S", "S", "M", "T", "W", "Th"), 1):
        sh["rows"][r] = blank()
        sh["rows"][r][1], sh["rows"][r][2] = ["11/%d" % (25 + r), 0], [wd, 0]
    sh["rows"][6][sh["cols"].index("E")] = ["9", 0]          # Tuesday already holds a (formula) value
    sh["today_row"] = 5                                     # Monday
    assert nt._hcbi_window(sh) == ([1, 2, 3, 4, 5, 6, 7], [1, 2, 3, 4, 5])
    lines = "".join(f[1] for ln in nt.hcbi_panel(sh, 80) for f in ln).split("\n")
    assert [ln.split()[:2] for ln in lines[2:9]] == [["11/26", "K"], ["11/27", "F"], ["11/28", "S"], ["11/29", "S"],
                                                     ["11/30", "M"], ["11/31", "T"], ["11/32", "W"]]
    assert lines[7].split() == ["11/31", "T"] and lines[8].split() == ["11/32", "W"]   # upcoming: blank, even with a value
    meals = lines[lines.index("", 10):]
    assert not [ln for ln in meals if "11/31" in ln or "11/32" in ln]       # the meals stop at today


def test_0fen_fits_one_line_with_staggered_titles(tmp_path):
    """JM 2026-11-30: "I'll bet if you stagger the titles in janus 0分 you can
    get it all to fit on one line". Wide pane: one line a day, each column as
    wide as its values, right-aligned; a narrow pane keeps the two-line groups."""
    cols = ["B", "D", "G", "H", "Y"]
    heads = ["5^0", "Σ", "卯", "辰", "社"]
    rows = [[[h, 0] for h in heads]]
    for r in range(1, 6):
        rows.append([["11.%02d" % r, 0], [str(r * 300), 0], ["198", 0], ["3", 0], ["-50", 0]])
    sh = {"name": "0分", "tab": None, "header_rows": 1, "frozen_cols": 1, "today_row": 4,
          "cols": cols, "row_nums": list(range(1, 7)), "widths": [5, 5, 3, 3, 3],
          "styles": [[None, None, 0, "c"]], "rows": rows, "skipped_rules": 0}
    narrow, header = nt._staggered(sh, 40)
    assert narrow["widths"] == [5, 5, 4, 2, 4] and narrow["styles"][0][3] == "r"
    assert nt._staggered(sh, 19)[0]["widths"] == [5, 4, 3, 1, 3]     # no room for gaps: the fills separate
    assert nt._staggered(sh, 15) is None                     # does not fit even so: the grouped layout
    t = _tabs(tmp_path, [sh])
    t.select(1)
    lines = _text(t.render(40, 10)).split("\n")
    assert lines[1].split() == ["卯", "社"] and lines[2].split() == ["Σ", "辰"]   # 卯 and 辰 would touch: two lines
    assert lines[3].startswith("11.02  600 198 3 -50")         # right-aligned, a gap before each value
    assert nt.stagger_lines(["ab", "cd"], [2, 2], 0, 20, 1) is None       # touching names: more lines
    assert nt.stagger_lines(["ab", "cd"], [2, 2], 0, 20, 2) == ["ab", "  cd"]


def test_hcbi_week_shows_the_days_net_between_weekday_and_beans():
    """JM 2026-12-01: "the net number of points that I got for the day ... to
    the left of daily beans, to the right of the DoW". Since 2026-12-07 it is
    the sheet's own column C ("-17 M": AA-86+hcbp, less the 45 hurdle once the
    day is over or has hcbp), so it agrees with the log ("why do points for
    today disagree?"); no sign, pink at 0 or above; days to come stay blank."""
    sh = _hcbi()
    c = sh["cols"].index("C")
    for r, txt in ((4, "31 Th"), (5, "-151 F"), (6, "-17 S")):
        sh["rows"][r][c] = [txt, 0]
    frags = [f for ln in nt.hcbi_panel(sh, 80) for f in ln]
    lines = "".join(f[1] for f in frags).split("\n")
    assert lines[2].startswith("11/22 K     31   3")
    assert lines[3].startswith("11/23 F   -151   7")
    assert lines[4].startswith("11/24 S    -17")            # today before any hcbp: no hurdle yet, as the sheet has it
    assert lines[5].startswith("∑               10")       # no net on the ∑ row
    assert (nt.HCBI_NET_FILL, "   31") in frags and ("bold", " -151") in frags
    assert lines[6].startswith("Δ        ")
    assert nt.hcbi_panel(_hcbi(), 80)[2][1][1].startswith("   3")   # C holds no net: no column


def _hcbi_kw(today=11, wk="wk +69"):
    """Two hcb weeks of day rows under a summary row: 12/3 (K) .. 12/16 (W), the
    sheet's Sun-Sat sums in A under their labels, merged down the week."""
    cols = ["A", "B", "C"] + list(nt.HCBI_DOZEN) + ["Y"]
    days = [("12/3", "-71 Th"), ("12/4", "+102 F"), ("12/5", "+9 S"), ("12/6", "+127 S"), ("12/7", "-97 M"),
            ("12/8", "-93 T"), ("12/9", "+45 W"), ("12/10", "-20 Th"), ("12/11", "-16 F"), ("12/12", "+104 S"),
            ("12/13", "0 S"), ("12/14", "0 M"), ("12/15", "0 T"), ("12/16", "0 W")]
    blank = lambda: [["", 0] for _ in cols[3:]]
    rows = [[[c, 0] for c in cols], [["Q -295", 0], ["", 0], [wk, 0]] + blank()]
    rows += [[["", 0], [d, 0], [net, 0]] + blank() for d, net in days]
    rows[5][0], rows[6][0], rows[7][0] = ["12.2", 0], ["+52", 0], ["", 0, 1]
    rows[12][0], rows[13][0] = ["12.3", 0], ["0", 0]
    return {"name": "hcbi", "tab": None, "header_rows": 1, "frozen_cols": 2, "today_row": today,
            "cols": cols, "row_nums": list(range(1, len(rows) + 1)), "widths": [5, 6, 6] + [3] * (len(cols) - 3),
            "styles": [[None, None, 0, "r"]], "rows": rows, "skipped_rules": 0}


def test_hcbi_week_sum_is_thursday_to_wednesday_on_the_wednesday():
    """JM 2026-12-12: "change the weekly sums to show on day W of the week, and
    represent the K-W sum, not the Su-Sa sum". The 周 column drops the sheet's
    Sun-Sat sum under each label and carries the K-W sum of the days' nets on
    the week's Wednesday; the panel's "week" is the same figure (JM 2026-12-07:
    "They should agree"), no sign, pink above 0, bold at or below. The week in
    progress reads the sheet's own "wk" cell; a Thursday reads the week it closed."""
    sh = _hcbi_kw()
    a, c = sh["cols"].index("A"), sh["cols"].index("C")
    w = sh["widths"][c]
    nt._tidy_hcbi({"sheets": [sh]})
    assert sh["rows"][0][c][0] == "Σ" and sh["widths"][c] == w - 2      # the log's d: Σ, two narrower
    assert [sh["rows"][r][a][0] for r in (5, 6, 12, 13)] == ["12.2", "", "12.3", ""]   # Sun-Sat sums gone, labels stay
    week = lambda r: nt._row(sh, r, [a], 80, 1)[:-1]
    assert week(8) == [("", "   "), (nt.HCBI_NET_FILL, "22")]            # 12/9 W: 12/3 .. 12/9
    assert week(15) == [("", "   "), (nt.HCBI_NET_FILL, "69")]           # 12/16 W: in progress, the sheet's wk
    assert all(nt._hcbi_net_cell(sh, r, a, sh["rows"][r][a][0]) is None for r in range(2, 16) if r not in (8, 15))
    assert nt._hcbi_week_sum(sh) == 69
    lines = "".join(f[1] for ln in nt.hcbi_panel(sh, 80) for f in ln).split("\n")
    assert lines[0] == " week 69"
    assert nt._hcbi_week_sum(_hcbi_kw(wk="")) == 68                      # no wk cell: the nets on screen
    assert nt._hcbi_week_sum(_hcbi_kw(today=9)) == 22                    # a Thursday: the week closed yesterday
    assert nt._hcbi_week_sum(_hcbi_kw(today=8, wk="")) == 22             # a Wednesday: the week it closes today
    neg = _hcbi_kw()
    neg["rows"][8][c] = ["-55 W", 0]
    assert nt._row(neg, 8, [a], 80, 1)[:-1] == [("", "  "), ("bold", "-78")]
    short = _hcbi_kw()
    del short["rows"][2]                                                 # no Thursday behind the first Wednesday
    assert nt._hcbi_kw_sum(short, 7) is None and nt._hcbi_kw_sum(short, 14) == 69
    assert nt._hcbi_week_sum(_hcbi()) is None                            # C holds no nets: no week


def test_hcbi_panel_points_column_has_sum_delta_and_year():
    """JM 2026-12-12: "in the weekly section, can you also show sum, delta and
    2026 points (the column) which right now just has dates". Under the days'
    nets: ∑ the week's hcb 分 (∑c + hcbp, the capped hcbp where the sheet has
    it), Δ the header's K-W "week", the year row the sheet's hcb:io standing."""
    sh = _hcbi_kw()
    sh["cols"] += ["Z", "AA", "X"]
    for row in sh["rows"]:
        row += [["", 0], ["", 0], ["", 0]]
    ci = sh["cols"].index
    for r, (hcbp, capped, food) in ((9, ("62", "62", "50")), (10, ("400", "67", "48")), (11, ("0", "", "190"))):
        sh["rows"][r][ci("Y")], sh["rows"][r][ci("Z")], sh["rows"][r][ci("AA")] = [hcbp, 0], [capped, 0], [food, 0]
    sh["rows"] += [[["", 0] for _ in sh["cols"]] for _ in range(2)]
    sh["rows"][-2][ci("B")], sh["rows"][-2][ci("X")] = ["2026", 0], ["-1,866", 0]
    panel = nt.hcbi_panel(sh, 100)
    line = lambda lead: next(ln for ln in panel if ln[0][1].startswith(lead))
    assert line("∑")[1] == ("bold", "   417")                        # 112 + 115 (capped) + 190
    assert line("Δ")[1] == ("bold", "    69")                        # ahead: the Δ fills only when behind
    assert line("2026")[1] == (nt.HCBI_NET_FILL, " -1866")           # the year: filled when behind, as the Δ is
    sh["rows"][-2][ci("X")] = ["0", 0]
    assert next(ln for ln in nt.hcbi_panel(sh, 100) if ln[0][1].startswith("2026"))[1][0] == "bold"
    sh["rows"][-2][ci("X")] = ["240", 0]
    assert next(ln for ln in nt.hcbi_panel(sh, 100) if ln[0][1].startswith("2026"))[1][0] == "bold"
    assert line("12/10")[1] == ("bold", "   -20")                    # the days pad to the same width


def test_hcbi_top_line_wraps_whole_items_in_a_narrow_pane():
    """JM 2026-12-18, a 35-column janus pane: "why don't I see the health for
    this week". The top line (39 wide) was clipped at the pane edge, so it
    ended "· week" with the figure gone. Too narrow, it wraps by whole items;
    wide enough, it is the one line it was."""
    sh = _hcbi_kw()
    sh["cols"].append("X")
    for row in sh["rows"]:
        row.append(["", 0])
    b, y, x = sh["cols"].index("B"), sh["cols"].index("Y"), sh["cols"].index("X")
    blank = lambda: [["", 0] for _ in sh["cols"]]
    q, total = blank(), blank()
    q[b], q[y], total[x] = ["Q4", 0], ["791", 0], ["-1,853", 0]
    sh["rows"] += [q, total]
    sh["row_nums"] = sh["row_nums"] + [380, 388]
    text = lambda cols: "".join(f[1] for ln in nt.hcbi_panel(sh, cols) for f in ln).split("\n")
    assert text(80)[0] == " hcb:io -1853 · hcbp Q4 +791 · week 69"
    assert text(38)[0] == " hcb:io -1853 · hcbp Q4 +791 · week 69"          # exactly fits: one line
    assert text(35)[:2] == [" hcb:io -1853 · hcbp Q4 +791", " week 69"]
    assert text(20)[:3] == [" hcb:io -1853", " hcbp Q4 +791", " week 69"]
    assert len(nt.hcbi_panel(sh, 35)) == len(nt.hcbi_panel(sh, 80)) + 1    # one line more, nothing else moves
    assert (nt.HCBI_NET_FILL, "69") in nt.hcbi_panel(sh, 35)[1]             # the figure keeps its fill


def _hcbi_caf():
    """_hcbi_kw with caffeine (W), food (X) and ∑c (AA): 12/3..12/9 holds -30 a
    day bar a clean 240, the week in progress 120 and -30; a year block under
    the days. ∑c carries the caffeine, food does not."""
    sh = _hcbi_kw()
    sh["cols"] += ["W", "X", "Z", "AA"]
    for row in sh["rows"]:
        row += [["", 0] for _ in range(4)]
    ci = sh["cols"].index
    for r, caf in zip(range(2, 13), ("-30", "-30", "240", "-30", "-30", "-30", "-30", "120", "-30", "", "")):
        sh["rows"][r][ci("W")] = [caf, 0]
    for r, (food, hcbp) in ((9, (50, 62)), (10, (48, 67))):
        caf = float(sh["rows"][r][ci("W")][0])
        sh["rows"][r][ci("X")], sh["rows"][r][ci("AA")] = ["%d" % food, 0], ["%d" % (food + caf), 0]
        sh["rows"][r][ci("Y")] = sh["rows"][r][ci("Z")] = ["%d" % hcbp, 0]
    sh["rows"] += [[["", 0] for _ in sh["cols"]] for _ in range(2)]
    sh["rows"][-2][ci("B")], sh["rows"][-2][ci("X")] = ["2026", 0], ["-2,088", 0]
    return sh


def test_hcbi_caffeine_is_its_own_tally_in_the_panel():
    """JM 2026-12-14: "can we separate the caffeine scores and sum from the
    overall io sum. In janus neon, let's add a sum for the week and the delta
    to target (which is 0) as well as the 2026 sum (measured in thousands if
    it's too big for the space). Then leave that separate from the sum column
    which is the one right after the day of week." The caf column gets its ∑,
    Δ and year; the points column's ∑ is food (X) + hcbp, no caffeine in it."""
    sh = _hcbi_caf()
    k = 1 + 1 + len(nt.HCBI_DOZEN)                               # lead, the points column, the dozen: caf
    panel = nt.hcbi_panel(sh, 100)
    line = lambda lead: next(ln for ln in panel if ln[0][1].startswith(lead))
    assert line("∑")[k] == ("bold", "  90") and line("Δ")[k] == ("bold", "  90")            # 120 - 30
    assert line("2026")[k] == ("bold", " 150")                   # every day row: -180 + 240 + 90; ahead: plain
    assert line("∑")[1] == ("bold", "   227")                    # 50 + 62 + 48 + 67: ∑c's caffeine is not in it
    assert line("12/10")[k][1] == " 120" and line("12/11")[k][1] == " -30"
    # below target the Δ and the year are filled, and a year too wide for the column reads in thousands
    sh = _hcbi_caf()
    ci = sh["cols"].index
    sh["rows"][9][ci("W")] = ["-60", 0]
    sh["rows"][2][ci("W")] = ["-1,400", 0]
    panel = nt.hcbi_panel(sh, 100)
    assert line("∑")[k] == ("bold", " -90") and line("Δ")[k] == (nt.HCBI_MISSED, " -90")
    assert line("2026")[k] == (nt.HCBI_MISSED, " -1k")           # -1430: no room for it
    # a sheet with no caffeine figure at all draws none
    bare = _hcbi_caf()
    for row in bare["rows"][1:]:
        row[ci("W")] = ["", 0]
    panel = nt.hcbi_panel(bare, 100)
    assert line("Δ")[k][1].strip() == "" and line("2026")[k][1].strip() == ""


def test_hcbi_log_shows_the_weeks_caffeine_above_its_wednesday_sum():
    """JM 2026-12-14: "in the daily log, above the wednesday weekly sum, put the
    caffeine sum". 周 on the Tuesday: the K-W week's caffeine, coffee at or
    above its target of 0, coffee ink below; the Wednesday keeps the io sum."""
    sh = _hcbi_caf()
    nt._tidy_hcbi({"sheets": [sh]})
    a = sh["cols"].index("A")
    cell = lambda r: nt._hcbi_net_cell(sh, r, a, sh["rows"][r][a][0])
    assert cell(7) == ("60", "", nt.HCBI_CAF_FILL)               # 12/8 T: 12/3..12/9, six -30s and a 240
    assert cell(8) == ("22", "", nt.HCBI_NET_FILL)               # 12/9 W: the io sum, as before
    assert cell(14) == ("90", "", nt.HCBI_CAF_FILL) and cell(15)[0] == "69"   # the week in progress
    assert all(cell(r) is None for r in range(2, 16) if r not in (7, 8, 14, 15))
    assert nt._row(sh, 7, [a], 80, 1)[:-1] == [("", "   "), (nt.HCBI_CAF_FILL, "60")]
    sh["rows"][4][sh["cols"].index("W")] = ["-30", 0]            # the clean day was not one
    assert cell(7) == ("-210", "", nt.HCBI_CAF_SHORT)
    assert nt._hcbi_caf_kw_sum(_hcbi_kw(), 8) is None            # a sheet with no caf column
    # a Monday's Sun-Sat sum, repainted from the book after the load's tidy, stays hidden: it would
    # stack a third unlabelled number on the two above
    sh["rows"][13][a] = ["-166", 0]
    assert cell(13) == ("", "", "") and nt._row(sh, 13, [a], 80, 1)[:-1] == [("", "     "), ("", "")]
    assert cell(12) is None                                      # the 12.3 label itself is untouched
    assert nt._hcbi_caf_kw_sum(sh, 7) is None                    # not a Wednesday


def test_hcbi_tab_reads_hcb():
    """JM 2026-12-04: the hcbi tab is labelled hcb in the strip; the sheet keeps its name."""
    assert nt.TAB_LABEL["hcbi"] == "hcb"


def _weekly():
    """A 1n-shaped sheet: location, week label, two binary habits, two /m amounts."""
    names = ["", "5", "1s", "1 f693", "family", "1 kids nature", "∑"]
    rows = [[[n, 0] for n in names],
            [["", 0]] * 7, [["", 0]] * 7,
            [[v, 0] for v in ["", "[] Target", "45", "30", "120", "120", "1012"]],
            [[v, 0] for v in ["", "[]", "45", "30", "1/m", "120", ""]],
            [[v, 0] for v in ["sf21", "11.4", "1", "1", "42", "120", "388"]],
            [[v, 0] for v in ["sf21", "12.1", "1", "", "", "80", "290"]],
            [[v, 0] for v in ["sf21", "12.2", "", "", "", "", ""]]]
    return {"name": "1n", "source": "1n+", "tab": None, "header_rows": 5, "frozen_cols": 2,
            "today_row": 6, "cols": ["A", "B", "C", "D", "E", "F", "G"], "widths": [5] * 7,
            "styles": [[None, None, False, None]], "rows": rows, "skipped_rules": 0, "live": None}


def test_1n_weekly_view_numbers_for_amounts_chips_for_undone():
    """JM 2026-12-04: 1n like 0n, one row per week; amounts stay, done/not
    habits show only when not done; no location column."""
    sh = _weekly()
    binary, amounts, second = nt._split(sh)
    assert [nt._name(sh, j) for j in amounts] == ["family", "1 kids nature"]   # /m, and kids nature
    assert [nt._name(sh, j) for j in binary] == ["1s", "1 f693"] and second == []
    assert nt.missing(sh, 6) == ["1 f693"] and nt.missing(sh, 5) == []
    text = _text(nt._missing_row(sh, 6, 80, 1))
    assert text.startswith("12.1") and "sf21" not in text and " f693" in text and "80" in text


def test_1n_never_hides_or_adds_0n_queue_chips(tmp_path):
    t = _tabs(tmp_path, [_weekly()])
    t.hide_today = lambda name: True
    t.day_chips = lambda: {"12.1": [("x", "")]}
    t.select(1)
    assert " f693" in _text(t.render(80, 24))


def _weekly_long():
    """_weekly() plus a 长冥想 bonus column (.5/m): 11.4 = 22.5, 12.1 = 10."""
    sh = _weekly()
    for row, v in zip(sh["rows"], ["长冥想", "", "", "30", ".5/m", "22.5", "10", ""]):
        row.insert(5, [v, 0])
    sh["cols"] = sh["cols"] + ["H"]; sh["widths"] = [5] * 8
    return sh


def test_1n_long_bonus_under_15_is_an_undone_chip():
    """JM 2026-12-05: 长o314/长冥想 under 15 for a week wasn't done; the 分 stay."""
    sh = _weekly_long()
    assert "长冥想" not in nt.missing(sh, 5)
    assert "长冥想" in nt.missing(sh, 6)
    text = _text(nt._missing_row(sh, 6, 80, 1))
    assert "10" in text and "长冥想" in text


def test_1n_current_week_hides_habits_not_due_yet():
    """JM 2026-12-10: a 1n habit due later this week (row 3, 1=Sunday) is not
    'not done' yet; it still keeps the week from reading "all done"."""
    sh = _weekly()
    sh["rows"][2] = [[v, 0] for v in ["", "Day of Week ", "1", "6", "7", "7", ""]]
    sh["_weekday"] = 5                                         # K
    assert nt.missing(sh, 6) == []
    assert nt.missing(sh, 6, delayed=True) == ["1 f693"]
    assert nt.missing(sh, 5) == []                             # past weeks unaffected
    sh["rows"][5][3] = ["", 0]
    assert nt.missing(sh, 5) == ["1 f693"]
    assert "all done" not in _text(nt._missing_row(sh, 6, 80, 1))
    sh["_weekday"] = 6
    assert nt.missing(sh, 6) == ["1 f693"]


def test_1n_chips_drop_the_1_prefix():
    """JM 2026-12-05: "reduce the whitespace between the undone habit tags"."""
    sh = _weekly()
    text = _text(nt._missing_row(sh, 6, 80, 1))
    assert " f693" in text and "1 f693" not in text


def test_hcbi_thursday_is_k_and_a_day_on_target_is_pink_without_a_sign():
    """JM 2026-12-05: one letter a day (Thursday = K, for يوم الخميس; old
    column-C spellings Th/Tu/Su map over), and a day's net drops its + sign:
    pink at or above HCBI_NET_TARGET, plain below."""
    assert nt._DOW == ("M", "T", "W", "K", "F", "S", "S")
    assert nt.HCBI_WEEK_STARTS == "K"
    assert all(nt._DOW_OLD[k] in nt._DOW for k in ("Th", "Tu", "Su"))
    src = Path(nt.__file__).read_text()
    assert '("%d" % round(v), HCBI_NET_FILL if round(v) >= 0 else "bold")' in src


def test_hcbi_week_anchors_on_thursday_when_c_shows_net_and_weekday():
    """Bug 2026-12-05: column C displays "-81 Th" (net + weekday). The
    weekday must still anchor the Thursday-Wednesday hcbp week, not a
    7-day lookback."""
    sh = _hcbi()
    c = sh["cols"].index("C")
    for row in sh["rows"][sh["header_rows"]:]:
        if row[c][0].strip():
            row[c][0] = "-12 " + row[c][0].strip()
    shown, summed = nt._hcbi_window(sh)
    assert nt._hcbi_dow(sh, summed[0]) == "K"
    assert all(nt._hcbi_dow(sh, r) != "K" for r in summed[1:-1])


def test_hcbi_log_net_column_follows_the_panel():
    """JM 2026-12-07: the log's "d" column (hcbi C, "-71 Th" by number format)
    reads K for Thursday; only its number is highlighted, pink (hit the 131
    target) or bold black, never the sheet's grey / green, and with no sign;
    days after today stay unstyled. (The week's sum in A: see
    test_hcbi_week_sum_is_thursday_to_wednesday_on_the_wednesday.)"""
    sh = _hcbi(today=6)
    sh["styles"].append(["#c6efce", "#006100", 0, "r"])          # the sheet's green
    green = len(sh["styles"]) - 1
    c = sh["cols"].index("C")
    sh["widths"][c] = 6
    for r, txt in ((4, "-48 Th"), (5, "+35 F"), (6, "0 S"), (7, "+2 Th")):
        sh["rows"][r][c] = [txt, green]
    shown = [c]
    frags = lambda r: nt._row(sh, r, shown, 80, 1)[:-1]
    assert frags(4) == [("", " "), ("bold", "-48"), ("", " K")]
    assert frags(5) == [("", "  "), (nt.HCBI_NET_FILL, "35"), ("", " F")]
    assert frags(6) == [("", "   "), (nt.HCBI_NET_FILL, "0"), ("", " S")]   # met exactly: pink, like the panel
    assert frags(7) == [("", "   "), ("", "2"), ("", " K")]                 # tomorrow: no fill
    a = sh["cols"].index("A")
    sh["rows"][4][a] = ["12.2", 0]
    assert nt._hcbi_net_cell(sh, 4, a, "12.2") is None              # the label itself
    assert nt._hcbi_net_cell(sh, 4, sh["cols"].index("B"), "11/22") is None


def test_hcbi_log_hides_the_hcb_food_and_sum_columns():
    """JM 2026-12-07: the log grid leaves out food (X), the hcbp / hcbc columns
    (Y, Z, AB, AC) and ∑c (AA); the panel above still reads Y."""
    sh = _hcbi()
    shown = {sh["cols"][c] for page in nt._pages(sh, 400) for line in page for c in line}
    assert not shown & {"X", "Y"} and {"A", "B", "C", "E", "P", "U", "W", "AK"} <= shown
    assert nt.hcbi_panel(sh, 80)                                  # the panel is unaffected


def test_hcbi_sums_the_servings_behind_the_whole_numbers_shown():
    """JM 2026-12-17: "I want to show integers, but system should track
    decimals". The ∑ and Δ rows summed the cells' texts, so 2.5 beans counted
    2 and 0.4 vegetables 0. They sum the snapshot's exact values and show the
    result whole, a half rounded up as Excel does."""
    sh = _hcbi()
    e, j = sh["cols"].index("E"), sh["cols"].index("J")
    sh["rows"][6][e], sh["rows"][6][j] = ["3", 0], ["0", 0]          # today: beans 2.5, vegetables 0.4
    sh["rows"][5][j] = ["0", 0]                                      # yesterday: vegetables 0.4
    sh["exact"] = {"E": {"6": 2.5}, "J": {"5": 0.4, "6": 0.4}}
    lines = "".join(f[1] for ln in nt.hcbi_panel(sh, 80) for f in ln).split("\n")
    sums, delta = lines[5].split(), lines[6].split()
    assert lines[4].startswith("11/24 S     3   1   1")              # the day still reads whole
    assert sums[1] == "13"                                           # 3 + 7 + 2.5 = 12.5, shown 13 (texts alone: 13 too)
    assert sums[6] == "13"                                           # 12 + 0.4 + 0.4 = 12.8, not the texts' 12
    assert delta[1] == "4" and delta[6] == "7"                       # against 3 x 3 and 3 x 2
    no_table = dict(sh, exact=None)
    assert "".join(f[1] for ln in nt.hcbi_panel(no_table, 80) for f in ln).split("\n")[5].split()[6] == "12"
    assert [nt._whole(v) for v in (2.5, 0.5, -0.5, -2.5, 0.4, -0.4, 12.8)] == [3, 1, -1, -3, 0, 0, 13]


def test_hcbi_delta_of_zero_is_never_lit_as_a_miss():
    """Behind by under half a serving shows a Δ of 0: it reads met, not missed."""
    sh = _hcbi()
    sh["exact"] = {"E": {"4": 1.6}}                                  # beans 1.6 + 7 = 8.6 against 9
    frags = [f for ln in nt.hcbi_panel(sh, 80) for f in ln]
    lines = "".join(f[1] for f in frags).split("\n")
    assert lines[5].split()[1] == "9" and lines[6].split()[1] == "0"
    delta_line = next(ln for ln in nt.hcbi_panel(sh, 80) if ln[0][1].startswith("Δ"))
    assert delta_line[1] == ("bold", "   0")


def test_row_source_repaints_the_days_around_today_once_per_snapshot_and_write(tmp_path):
    """2026-12-18: "/ate yesterday …" landed on yesterday's hcbi row and did
    not show until Excel's next save."""
    import neon_tabs
    t = neon_tabs.Tabs(state_file=tmp_path / "tab.json", grid_file=tmp_path / "grid.json")
    recipe = {"fmt": "General", "base": [None, None, 0, "r"], "rules": []}
    t.snap = {"day": None, "src_mtime": 0, "sheets": [{
        "name": "hcbi", "cols": ["B", "U"], "widths": [5, 5], "styles": [[None, None, 0, "r"]],
        "header_rows": 0, "frozen_cols": 1, "today_row": 1,
        "rows": [[["12.17", 0], ["1440", 0]], [["12.18", 0], ["", 0]]],
        "live": {"row": 1, "excel_row": 354, "recolor": None, "cells": {"U": recipe},
                 "others": {"353": {"row": 0, "cells": {}}}}}]}
    book = {353: 2340.0, 354: ""}
    asked = []
    through = ["06:30:00"]
    t.row_source = lambda sheet, row, cols: asked.append(row) or ({"U": book[row]}, through[0])
    assert t.refresh_live() is True
    rows = t.snap["sheets"][0]["rows"]
    assert rows[0][1][0] == "2340" and rows[1][1][0] == ""
    assert asked == [354, 353]
    assert t.refresh_live() is False and asked == [354, 353, 354]       # nothing new: yesterday is not asked again
    book[353], through[0] = 2370.0, "06:41:00"
    assert t.refresh_live() is True and rows[0][1][0] == "2370"          # the next write repaints it
