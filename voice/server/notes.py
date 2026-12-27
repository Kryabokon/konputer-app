"""Markdown notes by voice, with no model call: make, add, remove, read, save, list.

The local model is text-only and small, so it never touches a file itself; the server does
the file work through these fixed phrasings, and the model only ever sees a file's text.

Bounds, so nothing a mis-heard sentence says can do damage:
- writes land only in <project>/notes/, one flat folder; names are slugs ([a-z0-9-]), so no
  path can be spelled into them;
- reads may open any .md in the project (context files included), never outside it;
- "add" and "remove" fire only for a note that already exists (or one called a "list" /
  "note" outright), so "add a button to the panel" still falls through to Claude;
- nothing is lost for good: remove takes out one list line, save appends, delete moves the
  whole note to notes/.trash/ ("bring back X" restores it), edit changes one matching line.
- "write a note about Y" is the one place the local model writes: it drafts, the server checks
  the draft and saves it as a new note (never over an existing one).

note_verb(text, project_dir, last_reply) -> None (not a notes phrase: route as before) or
a dict: {'say': [(sentence, tag), ...]} to speak, {'ask': question, 'context': text,
'name': title} for the local model to answer about a file, or {'draft': instruction,
'topic': text, 'name': title, 'path': Path} for the local model to write a new note — the
caller hands its text to save_draft().
"""
import difflib
import re
import time
from pathlib import Path

_FILLER = re.compile(r'^(?:hey |ok )?(?:computer|konputer)[,.!?\s]+', re.I)
_ART = r'(?:the\s+|my\s+|a\s+|an\s+|our\s+)?'
_KIND = r'(?:\s+(?:list|note|notes|file|page|doc))?'
READ_MAX_LINES, READ_MAX_CHARS = 25, 1500
SKIP_DIRS = {'.git', 'node_modules', '.phone-inbox', '__pycache__', '.venv', 'venv'}


def _clean(t: str) -> str:
    t = _FILLER.sub('', re.sub(r'\s+', ' ', (t or '').strip()))
    t = re.sub(r'\bфайл(?:с|ы|ов)?\b', 'files', t, flags=re.I)        # speech-to-text drifts into Cyrillic
    t = re.sub(r'^покажи(?:\s+мне)?\s+', 'show me the ', t, flags=re.I)
    return t.rstrip(' .!?')


def slug(name: str) -> str:
    s = re.sub(r'\.md$', '', (name or '').strip().lower())
    s = re.sub(r"^(?:the|my|a|an|our)\s+", '', s)
    s = re.sub(r'\s+(?:list|note|notes|file|page|doc)$', '', s)
    s = re.sub(r"['’]", '', s)
    return re.sub(r'[^a-z0-9]+', '-', s).strip('-')[:60]


def title(s: str) -> str:
    return s.replace('-', ' ').strip().capitalize()


def notes_dir(project_dir) -> Path:
    return Path(project_dir) / 'notes'


def _note(project_dir, name: str) -> Path:
    """The note file for a spoken name, or None if the name has no letters in it."""
    s = slug(name)
    return (notes_dir(project_dir) / f'{s}.md') if s else None


def _md_files(project_dir) -> dict:
    """slug -> path for every .md in the project, notes/ first (a note wins a name clash)."""
    root = Path(project_dir)
    out = {}
    nd = notes_dir(root)
    if nd.is_dir():
        for p in sorted(nd.glob('*.md')):
            out.setdefault(slug(p.stem), p)
    for p in sorted(root.rglob('*.md')):
        rel = p.relative_to(root).parts
        if len(rel) > 4 or any(x in SKIP_DIRS or x.startswith('.') for x in rel[:-1]):
            continue
        out.setdefault(slug(p.stem), p)
    return out


def find_md(project_dir, name: str):
    """The .md a spoken name means: exact slug, then a plural/singular, then a close spelling
    (speech-to-text drifts: 'grocery' for 'groceries')."""
    s = slug(name)
    if s in _IT or (name or '').strip().lower() in _IT:
        p = _LAST.get(str(project_dir))
        return p if p and p.is_file() else None
    if not s:
        return None
    files = _md_files(project_dir)
    forms = (s, s + 's', s[:-1] if s.endswith('s') else None, s[:-1] + 'ies' if s.endswith('y') else None,
             s[:-3] + 'y' if s.endswith('ies') else None, s.replace('-', ''))
    for k in forms:
        if k and k in files:
            _LAST[str(project_dir)] = files[k]
            return files[k]
    close = difflib.get_close_matches(s, list(files), n=1, cutoff=0.82)
    if close:
        _LAST[str(project_dir)] = files[close[0]]
        return files[close[0]]
    return None


