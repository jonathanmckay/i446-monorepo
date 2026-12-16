#!/usr/bin/env python3
"""f693 org chart: the newest stoplight table in f693.md, drawn.

The table under `## Current Org` in vault/h335/f693/f693.md is the source of
truth (`| Group | Person | Status | Note |`, status = 🟢 🟡 🟠 🔴 ⚪). This
turns it into two files in vault/z_asts/:

  h335--f693-org-stoplight--YYYY-MM-DD.excalidraw   editable (excalidraw.com
                                                    › Open, or the desktop app)
  h335--f693-org-stoplight--YYYY-MM-DD.svg          what f693.md embeds
                                                    (Obsidian has no
                                                    Excalidraw plugin here)

Both come from one layout, so they always agree. JM sits on top, one dashed
column per Group, one box per person coloured by status with the note under
the name. A name in the `Reports to` column indents the box under that person
(to any depth); a number in the `Org` column is that person's org size, drawn as
a pill on the box's top-right corner; a number in the `Attrition` column
("4", or "2 VEO, 1 RIF, 1 leaving team") puts a dashed "Known attrition −N" note
under that person's part of the org.

2026-12-15: replaces the drawio diagram + pasted screenshot + "Claude reads
the picture" step of /1f693. Edit the table (or let the 1f693 form do it),
then run this.

Usage:
  org_chart.py                 build today's chart from the newest table
  org_chart.py --date 2026-12-14
  org_chart.py --print         print the parsed rows and exit (writes nothing)
  org_chart.py --anchor "## January 2027 Org" --stem h335--f693-org--2027-01--i9 \\
               --title "…" --root "JM | Head of …"     a planned org, from its own table
  org_chart.py --anchor "## January 2027 Org" --with-groups XK,m5x2 --stem …--full
                               the same, with groups from ## Current Org in front
  org_chart.py --date 2026-12-14 --plain
                               the same chart with no colour, as <name>--plain.*
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import math
import html
import json
import re
import sys
import textwrap
from pathlib import Path

VAULT = Path.home() / "vault"
F693_DOC = VAULT / "h335/f693/f693.md"
ASSETS = VAULT / "z_asts"
ANCHOR = "## Current Org"
STEM = "h335--f693-org-stoplight--"

# status → (fill, legend label). Excalidraw's own pastel palette.
STATUS = {
    "🟢": ("#b2f2bb", "good"),
    "🟡": ("#ffec99", "needs attention"),
    "🟠": ("#ffd8a8", "pipeline not going well"),
    "🔴": ("#ffc9c9", "at risk / leaving"),
    "⚪": ("#e9ecef", "TBH"),
}
UNKNOWN_FILL = "#ffffff"
GROUP_TITLES = {"XK": "XK HOUSEHOLD", "LX": "XK HOUSEHOLD"}   # LX: tables before 2026-12-15
INK, GREY, ROOT_FILL = "#1e1e1e", "#868e96", "#a5d8ff"

COL_W, COL_GAP, PAD = 320, 20, 20          # a group column
BOX_W, BOX_GAP, INDENT = 280, 14, 24       # a person box
NAME_H, LINE_H, BOX_PAD = 22, 18, 12
NOTE_CHARS, NOTE_LINES = 38, 4
MAX_DEPTH = 4                              # deeper reports share the fourth indent
LEFT, TOP = 20, 20


# ── the table ───────────────────────────────────────────────────────────────
def parse_table(doc: str, anchor: str = ANCHOR) -> list[dict]:
    """Rows of the first (newest) stoplight table under the anchor heading, in
    order: [{group, person, status, note, boss}]. ⚪ rows are kept (drawn)."""
    start = doc.find(anchor)
    out, in_table, boss_i, org_i, staff_i, attr_i = [], False, None, None, None, None
    for ln in doc[start if start >= 0 else 0:].splitlines():
        cells = ([c.strip() for c in ln.strip().strip("|").split("|")]
                 if ln.lstrip().startswith("|") else None)
        if not in_table:
            if cells and len(cells) >= 3 and cells[1].lower() == "person" and cells[2].lower() == "status":
                in_table = True
                heads = [c.lower() for c in cells]
                boss_i = heads.index("reports to") if "reports to" in heads else None
                org_i = heads.index("org") if "org" in heads else None
                staff_i = heads.index("staff") if "staff" in heads else None
                attr_i = heads.index("attrition") if "attrition" in heads else None
            continue
        if cells is None:
            break
        if len(cells) < 3 or set(cells[1]) <= set("-: "):
            continue
        if not cells[1]:
            continue
        note = cells[3] if len(cells) > 3 else ""
        boss = cells[boss_i] if boss_i is not None and len(cells) > boss_i else ""
        if not boss and reports_to(note):
            # tables before 2026-12-15 kept the hierarchy in the note
            boss = reports_to(note)
            note = re.sub(r"[;,.]?\s*reports to [\w.'-]+[;,.]?\s*", " ", note, flags=re.I).strip()
        org = cells[org_i] if org_i is not None and len(cells) > org_i else ""
        staff = cells[staff_i] if staff_i is not None and len(cells) > staff_i else ""
        out.append({"group": cells[0], "person": cells[1], "status": cells[2],
                    "note": note, "boss": boss, "org": org,
                    "staff": STAR if is_staff(staff) else "",
                    "attrition": cells[attr_i] if attr_i is not None and len(cells) > attr_i else ""})
    return out


TABLE_HEAD = "| Group | Person | Status | Note | Reports to | Org |\n|---|---|---|---|---|---|"
STAR = "\u2605"
STAFF_MARKS = {STAR, "\u2b50", "*", "x", "y", "yes", "staff"}


def is_staff(cell: str) -> bool:
    """A Staff cell that means yes. An explicit set, so '-' or 'no' is not a star."""
    return (cell or "").strip().lower().replace("\ufe0f", "") in STAFF_MARKS


def render_table(rows: list[dict]) -> str:
    """The table parse_table reads back. Hierarchy has its own column, so a
    weekly note can never erase it. The Staff column is written only when
    someone is starred, and Attrition only when someone has a number, so tables
    that never use them stay as they were."""
    cell = lambda t: (t or "").replace("|", "/").replace("\n", " ").strip()
    optional = [("Staff", "staff", lambda r: STAR if r.get("staff") else ""),
                ("Attrition", "attrition", lambda r: cell(r.get("attrition")))]
    extra = [(name, fn) for name, key, fn in optional if any(r.get(key) for r in rows)]
    h1, h2 = TABLE_HEAD.split("\n")
    head = h1 + "".join(f" {name} |" for name, _ in extra) + "\n" + h2 + "---|" * len(extra)
    return "\n".join([head] + [
        f'| {cell(r["group"])} | {cell(r["person"])} | {cell(r["status"])} | '
        f'{cell(r.get("note"))} | {cell(r.get("boss"))} | {cell(r.get("org"))} |'
        + "".join(f" {fn(r)} |" for _, fn in extra) for r in rows])


ATTRITION_LABEL, ATTRITION_TYPES, ATTR_INK = "Known attrition", "VEO, leaving team, RIF", "#e03131"


def attrition_count(cell: str) -> int:
    """People known to be leaving: a bare number ("4"), or typed counts summed
    ("2 VEO, 1 RIF, 1 leaving team" = 4). Other digits in the cell are ignored."""
    cell = (cell or "").strip()
    if re.fullmatch(r"[-\u2212]?\d+", cell):
        return int(cell.lstrip("-\u2212"))
    return sum(int(n) for n in re.findall(r"(?<![\d.])(\d+)\s+(?=[A-Za-z])", cell))


def attrition_detail(cell: str) -> str:
    """The line under the count: the cell's own split when it names one."""
    return cell.strip() if re.search(r"[A-Za-z]", cell or "") else ATTRITION_TYPES


