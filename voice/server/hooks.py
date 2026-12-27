"""App hooks: what a spoken or typed command may do to the app, with no model at all.

A whole utterance such as "open settings", "turn off animations" or "set screen colour to green"
becomes one hook the phone runs on the real control. This is the rigid core any model builds on:
a closed list of actions and controls, and some controls only a finger may press.
named() finds the parts of the app a message talks about, so a reply can light them up.
"""
import re

# only a tap does these: they end a session, drop a credential or change the project list
LOCKED = ('wrapGo', 'wrapClear', 'forgetTok', 'pasteTok', 'projNew', 'dyn:retire-project')
PANELS = {'settings': 'sheet', 'project settings': 'projSheet', 'picker': 'pickerPanel', 'projects': 'pickerPanel', 'project list': 'pickerPanel',
          'activity': 'agentPanel', 'agents': 'agentPanel'}
SWITCHES = {'sound': 'muteBtn', 'speak replies': 'volume', 'speech': 'volume', 'keyboard': 'optTermKbd',
            'cozy': 'optNoise', 'cozy noise': 'optNoise', 'background noise': 'optNoise', 'noise': 'optNoise', 'animations': 'optAnim',
            'animation': 'optAnim', 'terminal keyboard': 'optTermKbd'}
SETTERS = {'screen colour': ('crtColor', ('amber', 'green', 'white', 'eink')),
           'chat colour': ('chatColor', ('amber', 'green', 'white', 'black')),
           'volume': ('volume', None)}
PRESS = {'gear': 'gear', 'settings gear': 'gear', 'project name': 'projBtn', 'activity bar': 'botBtn',
         'mute': 'muteBtn', 'paperclip': 'clip', 'shut down button': 'wrapBtn',
         'power button': 'wrapBtn', 'commands button': 'cmdBtn', 'close settings': 'sheetClose', 'shut down': 'wrapGo',
         'screen off': 'wrapClear', 'forget token': 'forgetTok'}
# single words plain enough to mean the part of the app, not the thing in general
_PLAIN = {'paperclip': 'clip', 'gear': 'gear', 'animations': 'optAnim', 'volume': 'volume', 'mute': 'muteBtn',
          'chirp': 'chirpSel', 'meters': 'statusline', 'composer': 'composer'}

_LEAD = re.compile(r'^(?:(?:computer|konputer|hey|okay|ok|so|now|please|can you|could you|would you)\s+)+')
_END = re.compile(r'\s+(?:please|now|for me)$')


def _plain(text: str) -> str:
    t = re.sub(r'[^a-z0-9 ]+', ' ', (text or '').lower().replace('e-ink', 'eink'))
    t = re.sub(r'\bcolor\b', 'colour', ' '.join(t.split()))
    return _END.sub('', _LEAD.sub('', re.sub(r'\bcosy\b', 'cozy', t)))


def _name(t: str) -> str:
    t = re.sub(r'^(?:the|my|this)\s+', '', t.strip())
    return re.sub(r'\s+(?:button|switch|toggle|setting|settings sheet|sheet|panel|menu)$', '', t) or t


def _hook(do: str, ident: str, say: str, value: str = '') -> dict:
    if ident in LOCKED:
        return {'do': 'show', 'id': ident, 'value': '', 'say': f'That one is yours to tap. [[show:{ident}]]'}
    return {'do': do, 'id': ident, 'value': value, 'say': say}


def verb(text: str):
    """-> {'do', 'id', 'value', 'say'} for a whole app command, else None."""
    t = _plain(text)
    if not t or len(t.split()) > 9:
        return None
    m = re.fullmatch(r'(?:(?:set|change|switch) (?:the )?)?chirps? (?:to )?(?:the )?(drive|hard drive|half|half and half|floppy|off|on)', t)
    if m:                                         # said while driving: three sounds to choose from (v490)
        value = {'hard drive': 'drive', 'half and half': 'half'}.get(m.group(1), m.group(1))
        return _hook('set', 'chirpSel', f'Chirp {value}.', value)
    m = re.fullmatch(r'(cozy noise|cozy|background noise|noise) (on|off)', t)
    if m:
        t = f'turn {m.group(2)} {m.group(1)}'
    m = re.fullmatch(r'(?:turn|switch) (on|off) (.+)|(?:turn|switch) (.+) (on|off)|(enable|disable) (.+)', t)
    if m:
        state = m.group(1) or m.group(4) or ('on' if m.group(5) == 'enable' else 'off')
        what = _name(m.group(2) or m.group(3) or m.group(6))
        if what == 'chirp':
            return _hook('set', 'chirpSel', f'Chirp {state}.', state)
        ident = SWITCHES.get(what)
        return ident and _hook('switch', ident, f'{what.capitalize()} {state}. [[show:{ident}]]', state)
    m = re.fullmatch(r'(?:set|change) (?:the )?(screen colour|chat colour|volume) to (.+?)(?: percent)?', t) \
        or re.fullmatch(r'make the (screen|chat) (\w+)', t)
    if m:
        what = m.group(1) if m.group(1) in SETTERS else m.group(1) + ' colour'
        ident, values = SETTERS[what]
        value = m.group(2).replace(' ', '')
        if (values and value not in values) or (not values and not (value.isdigit() and int(value) <= 100)):
            return None
        return _hook('set', ident, f'{what.capitalize()} set to {value}.' + ('' if ident == 'chatColor' else f' [[show:{ident}]]'), value)
    m = re.fullmatch(r'(open|close) (.+)', t)
    if m:
        what = _name(m.group(2))
        ident = PANELS.get(what)
        return ident and _hook(m.group(1), ident, f'{"Opening" if m.group(1) == "open" else "Closing"} {what}.')
    m = re.fullmatch(r'(?:press|tap|click|hit) (.+)', t)
    if m:
        what = re.sub(r'^(?:the|my)\s+', '', m.group(1))
        ident = PRESS.get(what) or PRESS.get(_name(what))
        return ident and _hook('press', ident, f'Pressed the {_name(what)}.')
    return None