def _items(text: str) -> list:
    return [l for l in text.splitlines() if re.match(r'^\s*[-*]\s+', l)]


def _write(p: Path, text: str):
    tmp = p.with_suffix('.md.tmp')
    tmp.write_text(text)
    tmp.replace(p)


def _spoken(p: Path, project_dir) -> str:
    return title(p.stem) if p.parent == notes_dir(project_dir) else f'{p.stem}.md'


def read_blocks(p: Path, project_dir) -> list:
    """A file as (sentence, tag) blocks for the phone: list lines as list items, the rest as
    paragraphs; headings, rules, tables and code are left out. Long files are cut."""
    try:
        text = p.read_text(errors='replace')
    except OSError:
        return [(f'I could not open {_spoken(p, project_dir)}.', 'p')]
    out, chars, lines, code = [], 0, 0, False
    body = [l for l in text.splitlines()]
    total = sum(1 for l in body if l.strip() and not l.lstrip().startswith('#'))
    for l in body:
        s = l.strip()
        if s.startswith('```'):
            code = not code
            continue
        if code or not s or s.startswith('#') or s.startswith('|') or re.fullmatch(r'[-*_]{3,}', s):
            continue
        m = re.match(r'^(?:[-*]\s+(?:\[[ xX]\]\s+)?|(\d{1,3})[.)]\s+)', s)
        tag = ('ol:' + m.group(1) if m and m.group(1) else 'li') if m else 'p'
        s = re.sub(r'[*_`]+', '', s[m.end():] if m else s).strip()
        if not s:
            continue
        if lines >= READ_MAX_LINES or chars + len(s) > READ_MAX_CHARS:
            left = total - lines
            out.append((f'That is the first {lines} lines; {left} more in the file.', 'p'))
            break
        out.append((s if re.search(r'[.!?:]$', s) else s + '.', tag))
        lines += 1
        chars += len(s)
    if not out:
        return [(f'{_spoken(p, project_dir)} is empty.', 'p')]
    return [(f'{_spoken(p, project_dir)}:', 'p')] + out


def list_notes(project_dir) -> list:
    nd = notes_dir(project_dir)
    names = sorted(p.stem for p in nd.glob('*.md')) if nd.is_dir() else []
    if not names:
        return [('There are no notes yet. Say "make a list called" and a name to start one.', 'p')]
    return [(f'{len(names)} note{"s" if len(names) != 1 else ""}:', 'p')] + [(title(n) + '.', 'li') for n in names]


def dictate(project_dir, text: str) -> str:
    """Dictation mode: the words as heard, in today's dictation log, each under a log header
    "<project> log: 2026-11-29 1343" (decision 044). -> that header."""
    p = notes_dir(project_dir) / f'dictation-{time.strftime("%Y-%m-%d")}.md'
    p.parent.mkdir(parents=True, exist_ok=True)
    line = '\n'.join(x.strip().lstrip('#').strip() for x in text.strip().splitlines() if x.strip())
    with open(p, 'a', encoding='utf-8') as f:            # appended, never rewritten
        if not f.tell():
            f.write(f'# Dictation {time.strftime("%Y-%m-%d")}\n\n')
        head = f'{Path(project_dir).name} log: {time.strftime("%Y-%m-%d %H%M")}'
        f.write(f'## {head}\n\n{line}\n\n')
    return head


def create(project_dir, name: str) -> list:
    p = _note(project_dir, name)
    if not p:
        return [('I did not catch a name for it.', 'p')]
    if p.exists():
        n = len(_items(p.read_text(errors='replace')))
        return [(f'{title(p.stem)} already exists, with {n} item{"s" if n != 1 else ""}.', 'p')]
    p.parent.mkdir(parents=True, exist_ok=True)
    _write(p, f'# {title(p.stem)}\n\n')
    return [(f'Made {title(p.stem)}. Say "add" something "to {title(p.stem).lower()}".', 'p')]


def add(project_dir, item: str, name: str, may_create: bool) -> list:
    p = _note(project_dir, name)
    if not p or not item.strip():
        return None
    if not p.exists():
        if not may_create:
            return None
        p.parent.mkdir(parents=True, exist_ok=True)
        _write(p, f'# {title(p.stem)}\n\n')
    text = p.read_text(errors='replace')
    items = [i.strip() for i in re.split(r',\s*(?:and\s+)?|\s+and\s+', item) if i.strip()] \
        if ',' in item else [item.strip()]
    text = text.rstrip('\n') + ('\n\n' if text.rstrip().splitlines()[-1:] and
                                 text.rstrip().splitlines()[-1].startswith('#') else '\n') + ''.join(f'- {i}\n' for i in items)
    _write(p, text if text.startswith('#') else text.lstrip('\n'))
    n = len(_items(text))
    what = items[0] if len(items) == 1 else f'{len(items)} items'
    return [(f'Added {what} to {title(p.stem)}; {n} item{"s" if n != 1 else ""} now.', 'p')]


