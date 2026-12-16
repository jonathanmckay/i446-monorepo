# dtd legend: what the emojis mean

Covers terminal dtd (`tools/did/dtd.sh`), dtd web (`tools/dtd/dtd.py`) and the
iOS app. Where a marker only appears on one surface, it says so. When you add
or change a marker, update this file in the same commit.

## Left of the name: who is on it

| Marker | Meaning |
|---|---|
| `ii` (dim, two letters or one 汉字) | The row's code, stable for the day. `/d ii` claims it from a Claude session. |
| 🧮 | Toggl timer running on this task. Started tasks stay at the top until done. |
| `3😈` + spinner `·✢✳✶✻✽` | A Claude session (cmux pane 3) is working on it right now. The row is grey and sorts to the top. |
| `3🕐` | Claimed by a session that is idle: it has stopped and is waiting for you. |
| `3✅` | The agent thinks it's finished. Check it, then close it yourself (⌥↵). |
| `📌😈` / `📌🕐` / `📌✅` | Same three states, held by a pinned thread instead of a numbered pane. |

## In the name: what kind of row

| Marker | Meaning |
|---|---|
| 😈 at the start (`😈 -1l`, `😈 s سمش`) | Block ritual card (-1₦): prayer, inbox, goal set, time log. |
| 📦 | Outcome (a `grp` parent). Its inputs are collapsed; ctrl-o expands or collapses them. |
| └ | One input under an outcome. In terminal dtd a block goal, daily goal or habit filed under an outcome is listed twice: in its own tier and here. A block goal (`#-1g`) that is an input wears └ on its tier row too, unindented. |
| 🤖 (web) | Label `agent`: an agent is doing this input. Dimmed, last in its block. |
| 🔔 (web) | Label `waiting`: the next move is someone else's. Shows on its follow-up day. |
| ↻ (web) | Recurring task. |
| ✉N | Unread count on an inbox habit card (ibx i9, ibx m5x2, …). |
| 🔗 | The task has a link; the card shows 🔗 instead of the URL. ctrl-l opens it. |

## Context: what the task needs

Set with a label; `/todo` adds one automatically. Tasks that fit where you
are sort first.

| Marker | Meaning |
|---|---|
| (none) = 💻 | Keyboard and a big screen. The default; never shown. |
| 📱 | One thumb, under 5 minutes: texts, calls, approvals. Fits everywhere. |
| 🖐️ | Hands, at home: chores, cooking, packing, mail. |
| 🚶 | Being somewhere: errands, the store, pickups, property visits. |

## Right of the name: numbers

| Marker | Meaning |
|---|---|
| `(N)` | Minutes of your attention (not wall clock). |
| `[N]` | Points (分) on completion. `[30] @h335 [10] @i9` splits them across domains. |
| `[N/m]` | Per-minute rate: points = minutes × N. |
| `{N}` | Bonus points (0₲ goals). |

## Schedule screen (ctrl-d)

| Marker | Meaning |
|---|---|
| 📅 | Header: you are scheduling this task. |
| ⏰ 申 | Hide the task until that 地支 block starts (申 14:00). |
| ⏱ | Delay 10 or 30 minutes. |
| ↻ 0 | Next occurrence (recurring) or tomorrow. A typed N defers N days. |

## Header messages

| Marker | Meaning |
|---|---|
| ⏳ | Working (saving, completing). |
| ✓ | Done: Todoist closed and points written. |
| ✗ | Failed. Completions that fail are retried automatically. |
| ↻ | Retrying now that the connection is back. |
| ⚠ | Warning (e.g. a suspiciously short task list). |
| ✂ | Split logged: part credited today, the rest kept. |
| ✎ | Waiting for you to type something. |
| 🗑 | Deleted. |
| 🔍 | Domain filter on (ctrl-r clears it). |
| 🔄 | Refreshed from Todoist. |
| 🤖 | An agent was launched on the task. |

## Phone only (web and iOS)

| Marker | Meaning |
|---|---|
| 🗓 +1d / ✏️ edit | Swipe-left buttons: push a day, open the edit sheet. |
| 🎉 | Nothing left for today. |
