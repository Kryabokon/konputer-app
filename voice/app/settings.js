// konputer — settings: one localStorage key, one sheet, applied on load and on every change.
// Loaded before app.js; app.js reads `settings.*` and calls `openSheet()`.
'use strict';

const SETTINGS_KEY = 'comms.settings';
// a phone that has never run the app (read before anything below saves): tour.js starts the tutorial
const FIRST_OPEN = (() => { try { return localStorage.getItem(SETTINGS_KEY) === null; } catch (e) { return false; } })();

// Self-test only: /?selftest=1&settings=<urlencoded json> seeds the stored settings BEFORE
// they are read below, so the harness can drive tap mode, chirp on/off, etc. A normal link
// never rewrites a person's settings.
(() => {
  try {
    const q = new URLSearchParams(location.search);
    if (q.get('selftest') !== '1' || !q.get('settings')) return;
    const patch = JSON.parse(q.get('settings'));
    let cur = {};
    try { cur = JSON.parse(localStorage.getItem(SETTINGS_KEY) || '{}'); } catch (e) {}
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(Object.assign(cur, patch)));
  } catch (e) {}
})();
const SETTINGS_DEFAULTS = {
  voice: '', rate: 1.05, pitch: 1.0,          // speech
  output: 'auto',                             // auto | speaker | phones (Android shell only)
  speak: true, volume: 1, muted: false, autoListen: false, verbosity: 'brief', chirp: true,   // replies
  talk: 'hold', loadHistory: true,            // talk
  voiceBarge: false,                          // talk over the reply to stop it (Android shell only)
  talkMode: 'hold',                           // talk button: both | tap (conversation only) | hold (memo only)
  talkKey: 'down',                            // the phone shell's hold-to-talk volume key: down | up; the other one confirms (session 18)
  graceMs: 2000,                              // the take-back window after sending: 0 (off) 500 1000 2000 3000 ms
  quickLines: false,                          // the canned quick lines during that window
  crt: 'amber',                               // screen — the app's colour: amber | green | white | eink
  chatColor: {},                              // chat log, per project: { "<project>": auto | screen | <hue> }
  favs: [],                                   // starred projects, lowercase names, listed first in the menu (session 27)
  anim: true,                                 // motion and the boot/shut down effects
  hide: []                                    // parts of the screen switched off (Show)
};
// Missing keys fall back to defaults, so a later phase can add a field without a migration.
const settings = Object.assign({}, SETTINGS_DEFAULTS, (() => {
  try { return JSON.parse(localStorage.getItem(SETTINGS_KEY) || '{}'); } catch (e) { return {}; }
})());

// Once (session 5): the mic opens only while the button is held, unless chosen otherwise. Older
// saves carried 'both' and voice interrupt on, which left the phone listening to the room.
if (!settings.holdV1 && !/[?&]selftest=1/.test(location.search)) {
  Object.assign(settings, { talkMode: 'hold', voiceBarge: false, autoListen: false, holdV1: true });
  try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings)); } catch (e) {}
}

function saveSettings(patch) {
  Object.assign(settings, patch);
  try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings)); } catch (e) {}
  applySettings();
}

