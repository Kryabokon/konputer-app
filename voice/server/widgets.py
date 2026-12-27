"""Per-project widgets: small live values the server fills from a file or a command, no model involved.

A project opts in with <project>/.konputer/widgets.json, a list of at most MAX widgets. Most are a
ready part (parts.py: container, checklist, git, service, folder) with its settings:
  {"id": "players", "part": "container", "name": "valheim", "count": "peers (\\d+)", "figures": true}
A project may instead bring its own source (a file or a command); both pass the same approval.
  {"id": "checks", "source": {"cmd": "python3 tools/x.py"}, "every": 60, "about": "what it is, for a tap"}
  source is {"file": "relative/path.json"} or {"cmd": "..."}; either yields one JSON object. The
  frame shows icons, not words (rule 5; s29: a bar said nothing, sentences in the frame were wrong):
    {"icon": "people", "value": 3, "dots": 3, "state": "ok", "say": "Kev, Ann and Bo are on."}
  icon: one of ICONS; value: a number beside it (optional); one picture for the open strip:
  "cells": [1, 0, 1] (lit or not, at most 48), "dots": n (at most 24) or "progress": 0..1;
  state: ok | warn | alert (a corner mark); say: the sentence a tap puts in the chat.

Ready parts run without approval: they are this server's own readers and their settings are checked
(names, paths inside the project, URLs on this machine only), so a new part shows on the next poll.
Commands run only from an APPROVED widgets.json: the human approves it once
(`python3 voice/server/widgets.py approve <project_dir>`), its hash is kept in the state folder, and an
edited file runs nothing until approved again (a project's own Claude session can edit that file).
A source that fails or times out marks its widget not ok; it never raises.

  python3 widgets.py show <project_dir>      what /api/widgets would return
  python3 widgets.py approve <project_dir>   approve the current file
  python3 widgets.py suggest <project_dir>   parts that fit the folder (a proposal)
"""
import hashlib
import json
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import parts  # noqa: E402

MAX = 6
# The icons live here, sent with each widget as SVG paths, so a new icon or widget needs no app update
# (s29: "it should just appear"). Server-owned markup only; a project names an icon, never draws one.
ICON_PATHS = {
    'check': '<path d="M5 12.5l4 4 10-10"/>',
    'people': '<circle cx="9" cy="8" r="3.2"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6"/><path d="M16 5a3 3 0 0 1 0 6M21 20c0-2.6-1.6-4.8-3.8-5.6"/>',
    'box': '<path d="M3 7.5l9-4.5 9 4.5v9L12 21l-9-4.5z"/><path d="M3 7.5l9 4.5 9-4.5M12 12v9"/>',
    'printer': '<path d="M6 9V3h12v6"/><rect x="3" y="9" width="18" height="8"/><path d="M7 14h10v7H7z"/>',
    'list': '<path d="M9 6h11M9 12h11M9 18h11"/><path d="M4 6h1M4 12h1M4 18h1"/>',
    'note': '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 13h7M9 17h5"/>',
    'heart': '<path d="M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z"/>',
    'chart': '<path d="M4 20V4M4 20h16"/><path d="M8 16l4-5 3 3 5-6"/>',
    'branch': '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="8" r="2"/><path d="M6 7v10M18 10c0 4-6 3-11 7"/>',
    'dot': '<circle cx="12" cy="12" r="6" fill="currentColor"/>',
    'phone': '<rect x="7" y="2.5" width="10" height="19" rx="1.8"/><path d="M11 18.5h2"/>',
    'server': '<rect x="4" y="4" width="16" height="7"/><rect x="4" y="13" width="16" height="7"/><path d="M8 7.5h1M8 16.5h1"/>',
    'mail': '<rect x="3" y="5" width="18" height="14"/><path d="M3 6l9 7 9-7"/>',
    'bag': '<rect x="3" y="7" width="18" height="13"/><path d="M8 7V4h8v3"/>',
    'cal': '<rect x="3" y="5" width="18" height="16"/><path d="M3 10h18M8 3v4M16 3v4"/>',
    'speaker': '<path d="M4 10v4h4l5 4V6L8 10H4zM17 9c2 2 2 4 0 6"/>',
    'battery': '<path d="M3 8h15v8H3zM21 11v2M6 11v2M9 11v2"/>',
    'sun': '<circle cx="12" cy="12" r="4"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M19 5l-2 2M7 17l-2 2"/>',
    'cpu': '<rect x="6" y="6" width="12" height="12"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
}
ICONS = tuple(ICON_PATHS)
STATES = ('ok', 'warn', 'alert')
FLOOR = 30            # seconds: no source runs more often than this
TIMEOUT = 5
CAP = 8192            # bytes of source output kept
_CACHE = {}           # (project_dir, id) -> (at, result, stamp)
_LOCK = threading.Lock()


