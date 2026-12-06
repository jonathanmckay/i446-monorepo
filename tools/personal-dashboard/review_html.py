"""/review page template (data: /api/review, drill-down: /api/slice/detail).
Kept out of dashboard.py; page() takes the shared head and chart JS so the
look and the offline/prefix shim are the same as every other page."""

_STYLE = """
<style>
.controls { display: flex; flex-wrap: wrap; gap: 12px; align-items: baseline; }
.seg { display: inline-flex; border: 1px solid var(--nav); border-radius: 4px; overflow: hidden; }
.seg button { background: var(--card); color: var(--h2); border: 0; padding: 4px 10px; font: inherit; font-size: 12px; letter-spacing: 1px; cursor: pointer; }
.seg button.on { background: var(--nav); color: var(--text); }
.tot { font-size: 13px; color: var(--h1); font-variant-numeric: tabular-nums; }
.tot b { color: var(--text); font-weight: 600; }
table.rv { width: 100%; border-collapse: collapse; font-size: 12px; font-variant-numeric: tabular-nums; }
table.rv td, table.rv th { padding: 3px 6px; text-align: left; vertical-align: top; }
table.rv th { color: var(--h2); font-weight: normal; letter-spacing: 1px; font-size: 11px; }
table.rv td.n, table.rv th.n { text-align: right; white-space: nowrap; }
table.rv tr.click { cursor: pointer; }
table.rv tr.click:hover td { background: var(--badge-bg); }
.grp { margin: 14px 0 4px; font-size: 12px; color: var(--h1); display: flex; gap: 10px; align-items: baseline; }
.grp .g { flex: 1; }
.grp .s { color: var(--h2); white-space: nowrap; font-variant-numeric: tabular-nums; }
.dom { display: inline-block; font-size: 10px; color: var(--badge-text); background: var(--badge-bg); border-radius: 3px; padding: 0 5px; margin-right: 4px; }
.pos { color: #00e676; } .neg { color: #ff5252; } .mut { color: var(--h2); }
.note { font-size: 11px; color: var(--h2); margin-top: 10px; }
.words p { font-size: 12px; margin: 2px 0 8px; line-height: 1.4; }
.words .d { color: var(--h2); margin-right: 8px; font-variant-numeric: tabular-nums; }
.words a, .rv a { color: var(--text); }
.sub { font-size: 11px; color: var(--h2); letter-spacing: 1px; text-transform: uppercase; margin: 14px 0 6px; }
.bar { display: inline-block; height: 8px; border-radius: 2px; vertical-align: middle; }
#detail { position: fixed; left: 50%; bottom: 16px; transform: translateX(-50%); width: min(960px, 96vw); max-height: 55vh; overflow: auto; z-index: 8; box-shadow: 0 4px 24px rgba(0,0,0,.5); display: none; }
#detail h2 button { float: right; background: none; border: 0; color: var(--h2); font: inherit; cursor: pointer; }
</style>
"""

