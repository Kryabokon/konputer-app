"""desk — one thread: relay a phone utterance INTO the Claude Code TUI already open at the desk.

comms.py decides between two paths for a session turn. When a TUI is running in the
project's tmux session, the phone's words are typed into that TUI (tmux send-keys) and the
reply is read back from the session's own JSONL as it is written. When none is, comms.py
falls back to its `claude -p` path. This module owns the first path:

    live_lease(conf)      -> which pane, if any, to relay into
    active_session(conf)  -> the sid of that desk session
    relay(...)            -> type, tail, speak

How the JSONL is read (verified against real transcripts, 2026-09-02):
  * one JSON object per line; `assistant` lines hold ONE content block in
    message.content[0] and carry message.stop_reason;
  * every block of one API message carries that message's FINAL stop_reason, and a
    thinking block is written BEFORE its text sibling — so the first `end_turn` seen is
    not the end of the answer. An end stop opens a short grace window; the `system`
    `turn_duration` line closes the turn for certain;
  * thinking blocks carry empty text: a state, not content;
  * on submit the TUI writes a `queue-operation`/`enqueue` line within milliseconds, then
    the `user` line. The enqueue is the ack, and the file it lands in is the target — a
    TUI started with --continue has no sid on its command line, so growth is the only key.

stdlib only. Python 3.13.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402
import prompts  # noqa: E402
import touch  # noqa: E402
from speakable import BlockSplit, blk_text, speakable  # noqa: E402

END_STOPS = ('end_turn', 'stop_sequence')
MODULES_DOC = str(paths.VOICE / 'modules.md')   # the module markers (session 25)
# The Length setting reaches the desk through the tag (session 13: it only reached the phone's own
# thread, so desk replies stayed at three sentences and a list whatever the slider said).
_LAYERS = ('a simple question gets at most three short sentences, a complex subject is written in layers with a blank '
           'line between them: the plain answer first, then why, then an offer of the details instead of the details, '
           'the Detail dial setting how many layers; one idea per sentence, what is known before what is new, a new '
           'term explained where it first appears, **bold** only on a line\'s label or the one key word; ')
_BRIEF = (_LAYERS + 'any two or more items, steps or choices go as a markdown '
          'list, one per line starting "- " or "1. ", at most five items; a longer list is never written out whole: name its groups with their counts and offer them as choices')
TAG = (f'  (spoken from the phone and shown on its screen; lead with the answer or the next action; '
       f'{_BRIEF}; no tables, no code; when you offer choices to pick from, start each of '
       'those list lines with "- [[pick]] ", which makes it a button; for a timer, a task list, live dials or a drawing, write a '
       f'module marker on its own line, as {MODULES_DOC} says; write plainly and naturally: contractions, short sentences of '
       'uneven length, no em dashes or semicolons, no filler, sales words, clever closing lines or lists of three)')
_LENGTHS = {
    'one': ('the Length setting is One, which outranks the Detail dial: ONE short sentence and nothing '
            'else, no list and no caveat, except [[pick]] lines starting "- " when the human must choose'),
    'full': ('up to two short paragraphs, and any two or more items, steps or choices go as a markdown '
             'list, one per line starting "- " or "1. "'),
}


def phone_tag(length: str = 'brief') -> str:
    return TAG.replace(_BRIEF, _LENGTHS.get(length, _BRIEF))


ACK_TIMEOUT = 3.0     # s: the TUI writes the enqueue line within milliseconds
POLL = 0.2            # s: tail poll interval
END_GRACE = 1.0       # s: after an end stop, wait this long for sibling blocks
_CTRL = re.compile(r'[\x00-\x1f\x7f]+')


# ----------------------------------------------------------------------------- paths & conf

def state_dir(conf: dict) -> Path:
    return Path(conf.get('STATE_DIR') or paths.STATE)


def lease_path(conf: dict) -> Path:
    return state_dir(conf) / 'desk.lease'


def session_dir(conf: dict) -> Path:
    """Claude Code keys the transcript dir by cwd with '/' -> '-' (same rule comms.py uses).
    PROJECTS_DIR is an override so a test can point at a scratch tree, never at ~/.claude."""
    root = Path(conf.get('PROJECTS_DIR') or paths.SESSIONS)
    slug = str(Path(conf.get('PROJECT_DIR') or paths.HOME_PROJECT)).replace('/', '-')
    return root / slug


def allowed_commands(conf: dict) -> set:
    raw = str(conf.get('DESK_COMMANDS') or 'claude,node')
    return {c.strip() for c in raw.split(',') if c.strip()}


def sanitise(text: str) -> str:
    return ' '.join(_CTRL.sub(' ', text or '').split())


_PASTE_TAG = re.compile(r'</?pasted_content[^>]*>')


def same_start(line: str, transcript: str) -> bool:
    """Is `line` (as the TUI recorded it) the phone's `transcript`? A long message typed in
    one burst is taken as a paste and recorded wrapped in <pasted_content> tags with leading
    newlines (seen 2026-11-26: the answer never reached the phone, because a plain
    startswith missed its own words). Compare with the tags and whitespace taken out."""
    a = ' '.join(_PASTE_TAG.sub(' ', line or '').split())
    b = ' '.join((transcript or '').split())
    if b.startswith('/'):         # a slash command is recorded as <command-name>/x</command-name>
        cmd = b.split()[0]
        if f'<command-name>{cmd}</command-name>' in a:
            return True
    return bool(b) and a.startswith(b[:200])


# ----------------------------------------------------------------------------- probe

class Probe:
    """Every touch of the outside world — tmux, live pids, /proc — goes through one object,
    so a selftest can swap in a fake (`desk.PROBE = FakeProbe(...)`) and drive the
    resolution rules without a tmux server or real processes."""

    def tmux(self, *args, timeout: float = 5.0):
        """stdout of a tmux command, or None when tmux is missing/fails/times out."""
        try:
            r = subprocess.run(['tmux', *args], capture_output=True, text=True,
                               timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return r.stdout if r.returncode == 0 else None

    def pid_alive(self, pid) -> bool:
        try:
            os.kill(int(pid), 0)
        except (ProcessLookupError, ValueError, TypeError, OverflowError):
            return False
        except PermissionError:
            return True
        return True

    def proc_table(self) -> dict:
        """{pid: (ppid, argv)} for every process /proc will show us. One walk, reused."""
        table = {}
        try:
            entries = os.listdir('/proc')
        except OSError:
            return table
        for entry in entries:
            if not entry.isdigit():
                continue
            try:
                with open(f'/proc/{entry}/stat', 'rb') as f:
                    stat = f.read()
                # comm sits in parentheses and may contain spaces: split after the LAST ')'
                rest = stat[stat.rindex(b')') + 2:].split()
                ppid = int(rest[1])
                with open(f'/proc/{entry}/cmdline', 'rb') as f:
                    argv = [c.decode('utf-8', 'replace') for c in f.read().split(b'\0') if c]
            except (OSError, ValueError, IndexError):
                continue
            table[int(entry)] = (ppid, argv)
        return table


PROBE = Probe()


def _tmux(*args, **kw):
    return PROBE.tmux(*args, **kw)


def pane_alive(pane: str, allowed: set) -> bool:
    out = _tmux('display', '-p', '-t', pane, '#{pane_dead} #{pane_current_command}')
    if not out:
        return False
    parts = out.strip().split()
    return len(parts) == 2 and parts[0] == '0' and parts[1] in allowed


def _pid_alive(pid) -> bool:
    return PROBE.pid_alive(pid)


# Claude Code's folder-trust dialog, shown when a session opens in a folder it has not seen.
# Its default choice is "No, exit": typed text plus Enter answers it, and Claude and the
# tmux session go down with it (2026-11-27). A pane showing it must never be typed into.
# Two DISTINCT markers are required, so a chat that merely mentions trust does not match.
_TRUST_MARKERS = (
    'quick safety check',
    'is this a project you created or one you trust',
    'yes, i trust this folder',
    'no, exit',
    'do you trust the files in this folder',
)
_TUI_GLYPHS = re.compile(r'[─-╿❯›]')   # box drawing, the ❯ / › cursor


def pane_blocked(pane: str):
    """A short reason when the pane is sitting on a blocking modal (the folder-trust
    dialog, a permission or multiple-choice prompt), else None. Reads the visible screen with capture-pane; a failed capture is
    not treated as blocked (send-keys would fail on the same pane anyway)."""
    screen = _tmux('capture-pane', '-p', '-t', pane)
    if not screen:
        return None
    flat = ' '.join(_TUI_GLYPHS.sub(' ', screen).lower().split())
    hits = [m for m in _TRUST_MARKERS if m in flat]
    if len(hits) >= 2:
        return 'folder-trust question'
    return 'question' if prompts.parse(screen) else None     # typed text plus Enter would answer it


# ----------------------------------------------------------------------------- discovery

def _valid_lease(conf: dict):
    """The lease file as a dict if its pid is alive and its pane runs an allowed command;
    otherwise the file is renamed desk.lease.stale and None is returned."""
    lp = lease_path(conf)
    if not lp.is_file():
        return None
    try:
        lease = json.loads(lp.read_text())
    except (ValueError, OSError):
        lease = None
    if not isinstance(lease, dict):
        lease = None
    pane = (lease or {}).get('pane')
    # A lease belongs to one project's session. After a switch to another project it is not
    # stale — it is someone else's: ignore it (keep the file) so the switch actually lands.
    want = conf.get('DESK_TARGET') or 'konputer'
    if lease and lease.get('target') and lease.get('target') != want:
        return None
    if lease and pane and _pid_alive(lease.get('pid')) and pane_alive(pane, allowed_commands(conf)):
        return {'pane': pane, 'target': lease.get('target') or conf.get('DESK_TARGET') or 'konputer',
                'sid': lease.get('sid') or None, 'pid': lease.get('pid'), 'auto': False}
    try:
        os.replace(lp, lp.parent / 'desk.lease.stale')
    except OSError:
        pass
    return None


def _candidates(conf: dict) -> list:
    """Live panes of tmux session DESK_TARGET running an allowed command:
    [{'pane', 'command', 'pid'}] in tmux order. [] when the session is absent."""
    allowed = allowed_commands(conf)
    target = conf.get('DESK_TARGET') or 'konputer'
    out = _tmux('list-panes', '-s', '-t', f'={target}', '-F',
                '#{pane_id} #{pane_current_command} #{pane_dead} #{pane_pid}')
    if not out:
        return []
    found = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[2] == '0' and parts[1] in allowed:
            pid = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else None
            found.append({'pane': parts[0], 'command': parts[1], 'pid': pid})
    return found


def live_lease(conf: dict):
    """The pane to relay into, or None when comms.py should use its -p path.

    (1) an explicit lease (~/.local/state/comms/desk.lease, written by attach.sh --inner),
        honoured only while its pid is alive and its pane runs an allowed command; a dead
        lease is renamed desk.lease.stale and discovery continues;
    (2) auto-discovery over the panes of tmux session DESK_TARGET: exactly one live pane
        running an allowed command -> that pane; none -> None; several -> {'ambiguous': [...]}.
    """
    lease = _valid_lease(conf)
    if lease:
        return lease
    target = conf.get('DESK_TARGET') or 'konputer'
    panes_ = [c['pane'] for c in _candidates(conf)]
    if not panes_:
        return None
    if len(panes_) > 1:
        return {'ambiguous': panes_, 'target': target}
    return {'pane': panes_[0], 'target': target, 'auto': True}


_SID_FLAGS = ('--resume', '--session-id')
CONTINUE_WINDOW = 6 * 3600     # s: how fresh the newest jsonl must be for the --continue rule


def _sid_in_argv(argv: list):
    for i, a in enumerate(argv):
        if a in _SID_FLAGS and i + 1 < len(argv):
            return argv[i + 1]
        for flag in _SID_FLAGS:
            if a.startswith(flag + '='):
                return a[len(flag) + 1:]
    return None


def _sid_of_pid(pid, table: dict):
    """The sid named on the command line of `pid` or any descendant (claude-launch execs
    claude, so the pane process is usually claude itself; a shell wrapper puts it one down)."""
    if pid is None:
        return None
    children = {}
    for p, (pp, _argv) in table.items():
        children.setdefault(pp, []).append(p)
    queue, seen = [pid], set()
    while queue:
        p = queue.pop(0)
        if p in seen:
            continue
        seen.add(p)
        if p in table:
            sid = _sid_in_argv(table[p][1])
            if sid:
                return sid
        queue.extend(children.get(p, []))
    return None


def _newest_session(conf: dict):
    """(sid, mtime) of the most recently modified *.jsonl in the session dir, or None."""
    d = session_dir(conf)
    if not d.is_dir():
        return None
    files = sorted(d.glob('*.jsonl'), key=lambda p: p.stat().st_mtime)
    return (files[-1].stem, files[-1].stat().st_mtime) if files else None


def panes(conf: dict) -> list:
    """Every candidate pane with its best-effort sid: [{'pane','command','pid','sid'}].
    sid comes from a valid lease naming that pane, else from the process tree, else None."""
    lease = _valid_lease(conf)
    cands = _candidates(conf)
    table = PROBE.proc_table() if cands else {}
    out = []
    for c in cands:
        sid = None
        if lease and lease['pane'] == c['pane'] and lease.get('sid'):
            sid = lease['sid']
        if sid is None:
            sid = _sid_of_pid(c['pid'], table)
        out.append({**c, 'sid': sid})
    return out


def pane_for_sid(conf: dict, sid: str):
    """The pane currently WRITING session `sid`, or None.

    (a) a valid lease whose sid matches;
    (b) a candidate pane whose process tree names `--resume <sid>` / `--session-id <sid>`;
    (c) exactly one candidate pane, whose command line names no sid at all, while `sid`
        is the newest *.jsonl in the session dir and was modified within CONTINUE_WINDOW —
        the `--continue` case, where the command line cannot tell us.
    """
    if not sid:
        return None
    target = conf.get('DESK_TARGET') or 'konputer'
    lease = _valid_lease(conf)
    if lease and lease.get('sid') == sid:
        return {'pane': lease['pane'], 'target': lease['target'], 'auto': False, 'sid': sid,
                'via': 'lease'}
    cands = _candidates(conf)
    if not cands:
        return None
    table = PROBE.proc_table()
    known = {c['pane']: _sid_of_pid(c['pid'], table) for c in cands}
    for c in cands:
        if known[c['pane']] == sid:
            return {'pane': c['pane'], 'target': target, 'auto': True, 'sid': sid,
                    'via': 'cmdline'}
    if len(cands) == 1 and known[cands[0]['pane']] is None:
        newest = _newest_session(conf)
        if newest and newest[0] == sid and time.time() - newest[1] <= CONTINUE_WINDOW:
            return {'pane': cands[0]['pane'], 'target': target, 'auto': True, 'sid': sid,
                    'via': 'continue'}
    return None


def active_session(conf: dict):
    """sid of the desk session: the lease's sid, else the newest *.jsonl in the session dir."""
    lease = live_lease(conf)
    if not lease or 'pane' not in lease:
        return None
    if lease.get('sid'):
        return lease['sid']
    d = session_dir(conf)
    if not d.is_dir():
        return None
    files = sorted(d.glob('*.jsonl'), key=lambda p: p.stat().st_mtime)
    return files[-1].stem if files else None


