#!/bin/zsh
# Read-only probe (2026-12-08): which local route gives the TOTAL number of
# messages in Outlook's Inbox on Straylight? Writes only counts, file names
# and table names to ~/files/i447/outlook-probe.txt (synced to Ix); no
# subjects, senders or bodies.
out=~/files/i447/outlook-probe.txt
{
  echo "== $(date) $(hostname -s)"
  echo "== new Outlook?"
  defaults read com.microsoft.Outlook IsRunningNewOutlook 2>&1
  echo "== AppleScript: count messages of inbox"
  osascript -e 'with timeout of 30 seconds
tell application "Microsoft Outlook"
  set r to ""
  try
    set r to r & "inbox total=" & (count messages of inbox) & " unread=" & (unread count of inbox) & linefeed
  on error e
    set r to r & "inbox error: " & e & linefeed
  end try
  try
    repeat with f in (every mail folder whose name is "Inbox")
      set r to r & "folder Inbox total=" & (count messages of f) & " unread=" & (unread count of f) & linefeed
    end repeat
  on error e
    set r to r & "folders error: " & e & linefeed
  end try
  return r
end tell
end timeout' 2>&1
  echo "== local stores"
  base=~/Library/Group\ Containers/UBF8T346G9.Office/Outlook
  ls "$base" 2>&1 | head -20
  find "$base" -maxdepth 5 \( -name '*.sqlite' -o -name '*.db' \) 2>&1 | head -20 | while read -r f; do
    echo "-- $f ($(stat -f %z "$f" 2>/dev/null) bytes)"
  done
  db="$base/Outlook 15 Profiles/Main Profile/Data/Outlook.sqlite"
  if [[ -f "$db" ]]; then
    echo "== Outlook.sqlite"
    /usr/bin/sqlite3 -readonly "file:$db?mode=ro" "select name from sqlite_master where type='table' order by name;" 2>&1 | tr '\n' ' '; echo
    /usr/bin/sqlite3 -readonly "file:$db?mode=ro" "select f.Record_RecordID, f.Folder_Name, count(m.Record_RecordID), sum(case when m.Message_ReadFlag=0 then 1 else 0 end) from Folders f left join Mail m on m.Record_FolderID=f.Record_RecordID where f.Folder_Name like 'Inbox%' group by f.Record_RecordID;" 2>&1
  fi
} > "$out.tmp" 2>&1
mv "$out.tmp" "$out"
cat "$out"
