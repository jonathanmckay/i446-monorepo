---
name: "0t"
description: "Close out a day's time: log sleep, refresh dashboard, mark 0t done, checksum Toggl (a hole over 5m is an error; a task over 150m is a warning JM must override). /0t <date> and /0t --check are read-only. Computes last night's sleep from Toggl, writes to 0₦, refreshes the personal dashboard points cache, and marks 0t complete."
user-invocable: true
---

# Daily Time Review (0t)

Compute sleep, refresh dashboard data, mark 0t done. No donut chart; the personal dashboard (localhost:5558) handles visualization.

## Fast Path

Run the script directly:

```bash
python3 ~/i446-monorepo/tools/0t/0t-fast.py --session [YYYY-MM-DD]
```

Always pass `--session`: it is what makes a checksum miss come back as an error
here. dtd and the Ix cron run without it and stay exit 0.

**Exit codes.** Only 1 means the Fallback.

| Exit | Meaning | Do |
|---|---|---|
| 0 | Done, clean | Report |
| 1 | Real failure | Fallback |
| 2 | Bad date, or an override that didn't save; nothing was done | Show the message, fix the command |
| 3 | A hole over 5m; everything else finished | Run **Suggest fills** (below), then show its table and wait |
| 4 | A task over 150m awaits JM's override; everything else finished | Show the warning and wait for JM: split it, relabel it, or `/0t ok <date>` |

Optional date arg = the day to close out. Default: actual yesterday.

`/0t` is the entry point for finishing a day's time, on any day:

| Command | What it does |
|---|---|
| `/0t` | Full run for yesterday, then the time checksum |
| `/0t --check [YYYY-MM-DD]` | Checksum only, nothing written. Rerun it after filling |
| `/0t YYYY-MM-DD` (older than yesterday) | Same as `--check`: a past date is read-only. Credit that day with `/n 0t <date>` |
| `/0t fill 1,3,5` | Create the suggested entries for numbered gaps (the evidence-based ones from **Suggest fills** when this session made them), then rerun the check |
| `/0t ok YYYY-MM-DD` | Override that day's over-150m warnings. The date is required |

`/0t fill` runs (same spec syntax as `/2n fill`: `2=family time @xk87`, `4=@睡觉`):

```bash
python3 ~/i446-monorepo/tools/2n/2n-coverage.py --state ~/.local/state/jm/0t-gaps.json --fill "<spec>"
```

### Suggest fills (holes, JM 2026-12-06)

Whenever the checksum reports holes (exit 3, or `--check` with holes), run
`/auton156`'s steps 2-3 over them **as suggestions only**: never create a Toggl
entry until JM answers. The checksum's own guess just copies the
neighbour's name; this one comes from what he did.

1. Each hole in `time_checksum.gaps` carries `evidence` (prompts typed here,
   neon writes; `null` plus `evidence_error` if the logs couldn't be read).
   Prompts only cover sessions on this host: a hole with no evidence may be
   time on the other Mac, not idle time.
2. In one batch: Todoist `find-activity` for the day (completed tasks; the
   local completions file only holds today) and calendar `list-events`.
3. Apply `/auton156`'s fill table and entry rules per hole (calendar > completed
   task > prompts/neon writes serve the task they belong to, often the entry
   just before or after > `sleep?` > absorbed by the neighbour).
4. Show one table and stop:

   ```
   | # | Gap | Suggest | Project | From | Checksum guessed |
   |---|---|---|---|---|---|
   | 1 | 20:29–20:41 | log food update neon | hcb | prompts | -1g @g245 |
   ```

   followed by the `/0t ok` line if long tasks are open. When JM answers
   `/0t fill 1` (or "yes"), expand each number to its explicit form,
   `--fill "1=log food update neon @hcb"`, so the run doesn't fall back to the
   stored neighbour guess. A number he overrides (`2=...`) is used verbatim.

`/0t ok <date>` runs the line below, **only when JM's own message asks for it.
Claude never overrides on its own initiative, not even to clear a warning at
the end of a task.** It overrides every open warning for the day, so repeat what
it recorded. A task that later grows warns again.

```bash
python3 ~/i446-monorepo/tools/0t/0t-fast.py --ok-long <YYYY-MM-DD>
```

