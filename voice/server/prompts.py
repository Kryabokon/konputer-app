"""Claude Code's on-screen questions (folder trust, permission, multiple choice) as data, so the
phone can show them as buttons and answer them.

parse(screen)  -> None, or {'id', 'kind', 'title', 'body', 'cut', 'options', ...}
answer(...)    -> (ok, spoken sentence)

An answer is a real grant at the desk, so nothing is guessed:
- a prompt is recognised only from its own footer at the very bottom of the screen, with one
  cursor on one of its options; chat that merely quotes a prompt is not one;
- the phone names a prompt by the id of what it was shown; the screen is read again and the id
  must still match;
- the cursor is walked with the arrow keys, read back, and Enter is sent only when it sits on
  the chosen option of that same prompt. Number keys are never typed.

Screens in the selftest were captured from Claude Code 2.1.332; a new version may reword them,
and then a prompt shows as nothing (answer it at the keyboard), never as a wrong button.
"""
import hashlib
import re
import sys
import time

_RULE = re.compile(r'^\s*[─━▔]{10,}\s*$')                 # the solid line that opens a prompt box
_DASHED = re.compile(r'^[\s╌┄─━▔│╭╮╰╯]*$')
_NUM = re.compile(r'^\s*(❯)?\s*(\d{1,2})\.\s+(\S.*?)\s*$')
_PLAIN = re.compile(r'^(\s*)(❯)?(\s*)(\S.*?)\s*$')
_BOX = re.compile(r'^\s*│\s?|\s*│\s*$')
_CHECK = re.compile(r'^\[([ xX✔✓])\]\s*(.*)$')
_TYPED = re.compile(r'^(?:\[.\]\s*)?(?:type something|chat about this)', re.I)   # needs a keyboard
BODY_LINES, BODY_CHARS = 30, 1500
STEP, SETTLE = 0.12, 2.5


def _footer(lines: list):
    """(kind, number of lines it takes) from the last line(s) of the screen, else None. A narrow
    pane wraps the footer, so the last two lines are also read as one."""
    for n in (1, 2):
        if len(lines) < n:
            break
        tail = ' '.join(x.strip() for x in lines[-n:])
        if 'Esc to cancel' not in tail:
            continue
        if tail.startswith('Enter to confirm'):
            return 'menu', n
        if tail.startswith('Enter to select'):
            return 'question', n
        if tail.startswith('Esc to cancel') and 'Tab to amend' in tail:
            return 'permission', n
    return None


def _numbered(lines: list):
    """The 1..N list that ends the block: (options, index of option 1) or None."""
    found, extra, want = [], [], None
    for i in range(len(lines) - 1, -1, -1):
        m = _NUM.match(lines[i])
        if not m:
            if lines[i].strip() and not _DASHED.match(lines[i]) and lines[i].strip() not in ('Submit', '❯ Submit'):
                extra.append(lines[i].strip())
            if len(extra) > 8:
                return None
            continue
        n = int(m.group(2))
        if want is not None and n != want:
            return None
        found.append({'cursor': bool(m.group(1)), 'label': m.group(3), 'more': extra[::-1]})
        extra, want = [], n - 1
        if n == 1:
            return found[::-1], i
    return None


def _plain(lines: list):
    """Unnumbered choices (the trust question): the block of lines around the cursor."""
    at = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].lstrip().startswith('❯')), None)
    if at is None:
        return None
    lo = hi = at
    while lo > 0 and lines[lo - 1].strip():
        lo -= 1
    while hi + 1 < len(lines) and lines[hi + 1].strip():
        hi += 1
    if any(x.strip() for x in lines[hi + 1:]) or not 2 <= hi - lo + 1 <= 6:
        return None
    opts = []
    for x in lines[lo:hi + 1]:
        m = _PLAIN.match(x)
        opts.append({'cursor': bool(m.group(2)), 'label': m.group(4), 'more': []})
    return opts, lo


