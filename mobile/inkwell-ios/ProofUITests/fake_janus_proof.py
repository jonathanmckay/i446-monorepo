#!/usr/bin/env python3
"""Throwaway janus mobile server for the running-entry-edit and offline-replay
proofs (2026-12-29): the real tools/janus/mobile.py Flask app over an
in-memory fake Toggl that has one RUNNING entry. No socket connect and no
subprocess can leave this process, so nothing reaches Toggl / Neon / Todoist
/ Ix. Every POST body is recorded at /__state.

A control server on PORT+1 stays up while the main one is taken down, so a
UI test can make "Ix" unreachable and bring it back: /down, /up, /__state,
and fault injection for replay tests: /__mode?hang=N (the next N POSTs are
processed, then the answer is held 50 s so the client times out),
/__mode?reset=N (the next N POSTs are cut off before they are processed) and
/__mode?cutafter=N (the next N POSTs are processed, then the connection is
cut instead of answered). /api/where does not use up a fault. State is all
in a temp dir (STATE_DIR, the
client_id ledger, the usage-event log)."""
import datetime as dt, importlib.util, itertools, os, socket, subprocess, sys, tempfile, threading, time
from pathlib import Path

tmp = Path(tempfile.mkdtemp(prefix="janus-proof-"))
# Before mobile.py is imported: its usage-event log (tools/tg/janus_events.py)
# would otherwise be the real one in the vault.
os.environ["JANUS_EVENTS"] = str(tmp / "janus-events.tsv")

REPO = Path.home() / "code/i446"
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18163

spec = importlib.util.spec_from_file_location("janus_mobile_e2e", REPO / "tools/janus/mobile.py")
mod = importlib.util.module_from_spec(spec); sys.modules["janus_mobile_e2e"] = mod
spec.loader.exec_module(mod)

# ---- hard isolation -------------------------------------------------------
BLOCKED = []
def _no_connect(self, addr, *a, **k):
    BLOCKED.append(("connect", repr(addr))); raise OSError(f"e2e harness: outbound connect blocked {addr!r}")
socket.socket.connect = _no_connect
socket.socket.connect_ex = _no_connect
def _no_proc(*a, **k):
    BLOCKED.append(("subprocess", repr(a[:1])[:200])); raise OSError("e2e harness: subprocess blocked")
subprocess.run = _no_proc; subprocess.Popen = _no_proc; subprocess.check_output = _no_proc; subprocess.call = _no_proc

mod.STATE_DIR = tmp
mod.TASK_QUEUE = tmp / "task-queue.json"
if hasattr(mod, "COMPLETED_TODAY"): mod.COMPLETED_TODAY = tmp / "completed-today.json"
from neon import excel
excel.read = lambda *a, **k: {"ok": False}
excel.lookup_row = lambda *a, **k: None
excel.read_range = lambda *a, **k: {"ok": False}
mod._fetch_events_today = lambda *a, **k: []
mod._habit_strip = lambda *a, **k: None
# did-fast's header cache expires, then it asks excel-http (blocked here) and
# calls sys.exit(3), which kills the request thread: every timeline came back
# as an empty reply (seen 2026-12-29 16:47). No habit names are needed.
mod.registered_habit_names = lambda: set()
mod.clear_dtd_running_hint = lambda *a, **k: None
if hasattr(mod, "_read_cache_on"): mod._read_cache_on = lambda: False

# ---- fake Toggl: two finished entries and one running --------------------
TZ = mod._tz()
NOW = dt.datetime.now(TZ).replace(second=0, microsecond=0)
def _iso(d): return d.replace(microsecond=0).isoformat()
def _e(eid, start, stop, desc, code, tags=()):
    return {"id": eid, "description": desc, "start": _iso(start), "stop": _iso(stop) if stop else None,
            "duration": int((stop - start).total_seconds()) if stop else -1,
            "project_id": mod.PROJECT_MAP.get(code), "tags": list(tags)}
