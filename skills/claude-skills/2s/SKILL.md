---
name: "2s"
description: "Monthly strategic review (the 5^2 s card): /1s at month scale over JM's month, the 4 Sun-Sat weeks of a 4-4-5 label-month (5 in months 3/6/9/12), weighted toward delegation and scaling. Opens the monthly qual survey (tools/2s/2s-qual.py, answers journal, shown at ix:5558/2s), scores the month's goals, rolls up the weekly 1s reviews, ranks causes in 分, classifies recurring work as own / agent / person / system / stop, writes g245/reviews/YYYY-MM-2s.md, then pastes the month's Neon sums into the 计分卡 scorecard. Usage: /2s [M | YYYY-MM] | /2s paste [month] [--dry-run]"
user-invocable: true
---

# Monthly Strategic Review (/2s)

`/1s` asks what the week did. `/2s` asks what the month says about how the
work is built: which work keeps coming back, who or what else could carry it,
and what would raise output without raising JM's hours.

**First, open the retrospective** for the reviewed month in Chrome: `http://ix:5558/review?period=jmmonth&offset=1` (`jmmonth` = the 4-4-5 label-month from lib/neon/weeks; offset 1 = the last complete one, N = N back; plain `month` is calendar months, not JM's). The same link sits in the 5^2 s card's description, so dtd shows it as (link).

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

```
/2s                 # the last completed month (today, 2026-12-06: 2026-11)
/2s 11 | 2026-11    # a named label-month
/2s paste [month]   # the scorecard paste alone (old /2s), see "Paste step"
```

**The month is JM's, not the calendar's** (JM 2026-12-06): the Sun-Sat weeks
of one label-month on the 4-4-5 ladder in `lib/neon/weeks.py`, the same weeks
/3s, the 1n+ sheet and the `1分+1s` M.1 aggregates use. Four weeks, five in
label-months 3, 6, 9 and 12. 2026-11 = Sun 11-01 to Sat 11-28; 11-29 opens
12.1. A month is reviewable once its last Saturday has passed
(`weeks.last_complete_label_month`). Always pass the resolved `YYYY-MM` to the
tools below, never a bare month.

## Steps

### 1. Evidence

```bash
python3 ~/i446-monorepo/tools/2s/2s-month.py [M | YYYY-MM] [--trailing 3] [--json]
```

Read-only, local (points cache, neon ledger, Toggl store; it reuses
`tools/1s/1s-causes.py`). It prints: the week-by-week shape; domain 分 per
week against the trailing three label-months (per week, so 5-week months
compare fairly); ledger vs habit split; largest credited items and
corrections; 分/hr by domain and activity; zero-point time; ritual overhead;
and **recurring work**, the same named work in 3+ of the month's weeks with
its minutes per week now and before. Pass its stderr notes on (unsettled
Toggl store, partial month).

### 1b. Survey (the qual, off Excel since 2026-12-06)

Open the month's survey for JM, then carry on with Step 2 while he fills it:

```bash
~/i446-monorepo/scripts/open-tui.sh 2s "python3 ~/i446-monorepo/tools/2s/2s-qual.py YYYY-MM"
```

A full-screen form, prefilled with whatever is already saved (the Excel
import, or an earlier pass), so it doubles as the editor. ^S saves only the
fields that changed. Before Step 7, read the answers back with
`2s-qual.py --show YYYY-MM` and quote his title, highlight, lowlight and one
thing to change at the top of the review; if they are still blank, say so and
write the review without them.

Where it lives: answers are journal lines in `~/vault/g245/answers/<host>-<YYYY>.jsonl`
(`lib/answers.py`: one file per writing host, newest answer per question
wins, history kept), indexed into `~/.local/share/neon/answers.db` on Ix
by the dashboard, and rendered at **http://ix:5558/2s** (every month, every
question, 分/d per label-month, a filter box). The `18-24 2s qual` sheet in
计分卡 was imported once (2018-01 → 2026-12, 1,087 answers, parity checked
cell for cell) and is retired: never write it again. Retired questions stay
in `answers.QUESTIONS` with `active=False`, so old answers keep a label.

**Pictures.** The month's picture is the `pic` question: drag the file into
the form's field and save. It is copied to `~/vault/z_asts/g245--2s--<period>-pic-<sha8>.<ext>`
(content-hashed, so a replaced picture never rewrites a file an older
journal line points at; photos over 1MB become 2400px JPEG q90, charts stay
PNG) and the journal stores that vault path. `/2s` shows it per month, with
the old pasted charts (Toggl donuts, 分 donut, daily bars, m5c7 org chart)
as thumbnails in one "charts" column. All 215 in-cell images of both 2s
sheets came over on 2026-12-06 (`2s-qual.py --backfill-images`, via
`lib/xlsx_images.py`; 203 month slots, the 12 the two sheets shared taken
once, qual sheet first; 97MB). Full-resolution originals stay in the xlsx.

