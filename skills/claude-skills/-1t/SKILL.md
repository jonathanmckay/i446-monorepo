---
name: "-1t"
description: "Use when JM runs /-1t, opens the 😈 -1t block card, or asks to sweep a day's time log only ('fill my holes', 'log the day so far', 'do -1t'). Fills every blank in Toggl and closes the ⏱️ card; assigns no 分. Takes an optional day (YYYY-MM-DD, yesterday, M/D) to sweep a past day whole; janus adds it when /-1t is typed in a past-day view. Was /-1l until 2026-12-25. Not for pricing entries (/-1l, which runs this first), not for ranges he names (/auton156), not for a finished day (/0t --check, /0t fill), not for the monthly audit (/2n), not for starting or stopping a timer (/tg, /do)."
user-invocable: true
---

# Block time sweep (/-1t)

`/auton156` with no ranges, then the `😈 -1t` (⏱️) card. The evidence, the
fill order and the entry rules are all `/auton156`'s. Two things differ here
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

This skill asks JM nothing and writes no 分: it runs headless from janus
(`scripts/run-skill.sh`). Pricing the entries is `/-1l`, which from janus
is this sweep followed by `tools/neg1l/unpointed.py sweep`, also headless.

```
/-1t                  # today, 00:00 to now
/-1t dry              # report holes and proposed fills, write nothing
/-1t 2026-12-08       # that whole day (janus's past-day view sends this)
/-1t yesterday dry    # day and dry combine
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
- Skip step 2: the `😈 -1t` card belongs to today's block. Report
  `Past day: no card.` instead of the card line.

## Steps

1. **sweep.** Do `/auton156` bare (its steps 1-4), for today (or `D`), with the holes
   from `python3 ~/i446-monorepo/tools/auton156/evidence.py --min-gap 1`. On
   `dry`, stop before `toggl_create_entry` and report the proposed table.
2. **close_card.** Only when no hole of 5m or more (janus's flash threshold)
   remains in the previous block:
   ```bash
   python3 ~/i446-monorepo/tools/did/did-fast.py --ritual -1t >/dev/null 2>&1
   python3 ~/i446-monorepo/tools/did/did-fast.py --refresh-cache
   ```
   Otherwise leave the card open and say which hole is left. Never on
   `dry`. Skip it outside 04:00-22:00 (no block is open) and when the
   completions already show this block's `😈 -1t` closed.

## Report

`/auton156`'s table and `Left empty:` line, then exactly one of:

```
😈 -1t closed.
😈 -1t left open: <why>.
```

`scripts/run_skill_summary.py` reads `-1t closed` from this line for janus's
flash; keep the wording.
