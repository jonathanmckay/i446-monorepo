#!/usr/bin/env python3
"""
neg1n_status — tiny status endpoint for the -1n Wear OS complication.

Reports which of the 5 -1neon block rituals (سمش/-1g/-1ibx/-1t/-1l) are
stamped done for the CURRENT 2-hour 地支 block, read straight from the same
source of truth the terminal/mobile dtd tools use: the block's header line
in build-order.md (e.g. "- 午 ☀️ 🎯 ⏱️ ✅ 📧 (15分, 136min) 😈 (...)"). Ritual
tag/emoji/desc definitions come from config/block-rituals.json so this never
drifts from the canonical list.

Run:   python3 neg1n_status.py            (binds 0.0.0.0:5562)
Fetch: http://ix:5562/api/neg1n

No auth — matches tools/dtd/dtd.py's own trust model (Tailscale/LAN-only,
single user).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from flask import Flask, jsonify, request

PORT = 5562
REPO = Path(__file__).resolve().parent.parent.parent
RITUALS_CFG = REPO / "config" / "block-rituals.json"
BUILD_ORDER = Path.home() / "vault" / "g245" / "5e-1" / "build-order.md"
DID_FAST = REPO / "tools" / "did" / "did-fast.py"

# day-points/hcb/hcmp below come from the Neon ledger (lib/neon/view.
# watch_view: a local SQLite read, ~10 ms, no Excel and no daemon call in this
# process). Until 2026-11-22 they read personal-dashboard/.points-cache.json,
# built from the live workbook by xlwings; that feed stopped carrying these
# keys on 2026-10-08 and the three complications showed nothing for six weeks.
sys.path.insert(0, str(REPO / "lib"))
from neon import view as neon_view  # noqa: E402

# dtd's inbox counters (2026-12-07, JM: "can -1 ibx use the counters that I'm
# putting in dtd?"): the same badge dtd draws on the 😈 -1ibx card, from the
# same per-host snapshots, so the watch's -1ibx row matches dtd on Ix.
sys.path.insert(0, str(REPO / "tools" / "ibx"))
import inbox_counts  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cardio_log  # noqa: E402

# Block start hour (24h local) -> glyph. A block runs from its start hour up
# to (not including) the next block's start hour. Mirrors g245/CLAUDE.md's
# "-1₦ Block Rituals" table exactly (even-hour boundaries, not the
# traditional odd-centered Branch hours).
BLOCK_HOURS = [
    (4, "卯"), (6, "辰"), (8, "巳"), (10, "午"), (12, "未"),
    (14, "申"), (16, "酉"), (18, "戌"), (20, "亥"),
]

app = Flask(__name__)


def current_block(now: datetime | None = None) -> str | None:
    """The current 地支 glyph, or None during the 22:00-04:00 no-block window."""
    now = now or datetime.now()
    hour = now.hour
    glyph = None
    for start, g in BLOCK_HOURS:
        if hour >= start:
            glyph = g
        else:
            break
    if hour < BLOCK_HOURS[0][0]:
        return None  # before 04:00
    if hour >= 22:
        return None  # 亥 ends at 22:00, no block after that
    return glyph


def load_rituals() -> list[dict]:
    cfg = json.loads(RITUALS_CFG.read_text())
    return cfg["rituals"]


def block_header_line(text: str, glyph: str) -> str | None:
    """The single header line for `glyph`'s block (e.g. '- 午 ☀️ 🎯 ⏱️ ✅ 📧
    (15分, 136min) 😈 (...)'), or None if that block hasn't started today
    (no line yet) or the file is otherwise unreadable-for-this-glyph."""
    pat = re.compile(r"^- %s\b(.*)$" % re.escape(glyph), re.MULTILINE)
    m = pat.search(text)
    return m.group(0) if m else None


def ibx_badge() -> str:
    """dtd's -1ibx card badge, e.g. "em:1 e个:0 sm:0 si:2" ('' when no fresh
    snapshot). prefer_host is this host, as dtd running here passes."""
    try:
        badges = inbox_counts.read_badges(prefer_host=inbox_counts.host_slug())
        return inbox_counts.card_badge("\U0001F608 -1ibx", badges)
    except Exception:  # noqa: BLE001 — a badge must never break status
        return ""


def compute_status(now: datetime | None = None) -> dict:
    out = _compute_status(now)
    if "error" not in out:
        out["ibx_badge"] = ibx_badge()
    return out


def _compute_status(now: datetime | None = None) -> dict:
    glyph = current_block(now)
    rituals = load_rituals()
    if glyph is None:
        return {"block": None, "done": [], "not_done": [r["tag"] for r in rituals],
                "labels": {r["tag"]: r["desc"] for r in rituals},
                "emoji": {r["tag"]: r["emoji"] for r in rituals},
                "note": "outside the 04:00-22:00 block window"}
    try:
        text = BUILD_ORDER.read_text()
    except OSError as e:
        return {"error": f"can't read build-order.md: {e}"}
    line = block_header_line(text, glyph) or ""
    done, not_done = [], []
    for r in rituals:
        (done if r["emoji"] in line else not_done).append(r["tag"])
    return {
        "block": glyph,
        "done": done,
        "not_done": not_done,
        "labels": {r["tag"]: r["desc"] for r in rituals},
        "emoji": {r["tag"]: r["emoji"] for r in rituals},
    }


@app.route("/api/neg1n")
def api_neg1n():
    return jsonify(compute_status())


# ── Prayer tap from the watch's hcmp complication (2026-11-22) ───────────────
# The watch sends "ص:<epoch ms>" down the SAME /neg1n_complete message path a
# ritual swipe uses, so the phone app relays it here unchanged and needs no
# rebuild. The phone retries a failed POST without bound and times out after
# 8 s, while salat-fast.py can run longer and a queued Excel write must never
# be rerun, so a tap is applied AT MOST ONCE: its nonce is claimed before the
# increment runs and never released, and every answer is ok:true. A lost tap
# is visible on the watch and re-tappable; a multiplied one is not.
PRAYER_TAG_PREFIX = "ص:"
PRAYER_TAP_TTL_MS = 10 * 60 * 1000   # older than this: a retry that outlived its moment
PRAYER_NONCES = Path.home() / ".local" / "state" / "jm" / "neg1n-prayer-nonces.json"
PRAYER_NONCES_KEPT = 50
# Set from the watch's stepper (2026-12-07): "ص:<ms>=<n>" sets today's count
# to n through the same salat-fast.py (`salat-fast.py n`). The count rides
# AFTER the nonce so a server without this code reads it as a "bad" nonce and
# answers ok:true, never a 400 the phone would retry. A +1 tapped before the
# last applied set but delivered after it (phone retry) is "superseded": the
# set is absolute, so that +1 is already in it or was meant to be replaced.
PRAYER_SET_MAX = 50
PRAYER_LAST_SET = PRAYER_NONCES.with_name("neg1n-prayer-last-set")
SALAT_FAST = REPO / "tools" / "did" / "salat-fast.py"
_prayer_lock = threading.Lock()


def prayer_tag_parts(tag: str) -> tuple[str, int | None]:
    """(nonce, set count or None for +1) of a prayer tag; raises ValueError
    when unusable."""
    nonce, sep, count = tag[len(PRAYER_TAG_PREFIX):].partition("=")
    if not (nonce.isascii() and nonce.isdigit()):
        raise ValueError(nonce)
    if not sep:
        return nonce, None
    if not (count.isascii() and count.isdigit()) or int(count) > PRAYER_SET_MAX:
        raise ValueError(count)
    return nonce, int(count)


def prayer_tap_plan(tag: str, now_ms: int, claimed, last_set_ms: int = 0) -> str | None:
    """What to do with a /complete tag. None: not a prayer tap (a ritual).
    'bad': prayer prefix, unusable nonce or count. 'stale': tapped more than
    PRAYER_TAP_TTL_MS away from now (a retry hours later must not credit
    another day). 'dup': this tap was already claimed. 'superseded': a +1
    tapped no later than the last applied set. 'run': increment. 'set': set."""
    if not tag.startswith(PRAYER_TAG_PREFIX):
        return None
    try:
        nonce, count = prayer_tag_parts(tag)
    except ValueError:
        return "bad"
    if abs(now_ms - int(nonce)) > PRAYER_TAP_TTL_MS:
        return "stale"
    if nonce in claimed:
        return "dup"
    if count is not None:
        return "set"
    return "superseded" if int(nonce) <= last_set_ms else "run"


def _load_last_set() -> int:
    try:
        return int(PRAYER_LAST_SET.read_text().strip())
    except Exception:  # noqa: BLE001 — missing or torn = no set yet
        return 0


def _load_prayer_nonces() -> list:
    try:
        data = json.loads(PRAYER_NONCES.read_text())
        return [str(n) for n in data] if isinstance(data, list) else []
    except Exception:  # noqa: BLE001 — missing or torn file = nothing claimed
        return []


def _prayer_tap(tag: str):
    return jsonify(_prayer_apply(tag))


def _prayer_apply(tag: str) -> dict:
    with _prayer_lock:
        claimed = _load_prayer_nonces()
        plan = prayer_tap_plan(tag, int(time.time() * 1000), claimed, _load_last_set())
        ran_ok, tail = None, ""
        if plan in ("run", "set"):
            nonce, count = prayer_tag_parts(tag)
            # Claim first, persist, THEN run: a crash or timeout mid-run
            # leaves the nonce claimed, never a second increment.
            claimed = (claimed + [nonce])[-PRAYER_NONCES_KEPT:]
            PRAYER_NONCES.parent.mkdir(parents=True, exist_ok=True)
            tmp = PRAYER_NONCES.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(claimed))
            os.replace(tmp, PRAYER_NONCES)
            cmd = ["/usr/bin/python3", str(SALAT_FAST)]
            if count is not None:
                cmd.append(str(count))
                if int(nonce) > _load_last_set():
                    PRAYER_LAST_SET.write_text(nonce)
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                ran_ok = proc.returncode == 0
                tail = (proc.stdout + proc.stderr).strip()[-300:]
            except Exception as e:  # noqa: BLE001
                ran_ok, tail = False, f"salat-fast.py failed to run: {e}"
    return {
        "ok": True,            # always: the phone must never retry a prayer tap
        "tag": tag,
        "prayer": plan,
        "applied": ran_ok,
        "detail": tail,
        "status": compute_status(),
    }


@app.route("/api/neg1n/complete", methods=["POST"])
def api_neg1n_complete():
    """Complete one of the current block's rituals from the watch's swipe
    list. Shells the exact same `did-fast.py --ritual <tag>` the desktop
    dtd/janus/inbound paths use — same Todoist close, same header stamp,
    same immediate 0分!P credit. Returns the freshly recomputed status so the
    caller (the phone, relaying for the watch) can push it straight back
    without a second round trip."""
    body = request.get_json(silent=True) or {}
    tag = body.get("tag", "")
    is_prayer = isinstance(tag, str) and tag.startswith(PRAYER_TAG_PREFIX)
    if not is_prayer:
        valid_tags = {r["tag"] for r in load_rituals()}
        if tag not in valid_tags:
            return jsonify({"error": f"unknown ritual tag {tag!r}", "known": sorted(valid_tags)}), 400
    # "async": the watch calling directly (no phone) has a ~2 s budget, and
    # did-fast takes longer; a timeout after the server had already applied
    # the change would read as failure and invite a second prayer tap. So
    # queue it and answer 202 now; the watch's next status fetch shows it.
    if body.get("async"):
        work = _prayer_apply if is_prayer else _ritual_apply
        threading.Thread(target=work, args=(tag,), daemon=True).start()
        return jsonify({"ok": True, "tag": tag, "queued": True}), 202
    if is_prayer:
        return _prayer_tap(tag)
    return jsonify(_ritual_apply(tag))


def _ritual_apply(tag: str) -> dict:
    try:
        proc = subprocess.run(
            ["/usr/bin/python3", str(DID_FAST), "--ritual", tag],
            capture_output=True, text=True, timeout=30)
    except Exception as e:
        return {"ok": False, "tag": tag, "error": f"did-fast.py failed to run: {e}",
                "status": compute_status()}
    ritual_result = None
    brace = proc.stdout.find("{")
    if brace >= 0:
        try:
            ritual_result = json.loads(proc.stdout[brace:])
        except Exception:
            pass
    return {
        "ok": proc.returncode == 0,
        "tag": tag,
        "ritual_result": ritual_result,
        "stderr_tail": proc.stderr.strip()[-500:],
        "status": compute_status(),
    }


GOAL_PROJECT_ID = "6XfvCQ3p8Gq6fhGR"  # Todoist project "0g"
GOAL_LABEL = "#-1g"


def _goal_plan(text: str, block: str) -> dict:
    """Pure part of /api/neg1n/goal: what would be written for `text`."""
    import sys as _s
    _s.path.insert(0, str(REPO / "lib"))
    import neon_blocks as nb
    goals, todos = [], []
    for item in nb.parse_goals_text(text):
        if nb.is_plain_todo(item):
            content, dom = nb.split_goal_domain(item, block)
            todos.append({"content": content, "labels": [dom]})
        else:
            content, dom = nb.split_goal_domain(item, block)
            goals.append({"content": nb.ensure_goal_points(content), "labels": [GOAL_LABEL, dom]})
    return {"goals": goals, "todos": todos}


@app.route("/api/neg1n/goal", methods=["POST"])
def api_neg1n_goal():
    """Set the current block's -1g goal from the watch (RitualListActivity's
    tap on the -1g row -> Wear RemoteInput -> phone relay). Body: {"text":
    "...", "dry_run": bool}. Does what /-1g does, without the LLM: parse
    items ({N} = block goal, [N]-only = plain todo, @code / keyword / block
    default -> domain), append the goals under the current 地支 header in
    build-order.md (locked, retry-safe, stamps 🎯), create the Todoist
    tasks (dedup by content against open 0g tasks), then in a background
    thread refresh the dtd cache and close the 😈 -1g ritual card via the
    same did-fast path as a watch swipe. Responds as soon as the build
    order + Todoist are written (the phone's client allows 45s; the ritual
    close takes several more and its result is pushed by the next sync).
    The build-order write happens ON THIS HOST'S copy: this service runs on
    Ix, the single writer -- see the /-1g skill's single-writer note."""
    body = request.get_json(silent=True) or {}
    text = str(body.get("text") or "").strip()
    dry_run = bool(body.get("dry_run"))
    if not text:
        return jsonify({"ok": False, "error": "empty goal text"}), 400
    block = current_block()
    if block is None:
        return jsonify({"ok": False, "error": "outside the 04:00-22:00 block window"}), 400
    plan = _goal_plan(text, block)
    if not plan["goals"] and not plan["todos"]:
        return jsonify({"ok": False, "error": "no goal parsed from text"}), 400
    if dry_run:
        return jsonify({"ok": True, "dry_run": True, "block": block, **plan})

    import sys as _s
    _s.path.insert(0, str(REPO / "lib"))
    import neon_blocks as nb
    import todoist as td

    out: dict = {"ok": True, "block": block, "written": [], "todoist": [], "warnings": []}
    goal_contents = [g["content"] for g in plan["goals"]]
    if goal_contents:
        try:
            out["written"] = nb.append_block_goals(block, goal_contents)
        except Exception as e:  # noqa: BLE001 -- keep going: Todoist + ritual still worth doing
            out["warnings"].append(f"build-order write failed: {e}")

    # Todoist: dedup against open 0g tasks by content (retry-safe).
    try:
        existing = {t.get("content", "").strip()
                    for t in (td._request("GET", f"/tasks?project_id={GOAL_PROJECT_ID}&limit=200") or {}).get("results", [])}
    except Exception as e:  # noqa: BLE001
        existing = set()
        out["warnings"].append(f"todoist dedup fetch failed: {e}")
    for g in plan["goals"]:
        if g["content"].strip() in existing:
            out["todoist"].append({"content": g["content"], "skipped": "exists"})
            continue
        try:
            t = td.create_task(g["content"], labels=g["labels"], due_string="today",
                               priority=4, project_id=GOAL_PROJECT_ID)  # API 4 == UI p1
            out["todoist"].append({"content": g["content"], "id": t.get("id")})
        except Exception as e:  # noqa: BLE001
            out["warnings"].append(f"todoist create failed for {g['content']!r}: {e}")
    for t_ in plan["todos"]:
        try:
            t = td.create_task(t_["content"], labels=t_["labels"], due_string="today", priority=1)
            out["todoist"].append({"content": t_["content"], "id": t.get("id"), "plain_todo": True})
        except Exception as e:  # noqa: BLE001
            out["warnings"].append(f"todoist todo failed for {t_['content']!r}: {e}")

    def _finish(block_at_request: str) -> None:
        # Cache refresh so the new #-1g goal reaches dtd, then close the -1g
        # ritual card + stamp 🎯 through the exact same path a watch swipe
        # uses. Skipped if the block rolled over meanwhile (--ritual always
        # acts on the CURRENT block). Runs AFTER the response and outside
        # any build-order lock: did-fast flocks the same .lock itself.
        try:
            subprocess.run(["/usr/bin/python3", str(DID_FAST), "--refresh-cache"],
                           capture_output=True, text=True, timeout=60)
        except Exception:
            pass
        if goal_contents and current_block() == block_at_request:
            try:
                subprocess.run(["/usr/bin/python3", str(DID_FAST), "--ritual", "-1g"],
                               capture_output=True, text=True, timeout=60)
            except Exception:
                pass

    if goal_contents:
        import threading
        threading.Thread(target=_finish, args=(block,), daemon=True).start()
    out["status"] = compute_status()
    out["line"] = _goal_line(block, out)
    return jsonify(out)


