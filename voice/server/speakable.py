"""Markdown answer -> text a phone can speak aloud.

Pure functions, no I/O. The model is already asked (via --append-system-prompt) to answer
in spoken prose; this is the belt-and-braces pass for when it forgets.
"""
import re

# Words the register uses that TTS mangles or that read better expanded.
_SUBS = [
    (re.compile(r'\bbin/muster\.sh\b'), 'muster'),
    (re.compile(r'\bcontext/state\.md\b'), 'the state file'),
    (re.compile(r'\bcontext/next\.md\b'), 'the next file'),
    (re.compile(r'\bcontext/decisions\.md\b'), 'the decision record'),
    (re.compile(r'\b~/\.claude\b'), 'the runtime'),
]

_CODE_BLOCK = re.compile(r'```.*?```', re.S)
_INLINE_CODE = re.compile(r'`([^`]*)`')
_TICKS = re.compile(r'(?<!`)`([^`\n]+)`(?!`)')
_LINK = re.compile(r'\[([^\]]+)\]\([^)]+\)')
_HEADING = re.compile(r'^#{1,6}\s*', re.M)
_BULLET = re.compile(r'^\s*[-*+]\s+', re.M)
_NUMBULLET = re.compile(r'^\s*\d+[.)]\s+', re.M)
_RICH_LINK = re.compile(r'\[[^\]\n\[]+\]\(https?://[^\s()]+(?:\([^\s()]*\)[^\s()]*)*\)')
_KEY = re.compile(r'\*\*(?=\S)([^\n]*?\S)\*\*(?!\*)')
_HALF = re.compile(r'(?:^|(?<=\s))\*\*(?=[^\s*])|(?<=[^\s*])\*\*(?=[\s.,:;!?]|$)')
_EMPH = re.compile(r'(\*\*|__|\*|_)(?=\S)(.+?)(?<=\S)\1')
_TABLE_ROW = re.compile(r'^\s*\|.*\|\s*$', re.M)
_HRULE = re.compile(r'^\s*([-=_*]\s*){3,}$', re.M)
_PATH = re.compile(r'(?<![\w/])(?:~|/home/\w+)?(?:/[\w.@-]+){2,}/?')
_URL = re.compile(r'\bhttps?://[^\s<>"\'`)\]*]+')
_WS = re.compile(r'[ \t]+')
_BLANKS = re.compile(r'\n{2,}')

MAX_CHARS = 600


def commands(text: str, keep) -> str:
    """keep(match) for every command in backticks: more than one word, or an address in it. A single word is only a name."""
    return _TICKS.sub(lambda m: keep(m) if re.search(r'\S\s+\S|://', m.group(1)) else m.group(0), text)


def nodash(text: str) -> str:
    """No em dashes on the phone, whoever wrote the words: a range reads "to", the rest a comma."""
    held = []                                      # a command keeps its dashes: "git checkout -- file"
    text = commands(text or '', lambda m: held.append(m.group(0)) or f'\x04{len(held) - 1}\x04')
    t = re.sub(r'(?<=\d)[ \t]*[\u2013\u2014][ \t]*(?=\d)', ' to ', text or '')
    t = re.sub(r'(?m)^([ \t]*)[\u2014\u2015][ \t]*', r'\1', t)                       # opening a line
    t = re.sub(r'[ \t]*(?:[\u2014\u2015]|(?<=[ \t])(?:\u2013|--)(?=[ \t]))[ \t]*', ', ', t)
    t = re.sub(r', (?=[.,;:!?)])', '', t)
    t = re.sub(r'(?m), $', ',', t)
    return re.sub('\x04(\\d+)\x04', lambda m: held[int(m.group(1))], t)


DRAWN = ('[[px]]', '[[edge]]')                    # lines the phone draws instead of reading


def plain(text: str) -> str:
    """A rich sentence without its marks: the words alone. The phone's richStrip mirrors it."""
    t = _RICH_LINK.sub(lambda m: m.group(0)[1:m.group(0).index('](')], text or '')
    held = []                                      # what is inside a command is never a mark
    t = commands(t, lambda m: held.append(m.group(1)) or f'\x04{len(held) - 1}\x04')
    t = _HALF.sub('', _KEY.sub(r'\1', t))
    return re.sub('\x04(\\d+)\x04', lambda m: held[int(m.group(1))], t)


