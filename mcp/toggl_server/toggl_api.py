import base64
import errno
import http.client
import json
import sys
import os
import re
import signal
import ssl
import time
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import throttle
from .config import TOGGL_API_KEY, TOGGL_WORKSPACE_ID

# Settled history comes from JM's own store of entries (2026-10-21): any
# get_entries range that ends before the store's settled day (yesterday, once
# the nightly Ix sync has run) is answered from ~/vault/i156/toggl.sqlite via
# lib/toggl_store, with no Toggl request at all. Ranges that touch today
# stay live. TOGGL_LIVE=1 forces live; tests point STORE_PATH at nothing.
sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
STORE_PATH = Path(os.environ.get("TOGGL_DB") or (Path.home() / "vault" / "i156" / "toggl.sqlite"))

BASE_URL = "https://api.track.toggl.com/api/v9"
# One line per HTTP call (ts, pid, program, method, path, status, quota
# remaining / resets-in). The only way to answer "who spent the hourly
# quota" — nothing else records it (2026-10-20: a bucket went 582 -> 0 in
# 25 minutes with no caller identifiable).
REQUEST_LOG = Path.home() / ".cache" / "toggl-requests.log"
TAGS_REFETCH_MIN_S = 600.0

# janus polls the running timer only every 30s; signalling it after a
# timer-state change makes it refresh immediately. This lives in toggl_api
# (the shared HTTP layer) so EVERY caller benefits — the MCP server and
# /d357, not just the toggl_cli path that previously had its own nudge.
JANUS_PID = Path.home() / ".cache" / "janus.pid"

# Shared running-timer cache. Toggl's hourly quota is per BUCKET: every
# /me/* read (current, time_entries) is charged to one bucket, every
# /workspaces/* write to another (measured 2026-10-20: /me/current had 184
# left while /workspaces had 0 and vice-versa earlier). Reads therefore live
# on /me on purpose, so read load can never block a write; but the read
# bucket is finite (~600/hr) and several processes poll the running timer
# (janus every 30s, every open dtd picker via dtd-ticker, …), so:
#  - every live get_current() write-throughs here and pollers read this file
#    within CURRENT_CACHE_TTL instead of each hitting the API (N pollers ->
#    ~one network read per window: 12/hr at the 5-minute TTL);
#  - every MUTATION write-throughs the running state it already knows from
#    its own response (start -> the new entry, stop/delete -> None) instead of
#    invalidating and making every poller re-read. Before 2026-10-20 a morning
#    of 15 habit switches cost ~45 user-bucket reads and 402'd by 09:00.
# The TTL only bounds how late a timer changed from ANOTHER client (the phone
# app) is noticed; the elapsed clock is computed from the entry's start.
CURRENT_CACHE = Path.home() / ".cache" / "toggl-current.json"
CURRENT_CACHE_TTL = 300.0  # seconds
# A reading older than this is not merged into get_entries as "running".
CURRENT_CACHE_MAX_MERGE_AGE = 600.0


def _notify_tui():
    """SIGUSR1 the running janus so it refreshes now instead of on its poll.
    Best-effort: a missing/stale pid file or dead process is ignored."""
    try:
        os.kill(int(JANUS_PID.read_text().strip()), signal.SIGUSR1)
    except (FileNotFoundError, ValueError, ProcessLookupError, PermissionError):
        pass


def _offset_times(entry):
    """Rewrite an entry's trailing-Z start/stop as +00:00, the form GET returns.
    POST answers "...Z", which fromisoformat rejects on Python 3.9 (bug
    2026-11-04: janus's timer sat at 0m00.0s until the next live read)."""
    if isinstance(entry, dict):
        for k in ("start", "stop"):
            v = entry.get(k)
            if isinstance(v, str) and v.endswith("Z"):
                entry[k] = v[:-1] + "+00:00"
    return entry


def _write_current_cache(entry):
    """Persist the last-known running entry (or None when idle) so concurrent
    pollers can share one fetch. Atomic tmp+replace so a reader never sees a
    torn file. Best-effort: a write failure just means no sharing this round."""
    try:
        CURRENT_CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CURRENT_CACHE.with_suffix(".json.tmp")
        payload = {"ts": time.time(), "entry": _offset_times(entry)}
        tmp.write_text(json.dumps(payload))
        tmp.replace(CURRENT_CACHE)
    except OSError:
        return
    # Shared with the other hosts (lib/running_timer.mirror, 2026-12-05).
    try:
        import running_timer
        running_timer.mirror(payload, CURRENT_CACHE)
    except Exception:
        pass


def _invalidate_current_cache():
    """Drop the cache so the next read fetches fresh. Only for callers that
    changed the running state through a path whose response they did not keep
    (janus's bulk edits); the mutation helpers below write-through instead."""
    try:
        CURRENT_CACHE.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        import running_timer
        running_timer.invalidated(CURRENT_CACHE)
    except Exception:
        pass


