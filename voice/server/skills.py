"""The skills box: which skills exist here, which are on, and the switch.

Claude Code reads `skillOverrides` {name: "on" | "name-only" | "user-invocable-only" | "off"}
from settings; the project's files win over the user's. Only that one key is ever written.
A skill switched off keeps its hooks: this governs the skill, not what it installed.
"""
import json
import os
import re
import tempfile
from pathlib import Path

import paths

# shut down and boot up type these: switching one off would break the app (rulebook 14)
CORE = {'ritual'}


def _core(project: str) -> set:
    try:
        conf = (Path(project) / '.ritual.conf').read_text()
    except OSError:
        return set(CORE)
    return CORE | set(re.findall(r'^RITUAL_(?:OPEN|CLOSE)="([\w-]+)"', conf, re.M))


def _claude(home: Path = None) -> Path:
    """Claude Code's own folder; a test names another home."""
    return home / '.claude' if home else paths.CLAUDE


def _layers(project: str, home: Path = None) -> list:
    """Settings files, weakest first."""
    p = Path(project) / '.claude'
    return [_claude(home) / 'settings.json', p / 'settings.json', p / 'settings.local.json']


def _read(f: Path) -> dict:
    """The file's settings; {} when absent. A file that cannot be parsed raises: never write over it."""
    if not f.exists():
        return {}
    d = json.loads(f.read_text())
    if not isinstance(d, dict):
        raise ValueError(f'{f} is not a settings object')
    return d


def _describe(f: Path) -> str:
    try:
        head = re.match(r'\A---\n(.*?)\n---', f.read_text(errors='replace'), re.S)
    except OSError:
        return ''
    m = head and re.search(r'^description:[ \t]*(.*(?:\n[ \t]+.*)*)', head.group(1), re.M)
    if not m:
        return ''
    text = re.sub(r'\s+', ' ', re.sub(r'^[>|][+-]?', '', m.group(1))).strip().strip('"\'')
    return text[:600]


def listing(project: str, home: Path = None) -> list:
    modes = {}
    for f in _layers(project, home):
        try:
            modes.update(_read(f).get('skillOverrides') or {})
        except (OSError, ValueError):
            pass
    core, out = _core(project), {}
    for scope, root in (('global', _claude(home) / 'skills'), ('project', Path(project) / '.claude' / 'skills')):
        for f in sorted(root.glob('*/SKILL.md')):
            name = f.parent.name
            locked = name in core
            out[name] = {'name': name, 'scope': scope, 'enabled': locked or modes.get(name) != 'off',
                         'locked': locked, 'desc': _describe(f), 'path': str(f)}
    return sorted(out.values(), key=lambda s: (s['scope'] != 'project', s['name']))


def public(project: str, home: Path = None) -> list:
    return [{k: v for k, v in s.items() if k != 'path'} for s in listing(project, home)]


def text(project: str, name: str, home: Path = None, limit: int = 20000):
    for s in listing(project, home):
        if s['name'] == name:
            t = Path(s['path']).read_text(errors='replace')
            return {'name': name, 'desc': s['desc'], 'text': t[:limit], 'cut': len(t) > limit}
    return None


def switch(project: str, name: str, on: bool, home: Path = None) -> dict:
    """Write the switch where it takes effect: the strongest file already naming the skill,
    else the user's settings (a global skill) or the project's local ones (its own)."""
    s = next((s for s in listing(project, home) if s['name'] == name), None)
    if not s:
        raise ValueError('no such skill')
    if s['locked'] and not on:
        raise ValueError('shut down needs that one')
    layers = _layers(project, home)
    target = next((f for f in reversed(layers) if name in (_read(f).get('skillOverrides') or {})),
                  layers[0] if s['scope'] == 'global' else layers[2])
    d = _read(target)
    d.setdefault('skillOverrides', {})[name] = 'on' if on else 'off'
    real = Path(os.path.realpath(target))
    real.parent.mkdir(parents=True, exist_ok=True)
    mode = real.stat().st_mode & 0o777 if real.exists() else 0o600
    fd, tmp = tempfile.mkstemp(dir=real.parent, suffix='.tmp')
    with os.fdopen(fd, 'w') as out:
        out.write(json.dumps(d, indent=2, ensure_ascii=False) + '\n')
    os.chmod(tmp, mode)
    os.replace(tmp, real)
    return next(x for x in public(project, home) if x['name'] == name)


