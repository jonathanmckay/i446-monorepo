---
name: "1s"
description: "Weekly strategic review. Copies the week's 1g goals from the monthly 2g+1g narrative doc, opens the 1s survey form (daily 0s answers surfaced inline), then compares goals vs time vs points. Usage: /1s"
user-invocable: true
---

# Weekly Strategic Review (/1s)

Compare what you planned (1g goals) vs what you spent time on (Toggl) vs what you achieved (0分 points) across all domains. Writes a review to vault, then marks the 1s task done.

**First, open the retrospective** for the reviewed week in Chrome: `http://ix:5558/review?period=week&offset=N` (N = weeks back from the current Sun-Sat week; last week is `offset=1`; the same link sits in the 1s card's description, so dtd shows it as (link)). It lists the week's completed tasks under its goals with 分 and minutes, time vs the week before, balances, slips and the 0s answers.

   How (both machines; Straylight takes no inbound ssh, so never `ssh straylight-refit open`):
   1. **Call it**: `curl -s --max-time 60 "<URL with /review replaced by /api/review>"` and keep the JSON. Its
      `accomplished`, `goals`, `slipped`, `time`, `balances`, `returns` and `words` sections feed the review below: quote the
      top accomplishments and the slips instead of re-deriving them.
   2. **Open it where JM sees it**: if `cat ~/.claude/.host-name` is a straylight host, run
      `open -a "Google Chrome" "<URL>"`. Otherwise (Ix) use Claude in Chrome on JM's own browser:
      load the tools in one ToolSearch (`select:mcp__claude-in-chrome__select_browser,mcp__claude-in-chrome__tabs_create_mcp,mcp__claude-in-chrome__navigate`),
      `select_browser` deviceId `de5944d4-daec-454f-b490-aa837735bf93` (straylight-个; match the id,
      never the "Browser N" number), `tabs_create_mcp`, then `navigate` to the URL. If the extension
      does not answer, print the URL and carry on: the review never waits on the browser.

Neon writes go through the excel-http daemon (`lib/neon/excel.py`); never write a cell with raw AppleScript.

**Where the goals live (since 2026-09):** the week's block in
`~/vault/g245/5e2/YYYY-MM-2g-1g-narrative.md`, the month the review week's
Sunday falls in (so "Sep 27 – Oct 3" is in the September doc). The Neon `1g`
sheet is retired: it still holds week 9.4's goals and an "u" placeholder in
A1. Never read goals or the tldr from it. Ix cron
(`tools/1g/narrative_month.py`, daily 04:20) creates each month's doc, with
its week headings and its `5e2.md` link, the Sunday before the month's first
week.

## Usage

```
/1s [week]
/1s survey [week]
```

- No args → reviews the most recent completed week (last Sun–Sat)
- `last` → same as no args
- `MM/DD` → reviews the week containing that date
- `survey [week]` → **survey-only fast path**: just opens the 1s survey form
  for that week (or the last completed week if omitted). Skips the
  completeness gate, MSFT pull, 1g summary copy, Toggl fetch, points
  aggregation, narrative analysis, and vault write — go straight to Step 0b.
  Use this when you just want to fill out the retrospective questions for a
  week (including backfilling an old one) without running the full analysis.

### Survey-only fast path

If the first argument is literally `survey`, skip directly to **Step 0b**
(launch the survey form) using the remaining argument (if any) as the week
date — do not run Step -1's completeness gate, Step 0-pre's MSFT pull, Step
0a's 1g-tldr copy, or Steps 1–8. The survey form itself is unaffected by any
of that (it only reads/writes the `1分+1s` and `0s897` sheets), so none of it
is needed just to fill out the manual questions for a week.

## Steps

### Step -1: Week-completeness gate (BLOCKING)

Skip this step entirely for the `survey` fast path (see above).

The weekly review may not run on an incomplete week. Check first:

```bash
python3 ~/i446-monorepo/tools/1s/1s-survey.py --check-week [YYYY-MM-DD]
```

Exit 0 = clear, proceed. Exit 3 = blockers: missing daily 0s surveys, days
with 0l unmarked, or days with under 20h of Toggl recording. The gate also
puts each blocker in dtd as a card due today, the way /1hcme does: a missing
0s on D and a blank 0l on D+1 are one card, `0l D+1 (8) [20]` (Enter opens
D's 0s form; completing it marks 0l on its day and credits today), and a
short Toggl day is `Toggl backfill M.D (10) [5]`. Open cards are reused, so
reruns create nothing new. Present the tool's output verbatim (blocker list
plus the cards) and **STOP — do not run any further step**
until the user has backfilled and the check passes. The survey tool enforces
the same gate itself (`--force` is the deliberate escape hatch; use it only
if the user explicitly says to skip backfilling).

### Step 0: Prep — 1g summary, open tabs

Run these prep steps before the analysis.

#### Step 0-pre: MSFT share pull (weekly, must run interactively)

```bash
python3 ~/i446-monorepo/skills/claude-skills/msftshare/msftpull.py
```

Pulls every OneDrive `vault-shared/*.docx`, measures coworker edit volume since
last week, refreshes `.md` sidecars on flipped docs, and flags vault-truth
shadows whose `.docx` has diverged (re-running `/msftshare` on those clobbers
coworker edits). Report: `~/vault/i447/msftshare-pull-report.md`. Echo the
one-line summary; surface any ⚠ clobber flags to the user. This step lives here
(not launchd) deliberately: macOS TCC blocks CloudStorage for launchd-spawned
python3, and /1s already runs weekly in a terminal with full access.

#### Step 0a: Copy the week's 1g goals to 1分+1s

Write a one-line tldr of the review week's goals, built from the narrative
doc's week block, into the `1g summary` column (`D`) of `1分+1s` at the
review week's row (col A M.W label, e.g. `10.1`; see `week_row_label` in
`1s-survey.py`). The narrative doc keeps every week, so this also works for
backfills. If the week block has no goals, leave D alone and say so; never
write a placeholder (regressions 2026-08-02 and 2026-10-11 both wrote the
retired `1g!A1`'s "u" into D).

```bash
python3 - <<'PY'
import importlib.util, json, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path.home() / "i446-monorepo/lib"))
from neon import excel
WEEK_START, LABEL = "YYYY-MM-DD", "M.W"   # review week's Sunday + its M.W label
out = subprocess.run(["python3", str(Path.home() / "i446-monorepo/tools/1g/1g_review.py"), WEEK_START],
                     capture_output=True, text=True, check=True).stdout
goals = json.loads(out)["goals"]
if not goals:
    sys.exit("no goals in the narrative week block; D left as-is")
by = {}
for g in goals:
    by.setdefault(g["domain"], []).append(g["text"].strip())
tldr = " · ".join(f"{d}: {', '.join(t)}" for d, t in by.items())
# The daemon finds the row by the week label in col A; prose goes as mode "text".
resp = excel.batch_write("1分+1s", [{"col": "D", "value": tldr, "mode": "text"}],
                         date=LABEL, src="1s 1g tldr")
if excel.is_queued(resp):
    print(f"D (week {LABEL}) queued <- {tldr}")
elif resp.get("ok"):
    print(f"D{resp.get('row')} <- {tldr}")
else:
    sys.exit(f"1分+1s!D write failed, nothing else attempted: {resp}")
PY
```

A reply where `excel.is_queued(resp)` is true counts as success: the daemon
recorded the write and applies it when Excel is back, so do not rerun it. On
any other failure, stop and report the error; never fall back to AppleScript.

#### Step 0b: Launch the weekly survey form

Open the 1s survey — a full-screen TUI form (same pattern as `/0s`) that asks
the manual questions of the `1分+1s` row (Title for the Week, Biggest Win,
Biggest missed opportunity, Proud/Regret w/others). Rating and
High/Low/Avg are NOT asked: those cells hold live formulas computed from the
week's daily surveys (P pulls `'i9'!B{row}`; W/X/Y aggregate `0s897` ⌈/⌊/x̄)
and must never be written. Above each question the form surfaces the week's
DAILY answers from `0s897` (titles, wins, learnings, proud/regret) so
answering is selecting/condensing rather than composing de novo — typing a
day digit (`3`, or `2,5`) as the whole answer expands to that day's text on
save. Finishing the last field (Tab off it, Escape, or a blank Enter) writes
the answers to the review week's row (col A M.W label), saves, and **marks
the weekly 1s task done** (survey completion IS task completion; `--no-mark`
suppresses that for reruns). The write happens while the full-screen form is
still on screen: the status line switches to `Saving to Neon…` for the
AppleScript round trip, then to an explicit `✓ saved to Neon — N field(s)
written` or `✗ save FAILED` right there in the form (2026-08-16 — previously
the form exited immediately and the confirmation only showed up in the plain
terminal after a multi-second gap, which could read as nothing happening at
all). After the form exits, `main()` reprints the per-write detail (and the
`✓ 1s saved to Neon — ...` summary) to the terminal, then (for interactive
form runs, not `--from-json`) auto-closes its own cmux tab ~1s later via
`cmux close-surface` — no stray pane left sitting at a shell prompt. On
failure the pane is left open instead, so the error and any recovery-file
path stay visible.

It needs its own terminal. Pass the review-week date through only if the user
gave one (`MM/DD` → convert to `YYYY-MM-DD`); no arg reviews the last completed
Sun–Sat week:

```bash
~/i446-monorepo/scripts/open-tui.sh 1s "python3 ~/i446-monorepo/tools/1s/1s-survey.py [date]"
```

It opens a cmux tab, a tmux window on Ix, or a Terminal.app tab, whichever this
session has. Relay its output line. Exit 3 prints the line for the user to run.

Then confirm: daily answers inline, digits pick a day, finishing the last field
autosaves. Do NOT block on the form — continue with Step 1 while the user fills
it.

Non-interactive paths (scripting/tests): `--from-json <file>` writes answers
directly; `--print-script` prints the daemon write plan (JSON) without writing;
`--print-context` dumps the fetched daily answers.

### Step 1: Determine the review week

Calculate the Sun–Sat range for the target week. Default: the most recent Saturday and the Sunday before it.

```python
# Example: if today is Sunday 4/20, review week = 4/13 (Sun) – 4/19 (Sat)
```

Set `week_start` (Sunday) and `week_end` (Saturday) as YYYY-MM-DD strings.

**Backfills work**: the narrative doc keeps every week's goals, so an older
week is reviewed exactly like the current one. Only weeks before 2026-09-06
(first narrative month with weekly 1g goals) have no goals; for those, drop the
goals/target/Δ columns and do a time-vs-points-only comparison.

### Step 2: Pull weekly goals from the narrative doc

```bash
python3 ~/i446-monorepo/tools/1g/1g_review.py <week_start YYYY-MM-DD>
```

Reads the review week's block from `~/vault/g245/5e2/YYYY-MM-2g-1g-narrative.md`
(month of the week's Sunday) and scores each goal. JSON: `goals[]` with
`domain`, `text`, `kind`, `status` (✅ / ⚠️ / ❌ / ❓) and `note`. `<N>分` goals
are scored against that domain's 0分 week total, and "N days good media"
against the 0n media cells. `❓` = manual goals the data can't settle: judge
them from Toggl and the `evidence` tasks, and say "unknown" rather than guess.
✅/❌ marks JM already put in the doc outrank the script. If the doc or the
week block is missing, say so and stop the goals part; never fall back to the
`1g` sheet.

Collect into `{domain: [{goal, target, actual, status, note}]}`.

### Step 3: Pull Toggl time for the week

Use the toggl_server MCP tool `toggl_range` — ONE call for the whole week
(2026-09-02: replaced 7 sequential `toggl_date` calls, which was the single
heaviest contributor to hitting Toggl's hourly API quota in a tight burst):

```
mcp__toggl_server__toggl_range  start_date=<week_start YYYY-MM-DD>  end_date=<week_end YYYY-MM-DD>
```

Returns the same per-day sections `toggl_date` would, one per day, concatenated
in date order — each section starts with `# YYYY-MM-DD`. Parse each day's
section to get entries with project code and duration, same as before. Only
fall back to 7 separate `toggl_date` calls if `toggl_range` errors (e.g. a
range over 31 days, which shouldn't happen for a single week). Aggregate by
domain (project code):

```python
time_by_domain = {
    "i9": 1350,      # minutes
    "m5x2": 492,
    "hcb": 180,
    ...
}
```

Also compute total tracked time and untracked time (24h × 7 - total - sleep).

### Step 4: Pull 0分 points for the week

Read the `0分` sheet for each day in the week range. For each day's row (found by date in Col B, M/D format), read the domain columns:

Column map per `vault/g245/CLAUDE.md` (9 columns were removed 2026-04-28;
old Z–AH references are WRONG):

| Column | Domain |
|--------|--------|
| Q | 0g (goals/planning) |
| R | i9 |
| S | m5x2 |
| T | 个 (g245) |
| U | 媒 (hcmc) |
| V | 思 (hcm) |
| W | hcb |
| X | xk (xk87/xk88) |
| Y | 社 (s897) |

Sum each column across the 7 days to get weekly points per domain.

Read all 7 rows in a single daemon call (read only):

```bash
python3 - <<'PY'
import sys; sys.path.insert(0, "/Users/mckay/i446-monorepo/lib")
from neon import excel, cols
r0 = excel.lookup_row("0分", "M/D")                  # week_start's row; the 7 days are contiguous
if not r0:
    sys.exit("0分 read failed: week_start row not found")
out = excel.read_range("0分", f"B{r0}:Y{r0 + 6}")
if not out.get("ok"):
    sys.exit(f"0分 read failed: {out}")
for row in out["rows"]:                              # date, then Q R S T U V W X Y
    print("|".join([row[0]] + row[-9:]))
PY
```

Values come back as strings (blank = `""`, large reals may read `1.2345E+4`);
parse with `float(v or 0)`. Check that the first and last date are
`week_start` and `week_end`.

Parse into `points_by_domain = {"i9": 245, "m5x2": 180, ...}`.

### Step 4b: Pull 1n+ weekly-habit completion (% of 1n done)

Score how much of this week's named weekly habits (the `1neon` recurring
cards in the `1n+` sheet) actually got done, weighted by each habit's own
point value — a single number for "how much 1n did I get done this week."

**Row layout** (`1n+` sheet, one habit per column, C:AL):
- Row 1 = habit header/name
- Row 2 = expected time (min)
- Row 3 = weekday the card recurs (1=Sun…7=Sat)
- Row 4 = target 分 (the habit's "worth" — use this as the weight)
- Row 5 = expected-points formula: a **plain number** = completionist
  (marking it done once earns full row-4 points); a `base+rate/m` string
  (e.g. `1/m`, `.5/m`, `15+1/m`) = rate-based (points scale with minutes)

**Week row lookup**: unlike `1分+1s`, the M.W label here lives in **column
B**, not A, starting at row 6.

**Reading actual points per column** — the raw cell's meaning depends on
habit type, per `did-fast.py`'s write semantics. Before scoring, grep
`VARIABLE_1N_RATES`, `VARIABLE_1N_BASES`, `THRESHOLD_1N` in
`~/i446-monorepo/tools/did/did-fast.py` — these are live dicts that can
change; don't hardcode stale copies here (verified against that file
2026-08-16: `VARIABLE_1N_RATES={"长冥想":0.5,"长o314":0.5}`,
`VARIABLE_1N_BASES={"一起饭":15,"aos":15}`, `THRESHOLD_1N` keys
`长o314`/`长冥想`).

1. **Completionist** (row 5 is a plain integer): cell blank → 0 points;
   cell non-blank (any value, often just `1`) → full row-4 points. The
   stored number is metadata (usually minutes or a default `1`), not the
   point value.
2. **Threshold rate habits** (habit name is a key in `THRESHOLD_1N`): the
   cell already holds the final computed points (0/blank if under the
   minimum-minutes threshold, else `base + rate×minutes`) — use the cell
   value directly.
3. **Other rate habits** (row 5 has a `/m` formula, name not in
   `THRESHOLD_1N`): the cell holds raw **minutes**, not points. Compute
   `points = base + rate × cell_value`, with `base`/`rate` from
   `VARIABLE_1N_BASES`/`VARIABLE_1N_RATES` (default rate `1.0`, default
   base `0` if the habit isn't in either dict).

**Target (weight)**: use row 4 directly when it's a clean number. If row 4
is itself non-numeric text (some rate columns mirror row 5's formula string
into row 4 instead of a computed number — seen on `一起饭` W33), fall back
to `base + rate × row2` (expected time) as the target.

**Weighted completion %**:
```
1n_actual_total = Σ actual points across all C:AL columns for the week row
1n_target_total = Σ target points across all C:AL columns for the week row
1n_pct = 1n_actual_total / 1n_target_total
```
This is already a weighted average of each habit's own %-done, weighted by
its point value — no separate weighting pass needed once actual/target are
summed per column.

Also collect the **below-target habits** (`target - actual` > 0, biggest
gaps first) and **overperformers** (`actual > target`) — these are more
informative in the report than the raw percentage alone.

### Step 4c: Week-over-week snapshot from the `1分+1s` sheet (Ix)

Pull the review week's row plus the trailing 8 completed weeks from the
weekly summary sheet on Ix, so the week is judged against its own recent
history rather than only against the (often stale) `1g` targets:

```bash
python3 ~/i446-monorepo/tools/1s/1s-weeks.py [YYYY-MM-DD] [--weeks 8]
```

Read-only (goes through `ix-osa.sh`; never writes). It prints a ready-made
markdown block: a per-week table (∑分, 分/d, i9, m7, -2g, hcmc, hcmp, hcb,
s89, xk87, -1₦/d, 0₲/d, -1n, avg rating, title), the trailing mean and Δ%
row, the metrics that moved ≥15% either way, best/worst-in-window flags,
"similar-total" peer weeks (±10% ∑分), and each prior week's own
win/missed text. `--json` gives the raw structure instead.

The domain numbers here are the sheet's own weekly figures (its formulas),
not the Step 4 `0分` daily sums — do not mix the two in one table. Paste the
block verbatim into the review (Step 7) and feed it to the narrative (Step
6). If the target week's survey row is not yet saved (title blank), the
table still renders; the digest just lacks that week's title/win text.

### Step 4d: Cause evidence (points cache + ledger + Toggl store)

```bash
python3 ~/i446-monorepo/tools/1s/1s-causes.py [YYYY-MM-DD] [--weeks 8]
```

Read-only and local (no Excel). It prints the evidence block Step 6b ranks:
domain totals against the trailing mean with the share that came through
ledger credits versus habit formulas, the largest credited items, the
corrections to ignore, the weekday and 2-hour-block profile, 0₲ per day,
zero-hcb days, 分 per hour by domain, the week's average 分 per waking hour,
a per-activity yield table (Toggl time of 20 minutes or more joined to
credits by name), zero-point time (i444, infra, hcmc, no project) and ritual
and planning overhead. `--json` gives the raw structure.

Its domain numbers come from the points cache and the Toggl store, a third
source next to Step 3 (live Toggl) and Step 4 (0分). Use them only inside the
Causes section; the Step 5 table keeps Steps 3 and 4. If the script warns
that the Toggl store is not settled through Saturday, take that day's hours
from Step 3.

### Step 5: Build comparison table

For each domain, compute:
- **Goals set**: count of the domain's goals in the narrative week block
- **分 target**: the domain's `<N>分` goal target from `1g_review.py` (blank if the domain has no 分 goal)
- **分 actual**: weekly points from 0分
- **Toggl hours**: time_by_domain / 60, rounded to 1 decimal
- **Δ**: (actual - target) / target as percentage
- **Efficiency**: 分 per hour (actual points / toggl hours)

Sort by 分 target descending (biggest priorities first).

### Step 6: Generate narrative analysis

Use Claude to analyze the table and raw data. Prompt:

```
You are reviewing Jonathan's weekly performance data. Be direct and specific.

Week: {week_start} to {week_end}

Goals by domain:
{goals_text}

Comparison table:
{table}

Total tracked time: {total_hours}h
Sleep: {sleep_hours}h

Week-over-week (from 1s-weeks.py):
{wow_block}

Analyze:
1. **What worked** (2-3 bullets): domains where points met or exceeded targets, especially with efficient time use
2. **What got crowded out** (2-3 bullets): domains where targets were missed despite having goals. Why? (time went elsewhere, meetings, etc.)
3. **Time-points mismatch** (1-2 bullets): domains where lots of time was spent but few points earned (meetings without outcomes) or vice versa (high leverage work)
4. **Versus recent weeks** (2-3 bullets): using the week-over-week block, name what moved ≥15% against the trailing mean and tie each move to a concrete cause from this week's Toggl/goals. If a similar-total peer week exists, say what that week's own win/missed note suggests about this one.
5. **One priority for next week**: the single highest-leverage adjustment

Keep it under 260 words total. No hedging.
```

### Step 6b: Causes in 分 (required every week)

The narrative says what happened. This section says why, in 分, so JM can
rank what to change. Build it from the Step 4d block plus Steps 2 to 4c. It
is not optional and it is not capped by Step 6's 260 words.

**Lead (two or three sentences).** The week's total, the part of it that
was one-off income, and the total without it. One-off = a credited cluster
that will not recur (an interview loop, a party, a trip, a true-up entry):
sum its items from "Largest credited items", name the domain columns it
landed in, and say when it ends. Correct any claim in Step 6's narrative
that the one-off explains better (2026-11-15: 社 +110% was read as "three
Redmond dinners"; 510 of it was interview prep credited to 社).

**Ranked table.** One row per cause, largest 分 first, five to eight rows:

| Cause | Evidence this week | Est. 分/week | Fix |
|---|---|---|---|

- **Cause**: a mechanism, not a domain ("Redmond trip ran off-protocol",
  "block goal-setting takes 14 min a block", not "hcb was low").
- **Evidence**: the numbers from the evidence block (minutes, 分, days,
  this week against the trailing mean).
- **Est. 分/week**: signed. Lost points are the gap to the trailing mean or
  to target. Freed hours convert at the week's average 分 per waking hour
  (state the rate once above the table); use a domain's own 分/hr only when
  the hours would move to that domain.
- **Fix**: exactly one of *person* (name who), *agent* (name the tool or
  access it would use), *efficiency* (what JM does differently), or *none*
  (the price of a choice already made; say so).

Look for causes in this order, and say "none found" for a class only if you
checked it:

1. **Delegable to an agent**: booking, reservations, logistics, drafting
   block goals, recurring checks against AppFolio, QuickBooks, calendar or
   Todoist, and any ritual in the overhead list whose minutes exceed its 分.
2. **Delegable to a person**: follow-ups and goals that slid for lack of JM's
   hours (deferred three times or more, or a {N} goal scored ❌), with the
   person who could own them.
3. **Time that could be done more effectively**: zero-point time, activities
   at the bottom of the yield table, blocks and weekdays far under their
   trailing mean, zero-hcb days.
4. **Points earned but not credited**: 1n minute habits holding a bare `1`
   or blank against Toggl time that happened (Step 4b), credits with no
   domain, unpointed tasks.

**Patterns already known and not followed.** Three to five bullets, each
naming the rule, its source and what breaking it cost in 分. Sources to
check every week: the Task Value Rule in `~/vault/g245/CLAUDE.md` (value
should exceed time, else delegate or skip); `~/vault/g245/5e0/5e0-travel-protocol.md`
on any week with travel; the prior weeks' "missed" notes in the Step 4c
block; last week's "One priority for next week" in its review file; the
{N} focus bonuses on offer against those earned. When a known pattern WAS
followed and paid, say that too with its 分: it is the evidence the rule
works.

**Order for next week.** At most three items, each with its 分, highest
first, taken from the table.

Rules for this section:

- 分 are integers. Never `$` for 分.
- Hours are solid; 分 per activity are approximate, because time is matched
  to credits by task name. Say so in one closing line, once.
- A 0 in the yield table means no credit under that name, not that the time
  earned nothing. Check "Credited with no Toggl entry of that name" and the
  habit/unattributed column before calling an activity worthless.
- Never propose handing i9 (Microsoft) work to a personal agent or to
  anyone outside Microsoft. Say that i9 was not searched for delegation.
- Do not react to the week with advice that has no 分 attached.
- Do not repeat the Step 6 narrative; a cause listed there gets its number
  here.

### Step 7: Write to vault

Create `~/vault/g245/reviews/YYYY-M.W-1s.md`, where `M.W` is the review
week's label (e.g. `2026-8.2-1s.md` — the 4-4-5 fiscal label,
`lib/neon/weeks.fiscal_week_label`, used everywhere else in this skill and in
`1分+1s`/`1n+`, so 2026-09-27 is `9.5`, not `9.4`; never an ISO week
number — JM doesn't use W-numbering and doesn't want to start):

```markdown
---
title: "Week M.W Strategic Review"
date: {week_end date}
type: review
tags: [g245, 1s, review]
week: {week_start} – {week_end}
source: /1s
---

## Week {M.W} ({week_start_short}–{week_end_short})

### Comparison

| Domain | Goals | 分 Target | 分 Actual | Hours | Δ | 分/hr |
|--------|-------|-----------|-----------|-------|---|-------|
| i9     | 3     | 120       | 85        | 22.5  | -29% | 3.8 |
| ...    |       |           |           |       |      |     |
| **Total** | **N** | **T** | **A** | **H** | **Δ%** | **E** |

**1n Completion:** {1n_pct}% ({1n_actual_total}分 / {1n_target_total}分)

Below-target habits: {habit} ({actual}/{target}), ...
Overperformers: {habit} ({actual}/{target}), ...

{wow_block from Step 4c, verbatim — it already carries its own
"### Week-over-week (M.W vs trailing N)" heading}

### Goals Detail

#### i9
- [x] Ship auth migration (50分) — done
- [ ] Review Q2 roadmap (40分) — 60% done
- [x] 1:1 prep for all directs (30分) — done

#### m5x2
...

### Analysis

{narrative from Step 6}

### Causes in 分

{lead, ranked table, patterns not followed, order for next week from Step 6b}
```

Ensure `~/vault/g245/reviews/` directory exists (create if not).

### Step 7b: Stale memory sweep

Scan all `.md` files in the active memory directory (the project-level memory folder loaded into context). For each file with `last_verified:` in frontmatter, check if it's older than 90 days from today. List any stale memories:

```
## Stale memories (>90 days)

| Memory | Last verified | Age | Action |
|--------|--------------|-----|--------|
| QB MCP auth blocked | 2026-04-26 | 93d | Re-verify or remove |
```

For each stale memory, either:
- **Re-verify**: check if the claim is still true, update `last_verified` to today
- **Remove**: if obsolete, delete the file and remove its line from MEMORY.md

Ask the user which action to take for each stale entry.

### Step 8: Report

Show the comparison table, the 1n Completion % (with below-target/
overperformer habits from Step 4b), the week-over-week Δ line (Step 4c:
what moved ≥15% vs the trailing mean), the narrative, and the full Causes in 分
section (Step 6b) to the user. Do NOT run `/did 1s`
here — the weekly 1s task is marked done by the survey form on `^S` (the
task is not complete until the survey is; user decision 2026-07-21). If the
survey is still open, say so; if it was cancelled, the task stays open until
the user submits it (rerun `1s-survey.py` directly if needed).

## Notes

- The survey's writes go through the excel-http daemon (journaled), with
  ix-osa as the tool's own daemon-down fallback. Reads in this skill use
  `excel.read` / `excel.read_range`, or AppleScript through
  `~/.claude/skills/_lib/ix-osa.sh` (pipe on stdin; read only). The
  helper executes on Ix and hard-fails if Ix is unreachable. NEVER
  call local `osascript` — local writes cause OneDrive merge
  conflicts against the canonical workbook on Ix.
- The only cell you write yourself is Step 0a's `1分+1s!D`, through the
  daemon client. Never pipe a write through `ix-osa.sh`.
- Goals come from the monthly narrative doc (see top); the Neon `1g` sheet is retired and stale. Never read it.
- Use `toggl_range` for the whole week in one call (see Step 3) — not 7 separate `toggl_date` calls.
- 0分 column mapping must match exactly. If columns shift, the review will have wrong data.
- AppleScript calls sequential (no parallel Excel access).
- `1s-causes.py` (Step 4d) reads the neon ledger DB (`~/.local/share/neon/neon.db`, Ix only) after `ledger.catch_up()`, so it must run on Ix; habit-formula points never reach the ledger, which is why its table carries a habit/unattributed column.
- `1s-weeks.py` (Step 4c) imports `week_range`/`week_row_label` from `1s-survey.py` — keep the label logic there, not duplicated.
- The `reviews/` folder uses M.W labels, not ISO week numbers: `YYYY-M.W-1s.md` (e.g. `2026-8.2-1s.md`), matching `1分+1s`/`1n+`'s own week labeling.
