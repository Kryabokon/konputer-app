"""The clerk without a language model: a tiny word-and-letter classifier picks the command, plain
code takes the arguments out of the words said, and clerk.phrase checks them. It trains from the
phrases below (plus this machine's own voice log, as things that must pass) in about a second on
any CPU, and answers in about a millisecond. Not wired into the turn: bench it first,
voice/tools/bench-clerk.py picker.

An argument must be found in the words said, and a remark never reaches the classifier.
"""
import re
import zlib
from pathlib import Path

import numpy as np

import clerk
import hooks
import paths

DIM = 4096
SURE = 0.55                      # below this the best pick is a pass
LOG = paths.STATE / 'turns.log'

COLOURS = ('amber', 'green', 'white', 'eink', 'cyan', 'blue', 'magenta', 'auto', 'screen')
_NUMS = {'zero': 0, 'ten': 10, 'twenty': 20, 'thirty': 30, 'forty': 40, 'fifty': 50, 'sixty': 60,
         'seventy': 70, 'eighty': 80, 'ninety': 90, 'hundred': 100}

# command -> how people ask for it ('|' separated). <p> project, <m> model, <n> number, <d> dial
TRAIN = {
    'next': "what's next|what is the next step|what's the plan|what should I work on now|what are we doing next|"
            "next objective please|remind me what comes next|where do I pick up|what's on deck|what's first today",
    'claude': "what's claude doing|what is claude working on|is claude still busy|has claude finished|"
              "is claude done yet|what's claude up to|how far along is claude|is claude idle|claude status|is claude working",
    'git': "what's uncommitted|anything unpushed|is there anything to commit|did we push|are my changes pushed|"
           "git status|what haven't I committed|is the repo clean|anything not saved to git|what's waiting to be pushed",
    'checks': "what's left to check on the phone|open phone checks|what do I still need to test|phone checklist|"
              "which checks are open|what should I verify on my phone|untested things on the phone|remaining checks|what needs testing",
    'health': "are the services healthy|are the servers up|health check|is everything running|are services ok|"
              "is the server alive|check service health|is anything down|is the system ok|are the models up",
    'usage': "how much usage is left|when does my limit reset|how much quota remains|usage please|"
             "how close am I to the limit|how much have I used this week|what's left of my five hour limit|"
             "claude usage|am I running out of tokens|how much of the plan is used",
    'model': "use <m>|switch to <m>|change the model to <m>|go with <m>|I'll take <m>|put claude on <m>|"
             "<m> please|move to <m>|swap to <m> model|run this on <m>",
    'effort': "effort high|effort low|set effort to max|think harder|think really hard|use more effort|"
              "go low effort|medium effort|crank up the thinking|extra high effort|think deeper on this",
    'router': "relay mode|local first|local only|claude only|dictation mode|no ai mode|switch to relay|"
              "go local first|send everything to claude only|start dictating|stay local only|turn on relay mode",
    'dials': "show me the dials|personality dials|show the sliders|open the personality settings|let me adjust the dials|"
             "I want to see the sliders|bring up the dials|where I tune personality|show personality",
    'dial': "<d> <n>|set <d> to <n>|more <d> make it <n>|turn <d> down to <n>|turn <d> up to <n>|<d> all the way up|"
            "<d> to zero|max out the <d>|put <d> at <n>|crank <d> to maximum|dial <d> down to <n>|no <d> at all, zero",
    'project': "switch to <p>|go to <p>|open the <p> project|take me to <p>|work on <p> now|jump to <p>|"
               "project <p>|move over to <p>|let me see <p>|change project to <p>",
    'skills': "show me the skills|list skills|what skills are there|which skills do I have|skills window|"
              "open the skill list|what can the skills do|show local skills|show global skills",
    'files': "show me the files|open the file browser|browse files|let me see the files|file window|"
             "show the project folder|list the files|pull up files|open the file explorer",
    'open': "open the roadmap note|open readme|open ideas|open the handover file|open my shopping note|"
            "open the rulebook|open that todo file|open decisions",
    'tour': "show me around|give me a tour|walk me through the app|tour of the app|what's on this screen|"
            "app tour please|explain the screen to me|show me the layout",
    'where': "where is the gear|where's the paperclip|where do I find the volume|where is the talk button|"
             "where's the mute button|where are the meters|find the power button|where is the speaker icon",
    'animations': "show me the animations|play the animations|test the animations|animation list|demo the animations|"
                  "let me see the effects|run the animation demo",
    'notes': "list my notes|what notes are there|show my notes list|which notes do I have|my notes please|"
             "what lists have I made|list all notes",
    'newlist': "make a list called chores|create a list called books|new list for travel|start a list for gifts|"
               "make me a packing list|create a new list named tools|begin a shopping list",
    'add': "add milk to groceries|put batteries on the shopping list|add call mom to chores|stick tape on the tools list|"
           "write down apples on groceries|add this book to reading|put sunscreen on the packing list",
    'remove': "take milk off groceries|remove batteries from shopping|delete eggs from the groceries list|"
              "cross off laundry from chores|scratch apples from groceries|take tape off the tools list",
    'show': "show me the groceries list|read me the chores note|show the roadmap|display my packing list|"
            "put the shopping note on screen|show me ideas",
    'timer': "set a timer for five minutes|timer for <n> seconds|start a <n> minute timer|remind me in <n> minutes|"
             "wake me in one hour|count down two minutes|ping me in <n> minutes",
    'stop': "stop|cancel|never mind|be quiet|shut up|enough|hush|stop talking|quiet please|cancel that",
    'panel': "open settings|open the picker|open the activity panel|bring up settings|show the agent panel|"
             "open the project picker|open the sheet",
    'close': "close settings|close the picker|close the activity panel|dismiss the settings|hide the agent panel|"
             "close that sheet|shut the picker",
    'switch': "turn off animations|turn on animations|disable the chirp|enable the chirp|mute the sound|sound on|"
              "turn the keyboard off|switch on speak replies|animations off|stop the chirping|turn sound back on",
    'colour': "set screen colour to green|make the screen amber|chat colour blue|make the chat magenta|"
              "screen white please|turn the screen cyan|change chat color to green|go e-ink screen",
    'volume': "set volume to <n>|volume <n>|volume to <n> percent|make it <n> percent loud|turn the volume to <n>|"
              "volume at <n>",
    'highlight': "highlight the gear|light up the talk button|point at the mute button|highlight the meters|"
                 "flash the paperclip|show me by highlighting send",
    'commands': "show commands|what commands are there|list the commands|what can I say|which words work|"
                "help me with voice commands|command list",
}
PASS = """yes|no|yeah|okay|sure|thanks|that's great|looks good|not quite|try again|go ahead|do it|sounds right
it doesn't work|it looks wrong|that is too slow|the colour looks off|this feels clunky|the button is too small
I think we should change it|maybe we can improve that|we need a better way|I want it to be faster
can you fix the bug|please add a feature|let's build the next part|make the header bigger|move that to the left
write a test for it|refactor the server|update the readme with this|remove the old code|commit this and push
why is it broken|why did that happen|how does the handover work|what do you think about this design
explain the architecture to me|tell me a joke|how are you|what is the capital of Spain|who wrote that
the timer sound is annoying|the volume slider is ugly|the settings page looks crowded|the dials are confusing
the tour is too long|the animations stutter|the file window is slow|my notes are a mess|the model is dumb
there should be a way to search|I like the green screen|I don't like this voice|that highlight is distracting
add a clock to the header|show errors in red instead|open source it later|stop the server from crashing
switch the layout around|close the gap between the buttons|use a different library for that
take a look at what I attached|have a look at this screenshot|something is off here|did you actually do it
draw me a picture|give me a diagram|summarise what we did today|plan the next release
delete the whole list|clear the session|shut down|forget the token|screen off
can we still do that|is that even possible|what would it cost|search the market for options"""

