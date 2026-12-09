---
name: "-1l"
description: "Use when JM runs /-1l, opens the 😈 -1l block card, or asks to sweep a day's time log and close the block ('fill my holes', 'log the day so far', 'do -1l'). Takes an optional day (YYYY-MM-DD, yesterday, M/D) to sweep a past day whole; janus adds it when /-1l is typed in a past-day view. Not for ranges he names (/auton156), not for a finished day (/0t --check, /0t fill), not for the monthly audit (/2n), not for starting or stopping a timer (/tg, /do)."
user-invocable: true
---

# Block log sweep (/-1l)

`/auton156` with no ranges, then the `😈 -1l` card. The evidence, the fill
order and the entry rules are all `/auton156`'s. Two things differ here
(JM 2026-11-22: "if I call -1l and there are blank spots on the cal, fill
them in, without affecting other time entries"):

- **Every blank is a hole**, down to one whole minute, not only the 5-minute
  ones janus flashes. Find them with `evidence.py --min-gap 1`.
- **New entries only.** A blank is filled by `toggl_create_entry` inside it.
  Never extend, move, rename or delete an entry that exists to close a gap
  (placeholders stay the one exception, as in `/auton156`). So a 1-3 minute
  seam gets its own short entry, which overrides `/auton156`'s "one entry per
  5-10 minutes" for these; a blank with no evidence is absorbed by the task
  next to it, as in `/auton156` (a new entry with the neighbour's name).
  Each fill carries the `😈` tag, added by the Toggl tool itself.

```
/-1l                  # today, 00:00 to now
/-1l dry              # report holes and proposed fills, write nothing
/-1l 2026-12-08       # that whole day (janus's past-day view sends this)
/-1l yesterday dry    # day and dry combine
```

**Past day (`D`).** A leading `YYYY-MM-DD`, `yesterday` or `M/D` names the
day (JM 2026-12-09). Resolve it to `D` (YYYY-MM-DD) with `date` first, then
everything is scoped to `D`, never today:
- holes from `evidence.py --min-gap 1 --date D` (it covers 00:00-24:00 for a
  past day);
- read the day with `toggl_date(D)`, not `toggl_today`;
- **every `toggl_create_entry` passes `date="D"`** (or full `"D HH:MM"`
  times): an `HH:MM` without it lands on today;
- `find-activity` and `list-events` use `D`'s range. `evidence.py` has no
  completions for a past day, so `find-activity` is the task evidence.
- Skip steps 2-3: the `😈 -1l` card belongs to today's block. Report
  `Past day: no card.` instead of the card lines.

## Steps

1. **sweep.** Do `/auton156` bare (its steps 1-4), for today (or `D`), with the holes
   from `python3 ~/i446-monorepo/tools/auton156/evidence.py --min-gap 1`. On
   `dry`, stop before `toggl_create_entry` and report the proposed table.
2. **check_tasks_pointed.** From the `find-activity` completions the sweep
   already fetched (fetch them if it stopped at `no holes`), list any real
   task (not a habit, not a `😈` ritual, not `@posthoc`) closed in the
   previous 2-hour block with no `[N]` or `{N}`. This is the card's own
   criterion.
3. **close_card.** Only when no hole of 5m or more (janus's flash threshold) remains in the previous block
   and step 2 found nothing:
   ```bash
   python3 ~/i446-monorepo/tools/did/did-fast.py --ritual -1l >/dev/null 2>&1
   python3 ~/i446-monorepo/tools/did/did-fast.py --refresh-cache
   ```
   Otherwise leave the card open and say which condition failed. Never on
   `dry`. Skip it outside 04:00-22:00 (no block is open) and when the
   completions already show this block's `😈 -1l` closed.

## Report

`/auton156`'s table and `Left empty:` line, then:

```
Unpointed: none.
😈 -1l closed.
```
