"""The fast-path table: a few exact phrases answered with no model call.

Reuses what already exists (tools/fleet/muster.sh, the context files); adds no logic of its own.
Returns None when the transcript is not a verb -> caller falls through to the session.
"""
import re
import subprocess
from pathlib import Path

_FILLER = re.compile(r'^((?:hey |ok )?(?:computer|konputer))[,.!?\s]+', re.I)
_PUNCT = re.compile(r'[^\w\s]')


def _norm(t: str) -> str:
    t = _FILLER.sub('', (t or '').strip())
    return _PUNCT.sub('', t).lower().strip()


def _projects(conf_path: Path):
    out = {}
    if conf_path.is_file():
        for line in conf_path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith('#'):
                parts = line.split()
                if len(parts) >= 2:
                    out[parts[0]] = parts[1]
    return out


def _muster(project_dir: Path) -> str:
    p = subprocess.run(['bash', str(project_dir / 'tools' / 'fleet' / 'muster.sh')],
                       capture_output=True, text=True, timeout=30)
    lines = [l.rstrip() for l in p.stdout.splitlines() if l.strip()]
    # speak the summary footer, not the table
    tail = [l for l in lines if re.match(r'^\s*(\d+ registered|stalest|most blocked|record lag|faults)', l)]
    if not tail:  # fall back to the last few lines
        tail = lines[-3:]
    return '. '.join(re.sub(r'\s+', ' ', l).strip(' ·') for l in tail) + '.'


def _next_lead(project_dir: Path) -> str:
    """The first item of the current working, in plain words; else its first paragraph."""
    f = project_dir / 'context' / 'next.md'
    if not f.is_file():
        return 'There is no next file.'
    text = f.read_text()
    item = re.search(r'^\d+\.\s+(.*(?:\n[ \t]+.*)*)', text, re.M)
    paras = [p.strip() for p in text.split('\n\n') if p.strip() and not p.strip().startswith('#')]
    if not (item or paras):
        return 'The next file is empty.'
    lead = re.sub(r'[*`]', '', re.sub(r'\s+', ' ', item.group(1) if item else paras[0])).strip()
    lead = re.sub(r'^TOP\s*(?:\([^)]*\))?:\s*', 'top priority, ', lead)
    # "Head (note): a, b, c." arrives as a heading and a real list, not one run-on line
    m = re.match(r'^(.{3,80}?):\s+(.+)$', lead)
    parts = [x.strip(' .') for x in re.split(r',\s+|;\s+', m.group(2))] if m else []
    if len(parts) >= 2 and all(len(x) <= 60 for x in parts):
        head = re.sub(r'\s*\([^)]*\)', '', m.group(1)).strip(' ,')
        more = f'\n- and {len(parts) - 4} more' if len(parts) > 5 else ''
        return f'Next: {head}.\n' + '\n'.join('- ' + x[0].upper() + x[1:] for x in parts[:4 if more else 5]) + more
    first = re.match(r'.{20,}?[.!?](?=\s|$)', lead)
    return 'Next: ' + (first.group(0) if first else lead)


# Spoken model names -> the ids `claude --model` takes. Say "use haiku", "switch to opus".
# Aliases where the CLI has them, so "opus" always means the latest Opus.
MODELS = {
    'opus': 'opus',
    'sonnet': 'sonnet',
    'haiku': 'haiku',
    'fable': 'claude-fable-5-2',
    'default': '',
}
_ALIASES = {'high cool': 'haiku', 'haiko': 'haiku', 'hi coo': 'haiku', 'opus five': 'opus',
            'sonnet five': 'sonnet', 'fable': 'fable', 'the default': 'default'}


