---
name: "del"
description: "Use when JM types /del to hand a task to a person and schedule his own check-in ('/del jc>EL 14', '/del jc>chris', '/del jc 7', '/del >EL draft the doc [60] 14'), or bare /del to list what is delegated. Not for deleting a task (dtd ctrl-x), not for handing work to an agent (/grp, label agent), not for pushing his own task to a later day (/fin N, /defer), not for sending the ask itself (/send)."
user-invocable: true
---

# Delegate (/del)

`/del jc>EL 14` = dtd row `jc` goes to Eldon Lei; JM checks in 14 days. The
outcome stays the main task with the points and only JM closes it. Left of
`>` is always a dtd row, right of it always a person, the number is days
until JM's check-in (default 7).

## 1. Run the script with the argument exactly as typed

```bash
python3 ~/i446-monorepo/tools/del/del.py "<everything after /del>"
```

Never rebuild the Todoist writes by hand: the script sets the marker, the
follow-up subtask, both due dates, the +10 on the parent, the hub opt-out and
the d359 record together, and a partial copy breaks the points.

| Typed | Meaning |
|---|---|
| `jc>EL 14` | row jc to the person with code EL, check in 14 days |
| `jc>EL` | the same, check in 7 days |
| `jc>EL 12/30` | check on a date (M/D or YYYY-MM-DD) |
| `jc>chris 14`, `jc>🎮 14` | a person by first name or by their emoji |
| `jc>EL 14 by 1/4` | also records their deadline |
| `jc 7` | next check on a task that already has a delegate |
| `>EL draft the handover doc [60] 14` | create the outcome, then delegate it |
| (nothing), `>EL` | list open delegations: all, or one person's |

## 2. Read the JSON

- `"status": "ok"`: one line, then the d359 link on its own line.
  - `mode: delegated` → `🎮 <task> · check <check_short>` (use the task's
    marker). Add `· their deadline <date>` when `deadline` is set.
  - `mode: moved` → `<marker> <task> · check moved to <check_short>` (a check
    was already open; nothing was added).
  - `mode: in_place` → the same line as delegated, plus `(an input: marked in
    place, no follow-up subtask)`.
  - If `d359.created` is true, say the person's d359 file was created.
- `"status": "list"`: a table, one row per delegation: person, task, next
  check (`check_short`). No rows → `Nothing delegated.`
- `"status": "ask"`:
  - `ask: person` with candidates → show them numbered, ask which, rerun with
    the full name in place of the token.
  - `ask: person` with no candidates → the person has no marker yet. Ask JM
    once for the full name and group (i9, m5x2, XK), pick the code: the
    initials if no row in the People table has them, else the first two
    letters of the first name. Then:
    ```bash
    python3 ~/i446-monorepo/tools/del/del.py --add-person "Full Name" XX --group i9
    ```
    and rerun the original command. Staff JM wants an emoji for get the emoji
    in place of the code; emoji rules are above the table.
  - `ask: row` → no row, or two rows, carry that code. Show the candidates'
    names if any and ask; never guess a row.
  - `ask: d359` → two d359 files could be this person. Ask which, write its
    slug into the People table row, rerun.
- `"status": "error"`: print `why` and stop. A recurring task cannot be
  delegated; say so, do not work around it by copying the task unasked.

## 3. What JM does later (tell him only if he asks)

- The block (outcome + `follow up with <name> (5) [10]`) leaves dtd until the
  check-in day and returns together, the follow-up marked 🔔.
- Checked and it landed: close the outcome (⌥↵). The follow-up closes with it.
- Checked and not yet: close the follow-up (it pays 10), then `/del jc 7` for
  the next check. Until he does, the outcome stays in dtd with its marker.
- Check needs to move without being done: `/del jc 5` moves both dates.

## Reference

- People, emoji and codes: the `## People emoji` table at the end of
  `~/vault/h335/f693/f693.md`. The script reads and appends to it.
- Each person's d359 file carries a `## Delegated` section between
  `del:start` / `del:end` markers. It is rebuilt from Todoist on every run;
  never hand-edit inside the markers.
- Flags: `--dry-run` prints what would happen and writes nothing.
- Tests: `python3 -m pytest ~/i446-monorepo/tools/del/test_del.py`.
