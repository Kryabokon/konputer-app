"""Where everything lives: the only file that knows. The server and the tools ask it, nothing else builds a path to
a file outside its own folder.

  paths.py          every name and its place, one per line
  paths.py --sh     the same for a shell tool:  eval "$(python3 .../paths.py --sh)"; then $KP_CONF, $KP_STATE, $KP_PORT ...

Each of these can be moved with an environment variable: KONPUTER_CONF (or the older COMMS_CONF), KONPUTER_STATE,
KONPUTER_SHARE, KONPUTER_PROJECTS, KONPUTER_CLAUDE, KONPUTER_DIGEST. Standard library only, and importing it
changes nothing on disk: safety.py and the shell tools start with it.
"""
import os
import re
import shlex
import sys
from pathlib import Path


def expand(p) -> str:
    """A path as someone typed it, with ~ filled in."""
    return os.path.expanduser(str(p))


def _at(default, *names) -> Path:
    """The first of these environment variables that is set and not empty, else the default."""
    return Path(expand(next((os.environ[n] for n in names if os.environ.get(n)), default)))


HOME = Path(expand('~'))

# the code, from this file's own place
SERVER = Path(__file__).resolve().parent
VOICE = SERVER.parent
REPO = VOICE.parent
APP = VOICE / 'app'
PERSONA = VOICE / 'persona'
TOOLS = VOICE / 'tools'
APK = VOICE / 'dist' / 'konputer.apk'

# settings, what konputer remembers, what it downloaded, the projects, Claude Code's own folder
CONF = _at(HOME / '.claude' / 'comms.conf', 'KONPUTER_CONF', 'COMMS_CONF')
STATE = _at(_at(HOME / '.local' / 'state', 'XDG_STATE_HOME') / 'comms', 'KONPUTER_STATE')
SHARE = _at(HOME / '.local' / 'share' / 'comms', 'KONPUTER_SHARE')
PROJECTS = _at(HOME / '.config' / 'tmux-projects.conf', 'KONPUTER_PROJECTS')
CLAUDE = _at(HOME / '.claude', 'KONPUTER_CLAUDE')

# inside those
SAFETY = _at(STATE / 'safety', 'SAFETY_STATE')
HOME_DOOR = _at(STATE / 'home-door', 'HOMEDOOR_DIR')
HF = STATE / 'hf'                                  # the speech models faster-whisper downloads
VENV = SHARE / 'venv'
VENV_PY = VENV / 'bin' / 'python'
MODELS = SHARE / 'models'
VOICES = SHARE / 'voices'
SESSIONS = CLAUDE / 'projects'                     # Claude Code's transcripts, one folder per project
STATUSLINE = CLAUDE / 'statusline-command.sh'
MUSTER_HISTORY = CLAUDE / 'skills' / 'muster-feed' / 'muster-history.py'

# konputer's neighbours: other programs decide these, so XDG_STATE_HOME does not move them
DIGEST = _at(HOME / '.local' / 'state' / 'digest', 'KONPUTER_DIGEST')
MUSTER = HOME / '.local' / 'state' / 'muster'
CACHE = _at(HOME / '.cache', 'XDG_CACHE_HOME')
STATUS_CACHE = CACHE / 'claude-status'             # written by the desk's statusline script
CLAUDE_TASKS = Path(f'/tmp/claude-{os.getuid()}')  # output of Claude Code's background commands
HOME_PROJECT = HOME / 'konputer'                   # where turns go before a project is chosen

# programs
BIN = HOME / '.local' / 'bin'
CLAUDE_BIN = BIN / 'claude'
TMUX_UP = BIN / 'tmux-projects-up'
BUN = BIN / 'bun'
NODE = HOME / '.local' / 'node' / 'bin' / 'node'
CHROME = HOME / '.local' / 'share' / 'chrome-test'
DICT = Path('/usr/share/dict/words')

# addresses, when the settings file does not say
PORT = '8445'
HOME_DOOR_PORT = '8446'
LOCAL_URL = 'http://127.0.0.1:11434'


def short(text) -> str:
    """A path or a command as a person reads it: the home folder is ~."""
    return str(text).replace(str(HOME), '~')


