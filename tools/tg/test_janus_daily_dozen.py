"""Daily Dozen line (user request 2026-08-07): a second line under the header
showing this quarter's hcbi "Daily Dozen" category totals as bare-number
chips (DAILY_DOZEN_COLORS) — only categories currently BEHIND (negative;
neutral/positive ones are omitted) — plus a labeled "behind" chip for any
HCBI_BEHIND_DOMAINS total (hcb/hcbp) that's currently negative — e.g.
"hcb is currently behind -834分 in q3".

2026-08-12: "hcb" was renamed from "hcbc" and switched from the hcbi
label row's column X (food-only subtotal) to that same column's SECOND
row (=SUM(X<label>:Y<label>), the combined hcbc+hcbp total) — the
persistent header chip should reflect overall hcb standing, not just
food. See test_hcb_behind_reads_column_x_second_row below.

Same turn also: (1) done-row chips no longer always carry a trailing space —
_pack_number_chips drops the gap between differently-colored chips and keeps
it only between same-colored ones; (2) done and pending habit chips share ONE
line, done numbers first, pending names appended right after with no
separator (a follow-up correction: an earlier version of this change put
pending on its own leading line — the user then asked for the two merged
back into one line, done first)."""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).parent


def _load_tui():
    spec = importlib.util.spec_from_file_location("janus_daily_dozen", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_daily_dozen"] = mod
    spec.loader.exec_module(mod)
    mod._read_block_emojis = lambda: {}
    mod.STATE.habits_today = []
    mod.STATE.habits_ytd = {}
    mod.STATE.daily_dozen = []
    mod.STATE.hcbi_behind = {}
    return mod


def _lines(frags):
    """Fragments split into lines on the "\\n" fragment, blank lines kept out."""
    out, cur = [], []
    for s, t in frags:
        if t == "\n":
            out.append(cur)
            cur = []
        else:
            cur.append((s, t))
    return [l for l in out + [cur] if l]


def test_fetch_keeps_only_what_the_week_still_owes():
    """JM 2026-12-16: "have it disappear if it is satisfied for the week"."""
    import habit_strip as hs
    wk = [("bn", 0.0), ("br", -3.0), ("fr", 2.0), ("vg", 0.0)]
    # day 7: bn and vg have eaten the whole week's quota; br has not
    assert hs.dozen_owed(wk, 7) == [("br", -3.0)]
    # day 3: on pace is still owed tomorrow, so it shows; a serving ahead does not
    assert hs.dozen_owed(wk, 3) == [("bn", 0.0), ("br", -3.0), ("vg", 0.0)]
    # quarter fallback: behind only
    assert hs.dozen_owed(wk) == [("br", -3.0)]


def test_dozen_only_still_renders_even_with_no_habits():
    mod = _load_tui()
    mod.STATE.daily_dozen = [("bn", -32.0)]
    assert mod.render_habits_today() != []


def test_dozen_line_is_the_second_row():
    """done+pending share line 0 (see test_janus_habits_strip.py); the Daily
    Dozen line is line 1."""
    mod = _load_tui()
    mod.STATE.habits_today = [("睡觉", 765.0), ("hiit", None)]
    mod.STATE.daily_dozen = [("bn", -32.0), ("fr", -64.0)]
    frags = mod.render_habits_today()
    lines = _lines(frags)
    assert len(lines) == 2
    fills = [s for s, _ in lines[1]]
    assert any(mod.DAILY_DOZEN_COLORS["bn"] in s for s in fills)
    assert any(mod.DAILY_DOZEN_COLORS["fr"] in s for s in fills)
    assert not any(mod.DAILY_DOZEN_COLORS["bn"] in s for s, _ in lines[0])
    # the delta rides on the fill (JM 2026-12-19: "chips with colors but no numbers populated")
    assert [t for _, t in lines[1] if t.strip()] == ["-32", "-64"]


def test_dozen_shows_a_numbered_chip_while_the_delta_is_under_one():
    """JM 2026-12-16: "show the color if the delta is <1": behind and
    exactly-on-pace categories are a chip, a category a serving or more ahead
    is dropped. The chip carries its delta (bug 2026-12-19: three days of
    bare colour blocks, "no numbers populated")."""
    mod = _load_tui()
    mod.STATE.daily_dozen = [("bn", -32.0), ("cr", 0.0), ("g", 36.0), ("nt", 1.0)]
    frags = mod.render_habits_today()
    fills = [s for s, t in frags if "bg:" in s]
    assert fills == [f"bold bg:{mod.DAILY_DOZEN_COLORS[k]} #ffffff" for k in ("bn", "cr")]
    assert [t for s, t in frags if "bg:" in s] == ["-32", "0"]


def test_dozen_number_is_short_and_never_minus_zero():
    import habit_strip as hs
    assert [hs.dozen_text(v) for v in (-3.0, -3.2000000000000006, 0.0, -0.0, -0.04, 0.4)] == \
        ["-3", "-3.2", "0", "0", "0", "0.4"]


def test_adjacent_dozen_chips_are_separated():
    """br and fr are near-identical reds: a blank cell keeps "-1" and "-2"
    from reading as one number."""
    mod = _load_tui()
    mod.STATE.daily_dozen = [("br", -1.0), ("fr", -2.0)]
    frags = [f for f in mod.render_habits_today() if f[1] != "\n"]
    assert [t for _, t in frags] == ["-1", " ", "-2", " "]
    assert frags[1][0] == "" and frags[3][0] == ""


def test_dozen_chip_uses_its_configured_color():
    mod = _load_tui()
    mod.STATE.daily_dozen = [("bn", -32.0)]
    style, text = mod.render_habits_today()[0]
    assert text == "-32"
    assert f"bg:{mod.DAILY_DOZEN_COLORS['bn']}" in style
    assert "#ffffff" in style


def test_behind_chip_shown_only_when_negative():
    mod = _load_tui()
    mod.STATE.daily_dozen = [("bn", -32.0)]
    mod.STATE.hcbi_behind = {"hcb": -834.0, "hcbp": 243.0}
    text = "".join(t for _, t, *_ in mod.render_habits_today())
    assert "hcb" in text and "-834" in text
    assert "hcbp" not in text and "243" not in text


def test_behind_chip_uses_its_domain_color():
    mod = _load_tui()
    mod.STATE.hcbi_behind = {"hcb": -834.0}
    frags = mod.render_habits_today()
    style, text = next((s, t) for s, t, *_ in frags if "hcb" in t)
    assert f"bg:{mod.HCBI_BEHIND_DOMAINS['hcb']}" in style
    assert "-834" in text


def test_hcbp_chip_hidden_when_positive_but_hcb_overall_stays_up():
    """Bug 2026-10-01 ("janus still not showing overall hcb points"): hcb is
    the OVERALL standing (the 2026-08-12 switch to the combined total made
    it the persistent header chip), so it must render whatever its sign.
    hcbp keeps the negative-only "behind" rule."""
    mod = _load_tui()
    mod.STATE.daily_dozen = [("bn", -32.0)]
    mod.STATE.hcbi_behind = {"hcb": 264.0, "hcbp": 1237.0}
    text = "".join(t for _, t, *_ in mod.render_habits_today())
    assert "hcb:io +264" in text, text
    assert "hcbp" not in text and "1237" not in text


def test_hcb_chip_absent_only_when_no_value_was_read():
    mod = _load_tui()
    mod.STATE.daily_dozen = [("bn", -32.0)]
    mod.STATE.hcbi_behind = {"hcbp": 243.0}
    text = "".join(t for _, t, *_ in mod.render_habits_today())
    assert "hcb" not in text


# ── fetch_habits_today: hcbi wiring (structural) ────────────────────────────

def test_fetch_reads_hcbi_sheet_for_the_current_quarter():
    src = (HERE / "janus.py").read_text()
    i_def = src.index("def fetch_habits_today():")
    body = src[i_def:src.index("\n\n\n", i_def)]
    assert "_dozen_applescript_lines(q_label, prev_q_label, (now.date() - _hs.week_start(now.date())).days)" in body, (
        "must splice in the hcbi Daily Dozen AppleScript, keyed by the "
        "current quarter (and the previous one, the fallback) and the "
        "viewed day's offset from Sunday (the weekly bar, 2026-12-12), "
        "not a hardcoded row")
    i_helper = src.index("def _dozen_applescript_lines(")
    helper_body = src[i_helper:src.index("\n\n\n", i_helper)]
    assert 'sheet "hcbi"' in helper_body, "must read the hcbi sheet for the Daily Dozen line"


def test_quarter_label_is_computed_from_the_month_not_hardcoded():
    src = (HERE / "janus.py").read_text()
    assert 'q_label = f"Q{(now.month - 1) // 3 + 1}"' in src


class _Proc:
    def __init__(self, stdout):
        self.returncode = 0
        self.stdout = stdout


def test_hcb_reads_the_sheets_own_combined_cell_x388(monkeypatch):
    """Per JM 2026-10-01 ("shouldn't you be using X388"): the overall hcb
    number is hcbi!X388, the sheet's own combined cell (=SUM(X378,X375),
    "Q2+Q3" today; JM moves the window by editing that formula) — the same
    cell the jm dashboard's hcbp+hcbc card mirrors. janus must read it
    verbatim, never re-derive a quarter sum from the row pair (that gave
    +264 while the sheet said -928). hcbp (column Y) is unaffected."""
    mod = _load_tui()
    row1 = [""] * 21
    row1[19] = "-840.9"   # label-row X (food subtotal): must NOT feed hcb
    row1[20] = "243.0"    # label-row Y (hcbp)
    row2 = [""] * 21
    row2[19] = "-439.9"   # row-below X (combined SUM): must NOT feed hcb either
    dozen_raw = ",".join(row1) + "|" + ",".join(row2) + "#-928"
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: _Proc("||" + "||" + dozen_raw))
    mod.fetch_habits_today()
    assert mod.STATE.hcbi_behind.get("hcb") == -928.0
    assert mod.STATE.hcbi_behind.get("hcbp") == 243.0


