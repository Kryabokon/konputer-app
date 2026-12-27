// A self-update that does not blink: just before the page reloads, what is on screen is put
// aside and the screen switches off like a CRT; the new page paints it back at once, the screen
// switches on, and the live chat replaces it when it arrives. Loaded before app.js.
(() => {
  const KEY = 'comms.swap';
  const $id = id => document.getElementById(id);
  // The whole app is new, so the whole screen is the set: the old picture collapses to a line and
  // a dot like a CRT switched off, and the new one opens from a dot (the human, session 10).
  // Skipped on e-ink, with animations off, and for reduced motion. Never takes a touch.
  const still = () => {
    try { if (JSON.parse(localStorage.getItem('comms.settings') || '{}').anim === false) return true; } catch (e) {}
    try { if (matchMedia('(prefers-reduced-motion: reduce)').matches) return true; } catch (e) {}
    return document.body.dataset.crt === 'eink';
  };
  // The picture itself is squeezed, not covered: the app shrinks to a bright line, then a dot,
  // on a black glass, and the new app opens the same way. One smooth transform, no drawn lines.
  const OFF_MS = 900, ON_MS = 1000;
  const run = (mode, ms) => {
    const h = document.documentElement;
    h.classList.remove('crt-off', 'crt-on', 'crt-pre'); h.style.background = ''; void h.offsetWidth; h.classList.add('crt-' + mode);
    clearTimeout(h._crt);
    if (mode === 'on') h._crt = setTimeout(() => h.classList.remove('crt-on'), ms + 50);
  };
  window.swapStill = still;
  window.swapOff = () => {                          // returns how long to wait before reloading
    if (still()) return 0;
    run('off', OFF_MS);
    return OFF_MS;
  };
  window.swapPlay = () => {                         // the picture coming on
    if (still()) return;
    run('on', ON_MS);
  };
  // the live shut down card is not history: a copy of it would steal the real one's ids
  const logHTML = log => { const c = log.cloneNode(true); return c.innerHTML; };
  window.swapSave = () => {
    try {
      const log = $id('log');
      sessionStorage.setItem(KEY, JSON.stringify({ at: Date.now(), body: Object.assign({}, document.body.dataset),
        log: logHTML(log).slice(-200000), top: log.scrollTop, chat: log.dataset.chat || '',
        name: $id('projName').textContent, meters: $id('statusline').innerHTML }));
    } catch (e) {}
  };
  try {
    const s = JSON.parse(sessionStorage.getItem(KEY) || 'null'); sessionStorage.removeItem(KEY);
    if (!s || Date.now() - s.at > 20000) return;
    Object.assign(document.body.dataset, s.body);
    const log = $id('log');
    log.innerHTML = s.log; if (s.chat) log.dataset.chat = s.chat; log.classList.add('held');
    $id('projName').textContent = s.name; $id('statusline').innerHTML = s.meters;
    log.scrollTop = s.top;
    window.swapPlay();
    setTimeout(() => log.classList.remove('held'), 3000);
  } catch (e) {}
})();
