#!/usr/bin/env python3
"""org_chart: the stoplight table → Excalidraw + SVG (2026-12-15, replaces
the drawio diagram and the pasted screenshot in /1f693)."""
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import org_chart as oc

DOC = ("x\n\n## Current Org\n\n12.14\n\n**Stoplight:**\n\n"
       "| Group | Person | Status | Note | Reports to |\n|---|---|---|---|---|\n"
       "| LX | Gi | 🟢 | 12.14: decision pushed back |  |\n"
       "| m5x2 | LX | 🟠 | 12.14: a note long enough that it has to wrap onto a second line of the box |  |\n"
       "| m5x2 | Andi | 🟢 | <b>7 leases</b> & counting | LX |\n"
       "| XBOX | Agentic CoS | ⚪ | TBH |  |\n\n"
       "**Next steps:**\n\n12.10\n| Group | Person | Status | Note |\n|---|---|---|---|\n| X | Old | 🔴 | |\n")


def test_parse_reads_only_the_newest_table_with_the_reports_to_column():
    rows = oc.parse_table(DOC)
    assert [r["person"] for r in rows] == ["Gi", "LX", "Andi", "Agentic CoS"]
    assert rows[2]["boss"] == "LX" and rows[2]["group"] == "m5x2"


def test_parse_lifts_reports_to_out_of_an_old_style_note():
    old = ("## Current Org\n| Group | Person | Status | Note |\n|---|---|---|---|\n"
           "| m5x2 | Jesus | 🟢 | reports to LX |\n| m5x2 | Ian | 🟡 | 12.10: P&L |\n")
    rows = oc.parse_table(old)
    assert (rows[0]["boss"], rows[0]["note"]) == ("LX", "")
    assert (rows[1]["boss"], rows[1]["note"]) == ("", "12.10: P&L")


def test_table_round_trips():
    rows = oc.parse_table(DOC)
    assert oc.parse_table("## Current Org\n" + oc.render_table(rows) + "\n") == rows


def test_layout_one_column_per_group_report_indented_under_boss():
    lay = oc.layout(oc.parse_table(DOC), "t")
    assert [c["title"] for c in lay["columns"]] == ["XK HOUSEHOLD", "m5x2", "XBOX"]
    by = {b["name"]: b for b in lay["boxes"]}
    assert by["Andi"]["x"] == by["LX"]["x"] + oc.INDENT and by["Andi"]["y"] > by["LX"]["y"]
    assert by["LX"]["h"] > by["Gi"]["h"], "a wrapped note makes a taller box"
    assert by["Gi"]["fill"] == "#b2f2bb" and by["LX"]["fill"] == "#ffd8a8" and by["Agentic CoS"]["fill"] == "#e9ecef"
    for c in lay["columns"]:
        inside = [b for b in lay["boxes"] if c["x"] <= b["x"] and b["x"] + b["w"] <= c["x"] + c["w"]
                  and c["y"] <= b["y"] and b["y"] + b["h"] <= c["y"] + c["h"]]
        assert inside, c["title"]
    assert sum(len(b["note"]) for b in lay["boxes"]) >= 4


def test_build_writes_a_loadable_excalidraw_and_an_escaped_svg(tmp_path):
    exc, svg = oc.build(oc.parse_table(DOC), dt.date(2026, 12, 14), tmp_path)
    assert exc.name == "h335--f693-org-stoplight--2026-12-14.excalidraw" and svg.suffix == ".svg"
    data = json.loads(exc.read_text())
    assert data["type"] == "excalidraw" and data["version"] == 2
    els = data["elements"]
    ids = [e["id"] for e in els]
    assert len(ids) == len(set(ids)), "element ids must be unique"
    for e in els:
        if e["type"] == "text" and e.get("containerId"):
            box = next(b for b in els if b["id"] == e["containerId"])
            assert {"type": "text", "id": e["id"]} in box["boundElements"]
    names = {e["text"].split("\n")[0] for e in els if e["type"] == "text"}
    assert {"JM", "Gi", "LX", "Andi", "Agentic CoS"} <= names
    text = svg.read_text()
    assert "&lt;b&gt;7 leases&lt;/b&gt; &amp; counting" in text and "<b>" not in text
    import xml.dom.minidom
    xml.dom.minidom.parseString(text)
    assert oc.newest_svg(tmp_path) == svg


