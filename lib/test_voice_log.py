"""lib/voice_log: a dictated description of the last two hours -> Toggl fills
(2026-12-29, the Neon Watch's -1t / -1l mic).

Must hold:
- entries land only in the window's holes and never overlap an entry;
- a watch retry (same nonce, or the same words) writes nothing twice, and a
  try that died part-way resumes its stored plan;
- a text that names clock times or another day, one word, or lengths that do
  not account for the free time is saved for the sweep, not logged;
- the window never spans midnight;
- whatever happens, the text is on disk where evidence.py reads it.
"""
import datetime as dt
import json

import pytest

import voice_log as vl

DAY = dt.date(2026, 12, 29)


def at(h, m=0, s=0, day=DAY):
    return dt.datetime.combine(day, dt.time(h, m, s))


class FakeToggl:
    """A day of entries; holes are whatever they leave up to `now`."""

    def __init__(self, entries, now, fail_at=None, land_on_fail=False):
        self.entries = [{"id": i + 1, "desc": d, "start": s, "end": e} for i, (d, s, e) in enumerate(entries)]
        self.now, self.created, self.fail_at, self.land_on_fail = now, [], fail_at, land_on_fail
        self.outage = False

    def day(self, day):
        if self.outage:
            return [], None
        mine = sorted((e for e in self.entries if e["start"].date() == day), key=lambda e: e["start"])
        holes, cur = [], dt.datetime.combine(day, dt.time())
        end = min(self.now, dt.datetime.combine(day, dt.time()) + dt.timedelta(days=1))
        for e in mine:
            if e["start"] > cur:
                holes.append((cur, min(e["start"], end)))
            cur = max(cur, e["end"])
        if cur < end:
            holes.append((cur, end))
        return [dict(e) for e in mine], [h for h in holes if h[1] > h[0]]

    def create(self, desc, start, end, project):
        row = {"id": 100 + len(self.created), "desc": desc, "start": start, "end": end, "project": project}
        if self.fail_at is not None and len(self.created) == self.fail_at:
            self.fail_at = None
            if self.land_on_fail:
                self.entries.append(row)
                self.created.append(row)
            raise TimeoutError("toggl")
        self.entries.append(row)
        self.created.append(row)
        return row


BLOCK = [("kn47 standup", at(10, 0), at(10, 30)), ("1:1 dana", at(11, 15, 20), at(11, 30)),
         ("email", at(12, 0), at(12, 20))]


def run(text, tmp_path, toggl=None, now=at(12, 5), nonce="n1"):
    toggl = toggl or FakeToggl(BLOCK, now)
    reply, code = vl.handle(text, nonce, now, toggl, tmp_path / "v.jsonl", tmp_path / "fill.lock")
    return reply, code, toggl


def no_overlap(toggl):
    rows = sorted(toggl.entries, key=lambda e: e["start"])
    return all(a["end"] <= b["start"] for a, b in zip(rows, rows[1:]))


# ── window ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("now,lo,hi", [
    (at(12, 5), at(10), at(12)),            # just into a block: the block that ended
    (at(11, 50), at(10), at(11, 50)),       # late in a block: this block so far
    (at(13, 0), at(12), at(13)),
    (at(12, 59, 59), at(10), at(12)),
    (at(0, 30), at(22, day=DAY - dt.timedelta(days=1)), at(0)),   # yesterday's last slot, not across midnight
    (at(23, 40), at(22), at(23, 40)),
])
def test_window_is_the_nearest_two_hour_slot_and_never_spans_midnight(now, lo, hi):
    assert vl.window(now) == (lo, hi)
    assert (hi - dt.timedelta(seconds=1)).date() == lo.date()


# ── text ─────────────────────────────────────────────────────────────────────

def test_segments_split_on_then_and_read_spoken_lengths():
    s = vl.segments("Worked on the reorg draft for about an hour then lunch with the kids")
    assert s == [{"desc": "reorg draft", "minutes": 60}, {"desc": "lunch with the kids", "minutes": None}]
    assert [x["minutes"] for x in vl.segments("email 20 minutes, a call for half an hour, "
                                              "reading for an hour and a half, walk 1.5 hours")] == [20, 30, 90, 90]


@pytest.mark.parametrize("text", ["lunch", "the", "standup from 10 to 11 then email", "call at 3pm then email",
                                  "worked on taxes until 11:30", "finished what I started last night"])
def test_one_word_or_a_named_time_is_never_planned(text):
    with pytest.raises(vl.Unsafe):
        vl.segments(text)


def test_a_length_is_not_a_clock_time():
    assert vl.segments("email for around 30 minutes then reorg draft")[0] == {"desc": "email", "minutes": 30}


def test_descriptions_are_short_lowercase_and_comma_free():
    d = vl.shorthand("I was working on the Quarterly Planning Document For The Whole Organization")
    assert d == d.lower() and "," not in d and 3 <= len(d) <= vl.DESC_MAX


