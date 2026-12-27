"""What a turn did: how big each action was (the bar's columns), the action in plain words, and the files
it changed with how much.

weigh() turns one tool call into {'h': 2..8, 'k': f changes a file, r only looks, t terminal, w internet, 'files': [paths inside the project], 'edit': True, False or
None}. None: a shell command, where only the files' own times can say which it changed. No model, no writes.
"""
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import paths

LOOK, RUN, EDIT, SAVE = 2, 3, 4, 8          # an edit grows from 4 to 7 with its lines; a save is the full height
PAST = 20                                   # commits the map goes back
LINES = 400                                 # of one file's change, as much as a phone should get
_LOOKS = re.compile(r'^(ls|cat|head|tail|grep|rg|find|sed -n|wc|stat|file|tree|diff|git (status|log|diff|show|ls-files|blame))\b')
_FAR = re.compile(r'\b(?:curl|wget)\b[^|;\n]*https?://(?!127\.|localhost|\[::1|\$)')
_SAVE = re.compile(r'(?:^|[;&|\n]\s*)git\s+(?:-\S+\s+(?:\S+\s+)?)*(?:commit|push)\b')
_CHANGE = re.compile(r"\bsed\s+(?:-\S+\s+)*-i|\btee\b|(?<![0-9&>])>{1,2}\s*[^&\s>|]|write_text\(")


def _inside(path: str, project: str) -> str:
    """The path relative to the project, '' when it is somewhere else."""
    if not path or not project:
        return ''
    rel = os.path.relpath(os.path.normpath(os.path.join(project, paths.expand(path))), project)
    return '' if rel == '.' or rel.startswith('..') else rel


def _lines(inp: dict) -> int:
    pairs = inp.get('edits') if isinstance(inp.get('edits'), list) else [inp]
    n = 0
    for p in pairs:
        if isinstance(p, dict):
            n += max(str(p.get(k) or '').count('\n') + 1 for k in ('old_string', 'new_string', 'content', 'new_source'))
    return n


