#!/usr/bin/env python3
"""vault_health.py — the /1-i446 weekly vault-health review.

Runs a set of rules over the vault and the machinery that keeps it alive,
auto-fixes what is safe to fix, writes a dated report to z_meta/, and upserts
ONE 😈 Todoist task whose description lists only the items that need JM's
decision (dtd's agent gesture injects that description into the Claude
prompt, so starting the task opens the review with the list in hand).

Checks (v1, 2026-09-27):
  singletons     folders under the ~3-doc rule (tools/vault/singleton-audit.py scan)
  duplicate-notes one note name held by 2+ live notes outside dated folders,
                 with the notes that bare-link it (added 2026-10-09 after
                 hcmc/epcn.md and hcmp/epcn.md diverged unnoticed)
  syncthing      device connectivity, folder state, remote completion, errors
  git-autopush   ~/vault and ~/i446-monorepo: stuck rebase, stale commit,
                 unpushed commits, autopush log warnings
  github-contrib what GitHub holds and credits for both repos: pushed branch
                 fresh, commits attributed to the account, nothing stranded
                 off the default branch, the week's commits counted as
                 contributions (added 2026-11-22: 4,238 wip snapshots had
                 counted for nothing since main last moved on 09-24)
  skills-backup  ~/.claude/skills (in the monorepo since 10-17) last-commit freshness
  onedrive-neon  Neon workbook mtime (and Ix↔Straylight parity when run off Ix)
  time-machine   destination configured + latest backup age
  ix-cron        Ix's live crontab matches the committed config/ix.crontab
  launchd        Ix's com.jm.* launch agents: any that is stopped with a non-zero
                 last exit (added 2026-11-21: lease-report had failed daily
                 on a deleted script, extract-creds since May, unseen)
  ix-memory      Ix over 7 days (tools/vault/ix_mem_sample.py, cron */15): reboots,
                 jetsam / panic / Chrome hang reports, Chrome restarts, extra Chrome
                 instances (non-default user-data-dir), Chrome footprint and swap
                 peaks (added 2026-11-03 after the 10-29 23.6 GB Chrome jetsam)
  lease-signer   the AppFolio lease countersigner on Ix (tools/m5x2-automations):
                 daemon alive, no open 2FA alert, and a proof the AppFolio
                 session works (sign / auto-relogin / daily probe) under 2 days
                 old (added 2026-11-12 after the session sat expired for two weeks)
  meta-work      i447 + infra hours as a share of waking Toggl hours, 8 trailing
                 weeks; reporting only (added 2026-11-24, jm-ai-risks risk 4)
  task-coverage  share of the last 7 days' 分 and Toggl minutes that hang off a
                 Todoist task and carry their surface (personal-dashboard
                 task_coverage.py); warns below its targets, so a writer that
                 forgets its task shows within a week (added 2026-12-06,
                 i446-data-architecture.md item 5)
  skill-prune    up to five skills unused for 60 days, suggested for retirement,
                 and retired skills that came back (added 2026-11-24, risk 3)
  skill-claims   skills whose name matches a recurring Todoist card but that
                 aren't linked to dtd (agent_claims.SKILL_CLAIMS) or recorded
                 as declined (SKILL_NO_CLAIM) (added 2026-10-11)
  alerts         z_ibx/alerts.jsonl entries from the last 7 days, grouped
  duplicates     Downloads name clashes queued by tools/triage: `name (1).ext`
                 or a JPG beside its HEIC, with different bytes, on this host.
                 Review items; byte-identical copies are trashed daily by
                 triage itself (added 2026-10-27)

Auto-fixes (only ever these): trigger a Syncthing rescan on a folder that is
out of sync; trash a queued Downloads name clash whose bytes now match its
original (not on --dry-run); sweep stray notes (sweep_notes, 2026-12-05:
root-level .md notes and the unmerged lines of Syncthing conflict copies go
into z_ibx/new-notes.md for /notes, empty ones and Obsidian workspace
conflict copies are deleted; also run daily by daily_watch.py). Everything
else is surfaced, never changed.

Usage:
    vault_health.py            # run, write report, upsert task
    vault_health.py --dry-run  # run and print, no report/task
    vault_health.py --json
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import importlib.util
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field, asdict
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Los_Angeles")
VAULT = Path.home() / "vault"
MONO = Path.home() / "i446-monorepo"
REPORT_DIR = VAULT / "z_meta"
ALERTS = VAULT / "z_ibx/alerts.jsonl"
# 2026-12-19: the workbook watched is the values-only reader the book publishes
# every block (tools/neon-ledger/export_reader.py); v12.2 is retired.
# ~/OneDrive is a link on Ix only; Straylight keeps the same folder under
# CloudStorage (2026-12-05: a by-hand run there reported the workbook missing).
NEON_PATHS = [Path.home() / "OneDrive/vault-excel/Neon分v14-export.xlsx",
              Path.home() / "Library/CloudStorage/OneDrive-Personal/vault-excel/Neon分v14-export.xlsx"]
NEON = next((p for p in NEON_PATHS if p.exists()), NEON_PATHS[0])
SKILLS = Path.home() / ".claude/skills"
PERM_SYNC_DIR = MONO / "scripts/.perm-sync"
PERM_SYNC_HOSTS = ("ix", "straylight")
ST_CONFIG = Path.home() / "Library/Application Support/Syncthing/config.xml"
ST_URL = "http://127.0.0.1:8384"
AUTO_MARK = "😈"
# 2026-10-17: the review is the recurring weekly card '1 i446' (every Saturday, i447 project),
# not a one-off filed each run. The run only refreshes its description; JM completes it in
# dtd for the [15], so the script never closes it.
TASK_CONTENT = "1 i446 (20) [15]"
TASK_LABELS = ["i447"]
TASK_KEY = "1 i446"
TASK_PROJECT = "6Crfmq5PmPjqrx4x"   # i447

APPLY = True   # main() clears it for --dry-run / --json so no auto-fix deletes anything

_SA = importlib.util.spec_from_file_location("singleton_audit", Path(__file__).with_name("singleton-audit.py"))
singleton_audit = importlib.util.module_from_spec(_SA); sys.modules["singleton_audit"] = singleton_audit
_SA.loader.exec_module(singleton_audit)


@dataclass
class Finding:
    check: str
    status: str            # ok | warn | fail
    summary: str
    detail: list = field(default_factory=list)
    review: bool = False   # needs JM's decision → goes into the Todoist task
    fixed: str | None = None


def on_ix() -> bool:
    return socket.gethostname().lower().startswith("ix")


def sh(cmd: list[str] | str, timeout: float = 30.0, shell: bool = False) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=shell)
        return (r.stdout or "") + (r.stderr or "")
    except Exception as e:  # noqa: BLE001
        return f"ERROR: {e}"


def ix(cmd: str, timeout: float = 30.0) -> str:
    """Run a shell command on Ix (no-op passthrough when already there)."""
    if on_ix():
        return sh(cmd, timeout, shell=True)
    return sh(["ssh", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes", "ix", cmd], timeout)


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------
def check_singletons() -> Finding:
    rows = singleton_audit.scan()
    if not rows:
        return Finding("singletons", "ok", "no folders under the ~3-doc rule")
    detail = [f"{r['rel']}/ — {', '.join(r['files']) or 'note only'}" for r in rows]
    return Finding("singletons", "warn", f"{len(rows)} folder(s) under the ~3-doc rule", detail, review=True)


WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\]|#^]+)(?:[#^][^\]|]*)?(?:\|[^\]]*)?\]\]")
# Note names that legitimately repeat. Grow this from /1-i446 answers, the way
# singleton-audit.py's EXCLUDE_PREFIXES records confirmed exceptions.
DUP_NAMES_OK = {
    "claude",       # per-folder CLAUDE.md instruction files, one per tree by design
    "portfolio",    # h335/m5x2/fund-*/portfolio/portfolio.md, one folder note per fund
    # 2026-10-11 /1-i446 answers:
    "m405", "c313", "rl16", "w225",  # property note vs its portfolio-sales-narrative section
    "reviews",      # h335/f693/reviews (performance) vs hcmc/reviews (books), both folder notes
    "older",        # h335/m5x2/r202/**/older/ archive-bucket folder notes
}


def _skip_dir(rel: str) -> bool:
    """Same exclusions as the singleton audit (archives, mirrors, transcripts)."""
    parts = rel.split("/")
    if any(p in singleton_audit.EXCLUDE_NAMES or p.startswith(".") for p in parts):
        return True
    return any(rel == e or rel.startswith(e.rstrip("/") + "/") for e in singleton_audit.EXCLUDE_PREFIXES)


def _dated(rel: str) -> bool:
    return any(singleton_audit.DATE_DIR_RE.match(p) for p in rel.split("/")[:-1])


def scan_duplicate_notes(vault: Path = VAULT) -> dict[str, dict]:
    """{name: {"paths": [rel...], "linked_from": [rel...]}} for every note
    name held by 2+ live notes outside dated folders (o314/2019/life.md vs
    o314/2020/life.md is a journal, not a conflict). linked_from lists notes
    with a bare [[name]] link, i.e. the ones Obsidian resolves by guessing."""
    notes: dict[str, list[str]] = {}
    for root, dirs, files in os.walk(vault):
        rel = os.path.relpath(root, vault)
        rel = "" if rel == "." else rel
        if rel and _skip_dir(rel):
            dirs[:] = []
            continue
        for f in files:
            if f.endswith(".md"):
                notes.setdefault(f[:-3].lower(), []).append(f"{rel}/{f}" if rel else f)
    out = {}
    for k, paths in notes.items():
        live = sorted(p for p in paths if not _dated(p))
        if len(live) > 1 and k not in DUP_NAMES_OK:
            out[k] = {"paths": live, "linked_from": []}
    if not out:
        return out
    for paths in notes.values():
        for src in paths:
            try:
                text = (vault / src).read_text(errors="ignore")
            except OSError:
                continue
            for m in WIKILINK_RE.finditer(text):
                name = m.group(1).strip()
                key = (name[:-3] if name.lower().endswith(".md") else name).lower()
                if "/" not in name and key in out and src not in out[key]["linked_from"]:
                    out[key]["linked_from"].append(src)
    return out


def check_duplicate_notes() -> Finding:
    dups = scan_duplicate_notes()
    if not dups:
        return Finding("duplicate-notes", "ok", "no note name is shared by two live notes")
    detail = []
    for k, v in sorted(dups.items(), key=lambda kv: (-len(kv[1]["linked_from"]), kv[0])):
        lf = sorted(v["linked_from"])
        tail = (f" — [[{k}]] from {', '.join(lf[:3])}" + (f" +{len(lf) - 3}" if len(lf) > 3 else "")) if lf else ""
        detail.append(f"{k}: {' | '.join(v['paths'])}{tail}")
    return Finding("duplicate-notes", "warn",
                   f"{len(dups)} note name(s) held by 2+ live notes (merge, rename, or confirm as OK)",
                   detail, review=True)


# ---------------------------------------------------------------------------
# Vault-wide style (2026-10-21, JM: "add a vault-wide style check to 1-i446").
# Rules from z_meta.md › Style Guide › Filenames / Titles:
#   filename   ASCII kebab-case (code first; scripts live in title/aliases)
#   arabic     no Arabic in titles (RTL breaks sorting, links and the TUIs)
#   translated no bilingual titles: English OR Chinese, not both
#   long       titles in as few characters as possible (> STYLE_TITLE_MAX)
# Excluded: archives/mirrors (_skip_dir), dated journal folders, and d359
# (people notes are Title Case names by design). Grow STYLE_OK from /1-i446
# answers the way DUP_NAMES_OK does.
# ---------------------------------------------------------------------------
STYLE_TITLE_MAX = 40
STYLE_SKIP_TOP = {"d359"}
STYLE_OK: set[str] = {               # relative paths confirmed as exceptions
    # Script-written (2026-10-24 style sweep): h335/stats is generated by monorepo tools.
    "h335/stats/2026-02-m5x2-0-II-analysis.md", "h335/stats/2026.02-r202-COGS-analysis.md",
    "h335/stats/m5x2m_detailed_report.md", "h335/stats/m5x2-jan-2026-visualizations.md",
    "h335/stats/r202-pnl-analysis.md", "h335/stats/r203-comprehensive-analysis.md",
    # i447/i446 is exempt from vault styling (transcripts, monorepo docs).
    "i447/i446/README-session-tracking.md", "i447/i446/claude-code-permissions.md",
    "i447/i446/i446-workiq-workflows.md",
    "m5x2/STYLE.md",                 # meta-docs standard: README/STYLE/TODO/DECISIONS are uppercase
    # Book short titles that are 41-42 characters; cutting them loses the title.
    "hcmc/reviews/undated/harry-potter-and-the-order-of-the-phoenix.md",
    "hcmc/reviews/undated/la-reine-dans-le-palais-des-courants-dair.md",
    "hcmc/reviews/undated/zen-and-the-art-of-motorcycle-maintenance-an-inquiry-into-values.md",
}
STYLE_FILENAME_OK = {"CLAUDE.md", "CONTEXT.md"}   # instruction files are uppercase by design
_KEBAB_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]*$")
_ARABIC_RE = re.compile(r"[؀-ۿ]")
_CJK_RE = re.compile(r"[一-鿿]")
_CODE_RE = re.compile(r"^[a-z]+\d+[a-z0-9+]*$|^\d+[a-z]+$")   # h335, m5x2, 0g: codes, not words
_TITLE_RE = re.compile("^title:\\s*[\"']?(.*?)[\"']?\\s*$", re.M)
STYLE_RULES = ("filename", "date", "arabic", "translated", "long")
# Dates in filenames are YYYY-MM-DD (periods YYYY-MM, YYYY-qN) (2026-10-24).
# Flags the shapes old imports produced: 20180731, 2-92018 / 2-9-2018, 2022q1,
# and month-first periods (08-2024).
_BAD_DATE_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:[0-2]\d|3[01])(?!\d)"
                          r"|(?<!\d)\d{1,2}-\d{1,2}-?(?:19|20)\d{2}(?!\d)"
                          r"|(?<!\d)(?:19|20)\d{2}q[1-4]"
                          r"|(?<![\d-])(?:0[1-9]|1[0-2])-(?:19|20)\d{2}(?!\d)"   # 08-2024 (MM-YYYY)
                          r"|(?<!\d)(?<!\d-)(?:0[1-9]|1[0-2])-(?:19|20)\d{2}(?!\d)")


def _latin_words(title: str) -> list[str]:
    return [w for w in re.findall(r"[A-Za-z][A-Za-z'&-]*", title) if not _CODE_RE.match(w.lower())]


def scan_style(vault: Path = VAULT) -> dict[str, list[tuple[str, str]]]:
    """{rule: [(rel_path, title), ...]} for every live note off the style guide."""
    out: dict[str, list[tuple[str, str]]] = {r: [] for r in STYLE_RULES}
    for root, dirs, files in os.walk(vault):
        rel = os.path.relpath(root, vault)
        rel = "" if rel == "." else rel
        if rel and (_skip_dir(rel) or rel.split("/")[0] in STYLE_SKIP_TOP or _dated(rel + "/x")):
            dirs[:] = []
            continue
        for f in sorted(files):
            if not f.endswith(".md"):
                continue
            r = f"{rel}/{f}" if rel else f
            if r in STYLE_OK:
                continue
            try:
                head = (Path(root) / f).read_text(errors="ignore")[:800]
            except OSError:
                continue
            m = _TITLE_RE.search(head)
            title = m.group(1).strip() if m else ""
            if not _KEBAB_RE.match(f[:-3]) and f not in STYLE_FILENAME_OK:
                out["filename"].append((r, title))
            if _BAD_DATE_RE.search(f[:-3]):
                out["date"].append((r, title))
            if _ARABIC_RE.search(title):
                out["arabic"].append((r, title))
            elif _CJK_RE.search(title) and len(_latin_words(title)) >= 2:
                out["translated"].append((r, title))
            if len(title) > STYLE_TITLE_MAX:
                out["long"].append((r, title))
    return out


ROOT_FILES_OK = {"CLAUDE.md"}   # plus dotfiles (git, Syncthing, Obsidian config)
# ~ layout (i447/i448/home-folder-tree.md): vault, files, code + macOS folders.
# Symlinks (bin, OneDrive, Dropbox, screenshots, i446-monorepo, ext) are
# pointers by design and pass unless broken. Dotfiles are ignored.
HOME_OK = {"vault", "files", "code", "Applications", "Desktop", "Documents", "Downloads",
           "Library", "Movies", "Music", "Pictures", "Public",
           "health"}  # tools/health SQLite store, kept out of the vault on purpose (1-i446 2026-12-26)
_JUNK_RE = re.compile(r"backup|recovery|pre-migration|-bak\b|^tmp$|\d{8}", re.I)


def _home_dest(e: Path) -> str:
    """Suggested home for a stray top-level item in ~ (a hint for review, never applied)."""
    if e.is_symlink():
        return "broken symlink: remove"
    if _JUNK_RE.search(e.name):
        return f"~/.to-delete/{dt.date.today():%Y-%m-%d}/"
    if e.suffix.lower() in {".xlsx", ".xlsm", ".xls"}:
        return "OneDrive (Excel lives there)"
    if e.is_dir() and ((e / ".git").exists() or e.name.endswith("-worktrees")):
        return "~/code/"
    if e.suffix.lower() == ".md":
        return "~/vault/<domain>/"
    return "~/files/<domain>/ (or ~/files/archive/)"


SWEEP_MIN_AGE_S = 3600          # leave a note that is still being written
_CONFLICT_RE = re.compile(r"^(?P<stem>.+)\.sync-conflict-\d{8}-\d{6}-[A-Z0-9]+(?P<ext>\.[^.]+)?$")
_SWEEP_SKIP_DIRS = {".git", ".stversions", ".trash", "node_modules"}
_SWEEP_GENERATED = {".ai-transcripts"}   # exports rebuilt from source: a conflict copy holds nothing of JM's
# Rewritten by scripts all day and archived daily: a conflict copy is old state.
_SWEEP_STATE_FILES = {"g245/5e-1/build-order.md"}
SWEEP_MAX_LINES = 40            # more unmerged lines than this is a diverged file, not a note: left for review


def _trash(p: Path, trash: Path | None = None) -> None:
    """Move to the Trash, never unlink: conflict copies are gitignored, so
    the Trash is their only undo."""
    trash = trash or Path.home() / ".Trash"
    trash.mkdir(parents=True, exist_ok=True)
    dest, n = trash / p.name, 1
    while dest.exists():
        dest, n = trash / f"{p.stem} {n}{p.suffix}", n + 1
    shutil.move(str(p), str(dest))


def _inbox_append(inbox: Path, note: str, body: str) -> None:
    """One block at the bottom of new-notes.md. `<...>` is the inbox's own
    marker for a note to the AI that sorts it (/notes)."""
    head = inbox.read_text() if inbox.exists() else "note: DO NOT delete this doc when you clean and categorize everything below this heading.\n"
    inbox.write_text(head.rstrip("\n") + f"\n\n\n<{note}>\n{body.strip(chr(10))}\n")


def sweep_notes(vault: Path | None = None, now: float | None = None, dry: bool = False,
                trash: Path | None = None, junk: bool = False) -> list[str]:
    """JM 2026-12-05: "can you just automatically take contents of notes like
    this and merge them into notes ... I don't think I need to manually sweep
    this." Moves what a person would otherwise file by hand into the /notes
    inbox, where the daily /notes pass routes it with judgment:
      - a .md note at the vault root: its text goes to the inbox (an empty one
        is just deleted);
      - a Syncthing conflict copy of a note: the lines the live note lacks go
        to the inbox, naming the note; a copy with nothing new is deleted; a
        copy whose live note is gone is renamed back; a copy with more than
        SWEEP_MAX_LINES unmerged lines is left alone (a diverged file);
      - only with junk=True (never on the scheduled runs; JM has not asked
        for it): conflict copies of Obsidian's workspace file, of generated
        transcript exports (.ai-transcripts) and of state files
        (_SWEEP_STATE_FILES) are deleted. Without it they are left alone.
    "Deleted" means moved to the Trash. Files changed in the last hour are
    left for the next run. Other strays (binaries, non-note conflict copies,
    other dot-folders) stay review items. Returns one line per action; with
    dry=True nothing is written."""
    vault = vault or VAULT
    now = time.time() if now is None else now
    inbox, done = vault / "z_ibx/new-notes.md", []

    def old(p: Path) -> bool:
        try:
            return now - p.stat().st_mtime >= SWEEP_MIN_AGE_S
        except OSError:
            return False

    def text(p: Path) -> str | None:
        try:
            return p.read_text()
        except (OSError, UnicodeDecodeError):
            return None

    for e in sorted(vault.iterdir()):
        if not (e.is_file() and e.suffix.lower() == ".md") or e.name.startswith(".") \
                or e.name in ROOT_FILES_OK or _CONFLICT_RE.match(e.name) or not old(e):
            continue
        body = text(e)
        if body is None:
            continue
        if body.strip():
            if not dry:
                _inbox_append(inbox, f"stray note from the vault root: {e.name}", body)
            done.append(f"moved {e.name} into new-notes")
        else:
            done.append(f"deleted empty {e.name}")
        if not dry:
            _trash(e, trash)

    for dirpath, dirs, files in os.walk(vault):
        dirs[:] = [d for d in dirs if d not in _SWEEP_SKIP_DIRS
                   and (not d.startswith(".") or d == ".obsidian" or d in _SWEEP_GENERATED)]
        for name in sorted(files):
            m = _CONFLICT_RE.match(name)
            if not m:
                continue
            copy = Path(dirpath) / name
            rel = copy.relative_to(vault)
            if not old(copy):
                continue
            if ".obsidian" in rel.parts or _SWEEP_GENERATED & set(rel.parts):
                if junk and (name.startswith("workspace") or _SWEEP_GENERATED & set(rel.parts)):
                    if not dry:
                        _trash(copy, trash)
                    done.append(f"deleted {rel}")
                continue
            if (m.group("ext") or "").lower() != ".md" or "archive" in rel.parts:
                continue
            live = copy.with_name(m.group("stem") + m.group("ext"))
            if str(live.relative_to(vault)) in _SWEEP_STATE_FILES:
                if junk:
                    if not dry:
                        _trash(copy, trash)
                    done.append(f"deleted {rel} (state file)")
                continue
            if not live.exists():
                if not dry:
                    copy.rename(live)
                done.append(f"restored {live.relative_to(vault)} from its conflict copy")
                continue
            a, b = text(live), text(copy)
            if a is None or b is None:
                continue
            have = {l.strip() for l in a.splitlines()}
            new = [l for l in b.splitlines() if l.strip() and l.strip() not in have]
            if len(new) > SWEEP_MAX_LINES:
                continue
            if new:
                if not dry:
                    _inbox_append(inbox, f"sync-conflict leftovers from {live.relative_to(vault)}: lines the conflict copy had "
                                         f"that the live note lacks. Merge what is new into that note where it belongs; "
                                         f"drop stale variants of lines the note already has.", "\n".join(new))
                done.append(f"{len(new)} line(s) from {rel} into new-notes")
            else:
                done.append(f"deleted {rel} (nothing new)")
            if not dry:
                _trash(copy, trash)
    return done


def check_root(vault: Path | None = None, home: Path | None = None, swept: list[str] | None = None) -> Finding:
    """Vault root holds only folders, CLAUDE.md and dotfiles (style guide
    2026-10-24: notes belong in their domain, junk in the trash). The 10-24
    cleanup found 10 Syncthing conflict copies of an old log (658 MB), empty
    stub notes, a probe file and two real notes stranded at the top.
    With `home`, also audits the top of ~ against the home-folder-tree layout
    (2026-11-01): anything not in HOME_OK, not a working symlink and not a
    dotfile is flagged with a suggested destination. Checks this host's ~."""
    vault = vault or VAULT
    stray = [f"vault/{n}" for n in sorted(e.name for e in vault.iterdir()
             if e.is_file() and not e.name.startswith(".") and e.name not in ROOT_FILES_OK)]
    if home is not None:
        for e in sorted(home.iterdir(), key=lambda x: x.name.lower()):
            if e.name.startswith(".") or e.name in HOME_OK:
                continue
            if e.is_symlink() and e.exists():
                continue
            stray.append(f"~/{e.name} → {_home_dest(e)}")
    fixed = None
    if swept:
        gen = lambda s: s.startswith("deleted .obsidian") or (s.startswith("deleted ") and ".ai-transcripts" in s)  # noqa: E731
        n_ws = sum(gen(s) for s in swept)
        rest = [s for s in swept if not gen(s)]
        fixed = "; ".join(rest[:6] + ([f"+{len(rest) - 6} more"] if len(rest) > 6 else [])
                          + ([f"deleted {n_ws} generated conflict copies"] if n_ws else []))
    if not stray:
        where = "vault root and ~" if home is not None else "the vault root"
        return Finding("vault-root", "ok", f"nothing stray at {where}", fixed=fixed)
    n_home = sum(s.startswith("~/") for s in stray)
    summary = f"{len(stray) - n_home} stray file(s) at the vault root"
    if home is not None:
        summary += f", {n_home} item(s) at {socket.gethostname()}:~ outside the home layout"
    return Finding("vault-root", "warn", summary + ": move notes/files to their domain, trash the rest",
                   stray[:30], review=True, fixed=fixed)