def _read_current_cache(max_age=None):
    """(found, entry) from the shared cache with NO network fallback. found is
    False when the file is missing, torn, or older than max_age (None = any
    age). Lets mutations and get_entries consult the last observation without
    spending a user-bucket read."""
    try:
        try:
            # Newest reading from any host (lib/running_timer.newest_raw,
            # 2026-12-05): a timer started on the other Mac counts at once.
            import running_timer
            raw = running_timer.newest_raw(CURRENT_CACHE)
        except ImportError:
            raw = json.loads(CURRENT_CACHE.read_text())
        if raw is None:
            return False, None
        if max_age is not None and time.time() - float(raw["ts"]) > max_age:
            return False, None
        return True, raw["entry"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False, None


def _cached_is(entry_id):
    """True when the shared cache's last observation says `entry_id` is the
    running entry."""
    found, cur = _read_current_cache()
    return bool(found and isinstance(cur, dict) and cur.get("id") == entry_id)


def _auth_header():
    creds = base64.b64encode(f"{TOGGL_API_KEY}:api_token".encode()).decode()
    return f"Basic {creds}"


# Toggl is a ~1 req/sec leaky bucket; bursts get 429. Defaults ride the backoff
# out (good for background/MCP callers). Interactive callers that must never
# freeze the UI (dtd's execute-silent action scripts) lower these via env so a
# 429 fails fast instead of sleeping up to ~60s mid-keystroke.
_MAX_429_RETRIES = int(os.environ.get("TOGGL_MAX_429_RETRIES", "3"))
# Test suites must never spend the hourly quota (2026-10-20: tools/tg tests
# were found making ~20 live /projects calls per run, and one tried to
# CREATE an entry). Under pytest, a call that reaches the REAL urlopen is a
# test bug; tests that mean to hit Toggl set TOGGL_ALLOW_NETWORK=1.
_REAL_URLOPEN = urllib.request.urlopen


def _guard_network():
    if (os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("TOGGL_ALLOW_NETWORK")
            and urllib.request.urlopen is _REAL_URLOPEN):
        raise RuntimeError("Toggl API call blocked under pytest (set TOGGL_ALLOW_NETWORK=1 to allow)")
_MAX_429_DELAY = float(os.environ.get("TOGGL_MAX_429_DELAY", "30"))
# Per-request socket timeout (2026-11-10). Without one a stalled connect or a
# half-open read blocks forever; janus on Straylight froze for 2h on a flapping
# hotel link with its tickers stuck inside urlopen. Covers connect/recv only,
# not getaddrinfo.
_HTTP_TIMEOUT = float(os.environ.get("TOGGL_HTTP_TIMEOUT", "10"))


# A Toggl-side outage is not the caller's mistake (2026-12-14: a create came
# back 400 with the body `Post "http://warehouse-api.track.svc.cluster.local/…":
# dial tcp 10.129.127.54:80: connect: connection refused`, one of Toggl's own
# services being down, and janus dropped the entry). A 5xx, or a 400 whose
# body is an upstream connection failure, is retried a bounded number of
# times with a short backoff. A genuine validation 400 is not.
_TRANSIENT_RETRIES = int(os.environ.get("TOGGL_TRANSIENT_RETRIES", "2"))
_TRANSIENT_DELAY = float(os.environ.get("TOGGL_TRANSIENT_DELAY", "0.5"))
_UPSTREAM_DOWN = re.compile(
    r"connection refused|dial tcp|\.svc\.cluster\.local|upstream connect|no healthy upstream"
    r"|i/o timeout|context deadline exceeded", re.I)


def _transient_failure(code, error_body):
    if code in (500, 502, 503, 504):
        return True
    return code == 400 and bool(_UPSTREAM_DOWN.search(error_body or ""))


# A connection cut mid-flight (2026-12-19 `[Errno 53] Software caused
# connection abort` just after a wake from sleep; 2026-12-21 `EOF occurred in
# violation of protocol`): one dropped socket, gone on the next try. A GET is
# resent once. Not a timeout (each costs _HTTP_TIMEOUT) and not DNS failure /
# network unreachable / connection refused: that is a machine that is
# offline, and a resend only delays the error.
_DROPPED_ERRNOS = (errno.ECONNABORTED, errno.ECONNRESET, errno.EPIPE)


def _dropped_connection(exc):
    reason = getattr(exc, "reason", None)
    for e in (exc, reason):
        if isinstance(e, (TimeoutError, ssl.SSLCertVerificationError)):
            return False
        if isinstance(e, (ssl.SSLEOFError, http.client.RemoteDisconnected, http.client.IncompleteRead)):
            return True
        if isinstance(e, ssl.SSLError):
            return "EOF occurred in violation of protocol" in str(e)
        if isinstance(e, OSError) and e.errno in _DROPPED_ERRNOS:
            return True
    return False


def _request(method, path, body=None, base=None, want_headers=False, already=None):
    """One Toggl HTTP call. `path` is relative to BASE_URL (v9) or `base`.

    Quota handling (2026-10-20): the path's hourly-quota bucket is checked
    FIRST; while that bucket is in a 402 cooldown the call raises at once with
    no network request (a send would be a guaranteed 402, and acquire()'s wait
    cap used to let exactly those through). A 402 arms only ITS bucket's
    cooldown for the server's own reset estimate; a 429 arms the short global
    one and is retried. When a successful response says the bucket just hit
    zero (X-Toggl-Quota-Remaining: 0) the cooldown is armed proactively, so
    the next caller doesn't have to eat the 402 to learn it.
    want_headers=True returns (result, headers) for paginated endpoints.

    Transient failures (_transient_failure) are retried up to
    _TRANSIENT_RETRIES times. GET and PUT are safe to resend as they are. A
    POST creates something, and the failed one may have landed all the same,
    so it is only resent when the caller passes `already`: a callable that
    looks for what the POST was creating and returns it (that entry is then
    this call's result, nothing is sent again) or None (not there: resend).
    If `already` itself fails, nothing is resent and the first error stands.
    PATCH/DELETE and a POST without `already` are never resent."""
    url = f"{base or BASE_URL}{path}"
    data = json.dumps(body).encode() if body else None
    bucket = throttle.bucket_for(path, method)
    left = throttle.quota_remaining(bucket)
    if left > 0 and method == "GET":
        # Only READS are refused locally: a poll into an exhausted bucket is
        # a guaranteed 402 and there are many of them. A WRITE always goes
        # out and Toggl decides: refusing a start/create on a local guess is
        # an outage (2026-10-20, half an hour of "can't add entries"); a
        # wasted 402 is one request.
        _log_request(method, path, "skip-402", None)
        raise RuntimeError(
            f"Toggl API {method} {path} -> 402 (hourly quota for the {bucket} bucket is "
            f"exhausted; resets in {int(left)}s; request not sent)")
    # On 429, honour Retry-After (Toggl doesn't always send it, so fall back to
    # capped exponential backoff). Without this a tripped limit raises straight
    # to the UI and the next poll re-trips it — the same pattern ibx/slack.py
    # and ibx/sync_external_replies.py already use for their APIs.
    attempt = transient = 0
    dropped = False
    while attempt < _MAX_429_RETRIES:
        _guard_network()
        throttle.acquire()  # client-side pacing, shared across all processes
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", _auth_header())
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
                if resp.status == 200:
                    raw = resp.read()
                    result = json.loads(raw) if raw else None
                    headers = getattr(resp, "headers", None)
                    _log_request(method, path, resp.status, headers)
                    _note_quota_headers(headers, bucket)
                    if method != "GET":  # a mutation succeeded → wake janus now
                        _notify_tui()
                    return (result, headers) if want_headers else result
                return (None, None) if want_headers else None
        except urllib.error.HTTPError as e:
            error_body = e.read().decode() if e.fp else ""
            _log_request(method, path, e.code, e.headers)
            if e.code == 402:
                # Hourly quota: the body says how long ("reset in N seconds"),
                # the header too. Arm THIS bucket only.
                est = throttle.parse_reset_seconds(error_body)
                if est is None:
                    est = _header_float(e.headers, "X-Toggl-Quota-Resets-In")
                throttle.note_quota_reset(est, bucket=bucket)
            elif e.code == 429:
                throttle.note_rate_limit()  # short global leaky-bucket cooldown
                if attempt < _MAX_429_RETRIES - 1:
                    retry_after = e.headers.get("Retry-After")
                    delay = int(retry_after) if retry_after and retry_after.isdigit() else 2 ** attempt
                    time.sleep(min(delay, _MAX_429_DELAY))
                    attempt += 1
                    continue
            elif (_transient_failure(e.code, error_body) and transient < _TRANSIENT_RETRIES
                  and (method in ("GET", "PUT") or (method == "POST" and already is not None))):
                transient += 1
                time.sleep(_TRANSIENT_DELAY * 2 ** (transient - 1))
                if method == "POST":
                    try:
                        found = already()
                    except Exception:  # noqa: BLE001 - cannot tell whether it landed: do not send it twice
                        raise RuntimeError(f"Toggl API {method} {path} -> {e.code}: {error_body}") from None
                    if found is not None:
                        _notify_tui()
                        return (found, None) if want_headers else found
                continue
            raise RuntimeError(f"Toggl API {method} {path} -> {e.code}: {error_body}")
        except (OSError, http.client.IncompleteRead) as e:
            if (method == "GET" and not dropped and _TRANSIENT_RETRIES > 0
                    and _dropped_connection(e)):
                dropped = True
                time.sleep(_TRANSIENT_DELAY)
                continue
            raise


def _log_request(method, path, status, headers):
    if urllib.request.urlopen is not _REAL_URLOPEN:
        return  # a mocked response is not traffic (2026-10-20: a test's fake "599 left" misled the diagnosis)
    try:
        prog = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else "?"
        rem = _header_float(headers, "X-Toggl-Quota-Remaining")
        rst = _header_float(headers, "X-Toggl-Quota-Resets-In")
        REQUEST_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(REQUEST_LOG, "a") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{os.getpid()}\t{prog}\t{method}\t"
                     f"{path.split('?')[0]}\t{status}\t{'' if rem is None else int(rem)}\t"
                     f"{'' if rst is None else int(rst)}\n")
    except Exception:  # noqa: BLE001 — logging never breaks a call
        pass


