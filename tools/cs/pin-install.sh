#!/bin/zsh
# One-time install for pinned threads (tools/cs/pin.py), run on ix by JM:
#  1. SessionStart hook: records a pin's session id after /clear so a reboot resumes the right thread
#  2. launchd com.jm.pins: recreates pins a/b at login and every 10 min if killed
set -e
/usr/bin/python3 - <<'PY'
import json
from pathlib import Path
p = Path.home() / '.claude/settings.json'; d = json.loads(p.read_text())
hooks = d['hooks']['SessionStart'][0]['hooks']
cmd = "/usr/bin/python3 ~/i446-monorepo/tools/cs/pin.py hook >/dev/null 2>&1"
if not any(h.get('command') == cmd for h in hooks):
    hooks.append({"type": "command", "command": cmd, "async": True})
    p.write_text(json.dumps(d, indent=2) + "\n"); print("hook added")
else:
    print("hook already present")
PY
plist=~/Library/LaunchAgents/com.jm.pins.plist
cat > $plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.jm.pins</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/python3</string><string>$HOME/i446-monorepo/tools/cs/pin.py</string><string>ensure</string>
  </array>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$HOME/.local/bin</string>
    <key>LANG</key><string>en_US.UTF-8</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>600</integer>
  <key>AbandonProcessGroup</key><true/>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/com.jm.pins.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/com.jm.pins.log</string>
</dict></plist>
EOF
launchctl bootout gui/$(id -u)/com.jm.pins 2>/dev/null || true
launchctl bootstrap gui/$(id -u) $plist && echo "launchd com.jm.pins loaded"
~/.local/bin/pin