# ----------------------------------------------------------------------------- tailing

class Tail:
    """Incremental reader of one JSONL file. Only complete lines are parsed; a partial
    trailing line is kept as bytes until its newline arrives — never dropped, never
    decoded in halves. `pending` holds events read past a match, for the next phase."""

    def __init__(self, path, offset: int = 0):
        self.path = Path(path)
        self.offset = offset
        self.rest = b''
        self.pending = []

    def read_new(self) -> list:
        try:
            with open(self.path, 'rb') as f:
                f.seek(self.offset)
                data = f.read()
        except OSError:
            return []
        if not data:
            return []
        self.offset += len(data)
        *lines, self.rest = (self.rest + data).split(b'\n')
        out = []
        for raw in lines:
            raw = raw.strip()
            if not raw:
                continue
            try:
                ev = json.loads(raw.decode('utf-8', 'replace'))
            except ValueError:
                continue
            if isinstance(ev, dict):
                out.append(ev)
        return out


def jsonl_sizes(d: Path) -> dict:
    return {p: p.stat().st_size for p in d.glob('*.jsonl')} if d.is_dir() else {}


def _blocks(ev: dict) -> list:
    content = (ev.get('message') or {}).get('content')
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}]
    return [b for b in (content or []) if isinstance(b, dict)]


