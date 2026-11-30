"""JM 2026-11-30: 0t closed through did-fast at 13:15 and 睡觉 stayed blank,
because only dtd.sh spawned 0t-fast (and janus/CLI closes never did).
did-fast now spawns bin/run_0t.sh on Ix after any same-day 0t close; these
pin the guards that keep it from recursing or writing a half night."""
from pathlib import Path

MONO = Path(__file__).resolve().parents[2]
DID = (MONO / "tools/did/did-fast.py").read_text()
ZT = (MONO / "tools/0t/0t-fast.py").read_text()


def _block():
    i = DID.index("closing today's 0t from ANY client")
    return DID[i:DID.index("1st hci photo proof", i)]


def test_did_fast_spawns_run_0t_on_ix_with_guards():
    b = _block()
    assert "run_0t.sh" in b
    assert '"ssh"' in b and "neon_excel.IS_IX" in b          # always runs on Ix
    assert 'os.environ.get("DIDFAST_FROM_0T") != "1"' in b    # no recursion
    assert ".hour >= 5" in b                                   # no half-slept night
    assert 'r.item.name.lower() == "0t"' in b


def test_0t_fast_marks_its_own_did_call():
    i = ZT.index("def mark_done")
    assert '"DIDFAST_FROM_0T": "1"' in ZT[i:ZT.index("\ndef ", i + 1)]


def test_dtd_no_longer_runs_0t_fast_itself():
    assert "tools/0t/0t-fast.py" not in (MONO / "tools/did/dtd.sh").read_text()


def test_run_0t_gate_needs_sleep():
    assert "0t_done_today.py\" --with-sleep" in (MONO / "bin/run_0t.sh").read_text()
