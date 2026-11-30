---
name: "1i9"
description: "Weekly i9 (Microsoft/Xbox) review. Calculates last week's (Sun-Sat) i9 minutes from Toggl and i9 points from 0分, asks 3 reflection questions, writes everything to the Neon 'i9' sheet's row for that week, and completes the '1 i9' weekly habit. Usage: /1i9 [YYYY-MM-DD]"
user-invocable: true
---

# Weekly i9 Review (/1i9)

A lightweight weekly retrospective scoped to the **i9** domain (Microsoft /
Xbox work) — narrower than `/1s`'s cross-domain review. Computes last
week's tracked time and points, asks three reflection questions in-chat
(no separate TUI — this is a 3-field survey, not a multi-page form), writes
the row in the Neon `i9` sheet, and completes the existing `1 i9 (10) [40]`
weekly Todoist habit.

Neon writes go through the excel-http daemon (`lib/neon/excel.py`); never write a cell with raw AppleScript.

## Usage

```
/1i9 [YYYY-MM-DD]
```

- No arg — reviews the most recently completed **Sunday–Saturday** week
  (not Wed-Tue — that's `/1s897`'s convention, not this one).
- `YYYY-MM-DD` — treat that date as "today" for backfilling an older week
  (passed straight through to `week_calc.py`).

## The `i9+m5x2` sheet (`Neon分v12.2.xlsx`)

Pre-populated for the whole year, one row per fiscal week, **never
appended to** — row 3 = fiscal week 1 (`1.1`), incrementing one row per
week. Columns (confirmed against live data 2026-09-15):

| Col | Meaning | Source |
|-----|---------|--------|
| A | M.W fiscal week label (e.g. `9.2`) | already populated — verify, don't write |
| B | Rating vs. expectations: `MS` (missed significantly, below MM; added 2026-11-09) / `MM` (missed) / `MA` (met ambition) / `EE` (exceeded) / `OL` (out: sick or leave, week not rated) | Question 1 |
| C | i9 points that week (`='1分+1s'!G<row-1>`, formula, don't overwrite) | sheet |
| D | What got done last week | Question 2 |
| E | What exceeding expectations looks like this week | Question 3 |
| F | i9 minutes tracked that week (Toggl) | computed |
| G–K | m5x2 columns (rating, review, goals, 分, min) — owned by `/1m5x2` (tab merged 2026-09-27) | leave alone |

Rows 1–2 hold sparse/inconsistent header remnants (only B1=`i9`, B2=`OL` are
non-blank) — don't try to fully reconstruct a header row, just add the `F`
label defensively per Step 5.

The `MM`/`MA`/`EE` rating vocabulary is inferred from ~30 rows of existing
data (never seen elsewhere in the workbook as a documented enum) — if the
user ever corrects this reading, update this table.

## Steps

### Step 1: Resolve the target week and row

```bash
python3 ~/.claude/skills/1i9/week_calc.py [YYYY-MM-DD]
```

Pass the optional date arg through if given. Prints
`week_start<TAB>week_end<TAB>row<TAB>label` (ISO dates, 1-indexed sheet row,
expected M.W label). The label is informational only — **Step 4 must verify
it against the sheet's actual column A value before writing anything**; if
they don't match, stop and report rather than guessing.

### Step 2: Toggl minutes for the week

```
mcp__toggl_server__toggl_range  start_date=<week_start>  end_date=<week_end>
```

One call for the whole week (not 7 separate `toggl_date` calls — same
efficiency note as `/1s` Step 3). Sum the duration of every entry tagged
with project **i9** (id `209635316`) across all 7 days → `weekly_minutes`.

### Step 3: i9 points for the week

Read the `0分` i9 column (R) for each of the 7 dates in the week (rows are
addressed by `M/D`) through the daemon client. Read only:

```bash
python3 - <<'EOF'
import sys; sys.path.insert(0, "/Users/mckay/i446-monorepo/lib")
from neon import excel, cols
from datetime import date, timedelta
start = date.fromisoformat("WEEK_START")          # Step 1's week_start
col = cols.domain_col("0分", "i9")
total = 0.0
for i in range(7):
    d = start + timedelta(days=i)
    r = excel.read("0分", col, date=f"{d.month}/{d.day}")
    if not r.get("ok"):
        sys.exit(f"read failed for {d}: {r}")
    print(f"{d.month}/{d.day}|{r['value']}")
    total += float(r["value"] or 0)
print("weekly_points", round(total))
EOF
```

Sum of the 7 values → `weekly_points`.

### Step 4: Find and verify the target row in the `i9` sheet

```bash
python3 - <<'EOF'
import sys; sys.path.insert(0, "/Users/mckay/i446-monorepo/lib")
from neon import excel, cols
print(excel.read("i9+m5x2", "A", row=ROW_PLACEHOLDER))   # read only
EOF
```

Substitute `ROW_PLACEHOLDER` with Step 1's `row`. Compare the returned
`value` to Step 1's `label` as numbers rounded to 2 places (col A is a
`=A<n>+0.1` chain, so the raw value can carry float noise). **If they don't match, stop** — the fiscal
anchor may have drifted or the sheet was edited; report both values to the
user rather than writing to the wrong row.

