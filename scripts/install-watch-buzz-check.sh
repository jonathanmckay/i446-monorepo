#!/bin/zsh
# Install com.jm.watch-buzz-check on Ix (2026-12-22): every 20 min,
# tools/watch/buzz_check.py logs whether the Apple Watch's -1n nudge was armed
# for each slot and files a Todoist task when it was not.
# Idempotent: rerun to reinstall.
set -e
label=com.jm.watch-buzz-check
src=~/i446-monorepo/scripts/launchd/$label.plist
plist=~/Library/LaunchAgents/$label.plist
plutil -lint $src
cp $src $plist
launchctl bootout gui/$(id -u)/$label 2>/dev/null || true
launchctl bootstrap gui/$(id -u) $plist
echo "installed $label"
