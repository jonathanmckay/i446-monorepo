---
name: "d"
description: "Tie this session to a dtd task (→dtd): moves it to the top of dtd with a live spinner while you work, then does the request. No match in dtd = it creates the task first, then claims it. Bare /d picks (or creates) the task for what this thread is accomplishing. Usage: /d [<task>[: request]] | /d new <task>[: request] | /d off"
user-invocable: true
---

# /d — attach this session to a dtd task (short form of /claim)

- `/d <task>[: request]` claims the matching dtd task; if NOTHING matches it
  creates `<task>` in Todoist (due today) and claims that (default since
  2026-10-06).
- `/d <code>[: request]` (2026-11-15) claims the dtd row that leads with that
  code: the dim two letters (or one Chinese character) at the left of every
  row, e.g. `/d ii` for `ibx i9`. dtd keeps a task's code stable and publishes
  its map to `~/vault/z_ibx/dtd-codes-<host>.json`, so the code means the row
  JM is looking at whichever host his dtd runs on (`lib/dtd_codes.py`). A
  request follows the code with or without a colon (`/d ii: clear it`,
  `/d ii clear it`; 2026-11-23). Without the colon the first word counts as a
  code only when a running dtd published it, the line has no `[N]` or `@label`
  (that is a new task's name) and the whole line is not itself a task's name;
  the hook line then says `Matched by the leading dtd code`. If two dtds drew the code on
  different rows the hook answers `ambiguous`; if no row has it, nothing is
  claimed and no task is created. `/claim <code>` and `done <code>` take it too.
- `/d <description>[: request]` (2026-12-08), literal angle brackets as in
  `/d <mid cycle feedback>`: JM is sure an existing task fits but isn't naming
  it. The hook claims nothing and never creates; its line
  (`[claim hook] fuzzy /d <...>`) lists every open task with ids. Pick the one
  that IS the described work (paraphrase, people, deliverable) and run
  `python3 ~/i446-monorepo/tools/did/agent_claims.py d <id>` (`dt <id>` for
  `/dt`, as the line says), then confirm `😈 claimed: <task>` and do the
  request. Two equal fits → show them numbered and ask. None fits → say so,
  list the 3 closest; never create.
- `/d <N>` (2026-10-24) still resolves an old row number against this host's
  latest render (`~/.local/state/jm/dtd-order.json`), but dtd no longer
  displays numbers; prefer the code.
- `/d new <task>[: request]` always creates `<task>` in Todoist (due today; an `@code`
  token becomes its label), then claims it, so work that isn't in dtd yet
  still shows up there as underway.
- `/d off` releases.
- `/d <task>` also starts the claimed task's Toggl timer **if no timer is
  running** (2026-11-30); a running timer is left alone. The hook line says
  which: `No timer was running; Started: ...`, `Timer left running: ...`, or
  `Couldn't check Toggl (...)` (quota or network; the claim still held). Bare
  and ambiguous `/d`, `/claim`, auto-claim and re-grab never touch the timer.
- `/dt` takes the same arguments and always switches the timer to the claimed
  task, stopping whatever runs. Use the `/dt` skill for that variant.
- `/d done` marks every task this session holds as agent-finished (✅ on the
  left in dtd); see "When you think the claimed work is done" below.
- **Bare `/d`** (2026-10-19) attaches this session to the task it is *already*
  working on. The hook leaves a `[claim hook] bare /d ...` line listing the
  surfaced dtd tasks with ids. Then:
  1. State the **thread goal**: the deliverable this whole conversation is
     producing, not the latest message. One line, ≤ 8 words, names the output
     ("fix -1n points lost to hung Excel", "cc-pick phone labels").
  2. Pick the surfaced task that IS that work (same deliverable, not merely the
     same domain). If one fits →
     `python3 ~/i446-monorepo/tools/did/agent_claims.py claim <id>`.
  3. If none fits → create it from the thread goal, with estimates and label
     inferred exactly as /todo does:
     `python3 ~/i446-monorepo/tools/did/agent_claims.py new "<thread goal> (N) [N] @code"`.
  4. Confirm in one line: `😈 claimed: <task>` or `created and 😈 claimed: <task>`.
  Never ask which task; never claim a look-alike just because it shares a domain.

The UserPromptSubmit hook (`scripts/agent-claim-hook.sh` → `agent_claims.py hook`)
already did the work before you saw this prompt, and left one line in your
context starting with `[claim hook]`:

- `😈 claimed: <task>` or `created and 😈 claimed: <task>` → done. Do NOT run
  `agent_claims.py claim`/`new` again or create the task again.
- `😈 auto-claimed: <task> ... from this first prompt` (2026-11-14) → the hook
  matched the session's first ordinary prompt to a dtd task on its own
  (`agent_claims.py autoclaim`, match-only, once per session, interactive cc
  sessions only). Nothing to do; just work. If the match is wrong, `/d off` or
  `/d <task>`. The claim also sets the tab title: initial on the cmux tab,
  short name on the tmux title, full name in the statusline
  (`tools/cs/title_tiers.py`).
- `😈 re-claimed for this follow-up: <task> ...` (2026-11-21) → this session had
  marked that task ✅ and JM's next ordinary prompt took it back on its own
  (`agent_claims.py regrab`; only while the task is still open and still this
  session's ✅). Do the follow-up, then run `agent_claims.py done` again, also
  when the prompt needed no work on that task, so the card returns to ✅. If the
  prompt is about something else, `/d off` (restores ✅) or `/d <task>`.
- `fuzzy /d <...> ... Open tasks: ...` → pick and claim as above (`agent_claims.py d <id>`).
- `released ...` → done; just confirm.
- `ambiguous ... Candidates: <id>: <task>; ...` → show them numbered, ask which,
  then run `python3 ~/i446-monorepo/tools/did/agent_claims.py claim <id>`.
- `no dtd task matches ...` → only from an old hook; run
  `python3 ~/i446-monorepo/tools/did/agent_claims.py new "<task>"` yourself.
- `couldn't create ...` → say so and stop.
- No `[claim hook]` line at all (hook didn't run) → do it yourself: split the
  FIRST LINE of the argument on its first `:` that isn't a URL's `://` (later
  lines are request); a leading row number followed by words (`21 can you...`)
  is row 21 unless the whole line names a task (`1 hpm`), and a leading dtd
  code followed by words (`mt ok I want...`) is that code alone, the rest
  request; then
  `python3 ~/i446-monorepo/tools/did/agent_claims.py claim "<query>"`,
  `... new "<task>"`, or `... release`.

**A bare `[N]` while a task is claimed is that task's VALUE, not a completion.**
The hook writes `[N]` onto the claimed task (`set value [N] ...`). Never log
points or run /did for it: points are opportunity until JM completes the task in
dtd (⌥↵). If no hook line appears, do the same by hand (edit the task content),
still without logging.

Then: with a `<request>` after the colon (or after a leading code or row
number), confirm in one line
(`😈 claimed: <task>`) and do the request as if the user had typed it alone.
Without one, just the confirmation line.

## Turn notes (2026-10-25)

Automatic, nothing to do: when a turn ends while this session holds a claim,
the Stop hook posts a two-sentence first-person summary of the turn as a
`😈 ...` Todoist comment on each held task (and on any task the turn marked
`done`), so JM sees what happened in dtd's details screen. Write final replies
that say concretely what changed and where it stands; that text is the
summary's main source.

## When you are stopped on JM (2026-12-29)

A claimed task that cannot move until JM acts (a decision only he can make, a
credential, a step in a browser or on a device) is marked waiting, so its dtd
row shows 🕐 and not the working 😈:

```bash
python3 ~/i446-monorepo/tools/did/agent_claims.py waiting <task id>
```

One task at a time; the session keeps its other claims (`release` hands back
all of them). Run it in the turn that asks him, and end that turn with what
is needed from him: the turn note on the card is built from it. Waiting on
your own work (a deploy you will run, a subagent still building) is not
waiting on JM: leave those 😈. When his answer arrives, take the task back
with `agent_claims.py claim --also <task id>`.

## When you think the claimed work is done (2026-10-22)

As soon as you (or a subagent you launched) believe a claimed task is finished,
mark it so dtd shows ✅ on the left of the card until JM verifies and completes it:

```bash
python3 ~/i446-monorepo/tools/did/agent_claims.py done            # every task this session holds
python3 ~/i446-monorepo/tools/did/agent_claims.py done <task id>  # just one
```

Before running `done`, put the proof at the top of the task's description
(JM 2026-12-17: "when a task is marked as done, when possible there is a link
to the proof so that I can verify it"): one dated line,
`**12-17 done:** [proof](<link>)`, above what is already there. Link the
result (sent email thread, `obsidian://` note, commit or PR, live page); where
nothing can be linked, name the one command or place to look. Description,
never only a comment. Rules: `~/vault/g245/task-style-guide.md`, Agents.

A claimed task that is a code change (fix, feature, config that changes behaviour) needs more than a
link to the commit: run an end-to-end check until it passes and link the proof
note (`/inkwelltodo` section 3b, 2026-12-29). No passing check, no `done`.
And the change must be deployed where JM uses it (Ix service restarted, app on
the phone, build on the wrist) and seen live: proven but undeployed stays 😈
while the deploy is yours, 🕐 (`waiting`) when the last hop is his. Not
deployed to prod, no `done` (JM 2026-12-29).

Never complete the Todoist task yourself; ✅ means "agent thinks it's done",
JM's ⌥↵ is the real close. Fanning work out to subagents? Claim each task they
own with `agent_claims.py claim --also "<task>"` (keeps this session's other
claims) and mark each `done` when its agent reports back finished.
