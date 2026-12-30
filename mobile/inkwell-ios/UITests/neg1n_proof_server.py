#!/usr/bin/env python3
"""Proof server for the Neon Watch UI tests (UITests/Watch), 2026-12-29.

  python3 UITests/neg1n_proof_server.py [port=18431]
  python3 UITests/neg1n_proof_check.py  [port=18431]   # server-side checks, no simulator


The REAL Flask app (tools/watch/neg1n_status.py) and the REAL lib/voice_log,
neon_blocks and goal route, with every outside system replaced:
  HOME           a fresh temp directory, so build-order.md, the voice store, the
                 fill lock and the diag log are scratch files
  Toggl          StubToggl in memory (voice_log.LiveToggl is replaced)
  Todoist        lib/todoist._request / create_task record calls, send nothing
  did-fast.py    a stub script that stamps the scratch build order and logs argv
  Neon ledger    fixture numbers
  network        urllib.request.urlopen refuses any non-loopback host and records it
Served like the Funnel: 127.0.0.1:<port>/neg1n/..., Bearer e2e.
GET /__state, POST /__reset as UITests/fake_neg1n.py (the swipe test runs against this too).
"""
import datetime as dt, json, os, sys, tempfile, time, urllib.request
from pathlib import Path

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18431
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
HOME = Path(tempfile.mkdtemp(prefix="neg1n-proof-")).resolve()
(HOME / "vault/g245/5e-1").mkdir(parents=True, exist_ok=True)
if not (HOME / "i446-monorepo").exists():
    (HOME / "i446-monorepo").symlink_to(REPO)          # read-only use: config/block-rituals.json, lib/
os.environ["HOME"] = str(HOME)
os.environ.pop("XDG_STATE_HOME", None)
os.environ.pop("TOGGL_API_KEY", None)
os.environ["TODOIST_API_TOKEN"] = "stub"

BLOCKED = []
_real_urlopen = urllib.request.urlopen
def _guard(req, *a, **k):
    url = req if isinstance(req, str) else req.full_url
    if not url.startswith(("http://127.0.0.1", "http://localhost")):
        BLOCKED.append(url)
        raise RuntimeError("proof server: outbound call blocked: " + url)
    return _real_urlopen(req, *a, **k)
urllib.request.urlopen = _guard

sys.path.insert(0, str(REPO / "tools" / "watch"))
import neg1n_status as ns          # noqa: E402
import neon_blocks as nb           # noqa: E402
import todoist as td               # noqa: E402
import voice_log as vl             # noqa: E402

assert str(ns.BUILD_ORDER).startswith(str(HOME)) and str(nb.BUILD_ORDER).startswith(str(HOME))
assert str(vl.STORE).startswith(str(HOME)) and str(vl.FILL_LOCK).startswith(str(HOME))

DIDFAST_LOG = HOME / "didfast-calls.jsonl"
STUB_DIDFAST = HERE / "neg1n_stub_did_fast.py"
ns.DID_FAST = STUB_DIDFAST
ns._today_watch = lambda: {"points": 321, "calories": 1200, "hcbp_hcbc": 50, "prayers": 2, "hcmp_minutes": 15}
ns.ibx_badge = lambda: ""
RITUALS = ns.load_rituals()
FIXTURE_NOT_DONE = ["سمش", "-1ibx", "-1t"]

TODOIST = []
def _td_request(method, path, body=None):
    TODOIST.append({"method": method, "path": path, "body": body})
    return {"results": []} if method == "GET" else {"id": f"stub-{len(TODOIST)}"}
def _td_create(content, **kw):
    TODOIST.append({"method": "create_task", "content": content, **kw})
    return {"id": f"stub-{len(TODOIST)}", "content": content}
td._request, td.create_task = _td_request, _td_create


class StubToggl:
    """The window being described already holds entries; holes are what they leave."""
    def __init__(self):
        self.reset()
    def reset(self, entries=None, now=None):
        self.now = now or pinned_now()
        self.created = []
        if entries is None:
            now = pinned_now()
            lo, hi = vl.window(now)
            m = lambda n: lo + dt.timedelta(minutes=n)   # noqa: E731
            entries = [("kn47 standup", m(0), m(30), "m5x2"), ("1:1 dana", m(75), m(90), "i9"),
                       ("email", m(120), m(140), "i9")]
        self.entries = [{"id": i + 1, "desc": d, "start": s, "end": e, "code": c} for i, (d, s, e, c) in enumerate(entries)]
        self.fixture = [dict(e) for e in self.entries]
    def day(self, day):
        now = self.now or dt.datetime.now()
        d0 = dt.datetime.combine(day, dt.time())
        end = min(now, d0 + dt.timedelta(days=1))
        mine = sorted((e for e in self.entries if e["end"] > d0 and e["start"] < end), key=lambda e: e["start"])
        holes, cur = [], d0
        for e in mine:
            if e["start"] > cur:
                holes.append((cur, min(e["start"], end)))
            cur = max(cur, e["end"])
        if cur < end:
            holes.append((cur, end))
        return [dict(e) for e in mine], [h for h in holes if h[1] > h[0]]
    def create(self, desc, start, end, project):
        sys.path.insert(0, str(REPO)) if str(REPO) not in sys.path else None
        from mcp.toggl_server.config import with_agent_tag, with_subproject_tag   # the real tag helper
        row = {"id": 9000 + len(self.created), "desc": desc, "start": start, "end": end, "code": project,
               "tags": with_agent_tag(with_subproject_tag(project, None))}
        self.entries.append(row)
        self.created.append(row)
        return row

