---
name: "1f693"
description: "Weekly f693 people stoplight (the '1 f693' card). Opens last week's org chart, then a survey prefilled with one row per person on the latest stoplight table (+2 blank): plain text is a todo for JM (Todoist task f693 WHO: ... (N) [N], labels i9+f693), text starting 'mark green|yellow|orange|red' recolours that person and files no task. Saving writes the new stoplight table to h335/f693/f693.md and redraws the org chart from it (Excalidraw + SVG). '/1f693 chart' redraws the chart after a hand edit of the table. Usage: /1f693 | /1f693 chart"
user-invocable: true
---

# Weekly f693 stoplight (/1f693)

The ritual (defined in `g245/5e1/1-neon-meta.md` › Specific Rituals › f693):
**stoplight every person in the org, then add a todo for what I need to do to
make each of them more successful.**

The stoplight table in `vault/h335/f693/f693.md` › `## Current Org` › newest
entry is the source of truth:

| Group | Person | Status | Note | Reports to |
|---|---|---|---|---|

Status is 🟢 good · 🟡 needs attention · 🟠 pipeline not going well · 🔴 at
risk / leaving · ⚪ TBH. `tools/f693/org_chart.py` draws it: JM on top, one
column per Group, one box per person coloured by status with the note under
the name, a `Reports to` name indenting the box under that person. An optional
`Staff` column (★ = on JM's staff) puts a gold star on the box's top-left
corner; it is written back only when someone is starred. Output is
`vault/z_asts/h335--f693-org-stoplight--YYYY-MM-DD.excalidraw` (editable) and
a same-named `.svg`, which the entry embeds. There is no drawio diagram, no
pasted screenshot and no image-reading step any more (retired 2026-12-15).

## `/1f693` (no args)

The form needs its own terminal:

```bash
~/i446-monorepo/scripts/open-tui.sh 1f693 "python3 ~/i446-monorepo/tools/f693/1f693.py"
```

It opens a cmux tab, a tmux window on Ix, or a Terminal.app tab, whichever this
session has. Relay its output line. Exit 3 prints the line for the user to run.

One row per person from the newest table (⚪ skipped, last status beside each,
2 blank rows extra; blank = skipped; Enter jumps to the next person). Each row
is one of two things:

- **A todo for JM**: plain text, optional `(N)` minutes / `[N]` value
  (defaults `(15) [10]`). Becomes a Todoist task and that person's note.
- **A status change**: text starting `mark green`, `mark as orange`, `mark
  yellow, …` (or a leading 🟢 🟡 🟠 🔴 ⚪). Recolours the person; the rest of
  the text becomes the note. **No Todoist task**: it is an instruction about
  the chart, not work for JM. (2026-12-14 these were filed as his todos; that
  was the bug.) A status change that also holds a real todo needs a second
  row for the todo.

On save the script does everything itself: Todoist tasks, the new entry (the
table carried forward with this week's changes, the chart embed, the todos
under `**Next steps:**`), the two chart files, `did run.py "1 f693"`, Obsidian.

Do not create the Todoist tasks, edit the doc or mark `1 f693` done yourself
in this mode. Confirm in one line: fill the rows, Esc saves.

## `/1f693 chart`

After the table was edited by hand (someone joined or left, a status changed
mid-week, a `Reports to` was fixed):

```bash
python3 ~/i446-monorepo/tools/f693/org_chart.py [--date YYYY-MM-DD]
```

It rebuilds both files from the newest table. Add `--plain` for a colourless twin
(white boxes, no status legend) written beside it as `<name>--plain.*`; the
doc keeps embedding the coloured one. Use the entry's own date for
`--date` so the embed in that entry keeps pointing at the right file. Then
open the doc (`open "obsidian://open?path=h335%2Ff693%2Ff693.md"`) and give
JM the link.

When JM asks in chat to change someone's status or note ("mark Gi green"),
that is this mode: edit the newest table row, run `org_chart.py` with the
entry's date, and do not file a task.

## Notes

- Labels `i9` + `f693` (f693 is the Microsoft org; the 1 f693 habit scores
  into 0分 col AA = i9).
- Adding or removing a person is a table edit: add or delete the row (Group
  decides the column), then `/1f693 chart`. Next week's form follows the table.
- To edit the drawing by hand, open the `.excalidraw` at excalidraw.com
  (Open). The next save redraws from the table, so layout tweaks do not persist.