M = lambda n: NOW - dt.timedelta(minutes=n)
ENTRIES = [_e(101, M(150), M(90), "deep work", "i9"),
           _e(102, M(90), M(40), "email", "i9"),
           _e(201, M(40), None, "write memo", "i9")]
LOCK = threading.RLock(); POSTS = []; UPDATES = []; CREATED = []; IDS = itertools.count(301)

class FakeToggl:
    def get_entries(self, **kw):
        with LOCK: return [dict(e, tags=list(e["tags"])) for e in ENTRIES]
    def update_entry(self, eid, **fields):
        with LOCK:
            UPDATES.append({"id": eid, **fields})
            for e in ENTRIES:
                if str(e["id"]) == str(eid):
                    e.update(fields)
                    if fields.get("stop") and e["duration"] < 0:
                        e["duration"] = int((mod._parse_iso(e["stop"]) - mod._parse_iso(e["start"])).total_seconds())
        return {"id": eid}
    def create_entry(self, description, start_iso, stop_iso, duration_sec, project_id=None, tags=None, task_id=None):
        with LOCK:
            e = {"id": next(IDS), "description": description, "start": start_iso, "stop": stop_iso,
                 "duration": duration_sec, "project_id": project_id, "tags": list(tags or [])}
            ENTRIES.append(e); CREATED.append(dict(e)); return dict(e)
    def start_timer(self, description, project_id=None, tags=None, start_time=None, task_id=None):
        with LOCK:
            start = start_time or _iso(dt.datetime.now(TZ))
            for e in ENTRIES:                      # Toggl: one running entry per user
                if e["duration"] < 0:
                    e["stop"] = start
                    e["duration"] = int((mod._parse_iso(start) - mod._parse_iso(e["start"])).total_seconds())
            e = {"id": next(IDS), "description": description, "start": start, "stop": None,
                 "duration": -1, "project_id": project_id, "tags": list(tags or [])}
            ENTRIES.append(e); CREATED.append(dict(e)); return dict(e)
    def trim_range(self, *a, **k): return []
    def get_projects(self): return []
    def get_current(self, *a, **k):
        with LOCK: return next((dict(e) for e in ENTRIES if e["duration"] < 0), None)
    get_current_cached = get_current
    def __getattr__(self, name):
        def _refuse(*a, **k): raise RuntimeError(f"e2e harness: toggl_api.{name} not allowed")
        return _refuse
mod.toggl_api = FakeToggl()

# tg-fast is a subprocess (blocked): stand in for the one form the phone
# queues, "HHMM desc [@code]" = start a timer at HH:MM.
import re
def _fake_tg(text, *_a, **_k):      # later arguments (kid_ask, 2026-12-29) are not needed here
    rng = re.match(r"^(.+?)\s+(\d{2})(\d{2})-(\d{2})(\d{2})$", text.strip())
    if rng:                                        # "tea 0100-0115": a closed entry
        st = dt.datetime.combine(NOW.date(), dt.time(int(rng.group(2)), int(rng.group(3))), TZ)
        en = dt.datetime.combine(NOW.date(), dt.time(int(rng.group(4)), int(rng.group(5))), TZ)
        mod.toggl_api.create_entry(rng.group(1), _iso(st), _iso(en), int((en - st).total_seconds()))
        return {"ok": True, "msg": f"tracked {rng.group(1)}"}
    m = re.match(r"^(\d{2})(\d{2})\s+(.+)$", text.strip())
    start, desc = (None, text.strip())
    if m:
        start = _iso(dt.datetime.combine(NOW.date(), dt.time(int(m.group(1)), int(m.group(2))), TZ)); desc = m.group(3)
    code = ""
    am = re.search(r"\s@(\S+)", " " + desc)
    if am: code = am.group(1); desc = desc.replace("@" + code, "").strip()
    mod.toggl_api.start_timer(desc, project_id=mod.PROJECT_MAP.get(code), start_time=start)
    return {"ok": True, "msg": f"started {desc}"}