def _text_of(ev: dict) -> str:
    return '\n'.join(b.get('text') or '' for b in _blocks(ev) if b.get('type') == 'text')


def _is_prompt(ev: dict) -> bool:
    """A user line that is a new prompt (text), not a tool_result."""
    return ev.get('type') == 'user' and any(b.get('type') == 'text' for b in _blocks(ev))


def tool_line(name: str, inp: dict) -> str:
    """One short phrase naming what a tool call is doing, read on a phone screen as a plain
    sentence (session 14): "Editing app.js", "Running checks", never a raw path in capitals."""
    if name.startswith('mcp__'):                    # "mcp__claude-in-chrome__navigate" -> "Browser: navigate"
        parts = name.split('__')
        return (parts[1].replace('claude-in-chrome', 'browser').replace('claude_ai_', '') + ': ' + parts[-1]).replace('_', ' ').capitalize()
    if name == 'Bash':
        d = (inp.get('description') or '').strip()
        if d:
            return d[:60]
        cmd = re.sub(r'^\s*cd\s+\S+\s*(?:&&|;)\s*', '', inp.get('command') or '')
        cmd = paths.short(cmd).strip().splitlines()[0] if cmd.strip() else ''
        return 'Running ' + (cmd[:40] + ('…' if len(cmd) > 40 else '')) if cmd else 'Running a command'
    verb = {'Read': 'Reading', 'Edit': 'Editing', 'Write': 'Writing', 'NotebookEdit': 'Editing'}
    if name in verb:
        return verb[name] + ' ' + Path(inp.get('file_path', '?')).name
    if name in ('Grep', 'Glob'):
        return 'Searching for ' + str(inp.get('pattern', ''))[:32]
    if name in ('WebFetch', 'WebSearch'):
        return 'Looking up ' + str(inp.get('url') or inp.get('query') or '')[:40]
    if name == 'Skill':
        return 'Using /' + str(inp.get('skill', ''))
    if name == 'Agent':
        return 'Asking a helper: ' + str(inp.get('description', ''))[:40]
    return name


