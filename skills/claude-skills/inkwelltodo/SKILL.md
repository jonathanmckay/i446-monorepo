---
name: "inkwelltodo"
description: "Pull the iOS / i446 app requests and bugs (dtd, janus, Inkwell, jmdash, jm reads) out of new-notes, file one Todoist task each ([2], @i447), start agents to build them in parallel lanes, then build, commit and deploy the apps (iPhone + Ix servers). Morning kickoff. Usage: /inkwelltodo [--dry-run]"
user-invocable: true
---

# /inkwelltodo — notes → app tasks → agents → deployed

JM jots app requests and bugs in `~/vault/z_ibx/new-notes.md` (and phone
captures in `~/vault/z_ibx/phone/`) under per-app headings: `dtd ios`,
`janus ios`, `inkwell`, `dtd` / `janus` (CLI or web), with numbered items
under each, or under an app marker in angle brackets (`<jmreads>`) with one
request per paragraph. This skill turns them into shipped work. First run:
2026-10-25.

## 1. Extract
- Read `new-notes.md` and every file in `z_ibx/phone/`. An app block starts
  at a line naming an app (dtd / janus / inkwell / dash / vault / jm reads,
  optionally with ios / cli / web). The line is written one of two ways, and
  the way decides what counts as an item and where the block ends:

  | Opening line | One request is | Block ends at |
  |---|---|---|
  | Bare heading (`dtd ios`, `janus`) | each numbered or bulleted item with text | the first paragraph that is not a list item |
  | Marker in angle brackets (`<jmreads>`, `<jm reads>`, `<dtd ios>`; 2026-12-31) | each numbered or bulleted item, and each blank-line-separated paragraph | the next `<...>` marker, app heading, date header (`YYYY.MM.DD`) or labelled block (`d359`, `d358`, `o314`, `iw01`, `f692`) |

  Only a marker naming one of these apps opens a block; any other `<...>`
  is a note to the sorter and stays for `/notes`. Skip empty items (`5.`).
  Ignore everything else (o314, people notes, todos): that stays for
  `/notes`. `/notes` calls this skill first (its Step 1b) whenever the inbox
  holds an app block, so the usual entry point is `/notes`.
- **jm reads items: a change or something to read?** An item that only hands
  over a link ("add this to the list of things to read: <url>") is content,
  not a change to the app. Run
  `python3 ~/i446-monorepo/tools/hcmc/toread-add.py "<url>"` (the `/toread`
  skill), delete the line, file no task, and report it as `📚 <title>`.
  Everything else under the marker is a request. That includes adding or
  cutting a feed source: JM asking is the approval, so it does not wait for
  the weekly thumbs review in `/1hcmc`.
