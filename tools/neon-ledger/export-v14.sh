#!/bin/bash
# export-v14.sh: publish the reader (Neon分v14-export.xlsx, values only, what
# JM opens: export_reader.py), keep a dated copy of it (export_rotate.py: 7
# blocks, 2 days, a 7 and a 30 day one), and keep the book itself safe
# (checkpoint + a dated copy of the seed, which with the ledger DB's nightly
# copy holds every formula now that no formula-carrying xlsx is published).
#
# 2026-12-19: was export_xlsx.py (a formula-carrying copy built on v12.2).
# v12.2 is retired; that script now makes the on-demand edit copy only.
#
# LaunchAgent com.jm.neon-v14-export (Ix; 04:30 and ten past every block
# boundary 06..22) runs this. The export writes OneDrive, which a
# launchd-spawned python on Ix cannot do (no Full Disk Access for the
# com.apple.python3 bundle; see
# tools/personal-dashboard/refresh-points-cache-relay.sh). An ssh-invoked
# command can, so this hops through a loopback ssh. A failed export (its
# read-back gate) leaves the previous export in place and takes no snapshot.
set -uo pipefail
# The seed moves by checkpoint only; fold the journal in every block so
# book.load() stays short, then keep today's copy of it.
ssh -o BatchMode=yes -o ConnectTimeout=20 ix \
  '[ -e ~/.local/share/neon/book-primary ] && /usr/bin/python3 ~/i446-monorepo/tools/neon-ledger/book_check.py checkpoint >/dev/null 2>&1; /usr/bin/python3 ~/i446-monorepo/tools/neon-ledger/export_reader.py seed-backup >/dev/null 2>&1; true'
exec ssh -o BatchMode=yes -o ConnectTimeout=20 ix \
  '/usr/bin/python3 ~/i446-monorepo/tools/neon-ledger/export_reader.py && /usr/bin/python3 ~/i446-monorepo/tools/neon-ledger/export_rotate.py'