_TAILS = re.compile(r'\s*\((?:Since you last heard from me|I cut you off|I.m replying to|I ticked these items|Personality dials|spoken from the phone).*', re.S)


def activity(path, project: str = '', reach: int = 2 * 2**20) -> dict:
    """What a session is busy with, from the end of its file: the message it is working on,
    when that arrived, and the tool calls since — {'asked', 'since', 'steps', 'acts', 'said'}. acts are the
    same calls with their size and files (touch.weigh) and plain words; files only when the project is given. said: its last words.
    An act has 'at', 'from' (when the turn began), 'n' (lines changed), 'why' (what Claude said before it) and, when it went wrong, 'bad'; 'spent' is what the turn's own messages used (touch.tokens).
    beats: the same acts with every thought and message between them, in order.
    Pictures make a turn's lines huge, so when its message is not in the last 2 MB it looks further back."""
    asked, since, steps, acts, beats, said, calls, spent = '', '', [], [], [], '', {}, {}
    before, back = 0.0, 0.0                       # when the last thing happened, and when the last answer came in
    try:
        with open(path, 'rb') as f:
            size = os.path.getsize(path)
            f.seek(max(0, size - reach))
            blob = f.read().decode(errors='replace')
    except OSError:
        blob, size = '', 0
    for line in blob.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get('type') == 'user' and calls:
            back = touch.stamp(ev.get('timestamp')) or back
            for r in (ev.get('message') or {}).get('content') or []:
                if isinstance(r, dict) and r.get('type') == 'tool_result' and r.get('is_error') and r.get('tool_use_id') in calls:
                    calls[r['tool_use_id']]['bad'] = True
        if ev.get('type') == 'user' and not ev.get('isMeta') and not ev.get('isCompactSummary'):
            t = asked_text(ev)
            if t:
                asked, since, steps = t, ev.get('timestamp') or '', []
                acts, beats, said, calls, spent = [], [], '', {}, {}
                before = back = touch.stamp(since)
        elif ev.get('type') == 'assistant':
            m = ev.get('message') or {}
            if m.get('usage'):
                spent[m.get('id')] = touch.tokens(m['usage'], m.get('model') or '')      # written once per block: the last counts
            for b in (ev.get('message') or {}).get('content') or []:
                if isinstance(b, dict) and b.get('type') == 'tool_use':
                    name, inp = b.get('name') or 'tool', b.get('input') or {}
                    w = touch.weigh(name, inp, project)
                    steps.append(tool_line(name, inp))
                    at = touch.stamp(ev.get('timestamp'))
                    before = at
                    acts.append({'asked': asked, 'from': touch.stamp(since) or None, 't': touch.plain(w) if name == 'Bash' and not inp.get('description') else steps[-1], 'at': at, 'n': touch.size(name, inp, w), 'why': said, **w})
                    beats.append(acts[-1])
                    calls[b.get('id')] = acts[-1]
                elif isinstance(b, dict) and b.get('type') == 'text' and (b.get('text') or '').strip():
                    said = b['text'].strip()
                if isinstance(b, dict) and (b.get('type') == 'thinking' or b.get('type') == 'text' and (b.get('text') or '').strip()):
                    at, mind = touch.stamp(ev.get('timestamp')), b['type'] == 'thinking'
                    beats.append({'asked': asked, 'from': touch.stamp(since) or None, 'at': at, 'why': said,
                                  'k': 'm' if mind else 's', 't': touch.thought(at - max(before, back) if before else 0) if mind else 'Wrote to you'})
                    before = at
    if not since and size > reach and reach < 32 * 2**20:
        return activity(path, project, reach * 4)
    return {'asked': asked, 'since': since, 'steps': steps, 'acts': acts, 'beats': beats, 'said': said, 'spent': sum(spent.values())}


