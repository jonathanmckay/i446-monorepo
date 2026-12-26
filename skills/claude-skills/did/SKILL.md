---
name: "did"
description: "Mark habits or tasks as done. Supports multiple items separated by comma/semicolon. Writes to 0₦ (habits) or 0分 (Todoist tasks), completes in Todoist. Usage: /did <habit> [time], <habit2> [time2] [yesterday|M/D]"
user-invocable: true
---

# Mark Habit Done (/did)

Write to Neon spreadsheet + close Todoist task. Daemon write recipes (`lib/neon/excel.py`, journaled) are in `applescript-ref.md` (same directory); read that file when you need one.

## Excel host

All Neon writes go through the excel-http daemon on **Ix** (Mac Mini, Tailscale). Since 2026-12-19 it writes the Neon book on Ix (`lib/neon/book`: seed + ledger; v12.2 was retired 2026-12-19 and Excel is closed); nothing needs Excel open.

**Preferred path:** the `neon.excel` Python client at `~/i446-monorepo/lib/neon/excel.py`, which talks to the `excel-http` daemon on ix (`localhost:9876`). Cuts per-lookup latency from ~2s to ~30ms. When the daemon cannot be reached the write fails (`daemon_unreachable`) and nothing is written: there is no ssh+osascript fallback since 2026-11-29. When Excel is not answering the reply is `queued` (`excel.is_queued(resp)`), which counts as saved. On any other failure, stop and report.

```python
import sys; sys.path.insert(0, "/Users/mckay/i446-monorepo/lib")
from neon import excel, cols
excel.append("0分", cols.domain_col("0分", "i9"), date="4/29", value="+10")
```

**No raw AppleScript writes.** Never write a Neon cell with `osascript` / `ssh ix osascript`, even as a one-shot: it bypasses the ledger and fails that day's strict check (2026-11-26, hcbi!Y). If a write fails, report it and stop. Raw AppleScript is for reads only.

**Column letters:** never hard-code. `~/i446-monorepo/config/neon-cols.json` is the source of truth (regen via `~/i446-monorepo/scripts/regen-neon-cols.py`). Use `cols.col(sheet, header)` or `cols.domain_col(sheet, domain)`.

If `ssh ix` fails (timeout/unreachable), warn the user — this is a degraded state. Set terminal orange via `~/i446-monorepo/scripts/term-color.sh orange`.

## Execution Model

**Fast path (registry-resolved 0n / 1n+ habits):** run the runner directly, no agent. Most /did calls hit this path:

```bash
python3 ~/i446-monorepo/tools/did/run.py "<input>"
```

The runner:
1. Calls `route.py` for routing decision
2. If `step == 0n` or `1n+`: writes Neon, closes Todoist, optionally creates Toggl entry (for `HHMM-HHMM` time ranges), updates `completed-today.json`, prints one-line confirmation. Exit code 0.
3. If `step == unknown`: exits with code 2 (defer to agent)

**Latency:** ~3-5s per call (was 60-90s when agent-mediated). Most of that is Excel writes.

**Slow path (one-off Todoist tasks, variable tasks):** when `run.py` exits with code 2, dispatch the background agent for Step 5 (Todoist word-overlap match) or Step 6 (variable). The agent is needed here because matching a free-form input against the full Todoist tree requires the LLM.

To process a `/did` with arguments:

1. Invoke `run.py` directly (fast path). If it exits 2, fall back to launching the background agent.
2. **Background agent** (only when run.py defers): handle Step 5 (Todoist match) or Step 6 (variable task), then refresh cache + update completed-today. Report results when done.
3. Confirm the write in one line (e.g. `hiit → 1 (today) ✓ verify=1.0 + todoist closed`).

## No-args Mode

When `/did` is called with **no arguments**:

