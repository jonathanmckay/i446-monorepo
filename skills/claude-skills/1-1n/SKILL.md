---
name: "1-1n"
description: "Generate the weekly -1₦ block-ritual heatmap: a day-by-block table showing which build-order ritual icons (☀️ prayer, 📧 inbox, 🎯 goal set, ⏱️ time-log, ✓ task done) were hit in each 2-hour Earthly-Branch block. Pulls from Toggl, the build-order archives, and Todoist, then writes a report to vault/g245/5e-1/1e-1n and opens it. Usage: /1-1n [START END]"
---

# -1₦ Block Ritual Heatmap (/1-1n)

Builds a `Date × 2-hour block` table of build-order ritual completion to see how
the week went on the icons that accompany every block of the build order.

## Execution

Run the generator. With no args it covers the trailing 7 days (ending yesterday):

```bash
python3 ~/.claude/skills/1-1n/make_heatmap.py            # last 7 days
python3 ~/.claude/skills/1-1n/make_heatmap.py 2026-06-01 2026-06-10   # explicit range
```

Then write the output to the vault with frontmatter and open it:

```bash
mkdir -p ~/vault/g245/5e-1/1e-1n
OUT=~/vault/g245/5e-1/1e-1n/$(date +%Y.%m.%d)-block-ritual-heatmap.md
{
  printf -- '---\ntitle: "-1₦ Block Ritual Heatmap"\ndate: %s\ntype: report\ntags: [g245, neon, -1n, rituals]\n---\n\n' "$(date +%Y-%m-%d)"
  python3 ~/.claude/skills/1-1n/make_heatmap.py <START> <END>
} > "$OUT"
open "obsidian://open?vault=vault&file=g245%2F5e-1%2F1e-1n%2F$(basename "$OUT")&newTab=true"
```

Then append four sections, in order:

1. **Commentary.** Phase shifts, weakest rituals. Keep it factual and brief.
2. **Week-over-week.** Append the helper's output, then a short **Read.** paragraph
   naming which days drove the 分 delta (one dead day often explains most of it) and
   whether 0g was over/under its ≤100/day budget (fen.md, Goaling bonus budget):
   ```bash
   python3 ~/.claude/skills/1-1n/fen_compare.py <START> <END> >> "$OUT"
   ```
   It compares START..END with the 7 days before it: ritual density, Σ/P/Q 分 from
   0分, per-day Σ, and mean block 分 with vs without each ritual (correlational;
   say so, never call it an effect).
3. **-1g suggestion eval.** Append the helper's output. It reads the
   `v_logs/-1g-suggest.*.jsonl` records the -2n goal card and the -1g form
   (`mode: form`, logged since 2026-11-16; a pool of one, the 0₲ ghost, until 2026-12-26,
   then up to 4: 0g, `hist` and `carry` from lib/goal_history.py) write on every render
   (pick / custom / skip, optional `-w -s -b -d` reason code) and reports pick
   rate per source and block, how often a typed goal was in the pool but
   outranked vs absent, and whether picked goals were `- [x]` by block end.
   Add one line naming the weakest source and whether the fix is ranking or
   a missing source. Pick rate is a preference label, not an outcome.
   ```bash
   python3 ~/.claude/skills/1-1n/suggest_eval.py <START> <END> >> "$OUT"
   ```
4. **Five ideas (分-positive, not trade-offs).** Five ways to raise ritual hit rates
   that also *increase* total 分 rather than shifting it between columns or
   inflating it via rule changes. Ground each in a number from this week's tables.
   Prefer mechanisms (daemon defaults, auto-award checks, capture at creation)
   over willpower. Before writing, read the Ideas sections of the last 3 reports
   in `1e-1n/` and don't repeat one unless its numbers moved; if repeating, say why.
   Mark unverified causal claims as such.

## Mark done + release the claim

Once the report and its four sections are written, the weekly `1 -1n` card is
done. Close it with the fast /did path, then release the dtd claim the `/1-1n`
prompt took:

```bash
python3 ~/i446-monorepo/tools/did/run.py "1 -1n"
python3 ~/i446-monorepo/tools/did/agent_claims.py release >/dev/null 2>&1
```

- Only when the run covered the default trailing week. A backfill for an
  explicit `START END` closes nothing.
