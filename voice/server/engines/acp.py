"""Any AI program that speaks the Agent Client Protocol (agentclientprotocol.com): JSON lines both ways, so its words come as they are
written and it can ask in the middle of a run. OpenCode is the first. See __init__ for the shape.

konputer always brings its own rules (OpenCode.setup): out of the box OpenCode read a file outside its folder without asking.
"""
import difflib
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time

ASK_LIMIT = 300                             # seconds a question waits; silence is a no
START_LIMIT = 30
BASE = ("You help with the files in one folder. You know nothing about it until you read it. For every question about the human's own things, "
        'first glob "*" to see all files, then read every file that could hold the answer. Say you do not know only after you have read them. '
        'Do only what was asked. ')                         # softer words made a 9B answer without looking in 4 of 12 tries
ASIDE = 'This is a quick aside: read if you need to, change nothing. '


class Ask:
    """A question that stops the run. answer() may come from any thread; the first one counts."""

    def __init__(self, key, title, body, reply):
        self.id, self.title, self.body, self.reply = str(key), title, body, reply
        self.said, self.lock = '', threading.Lock()

    def answer(self, what: str) -> bool:
        with self.lock:
            if self.said:
                return False
            self.said = 'allow' if what == 'allow' else 'reject'
        self.reply(self.said)
        return True


def as_tool(call: dict) -> tuple:
    """A tool call in the words the rest of konputer knows. () while it has no details yet."""
    kind, raw = call.get('kind') or '', call.get('rawInput') or {}
    if not isinstance(raw, dict) or not raw:
        return ()
    path = raw.get('path') or raw.get('filePath') or raw.get('file_path') or ''
    if raw.get('command'):
        return 'Bash', {'command': str(raw['command']), 'description': str(raw.get('description') or '')}
    if raw.get('url'):
        return 'WebFetch', {'url': str(raw['url'])}
    if raw.get('pattern'):
        return 'Grep', {'pattern': str(raw['pattern'])}
    if 'content' in raw and path:
        return 'Write', {'file_path': path, 'content': str(raw['content'])}
    if path and kind in ('edit', 'delete', 'move'):
        return 'Edit', {'file_path': path, 'old_string': str(raw.get('oldString') or raw.get('old_string') or ''), 'new_string': str(raw.get('newString') or raw.get('new_string') or '')}
    if path:
        return 'Read', {'file_path': path}
    return call.get('title') or 'tool', {}


def changes(call: dict, inp: dict) -> str:
    """What an edit takes out and puts in, line by line. A yes must never be to a file name alone."""
    pair = [(c.get('oldText') or '', c.get('newText') or '') for c in call.get('content') or [] if isinstance(c, dict) and c.get('type') == 'diff']
    pair = pair or [(inp['old_string'], inp['new_string'])]          # the file's whole lines where it sends them, else the bare words
    out = [x for old, new in pair for x in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm='', n=0) if x[:3] not in ('---', '+++') and x[:2] != '@@']
    return '\n'.join(f'{x[0]} {x[1:]}' for x in out) or 'It does not say what would change.'


