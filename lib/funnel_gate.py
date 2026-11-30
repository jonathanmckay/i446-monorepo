"""Bearer-token gate for a service published through Tailscale Funnel.

Generalised from tools/dtd/dtd.py's FunnelGate (2026-11-19) for
tools/watch/neg1n_status.py (2026-11-30); dtd still carries its own copy.

Pattern: the service keeps its normal, unauthenticated tailnet listener, and
a SECOND listener on 127.0.0.1:<port> wraps the same WSGI app in this gate.
Only that loopback port is ever pointed at by `tailscale funnel`. The gate
serves /api/* only, requires `Authorization: Bearer <token>` matching one of
the allowed devices in a JSON {device: token} file, and rate-limits failed
attempts per client. Each service gets its own token file, so a token baked
into one client cannot open another service (vault-mobile accepts every
device in its file).
"""
from __future__ import annotations

import hmac
import json
import sys
import threading
import time
from pathlib import Path


class FunnelGate:
    def __init__(self, wsgi, tokens_path: Path, devices: set[str], fails_per_min: int = 10):
        self.wsgi = wsgi
        self.tokens_path = Path(tokens_path)
        self.devices = set(devices)
        self.fails_per_min = fails_per_min
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def device_for(self, presented: str) -> str | None:
        """The allowed device whose token this is, else None. Constant-time
        compare across the whole set; a missing or bad file fails closed."""
        try:
            toks = json.loads(self.tokens_path.read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(toks, dict) or not presented:
            return None
        found = None
        for dev, tok in toks.items():
            if (dev in self.devices and isinstance(tok, str) and tok
                    and hmac.compare_digest(tok.encode(), presented.encode())):
                found = dev
        return found

    def _deny(self, start_response, status: str, error: str):
        body = json.dumps({"ok": False, "error": error}).encode()
        start_response(status, [("Content-Type", "application/json"),
                                ("Content-Length", str(len(body))),
                                ("Connection", "close")])
        return [body]

    def _recent_fails(self, client: str, add: bool = False) -> int:
        now = time.monotonic()
        with self._lock:
            if len(self._fails) > 2048:      # bounded: a flood of sources can't grow it
                self._fails.clear()
            q = [t for t in self._fails.get(client, []) if now - t < 60]
            if add:
                q.append(now)
            if q:
                self._fails[client] = q
            else:
                self._fails.pop(client, None)
            return len(q)

    def __call__(self, environ, start_response):
        if not (environ.get("PATH_INFO") or "").startswith("/api/"):
            return self._deny(start_response, "404 Not Found", "not found")
        # Loopback-only listener: X-Forwarded-For is whatever tailscaled set.
        client = (environ.get("HTTP_X_FORWARDED_FOR") or environ.get("REMOTE_ADDR") or "?")
        client = client.split(",")[0].strip()[:64]
        if self._recent_fails(client) >= self.fails_per_min:
            return self._deny(start_response, "429 Too Many Requests", "rate limited")
        hdr = environ.get("HTTP_AUTHORIZATION") or ""
        dev = self.device_for(hdr[7:].strip()) if hdr.startswith("Bearer ") else None
        if dev is None:
            self._recent_fails(client, add=True)
            return self._deny(start_response, "401 Unauthorized", "unauthorized")
        environ["funnel.device"] = dev
        return self.wsgi(environ, start_response)


def serve_forever(gate: FunnelGate, port: int) -> None:
    """Run the gated loopback listener; meant for a daemon thread. A failed
    bind is retried, never fatal: the tailnet server must stay up regardless."""
    from werkzeug.serving import make_server
    while True:
        try:
            srv = make_server("127.0.0.1", port, gate, threaded=True)
        except OSError as e:
            print(f"WARN funnel listener :{port}: {e}", file=sys.stderr, flush=True)
            time.sleep(15)
            continue
        srv.serve_forever()


def start(app_wsgi, port: int, tokens_path: Path, devices: set[str]) -> FunnelGate:
    gate = FunnelGate(app_wsgi, tokens_path, devices)
    threading.Thread(target=serve_forever, args=(gate, port), daemon=True).start()
    return gate