def test_hcb_absent_when_x388_was_not_read(monkeypatch):
    """No "#" total (the X388 read failed) must drop the hcb chip, not fall
    back to a quarter-derived number the sheet doesn't show."""
    mod = _load_tui()
    row1 = [""] * 21
    row2 = [""] * 21
    row2[19] = "-439.9"
    dozen_raw = ",".join(row1) + "|" + ",".join(row2)
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: _Proc("||" + "||" + dozen_raw))
    mod.fetch_habits_today()
    assert "hcb" not in mod.STATE.hcbi_behind


def test_hcb_total_survives_a_prev_quarter_block(monkeypatch):
    """Segment shape <cur>;<prev>#<total>: the ';' prev block (still needed
    for the Daily Dozen and hcbp running totals) must not swallow the
    '#' total."""
    mod = _load_tui()
    row1 = [""] * 21
    row2 = [""] * 21
    row2[19] = "191.9"
    dozen_raw = ",".join(row1) + "|" + ",".join(row2) + ";" + ",".join(row1) + "|" + ",".join(row2) + "#-928"
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: _Proc("||" + "||" + dozen_raw))
    mod.fetch_habits_today()
    assert mod.STATE.hcbi_behind.get("hcb") == -928.0


def test_hcb_applescript_reads_x388():
    src = (HERE / "janus.py").read_text()
    assert 'HCBI_HCB_TOTAL_CELL = "X388"' in src
    i = src.index("def _dozen_applescript_lines(")
    body = src[i:src.index("\ndef ", i + 1)]
    assert 'range "{HCBI_HCB_TOTAL_CELL}"' in body and '"#"' in body, \
        "the dozen AppleScript must append '#' + hcbi!X388"


