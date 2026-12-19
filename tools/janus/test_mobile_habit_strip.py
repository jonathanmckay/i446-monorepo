"""JM 2026-11-10: "for janus CLI and iOS ... only show the -1n tasks that are
not done, as well as ... the total number of calories eaten today on the hcb
line." The phone clients get the terminal's habit strip as two chip lines in
/api/timeline["habits"], built from the excel-http daemon (lib/habit_strip)."""
import datetime as dt

from test_mobile import jm  # noqa: F401

HDR = ["睡觉", "cpap", "hiit", "ص", "teams", "词汇", "o314", "xk26"]
ROW = ["449.0", "0.0", "", "8.0", "1.0", "", "-3", ""]


HCBI_ROW = 348


def _week_rows(n):
    """n hcbi E:AA day rows, Thursday first. Day 0 carries servings that
    leave bn, fr, vg, nt and wtr one short of a day's target (bn2 fr3 vg2
    nt1 wtr2); every later day is unlogged and counts 0 against the target.
    AA = 86 + 0 each day (food at par); Y/Z hcbp 45 on day 0."""
    day0 = ["1", "1", "2", "1", "2", "1", "1", "3", "0", "1", "1"] + [""] * 9 + ["45", "45", "86"]
    blank = [""] * 20 + ["0", "0", "-50"]
    return [day0] + [blank] * (n - 1)


def _stub_excel(jm, monkeypatch, *, row=315, kcal="650.0", today=None):
    from neon import excel
    today = today or dt.date.today()
    dow = (today.weekday() - 3) % 7   # days since the hcb week's Thursday
    monkeypatch.setattr(excel, "lookup_row",
                        lambda sheet, ds: row if sheet == "0n" else HCBI_ROW if sheet == "hcbi" else None)
    seen = []
    def read_range(sheet, rng):
        seen.append((sheet, rng))
        if sheet == "0n" and rng == "D1:AS1":
            return {"ok": True, "rows": [HDR]}
        if sheet == "0n" and rng == f"D{row}:AS{row}":
            return {"ok": True, "rows": [ROW]}
        if sheet == "0n" and rng == "AQ375:AS375":
            return {"ok": True, "rows": [["-107.0", "12.0", "-3.0"]]}
        if sheet == "hcbi" and rng == f"E{HCBI_ROW - dow}:AA{HCBI_ROW}":
            return {"ok": True, "rows": _week_rows(dow + 1)}
        return {"ok": False}
    monkeypatch.setattr(excel, "read_range", read_range)
    def read(sheet, col, **kw):
        if sheet == "hcbi" and col == "U":
            return {"ok": True, "value": kcal}
        return {"ok": False}
    monkeypatch.setattr(excel, "read", read)
    return seen


def test_strip_line_1_carries_the_year_hcb_io_standing(jm, monkeypatch):
    """JM 2026-12-12: the year total (hcbi!X388) on line 1, after the YTD
    standings; line 2 keeps the week."""
    from neon import excel
    today = dt.datetime.now(jm._tz()).date()
    _stub_excel(jm, monkeypatch, today=today)
    inner = excel.read_range
    monkeypatch.setattr(excel, "read_range", lambda sheet, rng: (
        {"ok": True, "rows": [["-1809.057"]]} if (sheet, rng) == ("hcbi", "X388:X388") else inner(sheet, rng)))
    jm._HABIT_HEADER_CACHE.clear()
    h = jm._habit_strip(today)
    assert _texts(h["line1"]) == ["o314 -107", "其他人 -3", "hcb:io -1809", "hiit", "xk26", "ص 8"]
    assert not any("1809" in t for t in _texts(h["line2"]))


def _texts(line):
    return [c["text"] for c in line]


def test_strip_lists_ytd_owed_then_pending_habits_then_prayer(jm, monkeypatch):
    _stub_excel(jm, monkeypatch)
    jm._HABIT_HEADER_CACHE.clear()
    h = jm._habit_strip(dt.date.today())
    # hiit/xk26 blank -> pending; 睡觉/teams done -> gone; cpap explicit 0 -> gone;
    # 词汇 skip-listed; o314 is a YTD habit (its daily cell never shows).
    assert _texts(h["line1"]) == ["o314 -107", "其他人 -3", "hiit", "xk26", "ص 8"]
    assert "449" not in str(h) and "teams" not in str(h) and "cpap" not in str(h)
    hiit = h["line1"][2]
    assert hiit["bg"] == jm.COLORS["hcb"]       # domain fill, like the terminal