1. **Read Toggl cache** at `~/.claude/skills/tg/cache.json`. If no timer running, output `No timer running.` and exit.
2. **Stop the Toggl timer** via `python3 ~/i446-monorepo/mcp/toggl_server/toggl_cli.py stop`. Update the tg cache (`running: null`). Parse the stop output to extract duration in minutes. If the stopped entry carried an explicit value tag (`#-1`/`#-2`/`#-3`), `stop_timer` has already credited its minutes to that tag's 0n column (媒分; see `mcp/toggl_server/tag_credits.py`, 2026-09-16) and the output carries a `Credited: #-2 +29m → 0n` line — echo it in the confirmation, do not credit again. Apply the d359 bump (Step C) to the stopped entry's tags, same logic as `/tg stop`, scan for `d359/<slug>` and update `last_contact` in the matching d359 file.
3. **Check for /do session.** Read `~/.claude/skills/do/active.json`. If it exists and is valid:
   - The task is a variable-point activity started by `/do`.
   - Points = duration (minutes) from step 2 **+ `start_bonus`** from active.json (0 or absent for plain variable tasks and 一起饭, whose base 15 did-fast adds itself; 5 for xk20s/xk22s).
   - Route as `/did <points_task> <points>` where `points_task` comes from `active.json` (fall back to `task` for old sessions without the field).
   - After success, delete `active.json` to clear the session.
   - Done (do NOT use the raw timer description as input).
4. **Standard path (no /do session).** Use the timer description as the /did input. Strip Toggl-specific prefixes/noise, then route through the normal /did pipeline (Steps -2 to 6) as if the user had typed `/did <description>`.

This lets the user finish a task in a single flow: `/did` → stop timer → mark done.

## Parsing (Steps -2 to 0.5)

### 分 log form (2026-09-18): `+N @domain note` / `-N @domain note`

An item whose FIRST token is a signed number (`+90 @m5x2 monthly sync`,
`-15 @m5x2 late fee`) is a bare **分 log**, not a task completion. Pass it
to did-fast verbatim; it detects the form itself:

- points (signed) go to the domain's 0分 column for today (or the trailing
  `M/D` / `yesterday` date), `@domain` resolved via `LABEL_TO_0FEN`;
- the note lands ONLY in the 分 log: the neon ledger `src` (`did <note>`)
  and `completed-today.json` — **no Todoist match, no posthoc card, no
  Toggl timer stop, no ritual routing**;
- negatives are allowed and written as `-15`, never `+-15`;
- a bare domain code as the whole note also works: `-10 0g` docks the 0g
  column (Q), `+5 i9` credits i9 — the code is resolved via `LABEL_TO_0FEN`
  before any habit/Todoist matching, so `0g` here never completes the 0g
  habit;
- otherwise no domain → did-fast returns `needs_agent`; resolve the domain
  from the note (e.g. a property code → `m5x2`) and rerun with `@code`.

Janus accepts the same text directly in its input line (routed to did-fast,
never tg-fast), so it needs no LLM round-trip. Multiple items separated by
commas are fine as long as every item is in this form.


**Date:** Last token `yesterday` or `M/D` → strip and set `targetDate`. Default: today (M/D format).

**Split:** `,` or `;` → separate items, process each independently.

**Aliases:** `stats m5x2`→`stats m5x2`, `wake up`→`起`. (`math` is a teaching session, not an alias; the `问学` and `qft` columns were retired 2026-11-24.)

**Split habit:** `bigs <minutes>` — time with both big kids. `did-fast.py` expands it into two 0₦ writes, splitting the minutes between `xk20` (Theo) and `xk22` (Ren). Odd minute goes to xk20. e.g. `did bigs 26` → xk20 +13, xk22 +13; `did bigs 31` → xk20 +16, xk22 +15. Accepts a time range too (`bigs 1430-1501`).

**Cumulative columns:** `xk20`, `xk22`, `xk26` — add to existing value instead of overwriting.

**一起饭** (2026-10-24) — routes to Step 1n: each meal adds **+15** to its 1n+ week cell, and today's 0分 xk column gets base + minutes written as two terms (`+15+30`), so the 15 flows to the day from the 1n habit and the minutes land on the day directly. `did-fast.py` `BASE_IN_CELL_1N` / `run.py` `_BASE_IN_CELL_1N`.

**@project override:** `@code` token → set `projectOverride`, strip from item.