_COMMANDS = re.compile(r'(?:(?:show|open|list|see|give)(?: me)? (?:all )?(?:the |of the )?(?:direct |app |voice )?commands(?: list)?|'
                       r'(?:what are|what re) (?:all )?(?:the )?(?:direct )?commands|(?:direct |the )?commands(?: list)?|'
                       r'list of (?:all )?(?:the )?commands|what can i say)')


def commands_ask(text: str) -> bool:
    """"Show commands": the phrases that work with no model, which nothing on screen lists."""
    return bool(_COMMANDS.fullmatch(_plain(text)))


def named(text: str, elements: list, limit: int = 2) -> list:
    """The ids of the app parts a message names: a name of two words or more, or a plain one."""
    t = f' {_plain(text)} '
    found = []
    for e in elements:
        for n in [e.get('name')] + list(e.get('aliases') or []):
            w = _plain(re.sub(r'\(.*?\)', ' ', str(n or '')))
            at = t.find(f' {w} ') if len(w.split()) > 1 else -1
            if at >= 0:
                found.append((at, -len(w), e['id']))
    for word, ident in _PLAIN.items():
        at = t.find(f' {word} ')
        if at >= 0:
            found.append((at, -len(word), ident))
    out = []
    for _, _, ident in sorted(found):
        if ident not in out:
            out.append(ident)
    return out[:limit]


def selftest():
    for q, want in (('Turn off animations.', ('switch', 'optAnim', 'off')),
                    ('can you turn the sound on', ('switch', 'muteBtn', 'on')),
                    ('enable terminal keyboard', ('switch', 'optTermKbd', 'on')),
                    ('set screen color to green', ('set', 'crtColor', 'green')),
                    ('make the screen e-ink', ('set', 'crtColor', 'eink')),
                    ('Chirp floppy.', ('set', 'chirpSel', 'floppy')), ('switch the chirp to half and half', ('set', 'chirpSel', 'half')),
                    ('turn off the chirp', ('set', 'chirpSel', 'off')), ('chirp drive please', ('set', 'chirpSel', 'drive')),
                    ('turn off speech', ('switch', 'volume', 'off')), ('Cozy on.', ('switch', 'optNoise', 'on')), ('background noise off', ('switch', 'optNoise', 'off')), ('turn off the cosy noise', ('switch', 'optNoise', 'off')),
                    ('set the volume to 40 percent', ('set', 'volume', '40')),
                    ('open settings', ('open', 'sheet', '')), ('open project settings', ('open', 'projSheet', '')), ('close the activity panel', ('close', 'agentPanel', '')),
                    ('press the gear', ('press', 'gear', '')), ('tap screen off', ('show', 'wrapClear', '')),
                    ('press shut down', ('show', 'wrapGo', ''))):
        h = verb(q)
        assert h and (h['do'], h['id'], h['value']) == want, (q, h)
    for q in ('turn off the lights', 'open the shopping list', 'set the volume to loud', 'make the screen better',
              'we should turn off animations when the phone is slow and old', 'close the session', 'press on'):
        assert not verb(q), (q, verb(q))
    for q in ('Show commands.', 'show me all the commands', 'list the commands', 'what can I say?', 'commands'):
        assert commands_ask(q), q
    assert not commands_ask('commit the commands') and not commands_ask('show me the files')
    els = [{'id': 'optAnim', 'name': 'animations switch', 'aliases': []}, {'id': 'log', 'name': 'chat', 'aliases': []},
           {'id': 'wrapBtn', 'name': 'shut down button', 'aliases': []}]
    assert named('what does the shut down button do', els) == ['wrapBtn']
    assert named('are the animations on', els) == ['optAnim'] and named('lets chat about it', els) == []
    print('hooks: app commands and named parts ok')
