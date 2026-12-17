"""today_card goals parsing and vocab_card sentence trimming / word reuse."""
import json
from datetime import date

import today_card
import vocab_card

BO = """## 0₲
- [ ]
- [x] 60m on f693 {30}
- [ ] 1600分 {15}

### 以后的目标
- [ ] old deferred goal {10}

## -1₲

- 卯 😈
    - [ ]
- 巳 📧 ☀️
    - [x] 300分 {10}
"""


def test_goals_today_only_not_deferred():
    g = today_card.goals(BO)
    assert g["title"] == "Goals · 2 for today"
    assert "✓ 60m on f693 {30}" in g["text"] and "· 1600分 {15}" in g["text"]
    assert "old deferred" not in g["text"]
    assert "✓ 巳 300分 {10}" in g["text"]


def test_goals_empty_says_so():
    assert "none set yet" in today_card.goals("## 0₲\n- [ ] \n## -1₲\n- 卯\n    - [ ] \n")["text"]


def test_weekday_letter_thursday_is_k():
    assert today_card.build_story(date(2026, 12, 10), [])["title"] == "Today · K · Dec 10"


def test_trim_keeps_short_and_cuts_name_lists():
    assert vocab_card.trim("普京先生则在变本加厉地实施镇压。", "变本加厉") == "普京先生则在变本加厉地实施镇压。"
    s = "至此，2026年已有60名落马中管干部被处分并移送司法，此前57人为：" + "、".join(["冯志斌"] * 40) + "。"
    out = vocab_card.trim(s, "落马")
    assert "落马" in out and len(out) <= vocab_card.MAX_SENT + 2 and "冯志斌" not in out


def test_recent_words_read_from_past_vocab_files(tmp_path):
    rec = {"sections": [{"items": [{"title": "蛛丝马迹 (zhū sī mǎ jì)", "text": "x"}]}]}
    (tmp_path / "vocab-2026-12-09.json").write_text(json.dumps(rec, ensure_ascii=False))
    (tmp_path / "vocab-2026-11-01.json").write_text(json.dumps(rec, ensure_ascii=False))
    assert vocab_card.recent_words(tmp_path, date(2026, 12, 10)) == {"蛛丝马迹"}


def test_vocab_item_word_then_pinyin_meaning_then_sentence():
    it = vocab_card.vocab_item("维持原判", "wéi chí yuán pàn", "upholds the original verdict", "裁定驳回上诉，维持原判。")
    assert it["title"] == "维持原判"
    first, sentence = it["text"].split("\n\n")
    assert first == "wéi chí yuán pàn · upholds the original verdict" and sentence == "裁定驳回上诉，维持原判。"


def test_today_card_is_weather_only(tmp_path, monkeypatch):
    """2026-12-17, JM: "remove cal goals and vocab". Calendar and goals must
    not even be consulted."""
    def boom(*a, **k):
        raise AssertionError("calendar/goals must not be built")
    monkeypatch.setattr(today_card, "weather", lambda day: {"title": "Weather · 60° / 50° · 0% rain", "text": "x"})
    monkeypatch.setattr(today_card, "calendar", boom)
    monkeypatch.setattr(today_card, "goals", boom)
    assert today_card.ITEMS == ("weather",)
    assert today_card.main(["--force", "--out", str(tmp_path)]) == 0
    rec = json.loads(next(tmp_path.glob("today-*.json")).read_text())
    assert [i["title"] for i in rec["sections"][0]["items"]] == ["Weather · 60° / 50° · 0% rain"]


def test_today_card_writes_nothing_when_weather_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(today_card, "weather", lambda day: None)
    assert today_card.main(["--force", "--out", str(tmp_path)]) == 1
    assert not list(tmp_path.iterdir())


def test_today_card_cut_is_a_noop_without_force(tmp_path, monkeypatch):
    """2026-12-17, JM in /1hcmc: "Cut the today card"."""
    def boom(*a, **k):
        raise AssertionError("the cut today card must not fetch anything")
    monkeypatch.setattr(today_card, "weather", boom)
    assert today_card.ENABLED is False
    assert today_card.main(["--out", str(tmp_path)]) == 0
    assert not list(tmp_path.iterdir())


def test_vocab_card_retired_is_a_noop_without_force(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("retired vocab card must not read briefs or call Claude")
    monkeypatch.setattr(vocab_card, "chinese_sentences", boom)
    monkeypatch.setattr(vocab_card, "_claude", boom)
    assert vocab_card.ENABLED is False
    assert vocab_card.main(["--out", str(tmp_path)]) == 0
    assert not list(tmp_path.iterdir())


def test_vocab_card_force_still_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(vocab_card, "chinese_sentences", lambda d, t: ["裁定驳回上诉，维持原判。"])
    monkeypatch.setattr(vocab_card, "_claude", lambda prompt, timeout=600: json.dumps(
        [{"word": "维持原判", "pinyin": "wéi chí yuán pàn", "meaning": "upholds the verdict", "sentence": "裁定驳回上诉，维持原判。"}]))
    assert vocab_card.main(["--force", "--out", str(tmp_path)]) == 0
    assert [p.name.startswith("vocab-") for p in tmp_path.iterdir()] == [True]