def _goal_line(block: str, out: dict) -> str:
    """One line for the watch: what the goal call wrote."""
    made = [t for t in out["todoist"] if t.get("id")]
    todos = sum(1 for t in made if t.get("plain_todo"))
    goals = max(len(out["written"]), len(made) - todos)
    parts = [f"{n} {word}{'s' * (n != 1)}" for n, word in ((goals, "goal"), (todos, "todo")) if n]
    line = f"{block}: {' + '.join(parts)} set" if parts else f"{block}: already set"
    if out["warnings"]:
        line += f" ({len(out['warnings'])} warning{'s' * (len(out['warnings']) != 1)})"
    return line


@app.route("/api/neg1n/describe", methods=["POST"])
def api_neg1n_describe():
    """The Apple Watch's -1t / -1l mic (2026-12-29, JM: "a way to describe
    what I did for the last two hours"). Body: {"text": "...", "nonce":
    "..."}. lib/voice_log stores the text where the next /-1t sweep reads it
    (tools/auton156/evidence.py prints it as `voice` evidence) and, when the
    text can be placed by rule, writes it as 😈 fills into the untracked
    holes of the nearest 2-hour block. Reply: {"ok", "outcome": "logged" |
    "saved" | "nothing", "window", "date", "entries", "reason", "line",
    "repeat"}; `line` is what the watch shows. A resend with the same nonce
    returns the first reply and writes nothing. 400 only for empty text."""
    import voice_log   # lib/, on sys.path since the neon import above
    body = request.get_json(silent=True) or {}
    reply, code = voice_log.handle(body.get("text"), body.get("nonce") or "")
    return jsonify(reply), code


