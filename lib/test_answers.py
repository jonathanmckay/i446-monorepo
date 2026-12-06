"""lib/answers.py: the review-answers journal (first tenant /2s)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import answers  # noqa: E402


def test_append_writes_only_changes_and_newest_wins(tmp_path):
    w = answers.append("2s", "2026-11", {"title": "A", "highlight": "h"}, "t", ts="2026-12-01T00:00:00Z", d=tmp_path)
    assert len(w) == 2
    assert answers.append("2s", "2026-11", {"title": "A"}, "t", ts="2026-12-02T00:00:00Z", d=tmp_path) == []
    answers.append("2s", "2026-11", {"title": "B"}, "t", ts="2026-12-03T00:00:00Z", d=tmp_path)
    assert answers.latest("2s", answers.journal_files(tmp_path)) == {"2026-11": {"title": "B", "highlight": "h"}}


def test_empty_text_clears_an_answer(tmp_path):
    answers.append("2s", "2026-11", {"title": "A"}, "t", ts="2026-12-01T00:00:00Z", d=tmp_path)
    answers.append("2s", "2026-11", {"title": ""}, "t", ts="2026-12-02T00:00:00Z", d=tmp_path)
    assert answers.latest("2s", answers.journal_files(tmp_path)) == {"2026-11": {}}


def test_unknown_question_is_refused(tmp_path):
    try:
        answers.append("2s", "2026-11", {"titel": "x"}, "t", d=tmp_path)
    except KeyError:
        return
    raise AssertionError("typo accepted as a new question")


def test_order_across_host_files_is_by_ts_not_file(tmp_path):
    (tmp_path / "ix-2026.jsonl").write_text(json.dumps(
        {"ts": "2026-12-05T00:00:00Z", "kind": "2s", "period": "2026-11", "q": "title", "text": "newer", "host": "ix"}) + "\n")
    (tmp_path / "straylight-2026.jsonl").write_text(json.dumps(
        {"ts": "2026-12-04T00:00:00Z", "kind": "2s", "period": "2026-11", "q": "title", "text": "older", "host": "straylight"}) + "\n"
        + "{torn line\n")
    assert answers.latest("2s", answers.journal_files(tmp_path))["2026-11"]["title"] == "newer"


def test_clean_strips_excel_nbsp_and_keeps_newlines():
    assert answers.clean("Hiring is #1\xa0") == "Hiring is #1"
    assert answers.clean(" a  \r\n b ") == "a\n b"


def test_catch_up_is_idempotent(tmp_path):
    answers.append("2s", "2026-11", {"title": "A"}, "t", ts="2026-12-01T00:00:00Z", d=tmp_path)
    c = answers.connect(tmp_path / "a.db")
    assert answers.catch_up(c, tmp_path)["inserted"] == 1
    assert answers.catch_up(c, tmp_path)["inserted"] == 0


def test_store_image_is_content_hashed_and_idempotent(tmp_path):
    a = answers.store_image("2s", "2026-11", "pic", b"\x89PNG-small", "png", vault=tmp_path)
    b = answers.store_image("2s", "2026-11", "pic", b"\x89PNG-small", "png", vault=tmp_path)
    c = answers.store_image("2s", "2026-11", "pic", b"\x89PNG-other", "png", vault=tmp_path)
    assert a == b != c
    assert a.startswith("z_asts/g245--2s--2026-11-pic-") and answers.is_stored_image(a)
    assert len(list((tmp_path / "z_asts").iterdir())) == 2


def test_is_stored_image_rejects_paths_outside_the_naming_rule():
    assert not answers.is_stored_image("z_asts/Pasted image 2026.png")
    assert not answers.is_stored_image("/Users/x/Desktop/a.png")
    assert not answers.is_stored_image("z_asts/../secret")
