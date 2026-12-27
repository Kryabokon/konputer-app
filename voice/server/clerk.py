"""The clerk: loose words -> one direct command, chosen by the local model from a closed list.

Every direct command the server already answers with no model is one entry here (notes/direct-
commands.md is the human-readable list). The local model never answers and never acts: it returns
one command id and up to two arguments, constrained to a JSON schema, or "pass". The server turns
that into the exact phrasing its fixed verbs already understand and runs it through them, so the
clerk can do nothing the fixed verbs cannot. Anything unclear is a pass, and a pass goes to Claude.

Not wired into the turn yet (notes/handover.md, step 4): bench it first, voice/tools/bench-clerk.py.
"""
import json
import re
import urllib.request

import hooks

MODELS = ('opus', 'sonnet', 'haiku', 'fable')
EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
ROUTERS = {'local first': 'local first', 'local only': 'local only', 'claude only': 'claude only',
           'relay': 'relay mode', 'no ai': 'no ai mode'}
DIALS = ('humor', 'directness', 'detail', 'warmth', 'initiative', 'persistence', 'casual', 'local', 'updates')

# id: (phrase template, what it does, for the model). {a} and {b} are the two arguments.
COMMANDS = {
    'next':        ("what's the next objective", 'the next objective, the plan'),
    'claude':      ("what's claude doing", 'what Claude is working on right now'),
    'git':         ("what's uncommitted or unpushed", 'git state: uncommitted, unpushed work'),
    'checks':      ("what's left to check on phone", 'open phone checks'),
    'health':      ('are the services healthy', 'are the servers and services up'),
    'usage':       ('how much usage is left', 'Claude usage left, when the limit resets'),
    'model':       ('use {a}', 'switch the Claude model; a = ' + ' | '.join(MODELS)),
    'effort':      ('effort {a}', 'set thinking effort; a = ' + ' | '.join(EFFORTS)),
    'router':      ('{a}', 'who answers; a = ' + ' | '.join(ROUTERS)),
    'dials':       ('show me the dials', 'show the personality dials and settings'),
    'dial':        ('{a} {b}', 'set a personality dial; a = ' + ' | '.join(DIALS) + ', b = 0 to 100'),
    'project':     ('switch to {a}', 'go to another project; a = a project name'),
    'skills':      ('show me the skills', 'the skills window'),
    'files':       ('show me the files', 'the file window'),
    'open':        ('open {a}', 'open a note or file; a = its name'),
    'tour':        ('show me around', 'a tour of the app'),
    'where':       ('where is the {a}', 'point at a part of the app; a = its name'),
    'animations':  ('show me the animations', 'the animations list'),
    'notes':       ('list my notes', 'list the notes'),
    'newlist':     ('make a list called {a}', 'create a new list; a = its name'),
    'add':         ('add {a} to {b}', 'add an item to a list; a = item, b = list'),
    'remove':      ('take {a} off {b}', 'remove an item from a list; a = item, b = list'),
    'show':        ('show me {a}', 'put a whole note on screen; a = its name'),
    'timer':       ('set a timer for {a}', 'a timer; a = how long, like five minutes'),
    'stop':        ('stop', 'stop talking, cancel what is running'),
    'panel':       ('open {a}', 'open a panel; a = ' + ' | '.join(sorted(hooks.PANELS))),
    'close':       ('close {a}', 'close a panel; a = ' + ' | '.join(sorted(hooks.PANELS))),
    'switch':      ('turn {b} {a}', 'turn an app setting on or off; a = ' + ' | '.join(sorted(hooks.SWITCHES))
                    + ', b = on | off'),
    'colour':      ('set {a} to {b}', 'a colour; a = screen colour | chat colour, b = the colour'),
    'volume':      ('set volume to {a}', 'speech volume; a = 0 to 100'),
    'highlight':   ('highlight the {a}', 'light up a part of the app; a = its name'),
    'commands':    ('show commands', 'the list of direct commands'),
}
# never chosen by the clerk: they end a session or drop data, and stay exact words or a finger
NOT_CLERK = ('clear the session', 'shut down', 'screen off', 'forget token', 'delete')

SCHEMA = {'type': 'object', 'required': ['cmd', 'a', 'b'],
          'properties': {'cmd': {'type': 'string', 'enum': ['pass'] + list(COMMANDS)},
                         'a': {'type': 'string'}, 'b': {'type': 'string'}}}