def _int(v):
    return None if v is None else int(round(float(v)))


def _today_watch() -> dict:
    """Today's numbers from the ledger, or {} when it has none yet (before the
    03:50 baseline, or the DB is missing): callers answer null, which the
    watch draws as an empty track."""
    try:
        return neon_view.watch_view(datetime.now().date().isoformat()) or {}
    except Exception:  # noqa: BLE001 — a complication must never 500
        return {}


@app.route("/api/day-points")
def api_day_points():
    """Today's total 分 (0分 Σ) for the quarter-circle arc complication. `max`
    is a fixed reference scale (not a real ceiling: days can and do exceed
    it), matching what the user asked the arc to be scaled against."""
    w = _today_watch()
    return jsonify({
        "date": datetime.now().date().isoformat(),
        "points": _int(w.get("points")),
        "max": 1440,
        "through": w.get("through"),
    })


@app.route("/api/hcb")
def api_hcb():
    """Today's calories eaten (hcbi U) + today's hcbp+hcbc score (hcbi Y+AA,
    today's row: a daily figure, matching the 131 daily goal; NOT the Q2+Q3
    running total, which is a different, year-scale number)."""
    w = _today_watch()
    return jsonify({
        "date": datetime.now().date().isoformat(),
        "calories": _int(w.get("calories")),
        "hcbp_hcbc": _int(w.get("hcbp_hcbc")),
        "goal": 131,
    })