The script handles everything:
1. Fetches Toggl entries for yesterday + today
2. Computes sleep (睡觉 entries: >=20:00 yesterday + <14:00 today)
3. Writes sleep minutes to 0₦ column D (today's row)
4. **Sleep dock**: -0.25分 per minute still up past 22:00 (capped at 30分/night),
   appended to the hcb column (0分 W) on **yesterday's** row — the day the night
   started, even for post-midnight bedtimes. Bedtime = start of the contiguous
   `fall asleep` → 睡觉 chain (an abandoned earlier attempt doesn't count; if no
   `fall asleep` entry leads into sleep, the first 睡觉 start of the night is
   used). Idempotent via the neon ledger (`src: "0t sleep-dock"`); fails closed
   if the ledger is unreachable — rerun /0t to retry.
5. **Media audit** (informational, never written to Neon): compares passive
   trackers against Toggl media time (hcmc/hcmc2) for yesterday. Sources:
   ActivityWatch on Straylight (desktop, AFK-filtered window titles) and the
   Apple Screen Time cross-device store (phone/iPad; silently skipped when
   unreadable, which it is on Ix since JM never uses its GUI).
   Sources merge per-label by max (not sum) to avoid double counting.
   If `media_audit.flagged` is true (passive exceeds Toggl by >20 min),
   surface the gap and the per-app passive breakdown prominently to the user.
   **Junk-site highlight:** every tracked site (Verge, Techmeme, Reddit,
   YouTube, ...) is junk and belongs in an `hcmc #1` entry, never a credited
   `#-1`. Whenever `media_audit.junk_sites.highlight` is true, put its
   `message` at the TOP of the report, bolded, ahead of sleep.
   **Categories:** `media_audit.categories` splits passive minutes by category
   (`junk`, `economist`, ...; mapping in `LABEL_CATEGORY` in media_audit.py).
   The Economist is its own `economist` category, never junk; report its
   minutes on their own line when non-zero.
6. **Neon ledger streak** (`ledger_streak`, added 2026-10-30): yesterday's
   strict cutover check (does the ledger alone, without Excel, reproduce
   the 0分 row?) from `g245/neon-ledger/strict-streak.json`, written by the
   Ix 04:05 job. JM asked for this daily until he holds a **5-day streak**.
   Always report one line: `Ledger: ✅/❌ yesterday · streak N/5`. On a fail,
   list each `misses` line (they name the cell and the cause: a +N typed into
   Excel, a credit removed by hand, a 0n habit cell typed directly) and turn
   it into the fix: "log it through /did or a 分 log next time". When the
   streak first reaches 5, say the cutover gate is met (plan step 4 in
   `i447/i446/neon-off-excel-plan.md`).
7. Marks 0t done via did-fast.py (0₦ + Todoist + Toggl stop)
7b. **Kid-time columns** (`kid_time`, JM 2026-11-24, `tools/0t/kid_time.py`): fills 0n
   `xk20` / `xk22` / `xk26` / `xk88` from Toggl for yesterday and the two days before,
   so a session backfilled after the fact still reaches its column. An entry counts by
   kid tag on any project (0.5x when the entry is not an xk87 entry: independent time),
   xk88 by project. It only pays for entries no client has logged, never lowers a cell,
   and marks what it counted in `lib/entry_points.py` so janus refuses a second log.
   If `untagged` is non-empty (a math / english / 中文 session with no kid tag), ask JM
   which kid, add that tag to the Toggl entry, then run
   `python3 ~/i446-monorepo/tools/0t/0t-fast.py --kid-time <YYYY-MM-DD>`.
   `--kid-time [date] [--days N] [--dry-run]` runs this step alone.
8. **Time checksum** (`time_checksum`, JM 2026-11-06, `tools/0t/time_checksum.py`):
   a hole over 5m is an error (exit 3). A non-sleep task over 150m is a warning
   (exit 4) that repeats until JM overrides it (back-to-back entries of the same
   task count as one). Holes of 5m or less never count, however many. Reads live
   Toggl. Never written to Neon, never stops 0t being marked done. dtd and cron
   run without `--session`, so a warning only appears through /0t or `--check`.
   `no data` (Toggl returned nothing) and `FAILED:` are unchecked days, not
   misses: exit 0, say so. Overrides live in `g245/0t-overrides-<host>.json`.
9. Saves Excel on Ix, refreshes dashboard points cache

Report the JSON output to the user. Key fields: `sleep_display`, `sleep_write`, `sleep_dock`, `media_audit` (incl. `junk_sites`), `ledger_streak`, `kid_time` (credits written, `untagged` sessions to ask about), `did`, `time_checksum`, `dashboard`.

Note: the dashboard points cache only keeps positive day-values, so on the rare
night where the dock pushes hcb net-negative the dashboard shows a blank for
that day; the Excel cell (and ledger) remain the source of truth.

## Fallback

If the script fails, fall through to the manual steps below.

### Step 1: Get yesterday's Toggl entries

Use `toggl_date` to fetch entries for `yesterday_date` (YYYY-MM-DD format). If a date is provided (e.g. `3/25`), use it as `yesterday_date`. Otherwise default to actual yesterday.

### Step 2: Compute and log last night's sleep

"Last night" = the sleep bridging `yesterday_date` and `today_date` (n+1).

**2a. Get sleep from yesterday's side (pre-midnight):**
- From yesterday's already-fetched entries, filter for project = `睡觉`
- Keep only entries whose start time is **20:00 or later** (avoids naps)
- Sum their durations in minutes

**2b. Get sleep from today's side (post-midnight):**
- Use `toggl_date` to fetch entries for `today_date`
- Filter for project = `睡觉`
- Keep only entries whose start time is **before 14:00** (avoids next night)
- Sum their durations in minutes

**2c. Total sleep = 2a + 2b**

**2d. Write to 0₦ sheet** through the excel-http daemon (journaled; numbers
stay numbers; never raw AppleScript or local osascript):

```bash
python3 - <SLEEP_MINUTES> <<'PY2'
import sys, datetime as dt
sys.path.insert(0, "/Users/mckay/i446-monorepo/lib")
from neon import excel
mins = int(sys.argv[1]); t = dt.date.today()
r = excel.batch_write("0n", [{"col": "D", "value": mins}], date=f"{t.month}/{t.day}", src="0t sleep")
print("OK: wrote %d to D%s" % (mins, r.get("row")) if r.get("ok") else "ERROR: %s" % (r.get("error") or r))
PY2
```

**Note:** The date used for step 2d is always **today** (the actual current date when `/0t` is run), not `yesterday_date`. This is because /0t runs in the morning for yesterday, and last night's sleep is recorded under today.

### Step 3: Mark 0t habit done

Execute the `/did` skill for habit `0t`. Follow the full `/did` flow exactly as if the user had typed `/did 0t`:
- Write `1` to the `0t` column in today's 0₦ row
- Close any active Todoist task labeled `0neon` whose content matches `0t`
- N color (AF) stamps itself: did-fast spawns `allcolors --live` once 0t and 0l are both done

Then refresh the task cache **foreground** so an open dtd drops the 0t card
immediately (the fast path's script does this itself; the fallback must too —
without it the card lingers until the ~3min refresh daemon):

```bash
python3 ~/i446-monorepo/tools/did/did-fast.py --refresh-cache >/dev/null 2>&1
```

### Step 4: Confirm

```
Sleep logged: N min → 0₦ D (睡觉), today's row
0t done ✓
```

## Notes

- Sleep column: 0₦ sheet, column D, header = 睡觉
- All Excel writes go through the excel-http daemon on Ix (`lib/neon/excel.py`). NEVER write locally.
- If Ix is unreachable: the helper exits non-zero. Surface the failure, do NOT silently mark complete.
- If sleep entries are mislabeled (wrong project), the total will be off; fix in Toggl first.
- **Safety net on Ix:** `~/bin/run_0t.sh` (in `i446-monorepo/bin`) runs from launchd `com.jm.run-0t` at 14:00 (plist in `config/launchd/`; `crontab` hangs on a TCC prompt on Ix), and did-fast also spawns it on Ix, via ssh from Straylight, after any same-day 0t close from dtd, janus or the CLI (not before 05:00; 0t-fast's own did call sets `DIDFAST_FROM_0T=1` so it never recurses). It skips only if `tools/0t/0t_done_today.py --with-sleep` finds 0t done (completed-today mirror or the Todoist `0t` due date) AND today's 0n 睡觉 (D) filled (2026-11-30: a bare 0t close left 睡觉 blank). Otherwise it runs `0t-fast.py` and only escalates to headless `claude -p "/0t"` (prompt: `bin/0t-prompt.txt`) if the script fails. Failures append to `~/vault/z_ibx/alerts.jsonl` via `bin/cron-alert.sh`. Logs: `~/.cache/0t/YYYY-MM-DD.log` on Ix. 14:00 is chosen because the sleep window (yesterday >=20:00 + today <14:00) is closed by then.

## Dependencies

- Python 3
- Toggl MCP server configured
- excel-http daemon up on Ix (it writes the Neon book; no Excel since 2026-12-19)
