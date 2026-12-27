"""The lists panel (session 31): the project's to-do list and its phone checks, read for the phone.

  to do    context/next.md, its top-level lines ("- " or "1. "), read only
  bugs     the open lines of context/bugs.md, written by "konputer bug <words>", shown with the to-do
  checks   the open lines of the project's checklist (its checklist widget's file, else context/to-check.md)

A check can be ticked from the phone. A line is named by a hash of its own text, never by its number,
so a file edited in between ticks the right line or none. No model involved.

  python3 lists.py            selftest
  python3 lists.py show DIR   what /api/lists would return
"""
import hashlib
import json
import re
import threading
import time
from pathlib import Path

CHECK = re.compile(r'^(\s*[-*] \[)([ xX!])(\] )(.*)$')
CAP = 300
_LOCK = threading.Lock()


def _plain(t: str) -> str:
    return ' '.join(re.sub(r'\*\*|`', '', t).split())


def _split(text: str) -> dict:
    """A title and the rest: the bold words, else the first sentence, cut at a word."""
    m = re.match(r'\s*\*\*(.+?)\*\*:?\s*(.*)', text, re.S)
    if m:
        head, rest = m.group(1), m.group(2)
        tag = re.match(r'\[([^\]]+)\]\s*(.*)', head, re.S)
        if tag:                                    # "[Bug] The name": the name; "[Tidy]" alone keeps its tag
            head = tag.group(2) or tag.group(1)
    else:
        m = re.match(r'(.{8,}?[.:!?])\s+(.*)', text, re.S)
        head, rest = (m.group(1), m.group(2)) if m else (text, '')
    head, rest = _plain(head).rstrip(':.'), _plain(rest)
    if len(head) > 90:
        cut = head[:90].rsplit(' ', 1)[0]
        head, rest = cut + '…', _plain(text)
    return {'text': head, 'more': rest[:1200]}


def _group(text: str, heading: str) -> str:
    """The list a line belongs to: its own "[Tag]", else the heading it stands under."""
    m = re.match(r'\s*(?:\*\*)?\[([^\],]{2,30})[^\]]*\](?!\()', text)
    if m:
        return _plain(m.group(1)).capitalize()
    h = re.sub(r'^\d+\w?\.\s*', '', _plain(heading.replace('~~', '')))
    h = re.split(r'\s+[—·(]|:\s', h)[0].rstrip('.:')
    return h if len(h) <= 40 else h[:40].rsplit(' ', 1)[0] + '…'


def _steps(rest: str) -> dict:
    """"(s31): do this → see that" as its two halves, for a check that is written that way."""
    if '→' not in rest:
        return {}
    do, see = (x.strip(' .') for x in re.sub(r'^\([^)]*\)\s*[:,—-]?\s*', '', rest).split('→', 1))
    return {'do': do[:1].upper() + do[1:], 'see': see[:1].upper() + see[1:]} if do and see else {}


def _rank(text: str) -> dict:
    """From a check's brackets, "(s31, P1, run: two devices, blocked by: a laptop)": its priority, the one
    action that settles it with others, and what it waits for."""
    m = re.search(r'\*\*\s*\(([^()]*)\)', text)
    bits = [b.strip() for b in m.group(1).split(',')] if m else []
    out = {}
    for b in bits:
        if re.fullmatch(r'P[1-3]', b):
            out['p'] = int(b[1])
        elif b.startswith('run: '):
            out['run'] = b[5:60]
        elif b.lower().startswith('blocked by: '):
            out['blocked'] = b[12:].strip()
    return out


def _blocked(item: dict) -> dict:
    """A to-do line ends "Blocked by: X.": X apart from the rest, and nothing at all for "nothing"."""
    m = re.search(r'\s*\bblocked by:\s*(.+)$', item['more'], re.I | re.S)
    if not m:
        return item
    why = m.group(1).strip().rstrip('.')
    out = {**item, 'more': item['more'][:m.start()].strip()}
    return out if re.match(r'(?:nothing|none)\b', why, re.I) else {**out, 'blocked': why}


def _items(text: str, start) -> list:
    """[(match, whole text, heading)]: a line `start` matches, joined with the indented lines under it.
    The heading is the nearest ## above it, '' under the title alone."""
    out, head = [], ''
    for line in text.splitlines():
        m = start.match(line)
        if re.match(r'#{2,4}\s', line):
            head = line.lstrip('# ').strip()
        if m:
            out.append([m, m.group(m.lastindex), head])
        elif out and out[-1] and line[:1] in ' \t' and line.strip():
            out[-1][1] += ' ' + line.strip()
        else:
            out.append(None)                       # a heading or a blank ends the item
    return [x for x in out if x]


# "konputer bug <words>", "log a bug: <words>", from any project. Speech-to-text often hears "computer".
_BUG = re.compile(r"^(?:(?:hey|ok|okay|please|so|new|another|a|there's a|there is a|i found a)[,\s]+)*"
                  r"(?:(?:[kc]om?[mn]?puter)[,.:!\s]+bug|log (?:a|this|another) (?:new )?(?:(?:[kc]om?[mn]?puter) )?bug)\b"
                  r"(?!\s+(?:fix(?:es|ed|ing)?|verb)\b)[\s:,.;!?–—-]*(.*)$", re.I | re.S)
