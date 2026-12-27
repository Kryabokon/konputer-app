#!/usr/bin/env python3
"""The steps of voice/install.sh that are safer in Python than in shell. Not meant to be run by hand.

A key is never an argument here: arguments can be read by everyone on the computer.
"""
import json
import os
import re
import secrets
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import doctor  # noqa: E402
import paths  # noqa: E402  (doctor put the server's folder on the path)

P = doctor.places()


def conf():
    return paths.read_conf(P['conf'])


def get(key, default=''):
    print(conf().get(key) or default)


def make_conf(*pairs):
    """The example with these settings and a new key. Refuses to touch a file that is there."""
    want = dict(x.split('=', 1) for x in pairs)
    want['COMMS_TOKEN'] = secrets.token_urlsafe(32)
    out = []
    for line in (doctor.ROOT / 'voice/comms.conf.example').read_text().splitlines():
        k = line.split('=', 1)[0]
        out.append(f'{k}={want.pop(k)}' if k in want else line)
    out += [f'{k}={v}' for k, v in want.items()]
    P['conf'].parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(P['conf'], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write('\n'.join(out) + '\n')


def put(key, value):
    """Give an empty or wrong setting a value. One that works stays as it is."""
    now = conf().get(key, '')
    if now and os.access(now, os.X_OK):
        return
    text = P['conf'].read_text()
    line, found = f'{key}={value}', re.compile(rf'^{key}=.*$', re.M)
    text = found.sub(lambda m: line, text) if found.search(text) else text.rstrip('\n') + '\n' + line + '\n'
    part = P['conf'].with_name(P['conf'].name + '.part')
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        f.write(text)
    part.replace(P['conf'])


def project_name(path):
    return re.sub(r'[^\w-]', '-', Path(path).name)       # tmux gives . and : a meaning of their own


def add_projects(*paths):
    """Add folders to the project list. Lines already there stay as they are."""
    f = P['projects']
    text = f.read_text() if f.is_file() else '# name  folder   (one project per line, for konputer)\n'
    rows = [x.split() for x in text.splitlines() if x.strip() and not x.strip().startswith('#')]
    have = {r[1]: r[0] for r in rows if len(r) > 1}
    fresh = []
    for path in paths:
        name = project_name(path)
        if path in have:
            continue
        if name in have.values():
            sys.exit(f'A project called {name} is already in {f}. Rename one of the two folders.')
        have[path] = name
        fresh.append(f'{name}  {path}')
    if fresh:
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open('a') as h:
            h.write((text if not f.is_file() or not f.stat().st_size else '' if text.endswith('\n') else '\n') + '\n'.join(fresh) + '\n')
    print('added ' + ', '.join(x.split()[0] for x in fresh) if fresh else 'already listed')


def unit(name, command, *args):
    """Write a user service for the folder this really is. Prints: same, new or changed."""
    home = str(P['home'])

    def word(s, command=False):
        s = s.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%')
        s = s.replace('$', '$$') if command else s                       # only a command line expands $
        s = '%h' + s[len(home):] if s.startswith(home + '/') else s      # %h: still right if the home folder moves
        return f'"{s}"' if re.search(r'\s', s) else s

    paths = ['%h/.local/bin', '/usr/local/bin', '/usr/bin', '/bin']
    for key in ('OPENCODE_BIN', 'CLAUDE_BIN'):
        ai = conf().get(key, '')
        beside = word(os.path.dirname(ai)).strip('"') if ai else ''       # node often lives next to the AI
        if beside and beside not in paths:
            paths.insert(0, beside)
    fixed = {'@COMMAND@': ' '.join(word(x, True) for x in (command, *args)), '@PATH@': ':'.join(paths),
             '@STATE@': word(str(P['state'])).strip('"')}
    out = []
    for line in (doctor.ROOT / 'voice/systemd' / name).read_text().splitlines():
        if line.startswith('#:'):                                         # a note to whoever reads the template
            continue
        if line.startswith('ExecStart='):
            line = 'ExecStart=@COMMAND@'
        for k, v in fixed.items():
            line = line.replace(k, v)
        out.append(line)
        if line == '[Service]':
            out += [f'Environment="{k}={word(os.path.abspath(os.environ[k])).strip(chr(34))}"' for k in
                    ('KONPUTER_CONF', 'COMMS_CONF', 'KONPUTER_STATE', 'KONPUTER_SHARE', 'KONPUTER_PROJECTS', 'KONPUTER_CLAUDE', 'KONPUTER_DIGEST')
                    if os.environ.get(k)]
    text, dest = '\n'.join(out) + '\n', P['units'] / name
    if dest.is_file() and dest.read_text() == text:
        print('same')
        return
    was = dest.is_file()
    if was:
        shutil.copy2(dest, f'{dest}.before-install')                      # it may have been edited by hand
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text)
    print('changed' if was else 'new')


def wait(seconds='30'):
    """Prove that the server answers on this computer; exit 1 with the reason when it does not."""
    end = time.monotonic() + float(seconds)
    while (wrong := doctor.answers(conf())) and time.monotonic() < end:
        time.sleep(0.5)
    if wrong:
        sys.exit(f'NOT WORKING: {wrong}.')


def pair(origin):
    """A one-time link. It carries no key, so it is safe on a screen."""
    c = conf()
    code, body = doctor.ask(doctor.base(c) + '/api/pair/new', c.get('COMMS_TOKEN', ''), data=b'{"kind":"web"}')
    if code != 200:
        sys.exit('No link: konputer does not answer. See: tools/package/doctor.py')
    link = f"{origin}/pair/{json.loads(body)['nonce']}"
    try:
        import qrcode
        q = qrcode.QRCode(border=2)
        q.add_data(link)
        q.make(fit=True)
        q.print_ascii(invert=True)
    except ImportError:
        pass
    print(f'  {link}\n  Works once, within half an hour.')


def home_origin():
    import homedoor
    print(f'https://{homedoor.lan_ip()}:{homedoor.PORT}')


DO = {'get': get, 'make-conf': make_conf, 'put': put, 'name': lambda p: print(project_name(p)), 'add-projects': add_projects, 'unit': unit,
      'wait': wait, 'pair': pair, 'home-origin': home_origin,
      'python-fault': lambda: print(doctor.python_fault()), 'own-pid': lambda: print(doctor.own_pid(P) or ''),
      'served': lambda port: print(doctor.served(port)), 'answers': lambda: print(doctor.answers(conf())),
      'has-model': lambda: sys.exit(0 if doctor.speech_model(P, conf()) else 1)}

if __name__ == '__main__':
    DO[sys.argv[1]](*sys.argv[2:])
