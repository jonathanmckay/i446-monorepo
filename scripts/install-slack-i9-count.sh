#!/bin/zsh
# Install com.jm.slack-i9-count on Straylight (2026-12-08): every 60 s,
# tools/ibx/slack_local_count.py reads the XBOX Slack unread count from the
# Slack desktop app's local root-state.json and writes it for dtd's si badge.
# Idempotent: rerun to reinstall.
set -e
label=com.jm.slack-i9-count
plist=~/Library/LaunchAgents/$label.plist
script=~/i446-monorepo/tools/ibx/slack_local_count.py
cat > $plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key><string>$label</string>
	<key>ProgramArguments</key>
	<array><string>/usr/bin/python3</string><string>$script</string></array>
	<key>RunAtLoad</key><true/>
	<key>StartInterval</key><integer>60</integer>
	<key>ProcessType</key><string>Background</string>
	<key>StandardErrorPath</key><string>$HOME/Library/Logs/slack-i9-count.log</string>
	<key>StandardOutPath</key><string>$HOME/Library/Logs/slack-i9-count.log</string>
</dict>
</plist>
EOF
launchctl bootout gui/$(id -u)/$label 2>/dev/null || true
launchctl bootstrap gui/$(id -u) $plist
/usr/bin/python3 $script -v
echo "installed $label"