@app.route("/api/hcmp")
def api_hcmp():
    """Today's prayer count (0n AP, ص) and combined hcmp minutes (0n AQ+AR+AS
    = o314 + 冥想 + 其他人)."""
    w = _today_watch()
    return jsonify({
        "date": datetime.now().date().isoformat(),
        "prayers": _int(w.get("prayers")),
        "hcmp_minutes": _int(w.get("hcmp_minutes")),
    })


def watch_snapshot(now: datetime | None = None) -> dict:
    """Everything the Apple Watch app and its four complications show, in one
    response (2026-12-07, mobile/inkwell-ios/Watch): a watchOS widget refresh
    gets a small network budget, four round trips would waste it. Same bodies
    as /api/neg1n, /api/day-points, /api/hcb and /api/hcmp; an unreadable
    build-order.md keeps its {"error": ...} inside "neg1n", which the watch
    treats as a failed fetch."""
    w = _today_watch()
    date = (now or datetime.now()).date().isoformat()
    return {
        "neg1n": compute_status(now),
        "day_points": {"date": date, "points": _int(w.get("points")), "max": 1440},
        "hcb": {"date": date, "calories": _int(w.get("calories")),
                "hcbp_hcbc": _int(w.get("hcbp_hcbc")), "goal": 131},
        "hcmp": {"date": date, "prayers": _int(w.get("prayers")),
                 "hcmp_minutes": _int(w.get("hcmp_minutes"))},
    }


