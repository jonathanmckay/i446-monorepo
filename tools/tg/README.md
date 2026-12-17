# tg tools

Quick Toggl tooling.

## `tg-fast.py`
Argument-shape interpreter behind the `/tg` skill. Resolves shortcodes, project
overrides (`@code`), time ranges, and backdated starts, then drives the
underlying `toggl_cli.py`.

## `janus.py`
Narrow vertical TUI designed for the right pane of a split terminal (lives next
to `dtd`). Three jobs:

1. **Switch the running task** — press `c`, type any input that `/tg` accepts.
2. **Detail band** — ±2h around now in 15-minute slots. Past slots show Toggl
   entries, future slots show Google Calendar events, with a live `── now HH:MM ──`
   separator.
3. **Day overview** — collapsed morning view (Toggl, what happened) above the
   detail band; collapsed evening view (gcal, what's planned) below. Outlook is
   a placeholder section, to be wired later.

### Keys
| Key | Action |
|-----|--------|
| `c` | Enter command mode (input bar at bottom, then Enter) |
| `s` | Stop the running timer |
| `r` | Force refresh (Toggl + gcal cache busted) |
| `j` / `k` | Scroll the detail band ±30 min |
| `0` | Re-center detail band on now |
| `q` | Quit |
| `Esc` | Cancel command input |

### Data sources
- **Toggl**: imports `mcp.toggl_server.toggl_api` directly. Auto-refresh:
  current entry every 15 s, today's entries every 60 s.
- **Google Calendar**: `gcal_client.py` calls the API directly using the OAuth
  tokens at `~/.config/google-calendar-mcp/{tokens.json,gcp-oauth.keys.json}`
  (account `m5c7`). 5-min file cache at `~/.cache/janus/gcal-YYYY-MM-DD.json`.
  Auto-refresh every 5 min; `r` forces a fresh fetch.
- **Outlook**: not yet wired.

### Launch
```sh
python3 ~/i446-monorepo/tools/tg/janus.py
```

Or, if you have `~/bin` on PATH, drop a wrapper:
```sh
echo '#!/usr/bin/env bash
exec python3 ~/i446-monorepo/tools/tg/janus.py "$@"' > ~/bin/janus
chmod +x ~/bin/janus
```

### Width
Targets `WIDTH_HINT = 50` columns. Adjust at the top of `janus.py` if your
right pane is a different size.

### Dependencies
Already present: `rich` (unused but available), `prompt_toolkit`,
`google-api-python-client`, `google-auth`, `wcwidth`. No new deps required.

## Neon tabs (2026-11-21)

janus also shows the Neon workbook's sheets, one per tab, with Excel's cell colours.

- `^T` next tab · `⌥1`–`⌥0` jump (`⌥1` is the timeline) · `Esc` back to the timeline
- On the timeline with the input box empty and no row selected: `↑` recalls the previous command, `↑`/`↓` walk the history (last 200, kept across restarts), `Esc` clears it. With a row selected or hand-typed text in the box the arrows move the row cursor. Submitting a typed command clears the row selection.
- On a Neon tab with the input box empty: `↑`/`↓` scroll rows, `PgUp`/`PgDn` page, `Home` returns to today's row, `End` goes to the bottom. The mouse wheel scrolls rows. The input box still takes /tg commands.
- No sideways scrolling (2026-11-25): a row wider than the pane wraps onto up to three lines (`neon_tabs.WRAP_LINES`; hcbi is the exception, see below) that use the full width, and the header wraps the same way above it. Columns that still do not fit are a further page: `←`/`→`, shown in the status line as `1/3→`. Wrapped rows are striped; today's date cell is lime on every sheet. A row's second and third lines are indented under the frozen columns, so only its first line reaches the left edge; the task lists 2n/3n/4n (`neon_tabs.FLUSH`) stay flush. The frozen (week/date) columns are drawn in one colour (`neon_tabs.DATE_STYLE`), without Excel's fills or the stripes; only today's date differs.
- hcbi is the first tab after janus (`neon_grid.FIRST`) and keeps two sections (2026-11-26). On top, the last eight days ending today (`neon_tabs.HCBI_WINDOW`): a line of sums (`hcb` = hcbi!X388, `hcbp` for the quarter, hcbp for the hcb week); a headerless Daily Dozen block, one line a day with date and weekday, in the sheet's fills, followed by protein, kcal, caf and hcbp; a `∑` row over the hcb week only (`/1hcb`'s Th-W frame, counted from the last Thursday before today, so a Thursday sums Thursday through Thursday, eight days, against the full week's targets, with the kcal ceiling scaled to the days summed; earlier days are shown dimmed and not summed), each sum coloured only when on pace for the days so far (daily target × days, today included; kcal is a ceiling); a `target` row (sums and targets of 10,000 and up read `13.3k`) of the week's targets (the daily targets `/1hcb` uses × 7, hcbp 45 a day included), coloured once reached; a row labelled with the year, the sheet's annual Daily Dozen standing against target (the block under the year label in column B, e.g. hcbi!E384:O385), in the sheet's fills, widening only the columns whose figure needs it; then each day's meals as `卯 mocha 390 12 · 申 …` (name, kcal, protein g). Below, the full log at one line a day (`neon_tabs.ONE_LINE`), further columns on `←`/`→`; there the Daily Dozen is one character a column and alcohol, 0s and the weekly kcal average are not drawn (`neon_grid.SHEETS["hcbi"]`). Meals wrap under the date while at least `HCBI_GRID_MIN` log rows remain, otherwise one clipped line a day; under three log rows the panel is dropped.
- `/ate` and `/早餐` work in the input box (`janus_ate.py`), same grammar as the skill: `/ate [卯] name[, kcal[, protein]] [(groups)]`. A line with kcal, protein and groups (`()` for none) is written at once by `tools/ate/ate.py`, and so is a bare name made only of presets (`config/ate-presets.json`: `/ate mocha`, `/ate tea x 2 + apple`), flashed with `· preset`; anything else left out, or `help`, is first estimated by a headless `claude -p` (JSON only, no tools), which needs `claude` on the Mac janus runs on. On a past-day view the entry lands on that day.
- The `1n+` sheet is four tabs: `1n` (weekly), `2n` (monthly), `3n` (quarterly) and `4n` (annual, last in the strip). `neon_grid.SHEETS["1n+"]["split"]` holds the row and column spans; they follow the sheet's layout by hand.
- i9+m5x2 colours its ratings (EE/MA/MM/MS/OL) and its weekly 分 (the rules `1分+1s` has for the same numbers) in the view only; the workbook is untouched.
- Data comes from the workbook file on Ix, not from Excel: `neon_grid.py build` writes `~/.cache/janus/neon-grid.json` (text + resolved colours for every visible sheet) and janus re-runs it in a subprocess while a Neon tab is showing and the file has been re-saved. The view trails Excel by up to the daemon's save interval (~2 min) plus the 90 s rebuild floor.
- Today's row (this week's row on the weekly sheets) does not wait for that: every 5 s janus repaints it with the cell writes the Neon ledger journaled since the save (`ledger.writes_since`; status line `ledger write HH:MM`). 0分 keeps its own ledger source (`view.day_view`). Not covered until the next save and rebuild: formula cells that depend on a written cell, writes to other rows (backfills), and hand edits the daemon has not noticed. A snapshot built on another day is never overlaid; it is rebuilt first.
- Pinned header rows and frozen columns per sheet are declared in `neon_grid.SHEETS`.
- Colours are snapped to the terminal's 256 colours unless janus is started with `JANUS_TRUECOLOR=1` on a terminal chain that passes 24-bit colour (mosh ≥ 1.4, tmux with the `RGB` feature).
- `neon_tabs.py` holds the tab state and rendering (no prompt_toolkit); janus.py only routes keys.

