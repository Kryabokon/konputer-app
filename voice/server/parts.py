"""The widget parts: ready readers any project picks by name in its .konputer/widgets.json, no script
of its own (s29: "enough parts that it universally adjusts"). Each returns what the strip draws
(icon, value, dots, cells or progress, state) and the sentence a tap puts in the chat (say).

  container  {"part": "container", "name": "valheim", "count": "peers (\\d+)", "figures": true, "names": true}
  checklist  {"part": "checklist", "file": "context/to-check.md"}   ("show": "waiting" for the outstanding count)
  git        {"part": "git"}
  service    {"part": "service", "unit": "comms.service"}  or  {"part": "service", "url": "http://127.0.0.1:3001"}
  folder     {"part": "folder", "path": "notes"}

`suggest(project_dir)` proposes parts from what is in the folder; nothing is used until approved.
"""
import re
import subprocess
import time
import urllib.request
from pathlib import Path

import addons

PARTS = ('container', 'checklist', 'git', 'service', 'folder') + (('projector', 'brightness', 'battery') if addons.module('tv') else ())   # the TV add-on's three
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')
T = 4


def _sh(args, cwd=None) -> str:
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=T, stdin=subprocess.DEVNULL)
    return r.stdout if r.returncode == 0 else ''


def _ago(sec: float) -> str:
    sec = max(0, int(sec))
    for unit, n in (('day', 86400), ('hour', 3600), ('minute', 60)):
        if sec >= n:
            k = sec // n
            return f"{k} {unit}{'s' if k > 1 else ''} ago"
    return 'just now'


def _inside(project_dir: Path, rel: str) -> Path:
    p = (project_dir / rel).resolve()
    if p != project_dir.resolve() and project_dir.resolve() not in p.parents:
        raise ValueError('path outside the project')
    return p


def container(project_dir: Path, w: dict) -> dict:
    name = str(w.get('name', ''))
    if not NAME_RE.match(name):
        raise ValueError('bad container name')
    out = container_read(name, w)
    out.setdefault('act', f'Check on the {name} container.' if out['state'] != 'alert' else f'The {name} container is down. Find out why.')
    return out


def container_read(name: str, w: dict) -> dict:
    up = _sh(['docker', 'inspect', '-f', '{{.State.Running}}', name]).strip() == 'true'
    figures = bool(w.get('figures'))
    if not up:
        return {'icon': 'people' if figures else 'box', 'dots': 0, 'state': 'alert', 'say': f'{name} is down.'} if figures \
            else {'icon': 'box', 'state': 'alert', 'say': f'{name} is down.'}
    if not w.get('count'):
        return {'icon': 'box', 'state': 'ok', 'say': f'{name} is running.'}
    hits = re.findall(str(w['count'])[:80], _sh(['docker', 'logs', '--tail', '20', name]))
    if not hits:
        return {'icon': 'people' if figures else 'box', 'dots': 0, 'state': 'warn',
                'say': f"{name} is running, but its log hasn't said the count yet."}
    n = int(hits[-1] if isinstance(hits[-1], str) else hits[-1][0])
    out = {'icon': 'people' if figures else 'box', 'state': 'ok', 'say': f'{name} is running, {n} now.'}
    out['dots' if figures else 'value'] = n
    if w.get('names') and figures:                 # who, from the spawn lines (s29: a box per player)
        out['people'] = _online(name, n)
        if out['people']:
            out['say'] = f"{name} is running. On now: {', '.join(out['people'])}."
    return out


ZDOID = re.compile(r'Got character ZDOID from (.+?) : (-?\d+):\d+|Destroying abandoned non persistent zdo \d+:\d+ owner (\d+)')


def _online(name: str, n: int) -> list:
    """The players on now, from Valheim's own log: a spawn line ties a name to its player id, and a
    logout destroys that id's objects ("Destroying abandoned ... owner <id>"). The newest n still on,
    n being the count the log just gave."""
    if n <= 0:
        return []
    r = subprocess.run(['docker', 'logs', '--tail', '60000', name], capture_output=True, text=True, timeout=T,
                       stdin=subprocess.DEVNULL)   # not --since: a broken line in the log makes it fail
    on = {}                                        # name -> id, in the order they came on
    for m in ZDOID.finditer(r.stdout + '\n' + r.stderr):
        if m.group(3):
            for who in [w for w, i in on.items() if i == m.group(3)]:
                del on[who]
        elif m.group(2) != '0':
            on.pop(m.group(1).strip()[:16], None)
            on[m.group(1).strip()[:16]] = m.group(2)
    return list(on)[-n:]


