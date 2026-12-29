#!/usr/bin/env python3
"""Throwaway stand-in for tools/watch/neg1n_status.py, for the Neon Watch UI
test (UITests/Watch). Stdlib only, loopback only, makes no outbound call: it
serves GET /neg1n/api/watch from memory and records every request it gets.

  python3 UITests/fake_neg1n.py [port=5598]

GET  /__state  what was received: {"completions": [...], "requests": [...],
               "not_done": [...], "done": [...], "foreign_token": bool}
POST /__reset  back to the fixture
"""
import datetime as dt, json, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 5598
TOKEN = "e2e"                       # the DEBUG hook in Watch/Shared/NeonSync.swift sends this, never the real one
PREFIX = "/neg1n"
BLOCKS = [(4, "卯"), (6, "辰"), (8, "巳"), (10, "午"), (12, "未"), (14, "申"), (16, "酉"), (18, "戌"), (20, "亥")]
RITUALS = ["سمش", "-1g", "-1ibx", "-1t", "-1l"]
FIXTURE_NOT_DONE = ["سمش", "-1ibx", "-1t"]

LOCK = threading.Lock()
S = {}


def reset():
    S.update(not_done=list(FIXTURE_NOT_DONE), completions=[], goals=[], requests=[], foreign_token=False)


def block_now():
    hour = dt.datetime.now(ZoneInfo("America/Los_Angeles")).hour
    return next((g for h, g in reversed(BLOCKS) if h <= hour < h + 2), None)


def watch_body():
    return {
        "neg1n": {"block": block_now(), "done": [t for t in RITUALS if t not in S["not_done"]],
                  "not_done": list(S["not_done"]), "ibx_badge": ""},
        "day_points": {"date": dt.date.today().isoformat(), "points": 321, "max": 1440},
        "hcb": {"calories": 1200, "hcbp_hcbc": 50, "goal": 131},
        "hcmp": {"prayers": 2, "hcmp_minutes": 15},
    }


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % a))

    def send(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}

    def api(self, method, body):
        """An app call under /neg1n. Recorded first, then authorised."""
        path = self.path[len(PREFIX):]
        ok = self.headers.get("Authorization") == "Bearer " + TOKEN
        S["requests"].append({"at": time.time(), "method": method, "path": path, "body": body, "authorised": ok})
        if not ok:
            S["foreign_token"] = S["foreign_token"] or bool(self.headers.get("Authorization"))
            return self.send(401, {"error": "bad token"})
        if method == "GET" and path == "/api/watch":
            return self.send(200, watch_body())
        if method == "POST" and path == "/api/neg1n/complete":
            tag = str(body.get("tag", ""))
            S["completions"].append({"at": time.time(), "tag": tag, "body": body})
            if tag in S["not_done"]:
                S["not_done"].remove(tag)
            return self.send(202, {"ok": True, "queued": tag})
        if method == "POST" and path == "/api/neg1n/goal":
            S["goals"].append(body)
            return self.send(200, {"ok": True})
        if method == "POST" and path == "/api/watch/diag":
            return self.send(200, {"ok": True})
        return self.send(404, {"error": "no route"})

    def do_GET(self):
        with LOCK:
            if self.path == "/__state":
                return self.send(200, {**S, "done": [t for t in RITUALS if t not in S["not_done"]]})
            if self.path.startswith(PREFIX + "/"):
                return self.api("GET", None)
            self.send(404, {"error": "no route"})

    def do_POST(self):
        body = self.body()
        with LOCK:
            if self.path == "/__reset":
                reset()
                return self.send(200, {"ok": True})
            if self.path.startswith(PREFIX + "/"):
                return self.api("POST", body)
            self.send(404, {"error": "no route"})


reset()
print(f"fake neg1n on http://127.0.0.1:{PORT}{PREFIX}", flush=True)
ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