_FILLER = set('please can you could will computer konputer hey ok okay the a an my me i to of on in is are was it now just '
              'for with and do does we us our there any some this that these all be have has had how what whats'.split())


def _words(t: str) -> list:
    return [w for w in re.findall(r"[a-z0-9<>]+", t.replace("'", '')) if w]


def _known(masked: str, cmd: str, args: dict, projects) -> bool:
    """The words said must be ones this command is asked with, fillers, or part of an argument.
    One stray word is allowed in a longer sentence, never in a short one or when it would change
    who answers ("always return to local first" is talk, not a command)."""
    vocab = set(_words(_mask(TRAIN[cmd].replace('|', ' ').replace('<p>', 'xproj').replace('<m>', 'xmodel')
                             .replace('<n>', 'xnum').replace('<d>', 'xdial'), projects)))
    own = set(_words(_mask(f"{args['a']} {args['b']}", projects)))
    said = _words(masked)
    stray = sum(w not in vocab and w not in own and w not in _FILLER for w in said)
    return stray <= (1 if len(said) >= 5 and cmd != 'router' else 0)


_REMARK = re.compile(r"^(?:well|so|maybe|i think|i feel|it |it's|its |that |this |there |we |let'?s|lets|why|can we|"
                     r"could we|should|also|but|and also)\b|\b(?:instead|should|would be|seems?|looks? (?:like|weird|wrong))\b",
                     re.I)


