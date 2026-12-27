"""sessionlog — a plain record of every voice exchange, one file per session, per project.

Written by the server, never by a model: what the human said, and what answered — the local
model or Claude, each named with its model — appended as it happens. Nothing is summarised,
nothing is generated. Any reader can use it: a human, Claude (it is a file in the project), or
the local model (comms.py hands it a log as context on request).

    <project>/.comms/sessions/<project>-<YYYY-MM-DD>-<count>.md

The count is the project's own, one up for each session said from the phone. A session is found by
the id in the file's first line, never by its name. Files from before 2026-12-23 were called
<YYYY-MM-DD>_<sid8>.md: adopt() renames them, `renamed.json` beside them keeps old name -> new name,
and an old name still opens its file.

Inside the project, so a project carries its own history wherever it goes (the deployable
shape is a main folder of project subfolders). `.comms/` is added to the repo's local
.git/info/exclude — never to a tracked .gitignore — so the log is never committed by accident.

Claude's replies are recorded as SPOKEN, i.e. after speakable() — the full text with its
markdown is in Claude Code's own transcript, whose path each log names in its header.

stdlib only.
"""
import json
import os
import re
import threading
import time
from pathlib import Path

DIRNAME = '.comms'
_LOCK = threading.Lock()
_SAFE = re.compile(r'[^A-Za-z0-9_-]')


def log_dir(project_dir) -> Path:
    return Path(project_dir) / DIRNAME / 'sessions'


def _exclude(project_dir: Path):
    """Keep .comms/ out of git without touching a tracked file."""
    ex = project_dir / '.git' / 'info' / 'exclude'
    if not ex.parent.is_dir():
        return
    try:
        cur = ex.read_text() if ex.is_file() else ''
        if f'/{DIRNAME}/' not in cur.split():
            with open(ex, 'a') as f:
                f.write(('' if cur.endswith('\n') or not cur else '\n') + f'/{DIRNAME}/\n')
    except OSError:
        pass


_OLD = re.compile(r'^(\d{4}-\d{2}-\d{2})_([A-Za-z0-9_-]{1,8})\.md$')
_NEW = re.compile(r'^(.+)-(\d{4}-\d{2}-\d{2})-(\d{3,})\.md$')
_HEAD = re.compile(r'^# (.*?) · voice session (\S+)')
_KEYS = {}                                     # path -> the session's short id; a file's first line never changes


def short(sid: str) -> str:
    return _SAFE.sub('', sid or 'nosession')[:8] or 'nosession'


def _head(p: Path) -> tuple:
    """(project, short session id) from a log's first line; ('', '') when it has none."""
    try:
        with open(p, errors='replace') as f:
            m = _HEAD.match(f.readline())
    except OSError:
        return '', ''
    return (m[1], short('' if m[2] == '(none)' else m[2])) if m else ('', '')


def key_of(p: Path) -> str:
    """The short id of the session a log belongs to."""
    k = _KEYS.get(str(p))
    if not k:
        m = _OLD.match(p.name)
        k = m[2] if m else _head(p)[1]
        if k:
            _KEYS[str(p)] = k
    return k


def day_of(name: str) -> str:
    """The day in a log's name, old style or new ('' if none)."""
    m = _OLD.match(name)
    if m:
        return m[1]
    m = _NEW.match(name)
    return m[2] if m else ''


def old_name(p: Path) -> str:
    """What this log was called before the rename: a stable label for whoever keyed on it."""
    return f'{day_of(p.name)}_{key_of(p)}.md'


def _count(d: Path) -> int:
    return max((int(m[3]) for m in (_NEW.match(p.name) for p in d.glob('*.md')) if m), default=0) if d.is_dir() else 0


def _label(project: str) -> str:
    return re.sub(r'[^\w-]+', '-', project or '').strip('-') or 'project'


