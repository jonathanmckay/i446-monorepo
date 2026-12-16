"""Tests for tools/del/del.py (pure parts + delegate() against a fake Todoist)."""
import importlib.util
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "lib"))
spec = importlib.util.spec_from_file_location("del_mod", HERE / "del.py")
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)

TODAY = date(2026, 12, 16)
DOC = """intro

## People emoji

blurb

| Person | Emoji | Code | Group | d359 slug |
|---|---|---|---|---|
| Chris St.Amand | 🎮 |  | i9 |  |
| Jessica Tarantino | 🧭 |  | i9 |  |
| Jessica Allen | 📎 |  | i9 | jessica-allen |
| Ian McKibben | 🏢 |  | m5x2 | ian-mckibben |
| Eldon Lei |  | EL | i9 | eldon-lei |
"""
PEOPLE = d.read_people(DOC)


class Fake:
    def __init__(self, tasks):
        self.tasks = {t["id"]: t for t in tasks}
        self.n = 0

    def get(self, tid):
        return self.tasks.get(str(tid))

    def update(self, tid, body):
        t = self.tasks[str(tid)]
        for k, v in body.items():
            if k == "due_date":
                t["due"] = {"date": v, "is_recurring": False}
            else:
                t[k] = v

    def create(self, **kw):
        self.n += 1
        t = {"id": f"new{self.n}", "content": kw["content"], "labels": kw.get("labels") or [],
             "parent_id": kw.get("parent_id"), "description": kw.get("description", ""),
             "due": {"date": kw.get("due_date", ""), "is_recurring": False}}
        self.tasks[t["id"]] = t
        return t

    def children(self, tid):
        return [t for t in self.tasks.values() if t.get("parent_id") == tid]

    def waiting(self):
        return [t for t in self.tasks.values() if "waiting" in t.get("labels", []) and not t.get("checked")]


def task(**kw):
    base = {"id": "p1", "content": "Jan 4 data eng handover (30) [60]", "labels": ["i9"], "parent_id": None,
            "description": "", "due": {"date": "2026-12-16", "is_recurring": False}}
    base.update(kw)
    return base


def eldon():
    return next(p for p in PEOPLE if p["code"] == "EL")


def test_people_and_lookup():
    assert len(PEOPLE) == 5
    assert d.find_person("EL", PEOPLE)[0]["name"] == "Eldon Lei"
    assert d.find_person("el", PEOPLE)[0]["name"] == "Eldon Lei"
    assert d.find_person("🎮", PEOPLE)[0]["name"] == "Chris St.Amand"
    assert d.find_person("chris", PEOPLE)[0]["name"] == "Chris St.Amand"
    assert len(d.find_person("jessica", PEOPLE)) == 2          # ambiguous: the caller asks
    assert d.find_person("zz", PEOPLE) == []
    assert d.marker_of(eldon()) == ">EL"


def test_parse_args():
    a = d.parse_args("jc>EL 14", TODAY)
    assert (a["mode"], a["row"], a["who"], a["check"]) == ("delegate", "jc", "EL", date(2026, 12, 30))
    assert d.parse_args("jc>EL", TODAY)["check"] == date(2026, 12, 23)
    assert d.parse_args("jc>🎮 12/30", TODAY)["check"] == date(2026, 12, 30)
    assert d.parse_args("jc>EL 1/4", TODAY)["check"] == date(2027, 1, 4)      # rolls into next year
    a = d.parse_args("jc>EL 14 by 1/4", TODAY)
    assert a["deadline"] == date(2027, 1, 4) and a["check"] == date(2026, 12, 30)
    a = d.parse_args("jc 7", TODAY)
    assert (a["mode"], a["row"], a["who"]) == ("recheck", "jc", "")
    a = d.parse_args(">EL draft the handover doc [60] 14", TODAY)
    assert (a["mode"], a["text"], a["check"]) == ("new", "draft the handover doc [60]", date(2026, 12, 30))
    assert d.parse_args(">EL", TODAY)["mode"] == "list" and d.parse_args("", TODAY)["mode"] == "list"
    assert d.parse_args("jc>EL soon", TODAY)["error"]


def test_strip_marker():
    assert d.strip_marker(">EL do it [5]", PEOPLE) == ("do it [5]", eldon())
    s, who = d.strip_marker("🎮 do it", PEOPLE)
    assert s == "do it" and who["name"] == "Chris St.Amand"
    assert d.strip_marker("PR review", PEOPLE) == ("PR review", None)