def model_verb(transcript: str):
    """-> ('set', name) | ('get', None) | None. Persistence is the caller's job."""
    t = _norm(transcript)
    if t in ('which model', 'which model is this', 'what model', 'what model are you',
             'what model is this', 'which model are you'):
        return 'get', None
    m = re.match(r'^(?:use|switch(?: back)? to|change(?: back)? to|go(?: back)? to|model)\s+(?:the\s+)?(.+?)(?:\s+model)?$', t)
    if not m:
        return None
    want = _ALIASES.get(m.group(1).strip(), m.group(1).strip())
    return ('set', want) if want in MODELS else None


# Effort: "effort high", "set effort to low", "max effort", "think harder" / "think less".
EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
_EFFORT_WORDS = {'low': 'low', 'medium': 'medium', 'normal': 'medium', 'high': 'high',
                 'extra high': 'xhigh', 'x high': 'xhigh', 'xhigh': 'xhigh', 'very high': 'xhigh',
                 'max': 'max', 'maximum': 'max', 'default': 'default'}


def effort_verb(transcript: str):
    """-> ('set', level|'default') | ('get', None) | None."""
    t = _norm(transcript)
    if t in ('what effort', 'which effort', 'what effort level', 'what is the effort'):
        return 'get', None
    if t in ('think harder', 'think more', 'more effort'):
        return 'set', 'high'
    if t in ('think less', 'less effort', 'be quick', 'quick answers'):
        return 'set', 'low'
    m = (re.match(r'^(?:set |use |switch to |change )?(?:the )?(?:effort|thinking)(?: level)?(?: to)? (.+)$', t)
         or re.match(r'^(?:use |set |switch to )?(.+?) (?:effort|thinking)$', t))
    if not m:
        return None
    lvl = _EFFORT_WORDS.get(m.group(1).strip())
    return ('set', lvl) if lvl else None


def _squash(s: str) -> str:
    return re.sub(r'[^a-z0-9]', '', s.lower())


def project_verb(transcript: str, projects: dict):
    """-> project name | None. "switch to project greenhouse", "go to print", "open the atlas
    project", "work on sunboat". A bare "switch to X" only counts when X is a project — the
    model verb runs first, so "switch to opus" never lands here."""
    import difflib
    t = _norm(transcript)
    m = re.match(r'^(?:switch|change|go|move|jump)(?: over)? to (?:the )?(?:project )?(.+?)(?: project)?$', t) \
        or re.match(r'^(?:open|work on|engage|use) (?:the )?(?:project )?(.+?)(?: project)?$', t) \
        or re.match(r'^project (.+)$', t)
    if not m or not projects:
        return None
    want = _squash(m.group(1))
    if not want:
        return None
    keys = {_squash(n): n for n in projects}
    for n, path in projects.items():                       # the folder name counts too
        keys.setdefault(_squash(Path(path).name), n)
    if want in keys:
        return keys[want]
    hit = difflib.get_close_matches(want, list(keys), n=1, cutoff=0.75)
    return keys[hit[0]] if hit else None


# Control words: whole-utterance, so "stop the service" still reaches the session.
_STOP = {'stop', 'cancel', 'cancel that', 'stop it', 'never mind', 'nevermind', 'quiet'}
_ASIDE = re.compile(r'^(?:by the way|btw|side question|quick question)[\s,.:;!?-]*', re.I)


def control_verb(transcript: str):
    """-> ('stop', None) | ('btw', rest_of_utterance) | None.

    'btw' keeps the rest verbatim (punctuation intact) — it becomes the prompt.
    """
    t = _norm(transcript)
    if t in _STOP:
        return 'stop', None
    raw = _FILLER.sub('', (transcript or '').strip())
    m = _ASIDE.match(raw)
    if m and raw[m.end():].strip():
        return 'btw', raw[m.end():].strip()
    return None


