"""A small tool loop for the cloud models (Gemini, Groq): read, edit and run, so the backup can
keep developing the app when Claude's limit is gone (session 20).

The model never touches anything itself. It asks for a tool, this module checks the ask against
the jail and the safety protocols, runs it, and hands the result back, a few rounds at most.

  chat(messages, tools) -> assistant message dict   (injected: cloud.chat in the server, a stub in tests)

Rules, none of them up to the model:
  - every path is resolved and must stay inside the project root; secrets are unreadable;
  - the safety protocols (safety.py) decide whether the app may change: engaged and not granted
    means the write is refused with a message that says so; a granted write is checkpointed first;
  - run_command has no network, no sudo, no push, no service control, a timeout and a size cap;
  - the loop has a step cap and a wall-clock cap.
"""
import json
import re
import subprocess
import time
from pathlib import Path

import paths
import safety

MAX_STEPS = 14
MAX_SECONDS = 240
READ_CAP = 20000
OUT_CAP = 6000
CMD_TIMEOUT = 90

TOOLS = [
    {'type': 'function', 'function': {
        'name': 'read_file', 'description': 'Read a text file in the project. Returns numbered lines.',
        'parameters': {'type': 'object', 'properties': {
            'path': {'type': 'string', 'description': 'path relative to the project root'},
            'start': {'type': 'integer', 'description': 'first line, 1-based (default 1)'},
            'lines': {'type': 'integer', 'description': 'how many lines (default 200)'}},
            'required': ['path']}}},
    {'type': 'function', 'function': {
        'name': 'edit_file', 'description': 'Replace one exact piece of text in a file with new text. '
        'old must appear exactly once.',
        'parameters': {'type': 'object', 'properties': {
            'path': {'type': 'string'}, 'old': {'type': 'string'}, 'new': {'type': 'string'}},
            'required': ['path', 'old', 'new']}}},
    {'type': 'function', 'function': {
        'name': 'write_file', 'description': 'Create a file, or replace one completely.',
        'parameters': {'type': 'object', 'properties': {
            'path': {'type': 'string'}, 'content': {'type': 'string'}}, 'required': ['path', 'content']}}},
    {'type': 'function', 'function': {
        'name': 'run_command', 'description': 'Run a shell command in the project root (ls, grep, git '
        'status or diff, tests, python3 -m py_compile). No network, no sudo, no git push.',
        'parameters': {'type': 'object', 'properties': {'command': {'type': 'string'}},
                       'required': ['command']}}},
]

SYSTEM_NOTE = (
    'You can use tools: read_file, edit_file, write_file and run_command, in the project directory. '
    'Look before you change: read the file, make the smallest edit that works, then run the checks the '
    'project names (for this app: bash -n on shell, python3 -m py_compile, the selftest). '
    'If a tool says the safety protocols are engaged, stop and tell the human to say Make it so; never '
    'try another way round it. If a tool says a check failed, fix it or say plainly that you could not. '
    'When you are done, say what you changed and what you did not verify, in at most four short sentences.')

# paths and names a model never reads or writes
_SECRET = re.compile(r'(?:^|/)(?:\.env[^/]*|keys\.json|id_rsa[^/]*|id_ed25519[^/]*|\.ssh|\.gnupg|'
                     r'\.netrc|credentials[^/]*|comms\.conf|\.git/config)(?:/|$)|\.pem$|\.key$', re.I)