- **Error lines** (2026-12-17). dtd and janus append their own failures:
  `dtd error 12-17 09:41: ✗ edit form exited  (KeyError: 'due'; last action: enter 6j4r…; stderr: …)`.
  A line starting `dtd error ` or `janus error ` is one request by itself:
  a bug to fix in that app. It never opens an app block, so bullets JM wrote
  beneath it are not its items.
  - The text before the two-space `  (` is the error's class; the bracket is
    evidence (task, last action, stderr). Put the whole line in the task
    description. For dtd, the ids in `last action` are Todoist task ids and
    the raw output of a failed completion is in
    `~/.local/state/jm/dtd-unparsed.jsonl`.
  - Name the task `😈 <app>: fix "<error class>" (5) [2]`. `(5)` is JM's time
    to check the fix, not the agent's.
  - **Search before filing.** If an open task already names that error class,
    file nothing: delete the line and add its timestamp to that task as a
    comment. The line is the tools' only memory of an unfixed error, so
    without this check the same bug is filed again each time it recurs.
  - The agent reproduces before it changes anything. If the cause is not in
    the code (a network blip, a sign-in, JM's own input), it changes nothing
    and marks the task ✅ with that finding as the proof line.
- A line starting `autofix ` or `janus needs you ` is already triaged and
  waits on JM: never an app block or a request, even though it names an app.
  Leave it in new-notes untouched (`/notes` Step 1a).
- Image embeds (`![[z_ibx--phone--….jpg]]`, pasted from the phone) are
  usually a screenshot of the bug: open `~/vault/z_asts/<name>` with Read and
  use what it shows. An embed inside or heading an app block belongs to that
  block's items; put the `z_asts/<name>` path in the task description so the
  building agent opens it too.
- Rewrite each item as a crisp task: `<app> <surface>: <request> (N) [2]`,
  N = 10–20 min. Keep JM's meaning; if an item is garbled, give your best
  reading and put his exact words in the task description.
- With `--dry-run`, show the list and stop.

## 2. File + claim
- One Todoist task per item: project `6Crfmq5Pqm2PFQFc` (i447 tools),
  label `i447`, due today, `[2]` value (set 2026-10-25), duration from (N),
  JM's original words in the description.
- Claim each for this session so dtd shows them in progress:
  `python3 ~/i446-monorepo/tools/did/agent_claims.py claim --also "<distinctive words>"`
  (refresh the cache first: `did-fast.py --refresh-cache`).
- Filed means deleted from the inbox (JM 2026-12-12: "when notes are read
  here and put into DTD, they should be deleted from here"). As soon as an
  item's Todoist task exists, remove its line, plus the app heading or
  `<app>` marker and any image embed once every item under them is filed,
  from `new-notes.md`;
  leave the rest intact. An item whose task creation failed stays. This
  holds for any numbered request you file, including one that is about the
  notes flow itself or sits under no app heading: it is an item, not a
  standing instruction (only the file's first line is).
- Re-read `new-notes.md` right before that write and delete by exact line
  match with Edit; never write back the copy read in step 1 (janus, the
  phone and Syncthing append to the file while you work).
- A phone capture in `z_ibx/phone/` whose items are all filed moves to
  `~/vault/z_ibx/archive/YYYY-MM/phone/` (same filename); one that also
  holds non-app text keeps only that text, for `/notes` to route.

## 3. Run agents in lanes, not one per task
Most items touch the same few Swift files (EntryBar/key rows, JanusView,
DtdView), and parallel agents editing one file clobber each other. Group
tasks into lanes by file area and run one background agent per lane
(`Agent`, `run_in_background: true`), lanes in parallel, tasks within a lane
in order. Typical lanes:
- **keys / shared UI**: EntryBar.swift, KeyRow.swift, RefreshableTextEditor.swift, sheet keyboard wiring
- **janus**: JanusView (list, swipes, timer card), JanusStore, TimelineRow in InkwellCore, `tools/janus/mobile.py`
- **dtd**: DtdView, DtdStore, DtdTask in InkwellCore, `tools/dtd/dtd.py`, `dtd_forms.py`
- **Inkwell / vault**: VaultView, VaultTabStore, VaultCore, `tools/vault-mobile/` (all of `server.py` except its `/brief*` functions)
- **jm reads**: ReadsView.swift, ReadsExcerpt.swift in InkwellCore; the desktop page (`tools/personal-dashboard/jmreads.py`, `jmreads_stories.py`, the `/jmreads*` and `/api/reads` routes in `dashboard.py`); the phone API (only the `/brief*` functions in `tools/vault-mobile/server.py`); the feeds (`tools/jmreads-brief/`, launchd `com.jm.jmreads-*`; the Economist brief is `~/code/x953-hcmc0/feed_writer.py`, its own repo, which step 4's worktree commit does not cover); `tools/blocksite/` (the Chrome extension that sends news sites to jm reads)
- **CLI**: `tools/did/dtd.sh`, `tools/tg/janus.py` (run `test_dtd_launch_smoke.py` after dtd.sh edits)

Every agent brief must say: its files and what other lanes own; re-read a
shared file right before each edit and use small exact replacements; compile
with its OWN `-derivedDataPath /private/tmp/claude-501/dd-<lane>`; run
CoreCheck / pytest for what it touched; never write real Excel/Neon/Todoist/
Toggl in tests; **do not commit, deploy or restart services**; run the 3b
end-to-end check until it passes and write the proof note; report per task.
The lead marks ✅ (`agent_claims.py done <todoist id>`) after step 4, once the
proof line is in the description.

## 3b. Validate end to end, and leave a proof note (2026-12-29)
JM: "figure out a way to validate that the fix is in (ideally via CUA or some
other end to end test), run that test, and keep looping until it's done", and
the finished card must link "something I can validate at low cost". Unit tests
passing is not validation. Every lane brief carries this section, and no task
goes ✅ without it.

| Surface | The end-to-end check |
|---|---|
| Web UI (`tools/janus/mobile.py`, dtd web, jmdash) | A throwaway server on a spare port with Toggl / Neon / Todoist stubbed; drive the page in headless Chrome (playwright or CDP); assert the request sent and the re-rendered page; screenshot |
| iOS apps | Simulator build, install and launch with `xcrun simctl`, pointed at the throwaway server; reach the changed screen (XCUITest, or a launch argument that opens it on a fixture); `simctl io booted screenshot` |
| Apple Watch | watchOS Simulator the same way; on the wrist only after `watchtf` |
| CLI / TUI (dtd.sh, janus.py) | Run the real entry point in tmux against stubs; `tmux capture-pane` before and after |
| A self-reported error line | Reproduce the failure in a sandbox first; the same command passes after the fix. No code cause found: the evidence (logs, timestamps) is the proof |

- The check runs against the built change and observes the behaviour JM asked
  for. It fails: fix, rerun, repeat. Report what was observed, never what
  should happen.
- **✅ means deployed to prod** (JM 2026-12-29: "for a task to get the check,
  it should be deployed to prod as well"). Prod is where JM uses it: the Ix
  service restarted on the new code, the app installed on his phone, the build
  on his wrist. After step 4 deploys, rerun the cheap part against the live
  service (a GET, a screenshot of the real page, `devicectl device info apps`
  for the installed build) and put what it showed in the note. Proven but not
  deployed: the card stays 😈 while the deploy is yours to run. When the last
  hop needs JM (a TestFlight install on the watch, which no tool here can see
  or push), mark it `agent_claims.py waiting` (🕐) with that one step named;
  ✅ only once he confirms or the live check shows it.
- A check that cannot be automated (a haptic, a notification on the wrist)
  is named in the note as the one thing JM must try, with the exact taps.
- **Proof note:** `~/vault/i447/proofs/YYYY-MM-DD-<slug>.md` (frontmatter, no
  H1; screenshots in `z_asts/` as `i447--<app>--<what>-YYYY-MM-DD.png`): what
  was asked, what changed in three lines, the steps run with observed
  results, the screenshots, and a "check it yourself in 30s" line. Its
  `obsidian://open?vault=vault&file=i447/proofs/<name>` link is the task's
  proof line (`**MM-DD done:** [proof](...)`, top of the description, per
  `g245/task-style-guide.md`), written before `agent_claims.py done`.

## 4. Integrate, commit, deploy (after ALL lanes report)
1. Build every app target the lanes touched (dtd, janus, jmdash, jmreads,
   Inkwell) once with one derived-data dir; run
   `swift run CoreCheck` (InkwellCore) and the pytest files the lanes touched
   (`tools/dtd`, `tools/janus`, …). Fix integration breaks yourself.
2. Commit only the lanes' files via a worktree on `origin/wip` (never a
   checkout in the shared tree): `git worktree add --detach /private/tmp/<name> origin/wip`,
   copy the files in, commit (attribution trailer), `git push origin HEAD:wip`,
   `git worktree remove`. Check `git diff origin/wip -- <file>` first so you
   only ship the lanes' hunks.
3. iPhone: `echo "dtd janus Inkwell jmdash jmreads" > ~/files/i447/ios-deploy-trigger.txt`
   (Syncthing → Straylight's `com.jm.ios-deploy-sync`, `scripts/install-ios-deploy-sync.sh`;
   works from Ix with no inbound ssh), then read `~/files/i447/ios-deploy.log` until `deploy done`; only list the apps
   that changed. "device not able to fulfill usage assertion" = the phone is
   locked: ask JM to unlock and retry. A dropped connection: retry once.
4. Web/servers on Ix (only if their files changed):
   `ssh ix 'launchctl kickstart -k gui/$(id -u)/com.jm.dtd'` (dtd web + phone API),
   `ssh ix 'launchctl kickstart -k gui/$(id -u)/com.jm.janus-mobile'`; smoke
   `curl -s localhost:5560/api/tasks | head -c 200` / `:5561/api/timeline?lite=1`.
   jm reads has two servers: `com.jm.dashboard-personal` serves the desktop
   page (smoke `curl -s localhost:5558/api/reads | head -c 200`) and
   `com.jm.vault-mobile` serves the phone app (smoke
   `curl -s -o /dev/null -w '%{http_code}' localhost:5571/brief`; 401 without
   the token means it is up). Both import `tools/jmreads-brief/`, so a change
   there restarts both. A `tools/blocksite/` change reaches Straylight by
   Syncthing but runs only after the extension is reloaded in each Chrome
   profile: that step is JM's, so the task goes 🕐 with it named.
5. Terminal dtd picks up dtd.sh changes on restart: `echo local >
   /tmp/ix-tui-dtd-<wrapper pid>.switch` then POST `abort` to its fzf port
   (see the ix-tui wrapper); janus restarts itself on Ix when idle.

## 5. Report
One line per task (✅ / needs-device / blocked + why), the commits, what was
deployed where, and anything JM must test on the phone. Leave the tasks for
JM to complete in dtd (✅ = agent thinks it's done).
