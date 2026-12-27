"""A loosely worded file request -> one file action, chosen by the local model.

The fixed phrasings in notes.py stay first (instant, exact). When none of them matches but the
words are about files, the model picks an action and a target from a closed list, constrained to
a JSON schema; the server turns that into the exact phrasing and notes.py does the work, with
its own bounds. The model never touches a file and cannot name an action that is not here.
"""
import json
import re
import urllib.request

ACTIONS = ('browse', 'find', 'open', 'show', 'summarize', 'rename', 'delete', 'restore', 'create',
           'add', 'write', 'none')
SCHEMA = {'type': 'object', 'required': ['action', 'target', 'to'],
          'properties': {'action': {'type': 'string', 'enum': list(ACTIONS)},
                         'target': {'type': 'string'}, 'to': {'type': 'string'}}}

# only words that make a file request plausible are worth a model call
HINT = re.compile(r'\b(?:files?|notes?|lists?|folders?|director(?:y|ies)|browser|explorer|documents?|show|open|read|'
                  r'rename|delete|remove|trash|get rid|find|where|bring back|restore|write|wrote|jot|pull up|bring up|'
                  r'look at|see|summari[sz]e|called)\b', re.I)

SYS = """You turn what a person said into one file action for a file window. Reply with JSON only.
Actions:
browse = open the file window (target: a folder name, or empty)
find = where is a file or folder; point at it
open = open a file
show = put a whole note on screen
summarize = tell them what a note says
rename = rename a note (target: old name, to: new name)
delete = delete a note
restore = bring back a deleted note
create = make a new empty note or list (target: its name)
add = add an item to a note (target: the note, to: the item)
write = write a new note about a topic (target: the topic)
none = anything else: chatting, questions, work on code or the app, settings, dials
target is a file or folder name from the list below, or "it" for the one just talked about, or empty.
When unsure, answer none.

Examples:
"oh show me in the files" -> {"action":"browse","target":"","to":""}
"can I see where my shopping stuff is" -> {"action":"find","target":"shopping","to":""}
"what did I put in the shopping one" -> {"action":"summarize","target":"shopping","to":""}
"bring the recipes one up on screen" -> {"action":"open","target":"recipes","to":""}
"I want to have a look at my garden note" -> {"action":"open","target":"garden","to":""}
"what files have we got in here" -> {"action":"browse","target":"","to":""}
"get rid of that" -> {"action":"delete","target":"it","to":""}
"call the shopping note groceries instead" -> {"action":"rename","target":"shopping","to":"groceries"}
"why is the app so slow" -> {"action":"none","target":"","to":""}
"""


def shortlist(text: str, names: list, n: int = 12) -> list:
    """The names worth showing the model: those sharing a word start with what was said first,
    then the rest in order, n in all. A small model copies and confuses what it is given, so it
    is given only what could be the answer (session 25: code trims, the model picks)."""
    words = {w[:4] for w in re.findall(r'[a-z0-9]+', text.lower()) if len(w) > 2}
    def hit(name):
        return any(w[:4] in words for w in re.findall(r'[a-z0-9]+', name.lower()) if len(w) > 2)
    first = [x for x in names if hit(x)]
    return (first + [x for x in names if x not in first])[:n]


def classify(text: str, names: list, url: str, model: str, timeout: float = 25.0, trim: bool = False):   # trim off: s25 bench, it pulled 1.7b to a wrong delete
    """{'action','target','to'} from the local model, or None when it cannot be asked."""
    system = SYS + '\nFiles and folders: ' + ', '.join(shortlist(text, names) if trim else names[:60])
    body = {'model': model, 'stream': False, 'format': SCHEMA,
            'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': text}],
            'options': {'temperature': 0, 'num_thread': 4, 'num_ctx': 4096, 'num_predict': 60}}
    if model.startswith('qwen3'):
        body['think'] = False
    req = urllib.request.Request(url.rstrip('/') + '/api/chat', json.dumps(body).encode(),
                                 {'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            got = json.loads(json.load(r)['message']['content'])
    except (OSError, ValueError, KeyError):
        return None
    if not isinstance(got, dict) or got.get('action') not in ACTIONS:
        return None
    return {k: str(got.get(k) or '').strip()[:80] for k in ('action', 'target', 'to')}


def phrase(c: dict) -> str:
    """The exact wording notes.py understands for a classified request, '' for none."""
    a, t, to = c['action'], c['target'], c['to']
    t = re.sub(r'\.md$', '', t.rsplit('/', 1)[-1]) if a not in ('open', 'find') else t.rsplit('/', 1)[-1]
    if a == 'browse':
        return f'list the files in {t}' if t and t != 'it' else 'show me the files'
    if not t:
        return ''
    if a in ('rename', 'add') and not to:
        return ''
    return {'find': f'where is {t}', 'open': f'open {t}', 'show': f'show me {t}', 'summarize': f'read me {t}',
            'rename': f'rename {t} to {to}', 'delete': f'delete {t}', 'restore': f'bring back {t}',
            'create': f'make a list called {t}', 'add': f'add {to} to {t}',
            'write': f'write a note about {t}'}.get(a, '')


# words that ask for a note to be made or grown, where a request starts: the model's guess alone
# must not create one out of a misheard remark
_MAKE = re.compile(r"(?:^|[.!?]\s+)(?:(?:so|and|all right|alright|okay|ok|now|yeah|yes|well|please|hey|also|let'?s|can you|could you|"
                   r"will you|i want you to|i want to|we need to)\b[\s,.]*)*(?:make|create|new|start|write|jot|draft|add|put)\b", re.I)


def allowed(said: str, phrased: str) -> bool:
    """May this classified phrasing run? Creating or adding needs the person to have asked."""
    if phrased.startswith(('make a list', 'write a note', 'add ')):
        return bool(_MAKE.search((said or '').strip().replace('\u2019', "'")))
    return True


def names(project_dir) -> list:
    """Note names first, then the top folders and context files: what a target can be."""
    from pathlib import Path
    root = Path(project_dir)
    notes_ = sorted(p.stem for p in (root / 'notes').glob('*.md'))
    folders = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith('.'))
    ctx = sorted(p.stem for p in (root / 'context').glob('*.md'))
    return notes_ + folders + ctx
