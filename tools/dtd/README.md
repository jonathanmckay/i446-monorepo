# dtd — swipe-to-done task list (iPhone-first)

MVP Todoist replacement for the phone. A swipeable card list of **today | overdue**
tasks; **swipe a card right → runs the real `/did`** (`did-fast.py`): closes the
Todoist task *and* writes its `[N]`/`{N}` points to Neon.

- **URL (phone):** http://ix:5560  · HTTPS via tailscale serve: https://ix.tail9c51d5.ts.net:8560 (not :5560 — tailscaled on the same port blocks Flask's rebind)  (same access path as the personal dashboard)
- **URL (iOS app, VPN off):** https://ix.tail9c51d5.ts.net:8443/dtd through Tailscale Funnel → loopback listener :15560 behind `FunnelGate` (bearer token, `/api/*` only, 2026-11-19). Port 15560 is reserved for it; never point the Funnel at 5560. Test: `python3 test_dtd_funnel_gate.py`.
- **Runs on:** Ix, LaunchAgent `com.jm.dtd` (KeepAlive, RunAtLoad), logs `/tmp/dtd.{log,err}`
- **Source:** `~/i446-monorepo/tools/dtd/dtd.py` (single file, embedded HTML, no deps beyond Flask)

Visually mirrors the `dtd` fzf TUI (`tools/did/dtd.sh`): same `task-queue.json`
data source, same domain color palette, same short (Haiku) names, same section
order, same right-justified `(time) [value] {bonus}` estimates.

What every emoji on a dtd row means: [LEGEND.md](LEGEND.md) (terminal, web and iOS).

## Endpoints
- `GET /` — mobile UI (flat monospace list, color = project)
- `GET /api/tasks[?refresh=1]` — reads `task-queue.json`; auto-refreshes via
  `did-fast --refresh-cache` if the cache is >180s stale (`?refresh=1` forces it)
- `POST /api/done {content}` — shells `did-fast.py "<content>"` (Todoist close + Neon write)

## Deploy / update
```bash
scp ~/i446-monorepo/tools/dtd/dtd.py ix:~/i446-monorepo/tools/dtd/dtd.py
ssh ix 'launchctl kickstart -k gui/$(id -u)/com.jm.dtd'
```

## Notes
- Points on completion follow the `/did` pipeline exactly (0₦ / 1n+ / Step-5 domain column).
- No undo in MVP; swipe threshold is 42% of card width to avoid accidents.
- Add to iPhone Home Screen (Share → Add to Home Screen) for a full-screen app shell.