_BODY = """
<div class="topbar">
  <div class="controls">
    <h1>JM DASH · REVIEW</h1>
    <span class="seg" id="periodSeg"><button data-v="day">DAY</button><button data-v="week">WEEK</button><button data-v="month">MONTH</button><button data-v="jmmonth" title="4-4-5 label-month, as /2s counts it">4-4-5</button><button data-v="quarter">QUARTER</button></span>
    <span class="pager" style="float:none;margin:0;"><button data-dir="-1" title="earlier">‹</button><button data-dir="1" title="later">›</button></span>
    <span id="windowLabel"></span>
    <span class="tot" id="totals"></span>
  </div>
  <a class="nav-link" href="/">← DASH</a>
</div>
<div class="grid">
  <div class="card"><h2 id="accH">Accomplished</h2><div id="acc"></div></div>
  <div class="card"><h2>Goals</h2><div id="goals"></div></div>
  <div class="card"><h2 id="timeH">Time</h2><div id="time"></div></div>
  <div class="card"><h2>Balances</h2><div id="bal"></div></div>
  <div class="card"><h2>Slipped</h2><div id="slip"></div></div>
  <div class="card words"><h2>Words</h2><div id="words"></div></div>
  <div class="card"><h2>Return · 分 per hour</h2><div id="ret"></div></div>
  <div class="note" id="notes"></div>
</div>
<div class="card" id="detail"><h2><span id="detailH"></span><button onclick="closeDetail()">✕</button></h2><div id="detailBody"></div></div>
<script>
""" + "%JS_HEAD%" + """
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const int = v => v == null ? '—' : Math.round(v).toLocaleString();
const sgn = v => v == null ? '—' : `<span class="${v > 0 ? 'pos' : v < 0 ? 'neg' : 'mut'}">${v > 0 ? '+' : ''}${Math.round(v).toLocaleString()}</span>`;
const hm = m => m == null ? '—' : (m >= 60 ? `${Math.floor(m / 60)}h${String(Math.round(m % 60)).padStart(2, '0')}` : `${Math.round(m)}m`);
const obs = p => 'obsidian://open?path=' + encodeURIComponent(p);
const qs = new URLSearchParams(location.search);
const st = {period: qs.get('period') || 'week', offset: parseInt(qs.get('offset') || '0', 10) || 0,
            start: qs.get('start') || '', end: qs.get('end') || ''};
let W = null;

document.querySelectorAll('#periodSeg button').forEach(b => {
  b.onclick = () => { st.period = b.dataset.v; st.offset = 0; st.start = st.end = ''; go(); };
});
document.querySelectorAll('.pager button').forEach(b => {
  b.onclick = () => {
    const dir = +b.dataset.dir;
    if (st.start && st.end) {   // explicit span (/2s): slide by its length
      const s = new Date(st.start + 'T12:00'), e = new Date(st.end + 'T12:00');
      const n = Math.round((e - s) / 864e5) + 1;
      const f = d => { d.setDate(d.getDate() + dir * n); return d.toISOString().slice(0, 10); };
      st.start = f(s); st.end = f(e);
    } else {
      st.offset = Math.max(0, st.offset - dir);
    }
    go();
  };
});

function go() {
  const p = new URLSearchParams({period: st.period});
  if (st.offset) p.set('offset', st.offset);
  if (st.start && st.end) { p.set('start', st.start); p.set('end', st.end); }
  history.replaceState(null, '', location.pathname + '?' + p);
  document.querySelectorAll('#periodSeg button').forEach(b => b.classList.toggle('on', b.dataset.v === st.period && !st.start));
  document.querySelector('.pager [data-dir="1"]').disabled = !st.start && st.offset === 0;
  document.getElementById('windowLabel').textContent = '…';
  cachedJSON('/api/review?' + p).then(render).catch(e => {
    document.getElementById('windowLabel').textContent = 'unavailable: ' + e.message;
  });
}

function table(head, rows) {
  return `<table class="rv"><tr>${head.map(h => `<th class="${h[1] || ''}">${h[0]}</th>`).join('')}</tr>${rows.join('')}</table>`;
}

function render(d) {
  W = d.window;
  document.getElementById('windowLabel').textContent = W.label + (W.in_progress ? ' · in progress' : '');
  document.getElementById('totals').innerHTML = `<b>${int(d.fen)}</b> 分 · <b>${hm(d.minutes)}</b> tracked`;
  const a = d.accomplished;
  document.getElementById('accH').textContent = `Accomplished · ${a.count} tasks · ${int(a.fen)} 分 · ${hm(a.minutes)}`;
  document.getElementById('acc').innerHTML = a.groups.map(g => `
    <div class="grp"><span class="g">${g.domain ? `<span class="dom">${esc(g.domain)}</span>` : ''}${esc(g.goal)}</span>
      <span class="s">${int(g.fen)} 分 · ${hm(g.minutes)}</span></div>` +
    table([['task'], ['', ''], ['分', 'n'], ['min', 'n']], g.tasks.map(t => `
      <tr class="click" data-task="${esc(t.task)}" data-name="${esc(t.name)}"><td>${esc(t.name)}${t.n > 1 ? ` <span class="mut">×${t.n}</span>` : ''}</td>
      <td>${t.domains.map(x => `<span class="dom">${esc(x)}</span>`).join('')}</td>
      <td class="n" title="${t.fen_source === 'ledger' ? 'from the Neon writes for this task' : 'from [N] in the name'}">${int(t.fen)}${t.fen_source === 'name' ? '<span class="mut">*</span>' : ''}</td>
      <td class="n">${t.minutes ? Math.round(t.minutes) : '<span class="mut">0</span>'}</td></tr>`))
  ).join('') + `<div class="note">+ ${a.habits.count} habit / ritual cards (${int(a.habits.fen)} 分). * = 分 from the [N] in the name: no Neon write carries the task id.</div>`;
  document.querySelectorAll('#acc tr[data-task]').forEach(tr => tr.onclick = () =>
    detail(`task · ${tr.dataset.name}`, {metric: 'points', task: tr.dataset.task, start: W.start, end: W.last}));

  document.getElementById('goals').innerHTML = d.goals.length ? table([['goal'], ['verdict'], ['tasks', 'n'], ['分', 'n']],
    d.goals.map(g => `<tr><td><span class="dom">${esc(g.domain)}</span>${esc(g.text)}</td>
      <td>${g.verdict ? esc(g.verdict) : '<span class="mut">not yet scored</span>'}</td>
      <td class="n">${g.tasks}</td><td class="n">${int(g.fen)}</td></tr>`))
    : '<div class="note">No weekly goals found in the 2g+1g narrative doc for this span.</div>';

  const tmax = Math.max(1, ...d.time.map(r => Math.max(r.minutes, r.prev)));
  document.getElementById('timeH').textContent = `Time · vs ${W.prev_start.slice(5)} – ${W.prev_end.slice(5)}`;
  document.getElementById('time').innerHTML = table([['project'], [''], ['now', 'n'], ['before', 'n'], ['Δ', 'n']],
    d.time.map(r => `<tr class="click" data-p="${esc(r.project)}"><td>${esc(r.project)}</td>
      <td style="width:40%"><span class="bar" style="width:${100 * r.minutes / tmax}%;background:${d.colors[r.project] || '#888'}"></span></td>
      <td class="n">${hm(r.minutes)}</td><td class="n mut">${hm(r.prev)}</td><td class="n">${sgn(r.delta)}</td></tr>`));
  document.querySelectorAll('#time tr[data-p]').forEach(tr => tr.onclick = () =>
    detail(`time · ${tr.dataset.p}`, {metric: 'time', group_by: 'project', key: tr.dataset.p, start: W.start, end: W.last}));

  document.getElementById('bal').innerHTML = d.balances ? table([['balance'], ['moved', 'n']],
    d.balances.map(b => `<tr><td><span class="bar" style="width:8px;background:${b.color || '#888'}"></span> ${esc(b.label)}</td><td class="n">${sgn(b.delta)}</td></tr>`))
    : '<div class="note">unavailable</div>';

  const s = d.slipped || {};
  document.getElementById('slip').innerHTML =
    '<div class="sub">deferred 2+ times</div>' + ((s.deferred || []).length ? table([['task'], ['×', 'n'], ['now due', 'n']],
      s.deferred.map(r => `<tr><td>${esc(r.name)}</td><td class="n">${r.n}</td><td class="n mut">${esc(r.target)}</td></tr>`)) : '<div class="note">none</div>') +
    '<div class="sub">0₦ habits missed</div>' + ((s.habits || []).length ? table([['habit'], ['missed', 'n'], ['分 lost', 'n']],
      s.habits.slice(0, 15).map(r => `<tr><td>${esc(r.habit)}</td><td class="n">${r.missed}/${r.of}</td><td class="n">${int(r.fen)}</td></tr>`)) : `<div class="note">${s.habits_error ? esc(s.habits_error) : 'none'}</div>`) +
    '<div class="sub">goals with no matching task</div>' + ((s.idle_goals || []).length ? table([['goal'], ['verdict']],
      s.idle_goals.map(g => `<tr><td><span class="dom">${esc(g.domain)}</span>${esc(g.text)}</td><td>${esc(g.verdict || '')}</td></tr>`)) : '<div class="note">none</div>');

  const w = d.words || {};
  const links = (title, xs) => xs && xs.length ? `<div class="sub">${title}</div>` +
    xs.map(x => `<p>${x.day ? `<span class="d">${esc(x.day.slice(5))}</span>` : ''}<a href="${obs(x.path)}">${esc(x.title)}</a></p>`).join('') : '';
  document.getElementById('words').innerHTML =
    ((w.zero_s || []).length ? '<div class="sub">0s</div>' + w.zero_s.map(z => `<p><span class="d">${esc(z.day.slice(5))}</span><b>${esc(z.title)}</b>` +
      (z.win ? `<br><span class="mut">win</span> ${esc(z.win)}` : '') + (z.learning ? `<br><span class="mut">learned</span> ${esc(z.learning)}` : '') +
      (z.gratitude ? `<br><span class="mut">grateful</span> ${esc(z.gratitude)}` : '') + '</p>').join('') : '') +
    links('journal', w.journal) + links('meetings', w.meetings) + links('reviews', w.reviews) ||
    '<div class="note">nothing written in this span</div>';

  document.getElementById('ret').innerHTML = table([['label'], ['分', 'n'], ['hours', 'n'], ['分/h', 'n'], ['before', 'n']],
    d.returns.map(r => `<tr class="click" data-l="${esc(r.label)}"><td>${esc(r.label)}</td><td class="n">${int(r.fen)}</td><td class="n">${r.hours || '—'}</td>
      <td class="n">${int(r.rate)}</td><td class="n mut">${int(r.prev_rate)}</td></tr>`)) +
    '<div class="note">Hours are the Toggl projects that feed each 0分 column (i9, m5x2→m5, g245→个, hcmc→媒, hcm→思, hcb, xk87/xk88→xk, s897→社).</div>';
  document.querySelectorAll('#ret tr[data-l]').forEach(tr => tr.onclick = () =>
    detail(`分 · ${tr.dataset.l}`, {metric: 'points', group_by: 'project', key: tr.dataset.l, start: W.start, end: W.last}));
  document.getElementById('notes').textContent = (d.notes || []).join(' ');
}

function closeDetail() { document.getElementById('detail').style.display = 'none'; }
function detail(title, params) {
  const box = document.getElementById('detail');
  box.style.display = 'block';
  document.getElementById('detailH').textContent = title;
  document.getElementById('detailBody').innerHTML = '<div class="note">…</div>';
  cachedJSON('/api/slice/detail?' + new URLSearchParams(params)).then(r => {
    document.getElementById('detailH').textContent = `${title} · ${r.n} events${r.unit ? ` · ${Math.round(r.total)} ${r.unit}` : ''}`;
    document.getElementById('detailBody').innerHTML = renderDetail(r.rows);
  }).catch(e => { document.getElementById('detailBody').innerHTML = `<div class="note">${esc(e.message)}</div>`; });
}
function renderDetail(rows) {
  return rows.length ? table([['when'], ['kind'], ['task / entry'], ['via'], ['surface'], ['value', 'n']], rows.map(r => `<tr>
    <td class="mut">${esc((r.ts || r.day).replace('T', ' ').slice(5, 16))}</td><td class="mut">${esc(r.kind)}</td>
    <td>${esc(r.name || (r.cause ? 'formula credit' : '—'))}</td><td>${esc(r.via || '')}</td><td>${esc(r.surface || '')}</td>
    <td class="n">${r.value == null ? '' : Math.round(r.value * 10) / 10}</td></tr>`)) : '<div class="note">no events</div>';
}
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDetail(); });
go();
</script>
"""


def page(shared_style: str, shared_js_head: str) -> str:
    return ("<!DOCTYPE html>\n<html>\n<head>\n<title>jm review</title>\n" + shared_style + _STYLE
            + "</head>\n<body>\n" + _BODY.replace("%JS_HEAD%", shared_js_head) + "</body>\n</html>\n")