def asked_text(ev) -> str:
    """What the human wrote in a `user` line, without what the app added; '' when the line is not theirs."""
    t = re.sub(r'</?pasted_content[^>]*>', '', _user_text(ev)).strip()
    return '' if t.startswith(('<', '[', 'Base directory for this skill')) else ' '.join(_TAILS.sub('', t).split())


def busy_note(path) -> str:
    """The chat's answer when a message has to wait: what Claude is on, in plain words."""
    a = activity(path) if path else {'asked': '', 'steps': []}
    out = 'Claude is busy, so your message is queued.'
    if a['asked']:
        out += f' Working on: "{a["asked"][:80].rstrip(" .")}".'
    if a['steps']:
        out += f' Right now: {a["steps"][-1].removeprefix("run: ").rstrip(".")}.'
    return out


def _user_text(ev) -> str:
    """The human's text in a `user` line: a bare string, or the text blocks joined."""
    c = (ev.get('message') or {}).get('content')
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return ' '.join(b.get('text', '') for b in c if isinstance(b, dict) and b.get('type') == 'text')
    return ''


def wait_ack(d: Path, sizes: dict, transcript: str, deadline: float, poll: float = POLL,
             clock=time.monotonic, sleep=time.sleep):
    """WAIT_ACK: the *.jsonl in `d` that grows an enqueue line starting with `transcript`.
    Returns its Tail (positioned after the enqueue; later events kept in .pending), or None."""
    tails = {}
    while True:
        for p in (sorted(d.glob('*.jsonl')) if d.is_dir() else []):
            t = tails.get(p)
            if t is None:
                t = tails[p] = Tail(p, sizes.get(p, 0))
            events = t.read_new()
            for i, ev in enumerate(events):
                if (ev.get('type') == 'queue-operation' and ev.get('operation') == 'enqueue'
                        and same_start(str(ev.get('content') or ''), transcript)):
                    t.pending = events[i + 1:]
                    return t
                # An IDLE TUI writes no enqueue line at all — the prompt goes straight to a
                # `user` line. That line is the ack; keep it in pending so WAIT_USER sees it.
                if ev.get('type') == 'user' and same_start(_user_text(ev), transcript):
                    t.pending = events[i:]
                    return t
        if clock() >= deadline:
            return None
        sleep(poll)


def follow_turn(tail: Tail, transcript: str, say, act, timeout: float, poll: float = POLL,
                clock=time.monotonic, sleep=time.sleep, stop=None) -> str:
    """WAIT_USER then IN_TURN over `tail`. Returns 'done' or 'timeout'.

    say(text) speaks one sentence; act(kind, data) emits an SSE event. Text is split into
    sentences as it arrives and the remainder is flushed at every state change and at the
    end, so nothing the model said is lost to a missing full stop.
    """
    phase = 'user'
    blocks = BlockSplit()          # lines -> paragraphs / list items for the phone
    agents = {}                    # Task tool_use id -> description
    last = clock()
    closing = None                 # monotonic deadline once an end stop has been seen

    def emit(pairs):
        for s, tag in pairs:
            s = speakable(s, rich=True)
            if s:
                say(blk_text(s, tag))

    def flush():
        emit(blocks.end())

    while True:
        if stop is not None and stop.is_set():     # STOP on the phone: Escape went to the pane
            return 'stopped'
        events = tail.pending + tail.read_new()
        tail.pending = []
        if events:
            last = clock()
        for ev in events:
            et = ev.get('type')
            if phase == 'user':
                if et == 'user' and same_start(_text_of(ev), transcript):
                    act('queued', {})
                    act('working', {})
                    phase = 'turn'
                continue
            if et == 'assistant':
                msg = ev.get('message') or {}
                for blk in _blocks(ev):
                    bt = blk.get('type')
                    if bt == 'text':
                        emit(blocks.feed(blk.get('text') or ''))
                        flush()                     # a session-file text block is whole
                    elif bt == 'thinking':
                        flush()
                        act('thinking', {'state': 'on'})
                    elif bt == 'tool_use':
                        flush()
                        name, inp = blk.get('name') or 'tool', blk.get('input') or {}
                        if name == 'Task':
                            tid = blk.get('id') or ''
                            agents[tid] = inp.get('description') or 'agent'
                            act('agent', {'id': tid, 'kind': inp.get('subagent_type') or 'agent',
                                          'what': agents[tid], 'state': 'running'})
                        else:
                            act('doing', {'text': tool_line(name, inp), **{k: v for k, v in touch.weigh(name, inp).items() if k in ('h', 'k')}})
                if msg.get('stop_reason') in END_STOPS:
                    closing = clock() + END_GRACE
            elif et == 'user':
                if _text_of(ev).startswith('[Request interrupted'):
                    flush()            # stopped at the desk (Escape): the turn is over
                    return 'stopped'
                if closing is not None and _is_prompt(ev):
                    flush()            # the desk moved on to a new prompt: our turn is over
                    return 'done'
                for blk in _blocks(ev):
                    tid = blk.get('tool_use_id')
                    if blk.get('type') == 'tool_result' and tid in agents:
                        act('agent', {'id': tid, 'what': agents.pop(tid), 'state': 'done'})
            elif et == 'system' and ev.get('subtype') == 'turn_duration':
                flush()
                return 'done'
        if closing is not None:
            if events:
                closing = clock() + END_GRACE      # siblings still landing; keep the window open
            elif clock() >= closing:
                flush()
                return 'done'
        if clock() - last > timeout:
            flush()
            say('Still working. Ask again in a moment for the result.')
            return 'timeout'
        sleep(poll)


