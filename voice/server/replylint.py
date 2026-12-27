"""Reply check: every answer the phone gets is read the way the phone will draw and say it.

Finds what the human would otherwise find by ear: a list squashed into one line, a line with no
pause, too many sentences, a list over five, dashes and semicolons. Fixed answers are repaired
before they are sent (listify); everything else is logged, one line per flagged reply, and the
session opener reports the recent ones (context/ritual.md).

Log: ~/.local/state/comms/replylint.jsonl. CLI: replylint.py [--recent N] | --selftest
"""
import json
import re
import sys
import time
from pathlib import Path

import paths

LOG = paths.STATE / 'replylint.jsonl'
_DRAWN = re.compile(r'^\s*(?:(?:[-*•]|\d{1,3}[.)])\s+)?(?:\[\[(?:px|edge|box|pick)\]\]|```)')
_ITEM = re.compile(r'^\s*(?:[-*•]|\d{1,3}[.)])\s+')
_SENT = re.compile(r'[.!?](?=\s|$)')
_MARK = re.compile(r'\[\[[^\]]*\]\]')


def _runon(line: str) -> bool:
    """A paragraph line that is really a list: 'Head: a, b, c' or four short comma chunks."""
    body = line.split(':', 1)[1] if ':' in line[:90] else line
    parts = [p.strip(' .') for p in re.split(r',\s+|;\s+', body) if p.strip(' .')]
    short = [p for p in parts if len(p.split()) <= 6]
    return (len(parts) >= 4 and len(short) == len(parts) and ':' in line[:90]) or (len(parts) >= 5 and len(short) >= len(parts) - 1)


def lint(md: str) -> list:
    """-> the problems a phone reply has, [] when it reads and sounds right."""
    flags, items, sents, code = [], 0, 0, False
    for raw in (md or '').splitlines():
        if raw.strip().startswith('```'):
            code = not code
            continue
        if code or not raw.strip() or _DRAWN.match(raw):
            continue
        line = _MARK.sub('', raw).strip()
        if _ITEM.match(line):
            items += 1
            continue
        if items > 5:
            flags.append(f'list of {items}, over five')
        items = 0
        sents += max(1, len(_SENT.findall(line)))
        if _runon(line):
            flags.append('a list squashed into one line')
        if len(line) > 180 and not _SENT.search(line[:180]):
            flags.append('a long stretch with no pause')
    if items > 5:
        flags.append(f'list of {items}, over five')
    if sents > 8:                                  # three for a simple answer, layers for a complex one
        flags.append(f'{sents} sentences, over eight')
    text = _MARK.sub('', md or '')
    if '—' in text or ' – ' in text:
        flags.append('a dash')
    if re.search(r'\w;\s', re.sub(r'```.*?```', '', text, flags=re.S)):
        flags.append('a semicolon')
    return list(dict.fromkeys(flags))


def listify(text: str) -> str:
    """A one-line fixed answer that is really a list becomes a heading and a list."""
    if '\n' in text or not _runon(text) or ':' not in text[:90]:
        return text
    head, body = text.split(':', 1)
    parts = [p.strip(' .') for p in re.split(r',\s+|;\s+', body) if p.strip(' .')]
    shown = parts[:4] if len(parts) > 5 else parts
    out = re.sub(r'\s*\([^)]*\)', '', head).strip() + '.\n' + '\n'.join('- ' + p[0].upper() + p[1:] for p in shown)
    return out + (f'\n- and {len(parts) - 4} more' if len(parts) > 5 else '')


def record(kind: str, md: str, said: str = '') -> list:
    """Check one finished reply; log it when flagged. Never raises."""
    try:
        flags = lint(md)
        if flags:
            LOG.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG, 'a') as f:
                f.write(json.dumps({'t': time.strftime('%Y-%m-%d %H:%M'), 'kind': kind, 'flags': flags,
                                    'said': (said or '')[:80], 'reply': (md or '')[:240]}) + '\n')
        return flags
    except Exception:
        return []


def recent(n: int = 10) -> list:
    try:
        return [json.loads(l) for l in LOG.read_text().splitlines()[-n:]]
    except (OSError, ValueError):
        return []


def _selftest():
    assert lint('Next: Phone check, newest first (19 lines): STOP on a desk turn, self-update, scroll-back, tutorial.') \
        == ['a list squashed into one line']
    assert lint('Next: Phone check.\n- STOP on a desk turn\n- Self-update') == []
    assert lint('Seven.') == []
    assert 'list of 6, over five' in lint('\n'.join(f'- item {i}' for i in range(6)))
    assert lint('One. ' * 9) == ['9 sentences, over eight'] and lint('One. ' * 8) == []
    assert lint('It works — mostly.') == ['a dash'] and lint('It works; mostly.') == ['a semicolon']
    assert lint('[[px]]#.#\n[[px]].#.\n[[pick]] Yes\n[[pick]] No') == []
    assert lint('```\na; b; c, d, e, f, g\n```') == []
    assert lint('I went to the shop, bought bread, and came home happy after a long day out.') == []
    assert listify('Next: a b, c d, e f, g') == 'Next.\n- A b\n- C d\n- E f\n- G'
    assert lint('Понимаю и по-русски: похоже, это «Пацаны рано взрослеют» Алексея Гуфовского, есть и версия Златы.') == []
    assert lint('Pick one.\n- [[pick]] A\n- [[pick]] B\n- [[pick]] C\n- [[pick]] D\n- [[pick]] E\n- [[pick]] F') == []
    assert listify('Seven.') == 'Seven.' and listify('Hi: there.') == 'Hi: there.'
    print('replylint selftest OK')


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        _selftest()
    else:
        n = int(sys.argv[sys.argv.index('--recent') + 1]) if '--recent' in sys.argv else 10
        rows = recent(n)
        print('\n'.join(f"{r['t']} {r['kind']}: {', '.join(r['flags'])} · {r['said']!r}" for r in rows) or 'no flagged replies')
