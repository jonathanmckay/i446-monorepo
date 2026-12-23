#!/bin/zsh
# disk-survey.sh — read-only disk usage survey of the machine it runs on.
# Writes scripts/disk-survey-<host>.log (git-ignored via *.log, Syncthing-mirrored)
# so a Claude session on another Mac can read the result. Deletes nothing.
# 2026-12-22: Straylight has Remote Login off, so Ix cannot survey it over SSH.
set +e
host="$(hostname -s)"
out="${0:A:h}/disk-survey-$host.log"
{
  print -r -- "# disk survey: $host $(date '+%Y-%m-%d %H:%M')"
  df -h /System/Volumes/Data | tail -1
  print -r -- "## home, top level"
  du -sh ~/*(N) ~/.[^.]*(N) 2>/dev/null | sort -rh | head -25
  print -r -- "## ~/Library, top level"
  du -sh ~/Library/*(N) 2>/dev/null | sort -rh | head -15
  print -r -- "## usual suspects"
  du -sh ~/.Trash ~/Library/Caches/*(N) ~/Library/Developer/Xcode/*(N) \
    ~/Library/Developer/CoreSimulator ~/.cache/*(N) ~/.claude/*(N) \
    ~/Library/Application\ Support/*(N) ~/Library/Containers/*(N) \
    ~/Library/Group\ Containers/*(N) ~/Library/CloudStorage/*(N) \
    ~/Library/Messages 2>/dev/null | sort -rh | head -40
  print -r -- "## /Applications"
  du -sh /Applications/*(N) 2>/dev/null | sort -rh | head -15
  print -r -- "## local snapshots"
  tmutil listlocalsnapshots / 2>/dev/null | wc -l
  print -r -- "## simulators"
  xcrun simctl list devices unavailable 2>/dev/null | head -20
  print -r -- "# done"
} > "$out" 2>&1
print -r -- "wrote $out"
