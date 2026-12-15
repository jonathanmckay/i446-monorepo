#!/bin/zsh
# Install com.jm.imsg-badge-count on Ix (2026-12-15): every 60 s,
# tools/ibx/imsg_badge_count.py reads the Messages unread count off the Dock
# badge (Accessibility, through the tmux server, which holds the grant) and
# writes it for dtd's m:N label on -1ibx and ibx s897.
# Needs: System Settings > Privacy & Security > Accessibility > tmux ON.
# Idempotent: rerun to reinstall.
set -e
label=com.jm.imsg-badge-count
plist=~/Library/LaunchAgents/$label.plist
script=~/i446-monorepo/tools/ibx/imsg_badge_count.py
cat > $plist <<PLIST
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
	<key>StandardErrorPath</key><string>$HOME/Library/Logs/imsg-badge-count.log</string>
	<key>StandardOutPath</key><string>$HOME/Library/Logs/imsg-badge-count.log</string>
</dict>
</plist>
PLIST
launchctl bootout gui/$(id -u)/$label 2>/dev/null || true
launchctl bootstrap gui/$(id -u) $plist
/usr/bin/python3 $script -v
echo "installed $label"