mod._run_tg_cmd = _fake_tg

MODE = {"hang": 0, "reset": 0, "cutafter": 0}
GETS = []
app = mod.app
from flask import request, jsonify, abort

def _cut():
    try: request.environ["werkzeug.socket"].shutdown(socket.SHUT_RDWR)
    except Exception as ex: BLOCKED.append(("reset-failed", repr(ex)))

def _record():
    if request.method != "POST":
        if request.path.startswith("/api/"):
            with LOCK: GETS.append({"path": request.path, "at": time.strftime("%H:%M:%S")})
        return
    if request.path == "/api/where": return
    body = request.get_json(force=True, silent=True)
    with LOCK:
        fate = "ok"
        if MODE["reset"] > 0: MODE["reset"] -= 1; fate = "reset-before-processing"
        elif MODE["hang"] > 0: MODE["hang"] -= 1; fate = "processed-then-hung"
        elif MODE["cutafter"] > 0: MODE["cutafter"] -= 1; fate = "processed-then-cut"
        rec = {"path": request.path, "body": body, "fate": fate, "at": time.strftime("%H:%M:%S"), "replayed": False}
        POSTS.append(rec)
    request.environ["proof.fate"] = fate
    request.environ["proof.rec"] = rec
    if fate == "reset-before-processing":
        _cut(); abort(503)
# First in line, ahead of mobile.py's own hooks: a POST answered from the
# client_id ledger never reaches a later before_request.
app.before_request_funcs.setdefault(None, []).insert(0, _record)

@app.after_request
def _hang(resp):
    # Runs before mobile.py's after_request (Flask calls them newest first),
    # so while this sleeps the write is done but its answer is not yet kept:
    # the case of a slow did-fast outliving the phone's 45 s timeout.
    rec = request.environ.get("proof.rec")
    if rec is not None and resp.headers.get("X-Janus-Replayed") == "1":
        with LOCK: rec["replayed"] = True
    fate = request.environ.get("proof.fate")
    if fate == "processed-then-hung": time.sleep(50)
    elif fate == "processed-then-cut": _cut()
    return resp

def _mode():
    with LOCK:
        for k in MODE:
            if k in request.args: MODE[k] = int(request.args[k])
        return jsonify(MODE)

def _state():
    with LOCK:
        return jsonify({"fixture": "running", "posts": POSTS, "toggl_updates": UPDATES, "blocked": BLOCKED,
                        "created": CREATED, "mode": MODE, "up": SRV["s"] is not None, "gets": GETS,
                        "client_ids": sorted(mod._client_ids_load()),
                        "entries": [{"id": e["id"], "desc": e["description"], "start": e["start"], "stop": e["stop"],
                                     "project_id": e["project_id"], "tags": e["tags"],
                                     "project": mod.PROJECT_NAMES.get(e["project_id"] or 0, "")} for e in ENTRIES]})
app.add_url_rule("/__mode", "proof_mode", _mode)
app.add_url_rule("/__state", "proof_state", _state)

# ---- main server, taken down and brought back by the control server -------
from werkzeug.serving import make_server
import flask
SRV = {"s": None}
def _up():
    if SRV["s"] is None:
        SRV["s"] = make_server("127.0.0.1", PORT, app, threaded=True)
        threading.Thread(target=SRV["s"].serve_forever, daemon=True).start()
def _down():
    if SRV["s"] is not None:
        SRV["s"].shutdown(); SRV["s"].server_close(); SRV["s"] = None

ctl = flask.Flask("proof_ctl")
@ctl.route("/down")
def c_down(): _down(); return jsonify({"up": False})
@ctl.route("/up")
def c_up(): _up(); return jsonify({"up": True})
ctl.add_url_rule("/__mode", "m", _mode)
ctl.add_url_rule("/__state", "s", _state)

_up()
make_server("127.0.0.1", PORT + 1, ctl, threaded=True).serve_forever()