### 2. Goals

The goals are in `~/vault/g245/5e2/YYYY-MM-2g-1g-narrative.md`. That doc files
a week under the calendar month its Sunday falls in, so its last block can
belong to the next label-month (the Nov doc's `Nov 29 – Dec 5` is 12.1). Use
only the blocks for this month's weeks, plus the doc's **Themes** (the month's
2g goals). Per week, `python3 ~/i446-monorepo/tools/1g/1g_review.py <Sunday>`
scores the weekly goals; JM's own ✅/❌ marks outrank it. Score each theme
✅ / ⚠️ / ❌ from the weeks' verdicts and Step 1, one line of evidence each.

### 3. The weekly reviews, rolled up

Read `~/vault/g245/reviews/YYYY-M.W-1s.md` for each week (label `M.1`...`M.4`
or `M.5`, the fiscal label; missing ones: say so). From each take its Causes
in 分 table and its "Order for next week". Then:

- **Recurring causes**: a cause in 2+ weekly reviews is structural, not bad
  luck. Sum its 分 across the weeks it appeared.
- **Orders kept**: was each week's order done the next week? A fix ordered
  twice and not done is the month's first finding.

### 4. Tasks that slid

Todoist `find-activity` (`objectType` task, `initiatorId` from `user-info`,
the month's range) for tasks deferred three times or more, and goals scored ❌
that no one but JM was positioned to do. These feed Step 5's *person* and
*stop* rows.

### 5. Delegation and scaling (the heart of /2s)

State the month's 分 per waking hour once (Step 1). Then one table, largest
分/month first, eight to twelve rows, drawn from Step 1's recurring work and
overhead, Step 3's recurring causes and Step 4's slid tasks:

| Work | Hours/month | 分/month now | Move | Who / what | 分/month freed or added |
|---|---|---|---|---|---|

**Move** is exactly one of:

- **own**: only JM can do it (a decision, a relationship, his kids' time,
  his own body). Say why in five words. Most xk, hcb and the m5x2 capital
  decisions land here, and that is a fine answer.
- **agent**: a Claude skill, cron or script could do it. Name the existing
  skill or the one to build, and the access it needs (AppFolio, QuickBooks,
  Todoist, calendar, Toggl, Neon).
- **person**: someone else should own it. Name who. m5x2: the team whose
  weekly updates sit under `## m5x2 weekly updates` in
  `~/vault/h335/f693/1-f695-weekly-updates.md` (people docs in
  `~/vault/d359/`). i9: his directs in the same doc's i9 section, never
  anyone outside Microsoft. xk87: the household help JM already uses.
- **system**: a rule or process that makes the work smaller or let it run
  itself (a turn-to-list same-day rule, a standing order, a template).
- **stop**: it earns nothing and nobody needs it.

Freed hours convert at the month's 分 per waking hour unless the hours would
move to a named domain, then at that domain's 分/hr. A 0 分 in Step 1 means
nothing was credited under that name (a habit formula may carry it), so
never call work worthless on that alone.

Then **Scaling**: for each of the three domains with the most hours, one line
on what would double its output without doubling JM's hours (a hire, a
system, a skill, dropping a low-yield activity), with an honest 分 estimate
or "not estimable" and why. Compare against last month's review if it
exists: what was moved to agent/person last month, and did those hours
actually leave JM's Toggl (Step 1's recurring work, trailing column)? Work
"delegated" that is still on his clock is the month's second finding.

Rules:
- 分 are integers, never `$`. Hours are solid; 分 per activity is approximate
  (joined by name). Say so once.
- i9 (Microsoft) work is never handed to a personal agent or anyone outside
  Microsoft: its moves are *person* (a direct), *system* or *stop* only.
- No advice without a 分 figure attached.

### 6. Causes in 分 and the month's narrative

`/1s` Step 6b's rules at month scale: a lead (the month's total, the one-off
income in it and the total without it; Step 1's largest credited items), then
a ranked cause table of five to eight rows (`Cause | Evidence | Est. 分/month
| Fix`), then **Order for next month**: at most three items, each with its
分, highest first, at least one of them a delegation or scaling move from
Step 5. Narrative before it, under 250 words: what worked, what got crowded
out, versus the trailing months, the one change that matters most.