def for_sid(project_dir, sid: str):
    """The log of this session, or None."""
    d, k = log_dir(project_dir), short(sid)
    found = sorted((p for p in d.glob('*.md') if key_of(p) == k), key=lambda p: (day_of(p.name), p.name)) if d.is_dir() else []
    return found[-1] if found else None


def _path_for(project_dir, sid: str, project: str = '') -> Path:
    """One file per session: an existing file for this sid wins (a session spans midnight
    without splitting); otherwise the project, today's date and the next count."""
    d = log_dir(project_dir)
    return for_sid(project_dir, sid) or \
        d / f"{_label(project or Path(project_dir).name)}-{time.strftime('%Y-%m-%d')}-{_count(d) + 1:03d}.md"


def adopt(project_dir, project: str = '') -> dict:
    """Give old-style logs their new names, oldest first; {old: new}. Safe to run again: a project
    with nothing old is left alone. Nothing is deleted and no name is ever taken over."""
    d = log_dir(project_dir)
    if not d.is_dir():
        return {}
    done = {}
    with _LOCK:
        old = [p for p in d.glob('*.md') if _OLD.match(p.name)]
        if not old:
            return {}
        def begun(p):
            m = re.search(r'^Started (\d{4}-\d{2}-\d{2} \d{2}:\d{2})', p.read_text(errors='replace')[:600], re.M)
            return (p.name[:10], m[1] if m else '', p.stat().st_mtime)
        old.sort(key=begun)
        project = project or _head(old[-1])[0] or Path(project_dir).name
        rec = d / 'renamed.json'
        try:
            seen = json.loads(rec.read_text())
        except (OSError, ValueError):
            seen = {}
        n = _count(d)
        plan = {}
        for p in old:
            n += 1
            plan[p.name] = f'{_label(project)}-{p.name[:10]}-{n:03d}.md'
        tmp = rec.with_suffix('.tmp')               # the way back is written before the first rename
        tmp.write_text(json.dumps({**seen, **plan}, indent=1, ensure_ascii=False) + '\n')
        os.replace(tmp, rec)
        for a, b in plan.items():
            if (d / b).exists():
                continue
            os.rename(d / a, d / b)
            done[a] = b
    return done


def append(project_dir, project: str, sid: str, who: str, text: str, model: str = '',
           dur: float = None, transcript_path: str = '') -> Path:
    """Append one entry. who: 'you' | 'local' | 'claude' | 'computer'. Never raises."""
    text = (text or '').strip()
    if not text:
        return None
    try:
        pdir = Path(project_dir)
        with _LOCK:
            p = _path_for(pdir, sid, project)
            new = not p.exists()
            if new:
                p.parent.mkdir(parents=True, exist_ok=True)
                _exclude(pdir)
            label = who + (f' · {model}' if model else '') + (f' · {dur:.1f} s' if dur else '')
            with open(p, 'a') as f:
                if new:
                    f.write(f"# {project} · voice session {sid or '(none)'}\n\n"
                            f"Started {time.strftime('%Y-%m-%d %H:%M %Z')}. Written by the voice "
                            "server, not by a model: every exchange as it happened.\n")
                    if transcript_path:
                        f.write(f"Claude Code's full transcript: `{transcript_path}`\n")
                f.write(f"\n## {time.strftime('%H:%M:%S')} · {label}\n\n{text}\n")
            return p
    except OSError:
        return None