def pinned_now():
    """The describe path's clock: 5 minutes into the current 2-hour slot, so
    "the last two hours" is always the whole slot that just ended, whenever
    the proof is run. Only voice_log sees it; status and goals use the real clock."""
    n = dt.datetime.now().replace(second=0, microsecond=0)
    return n.replace(hour=n.hour - n.hour % 2, minute=5)

TOGGL = StubToggl()
vl.LiveToggl = lambda: TOGGL
_real_handle = vl.handle
vl.handle = lambda text, nonce="": _real_handle(text, nonce, pinned_now())
(HOME / "Library" / "Logs").mkdir(parents=True, exist_ok=True)

REQUESTS, FOREIGN = [], [False]
FAIL = {"n": 0}      # POST /__fail {"n": N}: the next N describe/goal calls answer 503 before reaching the app


def write_fixture():
    block = ns.current_block()
    lines = ["# build order (scratch)", "", "## -1₲", ""]
    for g in nb.BRANCHES:
        stamps = "".join(" " + r["emoji"] for r in RITUALS if g == block and r["tag"] not in FIXTURE_NOT_DONE)
        lines += [f"- {g}{stamps}", "    - [ ] "]
    lines += ["", "## 0₲", "", "- [ ] ", ""]
    ns.BUILD_ORDER.write_text("\n".join(lines), encoding="utf-8")


def reset():
    write_fixture()
    REQUESTS.clear(); TODOIST.clear(); BLOCKED.clear(); FOREIGN[0] = False; FAIL["n"] = 0
    TOGGL.reset()
    for p in (vl.STORE, DIDFAST_LOG):
        if p.exists():
            p.unlink()


def _rows(rows):
    return [{"id": e["id"], "start": f"{e['start']:%H:%M:%S}", "end": f"{e['end']:%H:%M:%S}", "desc": e["desc"],
             "project": e.get("code"), "tags": e.get("tags") or []} for e in sorted(rows, key=lambda e: e["start"])]


def state():
    st = ns.compute_status()
    allrows = sorted(TOGGL.entries, key=lambda e: e["start"])
    text = ns.BUILD_ORDER.read_text(encoding="utf-8")
    sec = text[text.index("## -1₲"):text.index("## 0₲")]
    blk = st.get("block")
    block_lines = []
    if blk:
        ls = sec.split("\n")
        i = next(k for k, l in enumerate(ls) if l.startswith(f"- {blk}"))
        block_lines = [ls[i]] + [l for l in ls[i + 1:i + 12]][: next((k for k, l in enumerate(ls[i + 1:]) if l.startswith("- ")), 0)]
    return {
        "requests": REQUESTS,
        "completions": [{"at": r["at"], "tag": r["body"].get("tag"), "body": r["body"]} for r in REQUESTS
                        if r["path"] == "/api/neg1n/complete" and r["authorised"]],
        "describes": [r["body"] for r in REQUESTS if r["path"] == "/api/neg1n/describe"],
        "goals": [r["body"] for r in REQUESTS if r["path"] == "/api/neg1n/goal"],
        "block": blk, "not_done": st.get("not_done", []), "done": st.get("done", []),
        "foreign_token": FOREIGN[0],
        "toggl_existing": _rows(TOGGL.fixture), "toggl_created": _rows(TOGGL.created),
        "toggl_overlaps": sum(1 for a, b in zip(allrows, allrows[1:]) if a["end"] > b["start"]),
        "todoist_calls": TODOIST,
        "build_order_block": block_lines,
        "did_fast_calls": [json.loads(l) for l in DIDFAST_LOG.read_text().splitlines()] if DIDFAST_LOG.exists() else [],
        "voice_store": [json.loads(l) for l in vl.STORE.read_text().splitlines()] if vl.STORE.exists() else [],
        "outbound_blocked": BLOCKED,
    }


def wsgi(environ, start_response):
    path, method = environ.get("PATH_INFO", ""), environ["REQUEST_METHOD"]
    def send(code, obj):
        data = json.dumps(obj, ensure_ascii=False, default=str).encode()
        start_response(f"{code} X", [("Content-Type", "application/json"), ("Content-Length", str(len(data)))])
        return [data]
    if path == "/__state":
        return send(200, state())
    if path == "/__reset" and method == "POST":
        reset()
        return send(200, {"ok": True})
    if path == "/__fail" and method == "POST":
        n = int(environ.get("CONTENT_LENGTH") or 0)
        FAIL["n"] = int(json.loads(environ["wsgi.input"].read(n) or b"{}").get("n", 1))
        return send(200, {"ok": True, "n": FAIL["n"]})
    if not path.startswith("/neg1n/"):
        return send(404, {"error": "no route"})
    n = int(environ.get("CONTENT_LENGTH") or 0)
    raw = environ["wsgi.input"].read(n) if n else b""
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        body = {}
    auth = environ.get("HTTP_AUTHORIZATION", "")
    ok = auth == "Bearer e2e"
    REQUESTS.append({"at": time.time(), "method": method, "path": path[len("/neg1n"):], "body": body, "authorised": ok})
    if not ok:
        FOREIGN[0] = FOREIGN[0] or bool(auth)
        return send(401, {"error": "bad token"})
    if FAIL["n"] > 0 and path.endswith(("/describe", "/goal")):
        FAIL["n"] -= 1
        REQUESTS[-1]["answered"] = 503
        return send(503, {"ok": False})
    import io
    environ = dict(environ, PATH_INFO=path[len("/neg1n"):], **{"wsgi.input": io.BytesIO(raw)})   # as the Funnel strips it
    return ns.app.wsgi_app(environ, start_response)


if __name__ == "__main__":
    reset()
    from werkzeug.serving import run_simple
    print(f"proof server on http://127.0.0.1:{PORT}/neg1n  HOME={HOME}", flush=True)
    run_simple("127.0.0.1", PORT, wsgi, threaded=True)