def _header_float(headers, name):
    try:
        v = headers.get(name) if headers is not None else None
        return float(v) if v is not None else None
    except (TypeError, ValueError, AttributeError):
        return None


def _note_quota_headers(headers, bucket):
    """Arm the bucket's cooldown when a SUCCESSFUL response reports the quota
    just ran out, so the next request doesn't have to 402 to find out."""
    rem = _header_float(headers, "X-Toggl-Quota-Remaining")
    if rem is not None and rem <= 0:
        throttle.note_quota_reset(_header_float(headers, "X-Toggl-Quota-Resets-In"), bucket=bucket)


def _record_create(entry, task_id=None):
    """Log a first-party create for JM Dash's source dimension (lib/jmsource).
    Toggl doesn't return which client made an entry, so the creator logs it.
    Creator wins: a later stop or edit through another surface doesn't
    change an entry's source. `task_id`: the Todoist task the entry is FOR,
    when the caller says so explicitly (never guessed from the environment:
    a batch process's env names one task, not each entry's). It goes on the
    source-log row and into lib/task_entries (data architecture item 1)."""
    try:
        if not isinstance(entry, dict) or not entry.get("id"):
            return
        lib = str(Path.home() / "i446-monorepo" / "lib")
        if lib not in sys.path:
            sys.path.insert(0, lib)
        import jmsource
        jmsource.record("time", entry["id"], **({"task": str(task_id)} if task_id else {}))
        if task_id:
            import task_entries
            task_entries.record(task_id, entry["id"], "toggl_api")
    except Exception:
        pass


