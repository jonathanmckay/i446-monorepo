#!/usr/bin/env python3
"""/1f693 survey: pure parts (spec parsing, task content, doc entry insertion)."""
import datetime as dt
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
_SPEC = importlib.util.spec_from_file_location("f693_form", HERE / "1f693.py")
m = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(m)


def test_parse_task_spec_defaults_and_overrides():
    assert m.parse_task_spec("call about rampdown") == ("call about rampdown", 15, 10)
    assert m.parse_task_spec("4 week checkin (30) [25]") == ("4 week checkin", 30, 25)
    assert m.parse_task_spec("[5] ping HR (5)") == ("ping HR", 5, 5)


def test_task_content_prefix_initials_upper():
    assert m.task_content("lr", "do a 4 week checkin") == "f693 LR: do a 4 week checkin (15) [10]"
    assert m.task_content("", "ask HR cabal (5) [3]") == "f693 ask HR cabal (5) [3]"


def test_clean_slots_drops_blank_rows_keeps_order():
    slots = [{"initials": "a", "task": ""}, {"initials": "jl", "task": " x "}, {"task": "y"}]
    assert m.clean_slots(slots) == [{"initials": "JL", "task": "x"}, {"initials": "", "task": "y"}]


def test_render_entry_and_insert_under_current_org():
    d = dt.date(2026, 10, 19)
    entry = m.render_entry([{"initials": "GI", "task": "find tutor (20)"}], d)
    assert entry.startswith("10.19\n")
    assert "paste the org screenshot" not in entry and "/1f693 stoplight" not in entry
    assert "* f693 GI: find tutor (20) [10]" in entry
    doc = "---\ntitle: x\n---\nintro\n\n## Current Org\n\n10.12\n![[old.png]]\n\n## Other\n"
    out = m.insert_entry(doc, entry)
    assert out.index("10.19") < out.index("10.12"), "newest entry goes first"
    assert out.index("## Current Org") < out.index("10.19")
    assert out.count("## Current Org") == 1 and "## Other" in out


def test_render_entry_without_todos_notes_none():
    assert "_(none recorded)_" in m.render_entry([])


def test_insert_entry_appends_anchor_when_missing():
    out = m.insert_entry("just text\n", "10.19\nx\n")
    assert "## Current Org\n\n10.19" in out


