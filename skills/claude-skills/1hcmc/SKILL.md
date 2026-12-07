---
name: "1hcmc"
description: "Weekly media review (the 1 hcmc card). Reports which books were started and finished during the target week (same Wed-Tue week convention as /1s897), audits media-tag credits, asks whether anything else was read or consumed that week (each book named goes through /book: started, finished, or both), reviews the week's jm reads thumbs and edits the feed sources JM approves, then asks what you learned about media consumption this week and how to do better next week, writes the answer to Neon 1分+1s!AO and closes the card. Usage: /1hcmc [M.W or YYYY-MM-DD]"
user-invocable: true
---

# Weekly Reading Review (1hcmc)

Reports book activity for a week — which books got started (`/book <title>` /
`/book started <title>`) and which got finished (`/book finished`) — sourced
straight from `hcmc/reviews/` frontmatter, no Toggl or Neon involved.

**Target week**: same resolution as `/1s897` — defaults to the most recent
complete week; an optional `M.W` fiscal-week label or `YYYY-MM-DD` picks a
different one. Reuse that skill's helper directly, do NOT hand-derive the
dates:

```bash
python3 ~/.claude/skills/1s897/week_calc.py [ARG]
```

Pass the user's argument (if any) verbatim as `[ARG]`. It prints
`week_start<TAB>week_end` (both ISO, Wed-Tue) and a `WARN:` to stderr if the
resolved week ends in the future — surface that warning if present.

## Response style

Terse. No preamble. Do the work, report results.

## Steps

### Step 1: Resolve the week

As above. State `week=Wed YYYY-MM-DD → Tue YYYY-MM-DD` before continuing.

### Step 2: Pull book activity

```bash
python3 ~/i446-monorepo/tools/hcmc/book-week-report.py <week_start> <week_end>
```

Each output line is `STARTED\t<title>\t<author>` or `FINISHED\t<title>\t<author>`.
No output at all means nothing started or finished that week — that's a
normal, reportable result, not an error.

### Step 2b: Media-tag audit (#-1 / #-2 / #-3 → 0n AV / AW / AX)

```bash
python3 ~/i446-monorepo/tools/hcmc/media-tag-audit.py <week_start> <week_end>
```

