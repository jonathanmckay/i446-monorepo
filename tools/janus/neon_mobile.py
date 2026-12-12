#!/usr/bin/env python3
"""neon_mobile: janus's Neon tabs for the phone (2026-12-12).

JM (new-notes 2026-12-11): "Janis iOS needs to show the rest of the neon views
with a" -- cut off; read as "a tab strip", the same tabs the TUI has (^T).

The layout is the TUI's own: tools/tg/neon_tabs.Tabs.render() draws a sheet
for a pane `cols` wide, and this module hands that to the phone as lines of
[style index, text, cell width] runs. The pane is LINES tall rather than a
terminal's height, so the phone scrolls natively through a few months ending
the usual rows past today; the pinned header comes back as its own block
(`head`) for the page to keep sticky. Nothing here writes Neon.

  payload(tab, cols, page)  -> the JSON /api/neon answers
  tab_list()                -> the JSON /api/neon/tabs answers (the app's strip)
  PAGE                      -> /neon, the page the iOS web view and Safari show

One Tabs instance for the process, made on first use (importing mobile.py,
which every test does, must not read the live 900 KB snapshot) and only ever
touched under _LOCK: Flask is threaded and Tabs keeps its tab and scroll
position as state.
"""
from __future__ import annotations

import datetime as dt
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tg"))
import neon_grid  # noqa: E402
import neon_tabs  # noqa: E402

LINES = 120                 # pane height rendered for the phone (rows it can scroll through)
MIN_COLS, MAX_COLS = 30, 160
STATE_FILE = Path.home() / ".cache" / "janus" / "neon-mobile-tab.json"   # never written: nothing here calls save()
TUI_HINT = " · ^T tab · ⎋ janus"

_LOCK = threading.RLock()
_TABS: neon_tabs.Tabs | None = None
_BUILD = {"running": False, "last": 0.0, "error": ""}


def _under_test() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) and not os.environ.get("NEON_TEST_DB_OK")


def _ledger_today() -> tuple:
    """0分's today row from the Neon ledger, keyed by column letter (the same
    source janus.py's _neon_ledger_today wires)."""
    from neon import view as _nview, rules as _nrules
    v = _nview.day_view(dt.date.today().isoformat())
    if not v:
        return None, None
    values = dict(v.get("cols") or {})
    if v.get("total") is not None:
        values["D"] = v["total"]
    glyph_col = {g: c for c, g in _nrules.BLOCK_COLS.items()}
    for glyph, pts in (v.get("blocks") or {}).items():
        if glyph in glyph_col:
            values[glyph_col[glyph]] = pts
    return values, (v.get("through") or "")[11:19] or None


def _ledger_writes(since_epoch: float) -> dict:
    from neon import ledger as _nledger
    since = dt.datetime.fromtimestamp(max(0, since_epoch)).isoformat(timespec="seconds")
    return _nledger.writes_since(since)


def make_tabs(grid_file: Path | None = None, src: Path | None = None) -> neon_tabs.Tabs:
    """A Tabs wired like the TUI's (janus.py, "Neon tabs"): today's row comes
    from the Neon book, else the ledger, not from the last save. Under pytest
    the live sources stay off."""
    t = neon_tabs.Tabs(state_file=STATE_FILE, grid_file=grid_file, src=src, remote=False)
    if not _under_test():
        import neon_book_reads
        t.live_sources["0分"] = _ledger_today
        t.write_source = _ledger_writes
        t.row_source = neon_book_reads.row
        t.refresh_live()
    return t


def tabs() -> neon_tabs.Tabs:
    global _TABS
    with _LOCK:
        if _TABS is None:
            _TABS = make_tabs()
        return _TABS


# --- snapshot rebuilds ---------------------------------------------------------
def _stale(t: neon_tabs.Tabs) -> bool:
    """The workbook was saved after the snapshot was built, or the snapshot is
    another day's. A snapshot the TUI on this host just built counts as ours."""
    try:
        src_m = int(t.src.stat().st_mtime)
    except OSError:
        return False
    if t.snap is None:
        return True
    return src_m > int(t.snap.get("src_mtime") or 0) or not t._current_day()