// Push the stored values into the speech tier and the document.
function applySettings() {
  SpeechOut.setRate(settings.rate);
  SpeechOut.setPitch(settings.pitch);
  SpeechOut.setVoice(settings.voice);
  SpeechOut.setOutput(settings.output);
  SpeechOut.setMuted(!settings.speak);
  const v = settings.muted ? 0 : settings.volume;          // muted = silent, still reading along
  SpeechOut.setVolume(v);
  if (typeof SrvTTS !== 'undefined') SrvTTS.setVolume(v);
  if (typeof paintMute === 'function') paintMute();
  if (!settings.voiceBarge && window.Barge) { try { Barge.disarm(); } catch (e) {} }   // off means off now
  document.body.dataset.talk = settings.talk;
  document.body.dataset.crt = settings.crt;
  document.body.dataset.anim = settings.anim ? 'on' : 'off';
  applyHidden();
  applyNeeded();
  applyChatColor();
  // the browser/WebView chrome follows the skin — a black bar above a white e-ink page
  // is the one part of the tube the stylesheet cannot reach
  const tc = document.querySelector('meta[name="theme-color"]');
  if (tc) tc.setAttribute('content', settings.crt === 'eink' ? '#ffffff' : '#060705');
  // color-scheme is declared on :root, which the body-scoped skin cannot reach — without
  // this the overscroll gutter stays dark behind a white page when you rubber-band the log
  document.documentElement.style.colorScheme = settings.crt === 'eink' ? 'light' : 'dark';
  const talk = document.getElementById('talk');
  if (talk && !talk.classList.contains('rec')) talk.textContent = typeof idleLabel === 'function' ? idleLabel() : 'TAP: TALK · HOLD: MEMO';
}

// Only visible if needed (rulebook 21, session 25): a row whose setting can do nothing right now
// is put away, not greyed. Its own [hidden] (no shell, no feature) is left alone: this is a class.
function applyNeeded() {
  const row = id => { const el = document.getElementById(id); return el && el.closest('.row'); };
  const need = (id, on) => { const r = row(id); if (r) r.classList.toggle('unneeded', !on); };
  const speak = settings.speak !== false;
  for (const id of ['voiceSel', 'volume', 'outputSel', 'rate', 'pitch', 'preview', 'optAuto']) need(id, speak);
  need('optVoiceBarge', speak && settings.talkMode !== 'hold');
  need('tkSize', !!settings.termKbd);
  const vb = document.querySelector('.set-box[data-cat="voice"]');   // nothing left in Voice: the box goes too
  if (vb) vb.classList.toggle('unneeded', ![...vb.querySelectorAll('.row')].some(r => !r.hidden && !r.classList.contains('unneeded')));
}

// ---- chat colour: the chat log's tint, chosen per project ----------------------
// The Screen colour is the app's; this one paints only #log (bubbles, chips, answer bars) by
// setting #log[data-chat], which app.css turns into a log-scoped --ph. Keyed by the project the
// screen is showing (body[data-project], set by app.js projectSeen), lower-cased so "Computer"
// and "computer" are one entry. Missing = amber. Four choices: amber, green, white, black (black on paper).
// E-ink ignores it in the stylesheet.
const CHAT_CHOICES = ['amber', 'green', 'white', 'black'];   // session 17: amber unless picked
function chatKey() { return String(document.body.dataset.project || '').trim().toLowerCase(); }
function chatChoice() {
  const m = settings.chatColor, c = m && typeof m === 'object' ? m[chatKey()] : '';
  return CHAT_CHOICES.includes(c) ? c : 'amber';
}
function chatOf(key) { const c = (settings.chatColor || {})[key]; return CHAT_CHOICES.includes(c) ? c : 'amber'; }
function applyChatColor() {
  const log = document.getElementById('log'); if (!log) return;
  const key = chatKey(), c = chatChoice();
  if (key) log.dataset.chat = c; else delete log.dataset.chat;   // no project yet: no tint until one is known
}
function paintChatSeg() {
  const seg = document.getElementById('chatColor'); if (!seg) return;
  const c = chatChoice();
  seg.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.c === c));
}
function bindChatSeg() {
  const seg = document.getElementById('chatColor'); if (!seg) return;
  paintChatSeg();
  seg.onclick = e => {
    const b = e.target.closest('button'); const key = chatKey();
    if (!b || !key || !CHAT_CHOICES.includes(b.dataset.c)) return;
    const map = Object.assign({}, settings.chatColor);
    if (b.dataset.c === 'auto') delete map[key]; else map[key] = b.dataset.c;   // auto is the default: not stored
    saveSettings({ chatColor: map }); paintChatSeg();
  };
}