def test_prev_quarter_label_skipped_for_q1():
    """No 'Q0' exists on the sheet -- Q1 must pass an empty prev_q_label so
    _dozen_applescript_lines' prev_block is a no-op, not a doomed search for
    a row that will never match."""
    mod = _load_tui()
    src = (HERE / "janus.py").read_text()
    assert 'prev_q_label = f"Q{_q_num - 1}" if _q_num > 1 else ""' in src


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))


# ── quarter boundary: running Q<n-1>+Q<n> for the dozen, hcb AND hcbp ───────
# (bug 2026-10-01: on day one of Q4 the dozen read all-zero so no category
# rendered, and hcbp showed Q4's lone -86 instead of the running 1323-86)

# E..Y (21 cells) of the hcbi Q3 and Q4 row pairs, exactly as read 2026-10-01,
# built from column letters so the fixtures can't drift from the sheet layout.
_COLS = "EFGHIJKLMNOPQRSTUVWXY"


def _row(**cells):
    return ",".join(str(cells.get(c, "")) for c in _COLS) + ","


def _pair(row1, row2):
    return _row(**row1) + "|" + _row(**row2)


Q3_ROWS = _pair(dict(E=-87, G=-175, I=-39, K=5, M=2, O=3, Q=-149, X=-585, Y=1323),
                dict(F=2, H=6, J=-15, L=136, N=13, X=738))