def test_delegate_creates_follow_up_and_bumps():
    api = Fake([task()])
    r = d.delegate(api, api.get("p1"), eldon(), PEOPLE, date(2026, 12, 30), None, TODAY, False)
    p = api.get("p1")
    assert r["mode"] == "delegated"
    assert p["content"] == ">EL Jan 4 data eng handover (30) [70]"
    assert p["due"]["date"] == "2026-12-30" and "grp" in p["labels"]
    assert "del: Eldon Lei (>EL) · asked 2026-12-16 · check 1" in p["description"]
    kid = api.get(r["follow_up"])
    assert kid["content"] == "follow up with Eldon (5) [10]" and kid["parent_id"] == "p1"
    assert kid["labels"] == ["waiting", "d359/eldon-lei", "i9"] and kid["due"]["date"] == "2026-12-30"


def test_rerun_with_open_follow_up_only_moves_dates():
    api = Fake([task()])
    d.delegate(api, api.get("p1"), eldon(), PEOPLE, date(2026, 12, 30), None, TODAY, False)
    r = d.delegate(api, api.get("p1"), eldon(), PEOPLE, date(2027, 1, 6), None, TODAY, False)
    assert r["mode"] == "moved" and len(api.children("p1")) == 1
    assert api.get("p1")["content"] == ">EL Jan 4 data eng handover (30) [70]"       # no second +10
    assert api.children("p1")[0]["due"]["date"] == "2027-01-06"


def test_next_check_after_follow_up_closed():
    api = Fake([task()])
    r = d.delegate(api, api.get("p1"), eldon(), PEOPLE, date(2026, 12, 30), None, TODAY, False)
    api.get(r["follow_up"])["checked"] = True
    api.get("p1")["content"] = ">EL Jan 4 data eng handover (30) [60]"                # the pay took 10 off
    r2 = d.delegate(api, api.get("p1"), eldon(), PEOPLE, date(2027, 1, 6), None, date(2026, 12, 30), False)
    assert r2["mode"] == "delegated" and r2["check_no"] == 2
    assert api.get("p1")["content"].endswith("[70]")
    assert "asked 2026-12-16 · check 2" in api.get("p1")["description"]


def test_m5x2_follow_up_opts_out_of_hub():
    assert d.child_labels(["m5x2", "grp", "1neon"], "ian-mckibben") == ["waiting", "d359/ian-mckibben", "m5x2", "nohub"]


def test_input_is_marked_in_place_and_recurring_refused():
    api = Fake([task(parent_id="g1")])
    r = d.delegate(api, api.get("p1"), eldon(), PEOPLE, date(2026, 12, 30), None, TODAY, False)
    assert r["mode"] == "in_place" and api.children("p1") == []
    assert api.get("p1")["content"] == ">EL Jan 4 data eng handover (30) [60]"
    assert {"waiting", "d359/eldon-lei"} <= set(api.get("p1")["labels"])
    api = Fake([task(due={"date": "2026-12-16", "is_recurring": True})])
    assert d.delegate(api, api.get("p1"), eldon(), PEOPLE, date(2026, 12, 30), None, TODAY, False)["status"] == "error"


def test_redelegating_swaps_the_marker():
    api = Fake([task(content="🎮 handover [60]")])
    d.delegate(api, api.get("p1"), eldon(), PEOPLE, date(2026, 12, 30), None, TODAY, False)
    assert api.get("p1")["content"] == ">EL handover [70]"


def test_section_placement_and_roundtrip():
    opens = [{"id": "p1", "name": "handover", "asked": "W 12/16", "next": "W 12/30", "deadline": "", "checks": "1"}]
    sec = d.render_section(opens, [])
    text = '---\ntitle: "Eldon Lei"\nupdated: 2026-12-15\n---\n\n## About\nprofile\n\n## 2026.12.15\nnotes\n'
    out = d.place_section(text, sec)
    assert out.index("## About") < out.index("## Delegated") < out.index("## 2026.12.15")
    again = d.place_section(out, d.render_section(opens, ["| old | M 11/02 | F 11/20 | 18 | 2 |"]))
    assert again.count("## Delegated") == 1 and "**Landed**" in again
    rows, landed = d.parse_section(again)
    assert rows == [{"id": "p1", "name": "handover", "asked": "W 12/16"}] and len(landed) == 1
    bare = "---\ntitle: x\n---\n\n---\n2026.12.15\nnotes\n"                           # ben-arai style: rule + bare date
    out = d.place_section(bare, sec)
    assert out.index("## Delegated") < out.index("2026.12.15") and out.startswith("---\ntitle: x\n---\n")


def test_display_name_and_short():
    assert d.display_name(">EL Jan 4 handover (30) [70] [(link)](http://x)", PEOPLE) == "Jan 4 handover"
    assert d.short("2026-12-24") == "K 12/24"