def check_style() -> Finding:
    found = scan_style(VAULT)   # looked up at call time, so tests can repoint VAULT
    total = sum(len(v) for v in found.values())
    if not total:
        return Finding("style", "ok", "every live note is on the style guide (filename, title)")
    counts = ", ".join(f"{len(found[r])} {r}" for r in STYLE_RULES if found[r])
    detail = []
    for r in STYLE_RULES:
        rows = found[r]
        if not rows:
            continue
        by_top: dict[str, int] = {}
        for rel, _t in rows:
            by_top[rel.split("/")[0]] = by_top.get(rel.split("/")[0], 0) + 1
        folders = ", ".join(f"{k} {v}" for k, v in sorted(by_top.items(), key=lambda kv: -kv[1])[:6])
        detail.append(f"{r}: {len(rows)} — {folders}")
        sample = sorted(rows, key=lambda x: -len(x[1]))[:5] if r == "long" else rows[:5]
        detail += [f"  {rel}" + (f" — {t[:60]}" if t and r != "filename" else "") for rel, t in sample]
    return Finding("style", "warn", f"{total} note(s) off the style guide ({counts}); fix in batches or add to STYLE_OK",
                   detail, review=True)


# ---------------------------------------------------------------------------
# Toggl entries store (2026-10-21, JM: "make sure it has dates from the last
# week"). ~/vault/i156/toggl.sqlite is written nightly on Ix and copied here
# by Syncthing; every weekly review reads it instead of the API, so a stale
# or gappy store silently understates the reviews. Checks: the file exists,
# the last completed sync is recent, every one of the last 7 full days has
# entries, no window in the last 14 days was marked incomplete, and the
# dashboard export is as fresh as the store.
# ---------------------------------------------------------------------------
TOGGL_STORE = VAULT / "i156" / "toggl.sqlite"
TOGGL_EXPORT = MONO / "tools" / "personal-dashboard" / ".toggl-daily-cache.json"
TOGGL_STORE_MAX_AGE_H = 36       # the 05:10 sync, plus a day of slack for Syncthing