- `already done this week ... no credit` is a clean finish: the card was closed
  earlier in its cycle.
- Run from inside `/1-i446` (which folds this habit in since 2026-12-14), run
  only the first line: the session's claim there is the `1 i446` card's.
- If the generator failed or a section is missing, leave the card open and say
  what is missing.

## Icons (the build-order rituals)

| Symbol | Ritual | Source |
|--------|--------|--------|
| ☀️ | prayer (salah) | Build order: ☀️ stamp on the block header (written by /ص, prayer_marker, did-fast). Past days from `vault/g245/v_logs/YYYY.MM.DD-build-order.md`, today from live `build-order.md` |
| 📧 | inbox processed | Build order: 📧 stamp on the block header (written by the -1ibx card close, -2n/inbound, and did-fast when an ibx/slack/teams 0n habit is marked). Toggl description starting with `ibx` as fallback |
| 🎯 | goal set for block (-1g) | Build order `## -1₲` section: non-empty checkbox under the block header. Past days from `vault/g245/v_logs/YYYY.MM.DD-build-order.md`, today from the live `build-order.md` |
| ⏱️ | time logged | Toggl entry whose description starts with `-1t` / `-1l` / `0t` / `0l` (`0l, food log` counts). Not the header ⏱️ stamp and not the `😈 -1t` / `😈 -1l` card closes: the daemon auto-awards both from Toggl coverage, so they mark tracked time, not the ritual |
| ✓ | task completed | Todoist completed tasks (`/api/v1/tasks/completed`) by completed_at |

## Interface layer (🖥️ desk / 📱 mobile)

Shown after a `·` in each cell, kept out of ritual density. Rows come from the
synced `vault/i447/i446/source-log/` (`lib/jmsource.py`: first-party Todoist and
Toggl writes plus every Claude prompt via `scripts/ai-timing-log.sh`) and phone
captures in `z_ibx/{,archive/*/}phone/`. Device IPs, the highgarden router MAC
and LAN, and daemon vias live in `config/devices.json`.

- 📱: `1p-app`/`watch` source (janus-mobile, /卯), ssh from a phone IP, phone captures.
- 🖥️: interactive use on ix; laptop only when `net == highgarden` or ssh'd in from the home LAN (JM's rule).
  A laptop ssh'd into ix over Tailscale counts as 🖥️ when the laptop's own source-log rows report `net == highgarden` in the same block (an ssh row's `net` is ix's network, not the client's). Before 2026-12-07 these were dropped, so 🖥️ in earlier reports is undercounted.
- Ignored: daemon vias, non-tty writes, laptop over Tailscale with no highgarden row from it that block, laptop off-network, Todoist/Toggl's own apps (no device info).
- Headless Claude runs (`claude -p` from cron or a daemon) are non-tty: `ai-timing-log.sh` logs them `tty: false` since 2026-11-16, and earlier rows are corrected from the session transcripts on the host that ran them (entrypoint `sdk-cli`). Before that the hourly d357-auto-file cron lit 🖥️ in every block, so 🖥️ figures in reports up to 2026.11.16 are inflated.
- `net`/`ssh_from`/`tty` exist only from 2026-11-02, so earlier laptop work is unclassified.

## Blocks (地支, 04:00 wake)

`卯` 04-06, `辰` 06-08, `巳` 08-10, `午` 10-12, `未` 12-14, `申` 14-16, `酉` 16-18, `戌` 18-20, `亥` 20-22. Sleep blocks (子/丑/寅, 22:00-04:00) are omitted. This is the convention the build order and the 0分 sheet's G:O columns are written with (build-order-daemon, janus, -2n all share it).

## Notes

- Times are bucketed in America/Los_Angeles (DST-aware). Toggl is queried with bare dates; an explicit UTC offset shifts the window a day whenever it disagrees with local time.
- Toggl key loads via `~/i446-monorepo/mcp/toggl_server/toggl_cli.py`; Neon path is `~/OneDrive/vault-excel/Neon分v14-export.xlsx` (the values-only view the book publishes every block; v12.2 retired 2026-12-19); Todoist token is embedded.
- If a source fails, the script still renders and appends an HTML comment with the warning.
- All reports live in `vault/g245/5e-1/1e-1n/YYYY.MM.DD-block-ritual-heatmap.md`. Each run writes a new dated file.
