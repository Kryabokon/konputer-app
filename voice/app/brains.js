// Brains (v497): who answers in a project, drawn as sockets on a board. A chip is one this computer has: lit answers, dim is ready.
// One empty socket at the end adds another. Tap a chip: it answers from now on. Hold it: its model and effort. Below, half size, the one that takes quick chat (v498). Used by the panel of a
// held project and by [[mod:brains]] in a reply (the first opening).
function brainChip(name, lit) {                             // the maker's first letter on the die, never a logo
  const pins = [7, 12, 17].map(x => `M${x} 1v3M${x} 20v3M1 ${x}h3M20 ${x}h3`).join('');
  return `<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6"><path d="${pins}"/><rect x="4" y="4" width="16" height="16"${lit ? ' fill="currentColor"' : ''}/>`
    + `<text x="12" y="16" text-anchor="middle" stroke="none" fill="${lit ? 'var(--bg)' : 'currentColor'}">${name[0]}</text></svg>`;
}
const MODEL_STOPS = ['default', 'haiku', 'sonnet', 'opus', 'fable'];   // lightest to strongest; one not named here goes last
const BRAIN_HOLE = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6" stroke-dasharray="2 2.6"><rect x="3" y="3" width="18" height="18"/></svg>';
function brainsDraw(host, project, fit = () => {}) {
  const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls; if (text != null) e.textContent = text; return e; };
  const root = el('div', 'brains'), row = el('div', 'brain-row'), say = el('p', 'set-say'), more = el('div', 'brain-more'), small = el('div', 'brain-small'); root.append(row, say, more, small); host.append(root);
  const head = Object.assign({ 'Content-Type': 'application/json' }, project ? { 'X-Voice-Project': encodeURIComponent(project) } : {});
  const ask = (path, body) => fetch(path, { method: body ? 'POST' : 'GET', cache: 'no-store', headers: { ...head, 'X-Voice-Token': token }, body: body && JSON.stringify(body) })
    .then(async r => ({ ok: r.ok, j: await r.json().catch(() => ({})) })).catch(() => ({ ok: false, j: {} }));
  let d = null, open = '';
  const tell = t => { say.textContent = t || (d.router === 'dictate' ? 'Dictation is on: your words only go in the log. Tap a chip to end it.'
    : d.have.length ? 'Tap a chip to switch, the new one reads the chat first. Hold one for its model.' : 'Add a brain first. Tap the socket.'); fit(); };
  const took = async (path, body) => {                      // send it, then draw what is true now
    const r = await ask(path, body); if (!r.ok) { tell(r.j.error || 'Konputer could not change that.'); return; }
    await load(); if (typeof refreshStatus === 'function') refreshStatus();
  };
  const load = async () => { const r = await ask('/api/brains'); if (r.ok) { d = r.j; paint(); } else { say.textContent = 'Konputer did not answer.'; fit(); } };
  const dial = (box, name, names, now, pick) => {
    const p = el('div', 'prow'), i = el('input', ''); i.type = 'range'; i.min = 0; i.step = 1; i.setAttribute('aria-label', name);
    p.append(el('label', '', name), i, el('span', 'pval mono')); box.append(p); stopDial(i, names, now, pick);
  };
  const seg = (box, items, now, pick) => {
    const s = el('div', 'seg wrap'); for (const [id, label, full] of items) { const b = el('button', id === now ? 'on' : '', label); b.type = 'button'; b.title = full || label; b.onclick = () => { if (id !== now) { buzz('tick'); pick(id); } }; s.append(b); } box.append(s);
  };
  function details() {
    more.textContent = ''; if (!open) return;
    if (open === '+') {
      for (const a of d.add) {
        const b = el('div', 'brain-add'); b.append(el('b', '', a.name), el('p', 'set-say', a.how)); if (a.line) { const c = cmdEl(a.line, true); c.prepend(a.line); b.append(c); } more.append(b);
      }
      return;
    }
    const slots = d.slots[open] || [];
    if (open === 'claude') {
      const box = el('div', 'persona'), at = m => { const k = MODEL_STOPS.indexOf(m.name); return k < 0 ? 99 : k; }, ms = [...d.claude].sort((a, b) => at(a) - at(b)), on = ms.find(m => m.active);
      dial(box, 'Model', ms.map(m => m.name), on ? on.name : '', name => took('/api/model', { name })); dial(box, 'Effort', EFFORTS, d.effort, level => took('/api/effort', { level }));
      more.append(box);
      if (project === currentProject && lastModelId) more.append(el('p', 'set-say', 'Last reply by ' + lastModelId));
    } else if (slots.length) {
      seg(more, slots.map(m => [m.id, m.short || m.id, m.full]), (slots.find(m => m.on) || {}).id, name => took('/api/local-model', { name }));
      const on = slots.find(m => m.on); if (on && on.about) more.append(el('p', 'set-say', on.about));
    } else if (open === 'opencode') more.append(el('p', 'set-say', 'It uses the model you picked in OpenCode itself.'));
  }
  function helper() {                                       // the half-size socket: quick chat and lookups, beside the main one
    small.textContent = ''; const could = d.have.filter(h => h.id !== d.now); if (!could.length || d.now === 'local' || d.router === 'dictate') return;
    could.sort((a, b) => (b.id === 'local') - (a.id === 'local'));                      // free and private goes first
    const line = el('div', 'brain-row'); small.append(el('div', 'cust-t', 'Quick chat'), line);
    for (const h of could) {
      const on = h.id === d.helper, b = el('button', 'brain half' + (on ? ' lit' : '')); b.type = 'button'; b.innerHTML = brainChip(h.name, on); b.append(el('span', '', h.name));
      b.setAttribute('aria-pressed', String(on)); b.onclick = () => { buzz('tick'); took('/api/brains', { helper: on ? '' : h.id }); }; line.append(b);
    }
    const name = (could.find(h => h.id === d.helper) || {}).name;
    small.append(el('p', 'set-say', name ? name + ' takes short chat and lookups, the big chip does the rest.' : 'Tap one to let it take short chat and lookups.'));
  }
  function paint() {
    row.textContent = '';
    const cell = (id, name, svg, state) => { const b = el('button', 'brain ' + state); b.type = 'button'; b.innerHTML = svg; b.append(el('span', '', name)); b.setAttribute('aria-expanded', String(open === id)); row.append(b); return b; };
    for (const h of d.have) {
      const lit = h.id === d.now && d.router !== 'dictate', b = cell(h.id, h.name, brainChip(h.name, lit), lit ? 'lit' : '');
      b.setAttribute('aria-label', h.name + (lit ? ', answers now' : ', ready')); b.setAttribute('aria-pressed', String(lit));
      const show = () => { buzz('tick'); open = open === h.id ? '' : h.id; paint(); };
      b.dataset.hold = '1'; b._holdDone = show; b._tap = () => { if (lit) show(); else { buzz('tick'); took('/api/brains', { id: h.id }); } };
    }
    if (d.add.length) { const b = cell('+', 'Add', BRAIN_HOLE, 'hole'); b.setAttribute('aria-label', 'add a brain'); b.onclick = () => { buzz('tick'); open = open === '+' ? '' : '+'; paint(); }; }
    details(); helper(); tell();
  }
  load();
}