def test_dry_run_from_json_writes_nothing(tmp_path):
    f = tmp_path / "s.json"
    f.write_text(json.dumps([{"initials": "ab", "task": "thing (10) [5]"}, {"initials": "", "task": ""}]))
    before = m.F693_DOC.read_text() if m.F693_DOC.exists() else None
    r = subprocess.run([sys.executable, str(HERE / "1f693.py"), "--from-json", str(f), "--dry-run"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert "todoist: f693 AB: thing (10) [5]" in r.stdout
    assert "--- f693.md entry ---" in r.stdout
    after = m.F693_DOC.read_text() if m.F693_DOC.exists() else None
    assert before == after


def test_roster_reads_newest_stoplight_skips_tbh():
    doc = ("intro\n\n## Current Org\n\n12.01\n\n**Stoplight:**\n\n"
           "| Group | Person | Status | Note |\n|---|---|---|---|\n"
           "| LX | Gi | 🟢 | |\n| XBOX | Agentic CoS | ⚪ | TBH |\n| XBOX | Eldon Lei | 🟠 | |\n\n"
           "**Next steps:**\n\n11.24\n| Group | Person | Status | Note |\n|---|---|---|---|\n| X | Old Person | 🟢 | |\n")
    assert m.roster(doc) == [("Gi", "🟢"), ("Eldon", "🟠")]
    rows = m.prefill_slots(doc)
    assert rows[:2] == [("Gi", "🟢"), ("Eldon", "🟠")] and len(rows) == m.SLOTS


def test_roster_live_doc_has_one_row_per_person():
    doc = (Path.home() / "vault/h335/f693/f693.md")
    if not doc.exists():
        return
    names = [w for w, _ in m.roster(doc.read_text())]
    assert len(names) == len(set(names)), names


def test_token_from_config_file_not_did_fast_source(tmp_path, monkeypatch):
    # 2026-12-10: did-fast stopped hard-coding the token on 11-08; scraping its
    # source broke every save for a month. The token comes from the file.
    f = tmp_path / "token"
    f.write_text("abc123\n")
    monkeypatch.setattr(m, "TOKEN_FILE", f)
    assert m._todoist_token() == "abc123"
    monkeypatch.setattr(m, "TOKEN_FILE", tmp_path / "missing")
    monkeypatch.setenv("TODOIST_TOKEN", "envtok")
    assert m._todoist_token() == "envtok"


# ── 2026-12-15: "mark green" is a status change for the chart, not a todo ───
TABLE_DOC = ("intro\n\n## Current Org\n\n12.10\n\n**Stoplight:**\n\n"
             "| Group | Person | Status | Note |\n|---|---|---|---|\n"
             "| LX | Gi | 🟡 | 12.10: unhappy |\n"
             "| m5x2 | LX | 🟡 | |\n"
             "| m5x2 | Andi | 🟢 | reports to LX |\n"
             "| XBOX | Agentic CoS | ⚪ | TBH |\n"
             "| XBOX | Jessica Allen | 🟢 | |\n"
             "| XBOX | Ben Arai | 🟢 | |\n\n**Next steps:**\n")
WEEK = [{"initials": "GI", "task": "Mark green. Louisa met with her. (15) [10]"},
        {"initials": "LX", "task": "Mark as orange. Took offense | work 1:1"},
        {"initials": "JESSICA", "task": "Mark as yellow, it was better to have Kiki"},
        {"initials": "ANDI", "task": "7 leases last week (20) [5]"},
        {"initials": "NOBODY", "task": "mark red. not on the table"}]


def test_split_directive_reads_the_colour_and_keeps_the_rest():
    assert m.split_directive("Mark green. Louisa met with her.") == ("🟢", "Louisa met with her.")
    assert m.split_directive("mark as ORANGE: took offense") == ("🟠", "took offense")
    assert m.split_directive("Mark as yellow, better with Kiki") == ("🟡", "better with Kiki")
    assert m.split_directive("🔴 still not responding") == ("🔴", "still not responding")
    assert m.split_directive("mark grey") == ("⚪", "")
    # an ordinary todo that merely mentions a colour or the word mark
    assert m.split_directive("talk to Mark about the green team") == (None, "talk to Mark about the green team")
    assert m.split_directive("marketing review") == (None, "marketing review")


def test_mark_rows_recolour_the_table_and_are_not_tasks():
    d = dt.date(2026, 12, 14)
    import org_chart
    tasks, rows = m.plan_week(m.clean_slots(WEEK), org_chart.parse_table(TABLE_DOC), d)
    assert tasks == [3, 4], "only the plain todo and the directive about nobody on the table"
    by = {r["person"]: r for r in rows}
    assert (by["Gi"]["status"], by["Gi"]["note"]) == ("🟢", "12.14: Louisa met with her.")
    assert by["LX"]["status"] == "🟠" and by["Jessica Allen"]["status"] == "🟡"
    assert by["Andi"]["status"] == "🟢" and by["Andi"]["note"] == "12.14: 7 leases last week"
    assert by["Andi"]["boss"] == "LX", "the weekly note must not erase who she reports to"
    assert (by["Ben Arai"]["status"], by["Ben Arai"]["note"]) == ("🟢", ""), "no row: carried forward"
    assert [r["person"] for r in rows] == ["Gi", "LX", "Andi", "Agentic CoS", "Jessica Allen", "Ben Arai"]


def test_entry_carries_the_table_embeds_the_chart_and_lists_only_todos(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "CHART_DIR", tmp_path)
    d = dt.date(2026, 12, 14)
    entry = m.render_entry(WEEK, d, TABLE_DOC)
    assert "![[h335--f693-org-stoplight--2026-12-14.svg]]" in entry
    assert "(../../z_asts/h335--f693-org-stoplight--2026-12-14.excalidraw)" in entry
    assert "| LX | Gi | 🟢 | 12.14: Louisa met with her. |  |" in entry
    assert "| m5x2 | Andi | 🟢 | 12.14: 7 leases last week | LX |" in entry
    assert "Took offense / work 1:1" in entry, "a | in free text must not split the table row"
    steps = entry.split("**Next steps:**")[1]
    assert "f693 ANDI: 7 leases last week (20) [5]" in steps and "f693 NOBODY: mark red" in steps
    assert "Mark green" not in steps and "Mark as orange" not in steps and "Kiki" not in steps
    # next week's form still finds one row per person in the new table
    doc = m.insert_entry(TABLE_DOC, entry)
    assert m.roster(doc) == [("Gi", "🟢"), ("LX", "🟠"), ("Andi", "🟢"), ("Jessica", "🟡"), ("Ben", "🟢")]


def test_save_from_json_files_no_task_for_mark_rows_and_draws_the_chart(tmp_path, monkeypatch):
    doc = tmp_path / "f693.md"
    doc.write_text(TABLE_DOC)
    filed = []
    monkeypatch.setattr(m, "F693_DOC", doc)
    monkeypatch.setattr(m, "CHART_DIR", tmp_path / "z_asts")
    monkeypatch.setattr(m, "_todoist_token", lambda: "tok")
    monkeypatch.setattr(m, "create_task", lambda content, tok: filed.append(content) or "id")
    monkeypatch.setattr(m.form_detach, "hdr", lambda *a, **k: None)
    f = tmp_path / "week.json"
    f.write_text(json.dumps(WEEK))
    assert m.main(["--from-json", str(f), "--no-browser", "--no-mark", "--no-launch"]) == 0
    assert filed == ["f693 ANDI: 7 leases last week (20) [5]", "f693 NOBODY: mark red. not on the table (15) [10]"]
    today = dt.date.today().isoformat()
    exc = tmp_path / "z_asts" / f"h335--f693-org-stoplight--{today}.excalidraw"
    svg = exc.with_suffix(".svg")
    assert exc.exists() and svg.exists() and svg.name in doc.read_text()
    els = json.loads(exc.read_text())["elements"]
    gi = next(e for e in els if e["type"] == "text" and e["text"].startswith("Gi"))
    box = next(e for e in els if e["id"] == gi["containerId"])
    assert box["backgroundColor"] == "#b2f2bb", "Gi was yellow, the form marked her green"


def test_old_pending_file_without_a_task_list_still_files_every_slot(tmp_path, monkeypatch):
    filed = []
    monkeypatch.setattr(m, "_todoist_token", lambda: "tok")
    monkeypatch.setattr(m, "create_task", lambda content, tok: filed.append(content) or "id")
    monkeypatch.setattr(m.dtd_hide, "unhide_card", lambda: None)
    f = tmp_path / "pending.json"
    f.write_text(json.dumps({"date": "2026-12-10", "slots": [{"initials": "AB", "task": "x"},
                 {"initials": "CD", "task": "y"}], "created": [0], "doc_done": True, "no_mark": True}))
    assert m.run_saved(f) == 0
    assert filed == ["f693 CD: y (15) [10]"], "index 1 still means the second slot"
