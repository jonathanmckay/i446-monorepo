---
name: "1nd"
description: "Log completion of a 1₦+ weekly task and add its points to today's 0分 tab."
user-invocable: true
---

# Log 1₦+ Task Done (/1nd)

Mark a weekly 1₦+ task as complete by adding its points to the appropriate column in today's row in the 0分 sheet.

Neon writes go through the excel-http daemon (`lib/neon/excel.py`); never write a cell with raw AppleScript.

## Usage

```
/1nd <task> [points]
```

- `<task>` — the task name as it appears in row 1 of the 1₦+ sheet (case-insensitive partial match OK)
- `[points]` — optional. If omitted, link to the e(分) cell in 1₦+ (row 3) rather than hardcoding the number

## Steps

### Step 1: Parse input

Extract `<task>` and optional `[points]`.

### Step 2: Look up task in 1₦+ sheet

Scan row 1 of the `1₦+` sheet (starting at column B) to find the column matching `<task>` (partial, case-insensitive OK). Note the **column letter** — you'll need it to build a cell reference.

- Row 1 = task names (starts at column B)
- Row 2 = p(t) values
- Row 3 = e(分) default points
- Rows 4+ = weekly data rows (column A = period code like "sf21", column B = week index like "3.5")
- **Current week row** = find the row where column B matches `M.W`, the 4-4-5 fiscal-week label: get it from `python3 -c 'import sys; sys.path.insert(0, "/Users/mckay/i446-monorepo/lib"); from neon import weeks; from datetime import date; print(weeks.fiscal_week_label(date.today()))'`. Week `1.1` starts on the first Sunday on/after Jan 1; Sundays fill slots in order; months 3/6/9/12 hold 5 rows, the rest 4. It is NOT calendar week-of-month (Sun Aug 30 2026 → `9.1`, Thu Oct 1 2026 → `9.5`). All rows have col A pre-populated, so do NOT use "last non-empty col A" — that will land on the wrong row. Instead match col B as text.

Both lookups through the daemon client (read only):

```bash
python3 - <<'EOF'
import sys; sys.path.insert(0, "/Users/mckay/i446-monorepo/lib")
from neon import excel, cols, weeks
from datetime import date
TASK = "TASK"
hdr = excel.read_range("1n+", "B1:AJ1")
if not hdr.get("ok"):
    sys.exit(f"1n+ header read failed: {hdr}")
# first header containing TASK, case-insensitive, scanning B..AJ
col = next((cols.col_letter(i + 2) for i, h in enumerate(hdr["rows"][0])
            if TASK.lower() in h.lower()), "")
label = weeks.fiscal_week_label(date.today())
print("colLetter", col, "| week", label, "| weekRow", excel.lookup_row("1n+", label))
EOF
```

An empty `colLetter` or a `weekRow` of `None` means not found: stop and report.

### Step 3: Map task to 0分 column

Use this table to determine which column in the 0分 sheet to add points to:

| 1₦+ task (row 1)  | 0分 column | Label | Confidence |
|--------------------|------------|-------|------------|
| `5^1 s`            | AC         | 个    | confirmed  |
| `5^1 g`            | AC         | 个    | high       |
| `i9 HPM`           | AA         | i9    | high       |
| `社+hcbp`          | AH         | 社    | medium     |
| `时→f692`          | Z          | 0₲    | medium     |
| `f693`             | AA         | i9    | medium     |
| `i9/m7`            | AA         | i9    | medium     |
| `1 -2₲`            | AC         | 个    | confirmed  |
| `VM\|LI\|MSGR`     | AA         | i9    | confirmed  |
| `-1₦ checkin`      | Y          | -1₦   | confirmed  |
| `f694`             | AB         | m5    | low        |
| `1 xk88`           | AH         | 社    | medium     |
| `1 xk87`           | AG         | xk    | medium     |
| `周末 + aos`        | AG         | xk    | medium     |
| `5^1*2 c084`       | AC         | 个    | medium     |
| `一起饭`            | AG         | xk    | confirmed  |
| `s897`             | AH         | 社    | high       |
| `5^1 hcmc`         | AD         | 媒    | high       |

For any task marked "low" confidence, confirm with the user before writing. Update this table as mappings are confirmed.

### Step 4: Add points to today's 0分 row

Writes to the 0分 sheet MUST go through the excel-http daemon on Ix, using the Python client (not a hand-rolled `curl`: the client tags the request so a queued or timed-out write is never applied twice) — daemon writes are journaled in an audit ledger with a `src` label and chain-checked. Never raw AppleScript/ix-osa.sh for 0分. Formula-append semantics are handled server-side (empty cell, bare number, existing formula chain all normalized automatically) — do not replace the value.

```bash
python3 - <<'EOF'
import sys; sys.path.insert(0, "/Users/mckay/i446-monorepo/lib")
from neon import excel
resp = excel.append("0分", "<COL>", date="<M/D>", value="+POINTS_EXPR", src="1nd <task>")
if excel.is_queued(resp):
    print("queued (accepted; lands when Excel is back)")
elif resp.get("ok"):
    print(resp.get("formula"), resp.get("chain"))
else:
    sys.exit(f"0分 append failed: {resp}")
EOF
```

- `<COL>` — the 0分 column from Step 3
- `<M/D>` — today's date (e.g. `3/30`)
- `<task>` — the task name, so the audit ledger records which 1₦+ task this was
- If **no points override**: `POINTS_EXPR` = `'1n+'!{colLetter}{weekRow}` where `weekRow` is the current week's row (the row whose column B equals the 4-4-5 fiscal M.W label from Step 2 — never "last non-empty col A"), i.e. `value="+'1n+'!{colLetter}{weekRow}"`.
- If **points override provided**: `POINTS_EXPR` = the literal number (e.g. `+30`)

A reply where `excel.is_queued(resp)` is true counts as success: confirm as usual and do not rerun (a rerun stacks the points twice). On any other failure, including a timeout, stop and report the error; never fall back to AppleScript or `curl`.

The response includes `"chain": "ok"|"broken"|"new"`; if `"chain": "broken"` appears, report it to the user — the cell was edited outside the daemon.

### Step 5: Confirm

One line:
```
✓ <task> → +<points> to <col> (<label>)
```

## Notes

- The Step 2 lookups are reads through the daemon client. If you must read
  with AppleScript instead, pipe it through `~/.claude/skills/_lib/ix-osa.sh`
  (read only; it hard-fails with exit 3 if Ix is unreachable); do NOT
  fall back to local `osascript`. Local writes cause OneDrive merge conflicts.
- The 0分 write (Step 4) goes through the excel-http daemon client
  (`excel.append`), never ix-osa.sh —
  daemon writes are journaled with a `src` label and chain-checked.
- The 0分 sheet date column is **B** (M/D format, e.g. `3/30`)
- Always **append**, never overwrite — the daemon's `/append` normalizes the
  formula chain server-side, so repeated invocations stack
- If the task maps to two columns (e.g. `社+hcbp` could be AH and AF), default to the primary one (AH) unless the user specifies otherwise
