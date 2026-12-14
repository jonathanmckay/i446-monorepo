---
name: "1-i446"
description: "Weekly vault-health review. Runs the rule set in tools/vault/vault_health.py (singleton folders, duplicate note names, vault-wide style: ASCII kebab filenames and short one-language titles, Toggl entries store freshness and last-7-days coverage, Syncthing, git autopush, GitHub contributions (pushes on GitHub and counted on the default branch), skills backup, OneDrive Neon parity, Time Machine, Ix memory leaks (reboots, jetsam/panic/Chrome hang reports, Chrome restarts and extra Chrome instances, Chrome footprint and swap peaks), the AppFolio lease countersigner on Ix (daemon alive, 2FA session proven within 2 days), meta-work share of Toggl hours (reporting only), skills not yet linked to a dtd card, skills unused for 60 days suggested for retirement, 7-day alert sink, Downloads files queued by tools/triage that share a name but differ in content), auto-fixes what is safe (Syncthing rescans), writes z_meta/YYYY-MM-DD-1-i446.md, and then walks the review items with you one numbered decision at a time. It also runs the two automatic weekly habits, /1-2g and /1-1n, and closes their cards. Usage: /1-i446"
user-invocable: true
---

# /1-i446 — weekly vault health

The review is the recurring weekly card `1 i446 (20) [15]` (every Saturday,
i447 project). The Saturday 04:40 cron on Ix runs the same script and refreshes
that card's description with the review items (dtd's agent gesture on the card
opens Claude with the list); it never closes the card, JM completes it in dtd. Running this skill by
hand does the same thing interactively, from whichever machine you are on
(off-Ix runs reach Ix over ssh for the pusher-side checks).

## Steps

1. Run it and show the summary table:
   ```bash
   python3 ~/i446-monorepo/tools/vault/vault_health.py
   ```
   Then print a `| # | Check | Status | What it checks |` table from the
   report it names (`~/vault/z_meta/YYYY-MM-DD-1-i446.md`): every check
   numbered and carrying its ✅/⚠️/❌ icon (user request 2026-10-17), and a
   last column saying in one short phrase (about ten words) what the check
   looks at, condensed from the report's own "What it checks" column (user
   request 2026-11-21: "it's easy for me to forget"). Never drop that
   column, also when every check is ok. Say what was auto-fixed. Review
   decisions below refer to checks by that number.
