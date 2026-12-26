---
name: "todo"
description: "Quick-add a task to Todoist due today. Usage: /todo <task> (time) [value] @tag"
user-invocable: true
---

# Quick Add Todoist Task (/todo)

Add a task to Todoist, due today, with optional time estimate, value, and tags.

## Response Style

**Minimal output.** Confirm in one line:
```
+ <task content> (N) [N] @tag → <project>
```

Do NOT explain what you're doing. Do NOT ask for confirmation. Just execute.

## Usage

```
/todo <task> (time) [value] @tag1 @tag2
```

- `<task>` — the task description (required)
- `(N)` — estimated minutes of JM's attention, not wall clock (optional)
- `[N]` — estimated value/points (optional)
- `@tag` — one or more tags/labels (optional)

All three modifiers are optional and can appear in any order within the input.

## Parsing

1. Extract all `@word` tokens → these become Todoist labels. Strip them from the task content. **Exception, multi-domain split (2026-11-01):** two or more `[N]` where at least one is directly followed by `@code` (`mock WAU tree (30) [30] @h335 [10] @i9`) is a split: keep every `[N] @code` pair in the content verbatim (order matters: each `[N]` binds to the `@code` right after it, a bare `[N]` means the task's own label), and make ONLY the first bound code a label (plus any `@tag` not bound to a bracket). `/did` credits each share to its own 0分 column (`lib/fen_split.py`); dtd and janus show the total.
   **Context words (2026-12-26):** `@embodied` / `@emb` / `@home` / `@hands` → 🖐️, `@out` / `@errand` → 🚶, `@phone` → 📱, `@desk` → 💻. Store the emoji, never the word: `python3 ~/i446-monorepo/lib/task_context.py label <word>` prints the label to use (any other word comes back unchanged).
2. Extract `(N)` where N is a number → this is the time estimate in minutes. Strip from content.
3. Extract `[N]` where N is a number → this is the value. Keep `[N]` in the task content (Todoist task name includes it for the /did flow). In a split, the value is the sum of the pairs.
3b. **URLs become named links.** Any bare `http(s)://…` token in the input is
   replaced in the content with the markdown link `[(link)](<url>)` — Todoist
   renders it as a clickable "(link)", and dtd renders it as a clickable
   OSC 8 "(link)" instead of the raw URL. Keep the link inline where the URL
   sat (before the trailing `(N) [N]`).
4. **Block glyph** — a standalone trailing 地支 character (`卯辰巳午未申酉戌亥`, e.g. `/todo charge phone 戌`) → add it as a Todoist **label** (alongside the domain label) and strip it from the content. dtd reads the label and hides the task until that block starts (卯 04:00 · 辰 06:00 · 巳 08:00 · 午 10:00 · 未 12:00 · 申 14:00 · 酉 16:00 · 戌 18:00 · 亥 20:00). Only treat it as a block when it is its own token — never pull the glyph out of a word like `睡觉` or a description that merely contains the character.
5. Everything remaining (trimmed) is the task description.

## Inference

If the user omits any of the three modifiers, infer them:

### Time `(N)`
**Calibrate first (2026-11-23).** `(N)` is JM's attention minutes, not wall clock: the time he will have a
timer on it, excluding waits on an agent, a download or a reply. Before writing one, read what similar
tasks actually took:

```bash
python3 ~/i446-monorepo/tools/did/estimate_ledger.py suggest "<task text>" --domain <code>
```

Use the `similar` rows' `jm_min` when any match well; otherwise scale the heuristic below by the domain's
`median_actual_over_estimate` (above 1 means estimates there run short). `n_zero` rows had no timer, so
they say nothing either way. With no ledger data, fall back to the heuristic.

Estimate based on the task description:
- Quick actions (send a message, check something, review a doc): 5-15 min
- Medium tasks (write something, prep for a meeting, fill out a form): 20-40 min
- Large tasks (deep work, build something, research): 60-120 min

### Value `[N]`
Estimate based on impact:
- Low-value/routine (admin, inbox, chores): 3-5
- Medium-value (advancing a project, connecting with someone): 8-15
- High-value (strategic, unblocking, critical path): 20-40

### Tags `@tag`
Infer from the task content using domain mappings:
- Work/GitHub/Microsoft/coding → `i9`
- Real estate/property/tenant/rental/AppFolio → `m5x2`
- Finance/investing/taxes → `qz12`
- Family/kids/Theo/Ren/Aurora → `xk87`
- Social/friends/dinner out → `xk88` or `s897`
- Health/exercise/gym/food → `hcb`
- Media/reading/news/YouTube → `hcmc`
- Goals/planning/review → `g245`
- Infrastructure/admin/tooling → `i447`
- Home/cooking/cleaning/errands → `家`

### Context `📱` `🖐️` `🚶` (2026-12-05)
What the task physically needs, so dtd can put what fits JM's state first.
Untagged means 💻 (keyboard and big screen), the default. Unless JM typed one of
the three emoji himself (`@📱`, `@🖐️`, `@🚶`), ask the router and add its
answer as one more label; no output means 💻, add nothing:

```bash
python3 ~/i446-monorepo/lib/task_context.py infer "<task text>"
```

`📱` one thumb under 5 min (texts, calls, invites, quick replies), `🖐️` hands
at home (chores, cooking, packing, fixing things), `🚶` being somewhere
(errands, store, pickups). Override the router when the task obviously needs
another context it missed (e.g. a call that needs the deck on screen is 💻).

## Creating the Task

Use the Todoist MCP `add-tasks` tool with:
- `content`: task description with `(N)` for time and `[N]` for value baked into the name
  - Format: `<description> (N) [N]`
- `dueString`: `"today"`
- `priority`: `"p4"` (default, unless the task sounds urgent/critical → `p1`)
- `labels`: the parsed/inferred tags
- `duration`: convert `(N)` minutes to duration format (e.g., `"30m"`, `"2h"`)

## Examples

**Fully specified:**
```
/todo review PR for auth changes (20) [15] @i9
→ + review PR for auth changes (20) [15] @i9
```

**Partially specified (infer missing):**
```
/todo call dentist about Theo appointment
→ + call dentist about Theo appointment (10) [5] @xk87
```

**Minimal:**
```
/todo fix the leaky faucet
→ + fix the leaky faucet (30) [8] @家
```

## Project Assignment

Tasks go to the **Inbox** by default. Do not assign a project — labels handle categorization.

## After Creating

Refresh the dtd task cache so the new task appears in any running dtd instance:

```bash
python3 ~/i446-monorepo/tools/did/did-fast.py --refresh-cache &>/dev/null &
```

Run in background, fire-and-forget. Do not wait for it or report its output.