BUG_LINE = re.compile(r'^- \[ \] (\d{4}-\d\d-\d\d \d\d:\d\d) · (.+?) · (\S+): (.+)$')
BUG_HEAD = ('# Bugs\n\nSaid from the phone with "konputer bug", in the human\'s own words; the newest is last. Log only: nothing '
            'is\nfixed by being here. Mark a line [x] when its fix is in. Read them when a session opens.\n\n')


def bug_words(said: str):
    """What went wrong, for a line that logs a bug ('' when it only says "konputer bug"); None for any other line."""
    m = _BUG.match(said.strip())
    return ' '.join(m.group(1).split()) if m else None


def bug_add(home, words: str, project: str, version: str, now: float = None) -> None:
    """One line at the end of konputer's own context/bugs.md, whichever project it was said in."""
    p = Path(home) / 'context' / 'bugs.md'
    line = f"- [ ] {time.strftime('%Y-%m-%d %H:%M', time.localtime(now))} · {project} · {version}: {words}\n"
    with _LOCK:
        old = p.read_text() if p.exists() else BUG_HEAD
        tmp = p.with_name(p.name + '.tmp')
        tmp.write_text(old + ('' if old.endswith('\n') else '\n') + line)
        tmp.replace(p)


def bugs(project_dir) -> list:
    try:
        text = (Path(project_dir) / 'context' / 'bugs.md').read_text()
    except OSError:
        return []
    out = []
    for m in filter(None, map(BUG_LINE.match, text.splitlines())):
        at, project, version, words = m.groups()
        one = _split(words)
        said = f'Said in {project}, {at}, {version}.'
        out.append({'text': one['text'], 'more': f"{one['more']} {said}".strip(), 'group': 'Bugs'})
    return out[::-1]


def checks_file(project_dir):
    d = Path(project_dir).resolve()
    names = []
    try:
        for w in json.loads((d / '.konputer' / 'widgets.json').read_text()):
            if isinstance(w, dict) and w.get('part') == 'checklist':
                names.append(str(w.get('file', '')))
    except (OSError, ValueError, TypeError):
        pass
    for n in names + ['context/to-check.md']:
        p = (d / n).resolve()
        if n and d in p.parents and p.is_file():
            return p
    return None


def _key(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:16]


def read(project_dir) -> dict:
    todo, checks = [], []
    try:
        text = (Path(project_dir) / 'context' / 'next.md').read_text()
        todo = [{**_blocked(_split(t)), 'group': _group(t, h) or 'Next up'} for _, t, h in _items(text, re.compile(r'^(?:[-*]|\d+[.)])\s+(.*)$'))][:CAP]
    except OSError:
        pass
    todo = (todo + bugs(project_dir))[:CAP]
    p = checks_file(project_dir)
    if p:
        for m, whole, h in _items(p.read_text(), CHECK):
            if m.group(2) in ' !' and not m.group(4).startswith('TO DO'):
                one = _split(whole)
                checks.append({**one, **_steps(one['more']), **_rank(whole), 'group': _group(whole, h) or 'Other', 'key': _key(m.group(4)), 'failed': m.group(2) == '!'})
        checks.reverse()                           # the newest are written last and wanted first
    return {'todo': todo, 'checks': checks[:CAP], 'checks_n': len(checks)}


def glance(project_dir, asks: str = '', doing: str = '') -> dict:
    """One project at a glance, for its row in the menu: {'left': open to-dos, 'kind', 'line'}. The line is the
    first that applies: what it asks the human, what Claude is on there, the top to-do."""
    todo = read(project_dir)['todo']
    if asks or doing:
        kind, line = ('asks', asks) if asks else ('working', doing)
    elif todo:
        kind, line = 'next', todo[0]['text']
        if len(line) < 15 and todo[0].get('more'):     # "Keep" says nothing alone
            line += ': ' + todo[0]['more']
    else:
        kind, line = '', ''
    line = ' '.join(line.split())
    return {'left': len(todo), 'kind': kind, 'line': line if len(line) <= 120 else line[:119].rstrip() + '…'}


def tick(project_dir, key: str, done: bool) -> bool:
    """Tick or untick one check. False when no single line carries that text any more."""
    p = checks_file(project_dir)
    if not p:
        return False
    with _LOCK:
        lines = p.read_text().split('\n')
        hits = [i for i, l in enumerate(lines) if (m := CHECK.match(l)) and _key(m.group(4)) == key]
        if len(hits) != 1:
            return False
        lines[hits[0]] = CHECK.sub(lambda m: m.group(1) + ('x' if done else ' ') + m.group(3) + m.group(4), lines[hits[0]])
        tmp = p.with_name(p.name + '.tmp')
        tmp.write_text('\n'.join(lines))
        tmp.replace(p)
    return True


