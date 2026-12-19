"""lib/habit_strip is the phone-side twin of tools/tg/janus.py's
fetch_habits_today loop (2026-11-10). This feeds both the same 0n row and
asserts they agree, so the terminal and the phone can't drift apart on what
counts as pending, done, or a prayer."""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import habit_strip as hs  # noqa: E402

ROW = [("睡觉", "449.0"), ("cpap", "0.0"), ("hiit", ""), ("ص", "8.0"), ("teams", "1.0"),
       ("词汇", ""), ("o314", "-3"), ("xk26", ""), ("n color", "x"), ("odd", "n/a"), ("", "1")]


def test_parse_rules():
    out = hs.parse_habit_row([n for n, _ in ROW], [v for _, v in ROW])
    assert out["pending"] == ["hiit", "xk26", "odd"]      # blank or unparseable
    assert out["done"] == [("睡觉", 449.0), ("teams", 1.0)]
    assert out["prayer"] == 8.0
    assert hs.parse_habit_row(["ص", "hiit"], ["", ""])["prayer"] == 0.0


def test_kid_time_sums_are_not_daily_habits():
    # JM 2026-11-30: xk20/xk22 are sums, never a pending daily chip.
    out = hs.parse_habit_row(["xk20", "xk22", "xk26"], ["", "", ""])
    assert out["pending"] == ["xk26"]


def test_parity_with_the_terminal_loop(monkeypatch):
    spec = importlib.util.spec_from_file_location("janus_parity", HERE.parent / "tools/tg/janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_parity"] = mod
    spec.loader.exec_module(mod)

    class P:
        returncode = 0
        stderr = ""
        stdout = "|".join(f"{n}\t{v}" for n, v in ROW) + "||||" + "||kcal=650.0"
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: P())
    mod.fetch_habits_today()
    ours = hs.parse_habit_row([n for n, _ in ROW], [v for _, v in ROW])
    assert [n for n, v in mod.STATE.habits_today if v is None] == ours["pending"]
    assert [(n, v) for n, v in mod.STATE.habits_today if v is not None] == ours["done"]
    assert mod.STATE.prayer_count == ours["prayer"]
    assert mod.STATE.hcbi_kcal == hs.kcal_int("650.0") == 650


def test_kcal_helper():
    assert hs.kcal_int("650.0") == 650 and hs.kcal_int("") is None and hs.kcal_int(None) is None


# hcbi E..O, Y, Z, AA for Sun 12/6 .. Sat 12/12 2026, as read 2026-12-12
# (Saturday not yet logged: blank servings, AA = -50). hcbi!C over these rows
# summed to -57.0 on the sheet.
import datetime as _dt  # noqa: E402
WEEK = [
    ("0 0 4 3 3 3 1 0 2 0 2", "172", "", "86.285714285714"),
    ("1 0 2 1 1 5 1 1 1 1 3", "0", "", "34.214285714286"),
    ("1 0 4 0 0 2 2 1 2 1 2", "15", "", "23.071428571429"),
    ("1 0 4 2 3 1 1 1 2 0 2", "68", "", "108.214285714286"),
    ("5 0 4 0 0 1 0 1 0 1 2", "62", "62", "49.5"),
    ("3 0 0 0 0 2 3 0 0 1 1", "67", "67", "43.714285714286"),
    ("", "0", "0", "-50"),
]
SAT = _dt.date(2026, 12, 12)


def _week_rows():
    """WEEK as hcbi E:AA read_range rows (23 cells: E..O, P..X blank, Y, Z, AA)."""
    out = []
    for servings, y, z, aa in WEEK:
        e_o = servings.split() or [""] * 11
        out.append(e_o + [""] * 9 + [y, z, aa])
    return out


def test_week_start_is_the_hcb_weeks_thursday():
    assert hs.week_start(SAT) == _dt.date(2026, 12, 10)
    assert hs.week_start(_dt.date(2026, 12, 10)) == _dt.date(2026, 12, 10)
    assert hs.week_start(_dt.date(2026, 12, 9)) == _dt.date(2026, 12, 3)


def test_week_delta_counts_every_day_so_far():
    """JM 2026-12-12 (Saturday): "current week delta ... -3 for berries, -4
    for fruit". Thu-Sat with berries 0, 0, blank and fruit 4, 1, blank: the
    unlogged Saturday counts as 0 against the target."""
    rows = [["5", "0", "4"] + [""] * 20, ["4", "0", "1"] + [""] * 20, [""] * 23]
    d = dict(hs.week_standing(hs.week_days_from_e_aa(rows, SAT), SAT)[0])
    assert d["br"] == -3 and d["fr"] == -4 and d["bn"] == 9 - 3 * 2


