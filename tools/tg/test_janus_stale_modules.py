"""Bug 2026-12-06: janus's idle self-restart only watched janus.py, so the hcb
tab's "Thursday is K" fix in neon_tabs.py never reached a janus started the
day before. Imported monorepo modules now count as stale too."""
import importlib.util
import os
import sys
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load():
    spec = importlib.util.spec_from_file_location("janus_stale_mods", HERE / "janus.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


def test_an_edited_imported_module_makes_janus_stale(tmp_path, monkeypatch):
    j = _load()
    f = tmp_path / "neon_fake.py"
    f.write_text("x = 1\n")
    mod = types.ModuleType("neon_fake")
    mod.__file__ = str(f)
    monkeypatch.setitem(sys.modules, "neon_fake", mod)
    monkeypatch.setattr(j, "_MONO_ROOT", str(tmp_path.resolve()))
    monkeypatch.setattr(j, "_MOD_MTIMES", {})
    assert j._module_is_stale() is False          # first sight records the mtime
    t = os.stat(f).st_mtime + 10
    os.utime(f, (t, t))
    assert j._module_is_stale() is True