def status_emoji(cell: str) -> str:
    for e in STATUS:
        if e in cell:
            return e
    return ""


def reports_to(note: str) -> str:
    m = re.search(r"reports to ([\w.'-]+)", note or "", re.I)
    return m.group(1) if m else ""


def wrap_note(note: str, width: float = BOX_W) -> list[str]:
    """Note lines for a box this wide (an indented box holds fewer characters)."""
    chars = max(16, int(NOTE_CHARS * width / BOX_W))
    lines = textwrap.wrap(note.strip(), chars) if note.strip() else []
    if len(lines) > NOTE_LINES:
        lines = lines[:NOTE_LINES]
        lines[-1] = lines[-1][:chars - 1].rstrip() + "…"
    return lines


# ── layout (shared by both outputs) ─────────────────────────────────────────
def layout(rows: list[dict], title: str, root: str = "JM", levels: int = 0, *,
           plain: bool = False) -> dict:
    """Positions for everything, in px. Pure: no files, no clock. levels > 0
    draws only that many layers below the top box (2 = directs and their
    directs); deeper rows stay in the table and are left off the picture. plain
    drops the colour: white boxes, no status legend, an ink star."""
    groups: list[str] = []
    for r in rows:
        if r["group"] not in groups:
            groups.append(r["group"])
    width = max(1, len(groups)) * COL_W + (max(1, len(groups)) - 1) * COL_GAP
    legend_y = TOP + 44
    rw = max(180, len(root) * 12 + 40)
    root = {"x": LEFT + width / 2 - rw / 2, "y": legend_y + 44, "w": rw, "h": 44, "text": root,
            "fill": UNKNOWN_FILL if plain else ROOT_FILL}
    col_top = root["y"] + root["h"] + 40

    legend, lx = [], LEFT
    for emoji, (fill, label) in ({} if plain else STATUS).items():
        legend.append({"x": lx, "y": legend_y, "fill": fill, "label": label})
        lx += 34 + len(label) * 8 + 24

    columns, boxes, bottom = [], [], col_top
    for gi, g in enumerate(groups):
        cx = LEFT + gi * (COL_W + COL_GAP)
        y = col_top + 44
        depth: dict[str, int] = {}      # name (full, and first word) → levels below JM's directs
        pending: list[tuple[int, int, str]] = []    # attrition notes waiting for their subtree to end

        def put(name, note_text, level, **kw):
            nonlocal y
            level = min(level, MAX_DEPTH)
            indent = INDENT * level
            note = wrap_note(note_text, BOX_W - indent)
            h = BOX_PAD * 2 + NAME_H + LINE_H * len(note)
            boxes.append({"x": cx + PAD + indent, "y": y, "w": BOX_W - indent, "h": h,
                          "name": name, "note": note, "status": "", "level": level,
                          "org": "", "staff": False, "fill": UNKNOWN_FILL, "group": g, **kw})
            y += h + BOX_GAP

        def flush(down_to):
            """Draw the attrition notes of every subtree that has just ended."""
            while pending and pending[-1][0] >= down_to:
                lv, n, detail = pending.pop()
                put(f"{ATTRITION_LABEL} \u2212{n}", detail, lv + 1, attrition=n)

        for r in [r for r in rows if r["group"] == g]:
            emoji = status_emoji(r["status"])
            boss = (r.get("boss") or reports_to(r["note"])).lower()
            level = depth[boss] + 1 if boss in depth else 0
            depth.setdefault(r["person"].split()[0].lower(), level)
            depth[r["person"].lower()] = level
            flush(level)
            if levels and level >= levels:
                continue
            put(r["person"], r["note"], level, status=emoji,
                org=(r.get("org") or "").strip(), staff=bool(r.get("staff")),
                fill=UNKNOWN_FILL if plain else STATUS.get(emoji, (UNKNOWN_FILL,))[0])
            n = attrition_count(r.get("attrition") or "")
            if n:
                pending.append((level, n, attrition_detail(r["attrition"])))
        flush(0)
        ch = y - col_top + PAD - BOX_GAP
        columns.append({"x": cx, "y": col_top, "w": COL_W, "h": ch,
                        "title": GROUP_TITLES.get(g, g)})
        bottom = max(bottom, col_top + ch)

    spine_y = root["y"] + root["h"] + 20
    # the star's legend entry sits after the status ones, only when a star is drawn; it counts them
    n_staff = sum(b["staff"] for b in boxes)
    star_legend = {"x": lx, "y": legend_y, "label": f"{STAFF_LABEL}: {n_staff}"} if n_staff else None
    return {"title": title, "title_xy": (LEFT, TOP), "legend": legend, "root": root,
            "star_legend": star_legend, "star_fill": INK if plain else STAR_FILL,
            "attr_color": INK if plain else ATTR_INK,
            "columns": columns, "boxes": boxes, "spine_y": spine_y,
            "width": LEFT * 2 + width, "height": bottom + LEFT}


