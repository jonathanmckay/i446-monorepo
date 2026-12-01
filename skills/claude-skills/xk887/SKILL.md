---
name: "xk887"
description: "Weekly family/marriage review, similar to /0s. Opens a full-screen paginated form (one page per person) covering the xk88 (marriage/social), xk20 (Theo), xk22 (Ren), and xk26 (Rori) tabs of xk887.xlsx; each page is written to the review week's row as it is submitted. Usage: /xk887 [M.W or YYYY-MM-DD]"
user-invocable: true
---

# Weekly Family Review (/xk887)

A full-screen TUI form for the weekly xk887 review — same interaction
pattern as `/0s`, but weekly instead of daily and spanning **four sheets**,
one page per person: `xk88` (marriage/social), `xk20` (Theo), `xk22` (Ren),
`xk26` (Rori), all in `xk887.xlsx`. Each page is **written to Excel the
moment it's submitted** (Enter/Tab past the last field, or `^S`), so a
cancel or crash on a later page never loses earlier pages. Rows target the
**review week** (default: the last completed Sun–Sat week, same convention
as `/1s`). Fields sit on adjacent lines with no blank rows; multiline boxes
grow with content instead of reserving empty height.

## Step 0: Pull school attendance first

Before opening the form, run `/attendance` (Veracross tardies, absences and
early dismissals for Theo and Ren → `cais-attendance.md` + the weekly table in
independence-agency-enterprise's Morning Routine). Use last week's row when
answering the Theo/Ren pages. If Chrome or Veracross isn't available, /attendance
prints one `attendance: skipped (...)` line; pass it through and open the form.
No setup instructions for JM; attendance is best-effort.

## Late rate after the survey (2026-12-01)

When every page is submitted, the form holds one last screen (any key closes
it) with Theo's and Ren's late rate for the review week, that week's month
and the school year: tardy days / days attended, school days = weekdays minus
the CAIS public calendar's "No School" days (`veracross_attendance.py rates
[--week YYYY-MM-DD]`; calendar cached in `~/.cache/cais-calendar.ics`). The
same lines head the attendance block in independence-agency-enterprise.

## Field → sheet/column map

Rows are keyed by col A's **M.W label** (Sunday-anchored: `M` = the
Sunday's month, `W` = which Sunday of that month it is — e.g. Sun 7/19 →
`7.3`). This is the same convention `1分+1s` uses.

### xk88 · Marriage / Social

| Field | Col | Field | Col |
|-------|-----|-------|-----|
| Good | B | Upcoming | G |
| Regrettable | C | Did / Notes | H |
| Focus | D | What did I do that was kind | J |
| Notes | E | Best husband this week? | K |

### xk20 (Theo) / xk22 (Ren) — same columns, different framing text

| Field | Col |
|-------|-----|
| He/She is | B |
| New / Curriculum | C |
| Concerned/Opp | D |
| Well | E |
| Better | F |
| Notes | G |
| Goals | H |
| Chores (unprompted / reminded / skipped) | I |

Chores (added 2026-11-24) is the weekly check on [[milestones-and-responsibilities]]: one short line per kid, e.g. `table 5/7 unprompted, shoes reminded`. Theo and Ren only.

### xk26 (Rori) — same as above, plus:

| Field | Col |
|-------|-----|
| Age (weeks), numeric | B |
| New / Concerned / Well / Better / Notes / Goals | C–H |

All fields are free text except xk26's **Age (weeks)**, which is numeric.
Empty fields are skipped on write, so blanks never clobber existing cells —
**except** Age: if left blank on a newly-appended week row, it
auto-continues from the previous week's age + 1 (matching the sheet's own
established convention of `=prev+1` formulas that harden into literals).

## Row lookup vs. append (important difference from `/1s`)

`1分+1s` pre-populates future weeks in advance, so `/1s` only ever looks a
row up. **These four sheets do not** — col A is a formula chain
(`=prev+0.1`, rolling to `=prev+1` at month-end) that hardens into a
literal once a row is filled, and the row after the last one is genuinely
blank. So the tool:

1. Scans col A (via **string value**, not `value` — the formula chain has
   float-precision display artifacts like `6.199999999999999` for `6.2`,
   same lesson `0s.py` already learned for its date column) for the review
   week's label, independently per sheet.
2. If found, writes into that row.
3. If not found, **appends a new row** right after the sheet's last
   populated row, writing the M.W label as a literal.

Each of the four sheets is resolved independently, so it's fine if one
sheet is a week ahead/behind another.

## Launch

The form is a full-screen prompt_toolkit TUI, so it needs its own terminal
(pass the optional week arg through if given: an `M.W` label like `7.4` or any
ISO date in the week):

```bash
~/i446-monorepo/scripts/open-tui.sh xk887 "python3 ~/i446-monorepo/tools/xk887/xk887-survey.py [M.W|YYYY-MM-DD]"
```

It opens a cmux tab, a tmux window on Ix, or a Terminal.app tab, whichever this
session has. Relay its output line. Exit 3 prints the line for the user to run.

Then confirm: fill the form, ^S to save.

## Keys (inside the form)

- **Tab / Enter** — next field; on a page's **last** field, saves the page
  (writes that sheet to Excel on Ix) and advances to the next person
- **Shift-Tab** — previous field; on a page's **first** field, back one page
  (nothing written; re-submitting an already-written page is safe — blanks
  never clobber)
- **^→ / ^PageDown** — save the current page (same as Tab/Enter on the last
  field) and jump to the next page, from **any** field, not just the last
- **^← / ^PageUp** — back one page, from **any** field, not just the first
  (nothing written)
- **^S** — save the current page now (validates Age is numeric) and advance
- **^Q / ^C** — cancel; pages already submitted stay written

## Notes

- The writer routes through `~/.claude/skills/_lib/ix-osa.sh` (Excel is
  open on Ix). Never writes a local copy.
- Finishing the survey (every page submitted) closes the week's `1 xk88`
  and `1 xk87` cards IF they are on dtd's list (in the 1neon task cache and
  due today or earlier), via the same `run.py` path dtd's done action uses,
  queued behind the Neon writes (user request 2026-09-29). `1 xk87 wknd`
  and cards already advanced to next week are untouched. `--no-mark`
  skips this for reruns.
- Saving the **xk88 page** closes `1 xk88` by itself, without waiting for
  the kid pages (user request 2026-11-24), once the page's Excel write has
  landed. So Esc or a cancel after page 1 leaves `1 xk88` closed and
  `1 xk87` open. A blank xk88 page closes nothing, a failed write closes
  nothing, and `--no-mark` still closes nothing. `1 xk87` keeps the
  every-page rule above.
- From dtd the form runs with `--detach` (2026-11-17): nothing is written by
  the form itself. One detached saver starts at the first submitted page,
  writes each page as it is submitted, closes the cards when the form
  finishes, and reports each step in dtd's status line (`⏳ … saving xk20
  (2 of 4)`, then `✓ xk887 week 11.2 saved (…) · closed …` or `✗ … FAILED
  <sheet>, answers in <path>`). The form returns to dtd the moment it ends.
  Log: `~/.cache/xk887-survey.log`. Launched from this skill (own tab, no
  dtd status line) it keeps the wait-and-report behaviour above.
- Non-interactive paths (scripting/tests): `xk887-survey.py --from-json
  <file>` writes answers from JSON; `--print-script --from-json <file>`
  prints the AppleScript without writing.
- `xk887.xlsx` (same file `/3xk87` writes to, on its `3轩轩`/`3琪琪`/`3熙熙`
  sheets — this skill only touches `xk88`/`xk20`/`xk22`/`xk26`) is opened on
  Ix automatically if it isn't already (2026-08-04 — it isn't kept open like
  `Neon分v12.2.xlsx`, and drifts closed between infrequent runs; a bare
  `workbook "xk887.xlsx"` reference used to throw uncaught and crash the
  whole form the instant a page was submitted, silently losing whatever was
  typed). If a write still fails for any other reason, the page's answers
  are dumped to `~/.cache/xk887-recovery/` and reported with a plain error
  instead of crashing — replay with `--from-json <path>`.
