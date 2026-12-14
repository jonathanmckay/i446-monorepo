#!/usr/bin/env python3
"""check_links.py: every clickable link in an hpm update must open for the
person it is sent to.

    check_links.py "<update.md>" [...]     exit 0 clean, 1 with a line per bad link

The update leaves the vault as mail, Teams or Word. A Markdown link to a file
beside the draft ("2026-12-06-hpm-v2-assets/deck.pptx", "../z_asts/deck.pptx")
survives the export as a dead "http://2026-12-06-hpm-v2-assets/deck.pptx"
(2026-12-14: the CSO could not open the GTA VI war-room deck). So a link's
target must be an https/http URL on a real host, or mailto. Images are left
alone: they are embedded on export, not clicked.

Checked: [text](target), [text]: target reference definitions, <a href="…">
and bare <scheme://…> autolinks. Not checked: the sources digest, which is a
working file and records local synced copies on purpose.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

INLINE = re.compile(r"(!?)\[((?:[^\]\\]|\\.)*)\]\(\s*(<[^>]*>|(?:[^()\s]|\([^()]*\))*)(?:\s+\"[^\"]*\")?\s*\)")
REFDEF = re.compile(r"^\s{0,3}\[([^\]]+)\]:\s*(\S+)")
HREF = re.compile(r"<a\s[^>]*href=[\"']([^\"']*)[\"']", re.I)
AUTO = re.compile(r"<([a-zA-Z][a-zA-Z0-9+.-]*:[^>\s]+)>")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}


def problem(target: str) -> str | None:
    """Why `target` will not open for a recipient; None when it will."""
    t = target.strip().strip("<>")
    if not t:
        return "empty target"
    if t.startswith("#"):
        return None                                   # a heading in the same document
    parts = urlsplit(t)
    scheme = parts.scheme.lower()
    if scheme == "mailto":
        return None
    if scheme in ("http", "https"):
        host = (parts.hostname or "").lower()
        if not host:
            return "no host"
        if host in LOCAL_HOSTS or host.endswith(".local"):
            return "points at this machine"
        if "." not in host:
            return "host is not a site (a local path exported as a URL)"
        return None
    if scheme and len(scheme) > 1:                    # file:, obsidian:, vscode:, data: ...
        return "%s: link, opens only on JM's machine" % scheme
    return "local path, not a URL"


def bad_links(text: str) -> list[tuple[int, str, str, str]]:
    """[(line number, label, target, reason)] for every link that will not open."""
    out, fenced = [], False
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced:
            continue
        bare = re.sub(r"`[^`]*`", "", line)           # a path in code is text, not a link
        found = [(m.group(2), m.group(3)) for m in INLINE.finditer(bare) if not m.group(1)]
        m = REFDEF.match(bare)
        if m:
            found.append((m.group(1), m.group(2)))
        found += [("<a>", h) for h in HREF.findall(bare)]
        found += [("", a) for a in AUTO.findall(bare)]
        for label, target in found:
            why = problem(target)
            if why:
                out.append((n, label, target.strip("<>"), why))
    return out


def main(argv: list[str]) -> int:
    if not argv:
        sys.exit(__doc__.split("\n\n")[1])
    failed = False
    for name in argv:
        path = Path(name).expanduser()
        bad = bad_links(path.read_text(encoding="utf-8"))
        for n, label, target, why in bad:
            failed = True
            print("%s:%d  [%s](%s)  %s" % (path.name, n, label[:50], target[:90], why))
        if not bad:
            print("%s: links ok" % path.name)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
