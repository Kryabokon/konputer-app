"""Who konputer is, for the model: the character page, each dial's rule and examples at its level, and what
the human said about how they like it (notes/personality-plan.md, step 1). Files in voice/persona/ carry the words;
this only puts them together. Any problem gives '' and the caller keeps its old one-line guidance.

Below that, the server's side of the engine in voice/persona/engine: what goes in before a reply and after it, reactions
to a joke, and moments worth recalling. The state folder is always the caller's to name.
"""
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import paths

ROOT = paths.PERSONA
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))                # the engine is a package of its own: it knows nothing of the server

MEMORY_LINES = 20
LEAN_LINES = 5                                # what was learned in one project (persona-dream.py keeps the same limit)
# the human, 2026-12-26: a line attached at the end does not count as funny
JOKE_OK = 'Wit lives inside the answer, in how it is said. Never attach a joke as a last line.'
NO_SWEARING = 'No swearing at all, whatever Casual shows.'      # the human's word, stronger than a dial


def levels(values: dict, root: Path = ROOT) -> dict:
    """{dial: Level} for every dial that has a trait file. Raises on a missing or bad file."""
    from engine import traits
    from engine.config import DIALS
    return {k: traits.load(Path(root) / 'traits', k).at(v) for k, v in values.items() if k in DIALS}


def _rule(text: str, no_swearing: bool) -> str:
    """A dial's rule, without the sentences on how to swear while swearing is off: the two would argue."""
    return ' '.join(s for s in re.split(r'(?<=\.) ', text) if not re.search(r'\bswear\b', s)) if no_swearing else text


def rules(values: dict, no_swearing: bool = True, root: Path = ROOT) -> str:
    """The short form, one clause per dial: 'Humor 85%: ...'."""
    try:
        got = levels(values, root)
        parts = [f'{k.capitalize()} {v}%: {_rule(got[k].rule, no_swearing)}' for k, v in values.items()]
    except Exception:
        return ''
    if values.get('humor', 0) >= 34:
        parts.append(JOKE_OK)
    if no_swearing:
        parts.append(NO_SWEARING)
    return ' '.join(p if p.endswith('.') else p + '.' for p in parts)


def _lines(file, most: int) -> list:
    """The list lines of a private file, [] when it is missing or cannot be read."""
    try:
        return [x for x in Path(file).read_text(encoding='utf-8').splitlines() if x.startswith(('- ', '  '))][:most]
    except (OSError, TypeError, ValueError):
        return []


def lean_file(folder: Path, project: str) -> Path:
    """The name persona-dream.py writes a project's lean under."""
    return Path(folder) / (re.sub(r'[^\w.-]', '-', project).lstrip('.') + '.md')


def page(values: dict, no_swearing: bool = True, memory: Path = None, lean: Path = None, root: Path = ROOT) -> str:
    """The long form: character, every dial with its examples, the human's own notes, then this project's."""
    try:
        from engine import meter
        got = levels(values, root)
        body = (Path(root) / 'character.md').read_text(encoding='utf-8')
        body = '\n\n'.join(b for b in body.split('\n\n') if not b.startswith('Draft '))      # the note to the human
        out = [body.strip(), '# How to speak right now, within the spoken rules']
        for k, v in values.items():
            shown = [(h, r) for h, r in got[k].examples           # an example that swears teaches it, whatever the rule says
                     if not (no_swearing and meter.measure(r)[0]['swears'])]
            out.append(f'## {k.capitalize()} {v}%\n' + _rule(got[k].rule, no_swearing) + ''.join(f'\n> Human: {h}\n> konputer: {r}' for h, r in shown))
        if values.get('humor', 0) >= 34:
            out.append(JOKE_OK)
        if no_swearing:
            out.append(NO_SWEARING)
    except Exception:
        return ''
    for head, kept in (('# How this human likes it', _lines(memory, MEMORY_LINES)),
                       ('# Learned in this project, stronger than the notes above', _lines(lean, LEAN_LINES))):
        if kept:
            out.append(head + '\n\n' + '\n'.join(kept))
    return '\n\n'.join(out) + '\n'


