---
name: "ate"
description: "Log a food entry to today's hcbi row, into the time-of-day triad picked by current hour (Earthly Branches 卯辰巳午未申戌). Any of kcal/protein/food-groups you omit gets filled in with a best estimate. Usage: /ate <name>[, <kcal>[, <protein_g>]] [(group count, ...)]; 'help' in any field = estimate it"
user-invocable: true
---

# Log Food Eaten (/ate)

Append a food entry to today's row in the `hcbi` sheet of the Neon book (excel-http daemon on Ix; no Excel since 2026-12-19),
into the cell triad whose Earthly Branch covers the current hour.

Neon writes go through the excel-http daemon (`lib/neon/excel.py`); never write a cell with raw AppleScript.

## Excel host

The Neon book lives on **Ix** (Mac Mini, Tailscale), not on Straylight. Every write in
this skill is made by `tools/ate/ate.py` (Step 2), which sends it through the
daemon client (`excel.batch_append` for the entry, `excel.write` for the
tracking tier), each with a `src` (`ate <name>`, `ate-tier`) so it is journaled
in the neon ledger. Do not write any hcbi cell yourself, with `osascript`,
`ssh ix osascript` or `ix-osa.sh`, not even to repair a partial entry: use
`ate.py --skip-food` or `--date` for that.

If `ssh ix` fails (timeout/unreachable), warn the user (this is a degraded
state) and stop; never fall back to local `osascript`. Set terminal orange via
`~/i446-monorepo/scripts/term-color.sh orange`.

## Usage

```
/ate [<branch>] <name>[, <kcal>[, <protein_g>]] [(<group> <count>, ...)]
```

Optional leading **branch glyph** (one of 卯辰巳午未申戌) forces the time band
instead of picking by the current hour. Still lands in today's row.

**Any of `<kcal>`, `<protein_g>`, or the `(<group> ...)` groups can be omitted** —
whatever's missing gets filled in with a best-effort estimate from nutritional
knowledge of the named food (portion size inferred from the name, e.g. "2 eggs"
vs "1 egg"), not asked for. A field the user DID type is never overridden.

Typing **`help`** in any of those three slots means the same thing as leaving it
out: you decide the value. Use it to hold a position, e.g. to give protein but
not kcal (`/ate tofu scramble, help, 22`), or to ask for groups explicitly
(`(help)`). Matched case-insensitively; it is never written to Excel as text.

Examples:
```
/ate raspberries, 80, 1 (berries 3)          # fully specified, nothing estimated
/ate 2 eggs and toast                        # kcal, protein, groups all estimated
/ate chicken caesar salad, 450                # kcal given; protein + groups estimated
/ate oatmeal with flax (grains 1, flax 1)     # groups given; kcal/protein estimated
/ate 卯 leftover oatmeal, 300, 1     # force the 卯 (early morning) band
/ate tofu scramble, help, 22 (help)  # protein given; kcal + groups decided for you
```

### Presets and photos (2026-12-17)

**Presets.** JM's staples have fixed numbers in
`~/i446-monorepo/config/ate-presets.json` (mocha, tea, water, flax, pb+j,
apple, banana, carrots, blueberries, beans by the 1/2 cup). Before estimating
anything, ask the writer what it knows:

```bash
python3 ~/i446-monorepo/tools/ate/ate.py --resolve "<name>"
# {"kcal": 470, "protein": 13, "groups": "wtr 1, fr 2", "known": ["mocha", "2 apples"], "unknown": []}
```

| JM typed | `unknown` | Do |
|---|---|---|
| a name only (no kcal, protein or groups) | empty | `ate.py --name "<name>" --preset`: nothing is estimated, no `~` marks |
| a name only | not empty | Start from the returned kcal / protein / groups for the `known` parts, estimate only the `unknown` parts, add the two, write with explicit `--kcal --protein --groups` |
| any number or group | either | His values are the entry. Estimate only the slots he left out; never pass `--preset` |

`--preset` refuses a name it cannot fully price and refuses typed numbers
beside it, so a preset is never mixed with a different portion. To add or
change a staple, edit the JSON; nothing else needs touching.

**Photos.** A picture of the meal is a valid `/ate` input, with or without
words (JM: "How about I just take a picture and let you sort it out?").
Name the entry from what is on the plate, estimate kcal, protein and groups
from the visible portions, mark all three with `~`, and log it. A 1/2 cup
measure in frame is the scale: one level 1/2 cup of beans is one beans
serving. Anything not cooked at home gets a flat +150 kcal for oil; say so in
the note line.

### Nutrition groups (Daily Dozen)

When parenthesized groups are present, increment those columns in `hcbi` for today's row.

| Name        | Abbrev | Column |
|-------------|--------|--------|
| beans       | bn     | E      |
| berries     | br     | F      |
| fruit       | fr     | G      |
| cruciferous | cr     | H      |
| greens      | gr     | I      |
| vegetables  | vg     | J      |
| flax        | fx     | K      |
| grains      | g      | L      |
| nuts        | nt     | M      |
| spices      | sp     | N      |
| water       | wtr    | O      |

