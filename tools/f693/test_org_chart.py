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
    assert [c["title"] for c in lay["columns"]] == ["LX HOUSEHOLD", "m5x2", "XBOX"]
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
