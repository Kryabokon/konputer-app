"""Safety protocols for changing the app (the holodeck's, session 13).

Two layers. The net is always on: before the first change to the app in a Claude turn the tree
is checkpointed, and when the turn ends the app is checked (syntax, JSON, the server selftest, a
real page load in headless Chrome); a failing check puts the checkpoint back. The safety is the
switch on top: engaged, every app change waits for the human to confirm ("make it so"), which
opens a short window; disengaged, changes go straight through. Only the human moves the switch:
the hook refuses any tool call that touches this state.

State: ~/.local/state/comms/safety/ (state.json, checkpoints/*.tgz). Missing state = engaged.
On by default at every session start (the human, session 24): "disengage" records the Claude
session it was said in, and any other session reads the switch as engaged again.
CLI (the hooks call it): safety.py status | on | off | grant | gate <path> | checkpoint |
check [--quick] [--full] | settle | undo | selftest
"""
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path

HOME = Path.home()
ROOT = Path(__file__).resolve().parents[2]
STATE = Path(os.environ.get('SAFETY_STATE', HOME / '.local' / 'state' / 'comms' / 'safety'))
CKPT = STATE / 'checkpoints'
GRANT_S = 15 * 60
KEEP = 30
# What "the app" is. Paths relative to ROOT; a directory covers everything under it.
PROTECTED = ('voice/app', 'voice/server', 'voice/android/src', 'voice/android/AndroidManifest.xml',
             '.claude/skills/safety', '.claude/settings.json')
# Written by other processes, never by a checkpoint restore.
SKIP = ('voice/app/muster.html', 'voice/app/lab.json')
NODE = HOME / '.local' / 'node' / 'bin' / 'node'
BUN = HOME / '.local' / 'bin' / 'bun'
PY = HOME / '.local' / 'share' / 'comms' / 'venv' / 'bin' / 'python'


# ---- state ------------------------------------------------------------------------------
def _load() -> dict:
    try:
        return json.loads((STATE / 'state.json').read_text())
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = STATE / 'state.json.tmp'
    tmp.write_text(json.dumps(d))
    tmp.replace(STATE / 'state.json')


def engaged(sid: str = '') -> bool:
    """Engaged unless disengaged in this very session. Without a sid (no session known), the
    stored switch alone decides."""
    d = _load()
    if d.get('on', True):
        return True
    return bool(sid) and d.get('off_sid', '') != sid


def granted() -> bool:
    return time.time() < _load().get('grant_until', 0)


def set_on(on: bool, sid: str = '') -> None:
    d = _load(); d['on'] = bool(on); d['grant_until'] = 0; d['off_sid'] = '' if on else sid; _save(d)


def grant(seconds: float = 0) -> None:
    d = _load(); d['grant_until'] = time.time() + (seconds or GRANT_S); _save(d)


def ungrant() -> None:
    """A cauldron's batch is done: its window closes early (s29)."""
    d = _load(); d['grant_until'] = 0; _save(d)


# ---- what counts as touching the app -----------------------------------------------------
def _rel(p: str):
    try:
        r = Path(p if os.path.isabs(p) else ROOT / p).resolve().relative_to(ROOT)
    except (ValueError, OSError):
        return None
    return str(r)


def protected(path: str) -> bool:
    r = _rel(path)
    return bool(r) and not any(r == s for s in SKIP) and any(r == p or r.startswith(p + '/') for p in PROTECTED)


_NAMES = re.compile(r'voice/(?:app|server|android)|\.claude/(?:settings\.json|skills/safety)')
_WRITES = re.compile(r'\bsed\s+(?:-\w*\s+)*-i|\bperl\s+-\w*i|\btee\b|\bmv\b|\bcp\b|\brm\b|\brsync\b|\binstall\b|'
                     r'\btruncate\b|\bpatch\b|write_text|write_bytes|\.write\(|open\([^)]*[\'"][wa]|'
                     r'\bgit\s+(?:checkout|restore|stash|reset|apply|am|mv|rm)\b|'
                     r'(?<![-=<>!])>>?(?![=&>])\s*(?!/dev/null)[\w~./$"\']')
_SELF = re.compile(r'safety\.py\b.*\b(?:on|off|grant|undo|settle)\b|state/comms/safety|SAFETY_STATE')