_ASK = re.compile(r'^(?:(?:computer|konputer)[,\s]+)?(?:(?:ok(?:ay)?|all right|so|and|now)[,\s]+)?(?:(?:can|could) you |i (?:want|need|would like) to )?(?:please )?'
                  r'(?:(?:show|open|list|see|view|look at|pull up|bring up)(?: me)?\b|(?:what|which)(?: kind of)?\b|skills?\b)')
_NOT = re.compile(r'\b(?:add|build|make|create|write|fix|change|remove|delete|publish|install|should|note|file|feature)\b')


def ask(spoken: str, project: str, home: Path = None):
    """"Show me the skills", "which skills are enabled", "show me the dial skill" ->
    {'reveal': name or '', 'scope': 'project' ("local") | 'global' | '' (both)};
    anything else, and any request for work on a skill, -> None."""
    low = re.sub(r'\s+', ' ', re.sub(r'[,.!?]+', ' ', (spoken or '').lower())).strip()
    if len(low.split()) > 24 or not _ASK.search(low) or _NOT.search(low):
        return None
    if re.search(r'\bskills\b|\bskill (?:panel|box|list)\b', low):
        mine, shared = re.search(r'\b(?:local|project)\b', low), re.search(r'\bglobal\b', low)
        return {'reveal': '', 'scope': '' if bool(mine) == bool(shared) else 'project' if mine else 'global'}
    said = f' {low.replace("-", " ")} '
    for s in listing(project, home):
        if f' {s["name"].replace("-", " ")} skill ' in said:
            return {'reveal': s['name'], 'scope': ''}
    return None


def selftest():
    with tempfile.TemporaryDirectory() as d:
        home, proj = Path(d) / 'home', Path(d) / 'proj'
        for root, name in ((home, 'alpha'), (home, 'ritual'), (proj, 'beta-two'), (proj, 'report')):
            f = root / '.claude' / 'skills' / name / 'SKILL.md'
            f.parent.mkdir(parents=True)
            f.write_text(f'---\nname: {name}\ndescription: >\n  Does {name}\n  things.\n---\nbody\n')
        (proj / '.ritual.conf').write_text('RITUAL_OPEN="report"\n')
        u = home / '.claude' / 'settings.json'
        u.write_text(json.dumps({'model': 'x', 'skillOverrides': {'gone': 'off'}}))
        p, h = str(proj), home
        by = {s['name']: s for s in listing(p, h)}
        assert by['alpha']['enabled'] and by['alpha']['desc'] == 'Does alpha things.' and by['report']['locked']
        assert switch(p, 'alpha', False, h)['enabled'] is False
        assert json.loads(u.read_text()) == {'model': 'x', 'skillOverrides': {'gone': 'off', 'alpha': 'off'}}
        switch(p, 'beta-two', False, h)
        local = proj / '.claude' / 'settings.local.json'
        assert json.loads(local.read_text())['skillOverrides'] == {'beta-two': 'off'}
        local.write_text(json.dumps({'skillOverrides': {'alpha': 'off'}}))
        assert switch(p, 'alpha', True, h)['enabled'] and json.loads(local.read_text())['skillOverrides']['alpha'] == 'on'
        for bad in ('ritual', 'report', 'nope', '../x'):
            try:
                switch(p, bad, False, h)
                raise AssertionError(bad)
            except ValueError:
                pass
        local.write_text('{broken')
        try:
            switch(p, 'alpha', False, h)
            raise AssertionError('wrote over a broken file')
        except ValueError:
            assert local.read_text() == '{broken'
        for q in ('Show me the skills.', 'what skills do we have', 'Which skills are enabled?', 'skills panel',
                  'I want to see what kind of skills we have and which skills enabled'):
            assert ask(q, p, h) == {'reveal': '', 'scope': ''}, q
        for q, want in (('Show me local skills.', 'project'), ('show me the project skills', 'project'),
                        ('which global skills are enabled', 'global'), ('show me local and global skills', '')):
            assert ask(q, p, h)['scope'] == want, q
        assert ask('show me the beta two skill', p, h) == {'reveal': 'beta-two', 'scope': ''}
        for q in ('add the skills panel to the feature list', 'build a skills box', 'how good are your people skills',
                  'show me the files', 'what should we do about skills'):
            assert ask(q, p, h) is None, q
    print('skills: list, switch, ask ok')