def scan_toggl_store(now: dt.datetime, store: Path = TOGGL_STORE, export: Path = TOGGL_EXPORT) -> dict:
    """Facts about the store for check_toggl_store: {ok: bool, problems: [..], facts: [..]}."""
    import sqlite3
    out = {"ok": True, "problems": [], "facts": []}
    if not store.exists():
        out["ok"] = False; out["problems"].append(f"missing: {store} (run toggl_db.py backfill on Ix)")
        return out
    try:
        conn = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
        n, lo, hi = conn.execute("SELECT COUNT(*), MIN(day), MAX(day) FROM entries").fetchone()
        last = conn.execute("SELECT MAX(fetched_at) FROM sync_log WHERE complete = 1").fetchone()[0]
        today = now.astimezone(TZ).date()
        week = [(today - dt.timedelta(days=i)).isoformat() for i in range(1, 8)]
        have = {r[0] for r in conn.execute("SELECT DISTINCT day FROM entries WHERE day BETWEEN ? AND ?", (week[-1], week[0]))}
        bad_windows = conn.execute("SELECT COUNT(*) FROM sync_log WHERE complete = 0 AND window_end >= ?",
                                   ((today - dt.timedelta(days=14)).isoformat(),)).fetchone()[0]
        conn.close()
    except sqlite3.Error as e:
        out["ok"] = False; out["problems"].append(f"unreadable: {e}")
        return out
    out["facts"].append(f"{n} entries, {lo}..{hi}")
    if not last:
        out["ok"] = False; out["problems"].append("no completed sync recorded")
    else:
        age_h = (now.timestamp() - last) / 3600
        when = dt.datetime.fromtimestamp(last, TZ).strftime("%Y-%m-%d %H:%M")
        out["facts"].append(f"last completed sync {when} ({age_h:.0f} h ago)")
        if age_h > TOGGL_STORE_MAX_AGE_H:
            out["ok"] = False; out["problems"].append(f"last sync is {age_h:.0f} h old (cron on Ix / Syncthing?)")
    missing = [d for d in week if d not in have]
    if missing:
        out["ok"] = False; out["problems"].append("no entries on " + ", ".join(sorted(missing)))
    else:
        out["facts"].append("all of the last 7 days have entries")
    if bad_windows:
        out["ok"] = False; out["problems"].append(f"{bad_windows} incomplete sync window(s) in the last 14 days (short API responses)")
    try:
        exp_hi = max(json.loads(export.read_text()))
        if exp_hi < (hi or ""):
            out["ok"] = False; out["problems"].append(f"dashboard export ends {exp_hi}, store ends {hi} (export-cache not run)")
    except (OSError, ValueError):
        out["problems"].append(f"dashboard export unreadable: {export}")
        out["ok"] = False
    return out


def check_toggl_store(now: dt.datetime) -> Finding:
    r = scan_toggl_store(now, TOGGL_STORE, TOGGL_EXPORT)   # looked up at call time (tests repoint them)
    if r["ok"]:
        return Finding("toggl-store", "ok", "; ".join(r["facts"]))
    return Finding("toggl-store", "fail", "; ".join(r["problems"]), r["facts"] + r["problems"], review=True)


def _st_get(path: str, key: str):
    req = urllib.request.Request(f"{ST_URL}{path}", headers={"X-API-Key": key})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def _st_post(path: str, key: str) -> None:
    req = urllib.request.Request(f"{ST_URL}{path}", headers={"X-API-Key": key}, method="POST", data=b"")
    urllib.request.urlopen(req, timeout=5).read()


def check_syncthing(now: dt.datetime) -> Finding:
    if not ST_CONFIG.exists():
        return Finding("syncthing", "fail", "no Syncthing config on this host", review=True)
    cfg = ST_CONFIG.read_text()
    key = re.search(r"<apikey>([^<]+)</apikey>", cfg)
    if not key:
        return Finding("syncthing", "fail", "no API key in Syncthing config", review=True)
    key = key.group(1)
    folders = re.findall(r'<folder id="([^"]+)" label="([^"]*)" path="([^"]+)"', cfg)
    devices = {m[0]: m[1] for m in re.findall(r'<device id="([^"]+)" name="([^"]*)"', cfg)}
    detail, status, review, fixed = [], "ok", False, []
    try:
        conns = _st_get("/rest/system/connections", key)["connections"]
        stats = _st_get("/rest/stats/device", key)
        my_id = _st_get("/rest/system/status", key)["myID"]
    except Exception as e:  # noqa: BLE001
        return Finding("syncthing", "fail", f"Syncthing API unreachable: {str(e)[:120]}", review=True)
    for dev, name in devices.items():
        if dev == my_id:
            continue
        connected = bool(conns.get(dev, {}).get("connected"))
        seen = stats.get(dev, {}).get("lastSeen", "")
        try:
            seen_dt = dt.datetime.fromisoformat(seen.replace("Z", "+00:00")).astimezone(TZ)
            days = (now - seen_dt).days
        except Exception:  # noqa: BLE001
            days = 9999
        if connected:
            detail.append(f"{name}: connected")
        elif days > 3:
            detail.append(f"{name}: NOT connected, last seen {days} days ago")
            status, review = "warn", True
        else:
            detail.append(f"{name}: not connected right now (seen {days}d ago)")
    for fid, label, _path in folders:
        if not fid:
            continue
        try:
            st = _st_get(f"/rest/db/status?folder={fid}", key)
        except Exception as e:  # noqa: BLE001
            detail.append(f"folder {label or fid}: status error {str(e)[:60]}"); status = "warn"; continue
        need = st.get("needBytes", 0) or 0
        errs = st.get("errors", 0) or 0
        state = st.get("state", "?")
        line = f"folder {label or fid}: {state}, need {need} B, errors {errs}"
        if errs:
            status, review = "fail", True
        elif need > 0 and state == "idle":
            # Safe auto-fix: ask Syncthing to rescan; nothing is deleted or moved.
            try:
                _st_post(f"/rest/db/scan?folder={fid}", key); fixed.append(f"rescan {label or fid}")
            except Exception:  # noqa: BLE001
                pass
            if status == "ok":
                status = "warn"
        detail.append(line)
        for dev, name in devices.items():
            if dev == my_id or not conns.get(dev, {}).get("connected"):
                continue
            try:
                comp = _st_get(f"/rest/db/completion?folder={fid}&device={dev}", key).get("completion", 100)
            except Exception:  # noqa: BLE001
                continue
            if comp < 99.5:
                detail.append(f"  {name} has {comp:.1f}% of {label or fid}")
                status = "warn" if status == "ok" else status
    summary = "all devices connected, folders idle" if status == "ok" else "see detail"
    return Finding("syncthing", status, summary, detail, review=review, fixed=", ".join(fixed) or None)


def _git_state(repo: Path, log: Path | None, now: dt.datetime, is_pusher: bool) -> tuple[str, list[str], bool]:
    detail, status, review = [], "ok", False
    if not repo.exists():
        return "warn", [f"{repo}: missing"], False
    g = repo / ".git"
    if (g / "rebase-merge").exists() or (g / "rebase-apply").exists():
        detail.append(f"{repo.name}: REBASE IN PROGRESS (autopush is stuck)"); return "fail", detail, True
    ts = sh(["git", "-C", str(repo), "log", "-1", "--format=%ct"]).strip()
    try:
        age_h = (now.timestamp() - int(ts)) / 3600
    except ValueError:
        age_h = 9999
    sb = sh(["git", "-C", str(repo), "status", "-sb"]).splitlines()[0] if sh(["git", "-C", str(repo), "status", "-sb"]) else ""
    ahead = re.search(r"ahead (\d+)", sb)
    detail.append(f"{repo.name}: last commit {age_h:.1f}h ago; {sb.strip()}")
    if is_pusher:
        if age_h > 24:
            status, review = "warn", True; detail.append(f"{repo.name}: no autopush commit in {age_h:.0f}h")
        if ahead and int(ahead.group(1)) > 0 and age_h > 1:
            status, review = "warn", True; detail.append(f"{repo.name}: {ahead.group(1)} unpushed commit(s)")
    if log and log.exists():
        tail = log.read_text().splitlines()[-3:]
        if any("WARNING" in l or "failed" in l.lower() for l in tail):
            status, review = ("fail" if status != "fail" else status), True
            detail.append(f"{repo.name}: autopush log tail: {' | '.join(t[:80] for t in tail)}")
    return status, detail, review


def check_git_autopush(now: dt.datetime) -> Finding:
    detail, status, review = [], "ok", False
    pairs = [(VAULT, Path.home() / "Library/Logs/vault-autopush.log"),
             (MONO, MONO / "scripts/.autopush.log")]
    if on_ix():
        for repo, log in pairs:
            s, d, r = _git_state(repo, log, now, is_pusher=True)
            detail += d; review |= r; status = max(status, s, key=["ok", "warn", "fail"].index)
    else:
        # Ix is the pusher; ask it. Local repos are informational only.
        for repo, log in pairs:
            s, d, r = _git_state(repo, None, now, is_pusher=False); detail += [f"(local) {x}" for x in d]
        out = ix("for r in ~/vault ~/i446-monorepo; do cd $r; "
                 "test -d .git/rebase-merge -o -d .git/rebase-apply && echo \"$r REBASE\"; "
                 "echo \"$r $(git log -1 --format=%ct) $(git status -sb | head -1)\"; done; "
                 "tail -2 ~/Library/Logs/vault-autopush.log; tail -2 ~/i446-monorepo/scripts/.autopush.log")
        for line in out.splitlines():
            if "REBASE" in line:
                status, review = "fail", True; detail.append(f"(ix) {line} — autopush stuck")
            elif line.startswith("/Users") and re.search(r" \d{9,} ", line):
                p, ts, *rest = line.split(" ", 2)
                age_h = (now.timestamp() - int(ts)) / 3600
                detail.append(f"(ix) {Path(p).name}: last commit {age_h:.1f}h ago; {' '.join(rest)}")
                if age_h > 24 or re.search(r"ahead \d+", " ".join(rest)):
                    status = "warn" if status == "ok" else status; review = True
            elif "WARNING" in line or "failed" in line.lower():
                status, review = "fail", True; detail.append(f"(ix log) {line[:100]}")
            elif line.startswith("["):
                detail.append(f"(ix log) {line[:100]}")
    return Finding("git-autopush", status, "healthy" if status == "ok" else "see detail", detail, review=review)


# GitHub side of the pushes (JM 2026-11-22: "make sure that pushes are making
# it to github and counting as my code commits"). git-autopush above proves the
# local push ran; this asks GitHub what it holds and what it credits. GitHub
# counts a commit only once it is on the repo's DEFAULT branch and its author
# email is linked to the account, so 4,238 wip snapshots sat uncounted for two
# months (main last moved 09-24) with every local check green.
# (owner/name, branch autopush pushes to)
GH_REPOS = [("jonathanmckay/i446-monorepo", "wip"), ("jonathanmckay/vault", "main")]


# "A reasonable number" (JM 2026-11-22), measured against his own recent pace:
# the last 7 full days must each show a contribution, total at least GH_MIN_SHARE
# of the average week over the GH_BASELINE_DAYS before them, and each repo must
# be credited for at least GH_MIN_SHARE of the commits it sent.
GH_BASELINE_DAYS = 28
GH_MIN_SHARE = 0.5


def _gh_bin() -> str:
    # cron on Ix has no Homebrew on PATH, so `gh` alone does not resolve there.
    return shutil.which("gh") or next((c for c in ("/opt/homebrew/bin/gh", "/usr/local/bin/gh") if Path(c).exists()), "")


