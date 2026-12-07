"""votes.py must key items exactly as vault-mobile does, or desktop and phone
votes on the same story never meet."""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import votes  # noqa: E402

REC = {"date": "2026-12-07", "source": "Techmeme", "sections": [
    {"name": "Techmeme", "items": [{"title": "A", "text": "x"}, {"title": "A", "text": "x"}, {"title": "", "text": "only text"}]}]}


def test_keys_match_vault_mobile(tmp_path, monkeypatch):
    (tmp_path / "v").mkdir()
    for k, v in {"VAULT_MOBILE_VAULT": tmp_path / "v", "VAULT_MOBILE_TOKENS": tmp_path / "t.json",
                 "VAULT_MOBILE_CACHE": tmp_path / "c.json", "VAULT_MOBILE_APPENDS": tmp_path / "a.json",
                 "VAULT_MOBILE_VERSIONS": tmp_path / "vers"}.items():
        monkeypatch.setenv(k, str(v))
    sys.path.insert(0, str(HERE.parent / "vault-mobile"))
    for m in ("server", "manifest"):
        sys.modules.pop(m, None)
    import server
    assert list(votes.brief_items(REC)) == list(server._brief_items(REC))


def test_record_current_recent_roundtrip(tmp_path):
    d = tmp_path / "stories"
    d.mkdir()
    (d / "techmeme-2026-12-07.json").write_text(json.dumps(REC))
    led = tmp_path / "feedback.jsonl"
    keys = [it["key"] for _, _, it in votes.brief_items(REC)]
    assert keys[1] == keys[0] + "-1"
    assert votes.record("techmeme-2026-12-07", keys[0], 1, "desktop", stories_dir=d, path=led) == (200, "")
    assert votes.record("techmeme-2026-12-07", keys[2], -1, "desktop", stories_dir=d, path=led)[0] == 200
    assert votes.record("techmeme-2026-12-07", keys[2], 0, "desktop", stories_dir=d, path=led)[0] == 200
    assert votes.record("techmeme-2026-12-07", "0" * 12, 1, "desktop", stories_dir=d, path=led)[0] == 404
    assert votes.record("../etc", keys[0], 1, "desktop", stories_dir=d, path=led)[0] == 400
    assert votes.record("techmeme-2026-12-07", keys[0], True, "desktop", stories_dir=d, path=led)[0] == 400
    assert votes.current("techmeme-2026-12-07", path=led) == {keys[0]: 1}
    got = votes.recent(days=10_000, path=led, stories_dir=d)
    assert got == [{"title": "A", "gist": "x", "vote": 1}]