# The disposable folder (the human, session 26): writing there is not an app change.
SANDBOX = 'sandbox'
_PATH = r'([\w./-]+)'
_FILE = re.compile(r'^[ \t]*cat[ \t]*>>?[ \t]*' + _PATH + r"[ \t]*<<[ \t]*'(\w+)'[ \t]*\n.*?^\2$", re.M | re.S)
_REDIR = re.compile(r'(?<![-=<>!])>>?[ \t]*' + _PATH + r'(?=$|[\s;&|)])')


def _in_sandbox(path: str, moved: bool) -> bool:
    if moved and not os.path.isabs(path):       # after a cd, "sandbox/x" could be anywhere
        return False
    r = _rel(path)                              # resolved: ".." and links cannot lead out
    return bool(r) and r.startswith(SANDBOX + '/')


def _without_sandbox(cmd: str) -> str:
    """The command minus what it only writes into the sandbox: a file typed there with a quoted
    heredoc (its body is data), and plain redirects into it. Everything else is judged as before."""
    moved = bool(re.search(r'\b(?:cd|pushd)\b', cmd))
    cmd = _FILE.sub(lambda m: 'cat' if _in_sandbox(m[1], moved) else m[0], cmd)
    return _REDIR.sub(lambda m: '' if _in_sandbox(m[1], moved) else m[0], cmd)


def bash_touches(cmd: str) -> bool:
    """A shell command that names the app and looks like it writes. Loose on purpose: a false
    positive costs one confirmation, a miss is still caught by the checkpoint and the check."""
    rest = _without_sandbox(cmd or '')
    return bool(_NAMES.search(rest)) and bool(_WRITES.search(rest))


def bash_self(cmd: str) -> bool:
    return bool(_SELF.search(cmd or ''))


# ---- checkpoints -------------------------------------------------------------------------
def _files():
    out = []
    for p in PROTECTED:
        a = ROOT / p
        items = [a] if a.is_file() else sorted(x for x in a.rglob('*') if x.is_file()) if a.is_dir() else []
        for f in items:
            r = str(f.relative_to(ROOT))
            if '__pycache__' in r or r in SKIP:
                continue
            out.append(r)
    return out


def checkpoint() -> str:
    """Snapshot the app and mark it pending (to be checked when the turn ends). Once per turn."""
    d = _load()
    if d.get('pending') and (CKPT / d['pending']).is_file():
        return d['pending']
    CKPT.mkdir(parents=True, exist_ok=True)
    name = time.strftime('%Y%m%d-%H%M%S') + f'-{os.getpid()}.tgz'
    with tarfile.open(CKPT / name, 'w:gz') as t:
        for r in _files():
            t.add(ROOT / r, arcname=r)
    for old in sorted(CKPT.glob('*.tgz'))[:-KEEP]:
        old.unlink()
    d['pending'] = name; _save(d)
    return name


def restore(name: str) -> None:
    """Put a checkpoint back: its files as they were, and anything created since removed."""
    with tarfile.open(CKPT / name) as t:
        had = set(t.getnames())
        for r in set(_files()) - had:
            (ROOT / r).unlink()
        t.extractall(ROOT, filter='data')


def undo():
    """Back to the newest checkpoint, then drop it, so a second undo steps further back."""
    cps = sorted(CKPT.glob('*.tgz')) if CKPT.is_dir() else []
    if not cps:
        return None
    restore(cps[-1].name)
    cps[-1].unlink()
    d = _load(); d.pop('pending', None); _save(d)
    return cps[-1].name


# ---- the check ---------------------------------------------------------------------------
def _run(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=ROOT)
        return p.returncode == 0, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)