// ---- Show: every part of the screen can be switched off (the human, session 12) -----------
// One list drives the switches, the stylesheet and the spoken "hide the meters" (the server's
// HIDE_PARTS uses the same ids). The gear is not here: it is the way back in.
const UI_PARTS = [
  ['clock',    'Clock and battery', 'the top bar\'s own clock',          '#sysBar'],
  ['status',   'Status mark',       'the dot beside the clock',           '#status'],
  ['project',  'Project name',      'and the chat name, top left',        'header .title'],
  ['speaker',  'Speaker',           'the mute button',                    '#muteBtn'],
  ['meters',   'Meters',            'context and usage bars',             '#statusline, #ctxWarn'],
  ['activity', 'Activity bar',      'the pulse and the activity line',     '#beam, #activity'],
  ['tags',     'Reply tags',        'CLAUDE, LOCAL over each reply',      '.comp[data-model]::after'],
  ['trails',   'Handover trails',   'you, local, claude boxes',           '#log .trail'],
  ['thinking', 'Thinking',          'the thinking box and its dots',      '#log .thinking'],
  ['caption',  'Caption',           'live words and the mic level',       '#caption, #meter'],
  ['power',    'Shut down button',  'bottom left',                        '#wrapBtn'],
  ['clip',     'Paperclip',         'attach files',                       '#clip'],
  ['text',     'Text box',          'and the send button',                '#text, #send'],
  ['talk',     'Talk button',       'the volume key still talks',         '#talk']
];
function hiddenParts() { return Array.isArray(settings.hide) ? settings.hide : []; }
function applyHidden() {
  let st = document.getElementById('hideStyle');
  if (!st) { st = document.createElement('style'); st.id = 'hideStyle'; document.head.appendChild(st); }
  const off = hiddenParts();
  st.textContent = UI_PARTS.filter(p => off.includes(p[0]))
    .map(p => p[3].split(',').map(x => x.trim()).join(', ') + ' { display: none !important; }').join('\n');
  paintShowParts();
}
function setPartShown(id, on) {
  const ids = id === 'all' ? UI_PARTS.map(p => p[0]) : [id];
  let off = hiddenParts().filter(x => !ids.includes(x));
  if (!on) off = off.concat(ids);
  saveSettings({ hide: off });
}
function paintShowParts() {
  const box = document.getElementById('showParts'); if (!box) return;
  const off = hiddenParts();
  box.querySelectorAll('[data-part]').forEach(b => setSwitch(b, !off.includes(b.dataset.part)));
}
function bindShowParts() {
  const box = document.getElementById('showParts'); if (!box || box.childElementCount) return;
  for (const [id, name, what] of UI_PARTS) {
    const row = document.createElement('div'); row.className = 'row';
    const lab = document.createElement('label'); lab.textContent = name;
    const sm = document.createElement('small'); sm.textContent = what; lab.appendChild(sm);
    const sw = document.createElement('button'); sw.className = 'switch'; sw.setAttribute('role', 'switch');
    sw.id = 'show-' + id; sw.dataset.part = id;
    sw.onclick = () => setPartShown(id, hiddenParts().includes(id));
    row.append(lab, sw); box.appendChild(row);
  }
  paintShowParts();
}

// The header of every turn request: what the server needs to shape the answer.
function turnOpts() {
  return JSON.stringify({ verbosity: settings.verbosity });
}

// ---- the sheet ----------------------------------------------------------------
const S = id => document.getElementById(id);
let sheetVoicesLoaded = false;

function openSheet() {                          // drops from the top bar, out of the gear (s31)
  if (typeof dropOnly === 'function') dropOnly('sheet');
  S('sheet').hidden = false; S('scrim').hidden = false;
  if (typeof dropPlace === 'function') { dropPlace(S('sheet'), S('topBar')); popFrom(S('sheet'), S('gear')); }
  S('gear').setAttribute('aria-expanded', 'true');
  refreshConnection(); loadVoices(); loadPersona();
}
function closeSheet() { if (typeof popInto === 'function') popInto(S('sheet'), S('gear')); S('sheet').hidden = true;  S('scrim').hidden = true; S('gear').setAttribute('aria-expanded', 'false'); }