@app.route("/api/watch")
def api_watch():
    return jsonify(watch_snapshot())


WATCH_DIAG_LOG = Path.home() / "Library" / "Logs" / "neonwatch-diag.jsonl"


@app.route("/api/watch/diag", methods=["POST"])
def api_watch_diag():
    """The Apple Watch's reminder self-report (2026-12-12, "nothing buzzed"):
    notification permission, alert/sound/time-sensitive settings, -1n nudges
    pending + next fire, delivered count, last error, build. Sent after every
    re-plan, so Ix can see why the wrist is silent without JM reading it off."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "json object required"}), 400
    line = json.dumps({"at": datetime.now().isoformat(timespec="seconds"),
                       **{str(k)[:40]: v for k, v in list(body.items())[:30]}},
                      ensure_ascii=False)[:2000]
    try:
        if WATCH_DIAG_LOG.exists() and WATCH_DIAG_LOG.stat().st_size > 512_000:
            keep = WATCH_DIAG_LOG.read_text().splitlines()[-500:]
            WATCH_DIAG_LOG.write_text("\n".join(keep) + "\n")
        with WATCH_DIAG_LOG.open("a") as f:
            f.write(line + "\n")
    except OSError as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    return jsonify({"ok": True})


@app.route("/api/cardio", methods=["POST"])
def api_cardio():
    """VO2max + resting HR: janus's HealthKit CardioSync.swift (Apple
    Watch, 2026-12-10; formerly the Android phone's CardioSync.kt): {"readings": [{"kind": "vo2max"|"rhr", "time_ms", "value",
    "source"}]}. Merged into vault hcbi/hcbp/cardio-fitness.md (cardio_log)."""
    body = request.get_json(silent=True) or {}
    readings = body.get("readings")
    if not isinstance(readings, list) or len(readings) > 5000:
        return jsonify({"ok": False, "error": "readings must be a list"}), 400
    try:
        return jsonify({"ok": True, **cardio_log.apply_upload(readings)})
    except Exception as e:  # noqa: BLE001
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/sleep", methods=["POST"])
def api_sleep():
    """Apple Watch sleep from the janus iOS app (HealthKit sleepAnalysis, last
    72 h, re-sent whole every time) → fill-only 睡觉 / "fall asleep" Toggl
    entries. Rules in lib/sleep_sync.py (2026-12-09). Here, not janus-mobile,
    because this service is already on the Funnel: it works with the phone's
    VPN slot taken."""
    import sleep_sync
    if not os.environ.get("TOGGL_API_KEY"):   # read once, at toggl_api's import
        try:
            os.environ["TOGGL_API_KEY"] = (json.loads((Path.home() / ".claude.json").read_text())
                                           ["mcpServers"]["toggl_server"]["env"]["TOGGL_API_KEY"])
        except Exception:  # noqa: BLE001
            return jsonify({"ok": False, "error": "no Toggl key"}), 500
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from mcp.toggl_server import toggl_api
    try:
        return jsonify({"ok": True, **sleep_sync.sync(request.get_json(force=True) or {}, toggl_api)})
    except Exception as e:  # noqa: BLE001
        return jsonify({"ok": False, "error": str(e)}), 500


HEALTH_DB = None   # None = tools/health/store.py's ~/health/health.db; tests point it at a tmp file


def _health_store():
    """tools/health/store.py, loaded by path on first use: a broken health
    module must not stop this service from starting (KeepAlive would loop it),
    and its generic name must not land on sys.path here."""
    import importlib.util
    mod = sys.modules.get("health_store")
    if mod is None:
        spec = importlib.util.spec_from_file_location("health_store", REPO / "tools" / "health" / "store.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules["health_store"] = mod
    return mod


@app.route("/api/health", methods=["POST"])
def api_health():
    """Per-day Apple Health totals from an iPhone Shortcut (2026-12-20):
    {"date": "YYYY-MM-DD", "steps", "flights", "active_kcal", "exercise_min",
    "distance_mi"|"distance_km"|"distance_m"}, or {"days": [that, ...]}.
    Stored in ~/health/health.db (daily_push) for Claude sessions to query
    with tools/health/q.py. No Neon, no vault, nothing shown in janus."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "json object required"}), 400
    days = body.get("days") if "days" in body else [body]
    if not isinstance(days, list) or len(days) > 60 or not all(isinstance(d, dict) for d in days):
        return jsonify({"ok": False, "error": "days must be a list of at most 60 objects"}), 400
    try:
        hs = _health_store()
        con = hs.connect(HEALTH_DB)
        try:
            return jsonify({"ok": True, **hs.apply_push(con, days)})
        finally:
            con.close()
    except Exception as e:  # noqa: BLE001
        return jsonify({"ok": False, "error": str(e)}), 500


