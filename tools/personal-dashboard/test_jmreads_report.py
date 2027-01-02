"""AI report on a thumbs-upped jm reads item (2027-01-02): the vote route
asks for it, /jmreads/report serves it, /api/reads carries it on the item.
Stories, ledger and reports are in tmp_path; the writer is never started."""
import json
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import jmreads  # noqa: E402
import jmreads_stories as js  # noqa: E402

SID = "techmeme-2027-01-02"
REC = {"date": "2027-01-02", "source": "Techmeme", "kind": "Tech brief", "title": "Tech brief",
       "sections": [{"name": "Techmeme", "items": [{"title": "Chip ships", "text": "It shipped.", "url": "", "src": ["https://example.com/a"]},
                                                   {"title": "Second", "text": "Other.", "url": ""}]}]}


@pytest.fixture
def site(tmp_path, monkeypatch):
    import dashboard
    d = tmp_path / "jmreads" / "stories"
    d.mkdir(parents=True)
    (d / f"{SID}.json").write_text(json.dumps(REC))
    monkeypatch.setattr(js.jm_votes, "STORIES_DIR", d)
    monkeypatch.setattr(js, "STORIES_DIR", d)
    monkeypatch.setenv("VAULT_MOBILE_FEEDBACK", str(tmp_path / "jmreads" / "feedback.jsonl"))
    asked = []
    real = js.story_report.request
    monkeypatch.setattr(js.story_report, "request",
                        lambda s, k, **kw: (asked.append((s, k)), real(s, k, spawn=lambda *a: None, **kw))[1])
    keys = [it["key"] for _, _, it in js.jm_votes.brief_items(REC)]
    return dashboard.app.test_client(), d, keys, asked


def test_thumbs_up_records_the_vote_and_asks_for_a_report(site, tmp_path):
    c, d, keys, asked = site
    r = c.post("/jmreads/vote", json={"story": SID, "key": keys[0], "vote": 1})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "error": None, "report": "pending"}
    assert asked == [(SID, keys[0])]
    assert json.loads((tmp_path / "jmreads" / "feedback.jsonl").read_text())["vote"] == 1
    assert c.get(f"/jmreads/report?story={SID}&key={keys[0]}").get_json() == {"status": "pending", "text": ""}


def test_thumbs_down_and_clear_ask_for_nothing(site):
    c, d, keys, asked = site
    for v in (-1, 0):
        assert c.post("/jmreads/vote", json={"story": SID, "key": keys[1], "vote": v}).get_json()["report"] is None
    assert c.post("/jmreads/vote", json={"story": SID, "key": "0" * 12, "vote": 1}).status_code == 404
    assert asked == []
    assert c.get(f"/jmreads/report?story={SID}&key={keys[1]}").get_json() == {"status": "none", "text": ""}
    assert c.get("/jmreads/report?story=../x&key=y").get_json()["status"] == "none"


def test_a_report_that_cannot_start_leaves_the_vote_saved(site, tmp_path, monkeypatch):
    c, d, keys, asked = site
    def boom(*a, **k):
        raise RuntimeError("writer exploded")
    monkeypatch.setattr(js.story_report, "request", boom)
    r = c.post("/jmreads/vote", json={"story": SID, "key": keys[0], "vote": 1})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "error": None, "report": None}
    assert json.loads((tmp_path / "jmreads" / "feedback.jsonl").read_text())["vote"] == 1


def test_the_finished_report_rides_on_its_item_in_the_feed(site):
    c, d, keys, asked = site
    c.post("/jmreads/vote", json={"story": SID, "key": keys[0], "vote": 1})
    js.story_report.generate(SID, keys[0], stories_dir=d, ask=lambda p: "Context: x.\nWhat to know: y.", article=lambda u: "")
    assert c.get(f"/jmreads/report?story={SID}&key={keys[0]}").get_json() == {"status": "done", "text": "Context: x.\nWhat to know: y."}
    items = js.load_stories(today=date(2027, 1, 2), stories_dir=d)[0]["sections"][0]["items"]
    assert items[0]["report"] == {"status": "done", "text": "Context: x.\nWhat to know: y."} and items[0]["vote"] == 1
    assert items[1]["report"] is None and "src" not in items[0]


def test_page_renders_the_report_collapsed_and_escaped(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    page = jmreads.page("")
    fn = re.search(r"function reportHtml\(it\) \{.*?\n\}", page, re.S).group(0)
    f = tmp_path / "r.js"
    f.write_text("const esc = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;');\n" + fn + """
console.log(JSON.stringify([
  reportHtml({}), reportHtml({report: null}), reportHtml({report: {status: 'failed', text: ''}}),
  reportHtml({report: {status: 'pending', text: ''}}),
  reportHtml({report: {status: 'done', text: 'Context: <b>a</b>\\nWhat to know: b'}}),
]));
""", encoding="utf-8")
    r = subprocess.run([node, str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    none, null, failed, pending, done = json.loads(r.stdout)
    assert none == null == failed == ""
    assert "Writing report" in pending
    assert done.startswith('<details class="report"><summary>') and "Context: &lt;b>a&lt;/b><br>What to know: b" in done
    assert 'class="report-slot"' in page and "/jmreads/report?story=" in page