function setSwitch(el, on) { el.setAttribute('aria-checked', on ? 'true' : 'false'); }
function bindSwitch(id, key) {
  const el = S(id); setSwitch(el, settings[key]);
  el.onclick = () => { setSwitch(el, !settings[key]); saveSettings({ [key]: !settings[key] }); };
}
function bindSeg(id, attr, key) {
  const seg = S(id);
  const paint = () => seg.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset[attr] === settings[key]));
  paint();
  seg.onclick = e => { const b = e.target.closest('button'); if (!b) return; saveSettings({ [key]: b.dataset[attr] }); paint(); };
}

// Terminal keyboard size: three key heights; dragging the keyboard's grip still sets any height
// between, and the nearest size lights up.
const TK_SIZES = { s: 34, m: 42, l: 52 };
function bindKbdSize() {
  const seg = S('tkSize'); if (!seg) return;
  const paint = () => {
    const h = +settings.termKbdH || 40;
    const near = Object.keys(TK_SIZES).reduce((a, k) => Math.abs(TK_SIZES[k] - h) < Math.abs(TK_SIZES[a] - h) ? k : a, 'm');
    seg.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.s === near));
  };
  paint();
  seg.onclick = e => {
    const b = e.target.closest('button'); if (!b) return;
    saveSettings({ termKbdH: TK_SIZES[b.dataset.s] }); paint();
    const pad = S('termKbd'); if (pad) pad.style.setProperty('--tk-h', TK_SIZES[b.dataset.s] + 'px');
  };
}

// Fills the voice <select>; returns how many voices it found (the self-test reads this).
async function loadVoices() {
  const sel = S('voiceSel');
  if (sheetVoicesLoaded) return sel.options.length - 1;
  const list = await SpeechOut.voices();
  sel.innerHTML = '<option value="">Default</option>';
  // the machine's own voices first: natural, the same on every device
  let srv = [];
  try {
    const r = await fetch('/api/voices', { headers: { 'X-Voice-Token': token }, cache: 'no-store' });
    if (r.ok) srv = (await r.json()).voices || [];
  } catch (e) {}
  // When the computer's four voices are there, they are the whole list — the phone's dozens
  // only appear as the fallback when the computer cannot be reached.
  if (srv.length) {
    sel.innerHTML = '';
    for (const v of srv) { const o = document.createElement('option'); o.value = 'srv:' + v.id; o.textContent = v.label; sel.appendChild(o); }
    if (!srv.some(v => 'srv:' + v.id === settings.voice)) saveSettings({ voice: 'srv:' + srv[0].id });
    sel.value = settings.voice;
    S('voiceNote').textContent = 'voices on konputer';
    sheetVoicesLoaded = true;
    return srv.length;
  }
  for (const v of list) {
    const o = document.createElement('option');
    o.value = v.name; o.textContent = v.label;
    if (v.name === settings.voice) o.selected = true;
    (srv.length ? phoneGroup() : sel).appendChild(o);
  }
  function phoneGroup() {
    let g = sel.querySelector('optgroup[data-phone]');
    if (!g) { g = document.createElement('optgroup'); g.label = SpeechOut.native() ? 'This phone' : 'This browser'; g.dataset.phone = '1'; sel.appendChild(g); }
    return g;
  }
  S('voiceNote').textContent = (srv.length || list.length)
    ? `${srv.length} on konputer · ${list.length} on this ${SpeechOut.native() ? 'phone' : 'browser'}`
    : (SpeechOut.native() ? 'voice list needs the newer app build' : 'no speech engine here');
  sheetVoicesLoaded = (list.length + srv.length) > 0;
  return list.length;
}

