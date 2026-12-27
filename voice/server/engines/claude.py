"""Claude Code, one `claude -p` a turn. See __init__ for the shape."""
import json
import signal
import subprocess
import threading
import time


def command(binary, prompt, rules, permissions='', model='', effort='', sid='', side=False) -> list:
    """side: an aside beside the real chat: not saved, no permission mode of its own."""
    cmd = [binary, '-p', prompt, '--output-format', 'stream-json', '--verbose', '--include-partial-messages']
    if side:
        cmd += ['--no-session-persistence', '--append-system-prompt', rules]
    else:
        cmd += ['--permission-mode', permissions, '--append-system-prompt', rules]
    if model:
        cmd += ['--model', model]
    if effort:
        cmd += ['--effort', effort]
    if sid:
        cmd += ['--resume', sid]
    return cmd


def translate(ev: dict, helpers: dict) -> list:
    """One line of its stream as our events. helpers: the sub-agents out, {id: what}, kept by the caller."""
    et, out = ev.get('type'), []
    if et == 'rate_limit_event':
        out.append(('limits', ev.get('rate_limit_info') or {}))
    elif et == 'assistant':
        for blk in ev.get('message', {}).get('content', []) or []:
            if blk.get('type') != 'tool_use':
                continue
            name, inp = blk.get('name', 'tool'), blk.get('input') or {}
            if name == 'Task':                       # a sub-agent: pin it
                helpers[blk.get('id', '')] = inp.get('description', 'agent')
                out.append(('helper', blk.get('id', ''), inp.get('subagent_type', 'agent'), inp.get('description', 'working')))
            else:
                out.append(('tool', name, inp))
    elif et == 'user':
        for blk in ev.get('message', {}).get('content', []) or []:
            tid = blk.get('tool_use_id', '')
            if blk.get('type') == 'tool_result' and tid in helpers:
                out.append(('helper done', tid, helpers.pop(tid)))
    elif et == 'stream_event':
        d = ev.get('event', {}).get('delta', {})
        if d.get('type') == 'thinking_delta':
            out.append(('think', d.get('thinking') or d.get('text') or ''))
        if d.get('type') == 'text_delta':
            out.append(('words', d.get('text', '')))
    elif et == 'result':
        out.append(('result', ev.get('result') or '', ev.get('session_id')))
    return out


class Turn:
    def __init__(self, conf, folder, prompt, rules, sid='', side=False, permissions='', model='', effort='', thread=threading.Thread):
        self.sid = sid
        self.proc = subprocess.Popen(command(conf['CLAUDE_BIN'], prompt, rules, permissions, model, effort, sid, side), cwd=folder,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.lines = []
        self.reader = thread(target=lambda: self.lines.extend(iter(self.proc.stdout.readline, '')), daemon=True)
        self.reader.start()

    def events(self, limit: float):
        """On 'late' the process is left to finish into its own chat; we stop listening."""
        end, i, helpers = time.monotonic() + limit, 0, {}
        while True:
            if i >= len(self.lines):
                if not self.reader.is_alive():
                    if i >= len(self.lines):         # a last line may have come in between
                        return
                    continue
                if time.monotonic() > end:
                    yield ('late',)
                    return
                time.sleep(.05)
                continue
            line, i = self.lines[i], i + 1
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            yield from translate(ev, helpers)

    def finish(self) -> tuple:
        rc = self.proc.wait(timeout=5)
        if rc < 0 and -rc in (signal.SIGTERM, signal.SIGKILL):
            return 'cancelled', ''
        if rc == 0:
            return 'ok', ''
        err = (self.proc.stderr.read() or '')[:200]
        return ('lost' if self.sid and ('resume' in err.lower() or 'session' in err.lower()) else 'failed'), err


def selftest():
    c = command('claude', 'hi', 'R', 'plan', 'opus', 'high', 'abc')
    assert c[:3] == ['claude', '-p', 'hi'] and c[7:] == ['--permission-mode', 'plan', '--append-system-prompt', 'R', '--model', 'opus', '--effort', 'high', '--resume', 'abc'], c
    assert '--no-session-persistence' in command('claude', 'hi', 'R', 'plan', side=True) and '--permission-mode' not in command('claude', 'hi', 'R', 'plan', side=True)
    h = {}
    use = lambda n, i, **k: {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': i, 'name': n, 'input': k}]}}  # noqa: E731
    assert translate(use('Task', 'a', description='Look'), h) == [('helper', 'a', 'agent', 'Look')] and translate(use('Read', 'r', file_path='x'), h) == [('tool', 'Read', {'file_path': 'x'})]
    back = {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'a'}]}}
    assert translate(back, h) == [('helper done', 'a', 'Look')] and translate(back, h) == [] and translate({'type': 'new thing'}, h) == []