SYS = ("You pick which app command a person's words ask for. Reply with JSON only: "
       '{"cmd": id, "a": arg, "b": arg}. Commands:\n'
       + '\n'.join(f'{k} = {v[1]}' for k, v in COMMANDS.items())
       + "\npass = anything else: a question to think about, work on code or the app, a remark, "
       "an opinion, chatting, or more than one thing at once. When unsure, pass.\n"
       "Examples:\n"
       '"can you crank the humour up all the way" -> {"cmd":"dial","a":"humor","b":"100"}\n'
       '"kill the animations" -> {"cmd":"switch","a":"animations","b":"off"}\n'
       '"anything I forgot to push" -> {"cmd":"git","a":"","b":""}\n'
       '"take me over to greenhouse" -> {"cmd":"project","a":"greenhouse","b":""}\n'
       '"the boot sound is too quiet" -> {"cmd":"pass","a":"","b":""}\n'
       '"why is the reply so slow" -> {"cmd":"pass","a":"","b":""}\n')


def _num(x: str):
    m = re.search(r'\d{1,3}', x or '')
    return str(min(100, int(m.group()))) if m else ''


def phrase(c: dict, projects=()) -> str:
    """The exact wording the fixed verbs understand, or '' when the pick does not check out."""
    cmd, a, b = c.get('cmd'), (c.get('a') or '').strip().lower(), (c.get('b') or '').strip().lower()
    if cmd not in COMMANDS:
        return ''
    if cmd == 'model' and a not in MODELS:
        return ''
    if cmd == 'effort' and a not in EFFORTS:
        return ''
    if cmd == 'router':
        return ROUTERS.get(a, '')
    if cmd == 'dial':
        b = _num(b)
        if a == 'humour':
            a = 'humor'
        if a not in DIALS or not b:
            return ''
    if cmd == 'project' and a not in [p.lower() for p in projects]:
        return ''
    if cmd in ('panel', 'close') and a not in hooks.PANELS:
        return ''
    if cmd == 'switch' and (a not in hooks.SWITCHES or b not in ('on', 'off')):
        return ''
    if cmd == 'colour':
        a = a.replace('color', 'colour')
        if a not in ('screen colour', 'chat colour') or b not in hooks.SETTERS[a][1]:
            return ''
    if cmd == 'volume':
        a = _num(a)
    tpl = COMMANDS[cmd][0]
    if ('{a}' in tpl and not a) or ('{b}' in tpl and not b):
        return ''
    out = tpl.format(a=a, b=b)
    return '' if any(w in out for w in NOT_CLERK) else out


def choose(text: str, url: str, model: str, timeout: float = 25.0):
    """{'cmd','a','b'} from the local model, or None when it cannot be asked."""
    body = {'model': model, 'stream': False, 'format': SCHEMA,
            'messages': [{'role': 'system', 'content': SYS}, {'role': 'user', 'content': text}],
            'options': {'temperature': 0, 'num_thread': 4, 'num_ctx': 4096, 'num_predict': 50}}
    if model.startswith('qwen3'):
        body['think'] = False
    req = urllib.request.Request(url.rstrip('/') + '/api/chat', json.dumps(body).encode(),
                                 {'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            got = json.loads(json.load(r)['message']['content'])
    except (OSError, ValueError, KeyError):
        return None
    if not isinstance(got, dict) or got.get('cmd') not in SCHEMA['properties']['cmd']['enum']:
        return None
    return {k: str(got.get(k) or '')[:60] for k in ('cmd', 'a', 'b')}


def selftest():
    assert phrase({'cmd': 'dial', 'a': 'humour', 'b': 'all the way to 100'}) == 'humor 100'
    assert phrase({'cmd': 'switch', 'a': 'animations', 'b': 'off'}) == 'turn off animations'
    assert phrase({'cmd': 'model', 'a': 'gpt'}) == ''
    assert phrase({'cmd': 'project', 'a': 'greenhouse'}, ['greenhouse']) == 'switch to greenhouse'
    assert phrase({'cmd': 'project', 'a': 'nowhere'}, ['greenhouse']) == ''
    assert phrase({'cmd': 'colour', 'a': 'screen color', 'b': 'green'}) == 'set screen colour to green'
    assert phrase({'cmd': 'pass'}) == ''
    assert len(SYS) < 6000, len(SYS)
    print('clerk: ok')


if __name__ == '__main__':
    selftest()