**Quick task (2026-11-01):** `+10 Neon off ledger (5)` typed into janus (desktop or phone) means "I did this for the last 5 minutes and it is worth 10分": did-fast turns it into a completion over now-5..now (Toggl entry, posthoc Todoist record, completed-today) and credits the 10 to 个, or to `@code` if one is typed (`+10 @i9 read COD deck (12)`). It is how JM adds an ad-hoc task without touching Excel. Without the trailing `(M)` a leading `+N` stays the ledger-only 分 log; a leading `-N` is always a log.

**Multi-domain split (2026-11-01, `lib/fen_split.py`):** `[N] @code [N] @code` on the /did input or in the task's own content credits each share to its own 0分 column: `did mock WAU tree [30] @h335 [10] @i9` → +30 to h335's column, +10 to i9's. Each `[N]` binds to the `@code` directly after it; a bare `[N]` takes the task's own label; only the first code is a Todoist label. A lone `[N] @code` is NOT a split (it stays today's points + project override, which is what mobile janus sends as `[total] @project`); when that typed total equals a split task's own total, the task's split is kept. Shares are merged per column (i9 + i447 both → R) so the daemon's idempotency key never drops one. `--tmrw` on a split task credits exactly the shares it deducts, walking the pairs in order. Editing the points to a single `[N]` collapses the split. did-fast's JSON reports the other columns under `0fen.extra` (undo-fast strips them too). Always hand a split to `did-fast.py` (run.py's one-off path handles it as well).

**Time range:** `HHMM-HHMM` pattern → extract start/end, compute duration as `[time]`, set `hasTimeRange`.

**Defer (partial completion):** `--tmrw`, `--tomorrow`, `--Mon`, `--Jun 15`, etc. at the end of an item → log points to 0分 but do NOT close the Todoist task. Instead, reschedule it to the defer date and deduct claimed `[N]` points from the task's total. Example: `/did xbox analytics [10] --tmrw` logs 10 pts, reschedules to tomorrow, updates task from `[30]` to `[20]`.

**Block override (2026-09-16):** a bare trailing 地支 glyph (`卯辰巳午未申酉戌亥`, standalone token only — same rule as `/todo`'s block glyph, never pulled out of a word that merely contains one) → credit this completion's points to that block's `0分!G:O` cell instead of the default (whichever block is still live when did-fast.py runs). Example: `did 1 kids nature 巳` logs the points as normal but attributes them to 巳 even if run during 未. No glyph = unchanged default behavior. Naming the **current** block is a no-op (already where it'd land); naming a **future** block is rejected with a warning, not silently misapplied. hcbi-routed habits (e.g. `bball`) can't take a block override — their points reach `0分` through a formula, not an appendable cell. See `resolve_block_credit()` in did-fast.py for the exact locked/current/future mechanics.

## Routing (Step 0)

**Always run the dispatcher first.** Do not re-implement the matching logic in prose — it lives in code:

```bash
python3 ~/i446-monorepo/tools/did/route.py "<input>" [--target-date M/D]
```

The dispatcher emits JSON with the routing decision. Use its output directly:

| `step` field | Meaning | What to do |
|--------------|---------|------------|
| `"0n"`       | Registry-resolved 0₦ habit | Steps 1–4 using `neon_col`, `neon_sheet`, `domain`, `todoist_label`, `toggl` from JSON |
| `"1n+"`      | Registry-resolved 1n+ habit | Step 1n using `neon_col` (1n+ sheet), `domain`, `fen_col` for the 0分 append, `todoist_label` |
| `"unknown"`  | Not in registry — one-off | Fall through to **0.3** (Todoist word-overlap) and **6** (variable). The dispatcher's `hint` field will say so. |

The dispatcher has already:
- handled aliases (`stats m5x2` → m5x2-stats, `wake up` → 起)
- stripped `@project` overrides into `toggl.project`
- stripped `[N]`/`(N)`/`{N}` annotations from the routing query
- resolved live column letters via neon-cols.json (so writes go to the right place even after a column reshuffle)

If `step == "0n"` and target_date is past, treat as Step 6b (posthoc) instead of Steps 1–4.

### Fallback paths (only if `step == "unknown"`)

3. **Todoist match** (word overlap ≥0.6 across ALL pages, paginate with `next_cursor`) → Step 5. For one-off Todoist tasks (build-order goals, posthoc, ad-hoc adds).
4. **No match** → Step 6 (variable task).