BADGE_H = 20
STAFF_LABEL = "on JM's staff"
STAR_R, STAR_FILL = 10, "#f59f00"


def star_xy(b: dict) -> tuple[float, float]:
    """Centre of a box's staff star: straddling its top-LEFT corner (the
    org-size pill has the top-right)."""
    return b["x"] + STAR_R + 6, b["y"]


def star_points(cx: float, cy: float, r: float = STAR_R - 2.5) -> str:
    """SVG polygon points for a five-point star (drawn, so no font is needed)."""
    pts = []
    for i in range(10):
        rr = r if i % 2 == 0 else r * 0.42
        a = math.pi * (-0.5 + i / 5)
        pts.append(f"{cx + rr * math.cos(a):.1f},{cy + rr * math.sin(a):.1f}")
    return " ".join(pts)


def badge_xy(b: dict) -> tuple[float, float, float]:
    """Where a box's org-size pill sits: straddling its top-right corner."""
    bw = 16 + 9 * len(b["org"])
    return b["x"] + b["w"] - bw - 8, b["y"] - BADGE_H / 2, bw


# ── excalidraw ──────────────────────────────────────────────────────────────
def _seed(key: str) -> int:
    return int(hashlib.sha1(key.encode()).hexdigest()[:8], 16)


def _base(kind: str, key: str, x, y, w, h, **kw) -> dict:
    el = {"id": f"{kind}-{hashlib.sha1(key.encode()).hexdigest()[:8]}", "type": kind,
          "x": x, "y": y, "width": w, "height": h, "angle": 0,
          "strokeColor": INK, "backgroundColor": "transparent", "fillStyle": "solid",
          "strokeWidth": 1, "strokeStyle": "solid", "roughness": 0, "opacity": 100,
          "groupIds": [], "frameId": None, "roundness": None, "seed": _seed(key),
          "version": 1, "versionNonce": _seed("n" + key), "isDeleted": False,
          "boundElements": [], "updated": 0, "link": None, "locked": False}
    el.update(kw)
    return el


