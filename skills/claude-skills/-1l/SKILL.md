---
name: "-1l"
description: "Use when JM runs /-1l, opens the 😈 -1l block card, or asks to log the day so far with points ('do -1l', 'log and point my time', 'assign points to my entries'). Fills the time log (/-1t), then gives every finished Toggl entry up to the last finished 2-hour block its 分, asking JM for the ones it cannot price, and closes the ✅ card. Takes an optional day (YYYY-MM-DD, yesterday, M/D). Not for the time sweep alone (/-1t, headless), not for one task (/did, /fin), not for a finished day (/0t), not for correcting points already logged (janus ^G)."
user-invocable: true
---

# Block log: time, then points (/-1l)

Until 2026-12-25 this name was the time sweep alone; that is `/-1t` now.
JM 2026-12-25: "-1l should now record the time and assign points up to the
most recent block and ask me questions if it needs inputs."

This skill asks questions, so it is the Claude-session form. Typed into
janus, `/-1l` does not load this file (JM 2026-12-26: "it should work
headless"): `scripts/run-skill.sh -1l` runs the `/-1t` sweep, then
`tools/neg1l/unpointed.py sweep`, which prices every entry that needs no
answer, asks nothing, never prices a `😈` fill, and flashes what is left
(`2 need 分 (09:46, 12:35)`). Those are what a session run of this skill asks
about. The headless form skips step 5 and closes the card when no entry is
left unpriced.

```
/-1l                  # today: 00:00 to the start of the current block
/-1l dry              # report holes, fills and unpointed entries; write nothing
/-1l 2026-12-08       # that whole day
```

## Rules

- **One writer for 分.** Every credit goes through
  `tools/neg1l/unpointed.py log`, which posts to janus's own log route on Ix
  (`/api/log`, the phone's swipe). It holds the double-credit guards (open
  credits, crossed-off tasks, kid routing, the shared entry ledger). Never
  build a did-fast line for an entry yourself and never write a 0分 cell.
- **Never price a `😈` fill unasked.** An entry a sweep invented (`fill: true`)
  has no evidence behind its name: ask JM, with 0 as the first option.
- **0 is an answer.** Travel, coffee, a break: `unpointed.py zero` records 0
  so the entry is never asked about again. Do not send 0 through `log` (it
  would file a posthoc task). `zero` does that itself for an entry tagged
  `#家`, `#s897` or `#xk87`, so the tags still pay their 1分/min (2026-12-26).
- **The rulebook answers first.** `log` and `sweep` look an unpriced entry up
  in the n156 → 霓虹 rulebook, a table in the 分 doc
  (`~/vault/g245/neon-habit-principles/fen.md`, read by
  `lib/neon/entry_rules.py`): a row for its name prices it and the reply
  carries `rule`. Only an entry with no row reaches JM (JM 2026-12-31).
- **睡觉 is skipped**: `/0t` owns sleep.
- **Stop on a write failure.** If `log` returns `ok: false`, report the error
  text and move on to the next entry; never retry with different points and
  never fall back to `/did`.

## Steps

1. **time.** Do `/-1t` (same day and `dry` arguments), steps and report
   included. If `~/.cache/skill-runs/toggl-fill.lock` names a live pid, a
   headless sweep is already filling: wait for it to finish and skip your
   own sweep.
2. **list.** `python3 ~/i446-monorepo/tools/neg1l/unpointed.py list [--date D]`
   prints JSON: `cutoff` and `entries`, each with `id`, `desc`, `start`,
   `end`, `minutes`, `project`, `tags`, `fill`. These are the finished
   entries before the cutoff with no 分 on record (0-minute markers and 睡觉
   are left out). Empty: go to step 5. On
   `dry`, show the table and stop.
3. **price.** For each entry with `fill: false`, in time order:
   `python3 ~/i446-monorepo/tools/neg1l/unpointed.py log <id> [--date D]`.
   The reply decides:
   | Reply | Meaning | Do |
   |---|---|---|
   | `ok` with `points` | priced (a habit by its minutes, a task by its `[N]`) | note it |
   | `ok` with `rule` | priced by its rulebook row (`kids time @xk87 = 1/m`) | note it, How = `rule` |
   | `already` | paid before this run (crossed-off task, open credit) | note it, no 分 added |
   | `needs_points` | janus cannot price it | queue for step 4 |
   | `needs_kid` | a math / english / 中文 entry with no kid tag | queue for step 4 |
   | `ok: false` | refused or failed | report the `error` verbatim |
4. **ask.** One `AskUserQuestion` call per four queued entries (fills
   included), one question per entry: "`<start>-<end>` `<desc>` (`<minutes>`m,
   @`<project>`): how many 分?". Options: `0`, the minutes at 1 分/min, and a
   value you can defend from the name if there is one; JM can type any total
   or a rate (`.5/m`) under Other. For `needs_kid`, ask which kid (Theo /
   Ren / Rori) instead. Then:
   - 0 → `unpointed.py zero <id> [--date D]`
   - a total or a rate → `unpointed.py log <id> --points "<answer>" [--date D]`
   - a kid → `unpointed.py log <id> --kid <20|22|26> [--date D]`; if that
     comes back `needs_points`, ask for the points too.
   An answer that will recur (a named activity, not a one-off) gets a row in
   the rulebook table so it is never asked again: Entry, Project, 分 (`0`, a
   total, or `N/m`), today's date. Write the rate JM gave for the entry
   itself, not the multiple its tags produce ("3x" on an entry with two
   stacking tags is a `1/m` row).
   Similar entries may share one question when JM's answer plainly covers
   them (three "vibing" slices); say so in the question.
5. **check_tasks_pointed.** From the `find-activity` completions step 1
   fetched, list any real task (not a habit, not a `😈` ritual, not
   `@posthoc`) closed in the previous 2-hour block with no `[N]` or `{N}`.
   Ask JM for its points in the same way and credit them with a 分 log:
   `python3 ~/i446-monorepo/tools/did/did-fast.py "+N @<domain> <task name>"`
   (ledger only: no Todoist match, no timer).
5b. **companions.** After pricing (never on `dry`), top up the companion
   habits, which the headless sweep does itself:
   `python3 ~/i446-monorepo/tools/0t/0t-fast.py --weekly-time --companions --today`
   (a past day: the date in place of `--today`). It adds to the `s+hcbp` week
   cell and the hcb column whatever logged `@hcbp` entries with a person tag
   (`#xk20 #xk22 #xk88 #s897 #家`) are still missing there, and only those:
   an entry not yet logged is left for its own swipe. Report a non-zero `add`
   as `s+hcbp +N`. JM 2026-12-29, after two ski days with the kids reached
   "1 kids nature" but not s+hcbp.
6. **close_card.** When step 2's list is empty after pricing (re-run `list`),
   and step 5 left nothing unpointed:
   ```bash
   python3 ~/i446-monorepo/tools/did/did-fast.py --ritual -1l >/dev/null 2>&1
   python3 ~/i446-monorepo/tools/did/did-fast.py --refresh-cache
   ```
   Otherwise leave it open and say what is still unpriced. Never on `dry`,
   never for a past day, and skip it outside 04:00-22:00.

## Report

`/-1t`'s report, then one table of what was priced, then the card line:

```
| Time | Entry | 分 | How |
| 09:30-10:25 | 中文 | 55 | minutes |
| 12:35-13:14 | to dolores | 0 | JM: 0 |
Unpointed: none.
✅ -1l closed.
```