Word overlap: tokenize both sides (lowercase, strip `[N]`/`(N)`/stopwords, **strip apostrophes and punctuation** so `mother's`→`mothers`, `don't`→`dont`), ratio = query words found in task / total query words. ≥0.6 matches. Tie: highest ratio. 0.4 only if exactly one task.

### Registering new recurring habits

If a one-off keeps recurring (you find yourself typing it weekly), register it as a real habit so the dispatcher hits next time:

```bash
~/i446-monorepo/scripts/register-habit.py <id> --name "..." --category {0n|1n+} \
    --neon-header <header> --domain <code> --create-excel-col --create-todoist
```

The `--create-excel-col` flag adds the column to the 0n/1n+ sheet via the daemon. `--create-todoist` creates the recurring Todoist task with the right labels. Registry, Excel, and Todoist stay in sync automatically.

## Step 1–4: 0₦ Habit Flow

**1b. Auto-detect time:** No `[time]` provided → check Toggl today for matching entries (description substring or project code match via /tg shortcode mapping). Sum minutes. No match → `1`.

**2. Write to 0₦:** Use the "Write to 0₦" recipe from `applescript-ref.md` (excel-http daemon via `neon.excel`; never raw AppleScript or local `osascript`).

**2b. N color (0n!AF):** Nothing to do here. `tools/allcolors/allcolors.py --live`, spawned by did-fast after a same-day 0n write, stamps AF the first time 0t and 0l are both done, in either order; a closed day where they weren't both done on the day gets 3000.

**2c. Verify:** Check `verify=` in AppleScript return. Flag `⚠ checksum mismatch` if wrong.

**3. Close Todoist:** Search `0neon`-labeled tasks using **word overlap matching** (same algorithm as Step 0: tokenize both sides, ratio ≥ 0.6). Also search `夜neon`-labeled tasks (evening habits like `hcmc`). **Dash-normalization:** strip ` - ` from both sides before matching. **Alias expansion:** if the habit was resolved via alias (e.g. `math` → `问学`), search for BOTH the original input AND the alias. Close if found.

**3b. Validation gate:** BLOCKING — confirm Step 3 was attempted. If not → go back. This is the most common failure mode.

**4. Report:** `<habit> → <time> (today) [+ todoist] ✓ verify=<value>`

## Step 5: Todoist-only Task

Task found in Step 0. **Build order is the points source of truth, not the Todoist task content** — the user routinely edits annotations in the build order after `/0g`/`-1g` sync, and those edits must be respected.

**5a. Resolve points (do BEFORE writing to Excel) — priority order:**

1. **User-typed annotations on the /did command** win over everything. If the user wrote `[N]` or `{N}` in the /did input, use those values. They override stale build-order or Todoist values.
2. **Build order line.** If the task has label `关键径路` / `#0g` / `#-1g`, find the matching line in `~/vault/g245/5e-1/build-order.md` (same matching algorithm as Step 5b below). If matched, extract `[N]` and `{N}` from that line for whichever annotation the user did NOT type explicitly.
3. **Todoist task content.** If no build-order match, fall back to `[N]`/`{N}` in the Todoist task content.
4. Empty/missing → 0 pts (per "Zero points default" memory).

The user-typed value is final — if they type `[30]` and the build order says `[100]`, write +30, not +100.

**5a-write. Write points to 0分:**

- `[N]` → domain column via `cols.domain_col("0分", domain)` (from `~/i446-monorepo/lib/neon/cols.py`, backed by `config/neon-cols.json`'s `domain_aliases` — never hardcode letters here again; the 2026-04-28 column removal already silently broke a prior hardcoded table, most recently caught 2026-08-13 when a `[20]` write landed in a dead column AA instead of `i9`'s real column R). As of 2026-08-13 the live map is: `i9`/`i447`/`f693`/`f694` → R, `m5x2` → S, `g245`/`infra`/`cc`/`0g` → Q, `hcmc` → U, `hcm`/`hcmp` → V, `hcb`/`hcbp` → W, `xk87`/`xk88` → X, `s897` → Y, `n156` → Z — but treat `neon-cols.json` as authoritative over this list, which WILL drift again.
- `{N}` → **always the `0g` domain alias** (currently column Q — NOT a fixed letter; resolve the same way as `[N]` above, using domain `"0g"`)
- If both `[N]` and `{N}` are present, do TWO sequential writes (one per column).
- If both are 0 / missing, skip the Excel write entirely.