# ----------------------------------------------------------------------------- relay

def interrupt(pane: str) -> bool:
    """Escape into the pane: Claude Code stops the turn it is on."""
    return bool(pane) and _tmux('send-keys', '-t', pane, 'Escape') is not None


def relay(transcript: str, lease: dict, conf: dict, say, act, stop=None, length: str = 'brief', tag: str = None) -> bool:
    """Type `transcript` into the leased pane and speak that session's reply. `tag` replaces the
    phone tag (comms sends the full set once per session, a short line after). True once typed."""
    if not lease or not lease.get('pane'):
        if lease and lease.get('ambiguous'):
            say('More than one Claude is open at the desk; close one.')
        else:
            say('No Claude is open at the desk.')
        return False
    pane = lease['pane']
    blocked = pane_blocked(pane)
    if blocked:
        target = lease.get('target') or conf.get('DESK_TARGET') or 'konputer'
        say(f'The {target} session at the desk is waiting on its {blocked}; '
            'answer it with the buttons in the chat.')
        return False
    text = sanitise(transcript)
    if not text:
        say('I heard nothing.')
        return False
    tag = text + (phone_tag(length) if tag is None else tag)
    d = session_dir(conf)
    sizes = jsonl_sizes(d)
    mode = _tmux('display', '-p', '-t', pane, '#{pane_in_mode}')
    if mode and mode.strip() == '1':
        _tmux('send-keys', '-t', pane, '-X', 'cancel')
    if _tmux('send-keys', '-t', pane, '-l', '--', tag) is None:
        say('I could not type into the desk.')
        return False
    time.sleep(0.15)
    _tmux('send-keys', '-t', pane, 'Enter')
    tail = wait_ack(d, sizes, text, time.monotonic() + ACK_TIMEOUT)
    if tail is None:
        # The TUI took the keys but no line reached the session: it is mid-turn and queued
        # them. Claude will read it when the current turn ends — say that, not "not taken".
        files = sorted(d.glob('*.jsonl'), key=lambda p: p.stat().st_mtime) if d.is_dir() else []
        sid = lease.get('sid')
        say(busy_note(d / f'{sid}.jsonl' if sid else files[-1] if files else None))
        return True
    follow_turn(tail, text, say, act, int(conf.get('TURN_TIMEOUT', 90)), stop=stop)
    return True


def type_raw(text: str, lease: dict) -> bool:
    """Type a bare command (e.g. /clear) with no phone tag and no waiting: /clear starts a
    new transcript file, so there is no reply in the old one to follow."""
    if not lease or not lease.get('pane') or not text or pane_blocked(lease['pane']):
        return False
    _tmux('send-keys', '-t', lease['pane'], 'C-u')     # half-typed text would turn /clear into a message
    if _tmux('send-keys', '-t', lease['pane'], '-l', '--', text) is None:
        return False
    time.sleep(0.15)
    return _tmux('send-keys', '-t', lease['pane'], 'Enter') is not None


def type_only(transcript: str, lease: dict, length: str = 'brief') -> bool:
    """Type into the desk without waiting for it: the TUI queues a message sent mid-turn
    and hands it to Claude when the turn ends."""
    if not lease or not lease.get('pane') or pane_blocked(lease['pane']):
        return False
    text = sanitise(transcript)
    if not text or _tmux('send-keys', '-t', lease['pane'], '-l', '--', text + phone_tag(length)) is None:
        return False
    time.sleep(0.15)
    return _tmux('send-keys', '-t', lease['pane'], 'Enter') is not None


# ----------------------------------------------------------------------------- selftest

def _selftest_tail() -> None:
    """Drive wait_ack + follow_turn against the fixture, appended from a thread in chunks
    that split lines mid-JSON. No tmux involved."""
    fx = Path(__file__).resolve().parent / 'fixtures' / 'desk-turn.jsonl'
    data = fx.read_bytes()
    transcript = 'what colour is the test lamp'
    chunk = 41
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        target = d / 'fixture-0001.jsonl'
        target.write_bytes(b'')
        sizes = jsonl_sizes(d)

        def writer():
            with open(target, 'ab') as f:
                for i in range(0, len(data), chunk):
                    f.write(data[i:i + chunk])
                    f.flush()
                    time.sleep(0.01)

        th = threading.Thread(target=writer, daemon=True)
        th.start()
        seq = []
        tail = wait_ack(d, sizes, transcript, time.monotonic() + 5, poll=0.02)
        assert tail is not None, 'no enqueue ack'
        status = follow_turn(tail, transcript, lambda s: seq.append(('say', s)),
                             lambda k, dd: seq.append((k, dd)), timeout=10, poll=0.02)
        th.join()
        assert status == 'done', status
        seq.append(('done', {}))
        kinds = [k for k, _ in seq]
        collapsed = [k for i, k in enumerate(kinds) if i == 0 or k != kinds[i - 1]]
        expected = ['queued', 'working', 'doing', 'thinking', 'say', 'done']
        assert collapsed == expected, f'{collapsed} != {expected}'
        assert kinds.count('say') >= 1
        assert not tail.rest, 'partial line left unparsed'
        for k, dd in seq:
            print(f'{k}: {dd}')
        print(f'lines split at {chunk}-byte chunks; {len(data)} bytes')
        print('OK')