def _gh_graphql(query: str) -> dict:
    """Run one GraphQL query with gh, here or (no local gh) on Ix. {} on failure,
    with the reason under "_error"."""
    gh = _gh_bin()
    if gh:
        out = sh([gh, "api", "graphql", "-f", f"query={query}"], timeout=60)
    else:
        b64 = base64.b64encode(query.encode()).decode()   # survives ssh's one shell string
        out = ix(f"echo {b64} | base64 -d | /opt/homebrew/bin/gh api graphql -F query=@-", timeout=60)
    try:
        j = json.loads(out[out.index("{"):])
    except ValueError:
        return {"_error": out.strip()[:160] or "no output"}
    if j.get("errors") or not j.get("data"):
        return {"_error": str((j.get("errors") or [{}])[0].get("message", "no data"))[:160]}
    return j["data"]


def _gh_query(since: dt.datetime, viewer_id: str) -> str:
    iso = since.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    parts = []
    for i, (full, push) in enumerate(GH_REPOS):
        owner, name = full.split("/")
        parts.append(
            f'r{i}: repository(owner:"{owner}",name:"{name}"){{nameWithOwner isPrivate '
            f'defaultBranchRef{{name compare(headRef:"{push}"){{aheadBy}} target{{... on Commit{{committedDate '
            f'mine: history(since:"{iso}",author:{{id:"{viewer_id}"}}){{totalCount}}}}}}}} '
            f'push: ref(qualifiedName:"refs/heads/{push}"){{target{{... on Commit{{'
            f'history(first:5){{nodes{{committedDate author{{user{{login}}}}}}}}}}}}}}}}')
    fmt = lambda t: t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    # Without an explicit `to`, GitHub answers with a window that starts at `from`
    # but ends wherever it likes (2026-11-22: it returned October for a November ask).
    cal, cal_to = fmt(since - dt.timedelta(days=GH_BASELINE_DAYS + 1)), fmt(since + dt.timedelta(days=7))
    return ('{viewer{login contributionsCollection(from:"%s"){restrictedContributionsCount commitContributionsByRepository(maxRepositories:100)'
            '{repository{nameWithOwner} contributions{totalCount}}} '
            'cal: contributionsCollection(from:"%s",to:"%s"){contributionCalendar{weeks{contributionDays{date contributionCount}}}}} %s}'
            % (iso, cal, cal_to, " ".join(parts)))


def _gh_age_days(iso: str | None, now: dt.datetime) -> float:
    try:
        return (now.timestamp() - dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()) / 86400
    except Exception:  # noqa: BLE001
        return 9999.0


def github_contrib_finding(data: dict, now: dt.datetime, dismissed: list | None = None) -> Finding:
    """Turn the _gh_query() answer into a Finding (pure; tested). Per repo:
      stale     GitHub's copy of the pushed branch is over 24h old
      unlinked  none of its last 5 commits is attributed to the account
      unreleased the pushed branch is ahead of the default branch, which has
                not moved in a week (those commits count for nothing yet)
      uncounted my commits reached the default branch this week but GitHub
                credited under GH_MIN_SHARE of them
    Across the account (repo "*"):
      zero-day  a full day in the last 7 with no contribution at all
      low-week  the last 7 full days total under GH_MIN_SHARE of the average
                week over the GH_BASELINE_DAYS before them
    `dismissed` = [{"repo", "rule"}] from 1-i446-dismissed.json "github-contrib":
    the rule still prints in the report but no longer makes a review item."""
    if data.get("_error") or not data.get("viewer"):
        return Finding("github-contrib", "warn", f"could not query GitHub: {data.get('_error', 'no viewer')}", review=True)
    acks = {(d.get("repo"), d.get("rule")) for d in (dismissed or [])}
    login = data["viewer"]["login"]
    counted = {c["repository"]["nameWithOwner"]: c["contributions"]["totalCount"]
               for c in data["viewer"]["contributionsCollection"]["commitContributionsByRepository"]}
    restricted = data["viewer"]["contributionsCollection"].get("restrictedContributionsCount", 0)
    detail, status, review, heads = [], "ok", False, []

    def flag(full: str, rule: str, level: str, msg: str) -> None:
        nonlocal status, review
        if (full, rule) in acks:
            detail.append(f"{msg} (dismissed)"); return
        detail.append(msg); review = True
        status = max(status, level, key=["ok", "warn", "fail"].index)

    for i, (full, push) in enumerate(GH_REPOS):
        r, short = data.get(f"r{i}"), full.split("/")[1]
        if not r or not r.get("defaultBranchRef"):
            flag(full, "missing", "warn", f"{short}: not found on GitHub (renamed, or the token lost access)"); continue
        dflt = r["defaultBranchRef"]
        nodes = (((r.get("push") or {}).get("target") or {}).get("history") or {}).get("nodes") or []
        # GitHub never itemises private repos: with "Include private contributions
        # on my profile" on, their credit arrives as one anonymous total.
        private = bool(r.get("isPrivate"))
        got = restricted if private else counted.get(full, 0)
        got_s = f"{got} private contributions counted (all private repos)" if private else f"{got} counted"
        mine = dflt["target"]["mine"]["totalCount"]
        ahead = (dflt.get("compare") or {}).get("aheadBy", 0) if push != dflt["name"] else 0
        d_age = _gh_age_days(dflt["target"].get("committedDate"), now)
        p_age = _gh_age_days(nodes[0]["committedDate"], now) if nodes else 9999.0
        heads.append(f"{short} {got} counted")
        detail.append(f"{short}: GitHub has {push} as of {p_age * 24:.1f}h ago; default branch {dflt['name']} "
                      f"last moved {d_age:.0f}d ago; 7 days: {mine} of my commits on {dflt['name']}, {got_s}")
        if not nodes:
            flag(full, "stale", "fail", f"{short}: branch {push} does not exist on GitHub")
        elif p_age > 1:
            flag(full, "stale", "warn", f"{short}: nothing has reached {push} on GitHub in {p_age:.1f} days")
        if nodes and not any(((n.get("author") or {}).get("user") or {}).get("login") == login for n in nodes):
            flag(full, "unlinked", "fail", f"{short}: the last {len(nodes)} commits on {push} are not attributed to "
                 f"{login} (author email not on the GitHub account), so none can count")
        if ahead and d_age > 7:
            flag(full, "unreleased", "warn", f"{short}: {ahead} commits sit on {push}, which GitHub does not count; "
                 f"{dflt['name']} has not moved in {d_age:.0f} days (release, or make {push} the default branch)")
        if mine >= 5 and got < mine * GH_MIN_SHARE:
            flag(full, "uncounted", "warn", f"{short}: {mine} of my commits reached {dflt['name']} in 7 days and "
                 f"GitHub credited {got}" + (" private contributions: turn on 'Include private contributions on my "
                 "profile' at github.com/settings/profile" if private else f" (look at the repo on github.com/{login})"))
    # Volume, from the contribution calendar (what the profile graph shows; private
    # credit included). Today is partial, so it is left out of both windows.
    today = now.astimezone(dt.timezone.utc).date().isoformat()
    days = sorted((d for w in ((data["viewer"].get("cal") or {}).get("contributionCalendar") or {}).get("weeks", [])
                   for d in w["contributionDays"] if d["date"] < today), key=lambda d: d["date"])
    if not days or days[-1]["date"] < (now.astimezone(dt.timezone.utc).date() - dt.timedelta(days=2)).isoformat():
        days = []                                  # a calendar that stops short of yesterday is not this week's
        flag("*", "no-calendar", "warn", "graph: GitHub returned no contribution calendar for the last week")
    week, base = days[-7:], days[-7 - GH_BASELINE_DAYS:-7]
    if len(week) == 7:
        total = sum(d["contributionCount"] for d in week)
        heads.append(f"{total / 7:.0f}/day on the graph")
        line = f"graph: {total} contributions over {week[0]['date'][5:]}..{week[-1]['date'][5:]} ({total / 7:.0f}/day)"
        zero = [d["date"][5:] for d in week if d["contributionCount"] == 0]
        if zero:
            flag("*", "zero-day", "warn", f"graph: no contribution at all on {', '.join(zero)}")
        if len(base) >= 7:
            norm = sum(d["contributionCount"] for d in base) / len(base) * 7
            line += f"; the {len(base)} days before averaged {norm:.0f} a week"
            if total < norm * GH_MIN_SHARE:
                flag("*", "low-week", "warn", f"graph: {total} contributions this week is under "
                     f"{GH_MIN_SHARE:.0%} of the usual {norm:.0f}")
        detail.append(line)
    return Finding("github-contrib", status, "; ".join(heads) + " in 7 days" if status == "ok" else
                   f"{'; '.join(heads)} in 7 days; see detail", detail, review=review)


def check_github_contrib(now: dt.datetime) -> Finding:
    who = _gh_graphql("{viewer{id}}")
    if who.get("_error"):
        return github_contrib_finding(who, now)
    data = _gh_graphql(_gh_query(now - dt.timedelta(days=7), who["viewer"]["id"]))
    return github_contrib_finding(data, now, _dismissed().get("github-contrib", []))


def check_skills_backup(now: dt.datetime) -> Finding:
    ts = ix("cd ~/.claude/skills && git log -1 --format=%ct -- .").strip().splitlines()[-1] if True else ""
    try:
        age_h = (now.timestamp() - int(ts)) / 3600
    except ValueError:
        return Finding("skills-backup", "warn", f"could not read ~/.claude/skills git log on Ix: {ts[:80]}", review=True)
    if age_h > 24:
        return Finding("skills-backup", "warn", f"last skills commit {age_h:.0f}h ago (monorepo autopush runs every 10 min)", review=True)
    return Finding("skills-backup", "ok", f"last skills commit {age_h:.1f}h ago")


def check_perm_sync(now: dt.datetime) -> Finding:
    # scripts/claude-perm-sync.py runs hourly on EACH host (Ix: its own plist;
    # Straylight: scripts/install-perm-sync.sh) and publishes
    # scripts/.perm-sync/<host>.json with synced_at. The repo is synced, so
    # either machine can read both stamps locally. Until 2026-11-08 the job ran
    # on Ix only and sshed into Straylight, which is blocked since 10-28.
    stale, detail, states = [], [], {}
    for host in PERM_SYNC_HOSTS:
        p = PERM_SYNC_DIR / f"{host}.json"
        try:
            data = json.loads(p.read_text())
            age_h = (now.timestamp() - float(data["synced_at"])) / 3600
        except FileNotFoundError:
            stale.append(f"{host}: no state file")
            continue
        except (OSError, ValueError, KeyError, TypeError) as e:
            stale.append(f"{host}: unreadable state file ({e})")
            continue
        states[host] = data
        detail.append(f"{host}: ran {age_h:.1f}h ago, {len(data.get('allow', []))} entries")
        if age_h > 48:
            stale.append(f"{host}: last sync {age_h:.0f}h ago")
    # A run proves the job is alive, not that the peer's state reached it
    # (one-way Syncthing failure). Convergence = each host merged a peer stamp
    # no more than 48h older than the peer's own latest stamp.
    for host, data in states.items():
        for peer, pdata in states.items():
            if peer == host:
                continue
            seen = (data.get("merged") or {}).get(peer)
            try:
                lag_h = (float(pdata["synced_at"]) - float(seen)) / 3600
            except (TypeError, ValueError, KeyError):
                stale.append(f"{host} has never merged {peer}'s state")
                continue
            if lag_h > 48:
                stale.append(f"{host} last merged {peer}'s state {lag_h:.0f}h behind (Syncthing {peer}→{host}?)")
    if stale:
        hint = ("hourly launchd job on each host; on Straylight run "
                "~/i446-monorepo/scripts/install-perm-sync.sh once" if any(x.startswith("straylight") for x in stale)
                else "hourly launchd job com.mckay.claude-perm-sync on Ix")
        return Finding("perm-sync", "warn", f"permission sync stale: {'; '.join(stale)} ({hint})",
                       detail, review=True)
    return Finding("perm-sync", "ok", "last syncs " + "; ".join(detail))


NEON_PEER_MAX_GAP_H = 24      # a peer's copy may trail Ix's by this much
NEON_STAMP_MAX_AGE_H = 48     # older than this, the peer's stamp says nothing about now
# Macs that hold no copy of the workbook by design: nothing on them reads one
# (their scripts fetch Ix's), so a leftover file there is named, never compared.
# 2026-12-29: Straylight's personal-OneDrive mirror kept falling days behind.
NEON_NO_COPY_HOSTS = ("straylight",)


