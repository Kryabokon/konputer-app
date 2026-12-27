"""status — what the phone's status strip shows: session name, model, context use, statusline.

Reads Claude Code's own session JSONL (the file the terminal renders) and runs the user's
statusline command with the same payload shape Claude Code would hand it. stdlib only.
"""
import json
import re
import subprocess
import time
from pathlib import Path

import paths

PROJECTS_DIR = paths.SESSIONS

_ANSI = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')

DISPLAY_NAMES = {
    'claude-opus-5': 'Opus 5',
    'claude-sonnet-5': 'Sonnet 5',
    'claude-haiku-4-5-20251001': 'Haiku 4.5',
    'claude-fable-5-1': 'Fable 5.1',
}


def session_paths(conf, sid):
    """-> (jsonl_path, session_dir) for this session under the project's slug directory."""
    slug = str(Path(conf['PROJECT_DIR'])).replace('/', '-')
    base = PROJECTS_DIR / slug
    return base / f'{sid}.jsonl', base / sid


def _events(jsonl: Path):
    if not jsonl.is_file():
        return
    for line in jsonl.read_text(errors='replace').splitlines():
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            yield ev


def _first_string(obj):
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        for v in obj.values():
            s = _first_string(v)
            if s:
                return s
    if isinstance(obj, list):
        for v in obj:
            s = _first_string(v)
            if s:
                return s
    return ''


def _user_text(ev) -> str:
    content = (ev.get('message') or {}).get('content')
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return '\n'.join(b.get('text', '') for b in content
                         if isinstance(b, dict) and b.get('type') == 'text').strip()
    return ''


def session_summary(jsonl: Path, sdir: Path):
    """One pass over a session file -> {'name', 'ai_title', 'turns'}.

    name: <session dir>/custom-title.json if present, else the last custom-title line.
    turns: user lines carrying the human's own words (string or text blocks); hook
    injections and tool results — which start with '<' or are not text — are not turns.
    """
    name, ai_title, turns = '', '', 0
    ct = sdir / 'custom-title.json'
    fixed = False
    if ct.is_file():
        try:
            name = _first_string(json.loads(ct.read_text()))
            fixed = bool(name)
        except (ValueError, OSError):
            name = ''
    for ev in _events(jsonl):
        t = ev.get('type')
        if t == 'user':
            text = _user_text(ev)
            if text and not text.startswith('<'):
                turns += 1
        elif t == 'custom-title' and not fixed:
            name = str(ev.get('customTitle') or '') or name
        elif t == 'ai-title':
            ai_title = str(ev.get('aiTitle') or '') or ai_title
    return {'name': name, 'ai_title': ai_title, 'turns': turns}


def session_name(conf, sid):
    """-> {'name': custom title or '', 'ai_title': the model's own title or ''}."""
    jsonl, sdir = session_paths(conf, sid)
    s = session_summary(jsonl, sdir)
    return {'name': s['name'], 'ai_title': s['ai_title']}


def _iso(ts: float) -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S%z', time.localtime(ts))


def list_sessions(conf, limit: int = 20, min_bytes: int = 1024, project_dir=None):
    """A project's session files, newest first: [{sid, name, ai_title, modified, turns}].

    Files under min_bytes are skipped — a session that never got past its first prompt is
    not something anyone wants to switch back into.

    project_dir overrides the configured PROJECT_DIR, which is what makes the picker able to
    list more than the one project the server is pointed at.
    """
    slug = str(Path(project_dir or conf['PROJECT_DIR'])).replace('/', '-')
    base = PROJECTS_DIR / slug
    if not base.is_dir():
        return []
    files = []
    for f in base.glob('*.jsonl'):
        try:
            st = f.stat()
        except OSError:
            continue
        if st.st_size >= min_bytes:
            files.append((st.st_mtime, f))
    files.sort(key=lambda x: x[0], reverse=True)
    out = []
    for mtime, f in files[:limit]:
        s = session_summary(f, base / f.stem)
        out.append({'sid': f.stem, 'name': s['name'], 'ai_title': s['ai_title'],
                    'modified': _iso(mtime), 'turns': s['turns']})
    return out