def test_named_chart_from_another_section_with_groups_from_current_org(tmp_path):
    doc = tmp_path / "f693.md"
    doc.write_text("## January 2027 Org\n\n| Group | Person | Status | Note | Reports to |\n|---|---|---|---|---|\n"
                   "| Analytics | Josh B | | Head of Analytics |  |\n| Analytics | Bei Lu | 🟡 |  | Josh B |\n\n" + DOC)
    assert [r["person"] for r in oc.parse_table(doc.read_text(), "## January 2027 Org")] == ["Josh B", "Bei Lu"]
    assert [r["person"] for r in oc.parse_table(doc.read_text())][0] == "Gi", "Current Org is still its own table"
    oc.ASSETS, keep = tmp_path, oc.ASSETS
    try:
        assert oc.main(["--doc", str(doc), "--anchor", "## January 2027 Org", "--with-groups", "LX,m5x2",
                        "--stem", "h335--f693-org--2027-01--full", "--title", "Jan", "--root", "JM | Head of Data"]) == 0
    finally:
        oc.ASSETS = keep
    els = json.loads((tmp_path / "h335--f693-org--2027-01--full.excalidraw").read_text())["elements"]
    names = [e["text"].split("\n")[0] for e in els if e["type"] == "text"]
    assert names.index("Gi") < names.index("Andi") < names.index("Josh B") < names.index("Bei Lu")
    assert "JM | Head of Data" in names and "Agentic CoS" not in names
    blank = next(e for e in els if e["id"] == next(t for t in els if t.get("text", "").startswith("Josh B"))["containerId"])
    assert blank["backgroundColor"] == oc.UNKNOWN_FILL, "no status yet: uncoloured, not grey"
    assert oc.newest_svg(tmp_path) is None, "a named chart is never last week's stoplight"


def test_reports_nest_as_deep_as_the_table_says():
    doc = ("## Current Org\n| Group | Person | Status | Note | Reports to |\n|---|---|---|---|---|\n"
           "| A | Josh B | | lead |  |\n| A | Deepak Jain | | DS mgmt · 11 | Josh B |\n"
           "| A | Anup Shah | | Principal Data Scientist, a title long enough to wrap | Deepak Jain |\n"
           "| A | Will M | | | Josh B |\n")
    by = {b["name"]: b for b in oc.layout(oc.parse_table(doc), "t")["boxes"]}
    assert [by[n]["level"] for n in ("Josh B", "Deepak Jain", "Anup Shah", "Will M")] == [0, 1, 2, 1]
    assert by["Anup Shah"]["x"] == by["Josh B"]["x"] + 2 * oc.INDENT
    assert by["Anup Shah"]["x"] + by["Anup Shah"]["w"] == by["Josh B"]["x"] + by["Josh B"]["w"], "right edges line up"
    assert all(len(ln) <= int(oc.NOTE_CHARS * by["Anup Shah"]["w"] / oc.BOX_W) for ln in by["Anup Shah"]["note"])


def test_org_size_column_is_drawn_as_a_pill_and_round_trips():
    doc = ("## Current Org\n| Group | Person | Status | Note | Reports to | Org |\n|---|---|---|---|---|---|\n"
           "| CS | Chris St.Amand | | Partner, Xbox Live Engineering |  | 24 |\n| CS | Steve Gricci | | IC |  |  |\n")
    rows = oc.parse_table(doc)
    assert [r["org"] for r in rows] == ["24", ""]
    assert oc.parse_table("## Current Org\n" + oc.render_table(rows) + "\n") == rows
    lay = oc.layout(rows, "t")
    els = oc.to_excalidraw(lay)["elements"]
    pills = [e for e in els if e["type"] == "text" and e["text"] == "24"]
    assert len(pills) == 1, "one pill, only for the person with a number"
    chris = next(b for b in lay["boxes"] if b["name"] == "Chris St.Amand")
    assert chris["x"] < pills[0]["x"] < chris["x"] + chris["w"] and pills[0]["y"] < chris["y"] + 10
    assert oc.to_svg(lay).count(">24<") == 1