# ---- before and after a reply --------------------------------------------------------------
_SHORT = 'Keep it short.'                     # the engine's words for a late hour, on every reply
_LATE_EVERY = timedelta(hours=1)              # so the server sends them once an hour, in each project: each has its own Claude


def _config(state: Path):
    from engine import Config
    state = Path(state)
    return Config(traits_dir=ROOT / 'traits', readings_file=state / 'persona-readings.json',
                  reactions_file=state / 'persona-reactions.json', moments_file=state / 'persona-moments.md')


def _late_due(state: Path, project: str, now: datetime) -> bool:
    """True once an hour per project, and remembers it. On disk: a restart at night must not say it again."""
    f = Path(state) / 'persona-late.json'
    try:
        told = dict(json.loads(f.read_text(encoding='utf-8')))
        if timedelta(0) <= now - datetime.fromisoformat(told[project]) < _LATE_EVERY:
            return False
    except KeyError:
        pass                                  # another project's night so far
    except (OSError, ValueError, TypeError):
        told = {}
    told[project] = now.isoformat()
    tmp = f.with_suffix('.tmp')
    tmp.write_text(json.dumps(told), encoding='utf-8')
    tmp.replace(f)
    return True


def direct(state: Path, project: str, dials: dict, text: str, earlier: list, now: datetime, no_swearing: bool) -> dict:
    """The engine's word before a reply: its directions, plus what `measured` needs back. Never writes a dial."""
    from engine import direct as ask
    out = ask({'project': project, 'dials': dials, 'text': text, 'earlier': earlier, 'now': now.isoformat(),
               'no_swearing': no_swearing}, _config(state))
    lines = out['directions']
    if 'late' in out['situation'] and 'annoyed' not in out['situation'] and not _late_due(state, project, now):
        lines = [x.replace(_SHORT, '').strip() for x in lines]
    # these ride in a bracketed tail the screen hides: a bracket in a hand-edited moment would end it early
    out['directions'] = [x for x in (' '.join(re.sub(r'[()\[\]]', ' ', x).split()) for x in lines) if x]
    return out


def measured(state: Path, project: str, before: dict, reply: str, now: datetime) -> dict:
    """After a reply: the meter's reading, kept for the next one."""
    from engine import measure
    return measure({'project': project, 'reply': re.sub(r'\[\[[^\]]*\]\]', ' ', reply), 'offered': before.get('offered', []),
                    'moment': before.get('moment', ''), 'now': now.isoformat()}, _config(state))


# ---- what the human says about a joke ------------------------------------------------------
def heard(text: str):
    """True for "that was funny", False for "not funny", None for anything more."""
    from engine import reactions
    return reactions.heard(text)


def react(state: Path, liked: bool, reply: str, humor: int, now: datetime) -> list:
    """Keep a reaction with the start of the reply it answers. Returns the engine's problems."""
    from engine import reactions
    # A guess: nothing here can tell what kind of joke it was. The High rule asks for sarcasm, the Middle one for a dry
    # understatement, so the dial at the time of the reply decides.
    kind = 'sarcasm' if humor >= 67 else 'understatement'
    return reactions.record(kind, reply, liked, now, _config(state).reactions_file)[1]


# ---- moments worth recalling ---------------------------------------------------------------
_ASK_MOMENT = re.compile(r"(?:(?:hey |ok |okay )?(?:konputer|computer) )?(?:please )?(remember|keep|save|forget|drop|delete) "
                         r'(?:this|that|the last) moment(?: please)?')
# The engine leaves this to its host: a joke must never come back to one of these. Bad news it spots itself.
_NOT_FOR_JOKES = re.compile(
    r'\b(?:doctors?|hospital|clinic|sick|ill|illness|cancer|surgery|diagnos\w+|medic\w+|therap\w+|depress\w+|pregnan\w+|dead|died|dying|death|'
    r'funeral|divorce\w*|salary|wages?|debts?|loans?|mortgage|rent|bank|tax(?:es)?|money|resume|cv|interviews?|job|recruiters?|'
    r'rejected|fired|laid off)\b', re.I)


def moment_verb(text: str) -> str:
    """'remember' or 'forget' when the whole message asks for that, else ''."""
    m = _ASK_MOMENT.fullmatch(' '.join(re.sub(r'[^\w\s]', ' ', (text or '').lower()).split()))
    return '' if not m else 'remember' if m.group(1) in ('remember', 'keep', 'save') else 'forget'