def _norm(t: str) -> str:
    return ' '.join((t or '').replace('’', "'").lower().strip(' .!?').split())


def _mask(t: str, projects) -> str:
    """Names and numbers become one token, so the shape is learned, not the value."""
    t = _norm(t)
    for p in sorted(projects, key=len, reverse=True):
        t = re.sub(rf'\b{re.escape(p.lower())}\b', 'xproj', t)
    t = re.sub(rf'\b(?:{"|".join(clerk.MODELS)})\b', 'xmodel', t)
    t = re.sub(rf'\b(?:{"|".join(clerk.DIALS[:5])}|humour)\b', 'xdial', t)
    return re.sub(rf'\b(?:\d+|{"|".join(_NUMS)}|one|two|three|four|five)\b', 'xnum', t)


def _features(t: str) -> np.ndarray:
    v = np.zeros(DIM, np.float32)
    ws = t.split()
    grams = ['w:' + w for w in ws] + ['b:' + a + ' ' + b for a, b in zip(['^'] + ws, ws)]
    for w in ws:
        p = f'<{w}>'
        grams += [p[i:i + n] for n in (3, 4) for i in range(len(p) - n + 1)]
    for g in grams:
        v[zlib.crc32(g.encode()) % DIM] += 3.0 if g[:2] in ('w:', 'b:') else 1.0
    n = np.linalg.norm(v)
    return v / n if n else v


def log_passes(skip=()) -> list:
    """What was really said and went to Claude: more of what must pass."""
    try:
        text = LOG.read_text(errors='replace')
    except OSError:
        return []
    seen = {_norm(s) for s in skip}
    got = re.findall(r"kind=desk .*? t=['\"](.*?)['\"]\s*$", text, re.M)
    return [g for g in dict.fromkeys(got) if len(g.split()) >= 4 and _norm(g) not in seen][-300:]


def train(projects, skip=()):
    """-> (labels, weights). `skip`: sentences kept out of training (the bench's own)."""
    labels = ['pass'] + list(TRAIN)
    rows, ys = [], []
    for k, cmd in enumerate(TRAIN, 1):
        for s in TRAIN[cmd].split('|'):
            rows.append(s.replace('<p>', 'xproj').replace('<m>', 'xmodel').replace('<n>', 'xnum')
                        .replace('<d>', 'xdial'))
            ys.append(k)
    passes = [x for line in PASS.splitlines() for x in line.split('|')] + log_passes(skip)
    rows += passes
    ys += [0] * len(passes)
    x = np.stack([_features(_mask(r, projects)) for r in rows])
    y = np.array(ys)
    counts = np.bincount(y, minlength=len(labels))
    sw = (1.0 / counts[y]).astype(np.float32)
    sw[y == 0] *= 6                                  # a remark taken for a command is the costly mistake
    sw /= sw.sum()
    onehot = np.eye(len(labels), dtype=np.float32)[y]
    w = np.zeros((DIM, len(labels)), np.float32)
    m = np.zeros_like(w)
    for _ in range(350):
        z = x @ w
        z -= z.max(1, keepdims=True)
        p = np.exp(z)
        p /= p.sum(1, keepdims=True)
        m = 0.9 * m - 6.0 * (x.T @ ((p - onehot) * sw[:, None]) + 1e-4 * w)
        w += m
    return labels, w


def _number(t: str) -> str:
    if re.search(r'\b(?:all the way up|max(?:imum)?|full)\b', t):
        return '100'
    if re.search(r'\b(?:all the way down|zero|none|off)\b', t):
        return '0'
    m = re.search(r'\b\d{1,3}\b', t)
    if m:
        return m.group()
    return next((str(v) for k, v in _NUMS.items() if re.search(rf'\b{k}\b', t)), '')


def _first(t: str, options) -> str:
    return next((o for o in sorted(options, key=len, reverse=True) if re.search(rf'\b{re.escape(o)}\b', t)), '')


def _after(t: str, pat: str) -> str:
    m = re.search(pat, t)
    return re.sub(r'^(?:the|a|an|my)\s+|\s+(?:list|note|file|please)$', '', m.group(1).strip()) if m else ''


