#!/usr/bin/env python3
"""Probe (2026-12-08): can Agency's mail MCP give Outlook's Inbox TOTAL on
Straylight? New Outlook ignores AppleScript and keeps no local SQLite store,
so Graph (mailFolder.totalItemCount) via Agency is the remaining route.

Writes only tool names, argument names, JSON keys and numbers to
~/files/i447/outlook-probe2.txt; never subjects, senders or bodies.
"""
import json
import socket
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agency_mcp  # noqa: E402

OUT = Path.home() / "files/i447/outlook-probe2.txt"
lines = [f"== {time.strftime('%Y-%m-%d %H:%M:%S')} {socket.gethostname()}"]


def log(*a):
    lines.append(" ".join(str(x) for x in a))


def rpc(port, method, params):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    s = socket.create_connection(("localhost", port), timeout=10)
    s.sendall(f"POST / HTTP/1.1\r\nHost: localhost:{port}\r\nContent-Type: application/json\r\n"
              f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode() + payload)
    s.settimeout(60)
    buf = b""
    while True:
        try:
            c = s.recv(1 << 20)
        except socket.timeout:
            break
        if not c:
            break
        buf += c
    for ln in buf.decode(errors="replace").splitlines():
        ln = ln.strip()
        if ln.startswith("data:"):
            try:
                d = json.loads(ln[5:].strip())
                return d.get("result") or d.get("error")
            except json.JSONDecodeError:
                pass
    return None


def text_of(result):
    for c in (result or {}).get("content", []):
        if c.get("type") == "text":
            return c["text"]
    return ""


def inner(raw):
    try:
        o = json.loads(raw)
        r = o.get("rawResponse", o)
        return json.loads(r) if isinstance(r, str) else r
    except Exception:
        return None


def numbers(d):
    """Only numeric / count-ish fields and displayName (folder names)."""
    if not isinstance(d, dict):
        return d if isinstance(d, (int, float)) else type(d).__name__
    keep = {}
    for k, v in d.items():
        if isinstance(v, (int, float)) or k in ("displayName", "wellKnownName") or "count" in k.lower():
            keep[k] = v
    return keep


try:
    pend = agency_mcp._refuse_if_login_pending("probe") if hasattr(agency_mcp, "_refuse_if_login_pending") else None
    log("login guard: clear")
except Exception as e:
    log("login guard:", type(e).__name__, str(e)[:200])

try:
    port = agency_mcp.get_server("mail")
    log("mail server port:", port)
    tl = rpc(port, "tools/list", {})
    tools = (tl or {}).get("tools", [])
    log("tools:", len(tools))
    for t in tools:
        props = list(((t.get("inputSchema") or {}).get("properties") or {}).keys())
        log("  ", t.get("name"), props)
    names = {t.get("name") for t in tools}

    # Folder tools first: any tool with 'Folder' in its name, called with no args
    for n in sorted(x for x in names if x and "folder" in x.lower() and ("list" in x.lower() or "get" in x.lower())):
        try:
            r = agency_mcp.call_tool("mail", n, {}, timeout=60)
            d = inner(text_of(r))
            vals = d.get("value") if isinstance(d, dict) else None
            if isinstance(vals, list):
                log(f"{n}: {len(vals)} folders")
                for f in vals[:40]:
                    log("    ", numbers(f))
            else:
                log(f"{n}:", numbers(d) if isinstance(d, dict) else str(type(d)))
        except Exception as e:
            log(f"{n} error:", type(e).__name__, str(e)[:200])

    # Graph query routes through the message search tool
    if "SearchMessagesQueryParameters" in names:
        for q in ["?$top=1&$select=id&$count=true",
                  "?$top=1&$select=id&$count=true&$filter=parentFolderId eq 'inbox'"]:
            try:
                r = agency_mcp.call_tool("mail", "SearchMessagesQueryParameters", {"queryParameters": q}, timeout=60)
                d = inner(text_of(r))
                log("search", q, "->", numbers(d) if isinstance(d, dict) else str(d)[:120])
            except Exception as e:
                log("search", q, "error:", type(e).__name__, str(e)[:200])
except Exception as e:
    log("FAILED:", type(e).__name__, str(e)[:300])
    log(traceback.format_exc()[-600:])

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
print("\n".join(lines))
