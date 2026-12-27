"""Save first, judge after: links and screenshots sent from the phone, kept before any model answers.

  store = Keep(folder)                     the caller names the folder; there is no default
  store.heard(text, files, project, inbox) saves what a message carries, gives back the entries
  store.verdict(id, text)                  adds the short answer that was given
  store.find(words), recent(n), forget(id)
  store.verb(text)                         "what did I save", "find what I saved about X", "forget the last
                                           one I saved": the answer as lines, None for any other sentence

In the folder: finds.jsonl (one JSON line per event, only ever added to), trash.jsonl (what was forgotten),
pictures/ (copies named by their content). Files are mode 600, folders 700.

Bounds: no link is ever fetched. A link that carries a token is saved without its query, and key shapes in the
words are blanked. Only real pictures inside the given inbox are copied, never through a symlink. A failure
is one line in the server's journal, never an exception: a turn must not break because a find was not kept.

  python3 keep.py selftest
"""
import functools
import hashlib
import json
import os
import re
import stat
import sys
import threading
import time
from pathlib import Path
from urllib.parse import unquote_plus, urlsplit, urlunsplit

PICTURES_MAX = 200 * 2**20      # all copies together
ONE_MAX = 25 * 2**20            # one picture: the same limit as an upload in comms.py
LINKS_MAX = 20                  # per message
WORDS_MAX, VERDICT_MAX = 500, 400
SHOWN = 5                       # rulebook 24: five lines at a time

# ---- links -------------------------------------------------------------------------------
_LINK = re.compile(r'(?:https?://|(?<![\w./@-])www\.)[^\s<>"\'`]+', re.I)
_SHAPE = re.compile(r'sk-[A-Za-z0-9_-]{20,}|gsk_[A-Za-z0-9]{20,}|AIza[A-Za-z0-9_-]{30,}|gh[pousr]_[A-Za-z0-9]{30,}'
                    r'|github_pat_[A-Za-z0-9_]{30,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[A-Z0-9]{16}|ya29\.[A-Za-z0-9_-]{20,}'
                    r'|tskey-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]*)?'
                    r'|(?i:token|api[_-]?key|secret|password)["\']?\s*[:=]\s*["\']?[A-Za-z0-9_\-/+]{16,}')
_SECRET_NAME = re.compile(r'token|key$|accesskey|(?:^|[_-])key[_-]|secret|passw|^(?:pass|pwd|pw|code|sid|otp)$|auth(?!or)|signature'
                          r'|(?:^|[_-])sig$|credential|session|jwt|nonce|ticket', re.I)
_ID_NAME = {'id', 'v', 'list', 'q', 'docid', 'pid'}          # long values here name the page itself
_TRACKING = re.compile(r'^(?:utm_\w+|fbclid|gclid|igsh|igshid|si)$', re.I)     # who shared it, not what it is
_DOOR = re.compile(r'(?<=/)(?:pair|token|reset|verify|confirm|activate|invite|magic|webhooks?|services)(?=/)', re.I)


def _random(s: str, least: int = 20) -> bool:
    """A long run of letters and digits mixed: a token, not a word."""
    return any(re.search(r'\d', r) and re.search(r'[A-Za-z]', r) for r in re.findall(r'[A-Za-z0-9]{%d,}' % least, s))


def _secret_part(part: str) -> bool:
    """One name=value of a query or a fragment: does it carry a key?"""
    name, _, value = part.partition('=')
    name, value = unquote_plus(name), unquote_plus(value)
    if _SHAPE.search(value) or (value and _SECRET_NAME.search(name)):
        return True
    if any(_SECRET_NAME.search(n) for n in re.findall(r'[?&#;]([\w.-]+)=', value)):     # a link inside the link
        return True
    return _random(value or name) and name.lower() not in _ID_NAME


def _clean_path(path: str) -> str:
    """The path up to a key inside it: /pair/<code>, a webhook, a bot address."""
    for m in _DOOR.finditer(path):
        rest = path[m.end():]
        if any(re.search(r'\d', s) and re.search(r'[A-Za-z]', s) for s in re.findall(r'[\w-]{16,}', rest)):
            path = path[:m.end()]
            break
    m = re.search(r'bot\d{6,}:[\w-]+', path) or _SHAPE.search(path)
    return path[:m.start()] if m else path