def moment_line(said: str, reply: str) -> str:
    """One exchange in twelve words at most, cut by code: the ask, then how the answer began. No address and nothing as
    long as a key gets in."""
    def words(t):
        t = re.sub(r'\[\[[^\]]*\]\]', ' ', t)
        return [w for w in re.sub(r"[^\w\s'\u2019.,!?/@:-]", ' ', t).split() if len(w) <= 24 and not re.search(r'[/@:]\w', w)]
    ask = ' '.join(words(said)[:5]).rstrip(' .,!?:-')
    first = re.split(r'(?<=[.!?])\s', reply.strip(), maxsplit=1)[0]
    answer = ' '.join(words(first)[:12 - len(ask.split())]).rstrip(' .,!?:-')
    return f'{ask}: {answer}' if ask and answer else ''


def remember(state: Path, project: str, said: str, reply: str, now: datetime) -> str:
    """Save the last exchange as a moment. Returns what to say."""
    from engine import moments, situation
    line = moment_line(said, reply)
    if not line:
        return 'There is no exchange to remember yet.'
    both = f'{said}\n{reply}'
    if _NOT_FOR_JOKES.search(both) or 'humor' in situation.detect(both).shift():
        return "I'd leave that one out. It isn't something to joke about later."
    gone = moments.add(project, line, now, _config(state).moments_file)
    return f'Kept: {line}.' + (f' The oldest made room: {gone[0]}.' if gone else '')


def forget(state: Path, project: str) -> str:
    """Drop this project's newest moment."""
    from engine import files, moments
    file = _config(state).moments_file
    with files.locked(file):
        rows = moments.load(file)
        last = next((r for r in rows if r.project == project), None)       # `add` puts the newest first
        if last is None:
            return 'No moment is kept here.'
        files.write(file, moments.HEADER + ''.join(f'{r}\n' for r in rows if r is not last))
    return f'Forgotten: {last.line}.'