def test_levels_two_draws_directs_and_their_directs_only():
    doc = ("## Current Org\n| Group | Person | Status | Note | Reports to | Org |\n|---|---|---|---|---|---|\n"
           "| A | Josh B | | lead |  | 25 |\n| A | Deepak Jain | | DS mgmt | Josh B | 11 |\n"
           "| A | Anup Shah | | DS | Deepak Jain |  |\n| A | Deeper Still | | x | Anup Shah |  |\n| A | Will M | | | Josh B |  |\n")
    rows = oc.parse_table(doc)
    assert [b["name"] for b in oc.layout(rows, "t", levels=2)["boxes"]] == ["Josh B", "Deepak Jain", "Will M"]
    assert len(oc.layout(rows, "t")["boxes"]) == 5, "no limit by default"
    assert [b["name"] for b in oc.layout(rows, "t", levels=1)["boxes"]] == ["Josh B"]


# ── staff star (2026-12-15, JM: "put like a star or something in the lefthand
# corner if somebody is on my staff") ────────────────────────────────────────
STAFF_DOC = ("## Current Org\n| Group | Person | Status | Note | Reports to | Org | Staff |\n|---|---|---|---|---|---|---|\n"
             "| CS | Chris St.Amand | | Partner |  | 24 | ★ |\n| CS | Steve Gricci | | IC | Chris St.Amand |  |  |\n"
             "| CS | No Way | | IC |  |  | no |\n| CS | Typed X | | IC |  |  | x |\n")


def test_staff_column_parses_an_explicit_yes_only():
    rows = oc.parse_table(STAFF_DOC)
    assert [bool(r["staff"]) for r in rows] == [True, False, False, True]
    # a table without the column stars nobody
    assert not any(r["staff"] for r in oc.parse_table(DOC))


def test_staff_column_round_trips_and_is_written_only_when_used():
    rows = oc.parse_table(STAFF_DOC)
    out = oc.render_table(rows)
    assert out.splitlines()[0].endswith("| Org | Staff |") and out.splitlines()[1].count("---") == 7
    assert oc.parse_table("## Current Org\n" + out + "\n") == rows
    plain = oc.render_table(oc.parse_table(DOC))
    assert "Staff" not in plain and plain.splitlines()[0] == oc.TABLE_HEAD.splitlines()[0]


def test_staff_star_sits_on_the_top_left_corner_with_a_legend_entry():
    lay = oc.layout(oc.parse_table(STAFF_DOC), "t")
    by = {b["name"]: b for b in lay["boxes"]}
    sx, sy = oc.star_xy(by["Chris St.Amand"])
    assert by["Chris St.Amand"]["x"] < sx < by["Chris St.Amand"]["x"] + 40 and sy == by["Chris St.Amand"]["y"]
    svg = oc.to_svg(lay)
    assert svg.count('class="staff-star"') == 3, "two starred people + the legend"
    assert oc.STAFF_LABEL in html_unescape(svg)
    stars = [e for e in oc.to_excalidraw(lay)["elements"] if e["type"] == "text" and e["text"] == oc.STAR]
    assert len(stars) == 3
    # nobody starred: no stars and no legend entry
    lay0 = oc.layout(oc.parse_table(DOC), "t")
    assert lay0["star_legend"] is None and "staff-star" not in oc.to_svg(lay0)


def html_unescape(s):
    import html
    return html.unescape(s)


