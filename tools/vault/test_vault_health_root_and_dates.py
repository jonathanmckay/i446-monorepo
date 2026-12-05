"""2026-10-24 style-guide additions: the vault root holds only folders,
CLAUDE.md and dotfiles; dates in filenames are YYYY-MM-DD / YYYY-MM / YYYY-qN."""
import importlib.util
import sys
from pathlib import Path

_s = importlib.util.spec_from_file_location("vh_rd", Path(__file__).parent / "vault_health.py")
vh = importlib.util.module_from_spec(_s); sys.modules["vh_rd"] = vh; _s.loader.exec_module(vh)


def test_root_flags_stray_files_only(tmp_path):
    (tmp_path / "CLAUDE.md").write_text("x")
    (tmp_path / ".gitignore").write_text("x")
    (tmp_path / "h335").mkdir()
    assert vh.check_root(tmp_path).status == "ok"
    (tmp_path / "pc-stores-windows.md").write_text("x")
    f = vh.check_root(tmp_path)
    assert f.status == "warn" and f.review and f.detail == ["vault/pc-stores-windows.md"]


def test_filename_date_shapes():
    bad = ["notice-a627-2-92018", "call-20180731", "pfs-2022q1", "travel-breaks-08-2024"]
    good = ["a627-non-compliance-2018-02-09", "qz12-pfs-2022-q1", "f694-checklist-2026-07",
            "2026.04.30-build-order", "2026-05-13-retention", "2016-02-24"]
    assert all(vh._BAD_DATE_RE.search(n) for n in bad)
    assert not any(vh._BAD_DATE_RE.search(n) for n in good)


def test_root_audits_home_layout(tmp_path):
    vault, home = tmp_path / "vault", tmp_path / "home"
    vault.mkdir(); home.mkdir()
    for d in ("vault", "files", "code", "Library", ".config"):
        (home / d).mkdir()
    (home / "bin").symlink_to(home / "code")
    assert vh.check_root(vault, home).status == "ok"
    (home / "dead").symlink_to(home / "nope")
    (home / "old-backup-20260101").mkdir()
    (home / "neon.xlsx").write_text("x")
    (home / "repo").mkdir(); (home / "repo" / ".git").mkdir()
    (home / "notes.md").write_text("x")
    d = vh.check_root(vault, home).detail
    assert any(s.startswith("~/dead → broken symlink") for s in d)
    assert any(s.startswith("~/old-backup-20260101 → ~/.to-delete/") for s in d)
    assert "~/neon.xlsx → OneDrive (Excel lives there)" in d
    assert "~/repo → ~/code/" in d and "~/notes.md → ~/vault/<domain>/" in d


def test_sweep_moves_stray_and_conflict_notes_into_the_inbox(tmp_path):
    import os, time
    v = tmp_path
    (v / "z_ibx").mkdir(); (v / "g245").mkdir(); (v / ".obsidian").mkdir()
    inbox = v / "z_ibx/new-notes.md"; inbox.write_text("note: DO NOT delete this doc. <> notes to AI\n\nexisting block\n")
    (v / "CLAUDE.md").write_text("rules")
    (v / "Untitled.md").write_text("")
    (v / "Untitled 1.md").write_text("call the roofer\n")
    (v / "fresh.md").write_text("still typing")
    (v / "photo.png").write_bytes(b"x")
    (v / "g245/meta.md").write_text("# 0g\n- a\n- b\n")
    (v / "g245/meta.sync-conflict-20261130-152742-D6XJHOP.md").write_text("# 0g\n- a\n- c is new\n")
    (v / "g245/same.md").write_text("x\ny\n")
    (v / "g245/same.sync-conflict-20261130-152742-D6XJHOP.md").write_text("y\n\nx\n")
    (v / "g245/gone.sync-conflict-20261130-152742-D6XJHOP.md").write_text("only copy\n")
    (v / ".obsidian/workspace.sync-conflict-20261205-060023-D6XJHOP.json").write_text("{}")
    (v / ".obsidian/app.sync-conflict-20261205-060023-D6XJHOP.json").write_text("{}")
    (v / ".ai-transcripts").mkdir(); (v / ".hidden").mkdir()
    (v / ".ai-transcripts/t.md").write_text("a\n")
    (v / ".ai-transcripts/t.sync-conflict-20261011-192431-D6XJHOP.md").write_text("b\n")
    (v / ".hidden/h.md").write_text("a\n")
    (v / ".hidden/h.sync-conflict-20261011-192431-D6XJHOP.md").write_text("b\n")
    (v / "g245/big.md").write_text("x\n")
    (v / "g245/big.sync-conflict-20261011-192431-D6XJHOP.md").write_text("\n".join(f"l{i}" for i in range(41)))
    bin_ = tmp_path.parent / (tmp_path.name + "-trash")
    now = time.time() + 2 * 3600
    os.utime(v / "fresh.md", (now, now))
    assert vh.sweep_notes(v, now=now, dry=True, trash=bin_) and not bin_.exists() and (v / "Untitled.md").exists() and "roofer" not in inbox.read_text()
    plain = vh.sweep_notes(v, now=now, dry=True, trash=bin_)
    assert not any(".obsidian" in s or ".ai-transcripts" in s for s in plain)      # junk copies only on request
    done = vh.sweep_notes(v, now=now, trash=bin_, junk=True)
    assert "deleted empty Untitled.md" in done and "moved Untitled 1.md into new-notes" in done
    left = sorted(p.name for p in v.iterdir() if p.is_file())
    assert left == ["CLAUDE.md", "fresh.md", "photo.png"]
    txt = inbox.read_text()
    assert txt.startswith("note: DO NOT delete this doc. <> notes to AI\n\nexisting block")
    assert "<stray note from the vault root: Untitled 1.md>\ncall the roofer\n" in txt
    assert "<sync-conflict leftovers from g245/meta.md:" in txt and txt.rstrip().endswith("- c is new") and "- a\n- c" not in txt
    assert sorted(p.name for p in (v / "g245").iterdir()) == ["big.md", "big.sync-conflict-20261011-192431-D6XJHOP.md", "gone.md", "meta.md", "same.md"]
    assert (v / "g245/gone.md").read_text() == "only copy\n" and (v / "g245/meta.md").read_text() == "# 0g\n- a\n- b\n"
    assert [p.name for p in (v / ".obsidian").iterdir()] == ["app.sync-conflict-20261205-060023-D6XJHOP.json"]
    assert [p.name for p in (v / ".ai-transcripts").iterdir()] == ["t.md"] and len(list((v / ".hidden").iterdir())) == 2
    assert "l40" not in txt and "Untitled.md" in {p.name for p in bin_.iterdir()} and len(list(bin_.iterdir())) == 6
    assert vh.sweep_notes(v, now=now, trash=bin_) == []
    f = vh.check_root(v, swept=done)
    assert f.status == "warn" and "moved Untitled 1.md into new-notes" in f.fixed and "deleted 2 generated conflict copies" in f.fixed
