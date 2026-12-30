#!/usr/bin/env python3
"""Throwaway stand-in for the dtd server (tools/did/dtd.py) and the vault
server (tools/vault-mobile/server.py), for the iOS proof tests in this folder
(2026-12-29). Stdlib only, loopback only, makes no outbound call: Toggl, Neon
and Todoist do not exist here. It serves fixtures from memory and records
every request it gets.

  python3 UITestsNits/fake_nits.py [port=18411]

GET  /__state  {"requests": [...], "starts": [...], "dones": [...], "drops": [...], "note": "..."}
POST /__reset  back to the fixture
"""
import hashlib, json, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18411
NOTE_PATH = "z_ibx/new-notes.md"
LOCK = threading.Lock()
S = {}


def fixture_tasks():
    def t(i, title, est, pts, domain, color):
        return {"id": f"fx{i}", "raw": f"{title} ({est}) [{pts}]", "title": title, "est": est, "points": pts,
                "domain": domain, "color": color, "recurring": False, "running": False}
    return [t(1, "write the proof note", 15, 20, "i447", "#7aa2f7"),
            t(2, "call the plumber", 10, 5, "xk87", "#e0af68"),
            t(3, "review rent roll", 30, 40, "m5x2", "#9ece6a"),
            t(4, "stretch", 5, 3, "hcb", "#f7768e"),
            t(5, "read a chapter", 20, 10, "hcmc", "#bb9af7")]


def reset():
    S.update(tasks=fixture_tasks(), requests=[], starts=[], dones=[], drops=[], note="", points=0, done=0)


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json", headers=None):
        data = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw or b"{}")
        except Exception:
            return {"_raw": raw.decode("utf-8", "replace")}

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        with LOCK:
            if u.path == "/__state":
                return self._send(200, {k: S[k] for k in ("requests", "starts", "dones", "drops", "note")})
            S["requests"].append({"t": time.time(), "m": "GET", "p": self.path})
            if u.path == "/api/tasks":
                return self._send(200, {"ok": True, "tasks": S["tasks"],
                                        "summary": {"points": S["points"], "done": S["done"]}})
            if u.path == "/api/delay-options":
                return self._send(200, {"ok": True, "blocks": [], "minutes": [15, 30, 60]})
            if u.path == "/manifest":
                n = S["note"]
                return self._send(200, {"generated_at": "2026-12-29T00:00:00", "subset_version": "e2e", "count": 1,
                                        "total_bytes": len(n.encode()), "skipped_large": 0,
                                        "files": [{"p": NOTE_PATH, "m": 1, "s": len(n.encode()), "h": sha(n)}]},
                                  headers={"ETag": '"' + sha(n)[:12] + '"'})
            if u.path == "/file":
                if q.get("p", [""])[0] != NOTE_PATH:
                    return self._send(404, {"error": "not in the fixture"})
                n = S["note"]
                return self._send(200, n, "text/plain; charset=utf-8",
                                  {"X-Sha256": sha(n), "X-Manifest-Sha256": sha(n)})
        self._send(404, {"ok": False, "error": "fake: no such route"})

    def do_POST(self):
        u = urlparse(self.path)
        b = self._body()
        with LOCK:
            if u.path == "/__reset":
                reset()
                return self._send(200, {"ok": True})
            S["requests"].append({"t": time.time(), "m": "POST", "p": self.path, "body": b})
            if u.path == "/api/start":
                S["starts"].append(b)
                title = ""
                for t in S["tasks"]:
                    t["running"] = t["id"] == b.get("id")
                    if t["running"]:
                        title = t["title"]
                S["tasks"].sort(key=lambda t: not t["running"])
                return self._send(200, {"ok": True, "clean": title, "project": "fake"})
            if u.path == "/api/done":
                S["dones"].append(b)
                hit = [t for t in S["tasks"] if t["id"] == b.get("id")]
                S["tasks"] = [t for t in S["tasks"] if t["id"] != b.get("id")]
                S["points"] += sum(t["points"] for t in hit)
                S["done"] += len(hit)
                return self._send(200, {"ok": True, "closed": True})
            if u.path == "/drop":
                S["drops"].append(b)
                if b.get("mode") == "put" and b.get("target") == NOTE_PATH:
                    S["note"] = b.get("body", "")
                    return self._send(200, {"path": NOTE_PATH, "existing": True, "sha": sha(S["note"]), "body": S["note"]})
                return self._send(201, {"path": "z_ibx/phone/fake.md", "existing": False})
            if u.path.startswith("/api/"):
                return self._send(200, {"ok": True})
        self._send(404, {"ok": False, "error": "fake: no such route"})


reset()
ThreadingHTTPServer.allow_reuse_address = True
ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