def _build(t: neon_tabs.Tabs, run=subprocess.run) -> None:
    """Build into a file of our own, then swap it in: the TUI builds the same
    snapshot through `<out>.tmp`, and two builders sharing that name can leave
    one of them a half-written file."""
    priv = t.grid_file.with_name(t.grid_file.stem + ".mobile-build.json")
    error = ""
    cmd = [sys.executable, str(Path(neon_grid.__file__).resolve()), "build", "--src", str(t.src),
           "--out", str(priv)]
    kw = dict(capture_output=True, text=True, timeout=neon_tabs.BUILD_TIMEOUT_S, stdin=subprocess.DEVNULL)
    try:
        r = run(cmd, **kw)
        if r.returncode != 0 and "not permitted" in (r.stderr or ""):
            # launchd's python may stat the workbook in OneDrive but not open
            # it (TCC; found 2026-12-12). Same way round it as the backup jobs:
            # through sshd, whose children have Full Disk Access.
            r = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "localhost",
                     " ".join(shlex.quote(c) for c in cmd)], **kw)
        if r.returncode == 0 and priv.exists():
            with _LOCK:
                os.replace(priv, t.grid_file)
                t.load()
        else:
            error = ((r.stderr or r.stdout or "build failed").strip().splitlines() or ["build failed"])[-1][:200]
    except Exception as e:                          # timeout, missing workbook, …
        error = "%s: %s" % (type(e).__name__, str(e)[:160])
    finally:
        with _LOCK:
            _BUILD["running"], _BUILD["error"] = False, error
            t._memo = None


def _maybe_build(t: neon_tabs.Tabs, now: float | None = None) -> bool:
    """Start a background rebuild when the snapshot is stale; at most one at a
    time and one per REBUILD_MIN_S. Call under _LOCK."""
    now = time.monotonic() if now is None else now
    if _under_test() or _BUILD["running"]:
        return False
    if _BUILD["last"] and now - _BUILD["last"] < neon_tabs.REBUILD_MIN_S:
        return False
    if not _stale(t):
        return False
    _BUILD["running"], _BUILD["last"] = True, now
    threading.Thread(target=_build, args=(t,), daemon=True, name="neon-mobile-build").start()
    return True


# --- fragments -> lines ----------------------------------------------------------
def css(style: str) -> str:
    """A prompt_toolkit style string ("bold bg:#rrggbb #rrggbb") as inline CSS."""
    fg = bg = ""
    extra = []
    reverse = False
    for tok in (style or "").split():
        if tok.startswith("bg:"):
            bg = tok[3:]
        elif tok.startswith("fg:"):
            fg = tok[3:]
        elif tok.startswith("#"):
            fg = tok
        elif tok == "bold":
            extra.append("font-weight:700")
        elif tok == "italic":
            extra.append("font-style:italic")
        elif tok == "underline":
            extra.append("text-decoration:underline")
        elif tok == "reverse":
            reverse = True
    if reverse:
        fg, bg = bg or "#0a0a0f", fg or "#cfcfcf"
    out = []
    if fg.startswith("#"):
        out.append("color:" + fg)
    if bg.startswith("#"):
        out.append("background:" + bg)
    return ";".join(out + extra)


def _runs(text: str) -> list:
    """`text` cut where the character width changes, as (text, cells): a run of
    CJK gets exactly two cells a character on the page, whatever font it falls
    back to, so the columns after it stay put."""
    out: list = []
    for ch in text:
        w = neon_grid.cwidth(ch)
        if out and (w == 0 or out[-1][2] == w):
            out[-1][0] += ch
            out[-1][1] += w
        else:
            out.append([ch, w, w or 1])
    return [(t, n) for t, n, _ in out]


def to_lines(frags: list) -> tuple:
    """(lines, styles): each line a list of [style index, text, cells]."""
    styles: list = []
    index: dict = {}
    lines: list = [[]]
    for frag in frags:
        style, text = frag[0], frag[1]
        parts = text.split("\n")
        for i, part in enumerate(parts):
            if i:
                lines.append([])
            if not part:
                continue
            k = index.get(style)
            if k is None:
                k = index[style] = len(styles)
                styles.append(style)
            for run, cells in _runs(part):
                lines[-1].append([k, run, cells])
    return lines, styles


def _text(line: list) -> str:
    return "".join(f[1] for f in line)


def _newlines(frags: list) -> int:
    return sum(f[1].count("\n") for f in frags)


def _head_counts(t: neon_tabs.Tabs, sh: dict, cols: int, lines: int) -> tuple:
    """(panel lines, pinned header lines, pages of columns) for the branch
    Tabs.render takes on `sh`."""
    if sh["name"] in neon_tabs.MISSING:
        return 0, neon_tabs.HEADER_LINES, 1
    st = neon_tabs._staggered(sh, cols)
    if st:
        return 0, _newlines(st[1]), 1
    pages, per, panel, _ = t._layout(sh, cols, lines)
    return sum(_newlines(p) for p in panel), sh["header_rows"] * per, len(pages)


def _resolve(tab: str, names: list) -> str | None:
    """The sheet `tab` names: its name, its strip label, or its name with the
    "+" a query string turned into a space ("i9 m5x2"). "" = the first sheet."""
    if not names:
        return None
    tab = (tab or "").strip()
    if tab in names:
        return tab
    for n in names:
        if tab in (neon_tabs.TAB_LABEL.get(n, n), n.replace("+", " ")):
            return n
    return names[0]


