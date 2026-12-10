#!/bin/bash
# Daily d359 <-> Apple Contacts sync on Ix (launchd com.jm.d359-contacts-sync,
# config/launchd/). Daily since 2026-12-10: it now creates iCloud contacts for
# d359 people with a phone, so they reach the iPhone within a day.
# MIN_INTERVAL_DAYS=0 runs every tick; the last-success stamp is kept for
# /1-i446-style staleness checks.

set -u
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

# Contacts (TCC) is granted to the GUI app that started Ix's tmux server, not
# to launchd jobs or sshd (both report 0 = not determined; verified
# 2026-12-10). A command run by the tmux server inherits the grant, so a
# launchd tick without it re-runs this script through `tmux run-shell -b`.
# No tmux server = logged failure, retried on the next tick.
auth=$("$TOOLDIR/contacts-bridge" check-auth 2>&1)
if [ "$auth" != "3" ]; then
    if [ "${1:-}" != "--in-tmux" ] && /opt/homebrew/bin/tmux has-session 2>/dev/null; then
        log "check-auth=$auth here; re-running inside the tmux server"
        exec /opt/homebrew/bin/tmux run-shell -b "/bin/bash $0 --in-tmux"
    fi
    log "contacts-bridge check-auth=$auth (3 = authorized); not running"
    exit 1
fi

attempt=1
while [ "$attempt" -le "$MAX_ATTEMPTS" ]; do
    log "attempt $attempt/$MAX_ATTEMPTS: running --apply"
    output=$(python3 "$TOOLDIR/d359-contacts-sync.py" --apply 2>&1)
    status=$?
    if [ "$status" -eq 0 ]; then
        log "success on attempt $attempt"
        echo "$output" >> "$LOG"
        date +%s > "$LAST_SUCCESS"
        exit 0
    fi
    log "attempt $attempt failed (exit $status):"
    echo "$output" >> "$LOG"
    attempt=$((attempt + 1))
    [ "$attempt" -le "$MAX_ATTEMPTS" ] && sleep "$RETRY_SLEEP_SECS"
done

log "all $MAX_ATTEMPTS attempts failed this cycle; will retry on next daily tick"
exit 1
