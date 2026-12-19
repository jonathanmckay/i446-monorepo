---
name: "0s"
description: "Daily social/reflection review (accrual: reviews yesterday). Opens a full-screen form (all questions at once) to fill title, gratitude, wins, scores, etc., then writes each answer to the reviewed day's row in the Neon 0s897 tab (yesterday by default; motivation to the next day). Usage: /0s [YYYY-MM-DD]"
user-invocable: true
---

# Daily Social Review (/0s)

A full-screen TUI form for the daily 0s review. All questions are on screen at
once so you fill them one after the next; on submit (`^S`) each answer is written
to the matching column of the **reviewed day's** row in the Neon `0s897` tab. 0s
is **accrual/retrospective** — you fill it the next day about the day before — so
by default it reviews **yesterday** and the main fields land in **yesterday's**
row. The forward-looking **motivation** field is written to the following day's
row (**today**, by default; col D).

## Field → column map (0s897, one row per day, date in col B as M/D/YY)

| Field | Col | Field | Col |
|-------|-----|-------|-----|
| Title of the Day | E | ⌈ ceiling | P |
| Who did I notice | F | ⌊ floor | Q |
| Gratitude of the moment | G | x̄ mean | R |
| Biggest win today | H | Proud of (others) | S |
| Learning for tomorrow | I | Learnings (others) | T |
| 霓虹 (num) | K | ⌈ ceiling (others) | V |
| 帮助 (num) | L | ⌊ floor (others) | W |
| 身体 (num) | M | Motivation → **following day** (today) row | D |
| Body Notes | N | NVC · do better | AC |

**caf / out check (2026-12-06):** if the reviewed day's hcbi `caf` or `out`
(AI) cell is blank, the form adds a field for it just before "Points
checked?"; an answer is written with `tools/ate/caf.py` / `out.py` for that
day. Filled readings are not asked again.

`霓虹 / 帮助 / 身体` and the `⌈ / ⌊ / x̄` fields are numbers, entered manually
(no auto-computation). Empty fields are skipped on write, so blanks never
overwrite existing cells.

**NVC 分** is not a 0s897 column either: a positive number runs
`did-fast "nvc N M/D" --past-ok` for the **reviewed** day, writing 0n!AO on
that day's row (0分!X sums it, so the credit lands on the day the NVC
happened). Blank or 0 writes nothing. It replaced the daily "NVC (3) [3]"
Todoist card on 2026-12-04; `/did nvc` still works by hand.

The **last** field, **Points checked? (1 = mark 0l done)**, is *not* a neon
column — it's an action toggle: enter `1` and on save the form runs `did-fast 0l`
(marks the daily 0l habit done); `0` or blank leaves 0l untouched.

## Launch

The form is a full-screen prompt_toolkit TUI, so it needs its own terminal
(pass the optional date arg through if the user gave one):

```bash
~/i446-monorepo/scripts/open-tui.sh 0s "python3 ~/i446-monorepo/tools/0s/0s.py [YYYY-MM-DD]"
```

It opens a cmux tab, a tmux window on Ix, or a Terminal.app tab, whichever this
session has. Relay its output line. Exit 3 prints the line for the user to run.

Then confirm: fill the form, ^S to save to 0s897.

## Keys (inside the form)

- **Tab / Shift-Tab** — move between fields
- **^S** — save (validates the number fields, then writes Excel on Ix)
- **^Q / ^C** — cancel without writing

## Notes

- The writer goes through the excel-http daemon on Ix (the Neon book; no Excel
  since 2026-12-19), matching every other Neon write. Never writes a local copy.
- The reviewed-day row is found by matching its date (`M/D/YY`) in `0s897` col B.
  With no arg the reviewed day is **yesterday**; motivation goes to the following
  day's row (today). Pass `[YYYY-MM-DD]` to review a specific day.
- Non-interactive paths (for scripting/tests): `0s.py --from-json <file>` writes
  answers from JSON; `0s.py --print-script --from-json <file>` prints the
  daemon write plan (JSON) without writing.