def conf_path(project_dir) -> Path:
    return Path(project_dir) / '.konputer' / 'widgets.json'


def _approved_file(state_dir) -> Path:
    return Path(state_dir) / 'widgets-approved.json'


def _digest(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _approvals(state_dir) -> dict:
    try:
        d = json.loads(_approved_file(state_dir).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def approve(project_dir, state_dir) -> str:
    p = conf_path(project_dir)
    if not p.is_file():
        return f'no {p}'
    d = _approvals(state_dir)
    d[str(Path(project_dir).resolve())] = _digest(p)
    f = _approved_file(state_dir)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix('.tmp')
    tmp.write_text(json.dumps(d, indent=1))
    tmp.replace(f)
    return f'approved {p}'


def is_approved(project_dir, state_dir) -> bool:
    p = conf_path(project_dir)
    return p.is_file() and _approvals(state_dir).get(str(Path(project_dir).resolve())) == _digest(p)


def load(project_dir) -> list:
    """The widget entries, validated; [] when the project has none or the file is bad."""
    try:
        raw = json.loads(conf_path(project_dir).read_text())
    except (OSError, ValueError):
        return []
    out = []
    for w in raw if isinstance(raw, list) else []:
        if not isinstance(w, dict):
            continue
        src = w.get('source') if isinstance(w.get('source'), dict) else {}
        part = w.get('part') if w.get('part') in parts.PARTS else None
        if not str(w.get('id', '')).strip() or not (part or src.get('file') or src.get('cmd')):
            continue
        try:
            every = max(FLOOR, int(w.get('every', 60)))
        except (TypeError, ValueError):
            every = 60
        e = {'id': str(w['id'])[:32], 'about': str(w.get('about', ''))[:200], 'every': every}
        if str(w.get('act', '')).strip():          # what a hold sends, the project's own words
            e['act'] = str(w['act']).strip()[:200]
        if part:                                   # a ready part: its settings only, no command of the project's
            e['part'] = {k: v for k, v in w.items() if k in ('part', 'name', 'count', 'figures', 'file', 'unit', 'url', 'path', 'show', 'names')}
            if w.get('icon') in ICONS:             # a project may pick the icon for any part
                e['icon'] = w['icon']
        else:
            e['source'] = {k: str(src[k]) for k in ('file', 'cmd') if src.get(k)}
        out.append(e)
    return out[:MAX]


def _shape(d) -> dict:
    """Keep only what the frame draws, bounded. The project's script decides what it says."""
    if not isinstance(d, dict) or d.get('icon') not in ICONS:
        raise ValueError('no icon')
    out = {'icon': d['icon'], 'state': d.get('state') if d.get('state') in STATES else 'ok',
           'say': str(d.get('say', ''))[:400], 'svg': ICON_PATHS[d['icon']]}
    if str(d.get('act', '')).strip():
        out['act'] = str(d['act']).strip()[:200]
    if isinstance(d.get('value'), (int, float)) and not isinstance(d.get('value'), bool):
        out['value'] = d['value']
    if isinstance(d.get('rows'), list):            # the lines its panel lists (s31)
        out['rows'] = [str(x)[:120] for x in d['rows'] if str(x).strip()][:12]
    if isinstance(d.get('people'), list):          # one section each: a name over a figure
        out['people'] = [str(x)[:16] for x in d['people'] if str(x).strip()][:12]
    if isinstance(d.get('cells'), list):
        out['cells'] = [1 if c else 0 for c in d['cells']][:48]
    elif isinstance(d.get('dots'), int):
        out['dots'] = max(0, min(24, d['dots']))
    elif isinstance(d.get('progress'), (int, float)):
        out['progress'] = max(0.0, min(1.0, float(d['progress'])))
    return out


def _run(project_dir: Path, w: dict) -> dict:
    if 'part' in w:
        d = parts.run(project_dir, w['part'])
        if w.get('icon'):
            d['icon'] = w['icon']
        if w.get('act'):
            d['act'] = w['act']
        return _shape(d)
    src = w['source']
    if 'file' in src:
        p = (project_dir / src['file']).resolve()
        if project_dir.resolve() not in p.parents:
            raise ValueError('file outside the project')
        text = p.read_text()[:CAP]
    else:
        r = subprocess.run(shlex.split(src['cmd']), cwd=project_dir, capture_output=True, text=True,
                           timeout=TIMEOUT, stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            raise ValueError(f'exit {r.returncode}')
        text = r.stdout[:CAP]
    d = json.loads(text)
    if isinstance(d, dict) and w.get('act'):
        d['act'] = w['act']
    return _shape(d)


def collect(project_dir, state_dir, now: float = None) -> dict:
    """What the phone shows: {"approved": bool, "widgets": [{id, icon, type, ok, data, at}]}."""
    project_dir = Path(project_dir)
    ws = load(project_dir)
    if not ws:
        return {'approved': True, 'widgets': []}
    ok_to_run = is_approved(project_dir, state_dir)
    now = time.time() if now is None else now
    out = []
    for w in ws:
        key = (str(project_dir), w['id'])
        with _LOCK:
            hit = _CACHE.get(key)
        st = parts.stamp(project_dir, w['part']) if 'part' in w else None
        if not ok_to_run and 'part' not in w:   # ready parts run our fixed readers: no approval (s29)
            res = {'ok': False, 'data': None, 'at': 0, 'why': 'not approved'}
        elif hit and now - hit[0] < w['every'] and (st is None or hit[2] == st):   # its file changed: read now
            res = hit[1]
        else:
            try:
                res = {'ok': True, 'data': _run(project_dir, w), 'at': now}
            except Exception as e:  # noqa: BLE001 - a broken source only dims its widget
                res = {'ok': False, 'data': None, 'at': now, 'why': str(e)[:80]}
            with _LOCK:
                _CACHE[key] = (now, res, st)
        out.append({'id': w['id'], 'about': w['about'], **({'part': w['part']['part']} if 'part' in w else {}), **res})
    return {'approved': ok_to_run or all('part' in w for w in ws), 'widgets': out}


def selftest() -> str:
    import tempfile
    root = Path(tempfile.mkdtemp())
    proj, state = root / 'proj', root / 'state'
    (proj / '.konputer').mkdir(parents=True)
    (proj / 'n.json').write_text('{"icon": "check", "value": 2, "cells": [1, 0, 5], "state": "nonsense", "say": "hi"}')
    conf_path(proj).write_text(json.dumps([
        {'id': 'n', 'source': {'file': 'n.json'}},
        {'id': 'r', 'source': {'cmd': 'echo \'{"icon":"people","dots":99,"state":"warn"}\''}},
        {'id': 'bad', 'source': {'cmd': 'false'}},
        {'id': 'out', 'source': {'file': '../escape.json'}},
        {'id': 'noshape', 'source': {'cmd': 'echo \'{"icon":"rocket"}\''}},
        {'id': 'nosource'}]))
    got = collect(proj, state, now=1000)
    assert not got['approved'] and all(not w['ok'] for w in got['widgets']), got
    assert len(got['widgets']) == 5, got                     # the one without a source is dropped
    approve(proj, state)
    got = {w['id']: w for w in collect(proj, state, now=2000)['widgets']}
    assert got['n']['data'] == {'icon': 'check', 'state': 'ok', 'say': 'hi', 'svg': ICON_PATHS['check'], 'value': 2, 'cells': [1, 0, 1]}, got
    assert got['r']['data']['dots'] == 24 and got['r']['data']['state'] == 'warn', got
    assert not got['bad']['ok'] and not got['out']['ok'] and not got['noshape']['ok'], got
    conf_path(proj).write_text(conf_path(proj).read_text() + ' ')   # edited after approval
    assert not is_approved(proj, state)
    assert all(not w['ok'] for w in collect(proj, state, now=2001)['widgets'])   # cache cannot leak past it
    _CACHE.clear()
    return 'widgets ok'


if __name__ == '__main__':
    import paths
    state = paths.STATE
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'selftest'
    if cmd == 'selftest':
        print(selftest())
    elif cmd == 'suggest' and len(sys.argv) > 2:
        print(json.dumps(parts.suggest(sys.argv[2]), indent=1))
    elif cmd in ('show', 'approve') and len(sys.argv) > 2:
        print(approve(sys.argv[2], state) if cmd == 'approve' else json.dumps(collect(sys.argv[2], state), indent=1))
    else:
        print(__doc__)
