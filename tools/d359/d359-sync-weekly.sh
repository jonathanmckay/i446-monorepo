#!/bin/bash
# Daily d359 <-> Apple Contacts sync on Ix (launchd com.jm.d359-contacts-sync,
# config/launchd/), then d359 <-> Google Contacts (d359-google-sync.py, JM's
# personal Gmail, which is the source of truth there; 2026-12-17). --create:
# d359 people missing from Gmail are added under its "d359" label. The Google leg runs whatever the Apple
# leg did: it needs no Contacts (TCC) grant, and a Mac without a tmux server
# must not stop it. Apple goes first so Google sees what Apple filled.
# Daily since 2026-12-10: the Apple leg creates iCloud contacts for d359
# people with a phone, so they reach the iPhone within a day.
# MIN_INTERVAL_DAYS=0 runs every tick; the last-success stamp is kept for
# /1-i446-style staleness checks.

set -u
# Ix only: this script is mirrored to every Mac, and a second Mac running it
# rewrote ~64 profiles' apple_contact_id each morning (see SYNC_HOSTS in
# d359-contacts-sync.py). The Python refuses --apply off Ix as well.
case "$(hostname -s | tr '[:upper:]' '[:lower:]')" in
    ix) ;;
    *) exit 0 ;;
esac
TOOLDIR="$HOME/i446-monorepo/tools/d359"
STATE_DIR="$HOME/.local/state/jm/d359-apple-sync"
LAST_SUCCESS="$STATE_DIR/last-success"
LOG="$STATE_DIR/weekly.log"
MIN_INTERVAL_DAYS=0
MAX_ATTEMPTS=3
RETRY_SLEEP_SECS=60

mkdir -p "$STATE_DIR"
log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" >> "$LOG"; }

if [ -f "$LAST_SUCCESS" ]; then
    last=$(cat "$LAST_SUCCESS")
    now=$(date +%s)
    age_days=$(( (now - last) / 86400 ))
    if [ "$age_days" -lt "$MIN_INTERVAL_DAYS" ]; then
        exit 0
    fi
fi

run_google() {
    log "google: running --apply --create"
    output=$(python3 "$TOOLDIR/d359-google-sync.py" --apply --create 2>&1)
    status=$?
    echo "$output" >> "$LOG"
    if [ "$status" -eq 0 ]; then
        log "google: success"
        date +%s > "$STATE_DIR/google-last-success"
    else
        log "google: failed (exit $status); will retry on next daily tick"
    fi
    return "$status"
}

run_apple() {
    attempt=1
    while [ "$attempt" -le "$MAX_ATTEMPTS" ]; do
        log "attempt $attempt/$MAX_ATTEMPTS: running --apply"
        output=$(python3 "$TOOLDIR/d359-contacts-sync.py" --apply 2>&1)
        status=$?
        if [ "$status" -eq 0 ]; then
            log "success on attempt $attempt"
            echo "$output" >> "$LOG"
            date +%s > "$LAST_SUCCESS"
            return 0
        fi
        log "attempt $attempt failed (exit $status):"
        echo "$output" >> "$LOG"
        attempt=$((attempt + 1))
        [ "$attempt" -le "$MAX_ATTEMPTS" ] && sleep "$RETRY_SLEEP_SECS"
    done
    log "all $MAX_ATTEMPTS attempts failed this cycle; will retry on next daily tick"
    return 1
}

# Contacts (TCC) is granted to the GUI app that started Ix's tmux server, not
# to launchd jobs or sshd (both report 0 = not determined; verified
# 2026-12-10). A command run by the tmux server inherits the grant, so a
# launchd tick without it re-runs this script through `tmux run-shell -b`.
# No tmux server = the Apple leg is logged as failed and retried on the next
# tick; the Google leg still runs.
auth=$("$TOOLDIR/contacts-bridge" check-auth 2>&1)
apple_status=0
if [ "$auth" != "3" ]; then
    if [ "${1:-}" != "--in-tmux" ] && /opt/homebrew/bin/tmux has-session 2>/dev/null; then
        log "check-auth=$auth here; re-running inside the tmux server"
        exec /opt/homebrew/bin/tmux run-shell -b "/bin/bash $0 --in-tmux"
    fi
    log "contacts-bridge check-auth=$auth (3 = authorized); Apple leg not running"
    apple_status=1
else
    run_apple || apple_status=1
fi

run_google
google_status=$?

[ "$apple_status" -eq 0 ] && [ "$google_status" -eq 0 ]