def checklist(project_dir: Path, w: dict) -> dict:
    p = _inside(project_dir, str(w.get('file', '')))
    done, failed, left = 0, [], 0
    for line in p.read_text().splitlines():
        m = re.match(r'\s*[-*] \[(.)\] (.*)', line)
        if not m or m.group(2).startswith('TO DO'):
            continue
        if m.group(1) in 'xX':
            done += 1
        elif m.group(1) == '!':
            name = re.search(r'\*\*(.+?)\*\*', m.group(2))
            failed.append(name.group(1) if name else m.group(2)[:50])
        else:
            left += 1
    total = done + left + len(failed)
    say = (f"{len(failed)} failed: {', '.join(failed)}. " if failed else '') + f'{done} done, {left} waiting.'
    out = {'icon': 'check', 'state': 'warn' if failed else 'ok', 'say': say,
           'act': f"Let's fix the failed checks in {w.get('file')}: {', '.join(failed)}." if failed
           else f"Let's go through the checks in {w.get('file')}."}
    if w.get('show') == 'waiting':                 # the outstanding count, on its own section (s29)
        return {'icon': 'list', 'state': 'ok', 'value': left, 'say': say,
                'act': f"Let's work through the {left} outstanding checks in {w.get('file')}."}
    if failed:                                     # the number to act on (s29), not the whole list
        out['value'] = len(failed)
    elif total <= 48:
        out['cells'] = [1] * done + [0] * (total - done)
    else:
        out['progress'] = done / total if total else 0
    return out


def git(project_dir: Path, w: dict) -> dict:
    last = _sh(['git', 'log', '-1', '--format=%ct'], cwd=project_dir).strip()
    if not last:
        raise ValueError('not a git repo')
    names = [x[3:] for x in _sh(['git', 'status', '--porcelain'], cwd=project_dir).splitlines() if x.strip()]
    dirty = len(names)
    age = time.time() - int(last)
    out = {'icon': 'branch', 'state': 'warn' if dirty and age > 86400 else 'ok',
           'act': "Let's look at the uncommitted work in this project and commit what's ready.",
           'say': f'Last commit {_ago(age)}, ' + (f'{dirty} file{"s" if dirty > 1 else ""} not committed.' if dirty else 'nothing uncommitted.')}
    if dirty:
        out['value'] = dirty
        out['rows'] = names
    return out


def service(project_dir: Path, w: dict) -> dict:
    if w.get('unit'):
        unit = str(w['unit'])
        if not NAME_RE.match(unit):
            raise ValueError('bad unit name')
        state = _sh(['systemctl', '--user', 'is-active', unit]).strip() or \
            subprocess.run(['systemctl', 'is-active', unit], capture_output=True, text=True, timeout=T).stdout.strip()
        ok, what = state == 'active', unit
    else:
        url = str(w.get('url', ''))
        if not re.match(r'^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)', url):
            raise ValueError('url must be on this machine')
        try:
            with urllib.request.urlopen(url, timeout=T) as r:
                ok = r.status < 500
        except Exception:  # noqa: BLE001 - down is an answer, not an error
            ok = False
        what = url
    return {'icon': 'server', 'state': 'ok' if ok else 'alert', 'say': f"{what} is {'up' if ok else 'down'}.",
            'act': f"Check on {what}." if ok else f"{what} is down. Find out why and get it back up."}