### 7. Write

`~/vault/g245/reviews/YYYY-MM-2s.md` (the label-month, e.g. `2026-11-2s.md`):

```markdown
---
title: "Month YYYY-MM Strategic Review"
date: {last Saturday of the month}
type: review
tags: [g245, 2s, review]
month: {first Sunday} – {last Saturday} ({N} weeks)
source: /2s
---

## Goals
## Shape of the month
{Step 1 by-week and domain tables, verbatim}
## Weekly reviews rolled up
## Delegation and scaling
## Causes in 分
## Order for next month
```

Link it from the month's section of the narrative doc with one line under
Themes: `- 2s review: [[YYYY-MM-2s]]`.

### 8. Paste step

```bash
python3 ~/i446-monorepo/tools/2s/2s-fast.py YYYY-MM
```

Echo its one line. A failure here doesn't undo the review; report it.

### 9. Report

The goals scores, the delegation and scaling table, the cause table and the
order for next month, then the paste line. Don't complete the card: JM closes
`5^2 s` in dtd.

## Paste step (/2s paste)

Copy one month's aggregate sums from Neon into the 计分卡 scorecard. Run the
helper with the args verbatim and echo its one-line output:

```bash
python3 ~/i446-monorepo/tools/2s/2s-fast.py [month] [--year YYYY] [--dry-run]
```

`[month]` accepts `4`, `april`, `apr`, or `2026-04`, as a 4-4-5 label-month;
omitted → the last completed label-month (`weeks.last_complete_label_month`;
was the previous calendar month until 2026-12-06, which pasted October on
11-29 and an unfinished 9.5 on 10-01). `--dry-run` prints the resolved rows +
values without writing.

### What the paste does

- **Source:** the Neon book on **Ix** (excel-http daemon; no Excel since 2026-12-19), sheet `1分+1s`.
  The month's aggregates live on its **first-week row** (col A == `M.1`, e.g.
  April = 4.1 = row 15). Read live via ix-osa so formula values are current,
  not save-cache stale.
- **Target:** `计分卡  2s, 3s.xlsx` in `~/OneDrive/vault-excel/`, open in Excel
  on **Ix** like the source (moved out of Dropbox `Eclipse SSD` on 2026-10-27,
  so it follows the same write-on-Ix rule as every OneDrive workbook).
  Sheet `18-26 2s`; row looked up by col A == year, col B == month, never
  hardcoded (April 2026 → row 101). Opens the workbook on Ix if closed;
  saves after writing.
- **Mapping** (header-verified 2026-07-05): `AQ:BA` → `C:N` **skipping I**
  (deprecated 5^1₦ stays empty), and `BC` (分/d) → `Y`. Values pasted as
  literals; re-runs are idempotent refreshes.

| src | AQ | AR | AS | AT | AU | AV | AW | AX | AY | AZ | BA | BC |
|-----|----|----|----|----|----|----|----|----|----|----|----|----|
| dst | C  | D  | E  | F  | G  | H  | J  | K  | L  | M  | N  | Y  |

### Paste failure modes

- `no M.1 row` — 1分+1s has no week-1 row for that month yet.
- `month not aggregated yet` — the M.1 row exists but AQ:BC are all empty.
- Write error — 计分卡 not open on Ix and the path moved; check
  `~/OneDrive/vault-excel/计分卡  2s, 3s.xlsx` on Ix. The old Dropbox copy is
  stale; never write to it.
- Ix unreachable — the source read fails loudly (never falls back to the stale
  on-disk copy).

### Paste notes

- **Current-year only.** `1分+1s` holds the current tracking year (col A has no
  year). A bare month that hasn't started yet means last year's (so `12` in
  January is last December, 2026-12-06); still confirm the source row is
  really that month on a January run.
- **Scope.** Quantitative row only. The qualitative half moved off Excel
  (Step 1b); the 2s Meta reflection stays manual in
  `≥1 ₦ Neon 长期霓虹系统 (Rituals).md`. The quarterly tab (`16-26 3s` in
  `scorecard.xlsx`) is filled by `/3s`.
- **Predecessor retired.** `copy2s.py` (2026-07-03, formerly in this folder)
  targeted the STALE OneDrive `scorecard.xlsx` (`18-25 2s` tab) and lacked the
  `BC→Y` paste — do not resurrect it.
- When the tab rolls over (`18-27 2s`…), update `SHEET_2S` in `2s-fast.py`.
