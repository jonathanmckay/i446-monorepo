---
name: "n"
description: "Backfill a habit done on a PAST day or week and credit its points to TODAY. One entry point for both kinds: a 0₦ daily habit (0l, 0t, notes, hiit, ...) marks that date's 0n row and moves the points Excel auto-credited there to today; a 1₦+ weekly habit (groceries, 1 xk88, family, ...) marks that week's 1n+ row and appends its points to today's 0分. The habit name decides which. Habit and date in either order. Usage: /n <habit> <date|week> [value] e.g. /n 0l 09.18, /n 11.02 hiit +15, /n groceries 11/3, /n family 9.4 45"
user-invocable: true
---

# /n — backfill a habit (daily or weekly), credit today

Replaces `/0n` (2026-12-06) and folds in `/1n`'s backfill mode (`/1n` with no
args still makes the weekly donuts). `/did <habit> M/D` deliberately does NOT
write 0₦ for past dates; `/n` is the explicit opposite: the habit really was
done then, the row should say so, but the 分 belong to today.

## Run

```bash
python3 ~/i446-monorepo/tools/did/n-backfill.py <args exactly as JM typed them> [--dry-run]
```

The router looks the habit up in the 0n and 1n+ row-1 headers (disjoint sets)
and execs `0n-backfill.py` or `1n-backfill.py` with the args habit-first.
JM never quotes: pass his tokens through unquoted (`/n 1 xk88 9.5`,
`/n 12.04 ibx i9`, `/n groceries last week`). The router rejoins them and the
longest run naming a header wins. Its JSON is the underlying
script's; the stderr line `/n → 0n backfill` / `/n → 1n backfill` says which.

**`11.3` means different things on the two paths.** Daily: Nov 3. Weekly: the
fiscal week label 11.3 (X.Y, Y 1-5; e.g. 11.3 = week of 11/15). For the week
*containing* a date, write it `11/3`. When JM writes `M.D` for a weekly habit
and clearly means a calendar date ("groceries 11.3, the week of the 3rd"), pass
`11/3`; if unclear, run with `--dry-run`, show `week_of`, and confirm.

# Weekly habits (1n+ path)

Flags: `[minutes]` positional (required for per-minute habits: family, s897,
业写, relax; 长冥想/长o314 need ≥30), `--points N` (when JM gives `[N]`),
`--domain D` (headers with no 0分 column exit asking for one: ask, rerun),
`--credit-only` (cell already marked, points never reached 0分; only when JM
says so). Must be a past week; this week's card is still open, use `/did`.
Nothing is backed out: 1n+ week cells feed no 0分 formula.

Report: `✓ <habit> <week> (<week_of>) → +<points> to 0分!<col> today`.
`cell_queued`, or exit 2 with `credit.error` starting `queued:`, is success
("(queued)"): do NOT run the `recovery` command, a `--credit-only` rerun would
double-credit. `already_credited: true` → "credit already taken for <habit> in
<week>, no additional points".

# Daily habits (0n path)

Pass the user's arguments through as typed: habit and date may come in either
order (`/n 11.02 hiit +15` works), and `+15` / `=15` go through untouched. A
bare whole number with no date is the value for today (`/n nvc 15`).

- `<habit>`: a 0n row-1 header (`0l`, `0t`, `notes`, `ibx i9`, `早餐`, ...). Case/dash-insensitive.
- `<date>`: `09.18`, `9/18`, `9.18`, `2026-09-18`, `today`, `yesterday`, or `tomorrow`. Usually past. Today's row works too (credited in place, nothing moves). Tomorrow's row is allowed only during 戌/亥 (18:00–22:00) — for a habit done tonight whose row carries tomorrow's date (e.g. 0l on the wake-date row). Points always land on today.
- `[value]`: cell value, default `1`. For variable habits it is minutes: `+N` adds to the day's cell, `=N` sets it, bare `N` adds for cumulative habits (`xk20/22/26`) and sets for the rest (same as `/did`).
- `--move-only`: the 0n cell is already marked (by hand, or an earlier run whose 0分 half failed). Skips the 0n write and moves the row-2 weight only. Fixed habits only.
- `--no-credit`: the habit was done but the 分 aren't earned ("mark it, back out the points"). Marks 0n, backs the measured change out of that day's 0分, credits nothing today. Daily path only; call `0n-backfill.py` directly.
- `--dry-run`: read-only plan.

## Variable habits

`hiit`, `冥想`, `o314`, `新闻`, `xk20/22/26`, ... carry minutes, not a
row-2 mark, and their points reach the day's 0分 through formulas of their own
(hiit: `0n!AE × 2 → hcbi!Y → 0分!W`). For these the script writes the minutes
(no "already marked" refusal: adding to a partly-filled day is normal), runs
`calculate full`, and moves exactly the measured 0分 change to today. The
guard is direction, not size: every changed column must move the same way the
cell did, or the write is reverted. No measured change after a full recalc
means the points flow only through weekly 1n+ (`no_daily_points`): the mark
stays and nothing moves.

## What it does (one run)

1. One AppleScript on Ix: reads the row-2 weight and the target cell, reads 0分 P..Z on the past row, writes the mark, `calculate`, re-reads P..Z. Single script = nothing interleaves.
2. Guard: Σ(measured 0分 change) must equal weight × value (0g may add exactly +9 on 0分!Q). Otherwise the 0n write is reverted and nothing moves.
3. Daemon `batch_append` (ledger `src: "0n backfill <habit> <date>"`): `-N` per changed column on the past date, `+N` on today. Never touches 0分 D/E/F/G:O and never stamps the 0l/0t time in 0n!AF (that would drag the 111 all-colors bonus).
4. Saves the workbook and refreshes the dashboard points cache (same refresher as `/0t`).

## Already marked

If the 0n cell for that date already holds a value other than blank or 0,
the script writes nothing and exits 0 with `already_credited: true` and
`points_awarded: 0`. Report it as "credit already taken for <habit> on <date>,
no additional points". Only pass `--move-only` when the user says the
points genuinely still sit on the past day.

## Report

Relay the JSON: `moves` (column, name, pts), `back_out.date`, `credit.date`, `pre_0n` → `post_0n` for variable habits, `no_daily_points` if set, and `note` if the move crosses a Sunday-anchored week (that week's 1s totals change). On exit 2 print the `recovery` line verbatim: it is the exact rerun command.

## Not in scope

No Todoist close (the habit's card for that day is long gone). No Toggl. Not a dtd card, so not self-clearing.