Sums the week's Toggl entries carrying an explicit value tag per local day and
compares them to the 0n minute columns the tags feed (-1 → AV, -2 → AW,
-3 → AX minus the 新闻/词汇 minutes the AX formula already folds in).
Shortcode-implied tags are ignored, same as tag_credits.py. Tag credits only
fire on `toggl_api.stop_timer`, so entries closed by a trim, a mobile retime
or a backfilled span silently earn nothing (2026-09-27: week 9.16-9.22 had
324 #-1 minutes uncredited).

- `status: missing` rows → rerun with `--fix`; it appends the shortfall via
  the tag-credit write path (src `1hcmc media-tag audit`) and never subtracts.
- `status: sheet>toggl` rows → hand-entered minutes with no tagged entry
  behind them; report them, do not change them.
- Include the table (or "media tags: all matched") in the Step 3 report.

### Step 2c: Book notes (2026-11-05)

Every book finished in the week and not yet reviewed gets 3 bullets on what JM
thought. They go to the book's review file, which jmreads shows, and never to
Neon. `/bookreview` can use them later.

```bash
python3 ~/i446-monorepo/tools/hcmc/hcmc-survey.py --books
```

prints `id, title, author` per book, nothing if there are none. Ask for each
one in chat, with the media question below if you like, then save:

```bash
python3 ~/i446-monorepo/tools/hcmc/hcmc-survey.py --book-note <id> --from-text "<3 lines>"
```

A book JM skips stays unreviewed; write nothing for it. Run without flags, the
script asks these itself before the media question.

### Step 2c2: Anything else? (2026-11-12)

The Step 2 report only knows what went through `/book` during the week. Before
the media question, ask in chat:

> **Did I read or consume anything else this week?**

Wait for the answer. For every book JM names, run the `/book` skill's paths
(same routing as `/book`, one book per call; never hand-write a review stub):

- a bare title, or "started X" → Add path: `python3 ~/i446-monorepo/tools/hcmc/book-add.py <title> [--author X]`
- "finished X" → Finish path: `python3 ~/i446-monorepo/tools/hcmc/book-finish.py <title>`,
  which bumps the week's books-read counter itself, then the Goodreads shelf
  step from `/book`
- read start to finish this week → Add, then Finish
- `EXISTS:` from book-add means it is already in the database: say so, do not
  duplicate; if JM said it is finished, run the Finish path on it

Anything that is not a book (films, podcasts, articles, shows) is not a
`/book` item: carry it into the media note in Step 2d as a line of its own,
so the week's record still shows it. Then rerun Step 2 so the report reflects
the additions before Step 3. A "no" or "nothing" moves straight on.

### Step 2c3: Review todos (2026-11-19)

Every book finished in this run or in the target week and not yet reviewed
gets one Todoist task, so the review does not depend on JM remembering it.
That is the Step 2 `FINISHED` lines, anything Step 2c2 just finished, and
whatever `hcmc-survey.py --books` still lists. Do it without asking:

- Dedup first: `find-tasks` with `searchText: "write review"`; skip a book
  whose title is already in an open task.
- **Points come from the 分 doc, never a guess**: read the `## hcmc` table in
  `~/vault/g245/neon-habit-principles/fen.md` (book review, by star rating)
  each run and use its value for the book's rating as `[N]`. On 2026-11-19
  it read 5★ 60, 4★ 35, 3★ 15, 2★ 10; the doc wins if it has changed. No
  rating from JM yet: ask for the stars with the Step 2c2 question; if he
  skips, or the rating has no row (1★), leave `[N]` off and say so.
- `add-tasks`: content `write review: <Title> (/bookreview) (15) [N]`,
  label `hcmc`, `dueString: "today"`, `duration: "15m"`, priority `p4`.
  Description: `vault: hcmc/reviews/<year>/<slug>.md`, plus `N stars` when JM
  gave a rating in chat (`***` = 3 stars). Never set the rating on Goodreads
  or in the review file here; that is `/bookreview`.
- Add one `+ write review: <Title>` line per task to the Step 3 report.

### Step 2c4: jm reads feed review (2026-12-07)

The jm reads iPhone app (and the desktop /jmreads page) carries thumbs on
every item: the Techmeme brief, the Economist brief, Letters (newsletters and
Nintendo investor Q&A) and the daily Mary Oliver poem. The votes exist so the
feed gets edited; this step is where that happens. Run it for the target week:

```bash
python3 ~/i446-monorepo/tools/jmreads-brief/feedback_report.py --since <week_start> --until <week_end>
```

Show the output, then propose concrete cuts and keeps, one numbered decision
at a time, and wait for each answer:

- A newsletter with more 👎 than 👍, or 2+ issues and no 👍: propose dropping
  it from `RSS` / `MAIL` in `tools/jmreads-brief/letters.py`.
- Techmeme 👎 clustered on one kind of story (funding rounds, a company, a
  topic): propose the filter or prompt change in `techmeme_brief.py`.
- A poem title with 👎 (often: not in *Devotions*): remove it from `OLIVER`
  in `letters.py`.
- Sources with 👍 and nothing to change: say so in one line.

Make only the edits JM approves. "No votes" is a normal result: say it, and
ask whether he read the feed at all that week, because no votes usually means
it went unread, and that belongs in the Step 2d note. Carry the decisions into
the Step 2d media note as one line (`jm reads: cut X, kept Y`).

### Step 2d: Media survey (the card's manual part, 2026-10-17)

The weekly media note lives in Neon `1分+1s` column **AO** (the "Notes" cell
beside the 新闻/词汇/-1/-2/-3/书 counts) on the row of the **current
Sunday-anchored fiscal week**, the same row `/book finished` bumps for books.
If last week's note is blank the script targets last week instead, and `--show`
prints that row.

```bash
python3 ~/i446-monorepo/tools/hcmc/hcmc-survey.py --show
```

prints the target row, last week's note and anything already in this
week's cell. Put the Step 3 report and last week's note in front of the
user, then ask, in chat:

> **What did I learn about media consumption this week? How can I do better next week?**

Wait for the answer. Then write it and close the card in one go (the
script bulletizes one `• ` per line, marks `1 hcmc` done via did-fast and
refreshes the dtd cache):

```bash
python3 ~/i446-monorepo/tools/hcmc/hcmc-survey.py --from-text "<answer>" --mark
python3 ~/i446-monorepo/tools/did/agent_claims.py release >/dev/null 2>&1
```

An answer that already exists in the cell is replaced. If the user declines
to answer, write nothing and leave the card open.

### Step 3: Report

```
W <week_start> - Tu <week_end>

Started (N):
• <Title> — <Author>

Finished (M):
• <Title> — <Author>
```

Omit the Started/Finished block entirely if its count is 0 rather than
printing an empty list. If both are 0: `No books started or finished W
<week_start> - Tu <week_end>.`

## Notes

- `date:` in a book's frontmatter is set once, at `/book`/`/book started`
  time, and never changes — it's the started date. `finished:` is set by
  `/book finished`. A book can show in both buckets the same week if it was
  read start-to-finish within it.
- Apart from the Step 2d survey cell (`1分+1s!AO`) and the media-tag fix, this skill doesn't write to Neon. The weekly books-read
  counter (`1分+1s!AM`) is already incremented live by `/book finished`
  itself; nothing here needs to reconcile it.
