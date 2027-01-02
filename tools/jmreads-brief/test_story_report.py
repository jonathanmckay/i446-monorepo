"""story_report.py: the AI report a thumbs-up asks for. The model call and the
spawn are always injected or stubbed: no test reaches claude or JM's state."""
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import story_report as sr  # noqa: E402
import votes  # noqa: E402

REC = {"date": "2027-01-02", "source": "Techmeme", "sections": [{"name": "Techmeme", "items": [
    {"title": "Chip maker ships a 2nm part", "text": "It shipped on Monday.", "url": "",
     "src": ["https://example.com/a", "https://example.com/b"]},
    {"title": "Second", "text": "Other.", "url": "https://example.org/x"}]}]}
SID = "techmeme-2027-01-02"


def _setup(tmp_path, rec=REC, sid=SID):
    d = tmp_path / "jmreads" / "stories"
    d.mkdir(parents=True)
    (d / f"{sid}.json").write_text(json.dumps(rec))
    return d, [it["key"] for _, _, it in votes.brief_items(rec)]


def test_request_marks_pending_once_and_spawns_once(tmp_path):
    d, keys = _setup(tmp_path)
    calls = []
    spawn = lambda *a: calls.append(a)
    assert sr.get(SID, keys[0], stories_dir=d) is None
    assert sr.request(SID, keys[0], stories_dir=d, spawn=spawn) == "pending"
    assert sr.request(SID, keys[0], stories_dir=d, spawn=spawn) == "pending"      # phone + desktop: one writer
    assert calls == [(SID, keys[0], d, tmp_path / "jmreads" / "reports")]
    assert sr.get(SID, keys[0], stories_dir=d) == {"status": "pending", "text": ""}
    assert sr.load(d) == {(SID, keys[0]): {"status": "pending", "text": ""}}


def test_request_skips_bad_ids_missing_items_hidden_sources_and_bare_pytest(tmp_path):
    d, keys = _setup(tmp_path)
    _, vkeys = (lambda r: (None, [it["key"] for _, _, it in votes.brief_items(r)]))(
        {**REC, "source": "中文词汇"})
    (d / "vocab-2027-01-02.json").write_text(json.dumps({**REC, "source": "中文词汇"}))
    calls = []
    spawn = lambda *a: calls.append(a)
    assert sr.request("../etc", keys[0], stories_dir=d, spawn=spawn) == "skipped"
    assert sr.request(SID, "nope", stories_dir=d, spawn=spawn) == "skipped"
    assert sr.request(SID, "0" * 12, stories_dir=d, spawn=spawn) == "skipped"
    assert sr.request("techmeme-1999-01-01", keys[0], stories_dir=d, spawn=spawn) == "skipped"
    assert sr.request("vocab-2027-01-02", vkeys[0], stories_dir=d, spawn=spawn) == "skipped"   # "got it" is not a story
    assert sr.request(SID, keys[0], stories_dir=d) == "skipped"       # under pytest nothing starts by default
    assert calls == [] and not (tmp_path / "jmreads" / "reports").exists()


def test_request_never_raises_when_the_spawn_fails(tmp_path):
    d, keys = _setup(tmp_path)
    def boom(*a):
        raise OSError("no fork for you")
    assert sr.request(SID, keys[0], stories_dir=d, spawn=boom) == "failed"


def test_generate_writes_the_report_from_the_item_and_its_article(tmp_path):
    d, keys = _setup(tmp_path)
    seen = {}
    def ask(prompt):
        seen["prompt"] = prompt
        return "Context: a.\n\nWhat to know: b.\n\nWorth learning: c."
    def article(urls):
        seen["urls"] = urls
        return "ARTICLE BODY"
    rec = sr.generate(SID, keys[0], stories_dir=d, ask=ask, article=article)
    assert rec["status"] == "done" and rec["title"] == "Chip maker ships a 2nm part" and rec["source"] == "Techmeme"
    assert seen["urls"] == ["https://example.com/a", "https://example.com/b"]     # src, stored by the writers
    assert "Chip maker ships a 2nm part" in seen["prompt"] and "It shipped on Monday." in seen["prompt"]
    assert "ARTICLE BODY" in seen["prompt"] and "What should I know / learn" in seen["prompt"]
    assert sr.get(SID, keys[0], stories_dir=d) == {"status": "done", "text": "Context: a.\n\nWhat to know: b.\n\nWorth learning: c."}
    # Done is final: a second thumbs-up neither respawns nor rewrites.
    assert sr.request(SID, keys[0], stories_dir=d, spawn=lambda *a: 1 / 0) == "done"
    assert sr.generate(SID, keys[0], stories_dir=d, ask=lambda p: "other")["text"].startswith("Context: a.")
    # An item with no src falls back to its own link.
    sr.generate(SID, keys[1], stories_dir=d, ask=ask, article=article)
    assert seen["urls"] == ["https://example.org/x"]