def _neon_peer_copies(now: dt.datetime, m_ix: float, state_dir: Path | None = None) -> dict:
    """{"behind": [host], "unknown": [host], "detail": [str]} for every other
    Mac in PERM_SYNC_HOSTS, from the "neon" field of its perm-sync stamp.
    behind: its copy trails Ix's by more than NEON_PEER_MAX_GAP_H.
    unknown: no usable stamp (missing, too old, written before the field
    existed, or the OS refused the stat there): never reported as in step."""
    out = {"behind": [], "unknown": [], "detail": []}
    me = socket.gethostname().split(".")[0].lower()
    for host in PERM_SYNC_HOSTS:
        if host == me or me.startswith(host):
            continue
        if host in NEON_NO_COPY_HOSTS:
            left = None
            try:
                left = (json.loads(((state_dir or PERM_SYNC_DIR) / f"{host}.json").read_text()).get("neon") or {}).get("mtime")
            except (OSError, ValueError, AttributeError):
                pass
            out["detail"].append(f"{host}: not compared, holds no copy by design" + (
                f" (a leftover copy from {dt.datetime.fromtimestamp(float(left), TZ):%m-%d %H:%M} is still on its disk; nothing reads it)"
                if left is not None else ""))
            continue
        try:
            data = json.loads(((state_dir or PERM_SYNC_DIR) / f"{host}.json").read_text())
            stamp_age_h = (now.timestamp() - float(data["synced_at"])) / 3600
        except (OSError, ValueError, KeyError, TypeError):
            out["unknown"].append(host); out["detail"].append(f"{host}: no readable stamp")
            continue
        neon = data.get("neon")
        if stamp_age_h > NEON_STAMP_MAX_AGE_H:
            out["unknown"].append(host); out["detail"].append(f"{host}: stamp is {stamp_age_h:.0f}h old")
        elif not isinstance(neon, dict):
            out["unknown"].append(host); out["detail"].append(f"{host}: stamp has no workbook field yet (job not rerun since the field was added)")
        elif neon.get("error"):
            out["unknown"].append(host); out["detail"].append(f"{host}: could not read its copy ({str(neon['error'])[:60]})")
        elif neon.get("mtime") is None:
            out["detail"].append(f"{host}: holds no copy of the workbook")
        else:
            gap_h = (m_ix - float(neon["mtime"])) / 3600
            when = dt.datetime.fromtimestamp(float(neon["mtime"]), TZ)
            if gap_h > NEON_PEER_MAX_GAP_H:
                out["behind"].append(host)
                out["detail"].append(f"{host}: copy last changed {when:%m-%d %H:%M}, {gap_h / 24:.0f} days behind ix")
            else:
                out["detail"].append(f"{host}: copy last changed {when:%m-%d %H:%M}, in step")
    return out


def check_onedrive_neon(now: dt.datetime) -> Finding:
    detail = []
    def mtime_local():
        return NEON.stat().st_mtime if NEON.exists() else None
    m_here = mtime_local()
    me = socket.gethostname().split(".")[0].lower()
    if any(me.startswith(h) for h in NEON_NO_COPY_HOSTS):
        left = (f"; a leftover copy from {dt.datetime.fromtimestamp(m_here, TZ):%m-%d %H:%M} is still on disk, nothing reads it"
                if m_here is not None else "")
        return Finding("onedrive-neon", "ok", "this Mac holds no copy by design",
                       [f"{me}: not compared{left}"])
    if m_here is None:
        return Finding("onedrive-neon", "fail", "Neon workbook not found in OneDrive on this host", review=True)
    age_h = (now.timestamp() - m_here) / 3600
    detail.append(f"{socket.gethostname()}: workbook modified {age_h:.1f}h ago")
    status, review = "ok", False
    if on_ix():
        if age_h > 72:
            status, review = "warn", True; detail.append("the reader export has not been rebuilt in 3 days: is com.jm.neon-v14-export running? (~/.cache/neon-rules/export-v14.jsonl)")
        # Ix cannot ssh to the other Macs, so their copies are compared through
        # the stamp each one publishes hourly (scripts/claude-perm-sync.py's
        # "neon" field). Until 2026-11-22 this branch returned "fresh" without
        # looking at any other copy, and Straylight's sat six weeks stale.
        peers = _neon_peer_copies(now, m_here)
        detail += peers["detail"]
        if peers["behind"]:
            status, review = "fail", True
            detail.append("a stale copy shows old data to anything that reads the file on that Mac "
                          "(restart OneDrive there, or stop syncing vault-excel to it)")
        elif peers["unknown"] and status == "ok":
            status, review = "warn", True
        summary = ("stale copy on " + ", ".join(peers["behind"]) if peers["behind"]
                   else "fresh on ix; not compared: " + ", ".join(peers["unknown"]) if peers["unknown"]
                   else "see detail" if status != "ok"
                   else "fresh on ix; other Macs in step or hold no copy")
        return Finding("onedrive-neon", status, summary, detail, review=review)
    out = ix("stat -f %m ~/OneDrive/vault-excel/Neon分v14-export.xlsx").strip().splitlines()[-1]
    try:
        m_ix = int(out)
    except ValueError:
        return Finding("onedrive-neon", "warn", f"could not stat Ix copy: {out[:80]}", detail, review=True)
    gap_h = (m_ix - m_here) / 3600
    detail.append(f"ix copy is {gap_h:+.1f}h relative to this copy")
    if abs(gap_h) > 24:
        status, review = "fail", True
        detail.append("OneDrive parity broken (>24h gap) — see reference_onedrive_neon_stale_sync: restart OneDrive, check fileproviderd")
    return Finding("onedrive-neon", status, "in sync" if status == "ok" else "parity gap", detail, review=review)


def _tm_plist_latest(xml: str) -> dt.datetime | None:
    """Newest SnapshotDates entry across destinations in a `defaults export` of
    com.apple.TimeMachine, or None if unparseable."""
    import plistlib
    try:
        d = plistlib.loads(xml.encode())
    except Exception:  # noqa: BLE001
        return None
    dates = [s for x in d.get("Destinations", []) for s in x.get("SnapshotDates", []) if isinstance(s, dt.datetime)]
    return max(dates).replace(tzinfo=dt.timezone.utc).astimezone(TZ) if dates else None


def _tm(host_cmd) -> tuple[str, list[str], bool]:
    dest = host_cmd("tmutil destinationinfo 2>&1 | head -3")
    if "No destinations configured" in dest:
        return "fail", ["no Time Machine destination configured"], True
    latest = host_cmd("tmutil latestbackup 2>&1 | tail -1").strip()
    m = re.search(r"(\d{4}-\d{2}-\d{2})-(\d{6})", latest)
    if m:
        when = dt.datetime.strptime(m.group(1) + m.group(2), "%Y-%m-%d%H%M%S").replace(tzinfo=TZ)
    else:
        # tmutil latestbackup needs Full Disk Access, which cron/ssh lack and
        # granting it has been unreliable (2026-11-01). Time Machine's prefs
        # plist is world-readable and records each destination's SnapshotDates (UTC).
        when = _tm_plist_latest(host_cmd("defaults export /Library/Preferences/com.apple.TimeMachine - 2>/dev/null"))
        if when is None:
            return "warn", [f"latest backup unreadable: {latest[:80]}"], True
    days = (dt.datetime.now(TZ) - when).days
    return ("warn" if days > 2 else "ok"), [f"latest backup {days}d ago"], days > 2


# Hosts that never get Time Machine. Straylight is a Microsoft-managed work
# Mac (JM 2026-10-11); its vault/monorepo copies are synced to Ix, which is
# the machine that backs up.
TM_EXEMPT_HOSTS = ("straylight",)


def check_time_machine() -> Finding:
    detail, status, review = [], "ok", False
    host = socket.gethostname()
    if host.lower().startswith(TM_EXEMPT_HOSTS):
        detail.append(f"{host}: exempt (work-managed Mac; Ix holds the backups)")
    else:
        s, d, r = _tm(lambda c: sh(c, shell=True)); detail += [f"{host}: {x}" for x in d]; status, review = s, r
    if not on_ix():
        s, d, r = _tm(lambda c: ix(c)); detail += [f"ix: {x}" for x in d]
        status = max(status, s, key=["ok", "warn", "fail"].index); review |= r
    return Finding("time-machine", status, "ok" if status == "ok" else "no or stale backups", detail, review=review)


def check_ix_cron() -> Finding:
    """Ix's live crontab must match config/ix.crontab (the committed copy).
    2026-09-27: a failed remote rewrite left the crontab EMPTY for minutes;
    without a parity check that would have gone unnoticed until Monday."""
    ref = MONO / "config/ix.crontab"
    if not ref.exists():
        return Finding("ix-cron", "warn", "config/ix.crontab missing", review=True)
    live = ix("crontab -l 2>/dev/null")
    want = [l for l in ref.read_text().splitlines() if l.strip() and not l.startswith("#")]
    have = [l for l in live.splitlines() if l.strip() and not l.startswith("#")]
    missing = [l for l in want if l not in have]
    extra = [l for l in have if l not in want]
    if not have:
        return Finding("ix-cron", "fail", "Ix crontab is EMPTY — restore with: crontab config/ix.crontab",
                       [f"{len(want)} jobs expected"], review=True)
    if missing or extra:
        return Finding("ix-cron", "warn", f"{len(missing)} job(s) missing, {len(extra)} extra vs config/ix.crontab",
                       [f"missing: {m[:90]}" for m in missing] + [f"extra: {e[:90]}" for e in extra], review=True)
    return Finding("ix-cron", "ok", f"{len(have)} jobs match config/ix.crontab")


# Agents allowed to sit stopped with a non-zero exit (label -> why). Empty by
# design: an agent that fails every run should be fixed or unloaded.
LAUNCHD_OK: dict[str, str] = {}
LAUNCHD_ROW = re.compile(r"^\s*(\d+)\s+(-?\d+|-)\s+(com\.jm\.\S+)\s*$", re.M)
# `print gui/<uid>`, not `launchctl list`: the Saturday cron on Ix is outside
# the gui domain and `list` shows it none of these agents.
LAUNCHD_CMD = "launchctl print gui/$(id -u) 2>&1"


def launchd_failing(out: str) -> tuple[int, list[tuple[str, int]]]:
    """(agents seen, [(label, exit code)]) from LAUNCHD_CMD's output. Rows are
    `pid status label`. Failing = stopped (pid 0) with a non-zero last exit; a
    running agent whose previous exit was -15 was just restarted, and `-`
    means it has not exited yet."""
    rows = LAUNCHD_ROW.findall(out)
    bad = [(label, int(st)) for pid, st, label in rows
           if pid == "0" and st not in ("-", "0") and label not in LAUNCHD_OK]
    return len(rows), sorted(bad)


def launchd_finding(out: str, missing: dict[str, str] | None = None) -> Finding:
    """Pure part of check_launchd. `missing` maps a failing label to the
    program path its plist names that no longer exists."""
    seen, bad = launchd_failing(out)
    if seen == 0:
        # Never report ok on an unreadable domain: that is how a dead agent hides.
        return Finding("launchd", "warn", f"could not read Ix's launch agents: {out.strip()[:100] or 'no com.jm.* rows'}",
                       review=True)
    if not bad:
        return Finding("launchd", "ok", f"{seen} com.jm.* agents, none stopped on a failed exit")
    detail = []
    for label, code in bad:
        gone = (missing or {}).get(label)
        detail.append(f"{label}: last exit {code}" + (f"; its program is gone: {gone}" if gone else "")
                      + f" — fix it, or unload: launchctl bootout gui/$(id -u)/{label}")
    return Finding("launchd", "warn", f"{len(bad)} of {seen} com.jm.* agent(s) stopped on a failed exit",
                   detail, review=True)


def check_launchd() -> Finding:
    out = ix(LAUNCHD_CMD)
    _, bad = launchd_failing(out)
    missing: dict[str, str] = {}
    for label, _code in bad:
        args = ix(f"plutil -extract ProgramArguments json -o - ~/Library/LaunchAgents/{label}.plist 2>/dev/null")
        try:
            paths = [a for a in json.loads(args) if isinstance(a, str) and a.startswith("/")]
        except ValueError:
            continue
        for path in paths:
            if "MISSING" in ix("test -e " + shlex.quote(path) + " || echo MISSING"):
                missing[label] = path
                break
    return launchd_finding(out, missing)


LEASE_SESSION_MAX_AGE = dt.timedelta(days=2)
# One ssh round trip: process state, alert flag, and the session_ok JSON that
# lease_signerd writes on every sign / relogin / daily probe. pgrep rather than
# `launchctl list`: the Saturday cron on Ix doesn't see the gui domain's agents.
LEASE_PROBE_CMD = ("pgrep -f lease_signerd.py >/dev/null && echo RUNNING || echo STOPPED; "
                   "test -e ~/.config/m5x2/lease_auth_alert_sent && echo ALERT; "
                   "echo SESSION; cat ~/.config/m5x2/appfolio_session_ok 2>/dev/null; echo")


