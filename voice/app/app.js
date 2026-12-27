// konputer — hold-to-talk client. Capture -> 16 kHz WAV -> POST -> SSE -> speech.
'use strict';

const $ = id => document.getElementById(id);
const logEl = $('log'), statusEl = $('status'), talkBtn = $('talk');
// Elements the newer shell adds; guard every write so an older index.html still runs.
const setText = (id, t) => { const el = $(id); if (el) el.textContent = t == null ? '' : String(t); };

let token = '';
try { token = localStorage.getItem('comms-token') || ''; } catch (e) {}

// Read the query ONCE, up front: the token scrub below rewrites the URL, so anything
// reading location.search afterwards sees an empty string.
const QS = new URLSearchParams(location.search);
const SELFTEST = QS.get('selftest') === '1';
if (SELFTEST) window.__chirps = [];        // every chirp kind, in order — the harness reads it

// One-tap setup: /?t=<token> stores the token, then scrubs it from the URL and history
// so it is never left sitting in the address bar or the back stack.
const urlTok = QS.get('t');
if (urlTok) {
  token = urlTok;
  try { localStorage.setItem('comms-token', token); } catch (e) {}
  history.replaceState({}, '', location.pathname);
}

if (!token) $('tokenbar').classList.add('show');
$('savetok').onclick = () => {
  token = $('token').value.trim();
  try { localStorage.setItem('comms-token', token); } catch (e) {}
  $('tokenbar').classList.remove('show');
  setStatus('token saved');
  refreshStatus(); seedResume();
  // the desk moves the context too (typing at the keyboard): keep the meter honest while open
  setInterval(() => { if (document.visibilityState === 'visible' && !inFlight) refreshStatus(); }, 60000);
};

// The tab's project rides on every request (s30): without it the server answered from its last
// switch, made on any device, and this tab followed it there. This tab's own choice first, then
// the address (/bookshelf), then this device's last one. None: the server's, and the tab keeps it.
function tabProject() {
  try {
    const own = sessionStorage.getItem('comms.project'); if (own) return own;
    const at = decodeURIComponent(location.pathname.replace(/^\/+|\/+$/g, ''));
    if (/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(at)) return at;
    return localStorage.getItem('comms.lastProject') || '';
  } catch (e) { return ''; }
}
function setTabProject(name) {
  if (!name) return;
  try { sessionStorage.setItem('comms.project', name); localStorage.setItem('comms.lastProject', name); } catch (e) {}
}
{
  const plain = window.fetch.bind(window);
  window.fetch = (input, init) => {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    const p = tabProject();
    if (!p || !/^\/api\//.test(url)) return plain(input, init);
    init = Object.assign({}, init || {});
    const h = new Headers(init.headers || (typeof input !== 'string' && input.headers) || {});
    if (!h.has('X-Voice-Project')) h.set('X-Voice-Project', encodeURIComponent(p));
    init.headers = h;
    return plain(input, init);
  };
}

doing('');   // the activity line is empty from first paint, never a stale "read: …"
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});

// The status word becomes a mark: nothing when ready, a red pulse while listening, a spinner
// while working. Only what is unusual (an error, a queue, a pause) still shows as words.
// The text stays in the element (selftests and screen readers read it); CSS hides it.
function setStatus(t) {
  statusEl.textContent = t; statusEl.title = t; statusEl.setAttribute('aria-label', t);
  const s = String(t || '').toLowerCase();
  statusEl.dataset.state = s === 'ready' || s === '' ? 'idle'
    : /listening/.test(s) ? 'listen'
    : /^(sending|thinking|working|answering|switching|waiting for the answer|loading)/.test(s) ? 'busy' : 'note';
}
// The handover trail: you → local (why) → Claude (where it stands), one slim line under your words.
const TRAIL_AT = { claude: 'claude: working', queued: 'claude: queued', answered: 'claude: answered', 'no answer': 'claude: no answer' };
function trailLine(why, at, el) {
  if (!el) { el = document.createElement('div'); el.className = 'trail'; logEl.appendChild(el); }
  el.dataset.at = at; el.textContent = '';
  for (const step of ['you', 'local: ' + (why || 'passed on'), TRAIL_AT[at] || 'claude']) {
    const s = document.createElement('span'); s.textContent = step; el.appendChild(s);
  }
  logEnd();
  return el;
}
// An attached file shows in your message with the composer's own paperclip, not the emoji the
// text carries (the human, session 10). The 📎 stays in the text, so speech and history are untouched.
const CLIP_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 11.5 12.5 20a5.5 5.5 0 0 1-7.8-7.8l8.5-8.5a3.7 3.7 0 0 1 5.2 5.2l-8.5 8.5a1.8 1.8 0 0 1-2.6-2.6l7.8-7.8"/></svg>';
// A message's own words: the activity strip and the ↩ under it are not part of what was said.
const NOT_WORDS = '.pick-end, .turn, .reply-in, .msg-more, .links, .bars, .ctl-tray, .ask-claude, .anim-list, .mod, .mods';
function ownText(el) { let t = ''; for (const n of el.childNodes) if (!(n.nodeType === 1 && n.matches(NOT_WORDS))) t += n.textContent; return t; }
function clipify(el) {
  const t = ownText(el);
  if (t.indexOf('\uD83D\uDCCE') < 0) return el;
  el.dataset.text = t;                           // the words as sent, for lastBubbleIs
  const keep = [...el.querySelectorAll(':scope > .pick-end, :scope > .turn, :scope > .reply-in, :scope > .msg-more, :scope > .mods')];
  const files = [], words = [];
  t.split('\n').forEach(line => { const m = /^\uD83D\uDCCE\s*(.*)$/.exec(line); if (m) files.push(m[1]); else words.push(line); });
  el.textContent = words.join('\n').replace(/^\n+|\n+$/g, '');   // the words stay in the bubble…
  el.append(...keep);
  if (files.length) {                                              // …the files go to a module under it (session 27)
    const m = modAttach(el, 'att'); m.textContent = '';
    for (const f of files) { const a = document.createElement('span'); a.className = 'att'; a.innerHTML = CLIP_SVG; a.append(f); m.append(a); }
    modFit(el);
  }
  return el;
}
// A confirm is said by the button turning to Confirmed, never by a message of yours (session 17).
const isConfirm = t => /^\s*(?:confirm(?:ed)?|make it so)(?:: i confirm\. go ahead with the app change.*)?[\s.!]*$/is.test(t || '');
// ---- who may move the chat (the human, session 31): one owner, set up where the chat follows its last line.
// logEnd: something was drawn, go to the end if you are there. logPin: you did something yourself, go there.
// logAway: you scrolled somewhere to read, so nothing moves it. No code writes the end position by itself.
let logStuck = () => true, logAway = () => false, logPin = () => { logEl.scrollTop = logEl.scrollHeight; };
function logEnd() { if (logStuck()) logEl.scrollTop = logEl.scrollHeight; }
function bubble(cls, text) {
  if (/^you\b/.test(cls) && isConfirm(text)) { const at = logEl.scrollTop, d = bubbleInner(cls, text); d.hidden = true; d.classList.add('quiet-you'); logEl.scrollTop = at; return d; }
  if (/^you\b/.test(cls)) return clipify(bubbleInner(cls, text));
  return bubbleInner(cls, text);
}
function bubbleInner(cls, text) {
  const d = document.createElement('div');
  if (/^comp/.test(cls) && /\n|\*\*|\]\(https?:/.test(String(text || '').trim())) {   // a reply with lines, key words or named links: real structure
    d.className = cls; logEl.appendChild(d);
    const spans = mdBuild(d, text);
    linkify(d); drawAnswer(d); logEnd();
    decorateUi(spans); if (d._guideIds) ctlTray(d);
    return d;
  }
  const g = guideStrip(text);
  d.className = cls; d.textContent = g.text;   // a [[show:…]] marker is never shown…
  if (g.ids.length) {                                          // …but kept, so a tap lights it again
    d._guideIds = g.ids;
    const inl = g.points.filter(q => !q.chain), ch = g.points.filter(q => q.chain).map(q => q.id);
    if (inl.length) d._guidePts = inl;
    if (ch.length) d._guideChain = ch;
  }
  logEl.appendChild(d); linkify(d); drawAnswer(d); logEnd();
  if (d._guidePts) { const segs = segmentize(d); hangGuide(d, segs); decorateUi(segs); }
  if (d._guideIds && cls.indexOf('comp') === 0) ctlTray(d);
  return d;
}
// The bubble's own words, without the chips and bars hung under it.
function bubbleText(el) {
  let t = '';
  for (const n of el.childNodes) if (!(n.nodeType === 1 && n.matches(NOT_WORDS))) t += n.textContent;
  return t;
}

// ---- graphical answers: "label: 42%" lines become small bars under the text ----------
// Two or more lines or clauses of the form `<label>: <n>%`, `<label> — <n>%` or `<label>: N of M`
// get a bar each, filled to the value, in the tube's own colours. The text is left exactly as it
// is (the reader splits it into sentences); the bars are a box appended after it.
const BAR_PCT_RE = /((?:[\p{L}\d][\p{L}\d'’-]* ?){1,4}?)\s*(?::|—|–| -)\s*(\d{1,3}(?:\.\d+)?)\s*%/u;
const BAR_OF_RE  = /^(.{1,48}?)\s*(?::|—|–|\s-)\s*(\d+(?:\.\d+)?)\s*(?:of|\/)\s*(\d+(?:\.\d+)?)\b/i;
const BAR_OF2_RE = /^(\d+(?:\.\d+)?)\s+of\s+(\d+(?:\.\d+)?)\s+(.{1,48}?)[.!]?$/i;
function drawAnswer(el) {
  if (!el || !el.classList || !el.classList.contains('comp')) return;
  const old = el.querySelector(':scope > .bars');
  const rows = [];
  for (let c of bubbleText(el).split(/\n|;|[.!?]\s+|,\s+(?=\S)/)) {
    c = c.replace(/^[\s>*•·-]*(?:\d+[.)]\s+)?/, '').replace(/[*_`]+/g, '').trim();
    if (!c || c.length > 90) continue;
    let m, label, v, max = 100, shown;
    if ((m = BAR_OF_RE.exec(c))) { label = m[1]; v = +m[2]; max = +m[3]; shown = m[2] + '/' + m[3]; }
    else if ((m = BAR_PCT_RE.exec(c))) { label = m[1].trim(); v = +m[2]; shown = m[2] + '%'; }
    else if ((m = BAR_OF2_RE.exec(c))) { label = m[3]; v = +m[1]; max = +m[2]; shown = m[1] + '/' + m[2]; }
    else continue;
    label = label.replace(/[\s:—–-]+$/, '').trim();
    if (!label || !max || !isFinite(v)) continue;
    rows.push({ label, pct: Math.max(0, Math.min(100, v / max * 100)), shown });
  }
  if (rows.length < 2) { if (old) old.remove(); return; }
  const box = old || document.createElement('div');
  box.className = 'bars'; box.textContent = ''; box.setAttribute('aria-hidden', 'true');   // the text already says it
  for (const r of rows.slice(0, 12)) {
    const row = document.createElement('div'); row.className = 'bar-row';
    const k = document.createElement('span'); k.className = 'bar-k'; k.textContent = r.label; k.title = r.label;
    const bar = segBar(); bar.classList.add('bar-track'); segSet(bar, r.pct / 100, false);
    const n = document.createElement('span'); n.className = 'bar-n mono'; n.textContent = r.shown;
    row.append(k, bar, n); box.appendChild(row);
  }
  if (!old) {
    const links = el.querySelector(':scope > .links');
    if (links) el.insertBefore(box, links); else el.appendChild(box);
  }
}
// Links in a reply become tappable chips under it — not rewritten inside the text, which the
// reader splits into sentences. The APK opens them through the phone (window.App.openUrl), so an
// APK link installs and a page opens in the browser; a plain browser opens a new tab.
const URL_RE = /\bhttps?:\/\/[^\s<>"')\]`*\u2026]+[^\s<>"')\].,;:!?`*\u2026]/g;
// the addresses in a text that a browser can open; a cut-off or placeholder one stays words (its tap crashed, s31)
const urlsIn = t => [...t.matchAll(URL_RE)].filter(m => { try { return !!new URL(m[0]).host && t[m.index + m[0].length] !== '\u2026'; } catch (e) { return false; } });
// An address is a tappable button right in the text (rulebook 3). The text underneath stays exactly
// as written, for copy, reply and the reader; only the look is the short button (CSS, data-label).
function linkEl(u, named) {                          // named: the reply's own words are the link
  const a = document.createElement('a'); a.href = u; a.className = named ? 'link-named' : 'link-chip';
  let short = u;
  try { const x = new URL(u); short = x.host.replace(/^www\./, '') + x.pathname.replace(/\/$/, ''); } catch (e) {}
  a.dataset.label = '\u21F1 ' + (short.length > 26 ? short.slice(0, 25) + '\u2026' : short).toUpperCase();
  a.setAttribute('aria-label', 'open ' + u);
  const go = () => { if (window.App && App.openUrl) App.openUrl(u); else window.open(u, '_blank', 'noopener'); };
  a.onclick = e => { e.preventDefault(); e.stopPropagation(); go(); };
  a.dataset.hold = '1'; a._tap = go;                 // a tap opens it, a hold copies the whole address
  a._holdDone = () => { copyText(u); setStatus('link copied'); a.classList.add('copied'); setTimeout(() => a.classList.remove('copied'), 1200); };
  return a;
}
// A command stays whole, address and all, and its text can be selected like any other. On a line of its own it sits in a
// box with a copy button; inside a sentence it keeps its place. A plain click on either copies it exactly (v485).
const CMD_ICON = p => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">' + p + '</svg>';
function cmdEl(t, box) {
  const s = document.createElement('span'); s.className = box ? 'cmd box' : 'cmd'; s.title = 'copy';
  let b = null;
  const copy = () => {
    copyText(t); setStatus('copied'); s.classList.add('copied');
    if (b) b.innerHTML = CMD_ICON('<path d="M4 12.5l5 5L20 6.5"/>');
    setTimeout(() => { s.classList.remove('copied'); if (b) b.innerHTML = CMD_ICON(SEL_ICON.copy); }, 1500);
  };
  if (box) {
    b = document.createElement('button'); b.type = 'button'; b.className = 'cmd-copy'; b.setAttribute('aria-label', 'copy the command');
    b.innerHTML = CMD_ICON(SEL_ICON.copy); b.onclick = e => { e.stopPropagation(); copy(); }; s.append(b);
  }
  s.onclick = e => {
    if (s.closest('li.pick')) return;                // a choice is chosen, not copied
    e.stopPropagation();
    const sel = getSelection(); if (sel && !sel.isCollapsed) return;      // you are selecting it by hand
    copy();
  };
  return s;
}
// "**key words**" and "[words](address)" in a reply: the marks go, what they meant stays as runs
// {a, b, key | url} over the plain text, so the reader, copy and the word marks see only the words.
// to(n) turns a place in the marked text into its place in the plain one. comms.py plain() mirrors it.
const RICH_RE = /\*\*(?=\S)([^\n]*?\S)\*\*(?!\*)|\[([^\]\n[]+)\]\((https?:\/\/[^\s()]+(?:\([^\s()]*\)[^\s()]*)*)\)|(?:^|(?<=\s))\*\*(?=[^\s*])|(?<=[^\s*])\*\*(?=[\s.,:;!?]|$)|`([^`\n]*(?:\S\s+\S|:\/\/)[^`\n]*)`/g;
const isCmd = t => /\S\s+\S|:\/\//.test(t);        // a command: more than one word, or an address in it (speakable.py commands)
function richStrip(src) {
  if (!src.includes('**') && !src.includes('](http') && !src.includes('`')) return { text: src, runs: [], to: n => n };
  let out = ''; const runs = [], map = [];
  const copy = (s, at) => { for (let k = 0; k < s.length; k++) map[at + k] = out.length + k; out += s; };
  const skip = (from, to) => { for (let k = from; k < to; k++) map[k] = out.length; };
  const walk = (s, base) => {
    let at = 0;
    for (const m of s.matchAll(RICH_RE)) {
      if (m[4] != null) {                            // copied as it is: nothing inside a command is a mark
        const e = m.index + m[0].length; copy(s.slice(at, m.index), base + at); at = e;
        const a = out.length; skip(base + m.index, base + m.index + 1); copy(m[4], base + m.index + 1); skip(base + e - 1, base + e);
        runs.push({ a, b: out.length, cmd: true }); continue;
      }
      const key = m[1] != null, inner = key ? m[1] : m[2], from = m.index + (key ? 2 : 1), end = m.index + m[0].length;
      copy(s.slice(at, m.index), base + at); at = end;
      if (inner == null) { skip(base + m.index, base + end); continue; }   // half a mark, cut by the sentence split
      const a = out.length;
      skip(base + m.index, base + from); walk(inner, base + from); skip(base + from + inner.length, base + end);
      runs.push(key ? { a, b: out.length, key } : { a, b: out.length, url: m[3] });
    }
    copy(s.slice(at), base + at);
  };
  walk(src, 0); map[src.length] = out.length;
  return { text: out, runs, to: n => map[Math.max(0, Math.min(src.length, n))] };
}
// the runs that fall in [start, end) of the text, hung on its sentence and drawn
function richTo(sp, runs, start = 0, end = Infinity) {
  const mine = runs.filter(r => r.a < end && r.b > start).map(r => ({ ...r, a: Math.max(r.a, start) - start, b: Math.min(r.b, end) - start }));
  if (mine.length) { sp._rich = mine; paintRS(sp); }
}
function linkify(el) {
  if (!el || !el.classList.contains('comp')) return;
  el.querySelectorAll('.rs').forEach(sp => { if (!sp.querySelector('mark') && !sp.querySelector('.link-chip') && urlsIn(spText(sp)).length) paintRS(sp); });
  const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), plain = [];   // text not yet cut into sentences
  for (let n = w.nextNode(); n; n = w.nextNode()) if (!n.parentElement.closest('.rs, a, button, .ctl-tray, .bars') && urlsIn(n.data).length) plain.push(n);
  for (const n of plain) {
    const t = n.data, bits = []; let at = 0;
    for (const m of urlsIn(t)) {
      const a = linkEl(m[0]); a.textContent = m[0];
      bits.push(t.slice(at, m.index), a); at = m.index + m[0].length;
    }
    n.replaceWith(...bits, t.slice(at));
  }
}
// ---- show me where: [[show:<id>]] / [[show:<a>><b>]] in a reply lights up the real control ----
// The marker is taken out of the text before it is shown, spoken, linkified or charted; the ids
// it named are walked after the reply is complete. ui-map.json (the inventory) says which panel
// each control lives in, so a closed panel is opened first with the app's own opener.
const GUIDE_RE = /\[\[(?:show:|(?=file:))([^\]\n]*)\]\]/g;   // [[file:path]] rides the same way: id 'file:path'
const GUIDE_CUT_RE = /\s*\[\[(?:s(?:h(?:o(?:w(?::[^\]\n]*)?)?)?)?)?\]?$/;   // a marker cut off at the end
// `points` says where each marker sat in the returned text ({id, at}), so a marker written
// right after the words that name a control can light it up as the voice reaches those words.
function guideStrip(text) {
  const ids = [], points = [];
  let t = String(text == null ? '' : text);
  if (t.indexOf('[[') < 0) return { text: t, ids, points };
  let out = '', last = 0, m;
  GUIDE_RE.lastIndex = 0;
  while ((m = GUIDE_RE.exec(t))) {
    out += t.slice(last, m.index); last = GUIDE_RE.lastIndex;
    const parts = m[1].split('>').map(x => x.trim()).filter(Boolean);
    for (const raw of parts) {
      const v = guideId(raw);
      if (ids.indexOf(v) < 0) ids.push(v);
      // chain: an a>b>c walk is stepped on a timer, never fired all at one spot
      points.push({ id: v, at: out.length, chain: parts.length > 1 });
    }
  }
  out = (out + t.slice(last)).replace(GUIDE_CUT_RE, '');
  // the same tidy-up on the text before a marker says where it ends up: right after the word before it (session 35)
  const tidy = x => x.replace(/[ \t]{2,}/g, ' ').replace(/[ \t]+([.,;:!?])/g, '$1').trim(), clean = tidy(out);
  for (const q of points) q.at = Math.min(tidy(out.slice(0, q.at)).length, clean.length);
  return { text: clean, ids, points };
}
let uiMap = null, uiMapP = null, uiNames = {};
// Session 19: models no longer get the id list. They write the control's plain name
// ([[show:take back dial]]) and the app finds it by name or alias; an id still works.
const uiKey = s => String(s).toLowerCase().replace(/\(.*?\)/g, ' ').replace(/[^a-z0-9 ]+/g, ' ').replace(/^\s*(?:the|a|an)\s+/, '').replace(/\s+/g, ' ').trim();
const uiBare = k => k.replace(/\s+(?:button|switch|dial|icon|box|key)$/, '');
// A download is a plain link: the browser saves an attachment itself, the APK hands it to Android.
// a file in the chat or the file window: a tap opens it in the reader (text, .md or a picture), a hold
// saves it (the human, s29: "tap to open, hold to download")
const IMG_RE = /\.(png|jpe?g|gif|webp|bmp)$/i;   // not svg: the server keeps those a download
// a page navigation to the attachment, not a scripted click: the phone's WebView ignored the click, and
// only a real load reaches its download listener (s29). An attachment never leaves the page.
// The phone's shell answers how it ended (onDownloadDone / onDownloadFail). The sign sits on the held
// link or tile itself, no chat line: a line made the chat jump (the human, s29). Saving: it dims;
// saved: a check mark; failed: a cross.
let fileSaving = [];
function fileMark(el, state) {
  if (!el) return;
  el.classList.remove('saving', 'saved', 'unsaved');
  if (state) { el.classList.add(state); if (state !== 'saving') setTimeout(() => el.classList.remove(state), 2500); }
}
function fileSave(path, el) {
  clog('file save ' + path);
  const s = { el }; fileSaving.push(s); fileMark(el, 'saving');
  s.t = setTimeout(() => { fileMark(el, ''); fileSaving = fileSaving.filter(x => x !== s); }, 20000);   // an old shell never answers
  location.assign(downloadLink(path, '', '').getAttribute('href'));
}
window.onDownloadDone = () => { const s = fileSaving.shift(); if (s) { clearTimeout(s.t); fileMark(s.el, 'saved'); } };
function fileHold(el, path, open) { el.dataset.hold = '1'; el._tap = open; el._holdDone = () => fileSave(path, el); }
function fileChip(path) {
  const a = downloadLink(path, (IMG_RE.test(path) ? '\u25A3 ' : '\u2913 ') + path.split('/').pop(), 'ctl dl');
  fileHold(a, path, () => fileBrowser('', '', { openFile: path }));
  return a;
}
function downloadLink(path, label, cls) {
  const a = document.createElement('a'); a.className = cls;
  let tp = ''; try { tp = sessionStorage.getItem('comms.project') || ''; } catch (e) {}
  a.href = '/api/download?path=' + encodeURIComponent(path) + (token ? '&t=' + encodeURIComponent(token) : '') + (tp ? '&p=' + encodeURIComponent(tp) : '');   // the tab's project (s29)
  a.setAttribute('download', path.split('/').pop());
  a.textContent = label; a.title = 'download ' + path; a.setAttribute('aria-label', a.title);
  a.onclick = e => e.stopPropagation();
  return a;
}
// a slider's cells, lit up to its value (session 32)
function dialLit(el) { el.style.setProperty('--fill', (el.value - el.min) / (el.max - el.min) * 100 + '%'); }
function guideId(v) {
  if (v.startsWith('file:') || !uiMap || uiMap[v]) return v;
  const k = uiKey(v);
  return uiNames[k] || uiNames[uiBare(k)] || v;
}
function loadUiMap() {
  if (uiMap) return Promise.resolve(uiMap);
  if (!uiMapP) uiMapP = fetch('/ui-map.json').then(r => r.ok ? r.json() : { elements: [] }).then(j => {
    const m = {}, n = {};
    for (const e of (j && j.elements) || []) if (e && e.id) {
      m[e.id] = e;
      for (const w of [e.name, ...(e.aliases || [])]) if (w) { const k = uiKey(w); if (k && !n[k]) n[k] = e.id; if (k && !n[uiBare(k)]) n[uiBare(k)] = e.id; }
    }
    uiMap = m; uiNames = n; return m;
  }).catch(() => { uiMapP = null; return {}; });
  return uiMapP;
}
loadUiMap();   // early, so a name in the first reply already resolves
// Controls without an id of their own, found where the app draws them.
const GUIDE_DYN = {
  'dyn:project-row': '#pickSessions .pick-proj:not([data-current="1"])',
  'dyn:current-project': '#pickSessions .pick-proj[data-current="1"]',
  'dyn:retire-project': '#pickSessions .pick-proj:not([data-current="1"])',
  'dyn:brains': '#pickSessions .pick-proj[data-current="1"]',
  'dyn:chat-color': '#pickSessions .pick-proj[data-current="1"]',
  'dyn:agent-row': '#agentList .agent-h',
  'dyn:reply-bubble': '#log .comp:not(.dim)',
  'dyn:you-bubble': '#log .you',
  'dyn:ask-claude': '#log .ask-claude',
  'dyn:link-chip': '#log .link-chip, #log .link-named',
  'dyn:reply-btn': '#log .reply-in',
  'dyn:answer-bars': '#log .bars',
  'dyn:trail': '#log .trail',
  'dyn:choice': '#log li.pick',
  'dyn:flow-box': '#log li.box'
};
const GUIDE_LAST = new Set(['dyn:reply-bubble', 'dyn:you-bubble', 'dyn:ask-claude', 'dyn:link-chip', 'dyn:reply-btn', 'dyn:answer-bars', 'dyn:trail', 'dyn:choice', 'dyn:flow-box']);
var guideNoId = false;            // logged once a load: it is asked every few ms
function guideFind(id) {
  if (!id) { if (!guideNoId) { guideNoId = true; clog('guide point with no target'); } return null; }   // a tour or highlight step may carry none (session 26 crash)
  const sel = GUIDE_DYN[id];
  if (!sel) return id.startsWith('dyn:') ? null : $(id);
  const all = document.querySelectorAll(sel);
  return all.length ? all[GUIDE_LAST.has(id) ? all.length - 1 : 0] : null;
}
function guideOpen(panel) {
  try {
    if (panel === 'sheet') { if ($('sheet').hidden) openSheet(); }
    else if (panel === 'projSheet') { if (!projSetOpen) openProjSet(); }
    else if (panel === 'pickerPanel') { if ($('sheet') && !$('sheet').hidden) closeSheet(); if (!pickerOpen) openPicker(); }
    else if (panel === 'agentPanel') { if ($('sheet') && !$('sheet').hidden) closeSheet(); if (!agentOpen) openAgents(); }
    else if (panel === 'tokenbar') $('tokenbar').classList.add('show');
  } catch (e) {}
}
// Anything outside the header sits under the scrim: close the panels before pointing at it.
function guideUncover(el) {                    // true when it had to close something
  if (el && el.closest('header')) return false;
  let shut = false;
  try { if ($('sheet') && !$('sheet').hidden) { closeSheet(); shut = true; } } catch (e) {}
  try { if (pickerOpen) { closePicker(); shut = true; } } catch (e) {}
  try { if (agentOpen) { closeAgents(); shut = true; } } catch (e) {}
  try { if (dropId) { closeDrop(); shut = true; } } catch (e) {}
  try { if (projSetOpen) { closeProjSet(); shut = true; } } catch (e) {}
  return shut;
}
let guideRun = 0, guideTarget = null, guideRaf = 0, guideHideT = null;
function guideBoxEl() {
  let box = $('guideBox');
  if (!box) {
    box = document.createElement('div'); box.id = 'guideBox'; box.setAttribute('aria-hidden', 'true');
    const lab = document.createElement('span'); lab.className = 'guide-label mono'; box.appendChild(lab);
    document.body.appendChild(box);
  }
  return box;
}
function guidePlace() {
  const box = guideBoxEl(), target = guideTarget;
  const r = target && target.isConnected ? target.getBoundingClientRect() : null;
  if (r && (r.width || r.height)) {
    box.classList.remove('lost');
    box.style.left = (r.left - 4) + 'px'; box.style.top = (r.top - 4) + 'px';
    box.style.width = (r.width + 8) + 'px'; box.style.height = (r.height + 8) + 'px';
    box.classList.toggle('label-below', r.top < 34);
  } else box.classList.add('lost');        // hidden right now: the label alone, top centre
  guideRaf = requestAnimationFrame(guidePlace);
}
function guideHide(after) {
  clearTimeout(guideHideT);
  guideHideT = setTimeout(() => {
    const box = $('guideBox'); if (!box) return;
    box.classList.add('fade');
    guideHideT = setTimeout(() => { cancelAnimationFrame(guideRaf); box.hidden = true; box.classList.remove('fade'); guideTarget = null; }, 600);
  }, after || 0);
}
// A highlight points only at what is on screen: it never opens a menu, a sheet or a fold.
// Behind a shut menu it lights the button that opens it, and moves on to the control once the
// person has opened it. A working copy already in the chat is lit instead of its menu.
const GUIDE_DOOR = {
  sheet: ['gear', () => !$('sheet').hidden], projSheet: ['projGear', () => projSetOpen], pickerPanel: ['projBtn', () => pickerOpen],
  agentPanel: ['botBtn', () => agentOpen], sdPop: ['wrapBtn', () => sdPopOpen]
};
let guideSeq = 0;
function guideThen(ready, id, prefix, run, seq) {
  let n = 0;
  const t = setInterval(() => {
    if (run !== guideRun || seq !== guideSeq || ++n > 120) return clearInterval(t);   // 30 s, or moved on
    if (!ready()) return;
    clearInterval(t);
    setTimeout(() => guideStep(id, prefix, run).then(ok => { if (ok && run === guideRun) guideHide(2200); }), 320);
  }, 250);
}
// Light up one control where it can be seen, scroll to it, label it.
async function guideStep(id, prefix, run, inApp) {
  if (id === 'wrapBtn') wrapSuggest(true, 'Claude suggests it');   // pointed at = recommended
  const map = await loadUiMap(), entry = map[id] || {};
  if (run !== guideRun) return false;
  const seq = ++guideSeq;
  let aim = null, shown = id;
  const door = GUIDE_DOOR[entry.opens];
  if (entry.opens === 'tokenbar') guideOpen('tokenbar');          // a bar, not a menu
  if (door && !door[1]()) {
    aim = !inApp && [...document.querySelectorAll('#log .ctl')].reverse().find(r => r.dataset.gid === id) || null;
    if (!aim) { shown = door[0]; guideThen(door[1], id, prefix, run, seq); }
  } else if (!door && guideUncover(guideFind(id))) await new Promise(r => setTimeout(r, 60));
  if (run !== guideRun) return false;
  if (!aim) {
    aim = guideFind(shown);
    const fold = aim && aim.closest('details:not([open])');       // a folded box: point at its title
    if (fold && !aim.closest('summary')) {
      guideThen(() => fold.open, id, prefix, run, seq);
      aim = fold.querySelector('summary');
    }
  }
  const box = guideBoxEl(), lab = box.firstChild;
  guideTarget = aim;
  // scroll only when it is out of sight, and only as far as needed: the highlight follows the
  // human, it does not drag the screen to itself (the human, session 10)
  if (guideTarget && guideTarget.scrollIntoView) {
    const v = guideTarget.getBoundingClientRect();
    const seen = v.bottom > 0 && v.top < innerHeight && v.right > 0 && v.left < innerWidth;
    if (!seen && (v.width || v.height)) { try { guideTarget.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch (e) {} }
  }
  lab.textContent = '';                          // no words on a highlight: they are in the chat already
  // a box coming from hidden appears on the control itself; only a box already showing slides
  // from one control to the next (it used to fly in from the top centre)
  const fresh = box.hidden || box.classList.contains('fade') || box.classList.contains('lost');
  clearTimeout(guideHideT); box.classList.remove('fade');
  if (fresh) box.classList.add('jump');
  box.hidden = false;
  cancelAnimationFrame(guideRaf); guidePlace();
  if (fresh) { void box.offsetWidth; box.classList.remove('jump'); }
  return true;
}
// Spoken walk: the Reader calls this as the voice reaches the words a marker followed. Each
// call replaces the last highlight; the final one stays a moment after the voice stops.
function guideSpoken(id) {
  const run = ++guideRun;
  guideStep(id, '', run).then(ok => { if (ok && run === guideRun) guideHide(2200); });
}
function guideSpokenEnd() { if (guideTarget) guideHide(1200); }
// Timed walk, for a chain written at the end of a reply: it waits for the voice to finish, so
// the highlights never race ahead of what is being said, then steps every 2.5 s or on a tap.
async function guideTo(ids, now, inApp) {
  ids = (ids || []).filter(x => x && !x.startsWith('file:'));
  if (!ids.length) return;
  const run = ++guideRun;
  for (let w = 0; !now && w < 240 && Reader.busy() && run === guideRun; w++) await new Promise(r => setTimeout(r, 250));
  for (let k = 0; k < ids.length && run === guideRun; k++) {
    if (!(await guideStep(ids[k], ids.length > 1 ? (k + 1) + '/' + ids.length + ' · ' : '', run, inApp))) break;
    const last = k === ids.length - 1;
    await new Promise(res => {
      let done = false;
      const fin = () => { if (done) return; done = true; clearTimeout(t); document.removeEventListener('click', tap, true); res(); };
      // a tap advances — after the tap's own action has run, so tapping the highlighted control works
      const tap = () => setTimeout(fin, last ? 0 : 350);
      const t = setTimeout(fin, last ? 2500 : 1800);
      document.addEventListener('click', tap, true);
    });
  }
  if (run !== guideRun) return;
  guideHide(0);
}
// ---- app hooks: a command ("turn off animations") run on the real control, no model ----------
// The server names one action and one control (hooks.py). Locked ones are never pressed here
// either: only a finger ends a session, drops the token or changes the project list.
const HOOK_LOCKED = new Set(['wrapGo', 'wrapClear', 'forgetTok', 'pasteTok', 'projNew', 'dyn:retire-project']);
function appHook(h) {
  if (!h || HOOK_LOCKED.has(h.id)) return false;
  if (h.do === 'show') return true;                       // the reply's own marker lights it
  if (h.do === 'open') { guideOpen(h.id); return true; }
  if (h.do === 'close') {
    if (h.id === 'sheet') closeSheet(); else if (h.id === 'projSheet') closeProjSet(); else if (h.id === 'pickerPanel') closePicker();
    else if (h.id === 'agentPanel') closeAgents(); else return false;
    return true;
  }
  if (h.id === 'chatColor') { setChatColor(chatKey(), h.value); return true; }
  const el = $(h.id); if (!el) return false;
  if (h.id === 'chirpSel') { setChirp(h.value); return true; }          // "chirp drive": the answer's own chirp plays it
  if (el._word && (h.do === 'set' || (h.do === 'switch' && h.id !== 'optTermKbd'))) return el._word(h.value);      // a slider with named stops
  if (h.do === 'press') { el.click(); return true; }
  if (h.do === 'switch' && h.id === 'optTermKbd') { setKbd(h.value); return true; }
  if (h.do === 'switch' && el.matches('input[type=range]')) {               // off is the slider at zero, on is where it was
    if (h.value === 'on' && +el.value > 0) return true;
    el.value = h.value === 'off' ? 0 : h.id === 'volume' ? settings.volumeWas || 1 : settings.noiseVol || .3; el.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
  }
  if (h.do === 'switch') {
    const on = h.id === 'muteBtn' ? el.getAttribute('aria-pressed') !== 'true' : el.getAttribute('aria-checked') === 'true';
    if (on !== (h.value === 'on')) el.click();
    return true;
  }
  if (h.do !== 'set') return false;
  if (el.matches('input[type=range]')) {
    el.value = +el.max <= 1 ? h.value / 100 : h.value;
    for (const ev of ['input', 'change']) el.dispatchEvent(new Event(ev, { bubbles: true }));
    return true;
  }
  const flat = t => String(t || '').toLowerCase().replace(/[^a-z0-9]/g, '');
  const b = [...el.querySelectorAll('button')].find(b => flat(b.dataset.c || b.textContent) === h.value);
  if (b) b.click();
  return !!b;
}
function lastBubbleIs(cls, text) {
  const els = logEl.querySelectorAll('.' + cls);
  const l = els[els.length - 1];
  return !!l && (l.dataset.text || ownText(l)).trim() === String(text || '').trim();
}

// ---- speech out: the reader -------------------------------------------------
// Every spoken line belongs to a message bubble, as a <span class="rs"> (one per sentence).
// The reader speaks a bubble's segments in order, marks the sentence being read and the word
// being said (the engine's word-boundary events: Android onRangeStart via Speech.sayId, a
// browser's onboundary), and always knows where it is — so it can pause and pick up at the
// same word, survive the app being backgrounded, and read any earlier message on a tap.
// Engines: the shell's Speech.sayId; a browser's speechSynthesis; an older shell without
// sayId just speaks (no highlight, no resume). Speech is a convenience layered on the
// transcript: nothing in here may throw into a turn — Android WebView has no speechSynthesis,
// and an unguarded `new SpeechSynthesisUtterance` once froze the app at "working…".
function nativeSpeech() {
  try { return typeof Speech !== 'undefined' && Speech && typeof Speech.speak === 'function'; }
  catch (e) { return false; }
}
function webSpeech() {
  try { return typeof SpeechSynthesisUtterance === 'function' && !!window.speechSynthesis; }
  catch (e) { return false; }
}
// Same length out as in: markdown punctuation becomes spaces, so a word offset the engine
// reports still lands on the text shown in the bubble.
function speakableSameLength(t) {
  // a bare address is a chip under the reply, not something to read out: it is said as
  // "link", padded so the highlight offsets still line up with the text on screen
  return t.replace(/\[([^\]\n]*)\]\(([^)\n]*)\)/g, (m, a, b) => ' ' + a + ' ' + ' '.repeat(b.length + 2))
          .replace(URL_RE, m => 'link' + ' '.repeat(Math.max(0, m.length - 4)))
          .replace(/[`*_#>|~]/g, ' ');
}
// Wrap a bubble's text into sentence spans, once. The spans concatenate to exactly the text.
function segmentize(b) {
  const have = b.querySelectorAll('.rs');   // directly, or inside paragraph / list blocks
  if (have.length) return [...have];
  // the link chips and answer bars hang under the text; they are not part of what is read
  const extras = [...b.querySelectorAll(':scope > .pick-end, :scope > .ask-claude, :scope > .links, :scope > .bars, :scope > .ctl-tray, :scope > .reply-in, :scope > .msg-more, :scope > .mods')];
  extras.forEach(x => x.remove());
  const text = b.textContent;
  b.textContent = '';
  const out = [];
  // an address's dots are not sentence ends: mask it (same length) while splitting, then cut
  // the real text at the same offsets, so a link stays whole inside one sentence
  const masked = text.replace(URL_RE, m => 'u'.repeat(m.length));
  let at = 0;
  for (const mp of masked.match(/[^.!?\n]*[.!?\n]+|[^.!?\n]+$/g) || []) {
    const piece = text.slice(at, at + mp.length); at += mp.length;
    if (!piece.trim()) { b.append(piece); continue; }
    const lead = piece.match(/^\s*/)[0];
    if (lead) b.append(lead);
    const sp = document.createElement('span'); sp.className = 'rs'; sp.textContent = piece.slice(lead.length);
    b.append(sp); out.push(sp);
  }
  b.append(...extras);
  linkify(b);
  return out;
}
function segSpan(text) { const sp = document.createElement('span'); sp.className = 'rs'; sp.textContent = text; return sp; }

// ---- structure: paragraphs, lists and headings, drawn for real -----------------------------
// The server tags the first sentence of each line [[blk:p|li|ol:N|h]] (comms.py BlockSplit); the
// sentence spans stay plain text, so speech and its word marks are untouched — only where a span
// lives changes. A reply from history arrives as raw markdown and is built the same way.
const BLK_RE = /^\[\[blk:(p|li|h|ol:(\d{1,3}))\]\]/;
function blkStrip(text) {
  const m = BLK_RE.exec(text || '');
  return m ? { text: text.slice(m[0].length), tag: m[1].startsWith('ol') ? 'ol' : m[1], n: m[2] ? +m[2] : 0 } : { text, tag: '' };
}
// The last thing written in a reply. The buttons the app hangs under a list (.pick-end) and the reply's own
// corner buttons were not written: the next line still belongs in the list above them.
function blkLast(host) { let l = host.lastElementChild; while (l && l.matches('.pick-end, .reply-in, .msg-more')) l = l.previousElementSibling; return l; }
const replyWords = el => [...el.childNodes].filter(n => !(n.nodeType === 1 && n.matches('.pick-end'))).map(n => n.textContent).join('');   // what was written, to know the reply again
// The element a new block's sentences go into; reuses the open list for consecutive items.
function blkOpen(host, tag, n) {
  const end = blkLast(host), last = end && !end.matches('.links, .bars, .ctl-tray, .ask-claude, .anim-list, .reply-in, .msg-more, .mods') ? end : null;
  if (tag === 'li' || tag === 'ol') {
    const lt = tag === 'li' ? 'UL' : 'OL';
    let list = last && last.tagName === lt ? last : null;
    if (!list) { list = document.createElement(lt); list.className = 'md-list'; if (tag === 'ol' && n > 1) list.start = n; host.appendChild(list); }
    const li = document.createElement('li'); list.appendChild(li); return li;
  }
  const d = document.createElement('div'); d.className = tag === 'h' ? 'md-h' : 'md-p'; host.appendChild(d); return d;
}
// Where the next untagged sentence goes: the last open block, or the bubble itself.
function blkCurrent(host) {
  const last = blkLast(host);
  if (!last || last.matches('.links, .bars, .ctl-tray, .rs, .ask-claude, .anim-list, .reply-in, .msg-more, .mods')) return host;
  if (last.matches('.md-list')) return last.lastElementChild || host;
  return last;
}
// Raw markdown (history) -> blocks of sentence spans, markers hung on the spans they follow.
function mdInline(t) {
  const keep = [];                       // addresses sit out: their _ and * are not markdown
  return t.replace(/`([^`\n]+)`/g, (c, x) => isCmd(x) ? '\u0001' + (keep.push(c) - 1) + '\u0001' : c)
    .replace(/\[([^\]\n]*)\]\(([^)\n]*)\)/g, (m, a, u) => /^show:/.test(u) ? m : /^https?:/.test(u) ? '[' + a + '](\u0001' + (keep.push(u) - 1) + '\u0001)' : a)   // a web link stays one (richStrip), any other reads as its words
    .replace(URL_RE, u => '\u0001' + (keep.push(u) - 1) + '\u0001')
    .replace(/__(.+?)__/g, '$1').replace(/\*\*/g, '\u0002').replace(/(^|[^*\w])[*_](?!\s)(.+?)[*_](?=$|[^*\w])/g, '$1$2')
    .replace(/`([^`\n]+)`/g, '$1')
    .replace(/\u0002/g, '**').replace(/\u0001(\d+)\u0001/g, (m, k) => keep[+k]);
}
function mdBuild(d, raw) {
  const spans = [], ids = [], chain = [];
  let code = false;
  for (const line0 of String(raw).split('\n')) {
    if (/^\s*```/.test(line0)) { code = !code; if (code) { const b = blkOpen(d, 'p'); const sp = segSpan('a code block.'); b.append(sp); spans.push(sp); } continue; }
    if (code || !line0.trim() || /^\s*\|/.test(line0) || /^\s*([-*_])\1{2,}\s*$/.test(line0)) continue;
    const mm = MOD_RE.exec(line0); if (mm) { (d._modQ = d._modQ || []).push([mm[1].toLowerCase(), mm[2].trim()]); continue; }
    const px = PX_RE.exec(line0); if (px) { pxRow(d, px[1]); continue; }
    const eg = EDGE_RE.exec(line0); if (eg) { edgeRow(d, eg[1]); continue; }
    const m = /^\s*(?:(\d{1,3})[.)]|([-*•])|(#{1,6}))\s+/.exec(line0);
    const pk = pickStrip(m ? line0.slice(m[0].length) : line0);
    const tag = !m ? (pk.pick ? 'li' : 'p') : m[1] ? 'ol' : m[2] ? 'li' : 'h';   // a bare [[pick]] line is a button too (s30)
    const g = guideStrip(mdInline(pk.text)), rich = richStrip(g.text);
    g.text = rich.text; for (const q of g.points) q.at = rich.to(q.at);
    if (!g.text) { for (const q of g.points) if (q.chain) chain.push(q.id); g.ids.forEach(x => ids.includes(x) || ids.push(x)); continue; }
    g.ids.forEach(x => ids.includes(x) || ids.push(x));
    const blk = blkOpen(d, tag, m && m[1] ? +m[1] : 0);
    if (pk.pick) pickItem(blk, pk.multi);
    if (pk.box) boxItem(blk);
    let at = 0;
    // a sentence ends at . ! ? only before a space or the end: never inside an address or "app.js"
    let flat = g.text; for (const r of rich.runs) if (r.cmd) flat = flat.slice(0, r.a) + 'x'.repeat(r.b - r.a) + flat.slice(r.b);   // nor inside a command
    const parts = [...flat.matchAll(/\S[\s\S]*?(?:[.!?]+["')\]]*(?=\s|$)|$)\s*/g)].map(q => g.text.slice(q.index, q.index + q[0].length));
    for (const part of parts.length ? parts : [g.text]) {
      const t = part.trim(); if (!t) { at += part.length; continue; }
      const start = g.text.indexOf(t, at), end = start + t.length;
      const sp = segSpan(t);
      const pts = g.points.filter(q => !q.chain && q.at >= start && q.at <= end + 1);
      if (pts.length) sp._guide = pts.map(q => ({ id: q.id, at: q.at - start }));
      for (const q of g.points) if (q.chain && !chain.includes(q.id)) chain.push(q.id);
      richTo(sp, rich.runs, start, end);
      if (blk.childNodes.length) blk.append(' ');
      blk.append(sp); spans.push(sp); at = end;
    }
  }
  if (ids.length) d._guideIds = ids;
  if (chain.length) d._guideChain = chain;
  return spans;
}

// ---- pixel drawings: lines starting [[px]] are rows of pixels, # lit, + dim, . off -------------
// Consecutive rows make one picture, drawn crisp in the screen colour as an SVG; never spoken.
const PX_RE = /^\s*\[\[px\]\]\s?(.*)$/;
const MOD_RE = /^\s*\[\[mod:([a-z]+)\s*([^\]]*)\]\]\s*$/i;   // a module marker (voice/modules.md)
function pxRow(host, row) {
  row = String(row || '').replace(/\s+$/, '').slice(0, 32);
  let pic = host.lastElementChild;
  if (!pic || !pic.classList.contains('px')) {
    pic = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    pic.setAttribute('class', 'px'); pic.setAttribute('shape-rendering', 'crispEdges'); pic.setAttribute('aria-hidden', 'true');
    pic._rows = []; host.appendChild(pic);
  }
  pic._rows.push(row);
  const w = Math.max(1, ...pic._rows.map(r => r.length)), h = pic._rows.length;
  pic.setAttribute('viewBox', `0 0 ${w} ${h}`);
  pic.style.setProperty('--px-w', w);
  let svg = '';
  pic._rows.forEach((r, y) => { for (let x = 0; x < r.length; x++) {
    const c = r[x];
    if (c === '#') svg += `<rect x="${x}" y="${y}" width="1" height="1"/>`;
    else if (c === '+') svg += `<rect x="${x}" y="${y}" width="1" height="1" class="dim"/>`;
  } });
  pic.innerHTML = svg;
  return pic;
}

// ---- diagrams: lines "[[edge]] A > B: label" are connections; consecutive ones make one graph ----
// Laid out in layers, top down: each box sits one row below the lowest box pointing at it; an
// arrow back up (a loop) curves round the right side. Own layout, no library; drawn as SVG.
const EDGE_RE = /^\s*\[\[edge\]\]\s*(.*)$/;
function edgeRow(host, spec) {
  let g = host.lastElementChild;
  if (!g || !g.classList.contains('dg')) {
    g = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    g.setAttribute('class', 'dg'); g.setAttribute('aria-hidden', 'true'); g._edges = []; host.appendChild(g);
  }
  const m = /^(.+?)\s+>\s+(.+?)(?::\s+(.+))?$/.exec(String(spec || '').trim());
  g._edges.push(m ? { a: m[1].trim(), b: m[2].trim(), label: (m[3] || '').trim() } : { a: String(spec || '').trim(), b: '', label: '' });
  edgeDraw(g);
  return g;
}
function edgeDraw(g) {
  const esc = t => String(t).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const names = [], out = {};
  for (const e of g._edges) for (const n of [e.a, e.b]) if (n && !names.includes(n)) { names.push(n); out[n] = []; }
  for (const e of g._edges) if (e.a && e.b) out[e.a].push(e.b);
  // loops: an edge into a node still being walked points back up
  const state = {}, back = new Set(), key = (a, b) => a + '\u0000' + b;
  const walk = n => { state[n] = 1; for (const v of out[n]) { if (state[v] === 1) back.add(key(n, v)); else if (!state[v]) walk(v); } state[n] = 2; };
  names.forEach(n => { if (!state[n]) walk(n); });
  const fwd = g._edges.filter(e => e.a && e.b && e.a !== e.b && !back.has(key(e.a, e.b)));
  // rows, top down, as wide as the reply allows: a box goes in the first row below every box that
  // points at it; a full row pushes the rest one row further down, so the diagram grows long, not
  // small (the human, session 10)
  const FS = 14, CW = 8.4, H = 32, GAPX = 12, GAPY = 46, PAD = 8, MAXW = 280;
  const w = n => Math.min(n.length, 16) * CW + 18;
  const label = n => n.length > 16 ? n.slice(0, 15) + '…' : n;
  const row = {}, rows = [];
  let left = names.slice();
  while (left.length) {
    const r = [], floor = rows.length;
    let cw = 0;
    for (const n of left) {
      if (fwd.some(e => e.b === n && !(e.a in row))) continue;           // a parent is not placed yet
      if (r.length && cw + GAPX + w(n) > MAXW) continue;
      cw += (r.length ? GAPX : 0) + w(n); r.push(n);
    }
    if (!r.length) r.push(left[0]);                                       // never stall
    r.forEach(n => { row[n] = floor; }); rows.push(r);
    left = left.filter(n => !(n in row));
  }
  // each row in the order of the boxes above that point at it, so fewer arrows cross
  const pos = {};
  let width = 0;
  rows.forEach(r => { width = Math.max(width, r.reduce((s, n) => s + w(n), 0) + GAPX * (r.length - 1)); });
  rows.forEach((r, y) => {
    if (y) {
      const c = n => { const ps = fwd.filter(e => e.b === n).map(e => pos[e.a].x + pos[e.a].w / 2); return ps.length ? ps.reduce((a, b) => a + b) / ps.length : 1e9; };
      r.sort((a, b) => c(a) - c(b));
    }
    let x = (width - (r.reduce((s, n) => s + w(n), 0) + GAPX * (r.length - 1))) / 2;
    for (const n of r) { pos[n] = { x, y: PAD + y * (H + GAPY), w: w(n) }; x += w(n) + GAPX; }
  });
  // lanes: arrows that skip a row run down the left side, loops back up the right side
  const skips = fwd.filter(e => row[e.b] - row[e.a] > 1), loops = g._edges.filter(e => e.a && e.b && !fwd.includes(e));
  const LANE = 12, padL = PAD + skips.length * LANE, padR = PAD + loops.length * LANE;
  for (const n of names) pos[n].x += padL;
  const W = padL + width + padR, Hh = PAD * 2 + rows.length * H + (rows.length - 1) * GAPY;
  let paths = '', labs = '';
  const placed = [];
  const putLabel = (text, x, y) => {
    const t = text.length > 18 ? text.slice(0, 17) + '…' : text, tw = t.length * 6.6 + 8, th = 16;
    let lx = Math.max(tw / 2 + 2, Math.min(W - tw / 2 - 2, x)), ly = y;
    const hit = (ax, ay) => placed.some(q => Math.abs(q.x - ax) < (q.w + tw) / 2 + 2 && Math.abs(q.y - ay) < th) ||
      names.some(n => { const P = pos[n]; return ax + tw / 2 > P.x && ax - tw / 2 < P.x + P.w && ay + th / 2 > P.y && ay - th / 2 < P.y + H; });
    for (let k = 0; k < 8 && hit(lx, ly); k++) ly += (k % 2 ? -1 : 1) * (k + 1) * 9;
    placed.push({ x: lx, y: ly, w: tw });
    labs += `<rect class="dg-lb" x="${lx - tw / 2}" y="${ly - th / 2}" width="${tw}" height="${th}"/><text class="dg-lt" x="${lx}" y="${ly + 4}">${esc(t)}</text>`;
  };
  let si = 0, li = 0;
  for (const e of g._edges) {
    if (!e.a || !e.b) continue;
    const A = pos[e.a], B = pos[e.b];
    let d, lx, ly;
    if (!fwd.includes(e)) {                              // a loop: up the right side
      const xr = padL + width + PAD + LANE * li++, y1 = A.y + H / 2, y2 = B.y + H / 2;
      d = `M${A.x + A.w} ${y1} L${xr} ${y1} L${xr} ${y2} L${B.x + B.w} ${y2}`; lx = xr; ly = (y1 + y2) / 2;
    } else if (row[e.b] - row[e.a] > 1) {                // skips a row: down the left side
      const xl = padL - PAD - LANE * si++, y1 = A.y + H / 2, y2 = B.y + H / 2;
      d = `M${A.x} ${y1} L${xl} ${y1} L${xl} ${y2} L${B.x} ${y2}`; lx = xl + 6; ly = y2 - 18;
    } else {                                             // the row below: a curve into the top
      const x1 = A.x + A.w / 2, y1 = A.y + H, x2 = B.x + B.w / 2, y2 = B.y, my = (y1 + y2) / 2;
      d = `M${x1} ${y1} C${x1} ${my} ${x2} ${my} ${x2} ${y2}`; lx = x1 + (x2 - x1) * 0.72; ly = y1 + (y2 - y1) * 0.62;
    }
    paths += `<path class="dg-e" d="${d}" marker-end="url(#dgArrow)"/>`;
    if (e.label) putLabel(e.label, lx, ly);
  }
  let boxes = '';
  for (const n of names) {
    const P = pos[n];
    boxes += `<rect class="dg-n" x="${P.x}" y="${P.y}" width="${P.w}" height="${H}"/><text class="dg-t" x="${P.x + P.w / 2}" y="${P.y + H / 2 + FS * 0.35}">${esc(label(n))}</text>`;
  }
  g.setAttribute('viewBox', `0 0 ${W} ${Hh}`);
  g.style.setProperty('--dg-w', W);
  g.innerHTML = '<defs><marker id="dgArrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 8 4 0 8z"/></marker></defs>'
    + paths + boxes + labs;                              // labels last: never hidden behind a box
}

// ---- choices are buttons: a list line Claude starts with [[pick]] is tapped to answer ----------
// [[box]] on a list line draws it as a box; the boxes of one list are joined by arrows (app.css)
const pickStrip = t => {
  const raw = String(t || ''), unboxed = raw.replace(/\[\[box\]\]\s*/g, ''), out = unboxed.replace(/\[\[pick\+?\]\]\s*/g, '');
  const pick = out !== unboxed, multi = /\[\[pick\+\]\]/.test(unboxed);
  // the button always says Confirm, whatever the model wrote (the human, session 21)
  return { text: pick && /^\s*make it so(?:: i confirm)?[\s.!]*$/i.test(out) ? 'Confirm' : out, pick, multi, box: unboxed !== raw };
};
function boxItem(el) { if (el && el.tagName === 'LI') el.classList.add('box'); }
// [[pick+]]: a choice that is tapped on and off (multi-pick, s29); the message's Confirm sends the lit ones
function pickItem(el, multi) {
  if (!el || el.tagName !== 'LI') return;
  el.classList.add('pick'); el.setAttribute('role', 'button'); el.tabIndex = 0;
  if (multi) { el.classList.add('multi'); el.setAttribute('aria-pressed', 'false'); }
}
// A list you light up can always be answered (the human, session 32). Its writer may forget the button, so the
// app looks: none there, it adds Send, which wakes when something is lit and sends only that. It never says
// Confirm, which also opens the app for changes. The last line takes your own words; what is lit goes with them.
let ownFor = null, multiT = 0;                  // the message your typed words will answer
const multiLit = host => [...host.querySelectorAll('li.multi.sel')].map(x => x.textContent.trim());
// Both lines are there from the list's first line, so nothing pops in at the end; while the reply is still being
// written Send only waits, and a Confirm that arrives takes its place.
function multiSync() {
  const last = [...logEl.querySelectorAll(':scope > .comp:not(.dim):not(.ack)')].pop();
  for (const host of logEl.querySelectorAll(':scope > .comp:not(.tour)')) {
    if (!host.querySelector('li.multi')) continue;
    host._writing = inFlight && host === last;
    if (host._writing) { clearTimeout(multiT); multiT = setTimeout(multiSync, 400); }
    const lists = [...host.querySelectorAll(':scope > .md-list:not(.pick-end)')].filter(l => l.querySelector('li.pick'));
    const has = lists.some(l => l.querySelector('li.pick:not(.multi)')), under = lists[lists.length - 1];
    let end = host.querySelector(':scope > .pick-end');
    const add = (cls, words) => { const li = document.createElement('li'); li.textContent = words; pickItem(li); li.classList.add(cls); return li; };
    if (!end) { end = document.createElement('ul'); end.className = 'md-list pick-end'; end.append(add('own', 'Answer in my own words')); }
    const send = end.querySelector('.send-lit');
    if (has && send) send.remove(); else if (!has && !send) end.prepend(add('send-lit', 'Send'));
    if (under.nextElementSibling !== end) under.after(end);
    multiPaint(host);
  }
}
function multiPaint(host) {
  const b = host.querySelector('.send-lit'), n = host._writing ? 0 : multiLit(host).length;
  if (b) { b.classList.toggle('off', !n); b.setAttribute('aria-disabled', String(!n)); }
  const o = host.querySelector('.own'); if (o) { o.classList.toggle('sel', ownFor === host); o.setAttribute('aria-pressed', String(ownFor === host)); }
}
function multiClose(host) { host.querySelectorAll('li.multi, li.own').forEach(x => x.classList.add('closed')); }
function ownWords(li) {                         // tap: the text box is yours; tap again: never mind
  const host = li.closest('#log > *'), was = ownFor;
  ownFor = was === host ? null : host;
  if (was && was !== host) multiPaint(was);
  multiPaint(host); buzz('tick');
  if (ownFor) $('text').focus(); else $('text').blur();
}
function ownBody(text) {                        // your words as the answer to that message, or null
  const host = ownFor; ownFor = null;
  if (!host || !host.isConnected) return null;
  const li = host.querySelector('.own'), only = multiLit(host), about = pickAbout(li);
  multiPaint(host); li.parentNode.classList.add('answered'); li.classList.add('picked'); multiClose(host);
  return JSON.stringify({ text, pick: true, ...about, ...(only.length ? { only } : {}) });
}
function pickChoose(li, held) {
  const list = li.parentNode;
  if (list.classList.contains('answered')) return;       // one answer per question
  if (li.classList.contains('own')) { const h = li.closest('#log > *'); if (h && !h.querySelector('.md-list.answered li.picked')) ownWords(li); return; }
  if (li.classList.contains('off')) return;              // Send, with nothing lit
  if (li.classList.contains('multi')) {                  // on and off; nothing sent yet
    const host = li.closest('#log > *');
    if (host && host.querySelector('.md-list.answered li.picked')) return;   // its Confirm already went
    li.classList.toggle('sel'); li.setAttribute('aria-pressed', li.classList.contains('sel') ? 'true' : 'false'); buzz('tick'); if (host) multiPaint(host); return;
  }
  if (!held && holdNeeded(li)) { holdHint(li); return; }  // a confirmation is held, not tapped (session 16)
  list.classList.add('answered'); li.classList.add('picked');
  buzz('tick');
  if (li.dataset.act) { sdAct(li.dataset.act); return; }   // a shut down choice runs here
  const text = li.textContent.trim();
  if (li.closest('.tour')) { tourPick(text); return; }   // the rehearsal is answered on the phone
  if (CLEAR_WORDS.test(text)) { quiet(); SpeechOut.prime(); clearDesk(); return; }   // a clear offer runs the clear
  li.dataset.at = new Date().toTimeString().slice(0, 5);   // the record is on the button (session 18)
  const host = li.closest('#log > *');
  const only = host ? multiLit(host) : [];
  if (host) multiClose(host);
  if (ownFor === host) ownFor = null;
  dispatch(JSON.stringify({ text, pick: true, ...pickAbout(li), ...(only.length ? { only } : {}) }), 'application/json', text);
  if (/^(make it so|confirm)\b/i.test(text)) li.textContent = 'Confirmed';   // the button says it went (session 17)
}
// What a tapped choice answers: its message's own words, and whether newer replies came after
// it, so an old Confirm is not taken for the latest offer (session 26).
function pickAbout(li) {
  const host = li.closest('#log > *'); if (!host) return {};
  const c = host.cloneNode(true);
  c.querySelectorAll('li.pick, .mods, button, .reply-in').forEach(n => n.remove());
  const about = c.textContent.replace(/[()]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 600);
  let n = host.nextElementSibling;
  while (n && !n.matches('.comp:not(.dim):not(.ack)')) n = n.nextElementSibling;
  return { about, older: !!n };
}
// A redrawn chat: a question already answered by one of its choices shows which.
function pickMarks() {
  multiSync();                                   // before the match below: a sent Send is found again
  for (const list of logEl.querySelectorAll('.md-list')) {
    const items = [...list.querySelectorAll(':scope > li.pick')]; if (!items.length) continue;
    let next = list.closest('#log > *').nextElementSibling;       // the next thing you said
    while (next && !next.classList.contains('you')) next = next.nextElementSibling;
    const said = next ? (next.dataset.text || next.textContent).trim() : '';
    const hit = next && items.find(li => li.textContent.trim() === said ||
      (isConfirm(said) && /^(confirm|make it so)\b/i.test(li.textContent.trim())));   // "Make it so: I confirm..." answers a Confirm (18)
    if (hit) {
      list.classList.add('answered'); hit.classList.add('picked');
      // a choice is said by its button, never by a message of yours; the button keeps the time (session 18)
      if (next._t) hit.dataset.at = new Date(next._t * 1000).toTimeString().slice(0, 5);
      next.hidden = true; next.classList.add('quiet-you');
      if (/^(make it so|confirm)\b/i.test(hit.textContent.trim())) hit.textContent = 'Confirmed';   // stays so on a redraw
    }   // answered another way (by voice, by typing): stays open, the human may still pick it later (s25)
  }
}
// Once you say or tap anything, every question above it is closed: an old choice can no longer
// be sent by a stray tap or after a reload (session 24: old picks went out again and again).
function closeOpenPicks() {
  return;   // the human, s25: old choices stay open to answer later (scroll up and pick); only an answered question closes
  for (const list of logEl.querySelectorAll('.md-list:not(.answered)'))
    if (list.querySelector(':scope > li.pick') && !list.closest('.tour')) list.classList.add('answered');
}
// ---- hold to press (session 16; widened to every button and narrowed back in session 17): the
// chat's choices and anything that saves, clears, confirms or deletes do not act on a tap. Most buttons want a short hold; the ones that save,
// clear, confirm, answer the desk or delete want a long one. The fill grows left to right, the
// button flickers and tears as it fills, letting go early snaps it back; a tap says HOLD (an icon
// only flickers). Exempt: the keyboard's keys, the talk button (already a hold), form fields.
// Keyboard and code clicks (not trusted, or detail 0) pass untouched.
const HOLD_SHORT = 350, HOLD_LONG = 1500;
const HOLD_WAIT = 250;            // where a tap means something too, the fill starts this late (session 31)
const HOLD_SEL = 'button, [role="button"], li.pick, .ask-opt, [data-hold]';
function holdExempt(el) {
  return !!(el.closest('#termKbd, #talk, #draftWords, #clip, input, select, textarea, label') || el.closest('#attachRow .chip'));   // the paperclip is a tap (the human, session 17)
}
function holdLong(el) {
  if (el.matches('.wp-tok, .ftile, a.dl, .link-chip, .link-named, #muteBtn')) return false;   // widgets, files, the speaker: a short hold (s29)
  if (el.dataset.hold || el.dataset.act || el.dataset.long || el.matches('.danger')) return true;
  return el.matches('li.pick') && /^(make it so|confirm)\b/i.test(el.textContent.trim());
}
// session 17b: controls are taps again; only choices in the chat, the shut down choices, desk
// answers and the two deleting buttons (Remove, Forget) are held
function holdNeeded(el) { return !holdExempt(el) && !el.matches('li.multi, li.own, li.off') && el.matches('li.pick, .ask-opt[data-hold], [data-hold], .danger'); }
function holdHint(el) {
  if (el._hint) return;
  const t = el.matches('li.pick, .ask-opt') ? (el.querySelector(':scope > span') || (el.children.length ? null : el))
    : (el.children.length ? null : el);                                   // anything with an icon or parts only flickers
  el._hint = t ? t.textContent : '1'; if (t) t.textContent = 'HOLD'; buzz('tick');
  el.classList.add('hold-nudge');
  el._unhint = () => { clearTimeout(el._hintT); if (t && el._hint != null) t.textContent = el._hint; el._hint = null; el._unhint = null; el.classList.remove('hold-nudge'); };
  el._hintT = setTimeout(el._unhint, 1200);
}
let holdEl = null, holdRaf = 0, holdAt = 0;
function holdStop() {
  cancelAnimationFrame(holdRaf);
  if (holdEl) { holdEl.classList.remove('holding', 'hot'); holdEl.style.removeProperty('--hold'); }
  holdEl = null;
}
document.addEventListener('pointerdown', e => {
  const el = e.target.closest && e.target.closest(HOLD_SEL);
  if (!el || el.disabled || !holdNeeded(el) || (el.closest('.answered'))) return;
  if (el._unhint) el._unhint();                     // a hold straight after a tap: its own word back first (session 17)
  holdStop(); holdEl = el; holdAt = performance.now(); el.classList.add('holding');
  const wait = el._tap ? HOLD_WAIT : 0, ms = holdLong(el) ? HOLD_LONG : HOLD_SHORT;
  const tick = () => {
    if (holdEl !== el) return;
    const p = Math.max(0, Math.min(1, (performance.now() - holdAt - wait) / ms));
    el.style.setProperty('--hold', p.toFixed(3)); el.classList.toggle('hot', p > .6);
    if (p < 1) { holdRaf = requestAnimationFrame(tick); return; }
    holdStop(); buzz('tick');
    if (el.matches('li.pick')) { el._heldAt = Date.now(); pickChoose(el, true); }
    else if (el._holdDone) { el._heldAt = Date.now(); el._holdDone(); }
    else el._armed = Date.now();                      // the release's own click goes through
  };
  holdRaf = requestAnimationFrame(tick);
}, true);
for (const ev of ['pointerup', 'pointercancel']) document.addEventListener(ev, () => holdStop(), true);
document.addEventListener('pointermove', e => {
  if (!holdEl) return;
  const r = holdEl.getBoundingClientRect();
  if (e.clientX < r.left - 12 || e.clientX > r.right + 12 || e.clientY < r.top - 12 || e.clientY > r.bottom + 12) holdStop();
}, true);
document.addEventListener('contextmenu', e => { if (holdEl) e.preventDefault(); }, true);   // a long press is ours, not the menu's
// ahead of every other click listener (window, capture): a tap that was not a full hold stops here
window.addEventListener('click', e => {
  if (!e.isTrusted || e.detail === 0) return;
  const el = e.target.closest && e.target.closest(HOLD_SEL);
  if (!el || !holdNeeded(el)) return;
  if (el._armed && Date.now() - el._armed < 2000) { el._armed = 0; return; }
  e.preventDefault(); e.stopImmediatePropagation();
  if (!(el._heldAt && Date.now() - el._heldAt < 800)) { if (el._tap) el._tap(); else holdHint(el); }   // _tap: a held control whose tap means something else (model slots, session 19)
}, true);
// first in line, so a tap on a choice answers instead of reading the reply aloud
for (const ev of ['click', 'keydown']) document.addEventListener(ev, e => {
  const li = e.target.closest && e.target.closest('#log li.pick');
  if (!li || (ev === 'keydown' && e.key !== 'Enter' && e.key !== ' ')) return;
  e.preventDefault(); e.stopPropagation(); pickChoose(li);
}, true);

// ---- the words that name a control, marked in the chat ------------------------------------
// A [[show:id]] written right after "the gear" makes "the gear" a dotted, tappable phrase: tap
// it and the control lights up. sp._ui = [{a, b, id}] character runs in the sentence span; the
// reader's painter draws them together with its spoken-word <mark>, so neither erases the other.
const spText = sp => (sp.dataset.t !== undefined ? sp.dataset.t : (sp.dataset.t = sp.textContent));
function uiRuns(sp) {
  const t = spText(sp), out = [];
  for (const q of (sp._guide || [])) {
    if (q.chain || q.id.startsWith('file:')) continue;
    const head = t.slice(0, Math.min(q.at, t.length));
    const e = head.replace(/[\s,.;:!?)\]—–-]+$/, '').length;   // the phrase ends at the last word
    if (!e) continue;
    const low = head.slice(0, e).toLowerCase(), entry = (uiMap && uiMap[q.id]) || {};
    const names = [entry.name, ...(entry.aliases || [])].filter(Boolean)
      .map(n => String(n).toLowerCase().replace(/\s*\(.*?\)\s*/g, ' ').trim()).filter(Boolean)
      .sort((x, y) => y.length - x.length);
    let a = -1;
    for (const n of names) if (low.endsWith(n) && (low.length === n.length || /\W/.test(low[low.length - n.length - 1]))) { a = e - n.length; break; }
    if (a < 0) {                                    // not a listed name: the last word, two if it is short
      const w = low.match(/(\S+\s+)?\S+$/); const last = low.match(/\S+$/);
      a = last && last[0].length > 3 ? e - last[0].length : (w ? e - w[0].length : 0);
    }
    out.push({ a, b: e, id: q.id });
  }
  sp._ui = out.length ? out : null;
}
// Reading follows the highlight (session 17): the word being read is kept on screen. A reply
// whose top is out of view jumps up when its reading starts, then the chat scrolls down with
// it. Scroll the chat yourself and this reading never moves it again, not even once you are back at the
// end: there it would pull you up to the word. The next reply read aloud leads again, if you are at the end.
let readHand = false, readWho = null;
function readFollow(sp) {
  const who = sp.closest('.comp') || sp;
  if (who !== readWho) { readWho = who; readHand = !logStuck(); }
  if (readHand || logAway()) return;
  const m = sp.querySelector('mark'); if (!m || !logEl.contains(m)) return;
  const r = m.getBoundingClientRect(), v = logEl.getBoundingClientRect(), pad = 48;
  if (r.top < v.top + 8) logEl.scrollTop -= (v.top + pad) - r.top;
  else if (r.bottom > v.bottom - 8) logEl.scrollTop += r.bottom - (v.bottom - pad);
}
function paintRS(sp, ma, mb) {                     // ui runs + the spoken word [ma, mb)
  const t = spText(sp), runs = sp._ui || [];
  const hasMark = ma != null;
  if (hasMark) { ma = Math.max(0, Math.min(t.length, ma)); mb = Math.max(ma, Math.min(t.length, mb)); }
  const keys = (sp._rich || []).filter(r => r.key), named = (sp._rich || []).filter(r => r.url).map(r => ({ ...r, named: true }));
  const cmds = (sp._rich || []).filter(r => r.cmd).map(r => ({ ...r }));
  const links = [...cmds, ...named, ...urlsIn(t).map(m => ({ a: m.index, b: m.index + m[0].length, url: m[0] })).filter(l => ![...cmds, ...named].some(n => l.a < n.b && l.b > n.a))];
  if (!runs.length && !hasMark && !links.length && !keys.length) { sp.textContent = t; return; }
  const cuts = new Set([0, t.length]);
  for (const l of [...links, ...keys]) { cuts.add(l.a); cuts.add(l.b); }
  for (const r of runs) { cuts.add(r.a); cuts.add(r.b); }
  if (hasMark) { cuts.add(ma); cuts.add(mb); }
  const xs = [...cuts].filter(x => x >= 0 && x <= t.length).sort((x, y) => x - y);
  sp.textContent = '';
  for (let k = 0; k < xs.length - 1; k++) {
    const a = xs[k], b = xs[k + 1]; if (a === b) continue;
    let node = document.createTextNode(t.slice(a, b));
    if (hasMark && a >= ma && b <= mb && ma !== mb) { const m = document.createElement('mark'); m.append(node); node = m; }
    if (keys.some(q => a >= q.a && b <= q.b)) { const s = document.createElement('b'); s.className = 'key'; s.append(node); node = s; }
    const r = runs.find(r => a >= r.a && b <= r.b);
    if (r) { const u = document.createElement('span'); u.className = 'ui-ref'; u.dataset.gid = r.id; u.append(node); node = u; }
    const l = links.find(l => a >= l.a && b <= l.b);        // an address stays one link, marked or not
    if (l) { if (!l.el) { l.el = l.cmd ? cmdEl(t.slice(l.a, l.b), !t.slice(0, l.a).trim() && /^\s*[.:]?\s*$/.test(t.slice(l.b))) : linkEl(l.url, l.named); sp.append(l.el); } l.el.append(node); } else sp.append(node);
    if (r && b === r.b) { const ico = uiIcon(r.id); if (ico) sp.append(ico); }   // the control itself, right where it is named
  }
}
// An icon button or a switch named in the text sits inline after its name and works: it presses
// the real one. No text inside (an svg, or a switch drawn by CSS), so the reader's character
// offsets are untouched. Dials, choices and lists stay in the tray under the reply.
function uiInlineKind(real) {
  if (!real || !real.matches('button')) return '';
  if (real.getAttribute('role') === 'switch') return 'switch';
  return real.querySelector('svg, img') ? 'icon' : '';
}
function uiIcon(id) {
  const real = guideFind(id), kind = uiInlineKind(real); if (!kind) return null;
  const b = document.createElement('button'); b.type = 'button'; b.dataset.gid = id;
  b.className = 'ui-ico ' + (kind === 'switch' ? 'switch' : 'icon');
  if (kind === 'switch') b.setAttribute('role', 'switch');
  uiIconSync(b, real);
  return b;
}
function uiIconSync(b, real) {
  real = real || guideFind(b.dataset.gid); if (!real) return;
  if (!b.classList.contains('switch')) b.innerHTML = real.innerHTML;
  for (const a of ['aria-checked', 'aria-pressed', 'title', 'aria-label']) {
    if (real.hasAttribute(a)) b.setAttribute(a, real.getAttribute(a)); else b.removeAttribute(a);
  }
  b.classList.toggle('suggest', real.classList.contains('suggest'));
}
// ---- live controls in the chat: every control a reply names, usable right under it ----------
// Not clones that drift: each proxy drives the REAL control (sets its value and fires its own
// event, or clicks it), and every proxy re-reads its real control after any change anywhere,
// so the sheet, the header and the chat always agree. Kinds: range, switch/button, seg, select.
const CTL_SKIP = new Set(['log', 'composer', 'text', 'talk', 'statusline', 'tokenbar', 'activity',
  'caption', 'meter', 'attachRow', 'personaSliders', 'sheet', 'projSheet', 'pickerPanel', 'agentPanel']);
function ctlKind(el) {
  if (!el) return '';
  if (el.matches('input[type=range]')) return 'range';
  if (el.matches('select')) return 'select';
  if (el.matches('.seg')) return el.querySelector('button') ? 'seg' : '';
  if (el.matches('button')) return el.getAttribute('role') === 'switch' ? 'switch' : 'button';
  return '';
}
const DIAL_IDS = ['pHumor', 'pDirectness', 'pWarmth', 'pInitiative', 'pPersistence', 'pDetail', 'pCasual', 'pUpdates', 'pClean'];
const PERSONA_IDS = DIAL_IDS.slice(0, 7);   // the tone dials; updates and clean live where they act
function ctlRow(id) {
  if (id.startsWith('file:')) { const p = id.slice(5).trim(); return p ? fileChip(p) : null; }
  if (CTL_SKIP.has(id) || id.startsWith('dyn:')) return null;
  const real = guideFind(id), kind = ctlKind(real); if (!kind) return null;
  const entry = (uiMap && uiMap[id]) || {};
  const row = document.createElement('div'); row.className = 'ctl'; row.dataset.gid = id; row.dataset.kind = kind;
  const lab = document.createElement('span'); lab.className = 'ctl-lab'; lab.textContent = entry.name || id;
  lab.title = 'show it in the app'; lab.onclick = () => guideTo([id], true, true);
  row.append(lab);
  let ctl;
  if (kind === 'range') {
    ctl = document.createElement('input'); ctl.type = 'range';
    for (const a of ['min', 'max', 'step']) if (real.getAttribute(a) != null) ctl.setAttribute(a, real.getAttribute(a));
    const val = document.createElement('span'); val.className = 'ctl-val mono';
    ctl.oninput = () => { real.value = ctl.value; dialLit(ctl); real.dispatchEvent(new Event('input', { bubbles: true })); };
    ctl.onchange = () => real.dispatchEvent(new Event('change', { bubbles: true }));
    row.append(ctl, val);
  } else if (kind === 'select') {
    ctl = document.createElement('select');
    ctl.onchange = () => { real.value = ctl.value; real.dispatchEvent(new Event('change', { bubbles: true })); };
    row.append(ctl);
  } else if (kind === 'seg') {
    ctl = document.createElement('div'); ctl.className = 'seg wrap'; ctl.dataset.of = real.id;   // the copy keeps the real one's layout
    real.querySelectorAll('button').forEach((rb, k) => {
      const b = document.createElement('button'); b.type = 'button'; b.textContent = rb.textContent;
      b.onclick = () => { const now = real.querySelectorAll('button')[k]; if (now) now.click(); };
      ctl.append(b);
    });
    row.append(ctl);
  } else {
    ctl = document.createElement('button'); ctl.type = 'button';
    ctl.className = real.className.split(/\s+/).filter(c => c === 'switch' || c === 'flip' || c === 'icon' || c === 'btn').join(' ') || 'btn';
    if (kind === 'switch') ctl.setAttribute('role', 'switch');
    ctl.onclick = () => real.click();
    row.append(ctl);
  }
  ctl.classList.add('ctl-in');
  ctlSync(row);
  return row;
}
function ctlSync(row) {
  const real = guideFind(row.dataset.gid), ctl = row.querySelector('.ctl-in'); if (!real || !ctl) return;
  const kind = row.dataset.kind;
  if (kind === 'range') {
    if (document.activeElement !== ctl) ctl.value = real.value;
    dialLit(ctl);
    const shown = real.parentNode && real.parentNode.querySelector('.pval, span[id$="Val"]');
    const v = row.querySelector('.ctl-val'); if (v) v.textContent = shown ? shown.textContent : real.value;
  } else if (kind === 'select') {
    if (ctl.options.length !== real.options.length) ctl.innerHTML = real.innerHTML;
    ctl.value = real.value;
  } else if (kind === 'seg') {
    const rbs = real.querySelectorAll('button');
    ctl.querySelectorAll('button').forEach((b, k) => b.classList.toggle('on', !!(rbs[k] && rbs[k].classList.contains('on'))));
  } else {
    ctl.innerHTML = real.innerHTML || '';
    if (kind === 'button' && !ctl.textContent.trim() && !ctl.querySelector('svg, img')) ctl.textContent = (uiMap && uiMap[row.dataset.gid] || {}).name || 'open';
    for (const a of ['aria-checked', 'aria-pressed', 'title', 'aria-label']) {
      if (real.hasAttribute(a)) ctl.setAttribute(a, real.getAttribute(a)); else ctl.removeAttribute(a);
    }
    ctl.classList.toggle('suggest', real.classList.contains('suggest'));
    ctl.disabled = real.disabled || real.hidden;
  }
}
function ctlSyncAll() { document.querySelectorAll('#log .ctl').forEach(ctlSync); document.querySelectorAll('#log .ui-ico').forEach(b => uiIconSync(b)); }
let ctlSyncT = 0;
for (const ev of ['input', 'change', 'click']) document.addEventListener(ev, () => { clearTimeout(ctlSyncT); ctlSyncT = setTimeout(ctlSyncAll, 60); }, true);
// The tray under a reply: one live row per control it named, built once the reply is whole.
function ctlTray(b) {
  if (!b || !b._guideIds || b.querySelector('.mods > .ctl-tray')) return;
  loadUiMap().then(() => {
    if (b.querySelector('.mods > .ctl-tray')) return;
    const inline = new Set([...b.querySelectorAll('.ui-ico')].map(x => x.dataset.gid));   // already in the text
    const want = [...new Set(b._guideIds.flatMap(id => id === 'personaSliders' ? PERSONA_IDS : [id]))];   // "the dials" = each of them
    const rows = want.filter(id => !inline.has(id)).map(ctlRow).filter(Boolean); if (!rows.length) return;
    const tray = document.createElement('div'); tray.className = 'ctl-tray mod'; tray.dataset.mod = want.every(id => id.startsWith('file:')) ? 'file' : 'dials'; tray.append(...rows);
    modBox(b).append(tray); modFit(b);
    logEnd();
  });
}

// Hang a bubble's in-place markers on its sentence spans (a bubble rebuilt from history).
function hangGuide(b, segs) {
  if (!b._guidePts || segs.some(sp => sp._guide)) return;
  const full = b.textContent; let cur = 0;
  for (const sp of segs) {
    const t = spText(sp), at = full.indexOf(t, cur), start = at < 0 ? cur : at, end = start + t.length;
    const pts = b._guidePts.filter(q => q.at >= start && (q.at < end || sp === segs[segs.length - 1]));
    if (pts.length) sp._guide = pts.map(q => ({ id: q.id, at: q.at - start }));
    cur = end;
  }
}
function decorateUi(spans) {
  loadUiMap().then(() => {
    for (const sp of spans) if (sp._guide) { uiRuns(sp); if (!sp.classList.contains('now')) paintRS(sp); }
  });
}

// ---- the machine's own voices: a sentence at a time from /api/tts, played by the page ------
// No word events come with a WAV, so the marked word is placed by time: the sentence's
// characters are spread over the audio's duration. Close enough to follow along.
const srvVoice = () => (typeof settings !== 'undefined' && String(settings.voice || '').startsWith('srv:')) ? settings.voice.slice(4) : '';
// the voice's effective loudness: 0 while muted, so the reader keeps its pace and its marks
const vol = () => (typeof settings === 'undefined') ? 1 : settings.muted ? 0
  : settings.volume != null ? Math.max(0, Math.min(1, +settings.volume)) : 1;
const SrvTTS = (() => {
  const AHEAD = 4;                                   // sentences made in advance: one was not enough, a long one after a short one was late (v489)
  let q = [], cur = null, gen = 0, onEv = null, tick = null, making = null;
  // one more try half a second later: a sentence was lost now and then to a dropped connection, the
  // server never saw it (s29: 3 in 5 days, once in a burst of 16)
  function fetchWav(item, signal) {
    const once = () => fetch('/api/tts', { method: 'POST', signal, headers: { 'X-Voice-Token': token, 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: item.t, rate: (settings && settings.rate) || 1 }) })
      .then(r => r.ok ? r.blob() : Promise.reject(new Error('tts ' + r.status)));
    return once().catch(e => signal.aborted || /^tts 4/.test(e.message) ? Promise.reject(e) : new Promise(ok => setTimeout(ok, 500)).then(once));
  }
  // one at a time and in order: the computer makes one sentence at a time anyway, and a stop leaves nothing queued there
  function ahead() {
    if (making) return;
    const item = [cur, ...q].slice(0, AHEAD + 1).find(x => x && !x.asked); if (!item) return;
    const mine = making = new AbortController(); item.asked = true;
    fetchWav(item, mine.signal).catch(() => null).then(b => { item.got(b); if (making === mine) { making = null; ahead(); } });
  }
  function wordAt(t, pos) {
    let a = Math.max(0, Math.min(t.length - 1, pos));
    while (a > 0 && /\S/.test(t[a - 1])) a--;
    let b = a; while (b < t.length && /\S/.test(t[b])) b++;
    return [a, b];
  }
  // a sentence may be in two parts: it starts once and ends once, its words counted from its own beginning
  function tell(item, kind, a, b) {
    if (!onEv || (kind === 'start' && item.off) || (kind !== 'start' && kind !== 'range' && !item.last)) return;
    onEv(kind, item.id, kind === 'range' ? item.off + a : a, kind === 'range' ? item.off + b : b);
  }
  function over(item, kind) { cur = null; tell(item, kind); next(); }
  async function next() {
    if (cur || !q.length) return;
    const item = q.shift(), g = gen;
    cur = item; ahead();
    const blob = await item.wav;
    if (g !== gen) return;
    if (!blob) { byPhone(item, g); return; }
    const url = URL.createObjectURL(blob);
    const au = new Audio(url); item.au = au; au.volume = vol();
    au.onplay = () => {
      tell(item, 'start');
      clearInterval(tick); let last = -1;
      tick = setInterval(() => {
        if (!au.duration || g !== gen) return;
        const [a, b] = wordAt(item.t, Math.floor(item.t.length * (au.currentTime / au.duration)));
        if (a !== last) { last = a; tell(item, 'range', a, b); }
      }, 90);
    };
    const end = kind => { clearInterval(tick); URL.revokeObjectURL(url); if (g === gen && cur === item) over(item, kind); };
    au.onended = () => end('done');
    au.onerror = () => end('error');
    au.play().catch(() => end('error'));
  }
  // the computer's voice failed: the phone or the browser reads this one with its own, never silence
  function byPhone(item, g) {
    const end = kind => { if (g === gen && cur === item) over(item, kind); };
    try {
      if (nativeSpeech() && SpeechOut.has('sayId')) { item.phone = true; Speech.sayId(item.t, item.id); return; }
      if (nativeSpeech() || !webSpeech()) { end('error'); return; }
      const u = SpeechOut.configure(new SpeechSynthesisUtterance(item.t)); item.phone = true;
      u.onstart = () => { if (g === gen) tell(item, 'start'); }; u.onend = () => end('done'); u.onerror = () => end('error');
      speechSynthesis.speak(u);
    } catch (e) { end('error'); }
  }
  return {
    say(t, id) {
      // nothing playing: a long first sentence is spoken up to its first comma while the rest is made
      const c = !cur && !q.length && t.length > 60 ? t.slice(12, -20).search(/[,;:]\s/) : -1, cut = c < 0 ? 0 : c + 14;
      for (const [part, off] of cut ? [[t.slice(0, cut), 0], [t.slice(cut), cut]] : [[t, 0]]) {
        const item = { t: part, id, off, last: off + part.length === t.length };
        item.wav = new Promise(ok => { item.got = ok; }); q.push(item);
      }
      next(); ahead();
    },
    stop() {
      gen++; clearInterval(tick); q = []; if (making) { making.abort(); making = null; }
      if (cur && cur.au) { try { cur.au.pause(); } catch (e) {} } if (cur && cur.phone) SpeechOut.stop(); cur = null;
    },
    speaking() { return !!cur || q.length > 0; },
    setVolume(v) { if (cur && cur.au) cur.au.volume = v; },          // the slider moves the sentence playing now
    phone(kind, id, a, b) {                                          // the shell's voice, reading in place of the computer's
      const item = cur; if (!item || !item.phone || item.id !== id) return false;
      if (kind === 'start' || kind === 'range') tell(item, kind, +a || 0, +b || 0); else over(item, kind);
      return true;
    },
    onEvent(cb) { onEv = cb; }
  };
})();

// ---- muted reading: no engine at all ----------------------------------------------
// Muted must be silent on every shell, including one whose TTS ignores a volume, so the
// reader stops using an engine and paces itself: the same start / range / done events,
// timed at about 14 characters a second times the rate — the boxes and the marked word move
// as if it were speaking (the human, #26: "it still read it out loud").
const SilentPace = (() => {
  // queued like a real engine: the reader sends every sentence up front, they are paced in order
  let gen = 0, onEv = null, busy = false, q = [];
  function next(g) {
    if (g !== gen) return;
    const it = q.shift();
    if (!it) { busy = false; return; }
    const { t, id } = it;
    const cps = 14 * ((typeof settings !== 'undefined' && +settings.rate) || 1);
    const words = [...t.matchAll(/\S+/g)];
    onEv && onEv('start', id);
    let i = 0;
    const step = () => {
      if (g !== gen) return;
      if (i >= words.length) { onEv && onEv('done', id); next(g); return; }
      const w = words[i++]; onEv && onEv('range', id, w.index, w.index + w[0].length);
      setTimeout(step, Math.max(120, (w[0].length + 1) / cps * 1000));
    };
    setTimeout(step, 0);
  }
  return {
    say(t, id) { q.push({ t, id }); if (!busy) { busy = true; next(gen); } },
    stop() { gen++; busy = false; q = []; },
    speaking() { return busy; },
    onEvent(cb) { onEv = cb; }
  };
})();
const muted = () => (typeof settings !== 'undefined' && !!settings.muted);

const Reader = (() => {
  // state: idle | holding (the beat after the answer chirp) | playing | paused
  let el = null, segs = [], i = 0, base = 0, wordAt = 0, state = 'idle', gen = 0, sent = 0,
      offs = {}, live = false, holdT = null;
  const tracked = () => muted() || !!srvVoice() || (nativeSpeech() && SpeechOut.has('sayId')) || (!nativeSpeech() && webSpeech());
  const engineSpeaking = () => SilentPace.speaking() || (srvVoice() ? SrvTTS.speaking() : SpeechOut.speaking());
  const textOf = sp => (sp.dataset.t !== undefined ? sp.dataset.t : (sp.dataset.t = sp.textContent));

  function paint(sp, a, b) { textOf(sp); paintRS(sp, a, b); readFollow(sp); }   // the word [a,b), with any control-name runs
  function unmarkAll() {
    if (!el) return;
    el.querySelectorAll('.rs').forEach(sp => { sp.classList.remove('now'); paint(sp, null); });
    el.classList.remove('reading', 'paused');
  }
  function engineStop() {
    SilentPace.stop(); SrvTTS.stop();
    if (nativeSpeech()) { try { Speech.stop(); } catch (e) {} }
    else if (webSpeech()) { try { speechSynthesis.cancel(); } catch (e) {} }
  }
  function send(k, from) {
    const t = speakableSameLength(textOf(segs[k])).slice(from);
    offs[k] = from;
    const id = 'r' + gen + '-' + k;
    if (!t.trim()) { setTimeout(() => ev('done', id), 0); return; }
    speechLog('ask ' + id, t);
    if (muted()) { SilentPace.say(t, id); return; }
    if (srvVoice()) { SrvTTS.say(t, id); return; }
    if (nativeSpeech()) { try { Speech.sayId(t, id); } catch (e) { setTimeout(() => ev('error', id), 0); } return; }
    try {
      const u = SpeechOut.configure(new SpeechSynthesisUtterance(t));
      u.onstart = () => ev('start', id);
      u.onend = () => ev('done', id);
      u.onerror = () => ev('error', id);
      u.onboundary = x => {
        if (x.name && x.name !== 'word') return;
        const len = x.charLength || ((t.slice(x.charIndex).match(/^\S+/) || [''])[0].length);
        ev('range', id, x.charIndex, x.charIndex + len);
      };
      speechSynthesis.speak(u);
    } catch (e) { setTimeout(() => ev('error', id), 0); }
  }
  function pump() { while (state === 'playing' && sent < segs.length) { send(sent, sent === i ? base : 0); sent++; } }
  function setNow(k) {
    if (k !== i) { segs.slice(i, k).forEach(sp => { sp.classList.remove('now'); paint(sp, null); }); i = k; }
    segs[k].classList.add('now'); el.classList.add('reading'); el.classList.remove('paused');
  }
  // [[show:id]] written inside a sentence: light the control as the voice reaches that point
  // (sp._guide, set where the sentence span is made). Once per reading — a replay re-fires.
  function guideAt(sp, upto) {
    const pts = sp && sp._guide; if (!pts) return;
    for (const q of pts) {
      if (q.gen === gen) continue;
      // fire as the voice STARTS the phrase that names the control (its dotted run), not after
      // it — the marker sits behind the words, so waiting for it lit the control a word late
      const r = sp._ui && sp._ui.find(x => x.id === q.id && Math.abs(x.b - q.at) <= 3);
      const when = r ? r.a : q.at;
      if (when < upto || (upto === Infinity)) { q.gen = gen; guideSpoken(q.id); }
    }
  }
  function ev(kind, id, a, b) {
    const m = /^r(\d+)-(\d+)$/.exec(id || '');
    if (!m || +m[1] !== gen || !segs[+m[2]]) return;     // a stale event from before a pause/stop
    const k = +m[2], off = offs[k] || 0;
    if (kind === 'start') { speechLog('start ' + id, textOf(segs[k])); setNow(k); wordAt = off; guideAt(segs[k], off); }
    else if (kind === 'range') { setNow(k); wordAt = off + (+a || 0); paint(segs[k], off + (+a || 0), off + (+b || 0)); guideAt(segs[k], off + (+b || 0)); }
    else {                                              // done | error: on to the next sentence
      guideAt(segs[k], Infinity);
      segs[k].classList.remove('now'); paint(segs[k], null);
      i = k + 1; base = 0; wordAt = 0;
      if (i >= segs.length) finish();
    }
  }
  function finish() {
    state = 'idle';
    guideSpokenEnd();
    if (el) linkify(el);                  // the sentence read last held its link back while it was marked
    if (el) el.classList.remove('reading', 'paused');
    if (!live) releaseWake();
    try { SpeechOut.fireIdle(); } catch (e) {}
  }
  function play() {
    clearTimeout(holdT); holdT = null;
    if (document.visibilityState === 'hidden' || micOpen()) {   // screen off or mic open: nothing starts, a tap reads it later
      state = 'paused'; if (el) el.classList.add('paused'); return;
    }
    gen++; offs = {}; state = 'playing'; sent = i;
    if (i >= segs.length) { state = 'idle'; return; }
    grabWake();
    pump();
  }
  function stop() {                                     // forget everything: a hush, a cancel
    clearTimeout(holdT); holdT = null;
    gen++; engineStop(); unmarkAll();
    state = 'idle'; live = false; segs = []; i = 0; base = 0; wordAt = 0; el = null;
  }
  function pause() {
    if (state === 'holding') { clearTimeout(holdT); holdT = null; state = 'paused'; if (el) el.classList.add('paused'); return true; }
    if (state !== 'playing') return false;
    gen++; engineStop();
    state = 'paused'; base = wordAt;
    if (el) el.classList.add('paused');
    setStatus('paused, tap the message to resume');
    return true;
  }
  function resume() { if (state !== 'paused') return false; play(); return true; }
  function read(b, holdMs, from) {                      // a whole bubble, from the top (or sentence `from`)
    const legacyNative = !muted() && !srvVoice() && nativeSpeech() && !SpeechOut.has('sayId');
    if (legacyNative) { if (micOpen()) return; try { Speech.preview(speakableSameLength(b.textContent)); } catch (e) {} return; }
    if (!tracked()) return;
    stop();
    el = b; const all = segmentize(b);
    hangGuide(b, all);                               // from history: place each marker in its sentence
    segs = all.filter(sp => !sp.closest('.pick'));   // choice buttons are tapped, never read (decision 041)
    if (from && typeof from === 'object') {          // a tapped word: that sentence, from that word
      const k = segs.indexOf(from.sp);
      if (k >= 0) { i = k; base = from.off; }
    } else if (from > 0 && from < segs.length) i = from;
    if (holdMs) { state = 'holding'; holdT = setTimeout(() => { if (state === 'holding') play(); }, holdMs); }
    else play();
  }
  // A live answer: sentences arrive one by one and are spoken as they come.
  function startLive(b, holdMs) {
    stop();
    el = b; live = true;
    if (holdMs) { state = 'holding'; holdT = setTimeout(() => { if (state === 'holding') play(); }, holdMs); }
  }
  function push(sp) {
    if (!tracked()) {                                   // older shell: plain speech, no word events
      if (!micOpen()) { try { SpeechOut.speak(textOf(sp)); } catch (e) {} }
      if (sp._guide) guideTo(sp._guide.map(q => q.id));
      return;
    }
    if (!el || !el.contains(sp)) return;          // in the bubble, or inside one of its blocks
    if (sp.closest('.pick')) return;              // choice buttons are never read (decision 041)
    segs.push(sp);
    if (state === 'playing') pump();
    else if (state === 'idle' && live) play();          // it had caught up with the stream
  }
  function endLive() { live = false; if (state === 'idle') releaseWake(); }
  // at: the word tapped ({sp, off}) or null. Reading: a tap pauses. Paused: a word picks up there.
  function tap(b, at) {
    if (b === el && (state === 'playing' || state === 'holding')) return pause();
    if (b === el && state === 'paused' && !at) return resume();
    read(b, 0, at);
  }
  // Back from the background: the shell cut speech off without telling anyone. Pick it up.
  function recover() {
    if (state === 'playing' && !engineSpeaking()) { base = wordAt; play(); return true; }
    return false;
  }
  // Where the voice is right now: the sentence being spoken when the human cut in.
  function where() { return (el && segs[i]) ? textOf(segs[i]).trim() : ''; }
  // What the mic could have caught of the voice: this sentence and the one before, never a
  // choice line (saying a choice back is a real answer)
  function near() {
    return el ? segs.slice(Math.max(0, i - 1), i + 1).filter(sp => !sp.closest('.pick'))
      .map(sp => textOf(sp).trim()).join(' ') : '';
  }
  return { read, startLive, push, endLive, pause, resume, stop, tap, recover, ev, where, near, at: () => i,
           state: () => state, busy: () => state === 'playing' || state === 'holding', el: () => el };
})();
SpeechOut.onEvent((kind, id, a, b) => { if (!SrvTTS.phone(kind, id, a, b)) Reader.ev(kind, id, a, b); });
SrvTTS.onEvent((kind, id, a, b) => Reader.ev(kind, id, a, b));
SilentPace.onEvent((kind, id, a, b) => Reader.ev(kind, id, a, b));

// The mic is open for a turn: nothing in the app makes a sound until it closes (session 13).
function micOpen() { return !!document.querySelector('#talk.rec'); }

// What was spoken, by which voice, into the turn log (session 26: the car's first sentence, no cause yet).
// 'ask' = handed to the voice, 'start' = it began sounding; the gap between lines is the log's own clock.
function speechLog(what, text) {
  try {
    const v = muted() ? 'muted' : srvVoice() ? 'server:' + srvVoice() : nativeSpeech() ? 'phone:' + (settings.voice || 'default') : 'web';
    const ears = SpeechOut.has('headphones') ? ' headphones=' + (Speech.headphones() ? 1 : 0) : '';
    clog('speech ' + what + ' ' + v + ears + ' "' + String(text || '').slice(0, 50) + '"');
  } catch (e) {}
}
// One-off lines with no message behind them ("the computer is unreachable").
function announce(text) {
  if (!text || !settings.speak || muted() || micOpen() || document.visibilityState === 'hidden') return;
  speechLog('ask aside-line', text);
  if (srvVoice()) { SrvTTS.say(text, 'announce-' + Date.now()); return; }
  try { if (nativeSpeech()) Speech.speak(text); else if (webSpeech()) speechSynthesis.speak(SpeechOut.configure(new SpeechSynthesisUtterance(text))); } catch (e) {}
}
// Said once the reader has finished what it is on; dropped if you silenced the turn.
function announceAfter(text, gen) {
  setTimeout(function go() { if (gen !== shushGen) return; if (Reader.busy()) setTimeout(go, 400); else announce(text); }, 400);
}
// Stop talking, forget what was queued. The server's `hush`, and a cancel.
function hush() { Reader.stop(); releaseWake(); }
// Silence for good: a project switch or a confirmed shut down. Stops the reader and the bare
// engine, and moves the epoch so a turn still streaming says nothing more out loud.
let shushGen = 0, spokenSwitchAt = 0;
function quiet() { shushGen++; hush(); try { SpeechOut.stop(); } catch (e) {} }
// The screen went off or the app left the front: stop talking now, keep the place. It stays
// stopped; a tap on the message picks it up. The shell calls onAppPause as well, since
// stopping only its engine let the next streamed sentence start again.
function screenGone() { Reader.pause(); SrvTTS.stop(); try { SpeechOut.stop(); } catch (e) {} }
// The shell has already cancelled its recorder when it pauses: close the page's side too.
window.onAppPause = () => {
  screenGone();
  if (recording && NATIVE()) {
    previewStop(); autoStop(); recording = false; pressed = false; keepWords();
    talkBtn.classList.remove('rec'); talkBtn.textContent = idleLabel(); setStatus('cancelled'); releaseWake();
  }
};
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') screenGone(); });
// ---- mute: the voice silent in one tap, from the header ------------------------------
// Muted is NOT the volume all the way down (text only): the reader still runs at volume 0, so the sentence boxes
// and the marked word keep moving at speaking pace — it helps reading (the human, #26).
// Toggling mid-answer re-sends from the current word, so the change is heard at once.
const SPEAKER_ON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z"/><path d="M15.5 9a4 4 0 0 1 0 6"/><path d="M18 6.5a7.5 7.5 0 0 1 0 11"/></svg>';
const SPEAKER_OFF = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z"/><path d="M16 9.5l5 5"/><path d="M21 9.5l-5 5"/></svg>';
function paintMute() {
  const b = $('muteBtn'); if (!b) return;
  // the universal speaker / speaker-crossed glyphs, inline so stroke=currentColor follows the
  // skin (and turns --rec red when muted) — an <img> icon cannot see the stylesheet
  b.innerHTML = settings.muted ? SPEAKER_OFF : SPEAKER_ON;
  b.setAttribute('aria-pressed', settings.muted ? 'true' : 'false');
  b.title = settings.muted ? 'Muted, still reading along, tap to hear it' : 'Sound on, tap to mute';
  b.setAttribute('aria-label', b.title);
}
$('muteBtn').onclick = () => {
  saveSettings({ muted: !settings.muted });
  if (Reader.state() === 'playing' && Reader.pause()) Reader.resume();
  paintMute();
};
// Hold the speaker: a volume slider under it (the human, s29). A tap still mutes. The slider is the
// settings one's twin; moving it off zero unmutes. It goes after 4 s untouched or a tap elsewhere.
(() => {
  const b = $('muteBtn'); if (!b) return;
  const tap = b.onclick; b.onclick = null;
  b.dataset.hold = '1'; b._tap = tap;
  let pop = null, t = 0;
  const away = e => { if (pop && !pop.contains(e.target) && !b.contains(e.target)) close(); };
  const close = () => { clearTimeout(t); if (pop) pop.remove(); pop = null; document.removeEventListener('pointerdown', away, true); };
  const idle = () => { clearTimeout(t); t = setTimeout(close, 4000); };
  b._holdDone = () => {
    if (pop) { close(); return; }
    pop = document.createElement('div'); pop.className = 'volpop persona';
    const r = document.createElement('input'); r.type = 'range'; r.min = '0'; r.max = '1'; r.step = '0.05';
    r.value = String(settings.volume != null ? settings.volume : 1); r.setAttribute('aria-label', 'Volume');
    const fill = () => r.style.setProperty('--fill', Math.round(r.value * 100) + '%');
    r.oninput = () => {
      const v = +r.value; fill();
      saveSettings(settings.muted && v > 0 ? { volume: v, muted: false } : { volume: v }); paintMute();
      const sv = $('volume'); if (sv) { sv.value = v; sv.dispatchEvent(new Event('input')); }      // the settings one shows the same
      idle();
    };
    fill(); pop.append(r); document.body.append(pop);
    const br = b.getBoundingClientRect();
    Object.assign(pop.style, { top: Math.round(br.bottom + 6) + 'px' }, br.left < innerWidth / 2 ? { left: Math.round(br.left) + 'px' } : { right: Math.round(innerWidth - br.right) + 'px' });
    setTimeout(() => document.addEventListener('pointerdown', away, true));
    idle();
  };
})();
// "The answer is ready": the second of the turn's two chirps. The reader holds a beat after it.
const ANSWER_HOLD_MS = 200;   // was 450: a beat after the chirp, not a silence
function answerReady() { chirp(1); buzz('ready'); }

// ---- haptics: the turn, felt in the pocket -----------------------------------------
// tick: a turn started working · ready: a double, the answer is here · error: one long buzz.
// The shell's motor (App.vibrate) when it has one, else the browser's navigator.vibrate.
// Muting the tones (settings.chirp) mutes these too: one switch for "leave me alone".
const BUZZ = { tick: [15], ready: [40, 90, 40], error: [320] };
function buzz(kind) {
  const pat = BUZZ[kind]; if (!pat) return;
  if (typeof settings !== 'undefined' && settings.chirp === false) return;
  if (SELFTEST) { (window.__buzz = window.__buzz || []).push(kind); return; }
  try {
    if (window.App && typeof App.vibrate === 'function') {
      let at = 0;
      pat.forEach((ms, i) => {
        if (i % 2 === 0) setTimeout(() => { try { App.vibrate(ms); } catch (e) {} }, at);
        at += ms;
      });
      return;
    }
    if (navigator.vibrate) navigator.vibrate(pat);
  } catch (e) {}
}

// The word under a tap, as {sp: its sentence span, off: where the word starts}, or null (the top).
// The bubble is cut into sentence spans first (once), so the point lands inside one.
function tappedWord(b, x, y) {
  try {
    segmentize(b);
    let node, off;
    if (document.caretRangeFromPoint) { const r = document.caretRangeFromPoint(x, y); if (!r) return null; node = r.startContainer; off = r.startOffset; }
    else if (document.caretPositionFromPoint) { const p = document.caretPositionFromPoint(x, y); if (!p) return null; node = p.offsetNode; off = p.offset; }
    else return null;
    if (!node || node.nodeType !== 3) return null;
    const sp = node.parentElement && node.parentElement.closest('.rs');
    if (!sp || !b.contains(sp) || sp.closest('.pick')) return null;
    const w = document.createTreeWalker(sp, NodeFilter.SHOW_TEXT);   // the word highlight splits it into pieces
    for (let n = w.nextNode(); n && n !== node; n = w.nextNode()) off += n.length;
    const t = sp.dataset.t !== undefined ? sp.dataset.t : sp.textContent;
    off = Math.min(off, t.length);
    while (off > 0 && /\S/.test(t[off - 1])) off--;                  // back to the start of the word
    return { sp, off: off >= t.trimEnd().length ? 0 : off };
  } catch (err) { return null; }
}

// Tap a word to hear the message from there; tap the one being read to pause, a word to pick up.
logEl.addEventListener('click', e => {
  if (e.target.closest('.ctl-tray, .mods')) return;     // a live control: its own handler, never a re-read
  const rp = e.target.closest('.reply-in');
  if (rp) { replyPick(rp.parentNode); return; }   // the corner ↩: reply, never a re-read
  // a button in the animations list; body carries data-anim too (the switch), so stay in the chat
  const anim = e.target.closest('button[data-anim]');
  if (anim) { animPlay(anim.dataset.anim); return; }
  if (e.target.closest('.anim-list')) return;
  const ico = e.target.closest('.ui-ico');
  if (ico) { const real = guideFind(ico.dataset.gid); if (real) real.click(); return; }   // inline: press the real one
  const ref = e.target.closest('.ui-ref');
  if (ref && ref.dataset.gid) { guideTo([ref.dataset.gid], true); return; }   // the named control, not a re-read
  const b = e.target.closest('.comp');
  if (!b || b.parentNode !== logEl) return;
  try { if (String(window.getSelection() || '').length) return; } catch (err) {}   // selecting text, not asking
  primeSpeech(); SpeechOut.prime();
  const fresh = Reader.el() !== b;               // not a pause/resume of the message being read
  Reader.tap(b, tappedWord(b, e.clientX, e.clientY));
  if (!fresh || !b._guideIds) return;
  // spoken: the in-place markers fire with the voice (Reader), a trailing chain after it;
  // silent: walk them all now, on the timer
  const spoken = settings.speak && Reader.busy();
  if (!spoken) guideTo(b._guideIds, true);
  else if (b._guideChain) guideTo(b._guideChain);
  else if (b._guidePts && !b.querySelector('.rs')) guideTo(b._guideIds);
});

// Reply to a message: its corner ↩, or hold it for the menu. The next turn carries it
// (X-Voice-Reply), shown as a chip above the text box until then.
let replyTo = '';
// A message's rendered text, so list items and paragraphs keep their line breaks; chips and trays left out.
function msgText(b) {
  let t = '';
  for (const n of b.childNodes) {
    if (n.nodeType === 3) t += n.textContent;
    else if (n.nodeType === 1 && !n.matches(NOT_WORDS)) t += (n.innerText || n.textContent) + (/^(DIV|P|UL|OL|LI|H\d)$/.test(n.tagName) ? '\n' : '');
  }
  return t.replace(/\n{2,}/g, '\n').trim();
}
function replyPick(b) {
  const t = msgText(b).replace(/\uD83D\uDCCE[^\n]*/g, '').trim();
  if (!t) return;
  replyTo = t; renderAttach();
  try { if (navigator.vibrate) navigator.vibrate(15); } catch (err) {}
}
// Every message carries a small ↩ in its bottom right corner (drawn by CSS, no text, so the
// reader's offsets and bubbleText are untouched). Kept on every bubble as the log changes.
// Every message shows when it was said, top left after its corner tag (the human, session 16): the time today,
// the date before it on another day. A message from history keeps its own time (_t).
function msgTime(b) {
  if (!b._t) b._t = Date.now() / 1000;
  const d = new Date(b._t * 1000), now = new Date();
  const hm = d.toTimeString().slice(0, 5);
  return d.toDateString() === now.toDateString() ? hm : d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) + ' ' + hm;
}
function replyMarks() {
  multiSync();
  for (const b of logEl.querySelectorAll(':scope > .comp:not(.dim):not(.ack):not(.sd-step), :scope > .you:not(.live):not(.outbox)')) {
    if (!b.dataset.time) b.dataset.time = msgTime(b);   // shown top left, after the corner tag (session 16)
    if (!b.querySelector(':scope > .msg-more')) {   // its menu, top right (session 26)
      const m = document.createElement('button'); m.type = 'button'; m.className = 'msg-more';
      m.setAttribute('aria-label', 'message menu'); m.title = 'menu';
      m.onclick = e => { e.stopPropagation(); const r = m.getBoundingClientRect(); msgMenu(b, r.right - 160, r.bottom); };
      b.appendChild(m);
    }
    if (b.querySelector(':scope > .reply-in')) continue;
    const r = document.createElement('button'); r.type = 'button'; r.className = 'reply-in';
    r.setAttribute('aria-label', 'reply to this message'); r.title = 'reply';
    b.appendChild(r);
  }
}
let replyRaf = 0;
new MutationObserver(() => { if (!replyRaf) replyRaf = requestAnimationFrame(() => { replyRaf = 0; replyMarks(); }); })
  .observe(logEl, { childList: true, subtree: true });

// A message's top right button opens a small menu with what you can do with it. No hold (session 26). The text itself is left to the browser, so it can be selected (session 13).
// ---- a menu grows out of what opened it and shrinks back into it (s30). The panel itself
// shows and hides at once, so every hidden check stays true; only a picture of it moves.
// from: the opener element, or a point {x, y}. Reduced motion: no movement at all.
const POP_MS = 160;
const popCalm = () => { try { return matchMedia('(prefers-reduced-motion: reduce)').matches; } catch (e) { return false; } };
function popAt(from) {
  if (!from) return null;
  if (from.getBoundingClientRect) { const o = from.getBoundingClientRect(); return o.width ? { x: o.left + o.width / 2, y: o.top + o.height / 2 } : null; }
  return from;
}
function popFrom(panel, from) {
  if (!panel || popCalm() || !panel.animate) return;
  const p = popAt(from), r = panel.getBoundingClientRect(); if (!p || !r.width) return;
  panel.style.animation = 'none';                      // its own slide would fight the grow
  panel.style.transformOrigin = `${Math.round(p.x - r.left)}px ${Math.round(p.y - r.top)}px`;
  try { panel.animate([{ transform: 'scale(.15)', opacity: 0 }, { transform: 'none', opacity: 1 }], { duration: POP_MS, easing: 'steps(4, end)' }); } catch (e) {}
}
function popInto(panel, from) {
  if (!panel || panel.hidden || popCalm() || !panel.animate) return;
  const p = popAt(from), r = panel.getBoundingClientRect(); if (!p || !r.width) return;
  const c = panel.cloneNode(true);                   // last in the page: its ids never win a lookup
  c.setAttribute('aria-hidden', 'true'); c.inert = true;
  Object.assign(c.style, { position: 'fixed', left: r.left + 'px', top: r.top + 'px', right: 'auto', bottom: 'auto',
    width: r.width + 'px', height: r.height + 'px', maxHeight: 'none', margin: '0', zIndex: '23', pointerEvents: 'none',
    animation: 'none', transformOrigin: `${Math.round(p.x - r.left)}px ${Math.round(p.y - r.top)}px` });
  document.body.appendChild(c); c.scrollTop = panel.scrollTop;
  const gone = () => c.remove();
  try { c.animate([{ transform: 'none', opacity: 1 }, { transform: 'scale(.15)', opacity: 0 }], { duration: POP_MS, easing: 'steps(4, end)', fill: 'forwards' }).onfinish = gone; } catch (e) { gone(); }
  setTimeout(gone, POP_MS + 300);
}
function msgMenuClose() { const m = $('msgMenu'); if (m) { popInto(m, m._from); m.remove(); } }
function copyText(t) {
  const old = () => {
    const a = document.createElement('textarea'); a.value = t; a.style.position = 'fixed'; a.style.opacity = '0';
    document.body.appendChild(a); a.select(); try { document.execCommand('copy'); } catch (e) {} a.remove();
  };
  try { navigator.clipboard.writeText(t).catch(old); } catch (e) { old(); }
}
// The whole chat as one tall picture (session 14): the machine draws it with the app's own look
// and keeps it as an attachment, so it rides along with the next message. The phone gets a copy
// to keep through the share sheet when it has one.
async function captureChat() {
  const a = { name: 'chat.png', busy: true }; attached.push(a); renderAttach();
  try {
    const c = logEl.cloneNode(true);
    c.querySelectorAll('.ctl-tray, #botBtn, .live').forEach(n => n.remove());
    const r = await fetch('/api/capture', { method: 'POST', headers: { 'X-Voice-Token': token, 'Content-Type': 'application/json' },
      body: JSON.stringify({ html: c.innerHTML, w: logEl.clientWidth, h: logEl.scrollHeight, crt: document.body.dataset.crt || '', chat: logEl.dataset.chat || '' }) });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || r.status);
    a.busy = false; a.name = a.saved = d.name.replace(/^\d{8}-\d{6}-/, ''); renderAttach();
    setStatus('chat captured, it goes with your next message');
    buzz('tick');
  } catch (err) { attached.splice(attached.indexOf(a), 1); renderAttach(); setStatus('capture failed: ' + err.message); }
}
function msgMenu(b, x, y) {
  msgMenuClose();
  const m = document.createElement('div'); m.id = 'msgMenu'; m.setAttribute('role', 'menu');
  const items = [['Reply', () => replyPick(b)], ['Copy', () => { copyText(msgText(b)); setStatus('copied'); }]];
  if (b.classList.contains('comp')) items.push(['Read aloud', () => { primeSpeech(); SpeechOut.prime(); Reader.read(b); }]);
  items.push(['Capture chat', captureChat]);
  for (const [label, run] of items) {
    const i = document.createElement('button'); i.type = 'button'; i.setAttribute('role', 'menuitem'); i.textContent = label;
    i.onclick = e => { e.stopPropagation(); msgMenuClose(); run(); };
    m.appendChild(i);
  }
  document.body.appendChild(m);
  m.style.left = Math.max(8, Math.min(x, window.innerWidth - m.offsetWidth - 8)) + 'px';
  m.style.top = Math.max(8, y + m.offsetHeight + 8 > window.innerHeight ? y - m.offsetHeight - 4 : y + 4) + 'px';
  m._from = { x, y }; popFrom(m, m._from);
  try { if (navigator.vibrate) navigator.vibrate(15); } catch (err) {}
}
document.addEventListener('pointerdown', e => { if (!e.target.closest('#msgMenu')) msgMenuClose(); }, true);
document.addEventListener('keydown', e => { if (e.key === 'Escape') msgMenuClose(); });

// ---- the chat's own selection bar (session 26). Only in a shell that can put Android's away
// (window.Sel); elsewhere the system's bar stays, so there are never two.
const SEL_ICON = {
  copy: '<rect x="8" y="8" width="12" height="12"/><path d="M4 16V4h12"/>',
  all: '<path d="M4 8V4h4M16 4h4v4M20 16v4h-4M8 20H4v-4M8 10h8M8 14h8"/>',
  read: '<path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4zM15.5 9a4 4 0 0 1 0 6"/>',
  share: '<path d="M12 15V4M8 8l4-4 4 4M5 12v8h14v-8"/>'
};
function selBar() {
  if (!window.Sel) return;
  const s = getSelection();
  const at = s && !s.isCollapsed && s.rangeCount ? s.anchorNode.parentElement : null;
  const host = at && logEl.contains(at) ? at.closest('#log > *') : null;
  let bar = $('selBar');
  try { Sel.own(!!host); } catch (e) {}
  if (!host) { if (bar) bar.remove(); return; }
  if (!bar) {
    bar = document.createElement('div'); bar.id = 'selBar'; document.body.append(bar);
    const done = () => getSelection().removeAllRanges();
    const run = {
      copy: () => { copyText(String(getSelection())); done(); setStatus('copied'); },
      all: () => { if (bar._host && bar._host.isConnected) getSelection().selectAllChildren(bar._host); },
      read: () => { const t = String(getSelection()); done(); primeSpeech(); SpeechOut.prime(); announce(t); },
      share: () => { try { Sel.share(String(getSelection())); } catch (e) {} done(); }
    };
    const label = { copy: 'copy', all: 'select all', read: 'read aloud', share: 'share' };
    for (const k in run) {
      const b = document.createElement('button'); b.type = 'button'; b.setAttribute('aria-label', label[k]);
      b.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">' + SEL_ICON[k] + '</svg>';
      b.addEventListener('pointerdown', e => e.preventDefault());   // the selection stays while a button is pressed
      b.onclick = e => { e.stopPropagation(); run[k](); };
      bar.append(b);
    }
  }
  bar._host = host;
  const r = s.getRangeAt(0).getBoundingClientRect();
  const top = r.top - bar.offsetHeight - 10;
  bar.style.left = Math.max(8, Math.min(r.left, window.innerWidth - bar.offsetWidth - 8)) + 'px';
  bar.style.top = Math.max(8, top > 60 ? top : Math.min(r.bottom + 34, window.innerHeight - bar.offsetHeight - 8)) + 'px';
}
document.addEventListener('selectionchange', selBar);
logEl.addEventListener('scroll', () => { if ($('selBar')) selBar(); }, { passive: true });

// ---- the activity panel -----------------------------------------------------
// data-state drives the progress bar: idle | thinking | working. One line for what the turn
// is doing, and a card per sub-agent. Transient: cleared at the start of every turn so a
// stale "run: git push" can never mislead.
const botEls = {};
function setActivity(state) { const el = $('activity'); if (el) el.dataset.state = state; }
function clearPins() {
  setText('agents', '');
  for (const k in botEls) delete botEls[k];
  doing('');
}
// The record under your message (the human, session 17): once the turn ends, one line of small
// icons with counts says it was worked on: thinking time, tools, web lookups, skills, agents.
// Counted from the turn's own stream; nothing shows for a turn that did none of it.
const REC_ICON = {
  think: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/></svg>',
  tools: '<svg viewBox="0 0 24 24"><path d="M14.5 5.5a4 4 0 0 0 5 5L12 18a2.1 2.1 0 0 1-3-3l7.5-7.5"/><path d="M5 19l2-2"/></svg>',
  web: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.6 2.4 2.6 14.6 0 17M12 3.5c-2.6 2.4-2.6 14.6 0 17"/></svg>',
  skills: '<svg viewBox="0 0 24 24"><path d="M15 4L9 20"/></svg>',
  agents: '<svg viewBox="0 0 24 24"><rect x="5" y="9" width="14" height="10" rx="2"/><path d="M12 9V5.5"/><circle cx="12" cy="4.5" r="1"/><path d="M9.5 13.5h.01M14.5 13.5h.01"/></svg>'
};
var rec = null;   // var: doing() runs during start-up, before this line
function recReset() { rec = { think: 0, tools: 0, web: 0, skills: 0, agents: new Set() }; }
function recCount(text) {
  if (!rec || !text || text === 'thinking') return;
  rec.tools++;
  if (/^(looking up|browser:)/i.test(text)) rec.web++;
  if (/^using \//i.test(text)) rec.skills++;
  if (/^asking a helper/i.test(text)) rec.agents.add(text);
}
function recRender() {
  if (!rec) return;
  const r = rec;
  const parts = [['think', r.think ? r.think + 's' : ''], ['tools', r.tools], ['web', r.web], ['skills', r.skills], ['agents', r.agents.size]]
    .filter(([, v]) => v);
  if (!parts.length) return;                      // nothing counted yet: keep counting
  rec = null;
  const s = turnStrip(); if (!s) return;
  let line = s.querySelector('.turn-rec'); if (!line) { line = document.createElement('div'); line.className = 'turn-rec'; s.appendChild(line); }
  line.innerHTML = parts.map(([k, v]) => `<span class="rec-${k}" title="${k}">${REC_ICON[k]}${v}</span>`).join('');
}
function doing(text, h, k) {                         // h: the step's size, from the server (touch.py)
  if (!text) recRender();
  else if (text !== 'thinking') beamStep(k || (/^(read|look|search|find|check|list|open|see|show)/i.test(text) ? 'r' : 'f'));
  setText('doing', text || '');
  if (text) { setActivity(text === 'thinking' ? 'thinking' : 'working'); thinkingShow(); }
}

// The thinking bubble: animated dots plus the model's own thinking text, in the log itself so
// it scrolls with the conversation. Collapses to a one-line summary once the answer starts.
let thinkEl = null, thinkAt = 0, thinkLen = 0;
// The activity strip: under your latest message, what the turn is doing (the robots, the step,
// the thinking). It moves to each new message; an old one keeps its "thought for" line (session 13).
// session 17: the header beside the project name shows the activity as icons; under your latest
// message the step is one plain line, no robots, no dots.
// Your last word was a button (a confirm, or any tapped choice): it draws no message, so nothing may hang
// under an older one and push the chat (the human, session 31). The strip at the top shows the work.
function lastWasButton() {
  const last = [...logEl.querySelectorAll(':scope > .you, :scope > .comp li.picked')].pop();
  return !!last && last.matches('.quiet-you, li.picked');
}
function turnStrip() {
  if (lastWasButton()) return null;
  const you = [...logEl.querySelectorAll(':scope > .you:not(.live):not(.outbox):not(.quiet-you)')].pop();
  if (!you) return null;
  const m = modAttach(you, 'busy');                 // under your message, in the module (session 26)
  let s = m.querySelector(':scope > .turn');
  if (!s) { s = document.createElement('div'); s.className = 'turn'; m.append(s); }
  requestAnimationFrame(() => modFit(you));
  return s;
}
function thinkingShow() {
  if (!thinkEl) {
    thinkEl = document.createElement('div');
    thinkEl.className = 'thinking';
    thinkEl.innerHTML = '<svg class="dots" viewBox="0 0 56 28" aria-hidden="true"><circle cx="12" cy="17" r="4"/><circle cx="28" cy="17" r="4"/><circle cx="44" cy="17" r="4"/></svg><span class="txt"></span>';
    thinkEl.onclick = function (e) { e.stopPropagation(); this.classList.toggle('collapsed'); };
    // session 17: the thinking is not drawn in the chat, the header line says thinking
    thinkAt = Date.now(); thinkLen = 0;
  }
  return thinkEl;
}
function thinkingAppend(text) {
  if (!text) return;
  const txt = thinkingShow().querySelector('.txt');
  if (thinkLen < 8000) { txt.textContent += text; thinkLen += text.length; }
}
function thinkingDone() {
  if (!thinkEl) return;
  const secs = Math.max(1, Math.round((Date.now() - thinkAt) / 1000));
  if (rec) rec.think = secs;
  thinkEl.classList.add('done', 'collapsed');
  const txt = thinkEl.querySelector('.txt');
  const note = document.createElement('span');
  note.textContent = `thought for ${secs}s ▸`;
  thinkEl.insertBefore(note, txt);
  thinkEl = null;
}
function agent(d) {
  if (!d || !d.id) return;
  setTimeout(pollAgents, 800);
  const isDone = d.state === 'done';
  if (!botEls[d.id] && !isDone) chirp(2);
  else if (isDone) chirp(3);
  let el = botEls[d.id];
  if (!el) {
    el = document.createElement('div');
    el.className = 'bot';
    el.innerHTML = '<svg class="bot-ico" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="8" width="16" height="12" rx="2"/><path d="M12 8V4.5"/><circle cx="12" cy="3.5" r="1"/><rect x="8" y="12" width="2.5" height="2.5"/><rect x="13.5" y="12" width="2.5" height="2.5"/><path d="M9.5 17.5h5"/></svg><span class="bot-kind"></span><span class="bot-what"></span>';
    const box = $('agents'); if (box) box.appendChild(el);
    botEls[d.id] = el;
  }
  if (d.kind) el.querySelector('.bot-kind').textContent = String(d.kind).toUpperCase();
  if (d.what) el.querySelector('.bot-what').textContent = d.what;
  el.dataset.state = isDone ? 'done' : 'running';
  el.classList.toggle('done', isDone);
  if (!isDone) setActivity('working');
}

// ---- the chirps ---------------------------------------------------------------
// A communicator answers with a tone, not the word "working". Exactly two per turn: 0 when
// the microphone opens, 1 when the answer is ready. 2/3 bracket a sub-agent. The shell plays
// a system tone for the kind; the browser gets a tone pair on a throwaway AudioContext. If
// audio is blocked the turn is unaffected — this is decoration.
function chirp(kind) {
  kind = kind | 0;
  if (!settings.chirp || (kind && micOpen())) return;   // only the short "listening" chirp may sound into an open mic
  // The count the harness reads. The native stub records its own calls, so only the
  // browser path is counted here — one entry per chirp either way.
  if (window.__chirps && !SpeechOut.has('chirp')) window.__chirps.push(kind);
  SpeechOut.chirp(kind, settings.chirpSound);
}

function primeSpeech() { // browsers: the first speak() must follow a user gesture
  if (!webSpeech()) return;
  try { const u = new SpeechSynthesisUtterance(''); u.volume = 0; speechSynthesis.speak(u); } catch (e) {}
}

// ---- wake lock --------------------------------------------------------------
let wake = null;
async function grabWake() {
  try { wake = await navigator.wakeLock.request('screen'); } catch (e) {}
}
function releaseWake() { if (wake) { wake.release().catch(() => {}); wake = null; } }

// ---- capture ----------------------------------------------------------------
const RATE = 16000;
let ctx = null, stream = null, node = null, chunks = [], recording = false, webLevel = 0;

// The Android shell injects window.Native (see Recorder.java). Prefer it: AudioRecord says
// WHY capture failed, and can distinguish a mic that never opened from one that opened muted.
// In a plain browser Native is undefined and everything below falls back to getUserMedia.
let _nativeCache = null;
function NATIVE() {
  if (_nativeCache === null) {
    try { _nativeCache = typeof Native !== 'undefined' && !!Native.available(); }
    catch (e) { _nativeCache = false; }
  }
  return _nativeCache;
}
function nativeHas(fn) { try { return NATIVE() && typeof Native[fn] === 'function'; } catch (e) { return false; } }

function b64ToBlob(b64, type) {
  const bin = atob(b64);
  const u8 = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
  return new Blob([u8], { type });
}

// Ask the shell what the audio hardware actually reports, and show it. This is the screen
// that answers "is it the app, the permission, or the phone?" without a cable.
function showDiag() {
  if (!NATIVE()) { bubble('comp dim', 'No native audio bridge, this is the browser, not the app.'); return; }
  let d;
  try { d = JSON.parse(Native.diag()); } catch (e) { return; }
  bubble('comp dim',
    'Audio check\n' +
    '  device      ' + d.device + '  (Android SDK ' + d.sdk + ')\n' +
    '  permission  ' + (d.permission ? 'granted' : 'NOT GRANTED') + '\n' +
    '  buffer      ' + d.minBuffer + ' bytes\n' +
    '  AudioRecord ' + d.audioRecord +
    (d.note ? '\n  -> ' + d.note : ''));
}

// Release anything we might still be holding. Without this, a failed attempt leaves the
// microphone open and EVERY later attempt fails with NotReadableError until the app is killed.
function hardRelease() {
  try { if (NATIVE()) Native.cancel(); } catch (e) {}
  try { if (node) { node.disconnect(); node = null; } } catch (e) {}
  try { if (stream) { stream.getTracks().forEach(t => t.stop()); stream = null; } } catch (e) {}
  try { if (ctx) { ctx.close(); ctx = null; } } catch (e) {}
  recording = false;
}

async function startRec() {
  hardRelease();
  if (NATIVE()) {
    // Java returns "" for success, or a sentence saying exactly what went wrong.
    const why = Native.start();
    if (why) { const e = new Error(why); e.name = 'NativeError'; throw e; }
    recording = true;
    return;
  }
  // Tiered constraints: some Android capture stacks reject the whole request rather than
  // ignoring an unsupported hint, so fall back to the barest possible ask.
  const tiers = [
    // noise suppression off: it gated gaps to digital zero and speech was misheard (2026-11-28, a trial)
    { audio: { echoCancellation: true, noiseSuppression: false, autoGainControl: true } },
    { audio: { echoCancellation: false } },
    { audio: true }
  ];
  let lastErr = null;
  stream = null;
  for (const c of tiers) {
    try {
      stream = await navigator.mediaDevices.getUserMedia(c);
      break;
    } catch (e) {
      lastErr = e;
      hardRelease();
      await new Promise(r => setTimeout(r, 120));   // let the OS release the device
    }
  }
  if (!stream) throw lastErr;
  // Do NOT force sampleRate: many Android devices throw NotSupportedError for an
  // AudioContext at an arbitrary rate. Record at whatever the device gives us and let
  // faster-whisper resample on decode — it does that for any input rate anyway.
  try {
    ctx = new AudioContext();
  } catch (e) {
    ctx = new (window.AudioContext || window.webkitAudioContext)();
  }
  await ctx.resume();
  const src = ctx.createMediaStreamSource(stream);
  node = ctx.createScriptProcessor(4096, 1, 1);
  chunks = [];
  node.onaudioprocess = e => {
    if (!recording) return;
    const f = e.inputBuffer.getChannelData(0);
    chunks.push(new Float32Array(f));
    let peak = 0;
    for (let i = 0; i < f.length; i += 8) { const a = Math.abs(f[i]); if (a > peak) peak = a; }
    meter(peak);   // the only live feedback there is: partial text needs streaming STT
    webLevel = Math.round(peak * 32767);   // the same scale as Native.level(), for the pause detector
  };
  src.connect(node); node.connect(ctx.destination);
  recording = true;
}

// Level bar under the log. It answers "is it hearing me" while the thumb is down — the
// device does not transcribe locally, so there is no partial text to show yet.
let meterEl = null, meterBar = null;
function meter(peak) {
  if (!meterEl) { meterEl = $('meter'); meterBar = segBar(); meterEl.replaceChildren(meterBar); }
  meterEl.classList.add('show');
  segSet(meterBar, Math.min(1, peak * 1.4), false);
}
function meterOff() {
  if (!meterEl) return;
  meterEl.classList.remove('show'); segSet(meterBar, 0, false);
}

function stopRec() {
  recording = false;
  meterOff();
  if (node) { try { node.disconnect(); } catch (e) {} node = null; }
  if (stream) { stream.getTracks().forEach(t => t.stop()); stream = null; }
  const rate = ctx ? ctx.sampleRate : RATE;
  if (ctx) { ctx.close().catch(() => {}); ctx = null; }
  const n = chunks.reduce((a, c) => a + c.length, 0);
  const pcm = new Float32Array(n);
  let off = 0;
  for (const c of chunks) { pcm.set(c, off); off += c.length; }
  chunks = [];
  return { pcm, rate };
}

function toWav(pcm, rate) { // 16-bit mono PCM WAV
  const buf = new ArrayBuffer(44 + pcm.length * 2);
  const v = new DataView(buf);
  const ws = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  ws(0, 'RIFF'); v.setUint32(4, 36 + pcm.length * 2, true); ws(8, 'WAVE');
  ws(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true);
  v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  ws(36, 'data'); v.setUint32(40, pcm.length * 2, true);
  for (let i = 0; i < pcm.length; i++) {
    const s = Math.max(-1, Math.min(1, pcm[i]));
    v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buf], { type: 'audio/wav' });
}

// ---- the turn ---------------------------------------------------------------
// A tap — too short to be speech — means "stop what you're doing". The server kills the
// turn's process group; the session itself survives, so the next question still has context.
let inFlight = false, lastDoneAt = 0;
// One switch for everything that mirrors "a turn is running": the flag, the STOP button,
// and the shell (which keeps its foreground service / notification in step).
let inFlightAt = 0;
// Marks the page while this project works, whoever started it. The bar that swept under the header for it
// is gone (the human, 2026-12-22); the TV view's line reads the mark. busy = what the server sees; this page's own turn counts at once.
function workSign(busy) { document.body.toggleAttribute('data-working', !!busy || inFlight); }
function setInFlight(v) {
  inFlight = !!v; if (inFlight) { inFlightAt = beamNewsAt = Date.now(); beamLocal = []; beamRest([]); }
  workSign(false);
  const b = $('stopBtn'); if (b) b.disabled = !inFlight;
  stopSync();
  try { if (window.App && typeof App.turnState === 'function') App.turnState(inFlight); } catch (e) {}
  if (!inFlight) lastDoneAt = Date.now();
}
async function cancelTurn() {
  setStatus('cancelling…');
  hush();
  try {
    const r = await fetch('/api/cancel', { method: 'POST', headers: { 'X-Voice-Token': token } });
    const d = await r.json().catch(() => ({}));
    bubble('comp dim', d.cancelled ? 'Cancelled.' : 'Nothing was running.');
  } catch (e) { bubble('comp dim', 'Cancel failed: ' + e.message); buzz('error'); }
  setInFlight(false); clearPins(); thinkingDone(); setActivity('idle'); setStatus('ready'); releaseWake();
  drainQueue();
}
// Stop stands in Send's place while Claude works and there is nothing to send (the human, session 32). A tap
// meant for Send must not stop anything, so the first second after the swap does not count.
var stopAt = 0, filesWaiting = null;            // var: setInFlight may run before these lines
function stopSync() {
  const box = $('composer'), t = $('text'); if (!box || !t) return;
  const on = inFlight && !t.value.trim() && !(filesWaiting && filesWaiting());
  if (on && !box.hasAttribute('data-stop')) stopAt = Date.now();
  box.toggleAttribute('data-stop', on);
}
{ const b = $('stopBtn'); if (b) b.onclick = () => { if (inFlight && Date.now() - stopAt > 1000) cancelTurn(); }; }

// ---- the queue, and asides ----------------------------------------------------
// While a turn is running, the next thing said waits its turn as a `.queued` bubble and is
// sent when the current one is done. An aside — "by the way…", "quick question…" — does not
// wait: it goes at once with X-Voice-Side and is answered beside the running turn.
const pending = [];
const ASIDE_RE = /^\s*(?:by the way|btw|side question|quick question)\b/i;
// questions the machine answers with no model (server/facts.py): they need not wait either
const FACT_RE = /^\s*(?:(?:so|and|ok|okay|hey|now|computer|konputer)[,\s]+)*(?:what(?:'|\u2019)?s claude (?:doing|working on|busy with|up to)|what is claude (?:doing|working on|busy with|up to)|is claude (?:busy|working|done|idle|finished)|are (?:the |all |our )?services (?:healthy|up|running|ok|okay|fine)|health check)(?:\s+(?:right now|now|currently|please))?[\s?.!]*$/i;
function isAside(text) { return ASIDE_RE.test(text || '') || FACT_RE.test(text || ''); }
function enqueue(body, contentType, label) {
  liveDrop(); liveShut = true;                      // the queued bubble holds the words: no second, live one
  const el = bubble('queued', isHandover(label) ? '\u2192' : label || 'queued…');
  pending.push({ body, contentType, el, project: (saidIn != null ? saidIn : shownProject) || tabProject(), text: label });   // never blank (s30)
  pendingSave();
  setStatus('queued (' + pending.length + ')');
}
// Waiting messages belong to the project they were said in (session 14): kept across a reload
// (as their words; a memo with no words yet cannot be kept), drawn only in their own project and
// sent only while it is the one on screen.
const PENDING_KEY = 'comms.pending';
function pendingWords(q) {
  if (q.contentType === 'application/json' && typeof q.body === 'string') return q.body;
  const t = (q.text || (q.el && q.el.textContent) || '').trim();
  return t && t !== 'queued…' && t !== '\u2192' ? JSON.stringify({ text: t }) : '';
}
function pendingSave() {
  try { localStorage.setItem(PENDING_KEY, JSON.stringify(pending.map(q => ({ project: q.project, body: pendingWords(q) })).filter(x => x.body))); } catch (e) {}
}
function pendingLoad() {
  let saved = []; try { saved = JSON.parse(localStorage.getItem(PENDING_KEY) || '[]'); } catch (e) {}
  for (const x of Array.isArray(saved) ? saved : []) if (x && x.body && x.project) pending.push(   // no project: it would land anywhere, so it goes (s30)
    { body: x.body, contentType: 'application/json', el: null, project: x.project || '' });
}
pendingLoad(); pendingSave();   // the dropped ones are gone for good
function pendingRender() {
  for (const q of pending) {
    if (!q.project || q.project !== shownProject) continue;    // only in its own project, never everywhere (s30)
    if (q.el && q.el.isConnected) { logEl.appendChild(q.el); continue; }
    q.el = bubble('queued', outboxText(pendingWords(q) || q.body) || q.text || 'queued…');
  }
}
// Said or typed while something already waits: it joins that message instead of queueing a
// second one, so Claude gets one turn (session 14). A tapped choice keeps its own turn.
const queuePlain = (body, ct) => ct === 'application/json' && typeof body === 'string' && !body.includes('"pick":true');
function queueJoin(body, contentType, t) {
  const mine = pending.filter(q => q.project && q.project === shownProject);
  const last = mine[mine.length - 1];
  if (!last || !last.el || !last.el.isConnected || (contentType === 'application/json' && !queuePlain(body, contentType))) return false;
  let prev = '';
  if (queuePlain(last.body, last.contentType)) prev = outboxText(last.body);
  else if (last.contentType !== 'application/json') prev = last.el.textContent.trim();   // a memo: its transcript
  if (!prev || prev === 'queued…' || prev === '\u2192') return false;
  const text = prev + ' ' + String(t).trim();
  last.body = JSON.stringify({ text }); last.contentType = 'application/json';
  last.el.textContent = text; last.text = text; pendingSave();
  liveDrop(); liveShut = true;
  logPin();
  buzz('tick');
  return true;
}
// Poll /api/last until the server reports no turn in flight, then drain. One poller at a time.
let freePoll = null;
function retryWhenFree() {
  if (freePoll) return;
  let tries = 0;
  freePoll = setInterval(async () => {
    tries++;
    try {
      const r = await fetch('/api/last', { headers: { 'X-Voice-Token': token }, cache: 'no-store' });
      const d = r.ok ? await r.json() : { in_flight: true };
      if (!d.in_flight || tries > 60) { clearInterval(freePoll); freePoll = null; drainQueue(); }
    } catch (e) { if (tries > 60) { clearInterval(freePoll); freePoll = null; } }
  }, 2500);
}
function drainQueue() {
  if (inFlight || !pending.length) return;
  const at = pending.findIndex(q => q.project && q.project === shownProject);   // sent only in its own project (s30)
  if (at < 0) return;                                // all of it waits for another project
  const q = pending.splice(at, 1)[0]; pendingSave();
  if (!q.el || !q.el.isConnected) q.el = bubble('you', outboxText(q.body) || q.text || '');
  q.el.className = 'you';
  setTimeout(() => sendTurn(q.body, q.contentType, { youEl: q.el }), 0);
}

// A message still waiting (queued behind a turn, or in the outbox) goes back to the text box on
// a tap, to be changed and sent again. One with files stays: the files cannot ride back (session 14).
function unqueue(el) {
  let text = '';
  const qi = pending.findIndex(q => q.el === el);
  if (qi >= 0) {
    const q = pending[qi];
    if (q.contentType === 'application/json') text = outboxText(q.body);
    else if (typeof q.body === 'string') return false;
    else { const t = el.textContent.trim(); if (!t || t === 'queued…' || t === '\u2192') return false; text = t; }   // a voice memo: its transcript
    pending.splice(qi, 1); pendingSave();
  } else if (el.dataset.outbox) {
    const item = outbox.find(x => x.id === el.dataset.outbox); if (!item) return false;
    text = outboxText(item.body);
    outbox = outbox.filter(x => x !== item); outboxSave(); outboxTick();
  } else return false;
  el.remove();
  const box = $('text'); box.value = box.value.trim() ? text + ' ' + box.value : text;
  textFit(); box.focus(); box.setSelectionRange(box.value.length, box.value.length);
  setStatus(pending.length ? 'queued (' + pending.length + ')' : 'ready');
  buzz('tick');
  return true;
}
document.addEventListener('click', e => {
  const el = e.target.closest && e.target.closest('#log > .queued, #log > .you.outbox');
  if (!el) return;
  if (unqueue(el)) { e.preventDefault(); e.stopPropagation(); }
}, true);

// ---- the outbox: typed messages written while the server was unreachable ------------------
// Kept in localStorage (so a reload does not lose them), shown dimmed with a "waiting to send"
// mark, and sent in order by outboxFlush when the server answers again: the next good status
// poll, the browser's 'online' event, or a slow retry tick while anything is waiting.
const OUTBOX_KEY = 'comms.outbox';
let outbox = [];
try { outbox = JSON.parse(localStorage.getItem(OUTBOX_KEY) || '[]'); if (!Array.isArray(outbox)) outbox = []; } catch (e) { outbox = []; }
let outboxBusy = false, outboxTimer = null;
function outboxSave() { try { localStorage.setItem(OUTBOX_KEY, JSON.stringify(outbox)); } catch (e) {} }
function outboxText(body) { try { return JSON.parse(body).text || ''; } catch (e) { return String(body || ''); } }
function outboxMark(el, id) { el.className = 'you outbox'; el.dataset.outbox = id; el.title = 'waiting to send'; }
function outboxAdd(body, el, id) {
  if (typeof body !== 'string') return;
  let item = id && outbox.find(x => x.id === id);
  if (!item) { item = { id: 'ob' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6), body, at: Date.now(), project: shownProject || '' }; outbox.push(item); outboxSave(); }
  if (!el || !el.isConnected) el = bubble('you', outboxText(body));
  outboxMark(el, item.id);
  outboxTick();
}
// After the log is redrawn (history, a project switch), put the waiting messages back at the end.
const outboxMine = item => !item.project || !shownProject || item.project === shownProject;
function outboxRender() {
  for (const item of outbox) {
    if (!outboxMine(item)) continue;
    if (logEl.querySelector('[data-outbox="' + item.id + '"]')) continue;
    outboxMark(bubble('you', outboxText(item.body)), item.id);
  }
}
function outboxTick() {
  // A turn flag that never clears held the outbox for good (the phone sat on "waiting to send"
  // until the app was shut down). After three minutes with nothing back, the flag is let go and
  // the waiting messages go out. A message only reaches the outbox when the server never got it,
  // so sending it again cannot double a turn.
  if (outbox.length && !outboxTimer) outboxTimer = setInterval(() => {
    if (document.visibilityState !== 'visible') return;
    if (inFlight && Date.now() - inFlightAt > 180000) { setInFlight(false); setActivity('idle'); }
    if (!inFlight) refreshStatus();
  }, 20000);
  else if (!outbox.length && outboxTimer) { clearInterval(outboxTimer); outboxTimer = null; }
}
async function outboxFlush() {
  if (outboxBusy || !outbox.some(outboxMine) || !token || inFlight) return;
  outboxBusy = true;
  try {
    while (outbox.some(outboxMine) && !inFlight) {
      const item = outbox.find(outboxMine);
      let el = logEl.querySelector('[data-outbox="' + item.id + '"]');
      if (!el) el = bubble('you', outboxText(item.body));
      el.className = 'you'; delete el.dataset.outbox; el.removeAttribute('title');
      const r = await sendTurn(item.body, 'application/json', { youEl: el, outboxId: item.id });
      if (r === 'unreachable') break;               // still down: it is marked again and waits
      outbox = outbox.filter(x => x.id !== item.id); outboxSave();
    }
  } finally { outboxBusy = false; outboxTick(); }
}
window.addEventListener('online', () => outboxFlush());
outboxTick();

// One request, one response — JSON for the short answers (heard nothing, busy), SSE for a
// turn. opts.side: an aside riding beside the main turn; touches none of the turn state.
// opts.youEl: an existing bubble (from the queue) to fill with the transcript.
// A bare "ask claude" (the arrow, or said aloud) is a command, not a message: it gets no bubble.
const isHandover = t => /^\s*(?:(?:computer|konputer)[,\s]+)?ask claude[\s.!?]*$/i.test(t || '');
async function sendTurn(body, contentType, opts) {
  opts = opts || {};
  const side = !!opts.side;
  if (!side) { setInFlight(true); setStatus('sending…'); }
  let youEl = opts.youEl || null;
  const isPick = typeof body === 'string' && body.includes('"pick":true');   // a tapped choice: its button is the record
  if (!youEl && !side && graceYou && contentType === 'application/json') { youEl = graceYou; youEl.dataset.sent = '1'; graceYou = null; }   // the send window's bubble becomes the message
  const showYou = text => {
    if (!text) return;
    liveShut = true;                                   // the message is in: a late live pass must not open a second bubble
    if (!youEl && liveYou) { youEl = liveYou; liveYou = null; }   // the live bubble becomes the message
    else if (liveYou) liveDrop();                                  // a queued bubble already holds it
    if (isHandover(text) || isConfirm(text) || isPick) { if (youEl) { youEl.remove(); youEl = null; } return; }
    if (youEl) {
      const w = youEl.querySelector(':scope > .mods');
      delete youEl.dataset.sent; if (!youEl.isConnected) { logEl.append(youEl); logEnd(); }
      youEl.className = 'you' + (w ? ' has-mods' : ''); youEl.textContent = text; clipify(youEl); if (w) youEl.append(w); youEl = null; return;
    }
    if (!lastBubbleIs('you', text)) bubble('you', text);
  };
  const proj = (!side && saidIn != null ? saidIn : shownProject) || '';   // the project this turn belongs to (session 14), as said (18)
  const headers = { 'X-Voice-Token': token, 'Content-Type': contentType, 'X-Voice-Opts': turnOpts() };
  if (proj) headers['X-Voice-Project'] = encodeURIComponent(proj);
  if (cutAt && !side) { headers['X-Voice-Cut'] = encodeURIComponent(cutAt.slice(0, 300)); cutAt = ''; }
  if (replyTo) { headers['X-Voice-Reply'] = encodeURIComponent(replyTo.slice(0, 600)); replyTo = ''; renderAttach(); }
  if (pendingStream && contentType.startsWith('audio/')) { headers['X-Voice-Stream'] = pendingStream; pendingStream = ''; }
  if (side) headers['X-Voice-Side'] = '1';
  if (bootNext && !side) { headers['X-Voice-Boot'] = '1'; bootNext = false; }
  // the file window stays up while you talk, so a rename or delete happens in front of you; it
  // closes when the answer turns out to be about something else
  let fileTurn = false;
  const turnGen = shushGen;
  let res;
  // a request that never answers must not hold the app: give up and let the outbox retry it
  const gate = new AbortController();
  const gateT = setTimeout(() => gate.abort(), contentType === 'application/json' ? 30000 : 90000);
  try {
    res = await fetch('/api/turn', { method: 'POST', headers, body, signal: gate.signal });
    clearTimeout(gateT);
  } catch (e) {
    if (headers['X-Voice-Boot']) bootNext = true;   // the boot rides on whatever goes out next
    // A typed message is never lost to a dead link: it waits in the outbox, dimmed, and goes
    // out by itself when the server answers again (outboxFlush). Voice is not queued.
    const typed = !side && contentType === 'application/json' && !opts.noOutbox;
    if (!side) closeFiles();                            // the waiting message must be seen
    if (typed) outboxAdd(body, opts.youEl, opts.outboxId);
    // A stream that never opened while the app was in the background is not an error the
    // person needs to read — onResume() will collect the answer.
    if (!side) {
      const n = outbox.length;
      setStatus(document.visibilityState === 'hidden' ? 'ready' : n ? 'unreachable, ' + n + ' waiting to send' : 'unreachable');
      setInFlight(false); setActivity('idle');
    }
    if (document.visibilityState !== 'hidden' && !opts.outboxId) { announce('Konputer is unreachable.'); buzz('error'); }
    if (!side) drainQueue();
    return 'unreachable';
  }
  if (res.status === 401) { setStatus('bad token'); buzz('error'); $('tokenbar').classList.add('show'); if (!side) { setInFlight(false); } return 'denied'; }

  const ctype = res.headers.get('Content-Type') || '';
  if (ctype.startsWith('application/json')) {      // non-stream answers (429, heard nothing…)
    if (!side) closeFiles();
    const j = await res.json().catch(() => ({}));
    if (res.status === 409 && !side) {           // the server is on another project: never deliver it there
      if (opts && opts.youEl) { opts.youEl.className = 'queued'; pending.unshift({ body, contentType, el: opts.youEl, project: proj || tabProject() }); }
      else enqueue(body, contentType, j.transcript || outboxText(body) || 'queued…');
      pendingSave(); setInFlight(false); setStatus('held, the server is on ' + (j.project || 'another project')); refreshStatus();
      return 'wrong-project';
    }
    if (res.status === 429 && !side) {
      // The server is mid-turn (a desk relay can outlive what this page thinks is in flight).
      // Do not narrate "still on the last one" — hold the utterance and send it when free.
      if (opts && opts.youEl) { opts.youEl.className = 'queued'; pending.unshift({ body, contentType, el: opts.youEl, project: proj || tabProject() }); pendingSave(); }
      else enqueue(body, contentType, j.transcript || 'queued…');
      // no turn of ours runs: left set, the flag held the queue and every later reply for good (2026-12-22)
      setInFlight(false); setActivity('idle');
      setStatus('queued (' + pending.length + ')');
      retryWhenFree();
      return;
    }
    showYou(j.transcript);
    if (!j.transcript && /^i heard nothing/i.test(j.reply || '')) {   // nothing heard: a mark, not a sentence
      keepWords();                                       // words the live pass did hear go to the text box, no stuck bubble
      const m = bubble('nothing-heard', '∅'); m.title = 'heard nothing';
      setTimeout(() => m.classList.add('gone'), 1600); setTimeout(() => m.remove(), 2200);
      if (!side) { setStatus('ready'); setInFlight(false); setActivity('idle'); markSpoken(); drainQueue(); }
      return;
    }
    const g0 = guideStrip(j.reply || j.error || 'No answer.'), msg = g0.text;
    const mb = bubble(side ? 'comp dim aside' : 'comp dim', msg);
    if (g0.ids.length) { mb._guideIds = g0.ids; ctlTray(mb); }
    if (g0.ids.length) guideTo(g0.ids);
    if (!side) { answerReady(); lastRenderedReply = msg; }
    if (settings.speak) Reader.read(mb, side ? 0 : ANSWER_HOLD_MS);
    if (!side) { setStatus('ready'); setInFlight(false); setActivity('idle'); markSpoken(); drainQueue(); }
    return;
  }

  // SSE over fetch
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '', replyEl = null, aborted = false, moved = false, trailEl = null, liveModel = '', modQ = []; nextWho = null;
  const guideIds = [];   // [[show:…]] markers taken out of the reply, walked once it is complete
  if (!side) { setStatus('thinking…'); clearPins(); setActivity('thinking'); buzz('tick'); }
  // the server beats every few seconds while a turn runs: silence means the link died without
  // saying so, and waiting on it left every later message stuck until a reload
  let beat = Date.now();
  const watch = setInterval(() => {
    if (document.visibilityState !== 'visible') { beat = Date.now(); return; }
    if (Date.now() - beat > 30000) { aborted = true; feedSeen = ''; feedDrawn = ''; reader.cancel().catch(() => {}); }
  }, 3000);
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done || moved) break;
      beat = Date.now();
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf('\n\n')) >= 0) {
        const raw = buf.slice(0, i); buf = buf.slice(i + 2);
        let ev = '', data = '';
        for (const line of raw.split('\n')) {
          if (line.startsWith('event: ')) ev = line.slice(7);
          else if (line.startsWith('data: ')) data += line.slice(6);
        }
        if (!ev) continue;
        let d = {};
        try { d = JSON.parse(data || '{}'); } catch (e) { continue; }
        if (proj && shownProject !== proj) {           // switched away: this turn's words stay in its own project,
          reader.cancel().catch(() => {});              // and its history has the reply when you go back. Reading on
          moved = true; break;                          // and skipping its "done" left the stop button lit (s30).
        }
        if (ev === 'done' && !side) wrapDone(d.kind);
        // an answer the server gave itself (notes, files, lookups, dials) is not Claude's: say so
        if (ev === 'done' && replyEl && replyEl.dataset.src !== 'local' && !MODEL_KINDS.includes(d.kind)) {
          replyEl.dataset.src = 'computer'; replyEl.dataset.model = 'konputer';
        }
        if (ev === 'transcript') {
          if (d.model) liveModel = d.model;           // the saved reply's tag, known from the first frame
          captionOff(); showYou(d.text); if (!side) recReset();
          if (!side && /^shut down\b/i.test(d.text || '')) {
            // a spoken or typed "shut down" is a SAVE too: its steps show and SCREEN OFF follows (session 16)
            if (!wrapping) { wrapping = true; wrapSteps = 0; sdStep = null; }
            wrapLive = true;
          }
        }
        else if (ev === 'trail') { trailEl = trailLine(d.why, d.at, trailEl); }
        else if (ev === 'hook') { if (!appHook(d)) bubble('comp dim', 'The app could not do that here.'); }
        else if (ev === 'saved') { bubble('comp dim', d.text); buzz('tick'); }     // no-AI mode: kept, not answered, not said
        else if (ev === 'files') { fileTurn = true; fileBrowser(d.dir || '', d.reveal || '', d); }   // show / where is / open / rename / delete
        else if (ev === 'commands') { fileTurn = true; liveDrop(); commandsBox(d.text || ''); }
        else if (ev === 'skills') { fileTurn = true; skillsBox(d.reveal || '', d.scope || ''); }
        else if (ev === 'tutorial') setTimeout(() => { if (typeof firstStart === 'function') firstStart(true); }, 400);
        else if (ev === 'demo') animList(replyEl);             // "test the animations"
        else if (ev === 'doc') {                              // "show me X": the whole file, not read out
          const b = bubble('comp doc', d.code ? '' : d.text); if (d.code) b.textContent = d.text;
          b.dataset.src = 'computer'; b.dataset.model = 'konputer';
        }
        else if (ev === 'ack') {                          // the local model's hand-off line: shown and said at once
          // 'after' is relay mode's line behind Claude's answer: an ordinary reply, said when the answer is
          beamHere(); if (!side) { const a = bubble(d.after ? 'comp' : 'comp ack', d.text); a.dataset.src = 'local'; a.dataset.model = 'local'; d.after ? announceAfter(d.text, turnGen) : announce(d.text); }
        }
        else if (ev === 'who') { nextWho = d; if (replyEl && d.src === 'local') markLocal(replyEl, d.model); else if (replyEl && d.src === 'cloud') markOther(replyEl, d.model); }   // Gemini / Groq: its name on the corner, no go-deeper arrow (session 19)
        else if (ev === 'say') {
          if (!fileTurn && !side) closeFiles();          // another subject: back to the chat
          if (turnGen !== shushGen) continue;           // silenced since this turn began
          // a sentence that is only a marker is an end-of-reply chain (walked when the voice is
          // done); a marker among words is spoken in place, unless nothing is being spoken
          let gPts = null;
          const bk = blkStrip(d.text); d.text = bk.text;   // [[blk:…]]: this sentence opens a paragraph / list item
          const mdm = MOD_RE.exec(d.text);
          if (mdm) { modQ.push([mdm[1].toLowerCase(), mdm[2].trim()]); continue; }   // run once the reply is in
          const pxm = PX_RE.exec(d.text), egm = !pxm && EDGE_RE.exec(d.text);
          if (pxm || egm) {                              // a pixel row or a diagram edge: drawn, not spoken
            if (!replyEl) {
              if (!side) { thinkingDone(); answerReady(); setStatus('answering…'); }
              replyEl = bubble(side ? 'comp aside' : 'comp', ''); markClaude(replyEl, side ? '' : liveModel);
              if (settings.speak) Reader.startLive(replyEl, side ? 0 : ANSWER_HOLD_MS);
            }
            if (pxm) pxRow(replyEl, pxm[1]); else edgeRow(replyEl, egm[1]);
            logEnd();
            continue;
          }
          { const g = guideStrip(d.text);
            const spoken = settings.speak && !side;
            const inl = g.text && spoken ? g.points.filter(q => !q.chain) : [];
            if (inl.length) gPts = inl;
            for (const q of g.points) if (!inl.includes(q) && guideIds.indexOf(q.id) < 0) guideIds.push(q.id);
            d.text = g.text; }
          const pk = pickStrip(d.text), cut = d.text.length - pk.text.length, rich = richStrip(pk.text); d.text = rich.text;
          if (gPts) for (const q of gPts) q.at = rich.to(Math.max(0, q.at - cut));
          if (!d.text) continue;                     // the sentence was only a marker
          if (d.text === 'Working.') { if (!side) { setStatus('working…'); setActivity('working'); } continue; }  // pre-chirp servers
          if (!replyEl) {
            if (!side) { thinkingDone(); answerReady(); setStatus('answering…'); }
            replyEl = bubble(side ? 'comp aside' : 'comp', '');
            if (nextWho && (nextWho.src === 'local' || nextWho.small)) { beamHere(); beamStep('s'); nextWho.src === 'local' ? markLocal(replyEl, nextWho.model) : markOther(replyEl, nextWho.model); }
            else if (nextWho && nextWho.src === 'cloud') markOther(replyEl, nextWho.model);
            else markClaude(replyEl, side ? '' : liveModel);   // an aside is re-tagged 'local' when its done says so
            // the local model's whole point is speed: a short beat after the chirp, not Claude's 450 ms
            if (settings.speak) Reader.startLive(replyEl, side ? 0 : (nextWho && nextWho.src === 'local' ? 120 : ANSWER_HOLD_MS));
          }
          if (pk.pick && bk.tag === 'p') bk.tag = 'li';   // a choice is a button with or without its "- " (s30)
          const host = bk.tag ? blkOpen(replyEl, bk.tag, bk.n) : blkCurrent(replyEl);
          if (pk.pick) pickItem(host, pk.multi);
          if (pk.box) boxItem(host);
          if ([...host.childNodes].some(n => !(n.nodeType === 1 && n.matches('.ask-claude')))) host.append(' ');
          const sp = segSpan(d.text); richTo(sp, rich.runs);
          if (gPts) { sp._guide = gPts; decorateUi([sp]); replyEl._guideIds = [...new Set([...(replyEl._guideIds || []), ...gPts.map(q => q.id)])]; }
          host.append(sp); if (pk.pick) multiSync(); logEnd();
          if (!side) lastRenderedReply = replyWords(replyEl);
          if (settings.speak) Reader.push(sp);
        } else if (side) {
          if (ev === 'hush') hush();
          else if (ev === 'done') {
            const local = d.kind === 'side-local';
            if (replyEl && d.kind !== 'guide') { if (local) markLocal(replyEl, d.model); else if (replyEl.dataset.src !== 'cloud') markClaude(replyEl); }
            if (d.kind !== 'guide') noteAnswerBy(local ? 'local · ' + (d.model || currentLocalModel || 'model') + ' (aside)' : 'claude (aside)');
          }
          // an aside's thinking/doing/agents are not this panel's business
        }
        else if (ev === 'chirp' || ev === 'working') { setStatus('working…'); setActivity('working'); thinkingShow(); }
        else if (ev === 'thinking') { setActivity('thinking'); thinkingAppend(d.text || ''); }
        else if (ev === 'doing') { if (!side) recCount(d.text); doing(d.text, d.h, d.k); wrapStep(d.text); }
        else if (ev === 'agent') { if (!side && rec && d.id) rec.agents.add(d.id); agent(d); }
        else if (ev === 'hush') hush();
        else if (ev === 'queued') setStatus('queued at the desk…');
        else if (ev === 'done' && d.kind === 'queued') { if (replyEl) replyEl.dataset.src = 'queued'; setStatus('queued for claude'); setInFlight(false); doing(''); thinkingDone(); setActivity('idle'); Reader.endLive(); }
        else if (ev === 'done' && d.kind === 'local' && replyEl) { const other = nextWho && nextWho.src === 'cloud'; if (other) markOther(replyEl, nextWho.model); else markLocal(replyEl, d.model); noteAnswerBy(other ? String(d.model || 'cloud') : 'local · ' + (d.model || currentLocalModel || 'model')); setStatus('ready'); setInFlight(false); doing(''); thinkingDone(); setActivity('idle'); Reader.endLive(); if (!Reader.busy()) releaseWake(); }
        else if (ev === 'done' && d.kind === 'clear') {   // "clear the session", by voice
          setStatus('ready'); setInFlight(false); doing(''); thinkingDone(); setActivity('idle'); Reader.endLive();
          if (d.ok) sessionCleared();
        }
        else if (ev === 'done' && d.kind === 'dictate') {    
          setStatus('ready'); setInFlight(false); setActivity('idle'); thinkingDone(); if (!Reader.busy()) releaseWake();
        }
        else if (ev === 'done' && d.kind === 'project') { spokenSwitchAt = Date.now(); if (d.project) setTabProject(d.project); setStatus('ready'); setInFlight(false); doing(''); thinkingDone(); setActivity('idle'); Reader.endLive(); refreshStatus(); }
        else if (ev === 'done') { setStatus('ready'); setInFlight(false); doing(''); thinkingDone(); setActivity('idle'); Reader.endLive(); if (!Reader.busy()) releaseWake(); }
      }
      if (moved) break;
    }
  } catch (e) {
    aborted = true;   // the OS cut the stream while we were backgrounded; onResume recovers
  }
  clearInterval(watch);
  if (side) return;
  if (proj && shownProject !== proj) {            // finished in a project no longer shown: tidy up, draw nothing
    setStatus('ready'); setInFlight(false); doing(''); thinkingDone(); setActivity('idle'); Reader.endLive(); refreshStatus(); drainQueue(); return;
  }
  // the stream ended with a wrap-up still marked running: the done never arrived (the phone
  // dropped the feed, #26 — stuck on "step 7"). Do not leave the bar spinning forever.
  if (wrapping) wrapDone('', aborted);
  if (replyEl) { linkify(replyEl); drawAnswer(replyEl); }   // the whole reply is in: links become chips, numbers bars
  if (replyEl) { modPictures(replyEl); if (modQ.length) replyEl._modQ = modQ; modsRun(replyEl, Date.now() / 1000); }   // drawings and marked modules hang under the reply
  if (replyEl && !side) waitTimer(replyEl, replyEl.textContent);   // "wait ten seconds" counts down
  if (guideIds.length && replyEl) { replyEl._guideChain = guideIds.slice(); replyEl._guideIds = [...new Set([...(replyEl._guideIds || []), ...guideIds])]; }
  if (replyEl && replyEl._guideIds) ctlTray(replyEl);         // …and the controls it named, live, under it (after the ids a bare marker line left)
  if (guideIds.length) guideTo(guideIds);                    // "show me where": light up the controls it named
  setStatus(aborted && !replyEl ? 'waiting for the answer…' : 'ready');
  setInFlight(false); setActivity('idle'); thinkingDone();
  if (!aborted) markSpoken();
  refreshStatus();
  drainQueue();
}

// ---- context meter and the wrap-up warning --------------------------------------
// A long session costs more every turn (the whole context is re-read) and degrades near the
// end of the window, and the plan's limits run out unseen. So: a banner from 60%, a spoken
// warning each time a band is crossed (once per session, remembered across reloads), and the
// 5-hour / 7-day plan usage once it passes 80%.
const CTX_BANDS = [
  [90, 'CONTEXT {p}%, end this session now: shut down and start a fresh one.', 'Context is at {p} percent. End this session now and start a fresh one.'],
  [75, 'CONTEXT {p}%, time to shut down and start a new session.', 'Context is at {p} percent. Time to shut down this session.'],
  [60, 'CONTEXT {p}%, getting heavy; plan a stopping point.', 'Context is at {p} percent. Plan a stopping point.']
];
// "It is time": the wrap-up icon lights and breathes. Raised by a context band the human has
// not yet acknowledged, or by a reply that points at the icon (Claude judging a stopping
// point); a tap on the icon clears it, and only a higher band raises it again.
let wrapAckBand = 0, wrapBand = 0;
function wrapSuggest(on, why) {
  const b = $('wrapBtn'); if (!b) return;
  if (!on) wrapAckBand = Math.max(wrapAckBand, wrapBand);
  b.classList.toggle('suggest', !!on);
  b.title = on ? 'Time to shut down' + (why ? ', ' + why : '') + '. Tap to review; it asks first.'
               : 'Shut down this session: save, verify, commit, asks first';
}
function contextWatch(sid, ctx, rate) {
  const el = $('ctxWarn'); if (!el) return;
  const p = Math.round(+ctx.used_percentage || 0);
  const lines = [];
  const band = ctx.used_percentage == null ? null : CTX_BANDS.find(b => p >= b[0]);
  const prevBand = wrapBand;
  wrapBand = band ? band[0] : 0;
  if (prevBand && !wrapBand) { wrapAckBand = 0; wrapSuggest(false); }   // a fresh session: start over
  else if (wrapBand > wrapAckBand) wrapSuggest(true, 'context at ' + p + '%');
  if (band) lines.push(band[1].replace('{p}', p));
  const r5 = rate && rate.five_hour && +rate.five_hour.used_percentage;
  const r7 = rate && rate.seven_day && +rate.seven_day.used_percentage;
  if (r5 >= 95) lines.push('5-HOUR LIMIT ALMOST GONE');
  if (r7 >= 95) lines.push('WEEKLY LIMIT ALMOST GONE');
  el.textContent = lines.join(' · ');
  el.hidden = !lines.length;
  el.dataset.level = band ? String(band[0]) : (lines.length ? 'rate' : '');
  if (!band || !sid) return;
  const key = 'comms.ctxwarn.' + sid;
  let said = 0; try { said = +localStorage.getItem(key) || 0; } catch (e) {}
  if (band[0] > said) {
    try { localStorage.setItem(key, String(band[0])); } catch (e) {}
    if (!inFlight && !Reader.busy()) announce(band[2].replace('{p}', p));
  }
}

// The shell's line, split on its own separators so each part wraps whole on a narrow screen
// instead of a bar breaking mid-way.
// Tokens the local model saved today (comms.py local_saved): the bar is its share of the
// answered turns, the number the estimated Claude tokens not spent. Shown when the line is open.
function savedMeter(ls) {
  if (!ls) return null;
  const all = (ls.local || 0) + (ls.claude || 0); if (!all) return null;
  const t = ls.tokens || 0;
  const n = t >= 1e6 ? (t / 1e6).toFixed(1) + 'M' : t >= 1e3 ? Math.round(t / 1e3) + 'k' : String(t);
  return { k: 'local', pct: Math.round(ls.local / all * 100) + '%', shown: '~' + n,
           title: ls.local + ' of ' + all + ' answers today were local, about ' + n + ' Claude tokens saved' };
}
// ---- project widgets (session 29, notes/widgets-plan.md, widgets.py): the project's own live values,
// filled by the server from <project>/.konputer/widgets.json, no model involved. A strip above the
// chat, hidden in a project without any, pictures only (rule 5). Six even sections, picked from
// phone-size mocks (s29, reports/mock/six-*-s.png).
// the icon's paths come from the server with the widget (widgets.py ICON_PATHS), so a new icon or widget
// appears with no app update (the human, s29)
const widgetSvg = d => `<svg class="wp-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${(d && d.svg) || '<circle cx="12" cy="12" r="3"/>'}</svg>`;
// segment digits (the human, session 29: "segment digits looks good"); at most four, a minus is the middle bar
function widgetDigits(v, least = 1) {
  const SEG = { 0: 'abcdef', 1: 'bc', 2: 'abged', 3: 'abgcd', 4: 'fgbc', 5: 'afgcd', 6: 'afgedc', 7: 'abc', 8: 'abcdefg', 9: 'abcdfg', '-': 'g' };
  const R = { a: [2, 0, 8, 2], b: [10, 2, 2, 8], c: [10, 12, 2, 8], d: [2, 20, 8, 2], e: [0, 12, 2, 8], f: [0, 2, 2, 8], g: [2, 10, 8, 2] };
  const s = String(Math.round(Number(v) || 0)).slice(-4).padStart(least, '0');
  let r = '';
  [...s].forEach((ch, k) => { for (const g of SEG[ch] || '') { const [x, y, w, h] = R[g]; r += `<rect x="${k * 16 + x}" y="${y}" width="${w}" height="${h}"/>`; } });
  const w = s.length * 16 - 4;
  return `<svg class="wp-seg" viewBox="0 0 ${w} 22" width="${Math.round(w * 1.1)}" height="24" fill="currentColor" aria-hidden="true">${r}</svg>`;
}
// six places (session 31). A module sits where it was put, gaps and all; one never moved takes the first
// free place, the lists first, then what needs a look. A changed value glows briefly; a tap opens the
// section's panel.
const STRIP_N = 6;
const WP_FIG = '<svg class="wp-fig" viewBox="0 0 10 16" fill="currentColor" aria-hidden="true"><rect x="3" y="0" width="4" height="4"/><rect x="2" y="5" width="6" height="6"/><rect x="2" y="11" width="2" height="5"/><rect x="6" y="11" width="2" height="5"/></svg>';
function stripPlaces(ws, mine) {                   // -> six of {key, w, who} or null
  const RANK = { alert: 0, warn: 1 }, rank = w => w.lists ? -1 : RANK[w.ok && w.data && w.data.state] ?? 2;
  const units = ws.map((w, i) => [w, i]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).flatMap(([w]) => {
    const who = w.ok && w.data && w.data.people;     // a box per player (s29)
    return Array.isArray(who) && who.length ? who.map((n, k) => ({ key: k ? w.id + '#' + k : w.id, w, who: n })) : [{ key: w.id, w }];
  });
  const at = Array(STRIP_N).fill(null), left = [];
  for (const u of units) { const n = mine[u.key]; if (Number.isInteger(n) && n >= 0 && n < STRIP_N && !at[n]) at[n] = u; else left.push(u); }
  for (const u of left) { const n = at.indexOf(null); if (n < 0) break; at[n] = u; }
  return at;
}
function widgetPin(raw) {
  const pin = $('widgetPin'); if (!pin) return;
  pin._raw = Array.isArray(raw) ? raw : [];
  if (pin._raw.length && typeof whatIs === 'function') setTimeout(whatIs, 0, 'widget');      // the first one ever explains itself (tour.js)
  if (pin._moving) return;                         // one is in the hand: drawn when it is let go
  const ws = [listsWidget(pin._raw), checksWidget(pin._raw), ...pin._raw.filter(w => w.part !== 'checklist')].filter(Boolean);
  const mine = (settings.stripSlots || {})[currentProject] || {};
  const key = JSON.stringify([mine, ws.map(w => [w.id, w.ok, w.data, w.about])]);
  if (key === pin._key) return;
  pin._key = key; pin.textContent = ''; pin.hidden = false; tipHide();   // a mouse still resting there brings it back
  const prev = pin._prev || {}; const seen = {}; const vals = {};
  for (const u of stripPlaces(ws, mine)) {
    if (!u) { const e = document.createElement('span'); e.className = 'wp-empty'; pin.append(e); continue; }
    const { w, who } = u, d = w.ok && w.data;
    const tok = document.createElement('button'); tok.type = 'button'; tok.className = 'wp-tok'; tok.setAttribute('aria-label', who || w.id);
    tok.dataset.state = d ? d.state : 'dim'; tok.dataset.key = u.key;
    if (who) {                                       // the name over the figure (s29)
      tok.classList.add('wp-person');
      const nm = document.createElement('small'); nm.textContent = who.slice(0, 7);
      tok.append(nm); tok.insertAdjacentHTML('beforeend', WP_FIG);
    } else if (d && d.dots != null) {                // one figure per player, one dim figure for nobody
      tok.innerHTML = `<span class="wp-figs">${d.dots ? WP_FIG.repeat(Math.min(d.dots, 12)) : WP_FIG}</span>`;
      if (!d.dots) tok.dataset.empty = '1';
    } else {
      tok.innerHTML = widgetSvg(d);
      if (d && d.value != null) {
        tok.insertAdjacentHTML('beforeend', widgetDigits(d.value));
        const was = (pin._vals || {})[w.id];
        if (typeof was === 'number' && was !== d.value) widgetCount(tok, was, d.value);
        vals[w.id] = d.value;
      }
      else if (d && d.cells) { const p = document.createElement('span'); p.className = 'wp-pic'; d.cells.forEach(c => { const i = document.createElement('i'); if (c) i.className = 'on'; p.append(i); }); tok.append(p); }
      else if (d && d.progress != null) { const b = document.createElement('span'); b.className = 'wp-bar'; const i = document.createElement('i'); i.style.width = Math.round(d.progress * 100) + '%'; b.append(i); tok.append(b); }
      else if (d && !w.lists) { const l = document.createElement('span'); l.className = 'wp-lamp'; tok.append(l); }   // up or down: a lamp
    }
    if (!who) {
      const v = d ? JSON.stringify([d.value, d.dots, d.progress, d.cells, d.state]) : '';
      seen[w.id] = v;
      if (w.id in prev && prev[w.id] !== v) tok.classList.add('wp-new');
    }
    if (w.lists) tok.id = w.checks ? 'checksBtn' : 'listsBtn';
    widgetPress(tok, w);
    pin.append(tok);
  }
  pin._prev = seen; pin._vals = vals;
  dropMark();                                     // redrawn while its panel is open: stay lit
}
// A changed number counts through the values between (the human, s29: "to reflect the magnitude"):
// a step of 1 is one flick, 100 runs longer; at most 24 frames and about a second.
function widgetCount(tok, from, to) {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const diff = Math.abs(to - from), frames = Math.min(24, Math.max(2, Math.round(diff) + 1));
  const ms = Math.min(1000, 180 + 260 * Math.log10(diff + 1)), each = ms / frames;
  let k = 0;
  const step = () => {
    if (!tok.isConnected) return;
    k++;
    const v = k >= frames ? to : Math.round(from + (to - from) * (k / frames));
    const seg = tok.querySelector('.wp-seg'); if (seg) seg.outerHTML = widgetDigits(v);
    if (k < frames) setTimeout(step, each);
  };
  const seg = tok.querySelector('.wp-seg'); if (seg) seg.outerHTML = widgetDigits(from);
  setTimeout(step, each);
}
// the strip's own quick poll: a widget whose file changed shows within a few seconds (s29), not at
// the next status poll (10 s)
if (!SELFTEST) setInterval(() => {
  if (document.visibilityState !== 'visible' || !token || !$('widgetPin')) return;
  fetchJSON('/api/widgets').then(j => { if (j && Array.isArray(j.widgets)) { widgetPin(j.widgets); workSign(j.working); } }).catch(() => {});
  if (pickerOpen) fetchJSON('/api/sessions?projects=1').then(j => {      // the open list: lamps, lines and numbers move, rows keep their places
    const by = new Map(((j && j.projects) || []).map(g => [g.name, g]));
    if (j) for (const h of document.querySelectorAll('#pickSessions .pick-proj')) { const g = by.get(h.querySelector('.pname').textContent); if (g) { h.querySelector('.plamp').toggleAttribute('data-busy', !!g.busy); projGlance(h, g); } }
  }).catch(() => {});
}, 3000);
// tap: the section's panel. Hold: pick it up; it follows the finger, the place under it lights, and letting
// go puts it there, swapping with whatever was in it. Each project keeps its own places on this device
// (the human, session 31). What a hold used to send is a button in the panel.
const STRIP_HOLD = 500;
// What a module is, without opening it (the human, session 31): a resting mouse shows its name and one line of
// status under it; held on the phone, its name rides above it, clear of the finger.
const TIP_WAIT = 250;
let tipT = 0;
function tipHide() { clearTimeout(tipT); const el = $('wpTip'); if (el) el.hidden = true; }
function tipShow(tok, w, held) {
  const el = $('wpTip'); if (!el || !tok.isConnected) return;
  const label = tok.getAttribute('aria-label') || w.id;
  const n = (k, one, many) => k + ' ' + (k === 1 ? one : many), d = w.ok && w.data;
  const todo = listsFor === currentProject && listsLast ? listsLast.todo.length : 0;
  const say = w.checks ? n(d.value, 'check', 'checks') + ' open.'
    : w.lists ? n(taskList.filter(t => !t.done).length, 'task', 'tasks') + ' open this session, ' + todo + ' to do in the project.'
    : d ? d.say || w.about || '' : 'No answer from its source just now.';
  el.textContent = '';
  const b = document.createElement('b'); b.textContent = w.checks ? 'Phone checks' : w.lists ? 'Lists' : label[0].toUpperCase() + label.slice(1);
  el.append(b); if (!held && say) { const s = document.createElement('span'); s.textContent = say; el.append(s); }
  el.hidden = false; tipPlace(tok, held);
}
function tipPlace(tok, held) {
  const el = $('wpTip'); if (!el || el.hidden) return;
  const r = tok.getBoundingClientRect(), wd = el.offsetWidth;
  el.style.left = Math.round(Math.max(8, Math.min(innerWidth - wd - 8, r.left + r.width / 2 - wd / 2))) + 'px';
  el.style.top = Math.round(held ? Math.max(4, r.top - el.offsetHeight - 6) : r.bottom + 6) + 'px';
}
function widgetPress(tok, w) {
  tok.dataset.drop = 'w:' + w.id;
  let t = 0, x0 = 0, y0 = 0, moving = false, from = 0, to = 0;
  const pin = $('widgetPin');
  const aim = n => { to = n; [...pin.children].forEach((e, i) => e.classList.toggle('wp-target', i === n && n !== from)); };
  const end = keep => {
    clearTimeout(t); if (!moving) return;
    tipHide();
    moving = false; pin._moving = false; tok.classList.remove('wp-move'); tok.style.transform = '';
    const there = to; aim(-1);
    if (keep && there !== from) {
      const mine = { ...((settings.stripSlots || {})[currentProject] || {}) };
      [...pin.children].forEach((e, i) => { if (e.dataset.key) mine[e.dataset.key] = i === from ? there : i === there ? from : i; });
      saveSettings({ stripSlots: { ...settings.stripSlots, [currentProject]: mine } });
    }
    pin._key = ''; setTimeout(() => widgetPin(pin._raw), 0);   // after the click this release makes
  };
  tok.addEventListener('pointerenter', e => {
    if (e.pointerType !== 'mouse' || e.buttons || dropId || pin._moving) return;
    clearTimeout(tipT); tipT = setTimeout(() => { if (!dropId && !pin._moving) tipShow(tok, w, false); }, TIP_WAIT);
  });
  tok.addEventListener('pointerleave', () => { if (!moving) tipHide(); });
  tok.addEventListener('pointerdown', e => {
    tipHide(); x0 = e.clientX; y0 = e.clientY; tok._held = false; clearTimeout(t);
    t = setTimeout(() => {
      moving = tok._held = true; pin._moving = true; from = to = [...pin.children].indexOf(tok);
      closeDrop(); buzz('tick'); tok.classList.add('wp-move'); tipShow(tok, w, true);
      try { tok.setPointerCapture(e.pointerId); } catch (err) {}
    }, STRIP_HOLD);
  });
  tok.addEventListener('pointermove', e => {
    if (!moving) { if (Math.hypot(e.clientX - x0, e.clientY - y0) > 10) clearTimeout(t); return; }
    const r = pin.getBoundingClientRect();
    tok.style.transform = `translateX(${Math.round(e.clientX - x0)}px)`; tipPlace(tok, true);
    aim(Math.max(0, Math.min(STRIP_N - 1, Math.floor((e.clientX - r.left) / r.width * STRIP_N))));
  });
  tok.addEventListener('pointerup', () => end(true));
  tok.addEventListener('pointercancel', () => end(false));
  tok.addEventListener('contextmenu', e => e.preventDefault());
  tok.onclick = () => { if (tok._held) { tok._held = false; return; } openDrop('w:' + w.id, tok, p => w.lists ? listsFill(p) : widgetFill(p, w)); };
}
function dropAct(p, act) {
  if (!act) return;
  const b = document.createElement('button'); b.type = 'button'; b.className = 'dl-act'; b.textContent = act;
  b.onclick = () => { closeDrop(); dispatch(JSON.stringify({ text: act }), 'application/json', act); };
  p.append(b);
}
function dropLine(p, text, cls) { const d = document.createElement('div'); d.className = 'dl-row' + (cls ? ' ' + cls : ''); d.textContent = text; p.append(d); return d; }
function widgetFill(p, w) {
  if (w.part === 'projector' || w.part === 'brightness') { const t = document.createElement('div'); t.className = 'ctl-tray'; t.append(tvDial(() => {}, w.part === 'brightness' ? 'brightness' : 'volume')); p.append(t); return; }
  const d = w.ok && w.data;
  dropLine(p, [w.about, d ? d.say : (w.why === 'not approved' ? "It isn't approved yet, so it shows nothing." : 'Its source gave no answer just now.')].filter(Boolean).join(' '));
  for (const t of (d && d.rows) || []) dropLine(p, t, 'dl-sub');
  dropAct(p, d && d.act);
}

// ---- one panel for every menu (session 31): it hangs under what was tapped, one is open at a
// time, and a tap outside, on the opener or on back closes it. Projects, settings and activity have
// their own sections; the strip's modules share #dropPanel, filled when opened.
let dropId = '';
function dropPlace(panel, under) {
  const b = under && under.getBoundingClientRect(), top = b ? Math.max(0, Math.round(b.bottom + 4)) : 8;
  panel.style.top = top + 'px'; panel.style.setProperty('--drop-top', top + 'px');
}
function dropOnly(keep) {
  if (keep !== 'sheet' && $('sheet') && !$('sheet').hidden) closeSheet();
  if (keep !== 'picker') closePicker();
  if (keep !== 'agents') closeAgents();
  if (keep !== 'drop') closeDrop();
  if (keep !== 'projset') closeProjSet();
}
// this project's own settings, beside its name (the human, session 31): the dials, model and effort, chat colour.
// The gear keeps what is the same everywhere.
let projSetOpen = false;
function openProjSet() {
  const p = $('projSheet'); if (!p) return;
  dropOnly('projset');
  p.hidden = false; projSetOpen = true; const sc = $('scrim'); if (sc) sc.hidden = false;
  $('projGear').setAttribute('aria-expanded', 'true');
  dropPlace(p, $('topBar')); popFrom(p, $('projGear'));
  loadPersona();
}
function closeProjSet() {
  const p = $('projSheet'); if (!p || !projSetOpen) return;
  popInto(p, $('projGear'));
  p.hidden = true; projSetOpen = false; $('projGear').setAttribute('aria-expanded', 'false');
  const sc = $('scrim'); if (sc && $('sheet').hidden && !pickerOpen && !agentOpen) sc.hidden = true;
}
{
  const b = $('projGear'); if (b) b.onclick = () => projSetOpen ? closeProjSet() : openProjSet();
  const sc = $('scrim'); if (sc) sc.addEventListener('click', closeProjSet);
}
function dropMark() {
  document.querySelectorAll('[data-drop]').forEach(e => e.setAttribute('aria-expanded', e.dataset.drop === dropId ? 'true' : 'false'));
}
function openDrop(id, from, fill) {
  const p = $('dropPanel'); if (!p) return;
  if (dropId === id) { closeDrop(); return; }
  dropOnly('');
  p.textContent = ''; p.scrollTop = 0; p.hidden = false; dropId = id;
  const sc = $('scrim'); if (sc) sc.hidden = false;
  dropPlace(p, from.closest('#widgetPin, header') || from);
  fill(p); dropMark(); popFrom(p, from);
}
function closeDrop() {
  const p = $('dropPanel'); if (!p || !dropId) return;
  popInto(p, [...document.querySelectorAll('[data-drop]')].find(e => e.dataset.drop === dropId));
  p.hidden = true; dropId = ''; dropMark();
  const sc = $('scrim'); if (sc && $('sheet').hidden && !pickerOpen && !agentOpen) sc.hidden = true;
}
{ const sc = $('scrim'); if (sc) sc.addEventListener('click', closeDrop); }

// ---- the lists (session 31): this session's tasks, the project's to-do and its phone checks, in one
// panel behind the strip's first section. Tasks come with taskPoll, the other two from /api/lists.
let taskList = [], listsLast = null, listsFor = '', listsOf = null, listsAt = 0;
const LISTS_SVG = '<path d="M9 6h11M9 12h11M9 18h11"/><path d="M4 6h1M4 12h1M4 18h1"/>';
function listsWidget(raw) {                        // its action is the checklist's own
  const data = { svg: LISTS_SVG, state: 'ok' };
  // what is left to do: this session's open tasks and the project's to-do
  const owed = taskList.filter(t => !t.done).length + (listsFor === currentProject && listsLast ? listsLast.todo.length : 0);
  if (owed) data.value = owed;
  return { id: 'lists', lists: true, ok: true, data };
}
// the phone checks still open, a module of their own (the human, session 31); its action is the checklist's
const CHECKS_SVG = '<rect x="4" y="4" width="16" height="16"/><path d="M8 12l3 3 5-6"/>';
function checksWidget(raw) {
  const n = listsFor === currentProject && listsLast ? listsLast.checks_n : 0; if (!n) return null;
  const cl = raw.filter(w => w.part === 'checklist' && w.ok && w.data).map(w => w.data);
  const data = { svg: CHECKS_SVG, state: cl.some(d => d.state !== 'ok') ? 'warn' : 'ok', value: n };
  const act = cl.map(d => d.act).filter(Boolean).pop(); if (act) data.act = act;
  return { id: 'phonechecks', lists: true, checks: true, ok: true, data };
}
const LISTS_KEY = 'comms.listboxes';
function listsOpen() { try { const v = JSON.parse(localStorage.getItem(LISTS_KEY) || 'null'); if (Array.isArray(v)) return v; } catch (e) {} return ['session', 'todo']; }
function listsBox(p, id, name, count, acc) {
  const b = document.createElement('details'); b.className = 'set-box'; b.dataset.list = id;
  b.open = acc ? accOpen[acc] === id : listsOpen().includes(id);
  const s = document.createElement('summary'); s.textContent = name;
  const n = document.createElement('span'); n.className = 'set-now'; n.textContent = count; s.append(n); b.append(s);
  s.addEventListener('click', () => setTimeout(() => {   // the person's own fold only: a redraw never writes it
    if (acc) {                                           // groups of one list: opening one folds the last
      accOpen[acc] = b.open ? id : '';
      if (b.open) p.querySelectorAll('details[data-list]').forEach(o => { if (o !== b && o._acc === acc) o.open = false; });
      return;
    }
    const set = new Set(listsOpen()); if (b.open) set.add(id); else set.delete(id);
    try { localStorage.setItem(LISTS_KEY, JSON.stringify([...set])); } catch (e) {}
  }, 0));
  b._acc = acc; p.append(b); return b;
}
// No long list anywhere (the human, session 31): more than five lines fold into named groups, and a group
// shows five at a time. A group of one joins Other. Every list in the app goes through these two.
const LIST_BATCH = 5;
const accOpen = {}, batchAt = {};
function listGroups(items) {                       // -> [[name, items]]; one nameless group when it is short
  if (items.length <= LIST_BATCH) return [['', items]];
  const by = new Map(); for (const t of items) { const g = t.group || 'Other'; by.set(g, [...(by.get(g) || []), t]); }
  const out = [], other = [];
  for (const [g, ts] of by) if (g === 'Other' || ts.length < 2 && g !== 'Bugs') other.push(...ts); else out.push([g, ts]);
  if (other.length) out.push(['Other', other]);
  return out.length > 1 ? out : [['', items]];
}
function listBatch(host, key, items, draw) {       // five lines, and a button that turns to the next five
  const box = document.createElement('div'); box.className = 'batch'; host.append(box);
  const pages = Math.ceil(items.length / LIST_BATCH);
  const page = () => {
    const at = batchAt[key] = Math.min(batchAt[key] || 0, Math.max(0, pages - 1)); box.textContent = '';
    for (const t of items.slice(at * LIST_BATCH, (at + 1) * LIST_BATCH)) draw(box, t);
    if (pages < 2) return;
    const b = document.createElement('button'); b.type = 'button'; b.className = 'dl-next';
    b.textContent = (at * LIST_BATCH + 1) + ' to ' + Math.min(items.length, (at + 1) * LIST_BATCH) + ' of ' + items.length;
    b.setAttribute('aria-label', b.textContent + ', next'); b.onclick = () => { buzz('tick'); batchAt[key] = (at + 1) % pages; page(); };
    box.append(b);
  };
  page();
}
// one line: a box when it can be ticked, its details under it on a tap
function listsRow(b, t, tick, drop) {
  const row = document.createElement('div'); row.className = 'tp-row' + (t.done ? ' done' : t.doing ? ' doing' : t.failed ? ' failed' : '');
  if (tick) {
    const box = document.createElement('button'); box.type = 'button'; box.className = 'tp-box'; box.setAttribute('aria-label', 'done');
    box.onclick = () => { t.done = !t.done; row.classList.toggle('done', t.done); buzz('tick'); tick(t); };
    row.append(box);
  }
  const body = document.createElement('div'); body.className = 'tp-send';
  const tx = document.createElement('div'); tx.className = 'tp-text'; tx.textContent = t.text;
  const mo = document.createElement('div'); mo.className = 'tp-more'; mo.textContent = t.more || '';
  body.append(tx);
  if (t.do) for (const [k, v] of [['do', t.do], ['see', t.see]]) {   // a check says what to do and what you should see
    const l = document.createElement('div'); l.className = 'tp-' + k; l.textContent = v; body.append(l);
  } else body.append(mo);
  if (t.blocked) { const l = document.createElement('div'); l.className = 'tp-wait'; l.textContent = 'Waits for ' + t.blocked; body.append(l); }
  const more = () => { if (t.more && !t.do) row.classList.toggle('more'); };
  if (drop) { body.setAttribute('data-hold', ''); body._tap = more; body._holdDone = () => { row.classList.add('going'); drop(t); }; }
  else body.onclick = more;
  row.append(body); b.append(row);
}
function listsDraw(p) {
  if (dropId === 'w:phonechecks') { checksDraw(p); return; }
  const top = p.scrollTop, opened = new Set([...p.querySelectorAll('.tp-row.more .tp-text')].map(x => x.textContent));
  p.textContent = '';
  const L = listsFor === currentProject ? listsLast : null;
  if (taskList.length) {
    const b = listsBox(p, 'session', 'This session', taskList.filter(t => t.done).length + ' of ' + taskList.length);
    const ts = taskList.length > LIST_BATCH ? [...taskList].sort((x, y) => !!x.done - !!y.done) : taskList;   // a long one: what is left first
    // hold a line: it comes out of the batch (the human, s29)
    listBatch(b, 'session', ts, (h, t) => listsRow(h, t, t => taskTick(taskList.indexOf(t), t.done), t =>
      fetchJSON('/api/tasks', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ drop: taskList.indexOf(t) }) })
        .catch(() => null).then(() => { taskKey = ''; taskPoll(); })));
  }
  if (L && L.todo.length) {
    const gs = listGroups(L.todo);
    if (gs.length < 2) listBatch(listsBox(p, 'todo', 'Project to do', L.todo.length), 'todo', L.todo, (h, t) => listsRow(h, t));
    else {
      if (!gs.some(([g]) => accOpen.todo === 'todo:' + g) && accOpen.todo !== '') accOpen.todo = 'todo:' + gs[0][0];
      for (const [g, ts] of gs) listBatch(listsBox(p, 'todo:' + g, g, ts.length, 'todo'), 'todo:' + g, ts, (h, t) => listsRow(h, t));
    }
  }
  if (!p.children.length) dropLine(p, L ? 'Nothing on any list here.' : '…');
  p.querySelectorAll('.tp-row').forEach(r => { if (opened.has(r.querySelector('.tp-text').textContent)) r.classList.add('more'); });
  p.scrollTop = top;
}
// a run: one thing to do that settles several checks; a tap shows them
let runOpen = '';
function runRow(host, r) {
  const d = document.createElement('div'); d.className = 'run';
  const b = document.createElement('button'); b.type = 'button'; b.className = 'run-h';
  const nm = document.createElement('span'); nm.textContent = r.name[0].toUpperCase() + r.name.slice(1);
  const n = document.createElement('small'); n.textContent = 'settles ' + r.list.length; b.append(nm, n);
  const box = document.createElement('div'); box.className = 'run-list'; d.append(b, box); host.append(d);
  const paint = () => { const on = runOpen === r.name; b.setAttribute('aria-expanded', on); box.textContent = ''; box.hidden = !on; if (on) listBatch(box, 'run:' + r.name, r.list, (h, t) => listsRow(h, t, checkTick)); };
  d._paint = paint; paint();
  b.onclick = () => { buzz('tick'); runOpen = runOpen === r.name ? '' : r.name; b.closest('#dropPanel').querySelectorAll('.run').forEach(x => x._paint()); };
}
function checksDraw(p) {
  const top = p.scrollTop, opened = new Set([...p.querySelectorAll('.tp-row.more .tp-text')].map(x => x.textContent));
  p.textContent = '';
  const L = listsFor === currentProject ? listsLast : null;
  const all = (L && L.checks) || [], one = (h, t) => listsRow(h, t, checkTick);
  if (all.length <= LIST_BATCH) for (const t of all) one(p, t);
  else if (all.some(t => t.p)) {                    // ranked: what matters most first, and one action settles a whole run
    const by = [['New', all.filter(t => !t.p)], ...['First', 'Next', 'Later'].map((g, i) => [g, all.filter(t => t.p === i + 1)])].filter(([, ts]) => ts.length);
    if (accOpen.checks !== '' && !by.some(([g]) => accOpen.checks === 'c:' + g)) accOpen.checks = 'c:' + (by.find(([g]) => g !== 'New') || by[0])[0];
    for (const [g, ts] of by) {
      const runs = new Map(), steps = [];
      for (const t of ts) if (t.run) runs.set(t.run, [...(runs.get(t.run) || []), t]); else steps.push(t);
      for (const [r, rs] of runs) if (rs.length < 2) { steps.push(...rs); runs.delete(r); }
      steps.unshift(...[...runs].sort((x, y) => y[1].length - x[1].length).map(([name, list]) => ({ name, list })));   // what settles the most comes first
      listBatch(listsBox(p, 'c:' + g, g, ts.length, 'checks'), 'c:' + g, steps, (h, t) => t.list ? runRow(h, t) : one(h, t));
    }
  } else {                                         // the newest five, then the rest by group
    if (accOpen.checks === undefined) accOpen.checks = 'c:Newest';
    for (const [g, ts] of [['Newest', all.slice(0, LIST_BATCH)], ...listGroups(all.slice(LIST_BATCH)).map(([g, ts]) => [g || 'Earlier', ts])])
      listBatch(listsBox(p, 'c:' + g, g, ts.length, 'checks'), 'c:' + g, ts, one);
  }
  const w = checksWidget($('widgetPin')._raw || []); if (w) dropAct(p, w.data.act);
  if (!p.children.length) dropLine(p, L ? 'No checks open here.' : '…');
  p.querySelectorAll('.tp-row').forEach(r => { if (opened.has(r.querySelector('.tp-text').textContent)) r.classList.add('more'); });
  p.scrollTop = top;
}
async function checkTick(t) {
  if (listsLast) { listsLast.checks_n = Math.max(0, listsLast.checks_n + (t.done ? -1 : 1)); widgetPin($('widgetPin')._raw); }   // the count moves with the tick
  const j = await fetchJSON('/api/lists', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key: t.key, done: t.done }) }).catch(() => null);
  if (!j) { setStatus('that check did not save'); listsPull(); }   // the list as it really is
}
async function listsPull() {
  const of = currentProject; listsAt = Date.now(); listsOf = of;
  const j = await fetchJSON('/api/lists').catch(() => null);
  if (!j || of !== currentProject || !Array.isArray(j.todo)) return;
  listsLast = j; listsFor = of; if (dropId === 'w:lists' || dropId === 'w:phonechecks') listsDraw($('dropPanel'));
  if ($('widgetPin')._raw) widgetPin($('widgetPin')._raw);
}
// the strip's count needs the to-do without the panel open: read on a new project and every half minute
function listsFresh() { if (listsOf !== currentProject || Date.now() - listsAt > 30000) listsPull(); }
function listsFill(p) { listsDraw(p); listsPull(); taskPoll(); }

function renderStatusline(sl, drop, extra, day) {
  const el = $('statusline'); if (!el) return;
  el.textContent = '';
  // the model, the project (named in the header already) and the git branch ("master*": desk
  // detail, not phone detail) are left out — the phone line is meters
  const skip = p => /^claude-|^(opus|sonnet|haiku|fable)\b/i.test(p) || (drop || []).includes(p)
    || /^[\w.\/-]+\*?$/.test(p);
  // "ctx: [████░░] 43% 426k/1000k" → a meter row: label, bar, percent, detail — in a grid so
  // every bar starts and ends on the same columns. Closed: one line of percentages.
  const parts = String(sl || '').split('│').map(x => x.trim()).filter(Boolean).filter(p => !skip(p));
  const meters = [], rest = [];
  for (const p of parts) {
    const m = /^([\w ]+?):\s*\[([^\]]*)\]\s*(\d+%)\s*(.*)$/.exec(p);
    if (m) meters.push({ k: m[1], bar: m[2], pct: m[3], more: m[4].replace(/\s{2,}/g, ' ') }); else rest.push(p.replace(/\s{2,}/g, ' '));
  }
  // native meters: a short label, a thin bar filled to the percent, the number. Closed: ctx.
  // A tap adds 5h, the next shows them all, the third folds back to ctx (session 26, 31; three steps since v502).
  const grid = document.createElement('div'); grid.className = 'sl-grid';
  if (day != null) {                          // today's share of the week, just above the week
    const at = meters.findIndex(x => /^week$/i.test(x.k));
    meters.splice(at < 0 ? meters.length : at, 0, { k: 'day', pct: day + '%', day: true });
  }
  for (const x of meters) grid.appendChild(meterRow(x));
  el.appendChild(grid);
  const use = $('actUse');                                 // the same meters, all of them, at the foot of the activity panel
  if (use) { const g = document.createElement('div'); g.className = 'sl-grid'; for (const x of meters) g.append(meterRow(x.k === 'ctx' ? { ...x, k: 'context' } : x)); use.replaceChildren(...(meters.length ? [secHead('Usage'), g] : [])); if (meters.length > 1) secFold(use.firstChild, false, meterNext); g.onclick = meterNext; }
  paintMeterView();
}
function meterRow(x) {
    const p = Math.max(0, Math.min(100, parseInt(x.pct, 10) || 0));
    const row = document.createElement('div'); row.className = 'sl-row';
    row.dataset.level = p >= 90 ? 'alarm' : p >= 75 ? 'hot' : '';
    const k = document.createElement('span'); k.className = 'sl-k'; k.textContent = x.k;
    const bar = segBar(); bar.classList.add('sl-bar'); segSet(bar, p / 100, false);
    const n = document.createElement('span'); n.className = 'sl-pct'; n.textContent = x.shown || (p + '%');
    if (x.title) row.title = x.title;
    if (x.k === 'local') { row.dataset.level = ''; row.classList.add('sl-saved'); }   // more is good here
    if (x.day) {                              // red past 100%, deeper the further over; the real number shows
      const raw = parseInt(x.pct, 10) || 0;
      row.dataset.level = raw > 100 ? 'over' : '';
      row.style.setProperty('--over', Math.min(100, Math.max(0, raw - 100)) + '%');
      n.textContent = raw + '%';
    }
    row.append(k, bar, n);
    return row;
}
let meterView = 0; try { meterView = +localStorage.getItem('comms.slView') || 0; } catch (e) {}
function paintMeterView() {
  for (const host of [$('statusline'), $('actUse')]) {     // one view for both places, kept on this phone
    const rows = host ? host.querySelectorAll('.sl-row') : [], step = meterView % Math.min(3, rows.length || 1), band = host && host.querySelector('.sec');
    rows.forEach((r, i) => { r.hidden = step < 2 && i > step; });
    if (band) band.setAttribute('aria-expanded', String(step === Math.min(3, rows.length) - 1));
  }
}
function meterNext() {
  meterView = (meterView + 1) % Math.min(3, document.querySelectorAll('#statusline .sl-row').length || 1); paintMeterView();
  try { localStorage.setItem('comms.slView', String(meterView)); } catch (e) {}
}
{
  const el = $('statusline');
  if (el) el.addEventListener('click', meterNext);
}
let currentEffort = 'default', currentProject = '';
// A project switch swaps the whole chat: the old project's turns leave the screen, the new
// project's own conversation (its desk session, resumed) is loaded in their place, and a
// marker says where you pick up. Whichever way the switch came (picker, voice verb, a new
// project, another device), the status poll is what notices it — so it happens only here.
let shownProject = '';
// Each project's chat wears its own phosphor, so a glance says where you are. A stable hash of
// the name picks one of five tubes; "computer" keeps the amber it was built in. This is only the
// "auto" choice of the Chat colour (settings → Display, stored per project, settings.js
// applyChatColor), and it tints the chat log alone (#log[data-chat]) — the Screen colour is the
// app's and a project never changes it.
const PROJECT_HUES = ['amber', 'green', 'cyan', 'blue', 'magenta'];   // order is the hash's: keep it
// the same phosphors as app.css #log[data-chat=…], for the picker's project rows
const ROW_HEX = { amber: '#ffb347', green: '#5cff7a', white: '#e8e8e8', black: '#9a9a9a' };   // black's row mark is grey: black on a dark panel would vanish
function projectHue(name) {
  const n = String(name || '').trim().toLowerCase();
  if (!n || n === 'konputer' || n === 'computer') return 'amber';
  let h = 2166136261;                                      // FNV-1a: same name, same tube, every device
  for (let i = 0; i < n.length; i++) { h ^= n.charCodeAt(i); h = Math.imul(h, 16777619) >>> 0; }
  return PROJECT_HUES[h % PROJECT_HUES.length];
}
function projectSeen(name) {
  if (!name || name === shownProject) return;
  const first = !shownProject; shownProject = name;
  setTabProject(name);                                   // this tab's project (s29)
  try {                                                  // the address says the project: /konputer (s29)
    const at = location.pathname.replace(/^\/+|\/+$/g, '');
    if (!at || (!at.includes('/') && !at.includes('.'))) history.replaceState(null, '', '/' + encodeURIComponent(name) + location.search + location.hash);
  } catch (e) {}
  document.body.dataset.project = name; workSign(false);
  if (typeof filesEl !== 'undefined' && filesEl) closeFiles();       // another project's files
  applyChatColor();                        // this project's chat colour
  if (first) { powerRestore(); actRestore(); return; }    // the launch itself is not a switch — but a sealed session's strip, or a dark screen, comes back
  if (Date.now() - spokenSwitchAt > 6000) quiet();   // the old project stops talking; a spoken "Now on X" is let finish
  if (powerOn()) bootNext = false;         // another project: its screen is on, nothing to boot
  sdForget(); wrapping = false; thinkEl = null; logWipe(); lastRenderedReply = ''; olderReset();
  actRestore();
  loadHistory(true, 12).then(() => {
    if (shownProject !== name) return;              // switched again while loading
    const m = bubble('proj-mark', name); m.setAttribute('role', 'separator');
    m.dataset.resumed = logEl.children.length > 1 ? '1' : '0';
  });
}

// ---- status: the shell's line, the chat's name, the desk -----------------------
// /api/status is the newer server's; a 404 or a dead server leaves the fields as they were.
async function refreshStatus() {
  if (!token) return null;
  const asked = tabProject();             // the project this answer will be about
  let j;
  try {
    const r = await fetch('/api/status', { headers: { 'X-Voice-Token': token }, cache: 'no-store' });
    if (!r.ok) return null;
    j = await r.json();
  } catch (e) { return null; }
  if (tabProject() !== asked) return refreshStatus();   // you switched while it was on its way: a late answer never moves you back (session 32)
  try {
    const sl = typeof j.statusline === 'string' ? j.statusline : (j.text || '');
    currentEffort = j.effort || 'default'; currentProject = j.project || '';
    currentRouter = j.router || 'claude'; currentLocalModel = j.local_model || ''; localModels = j.local_models || []; modelSlots = j.slots || null; modelShelf = j.shelf || {}; quickModel = j.quick_model || currentLocalModel; cloudProvider = j.cloud_provider || 'claude'; cloudLabel = j.cloud_label || '';
    let slText = sl;
    if (cloudProvider !== 'claude') {      // Gemini / Groq answer: their own meters, not Claude's (session 20)
      const cm = j.cloud_meters && j.cloud_meters.length ? j.cloud_meters : [{ k: 'ctx', pct: 0, shown: 'no turn yet' }];
      slText = cm.map(x => x.k + ': [' + '#'.repeat(Math.round(x.pct / 10)) + '] ' + x.pct + '% ' + (x.shown || '')).join(' \u2502 ');
    }
    renderStatusline(slText, [j.project, (j.project_dir || '').split('/').pop()].filter(Boolean), [savedMeter(j.local_saved)], cloudProvider === 'claude' ? j.day : null);
    widgetPin(j.widgets); listsFresh();
    setText('projName', j.project || 'konputer');
    projectSeen(j.project || 'konputer');
    renderModelRow(j); lastModelId = (j.model && j.model.id) || ''; workSign(j.working);
    tubeFacts = { boot: j.boot, model: j.voice_model, effort: currentEffort, local: currentLocalModel };
    contextWatch(j.session || '', j.context || {}, j.rate_limits || null);
    setText('chatName', j.name || j.ai_title || '');
    setText('connName', [j.name, j.ai_title].filter(Boolean).join(' · ') || '-');
    setText('connDesk', j.desk && j.desk.attached ? 'attached at the desk' : 'phone thread');
    if (j.target !== undefined) pickerTarget = j.target;
    if (j.persona && typeof paintPersona === 'function') paintPersona(j.persona);   // a voice "humor 75" moves the slider
  } catch (e) {}
  if (outbox.length && !inFlight) setTimeout(outboxFlush, 0);   // the server answers again: send what waited
  return j;
}

// The desk's own turns: anything typed at the keyboard moves the session file, and the
// status poll carries its stamp. A moved stamp reloads the chat, unless the phone is mid-turn
// or reading aloud (its own turn reloads it at the end anyway). A NEW session while the screen
// is dark means the desk already booted one: the screen comes on, and nothing boots twice.
let feedSeen = null, feedSid = null, feedBusy = false, feedDrawn = '', flushedAt = 0;
// asked often because it is cheap: one stamp. The chat is only redrawn when its words changed
async function feedTick() {
  if (!token || feedBusy || inFlight || document.visibilityState !== 'visible') return;
  feedBusy = true;
  const gate = new AbortController(), gateT = setTimeout(() => gate.abort(), 8000);   // a hung poll must not stop the feed
  try {
    const j = await fetchJSON('/api/feed', { signal: gate.signal });
    if (j) {
      await feedFollow(j);
      // the server answers: nothing may stay waiting
      if (!inFlight && pending.length && !freePoll) drainQueue();
      if (outbox.length && Date.now() - flushedAt > 4000) { flushedAt = Date.now(); outboxFlush(); }
    }
  } catch (e) {}
  clearTimeout(gateT);
  feedBusy = false;
}
if (!SELFTEST) setInterval(feedTick, 1500);
async function feedFollow(j) {
  if (typeof j.feed !== 'string') return;              // an older server: no stamp, no follow
  const sid = j.session || '';
  const dark = document.body.dataset.power === 'off';
  if (feedSeen === null && !dark) { feedSeen = j.feed; feedSid = sid; return; }   // page load already drew it
  if (j.feed === feedSeen) return;
  if (inFlight || (typeof Reader !== 'undefined' && Reader.busy())) return;   // try again next poll
  feedSeen = j.feed; feedSid = sid;
  if (dark) {
    // dark = a session was cleared. Wake only for a session that the desk has really started
    // (it has a human turn after the clear), never for the empty one /clear leaves behind
    let w = null; try { w = JSON.parse(localStorage.getItem('comms.power') || 'null'); } catch (e) {}
    if (!sid || (w && w.sid === sid)) return;
    let d = null; try { d = await fetchJSON('/api/transcript'); } catch (e) { return; }
    const since = (w && w.at) ? w.at / 1000 : 0;
    if (!(d && d.turns || []).some(t => t.who === 'user' && (!t.t || t.t > since))) return;
    powerOn(); bootNext = false;
  }
  // the session file also moves on tool calls and thinking: redraw only when the chat changed
  let now = null; try { now = await fetchJSON('/api/transcript'); } catch (e) { feedSeen = ''; return; }
  const sig = JSON.stringify((now && now.turns || []).slice(-20).map(t => [t.who, t.text]));
  if (sig === feedDrawn) return;
  feedDrawn = sig;
  loadHistory(true, 80);
}

// ---- the picker: which chat, which model ----------------------------------------
// The chat name in the header opens a panel: the desk's open chat and the recent sessions
// on top, the five model names below. Both lists come from the newer server; a 404 leaves
// them empty and the panel says so, nothing else changes.
let pickerTarget = null, pickerOpen = false;
async function fetchJSON(path, init) {
  const opts = Object.assign({ cache: 'no-store' }, init || {});
  opts.headers = Object.assign({ 'X-Voice-Token': token }, opts.headers || {});
  const r = await fetch(path, opts);
  if (r.status === 401) unpaired = true; else if (r.ok) unpaired = false;
  if (!r.ok) return null;
  return r.json();
}
let unpaired = false;   // the server said 401: this browser has no token, so the lists say that, not "empty" (s30)
function relTime(iso) {
  if (!iso) return '';
  const t = typeof iso === 'number' ? iso * (iso < 1e12 ? 1000 : 1) : Date.parse(iso);
  if (!t) return '';
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 60) return 'now';
  if (s < 3600) return Math.round(s / 60) + 'm';
  if (s < 86400) return Math.round(s / 3600) + 'h';
  return Math.round(s / 86400) + 'd';
}
// konputer itself is no favourite: always first, a trunk with its branches where the others have a star (v488)
const ROOT_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="8.5" y="3" width="7" height="6"/><path d="M12 9v4M5 17v-4h14v4M12 13v4"/><path d="M3.5 17h3v3h-3zM10.5 17h3v3h-3zM17.5 17h3v3h-3z"/></svg>';
const STAR_SVG = '<svg class="star" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 3l2.6 5.6 6.1.7-4.5 4.2 1.2 6L12 16.6 6.6 19.5l1.2-6L3.3 9.3l6.1-.7z"/></svg>';
// One row per project (session 31): a lamp in its chat colour, lit while its session runs, the name, when it
// was last used, a star. Tap the row: go there. Hold it: its brains, colour and Remove (projPanel).
const PROJ_FIND = 8;                    // more rows than this and the find box is always there
let projFind = false, projOld = -1;     // projOld: which five of the older ones show, -1 folded
function renderSessions(projects) {
  const box = $('pickSessions'); if (!box) return;
  box.textContent = '';
  const form = $('projNew'), more = $('projMore'), long = projects.length > PROJ_FIND || projFind;
  if (form) form.hidden = !long; if (more) more.hidden = long;
  if (!projects.length) { const e = document.createElement('div'); e.className = 'pick-empty'; e.textContent = unpaired ? 'not paired · open a pairing link from konputer' : 'no projects listed'; box.appendChild(e); return; }
  const key = g => String(g.name).toLowerCase(), isFav = g => (settings.favs || []).includes(key(g));
  const asks = g => g.kind === 'asks';       // a project waiting for an answer comes first, then the stars, then the last used
  const groups = [...projects].sort((a, b) => !!b.root - !!a.root || asks(b) - asks(a) || isFav(b) - isFav(a) || (b.used || 0) - (a.used || 0));
  for (const g of groups) {
    const h = document.createElement('div');
    h.className = 'pick-proj'; h.tabIndex = 0; h.setAttribute('role', 'button');
    if (g.current) h.dataset.current = '1';
    if (g.root) h.dataset.root = '1';
    h.style.setProperty('--row', ROW_HEX[chatOf(key(g))]);   // the row wears the project's chat colour
    const lamp = document.createElement('span'); lamp.className = 'plamp'; if (g.live) lamp.dataset.on = '1'; if (g.busy) lamp.dataset.busy = '1';
    const nm = document.createElement('span'); nm.className = 'pname'; nm.textContent = g.name;
    const ct = document.createElement('span'); ct.className = 'pcount'; ct.textContent = relTime(g.used);
    const st = document.createElement('button'); st.type = 'button'; st.className = 'fav-btn'; st.innerHTML = STAR_SVG;
    const mark = () => { st.classList.toggle('on', isFav(g)); st.setAttribute('aria-label', isFav(g) ? 'unpin' : 'pin to the top'); st.setAttribute('aria-pressed', isFav(g) ? 'true' : 'false'); };
    st.onclick = e => { e.stopPropagation(); buzz('tick'); const f = (settings.favs || []).filter(x => x !== key(g)); if (!isFav(g)) f.unshift(key(g)); saveSettings({ favs: f }); mark(); favsPush(f).then(loadPicker); };   // pushed first, or the pull brings the old list back
    const ln = document.createElement('span'), n = document.createElement('span');
    ln.className = 'pline'; n.className = 'pleft';
    mark();
    const root = document.createElement('span'); root.className = 'root-mark'; root.title = 'the root, every project lives in it'; root.innerHTML = ROOT_SVG;
    h.append(lamp, nm, n, ct, g.root ? root : st, ln); projGlance(h, g); box.appendChild(h);
    let held = null, fired = false; h._panel = () => projPanel(h, g);
    h.addEventListener('pointerdown', e => { if (e.target.closest('.fav-btn')) return; fired = false; held = setTimeout(() => { fired = true; projPanel(h, g); }, 400); });   // shorter (the human, session 17)
    for (const ev of ['pointerup', 'pointerleave', 'pointercancel']) h.addEventListener(ev, () => clearTimeout(held));
    h.addEventListener('contextmenu', e => e.preventDefault());
    h.onclick = () => { if (fired) return; if (g.current) closePicker(); else chooseSession('desk', g.name); };
    h.onkeydown = e => { if (e.target === h && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); h.click(); } };
  }
  const rows = [...box.children], old = groups.length > LIST_BATCH
    ? groups.map((g, i) => [g, rows[i]]).filter(([g]) => !g.root && !isFav(g) && !asks(g)).slice(LIST_BATCH).filter(([g]) => !g.current).map(x => x[1]) : [];
  if (old.length > 1) {                            // starred and the last five used stay; the rest folds into one line
    old.forEach((r, i) => { r.dataset.old = i; box.append(r); });
    const b = document.createElement('button'); b.type = 'button'; b.className = 'dl-next'; b.id = 'projOlder';
    b.onclick = () => { buzz('tick'); box.querySelectorAll('.proj-cust').forEach(x => x.remove()); projOld = (projOld + 1) * LIST_BATCH >= old.length ? -1 : projOld + 1; projFilter(); };
    box.append(b);
  } else projOld = -1;
  projFilter();                               // a re-render keeps what the box is searching for
}
// The glance (session 31): what the project asks, does or has next, and how many to-dos are left.
const GLANCE = { asks: 'Asks: ', working: 'Working: ', next: 'Next: ' };
function projGlance(row, g) {
  const ln = row.querySelector('.pline'), n = row.querySelector('.pleft'), t = GLANCE[g.kind] && g.line ? GLANCE[g.kind] + g.line : '';
  if (ln.textContent !== t) ln.textContent = t;
  ln.hidden = !t; ln.dataset.kind = g.kind || '';
  n.textContent = g.left || ''; n.hidden = !g.left; n.title = g.left ? g.left + ' to do' : '';
}
// One box for both: typing filters the project rows; the button says what Enter will do —
// Go to the one matching project (or the exact name), or Create a new one with that name.
function projMatch() {
  const q = ($('projNewName') ? $('projNewName').value : '').trim().toLowerCase();
  const rows = [...document.querySelectorAll('#pickSessions .pick-proj')];
  const name = r => (r.querySelector('.pname') || r).textContent.trim().toLowerCase();
  const hits = q ? rows.filter(r => name(r).includes(q)) : rows;
  const exact = q ? rows.find(r => name(r) === q) : null;
  return { q, rows, hits, go: exact || (q && hits.length === 1 ? hits[0] : null) };
}
function projFilter() {
  const { q, rows, hits, go } = projMatch();
  const old = rows.filter(r => r.dataset.old), more = $('projOlder'), from = projOld * LIST_BATCH;
  for (const r of rows) r.hidden = q ? !hits.includes(r) : !!r.dataset.old && (projOld < 0 || +r.dataset.old < from || +r.dataset.old >= from + LIST_BATCH);
  if (more) { more.hidden = !!q; more.textContent = projOld < 0 ? old.length + ' older projects' : (from + 1) + ' to ' + Math.min(old.length, from + LIST_BATCH) + ' of ' + old.length + ' older'; }
  const b = $('projGo'); if (b) b.textContent = go ? 'Go' : 'Create';
  const m = $('projMsg');
  if (m && q && !hits.length) { m.hidden = false; m.textContent = 'no project called that, Create makes ' + q; }
  else if (m && m.dataset.kind !== 'result') m.hidden = true;
}
const EFFORTS = ['default', 'low', 'medium', 'high', 'xhigh', 'max'];
// A dial with named stops. It moves its word while dragged and applies when let go.
function stopDial(el, names, now, pick) {
  if (!el || el._drag || !names.length) return;
  const show = word => {
    el.style.setProperty('--fill', (names.length > 1 ? +el.value / (names.length - 1) * 100 : 0) + '%');
    const v = el.parentNode.querySelector('.pval'); if (v) v.textContent = word;
  };
  const word = n => n === 'default' ? 'Auto' : n[0].toUpperCase() + n.slice(1);
  const at = names.indexOf(now);
  el.max = names.length - 1; el.value = Math.max(0, at); show(at < 0 ? '?' : word(now));
  el.onpointerdown = () => { el._drag = true; };
  el.onpointercancel = () => { el._drag = false; };
  el.oninput = () => show(word(names[+el.value]));
  el.onchange = () => { el._drag = false; const n = names[+el.value]; if (n !== now) { buzz('tick'); pick(n); } };
}
// A local answer carries its tag and an "ask Claude" button: one tap resends the same
// question to Claude, with what the local model said attached by the server.
// Every reply names the model that wrote it, in the bubble's corner tag.
let currentClaudeModel = '', nextWho = null;
const MODEL_KINDS = ['desk', 'session', 'side', 'side-local', 'local', 'queued', 'claude'];
const _LOCALK = ['local', 'side-local'];
// the corner tag names the model that wrote the reply (from the desk's transcript), else 'claude'
function markOther(el, name) { el.dataset.src = 'cloud'; el.dataset.model = String(name || 'cloud').split(':')[0]; }      // another AI's own name
function markClaude(el, model) { el.dataset.src = 'claude'; el.dataset.model = !model || /^claude\b/i.test(model) ? model || 'claude' : 'claude · ' + model; }   // provider, then model
function markLocal(el) {
  el.dataset.src = 'local';
  el.dataset.model = 'local';             // a corner tag says who; the model is picked under the project name
  // an arrow that ends the text; placed only once there is text (a streaming reply gets it on done)
  if (el.querySelector('.ask-claude') || !bubbleText(el).trim()) return;
  const b = document.createElement('button'); b.type = 'button'; b.className = 'ask-claude'; b.textContent = '\u00a0\u2192'; b.title = 'go deeper'; b.setAttribute('aria-label', 'go deeper');
  b.onclick = e => { e.stopPropagation(); b.remove(); dispatch(JSON.stringify({ text: 'ask claude' }), 'application/json', 'ask claude'); };
  const under = ':scope > .links, :scope > .bars, :scope > .ctl-tray';
  let host = el, kids = [...el.children].filter(c => !c.matches('.links, .bars, .ctl-tray, .anim-list, .reply-in, .msg-more')), tail = kids[kids.length - 1];
  if (tail && tail.matches('.md-list')) tail = tail.lastElementChild;
  if (tail && tail.matches('li, .md-p, .md-h')) host = tail;
  const after = host === el ? el.querySelector(under) : null;
  if (after) el.insertBefore(b, after); else host.append(b);
}
let currentLocalModel = '', currentRouter = 'claude', localModels = [], lastModelId = '';
let modelSlots = null, modelShelf = {}, quickModel = '', cloudProvider = 'claude', cloudLabel = '';
// One quiet line under the status line: is the local model answering, or Claude?
let lastAnswerBy = '';
function renderModelRow(j) {
  const m = (j.model && j.model.display_name) || '';
  currentClaudeModel = m; 
  const busy = !!j.desk_busy;
  setText('answering', lastAnswerBy || (busy ? 'claude busy · local answers, tasks queue'
    : currentRouter === 'local-only' ? 'local only · ' + (currentLocalModel || '')
    : currentRouter === 'dictate' ? 'dictation · saved to the log'
    : currentRouter === 'relay' ? 'relay · ' + (currentLocalModel || '') + ' ⇄ ' + cloudWho(m)
    : cloudWho(m, true)));
  $('answering').dataset.busy = busy ? '1' : '0';
  $('answering').dataset.who = lastAnswerBy.startsWith('local') ? 'local' : 'claude';
}
// the cloud half of the answering line: Claude's model, or the Gemini / Groq model in use (session 19)
function cloudWho(m, full) {
  if (cloudProvider !== 'claude') return cloudLabel || cloudProvider;
  return full ? (m ? 'claude · ' + m : '') : 'claude';
}
function noteAnswerBy(label) { lastAnswerBy = label; setText('answering', label); $('answering').dataset.who = label.startsWith('local') ? 'local' : 'claude'; setTimeout(() => { if (lastAnswerBy === label) { lastAnswerBy = ''; refreshStatus(); } }, 20000); }
// The panel opens at once on the last list it showed, then refreshes in place: waiting on
// the network before drawing anything read as lag (the human, #25).
let pickerLast = null;
// Stars are one list for every device, kept by the server (s30). A device's first sync adds the
// stars it already had; after that the server's list wins, so an unstar elsewhere sticks.
async function favsPull() {
  const first = !settings.favsShared;
  const j = await (first
    ? fetchJSON('/api/favs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ add: settings.favs || [] }) })
    : fetchJSON('/api/favs')).catch(() => null);
  if (j && Array.isArray(j.favs)) saveSettings({ favs: j.favs, favsShared: true });
}
function favsPush(list) {
  return fetchJSON('/api/favs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ favs: list }) }).catch(() => null);
}
async function loadPicker() {
  if (pickerLast) paintPicker(pickerLast.m, pickerLast.sx);
  const [m, sx] = await Promise.all([
    fetchJSON('/api/models').catch(() => null),
    fetchJSON('/api/sessions?projects=1').catch(() => null),
    favsPull()
  ]);
  if (m || sx) pickerLast = { m: m || (pickerLast && pickerLast.m), sx: sx || (pickerLast && pickerLast.sx) };
  return paintPicker(m, sx);
}
function paintPicker(m, sx) {
  const models = (m && Array.isArray(m.models)) ? m.models : [];
  if (sx && sx.target !== undefined) pickerTarget = sx.target;
  const projects = (sx && Array.isArray(sx.projects)) ? sx.projects : [];
  // a hold panel or a typed name open: the refresh waits, so it is not pulled from under a thumb
  if (!document.querySelector('#pickSessions .proj-cust, #pickSessions .proj-warn')) renderSessions(projects);
  return { models: models.length, sessions: projects.length };
}
// The app that fits any konputer keeps several: a switch over the projects, only there and only with two or more (v486).
function placesPaint() {
  const box = $('placePick'); if (!box) return;
  let p = null; try { p = window.App && App.places ? JSON.parse(App.places() || 'null') : null; } catch (e) {}
  box.hidden = !p || p.names.length < 2; if (box.hidden) return;
  box.replaceChildren(...p.names.map((n, i) => {
    const b = document.createElement('button'); b.type = 'button'; b.textContent = n; b.setAttribute('aria-pressed', String(i === p.at));
    b.onclick = () => { if (i !== p.at) App.goPlace(i); }; return b;
  }));
}
function openPicker() {
  const p = $('pickerPanel'); if (!p) return Promise.resolve({ models: 0, sessions: 0 });
  placesPaint(); p.classList.remove('only');
  dropOnly('picker');
  document.querySelectorAll('#pickSessions .proj-cust, #pickSessions .proj-warn').forEach(x => x.remove());
  projFind = false; projOld = -1; p.hidden = false; const sc = $('scrim'); if (sc) sc.hidden = false;
  dropPlace(p, $('topBar'));                       // the project name stays where it is (session 17)
  pickerOpen = true; for (const id of ['picker', 'projBtn']) if ($(id)) $(id).setAttribute('aria-expanded', 'true');
  popFrom(p, $('projBtn'));
  return loadPicker();
}
function closePicker() {
  const p = $('pickerPanel'); if (!p || !pickerOpen) return;
  popInto(p, $('projBtn'));
  p.hidden = true; pickerOpen = false;
  const sc = $('scrim'); if (sc && $('sheet') && $('sheet').hidden) sc.hidden = true;
  for (const id of ['picker', 'projBtn']) if ($(id)) $(id).setAttribute('aria-expanded', 'false');
}
// ---- projects, inside the same dropdown: switch (the "→ switch to" rows), create, retire ----
// Removing asks for the name typed out; it unregisters only — the folder is never deleted.
// Hold a project row (session 17): its own panel opens under it, with its brains (brains.js), the project's chat colour
// and, for any project but the current one, Remove. Hold again to close it.
const CHAT_HUES = [['amber', 'Amber'], ['green', 'Green'], ['white', 'White'], ['black', 'Black']];   // the human, session 17: no auto, no screen
const CHAT_SAYS = { amber: 'This chat in warm amber.', green: 'This chat in terminal green.', white: 'This chat in plain white.', black: 'This chat in black and gray.' };
function projPanel(row, g) {
  const next = row.nextElementSibling;
  if (next && next.classList.contains('proj-cust')) { next.remove(); return; }
  buzz('tick');
  const k = String(g.name).toLowerCase();
  const w = document.createElement('div'); w.className = 'proj-cust';
  const title = t => { const e = document.createElement('div'); e.className = 'cust-t'; e.textContent = t; w.append(e); };
  title('Who answers'); brainsDraw(w, g.name);
  const pr = document.createElement('div'); pr.className = 'persona'; w.append(pr);
  pr.innerHTML = '<div class="prow"><label>Chat color</label><input type="range" min="0" step="1" aria-label="Chat color"><span class="pval mono"></span><small class="psays"></small></div>';
  bindStops(pr.querySelector('input'), CHAT_HUES.map(([c, t]) => [c, t, CHAT_SAYS[c]]), () => chatOf(k), c => {
    setChatColor(k, c); row.style.setProperty('--row', ROW_HEX[c]); if (typeof applyChatColor === 'function') applyChatColor();
  });
  if (!g.current) {
    const rm = document.createElement('button'); rm.className = 'btn danger'; rm.textContent = 'Remove'; rm.type = 'button';
    rm.onclick = () => confirmRetire(w, g.name);
    w.appendChild(rm);
  }
  row.after(w);
}
async function projHere() {                                 // this project's settings and nothing else: the list stays out of sight
  const only = on => $('pickerPanel').classList.toggle('only', on);
  const show = () => {
    const row = document.querySelector('#pickSessions .pick-proj[data-current="1"]'); if (!row || !row._panel) return false;
    if (!(row.nextElementSibling && row.nextElementSibling.classList.contains('proj-cust'))) row._panel();
    row.scrollIntoView({ block: 'nearest' }); return true;
  };
  if (pickerOpen) { only(show()); return; }
  const list = openPicker(); only(true); if (show()) return;             // the list it showed last is there at once
  await list; if (pickerOpen) only(show());
}
function confirmRetire(after, p) {
  const next = after.nextElementSibling;
  if (next && next.classList.contains('proj-warn')) { next.remove(); return; }
  const w = document.createElement('div'); w.className = 'proj-warn';
  const t = document.createElement('p');
  t.textContent = 'Remove ' + p + ' from the list? It stops coming back after a reboot. Its folder and files stay on disk. Type the name to confirm.';
  const inp = document.createElement('input'); inp.placeholder = p; inp.autocapitalize = 'off'; inp.spellcheck = false;
  const go = document.createElement('button'); go.className = 'btn danger'; go.textContent = 'Remove'; go.disabled = true;
  inp.oninput = () => { go.disabled = inp.value.trim() !== p; };
  go.onclick = () => projectAction('retire', p, inp.value.trim());
  const bar = document.createElement('div'); bar.className = 'proj-warn-bar'; bar.append(inp, go);
  w.append(t, bar); after.after(w); inp.focus();
}
async function projectAction(action, name, confirm) {
  const msg = $('projMsg');
  const say = t => { if (msg) { msg.hidden = !t; msg.textContent = t; msg.dataset.kind = 'result'; } };
  say(action === 'new' ? 'creating ' + name + '…' : '');
  let r, j = {};
  try {
    r = await fetch('/api/project', { method: 'POST', headers: { 'X-Voice-Token': token, 'Content-Type': 'application/json' },
                                      body: JSON.stringify({ action, name, confirm }) });
    j = await r.json().catch(() => ({}));
  } catch (e) { say('failed: ' + e.message); return; }
  document.querySelectorAll('#pickSessions .proj-cust, #pickSessions .proj-warn').forEach(x => { if (r.ok) x.remove(); });
  say(r.ok ? (action === 'new' ? 'Created ' + name + '.' : 'Removed ' + name + ' from the list.') : (j.error || 'failed'));
  if (r.ok && action === 'new' && j.project === name) { setTabProject(name); closePicker(); refreshStatus(); }   // straight into it
  else loadPicker();
}
{
  const b = $('projBtn');
  if (b) {                                                 // tap: the list. Hold: straight into this project's own panel (v500)
    let held = 0, fired = false; const off = () => clearTimeout(held);
    b.onclick = () => { if (fired) { fired = false; return; } if (pickerOpen) closePicker(); else openPicker(); };
    b.addEventListener('pointerdown', () => { fired = false; off(); held = setTimeout(() => { fired = true; projHere(); }, 400); });
    for (const ev of ['pointerup', 'pointerleave', 'pointercancel']) b.addEventListener(ev, off);
    b.addEventListener('contextmenu', e => e.preventDefault());
  }
  const f = $('projNew'), more = $('projMore');
  if (more) more.onclick = () => { projFind = true; more.hidden = true; f.hidden = false; $('projNewName').focus(); };
  const inp = $('projNewName');
  if (inp) inp.addEventListener('input', () => { const m = $('projMsg'); if (m) delete m.dataset.kind; projFilter(); });   // typing retires the last result line
  if (f) f.addEventListener('submit', e => {
    e.preventDefault();
    const { go } = projMatch();
    if (go) { inp.value = ''; projFilter(); go.click(); return; }   // found it: switch, do not create
    const n = $('projNewName').value.trim().toLowerCase();
    if (!/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(n)) { const m = $('projMsg'); m.hidden = false; m.textContent = 'lowercase letters, digits and inner hyphens'; return; }
    projectAction('new', n); $('projNewName').value = ''; projFilter();
  });
}
// ---- agents: a robot under the status line with how many are running; tap for their steps --
// Claude Code stores an agent's thinking blocks empty, so the panel shows what each one does
// and says — its tool calls and its text — plus thinking when a model does keep it.
let agentOpen = false, agentTimer = null, agentShown = new Set();
// A little robot per running agent. It drops in when the agent starts, bobs and blinks its
// antenna while it works, and floats away when it is done. Claude's are solid phosphor, the
// local model's are dashed outlines, shell tasks are grey with a $ on the chest.
const ROBOT_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true">' +
  '<line class="ant" x1="12" y1="2.5" x2="12" y2="6"/><circle class="tip" cx="12" cy="2.5" r="1.4"/>' +
  '<rect class="head" x="5" y="6" width="14" height="10" rx="3"/>' +
  '<circle class="eye" cx="9.5" cy="11" r="1.4"/><circle class="eye" cx="14.5" cy="11" r="1.4"/>' +
  '<rect class="body" x="8" y="17" width="8" height="5" rx="1.5"/><text class="chest" x="12" y="21.3">$</text></svg>';
// a shell command is not a robot: it gets a terminal. The chat itself always keeps its robot,
// so Claude is seen to be busy; what it is running or browsing sits beside it
const TERM_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect class="tbox" x="2" y="4" width="20" height="16" rx="2"/>' +
  '<path class="tline" d="M6 9l4 3-4 3"/><path class="tline" d="M12 16h6"/></svg>';
const isShell = a => a.kind === 'task';
// out on the internet: a globe
const GLOBE_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle class="tbox" cx="12" cy="12" r="9.5"/>' +
  '<path class="tline" d="M2.5 12h19M12 2.5c-6 5.5-6 13.5 0 19M12 2.5c6 5.5 6 13.5 0 19"/></svg>';
const isWeb = a => a.kind !== 'main' && (/^(web |browser: )/.test(a.what || '') || /web-fetch/.test(a.type || ''));
function agentIcon(el, a) {
  const kind = isWeb(a) ? 'w' : isShell(a) ? 't' : 'r';
  el.classList.toggle('term', kind === 't'); el.classList.toggle('web', kind === 'w');
  if (el.dataset.ico !== kind) { el.dataset.ico = kind; el.innerHTML = kind === 'w' ? GLOBE_SVG : kind === 't' ? TERM_SVG : ROBOT_SVG; }
}
function agoText(s) { return s < 60 ? s + 's ago' : s < 3600 ? Math.round(s / 60) + 'm ago' : Math.round(s / 3600) + 'h ago'; }
async function pollAgents() {
  clearTimeout(agentTimer);
  let j = null;
  if (token && document.visibilityState === 'visible') j = await fetchJSON('/api/agents', { signal: AbortSignal.timeout(10000) }).catch(() => null);   // a hung poll would end the polling
  const btn = $('botBtn');
  if (j && btn) {
    if (j.beat) beamSync(j.beat.cols || [], j.beat.age, j.beat.idle);      // the whole turn and its helpers, also one begun at the desk
    else if (!inFlight && !beamLocal.length) beamRest(j.last || []);                             // over: its beats stay, dimmed
    btn.dataset.running = j.desk_busy || (j.agents || []).some(a => a.running) ? '1' : '0';      // the strip reads it (tell)
    if (agentOpen) { renderAgents(j.agents || []); pollTurn(); }
  }
  agentTimer = setTimeout(pollAgents, (agentOpen || (j && (j.running || j.desk_busy))) ? 3000 : 6000);
}
// Seconds, minutes and hours: 42s, 4m 05s, 1h 20m. One formatter for timers and jobs.
function durText(s) {
  s = Math.max(0, Math.round(s));
  if (s < 60) return s + 's';
  if (s < 3600) return Math.floor(s / 60) + 'm ' + String(s % 60).padStart(2, '0') + 's';
  return Math.floor(s / 3600) + 'h ' + String(Math.floor(s % 3600 / 60)).padStart(2, '0') + 'm';
}
// The CRT bar: a row of phosphor cells, lit ones glowing, the moving edge blinking like the
// cursor. One look for every wait and every job. frac 0..1 is how much is lit.
function segBar(host) {
  const bar = host || document.createElement('span'); bar.className = 'cells';   // not .seg: that is the option buttons' class bar.textContent = '';
  for (let i = 0; i < 16; i++) bar.append(document.createElement('i'));
  return bar;
}
function segSet(bar, frac, live) {
  const n = bar.children.length, lit = Math.max(0, Math.min(n, Math.round(frac * n)));
  [...bar.children].forEach((c, i) => { c.className = i < lit ? 'on' : ''; });
  const edge = live ? bar.children[Math.min(lit, n - 1)] : null;
  if (edge) edge.classList.add('edge');
}
// The activity panel (the human, session 32): full-width rows like every other menu. What Claude is on now leads, in
// reading size, with the bar's own seconds, in Claude's own words; background jobs follow, a row each; what is done folds
// into one line. The icon says what kind it is, so no row spends words on it. A tap on a row opens its steps.
// Blocks with a name and a count (v501): what it does now and for how long, helpers, files, done, usage.
function secHead(name, count) {
  const h = document.createElement('div'); h.className = 'sec'; const a = document.createElement('span'), b = document.createElement('span');
  a.textContent = name; b.className = 'sec-n'; b.textContent = count == null ? '' : count; h.append(a, b); return h;
}
function secFold(h, open, flip) {      // a band you can tap: more or less of what is under it
  h.classList.add('fold'); h.tabIndex = 0; h.setAttribute('role', 'button'); h.setAttribute('aria-expanded', String(!!open));
  h.onclick = () => { const p = h.parentNode; if (p && p._swiped) return; buzz('tick'); flip(); };
  h.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); flip(); } };
}
let filesTall = false; try { filesTall = localStorage.getItem('comms.filesTall') === '1'; } catch (e) {}
let nowSince = 0;                    // when the work under Now began, 0 at rest
function nowTick() { const c = document.querySelector('#agentList .nclock'); if (c && nowSince) c.innerHTML = secDigits(Math.max(0, Math.floor((Date.now() - nowSince) / 1000))); }
setInterval(() => { if (agentOpen) nowTick(); }, 1000);
let agentPick = '';                  // id of the row whose steps are open; '' = none
let agentLast = [];
const AGENT_WHO = { main: 'Claude', claude: 'Helper', local: 'Local model', task: 'Command' };   // for screen readers
// Seconds in digits, always ticking; the minutes stand before them as squares, ten of them as one tall bar (v498)
const secDigits = s => {
  const m = Math.floor(s / 60);
  return (m ? '<span class="mins" aria-label="' + m + ' min">' + '<i class="ten"></i>'.repeat(Math.floor(m / 10)) + (m % 10 ? '<b style="--n:' + Math.min(3, m % 10) + '">' + '<i></i>'.repeat(m % 10) + '</b>' : '') + '</span>' : '') + widgetDigits(s % 60, m ? 2 : 1);
};
const stepText = x => { const v = String(x || '').replace(/^run: /, '').trim(); return v.charAt(0).toUpperCase() + v.slice(1); };
function renderAgents(list) {
  const box = $('agentList'); if (!box) return;
  agentLast = list;
  const scroll = box.parentNode.scrollTop;
  box.textContent = '';
  const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls; if (text != null) e.textContent = text; return e; };
  const GROUP = { main: 0, claude: 1, task: 2, local: 3 };
  const live = list.filter(a => a.running).sort((x, y) => (GROUP[x.kind] ?? 2) - (GROUP[y.kind] ?? 2)), done = list.filter(a => !a.running);
  const draw = (host, a) => {
    const on = a.id === agentPick, main = a.kind === 'main', card = el('div', 'acard');
    card.dataset.kind = a.kind || 'claude'; card.dataset.running = a.running ? '1' : '0';
    const head = el('button', 'ahead'); head.type = 'button'; head.setAttribute('aria-expanded', on ? 'true' : 'false');
    const turn = main && turnNow && turnNow.project === currentProject ? turnNow : null;
    const name = main ? stepText((turn && (turn.said || turn.step)) || (turn ? 'thinking' : a.what || 'thinking')) : a.what === a.id ? 'Finished command' : stepText(a.what || a.type);
    const took = a.took_s != null ? durText(a.took_s) : a.running ? '' : 'done';
    head.setAttribute('aria-label', [AGENT_WHO[a.kind] || a.type || 'Helper', name, a.running ? 'running' : 'finished', took, turn && turn.tokens ? tokText(turn.tokens) + ' tokens' : ''].filter(Boolean).join(', '));
    if (a.running && !main) { const ico = el('span', 'robot robot-' + (a.kind || 'claude')); agentIcon(ico, a); head.append(ico); }
    const mid = el('span', 'amid'); mid.append(el('span', 'awhat', name));
    if (turn && turn.tokens) mid.append(el('span', 'atok', tokText(turn.tokens)));      // tokens this turn, the only number here
    const p = a.progress;
    if (p && p.of) {                       // "qwen3.5:4b 20 of 38 · 4m 05s left" over the cells
      const row = el('span', 'aprog');
      row.append(el('span', 'aptext', (p.what ? p.what + ' ' : '') + p.n + ' of ' + p.of +
        (a.running && p.left_s != null ? ' \u00b7 ' + durText(p.left_s) + ' left' : '')));
      const bar = segBar(); segSet(bar, p.n / p.of, a.running); row.append(bar);
      mid.append(row);
    }
    head.append(mid, main ? el('span', 'nclock') : el('span', 'atime', took)); card.append(head);
    head.onclick = () => { agentPick = on ? '' : a.id; renderAgents(agentLast); };
    if (on) {
      const body = el('div', 'abody');
      if (a.summary) body.append(el('div', 'asum', a.summary));
      for (const x of (a.steps || []).slice(-12)) body.append(el('div', 'al al-' + x.k, x.k === 'think' ? x.t : stepText(x.t)));
      if (!body.childNodes.length) body.append(el('div', 'al', 'No steps yet'));
      card.append(body); host.append(card);
      body.scrollTop = body.scrollHeight;
      return;
    }
    host.append(card);
  };
  const main = live.find(a => a.kind === 'main'), help = live.filter(a => a !== main), hb = $('agentHelp'); hb.textContent = '';
  const began = !main ? 0 : inFlight ? inFlightAt : main.took_s != null ? Date.now() - main.took_s * 1000 : nowSince || Date.now();
  if (!main || !nowSince || Math.abs(began - nowSince) > 2500) nowSince = began;             // the same turn keeps ticking evenly
  box.append(secHead('Now', main ? '' : 'at rest'));
  if (help.length) { hb.append(secHead('Helpers', help.length)); listBatch(hb, 'acts:live', help, draw); }
  if (main) { draw(box, main); nowTick(); }
  else {
    const r = el('div', 'acard aquiet'), h = el('div', 'ahead');
    h.append(el('span', 'awhat', help.length ? 'Waiting for its helpers' : 'Nothing running')); r.append(h); box.append(r);
  }
  const past = $('agentDone'); past.textContent = '';                     // under the changed files
  if (done.length) listBatch(listsBox(past, 'acts:done', 'Done', done.length, 'acts'), 'acts:done', done, draw);
  box.parentNode.scrollTop = scroll;
}
// What the turn is on and what it changed (the human, session 33): one plain sentence in Claude's own words with the
// tokens spent and nothing else, and under the rows a map of the files it changed: a block per file, as big as the change, bright where Claude is
// now, one folder's files together. A tap on a block opens its lines. A swipe goes back in time: what is not committed yet,
// then commit by commit.
const tokText = n => n < 1000 ? String(n) : n < 1e6 ? Math.round(n / 1000) + 'k' : (n / 1e6).toFixed(1) + 'm';
let turnNow = null, turnWas = '', turnPick = '', turnBusy = false, turnView = 0, turnPast = {};
async function pollTurn() {
  if (turnBusy) return;
  turnBusy = true;
  const from = currentProject, j = await fetchJSON('/api/turn', { signal: AbortSignal.timeout(8000) }).catch(() => null);
  turnBusy = false;
  if (!j || !agentOpen) return;
  if (from !== currentProject) { pollTurn(); return; }       // the project changed under it
  j.project = from; const same = turnNow && JSON.stringify([turnNow.said, turnNow.step, turnNow.tokens]) === JSON.stringify([j.said, j.step, j.tokens]);
  turnNow = j; if (!same) renderAgents(agentLast);
  turnFiles();
}
// squares as square as they come: items [{w}] into the box, each gets x, y, wd, ht
function squarify(items, x, y, wd, ht) {
  const all = items.slice().sort((a, b) => b.w - a.w); let sum = all.reduce((t, i) => t + i.w, 0);
  while (all.length) {
    const wide = wd >= ht, side = wide ? ht : wd, unit = wd * ht / sum, row = []; let got = 0, worst = Infinity;
    while (all.length) {
      const next = got + all[0].w, deep = next * unit / side;
      const ratio = Math.max(...[...row, all[0]].map(i => { const l = i.w * unit / deep; return Math.max(l / deep, deep / l); }));
      if (row.length && ratio > worst) break;
      worst = ratio; got = next; row.push(all.shift());
    }
    const deep = got * unit / side; let at = 0;
    for (const i of row) { const l = i.w * unit / deep; Object.assign(i, wide ? { x, y: y + at, wd: deep, ht: l } : { x: x + at, y, wd: l, ht: deep }); at += l; }
    if (wide) { x += deep; wd -= deep; } else { y += deep; ht -= deep; }
    sum -= got;
  }
}
// The biggest files get a block as long as every name stays readable; the rest share one with a count.
const mapParts = name => name.split(/(?<=[._ -])/);       // where a name may break
function mapLay(files, wd, low) {                          // low: one row, names only
  const size = f => Math.pow(Math.max(1, (f.plus || 0) + (f.minus || 0)), .6);
  for (let n = Math.min(9, files.length); n > 0; n--) for (const least of n < 5 ? [.05, .09, .14, .22, .3] : [.05, .09, .14]) {      // a small change still gets room for its name
    const top = files.slice(0, n).map(f => ({ f, w: size(f) })), rest = files.slice(n), all = top.reduce((t, i) => t + i.w, 0);
    for (const i of top) i.w = Math.max(i.w, all * least);
    if (rest.length) top.push({ rest, w: all * Math.max(.1, least) });
    const ht = low ? 42 : top.length < 2 ? 64 : top.length < 4 ? 120 : 200, by = new Map();
    for (const i of top) { const k = i.rest ? '*' : i.f.path.split('/').slice(0, -1).join('/'); by.set(k, [...(by.get(k) || []), i]); }
    const dirs = [...by.values()].map(items => ({ items, w: items.reduce((t, i) => t + i.w, 0) }));
    squarify(dirs, 0, 0, wd, ht);
    for (const d of dirs) squarify(d.items, d.x + 2, d.y + 2, d.wd - 4, d.ht - 4);       // a wider gap between folders
    // a name needs its letters' width, on two lines when the block is tall enough
    const fits = i => {
      const name = i.rest ? i.rest.length + ' more' : i.f.name, text = 17 + name.length * 8, part = 17 + Math.max(...mapParts(name).map(x => x.length)) * 8;
      return i.ht >= 30 && (i.wd >= text || (i.ht >= 46 && i.wd >= Math.max(part, text / 2 + 14)));
    };
    if ((n === 1 && least > .2) || top.every(fits)) return { ht, items: top };
  }
  return { ht: 0, items: [] };
}
const pastWhen = at => {                                   // 2026-12-24 21:39, on this phone's clock (the human, session 33)
  const d = new Date(at * 1000), two = n => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + two(d.getMonth() + 1) + '-' + two(d.getDate()) + ' ' + two(d.getHours()) + ':' + two(d.getMinutes());
};
async function turnGo(k) {                                 // k steps back; 0 is this turn
  if (!turnNow || k < 0 || k > (turnNow.past || 0)) return;
  buzz('tick'); turnView = k; turnPick = ''; beatAt = -1; beatSaid = null; turnFiles();
  if (!k || turnPast[k]) return;
  const from = currentProject, j = await fetchJSON('/api/turn?k=' + k, { signal: AbortSignal.timeout(8000) }).catch(() => null);
  if (from !== currentProject) return;
  turnPast[k] = j && j.files ? j : { title: 'Konputer did not answer', at: 0, files: [], failed: true };
  if (turnView === k) turnFiles();
  if (turnPast[k].failed) delete turnPast[k];              // asked again next time
}
// The strip of a turn or a commit (the human, session 34: one tower for a whole task said nothing). A column is ten seconds; a block is one action in its kind's colour, the first at the bottom; a full column goes on in the next one
// beside it. A gray box is ten seconds in which nothing finished. A tap names the column and lists its actions.
// A column comes as [blocks, gray before, 0] (touch.py), a letter an action, a capital when it failed.
const WAIT_GRAY = '#8c8c8c', WAIT_MOST = 24;               // more waiting than four minutes at one spot looks the same
// f changed a file, r only looked (half as tall), t terminal, w internet, m a thought (hollow), l a local one (hollow, its own shade), s said something (wide and flat).
// Waiting stands side by side, so a long wait is a long line. Only when the bar is full do its old waits fold into towers (layFold).
const blockTall = k => /[rs]/i.test(k) ? .5 : 1;
function taskLay(tasks, rows, wide, gap, gray) {           // -> {cols: [{x, wd, s, i, b: [[kind, up from the line, height], in rows]}], w}, and whose they are
  const cols = []; let x = 0, wait = 0;
  const put = (s, i) => {
    let c = null, up = 0;
    for (const k of s) {
      const t = blockTall(k); if (!c || up + t > rows) { if (c) x += c.wd + 1; cols.push(c = { x, wd: wide, s: '', i, b: [] }); up = 0; }
      c.s += k; c.b.push([k, up, t]); up += t;
    }
    x += c.wd + gap;
  };
  const rest = i => { for (let n = Math.min(WAIT_MOST, wait); gray && n > 0; n--) { cols.push({ x, wd: wide, s: '.', i, b: [['.', 0, 1]] }); x += wide + gap; } wait = 0; };      // one step each: the row is a clock
  tasks.forEach((t, i) => { wait += t[1]; if (t[0]) { rest(i - 1); put(t[0], i); } wait += t[2]; });
  rest(tasks.length - 1);
  return { cols, w: Math.max(0, x - gap) };
}
// The bar has hit the wall (v499): the oldest wait still lying flat becomes a tower, one after the other, until the rest fits again.
// old: how many towers came after it, the older the dimmer.
function layFold(lay, w, rows) {
  const cols = lay.cols, flat = c => c && c.s === '.' && !c.tower;
  let wide = lay.w;
  for (let i = 0; wide > w && i < cols.length; i++) {
    if (!flat(cols[i])) continue;
    let n = 1; while (n < rows && flat(cols[i + n])) n++;
    if (n < 2) continue;
    const less = cols[i + n - 1].x - cols[i].x;
    cols.splice(i, n, { ...cols[i], s: '.'.repeat(n), b: Array.from({ length: n }, (_, k) => ['.', k, 1]), tower: true });
    for (let k = i + 1; k < cols.length; k++) cols[k].x -= less;
    wide -= less;
  }
  let old = 0; for (let i = cols.length - 1; i >= 0; i--) if (cols[i].tower) cols[i].old = old++;
  return { cols, w: wide };
}
function blockDraw(g, c, x, foot, wide, pitch, b) {        // one block of column c, its lower edge on foot
  const [k, up, t] = b, w = k === 's' ? wide + 2 : wide, h = t * pitch - (t < 1 ? .8 : 1), y = foot - up * pitch - h, at = x + (c.wd - w) / 2;
  if (k !== 'm' && k !== 'l') { g.fillRect(at, y, w, h); return; }
  g.lineWidth = 1; g.strokeStyle = g.fillStyle; g.strokeRect(at + .5, y + .5, w - 1, h - 1);
}
const blockInk = (c, ink, bad, ph) => c === '.' ? WAIT_GRAY : c !== c.toLowerCase() ? bad : ink[c] || ph;
function blockDot(i, k, tint) {                            // the same block as a small mark beside words
  i.style.background = tint; if (k === 'm' || k === 'l') { i.style.background = 'none'; i.style.border = '1px solid ' + tint; }
  if (k === 'r') i.style.height = '3px'; if (k === 's') { i.style.height = '3px'; i.style.width = '11px'; }
}
const TASK_ROWS = 7, TASK_LINE = 56;
function taskFit(tasks, w, fold) {                         // up to three lines; smaller blocks, then no gray, then only the newest. fold: a turn that is over, its waits stand in towers
  for (const gray of [true, false]) for (const [wide, gap] of [[7, 4], [5, 3], [4, 3]]) {
    const flat = taskLay(tasks, TASK_ROWS, wide, gap, gray), lay = fold ? layFold(flat, 0, 5) : flat, lines = [[]]; let from = 0;
    for (const c of lay.cols) { if (c.x + c.wd - from > w) { lines.push([]); from = c.x; } lines[lines.length - 1].push({ ...c, x: c.x - from }); }
    if (lines.length <= 3 || (!gray && wide === 4)) return { wide, lines: lines.slice(-3) };
  }
}
function taskDraw(cv, tasks, at, fold) {
  const w = cv.clientWidth, d = window.devicePixelRatio || 1; if (!w || !tasks.length) return;
  const fit = taskFit(tasks, w, fold), h = fit.lines.length * TASK_LINE; cv._fit = fit; cv.style.height = h + 'px';
  cv.width = Math.round(w * d); cv.height = Math.round(h * d);
  const g = cv.getContext('2d'), ph = getComputedStyle(cv).color, paper = document.body.dataset.crt === 'eink', ink = paper ? {} : beamInk(ph);
  const bad = paper ? ph : getComputedStyle(document.body).getPropertyValue('--rec').trim() || ph;
  g.setTransform(d, 0, 0, d, 0, 0);
  fit.lines.forEach((cols, n) => {
    const foot = n * TASK_LINE + TASK_LINE - 6; g.fillStyle = ph; g.globalAlpha = .35; g.fillRect(0, foot, w, 1);
    for (const c of cols) {
      for (const b of c.b) { g.globalAlpha = b[0] === '.' ? .5 : .9; g.fillStyle = blockInk(b[0], ink, bad, ph); blockDraw(g, c, c.x, foot - 1.4, fit.wide, 6, b); }
      if (c.s[0] !== '.' && c.i === at) { g.globalAlpha = 1; g.fillStyle = ph; g.fillRect(c.x - 1, foot + 3, c.wd + 2, 3); }      // the one you touched
    }
  });
}
function taskHit(cv, x, y) {                               // the task nearest to the finger
  const f = cv._fit; if (!f) return -1;
  const cols = (f.lines[Math.max(0, Math.min(f.lines.length - 1, Math.floor(y / TASK_LINE)))] || []).filter(c => c.s[0] !== '.');
  const off = c => Math.abs(c.x + c.wd / 2 - x), c = cols.reduce((m, c) => !m || off(c) < off(m) ? c : m, null);
  return c && off(c) <= 24 ? c.i : -1;
}
// The task you touched, in words: what Claude said it would do, and its actions.
let beatAt = -1, beatSaid = null, beatTurn = 0;
async function beatTell(k, i, from) {
  const project = currentProject; beatAt = i; beatSaid = null; batchAt['turn:acts'] = 0; turnWas = ''; turnFiles(); if (i < 0) return;
  const j = await fetchJSON('/api/turn?k=' + k + '&i=' + i, { signal: AbortSignal.timeout(8000) }).catch(() => null);
  if (project !== currentProject || turnView !== k || beatAt !== i || from !== (turnNow || {}).since) return;
  beatSaid = j ? { what: j.acts ? j.what : 'Its record is gone', acts: j.acts || [] } : { what: 'Konputer did not answer', acts: [] };
  turnWas = ''; turnFiles();
}
// Under it one line: how many of each kind, a square in the colour of its blocks. A failed one counts as failed only.
function beatLegend(host, tasks) {
  const ph = getComputedStyle($('turnBeat').querySelector('.tf-beat')).color, ink = beamInk(ph), all = tasks.map(t => t[0]).join(''), n = k => all.split(k).length - 1;
  const wait = tasks.reduce((t, x) => t + x[1] + x[2], 0) * 10;
  const kinds = [[n('f'), 'changed', ink.f, 'f'], [n('r'), 'looked at', ink.f, 'r'], [n('t'), 'terminal', ink.t], [n('w'), 'internet', ink.w], [n('m'), n('m') === 1 ? 'thought' : 'thoughts', ink.f, 'm'], [n('l'), 'local', ink.l, 'l'], [n('s'), 'said', ink.f, 's'],
    [all.replace(/[a-z]/g, '').length, 'failed', 'var(--rec)'], [wait, 'quiet', WAIT_GRAY]].filter(x => x[0]);
  const key = JSON.stringify([kinds, host.clientWidth]); if (host.dataset.key === key) return;
  host.dataset.key = key; host.textContent = '';
  for (const [many, word, tint, k] of kinds) {
    const s = document.createElement('span'), i = document.createElement('i'); blockDot(i, k, tint);
    s.append(i, word === 'quiet' ? (many < 60 ? many + 's' : many < 3600 ? Math.round(many / 60) + 'm' : Math.round(many / 3600) + 'h') + ' quiet' : many + ' ' + word); host.append(s);
  }
}
// While the activity panel is open the bar above it is the way back in time (v503): the blocks and the clock are in the panel, bigger.
// The newest at the right, like time. A tap between the arrows closes the panel, as the whole bar does.
function timePaint() {
  const strip = $('actStrip'), t = turnNow && turnNow.project === currentProject ? turnNow : null, past = (t && t.past) || 0, k = turnView, was = turnPast[k];
  strip.toggleAttribute('data-time', agentOpen); let host = $('stripTime');
  if (!agentOpen) { if (host) host.remove(); return; }
  if (!host) { host = document.createElement('span'); host.id = 'stripTime'; strip.append(host); }
  const at = !k ? 'now' : k === 1 ? 'uncommitted' : was && was.at ? (pastWhen(was.at).slice(0, 10) === pastWhen(Date.now() / 1000).slice(0, 10) ? pastWhen(was.at).slice(11) : pastWhen(was.at).slice(5)) : '\u2026';
  const key = [past, k, at].join(); if (host.dataset.key === key) return; host.dataset.key = key; host.textContent = '';
  const go = (step, say, d) => {
    const b = document.createElement('button'); b.type = 'button'; b.disabled = k + step < 0 || k + step > past; b.setAttribute('aria-label', say);
    b.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="square" aria-hidden="true"><path d="${d}"/></svg>`;
    b.onclick = e => { e.stopPropagation(); turnGo(k + step); }; return b;
  };
  const mid = document.createElement('span'), word = document.createElement('span'), dots = document.createElement('span'); mid.className = 'st-mid'; word.className = 'st-at'; dots.className = 'st-dots'; word.textContent = at;
  for (let n = past; n >= 0 && past; n--) { const i = document.createElement('i'); if (n === k) i.className = 'on'; dots.append(i); }
  mid.append(word, dots); host.append(go(1, 'One step back', 'M15 6l-6 6 6 6'), mid, go(-1, 'One step forward', 'M9 6l6 6-6 6'));
}
function turnFiles() {
  timePaint();
  const box = $('turnFiles'), t = turnNow && turnNow.project === currentProject ? turnNow : null, k = turnView, was = k ? turnPast[k] : null;
  const list = !t ? [] : k ? (was ? was.files : []) : t.changed || [], busy = inFlight || agentLast.some(a => a.id === 'main' && a.running), now = !k && t && busy ? t.now || [] : [];
  const used = k ? was && was.tokens : t && !busy && t.tokens;      // at work the number is by the sentence above
  const key = JSON.stringify([currentProject, k, !!was, t && t.past, now, list, used && tokText(used), beatAt, beatSaid, !!((k ? was : t) || {}).tasks && !!(k ? was : t).tasks.length, filesTall]);
  if (!k && t && t.since !== beatTurn) { beatTurn = t.since; if (beatAt >= 0) { beatAt = -1; beatSaid = null; turnWas = ''; } }      // a new turn: its lines are others
  const src = (k ? was : t) || {}, beat = src.tasks || [], top = $('turnBeat'), pulse = () => { const c = top.querySelector('.tf-beat'); if (c) { taskDraw(c, beat, beatAt, !!k || !busy); beatLegend(top.querySelector('.tf-legend'), beat); } };
  if (!box) return;
  if (key === turnWas) { pulse(); return; }                // only the beat moved, or the colours
  const sc = box.querySelector('.tf-diff'), at = sc ? sc.scrollTop : 0;
  turnWas = key; box.textContent = top.textContent = ''; box.hidden = !t || !(list.length || t.past); top.hidden = !beat.length;
  const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls; if (text != null) e.textContent = text; return e; };
  if (beat.length) {
    if (k) top.append(secHead('Back then', was && was.at ? pastWhen(was.at) : ''));
    const c = el('canvas', 'tf-beat'); c.setAttribute('aria-hidden', 'true');      // the legend says it in words
    c.onclick = e => {
      if (top._swiped) return;
      const i = taskHit(c, e.offsetX, e.offsetY); if (i < 0) return;
      buzz('tick'); beatTell(k, i === beatAt ? -1 : i, (turnNow || {}).since);
    };
    top.append(c);
    if (beatSaid) { const y = el('div', 'tf-why'); if (beatSaid.what) y.append(el('div', 'tf-what', beatSaid.what)); top.append(y);
      if (beatSaid.acts.length) listBatch(y, 'turn:acts', beatSaid.acts, (host, [kind, bad, what]) => { const l = el('div', 'tf-act', stepText(what)), i = document.createElement('i'); const ph = getComputedStyle($('beam')).color; blockDot(i, kind, bad ? 'var(--rec)' : beamInk(ph)[kind] || ph); l.prepend(i); host.append(l); }); }
    top.append(el('div', 'tf-legend')); pulse();
  }
  if (box.hidden) return;
  const band = secHead('Files', [list.length || (k ? '' : 'none changed'), used ? tokText(used) + ' tokens' : ''].filter(Boolean).join(' \u00b7 ')); box.append(band);
  if (list.length) secFold(band, filesTall, () => {         // one low row, or the whole map (v502)
    filesTall = !filesTall; try { localStorage.setItem('comms.filesTall', filesTall ? '1' : ''); } catch (e) {} turnWas = ''; turnFiles();
  });
  if (k) box.append(el('div', 'tf-when', k === 1 ? (was && !list.length ? 'Everything is committed' : 'Not committed yet') : was ? was.title : '\u2026'));
  const num = f => f.plus == null ? '' : f.new ? 'new, ' + f.plus : '+' + f.plus + (f.minus ? ' \u2212' + f.minus : '');
  const pick = p => { if (box._swiped) return; buzz('tick'); turnPick = turnPick === p ? '' : p; turnWas = ''; turnFiles(); };
  const map = el('div', 'tm'), lay = mapLay(list, Math.max(200, box.clientWidth - 20), !filesTall); map.style.height = (lay.ht || 40) + 'px'; box.append(map);
  let rest = [];
  for (const i of lay.items) {
    const b = el('button', 'tm-b'); b.type = 'button'; const id = i.rest ? '*' : i.f.path; if (i.rest) rest = i.rest;
    Object.assign(b.style, { left: i.x + 1 + 'px', top: i.y + 1 + 'px', width: i.wd - 2 + 'px', height: i.ht - 2 + 'px' });
    if (i.f && now.includes(i.f.path)) b.dataset.now = '1';
    if (i.rest && i.rest.some(f => now.includes(f.path))) b.dataset.now = '1';
    b.setAttribute('aria-expanded', String(turnPick === id || !!(i.rest && i.rest.some(f => f.path === turnPick))));
    b.append(el('span', 'tm-n', i.rest ? i.rest.length + ' more' : mapParts(i.f.name).join('\u200b'))); if (i.f && i.ht > (16 + i.f.name.length * 8 > i.wd ? 64 : 48) && i.wd >= 16 + num(i.f).length * 8) b.append(el('span', 'tm-c', num(i.f)));
    b.setAttribute('aria-label', i.rest ? i.rest.length + ' more files' : i.f.path + ', ' + (i.f.plus || 0) + ' lines added, ' + (i.f.minus || 0) + ' removed');
    b.onclick = () => pick(i.rest && rest.some(f => f.path === turnPick) ? turnPick : id); map.append(b);
  }
  if (turnPick === '*' || rest.some(f => f.path === turnPick)) listBatch(box, 'turn:rest', rest, (host, f) => {
    const on = f.path === turnPick, b = el('button', 'tf-b'); b.type = 'button'; b.setAttribute('aria-expanded', String(on));
    b.append(el('span', 'tf-n', f.name), el('span', 'tf-c', num(f))); b.onclick = () => { if (on) { turnPick = '*'; turnWas = ''; turnFiles(); } else pick(f.path); }; host.append(b);
    if (on) { const d = el('div', 'tf-diff'); host.append(d); turnDiff(d, f.path, at, k); }
  });
  else if (list.some(f => f.path === turnPick)) { const d = el('div', 'tf-diff'); box.append(d); turnDiff(d, turnPick, at, k); }
}
{                                                          // the swipe: a finger to the right goes back in time
  for (const box of [$('turnFiles'), $('turnBeat')]) {
  let from = null;
  box.addEventListener('pointerdown', e => { box._swiped = false; from = e.target.closest('.tf-diff, .batch') ? null : { x: e.clientX, y: e.clientY }; });
  box.addEventListener('pointermove', e => {
    if (!from) return;
    const dx = e.clientX - from.x, dy = Math.abs(e.clientY - from.y);
    if (Math.abs(dx) < 36 || Math.abs(dx) < dy * 1.5) return;
    from = null; box._swiped = true; turnGo(turnView + (dx > 0 ? 1 : -1));
  });
  for (const ev of ['pointerup', 'pointercancel']) window.addEventListener(ev, () => { from = null; });
  // The same with a mouse: scrolling sideways, one step a gesture, and the arrow keys. Left is back, as on the dots.
  let far = 0, last = 0, spent = false;
  box.addEventListener('wheel', e => {
    if (e.target.closest('.tf-diff') || Math.abs(e.deltaX) <= Math.abs(e.deltaY)) return;
    e.preventDefault();                                      // else the browser leaves the page
    if (e.timeStamp - last > 200) { far = 0; spent = false; }
    last = e.timeStamp; far += e.deltaX;
    if (!spent && Math.abs(far) >= 40) { spent = true; turnGo(turnView + (far < 0 ? 1 : -1)); }
  }, { passive: false });
  }
  const box = $('turnFiles');
  document.addEventListener('keydown', e => {
    if (!agentOpen || box.hidden || e.ctrlKey || e.altKey || e.metaKey || e.shiftKey || (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight')) return;
    const a = document.activeElement; if (a && (a.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)) && a.value !== '') return;      // moving in your own text comes first
    e.preventDefault(); turnGo(turnView + (e.key === 'ArrowLeft' ? 1 : -1));
  });
}
async function turnDiff(d, path, at, k) {
  const j = await fetchJSON('/api/turn?k=' + (k || 0) + '&f=' + encodeURIComponent(path), { signal: AbortSignal.timeout(8000) }).catch(() => null);
  if (!d.isConnected) return;
  const put = (cls, text) => { const e = document.createElement('div'); e.className = cls; e.textContent = text; d.append(e); };
  put('tf-path', path);
  if (!j || !j.rows || !j.rows.length) { put('tf-more', j ? 'No lines to show' : 'Konputer did not answer'); return; }
  for (const [k, t] of j.rows) put(k === '+' ? 'l add' : k === '-' ? 'l del' : k === '@' ? 'l at' : 'l', k === '@' ? 'line ' + t : (k === '-' ? '\u2212' : k) + ' ' + t);
  if (j.more) put('tf-more', j.more + ' more lines');
  d.scrollTop = at;
}
function openAgents() {
  const p = $('agentPanel'); if (!p) return;
  turnView = 0; turnPick = ''; turnPast = {}; turnWas = ''; beatAt = -1; beatSaid = null;      // it opens on this turn
  dropOnly('agents'); dropPlace(p, $('topBar'));
  p.hidden = false; agentOpen = true; $('botBtn').setAttribute('aria-expanded', 'true'); timePaint();
  popFrom(p, $('actStrip'));
  const sc = $('scrim'); if (sc) sc.hidden = false;
  pollAgents();
}
function closeAgents() {
  const p = $('agentPanel'); if (!p || !agentOpen) return;
  popInto(p, $('actStrip'));
  p.hidden = true; agentOpen = false; $('botBtn').setAttribute('aria-expanded', 'false'); timePaint();
  const sc = $('scrim'); if (sc && $('sheet') && $('sheet').hidden && !pickerOpen) sc.hidden = true;
}
{
  const b = $('botBtn'); if (b) b.onclick = () => agentOpen ? closeAgents() : openAgents();
  const sc = $('scrim'); if (sc) sc.addEventListener('click', closeAgents);
  setTimeout(pollAgents, 1500);
}
// The Android shell asks this on the back gesture: close the top panel and say so (true), or
// return false and let the app close as before.
window.onAppBack = () => {
  const sh = $('sheet');
  if (sh && !sh.hidden) { closeSheet(); return true; }
  if (pickerOpen) { closePicker(); return true; }
  if (agentOpen) { closeAgents(); return true; }
  if (dropId) { closeDrop(); return true; }
  if (projSetOpen) { closeProjSet(); return true; }
  return false;
};
async function chooseSession(sid, project) {
  if (!sid) return;
  setStatus('switching…');
  try {
    const body = { sid }; if (project && project !== currentProject) body.project = project;
    const j = await fetchJSON('/api/session', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (j && body.project) { currentProject = project; setTabProject(project); beamLocal = []; beamRest([]); }   // only this tab moves (s29)
    if (j && j.target !== undefined) pickerTarget = j.target;
    bubble('comp dim', j ? ('Now on ' + (body.project ? body.project + ' · ' : '') + (j.name || (sid === 'desk' ? 'the open desk chat' : sid.slice(0, 8))) + '.') : 'Konputer could not switch chats.');
  } catch (e) { bubble('comp dim', 'Switch failed: ' + e.message); }
  closePicker(); setStatus('ready'); refreshStatus();
}
{
  const b = $('picker'); if (b) b.onclick = () => { if (pickerOpen) closePicker(); else openPicker(); };
  const sc = $('scrim'); if (sc) sc.addEventListener('click', closePicker);
}
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') { refreshStatus(); onResume(); }
});
setInterval(() => { if (document.visibilityState === 'visible') refreshStatus(); }, 10000);   // the desk is followed by feedTick

// ---- put the phone down, pick it up -------------------------------------------
// The answer to a long turn may arrive while the screen is off and the stream is dead. On
// resume, ask what finished last; if this page never rendered it, render and speak it now.
let lastSpokenDoneAt = '', lastRenderedReply = '', resuming = false;
async function fetchLast() {
  const r = await fetch('/api/last', { headers: { 'X-Voice-Token': token }, cache: 'no-store' });
  if (!r.ok) return null;
  return r.json();
}
// After a turn this page rendered: remember its done_at so resume does not repeat it.
async function markSpoken() {
  try {
    const j = await fetchLast(); if (!j || !j.last) return;
    if (!j.in_flight || richStrip(guideStrip(j.last.reply).text).text === lastRenderedReply) lastSpokenDoneAt = j.last.done_at || lastSpokenDoneAt;
  } catch (e) {}
}
// On load: whatever finished before this page opened has been heard already — unless a
// turn is still running, in which case its answer is owed to the next resume.
async function seedResume() {
  try {
    const j = await fetchLast(); if (!j || !j.last) return;
    if (!j.in_flight && j.last.done_at) lastSpokenDoneAt = j.last.done_at;
  } catch (e) {}
}
// Coming back to the app resumes the old page — it never reloads by itself, so a shell or
// server change stayed invisible until the app was swiped away. On resume: compare this page's
// version with the server's, reload when it moved; and always refresh the meters.
let hiddenAt = 0;
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') hiddenAt = Date.now(); });
async function onResume() {
  refreshStatus();
  // The screen is the record: if it is empty, or the app was away long enough that the desk
  // may have moved on, refill it from the server (there is no LOG button any more).
  if (token && !inFlight && (!logEl.children.length || (hiddenAt && Date.now() - hiddenAt > 120000))) {
    hiddenAt = 0; await loadHistory(true, 80); return;
  }
  Reader.recover();                                  // speech the backgrounding cut off
  if (!token || inFlight || resuming) return;
  resuming = true;
  try {
    const j = await fetchLast(); if (!j) return;
    const last = j.last || {};
    if (j.in_flight || !last.done_at || last.done_at === lastSpokenDoneAt || !last.reply) return;
    if (last.project && shownProject && last.project !== shownProject) return;   // another project's answer stays in its own chat (s30)
    lastSpokenDoneAt = last.done_at;
    const lg = guideStrip(last.reply); lg.text = richStrip(lg.text).text;                   // flat, for the 'already shown' test
    if (lg.text === lastRenderedReply) return;           // this page showed it; the server just lagged
    if (last.transcript && !isHandover(last.transcript) && !lastBubbleIs('you', last.transcript)) bubble('you', last.transcript);
    const lb = bubble('comp', last.md || lg.text);       // with its lines: lists and choices drawn
    if (_LOCALK.includes(last.kind)) markLocal(lb); else if (last.kind && !MODEL_KINDS.includes(last.kind)) { lb.dataset.src = 'computer'; lb.dataset.model = 'konputer'; } else if (last.by) markOther(lb, last.by); else markClaude(lb, last.model);   // tagged from the first word, not after the redraw (s25)
    lastRenderedReply = lg.text;
    if (lg.ids.length) guideTo(lg.ids);
    setStatus('ready');
    answerReady(); if (settings.speak) Reader.read(lb, ANSWER_HOLD_MS);
  } catch (e) {} finally { resuming = false; }
}
window.onAppResume = onResume;
window.onDownloadFail = () => { const s = fileSaving.shift(); if (s) { clearTimeout(s.t); fileMark(s.el, 'unsaved'); } else bubble('comp dim', 'Download failed.'); };

// ---- while you were away --------------------------------------------------------------
// The page remembers when it was last on screen. Opened, or brought back, after more than ten
// minutes: ask the server what happened since (/api/away), and if it has anything to say, put
// it at the end of the log as a dim note — and say it, when speech is on. A server without the
// endpoint (404) or with nothing to report shows nothing at all.
const AWAY_KEY = 'comms.lastSeen', AWAY_MS = 10 * 60 * 1000;
let awayAsking = false;
function awaySeen() { try { localStorage.setItem(AWAY_KEY, String(Date.now())); } catch (e) {} }
function awayLast() { try { return +localStorage.getItem(AWAY_KEY) || 0; } catch (e) { return 0; } }
async function showAway(since) {
  const last = since == null ? awayLast() : since;
  awaySeen();
  if (!token || SELFTEST || awayAsking || !last || Date.now() - last < AWAY_MS) return;
  awayAsking = true;
  try {
    let j = null;
    try { j = await fetchJSON('/api/away?since=' + Math.floor(last / 1000)); } catch (e) { j = null; }
    const text = j && typeof j.text === 'string' ? j.text.trim() : '';
    if (!text) return;
    await new Promise(r => setTimeout(r, 300));
    if (historyBusy) { try { await historyBusy; } catch (e) {} }   // a refill clears the log; land after it
    const b = bubble('comp dim away', text);
    if (settings.speak && !inFlight && !recording && !Reader.busy()) Reader.read(b);
  } finally { awayAsking = false; }
}
// ---- the night briefing (s30): the digest's few items, as a konputer reply in the home chat.
// The server hands each briefing out once (/api/briefing); after the away note, spoken in turn.
let briefAsking = false;
async function showBriefing() {
  if (!token || SELFTEST || briefAsking) return;
  briefAsking = true;
  try {
    let j = null;
    try { j = await fetchJSON('/api/briefing', shownProject ? { headers: { 'X-Voice-Project': encodeURIComponent(shownProject) } } : undefined); } catch (e) { j = null; }
    const text = j && typeof j.text === 'string' ? j.text.trim() : '';
    if (!text) return;
    if (historyBusy) { try { await historyBusy; } catch (e) {} }
    const b = bubble('comp', text);
    b.dataset.src = 'computer'; b.dataset.model = 'konputer'; b._t = Date.now() / 1000;
    for (let i = 0; i < 40 && Reader.busy(); i++) await new Promise(r => setTimeout(r, 500));   // the away note finishes first
    if (settings.speak && !inFlight && !recording && !Reader.busy()) Reader.read(b);
  } finally { briefAsking = false; }
}
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'hidden') { awaySeen(); return; }
  const last = awayLast(); awaySeen();
  setTimeout(() => showAway(last).finally(showBriefing), 1200);   // let onResume's history refill start first
});
window.addEventListener('pagehide', awaySeen);
setInterval(() => { if (document.visibilityState === 'visible') awaySeen(); }, 60000);   // a page killed while open still left a mark
if (token && !SELFTEST) { const last = awayLast(); setTimeout(() => showAway(last).finally(showBriefing), 1200); }   // after the first history load has begun

// ---- live caption -----------------------------------------------------------
// The device does no speech recognition of its own, so "see what I am dictating" means
// sending the audio so far back to the desktop for a cheap greedy pass. One request in
// flight at a time; a dropped preview is invisible, a queued one would lag the speaker.
// The words appear IN the message bubble as they are said (class 'you live'); when the
// server's full transcript arrives, that same bubble is filled with it (see showYou).
let previewBusy = false, previewTimer = null, liveYou = null;
var liveShut = false;    // set once the words went to a queued bubble; a new recording clears it
function captionOff() { $('caption').classList.remove('show'); $('caption').textContent = ''; }
function caption(t) {
  if (!t || liveShut) return;
  if (!liveYou || !liveYou.isConnected) { liveYou = bubble('you live', ''); logPin(); }
  setWords(liveYou, t); logEnd();
}
function setWords(el, text) {                      // new words, the module under the message stays put
  const w = el.querySelector(':scope > .mods');
  el.textContent = text; if (w) el.append(w);
}
function liveDrop() { if (liveYou && liveYou.classList.contains('live')) liveYou.remove(); liveYou = null; }
// A recording cut off before it was sent (a cancelled touch, the app left): the words heard so
// far go to the text box, and no live bubble is left behind (session 26).
function keepWords() {
  const t = (liveYou && liveYou.isConnected && liveYou.classList.contains('live')) ? liveYou.textContent.trim() : '';
  if (t && t !== '\u2026') { const x = $('text'); x.value = (x.value ? x.value.trimEnd() + ' ' : '') + t; textFit(); clog('recording cut, kept ' + t.length + ' chars'); }
  liveDrop(); liveShut = true;
}
function b64Bytes(b64) { const bin = atob(b64); const u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); return u; }
async function previewText(wav) {
  const r = await fetch('/api/preview', {
    method: 'POST',
    headers: { 'X-Voice-Token': token, 'Content-Type': 'audio/wav' },
    body: wav
  });
  const d = await r.json();
  return d.text || '';
}
// Streaming: every 0.4 s only the NEW audio goes to /api/stream, which fixes the words it is
// sure of and re-reads just the last couple of seconds (server/sttstream.py). On release the
// tail goes with final=1 at the same moment as the turn, and the turn uses the stream's text
// instead of transcribing the whole recording again — the silence after letting go is the
// tail's pass (~0.5 s), not the whole utterance's.
let streamId = '', streamSent = 0, streamQueued = 0, streamOk = true, pendingStream = '';   // queued: sent, maybe not answered
function f32ToS16(f) {
  const o = new Int16Array(f.length);
  for (let i = 0; i < f.length; i++) { const v = Math.max(-1, Math.min(1, f[i])); o[i] = v < 0 ? v * 32768 : v * 32767; }
  return new Uint8Array(o.buffer);
}
function allChunks() {
  const n = chunks.reduce((a, c) => a + c.length, 0), pcm = new Float32Array(n);
  let off = 0; for (const c of chunks) { pcm.set(c, off); off += c.length; }
  return pcm;
}
async function streamPost(bytes, rate, final) {
  const r = await fetch('/api/stream?id=' + streamId + '&rate=' + rate + (final ? '&final=1' : ''), {
    method: 'POST', headers: { 'X-Voice-Token': token, 'Content-Type': 'application/octet-stream' }, body: bytes });
  if (!r.ok) throw new Error('stream ' + r.status);
  return (await r.json()).text || '';
}
// The shell's audio not yet sent, as s16le PCM. peekFrom(offset) in a newer APK; else peek()
// (the WAV so far, capped at 20 s — past that it can no longer be aligned, so streaming stops
// and the full pass on release takes over). An APK with neither: no live words, nothing breaks.
function nativeFresh() {
  if (typeof Native.peekFrom === 'function') { const b = Native.peekFrom(streamSent); return b ? b64Bytes(b) : null; }
  if (typeof Native.peek !== 'function') { streamOk = false; return null; }
  const b = Native.peek(); if (!b) return null;
  const pcm = b64Bytes(b).subarray(44);
  if (pcm.length >= RATE * 2 * 20) { streamOk = false; return null; }
  return pcm.subarray(streamSent);
}
async function previewTick() {
  if (previewBusy || !recording || !streamOk || !streamId) return;
  let bytes, rate, adv;
  try {
    if (NATIVE()) {
      bytes = nativeFresh(); rate = RATE;
      if (!bytes || bytes.length < RATE * 2 * 0.2) return;
      adv = bytes.length;
    } else {
      rate = ctx ? ctx.sampleRate : RATE;
      const fresh = allChunks().subarray(streamSent);
      if (fresh.length < rate * 0.2) return;
      bytes = f32ToS16(fresh); adv = fresh.length;
    }
  } catch (e) { streamOk = false; return; }
  previewBusy = true; streamQueued = streamSent + adv;
  try {
    const t = await streamPost(bytes, rate, false);
    streamSent += adv;
    if (recording && t) caption(t);
  } catch (e) { streamOk = false; }          // a gap in the stream: the full pass on release takes over
  previewBusy = false;
}
// On release: the rest of the audio, final=1 — not awaited; the turn goes out alongside it
// carrying X-Voice-Stream, and the server waits for this pass instead of starting its own.
async function streamFinish(all, rate, isF32) {
  if (!streamId || !streamOk) return;
  const rest = all.subarray(Math.max(streamSent, streamQueued));   // never wait on a live pass in flight
  pendingStream = streamId;
  streamPost(isF32 ? f32ToS16(rest) : rest, rate, true).then(t => { if (t) caption(t); }).catch(() => {});
  streamId = '';
}
function previewStart() {
  captionOff(); liveDrop(); liveShut = false;
  streamId = Math.random().toString(36).slice(2, 12); streamSent = 0; streamQueued = 0; streamOk = true; pendingStream = '';
  clearInterval(previewTimer);
  previewTimer = setInterval(previewTick, 400);
}
function previewStop() { clearInterval(previewTimer); previewTimer = null; }

// Something was said while a turn is running: an aside goes now, anything else waits. A
// voice utterance has no text yet, so a cheap preview pass decides which it is; if the
// preview cannot say, it waits.
// Continue by voice (session 17): a recording made while the text box holds a draft is only
// transcribed (X-Voice-Draft) and written in where the caret was; nothing is sent.
let draftInto = null;
async function draftInsert(wav) {
  const at = draftInto; draftInto = null; liveDrop(); setStatus('writing…'); clog('draft send ' + (wav && wav.size));
  let j = null;
  try {
    const r = await fetch('/api/turn', { method: 'POST', body: wav,
      headers: { 'X-Voice-Token': token, 'Content-Type': 'audio/wav', 'X-Voice-Draft': '1' } });
    j = await r.json().catch(() => null);
  } catch (e) { setStatus('could not reach konputer'); releaseWake(); return; }
  releaseWake();
  let words = (j && j.transcript || '').trim(); clog('draft got ' + words.length + ' chars');
  if (!words) { setStatus('heard nothing'); return; }
  const t = $('text'), v = t.value, a = Math.min(at.a, v.length), b = Math.min(at.b, v.length);
  const before = v.slice(0, a), after = v.slice(b);
  if (before && !/[.?!]\s*$/.test(before) && !/^I\b/.test(words)) words = words[0].toLowerCase() + words.slice(1);   // mid sentence
  const lead = before && !/\s$/.test(before) ? ' ' : '', tail = after && !/^\s/.test(after) ? ' ' : '';
  t.value = before + lead + words + tail + after;
  const c = (before + lead + words).length; t.setSelectionRange(c, c); t.focus();
  t.dispatchEvent(new Event('input', { bubbles: true }));
  setStatus('ready');
}
// ---- the send window (session 18): after you let go or hit send, the message waits a few seconds
// and a tap on it in that time takes it back, unsent, into the text box.
const GRACE_STOPS = [0, 500, 1000, 2000, 3000];   // Settings → Talk → take back dial (session 18)
const graceMs = () => { const v = +settings.graceMs; return GRACE_STOPS.includes(v) ? v : 2000; };
let graceYou = null, saidIn = null;
function graceSkip(body, contentType, text) {
  if (SELFTEST || !graceMs()) return true;                                            // the dial at off: sent at once
  if (typeof body === 'string' && body.includes('"pick":true')) return true;           // a choice is already a decision
  if (text != null && (isConfirm(text) || isHandover(text) || CLEAR_WORDS.test(text))) return true;
  return false;
}
// resolves true to send, false when the message was taken back
function graceWait(contentType, text) {
  return new Promise(res => {
    const voice = contentType.startsWith('audio/');
    let el;
    if (voice) { el = (liveYou && liveYou.isConnected) ? liveYou : (liveYou = bubble('you live', '…')); }
    else el = bubble('you', text);
    const ms = graceMs();
    el.classList.add('grace'); el.style.setProperty('--grace', ms + 'ms');
    // the take-back window drains as a line of cells (the human, s25), not a smooth bar
    const gc = segBar(); gc.classList.add('grace-cells'); modAttach(el, 'takeback').append(gc); modFit(el);   // its own module (session 26)
    const gcDrop = () => { const m = gc.closest('.mod'); gc.remove(); if (m && !m.childElementCount) m.remove(); modFit(el); };
    const g0 = Date.now(), gIv = setInterval(() => { const f = 1 - (Date.now() - g0) / ms; if (f <= 0 || !gc.isConnected) { clearInterval(gIv); return; } segSet(gc, f, true); }, 60);
    segSet(gc, 1, true);
    let done = false;
    const take = e => {
      if (done) return; done = true; clearTimeout(t);
      e.stopPropagation(); e.preventDefault();
      el.removeEventListener('click', take, true); clearInterval(gIv); gcDrop();
      const words = voice ? (el.textContent || '').replace(/^…$/, '').trim() : text;
      if (voice) { liveShut = true; liveDrop(); if (el.isConnected) el.remove(); } else el.remove();
      try { quiet(); } catch (x) {}
      if (words) { const tb = $('text'); tb.value = tb.value.trim() ? tb.value.trim() + ' ' + words : words; textFit(); }
      buzz('tick'); clog('grace taken back');
      res(false);
    };
    el.addEventListener('click', take, true);
    const t = setTimeout(() => {
      if (done) return; done = true;
      el.removeEventListener('click', take, true);
      el.classList.remove('grace'); el.style.removeProperty('--grace'); clearInterval(gIv);
      el.dataset.sent = '1';
      gcDrop();
      if (!voice) graceYou = el;
      res(true);
    }, ms);
  });
}
async function dispatch(body, contentType, text) {
  if (draftInto && contentType === 'audio/wav') { await draftInsert(body); return; }
  if (!(typeof body === 'string' && body.includes('"pick":true'))) logPin();     // your own words; a tapped choice leaves the chat where it is
  if (typeof tourOn !== 'undefined' && tourOn) tourEnd(true);      // your own words end the first screen, or the message would be hidden behind it
  closeOpenPicks();
  const said = shownProject || '';         // the project it was said in, even if you switch during the wait
  if (!graceSkip(body, contentType, text)) {
    if (!(await graceWait(contentType, text))) return;
  }
  // only a turn that goes out at once takes the bubble over; a queued or outboxed one draws its own
  if (graceYou && (inFlight || attached.length || outbox.some(outboxMine))) { graceYou.remove(); graceYou = null; }
  saidIn = said;
  try { await dispatchNow(body, contentType, text); } finally { saidIn = null; }
  graceYou = null;
}
async function dispatchNow(body, contentType, text) {
  powerWake();
  const files = attached.length;
  if (attached.length) {                      // the server attaches them to this turn; the chat names them
    const names = attached.map(a => '\n\uD83D\uDCCE ' + a.name).join('');
    attached.length = 0; renderAttach();
    if (text != null) setTimeout(() => { const you = [...logEl.querySelectorAll('.you')].pop(); if (you && !(you.dataset.text || you.textContent).includes('\uD83D\uDCCE')) { you.append(names); clipify(you); } }, 400);
  }
  // the outbox goes first: a new typed line joins the back of it, so the order is kept
  if (text != null && contentType === 'application/json' && outbox.some(outboxMine)) { outboxAdd(body, null); outboxFlush(); return; }
  if (!inFlight) { await sendTurn(body, contentType); return; }
  // relay mode: the conversation carries on while Claude works. A tapped choice or a file is
  // for Claude's thread, so those wait their turn.
  if ((currentRouter === 'relay' || currentRouter === 'dictate') && !files && !(typeof body === 'string' && body.includes('"pick":true'))) {
    await sendTurn(body, contentType, { side: true }); return;
  }
  let t = text;
  if (t == null) { try { t = await previewText(body); } catch (e) { t = ''; } }
  if (isAside(t)) { await sendTurn(body, contentType, { side: true }); return; }
  if (t && !files && queueJoin(body, contentType, t)) return;
  enqueue(body, contentType, t ? t : 'queued…');
}

// ---- typed turns --------------------------------------------------------------
// The keyboard is a first-class input: same thread, same server, JSON instead of WAV.
async function sendText() {
  const el = $('text'); let t = el.value.trim();
  if (!t && attached.length) t = 'Have a look at what I attached.';
  if (!t || !token) return;
  el.value = ''; textFit();
  tkHide(); el.blur();                     // sent: the keyboard goes, and you wait for the answer
  if (/^\/clear$/i.test(t)) { quiet(); SpeechOut.prime(); clearDesk(); return; }   // the command, not a message
  const own = ownBody(t); if (own) logPin();
  await dispatch(own || JSON.stringify({ text: t }), 'application/json', t);
}
$('send').onclick = () => {
  if (!document.body.classList.contains('tk-open')) return sendText();
  Promise.race([tkCorrect(/([A-Za-z]+)$/), new Promise(r => setTimeout(r, 700))]).then(sendText);
};
// the commands button: the list opens in its own window over the chat, which stays as it was
// (the human, session 10). No turn, no model; works mid-turn too.
$('cmdBtn').onclick = async () => {
  if (!token) return;
  closeSheet();   // the button lives in the settings sheet now (session 11)
  if (filesEl && filesEl.classList.contains('cmdwin')) { closeFiles(); return; }   // a second tap closes it
  const j = await fetchJSON('/api/commands').catch(() => null);
  commandsBox(j && j.text || '');
};

// ---- photos and files: the paperclip uploads now; the next turn carries them to Claude ----
const attached = [];
filesWaiting = () => attached.length > 0;
function renderAttach() {
  stopSync();
  const row = $('attachRow'); if (!row) return;
  row.textContent = ''; row.hidden = !attached.length && !replyTo;
  if (replyTo) {                              // the message being replied to: tap it to let go
    const c = document.createElement('button'); c.className = 'chip mono reply-chip';
    c.textContent = '\u21A9 ' + replyTo.replace(/\s+/g, ' ').trim() + ' \u2715';
    c.onclick = () => { replyTo = ''; renderAttach(); };
    row.appendChild(c);
  }
  for (const a of attached) {
    const c = document.createElement('button'); c.className = 'chip mono';
    c.textContent = (a.busy ? '… ' : '') + (a.project ? a.project + ' \u203A ' : '') + (a.name.length > 25 ? a.name.slice(0, 13) + '…' + a.name.slice(-9) : a.name) + ' ✕';   // where it goes, before it is sent (session 32)
    c.onclick = async () => {
      if (a.busy) return;
      attached.splice(attached.indexOf(a), 1); renderAttach();
      try { await fetch('/api/upload?drop=' + encodeURIComponent(a.saved), { method: 'POST', headers: { 'X-Voice-Token': token } }); } catch (e) {}
    };
    row.appendChild(c);
  }
}
$('clip').onclick = () => $('fileIn').click();
$('fileIn').onchange = async e => { await uploadFiles(Array.from(e.target.files || [])); e.target.value = ''; };
// Session 19: an image pasted into the text box uploads like the paperclip; text pastes as before.
$('text').addEventListener('paste', e => {
  const files = Array.from((e.clipboardData && e.clipboardData.items) || []).filter(i => i.kind === 'file').map(i => i.getAsFile()).filter(Boolean);
  if (!files.length) return;
  e.preventDefault();
  const at = new Date().toTimeString().slice(0, 8).replace(/:/g, '');
  uploadFiles(files.map((f, i) => new File([f], 'pasted-' + at + (i ? '-' + i : '') + '.' + ((f.type.split('/')[1] || 'png').replace('jpeg', 'jpg')), { type: f.type })));
});
async function uploadFiles(list) {
  for (const f of list) {
    const a = { name: f.name, busy: true, project: tabProject() }; attached.push(a); renderAttach();
    try {
      const r = await fetch('/api/upload', { method: 'POST', body: f,
        headers: { 'X-Voice-Token': token, 'X-File-Name': encodeURIComponent(f.name), 'Content-Type': 'application/octet-stream' } });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || r.status);
      a.busy = false; a.saved = d.path.split('/').pop().replace(/^\d{8}-\d{6}-/, '');
    } catch (err) { attached.splice(attached.indexOf(a), 1); setStatus('upload failed: ' + err.message); }
    renderAttach();
  }
}
$('text').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendText(); } });
// The box grows with what is typed (CSS caps it near six lines, then it scrolls), so the
// whole message stays in view; sent or emptied, it drops back to one line.
let fitLen = 0;
function textFit() {
  const el = $('text'); if (!el || el.tagName !== 'TEXTAREA') return;
  stopSync();
  const grew = el.value.length > fitLen; fitLen = el.value.length;
  // still drafting and only longer: grow in place. Re-measuring in the narrow slot on every
  // keystroke made the screen jump under the phone's keyboard (the human, session 12)
  if (grew && $('composer').classList.contains('drafting')) {
    if (el.scrollHeight > el.clientHeight + 1) {
      const end = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 40;
      el.style.height = el.scrollHeight + 2 + 'px';
      el.style.overflowY = el.scrollHeight > el.clientHeight + 1 ? 'auto' : 'hidden';
      el.scrollTop = el.scrollHeight;
      if (end) logEnd();
    }
    return;
  }
  // while the keyboard is up, or once there is text, the box is your next bubble, under the chat, with
  // the buttons below it; empty and put away, it goes back to its line (v507)
  const box = $('composer'), was = box.classList.contains('drafting');
  const atEnd = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 40;
  box.classList.toggle('drafting', !!el.value || bubbleUp);
  el.style.height = 'auto';
  el.style.height = el.scrollHeight + 2 + 'px';
  el.style.overflowY = el.scrollHeight > el.clientHeight + 1 ? 'auto' : 'hidden';   // a bar only when full
  el.scrollTop = el.scrollHeight;
  if (atEnd || was !== box.classList.contains('drafting')) logEnd();
}
$('text').addEventListener('input', textFit);
// The empty bubble (v507): open with the keyboard, folded with it. Never folded under a finger, or the button being pressed would move away.
let bubbleUp = false, fingerOn = false, wasLast = false;
function boxLast() {                                 // on the last line before the tap: still on it once the keys and the bubble have settled
  if (wasLast) for (const ms of [0, 60, 200]) setTimeout(() => { if (bubbleUp && !fingerOn) logPin(); }, ms);
}
function boxOpen(on) {
  if (on === bubbleUp) return;
  if (!on && fingerOn) { setTimeout(() => { if (bubbleUp && !(tk.on && tkEl() === $('text')) && document.activeElement !== $('text')) boxOpen(false); }, 250); return; }
  bubbleUp = on; $('composer').classList.toggle('keys', on); textFit();
  if (on) boxLast();
  if (on) { if (!tk.on) tk.target = $('text'); tkWords(); }
}
{
  const el = $('text'), open = () => setTimeout(() => { if (document.activeElement === el && (tk.on || !tkEnabled())) boxOpen(true); }, 0);
  for (const ev of ['pointerdown', 'pointerup', 'pointercancel']) document.addEventListener(ev, e => {
    fingerOn = ev === 'pointerdown'; if (fingerOn && e.target === el) wasLast = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 40;
  }, true);
  el.addEventListener('focus', open); el.addEventListener('click', open);
  // konputer's own keys come up under the finger and move the box away from it, so the caret is put there by hand
  el.addEventListener('pointerdown', () => document.addEventListener('pointerup', () => setTimeout(() => {
    if (!tk.on || tkEl() !== el) return; if (document.activeElement !== el) el.focus({ preventScroll: true }); if (bubbleUp) boxLast(); else boxOpen(true);
  }, 60), { once: true, capture: true }));
  el.addEventListener('blur', () => setTimeout(() => { if (document.activeElement !== el && !(tk.on && tkEl() === el)) boxOpen(false); }, 250));
  // Android's back key puts the phone's keyboard away but leaves the caret: the page growing back tells
  const tall = () => (window.visualViewport ? visualViewport.height : innerHeight); let low = tall();
  (window.visualViewport || window).addEventListener('resize', () => {
    const h = tall(); if (h < low) low = h;
    if (h - low > 120) { low = h; if (!tk.on && document.activeElement === el) { el.blur(); } }
  });
}

// ---- history ----------------------------------------------------------------
// The turns live in Claude Code's session file on the desktop; the phone starts each launch
// with an empty log. LOG pulls the real conversation so the record is not invisible.
let histKey = '', histMark = null;   // what the last redraw drew, and one element of it
let historyBusy = null;      // the refill in progress, so showAway's note is not wiped by it
function loadHistory(quiet, last) {
  const p = loadHistoryNow(quiet, last);
  historyBusy = p; p.finally(() => { if (historyBusy === p) historyBusy = null; });
  return p;
}
function drawTurn(t) {
  if (t.who === 'trail') return trailLine(t.why, t.at);
  if (t.who === 'sep') { const m = bubble(t.kind === 'session' ? 'proj-mark sess-mark' : 'proj-mark', t.text); m.setAttribute('role', 'separator'); m._t = t.t; return m; }
  const el = bubble(t.who === 'user' ? 'you' : 'comp', t.text);
  if (t.who === 'computer' || t.who === 'doc') { el.dataset.src = 'computer'; el.dataset.model = 'konputer'; if (t.who === 'doc') el.classList.add('doc'); }
  else if (t.who === 'local' && t.prov) { el.dataset.src = 'cloud'; el.dataset.model = String(t.prov); }
  else if (t.who === 'local') markLocal(el, currentLocalModel); else if (t.who !== 'user') markClaude(el, t.model);
  if (t.who !== 'user') { modPictures(el); if (!t.past) modsRun(el, t.t || 0); }   // a past session only shows
  if (t.who !== 'user' && t.t && !t.old) waitTimer(el, t.text, t.t * 1000);
  if (t.who === 'computer' && /^Here are the animations/.test(t.text)) animList(el);
  el._t = t.t || 0;
  return el;
}
// ---- the chat is never wiped to catch up (the human, session 24: "replacing and refreshing feels
// cheap"). When the log moves, the saved turns are matched against what is already on screen: the
// ones drawn before stay, the live bubbles of the turn that just ended are kept as the saved turns
// they are, and only what is new is drawn. Anything that does not line up gets the old full redraw.
let histDrawn = [], histOlderN = 0;            // [{k, el}]: the saved turns on screen, in order
const turnKey = t => [t.who, t.t || 0, t.text || ''].join('\u0001');
const flatText = el => bubbleText(el).replace(/\s+/g, ' ').trim();
const ON_ITS_WAY = '.you.grace, .you[data-sent]';        // said, and not with konputer yet: no redraw may take it (v484)
function historyMerge(now) {
  if (!histDrawn.length || histDrawn.some(x => x.el && !x.el.isConnected)) return false;
  const keys = now.map(turnKey), old = histDrawn.map(x => x.k);
  let off = -1;                                 // the window may have slid: old's tail is now's head
  for (let o = 0; o < old.length && off < 0; o++) {
    const n = old.length - o; if (n > keys.length) continue;
    let ok = true; for (let i = 0; i < n && ok; i++) ok = old[o + i] === keys[i];
    if (ok) off = o;
  }
  if (off < 0) return false;
  const kept = histDrawn.slice(off), fresh = now.slice(old.length - off);
  const lastEl = [...kept].reverse().map(x => x.el).find(Boolean);
  if (!lastEl) return false;
  if (!fresh.length) return true;
  const live = [];                              // what the turn drew after the last saved one
  for (let n = lastEl.nextElementSibling; n; n = n.nextElementSibling)
    if (n.matches('.you, .comp') && !n.matches('.outbox, .quiet-you, .dim, .ack, .proj-mark') && !n.matches(ON_ITS_WAY) && !n.hidden) live.push(n);
  const drawn = fresh.map(t => ({ t, el: drawTurn(t) }));
  let li = 0; const out = [];
  for (const d of drawn) {
    const L = live[li], el = d.el;
    if (L && el && el.classList.contains('you') === L.classList.contains('you') && flatText(el) === flatText(L)) {
      if (el.dataset.model) { L.dataset.src = el.dataset.src; L.dataset.model = el.dataset.model; }   // same tag, no swap
      L._t = el._t; if (el._modQ && !L._modQ) L._modQ = el._modQ; el.remove(); if (L.classList.contains('comp')) { modPictures(L); modsRun(L, L._t || 0); } out.push({ k: turnKey(d.t), el: L }); li++;   // the kept live bubble gets its modules too (s25)
    } else out.push({ k: turnKey(d.t), el });
  }
  // the turn that runs now is not saved yet: what it has drawn below the saved ones stays (v484)
  if (li < live.length && !(inFlight && li === drawn.length)) { drawn.forEach(d => d.el && d.el.isConnected && d.el.remove()); return false; }
  histDrawn = kept.concat(out);
  return true;
}
async function loadHistoryNow(quiet, last) {
  if (!token) return;
  if (typeof tourOn !== 'undefined' && tourOn) return;   // the first screen has the chat; it redraws when done
  if (!quiet) setStatus('loading log…');
  try {
    const r = await fetch('/api/transcript', { headers: { 'X-Voice-Token': token } });
    const d = await r.json();
    const now = last ? (d.turns || []).slice(-last) : (d.turns || []);
    const first = now.length && now[0].t ? now[0].t : Date.now() / 1000;
    // another chat, or the window slid past where the scroll-back starts: the old pages no longer join on
    if (olderTurns.length && ((d.session && d.session !== histSession) || first > olderEdge)) olderReset();
    const sameChat = !d.session || d.session === histSession;   // read before it is moved on
    if (d.session) histSession = d.session;
    const door = () => { if (!olderTurns.length) olderDone = !!d.whole; if (d.whole) sessPrev = d.prev || null; doorPlace(); };
    const key = JSON.stringify([d.turns, last, olderTurns.length]);
    if (quiet && key === histKey && histMark && histMark.isConnected) { door(); setStatus('ready'); return; }
    const top = logEl.scrollTop, stay = sameChat && logAway();      // reading further up: a redraw leaves you there
    if (quiet && sameChat && olderTurns.length === histOlderN && historyMerge(now)) {   // caught up in place
      histKey = key; histMark = (histDrawn.find(x => x.el) || {}).el || null; histFirst = first;
      pickMarks(); outboxRender(); pendingRender(); door();
      logEnd();
      setStatus('ready'); return;
    }
    histKey = key; histMark = null; histDrawn = []; histOlderN = olderTurns.length;
    const onWay = sameChat ? [...logEl.children].filter(n => n.matches(ON_ITS_WAY + ', .what')) : [];
    logWipe();
    for (const t of olderTurns) drawTurn(t);
    histFirst = first;
    for (const t of now) { const el = drawTurn(t); histDrawn.push({ k: turnKey(t), el }); if (!histMark) histMark = el; }
    logEl.append(...onWay);
    sdPlace();
    pickMarks();
    outboxRender();
    pendingRender();
    door();
    if (stay) logEl.scrollTop = top; else logPin();
    setStatus('ready');
  } catch (e) { outboxRender(); if (!quiet) setStatus('log failed: ' + e.message); }
}
// ---- one session, one screen (the human, session 32): the chat holds this session only. Scrolling up
// brings its earlier turns, a page at a time, and stops at its start, where a door opens the session
// before it in a window of its own.
let sessPrev = null;                // {sid, name, when}: the session before this one
function sessDoor(p) {
  const b = document.createElement('button'); b.type = 'button'; b.className = 'sess-door';
  const a = document.createElement('span'), n = document.createElement('small');
  a.textContent = '\u2190 Previous session'; n.textContent = p.name || p.when; b.append(a, n);
  b.onclick = () => pastSession(p); return b;
}
function doorPlace() {
  const was = logEl.querySelector(':scope > .sess-door'), want = olderDone && sessPrev;
  if (was && want && was._sid === sessPrev.sid) { if (logEl.firstElementChild !== was) logEl.prepend(was); return; }
  if (was) was.remove();
  if (want) {                         // what you are reading stays under your eyes
    const d = sessDoor(sessPrev), h = logEl.scrollHeight, top = logEl.scrollTop; d._sid = sessPrev.sid; logEl.prepend(d);
    if (logStuck()) logEnd(); else logEl.scrollTop = top + (logEl.scrollHeight - h);
  }
}
let olderTurns = [], olderDone = false, olderBusy = false, olderGen = 0, olderEdge = 0;
let histFirst = Date.now() / 1000, histSession = '';
function olderReset() { sessPrev = null; olderTurns = []; olderDone = false; olderBusy = false; olderGen++; }
async function loadOlder() {
  if (olderBusy || olderDone || !token) return;
  olderBusy = true;
  const gen = olderGen;
  try {
    const before = olderTurns.length ? olderTurns[0].t : histFirst;
    const d = await fetchJSON('/api/transcript?before=' + before);
    if (gen !== olderGen) return;                       // a switch or a new chat while it loaded: not ours
    const got = (d && d.turns || []).map(t => Object.assign(t, { old: true }));
    if (!olderTurns.length) olderEdge = before;
    if (d && d.whole) { olderDone = true; sessPrev = d.prev || null; }
    if (!got.length) { olderDone = true; doorPlace(); return; }
    olderTurns = got.concat(olderTurns);
    const h = logEl.scrollHeight, top = logEl.scrollTop, n = logEl.children.length;
    for (const t of got) drawTurn(t);
    const fresh = [...logEl.children].slice(n), first = logEl.firstChild;
    for (const el of fresh) logEl.insertBefore(el, first);
    doorPlace();
    logEl.scrollTop = top + (logEl.scrollHeight - h);
    histKey = '';                       // the next redraw keeps them
  } catch (e) {} finally { if (gen === olderGen) olderBusy = false; }
}
logEl.addEventListener('scroll', () => { if (logEl.scrollTop < 80) loadOlder(); }, { passive: true });
{ // an empty or short chat cannot scroll: a pull down at the top does the same
  let y0 = null;
  logEl.addEventListener('touchstart', e => { y0 = logEl.scrollTop <= 0 ? e.touches[0].clientY : null; }, { passive: true });
  logEl.addEventListener('touchmove', e => { if (y0 !== null && e.touches[0].clientY - y0 > 60) { y0 = null; loadOlder(); } }, { passive: true });
}
if (!SELFTEST) setTimeout(() => loadHistory(true, 80), 50);   // always: the screen starts with the conversation
if (token) setTimeout(() => { refreshStatus(); seedResume(); }, 400);
if (token && !SELFTEST) setTimeout(() => Promise.all([fetchJSON('/api/models').catch(() => null), fetchJSON('/api/sessions?projects=1').catch(() => null)])
  .then(([m, sx]) => { if (m || sx) pickerLast = { m, sx }; }), 1500);   // so the first open is instant too
if (token && QS.get('picker') === '1' && !SELFTEST) setTimeout(openPicker, 450);

// ---- one button, one gesture (v488) ---------------------------------------------
// A walkie-talkie: it records while held and sends on release. The mic never opens by itself on a phone or in a browser.
// Only the TV add-on's voice button (tv.js) opens it hands-free, since a remote sends no release: autoWatch ends that one.
const AUTO_SPEECH = 1500, AUTO_QUIET = 600, IDLE_LABEL = 'HOLD: MEMO';
let autoListening = false, autoTimer = null, pressed = false;
let assistOpen = false;
const ASSIST_MAX_MS = 180000;
let ASSIST_PAUSE_MS = 3000;                 // the TV view waits longer (tv.js)
window.assistTalk = () => true;             // the power button opens the app and nothing more
const idleLabel = () => IDLE_LABEL;

function autoWatch() {
  const t0 = Date.now(); let heard = false, lastLoud = 0;
  clearInterval(autoTimer);
  autoTimer = setInterval(() => {
    if (!autoListening || !recording) { autoStop(); return; }
    const now = Date.now();
    if (hasLevel()) {
      let lv = 0;
      if (NATIVE()) { try { lv = +Native.level() || 0; } catch (e) {} meter(Math.min(1, lv / 8000)); }
      else lv = webLevel;                           // the browser's capture node keeps it fresh
      if (lv > AUTO_SPEECH) { heard = true; lastLoud = now; }
      if (heard && lv < AUTO_QUIET && now - lastLoud > ASSIST_PAUSE_MS) { autoStop(); endTalk(); return; }
    }
    if (now - t0 > ASSIST_MAX_MS) { autoStop(); endTalk(); }
  }, 100);
}
// A level to detect pauses with: the shell's meter, or a browser's own capture node.
function hasLevel() { return NATIVE() ? nativeHas('level') : true; }
function autoStop() { clearInterval(autoTimer); autoTimer = null; autoListening = false; assistOpen = false; }
function autoCancel() {          // drop the capture without sending it
  autoStop();
  if (recording) { if (NATIVE()) { try { Native.cancel(); } catch (e) {} recording = false; } else stopRec(); }
  talkBtn.classList.remove('rec'); talkBtn.textContent = idleLabel();
  meterOff(); setStatus('ready'); releaseWake();
}

// ---- wire the button --------------------------------------------------------
let downAt = 0;
// The Android shell binds volume-down to these: hold to talk, tap for real volume.
window.keyTalkStart = () => beginTalk();
// The other volume key confirms (session 18): held, it fills the newest Confirm on screen like a
// finger would and presses it. '0' = no Confirm showing, so the shell changes the volume instead.
let keyConf = null;
window.keyConfirmStart = () => {
  const last = [...logEl.querySelectorAll(':scope > .comp')].pop();      // only the newest reply's Confirm, never a stale one
  const li = last && [...last.querySelectorAll('.md-list:not(.answered) > li.pick')]
    .find(l => /^(confirm|make it so)\b/i.test(l.textContent.trim()));
  keyConf = li || null;
  if (!li) return '0';
  holdStop(); holdEl = li; holdAt = performance.now(); li.classList.add('holding');
  const tick = () => {
    if (holdEl !== li) return;
    const p = Math.min(1, (performance.now() - holdAt) / HOLD_LONG);
    li.style.setProperty('--hold', p.toFixed(3)); li.classList.toggle('hot', p > .6);
    if (p < 1) { holdRaf = requestAnimationFrame(tick); return; }
    holdStop(); buzz('tick'); li._heldAt = Date.now(); pickChoose(li, true);
  };
  holdRaf = requestAnimationFrame(tick);
  return '1';
};
window.keyConfirmStop = () => { const was = keyConf; keyConf = null; if (!was) return '0'; if (holdEl === was) holdStop(); return '1'; };
window.keyTalkStop  = () => endTalk();

// The phone is reading an answer and the button is pressed: the speech stops at once and the held memo is a new turn.
let cutAt = '';
// Stop the speech, remember where. False when not speaking.
function bargeStop() {
  // Reader.busy(): a tracked read; an older shell without sayId just speaks, so ask the engine
  const talking = Reader.busy() || (nativeSpeech() && SpeechOut.speaking());
  if (!talking || recording || autoListening) return false;
  cutAt = Reader.where();                           // the next turn tells Claude where it was stopped
  hush();
  try { SpeechOut.stop(); } catch (err) {}
  return true;
}
// A stiff button slips: letting go for under half a second does not end a held memo. The send
// waits RELEASE_GAP_MS, and a press inside it carries the same recording on (session 18).
const RELEASE_GAP_MS = 500;
let gapT = null;
talkBtn.addEventListener('pointerdown', e => {
  e.preventDefault();
  if (gapT) { clearTimeout(gapT); gapT = null; pressed = true; try { talkBtn.setPointerCapture(e.pointerId); } catch (err) {} return; }
  try {                                               // diagnostics: what the page believed at the press
    fetch('/api/clientlog', { method: 'POST', headers: { 'X-Voice-Token': token, 'Content-Type': 'text/plain' },
      body: 'press reader=' + Reader.state() + ' srv=' + (srvVoice() || '-') + ' native=' + nativeSpeech()
        + ' speaking=' + (function () { try { return SpeechOut.speaking(); } catch (x) { return 'err'; } })()
        + ' sayId=' + (function () { try { return SpeechOut.has('sayId'); } catch (x) { return 'err'; } })()
        + ' inFlight=' + inFlight + ' rec=' + recording + ' auto=' + autoListening }).catch(() => {});
  } catch (x) {}
  SpeechOut.prime();                                  // the browser chirp needs a gesture-born context
  bargeStop();
  if (autoListening && assistOpen) { autoStop(); endTalk(); return; }   // the power button's recording: a tap sends it
  if (autoListening) { autoCancel(); return; }        // it opened the mic itself; the tap says "no"
  try { talkBtn.setPointerCapture(e.pointerId); } catch (err) {}
  { const t = $('text'); draftInto = t && (t.value.trim() || (ownFor && ownFor.isConnected)) ? { a: t.selectionStart, b: t.selectionEnd } : null; if (draftInto || micHeld) clog('talk down draft=' + !!draftInto); }   // text in the box: continue it (session 17)
  pressed = true;
  beginTalk();
});
talkBtn.addEventListener('pointerup', e => {
  e.preventDefault();
  if (!pressed) return;
  pressed = false;
  if (talkBtn.classList.contains('rec')) gapT = setTimeout(() => { gapT = null; if (talkBtn.classList.contains('rec')) endTalk(); }, RELEASE_GAP_MS);
});

// Space bar = the talk button, for the web app at a keyboard: hold to record a memo, the same
// press and release the button gets. Never while typing in a field.
let spaceDown = false;
function typingIn(t) { return t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable); }
document.addEventListener('keydown', e => {
  if (e.code !== 'Space' || e.repeat || spaceDown || typingIn(e.target)) return;
  e.preventDefault(); spaceDown = true;
  talkBtn.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 1, bubbles: true, cancelable: true }));
});
document.addEventListener('keyup', e => {
  if (e.code !== 'Space' || !spaceDown) return;
  e.preventDefault(); spaceDown = false;
  talkBtn.dispatchEvent(new PointerEvent('pointerup', { pointerId: 1, bubbles: true, cancelable: true }));
});

async function beginTalk(auto) {
  if (!token) { $('tokenbar').classList.add('show'); return; }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    setStatus('no mic API (insecure context?)');
    return;
  }
  screenGone();                                    // all app sound stops before the mic opens; the reading keeps its place
  primeSpeech(); grabWake(); SpeechOut.prime();   // opens/resumes the audio context on the gesture
  downAt = Date.now();
  talkBtn.classList.add('rec');
  talkBtn.textContent = auto ? 'LISTENING, TAP TO SEND' : 'LISTENING, RELEASE TO SEND';
  try {
    await startRec();
    chirp(0);                                     // the first of the turn's two: it is listening
    previewStart();
    setStatus('listening…');
    if (auto && !autoListening) { autoListening = true; autoWatch(); }
  } catch (err) {
    talkBtn.classList.remove('rec');
    talkBtn.textContent = IDLE_LABEL;
    // Name the actual failure — these are four different problems with four different fixes.
    const n = (err && err.name) || 'Error';
    const why = {
      NotAllowedError:  'mic blocked, reset the site/app permission',
      NotFoundError:    'no microphone found',
      NotReadableError: 'mic busy, another app holds it',
      SecurityError:    'insecure context, must be the https URL',
      NotSupportedError:'audio unsupported on this device',
      AbortError:       'audio start aborted',
      NativeError:      (err && err.message) || 'native capture failed'
    }[n] || (n + ': ' + ((err && err.message) || '?'));
    setStatus(why);
    bubble('comp dim', 'Capture failed, ' + n + ': ' + ((err && err.message) || '') );
    showDiag();        // say which of app / permission / hardware is actually at fault
    hardRelease();     // never leave the mic held after a failure
    releaseWake();
  }
}

async function endTalk() {
  previewStop(); autoStop();
  talkBtn.classList.remove('rec'); talkBtn.textContent = idleLabel();
  if (!recording) return;
  const held = Date.now() - downAt;

  if (NATIVE()) {
    recording = false;
    let r;
    try { r = JSON.parse(Native.stop()); }
    catch (err) { setStatus('capture failed'); releaseWake(); showDiag(); return; }
    if (r.error) bubble('comp dim', 'Capture note: ' + r.error);
    if (held < 350 || r.samples < RATE / 4) {
      if (inFlight) { await cancelTurn(); return; }
      liveDrop(); setStatus('too short'); releaseWake(); return;
    }
    // Recorded fine, but every sample is silence. That is not a bug in this app: it is what
    // Android's global Microphone-access switch does — permission intact, samples all zero.
    if (r.silent) {
      liveDrop(); setStatus('microphone is muted');
      bubble('comp dim',
        'Recorded ' + (r.samples / RATE).toFixed(1) + 's of pure silence (peak ' + r.peak + '/32767).\n' +
        'The microphone opened but is delivering nothing. That is almost always Android\'s\n' +
        'global mic switch: Settings > Security & privacy > Privacy controls > Microphone access,\n' +
        'or the "Mic access" tile in Quick Settings. Turn it on and try again.');
      announce('The microphone is muted. Check the global microphone switch in settings.');
      releaseWake();
      return;
    }
    await streamFinish(b64Bytes(r.wav).subarray(44), RATE, false);
    await dispatch(b64ToBlob(r.wav, 'audio/wav'), 'audio/wav');
    return;
  }

  const { pcm, rate } = stopRec();
  if (held < 350 || pcm.length < rate / 4) {
    if (inFlight) { await cancelTurn(); return; }
    liveDrop(); setStatus('too short'); releaseWake(); return;
  }
  await streamFinish(pcm, rate, true);
  await dispatch(toWav(pcm, rate), 'audio/wav');
}

talkBtn.addEventListener('pointercancel', () => {
  pressed = false;                    // no pointerup follows a cancel: a stuck press held updates back
  autoStop();
  talkBtn.classList.remove('rec'); talkBtn.textContent = idleLabel();
  previewStop();
  if (recording) { if (NATIVE()) { try { Native.cancel(); } catch (e) {} recording = false; } else stopRec(); }
  keepWords();
  setStatus('cancelled'); releaseWake();
});

setStatus('ready');

// ---- self-test ---------------------------------------------------------------
// /?selftest=1 drives the whole client path with no human: capture -> WAV -> POST -> SSE.
// Run under Chrome with --use-fake-device-for-media-stream so there is a synthetic mic.
// Every line is prefixed [SELFTEST] so the harness can grep the console.
if (SELFTEST) {
  (async () => {
    const L = (...a) => console.log('[SELFTEST]', ...a);
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    try {
      L('start; token', token ? 'present' : 'MISSING');
      L('settings chirp=' + settings.chirp + ' speak=' + settings.speak);

      // ?stub=tone|silent installs a fake Android bridge so the NATIVE branch — which no
      // desktop browser can reach — is exercised for real: start/stop, base64 -> Blob, the
      // muted-microphone verdict, and the diagnostics readout.
      // ?nospeech=1 removes the Web Speech API, as Android WebView has none. Reproduces the
      // phone: status reaches "working…" and then nothing else renders.
      if (QS.get('nospeech') === '1') {
        window.SpeechSynthesisUtterance = undefined;   // the constructor is a plain writable global
        try { Object.defineProperty(window, 'speechSynthesis', { value: undefined, configurable: true }); }
        catch (e) {}                                     // getter-only on some builds; the ctor alone suffices
        L('web speech API removed; SpeechSynthesisUtterance =', typeof SpeechSynthesisUtterance);
      }
      const stub = QS.get('stub');
      if (stub) {
        const secs = 1.5, n = Math.floor(RATE * secs);
        const pcm = new Uint8Array(n * 2);
        if (stub === 'tone') {
          for (let i = 0; i < n; i++) {
            const v = Math.round(9000 * Math.sin(2 * Math.PI * 440 * i / RATE));
            pcm[i * 2] = v & 0xff; pcm[i * 2 + 1] = (v >> 8) & 0xff;
          }
        }                                   // 'silent' leaves the buffer as zeros
        const hdr = new Uint8Array(await toWav(new Float32Array(0), RATE).arrayBuffer());
        const wav = new Uint8Array(44 + pcm.length);
        wav.set(hdr.slice(0, 44)); wav.set(pcm, 44);
        const dv = new DataView(wav.buffer);
        dv.setUint32(4, 36 + pcm.length, true); dv.setUint32(40, pcm.length, true);
        let bin = ''; for (const b of wav) bin += String.fromCharCode(b);
        let peak = 0;
        for (let i = 0; i < n; i++) {
          const v = dv.getInt16(44 + i * 2, true); if (Math.abs(v) > peak) peak = Math.abs(v);
        }
        window.__spoke = [];
        // The v4 bridge, as the phone would inject it: voices and the tone kinds included.
        let curVoice = '';
        const fakeVoices = [
          { name: 'en-us-x-tpf-local', locale: 'en-US', quality: 400, network: false },
          { name: 'en-us-x-iom-network', locale: 'en-US', quality: 500, network: true },
          { name: 'en-gb-x-gba-local', locale: 'en-GB', quality: 300, network: false }
        ];
        window.Speech = {
          speak: t => { window.__spoke.push(t); L('Speech.speak:', t.slice(0, 80)); },
          stop: () => {}, speaking: () => false,
          voices: () => JSON.stringify(fakeVoices),
          current: () => curVoice,
          setVoice: v => { curVoice = v || ''; }, setRate: () => {},
          preview: t => L('Speech.preview:', t.slice(0, 40)),
          chirp: k => { window.__chirps.push(+k); L('Speech.chirp:', k); }
        };
        window.Native = {
          available: () => true,
          start: () => '',
          cancel: () => {},
          stop: () => JSON.stringify({ wav: btoa(bin), samples: n, peak,
                                       silent: peak < 24, error: null }),
          diag: () => JSON.stringify({ sdk: 34, device: 'stub Pixel', permission: true,
                                       minBuffer: 1280, audioRecord: 'INITIALIZED', note: '' })
        };
        _nativeCache = null;
        L('stub installed:', stub, '| NATIVE() =', NATIVE());
        if (!NATIVE()) throw new Error('stub not picked up');
      }
      let pass = false;
      const sayText = QS.get('say');
      if (sayText) {
        // ?say=<text>: a typed turn through the real sendTurn, to drive the SSE branch
        // (transcript, say, done) — the capture stubs never reach it, whisper hears nothing.
        await sendTurn(JSON.stringify({ text: sayText }), 'application/json');
        await sleep(700);                              // the answer chirp holds speech ~450 ms
        document.querySelectorAll('#log > div').forEach(
          d => L('  bubble[' + d.className + ']', d.textContent.slice(0, 120)));
        const answered = document.querySelectorAll('#log .comp').length > 0;
        const ready    = statusEl.textContent === 'ready';
        const spoke    = stub ? (window.__spoke || []).length > 0 : true;
        const chirpsOk = same(window.__chirps, [1]);
        L('typed turn answered:', answered, '| returned to ready:', ready, '| spoke:', spoke, '| chirps ok:', chirpsOk);
        pass = answered && ready && spoke && chirpsOk;
      } else if (stub) {
        // Drive the real handlers, not a private copy of the logic.
        talkBtn.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 1, bubbles: true }));
        await sleep(60);
        if (!recording) throw new Error('native startRec did not set recording');
        L('native start ok');
        downAt = Date.now() - 900;                     // clear the 350 ms hold minimum
        // A hold sends on release.
        talkBtn.dispatchEvent(new PointerEvent('pointerup',
                                               { pointerId: 1, bubbles: true }));
        await sleep(400);
        if (stub === 'silent') {
          const muted = statusEl.textContent === 'microphone is muted';
          L('silent verdict:', statusEl.textContent);
          const chirpsOk = same(window.__chirps, [0]);
          L('chirps ok:', chirpsOk);
          pass = muted && chirpsOk;
        } else {
          for (let i = 0; i < 100 && statusEl.textContent !== 'ready'; i++) await sleep(300);
          await sleep(700);                            // the answer chirp holds speech ~450 ms
          L('status:', statusEl.textContent);
          document.querySelectorAll('#log > div').forEach(
            d => L('  bubble[' + d.className + ']', d.textContent.slice(0, 120)));
          const answered = document.querySelectorAll('#log .comp').length > 0;
          const ready    = statusEl.textContent === 'ready';
          const spoke    = (window.__spoke || []).length > 0;
          const chirpsOk = same(window.__chirps, [0, 1]);
          L('server answered:', answered, '| returned to ready:', ready, '| native speech calls:', (window.__spoke || []).length, '| chirps ok:', chirpsOk);
          pass = answered && ready && spoke && chirpsOk;
        }
  } else {
        await startRec();
        L('startRec ok; ctx rate', ctx.sampleRate);
        await sleep(1200);
        const { pcm, rate } = stopRec();
        L('stopRec ok; samples', pcm.length, 'rate', rate);
        if (!pcm.length) throw new Error('captured zero samples');
        const wav = toWav(pcm, rate);
        L('wav bytes', wav.size);
        await sendTurn(wav, 'audio/wav');
        const replies = document.querySelectorAll('.comp').length;
        L('turn complete; reply bubbles', replies);
        pass = replies > 0;
      }
      // The newer surfaces: voices via the sheet's own loader, the panel state, the statusline.
      if (stub || QS.get('picker') === '1') {
        $('picker').click();                           // the button's own handler
        const p = await loadPicker();                  // and wait for both lists
        L('picker models=' + p.models + ' sessions=' + p.sessions,
          '| panel hidden:', $('pickerPanel').hidden, '| target:', JSON.stringify(pickerTarget));
        document.querySelectorAll('#pickSessions .pick-proj').forEach(
          r => L('  project[' + (r.dataset.current || '0') + ']', r.textContent.slice(0, 80)));
        closePicker();
      }
      const nVoices = await loadVoices();
      L('voices', nVoices);
      if (stub && !nVoices) { L('expected a voice'); pass = false; }
      await refreshStatus();
      const act = $('activity'); L('activity', act ? act.dataset.state : 'none');
      const sl = $('statusline'); L('statusline', sl ? sl.textContent.length : -1);
      L('chirps', JSON.stringify(window.__chirps));
      L('RESULT', pass ? 'PASS' : 'FAIL');
    } catch (e) {
      L('chirps', JSON.stringify(window.__chirps));
      L('RESULT FAIL', (e && e.name) + ': ' + (e && e.message));
    }
    L('END');
    setTimeout(() => window.close(), 200);
  })();
}


// ---- shut down: the session's close as messages in the chat (session 14) ------------------
// The power button opens the SAVE / SCREEN OFF pop-up (sdPop), both held (session 17). SAVE sends "shut down", which
// the server turns into the project's own closer (/standby, … from its .ritual.conf), forced to
// Claude; every real step the desk reports (each tool call) arrives as its own small message,
// ticked when the next one starts. When it is done a message offers SCREEN OFF, which types
// /clear at the desk, posts "Cleared" and switches the chat off until something is said or typed.
// The messages are live, not history: a redraw puts each back where it belongs by time.
let wrapping = false, wrapSteps = 0, sdLive = [], sdStep = null;
function sdPost(cls, text, picks) {
  const el = bubble('comp sd ' + cls, text);
  if (cls !== 'sd-step') { el.dataset.src = 'computer'; el.dataset.model = 'konputer'; }   // a step is one bare line
  el._t = Date.now() / 1000;
  if (picks) {
    const ul = document.createElement('ul'); ul.className = 'md-list sd-picks';
    for (const [act, label, what] of picks) {
      const li = document.createElement('li'); li.dataset.act = act;
      const b = document.createElement('span'); b.textContent = label; li.appendChild(b);
      if (what) { const w = document.createElement('small'); w.textContent = what; li.appendChild(w); }
      pickItem(li); ul.appendChild(li);
    }
    el.appendChild(ul);
  }
  sdLive.push(el);
  logEnd();
  return el;
}
// after a redraw: each live message goes back before the first turn that came after it
function sdPlace() {
  for (const el of sdLive) {
    // a screen off line ends a session: it stays above the new session that follows, even when the
    // phone's clock (its _t) runs a little ahead of the server's (the session line's _t, session 18)
    const late = el.classList.contains('clear-mark') ? 120 : 0;
    const after = [...logEl.children].find(c => c !== el && !c.classList.contains('sd') &&
      (c._t > el._t || (late && c.classList.contains('sess-mark') && c._t > el._t - late)));
    if (after) logEl.insertBefore(el, after); else logEl.appendChild(el);
  }
}
// ---- stopping a reply leaves a slim line in the chat, so an answer that ends halfway explains itself (session 18; until v494 every
// setting did, and twenty lines of them said nothing at a glance). Only a real tap (isTrusted). Kept per project for a day.
function actKey() { return 'comms.acts.' + (shownProject || ''); }
function actLoad() { try { return (JSON.parse(localStorage.getItem(actKey())) || []).filter(a => a.id === 'stopBtn' && Date.now() / 1000 - a.t < 86400); } catch (e) { return []; } }
function actDraw(a) {
  const el = bubble('sd act-mark', a.text);
  el.dataset.act = a.id; el._t = a.t; el.title = new Date(a.t * 1000).toTimeString().slice(0, 5);
  sdLive.push(el); return el;
}
function actRestore() { for (const a of actLoad()) actDraw(a); sdPlace(); }
function actOn(e) {
  if (!e.isTrusted || !shownProject || !(e.target instanceof Element) || !e.target.closest('#stopBtn')) return;
  const a = { id: 'stopBtn', text: 'stopped', t: Date.now() / 1000 };
  try { localStorage.setItem(actKey(), JSON.stringify([...actLoad(), a].slice(-60))); } catch (x) {}
  actDraw(a); logEnd();
}
document.addEventListener('click', actOn, true);
function sdForget() { sdLive.forEach(el => el.remove()); sdLive = []; sdStep = null; }
function logWipe() { [...logEl.childNodes].forEach(n => n.remove()); }
function sdTick() { if (sdStep) sdStep.classList.add('ok'); sdStep = null; }
$('wrapBtn').onclick = async () => {
  wrapSuggest(false);                            // seen: the nudge has done its job
  if (wrapping) { setStatus('shutting down, see the chat'); return; }
  if (inFlight) { setStatus('busy, shut down when this turn is done'); return; }
  sdPopToggle();
};
// The power button opens a small pop-up over itself: SAVE and SCREEN OFF, each a word and one
// line, both held (the human, session 17: a pop-up, half the size of the chat version). Nothing
// lands in the chat until one is held. A tap outside, Escape or the power button closes it.
let sdPopOpen = false;
function sdPopToggle(open = !sdPopOpen) {
  const pop = $('sdPop'); sdPopOpen = open; pop.hidden = !open;
  $('wrapBtn').setAttribute('aria-expanded', String(open));
  if (!open) return;
  const r = $('wrapBtn').getBoundingClientRect();
  pop.style.left = Math.max(8, r.left) + 'px'; pop.style.bottom = (innerHeight - r.top + 6) + 'px';
}
$('wrapGo')._holdDone = () => { sdPopToggle(false); sdAct('save'); };
$('wrapClear')._holdDone = () => { sdPopToggle(false); sdAct('clear'); };
document.addEventListener('pointerdown', e => {
  if (sdPopOpen && !e.target.closest('#sdPop, #wrapBtn')) sdPopToggle(false);
}, true);
document.addEventListener('keydown', e => { if (sdPopOpen && e.key === 'Escape') sdPopToggle(false); });
// SAVE runs only on a free line, as its own turn, and never waits in the outbox: a shut down that
// went out later by itself would be a surprise. Only its own stream counts (wrapLive is set when
// the server echoes "shut down" back); another turn's end is not its end (session 14).
let wrapLive = false;
const SD_SAVE = [['save', 'SAVE', 'record, verify and commit the session'], ['clear', 'SCREEN OFF', 'end it unsaved']];
async function sdAct(act) {
  quiet(); SpeechOut.prime();                     // sound needs the tap, before any await
  if (act === 'clear') { clearDesk(); return; }
  if (inFlight || pending.length || outbox.length) {
    sdPost('sd-note', 'Something is still running. Nothing saved yet, hold SAVE once it is done.', SD_SAVE); return;
  }
  wrapping = true; wrapLive = false; wrapSteps = 0; sdStep = null;
  powerWake();
  const r = await sendTurn(JSON.stringify({ text: 'shut down' }), 'application/json', { noOutbox: true });
  if (!wrapping || wrapLive) return;
  if (pending.some(q => typeof q.body === 'string' && q.body.includes('"shut down"'))) {
    sdPost('sd-note', 'Claude is mid-task. The shut down waits and runs when it finishes.'); return;
  }
  wrapping = false;
  sdPost('sd-note', (r === 'unreachable' ? 'Could not reach konputer.' : 'The shut down did not start.') + ' Nothing ran.', SD_SAVE);
}
function wrapStep(text) {
  if (!wrapping || !wrapLive) return;
  wrapSteps++;                                   // the step shows on the header line, not as a box (session 17)
}
function wrapDone(kind, lost) {
  if (!wrapping || !wrapLive) return;
  wrapping = false; sdTick();
  if (kind === 'queued') { sdPost('sd-note', 'Claude is mid-task. The shut down is queued and runs when it finishes.'); return; }
  sdPost('sd-note', lost ? 'Lost the live feed. The shut down carries on at the desk, its summary lands here.'
    : 'Saved, ' + wrapSteps + (wrapSteps === 1 ? ' step.' : ' steps.') + ' Check the summary, then switch off.', [['clear', 'SCREEN OFF', 'saved, clear the desk']]);
}
// The one way a desk is cleared: SCREEN OFF, a typed "/clear" and a "Clear the session" choice
// all land here, never in the chat as words Claude cannot act on.
const CLEAR_WORDS = /^(\/clear|clear (the )?session|screen off)\.?$/i;
async function clearDesk() {
  let r, j = {};
  try {
    r = await fetch('/api/wrapup', { method: 'POST', headers: { 'X-Voice-Token': token, 'Content-Type': 'application/json' },
                                     body: JSON.stringify({ action: 'clear' }) });
    j = await r.json().catch(() => ({}));
  } catch (e) { sdPost('sd-note', 'Screen off failed: ' + e.message); return; }
  if (!r.ok) { sdPost('sd-note', j.error || 'Screen off failed.'); return; }
  sessionCleared();
}
// a session was cleared: "Cleared" in the chat, then the chat goes dark. The first thing said or
// typed turns it back on and opens the next session with it (powerWake → X-Voice-Boot on that turn).
function sessionCleared() {
  sdTick();
  // a dim ruled line across the chat, not a message: the session ended here (session 15)
  const m = bubble('sd sd-off proj-mark clear-mark', 'screen off · ' + new Date().toTimeString().slice(0, 5));
  m.setAttribute('role', 'separator'); m._t = Date.now() / 1000;
  sdLive.push(m); logPin();
  chatTube('off', powerOff);
  refreshStatus();
}
// the chat's own CRT: squeezes off before the power goes, opens when it comes back (session 22)
const tubeStill = () => { try { return swapStill(); } catch (e) { return true; } };
function chatTube(mode, then) {
  logEl.classList.remove('chat-off', 'chat-on');
  if (tubeStill()) { if (then) then(); return; }
  void logEl.offsetWidth; logEl.classList.add('chat-' + mode);
  clearTimeout(logEl._tube);
  if (mode === 'off') logEl._tube = setTimeout(() => { if (then) then(); logEl.classList.remove('chat-off'); }, 900);
  else { if (then) then(); logEl._tube = setTimeout(() => logEl.classList.remove('chat-on'), 1050); }
}
// The screen's power: remembered across a reload (same project, within a day), so a phone
// left on the table comes back dark. A project switch turns it on without booting.
let bootNext = false;
function powerOff() {
  document.body.dataset.power = 'off'; bootNext = true;
  try { localStorage.setItem('comms.power', JSON.stringify({ project: shownProject || '', at: Date.now(), sid: feedSid || '' })); } catch (e) {}
}
function powerOn() {
  if (document.body.dataset.power !== 'off') return false;
  delete document.body.dataset.power;
  logPin();
  chatTube('on');
  try { localStorage.removeItem('comms.power'); } catch (e) {}
  return true;
}
function powerWake() { powerOn(); }          // called as a turn goes out: the words are the boot
function powerRestore() {
  let w = null; try { w = JSON.parse(localStorage.getItem('comms.power') || 'null'); } catch (e) {}
  if (!w || Date.now() - (w.at || 0) > 24 * 3600e3 || (w.project && shownProject && w.project !== shownProject)) {
    try { localStorage.removeItem('comms.power'); } catch (e) {}
    return;
  }
  document.body.dataset.power = 'off'; bootNext = true;
}
let tubeFacts = {};                          // the last status the server sent: the offer's facts


// ---- settings boxes: each category folds; which are open is remembered per viewer ----------
// The sheet's <details class="set-box"> elements. Default open: Replies and Personality.
const SETBOX_KEY = 'comms.setboxes';
const SETBOX_DEFAULT = ['replies', 'personality'];
function setBoxesInit() {
  let open = SETBOX_DEFAULT;
  try { const s = JSON.parse(localStorage.getItem(SETBOX_KEY) || 'null'); if (Array.isArray(s)) open = s; } catch (e) {}
  const boxes = document.querySelectorAll('#projSheet details.set-box');
  boxes.forEach(b => {
    b.open = open.includes(b.dataset.cat);
    b.addEventListener('toggle', () => {
      const now = Array.from(boxes).filter(x => x.open).map(x => x.dataset.cat);
      try { localStorage.setItem(SETBOX_KEY, JSON.stringify(now)); } catch (e) {}
    });
  });
}
// "show me where": a control inside a closed box is unreachable until its box is open.
function setBoxReveal(el) {
  try {
    const box = el && el.closest && el.closest('details.set-box');
    if (box && !box.open) box.open = true;
  } catch (e) {}
}
setBoxesInit();

// ---- terminal keyboard: the app's own keys instead of the phone's (settings → Display) ------
// On: the text box gets inputmode="none" so the phone keyboard stays down, and focusing it
// docks #termKbd under the talk button, at the very bottom. Keys act on pointerdown and cancel it, so the text box
// never loses focus (the caret stays where it is). Sending is the airplane beside the text box. Off: nothing here runs.
const TK_LAYERS = {
  alpha: [['1','2','3','4','5','6','7','8','9','0'],
          ['q','w','e','r','t','y','u','i','o','p'],
          ['a','s','d','f','g','h','j','k','l'],
          ['@shift','z','x','c','v','b','n','m','@back'],
          ['@sym',',','@space','.','@enter']],
  sym:   [['1','2','3','4','5','6','7','8','9','0'],
          ['-','/',':',';','(',')','$','&','@at','"'],
          ['<','>','#','%','*','+','=','_',"'",'@back'],
          ['@abc',',','@space','.','@enter']]
};
// shift on the number row gives the symbols printed above the digits on a real keyboard
const TK_SHIFT = { '1': '!', '2': '@', '3': '#', '4': '$', '5': '%', '6': '^', '7': '&', '8': '*', '9': '(', '0': ')' };
const tkUpper = k => TK_SHIFT[k] || k.toUpperCase();
const TK_LABEL = { '@mic': '🎤', '@shift': '⇧', '@back': '⌫', '@sym': '?123', '@abc': 'ABC', '@space': 'space', '@at': '@', '@enter': '' };
// The Russian letters (the human, session 33): hold space to change over, and the bar names the one you are on.
const TK_RU = [['1','2','3','4','5','6','7','8','9','0'],
          ['й','ц','у','к','е','н','г','ш','щ','з','х'],
          ['ф','ы','в','а','п','р','о','л','д','ж','э'],
          ['@shift','я','ч','с','м','и','т','ь','б','ю','@back'],
          ['@sym',',','@space','.','@enter']];
const TK_NAMES = { en: 'English', ru: 'Русский' };
const tkLang = () => (typeof settings !== 'undefined' && settings.termKbdLang === 'ru' ? 'ru' : 'en');
const tkRows = () => (tk.layer === 'alpha' && tkLang() === 'ru' ? TK_RU : TK_LAYERS[tk.layer]);
function tkSwitch() {
  const to = tkLang() === 'ru' ? 'en' : 'ru';
  if (typeof saveSettings === 'function') saveSettings({ termKbdLang: to }); else settings.termKbdLang = to;
  tk.layer = 'alpha'; tk.space = 0; tkDraw(); tkAuto(); tkWords();
}
const TK_HOLD = { '.': '?', 'е': 'ё', 'ь': 'ъ' };                       // held, a key gives this instead; it shows small in its corner
const ENTER_SVG = '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 5v7a3 3 0 0 1-3 3H5"/><path d="M9 11l-4 4 4 4"/></svg>';
const tk = { on: false, layer: 'alpha', shift: false, caps: false, lastShift: 0, rep: 0, repT: 0, bound: false };

function tkEnabled() { return typeof settings !== 'undefined' && !!settings.termKbd; }
// The keys type into whichever box opened them: the text box, or the project search (session 17).
const TK_BOXES = ['text', 'projNewName'];
const tkEl = () => (tk.target && document.contains(tk.target) ? tk.target : $('text'));
function tkInsert(s) {
  const el = tkEl();
  const a = el.selectionStart == null ? el.value.length : el.selectionStart;
  const b = el.selectionEnd == null ? a : el.selectionEnd;
  el.setRangeText(s, a, b, 'end');
  el.dispatchEvent(new Event('input', { bubbles: true }));
}
function tkBackspace() {
  const el = tkEl();
  let a = el.selectionStart == null ? el.value.length : el.selectionStart;
  const b = el.selectionEnd == null ? a : el.selectionEnd;
  if (a === b) { if (!a) return; a -= 1; }
  el.setRangeText('', a, b, 'end');
  el.dispatchEvent(new Event('input', { bubbles: true }));
}
// Autocorrect (words.js, on the phone): the word just finished is replaced when one fix is clearly
// meant. Backspace straight after puts your own word back.
function tkCorrect(re) {
  const el = tkEl(), pos = el.selectionStart, m = re.exec(el.value.slice(0, pos));
  if (!m || !Words.engine) return;
  const word = m[1], start = pos - m[0].length, put = Words.engine.fix(word);
  if (!put) return;
  el.setRangeText(put, start, start + word.length, 'preserve');
  el.dispatchEvent(new Event('input', { bubbles: true }));
  tk.undo = { start, word, fix: put, value: el.value };
}
function tkUndo() {
  const u = tk.undo, el = tkEl(); tk.undo = null;
  if (!u || el.value !== u.value) return false;
  el.setRangeText(u.word, u.start, u.start + u.fix.length, 'preserve');
  el.dispatchEvent(new Event('input', { bubbles: true }));
  return true;
}
const tkBefore = () => { const el = tkEl(); return el.value.slice(0, el.selectionStart == null ? el.value.length : el.selectionStart); };
// Three words under your bubble while the keyboard is up, the likeliest in the middle (words.js, no model). The list also feeds autocorrect.
function tkWords() {
  const had = Words.engine;
  Words.load(currentProject, p => fetchJSON(p, { signal: AbortSignal.timeout(20000) })).then(() => { if (Words.engine && Words.engine !== had) tkWords(); });      // the list has just come
  if (!bubbleUp) return;
  const can = tkEl() === $('text') && (!tk.on || tkLang() === 'en') && Words.engine;
  const before = tkBefore(), m = /(?:([A-Za-z']+)[ ,]+)?([A-Za-z']*)$/.exec(before);
  const inside = /[\p{L}\p{N}_@/.-]$/u.test(before.slice(0, before.length - m[2].length));      // in a path, a number or a Russian word
  const list = can && !inside ? Words.engine.suggest(m[2], m[1] || '') : [];
  const big = tk.on ? tk.shift : m[2] ? /^[A-Z]/.test(m[2]) : /(^|[.!?]\s+|\n\s*)$/.test(before);      // the phone's own keys: a capital follows yours
  const cap = tk.on && tk.caps ? w => w.toUpperCase() : big ? w => w.charAt(0).toUpperCase() + w.slice(1) : w => w;
  [1, 0, 2].forEach((at, i) => { const b = $('draftWords').children[i], w = list[at] ? cap(list[at]) : ''; b.textContent = b.dataset.w = w; b.disabled = !w; });
}
function tkTake(w) {                               // the tapped word replaces the letters typed so far
  const el = tkEl(), pos = el.selectionStart, part = /[A-Za-z']*$/.exec(el.value.slice(0, pos))[0];
  el.setRangeText(w + ' ', pos - part.length, pos, 'end');
  el.dispatchEvent(new Event('input', { bubbles: true }));
  tk.undo = null; tk.took = el.value;              // its own space: a period typed next closes up to the word
}
{
  const row = $('draftWords'), el = $('text');
  row.addEventListener('pointerdown', e => {               // the focus and the caret stay in the text
    e.preventDefault(); const b = e.target.closest('button'); if (!b || !b.dataset.w) return;
    buzz('tick'); tkTake(b.dataset.w); if (!tk.on) return;
    if (tk.shift && !tk.caps) { tk.shift = tk.auto = false; tkDraw(); } tkAuto(); tkWords();
  });
  row.addEventListener('contextmenu', e => e.preventDefault());
  el.addEventListener('input', () => setTimeout(() => { if (!tk.on) tk.target = el; tkWords(); }, 0));      // after the box has taken its new shape
}
// A sentence starts with a capital by itself; the shift key shows it, and a tap on it says no. Digits stay digits.
function tkAuto() {
  const start = tkEl() === $('text') && /(^|[.!?]\s+|\n\s*)$/.test(tkBefore()) && !/\b(e\.g|i\.e|etc|vs)\.\s+$/i.test(tkBefore());
  if (tk.caps || (start ? tk.shift : !tk.auto)) return;
  tk.shift = tk.auto = start; tkDraw();
}
// A tap between two keys is the nearest key's: only the grip and the words row keep to their own edges.
function tkNear(e, pad) {
  let best = null, far = 16;
  for (const b of pad.querySelectorAll('.kr button')) {
    const r = b.getBoundingClientRect(), d = Math.hypot(Math.max(r.left - e.clientX, 0, e.clientX - r.right), Math.max(r.top - e.clientY, 0, e.clientY - r.bottom));
    if (d < far) { far = d; best = b; }
  }
  return best;
}
// A key held: what its tap did is undone, box and shift alike, and the other thing happens.
function tkHeld(was, then) {
  tkStopRepeat(); const now = was.el.value;
  tk.repT = setTimeout(() => {
    if (tkEl() !== was.el || was.el.value !== now) return;       // another key came meanwhile
    was.el.value = was.v; was.el.setSelectionRange(was.a, was.b);
    tk.shift = was.shift; tk.auto = was.auto; tk.undo = null;
    was.el.dispatchEvent(new Event('input', { bubbles: true }));
    if (typeof buzz === 'function') buzz('tick');
    then();
  }, 380);
}
function tkStopRepeat() { clearTimeout(tk.repT); clearInterval(tk.rep); tk.repT = 0; tk.rep = 0; }
function tkDraw() {
  const pad = $('termKbd'); if (!pad) return;
  pad.textContent = '';
  const upper = tk.layer === 'alpha' && (tk.shift || tk.caps);
  const grip = document.createElement('div'); grip.className = 'k-grip'; grip.setAttribute('aria-label', 'drag to resize the keyboard');
  pad.appendChild(grip);
  const hide = document.createElement('button'); hide.type = 'button'; hide.tabIndex = -1; hide.dataset.k = '@hide'; hide.className = 'k-hide';
  hide.setAttribute('aria-label', 'put the keyboard away');
  hide.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>';
  pad.appendChild(hide);   // the minimize key (the human, session 17)
  pad.style.setProperty('--tk-h', tkHeight(settings.termKbdH) + 'px');
  const half = tk.layer === 'alpha' && tkLang() === 'en';
  tkRows().forEach((row, ri) => {
    const r = document.createElement('div'); r.className = 'kr';
    if (half && ri === 2) { const s = document.createElement('span'); s.className = 'k-half'; r.appendChild(s); }
    for (const k of row) {
      const b = document.createElement('button'); b.type = 'button'; b.tabIndex = -1; b.dataset.k = k;
      if (k.startsWith('@') && k !== '@at') {
        b.textContent = k === '@space' ? TK_NAMES[tkLang()] : TK_LABEL[k];
        if (k === '@space') b.setAttribute('aria-label', 'space, hold to change the language');
        b.className = k === '@space' ? 'k-space' : k === '@mic' ? 'k-mod k-mic' : 'k-mod';
        if (k === '@mic') { b.textContent = ''; b.innerHTML = MIC_SVG; b.setAttribute('aria-label', 'hold to continue by voice'); }
        if (k === '@mic' && tkEl() !== $('text')) b.style.visibility = 'hidden';
        if (k === '@shift' && (tk.shift || tk.caps)) b.classList.add('on');
        if (k === '@shift' && tk.caps) b.textContent = '⇪';
      } else b.textContent = k === '@at' ? '@' : (upper && !(tk.auto && TK_SHIFT[k]) ? tkUpper(k) : k);
      if (k === '@enter') { b.innerHTML = ENTER_SVG; b.className = 'k-bal'; b.setAttribute('aria-label', 'new line'); }   // as wide as ?123, so space sits in the middle
      if (TK_HOLD[k]) b.dataset.hold2 = upper ? tkUpper(TK_HOLD[k]) : TK_HOLD[k];
      r.appendChild(b);
    }
    if (half && ri === 2) { const s = document.createElement('span'); s.className = 'k-half'; r.appendChild(s); }
    pad.appendChild(r);
  });
}
const tkHeight = h => Math.max(30, Math.min(64, Math.round(+h || 40)));   // one key's height, px
function tkResize(e, pad) {
  const y = e.clientY, from = tkHeight(settings.termKbdH);
  let h = from;
  const move = ev => { h = tkHeight(from + (y - ev.clientY) / 4); pad.style.setProperty('--tk-h', h + 'px'); logEl.scrollTop = logEl.scrollHeight; };
  const done = () => {
    for (const [n, f] of [['pointermove', move], ['pointerup', done], ['pointercancel', done]]) document.removeEventListener(n, f);
    if (typeof saveSettings === 'function') { saveSettings({ termKbdH: h }); setKbd(); } else settings.termKbdH = h;
  };
  for (const [n, f] of [['pointermove', move], ['pointerup', done], ['pointercancel', done]]) document.addEventListener(n, f);
}
// The mic key (session 17): hold it while typing and what you say is written in at the caret, not
// sent. It drives the talk button's own press, so recording, the caption and the red dot are the same.
const MIC_SVG = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0"/><path d="M12 17.5V21"/></svg>';
let micHeld = false;
function clog(t) { try { fetch('/api/clientlog', { method: 'POST', headers: { 'X-Voice-Token': token, 'Content-Type': 'text/plain' }, body: t }).catch(() => {}); } catch (x) {} }
function micKey(e, type) {
  clog('mic key ' + type + ' target=' + (tkEl() && tkEl().id) + ' held=' + micHeld + ' native=' + NATIVE());   // session 17: find why it failed on the phone
  if (tkEl() !== $('text') && !micHeld) return;   // the search box has no voice
  micHeld = type === 'pointerdown';
  talkBtn.dispatchEvent(new PointerEvent(type === 'pointercancel' ? 'pointercancel' : type, { bubbles: true, cancelable: true, pointerId: e.pointerId }));
}
function tkPress(k) {
  if (typeof buzz === 'function') buzz('tick');
  if (k === '@shift') {
    const now = Date.now();
    if (tk.caps) { tk.caps = false; tk.shift = false; }
    else if ((tk.shift || tk.wasAuto) && now - tk.lastShift < 350) { tk.caps = true; tk.shift = false; }   // double tap: caps lock
    else { tk.wasAuto = tk.auto; tk.shift = !tk.shift; }
    tk.auto = false; tk.lastShift = now; tkDraw(); return;
  }
  if (k === '@hide') { tkHide(); try { tkEl().blur(); } catch (e) {} return; }
  if (k === '@enter') {
    tk.undo = null; tk.space = 0;
    const el = tkEl(); if (el !== $('text')) { if (el.form) el.form.requestSubmit(); return; }
    tkInsert('\n'); tkAuto(); tkCorrect(/([A-Za-z]+)\n$/); el.scrollTop = el.scrollHeight; return;
  }
  if (k === '@sym') { tk.layer = 'sym'; tkDraw(); return; }
  if (k === '@abc') { tk.layer = 'alpha'; tkDraw(); return; }
  const space = tk.space, took = tk.took && tk.took === tkEl().value; tk.space = 0; tk.took = '';
  if (k === '@back') { if (!tkUndo()) tkBackspace(); tkAuto(); return; }
  tk.undo = null;
  if (k === '@space') {
    if (took) return;                              // the word brought its own space
    if (Date.now() - space < 700 && tkEl() === $('text') && /[\p{L}\p{N})"'] $/u.test(tkBefore())) {     // twice quickly: a period
      const pos = tkEl().selectionStart; tkEl().setRangeText('.', pos - 1, pos - 1, 'end');
      tkEl().setSelectionRange(pos + 1, pos + 1); tkEl().dispatchEvent(new Event('input', { bubbles: true })); tkAuto(); return;
    }
    tkInsert(' '); tk.space = Date.now(); tkAuto(); tkCorrect(/([A-Za-z]+) $/); return;
  }
  const ch = k === '@at' ? '@' : (tk.layer === 'alpha' && (tk.shift || tk.caps) && !(tk.auto && TK_SHIFT[k]) ? tkUpper(k) : k);
  if (took && /^[,.?!]$/.test(ch)) tkBackspace();
  tkInsert(ch);
  if (/^[,.?!]$/.test(ch)) tkCorrect(/([A-Za-z]+)[,.?!]$/);
  if (tk.shift && !tk.caps) { tk.shift = tk.auto = false; tkDraw(); }   // one-shot shift
  tkAuto();
}
function tkShow() {
  const pad = $('termKbd'); if (!pad || !tkEnabled() || !pad.hidden) return;
  const pinned = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 40;
  tkDraw(); pad.hidden = false; tk.on = true;
  document.body.classList.add('tk-open');
  if (pinned) requestAnimationFrame(logEnd);
}
function tkHide() {
  const pad = $('termKbd'); if (!pad) return;
  tkStopRepeat(); pad.hidden = true; tk.on = false; tk.undo = null;
  document.body.classList.remove('tk-open');
  if (bubbleUp) setTimeout(() => { if (!tk.on) boxOpen(false); }, 0);
}
function termKeyboard(on) {
  const el = $('text'), pad = $('termKbd');
  if (!el || !pad) return;
  for (const id of TK_BOXES) { const b = $(id); if (!b) continue; if (on) b.setAttribute('inputmode', 'none'); else b.removeAttribute('inputmode'); }
  if (!on) { tkHide(); return; }
  if (tk.bound) return;
  tk.bound = true;
  // Every listener below checks the switch, so turning it off restores today's behaviour.
  for (const id of TK_BOXES) {
    const b = $(id); if (!b) continue;
    const open = () => { if (!tkEnabled()) return; tk.target = b; tkShow(); tkDraw(); setTimeout(() => { if (tk.on) { tkAuto(); tkWords(); } }, 0); };
    b.addEventListener('input', () => { if (tk.on && !tk.rep) tkAuto(); tkWords(); });     // however the text changed; not while delete is held
    b.addEventListener('focus', open); b.addEventListener('pointerdown', open);
  }
  pad.addEventListener('pointerdown', e => {
    let b = e.target.closest('button');
    e.preventDefault();                     // keep the focus (and the caret) in the text box
    if (e.target.closest('.k-grip')) { tkResize(e, pad); return; }
    if (!b) b = tkNear(e, pad);
    if (!b || b.disabled) return;
    b.classList.add('down');
    const k = b.dataset.k;
    if (k === '@mic') { micKey(e, 'pointerdown'); return; }   // hold: the voice carries on the text (session 17)
    const el = tkEl(), was = { el, v: el.value, a: el.selectionStart, b: el.selectionEnd, shift: tk.shift, auto: tk.auto };
    tkPress(k);
    if (TK_HOLD[k]) {                       // held: the other sign takes its place
      tkHeld(was, () => tkPress(TK_HOLD[k]));
    }
    if (k === '@space') tkHeld(was, tkSwitch);
    if (k === '@back') {                    // hold repeats
      tkStopRepeat();
      tk.repT = setTimeout(() => { tk.rep = setInterval(tkBackspace, 60); }, 420);
    }
  });
  const up = e => {
    if (micHeld) micKey(e, e.type);
    const held = tk.rep; tkStopRepeat(); if (held) tkAuto();
    pad.querySelectorAll('button.down').forEach(b => b.classList.remove('down'));
  };
  pad.addEventListener('pointerup', up);
  pad.addEventListener('pointercancel', up);
  pad.addEventListener('pointerleave', up);
  pad.addEventListener('contextmenu', e => e.preventDefault());
  // A tap anywhere outside the composer and the keys puts the keyboard away.
  document.addEventListener('pointerdown', e => {
    if (!tk.on) return;
    if (e.target.closest && (e.target.closest('#termKbd') || e.target.closest('#composer') || e.target.closest('#projNewName'))) return;
    tkHide();
  }, true);
}
function kbdOn(on) { termKeyboard(on); }                     // Settings, Keyboard (setKbd)
termKeyboard(tkEnabled());
// The shell calls this on the volume-down key's DOWN (MainActivity): it puts the keys away.
window.onVolumeDown = () => { try { if (tk.on) tkHide(); } catch (e) {} };

// ---- the chat stays on its last line ------------------------------------------------------
// Whatever makes the log grow or shrink (streamed words, trays, the text box growing, the
// keyboard) it follows the bottom, until you scroll; back at the bottom, it follows again.
// A finger on the chat stops everything at once, before it has moved a pixel.
{
  let stick = true, away = false, held = false, handAt = 0, lastTop = 0, y0 = 0, due = false;
  const gap = () => logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight, now = () => performance.now();
  logStuck = () => stick && !held;
  logAway = () => away || held;
  const follow = () => {
    if (due) return;
    due = true;
    requestAnimationFrame(() => { due = false; logEnd(); });
  };
  let glideTill = 0;                                 // you sent something while the chat still glided from a flick: that glide is over
  logPin = () => { glideTill = now() - handAt < 700 ? now() + 1500 : 0; stick = true; away = held = readHand = false; handAt = 0; logEl.scrollTop = logEl.scrollHeight; };
  const leave = () => { stick = false; away = readHand = true; };
  const passive = { passive: true };
  // heard on the very element touched: the word under the finger is redrawn while it is read aloud, and the
  // chat itself would never hear that finger lift
  logEl.addEventListener('touchstart', e => {
    const el = e.target; held = true; glideTill = 0; y0 = e.touches[0].clientY;
    const move = m => { handAt = now(); const dy = m.touches[0].clientY - y0; if (dy > 3 || (dy < -3 && gap() > 6)) leave(); };
    const up = u => {
      if (u.touches.length) return;
      el.removeEventListener('touchmove', move, passive); for (const ev of ['touchend', 'touchcancel']) el.removeEventListener(ev, up, passive);
      held = false; if (gap() <= 6) { stick = true; away = false; } follow();
    };
    el.addEventListener('touchmove', move, passive); for (const ev of ['touchend', 'touchcancel']) el.addEventListener(ev, up, passive);
  }, passive);
  logEl.addEventListener('wheel', e => { handAt = now(); if (e.deltaY < 0 ? logEl.scrollTop > 0 : gap() > 6) leave(); }, passive);
  logEl.addEventListener('pointerdown', e => { if (e.pointerType === 'mouse' && e.target === logEl) handAt = now(); }, passive);   // the scroll bar
  logEl.addEventListener('keydown', () => { handAt = now(); }, passive);
  logEl.addEventListener('scroll', () => {
    const top = logEl.scrollTop, g = gap(), hand = now() - handAt < 250;
    if (hand) { handAt = now(); readHand = true; }  // the glide after a flick is still your hand
    if (held) { /* decided when the finger lifts */ }
    else if (now() < glideTill && g > 1) follow();
    else if (g <= 6 || (top > lastTop && g < 40)) { stick = true; away = false; }
    else if (top < lastTop - 1) { stick = false; if (hand) away = true; }
    lastTop = top;
  }, passive);
  new MutationObserver(follow).observe(logEl, { childList: true, subtree: true, characterData: true });
  if (window.ResizeObserver) new ResizeObserver(follow).observe(logEl);
}

// The scan lines and the dark corners cover everything but the chat, which is for reading. The hole
// follows the chat's own box; under an open menu or window there is none (app.css).
{
  const tube = document.querySelector('.crt');
  const hole = () => {
    const r = logEl.getBoundingClientRect(); if (!r.width) return;
    for (const k of ['left', 'top', 'right', 'bottom']) tube.style.setProperty('--log-' + k, Math.round(r[k]) + 'px');
  };
  if (window.ResizeObserver) { const w = new ResizeObserver(hole); for (const e of [logEl, document.body, ...document.body.children]) w.observe(e); }
  window.addEventListener('resize', hole); hole();
}

// ---- the activity strip (the human, session 31): between the project's name and the buttons ----
// The one place that shows work, drawn as a small CRT (the human, session 32): a beam
// that keeps the turn's shape, one block for every action, and the seconds. The red dot while you talk; the step's words and the helpers' icons where there is
// room. Nothing of it is drawn in the chat.
// A column is ten seconds and a block one thing finished in them, as in the panel (taskLay): [blocks, gray before, 0, helpers acting, helpers out]
// (touch.py). Kind is a tint of the theme (beamInk) and a shape (blockDraw): files, thoughts and words the theme's own, the terminal paler, the internet a step round the
// colour wheel; a failed one is red, waiting is gray.
// Helpers and background commands run in thin lines of their own underneath, bright where they did something.
// beamStep: an action just seen here. beamSync: the turn as konputer has it, which knows tasks, helpers and failures too.
// beamRest: the columns of the turn that is over, dimmed, until the next message.
// beamNewsAt: when the newest column's ten seconds are over. Every ten empty seconds after it add a gray box (the human, session 34).
var beamCols = [], beamPaint = null, beamLeft = [], beamNewsAt = Date.now();
function beamRest(cols) {
  const same = JSON.stringify(cols) === JSON.stringify(beamLeft); beamLeft = cols; if (!same && beamPaint) beamPaint();
}
const beamIdle = () => Math.max(0, Math.floor((Date.now() - beamNewsAt) / 10000));
const beamOwn = cols => cols.reduce((n, c) => n + c[0].length, 0);
function beamStep(k) {
  const now = Date.now(), idle = beamIdle(); let c = beamCols[beamCols.length - 1];
  if (!c || !c[0] || now >= beamNewsAt) {                  // its ten seconds are over, or nothing yet: the next column
    if (c && !c[0]) c[1] += idle; else beamCols.push(c = ['', idle, 0, 0, 0]);
    beamNewsAt += (idle + 1) * 10000;
  }
  c[0] += k; if (beamPaint) beamPaint();
}
// A thought of the local model leaves no trace in Claude's record, so this page adds it: a block 'l' in the ten seconds it came.
var beamLocal = [];
function beamHere() { beamLocal.push(Date.now()); beamStep('l'); }
function beamMix(all) {
  if (!beamLocal.length || !all.length) return all;
  const at = new Map(); let s = -1; for (const c of all) { s += c[1] + 1; at.set(s, [...c]); }
  for (const t of beamLocal) {
    const k = Math.max(0, Math.floor((t - inFlightAt) / 10000)), c = at.get(k) || ['', 0, 0, 0, 0]; c[0] += 'l'; at.set(k, c);
    beamNewsAt = Math.max(beamNewsAt, inFlightAt + (k + 1) * 10000);
  }
  let was = -1; return [...at.keys()].sort((a, b) => a - b).map(k => { const c = at.get(k); c[1] = k - was - 1; was = k; return c; });
}
function beamSync(all, age, idle) {
  const here = (Date.now() - inFlightAt) / 1000;
  if (inFlight && here < 8 && age != null && age > here + 5) return;     // just sent: konputer still has the turn before this one
  const news = beamNewsAt; if (idle != null) beamNewsAt = Date.now() - idle * 1000;
  all = beamMix(all); if (beamOwn(all) < beamOwn(beamCols)) { beamNewsAt = news; return; }      // it has not caught up yet
  beamCols = all; if (beamPaint) beamPaint();
}
// the tints of a beat, from the theme's own colour
var inkOf = '', inks = null;
function beamInk(ph) {
  if (ph === inkOf) return inks;
  const [r, g, b] = (ph.match(/[\d.]+/g) || [255, 176, 0]).map(Number), max = Math.max(r, g, b) / 255, min = Math.min(r, g, b) / 255, d = max - min, l = (max + min) / 2;
  const hue = !d ? 0 : 60 * (max === r / 255 ? ((g - b) / 255 / d + 6) % 6 : max === g / 255 ? (b - r) / 255 / d + 2 : (r - g) / 255 / d + 4), sat = d ? d / (1 - Math.abs(2 * l - 1)) : 0;
  const turn = hue > 15 && hue < 60 ? hue - 17 : hue + 40;               // amber leans to orange, never as far as red; the rest go the other way
  const pct = x => Math.round(Math.min(1, x) * 100) + '%';
  inkOf = ph;
  return inks = { l: `hsl(${Math.round(hue + (hue < 90 ? 45 : -45))} ${pct(sat * .8)} ${pct(l)})`, f: ph, t: `hsl(${Math.round(hue)} ${pct(sat * .9)} ${pct(l + (1 - l) * .62)})`, w: `hsl(${Math.round(turn)} ${pct(sat)} ${pct(Math.max(.5, l - .06))})` };
}
// Claude is waiting for an answer here: the bar blinks until it has one.
function beamWait(on) { $('actStrip').toggleAttribute('data-wait', !!on); }
{
  const strip = $('actStrip'), btn = $('botBtn'), words = $('botDoing'), clock = $('actTime');
  let was = '', since = 0, iv = null;
  const time = () => {
    const s = Math.max(0, Math.floor((Date.now() - (was === 'busy' && inFlight ? inFlightAt : since)) / 1000));
    clock.innerHTML = secDigits(s);
  };
  // Ten seconds a column on one steady line, blocks for what got done, a gray box for an empty one. The beat (the human, session 34): the newest column
  // brightens and dims once in three seconds, calm, its size never changes, and it stops with the turn. Still screens (paper, animations off) have none. The newest are always in view, older ones leave at the left.
  const cv = $('beam'), WIDE = 4, GAP = 3, TALL = 5, ROWS = 5;      // a hollow box needs four pixels
  const still = () => document.body.dataset.anim === 'off' || document.body.dataset.crt === 'eink' || matchMedia('(prefers-reduced-motion: reduce)').matches;
  const beamDraw = () => {
    const w = cv.clientWidth, h = cv.clientHeight, d = window.devicePixelRatio || 1; if (w < 20 || !h) return;
    if (cv.width !== Math.round(w * d) || cv.height !== Math.round(h * d)) { cv.width = Math.round(w * d); cv.height = Math.round(h * d); }
    const g = cv.getContext('2d'), eink = document.body.dataset.crt === 'eink'; g.setTransform(d, 0, 0, d, 0, 0); g.clearRect(0, 0, w, h);
    const ph = getComputedStyle(cv).color, ink = eink ? {} : beamInk(ph), bad = eink ? ph : getComputedStyle(document.body).getPropertyValue('--rec').trim() || ph;
    const rest = !mode && beamLeft.length > 0;                                              // the turn is over: its columns, dim
    if (mode !== 'busy' && !rest) {                                                                  // nothing of its own: a flat line, and one for each helper or command
      const out = mode === 'run' && beamCols.length ? beamCols[beamCols.length - 1][4] : 0, many = 32 - Math.clz32(out);
      g.fillStyle = ph; g.globalAlpha = .35; g.fillRect(0, many ? h - 3 - many * 5 : h - 2, w, 1);
      g.globalAlpha = .8; for (let l = 0; l < many; l++) if (out >> l & 1) g.fillRect(0, h - many * 5 + l * 5, w, 2);
      return;
    }
    if (!rest && beamOwn(beamCols) && typeof whatIs === 'function') setTimeout(whatIs, 0, 'bar');      // its first real work: it says what it is (tour.js)
    const all = rest ? beamLeft : [...beamCols, ['', 0, beamIdle(), 0, 0]];                  // the last one: waiting right now
    const lanes = 32 - Math.clz32(all.reduce((m, c) => m | c[4], 0)), foot = lanes ? h - 3 - lanes * 3 : h - 2, rows = Math.max(1, Math.min(ROWS, Math.floor((foot - 1) / TALL)));
    const lay = layFold(taskLay(all, rows, WIDE, GAP, true), w, rows), off = Math.min(0, w - lay.w), newest = lay.cols.reduce((m, c) => c.s[0] === '.' ? m : c.i, -1);
    const beat = rest || still() ? 1 : .4 + .6 * Math.pow(.5 + .5 * Math.cos(Date.now() / 3000 * 2 * Math.PI), 1.5);      // before the first action the gray has it
    g.fillStyle = ph; g.globalAlpha = .35; g.fillRect(0, foot, w, 1);                       // the steady line
    const span = {};
    for (const c of lay.cols) {
      const x = c.x + off; if (c.i >= 0) span[c.i] = [Math.min((span[c.i] || [x])[0], x), x + c.wd + GAP]; if (x < 0) continue;
      c.b.forEach(q => {
        const b = q[0]; g.fillStyle = blockInk(b, ink, bad, ph); const on = !rest && (b === '.' ? newest < 0 : c.i === newest);
        g.globalAlpha = (b === '.' ? (c.tower ? Math.max(.16, .46 - c.old * .06) : .5) : on ? 1 : .6) * (on ? beat : 1) * (rest ? .5 : 1); g.shadowColor = g.fillStyle; g.shadowBlur = on && !eink ? 9 * beat : 0;
        blockDraw(g, c, x, foot - 1, WIDE, TALL, q);
      });
    }
    g.fillStyle = ph; g.shadowBlur = 0;
    if (!rest) all.forEach((c, i) => {
      const [a, b] = span[i] || [Math.max(0, lay.w + off), w]; if (!c[4] || b < 0) return;
      for (let l = 0; l < lanes; l++) if (c[4] >> l & 1) { const y = h - lanes * 3 + l * 3; g.globalAlpha = c[3] >> l & 1 ? 1 : .4; g.fillRect(Math.max(0, a), y, Math.max(3, b - Math.max(0, a)), c[3] >> l & 1 ? 2 : 1); }
    });
  };
  // on: 'busy' the columns, 'run' only the lines of what is out, '' the last turn's columns at rest (flat without any), null not shown
  let bt = null, mode = '';
  const beamRun = on => {
    if (mode === 'busy' && on !== 'busy' && beamOwn(beamCols)) beamLeft = beamCols.map(c => c.slice(0, 3));      // a local turn's stay until the next message
    if (mode === 'busy' || mode === 'run') beamCols = [];                                  // that stretch is over
    mode = on; beamPaint = on == null ? null : beamDraw; clearInterval(bt); bt = null;
    if (on == null) return;
    beamDraw(); let tick = 0; if (on === 'busy') bt = setInterval(() => { if (document.visibilityState === 'visible' && (!still() || ++tick % 12 === 0)) beamDraw(); }, 80);      // still: about once a second, for the gray
  };
  const again = () => { if (beamPaint) beamPaint(); };
  new ResizeObserver(again).observe(cv);                                                   // a longer project name leaves it less room
  new MutationObserver(again).observe(document.body, { attributes: true, attributeFilter: ['data-crt', 'style'] });
  const tell = () => {
    const st = statusEl.dataset.state, act = $('activity').dataset.state;
    const now = talkBtn.classList.contains('rec') || st === 'listen' ? 'rec'
      : strip.hasAttribute('data-wait') || inFlight || act !== 'idle' || st === 'busy' || document.body.hasAttribute('data-working') ? 'busy'
      : st === 'note' ? 'note' : btn.dataset.running === '1' ? 'run' : '';
    const t = now === 'rec' ? 'Listening' : st === 'note' ? statusEl.title
      : now === 'busy' ? ($('doing').textContent || (act !== 'idle' ? act : 'working')) : '';
    if (words.textContent !== t) words.textContent = t;
    if (now === was) return;
    const off = was === 'busy' && now !== 'rec' && Date.now() - since > 1500;      // the tube switches off, only after real work
    was = now; since = Date.now(); strip.dataset.s = now;
    strip.toggleAttribute('data-off', off); if (off) setTimeout(() => strip.removeAttribute('data-off'), 520);
    beamRun(now === 'rec' || now === 'note' ? null : now);
    clearInterval(iv); iv = null; clock.textContent = '';
    if (now === 'rec' || now === 'busy') { time(); iv = setInterval(time, 1000); }
  };
  const mo = new MutationObserver(tell);
  for (const el of [statusEl, $('activity'), btn]) mo.observe(el, { attributes: true, childList: true, subtree: el !== btn, characterData: true });
  mo.observe(strip, { attributes: true, attributeFilter: ['data-wait'] });
  for (const el of [talkBtn, document.body]) mo.observe(el, { attributes: true, attributeFilter: ['class', 'data-working'] });
  strip.onclick = e => { if (!e.target.closest('button')) btn.click(); };
  tell();
}

// ---- the desk is asking: folder trust, permission, multiple choice, as buttons in the chat ------
// Polled from every project's desk pane. An answer takes two taps (a ticked box takes one): a
// pocket must not grant anything. A card leaves when the desk stops asking.
const askSeen = new Set();            // spoken once each, even across a redrawn chat
let askBusy = false;
async function pollPrompts() {
  if (askBusy || !token || document.visibilityState !== 'visible') return;
  askBusy = true;
  try { const j = await fetchJSON('/api/prompts'); if (j) renderPrompts(j.prompts || []); } catch (e) {} finally { askBusy = false; }
}
function renderPrompts(list) {
  beamWait(list.some(p => p.project === currentProject));
  const live = new Map(list.map(p => [p.project + '|' + p.id, p]));
  const drawn = new Set();
  for (const card of logEl.querySelectorAll('.ask-card')) {
    if (live.has(card.dataset.key)) drawn.add(card.dataset.key); else card.remove();
  }
  for (const [key, p] of live) {
    if (drawn.has(key)) continue;
    logEl.appendChild(promptCard(key, p)); logEnd();
  }
  if (document.body.dataset.power === 'off') return;
  const fresh = list.filter(p => !askSeen.has(p.project + '|' + p.id));
  if (!fresh.length) return;
  fresh.forEach(p => askSeen.add(p.project + '|' + p.id));
  answerReady();
  announce(fresh.length > 1 ? fresh.length + ' questions are waiting at the desk.' : fresh[0].project + ' is asking: ' + fresh[0].title);
}
function promptCard(key, p) {
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; if (tag === 'button') e.type = 'button'; return e; };
  const card = el('div', 'ask-card'); card.dataset.key = key; card.setAttribute('role', 'group');
  card.append(el('div', 'ask-from', p.project), el('div', 'ask-title', p.title));
  if (p.body) card.append(el('div', 'ask-body', p.body));
  if (p.cut) card.append(el('div', 'ask-note', 'Only part of it is shown; the rest is at the desk.'));
  const msg = el('div', 'ask-note');
  const send = async (choice, label) => {
    const all = card.querySelectorAll('button'); all.forEach(b => { b.disabled = true; });
    let j = null;
    try { j = await fetchJSON('/api/prompt', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project: p.project, id: p.id, choice }) }); } catch (e) {}
    if (j && j.ok) {
      card.remove(); buzz('tick');
      if (!p.multi) bubble('comp dim', p.project + ': ' + label);
    } else { msg.textContent = (j && j.say) || 'Konputer did not answer; try again.'; all.forEach(b => { b.disabled = false; }); }
    pollPrompts();
  };
  const option = (label, desc, choice, once) => {
    const b = el('button', 'ask-opt'); b.dataset.label = label; b.append(el('span', '', label));
    if (desc) b.append(el('small', '', desc));
    // an answer at the desk is held to confirm, a checkbox toggles on a tap (session 16: was a double tap)
    if (!once) { b.dataset.hold = '1'; b._holdDone = () => send(choice, label); }
    b.onclick = () => { if (once) send(choice, label); };   // reached only after a hold (session 17)
    card.append(b);
  };
  for (const o of p.options) option((o.checked === null ? '' : o.checked ? '☑ ' : '☐ ') + o.label, o.desc, o.at, o.checked !== null);
  if (p.multi) option('Next →', '', 'next', true);
  card.append(msg);
  return card;
}
if (!SELFTEST) setInterval(pollPrompts, 2500);

// ---- the file browser ------------------------------------------------------------------------
// "Show me the files" opens a window that sits still over the chat area, like a desktop file
// manager: a bar (back, path, close) over a grid of folder and file icons. Only the grid
// scrolls; going into a folder or opening a file never moves anything around it.
const FICON = {
  dir: '<svg viewBox="0 0 48 40" aria-hidden="true"><path d="M3 6h15l5 5h22v25H3z"/></svg>',
  file: '<svg viewBox="0 0 48 40" aria-hidden="true"><path d="M11 2h18l9 9v27H11z"/><path d="M29 2v9h9" fill="none"/></svg>'
};
let filesEl = null, filesWatch = null;
function closeFiles() { if (!filesEl) return; filesEl.remove(); filesEl = null; if (filesWatch) filesWatch.disconnect(); }
const FKINDS = { Notes: 'md txt pdf', Pictures: 'png jpg jpeg gif svg webp', Sound: 'wav mp3 ogg m4a', Code: 'py js ts sh html css c h cpp rs go java kt gradle', Data: 'json jsonl csv yaml yml toml conf xml diff' };
const fileKind = ext => (Object.entries(FKINDS).find(([, l]) => l.split(' ').includes(ext.toLowerCase())) || ['Other'])[0];
let filesDir = '';                  // the folder last looked at: "show me the files" comes back to it
function fileBrowser(dir, reveal, fx) {
  closeFiles();
  fx = fx || {};
  if (!dir && !reveal && !fx.act) dir = filesDir;
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; if (tag === 'button') e.type = 'button'; return e; };
  const win = filesEl = el('section', 'fwin'); win.setAttribute('aria-label', 'Files');
  const bar = el('div', 'fbar'), back = el('button', 'fbtn', '←'), path = el('div', 'fpath'), shut = el('button', 'fbtn', '✕');
  back.setAttribute('aria-label', 'Back'); shut.setAttribute('aria-label', 'Close'); shut.onclick = closeFiles;
  const body = el('div', 'fview');
  bar.append(back, path, shut); win.append(bar, body); document.body.append(win);
  const place = () => {
    const r = logEl.getBoundingClientRect();
    Object.assign(win.style, { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' });
  };
  place();
  if (window.ResizeObserver) { filesWatch = new ResizeObserver(place); filesWatch.observe(logEl); }
  const moved = setInterval(() => { if (win !== filesEl) clearInterval(moved); else place(); }, 500);   // never over the composer
  const tile = (kind, name, ext, tap) => {
    const b = el('button', 'ftile'); b.dataset.kind = kind; b.title = name;
    const ico = el('span', 'fico'); ico.innerHTML = FICON[kind];
    if (ext) ico.append(el('span', 'fext', ext));
    b.append(ico, el('span', 'fname', name)); b.onclick = tap; return b;
  };
  const show = async d => {
    const j = await fetchJSON('/api/files?path=' + encodeURIComponent(d)).catch(() => null);
    if (win !== filesEl) return;
    bar.querySelector('.fdl')?.remove();
    body.className = 'fview'; body.textContent = ''; body.scrollTop = 0;
    if (!j) { body.textContent = 'could not read the files'; return; }
    path.textContent = '/' + j.dir; filesDir = j.dir;
    back.disabled = !j.dir; back.onclick = () => show(j.dir.split('/').slice(0, -1).join('/'));
    const at = n => (j.dir ? j.dir + '/' : '') + n;
    const dirs = j.dirs.map(f => ({ name: f.name, el: () => tile('dir', f.name, '', () => show(at(f.name))) }));
    const files = j.files.map(n => { const m = /[^.]\.([A-Za-z0-9]{1,5})$/.exec(n); return { name: n, group: fileKind(m ? m[1] : ''),
      el: () => { const t = tile('file', n, m ? m[1] : '', () => open(at(n), j.dir)); fileHold(t, at(n), () => open(at(n), j.dir)); return t; } }; });
    const put = (h, t) => h.append(t.el());
    if (dirs.length + files.length <= LIST_BATCH) { for (const t of [...dirs, ...files]) put(body, t); }
    else {                                           // folders, then each kind of file, the newest first; one open at a time
      body.classList.add('fgroups');
      files.sort((x, y) => ((j.at || {})[y.name] || 0) - ((j.at || {})[x.name] || 0));
      const gs = [...(dirs.length ? [['Folders', dirs]] : []), ...(files.length ? listGroups(files).map(([g, ts]) => [g || 'Files', ts]) : [])];
      const acc = 'files:' + j.dir, id = g => acc + ':' + g, has = reveal && gs.find(([, ts]) => ts.some(t => t.name === reveal));
      if (has) { accOpen[acc] = id(has[0]); batchAt[id(has[0])] = Math.floor(has[1].findIndex(t => t.name === reveal) / LIST_BATCH); }
      else if (accOpen[acc] === undefined) accOpen[acc] = id((gs.find(([, ts]) => ts.length > 1) || gs[0])[0]);
      for (const [g, ts] of gs) listBatch(listsBox(body, id(g), g, ts.length, acc), id(g), ts, put);
    }
    const hit = reveal && [...body.querySelectorAll('.ftile')].find(b => b.title === reveal);   // "where is X": light it
    reveal = '';
    if (hit) { hit.classList.add('found'); hit.scrollIntoView({ block: 'center' }); }
    play(hit);
  };
  // the change the server made, acted out: it already happened, so the old name is drawn back
  // for a moment and then taken away
  const play = hit => {
    const { act, was } = fx; fx = {};
    const later = (f, ms) => setTimeout(() => { if (win === filesEl) f(); }, ms);
    if (act === 'open') later(closeFiles, 1300);                     // picked: now read it in the chat
    else if (act === 'delete' && was) {
      const ghost = tile('file', was, 'md', () => {}); (body.querySelector('details[open] .batch') || body).prepend(ghost);
      later(() => ghost.classList.add('going'), 500); later(() => ghost.remove(), 1500);
    } else if (act === 'rename' && was && hit) {
      const label = hit.querySelector('.fname'), now = label.textContent;
      label.textContent = was; later(() => { label.textContent = now; }, 1000);
    }
  };
  const open = async (file, from) => {
    bar.querySelector('.fdl')?.remove();
    if (IMG_RE.test(file)) {                                         // a picture: shown here, not saved (s29)
      path.textContent = '/' + file; back.disabled = false; back.onclick = () => show(from);
      shut.before(downloadLink(file, '\u2913', 'fbtn fdl'));
      body.className = 'fview fimg'; body.textContent = '';
      const img = document.createElement('img'); img.alt = file.split('/').pop();
      img.src = downloadLink(file, '', '').getAttribute('href') + '&view=1';
      img.onerror = () => { body.textContent = 'could not open it'; };
      body.append(img); return;
    }
    const j = await fetchJSON('/api/file?path=' + encodeURIComponent(file)).catch(() => null);
    if (win !== filesEl) return;
    path.textContent = '/' + file; back.disabled = false; back.onclick = () => show(from);
    if (j) shut.before(downloadLink(file, '\u2913', 'fbtn fdl'));
    body.className = 'fview ftext'; body.scrollTop = 0;
    const full = j ? j.text + (j.cut ? '\n\n… (cut)' : '') : 'could not open it';
    if (j && /\.md$/i.test(file) && window.mdFill) {                // formatted; plain text if that fails
      try { body.classList.add('md'); window.mdFill(body, full); return; }
      catch (e) { clog('md view ' + e); body.classList.remove('md'); }
    }
    body.textContent = full;
  };
  if (fx.openFile) { const f = fx.openFile; fx = {}; open(f, f.split('/').slice(0, -1).join('/')); }   // a reply's .md button
  else show(dir);
}
// ---- the skills box: like the file window, its own thing: every skill, on or off, readable ---
// A row is the skill (tap: what it says) and its switch. Core skills show a still switch.
// The commands window: the same still window as the files and skills, holding the command list.
function commandsBox(text) {
  closeFiles();
  const el = (tag, cls, txt) => { const e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = txt; if (tag === 'button') e.type = 'button'; return e; };
  const win = filesEl = el('section', 'fwin cmdwin'); win.setAttribute('aria-label', 'Commands');
  const bar = el('div', 'fbar'), title = el('div', 'fpath', 'commands'), shut = el('button', 'fbtn', '\u2715');
  shut.setAttribute('aria-label', 'Close'); shut.onclick = closeFiles;
  const body = el('div', 'fview cmdlist');
  bar.append(title, shut); win.append(bar, body); document.body.append(win);
  if (text) mdBuild(body, text); else body.textContent = 'could not read the command list';
  const place = () => {
    const r = logEl.getBoundingClientRect();
    Object.assign(win.style, { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' });
  };
  place();
  if (window.ResizeObserver) { filesWatch = new ResizeObserver(place); filesWatch.observe(logEl); }
  const moved = setInterval(() => { if (win !== filesEl) clearInterval(moved); else place(); }, 500);
}
// A past session in its own window over the chat: its name on top, \u2190 back one step, \u2715 back to now.
// It only shows: its buttons and choices do nothing (app.css), and nothing in it is sent or run.
function pastSession(p) {
  const trail = [];
  closeFiles();
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; if (tag === 'button') e.type = 'button'; return e; };
  const win = filesEl = el('section', 'fwin pastwin'); win.setAttribute('aria-label', 'Past session');
  const bar = el('div', 'fbar'), back = el('button', 'fbtn', '\u2190'), title = el('div', 'fpath'), shut = el('button', 'fbtn', '\u2715');
  back.setAttribute('aria-label', 'Back'); shut.setAttribute('aria-label', 'Back to the current session'); shut.onclick = closeFiles;
  const body = el('div', 'pastlog'); if (logEl.dataset.chat) body.dataset.chat = logEl.dataset.chat;
  bar.append(back, title, shut); win.append(bar, body); document.body.append(win);
  const place = () => {
    const r = logEl.getBoundingClientRect();
    Object.assign(win.style, { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' });
  };
  place();
  if (window.ResizeObserver) { filesWatch = new ResizeObserver(place); filesWatch.observe(logEl); }
  const moved = setInterval(() => { if (win !== filesEl) clearInterval(moved); else place(); }, 500);
  let first = 0, whole = false, busy = false, run = 0;
  // the chat's own drawing makes the bubbles, then they move in here before the screen is painted
  const draw = turns => {
    const mark = document.createElement('i'), box = document.createDocumentFragment();
    const at = logEl.scrollTop; logEl.append(mark);
    for (const t of turns) { const b = drawTurn(Object.assign(t, { old: true, past: true })); if (b && b.matches('.you, .comp')) b.dataset.time = new Date(b._t * 1000).toTimeString().slice(0, 5); }   // the title has the day
    while (mark.nextSibling) box.append(mark.nextSibling);
    mark.remove(); logEl.scrollTop = at;
    return box;
  };
  const page = async (sid, fresh) => {
    if (busy && !fresh) return;
    busy = true; const mine = fresh ? ++run : run;
    const d = await fetchJSON('/api/transcript?session=' + encodeURIComponent(sid) + (fresh ? '' : '&before=' + first)).catch(() => null);
    if (win !== filesEl || mine !== run) return;
    busy = false;
    if (!d) { if (fresh) { body.textContent = ''; body.append(el('p', 'past-none', 'Could not open that session.')); } return; }
    const h = body.scrollHeight, top = body.scrollTop, box = draw(d.turns || []);
    if ((d.turns || []).length) first = d.turns[0].t;
    whole = !!d.whole;
    if (whole && d.prev) { const b = sessDoor(d.prev); b.onclick = () => go(d.prev); box.prepend(b); }
    if (fresh) { body.replaceChildren(box); body.scrollTop = body.scrollHeight; } else { body.prepend(box); body.scrollTop = top + (body.scrollHeight - h); }
    if (!whole && body.scrollHeight <= body.clientHeight + 80) page(sid);
  };
  const show = p => { title.textContent = p.name ? p.name + ' \u00b7 ' + String(p.when || '').split(' ').pop() : p.when || 'session'; title.title = title.textContent; whole = false; page(p.sid, true); };
  const go = p => { trail.push(p); show(p); };
  back.onclick = () => { trail.pop(); if (trail.length) show(trail[trail.length - 1]); else closeFiles(); };
  body.addEventListener('scroll', () => { if (body.scrollTop < 80 && !whole && !busy) page(trail[trail.length - 1].sid); }, { passive: true });
  go(p);
}
function skillsBox(reveal, scope) {
  closeFiles();
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; if (tag === 'button') e.type = 'button'; return e; };
  const win = filesEl = el('section', 'fwin skwin'); win.setAttribute('aria-label', 'Skills');
  const bar = el('div', 'fbar'), back = el('button', 'fbtn', '\u2190'), title = el('div', 'fpath'), shut = el('button', 'fbtn', '\u2715');
  back.setAttribute('aria-label', 'Back'); shut.setAttribute('aria-label', 'Close'); shut.onclick = closeFiles;
  const body = el('div', 'fview');
  bar.append(back, title, shut); win.append(bar, body); document.body.append(win);
  const place = () => {
    const r = logEl.getBoundingClientRect();
    Object.assign(win.style, { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' });
  };
  place();
  if (window.ResizeObserver) { filesWatch = new ResizeObserver(place); filesWatch.observe(logEl); }
  const moved = setInterval(() => { if (win !== filesEl) clearInterval(moved); else place(); }, 500);
  let at = 0;                          // where the list was scrolled to, for the way back
  const show = async () => {
    const j = await fetchJSON('/api/skills').catch(() => null);
    if (win !== filesEl) return;
    body.className = 'fview fgroups sklist'; body.textContent = ''; back.disabled = true;
    if (!j) { body.textContent = 'could not read the skills'; return; }
    // two groups, this project's own and the global ones; asked for one, only that one shows
    const shown = j.skills.filter(s => !scope || s.scope === scope);
    const on = list => list.filter(s => s.enabled).length + '/' + list.length;
    const gs = [['project', j.project || 'project'], ['global', 'Shared']].map(([k, name]) => ({ id: 'skills:' + k, name, list: shown.filter(s => s.scope === k) })).filter(g => g.list.length);
    const count = () => { title.textContent = 'skills ' + on(shown); for (const g of gs) if (g.box) g.box.querySelector('.set-now').textContent = on(g.list); };
    const has = reveal && gs.find(g => g.list.some(s => s.name === reveal));
    if (has) { accOpen.skills = has.id; batchAt[has.id] = Math.floor(has.list.findIndex(s => s.name === reveal) / LIST_BATCH); }
    else if (gs.length && accOpen.skills !== '' && !gs.some(g => g.id === accOpen.skills)) accOpen.skills = gs[0].id;
    let hit = null;
    const draw = (host, s) => {
      const row = el('div', 'skrow'), name = el('button', 'skname'), sw = el('button', 'sksw');
      name.append(el('b', '', s.name), el('span', '', s.desc));
      sw.setAttribute('role', 'switch'); sw.setAttribute('aria-label', s.name); sw.disabled = s.locked;
      sw.append(el('i'));
      const paint = () => { sw.setAttribute('aria-checked', String(s.enabled)); row.classList.toggle('off', !s.enabled); count(); };
      sw.onclick = async () => {
        sw.disabled = true;
        const r = await fetchJSON('/api/skill', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: s.name, on: !s.enabled }) }).catch(() => null);
        sw.disabled = false;
        if (r) { s.enabled = r.enabled; buzz('tick'); } else setStatus('could not switch ' + s.name);
        paint();
      };
      name.onclick = () => { at = body.scrollTop; open(s.name); };
      row.append(name, sw); host.append(row); paint();
      if (s.name === reveal) hit = row;
    };
    for (const g of gs) { g.box = listsBox(body, g.id, g.name, on(g.list), 'skills'); listBatch(g.box, g.id, g.list, draw); }
    count();
    if (!shown.length) { title.textContent = 'skills 0/0'; }
    body.scrollTop = at;
    if (hit) { hit.classList.add('found'); hit.scrollIntoView({ block: 'center' }); }
    reveal = '';
  };
  const open = async n => {
    const j = await fetchJSON('/api/skill?name=' + encodeURIComponent(n)).catch(() => null);
    if (win !== filesEl) return;
    title.textContent = n; back.disabled = false; back.onclick = show;
    body.className = 'fview ftext'; body.scrollTop = 0;
    body.textContent = j ? j.text + (j.cut ? '\n\u2026 (cut)' : '') : 'could not open it';
  };
  show();
}
if (QS.get('skills') === '1' && !SELFTEST) setTimeout(() => skillsBox(QS.get('reveal') || '', QS.get('scope') || ''), 600);
if (QS.get('agents') === '1' && !SELFTEST) setTimeout(async () => { openAgents(); const j = await fetchJSON('/api/agents'); if (j) renderAgents(j.agents); }, 700);
if (QS.get('files') === '1' && !SELFTEST) setTimeout(() => fileBrowser(QS.get('dir') || '', QS.get('reveal') || ''), 600);

// ---- "wait ten seconds" ticks down in its own box --------------------------------------------
// Any reply that asks for a wait gets a countdown under it. `since` is when the reply was made,
// so a redrawn chat keeps the same clock and an old reply gets none; it ends as a faint line.
const WAIT_WORDS = { 'half a': .5, 'half an': .5, a: 1, an: 1, five: 5, ten: 10, fifteen: 15, twenty: 20, thirty: 30, forty: 40, sixty: 60 };
const WAIT_RE = /\b(?:wait(?:\s+(?:about|another))?|(?:in|takes?)(?:\s+(?:about|around|roughly|under))?)\s+(\d{1,3}|half an?|an?|five|ten|fifteen|twenty|thirty|forty|sixty)[\s-]+(second|minute|hour)s?\b/i;   // any stated wait starts a countdown
function waitTimer(after, text, since) {
  const m = WAIT_RE.exec(text || ''); if (!m || !after || !after.parentNode) return;
  const secs = Math.round((WAIT_WORDS[m[1].toLowerCase()] || +m[1]) * ({ second: 1, minute: 60, hour: 3600 })[m[2].toLowerCase()]);
  const end = (since || Date.now()) + secs * 1000;
  if (!secs) return;                  // an old one draws as its finished record
  if (after.querySelector('.mods > .waitbox')) return;
  const box = document.createElement('div'); box.className = 'waitbox mod'; box.dataset.mod = 'timer'; box.setAttribute('role', 'timer');   // a module on its reply (session 25)
  const num = document.createElement('span'); num.className = 'wnum';
  const track = segBar();
  box.append(num, track); modBox(after).append(box); modFit(after);
  let counted = false;                // rings only for a countdown that ran here, not on a redraw
  const tick = () => {
    if (!box.isConnected) return clearInterval(iv);
    const left = Math.max(0, Math.ceil((end - Date.now()) / 1000));
    if (left) { counted = true; num.textContent = durText(left); segSet(track, left / secs, true); return; }
    clearInterval(iv); box.classList.add('done');
    if (counted) { answerReady(); announce('Time is up.'); }
    box.textContent = '\u2713 waited ' + (secs % 3600 === 0 ? secs / 3600 + (secs === 3600 ? ' hour' : ' hours') : secs % 60 ? durText(secs) : secs / 60 + (secs === 60 ? ' minute' : ' minutes')) +
      ' \u00b7 ' + new Date(end).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  };
  const iv = setInterval(tick, 250); tick();
}

// ---- the animation list: every animation by itself, with nothing real behind it ------------
// "Test the animations" (or ?anim=1). The list is part of the reply in the chat; a tap plays
// that one. No server call changes anything; demo bubbles and icons are taken away.
function animList(host) {
  if (!host) { host = bubble('comp', 'Animations'); host.dataset.src = 'computer'; host.dataset.model = 'konputer'; }
  if (host.querySelector(':scope > .anim-list')) return;
  const box = document.createElement('div'); box.className = 'anim-list';
  for (const [name] of animAll()) {
    const b = document.createElement('button'); b.type = 'button'; b.dataset.anim = name; b.textContent = name;
    box.append(b);
  }
  host.append(box); logEl.scrollTop = logEl.scrollHeight;
}
// looked up by name at the tap, so a list restored after a reload still plays
function animPlay(name) { const hit = animAll().find(a => a[0] === name); if (hit) { closeFiles(); hit[1](); } }
function animAll() {
  const aFile = async (act) => {
    const j = await fetchJSON('/api/files?path=notes').catch(() => null);
    const name = (j && j.files[0]) || 'demo.md';
    fileBrowser('notes', act === 'delete' ? '' : name, { act, was: act === 'rename' ? 'old-name.md' : act === 'delete' ? 'demo.md' : '' });
    if (act !== 'open') setTimeout(closeFiles, 2600);
  };
  return [
    // the real thing: save the screen, switch off, reload, switch on (session 22)
    ['App update', () => { swapSave(); const w = swapOff(); setTimeout(() => location.reload(), w + 30); }],
    ['Screen off', () => chatTube('off', () => { document.body.dataset.power = 'off';
      setTimeout(() => { delete document.body.dataset.power; logEl.scrollTop = logEl.scrollHeight; chatTube('on'); }, 2500); })],
    ['Countdown', () => { const b = bubble('comp dim', 'Demo: wait five seconds.'); waitTimer(b, b.textContent); setTimeout(() => b.remove(), 7200); }],
    ['File opens', () => aFile('open')],
    ['File renamed', () => aFile('rename')],
    ['File deleted', () => aFile('delete')],
    ['Highlight', () => guideTo(['gear'], true)],
  ];
}
if (QS.get('anim') === '1' && !SELFTEST) setTimeout(() => animList(), 2000);

const clockDigits = (h, m) => widgetDigits(h) + '<b><i></i><i></i></b>' + widgetDigits(m, 2);      // the timer's own digits
// Clock and battery in the header, for the APK, which hides Android's status bar.
(function sysBar() {
  if (!(window.App && typeof App.battery === 'function')) return;
  const bar = $('sysBar'), clock = $('clock'), fill = $('battFill'), bolt = $('battBolt');
  const tick = () => {
    const d = new Date();
    clock.innerHTML = clockDigits(d.getHours(), d.getMinutes());
    let b = ''; try { b = App.battery() || ''; } catch (e) {}
    const [lvl, chg] = b.split(',').map(Number);
    if (b && !isNaN(lvl)) {
      fill.setAttribute('width', Math.max(1, Math.round(17 * lvl / 100)));
      bolt.toggleAttribute('hidden', chg !== 1);
      bar.classList.toggle('low', lvl <= 15 && chg !== 1);
      $('batt').style.display = '';
    } else $('batt').style.display = 'none';
  };
  // Internet: one icon for Wi-Fi and mobile alike. Offline: a red cross; online: bars from how
  // fast the connection says it is (all four when it does not say).
  const net = () => {
    const c = navigator.connection, kind = c && c.effectiveType;
    $('net').dataset.bars = !navigator.onLine ? '0' : ({ 'slow-2g': '1', '2g': '2', '3g': '3' })[kind] || '4';
  };
  net(); addEventListener('online', net); addEventListener('offline', net);
  try { navigator.connection.addEventListener('change', net); } catch (e) {}
  bar.hidden = false; tick();
  // Keep the header clear of the camera hole. Centre hole: the header's empty middle is under
  // it, so only its height matters. Side hole: pad that side.
  const fitCutout = () => {
    let c = ''; try { c = (App.cutout && App.cutout()) || ''; } catch (e) {}
    const st = document.documentElement.style;
    document.body.classList.add('fullscreen');
    if (!c) { ['--cut-h', '--cut-l', '--cut-r'].forEach(v => st.removeProperty(v)); document.body.classList.remove('cutfit'); return; }
    const [l, t, r, btm, w] = c.split(',').map(Number);
    // A centre hole: the clock goes just left of it, the battery just right (the human, session 11).
    const centre = l > w / 3 && r < w * 2 / 3;
    document.body.classList.toggle('cutfit', centre);
    st.setProperty('--cut-x0', l + 'px'); st.setProperty('--cut-x1', r + 'px');
    st.setProperty('--cut-yc', ((t + btm) / 2) + 'px');
    st.setProperty('--cut-h', btm + 'px');
    st.setProperty('--cut-l', r < w / 3 ? (r + 4) + 'px' : '0px');
    st.setProperty('--cut-r', l > w * 2 / 3 ? (w - l + 4) + 'px' : '0px');
  };
  fitCutout(); setTimeout(fitCutout, 500);
  addEventListener('resize', fitCutout);
  setInterval(tick, 15000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) tick(); });
})();

// ---- this session's task list (session 25): the desk writes it to the server's tasks.json and ticks it as
// it works; the phone reads it every few seconds. It lives in the lists panel (session 31), its open
// count on the strip. A tick by hand is saved back.
let taskKey = '';
async function taskPoll() {
  if (document.visibilityState === 'hidden') return;
  const j = await fetchJSON('/api/tasks').catch(() => null); if (!j || !Array.isArray(j.tasks)) return;
  const key = JSON.stringify(j.tasks); if (key === taskKey) return; taskKey = key;
  taskList = j.tasks;
  if ($('widgetPin') && $('widgetPin')._raw) widgetPin($('widgetPin')._raw);
  if (dropId === 'w:lists') listsDraw($('dropPanel'));
}
function taskTick(i, done) {
  taskKey = '';                                   // the next poll redraws the count
  fetchJSON('/api/tasks', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ i, done }) }).catch(() => null);
}
if (!SELFTEST) { setTimeout(taskPoll, 1200); setInterval(taskPoll, 4000); }


// ---- modules (session 25, notes/modules-plan.md): what is live or drawn hangs under the message
// it belongs to, the box's own width, never a message of its own. A module stays on its message,
// so it is its own record. Timer, tasks, dials, drawings and the thinking cells are modules.
// The modules hang in one .mods box below the message's bottom edge, its width (app.css); the
// message keeps room for them under it (--mod-h), and stays the owner, so a redraw keeps them.
const modRO = typeof ResizeObserver === 'function' ? new ResizeObserver(es => es.forEach(e => modFit(e.target.parentNode))) : null;
function modBox(b) {
  let w = b.querySelector(':scope > .mods');
  if (!w) { w = document.createElement('div'); w.className = 'mods'; b.append(w); if (modRO) modRO.observe(w); }
  return w;
}
function modFit(b) {
  const w = b && b.querySelector(':scope > .mods'); if (!w) return;
  if (!w.children.length) { w.remove(); b.style.removeProperty('--mod-h'); b.classList.remove('has-mods'); return; }
  b.classList.add('has-mods'); b.style.setProperty('--mod-h', w.offsetHeight + 'px');
}
function modAttach(b, id) {
  const w = modBox(b);
  let m = w.querySelector(`:scope > .mod[data-mod="${id}"]`);
  if (!m) { m = document.createElement('div'); m.className = 'mod'; m.dataset.mod = id; w.append(m); }
  modFit(b);
  return m;
}
// pixel drawings, diagrams and box flows leave the text for one 'pic' module at the bottom
function modPictures(b) {
  if (!b) return;
  const pics = [...b.querySelectorAll('svg.px, svg.dg')].filter(x => !x.closest('.mod'));
  const flows = [...new Set([...b.querySelectorAll('li.box')].map(li => li.parentElement))].filter(x => x && !x.closest('.mod'));
  const all = [...pics, ...flows]; if (!all.length) return;
  const m = modAttach(b, 'pic'); all.sort((x, y) => x.compareDocumentPosition(y) & 4 ? -1 : 1).forEach(x => m.append(x));
  m.parentNode.prepend(m); modFit(b);
}
// ---- the module harness (session 25, voice/modules.md): a reply writes [[mod:name args]] on its own
// line; the app does the rest. Run on every draw of the reply, so each module is idempotent; the
// task list's changes carry the reply's time and the server ignores one older than the list.
const MOD_DUR = a => { let n = 0; for (const [, v, u] of String(a).matchAll(/(\d+)\s*([hms])/g)) n += +v * ({ h: 3600, m: 60, s: 1 })[u]; return n; };
// the projector's volume: read when drawn, set when the dial is let go
function tvDial(fit, what = 'volume') {
  const bright = what === 'brightness', show = (v, max) => bright ? v + '%' : v + '/' + max;
  const row = document.createElement('div'); row.className = 'ctl'; row.dataset.kind = 'range';
  const lab = document.createElement('span'); lab.className = 'ctl-lab'; lab.textContent = 'projector ' + what;
  const ctl = document.createElement('input'); ctl.type = 'range'; ctl.className = 'ctl-in'; ctl.min = bright ? 20 : 0; ctl.max = bright ? 100 : 15; if (bright) ctl.step = 5; ctl.disabled = true;
  const val = document.createElement('span'); val.className = 'ctl-val mono'; val.textContent = '…';
  const ask = body => fetchJSON('/api/tv/' + what, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).catch(() => null)
    .then(r => { ctl.disabled = !r; if (r) { ctl.max = r.max; ctl.value = r.v; } val.textContent = r ? show(r.v, r.max) : 'off'; fit(); });
  ctl.oninput = () => { val.textContent = show(ctl.value, ctl.max); };
  ctl.onchange = () => ask({ set: +ctl.value });
  row.append(lab, ctl, val); ask({});
  return row;
}
// Sounds to compare, in the chat: each row is the sound's own wave, and it lights up as it plays (v492). A tap plays or stops, a drag
// jumps. Nothing plays until it is touched, one at a time, and the reading voice pauses for it. The mic opening or leaving the app stops it.
const Sounds = (() => {
  const TYPES = { wav: 'audio/wav', mp3: 'audio/mpeg', ogg: 'audio/ogg', opus: 'audio/ogg', m4a: 'audio/mp4', flac: 'audio/flac' };
  const BARS = 64, got = new Map();                        // path -> its bytes and wave, fetched once
  let au = null, row = null, back = false, gen = 0, raf = 0;
  const clock = t => Math.floor(t / 60) + ':' + String(Math.round(t % 60)).padStart(2, '0');
  const at = (r, f) => { r.style.setProperty('--at', (Math.max(0, Math.min(1, f)) * 100).toFixed(2) + '%'); };
  const lost = r => { r.classList.add('lost'); r.title = 'this sound could not be played'; };
  function load(path) {
    const p = tabProject(), key = p + '|' + path;
    if (!got.has(key)) {
      const w = (async () => {
        const q = await fetch('/api/download?path=' + encodeURIComponent(path) + (p ? '&p=' + encodeURIComponent(p) : ''), { headers: { 'X-Voice-Token': token } });
        if (!q.ok) throw new Error(q.status);
        const raw = await q.arrayBuffer(), blob = new Blob([raw], { type: TYPES[path.split('.').pop().toLowerCase()] });
        const a = await new OfflineAudioContext(1, 1, 22050).decodeAudioData(raw), d = a.getChannelData(0), step = d.length / BARS, h = [];
        for (let i = 0; i < BARS; i++) { let e = 0, n = 0; for (let k = i * step | 0; k < (i + 1) * step; k += 3) { e += (d[k] || 0) ** 2; n++; } h.push(Math.sqrt(e / (n || 1))); }
        const top = Math.max(...h) || 1;
        return { blob, secs: a.duration, bars: h.map(x => Math.max(.05, Math.pow(x / top, .7))) };
      })();
      w.catch(() => got.delete(key)); got.set(key, w);
    }
    return got.get(key);
  }
  function draw(r, w) {
    const path = w.bars.map((h, i) => `M${i + .18} ${(50 - h * 48).toFixed(1)}h.64v${(h * 96).toFixed(1)}h-.64z`).join('');
    const svg = c => `<svg class="${c}" viewBox="0 0 ${BARS} 100" preserveAspectRatio="none" aria-hidden="true"><path d="${path}"/></svg>`;
    r.querySelector('.wave').innerHTML = svg('dim') + svg('lit'); r.querySelector('.len').textContent = clock(w.secs); r._secs = w.secs;
  }
  function stop(resume) {
    gen++; cancelAnimationFrame(raf); if (au) { au.pause(); URL.revokeObjectURL(au.src); au = null; }
    if (row) { row.classList.remove('on'); row.setAttribute('aria-label', 'play ' + row._name); at(row, 0); row = null; }
    if (resume && back && !micOpen()) Reader.resume(); if (resume !== null) back = false;
  }
  async function play(r, from) {
    const same = row === r;
    if (same && from == null) { stop(true); return; }
    if (same && au) { au.currentTime = from * r._secs; return; }
    stop(null); if (Reader.state() === 'playing' && Reader.pause()) back = true;
    const g = gen; row = r; r.classList.add('on'); r.classList.remove('lost'); r.setAttribute('aria-label', 'stop ' + r._name);
    try {
      const w = await load(r.dataset.path); if (g !== gen || micOpen()) return;
      if (!r._secs) draw(r, w);
      const a = au = new Audio(URL.createObjectURL(w.blob)); a.volume = vol();
      a.onended = () => { if (g === gen) stop(true); };
      if (from) a.currentTime = from * w.secs;
      await a.play(); if (g !== gen) return;
      const step = () => { if (g !== gen) return; if (!r._drag) at(r, a.currentTime / w.secs); raf = requestAnimationFrame(step); }; step();
    } catch (e) { if (g === gen) { stop(true); lost(r); } }
  }
  // the wave is drawn when its row comes on screen, so an old chat full of sounds fetches nothing
  const seen = new IntersectionObserver(es => es.forEach(e => {
    if (!e.isIntersecting) return; seen.unobserve(e.target); load(e.target.dataset.path).then(w => draw(e.target, w)).catch(() => lost(e.target));
  }));
  function add(b, args) {
    const [path, name] = String(args || '').split('|').map(x => x.trim());
    if (!TYPES[(path || '').split('.').pop().toLowerCase()]) return;
    const m = modAttach(b, 'sound'); if ([...m.children].some(x => x.dataset.path === path)) return;
    const r = document.createElement('button'); r.type = 'button'; r.className = 'snd'; r.dataset.path = path; r._name = name || path.split('/').pop();
    r.innerHTML = '<span class="name"></span><span class="len mono"></span><span class="wave"></span>'; r.querySelector('.name').textContent = r._name; r.setAttribute('aria-label', 'play ' + r._name);
    const where = e => { const q = r.querySelector('.wave').getBoundingClientRect(); return Math.max(0, Math.min(.999, (e.clientX - q.left) / q.width)); };
    let x0 = null;
    r.onpointerdown = e => { e.stopPropagation(); x0 = e.clientX; r._drag = false; };
    r.onpointermove = e => {
      if (x0 === null || !r._secs || (!r._drag && Math.abs(e.clientX - x0) < 8)) return;
      if (!r._drag) { r._drag = true; try { r.setPointerCapture(e.pointerId); } catch (x) {} }
      at(r, where(e));
    };
    r.onpointerup = e => { if (r._drag) { r._skip = true; setTimeout(() => { r._skip = false; }, 60); play(r, where(e)); } x0 = null; r._drag = false; };
    r.onpointercancel = () => { x0 = null; r._drag = false; if (row !== r) at(r, 0); };
    r.onclick = e => { e.stopPropagation(); if (!r._skip) play(r); };
    r.onkeydown = e => { if (row === r && au && /^Arrow(Left|Right)$/.test(e.key)) { e.preventDefault(); au.currentTime = Math.max(0, au.currentTime + (e.key === 'ArrowLeft' ? -5 : 5)); } };
    for (const ev of ['touchstart', 'touchmove']) r.addEventListener(ev, e => e.stopPropagation(), { passive: true });      // a drag here is not a swipe of the page
    m.append(r); modFit(b); seen.observe(r);
  }
  document.addEventListener('visibilitychange', () => { if (document.hidden) stop(); });
  new MutationObserver(() => { if (row && micOpen()) stop(); }).observe($('talk'), { attributes: true, attributeFilter: ['class'] });
  return { add, stop, playing: () => !!row, now: () => au ? au.currentTime : 0 };
})();
// Signing in to Claude Code (session 35): konputer runs its own login on the computer, this opens the page and hands back the
// code. The code goes to /api/signin and nowhere else, so it is never a message.
function signinDraw(m, fit, o = {}) {              // o: the first screen's own ask and done, and whether it only pretends (tour.js)
  const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls; if (text != null) e.textContent = text; return e; };
  const say = el('p', 'set-say'), row = el('div', 'signin-row');
  const ask = o.ask || (body => fetchJSON('/api/signin', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).catch(() => null)  .then(j => j || { error: 'Konputer did not answer.' }));
  const show = (text, ...parts) => { say.textContent = text; row.replaceChildren(...parts); fit(); };
  const btn = (text, go) => { const b = el('button', 'mini', text); b.type = 'button'; b.onclick = e => { e.stopPropagation(); buzz('tick'); go(); }; return b; };
  const first = (text = 'Claude is signed out on the computer.') => show(text, btn('Sign in', begin));
  const done = o.done || (() => show('Signed in. Say it again and Claude answers.'));
  async function begin() {
    show('Getting the page\u2026'); const j = await ask({ do: 'start' }); if (!j.url) return first(j.error);
    const box = el('input', ''); box.type = 'text'; box.placeholder = 'paste the code'; box.autocomplete = 'off'; box.autocapitalize = 'off'; box.spellcheck = false; box.setAttribute('aria-label', 'the code from the sign-in page');
    const send = async () => {
      const code = box.value.trim(); if (!code) { box.focus(); return; }
      say.textContent = 'Checking the code\u2026'; fit(); const r = await ask({ code }); box.value = '';
      if (r.on) done(); else if (r.over) first(r.error); else { say.textContent = r.error; fit(); }
    };
    box.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); send(); } };
    show(o.pretend ? 'The real one has a link to the sign-in page here, and you paste its code. In this rehearsal any word will do.' : 'Open the page, sign in, copy the code it gives and paste it here.', ...(o.pretend ? [] : [linkEl(j.url)]), box, btn('Send', send));
  }
  m.append(say, row); show('Looking\u2026');
  ask({ do: 'state' }).then(j => { if (j.on) done(); else first(j.error); });
}
const MODULES = {
  signin(b) { const m = modAttach(b, 'signin'); if (!m.childElementCount) signinDraw(m, () => modFit(b)); },
  brains(b) { const m = modAttach(b, 'brains'); if (!m.childElementCount) brainsDraw(m, tabProject(), () => modFit(b)); },
  sound(b, a) { Sounds.add(b, a); },
  tv(b) {
    if (!(window.ADDONS || []).includes('tv') || b.querySelector('.mods > .mod[data-mod="tv"]')) return;   // ADDONS: what the server runs (addons.py)
    const m = modAttach(b, 'tv'); m.classList.add('ctl-tray'); m.append(tvDial(() => modFit(b))); modFit(b);
  },
  timer(b, a, at) {
    const n = MOD_DUR(a); if (!n) return;
    waitTimer(b, n % 60 ? 'wait ' + n + ' seconds' : n % 3600 ? 'wait ' + n / 60 + ' minutes' : 'wait ' + n / 3600 + ' hours', at ? at * 1000 : undefined);
  },
  tasks(b, a, at) {
    const m = /^(set|done|doing)\s*:?\s*(.*)$/i.exec(a || '');
    const send = body => fetchJSON('/api/tasks', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).catch(() => null);
    const go = () => { taskKey = ''; taskPoll(); };
    if (!m) return go();
    if (m[1].toLowerCase() === 'set') send({ set: m[2].split(/\s*;\s*/).filter(Boolean), at }).then(go);
    else send({ [m[1].toLowerCase()]: (m[2].match(/\d+/g) || []).map(Number), at }).then(go);
  },
  dials(b, a) {
    const want = String(a || '').toLowerCase().split(/[\s,]+/).filter(Boolean);
    const ids = want.length ? PERSONA_IDS.filter(id => want.some(w => id.toLowerCase().includes(w))) : ['personaSliders'];
    if (!ids.length) return;
    b._guideIds = [...new Set([...(b._guideIds || []), ...ids])]; ctlTray(b);
  },
};
// Claude Code's own words when its login ran out: the sign-in hangs under them (session 35)
const SIGNED_OUT = /^\W*(?:Failed to authenticate|Not logged in|Login expired|Invalid API key|OAuth token has expired|Please run \/login)\b/i;
function modsRun(b, at) {
  if (b && b.classList.contains('comp') && SIGNED_OUT.test(bubbleText(b)) && !(b._modQ || []).some(q => q[0] === 'signin')) (b._modQ = b._modQ || []).push(['signin', '']);
  if (!b || !b._modQ) return;
  for (const [name, args] of b._modQ) { const f = MODULES[name]; if (f) try { f(b, args, at); } catch (e) { clog('module ' + name + ': ' + e); } }
}