def remove(project_dir, item: str, name: str) -> list:
    p = _note(project_dir, name)
    if not p or not p.exists():
        return None
    lines = p.read_text(errors='replace').splitlines()
    want = item.strip().lower()
    hits = [i for i, l in enumerate(lines) if re.match(r'^\s*[-*]\s+', l) and want in l.lower()]
    if not hits:
        return [(f'{title(p.stem)} has no item with "{item}" in it.', 'p')]
    if len(hits) > 1:
        return [(f'{len(hits)} items in {title(p.stem)} match "{item}"; say more of it.', 'p')]
    gone = re.sub(r'^\s*[-*]\s+', '', lines.pop(hits[0]))
    _write(p, '\n'.join(lines) + '\n')
    n = len(_items('\n'.join(lines)))
    return [(f'Took {gone} off {title(p.stem)}; {n} left.', 'p')]


def save(project_dir, name: str, reply: str) -> list:
    p = _note(project_dir, name)
    if not p:
        return [('I did not catch a name to save it as.', 'p')]
    reply = re.sub(r'[ \t]{2,}', ' ', re.sub(r'\[\[(?:show|blk):[^\]]*\]\]', '', reply or '')).strip()
    if not reply:
        return [('There is no reply to save yet.', 'p')]
    p.parent.mkdir(parents=True, exist_ok=True)
    old = p.read_text(errors='replace').rstrip('\n') if p.exists() else f'# {title(p.stem)}'
    _write(p, old + '\n\n' + reply + '\n')
    return [(('Added that to ' if old.count('\n') else 'Saved that as ') + title(p.stem) + '.', 'p')]


def trash_dir(project_dir) -> Path:
    return notes_dir(project_dir) / '.trash'


def _own_note(project_dir, name: str):
    """An existing note in notes/ for a spoken name (spelling drift allowed), else None.
    Only notes/ — delete, edit and rename never reach a context file."""
    s = slug(name)
    nd = notes_dir(project_dir)
    if (name or '').strip().lower() in _IT or s in _IT:      # "delete it": the note last touched
        p = _LAST.get(str(project_dir))
        return p if p and p.is_file() and p.parent == nd else None
    if not s or not nd.is_dir():
        return None
    files = {p.stem: p for p in nd.glob('*.md')}
    forms = (s, s + 's', s[:-1] if s.endswith('s') else None, s[:-1] + 'ies' if s.endswith('y') else None,
             s[:-3] + 'y' if s.endswith('ies') else None)
    for k in forms:
        if k and k in files:
            return files[k]
    close = difflib.get_close_matches(s, list(files), n=1, cutoff=0.82)
    return files[close[0]] if close else None


def delete(project_dir, name: str) -> list:
    p = _own_note(project_dir, name)
    if not p:
        return None                               # not a note: "delete the old branch" is Claude's
    td = trash_dir(project_dir)
    td.mkdir(parents=True, exist_ok=True)
    p.replace(td / f'{p.stem}--{int(time.time())}.md')
    return [(f'Deleted {title(p.stem)}. Say "bring back {title(p.stem).lower()}" to undo it.', 'p')]


def restore(project_dir, name: str) -> list:
    s = slug(name)
    td = trash_dir(project_dir)
    gone = sorted(td.glob('*--*.md'), key=lambda q: q.stat().st_mtime) if td.is_dir() else []
    stems = {q.name.rsplit('--', 1)[0] for q in gone}
    close = difflib.get_close_matches(s, list(stems), n=1, cutoff=0.82) if s and s not in stems else [s]
    hits = [q for q in gone if close and q.name.rsplit('--', 1)[0] == close[0]]
    if not hits:
        return None
    dest = notes_dir(project_dir) / f'{close[0]}.md'
    if dest.exists():
        return [(f'There is already a note called {title(close[0])}; delete or rename it first.', 'p')]
    hits[-1].replace(dest)
    return [(f'Brought back {title(close[0])}.', 'p')]


def edit(project_dir, old: str, new: str, name: str) -> list:
    p = _own_note(project_dir, name)
    if not p or not old.strip() or not new.strip():
        return None
    lines = p.read_text(errors='replace').splitlines()
    want = old.strip().lower()
    hits = [i for i, l in enumerate(lines) if not l.lstrip().startswith('#') and want in l.lower()]
    if not hits:
        return [(f'{title(p.stem)} has no line with "{old}" in it.', 'p')]
    if len(hits) > 1:
        return [(f'{len(hits)} lines in {title(p.stem)} have "{old}"; say more of it.', 'p')]
    l = lines[hits[0]]
    i = l.lower().index(want)
    lines[hits[0]] = l[:i] + new.strip() + l[i + len(want):]
    _write(p, '\n'.join(lines) + '\n')
    return [(f'Changed {old} to {new} in {title(p.stem)}.', 'p')]