def speakable(text: str, max_chars: int = MAX_CHARS, rich: bool = False) -> str:
    """Strip markdown and cap length; keep it sounding like a sentence, not a document.
    rich: "**key words**" and "[words](web address)" stay, for a phone that draws them and says only the words."""
    if text.lstrip().startswith(DRAWN):           # a pixel row or a diagram edge: drawn by the phone, never spoken
        return text.strip()
    urls = []                                      # addresses sit out: no cleanup may touch them
    def hold(m):
        urls.append(m.group(0))
        return f'\x00{len(urls) - 1}\x00'
    if rich:
        text = commands(text, hold)                 # whole and with its marks: the phone shows it as one piece to copy
    t = nodash(text)
    if rich:
        t = _KEY.sub('\x01\\1\x02', _RICH_LINK.sub(hold, t))
        t = _HALF.sub('', t).replace('**', '\x03')      # half a mark goes, a lone "**" is only text
    t = _URL.sub(hold, t)
    t = _CODE_BLOCK.sub(' a code block. ', t)
    t = _TABLE_ROW.sub('', t)
    t = _HRULE.sub('', t)
    t = _LINK.sub(r'\1', t)
    t = _HEADING.sub('', t)
    t = _BULLET.sub('', t)
    t = _NUMBULLET.sub('', t)
    # emphasis twice: handles bold inside italic
    t = _EMPH.sub(r'\2', t)
    t = _EMPH.sub(r'\2', t)
    t = _INLINE_CODE.sub(r'\1', t)
    for rx, sub in _SUBS:
        t = rx.sub(sub, t)
    # a remaining long path is read as its last component
    t = _PATH.sub(lambda m: m.group(0).rstrip('/').rsplit('/', 1)[-1], t)
    t = _WS.sub(' ', t)
    t = _BLANKS.sub('. ', t).replace('\n', ' ')
    t = re.sub(r'\s+([.,;:!?])', r'\1', t)
    t = re.sub(r'\.\s*\.', '.', t).strip()
    if len(t) > max_chars:
        cut = t[:max_chars]
        # cut at the last sentence end if one exists reasonably far in
        m = list(re.finditer(r'[.!?]\s', cut))
        t = cut[:m[-1].end()].strip() if m and m[-1].end() > max_chars // 3 \
            else cut.rsplit(' ', 1)[0] + '.'
    t = re.sub('[\x01\x02]', '**', t) if t.count('\x01') == t.count('\x02') else re.sub('[\x01\x02]', '', t)   # cut in half: no mark
    t = t.replace('\x03', '**')
    return re.sub('\x00(\\d+)\x00', lambda m: urls[int(m.group(1))], t)


def sentences(text: str):
    """Split streamed text into speakable sentences; returns (complete, remainder)."""
    parts, at = [], 0
    for m in re.finditer(r'(?<=[.!?])\s+', text):
        if text.count('`', at, m.start()) % 2 == 0:      # a stop inside a command ("find . -name x") ends nothing
            parts.append(text[at:m.start()])
            at = m.end()
    parts.append(text[at:])
    if len(parts) <= 1:
        return [], text
    return parts[:-1], parts[-1]