def test_generate_fails_quietly_and_a_later_thumbs_up_retries(tmp_path):
    d, keys = _setup(tmp_path)
    assert sr.generate(SID, keys[0], stories_dir=d, ask=lambda p: "", article=lambda u: "")["status"] == "failed"
    assert sr.get(SID, keys[0], stories_dir=d) == {"status": "failed", "text": ""}
    def boom(p):
        raise RuntimeError("model fell over")
    assert sr.generate(SID, keys[0], stories_dir=d, ask=boom, article=lambda u: "")["status"] == "failed"
    assert sr.generate(SID, "0" * 12, stories_dir=d, ask=lambda p: "x")["error"] == "no such item"
    calls = []
    assert sr.request(SID, keys[0], stories_dir=d, spawn=lambda *a: calls.append(a)) == "pending"
    assert len(calls) == 1


def test_a_stale_pending_reads_as_failed_and_old_reports_are_pruned(tmp_path):
    d, keys = _setup(tmp_path)
    sr.request(SID, keys[0], stories_dir=d, spawn=lambda *a: None)
    p = tmp_path / "jmreads" / "reports" / f"{SID}--{keys[0]}.json"
    rec = json.loads(p.read_text())
    rec["t"] = time.time() - sr.PENDING_TTL - 5
    p.write_text(json.dumps(rec))
    assert sr.get(SID, keys[0], stories_dir=d)["status"] == "failed"
    calls = []
    assert sr.request(SID, keys[0], stories_dir=d, spawn=lambda *a: calls.append(a)) == "pending" and calls
    os.utime(p, (time.time() - (sr.KEEP_DAYS + 1) * 86400,) * 2)
    assert sr.load(d) == {} and not p.exists()


def test_the_detached_child_runs_the_claude_call_with_the_subscription_flags(tmp_path):
    """The real spawn path, end to end, against a stub binary: request()
    returns at once, the child writes the report, and the call carries the
    same flags as techmeme_brief._claude with no API key in its environment."""
    d, keys = _setup(tmp_path, {**REC, "sections": [{"name": "Techmeme", "items": [REC["sections"][0]["items"][1] | {"url": ""}]}]})
    key = [it["key"] for _, _, it in votes.brief_items(json.loads((d / f"{SID}.json").read_text()))][0]
    stub = tmp_path / "claude-stub"
    stub.write_text("#!/bin/sh\n"
                    f"echo \"$@\" > '{tmp_path}/args'; env > '{tmp_path}/env'; cat > '{tmp_path}/prompt'\n"
                    "sleep 1\n"
                    "echo '{\"result\": \"Context: stub.\", \"is_error\": false}'\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    env = {**os.environ, "JMREADS_CLAUDE": str(stub), "ANTHROPIC_API_KEY": "sk-should-never-reach-the-child"}
    env.pop("PYTEST_CURRENT_TEST", None)
    t0 = time.time()
    r = subprocess.run([sys.executable, "-c",
                        "import sys; sys.path.insert(0, sys.argv[1]); import story_report as sr; from pathlib import Path; "
                        "print(sr.request(sys.argv[2], sys.argv[3], stories_dir=Path(sys.argv[4])))",
                        str(HERE), SID, key, str(d)], capture_output=True, text=True, env=env, timeout=30)
    assert r.stdout.strip() == "pending", r.stderr
    assert time.time() - t0 < 1.0 or sr.get(SID, key, stories_dir=d)["status"] == "pending"   # did not wait for the stub's sleep
    for _ in range(100):
        if (sr.get(SID, key, stories_dir=d) or {}).get("status") == "done":
            break
        time.sleep(0.1)
    assert sr.get(SID, key, stories_dir=d) == {"status": "done", "text": "Context: stub."}
    # (the empty --tools value is lost to the stub's echo)
    assert (tmp_path / "args").read_text().split() == ["-p", "--model", "sonnet", "--output-format", "json", "--tools", "--strict-mcp-config"]
    assert "ANTHROPIC_API_KEY" not in (tmp_path / "env").read_text()
    assert "Second" in (tmp_path / "prompt").read_text()
    assert "done" in (tmp_path / "jmreads" / LOG).read_text()


LOG = sr.LOG_NAME
