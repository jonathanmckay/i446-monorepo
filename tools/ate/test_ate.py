"""JM 2026-09-17: "Can we make that a batch write or something a little more
atomic?" — a Ctrl-C two seconds into the old 3+N-append /ate left the name
and kcal written and the protein/groups missing. Now one batch request."""
import importlib.util
import signal
import sys
import types
from pathlib import Path

import pytest

HERE = Path(__file__).parent


def _load():
    spec = importlib.util.spec_from_file_location("ate_t", HERE / "ate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_parse_groups_accepts_the_loose_skill_syntax():
    m = _load()
    assert m.parse_groups("{wtr, flx x 2, vegetables x 2, grain, beans, spice}") == \
        [("wtr", 1), ("fx", 2), ("vg", 2), ("g", 1), ("bn", 1), ("sp", 1)]
    assert m.parse_groups("(berries 3, grains 1)") == [("br", 3), ("g", 1)]
    assert m.parse_groups("br:3, flax x2") == [("br", 3), ("fx", 2)]
    assert m.parse_groups(None) == [] and m.parse_groups("") == []


def test_parse_groups_count_first_and_fractional():
    """2026-09-25: typed as '(.5 wtr,3 bean,nt,3 vegetable, flax)' and rejected
    with 'unrecognised group item'. Count-first is how the user actually
    writes it; half a glass of water is a legitimate fraction."""
    m = _load()
    assert m.parse_groups("(.5 wtr,3 bean,nt,3 vegetable, flax)") == \
        [("wtr", 0.5), ("bn", 3), ("nt", 1), ("vg", 3), ("fx", 1)]
    assert m.parse_groups("2 x flax, wtr 1.5") == [("fx", 2), ("wtr", 1.5)]
    assert m.parse_groups("bean 3") == [("bn", 3)]   # trailing-count form unchanged
    with pytest.raises(ValueError):
        m.parse_groups("plutonium 2")


def test_eval_num_handles_arithmetic_and_rejects_code():
    m = _load()
    assert m.eval_num("60+40+250+200") == 550
    assert m.eval_num("4+1+9+10") == 24
    assert m.eval_num(None) is None and m.eval_num(" ") is None
    with pytest.raises(ValueError):
        m.eval_num("__import__('os')")


def _fake_neon(monkeypatch, m, calls):
    band = {"branch": "辰", "hours": "08:00-09:59", "cols": ["AN", "AO", "AP"]}
    cols = types.SimpleNamespace(
        hcbi_band=lambda h: band, hcbi_band_by_branch=lambda b: band,
        daily_dozen_col=lambda ab: {"wtr": "O", "fx": "K", "vg": "J", "g": "L", "bn": "E", "sp": "N"}[ab],
        col=lambda sheet, h: {"cal": "U", "0s": "T"}[h])
    excel = types.SimpleNamespace(
        is_queued=lambda r: bool(isinstance(r, dict) and r.get("queued")),
        batch_append=lambda sheet, items, **kw: calls.append(("batch", sheet, items, kw)) or {"ok": True, "row": 258},
        append=lambda *a, **k: calls.append(("append", a, k)),
        read=lambda sheet, col, **kw: {"value": {"U": "800", "T": ""}[col]},
        write=lambda sheet, col, **kw: calls.append(("write", col, kw)))
    monkeypatch.setitem(sys.modules, "neon", types.SimpleNamespace(cols=cols, excel=excel))
    monkeypatch.setitem(sys.modules, "neon.cols", cols)
    monkeypatch.setitem(sys.modules, "neon.excel", excel)
    return band


def test_main_sends_exactly_one_batch_and_never_single_appends(monkeypatch, capsys):
    m = _load()
    calls = []
    _fake_neon(monkeypatch, m, calls)
    rc = m.main(["--name", "flax x2 + huevos rancheros + mocha", "--kcal", "60+40+250+200",
                 "--protein", "4+1+9+10", "--groups", "{wtr, flx x 2, vegetables x 2, grain, beans, spice}",
                 "--date", "9/17"])
    assert rc == 0
    kinds = [c[0] for c in calls]
    assert kinds.count("batch") == 1 and "append" not in kinds
    _, sheet, items, kw = calls[0]
    assert sheet == "hcbi" and kw["date"] == "9/17"
    assert items[:3] == [{"col": "AN", "value": ", flax x2 + huevos rancheros + mocha"},
                         {"col": "AO", "value": "+550"}, {"col": "AP", "value": "+24"}]
    assert [(i["col"], i["value"]) for i in items[3:]] == \
        [("O", "+1"), ("K", "+2"), ("J", "+2"), ("L", "+1"), ("E", "+1"), ("N", "+1")]
    # tier: 800 kcal → 10, T was blank → written
    assert ("write", "T", {"date": "9/17", "value": "10", "src": "ate-tier"}) in calls
    out = capsys.readouterr().out
    assert "row 258" in out and "+10 tracking pts" in out


def test_skip_food_writes_only_groups(monkeypatch):
    m = _load()
    calls = []
    _fake_neon(monkeypatch, m, calls)
    assert m.main(["--skip-food", "--groups", "flax 2", "--date", "9/17"]) == 0
    items = calls[0][2]
    assert items == [{"col": "K", "value": "+2"}]


def test_sigint_is_ignored_during_the_batch_and_restored_after(monkeypatch):
    m = _load()
    seen = {}

    def batch(sheet, items, **kw):
        seen["handler"] = signal.getsignal(signal.SIGINT)
        return {"ok": True, "row": 1}
    calls = []
    _fake_neon(monkeypatch, m, calls)
    sys.modules["neon"].excel.batch_append = batch
    sys.modules["neon.excel"].batch_append = batch
    before = signal.getsignal(signal.SIGINT)
    assert m.main(["--name", "x", "--kcal", "1", "--protein", "0", "--date", "9/17"]) == 0
    assert seen["handler"] is signal.SIG_IGN
    assert signal.getsignal(signal.SIGINT) is before


def test_dry_run_writes_nothing(monkeypatch, capsys):
    m = _load()
    calls = []
    _fake_neon(monkeypatch, m, calls)
    assert m.main(["--name", "x", "--kcal", "1", "--dry-run", "--date", "9/17"]) == 0
    assert calls == []
    assert '"AN"' in capsys.readouterr().out


def test_a_queued_batch_is_a_saved_entry_not_an_error(monkeypatch, capsys):
    """2026-11-29: a queued reply exited 1 with "batch write failed", and the
    rerun it invited logged the meal twice once the queue drained."""
    m = _load()
    calls = []
    _fake_neon(monkeypatch, m, calls)
    sys.modules["neon.excel"].batch_append = lambda sheet, items, **kw: {"ok": False, "queued": True, "rid": "r1"}
    assert m.main(["--name", "toast", "--kcal", "200", "--protein", "8"]) == 0
    out = capsys.readouterr().out
    assert "queued" in out and "do not log it again" in out
    assert not [c for c in calls if c[0] == "write"]          # no tier write off a refused read


def _presets(m, monkeypatch):
    monkeypatch.setattr(m, "_PRESETS", {
        "mocha": {"kcal": 390, "protein": 12, "groups": "water 1", "aliases": ["coffee"]},
        "tea": {"kcal": 150, "protein": 9, "groups": "water 1"},
        "apple": {"kcal": 40, "protein": 0.5, "groups": "fruit 1"},
        "pb+j": {"kcal": 200, "protein": 10, "groups": "fruit 1, nuts 1", "aliases": ["pbj"]},
        "beans": {"kcal": 115, "protein": 7, "groups": "beans 1", "cup": 0.5, "countable": False},
        "carrots": {"kcal": 60, "protein": 2, "groups": "vegetables 2", "countable": False},
    })


def test_presets_resolve_staples_counts_and_cups(monkeypatch):
    """JM 2026-12-17: "Go ahead and build the presets" (/1hcb: about six staples make up most
    entries and were retyped or re-estimated each time)."""
    m = _load()
    _presets(m, monkeypatch)
    r = m.resolve_presets("mocha")
    assert (r["kcal"], r["protein"], r["groups"], r["unknown"]) == (390, 12, "wtr 1", [])
    r = m.resolve_presets("Coffee + 2 apples, tea x 2")
    assert (r["kcal"], r["protein"], r["unknown"]) == (390 + 80 + 300, 12 + 1 + 18, [])
    assert m.parse_groups(r["groups"]) == [("wtr", 3), ("fr", 2)]
    assert m.resolve_presets("2x tea")["kcal"] == 300 and m.resolve_presets("1/2 mocha")["kcal"] == 195
    r = m.resolve_presets("pb+j + mocha")                   # a preset with "+" in its name is one part
    assert (r["kcal"], r["unknown"]) == (590, []) and m.resolve_presets("pb + j")["kcal"] == 200
    # a serving preset: bare or in cups, never a bare count ("1/2 beans" is not a quarter cup)
    assert m.resolve_presets("beans")["kcal"] == 115 and m.resolve_presets("1 cup beans")["kcal"] == 230
    assert m.resolve_presets("1/2 cup of beans")["groups"] == "bn 1"
    assert m.resolve_presets("1/2 beans")["unknown"] == ["1/2 beans"]
    assert m.resolve_presets("2 carrots")["unknown"] == ["2 carrots"]
    assert m.resolve_presets("2 cups apple")["unknown"] == ["2 cups apple"]      # no cup size declared
    # whole parts only, and the rest is reported, not guessed
    r = m.resolve_presets("chili + yoghurt + mocha")
    assert r["known"] == ["mocha"] and r["unknown"] == ["chili", "yoghurt"] and r["kcal"] == 390
    for name in ("steak", "pineapple", "watermelon", "2/3 kafta", "5 cheese", "mocha cake"):
        assert m.resolve_presets(name)["known"] == [], name


def test_presets_survive_a_missing_or_broken_file(tmp_path, monkeypatch):
    m = _load()
    monkeypatch.setattr(m, "_PRESETS", None)
    monkeypatch.setattr(m, "PRESETS_FILE", tmp_path / "nope.json")
    assert m.resolve_presets("mocha")["unknown"] == ["mocha"]
    (tmp_path / "bad.json").write_text("{not json")
    monkeypatch.setattr(m, "_PRESETS", None)
    monkeypatch.setattr(m, "PRESETS_FILE", tmp_path / "bad.json")
    assert m.resolve_presets("mocha")["unknown"] == ["mocha"]


def test_resolve_flag_prints_json_and_writes_nothing(monkeypatch, capsys):
    import json
    m = _load()
    _presets(m, monkeypatch)
    assert m.main(["--resolve", "mocha + chili"]) == 0      # no neon import, no write
    out = json.loads(capsys.readouterr().out)
    assert out["kcal"] == 390 and out["known"] == ["mocha"] and out["unknown"] == ["chili"]


def test_preset_flag_is_all_or_nothing(monkeypatch, capsys):
    """Typed numbers are never mixed with preset ones (a half mocha typed as 200 kcal must not
    pick up the full 12 g and a water), and an omitted --groups still means none without --preset."""
    m = _load()
    _presets(m, monkeypatch)
    assert m.main(["--name", "mocha", "--preset", "--kcal", "200", "--dry-run"]) == 2
    assert "--preset" in capsys.readouterr().err
    assert m.main(["--name", "mocha + chili", "--preset", "--dry-run"]) == 2
    assert "chili" in capsys.readouterr().err
    assert m.main(["--name", "mocha", "--kcal", "200", "--protein", "6", "--dry-run"]) == 0
    plain = capsys.readouterr().out
    assert "+200" in plain and "+12" not in plain and '"O"' not in plain       # no preset water added
    assert m.main(["--name", "mocha + apple", "--preset", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "+430" in out and "+12.5" in out
