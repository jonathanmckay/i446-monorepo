#!/bin/bash
# neon-mirror.sh: keep a current, read-only Neon copy on every Mac over Syncthing
# (2026-11-29). Straylight's OneDrive stopped syncing vault-excel on 10-19; this
# bypasses OneDrive: Ix copies its workbook into ~/vault/.neon-mirror/ (gitignored,
# Syncthing-shared), and Straylight's perm-sync stamp reports that copy's mtime
# for vault_health's onedrive-neon check. Publishes only a whole, unchanged-during-
# copy, valid zip. Exit 1 on failure (cron calls cron-alert.sh).
set -uo pipefail
src="$HOME/OneDrive/vault-excel/Neon分v12.2.xlsx"
dir="$HOME/vault/.neon-mirror"
dst="$dir/Neon分v12.2.xlsx"
tmp="$dir/.syncthing.neon-mirror.tmp"
mkdir -p "$dir" || exit 1
m0=$(stat -f %m "$src") || { echo "$(date '+%F %T') cannot stat source"; exit 1; }
[ -f "$dst" ] && [ "$(stat -f %m "$dst")" = "$m0" ] && exit 0
rm -f "$tmp"
cp -p "$src" "$tmp" || { echo "$(date '+%F %T') copy failed"; rm -f "$tmp"; exit 1; }
m1=$(stat -f %m "$src")
if [ "$m0" != "$m1" ]; then echo "$(date '+%F %T') source changed during copy; retry next run"; rm -f "$tmp"; exit 0; fi
/usr/bin/python3 -c 'import sys,zipfile; sys.exit(zipfile.ZipFile(sys.argv[1]).testzip() is not None)' "$tmp" \
  || { echo "$(date '+%F %T') copy is not a valid xlsx"; rm -f "$tmp"; exit 1; }
chmod 444 "$tmp"
mv -f "$tmp" "$dst" || exit 1
echo "$(date '+%F %T') mirrored $(date -r "$m0" '+%F %T')"