def list_logs(project_dir, limit: int = 30) -> list:
    """[{name, key, size, modified}] newest first; key is the session's short id."""
    d = log_dir(project_dir)
    if not d.is_dir():
        return []
    files = sorted(d.glob('*.md'), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return [{'name': p.name, 'key': key_of(p), 'size': p.stat().st_size,
             'modified': time.strftime('%Y-%m-%d %H:%M', time.localtime(p.stat().st_mtime))}
            for p in files]


def read_log(project_dir, name: str = '', tail: int = 0) -> str:
    """A log's text ('' if none). name '' = the newest; a bare sid prefix or a
    log's old name also matches.
    tail > 0 keeps only the last `tail` characters (for a small model's context)."""
    d = log_dir(project_dir)
    if not d.is_dir():
        return ''
    if not name:
        logs = list_logs(project_dir, 1)
        if not logs:
            return ''
        name = logs[0]['name']
    name = Path(name).name                     # never a path out of the log dir
    p = d / name
    if not p.is_file():
        m = _OLD.match(name)
        p = for_sid(project_dir, m[2] if m else name) if name else None
        if not p:
            return ''
    text = p.read_text(errors='replace')
    return text[-tail:] if tail else text


if __name__ == '__main__':
    import sys
    import tempfile
    if '--selftest' in sys.argv:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / '.git' / 'info').mkdir(parents=True)
            append(td, 'demo', 'abcdef1234', 'you', 'Testing.')
            append(td, 'demo', 'abcdef1234', 'local', 'You are testing.', 'llama3.2:3b', 0.8)
            append(td, 'demo', 'abcdef1234', 'claude', 'Done.', 'Opus 5.5', 4.2)
            append(td, 'demo', 'abcdef1234', 'you', '   ')          # empty: skipped
            logs = list_logs(td)
            assert len(logs) == 1 and re.fullmatch(r'demo-\d{4}-\d\d-\d\d-001\.md', logs[0]['name']) and logs[0]['key'] == 'abcdef12', logs
            t = read_log(td)
            assert t.count('\n## ') == 3 and 'local · llama3.2:3b · 0.8 s' in t, t
            assert read_log(td, 'abcdef12') == t and read_log(td, '../../etc/passwd') == ''
            assert '/.comms/' in (Path(td) / '.git' / 'info' / 'exclude').read_text()
            append(td, 'demo', 'abcdef1234', 'you', 'again')
            assert (Path(td) / '.git' / 'info' / 'exclude').read_text().count('.comms') == 1
            append(td, 'demo', 'bbbbbbbb99', 'you', 'another session')
            assert [l['name'][-6:-3] for l in list_logs(td)] in (['002', '001'], ['001', '002'])
        with tempfile.TemporaryDirectory() as td:                    # the rename: order, contents, running session, old names
            d = log_dir(td); d.mkdir(parents=True)
            for nm, at in (('2026-12-02_cccccccc', '2026-12-02 09:00'), ('2026-12-01_bbbbbbbb', '2026-12-01 18:00'), ('2026-12-01_aaaaaaaa', '2026-12-01 08:00')):
                (d / f'{nm}.md').write_text(f'# de mo · voice session {nm[11:]}-1-2\n\nStarted {at} PST. x\n\n## 08:00:00 · you\n\n{nm}\n')
            (d / '2026-12-02_nosessio.md').write_text('# de mo · voice session (none)\n\nStarted 2026-12-02 10:00 PST. x\n')
            got = adopt(td)
            assert got == {'2026-12-01_aaaaaaaa.md': 'de-mo-2026-12-01-001.md', '2026-12-01_bbbbbbbb.md': 'de-mo-2026-12-01-002.md',
                           '2026-12-02_cccccccc.md': 'de-mo-2026-12-02-003.md', '2026-12-02_nosessio.md': 'de-mo-2026-12-02-004.md'}, got
            assert adopt(td) == {} and json.loads((d / 'renamed.json').read_text()) == got
            assert append(td, 'de mo', 'cccccccc-1-2', 'you', 'still going').name == 'de-mo-2026-12-02-003.md'
            assert append(td, 'de mo', '', 'you', 'no session').name == 'de-mo-2026-12-02-004.md'
            assert 'still going' in read_log(td, '2026-12-02_cccccccc.md') and read_log(td, 'de-mo-2026-12-01-001.md').strip().endswith('_aaaaaaaa')
            assert append(td, 'de mo', 'dddddddd', 'you', 'new').name.endswith('-005.md')
            assert old_name(d / got['2026-12-01_bbbbbbbb.md']) == '2026-12-01_bbbbbbbb.md' and read_log(td, 'zzzz') == ''
        print('sessionlog OK')