TMUX_PROJECTS_CONF = paths.PROJECTS


def _tmux_sessions() -> set:
    """The tmux sessions running now; a project's session carries its name."""
    try:
        r = subprocess.run(['tmux', 'list-sessions', '-F', '#{session_name}'], capture_output=True, text=True, timeout=3)
        return set(r.stdout.split('\n')) - {''}
    except (OSError, subprocess.SubprocessError):
        return set()


def _last_used(path: str) -> float:
    """When the project's newest Claude session was last written, 0 for never."""
    try:
        return max((f.stat().st_mtime for f in (PROJECTS_DIR / path.replace('/', '-')).glob('*.jsonl')), default=0)
    except OSError:
        return 0


def file_busy(f: Path) -> bool:
    """Is this session file mid-turn? Its last user/assistant event says: an assistant message that ended
    its turn = idle, anything after it (a prompt, a tool result, a message still calling tools) = working.
    Untouched for 15 minutes counts as idle, so a crashed turn cannot look busy forever. An interrupted
    turn and a local command (/model) end nothing and start nothing: they leave the chat idle."""
    try:
        st = f.stat()
        if time.time() - st.st_mtime > 900:
            return False
        with open(f, 'rb') as fh:
            fh.seek(max(0, st.st_size - 262144))
            lines = fh.read().decode(errors='replace').splitlines()
    except OSError:
        return False
    local = False
    for line in reversed(lines):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        msg = ev.get('message') if isinstance(ev.get('message'), dict) else {}
        if ev.get('type') == 'assistant':
            if msg.get('model') == '<synthetic>':
                continue
            return msg.get('stop_reason') not in ('end_turn', 'stop_sequence', 'max_tokens')
        if ev.get('type') == 'system' and str(ev.get('content') or '').startswith('<local-command-stdout'):
            local = True                           # /clear writes its output as a system line, not a user one
            continue
        if ev.get('type') == 'user':
            if ev.get('isMeta') or ev.get('isCompactSummary'):
                continue
            c = msg.get('content')
            if isinstance(c, list):
                c = next((b.get('text') for b in c if isinstance(b, dict) and b.get('type') == 'text'), '')
            c = str(c or '').lstrip()
            if c.startswith('[Request interrupted'):
                return False
            if c.startswith('<local-command'):
                local = True
                continue
            if local and c.startswith('<command-'):
                local = False
                continue
            return True
    return False


def project_busy(path) -> bool:
    """Is any chat in this project mid-turn?"""
    try:
        return any(file_busy(f) for f in (PROJECTS_DIR / str(path).replace('/', '-')).glob('*.jsonl'))
    except OSError:
        return False


def list_projects(conf):
    """Registered projects, newest-relevant first: [{name, path, current}].

    The source is the boot restart protocol's own registry, ~/.config/tmux-projects.conf —
    the same file `tools/fleet/new-project.sh` appends to when a project is commissioned. Read
    only; this never writes it, and a project missing from it is simply not shown.

    The server's own PROJECT_DIR is always included even if unregistered, so the app can never
    lose sight of the project it is actually pointed at.
    """
    cur = str(Path(conf['PROJECT_DIR']))
    found = {}
    if TMUX_PROJECTS_CONF.is_file():
        try:
            for line in TMUX_PROJECTS_CONF.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                parts = line.split()
                if len(parts) >= 2:
                    found[str(Path(paths.expand(parts[1])))] = parts[0]
        except OSError:
            pass
    found.setdefault(cur, Path(cur).name)
    up = _tmux_sessions()
    items = [{'name': n, 'path': p, 'current': p == cur, 'live': n in up, 'used': _last_used(p), 'busy': project_busy(p)} for p, n in found.items()]
    items.sort(key=lambda x: (not x['current'], x['name']))
    return items