2. Run the two automatic weekly habits (JM 2026-12-14: "I like folding them
   in. Leave them as weekly habits that can self-close"). Neither needs a
   decision, so they go before the review walk, `/1-2g` first:

   | Habit | Do | Close its card |
   |---|---|---|
   | `/1-2g` | its Steps 1 to 5 (audit, apply, change table) | `python3 ~/i446-monorepo/tools/did/run.py "1 -2g"` |
   | `/1-1n` | its Execution section (report, the four appended sections) | `python3 ~/i446-monorepo/tools/did/run.py "1 -1n"` |

   - Read each skill's SKILL.md and follow it; do not restate its rules here.
   - The close command is the whole of the closing step. **Never run
     `agent_claims.py release` inside `/1-i446`**: a bare release drops every
     claim this session holds, the `1 i446` card's included, and that card is
     JM's to complete.
   - `run.py` refuses a second credit: `already done this week ... no credit`
     means the card was closed earlier in its cycle. Say so and move on.
   - Report one line per habit under the health table: tasks updated for
     `/1-2g`; the report's `obsidian://` link and a two-line read for `/1-1n`.
   - A failure in either is named, leaves that card open, and never blocks
     the vault review.
   - Both cards pay their 分 through 2027-12-31 (JM 2026-12-14). On the first
     run after that date, do the work but do not close either card; add one
     review item instead: retire the two cards and keep the work, or renew.
3. Walk the review items **ten at a time, as one table** (user request
   2026-11-14; prose lists of options are too slow to parse):
   `| # | Item | What it is | (a) recommended | (b) | (c) |`, one row per
   decision, each cell a short phrase. Nothing else around it but a one-line
   reply format (`1a 2a 3b ...`). Do not move, delete or rename anything until
   JM answers each number.
4. Apply the answers. For singleton folders: flatten (prefix + move up), merge
   into the canonical doc, delete, or record the folder in
   `singleton-audit.py`'s `EXCLUDE_PREFIXES` as a confirmed exception. For
   duplicate note names: merge into one canonical note (carry over any
   unique lines, then repoint the bare `[[name]]` links listed), rename one,
   or add the name to `vault_health.py`'s `DUP_NAMES_OK`. For the style
   check (filenames not ASCII kebab, Arabic / bilingual / long titles; rules
   in z_meta.md › Style Guide): it is one decision per rule, not per file:
   fix a batch now (rename + rewrite links, shorten titles, move scripts to
   `aliases:`), leave the rest for next week, or record a path in
   `vault_health.py`'s `STYLE_OK`. Never rename across the vault without
   rewriting the links in the same change. For
   sync/backup findings: fix what he approves; if a fix is not something a
   script should own, file a Todoist task instead.
5. Re-run the script. Zero review items writes "all clear" to the card; complete it in dtd.

## Rules

- Auto-fix stays limited to what the script already does (a Syncthing rescan).
  A stuck git rebase, a missing Time Machine destination, a broken OneDrive
  mirror are decisions, not fixes.
- Toggl store (`check_toggl_store`, 2026-10-21): fails when `~/vault/i156/toggl.sqlite`
  is missing, its last completed sync is over 36 h old, any of the last 7
  full days has no entries, a sync window in the last 14 days was marked
  incomplete, or the dashboard export lags the store. Fix on Ix: `python3
  ~/i446-monorepo/tools/toggl-db/toggl_db.py sync --days 14 --export`, then
  `status` / `verify --days 7`; a stale copy here with a fresh store on Ix is
  a Syncthing problem, not a Toggl one.
- Ix memory (`check_ix_memory`, 2026-11-03): reads a 7-day summary from
  `tools/vault/ix_mem_sample.py --summary`, fed by a `*/15` Ix cron sample in
  `~/Library/Logs/ix-mem.jsonl` plus `/Library/Logs/DiagnosticReports`. Jetsam
  or kernel panic = fail; a reboot, a Chrome restart (new main pid), a Chrome
  `.diag` hang report, an extra Chrome instance with a non-default
  `--user-data-dir`, Chrome footprint ≥ 6 GB or swap ≥ 90% = warn. Known
  automation profiles (Playwright, lease_signer's `appfolio_browser_state`) are
  listed, not flagged. The review question is which spawner to fix: name it
  from the instance's parent pid / user-data-dir, file a task, don't kill
  processes from the review.
- launchd (`check_launchd`, 2026-11-21): reads `launchctl print gui/<uid>` on
  Ix and flags any `com.jm.*` agent that is stopped with a non-zero last exit
  (a running agent restarted with -15 is fine; no readable rows = warn, never
  ok). The review question per agent: fix the program, or unload it
  (`launchctl bootout gui/$(id -u)/<label>`, then move the plist aside). A
  deliberate exception goes in `LAUNCHD_OK`.
- Daily, not weekly (`tools/vault/daily_watch.py`, 2026-11-21): a dead inbox
  counter, an inbox badge failing on two consecutive daily runs, and dtd
  claims idle 7+ days are written to `z_ibx/alerts.jsonl` every day while
  they hold, so they reach this review through the `alerts` check. Dismissing
  one hides it only up to that date; if it is still true it is back next week.
  Stale claims are never auto-released: resume the thread (`cc <title>`) or
  release it.
- Meta-work (`check_meta_work`, 2026-11-24, jm-ai-risks risk 4): one
  reporting row, i447 + infra hours as a share of waking Toggl hours over 8
  trailing 7-day windows ending two days back (the cron runs before the Toggl
  sync). Never a review item. Read the number out with the table; it warns
  only once `META_CAP` is set and exceeded.
- Skill pruning (`check_skill_prune`, 2026-11-24, risk 3): up to five skills
  with no slash command, Skill call or attribution in 60 days of Ix's Claude
  transcripts, oldest first, plus retired skills that are live again. One
  decision each: retire (`git mv` the folder into
  `skills/claude-skills/_archive/`, and remove it on the other Mac if it
  comes back) or keep (add the name to `skill_keep` in
  `z_meta/1-i446-dismissed.json`). Skills whose tools run outside Claude
  (`/ibx`, `/-2n`) look unused here: keep them. Never retire one unasked.
- New rules go into `vault_health.py` as a `check_*` returning a `Finding`;
  set `review=True` only when JM has to decide something.