def read_conf(path: Path = None) -> dict:
    """The settings file as {name: value}, {} when there is none."""
    path, conf = path or CONF, {}
    if path.is_file():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, v = line.split('=', 1)
                conf[k.strip()] = os.path.expandvars(
                    v.strip().strip('"').strip("'").replace('$HOME', str(HOME)))
    return conf


def port() -> int:
    """The server's own port on this machine."""
    m = re.match(r'\d+', read_conf().get('COMMS_PORT', ''))
    return int(m.group() if m else PORT)


def home_door_port() -> int:
    return int(os.environ.get('HOMEDOOR_PORT') or read_conf().get('HOMEDOOR_PORT') or HOME_DOOR_PORT)


def local_url() -> str:
    """Where the local models answer."""
    return (read_conf().get('LOCAL_URL') or LOCAL_URL).rstrip('/')


def table() -> dict:
    """Every place by name, REPO, CONF and STATE first, then the addresses in use. Never a value that is a secret."""
    places = {k: v for k, v in globals().items() if k.isupper() and isinstance(v, Path)}
    first = {k: places[k] for k in ('REPO', 'CONF', 'STATE', 'SHARE', 'PROJECTS', 'CLAUDE')}
    return {**first, **places, 'PORT': port(), 'HOME_DOOR_PORT': home_door_port(), 'LOCAL_URL': local_url()}


def selftest():
    """Each variable moves its own place and what is inside it, in a fresh process."""
    import subprocess
    import tempfile

    def ask(**env):
        r = subprocess.run([sys.executable, '-B', __file__, '--sh'], capture_output=True, text=True, check=True,
                           cwd='/', env={'HOME': '/h', 'PATH': os.environ.get('PATH', ''), **env})
        return dict(x.split('=', 1) for x in shlex.split(r.stdout))
    d = ask()
    assert d['KP_CONF'] == '/h/.claude/comms.conf' and d['KP_STATE'] == '/h/.local/state/comms', d
    assert d['KP_SHARE'] == '/h/.local/share/comms' and d['KP_PROJECTS'] == '/h/.config/tmux-projects.conf', d
    assert d['KP_CLAUDE'] == '/h/.claude' and d['KP_REPO'] == str(REPO) and d['KP_PORT'] == PORT, d
    assert ask(COMMS_CONF='/a')['KP_CONF'] == '/a' and ask(COMMS_CONF='/a', KONPUTER_CONF='~/b')['KP_CONF'] == '/h/b'
    assert ask(XDG_STATE_HOME='/x')['KP_STATE'] == '/x/comms' and ask(KONPUTER_STATE='')['KP_STATE'] == d['KP_STATE']
    m = ask(XDG_STATE_HOME='/x', KONPUTER_STATE='/s p', KONPUTER_SHARE='/v', KONPUTER_CLAUDE='/c', KONPUTER_PROJECTS='/p')
    assert m['KP_SAFETY'] == '/s p/safety' and m['KP_VENV_PY'] == '/v/venv/bin/python', m
    assert m['KP_SESSIONS'] == '/c/projects' and m['KP_PROJECTS'] == '/p' and m['KP_DIGEST'] == d['KP_DIGEST'], m
    with tempfile.TemporaryDirectory() as t:
        f = Path(t) / 'conf'
        f.write_text('# x\nCOMMS_TOKEN=hidden-word\nCOMMS_PORT="9001"\nLOCAL_URL=http://127.0.0.1:9/\nTMUX_CONF="$HOME/p"\n')
        got = ask(KONPUTER_CONF=str(f))
        assert got['KP_PORT'] == '9001' and got['KP_LOCAL_URL'] == 'http://127.0.0.1:9', got
        assert 'hidden-word' not in str(got), 'a secret reached the shell'
        assert read_conf(f)['TMUX_CONF'] == f'{HOME}/p'
    print('paths: defaults, moves and settings ok')


if __name__ == '__main__':
    if '--selftest' in sys.argv or 'selftest' in sys.argv:
        selftest()
    elif '--sh' in sys.argv:
        for k, v in table().items():
            print(f'KP_{k}={shlex.quote(str(v))}')
    else:
        for k, v in table().items():
            print(f'{k:<15} {v}')
