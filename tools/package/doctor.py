#!/usr/bin/env python3
"""What is wrong with this konputer, in plain words, one line each. Changes nothing and never prints a secret.

  doctor.py              every check; exit 1 when something needed is missing
  doctor.py --selftest   made-up settings in a temp folder

ok = fine, MISSING = konputer needs it, note = worth knowing, nothing is broken.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / 'voice' / 'server'


sys.path.insert(0, str(SERVER))
import paths  # noqa: E402


def places() -> dict:
    return {'home': paths.HOME, 'conf': paths.CONF, 'state': paths.STATE, 'share': paths.SHARE, 'projects': paths.PROJECTS,
            'claude': paths.CLAUDE, 'units': paths.HOME / '.config/systemd/user'}


def ask(url: str, token: str = '', timeout: float = 5, data=None):
    """(status, body). Never through a proxy: this is only ever this computer."""
    head = {'X-Voice-Token': token} if token else {}
    if data is not None:
        head['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, headers=head)
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b''
    except (OSError, ValueError):
        return 0, b''


def base(conf: dict) -> str:
    return f"http://127.0.0.1:{conf.get('COMMS_PORT') or paths.PORT}"


def answers(conf: dict) -> str:
    """'' when this konputer answers here, serves its page and keeps strangers out; else what is wrong."""
    code, body = ask(base(conf) + '/api/health')
    if not code:
        return f'nothing answers at {base(conf)}'
    try:
        good = json.loads(body).get('ok') is True
    except (ValueError, AttributeError):
        good = False
    if not good:
        return f'something else answers at {base(conf)}, not konputer'
    if ask(base(conf) + '/')[0] != 200:
        return 'it answers, but its page does not load'
    if ask(base(conf) + '/api/last', conf.get('COMMS_TOKEN', ''))[0] != 200:
        return 'a konputer answers there, but not with the key in this config file'
    if conf.get('COMMS_TRUST_PRIVATE', '0') != '1' and ask(base(conf) + '/api/last', 'wrong')[0] != 401:
        return 'it lets a visitor in with a wrong key'
    return ''


def python_fault(folder: Path = SERVER) -> str:
    """'' when this Python can read every server file. Asking it beats keeping a version number up to date."""
    if sys.version_info < (3, 9):
        return 'too old'
    for f in sorted(folder.glob('*.py')):
        try:
            compile(f.read_bytes(), f.name, 'exec')
        except SyntaxError as e:
            return f'cannot read {f.name} line {e.lineno}'
    return '' if (folder / 'comms.py').is_file() else 'found no server files'


def said(*cmd) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def served(port: str) -> str:
    """The https port on which Tailscale hands visitors to konputer. '' for none, 'other' when `port` is taken there."""
    try:
        d = json.loads(said('tailscale', 'serve', 'status', '--json') or '{}') or {}
    except ValueError:
        return ''
    ours = (f'http://127.0.0.1:{port}', f'http://localhost:{port}')
    for hp, w in (d.get('Web') or {}).items():
        if any((h.get('Proxy') or '').rstrip('/') in ours for h in (w.get('Handlers') or {}).values()):
            return hp.rsplit(':', 1)[1]
    return 'other' if port in (d.get('TCP') or {}) else ''


def own_pid(p: dict) -> int:
    """The server that install.sh --no-service started from this folder, if it still runs."""
    try:
        pid = int((p['state'] / 'server.pid').read_text())
        words = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
    except (OSError, ValueError):
        return 0
    return pid if str(SERVER / 'comms.py').encode() in words else 0


def look(p: dict) -> list:
    """[(mark, line)] for every check."""
    out = []

    def ok(t): out.append(('ok', t))
    def missing(t): out.append(('MISSING', t))
    def note(t): out.append(('note', t))

    conf = paths.read_conf(p['conf'])
    bad = python_fault()
    v = '.'.join(map(str, sys.version_info[:2]))
    missing(f'Python {v}: {bad}') if bad else ok(f'Python {v}')
    ok('tmux') if shutil.which('tmux') else missing('tmux: not installed. The phone needs it to join a session open on this computer')

    said_bin, engine = conf.get('CLAUDE_BIN', ''), p['state'] / 'engine'
    if engine.is_file() and engine.read_text().strip() == 'opencode':
        its = conf.get('OPENCODE_BIN', '')
        if (os.access(its, os.X_OK) if its else shutil.which('opencode')):
            ok('OpenCode, the AI that answers. If replies fail, run  opencode auth login')
        else:
            missing('OpenCode: it is the AI chosen here, but it is not there. Correct OPENCODE_BIN in the config file')
    elif said_bin and not os.access(said_bin, os.X_OK):
        missing('Claude Code: not where the config file says. Correct CLAUDE_BIN there')
    elif said_bin or shutil.which('claude'):
        ok('Claude Code')
        if not (p['claude'] / '.credentials.json').is_file():
            note('Claude Code: no login seen in its folder. If replies fail, run claude once and log in')
    else:
        missing('Claude Code: not installed, or not on the PATH')

    if not p['conf'].is_file():
        missing('config file: none yet. Run voice/install.sh')
    else:
        if stat.S_IMODE(p['conf'].stat().st_mode) & 0o077:
            missing(f"config file: others on this computer can read your key. Run: chmod 600 '{p['conf']}'")
        else:
            ok('config file, readable only by you')
        if not conf.get('COMMS_TOKEN'):
            missing('key: COMMS_TOKEN is empty in the config file, so the server refuses to start')
        if conf.get('PROJECT_DIR') and not Path(conf['PROJECT_DIR']).is_dir():
            missing('project: the folder in PROJECT_DIR is not there')
        if conf.get('PHONE_PERMISSIONS', 'bypassPermissions') == 'bypassPermissions':
            note('permissions: the phone acts WITHOUT asking first. PHONE_PERMISSIONS=default stops that')
        if conf.get('COMMS_TRUST_PRIVATE', '0') == '1':
            note('key: every device on your network gets in without one (COMMS_TRUST_PRIVATE=1)')

    if said('systemctl', '--user', 'is-active', 'comms.service') == 'active':
        ok('service: running')
    elif own_pid(p):
        ok('server: running without a service, so it will not start again by itself')
    else:
        missing('service: not running. Run voice/install.sh, or see: journalctl --user -u comms.service')
    wrong = answers(conf)
    missing('port: ' + wrong) if wrong else ok(f"port {conf.get('COMMS_PORT') or paths.PORT}: konputer answers, and turns away a wrong key")

    if not any((p['share'] / 'venv').glob('lib/python*/site-packages/faster_whisper')):
        note('speech: not installed, typing only. To add it: voice/install.sh --voice')
    elif speech_model(p, conf):
        ok('speech model')
    else:
        missing('speech model: not downloaded. Run: voice/install.sh --voice')

    doors = []
    if said('systemctl', '--user', 'is-active', 'konputer-home-door.service') == 'active':
        doors.append('at home')
    if shutil.which('tailscale') and served(conf.get('COMMS_PORT') or paths.PORT).isdigit():
        doors.append('through Tailscale')
    if doors:
        ok(f"pairing: a phone can reach this {' and '.join(doors)}. For a link: voice/install.sh --pair")
    else:
        note('pairing: only this computer can open konputer. For a phone: voice/install.sh --where home')

    # Asides go to Claude when nothing local answers, so this is never a fault.
    if (p['units'] / 'comms-local.service').is_file():
        url, model = conf.get('LOCAL_URL') or paths.LOCAL_URL, conf.get('LOCAL_MODEL') or 'llama3.2:3b'
        code, body = ask(url + '/api/tags')
        try:
            names = [m.get('name', '') for m in json.loads(body or b'{}').get('models') or []]
        except (ValueError, AttributeError):
            names = []
        if not code:
            note('local model: Ollama does not answer, so small questions go to Claude')
        elif model in names or model + ':latest' in names:
            ok('local model')
        else:
            note(f'local model: not downloaded. Run: ollama pull {model}')
    return out


def speech_model(p: dict, conf: dict) -> bool:
    name = conf.get('STT_MODEL') or 'base.en'
    return Path(name).is_dir() or any((p['state'] / 'hf/hub').glob(f"models--*--faster-whisper-{name.split('/')[-1]}/snapshots/*/model.bin"))


def selftest():
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        p = {'home': t, 'conf': t / 'conf', 'state': t / 'state', 'share': t / 'share', 'projects': t / 'list', 'claude': t / 'claude',
             'units': t / 'units'}
        # Port 9 on loopback: nobody answers there.
        p['conf'].write_text(f'COMMS_PORT=9\nCOMMS_TOKEN="not-a-real-key"\nPROJECT_DIR={d}/gone\nCLAUDE_BIN=/nowhere/claude\n')
        p['conf'].chmod(0o644)
        lines = look(p)
        gone = ' '.join(t for m, t in lines if m == 'MISSING')
        for want in ('Claude Code', 'others on this computer', 'PROJECT_DIR', 'port: nothing answers'):
            assert want in gone, (want, lines)
        assert 'not-a-real-key' not in str(lines), 'a secret was printed'
        p['state'].mkdir()
        (p['state'] / 'engine').write_text('opencode\n')
        other = ' '.join(t for m, t in look(p) if m == 'MISSING')
        assert 'Claude Code' not in other and (shutil.which('opencode') or 'OpenCode' in other), other
        (p['state'] / 'engine').unlink()
        assert any(m == 'note' and 'WITHOUT asking' in t for m, t in lines)
        p['conf'].chmod(0o600)
        assert ('ok', 'config file, readable only by you') in look(p)
        (t / 'comms.py').write_text('x = (\n')
        assert 'comms.py' in python_fault(t)
    print('DOCTOR SELFTEST OK')


def main():
    if '--selftest' in sys.argv:
        return selftest()
    lines = look(places())
    for mark, text in lines:
        print(f'{mark:<8} {text}')
    sys.exit(1 if any(m == 'MISSING' for m, _ in lines) else 0)


if __name__ == '__main__':
    main()