def parse(screen):
    if not screen:
        return None
    lines = [_BOX.sub('', x).rstrip() for x in screen.split('\n')]
    while lines and (not lines[-1].strip() or _DASHED.match(lines[-1])):
        lines.pop()
    foot = _footer(lines)
    if foot:
        kind, n = foot
        block = lines[:-n]
    elif lines and re.match(r'^\s*(?:❯)?\s*2\.\s+Cancel$', lines[-1]) \
            and any('Review your answers' in x for x in lines[-30:]):
        kind, block = 'submit', lines                        # the last step of a set of questions
    else:
        return None
    while block and (not block[-1].strip() or _DASHED.match(block[-1])):
        block = block[:-1]
    got = _numbered(block) or (_plain(block) if kind == 'menu' else None)
    if not got:
        return None
    opts, first = got
    if sum(o['cursor'] for o in opts) != 1 or len(opts) < 2:
        return None
    # what is being asked: from the box's top rule down to the first option
    top = next((i for i in range(first - 1, -1, -1) if _RULE.match(block[i])), None)
    cut = top is None
    head = block[max(0, first - BODY_LINES) if cut else top + 1:first]
    head = [x.strip() for x in head if x.strip() and not _DASHED.match(x)
            and not x.strip().startswith(('Tip:', '←'))]
    if len(head) > BODY_LINES:
        head, cut = head[-BODY_LINES:], True
    trust = any('trust' in x.lower() for x in head) and any('trust this folder' in o['label'].lower() for o in opts)
    if trust:
        kind = 'trust'
        folder = next((i for i, x in enumerate(head) if x.startswith(('/', '~'))), None)
        path = ''
        if folder is not None:
            for x in head[folder:]:
                if x.lower().startswith('quick safety'):
                    break
                path += x
        title, body = 'Trust this folder?', path
    elif kind == 'submit':
        title, body = 'Submit these answers?', '\n'.join(x for x in head if x != 'Review your answers')
    elif kind == 'question':
        title, body = ' '.join(head), ''
    else:
        title, body = (head[-1], '\n'.join(head[:-1])) if head else ('The desk is asking.', '')
    if len(body) > BODY_CHARS:
        body, cut = body[:BODY_CHARS], True
    multi = False
    out = []
    for i, o in enumerate(opts):
        label, desc, checked = o['label'], '', None
        m = _CHECK.match(label)
        if m:
            multi, checked, label = True, m.group(1) != ' ', m.group(2)
        if _TYPED.match(o['label']):
            continue
        if kind == 'question':
            desc = ' '.join(o['more'])
            if desc == label:
                desc = ''
        elif o['more']:                                       # a long option wrapped onto more lines
            label = ' '.join([label] + o['more'])
        out.append({'at': i, 'label': label, 'desc': desc, 'checked': checked})
    if not out:
        return None
    key = '\x1f'.join([kind, title, body] + [f"{o['label']}|{o['checked']}" for o in out])
    return {'id': hashlib.sha1(key.encode()).hexdigest()[:16], 'kind': kind, 'title': title, 'body': body,
            'cut': cut and kind in ('permission', 'menu'), 'options': out, 'multi': multi,
            'cursor': next(i for i, o in enumerate(opts) if o['cursor'])}


def _capture(pane, tmux):
    return parse(tmux('capture-pane', '-p', '-t', pane))


def answer(pane: str, pid: str, choice, tmux, sleep=time.sleep):
    """Pick option `choice` (its 'at' number) of prompt `pid` on `pane`, or 'next' to leave a
    tick-several question."""
    now = _capture(pane, tmux)
    if not now or now['id'] != pid:
        return False, 'That question is gone or has changed.'
    if choice == 'next':
        if not now['multi']:
            return False, 'There is nothing to move on from.'
        key = 'Right'
    else:
        picked = next((o for o in now['options'] if str(o['at']) == str(choice)), None)
        if not picked:
            return False, 'That is not one of the choices.'
        step = 'Down' if picked['at'] > now['cursor'] else 'Up'
        for _ in range(abs(picked['at'] - now['cursor'])):
            if tmux('send-keys', '-t', pane, step) is None:
                return False, 'I could not type into the desk.'
            sleep(STEP)
        for _ in range(8):                      # the screen redraws a moment after the key
            sleep(STEP)
            now = _capture(pane, tmux)
            if now and now['id'] == pid and now['cursor'] == picked['at']:
                break
        else:
            return False, 'The cursor did not land on that choice, so I pressed nothing more.'
        key = 'Enter'
    if tmux('send-keys', '-t', pane, key) is None:
        return False, 'I could not type into the desk.'
    for _ in range(int(SETTLE / STEP)):
        sleep(STEP)
        after = _capture(pane, tmux)
        if not after or after['id'] != pid:
            return True, 'Answered.'
    return False, 'I pressed it, but the question is still there.'


# ----------------------------------------------------------------------------- selftest