def _text(key, x, y, w, text, size=16, align="left", container=None, color=INK) -> dict:
    n = text.count("\n") + 1
    return _base("text", key, x, y, w, n * size * 1.25, strokeColor=color, text=text,
                 originalText=text, fontSize=size, fontFamily=2, textAlign=align,
                 verticalAlign="middle" if container else "top", containerId=container,
                 lineHeight=1.25, autoResize=True)


def _boxed(key, x, y, w, h, fill, text, size=16, color=INK, **kw) -> list[dict]:
    rect = _base("rectangle", key, x, y, w, h, backgroundColor=fill,
                 roundness={"type": 3}, **kw)
    n = text.count("\n") + 1
    th = n * size * 1.25
    label = _text("t" + key, x + 8, y + (h - th) / 2, w - 16, text, size, "center", rect["id"], color=color)
    rect["boundElements"] = [{"type": "text", "id": label["id"]}]
    return [rect, label]


def _line(key, x1, y1, x2, y2) -> dict:
    return _base("line", key, x1, y1, abs(x2 - x1), abs(y2 - y1), strokeColor=GREY,
                 points=[[0, 0], [x2 - x1, y2 - y1]], lastCommittedPoint=None,
                 startBinding=None, endBinding=None, startArrowhead=None, endArrowhead=None)