class BlockSplit:
    """Streamed text -> (sentence, block) pairs, keeping the reply's line structure. Every line
    is a block — a paragraph, a list item, a numbered item or a heading — and its first sentence
    carries the tag, so the phone can draw a real list instead of one run-on line. Sentences
    inside a line still stream as soon as they end. The list marker is cut off before the line
    is split ("1." is not a sentence). Code-fence contents and table rows are not spoken."""
    _MARK = re.compile(r'^\s*(?:(?P<ol>\d{1,3})[.)]|(?P<li>[-*•])|(?P<h>#{1,6}))\s+')

    def __init__(self):
        self.buf, self.kind, self.tagged, self.code = '', None, False, False

    def _decide(self, line: str):
        m = self._MARK.match(line)
        if not m:
            self.kind = 'p'
            return
        self.kind = 'ol:' + m.group('ol') if m.group('ol') else 'li' if m.group('li') else 'h'
        self.buf = self.buf[m.end():]

    def _take(self, parts, out):
        for p in parts:
            if p.strip():
                out.append((p, None if self.tagged else self.kind or 'p'))
                self.tagged = True

    def feed(self, text: str) -> list:
        out = []
        self.buf += text
        while True:
            i = self.buf.find('\n')
            line = self.buf if i < 0 else self.buf[:i]
            fence = line.strip().startswith('```')
            if self.kind is None and not fence and not self.code and (i >= 0 or len(line.lstrip()) >= 5):
                self._decide(line)
                i = self.buf.find('\n')
                line = self.buf if i < 0 else self.buf[:i]
            px = line.lstrip().startswith(DRAWN)        # a drawn line travels whole, once its line ends
            if i < 0:
                if self.kind is not None and not self.code and not fence and not px:
                    full, rest = sentences(self.buf)
                    self._take(full, out)
                    self.buf = rest
                return out
            self.buf = self.buf[i + 1:]
            if fence:
                self.code = not self.code
                if self.code:
                    self.kind, self.tagged = 'p', False
                    self._take(['a code block.'], out)
            elif px and not self.code:
                self._take([line.strip()], out)
            elif not self.code and not line.lstrip().startswith('|'):
                self._take(re.split(r'(?<=[.!?])\s+', line), out)
            self.kind, self.tagged = None, False

    def end(self) -> list:
        out = []
        if self.buf.strip() and not self.code:
            if self.kind is None:
                self._decide(self.buf)
            self._take(re.split(r'(?<=[.!?])\s+', self.buf), out)
        self.buf = ''
        return out


def blk_text(s: str, tag) -> str:
    """A sentence for the phone: [[blk:tag]] in front when it opens a block (stripped there)."""
    return (f'[[blk:{tag}]]' + s) if (tag and s) else s


if __name__ == '__main__':
    import sys
    if '--selftest' in sys.argv:
        sample = (
            "**Two things.** The repo is `ahead 3` — see [the log](reports/log/x.md).\n\n"
            "```bash\ngit push\n```\n"
            "1. Run `tools/fleet/muster.sh` for the board\n"
            "- Then read context/state.md\n\n"
            "| a | b |\n|---|---|\n| 1 | 2 |\n"
            "Paths like /some/project/context/next.md become short."
        )
        out = speakable(sample)
        print(out)
        bad = [tok for tok in ('**', '```', '](', '| a |', '/home/') if tok in out]
        assert not bad, f'markdown survived: {bad}'
        assert 'muster' in out and 'the state file' in out
        c, r = sentences('One done. Two done. Three is not fini')
        assert c == ['One done.', 'Two done.'] and r == 'Three is not fini'
        assert len(speakable('word ' * 500)) <= MAX_CHARS + 1
        for raw, want in (('Done \u2014 all good.', 'Done, all good.'), ('Takes 5\u201321 seconds', 'Takes 5 to 21 seconds'),
                          ('one\u2014two', 'one, two'), ('a \u2013 b -- c', 'a, b, c'), ('really \u2014.', 'really.'),
                          ('\u2014 yes', 'yes'), ('- item\n- [[pick]] x', '- item\n- [[pick]] x'), ('git log --oneline', 'git log --oneline')):
            assert nodash(raw) == want, (raw, nodash(raw))
        for raw, want in (('**Find it:** in *the* list.', '**Find it:** in the list.'), ('See [the _log_](https://a.b/c_d_(e)).', 'See [the _log_](https://a.b/c_d_(e)).'),
                          ('see [x](a/b.md) `now`', 'see x now'), ('**One. ', 'One.'), ('And jobs** in the, 2 ** 3 times.', 'And jobs in the, 2 ** 3 times.'), ('**a** and **b**', '**a** and **b**')):
            assert speakable(raw, rich=True) == want, (raw, speakable(raw, rich=True))
        assert plain('**Find [it](https://a.b/c)** now, 2 ** 3') == 'Find it now, 2 ** 3' and plain('**One.') == 'One.' and plain('two.**') == 'two.'
        assert len(speakable('**' + 'word ' * 500 + 'x**', rich=True)) <= MAX_CHARS + 1 and '**' not in speakable('**' + 'word ' * 500 + 'x**', rich=True)
        print('selftest OK')