Q4_ROWS = _pair(dict(E=0, G=0, I=0, K=0, M=0, O=0, Q=0, X=-494, Y=-86),
                dict(F=0, H=0, J=0, L=0, N=0, X=0))


def test_parse_dozen_segment_sums_previous_quarter_into_current():
    m = _load_tui()
    dozen, behind = m._parse_dozen_segment(Q4_ROWS, Q3_ROWS)
    assert dict(dozen)["bn"] == -87 and dict(dozen)["fr"] == -175 and dict(dozen)["vg"] == -15
    assert dict(dozen)["g"] == 136 and dict(dozen)["br"] == 2
    assert "hcb" not in behind           # never derived from the quarter rows
    assert behind["hcbp"] == 1323 - 86   # Q4 Y + Q3 Y, not Q4 alone
    _, behind = m._parse_dozen_segment(Q4_ROWS, Q3_ROWS, "-928")
    assert behind["hcb"] == -928         # hcbi!X388 verbatim


def test_parse_dozen_segment_q4_alone_would_have_hidden_everything():
    m = _load_tui()
    dozen, behind = m._parse_dozen_segment(Q4_ROWS, "")
    assert all(v == 0 for _, v in dozen)
    assert behind["hcbp"] == -86 and "hcb" not in behind


def test_parse_dozen_segment_q1_has_no_previous_quarter():
    m = _load_tui()
    dozen, behind = m._parse_dozen_segment(Q3_ROWS, "")
    assert dict(dozen)["bn"] == -87 and behind["hcbp"] == 1323 and "hcb" not in behind


def test_parse_dozen_segment_tolerates_legacy_bare_prev_x():
    m = _load_tui()
    _, behind = m._parse_dozen_segment(Q3_ROWS, "500")
    assert "hcb" not in behind and behind["hcbp"] == 1323


def test_prev_quarter_applescript_reads_the_full_row_pair():
    src = (HERE / "janus.py").read_text()
    i = src.index("def _dozen_applescript_lines(")
    body = src[i:src.index("\ndef ", i + 1)]
    prev = body[body.index("prev_block = f'''"):body.index("return f'''")]
    assert '("E" & pRow & ":Y" & (pRow + 1))' in prev, "prev quarter must return E:Y of both rows"
    assert '("X" & (pRow + 1))' not in prev, "the old single-cell X read must be gone"


