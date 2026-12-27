// The app updates itself: when its files change on the server the style is swapped in place, and
// anything else reloads the page at the first quiet moment. Kept apart from app.js on purpose,
// so a broken app.js still gets replaced by the fixed one.
(() => {
  if (/[?&]selftest=1/.test(location.search)) return;
  // the build this page itself was made from, stamped in by the server (session 34). A page out of the
  // saved copy (the server was out of reach) keeps its old stamp, so it knows it is old. The older of the
  // page and app.js counts: either one can come from the saved copy alone.
  const own = () => {
    const m = document.querySelector('meta[name="build"]'), [code, style] = m ? m.content.split(':') : [], js = window.APP_BUILD;
    return code && style ? { code: js && js < code ? js : code, style } : null;
  };
  const TRIED = 'comms.reloaded';                                      // which build was last reloaded for, and when
  let have = own(), seen = null, since = 0, typed = 0, told = '';
  const KEEP = 'comms.draft';
  const box = () => document.getElementById('text');
  try { const d = sessionStorage.getItem(KEEP); if (d && box()) { box().value = d; sessionStorage.removeItem(KEEP); } } catch (e) {}
  document.addEventListener('input', () => { typed = Date.now(); }, true);
  const probe = f => { try { return !!f(); } catch (e) { return false; } };   // app.js may be broken
  // mic: an open mic, or a press still opening one (the button shows rec). A stuck press with
  // nothing opening no longer holds updates back (session 12)
  const WAITS = { turn: () => inFlight, mic: () => recording || (pressed && talkBtn.classList.contains('rec')),
    reader: () => Reader.busy(),
    window: () => filesEl, typing: () => Date.now() - typed < 8000 };
  const waiting = () => Object.keys(WAITS).filter(k => probe(WAITS[k])).join(' ');
  // one line in the server's log: which build this page runs, and what has held an update back
  const tell = m => { try { fetch('/api/clientlog', { method: 'POST', body: m,
    headers: { 'X-Voice-Token': localStorage.getItem('comms-token') || '', 'Content-Type': 'text/plain' } }).catch(() => {}); } catch (e) {} };
  const build = async () => { try { const r = await fetch('/api/build', { cache: 'no-store' }); return r.ok ? await r.json() : null; } catch (e) { return null; } };
  // the baseline is read as the page loads, hidden or not: read any later, a change made in
  // between was taken for this page's own build, and it stayed old until reopened
  build().then(j => { if (!j) return; if (!have) have = j; tell('app loaded build ' + have.code + (have.code === j.code ? '' : ', an old copy; the server has ' + j.code)); });
  setInterval(async () => {
    if (document.visibilityState !== 'visible') return;
    const j = await build(); if (!j) return;
    if (!have) { have = j; return; }
    if (j.code === have.code && j.style === have.style) return;
    const key = j.code + ':' + j.style;
    if (key !== seen) { seen = key; since = Date.now(); return; }       // wait until the writing stops
    if (Date.now() - since < 3000) return;
    if (j.code === have.code) {
      for (const l of document.querySelectorAll('link[rel="stylesheet"][href*="app.css"]')) l.href = '/app.css?v=' + j.style;
      have = j; return;
    }
    const held = waiting();
    if (held) { if (told !== key && Date.now() - since > 30000) { told = key; tell('app update waiting on: ' + held + ' (rec=' + probe(() => recording) + ' auto=' + probe(() => autoListening) + ' pressed=' + probe(() => pressed) + ')'); } return; }
    // the reload may bring the saved copy again: once a minute for the same build, never a loop
    try {
      const [k, at] = (sessionStorage.getItem(TRIED) || '').split(' ');
      if (k === j.code && Date.now() - at < 60000) return;
      sessionStorage.setItem(TRIED, j.code + ' ' + Date.now());
    } catch (e) {}
    try { if (box() && box().value) sessionStorage.setItem(KEEP, box().value); } catch (e) {}
    let wait = 0;
    probe(() => { swapSave(); wait = swapOff(); return true; });
    setTimeout(() => location.reload(), wait + 30);
  }, 2500);
})();