def _weigh(name: str, inp: dict, project: str = '') -> dict:
    inp = inp if isinstance(inp, dict) else {}
    if name in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
        n = _lines(inp)
        f = _inside(str(inp.get('file_path') or inp.get('notebook_path') or ''), project)
        return {'h': EDIT + (n > 5) + (n > 25) + (n > 80), 'files': [f] if f else [], 'edit': True}
    if name in ('Read', 'Grep', 'Glob', 'WebFetch', 'WebSearch', 'ToolSearch'):
        f = _inside(str(inp.get('file_path') or ''), project) if name == 'Read' else ''
        return {'h': LOOK, 'files': [f] if f else [], 'edit': False}
    if name != 'Bash':
        return {'h': RUN, 'files': [], 'edit': False}
    cmd = str(inp.get('command') or '')
    files = []
    for w in re.findall(r'[\w.~/+-]*[\w+-]\.\w{1,12}\b|[\w.~/+-]+/[\w.+-]+', cmd[:6000]):
        f = _inside(w, project)
        if f and f not in files and os.path.isfile(os.path.join(project, f)):
            files.append(f)
    if _SAVE.search(re.sub(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n.*?\n\1\b", '', cmd, flags=re.S)):      # not a save that is only written about
        return {'h': SAVE, 'files': files[:20], 'edit': False}
    plain = re.sub(r'[012&]?>{1,2}\s*(?:/dev/null|&[012])', '', cmd)
    if _CHANGE.search(plain):                          
        n = cmd.count('\n') + 1
        return {'h': EDIT + (n > 5) + (n > 25) + (n > 80), 'files': files[:20], 'edit': None}
    first = re.sub(r'^\s*(?:cd\s+\S+\s*(?:&&|;)\s*)?', '', cmd)
    look = bool(_LOOKS.match(first))
    return {'h': LOOK if look else RUN, 'files': files[:20], 'edit': False if look else None}      # a script may write what it names


def weigh(name: str, inp: dict, project: str = '') -> dict:
    w, cmd = _weigh(name, inp, project), str((inp if isinstance(inp, dict) else {}).get('command') or '')
    far = name in ('WebFetch', 'WebSearch') or name.startswith(('mcp__claude-in-chrome', 'mcp__claude_ai')) or \
        (name == 'Bash' and w['h'] == RUN and bool(_FAR.search(cmd)))
    return {**w, 'k': 'w' if far else 't' if name == 'Bash' and w['h'] == RUN else 'f' if w['h'] >= EDIT else 'r'}


MIND = 'ms'                                 # m a finished thought, s something said: blocks too, but no tool calls


def thought(secs: float) -> str:
    return f'Thought for {int(secs)} second' + ('' if int(secs) == 1 else 's') if secs >= 1 else 'Thought about it'


def size(name: str, inp: dict, w: dict) -> int:
    """How many lines a change is about, 0 when it is not a change."""
    if not EDIT <= w['h'] < SAVE:
        return 0
    return str(inp.get('command') or '').count('\n') + 1 if name == 'Bash' else _lines(inp)


def biggest(ns: list) -> int:
    """Where the biggest change is in a list of sizes, -1 when nothing was changed."""
    return max(range(len(ns)), key=lambda i: ns[i]) if any(ns) else -1


def reason(text: str) -> str:
    """Claude's words before a step, as short as they make sense: the end of the last paragraph, whole sentences."""
    text = re.sub(r'\[\[[^\]]*\]\]|[*`#]|^\s*[-\d.]+\s', '', (text or '').strip().split('\n\n')[-1], flags=re.M)
    parts, out = re.split(r'(?<=[.!?])\s+', ' '.join(text.split())), ''
    for p in reversed(parts):
        if out and len(out) + len(p) > 160:
            break
        out = (p + ' ' + out).strip()
    return out if len(out) <= 220 else out[:219].rstrip() + '\u2026'


def wish(text: str) -> str:
    """The message a turn began with, short, in quotes."""
    text = ' '.join(text.split())
    return '' if not text else '"' + (text if len(text) <= 140 else text[:139].rstrip() + '\u2026') + '"'


def read_weight(model: str) -> float:
    """What a token read again from the cache counts beside a new one (the price list, December 2026)."""
    m = re.match(r'claude-([a-z]+)-(\d+)(?:-(\d+))?', model or '')
    name, v = (m[1], (int(m[2]), int(m[3]) if m[3] and len(m[3]) < 3 else 0)) if m else ('', (0, 0))
    return .025 if name in ('fable', 'mythos') and v >= (5, 1) else .05 if name in ('opus', 'sonnet') and v >= (5, 5) else .1


def tokens(usage: dict, model: str) -> float:
    n = lambda k: usage.get(k) if isinstance(usage.get(k), (int, float)) else 0  # noqa: E731
    return n('input_tokens') + n('cache_creation_input_tokens') + n('output_tokens') + n('cache_read_input_tokens') * read_weight(model)


def stamp(ts) -> float:
    try:
        return datetime.fromisoformat(str(ts).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return 0.0


_seen = {}


def helper(path) -> dict:
    """One helper's record: {'t0', 't1', 'acts': [when it did something], 'spent': [(when, tokens)]}. Read again only when it grew."""
    path = Path(path)
    try:
        st = path.stat()
        key = (st.st_mtime, st.st_size)
        if _seen.get(str(path), (None,))[0] == key:
            return _seen[str(path)][1]
        lines = path.read_text(errors='replace').splitlines()
    except OSError:
        return {'t0': 0, 't1': 0, 'acts': [], 'spent': []}
    out, spent = {'t0': 0, 't1': 0, 'acts': []}, {}
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        t, m = stamp(ev.get('timestamp')), ev.get('message') or {}
        if t:
            out['t0'], out['t1'] = out['t0'] or t, t
        if ev.get('type') == 'assistant':
            out['acts'] += [t for b in m.get('content') or [] if isinstance(b, dict) and b.get('type') == 'tool_use']
            if m.get('usage'):
                spent[m.get('id')] = (t, tokens(m['usage'], m.get('model') or ''))       # written once per block: the last counts
    out['spent'] = list(spent.values())
    _seen[str(path)] = (key, out)
    return out


LANES = 3


WAIT = 10                                   # seconds without a new action that make one gray block


def _slot(a: dict) -> int:
    return int(((a.get('at') or 0) - (a.get('from') or 0)) // WAIT)


def _order(acts: list) -> list:
    """The actions in columns of WAIT seconds, counted from the message their turn began with. An act has 'at', 'turn' (which one) and
    'from' (when that began; None in a helper, whose quiet time is not drawn)."""
    by = {}
    for a in acts:
        by.setdefault((a.get('turn'), _slot(a)), []).append(a)
    return list(by.values())


def tasks(acts: list) -> list:
    """A column for every WAIT seconds in which something finished: [blocks, gray before it, 0]. blocks is a letter per action in order,
    its kind, a capital when it failed; gray counts the empty stretches since the column before."""
    out, last = [], {}
    for g in _order(acts):
        turn, n = g[0].get('turn'), _slot(g[0])
        gray = max(0, n - last.get(turn, -1) - 1) if g[0].get('from') is not None else 0
        last[turn] = n
        out.append([''.join(a['k'].upper() if a.get('bad') else a['k'] for a in g), gray, 0])
    return out


def quiet_from(acts: list, since: float) -> float:
    """When the next empty column began to count: the end of the last one with something in it."""
    return since + (_slot(acts[-1]) + 1) * WAIT if acts else since


def task(acts: list, i: int) -> dict:
    """Column i in words: {'what': what Claude said it would do, or your message when it said nothing yet, 'acts': [[kind, failed, what]]}."""
    g = _order(acts)
    return {'what': reason(g[i][0].get('why') or '') or wish(g[i][0].get('asked') or ''), 'acts': [[a['k'], 1 if a.get('bad') else 0, a['t']] for a in g[i]]} if 0 <= i < len(g) else {}


def beat(acts: list, others: list, since: float) -> list:
    """The bar: tasks() with two more a column, bits with one per lane: the helpers that did something meanwhile and those that were
    out. others: [{'t0', 't1', 'running', 'acts'}], helpers and background commands."""
    others = sorted((o for o in others if o['running'] or o['t1'] >= since), key=lambda o: o['t0'])
    free = [0.0] * LANES
    for o in others:                                       # a lane is used again once its helper is done; beyond three they share the last
        o['lane'] = next((i for i in range(LANES) if free[i] <= max(o['t0'], since)), LANES - 1)
        free[o['lane']] = max(free[o['lane']], float('inf') if o['running'] else o['t1'])
    cols = tasks(acts) or ([['', 0, 0]] if others else [])
    starts = [since, *[g[0].get('at') or 0 for g in _order(acts)][1:]]
    for i, c in enumerate(cols):
        a, b = starts[i], starts[i + 1] if i + 1 < len(cols) else float('inf')
        lit = run = 0
        for o in others:
            if o['t0'] < b and (o['running'] or o['t1'] >= a):
                run |= 1 << o['lane']
            if any(a <= t < b for t in o['acts']):
                lit |= 1 << o['lane']
        c += [lit, run | lit]
    return cols[-200:]


_logs = {}
_keep = threading.Lock()
_none = set()                                # commits with no record left, looked for once


def _log(path: Path, project: str) -> tuple:
    """One session or helper file: its tool calls by id, {id: (when, size, kind, failed, lines changed, what in plain words,
    Claude's words before it, when its turn began, which turn, your message)}, and what its messages used, {id: (when, tokens)}. Read again only when it grew."""
    try:
        st = path.stat()
        key = (st.st_mtime, st.st_size)
        if _logs.get(str(path), (None,))[0] == key:
            return _logs[str(path)][1]
        from desk import asked_text, tool_line       # desk reads this module too
        out, spent, said, asked, now, before, back, begun, own = {}, {}, '', '', 0, 0.0, 0.0, None, 'subagents' not in path.parts      # now: which turn; begun: when; before: when the last thing happened; back: when the last answer came in
        with open(path, errors='replace') as f:
            for line in f:
                if '"tool_result"' in line and '"type":"user"' in line:
                    at = re.search(r'"timestamp": ?"([^"]+)"', line)
                    back = stamp(at[1]) if at else back
                if '"type":"user"' in line and '"tool_result"' not in line and '"isMeta":true' not in line:
                    said, now = '', now + 1          # a new message: what was said before it explains nothing after it
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    before = back = stamp(ev.get('timestamp'))
                    begun = before or None if own else None
                    asked = asked_text(ev) or asked
                use = '"tool_use"' in line or '"usage"' in line
                if not use and '"is_error":true' not in line and '"is_error": true' not in line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                m = ev.get('message') or {}
                if ev.get('type') == 'assistant' and m.get('usage'):
                    spent[m.get('id')] = (stamp(ev.get('timestamp')), tokens(m['usage'], m.get('model') or ''))      # written once per block: the last counts
                for b in m.get('content') or []:
                    if not isinstance(b, dict):
                        continue
                    if b.get('type') == 'text' and ev.get('type') == 'assistant' and (b.get('text') or '').strip():
                        said = b['text']
                    if own and ev.get('type') == 'assistant' and (b.get('type') == 'thinking' or b.get('type') == 'text' and (b.get('text') or '').strip()):
                        at, mind = stamp(ev.get('timestamp')), b['type'] == 'thinking'
                        out[(m.get('id'), b['type'], ev.get('timestamp') if mind else said)] = (
                            at, 0, 'm' if mind else 's', 0, 0, thought(at - max(before, back)) if mind and before else thought(0) if mind else 'Wrote to you', said, begun, f'{path.stem} {now}', asked)
                        before = at
                    if b.get('type') == 'tool_use' and ev.get('type') == 'assistant':
                        name, inp = b.get('name') or '', b.get('input') or {}
                        w, at = weigh(name, inp, project), stamp(ev.get('timestamp'))
                        before = at
                        out[b.get('id')] = (at, w['h'], w['k'], 0, size(name, inp, w),
                                            plain(w) if name == 'Bash' and not inp.get('description') else tool_line(name, inp), said, begun, f'{path.stem} {now}', asked)
                    elif b.get('type') == 'tool_result' and b.get('is_error') and b.get('tool_use_id') in out:
                        out[b['tool_use_id']] = (*out[b['tool_use_id']][:3], 1, *out[b['tool_use_id']][4:])
    except OSError:
        return {}, {}
    _logs[str(path)] = (key, (out, spent))
    return out, spent


def span(files, project: str, t0: float, t1: float, words: bool = False) -> dict:
    """Everything done after t0 up to t1: {'tasks': the columns (tasks), 'beat': [[size, kind, failed]] in order, 'top': where the
    biggest change is, 'tokens'}, with words also 'acts', the actions as task() reads them. A resumed session repeats old calls and messages: once each."""
    got, spent = {}, {}
    for f in files:
        try:
            if f.stat().st_mtime < t0:
                continue
        except OSError:
            continue
        a, b = _log(f, project)
        got.update(a)
        spent.update(b)
    seen = sorted((a for a in got.values() if t0 < a[0] <= t1), key=lambda a: a[0])
    did = [a for a in seen if a[2] not in MIND]
    acts = [{'k': a[2], 'bad': a[3], 't': a[5], 'why': a[6], 'at': a[0], 'from': a[7], 'turn': a[8], 'asked': a[9]} for a in seen]
    return {'tasks': tasks(acts), 'beat': [list(a[1:4]) for a in did], 'top': biggest([a[4] for a in did]), **({'acts': acts} if words else {}),
            'tokens': int(sum(n for t, n in spent.values() if t0 < t <= t1))}


BLOCKS = 3                                  # what a column is made of: 2 has looking, thoughts and words as blocks of their own, 3 is ten seconds wide


def steps(project: str, logs, keep) -> dict:
    """The last commits' beats and tokens by hash, from the file keep. What is missing there is worked out from the
    session records in logs and saved, so a step stays when Claude Code clears its records."""
    keep = Path(keep)
    with _keep:
        try:
            have = json.loads(keep.read_text())
            have = have if isinstance(have, dict) else {}
        except (OSError, ValueError):
            have = {}
        log = [x.split() for x in _git(project, 'log', f'-{PAST + 1}', '--format=%H %ct').splitlines()]
        new = {}
        for i, (h, at) in enumerate(log[:PAST]):
            if have.get(h, {}).get('v') == BLOCKS or h in _none or time.time() - int(at) < 60:        # just made: its last lines may still be on their way
                continue
            s = span(_files(logs), project, int(log[i + 1][1]) + 1 if i + 1 < len(log) else 0, int(at) + 1)
            if h in have and len(s['beat']) < len(have[h].get('beat') or []):    # its records are going: what was saved stays
                old = have[h].get('beat') or []
                new[h] = {'tasks': [[''.join(x[1].upper() if x[2] else x[1] for x in old), 0, 0]] if old else [], **have[h], 'v': BLOCKS}
            elif s['beat'] or s['tokens']:
                new[h] = {**s, 'v': BLOCKS}
            else:
                _none.add(h)
        if new:
            have = dict(list({**have, **new}.items())[-400:])
            try:
                keep.parent.mkdir(parents=True, exist_ok=True)
                tmp = keep.with_suffix('.tmp')
                tmp.write_text(json.dumps(have, separators=(',', ':')))
                os.replace(tmp, keep)
            except OSError:
                pass                                                         # shown anyway, saved next time
        return have


def _files(logs) -> list:
    return [*Path(logs).glob('*.jsonl'), *Path(logs).glob('*/subagents/agent-*.jsonl')]


def plain(w: dict) -> str:
    """A weighed action in words, for a command that came without its own."""
    f, h = [Path(x).name for x in w['files']], w['h']
    what = f[0] + (f' and {len(f) - 1} more' if len(f) > 1 else '') if f else ''
    if h == SAVE:
        return 'Saving to git'
    if h >= EDIT:
        return 'Working on ' + (what or 'files')
    if h == LOOK:
        return 'Looking at ' + what if what else 'Looking around'
    return 'Running a check' + (' on ' + what if what else '')


def _changed(project: str, f: str, since: float) -> bool:
    try:
        return bool(since) and os.path.getmtime(os.path.join(project, f)) >= since
    except OSError:
        return False


def _git(project: str, *a) -> str:
    try:
        r = subprocess.run(['git', '-C', project, '-c', 'core.quotepath=off', *a], capture_output=True, text=True, errors='replace', timeout=6)
        return r.stdout if r.returncode in (0, 1) else ''
    except (OSError, subprocess.TimeoutExpired):
        return ''


def _base(project: str, since: float) -> str:
    """The last commit from before the turn, so what the turn itself committed still counts as changed."""
    return _git(project, 'rev-list', '-1', f'--before={int(since)}', 'HEAD').strip() if since else ''


def _names(project: str, acts: list, since: float) -> list:
    out = []
    for a in acts:
        for f in a.get('files') or []:
            if f not in out and a.get('edit') is not False and _changed(project, f, since):
                out.append(f)
    return out


def changed(project: str, acts: list, since: float) -> list:
    """The files this turn changed, most changed first: [{'path', 'name', 'plus', 'minus', 'new'}], counted from the
    last commit before the turn. Without git the counts are None."""
    names = _names(project, acts, since)
    base = _base(project, since) if names else ''
    counts = {}
    if base:
        for line in _git(project, 'diff', '--numstat', '--no-renames', base, '--', *names).splitlines():
            p, m, f = (line.split('\t') + ['', ''])[:3]
            counts[f] = (int(p) if p.isdigit() else 0, int(m) if m.isdigit() else 0, False)
        for f in names:
            if f not in counts and not _git(project, 'ls-tree', '--name-only', base, '--', f).strip():
                try:
                    counts[f] = (len(Path(project, f).read_bytes().splitlines()), 0, True)
                except OSError:
                    pass
        names = [f for f in names if f in counts]          # written, but the same as before
    out = [{'path': f, 'name': Path(f).name, 'plus': counts[f][0] if f in counts else None,
            'minus': counts[f][1] if f in counts else None, 'new': f in counts and counts[f][2]} for f in names]
    return sorted(out, key=lambda x: -((x['plus'] or 0) + (x['minus'] or 0)))


def _rows(body: str) -> list:
    """A diff as [[' ', '+', '-' or '@', text]...], from its first hunk on."""
    lines, rows = body.splitlines(), []
    for l in lines[next((i for i, l in enumerate(lines) if l.startswith('@@')), len(lines)):]:
        m = re.match(r'@@ -\S+ \+(\d+)', l)
        if m or l[:1] in ' +-':
            rows.append(['@', m[1]] if m else [l[:1], l[1:][:300]])
    return rows


def _whole(project: str, path: str) -> list:
    """A file git does not know yet: every line is new. Nothing for a binary one."""
    try:
        raw = Path(project, path).read_bytes()
    except OSError:
        return []
    return [] if b'\0' in raw[:4000] else [['+', l[:300]] for l in raw.decode(errors='replace').splitlines()]


def _cut(path: str, rows: list) -> dict:
    return {'path': path, 'rows': rows[:LINES], 'more': max(0, len(rows) - LINES)}


def change(project: str, acts: list, since: float, path: str) -> dict:
    """One changed file's lines in this turn. Only a file the turn changed is ever read."""
    if path not in _names(project, acts, since):
        return {}
    base = _base(project, since)
    rows = _rows(_git(project, 'diff', '--no-color', '--no-renames', '-U1', base, '--', path)) if base else []
    if base and not rows and not _git(project, 'ls-tree', '--name-only', base, '--', path).strip():
        rows = _whole(project, path)
    return _cut(path, rows)


def views(project: str) -> int:
    """How many steps back the map has: what is not committed yet, then the commits. 0 without git."""
    n = _git(project, 'rev-list', '--count', f'--max-count={PAST}', 'HEAD').strip()
    return int(n) + 1 if n.isdigit() and int(n) else 0


def past(project: str, k: int, path: str = '', logs=None, keep=None) -> dict:
    """Step k back: 1 = not committed yet, 2 = the last commit, 3 = the one before. {'title', 'at', 'files'}, or
    with a path that file's lines there. With logs, the folder of the project's sessions, also 'tasks' and 'tokens': what was
    done between the commit before it and this one, a finished step from the file keep (steps)."""
    if not 1 <= k <= PAST + 1:
        return {}
    if k == 1:
        commit, title, at, diff = '', '', 0, ['diff', '--no-color', '--no-renames', 'HEAD']
        new = [f for f in _git(project, 'ls-files', '-z', '--others', '--exclude-standard').split('\0') if f]
    else:
        head = _git(project, 'log', '-1', f'--skip={k - 2}', '--format=%H%x00%s%x00%ct').strip().split('\0')
        if len(head) != 3:
            return {}
        commit, title, at, diff, new = head[0], head[1], int(head[2]), ['show', '--no-color', '--no-renames', '--first-parent', '-m', '--format=', head[0]], []
    if path:
        return _cut(path, _whole(project, path) if path in new else _rows(_git(project, diff[0], '-U1', *diff[1:], '--', path)))
    files = []
    for line in _git(project, diff[0], '--numstat', *diff[1:]).splitlines():
        p, m, f = (line.split('\t') + ['', ''])[:3]
        if f:
            files.append({'path': f, 'name': Path(f).name, 'plus': int(p) if p.isdigit() else 0, 'minus': int(m) if m.isdigit() else 0, 'new': False})
    for f in new[:300]:
        full = Path(project, f)
        try:
            n = len(_whole(project, f)) if full.stat().st_size < 2_000_000 else 0
        except OSError:
            continue
        files.append({'path': f, 'name': full.name, 'plus': n, 'minus': 0, 'new': True})
    did = {'tasks': [], 'tokens': 0}
    if logs:
        did = (steps(project, logs, keep) if keep else {}).get(commit)
    if logs and not did:
        t0 = _git(project, 'log', '-1', f'--skip={k - 1}', '--format=%ct').strip()
        did = span(_files(logs), project, int(t0) + 1 if t0.isdigit() else 0, at + 1 if at else float('inf'))
    return {'title': title, 'at': at, 'tasks': did.get('tasks') or [], 'tokens': did.get('tokens') or 0, 'files': sorted(files, key=lambda x: -(x['plus'] + x['minus']))}


def why(project: str, k: int, i: int, logs, keep=None) -> dict:
    """Task i of step k back in words (task). {} when its record is gone."""
    at = [x for x in _git(project, 'log', f'--skip={max(0, k - 2)}', '-2', '--format=%ct').split() if x.isdigit()]
    if not 1 <= k <= PAST + 1 or not at:
        return {}
    a, b = (int(at[0]) + 1, float('inf')) if k == 1 else (int(at[1]) + 1 if len(at) > 1 else 0, int(at[0]) + 1)
    s = span(_files(logs), project, a, b, words=True)
    shown = s['tasks'] if k == 1 else (steps(project, logs, keep) if keep else {}).get(_git(project, 'log', '-1', f'--skip={k - 2}', '--format=%H').strip(), s)['tasks']
    return {} if k > 1 and shown != s['tasks'] else task(s['acts'], i)


def selftest():
    with tempfile.TemporaryDirectory() as d:
        git = lambda *a: subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', *a], capture_output=True, check=True)  # noqa: E731
        Path(d, 'src').mkdir()
        for f in ('a.md', 'src/x.py', 'src/y.py'):
            Path(d, f).write_text('one\ntwo\nthree\n')
        w = lambda n, **k: weigh(n, k, d)  # noqa: E731
        assert w('Read', file_path=d + '/a.md') == {'h': 2, 'k': 'r', 'files': ['a.md'], 'edit': False}
        assert w('Read', file_path='/etc/hosts')['files'] == []
        assert w('Edit', file_path=d + '/src/x.py', old_string='a', new_string='b') == {'h': 4, 'k': 'f', 'files': ['src/x.py'], 'edit': True}
        assert w('Write', file_path=d + '/n.py', content='l\n' * 200)['h'] == 7
        for cmd, h in (('ls -la', 2), ('cd /x && grep -n a src/x.py 2>/dev/null', 2), ('python3 t.py 2>&1', 3), ("sed -i 's/a/b/' src/x.py", 4),
                       ('git add . && git commit -m "x"', 8), ('git log --grep commit', 2), ('echo hi > a.md', 4), ('git -C /x commit -m y', 8), ("cat > a.md <<'E'\n; git commit\nE", 4)):
            assert w('Bash', command=cmd)['h'] == h, (cmd, w('Bash', command=cmd))
        assert weigh('Bash', None)['h'] == 3
        assert [w('Bash', command=c)['k'] for c in ('python3 t.py', 'ls', 'curl -s https://x.org/a', 'curl http://127.0.0.1:1/', 'git commit -m x')] == ['t', 'r', 'w', 't', 'f']
        assert weigh('WebSearch', {})['k'] == 'w' and weigh('Skill', {})['k'] == 'r'
        assert [read_weight(m) for m in ('claude-opus-5-6', 'claude-opus-5', 'claude-fable-5-2', 'claude-haiku-4-5-20251001', '')] == [.05, .1, .025, .1, .1]
        assert tokens({'input_tokens': 2, 'cache_read_input_tokens': 1000, 'output_tokens': 8}, 'claude-opus-5-6') == 60
        h = Path(d, 'agent.jsonl')
        one = {'type': 'assistant', 'timestamp': '2026-12-24T10:00:05Z', 'message': {'id': 'm', 'model': 'claude-opus-5-6', 'usage': {'output_tokens': 5}, 'content': [{'type': 'tool_use'}]}}
        h.write_text(json.dumps(one) + '\n' + json.dumps({**one, 'timestamp': '2026-12-24T10:00:09Z'}) + '\n')
        x = helper(h)
        assert x['t1'] - x['t0'] == 4 and len(x['acts']) == 2 and [n for _, n in x['spent']] == [5], x
        use = lambda i, s, n, **inp: json.dumps({'type': 'assistant', 'timestamp': f'2026-12-24T10:00:0{s}Z', 'message': {'content': [{'type': 'tool_use', 'id': i, 'name': n, 'input': inp}]}})  # noqa: E731
        bad = json.dumps({'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'b', 'is_error': True}]}})
        h.write_text('\n'.join([use('a', 1, 'Read'), use('b', 3, 'Bash', command='python3 t.py'), bad, use('c', 7, 'WebSearch')]))
        h2 = Path(d, 'agent2.jsonl')
        h2.write_text(use('a', 1, 'Read') + '\n' + use('d', 2, 'Read'))
        t = stamp('2026-12-24T10:00:00Z')
        assert span([h, h2, Path(d, 'gone')], '', t, t + 5) == {'tasks': [['rr', 0, 0], ['T', 0, 0]], 'beat': [[2, 'r', 0], [2, 'r', 0], [3, 't', 1]], 'top': -1, 'tokens': 0}, span([h, h2], '', t, t + 5)
        tell = lambda s, t: json.dumps({'type': 'assistant', 'timestamp': f'2026-12-24T10:00:0{s}Z', 'message': {'content': [{'type': 'text', 'text': t}]}, 'usage': 0})  # noqa: E731
        h.write_text('\n'.join([tell(1, 'Look.\n\n**It reads** the wrong spot. I fix it.'), use('p', 2, 'Edit', file_path='/x/a.py', new_string='a\nb'), use('q', 3, 'Write', file_path='/x/b.py', content='a\n' * 9),
                                '{"type":"user","message":{"content":"next"}}', use('r', 4, 'Bash', command='python3 t.py', description='Run the test')]))
        got = span([h], '', t, t + 5, words=True)
        assert got['top'] == 1 and got['tasks'] == [['sff', 0, 0], ['t', 0, 0]], got
        assert task(got['acts'], 0) == {'what': 'It reads the wrong spot. I fix it.', 'acts': [['s', 0, 'Wrote to you'], ['f', 0, 'Editing a.py'], ['f', 0, 'Writing b.py']]} and task(got['acts'], 1)['what'] == '"next"' and task(got['acts'], 2) == {}, got
        assert biggest([]) == biggest([0, 0]) == -1 and reason('') == '' and len(reason('x' * 900)) == 220
        h.write_text(json.dumps(one) + '\n' + json.dumps(one))
        h2.write_text(json.dumps(one))
        assert span([h, h2], '', t, t + 6)['tokens'] == 5 and span([h, h2], '', t, t + 4)['tokens'] == 0
        h2.unlink()
        h.unlink()
        o = lambda a, b, on, *t: {'t0': a, 't1': b, 'running': on, 'acts': list(t)}  # noqa: E731
        x = lambda at, k, **m: {'at': at, 'k': k, 'turn': 0, 'from': 0, **m}  # noqa: E731
        got = beat([x(1, 'f'), x(5, 't', bad=True), x(20, 'f')], [o(2, 10, False, 3, 9), o(4, 4, True), o(-9, -5, False, -6)], 0)
        assert got == [['fT', 0, 0, 1, 3], ['f', 1, 0, 0, 2]], got
        assert tasks([x(25, 'r'), x(3, 'f', turn=1), x(9, 'r', turn=1, **{'from': None}), x(47, 'm', turn=1)]) == [['r', 2, 0], ['fr', 0, 0], ['m', 3, 0]]
        assert quiet_from([x(25, 'r')], 100) == 130 and quiet_from([], 100) == 100
        assert beat([x(9, 'f')], [o(12, 12, True)], 0) == [['f', 0, 0, 0, 1]] and beat([], [], 0) == [] and beat([], [o(1, 1, True)], 0) == [['', 0, 0, 0, 1]]
        assert max(c[4] for c in beat([x(9, 'f')], [o(i, i, True) for i in range(6)], 0)) == 7
        assert plain(w('Bash', command='grep -n a src/x.py a.md')) == 'Looking at x.py and 1 more' and plain(w('Bash', command='git commit -m x')) == 'Saving to git'
        acts = [w('Read', file_path=d + '/a.md'), w('Edit', file_path=d + '/src/x.py', new_string='q'), w('Bash', command='python3 fix.py src/y.py new.txt a.md')]
        assert [x['plus'] for x in changed(d, acts, 1)] == [None] * 3 and views(d) == 0          # no git: names only
        git('init', '-q'); git('add', '.')
        subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'x'], check=True,
                       env={**os.environ, 'GIT_COMMITTER_DATE': '2001-01-01T00:00:00Z'})
        t = 1_000_000_000
        for f in ('a.md', 'src/y.py'):
            os.utime(Path(d, f), (t - 9, t - 9))
        Path(d, 'src/x.py').write_text('one\n2\nthree\nfour\n')
        Path(d, 'new.txt').write_text('n\n' * 9)
        acts[2] = w('Bash', command='python3 fix.py src/y.py new.txt a.md')
        got = changed(d, acts, t)
        assert [(x['name'], x['plus'], x['minus'], x['new']) for x in got] == [('new.txt', 9, 0, True), ('x.py', 2, 1, False)], got
        assert change(d, acts, t, 'src/x.py')['rows'][:3] == [['@', '1'], [' ', 'one'], ['-', 'two']]
        assert len(change(d, acts, t, 'new.txt')['rows']) == 9 and change(d, acts, t, 'a.md') == {} and change(d, acts, t, '../x') == {}
        assert views(d) == 2 and [(x['name'], x['plus'], x['new']) for x in past(d, 1)['files']] == [('new.txt', 9, True), ('x.py', 2, False)]
        assert past(d, 2)['title'] == 'x' and len(past(d, 2)['files']) == 3 and past(d, 2)['at'] > 0 and past(d, 3) == {} and past(d, 0) == {}
        assert len(past(d, 1, 'new.txt')['rows']) == 9 and past(d, 2, 'a.md')['rows'][1] == ['+', 'one'] and past(d, 1, '../../etc/hosts')['rows'] == []
        git('add', '.'); git('commit', '-qm', 'y')
        assert len(changed(d, acts, t)) == 2                                   # committed in the turn: still what it changed
    print('touch: weights, words and changes ok')


if __name__ == '__main__':
    selftest()