def _trim(raw: str) -> str:
    """The link without the punctuation of the sentence around it."""
    while raw:
        if raw[-1] in '.,;:!?*_|\u2026\u201d\u2019\u00bb' or any(raw[-1] == b and raw.count(b) > raw.count(a) for a, b in ('()', '[]', '{}')):
            raw = raw[:-1]
        else:
            break
    return raw


def clean_link(raw: str):
    """(link as saved, its id), or None. The id also counts the harmless part of a dropped query, as a hash, so
    two pages behind one address stay two entries."""
    raw = _trim(raw.split('](')[0])
    u = urlsplit(raw if '://' in raw else 'https://' + raw)
    host = (u.hostname or '').lower()
    if not host or len(raw) > 4000:
        return None
    if ':' in host:
        host = f'[{host}]'
    if u.port:
        host += f':{u.port}'                       # user:password@ is never kept
    parts = [p for p in u.query.split('&') if p and not _TRACKING.match(p.partition('=')[0])]
    safe = [p for p in parts if not _secret_part(p)]
    query = '&'.join(parts) if len(safe) == len(parts) else ''
    frag = '' if any(_secret_part(p) for p in u.fragment.split('&') if p) else u.fragment
    path = _clean_path(u.path)
    link = urlunsplit((u.scheme.lower(), host, path, query, frag))
    same = '\n'.join((host.removeprefix('www.'), path.rstrip('/'), '&'.join(safe), frag))
    return link, 'l' + hashlib.sha256(same.encode('utf-8', 'replace')).hexdigest()[:15]


# ---- pictures ----------------------------------------------------------------------------
def _kind(data: bytes) -> str:
    """The picture's type by its first bytes, never by its name; '' for anything else."""
    if data[:8] == b'\x89PNG\r\n\x1a\n' and data[12:16] == b'IHDR':
        return 'png'
    if data[:3] == b'\xff\xd8\xff':
        return 'jpg'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return 'gif'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'webp'
    if data[4:8] == b'ftyp' and data[8:12] in (b'heic', b'heix', b'mif1', b'msf1', b'avif'):
        return 'avif' if data[8:12] == b'avif' else 'heic'
    return ''


