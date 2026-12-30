#!/usr/bin/env python3
"""Stand-in for tools/did/did-fast.py: logs its argv; for --ritual <tag> stamps
the ritual's emoji on the current block header of the scratch build order
(HOME is the scratch home). No Todoist, no Neon, no network."""
import datetime as dt, json, os, sys, time
from pathlib import Path
assert "neg1n-proof-" in str(Path.home()), "stub did-fast must only run under the proof server's temp HOME"
with open(Path.home() / "didfast-calls.jsonl", "a") as f:
    f.write(json.dumps({"at": time.time(), "argv": sys.argv[1:]}, ensure_ascii=False) + "\n")
if "--ritual" in sys.argv:
    sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
    import neon_blocks as nb
    tag = sys.argv[sys.argv.index("--ritual") + 1]
    emoji = nb.ritual_by_tag()[tag]["emoji"]
    block = nb.current_block(dt.datetime.now().hour)
    with nb.build_order_lock():
        text, changed = nb.stamp_emoji(nb.BUILD_ORDER.read_text(encoding="utf-8"), block, emoji)
        if changed:
            nb.BUILD_ORDER.write_text(text, encoding="utf-8")
    print(json.dumps({"ok": True, "tag": tag, "stub": True}))