class FakeProbe(Probe):
    """A tmux server, a process table and a set of live pids, all made of dicts."""

    def __init__(self, panes, alive, table):
        self.panes = panes            # [(pane_id, command, dead, pid)]
        self.alive = set(alive)
        self.table = table            # {pid: (ppid, argv)}

    def tmux(self, *args, **kw):
        if args[0] == 'list-panes':
            return ''.join(f'{p} {c} {d} {pid}\n' for p, c, d, pid in self.panes)
        if args[0] == 'display':
            pane, fmt = args[3], args[4]
            hit = [x for x in self.panes if x[0] == pane]
            if not hit:
                return None
            if fmt == '#{pane_in_mode}':
                return '0\n'
            return f'{hit[0][2]} {hit[0][1]}\n'
        return None

    def pid_alive(self, pid):
        return pid in self.alive

    def proc_table(self):
        return self.table


def _selftest_lease() -> None:
    """Drive pane_for_sid / panes / live_lease through a FakeProbe: (a) beats (b) beats (c);
    (c) refuses with two panes; None for an unknown sid or a stale newest jsonl."""
    global PROBE
    real = PROBE
    with tempfile.TemporaryDirectory() as td:
        conf = {'DESK_TARGET': 'faketest', 'PROJECT_DIR': td + '/proj',
                'PROJECTS_DIR': td + '/projects', 'STATE_DIR': td + '/state'}
        sdir = session_dir(conf)
        sdir.mkdir(parents=True)
        Path(conf['STATE_DIR']).mkdir()
        now = time.time()
        for sid, age in (('sid-A', 2 * 3600), ('sid-B', 3600), ('sid-C', 600)):
            f = sdir / f'{sid}.jsonl'
            f.write_text('{}\n')
            os.utime(f, (now - age, now - age))
        lp = lease_path(conf)

        def lease(sid, pid=4242, pane='%2'):
            lp.write_text(json.dumps({'pid': pid, 'pane': pane, 'target': 'faketest',
                                      'sid': sid, 'since': 'now'}))

        def pane_of(sid):
            r = pane_for_sid(conf, sid)
            return (r['pane'], r['via']) if r else None

        # S1: two panes; %1's descendant says --resume sid-A; a live lease claims sid-A on %2
        PROBE = FakeProbe([('%1', 'claude', 0, 100), ('%2', 'claude', 0, 200)], {100, 200, 4242},
                          {100: (1, ['claude']), 150: (100, ['node', 'cli.js', '--resume', 'sid-A']),
                           200: (1, ['claude', '--continue'])})
        lease('sid-A')
        assert pane_of('sid-A') == ('%2', 'lease'), pane_of('sid-A')          # (a) beats (b)
        assert live_lease(conf)['pane'] == '%2'
        assert [(x['pane'], x['sid']) for x in panes(conf)] == [('%1', 'sid-A'), ('%2', 'sid-A')]
        assert pane_of('sid-C') is None                                        # two panes: no (c)
        assert pane_of('nope') is None
        print('S1 lease over cmdline: ok')
        # lease pid dies -> renamed .stale, (b) takes over
        lease('sid-A', pid=9999)
        assert pane_of('sid-A') == ('%1', 'cmdline'), pane_of('sid-A')
        assert not lp.exists() and (lp.parent / 'desk.lease.stale').exists()
        assert 'ambiguous' in live_lease(conf)
        print('S1 stale lease -> cmdline: ok')

        # S2: one pane whose cmdline names sid-B; newest jsonl is sid-C
        PROBE = FakeProbe([('%1', 'node', 0, 100)], {100},
                          {100: (1, ['node', 'cli.js', '--session-id=sid-B'])})
        assert pane_of('sid-B') == ('%1', 'cmdline'), pane_of('sid-B')
        assert pane_of('sid-C') is None, 'pane is known to hold sid-B; (c) must not fire'   # (b) beats (c)
        assert panes(conf)[0]['sid'] == 'sid-B'
        print('S2 cmdline over newest-jsonl: ok')

        # S3: one --continue pane, command line silent: the newest fresh jsonl is its sid
        PROBE = FakeProbe([('%1', 'claude', 0, 100)], {100}, {100: (1, ['claude', '--continue'])})
        assert pane_of('sid-C') == ('%1', 'continue'), pane_of('sid-C')
        assert pane_of('sid-A') is None                                        # not the newest
        assert panes(conf)[0]['sid'] is None
        assert live_lease(conf) == {'pane': '%1', 'target': 'faketest', 'auto': True}
        f = sdir / 'sid-C.jsonl'
        os.utime(f, (now - 7 * 3600, now - 7 * 3600))
        assert pane_of('sid-C') is None, 'newest jsonl older than 6 h must not bind'
        os.utime(f, (now - 600, now - 600))
        print('S3 --continue rule and 6 h window: ok')

        # S4: two --continue panes: (c) refuses even though sid-C is newest
        PROBE = FakeProbe([('%1', 'claude', 0, 100), ('%2', 'claude', 0, 200)], {100, 200},
                          {100: (1, ['claude', '--continue']), 200: (1, ['claude', '--continue'])})
        assert pane_of('sid-C') is None
        assert [x['sid'] for x in panes(conf)] == [None, None]
        assert live_lease(conf) == {'ambiguous': ['%1', '%2'], 'target': 'faketest'}
        print('S4 two panes refuse (c): ok')

        # S5: no tmux session at all
        PROBE = FakeProbe([], set(), {})
        assert pane_for_sid(conf, 'sid-C') is None and panes(conf) == [] and live_lease(conf) is None
        assert _sid_in_argv(['claude', '--resume']) is None
        print('S5 no session: ok')
    PROBE = real
    print('OK')