## Meeting auto-log (2026-12-09)

`meeting_autolog.py`, launchd `com.jm.meeting-autolog` on Ix, every 60 s. Opt-out: meetings log themselves; ^X in janus on a grey `auto` row deletes the entry and reverses its points (`undo-fast` journal).

- **Call timing (callwatch):** when Straylight's `tools/meet/callwatch` heartbeat (`~/files/i447/calls/`) is fresh, a meeting starts when its call connects (up to 10 min early) and ends when it hangs up (blips under 60 s ignored, overruns capped at end+20 min). No call by start+10 min = in person: calendar times. A call that began in the previous meeting never starts the next one. Stale heartbeat = calendar times. Install on Straylight: `~/i446-monorepo/bin/callwatch-install`.
- **Start:** a meeting under way gets a timer backdated to its start (`HHMM title @code #auto`), stopping whatever was running. Skipped when a same-titled timer already runs, or when anything was started or logged after the meeting began.
- **End:** the meeting's own entry is stopped at the scheduled end and credited (`did-fast --points-only`): 1分/min, or 30/60 for a 25/50-min meeting that ran to its end. Stopped early = what ran. Already paid (⌥↵, d357) = skipped. Some other entry over it = nothing. Nothing at all over it = whole event backfilled.
- **Never:** past days, d357, carving JM's entries, Todoist. Skipped and left for manual: declined, `Canceled:`, placeholder blocks (`SKIP_TITLE`), unmapped calendars, double-booked overlaps.
- **Fails closed:** calendar or Toggl read failure, a 402 cooldown or an Outlook cache older than 90 min = the tick does nothing.
- **Ledger:** `~/vault/z_meta/meeting-autolog/YYYY-MM-DD.json`, one terminal status per event, never retried. Log: `~/Library/Logs/meeting-autolog.log`.