def arguments(cmd: str, said: str, projects) -> dict:
    """The arguments, taken from the words said and from nowhere else."""
    t, a, b = _norm(said).replace('color', 'colour'), '', ''
    if cmd == 'model':
        a = _first(t, clerk.MODELS)
    elif cmd == 'effort':
        a = 'xhigh' if 'extra high' in t else _first(t, clerk.EFFORTS) or \
            ('high' if re.search(r'\b(?:hard|harder|deeper|more)\b', t) else '')
    elif cmd == 'router':
        a = 'relay' if 'relay' in t else 'no ai' if re.search(r'dictat|no a\.?i', t) else \
            _first(t, ('local first', 'local only', 'claude only'))
    elif cmd == 'dial':
        a, b = _first(t, clerk.DIALS + ('humour',)), _number(t)
    elif cmd == 'project':
        a = _first(t, [p.lower() for p in projects])
    elif cmd in ('open', 'show'):
        a = _after(t, r'\b(?:open|show(?: me)?|read me|display|put)\s+(.+?)(?: on (?:the )?screen)?$')
    elif cmd == 'newlist':
        a = _after(t, r'\b(?:called|named|list for)\s+(.+)$') or _after(t, r'\b(?:a|an)\s+(\w+) list\b')
    elif cmd in ('add', 'remove'):
        m = re.search(r'\b(?:add|put|stick|write down|remove|delete|take|cross off|scratch)\s+(.+?)\s+'
                      r'(?:to|on|onto|from|off)\s+(.+)$', t) or \
            re.search(r'\b(?:take)\s+(.+?)\s+off\s+(.+)$', t)
        if m:
            a, b = m.group(1), re.sub(r'^(?:the|my)\s+|\s+list$', '', m.group(2))
    elif cmd == 'timer':
        m = re.search(r'\b((?:\d+|an?|one|two|three|four|five|ten|fifteen|twenty|thirty)\s+(?:second|minute|hour)s?)\b', t)
        a = m.group(1) if m else ''
    elif cmd in ('where', 'highlight'):
        a = _after(t, r"\b(?:where(?:'s| is| are)(?: do i find)?|where do i find|find|highlight|light up|point at|flash)\s+(.+)$")
    elif cmd in ('panel', 'close'):
        a = _first(t, hooks.PANELS)
    elif cmd == 'switch':
        a = _first(t, hooks.SWITCHES)
        b = 'off' if re.search(r'\b(?:off|kill|disable|mute|stop|no more)\b', t) else \
            'on' if re.search(r'\b(?:on|enable|back)\b', t) else ''
    elif cmd == 'colour':
        a = 'chat colour' if 'chat' in t else 'screen colour' if 'screen' in t else ''
        b = _first(t.replace('e-ink', 'eink'), [c for c in COLOURS if c != 'screen'])
    elif cmd == 'volume':
        a = _number(t)
    return {'cmd': cmd, 'a': a, 'b': b}


_MODEL = {}


def pick(said: str, projects=(), skip=()) -> str:
    """The phrase the fixed verbs should run, or '' for pass."""
    t = _norm(said)
    if not t or len(t.split()) > 12 or _REMARK.search(t):
        return ''
    key = (tuple(sorted(projects)), tuple(skip))
    if key not in _MODEL:
        _MODEL.clear()
        _MODEL[key] = train(projects, skip)
    labels, w = _MODEL[key]
    masked = _mask(t, projects)
    z = _features(masked) @ w
    p = np.exp(z - z.max())
    p /= p.sum()
    k = int(p.argmax())
    if k == 0 or p[k] < SURE:
        return ''
    args = arguments(labels[k], said, projects)
    if not _known(masked.replace('color', 'colour'), labels[k], args, projects):
        return ''
    return clerk.phrase(args, projects)


def selftest():
    projects = ['greenhouse', 'atlas']
    assert pick('switch to opus', projects) == 'use opus'
    assert pick('take me to atlas', projects) == 'switch to atlas'
    assert pick('set humor to 80', projects) == 'humor 80'
    assert pick('the boot sound is too quiet', projects) == ''
    assert pick('shut down', projects) == ''
    print('picker: ok')


def shadow_report(path=None):
    """The silent run so far: how many turns, and each one it would have taken as a command."""
    import json
    path = path or LOG.parent / 'picker-shadow.jsonl'
    try:
        rows = [json.loads(x) for x in Path(path).read_text().splitlines() if x.strip()]
    except (OSError, ValueError):
        rows = []
    hits = [r for r in rows if r.get('would')]
    print(f'{len(rows)} turns seen, {len(hits)} it would have run as a command')
    for r in hits:
        print(f"  {r['t']}  {r['said']!r} -> {r['would']}")


if __name__ == '__main__':
    import sys
    shadow_report() if '--shadow' in sys.argv else selftest()
