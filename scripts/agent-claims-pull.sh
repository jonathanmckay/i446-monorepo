#!/bin/zsh
# agent-claims-pull.sh — mirror Ix's own claim store into this host's
# remote/ix/, the reverse of agent-claims-push.sh. Run by dtd's watcher on
# every host but Ix, detached, every few seconds.
#
# 2026-11-02: "/1-1n claimed its card but it sits at #20 in dtd" — the session
# ran on Ix and claimed into Ix's store, which Syncthing ignores (.stignore) and
# push never sends anywhere (no-op on Ix; Straylight blocks inbound ssh). So
# Straylight's dtd never saw Ix claims. It pulls them over its outbound ssh;
# load() and dtd.sh already merge remote/*/, so they float to the top here too.
#
# Only Ix's root: its remote/ holds this host's own pushed copy. panes.json is
# skipped (cmux runs here; this host's cs map is the live one) and by-session/
# is per-host hook state no reader needs.
[[ -r "$HOME/.claude/.host-name" && "$(<"$HOME/.claude/.host-name")" == ix ]] && exit 0
D="$HOME/vault/z_ibx/agent-claims"
[[ -d "$D" ]] || exit 0
# One pull at a time: a slow ssh must not stack up behind the 2s cadence. The
# lock lives outside $D: touching $D's mtime would make dtd reload every cycle.
L="${TMPDIR:-/tmp}/agent-claims-pull.lock"
mkdir "$L" 2>/dev/null || {
  zmodload zsh/stat zsh/datetime 2>/dev/null
  (( EPOCHSECONDS - $(zstat +mtime "$L" 2>/dev/null || echo 0) > 30 )) || exit 0
}
trap 'rmdir "$L" 2>/dev/null' EXIT
mkdir -p "$D/remote/ix"
rsync -a --delete --exclude=/remote/ --exclude=/by-session/ --exclude=/panes.json \
  --exclude='*.tmp' --exclude='*.agents' \
  -e "ssh -o BatchMode=yes -o ConnectTimeout=5" \
  "${AGENT_CLAIMS_PULL_SRC:-ix:vault/z_ibx/agent-claims/}" "$D/remote/ix/" >/dev/null 2>&1
# Ix's completed-today mirrors ride the same pull (2026-11-15): a task closed
# on Ix stayed in this host's dtd until Syncthing delivered the mirror (66s
# measured). Lands outside the vault; mark-completed.py's absorb_remote reads
# it and dtd's watcher reloads on its change. -a keeps Ix's mtimes so an
# unchanged file is not re-sent every cycle.
R="${XDG_STATE_HOME:-$HOME/.local/state}/jm/remote-done/ix"
mkdir -p "$R"
rsync -a --delete --timeout=10 --exclude='*.sync-conflict-*' \
  --include='completed-today-*.json' --exclude='*' \
  -e "ssh -o BatchMode=yes -o ConnectTimeout=5" \
  "${COMPLETED_PULL_SRC:-ix:vault/z_ibx/}" "$R/" >/dev/null 2>&1
# Ix's dtd order state rides the same pull (2026-12-05): its started/skipped
# logs and Toggl reading (the phone's starts land there) into this host's
# ~/vault/z_ibx/dtd-shared, where dtd_started and lib/running_timer read every
# host's files and dtd's watcher reloads on their change. Only Ix's own files
# (ix-*): this host's are pushed by dtd-shared-push.sh and must not be
# overwritten by Ix's copy of them. -a keeps Ix's mtimes, so an unchanged file
# is not re-copied and does not trip the watcher.
# Ix's ctrl-v snooze mirror rides the same pull (2026-12-16): /del and /fin run
# in Ix sessions and hide a row by writing it there; Syncthing took a minute or
# more to deliver the file and nothing re-rendered dtd when it landed. It must
# arrive BEFORE the dtd-shared pull below: the writer also drops
# dtd-shared/nudge/ix-*, whose change is what makes dtd's watcher reload.
# Same bytes Syncthing would deliver, so no conflict copy.
rsync -a --timeout=10 --include='dtd-block-snooze-ix-*.json' --exclude='*' \
  -e "ssh -o BatchMode=yes -o ConnectTimeout=5" \
  "${SNOOZE_PULL_SRC:-ix:vault/z_ibx/}" "$HOME/vault/z_ibx/" >/dev/null 2>&1
mkdir -p "$HOME/vault/z_ibx/dtd-shared"
rsync -a --timeout=10 --include='*/' --include='ix-*' --exclude='*' \
  -e "ssh -o BatchMode=yes -o ConnectTimeout=5" \
  "${DTD_SHARED_PULL_SRC:-ix:vault/z_ibx/dtd-shared/}" "$HOME/vault/z_ibx/dtd-shared/" >/dev/null 2>&1
