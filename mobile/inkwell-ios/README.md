# inkwell-ios — three iPhone apps: dtd, janus, Inkwell

Swift port of the Android client, Fuchikoma (`../neg1n-watch/fuchikoma`). One
source tree (`App/`), three XcodeGen app targets with their own home-screen
icons (2026-10-19): **dtd** (task list), **janus** (timeline), **Inkwell**
(vault subset + capture, plus the dashboard web view). Thin SwiftUI clients over
the Flask JSON APIs that already serve the mobile web pages on Ix. No business logic lives in the app: every swipe is one
POST to the endpoint the web page calls, so server fixes land on the phone
without a rebuild.

| app     | bundle id          | compile flag | server                                        |
|---------|--------------------|--------------|-----------------------------------------------|
| dtd     | com.mckay.dtd      | APP_DTD      | `tools/dtd/dtd.py` via the Funnel: `https://ix.tail9c51d5.ts.net:8443/dtd` (bearer token; works with the VPN off, 2026-11-19) |
| janus   | com.mckay.janus    | APP_JANUS    | `tools/janus/mobile.py` (5561) `http://100.114.46.109:5561` |
| Inkwell | com.mckay.inkwell  | APP_INKWELL  | vault: `tools/vault-mobile` (Funnel :8443/vault); dash: `https://ix.tail9c51d5.ts.net/personal/` (WKWebView) |
| vault     | `tools/vault-mobile` (5571)      | `https://ix.tail9c51d5.ts.net:8443/vault` (Funnel, bearer token; works with the VPN off) |

**dtd over the Funnel (2026-11-19).** A managed VPN (Defender) keeps taking the
iPhone's one VPN slot, so dtd no longer depends on Tailscale. The Funnel route
`:8443/dtd` proxies to a second, loopback-only listener in `dtd.py` (port 15560,
`FunnelGate`): `/api/*` only, and every request must carry the device's
vault-mobile token (`VaultSecrets.token`, allowlist `FUNNEL_DEVICES`). The app
sends the token only to `https://ix.tail9c51d5.ts.net:8443`. Port 5560 stays
unauthenticated and must never be a Funnel target. Re-create the route with
`tailscale funnel --bg --https=8443 --set-path /dtd http://127.0.0.1:15560`;
remove it with `tailscale funnel --https=8443 --set-path /dtd off`. janus is
still tailnet-only; a tailnet-only base with no tunnel shows "not on Tailscale".

Tailnet alternatives via `tailscale serve` on Ix: `https://ix.tail9c51d5.ts.net:8560`
(dtd) and `:8561` (janus). Not 5560/5561: tailscaled binding the Tailscale IP on
the same port stops Flask from re-binding `0.0.0.0` after a restart (2026-10-19).
Long-press any header to change endpoints (persisted in UserDefaults).

## Layout

```
project.yml                 XcodeGen spec → Inkwell.xcodeproj (gitignored)
Inkwell/                    SwiftUI app target (iOS 17+)
  RootView.swift            TabView, stores, settings sheet, foreground refresh + where beacon
  DtdStore/DtdView.swift    task list: leading swipe → done, trailing → start / +1d / ⏰
  JanusStore/JanusView.swift timeline: leading → log / stop+log / convert / fill, trailing → edit / split
  DashboardView.swift       WKWebView on the dashboard URL
  VaultTabStore/VaultView   offline vault subset (recent / browse / search) + capture sheet; read-only notes
  VaultIntents.swift        "Capture to Fuchikoma" App Intent: Action Button / Siri / lock screen, offline
VaultCore/                  Swift package: SQLite+FTS5 store, manifest set-diff sync, capture outbox
  Sources/VaultCheck        store/sync/outbox checks against a URLProtocol stub (`swift run VaultCheck`)
  Platform.swift            UIKit-only bits (background task, haptics), guarded with #if
InkwellCore/              Swift package: Models, Parsers, Bodies, Api, Config
  Sources/CoreCheck         payload-fixture checks (`swift run CoreCheck`) — CommandLineTools has no XCTest
```

## Gestures