def folder(project_dir: Path, w: dict) -> dict:
    p = _inside(project_dir, str(w.get('path', '.')))
    files = [f for f in p.rglob('*') if f.is_file() and not any(part.startswith('.') for part in f.relative_to(p).parts)][:5000]
    if not files:
        return {'icon': 'note', 'state': 'ok', 'say': f'{p.name} is empty.'}
    files.sort(key=lambda f: -f.stat().st_mtime)
    newest = files[0]
    today = sum(1 for f in files if time.time() - f.stat().st_mtime < 86400)
    out = {'icon': 'note', 'state': 'ok', 'act': f"Show me what changed in {w.get('path', '.')} today.",
           'say': f'Newest in {p.name}: {newest.name}, {_ago(time.time() - newest.stat().st_mtime)}. {today} changed today.'}
    out['rows'] = [str(f.relative_to(p)) for f in files[:8]]
    if today:
        out['value'] = today
    return out


def projector(project_dir: Path, w: dict) -> dict:
    """The projector's volume; its panel in the app holds the dial."""
    tv = addons.module('tv')
    got = tv.volume()
    if not got:
        raise ValueError('the projector did not answer')
    return {'icon': 'speaker', 'value': got['v'], 'say': f"Projector volume {got['v']} of {got['max']}."}


def brightness(project_dir: Path, w: dict) -> dict:
    """The projector's brightness; its panel in the app holds the dial."""
    tv = addons.module('tv')
    got = tv.brightness()
    if not got:
        raise ValueError('the projector did not answer')
    return {'icon': 'sun', 'value': got['v'], 'say': f"Projector brightness {got['v']} percent."}


def battery(project_dir: Path, w: dict) -> dict:
    """The projector's real charge. Android only reports a dummy 42; the maker's service logs the real one every minute."""
    tv = addons.module('tv')
    if not tv.TV_ADB:
        raise ValueError('TV_PROJECTOR is not set')
    log = _sh(['adb', '-s', tv.TV_ADB, 'logcat', '-d', '-s', 'MicrocastService:I'])
    hits = re.findall(r'isCharging:(true|false) sBatteryCapacity:(\d+)', log)
    if not hits:
        raise ValueError('the projector has not said its charge')
    on, n = hits[-1][0] == 'true', int(hits[-1][1])
    return {'icon': 'battery', 'value': n, 'state': 'warn' if n <= 20 and not on else 'ok',
            'say': f"Projector battery {n} percent{', charging' if on else ''}."}


def stamp(project_dir, w: dict):
    """A cheap sign of change (file times), so the widget rereads the moment its source changes
    rather than on its timer (s29: "reduce delay to seconds"). None: no such sign, the timer decides."""
    d = Path(project_dir)
    try:
        if w['part'] in ('projector', 'brightness'):
            return addons.module('tv').VOL_SET
        if w['part'] == 'checklist':
            return _inside(d, str(w.get('file', ''))).stat().st_mtime_ns
        if w['part'] == 'git':
            g = d / '.git'
            return tuple((g / f).stat().st_mtime_ns if (g / f).exists() else 0 for f in ('index', 'HEAD', 'ORIG_HEAD', 'logs/HEAD'))
        if w['part'] == 'folder':
            p = _inside(d, str(w.get('path', '.')))
            return max([p.stat().st_mtime_ns] + [c.stat().st_mtime_ns for c in p.iterdir() if c.is_dir()][:200])
    except (OSError, ValueError):
        return None
    return None


def run(project_dir: Path, w: dict) -> dict:
    return {'container': container, 'checklist': checklist, 'git': git, 'service': service,
            'folder': folder, 'projector': projector, 'brightness': brightness, 'battery': battery}[w['part']](Path(project_dir), w)


def suggest(project_dir) -> list:
    """Parts that fit what is in the folder. A proposal for the human, never used by itself."""
    d, out = Path(project_dir), []
    if (d / '.git').exists():
        out.append({'id': 'git', 'part': 'git'})
    for f in ('context/to-check.md', 'TODO.md', 'todo.md', 'context/next.md'):
        if (d / f).is_file() and re.search(r'^\s*[-*] \[.\] ', (d / f).read_text(), re.M):
            out.append({'id': 'checks', 'part': 'checklist', 'file': f})
            break
    for f in ('notes', 'scenes', 'drafts'):
        if (d / f).is_dir():
            out.append({'id': f, 'part': 'folder', 'path': f})
            break
    return out