# ── weekly bar (JM 2026-12-12: "the nutrition bar both in iOS and CLI on the
# main screen should show the weekly sums not annual sums"). The "^" segment
# carries this Sun-Sat week's hcbi day rows, "E..O,Y,Z,AA," each, "/" between.
# Values as read 2026-12-12 (Sun 12/6 .. Sat 12/12, Saturday unlogged); the
# sheet's hcbi!C over the same rows sums to -57.
import datetime as _dt  # noqa: E402

WEEK_RAW = "/".join([
    "0.0,0.0,4.0,3.0,3.0,3.0,1.0,0.0,2.0,0.0,2.0,172.0,,86.285714285714,",
    "1.0,0.0,2.0,1.0,1.0,5.0,1.0,1.0,1.0,1.0,3.0,0.0,,34.214285714286,",
    "1.0,0.0,4.0,0.0,0.0,2.0,2.0,1.0,2.0,1.0,2.0,15.0,,23.071428571429,",
    "1.0,0.0,4.0,2.0,3.0,1.0,1.0,1.0,2.0,0.0,2.0,68.0,,108.214285714286,",
    "5.0,0.0,4.0,0.0,0.0,1.0,0.0,1.0,0.0,1.0,2.0,62.0,62.0,49.5,",
    "3.0,0.0,0.0,0.0,0.0,2.0,3.0,0.0,0.0,1.0,1.0,67.0,67.0,43.714285714286,",
    ",,,,,,,,,,,0.0,0.0,-50.0,",
])
SAT = _dt.date(2026, 12, 12)
# The retired annual block, as an old Ix publisher would still send it.
ANNUAL_2026 = _pair(dict(E=-256, G=-644, I=-130, K=-16, M=-10, O=-4.5, X=-1589.33),
                    dict(F=11, H=13, J=-17, L=304, N=22))


def test_bar_comes_from_this_weeks_day_rows():
    m = _load_tui()
    dozen, behind = m._parse_dozen_segment(Q4_ROWS, Q3_ROWS, "-1974.9", WEEK_RAW, SAT, SAT)
    d = dict(dozen)
    assert [k for k, _ in dozen] == m.DAILY_DOZEN_ORDER          # order unchanged
    assert d["bn"] == -3 and d["br"] == -7 and d["gr"] == -7 and d["g"] == -3 and d["sp"] == -3
    assert d["fr"] == -3 and d["vg"] == 0                         # SUM - DAYS*target, the blank 7th day counted
    assert round(behind["hcb"], 6) == -57.0                       # week's hcbi!C, not X388's -1974.9
    assert behind["hcbp"] == 172 + 15 + 68 + 62 + 67 - 6 * 45     # Y, then Z from 12/10; today uncharged


def test_week_rows_end_on_the_viewed_day():
    """A past-day view sends Sunday..that day; the last row is that day, so
    every row is in the past and charged 45 hcbp."""
    m = _load_tui()
    two = "/".join(WEEK_RAW.split("/")[:2])
    _, behind = m._parse_dozen_segment("", "", "", two, _dt.date(2026, 12, 7), SAT)
    assert behind["hcbp"] == 172 + 0 - 2 * 45


def test_caffeine_comes_off_the_week_io_and_is_its_own_chip(monkeypatch):
    """JM 2026-12-14: "separate the caffeine scores and sum from the overall io
    sum" and "add a caffeine sum that goes on the main janus chip". The week
    segment's 15th field is the day's hcbi!W: it comes off ∑c before the food
    part is taken, and the week's sum is a "caf ±N" chip after hcb:io."""
    m = _load_tui()
    days = WEEK_RAW.split("/")
    # two days' ∑c raised by their caffeine: the io must not move
    def with_caf(day, caf):
        f = day.rstrip(",").split(",")
        f += [""] * (14 - len(f))
        f[13] = repr(float(f[13]) + caf)
        return ",".join(f) + ",%g," % caf
    raw = "/".join([with_caf(days[0], 240), with_caf(days[1], -30)] + days[2:])
    _, behind = m._parse_dozen_segment("", "", "", raw, SAT, SAT)
    assert round(behind["hcb"], 6) == -57.0                      # as without any caffeine
    assert m._hs.week_caf(m._week_days(raw, SAT)) == 210
    assert m._hs.week_caf(m._week_days(WEEK_RAW, SAT)) is None   # an older publisher: no W, no chip
    monkeypatch.setattr(m, "view_now", lambda: _dt.datetime(2026, 12, 12, 9, 0, tzinfo=m._tz()))
    monkeypatch.setattr(m.neon_book_reads, "habits", lambda *a, **k: None)
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: _Proc("||" + "||" + Q4_ROWS + "^" + raw + "#-2088"))
    m.fetch_habits_today()
    assert m.STATE.hcbi_caf == 210
    line2 = "".join(t for _, t in m.render_habits_today()).split("\n")[1]
    assert line2.index("hcb:io") < line2.index("caf +210")
    m.STATE.hcbi_caf = -90.4
    assert "caf -90 " in "".join(t for _, t in m.render_habits_today())
    m.STATE.hcbi_caf = None
    assert "caf" not in "".join(t for _, t in m.render_habits_today())