def test_project_is_a_word_start_keyword_else_the_block_default():
    assert vl.project_for("lunch with the kids", "i9") == "xk87"
    assert vl.project_for("brunch plans", None) == "g245"       # "run" inside brunch is not a hit; "plan" is
    assert vl.project_for("parent call", "m5x2") == "m5x2"      # "rent" inside parent is not a hit
    assert vl.project_for("reorg draft", "i9") == "i9"
    assert vl.project_for("reorg draft", None) is None
    assert vl.project_for("reading with theo", "i9") == "xk87" and vl.project_for("reading a novel", "i9") == "hcmc"
    assert vl.project_for("rental renewal", "i9") == "m5x2"     # "ren" the kid needs a word of his own


# ── logged ───────────────────────────────────────────────────────────────────

def test_entries_fill_only_the_holes_of_the_block_that_just_ended(tmp_path):
    reply, code, toggl = run("worked on the reorg draft for about an hour then lunch with the kids", tmp_path)
    assert code == 200 and reply["outcome"] == "logged" and reply["window"] == "10:00-12:00"
    got = [(e["desc"], e["start"], e["end"], e["project"]) for e in reply["entries"]]
    assert got == [("reorg draft", "10:30", "11:15", "i9"),          # the hole before 1:1 dana (午 defaults to i9)
                   ("reorg draft", "11:30", "11:45", "i9"),          # the rest of the hour, after it
                   ("lunch with the kids", "11:45", "12:00", "xk87")]
    assert no_overlap(toggl)
    assert all(at(10) <= c["start"] and c["end"] <= at(12) for c in toggl.created)   # nothing in the current block
    assert reply["line"] == "logged 3: reorg draft 60m, lunch with the kids 15m"


def test_a_hole_edge_with_seconds_is_rounded_inward(tmp_path):
    toggl = FakeToggl([("a", at(10, 0), at(10, 30, 40)), ("b", at(11, 0, 10), at(12, 0))], at(12, 5))
    reply, _, toggl = run("reading the planning doc", tmp_path, toggl)
    assert [(e["start"], e["end"]) for e in reply["entries"]] == [("10:31", "11:00")]
    assert no_overlap(toggl)


def test_a_part_already_in_the_log_is_not_logged_again(tmp_path):
    reply, _, toggl = run("standup then the reorg draft then one on one with dana then lunch with the kids", tmp_path)
    assert {c["desc"] for c in toggl.created} == {"reorg draft", "one on one with dana", "lunch with the kids"}
    assert "standup" not in {c["desc"] for c in toggl.created} and no_overlap(toggl)


def test_stated_lengths_are_proportions_when_nothing_is_open_ended(tmp_path):
    reply, _, toggl = run("reorg draft for an hour then lunch with the kids for half an hour", tmp_path)
    assert sum(e["minutes"] for e in reply["entries"]) == 75        # 45 + 30 free minutes, all of them
    assert no_overlap(toggl)


def test_late_in_a_block_the_window_stops_at_now(tmp_path):
    toggl = FakeToggl([("kn47 standup", at(10, 0), at(10, 30))], at(11, 50))
    reply, _, toggl = run("reorg draft", tmp_path, toggl, now=at(11, 50))
    assert [(e["start"], e["end"]) for e in reply["entries"]] == [("10:30", "11:50")]


def test_after_midnight_the_entries_carry_yesterdays_date(tmp_path):
    y = DAY - dt.timedelta(days=1)
    toggl = FakeToggl([("dinner", at(21, 0, day=y), at(22, 30, day=y)), ("睡觉", at(23, 30, day=y), at(0, 20))],
                      at(0, 30))
    reply, _, toggl = run("reading a novel in bed", tmp_path, toggl, now=at(0, 30))
    assert reply["date"] == y.isoformat() and reply["window"] == "22:00-24:00"
    assert [(c["start"], c["end"]) for c in toggl.created] == [(at(22, 30, day=y), at(23, 30, day=y))]
    assert toggl.created[0]["project"] == "hcmc"                 # 子 has no default domain: the keyword gave it


def test_outside_block_hours_no_keyword_means_no_project_and_no_entry(tmp_path):
    y = DAY - dt.timedelta(days=1)
    toggl = FakeToggl([("dinner", at(21, 0, day=y), at(22, 30, day=y))], at(0, 30))
    reply, _, toggl = run("fiddled with the thing", tmp_path, toggl, now=at(0, 30))
    assert reply["outcome"] == "saved" and toggl.created == [] and "no project" in reply["reason"]


# ── saved / nothing ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,why", [
    ("lunch", "one word"),
    ("standup from 9 to 10 then the reorg draft", "clock"),
    ("email for 10 minutes then a call for 10 minutes", "covers 20 of 75m"),
])
def test_unsafe_text_is_saved_for_the_sweep_and_writes_no_entry(tmp_path, text, why):
    reply, code, toggl = run(text, tmp_path)
    assert code == 200 and reply["outcome"] == "saved" and why in reply["reason"]
    assert toggl.created == [] and reply["line"].startswith("saved for -1t: ")
    holes = [(at(10, 30), at(11, 15))]
    assert [t for _, t in vl.pending(DAY, holes, tmp_path / "v.jsonl")] == [f"[10:00-12:00, said 12:05] {text}"]