def _star(key: str, cx: float, cy: float, color: str = "") -> list[dict]:
    """A white disc with a gold star on it, centred at (cx, cy)."""
    d = STAR_R * 2
    disc = _base("ellipse", key, cx - STAR_R, cy - STAR_R, d, d, backgroundColor="#ffffff")
    label = _text("t" + key, cx - STAR_R, cy - 9, d, STAR, 14, "center", disc["id"],
                  color=color or STAR_FILL)
    disc["boundElements"] = [{"type": "text", "id": label["id"]}]
    return [disc, label]


def to_excalidraw(lay: dict) -> dict:
    els: list[dict] = []
    tx, ty = lay["title_xy"]
    els.append(_text("title", tx, ty, 700, lay["title"], 28))
    for i, lg in enumerate(lay["legend"]):
        els += _boxed(f"lg{i}", lg["x"], lg["y"], 22, 22, lg["fill"], "")
        els.append(_text(f"lgt{i}", lg["x"] + 30, lg["y"] + 1, len(lg["label"]) * 8, lg["label"]))
    r = lay["root"]
    els += _boxed("root", r["x"], r["y"], r["w"], r["h"], r.get("fill", ROOT_FILL), r["text"], 20)
    mid, sy = r["x"] + r["w"] / 2, lay["spine_y"]
    els.append(_line("stem", mid, r["y"] + r["h"], mid, sy))
    cols = lay["columns"]
    if cols:
        els.append(_line("spine", cols[0]["x"] + COL_W / 2, sy, cols[-1]["x"] + COL_W / 2, sy))
    for i, c in enumerate(cols):
        els.append(_line(f"drop{i}", c["x"] + COL_W / 2, sy, c["x"] + COL_W / 2, c["y"]))
        els.append(_base("rectangle", f"col{i}", c["x"], c["y"], c["w"], c["h"], strokeColor=GREY,
                         strokeStyle="dashed", roundness={"type": 3}))
        els.append(_text(f"colt{i}", c["x"] + PAD, c["y"] + 12, 280, c["title"], 20, color=GREY))
    for i, b in enumerate(lay["boxes"]):
        ac = lay.get("attr_color", ATTR_INK)
        style = {"color": ac, "strokeColor": ac, "strokeStyle": "dashed"} if b.get("attrition") else {}
        els += _boxed(f"p{i}-{b['name']}", b["x"], b["y"], b["w"], b["h"], b["fill"],
                      "\n".join([b["name"]] + b["note"]), **style)
        if b.get("org"):
            bx, by, bw = badge_xy(b)
            els += _boxed(f"n{i}-{b['name']}", bx, by, bw, BADGE_H, "#ffffff", b["org"], 13)
        if b.get("staff"):
            sx, sy_ = star_xy(b)
            els += _star(f"s{i}-{b['name']}", sx, sy_, lay.get("star_fill", ""))
    sl = lay.get("star_legend")
    if sl:
        els += _star("lgstar", sl["x"] + 11, sl["y"] + 11, lay.get("star_fill", ""))
        els.append(_text("lgstart", sl["x"] + 30, sl["y"] + 1, len(sl["label"]) * 8, sl["label"]))
    return {"type": "excalidraw", "version": 2, "source": "tools/f693/org_chart.py",
            "elements": els, "appState": {"viewBackgroundColor": "#ffffff", "gridSize": None},
            "files": {}}


