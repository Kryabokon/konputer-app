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
  voice: '', rate: 1.05,                      // speech
  volume: 1, muted: false, chirp: true, chirpSound: 'half',   // replies; chirpSound: drive | half | floppy, one of them stays
  talk: 'hold', loadHistory: true,            // talk
  talkBtn: true,                              // the big talk button on the screen; off only where a volume key talks (v505)
  talkKey: 'down',                            // the phone shell's hold-to-talk volume key: down | up; the other one confirms (session 18)
  graceMs: 2000,                              // the take-back window after sending: 0 (off) 500 1000 2000 3000 ms
  crt: 'amber',                               // screen — the app's colour: amber | green | white | eink
  chatColor: {},                              // chat log, per project: { "<project>": auto | screen | <hue> }
  favs: [],                                   // starred projects, lowercase names, listed first in the menu (session 27)
  noise: false, noiseVol: 0.3,                // background noise (noise.js): on or not, and how loud
  anim: true                                  // motion and the boot/shut down effects
};
// Missing keys fall back to defaults, so a later phase can add a field without a migration.
const settings = Object.assign({}, SETTINGS_DEFAULTS, (() => {
  try { return JSON.parse(localStorage.getItem(SETTINGS_KEY) || '{}'); } catch (e) { return {}; }
})());
if ('cozy' in settings) { settings.noise = settings.cozy; settings.noiseVol = settings.cozyVol; for (const k of ['cozy', 'cozyVol', 'cozyFan', 'hide', 'pitch', 'quickLines']) delete settings[k]; }   // its name until v494
for (const k of ['output', 'noiseFan']) delete settings[k];
if (!settings.tvV1) delete settings.verbosity;             // the Detail dial says it now (v496); a TV keeps its own
// One volume (v495): all the way down is text only. volumeWas is where "on" goes back to.
if (settings.speak === false && settings.volume > 0) { settings.volumeWas = settings.volume; settings.volume = 0; }
function volumeSaid() { settings.speak = settings.volume > 0; if (settings.speak) settings.volumeWas = settings.volume; }
volumeSaid();

function saveSettings(patch) {
  Object.assign(settings, patch);
  if ('volume' in patch) volumeSaid();
  try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings)); } catch (e) {}
  applySettings();
}