def test_week_standing_matches_the_sheet():
    """JM 2026-12-12: the nutrition bar shows this week's delta. Each
    category is SUM - DAYS*target over the rows given (seven here); an
    unlogged day (blank) counts 0 against the target."""
    days = hs.week_days_from_e_aa(_week_rows(), SAT)
    assert days[0][0] == _dt.date(2026, 12, 6) and days[-1][0] == SAT
    dozen, hcb, hcbp = hs.week_standing(days, SAT)
    d = dict(dozen)
    assert d["bn"] == 11 - 7 * 2 and d["br"] == -7 and d["gr"] == -7 and d["vg"] == 0
    assert d["fr"] == 18 - 7 * 3 and d["wtr"] == 12 - 7 * 2
    assert [k for k, _ in dozen] == hs.DAILY_DOZEN_ORDER        # chip order kept
    assert round(hcb, 6) == -57.0                                 # = SUM(hcbi!C) for the week
    # hcbp: Y before Z existed, Z after; six past days charged 45, Saturday
    # (today, no hcbp yet) not.
    assert hcbp == 172 + 0 + 15 + 68 + 62 + 67 - 6 * 45


def test_week_standing_charges_today_once_it_has_hcbp():
    days = hs.week_days_from_e_aa(_week_rows()[-1:], SAT)
    assert hs.week_standing(days, SAT)[2] == 0
    days = hs.week_days_from_e_aa([[""] * 20 + ["30", "30", "-50"]], SAT)
    assert hs.week_standing(days, SAT)[2] == 30 - 45
    # a past day viewed later is always charged
    assert hs.week_standing(hs.week_days_from_e_aa(_week_rows()[-1:], SAT), SAT + _dt.timedelta(days=1))[2] == -45


def test_caffeine_is_out_of_the_week_io_and_sums_on_its_own():
    """JM 2026-12-14: "separate the caffeine scores and sum from the overall io
    sum". hcbi!AA ends "+W"; with W in the rows the food part is AA - W (the
    sheet's X), so the week's io is what it was before any caffeine, and the
    week's caffeine is its own figure."""
    rows = _week_rows()
    for i, caf in ((0, 240.0), (3, -30.0)):
        rows[i][18] = repr(caf)
        rows[i][22] = repr(float(rows[i][22]) + caf)
    days = hs.week_days_from_e_aa(rows, SAT)
    assert round(hs.week_standing(days, SAT)[1], 6) == -57.0
    assert hs.week_caf(days) == 210
    # caffeine logged on a day with no food: still an unlogged day (X = -50), not -86 and the caffeine
    rows[6][18], rows[6][22] = "-30", "-80"
    days = hs.week_days_from_e_aa(rows, SAT)
    assert round(hs.week_standing(days, SAT)[1], 6) == -57.0 and hs.week_caf(days) == 180
    # no caffeine figure in the week (or five-field days from an older reader): no chip, io unchanged
    plain = hs.week_days_from_e_aa(_week_rows(), SAT)
    assert hs.week_caf(plain) is None and hs.week_caf([d[:5] for d in plain]) is None
    assert round(hs.week_standing([d[:5] for d in plain], SAT)[1], 6) == -57.0
    out = hs.strip_chips({}, colors={"hcb": "#f81d78"}, hcb_total=-57.0, caf=210.0, kcal=650)
    assert [c["text"] for c in out["line2"]] == ["hcb -57", "caf +210", "kcal 650"]
    assert out["line2"][1]["bg"] == hs.CAF_COLOR
    assert "caf" not in str(hs.strip_chips({}, colors={}, hcb_total=-57.0)["line2"])


def test_week_standing_empty_week():
    assert hs.week_standing([], SAT) == ([], None, None)


def test_strip_chips_order_and_fills():
    parsed = {"pending": ["hiit", "2nd hci"], "done": [("teams", 1.0)], "prayer": 3.0}
    colors = {"hcb": "#f81d78", "hci": "#63ede0", "hcm": "#aa00ff"}
    out = hs.strip_chips(parsed, colors=colors, ytd={"o314": -107.0, "冥想": 12.0},
                         dozen=[("bn", -288.0)], hcb_total=-1183.2, kcal=650)
    assert [c["text"] for c in out["line1"]] == ["o314 -107", "hiit", "2nd hci", "ص 3"]
    assert out["line1"][1]["bg"] == "#f81d78" and out["line1"][2]["bg"] == "#63ede0"
    assert [c["text"] for c in out["line2"]] == ["-288", "hcb -1183", "kcal 650"]   # the number rides on the fill (JM 2026-12-19)
    assert out["line2"][0]["bg"] == hs.DAILY_DOZEN_COLORS["bn"]


def test_ytd_standings_lead_line1():
    """JM 2026-12-05: o314/冥想/其他人 standings at the top of the list."""
    import habit_strip as hs
    out = hs.strip_chips({"pending": ["hiit"]}, colors={}, ytd={"o314": -328.0, "冥想": 44.0})
    texts = [c["text"] for c in out["line1"]]
    assert texts == ["o314 -328", "hiit"]