// Which road this page came by. The phone's shell knows (App.road, shell 0.19); a browser on the home address
// is at home. Anything else cannot tell, so the line stays away.
function roadNow() {
  let r = '';
  try { r = window.App && App.road ? App.road() : ''; } catch (e) {}
  if (!r && /^(10|192\.168|172)\.[\d.]+$/.test(location.hostname)) r = 'home';
  return r === 'home' ? 'home Wi-Fi' : r === 'tailscale' ? 'Tailscale' : '';
}
async function refreshAddresses() {
  const j = await fetchJSON('/api/where').catch(() => null);
  S('connHome').textContent = j ? j.home || 'not open' : 'unknown';
  S('connAway').textContent = j ? j.away || 'not open' : 'unknown';
  const road = roadNow();                     // after the answer, so the road it took is the one shown
  S('roadRow').hidden = !road; S('connRoad').textContent = road;
}
async function refreshConnection() {
  refreshAddresses();
  const t0 = performance.now();
  try {
    const r = await fetch('/api/health', { cache: 'no-store' });
    const j = await r.json();
    const ms = Math.round(performance.now() - t0);
    S('connHealth').textContent = `ok · ${ms} ms`; S('connHealth').className = 'kv mono ok';
    S('connModel').textContent = (j.model || '?') + (j.model_loaded ? '' : ' (cold)');
    S('connThread').textContent = j.session ? 'open' : 'none yet';
  } catch (e) {
    S('connHealth').textContent = 'unreachable'; S('connHealth').className = 'kv mono bad';
  }
}

// ---- personality dials: server-side (persona.json), so a voice "humor 75" and the sliders agree.
// A slider being moved, or a change not yet sent, is never repainted from the server under the thumb.
let personaTimer = 0, personaDirty = {};
// every dial slider, wherever it sits: tone dials in Personality, Local and Updates in Replies,
// Clean in Talk (the human, session 13)
const dialInputs = () => document.querySelectorAll('.persona input[type=range][data-k]');
function paintPersona(p) {
  if (!p || typeof p !== 'object') return;
  for (const el of dialInputs()) {
    const k = el.dataset.k;
    if (!(k in p) || k in personaDirty || document.activeElement === el) continue;
    el.value = p[k]; el.dataset.real = p[k]; personaShow(el);
  }
}
// What a dial's setting does, in a line under it that follows the slider (the human, session 13).
// Tone dials: the same three bands the models get (under 34, 34-66, 67 up); the others say the number.
const DIAL_SAYS = {
  humor: ['Straight answers, no jokes.', 'A light touch now and then.', 'Dry and sarcastic, inside the answer.'],
  directness: ['Diplomatic: options rather than verdicts.', 'A clear view, framed gently.', 'The answer first, said plainly, bad news included.'],
  detail: ['As short as it gets: one sentence.', 'The answer plus the one reason that matters.', 'The answer, why, and the key catch.'],
  warmth: ['Brisk: just the facts.', 'Polite and even.', 'Friendly and glad to help.'],
  initiative: ['Answers what you asked, then stops.', 'Offers an idea when it is clearly useful.', 'Says what it would do next, and why.'],
  persistence: ['Says its view once, then does it your way.', 'Argues one more round, then does it your way.', 'Argues up to three rounds, then does it your way.'],
  casual: ['Proper sentences, no slang.', 'Talks the way people talk.', 'Loose and easy, slang included.'],
  clean: ['For speaking practice: every um and pause written down, plus a note on your delivery.',
          'For speaking practice: ums written down, plus a note on your delivery.', 'Everyday use: ums and uhs are removed.'],
};
// The behaviour dials have three stops (the human, session 13): 0, 50, 100, shown as words. A
// number set by voice is kept; the slider sits at the nearest stop and the line says what it does.
const STOPS = { local: ['Off', 'Some', 'More'], updates: ['Off', 'Some', 'Often'], clean: ['Verbatim', 'Fillers', 'Clean'] };
const stopWord = (k, v) => STOPS[k][k === 'clean' ? (v < 34 ? 0 : v < 67 ? 1 : 2) : (v <= 0 ? 0 : v < 75 ? 1 : 2)];
function dialSays(k, v) {
  v = +v;
  if (k === 'local') return v <= 0 ? 'Everything goes to Claude.'
    : `Small talk up to ${Math.max(8, Math.round(v * 0.18))} words is answered here, the rest goes to Claude.`;
  if (k === 'updates') {
    if (v <= 0) return 'No progress lines while it works.';
    const s = Math.round(10 * 2 ** ((100 - v) / 25));
    return `A progress line after about ${s >= 90 ? Math.round(s / 60) + ' min' : s + ' s'} of quiet.`;
  }
  const t = DIAL_SAYS[k]; if (!t) return '';
  return t[v < 34 ? 0 : v < 67 ? 1 : 2];
}
// Length: a three-stop slider (the human, session 13), saved as before: one | brief | full
const LENGTHS = [['one', 'One', 'One short sentence per reply.'],
                 ['brief', 'Brief', 'Up to three sentences, plus a short list.'],
                 ['full', 'Full', 'A fuller answer, up to two short paragraphs.']];