def _store_mod():
    lib = str(Path.home() / "i446-monorepo" / "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    import toggl_store
    return toggl_store


def _mark_store_dirty(start_iso=None, entry_id=None):
    """Tell the entries store a day is about to change, so readers go live for
    it until the next sync (see lib/toggl_store.dirty_days). Called BEFORE the
    request: a write that times out may still have landed. Best-effort."""
    try:
        ts = _store_mod()
        days = set()
        if start_iso:
            dt_ = datetime.fromisoformat(str(start_iso).replace("Z", "+00:00"))
            if dt_.tzinfo is None:
                dt_ = dt_.replace(tzinfo=_local_tz())
            days.add(dt_.astimezone(ts.HOME_TZ).date())
            days.add(dt_.astimezone(_local_tz()).date())
        if entry_id is not None:
            d = ts.day_of(int(entry_id), STORE_PATH)
            if d:
                days.add(d)
        for d in days:
            ts.mark_dirty(d, STORE_PATH)
    except Exception:  # noqa: BLE001
        pass


def create_entry(description, start_iso, stop_iso, duration_sec, project_id=None, tags=None,
                 task_id=None):
    _mark_store_dirty(start_iso)
    body = {
        "description": description,
        "start": start_iso,
        "stop": stop_iso,
        "duration": duration_sec,
        "workspace_id": TOGGL_WORKSPACE_ID,
        "created_with": "mcp-toggl-custom",
    }
    if project_id:
        body["project_id"] = project_id
    if tags:
        body["tags"] = tags
    entry = _request("POST", f"/workspaces/{TOGGL_WORKSPACE_ID}/time_entries", body,
                     already=lambda: _find_created(body))
    _record_create(entry, **({"task_id": task_id} if task_id else {}))
    return entry


def _instant(value):
    """A tz-aware datetime from a Toggl/ISO timestamp, else None."""
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo is not None else d.replace(tzinfo=_local_tz())


def _find_created(body):
    """The entry a failed create/start POST was making, if Toggl has it after
    all: same description, project and start (to the second), and the same
    stop for a completed entry / still running for a timer. None when it is
    not there. Raises when Toggl cannot be read (the caller then must not
    resend). Always a live read: the store may predate the POST."""
    start = _instant(body.get("start"))
    if start is None:
        return None
    running = (body.get("duration") or 0) < 0
    if running:
        cur = _request("GET", "/me/time_entries/current")
        candidates = [cur] if isinstance(cur, dict) else []
    else:
        from urllib.parse import quote
        lo = (start - timedelta(days=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        hi = (start + timedelta(days=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        candidates = _request("GET", f"/me/time_entries?start_date={quote(lo)}&end_date={quote(hi)}") or []
    stop = None if running else _instant(body.get("stop"))
    for e in candidates:
        if not isinstance(e, dict) or (e.get("description") or "") != (body.get("description") or ""):
            continue
        if (e.get("project_id") or None) != (body.get("project_id") or None):
            continue
        e_start = _instant(e.get("start"))
        if e_start is None or abs((e_start - start).total_seconds()) >= 1:
            continue
        if running:
            if (e.get("duration") or 0) < 0:
                return e
            continue
        e_stop = _instant(e.get("stop"))
        if stop is not None and e_stop is not None and abs((e_stop - stop).total_seconds()) < 1:
            return e
    return None


def start_timer(description, project_id=None, tags=None, start_time=None, task_id=None):
    import datetime
    if start_time:
        start = start_time  # ISO format string
    else:
        start = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {
        "description": description,
        "start": start,
        "duration": -1,
        "workspace_id": TOGGL_WORKSPACE_ID,
        "created_with": "mcp-toggl-custom",
    }
    if project_id:
        body["project_id"] = project_id
    if tags:
        body["tags"] = tags
    if start_time:
        _mark_store_dirty(start_time)  # a backdated start can reach a settled day
    entry = _offset_times(_request("POST", f"/workspaces/{TOGGL_WORKSPACE_ID}/time_entries", body,
                                   already=lambda: _find_created(body)))
    _record_create(entry, **({"task_id": task_id} if task_id else {}))
    if isinstance(entry, dict):
        _write_current_cache(entry)  # we KNOW what's running now: no re-read
    return entry


def stop_timer(entry_id):
    entry = _request("PATCH", f"/workspaces/{TOGGL_WORKSPACE_ID}/time_entries/{entry_id}/stop")
    # Only one entry can run per user, so a successful stop means idle.
    _write_current_cache(None)
    # Value-tag 媒分 credit (2026-09-16): every stop path funnels through
    # here, so an explicitly #-1/#-2/#-3-tagged entry is credited exactly
    # once regardless of who stopped it. Best-effort; see tag_credits.py.
    if isinstance(entry, dict):
        _credit_value_tags(entry)
    return entry


def get_current():
    """Live fetch of the running entry (None when idle). Write-throughs to the
    shared cache so concurrent pollers can ride this fetch via get_current_cached.
    USER-BUCKET read (30/hr on every plan): prefer get_current_cached unless a
    just-changed-elsewhere timer must be caught right now."""
    entry = _request("GET", "/me/time_entries/current")
    _write_current_cache(entry)
    return entry


def get_current_cached(max_age=CURRENT_CACHE_TTL):
    """Running entry from the shared cache when it's younger than max_age, else a
    live get_current() (which refreshes the cache). Lets many pollers share ~one
    network read per max_age window. The footer/elapsed clock is computed from the
    entry's start time, so a slightly stale entry still renders an exact clock;
    only detection of a timer changed from ANOTHER client lags by up to max_age.
    Every mutation made through this module write-throughs the cache at once.
    Falls back to live on any cache problem (missing, torn, malformed)."""
    found, entry = _read_current_cache(max_age)
    if found:
        return entry
    return get_current()


def _date_part(value, default):
    """A date from a 'YYYY-MM-DD' or RFC3339 string (tz-aware ones converted
    to the active local zone first), a date/datetime, or `default` when None."""
    if value is None or value == "":
        return default
    if isinstance(value, datetime):
        d = value
    elif hasattr(value, "year") and not isinstance(value, str):
        return value  # a date
    else:
        text = str(value).replace("Z", "+00:00")
        try:
            d = datetime.fromisoformat(text)
        except ValueError:
            return datetime.strptime(text[:10], "%Y-%m-%d").date()
        if len(text) <= 10:
            return d.date()
    if d.tzinfo is not None:
        d = d.astimezone(_local_tz())
    return d.date()


def _local_tz():
    try:
        sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
        import daytime
        return daytime.active_zone()
    except Exception:  # noqa: BLE001
        return datetime.now().astimezone().tzinfo


def get_entries(start_date=None, end_date=None, include_running=True):
    """Time entries starting on the local days [start_date, end_date) (end
    exclusive), v9 shaped: id, description, start, stop, duration (negative
    while running), project_id, tags as NAMES, ...

    Read bucket on purpose (2026-10-20): GET /me/time_entries is charged to
    Toggl's /me hourly quota, which is separate from the /workspaces quota
    the writes use, so no amount of read load can block starting or adding
    an entry. (A Reports-API version was tried the same morning: it put the
    reads on the WRITE bucket and the morning's reads blocked every write.)

    Bounds: bare dates are sent as local-midnight RFC3339 instants, so the
    window is exact in the active zone (v9 reads bare dates as UTC midnights,
    which chopped the last ~7h of a PT day); RFC3339 strings pass through.
    The running entry is included when it started inside the window;
    include_running=False drops it (completed time only)."""
    tz = _local_tz()
    today = datetime.now(tz).date()
    start = _date_part(start_date, today)
    end_excl = _date_part(end_date, start + timedelta(days=1))
    stored = _from_store(start, end_excl - timedelta(days=1))
    if stored is not None:
        return stored
    s_iso = datetime.combine(start, datetime.min.time(), tzinfo=tz).isoformat()
    e_iso = datetime.combine(end_excl, datetime.min.time(), tzinfo=tz).isoformat()
    from urllib.parse import quote
    try:
        entries = _request("GET", f"/me/time_entries?start_date={quote(s_iso)}&end_date={quote(e_iso)}") or []
    except Exception as e:
        # /me/time_entries reaches back about 90 days. A dirty day older than
        # that cannot be read live, so the store's copy (stale by the write
        # that dirtied it) beats an error until the weekly sweep re-pulls it.
        if start < today - timedelta(days=LIVE_REACH_DAYS):
            stale = _from_store(start, end_excl - timedelta(days=1), ignore_dirty=True)
            if stale is not None:
                print(f"WARN toggl live read failed for {start}, serving the store's "
                      f"pre-edit copy: {e}", file=sys.stderr)
                return stale
        raise
    if not include_running:
        entries = [e for e in entries if (e.get("duration") or 0) >= 0 and e.get("stop")]
    return entries


LIVE_REACH_DAYS = 80  # /me/time_entries serves roughly the last 90 days


def _from_store(start, end_incl, ignore_dirty=False):
    """Entries from the local store when it settles the whole range, else None
    (the caller then goes live). Never raises: a missing or unreadable store
    simply means live."""
    try:
        import toggl_store
    except ImportError:
        return None
    try:
        if not toggl_store.covers(start, end_incl, STORE_PATH, ignore_dirty=ignore_dirty):
            return None
        return toggl_store.entries(start, end_incl, STORE_PATH)
    except Exception as e:  # noqa: BLE001
        print(f"WARN toggl store read failed, going live: {e}", file=sys.stderr)
        return None


PROJECTS_CACHE = Path.home() / ".cache" / "toggl-projects.json"
PROJECTS_CACHE_TTL = 3600.0


def get_projects(max_age=PROJECTS_CACHE_TTL):
    """List all workspace projects (id, name, active, ...). Disk-cached for
    max_age seconds (2026-10-20: tg-fast resolved the project on EVERY /tg
    through a live /workspaces/{id}/projects read, so each habit switch
    spent a workspace-bucket request on a list that changes a few times a
    year). max_age=0 forces a live read."""
    try:
        raw = json.loads(PROJECTS_CACHE.read_text())
        if max_age and time.time() - float(raw["ts"]) <= max_age:
            return raw["projects"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    projects = _request("GET", f"/workspaces/{TOGGL_WORKSPACE_ID}/projects")
    if isinstance(projects, list):
        try:
            PROJECTS_CACHE.parent.mkdir(parents=True, exist_ok=True)
            tmp = PROJECTS_CACHE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"ts": time.time(), "projects": projects}))
            tmp.replace(PROJECTS_CACHE)
        except OSError:
            pass
    return projects


def _credit_value_tags(entry):
    """Value-tag 媒分 credit (2026-09-16): append an explicitly #-1/#-2/#-3
    tagged entry's minutes to its 0n column, once (journaled). Best-effort;
    see tag_credits.py. Attaches the human lines as entry["_tag_credits"]."""
    try:
        from . import tag_credits
    except ImportError:  # loaded as a plain script, not a package
        import tag_credits  # type: ignore[no-redef]
    try:
        entry["_tag_credits"] = tag_credits.credit_entry(entry)
    except Exception as e:  # noqa: BLE001
        print(f"WARN tag credit failed: {e}", file=sys.stderr)
        entry["_tag_credits"] = []
    return entry


def update_entry(entry_id, **fields):
    """Update a time entry. Supported fields: description, start, stop, duration, project_id, tags.

    Setting `stop` on the RUNNING entry is a stop in all but name (janus
    retime, janus-mobile), so it gets the same value-tag credit as
    stop_timer; a retime of an already-closed entry does not (2026-09-17)."""
    found, cur = _read_current_cache()
    if not found:
        # Cold cache (no janus on this machine): one live read is worth it so
        # a value-tagged running entry still gets its 媒分 credit on stop.
        try:
            cur = get_current_cached()
        except Exception:  # noqa: BLE001
            cur = None
    was_running = isinstance(cur, dict) and cur.get("id") == entry_id
    body = {"workspace_id": TOGGL_WORKSPACE_ID}
    body.update(fields)
    _mark_store_dirty(fields.get("start"), entry_id)  # the day it leaves and the day it lands on
    entry = _request("PUT", f"/workspaces/{TOGGL_WORKSPACE_ID}/time_entries/{entry_id}", body)
    if was_running and fields.get("stop"):
        _write_current_cache(None)  # the running entry was closed
        if isinstance(entry, dict):
            _credit_value_tags(entry)
    elif isinstance(entry, dict) and (entry.get("duration") or 0) < 0:
        # Still running with fields changed, OR a closed entry REOPENED
        # (janus: stop=None, duration=-epoch): either way this is what runs now.
        _write_current_cache(entry)
    return entry


def delete_entry(entry_id):
    path = f"/workspaces/{TOGGL_WORKSPACE_ID}/time_entries/{entry_id}"
    was_running = _cached_is(entry_id)  # writes are never refused locally, see _request
    _mark_store_dirty(entry_id=entry_id)
    _guard_network()
    throttle.acquire()  # same client-side pacing as _request()
    req = urllib.request.Request(f"{BASE_URL}{path}", method="DELETE")
    req.add_header("Authorization", _auth_header())
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
            ok = resp.status in (200, 204)
            _log_request("DELETE", path, resp.status, getattr(resp, "headers", None))
            if ok:
                if was_running:  # deleting the running entry → idle
                    _write_current_cache(None)
                _notify_tui()
            return ok
    except urllib.error.HTTPError as e:
        body = e.read().decode() if e.fp else ""
        if e.code == 402:
            throttle.note_quota_reset(throttle.parse_reset_seconds(body),
                                      bucket=throttle.bucket_for(path, "DELETE"))
        elif e.code == 429:
            throttle.note_rate_limit()
        raise RuntimeError(f"Toggl API DELETE -> {e.code}: {body}")


AM_CONFIRM_TOKEN = "!!"


def am_overwrite_warning(start_dt, end_dt, now=None, entries=None):
    """'are you sure?' text when a range typed for an EARLIER day sits in the
    morning, would overwrite entries there, and the same clock time twelve
    hours later is empty: the shape of a PM time typed without its 12
    (2026-12-01: "fall asleep 0900-0945" and "1st hci 0800-0830" logged the
    next morning for the evening before, each trimming that morning's real
    entries). None when the range looks deliberate. `entries` is for tests;
    otherwise the day is fetched the way trim_range fetches it. Callers
    (tg-fast range create, did-fast range items) refuse on a warning unless
    the input carries AM_CONFIRM_TOKEN."""
    tz = start_dt.tzinfo
    now = now or datetime.now(tz)
    day = start_dt.date()
    if day >= now.astimezone(tz).date():
        return None
    noon = start_dt.replace(hour=12, minute=0, second=0, microsecond=0)
    if end_dt > noon or end_dt <= start_dt:
        return None
    if entries is None:
        entries = get_entries(
            start_date=(day - timedelta(days=1)).isoformat(),
            end_date=(day + timedelta(days=2)).isoformat(),
        ) or []
    pm_start, pm_end = start_dt + timedelta(hours=12), end_dt + timedelta(hours=12)
    hit, pm_busy = [], False
    for e in entries:
        try:
            e_start = datetime.fromisoformat(e["start"]).astimezone(tz)
            e_end = datetime.fromisoformat(e["stop"]).astimezone(tz)
        except (KeyError, ValueError, TypeError):
            continue  # running or malformed: not evidence either way
        if (e_end - e_start).total_seconds() < 60:
            continue  # 0-minute markers (-1g stamps) neither block nor count
        if e_start < end_dt and e_end > start_dt:
            hit.append(e.get("description") or "(no name)")
        if e_start < pm_end and e_end > pm_start:
            pm_busy = True
    if not hit or pm_busy:
        return None
    names = ", ".join(dict.fromkeys(hit))
    return (f"are you sure? {start_dt:%H%M}-{end_dt:%H%M} on {day.month}/{day.day} overwrites "
            f"{names}, and {pm_start:%H%M}-{pm_end:%H%M} is empty. "
            f"Retype with {pm_start:%H%M}-{pm_end:%H%M}, or add {AM_CONFIRM_TOKEN} to keep the morning time.")


KEEP_SLACK_S = 60   # how far a kept entry's start/stop may sit from the range's


def replace_entry(entry_id, description, start_iso, stop_iso, duration_sec, project_id=None, tags=None):
    """Rewrite a COMPLETED entry in place with what create_entry would have
    made: one PUT instead of delete + create, and the entry keeps its id
    (2026-12-16, janus-mobile log: one fewer paced Toggl call per swipe).
    project_id None clears the project and tags None/[] clears the tags, as a
    fresh create without them would. Not update_entry: that treats a `stop`
    on whatever the running-timer cache names as a timer stop and credits
    value tags; this entry is already closed. Raises on any failure."""
    _mark_store_dirty(start_iso, entry_id)
    body = {
        "workspace_id": TOGGL_WORKSPACE_ID,
        "description": description,
        "start": start_iso,
        "stop": stop_iso,
        "duration": duration_sec,
        "project_id": project_id or None,
        "tags": list(tags or []),
    }
    entry = _request("PUT", f"/workspaces/{TOGGL_WORKSPACE_ID}/time_entries/{entry_id}", body)
    if not isinstance(entry, dict) or not entry.get("id"):
        raise RuntimeError(f"replace_entry {entry_id}: unexpected reply")
    return entry


def trim_range(start_dt, end_dt, exclude_ids=None, _keep=None):
    """Ensure no existing Toggl entry -- completed or the currently-running
    one -- keeps covering [start_dt, end_dt) once a new or retimed entry
    claims it. Split/trim/delete whatever overlaps, except any id in
    exclude_ids (the entry itself, when this is a RETIME rather than a plain
    create -- it shouldn't try to trim itself out from under its own edit).

    Shared by every caller that creates or moves a definite time range:
    tg-fast.py's "<desc> <start>-<end>" range creation, did-fast.py's
    time-range /did items, and janus.py's entry-edit-to-a-new-time path
    (2026-07-19: "if I edit an event with a new time... MECE -- shorten [an
    overlapping entry] to make room, or delete the old one if full overlap").
    Originally did-fast-only (as `_trim_toggl_range`, fixing the 2026-07-16
    "asha"/"asha prep" double-count); promoted here once a third caller
    needed the identical logic rather than a third copy of it.

    The running entry is special-cased: it has no fixed end. If the range cuts
    it in two (a pre-range portion survives), it is stopped where the range
    begins and NOT resumed afterwards (JM 2026-12-04). If the range covers its
    start instead, it is RESUMED as a new running entry right after the range,
    so live tracking keeps going instead of silently vanishing. Returns
    human-readable log lines, one per entry trimmed/split/stopped/resumed."""
    exclude_ids = exclude_ids or set()
    tz = start_dt.tzinfo
    results = []
    day = start_dt.date()
    # Toggl's start_date/end_date filter is UTC-based: a [day, day+1) local
    # window drops every evening-PT entry AND the running entry (both land on
    # the next UTC day), which made the running special-case below dead code
    # after ~17:00 (bug 2026-07-27: "2101-2115 snack" didn't split the
    # running run timer). Fetch a ±1-day window — the datetime overlap check
    # below filters precisely, so the extra entries are harmless.
    entries = get_entries(
        start_date=(day - timedelta(days=1)).isoformat(),
        end_date=(day + timedelta(days=2)).isoformat(),
    ) or []
    if _keep is not None:
        keep_id, box = _keep
        for e in entries:
            if str(e.get("id")) != str(keep_id) or (e.get("duration") or 0) < 0 or not e.get("stop"):
                continue
            try:
                k_start = datetime.fromisoformat(e["start"]).astimezone(tz)
                k_stop = datetime.fromisoformat(e["stop"]).astimezone(tz)
            except (KeyError, ValueError, TypeError):
                continue
            if (abs((k_start - start_dt).total_seconds()) <= KEEP_SLACK_S
                    and abs((k_stop - end_dt).total_seconds()) <= KEEP_SLACK_S):
                exclude_ids = set(exclude_ids) | {e["id"]}
                box.append(e)
    for e in entries:
        if e.get("id") in exclude_ids:
            continue
        try:
            e_start = datetime.fromisoformat(e["start"]).astimezone(tz)
        except (KeyError, ValueError, TypeError):
            continue
        is_running = (e.get("duration") or 0) < 0
        if is_running:
            e_end = datetime.now(tz)
        else:
            stop = e.get("stop")
            if not stop:
                continue
            try:
                e_end = datetime.fromisoformat(stop).astimezone(tz)
            except (ValueError, TypeError):
                continue
        if e_end <= start_dt or e_start >= end_dt:
            continue  # no overlap
        desc = e.get("description") or ""
        proj_id = e.get("project_id")
        tags = e.get("tags") or None
        kept_pre = False
        if e_start < start_dt:
            pre_end = start_dt - timedelta(minutes=1)
            if pre_end > e_start:
                create_entry(desc, e_start.isoformat(), pre_end.isoformat(),
                              int((pre_end - e_start).total_seconds()), proj_id, tags)
                results.append(f"Trimmed: {desc} {e_start:%H:%M}-{pre_end:%H:%M}")
                kept_pre = True
        if is_running and kept_pre:
            # The range cut the running entry in two: it ends where the new
            # range begins, and the timer stays stopped (JM 2026-12-04: "If I
            # add a task that cuts the current task in two, I don't want the
            # timer to keep going").
            results.append(f"Stopped: {desc} at {start_dt:%H:%M}")
        elif is_running:
            # The range covers the running entry's start (a retime pushing it
            # later): resume it after the range so live tracking continues.
            post_start = end_dt + timedelta(minutes=1)
            start_timer(desc, proj_id, tags, start_time=post_start.isoformat())
            results.append(f"Resumed: {desc} from {post_start:%H:%M}")
        elif e_end > end_dt:
            post_start = end_dt + timedelta(minutes=1)
            if e_end > post_start:
                create_entry(desc, post_start.isoformat(), e_end.isoformat(),
                              int((e_end - post_start).total_seconds()), proj_id, tags)
                results.append(f"Trimmed: {desc} {post_start:%H:%M}-{e_end:%H:%M}")
        delete_entry(e["id"])
    return results


def trim_range_keeping(start_dt, end_dt, keep_id):
    """trim_range for a range that REPLACES one known entry (the row swiped in
    janus mobile). -> (log lines, kept). kept is True when `keep_id` is a
    completed entry whose start and stop each lie within KEEP_SLACK_S of the
    range's: it is then left alone for replace_entry to rewrite, and every
    other overlap is trimmed as usual. Otherwise kept is False and this is
    exactly trim_range (the entry, if it overlaps, is trimmed away)."""
    box = []
    lines = trim_range(start_dt, end_dt, _keep=(keep_id, box))
    return lines, bool(box)
