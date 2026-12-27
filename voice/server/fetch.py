"""Line fetching: the few lines of the project's records that bear on a question, so the local
model can answer about the project without reading whole files (this CPU reads about 30 tokens a
second). No model here: word overlap, rare words counting most. A weak match returns '', and the
question goes to Claude.
"""
import math
import re
from pathlib import Path

FILES = ('context/state.md', 'context/next.md', 'context/decisions.md', 'context/failures.md',
         'context/to-check.md', 'notes/*.md')
LIVE = ('state.md', 'next.md')          # what is true now outranks old records
BUDGET = 900                            # characters handed to the model, about 8 s of reading
CHUNK = 420

_STOP = set('''a an the and or but if of to in on at for with from by is are was were be been being do does did
have has had can could will would should may might it its this that these those there here we us our you your
i me my they them their he she what which who whom whose why when where how many much any some about into out
up down over under again so than then too very just also not no yes one ones thing things get got go going
project now currently today right still going konputer computer please tell know'''.split())

_ASK = re.compile(r"^(?:(?:so|and|ok|okay|hey|well|now|computer|konputer)[,\s]+)*"
                  r"(?:what|which|why|when|who|where|how|did|do|does|is|are|was|were|have|has)\b", re.I)
_NOT_ASK = re.compile(r"\b(?:can|could|would|will) (?:you|we)\b|\bplease\b|\blet'?s\b|\bwe (?:need|should|want)\b|"
                      r"\bi (?:want|need|would like)\b", re.I)


def is_question(text: str) -> bool:
    """A question and nothing else: no request riding along."""
    t = ' '.join((text or '').replace('’', "'").split())
    return bool(t) and len(t.split()) <= 24 and bool(_ASK.match(t)) and not _NOT_ASK.search(t)


def _stem(w: str) -> str:
    for end in ('ing', 'ed', 'es', 's'):
        if w.endswith(end) and len(w) - len(end) >= 3:
            w = w[:-len(end)]
            break
    return w[:5]                      # "bench" and "benchmark" are one word here


def words(text: str) -> set:
    return {_stem(w) for w in re.findall(r'[a-z0-9]+', text.lower().replace("'s", ''))
            if len(w) > 1 and w not in _STOP}


def chunks(text: str) -> list:
    """-> [(heading, block)]: each bullet or paragraph with the heading it sits under."""
    out, head, cur = [], '', []

    def close():
        if cur:
            out.append((head, ' '.join(x.strip() for x in cur)[:CHUNK]))
            cur.clear()

    for line in text.splitlines():
        if line.startswith('#'):
            close()
            head = line.lstrip('# ').strip()
        elif not line.strip():
            close()
        else:
            if re.match(r'\s{0,1}(?:[-*]|\d+\.)\s', line):
                close()
            cur.append(line)
    close()
    return out


def lines_for(question: str, project_dir) -> str:
    """The best-matching lines, labelled by file, within BUDGET; '' when nothing matches well."""
    q = words(question)
    if not q:
        return ''
    root, found = Path(project_dir), []
    for pat in FILES:
        for f in sorted(root.glob(pat)):
            if f.name.startswith('dictation-'):
                continue
            try:
                text = f.read_text(errors='replace')
            except OSError:
                continue
            for head, block in chunks(text):
                found.append((f.name, head, block, words(head + ' ' + block)))
    if not found:
        return ''
    n = len(found)
    idf = {w: math.log((n + 1) / (1 + sum(w in c[3] for c in found))) for w in q}
    total = sum(idf.values()) or 1.0
    scored = []
    for name, head, block, ws in found:
        hit = q & ws
        share = sum(idf[w] for w in hit) / total
        # half of what was asked, by weight, in one place; a one-word question needs that word
        if share < 0.5 or (len(hit) < 2 and len(q) > 1 and share < 0.65):
            continue
        scored.append((share * (1.2 if name in LIVE else 1.0), name, head, block))
    scored.sort(key=lambda s: -s[0])
    out, used = [], 0
    for score, name, head, block in scored:
        if score < scored[0][0] * 0.75:
            break
        line = f'[{name}{", " + head if head else ""}] {block}'
        if out and used + len(line) > BUDGET:
            break
        out.append(line[:BUDGET])
        used += len(line)
    return '\n'.join(out)


def selftest():
    import tempfile
    d = Path(tempfile.mkdtemp())
    (d / 'context').mkdir()
    (d / 'context' / 'state.md').write_text(
        '# State\n## Broken\n- The clerk benchmark scored 39 of 52.\n- The boot sound is unheard.\n'
        '## Adopted\n- Tap to read works again.\n')
    assert '39 of 52' in lines_for('how did the clerk benchmark score?', d)
    assert 'boot sound' in lines_for('is the boot sound heard', d)
    assert lines_for('what is the capital of France', d) == ''
    assert is_question('Why is the boot sound unheard?') and is_question("so what's broken")
    assert not is_question('what about you fix the boot sound please')
    assert not is_question('Add a clock.') and not is_question('can you check the clerk')
    print('fetch: finds lines and stays quiet ok')


if __name__ == '__main__':
    import sys
    import paths
    if '--selftest' in sys.argv:
        selftest()
    else:
        print(lines_for(' '.join(sys.argv[1:]), paths.REPO) or '(nothing: Claude)')
