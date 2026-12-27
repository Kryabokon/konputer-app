// The keyboard's words, all on the phone: autocorrect and the three words over the keys. No model, no network while
// you type. The list comes from konputer (server/spell.py, /api/words) and is kept here, one per project.
// data: {words: [sorted], n: {word: how wanted}, next: {word: [[word, count]...]}, fixed: {typo: word}, after: {word: [words]}}
function wordEngine(data) {
  const order = data.words, known = new Set(order), own = (o, k) => (Object.prototype.hasOwnProperty.call(o, k) ? o[k] : undefined);
  const n = w => own(data.n, w) || 0, ABC = 'abcdefghijklmnopqrstuvwxyz', KEYS = {};
  ['qwertyuiop', 'asdfghjkl', 'zxcvbnm'].forEach((row, y) => [...row].forEach((c, x) => { KEYS[c] = [x + y * .4, y]; }));
  const near = (a, b) => { const p = KEYS[a], q = KEYS[b]; return !!(p && q && Math.abs(p[0] - q[0]) <= 1.5 && Math.abs(p[1] - q[1]) <= 1); };
  const cap = (w, like) => (/^[A-Z]/.test(like) ? w.charAt(0).toUpperCase() + w.slice(1) : w);
  // every word one slip away, with how likely the slip is: swapped, doubled, extra, neighbouring or missed key
  function edits(w, take) {
    for (let i = 0; i <= w.length; i++) {
      const head = w.slice(0, i), tail = w.slice(i);
      if (tail.length > 1 && tail[0] !== tail[1]) take(head + tail[1] + tail[0] + tail.slice(2), 9);
      if (tail) {
        take(head + tail.slice(1), (i && w[i - 1] === tail[0]) || tail[1] === tail[0] ? 8 : 3);
        for (const c of ABC) if (c !== tail[0]) take(head + c + tail.slice(1), near(c, tail[0]) ? 6 : 1);
      }
      for (const c of ABC) take(head + c + tail, head.slice(-1) === c || tail[0] === c ? 7 : 4);
    }
  }
  // a word changes only when it is no word and one real word clearly wins; '' leaves it alone
  function fix(word) {
    const low = word.toLowerCase(), set = own(data.fixed, low);
    if (set && (word.length === 1 || word.slice(1) === low.slice(1))) { const put = cap(set, word); return put === word ? '' : put; }   // "IM" is something else
    if (!/^[A-Za-z][a-z]{2,23}$/.test(word) || known.has(low) || known.has(word)) return '';
    if (/^[A-Z]/.test(word) && word.length < 4) return '';
    const best = new Map();
    edits(low, (c, weight) => { if (known.has(c)) best.set(c, Math.max(best.get(c) || 0, weight * Math.pow(1 + n(c), .6))); });
    const ranked = [...best].sort((a, b) => b[1] - a[1]);
    if (!ranked.length || (ranked.length > 1 && ranked[0][1] < 1.6 * ranked[1][1])) return '';
    return cap(ranked[0][0], word);
  }
  // up to three, best first; word: the letters so far, '' right after a space; prev: the word before
  function suggest(word, prev) {
    if (word && !/^[A-Za-z][A-Za-z']{0,23}$/.test(word)) return [];
    const low = word.toLowerCase(), before = (prev || '').toLowerCase(), follows = own(data.next, before) || [];
    let out;
    if (!low) out = [...follows.filter(f => f[1] > 1).slice(0, 3).map(f => f[0]), ...(own(data.after, before) || []), 'the', 'and', 'to'].filter(w => w !== before);
    else {
      const after = new Map(follows), score = w => n(w) + 400 * (after.get(w) || 0), ends = [];
      let a = 0, b = order.length;
      while (a < b) { const m = (a + b) >> 1; if (order[m] < low) a = m + 1; else b = m; }
      for (; a < order.length && order[a].startsWith(low); a++) if (order[a] !== low && (score(order[a]) || low.length > 2)) ends.push(order[a]);      // a word never used here still counts, last
      ends.sort((x, y) => score(y) - score(x) || x.length - y.length || (x < y ? -1 : 1));
      const put = fix(word);
      const sure = put && (n(put.toLowerCase()) || own(data.fixed, low));      // a rare word is a worse guess than the end of the one being typed
      out = [...(sure ? [put] : []), ...(n(low) && low.length > 1 ? [low] : []), ...ends.slice(0, 3), ...(put ? [put] : [])];
    }
    return [...new Set(out.map(w => cap(w === 'i' ? 'I' : w, word)))].slice(0, 3);
  }
  return { fix, suggest };
}
// The list for this project: the kept one at once, then a newer one if konputer has it.
const Words = {
  engine: null, project: null, asked: 0,
  async load(project, get) {
    if (this.project !== project) { this.project = project; this.engine = null; this.asked = 0; }
    if (this.asked && Date.now() - this.asked < (this.engine ? 6 * 3600e3 : 15e3)) return;
    this.asked = Date.now();
    const key = '/words/' + encodeURIComponent(project || '');
    let box = null, kept = null;
    try { box = await caches.open('comms-words'); const r = await box.match(key); kept = r ? await r.json() : null; } catch (e) {}
    if (kept && this.project === project && !this.engine) this.engine = wordEngine(kept);
    const j = await get('/api/words?v=' + (kept ? kept.v : '')).catch(() => null);
    if (!j || !j.words) return;                     // the same list, or nobody home
    if (this.project === project) this.engine = wordEngine(j);
    try { if (box) await box.put(key, new Response(JSON.stringify(j))); } catch (e) {}
  }
};
// node words.js < list.json: run by spell.py's selftest
if (typeof module !== 'undefined' && typeof require !== 'undefined' && require.main === module) {
  const w = wordEngine(JSON.parse(require('fs').readFileSync(0, 'utf8'))), bad = [];
  const is = (got, want, what) => { if (JSON.stringify(got) !== JSON.stringify(want)) bad.push(what + ': ' + JSON.stringify(got)); };
  for (const [raw, want] of Object.entries({ creare: 'create', mesaage: 'message', annd: 'and', corect: 'correct', teh: 'the', dont: "don't", Mesage: 'Message',
    keybaord: 'keyboard', Dont: "Don't", Teh: 'The', i: 'I', message: '', konputer: '', xqzvw: '', ab: '', README: '', x2: '', lets: '', its: '', I: '', IM: '', constructor: '' })) is(w.fix(raw), want, raw);
  is(w.suggest('mes', '')[0], 'message', 'mes'); is(w.suggest('Mes', '')[0], 'Message', 'Mes'); is(w.suggest('dont', '')[0], "don't", 'suggest dont');
  is(w.suggest('konp', '')[0], 'konputer', 'own word'); is(w.suggest('', 'want')[0], 'to', 'after want'); is(w.suggest('', '').length, 3, 'start'); is(w.suggest('x2', ''), [], 'x2'); is(w.suggest('', 'constructor').length, 3, 'constructor');
  console.log(bad.length ? 'words: ' + bad.join(' | ') : 'words: fixes, leaves and suggests ok'); process.exit(bad.length ? 1 : 0);
}