# ── svg ─────────────────────────────────────────────────────────────────────
def to_svg(lay: dict) -> str:
    esc = html.escape
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{lay["width"]:.0f}" height="{lay["height"]:.0f}" '
         f'viewBox="0 0 {lay["width"]:.0f} {lay["height"]:.0f}" font-family="Helvetica, Arial, sans-serif">',
         '<rect width="100%" height="100%" fill="#ffffff"/>']
    tx, ty = lay["title_xy"]
    o.append(f'<text x="{tx}" y="{ty + 26}" font-size="28" fill="{INK}">{esc(lay["title"])}</text>')
    for lg in lay["legend"]:
        o.append(f'<rect x="{lg["x"]}" y="{lg["y"]}" width="22" height="22" rx="5" '
                 f'fill="{lg["fill"]}" stroke="{INK}"/>')
        o.append(f'<text x="{lg["x"] + 30}" y="{lg["y"] + 16}" font-size="16" fill="{INK}">{esc(lg["label"])}</text>')
    r = lay["root"]
    mid, sy = r["x"] + r["w"] / 2, lay["spine_y"]
    cols = lay["columns"]
    o.append(f'<path d="M{mid} {r["y"] + r["h"]} V{sy}" stroke="{GREY}" fill="none"/>')
    if cols:
        o.append(f'<path d="M{cols[0]["x"] + COL_W / 2} {sy} H{cols[-1]["x"] + COL_W / 2}" stroke="{GREY}" fill="none"/>')
    o.append(f'<rect x="{r["x"]}" y="{r["y"]}" width="{r["w"]}" height="{r["h"]}" rx="8" '
             f'fill="{r.get("fill", ROOT_FILL)}" stroke="{INK}"/>')
    o.append(f'<text x="{mid}" y="{r["y"] + r["h"] / 2 + 7}" font-size="20" text-anchor="middle" '
             f'fill="{INK}">{esc(r["text"])}</text>')
    for c in cols:
        o.append(f'<path d="M{c["x"] + COL_W / 2} {sy} V{c["y"]}" stroke="{GREY}" fill="none"/>')
        o.append(f'<rect x="{c["x"]}" y="{c["y"]}" width="{c["w"]}" height="{c["h"]}" rx="8" '
                 f'fill="#ffffff" stroke="{GREY}" stroke-dasharray="6 4"/>')
        o.append(f'<text x="{c["x"] + PAD}" y="{c["y"] + 30}" font-size="20" fill="{GREY}">{esc(c["title"])}</text>')
    for b in lay["boxes"]:
        cx = b["x"] + b["w"] / 2
        ink = lay.get("attr_color", ATTR_INK) if b.get("attrition") else INK
        dash = ' class="attrition" stroke-dasharray="6 4"' if b.get("attrition") else ""
        o.append(f'<rect x="{b["x"]}" y="{b["y"]}" width="{b["w"]}" height="{b["h"]}" rx="8" '
                 f'fill="{b["fill"]}" stroke="{ink}"{dash}/>')
        y = b["y"] + BOX_PAD + 16
        o.append(f'<text x="{cx}" y="{y}" font-size="16" font-weight="bold" text-anchor="middle" '
                 f'fill="{ink}">{esc(b["name"])}</text>')
        for ln in b["note"]:
            y += LINE_H
            o.append(f'<text x="{cx}" y="{y}" font-size="13" text-anchor="middle" fill="{ink}">{esc(ln)}</text>')
        if b.get("org"):
            bx, by, bw = badge_xy(b)
            o.append(f'<rect x="{bx}" y="{by}" width="{bw}" height="{BADGE_H}" rx="10" fill="#ffffff" stroke="{INK}"/>')
            o.append(f'<text x="{bx + bw / 2}" y="{by + 14.5}" font-size="13" font-weight="bold" '
                     f'text-anchor="middle" fill="{INK}">{esc(b["org"])}</text>')
    def star(cx, cy):
        o.append(f'<circle cx="{cx}" cy="{cy}" r="{STAR_R}" fill="#ffffff" stroke="{INK}"/>')
        o.append(f'<polygon class="staff-star" points="{star_points(cx, cy)}" fill="{lay.get("star_fill", STAR_FILL)}"/>')
    for b in lay["boxes"]:      # after every box, so no neighbour paints over a star
        if b.get("staff"):
            star(*star_xy(b))
    sl = lay.get("star_legend")
    if sl:
        star(sl["x"] + 11, sl["y"] + 11)
        o.append(f'<text x="{sl["x"] + 30}" y="{sl["y"] + 16}" font-size="16" fill="{INK}">{esc(sl["label"])}</text>')
    o.append("</svg>")
    return "\n".join(o) + "\n"


