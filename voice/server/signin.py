"""Signing in to Claude Code from the phone (session 35): a thin skin over `claude auth login`, never a login of our own.

start() runs it and hands back the address it prints, code() passes on the code the page gives, state() asks `claude auth status`.
The code goes straight to that program: it is never a message, so it reaches no chat, log or model. One sign-in at a time.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time

URL = re.compile(r'https://(?:[a-z0-9-]+\.)*(?:claude\.ai|claude\.com|anthropic\.com)/[^\s\x07\x1b\]"\']+')
LIVES = 600                      # seconds an unfinished sign-in is kept
_LOCK = threading.Lock()
_NOW = {'proc': None, 'out': '', 'at': 0.0}
_STATE = {'at': 0.0, 'on': None}


def _env() -> dict:
    """No browser opens at the computer: whoever asked is holding a phone."""
    env = {k: v for k, v in os.environ.items() if k not in ('DISPLAY', 'WAYLAND_DISPLAY')}
    return {**env, 'BROWSER': '/bin/true'}


def _read(proc):
    try:
        while True:
            b = os.read(proc.stdout.fileno(), 4096)
            if not b:
                break
            if _NOW['proc'] is proc:
                _NOW['out'] = (_NOW['out'] + b.decode(errors='replace'))[-20000:]
    except (OSError, ValueError):
        pass


def _stop():
    p, _NOW['proc'] = _NOW['proc'], None
    if p and p.poll() is None:
        p.kill()
    if p:
        p.wait()


def _expire(proc):
    time.sleep(LIVES)
    with _LOCK:
        if _NOW['proc'] is proc:
            _stop()


def start(claude: str, wait: float = 12) -> dict:
    with _LOCK:
        _stop()
        _NOW.update(out='', at=time.time())
        try:
            p = subprocess.Popen([claude, 'auth', 'login'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=_env())
        except OSError:
            return {'error': 'Claude Code is not installed on this computer.'}
        _NOW['proc'] = p
        threading.Thread(target=_read, args=(p,), daemon=True).start()
        threading.Thread(target=_expire, args=(p,), daemon=True).start()
        end = time.monotonic() + wait
        while time.monotonic() < end:
            m = URL.search(_NOW['out'])
            if m:
                return {'url': m.group(0)}
            if p.poll() is not None:
                break
            time.sleep(0.1)
        _stop()
        return {'error': 'Claude Code gave no sign-in page. Try again.'}


def code(text: str, wait: float = 30) -> dict:
    text = (text or '').strip()
    if not re.fullmatch(r'[\x21-\x7e]{4,2000}', text):
        return {'error': 'That does not look like the code. Copy it again from the page.'}
    with _LOCK:
        p = _NOW['proc']
        if not p or p.poll() is not None:
            return {'error': 'This sign-in is over. Start again.', 'over': True}
        try:
            p.stdin.write((text + '\n').encode())
            p.stdin.flush()
            ok = p.wait(wait) == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        _stop()
        _STATE['at'] = 0.0
        return {'on': True} if ok else {'error': 'Claude did not take that code. Start again for a new one.', 'over': True}


def state(claude: str) -> dict:
    """{'on': signed in or not}. Asked at most every five seconds."""
    if time.monotonic() - _STATE['at'] > 5 or _STATE['on'] is None:
        try:
            r = subprocess.run([claude, 'auth', 'status'], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
            _STATE['on'] = bool(json.loads(r.stdout).get('loggedIn'))
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            _STATE['on'] = False
        _STATE['at'] = time.monotonic()
    return {'on': _STATE['on']}


ASKED = re.compile(r'^\W*(?:(?:please|let me|i want to|i need to|how do i)\s+)?(?:sign|log)\s?in\s+(?:to|with)\s+(?:claude|cloud)(?:\s+code)?(?:\s+again)?\W*$', re.I)


def selftest():
    import tempfile
    from pathlib import Path
    assert ASKED.match('Sign in to Claude.') and ASKED.match('log in to claude again') and not ASKED.match('the log in to claude is broken')
    with tempfile.TemporaryDirectory() as d:
        fake = Path(d, 'claude')
        fake.write_text('#!/bin/sh\n[ "$2" = status ] && { echo "{\\"loggedIn\\": true}"; exit; }\n'
                        'printf "visit:\\n\\033]8;;https://claude.ai/oauth/authorize?a=1\\007https://claude.ai/oauth/authorize?a=1\\033]8;;\\007\\n"\n'
                        'read c; [ "$c" = good#1 ]\n')
        fake.chmod(0o755)
        assert code('good#1')['over']                       # nothing was started
        assert start(str(fake)) == {'url': 'https://claude.ai/oauth/authorize?a=1'}
        assert 'over' not in code('two words')              # a slip keeps the sign-in open
        assert code('good#1') == {'on': True} and code('good#1')['over']
        start(str(fake))
        assert code('bad#1')['over'] and state(str(fake)) == {'on': True}
        assert 'error' in start(str(Path(d, 'gone')))
    print('signin: page, code and state ok')


if __name__ == '__main__' and '--selftest' in sys.argv:
    selftest()