def check(full=False) -> list:
    """-> list of problems, empty when the app is sound. Quick: syntax and JSON. Full adds the
    server selftest and a real page load."""
    bad = []
    app = ROOT / 'voice' / 'app'
    if NODE.exists():
        for js in sorted(app.glob('*.js')):
            ok, out = _run([str(NODE), '--check', str(js)])
            if not ok:
                bad.append(f'{js.name}: {out.splitlines()[-1] if out else "syntax"}')
    for j in ('ui-map.json', 'manifest.webmanifest'):
        try:
            json.loads((app / j).read_text())
        except (OSError, ValueError) as e:
            bad.append(f'{j}: {e}')
    html = (app / 'index.html').read_text() if (app / 'index.html').is_file() else ''
    if 'id="appVer"' not in html:
        bad.append('index.html: missing or has lost appVer')
    for src in re.findall(r'<script src="/([^"]+)"', html):
        if not (app / src).is_file():
            bad.append(f'index.html loads /{src}, which is gone')
    for py in sorted((ROOT / 'voice' / 'server').glob('*.py')):
        ok, out = _run([sys.executable, '-m', 'py_compile', str(py)])
        if not ok:
            bad.append(f'{py.name}: {out.splitlines()[-1] if out else "syntax"}')
    if full and not bad:
        ok, out = _run([str(PY if PY.exists() else sys.executable), 'voice/server/comms.py', '--selftest'], 120)
        if not ok:
            bad.append('server selftest: ' + (out.splitlines()[-1] if out else 'failed'))
        page = Path(__file__).resolve().parents[2] / '.claude' / 'skills' / 'safety' / 'pageload.js'
        if BUN.exists() and page.is_file():
            ok, out = _run([str(BUN), str(page)], 60)
            if not ok:
                bad.append('page load: ' + (out.splitlines()[-1] if out else 'failed'))
    return bad


def settle(full=True):
    """The turn is ending. -> (reverted_name | None, problems). Clean: the checkpoint stays as
    the undo point. Broken: the checkpoint goes back."""
    d = _load(); name = d.get('pending')
    if not name:
        return None, []
    bad = check(full)
    if bad and (CKPT / name).is_file():
        restore(name)
        (CKPT / name).unlink()
    d = _load(); d.pop('pending', None); _save(d)
    return (name if bad else None), bad


# ---- spoken words, no model --------------------------------------------------------------
_P = r'(?:safety(?: protocols?)?|safeties|(?:the )?safety)'
_OFF = re.compile(rf'^(?:disengage|disable|turn off|switch off) (?:the )?{_P}$|^{_P} off$')
_ON = re.compile(rf'^(?:engage|enable|turn on|switch on|reengage|re engage) (?:the )?{_P}$|^{_P} on$')
_ASK = re.compile(rf'^(?:{_P} status|(?:are|is) (?:the )?{_P} (?:on|off|engaged)|status of (?:the )?{_P})$')
_UNDO = re.compile(r'^(?:undo|revert|roll back|rollback) (?:the )?(?:last )?app(?: change)?$|^restore (?:the )?(?:last )?checkpoint$')
_YES = re.compile(r'^(?:yes |ok |okay )?(?:make it so|confirm(?:ed)?|i confirm|authori[sz]e(?:d)?|confirm the change|energi[sz]e)$')


def _norm(t: str) -> str:
    t = re.sub(r'^(?:(?:hey |ok )?(?:computer|konputer))[,.!?\s]+', '', (t or '').strip(), flags=re.I)
    return re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', ' ', t)).lower().strip()


def verb(transcript: str, sid: str = ''):
    """-> ('safety', answer) for the switch, its status and undo; None otherwise. sid: the Claude
    session the phone talks to; a disengage lasts for that session only."""
    t = _norm(transcript)
    if _OFF.match(t):
        set_on(False, sid)
        return 'safety', 'Safety protocols disengaged. Change the app freely. Checkpoints and auto revert still run.'
    if _ON.match(t):
        set_on(True)
        return 'safety', "Safety protocols engaged. I'll ask before every app change."
    if _ASK.match(t):
        return 'safety', ('Safety protocols are engaged.' if engaged(sid) else 'Safety protocols are off.') + \
            (' A change is confirmed for a few minutes.' if engaged(sid) and granted() else '')
    if _UNDO.match(t):
        name = undo()
        if not name:
            return 'safety', 'No checkpoint to roll back to.'
        when = name[9:11] + ':' + name[11:13]
        return 'safety', f'Rolled the app back to {when}. Reload the app to see it.'
    return None


def confirms(transcript: str, sid: str = '') -> bool:
    """The human's "make it so": only meaningful while the safety is engaged."""
    return engaged(sid) and bool(_YES.match(_norm(transcript)))