Append via "Append to 0分" template. Close the Todoist task.

**5b. Build order check-off:** If the closed task has label `关键径路` (or `#0g`/`#-1g`), flip the matching line from `- [ ]` to `- [x]`:

- Search `## 0₲` section (before `### 以后的目标`), 2-space indent: `  - [ ] <content>` → `  - [x] <content>`
- Then search `## -1₲` section within any 地支 block (寅/卯/辰/…), 4-space indent: `    - [ ] <content>` → `    - [x] <content>`

Match the line whose bullet content equals the Todoist task content (preserve `(N)`, `[N]`, `{N}` annotations — they're written identically by `/0g` and `/-1g`). If no exact match, fall back to substring match on the bare goal text (strip `(N)`/`[N]`/`{N}` from both sides for the comparison). If still no match, skip silently — don't fail the /did flow.

**5.5.** If `hasTimeRange`, create Toggl entry via `toggl_create_entry` with `dictated=true`: JM stated the range himself, so it must not get the `😈` agent tag (2026-11-24).

## Step C (cross-cutting): d359 last_contact bump

**Runs after EVERY Todoist task close in /did** (Steps 1–4 / Step 5 / Step 1n / Step 6b). Cheap to scan, skip silently if no match.

For each label on the closed task matching `d359/<slug>`:
1. Find `vault/d359/<slug>*.md` (glob — handles `<slug>-d359.md` and `<slug> d359.md` variants).
2. If file exists, update or insert `last_contact: <targetDate>` in the frontmatter.
3. If no file matches the slug, log a one-line warning and continue (don't fail the /did flow).

Convention: `d359/<slug>` labels mark Todoist tasks (and Toggl tags) as outreach for that contact. Same convention used by `/fin` and `/tg stop` for time entries. Slug = d359 filename minus `-d359.md` / ` d359.md` suffix (e.g., `mark-mckay`, `mariah-mckay`).

## Step 6: Variable Task

No 0₦ or Todoist match. Number = **points** not minutes.

1. Infer domain (or use `projectOverride`): social→s897, family→xk87/xk88, health→hcb/hcbp, work→m5x2, tech→i9, media→hcmc, goals→g245. Resolve the actual column via `cols.domain_col("0分", domain)` — do not hardcode a letter (see Step 5a-write note on the 2026-08-13 stale-column bug). Ambiguous → ask.
2. Append points to 0分.
3. Create posthoc Todoist task: `content + " @posthoc @YYYY-MM-DD"`, labels `["posthoc", "<domain>"]`, due `targetDate`. Immediately close it.

## Step 1n: 1neon Task

Matches 1n+ sheet header. Do NOT write to 0₦.

1. Find column + week row. **M.W** is the 1n+ sheet's 4-4-5 fiscal-week label, computed by `lib/neon/weeks.fiscal_week_label(date)` (run.py and did-fast.py both call it; never re-derive it by hand):
   - `sunday = target_date - timedelta(days=(target_date.weekday() + 1) % 7)` (weeks are Sun–Sat)
   - Week `1.1` = the first Sunday on/after Jan 1 (2026-01-04). Sundays fill 52 slots in order; label-months 3, 6, 9, 12 hold 5 rows, every other month holds 4.
   - Examples: Fri Apr 24 2026 → Sun Apr 19 → `4.3`. Sun Mar 29 2026 → `3.5`. Sun Aug 30 2026 → `9.1` (NOT `8.5`). Thu Oct 1 2026 → Sun Sep 27 → `9.5`.
   - Do NOT use "which Sunday of the calendar month" (`(sunday.day - 1) // 7 + 1`) and do NOT use `ceil(day/7)`. The calendar count silently drifts one row after any non-quarter-end month with 5 Sundays (2026-10-01 bug: every 1n+ write from Aug 30 landed one week early).

   **Blank last week fills first** (`lib/neon/week_fill.py`, JM 2026-11-05): a same-day completion lands on last week's row when that cell is blank (explicit 0 = N/A, not blank). Off for past dates, rate cards, cumulative cards, and nails / groceries / 2 hci / 1 kids nature. Points still land on today. did-fast reports it as `filled_prev_week`.

   Read points from row 3. Write points to cell. Use "1n+ write" template.
   - **一起饭**: the week cell gets **+15** per meal (not the minutes); the day gets `+15+<minutes>` in the xk column (see Parsing above).
2. Append cell reference `+'1n+'!{col}{weekRow}` to 0分. Map column via `g245/1-neon-meta.md`, resolved through `cols.domain_col("0分", domain)` (not a hardcoded letter). For 一起饭 → domain xk87/xk88 → 0分 column X (xk), as `+15+<minutes>`.
3. Search `1neon`-labeled Todoist tasks. Close if found. Error if not found (but still complete steps 1–2).

**Habit tag (`TAG_1N_HABITS`, JM 2026-11-19):** `#业写` on any item also earns 业写 for that item's minutes, in the same call: `strategy deck 1955-2145 @i9 #业写 [100]` credits the deck's 100 and runs this step as if `业写 110` had been typed (110 minutes to the week cell, 4/3 × minutes = 147 to the i9 column, weekly card closed, no second Toggl entry). So `[N]` is the task's own value only; never fold the habit into it. Needs a range or typed minutes: a bare timer `/fin` warns and credits nothing, log `业写 <minutes>` then. did-fast does this itself (`tag_habit_companions`); do not add a second 业写 item.

**`#relax` (JM 2026-11-23)** works the same way at 1分/min: `movie with LX 2000-2130 @xk88 #relax [30]` keeps the 30 on xk and adds 90 minutes to the `relax {60}` week cell, +90 to 个, and closes the weekly relax card (any length closes it; the 60 is not enforced). Same limit: `/do movie #relax` then a bare `/did` or `/fin` credits nothing for relax, so give a range or minutes, or swipe it in janus (which appends `, relax <minutes>` itself; did-fast then stands down, one credit).

**Domain tags stack (`DOMAIN_TAG_HABITS` / `XK87_TAG`, JM 2026-12-26, one rule for every entry):** each domain tag pays 1分/min to its own domain on top of the item's own points, whatever the `@project`. `#家` and `#s897` run this step for the minutes (`family` / `s897` week cell, X / 社 column, weekly card closed); `#xk87` has no weekly habit and adds a points-only 1分/min to the xk column, on task and ad-hoc items only. `harry potter 1900-2059 @hcmc #家 #s897 #xk87 [0]` pays 119 three times and nothing to hcmc. A tag naming the item's own domain adds nothing (`@s897 #s897`, `#xk87` on `@xk87` or a kid code). Needs a range or minutes, like the habit tags above. This replaced the 2026-12-06 cases: `@hcbp #xk87` no longer pays s897 unless it is tagged `#s897` too.

## Step 6b: Posthoc Habit

0₦ match + past date. No Neon write. Create posthoc Todoist task (same as Step 6.3 but with labels `["posthoc", "0neon"]`).

## Cache & Tracking

**Task queue:** `~/.local/state/jm/task-queue.json` (canonical path from `i446-monorepo/lib/state_paths.py:TASK_QUEUE`) — `{refreshed, tasks: [{id, content, cat, dueDate}]}`. Categories: `0n` (0neon), `1n` (1neon), `0g` (关键径路). NOTE: the old `~/vault/z_ibx/task-queue.json` is deprecated/deleted — do not read or write it.

**Completed-today:** `~/.local/state/jm/completed-today.json` (canonical path from `state_paths.py:COMPLETED_TODAY`) — `{date, names: [...]}`. Background agent appends completed habit name (lowercase). Date gate: reset on new day. NOTE: the old `~/vault/z_ibx/completed-today.json` is deprecated/deleted.

**Cache refresh** (background agent, after /did work): Query Todoist for 0neon + 1neon + 关键径路 tasks (3 parallel calls, limit 50 each). Build `{id, content, cat, dueDate}` list sorted 0n→1n→0g. Write cache. Update completed-today.

## Notes

- No Excel: the daemon on Ix writes the Neon book. `Neon分v14-export.xlsx` is a read-only view for JM, never a write target.
- AppleScript calls must be **sequential** (race condition on concurrent writes).
- Column headers in row 1, exact match. Date in col C, M/D format.

## Regression tests

| Input | Expected | Must NOT happen |
|-------|----------|-----------------|
| `/did 0g 2` — 0₦ match | Steps 1–4, writes to 0₦ | Must NOT search all Todoist tasks |
| `/did strategy deck 1955-2145 @i9 #业写 [100]` — habit tag | deck +100 to i9, plus 业写 110m in the 1n+ week cell and +147 to i9 (4/3 a minute) | Must NOT need a separate `业写` call, double-credit when `, 业写 110` is also present, or create a Toggl entry named 业写 |
| `/did bigs 26` — split habit | Two 0₦ writes: xk20 +13, xk22 +13 | Must NOT write 26 to a single column or route to variable/Todoist |
| `/did 0l 2 4/1` — past date | Step 6b posthoc | Must NOT write to 0₦ |
| `/did ibx - s897` — Todoist is "ibx s897 [6]" | Step 3 dash-norm matches | Must NOT skip Todoist close |
| `/did ibx i9` — Todoist is "ibx - i9 [20]" | Step 3 dash-norm matches | Must NOT skip Todoist close |
| `/did 30m session with lx` — Todoist has "30m lx session [30]" | Step 0 word-overlap → Step 5 | Must NOT create posthoc duplicate |
| `/did stats m5x2` — Todoist is "m5x2 stats (4) [8]" | Step 3 word-overlap matches despite word order | Must NOT skip Todoist close |
| `/did math` — a teaching session (no 0n column since 问学 was retired 2026-11-24), Todoist is "math with kids (60) [70]" | Priced as a session; word-overlap still matches the card | Must NOT skip Todoist close |
| `/did hiit` then `/did 0l` | completed-today filters hiit from suggestions | Must NOT re-suggest completed recurring tasks |
| `/did 1 xk88` — 1n+ header is "1 xk88" | Step 0.2 matches 1n+ header → Step 1n, closes 1neon Todoist task | Must NOT treat leading "1" as points and route to Step 6 |
| `/did 1 i9` — 1n+ header is "1 i9" | Step 0.2 matches 1n+ header → Step 1n | Must NOT route to Step 6 as "1 point to i9" |
| `/did PTC` — Todoist match "PTC feedback [180]" with label xk87 | Step 5: extract [180] from task, write +180 to 0分 col X (xk87/xk88, via `cols.domain_col`) | Must NOT use 0 pts just because user input had no [N] — always extract from the matched Todoist task. Must NOT hardcode "AG" — that column is dead post-2026-04-28. |
| `/did Use /inbound to keep response times low.` — Todoist task content has no `{N}`, but build order line has `Use /inbound to keep response times low.{30}` (user added post-sync) | Step 5a: extract `{30}` from BUILD ORDER line, write +30 to 0分 col Q (0g domain alias, via `cols.domain_col`), close Todoist, flip checkbox | Must NOT use 0 pts because Todoist task lacks `{30}` — build order is the points source of truth. Must NOT hardcode "AC" — that column is now headered "1₲" (something else), not 0g. |
| `/did 1 hcb` on Fri 2026-04-24 — 1n+ Step 1n flow | Compute M.W from the Sunday starting that calendar week (Sun Apr 19 → `4.3`, row 19). Write to U19. | Must NOT use `ceil(day/7)` (gives 4.4, row 20 = NEXT WEEK). 1n+ column B labels are Sunday-anchored Sun–Sat weeks. |
| `/did 1 hcb` on Thu 2026-10-01 — 1n+ Step 1n flow | `lib/neon/weeks.fiscal_week_label` → `9.5` (row 44). | Must NOT compute calendar week-of-month (`9.4`, row 43 = LAST week). Column B is a 4-4-5 ladder: Aug 30 is `9.1`. |