class Turn:
    """setup(rules, side, model) -> (command, environment) is all another program has to bring."""

    MAY_ASK = ('Write', 'Edit', 'Bash')         # what may reach the human as a question; all else is a no at once

    def __init__(self, conf, folder, prompt, rules, sid='', side=False, permissions='', model='', effort='', thread=threading.Thread):
        self.conf, self.folder, self.prompt, self.sid, self.side = conf, str(folder), prompt, sid, side
        cmd, env = self.setup(rules, side)
        self.proc = subprocess.Popen(cmd, cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                     bufsize=1, start_new_session=True, env={**os.environ, **env})
        self.q, self.n, self.err, self.wlock = queue.Queue(), 0, [], threading.Lock()
        self.state, self.said_no, self.open, self.barred = ('failed', ''), False, None, ''
        thread(target=self._read, daemon=True).start()
        thread(target=lambda: self.err.extend(iter(self.proc.stderr.readline, '')), daemon=True).start()

    def setup(self, rules, side):
        raise NotImplementedError

    def _read(self):
        for line in iter(self.proc.stdout.readline, ''):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                self.q.put(d)
        self.q.put(None)

    def _send(self, o):
        try:
            with self.wlock:
                self.proc.stdin.write(json.dumps({'jsonrpc': '2.0', **o}) + '\n')
                self.proc.stdin.flush()
        except (OSError, ValueError):
            pass                                             # it is gone: the reader says so

    def _call(self, method, params) -> int:
        self.n += 1
        self._send({'id': self.n, 'method': method, 'params': params})
        return self.n

    def _wait(self, method, params, limit=START_LIMIT) -> dict:
        """A call before the prompt. What comes meanwhile, like the old chat played back, is not for the phone."""
        me, end = self._call(method, params), time.monotonic() + limit
        while time.monotonic() < end:
            try:
                d = self.q.get(timeout=.5)
            except queue.Empty:
                continue
            if d is None:
                raise EOFError
            if d.get('id') == me and 'method' not in d:
                return d
            self._unknown(d)
        raise TimeoutError(method)

    def _unknown(self, d):
        if 'method' in d and 'id' in d:                      # a request we do not serve must still get an answer
            self._send({'id': d['id'], 'error': {'code': -32601, 'message': 'not supported'}})

    def _ask(self, d) -> Ask:
        p = d.get('params') or {}
        call, options = p.get('toolCall') or {}, p.get('options') or []

        def reply(said):
            # once only: "always" is not konputer's to give
            o = next((x for x in options if x.get('kind') == said + '_once'), None)
            self.said_no = self.said_no or said == 'reject' or not o
            self._send({'id': d['id'], 'result': {'outcome': {'outcome': 'selected', 'optionId': o['optionId']} if o else {'outcome': 'cancelled'}}})
        tool = as_tool(call)
        title = {'Bash': 'Run this command?', 'Write': 'Write this file?', 'Edit': 'Change this file?'}.get(tool[0] if tool else '', 'Allow this?')
        body = (tool[1].get('command') or tool[1].get('file_path') if tool else '') or call.get('title') or ''
        if tool and tool[0] == 'Write':
            body += '\n\n' + tool[1]['content']
        if tool and tool[0] == 'Edit':
            body += '\n\n' + changes(call, tool[1])
        if not tool or tool[0] not in self.MAY_ASK:
            # the rules deny the rest, yet OpenCode still asked to remove a whole folder (its opencode_worktree_remove): never a card for that
            self.barred = str(call.get('title') or 'a tool')
            title = ''
        return Ask(f"{os.getpid()}-{self.proc.pid}-{d['id']}", title, body, reply)

    def events(self, limit: float):
        try:
            self._wait('initialize', {'protocolVersion': 1, 'clientInfo': {'name': 'konputer', 'version': '1'},
                                      'clientCapabilities': {'fs': {'readTextFile': False, 'writeTextFile': False}}})
            where = {'cwd': self.folder, 'mcpServers': []}
            if self.sid:
                if self._wait('session/load', {'sessionId': self.sid, **where}).get('error'):
                    self.state = 'lost', ''
                    return
            else:
                r = self._wait('session/new', where)
                self.sid = (r.get('result') or {}).get('sessionId') or ''
                if not self.sid:
                    self.state = 'failed', str((r.get('error') or {}).get('message') or 'it opened no chat')
                    return
        except (EOFError, TimeoutError):
            self.state = 'failed', self._why('it did not start')
            return
        me = self._call('session/prompt', {'sessionId': self.sid, 'prompt': [{'type': 'text', 'text': self.prompt}]})
        end, told, gap, spoke = time.monotonic() + limit, set(), False, False
        while True:
            try:
                d = self.q.get(timeout=.05)
            except queue.Empty:
                d = {}
            over = d is None or (d.get('id') == me and 'method' not in d)
            if self.open and (over or self.open.said or time.monotonic() > self.open.until):
                a, self.open = self.open, None
                a.answer('reject')
                end += time.monotonic() - a.since            # waiting for you is not the AI being slow
                yield ('asked', a)
            if d == {}:
                if not self.open and time.monotonic() > end:
                    threading.Thread(target=self._alone, args=(me,), daemon=True).start()
                    yield ('late',)
                    return
                continue
            if d is None:
                self.state = ('cancelled', '') if self._killed() else ('failed', self._why('it stopped'))
                return
            if d.get('id') == me and 'method' not in d:
                r = d.get('result') or {}
                if d.get('error'):
                    self.state = 'failed', str(d['error'].get('message') or '')[:200]
                    return
                self.state = ('refused' if self.said_no and r.get('stopReason') == 'cancelled' else 'cancelled' if r.get('stopReason') == 'cancelled' else 'ok'), self.barred
                yield ('result', '', self.sid)
                return
            if d.get('method') == 'session/request_permission':
                a = self._ask(d)
                if not a.title:
                    a.answer('reject')
                    continue
                self.open = a
                a.since, a.until = time.monotonic(), time.monotonic() + ASK_LIMIT
                yield ('ask', a)
            elif d.get('method') == 'session/update':
                u = (d.get('params') or {}).get('update') or {}
                k, text = u.get('sessionUpdate'), (u.get('content') or {}).get('text') if isinstance(u.get('content'), dict) else ''
                if k == 'agent_message_chunk' and text:
                    yield ('words', ('\n\n' if gap and spoke else '') + text)      # after a step it starts a new paragraph
                    gap, spoke = False, True
                elif k == 'agent_thought_chunk' and text:
                    yield ('think', text)
                elif k in ('tool_call', 'tool_call_update'):
                    gap, tid, tool = True, u.get('toolCallId'), as_tool(u)
                    if tool and tid not in told:
                        told.add(tid)
                        yield ('tool', *tool)
            else:
                self._unknown(d)

    def _alone(self, me):
        """Nobody listens any more: let it finish into its own chat, and say no to whatever it asks."""
        while True:
            d = self.q.get()
            if d is None or (d.get('id') == me and 'method' not in d):
                return self._close()
            if d.get('method') == 'session/request_permission':
                self._ask(d).answer('reject')
            else:
                self._unknown(d)

    def _killed(self) -> bool:
        try:
            return self.proc.wait(timeout=5) in (-signal.SIGTERM, -signal.SIGKILL, 128 + signal.SIGTERM, 128 + signal.SIGKILL)
        except subprocess.TimeoutExpired:
            return False

    def _why(self, else_) -> str:
        time.sleep(.1)
        return (re.sub(r'\x1b\[[0-9;]*m', '', ''.join(self.err[-3:])).strip() or else_)[:200]

    def _close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()

    def finish(self) -> tuple:
        if self.open:
            self.open.answer('reject')
        self._close()
        return self.state