def test_empty_text_is_refused_and_not_stored(tmp_path):
    for text in ["", "   ", "…", None]:
        reply, code, toggl = run(text, tmp_path)
        assert code == 400 and reply["ok"] is False and toggl.created == []
    assert not (tmp_path / "v.jsonl").exists()


def test_a_full_block_has_nothing_to_fill(tmp_path):
    toggl = FakeToggl([("deep work", at(9, 0), at(12, 30))], at(12, 5))
    reply, _, toggl = run("reorg draft then lunch", tmp_path, toggl)
    assert reply["outcome"] == "nothing" and toggl.created == [] and reply["line"] == "nothing to fill 10:00-12:00"
    assert vl.pending(DAY, [(at(12, 30), at(12, 40))], tmp_path / "v.jsonl") == []


def test_a_toggl_outage_is_not_one_long_hole(tmp_path):
    toggl = FakeToggl([], at(12, 5))
    toggl.outage = True
    reply, _, toggl = run("reorg draft then lunch", tmp_path, toggl)
    assert reply["outcome"] == "saved" and toggl.created == []


def test_a_running_headless_sweep_keeps_the_fill_lock(tmp_path):
    import os
    (tmp_path / "fill.lock").write_text(f"{os.getppid()}\n")     # a live pid that is not ours
    reply, _, toggl = run("reorg draft then lunch", tmp_path)
    assert reply["outcome"] == "saved" and reply["reason"] == "a sweep is running" and toggl.created == []
    assert (tmp_path / "fill.lock").exists()                     # theirs: left alone


def test_the_fill_lock_is_released_after_a_write(tmp_path):
    run("reorg draft then lunch with the kids", tmp_path)
    assert not (tmp_path / "fill.lock").exists()


# ── retries ──────────────────────────────────────────────────────────────────

def test_a_retry_with_the_same_nonce_writes_nothing_twice(tmp_path):
    first, _, toggl = run("reorg draft then lunch with the kids", tmp_path)
    again, code, _ = run("reorg draft then lunch with the kids", tmp_path, toggl)
    assert code == 200 and again["repeat"] is True and again["entries"] == first["entries"]
    assert len(toggl.created) == len(first["entries"]) and no_overlap(toggl)


def test_the_same_words_under_a_new_nonce_are_one_dictation(tmp_path):
    first, _, toggl = run("reorg draft then lunch with the kids", tmp_path, nonce="a")
    again, _, _ = run("Reorg draft, then lunch with the kids.", tmp_path, toggl, now=at(12, 9), nonce="b")
    assert again["repeat"] is True and len(toggl.created) == len(first["entries"])


def test_new_words_after_a_fill_find_no_hole(tmp_path):
    _, _, toggl = run("reorg draft then lunch with the kids", tmp_path, nonce="a")
    n = len(toggl.created)
    again, _, _ = run("mostly planning and some email", tmp_path, toggl, now=at(12, 9), nonce="b")
    assert again["outcome"] == "nothing" and len(toggl.created) == n and no_overlap(toggl)


@pytest.mark.parametrize("landed", [False, True])
def test_a_try_that_failed_part_way_resumes_its_plan_on_retry(tmp_path, landed):
    toggl = FakeToggl(BLOCK, at(12, 5), fail_at=1, land_on_fail=landed)   # the 2nd create times out
    first, _, _ = run("reorg draft for about an hour then lunch with the kids", tmp_path, toggl)
    assert first["outcome"] == "logged" and "1 of 3" in first["reason"]
    assert [t for _, t in vl.pending(DAY, [(at(11, 30), at(12))], tmp_path / "v.jsonl")]   # the sweep still sees it
    again, _, _ = run("reorg draft for about an hour then lunch with the kids", tmp_path, toggl, now=at(12, 6))
    assert again["outcome"] == "logged" and again["reason"] == ""
    assert [(e["desc"], e["start"], e["end"]) for e in again["entries"]] == [
        ("reorg draft", "10:30", "11:15"), ("reorg draft", "11:30", "11:45"), ("lunch with the kids", "11:45", "12:00")]
    assert len(toggl.created) == 3 and no_overlap(toggl)                  # each exactly once
    assert vl.pending(DAY, [(at(10), at(12))], tmp_path / "v.jsonl") == []


def test_every_record_is_one_json_line_with_the_text_and_window(tmp_path):
    run("reorg draft then lunch with the kids", tmp_path)
    rows = [json.loads(l) for l in (tmp_path / "v.jsonl").read_text().splitlines()]
    assert [r["state"] for r in rows] == ["writing", "logged"]
    assert rows[-1]["text"] == "reorg draft then lunch with the kids" and rows[-1]["lo"] == "2026-12-29T10:00:00"