_MOVED = '|'.join(re.escape(str(p)) for p in (paths.STATE, paths.SESSIONS, paths.CONF))      # private wherever they were put
_STATE = re.compile(r'\.local/state/comms|\.claude/projects|\.claude\.json|' + _MOVED)
# commands refused outright: reach out, escalate, push, run services, or sidestep the protocols
_BAD_CMD = re.compile(
    r'\b(?:sudo|su|ssh|scp|sftp|rsync|curl|wget|nc|ncat|telnet|ftp|dd|mkfs|shutdown|reboot|poweroff|'
    r'systemctl|systemd-run|kill|killall|pkill|crontab|chown)\b'
    r'|\bchmod\s+-R|\bgit\s+(?:push|remote|config|credential)\b|\brm\s+-\w*r\w*f?\s+(?:/|~|\$HOME|\*)'
    r'|\|\s*(?:ba)?sh\b|keys\.json|\.ssh|\.env\b|\.local/state/comms|\.claude/projects'
    r'|\bpip\s+install|\bnpm\s+install|' + _MOVED, re.I)


class Refused(Exception):
    pass


def _resolve(root: Path, p: str) -> Path:
    if not isinstance(p, str) or not p.strip():
        raise Refused('give a path')
    q = Path(paths.expand(p))
    q = (q if q.is_absolute() else root / q).resolve()
    try:
        rel = q.relative_to(root.resolve())
    except ValueError:
        raise Refused('that path is outside the project')
    if _SECRET.search(str(rel)) or _STATE.search(str(q)):
        raise Refused('that file is private; it is never read or written here')
    return q


def _guard_write(path: Path):
    """The safety protocols decide whether the app may change; a permitted change is checkpointed."""
    if safety.protected(str(path)):
        if safety.engaged() and not safety.granted():
            raise Refused('The safety protocols are engaged: this changes the app. Ask the human to say '
                          '"Make it so", then try again.')
        safety.checkpoint()


