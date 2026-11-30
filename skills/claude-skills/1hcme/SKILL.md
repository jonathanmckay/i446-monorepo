---
name: "1hcme"
description: "Weekly emotional check-in (the 1 hcme card). Shows the week's daily 0s survey rows from Neon 0s897 in the terminal with the same cell colors as Excel, asks what you learned about your emotions this week, writes the answer to the 1 hcme column (X) of the week's Thursday row, and marks the 1 hcme habit done. Usage: /1hcme [YYYY-MM-DD or M.W]"
user-invocable: true
---

# Weekly Emotional Check-in (/1hcme)

The `1 hcme` 1neon card (Thursday, 30分, hcm domain). Everything lives in the
Neon `0s897` tab: the daily 0s survey rows are the input, and column **X**
(`1 hcme`) of the **Thursday that starts the reviewed week** is where every
weekly check-in lives (col A's M.W label on that row names the week). A check-in
done Th 11/5 reviews 10/29–11/4 and goes on the 10/29 row, `11.1`, never on 11/5,
whose week is the next 7 days.

`tools/1hcme/1hcme.py` does the whole thing in one go:

1. One Ix round trip reads the week's rows (values **and** `display format`
   fill/font colors, so conditional formatting comes through) for the window
   **Thursday → Wednesday**, ending the day before the card's Thursday, clipped
   to today. The previous week's check-in text is shown first.
2. Renders one **table row per day** with truecolor cells painted in their
   Excel colors: day, then the numbers (⌈ ⌊ x̄ 他⌈ 他⌊ 霓 帮 身 ₹), then
   text columns in priority order (Title, Win, Learning, Thankful, Proud·o,
   Learn·o, Motivation, Noticed, Body). Each text cell is cut to `--cell N`
   characters (default 24, ellipsis on the cut); as many text columns as fit
   the terminal width are shown and the rest are named in a footer. `--cols
   N` caps the text columns. White fills render as terminal default; blank
   cells are `·`.    **0l gate (2026-11-19):** the 0l habit on day H is the 0s survey about
   H-1. For every reviewed day whose 0l (`0n!S` on the next day) is blank it
   creates one Todoist card, `0l 11.16 (8) [20]` (labels 0neon + g245, due
   today, skipped when already open), lists them and exits 1: no question,
   nothing written, `1 hcme` left open. Rerun once the cards are done. Today's
   0l is the live card and is never required; an unreadable cell does not
   block. Completing a dated card marks 0l on ITS day and credits today
   (did-fast's dated-0l path → `0n-backfill.py`); Enter on it in dtd opens the
   0s form for the day before its stamp.
3. Asks: **What did I learn this week about my emotions that I should
   remember?** One thought per line; Enter on an empty line or `Ctrl+S` saves
   and exits (`^D` too); `Ctrl+C` or an empty answer aborts without writing.
4. Writes the answer (one `• ` bullet per line, matching the existing cells)
   to `0s897!X{window's first Thursday}` via `ix-osa.sh`, then marks the habit done
   through the normal `/did` path (`tools/did/run.py "1 hcme"` → 1n+ col X
   credit + Todoist close), followed by a foreground `did-fast.py
   --refresh-cache` so an open dtd reloads. On success the cmux tab closes
   itself; on failure the pane stays open and the answer is dumped to
   `~/.cache/1hcme-recovery/<date>.txt` for `--from-text` replay.

## Which week

- No arg → the card of the most recent Thursday on/before today. If its
  check-in is already filled, the next card is targeted when its row exists.
- `YYYY-MM-DD` → the Thursday of the Sun–Sat week containing that date.
- `M.W` → reviews the 7 days from the `0s897` col A Thursday with that label. Note
  this sheet labels the week containing Jan 1 as `1.1`, one week ahead of the
  fiscal labels `/1s` and `/1s897` compute, so the label is resolved against
  the sheet, never calculated.

If the target row already has an X value it is printed under "already
filled" and a new answer **replaces** it.

## Launch

It needs its own terminal for the colors and the prompt. Pass the user's week
argument through verbatim if given (`--no-hold`: the script holds its own pane
on failure):

```bash
~/i446-monorepo/scripts/open-tui.sh --no-hold 1hcme "python3 ~/i446-monorepo/tools/1hcme/1hcme.py [week]"
```

It opens a cmux tab, a tmux window on Ix, or a Terminal.app tab, whichever this
session has. Relay its output line. Exit 3 prints the line for the user to run.

Then confirm: read the week, answer the question, blank line to save. Do not
block on the form.

Then release the dtd claim the `/1hcme` prompt took, if any (no-op otherwise):

```bash
python3 ~/i446-monorepo/tools/did/agent_claims.py release >/dev/null 2>&1
```

## From dtd

Enter on the `1 hcme` card runs the script inline in the dtd pane (the
survey-card form map in `tools/did/dtd.sh`, alongside 0l, 1s, xk887, moral
audit, -1g): timer starts, the week renders, the answer is written and the
card closed, then dtd returns. The script skips its cmux tab-close when
`DTD_HDR_FILE` is set, so it never closes dtd's own pane.

## Flags (scripting / tests)

- `--print-context` — render only; no question, no write, no mark.
- `--from-text "…"` — non-interactive answer (still writes + marks; pane not closed).
- `--print-script --from-text "…"` — print the daemon write plan as JSON, writing nothing (`HCME_ROW` env sets the row).
- `--no-mark` — write X but leave the `1 hcme` card open.
- `--skip-0s-check` — ask even when a day's 0l is blank; creates no cards. Only when JM asks for it.
- `--today YYYY-MM-DD` — override today for tests.
- `--cell N` / `--cols N` — text cell width / max text columns.

## Notes

- All Excel reads/writes go through `~/.claude/skills/_lib/ix-osa.sh`; never
  local `osascript`.
- The write is a plain `set value` on one cell plus `save`; nothing else in
  the row is touched, so the daily 0s answers are never clobbered.
- Self-clearing: finishing the check-in IS completing the `1 hcme` card (see
  README roster).
