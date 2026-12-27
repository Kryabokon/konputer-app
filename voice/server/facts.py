"""Questions this machine answers by itself: no model, no tokens.

What Claude is doing, what is not committed or pushed, what is left to check on the phone,
and whether the services are healthy. The wording must match the whole sentence, so a request
for work that only mentions one of these still reaches a model.
"""
import re
import subprocess
import tempfile
import textwrap
import time
from pathlib import Path

UNITS = (('comms.service', 'konputer'), ('comms-local.service', 'local model'))

_LEAD = r"^(?:(?:computer|konputer|so|and|all right|alright|okay|ok|now|hey|well)\s+)*"
_TAIL = r"(?:\s+(?:right now|now|currently|today|please|at the moment))?$"
_ASKS = {
    'claude': r"(?:what(?:s| is) claude (?:doing|working on|busy with|up to)|is claude (?:busy|working|done|idle|finished))",
    'git': r"(?:whats|what is|anything|is there anything|is everything|is it all)\s+(?:still\s+)?(?:not\s+)?"
           r"(?:un ?committed|un ?pushed|committed|pushed)(?:\s+(?:or|and)\s+(?:un ?committed|un ?pushed|committed|pushed))?",
    'check': r"(?:what(?:s| is)|how much is|anything)\s+(?:is\s+)?(?:left|still|remaining)(?:\s+(?:left|for me))?"
             r"\s+to (?:check|test)(?:\s+on (?:the |my )?phone)?",
    'health': r"(?:are (?:the |all |our )?services (?:healthy|up|running|ok|okay|fine)|(?:service|services|system) (?:health|status)"
              r"|health check|is everything (?:up|running|healthy))",
}


def ask(spoken: str):
    """-> 'claude' | 'git' | 'check' | 'health' | None."""
    low = re.sub(r"['’]", '', (spoken or '').lower())
    low = re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9 ]', ' ', low)).strip()
    return next((k for k, rx in _ASKS.items() if re.match(_LEAD + rx + _TAIL, low)), None)


def _run(*cmd) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=8).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def _n(count: int, thing: str) -> str:
    return f'{count} {thing}{"" if count == 1 else "s"}'


def claude(busy: bool, activity: dict) -> str:
    asked = (activity.get('asked') or '')[:80].rstrip(' .')
    if not busy:
        return 'Claude is idle.' + (f' Last request: "{asked}".' if asked else '')
    out = 'Claude is busy.' + (f' Working on: "{asked}".' if asked else '')
    steps = activity.get('steps') or []
    return out + (f' Right now: {steps[-1].removeprefix("run: ").rstrip(".")}.' if steps else '')


def git(project: str) -> str:
    if not _run('git', '-C', project, 'rev-parse', '--git-dir'):
        return 'This project is not under git.'
    dirty = len(_run('git', '-C', project, 'status', '--porcelain').splitlines())
    ahead = _run('git', '-C', project, 'rev-list', '--count', '@{u}..HEAD')
    first = f'{_n(dirty, "file")} not committed.' if dirty else 'Everything is committed.'
    if not ahead:
        return first + ' No remote branch to push to.'
    return first + (f' {_n(int(ahead), "commit")} not pushed.' if int(ahead) else ' Nothing waiting to push.')


_BOOT: dict = {}                              # project -> (when, facts); status is polled often


def boot(project: str, keep: float = 2) -> dict:
    """The real lines the phone's boot and shut down screen prints. Missing facts are left out."""
    hit = _BOOT.get(project)
    if hit and time.monotonic() - hit[0] < keep:
        return hit[1]
    out: dict = {}
    if _run('git', '-C', project, 'rev-parse', '--git-dir'):
        out['branch'] = _run('git', '-C', project, 'branch', '--show-current')
        out['log'] = _run('git', '-C', project, 'log', '-14', '--format=%h %s').splitlines()
        out['dirty'] = len(_run('git', '-C', project, 'status', '--porcelain').splitlines())
        ahead = _run('git', '-C', project, 'rev-list', '--count', '@{u}..HEAD')
        if ahead:
            out['ahead'] = int(ahead)
    context = Path(project) / 'context'
    try:
        out['checks'] = sum(l.startswith('- [ ]') for l in (context / 'to-check.md').read_text().splitlines())
    except OSError:
        pass
    try:
        first = re.search(r'^1\.\s+(.+)$', (context / 'next.md').read_text(), re.M)
        if first:
            out['next'] = textwrap.shorten(re.sub(r'[*`]', '', first.group(1)), 80, placeholder=' …')
    except OSError:
        pass
    _BOOT[project] = (time.monotonic(), out)
    return out


def check(project: str, show: int = 4) -> str:
    try:
        lines = (Path(project) / 'context' / 'to-check.md').read_text().splitlines()
    except OSError:
        return 'This project has no phone check list.'
    open_ = [l for l in lines if l.startswith('- [ ]')]
    if not open_:
        return 'Nothing left to check on the phone.'
    names = [m.group(1) for l in reversed(open_) for m in [re.search(r'\*\*(.+?)\*\*', l)] if m][:show]
    return f'{_n(len(open_), "check")} left. Newest:\n' + '\n'.join(f'- {x}' for x in names)


def health(run=_run) -> str:
    down = [name for unit, name in UNITS if run('systemctl', '--user', 'is-active', unit) != 'active']
    out = f'Down: {", ".join(down)}.' if down else 'konputer and the local model are up.'
    failed = [l.split()[0].removesuffix('.service') for l in
              run('systemctl', '--user', 'list-units', '--failed', '--plain', '--no-legend').splitlines() if l.split()]
    return out + (f' Failed: {", ".join(failed[:4])}.' if failed else ' No failed units.')


def selftest():
    for q, k in (("What's Claude doing right now", 'claude'), ('is Claude busy?', 'claude'),
                 ("What's uncommitted or unpushed", 'git'), ('what is still not pushed', 'git'), ('Is everything committed?', 'git'),
                 ("What's left to check on phone", 'check'), ('so what is still left to test on the phone', 'check'),
                 ('Are the services healthy', 'health'), ('health check', 'health')):
        assert ask(q) == k, (q, ask(q))
    for q in ('what is claude doing wrong in the code', 'commit and push everything', 'check on the phone',
              'why are the services unhealthy', 'what is left to check in the budget', 'is everything up to date in the notes'):
        assert ask(q) is None, (q, ask(q))
    assert claude(False, {}) == 'Claude is idle.'
    assert claude(True, {'asked': 'fix it.', 'steps': ['run: Test']}) == 'Claude is busy. Working on: "fix it". Right now: Test.'
    with tempfile.TemporaryDirectory() as d:
        assert git(d) == 'This project is not under git.' and 'no phone check list' in check(d)
        subprocess.run(['git', '-C', d, 'init', '-q'], check=True)
        (Path(d) / 'context').mkdir()
        (Path(d) / 'context' / 'to-check.md').write_text('- [x] **Old** a\n- [ ] **One** b\n- [ ] **Two** c\n')
        assert git(d) == '1 file not committed. No remote branch to push to.'
        assert check(d) == '2 checks left. Newest:\n- Two\n- One'
        (Path(d) / 'context' / 'next.md').write_text('# Next\n\n1. **Ship** it\n2. rest\n')
        b = boot(d)
        assert (b['checks'], b['next'], b['dirty'], b['log']) == (2, 'Ship it', 1, []) and 'ahead' not in b, b
    fake = lambda *c: 'active' if 'is-active' in c else 'x.service loaded failed failed X'
    assert health(fake) == 'konputer and the local model are up. Failed: x.'
    print('facts: asks and answers ok')
