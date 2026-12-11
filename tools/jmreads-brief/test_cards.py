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
