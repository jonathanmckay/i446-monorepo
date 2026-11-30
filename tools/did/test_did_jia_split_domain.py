"""2026-11-29 (JM): "thanksgiving [120] @家 [180] @s897 [120] @xk87" typed
into janus answered "no match, needs domain disambiguation": the first pair's
code is the item's domain and 家 had no 0分 column. 家 credits xk (X)."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))


def _df():
    spec = importlib.util.spec_from_file_location("df_jia", ROOT / "tools/did/did-fast.py")
    df = importlib.util.module_from_spec(spec)
    sys.modules["df_jia"] = df
    spec.loader.exec_module(df)
    return df


def test_jia_is_a_fen_domain_on_x():
    df = _df()
    assert df.LABEL_TO_0FEN["家"] == "X"
    assert df._known_code("家")


def test_jia_first_split_parses_and_credits_by_column():
    df = _df()
    (item,) = df.parse_input("thanksgiving [120] @家 [180] @s897 [120] @xk87")
    assert item.name == "thanksgiving"
    assert item.project_override == "家"
    assert item.points_split == [(120, "家"), (180, "s897"), (120, "xk87")]
    assert item.points_override == 420
    assert item.project_override in df.LABEL_TO_0FEN  # Step 0.4's gate
    col, pts, extra = df._split_credit(item.points_split, item.project_override)
    assert (col, pts, extra) == ("X", 240, [("Y", 180)])