def try_verb(transcript: str, project_dir: Path, tmux_conf: Path):
    """-> (verb_name, answer_text) or None."""
    t = _norm(transcript)
    if t in ('report', 'status report', 'give me a report', 'the board'):
        return 'report', _muster(project_dir)
    if t in ('status', 'where are we') or re.match(
            r'^(?:so |and )?(?:(?:whats|what is) (?:the |our )?next(?: objective| step| task| thing)?'
            r'|(?:the )?next (?:objective|step|task))$', t):
        return 'status', _next_lead(project_dir)
    m = re.match(r'^engage (\w+)$', t)
    if m:
        name = m.group(1)
        projects = _projects(tmux_conf)
        if name in projects:
            return 'engage', (f'{name} is registered at {Path(projects[name]).name}. '
                              f'At a keyboard, attach with tmux attach dash t {name}.')
        known = ', '.join(sorted(projects)) or 'none registered'
        return 'engage', f'No project called {name}. Registered: {known}.'
    return None


if __name__ == '__main__':
    import sys
    import paths
    pd, tc = paths.HOME_PROJECT, paths.PROJECTS
    if '--selftest' in sys.argv:
        assert try_verb('Computer, report!', pd, tc)[0] == 'report'
        assert try_verb("what's next", pd, tc)[0] == 'status'
        import tempfile
        _d = Path(tempfile.mkdtemp()); (_d / 'context').mkdir()
        (_d / 'context' / 'next.md').write_text('# Next\n\n0. **Phone check**, newest first (19 lines): STOP on a desk turn, '
                                                 'self-update, scroll-back and search, tutorial, dictation log, Show switches.\n')
        _n = _next_lead(_d)
        assert _n.startswith('Next: Phone check, newest first.\n- STOP on a desk turn\n') and _n.endswith('- and 2 more'), _n
        (_d / 'context' / 'next.md').write_text('1. Fix the clock on the top bar. Then more.\n')
        assert _next_lead(_d) == 'Next: Fix the clock on the top bar.'
        assert try_verb('engage greenhouse', pd, tc)[0] == 'engage'
        assert try_verb('engage atlantis', pd, tc)[1].startswith('No project')
        assert try_verb('what is still not pushed', pd, tc) is None
        assert model_verb('use haiku') == ('set', 'haiku')
        assert model_verb('Switch back to Haiku') == ('set', 'haiku')
        assert model_verb('switch back to high cool') == ('set', 'haiku')
        P = {'greenhouse': '/h/greenhouse-net', 'print': '/h/PrintShop', 'atlas': '/h/atlas', 'sunboat': '/h/sunboat'}
        assert project_verb('switch to project greenhouse', P) == 'greenhouse'
        assert project_verb('Computer, go to the atlas project.', P) == 'atlas'
        assert project_verb('switch to print shop', P) == 'print'
        assert project_verb('work on sun boat', P) == 'sunboat'
        assert project_verb('switch to opus', P) is None
        assert project_verb('what is still not pushed', P) is None
        assert effort_verb('effort high') == ('set', 'high')
        assert effort_verb('set effort to extra high') == ('set', 'xhigh')
        assert effort_verb('max effort') == ('set', 'max')
        assert effort_verb('think harder') == ('set', 'high')
        assert effort_verb('what effort') == ('get', None)
        assert effort_verb('high five') is None
        assert model_verb('Computer, switch to the opus model.') == ('set', 'opus')
        assert model_verb('which model is this') == ('get', None)
        assert model_verb('use the default') == ('set', 'default')
        assert model_verb('switch to tmux') is None
        assert model_verb('what is still not pushed') is None
        assert control_verb('stop') == ('stop', None)
        assert control_verb('Computer, cancel that.') == ('stop', None)
        assert control_verb('never mind') == ('stop', None)
        assert control_verb('Quiet!') == ('stop', None)
        assert control_verb('stop the comms service') is None
        assert control_verb('by the way, what time is it') == ('btw', 'what time is it')
        assert control_verb('BTW is the repo pushed?') == ('btw', 'is the repo pushed?')
        assert control_verb('Computer, quick question: which model?') == ('btw', 'which model?')
        assert control_verb('side question') is None          # nothing after the prefix
        assert control_verb('what is still not pushed') is None
        print('selftest OK')
    else:
        print(try_verb(' '.join(sys.argv[1:]), pd, tc))
