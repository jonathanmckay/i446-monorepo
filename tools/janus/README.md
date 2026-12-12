# janus mobile — swipeable timeline (iPhone-first)

Phone mirror of the `janus` timeline TUI (`tools/tg/janus.py`), styled like the
mobile dtd (`tools/dtd/dtd.py`): flat monospace list, Neon domain colors, 地支
block dividers. Shows today's Toggl entries and the untracked gaps between them.

- **URL (phone):** http://ix:5561  · HTTPS via tailscale serve: https://ix.tail9c51d5.ts.net:8561 (not :5561 — tailscaled on the same port blocks Flask's rebind)  (same access path as dtd/dashboard)
- **Runs on:** Ix, LaunchAgent `com.jm.janus-mobile` (KeepAlive, RunAtLoad),
  logs `/tmp/janus-mobile.{log,err}`
- **Source:** `tools/janus/mobile.py` (single file, embedded HTML, Flask only)

## Swipe actions

- **Gap row → fill**: opens a dialog with start/end prefilled; saving creates
  the Toggl entry. `@code` in the description picks the project (like /tg).
- **Entry row → log 分**: shells the real `/did`
  (`did-fast.py "<desc> <minutes> [@project]"`), so points route exactly like
  the desktop pipeline: 0₦ habit → minutes into its 0n column; variable/1n+ →
  base + rate×minutes; Todoist word-overlap match → its `[N]`; otherwise the
  variable path writes minutes-as-points to the inferred domain + posthoc task.
  A per-day ledger (`~/.local/state/jm/janus-mobile-logged-<date>.json` on Ix)
  blocks double-logging; logged rows show ✓ and dim. Running entries refuse to
  log until stopped.

## Endpoints

- `GET /` — mobile UI
- `GET /api/timeline` — entries + gaps + 地支 dividers, tracked minutes, 0分 Σ.
  `?offset=-N` views N days back (the header's ‹ / › buttons, mirroring the
  CLI's ctrl+/ / ctrl+=); past days are view-only (no swipes/fill/cmdbar).
  `?lite=1` is the fast first-paint pass: Toggl entries + gaps only — no
  calendar subprocesses, no Neon/Excel reads. The page fires lite + full
  concurrently and paints lite first (TTFT, 2026-10-18).
- `GET /neon?tab=<sheet>` — the Neon tabs (2026-12-12): the TUI's ^T sheets
  (hcb, 0分, 0n, 0s897, i9+m5x2, 1n, 2n, 3n, 1分+1s, 4n) laid out by
  `tools/tg/neon_tabs.py` for the phone's width; pinned header, opens on
  today, ‹ › or a sideways swipe pages the columns, refreshes every 60 s.
  `&embed=1` drops the page's own tab strip (the iOS app draws it natively).
  `GET /api/neon?tab=&cols=&page=` is the JSON behind it, `GET /api/neon/tabs`
  the sheet list. Code: `neon_mobile.py`. Read-only. A stale snapshot is
  rebuilt in the background, through `ssh localhost` because launchd's python
  may not open the workbook in OneDrive (TCC).
- `POST /api/fill {desc, start, end}` — create a Toggl entry for a gap
- `POST /api/log {id, desc, minutes, project}` — /did the entry's minutes

## Deploy / update

```bash
scp ~/i446-monorepo/tools/janus/mobile.py ix:~/i446-monorepo/tools/janus/mobile.py
ssh ix 'launchctl kickstart -k gui/$(id -u)/com.jm.janus-mobile'
```