# ── files ───────────────────────────────────────────────────────────────────
def chart_paths(d: _dt.date, assets: Path | None = None) -> tuple[Path, Path]:
    base = (assets or ASSETS) / f"{STEM}{d.isoformat()}"
    return base.with_suffix(".excalidraw"), base.with_suffix(".svg")


def newest_svg(assets: Path | None = None) -> Path | None:
    found = sorted((assets or ASSETS).glob(f"{STEM}[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].svg"))
    return found[-1] if found else None


def build(rows: list[dict], d: _dt.date, assets: Path | None = None, *, stem: str = "",
          title: str = "", root: str = "JM", levels: int = 0,
          plain: bool = False) -> tuple[Path, Path]:
    """Write both files from table rows. Returns (excalidraw, svg). The weekly
    stoplight is named by date d; a named chart (stem) is a one-off such as a
    planned org and never becomes "last week's chart". plain writes the
    colourless twin beside it as <name>--plain.*, which newest_svg ignores."""
    kind = "org" if plain else "org stoplight"
    lay = layout(rows, title or f"f693 {kind} | {d.year}.{d.month:02d}.{d.day:02d}", root, levels,
                 plain=plain)
    base = (assets or ASSETS) / (stem or f"{STEM}{d.isoformat()}")
    name = base.name + ("--plain" if plain else "")
    exc, svg = base.with_name(name + ".excalidraw"), base.with_name(name + ".svg")
    exc.parent.mkdir(parents=True, exist_ok=True)
    exc.write_text(json.dumps(to_excalidraw(lay), ensure_ascii=False, indent=1) + "\n")
    svg.write_text(to_svg(lay))
    return exc, svg


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", help="YYYY-MM-DD for the file name and title (default today)")
    ap.add_argument("--doc", default=str(F693_DOC))
    ap.add_argument("--print", action="store_true", dest="show")
    ap.add_argument("--anchor", default=ANCHOR, help="heading whose first table to draw (default: %(default)s)")
    ap.add_argument("--with-groups", default="", metavar="G1,G2",
                    help="put these groups from the ## Current Org table in front (a full rollup)")
    ap.add_argument("--stem", default="", help="file name without extension, for a one-off chart")
    ap.add_argument("--title", default="")
    ap.add_argument("--root", default="JM", help="text of the top box")
    ap.add_argument("--levels", type=int, default=0,
                    help="draw only this many layers below the top box (2 = directs and their directs)")
    ap.add_argument("--plain", action="store_true",
                    help="no colour: white boxes, no status legend; written as <name>--plain.*")
    a = ap.parse_args(argv)
    doc = Path(a.doc).read_text()
    rows = parse_table(doc, a.anchor)
    if not rows:
        print(f"no stoplight table under {a.anchor} in {a.doc}", file=sys.stderr)
        return 1
    if a.with_groups:
        want = [g.strip() for g in a.with_groups.split(",") if g.strip()]
        rows = [r for g in want for r in parse_table(doc) if r["group"] == g] + rows
    if a.show:
        for r in rows:
            print(f'{r["group"]:6} {r["status"]} {r["person"]:16} {r["note"]}')
        return 0
    d = _dt.date.fromisoformat(a.date) if a.date else _dt.date.today()
    exc, svg = build(rows, d, stem=a.stem, title=a.title, root=a.root, levels=a.levels, plain=a.plain)
    print(f"{len(rows)} people → {exc}\n{' ' * (len(str(len(rows))) + 10)}{svg}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