def display_name(model_id: str) -> str:
    mid = model_id or ''
    base = mid.replace('[1m]', '')
    if base in DISPLAY_NAMES:
        return DISPLAY_NAMES[base] + (' (1M)' if '[1m]' in mid else '')
    m = re.fullmatch(r'claude-(opus|sonnet|haiku|fable)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?', base)
    if m:                                         # a newer release of a known family names itself
        return f'{m[1].capitalize()} {m[2]}' + (f'.{m[3]}' if m[3] else '') + (' (1M)' if '[1m]' in mid else '')
    return mid


def parse_windows(conf) -> dict:
    """CONTEXT_WINDOWS='model-id=tokens,model-id=tokens' -> {id: int}. Unknown models fall
    back to 200k (1M with the [1m] marker); this is how a model the code has never heard of
    stops reading as 217% of its window."""
    out = {}
    for part in str((conf or {}).get('CONTEXT_WINDOWS', '') or '').split(','):
        if '=' in part:
            k, v = part.split('=', 1)
            try:
                out[k.strip()] = int(v.strip().lower().replace('k', '000').replace('m', '000000'))
            except ValueError:
                pass
    return out


# Windows the code is sure of. Anything else is 'unknown' until CONTEXT_WINDOWS says otherwise.
KNOWN_WINDOWS = {'claude-opus-5': 200_000, 'claude-sonnet-5': 200_000,
                 'claude-haiku-4-5-20251001': 200_000}


