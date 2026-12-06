"""Excel "Place in Cell" pictures, cell by cell (JM 2026-12-06, the 2s sheets).

openpyxl reads an in-cell picture as #VALUE!: the image is a rich value, not a
drawing. The chain inside the package:

  sheetN.xml  <c r="N5" vm="7">           value-metadata index (1-based)
  metadata.xml valueMetadata bk[6] rc v   → futureMetadata XLRICHVALUE bk[v] rvb i
  richData/rdrichvalue.xml rv[i]          → _rvRel:LocalImageIdentifier k
  richData/richValueRel.xml rel[k] r:id   → _rels → ../media/imageX.png

Regex over the XML, not ElementTree: the parts mix prefixed namespaces that
stripped-namespace parsing trips on. Python 3.9-clean.
"""
from __future__ import annotations

import re
import zipfile


def _read(z: zipfile.ZipFile, name: str) -> str:
    try:
        return z.read(name).decode("utf-8")
    except KeyError:
        return ""


def sheet_parts(z: zipfile.ZipFile) -> dict:
    """{sheet name: 'xl/worksheets/sheetN.xml'}."""
    wb = _read(z, "xl/workbook.xml")
    rels = {}
    for tag in re.findall(r"<Relationship [^>]+>", _read(z, "xl/_rels/workbook.xml.rels")):
        rid = re.search(r'Id="([^"]+)"', tag)
        tgt = re.search(r'Target="([^"]+)"', tag)
        if rid and tgt:
            rels[rid.group(1)] = "xl/" + tgt.group(1).lstrip("/").replace("xl/", "", 1)
    out = {}
    for tag in re.findall(r"<sheet [^>]+>", wb):
        name = re.search(r'name="([^"]+)"', tag)
        rid = re.search(r'r:id="([^"]+)"', tag)
        if name and rid and rid.group(1) in rels:
            out[_unescape(name.group(1))] = rels[rid.group(1)]
    return out


def _unescape(s: str) -> str:
    return s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'")


def cell_images(z: zipfile.ZipFile, sheet_xml: str) -> dict:
    """{cell ref: media part name} for one worksheet part."""
    md = _read(z, "xl/metadata.xml")
    if not md:
        return {}
    types = re.findall(r'<metadataType name="([^"]+)"', md)
    fut_block = re.search(r'<futureMetadata name="XLRICHVALUE".*?</futureMetadata>', md, re.S)
    fut = [int(i) for i in re.findall(r'rvb i="(\d+)"', fut_block.group())] if fut_block else []
    vblock = re.search(r"<valueMetadata.*?</valueMetadata>", md, re.S)
    vm = []
    for t, v in re.findall(r'<rc t="(\d+)" v="(\d+)"/>', vblock.group() if vblock else ""):
        ok = types[int(t) - 1] == "XLRICHVALUE" and int(v) < len(fut)
        vm.append(fut[int(v)] if ok else None)
    st = _read(z, "xl/richData/rdrichvaluestructure.xml")
    structs = [re.findall(r'<k n="([^"]+)"', s) for s in re.findall(r"<s [^>]*>(.*?)</s>", st, re.S)]
    rvals = [dict(zip(structs[int(s)], re.findall(r"<v[^>]*>(.*?)</v>", body)))
             for s, body in re.findall(r'<rv s="(\d+)">(.*?)</rv>', _read(z, "xl/richData/rdrichvalue.xml"), re.S)]
    rel_ids = re.findall(r'r:id="([^"]+)"', _read(z, "xl/richData/richValueRel.xml"))
    rels = {}
    for tag in re.findall(r"<Relationship [^>]+>", _read(z, "xl/richData/_rels/richValueRel.xml.rels")):
        rels[re.search(r'Id="([^"]+)"', tag).group(1)] = re.search(r'Target="([^"]+)"', tag).group(1)
    out = {}
    for ref, vmi in re.findall(r'<c r="([A-Z]+\d+)"[^>]*?\svm="(\d+)"', _read(z, sheet_xml)):
        i = int(vmi) - 1
        rvi = vm[i] if 0 <= i < len(vm) else None
        if rvi is None or rvi >= len(rvals):
            continue
        k = rvals[rvi].get("_rvRel:LocalImageIdentifier")
        if k is None or int(k) >= len(rel_ids) or rel_ids[int(k)] not in rels:
            continue
        out[ref] = "xl/" + rels[rel_ids[int(k)]].replace("../", "")
    return out


def split_ref(ref: str) -> tuple:
    """'AB12' → ('AB', 12)."""
    m = re.fullmatch(r"([A-Z]+)(\d+)", ref)
    return m.group(1), int(m.group(2))
