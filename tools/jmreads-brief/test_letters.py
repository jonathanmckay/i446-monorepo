"""letters.py: the Stratechery Plus feed swap, and no poem left behind."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import letters  # noqa: E402


def test_public_stratechery_feed_by_default():
    feeds = dict(letters.rss_feeds({}))
    assert feeds["Stratechery"] == "https://stratechery.com/feed/"
    assert feeds == dict(letters.RSS)


def test_stratechery_rss_env_replaces_public_feed_only():
    url = "https://stratechery.passport.online/feed/rss/TOKEN?a=b"
    feeds = letters.rss_feeds({"STRATECHERY_RSS": url})
    assert dict(feeds)["Stratechery"] == url
    assert [n for n, _ in feeds] == [n for n, _ in letters.RSS]
    assert {u for n, u in feeds if n != "Stratechery"} == {u for n, u in letters.RSS if n != "Stratechery"}


def test_non_https_stratechery_rss_ignored():
    assert dict(letters.rss_feeds({"STRATECHERY_RSS": "http://x"}))["Stratechery"] == "https://stratechery.com/feed/"


def test_env_file_value_with_equals(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("GMAIL_USER=a\nSTRATECHERY_RSS='https://s.example/rss?k=v'\n")
    monkeypatch.setattr(letters, "ENV_FILE", env)
    assert dict(letters.rss_feeds())["Stratechery"] == "https://s.example/rss?k=v"


def test_mary_oliver_poem_removed():
    assert not hasattr(letters, "poem_story") and not hasattr(letters, "OLIVER")