def selftest() -> str:
    import tempfile
    d = Path(tempfile.mkdtemp())
    (d / 'context').mkdir()
    assert read(d) == {'todo': [], 'checks': [], 'checks_n': 0}
    (d / 'context' / 'next.md').write_text('# Next\n\nSession 1.\n\n- **[Bug] The name:** what it\n  does wrong\n- **[Tidy]** old files\n\n1. Phone checks: 3 open.\n')
    got = read(d)['todo']
    assert got[0] == {'text': 'The name', 'more': 'what it does wrong', 'group': 'Bug'}, got
    assert [t['group'] for t in got] == ['Bug', 'Tidy', 'Next up'], got
    assert glance(d) == {'left': 3, 'kind': 'next', 'line': 'The name: what it does wrong'}, glance(d)
    assert glance(d, '', 'fix  the\nmic')['line'] == 'fix the mic' and glance(d, 'Allow it?', 'x')['kind'] == 'asks'
    assert glance(d / 'none') == {'left': 0, 'kind': '', 'line': ''} and len(glance(d, 'x' * 500)['line']) == 120
    assert _group('a', '0a. ~~Print log~~ — 5 prints') == 'Print log' and _group('[Options, listed s30] x', '') == 'Options'
    assert _group('[a link](x) y', 'Loose ends') == 'Loose ends'
    assert _rank('**[Chat] A** (s31, P1, run: two devices, blocked by: a laptop): x') == {'p': 1, 'run': 'two devices', 'blocked': 'a laptop'} and _rank('**A** (s1): P2') == {}
    assert _blocked({'text': 'a', 'more': 'Do it. Blocked by: the human.'}) == {'text': 'a', 'more': 'Do it.', 'blocked': 'the human'}
    assert _blocked({'text': 'a', 'more': 'Do it. Blocked by: nothing, yet.'}) == {'text': 'a', 'more': 'Do it.'}
    assert _steps('(s31, v1): tap it → it opens, a → b') == {'do': 'Tap it', 'see': 'It opens, a → b'} and _steps('plain') == {}
    assert [t['text'] for t in got] == ['The name', 'Tidy', 'Phone checks'], got
    for said, want in (('Konputer bug: the mic sticks.', 'the mic sticks.'), ('computer, bug the dial jumps', 'the dial jumps'),
                       ('Konputer. Bug. It froze', 'It froze'), ('log a bug, no sound', 'no sound'), ('Please log a konputer bug: x', 'x'),
                       ("There's a konputer bug, x", 'x'), ('konputer bug', ''), ('Log a bug.', ''), ('Konputer bug report button is gone', 'report button is gone'),
                       ('fix the konputer bug', None), ('show me the konputer bugs', None), ('konputer bugs are annoying', None),
                       ('Build the Konputer bug verb', None), ('konputer bug fixes first', None), ('I fixed a bug', None), ('catalog a bug x', None)):
        assert bug_words(said) == want, (said, bug_words(said))
    bug_add(d, 'The mic sticks. It stays red.', 'book-shelf', 'v417', 0)
    bug_add(d, 'no: sound · here', '3dp', 'v417', 0)
    b = d / 'context' / 'bugs.md'
    assert b.read_text().startswith(BUG_HEAD) and b.read_text().count('- [ ] ') == 2
    got_b = read(d)['todo'][-2:]
    assert [(x['text'], x['group']) for x in got_b] == [('no: sound · here', 'Bugs'), ('The mic sticks', 'Bugs')], got_b
    assert got_b[1]['more'].startswith('It stays red. Said in book-shelf, '), got_b
    b.write_text(b.read_text().replace('- [ ]', '- [x]'))
    assert not bugs(d)
    f = d / 'context' / 'to-check.md'
    body = '- [ ] **One** (s1): do\n      this\n- [x] **Two**\n- [ ] TO DO a request\n- [!] **Three** broke\n- [ ] same\n- [ ] same\n'
    f.write_text(body)
    got = read(d)['checks']
    assert [(c['text'], c['failed']) for c in got] == [('same', False), ('same', False), ('Three', True), ('One', False)], got
    one = got[-1]
    assert one['more'] == '(s1): do this', one
    assert tick(d, one['key'], True) and f.read_text() == body.replace('- [ ] **One**', '- [x] **One**')
    assert tick(d, one['key'], False) and f.read_text() == body
    assert not tick(d, got[0]['key'], True) and not tick(d, 'nope', True) and f.read_text() == body   # two alike, or gone: untouched
    (d / '.konputer').mkdir()
    (d / '.konputer' / 'widgets.json').write_text('[{"id":"c","part":"checklist","file":"../../etc/passwd"}]')
    assert checks_file(d) == f.resolve()           # outside the project: ignored
    return 'lists ok'


if __name__ == '__main__':
    import sys
    print(json.dumps(read(sys.argv[2]), indent=1) if len(sys.argv) > 2 else selftest())