def test_no_week_rows_falls_back_to_the_quarters_and_x388():
    m = _load_tui()
    dozen, behind = m._parse_dozen_segment(Q4_ROWS, Q3_ROWS, "-928", "", SAT, SAT)
    assert dict(dozen)["bn"] == -87 and behind["hcb"] == -928 and behind["hcbp"] == 1323 - 86


def test_fetch_peels_the_week_segment_and_drops_a_legacy_annual_one(monkeypatch):
    m = _load_tui()
    monkeypatch.setattr(m, "view_now", lambda: _dt.datetime(2026, 12, 12, 9, 0, tzinfo=m._tz()))
    monkeypatch.setattr(m.neon_book_reads, "habits", lambda *a, **k: None)
    # The fetch passes the REAL date for the sheet's TODAY()-based hcbp charge;
    # pin it to the fixture's Saturday (this test only passed on 12/12).
    parse = m._parse_dozen_segment
    monkeypatch.setattr(m, "_parse_dozen_segment", lambda *a: parse(*a[:5], SAT))
    reply = "||" + "||" + Q4_ROWS + ";" + Q3_ROWS + "^" + WEEK_RAW + "#-1974.9"
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: _Proc(reply))
    m.fetch_habits_today()
    assert dict(m.STATE.daily_dozen)["br"] == -7
    assert round(m.STATE.hcbi_behind["hcb"], 6) == -57.0
    assert m.STATE.hcbi_year == -1974.9                          # X388, the line 1 chip
    # an old publisher's "~annual" with no "^": the annual figures never show
    reply = "||" + "||" + Q4_ROWS + ";" + Q3_ROWS + "~" + ANNUAL_2026 + "#-1974.9"
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: _Proc(reply))
    m.fetch_habits_today()
    assert dict(m.STATE.daily_dozen)["bn"] == -87                # quarter fallback, not -256
    assert m.STATE.hcbi_behind["hcb"] == -1974.9
    assert m.STATE.hcbi_year is None                             # line 2 already shows X388


def test_week_applescript_reads_sunday_through_the_day_row():
    m = _load_tui()
    script = m._dozen_applescript_lines("Q4", "Q3", 6)
    w = script[script.index("set wRow to 0"):]
    assert "set wStart to wRow - 6" in w and "if wStart < 3 then set wStart to 3" in w
    assert '("E" & wStart & ":AA" & wRow)' in w
    assert "{1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 21, 22, 23, 19}" in w   # E..O, Y, Z, AA, then W (caffeine)
    assert script.index('"^"') < script.index('"#"')       # week before the hcb total
    assert "set aRow to 0" not in script                    # the annual search is gone
    assert "set wRow to 0" not in m._dozen_applescript_lines("Q4", "Q3")   # off without a day
    src = (HERE / "janus.py").read_text()
    body = src[src.index("def fetch_habits_today"):]
    assert body.index('split("#", 1)') < body.index('split("^", 1)') < body.index('split(";", 1)')
