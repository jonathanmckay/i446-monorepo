#!/bin/bash
# ibxm5x2-auto — the /ibxm5x2 pass on a timer (launchd com.jm.ibxm5x2-auto,
# every 5 min, 06:00–22:59 only). Set 2026-12-01 (JM: "so I don't have to run
# it manually through the day").
#
# Same three steps as the skill: weekly updates → f695 links + archive, agent
# triage of the whole inbox, badge refresh. No new mail = no claude call (the
# keep cache), so idle runs cost only two Gmail listings. agent_triage holds a
# lock, so an overlap with a manual /ibxm5x2 is a no-op.
#
# Every filing is in ~/.config/ibx/agent_filtered.jsonl; /ibxm5x2 reports the
# day's background filings from there. A failure raises one cron-alert at most
# every 2 hours (no alert storm from a 5-min loop).
set -u
H=$(date +%H)
if [ "$H" -lt 6 ] || [ "$H" -ge 23 ]; then exit 0; fi

cd "$HOME/i446-monorepo/tools/ibx" || exit 1
LOG="$HOME/Library/Logs/ibxm5x2-auto.log"
STAMP="$HOME/.config/ibx/ibxm5x2-auto.alerted"
echo "== $(date '+%Y-%m-%d %H:%M:%S')"

fail=""
# One retry: 3 of ~600 runs in the week to 12-05 died on a Gmail TLS handshake
# timeout and the next run was clean, so a single miss is not worth an alert.
python3 m5x2_weekly_links.py --days 21 --archive || { sleep 20; python3 m5x2_weekly_links.py --days 21 --archive; } || fail="m5x2_weekly_links"
python3 agent_triage.py m5x2 --all || fail="${fail:+$fail, }agent_triage"
# Same filter on JM's personal Gmail (jbm), 2026-12-06: "the same inbox filter
# that's running on m5x2 run on jbm inbox".
python3 agent_triage.py jbm --all || fail="${fail:+$fail, }agent_triage jbm"
# No --if-older: this recount must reflect what triage just archived.
# Output goes to the shared counts log so a dropped channel shows up there.
{ echo "== ibxm5x2-auto $(date '+%Y-%m-%d %H:%M:%S')"; python3 ibx0.py --counts; } >>"$HOME/Library/Logs/ibx-counts.log" 2>&1 || fail="${fail:+$fail, }ibx0 --counts"

if [ -n "$fail" ]; then
  if [ ! -f "$STAMP" ] || [ -n "$(find "$STAMP" -mmin +120)" ]; then
    "$HOME/bin/cron-alert.sh" ibxm5x2-auto step_failed "failed: $fail" "$LOG"
    touch "$STAMP"
  fi
  exit 1
fi
rm -f "$STAMP"
