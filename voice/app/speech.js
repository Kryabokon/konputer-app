// konputer — speech output, three tiers behind one object.
//
//   1. window.Speech   — the Android shell's TextToSpeech bridge (Speaker.java). Only tier
//                        that works inside the app: WebView has no Web Speech API at all.
//   2. speechSynthesis — a real browser (the laptop, the test harness).
//   3. nothing         — replies are still shown; speech is a convenience, never load-bearing.
//
// Voice, rate and pitch live here so the settings sheet and app.js share one source of
// truth. Everything is guarded: a speech failure must never break a turn (see app.js).
'use strict';

const SpeechOut = (() => {
  const st = { voice: '', rate: 1.05, pitch: 1.0, muted: false };
  let idleCb = null;

  function native() {
    try { return typeof Speech !== 'undefined' && Speech && typeof Speech.speak === 'function'; }
    catch (e) { return false; }
  }
  function has(fn) { try { return native() && typeof Speech[fn] === 'function'; } catch (e) { return false; } }
  function web() {
    try { return typeof SpeechSynthesisUtterance === 'function' && !!window.speechSynthesis; }
    catch (e) { return false; }
  }

  // ---- voices -----------------------------------------------------------------
  // Returns [{name, label}] — native voices from the bridge (present once the v4 APK ships;
  // older shells simply have no voices() and get an empty list), else the browser's.
  // English only: the picker lists hundreds of voices otherwise, and the answers are English.
  const isEnglish = v => /^en([-_]|$)/i.test(v.locale || '');
  async function voices() {
    if (native()) {
      if (!has('voices')) return [];
      try {
        const raw = JSON.parse(Speech.voices() || '[]');
        return raw.filter(isEnglish).map(v => ({
          name: v.name,
          label: `${v.locale || ''} · ${shortName(v.name)}${v.quality >= 400 ? ' · hq' : ''}${v.network ? ' · online' : ''}`
        }));
      } catch (e) { return []; }
    }
    if (web()) {
      let list = speechSynthesis.getVoices();
      if (!list.length) {                       // Chrome populates asynchronously
        await new Promise(r => { speechSynthesis.onvoiceschanged = r; setTimeout(r, 800); });
        list = speechSynthesis.getVoices();
      }
      return list.filter(v => isEnglish({ locale: v.lang })).map(v => ({ name: v.name, label: `${v.lang} · ${v.name}${v.localService ? '' : ' · online'}` }));
    }
    return [];
  }
  // The voice the shell is actually using right now ('' when the bridge cannot say).
  function current() {
    if (has('current')) { try { return String(Speech.current() || ''); } catch (e) { return ''; } }
    return st.voice;
  }
  function shortName(n) {                        // "en-us-x-tpf-local" -> "tpf"
    const m = /^[a-z]{2,3}-[a-z]{2,3}-x-([a-z0-9]+)/i.exec(n || '');
    return m ? m[1] : (n || 'voice');
  }

  // ---- settings ---------------------------------------------------------------
  function setVoice(name) { st.voice = name || ''; if (st.voice.startsWith('srv:')) return; if (has('setVoice')) try { Speech.setVoice(st.voice); } catch (e) {} }
  function setRate(r)     { st.rate  = +r || 1.0; if (has('setRate'))  try { Speech.setRate(st.rate); } catch (e) {} }
  function setPitch(p)    { st.pitch = +p || 1.0; if (has('setPitch')) try { Speech.setPitch(st.pitch); } catch (e) {} }
  function setMuted(m)    { st.muted = !!m; if (m) stop(); }
  // Voice volume 0..1: the shell's TTS takes it per utterance, the browser per utterance too;
  // a shell older than setVolume ignores it (the phone's own volume still rules).
  function setVolume(v)   { st.volume = Math.max(0, Math.min(1, +v)); if (has('setVolume')) { try { Speech.setVolume(st.volume); } catch (e) {} } }

  // Where the voice comes out: auto | speaker | phones. Only the Android shell can choose.
  function setOutput(o)   { st.output = o || 'auto'; if (has('setOutput')) { try { Speech.setOutput(st.output); } catch (e) {} } }

  // Apply voice/rate/pitch to a browser utterance (the web tier's equivalent of the setters).
  function configure(u) {
    u.rate = st.rate; u.pitch = st.pitch; u.volume = st.volume == null ? 1 : st.volume;
    if (st.voice && web()) {
      const v = speechSynthesis.getVoices().find(x => x.name === st.voice);
      if (v) u.voice = v;
    }
    return u;
  }

  // ---- speaking ---------------------------------------------------------------
  function speak(text) {
    if (!text || st.muted) return false;
    if (native()) { try { Speech.speak(text); } catch (e) {} return true; }
    return false;                                // web tier is queued by app.js (it owns the queue)
  }
  function preview(text) {
    if (st.output === 'phones' && has('headphones') && !Speech.headphones()) return;
    if (st.voice.startsWith('srv:') && typeof SrvTTS !== 'undefined') { SrvTTS.stop(); SrvTTS.say(text, 'preview-' + Date.now(), st.voice.slice(4)); return; }
    if (native()) { try { (has('preview') ? Speech.preview : Speech.speak)(text); } catch (e) {} return; }
    if (web()) {
      try { speechSynthesis.cancel(); speechSynthesis.speak(configure(new SpeechSynthesisUtterance(text))); } catch (e) {}
    }
  }
  function stop() {
    if (native()) { try { Speech.stop(); } catch (e) {} }
    if (web())    { try { speechSynthesis.cancel(); } catch (e) {} }
  }
  function speaking() {
    if (native()) { try { return !!Speech.speaking(); } catch (e) { return false; } }
    if (web())    { try { return speechSynthesis.speaking; } catch (e) { return false; } }
    return false;
  }

  // ---- chirp --------------------------------------------------------------------
  // The shell can play a real system tone; the browser needs an AudioContext that was
  // created inside a user gesture — prime() is called from the talk button for that.
  let ctx = null;
  function prime() {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!ctx) ctx = new AC();
      if (ctx.state === 'suspended' && !document.hidden) ctx.resume();
    } catch (e) {}
  }
  // Out of front, the chirp context lets go of the audio output: an idle live stream
  // crackled under other apps' sound. Back in front it resumes for the next chirp.
  document.addEventListener('visibilitychange', () => {
    if (!ctx) return;
    if (document.hidden) { if (ctx.state === 'running') ctx.suspend().catch(() => {}); }
    else prime();
  });
  // kind: 0 capture started, 1 answer ready, 2 agent out, 3 agent back. The caller's pips
  // ([Hz, start s, ring s]) are synthesised: a hard attack, a bell-like decay and a second,
  // out-of-tune partial for the metallic edge. The shell's system tone is only the fallback.
  function chirp(kind, tones) {
    if (st.output === 'phones' && has('headphones') && !Speech.headphones()) return;
    try {
      if (!ctx) prime();
      if (has('chirp') && (!ctx || ctx.state !== 'running' || !tones)) { Speech.chirp(kind || 0); return; }
      if (!ctx) return;
      const t0 = ctx.currentTime;
      const peak = Math.max(0.0002, 0.16 * (st.volume == null ? 1 : st.volume));
      (tones || [[2210, 0, 0.045], [2950, 0.045, 0.09]]).forEach(([hz, at, len]) => {
        [[1, 1, 'triangle'], [1.505, 0.45, 'sine']].forEach(([ratio, share, type]) => {
          const o = ctx.createOscillator(), g = ctx.createGain(), a = t0 + at, z = a + len;
          o.type = type; o.frequency.setValueAtTime(hz * ratio, a);
          g.gain.setValueAtTime(0.0001, a);
          g.gain.exponentialRampToValueAtTime(Math.max(0.0001, peak * share), a + 0.003);
          g.gain.exponentialRampToValueAtTime(0.0001, z);
          o.connect(g).connect(ctx.destination);
          o.start(a); o.stop(z + 0.01);
        });
      });
    } catch (e) {}
  }

  // ---- crackle ------------------------------------------------------------------
  // The old set switching on or off, synthesised: no sound files. A relay thunk, a whine
  // sweeping up (on) or down (off), sparse static that thins out, and a tick per boot line.
  function crackle(mode, ticks, secs) {
    if (st.volume === 0) return;                             // the speaker button
    try {
      prime();                                             // also resumes a suspended context
      if (!ctx) return;
      const on = mode === 'on', dur = secs || (on ? 3.6 : 2.2), t0 = ctx.currentTime + 0.02, rate = ctx.sampleRate;
      const out = ctx.createGain(); out.gain.value = st.volume == null ? 1 : st.volume; out.connect(ctx.destination);
      const buf = ctx.createBuffer(1, Math.ceil(rate * dur), rate), d = buf.getChannelData(0);
      let pop = 0;
      for (let i = 0; i < d.length; i++) {
        const k = i / d.length, heat = on ? Math.pow(1 - k, 1.6) : 0.25 + 0.75 * Math.abs(1 - 2 * k);
        if (Math.random() < 0.0016 * heat + 0.00012) pop = 0.35 + Math.random() * 0.65;
        d[i] = (Math.random() * 2 - 1) * (pop + 0.05 * heat) * (1 - k * k);
        pop *= 0.985;
      }
      const noise = ctx.createBufferSource(), band = ctx.createBiquadFilter(), ng = ctx.createGain();
      noise.buffer = buf; band.type = 'bandpass'; band.frequency.value = 2200; band.Q.value = 0.6; ng.gain.value = 0.32;
      noise.connect(band).connect(ng).connect(out); noise.start(t0);
      const tone = (type, from, to, at, len, level) => {
        const o = ctx.createOscillator(), g = ctx.createGain();
        o.type = type; o.frequency.setValueAtTime(from, t0 + at);
        o.frequency.exponentialRampToValueAtTime(to, t0 + at + len);
        g.gain.setValueAtTime(0.0001, t0 + at);
        g.gain.exponentialRampToValueAtTime(level, t0 + at + 0.015);
        g.gain.exponentialRampToValueAtTime(0.0001, t0 + at + len);
        o.connect(g).connect(out); o.start(t0 + at); o.stop(t0 + at + len + 0.02);
      };
      tone('sine', 140, 38, on ? 0 : dur - 0.45, 0.4, 0.5);                  // the thunk
      if (on) tone('sawtooth', 70, 900, 0.1, 1.1, 0.05);                     // the tube warming
      else tone('sawtooth', 1100, 45, 0.15, 1.2, 0.07);                      // and dying
      (ticks || []).forEach(ms => tone('square', 1480, 1320, ms / 1000, 0.03, 0.04));   // the teletype
      if (on) { tone('square', 880, 880, dur - 0.5, 0.09, 0.08); tone('square', 1320, 1320, dur - 0.36, 0.2, 0.08); }  // ready
    } catch (e) {}
  }

  // The shell reports utterance progress via window.onSpeechEvent(kind, id); 'idle' means
  // the queue drained — what auto-listen waits for.
  // A shell with sayId reports per-utterance progress (start | range | done | error, with the
  // word's character range) and the page's reader decides when the queue is truly idle — a
  // pause stops the engine without being "done". An older shell only has its own idle.
  let evCb = null, routeCb = null;
  window.onSpeechEvent = (kind, id, a, b) => {
    if (kind === 'idle') { if (!has('sayId') && idleCb) { try { idleCb(); } catch (e) {} } return; }
    if (kind === 'route') { if (routeCb) { try { routeCb(); } catch (e) {} } return; }   // headphones came or went
    if (evCb) { try { evCb(kind, id, a, b); } catch (e) {} }
  };
  function onIdle(cb) { idleCb = cb; }
  function onEvent(cb) { evCb = cb; }
  function onRoute(cb) { routeCb = cb; }
  function fireIdle() { if (idleCb) { try { idleCb(); } catch (e) {} } }

  return { native, web, has, voices, current, setVoice, setRate, setPitch, setMuted, setVolume, setOutput, configure,
           speak, preview, stop, speaking, prime, chirp, crackle, onIdle, onEvent, onRoute, fireIdle, state: st };
})();