def where(conf: dict) -> str:
    """The OpenCode program: the conf's, the one on the path, or where its own installer puts it. '' when there is none."""
    for c in (conf.get('OPENCODE_BIN'), shutil.which('opencode'), os.path.expanduser('~/.opencode/bin/opencode')):
        if c and (os.path.isfile(c) or c == '/x'):
            return c
    return ''


class OpenCode(Turn):
    def setup(self, rules, side):
        deny = 'deny' if side else 'ask'
        may = {'*': 'deny', 'read': 'allow', 'glob': 'allow', 'grep': 'allow', 'edit': deny, 'write': deny, 'shell': deny, 'bash': deny, 'external_directory': 'deny'}
        # a short prompt and few tools: its own are ten times the text, sent with every message
        own = {'default_agent': 'konputer', 'autoupdate': False, 'share': 'disabled', 'permission': may,
               'agent': {'konputer': {'mode': 'primary', 'prompt': BASE + (ASIDE if side else '') + rules, 'permission': may}}}
        return [where(self.conf) or 'opencode', 'acp'], {'OPENCODE_CONFIG_CONTENT': json.dumps(own)}


FAKE = r'''
import json, sys
def out(o): print(json.dumps({'jsonrpc': '2.0', **o}), flush=True)
def up(**u): out({'method': 'session/update', 'params': {'sessionId': 's1', 'update': u}})
say = lambda t: up(sessionUpdate='agent_message_chunk', content={'type': 'text', 'text': t})
for line in sys.stdin:
    d = json.loads(line); m = d.get('method')
    if m == 'initialize': out({'id': d['id'], 'result': {}})
    elif m == 'session/new': out({'id': d['id'], 'result': {'sessionId': 's1'}})
    elif m == 'session/load':
        say('old words')
        out({'id': d['id'], **({'result': {}} if d['params']['sessionId'] == 's1' else {'error': {'message': 'gone'}})})
    elif m == 'session/prompt':
        p, t = d['id'], d['params']['prompt'][0]['text']
        if t == 'die': sys.stderr.write('no key\n'); sys.exit(3)
        if t == 'hang': continue
        say('One. ')
        if t == 'remove':
            out({'id': 90, 'method': 'session/request_permission', 'params': {'toolCall': {'title': 'remove_folder', 'kind': 'other', 'rawInput': {'directory': '/x'}},
                 'options': [{'optionId': 'o', 'kind': 'allow_once'}, {'optionId': 'r', 'kind': 'reject_once'}]}})
        elif t == 'write':
            up(sessionUpdate='tool_call', toolCallId='t', title='write', kind='edit', status='pending', rawInput={})
            up(sessionUpdate='tool_call_update', toolCallId='t', kind='edit', status='in_progress', rawInput={'path': '/x/a.txt', 'content': 'hi'})
            out({'id': 90, 'method': 'session/request_permission', 'params': {'toolCall': {'title': 'a.txt', 'kind': 'edit', 'rawInput': {'path': '/x/a.txt', 'content': 'hi'}},
                 'options': [{'optionId': 'a', 'kind': 'allow_always'}, {'optionId': 'o', 'kind': 'allow_once'}, {'optionId': 'r', 'kind': 'reject_once'}]}})
        else: out({'id': p, 'result': {'stopReason': 'end_turn'}})
    elif d.get('id') == 90:
        o = d['result']['outcome']['optionId']
        if o == 'o': say('Made it.')
        out({'id': p, 'result': {'stopReason': 'end_turn' if o == 'o' else 'cancelled'}})
'''