Pass to the script as one comma-separated string of `<name> <count>`, e.g. `--groups "bry 3, grn 1"`.

## Time bands (Earthly Branches)

Each branch maps to a triad of columns in `hcbi`. Triad = (food name, kcal, protein grams). Column P aggregates the protein triad cells via =SUM — never append to P directly; write protein into the band's third column only.

| Hours       | Branch | Cols       |
|-------------|--------|------------|
| 04:00–07:59 | 卯     | AK, AL, AM |
| 08:00–09:59 | 辰     | AN, AO, AP |
| 10:00–11:59 | 巳     | AQ, AR, AS |
| 12:00–13:59 | 午     | AT, AU, AV |
| 14:00–15:59 | 未     | AW, AX, AY |
| 16:00–17:59 | 申     | AZ, BA, BB |
| 18:00–03:59 | 戌     | BC, BD, BE |

00:00–03:59 also lands in 戌 (still considered "today's" row).

## Behavior

- **Food name** (col 1 of triad): if cell is empty, set; else append `", " + name`.
- **Kcal** (col 2): if empty, set to the number; else convert to formula `=<old>+<kcal>`.
- **Protein g** (col 3): same formula-append logic.
- **Date row**: matched by `M/D` in column `B` of `hcbi`.
- **Row 1 labels**: the triad headers are the seven branch glyphs in `AK1, AN1,
  AQ1, AT1, AW1, AZ1, BC1`, the other two header cells of each triad blank.
  The old inline AppleScript rewrote them on every call; `ate.py` does not
  write row 1, and you must not write it by hand. If a label looks wrong,
  report it.

## Tracking points (0s / col T)

Every `/ate` call recomputes today's food-tracking score from total tracked
calories (`hcbi!U`, header `cal` — a live `=SUM` over all seven band kcal
cells) and bumps `hcbi!T` (header `0s`) if the tier increased:

| Condition                  | Points |
|-----------------------------|--------|
| Tracked anything (>0 kcal)  | 10     |
| Tracked >800 kcal            | +5     |
| Tracked >1200 kcal           | +5     |
| **Max**                      | **20** |

`T` is a plain literal (not a formula) that already flows into `hcbi!AA` →
`0分!W` (the `hcb` domain column) via existing formulas — no separate `0分`
write is needed. The write only fires when the new tier exceeds the current
`T` value, so repeated `/ate` calls never double-count and a manually-set
higher value (e.g. a one-off bonus) is never clobbered downward.

## Steps

1. **Parse args.** First, peel off an optional leading **branch glyph**: if the
   input begins with one of `卯辰巳午未申戌` followed by whitespace, strip it and
   remember it as `forced_branch`; otherwise `forced_branch = None`.
   ```python
   BRANCHES = "卯辰巳午未申戌"
   forced_branch = None
   parts = user_input.strip().split(None, 1)
   if parts and parts[0] in BRANCHES:
       forced_branch, user_input = parts[0], parts[1]
   ```
   Next, peel off a trailing parenthesized groups list if present (e.g.
   `(berries 3)`, `(grains 1, flax 1)`) and strip it from the remainder:
   ```python
   import re
   groups_match = re.search(r'\(([^)]*)\)\s*$', user_input)
   groups_str = groups_match.group(1) if groups_match else None
   if groups_match:
       user_input = user_input[:groups_match.start()].rstrip()
   if groups_str is not None and groups_str.strip().lower() == "help":
       groups_str = None  # (help) = estimate the groups
   ```
   Then split the remainder on the **last two commas** (so the name may itself
   contain commas), and classify how many TRAILING segments are actually
   numeric — `kcal`/`protein` are always the last one or two comma-separated
   fields when given, but either or both may be absent entirely:
   ```python
   segments = [s.strip() for s in user_input.rsplit(",", 2)]

   def is_numeric(s):
       try:
           eval(s, {"__builtins__": {}})  # arithmetic like 300+200+60 is fine
           return True
       except Exception:
           return False

   def is_help(s):
       return s.lower() == "help"

   trailing = []
   while segments and len(trailing) < 2 and (is_numeric(segments[-1]) or is_help(segments[-1])):
       trailing.insert(0, segments.pop())
   trailing = [None if is_help(t) else t for t in trailing]

   name = ",".join(segments).strip()
   kcal    = trailing[0] if len(trailing) >= 1 else None
   protein = trailing[1] if len(trailing) >= 2 else None
   ```
   `kcal`/`protein` end up `None` exactly when the user didn't type them or
   typed `help` —
   evaluate any arithmetic expression that IS present (e.g. `300+200+60`).
   `groups_str` is `None` when no parenthesized groups were given.