def rename(project_dir, name: str, to: str) -> list:
    p = _own_note(project_dir, name)
    if not p:
        return None
    q = _note(project_dir, to)
    if not q:
        return [('I did not catch the new name.', 'p')]
    if q.exists():
        return [(f'There is already a note called {title(q.stem)}.', 'p')]
    text = p.read_text(errors='replace')
    text = re.sub(r'^# .*$', f'# {title(q.stem)}', text, count=1, flags=re.M)
    _write(q, text)
    p.unlink()
    return [(f'Renamed {title(p.stem)} to {title(q.stem)}.', 'p')]


DRAFT_SYS = ('You write short markdown notes for the user. Output only the note itself: no preamble, '
             'no "Here is", no thinking aloud, no closing remarks. Start with a "# " title line, then '
             'a few "- " bullet points or two short paragraphs. Plain facts and steps, no filler.')
_REASONING = re.compile(r'^\s*(?:okay|ok|alright|hmm|so|let me|let\'s|first,|the user)\b', re.I)


def draft(project_dir, topic: str, name: str = '') -> dict:
    p = _note(project_dir, name or topic)
    if not p or not topic.strip():
        return {'say': [('I did not catch what the note is about.', 'p')]}
    if p.exists():
        return {'say': [(f'There is already a note called {title(p.stem)}. Say "add" something "to '
                         f'{title(p.stem).lower()}", or name the new note differently.', 'p')]}
    return {'draft': f'Write a note about: {topic.strip()}', 'topic': topic.strip(),
            'name': title(p.stem), 'path': p}


def save_draft(project_dir, p: Path, text: str) -> list:
    """The local model's draft, checked before it lands: no reasoning-out-loud, no empty
    text, a title line, and never over a note that appeared meanwhile."""
    text = re.sub(r'<think>.*?</think>', '', text or '', flags=re.S).strip()
    text = re.sub(r'^```(?:markdown|md)?\s*|\s*```$', '', text).strip()
    if not text or _REASONING.match(text):
        return [('The draft came back as the model thinking aloud, so I did not save it.', 'p')]
    if not text.startswith('#'):
        text = f'# {title(p.stem)}\n\n' + text
    if p.exists():
        return [(f'{title(p.stem)} appeared while I was writing; I left it alone.', 'p')]
    p.parent.mkdir(parents=True, exist_ok=True)
    _write(p, text + '\n')
    _LAST[str(project_dir)] = p
    n = len([l for l in text.splitlines() if l.strip()]) - 1
    return [(f'Wrote {title(p.stem)}, {n} line{"s" if n != 1 else ""}. Say "read me {title(p.stem).lower()}" '
             f'to hear it.', 'p')]


