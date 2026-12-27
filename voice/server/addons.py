"""The parts of konputer not everybody has, each switched on or off by one setting in the config.

An add-on may bring routes (ROUTES in its module), a check of spoken words before the ordinary path, files of the page,
and settings (missing() in its module names the ones that are not filled in). Off, or with a file gone: its module is not
imported, its routes and files answer 404, and the page never hears of it. The switch is read once, when the server starts.

  addons.py selftest
"""
import importlib
import sys

import paths

ADDONS = {
    'tv': {'key': 'ADDON_TV', 'default': '1', 'module': 'tv', 'styles': ('tv.css',), 'scripts': ('tv.js',),
           'files': ('vision.js', 'vision/')},           # served only with it, loaded by its own script
    'persona': {'key': 'PERSONA_ENGINE', 'default': '1'},   # lives in persona.py, which reads the switch itself
}
DEFAULTS = {a['key']: a['default'] for a in ADDONS.values()}
CONF = {**DEFAULTS, **paths.read_conf()}
_MODULES, _GONE = {}, {}                                  # name -> its module; name -> why it stays off


def on(name: str, conf=None) -> bool:
    """Is the switch on? Only 0 is off, so a typing mistake never takes something away."""
    return (CONF if conf is None else conf).get(ADDONS[name]['key'], ADDONS[name]['default']) != '0'


def module(name: str, server=None):
    """The add-on's module, None when it is off or not complete here. server: what the module may ask of comms.py."""
    if not on(name) or name in _GONE:
        return None
    if name not in _MODULES:
        a = ADDONS[name]
        lost = [f for f in (*a['styles'], *a['scripts'], *a['files']) if not (paths.APP / f).exists()]
        try:
            if lost:
                raise ImportError('missing ' + ', '.join(lost))
            _MODULES[name] = importlib.import_module(a['module'])
        except ImportError as e:
            _GONE[name] = f"{a['key']} is on, but its files are not here ({e}): it stays off"
            return None
    if server is not None:
        _MODULES[name].srv = server
    return _MODULES[name]


def active() -> list:
    """The add-ons with page files that are really running."""
    return [n for n, a in ADDONS.items() if 'module' in a and module(n)]


def route(method: str, path: str):
    """The function that answers this request, called with the request handler; None when no add-on has it."""
    return next((f for n in active() if (f := _MODULES[n].ROUTES.get((method, path)))), None)


def hidden(rel: str) -> bool:
    """Is this page file part of an add-on that is not running?"""
    running = active()
    return any(rel == f or f.endswith('/') and rel.startswith(f) for n, a in ADDONS.items() if 'module' in a and n not in running
               for f in (*a['styles'], *a['scripts'], *a['files']))


def stamp(rel: str, body: bytes) -> bytes:
    """Put the running add-ons into the page, its script and its offline list. The marks go either way."""
    running = active()
    styles = [f for n in running for f in ADDONS[n]['styles']]
    scripts = [f for n in running for f in ADDONS[n]['scripts']]
    if rel == 'index.html':
        for mark, lines in ((b'<!-- add-ons: styles -->\n', [f'<link rel="stylesheet" href="/{f}">\n' for f in styles]),
                            (b'<!-- add-ons: scripts -->\n', [f'<script src="/{f}"></script>\n' for f in scripts])):
            body = body.replace(mark, ''.join(lines).encode())
    elif rel == 'sw.js':
        body = body.replace(b'/* add-ons */ ', ''.join(f"'/{f}', " for f in scripts + styles).encode())
    elif rel == 'app.js':
        body += f'\nwindow.ADDONS = {running};\n'.encode()
    return body


def problems() -> list:
    """What is switched on but cannot work, for the log at the start. Names of settings, never their values."""
    out = []
    for n in ADDONS:
        if 'module' in ADDONS[n] and (m := module(n)) and (lost := m.missing()):
            out.append(f"{n}: not set in the config: {', '.join(lost)}")
    return out + [f'{n}: {why}' for n, why in _GONE.items()]


def selftest():
    """On, off, and on with the module missing, each in a fresh process."""
    import os
    import subprocess
    import tempfile
    from pathlib import Path
    ask = ("import sys, addons as a, parts\n"
           "print(a.active(), a.route('GET', '/api/tv/home') is not None, a.hidden('tv.js'), a.hidden('vision/2.png'), a.hidden('app.js'),"
           " b'tv.js' in a.stamp('index.html', b'<!-- add-ons: scripts -->\\n'), b'tv' in a.stamp('sw.js', b'/* add-ons */ '),"
           " 'projector' in parts.PARTS, 'tv' in sys.modules, len(a.problems()))")
    here = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as d:
        conf = Path(d) / 'conf'

        def run(text, before=''):
            conf.write_text(text)
            r = subprocess.run([sys.executable, '-B', '-c', before + ask], cwd=here, capture_output=True, text=True,
                               env={**os.environ, 'KONPUTER_CONF': str(conf)})
            assert r.returncode == 0, r.stderr[-400:]
            return r.stdout.strip()
        off = '[] False True True False False False False False '
        assert run('ADDON_TV=0\n') == off + '0', run('ADDON_TV=0\n')
        assert run('', "import sys; sys.modules['tv'] = None\n").startswith('[] False True True False False False False'), 'missing files must read as off'
        assert run('', "import sys; sys.modules['tv'] = None\n").endswith('1'), 'and be said once'
        if (here / 'tv.py').is_file():
            assert run('ADDON_TV=1\n') == "['tv'] True False False False True True True True 1", run('ADDON_TV=1\n')
            full = 'TV_KEY=x\nTV_MEDIA_URL=http://127.0.0.1:9\nTV_PROJECTOR=127.0.0.1:9\n'
            assert run(full).endswith('True 0'), run(full)
    assert on('persona', {}) and not on('persona', {'PERSONA_ENGINE': '0'})
    print('add-ons: on, off, missing ok')


if __name__ == '__main__':
    selftest()