**Suggest answers from 1g (before asking).** First read the review week's block in the monthly narrative doc `~/vault/g245/5e2/YYYY-MM-2g-1g-narrative.md` (the month the week's Sunday falls in; the week heading looks like `- **Oct 4 – Oct 10** —`). Its `i9` bullets are JM's own weekly goals, and ✅/❌ marks on them are his verdicts; they outrank the 1g tab. Then also read (read only: `excel.read_range("1g", "D5:G11")` and `excel.read("i9+m5x2", "E", row=<row-1>)`, or AppleScript through `ix-osa.sh`):
- the `1g` tab's i9 goals (rows 5–11: col D goal, E 分, F focus bonus, G % done). The 1g tab is overwritten weekly by `/1g`, so it only reflects the review week when you run this before the next `/1g`; if `1g!A1` is a placeholder or the goals are clearly stale, say so instead of using them;
- the previous week's row in `i9+m5x2`, col E (what you said exceeding/next-week would look like);
- the review week's `/1s` doc (`~/vault/g245/reviews/YYYY-M.W-1s.md`, "Goals Detail"), if it exists.

Then, with each question, offer a drafted answer the user can accept with "ok" or edit:
1. **Rating**: compare the week's actual minutes/points and the goals' % done against last week's stated goal; suggest MS/MM/MA/EE with a one-line reason.
2. **Review (col D)**: one sentence naming which 1g goals got done or moved, plus the biggest Toggl blocks.
3. **Next week (col E)**: carry forward unfinished 1g goals, phrased as concrete outcomes.

### Step 5: Ask the 3 questions

Ask directly in the conversation (this is a 3-field survey, not worth a
dedicated TUI):

1. **Rating vs. expectations** — offer `MS` / `MM` / `MA` / `EE` (missed significantly / missed / met
   ambition / exceeded), plus `OL` for a week that was out (sick, leave;
   JM used it 2026-10-02 for week 9.4); a single-select question fits well here.
2. **What did I get done last week?** — free text.
3. **What does exceeding expectations this week look like?** — free text.

### Step 6: Write to the `i9` sheet

Through the excel-http daemon (journaled in the neon ledger; Neon-off-Excel
step 2c, 2026-10-30), never raw AppleScript. Put the two free-text answers in
files with the Write tool (`/tmp/1i9-done.txt`, `/tmp/1i9-exceed.txt`; newlines
and quotes are kept verbatim), then:

```bash
python3 ~/i446-monorepo/scripts/neon-review-write.py --sheet i9+m5x2 \
  --row <row> --label <label> --src 1i9 \
  B=<RATING> D=@/tmp/1i9-done.txt E=@/tmp/1i9-exceed.txt F=<weekly_minutes>
```

It re-checks that col A of `<row>` is `<label>` and writes nothing if not
(exit 1). `F` is a plain number. Never write column C: it is a formula into
`1分+1s` (fixed 2026-10-05 after earlier runs overwrote rows 39–40 with hand
sums, and rows 17–47 had drifted to `G<row-3>`, two weeks stale). Report the
`0分` col R sum alongside the sheet's C value if they differ. If the daemon is
down the client falls back to a journaled ssh write on its own.

**Queued counts as success.** If the script exits non-zero with
`write failed (queued: …)`, the daemon accepted the cells and will apply them
when Excel is back (`excel.is_queued(resp)` is true): do not rerun it, carry
on with Step 7 and say "queued" in the report. On any other non-zero exit,
surface the error verbatim and stop; never fall back to AppleScript.

### Step 7: Complete the `1 i9` habit

Invoke the existing weekly-habit completion path — do **not** hand-write to
the `1n+` sheet:

```
/did 1 i9
```

Then release the dtd claim the `/1i9` prompt took, so its 😈 spinner stops
(no-op if nothing is claimed):

```bash
python3 ~/i446-monorepo/tools/did/agent_claims.py release >/dev/null 2>&1
```

This closes the recurring `1 i9 (10) [40]` Todoist task (labels
`1neon`,`i9`) and credits the `1n+` sheet's existing column J the normal
way (header-name routing in `did-fast.py`), matching every other `1neon`
habit. `1n+` col J already exists — this skill deliberately does not touch
that sheet's column layout (it's fully packed, C:AL, with no spare column;
see the 2026-09-15 decision not to insert one).

### Step 8: Report

```
i9 week {label} ({week_start}–{week_end})
Minutes: {weekly_minutes}m ({hours}h {mins}m)
Points: {weekly_points}分
Rating: {rating}

Written to i9!row {row} (cols B, D, E, F; C is a formula). 1 i9 habit marked done.
```

## Notes

- The Step 6 write goes through the excel-http daemon
  (`scripts/neon-review-write.py`, `src` `1i9`). `~/.claude/skills/_lib/ix-osa.sh`
  is for reads only; never pipe a write through it. Never call local `osascript`.
- The `i9` sheet is lookup-only — it does not auto-append future weeks the
  way some other sheets do misbehave when appended to; if Step 4's
  verification fails, stop rather than inserting a row.
- Minutes (col F) is a new column added by this skill (2026-09-15) — no
  history before this date.
