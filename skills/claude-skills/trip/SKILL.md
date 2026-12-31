---
name: "trip"
description: "Use when JM runs /trip, mentions an upcoming trip he wants prepped ('Whistler Jan 20-25 with the kids', 'set up the Tokyo trip', 'populate the trip tasks'), or asks for the pre-trip tasks on the right days. Not for switching dtd's timezone while travelling (/travel), not for packing a bag right now (open the packing checklist), not for a single travel errand (/todo), not for logging travel time (/tg)."
user-invocable: true
---

# /trip: a trip's prep tasks, on the right days

`tools/trip/trip.py` reads the Timeline table in
`~/vault/g245/5e0/5e0-travel-protocol.md` and makes one /grp group: the
trip's prep task (outcome) with each row as a subtask due S+offset, plus one
standalone `hcbp check-in M.D` card per trip day. It creates the trip doc
`i447/i444/<year>/<slug>.md` when missing and records created rows in its
frontmatter (`trip_rows`), so reruns add only what is new.

**What JM edits is the table, not this skill.** A missing or wrong task means
a row to add or fix in the protocol doc.

## 1. Turn JM's words into arguments

| Arg | From | Rule |
|---|---|---|
| name | the trip | short, destination first: "Whistler ski", "Tokyo" |
| start end | dates | YYYY-MM-DD. First and last day away. If he gives only a month or "TBD", ask for dates; nothing is placed without them |
| `--label` | the trip's purpose | xk87 family/kids, 家 extended family, xk88 couple or social, i9 Microsoft work, m5x2 portfolio/RE, epcn, hcm retreats; i447 only when nothing fits |
| `--intl` | destination | outside the US |
| `--kids` | who goes | any of Theo, Ren, Rori along |
| `--solo` | who goes | JM alone (drops "circulate the trip doc") |
| `--no-childcare` | who goes | every kid comes along, or no one is left at home to cover |
| `--tz CITY` | destination | only when the destination's timezone differs from home (Pacific). City or IANA zone, as `/travel` takes |
| `--skip id,..` | what is done | rows already handled ("flights are booked" → `intl-flights,bookings`). Ids are in the table |
| `--parent ID` | existing prep task | see step 2 |

Infer what the text and the trip doc make obvious; ask only for dates or a
genuinely unknown who-goes.

## 2. Attach to an existing prep task first

```bash
python3 ~/i446-monorepo/tools/trip/trip.py candidates
```

**One trip is one group.** Every prep row sits under a single outcome so dtd
shows the trip as one block (JM 2026-12-31). The script enforces it: a rerun
reuses the doc's `trip_parent`, and a recurring `--parent` (an annual "... trip
prep" reminder) is never used as the parent, because dtd does not treat a
recurring task as a group. It prints `! <id> is recurring ...` and creates a
one-off outcome with the same name and `[N]`. When that line appears, move
the recurring card to its next occurrence with Todoist `reschedule-tasks`
(never complete it, never `/defer` it) and say so in the reply. Never move a
trip input to another project: that detaches it from the group.

If a task is this trip's prep ("Ski Trip prep (30) [1000]" for a ski trip),
pass `--parent <id>`: its `[N]` is JM's value and is never changed; the
script scales the inputs to fit under it. If its existing trip doc is not at
the default path, pass `--doc <path>` so frontmatter lands there.

## 3. Dry run, then run

```bash
python3 ~/i446-monorepo/tools/trip/trip.py plan "Whistler ski" 2027-01-20 2027-01-24 \
    --label xk87 --kids --parent 6abc --dry-run
```

Read the dry run once for sense (a booking row landing today on a trip
already booked is a `--skip`), then run the same command without
`--dry-run`. Do not ask JM to approve the dry run; the point is that he does
not think about it.

Rows whose day has passed land today, marked in their description. A
`! parent is due ... after its first input` line means dtd hides the inputs
until the parent is due: tell JM in the reply; never move his date.

## 4. Reply

One line per created task is already in the script output. Reply with the
counts, the trip doc link (obsidian://open?vault=vault&file=...), anything
landed today, and the parent warning if any. No other commentary.