function lengthShow(el) {
  const k = +el.value, L = LENGTHS[k] || LENGTHS[1];
  el.style.setProperty('--fill', (k * 50) + '%');
  const v = el.parentNode.querySelector('.pval'); if (v) v.textContent = L[1];
  let say = el.parentNode.querySelector('.psays');
  if (!say) { say = document.createElement('small'); say.className = 'psays'; el.parentNode.appendChild(say); }
  say.textContent = L[2];
}
function bindLength() {
  const el = S('verbosity'); if (!el) return;
  const at = LENGTHS.findIndex(L => L[0] === settings.verbosity);
  el.value = at < 0 ? 1 : at; lengthShow(el);
  el.oninput = () => { lengthShow(el); saveSettings({ verbosity: LENGTHS[+el.value][0] }); };
}
function personaShow(el) {
  el.style.setProperty('--fill', el.value + '%');
  const k = el.dataset.k, real = el.dataset.real !== undefined ? +el.dataset.real : +el.value;
  const v = el.parentNode.querySelector('.pval'); if (v) v.textContent = STOPS[k] ? stopWord(k, real) : el.value + '%';
  if (!el.closest('.persona')) return;
  let say = el.parentNode.querySelector('.psays');
  if (!say) { say = document.createElement('small'); say.className = 'psays'; el.parentNode.appendChild(say); }
  say.textContent = dialSays(k, real);
}
async function loadPersona() {
  if (typeof token === 'undefined' || !token) return;
  try {
    const r = await fetch('/api/persona', { headers: { 'X-Voice-Token': token }, cache: 'no-store' });
    if (r.ok) paintPersona((await r.json()).persona);
  } catch (e) {}
}
function sendPersona() {
  const body = personaDirty; personaDirty = {};
  if (!Object.keys(body).length || typeof fetchJSON !== 'function') return;
  fetchJSON('/api/persona', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    .then(j => { if (j && j.persona) paintPersona(j.persona); }).catch(() => null);
}
function bindPersona() {
  for (const el of dialInputs()) {
    personaShow(el);
    el.oninput = () => {
      delete el.dataset.real; personaShow(el); personaDirty[el.dataset.k] = +el.value;
      clearTimeout(personaTimer); personaTimer = setTimeout(sendPersona, 300);
    };
  }
}

function initSettingsUI() {
  S('gear').onclick = () => { if (S('sheet').hidden) openSheet(); else closeSheet(); };
  const foldAll = open => S('sheet').querySelectorAll('details.set-box').forEach(b => { b.open = open; });
  S('sheetOpenAll').onclick = () => foldAll(true);
  S('sheetFoldAll').onclick = () => foldAll(false);
  S('scrim').onclick = closeSheet;
  S('sheetClose').onclick = closeSheet;

  S('rate').value = settings.rate;   S('rateVal').textContent = (+settings.rate).toFixed(2);
  S('pitch').value = settings.pitch; S('pitchVal').textContent = (+settings.pitch).toFixed(2);
  S('rate').oninput  = e => { S('rateVal').textContent = (+e.target.value).toFixed(2);  saveSettings({ rate: +e.target.value }); };
  S('pitch').oninput = e => { S('pitchVal').textContent = (+e.target.value).toFixed(2); saveSettings({ pitch: +e.target.value }); };
  S('volume').value = settings.volume; S('volVal').textContent = Math.round(settings.volume * 100) + '%';
  for (const id of ['rate', 'pitch', 'volume']) { dialLit(S(id)); S(id).addEventListener('input', e => dialLit(e.target)); }
  S('volume').oninput = e => { S('volVal').textContent = Math.round(e.target.value * 100) + '%'; saveSettings({ volume: +e.target.value }); };
  S('voiceSel').onchange = e => saveSettings({ voice: e.target.value });
  S('preview').onclick = () => SpeechOut.preview('Konputer, reporting. This is the voice you chose.');

  bindSwitch('optSpeak', 'speak');
  bindSwitch('optAuto', 'autoListen');
  bindSwitch('optChirp', 'chirp');
  // flipped either way, it plays the chirp once, so you know the sound you are switching (session 13)
  S('optChirp').addEventListener('click', () => {
    try { SpeechOut.prime(); SpeechOut.chirp(1, typeof CHIRP_TONES === 'object' ? CHIRP_TONES[1] : undefined); } catch (e) {}
  });
  bindSwitch('optAnim', 'anim');
  // Interrupt by voice needs the shell's echo-cancelled listener; a plain browser has none.
  if (window.Barge) bindSwitch('optVoiceBarge', 'voiceBarge');
  else { const r = S('optVoiceBarge'); if (r && r.closest('.row')) r.closest('.row').hidden = true; }
  bindLength();
  // Choosing the output needs the shell; a browser or an older app has no say in it.
  if (SpeechOut.has('setOutput')) {
    bindSeg('outputSel', 'o', 'output');
    S('outputSel').addEventListener('click', e => { if (e.target.closest('button') && typeof rerouteSpeech === 'function') rerouteSpeech(); });
  } else { const r = S('outputSel'); if (r && r.closest('.row')) r.closest('.row').hidden = true; }
  bindSeg('crtColor', 'c', 'crt');
  bindSeg('talkMode', 'm', 'talkMode');
  bindSwitch('optQuick', 'quickLines');
  { // the take-back dial: five stops (session 18)
    const el = S('graceDial'), stops = [0, 500, 1000, 2000, 3000];
    const show = () => { el.style.setProperty('--fill', (el.value * 25) + '%'); const v = stops[+el.value];
      el.parentNode.querySelector('.pval').textContent = v ? (v / 1000) + 's' : 'Off'; };
    const at = stops.indexOf(+settings.graceMs); el.value = at < 0 ? 3 : at; show();
    el.oninput = () => { show(); saveSettings({ graceMs: stops[+el.value] }); };
  }
  // the volume key that talks, in the Android shell only (APK 0.7 has App.setTalkKeys)
  if (window.App && typeof App.setTalkKeys === 'function' && S('talkKey')) {
    S('talkKeyRow').hidden = false;
    bindSeg('talkKey', 'k', 'talkKey');
    const push = () => { try { App.setTalkKeys(settings.talkKey || 'down'); } catch (e) {} };
    if (settings.talkKey !== 'up') settings.talkKey = 'down';   // "both" is gone: one key talks, the other confirms
    push(); S('talkKey').addEventListener('click', () => setTimeout(push, 0));
  }
  bindKbdSize();
  bindShowParts();
  bindChatSeg();                              // re-synced by app.js projectSeen on every project switch
  bindPersona();

  S('forgetTok').onclick = () => {
    try { localStorage.removeItem('comms-token'); } catch (e) {}
    closeSheet(); location.reload();
  };
  S('pasteTok').onclick = () => { closeSheet(); S('tokenbar').classList.add('show'); S('token').focus(); };

  applySettings();
  if (new URLSearchParams(location.search).get('sheet') === '1') openSheet();   // screenshots/tests
}
document.addEventListener('DOMContentLoaded', initSettingsUI);