1b. **Estimate whatever the user left out**, after the presets have had
   their turn (see [Presets and photos](#presets-and-photos-2026-12-17)). Do this yourself from nutritional
   knowledge of `name` — never ask the user to fill in numbers you can
   reasonably estimate, and never override a value the user actually typed.
   - **`kcal` is `None`** → estimate total calories for the named food/portion
     (infer serving size from the name itself — "2 eggs" vs "1 egg" vs a bare
     "eggs" defaulting to a typical single serving). Round to the nearest 5–10
     kcal; don't fabricate false precision.
   - **`protein` is `None`** → estimate grams of protein for the same
     food/portion, consistent with the kcal estimate (a food that's mostly
     carbs/fat should get a correspondingly low protein estimate). Round to
     the nearest 1g.
   - **`groups_str` is `None`** → infer plausible Daily Dozen groups (the
     table below) from the food itself, using the same `abbrev:count` shape
     the explicit syntax uses. Only tag a group with genuine confidence —
     animal proteins, oils, refined grains, etc. often map to ZERO groups,
     and that's the correct answer, not a gap to force-fill. When in doubt,
     under-tag rather than over-tag.
   Track which of the three you estimated (vs. user-supplied) — Step 4's
   report calls them out explicitly so the log stays honest about what's a
   measurement and what's a guess.

   Whether `groups_str` came from the user or from your own estimate here,
   parse it into the `(abbrev, count)` pairs Step 2 writes — split on commas,
   split each piece on the last space into `(name_or_abbrev, count)`, and map
   full names to abbreviations via the table above (e.g. `"berries 3"` →
   `("br", 3)`; already-abbreviated input like `"br 3"` passes through
   unchanged). An empty/absent `groups_str` (including a genuine zero-group
   estimate) just means `groups = []` — no column writes for that entry.

2. **Run the writer — one batched call.** All cells (name, kcal, protein,
   every Daily Dozen group) go to Ix in a SINGLE excel-http `/batch`
   request, applied under the daemon's Excel lock, with SIGINT ignored for
   the duration of that request. This replaced 3+N separate appends on
   2026-09-17 after a Ctrl-C two seconds in left the name and kcal written
   and the protein and groups missing. Never write these cells with
   individual `excel.append` calls again.

   ```bash
   python3 ~/i446-monorepo/tools/ate/ate.py \
     --name "<name>" --kcal "<kcal expr>" --protein "<protein expr>" \
     --groups "<groups as typed or estimated, e.g. 'grains 1, flax x 2'>" \
     [--branch <glyph>] [--date M/D]
   ```

   - `--kcal` / `--protein` accept the raw arithmetic the user typed
     (`60+40+250+200`); the script evaluates it.
   - `--groups` accepts the loose syntax as typed: full names or abbrevs,
     `x 2` / `x2` / trailing count, wrapped in `()` or `{}` or bare. Omit
     it for a genuine zero-group entry.
   - `--branch` carries `forced_branch` from Step 1; omit to pick by hour.
   - `--skip-food --groups …` tops up an entry whose food/kcal already
     landed (e.g. reconciling a partial write) without touching them.
   - `--dry-run` prints the batch without writing; use it if unsure.

   The script also does Step 3 (tracking tier) itself and prints the
   one-line confirmation Step 4 echoes, including `row N`, the groups it
   wrote, today's calorie total and any tier bump.

   **Queued counts as success.** When Excel is not answering, the daemon
   records the batch and applies it later (`excel.is_queued(resp)` is true);
   `ate.py` then exits 1 with `ERROR: batch write failed: queued: …`. The
   entry is logged: do NOT rerun it (a rerun lands twice) and do not write
   the cells another way. Report it as queued, and say the tracking tier was
   not checked. On any other failure (including `excel-http timed out`),
   stop and report the error verbatim; never fall back to AppleScript.

3. **Tracking points** are handled inside `ate.py` (read `hcbi!U` → tier →
   compare `hcbi!T` → write only if higher; see [Tracking points](#tracking-points-0s--col-t)).
   Nothing to do here manually.

4. **Report.** Echo the script's one-line confirmation, e.g.:
   ```
   ate raspberries (80 kcal, 2g protein) → hcbi 巳 band (AQ/AR/AS), row 113
   ```
   If step 3 bumped the tier, mention it: `+5 tracking pts (now 15/20)`.
   If anything from step 1b was estimated rather than user-supplied, flag it
   inline with `~` and a trailing note, e.g.:
   ```
   ate 2 eggs and toast (~140 kcal, ~13g protein, ~grains 1) → hcbi 辰 band (AN/AO/AP), row 113
   (kcal/protein/groups estimated — say the actual numbers to correct)
   ```

## Failure modes

- `ERR:date_not_found` → today's date isn't in `hcbi` col B yet. Ask user
  whether to add the row manually first or use `--date` to target an existing
  row.
- Error mentioning `workbook` → Neon isn't open on Ix. Open it and retry.
- `queued:` → accepted, see Step 2. Anything else → report and stop. Never
  write the cells with AppleScript instead.