// Push the stored values into the speech tier and the document.
function applySettings() {
  SpeechOut.setRate(settings.rate);
  SpeechOut.setVoice(settings.voice);
  SpeechOut.setOutput('auto');                             // follows the headphones
  SpeechOut.setMuted(!settings.speak);
  const v = settings.muted ? 0 : settings.volume;          // muted = silent, still reading along
  SpeechOut.setVolume(v);
  if (typeof SrvTTS !== 'undefined') SrvTTS.setVolume(v);
  if (typeof paintMute === 'function') paintMute();
  document.body.dataset.talk = settings.talk;
  document.body.dataset.crt = settings.crt;
  document.body.dataset.anim = settings.anim ? 'on' : 'off';
  document.body.toggleAttribute('data-notalk', !settings.talkBtn && !!(window.App && typeof App.setTalkKeys === 'function'));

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
  const need = (id, on) => { const el = document.getElementById(id), r = el && el.closest('.prow'); if (r) r.classList.toggle('unneeded', !on); };
  need('rate', settings.speak);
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
function setChatColor(key, c) {                       // amber is the default: not stored
  const map = Object.assign({}, settings.chatColor);
  if (c === 'amber') delete map[key]; else map[key] = c;
  saveSettings({ chatColor: map });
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

// A choice as a slider with named stops, in the dials' shape (v498): its word beside it, what it means under it.
// stops: [[value, word, line]]. pick runs when it is let go. el._word(value) sets it by name, for a spoken command.
function bindStops(id, stops, now, pick) {              // id, or the slider itself
  const el = typeof id === 'string' ? S(id) : id, row = el.parentNode, show = k => { const s = stops[k]; row.querySelector('.pval').textContent = s[1]; row.querySelector('.psays').textContent = s[2]; el.setAttribute('aria-valuetext', s[1]); dialLit(el); };
  el.max = stops.length - 1; el.style.setProperty('--parts', stops.length - 1); el.dataset.notch = '1';
  el._paint = () => { el.value = Math.max(0, stops.findIndex(s => s[0] === now())); show(+el.value); };
  el.oninput = () => show(+el.value);
  el.onchange = () => { pick(stops[+el.value][0]); el._paint(); };
  el._word = v => { const k = stops.findIndex(s => s[0] === v); if (k < 0) return false; el.value = k; el.onchange(); return true; };
  el._paint();
}
// off, on (the last one picked), or one of the three sounds; nothing = only paint what is chosen
function setChirp(v) {
  if (v) saveSettings(v === 'off' ? { chirp: false } : v === 'on' ? { chirp: true } : { chirp: true, chirpSound: v });
  if (S('chirpSel')._paint) S('chirpSel')._paint();
}
// The app's own keyboard: off, or one of three key heights. Dragging its grip still sets any height between, and the nearest lights up.
// kbdOn is app.js putting it up or away.
const TK_SIZES = { s: 34, m: 42, l: 52 };
function setKbd(v) {                                // off | s | m | l | on (as it was last)
  if (v) {
    const patch = { termKbd: v !== 'off' }; if (TK_SIZES[v]) patch.termKbdH = TK_SIZES[v];
    saveSettings(patch); if (typeof kbdOn === 'function') kbdOn(patch.termKbd);
    const pad = S('termKbd'); if (pad && TK_SIZES[v]) pad.style.setProperty('--tk-h', TK_SIZES[v] + 'px');
  }
  if (S('optTermKbd')._paint) S('optTermKbd')._paint();
}
function kbdNow() {
  const h = +settings.termKbdH || 40;
  return settings.termKbd ? Object.keys(TK_SIZES).reduce((a, k) => Math.abs(TK_SIZES[k] - h) < Math.abs(TK_SIZES[a] - h) ? k : a, 'm') : 'off';
}
function bindKbd() {
  bindStops('optTermKbd', [['off', 'Off', "The phone's own keyboard."], ['s', 'Small', "Konputer's own keys, small."], ['m', 'Medium', "Konputer's own keys."], ['l', 'Large', "Konputer's own keys, large."]], kbdNow, setKbd);
}

// The computer has one voice or none (v489). With none, the phone or the browser reads. Returns how many can (the self-test reads this).
async function loadVoices() {
  if (sheetVoicesLoaded) return 1;
  let srv = null;
  try {
    const r = await fetch('/api/voices', { headers: { 'X-Voice-Token': token }, cache: 'no-store' });
    if (r.ok) srv = (await r.json()).voices || [];
  } catch (e) {}
  if (!srv) return (await SpeechOut.voices()).length;          // not reached: what was used stays
  const v = srv.length ? 'srv:' + srv[0].id : '';
  if (settings.voice !== v) saveSettings({ voice: v });
  sheetVoicesLoaded = true;
  return srv.length || (await SpeechOut.voices()).length;
}
setTimeout(() => { if (token) loadVoices(); }, 1200);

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
    const road = roadNow(); S('connLine').textContent = 'Connected' + (road === 'home Wi-Fi' ? ', at home' : road ? ', away from home' : ''); S('connLine').className = '';
    S('connHealth').textContent = `ok · ${ms} ms`; S('connHealth').className = 'kv mono ok';
    S('connModel').textContent = (j.model || '?') + (j.model_loaded ? '' : ' (cold)');
    S('connThread').textContent = j.session ? 'open' : 'none yet';
  } catch (e) {
    S('connLine').textContent = 'Not connected'; S('connLine').className = 'bad';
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
  detail: ['As short as it gets: one sentence.', 'Up to three sentences: the answer and the reason that matters.', 'Up to two short paragraphs: the answer, why, and the key catch.'],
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
  S('scrim').onclick = closeSheet;
  S('sheetClose').onclick = closeSheet;

  const slide = (id, from, text, save, says) => {   // as the dials are: its value beside it, what that does under it
    const el = S(id), show = () => { dialLit(el); el.parentNode.querySelector('.pval').textContent = text(+el.value); el.parentNode.querySelector('.psays').textContent = says(+el.value); };
    el.value = from; show(); el.oninput = () => { save(+el.value); show(); };
  };
  const pct = v => Math.round(v * 100) + '%';
  slide('volume', settings.volume, v => v ? pct(v) : 'Text', v => saveSettings({ volume: v }),
    v => !v ? 'It only writes, nothing is read aloud.' : v < .34 ? 'Reads its answers aloud, quietly.' : 'Reads its answers aloud.');
  slide('rate', settings.rate, v => v.toFixed(2) + '×', v => saveSettings({ rate: v }),
    v => v < .95 ? 'Talks slowly.' : v <= 1.15 ? 'Talks at a normal pace.' : v < 1.5 ? 'Talks fast.' : 'Talks very fast.');
  S('rate').onchange = () => { if (!settings.muted) SpeechOut.preview('This is how fast I read.'); };
  slide('optNoise', settings.noise ? settings.noiseVol : 0, v => v ? pct(v) : 'Off', v => {
    const was = settings.noise; saveSettings(v ? { noise: true, noiseVol: v } : { noise: false });
    if (was !== settings.noise && typeof Noise !== 'undefined') Noise.sync();
  }, v => !v ? 'Silent while it works.' : 'A hard drive while it works, and clicks under your taps.');
  bindStops('chirpSel', [['off', 'Off', 'No sound when it listens or answers.'], ['drive', 'Drive', 'A drive clicks when it listens and when an answer is ready.'],
    ['half', 'Half', 'Half drive, half floppy, when it listens and answers.'], ['floppy', 'Floppy', 'A floppy when it listens and when an answer is ready.']],
    () => settings.chirp ? settings.chirpSound : 'off', v => { setChirp(v); try { SpeechOut.prime(); if (settings.chirp) SpeechOut.chirp(1, settings.chirpSound); } catch (x) {} });      // it plays as you pick it
  bindStops('crtColor', [['amber', 'Amber', 'Warm, like an old terminal.'], ['green', 'Green', 'Like an older terminal.'], ['white', 'White', 'Plain and bright.'], ['eink', 'E-ink', 'Black on white, for e-paper.']],
    () => settings.crt, v => saveSettings({ crt: v }));
  { // on or off and nothing between: a switch
    const el = S('optAnim'), show = () => el.setAttribute('aria-checked', settings.anim ? 'true' : 'false');
    show(); el.onclick = () => { saveSettings({ anim: !settings.anim }); show(); };
  }
  { // the take-back dial: five stops (session 18)
    const stops = [0, 500, 1000, 2000, 3000], at = stops.indexOf(+settings.graceMs);
    slide('graceDial', at < 0 ? 3 : at, v => stops[v] ? stops[v] / 1000 + 's' : 'Off', v => saveSettings({ graceMs: stops[v] }),
      v => stops[v] ? 'Time to tap a message and stop it from sending.' : 'Messages go out at once.');
  }
  // the volume key that talks, in the Android shell only (APK 0.7 has App.setTalkKeys)
  if (window.App && typeof App.setTalkKeys === 'function' && S('talkKey')) {
    S('talkKeyRow').hidden = S('talkBtnRow').hidden = false;
    const tb = S('optTalk'), said = () => { tb.setAttribute('aria-checked', settings.talkBtn ? 'true' : 'false'); S('talkBtnRow').querySelector('.psays').textContent = settings.talkBtn ? 'The big button on the screen. The volume key works too.' : 'Hidden: hold the volume key to talk.'; };
    said(); tb.onclick = () => { saveSettings({ talkBtn: !settings.talkBtn }); applySettings(); said(); };
    const push = () => { try { App.setTalkKeys(settings.talkKey || 'down'); } catch (e) {} };
    if (settings.talkKey !== 'up') settings.talkKey = 'down';   // "both" is gone: one key talks, the other confirms
    const el = S('talkKey'), show = () => {                    // one or the other, neither is off: both words, the lit one counts
      el.innerHTML = [['down', 'Down'], ['up', 'Up']].map(([k, t]) => `<span${settings.talkKey === k ? ' class="on"' : ''}>${t}</span>`).join('');
      el.setAttribute('aria-label', 'Talk key: volume ' + settings.talkKey + '. Tap for the other');
    };
    show(); el.onclick = () => { saveSettings({ talkKey: settings.talkKey === 'up' ? 'down' : 'up' }); show(); push(); };
    push();
  }
  bindKbd();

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
