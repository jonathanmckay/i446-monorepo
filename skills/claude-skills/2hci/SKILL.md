---
name: "2hci"
description: "Monthly hci (image) review, the '2 hci' card due on the 26th. Over the 26th of last month through the 25th of this month: days 大洗 and 小洗 (formerly 1st/2nd hci) earned full points (0n), plus points from other hci-labelled Todoist tasks. Then marks the card done. Usage: /2hci [month] [--no-mark]"
user-invocable: true
---

# Monthly hci review (/2hci)

Run the helper with the args verbatim and echo its output:

```bash
python3 ~/i446-monorepo/tools/2hci/2hci.py [month] [--no-mark] [--json]
```

## Window

26th of the previous month → 25th of the target month, the same offset the
daily cards use relative to the 1st. The card recurs on the 26th, so a run on
the card's day measures the window that ended yesterday. No arg = the most
recent completed window (on/after the 26th: ends this month's 25th; before:
last month's). `[month]` is the month the window ENDS in: `10`, `oct`,
`2026-10`.

## Metrics

- **大洗 / 小洗 (were 1st hci / 2nd hci until 2026-12-08):** Neon `0n` columns found by row-1 header (`大洗`,
  `小洗`; L/K as of 2026-12). 0分's BF formula credits the row-2 weight
  (26 / 7) for any non-blank cell, so **full = non-blank**. Explicit `0` is
  shown as n/a; values > 1 are session minutes and are summed as "timed".
  Read from the Neon book through the excel-http daemon on Ix (`tools/2hci/2hci.py`; no Excel since 2026-12-19).
- **other hci:** Todoist completions in the window labelled `hci`
  (`/api/v1/tasks/completed/by_completion_date`, which keeps labels), minus
  the habit cards (`大洗`, `小洗`, old `1st hci`/`2nd hci`, incl. dated copies, `2 hci`) and
  `deferred:` records. Points = each task's `[N]`. Bare 分 logs
  (`+N @hci`) have no Todoist task and are not counted.

## Reflection (2026-12-03)

After the numbers, the script adds a blank `- **YYYY-MM**: ` line (the month
the window ends in) under every `## <category>` in
`~/vault/hcbi/hci/2hci.md` and opens the doc in Obsidian. JM writes there, not
in Neon. If he dictates the answer instead, file each sentence under the
category it belongs to (Writing, Style, Home and things, Budget; add a
`## <category>` when none fits), newest first, in his words.

## Self-clearing

After the report it marks the `2 hci` card done: did-fast with `--task-id`
(the card is a monthly `5^2₦` card since 2026-11-09, not a 1n+ weekly column;
Todoist close + 0分 hci points), then writes the month's 15 into the 1n+ 2₦
block row whose col B is `2 hci` (row 87, E:P = Jan..Dec), and refreshes the
dtd cache. `--no-mark` skips
that.
