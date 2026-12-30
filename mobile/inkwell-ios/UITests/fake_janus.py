#!/usr/bin/env python3
"""Throwaway janus mobile server for e2e checks: the real tools/janus/mobile.py
Flask app over an in-memory fake Toggl. No socket connect and no subprocess can
leave this process, so nothing reaches Toggl / Neon / Todoist / Ix."""
import datetime as dt, importlib.util, json, socket, subprocess, sys, tempfile, threading
from pathlib import Path

REPO = Path.home() / "code/i446"
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 5599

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

tmp = Path(tempfile.mkdtemp(prefix="janus-e2e-"))
mod.STATE_DIR = tmp
mod.TASK_QUEUE = tmp / "task-queue.json"
if hasattr(mod, "COMPLETED_TODAY"): mod.COMPLETED_TODAY = tmp / "completed-today.json"
from neon import excel
excel.read = lambda *a, **k: {"ok": False}
excel.lookup_row = lambda *a, **k: None
excel.read_range = lambda *a, **k: {"ok": False}
mod._fetch_events_today = lambda *a, **k: []
mod._habit_strip = lambda *a, **k: None

# ---- fake Toggl -----------------------------------------------------------
TZ = mod._tz()
today = dt.datetime.now(TZ).date()
def _e(eid, sh, sm, eh, em, desc, code, tags):
    st = dt.datetime.combine(today, dt.time(sh, sm), TZ); en = dt.datetime.combine(today, dt.time(eh, em), TZ)
    return {"id": eid, "description": desc, "start": st.isoformat(), "stop": en.isoformat(),
            "duration": int((en - st).total_seconds()), "project_id": mod.PROJECT_MAP.get(code), "tags": list(tags)}
ENTRIES = [_e(101, 0, 5, 0, 45, "deep work", "i9", ["-2"]),
           _e(102, 0, 45, 1, 15, "email", "i9", []),
           _e(103, 1, 15, 1, 40, "math", "xk87", ["xk20", "-1"]),
           # 2026-12-30: a tag that is a project code, for the colour check.
           _e(104, 1, 40, 2, 0, "rent roll", "m5x2", ["m5x2"])]
import copy
FIXTURE = copy.deepcopy(ENTRIES)
LOCK = threading.Lock(); UPDATES = []; EDIT_BODIES = []

class FakeToggl:
    def get_entries(self, **kw):
        with LOCK: return [dict(e, tags=list(e["tags"])) for e in ENTRIES]
    def update_entry(self, eid, **fields):
        with LOCK:
            UPDATES.append({"id": eid, **fields})
            for e in ENTRIES:
                if str(e["id"]) == str(eid): e.update(fields)
        return {"id": eid}
    def get_projects(self): return []
    def get_current(self, *a, **k): return None
    def __getattr__(self, name):
        def _refuse(*a, **k): raise RuntimeError(f"e2e harness: toggl_api.{name} not allowed")
        return _refuse
mod.toggl_api = FakeToggl()

app = mod.app
@app.before_request
def _record():
    from flask import request
    if request.path == "/api/edit":
        EDIT_BODIES.append(request.get_json(force=True, silent=True))

@app.route("/__reset", methods=["POST"])
def _reset():
    """Back to the fixture, so each test starts from the same day."""
    with LOCK:
        ENTRIES[:] = copy.deepcopy(FIXTURE); UPDATES.clear(); EDIT_BODIES.clear()
    for name in ("_TIMELINE_CACHE", "_ENTRIES_CACHE"):
        c = getattr(mod, name, None)
        if hasattr(c, "clear"): c.clear()
    return {"ok": True}

@app.route("/__state")
def _state():
    from flask import jsonify
    with LOCK:
        return jsonify({"edit_bodies": EDIT_BODIES, "toggl_updates": UPDATES, "blocked": BLOCKED,
                        "entries": [{"id": e["id"], "desc": e["description"], "tags": e["tags"]} for e in ENTRIES]})

app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)
