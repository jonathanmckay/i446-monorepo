#!/bin/zsh
# Read-only probe (2026-12-07): can Straylight tell the XBOX Slack's unread
# count apart from m5x2's without reading message content? Writes only
# workspace-level signals (dock badge, sidebar workspace buttons, numeric
# unread/badge fields in Slack's root-state.json) to a synced file Ix reads.
# Lines are filtered to workspace names / unread / mention / badge words so
# channel names and message text never leave this machine.
out=~/files/i447/slack-probe.txt
{
  echo "== $(date) $(hostname -s)"
  echo "== dock badge"
  lsappinfo info -only StatusLabel "Slack" 2>&1

  echo "== accessibility (workspace-level elements only)"
  osascript <<'OSA' 2>&1 || echo "osascript failed or timed out"
with timeout of 90 seconds
tell application "System Events"
  tell process "Slack"
    set out to ""
    repeat with e in (entire contents of front window)
      try
        set d to (description of e as text) & " | " & (name of e as text) & " | " & (help of e as text)
        if (length of d) < 160 then set out to out & (role of e) & " :: " & d & linefeed
      end try
    end repeat
    return out
  end tell
end tell
end timeout
OSA
} 2>&1 | grep -iE '^==|xbox|m5x2|unread|mention|badge|workspace|lsappinfo|StatusLabel|failed|not allowed|error' > "$out.tmp"

{
  echo "== root-state.json numeric unread/badge fields"
  for f in ~/Library/Application\ Support/Slack/storage/root-state.json \
           ~/Library/Containers/com.tinyspeck.slackmacgap/Data/Library/Application\ Support/Slack/storage/root-state.json; do
    [[ -f "$f" ]] || continue
    echo "-- $f"
    /usr/bin/python3 - "$f" <<'PY'
import json, re, sys
d = json.load(open(sys.argv[1]))
pat = re.compile(r'unread|badge|mention|highlight', re.I)
def walk(x, path, team):
    if isinstance(x, dict):
        name = x.get('name') or x.get('team_name') or x.get('domain')
        if isinstance(name, str) and re.search(r'xbox|m5x2', name, re.I):
            team = name
        for k, v in x.items():
            walk(v, path + [str(k)], team)
    elif isinstance(x, list):
        for i, v in enumerate(x[:50]):
            walk(v, path + [str(i)], team)
    elif isinstance(x, (int, float, bool)) and pat.search(path[-1] if path else ''):
        print(f"{team or '?'}  {'.'.join(path)} = {x}")
walk(d, [], None)
import os, time
print("mtime age s:", int(time.time() - os.path.getmtime(sys.argv[1])))
# team id -> short identifying strings (names/domains/urls only)
teams = (d.get('webapp') or {}).get('teams') or {}
idpat = re.compile(r'name|domain|url|enterprise', re.I)
def names(x, path, out):
    if isinstance(x, dict):
        for k, v in x.items():
            if isinstance(v, str) and idpat.search(k) and len(v) < 80:
                out.append(f"{'.'.join(path + [k])}={v}")
            elif isinstance(v, dict) and len(path) < 2:
                names(v, path + [k], out)
for tid, t in teams.items():
    out = []
    names(t, [], out)
    print("team", tid, "|", "; ".join(out[:8]) or "(no name fields)")
for k in ('workspaces', 'teams'):
    v = d.get(k)
    if isinstance(v, dict):
        for tid, t in v.items():
            out = []
            names(t, [], out)
            print(k, tid, "|", "; ".join(out[:8]))
PY
  done
} >> "$out.tmp" 2>&1
mv "$out.tmp" "$out"
echo "wrote $out ($(wc -l < "$out") lines)"