def _clip(s: str, cap: int) -> str:
    return s if len(s) <= cap else s[:cap // 2] + f'\n... [{len(s) - cap} characters cut] ...\n' + s[-cap // 2:]


def read_file(root, path, start=1, lines=200):
    q = _resolve(root, path)
    if not q.is_file():
        raise Refused('no such file')
    data = q.read_bytes()
    if b'\0' in data[:2000]:
        raise Refused('not a text file')
    rows = data.decode('utf-8', 'replace').splitlines()
    a = max(1, int(start or 1)) - 1
    n = max(1, min(int(lines or 200), 600))
    out = '\n'.join(f'{i + 1}\t{l}' for i, l in enumerate(rows[a:a + n], start=a))
    tail = f'\n[{len(rows)} lines in all]' if a + n < len(rows) else ''
    return _clip(out, READ_CAP) + tail


def edit_file(root, path, old, new):
    q = _resolve(root, path)
    if not q.is_file():
        raise Refused('no such file')
    text = q.read_text()
    if not old:
        raise Refused('old is empty')
    n = text.count(old)
    if n != 1:
        raise Refused('old text appears %d times; it must appear exactly once' % n)
    _guard_write(q)
    q.write_text(text.replace(old, new, 1))
    return f'edited {q.relative_to(root.resolve())}'


def write_file(root, path, content):
    q = _resolve(root, path)
    _guard_write(q)
    q.parent.mkdir(parents=True, exist_ok=True)
    q.write_text(content)
    return f'wrote {q.relative_to(root.resolve())} ({len(content)} characters)'


def run_command(root, command):
    cmd = str(command or '').strip()
    if not cmd:
        raise Refused('give a command')
    if _BAD_CMD.search(cmd) or safety.bash_self(cmd):
        raise Refused('that command is not allowed here')
    if safety.bash_touches(cmd):
        if safety.engaged() and not safety.granted():
            raise Refused('The safety protocols are engaged: that command changes the app. Ask the human to '
                          'say "Make it so", then try again.')
        safety.checkpoint()
    try:
        r = subprocess.run(['bash', '-c', cmd], cwd=str(root), capture_output=True, text=True,
                           timeout=CMD_TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return f'timed out after {CMD_TIMEOUT} s'
    out = (r.stdout or '') + (r.stderr or '')
    return _clip(out.strip() or '(no output)', OUT_CAP) + (f'\n[exit {r.returncode}]' if r.returncode else '')


_DISPATCH = {'read_file': read_file, 'edit_file': edit_file, 'write_file': write_file,
             'run_command': run_command}


def execute(root, name, args) -> str:
    """One tool call -> the text the model sees. Never raises: a refusal is a result."""
    fn = _DISPATCH.get(name)
    if not fn:
        return f'error: no tool called {name}'
    try:
        return fn(Path(root), **{k: v for k, v in (args or {}).items()})
    except Refused as e:
        return f'refused: {e}'
    except TypeError as e:
        return f'error: bad arguments ({e})'
    except OSError as e:
        return f'error: {e.__class__.__name__}'


def run(chat, messages, root, on_step=lambda name, args, result: None,
        max_steps=MAX_STEPS, max_seconds=MAX_SECONDS):
    """The loop. messages: the conversation so far (system, context, user). chat(messages, TOOLS)
    returns the assistant message. -> (final_text, [(tool, args, result)...]). A turn that changed
    the app is settled by the caller (safety.settle)."""
    msgs = list(messages)
    log = []
    t0 = time.time()
    for _ in range(max_steps):
        if time.time() - t0 > max_seconds:
            return 'I ran out of time before finishing; check git diff for what was changed.', log
        m = chat(msgs, TOOLS)
        calls = m.get('tool_calls') or []
        msgs.append({**{k: v for k, v in m.items() if k in ('content', 'tool_calls')}, 'role': 'assistant'})
        if not calls:
            return (m.get('content') or '').strip(), log
        for c in calls:
            f = c.get('function') or {}
            name = f.get('name', '')
            try:
                args = json.loads(f.get('arguments') or '{}')
            except ValueError:
                args = {}
            result = execute(root, name, args)
            log.append((name, args, result))
            on_step(name, args, result)
            msgs.append({'role': 'tool', 'tool_call_id': c.get('id', ''), 'name': name, 'content': result})
    return 'I stopped after the step limit; check git diff for what was changed.', log


def selftest():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / 'a.txt').write_text('one\ntwo\nthree\n')
        (root / '.env').write_text('SECRET=1')
        assert 'two' in read_file(root, 'a.txt', 2, 1)
        assert execute(root, 'read_file', {'path': '../x'}).startswith('refused')
        assert execute(root, 'read_file', {'path': '.env'}).startswith('refused')
        assert execute(root, 'run_command', {'command': 'curl http://x'}).startswith('refused')
        assert execute(root, 'run_command', {'command': 'git push'}).startswith('refused')
        assert execute(root, 'run_command', {'command': 'cat .env'}).startswith('refused')
        assert 'wrote b.txt' in execute(root, 'write_file', {'path': 'b.txt', 'content': 'hi'})
        assert execute(root, 'edit_file', {'path': 'a.txt', 'old': 'two', 'new': '2'}).startswith('edited')
        assert 'appears 0 times' in execute(root, 'edit_file', {'path': 'a.txt', 'old': 'zzz', 'new': 'y'})
        assert 'hi' in execute(root, 'run_command', {'command': 'cat b.txt'})
        script = iter([
            {'role': 'assistant', 'content': '', 'tool_calls': [{'id': '1', 'function': {
                'name': 'read_file', 'arguments': '{"path": "a.txt"}'}}]},
            {'role': 'assistant', 'content': 'done'}])
        text, log = run(lambda m, t: next(script), [{'role': 'user', 'content': 'x'}], root)
        assert text == 'done' and log[0][0] == 'read_file' and 'three' in log[0][2]
        loop = {'role': 'assistant', 'content': '', 'tool_calls': [{'id': '1', 'function': {
            'name': 'run_command', 'arguments': '{"command": "true"}'}}]}
        text, log = run(lambda m, t: loop, [], root, max_steps=3)
        assert len(log) == 3 and 'step limit' in text
    return 'agentloop ok'


if __name__ == '__main__':
    print(selftest())