def selftest():
    import sys
    global ASK_LIMIT

    class T(Turn):
        def setup(self, rules, side):
            return [sys.executable, '-c', FAKE], {}

    def run(prompt, reply=None, sid='', limit=8):
        t, got = T({}, '/', prompt, '', sid=sid), []
        for e in t.events(limit):
            got.append(e)
            if e[0] == 'ask' and reply:
                assert e[1].title == 'Write this file?' and e[1].body == '/x/a.txt\n\nhi', e[1].body
                assert e[1].answer(reply) and not e[1].answer('allow')
        return [e if e[0] not in ('ask', 'asked') else (e[0], e[1].said) for e in got], t if got and got[-1][0] == 'late' else t.finish()
    assert run('hi') == ([('words', 'One. '), ('result', '', 's1')], ('ok', '')), run('hi')
    assert run('hi', sid='s1')[0][0] == ('words', 'One. ') and run('hi', sid='s2') == ([], ('lost', ''))      # the old chat is not played to the phone
    got, state = run('write', 'allow')
    assert ('tool', 'Write', {'file_path': '/x/a.txt', 'content': 'hi'}) in got and ('words', '\n\nMade it.') in got and state == ('ok', ''), got
    got, state = run('write', 'reject')
    assert state == ('refused', '') and ('asked', 'reject') in got, got      # the card must go when the run ends on your no
    got, state = run('remove', 'allow')
    assert state == ('refused', 'remove_folder') and 'ask' not in [e[0] for e in got], got
    was, ASK_LIMIT = ASK_LIMIT, .2
    assert run('write')[1] == ('refused', ''), 'silence is a no'
    ASK_LIMIT = was
    assert run('die')[1] == ('failed', 'no key')
    got, t = run('hang', limit=.2)
    assert got == [('late',)]
    os.killpg(t.proc.pid, signal.SIGTERM)
    t = T({}, '/', 'hang', '')
    threading.Timer(.5, lambda: os.killpg(t.proc.pid, signal.SIGTERM)).start()
    assert list(t.events(8)) == [] and t.finish()[0] == 'cancelled'
    c, e = OpenCode.setup(type('X', (), {'conf': {'OPENCODE_BIN': '/x'}})(), 'R', True)
    may = json.loads(e['OPENCODE_CONFIG_CONTENT'])['agent']['konputer']['permission']
    assert c == ['/x', 'acp'] and may['edit'] == may['shell'] == may['external_directory'] == may['*'] == 'deny'
    e = as_tool({'kind': 'edit', 'rawInput': {'path': 'a', 'oldString': 'x\ny', 'newString': 'x\nz'}})[1]
    assert changes({}, e) == '- y\n+ z' and 'not say' in changes({}, {'old_string': '', 'new_string': ''})
    assert changes({'content': [{'type': 'diff', 'oldText': 'a', 'newText': 'b'}]}, {'old_string': '', 'new_string': ''}) == '- a\n+ b'
    assert as_tool({'kind': 'execute', 'rawInput': {'command': 'ls'}})[0] == 'Bash' and as_tool({'title': 'x'}) == ()