def test_strip_hcb_line_has_weekly_dozen_behind_hcb_week_then_kcal(jm, monkeypatch):
    """JM 2026-12-12: the nutrition bar shows this hcb week's (Thu-Wed) delta, not
    the annual block: dozen and hcb:io come from this week's hcbi day rows."""
    today = dt.datetime.now(jm._tz()).date()
    seen = _stub_excel(jm, monkeypatch, today=today)
    jm._HABIT_HEADER_CACHE.clear()
    h = jm._habit_strip(today)
    dow = (today.weekday() - 3) % 7   # days since the hcb week's Thursday
    assert ("hcbi", f"E{HCBI_ROW - dow}:AA{HCBI_ROW}") in seen
    assert not any(rng.startswith("E384") for _, rng in seen)
    # hcb: day 0 is food at par (0) + hcbp 45 - 45 charged = 0; later days
    # are unlogged (-50 food -> 0) and charged 45 once past, today not.
    hcb = -45 * max(0, dow - 1)
    # every day so far counts against the target, the blank ones as 0
    import habit_strip as hs   # lib/ is on the path once mobile.py has loaded
    day0 = dict(zip(hs.DAILY_DOZEN_ORDER, [1, 1, 2, 1, 2, 1, 1, 3, 0, 1, 1]))
    owed = [(k, day0[k] - (dow + 1) * hs.DAILY_DOZEN_TARGETS[k]) for k in hs.DAILY_DOZEN_ORDER]
    owed = hs.dozen_owed(owed, dow + 1)   # only what the week still owes (JM 2026-12-16)
    assert {"bn", "fr", "vg", "nt", "wtr"} <= {k for k, _ in owed}
    assert _texts(h["line2"]) == [hs.dozen_text(v) for _, v in owed] + [f"hcb {hcb:+d}", "kcal 650"]
    colour = {"bn": "#880e4f", "fr": "#ff4136", "vg": "#ff6d00", "nt": "#8b3a00", "wtr": "#2979ff"}
    for (k, _), chip in zip(owed, h["line2"]):
        if k in colour:
            assert chip["bg"] == colour[k]                        # colours kept
    assert h["line2"][-1]["bg"] == jm.COLORS["hcb"]


def test_timeline_payload_carries_the_strip_on_the_full_today_pass_only(jm, monkeypatch):
    _stub_excel(jm, monkeypatch)
    jm._HABIT_HEADER_CACHE.clear()
    monkeypatch.setattr(jm, "_fetch_today", lambda *a: [])
    monkeypatch.setattr(jm, "_fetch_events_today", lambda *a: [])
    full = jm.build_timeline()
    assert full["habits"]["line2"][-1]["text"] == "kcal 650"
    assert "habits" not in jm.build_timeline(lite=True)
    yesterday = dt.datetime.now(jm.TZ).date() - dt.timedelta(days=1)
    assert "habits" not in jm.build_timeline(yesterday)


def test_a_failed_read_drops_the_strip_not_the_timeline(jm, monkeypatch):
    from neon import excel
    monkeypatch.setattr(excel, "lookup_row", lambda *a, **k: None)
    monkeypatch.setattr(jm, "_fetch_today", lambda *a: [])
    monkeypatch.setattr(jm, "_fetch_events_today", lambda *a: [])
    tl = jm.build_timeline()
    assert "habits" not in tl and "rows" in tl


def test_blank_kcal_means_no_kcal_chip(jm, monkeypatch):
    _stub_excel(jm, monkeypatch, kcal="")
    jm._HABIT_HEADER_CACHE.clear()
    h = jm._habit_strip(dt.date.today())
    assert not any(c["text"].startswith("kcal") for c in h["line2"])
    assert h["line2"][-1]["text"].startswith("hcb ")