_TRUST_SCREEN = """\
╭──────────────────────────────────────────────────────────────────────╮
│ Accessing workspace:                                                 │
│                                                                      │
│ ~/newproject                                                         │
│                                                                      │
│ Quick safety check: Is this a project you created or one you trust? │
│ (Like your own code, a well-known open source project, or work from │
│ your team). If not, take a moment to review what's in this folder    │
│ first.                                                               │
│                                                                      │
│ ❯ 1. No, exit                                                        │
│   2. Yes, I trust this folder                                        │
│                                                                      │
│ Enter to confirm · Esc to cancel                                     │
╰──────────────────────────────────────────────────────────────────────╯
"""
_PROMPT_SCREEN = """\
> what colour is the test lamp

● The test lamp is green.

╭──────────────────────────────────────────────────────────────────────╮
│ >                                                                    │
╰──────────────────────────────────────────────────────────────────────╯
  ? for shortcuts
"""
_CHAT_TRUST_SCREEN = """\
> do you trust the cache here or should I clear it first

● I would not trust it after the schema change; clearing it is safer.

╭──────────────────────────────────────────────────────────────────────╮
│ >                                                                    │
╰──────────────────────────────────────────────────────────────────────╯
"""


class FakeScreenProbe(FakeProbe):
    """FakeProbe whose panes show a fixed screen to capture-pane and record send-keys."""

    def __init__(self, screen):
        super().__init__([('%1', 'claude', 0, 100)], {100}, {100: (1, ['claude'])})
        self.screen = screen
        self.sent = []

    def tmux(self, *args, **kw):
        if args[0] == 'capture-pane':
            return self.screen
        if args[0] == 'send-keys':
            self.sent.append(args)
            return ''
        return super().tmux(*args, **kw)


def _selftest_trust() -> None:
    """A pane parked on the folder-trust dialog is never typed into by relay, type_raw or
    type_only; a normal prompt and a chat that mentions trust once are not blocked."""
    global PROBE
    real = PROBE
    lease = {'pane': '%1', 'target': 'newproject', 'auto': True}
    try:
        with tempfile.TemporaryDirectory() as td:
            conf = {'DESK_TARGET': 'newproject', 'PROJECT_DIR': td + '/proj',
                    'PROJECTS_DIR': td + '/projects', 'STATE_DIR': td + '/state'}
            # T1: the trust dialog blocks all three paths, and no key is ever sent
            PROBE = FakeScreenProbe(_TRUST_SCREEN)
            assert pane_blocked('%1'), 'trust dialog not detected'
            said, acts = [], []
            relay('hello desk', lease, conf, said.append, lambda k, d: acts.append(k))
            assert len(said) == 1 and 'folder-trust' in said[0] and 'newproject' in said[0], said
            assert type_raw('/clear', lease) is False
            assert type_only('hello desk', lease) is False
            assert PROBE.sent == [], f'send-keys reached a blocked pane: {PROBE.sent}'
            print(f'T1 trust dialog blocked, nothing typed: ok ({said[0]})')
            # T2: a normal Claude prompt is not blocked and still takes keys
            PROBE = FakeScreenProbe(_PROMPT_SCREEN)
            assert pane_blocked('%1') is None
            assert type_raw('/clear', lease) is True and len(PROBE.sent) == 3   # C-u, text, Enter
            assert 'C-u' in str(PROBE.sent[0]), PROBE.sent
            print('T2 normal prompt not blocked: ok')
            # T3: a chat that mentions trust is not the dialog
            PROBE = FakeScreenProbe(_CHAT_TRUST_SCREEN)
            assert pane_blocked('%1') is None
            assert type_only('carry on', lease) is True and len(PROBE.sent) == 2
            print('T3 chat mentioning trust not blocked: ok')
            # T4: a failed capture is not a block
            PROBE = FakeScreenProbe(None)
            assert pane_blocked('%1') is None
            print('T4 failed capture not blocked: ok')
    except AssertionError as e:
        print(f'TRUST-SELFTEST-FAIL: {e}')
        sys.exit(1)
    finally:
        PROBE = real
    print('TRUST-SELFTEST-PASS')


if __name__ == '__main__':
    if '--selftest-tail' in sys.argv:
        _selftest_tail()
    elif '--selftest-lease' in sys.argv:
        _selftest_lease()
    elif '--selftest-trust' in sys.argv:
        _selftest_trust()
    else:
        print(__doc__.strip().splitlines()[0])
        print('usage: desk.py --selftest-tail | --selftest-lease | --selftest-trust')
