// The first opening (session 35, decision 127). One question, then you are in the chat: there is no tutorial.
//   1. the first screen: where konputer lives, and who should answer. Nothing is lit until you pick; a sign-in or key sits under it.
//   2. the two things that do not explain themselves say what they are once, when they first show up: the activity bar with its first
//      real work, the widgets with the first widget. The app says it, so it is the same with any AI.
// "First time" rehearses it in any chat: the same drawing over a pretend server, so nothing is saved and nothing is sent.
'use strict';

const WHAT = {
  bar: ['botBtn', 'That bar on top is the work, as it happens. Every block is one thing done: a full one changed a file, a half one only looked.\n\nTap it to see what each block was, so you never have to guess what the AI did on your computer.'],
  widget: ['', 'Something new sits above the chat: a widget. It is one live number or list from this project, and it keeps itself up to date without asking the AI.\n\nTap it to look inside. Hold it to move it.']
};
let tourOn = false, tourSim = false;             // the first screen has the chat; it is only a rehearsal
const tourKeep = (key, v) => { try { if (v === undefined) return localStorage.getItem(key); if (v) localStorage.setItem(key, v); else localStorage.removeItem(key); } catch (e) {} return null; };
const tourDue = v => tourKeep('comms.tourDue', v);
let whatDue = (tourKeep('comms.whatDue') || '').split(' ').filter(Boolean);      // what this browser has not been told yet; empty on one that knew the app before

function tourBubble(text, cls = 'tour') {
  const el = bubble('comp ' + cls, text); el.dataset.src = 'computer'; el.dataset.model = 'konputer';
  return el;
}
// app.js calls this when the thing is on screen. It stays under the chat until the page is opened again (.what, loadHistory keeps it).
function whatIs(id) {
  if (!whatDue.includes(id) || tourOn) return;
  whatDue = whatDue.filter(x => x !== id); tourKeep('comms.whatDue', whatDue.join(' '));
  tourBubble(WHAT[id][1], 'dim what'); logEnd();
  if (WHAT[id][0]) try { guideTo([WHAT[id][0]], true); } catch (e) {}
}
// a tapped choice in the rehearsal stays on the phone (app.js pickChoose asks here first)
function tourPick() { tourEnd(); }
// spoke: you said something of your own instead, so it gives the chat back at once and your message goes out
function tourEnd(spoke) {
  if (!tourSim) tourDue('');
  tourOn = tourSim = false;
  if (!spoke) try { hush(); } catch (e) {}
  ++guideRun; guideHide(0);
  logEl.querySelectorAll('.tour').forEach(n => n.remove());
  document.body.classList.remove('touring');
  if (!spoke) { histKey = ''; loadHistory(true, 80); }      // spoke: a forced redraw would take the message that is on its way
}

// ---- the first screen
const KEY_PAGE = { gemini: 'https://aistudio.google.com/apikey', groq: 'https://console.groq.com/keys' };
const firstApi = (path, body) => fetch(path, { method: body ? 'POST' : 'GET', cache: 'no-store', headers: { 'Content-Type': 'application/json', 'X-Voice-Token': token }, body: body && JSON.stringify(body) })
  .then(async r => { const j = await r.json().catch(() => ({})); return r.ok ? j : { error: j.error || 'Konputer did not answer.' }; }).catch(() => ({ error: 'Konputer did not answer.' }));