_R = '─' * 80
_TRUST = f"""{_R}
 Accessing workspace:

 /srv/newproject

 Quick safety check: Is this a project you created or one you trust? (Like your
 own code or work from your team).

 Security guide

 ❯ No, exit
   Yes, I trust this folder

 Enter to confirm · Esc to cancel
"""
_PERM = f"""● Creating a file
{_R}
 Bash command
 Tip: auto mode handles these prompts for you
 Create empty file made.txt via touch
{'╌' * 80}
 touch made.txt
{'╌' * 80}
 Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and always allow access to /tmp/a/very/long/folder
      /that/wraps from this project
   3. No

 Esc to cancel · Tab to amend
"""
_ASK = f"""{_R}
←  ☐ Drink  ☐ Snacks  ✔ Submit  →

Tea or coffee?

❯ 1. Tea
     hot leaves
  2. Coffee
     hot beans
  3. Type something.
{_R}
  4. Chat about this

Enter to select · Tab/Arrow keys to navigate · Esc to cancel
"""
_MULTI = f"""{_R}
←  ☒ Drink  ☐ Snacks  ✔ Submit  →

Which snacks?

❯ 1. [✔] Nuts
         Nuts
  2. [ ] Fruit
         Fruit
  3. [ ] Type something
     Submit
{_R}
  4. Chat about this

Enter to select · Tab/Arrow keys to navigate · Esc to cancel
"""
_SUBMIT = f"""{_R}
←  ☒ Drink  ☒ Snacks  ✔ Submit  →

Review your answers

 ● Tea or coffee?
   → Tea

Ready to submit your answers?

❯ 1. Submit answers
  2. Cancel
"""
_CHAT = f"""● The footer says "Enter to confirm · Esc to cancel" and the choices are
 ❯ No, exit
   Yes, I trust this folder
 Enter to confirm · Esc to cancel
{_R}
❯
{_R}
  ? for shortcuts
"""


class _Desk:
    """A fake pane: arrows move the cursor, Enter and Right clear the screen."""

    def __init__(self, screen, stuck=False):
        self.screen, self.stuck, self.sent = screen, stuck, []

    def __call__(self, verb, _t, _pane, *rest):
        if verb == '-p' or verb == 'capture-pane':
            return self.screen
        key = rest[-1]
        self.sent.append(key)
        if key in ('Enter', 'Right'):
            self.screen = '> done\n'
        elif not self.stuck:
            rows = self.screen.split('\n')
            opts = [i for i, r in enumerate(rows) if r.startswith((' ❯ ', '   Yes', '   No'))]
            at = next(i for i in opts if '❯' in rows[i])
            to = opts[opts.index(at) + (1 if key == 'Down' else -1)]
            rows[at], rows[to] = rows[at].replace('❯', ' '), ' ❯ ' + rows[to][3:]
            self.screen = '\n'.join(rows)
        return ''


def selftest():
    t = parse(_TRUST)
    assert t['kind'] == 'trust' and t['body'] == '/srv/newproject', t
    assert [o['label'] for o in t['options']] == ['No, exit', 'Yes, I trust this folder'] and t['cursor'] == 0
    p = parse(_PERM)
    assert p['kind'] == 'permission' and p['title'] == 'Do you want to proceed?' and not p['cut'], p
    assert 'touch made.txt' in p['body'] and 'Tip:' not in p['body'] and 'Creating a file' not in p['body']
    assert p['options'][1]['label'].endswith('from this project') and p['options'][2]['label'] == 'No'
    q = parse(_ASK)
    assert q['kind'] == 'question' and q['title'] == 'Tea or coffee?', q
    assert [(o['label'], o['desc']) for o in q['options']] == [('Tea', 'hot leaves'), ('Coffee', 'hot beans')]
    m = parse(_MULTI)
    assert m['multi'] and [(o['label'], o['checked']) for o in m['options']] == [('Nuts', True), ('Fruit', False)], m
    s = parse(_SUBMIT)
    assert s['kind'] == 'submit' and [o['label'] for o in s['options']] == ['Submit answers', 'Cancel'], s
    assert parse(_CHAT) is None and parse('> hello\n') is None and parse(None) is None
    quiet = lambda _s: None
    d = _Desk(_TRUST)
    assert answer('%1', t['id'], 1, d, quiet) == (True, 'Answered.') and d.sent == ['Down', 'Enter'], d.sent
    d = _Desk(_TRUST)
    assert not answer('%1', 'other', 1, d, quiet)[0] and d.sent == []
    assert not answer('%1', t['id'], 7, d, quiet)[0] and d.sent == []
    d = _Desk(_TRUST, stuck=True)                       # a cursor that does not move: no Enter
    assert not answer('%1', t['id'], 1, d, quiet)[0] and 'Enter' not in d.sent, d.sent
    d = _Desk(_MULTI)
    assert answer('%1', m['id'], 'next', d, quiet)[0] and d.sent == ['Right']
    print('PROMPTS-SELFTEST-PASS')


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        selftest()
    else:
        print(__doc__.strip().splitlines()[0])