CONFIRMED = ('Make it so: I confirm. Go ahead with the app change you proposed '
             '(safety protocols allow it for the next 15 minutes).')


# ---- CLI ---------------------------------------------------------------------------------
def _selftest():
    import tempfile
    global STATE, CKPT
    STATE = Path(tempfile.mkdtemp()); CKPT = STATE / 'checkpoints'
    assert engaged() and not granted()
    assert verb('Computer, disengage safety protocols.')[1].startswith('Safety protocols disengaged') and not engaged()
    assert not confirms('make it so')
    assert verb('engage safety protocols')[1].startswith('Safety protocols engaged') and engaged()
    assert verb('engage safety') and verb('safety off') and verb('safety on') and engaged()
    verb('disengage safety protocols', 'sess-a')                    # off for this session only
    assert not engaged('sess-a') and engaged('sess-b') and not engaged()
    assert confirms('make it so', 'sess-b') and not confirms('make it so', 'sess-a')
    verb('engage safety protocols', 'sess-a'); assert engaged('sess-a')
    assert verb('are the safeties on')[1] == 'Safety protocols are engaged.'
    assert confirms('Make it so.') and confirms('yes, confirm') and not confirms('make it so loud')
    grant(); assert granted(); set_on(True); assert not granted()
    assert verb('engage greenhouse') is None and verb('what is the safety of x') is None
    assert verb('undo the last app change')[1] == 'No checkpoint to roll back to.'
    assert protected(str(ROOT / 'voice/app/app.js')) and protected('voice/server/comms.py')
    assert not protected('voice/app/lab.json') and not protected('context/next.md') and not protected('/etc/passwd')
    assert bash_touches("sed -i 's/a/b/' voice/app/app.js") and bash_touches('python3 - <<EOF\np.write_text(s)  # voice/app/x\nEOF')
    assert not bash_touches('grep -n foo voice/app/app.js') and not bash_touches('node --check voice/app/app.js 2>&1')
    assert not bash_touches("awk 'NR>=3700' voice/server/comms.py") and not bash_touches('grep x voice/app/a.js >/dev/null')
    assert bash_touches('echo x > voice/app/a.js') and bash_touches('cat a >> voice/server/b.py')
    body = "cat > sandbox/t.py <<'E'\np.write_text(s)  # voice/server\nE\npython3 sandbox/t.py > sandbox/out.txt"
    assert not bash_touches(body) and not bash_touches('grep x voice/app/a.js > sandbox/o')
    assert bash_touches(body + '\necho x > voice/app/a.js') and bash_touches('cd voice/app && cat a.js > sandbox/o')
    assert bash_touches('echo x > sandbox/../voice/app/a.js') and bash_touches(body.replace("'E'", 'E'))
    assert bash_self('python3 voice/server/safety.py grant') and bash_self('cat ~/.local/state/comms/safety/state.json')
    assert not bash_self('python3 voice/server/safety.py status')
    assert check() == [], check()
    print('safety selftest OK')


def main(argv):
    cmd = argv[1] if len(argv) > 1 else 'status'
    if cmd == 'status':
        print(json.dumps({'on': engaged(), 'granted': granted(), 'pending': _load().get('pending'),
                          'checkpoints': len(list(CKPT.glob('*.tgz'))) if CKPT.is_dir() else 0}))
    elif cmd in ('on', 'off'):
        set_on(cmd == 'on'); print('engaged' if cmd == 'on' else 'disengaged')
    elif cmd == 'grant':
        grant(); print(f'granted for {GRANT_S // 60} minutes')
    elif cmd == 'checkpoint':
        print(checkpoint())
    elif cmd == 'check':
        bad = check('--full' in argv)
        print('\n'.join(bad) or 'ok'); return 1 if bad else 0
    elif cmd == 'settle':
        name, bad = settle('--quick' not in argv)
        if bad:
            print(('Reverted to the checkpoint ' + name if name else 'Broken') + ':\n' + '\n'.join(bad)); return 1
        print('ok')
    elif cmd == 'undo':
        print(undo() or 'nothing to undo')
    elif cmd == 'selftest':
        _selftest()
    else:
        print(__doc__); return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