// The pretend server: only Claude is installed, signed out, and whatever you type is right. It reads the real list once, for its words.
function firstSim() {
  const have = new Set(['claude']); let real = null, asked = '';
  return async (path, body) => {
    await new Promise(r => setTimeout(r, 350));
    if (path === '/api/signin') return body.code ? { on: true } : body.do === 'start' ? { url: 'https://claude.ai/' } : { on: false };
    if (body) { if (body.key) have.add(body.id); return { ok: true }; }
    if (!real) { real = await firstApi(path); if (real.error) return real; } else if (asked) have.add(asked);
    return { ...real, folder: '~/konputer', all: real.all.map(b => ({ ...b, have: have.has(b.id) })), look: id => { asked = id; } };
  };
}
function firstDraw(m, fit, api, sim) {
  const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls; if (text != null) e.textContent = text; return e; };
  const root = el('div', 'brains first'), home = el('p', 'first-home'), row = el('div', 'brain-row'), more = el('div', 'brain-more'); root.append(home, row, more); m.append(root);
  const btn = (text, go) => { const b = el('button', '', text); b.type = 'button'; b.onclick = e => { e.stopPropagation(); buzz('tick'); go(); }; return b; };
  const show = (...parts) => { more.replaceChildren(...parts.map(p => typeof p === 'string' ? el('p', 'set-say', p) : p)); fit(); logEnd(); };
  const line = (...parts) => { const r = el('div', 'signin-row'); r.append(...parts); return r; };
  let d = null, open = '', lit = '', turn = 0;
  const chips = () => {
    row.textContent = '';
    for (const b of d.all) {
      const c = el('button', 'brain' + (lit === b.id ? ' lit' : open === b.id ? ' open' : '')); c.type = 'button'; c.innerHTML = brainChip(b.name, lit === b.id); c.append(el('span', '', b.name));
      c.setAttribute('aria-label', b.name + (lit === b.id ? ', answers now' : b.have ? ', on this computer' : ', not set up yet')); c.setAttribute('aria-pressed', String(lit === b.id));
      c.onclick = e => { e.stopPropagation(); buzz('tick'); pick(b); }; row.append(c);
    }
  };
  async function use(b, key) {
    const t = turn; show('One moment\u2026'); const r = await api('/api/brains', { id: b.id, first: true, ...(key ? { key } : {}) }); if (t !== turn) return;
    if (r.error) { show(r.error, line(btn('Try again', () => pick(b)))); return; }
    lit = b.id; b.have = true; chips(); if (!sim) tourDue('');
    const text = b.name + ' answers from now on. You are in konputer, where you steer everything from. ';
    if (sim) show(text + 'That is all: a new person is in the chat now.', line(btn('What comes later', firstLater)));
    else show(text + 'Say or type what you want.');
  }
  async function pick(b) {
    const t = ++turn; open = b.id; lit = ''; chips();
    if (b.id === 'claude' && b.have) {
      show('Looking\u2026'); const s = await api('/api/signin', { do: 'state' }); if (t !== turn) return;
      if (s.on) { use(b); return; }
      const box = el('div', ''); show(box);
      signinDraw(box, () => { fit(); logEnd(); }, { ask: body => api('/api/signin', body), done: () => { if (t === turn) use(b); }, pretend: sim });
    } else if (b.have) use(b);
    else if (KEY_PAGE[b.id]) {
      const box = el('input', ''); box.type = 'text'; box.placeholder = 'paste the key'; box.autocomplete = 'off'; box.autocapitalize = 'off'; box.spellcheck = false; box.setAttribute('aria-label', b.name + ' key');
      const send = () => { const key = box.value.trim(); if (!key) { box.focus(); return; } box.value = ''; use(b, key); };
      box.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); send(); } };
      show(sim ? 'Get a key on this page and paste it here. In this rehearsal any word will do, so keep a real key out of it.' : 'Get a key on this page and paste it here. It stays on your computer.', line(linkEl(KEY_PAGE[b.id])), line(box, btn('Send', send)));
    } else {
      const c = cmdEl(b.line, true); c.prepend(b.line);
      show(b.how, c, line(btn('Look again', async () => {
        if (d.look) d.look(b.id); const n = await api('/api/brains'); if (t !== turn) return;
        const now = !n.error && n.all.find(x => x.id === b.id); if (now && now.have) { d = n; chips(); pick(now); } else show(b.name + ' is not here yet.', c, line(btn('Look again', () => pick(b))));
      })));
    }
  }
  api('/api/brains').then(j => {
    if (j.error || !j.all) { show(j.error || 'Konputer did not answer.'); return; }
    d = j; home.append('konputer lives in ', el('b', '', j.folder)); chips(); show('Tap one. You can change it any time.');
  });
}
function firstStart(sim) {
  if (tourOn) return;
  tourSim = !!sim; tourOn = true;
  if (sim) { logEl.querySelectorAll('.tour').forEach(n => n.remove()); document.body.classList.add('touring'); }      // an empty chat for it; yours comes back at the end
  const el = tourBubble((sim ? 'A rehearsal: this is what a new person sees, and nothing you do here is saved.\n\n' : '')
    + 'This is konputer. You talk or type here, and an AI does the work on your computer. **Who should answer?**' + (sim ? '\n\n- [[pick]] End rehearsal' : ''));
  const m = modAttach(el, 'brains'); firstDraw(m, () => modFit(el), sim ? firstSim() : firstApi, !!sim); logEnd();
}
function firstLater() {                            // the rehearsal shows the two explanations a new person meets on the way
  if (!tourSim || logEl.querySelector('.tour.later')) return;
  tourBubble('**The first time the AI does real work:**\n\n' + WHAT.bar[1], 'tour later');
  tourBubble('**When the first widget shows up:**\n\n' + WHAT.widget[1] + '\n\n- [[pick]] End rehearsal', 'tour later'); logEnd();
}
{
  if (typeof FIRST_OPEN !== 'undefined' && FIRST_OPEN) { tourDue('first'); whatDue = Object.keys(WHAT); tourKeep('comms.whatDue', whatDue.join(' ')); }
  if (tourDue() === 'first' && token && !/[?&]selftest=1/.test(location.search)) setTimeout(async () => {
    const j = await firstApi('/api/brains'); if (j.error) return;                 // next opening asks again
    if (j.chosen) tourDue(''); else if (!inFlight) firstStart(false);         // someone picked here before: another browser of the same person
  }, 900);
}