def _tab_list(t: neon_tabs.Tabs) -> list:
    return [{"name": s["name"], "label": neon_tabs.TAB_LABEL.get(s["name"], s["name"]),
             "color": s.get("tab") or "", "ink": neon_tabs._ink(s.get("tab") or "#d0d0d0")}
            for s in t.sheets()]


def tab_list() -> dict:
    t = tabs()
    with _LOCK:
        t.load()
        _maybe_build(t)
        return {"ok": True, "tabs": _tab_list(t), "building": _BUILD["running"]}


def payload(tab: str = "", cols: int = 58, page: int = 0, lines: int = LINES,
            t: neon_tabs.Tabs | None = None) -> dict:
    t = t or tabs()
    try:
        cols = max(MIN_COLS, min(MAX_COLS, int(cols)))
    except (TypeError, ValueError):
        cols = 58
    try:
        page = max(0, int(page))
    except (TypeError, ValueError):
        page = 0
    with _LOCK:
        if not t.load():
            t.refresh_live()            # load() only repaints today's row when the file changed
        _maybe_build(t)
        out = {"ok": True, "tabs": _tab_list(t), "building": _BUILD["running"],
               "error": _BUILD["error"], "cols": cols}
        name = _resolve(tab, [s["name"] for s in t.sheets()])
        if name is None:
            out.update(tab=None, head=[], lines=[], styles=[], today_line=None, page=0, pages=1,
                       status="building the Neon snapshot…" if out["building"] or not out["error"]
                       else "Neon snapshot failed: " + out["error"])
            return out
        t.tab = t.names().index(name)
        sh = t.sheet()
        t.scroll[name] = [None, page]   # today's row, on the asked page of columns
        rows, styles = to_lines(t.render(cols, lines))
        panel_n, head_n, pages = _head_counts(t, sh, cols, lines)
        page = t.scroll[name][1]
    status = _text(rows[-1]).replace(TUI_HINT, "").strip() if rows else ""
    rows = rows[1:-1]                                   # the TUI's tab strip, its status line
    while rows and not _text(rows[-1]).strip():         # the padding under the last row
        rows.pop()
    panel, head, body = rows[:panel_n], rows[panel_n:panel_n + head_n], rows[panel_n + head_n:]
    today = None
    if not panel:                       # hcbi opens on its week panel, whose dates carry today's style too
        try:
            k = styles.index(neon_tabs.TODAY_STYLE)
            today = max((i for i, ln in enumerate(body) if any(f[0] == k for f in ln)), default=None)
        except ValueError:
            pass
    out.update(tab=name, label=neon_tabs.TAB_LABEL.get(name, name), panel=panel, head=head, lines=body,
               styles=[css(s) for s in styles], today_line=today, page=page, pages=pages, status=status)
    return out


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, user-scalable=no">
<title>neon</title>
<style>
  * { box-sizing:border-box; -webkit-tap-highlight-color:transparent; }
  html,body { margin:0; height:100%; background:#0a0a0f; color:#cfcfcf; overflow:hidden;
    font:11px/1.4 ui-monospace,"SF Mono",Menlo,Monaco,monospace;
    -webkit-text-size-adjust:none; -webkit-font-smoothing:antialiased; }
  body { display:flex; flex-direction:column; }
  #strip { display:flex; gap:5px; overflow-x:auto; flex:none; font-size:13px;
    padding:calc(env(safe-area-inset-top) + 7px) 8px 7px; background:#1b1b1b; }
  body.embed #strip { display:none; }
  #strip a { flex:none; padding:4px 9px; border-radius:5px; background:#303030; color:#9a9a9a;
    text-decoration:none; white-space:nowrap; }
  #strip a.on { background:#d0d0d0; color:#000; font-weight:700; }
  #grid { flex:1; overflow-y:auto; overflow-x:hidden; -webkit-overflow-scrolling:touch; }
  #head { position:sticky; top:0; z-index:2; background:#0a0a0f; }
  .l { white-space:pre; height:1.4em; overflow:hidden; }
  .l span { display:inline-block; height:100%; vertical-align:top; overflow:hidden; }
  #bar { flex:none; display:flex; align-items:center; gap:8px; color:#8a8a8a;
    padding:5px 8px calc(env(safe-area-inset-bottom) + 5px); border-top:1px solid #222; }
  #status { flex:1; min-width:0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  #bar button { background:none; border:1px solid #333; color:#9a9a9a; border-radius:6px;
    font:inherit; font-size:15px; padding:4px 12px; }
  #bar button:disabled { opacity:.3; }
  #pager { display:none; flex:none; align-items:center; gap:6px; }
  #probe { position:absolute; visibility:hidden; width:100ch; height:0; }
  #msg { padding:24px 14px; color:#8a8a8a; font-size:13px; }