def test_plain_chart_has_no_colour_and_never_replaces_the_coloured_one(tmp_path):
    rows = oc.parse_table(STAFF_DOC)
    lay = oc.layout(rows, "t", plain=True)
    assert {b["fill"] for b in lay["boxes"]} == {"#ffffff"} and lay["legend"] == []
    assert lay["root"]["fill"] == "#ffffff" and lay["star_legend"]["x"] == oc.LEFT
    svg = oc.to_svg(lay)
    for colour in [f for f, _ in oc.STATUS.values()] + [oc.ROOT_FILL, oc.STAR_FILL]:
        assert colour not in svg, colour
    assert svg.count('class="staff-star"') == 3, "the star stays, in ink"
    d = dt.date(2026, 12, 14)
    exc0, svg0 = oc.build(rows, d, tmp_path)
    before = svg0.read_text()
    exc, out = oc.build(rows, d, tmp_path, plain=True)
    assert out.name == oc.STEM + "2026-12-14--plain.svg" and exc.name.endswith("--plain.excalidraw")
    assert svg0.read_text() == before and oc.STATUS["🟢"][0] in before
    assert oc.newest_svg(tmp_path) == svg0, "the plain twin is never last week's chart"
    named, _ = oc.build(rows, d, tmp_path, stem="a.b--full", plain=True)
    assert named.name == "a.b--full--plain.excalidraw"
    assert json.loads(exc.read_text())["type"] == "excalidraw"


def test_star_legend_counts_the_people_on_staff():
    lay = oc.layout(oc.parse_table(STAFF_DOC), "t")
    assert lay["star_legend"]["label"] == f"{oc.STAFF_LABEL}: 2"


ATTR_DOC = ("## Current Org\n| Group | Person | Status | Note | Reports to | Org | Attrition |\n|---|---|---|---|---|---|---|\n"
            "| DP | Ben | 🟢 | platforms |  | 53 | |\n"
            "| DP | Eldon | 🟠 | DE | Ben | 13 | 4 |\n"
            "| DP | Hidden | | deep | Eldon | | |\n"
            "| DP | Alex | | DP | Ben | 20 | 2 VEO, 1 RIF, 1 leaving team |\n"
            "| DP | Zed | | peer |  | | |\n")


def test_attrition_count_reads_a_bare_number_or_typed_counts_only():
    assert oc.attrition_count("4") == 4 and oc.attrition_count("") == 0
    assert oc.attrition_count("2 VEO, 1 RIF, 1 leaving team") == 4
    assert oc.attrition_count("4 by 1.15") == 4 and oc.attrition_count("TBD") == 0


def test_known_attrition_is_a_dashed_note_under_that_part_of_the_org():
    rows = oc.parse_table(ATTR_DOC)
    lay = oc.layout(rows, "t", levels=2)
    names = [b["name"] for b in lay["boxes"]]
    assert names == ["Ben", "Eldon", "Known attrition −4", "Alex", "Known attrition −4", "Zed"]
    by = {i: b for i, b in enumerate(lay["boxes"])}
    assert by[2]["level"] == 2 and by[2]["note"] == [oc.ATTRITION_TYPES]
    assert by[4]["note"] == ["2 VEO, 1 RIF, 1 leaving team"], "the cell's own split wins"
    assert by[5]["level"] == 0 and by[5]["y"] > by[4]["y"]
    svg = oc.to_svg(lay)
    assert svg.count('class="attrition"') == 2 and oc.ATTR_INK in svg
    assert oc.ATTR_INK not in oc.to_svg(oc.layout(rows, "t", plain=True))
    dashed = [e for e in oc.to_excalidraw(lay)["elements"]
              if e["type"] == "rectangle" and e["strokeStyle"] == "dashed" and e["strokeColor"] == oc.ATTR_INK]
    assert len(dashed) == 2


def test_attrition_note_waits_for_the_end_of_a_drawn_subtree():
    rows = oc.parse_table(ATTR_DOC.replace("| 53 | |", "| 53 | 9 |"))
    names = [b["name"] for b in oc.layout(rows, "t", levels=2)["boxes"]]
    assert names[-2:] == ["Known attrition −9", "Zed"] and names.index("Known attrition −9") > names.index("Alex")


def test_attrition_column_round_trips_and_is_written_only_when_used():
    rows = oc.parse_table(ATTR_DOC)
    assert oc.parse_table("## Current Org\n" + oc.render_table(rows)) == rows
    assert oc.render_table(rows).splitlines()[0].endswith("| Org | Attrition |")
    assert oc.render_table(oc.parse_table(DOC)).splitlines()[0] == oc.TABLE_HEAD.splitlines()[0]
    both = oc.render_table(oc.parse_table(STAFF_DOC) + rows).splitlines()
    assert both[0].endswith("| Org | Staff | Attrition |") and both[1].count("---") == 8