**dtd** — swipe right all the way completes (a variable habit asks for its
value first; `/api/done` is idempotent by id so a repeat can't double-credit).
Swipe left: ▶ start · 🗓 +1d ·
⏰ delay (remaining 地支 blocks today + 10/30/60m). Header **+** adds a task.
Pull to refresh. A failed completion/delay puts the row back with a persistent
retry toast; `/api/done` is idempotent by id, so a retry can never double-credit.

**janus** — swipe right: plain entry → log 分 (full swipe allowed; the server
ledger makes it idempotent), running entry → stop + log, calendar event →
convert to a Toggl entry, gap → fill sheet (all three reveal-then-tap). Swipe
left on an entry: full swipe → resume; reveal → edit · split (one sheet:
desc/time/project + split ▲/▼) · delete (confirmed; not running/logged).
Already-logged rows are inert on the right. Every write draws its effect when
the gesture fires (`OptimisticEdit` in InkwellCore, 2026-12-15: ✓ on log, the
timer card on start / stop, the row gone on delete) and takes it back if the
server refuses; writes go out one at a time, in order, and the reload after
them paints the lite pass (~0.25 s) before the full one. Rows show 分 only when recorded. Header **+** starts something "now".

**janus Neon tabs (2026-12-12)** — a chip strip under the header: janus, then
every Neon sheet (the TUI's ^T tabs). A sheet replaces the timeline with a web
view on the server's `/neon?embed=1&tab=<sheet>` page (`NeonTabs.swift`;
layout lives in `tools/janus/neon_mobile.py`, so it changes without a rebuild).
Tap the chosen chip again to reload. Tailnet-only, like the rest of janus.

Header: 分 total for the tab, then the endpoint or the last error on the
second line (a wedged tailnet must not look like an empty day).

## Build / install

Prereqs (one-time): Xcode from the Mac App Store; an Apple Developer Program
membership if you want the install to outlive 7 days (free Apple ID = 7-day
provisioning, re-plug weekly; paid = 1 year per install, 90 days per
TestFlight build); Developer Mode on the iPhone (Settings › Privacy & Security);
and **network pairing** enabled once (see below) so reinstalls go over the air.

**Wireless install is the default (2026-10-22).** The install targets the phone
by its stable UDID, which `devicectl` reaches over Wi-Fi / Tailscale once the
device is network-paired — no cable. One-time enablement: cable the phone in
once, open Xcode › Window › Devices and Simulators, select imago-c, and tick
**"Connect via network."** After that the phone only needs to be unlocked and
on the network; the cable is never required again.

**From an Ix session (2026-11-08):** `echo dtd > ~/files/i447/ios-deploy-trigger.txt`
(space-separated schemes) and read `~/files/i447/ios-deploy.log` until `deploy done`.
Syncthing carries the trigger to Straylight, where `com.jm.ios-deploy-sync`
(installed once by `scripts/install-ios-deploy-sync.sh`) runs `deploy.sh` in the
GUI session. Needed because inbound ssh to Straylight is blocked since 2026-10-28.
`noop` is a reserved word, not a scheme (2026-11-17): write it to park the trigger,
because the installer kickstarts on any non-empty trigger and a stale scheme redeploys.

**Must run in a GUI login session on Straylight** (Terminal.app, or Screen
Sharing) — not SSH. `codesign` needs the unlocked login keychain; over SSH it
fails with `errSecInternalComponent` (compile/provisioning succeed, only the
signature can't be produced).

```
brew install xcodegen            # already on Straylight
cd mobile/inkwell-ios
xcodegen generate                # writes Inkwell.xcodeproj (three schemes)
# team is pinned in project.yml; DEVICE is imago-c's stable UDID (over the air).
DEVICE=00008160-000435C93EE00036   # `xcrun devicectl list devices` to confirm / re-pair
for s in dtd janus Inkwell; do     # one app only (e.g. a janus change): for s in janus
  xcodebuild -project Inkwell.xcodeproj -scheme $s -destination "id=$DEVICE" \
    -allowProvisioningUpdates -derivedDataPath build/DerivedData build
  xcrun devicectl device install app --device $DEVICE build/DerivedData/Build/Products/Debug-iphoneos/$s.app
done
# free Apple ID: profiles expire after 7 days → rerun the loop
# cable fallback (device not network-paired yet): plug in, same commands —
#   DEVICE=$(xcrun devicectl list devices | awk '/connected/{print $3}' | head -1)
```

Checks without Xcode: `cd InkwellCore && swift run CoreCheck` (parsers and
request bodies against captured server payloads), `cd VaultCore && swift run VaultCheck`
(offline store, FTS, outbox, sync loop against a stubbed server), and a macOS
typecheck of the UI:

```
swiftc -typecheck -I InkwellCore/.build/arm64-apple-macosx/debug/Modules \
  -I VaultCore/.build/arm64-apple-macosx/debug/Modules App/*.swift
```

## Neon Watch (Apple Watch, 2026-12-07)

Port of the Wear OS app (`../neg1n-watch/wear`). Watch-only app `neonwatch`
(com.mckay.neonwatch, watchOS 10+) plus complication extension
`neonwatchWidgets`; NOT embedded in dtd, so iPhone deploys never need the
watchOS SDK or a watch provisioning profile. It talks to Ix itself over the
Funnel: `GET /api/watch` (status + 分 + hcb + hcmp in one call), `POST
/api/neg1n/complete` (ritual swipe, prayer `ص:<ms>` / `ص:<ms>=<n>`), `POST
/api/neg1n/goal`. Token: device `neg1n-applewatch` in `~/.config/neg1n/tokens.json`,
secret `~/files/i447/secrets/neg1n-applewatch.token`, baked in by deploy.sh as
`Watch/Shared/WatchSecrets.swift` (gitignored).

- `NeonWatchCore/` pure logic + tests (`swift test`; on Ix add
  `-Xswiftc -F/Library/Developer/CommandLineTools/Library/Developer/Frameworks`
  plus matching `-Xlinker -F/-rpath`). Nudge cadence: `NudgeLogic.intervalMinutes`
  (20: +0…+100 in each block), pre-scheduled Time Sensitive local notifications,
  re-planned on every refresh; stale after `NeonConfig.freshWithin` (20 min).
  Since 2026-12-26 a nudge counts only what the wrist can finish
  (`NudgeLogic.wristTags`: prayer and -1g) and goes quiet once both are done;
  the ritual list and complications still count all five. Tapping a nudge
  opens the nudge page: did prayer, start -1g, delay. Delay sets the current
  block's own interval (`NudgeLogic.Delay`, kept in SharedStore, next block is
  back to 20) and rides to Ix as `delay_min` / `delay_block` in the diag report.
- Complications: -1n (bars / gauge, tap → ritual list), 分 today (gauge /1440),
  hcb (text, negative-safe), صلاة (tap → +1 and set stepper).
- Trigger verbs: `watchbuild` (simulator build + tests, log tail in
  ios-deploy.log, full log `build/neonwatch-build.log`); `watch <udid>` (device
  build + devicectl install).

## Vault tab (2026-10-19)

The phone holds the subset declared in `vault/z_meta/phone-subset.md` (~9k
notes, 24 MB) in SQLite; reads and search are local and instant. Sync on
foreground is one `/manifest` request with `If-None-Match` (a 304 when nothing
changed), then a full set-diff: changed files are fetched 6 at a time with a
sha check, deleted files drop out. Captures never edit existing notes: the
pencil (or the App Intent) writes to a local outbox, and the next sync POSTs
each one to `/drop`, which files it as `z_ibx/phone/<stamp>-<id4>-<device>.md`
for `/notes` to route. Setup: long-press the header → paste the device token
(`ssh ix 'cd ~/i446-monorepo/tools/vault-mobile && python3 server.py token imago-c'`).
v1 renders notes as plain monospaced text; wikilinks are listed under the body
and resolve locally ("not on phone" for anything outside the subset).

## new-notes editing (2026-10-20/21)

new-notes is the root screen and a real editor. Edits save locally as you
type and reach ix as one full-text `put` carrying the sha of the server
version the buffer derives from (the editor owns that base; the store row
under it is rewritten by syncs). If the file moved on meanwhile (desktop
edit, `/notes` clear) the server three-way merges against its snapshot of
that base (`tools/vault-mobile/merge3.py`), archives its pre-merge copy, and
returns the result; the phone adopts it as soon as the editor is clean. A
put whose base is the device's own last write is a plain successor (typing
across a round trip never conflicts with itself). Pull down on the editor to
refresh: a dirty buffer is flushed first, then the note is reconciled. A
sync requested while one runs queues one follow-up pass instead of being
dropped (the 2026-10-21 bug: a put sat unsent for hours).

## Server-side contract notes (2026-10-19)

- `/api/done` returns `{ok, already:true}` for an id already in
  completed-today instead of re-running did-fast (phone locked mid-POST → retry).
- `/api/where` honours `X-Forwarded-For` from loopback, so the where beacon
  works through `tailscale serve`.
- janus `mobile.py` runs `threaded=True` so a 45 s `/api/log` no longer blocks
  `/api/timeline`.

## Next (native-only wins, each needs the paid developer account)

- Live Activity / Dynamic Island for the running Toggl timer (`Text(timerInterval:)`;
  stopping it from the desktop needs an APNs push from Ix with a .p8 key).
- Lock-screen widget: today's 分 (refreshes on iOS's schedule; stale when the
  tailnet is dormant).
- App Intents: "Hey Siri, did 0t" → `/api/done`.
