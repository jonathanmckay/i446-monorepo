#!/bin/zsh
# dtd-shared-push.sh — send THIS host's dtd order state to Ix, where the phone's
# dtd server runs (2026-12-05, "changing the order in one triggers a change in
# the other"). ~/vault/z_ibx/dtd-shared/{started,skipped,toggl}/<host>.* is
# in .stignore (Syncthing ~55 s) and moves like the claim store instead:
# this push, fired by every write (tools/did/dtd_started.py, toggl_api's
# current-cache write), and agent-claims-pull.sh, which dtd's watcher runs
# every few seconds on non-Ix hosts, for Ix's files. Each host writes only its
# own files, so no --delete and no races. No-op on Ix (no inbound ssh to
# Straylight). Always detached by its callers.
[[ -r "$HOME/.claude/.host-name" && "$(<"$HOME/.claude/.host-name")" == ix ]] && exit 0
D="$HOME/vault/z_ibx/dtd-shared"
[[ -d "$D" ]] || exit 0
slug=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import dtd_started; print(dtd_started.host_slug())' \
  "$HOME/i446-monorepo/tools/did" 2>/dev/null)
[[ -n "$slug" ]] || exit 0
exec rsync -a --include='*/' --include="$slug.*" --exclude='*' \
  --rsync-path="mkdir -p vault/z_ibx/dtd-shared && rsync" \
  -e "ssh -o BatchMode=yes -o ConnectTimeout=5" \
  "$D/" "ix:vault/z_ibx/dtd-shared/" >/dev/null 2>&1
