#!/bin/bash
# backport-v14.sh: bring JM's saved edits to Neon分v14-export.xlsx back into the
# book (backport.py auto). LaunchAgent com.jm.neon-v14-backport (Ix, every
# 5 min). Same loopback-ssh hop as export-v14.sh: a launchd python on Ix
# cannot read OneDrive. Clean edits apply silently; anything else becomes one
# dtd card per saved version of the file.
set -uo pipefail
exec ssh -o BatchMode=yes -o ConnectTimeout=20 ix \
  '/usr/bin/python3 ~/i446-monorepo/tools/neon-ledger/backport.py auto'
