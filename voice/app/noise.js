// Background noise: an old drive. Off until asked for, made here, no sound files. It reads quietly the whole time konputer works, and
// the activity bar comes through it: a louder burst for each new block, a dull double knock when a step fails. Work starts
// with the drive spinning up, louder for its first ten seconds. With nothing running it clicks under your taps and slides, and is
// otherwise still: one faint tick every few minutes (v498, stray clicks sounded like something you had done). Softer under the reading voice, silent while the mic is open or the app is muted, asleep when the app is
// left. It had a fan until v496: too much.
const Noise = (() => {
  const W = 2 * Math.PI, S = Math.sin, R = Math.random, rnd = () => R() * 2 - 1;
  // one click = the arm starts and stops about 8 ms later, and the case rings: [Hz, share, decay s]. The human's pick of three.
  const RINGS = [[120, 1.2, .022], [310, .9, .013], [720, .5, .007], [1300, .2, .004]], SNAP = .4, GAP = .008, TOP = 2600;
  let ctx = null, out, top, low, tap, clicks = [], timer = 0, next = 0, idle = 0, boot = 0, was = '', seen = null;
  function click() {
    const r = ctx.sampleRate, B = ctx.createBuffer(1, r * .11 | 0, r), d = B.getChannelData(0);
    const rings = RINGS.map(([f, g, t]) => [f * (.94 + R() * .12), g * (.8 + R() * .4), t]);
    for (const [at, g0] of [[0, 1], [GAP * (.85 + R() * .3), .6]]) {
      const s0 = at * r | 0; let y = 0;
      for (let i = 0; i + s0 < d.length; i++) {
        const t = i / r; let v = SNAP * rnd() * Math.exp(-t / .0011);
        for (const [f, g, q] of rings) v += g * S(W * f * t) * Math.exp(-t / q);
        y += .55 * (v * Math.min(1, t / .0003) - y); d[s0 + i] += g0 * y;
      }
    }
    let e = 0; const n = r * .02 | 0; for (let i = 0; i < n; i++) e += d[i] * d[i];
    const g = .16 / Math.sqrt(e / n); for (let i = 0; i < d.length; i++) d[i] = Math.tanh(d[i] * g);
    return B;
  }
  function start() {
    const AC = window.AudioContext || window.webkitAudioContext; if (!AC) return false;
    ctx = new AC(); out = ctx.createGain(); out.gain.value = 0; out.connect(ctx.destination);
    top = ctx.createBiquadFilter(); top.type = 'lowpass'; top.frequency.value = TOP; tap = ctx.createGain(); tap.connect(out); top.connect(tap);
    low = ctx.createBiquadFilter(); low.type = 'lowpass'; low.frequency.value = 520; low.connect(tap);
    clicks = Array.from({ length: 14 }, click);
    return true;
  }
  function hit(at, g, dull) {
    const s = ctx.createBufferSource(), k = ctx.createGain();
    s.buffer = clicks[R() * clicks.length | 0]; s.playbackRate.value = (dull ? .5 : .95) + R() * .1; k.gain.value = g; s.connect(k).connect(dull ? low : top); s.start(at);
  }
  // a drive reads in patterns: an even run, a gallop or single steps
  function run(n, g) {
    const p = R(), gap = .012 + R() * .02; let t = Math.max(next, ctx.currentTime + .03);
    for (let i = 0; i < n; i++) { hit(t, (i === 0 || i === n - 1 ? 1 : .55 + .25 * R()) * g); t += p < .45 ? gap : p < .8 ? (i % 2 ? gap * 2.6 : gap) : .045 + R() * .05; }
    next = t + .1 + R() * .12;
  }
  // ten seconds of starting up: the arm sweeps out and back, slow then fast, and all of it louder
  function spinUp(t) {
    boot = t + 10; next = t + .03;
    for (let i = 0; i < 9; i++) { hit(next, .8 + i * .08); next += .11 - i * .009; }
    next += .22; run(12, 1.4); next += .1; run(10, 1.5);
  }
  function touched(n) {                                    // you did something: heard at once, whatever the drive is up to
    if (!settings.noise || !ctx || !level()) return;
    const go = () => { const t = ctx.currentTime; out.gain.cancelScheduledValues(t); out.gain.setValueAtTime(level(), t); tap.gain.setValueAtTime(settings.noiseVol ** 2 * 2, t); for (let i = 0; i < n; i++) hit(t + .005 + i * .028, i ? .7 : 1); };
    if (ctx.state === 'running') go(); else if (!document.hidden) ctx.resume().then(go).catch(() => {});
  }
  function knock() { const t = Math.max(next, ctx.currentTime + .03); hit(t, 1.5, true); hit(t + .17, 1.2, true); next = t + .5; }
  const count = () => { const all = beamCols.map(c => c[0]).join(''); return { own: all.length, bad: all.replace(/[a-z]/g, '').length }; };
  function follow(quiet) {                                 // what the bar drew since the last look
    const now = count(), old = seen; seen = now;
    if (!old || quiet || now.own < old.own) return;        // just switched on, silent, or a new turn: start from here
    const bad = Math.max(0, now.bad - old.bad), fresh = Math.max(0, now.own - old.own - bad);
    for (let i = Math.min(4, fresh); i > 0; i--) run(7 + R() * 7 | 0, ctx.currentTime < boot ? 1.6 : 1);      // many at once: the app was catching up
    if (bad) knock();
  }
  function level() {                                       // how loud it may be right now, 0..1
    if (settings.muted || micOpen() || Sounds.playing()) return 0;
    const speaking = Reader.state() === 'playing' || SpeechOut.speaking() || SrvTTS.speaking();
    return (settings.volume == null ? 1 : settings.volume) * (speaking ? .3 : 1);
  }
  function tick() {
    if (!ctx || ctx.state !== 'running') return;
    const busy = inFlight || document.body.hasAttribute('data-working'), v = level(), t = ctx.currentTime;
    if (busy) {
      if (was !== 'busy') { next = idle = t; if (was && v) { spinUp(t); idle = next; } }      // work starts, so does the drive
      follow(!v || was !== 'busy'); was = 'busy';
      if (v && t >= Math.max(next, idle)) { const up = t < boot; run(3 + R() * 9 | 0, (.32 + R() * .13) * (up ? 2 : 1)); idle = next + .15 + R() * R() * (up ? .7 : 1.6); }      // reading along
    }
    else {
      if (was !== 'rest') { if (!was) run(6, .8); was = 'rest'; seen = null; next = t + 180 + R() * 180; }      // just turned on: you hear that it is
      if (!v) next = Math.max(next, t + 1); else if (t >= next) { run(1, .3); next = t + 180 + R() * 180; }
    }
    out.gain.setTargetAtTime(v, t, v ? .15 : .01);
    tap.gain.setTargetAtTime(settings.noiseVol ** 2 * 2, t, .05);
  }
  function sync() {                                        // on or off, in front or not
    clearInterval(timer); timer = 0;
    if (!settings.noise || document.hidden) { if (ctx && ctx.state === 'running') { out.gain.value = 0; ctx.suspend().catch(() => {}); } return; }
    if (!ctx && !start()) return;
    if (ctx.state === 'suspended') ctx.resume().catch(() => {});
    was = ''; seen = null; next = 0; timer = setInterval(tick, 150);
  }
  document.addEventListener('visibilitychange', sync);
  // a browser lets sound start only after a touch; the mic going live hushes it at once, not at the next tick
  document.addEventListener('pointerdown', () => { if (ctx && settings.noise && ctx.state === 'suspended' && !document.hidden) ctx.resume().catch(() => {}); }, true);
  // the talk key opens the mic, so it stays silent
  document.addEventListener('pointerdown', e => { const b = e.target.closest && e.target.closest('button, summary, a, [role=button], input[type=range], .switch, #statusline'); if (b && b.id !== 'talk') touched(2); }, true);
  document.addEventListener('input', e => { if (e.isTrusted && e.target.type === 'range') touched(1); }, true);
  new MutationObserver(() => { if (ctx && micOpen()) { out.gain.cancelScheduledValues(ctx.currentTime); out.gain.setValueAtTime(0, ctx.currentTime); } })
    .observe($('talk'), { attributes: true, attributeFilter: ['class'] });
  return { sync, tick, state: () => ctx ? { ctx: ctx.state, mode: was, gain: out.gain.value, tap: tap.gain.value, next: next - ctx.currentTime } : null };
})();
Noise.sync();