</style>
</head>
<body>
<div id="probe"></div>
<div id="strip"></div>
<div id="grid"><div id="panel"></div><div id="head"></div><div id="body"></div></div>
<div id="bar"><span id="status">…</span>
  <span id="pager"><button id="prev">‹</button><span id="pg"></span><button id="next">›</button></span></div>
<script>
const q = new URLSearchParams(location.search);
if (q.get('embed')) document.body.classList.add('embed');
let tab = q.get('tab') || '', page = 0, pages = 1, last = '', drawn = '', again = null;
const $ = id => document.getElementById(id);
const grid = $('grid');

function cols() {
  const ch = $('probe').getBoundingClientRect().width / 100;
  return Math.max(30, Math.floor(grid.clientWidth / (ch || 6.6)));
}
function line(fr, styles) {
  const d = document.createElement('div');
  d.className = 'l';
  for (const f of fr) {
    const s = document.createElement('span');
    s.style.cssText = styles[f[0]] + ';width:' + f[2] + 'ch';
    s.textContent = f[1];
    d.appendChild(s);
  }
  return d;
}
function fill(el, rows, styles) {
  const frag = document.createDocumentFragment();
  for (const r of rows) frag.appendChild(line(r, styles));
  el.replaceChildren(frag);
}
function draw(d) {
  const strip = $('strip');
  strip.replaceChildren();
  const home = document.createElement('a');
  home.href = '/'; home.textContent = 'janus';
  strip.appendChild(home);
  for (const t of d.tabs) {
    const a = document.createElement('a');
    a.href = '?tab=' + encodeURIComponent(t.name);
    a.textContent = t.label;
    if (t.name === d.tab) { a.className = 'on'; if (t.color) { a.style.background = t.color; a.style.color = t.ink; } }
    strip.appendChild(a);
  }
  $('status').textContent = d.status || '';
  pages = d.pages || 1; page = d.page || 0;
  $('pager').style.display = pages > 1 ? 'flex' : 'none';
  $('pg').textContent = (page + 1) + '/' + pages;
  $('prev').disabled = page <= 0; $('next').disabled = page >= pages - 1;
  if (!d.tab) {
    $('panel').replaceChildren(); $('head').replaceChildren();
    const m = document.createElement('div'); m.id = 'msg'; m.textContent = d.status;
    $('body').replaceChildren(m);
    return;
  }
  const keep = grid.scrollTop, view = d.tab + '|' + page + '|' + d.cols;
  fill($('panel'), d.panel || [], d.styles);
  fill($('head'), d.head, d.styles);
  fill($('body'), d.lines, d.styles);
  if (view !== drawn) {             // a new tab, page or width opens on today; a refresh stays put
    drawn = view;
    const el = d.today_line == null ? null : $('body').children[d.today_line];
    if (el) el.scrollIntoView({block: 'center'}); else grid.scrollTop = 0;
  } else grid.scrollTop = keep;
}
async function load() {
  clearTimeout(again);
  try {
    const r = await fetch('/api/neon?tab=' + encodeURIComponent(tab) + '&cols=' + cols() + '&page=' + page,
                          {cache: 'no-store'});
    const txt = await r.text();
    const d = JSON.parse(txt);
    if (d.building) again = setTimeout(load, 3000);     // the snapshot is being rebuilt: come back for it
    if (txt === last) return;
    last = txt;
    tab = d.tab || tab;
    draw(d);
  } catch (e) {
    $('status').textContent = '⚠ offline · ' + new Date().toTimeString().slice(0, 5);
    last = '';
  }
}
function turn(by) {
  const p = Math.max(0, Math.min(pages - 1, page + by));
  if (p !== page) { page = p; load(); }
}
$('prev').onclick = () => turn(-1);
$('next').onclick = () => turn(1);
let t0 = null;
grid.addEventListener('touchstart', e => { t0 = e.touches[0]; }, {passive: true});
grid.addEventListener('touchend', e => {
  if (!t0 || pages < 2) return;
  const t = e.changedTouches[0], dx = t.clientX - t0.clientX, dy = t.clientY - t0.clientY;
  t0 = null;
  if (Math.abs(dx) > 70 && Math.abs(dx) > 2.5 * Math.abs(dy)) turn(dx < 0 ? 1 : -1);
}, {passive: true});
setInterval(load, 60000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
window.addEventListener('resize', load);
load();
</script>
</body>
</html>"""
