"""The word list behind the app's own keyboard. The phone keeps it and does the thinking itself
(voice/app/words.js), so typing needs no network; this only counts words. No model.
"""
import hashlib
import json
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import paths

DICT = paths.DICT
# everyday words, most used first: the project's text alone is too small to rank them
COMMON = ('the be to of and a in that have i it for not on with he as you do at this but his by from they we say her she or '
          'an will my one all would there their what so up out if about who get which go me when make can like time no just '
          'him know take people into year your good some could them see other than then now look only come its over think also '
          'back after use two how our work first well way even new want because any these give day most us is are was send '
          'message create list correct write read show open close delete add change keep button keyboard box chat app wait '
          'phone voice type word more less please thanks right left here where why again still need should before').split()
_FIXED = {'i': 'I', 'im': "I'm", 'ive': "I've", 'dont': "don't", 'doesnt': "doesn't", 'didnt': "didn't", 'isnt': "isn't",
          'wasnt': "wasn't", 'thats': "that's", 'whats': "what's", 'youre': "you're", 'theyre': "they're", 'couldnt': "couldn't",
          'shouldnt': "shouldn't", 'wouldnt': "wouldn't", 'havent': "haven't", 'arent': "aren't", 'teh': 'the', 'adn': 'and'}
_cache = {}
_next = {}
_packed = {}


def words(project: str):
    """(every known word, how often each is wanted): the dictionary, common words, project text."""
    if project not in _cache:
        try:
            known = {x for x in DICT.read_text(errors='replace').split() if x.islower()}
        except OSError:
            known = set()
        used = Counter()
        for f in [*Path(project).glob('*.md'), *Path(project).glob('notes/*.md'), *Path(project).glob('context/*.md')]:
            used.update(re.findall(r'[a-z]{2,}', f.read_text(errors='replace').lower()))
        freq = Counter({w: used[w] for w in used if w in known})
        for rank, w in enumerate(COMMON):
            freq[w] += 2000 - rank * 5
        own = {w for w, n in used.items() if n >= 3}          # the project's names are words too
        _cache[project] = (known | own | set(COMMON), freq)
    return _cache[project]


# what to offer when the project's own text says nothing about the last word, and at the start of a sentence
_AFTER = {'': ('I', 'can', 'the'), 'i': ('want', 'think', 'like'), 'can': ('you', 'we', 'I'), 'you': ('can', 'are', 'have'),
          'the': ('app', 'same', 'first'), 'to': ('the', 'be', 'make'), 'want': ('to', 'the', 'it'), 'lets': ('add', 'make', 'try')}


def _follow(project: str):
    """(known words in order, word -> what follows it, how often each is used), from the project's own notes."""
    if project not in _next:
        known, freq = words(project)
        after, used = {}, Counter(freq)
        for f in [*Path(project).glob('*.md'), *Path(project).glob('notes/*.md'), *Path(project).glob('context/*.md')]:
            for line in re.split(r'[.!?:;|`*()\n]', f.read_text(errors='replace').lower()):
                ws = re.findall(r"[a-z']+", line)
                used.update(w for w in ws if w in known and w not in freq)      # the project's own names
                for a, b in zip(ws, ws[1:]):
                    if b in known and (len(b) > 1 or b in 'ai'):
                        after.setdefault(a, Counter())[b] += 1
        _next[project] = (sorted(known), after, used)
    return _next[project]


def pack(project: str, have: str = '') -> dict:
    """Everything words.js needs, or only {'v'} when the phone already holds this very list."""
    if project not in _packed:
        order, after, used = _follow(project)
        out = {'words': [w for w in order if used[w] or "'" not in w], 'n': {w: c for w, c in used.items() if c},
               'next': {a: c.most_common(12) for a, c in after.items()}, 'fixed': _FIXED, 'after': _AFTER}
        out['v'] = hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()[:12]
        _packed[project] = out
    got = _packed[project]
    return {'v': got['v']} if have == got['v'] else got


def selftest():
    node = paths.NODE
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / 'CLAUDE.md').write_text('konputer konputer konputer')
        got = pack(d)
        assert got['words'] == sorted(got['words']) and 'konputer' in got['words'] and got['n']['message'] > 0
        assert pack(d, got['v']) == {'v': got['v']} and pack(d, 'old') is got
        if DICT.exists() and node.exists():
            r = subprocess.run([str(node), str(paths.APP / 'words.js')],
                               input=json.dumps(got), capture_output=True, text=True, timeout=30)
            assert r.returncode == 0, r.stdout + r.stderr
    print('spell: the list packs, and the phone fixes and suggests with it ok')


if __name__ == '__main__':
    selftest()
