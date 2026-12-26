#!/bin/bash
# run-skill.sh <skill> [args...] — run an unattended Claude skill headless on Ix.
# janus starts this detached when JM types /-1t or /-1l (JM 2026-12-08:
# "running a script with a new window is not going to work. I want it to run
# automatically"). Sibling of bin/run_0t.sh.
#
# /-1l (2026-12-26, JM: "running /-1l in janus opens another terminal window?
# ... it should work headless"; 12-25 to 12-26 it opened a session because it
# asks for points): here it is the /-1t time sweep, then
# tools/neg1l/unpointed.py sweep, which prices every entry that needs no
# answer and reports the rest. No questions. /-1l in a Claude session still asks.
#
#   lock   : one run per skill across janus (both Macs), cc and cron (shlock),
#            so two sweeps can't fill the same blank twice
#   run    : claude -p "/<skill> <args>" with a tool ALLOWLIST, hooks on —
#            never --dangerously-skip-permissions
#   result : one TSV line to vault/z_meta/events/skill-runs.<host>.tsv
#            (epoch, skill+args, ok|fail, summary); janus flashes new lines.
#            A permission denial counts as a failure: -p mode reports
#            is_error=false when a denied call merely went unrun.
#   log    : full JSON in ~/.cache/skill-runs/<date>.log
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
skill="$1"; shift
args="$*"
case "$skill" in
  -1t|-1l|auton156) ;;
  *) echo "run-skill.sh: $skill is not an unattended skill" >&2; exit 2 ;;
esac
MONO="$HOME/i446-monorepo"
LOGDIR="$HOME/.cache/skill-runs"; mkdir -p "$LOGDIR"
LOG="$LOGDIR/$(date +%Y-%m-%d).log"
OUT="$HOME/vault/z_meta/events/skill-runs.$(hostname -s | tr '[:upper:]' '[:lower:]').tsv"
label="/$skill${args:+ $args}"
result() { printf '%s\t%s\t%s\t%s\n' "$(date +%s)" "$label" "$1" "$2" >> "$OUT"; }

# -1t and auton156 both write Toggl fills: share one lock so they can't race.
LOCK="$LOGDIR/toggl-fill.lock"
if ! shlock -f "$LOCK" -p $$; then
  result fail "already running"
  exit 0
fi
trap 'rm -f "$LOCK"' EXIT
cd "$HOME" || exit 1
[ -s "$HOME/.claude/oauth-token" ] && export CLAUDE_CODE_OAUTH_TOKEN="$(cat "$HOME/.claude/oauth-token")"

E="$MONO/tools/auton156/evidence.py"; D="$MONO/tools/did/did-fast.py"
TOOLS="Skill,Read,Grep,Glob,Bash(date*)"
for p in "$E" "~/i446-monorepo/tools/auton156/evidence.py" "$D" "~/i446-monorepo/tools/did/did-fast.py"; do
  TOOLS="$TOOLS,Bash(python3 $p*)"
done
TOOLS="$TOOLS,mcp__toggl_server__toggl_today,mcp__toggl_server__toggl_date"
TOOLS="$TOOLS,mcp__toggl_server__toggl_create_entry,mcp__toggl_server__toggl_batch,mcp__toggl_server__toggl_delete"
TOOLS="$TOOLS,mcp__todoist__user-info,mcp__todoist__find-activity,mcp__google-calendar-mcp__list-events"

echo "=== $(date '+%F %T') $label" >> "$LOG"
# /-1l's model half is the time sweep alone: the prompt is /-1t, the label stays /-1l.
prompt="$label"
[ "$skill" = "-1l" ] && prompt="/-1t${args:+ $args}"
json="$(claude -p "$prompt" --output-format json --max-budget-usd 2 --allowedTools "$TOOLS" 2>>"$LOG")"
rc=$?
printf '%s\n' "$json" >> "$LOG"
summary="$(RC=$rc python3 "$MONO/scripts/run_skill_summary.py" "$prompt" <<<"$json")"
if [ "$skill" = "-1l" ]; then
  if [ "${summary%%	*}" = ok ]; then
    # Pricing: the same calls every time, no model. A day and `dry` pass through.
    sweep_args=(--close-card)
    for a in $args; do
      case "$a" in
        dry) sweep_args+=(--dry) ;;
        *) sweep_args+=(--date "$a") ;;
      esac
    done
    sweep="$(python3 "$MONO/tools/neg1l/unpointed.py" sweep "${sweep_args[@]}" 2>>"$LOG")"
    printf '%s\n' "$sweep" >> "$LOG"
    summary="$(python3 "$MONO/scripts/run_skill_summary.py" --neg1l "$label" "${summary#*	}" <<<"$sweep")"
  else
    summary="fail	${summary#*	}"
    summary="${summary//\/-1t/\/-1l}"
  fi
fi
result "${summary%%	*}" "${summary#*	}"
