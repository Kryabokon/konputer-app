// A .md file in the file window, drawn as formatted text (session 26). Kept apart from app.js and
// touches only the element it is given, never the chat. Text goes in as text nodes, no innerHTML.
// Every pass of the block loop takes at least one line, so no file can hang it.
(() => {
  const INL = /(`[^`\n]+`)|\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\(([^)\s]+)\)/g;
  const make = (tag, cls) => { const e = document.createElement(tag); if (cls) e.className = cls; return e; };
  function inline(to, t) {
    let at = 0;
    for (const m of t.matchAll(INL)) {
      to.append(t.slice(at, m.index));
      const e = make(m[1] ? 'code' : m[2] ? 'strong' : 'u');
      e.textContent = m[1] ? m[1].slice(1, -1) : m[2] || m[3];
      to.append(e); at = m.index + m[0].length;
    }
    to.append(t.slice(at));
  }
  const ITEM = /^(\s*)([-*+]|\d+\.)\s+(.*)$/, HEAD = /^(#{1,6})\s+(.*)$/, RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
  const BREAK = l => !l.trim() || ITEM.test(l) || HEAD.test(l) || RULE.test(l) || /^\s*(```|\||>)/.test(l);
  window.mdFill = (box, text) => {
    const lines = String(text).split('\n');
    let i = 0;
    while (i < lines.length) {
      const l = lines[i];
      let m;
      if (!l.trim()) { i++; continue; }
      if (/^\s*```/.test(l)) {
        const code = [];
        for (i++; i < lines.length && !/^\s*```/.test(lines[i]); i++) code.push(lines[i]);
        i++;
        const p = make('pre'); p.textContent = code.join('\n'); box.append(p);
      } else if ((m = HEAD.exec(l))) {
        const h = make('div', 'md-h md-h' + Math.min(m[1].length, 3)); inline(h, m[2]); box.append(h); i++;
      } else if (RULE.test(l)) { box.append(make('hr')); i++; }
      else if (/^\s*\|/.test(l)) {                         // a table keeps its columns and scrolls sideways
        const rows = [];
        for (; i < lines.length && /^\s*\|/.test(lines[i]); i++) rows.push(lines[i]);
        const p = make('pre'); p.textContent = rows.join('\n'); box.append(p);
      } else if ((m = ITEM.exec(l))) {
        const li = make('div', 'md-li'), mark = make('span'), body = make('span');
        li.style.marginLeft = Math.min(m[1].length, 8) / 2 + 'em';
        mark.textContent = /\d/.test(m[2]) ? m[2] : '-';
        let t = m[3];
        for (i++; i < lines.length && /^\s+\S/.test(lines[i]) && !BREAK(lines[i]); i++) t += ' ' + lines[i].trim();
        inline(body, t); li.append(mark, body); box.append(li);
      } else {
        const quote = /^\s*>/.test(l), strip = x => quote ? x.replace(/^\s*>\s?/, '') : x;
        let t = strip(l);
        for (i++; i < lines.length && (quote ? /^\s*>/.test(lines[i]) : !BREAK(lines[i])); i++) t += ' ' + strip(lines[i]).trim();
        const p = make('p', quote ? 'md-q' : ''); inline(p, t); box.append(p);
      }
    }
  };
})();