def context_usage(jsonl: Path, windows: dict | None = None):
    """Token use of the LAST real assistant turn, plus cost/duration from the last cost-state."""
    last_msg, cost = None, None
    for ev in _events(jsonl):
        t = ev.get('type')
        if t == 'assistant':
            msg = ev.get('message') or {}
            if msg.get('model') and msg.get('model') != '<synthetic>':
                last_msg = msg
        elif t == 'cost-state':
            cost = ev
    out = {'model': '', 'used': 0, 'window': None, 'used_percentage': None}
    if last_msg:
        u = last_msg.get('usage') or {}
        used = sum(int(u.get(k) or 0) for k in
                   ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'))
        mid = last_msg['model']
        base = mid.replace('[1m]', '')
        window = (windows or {}).get(mid) or (windows or {}).get(base)
        if not window:
            if '[1m]' in mid:
                window = 1_000_000
            elif base in KNOWN_WINDOWS:
                window = KNOWN_WINDOWS[base]
        # An unknown model gets NO percentage rather than a wrong one: a bar reading 217% is
        # worse than no bar. CONTEXT_WINDOWS in the conf is the override.
        out.update(model=mid, used=used, window=window,
                   used_percentage=(round(used / window * 100, 1) if window else None))
    if cost:
        out['cost_usd'] = cost.get('totalCostUSD')
        out['total_duration_ms'] = cost.get('totalDuration')
    return out


def statusline(conf, payload) -> str:
    """Run the user's statusline command on the payload; '' on any failure."""
    cmd = conf.get('STATUSLINE_CMD') or ''
    if not cmd or not Path(cmd).is_file():
        return ''
    try:
        p = subprocess.run(['bash', cmd], input=json.dumps(payload), capture_output=True,
                           text=True, timeout=5, cwd=conf.get('PROJECT_DIR') or None)
    except (OSError, subprocess.SubprocessError):
        return ''
    if p.returncode != 0:
        return ''
    return _ANSI.sub('', p.stdout).strip()


def live_status(sid: str) -> dict:
    """Claude Code's own statusline payload for this session, as the desk's statusline script
    last saved it (~/.cache/claude-status/<sid>.json). The only source of the real context
    window and the plan's rate limits; {} when the session has never been open at a desk."""
    if not sid or not all(c.isalnum() or c == '-' for c in sid):
        return {}
    try:
        d = json.loads((paths.STATUS_CACHE / f'{sid}.json').read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def borrowed_status(model_id: str) -> dict:
    """For a session no desk has drawn: the plan's rate limits are the account's, so the newest
    saved payload of ANY session holds them (dropped once its window has reset); the context
    window size belongs to the model, so it comes from the newest payload on the same model."""
    base = paths.STATUS_CACHE
    try:
        files = sorted(base.glob('*.json'), key=lambda f: f.stat().st_mtime, reverse=True)[:20]
    except OSError:
        return {}
    out, now = {}, time.time()
    for f in files:
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        rl = d.get('rate_limits') or {}
        if 'rate_limits' not in out and rl and now - f.stat().st_mtime < 5 * 3600 \
                and all((v or {}).get('resets_at', now + 1) > now for v in rl.values() if isinstance(v, dict)):
            out['rate_limits'] = rl
        cw = d.get('context_window') or {}
        if 'context_window' not in out and model_id and (d.get('model') or {}).get('id') == model_id \
                and cw.get('context_window_size'):
            out['context_window'] = {'context_window_size': cw['context_window_size']}
        if len(out) == 2:
            break
    return out


_SL_CACHE = {'key': None, 'at': 0.0, 'text': ''}
_SL_TTL = 2.0


def build_status(conf, sid, extra=None):
    sid = sid or ''
    jsonl, _sdir = session_paths(conf, sid) if sid else (Path('/nonexistent'), None)
    names = session_name(conf, sid) if sid else {'name': '', 'ai_title': ''}
    ctx = context_usage(jsonl, parse_windows(conf))
    live = live_status(sid)
    if not live:                  # never open at a desk: borrow what is account-wide or per-model
        live = borrowed_status(ctx['model'])
    lcw = live.get('context_window') or {}
    if lcw.get('context_window_size'):
        # The window Claude Code itself reports beats any guess. Usage comes from the JSONL when it
        # has it (it moves with every turn, the cache only when the desk redraws its line).
        win = int(lcw['context_window_size'])
        used = ctx['used'] or int((lcw.get('used_percentage') or 0) * win / 100)
        ctx.update(window=win, used=used, used_percentage=round(used / win * 100, 1) if win else None)
    rate = live.get('rate_limits') or borrowed_status(ctx['model']).get('rate_limits') or None   # a desk line
    # drawn before a window reset carries none: the account-wide newest (phone turns too) fills in
    mid = ctx['model']
    model = {'id': mid, 'display_name': display_name(mid)}
    pdir = conf['PROJECT_DIR']
    now = time.monotonic()
    if _SL_CACHE['key'] == sid and now - _SL_CACHE['at'] < _SL_TTL:
        text = _SL_CACHE['text']
    else:
        payload = {
            'hook_event_name': 'Status', 'session_id': sid, 'transcript_path': str(jsonl),
            'cwd': pdir, 'workspace': {'current_dir': pdir, 'project_dir': pdir},
            'model': model,
            'context_window': {'context_window_size': ctx['window'],
                               'used_percentage': ctx['used_percentage']},
            'comms': True,          # tells the statusline script not to cache this one
        }
        if rate:
            payload['rate_limits'] = rate
        text = statusline(conf, payload)
        _SL_CACHE.update(key=sid, at=now, text=text)
    out = {
        'name': names['name'], 'ai_title': names['ai_title'], 'session': sid, 'model': model,
        'context': {'used': ctx['used'], 'window': ctx['window'],
                    'used_percentage': ctx['used_percentage']},
        'cost_usd': ctx.get('cost_usd'), 'statusline': text, 'rate_limits': rate,
    }
    if extra:
        out.update(extra)
    return out


if __name__ == '__main__':
    import shutil
    import sys
    import tempfile
    if '--selftest' in sys.argv:
        fix = Path(__file__).resolve().parent / 'fixtures' / 'session-sample.jsonl'
        assert fix.is_file(), fix
        bf = Path(tempfile.mkdtemp()) / 'b.jsonl'
        A = lambda stop: {'type': 'assistant', 'message': {'model': 'm', 'stop_reason': stop}}
        U = lambda t, **k: {'type': 'user', 'message': {'content': t}, **k}
        done, cmd, out_ = A('end_turn'), U('<command-name>/model</command-name>'), U('<local-command-stdout>ok</local-command-stdout>')
        for evs, want in (([done], False), ([done, U('hi')], True), ([A('tool_use')], True), ([done, cmd, out_], False),
                          ([done, cmd], True), ([done, U('hi'), cmd, out_], True), ([A('tool_use'), U([{'type': 'text', 'text': '[Request interrupted by user]'}])], False),
                          ([done, U('x', isMeta=True)], False), ([A('tool_use'), U([{'type': 'tool_result'}])], True)):
            bf.write_text('\n'.join(json.dumps(e) for e in evs))
            assert file_busy(bf) is want, evs
        clear = [U('<command-name>/clear</command-name>'), {'type': 'system', 'subtype': 'local_command', 'content': '<local-command-stdout></local-command-stdout>'}]
        for evs, want in ((clear, False), (clear + [U('hi')], True)):          # a cleared chat is idle until something is said
            bf.write_text('\n'.join(json.dumps(e) for e in evs))
            assert file_busy(bf) is want, evs
        cu = context_usage(fix)
        assert cu['model'] == 'claude-fable-5-1', cu
        assert cu['used'] == 900 + 41000 + 2100, cu          # the last REAL assistant line
        assert cu['window'] is None and cu['used_percentage'] is None, cu     # unknown model: no bar
        cu2 = context_usage(fix, {'claude-fable-5-1': 1_000_000})
        assert cu2['window'] == 1_000_000 and cu2['used_percentage'] == 4.4, cu2  # override: a real bar
        assert cu['cost_usd'] == 0.0421 and cu['total_duration_ms'] == 54321, cu
        assert display_name('claude-fable-5-1') == 'Fable 5.1'
        assert display_name('claude-haiku-4-5-20251001') == 'Haiku 4.5'
        assert display_name('claude-opus-5') == 'Opus 5'
        assert display_name('claude-sonnet-5') == 'Sonnet 5'
        assert display_name('claude-opus-5-6') == 'Opus 5.6' and display_name('claude-opus-5-6[1m]') == 'Opus 5.6 (1M)'
        assert display_name('claude-mystery-9') == 'claude-mystery-9'
        assert display_name('') == ''
        # session_name against a scratch projects dir built from the fixture
        td = Path(tempfile.mkdtemp())
        try:
            conf = {'PROJECT_DIR': '/srv/sample', 'STATUSLINE_CMD': ''}
            PROJECTS_DIR = td
            jsonl, sdir = session_paths(conf, 'sample-0001')
            assert jsonl.parent.name == '-srv-sample' and sdir.name == 'sample-0001'
            jsonl.parent.mkdir(parents=True)
            shutil.copy(fix, jsonl)
            n = session_name(conf, 'sample-0001')
            assert n == {'name': 'Teapot enquiry', 'ai_title': 'Sample teapot capacity'}, n
            assert session_summary(jsonl, sdir)['turns'] == 2
            ls = list_sessions(conf, min_bytes=1)
            assert [s['sid'] for s in ls] == ['sample-0001'] and ls[0]['turns'] == 2, ls
            assert ls[0]['modified'] and ls[0]['name'] == 'Teapot enquiry'
            assert list_sessions(conf, min_bytes=1 << 20) == []      # under the size floor
            sdir.mkdir()
            (sdir / 'custom-title.json').write_text(json.dumps({'customTitle': 'Renamed'}))
            assert session_name(conf, 'sample-0001')['name'] == 'Renamed'
            st = build_status(conf, 'sample-0001', {'in_flight': False})
            assert st['name'] == 'Renamed' and st['model']['display_name'] == 'Fable 5.1'
            assert st['context']['used_percentage'] is None and st['in_flight'] is False   # unknown model, no override
            assert st['statusline'] == ''                    # no STATUSLINE_CMD -> ''
            assert _ANSI.sub('', '\x1b[38;2;1;2;3mhi\x1b[0m') == 'hi'
        finally:
            shutil.rmtree(td, ignore_errors=True)
        print('OK')
    else:
        conf = {'PROJECT_DIR': str(paths.HOME_PROJECT),
                'STATUSLINE_CMD': str(paths.STATUSLINE)}
        print(json.dumps(build_status(conf, sys.argv[1] if len(sys.argv) > 1 else ''), indent=1))