def _all_files(root: Path) -> list:
    """Every file in the project, relative: git's view (tracked + untracked, ignores honoured)
    when it is a repo, else a walk that skips the usual junk."""
    import subprocess
    try:
        r = subprocess.run(['git', '-C', str(root), 'ls-files', '--cached', '--others', '--exclude-standard'],
                           capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            # --cached still lists a tracked file that was deleted: only what is on disk counts
            return sorted(l for l in r.stdout.splitlines()
                          if l.strip() and ((root / l).is_file() or (root / l).is_symlink()))
    except (OSError, subprocess.SubprocessError):
        pass
    out = []
    for p in root.rglob('*'):
        rel = p.relative_to(root).parts
        if p.is_file() and not any(x in SKIP_DIRS for x in rel[:-1]):
            out.append('/'.join(rel))
    return sorted(out)


def browse(project_dir, folder: str = '') -> dict:
    """One folder of the project for the phone's file browser: sub-folders with their file
    counts, then files. Built from the listed files only, so no path can reach outside."""
    folder = (folder or '').strip('/')
    dirs, files = {}, []
    for x in _all_files(Path(project_dir)):
        if folder and not x.startswith(folder + '/'):
            continue
        rest = x[len(folder) + 1:] if folder else x
        head, sep, _ = rest.partition('/')
        if sep:
            dirs[head] = dirs.get(head, 0) + 1
        else:
            files.append(head)
    at = {}                                          # when each file last changed: the phone lists the newest first
    for n in files:
        try:
            at[n] = int((Path(project_dir) / folder / n).stat().st_mtime)
        except OSError:
            pass
    return {'dir': folder, 'at': at, 'dirs': [{'name': k, 'count': n} for k, n in sorted(dirs.items())], 'files': files}


def peek(project_dir, path: str) -> dict:
    """The start of one listed text file, or None when it is not a file of this project."""
    root = Path(project_dir)
    if path not in set(_all_files(root)):
        return None
    p = root / path
    try:
        if not p.resolve().is_relative_to(root.resolve()):      # a link pointing out of the project
            return None
        with open(p, 'rb') as f:
            raw = f.read(12001)
    except OSError:
        return None
    if b'\0' in raw:
        return {'path': path, 'text': 'Not a text file.', 'cut': False}
    return {'path': path, 'text': raw[:12000].decode(errors='replace'), 'cut': len(raw) > 12000}


_PRIVATE = re.compile(r'(?:^|/)(?:\.env[^/]*|keys\.json|id_rsa[^/]*|id_ed25519[^/]*|\.ssh|\.gnupg|\.netrc|'
                      r'credentials[^/]*|comms\.conf|\.git)(?:/|$)|\.pem$|\.key$|\.keystore$', re.I)


def download_path(project_dir, path: str):
    """The real file behind one listed path, for the phone to save; None for anything else."""
    root = Path(project_dir).resolve()
    if path not in set(_all_files(Path(project_dir))):
        return None
    p = (root / path).resolve()
    if not p.is_file() or not p.is_relative_to(root):
        return None
    if _PRIVATE.search(path) or _PRIVATE.search(str(p.relative_to(root))):
        return None
    return p


def list_files(project_dir, folder: str = '') -> list:
    """Every file in the project (or one folder), no model. Up to 25 by path; past that, the
    folders with their counts, so a big repo still answers in a breath."""
    paths = _all_files(Path(project_dir))
    if slug(folder) in ('project', 'this-project', 'the-project', 'here'):
        folder = ''
    if folder:
        f = slug(folder)
        paths = [x for x in paths if slug(x.split('/')[0]).startswith(f) or slug(x.split('/')[0]).lstrip('-').startswith(f)]
    where = f' in {folder}' if folder else ''
    if not paths:
        return [(f'No files{where}.', 'p')]
    out = [(f'{len(paths)} file{"s" if len(paths) != 1 else ""}{where}:', 'p')]
    if len(paths) <= READ_MAX_LINES:
        return out + [(x + '.', 'li') for x in paths]
    depth = 1 if folder else 0                # inside a folder, group by what is under it
    groups = {}
    for x in paths:
        parts = x.split('/')
        top = '/'.join(parts[:depth + 1]) + ('/' if len(parts) > depth + 1 else '')
        groups[top] = groups.get(top, 0) + 1
    out += [(f'{k}: {n} file{"s" if n != 1 else ""}.' if k.endswith('/') else k + '.', 'li')
            for k, n in sorted(groups.items())[:READ_MAX_LINES]]
    return out + [('Say "list the files in" a folder to see inside it.', 'p')]


_FILES = re.compile(r'^(?:(?:show|sho|shw|shoe|list|lst|tell)(?:\s+(?:me|mi))?|what(?:\s+are)?|which)\s+(?:all\s+)?(?:the\s+|my\s+)?'
                    r'(?:project\s+|markdown\s+|md\s+|the\s+)?(?:files|fils|flies|file)(?:\s+are)?(?:\s+(?:there|we\s+have|do\s+i\s+have))?'
                    r'(?:\s+(?:in|under)\s+(?:the\s+)?(?!project$)(.+?)(?:\s+folder)?)?(?:\s+in\s+(?:the|this)\s+project)?$'
                    r'|^(?:my|the)\s+files$', re.I)
_LIST = re.compile(r'^(?:(?:what|which)\s+(?:notes|lists)\s+(?:do\s+i\s+have|are\s+there|have\s+i\s+got)'
                   r'|(?:list|show(?:\s+me)?|read(?:\s+me)?)\s+(?:all\s+)?(?:my|the)\s+(?:notes|lists)'
                   r'|my\s+(?:notes|lists))$', re.I)
_CREATE = re.compile(r'^(?:please\s+)?(?:make|create|start|open)\s+' + _ART + r'(?:new\s+)?'
                     r'(?:list|note|file|page)\s+(?:called|named|for)\s+(.+)$'
                     r'|^new\s+(?:list|note)\s+(?:called\s+|named\s+)?(.+)$', re.I)
_ADD = re.compile(r'^(?:please\s+)?(?:add|put|write(?:\s+down)?)\s+(.+?)\s+(?:to|on|in|into)\s+' + _ART +
                  r'(.+?)$', re.I)
_REMOVE = re.compile(r'^(?:please\s+)?(?:remove|delete|cross\s+off|take|tick\s+off|strike)\s+(.+?)\s+'
                     r'(?:from|off(?:\s+of)?)\s+' + _ART + r'(.+?)$', re.I)
_SAVE = re.compile(r'^(?:please\s+)?(?:save|keep|write\s+down|note\s+down|put)\s+(?:that|this|it|your\s+answer)'
                   r'(?:\s+(?:as|to|in|into|under|on))?\s+(?:a\s+note\s+called\s+)?' + _ART + r'(.+?)$', re.I)
# show = the whole file on screen, not spoken; read = the local model sums it up out loud
_SHOW = re.compile(r'^(?:please\s+)?(?:show(?:\s+me)?|display|open\s+up|open'
                   r"|what(?:'s|s|\s+is)\s+(?:in|on))\s+(?:(?:the\s+)?(?:entire|whole|full)\s+)?" + _ART + r'(.+?)$', re.I)
_READ = re.compile(r'^(?:please\s+)?(?:read(?:\s+me)?|read\s+out|tell\s+me\s+what\s+is\s+in)\s+' + _ART +
                   r'(.+?)(?:\s+(?:to\s+me|out\s+loud|aloud|for\s+me))?$', re.I)
_LEAD = re.compile(r'^(?:(?:ok(?:ay)?|now|alright|so|and|then)[,\s]+|go\s+(?:for\s+it|ahead)(?:\s+and)?[,\s]+'
                   r'|(?:can|could|would|will)\s+you\s+(?:please\s+)?)+', re.I)
_IT = {'it', 'that', 'this', 'that-one', 'the-note', 'note', 'it-to-me', 'that-to-me'}
_PRON = re.compile(r'^(?:(?:that|this|the|my)\s+)?(?:(?:new|last|latest)\s+)?(?:it|that|this|note|list|file|one)(?:\s+(?:note|list|file|one))?$', re.I)


class _Last(dict):
    """project dir -> the note last written, shown or read ("it"), and when."""
    at: dict = {}

    def __setitem__(self, k, v):
        self.at[k] = time.time()
        super().__setitem__(k, v)


_LAST = _Last()


def last_note(project_dir):
    """What "that note" means: the one just talked about, unless a note was written since (by
    Claude or at the desk) — then the newest."""
    k = str(project_dir)
    nd = notes_dir(project_dir)
    newest = max(nd.glob('*.md'), key=lambda p: p.stat().st_mtime, default=None) if nd.is_dir() else None
    p = _LAST.get(k)
    if p and p.is_file() and (not newest or _LAST.at.get(k, 0) >= newest.stat().st_mtime):
        return p
    return newest or (p if p and p.is_file() else None)
_DELETE = re.compile(r'^(?:please\s+)?(?:delete|remove|trash|erase|throw\s+away|get\s+rid\s+of)\s+' + _ART +
                     r'(.+?)$', re.I)
_RESTORE = re.compile(r'^(?:please\s+)?(?:bring\s+back|restore|undelete|recover)\s+' + _ART + r'(.+?)$', re.I)
_EDIT = re.compile(r'^(?:please\s+)?(?:change|replace|swap|correct)\s+(.+?)\s+(?:to|with|for|into)\s+(.+?)\s+'
                   r'(?:in|on)\s+' + _ART + r'(.+?)$', re.I)
_RENAME = re.compile(r'^(?:please\s+)?(?:rename|re-?\s?name|renew|ream)\s+' + _ART + r'(.+?)\s+(?:to|as)\s+(.+?)$', re.I)
_DRAFT = re.compile(r'^(?:please\s+)?(?:write|draft|make)\s+(?:me\s+)?(?:a\s+)?(?:short\s+)?(?:note|list|page)\s+'
                    r'(?:about|on|for)\s+(.+?)(?:\s+(?:called|named)\s+(.+?))?$', re.I)
_ASK = re.compile(r'^(?:please\s+)?(?:summari[sz]e|sum\s+up|go\s+over|tell\s+me\s+about|what\s+does)\s+' +
                  _ART + r'(.+?)(?:\s+say)?$', re.I)


def is_files_phrase(text: str) -> bool:
    """"show me the files" — checked BEFORE the app tour, whose "show me X" would take it."""
    return bool(_FILES.match(_clean(text)))


_FIND = re.compile(r"^(?:please\s+)?(?:where(?:\s+is|'s|s)|where\s+are|find|locate|show\s+me\s+where)\s+" + _ART +
                   r'(.+?)(?:\s+(?:note|file|folder|list))?(?:\s+is)?$', re.I)


def find_path(project_dir, name: str, fuzzy: bool = True):
    """The file or folder a spoken name means: (relative path, is_folder), or None. Notes win a
    clash, then the shallowest path; spelling may drift a little."""
    want = slug(name)
    if want in _IT:
        p = _LAST.get(str(project_dir))
        return (str(p.relative_to(Path(project_dir))), False) if p and p.is_file() else None
    if not want:
        return None
    seen = {}
    files = _all_files(Path(project_dir))
    folders = {'/'.join(f.split('/')[:i]) for f in files for i in range(1, f.count('/') + 1)}
    ranked = sorted([(f, False) for f in files] + [(d, True) for d in folders],
                    key=lambda x: (not x[0].startswith('notes/'), x[0].count('/'), x[0]))
    for path, is_dir in ranked:
        base = path.rsplit('/', 1)[-1]
        for key in (slug(base), slug(base.rsplit('.', 1)[0]) if '.' in base[1:] else ''):
            if key:
                seen.setdefault(key, (path, is_dir))
    for key in (want, want + 's', want.rstrip('s'), want.replace('-', '')):   # 'rule book' is rulebook
        if key in seen:
            return seen[key]
    close = difflib.get_close_matches(want, list(seen), n=1, cutoff=0.82) if fuzzy else None
    return seen[close[0]] if close else None


_APP_WORDS = {'session', 'the-session', 'settings', 'gear', 'picker', 'menu', 'agents', 'projects', 'chat'}
_OPENF = re.compile(r'^(?:please\s+)?open(?:\s+up)?\s+' + _ART + r'(.+?)$', re.I)


def open_file(project_dir, name: str):
    """"Open X": the window goes to it and picks it, then its text lands in the chat."""
    hit = None if slug(name) in _APP_WORDS else find_path(project_dir, name, fuzzy=False)
    if not hit:
        p = None if slug(name) in _APP_WORDS else find_md(project_dir, name)
        hit = (str(p.relative_to(Path(project_dir))), False) if p else None
    if not hit:
        return None
    path, is_dir = hit
    folder, _, base = path.rpartition('/')
    if is_dir:
        return {'say': [(f'Opened {base}.', 'p')], 'browse': path}
    got = peek(project_dir, path)
    if not got:
        return None
    if path.endswith('.md'):
        _LAST[str(project_dir)] = Path(project_dir) / path
    body = got['text'].strip() or '(empty)'
    if not path.endswith('.md'):
        body = '\n'.join(body.splitlines()) or '(empty)'
    return {'say': [(f'Opened {base}.', 'p')], 'browse': folder, 'reveal': base, 'act': 'open',
            'doc': body + ('\n\n(cut: the file is longer)' if got['cut'] else ''), 'code': not path.endswith('.md')}


def change(project_dir, verb: str, name: str, to: str = ''):
    """Delete / rename / bring back, shown happening in the file window. Notes only: a file of
    the project itself is refused out loud rather than touched on a misheard word."""
    own = _own_note(project_dir, name) if verb != 'restore' else None
    if verb != 'restore' and not own:
        hit = find_path(project_dir, name, fuzzy=False)
        if not hit or hit[1]:
            return None
        base = hit[0].rsplit('/', 1)[-1]
        return {'say': [(f'I only {verb} notes. {base} is a project file, so ask Claude.', 'p')]}
    nd = notes_dir(project_dir)
    before = {p.name for p in nd.glob('*.md')} if nd.is_dir() else set()
    said = delete(project_dir, name) if verb == 'delete' else rename(project_dir, name, to) if verb == 'rename' \
        else restore(project_dir, name)
    if not said:
        return None
    after = {p.name for p in nd.glob('*.md')} if nd.is_dir() else set()
    gone, new = sorted(before - after), sorted(after - before)
    if not gone and not new:
        return {'say': said}
    return {'say': said, 'browse': 'notes', 'reveal': new[0] if new else '', 'act': verb,
            'was': gone[0] if gone else ''}


def locate(project_dir, name: str):
    hit = find_path(project_dir, name)
    if not hit:
        return None
    path, is_dir = hit
    folder, _, base = path.rpartition('/')
    if not is_dir and path.endswith('.md'):
        _LAST[str(project_dir)] = Path(project_dir) / path
    where = f'in the {folder} folder' if folder else 'at the top of the project'
    label = base.rsplit('.', 1)[0] if '.' in base[1:] else base
    return {'say': [(f'{label} is {where}.', 'p')], 'browse': folder, 'reveal': base}


# "show it to me in the files", "show packing in the explorer": the window, with it picked
_IN_FILES = re.compile(r'^(?:please\s+)?(?:show|find|open)\s+(?:(?:to\s+)?me\s+)?(.*?)\s*(?:to\s+me\s+)?\bin\s+(?:the\s+|my\s+)?'
                       r'(?:file(?:\s*(?:browser|explorer|window))?|files|browser|explorer)(?:[,\s]+(?:bro|please))?$', re.I)


def note_verb(text: str, project_dir, last_reply=lambda: ''):
    t = _clean(text)
    tail = re.split(r'[.?!]\s+', t)[-1]              # "Is it back? Can you read it?": the ask is last
    tail = _LEAD.sub('', tail).strip()
    if _SHOW.match(tail) or _READ.match(tail):
        t = tail
    if not t or len(t.split()) > 24:
        return None
    m = _IN_FILES.match(t)
    if m:
        name = re.sub(r'^(?:the|my)\s+', '', m.group(1).strip(), flags=re.I)
        if not name or name.lower() in _IT or _PRON.match(name):
            last = last_note(project_dir)
            if last:
                _LAST[str(project_dir)] = last
            name = 'it'
        r = locate(project_dir, name)
        if r:
            return r
    if _LIST.match(t):
        return {'say': list_notes(project_dir)}
    m = _FILES.match(t)
    if m:
        folder = (m.group(1) or '').strip()
        if slug(folder) in ('project', 'this-project', 'the-project', 'here'):
            folder = ''
        top = browse(project_dir)
        hit = next((d['name'] for d in top['dirs'] if folder and slug(d['name']).startswith(slug(folder))), '')
        # the phone draws a browser from 'browse'; 'say' is only the one spoken line
        return {'say': list_files(project_dir, folder), 'browse': hit}
    m = _CREATE.match(t)
    if m:
        return {'say': create(project_dir, m.group(1) or m.group(2))}
    m = _SAVE.match(t)
    if m:
        return {'say': save(project_dir, m.group(1), last_reply())}
    m = _REMOVE.match(t)
    if m:
        r = remove(project_dir, m.group(1), m.group(2))
        if r:
            return {'say': r}
    m = _RESTORE.match(t)
    if m:
        r = change(project_dir, 'restore', m.group(1))
        if r:
            return r
    m = _RENAME.match(t)
    if m:
        r = change(project_dir, 'rename', m.group(1), m.group(2))
        if r:
            return r
    m = _EDIT.match(t)
    if m:
        r = edit(project_dir, m.group(1), m.group(2), m.group(3))
        if r:
            return {'say': r}
    m = _DELETE.match(t)
    if m and not re.search(r'\s(?:from|off)\s', t, re.I):
        r = change(project_dir, 'delete', m.group(1))
        if r:
            return r
    m = _DRAFT.match(t)
    if m:
        return draft(project_dir, m.group(1), m.group(2) or '')
    m = _ADD.match(t)
    if m:
        target = m.group(2)
        named = bool(re.search(r'\s(?:list|note)$', target, re.I))
        r = add(project_dir, m.group(1), target, may_create=named)
        if r:
            return {'say': r}
        return None
    m = _FIND.match(t)
    if m:
        r = locate(project_dir, m.group(1))
        if r:
            return r
    m = _OPENF.match(t)
    if m:
        r = open_file(project_dir, m.group(1))
        if r:
            return r
    m = _SHOW.match(t)
    if m:
        p = find_md(project_dir, m.group(1))
        if p:
            return show(p, project_dir)
    m = _READ.match(t)
    if m:
        p = find_md(project_dir, m.group(1))
        if p:
            return _ask('Sum this up for someone listening: what it is about and its main points, in at '
                        'most three short sentences.', p, project_dir)
    m = _ASK.match(t)
    if m:
        p = find_md(project_dir, m.group(1))
        if p:
            return _ask(t, p, project_dir)
    return None


def show(p: Path, project_dir) -> dict:
    """The whole note for the screen; only the short line is spoken."""
    try:
        body = p.read_text(errors='replace')
    except OSError:
        return {'say': [(f'I could not open {_spoken(p, project_dir)}.', 'p')]}
    cut = len(body) > 20000
    return {'say': [(f'Here is {_spoken(p, project_dir)}.', 'p')],
            'doc': body[:20000].strip() + ('\n\n(cut: the file is longer)' if cut else '') or '(empty)'}


SUM_SYS = ('You summarize a note for someone listening. Use only the note. Plain spoken sentences, no markdown, '
           'no preamble, never "the note says". At most three short sentences.')


def _ask(question: str, p: Path, project_dir) -> dict:
    try:
        body = p.read_text(errors='replace')
    except OSError:
        return None
    return {'ask': question, 'name': _spoken(p, project_dir),
            'context': f'The file {p.relative_to(Path(project_dir))}:\n' + body[:6000]}