def lease_signer_finding(out: str, now: dt.datetime) -> Finding:
    """Pure part of check_lease_signer: `out` is LEASE_PROBE_CMD's stdout."""
    if out.startswith("ERROR") or "SESSION" not in out:
        return Finding("lease-signer", "warn", f"could not reach Ix: {out.strip()[:100]}", review=True)
    head, _, session = out.partition("SESSION")
    running = "RUNNING" in head
    alert = "ALERT" in head
    age = None; source = "?"
    try:
        rec = json.loads(session.strip() or "{}")
        ts = dt.datetime.fromisoformat(rec["ts"])
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=TZ)
        age = now - ts; source = rec.get("source", "?")
    except (ValueError, KeyError, TypeError):
        pass
    detail = []
    if not running:
        detail.append("lease_signerd.py is not running on Ix — launchctl kickstart -k gui/$(id -u)/com.jm.lease-signerd")
    if alert:
        detail.append("AppFolio 2FA session expired and auto-relogin has not succeeded (~/.config/m5x2/lease_auth_alert_sent) — "
                      "run: ssh ix zsh ~/i446-monorepo/tools/m5x2-automations/relogin.sh")
    if detail:
        return Finding("lease-signer", "fail", "lease countersigner down: " + ("not running" if not running else "2FA session expired"),
                       detail, review=True)
    if age is None:
        return Finding("lease-signer", "warn", "no appfolio_session_ok record on Ix — daemon never probed the session",
                       ["expected ~/.config/m5x2/appfolio_session_ok written by lease_signerd (sign / relogin / daily probe)"], review=True)
    if age > LEASE_SESSION_MAX_AGE:
        return Finding("lease-signer", "warn", f"AppFolio session last confirmed {age.days}d ago (via {source}); the daily probe should keep this under 1d",
                       [f"check ~/Library/Logs/lease-signerd.log on Ix for 'Session probe'"], review=True)
    hours = int(age.total_seconds() // 3600)
    return Finding("lease-signer", "ok", f"daemon running; AppFolio session confirmed {hours}h ago via {source}")


def check_lease_signer(now: dt.datetime) -> Finding:
    """The lease countersigner (tools/m5x2-automations/lease_signerd.py) on Ix
    is alive and its AppFolio 2FA session works. 2026-11-12: the session had
    been expired since late October and a lease sat unsigned for two weeks
    before the Todoist card was noticed; the daemon now relogins itself, and
    this is the weekly backstop that the self-healing is actually working."""
    return lease_signer_finding(ix(LEASE_PROBE_CMD), now)


AUTOFIX_STALE = dt.timedelta(minutes=30)
AUTOFIX_PROBE_CMD = ("cat ~/.local/state/jm/autofix/heartbeat.json 2>/dev/null; echo; echo RUNS; "
                     "tail -200 ~/.local/state/jm/autofix/runs.jsonl 2>/dev/null")


def autofix_finding(out: str, now: dt.datetime) -> Finding:
    """Pure half of check_autofix: heartbeat freshness plus the week's runs."""
    head, _, tail = out.partition("RUNS")
    try:
        beat = dt.datetime.fromisoformat(json.loads(head.strip())["ts"])
    except (ValueError, KeyError, TypeError):
        return Finding("autofix", "fail", "dispatcher has never run (no heartbeat)",
                       ["install scripts/launchd/com.jm.autofix.plist on Ix"], review=True)
    if now.tzinfo and not beat.tzinfo:
        beat = beat.replace(tzinfo=TZ)
    runs = []
    for line in tail.splitlines():
        try:
            r = json.loads(line)
            ts = dt.datetime.fromisoformat(r["ts"])
            ts = ts.replace(tzinfo=TZ) if now.tzinfo and not ts.tzinfo else ts
            if now - ts <= dt.timedelta(days=7):
                runs.append(r)
        except (ValueError, KeyError, TypeError):
            continue
    detail = [f"{r['run']} {r['tool']}: {r['outcome']} (${r.get('cost_usd', 0):.2f}) {r.get('summary') or r.get('ask') or r.get('error') or ''}"[:160]
              for r in runs]
    fixed = sum(1 for r in runs if r["outcome"] == "fixed")
    cost = sum(r.get("cost_usd", 0) for r in runs)
    quiet = sum(1 for r in runs if r["outcome"] == "no_change")   # nothing to fix, nothing sent to JM
    summary = (f"{len(runs)} run(s) this week, {fixed} fixed, {len(runs) - fixed - quiet} handed to JM"
               + (f", {quiet} needed no change" if quiet else "") + f", ${cost:.2f}")
    if now - beat > AUTOFIX_STALE:
        return Finding("autofix", "fail", f"dispatcher stale: last tick {beat:%m-%d %H:%M}; {summary}",
                       detail + ["launchctl kickstart -k gui/$(id -u)/com.jm.autofix"], review=True)
    return Finding("autofix", "ok", summary, detail)


def check_autofix(now: dt.datetime) -> Finding:
    """tools/autofix/autofix.py ticks every 5 min on Ix and hands failed-job
    alerts to a repair agent. If it stops, failures go back to being silent
    cards nobody routes, so its own heartbeat is checked here (2026-11-25)."""
    return autofix_finding(ix(AUTOFIX_PROBE_CMD), now)


IX_MEM = "$HOME/i446-monorepo/tools/vault/ix_mem_sample.py"   # expanded by the shell on Ix
CHROME_PEAK_MB = 6000
# Swap is scored on GB used, not % full: macOS grows the swap file on demand, so
# used/total sits near 90% even with 1.9 GB out (2026-12-05: "95% full" of 3 GB).
SWAP_PEAK_MB = 8192


def _jetsam_line(r: dict) -> str:
    """One report line for a JetsamEvent: what macOS killed and why.
    2026-11-21: the old line was only the largest process-name group ("Python
    1.4 GB ×18"), which read as a Python leak when the one kill was an Apple
    daemon over its own limit. The group total is shown only when the system
    itself ran short, where it is the useful number (10-29: Chrome 23.6 GB)."""
    at, killed = r["at"][:16], r.get("killed") or []
    if not killed:                                   # old summary, or unreadable .ips
        return f"jetsam {at}: {r.get('top', '?')}"
    names = list(dict.fromkeys(k["name"] for k in killed))
    who = ", ".join(names[:3]) + (f" +{len(names) - 3} more" if len(names) > 3 else "")
    reasons = list(dict.fromkeys(k["reason"] for k in killed))
    if reasons == ["per-process-limit"]:
        free = f"; {r['free_pct']}% memory free at {r['free_at'][11:16]}" if r.get("free_pct") is not None and r.get("free_at") else ""
        return f"jetsam {at}: killed {who} (over its own limit, not system pressure){free}"
    why = ", ".join("over its own limit" if x == "per-process-limit" else x for x in reasons)
    return f"jetsam {at}: killed {who} ({why}); largest group {r.get('top', '?')}"


def ix_memory_finding(sm: dict, now: dt.datetime) -> Finding:
    """Turn ix_mem_sample.py --summary into a Finding (pure; tested).
    2026-11-03: Chrome renderers hit 23.6 GB on 10-29 and macOS jetsammed; Chrome
    itself restarted 11-02 03:00 with no reboot. Both are what JM wants surfaced."""
    detail, status = [], "ok"

    def bump(s):
        nonlocal status
        status = max(status, s, key=["ok", "warn", "fail"].index)

    for r in sm.get("reports", []):
        if r["kind"] == "jetsam":
            # A daemon killed for passing its own limit is not memory pressure
            # on Ix (2026-12-05: a 28 MB Spotlight helper failed the week).
            own = [k.get("reason") for k in r.get("killed") or []]
            if own and set(own) == {"per-process-limit"}:
                detail.append("(not counted) " + _jetsam_line(r))
            else:
                bump("fail"); detail.append(_jetsam_line(r))
        elif r["kind"] == "panic":
            bump("fail"); detail.append(f"kernel panic {r['at'][:16]}: {r['file']}")
        else:
            bump("warn"); detail.append(f"Chrome hang/resource report {r['at'][:16]}: {r['file']}")
    for b in sm.get("boots_in_window", []):
        bump("warn"); detail.append(f"rebooted {dt.datetime.fromtimestamp(b, TZ):%m-%d %H:%M}")
    for st in sm.get("chrome_restarts", []):
        bump("warn"); detail.append(f"Chrome restarted (new main process started {st})")
    for k, e in sm.get("extra_browsers", {}).items():
        bump("warn"); detail.append(f"extra Chrome instance {k} (parent pid {e['ppid']}), in {e['n']} sample(s) from {e['first'][:16]}")
    for k, e in sm.get("automation_browsers", {}).items():
        detail.append(f"automation browser {k}, in {e['n']} sample(s)")
    if (sm.get("chrome_peak_mb") or 0) >= CHROME_PEAK_MB:
        bump("warn"); detail.append(f"Chrome footprint peaked {sm['chrome_peak_mb'] / 1024:.1f} GB at {sm['chrome_peak_at'][:16]}")
        tabs = sm.get("chrome_peak_tabs")
        if tabs:
            detail.append(f"tabs open at the peak ({len(tabs)}): " + ", ".join(tabs[:12]))
        elif sm.get("chrome_peak_tabs_error"):
            detail.append(f"tabs at the peak not captured: {sm['chrome_peak_tabs_error']}")
        if sm.get("chrome_now_mb") is not None:
            detail.append(f"Chrome now {sm['chrome_now_mb'] / 1024:.1f} GB" + (f", under 2 GB since {sm['chrome_calm_since'][:16]}" if sm.get("chrome_calm_since") else ""))
    if (sm.get("swap_peak_mb") or 0) >= SWAP_PEAK_MB:
        bump("warn"); detail.append(f"swap peaked {sm['swap_peak_mb'] / 1024:.1f} GB used")
    last = sm.get("last")
    if not last or now - dt.datetime.fromisoformat(last) > dt.timedelta(hours=1):
        bump("warn"); detail.append(f"sampler stale or missing (last sample {last or 'never'}; cron */15 ix_mem_sample.py)")
    if sm.get("top"):
        detail.append("largest now: " + ", ".join(f"{n} {mb / 1024:.1f} GB" for n, mb in sm["top"]))
    summary = "no reboots, jetsams or extra Chrome" if status == "ok" else \
        f"{sum(1 for d in detail if not d.startswith(('automation', 'largest', '(not counted)', 'tabs ', 'Chrome now')))} memory event(s) this week"
    return Finding("ix-memory", status, summary, detail, review=status != "ok")


def check_ix_memory(now: dt.datetime) -> Finding:
    out = ix(f"/usr/bin/python3 {IX_MEM} --summary", timeout=60)
    try:
        sm = json.loads(out.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        return Finding("ix-memory", "warn", "Ix memory summary unreadable", [out[:160]], review=True)
    return ix_memory_finding(sm, now)


_CARD_ANNOT = re.compile(r"[\[\(\{][^\]\)\}]*[\]\)\}]")   # did-fast's ANNOT_RE


def _norm(s: str) -> str:
    return re.sub(r"[\s_]+", "", s.lower())


def _agent_claims():
    spec = importlib.util.spec_from_file_location("agent_claims_for_health", MONO / "tools/did/agent_claims.py")
    mod = importlib.util.module_from_spec(spec); sys.modules["agent_claims_for_health"] = mod
    spec.loader.exec_module(mod); return mod


def _recurring_cards() -> list[str]:
    sys.path.insert(0, str(MONO / "lib"))
    import todoist
    return [t.get("content", "") for t in todoist.find_tasks(limit=5000)
            if (t.get("due") or {}).get("is_recurring")]


def unlinked_skill_cards(skill_names, cards, linked, declined) -> list[tuple[str, str]]:
    """(skill, card) pairs where a skill's name matches a recurring card by
    name ('1i9' ~ '1 i9', 'moralaudit' ~ 'moral audit', 'f695' ~ '1 f695')
    and the skill is neither linked nor declined. Name matching is the only
    signal: grepping SKILL.md for did-fast calls flags /did's own examples."""
    by_norm: dict[str, str] = {}
    for c in cards:
        clean = " ".join(_CARD_ANNOT.sub("", c).split())
        by_norm.setdefault(_norm(clean), clean)
    out = []
    for s in sorted(skill_names):
        if s in linked or s in declined:
            continue
        for key in (_norm(s), "1" + _norm(s)):
            if key in by_norm:
                out.append((s, by_norm[key]))
    return out


def check_skill_claims(cards: list[str] | None = None) -> Finding:
    """New skills that look like they belong to a recurring card should claim
    it in dtd while they run (/d-style). JM links them in agent_claims.py, or
    records a no in SKILL_NO_CLAIM so this stops asking."""
    ac = _agent_claims()
    skills = [d.name for d in SKILLS.iterdir() if (d / "SKILL.md").exists()]
    pairs = unlinked_skill_cards(skills, _recurring_cards() if cards is None else cards,
                                 set(ac.SKILL_CLAIMS), set(ac.SKILL_NO_CLAIM))
    if not pairs:
        return Finding("skill-claims", "ok", f"{len(ac.SKILL_CLAIMS)} skills linked to dtd cards; no new candidates")
    return Finding("skill-claims", "warn", f"{len(pairs)} skill(s) may need a dtd card link",
                   [f"/{s} → '{c}': link in agent_claims.SKILL_CLAIMS (+ hook prefilter), "
                    "or decline in SKILL_NO_CLAIM" for s, c in pairs], review=True)


# /1-i446 "dismiss" answers (2026-11-01). Alerts: {"tool","reason","through"}
# silences that tool/reason at or before `through` (later ones still surface).
# Neon: {"column","date"} silences one column on one diff day.
DISMISSED = VAULT / "z_meta" / "1-i446-dismissed.json"


def _dismissed() -> dict:
    try:
        return json.loads(DISMISSED.read_text())
    except Exception:  # noqa: BLE001
        return {}


# Alerts whose whole value is the real-time notification (2026-11-14: JM asked
# why Straylight's hotel/plane/hotspot wifi drops reached the weekly review).
# They stay in the report as one count line but never make a review item.
ALERTS_NO_REVIEW = {("net-probe", "link_degraded")}


def check_alerts(now: dt.datetime) -> Finding:
    if not ALERTS.exists():
        return Finding("alerts", "ok", "no alerts sink")
    cutoff = now - dt.timedelta(days=7)
    acks = _dismissed().get("alerts", [])
    groups: dict[tuple, dict] = {}
    for line in ALERTS.read_text().splitlines()[-2000:]:
        try:
            a = json.loads(line)
            ts = dt.datetime.fromisoformat(a.get("ts", "").replace("Z", "+00:00")).astimezone(TZ)
        except Exception:  # noqa: BLE001
            continue
        if ts < cutoff:
            continue
        if any(d.get("tool") == a.get("tool") and d.get("reason") == a.get("reason")
               and ts <= dt.datetime.fromisoformat(d["through"]).astimezone(TZ) for d in acks):
            continue
        k = (a.get("tool", "?"), a.get("reason", "?"), a.get("severity", "?"))
        g = groups.setdefault(k, {"n": 0, "last": ts, "detail": ""})
        g["n"] += 1
        if ts >= g["last"]:
            g["last"], g["detail"] = ts, str(a.get("detail", ""))[:120]
    quiet = {k: groups.pop(k) for k in list(groups) if k[:2] in ALERTS_NO_REVIEW}
    quiet_lines = [f"not for review: {k[0]} / {k[1]} ×{g['n']}, last {g['last']:%m-%d %H:%M}"
                   for k, g in quiet.items()]
    if not groups:
        return Finding("alerts", "ok", "no alerts to review in the last 7 days" if quiet
                       else "no alerts in the last 7 days", quiet_lines)
    detail = [f"{k[0]} / {k[1]} [{k[2]}] ×{g['n']}, last {g['last']:%m-%d %H:%M}: {g['detail']}"
              for k, g in sorted(groups.items(), key=lambda kv: kv[1]["last"], reverse=True)]
    crit = any(k[2] in ("critical", "error") for k in groups)
    return Finding("alerts", "fail" if crit else "warn", f"{sum(g['n'] for g in groups.values())} alert(s) in 7 days",
                   detail + quiet_lines, review=True)


NEON_DIFF_DIR = VAULT / "g245" / "neon-ledger" / "rules-diff"


def check_neon_rules(now: dt.datetime) -> Finding:
    """Neon off Excel step 3: is the nightly rule-engine parallel run alive,
    and which 0分 columns does the ledger still derive differently from Excel?
    JM asked for this to live here (2026-10-19) because he will not remember
    to check the diff himself; the Saturday 1 i446 card carries it."""
    files = sorted(NEON_DIFF_DIR.glob("20??-??-??.json")) if NEON_DIFF_DIR.exists() else []
    if not files:
        return Finding("neon-rules", "fail", "no rules-diff output yet (bin/run_neon_rules_diff.sh on Ix, cron 04:05)",
                       review=True)
    newest = dt.date.fromisoformat(files[-1].stem)
    age = (now.date() - newest).days
    detail, status, review = [], "ok", False
    if age > 2:
        status, review = "fail", True
        detail.append(f"newest diff is for {newest} ({age} days old) — the Ix 04:05 job is not running")
    neon_ok = _dismissed().get("neon-rules", [])
    mism: dict[str, int] = {}
    unknown: dict[str, int] = {}
    clean = 0
    for f in files[-7:]:
        try:
            d = json.loads(f.read_text())
        except Exception:  # noqa: BLE001
            continue
        s = d.get("summary", {})
        s_mism = [c for c in s.get("mismatch", []) if not any(o.get("column") == c and o.get("date") == f.stem for o in neon_ok)]
        for c in s_mism:
            mism[c] = mism.get(c, 0) + 1
        for u in s.get("unknown_inputs", []):
            unknown[u] = unknown.get(u, 0) + 1
        if not s_mism and not s.get("partial"):
            clean += 1
    n = len(files[-7:])
    if mism:
        status = "fail" if status == "fail" else "warn"
        review = True
        top = ", ".join(f"{c}×{k}" for c, k in sorted(mism.items(), key=lambda kv: -kv[1]))
        detail.append(f"columns the ledger derives differently from Excel (days in last {n}): {top}")
        detail.append("decide per column: rulebook gap in lib/neon/rules.py, or an Excel-side edit the ledger never saw")
    if unknown:
        topu = ", ".join(f"{u}×{k}" for u, k in sorted(unknown.items(), key=lambda kv: -kv[1])[:8])
        detail.append(f"inputs the ledger has never observed (partial derivations): {topu}")
    summary = f"parallel run: {clean}/{n} day(s) fully clean, newest {newest}" + (f"; {len(mism)} column(s) mismatching" if mism else "")
    return Finding("neon-rules", status, summary, detail, review=review)


def _load_triage():
    spec = importlib.util.spec_from_file_location("triage", MONO / "tools/triage/triage.py")
    mod = importlib.util.module_from_spec(spec); sys.modules["triage"] = mod
    spec.loader.exec_module(mod)
    return mod


def check_duplicates() -> Finding:
    """Downloads files with the same name as a neighbour but different bytes, queued by
    tools/triage on this host (2026-10-27: identical copies are deleted daily; JM
    reviews only same-name, different-content pairs here)."""
    triage = _load_triage()
    if not triage.DUPES.exists():
        return Finding("duplicates", "ok", f"no duplicate queue on {socket.gethostname().split('.')[0]}")
    pending, resolved = triage.review_queue(do_apply=APPLY)
    trashed = [r for r in resolved if r["outcome"].startswith("identical")]
    fixed = f"trashed {len(trashed)} now-identical" if APPLY and trashed else None
    if not pending:
        return Finding("duplicates", "ok", "no Downloads name clashes to review", fixed=fixed)
    detail = [f"{Path(r['path']).name} vs {Path(r['original']).name} "
              f"({r.get('size', 0) / 1e6:.1f} MB): keep both, keep one, or rename" for r in pending]
    return Finding("duplicates", "warn", f"{len(pending)} Downloads file(s) share a name with different contents",
                   detail, review=True, fixed=fixed)


# ---------------------------------------------------------------------------
# meta-work (2026-11-24, jm-ai-risks.md risk 4): hours on the system itself as
# a share of waking Toggl hours. Reporting only: one row, never a review item.
# ---------------------------------------------------------------------------
META_PROJECTS = ("i447", "infra")
META_SLEEP = "睡觉"
META_WEEKS = 8
META_AGENT_TAG = "😈"            # mcp/toggl_server/config.py AGENT_TAG: entries an agent inferred
META_CAP: float | None = None    # e.g. 0.06 once JM sets a cap; until then the row never warns


def scan_meta_work(now: dt.datetime, store: Path | None = None) -> list[dict]:
    """META_WEEKS trailing 7-day windows, newest first: {start, end, meta_h, wake_h, share, agent_h}.
    agent_h = waking hours on entries tagged META_AGENT_TAG (written by an agent from inference).
    Windows end the day BEFORE yesterday: the Saturday 04:40 run precedes the
    05:10 Toggl sync, so yesterday's rows are not in the store yet."""
    import sqlite3
    store = store or TOGGL_STORE
    end0 = now.astimezone(TZ).date() - dt.timedelta(days=2)
    lo = end0 - dt.timedelta(days=7 * META_WEEKS - 1)
    conn = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT day, project, tags, SUM(seconds) FROM entries WHERE day BETWEEN ? AND ? "
                            "AND seconds > 0 GROUP BY day, project, tags", (lo.isoformat(), end0.isoformat())).fetchall()
    finally:
        conn.close()
    out = []
    for k in range(META_WEEKS):
        end = end0 - dt.timedelta(days=7 * k)
        start = end - dt.timedelta(days=6)
        meta = wake = agent = 0.0
        for day, project, tags, sec in rows:
            if start.isoformat() <= day <= end.isoformat() and project != META_SLEEP:
                wake += sec / 3600
                if project in META_PROJECTS:
                    meta += sec / 3600
                try:
                    if META_AGENT_TAG in json.loads(tags or "[]"):
                        agent += sec / 3600
                except ValueError:
                    pass
        out.append({"start": start, "end": end, "meta_h": meta, "wake_h": wake,
                    "share": (meta / wake) if wake else None, "agent_h": agent})
    return out


def meta_work_finding(weeks: list[dict]) -> Finding:
    if not weeks or weeks[0]["share"] is None:
        return Finding("meta-work", "ok", "no Toggl hours in the last window (see toggl-store)")
    w0 = weeks[0]
    prior = [w["share"] for w in weeks[1:5] if w["share"] is not None]
    trend = " · ".join(f"{w['share'] * 100:.0f}" if w["share"] is not None else "–" for w in reversed(weeks))
    summary = (f"{'+'.join(META_PROJECTS)} {w0['share'] * 100:.1f}% of waking Toggl hours in the 7 days to "
               f"{w0['end']:%m-%d} ({w0['meta_h']:.1f} h of {w0['wake_h']:.0f} h)")
    if prior:
        mean = sum(prior) / len(prior)
        word = "up from" if w0["share"] > mean + 0.01 else "down from" if w0["share"] < mean - 0.01 else "level with"
        summary += f"; {word} the prior 4-week mean {mean * 100:.1f}%"
    summary += f"; {len(weeks)} weeks oldest first: {trend}%"
    if w0.get("agent_h"):
        summary += f"; agent-written entries {w0['agent_h']:.1f} h ({w0['agent_h'] / w0['wake_h'] * 100:.1f}% of waking hours)"
    over = META_CAP is not None and w0["share"] > META_CAP
    if META_CAP is not None:
        summary += f"; cap {META_CAP * 100:.0f}%" + (" EXCEEDED" if over else "")
    detail = [f"{w['start']:%m-%d}..{w['end']:%m-%d}: "
              + (f"{w['share'] * 100:.1f}% ({w['meta_h']:.1f} h of {w['wake_h']:.0f} h)"
                 + (f", agent-written {w['agent_h']:.1f} h" if w.get("agent_h") else "") if w["share"] is not None else "no hours")
              for w in weeks]
    return Finding("meta-work", "warn" if over else "ok", summary, detail)


TASK_COVERAGE = MONO / "tools" / "personal-dashboard" / "task_coverage.py"


def task_coverage_finding(r: dict) -> Finding:
    pts, mins = r.get("points", {}), r.get("minutes", {})
    summary = (f"分 with task {pts.get('task id on the write', 0):.0%}, surface {pts.get('surface known', 0):.0%}; "
               f"minutes linked to a task {mins.get('linked to a task', 0):.0%}")
    detail = [f"below target: {x}" for x in r.get("short", [])]
    return Finding("task-coverage", "warn" if detail else "ok", summary, detail)


def check_task_coverage() -> Finding:
    out = sh(["python3", str(TASK_COVERAGE), "7", "--json"], timeout=180)
    try:
        return task_coverage_finding(json.loads(out.strip().splitlines()[-1]))
    except Exception as e:  # noqa: BLE001
        return Finding("task-coverage", "warn", f"task_coverage.py gave no answer ({type(e).__name__})")


def check_meta_work(now: dt.datetime) -> Finding:
    if not TOGGL_STORE.exists():
        return Finding("meta-work", "ok", "no Toggl store (see toggl-store)")
    return meta_work_finding(scan_meta_work(now, TOGGL_STORE))


# ---------------------------------------------------------------------------
# skill-prune (2026-11-24, jm-ai-risks.md risk 3): suggest skills to retire.
# A skill counts as used when a Claude transcript on Ix from the last 60 days
# holds a slash command, a Skill tool call or an attributionSkill stamp for it,
# when a used skill's SKILL.md points at it (/-1l runs /auton156 by reading
# it), or when it is linked to a dtd card. Tools that run outside Claude (the
# ibx and -2n TUIs) leave no trace: a "keep" answer puts the name in
# 1-i446-dismissed.json under "skill_keep" and the check stops asking.
# ---------------------------------------------------------------------------
SKILL_USE_DAYS = 60
SKILL_MIN_AGE_DAYS = 30
SKILL_PRUNE_MAX = 5
SKILL_SKIP_DIRS = {"_archive", "synced"}
_SKILL_USE_RE = re.compile(r'<command-name>/?([^<]+)</command-name>|"skill":"([^"]+)"|"attributionSkill":"([^"]+)"')
_SKILL_USE_CMD = ("find ~/.claude/projects -name '*.jsonl' -mtime -%d -print0 | xargs -0 grep -ohE "
                  "'<command-name>/?[^<]{1,60}</command-name>|\"name\":\"Skill\",\"input\":\\{\"skill\":\"[^\"]{1,60}\"|"
                  "\"attributionSkill\":\"[^\"]{1,60}\"' | sort -u")


def parse_skill_uses(grep_out: str) -> set[str]:
    return {next(g for g in m.groups() if g).strip().lstrip("/") for m in _SKILL_USE_RE.finditer(grep_out)}


def _skill_created() -> dict[str, float]:
    """Skill dir -> unix time of the commit that added its SKILL.md. File
    mtimes are useless here: the 2026-11-01 resync restamped 20 at once."""
    out = sh(["git", "-C", str(MONO), "log", "--diff-filter=A", "--format=@%ct", "--name-only",
              "--", "skills/claude-skills"], timeout=60)
    created: dict[str, float] = {}
    ts = 0.0
    for line in out.splitlines():
        if line.startswith("@"):
            try:
                ts = float(line[1:])
            except ValueError:
                ts = 0.0
        elif line.endswith("/SKILL.md") and ts:
            parts = line.split("/")
            if len(parts) == 4:                       # skills/claude-skills/<name>/SKILL.md
                created[parts[2]] = min(ts, created.get(parts[2], ts))
    return created


def skill_prune_candidates(texts: dict[str, str], created: dict[str, float], used: set[str], keep: set[str],
                           archived: set[str], now_ts: float) -> tuple[list[str], list[str]]:
    """(resurrected, candidates). texts = live skill -> SKILL.md text.
    resurrected: live skills that also sit in _archive/ (retired once, back again).
    candidates: at least SKILL_MIN_AGE_DAYS old, unused, not kept, and not
    pointed at by a used skill; oldest first. A skill git never saw is skipped."""
    resurrected = sorted(n for n in texts if n in archived and n not in keep)
    used_text = "\n".join(t for n, t in texts.items() if n in used)
    cands = []
    for n in texts:
        if n in used or n in keep or n in archived:
            continue
        born = created.get(n)
        if born is None or now_ts - born < SKILL_MIN_AGE_DAYS * 86400:
            continue
        if re.search(r"(?<![\w/.-])/" + re.escape(n) + r"(?![\w-])", used_text):
            continue
        cands.append(n)
    return resurrected, sorted(cands, key=lambda n: (created[n], n))


def check_skill_prune(now: dt.datetime, grep_out: str | None = None) -> Finding:
    if grep_out is None:
        grep_out = ix(_SKILL_USE_CMD % SKILL_USE_DAYS, timeout=180)
    used = parse_skill_uses(grep_out)
    texts = {d.name: (d / "SKILL.md").read_text(errors="replace") for d in sorted(SKILLS.iterdir())
             if d.name not in SKILL_SKIP_DIRS and (d / "SKILL.md").exists()}
    if grep_out.startswith("ERROR") or not used & set(texts):
        return Finding("skill-prune", "warn", "could not read skill usage from Ix's Claude transcripts", [grep_out[:160]])
    arch = SKILLS / "_archive"
    archived = {d.name for d in arch.iterdir() if d.is_dir()} if arch.is_dir() else set()
    keep = {str(k) for k in _dismissed().get("skill_keep", [])}
    try:
        keep |= set(_agent_claims().SKILL_CLAIMS)       # run from a dtd card: in use by definition
    except Exception:  # noqa: BLE001
        pass
    created = _skill_created()
    resurrected, cands = skill_prune_candidates(texts, created, used, keep, archived, now.timestamp())
    if not resurrected and not cands:
        return Finding("skill-prune", "ok", f"{len(texts)} skills; none unused for {SKILL_USE_DAYS} days beyond those kept")
    detail = [f"/{n}: retired to _archive/ but live again"
              + (f" and used in the last {SKILL_USE_DAYS} days: un-retire it (delete the _archive copy)" if n in used
                 else " (a sync peer brought it back?): delete the live copy, or keep")
              for n in resurrected]
    detail += [f"/{n}: no use in {SKILL_USE_DAYS} days (added {dt.datetime.fromtimestamp(created[n], TZ):%Y-%m-%d}): "
               "retire to skills/claude-skills/_archive/, or keep" for n in cands[:SKILL_PRUNE_MAX]]
    if len(cands) > SKILL_PRUNE_MAX:
        detail.append(f"{len(cands) - SKILL_PRUNE_MAX} more unused skill(s) queued for later weeks")
    detail.append('"keep" = add the name to skill_keep in z_meta/1-i446-dismissed.json')
    bits = ([f"{len(resurrected)} retired skill(s) live again"] if resurrected else []) + \
           ([f"{len(cands)} of {len(texts)} skills unused for {SKILL_USE_DAYS} days; {min(len(cands), SKILL_PRUNE_MAX)} suggested to retire"] if cands else [])
    return Finding("skill-prune", "warn", "; ".join(bits), detail, review=True)


# ---------------------------------------------------------------------------
# Report + task
# ---------------------------------------------------------------------------
def run_all(now: dt.datetime) -> list[Finding]:
    out = []
    try:
        swept = sweep_notes(dry=not APPLY)
    except Exception as e:  # noqa: BLE001
        swept = [f"sweep failed: {type(e).__name__}: {e}"]
    for fn in (check_singletons, check_duplicate_notes, lambda: check_root(VAULT, Path.home(), swept=swept), check_style, lambda: check_toggl_store(now), lambda: check_meta_work(now), check_task_coverage, lambda: check_syncthing(now), lambda: check_git_autopush(now), lambda: check_github_contrib(now),
               lambda: check_skills_backup(now), lambda: check_perm_sync(now), lambda: check_onedrive_neon(now), check_time_machine,
               check_ix_cron, check_launchd, lambda: check_ix_memory(now), lambda: check_lease_signer(now), lambda: check_autofix(now), check_skill_claims, lambda: check_skill_prune(now), lambda: check_alerts(now), lambda: check_neon_rules(now),
               check_duplicates):
        try:
            out.append(fn())
        except Exception as e:  # noqa: BLE001 — one broken check must not hide the others
            name = getattr(fn, "__name__", "check").replace("check_", "").replace("<lambda>", "check")
            out.append(Finding(name, "fail", f"check crashed: {str(e)[:120]}", review=True))
    return out


ICON = {"ok": "✅", "warn": "⚠️", "fail": "❌"}

# "What it checks" column (JM 2026-11-08: "so that I remember"). Static per
# check; keep in step with the check functions above.
CHECK_WHAT = {
    "singletons": "Vault folders holding fewer than ~3 docs, which should be merged into their parent.",
    "duplicate-notes": "Two or more live notes (outside dated folders) sharing one name, with the notes whose bare wikilinks to that name are ambiguous.",
    "vault-root": "Loose files at the vault root (only folders, CLAUDE.md and dotfiles belong there) and items at the top of ~ outside the home-folder layout.",
    "style": "Live note filenames and titles: ASCII kebab-case, YYYY-MM-DD dates, no Arabic or CJK+English titles, titles ≤40 chars.",
    "toggl-store": "i156/toggl.sqlite: last completed sync under 36h old, entries on each of the last 7 days, no short sync windows, and the dashboard export caught up.",
    "meta-work": "Reporting only: i447 + infra hours as a share of waking (non-睡觉) Toggl hours, for 8 trailing 7-day windows ending two days ago, plus the hours on entries tagged `😈` (written by an agent from inference). Never a review item; warns only once META_CAP is set and exceeded.",
    "syncthing": "Syncthing on this host: every device connected, every folder idle and fully synced with no errors. Rescans out-of-sync folders.",
    "git-autopush": "~/vault and ~/i446-monorepo on Ix: no stuck rebase, a commit within 24h, nothing unpushed, no warnings in the autopush logs.",
    "github-contrib": "What GitHub holds and credits for ~/i446-monorepo and ~/vault: the pushed branch under 24h old, commits attributed to the account, nothing stranded off the default branch for over a week, at least half of the week's default-branch commits credited, a contribution on each of the last 7 days, and a week total at least half the prior 4-week average.",
    "skills-backup": "~/.claude/skills on Ix has a git auto-commit within 24h (cron runs every 10 min).",
    "perm-sync": "Both Ix and Straylight ran the hourly Claude permission-allowlist sync within 48h (state files in i446-monorepo/scripts/.perm-sync).",
    "onedrive-neon": "Ix's Neon workbook was modified within 3 days, and every other Mac's copy (from its hourly stamp) is within 24h of it or absent. A Mac with no usable stamp is reported as not compared, never as in step. Straylight holds no copy by design (2026-12-29) and is not compared.",
    "time-machine": "A Time Machine destination is configured and the latest backup is at most 2 days old (Ix; Straylight is exempt).",
    "ix-cron": "Ix's live crontab matches the committed config/ix.crontab.",
    "launchd": "Ix's com.jm.* launch agents: any that is stopped with a non-zero last exit code (a job failing on every run).",
    "ix-memory": "Ix over 7 days: reboots, jetsam/panic/Chrome hang reports, Chrome restarts or extra instances, Chrome over 6 GB, swap over 90%.",
    "lease-signer": "The AppFolio lease countersigner on Ix: daemon running, no open 2FA-expired alert, and the session proven to work (sign, auto-relogin or daily probe) within 2 days.",
    "skill-claims": "Skills named like a recurring Todoist card but neither linked to dtd (SKILL_CLAIMS) nor declined (SKILL_NO_CLAIM).",
    "skill-prune": "Skills with no slash command, Skill call or attribution in 60 days of Ix's Claude transcripts (older than 30 days, not card-linked, not kept, not called by a used skill), five a week, plus retired skills that are live again.",
    "alerts": "Tool alerts in z_ibx/alerts.jsonl over 7 days, grouped by tool and reason, minus ones dismissed in 1-i446-dismissed.json.",
    "neon-rules": "The nightly Neon rule-engine parallel run is under 2 days old, and which 0分 columns the ledger derives differently from Excel.",
    "duplicates": "Downloads files sharing a name with a neighbour but differing in bytes (queued by triage). Trashes pairs that have become identical.",
}


def build_report(findings: list[Finding], today: dt.date) -> str:
    lines = ["---", f'title: "1-i446 Vault Health {today.isoformat()}"', f"date: {today.isoformat()}",
             "type: audit", "tags: [z_meta, audit, i446, i447]", "source: vault_health.py", "status: active", "---",
             f"Weekly vault-health run on {socket.gethostname()}. Rules: singletons, duplicate notes, style (filenames/titles), Toggl store, meta-work share, Syncthing, git autopush, GitHub contributions, "
             "skills backup, perm sync, OneDrive Neon, Time Machine, Ix cron, launchd agents, Ix memory, lease signer, skill claims, skill pruning, alerts, Neon rule-engine parallel run, Downloads duplicates. Review items are in the 😈 Todoist task.", "",
             "| # | Check | Status | Summary | Auto-fixed | What it checks |", "|---|---|---|---|---|---|"]
    # Numbered rows (user request 2026-10-17: "number each check") so the
    # conversation can refer to "check 6" and the detail sections match.
    for n, f in enumerate(findings, 1):
        lines.append(f"| {n} | {f.check} | {ICON[f.status]} {f.status} | {f.summary} | {f.fixed or ''} | {CHECK_WHAT.get(f.check, '')} |")
    for n, f in enumerate(findings, 1):
        if f.detail:
            lines += ["", f"## {n}. {f.check}"] + [f"- {d}" for d in f.detail]
    return "\n".join(lines) + "\n"


def build_description(findings: list[Finding], report_rel: str) -> str:
    items = [f for f in findings if f.review]
    head = [f"1-i446 weekly vault-health review. Report: {report_rel}",
            f"{len(items)} item(s) need a decision. Walk through them WITH me, numbered, one decision each. "
            "Don't change anything until I answer. Auto-fixes already applied are listed in the report.", ""]
    body = []
    n = 0
    for f in items:
        n += 1
        body.append(f"{n}. [{f.check}] {f.summary}")
        for d in f.detail[:12]:
            body.append(f"   - {d}")
        if len(f.detail) > 12:
            body.append(f"   - … {len(f.detail) - 12} more in the report")
    return "\n".join(head + body)[:15000]


def upsert_task(findings: list[Finding], report_rel: str, today: dt.date) -> str:
    td = singleton_audit._todoist()
    items = td._fetch_tasks(f"search: {TASK_KEY}")
    existing = next((t for t in items if isinstance(t, dict)
                     and t.get("content", "").lstrip(AUTO_MARK).strip().startswith(TASK_KEY)), None)
    clear = not any(f.review for f in findings)
    desc = f"all clear {today.isoformat()}. Report: {report_rel}" if clear else build_description(findings, report_rel)
    tag = " (all clear)" if clear else ""
    if existing:
        td._api("POST", f"/tasks/{existing['id']}", {"description": desc})
        return f"updated task {existing['id']}{tag}"
    t = td._api("POST", "/tasks", {"content": TASK_CONTENT, "labels": TASK_LABELS, "project_id": TASK_PROJECT,
                                   "due_string": "every Saturday", "description": desc,
                                   "duration": 20, "duration_unit": "minute"})
    return f"created recurring task {t.get('id') if isinstance(t, dict) else '?'}{tag}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    global APPLY
    APPLY = not (a.dry_run or a.json)
    now = dt.datetime.now(TZ); today = now.date()
    findings = run_all(now)
    if a.json:
        print(json.dumps([asdict(f) for f in findings], ensure_ascii=False, indent=2)); return 0
    report = build_report(findings, today)
    if a.dry_run:
        print(report); return 0
    REPORT_DIR.mkdir(exist_ok=True)
    path = REPORT_DIR / f"{today.isoformat()}-1-i446.md"
    path.write_text(report)
    rel = str(path.relative_to(VAULT))
    try:
        status = upsert_task(findings, rel, today)
    except Exception as e:  # noqa: BLE001
        status = f"todoist failed: {e}"
    worst = max((f.status for f in findings), key=["ok", "warn", "fail"].index)
    print(f"{today} 1-i446: {worst}; {sum(f.review for f in findings)} review item(s) → {rel}; {status}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