def selftest():
    import tempfile
    v = {'humor': 85, 'directness': 40, 'casual': 90}
    short, full = rules(v), page(v)
    assert 'Humor 85%: Be dry' in short and JOKE_OK in short and 'Casual 90%: ' in short and short.endswith(NO_SWEARING)
    assert not set('()') & set(short), 'a bracket would break the tail on the screen'
    assert '# konputer' in full and '> konputer:' in full and 'Draft ' not in full and '## Directness 40%' in full
    assert JOKE_OK not in rules({'humor': 10}) and rules({'humor': 10}) != rules({'humor': 50})
    assert 'damn' not in full and NO_SWEARING in full, 'no swearing: not in an example either'
    assert 'mild swear' not in short + full and 'half sentences are fine' in short, 'Casual must not argue with the switch'
    assert 'mild swear' in rules(v, False) and 'mild swear' in page(v, False)
    assert 'damn' in page(v, False) and NO_SWEARING not in page(v, False) + rules(v, False)
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        assert rules(v, root=d) == '' and page(v, root=d) == ''              # no files: the old wording
        m = d / 'm.md'; m.write_text('# t\n\n' + '- a line\n' * 30)
        lean = lean_file(d / 'lean', 'my demo'); lean.parent.mkdir()
        assert lean.name == 'my-demo.md' and page(v, memory=m, lean=lean).count('- a line') == MEMORY_LINES
        lean.write_text('# t\n\n' + '- learned here\n' * 9)
        both = page(v, memory=m, lean=lean)
        assert both.count('- learned here') == LEAN_LINES and both.index('- a line') < both.index('- learned here')
        lean.write_bytes(b'- \xff\xfe broken')
        assert page(v, memory=m, lean=lean) == page(v, memory=m), 'a broken lean is ignored'

        # the director and the meter
        noon, night = datetime(2030, 1, 1, 12), datetime(2030, 1, 1, 2)
        ask = lambda text='name three trees', now=noon, project='demo', dials=v, **k: direct(          # noqa: E731
            d, project, dials, text, k.get('earlier', []), now, k.get('no_swearing', True))
        first = ask()
        assert first['directions'] == [] and not first['problems'], first      # no reading yet: nothing is offered
        assert not measured(d, 'demo', first, 'Oak, elm and birch. [[show:gear]]', noon)['problems']
        got = ask()
        assert 'humor' in got['offered'] and 'inside the answer' in got['directions'][0], got
        measured(d, 'demo', got, 'Oak, elm and a damn birch.', noon)
        assert 'No swear words.' in ask()['directions'], 'a slip is answered while swearing is off'
        assert 'No swear words.' not in ask(no_swearing=False)['directions']
        assert 'No jokes.' in ask('that is not what I asked')['directions'][0]
        assert 'No jokes.' in ask('name three trees please', earlier=['name three trees'])['directions'][0], 'the same ask twice'

        # the late hour: once an hour in each project, a real annoyance still gets it
        assert ask(project='late', now=night)['directions'] == [_SHORT] and ask(project='late', now=night + timedelta(minutes=59))['directions'] == []
        assert ask(now=night, project='other')['directions'] == [_SHORT]
        assert _SHORT in ask('ugh, that is not what I asked', project='late', now=night + timedelta(minutes=5))['directions'][0]
        assert ask('delete all my photos', project='late', now=night + timedelta(minutes=9))['directions'] == ['No jokes. Name the risk first, plainly.']
        assert ask(project='late', now=night + timedelta(minutes=61))['directions'] == [_SHORT]
        (d / 'persona-late.json').write_text('[')
        assert ask(project='late', now=night)['directions'] == [_SHORT]

        # reactions: the dial at the time picks the kind
        assert heard('That was funny!') is True and heard('not funny') is False and heard('is it funny?') is None
        react(d, True, 'A dry reply. ' * 40, 67, noon); react(d, False, 'Another.', 66, noon)
        rows = json.loads((d / 'persona-reactions.json').read_text())
        assert [(r['kind'], r['liked']) for r in rows] == [('sarcasm', True), ('understatement', False)] and len(rows[0]['joke']) <= 200

        # moments: made by code, kept short, no bad news, forgotten again
        assert moment_verb('Remember that moment.') == 'remember' and moment_verb('Konputer, forget that moment') == 'forget'
        assert not moment_verb('remember that moment when the clock broke') and not moment_verb('remember the milk')
        line = moment_line('Why did the clock | run (backwards) for a day, at https://x.example/y?', 'It missed yesterday. Fixed now.')
        assert line == 'Why did the clock run: It missed yesterday', line
        assert len(moment_line('word ' * 50, 'word ' * 50).split()) == 12
        assert 'sk-' not in moment_line('use sk-' + 'a1' * 20 + ' now', 'Fine.') and not moment_line('', 'Hi.')
        assert remember(d, 'demo', 'why did the clock run backwards', 'It missed yesterday.', noon).startswith('Kept: ')
        measured(d, 'demo', {}, 'Fine.', noon)                       # a plain reply between two jokes
        got = ask('is the clock right now', dials={**v, 'humor': 90})
        assert got.get('moment') == 'why did the clock run: It missed yesterday' and got['moment'] in got['directions'][0], got
        measured(d, 'demo', got, 'It is.', noon)
        assert 'used 1' in (d / 'persona-moments.md').read_text() and 'moment' not in ask('is the clock right now')
        for said, reply in (('I got the results from the doctor', 'I see.'), ('my backup is gone', 'I looked.')):
            assert 'leave that one out' in remember(d, 'demo', said, reply, noon), said
        assert forget(d, 'other').startswith('No moment') and forget(d, 'demo').startswith('Forgotten: why did the clock')
        assert forget(d, 'demo').startswith('No moment')
        (d / 'persona-moments.md').write_text('- 2030-01-01 | demo | a (round) clock | used 0 | last never\n')
        (d / 'persona-readings.json').unlink(); measured(d, 'demo', {}, 'Yes.', noon)
        assert 'a round clock' in ask('is the clock right')['directions'][0], 'no bracket reaches the tail'

        # a broken file: no direction, the reason named, never an error
        (d / 'persona-readings.json').write_text('{')
        broken = ask()
        assert broken['directions'] == [] and broken['problems'], broken
    print('persona: character, dials, engine and fallback ok')


if __name__ == '__main__':
    selftest()