def _open_picture(path, inbox):
    """(open file, type) of a picture that really lies in the inbox, else None. The checks are made on the opened
    file, so nothing can be swapped in between."""
    if not inbox or os.path.islink(inbox):
        return None
    plain, box = os.path.abspath(path), os.path.abspath(inbox)
    if not plain.startswith(box + os.sep):
        return None
    try:
        fd = os.open(plain, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None                                # gone, or a symlink
    f = open(fd, 'rb', buffering=0)
    st, kind = os.fstat(fd), ''
    # the opened file's own path: a folder on the way that was a symlink shows here
    if os.readlink(f'/proc/self/fd/{fd}') == os.path.join(os.path.realpath(box), os.path.relpath(plain, box)) \
            and stat.S_ISREG(st.st_mode) and st.st_size <= ONE_MAX:
        kind = _kind(os.pread(fd, 16, 0))
    if kind:
        return f, kind
    f.close()
    return None


def _print(fd: int, whole: bool = False) -> str:
    """A name from the content. Hashing 25 MB takes 60 ms here, so a big file is known by its size and 18 slices
    of it; `whole` reads all of it, for the rare two that agree on those."""
    size, step = os.fstat(fd).st_size, 32 * 2**10
    h = hashlib.sha256(str(size).encode())
    if whole or size <= 2**20:
        at = 0
        while chunk := os.pread(fd, 2**20, at):
            h.update(chunk)
            at += len(chunk)
    else:
        for i in range(18):
            h.update(os.pread(fd, step, (size - step) * i // 17))
    return 'p' + h.hexdigest()[:15]


def _same(fd: int, other: Path) -> bool:
    with open(other, 'rb', buffering=0) as o:
        if os.fstat(fd).st_size != os.fstat(o.fileno()).st_size:
            return False
        at = 0
        while chunk := os.pread(fd, 2**20, at):
            if chunk != os.pread(o.fileno(), 2**20, at):
                return False
            at += len(chunk)
    return True


# ---- words -------------------------------------------------------------------------------
def _cut(t: str, n: int) -> str:
    return t if len(t) <= n else t[:n].rsplit(' ', 1)[0] + '\u2026'


def _tidy(t, n: int) -> str:
    """One line, no app markers, no key."""
    t = _SHAPE.sub('[key removed]', re.sub(r'\[\[[^\[\]\n]{0,200}\]\]|\[\[|\]\]', ' ', str(t or '')))
    return _cut(' '.join(t.split()), n)


def _beside(text: str) -> str:
    """The words around the links: a link's name stays, the brackets it stood in go."""
    t = _LINK.sub(' ', re.sub(r'\[([^\[\]\n]{0,200})\]\((?=https?://)', r'\1 ', text))
    return re.sub(r'[(\[<"](?=\s|$)', ' ', t)


_LEAD = re.compile(r'^(?:(?:hey|ok|okay|please|so|can you|could you|[kc]om?[mn]?puter)[,.!:\s]+)*', re.I)
_THING = r'(?:one|thing|link|find|picture|photo|screenshot)'
_RECENT = re.compile(r'(?:what (?:did i|have i|i) saved?(?: (?:today|lately|recently))?|(?:show|tell|find|list)(?: me)? what i(?: have|\'ve)? saved'
                     r'|(?:show|list)(?: me)? my saved (?:links|finds|pictures|screenshots))', re.I)
_FIND = re.compile(r'(?:(?:find|show|look up|search)(?: me)? what i(?: have|\'ve)? saved|what (?:did i|have i) saved?) (?:about|on) (.+)', re.I)
_FORGET = re.compile(rf'(?:forget|delete|remove) (?:the last {_THING} (?:that )?i(?: have|\'ve)? saved|my last saved {_THING})', re.I)
# "find what I saved about X and fix it" is work for a model, not a lookup
_MORE = re.compile(r'[,;:?!]|\.\s|\b(?:then|so that|and (?:then |also )?(?:add|build|change|check|compare|delete|explain|fix|give|make|open|put|read|'
                   r'remove|send|show|start|summari[sz]e|tell|turn|use|write)|money|purpose)\b', re.I)
_SMALL = {'the', 'a', 'an', 'my', 'of', 'to', 'in', 'on', 'for', 'and', 'that', 'this', 'about', 'with', 'some', 'any'}


def _never_raise(empty):
    """The turn goes on whatever happens here; the journal gets the kind of failure, never the content."""
    def wrap(fn):
        @functools.wraps(fn)
        def inner(*a, **k):
            try:
                return fn(*a, **k)
            except Exception as e:
                try:
                    sys.stderr.write(f'keep: {fn.__name__} failed: {type(e).__name__}\n')
                except Exception:
                    pass
                return empty() if callable(empty) else empty
        return inner
    return wrap


class Keep:
    def __init__(self, folder, pictures_max: int = PICTURES_MAX):
        self.folder = Path(folder)
        self.log, self.trash, self.pictures = self.folder / 'finds.jsonl', self.folder / 'trash.jsonl', self.folder / 'pictures'
        self.pictures_max = pictures_max
        self._lock = threading.RLock()
        self._seen, self._all = None, {}           # the file as last read, and its entries by id

    # -- the file
    def _stamp(self):
        try:
            st = self.log.stat()
            return st.st_ino, st.st_size, st.st_mtime_ns
        except FileNotFoundError:
            return None

    def _load(self) -> dict:
        """The entries by id, the longest untouched first. Read again only when the file changed."""
        stamp = self._stamp()
        if stamp != self._seen or stamp is None:
            self._all = {}
            if stamp:
                for line in self.log.read_bytes().splitlines():
                    try:
                        self._apply(json.loads(line))
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue                   # a torn line costs itself, not the store
            self._seen = stamp
        return self._all

    def _apply(self, ev: dict):
        if ev['do'] == 'new':
            e = {k: ev[k] for k in ('id', 'kind', 'at', 'project', 'where', 'pic')}
            e.update(last=ev['at'], n=1, words=[ev['words']] if ev['words'] else [], state='new', verdict='')
            self._all[e['id']] = e
        elif ev['id'] in self._all:
            e = self._all[ev['id']]
            if ev['do'] == 'again':
                e['n'] += 1
                e['last'] = ev['at']
                e['pic'] = ev.get('pic') or e['pic']
                if ev['words'] and ev['words'] not in e['words']:
                    e['words'].append(ev['words'])
                self._all[e['id']] = self._all.pop(e['id'])      # the newest is last
            elif ev['do'] == 'verdict':
                e['verdict'], e['state'] = ev['text'], 'answered'

    def _open(self, path: Path, flags: int) -> int:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, flags | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        os.fchmod(fd, 0o600)
        return fd

    def _add(self, path: Path, events: list):
        with open(self._open(path, os.O_RDWR | os.O_APPEND), 'r+b', buffering=0) as f:
            size = f.seek(0, os.SEEK_END)
            torn = size and os.pread(f.fileno(), 1, size - 1) != b'\n'
            data = (b'\n' if torn else b'') + b''.join(json.dumps(e).encode() + b'\n' for e in events)
            if f.write(data) != len(data):
                raise OSError('short write')

    def _record(self, events: list):
        self._load()
        self._add(self.log, events)
        for e in events:
            self._apply(e)
        self._seen = self._stamp()

    # -- pictures
    def _picture(self, fd: int, ext: str) -> tuple:
        """(id, the copy's name) for an opened picture. The name is '' when it could not be copied: the line is
        worth saving without it."""
        i = _print(fd)
        try:
            if (self.pictures / f'{i}.{ext}').is_file() and not _same(fd, self.pictures / f'{i}.{ext}'):
                i = _print(fd, whole=True)
            name = f'{i}.{ext}'
            if (self.pictures / name).is_file():
                return i, name
            size = os.fstat(fd).st_size
            if size > self.pictures_max:
                return i, ''
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.pictures.mkdir(mode=0o700, exist_ok=True)
            tmp = self.pictures / (name + '.tmp')
            out = self._open(tmp, os.O_WRONLY | os.O_TRUNC)
            try:
                at = 0
                while at < size and (n := os.sendfile(out, fd, at, size - at)):
                    at += n
            finally:
                os.close(out)
            os.replace(tmp, self.pictures / name)
            self._make_room(name)
            return i, name
        except OSError as e:
            sys.stderr.write(f'keep: picture not copied: {type(e).__name__}\n')
            return i, ''

    def _make_room(self, newest: str):
        have = [(st.st_mtime_ns, st.st_size, d.path) for d in os.scandir(self.pictures)
                if d.name != newest and (st := d.stat(follow_symlinks=False))]
        total = (self.pictures / newest).stat().st_size + sum(h[1] for h in have)
        for _, size, path in sorted(have):
            if total <= self.pictures_max:
                break
            os.unlink(path)
            total -= size

    def picture(self, entry: dict):
        """The kept copy of a picture, or None once it was dropped to make room."""
        p = self.pictures / entry['pic'] if entry.get('pic') else None
        return p if p and p.is_file() else None

    # -- what the server calls
    @_never_raise(list)
    def heard(self, text: str, files=(), project: str = '', inbox=None, now: float = None) -> list:
        """Save the links and pictures of one message. Call it with the human's own words, before any tail is
        added for a model. Gives the entries it saved or counted again."""
        text, now = str(text or ''), round(time.time() if now is None else now, 3)
        raw = _LINK.findall(text)
        if not raw and not files:
            return []                              # nearly every turn: no disk at all
        words = _tidy(_beside(text[:4000]) if raw else text[:4000], WORDS_MAX)     # a pasted wall costs no time
        got = {}                                   # id -> kind, where, the copy's name
        for r in raw:
            try:
                one = clean_link(r)
            except ValueError:
                continue                           # looks like a link, is not one
            if one and len(got) < LINKS_MAX:
                got.setdefault(one[1], ('link', one[0], ''))
        with self._lock:
            for f in files or ():
                try:
                    pic = _open_picture(f, inbox)
                    if pic:
                        with pic[0]:
                            i, name = self._picture(pic[0].fileno(), pic[1])
                        got.setdefault(i, ('picture', str(f), name))
                except (OSError, TypeError, ValueError):
                    continue                       # a bad file must not cost the link beside it
            if not got:
                return []
            have, events = self._load(), []
            for i, (kind, where, name) in got.items():
                if i in have:
                    events.append({'do': 'again', 'id': i, 'at': now, 'words': words, 'pic': name})
                else:
                    events.append({'do': 'new', 'id': i, 'at': now, 'kind': kind, 'project': str(project), 'where': where,
                                   'pic': name, 'words': words, 'state': 'new'})
            self._record(events)
            return [dict(self._all[i]) for i in got]

    @_never_raise(False)
    def verdict(self, id: str, text: str) -> bool:
        text = _tidy(text, VERDICT_MAX)
        with self._lock:
            if not text or id not in self._load():
                return False
            self._record([{'do': 'verdict', 'id': id, 'at': round(time.time(), 3), 'text': text}])
            return True

    @_never_raise(list)
    def recent(self, n: int = SHOWN) -> list:
        with self._lock:
            return [dict(e) for e in list(self._load().values())[::-1][:max(0, n)]]

    @_never_raise(list)
    def find(self, words: str) -> list:
        """Every entry that has all the words, the newest first."""
        want = [w[:-1] if len(w) > 3 and w.endswith('s') else w for w in re.findall(r'\w+', str(words).lower()) if w not in _SMALL]
        if not want:
            return []
        with self._lock:
            return [dict(e) for e in list(self._load().values())[::-1]
                    if all(w in hay for hay in [' '.join([e['where'], e['project'], e['kind'], e['verdict'], *e['words']]).lower()] for w in want)]

    @_never_raise(None)
    def forget(self, id: str):
        """Move one entry to the trash file; gives it back, or None. Its picture stays until room is needed."""
        with self._lock:
            e = self._load().get(id)
            if not e:
                return None
            self._add(self.trash, [{**e, 'forgotten': round(time.time(), 3)}])      # first there, then gone here
            left = []
            for line in self.log.read_bytes().splitlines(keepends=True):
                try:
                    mine = json.loads(line).get('id') == id
                except (ValueError, AttributeError):
                    mine = False
                if not mine:
                    left.append(line)
            tmp = self.log.with_name(self.log.name + '.tmp')
            with open(self._open(tmp, os.O_WRONLY | os.O_TRUNC), 'wb') as f:
                f.write(b''.join(left))
            os.replace(tmp, self.log)
            self._seen = None
            return dict(e)

    # -- spoken
    @_never_raise(None)
    def verb(self, text: str, now: float = None):
        """The answer as lines ("- " starts a list line), or None when the sentence is not one of ours."""
        t = _LEAD.sub('', ' '.join(str(text or '').replace('\u2019', "'").split())).rstrip(' .!?')
        if len(t) > 120:
            return None
        if _RECENT.fullmatch(t):
            got, today = self.recent(10**6), t.lower().endswith(' today')
            if today:
                got = [e for e in got if _day(e['last'], now) == 'today']
            if not got:
                return 'Nothing saved today.' if today else 'Nothing saved yet. Send a link or a screenshot and it is kept.'
            return _lines(got, 'saved', now)
        m = _FIND.fullmatch(t)
        if m and not _MORE.search(m.group(1)) and len(m.group(1).split()) <= 8:
            got = self.find(m.group(1))
            return _lines(got, 'found', now) if got else f'Nothing saved about {_tidy(m.group(1), 80)}.'
        if _FORGET.fullmatch(t):
            last = self.recent(1)
            if not last:
                return 'Nothing saved yet, so nothing to forget.'
            gone = self.forget(last[0]['id'])
            return f'Forgotten: {_line(gone, now)}. A copy is in the trash file.' if gone else 'I could not forget it. It is still saved.'
        return None


def _day(at: float, now: float = None) -> str:
    then, today = time.localtime(at), time.localtime(now)
    days = (time.mktime((*today[:3], 12, 0, 0, 0, 0, -1)) - time.mktime((*then[:3], 12, 0, 0, 0, 0, -1))) / 86400
    return {0: 'today', 1: 'yesterday'}.get(round(days), f'{then.tm_mday} {time.strftime("%B", then)}' + (f' {then.tm_year}' if then.tm_year != today.tm_year else ''))


def _line(e: dict, now: float = None) -> str:
    """One entry, short: a named link is tapped on the screen and only its name is read aloud."""
    if e['kind'] == 'link':
        name = (urlsplit(e['where']).hostname or 'a link').removeprefix('www.')
        name = f"[{name}]({e['where'].replace('(', '%28').replace(')', '%29')})"
    else:
        name = 'a picture'
    words = f', "{_cut(e["words"][-1], 80)}"' if e['words'] else ''
    return f"{name}, {_day(e['last'], now)}{words}"


def _lines(got: list, how: str, now: float = None) -> str:
    n = len(got)
    head = f'{n} {how}' + (f', the newest {SHOWN}:' if n > SHOWN else ':')
    return '\n'.join([head] + ['- ' + _line(e, now) + (f". Answer: {_cut(e['verdict'], 100)}" if e['verdict'] else '') for e in got[:SHOWN]])


def selftest() -> str:
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        _selftest(Path(d))
    return 'KEEP SELFTEST OK'


def _selftest(d: Path):
    now = time.mktime((2030, 6, 15, 12, 0, 0, 0, 0, -1))
    mode = lambda p: stat.S_IMODE(p.stat().st_mode)
    k = Keep(d / 'store')
    # nothing to keep: nothing is made on disk
    assert k.heard('just words', []) == [] and k.recent() == [] and not (d / 'store').exists()
    assert k.verb('what did I save').startswith('Nothing saved yet') and 'nothing to forget' in k.verb('forget the last one I saved')

    # a link is on disk before anything answers, with its words, day and project
    got = k.heard('A lamp for the garden: https://lamps.example/solar?size=2. Any good?', [], 'orchard', now=now)
    assert len(got) == 1 and got[0]['where'] == 'https://lamps.example/solar?size=2', got
    raw = json.loads(k.log.read_text())
    assert (raw['state'], raw['project'], raw['at'], raw['words']) == ('new', 'orchard', now, 'A lamp for the garden: Any good?'), raw
    assert mode(k.log) == 0o600 and mode(k.folder) == 0o700
    # the same link again, dressed differently: one entry, a count, the new words added, earlier bytes untouched
    before = k.log.read_bytes()
    got = k.heard('cheaper now (https://www.lamps.example/solar/?size=2&utm_source=x)', [], 'orchard', now=now + 9)
    assert len(k.recent(9)) == 1 and got[0]['n'] == 2 and got[0]['words'][-1] == 'cheaper now', got
    assert k.log.read_bytes().startswith(before) and got[0]['at'] == now
    assert k.verdict(got[0]['id'], 'Too dim for a path. [[show:gear]]') and not k.verdict('nope', 'x') and not k.verdict(got[0]['id'], ' ')
    fresh = Keep(k.folder).recent()[0]             # read back from the file, not from memory
    assert (fresh['state'], fresh['verdict'], fresh['n']) == ('answered', 'Too dim for a path.', 2), fresh

    # links: what is kept of them
    for said, want in (
            ('https://a.example/x_(y).', 'https://a.example/x_(y)'), ('see [this](https://a.example/b), ok', 'https://a.example/b'),
            ('www.a.example/c!', 'https://www.a.example/c'), ('HTTPS://A.example/D', 'https://a.example/D'),
            ('https://v.example/watch?v=abc123DEF45&si=Q1w2E3r4T5y6U7i8', 'https://v.example/watch?v=abc123DEF45'),
            ('https://d.example/open?id=1AbCdEfGhIjKlMnOpQrStUvWx', 'https://d.example/open?id=1AbCdEfGhIjKlMnOpQrStUvWx'),
            ('https://a.example/p?author=kim&keyword=tea', 'https://a.example/p?author=kim&keyword=tea'),
            ('https://a.example/p?page=2&token=hush', 'https://a.example/p'), ('https://a.example/p?api_key=hush', 'https://a.example/p'),
            ('https://a.example/p?X-Amz-Signature=hush&b=1', 'https://a.example/p'), ('https://a.example/p?t=a1b2c3d4e5f6a7b8c9d0e1', 'https://a.example/p'),
            ('https://a.example/p?next=https%3A%2F%2Fb.example%2F%3Ftoken%3Dhush', 'https://a.example/p'),
            ('https://a.example/p#access_token=hush', 'https://a.example/p'), ('https://a.example/p#part-2', 'https://a.example/p#part-2'),
            ('https://kim:hush@a.example:8443/p', 'https://a.example:8443/p'), ('https://a.example/pair/a1b2c3d4e5f6a7b8c9', 'https://a.example/pair')):
        one = clean_link(_LINK.search(said).group())
        assert one and one[0] == want, (said, one)
    two = [clean_link(f'https://a.example/view?id={i}&token=hush{i}')[1] for i in (1, 1, 2)]
    assert two[0] == two[1] != two[2]              # two pages behind one address stay two
    s = Keep(d / 'secrets')
    s.heard('my key sk-' + 'a1' * 15 + ' opens https://a.example/p?token=hush1 and https://[bad', [], now=now)
    assert len(s.recent()) == 1 and 'hush' not in s.log.read_text() and 'a1a1' not in s.log.read_text(), s.log.read_text()

    # pictures: only real ones, only from the inbox, never through a symlink
    box, out = d / 'proj' / '.phone-inbox', d / 'elsewhere'
    box.mkdir(parents=True), out.mkdir()
    png = lambda n, size=100: b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR' + bytes([n]) * size
    (box / 'a.png').write_bytes(png(1)), (box / 'copy.png').write_bytes(png(1)), (out / 'o.png').write_bytes(png(2))
    (box / 'fake.png').write_text('not a picture'), (box / 'link.png').symlink_to(out / 'o.png'), (box / 'dir').symlink_to(out)
    os.mkfifo(box / 'pipe.png')
    (d / 'proj' / 'box2').symlink_to(box)
    bad = [out / 'o.png', box / 'fake.png', box / 'link.png', box / 'dir' / 'o.png', box / '..' / '..' / 'elsewhere' / 'o.png', box / 'pipe.png', box / 'gone.png', box]
    p = Keep(d / 'pics')
    assert p.heard('look', bad, inbox=box) == [] and not p.folder.exists()
    assert p.heard('look', [box / 'a.png']) == [] and p.heard('look', [d / 'proj' / 'box2' / 'a.png'], inbox=d / 'proj' / 'box2') == []
    got = p.heard('look', [str(box / 'a.png'), str(box / 'copy.png')], 'orchard', box, now)
    assert len(got) == 1 and p.picture(got[0]).read_bytes() == png(1) and mode(p.picture(got[0])) == 0o600 and mode(p.pictures) == 0o700
    assert p.heard('again', [box / 'copy.png'], 'orchard', box, now)[0]['n'] == 2 and len(list(p.pictures.iterdir())) == 1
    # over the limit: the oldest picture goes, its line stays, and it is copied again when it comes back
    c = Keep(d / 'cap', pictures_max=250)
    ids = []
    for n in (1, 2, 3):
        (box / f'{n}.png').write_bytes(png(n))
        ids.append(c.heard(f'number {n}', [box / f'{n}.png'], inbox=box, now=now + n)[0]['id'])
        time.sleep(0.02)                           # file times decide which is oldest
    assert [bool(c.picture(e)) for e in c.recent()] == [True, True, False] and len(c.recent()) == 3
    assert c.picture(c.heard('back', [box / '1.png'], inbox=box)[0]) and sum(f.stat().st_size for f in c.pictures.iterdir()) <= 250

    # two big pictures of one size that differ between the slices stay two, and each is known again
    b = Keep(d / 'twins')
    one, two = bytearray(png(5, 3 * 2**20)), bytearray(png(5, 3 * 2**20))
    two[40 * 2**10] = 6
    (box / 'one.png').write_bytes(one), (box / 'two.png').write_bytes(two)
    for _ in range(2):
        got = b.heard('', [box / 'one.png', box / 'two.png'], inbox=box)
    assert [e['n'] for e in got] == [2, 2] and [b.picture(e).read_bytes() for e in got] == [one, two]

    # find, forget, and a torn line
    for i, (words, site) in enumerate((('a quiet kettle', 'tea.example'), ('green tea shelf', 'wood.example'), ('desk lamps', 'light.example'))):
        k.heard(f'{words} https://{site}/x', [], 'orchard', now=now + 20 + i)
    assert [e['where'] for e in k.find('the tea')] == ['https://wood.example/x', 'https://tea.example/x']
    assert len(k.find('lamp')) == 2 and k.find('dim path') and not k.find('tea lamp') and not k.find('the')
    with k.log.open('a') as f:
        f.write('{"do": "new", "id": "to')         # the power went mid-line
    gone = k.recent(1)[0]
    assert k.heard('after https://after.example', [], now=now + 30) and len(Keep(k.folder).recent(9)) == 5
    assert k.forget(gone['id'])['where'] == 'https://light.example/x' and k.forget(gone['id']) is None
    assert gone['id'] not in k.log.read_text() and json.loads(k.trash.read_text())['id'] == gone['id'] and mode(k.trash) == mode(k.log) == 0o600
    assert len(Keep(k.folder).recent(9)) == 4

    # the spoken commands
    said = k.verb('Konputer, what did I save?', now + 86400)
    assert said.split('\n')[:2] == ['4 saved:', '- [after.example](https://after.example), yesterday, "after"'], said
    assert 'Answer: Too dim for a path.' in said
    for t in ('what have I saved', 'show me what I saved', 'What did I save today?', 'list my saved links', 'find what I saved'):
        assert k.verb(t, now).startswith('4 saved:'), t
    assert k.verb('what did I save today', now + 9e5) == 'Nothing saved today.'
    for t in ('find what I saved about tea', 'Please find what I\u2019ve saved about the tea.', 'what did I save about tea?', 'show me what I saved on tea'):
        assert k.verb(t, now).startswith('2 found:'), (t, k.verb(t, now))
    assert k.verb('find what I saved about boats') == 'Nothing saved about boats.'
    for t in ('save this', 'save the file', 'save it for later', 'find the bug', 'find my notes about tea', 'find out what I saved by switching',
              'what did I save the file as', 'what did I save by switching banks', 'what did I save on money', 'did I save that',
              'what did I say', 'what did I save about tea and send it to Kim', 'find what I saved about tea, then fix the page',
              'forget it', 'forget the last one', 'forget what I said', "don't forget the last one I saved", 'forget the last one I saved for Kim',
              'I found what I saved about tea', 'show me the last one I saved', 'delete the last one', 'delete the last file I saved',
              'why did it forget the last one I saved', 'find what I saved about', 'https://a.example/what-did-i-save', '', None):
        assert k.verb(t) is None, (t, k.verb(t))
    assert len(k.recent(9)) == 4                   # no lookalike forgot anything
    assert k.verb('forget the last one I saved', now).startswith('Forgotten: [after.example]') and len(k.recent(9)) == 3
    for i in range(7):
        k.heard(f'https://many.example/{i}', [], now=now + 40 + i)
    assert k.verb('what did I save', now).split('\n')[0] == '10 saved, the newest 5:' and k.verb('what did I save', now).count('\n- ') == 5

    # two threads at once lose nothing
    t = Keep(d / 'threads')
    ts = [threading.Thread(target=lambda a=a: [t.heard(f'https://t.example/{a}/{i}') for i in range(20)]) for a in range(4)]
    [x.start() for x in ts], [x.join() for x in ts]
    assert len(Keep(t.folder).recent(999)) == 80

    # a store that cannot be written says so in the journal and lets the turn go on
    (d / 'file').write_text('x')
    quiet, sys.stderr = sys.stderr, open(os.devnull, 'w')
    try:
        b = Keep(d / 'file')
        assert b.heard('https://a.example', []) == [] and b.recent() == [] and b.forget('x') is None and b.verdict('x', 'y') is False
        assert k.heard(None, None) == [] and k.heard('https://a.example/1', [None, 7], inbox=box)
    finally:
        sys.stderr.close()
        sys.stderr = quiet

    # speed with 2,000 entries, the first call after a restart included (best of five: other work runs here too)
    big = Keep(d / 'big')
    big.folder.mkdir()
    big.log.write_text(''.join(json.dumps({'do': 'new', 'id': f'l{i}', 'at': now, 'kind': 'link', 'project': 'orchard', 'pic': '', 'state': 'new',
                                           'where': f'https://a.example/page/{i}', 'words': f'some words that were said about number {i} ' * 3}) + '\n' for i in range(2000)))
    (box / 'photo.png').write_bytes(png(9, 24 * 2**20))
    slow = {}
    for name, do in (('first', lambda i: Keep(big.folder).heard(f'https://b.example/{i}')), ('heard', lambda i: big.heard(f'https://c.example/{i}')),
                     ('picture', lambda i: (big.heard('see', [box / 'photo.png'], inbox=box), [f.unlink() for f in big.pictures.iterdir()])),
                     ('wall', lambda i: big.heard('[(' * 100_000 + ' https://b.example/0')),
                     ('plain', lambda i: big.heard('an ordinary sentence')), ('verdict', lambda i: big.verdict('l5', f'fine {i}')),
                     ('find', lambda i: big.find('number 77')), ('verb', lambda i: big.verb('what did I save')), ('forget', lambda i: big.forget(f'l{100 + i}'))):
        took = []
        for i in range(5):
            t0 = time.perf_counter()
            do(i)
            took.append((time.perf_counter() - t0) * 1000)
        slow[name] = round(min(took), 1)
    print('ms with 2,000 entries:', slow)
    assert len(big.recent(9999)) == 2006 and max(slow.values()) < 200, slow     # normally under 20; a busy machine must not fail the whole check


if __name__ == '__main__':
    if sys.argv[1:] != ['selftest']:
        sys.exit('usage: keep.py selftest')
    print(selftest())
