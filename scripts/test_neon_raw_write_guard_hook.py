"""scripts/neon-raw-write-guard-hook.py: raw AppleScript writes to Neon are refused."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

HOOK = Path(__file__).parent / "neon-raw-write-guard-hook.py"
_spec = importlib.util.spec_from_file_location("neon_raw_write_guard", HOOK)
g = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(g)

# The command that caused the 2026-11-26 drift, as the session ran it.
INCIDENT = '''osascript <<'EOF'
tell application "Microsoft Excel"
  set ws to sheet "hcbi" of workbook "Neon分v12.2.xlsx"
  if (string value of range "B332" of ws) is not "11/26" then error "row moved"
  set f to formula of range "Y332" of ws
  set formula of range "Y332" of ws to (f & "+15")
  return (formula of range "Y332" of ws)
end tell
EOF'''


def test_the_incident_command_is_blocked():
    assert g.blocked(INCIDENT) and "did-fast.py" in g.blocked(INCIDENT)
    assert g.blocked("ssh ix 'osascript -e \\'tell application \"Microsoft Excel\" to set value of "
                     "range \"AL334\" of sheet \"0n\" of active workbook to 60\\''")
    assert g.blocked('~/i446-monorepo/scripts/ix-osa.sh <<X\ntell application "Microsoft Excel"\n'
                     'set value of cell "D5" of sheet "1分+1s" of workbook "Neon分v12.2.xlsx" to "x"\nend tell\nX')


def test_reads_saves_and_other_workbooks_pass():
    read = INCIDENT.replace('  set formula of range "Y332" of ws to (f & "+15")\n', "")
    assert g.blocked(read) is None                                    # `set f to formula of …` is a read
    assert g.blocked('osascript -e \'tell application "Microsoft Excel" to save workbook "Neon分v12.2.xlsx"\'') is None
    assert g.blocked('osascript -e \'tell application "Microsoft Excel" to set value of range "C4" of '
                     'sheet "xk20" of workbook "xk887.xlsx" to 3\'') is None
    assert g.blocked('python3 tools/did/did-fast.py "+15 @hcbp walk"') is None
    assert g.blocked('grep -rn "set formula of" tools/') is None       # no AppleScript run
    assert g.blocked("") is None


def test_hook_exit_codes():
    def run(cmd, tool="Bash"):
        return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(
            {"tool_name": tool, "tool_input": {"command": cmd}}), capture_output=True, text=True)
    r = run(INCIDENT)
    assert r.returncode == 2 and "excel-http daemon" in r.stderr
    assert run("ls").returncode == 0
    assert run(INCIDENT, tool="Read").returncode == 0
    assert subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True).returncode == 0