# The watch's own route when no phone is connected (2026-11-30, wear
# DirectApi.kt): Tailscale Funnel → this loopback listener behind a bearer
# gate. The Funnel must never point at PORT, which is unauthenticated.
#   tailscale funnel --bg --https=8443 --set-path /neg1n http://127.0.0.1:15562
# Its own token file, NOT vault-mobile's tokens.json: vault-mobile accepts
# every device in that file, so a token baked into the APK would open it.
FUNNEL_PORT = 15562
FUNNEL_TOKENS = Path.home() / ".config" / "neg1n" / "tokens.json"
# neg1n-applewatch: the Apple Watch app (2026-12-07), its own token so either
# watch can be revoked alone.
# janus-ios: the iPhone janus app posting Apple Watch sleep (2026-12-09).
# health-shortcut: the iPhone Shortcut posting daily Health totals (2026-12-20).
FUNNEL_DEVICES = {"neg1n-watch", "neg1n-applewatch", "janus-ios", "health-shortcut"}
# A token that lives in plain text inside a Shortcut is good for its one route
# only. Without this the gate admits any allowed device to every /api/ route,
# including /api/neg1n/complete, which completes tasks.
DEVICE_ROUTES = {"health-shortcut": {"/api/health"}}


@app.before_request
def _scope_device():
    allowed = DEVICE_ROUTES.get(request.environ.get("funnel.device"))
    if allowed is not None and request.path not in allowed:
        return jsonify({"ok": False, "error": "forbidden for this device"}), 403


if __name__ == "__main__":
    import funnel_gate  # lib/, already on sys.path for neon
    funnel_gate.start(app.wsgi_app, FUNNEL_PORT, FUNNEL_TOKENS, FUNNEL_DEVICES)
    app.run(host="0.0.0.0", port=PORT, threaded=True)
