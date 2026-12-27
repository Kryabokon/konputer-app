"""comms — the computer's voice endpoint.

Phone (installed PWA) -> tailscale serve (HTTPS, tailnet only) -> this, on loopback.
Audio in (16 kHz mono WAV) -> faster-whisper -> verb fast-path or `claude -p` in the
project directory -> sentences streamed back as SSE for the phone to speak.

stdlib only at import time; faster-whisper is imported lazily so --selfcheck and the
static file server work without the venv.
"""
import collections
import hashlib
import json
from datetime import datetime
import ipaddress
import os
import re
import shutil
import signal
import resource
import secrets
import subprocess
import sys
import tempfile
import urllib.request
import threading
import contextvars
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse, quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from speakable import plain, speakable, sentences, BlockSplit, blk_text, nodash  # noqa: E402
import fetch  # noqa: E402
import verbs  # noqa: E402
import notes  # noqa: E402
import intent  # noqa: E402
import prompts  # noqa: E402
import skills  # noqa: E402
import facts  # noqa: E402
import signin  # noqa: E402
import hooks  # noqa: E402
import safety  # noqa: E402
import replylint  # noqa: E402
import spell  # noqa: E402
import touch  # noqa: E402
import status  # noqa: E402
import cloud  # noqa: E402
import agentloop  # noqa: E402
import sessionlog  # noqa: E402
import lists  # noqa: E402
import widgets  # noqa: E402
import persona  # noqa: E402
import keep as keepstore  # noqa: E402
import paths  # noqa: E402
import addons  # noqa: E402
import engines  # noqa: E402
try:
    import sttstream  # noqa: E402  (needs numpy: the venv has it with faster-whisper)
except ImportError:
    sttstream = None

# ---- one-time pairing links -------------------------------------------------------------
# A pairing QR used to carry the token itself, so every QR that reached a screen, a chat log or
# a transcript was a leaked secret. Now it carries a NONCE: the server hands out the APK (or a
# redirect into the web app) exactly once per nonce, within PAIR_TTL seconds, and the token
# never appears in anything printed. Nonces live in memory only — a restart voids them, which
# is the right failure mode for a secret-bearing link.
PAIR_TTL = 1800                 # half an hour: a phone may have to install the app first
PAIR_MAX = 5
PAIR = {}                      # nonce -> {'kind': 'apk'|'web', 'exp': monotonic deadline}
PAIR_LOCK = threading.Lock()


def pair_issue(kind: str, now=time.monotonic) -> str:
    """Mint a single-use nonce for `kind`. Expired ones are swept; at most PAIR_MAX outstanding."""
    if kind not in ('apk', 'web'):
        raise ValueError('kind must be apk or web')
    with PAIR_LOCK:
        t = now()
        for n in [n for n, v in PAIR.items() if v['exp'] <= t]:
            del PAIR[n]
        if len(PAIR) >= PAIR_MAX:
            oldest = min(PAIR, key=lambda n: PAIR[n]['exp'])
            del PAIR[oldest]
        nonce = secrets.token_urlsafe(24)
        PAIR[nonce] = {'kind': kind, 'exp': t + PAIR_TTL}
        return nonce


def pair_consume(nonce: str, now=time.monotonic):
    """Return the kind for a live nonce and burn it; None if unknown, used, or expired."""
    with PAIR_LOCK:
        v = PAIR.pop(nonce, None)
        if not v or v['exp'] <= now():
            return None
        # An APK link lives two minutes past its first use, three fetches in all: the phone's
        # download manager fetches the file again after the browser's own request, and a link
        # burnt by the first left the download stuck or "already used" (session 18). A web link
        # carries the token itself and still burns at once.
        left = v.get('left', 3) - 1
        if v['kind'] == 'apk' and left > 0:
            PAIR[nonce] = dict(v, left=left, exp=min(v['exp'], now() + 120) if 'left' in v else now() + 120)
        return v['kind']
try:
    import desk  # noqa: E402  — the terminal-relay module; optional, may not exist yet
except ImportError:
    desk = None

HOME = paths.HOME
# COMMS_CONF overrides the conf path, so a second instance (or a test) can run off its own file.
CONF_PATH = paths.CONF
STATE_DIR = paths.STATE
MUSTER_DIR = paths.MUSTER
MUSTER_HISTORY = paths.MUSTER_HISTORY
MUSTER_PROFILES = MUSTER_DIR / 'profiles.json'
_profiles_lock = threading.Lock()
_profiles_running = False


# The past does not change, so a profile of a moment is computed once and kept. Scrubbing a
# playback back and forth over the same week would otherwise re-read every transcript on the
# machine for each mark it lands on. Marks are rounded to the quarter hour: finer than that is
# below the resolution of a five-hour half-life, and it turns a scrub into a handful of distinct
# questions instead of one per pixel.
_at_cache = {}
_AT_ROUND = 900
_AT_MAX = 64


def muster_profiles_at(mark):
    try:
        ts = float(mark)
    except (TypeError, ValueError):
        return None
    if ts <= 0 or ts > time.time() + 86400:
        return None
    key = int(ts // _AT_ROUND) * _AT_ROUND
    hit = _at_cache.get(key)
    if hit is not None:
        return hit
    try:
        out = subprocess.run([sys.executable, str(MUSTER_HISTORY), 'profiles', '--until', str(key)],
                             capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    body = out.stdout
    if len(_at_cache) >= _AT_MAX:
        _at_cache.clear()
    _at_cache[key] = body
    return body


def profiles_refresh(max_age=60):
    """Rebuild profiles.json in the background when it is older than max_age seconds.

    Ten minutes was right while the board read the fleet exactly once, at load: nothing ever asked
    again, so the age only decided how stale the *first* answer could be. The board now re-reads
    whenever something has happened, and a ten-minute floor made a new skill take ten minutes to
    appear on a screen that is meant to be showing the fleet as it is. A rebuild measures 2.2 s and
    only ever runs while a board is open and the fleet is being worked, so a minute is affordable:
    call it four per cent of one core during a working session, and nothing at all the rest of the
    time.

    The reader walks every transcript (~2 s today); nothing waits on it — a request gets
    whatever file exists and the next one gets the fresh copy.
    """
    global _profiles_running
    try:
        fresh = MUSTER_PROFILES.is_file() and (time.time() - MUSTER_PROFILES.stat().st_mtime) < max_age
    except OSError:
        fresh = False
    if fresh or not MUSTER_HISTORY.is_file():
        return
    with _profiles_lock:
        if _profiles_running:
            return
        _profiles_running = True

    def run():
        global _profiles_running
        try:
            subprocess.run([sys.executable, str(MUSTER_HISTORY), 'profiles', '--out', str(MUSTER_PROFILES)],
                           timeout=180, capture_output=True)
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            _profiles_running = False
    threading.Thread(target=run, daemon=True).start()
APP_DIR = paths.APP

# Static assets: a whitelisted DIRECTORY served by suffix, not a hand-kept list of six names.
# Anything the app ships (CSS, SVG icons, fonts) is servable the moment it lands in voice/app/.
STATIC_TYPES = {
    'html': 'text/html; charset=utf-8', 'js': 'text/javascript', 'css': 'text/css',
    'svg': 'image/svg+xml', 'json': 'application/json',
    'webmanifest': 'application/manifest+json', 'png': 'image/png',
    'woff2': 'font/woff2', 'ico': 'image/x-icon',
}
# html/js/css: the phone must pick up a fix on its next open — both of the WebView fixes that
# reached the device tonight did so without a reinstall, purely because the shell re-fetches.
# Icons and fonts can sit in the cache for a day.
NO_CACHE = {'html', 'js', 'css', 'webmanifest', 'json'}


def app_build() -> dict:
    """When the app's code and its style last changed. lab.json and the boards are data, not app."""
    def newest(*names):
        out = 0
        for n in names:
            try:
                out = max(out, (APP_DIR / n).stat().st_mtime_ns)
            except OSError:
                pass
        return str(out)
    return {'code': newest('index.html', 'app.js', 'mdview.js', 'speech.js', 'words.js', 'settings.js', 'reload.js', 'swap.js', 'tour.js', 'ui-map.json'),
            'style': newest('app.css')}


def stamp_build(f: Path, body: bytes, made: dict) -> bytes:
    """The page and app.js carry the build they were served from, so a saved old copy knows its age."""
    body = addons.stamp(f.name if f.parent == APP_DIR else '', body)
    if f == APP_DIR / 'index.html':
        tag = f'<meta name="build" content="{made["code"]}:{made["style"]}">'
        return body.replace(b'<meta charset="utf-8">', b'<meta charset="utf-8">' + tag.encode(), 1)
    if f == APP_DIR / 'app.js':
        return body + f'\nwindow.APP_BUILD = "{made["code"]}";\n'.encode()
    return body


_AWAY = {'at': 0.0, 'url': ''}


def addresses() -> dict:
    """What to type into a browser: at home (homedoor.py, '' when its door is shut) and away (Tailscale)."""
    import homedoor
    import socket
    home, ip = '', homedoor.lan_ip()
    try:
        with socket.create_connection((ip, homedoor.PORT), 0.5):
            home = f'https://{ip}:{homedoor.PORT}'
    except OSError:
        pass
    if time.time() - _AWAY['at'] > 600 or not _AWAY['url']:
        try:
            r = subprocess.run([str(paths.TOOLS / 'serve-origin.sh')],
                               capture_output=True, text=True, timeout=5)
            _AWAY.update(at=time.time(), url=r.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    return {'home': home, 'away': _AWAY['url']}


def app_version() -> str:
    """The app's own version, from its cache name: "v418"."""
    try:
        m = re.search(r"CACHE = 'comms-(v\d+)'", (APP_DIR / 'sw.js').read_text())
    except OSError:
        m = None
    return m.group(1) if m else 'v?'


def static_file(url_path):
    """Map a request path to (file, content-type) inside APP_DIR, or None.

    Refuses anything with a dotfile or '..' segment, then re-checks the RESOLVED path is still
    under APP_DIR — the resolve() follows symlinks, so a link out of the tree is caught too.
    """
    rel = unquote(url_path.split('?')[0]).lstrip('/') or 'index.html'
    parts = rel.split('/')
    if any(p in ('', '.', '..') or p.startswith('.') for p in parts):
        return None
    root = APP_DIR.resolve()
    f = (root / rel).resolve()
    if not f.is_relative_to(root) or not f.is_file():
        return None
    suf = f.suffix.lstrip('.').lower()
    if suf not in STATIC_TYPES or addons.hidden(rel):
        return None
    return f, STATIC_TYPES[suf]

DEFAULTS = {
    'COMMS_PORT': paths.PORT,
    'COMMS_HOST': '127.0.0.1',
    'COMMS_TRUST_PRIVATE': '0',
    'COMMS_TOKEN': '',
    'PROJECT_DIR': str(paths.HOME_PROJECT),
    'TMUX_CONF': str(paths.PROJECTS),
    'VOICE_CMD': '',                         # your own voice: text on stdin, a 16-bit mono WAV on stdout
    'STT_MODEL': 'base.en',
    'STT_LANG': 'en',                        # what Whisper listens for; auto = let it decide (needs a model without .en)
    'TURN_TIMEOUT': '90',
    'CLAUDE_BIN': str(paths.CLAUDE_BIN),
    'CLAUDE_MODEL': '',
    'PHONE_PERMISSIONS': 'bypassPermissions',   # the phone thread's --permission-mode, see phone_permissions()
    'LOCAL_URL': paths.LOCAL_URL,            # Ollama; asides go here first when it answers
    'LOCAL_MODEL': 'llama3.2:3b',
    'LOCAL_ASIDES': '1',                     # 0 = asides always go to the cloud
    'VOCAB_EXTRA': '',
    'KEEP_AUDIO': '0',
    'STATUSLINE_CMD': str(paths.STATUSLINE),
    'DESK_TARGET': 'konputer',
    **addons.DEFAULTS,                       # ADDON_TV, PERSONA_ENGINE: 0 = that part is off
}

_NO_FORMAT = ('plain prose: no markdown except **bold** on a label or the one key word, no code, no tables, no file paths unless explicitly '
              'asked (say "the state file", not context/state.md). Lead with the answer; for a complex subject add why, then offer the details, and explain a new term where it first appears. One '
              'exception: two or more items, steps or choices go in a markdown list, one per '
              'line, each line starting with "- " or "1. " — the phone draws it as a real list. '
              'At most five items; for more, name the groups with their counts and ask which one; number steps; end on the next action when one is open.')
SPOKEN_RULES_BY = {
    'one': ('Your answer will be READ ALOUD by a phone. Answer in ONE short spoken sentence '
            'of ' + _NO_FORMAT),
    'brief': ('Your answer will be READ ALOUD by a phone. Answer in at most three short spoken '
              'sentences of ' + _NO_FORMAT),
    'full': ('Your answer will be READ ALOUD by a phone. Answer in spoken ' + _NO_FORMAT +
             ' Up to two short paragraphs; say everything that matters, nothing that '
             'decorates.'),
}
SPOKEN_RULES = SPOKEN_RULES_BY['brief']
MAX_CHARS_BY = {'one': 200, 'brief': 600, 'full': 1500}
DEFAULT_VERBOSITY = 'brief'
SIDE_RULES = ('This is a side question asked while another task may be running; answer from '
              'knowledge or a read-only look; do not modify files.')


def spoken_rules(verbosity: str) -> str:
    return SPOKEN_RULES_BY.get(verbosity, SPOKEN_RULES_BY[DEFAULT_VERBOSITY])


# ---- personality dials: 0-100 knobs, set in the sheet or by voice, that reach every prompt
PERSONA_FILE = STATE_DIR / 'persona.json'
PERSONA_KEYS = ('humor', 'directness', 'warmth', 'initiative', 'persistence',      # personality
                'detail', 'casual')                                                # style. Both are tone: these reach the prompts
DIAL_KEYS = PERSONA_KEYS + ('updates', 'clean')                                # + function: code reads their number
DIAL_LABELS = {'clean': 'Transcript'}                    # a dial shown under another name than its key
PERSONA_DEFAULTS = {'humor': 30, 'directness': 70, 'warmth': 50, 'initiative': 50, 'persistence': 50, 'detail': 40, 'casual': 40,
                    'updates': 50, 'clean': 100}
# per dial, what low (<34), medium and high (>=67) mean to a model. No parentheses: the desk
# path appends this as a "(...)" tail that _PHONE_TAIL strips back off the screen.
_PERSONA_GUIDE = {
    'humor': ('no jokes or wordplay at all, keep it straight',
              'an occasional light touch is fine, but never at the cost of the answer',
              'slip in a light, dry joke or wry aside now and then, after the answer, never instead of it'),
    'directness': ('be diplomatic: soften disagreement and offer options rather than verdicts',
                   'give a clear view but frame it gently',
                   'lead with the answer, no preamble, no hedging, and say plainly when something is wrong or a bad idea'),
    'detail': ('as short as it can be, one sentence under twenty words, plus a list of a few words per item only if needed; no background, no caveats',
               'the answer plus the one reason or detail that matters most',
               'a fuller explanation: the answer, why, and the key caveat, using the whole length allowed'),
    'warmth': ('neutral and brisk: no pleasantries, no encouragement, just the facts',
               'polite and even',
               'friendly and warm: sound glad to help and acknowledge how things are going for the user'),
    'initiative': ('answer what was asked and stop',
                   'after the answer, one idea of your own when it is clearly useful, offered, not started',
                   'after the answer, say what you would do next and why, offered, not started'),
    'persistence': ('say your view once, then do it their way',
                    'hold your view for one more round, then do it their way',
                    'argue up to three rounds with a new reason each time, then do it their way'),
    'casual': ('speak properly: full sentences, no contractions, no slang',
               'talk the way people talk, with contractions and everyday words',
               'loose and easy: slang and half sentences are fine'),
}


def _clamp_pct(v) -> int:
    return max(0, min(100, int(round(float(v)))))


def _dial_from(src: dict, k: str) -> int:
    """One saved dial; raises when it is not there. Casual took the place of Swearing: an old value of 34 or more carries
    over, a low one meant "no swearing", which is its own switch now, so Casual starts at its default."""
    if k == 'casual' and k not in src:
        old = _clamp_pct(src['swearing'])
        return old if old >= 34 else PERSONA_DEFAULTS[k]
    return _clamp_pct(src[k])


# The dials are per project (the human, session 17). persona.json keeps the old top-level dials
# as the starting point for a project that has never moved one, and each project's own under
# "projects": {name: {dial: value}}. A project's set is whole once it is first saved.
def _persona_raw() -> dict:
    try:
        got = json.loads(PERSONA_FILE.read_text())
    except (OSError, ValueError):
        got = {}
    return got if isinstance(got, dict) else {}


def _persona_project() -> str:
    try:
        return project_name()
    except Exception:
        return ''


def get_persona() -> dict:
    """This project's dials, always all present and ints; a missing or broken file means defaults."""
    out = dict(PERSONA_DEFAULTS)
    raw = _persona_raw()
    mine = (raw.get('projects') or {}).get(_persona_project()) if isinstance(raw.get('projects'), dict) else None
    for src in (raw, mine if isinstance(mine, dict) else {}):
        for k in DIAL_KEYS:
            try:
                out[k] = _dial_from(src, k)
            except (KeyError, TypeError, ValueError, OverflowError):
                pass
    return out


_PERSONA_LOCK = threading.Lock()


def _persona_put(part: str, value):
    """Write one project's entry under `part` of persona.json. Call it with _PERSONA_LOCK held."""
    raw = _persona_raw()
    mine = raw.get(part) if isinstance(raw.get(part), dict) else {}
    raw[part] = {**mine, _persona_project(): value}
    PERSONA_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PERSONA_FILE.with_suffix('.tmp')
    tmp.write_text(json.dumps(raw))
    tmp.replace(PERSONA_FILE)


def set_persona(d: dict) -> dict:
    """Merge the given dials into this project's (unknown keys ignored, each clamped 0..100) and save."""
    with _PERSONA_LOCK:
        cur = get_persona()
        for k, v in (d or {}).items():
            if k in DIAL_KEYS:
                try:
                    cur[k] = _clamp_pct(v)
                except (TypeError, ValueError, OverflowError):
                    pass
        _persona_put('projects', cur)
    return cur


def no_swearing() -> bool:
    """The hard off, whatever Casual shows. On in every project until the human says "swearing is fine" there."""
    ok = _persona_raw().get('swearing_ok')
    return not (isinstance(ok, dict) and ok.get(_persona_project()) is True)


def set_no_swearing(on: bool):
    with _PERSONA_LOCK:
        _persona_put('swearing_ok', not on)


def persona_text(p: dict = None) -> str:
    """The dials as plain guidance for a model: each named with its value and what it means."""
    p = p or get_persona()
    parts = []
    for k in PERSONA_KEYS:
        v = p.get(k, PERSONA_DEFAULTS[k])
        lo, mid, hi = _PERSONA_GUIDE[k]
        parts.append(f'{k.capitalize()} {v}%: ' + (lo if v < 34 else hi if v >= 67 else mid))
    return ('Personality dials the user has set, follow them in tone and length within the rules '
            'above. They flavour every reply on their own, never wait to be asked: ' + '; '.join(parts) + '. '
            + (persona.NO_SWEARING if no_swearing() else _SWEAR_LINE if p.get('casual', 0) >= 67 else '')).rstrip()


_SWEAR_LINE = 'A mild swear word is fine when it fits, never at the user, and never a slur.'
PERSONA_MEMORY = STATE_DIR / 'persona-memory.md'          # how the human likes it, theirs and private
PERSONA_LEANS = STATE_DIR / 'persona-lean'                # what was learned in one project, a file each (persona-dream.py)


def _persona_values() -> dict:
    p = get_persona()
    return {k: p[k] for k in PERSONA_KEYS}


def _persona_full() -> str:
    return persona.page(_persona_values(), no_swearing(), PERSONA_MEMORY, persona.lean_file(PERSONA_LEANS, _persona_project()))


def persona_page() -> str:
    """For Claude: the character page and every dial with examples (session 34). The old lines when a file is bad.
    The local model and the cloud ones keep persona_text: short, and not tested on them yet."""
    return _persona_full() or persona_text()


def persona_desk() -> str:
    """The desk's tail is typed into a terminal, so it carries the rules and names a file for the rest. The file's
    stamp is in the tail: an edited character is a new tail, and that is sent once more."""
    short, full = persona.rules(_persona_values(), no_swearing()), _persona_full()
    if not short or not full:
        return persona_text()
    f = PERSONA_FILE.parent / 'persona' / (re.sub(r'[^\w.-]', '_', _persona_project() or 'home') + '.md')
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix('.tmp'); tmp.write_text(full); tmp.replace(f)
    except OSError:
        return persona_text()
    return (f'Personality dials the user has set. You are konputer: read {f} now, once, before you answer. It says who you are and how '
            f'each dial sounds, version {hashlib.sha1(full.encode()).hexdigest()[:8]}. In short, within the rules above: {short}')


def local_style(p: dict = None) -> str:
    """What the small model obeys only when it sits beside the message, not in its system
    prompt (tried on qwen3 4b: system alone never swore at 100, beside the message it did)."""
    if (p or get_persona())['casual'] < 67 or no_swearing():
        return ''
    how = 'loose and easy, and a mild swear word is fine when it fits'
    return ('\n\n(If this asks you to do something, or you do not know, reply with only the word PASS. '
            f'Otherwise, style, always: {how}.)')


def persona_summary(p: dict = None) -> str:
    """'Humor: 75%, Directness: 70%, ...' — the phone draws each clause as a bar."""
    p = p or get_persona()
    return ', '.join(f'{DIAL_LABELS.get(k, k.capitalize())}: {p[k]}%' for k in DIAL_KEYS) + '.'


def persona_tail(text: str = '') -> str:
    """The dials as a '(...)' tail for a desk turn, which has no system prompt of ours.
    _PHONE_TAIL strips it off the screen. No app map: the server marks the reply (server_marks)."""
    if router_mode() == 'relay':            # relay: the dials are the local shell's, not Claude's
        return ''
    return '\n\n(' + persona_desk().replace('within the rules above', 'within the spoken rules') + ')'


# ---- the desk tail, once per session (session 16) ------------------------------------------
# Dials, app map and spoken rules are ~5k chars that used to ride on every desk turn, filling the
# tmux pane and the tokens. Now the full set goes with the first phone turn of each Claude session
# (a new project, a /clear anywhere: the sid changes) and again only when any of it changes; every
# other turn carries one short line. The full set is also on disk, so after a compact Claude can
# reread it. Each project has its own session, so switching projects needs nothing extra.
PHONE_RULES_FILE = STATE_DIR / 'phone-rules.md'
DESK_SENT_FILE = STATE_DIR / 'desk-sent.json'


def desk_full_tail(verbosity: str = 'brief') -> str:
    return persona_tail('') + (desk.phone_tag(verbosity) if desk is not None else '')


def desk_short_tail() -> str:
    return (f'  (spoken from the phone; the dials and spoken rules sent at the start of this session '
            f'still hold, reread {PHONE_RULES_FILE} if they are gone from your context)')


def desk_tail(sid: str, verbosity: str = 'brief') -> tuple:
    """(tail, key, digest): the full set when this session has not had this exact set, else the
    short line. Call desk_sent(key, digest) once the turn was typed."""
    full = desk_full_tail(verbosity)
    digest = hashlib.sha1(full.encode()).hexdigest()[:16]
    try:
        PHONE_RULES_FILE.write_text('# Phone turn rules (written by comms.py; current dials and spoken rules)\n\n'
                                    + full.strip().strip('()') + '\n')
    except OSError:
        pass
    key = f"{CONF['PROJECT_DIR']}|{sid or ''}"
    if sid and _desk_sent_read().get(key) == digest:
        return desk_short_tail(), key, digest
    return full, key, digest


# ---- the director and the meter (voice/persona/engine, through persona.py) --------------------
# Before a turn goes to Claude the engine may add one or two short directions, after it the reply is counted. It rides in
# the tail the screen strips and is never part of the words that are logged. Whatever goes wrong there, the turn goes on.
_SERVER_WORDS = re.compile(r"^(?:That turn failed\.|I lost the voice thread|That session would not resume|Claude is busy, so )"
                           r'|(?:Still working\. Ask again in a moment for the result|Cancelled)\.$')


def persona_before(said: str):
    """What the director says about this turn, or None: switched off, relay mode (no dials there), or an error."""
    if not addons.on('persona', CONF) or router_mode() == 'relay':
        return None
    try:
        earlier, SAID['all'] = SAID['all'], (SAID['all'] + [said])[-4:]
        out = persona.direct(STATE_DIR, project_name(), _persona_values(), said, earlier, datetime.now(), no_swearing())
        if out['problems']:
            log_turn('persona-engine', '; '.join(out['problems']), 0.0)
        return out
    except Exception as e:
        log_turn('persona-engine', f'{type(e).__name__}: {e}', 0.0)
        return None


def persona_after(before, reply: str):
    """Count the reply in the background. The server's own words, such as "Cancelled.", are not a reply."""
    if before is None or not reply or _SERVER_WORDS.search(reply):
        return
    name = project_name()
    def run():
        try:
            bad = persona.measured(STATE_DIR, name, before, reply, datetime.now())['problems']
        except Exception as e:
            bad = [f'{type(e).__name__}: {e}']
        if bad:
            log_turn('persona-engine', '; '.join(bad), 0.0)
    CtxThread(target=run, daemon=True).start()


def with_direction(tail: str, before) -> str:
    """The hidden tail with the directions in it, inside its last bracket so the screen strips both."""
    said = ' '.join((before or {}).get('directions', []))
    if not said:
        return tail
    if tail.endswith(')'):
        return f"{tail[:-1].rstrip(' .')}. For this reply only: {said})"
    return f'{tail}  (spoken from the phone. For this reply only: {said})'


def _desk_sent_read() -> dict:
    try:
        return json.loads(DESK_SENT_FILE.read_text())
    except (OSError, ValueError):
        return {}


def desk_sent(key: str, digest: str) -> None:
    if not key.split('|', 1)[1]:
        return
    d = _desk_sent_read()
    d.pop(key, None)
    if digest:
        d[key] = digest
    d = dict(list(d.items())[-40:])       # the newest sessions only
    try:
        tmp = DESK_SENT_FILE.with_suffix('.tmp'); tmp.write_text(json.dumps(d)); tmp.replace(DESK_SENT_FILE)
    except OSError:
        pass


# ---- the server marks a reply (session 22) -------------------------------------------------
# No model is told about [[show:…]] or [[file:…]] any more (the app map was ~4k chars on every
# cloud and phone-thread turn). Each sentence on its way to the phone is read here: a control
# named as "the <name>" where the name says it is a control (dial, button, gear...) is lit in
# place, a project file the download route would serve gets a download button, a sentence that
# calls a stopping point lights the shut down button. At most MARKS_MAX per reply, no repeats.
UI_MAP_FILE = APP_DIR / 'ui-map.json'
MARKS_MAX = 3
_UI_WORD = re.compile(r'\b(?:button|dial|switch|icon|panel|gear|cog|bar|sheet|menu|slider|key|keys|keyboard|'
                      r'paperclip|meters|box|chip|picker|mic|microphone|speaker|rocker)\b')
_STOP_SAY = re.compile(r"\b(?:(?:good|natural|sensible|nice) (?:place|point|spot|moment) to (?:stop|pause|wrap|"
                       r"call it)|stopping point|call it a (?:day|night|session)|ready to (?:shut down|wrap up))\b", re.I)
_PATH_SAY = re.compile(r'(?<![\w/.~-])((?:[\w.-]+/)*[\w-][\w.-]*\.[A-Za-z0-9]{1,6})(?::\d+(?:-\d+)?)?(?![\w/])')
_MARK_SKIP = re.compile(r'\[\[(?:show:|file:|mod:|pick\]\]|box\]\]|px\]\]|edge\]\])')
_MARK_NAMES = {'mtime': None, 're': None, 'ids': {}}


def _mark_names():
    """One regex over every 'the <control name>' phrase in ui-map.json, longest first."""
    els = ui_elements()
    try:
        mt = UI_MAP_FILE.stat().st_mtime
    except OSError:
        return None, {}
    if _MARK_NAMES['mtime'] != mt:
        ids = {}
        for e in els:
            if str(e.get('id', '')).startswith('dyn:'):
                continue
            for n in [e.get('name')] + list(e.get('aliases') or []):
                w = ' '.join(re.sub(r'\(.*?\)', ' ', str(n or '')).lower().split())
                if w and _UI_WORD.search(w) and w not in ids:   # first control in the map owns a phrase
                    ids[w] = e['id']
        alt = '|'.join(re.escape(w) for w in sorted(ids, key=len, reverse=True))
        _MARK_NAMES.update(mtime=mt, ids=ids, re=re.compile(rf'\bthe ({alt})\b', re.I) if alt else None)
    return _MARK_NAMES['re'], _MARK_NAMES['ids']


def server_marks(text: str, lit: set, project_dir: str = None) -> str:
    """One sentence with the server's own [[show:]] and [[file:]] markers added. lit = the ids
    (and file: entries) already marked in this reply; it is updated."""
    if not text or _MARK_SKIP.search(text) or len(lit) >= MARKS_MAX:
        return text
    name_re, ids = _mark_names()
    out, last = [], 0
    if name_re:
        for m in name_re.finditer(text):
            ident = ids.get(m.group(1).lower())
            if not ident or ident in lit or len(lit) >= MARKS_MAX:
                continue
            lit.add(ident)
            out += [text[last:m.end()], f' [[show:{ident}]]']
            last = m.end()
    text = ''.join(out) + text[last:]
    if _STOP_SAY.search(text) and 'wrapBtn' not in lit and len(lit) < MARKS_MAX:
        lit.add('wrapBtn')
        text += ' [[show:wrapBtn]]'
    root = project_dir or CONF.get('PROJECT_DIR')
    for m in _PATH_SAY.finditer(re.sub(r'\[\[[^\]]*\]\]', ' ', text)):
        rel = m.group(1).lstrip('./')
        key = 'file:' + rel
        if key in lit or len(lit) >= MARKS_MAX or not root:
            continue
        try:
            ok = notes.download_path(root, rel)
        except Exception:
            ok = None
        if ok:
            lit.add(key)
            text += f' [[file:{rel}]]'
    return text


# ---- "where is X / show me around", answered with no model at all ---------------------------
# The app map already knows every control's name, aliases and place, so a where-question is a
# lookup: the reply names the place and carries [[show:id]], the phone lights the control and
# hangs a live copy under the reply. Zero tokens, no wait. Anything it cannot place with
# confidence returns None and the turn goes on to the models as before.
_UI_ELS = {'mtime': None, 'els': []}
_WHERE_ASK = re.compile(
    r"^(?:(?:computer|konputer)[,\s]+)?(?:please\s+)?(?:(?:can|could) you\s+)?"
    r"(?:where(?:'s| is| are| do i find| can i find)|show me|highlight|point (?:to|at|out)|"
    r"find|how do i (?:open|find|change|adjust|set|use|turn (?:on|off))|take me to)\s+(.+?)[\s?.!]*$", re.I)
_DOES_ASK = re.compile(r"^(?:(?:computer|konputer)[,\s]+)?what (?:does|do) (.+?) do[\s?.!]*$", re.I)
_TOUR_ASK = re.compile(r"^(?:(?:computer|konputer)[,\s]+)?(?:please\s+)?(?:(?:can|could) you\s+)?(?:show me around|"
                       r"give me a tour|(?:a\s+)?tour(?: of the app)?|walk me through (?:the )?(?:app|screen|ui)|"
                       r"what(?:'s| is) (?:on )?(?:the |this )?screen)[\s?.!]*$", re.I)
# "first time": the rehearsal of the first opening, which the phone runs itself (app/tour.js). There is no tutorial (decision 127)
_FIRST_TIME = re.compile(r"^(?:(?:computer|konputer)[,\s]+)?(?:please\s+)?(?:(?:start|show|run|open|play|give me)\s+)?(?:(?:the|a|me the)\s+)?"
                       r"(?:first (?:run|opening|time)|first app opening)(?:\s+please)?[\s.!?]*$", re.I)
_TOUR_IDS = ('projBtn', 'muteBtn', 'gear', 'statusline', 'log', 'clip', 'wrapBtn', 'text', 'send', 'talk')
_UI_STOP = {'the', 'a', 'an', 'my', 'this', 'that', 'button', 'icon', 'thing', 'option', 'setting', 'control',
            'one', 'please', 'it', 'to', 'of', 'for', 'in', 'on', 'app'}


def ui_elements() -> list:
    try:
        mt = UI_MAP_FILE.stat().st_mtime
    except OSError:
        return []
    if _UI_ELS['mtime'] != mt:
        try:
            els = json.loads(UI_MAP_FILE.read_text()).get('elements') or []
        except (OSError, ValueError, AttributeError):
            els = []
        _UI_ELS.update(mtime=mt, els=[e for e in els if isinstance(e, dict) and e.get('id')])
    return _UI_ELS['els']


def _ui_words(t: str) -> list:
    return [w for w in re.findall(r"[a-z0-9]+", (t or '').lower()) if w not in _UI_STOP]


def ui_find(phrase: str):
    """The app-map entry the phrase names, or None when nothing (or too much) matches."""
    want = ' '.join(_ui_words(phrase))
    if not want:
        return None
    best, best_score, tie = None, 0, False
    for e in ui_elements():
        for n in [e.get('name')] + list(e.get('aliases') or []) + [e.get('id')]:
            w = ' '.join(_ui_words(re.sub(r'\(.*?\)', ' ', str(n or ''))))
            if not w:
                continue
            if w == want:
                score = 100
            elif re.search(r'\b' + re.escape(w) + r'\b', want):
                score = 60 + len(w)              # the phrase contains the whole name
            elif re.search(r'\b' + re.escape(want) + r'\b', w):
                score = 40 + len(want)           # the phrase is part of the name
            else:
                continue
            if score > best_score:
                best, best_score, tie = e, score, False
            elif score == best_score and best is not e:
                tie = True
    if not best or (tie and best_score < 100):
        return None
    return best


def _where_words(where: str) -> str:
    """'settings → Personality' -> 'in settings, under Personality'; plain places pass through."""
    w = str(where or '').replace('—', ',').strip()
    if '→' in w:
        a, b = [x.strip() for x in w.split('→', 1)]
        return f'in {a}, under {b}'
    return w


def _spoken_name(e: dict) -> str:
    return re.sub(r'\s*\(.*?\)', '', str(e.get('name') or e.get('id'))).strip().lower()


_DIALS_ASK = re.compile(r"\b(?:show|see|give|open|bring up|adjust|change|move|tweak)\b[^.?!]{0,30}?\b(?:dials|sliders)\b"
                        r"|\b(?:dials|sliders)\b[^.?!]{0,30}\b(?:interactive|adjust(?:able)?)\b", re.I)


_ANIM_ASK = re.compile(r"\b(?:show|test|play|open|run|try|bring\s+(?:\w+\s+)?up|pull\s+(?:\w+\s+)?up)\b[^.?!]{0,30}?\banimations?\b|\banimations?\s+(?:test|lab|demo)\b", re.I)


def anim_verb(text: str):
    """"Test the animations": a window that plays each one by itself, nothing real behind it."""
    return bool(len((text or '').split()) <= 16 and _ANIM_ASK.search(text or ''))


# "set a timer for one minute", "start a 30 second timer", "timer for two minutes"
_TIMER_ASK = re.compile(r'(?:^|\b(?:set|send|sent|said|sit|start|put|make|create|add|give me)\b.{0,20}?)\btimer\b|\btimer for\b|^(?:please )?(?:set|start)\b.{0,30}\btimer\b')
_TIMER_LEN = re.compile(r'\b(half an?|\d{1,3}|an?)[ -]+(second|minute|hour)s?\b')


def timer_verb(text: str):
    """A timer by voice -> the reply; the app counts down any "wait N seconds/minutes" and rings.
    No length said -> asks for one. A sentence that only talks about timers is not taken."""
    low = re.sub(r'\s+', ' ', re.sub(r'[,.!?]+', ' ', (text or '').lower())).strip()
    if 'timer' not in low or len(low.split()) > 14 or not _TIMER_ASK.search(low):
        return None
    said = re.sub(rf'\b({"|".join(_NUM_ONES)})\b(?=[ -]+(?:second|minute|hour))',
                  lambda m: str(_NUM_ONES[m.group(1)]), _words_to_number(low))
    found = _TIMER_LEN.findall(said)
    if not found:
        asked = re.match(r'^(?:(?:can|could) you )?(?:please )?(?:set|start)\b', low)
        return 'How long? Say, set a timer for five minutes.' if asked else None
    unit = {'second': 1, 'minute': 60, 'hour': 3600}
    secs = int(sum((0.5 if n.startswith('half') else 1 if n in ('a', 'an') else int(n)) * unit[u] for n, u in found))
    if not 0 < secs <= 999 * 60:
        return 'I can time up to 999 minutes.'
    n, u = (secs // 60, 'minute') if secs % 60 == 0 else (secs, 'second')
    if n > 999:
        return 'Say that one in whole minutes.'
    return f'Timer on: wait {n} {u}{"s" if n != 1 else ""}.'


def dials_verb(text: str):
    """"Show me the dials": every dial, working, right under the reply — no model, no menu."""
    if len((text or '').split()) > 20 or not _DIALS_ASK.search(text or ''):
        return None
    ids = ('pHumor', 'pDirectness', 'pWarmth', 'pInitiative', 'pPersistence', 'pDetail', 'pCasual', 'pUpdates', 'pClean')
    return 'Here are the dials; slide them right here. ' + ''.join(f'[[show:{i}]]' for i in ids)


def guide_verb(text: str):
    """A where/show/tour question -> the spoken reply with [[show:id]] markers; else None."""
    t = re.sub(r'\s+', ' ', (text or '').strip())
    if not t or len(t.split()) > 14:
        return None
    if _TOUR_ASK.match(t):
        by = {e['id']: e for e in ui_elements()}
        parts = []
        for i in _TOUR_IDS:
            e = by.get(i)
            if e:
                parts.append(f"the {_spoken_name(e)} [[show:{i}]], {_where_words(e.get('where'))}")
        if not parts:
            return None
        return 'Here is the screen: ' + '; '.join(parts) + '. Ask where anything else is and I will point.'
    m = _WHERE_ASK.match(t) or _DOES_ASK.match(t)
    if not m:
        return None
    e = ui_find(m.group(1))
    if not e:
        return None
    name, where = _spoken_name(e), _where_words(e.get('where'))
    what = re.split(r'(?<=[.!?])\s', str(e.get('what') or '').strip())[0]
    return (f"The {name} [[show:{e['id']}]] is {where}." + (f' {what}' if what else '')).strip()


_DIAL = r'(humou?r|directness|detail|details|warmth|initiative|persistence|casual|updates?|progress|transcript|clean(?:\s*up)?|cleanup)'
_PCT = r'(\d{1,3})(?:\s*%|\s+percent|\s+per\s+cent)?'
_PV_SET = re.compile(r'^(?:please\s+)?(?:(?:set|make|turn|put)\s+)?(?:the\s+|my\s+)?' + _DIAL +
                     r'(?:\s+(?:dial|level|setting))?(?:\s+(?:to|at)|\s*:)?\s+' + _PCT + r'(?:\s+please)?$')
_PV_STEP = re.compile(r'^(?:(?:a\s+)?(?:little|bit|lot)\s+)?(more|less)\s+' + _DIAL + r'(?:\s+please)?$')
_PV_EDGE = re.compile(r'^(max|maximum|full|min|minimum|zero|no)\s+' + _DIAL + r'(?:\s+please)?$')
_PV_RESET = re.compile(r'^reset\s+(?:the\s+|my\s+)?(?:personality|persona|dials)(?:\s+(?:dials|settings))?$')
_PV_SHOW = re.compile(r'^(?:(?:show|read|list|what\s+are|what\s+is|what\'s)\s+(?:me\s+)?)?(?:my\s+|the\s+)?'
                      r'(?:personality|persona|dials|personality\s+(?:dials|settings)|persona\s+settings)$'
                      r'|^(?:show|read|list|what\s+are)\s+(?:me\s+)?my\s+settings$|^my\s+settings$')


def _dial_key(word: str) -> str:
    w = word.lower()
    return ('humor' if w.startswith('hum') else 'detail' if w.startswith('detail')
            else 'updates' if w.startswith('update') or w.startswith('progress')
            else 'clean' if w.startswith(('clean', 'transcript')) else w)


_NUM_ONES = {'zero': 0, 'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7,
             'eight': 8, 'nine': 9, 'ten': 10, 'eleven': 11, 'twelve': 12, 'thirteen': 13, 'fourteen': 14,
             'fifteen': 15, 'sixteen': 16, 'seventeen': 17, 'eighteen': 18, 'nineteen': 19}
_NUM_TENS = {'twenty': 20, 'thirty': 30, 'forty': 40, 'fifty': 50, 'sixty': 60, 'seventy': 70,
             'eighty': 80, 'ninety': 90}


def _words_to_number(t: str) -> str:
    """'set humor to ninety five percent' -> 'set humor to 95 percent'; 'a hundred' -> 100."""
    t = re.sub(r'\b(?:a|one) hundred\b', '100', t)
    tens = '|'.join(_NUM_TENS); ones = '|'.join(_NUM_ONES)
    t = re.sub(rf'\b({tens})[ -]({ones})\b',
               lambda m: str(_NUM_TENS[m.group(1)] + _NUM_ONES[m.group(2)]) if _NUM_ONES[m.group(2)] < 10 else m.group(0), t)
    t = re.sub(rf'\b({tens})\b', lambda m: str(_NUM_TENS[m.group(1)]), t)
    t = re.sub(rf'\b({ones})\b(?= ?(?:percent|per cent|%))', lambda m: str(_NUM_ONES[m.group(1)]), t)
    return t


# Swearing was a dial; now it is a switch, off until the human says otherwise, and Casual sets the rest.
_SW = r'(?:swearing|swear(?:\s+words?)?|cursing|cussing|profanity)'
_NO_SW = re.compile(rf"^(?:please\s+)?(?:(?:no(?:\s+more)?|less|stop|zero|min|minimum)\s+(?:the\s+)?{_SW}|(?:don't|do\s+not|never)\s+(?:swear|curse))"
                    r'(?:\s+(?:please|here|again))*$')
_SW_FINE = re.compile(rf'^{_SW}\s+is\s+(?:fine|ok|okay|allowed)(?:\s+(?:here|again|now|with\s+me))*$')
_SW_OLD = re.compile(rf'^(?:please\s+)?(?:(?:set|make|turn|put)\s+)?(?:the\s+|my\s+)?{_SW}(?:\s+(?:dial|level|setting))?(?:\s+(?:to|at))?\s+{_PCT}$'
                     rf'|^(?:more|max|maximum|full)\s+{_SW}$')


def swear_verb(low: str):
    """"no swearing", "swearing is fine", and the old dial's words -> the reply; else None. low: as persona_verb cleans it."""
    old = _SW_OLD.match(low)
    if _NO_SW.match(low) or (old and old.group(1) and int(old.group(1)) < 34):
        set_no_swearing(True)
        return 'No swearing here, whatever Casual shows.'
    if _SW_FINE.match(low):
        set_no_swearing(False)
        casual = get_persona()['casual']
        return 'Swearing is fine here.' + ('' if casual >= 67 else f' It starts at Casual 67, and yours is at {casual}.')
    if old:
        return 'Casual took the place of the Swearing dial. Say casual 80.' + (
            ' Swearing stays off until you say swearing is fine.' if no_swearing() else '')
    return None


def persona_verb(text: str):
    """A voice command about the dials -> the spoken reply (after applying it); else None.
    Whole-utterance matches only, so a sentence that merely mentions a number is never taken."""
    low = re.sub(r'\s+', ' ', re.sub(r'[.,!?]+', ' ', (text or '').lower())).strip()
    if not low or len(low) > 60:
        return None
    low = _words_to_number(low).replace('\u2019', "'")           # speech-to-text writes "ninety percent", not "90%"
    sw = swear_verb(low)
    if sw:
        return sw
    head = ''
    m = _PV_SET.match(low)
    if m:
        k = _dial_key(m.group(1))
        p = set_persona({k: int(m.group(2))})
        head = f'{DIAL_LABELS.get(k, k.capitalize())} set to {p[k]} percent. '
    elif (m := _PV_STEP.match(low)):
        k = _dial_key(m.group(2))
        p = set_persona({k: get_persona()[k] + (20 if m.group(1) == 'more' else -20)})
        head = f'{DIAL_LABELS.get(k, k.capitalize())} is now {p[k]} percent. '
    elif (m := _PV_EDGE.match(low)):
        k = _dial_key(m.group(2))
        p = set_persona({k: 100 if m.group(1) in ('max', 'maximum', 'full') else 0})
        head = f'{DIAL_LABELS.get(k, k.capitalize())} set to {p[k]} percent. '
    elif _PV_RESET.match(low):
        p = set_persona(dict(PERSONA_DEFAULTS))
        set_no_swearing(True)                  # that is the default too
        head = 'Personality reset. '
    elif _PV_SHOW.match(low):
        p = get_persona()
    else:
        return None
    return head + persona_summary(p)


def detail_length() -> str:
    """How long an answer may be, from the Detail dial (v496: Length was a setting of its own). A TV still sends its own."""
    v = get_persona().get('detail', PERSONA_DEFAULTS['detail'])
    return 'one' if v < 34 else 'full' if v >= 67 else 'brief'


def parse_opts(header: str, body=None, length: str = DEFAULT_VERBOSITY) -> dict:
    """Per-turn options: the X-Voice-Opts header (JSON), else fields of a JSON body.

    Always returns a dict with a valid 'verbosity'; unknown keys from the header ride along
    so the phone sees exactly what the server understood echoed in the transcript event.
    """
    opts = {}
    if header:
        try:
            got = json.loads(header)
            if isinstance(got, dict):
                opts.update(got)
        except ValueError:
            pass
    if 'verbosity' not in opts and isinstance(body, dict) and body.get('verbosity'):
        opts['verbosity'] = body['verbosity']
    v = str(opts.get('verbosity') or '').strip().lower()
    opts['verbosity'] = v if v in SPOKEN_RULES_BY else length
    return opts


def load_conf():
    return {**DEFAULTS, **paths.read_conf(CONF_PATH)}


CONF = load_conf()
STATE_DIR.mkdir(parents=True, exist_ok=True)
cloud.STATE_DIR = STATE_DIR
HOME_PROJECT = {'PROJECT_DIR': CONF['PROJECT_DIR'], 'DESK_TARGET': CONF['DESK_TARGET']}
PROJECT_FILE = STATE_DIR / 'project'          # the project voice turns go into, by name
EFFORT_FILE = STATE_DIR / 'effort'


# ---- the project belongs to the request, not the server (s29, notes/multi-project-plan.md) ----
# Each request names its project (X-Voice-Project, or ?p= where a header cannot go). For that request,
# and any thread it starts, CONF['PROJECT_DIR'] / CONF['DESK_TARGET'] are that project's, so the code
# reading CONF needs no change. No name: the server's own current project, as before.
REQ_PROJECT = contextvars.ContextVar('req_project', default='')
_REG = {'mtime': None, 'map': {}}


def _registered_cached() -> dict:
    f = Path(dict.__getitem__(CONF, 'TMUX_CONF'))
    try:
        m = f.stat().st_mtime
    except OSError:
        return {}
    if m != _REG['mtime']:
        _REG['mtime'], _REG['map'] = m, verbs._projects(f)
    return _REG['map']


class _ProjConf(dict):
    """CONF, with the two project keys answered from the request's project when it names one."""
    def __getitem__(self, k):
        if k in ('PROJECT_DIR', 'DESK_TARGET'):
            name = REQ_PROJECT.get()
            path = _registered_cached().get(name) if name else None
            if path:
                if str(Path(path)) == str(Path(HOME_PROJECT['PROJECT_DIR'])):
                    return HOME_PROJECT[k]
                return str(Path(path)) if k == 'PROJECT_DIR' else name
        return dict.__getitem__(self, k)

    def get(self, k, d=None):
        return self[k] if k in self else d


CONF = _ProjConf(CONF)
tvcmd = addons.module('tv', sys.modules[__name__])       # None when it is off


def request_project(headers, query: str) -> str:
    """The registered project a request names, or '' (then the server's current one applies)."""
    from urllib.parse import parse_qs as _pq
    want = unquote(headers.get('X-Voice-Project') or '').strip() or (_pq(query).get('p') or [''])[0].strip()
    return want if want and want in _registered_cached() else ''


class CtxThread(threading.Thread):
    """A thread that stays in the project of the request that started it."""
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._ctx = contextvars.copy_context()

    def run(self):
        self._ctx.run(super().run)


class ByProject:
    """A dict that holds one inner dict per project (s29): CURRENT, LAST_CTX and the batch flag are
    the request's project's own. Reads and writes go to project_name()'s copy."""
    def __init__(self, make):
        self._make, self._d, self._g = make, {}, threading.Lock()

    def _mine(self):
        with self._g:
            return self._d.setdefault(project_name(), self._make())

    def __getitem__(self, k): return self._mine()[k]
    def __setitem__(self, k, v): self._mine()[k] = v
    def get(self, k, d=None): return self._mine().get(k, d)
    def __contains__(self, k): return k in self._mine()


def project_state_file(f: Path) -> Path:
    """A shared state file's per-project twin: the home project keeps the plain name (s29)."""
    name = project_name()
    if not name or str(Path(CONF['PROJECT_DIR'])) == str(Path(HOME_PROJECT['PROJECT_DIR'])):
        return f
    return f.with_name(f"{f.stem}.{re.sub(r'[^A-Za-z0-9_-]', '_', name)}{f.suffix}")


def project_name() -> str:
    if REQ_PROJECT.get() and REQ_PROJECT.get() in _registered_cached():
        return REQ_PROJECT.get()
    return Path(CONF['PROJECT_DIR']).name if CONF['PROJECT_DIR'] == HOME_PROJECT['PROJECT_DIR'] \
        else (PROJECT_FILE.read_text().strip() if PROJECT_FILE.is_file() else Path(CONF['PROJECT_DIR']).name)


# Per-project settings (session 29): each project keeps its own copy of a setting file under
# <state>/projects/<project>/; until a project saves one, it reads the shared file beside it,
# which is the default for every project. Writing always lands in the project's own copy, so a
# change in one project never moves another. Keys, voice, phone rules and safety stay shared.
def _scoped_path(f: Path) -> Path:
    try:
        key = re.sub(r'[^A-Za-z0-9_.-]', '_', project_name()) or '_'
    except Exception:
        key = '_'
    return f.parent / 'projects' / key / f.name


def scoped(f: Path) -> Path:
    """Where to READ a per-project setting: the project's copy, else the shared default."""
    p = _scoped_path(f)
    return p if p.is_file() else f


def scoped_w(f: Path) -> Path:
    """Where to WRITE a per-project setting: always the project's own copy."""
    p = _scoped_path(f)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def session_file() -> Path:
    """The phone's own thread — one per project, so switching projects never resumes a
    session from the wrong directory. The home project keeps the original file name."""
    if CONF['PROJECT_DIR'] == HOME_PROJECT['PROJECT_DIR']:
        return STATE_DIR / 'session-id'
    return STATE_DIR / f"session-id.{re.sub(r'[^A-Za-z0-9_-]', '_', project_name())}"


def registered_projects() -> dict:
    return verbs._projects(Path(CONF['TMUX_CONF']))


def light_project(action: str, name: str) -> str:
    """A new project without the fleet script (every install but the workshop's): a folder in konputer/projects, its history,
    and a line in the list. 'retire' takes the line away and never the folder. Returns what went wrong, or ''."""
    listed, line = Path(CONF['TMUX_CONF']), re.compile(rf'^{re.escape(name)}\s')
    try:
        rows = listed.read_text().splitlines() if listed.is_file() else []
        if action == 'retire':
            rows = [r for r in rows if not line.match(r)]
        else:
            d = Path(CONF.get('PROJECTS_DIR') or paths.REPO / 'projects') / name
            if re.search(r'\s', str(d)):
                return 'konputer cannot use a project folder with a space in its path yet.'
            d.mkdir(parents=True, exist_ok=True)
            if shutil.which('git') and not (d / '.git').exists():
                subprocess.run(['git', 'init', '-q', str(d)], capture_output=True, stdin=subprocess.DEVNULL, timeout=20)
            rows.append(f'{name}  {d}')
        listed.parent.mkdir(parents=True, exist_ok=True)
        part = listed.with_name(listed.name + '.part')
        part.write_text('\n'.join(rows) + '\n')
        part.replace(listed)
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)
    return ''


class BusyCount:
    """How much work is mid-way: a turn (session or aside), a project switch, a wrap-up.
    restart-after.sh waits for 0 so a restart never cuts one off. Thread-safe; use as
    `with BUSY:` or, where a try/finally already exists, enter()/leave()."""
    def __init__(self):
        self._n, self._lock = 0, threading.Lock()

    def enter(self):
        with self._lock:
            self._n += 1

    def leave(self):
        with self._lock:
            self._n = max(0, self._n - 1)

    def __enter__(self):
        self.enter()
        return self

    def __exit__(self, *exc):
        self.leave()
        return False

    @property
    def count(self) -> int:
        with self._lock:
            return self._n


BUSY = BusyCount()


def apply_project(name: str) -> bool:
    """Point every turn at a registered project: its directory for claude, its tmux session
    as the desk. 'name' is the tmux-projects.conf name (= its tmux session)."""
    projects = registered_projects()
    path = projects.get(name)
    if not path or not Path(path).is_dir():
        return False
    if str(Path(path)) == str(Path(HOME_PROJECT['PROJECT_DIR'])):
        CONF.update(HOME_PROJECT)
        PROJECT_FILE.unlink(missing_ok=True)
    else:
        CONF['PROJECT_DIR'] = str(Path(path))
        CONF['DESK_TARGET'] = name
        PROJECT_FILE.write_text(name)
    return True


def ensure_session(name: str, wait: float = 12.0) -> str:
    """'running' | 'started' | 'failed': make sure the project's tmux session exists, with
    Claude in it, through the restart protocol (tmux-projects-up → claude-launch, which
    resumes the last conversation unless it was cleared). Run in its own transient unit:
    started from inside comms.service, a fresh tmux server would die with the next restart."""
    def has():
        return subprocess.run(['tmux', 'has-session', '-t', f'={name}'],
                              capture_output=True).returncode == 0
    if has():
        return 'running'
    up = paths.TMUX_UP
    if engine_label() or not Path(up).is_file():      # another AI needs no Claude at a desk; a plain install has no restart protocol: the phone's own thread answers
        return 'none'
    try:
        # a transient unit gets systemd's bare PATH; without ~/.local/bin claude-launch
        # cannot find `claude` and the new session dies in a second (seen 2026-11-26)
        path = f"{paths.BIN}:{os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin')}"
        subprocess.run(['systemd-run', '--user', '--collect', '--quiet', f'--setenv=PATH={path}',
                        f'--setenv=HOME={HOME}', f'--unit=tmux-up-{int(time.time())}', str(up)], timeout=10,
                       capture_output=True)
    except (OSError, subprocess.SubprocessError):
        return 'failed'
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if has() and desk_call('live_lease', CONF):
            return 'started'
        time.sleep(0.5)
    return 'started' if has() else 'failed'


FAVS_FILE = STATE_DIR / 'favs.json'
_FAVS_LOCK = threading.Lock()


def _favs_clean(v) -> list:
    out = []
    for x in v if isinstance(v, list) else []:
        x = str(x).strip().lower()[:64]
        if x and re.fullmatch(r'[a-z0-9][a-z0-9_.-]*', x) and x not in out:
            out.append(x)
    return out[:100]


def favs_read() -> list:
    """Starred projects, shared by every device (s30); they were per browser before."""
    try:
        return _favs_clean(json.loads(FAVS_FILE.read_text()))
    except (OSError, ValueError):
        return []


def favs_write(favs=None, add=None) -> list:
    with _FAVS_LOCK:
        cur = favs_read() if favs is None else _favs_clean(favs)
        for x in _favs_clean(add):
            if x not in cur:
                cur.append(x)
        tmp = FAVS_FILE.with_suffix('.tmp')
        tmp.write_text(json.dumps(cur))
        tmp.replace(FAVS_FILE)
        return cur


def switch_project(name: str) -> str:
    with BUSY:
        return _switch_project(name)


def _switch_project(name: str) -> str:
    if CURRENT.get('proc') is not None:
        return 'A turn is still running. Switch when it is done.'
    if not apply_project(name):
        return f'I could not find the {name} project.'
    REQ_PROJECT.set(name)                     # the rest of this request is the new project's (s30)
    write_target(DESK)
    sess = ensure_session(name)
    log_turn('project', f'{name} session={sess}', 0.0)
    if sess == 'failed':
        return f'Now on {name}, but its desk session would not start; I will answer here.'
    return f'Now on {name}.' + (' I started its session.' if sess == 'started' else '')


def current_effort() -> str:
    f = scoped(EFFORT_FILE)
    lvl = f.read_text().strip() if f.is_file() else ''
    return lvl if lvl in verbs.EFFORTS else ''


def set_effort(lvl: str) -> str:
    if lvl in ('', 'default'):
        scoped_w(EFFORT_FILE).write_text('')      # empty = default here, not the shared file's level
        return 'Effort back to the default.'
    scoped_w(EFFORT_FILE).write_text(lvl)
    return f'Effort set to {lvl}.'
TURN_LOG = STATE_DIR / 'turns.log'
class _ProjectLock:
    """One turn lock per project (s29): two projects run turns at the same time, one project one at a
    time. A thread releases the lock it took, whatever project it is in by then."""
    def __init__(self):
        self._locks, self._guard, self._held = {}, threading.Lock(), threading.local()

    def _lock(self):
        with self._guard:
            return self._locks.setdefault(project_name(), threading.Lock())

    def acquire(self, blocking=True, timeout=-1):
        lk = self._lock()
        ok = lk.acquire(blocking, timeout)
        if ok:
            self._held.lock = lk
        return ok

    def release(self):
        lk = getattr(self._held, 'lock', None) or self._lock()
        self._held.lock = None
        lk.release()

    def locked(self):
        return self._lock().locked()

    def any_locked(self):
        with self._guard:
            return any(lk.locked() for lk in self._locks.values())

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *a):
        self.release()


TURN_LOCK = _ProjectLock()   # the session turn: one at a time per project, it owns the --resume thread
SIDE_LOCK = _ProjectLock()   # an aside: no session, so it may overlap a session turn; one per project (s29)


def _iso() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S%z')


def new_record(transcript: str = '', kind: str = '') -> dict:
    # the project the turn was said in: the phone shows a returning reply only in that project's
    # chat, never in whichever one is on screen when it wakes (s30: a greenhouse answer landed in konputer)
    return {'started_at': _iso() if transcript else None, 'done_at': None,
            'transcript': transcript, 'reply': '', 'kind': kind,
            'project': project_name() if transcript else ''}


# Per project: what was last sent to Claude (the director spots a repeated ask), and the last exchange a model answered,
# with the Humor dial it was answered at (a reaction or "remember that moment" is about that one).
SAID = ByProject(lambda: {'all': []})
TALK = ByProject(lambda: {'q': '', 'a': '', 'humor': None})


# What the phone reads when it comes back to the foreground: the most recent turn, its
# transcript and everything that was said back. A session turn always claims it; an aside
# claims it only while no session turn is in flight, and keeps it only if nothing newer came.
LAST = new_record()


def begin_turn(transcript: str, main: bool = True) -> dict:
    global LAST
    rec = new_record(transcript)
    if main or not TURN_LOCK.locked():
        LAST = rec
    return rec


def end_turn(rec: dict, kind: str, main: bool = True):
    global LAST
    rec['kind'], rec['done_at'] = kind, _iso()
    if main:
        LAST = rec
    if kind in _LOCAL_KINDS | _CLAUDE_KINDS and rec['reply'] and not _SERVER_WORDS.search(rec['reply']):
        TALK['q'], TALK['a'], TALK['humor'] = rec['transcript'], rec['reply'], get_persona()['humor']
    if rec.get('md'):                           # read as the phone draws and says it; flagged ones logged
        replylint.record(kind, rec['md'], rec.get('transcript', ''))
    try:
        record_turn(rec, kind)
    except Exception:
        pass                                    # the record must never break a turn


# Who answered, by turn kind. Everything not listed is the server itself (a verb, a switch).
_LOCAL_KINDS = {'local', 'side-local'}
_CLAUDE_KINDS = {'session', 'desk', 'side', 'claude'}


def _claude_model(sid: str, short: bool = False) -> str:
    """The model on the last assistant line of the session's JSONL, as a display name, or with
    short=True in the reply tag's own form ('opus 5.5', what a saved reply shows)."""
    try:
        slug = str(Path(CONF['PROJECT_DIR'])).replace('/', '-')
        f = paths.SESSIONS / slug / f'{sid}.jsonl'
        with open(f, 'rb') as fh:
            fh.seek(max(0, f.stat().st_size - 200_000))
            ids = re.findall(rb'"model":"(claude-[a-z0-9.-]+)"', fh.read())
        if not ids:
            return ''
        return short_model(ids[-1].decode()) if short else status.display_name(ids[-1].decode())
    except (OSError, ValueError):
        return ''


_LOG_ASK = re.compile(r'\b(?:last|previous|earlier|yesterday\W?s) (?:session|time|conversation|chat)\b'
                      r'|\bsession logs?\b|\bthe log of\b', re.I)


_WRAP = re.compile(r'^\s*(?:(?:computer|konputer)[,\s]+)?(?:wrap (?:it )?up|shut (?:it )?down|power down|end (?:the |this )?session)'
                   r'(?: the session| this session)?[\s.!]*$', re.I)
# the birth half: said aloud ("boot up"); the first words after a clear also open the session (X-Voice-Boot)
_OPEN = re.compile(r'^\s*(?:(?:computer|konputer)[,\s]+)?(?:boot(?: it)? up|power up|(?:open|start|begin) (?:the |this |a )?session'
                   r'|report)[\s.!]*$', re.I)


def ritual_name(key: str, pdir=None) -> str:
    """The project's own ritual name for one half (RITUAL_OPEN / RITUAL_CLOSE in its
    .ritual.conf), '' if none."""
    try:
        txt = (Path(pdir or CONF['PROJECT_DIR']) / '.ritual.conf').read_text()
    except OSError:
        return ''
    m = re.search(rf'^{key}=["\']?([A-Za-z0-9_-]+)', txt, re.M)
    return m.group(1) if m else ''


def closer_name(pdir=None) -> str:
    return ritual_name('RITUAL_CLOSE', pdir)


def opener_name(pdir=None) -> str:
    return ritual_name('RITUAL_OPEN', pdir)


def open_prompt(then: str = '') -> str:
    """What the phone types into the desk to open a session: the project's own opener when it
    has one, plain instructions when it does not. Said aloud ("boot up"), or folded into the
    first message after a clear — the phone's screen is off, and speaking or typing turns it
    back on (`then` is those first words). The report comes back spoken and short."""
    if then:
        phone = ('I am on the phone. Run every step of the open ritual, its checks included, without '
                 'narrating them, then answer my first words this '
                 f'session, which follow, in at most three short spoken sentences, plain words, lists '
                 f'as markdown lists; mention the project state only if it bears on them or something is '
                 f'broken or drifted.\n\nMy first words: {then}')
    else:
        phone = ('I am on the phone and this is one tap. Run the whole ritual, then reply with a spoken '
                 'report of at most three short sentences, plain words, lists as markdown lists: where the project '
                 'stands, anything broken or drifted, and the next working. Then wait to be pointed.')
    o = opener_name()
    if o:
        return f'/{o} (from the phone, opening the session.) {phone}'
    return ("Open this session (from the phone): read the project's CLAUDE.md and its "
            f'state and next-steps files, check git status, and report. {phone}')


def wrap_prompt() -> str:
    """What the WRAP UP button types into the desk: the project's own closer when it has
    one, plain instructions when it does not — plus the session log to verify. One tap: the
    close runs without interviewing the human and ends in a short spoken summary."""
    pdir = CONF['PROJECT_DIR']
    sid8 = re.sub(r'[^A-Za-z0-9_-]', '', effective_sid() or '')[:8]
    logs = [l for l in sessionlog.list_logs(pdir, 50) if sid8 and l['key'] == sid8]
    if logs:
        n = sessionlog.read_log(pdir, logs[0]['name']).count('\n## ')
        log = f"The voice log for this session is {sessionlog.log_dir(pdir) / logs[0]['name']} ({n} entries): check it is there and name it in the session record."
    else:
        log = 'This session has no voice log (nothing was said from the phone); say so in the record.'
    phone = ('I am on the phone and this is one tap: close the session without asking me anything. '
             'Where the ritual would ask a closing question, pick the sensible default yourself and '
             'note it in the record; still do the verification, the state files and the commit. '
             'When it is done, reply with the day in brief: one plain sentence, then at most four '
             'list lines starting "- " of what got done, most useful first, then one line starting '
             '"Next time:" with the first thing to do, then say it is safe to switch off (never '
             '"/clear" or "clear"). The phone adds the '
             'Screen off button itself, so do not write one.')
    c = closer_name()
    if c:
        return f'/{c} (from the phone\'s SAVE button.) {log} {phone}'
    return ('Shut down this session (from the phone\'s SAVE button): verify what changed, write '
            "the project's state, decisions and next steps into its context files, and commit. "
            f'{log} {phone}')


ACK_ASK = ('[Claude will handle this request. Your job: from the project notes above, quote the one '
           'detail most related to it, in one short spoken sentence starting with "Note:". Example: '
           '"Note: the plan says the billing page waits on the new login flow." If no line in the notes '
           'or conversation is about the same thing, reply exactly NOTHING]\n\n')


ACK_READS = 500       # characters of notes the local model can read in time


def handoff_ack(text: str, wrap: bool = False):
    """(line, model): what the local model adds while Claude works — one useful fact from the
    project notes or the conversation, or silence. Never "sending that to Claude": the robot
    and the chirp already say that, and a line with nothing in it is noise (the human, #25).
    It reuses the answer model's cached prefix (default system + conversation), so it costs
    about a second; slow, absent or empty means it says nothing."""
    if wrap == 'open':
        return 'Booting up.', ''
    if wrap:
        return '', ''          # the shut down shows on the activity line; no LOCAL box (session 17)
    if CONF.get('LOCAL_ASIDES', '1') == '0':
        return '', ''
    out, m = [], local_model()
    # On this CPU the model reads about 25 tokens a second. The notes alone are ~700, so the note always ran out of its
    # six seconds, and Ollama went on reading for twenty more while the voice needed the processor (session 35).
    if not cloud.is_cloud(m) and len(local_extra(ACK_ASK + text[:400])) > ACK_READS:
        return '', ''
    ok = local_stream(ACK_ASK + text[:400], out.append, aside_context(), first_byte_timeout=6,
                      max_tokens=40, sentence_split=False, label='adding what it knows', model=m)
    line = ' '.join(out).strip().strip('"').split('\n')[0].strip()
    line = re.sub(r'^note:\s*', '', line, flags=re.I)
    if not ok or not line or 'NOTHING' in line.upper() or len(line) > 220 \
            or re.search(r"\b(?:do not|don't|cannot|can't) know\b|\bclaude\b|\blocal model\b", line, re.I) \
            or re.search(r'\b(?:claude|pass(?:ing)?|send(?:ing)?|hand(?:ing)?)\b.*\b(?:to|over)\b', line, re.I) and len(line) < 70:
        return '', ''
    return line, m


# ---- relay mode (notes/relay.md): the local model does the talking; work goes to Claude, whose
# words arrive untouched, with a line saying so on the way out and one of its own on the way back
RELAY_ASK = ('[Claude has just answered the user, who is reading that answer now. Add ONE short sentence '
             'of your own after it: a reaction, or a question about what they want next. Never repeat or '
             'summarise the answer, never add facts, never say anything is done or will be done, and never '
             'contradict it. If you have nothing worth adding, reply exactly NOTHING]\n\n')
_RELAY_SKIP = re.compile(r'Still working|at the desk|Ask again|That turn failed|Cancelled\.')


def relay_keep(line: str, reply: str) -> str:
    """The added line, or '' when it should not be said: empty, long, a claim of work, naming a
    model, or only the answer over again."""
    line = (line or '').strip().strip('"').split('\n')[0].strip()
    bare = re.sub(r'\W+', ' ', line).strip().lower()
    if not bare or 'NOTHING' in line.upper() or len(line) > 160 or claims(line) \
            or re.search(r'\bclaude\b|\blocal model\b|\[\[', line, re.I) \
            or bare in re.sub(r'\W+', ' ', reply).lower():
        return ''
    return line


def relay_line(asked: str, reply: str):
    """(line, model) to follow Claude's answer, or ('', '')."""
    if not reply or _RELAY_SKIP.search(reply) or CONF.get('LOCAL_ASIDES', '1') == '0':
        return '', ''
    out, m = [], local_model()
    ok = local_stream(f'{RELAY_ASK}The user asked: {asked[:300]}\n\nThe answer: {reply[-900:]}', out.append,
                      first_byte_timeout=20, max_tokens=40, sentence_split=False, label='adding a line', model=m)
    line = relay_keep(' '.join(out), reply) if ok else ''
    return (line, m) if line else ('', '')


PROGRESS_ASK = ('[The user is waiting on a phone while you work. Below are your latest steps, '
                'newest last. Say what the newest steps are doing, in ONE short spoken sentence of '
                'everyday words starting with "I\'m", e.g. "I\'m testing the new timer." Never say '
                'Claude or name any model. Say a file by what it is, never by its name; no code, no '
                'tool names, no guesses beyond the steps. If they show nothing, reply exactly NOTHING]\n\n')


def progress_after() -> float:
    """Seconds of silence before a progress line, from the Updates dial: 0 = never, 100 = every
    ~10 s, each 25 points halves the wait (60 -> ~30 s, the old fixed default). PROGRESS_AFTER=0
    in comms.conf still switches it off outright."""
    if str(CONF.get('PROGRESS_AFTER', '30')).strip() in ('0', '0.0'):
        return 0.0
    v = get_persona().get('updates', 60)
    return 0.0 if v <= 0 else round(10 * 2 ** ((100 - v) / 25), 1)


class ProgressWatch:
    """While Claude works: after progress_after() seconds (the Updates dial) in which the
    phone heard nothing, the local model turns Claude's latest steps — tool calls, agents,
    thinking — into one spoken line, sent as an 'ack' so the phone shows and says it. It speaks
    only when there are steps it has not summarised yet (a repeat is noise), and anything
    Claude says resets the clock, so it never talks over Claude."""

    KEEP = 12

    def __init__(self, request: str, emit):
        self.request, self.emit = request[:300], emit
        self.after = progress_after()
        self.steps, self.n, self.seen, self.thought = [], 0, 0, ''
        self.last = time.monotonic()
        self.lock = threading.Lock()
        self.done = threading.Event()
        if self.after > 0 and CONF.get('LOCAL_ASIDES', '1') != '0' and background_on():
            CtxThread(target=self._run, daemon=True).start()

    def _add(self, step: str, heard: bool = False):
        with self.lock:
            self.steps = (self.steps + [step[:240]])[-self.KEEP:]
            self.n += 1
            if heard:                       # the user heard this one: the clock restarts
                self.last, self.seen = time.monotonic(), self.n

    def say(self, inner):
        def f(text):
            if text:
                self._add('Claude told the user: ' + text, heard=True)
            inner(text)
        return f

    def act(self, inner):
        def f(kind, d):
            d = d or {}
            if kind == 'doing' and d.get('text'):
                self._add(d['text'])
            elif kind == 'agent':
                self._add(('started a helper agent: ' if d.get('state') == 'running'
                           else 'a helper agent finished: ') + str(d.get('what') or ''))
            elif kind == 'thinking' and d.get('text'):
                with self.lock:
                    self.thought = (self.thought + d['text'])[-400:]
                    self.n += 1
            inner(kind, d)
        return f

    def stop(self):
        self.done.set()

    def _run(self):
        while not self.done.wait(2):
            with self.lock:
                if time.monotonic() - self.last < self.after or self.n == self.seen:
                    continue
                steps, thought, n = list(self.steps), self.thought, self.n
            ask = (PROGRESS_ASK + f'The request: {self.request}\n\nSteps:\n'
                   + '\n'.join('- ' + s for s in steps)
                   + (f'\n\nLatest thinking: {thought}' if thought else ''))
            out, m = [], local_model()
            ok = local_stream(ask, out.append, first_byte_timeout=8, max_tokens=50,
                              sentence_split=False, label='summarising progress', model=m)
            with self.lock:                 # said or not, wait for new steps and quiet again
                self.last, self.seen = time.monotonic(), n
            line = ' '.join(out).strip().strip('"').split('\n')[0].strip()
            if self.done.is_set() or not ok or not line or 'NOTHING' in line.upper() \
                    or len(line) > 220 or re.search(r'\bclaude\b|\bmodel\b', line, re.I):
                continue
            self.emit(line, m)


_CLEAR = re.compile(r'^\s*(?:(?:computer|konputer)[,\s]+)?(?:(?:clear|reset|new) (?:the |this )?(?:session|chat)|screen off)[\s.!]*$', re.I)


def clear_desk():
    """(ok, message, old_sid, new_sid): type /clear at the desk — a fresh Claude session in
    the same project. The CLEAR SESSION button and the spoken "clear the session"."""
    end = time.monotonic() + 20       # CONFIRM often lands while the close is still finishing: wait it out
    while (CURRENT.get('proc') is not None or desk_busy()) and time.monotonic() < end:
        time.sleep(1)
    if CURRENT.get('proc') is not None or desk_busy():
        return False, 'Still working; clear when it is done.', '', ''
    if engine_label():                    # another AI answers here: its thread goes, Claude's stays
        try:
            engine_cleared(put=True)
        except OSError:
            return False, 'I could not clear the chat.', '', ''
        return True, 'Screen off. A fresh session.', '', ''
    lease = desk_call('live_lease', CONF)
    old = effective_sid() or ''
    if not pane_of(lease):
        # No Claude open at the desk: the phone is on its own thread (claude -p --resume <sid>).
        # Clearing that is forgetting its id — the next turn starts a fresh session. The old id
        # is kept beside it, so nothing is lost. (Before 2026-11-28 this said "nothing is open
        # at the desk" and cleared nothing — the human's report.)
        f = session_file()
        try:
            if f.is_file():
                f.rename(f.with_name(f.name + f'.cleared-{int(time.time())}'))
            TARGET_FILE.write_text(DESK)
        except OSError:
            log_turn('clear', 'phone thread: rename failed', 0.0)
            return False, 'I could not clear the phone thread.', old, old
        sessionlog.append(CONF['PROJECT_DIR'], project_name(), old, 'konputer',
                          'Session cleared from the phone. The next session starts a new log.')
        log_turn('clear', f'phone {old[:8]} -> new', 0.0)
        return True, 'Screen off. A fresh session.', old, ''
    blocked = desk.pane_blocked(pane_of(lease)) if desk is not None else None
    if blocked:
        log_turn('clear', f'blocked: {blocked}', 0.0)
        return False, (f'The {CONF["DESK_TARGET"]} session is waiting on its {blocked}; '
                       'answer it with the buttons in the chat.'), old, old
    ok = False
    for _try in range(2):                   # a swallowed keystroke gets one more go
        if not (desk is not None and desk.type_raw('/clear', lease)):
            break
        end = time.monotonic() + 6
        while time.monotonic() < end and (effective_sid() or '') == old:
            time.sleep(0.3)
        ok = not old or (effective_sid() or '') != old
        if ok:
            break
    if ok:
        sessionlog.append(CONF['PROJECT_DIR'], project_name(), old, 'konputer',
                          'Session cleared from the phone. The next session starts a new log.')
    new = effective_sid() or ''
    log_turn('clear', f'{old[:8]} -> {new[:8]}' if ok else 'failed', 0.0)
    return ok, ('Screen off. A fresh session.' if ok else 'I typed clear but the session did not change; try again.'), old, new


LOG_SYS = ('You are a quick helper on a voice call. Below is the log of an earlier voice '
           'session in this project: what the user said, and what the local model or Claude '
           'answered. Answer the question from that log, in at most three short spoken sentences, '
           'plain words, no lists. Say what was asked and what was done. If the log does not say, '
           'say so. Never invent.')


def log_context(text: str, tail: int = 2600) -> str:
    """The session log a question is about, trimmed for the local model: 'last/previous
    session' = the newest log that is not this session's; otherwise this session's own."""
    pdir = CONF['PROJECT_DIR']
    logs = sessionlog.list_logs(pdir, 5)
    if not logs:
        return 'There are no session logs for this project yet.'
    sid8 = re.sub(r'[^A-Za-z0-9_-]', '', effective_sid() or '')[:8]
    name = logs[0]['name']
    if re.search(r'\b(?:last|previous|earlier|yesterday)', text, re.I):
        older = [l['name'] for l in logs if not (sid8 and l['key'] == sid8)]
        if older:
            name = older[0]
    return f'Session log {name}:\n' + sessionlog.read_log(pdir, name, tail)


# ---- tokens the local model saved: a running count for the phone's "local" meter -------------
# Each turn the local model answers is one Claude did not have to take — and a Claude turn
# re-reads the whole session context, then writes its reply. So the estimate per local answer is
# the context Claude last had (LAST_CTX, refreshed by every status poll) plus the words in and
# out at ~4 characters a token. An estimate, labelled "~" on the phone; counted per local day.
SAVED_FILE = STATE_DIR / 'local-saved.json'
LAST_CTX = ByProject(lambda: {'used': 0})


def local_saved() -> dict:
    try:
        d = json.loads(SAVED_FILE.read_text())
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict) or d.get('day') != time.strftime('%Y-%m-%d'):
        d = {'day': time.strftime('%Y-%m-%d'), 'local': 0, 'claude': 0, 'tokens': 0}
    return d


def count_turn(kind: str, said: str, reply: str):
    if kind not in _LOCAL_KINDS and kind not in _CLAUDE_KINDS and kind != 'guide':
        return
    d = local_saved()
    if kind in _LOCAL_KINDS or kind == 'guide':        # a lookup answer is a Claude turn not taken
        d['local'] += 1
        d['tokens'] += int(LAST_CTX.get('used') or 0) + (len(said) + len(reply)) // 4
    else:
        d['claude'] += 1
    try:
        tmp = SAVED_FILE.with_suffix('.tmp')
        tmp.write_text(json.dumps(d))
        tmp.replace(SAVED_FILE)
    except OSError:
        pass


def record_turn(rec: dict, kind: str):
    """Append the turn to the project's session log (sessionlog.py): the words, then the
    reply with who gave it. Plain text, no model involved."""
    said, reply = rec.get('transcript') or '', rec.get('reply') or ''
    if not said and not reply:
        return
    count_turn(kind, said, reply)
    sid = effective_sid() or ''
    slug = str(Path(CONF['PROJECT_DIR'])).replace('/', '-')
    tpath = paths.short(paths.SESSIONS / slug / f'{sid}.jsonl') if sid else ''
    dur = None
    try:
        dur = time.mktime(time.strptime(rec['done_at'], '%Y-%m-%dT%H:%M:%S%z')) - \
              time.mktime(time.strptime(rec['started_at'], '%Y-%m-%dT%H:%M:%S%z'))
    except (KeyError, TypeError, ValueError):
        pass
    args = (CONF['PROJECT_DIR'], project_name(), sid)
    sessionlog.append(*args, 'you', said, transcript_path=tpath)
    if kind not in _LOCAL_KINDS | _CLAUDE_KINDS | {'queued', 'held', 'clear', 'project'}:
        # an instant reply is in no model's file: keep it, or the next redraw drops it from the chat
        # (choice buttons are drawn from lines, so an answer with some is kept with its lines)
        add_local_note(said, rec['md'] if '[[pick]]' in rec.get('md', '') else reply, src='computer', **({'doc': rec['doc'][:6000]} if rec.get('doc') else {}))
    if kind in _LOCAL_KINDS:
        sessionlog.append(*args, 'local', reply, local_model(), dur)
    elif kind in _CLAUDE_KINDS:
        sessionlog.append(*args, *((rec['by'].lower(), reply, '') if rec.get('by') else ('claude', reply, _claude_model(sid) or 'Claude')), dur)
    else:
        sessionlog.append(*args, 'konputer', reply, kind, dur)

_model = None
_model_lock = threading.Lock()
_model_err = None


def vocabulary() -> str:
    words = set(CONF['VOCAB_EXTRA'].split()) | {'priority list'}
    words.update(verbs._projects(Path(CONF['TMUX_CONF'])).keys())
    return 'Fleet vocabulary: ' + ', '.join(sorted(words)) + '.'


def stt_lang():
    """The language Whisper is told to expect; None lets it decide for itself."""
    lang = (CONF['STT_LANG'] or 'en').strip().lower()
    return None if lang == 'auto' else lang


def get_model():
    global _model, _model_err
    with _model_lock:
        if _model is None and _model_err is None:
            try:
                from faster_whisper import WhisperModel
                _model = WhisperModel(CONF['STT_MODEL'], device='cpu', compute_type='int8')
            except Exception as e:  # pragma: no cover
                _model_err = str(e)
        if _model_err:
            raise RuntimeError(_model_err)
        return _model


# STT_ENGINE=parakeet: the turn's final words come from NVIDIA Parakeet TDT 0.6B v3 (int8,
# sherpa-onnx) over the whole recording — ~0.1x real time on this CPU, and less given to
# Whisper's invented "Thank you." on noise. Whisper stays for the live caption while you talk.
PARAKEET_DIR = paths.MODELS / 'sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8'
_PARAKEET = {'rec': None, 'err': None}
_PARAKEET_LOCK = threading.Lock()


def parakeet():
    with _PARAKEET_LOCK:
        if _PARAKEET['rec'] is None and _PARAKEET['err'] is None:
            try:
                import sherpa_onnx
                d = PARAKEET_DIR
                _PARAKEET['rec'] = sherpa_onnx.OfflineRecognizer.from_transducer(
                    encoder=str(d / 'encoder.int8.onnx'), decoder=str(d / 'decoder.int8.onnx'),
                    joiner=str(d / 'joiner.int8.onnx'), tokens=str(d / 'tokens.txt'),
                    num_threads=4, model_type='nemo_transducer')
            except Exception as e:
                _PARAKEET['err'] = str(e)
        return _PARAKEET['rec']


def stt_engine() -> str:
    return 'parakeet' if CONF.get('STT_ENGINE') == 'parakeet' and parakeet() is not None else 'whisper'


def transcribe_parakeet(wav_path: str) -> str:
    import wave as _w
    import numpy as _np
    with _w.open(wav_path) as w:
        sr, ch = w.getframerate(), w.getnchannels()
        raw = w.readframes(w.getnframes())
    raw = raw[:len(raw) - len(raw) % (2 * ch)]        # a cut-off recording ends mid-sample: drop the tail
    if not raw:
        return ''
    a = _np.frombuffer(raw, dtype=_np.int16).astype(_np.float32) / 32768
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    rec = parakeet()
    st = rec.create_stream(); st.accept_waveform(sr, a); rec.decode_stream(st)
    return st.result.text.strip()


_FILLER_WORDS = re.compile(r"(?<![\w'-])(?:u+h+m*|u+m+|uhm+|erm+)(?![\w'-])[,.]?", re.I)


def no_fillers(text: str) -> str:
    """What was said, without the "uh" and "um": kept out of the chat, the notes and the models."""
    t = _FILLER_WORDS.sub('', text or '')
    if t == (text or ''):
        return t
    t = re.sub(r'\s+([,.?!])', r'\1', re.sub(r'\s{2,}', ' ', t))
    t = re.sub(r'([,.?!])(?:\s*,)+', r'\1', t).lstrip(' ,.').strip()
    return re.sub(r'(^|[.?!]\s+)([a-z])', lambda m: m.group(1) + m.group(2).upper(), t)


_CYRILLIC = re.compile(r'[\u0400-\u04FF]')


def drifted(text: str) -> bool:
    """Parakeet picks its own language, and a short English phrase can come out in Cyrillic
    ("Тест Дэ анимэйшнс"). Short and Cyrillic = hear it again as English; a longer Russian
    sentence is left as it was said. Only when English is what STT_LANG expects."""
    return stt_lang() == 'en' and bool(_CYRILLIC.search(text or '')) and len(text.split()) <= 8


def transcribe(wav_path: str) -> str:
    if stt_engine() == 'parakeet':
        text = transcribe_parakeet(wav_path)
        if text and not drifted(text):     # nothing heard by Parakeet: Whisper gets a try (session 26)
            return text
    segs, _info = get_model().transcribe(
        wav_path, language=stt_lang(), beam_size=5, initial_prompt=vocabulary(),
        vad_filter=True)
    return ' '.join(s.text.strip() for s in segs).strip()


# The Clean dial (speech practice): 67 and up, the words as now, no "uh" or "um". Below, the
# fillers stay; under 34 the pauses are marked too. Recognisers are trained to drop fillers, so
# practice mode hears the turn with Whisper, word timings on and a prompt full of fillers.
_PRACTICE_PROMPT = 'Umm, let me think, uh, like, hmm. So, um, I was, uh, going to say...'
_FILLER_COUNT = re.compile(r"(?<![\w'-])(?:u+h+m*|u+m+|uhm+|erm+|hmm+|like|you know|i mean)(?![\w'-])", re.I)
PAUSE_MIN = 1.0


def clean_level() -> int:
    return int(get_persona().get('clean', 100))


def transcribe_practice(wav_path: str, pauses: bool):
    """-> (text with fillers, and '(pause 1.4s)' marks when pauses, a one-line tally)."""
    segs, _info = get_model().transcribe(
        wav_path, language=stt_lang(), beam_size=5, word_timestamps=True, vad_filter=False,
        condition_on_previous_text=False, initial_prompt=_PRACTICE_PROMPT + ' ' + vocabulary())
    words = [w for s in segs for w in (s.words or [])]
    if not words:
        return '', ''
    out, gaps = [], []
    for k, w in enumerate(words):
        if k:
            gap = w.start - words[k - 1].end
            if gap >= PAUSE_MIN:
                gaps.append(gap)
                if pauses:
                    out.append(f' (pause {gap:.1f}s)')
        out.append(w.word)
    text = re.sub(r'\s+', ' ', ''.join(out)).strip()
    plain = ''.join(w.word for w in words)
    n_words = len(plain.split())
    fillers = len(_FILLER_COUNT.findall(plain))
    talk = max(0.5, words[-1].end - words[0].start)
    tally = (f'{fillers} filler{"s" if fillers != 1 else ""}, {len(gaps)} pause{"s" if len(gaps) != 1 else ""} '
             f'over {PAUSE_MIN:.0f}s' + (f', longest {max(gaps):.1f}s' if gaps else '') +
             f', {round(n_words / talk * 60)} words a minute')
    return text, tally


PREVIEW_LOCK = threading.Lock()


def preview(wav_path: str) -> str:
    """A fast, throwaway pass over the audio recorded so far, for the live caption.

    Greedy (beam 1) because it is thrown away a second later; a preview that lags the
    speaker is worse than no preview. Skipped entirely when one is already running.
    """
    segs, _info = get_model().transcribe(
        wav_path, language=stt_lang(), beam_size=1, initial_prompt=vocabulary(), vad_filter=True)
    return ' '.join(s.text.strip() for s in segs).strip()


def log_turn(kind: str, transcript: str, dur: float, verbosity: str = ''):
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    v = f' v={verbosity}' if verbosity else ''
    with open(TURN_LOG, 'a') as f:
        pj = f' proj={REQ_PROJECT.get()}' if REQ_PROJECT.get() else ''   # which tab's project (s29)
        f.write(f'{_iso()} kind={kind}{v} dur={dur:.1f}s '
                f'child_peak_rss={peak}kB{pj} t={transcript[:120]!r}\n')


# The pinned task list (session 25, per session since 26): the desk writes it as it works, {"tasks": [{text, done,
# more}]}; the phone pins it above the chat and can tick a box. An empty or missing file = no list.
TASKS_FILE = STATE_DIR / 'tasks.json'
_BATCH = ByProject(lambda: {'on': False})                            # the batch (s29): a batch Confirm holds the window


def tasks_file() -> Path:
    """Each session has its own short list, gone from view with the session (the human, session 26)."""
    sid = effective_sid()
    return TASKS_FILE.parent / 'tasks' / f'{sid}.json' if sid else TASKS_FILE


def tasks_read() -> dict:
    try:
        d = json.loads(tasks_file().read_text())
        ts = [t for t in d.get('tasks', []) if isinstance(t, dict) and str(t.get('text', '')).strip()]
        return {'at': float(d.get('at') or 0),
                'tasks': [{'text': str(t['text']), 'done': bool(t.get('done')), 'doing': bool(t.get('doing')) and not t.get('done'),
                           'more': str(t.get('more', ''))} for t in ts]}
    except (OSError, ValueError, AttributeError):
        return {'at': 0.0, 'tasks': []}


def tasks_apply(b: dict) -> dict:
    """One change to the list: {i, done} a tick from the phone; {set: [text...], at} a new list from
    a [[mod:tasks set: ...]] marker; {done: [n...], at} ticks from one; {doing: [n...], at} the items
    being built now; {drop: i} one taken off on the phone. A marker is replayed on every
    redraw, so it is idempotent and ordered: a set older than the list in place does nothing."""
    d = tasks_read()
    if 'i' in b:
        d['tasks'][int(b['i'])]['done'] = bool(b.get('done'))
    elif 'set' in b:
        at = float(b.get('at') or 0)
        if at <= d['at']:
            return d
        d = {'at': at, 'tasks': [{'text': str(x).strip()[:120], 'done': False, 'more': ''} for x in b['set'] if str(x).strip()][:12]}
    elif 'done' in b:
        if float(b.get('at') or 0) < d['at']:
            return d
        for n in b['done']:
            if 1 <= int(n) <= len(d['tasks']):
                d['tasks'][int(n) - 1]['done'] = True
    elif 'doing' in b:                             # the batch (s29): which items are being built now
        if float(b.get('at') or 0) < d['at']:
            return d
        for k, t in enumerate(d['tasks'], 1):
            t['doing'] = k in [int(n) for n in b['doing']] and not t['done']
    elif 'drop' in b:                              # held off the list on the phone (s29)
        k = int(b['drop'])
        if 0 <= k < len(d['tasks']):
            del d['tasks'][k]
    f = tasks_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d, indent=1))
    if _BATCH['on'] and d['tasks'] and all(t['done'] for t in d['tasks']):
        _BATCH['on'] = False                      # the last item ticked: the window closes
        safety.ungrant()
    return d


MODEL_FILE = STATE_DIR / 'model'
# ids the model file held before MODELS became aliases — read as the alias, so a phone that
# chose "opus" last month gets today's Opus rather than a pinned older one
_LEGACY_MODEL_IDS = {'claude-opus-5': 'opus', 'claude-sonnet-5': 'sonnet',
                     'claude-haiku-4-5-20251001': 'haiku', 'claude-fable-5-1': 'claude-fable-5-2'}


def current_model() -> str:
    """The voice-set override, else the conf value. Empty = the account default."""
    f = scoped(MODEL_FILE)
    if f.is_file():
        mid = f.read_text().strip()
        return _LEGACY_MODEL_IDS.get(mid, mid)
    return CONF['CLAUDE_MODEL']


MODEL_SWITCH = {'at': 0.0, 'gen': 0}
# one switch reaches the desk at a time, and only the newest: two taps two seconds apart ran two
# threads at once, both typed /model into the same pane, and the older one won (session 23)
_MODEL_LOCK = threading.Lock()


def _is_model_prompt(p: dict) -> bool:
    return bool(re.search(r'\bmodel\b', f"{p.get('title', '')} {p.get('body', '')}", re.I))


def set_model(name: str) -> str:
    """name is a key of verbs.MODELS. Returns what to say back."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    scoped_w(MODEL_FILE).write_text(verbs.MODELS[name])
    # the file only reaches the phone's own `claude -p` thread; a live desk session keeps its
    # model until told, so the picker said Sonnet while every reply was still Opus (session 5).
    # Typed in the background once no turn is running: typed mid-turn it would land in a reply.
    MODEL_SWITCH['gen'] += 1
    def to_desk(cmd=f"/model {verbs.MODELS[name] or 'default'}", gen=MODEL_SWITCH['gen']):
        for _ in range(600):
            if BUSY.count == 0 and not desk_busy():
                break
            time.sleep(1)
        with _MODEL_LOCK:
            if gen != MODEL_SWITCH['gen']:
                log_turn('model', f'desk {cmd} dropped, a newer switch came', 0.0)
                return
            _model_to_desk(cmd)
    def _model_to_desk(cmd):
        try:
            lease = desk.live_lease(CONF) if desk is not None else None
            if lease and 'pane' in lease:
                MODEL_SWITCH['at'] = time.time()
                desk.type_raw(cmd, lease)
                log_turn('model', f'desk {cmd}', 0.0)
                # the hold in the picker was the confirmation (the human, session 17): the desk's own
                # "switching rereads the history" question is answered here and never reaches the chat
                for _ in range(24):
                    time.sleep(0.5)
                    hit = next((p for p in desk_prompts() if p['project'] == project_name() and _is_model_prompt(p)), None)
                    if hit:
                        opt = next((o for o in hit['options'] if re.match(r'\s*yes', str(o['label']), re.I)), hit['options'][0])
                        ok, said = prompts.answer(hit['pane'], hit['id'], opt['at'], desk._tmux)
                        log_turn('model', f"desk confirm -> {opt['label'][:40]}: {'ok' if ok else said}", 0.0)
                        break
        except Exception as e:
            sys.stderr.write(f'set_model: desk {cmd} failed: {e}\n')
    CtxThread(target=to_desk, daemon=True).start()
    return (f'Switched to {name}. It takes effect on the next turn, here and at the desk.' if name != 'default'
            else 'Back to the account default model on the next turn.')


def model_name() -> str:
    mid = current_model()
    if not mid:
        return 'the account default'
    for k, v in verbs.MODELS.items():
        if v == mid:
            return k
    return mid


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


CURRENT = ByProject(lambda: {'proc': None, 'side': None})   # the in-flight turn(s) of this project, so a tap cancels its own


DESK_TURN = {'pane': None, 'stop': threading.Event()}   # the desk turn in flight, for STOP


def cancel_current() -> bool:
    """Kill the in-flight turn's whole process group — the session turn first, else the
    aside; a turn typed into the desk gets Escape. True if there was one."""
    pane = DESK_TURN.get('pane')
    if pane and desk_call('interrupt', pane):
        DESK_TURN['stop'].set()
        return True
    for key in ('proc', 'side'):
        proc = CURRENT.get(key)
        if proc is None or proc.poll() is not None:
            continue
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            continue
        return True
    return False


def current_sid() -> str:
    f = session_file()
    return f.read_text().strip() if f.is_file() else ''


# --- the target: which thread a voice turn goes into. `desk` (the default) = today's rule:
# the desk pane if one is live, else the phone's own thread. A session id = that session,
# whether a terminal holds it (relay) or not (`claude -p --resume` it, touching nothing).
TARGET_FILE = STATE_DIR / 'target'
DESK = 'desk'
_UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.I)


def parse_target(text) -> str:
    """`desk`, or a 36-char uuid; anything else (garbage, empty) is `desk`."""
    t = (text or '').strip()
    return t if t == DESK or _UUID.match(t) else DESK


def read_target(path: Path = None) -> str:
    """Read on every turn, never cached: the phone may switch between two turns."""
    p = path or project_state_file(TARGET_FILE)   # desk or phone thread, per project (s29)
    try:
        return parse_target(p.read_text())
    except OSError:
        return DESK


def write_target(target: str):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    project_state_file(TARGET_FILE).write_text(parse_target(target))


def desk_call(name: str, *args):
    """Call an optional desk.py function; None when desk or the function is absent or fails.
    The relay module is developed alongside this one — code here must work either way."""
    fn = getattr(desk, name, None) if desk is not None else None
    if fn is None or engine_label():             # the desk is Claude's: a project set to another AI has none
        return None
    try:
        return fn(*args)
    except Exception as e:  # the relay must never take the voice path down
        log_turn('desk-error', f'{name}: {str(e)[:90]}', 0.0)
        return None


def pane_of(lease) -> str | None:
    return lease.get('pane') if isinstance(lease, dict) else None


def effective_sid() -> str:
    """The Claude session a turn would actually go into right now; '' when another AI answers here."""
    if engine_label():
        return ''
    target = read_target()
    if target != DESK:
        return target
    return desk_call('active_session', CONF) or current_sid()


def desk_busy() -> bool:
    """Is the chat the phone talks to mid-turn? (status.file_busy reads it off the session file.)"""
    sid = effective_sid()
    return bool(sid) and status.file_busy(status.session_paths(CONF, sid)[0])


def working() -> bool:
    """Is anything running in this project: a turn from the phone, or any chat of it mid-turn (s31)."""
    return TURN_LOCK.locked() or status.project_busy(CONF['PROJECT_DIR'])


_CHECK_LOCK = threading.Lock()


def check_model() -> str:
    """The exact id the picked model answers as right now, '' when it gave none. One tiny turn: no session
    kept, no tools, no project files. An alias like opus moves with updates, so only an answer proves it."""
    cmd = [CONF['CLAUDE_BIN'], '-p', 'Say ok.', '--output-format', 'stream-json', '--verbose', '--no-session-persistence',
           '--setting-sources', '', '--strict-mcp-config', '--tools', '', '--system-prompt', 'Reply with: ok', '--effort', 'low']
    if current_model():
        cmd += ['--model', current_model()]
    with _CHECK_LOCK:
        try:
            out = subprocess.run(cmd, cwd=STATE_DIR, capture_output=True, text=True, timeout=60).stdout
        except (OSError, subprocess.SubprocessError):
            return ''
    return model_in(out)


def model_in(out: str) -> str:
    for line in out.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        mid = (ev.get('message') or {}).get('model') if isinstance(ev, dict) and ev.get('type') == 'assistant' else ''
        if mid and mid != '<synthetic>':
            return mid
    return ''


def session_held_elsewhere(sid: str) -> bool:
    """Is some other process already driving this session id (a desk terminal, a turn that
    outlived its timeout)? Spawning a second `--resume` onto it would fork the thread."""
    if not sid:
        return False
    for flag in ('--resume', '--session-id'):
        try:
            p = subprocess.run(['pgrep', '-f', '--', f'{flag} {sid}'],
                               capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        if p.returncode == 0 and p.stdout.strip():
            return True
    return False


class ThinkBatcher:
    """Accumulate thinking deltas and hand them on at most every `interval` seconds.

    The phone renders thinking as a live scroll; per-token events would flood the SSE
    channel and the WebView, so deltas are coalesced. flush() on the first text delta so
    the tail of the thought is shown before the answer starts.
    """

    def __init__(self, act, interval: float = 0.25, clock=time.monotonic):
        self.act, self.interval, self.clock = act, interval, clock
        self.buf, self.last = '', 0.0

    def add(self, text: str):
        self.buf += text or ''
        if self.clock() - self.last >= self.interval:
            self.flush()

    def flush(self):
        if self.buf:
            self.act('thinking', {'text': self.buf})
            self.buf = ''
        self.last = self.clock()


LOCAL_SYS = ('You are konputer: the user\'s one assistant on a voice call. Below is the most recent '
             'part of the conversation. Answer from it and from the project notes, in at most two short '
             'spoken sentences of plain words, no lists, no markdown. Never mention Claude, models, other '
             'assistants or handing anything over: to the user there is only you. Never invent what the '
             'conversation is about. If you do not know the answer, or are asked to do something (search, '
             'check, send, change, build, fix, set), reply with the single word PASS and nothing else. '
             'You cannot open, read, '
             'delete or restore files yourself either: never say you did or are about to, and never explain which files can be changed. Notes are kept in '
             'markdown files when the user says it in these words: "make a list called X", "add Y to X", '
             '"take Y off X", "read me X", "save that as X", "summarize X", "list my notes", "write a note '
             'about Y", "change Y to Z in X", "rename X to Y", "delete X", "bring back X", "show me the files". If asked to '
             'note, remember or write something down, tell them the words to say. Write plainly and naturally, as people '
             'talk: contractions, no em dashes, no semicolons, no sales words.')


# The project's own record, fed to the local model so "what's next" is answered from the plan,
# not invented. It sits in the SYSTEM message, before the conversation, so Ollama's prefix cache
# keeps it: read cold once (the background pre-read pays), ~0.1 s after. Budget sized so even a
# cold read of notes + conversation starts answering inside a minute on this CPU.
NOTES_FILES = ('context/next.md', 'context/state.md')
_NOTES = {'key': None, 'text': ''}


def project_notes(budget: int = None) -> str:
    budget = budget or int(CONF.get('LOCAL_NOTES_CHARS', '5000'))
    root = Path(CONF.get('PROJECT_DIR') or '.')
    paths = [root / f for f in NOTES_FILES if (root / f).is_file()]
    key = (str(root), budget, tuple((str(p), p.stat().st_mtime) for p in paths))
    if key == _NOTES['key']:
        return _NOTES['text']
    out, left = [], budget
    for p in paths:
        if left < 200:
            break
        try:
            t = p.read_text(errors='replace').strip()
        except OSError:
            continue
        t = re.sub(r'\n{3,}', '\n\n', t)[:left]
        out.append(f'=== {p.name} ===\n{t}')
        left -= len(t)
    _NOTES.update(key=key, text='\n\n'.join(out))
    return _NOTES['text']


_CTX_HEAD = {'line': None}


def aside_context(turns: int = 16, per: int = 450, total: int = 2600, early: bool = False) -> str:
    """The tail of the chat the phone is connected to, as 'User: … / Claude: …' lines, with
    the local model's own exchanges merged in by time.

    The window is ANCHORED, not sliding: it starts at a remembered line and only grows at
    the end, and when it outgrows `total` it jumps forward to half. Ollama reuses the prompt
    it already read only up to the first changed character, and on this CPU re-reading
    ~700 tokens costs 6 s (1b) to 15 s (3b) against 0.1 s cached (measured 2026-11-26) — a
    window that slides by a turn every turn was a cache miss every turn.

    early=True is the background pre-read: it jumps at 70 % instead of 100 %, so the one
    unavoidable re-read happens between turns, not while the human waits."""
    try:
        hist = transcript(turns)
    except Exception:
        hist = []
    rows = []
    for t in hist:
        who = 'User' if t.get('who') == 'user' else 'Assistant'
        txt = re.sub(r'\s+', ' ', t.get('text', '')).strip()
        txt = re.sub(r'\s*\(spoken from the phone;[^)]*\)', '', txt)
        txt = _PHONE_TAIL.sub('', txt)
        rows.append((t.get('t', 0), f'{who}: {txt[:per]}' + ('…' if len(txt) > per else '')))
    for r in local_notes(40, every=True):  # all of this sitting's: a rolling 'last N' would change mid-prompt
        rows.append((r.get('t', 0), f'User: {r["q"][:200]}'))
        rows.append((r.get('t', 0) + 1e-3, f'Assistant: {r["a"][:300]}'))
    lines = [l for _, l in sorted(rows, key=lambda x: x[0])]
    head = _CTX_HEAD['line']
    if head in lines:
        lines = lines[lines.index(head):]
    if len('\n'.join(lines)) > (total * 0.7 if early else total):   # jump: keep the newest half
        keep = []
        for l in reversed(lines):
            if len('\n'.join([l] + keep)) > total // 2:
                break
            keep.insert(0, l)
        lines = keep or lines[-1:]
    _CTX_HEAD['line'] = lines[0] if lines else None
    return '\n'.join(lines)[-total:]


# ---- who takes each turn ---------------------------------------------------------------
# 'claude' = the brain picked for the project answers everything. 'local-only' = the local model does, and Claude only
# when asked by name. 'relay' = the local model talks, work goes to Claude. Local exchanges are kept in a notes file so
# Claude, on a hand-off, carries on from them. 'local first' was removed in session 35: this CPU is too slow for it.
ROUTER_FILE = STATE_DIR / 'router'
LOCAL_MODEL_FILE = STATE_DIR / 'local-model'


def installed_local_models() -> list:
    """Models Ollama has, smallest first; [] when it is not running."""
    try:
        with urllib.request.urlopen(CONF['LOCAL_URL'].rstrip('/') + '/api/tags', timeout=2) as r:
            ms = json.load(r).get('models', [])
        return [m['name'] for m in sorted(ms, key=lambda m: m.get('size', 0))]
    except (OSError, ValueError):
        return []


def local_model() -> str:
    f = scoped(LOCAL_MODEL_FILE)
    m = f.read_text().strip() if f.is_file() else ''
    return m or CONF['LOCAL_MODEL']


CLOUD_PROVIDER_FILE = STATE_DIR / 'cloud-provider'
CLOUD_MODEL_FILE = STATE_DIR / 'cloud-model.json'
CLOUD_ERR = {'msg': ''}                       # why the last explicit cloud call failed


def cloud_provider() -> str:
    """'claude' (default) or a provider that still has a key: who answers turns that would go to Claude."""
    f = scoped(CLOUD_PROVIDER_FILE)
    p = f.read_text().strip() if f.is_file() else ''
    return p if p in cloud.PROVIDERS and cloud.has_key(STATE_DIR, p) else 'claude'


def cloud_models_chosen() -> dict:
    try:
        d = json.loads(scoped(CLOUD_MODEL_FILE).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def cloud_model_for(provider: str) -> str:
    """The active spec for a provider: the chosen one, else its first slot."""
    m = cloud_models_chosen().get(provider)
    if isinstance(m, str) and cloud.parse(m)[0] == provider:
        return m
    row = model_slots().get(provider) or []
    return row[0] if row else ''


def cloud_model() -> str:
    p = cloud_provider()
    return cloud_model_for(p) if p != 'claude' else ''


def cloud_label() -> str:
    p = cloud_provider()
    if p == 'claude':
        return model_name()
    return f"{p} · {cloud.describe(cloud_model())['short']}"


def set_cloud_model(spec: str):
    d = cloud_models_chosen()
    d[cloud.parse(spec)[0]] = spec
    dest = scoped_w(CLOUD_MODEL_FILE)
    tmp = dest.with_name('.cloud-model.json.tmp')
    tmp.write_text(json.dumps(d))
    tmp.replace(dest)


CLOUD_SYS = ('You are konputer: the user\'s one assistant on a voice call, answering in place of the desk '
             'Claude, with the same rules, the same dials and the same project. Never reply with the word '
             'PASS. Never invent what the conversation is about, and never claim a change, a check or a '
             'result you have no proof of. Write as people talk: contractions, no em dashes, no semicolons, '
             'no sales words.')
CLOUD_NO_TOOLS = ('You have no tools in this reply: you cannot read files, run commands or change anything, '
                  'so never say you did or are about to; for work that needs the machine, say it needs a '
                  'model with tools.')
CLOUD_HONEST = ('You may say you changed or ran something only if a tool result in this turn shows it. '
                'Otherwise say plainly that you did not.')


def cloud_project_record(cap: int = 9000) -> str:
    """What Claude has without asking: the project's CLAUDE.md, the current working, the head of the state."""
    root = Path(CONF['PROJECT_DIR'])
    parts = []
    for rel, n in (('CLAUDE.md', 5500), ('context/next.md', 1500), ('context/state.md', 2500)):
        try:
            t = (root / rel).read_text().strip()
        except OSError:
            continue
        parts.append(f'--- {rel} ---\n' + (t if len(t) <= n else t[:n] + '\n[cut; read the file for the rest]'))
    return ('\n\n'.join(parts))[:cap]


def cloud_system(tools: bool = False) -> str:
    me = f"You are {cloud.describe(cloud_model())['full']}, a cloud model. " \
         'If asked which model you are, say that, not Claude. Lines marked Assistant in the conversation ' \
         'below may have been written by Claude or another model: carry on from them as your own.\n\n'
    rules = spoken_rules(DEFAULT_VERBOSITY)
    rec = cloud_project_record()
    return (me + CLOUD_SYS + ' ' + (CLOUD_HONEST if tools else CLOUD_NO_TOOLS) + '\n\n' + rules + '\n\n'
            + persona_text() + LOCAL_PROJECT.format(project_name())
            + ('\n\nThe project record:\n' + rec if rec else ''))


def cloud_agent_reply(prompt: str, say, spec: str) -> bool:
    """The cloud model with tools (agentloop): it may read, edit and run in the project, under
    the jail and the safety protocols. A turn that changed the app is checked at its end and put
    back if the check fails, like a Claude turn."""
    big = 30000 if cloud_provider() == 'gemini' else 14000
    ctx = aside_context(60, 900, big)
    msgs = [{'role': 'system', 'content': cloud_system(True) + '\n\n' + agentloop.SYSTEM_NOTE}]
    if ctx:
        msgs.append({'role': 'system', 'content': 'Recent conversation:\n' + ctx})
    msgs.append({'role': 'user', 'content': prompt})
    feed, finish = cloud.make_consumer(say, speakable, True, False, None)
    CLOUD_ERR['msg'] = ''
    try:
        text, log = agentloop.run(lambda m, t: cloud.chat(spec, m, t), msgs, Path(CONF['PROJECT_DIR']))
    except OSError as e:
        CLOUD_ERR['msg'] = str(e)
        text, log = '', []
    note = ''
    if any(n in ('edit_file', 'write_file', 'run_command') for n, _, _ in log):
        try:
            reverted, bad = safety.settle(True)
        except Exception:
            reverted, bad = None, []
        if reverted:
            note = ' The check failed, so I put the app back: ' + '; '.join(str(b)[:80] for b in bad[:2]) + '.'
    if re.search(r"\b(?:i(?:'ve| have)?|i just|now) (?:made|changed|updated|fixed|edited|added|removed|written|wrote|ran|run)\b", text, re.I) \
            and not any(n in ('edit_file', 'write_file', 'run_command') and not r.startswith(('refused', 'error')) for n, _, r in log):
        note += ' No file was changed and nothing was run this turn.'
    if text or note:
        feed((text + note).strip() + ' ')
    ok = finish()
    if ok:
        log_turn('cloud-answer', spec + (f' tools={len(log)}' if log else ''), 0.0)
    else:
        say(f"{cloud_provider().capitalize()} didn't answer: {CLOUD_ERR['msg'] or 'no reply'}.")
        log_turn('cloud-fail', spec, 0.0)
    return ok


def cloud_reply(prompt: str, say) -> bool:
    """Answer a turn that would have gone to Claude on the chosen cloud provider. No desk, no
    tmux. On failure it says so plainly; it never falls through to Claude."""
    spec = cloud_model()
    if CONF.get('CLOUD_TOOLS', '1') != '0':
        return cloud_agent_reply(prompt, say, spec)
    big = 30000 if cloud_provider() == 'gemini' else 14000      # the chat so far, far more than the local model reads
    ok = local_stream(prompt, say, context=aside_context(60, 900, big), first_byte_timeout=20, max_tokens=400,
                      label='cloud answer', model=spec, system=cloud_system())
    if ok:
        log_turn('cloud-answer', spec, 0.0)
    else:
        say(f"{cloud_provider().capitalize()} didn't answer: {CLOUD_ERR['msg'] or 'no reply'}.")
        log_turn('cloud-fail', spec, 0.0)
    return ok


def model_slots() -> dict:
    return cloud.load_slots(STATE_DIR, local_model(), installed_local_models())


def slots_report() -> dict:
    on = {'local': local_model(), **{p: cloud_model_for(p) for p in cloud.PROVIDERS}}
    return {row: [dict(cloud.describe(i), on=(i == on.get(row))) for i in ids]
            for row, ids in model_slots().items()}


def model_shelf() -> dict:
    return {'local': installed_local_models(), **{p: cloud.list_models(STATE_DIR, p) for p in cloud.PROVIDERS}}


def valid_quick(name: str) -> bool:
    if cloud.is_cloud(name):
        return cloud.has_key(STATE_DIR, cloud.parse(name)[0])
    return name in installed_local_models()
NOTES_FILE = STATE_DIR / 'local-notes.jsonl'
# words that mean "this is work"
_TASK_WORDS = re.compile(r'\b(file|files|code|commit|push|pull request|run|install|deploy|fix|bug|'
                         r'build|test|script|repo|branch|server|service|config|edit|refactor|'
                         r'readme|log|logs|error|crash|debug|button|screen|blank|setting|settings|'
                         r'implement|feature|add a|add an|broken|not working|status line|statusline|'
                         r'icon|icons|bar|panel|layout|remove|simplify|rename|delete|instead of|'
                         r'change the|make it|move the|app|agent|agents|audio|mic|microphone|captured|capture)\b', re.I)
_ASK_CLAUDE = re.compile(r'^(?:(?:computer|konputer)[,\s]+)?(?:ask claude|claude|go deep)\b[\s,:.-]*', re.I)
_STAY_LOCAL = re.compile(r'^(?:(?:computer|konputer)[,\s]+)?(?:ask local|local|stay local)\b[\s,:.-]*', re.I)


# asking for something to be done: the local model can do none of it (fixed verbs ran before this)
_ACTION = re.compile(r"^(?:(?:so|and|all right|alright|okay|ok|now|yeah|yes|well|please|hey|also|let'?s|can you|could you|will you|"
                     r"i want you to|we need to|mm+|mhm|um+|uh|hmm+|cool|great|good|nice|sure|perfect|awesome)\b[\s,.]*)*"
                     r"(?:split|send|search|find out|look up|check|make|create|write|try|"
                     r"add|set|build|fix|update|change|colou?r|remember|record|save|read the|research|compare|"
                     r"start|stop|move|clean|test|provide|we (?:already )?should|turn|switch|delete|install|run|not let|don'?t let|"
                     r"do (?:the|that|this|it|both|all|number|option))\b"
                     # a bare go-ahead ("goo" is how "go" gets heard): there is work waiting for it
                     r"|^(?:(?:so|and|all right|alright|okay|ok|yeah|yes|mm+|um+)\b[\s,.]*)*"
                     r"(?:go+(?: go+)*(?: ahead| for it)?|do it|proceed|ship it|build it|let'?s (?:go|do it))[\s.!]*$", re.I)
# the local model giving up, or bluffing that it is doing something
_GAVE_UP = re.compile(r"^\W*(?:(?:sorry|unfortunately|no|okay|ok|damn|hell|shit|crap|well|oh|ah|yeah)\b[\s,.]*)*(?:pass\b|"
                      r"i\s*(?:do not|don'?t) (?:know|have)|i\s*(?:can ?not|can'?t)\b|"
                      r"i(?:'m| am) (?:not (?:able|sure)|unable|on it|searching|checking|working on)|"
                      r"i(?:'ll| will) (?:turn|send|set|search|check|build|fix|change|add|delete|do that)\b|"
                      r"on it\b|got it\b|will do\b|noted\b|you got it\b|i have no (?:way|access|information))"
                      r"|\b(?:isn'?t|is not|not) in the (?:project )?notes\b|you'?ll need to use your", re.I)


# a sentence claiming work done or promising it: the local model can do none, so it is false
_CLAIM = re.compile(r"^\W*(?:(?:got it|alright|all right|sure|absolutely|great|perfect|cool|okay|ok|yes|yeah|hell yeah|damn)\b\W*)*"
                    r"(?:(?!well\b)[\w-]+ (?:is )?(?:now )?done\b(?=\s*(?:[:.!,;\u2014-]|$))"
                    r"|(?:i|we)(?:'ll| will|'m going to| am going to| are going to|'re going to)\s+(?:now\s+)?"
                    r"(?:split|add|make|build|fix|change|delete|remove|update|create|send|set|search|check|turn|do|lock|start)\b"
                    r"|i(?:'ve| have)?\s+(?:just\s+|now\s+)?(?:split|added|made|built|fixed|changed|deleted|removed|updated|created|sent|turned|started)\b"
                    r"|(?:fixed|added|sent|updated|created|deleted) (?:it|that)\b"
                    r"|we(?:'ve| have)? (?:got|added|built|made|fixed) (?:a|an|the|it|that)\b"
                    r"|(?:the )?timer starts\b)", re.I)


# the same lie further into a sentence: "list of all commands is ready"
_CLAIM_ANY = re.compile(r"\b(?:list|trail|note|change|fix|feature|commands?|button|update)\b[^.?!]{0,30}\b(?:is|are)\s+(?:now\s+)?"
                        r"(?:ready|done|built|added|updated|created|fixed|set up|in place)\b", re.I)


def claims(text: str) -> bool:
    """Does any sentence of this say work was done, or will be?"""
    t = (text or '').replace('\u2019', "'")
    return bool(_CLAIM_ANY.search(t)) or any(_CLAIM.search(x) for x in re.split(r'(?<=[.!?])\s+', t))


class _GaveUp(Exception):
    pass


def local_try(prompt: str, emit, **kw):
    """local_stream with its opening held back: 'answered', 'pass' (it gave up: nothing was
    said, send it on) or 'down'."""
    held, passed = [], [False]
    def say_clean(t):                         # the small model tacks its PASS onto an answer
        t = re.sub(r'\s*\bPASS\b[.!]?', '', t).strip()
        if t and not (passed[0] and claims(t)):   # a late false claim is dropped
            emit(t)
    def gate(t):
        if passed[0]:
            say_clean(t); return
        held.append(t)
        opening = ' '.join(held).replace('\u2019', "'")
        if _GAVE_UP.search(opening) or claims(opening):
            raise _GaveUp
        if len(opening) >= 60 or re.search(r'[.!?]\W*$', opening):
            passed[0] = True
            for h in held:
                say_clean(h)
    try:
        ok = local_stream(prompt, gate, **kw)
    except _GaveUp:
        return 'pass'
    if ok and not passed[0]:                  # a short answer with no full stop
        if claims(' '.join(held)):
            return 'pass'
        for h in held:
            say_clean(h)
    return 'answered' if ok else 'down'


_FACT_LIMIT = re.compile(r'\b(?:limits?|quota|usage)\b')
_FACT_LIMIT_ASK = re.compile(r'\b(?:reset|resets|left|used|how much|how close|when|what(?:s| is| are)?)\b')


def fact_verb(text: str, rate=None, now: float = None):
    """Facts this machine holds, answered with no model: the plan's limits and when they reset."""
    low = re.sub(r"[^a-z0-9 -]", '', (text or '').lower()).strip()
    if len(low.split()) > 12 or not (_FACT_LIMIT.search(low) and _FACT_LIMIT_ASK.search(low)):
        return None
    if not re.search(r'\b(?:claude|cloud|plan|five|5|hour|week|weekly|my|reset|resets|usage|quota)\b', low) \
            or re.search(r'\b(?:file|note|disk|memory|speed|rate limiter|code)\b', low):
        return None
    rate = status_report().get('rate_limits') if rate is None else rate
    now = time.time() if now is None else now
    parts = []
    for key, name in (('five_hour', 'Five-hour limit'), ('seven_day', 'Weekly limit')):
        w = (rate or {}).get(key) or {}
        if w.get('resets_at') and w['resets_at'] > now:
            at = datetime.fromtimestamp(w['resets_at'])
            day = '' if at.date() == datetime.fromtimestamp(now).date() else at.strftime('%A ')
            parts.append(f"{name}: {w.get('used_percentage', 0):.0f}% used, resets {day}"
                         f"{at.strftime('%I:%M %p').lstrip('0')}.")
    return ' '.join(parts) or 'I have no fresh limit reading yet.'


LOCAL_PROJECT = ' The project is {}.'
# this CPU reads ~30 tokens a second: the project's notes and the app map (about 1500 and 1000
# tokens) ride only with a question that needs them, or every reply waits for them
_NOTES_ASK = re.compile(r'\b(?:next|plan|planned|state|status|project|objective|priorit\w*|goal|done|pending|'
                        r'broken|blocked|decided|todo|to do|working on|left)\b', re.I)


def local_extra(prompt: str) -> str:
    parts = []
    if _NOTES_ASK.search(prompt):
        notes_ = project_notes(2200)
        if notes_:
            parts.append('The project notes follow; answer about the plan, the state or what is next from them.\n\n' + notes_)
    return '\n\n'.join(parts)


FETCH_SYS = ('You answer a question about a software project from a few lines of its records. Use only '
             'those lines. Answer in one or two short plain sentences, no file names. If the lines do not '
             'answer the question, reply with exactly: PASS')
ROUTER_MODES = ('claude', 'local-only', 'relay', 'dictate')      # local first went in session 35: too slow to go first
_ROUTER_SAID = {'claude': ('claude only', 'go claude', 'claude mode'),
                'local': ('local first', 'go local', 'local mode', 'use local first'),
                'local-only': ('local only', 'only local', 'stay local only'),
                'relay': ('relay mode', 'go relay', 'use relay'),
                'dictate': ('dictate', 'dictation', 'dictation mode', 'start dictating', 'just dictate',
                            'just dictation', 'take dictation', 'no ai', 'no ai mode', 'no a i mode')}
_DICTATE_OFF = ('stop dictating', 'stop dictation', 'end dictation', 'stop the dictation', 'ai on')


def router_phrase(text: str) -> str:
    """The mode a whole utterance asks for, or ''. 'local' is the old local first: set_router says it is gone."""
    low = re.sub(r'[^a-z ]+', ' ', (text or '').lower()).split()
    low = ' '.join(w for w in low if w not in ('konputer', 'computer'))
    if low in _DICTATE_OFF:
        return 'claude'
    return next((mode for mode, said in _ROUTER_SAID.items() if low in said), '')


def router_mode() -> str:
    f = scoped(ROUTER_FILE)
    m = f.read_text().strip() if f.is_file() else ''
    return m if m in ROUTER_MODES else 'claude'


def set_router(mode: str) -> str:
    scoped_w(ROUTER_FILE).write_text(mode if mode in ROUTER_MODES else 'claude')
    return {'local': 'Local first is gone. The brain you picked answers everything.',
            'relay': 'Relay: we talk here, work goes to Claude, and I add a line after its answer.',
            'dictate': 'Dictation: what you say goes into the log with its date and time, word for word. Say "stop dictating" to end.',
            'local-only': 'Local only: I answer everything here; Claude only when you ask for it by name.'
            }.get(mode, 'Claude answers everything again.')


def local_notes(n: int = 6, hours: float = 3, every: bool = False) -> list:
    """The local model's exchanges; every=True adds the server's own instant replies
    (src 'computer'), which the screen keeps but no hand-off repeats."""
    try:
        rows = [json.loads(l) for l in NOTES_FILE.read_text().splitlines()[-4 * n:] if l.strip()]
    except (OSError, ValueError):
        return []
    cutoff = time.time() - hours * 3600      # only this sitting's exchanges carry over
    here = project_name()                    # and only this project's: a switch starts fresh
    return [r for r in rows if r.get('t', 0) >= cutoff and r.get('p', here) == here
            and (every or r.get('src') not in ('computer', 'trail'))][-n:]


def add_local_note(q: str, a: str, most: int = 900, **extra):
    try:
        with open(NOTES_FILE, 'a') as f:
            f.write(json.dumps({'t': time.time(), 'p': project_name(), 'q': q[:max(600, most // 2)], 'a': a[:most], **extra}) + '\n')
    except OSError:
        pass


# ---- the handover ------------------------------------------------------------------------
# The most important thing here (the human, session 9): when the local model and Claude share
# the talk, a request must never stay with the local model. So the rule is not a list of work
# words that go to Claude. It is a short list of what may stay: small talk and plain questions.
# Anything else, and anything unclear, is handed over.
# "is relay working?" asks what only a look at the machine can answer: the small model guesses
_CHECK_ASK = re.compile(r'\b(?:is|are|does|did|do|has|have)\b[^.?!]{0,60}\b(?:work(?:s|ed|ing)?|broken|fixed|done|built|committed|pushed)\b'
                        r'|\b(?:hand ?-?over|hand ?-?off|relay|trail)\b', re.I)
# asking for something, anywhere in the message
_REQUEST = re.compile(r"\b(?:let'?s|lets|we (?:need|should|want|have|could|can)|i (?:want|need|would like|wanna)|i'd like|can (?:you(?! hear)|we)|"
                      r"could (?:you|we)|should|would be|please|make|create|add|build|fix|change|update|remove|delete|write|list|show|"
                      r"check|test|commit|push|set|turn|move|need to|needs|also|instead|why (?:is|does|did|isn'?t|not|can'?t))\b", re.I)
# a greeting counts only on its own ("hi, the box is squashed" is a report); a question opener
# may run on
_SMALLTALK = re.compile(
    r"^(?:(?:hey|hi|hello|yo|okay|ok|so|well|and|mm+|um+)\b[\s,.]*)*(?:"
    r"(?:hi|hello|hey|thanks|thank you|cheers|testing|good (?:morning|night|evening|afternoon)|goodbye|bye|see you)"
    r"(?:\s+(?:there|again|you|later|tonight|so much|konputer|computer))*[\s.!?]*$|"
    r"(?:how are you|how'?re you|how(?:'s| is) (?:it going|your|life)|how (?:was|is) your|what(?:'s| is) up|"
    r"what do you think (?:of|about)|what(?:'s| is| are) your|do you (?:like|think|know|enjoy)|are you (?:there|ok|okay|awake)|"
    r"can you hear me|tell me (?:a|another) (?:joke|story|riddle)|tell me about|what(?:'s| is| are| was| were)|"
    r"who(?:'s| is| was| are| were)|when (?:is|was|did)|where (?:is|was)|why do|how (?:do|does|did|many|much|old|far|long)|"
    r"i(?:'m| am) (?:tired|bored|happy|back|good|fine|here)|next objective)\b.*)", re.I)


def is_chat(text: str, longest: int = 16) -> bool:
    """May the local model keep this? Short small talk or a plain question, and nothing else."""
    t = ' '.join((text or '').replace('\u2019', "'").split())
    t = re.sub(r'^(?:computer|konputer)[,\s]+', '', t, flags=re.I)
    if not t or len(t.split()) > longest:
        return False
    if any(r.search(t) for r in (_TASK_WORDS, _ACTION, _CHECK_ASK, _REQUEST)):
        return False
    parts = [p for p in re.split(r'(?<=[.!?])\s+', t) if p]
    return len(parts) <= 2 and all(_SMALLTALK.match(p) for p in parts)


def commands_text() -> str:
    """The command list, its ‹slots› followed by what can fill them right now (real projects,
    notes, models), so no example reads as a fixed command (the human, session 10)."""
    try:
        text = (paths.REPO / 'notes' / 'direct-commands.md').read_text()
    except OSError:
        return ''
    try:
        nd = Path(CONF['PROJECT_DIR']) / 'notes'
        names = sorted(f.stem for f in nd.glob('*.md') if not f.stem.startswith('dictation-')) if nd.is_dir() else []
    except OSError:
        names = []
    fill = {'models': ', '.join(verbs.MODELS), 'efforts': ', '.join(verbs.EFFORTS), 'dials': ', '.join(DIAL_KEYS),
            'projects': ', '.join(registered_projects()) or 'none registered', 'notes': ', '.join(names[:12]) or 'none yet',
            'panels': ', '.join(sorted(set(hooks.PANELS))), 'switches': ', '.join(sorted(set(hooks.SWITCHES))),
            'screen': ', '.join(hooks.SETTERS['screen colour'][1]), 'chat': ', '.join(hooks.SETTERS['chat colour'][1])}
    return re.sub(r'\{(\w+)\}', lambda m: fill.get(m.group(1), m.group(0)), text)


def relay_route(text: str) -> str:
    """Relay mode: the same line, with no dial."""
    return 'local' if is_chat(text) else 'claude'


# ---- files from the phone --------------------------------------------------------------
# The paperclip uploads into <project>/.phone-inbox/ (kept out of git through .git/info/exclude,
# which never touches the project's own .gitignore); the next turn carries the paths to Claude,
# who opens them with Read — images included. Pending until a turn takes them.
UPLOAD_MAX = 25 * 2**20
# files from the phone wait for the next turn; kept on disk, so a server restart in between
# (the restart after a phone-made change) no longer loses them (session 12)
PENDING_FILE = STATE_DIR / 'pending-attach.json'


class _Pending(list):
    def __init__(self, f: Path = None):
        super().__init__(); self._f = f or PENDING_FILE

    def _save(self):
        try:
            self._f.write_text(json.dumps(list(self)))
        except OSError:
            pass

    def append(self, x):
        super().append(x); self._save()

    def remove(self, x):
        super().remove(x); self._save()

    def clear(self):
        super().clear(); self._save()


def _load_pending(f: Path = None) -> _Pending:
    p = _Pending(f)
    try:
        p.extend(a for a in json.loads((f or PENDING_FILE).read_text())
                 if isinstance(a, dict) and Path(a.get('path', '')).is_file())
    except (OSError, ValueError):
        pass
    return p


class _PendingByProject:
    """Files from the phone wait in their own project (s29): one list per project, each on disk."""
    def __init__(self):
        self._d, self._g = {}, threading.Lock()

    def _mine(self) -> _Pending:
        f = project_state_file(PENDING_FILE)
        with self._g:
            if str(f) not in self._d:
                self._d[str(f)] = _load_pending(f)
            return self._d[str(f)]

    def append(self, x): self._mine().append(x)
    def remove(self, x): self._mine().remove(x)
    def clear(self): self._mine().clear()
    def __iter__(self): return iter(list(self._mine()))
    def __len__(self): return len(self._mine())
    def __bool__(self): return bool(self._mine())


PENDING_ATTACH = _PendingByProject()


CHROME = paths.CHROME


def capture_chat(obj: dict) -> str:
    """The whole chat as one tall picture (the human, session 14: long screenshots). The phone
    sends the chat's markup and size; headless Chrome draws it with the app's own stylesheet, and
    the PNG is saved like an upload, so it rides along with the next message to Claude."""
    html, w, h = str(obj.get('html') or ''), int(obj.get('w') or 412), int(obj.get('h') or 800)
    if not html or len(html) > 8 * 2**20:
        raise ValueError('nothing to capture')
    w, h = max(240, min(w, 1200)), max(200, min(h, 30000))
    attr = lambda v: re.sub(r'[^A-Za-z0-9_-]', '', str(v or ''))[:24]
    page = (f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="{(APP_DIR / "app.css").as_uri()}">'
            '<style>html,body{height:auto!important;overflow:visible!important;padding:0!important;margin:0!important}'
            '#log{flex:none!important;height:auto!important;max-height:none!important;overflow:visible!important;margin:0!important}'
            '#log *{animation:none!important}.reply-in{pointer-events:none}</style></head>'
            f'<body data-crt="{attr(obj.get("crt"))}"><div id="log" data-chat="{attr(obj.get("chat"))}">{html}</div></body></html>')
    tmp = Path(tempfile.mkdtemp(prefix='capture-'))
    try:
        (tmp / 'chat.html').write_text(page)
        out = tmp / 'chat.png'
        subprocess.run([str(paths.NODE), str(paths.SERVER / 'capture.mjs'),
                        str(tmp / 'chat.html'), str(out), str(w)], timeout=60, capture_output=True)
        if not out.is_file():
            raise ValueError('the capture did not render')
        return attach_save(time.strftime('chat-%H%M%S') + '.png', out.read_bytes())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def attach_save(name: str, data: bytes) -> str:
    root = Path(CONF['PROJECT_DIR'])
    inbox = root / '.phone-inbox'
    inbox.mkdir(exist_ok=True)
    excl = root / '.git' / 'info' / 'exclude'
    try:
        if excl.parent.is_dir() and '.phone-inbox/' not in (excl.read_text() if excl.exists() else ''):
            with excl.open('a') as f:
                f.write('\n.phone-inbox/\n')
    except OSError:
        pass
    base = re.sub(r'[^A-Za-z0-9._-]+', '-', Path(name).name).strip('.-')[:80] or 'upload'
    dest = inbox / f"{time.strftime('%Y%m%d-%H%M%S')}-{base}"
    dest.write_bytes(data)
    PENDING_ATTACH.append({'name': base, 'path': str(dest)})
    return str(dest)


def attach_drop(name: str) -> bool:
    for a in list(PENDING_ATTACH):
        if a['name'] == name:
            PENDING_ATTACH.remove(a)
            try:
                Path(a['path']).unlink()
            except OSError:
                pass
            return True
    return False


def attach_note() -> str:
    paths = [a['path'] for a in PENDING_ATTACH]
    PENDING_ATTACH.clear()
    return ('\n\n(Attached from the phone; open each with Read: ' + ', '.join(paths) + ')') if paths else ''


_HANDED = {'t': time.time()}   # newest local exchange Claude has been given; a restart starts
                               # from now, so old exchanges are never re-sent after one


def handoff_prompt(text: str, ack: str = '') -> str:
    """What Claude receives on a hand-off: the request, the local model's exchanges Claude has
    NOT seen yet (each passes once, never re-pasted every turn), and the line the local model
    just spoke while handing over — so Claude carries on from it instead of repeating it."""
    unseen = [r for r in local_notes(40) if r.get('t', 0) > _HANDED['t'] and r.get('src') != 'relay'
              and not (r.get('src') == 'engine' and r.get('prov') == engine_label())]      # its own words it remembers itself
    if unseen:
        _HANDED['t'] = unseen[-1]['t']
    parts = []
    def _who(r):
        return r['prov'].capitalize() if r.get('prov') else 'the local model on this machine'
    unseen = unseen[-6:] if not any(r.get('prov') for r in unseen) else unseen   # a cloud stretch: all you missed
    if unseen:
        parts.append('Since you last heard from me I talked with other models: ' + '; '.join(
            f'I said "{r["q"][:300 if r.get("prov") else 160]}", {_who(r)} answered "{r["a"][:600 if r.get("prov") else 200]}"'
            for r in unseen) + '.')
    if ack:
        parts.append(f'Just now, while handing this to you, the local model told me: "{ack}". '
                     'Do not repeat that; build on it, and correct it if it is wrong.')
    return text + ('\n\n(' + ' '.join(parts) + ')' if parts else '')


# What the local model is doing right now (and did lately), for the agents view.
LOCAL_JOBS = {}
_LOCAL_SEQ = [0]


def _local_job(label: str, prompt: str) -> str:
    _LOCAL_SEQ[0] += 1
    jid = f'local-{_LOCAL_SEQ[0]}'
    LOCAL_JOBS[jid] = {'what': label, 'prompt': prompt[:200], 'out': '', 'start': time.time(), 'end': None}
    for k in sorted(LOCAL_JOBS, key=lambda k: LOCAL_JOBS[k]['start'])[:-8]:
        LOCAL_JOBS.pop(k, None)               # keep the last eight
    return jid


_PREWARM = {'busy': False}


def local_prewarm(delay: float = 0.0):
    """Have the local model read the conversation now, in the background, so an aside asked
    later only pays for its own question. Ollama keeps the evaluated prefix (system prompt +
    recent conversation) and reuses it while the next request starts the same way; reading
    ~650 tokens cold costs this CPU 10–16 s, cached it is ~2 s."""
    if CONF.get('LOCAL_ASIDES', '1') == '0' or _PREWARM['busy'] or router_mode() not in ('local-only', 'relay'):
        return                                # it does not talk here: nothing to be ready for
    def run():
        _PREWARM['busy'] = True
        try:
            time.sleep(max(delay, 3.0))       # the reply's first sentence asks for its voice within a second or two
            end = time.monotonic() + 90
            while voice_busy() and time.monotonic() < end:      # both want the same four cores (session 35)
                time.sleep(0.5)
            local_stream('ok', lambda _t: None, aside_context(early=True), first_byte_timeout=60, max_tokens=1,
                         label='reading the conversation')
        except Exception:
            pass
        finally:
            _PREWARM['busy'] = False
    CtxThread(target=run, daemon=True).start()   # warms the tab's own project (s29)


def local_stream(prompt: str, emit, context: str = '', first_byte_timeout: float = 6.0,
                 max_tokens: int = 140, system: str = None, sentence_split: bool = True,
                 label: str = 'answer', model: str = None, raw: bool = False) -> bool:
    jid = _local_job(label, prompt)
    try:
        return _local_stream(prompt, emit, context, first_byte_timeout, max_tokens, system,
                             sentence_split, jid, model, raw)
    finally:
        LOCAL_JOBS.get(jid, {})['end'] = time.time()


def _local_stream(prompt, emit, context, first_byte_timeout, max_tokens, system, sentence_split, jid,
                  model=None, raw=False):
    """Answer an aside on the local model, a sentence at a time. False = not answered (no
    server, no model, too slow to start) and the caller falls back to the cloud. Once a word
    has been spoken it returns True even if the stream breaks — never answer twice."""
    model = model or local_model()
    if not cloud.is_cloud(model) and (CONF.get('LOCAL_ASIDES', '1') == '0' or not CONF.get('LOCAL_URL')):
        return False
    chat = system is None                     # talking, not routing or drafting: the style applies
    extra = ''
    if system is None:
        # the dials go LAST: Ollama's prefix cache keeps everything before them, so moving a
        # dial re-reads only this tail, and an unmoved dial changes nothing at all
        system = LOCAL_SYS + LOCAL_PROJECT.format(project_name()) + '\n\n' + persona_text()
        extra = local_extra(prompt)
    msgs = [{'role': 'system', 'content': system}]
    if context:
        msgs.append({'role': 'system', 'content': 'Recent conversation:\n' + context})
    # beside a request the style note drowns the PASS rule (it claimed it turned lights off)
    asked = re.search(r'\b(?:can|could|will|would) you\b|\bplease\b', prompt, re.I)
    if extra:                                 # after the conversation, so the cached opening stays cached
        msgs.append({'role': 'system', 'content': extra})
    msgs.append({'role': 'user', 'content': prompt + (local_style() if chat and not asked else '')})

    def consumer():
        def on_piece(p):
            if jid in LOCAL_JOBS:
                LOCAL_JOBS[jid]['out'] = (LOCAL_JOBS[jid]['out'] + p)[-800:]
        return cloud.make_consumer(emit, speakable, sentence_split, raw, on_piece)

    if cloud.is_cloud(model):                 # asked for by name: no quiet switch to another model
        feed, finish = consumer()
        CLOUD_ERR['msg'] = ''
        try:
            for piece in cloud.stream(model, [dict(m) for m in msgs], max_tokens, max(first_byte_timeout, 8.0)):
                feed(piece)
        except OSError as e:
            CLOUD_ERR['msg'] = str(e)
            if feed.spoke():                   # something was said: never answer twice
                finish()
                return True
            return False
        if finish():
            return True
        CLOUD_ERR['msg'] = 'empty reply'
        return False
    return _ollama_stream(msgs, model, emit, first_byte_timeout, max_tokens, jid, consumer)


def _ollama_stream(msgs, model, emit, first_byte_timeout, max_tokens, jid, consumer):
    req_body = {'model': model, 'stream': True, 'messages': msgs,
                'options': {'num_thread': 4, 'num_ctx': 4096, 'num_predict': max_tokens}}
    if 'qwen3' in model:
        req_body['think'] = False             # a thinking model would spend its second on thoughts
        msgs[0]['content'] += ' /no_think'    # and the switch it reads in the prompt, for builds that ignore the flag
    body = json.dumps(req_body).encode()
    req = urllib.request.Request(CONF['LOCAL_URL'].rstrip('/') + '/api/chat', body,
                                 {'Content-Type': 'application/json'})
    feed, finish = consumer()
    try:
        with urllib.request.urlopen(req, timeout=first_byte_timeout) as r:
            for line in r:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                feed((ev.get('message') or {}).get('content', ''))
                if ev.get('done'):
                    break
    except (OSError, ValueError):
        if not feed.spoke():
            return False
    return finish()


def save_rate_limits(info: dict) -> bool:
    """The phone's own turns carry the plan's usage (stream-json rate_limit_event: per-window
    utilization 0..1 and resetsAt). Saved in the desk statusline's cache shape, so the 5-hour
    and weekly meters stay live when no desk has redrawn its line since a window reset (both
    went blank at the 2026-11-27/28 resets: only desk redraws fed them)."""
    wins = (info or {}).get('unifiedWindows') or {}
    rl = {}
    for k in ('five_hour', 'seven_day'):
        w = wins.get(k) or {}
        if w.get('utilization') is not None and w.get('resetsAt'):
            rl[k] = {'used_percentage': round(float(w['utilization']) * 100), 'resets_at': int(w['resetsAt'])}
    if not rl:
        return False
    base = paths.STATUS_CACHE
    try:
        base.mkdir(parents=True, exist_ok=True)
        tmp = base / '.phone-rate.tmp'
        tmp.write_text(json.dumps({'rate_limits': rl, 'source': 'comms'}))
        tmp.replace(base / 'phone-rate.json')     # one file, newest wins in borrowed_status
        return True
    except OSError:
        return False


PERMISSION_MODES = ('default', 'manual', 'acceptEdits', 'plan', 'auto', 'dontAsk', 'bypassPermissions')   # Claude Code's own
_bad_permissions = set()                         # values already reported, so the log says it once


def phone_permissions() -> str:
    """PHONE_PERMISSIONS as Claude Code knows it. Anything else gives 'default', the mode that allows least by itself:
    a typing mistake must never open the machine."""
    mode = CONF['PHONE_PERMISSIONS']
    if mode in PERMISSION_MODES:
        return mode
    if mode not in _bad_permissions:
        _bad_permissions.add(mode)
        sys.stderr.write(f'PHONE_PERMISSIONS={mode!r} is not a permission mode, using default\n')
    return 'default'


ENGINE_FILE = STATE_DIR / 'engine'           # which AI program answers here (engines/), one per project; Claude Code when missing
ASKS = {}                                    # what an AI in the middle of a run waits for: {id: (project, engines.acp.Ask)}


def engine_name() -> str:
    f = scoped(ENGINE_FILE)
    return engines.pick(f.read_text().strip() if f.is_file() else '')


def engine_label() -> str:
    """How another AI signs its answers; '' for Claude, whose own model name is shown."""
    name = engine_name()
    return '' if name == engines.DEFAULT else CONF.get('ENGINE_NAME') or {'opencode': 'OpenCode'}.get(name, name)


ENGINE_NOW = {}                              # what was just said to another AI and has no answer yet: {project: (time, words)}


def engine_heard(rec: dict):
    """Claude's own file has your words at once. Here they are held until the answer is kept, or a redraw would lose them."""
    if engine_label():
        rec['heard'] = time.time()
        ENGINE_NOW[project_name()] = (rec['heard'], _screen_user(rec.get('transcript') or ''))


def engine_kept(rec: dict):
    """The chat is drawn from Claude Code's own files, so what another AI said is kept in ours."""
    if engine_label() and rec.get('reply'):
        rec['by'] = engine_label()
        add_local_note(_screen_user(rec.get('transcript') or ''), rec.get('md') or rec['reply'], most=12000, src='engine', prov=rec['by'],
                       **({'qt': rec['heard']} if rec.get('heard') else {}))


_CHANGE = 'add|chang|updat|remov|delet|creat|writ|sav|renam|mov|replac|edit|fix|insert|append|set|put|mak'
_ASKED_CHANGE = re.compile(rf"\b(?:{_CHANGE})e?\b", re.I)
_SAYS_CHANGED = re.compile(r"^\W*done\b|\b(?:I(?:'ve|\u2019ve| have)?|has|have|was|were|is|are)\s+(?:(?:been|just|now|also|already|successfully)\s+)*"
                           r"(?:added|changed|updated|removed|deleted|created|written|wrote|saved|renamed|moved|replaced|edited|fixed|inserted|appended|set|put|made)\b", re.I)


def folder_print(root: str, most: int = 20000):
    """Every file's size and time, to see if a turn changed any. None when the folder is too big to look through."""
    seen, todo = {}, [root]
    while todo:
        try:
            with os.scandir(todo.pop()) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        if e.name not in ('.git', '.comms', '.phone-inbox', 'node_modules', '.venv', 'venv', '__pycache__'):
                            todo.append(e.path)
                    else:
                        st = e.stat(follow_symlinks=False)
                        seen[e.path] = (st.st_mtime_ns, st.st_size)
        except OSError:
            continue
        if len(seen) > most:
            return None
    return seen


def empty_claim(asked: str, said: str, before, now) -> bool:
    """A small model may say "added" and have done nothing. True only when a change was asked for, is claimed, and no file differs."""
    return before is not None and before == now and bool(_ASKED_CHANGE.search(asked) and _SAYS_CHANGED.search(said))


def engine_cleared(put: bool = False) -> float:
    """When this chat with another AI was last cleared (0: never). put: clear it now; its thread is kept beside it."""
    f = engine_session(engine_name())
    if put:
        old = f.with_name(f'{f.name}.cleared-{int(time.time())}')
        f.rename(old) if f.is_file() else old.touch()
    return max((float(x.name.rsplit('-', 1)[1]) for x in f.parent.glob(f.name + '.cleared-*') if x.name.rsplit('-', 1)[1].isdigit()), default=0.0)


def engine_session(name: str) -> Path:
    """The phone's own thread with that AI: ids of one mean nothing to another."""
    f = session_file()
    return f if name == engines.DEFAULT else f.with_name(f.name + '.' + name)


def engine_asks() -> list:
    """The open questions, in the shape of the desk's (prompts.parse), so the same card shows them."""
    return [{'id': k, 'kind': 'permission', 'title': a.title, 'body': a.body[:prompts.BODY_CHARS], 'cut': len(a.body) > prompts.BODY_CHARS, 'multi': False,
             'options': [{'at': 1, 'label': 'Yes, this once', 'desc': '', 'checked': None}, {'at': 2, 'label': 'No', 'desc': '', 'checked': None}],
             'project': proj} for k, (proj, a) in list(ASKS.items()) if not a.said and time.monotonic() < a.until]


def ai_stream(prompt: str, emit, act=lambda *a: None, verbosity: str = DEFAULT_VERBOSITY,
              side: bool = False, sid: str = None, persist: bool = True, timeout: int = None, tail: str = ''):
    """Run one turn of this project's AI in the project dir; emit() each speakable sentence.
    act(kind, payload) reports what the turn is doing: tool use, sub-agents, thinking.
    side=True is an aside: no --resume, no persistence, read-only guidance, may overlap.
    sid: the session to --resume (default: the phone's own thread). persist=False means
    the resulting sid is NOT written back — a turn into someone else's session.
    tail: for the AI only, never in our own logs.
    On timeout the process is left to finish into its own session; we stop listening."""
    max_chars = MAX_CHARS_BY.get(verbosity, MAX_CHARS_BY[DEFAULT_VERBOSITY])
    name = engine_name()
    rules = spoken_rules(verbosity)
    if name == engines.DEFAULT:
        rules += ' ' + ('' if router_mode() == 'relay' else persona_page()) + (' ' + SIDE_RULES if side else '')
        more = {'model': current_model(), 'effort': current_effort(), 'permissions': phone_permissions()}
        sid = '' if side else (current_sid() if sid is None else sid)
    else:                                                # its own chat and model; a sid given here is Claude's
        more, persist, f = {}, True, engine_session(name)
        sid = f.read_text().strip() if not side and f.is_file() else ''
    kept = engine_session(name)
    before = folder_print(CONF['PROJECT_DIR']) if name != engines.DEFAULT else None
    said, ran = [], False                                # its words, and whether it ran a command
    try:
        turn = engines.ENGINES[name](CONF, CONF['PROJECT_DIR'], prompt + tail, rules, sid=sid, side=side, thread=CtxThread, **more)
    except OSError:
        if name == engines.DEFAULT:
            raise
        emit('The AI for this project is not installed here.')
        return None
    slot = 'side' if side else 'proc'
    CURRENT[slot] = turn.proc
    # a wrap-up / boot runs the project's whole ritual — minutes, not the 90 s of a chat turn
    # (the 2026-11-28 close timed out at 90 s and the phone's strip ended mid-ritual)
    spoke, result_text, new_sid = False, '', None
    blocks = BlockSplit()                                # lines -> paragraphs / list items for the phone
    thinking = ThinkBatcher(act)
    for kind, *ev in turn.events(int(timeout or CONF['TURN_TIMEOUT'])):
        if kind == 'words':
            thinking.flush()
            said.append(ev[0])
            for s, tag in blocks.feed(ev[0]):
                s = speakable(s, max_chars, rich=True)
                if s:
                    emit(blk_text(s, tag))
                    spoke = True
        elif kind == 'think':
            thinking.add(ev[0])
        elif kind == 'tool':
            ran = ran or ev[0] == 'Bash'
            act('doing', {'text': tool_line(*ev), **{k: v for k, v in touch.weigh(*ev).items() if k in ('h', 'k')}})
        elif kind == 'helper':
            act('agent', {'id': ev[0], 'kind': ev[1], 'what': ev[2], 'state': 'running'})
        elif kind == 'helper done':
            act('agent', {'id': ev[0], 'what': ev[1], 'state': 'done'})
        elif kind == 'limits':
            save_rate_limits(ev[0])
        elif kind == 'ask':
            ASKS[ev[0].id] = (project_name(), ev[0])
        elif kind == 'asked':
            ASKS.pop(ev[0].id, None)
        elif kind == 'result':
            result_text, new_sid = ev
        elif kind == 'late':
            thinking.flush()
            emit('Still working. Ask again in a moment for the result.')
            log_turn('claude-timeout', prompt, int(CONF['TURN_TIMEOUT']), verbosity)
            return None  # process keeps running; its session keeps the answer
    thinking.flush()
    for s, tag in blocks.end():
        s = speakable(s, max_chars, rich=True)
        if s:
            emit(blk_text(s, tag))
            spoke = True
    if not spoke and result_text:
        emit(speakable(result_text, max_chars, rich=True))
    state, err = turn.finish()
    CURRENT[slot] = None
    if state == 'cancelled':
        emit('Cancelled.')                    # a tap killed it; the session keeps the prompt
        log_turn('cancelled', prompt, 0.0, verbosity)
        return new_sid
    if state == 'ok' and before is not None and not ran and empty_claim(_screen_user(prompt), ''.join(said), before, folder_print(CONF['PROJECT_DIR'])):
        emit(blk_text('Careful: no file in this project changed just now.', 'p'))
        log_turn('empty-claim', prompt, 0.0, verbosity)
    if state == 'refused':
        emit(f'It wanted to use {err.replace("_", " ")}, which is not allowed here, so I stopped it.' if err else 'Okay, I left that alone.')
    if state in ('lost', 'failed') and not spoke and not result_text:
        if state == 'failed':
            emit('That turn failed. ' + speakable(err, 120))
        elif persist:
            kept.unlink(missing_ok=True)
            emit('I lost the voice thread and started a fresh one. Ask again.')
        else:
            write_target(DESK)            # do not leave the phone pointed at a dead sid
            emit('That session would not resume. Back on the desk; ask again.')
        return new_sid
    if new_sid and not side and persist:
        kept.write_text(new_sid)
    return new_sid


_PHONE_TAIL = re.compile(r'\s*\((?:Since you last heard from me|Earlier, with the local model|spoken from the phone|Personality dials|App map|'
                         r'Attached from the phone|Just now, while handing|I cut you off on purpose|I\'m replying to|I ticked these items|Speech practice)(?:[^()]|\([^()]*\))*(?:\)|$)', re.S)
# (?:\)|$): a tail whose closing bracket was lost (the spoken tag had none before session 10) still hides


def picked_tail(only: list, confirmed: bool) -> str:
    """The lit multi-pick items, for Claude only: a tail the screen strips, so the saved message still
    matches its button and the chat is not redrawn around a block of text (session 31)."""
    items = '; '.join(re.sub(r'[()]', '', x).rstrip(' .') for x in only)
    return f"\n\n(I ticked these items{', only these, the rest stay in the batch' if confirmed else ''}: {items}.)"


_ATTACH_TAIL = re.compile(r'\s*\(Attached from the phone; open each with Read: ([^)]*)\)')


def show_attached(text: str) -> str:
    """The note for Claude about attached files, as the screen shows it: a line per file."""
    return _ATTACH_TAIL.sub(lambda m: ''.join(
        '\n\U0001F4CE ' + re.sub(r'^\d{8}-\d{6}-', '', p.strip().rsplit('/', 1)[-1])
        for p in m.group(1).split(',')), text)


def screen_turns(limit: int = 80) -> list:
    """What the phone's screen shows: Claude's thread, with the local model's exchanges merged
    in by time (they never reach Claude's file), and the machinery the server appends to a
    hand-off (local notes, "spoken from the phone") taken back off the human's words."""
    turns = []
    for t in transcript(limit):
        if t.get('who') == 'user':
            t = dict(t, text=_screen_user(t['text']))
            if not t['text']:
                continue
        else:
            # the saved copy carries the same control marks as the live reply, so a redraw after
            # the reply is read keeps its tray and its dotted names (session 23, the swap bug)
            lit = set()
            t = dict(t, text='\n'.join(server_marks(line, lit) for line in nodash(t['text']).split('\n')))
        turns.append(t)
    start = engine_cleared() if engine_label() else session_start()
    if engine_label():                           # Claude's older turns stay in its own chat once this one is cleared
        turns = [t for t in turns if (t.get('t') or 0) >= start]
    for r in local_notes(limit, hours=720 if engine_label() else 24, every=True):      # with another AI the notes are the chat
        if start and r.get('t', 0) < start:      # a fresh session starts an empty screen
            continue
        if r.get('src') == 'trail':
            turns.append({'who': 'trail', 'text': r.get('a', ''), 'why': r.get('why', ''), 'at': r.get('at', ''),
                          't': r.get('t', 0)})
            continue
        if r.get('q'):
            turns.append({'who': 'user', 'text': r['q'], 't': r.get('qt') or r.get('t', 0)})
        turns.append({'who': 'computer' if r.get('src') == 'computer' else 'local', 'text': nodash(r.get('a', '')),
                      't': r.get('t', 0) + 0.001, **({'prov': r['prov']} if r.get('prov') else {})})
        if r.get('doc'):
            turns.append({'who': 'doc', 'text': r['doc'], 't': r.get('t', 0) + 0.002})
    at, words = ENGINE_NOW.get(project_name()) or (0, '')
    if words and at >= start and engine_label() and not any(t['who'] == 'user' and t.get('t') == at for t in turns):
        turns.append({'who': 'user', 'text': words, 't': at})
    turns.sort(key=lambda t: t.get('t') or 0)
    turns = drop_resent(turns)[-limit:]
    # the connected session opens with its own line, so the screen shows where the last one ended
    # (session 14). Only when its start is on screen: a long session's later page has none.
    if start and (not turns or turns[0].get('t', 0) >= start - 1) and len(turns) < limit:
        turns.insert(0, {'who': 'sep', 'kind': 'session', 't': start - 0.001,
                         'text': time.strftime('%b %d %H:%M', time.localtime(start))})
    return turns


def drop_resent(turns: list) -> list:
    """A question handed on with the arrow is in both threads: show it once, so Claude's
    answer follows the local one. Only an exact repeat right after a local answer goes."""
    out = []
    for t in turns:
        if (t.get('who') == 'user' and len(out) >= 2 and out[-1].get('who') == 'local'
                and out[-2].get('who') == 'user' and out[-2]['text'].strip() == t['text'].strip()):
            continue
        out.append(t)
    return out


def _session_dir() -> Path:
    return paths.SESSIONS / str(Path(CONF['PROJECT_DIR'])).replace('/', '-')


def short_model(mid) -> str:
    """'claude-haiku-5-5' -> 'haiku 5.5', for the reply's corner tag. '' for none or '<synthetic>'."""
    m = re.fullmatch(r'claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?', str(mid or ''))
    if not m:
        return ''
    return f'{m.group(1)} {m.group(2)}' + (f'.{m.group(3)}' if m.group(3) else '')


_TURN_CACHE = collections.OrderedDict()   # path -> (mtime, size, turns), least recently used first


def _file_turns(f: Path) -> list:
    """One session file's conversation, as [{who, text, t}] oldest-first. Hook injections,
    loaded skill bodies and tool traffic are dropped: this is the conversation, not the machinery."""
    try:
        st = f.stat()
    except OSError:
        return []
    hit = _TURN_CACHE.get(f)
    if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
        _TURN_CACHE.move_to_end(f)
        return hit[2]
    out = []
    for line in f.read_text(errors='replace').splitlines():
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get('type') not in ('user', 'assistant'):
            continue
        # a loaded skill's body is a `user` line marked isMeta: machinery, not the human
        if ev.get('isMeta') or ev.get('sourceToolUseID'):
            continue
        # the summary written when a long chat is compacted is a `user` line too
        if ev.get('isCompactSummary') or ev.get('isVisibleInTranscriptOnly'):
            continue
        msg = ev.get('message') or {}
        content = msg.get('content')
        parts = []
        if isinstance(content, str):
            parts = [content]
        elif isinstance(content, list):
            parts = [b.get('text', '') for b in content
                     if isinstance(b, dict) and b.get('type') == 'text']
        text = '\n'.join(t for t in parts if t).strip()
        # a /model the desk ran (typed by the phone or at the keyboard) leaves its own result line:
        # the chat shows what the desk landed on, not what was asked for (session 23)
        sw = re.search(r'<local-command-stdout>Set model to `([^`]+)`', text)
        if sw:
            out.append({'who': 'computer', 'text': f'The desk is now on {sw.group(1)}.',
                        't': _epoch(ev.get('timestamp'))})
            continue
        # a long phone message is recorded as a paste: unwrap it, or it reads as hook output
        text = re.sub(r'</?pasted_content[^>]*>', '', text).strip()
        if not text or text.startswith('<'):        # hook output, reminders, tool results
            continue
        text = re.sub(r'<system-reminder>.*?</system-reminder>', '', text, flags=re.S).strip()
        if not text:
            continue
        turn = {'who': msg.get('role', ev['type']), 'text': text, 't': _epoch(ev.get('timestamp'))}
        if turn['who'] == 'assistant' and short_model(msg.get('model')):
            turn['model'] = short_model(msg.get('model'))
        out.append(turn)
    _TURN_CACHE[f] = (st.st_mtime, st.st_size, out)
    _TURN_CACHE.move_to_end(f)
    while len(_TURN_CACHE) > 64:
        _TURN_CACHE.popitem(last=False)
    return out


def transcript(limit: int = 40):
    """The voice session's own history, as [{who, text}] oldest-first.

    Reads Claude Code's session JSONL — the same file the terminal would render.
    """
    sid = effective_sid()   # the chat the phone is connected to, not the phone's own thread
    if not sid:
        return []
    f = _session_dir() / f'{sid}.jsonl'
    return _file_turns(f)[-limit:] if f.is_file() else []


def session_start(sid: str = None) -> float:
    """When the connected chat began (its first line), so a fresh session starts an empty screen."""
    sid = sid or effective_sid()
    try:
        with open(_session_dir() / f'{sid}.jsonl', errors='replace') as fh:
            for line in fh:
                try:
                    t = _epoch(json.loads(line).get('timestamp'))
                except ValueError:
                    continue
                if t:
                    return t
    except (OSError, TypeError):
        pass
    return 0.0


_OPENER = re.compile(r'^(/[\w-]+) \(from the phone, opening the session\.\) (?:.*?My first words: |.*)', re.S)


def _screen_user(text: str) -> str:
    """The human's words as the screen shows them: the opener's instructions and the phone's
    tails taken off."""
    text = _OPENER.sub(lambda m: '' if 'My first words: ' in m.group(0) else m.group(1), text)
    text = re.sub(r'\s*\(spoken from the phone.*\Z', '', text, flags=re.S)   # always last; holds its own brackets
    return _PHONE_TAIL.sub('', show_attached(text)).strip()


def _past_sessions() -> list:
    """This project's other session files, newest first."""
    sid = effective_sid() or ''
    d = _session_dir()
    fs = [f for f in d.glob('*.jsonl') if f.stem != sid] if d.is_dir() else []
    return sorted(fs, key=lambda f: f.stat().st_mtime, reverse=True)


def _old_notes(before: float) -> list:
    """The local model's exchanges for this project before `before`, as turns (trails left out:
    they belong to the live sitting)."""
    here, out = project_name(), []
    try:
        rows = [json.loads(l) for l in NOTES_FILE.read_text().splitlines() if l.strip()]
    except (OSError, ValueError):
        return []
    for r in rows:
        t = r.get('t', 0)
        if not t or t >= before or r.get('p', here) != here or r.get('src') == 'trail':
            continue
        if r.get('q'):
            out.append({'who': 'user', 'text': r['q'], 't': r.get('qt') or t})
        out.append({'who': 'computer' if r.get('src') == 'computer' else 'local', 'text': nodash(r.get('a', '')),
                    't': t + 0.001, **({'prov': r['prov']} if r.get('prov') else {})})
    return out


def _session_turns(f: Path, before: float = 0) -> list:
    """One session's turns as the screen shows them, oldest first (those before `before`, if given), with
    the local model's exchanges that fall in its time."""
    ts = []
    for t in _file_turns(f):
        if not t['t'] or (before and t['t'] >= before):
            continue
        t = dict(t, text=_screen_user(t['text']) if t['who'] == 'user' else nodash(t['text']))
        if t['text']:
            ts.append(t)
    if not ts:
        return []
    lo, hi = ts[0]['t'], ts[-1]['t'] + 600
    return sorted(ts + [x for x in _old_notes(before or hi) if lo <= x['t'] <= hi], key=lambda x: x['t'])


def _session_label(f: Path, turns: list) -> dict:
    """{sid, name, when}: name is the session's voice log ('' for one held only at the keyboard)."""
    log = sessionlog.for_sid(CONF['PROJECT_DIR'], f.stem)
    return {'sid': f.stem, 'name': log.stem if log else '',
            'when': time.strftime('%b %d %H:%M', time.localtime(turns[0]['t'])) if turns else ''}


def _session_before(sid: str):
    """The session before this one, as a label, or None. Newest first by last use, empty ones skipped."""
    cur = _session_dir() / f'{effective_sid() or ""}.jsonl'
    files = [cur] + _past_sessions()
    at = next((i for i, f in enumerate(files) if f.stem == sid), 0)
    for f in files[at + 1:]:
        ts = _session_turns(f)
        if ts:
            return _session_label(f, ts)
    return None


def session_page(sid: str = '', before: float = 0, limit: int = 40) -> dict:
    """A page of one session and nothing of any other (s32: each session is its own screen):
    {turns, whole, prev, sid, name, when}. whole = the page reaches the session's first turn;
    prev, given only then, names the session before it."""
    sid = sid or effective_sid() or ''
    f = _session_dir() / f'{Path(sid).name}.jsonl'
    every = _session_turns(f) if sid and f.is_file() else []
    ts = [t for t in every if not before or t['t'] < before]
    whole = len(ts) <= limit
    return {**_session_label(f, every), 'turns': ts[-limit:], 'whole': whole, 'prev': _session_before(sid) if whole else None}


def screen_page() -> dict:
    """The live chat: its latest turns, and the way to the session before once they reach its start."""
    turns, sid = screen_turns(), effective_sid() or ''
    first = next((t['t'] for t in turns if t.get('t')), 0)
    f = _session_dir() / f'{sid}.jsonl'
    whole = not (first and sid and f.is_file() and any(
        t['t'] and t['t'] < first and (t['who'] != 'user' or _screen_user(t['text'])) for t in _file_turns(f)))
    return {'turns': turns, 'session': sid, 'whole': whole, 'prev': _session_before(sid) if whole else None}


def search_log(q: str, limit: int = 8) -> list:
    """Every word of `q` in one turn, across all this project's sessions, newest first:
    [{who, text (a snippet), t}]."""
    words = [w for w in re.findall(r"[\w']+", q.lower()) if len(w) > 1]
    if not words:
        return []
    cur = _session_dir() / f'{effective_sid() or ""}.jsonl'
    files = ([cur] if cur.is_file() else []) + _past_sessions()[:60]   # the newest 60 sessions
    hits = []
    for f in files:
        for t in _file_turns(f):
            text = _screen_user(t['text']) if t['who'] == 'user' else t['text']
            low = text.lower()
            if all(w in low for w in words):
                text = re.sub(r'\[\[[^\]]*\]\]\s*', '', text)
                low = text.lower()
                i = low.find(words[0])
                a = max(0, i - 50)
                snip = ' '.join(text[a:a + 140].split())
                hits.append({'who': t['who'], 'text': ('…' if a else '') + snip + ('…' if a + 140 < len(text) else ''),
                             't': t['t']})
    hits.sort(key=lambda h: h['t'], reverse=True)
    return hits[:limit]


# only when it names the chat: "search the chat for X", "search for X in the logs", "find X in the history"
_LOGS = r"(?:the |my |our |old |earlier )?(?:chats?|logs?|history|conversations?)"
_SEARCH = re.compile(rf"^(?:computer,? )?(?:search|look) (?:through |in )?{_LOGS}(?: for)? (.+?)[.?!]*$"
                     rf"|^(?:computer,? )?(?:search for|find|look for|look up) (.+?) in {_LOGS}[.?!]*$", re.I)


SHADOW_FILE = STATE_DIR / 'picker-shadow.jsonl'
_SHADOW_LOCK = threading.Lock()


def shadow_pick(said: str):
    """What the tiny picker (picker.py) would have run for these words, kept beside the real turn
    so it can be judged before it acts on anything. Never raises, never touches the turn."""
    try:
        import picker                                # numpy: loaded here, off the turn's path
        with _SHADOW_LOCK:
            names = list(verbs._projects(Path(CONF['TMUX_CONF'])))
            got = picker.pick(said, names)
            with open(SHADOW_FILE, 'a') as f:
                f.write(json.dumps({'t': time.strftime('%Y-%m-%d %H:%M:%S'), 'said': said[:200], 'would': got}) + '\n')
    except Exception as e:
        sys.stderr.write(f'picker shadow: {e}\n')


# ---- instant answers about jokes, moments, dreams and saved links: no model, no lock --------------
KEPT = keepstore.Keep(STATE_DIR / 'keep')          # links and pictures from the phone, saved before any model answers
DREAM_DIR = STATE_DIR / 'dream'                    # persona-dream.py's proposals
DREAMS_SHOWN = 3                                   # each brings two buttons
_DREAM_ASK = re.compile(r'(?:so )?(?:what (?:did|have) you (?:dream|dreamed|dreamt)(?: (?:about|of|up|last night|this week|lately))*|(?:show|list)(?: me)? (?:your|the) dreams)')
_DREAM_PICK = re.compile(r'(accept|reject) proposal (\d+)')
_DREAM_LOCK = threading.Lock()


def last_exchange() -> tuple:
    """(what the human said, the reply, the Humor dial then). After a restart: from the saved chat, with today's dial."""
    if TALK['a']:
        return TALK['q'], TALK['a'], TALK['humor']
    asked = ''
    try:
        asked = next((_screen_user(t.get('text', '')) for t in reversed(transcript(6)) if t.get('who') == 'user'), '')
    except Exception:
        pass
    return asked, last_reply(), get_persona()['humor']


def dream_open() -> list:
    try:
        got = json.loads((DREAM_DIR / 'state.json').read_text())['proposals']
        return [p for p in got if p['status'] == 'open']
    except (OSError, ValueError, KeyError, TypeError):
        return []


def dream_list() -> str:
    found = dream_open()
    if not found:
        return 'Nothing new. No proposal is waiting.'
    out = ['One proposal is waiting.' if len(found) == 1 else f'{len(found)} proposals are waiting'
           + (f', here are {DREAMS_SHOWN}.' if len(found) > DREAMS_SHOWN else '.')]
    for p in found[:DREAMS_SHOWN]:
        where = 'every project' if p['scope'] == 'shared' else p['scope']
        out += [f"Proposal {p['id']}, for {where}: {str(p['line']).replace(';', ',')}",
                f"- [[pick]] Accept proposal {p['id']}", f"- [[pick]] Reject proposal {p['id']}"]
    return '\n'.join(out)


def dream_decide(yes: bool, n: int) -> str:
    """The human's yes or no, written by persona-dream.py: only that tool touches the memory or a lean."""
    with _DREAM_LOCK:
        if not any(p['id'] == n for p in dream_open()):
            return f'Proposal {n} is not open any more.'
        cmd = [sys.executable, str(paths.TOOLS / 'persona-dream.py'), '--accept' if yes else '--reject', str(n),
               '--state', str(DREAM_DIR), '--memory', str(PERSONA_MEMORY), '--leans', str(PERSONA_LEANS), '--ledger', str(paths.DIGEST)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as e:
            r = subprocess.CompletedProcess(cmd, 1, '', type(e).__name__)
    if r.returncode == 0:
        return 'Kept, on trial for two weeks.' if yes else "Dropped. I won't offer it again."
    if ' is full ' in r.stderr:
        return 'That list is full. Take a line out first, then accept it again.'
    log_turn('dream-error', (r.stderr.strip().splitlines() or ['no reason given'])[-1], 0.0)
    return 'That did not work. The proposal is still open.'


def instant_verb(text: str, picked: bool = False, about: str = ''):
    """The reply to a whole message that needs no model, or None. A tapped choice is ours only under our own proposals:
    Claude's lists have buttons too."""
    low = ' '.join(re.sub(r"[^\w\s']+", ' ', text.replace('\u2019', "'").lower()).split())
    m = _DREAM_PICK.fullmatch(low)
    if m and (not picked or re.search(r'\bproposals? (?:is|are) waiting\b', about)):
        return dream_decide(m.group(1) == 'accept', int(m.group(2)))
    if picked:
        return None
    if _DREAM_ASK.fullmatch(low):
        return dream_list()
    try:
        want = persona.moment_verb(text)
        if want == 'forget':
            return persona.forget(STATE_DIR, project_name())
        if want:
            q, a, _ = last_exchange()
            return persona.remember(STATE_DIR, project_name(), q, a, datetime.now())
        liked = persona.heard(text)
        if liked is not None:
            _, a, humor = last_exchange()
            if not a:
                return None                            # nothing it could be about: a model may ask what was meant
            bad = persona.react(STATE_DIR, liked, a, humor, datetime.now())
            if bad:
                log_turn('persona-engine', '; '.join(bad), 0.0)
            return 'Noted, thanks.' if liked else 'Fair. Noted.'
    except Exception as e:                             # a broken file must not break the chat
        log_turn('persona-engine', f'{type(e).__name__}: {e}', 0.0)
        return 'I could not save that.'
    return KEPT.verb(text)


def say_blocks(say, text: str):
    """A fixed answer with lines, sent block by block like a streamed reply."""
    bs = BlockSplit()
    for s_, tag in bs.feed(text + '\n') + bs.end():
        say(blk_text(speakable(s_), tag))


def search_verb(transcript: str):
    """"search <words>": the old chats, searched here, with no model. None if not a search."""
    m = _SEARCH.match(transcript.strip())
    if not m:
        return None
    q = m.group(1) or m.group(2)
    hits = search_log(q)
    if not hits:
        return f'Nothing in the logs matches "{q}".'
    rows = [f"- {time.strftime('%b %d', time.localtime(h['t']))}, {'you' if h['who'] == 'user' else 'reply'}: {h['text']}"
            for h in hits[:5]]
    return f'Found {len(hits)}{"+" if len(hits) >= 8 else ""}, newest first.\n' + '\n'.join(rows)


def last_reply() -> str:
    """The newest thing said back to the human — Claude's or the local model's — for
    "save that as X"."""
    best = (0.0, '')
    try:
        for t in transcript(6):
            if t.get('who') != 'user':
                best = max(best, (t.get('t') or 0.0, t.get('text', '')))
    except Exception:
        pass
    for r in local_notes(1):
        best = max(best, (r.get('t', 0.0), r.get('a', '')))
    return _PHONE_TAIL.sub('', best[1]).strip()


def briefing_once() -> str:
    """The night digest's briefing (voice/tools/digest.py), handed out once: '' unless this is the
    home project's chat, the briefing is under 20 hours old, has an item, and has not been given yet.
    Marked as given here, so a second tab or a reload does not repeat it. Never raises."""
    try:
        if project_name() != Path(HOME_PROJECT['PROJECT_DIR']).name:
            return ''
        f = paths.DIGEST / 'briefing.md'
        mark = STATE_DIR / 'briefing-given'
        mt = f.stat().st_mtime
        if time.time() - mt > 20 * 3600 or (mark.is_file() and mark.read_text().strip() == str(mt)):
            return ''
        items = [l for l in f.read_text().splitlines() if l.startswith('- ') and l != '- nothing new']
        mark.write_text(str(mt))
        return ('From the night digest:\n\n' + '\n'.join(items[:3])) if items else ''
    except Exception:
        return ''


def away_summary(since: float) -> str:
    """'While you were away': what Claude said in the current project's session since the
    epoch time `since`, as one short spoken sentence from the local model. '' when nothing
    happened (the model is not called) or on any error — never raises."""
    try:
        said = [t['text'] for t in transcript(200)
                if t.get('who') == 'assistant' and (t.get('t') or 0) > since]
        if not said:
            return ''
        body = '\n\n'.join(x if len(x) <= 600 else x[:600] + '...' for x in said[-8:])[-4000:]
        prompt = ('[While the user was away, you said the following in this session. Tell them what '
                  'happened, in ONE short spoken sentence in the first person ("I fixed ..."), plain '
                  'words. No lists. Never say Claude or name a model.]\n\n' + body)
        out = []
        local_stream(prompt, out.append, first_byte_timeout=60, label='while you were away')
        line = ' '.join(x.strip() for x in out if x and x.strip())
        return '' if re.search(r'\bclaude\b|\bmodel\b', line, re.I) else line
    except Exception:
        return ''


def _epoch(ts) -> float:
    try:
        return datetime.fromisoformat(str(ts).replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError):
        return 0.0


def _short_model(m: str) -> str:
    """claude-opus-5-5 -> opus 5.5; anything else as it is."""
    mm = re.match(r'claude-([a-z]+)-(\d+)-(\d+)', m or '')
    return f'{mm.group(1)} {mm.group(2)}.{mm.group(3)}' if mm else (m or '')


def _first_line(t: str, n: int = 160) -> str:
    """The agent's result in one line: its final text, markdown and headings stripped."""
    for line in (t or '').splitlines():
        if line.lstrip().startswith('|'):         # a table row reads as noise out of context
            continue
        line = re.sub(r'^[#>*\-\s|]+|[*`_]', '', line).strip()
        if len(line) > 3 and not line.endswith(':'):
            return line[:n] + ('…' if len(line) > n else '')
    return ''


def turn_report(path: str = '') -> dict:
    """The activity panel: what Claude is doing in one sentence of its own, the step, and the files the
    turn (or the last one) changed. With a path: that file's change."""
    sid, project = effective_sid(), str(CONF['PROJECT_DIR'])
    a = desk.activity(status.session_paths(CONF, sid)[0], project) if sid and desk is not None else {'acts': [], 'beats': [], 'since': '', 'said': ''}
    if path:
        return touch.change(project, a['acts'], _epoch(a['since']), path)
    # one sentence, the last of its first paragraph: what it found comes before what it does now
    said = re.split(r'(?<=[.!?:])\s+', plain(re.sub(r'\[\[[^\]]*\]\]', '', a['said'].split('\n\n')[0])).strip())[-1]
    since = _epoch(a['since'])
    spent = a.get('spent') or 0
    if sid and since:                                 # its helpers' share, from this turn on
        for f in (status.session_paths(CONF, sid)[1] / 'subagents').glob('agent-*.jsonl'):
            if _mtime(f) >= since:
                spent += sum(n for t, n in touch.helper(f)['spent'] if t >= since)
    return {'said': said[:200], 'tokens': int(spent), 'tasks': touch.tasks(a['beats']), 'since': int(since or 0), 'step': a['acts'][-1]['t'] if a['acts'] else '',
            'now': a['acts'][-1]['files'] if a['acts'] else [], 'past': touch.views(project),
            'changed': touch.changed(project, a['acts'], _epoch(a['since']))}


def turn_why(k: int, i: int) -> dict:
    """One column of the panel's strip in words: what Claude said it would do, and the actions."""
    sid = effective_sid()
    if k:
        logs = status.session_paths(CONF, 'x')[0].parent
        return touch.why(str(CONF['PROJECT_DIR']), k, i, logs, STATE_DIR / 'steps' / (logs.name + '.json'))
    acts = desk.activity(status.session_paths(CONF, sid)[0])['beats'] if sid and desk is not None else []
    return touch.task(acts, i)


def turn_past(k: int, path: str = '') -> dict:
    """The panel k steps back in git, with the beat and the tokens of the work behind it."""
    logs = status.session_paths(CONF, 'x')[0].parent
    return touch.past(str(CONF['PROJECT_DIR']), k, path, logs=logs, keep=STATE_DIR / 'steps' / (logs.name + '.json'))


_over = (None, [])


def last_beat(path) -> list:
    """The finished turn's columns (touch.tasks), for the bar at rest. Read again only when the file grew."""
    global _over
    try:
        st = Path(path).stat()
    except OSError:
        return []
    key = (str(path), st.st_mtime, st.st_size)
    if _over[0] != key:
        _over = (key, touch.tasks(desk.activity(path)['beats'])[-120:])
    return _over[1]


def agents_report(limit: int = 12, steps: int = 40) -> dict:
    """The sub-agents of the chat the phone is connected to, newest first, each with its last
    steps. Claude Code keeps an agent's transcript at <session>/subagents/agent-<id>.jsonl and
    a meta file beside it. Thinking blocks are stored empty, so 'what it is thinking' is what
    it does and says: tool calls, its text, and thinking text when a model does keep it."""
    sid = effective_sid()
    if not sid:
        return {'running': 0, 'agents': []}
    sub = status.session_paths(CONF, sid)[1] / 'subagents'
    files = sorted(sub.glob('agent-*.jsonl'), key=lambda f: f.stat().st_mtime, reverse=True)[:limit] \
        if sub.is_dir() else []
    out, now = [], time.time()
    for f in files:
        try:
            meta = json.loads(f.with_suffix('.meta.json').read_text())
        except (OSError, ValueError):
            meta = {}
        log, model, t0, t1, last_text = [], '', 0.0, 0.0, ''
        try:
            lines = f.read_text(errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            ts = _epoch(ev.get("timestamp"))
            if ts:
                t0, t1 = t0 or ts, ts
            if ev.get('type') != 'assistant':
                continue
            model = (ev.get('message') or {}).get('model') or model
            for b in (ev.get('message') or {}).get('content') or []:
                if not isinstance(b, dict):
                    continue
                if b.get('type') == 'text' and b.get('text', '').strip():
                    last_text = b['text'].strip()
                if b.get('type') == 'tool_use' and b.get('name') == 'SubagentHandback':
                    last_text = str((b.get('input') or {}).get('message') or last_text)
                if b.get('type') == 'tool_use':
                    log.append({'k': 'do', 't': tool_line(b.get('name', ''), b.get('input') or {})})
                elif b.get('type') == 'text' and b.get('text', '').strip():
                    log.append({'k': 'say', 't': b['text'].strip()[:600]})
                elif b.get('type') == 'thinking' and b.get('thinking', '').strip():
                    log.append({'k': 'think', 't': b['thinking'].strip()[:600]})
        age = now - f.stat().st_mtime
        running = not meta.get('finished', False) and age < 600
        out.append({'id': f.stem.replace('agent-', ''), 'kind': 'claude', 'type': meta.get('agentType') or 'agent',
                    'what': meta.get('description') or '', 'running': running,
                    'age_s': int(age), 'steps': log[-steps:], 'n_steps': len(log),
                    'model': _short_model(model),
                    'took_s': int(((now if running else t1) - t0)) if t0 else None,
                    'summary': _first_line(last_text) if not running else ''})
    out += shell_tasks(sid) + local_jobs()
    out.sort(key=lambda a: (not a['running'], a['age_s']))
    busy = desk_busy()
    if busy and desk is not None:                  # the chat itself, first: what it is on and doing
        a = desk.activity(status.session_paths(CONF, sid)[0])
        t0 = _epoch(a['since'])
        steps_ = ([{'k': 'say', 't': 'asked: ' + a['asked'][:300]}] if a['asked'] else []) + \
            [{'k': 'do', 't': s} for s in a['steps'][-steps:]]
        out.insert(0, {'id': 'main', 'kind': 'main', 'type': 'Claude', 'running': True, 'age_s': 0,
                       'what': a['steps'][-1] if a['steps'] else 'thinking', 'steps': steps_,
                       'n_steps': len(a['steps']), 'model': '', 'summary': '',
                       'took_s': int(now - t0) if t0 else None})
    beat, last = None, []
    if desk is not None and (busy or any(a['running'] for a in out)):      # the strip: the turn, its helpers and its background commands
        a = desk.activity(status.session_paths(CONF, sid)[0])
        t0 = _epoch(a['since'])
        on = {x['id']: x for x in out}
        others = [{**touch.helper(f), 'running': on.get(f.stem.replace('agent-', ''), {}).get('running', False)} for f in files]
        others += [{'t0': now - (x['took_s'] or 0), 't1': now - x['age_s'], 'running': True, 'acts': []}
                   for x in out if x['kind'] == 'task' and x['running']]
        beat = {'cols': touch.beat(a['beats'], [o for o in others if o['t0']], t0), 'age': int(now - t0) if t0 else None,
                'idle': int(now - touch.quiet_from(a['beats'], t0))}      # seconds of quiet since the last column was over; below zero while it is not
    elif desk is not None:
        last = last_beat(status.session_paths(CONF, sid)[0])
    return {'running': sum(a['running'] for a in out), 'agents': out, 'desk_busy': busy, 'beat': beat, 'last': last,
            'by_kind': {k: sum(1 for a in out if a['running'] and a['kind'] == k) for k in ('claude', 'local', 'task')}}


_ANSI_RE = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]|\r')


def _mtime(f) -> float:
    """A task file can vanish between listing and reading (the activity panel 500'd on it)."""
    try:
        return f.stat().st_mtime
    except OSError:
        return 0.0


def _job_cmd(raws: list) -> str:
    """What a job runs, from the command lines of the processes holding its output: the shell's own line
    if it is there (its children hold the file too), without the wrapper Claude Code puts around it."""
    for r in raws:
        m = re.search(r"eval '(.+)", r, re.S)
        if m:
            cmd = re.sub(r"'(?: < /dev/null)?(?: && pwd -P >\|.*)?$", '', m.group(1), flags=re.S)
            return re.sub(r'\s+', ' ', cmd.replace("'\"'\"'", "'")).strip()[:90]
    return re.sub(r'\s+', ' ', raws[0])[:90]


def shell_tasks(sid: str, limit: int = 6) -> list:
    """Background shell commands of this session. Claude Code writes each one's output to
    /tmp/claude-<uid>/<project-slug>/<session>/tasks/<id>.output; a task is running while some
    process still holds that file open (checked through /proc).

    After a /clear the chat gets a new session id but Claude Code keeps writing task output under
    the id the process started with (session 24: the bench ran unseen). So every session folder of
    this project counts: a task still held open anywhere, or one that ended in the last ten
    minutes. Only one desk runs per project, so these are this chat's own."""
    slug = str(Path(CONF['PROJECT_DIR'])).replace('/', '-')
    base = paths.CLAUDE_TASKS / slug
    if not base.is_dir():
        return []
    holders = {}
    for fd_dir in Path('/proc').glob('[0-9]*/fd'):
        try:
            for fd in fd_dir.iterdir():
                t = os.readlink(fd)
                if t.endswith('.output') and '/tasks/' in t:
                    holders.setdefault(t, []).append(fd_dir.parent.name)
        except OSError:
            continue
    now = time.time()
    own = base / sid / 'tasks'
    cands = list(own.glob('*.output')) if own.is_dir() else []
    cands += [f for f in base.glob('*/tasks/*.output')
              if f.parent != own and (str(f) in holders or now - _mtime(f) < 600)]
    files = sorted(set(cands), key=_mtime, reverse=True)[:limit]
    out = []
    for f in files:
        pid = holders.get(str(f))
        cmd, raws = '', []
        for p in pid or []:
            try:
                raws.append(Path(f'/proc/{p}/cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace').strip())
            except OSError:
                pass
        if raws:
            cmd = _job_cmd(raws)
        try:
            tail = _ANSI_RE.sub('', f.read_text(errors='replace')[-3000:]).splitlines()[-12:]
        except OSError:
            tail = []
        age = now - _mtime(f)
        # A long job may print "PROGRESS n/total [what]" lines (the bench, the digest): the panel
        # draws the last one as a bar with the time left, and they stay out of the steps.
        prog = None
        for l in reversed(tail):
            pm = re.match(r'\s*PROGRESS (\d+)/(\d+)\s*(.*)', l)
            if pm and int(pm.group(2)) > 0:
                prog = {'n': int(pm.group(1)), 'of': int(pm.group(2)), 'what': pm.group(3).strip()[:80]}
                break
        steps = [{'k': 'say', 't': l[:300]} for l in tail if l.strip() and not re.match(r'\s*PROGRESS \d', l)]
        if not pid and not steps and not prog:
            continue                              # finished and silent: nothing to show
        desc = _bash_desc(sid, cmd, f.stem)
        # Claude itself still reads it and never called it a job: an ordinary command of the turn (session 32)
        if f.stem not in _DESC['ids'] and any(re.match(r'(\S*/)?claude(\s|$)', r) for r in raws):
            continue
        try:
            st = f.stat()
            # the file's own dates all move with each write: the start is in the record (session 32)
            t0 = _DESC['began'].get(f.stem) or (st.st_ctime if pid else 0)
            took = max(0, int((now if pid else st.st_mtime) - t0)) if t0 else None
        except OSError:
            took = None
        if prog and pid and took and prog['n']:
            prog['left_s'] = int(took * (prog['of'] - prog['n']) / prog['n'])
        out.append({'id': f.stem, 'kind': 'task', 'type': 'shell', 'what': desc or cmd or 'a finished command',
                    'running': bool(pid), 'age_s': int(age), 'took_s': took, 'progress': prog,
                    'summary': '' if steps else ('no output yet' if pid else ''),
                    'steps': steps, 'n_steps': len(steps)})
    return out


_DESC = {'key': None, 'map': [], 'ids': {}, 'began': {}}


def _bash_desc(sid: str, cmd: str, jid: str = '') -> str:
    """The plain-words description Claude gave a background command ("Count the source
    files"). The start of a job is recorded with its id, so a finished one keeps its name (session 32);
    else the running command line is matched against the session's Bash calls."""
    paths = [status.session_paths(CONF, sid)[0]]
    sub = status.session_paths(CONF, sid)[1] / 'subagents'
    if sub.is_dir():
        paths += sorted(sub.glob('agent-*.jsonl'))
    key = tuple((str(p), p.stat().st_size) for p in paths if p.is_file())
    if key != _DESC['key']:
        rows, ids, uses, began, sent = [], {}, {}, {}, {}
        for p in paths:
            try:
                with open(p, 'rb') as fh:
                    fh.seek(max(0, p.stat().st_size - 3 * 2**20))
                    blob = fh.read().decode(errors='replace')
            except OSError:
                continue
            for line in blob.splitlines():
                if '"Bash"' not in line and 'background' not in line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                content = (ev.get('message') or {}).get('content')
                for b in content if isinstance(content, list) else []:
                    if isinstance(b, dict) and b.get('type') == 'tool_result' and b.get('tool_use_id') in uses:
                        m = re.search(r'(?:running in background with|moved to the background \()\s*ID: (\w+)', json.dumps(b.get('content')))
                        if m:
                            ids[m.group(1)] = uses[b['tool_use_id']]
                            began[m.group(1)] = sent.get(b['tool_use_id'], 0)
                    if isinstance(b, dict) and b.get('type') == 'tool_use' and b.get('name') == 'Bash':
                        i = b.get('input') or {}
                        if i.get('description'):
                            uses[b.get('id')] = i['description']
                            sent[b.get('id')] = _epoch(ev.get('timestamp'))
                            rows.append((re.sub(r'\s+', ' ', i.get('command', '')).strip(), i['description']))
        _DESC.update(key=key, map=rows, ids=ids, began=began)
    if jid in _DESC['ids'] or not cmd:
        return _DESC['ids'].get(jid, '')
    probe = cmd.rstrip('…')[:60]
    for c, d in reversed(_DESC['map']):
        if c.startswith(probe):
            return d
    return ''


LOCAL_BACKGROUND = {'reading the conversation', 'deciding: local or claude', 'adding what it knows',
                    'summarising progress'}


def local_jobs() -> list:
    now, out = time.time(), []
    for jid, j in LOCAL_JOBS.items():
        if j['end'] and now - j['end'] > 900:
            continue
        if j['what'] in LOCAL_BACKGROUND or j['end']:   # housekeeping, or done: its answer is in the chat
            continue
        steps = [{'k': 'do', 't': 'asked: ' + j['prompt']}] if j['prompt'] and j['prompt'] != 'ok' else []
        if j['out'].strip():
            steps.append({'k': 'say', 't': j['out'].strip()})
        out.append({'id': jid, 'kind': 'local', 'type': local_model(), 'what': j['what'],
                    'running': j['end'] is None, 'age_s': int(now - (j['end'] or j['start'])),
                    'steps': steps, 'n_steps': len(steps)})
    return out


# ---- the voice (v489) -----------------------------------------------------------------
# One voice, not a list (the human, 2026-12-26): your own when VOICE_CMD is set, else Kokoro's Heart, else the Piper
# voice the installer can add. VOICE_CMD is any program that reads a sentence on stdin and writes a 16-bit mono WAV to
# stdout. With none of them, or when one fails, the phone or browser reads with its own voice (SrvTTS in app.js).
VOICE_DIR = paths.VOICES
PIPER = VOICE_DIR / 'en_US-lessac-high.onnx'
KOKORO_DIR = VOICE_DIR / 'kokoro'
_VOICE_CACHE, _VOICE_LOCK = {}, threading.Lock()


def server_voices() -> list:
    """The one voice this machine reads with, as a list of one, or none."""
    if CONF.get('VOICE_CMD', '').strip():
        return [{'id': 'own', 'label': 'Your own'}]
    if (KOKORO_DIR / 'kokoro-v1.0.onnx').is_file() and (KOKORO_DIR / 'voices-v1.0.bin').is_file():
        return [{'id': 'natural', 'label': 'Heart'}]
    return [{'id': 'computer', 'label': 'Konputer'}] if PIPER.is_file() else []


# Every sentence at the same loudness (session 26): scaling by the single highest peak left some
# 5 dB under their neighbours. Level the voiced part, then round the peaks off below the ceiling.
SPEECH_RMS, KNEE, CEIL = 0.126, 0.6, 0.85       # -18 dB; a full-scale WAV crackles on a phone speaker


def soften(a, sr):
    """Roll the harsh top off (session 28: 'warm' had 5x the energy above 6 kHz of 'computer' and read as crackle
    on a phone speaker). A smooth shelf from 5 kHz down to half gain at 8 kHz, no filter ringing."""
    import numpy as np
    if a.size < 64:
        return a
    S = np.fft.rfft(a)
    f = np.fft.rfftfreq(a.size, 1.0 / sr)
    t = np.clip((f - 5000.0) / 3000.0, 0.0, 1.0)
    S *= 1.0 - 0.5 * (t * t * (3.0 - 2.0 * t))
    return np.fft.irfft(S, a.size).astype(np.float32)


def level(audio, sr=22050):
    import numpy as np
    a = soften(np.asarray(audio, dtype=np.float32), sr)
    voiced = a[np.abs(a) > 0.02 * (float(np.abs(a).max()) if a.size else 0)]
    if not voiced.size:
        return a
    a = a * (SPEECH_RMS / float(np.sqrt((voiced ** 2).mean())))
    over = np.abs(a) > KNEE
    a[over] = np.sign(a[over]) * (KNEE + (CEIL - KNEE) * np.tanh((np.abs(a[over]) - KNEE) / (CEIL - KNEE)))
    return a


def level_wav(wav: bytes) -> bytes:
    """A 16-bit mono WAV, levelled."""
    import io
    import wave
    import numpy as np
    with wave.open(io.BytesIO(wav)) as r:
        params, raw = r.getparams(), r.readframes(r.getnframes())
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setparams(params)
        w.writeframes((level(np.frombuffer(raw, '<i2') / 32767, params.framerate) * 32767).astype('<i2').tobytes())
    return buf.getvalue()


def kokoro_wav(text: str, rate: float) -> bytes:
    import io
    import wave
    import numpy as np
    import onnxruntime as ort
    from kokoro_onnx import Kokoro
    with _VOICE_LOCK:                          # one sentence at a time
        k = _VOICE_CACHE.get('kokoro')
        if k is None:
            o = ort.SessionOptions()
            o.intra_op_num_threads = min(4, os.cpu_count() or 4)      # all six cores were slower than four (v489)
            k = _VOICE_CACHE['kokoro'] = Kokoro.from_session(
                ort.InferenceSession(str(KOKORO_DIR / 'kokoro-v1.0.onnx'), o, providers=['CPUExecutionProvider']),
                str(KOKORO_DIR / 'voices-v1.0.bin'))
        audio, sr = k.create(text, voice='af_heart', speed=max(0.5, min(2.0, rate)), lang='en-us')
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((level(audio, sr) * 32767).astype('<i2').tobytes())
    return buf.getvalue()


def own_wav(text: str) -> bytes:
    import shlex
    with _VOICE_LOCK:
        r = subprocess.run(shlex.split(CONF['VOICE_CMD']), input=text.encode(), capture_output=True, timeout=30)
    if r.returncode or r.stdout[:4] != b'RIFF':
        raise RuntimeError(f'VOICE_CMD gave no WAV (exit {r.returncode})')
    return level_wav(r.stdout)


def piper_wav(text: str, rate: float) -> bytes:
    import io
    import wave
    from piper import PiperVoice, SynthesisConfig
    with _VOICE_LOCK:
        v = _VOICE_CACHE.get('piper')
        if v is None:
            v = _VOICE_CACHE['piper'] = PiperVoice.load(str(PIPER))
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as w:
            # normalised to full scale the WAV crackles on a phone speaker; 0.7 leaves headroom.
            # Lower noise_scale / noise_w_scale = a smoother, less gravelly voice than Piper's defaults.
            v.synthesize_wav(text, w, syn_config=SynthesisConfig(
                length_scale=1.04 / max(0.5, min(2.0, rate)), noise_scale=0.45, noise_w_scale=0.6,
                normalize_audio=True, volume=0.7))
        return level_wav(buf.getvalue())


_VOICE_USE = {'making': 0, 'until': 0.0}
_VOICE_USE_LOCK = threading.Lock()


def voice_busy() -> bool:
    """Is a sentence being made, or still playing on the phone (by its length), or only just over?"""
    return _VOICE_USE['making'] > 0 or time.monotonic() < _VOICE_USE['until'] + 1.5


def wav_seconds(wav: bytes) -> float:
    import io
    import wave
    with wave.open(io.BytesIO(wav)) as r:
        return r.getnframes() / r.getframerate()


def tts_wav(text: str, rate: float = 1.0) -> bytes:
    with _VOICE_USE_LOCK:
        _VOICE_USE['making'] += 1
    try:
        wav = _tts_wav(text, rate)
        with _VOICE_USE_LOCK:                  # sentences are made ahead and play one after another
            _VOICE_USE['until'] = max(time.monotonic(), _VOICE_USE['until']) + wav_seconds(wav)
        return wav
    finally:
        with _VOICE_USE_LOCK:
            _VOICE_USE['making'] -= 1


def _tts_wav(text: str, rate: float) -> bytes:
    got = server_voices()
    if not got:
        raise RuntimeError('no voice on this machine')
    return {'own': lambda: own_wav(text), 'natural': lambda: kokoro_wav(text, rate), 'computer': lambda: piper_wav(text, rate)}[got[0]['id']]()


class Handler(BaseHTTPRequestHandler):
    server_version = 'comms/1'

    def log_message(self, fmt, *args):  # quiet; turns go to TURN_LOG
        pass

    def _trusted_peer(self) -> bool:
        """Is the caller on a network we have decided to trust wholesale?

        Off by default. When COMMS_TRUST_PRIVATE=1 the token is waived for callers on a
        private network — loopback, RFC1918, and the Tailscale CGNAT range, which Python's
        is_private does NOT cover, so it is named here.

        This waives auth for TOOL EXECUTION too, which is the whole point and the whole risk:
        anything that can reach the listening address can run commands as this user, with no
        credential. That is only defensible because the listener is on a LAN and a tailnet the
        owner controls. Never set this on a host with a public address.

        A request arriving through `tailscale serve` is proxied from loopback, so it lands here
        as 127.0.0.1 and is trusted by the loopback rule rather than by the tailnet one.
        """
        if CONF.get('COMMS_TRUST_PRIVATE', '0') != '1':
            return False
        try:
            ip = ipaddress.ip_address(self.client_address[0])
        except (ValueError, IndexError):
            return False
        return ip.is_private or ip in ipaddress.ip_network('100.64.0.0/10')

    def _authed(self) -> bool:
        if self._trusted_peer():
            return True
        tok = CONF['COMMS_TOKEN']
        got = self.headers.get('X-Voice-Token', '')
        return bool(tok) and secrets.compare_digest(got, tok)

    def _authed_query(self) -> bool:
        """Header auth, or ?t= for this one route.

        EventSource cannot set request headers, so the live board has no way to send
        X-Voice-Token. The pairing redirect already puts the token in a URL, so the exposure
        is the same one that already exists — but keep this to endpoints that are read-only,
        which is why it is not on _authed. Note COMMS_HOST may put the listener on a LAN, so
        a ?t= here can cross the wire in plaintext; that is the posture COMMS_TRUST_PRIVATE
        already assumes, and callers it trusts never need to send the token at all.
        """
        if self._authed():
            return True
        tok = CONF['COMMS_TOKEN']
        got = (parse_qs(urlparse(self.path).query).get('t') or [''])[0]
        return bool(tok) and secrets.compare_digest(got, tok)

    def _muster_stream(self):
        """Tail the muster event feed as SSE.

        Touching `watch` is what tells the emit hook to write at all, and refreshing it is
        what keeps it writing — so a feed nobody is reading costs each hook a single stat.
        It is deliberately never deleted here: several boards may be open at once, and the
        hook expires a stale marker on its own after MUSTER_FEED_WATCH_TTL.
        """
        MUSTER_DIR.mkdir(parents=True, exist_ok=True)
        watch, events = MUSTER_DIR / 'watch', MUSTER_DIR / 'events.jsonl'
        watch.touch()
        events.touch(exist_ok=True)
        self._sse_head()
        try:
            with events.open() as f:
                f.seek(0, 2)                      # only what happens from here on
                beat = time.time()
                while True:
                    line = f.readline()
                    if line.strip():
                        self.wfile.write(b'data: ' + line.strip().encode() + b'\n\n')
                        self.wfile.flush()
                        continue
                    time.sleep(0.25)
                    now = time.time()
                    if now - beat >= 10:
                        beat = now
                        watch.touch()             # keep the emitters awake
                        self.wfile.write(b': keep-alive\n\n')
                        self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _sse_head(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('X-Accel-Buffering', 'no')
        self.end_headers()

    _SSE_LOCK = threading.Lock()   # the hand-off line is written from its own thread

    def _beat(self, every: float = 8.0):
        """An SSE comment every few seconds until the returned event is set, so the phone can
        tell a long think from a dead link."""
        stop = threading.Event()
        def run():
            while not stop.wait(every):
                try:
                    with self._SSE_LOCK:
                        if stop.is_set():
                            return
                        self.wfile.write(b': beat\n\n')
                        self.wfile.flush()
                except (OSError, ValueError):
                    return
        threading.Thread(target=run, daemon=True).start()
        return stop

    def _sse(self, event, data):
        try:
            with self._SSE_LOCK:
                self.wfile.write(f'event: {event}\ndata: {json.dumps(data)}\n\n'.encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_apk(self):
        apk = paths.APK
        if not apk.is_file():
            self._json(404, {'error': 'not built, run voice/android/build.sh'})
            return
        data = apk.read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', 'application/vnd.android.package-archive')
        self.send_header('Content-Disposition', 'attachment; filename="konputer.apk"')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _serve_download(self):
        """One listed project file as an attachment. A plain link cannot set headers, hence ?t=."""
        arg = (parse_qs(urlparse(self.path).query).get('path') or [''])[0]
        # The one ignored file that may be saved: the built installer (the human, session 21). It holds
        # the token, and this route already asked for it. Same name from any project.
        apk = paths.APK
        if arg == 'voice/dist/konputer.apk':
            p = apk if apk.is_file() else None
        else:
            p = notes.download_path(CONF['PROJECT_DIR'], arg)
        if not p or p.stat().st_size > 100 * 1024 * 1024:
            self._json(404, {'error': 'no such file'})
            return
        data = p.read_bytes()
        log_turn('download', arg + (' view' if 'view=1' in self.path else ''), 0.0)
        # ?view=1 on a picture: its own type, inline, so the reader shows it (s29). Raster only: an
        # SVG can carry script, so it stays a download.
        pic = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif',
               '.webp': 'image/webp', '.bmp': 'image/bmp'}.get(p.suffix.lower())
        view = pic and (parse_qs(urlparse(self.path).query).get('view') or [''])[0] == '1'
        self.send_response(200)
        self.send_header('Content-Type', pic if view else 'application/vnd.android.package-archive' if p.suffix == '.apk'
                         else 'application/octet-stream')
        self.send_header('Content-Disposition', ('inline' if view else 'attachment') + "; filename*=UTF-8''" + quote(Path(arg).name, safe=''))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        tok = REQ_PROJECT.set(request_project(self.headers, urlparse(self.path).query))
        try:
            self._do_GET()
        finally:
            REQ_PROJECT.reset(tok)

    def do_POST(self):
        own = addons.route('POST', self.path.split('?')[0])
        if own:
            own(self)
            return
        tok = REQ_PROJECT.set(request_project(self.headers, urlparse(self.path).query))
        try:
            self._do_POST()
        finally:
            REQ_PROJECT.reset(tok)

    def _do_GET(self):
        path = self.path.split('?')[0]
        own = addons.route('GET', path)
        if own:
            own(self)
            return
        if path == '/api/health':
            self._json(200, {'ok': True, 'model': CONF['STT_MODEL'],
                             'model_loaded': _model is not None,
                             'session': session_file().is_file()})
            return
        if path == '/api/download':
            if not self._authed_query():
                self._json(401, {'error': 'bad token'})
                return
            self._serve_download()
            return
        if path == '/api/lan':                    # this computer's address at home, for Route.java when it had to go round
            import homedoor
            self._json(200, {'lan': homedoor.lan_ip()})
            return
        if path == '/api/build':                  # two file times, nothing private: reload.js watches them
            self._json(200, app_build())
            return
        if path in ('/api/transcript', '/api/status', '/api/last', '/api/models', '/api/brains',
                    '/api/sessions', '/api/agents', '/api/turn', '/api/voices', '/api/logs', '/api/away', '/api/briefing', '/api/persona',
                    '/api/feed', '/api/files', '/api/file', '/api/prompts', '/api/skills', '/api/skill', '/api/words',
                    '/api/commands', '/api/tasks', '/api/widgets', '/api/lists', '/api/favs', '/api/where'):
            if not self._authed():
                self._json(401, {'error': 'bad token'})
                return
            if path == '/api/where':                  # the two addresses to type, for the Connection settings
                self._json(200, addresses())
                return
            if path == '/api/commands':               # the commands window: the list, no turn, no chat
                self._json(200, {'text': commands_text()})
                return
            if path == '/api/prompts':
                hide = time.time() - MODEL_SWITCH['at'] < 20       # a model switch answers its own question
                self._json(200, {'prompts': [{k: v for k, v in p.items() if k != 'pane'} for p in engine_asks() + desk_prompts()
                                             if not (hide and _is_model_prompt(p))]})
                return
            if path == '/api/transcript':
                q = parse_qs(urlparse(self.path).query)
                try:
                    before = float((q.get('before') or ['0'])[0] or 0)
                except ValueError:
                    self._json(400, {'error': 'before must be a number'})
                    return
                past = (q.get('session') or [''])[0]
                if past and not re.fullmatch(r'[A-Za-z0-9-]{1,64}', past):
                    self._json(400, {'error': 'bad session'})
                    return
                self._json(200, session_page(past, before) if before or past else screen_page())
            elif path == '/api/favs':                 # starred projects, one list for every device (s30)
                self._json(200, {'favs': favs_read()})
            elif path == '/api/feed':                 # polled every second or so: the stamp only
                sid = effective_sid() or ''
                self._json(200, {'session': sid, 'feed': feed_stamp(sid)})
            elif path in ('/api/files', '/api/file'):
                arg = (parse_qs(urlparse(self.path).query).get('path') or [''])[0]
                got = (notes.browse if path == '/api/files' else notes.peek)(CONF['PROJECT_DIR'], arg)
                self._json(200 if got else 404, got or {'error': 'no such file'})
            elif path == '/api/words':                # the app keyboard's word list; v = the one the phone holds
                v = (parse_qs(urlparse(self.path).query).get('v') or [''])[0][:32]
                self._json(200, spell.pack(str(CONF['PROJECT_DIR']), v))
            elif path == '/api/skills':
                self._json(200, {'project': project_name(), 'skills': skills.public(CONF['PROJECT_DIR'])})
            elif path == '/api/skill':
                arg = (parse_qs(urlparse(self.path).query).get('name') or [''])[0]
                got = skills.text(CONF['PROJECT_DIR'], arg)
                self._json(200 if got else 404, got or {'error': 'no such skill'})
            elif path == '/api/logs':
                # ?project=<name> (default: current) & name=<file or sid prefix> to read one
                q = parse_qs(urlparse(self.path).query)
                proj = (q.get('project') or [''])[0] or project_name()
                pdir = registered_projects().get(proj) or (CONF['PROJECT_DIR'] if proj == project_name() else '')
                if not pdir:
                    self._json(404, {'error': 'no such project'})
                elif q.get('name'):
                    self._json(200, {'project': proj, 'text': sessionlog.read_log(pdir, q['name'][0])})
                else:
                    self._json(200, {'project': proj, 'dir': str(sessionlog.log_dir(pdir)),
                                     'logs': sessionlog.list_logs(pdir)})
            elif path == '/api/briefing':     # the night digest's briefing, once (s30)
                self._json(200, {'text': briefing_once()})
            elif path == '/api/away':
                # ?since=<epoch seconds>: one spoken sentence on what Claude did meanwhile
                q = parse_qs(urlparse(self.path).query)
                try:
                    since = float((q.get('since') or ['0'])[0])
                except ValueError:
                    self._json(400, {'error': 'since must be epoch seconds'})
                    return
                self._json(200, {'text': away_summary(since)})
            elif path == '/api/brains':
                self._json(200, brains_report())
            elif path == '/api/models':
                self._json(200, {'models': models_report()})
            elif path == '/api/persona':
                self._json(200, {'persona': get_persona()})
            elif path == '/api/sessions':
                if 'projects=1' in self.path:   # one project, one chat: the picker needs only the projects
                    self._json(200, {'target': read_target(), 'sessions': [], 'projects': projects_report()})
                else:
                    self._json(200, sessions_report())
            elif path == '/api/agents':
                self._json(200, agents_report())
            elif path == '/api/turn':             # the activity panel: what it is on, and what it changed
                q = parse_qs(urlparse(self.path).query)
                f, k = (q.get('f') or [''])[0], (q.get('k') or ['0'])[0]      # k steps back in git (touch.past)
                k = int(k) if re.fullmatch(r'\d{1,3}', k) else 0
                i = (q.get('i') or [''])[0]                                    # one action of it, in words
                self._json(200, turn_why(k, int(i)) if re.fullmatch(r'\d{1,5}', i) else turn_past(k, f) if k else turn_report(f))
            elif path == '/api/tasks':
                self._json(200, tasks_read())
            elif path == '/api/lists':            # the lists panel (lists.py): to do and phone checks
                self._json(200, lists.read(CONF['PROJECT_DIR']))
            elif path == '/api/widgets':          # the active project's widgets (widgets.py)
                self._json(200, {**widgets.collect(CONF['PROJECT_DIR'], STATE_DIR), 'working': working()})
            elif path == '/api/voices':
                self._json(200, {'voices': server_voices()})
            elif path == '/api/last':
                name = chat_name()
                model = _claude_model(effective_sid() or '', short=True) if LAST.get('kind') in _CLAUDE_KINDS else ''
                self._json(200, {'in_flight': TURN_LOCK.locked(), 'name': name,
                                 'last': dict(LAST, name=name, model=model)})   # the tag, for a reply shown on return (s25)
            else:
                self._json(200, status_report())
            return
        if path.startswith('/pair/'):
            # The one-time link. No auth header: the nonce IS the credential, and it dies here.
            kind = pair_consume(path[len('/pair/'):])
            if not kind:
                self._json(404, {'error': 'this pairing link has expired or was already used'})
                return
            if kind == 'web':
                # Into the web app; the page stores the token and scrubs it from the URL at once.
                self.send_response(302)
                self.send_header('Location', f"/?t={CONF['COMMS_TOKEN']}")
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            self._serve_apk()
            return
        if path == '/api/muster/profiles':
            if not self._authed_query():
                self._json(401, {'error': 'bad token'})
                return
            # `?at=<unix seconds>` asks what the fleet looked like then, rather than now. The board
            # uses it during playback, so the rigs on screen are the ones that existed at the mark
            # and carry the measurements they had — without it, playback replayed a week of
            # movement over today's bodies, and a project registered on Thursday was already on
            # the board on Monday.
            at = (parse_qs(urlparse(self.path).query).get('at') or [''])[0]
            if at:
                body = muster_profiles_at(at)
                if body is None:
                    self._json(400, {'error': 'bad mark'})
                    return
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Cache-Control', 'no-cache')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            profiles_refresh()
            if not MUSTER_PROFILES.is_file():
                self._json(202, {'building': True})
                return
            body = MUSTER_PROFILES.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == '/api/muster/history':
            # the playback stream: one JSON line per event, oldest first
            if not self._authed_query():
                self._json(401, {'error': 'bad token'})
                return
            q = parse_qs(urlparse(self.path).query)
            args = [sys.executable, str(MUSTER_HISTORY), 'events']
            for key, flag in (('from', '--since'), ('to', '--until'), ('project', '--project')):
                v = (q.get(key) or [''])[0]
                if v and re.fullmatch(r'[\w:.+-]{1,40}', v):
                    args += [flag, v]
            try:
                out = subprocess.run(args, timeout=180, capture_output=True).stdout
            except (OSError, subprocess.SubprocessError):
                out = b''
            self.send_response(200)
            self.send_header('Content-Type', 'application/x-ndjson')
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('Content-Length', str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        if path == '/api/muster/stream':
            if not self._authed_query():
                self._json(401, {'error': 'bad token'})
                return
            self._muster_stream()
            return
        if path == '/app.apk' and (paths.REPO / 'voice/dist/konputer-any.apk').is_file():
            body = (paths.REPO / 'voice/dist/konputer-any.apk').read_bytes()      # for every konputer: no address, no key inside
            self.send_response(200)
            self.send_header('Content-Type', 'application/vnd.android.package-archive')
            self.send_header('Content-Disposition', 'attachment; filename="konputer.apk"')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        seg = unquote(path).strip('/')
        if seg and '/' not in seg and not static_file(path) and seg in _registered_cached():
            path = '/index.html'                  # /bookshelf: the app, opened in that project (s29)
        hit = static_file(path)
        if not hit and re.fullmatch(r'[a-z0-9][a-z0-9-]*', seg) and 'text/html' in (self.headers.get('Accept') or ''):
            self.send_response(302)               # a page left open on a project that is gone: the app, not a bare error
            self.send_header('Location', '/')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if hit:
            f, ctype = hit
            made = app_build()                    # before the read: a change in between makes it old, not new
            body = stamp_build(f, f.read_bytes(), made)
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            suf = f.suffix.lstrip('.').lower()
            self.send_header('Cache-Control',
                             'no-cache' if suf in NO_CACHE else 'public, max-age=86400')
            self.end_headers()
            self.wfile.write(body)
            return
        self._json(404, {'error': 'not found'})

    def _do_POST(self):
        path = self.path.split('?')[0]
        if path not in ('/api/turn', '/api/cancel', '/api/preview', '/api/stream', '/api/model', '/api/model-check', '/api/effort', '/api/project', '/api/brains', '/api/router', '/api/local-model', '/api/model-slot', '/api/cloud-provider', '/api/signin', '/api/tts',
                        '/api/persona', '/api/session', '/api/pair/new', '/api/wrapup', '/api/upload', '/api/capture', '/api/clientlog', '/api/prompt', '/api/skill', '/api/tasks', '/api/lists', '/api/favs'):
            self._json(404, {'error': 'not found'})
            return
        if not self._authed():
            self._json(401, {'error': 'bad token'})
            return
        if path == '/api/favs':                   # {favs: [...]} replaces the list; {add: [...]} merges (s30)
            try:
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length) or b'{}')
            except (ValueError, AttributeError):
                self._json(400, {'error': 'bad json'})
                return
            self._json(200, {'favs': favs_write(body.get('favs'), body.get('add'))})
            return
        if path == '/api/pair/new':
            try:
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
                nonce = pair_issue(str(body.get('kind', 'apk')))
            except (ValueError, TypeError) as e:
                self._json(400, {'error': str(e)})
                return
            self._json(200, {'nonce': nonce, 'path': f'/pair/{nonce}', 'expires_in': PAIR_TTL})
            return
        if path == '/api/session':
            try:
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length) or b'{}')
                sid = str(body.get('sid', '')).strip()
                proj = str(body.get('project', '') or '').strip()
            except (ValueError, AttributeError):
                self._json(400, {'error': 'bad json'})
                return
            if proj and proj != project_name():
                if CURRENT.get('proc') is not None:
                    self._json(409, {'error': 'a turn is running'})
                    return
                with BUSY:                              # a project switch: no restart mid-way
                    if not apply_project(proj):
                        self._json(404, {'error': 'no such project'})
                        return
                    sess = ensure_session(proj) if sid == DESK else 'n/a'   # the desk must exist to land on it
                    log_turn('project', f'{proj} session={sess}', 0.0)
                REQ_PROJECT.set(proj)                   # the rest of this request is the new project's (s29)
            if sid != DESK and not (_UUID.match(sid) and
                                    status.session_paths(CONF, sid)[0].is_file()):
                self._json(404, {'error': 'no such session'})
                return
            write_target(sid)
            log_turn('target', sid, 0.0)
            self._json(200, {'target': sid, 'name': chat_name()})
            return
        if path == '/api/prompt':
            # json only: a web page elsewhere cannot send that without a preflight we never answer
            if not (self.headers.get('Content-Type') or '').startswith('application/json'):
                self._json(415, {'error': 'json only'})
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
                args = str(body['project']), str(body['id']), body['choice']
            except (ValueError, KeyError, TypeError):
                self._json(400, {'error': 'bad json'})
                return
            self._json(200, answer_prompt(*args))
            return
        if path == '/api/lists':                  # a phone check ticked by hand
            try:
                b = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
                ok = lists.tick(CONF['PROJECT_DIR'], str(b['key']), bool(b.get('done')))
            except (ValueError, KeyError, TypeError, AttributeError, OSError):
                self._json(400, {'error': 'bad tick'})
                return
            self._json(200 if ok else 409, {'ok': ok})
            return
        if path == '/api/tasks':
            # a tick from the phone, or a [[mod:tasks]] marker's set / done (tasks_apply)
            try:
                length = int(self.headers.get('Content-Length') or 0)
                d = tasks_apply(json.loads(self.rfile.read(length) or b'{}'))
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                self._json(400, {'error': 'bad tick'})
                return
            self._json(200, d)
            return
        if path == '/api/model-check':            # which exact version the picked model is (s31)
            mid = check_model()
            log_turn('model', f'check {model_name()} -> {mid or "no answer"}', 0.0)
            self._json(200 if mid else 502, {'id': mid})
            return
        if path == '/api/model':
            try:
                length = int(self.headers.get('Content-Length') or 0)
                name = str(json.loads(self.rfile.read(length) or b'{}').get('name', '')).strip()
            except (ValueError, AttributeError):
                self._json(400, {'error': 'bad json'})
                return
            if name not in verbs.MODELS:
                self._json(400, {'error': 'unknown model', 'known': sorted(verbs.MODELS)})
                return
            set_model(name)
            log_turn('model', f'api set {name}', 0.0)
            self._json(200, {'model': name})
            return
        if path == '/api/project':
            # {action: switch|new|retire, name, confirm}. new/retire run the fleet script that
            # /commission uses; retire only unregisters — the folder is never deleted from here.
            try:
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length) or b'{}')
                action = str(body.get('action', '')); name = str(body.get('name', '')).strip()
            except (ValueError, AttributeError):
                self._json(400, {'error': 'bad json'})
                return
            if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?', name or ''):
                self._json(400, {'error': 'names are lowercase letters, digits and inner hyphens'})
                return
            if action == 'switch':
                msg = switch_project(name)
                self._json(200 if msg.startswith('Now on') else 409, {'message': msg, 'project': project_name()})
                return
            script = paths.REPO / 'tools' / 'fleet' / 'new-project.sh'
            if action == 'new':
                if name in registered_projects():
                    self._json(409, {'error': f'{name} already exists'})
                    return
                args = [str(script), name]
            elif action == 'retire':
                if str(body.get('confirm', '')) != name:
                    self._json(400, {'error': 'type the project name to confirm'})
                    return
                if name == project_name() or registered_projects().get(name) == HOME_PROJECT['PROJECT_DIR']:
                    self._json(409, {'error': 'switch away from it first; the home project stays'})
                    return
                args = [str(script), '--retire', name]
            else:
                self._json(400, {'error': 'unknown action'})
                return
            with BUSY:                              # the fleet script and the switch after it
                if script.is_file():
                    try:
                        p = subprocess.run(['bash'] + args, capture_output=True, text=True, timeout=180)
                    except (OSError, subprocess.SubprocessError) as e:
                        self._json(500, {'error': str(e)})
                        return
                    ok, tail = p.returncode == 0, [l.strip() for l in (p.stdout + p.stderr).splitlines() if l.strip()][-6:]
                else:
                    wrong = light_project(action, name)
                    if wrong:
                        self._json(500, {'error': wrong})
                        return
                    ok, tail = True, []
                log_turn('project-' + action, name, 0.0)
                msg = ''
                if action == 'new' and name in registered_projects():
                    msg = switch_project(name)          # a new project is where you want to be next
            self._json(200 if ok else 500,
                       {'ok': ok, 'log': tail, 'message': msg, 'project': project_name()})
            return
        if path == '/api/wrapup':
            if not self._authed():
                self._json(401, {'error': 'bad token'})
                return
            with BUSY:                              # wrap-up work: no restart mid-way
                ok, msg, old, new = clear_desk()
            self._json(200 if ok else 409, {'ok': ok, 'old': old, 'sid': new, 'error': '' if ok else msg})
            return
        if path == '/api/tts':
            try:
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length) or b'{}')
                text = str(body.get('text', '')).strip()[:1200]
                rate = float(body.get('rate') or 1.0)
            except (ValueError, AttributeError, TypeError):
                self._json(400, {'error': 'bad json'})
                return
            if not text:                           # whatever voice an older page names, there is one
                self._json(400, {'error': 'empty text'})
                return
            try:
                wav = tts_wav(text, rate)
            except Exception as e:                 # a missing model or a piper error: the page falls back
                self._json(500, {'error': f'tts: {e}'})
                return
            self.send_response(200)
            self.send_header('Content-Type', 'audio/wav')
            self.send_header('Content-Length', str(len(wav)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(wav)
            return
        if path == '/api/local-model':
            try:
                length = int(self.headers.get('Content-Length') or 0)
                name = str(json.loads(self.rfile.read(length) or b'{}').get('name', '')).strip()
            except (ValueError, AttributeError):
                self._json(400, {'error': 'bad json'})
                return
            if not valid_quick(name):
                self._json(400, {'error': 'not installed', 'installed': installed_local_models()})
                return
            if cloud.is_cloud(name):               # sets that provider's model, never the provider
                set_cloud_model(name)
            else:
                scoped_w(LOCAL_MODEL_FILE).write_text(name)
            log_turn('local-model', name, 0.0)
            if not cloud.is_cloud(name):
                local_prewarm()
            self._json(200, {'local_model': local_model(), 'cloud_provider': cloud_provider(), 'cloud_model': cloud_model()})
            return
        if path == '/api/brains':                     # {id}: that one answers here from now on; {background}: 'local' or '' (off)
            try:
                body = json.loads(self.rfile.read(min(int(self.headers.get('Content-Length') or 0), 1000)) or b'{}')
                b = str(body.get('id', ''))
                back = body.get('background')
                key = str(body.get('key') or '').strip()
                first = body.get('first') is True
            except (ValueError, AttributeError, TypeError):
                b, back, key, first = '', None, '', False
            if back in ('', 'local') and (not back or brain_have('local')):
                background_set(bool(back))
                log_turn('brain', f'background -> {back or "off"}', 0.0)
                self._json(200, brains_report())
                return
            if key:                                   # a Gemini or Groq key from the first screen: kept like "gemini key ...", never logged
                if b not in cloud.PROVIDERS or not re.fullmatch(r'[\x21-\x7e]{20,300}', key):
                    self._json(400, {'error': 'That does not look like a key. Copy it again from the page.'})
                    return
                cloud.set_key(STATE_DIR, b, key)
                cloud.drop_cache()
            if b not in BRAINS or not brain_have(b):
                self._json(400, {'error': 'no such brain here'})
                return
            if working():                             # the running turn still belongs to the one before
                self._json(409, {'error': 'It is still working. Switch when it is done.'})
                return
            brain_set(b, first)
            log_turn('brain', f'{project_name()} -> {b}', 0.0)
            self._json(200, brains_report())
            return
        if path == '/api/signin':                     # {do: start | state} or {code}: Claude Code's own login (signin.py); the code is never logged
            try:
                body = json.loads(self.rfile.read(min(int(self.headers.get('Content-Length') or 0), 4000)) or b'{}')
                do, given = str(body.get('do', '')), body.get('code')
            except (ValueError, AttributeError, TypeError):
                do, given = '', None
            got = signin.code(str(given)) if given is not None else signin.start(CONF['CLAUDE_BIN']) if do == 'start' else signin.state(CONF['CLAUDE_BIN'])
            if given is not None or do == 'start':
                log_turn('signin', ('code ' if given is not None else 'start ') + ('failed' if 'error' in got else 'ok'), 0.0)
            self._json(200, got)
            return
        if path == '/api/cloud-provider':
            try:
                length = int(self.headers.get('Content-Length') or 0)
                prov = str(json.loads(self.rfile.read(length) or b'{}').get('provider', '')).strip().lower()
            except (ValueError, AttributeError):
                self._json(400, {'error': 'bad json'})
                return
            if prov != 'claude' and not (prov in cloud.PROVIDERS and cloud.has_key(STATE_DIR, prov)):
                self._json(400, {'error': 'unknown provider or no key', 'known': ['claude'] + [p for p in cloud.PROVIDERS if cloud.has_key(STATE_DIR, p)]})
                return
            scoped_w(CLOUD_PROVIDER_FILE).write_text(prov)
            log_turn('cloud-provider', prov, 0.0)
            self._json(200, {'cloud_provider': cloud_provider(), 'cloud_model': cloud_model()})
            return
        if path == '/api/model-slot':
            try:
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length) or b'{}')
                row, idx, mid = body.get('row'), body.get('index'), str(body.get('id', '')).strip()
            except (ValueError, AttributeError):
                self._json(400, {'error': 'bad json'})
                return
            if row not in cloud.ROWS or row not in model_slots() or not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx <= 2:
                self._json(400, {'error': 'bad row or index'})
                return
            if mid not in model_shelf()[row]:
                self._json(400, {'error': 'not on the shelf'})
                return
            cloud.save_slots(STATE_DIR, cloud.set_slot(model_slots(), row, idx, mid))
            log_turn('model-slot', f'{row}[{idx}]={mid}', 0.0)
            self._json(200, {'slots': slots_report()})
            return
        if path == '/api/skill':
            try:
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length) or b'{}')
                name, on = str(body.get('name', '')), body.get('on')
                if not isinstance(on, bool):
                    raise ValueError('on must be true or false')
                got = skills.switch(CONF['PROJECT_DIR'], name, on)
            except (ValueError, AttributeError, OSError) as e:
                self._json(400, {'error': str(e)})
                return
            log_turn('skill', f'{name} {"on" if on else "off"}', 0.0)
            self._json(200, got)
            return
        if path == '/api/capture':
            try:
                length = int(self.headers.get('Content-Length') or 0)
                saved = capture_chat(json.loads(self.rfile.read(length) or b'{}'))
            except (ValueError, OSError, subprocess.SubprocessError) as e:
                self._json(400, {'error': str(e)[:200]})
                return
            log_turn('upload', saved, 0.0)
            self._json(200, {'path': saved, 'name': Path(saved).name, 'pending': [a['name'] for a in PENDING_ATTACH]})
            return
        if path == '/api/upload':
            qs = parse_qs(self.path.partition('?')[2])
            if qs.get('drop'):
                ok = attach_drop(qs['drop'][0])
                self._json(200, {'dropped': ok, 'pending': [a['name'] for a in PENDING_ATTACH]})
                return
            try:
                length = int(self.headers.get('Content-Length') or 0)
                if not 0 < length <= UPLOAD_MAX:
                    raise ValueError(f'size must be 1 byte to {UPLOAD_MAX // 2**20} MB')
                name = unquote(self.headers.get('X-File-Name') or 'upload')
                saved = attach_save(name, self.rfile.read(length))
            except (ValueError, OSError) as e:
                self._json(400, {'error': str(e)})
                return
            log_turn('upload', saved, 0.0)
            self._json(200, {'path': saved, 'pending': [a['name'] for a in PENDING_ATTACH]})
            return
        if path == '/api/persona':
            try:
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length) or b'{}')
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                self._json(400, {'error': 'bad json'})
                return
            p = set_persona(body)
            log_turn('persona', 'api set ' + persona_summary(p), 0.0)
            self._json(200, {'persona': p})
            return
        if path == '/api/router':
            try:
                length = int(self.headers.get('Content-Length') or 0)
                mode = str(json.loads(self.rfile.read(length) or b'{}').get('mode', ''))
            except (ValueError, AttributeError):
                self._json(400, {'error': 'bad json'})
                return
            if mode not in ROUTER_MODES:
                self._json(400, {'error': 'mode is ' + ', '.join(ROUTER_MODES)})
                return
            set_router(mode); log_turn('router', f'api set {mode}', 0.0)
            self._json(200, {'router': mode})
            return
        if path == '/api/effort':
            try:
                length = int(self.headers.get('Content-Length') or 0)
                lvl = str(json.loads(self.rfile.read(length) or b'{}').get('level', '')).strip()
            except (ValueError, AttributeError):
                self._json(400, {'error': 'bad json'})
                return
            if lvl not in verbs.EFFORTS + ('default',):
                self._json(400, {'error': 'unknown effort', 'known': list(verbs.EFFORTS)})
                return
            set_effort(lvl)
            log_turn('effort', f'api set {lvl}', 0.0)
            self._json(200, {'effort': current_effort() or 'default'})
            return
        if path == '/api/clientlog':
            # what the phone thought was happening (diagnostics): one line into the turn log
            try:
                length = int(self.headers.get('Content-Length') or 0)
                line = self.rfile.read(min(length, 2000)).decode(errors='replace')
            except ValueError:
                line = ''
            log_turn('client', re.sub(r'\s+', ' ', line)[:300], 0.0)
            self._json(200, {'ok': True})
            return
        if path == '/api/stream':
            # live transcription while the button is held: ?id=<stream>&rate=<hz>[&final=1],
            # body = the NEW raw s16le mono PCM since the last call (sttstream.py)
            q = parse_qs(urlparse(self.path).query)
            sid_ = (q.get('id') or [''])[0][:64]
            try:
                rate = int((q.get('rate') or ['16000'])[0])
                length = int(self.headers.get('Content-Length') or 0)
                chunk = self.rfile.read(length) if 0 < length <= 8 * 1024 * 1024 else b''
            except ValueError:
                self._json(400, {'error': 'bad stream request'})
                return
            if sttstream is None or not sid_ or not 8000 <= rate <= 96000:
                self._json(200, {'text': ''})
                return
            try:
                text = sttstream.feed(sid_, chunk, rate, get_model(), vocabulary(),
                                      final=(q.get('final') or [''])[0] == '1', lang=stt_lang())
                self._json(200, {'text': text if clean_level() < 67 else no_fillers(text)})   # practice: the caption keeps them too
            except Exception as e:
                self._json(200, {'text': '', 'error': str(e)[:120]})
            return
        if path == '/api/preview':
            if not PREVIEW_LOCK.acquire(blocking=False):
                self._json(200, {'text': '', 'busy': True})
                return
            try:
                length = int(self.headers.get('Content-Length') or 0)
                if length <= 0 or length > 8 * 1024 * 1024:
                    self._json(200, {'text': ''})
                    return
                fd, wav = tempfile.mkstemp(suffix='.wav')
                with os.fdopen(fd, 'wb') as f:
                    f.write(self.rfile.read(length))
                try:
                    self._json(200, {'text': (lambda t: t if clean_level() < 67 else no_fillers(t))(preview(wav))})
                finally:
                    os.unlink(wav)
            except Exception as e:
                self._json(200, {'text': '', 'error': str(e)[:120]})
            finally:
                PREVIEW_LOCK.release()
            return
        if path == '/api/cancel':
            killed = cancel_current()
            log_turn('cancel', 'killed' if killed else 'nothing in flight', 0.0)
            self._json(200, {'cancelled': killed})
            return
        length = int(self.headers.get('Content-Length') or 0)
        if length > 32 * 1024 * 1024:
            self._json(413, {'error': 'too large'})
            return
        body = self.rfile.read(length)
        # a turn names the project it was said in: never deliver it to another one (session 14)
        want = unquote(self.headers.get('X-Voice-Project') or '').strip()
        if path == '/api/turn' and want and want != project_name():
            self._json(409, {'error': 'wrong project', 'project': project_name()})
            return
        ctype = self.headers.get('Content-Type', '')
        started = time.monotonic()
        practice_tally = ''                       # set when the Clean dial is down (speech practice)
        body_obj = None

        # --- get a transcript: text turn, or WAV -> whisper
        if ctype.startswith('application/json'):
            try:
                body_obj = json.loads(body)
                transcript = str(body_obj.get('text', '')).strip()
            except (ValueError, AttributeError):
                self._json(400, {'error': 'bad json'})
                return
            if not transcript:
                self._json(400, {'error': 'empty text'})
                return
        else:
            with tempfile.NamedTemporaryFile(suffix='.wav', dir=STATE_DIR,
                                             delete=False) as tf:
                tf.write(body)
                wav = tf.name
            try:
                # the stream already transcribed this while it was being said; the full pass
                # is the fallback when it is missing or heard too little
                transcript = None
                stream_id = self.headers.get('X-Voice-Stream', '')
                if stream_id and sttstream is not None:
                    try:
                        import wave as _wave
                        with _wave.open(wav) as wf:
                            secs = wf.getnframes() / float(wf.getframerate() or 16000)
                    except Exception:
                        secs = 0.0
                    transcript = sttstream.take(stream_id, secs)
                    if stt_engine() == 'parakeet':
                        transcript = None     # the live caption was Whisper's; the turn's words are Parakeet's
                practice = clean_level()
                if practice < 67:                     # speech practice: fillers (and pauses) kept
                    transcript, practice_tally = transcribe_practice(wav, pauses=practice < 34)
                else:
                    if tvcmd and self.headers.get('X-Voice-Hint', '').startswith('tv'):
                        transcript = tvcmd.transcribe(wav)
                    if transcript is None:
                        transcript = transcribe(wav)
                    transcript = no_fillers(transcript)
            except Exception as e:
                os.unlink(wav)
                self._json(500, {'error': f'stt: {e}'})
                return
            if CONF['KEEP_AUDIO'] == '1':
                dst = STATE_DIR / f'last-{int(time.time())}.wav'
                os.replace(wav, dst)
                old = sorted(STATE_DIR.glob('last-*.wav'))[:-int(CONF.get('KEEP_AUDIO_N', '10'))]
                for o in old:
                    o.unlink()
            else:
                os.unlink(wav)
            if not transcript:
                self._json(200, {'transcript': '', 'reply': 'I heard nothing.'})
                return
            if self.headers.get('X-Voice-Draft') == '1':   # continue by voice: words for the text box, no turn (session 17)
                log_turn('draft', transcript, time.monotonic() - started)
                do = tvcmd.command(transcript) if tvcmd and self.headers.get('X-Voice-Hint') == 'tv' else None
                self._json(200, {'transcript': transcript, 'draft': True, 'do': do})
                return

        # --- a pasted or spoken API key: saved as a fixed verb, before anything logs or routes the text
        kc = cloud.key_command(transcript)
        if kc:
            cloud.set_key(STATE_DIR, kc[0], kc[1])
            cloud.drop_cache()
            self._sse_head()
            self._sse('say', {'text': f'{kc[0].capitalize()} key saved.'})
            self._sse('done', {'kind': 'key'})
            log_turn('key', f'key saved {kc[0]}', time.monotonic() - started)
            return

        if signin.ASKED.match(transcript):            # no model: it may be the one that is signed out
            self._sse_head()
            self._sse('transcript', {'text': transcript})
            self._sse('say', {'text': 'Here is the sign-in for Claude.'})
            self._sse('say', {'text': '[[mod:signin]]'})
            self._sse('done', {'kind': 'signin'})
            log_turn('signin', 'asked', time.monotonic() - started)
            return

        opts = parse_opts(self.headers.get('X-Voice-Opts', ''), body_obj, detail_length())
        verbosity = opts['verbosity']
        act = lambda kind, d: self._sse(kind, d)  # noqa: E731

        # --- control words come first: a "stop" must not wait behind the turn it stops
        cv = verbs.control_verb(transcript)
        if cv and cv[0] == 'stop':
            killed = cancel_current()
            self._sse_head()
            self._sse('transcript', {'text': transcript, 'opts': opts})
            self._sse('hush', {})
            self._sse('done', {'kind': 'cancel'})
            log_turn('cancel', 'killed' if killed else 'nothing in flight', 0.0, verbosity)
            return

        # --- the command list (the header's button, or "show commands"): no model, no lock, in
        # every mode, while Claude works too
        if hooks.commands_ask(transcript):
            listed = commands_text()
            if listed:                            # said aloud: the commands window opens, the chat stays as it was
                aside = self.headers.get('X-Voice-Side', '') == '1'
                rec = begin_turn(transcript, main=not aside)
                self._sse_head()
                self._sse('commands', {'text': listed})
                end_turn(rec, 'notes', main=not aside and not TURN_LOCK.locked())
                self._sse('done', {'kind': 'notes'})
                log_turn('notes', transcript, time.monotonic() - started, verbosity)
                return

        # --- dictation mode (no AI): the words go into today's note as heard; no model, no lock. Only a
        # mode phrase, a tapped choice, shut down and clear are still acted on.
        if router_mode() == 'dictate' and not (body_obj or {}).get('pick') \
                and not _WRAP.match(transcript) and not _CLEAR.match(transcript):
            self._sse_head()
            self._sse('transcript', {'text': transcript, 'opts': opts})
            mode = router_phrase(transcript)
            if mode:
                self._sse('say', {'text': nodash(set_router(mode))})
                self._sse('done', {'kind': 'router'})
                log_turn('router', transcript, time.monotonic() - started, verbosity)
                return
            try:
                name = notes.dictate(CONF['PROJECT_DIR'], transcript)       # the log header
            except OSError as e:
                self._sse('say', {'text': f'Not saved: {e.strerror}.'})
                self._sse('done', {'kind': 'notes'})
                return
            add_local_note(transcript, f'saved to {name}', src='computer')
            self._sse('saved', {'text': f'saved to {name}'})
            self._sse('done', {'kind': 'dictate'})
            log_turn('dictate', name, time.monotonic() - started, verbosity)
            return

        # --- facts this machine holds: no model, no lock, so they answer while Claude works
        fk = None if self.headers.get('X-Voice-Boot') == '1' or (body_obj or {}).get('pick') else facts.ask(transcript)
        if fk:
            aside = self.headers.get('X-Voice-Side', '') == '1'
            rec = begin_turn(transcript, main=not aside)
            self._sse_head()
            self._sse('transcript', {'text': transcript, 'opts': opts, 'side': aside})
            say = self._say(rec)
            for line in fact_answer(fk).split('\n'):
                say(blk_text(speakable(line), 'li' if line.startswith('- ') else 'p'))
            end_turn(rec, 'guide', main=not aside and not TURN_LOCK.locked())
            self._sse('done', {'kind': 'guide'})
            log_turn('guide', transcript, time.monotonic() - started, verbosity)
            return

        # --- "konputer bug <what went wrong>": one line in konputer's own bug list, from any project. No model,
        # no lock, so it answers while Claude works. Log only: nothing starts.
        bug = None if self.headers.get('X-Voice-Boot') == '1' or (body_obj or {}).get('pick') \
            else lists.bug_words(_PHONE_TAIL.sub('', transcript))
        if bug is not None:
            aside = self.headers.get('X-Voice-Side', '') == '1'
            rec = begin_turn(transcript, main=not aside)
            self._sse_head()
            self._sse('transcript', {'text': transcript, 'opts': opts, 'side': aside})
            if bug:
                try:
                    lists.bug_add(HOME_PROJECT['PROJECT_DIR'], bug, project_name(), app_version())
                    answer = "Logged in konputer's bug list."
                except OSError as e:
                    answer = f'Not logged: {e.strerror}.'
            else:
                answer = 'Nothing logged yet. Say "konputer bug" and what went wrong in one go.'
            self._say(rec)(answer)
            end_turn(rec, 'notes', main=not aside and not TURN_LOCK.locked())
            self._sse('done', {'kind': 'notes'})
            log_turn('notes', transcript, time.monotonic() - started, verbosity)
            return

        # --- "that was funny", "remember that moment", "what did you dream", "what did I save": no model, no lock
        quick = None if self.headers.get('X-Voice-Boot') == '1' else instant_verb(
            _PHONE_TAIL.sub('', transcript), bool((body_obj or {}).get('pick')), str((body_obj or {}).get('about') or ''))
        if quick:
            aside = self.headers.get('X-Voice-Side', '') == '1'
            rec = begin_turn(transcript, main=not aside)
            self._sse_head()
            self._sse('transcript', {'text': transcript, 'opts': opts, 'side': aside})
            say = self._say(rec)
            for line in quick.split('\n'):
                say(blk_text(speakable(line, rich=True), 'li' if line.startswith('- ') else 'p'))
            end_turn(rec, 'notes', main=not aside and not TURN_LOCK.locked())
            self._sse('done', {'kind': 'notes'})
            log_turn('notes', transcript, time.monotonic() - started, verbosity)
            return

        # --- an aside: its own lock, no --resume, may overlap the session turn
        side = self.headers.get('X-Voice-Side', '') == '1' or (cv and cv[0] == 'btw')
        if side:
            if cv and cv[0] == 'btw':
                transcript = cv[1]
            if not SIDE_LOCK.acquire(blocking=False):
                self._json(429, {'transcript': transcript,
                                 'reply': 'Still on the last aside. A moment.'})
                return
            BUSY.enter()                              # left in the finally below
            KEPT.heard(_PHONE_TAIL.sub('', transcript), [], project_name())
            rec = begin_turn(transcript, main=False)
            beating = None
            try:
                self._sse_head()
                beating = self._beat()
                self._sse('transcript', {'text': transcript, 'opts': opts, 'side': True})
                self._sse('chirp', {})
                relaying = router_mode() == 'relay'
                work = relaying and relay_route(transcript) == 'claude'
                # relay: a short tail of the chat and more patience, so the local model really answers
                kw = {'context': aside_context(6, 300, 800), 'first_byte_timeout': 25} if relaying \
                    else {'context': aside_context()}
                sv = search_verb(transcript)             # "search the chat for X": no model, busy or not
                if sv:
                    say_blocks(self._say(rec), sv)
                    end_turn(rec, 'search', main=False)
                    self._sse('done', {'kind': 'search'})
                    log_turn('search', transcript, time.monotonic() - started, verbosity)
                    return
                cloud_only = router_mode() == 'claude' and cloud_provider() != 'claude'   # "groq only": no local model first
                got = 'pass' if work or cloud_only else 'down' if router_mode() == 'claude' else local_try(transcript, self._say(rec), label='aside', **kw)
                if got != 'answered' and relaying and cloud_provider() == 'claude':  # relay: it goes to Claude, behind what is running
                    lease = desk_call('live_lease', CONF) if read_target() == DESK else None
                    ok = bool(pane_of(lease)) and desk is not None and desk.type_only(handoff_prompt(transcript), lease, verbosity)
                    if ok:
                        self._trail('work' if work else 'could not answer', 'queued', time.time())
                    else:
                        self._say(rec)('Claude is busy. Say that again after the answer.')
                elif got == 'pass' and cloud_provider() == 'claude':
                    self._say(rec)('That needs Claude, who is busy. Ask again when it is done.')
                elif relaying and got == 'answered':
                    add_local_note(transcript, rec['reply'])
                cloudy = cloud_provider() != 'claude' and got != 'answered'
                if cloudy:                           # a cloud provider stands in for the busy desk's Claude
                    self._sse('who', {'src': 'cloud', 'model': cloud_model()})
                    before = rec['reply']
                    cloud_reply(transcript, self._say(rec))
                    add_local_note(transcript, rec['reply'][len(before):].strip(), prov=cloud_provider())
                local = cloudy or got != 'down' or relaying    # relay never buys a second Claude for chat
                if not local:
                    if engine_label():
                        self._sse('who', {'src': 'cloud', 'model': engine_label()})
                    ai_stream(transcript, self._say(rec), act, verbosity, side=True)
                    engine_kept(rec)
                end_turn(rec, 'side', main=False)
                self._sse('done', {'kind': 'side-local' if local else 'side', 'model': local_model() if local else ''})
                log_turn('side-local' if local else 'side', transcript,
                         time.monotonic() - started, verbosity)
            finally:
                if beating:
                    beating.set()
                BUSY.leave()
                SIDE_LOCK.release()
            return

        if not TURN_LOCK.acquire(blocking=False):
            self._json(429, {'transcript': transcript,
                             'reply': 'Still on the last one. A moment.'})
            return
        BUSY.enter()                                  # left in the finally below (covers WRAP turns)
        rec = begin_turn(transcript)
        say = self._say(rec)
        watch = beating = None
        kept = []
        try:
            self._sse_head()
            beating = self._beat()
            # the model goes with the first event, so the live reply's tag is the saved one from the start
            self._sse('transcript', {'text': transcript, 'opts': opts,
                                     'model': _claude_model(effective_sid() or '', short=True)})
            # first words after a clear boot the session: no instant verb may swallow them
            boot = self.headers.get('X-Voice-Boot') == '1'
            # a tapped choice answers Claude: no instant verb may swallow its words either
            picked = bool(body_obj and body_obj.get('pick'))
            skip = boot or picked
            if not skip:                             # the tiny picker's guess, logged and never acted on
                CtxThread(target=shadow_pick, args=(transcript,), daemon=True).start()
            mv = None if skip else verbs.model_verb(transcript)
            if mv:
                action, name = mv
                answer = set_model(name) if action == 'set' else f'Running {model_name()}.'
                say(answer)
                end_turn(rec, 'model')
                self._sse('done', {'kind': 'model'})
                log_turn('model', transcript, time.monotonic() - started, verbosity)
                return
            ev = None if skip else verbs.effort_verb(transcript)
            pv = None if (ev or skip) else verbs.project_verb(transcript, registered_projects())
            if ev or pv:
                if ev:
                    action, lvl = ev
                    answer = set_effort(lvl) if action == 'set' else \
                        f"Effort is {current_effort() or 'the default'}."
                    kind = 'effort'
                else:
                    answer, kind = switch_project(pv), 'project'
                say(answer)
                end_turn(rec, kind)
                self._sse('done', {'kind': kind, 'project': project_name()})   # the tab that said it moves, no other (s30)
                log_turn(kind, transcript, time.monotonic() - started, verbosity)
                return
            v = (None if boot else safety.verb(transcript, effective_sid())) or (   # before "engage <project>"; a choice button too
                None if skip else verbs.try_verb(transcript, Path(CONF['PROJECT_DIR']), Path(CONF['TMUX_CONF'])))
            if not v and not skip:
                sv = search_verb(transcript)
                if sv:
                    say_blocks(say, sv)
                    end_turn(rec, 'search')
                    self._sse('done', {'kind': 'search'})
                    log_turn('search', transcript, time.monotonic() - started, verbosity)
                    return
            if v:
                kind, answer = v
                answer = replylint.listify(answer)     # a one-line list arrives as a real one
                if '\n' in answer:                     # a heading and a list: drawn and paused as one
                    say_blocks(say, answer.replace('·', ','))
                else:
                    say(speakable(answer.replace('·', ',')))
                end_turn(rec, kind)
                self._sse('done', {'kind': kind})
                log_turn(kind, transcript, time.monotonic() - started, verbosity)
                return
            # --- routing: voice switches, explicit "ask claude"/"stay local", then local-first
            low = transcript.strip().lower().rstrip('.!?')
            if not skip and router_phrase(low):
                answer = set_router(router_phrase(low))
                say(answer); end_turn(rec, 'router'); self._sse('done', {'kind': 'router'})
                log_turn('router', transcript, time.monotonic() - started, verbosity)
                return
            pa = None if skip else persona_verb(transcript)             # "humor 75", "less detail": the dials, no model
            if pa:
                say(pa); end_turn(rec, 'persona'); self._sse('done', {'kind': 'persona', 'persona': get_persona()})
                log_turn('persona', transcript, time.monotonic() - started, verbosity)
                return
            if not skip and _FIRST_TIME.match(transcript.strip()):
                self._sse('tutorial', {})
                end_turn(rec, 'guide'); self._sse('done', {'kind': 'guide'})
                log_turn('guide', transcript, time.monotonic() - started, verbosity)
                return
            if not skip and anim_verb(transcript):
                say('Here are the animations; tap one to play it.'); self._sse('demo', {})
                end_turn(rec, 'guide'); self._sse('done', {'kind': 'guide'})
                log_turn('guide', transcript, time.monotonic() - started, verbosity)
                return
            tv = None if skip else timer_verb(transcript) or fact_verb(transcript)
            if tv:
                say(tv)
                end_turn(rec, 'guide'); self._sse('done', {'kind': 'guide'})
                log_turn('guide', transcript, time.monotonic() - started, verbosity)
                return
            dv = None if skip else dials_verb(transcript)
            if dv:
                say(dv)
                end_turn(rec, 'guide'); self._sse('done', {'kind': 'guide'})
                log_turn('guide', transcript, time.monotonic() - started, verbosity)
                return
            sk = None if skip else skills.ask(transcript, CONF['PROJECT_DIR'])   # the skills box
            if sk:
                self._sse('skills', sk)
                say('Here are the skills; tap a switch to turn one on or off.')
                end_turn(rec, 'guide'); self._sse('done', {'kind': 'guide'})
                log_turn('guide', transcript, time.monotonic() - started, verbosity)
                return
            nv = None if skip else notes.note_verb(transcript, CONF['PROJECT_DIR'], last_reply)   # md notes: no model touches a file
            if nv and 'reveal' in nv and guide_verb(transcript):
                nv = None                             # "where is the gear" is the app's own control, not a file
            gv = None if (skip or nv or notes.is_files_phrase(transcript)) else guide_verb(transcript)   # "where is the gear": a lookup
            if gv:
                say(gv); end_turn(rec, 'guide'); self._sse('done', {'kind': 'guide'})
                log_turn('guide', transcript, time.monotonic() - started, verbosity)
                return
            hk = None if (skip or nv) else hooks.verb(transcript)   # "turn off animations": no model
            if hk:
                self._sse('hook', {k: hk[k] for k in ('do', 'id', 'value')})
                say(hk['say']); end_turn(rec, 'guide'); self._sse('done', {'kind': 'guide'})
                log_turn('hook', f"{transcript} -> {hk['do']} {hk['id']} {hk['value']}", time.monotonic() - started, verbosity)
                return
            if not (nv or gv or skip) and len(transcript.split()) <= 25 and intent.HINT.search(transcript) \
                    and not _CLEAR.match(transcript) and not _OPEN.match(transcript) and not _WRAP.match(transcript) \
                    and not _ASK_CLAUDE.match(transcript) and router_mode() == 'local-only':   # not relay: 8 s before work left
                self._sse('chirp', {})                 # loosely worded: the local model picks the action
                got = intent.classify(transcript, intent.names(CONF['PROJECT_DIR']), CONF['LOCAL_URL'], local_model())
                said_ = intent.phrase(got) if got else ''
                if not intent.allowed(transcript, said_):
                    said_ = ''                          # a misheard remark must not create a note
                if said_:
                    nv = notes.note_verb(said_, CONF['PROJECT_DIR'], last_reply)
                log_turn('intent', f'{transcript[:80]} -> {said_ or (got or {}).get("action", "no model")}',
                         time.monotonic() - started, verbosity)
            if nv and nv.get('say'):
                browsing = 'browse' in nv
                if browsing:                 # before the words: the phone keeps an open window for a file turn
                    self._sse('files', {'dir': nv['browse'], **{k: nv.get(k, '') for k in ('reveal', 'act', 'was')}})
                for sent, tag in nv['say'][:1] if browsing else nv['say']:
                    say(blk_text(speakable(sent), tag))
                if nv.get('doc'):                      # "show me X": the whole file, on screen only
                    self._sse('doc', {'text': nv['doc'], 'code': bool(nv.get('code'))})
                    rec['doc'] = nv['doc']
                end_turn(rec, 'notes'); self._sse('done', {'kind': 'notes'})
                log_turn('notes', transcript, time.monotonic() - started, verbosity)
                return
            if nv and nv.get('draft'):                # "write a note about X": the local model drafts, the server saves
                self._sse('chirp', {})
                self._sse('who', {'src': 'local', 'model': local_model()})
                got = []
                local_stream(nv['draft'], got.append, '', first_byte_timeout=55, max_tokens=400,
                             system=notes.DRAFT_SYS + (' /no_think' if local_model().startswith('qwen3') else ''),
                             sentence_split=False, label=f"writing {nv['name']}", raw=True)
                for sent, tag in notes.save_draft(CONF['PROJECT_DIR'], nv['path'], ' '.join(got)):
                    say(blk_text(speakable(sent), tag))
                end_turn(rec, 'notes'); self._sse('done', {'kind': 'notes'})
                log_turn('notes', transcript, time.monotonic() - started, verbosity)
                return
            if nv and nv.get('ask'):                  # "summarize next": the local model reads the file
                self._sse('chirp', {})
                self._sse('who', {'src': 'local', 'model': local_model()})
                said = []
                def say_note(t, _s=say):
                    said.append(t); _s(t)
                if background_on() and local_stream(nv['context'] + '\n\n' + nv['ask'], say_note, '', first_byte_timeout=55,
                                max_tokens=220, label=f"reading {nv['name']}",
                                system=notes.SUM_SYS + (' /no_think' if local_model().startswith('qwen3') else '')):
                    add_local_note(transcript, ' '.join(said))
                    end_turn(rec, 'local'); self._sse('done', {'kind': 'local', 'model': local_model()})
                    log_turn('local', transcript, time.monotonic() - started, verbosity)
                    return
            if not picked and _CLEAR.match(transcript):              # "clear the session", said aloud
                ok, msg, _o, _n = clear_desk()
                say(msg); end_turn(rec, 'clear'); self._sse('done', {'kind': 'clear', 'ok': ok})
                return
            force = None
            # wrap is 'wrap' or 'open' (both ritual halves skip the routing below) or ''
            wrap = '' if picked else 'wrap' if _WRAP.match(transcript) else 'open' if _OPEN.match(transcript) else ''
            cut = unquote(self.headers.get('X-Voice-Cut') or '').strip()[:300]
            if not wrap and not picked:               # saved first, judged after: before any tail or model
                kept = KEPT.heard(_PHONE_TAIL.sub('', transcript), [a['path'] for a in PENDING_ATTACH],
                                  project_name(), Path(CONF['PROJECT_DIR']) / '.phone-inbox')
            if cut and not wrap:                      # the human talked over the answer: say where, and that it was on purpose
                transcript += (f'\n\n(I cut you off on purpose while you were reading this sentence aloud: "{cut}". '
                               'Take that into account: I may want you to stop, change course or answer something else.)')
            if practice_tally and not wrap:          # the Clean dial is down: the speech coach's numbers
                transcript += (f'\n\n(Speech practice, Transcript dial {clean_level()}%: {practice_tally}. My words are '
                               'as I said them, fillers kept' + (', pauses marked' if '(pause ' in transcript else '') +
                               '. Answer what I asked, then add one short note on my delivery.)')
            quote = unquote(self.headers.get('X-Voice-Reply') or '').strip()[:600]
            if quote and not wrap:                    # swiped an older message to reply to it
                transcript += f'\n\n(I\'m replying to this earlier message in the chat: "{quote}")'
            if wrap == 'open' or (boot and not wrap):  # a boot needs its desk: tmux-projects.service
                try:                                       # makes sessions only at login, so a project
                    ensure_session(CONF['DESK_TARGET'])    # registered later had none (session 5)
                except Exception as e:
                    sys.stderr.write(f'boot: ensure_session failed: {e}\n')
            if wrap:                                  # WRAP UP, or either half said aloud
                force, transcript = 'claude', (open_prompt() if wrap == 'open' else wrap_prompt())
            elif boot:   # first words after a clear: they boot the session
                force, transcript = 'claude', open_prompt(transcript + (attach_note() if PENDING_ATTACH else ''))
                wrap = 'open'
            why = 'work'                              # why it was handed over, for the trail
            if picked:
                force, why = 'claude', 'your choice'
            if not wrap and safety.confirms(transcript, effective_sid()):   # "make it so": the safety lets one change through
                _BATCH['on'] = sum(1 for t in tasks_read()['tasks'] if not t['done']) >= 3
                safety.grant(3600 if _BATCH['on'] else 0)
                force, transcript, why = 'claude', safety.CONFIRMED, 'you confirmed'
            only = [str(x).strip()[:160] for x in (body_obj.get('only') or []) if str(x).strip()][:10] if picked else []
            if only:                                  # multi-pick (s29): the items the human tapped before Confirm
                transcript += picked_tail(only, transcript == safety.CONFIRMED)
            about = re.sub(r'[()\s]+', ' ', str(body_obj.get('about') or '')).strip()[:600] if picked else ''
            if about:                                 # which message the tapped choice sits in
                stale = ('. It is not my latest message: act on this one, not a newer offer, and if it is already done '
                         'or replaced, say so and change nothing' if body_obj.get('older') else '')
                transcript += f'\n\n(I\'m replying to this earlier message in the chat: "{about}"{stale})'
            m = None if (wrap or picked) else _ASK_CLAUDE.match(transcript)
            if m:
                why = 'you asked'
            if m and transcript[m.end():].strip():
                force, transcript = 'claude', transcript[m.end():].strip()
            elif m:                                   # "ask claude" alone: the last local question
                last = local_notes(1)
                if last:
                    force, transcript = 'claude', last[-1]['q']
            m = None if (wrap or picked) else _STAY_LOCAL.match(transcript)
            if not force and m and transcript[m.end():].strip():
                force, transcript = 'local', transcript[m.end():].strip()
            if PENDING_ATTACH and not wrap:          # files from the phone: only Claude can open them
                force, transcript, why = 'claude', transcript + attach_note(), 'a file'
            route = force or (('claude' if _TASK_WORDS.search(transcript) else 'local') if router_mode() == 'local-only'
                              else relay_route(transcript) if router_mode() == 'relay' else 'claude')
            # "what did we do last session": the local model reads that session's log (unless
            # Claude was asked by name, in which case Claude gets the log's path instead)
            log_ask = bool(_LOG_ASK.search(transcript))
            if log_ask and force != 'claude' and router_mode() in ('local-only', 'relay'):
                route = 'local'
            # a plain question the project's records answer: the server fetches the lines and
            # the local model answers from them (fetch.py). Nothing found = the route stands
            found = ''
            if not force and not log_ask and router_mode() in ('local-only', 'relay') \
                    and fetch.is_question(transcript):
                found = fetch.lines_for(transcript, CONF['PROJECT_DIR'])
                if found:
                    route = 'local'
            # Claude at the desk is mid-task: typing in would only queue behind it. The local
            # model takes anything it can; work is queued for Claude, and said so.
            busy = read_target() == DESK and desk_busy()
            if busy and force != 'claude' and route == 'claude' and not force:
                route = 'queue'
            if route == 'local':
                self._sse('chirp', {})
                said = []
                # the parts of the app you named are lit by the local reply, whatever it says
                lit = [''.join(f'[[show:{i}]]' for i in hooks.named(transcript, ui_elements()))]
                def say_local(t, _s=say):
                    if not re.search(r'\b(?:shut|wrap|close|end)\b', transcript, re.I):
                        t = re.sub(r'\s*\[\[show:wrapBtn\]\]', '', t)   # the small model sprinkles it anywhere
                    if not t.strip():
                        return
                    if not said:                  # tag the bubble before the first word, not before a pass
                        self._sse('who', {'src': 'local', 'model': local_model(), 'small': True})
                    said.append(t)
                    if lit[0] and '[[show:' not in t:
                        t = f'{t} {lit[0]}'
                    lit[0] = ''
                    _s(t)
                if found:
                    got = local_try(f'Project lines:\n{found}\n\nQuestion: {transcript}', say_local,
                                    first_byte_timeout=55, system=FETCH_SYS, label='reading the notes')
                else:
                    ctx = log_context(transcript) if log_ask else aside_context()
                    got = local_try(transcript, say_local, context=ctx, first_byte_timeout=55,
                                    system=LOG_SYS if log_ask else None,
                                    label='reading the session log' if log_ask else 'answering')
                if got == 'pass' and (router_mode() == 'local-only' or force == 'local'):
                    say_local('That one needs more than I have here. Say "ask Claude" to send it on.')
                    got = 'answered'
                if got == 'answered':
                    add_local_note(transcript, ' '.join(said))
                    end_turn(rec, 'local'); self._sse('done', {'kind': 'local', 'model': local_model()})
                    log_turn('local', transcript, time.monotonic() - started, verbosity)
                    return
                if router_mode() == 'local-only' and not force:
                    say('The local model is not answering. Say "ask Claude" to send it on.')
                    end_turn(rec, 'local'); self._sse('done', {'kind': 'local', 'model': local_model()})
                    log_turn('local', transcript, time.monotonic() - started, verbosity)
                    return
                why = 'could not answer' if got == 'pass' else 'no reply in time'
                if got == 'pass':                 # it could not: Claude takes it, unasked
                    log_turn('pass', transcript, time.monotonic() - started, verbosity)
                route = 'queue' if busy else 'claude'
            if route in ('claude', 'queue') and not wrap and cloud_provider() != 'claude':
                # every hand-off to Claude (claude-only, local pass, relay, "ask Claude", a busy
                # desk) goes to the chosen cloud provider instead: no desk, no tmux, no queue
                self._sse('chirp', {})
                self._sse('who', {'src': 'cloud', 'model': cloud_model()})
                before = rec['reply']
                cloud_reply(transcript, say)
                add_local_note(transcript, rec['reply'][len(before):].strip(), prov=cloud_provider())
                end_turn(rec, 'local'); self._sse('done', {'kind': 'local', 'model': cloud_model()})
                log_turn('local', transcript, time.monotonic() - started, verbosity)
                return
            hybrid = not wrap and router_mode() in ('local-only', 'relay')
            if busy and route == 'queue':
                if hybrid:
                    self._trail(why, 'queued', time.time())
                lease = desk_call('live_lease', CONF)
                ok = desk is not None and desk.type_only(handoff_prompt(transcript), lease, verbosity)
                sid_ = effective_sid()
                say(speakable(desk.busy_note(status.session_paths(CONF, sid_)[0] if sid_ else None)) if ok
                    else 'I could not queue that. Try again in a moment.')
                end_turn(rec, 'queued'); self._sse('done', {'kind': 'queued'})
                log_turn('queued', transcript, time.monotonic() - started, verbosity)
                return
            # Going to Claude: the local model says, in one line, what it is passing on — so the
            # hand-off is heard at once, not inferred from a robot. Its own thread: Claude's
            # relay starts now, never a second later.
            # The local model's one useful line comes first (it is warm: about a second; capped
            # at ACK_WAIT so Claude is never held), then Claude is told what was already said.
            self._sse('chirp', {})
            relaying, asked = router_mode() == 'relay' and not wrap, transcript
            ack_box = {}
            if relaying:                      # the trail says it: Claude starts without waiting
                ack_box['r'] = ('', '')
            else:
                t = CtxThread(target=lambda: ack_box.update(r=handoff_ack(transcript, wrap)), daemon=True)
                t.start(); t.join(float(CONF.get('ACK_WAIT', '3')))
            ack_line, ack_model = ack_box.get('r') or ('', '')
            if ack_line:
                self._sse('ack', {'text': nodash(ack_line), 'model': ack_model})
            if (router_mode() in ('local-only', 'relay') or force == 'claude') and not wrap:
                transcript = handoff_prompt(transcript, ack_line if ack_model else '')
            if log_ask:
                transcript += (f"\n\n(Voice session logs for this project, one file per session: "
                               f"{sessionlog.log_dir(CONF['PROJECT_DIR'])})")
            # A long silence while Claude works is filled by the local model summarising
            # Claude's own steps (ProgressWatch); stopped in the finally below.
            watch = ProgressWatch(transcript, lambda line, m: self._sse(
                'ack', {'text': nodash(line), 'model': m, 'progress': True}))
            say, act = watch.say(say), watch.act(act)
            handed = time.time() + 1          # kept just after your own line on a redrawn screen
            if hybrid:
                self._trail(why, 'claude')
            # --- the session path. A terminal holding the thread has priority over -p.
            before = None if wrap else persona_before(rec['transcript'])      # the human's own words, no tails
            target = DESK if engine_label() else read_target()
            if target == DESK:
                lease, sid, persist = desk_call('live_lease', CONF), '' if engine_label() else current_sid(), True
            else:
                lease, sid, persist = desk_call('pane_for_sid', CONF, target), target, False
            if pane_of(lease):
                self._sse('chirp', {})
                if not relaying:              # relay: the one model stays free to chat meanwhile
                    local_prewarm(delay=3.0)  # the new line has reached the JSONL by then
                # the desk has no system prompt of ours: the dials ride as a tail, stripped from the screen
                DESK_TURN['stop'].clear(); DESK_TURN['pane'] = pane_of(lease)
                typed = False
                try:
                    tail, tkey, tdig = desk_tail(lease.get('sid') or effective_sid() or sid, verbosity)   # the desk's own session, not the phone thread's
                    desk_sent(tkey, tdig)     # recorded before the reply: a restart after it must not lose it
                    typed = desk.relay(transcript, lease, CONF, say, act, stop=DESK_TURN['stop'], length=verbosity,
                                       tag=with_direction(tail, before))
                    if not typed:
                        desk_sent(tkey, None)  # never typed: the next turn sends the full set
                finally:
                    DESK_TURN['pane'] = None
                if hybrid:
                    self._trail(why, 'answered' if rec['reply'] else 'no answer', handed)
                if relaying:                  # before the pre-read, which holds the model ~20 s
                    self._relay_after(asked, rec, watch)
                local_prewarm()
                end_turn(rec, 'desk')
                if typed and not DESK_TURN['stop'].is_set():
                    persona_after(before, rec['reply'])
                self._sse('done', {'kind': 'desk'})
                log_turn('desk', transcript, time.monotonic() - started, verbosity)
                return
            if session_held_elsewhere(sid):
                say('The desk holds this thread but the lease is missing. '
                    'Ask again in a moment.')
                end_turn(rec, 'held')
                self._sse('done', {'kind': 'held'})
                log_turn('held', transcript, time.monotonic() - started, verbosity)
                return
            self._sse('chirp', {})
            if not relaying:
                local_prewarm(delay=3.0)
            if engine_label():
                self._sse('who', {'src': 'cloud', 'model': engine_label()})
            engine_heard(rec)
            try:
                ai_stream(transcript, say, act, verbosity, sid=sid, persist=persist, tail=with_direction('', before),
                          timeout=int(CONF.get('WRAP_TIMEOUT', '900')) if wrap else None)
                engine_kept(rec)
            finally:
                ENGINE_NOW.pop(project_name(), None)
            if hybrid:
                self._trail(why, 'answered' if rec['reply'] else 'no answer', handed)
            if relaying:
                self._relay_after(asked, rec, watch)
            local_prewarm()
            end_turn(rec, 'session')
            persona_after(before, rec['reply'])
            self._sse('done', {'kind': 'session'})
            log_turn('claude', transcript, time.monotonic() - started, verbosity)
        finally:
            if beating:
                beating.set()
            if watch:
                watch.stop()
            if rec.get('kind') in ('local', 'desk', 'session'):      # a real answer, not "queued" or "held"
                for e in kept:
                    KEPT.verdict(e['id'], rec['reply'])
            BUSY.leave()
            TURN_LOCK.release()

    def _handoff_ack(self, text: str, wrap: bool = False):
        line, model = handoff_ack(text, wrap)
        if line:
            self._sse('ack', {'text': nodash(line), 'model': model})

    def _trail(self, why: str, at: str, t: float = 0):
        """Where a message handed from the local model to Claude stands: at 'claude' or 'queued'
        while it goes, then 'answered' / 'no answer'. t set = the final state, kept for redraws."""
        self._sse('trail', {'why': why, 'at': at})
        if t:
            add_local_note('', f'handed to Claude ({why}): {at}', src='trail', why=why, at=at, t=t)

    def _relay_after(self, asked: str, rec: dict, watch):
        """Relay mode: the local model's one line, after Claude's own words."""
        if watch:
            watch.stop()                       # no progress line may follow the answer
        line, model = relay_line(asked, rec['reply'])
        if line:
            line = nodash(line)
            self._sse('ack', {'text': line, 'model': model, 'after': True})
            add_local_note('', line, src='relay')

    def _say(self, rec: dict):
        """A say-function bound to this response AND to the turn's record."""
        lit = set()                       # what the server has marked in this reply (server_marks)
        def say(text: str):
            text = nodash(text)
            if not text:
                return
            text = server_marks(text, lit)
            rec['reply'] = (rec['reply'] + ' ' + plain(re.sub(r'^\[\[blk:[a-z0-9:]+\]\]', '', text))).strip()
            rec['md'] = md_add(rec.get('md', ''), text)
            self._sse('say', {'text': text})
        return say


def md_add(md: str, sentence: str) -> str:
    """The reply with its lines kept: a phone that lost the live stream redraws it from this, so
    lists and choice buttons survive. A [[blk:…]] tag opens a new line of that kind."""
    m = re.match(r'\[\[blk:(p|li|h|ol:(\d+))\]\]', sentence)
    if not m:
        return f'{md} {sentence}'.strip()
    mark = '- ' if m.group(1) == 'li' else f'{m.group(2)}. ' if m.group(2) else ''
    return f'{md}\n{mark}{sentence[m.end():]}'.lstrip('\n')


def desk_info() -> dict:
    """What the desk relay knows, or {'attached': False} when the module is absent."""
    if desk is None or engine_label():
        return {'attached': False}
    try:
        sid = desk.active_session(CONF)
        lease = desk.live_lease(CONF)
    except Exception as e:
        return {'attached': False, 'error': str(e)[:100]}
    return {'attached': bool(sid), 'session': sid, 'lease': bool(lease),
            'target': CONF['DESK_TARGET']}


_NAME_CACHE = {'sid': None, 'at': 0.0, 'name': ''}


def chat_name() -> str:
    """The session's custom title, else its AI title, else ''. The Android shell uses it as
    the notification title while backgrounded, so it is polled; cached for 2 s."""
    sid = effective_sid()
    now = time.monotonic()
    if _NAME_CACHE['sid'] == sid and now - _NAME_CACHE['at'] < 2.0:
        return _NAME_CACHE['name']
    n = status.session_name(CONF, sid) if sid else {'name': '', 'ai_title': ''}
    name = n['name'] or n['ai_title'] or ''
    _NAME_CACHE.update(sid=sid, at=now, name=name)
    return name


PROMPT_LOCK = threading.Lock()                    # one answer walks a cursor at a time


def fact_answer(kind: str) -> str:
    """facts.py's answer for the current project."""
    if kind == 'claude':
        sid = effective_sid()
        got = desk.activity(status.session_paths(CONF, sid)[0]) if sid and desk is not None else {}
        return facts.claude(desk_busy() or TURN_LOCK.locked(), got)
    if kind == 'health':
        return facts.health()
    return getattr(facts, kind)(CONF['PROJECT_DIR'])


def desk_prompts() -> list:
    """Every registered project's desk pane that is asking something, this project first."""
    if desk is None:
        return []
    here = project_name()
    names = set(verbs._projects(Path(CONF['TMUX_CONF']))) | {here}
    out = []
    for name in sorted(names, key=lambda n: (n != here, n)):
        for c in desk._candidates({**CONF, 'DESK_TARGET': name}):
            p = prompts.parse(desk._tmux('capture-pane', '-p', '-t', c['pane']))
            if p:
                out.append({**p, 'project': name, 'pane': c['pane']})
    return out


def projects_report() -> list:
    """The project menu's rows, each with its glance: open to-dos and one line (lists.glance)."""
    out = status.list_projects(CONF)
    try:
        asks = {p['project']: p.get('title') or 'a question' for p in desk_prompts()}
    except Exception:                             # the menu must open whatever tmux does
        asks = {}
    for g in out:
        if Path(g['path']) == paths.REPO:         # konputer itself: the menu pins it first (v488)
            g['root'] = True
        try:
            doing = ''
            if g['busy']:
                d = status.PROJECTS_DIR / g['path'].replace('/', '-')
                f = max((x for x in d.glob('*.jsonl') if status.file_busy(x)), key=lambda x: x.stat().st_mtime, default=None)
                doing = (desk.activity(f)['asked'] if desk and f else '') or 'a task'
                if doing.lower().startswith('make it so'):      # the Confirm button's own words say nothing
                    doing = 'the change you confirmed'
            g.update(lists.glance(g['path'], asks.get(g['name'], ''), doing))
        except Exception:                         # one unreadable project never empties the menu
            g.update({'left': 0, 'kind': '', 'line': ''})
    return out


def answer_prompt(project: str, pid: str, choice) -> dict:
    """The phone's tap. The pane is found here, never taken from the phone."""
    if pid in ASKS:                               # an AI in the middle of a run (engines/)
        proj, ask = ASKS[pid]
        ok = proj == project and str(choice) in ('1', '2') and ask.answer('allow' if str(choice) == '1' else 'reject')
        log_turn('prompt', f"{project} {ask.title} -> {ask.said or 'gone'}", 0.0)
        return {'ok': ok, 'say': '' if ok else 'That question is gone or has changed.'}
    with PROMPT_LOCK, BUSY:
        hit = next((p for p in desk_prompts() if p['project'] == project and p['id'] == pid), None)
        if not hit:
            return {'ok': False, 'say': 'That question is gone or has changed.'}
        ok, said = prompts.answer(hit['pane'], pid, choice, desk._tmux)
        label = next((o['label'] for o in hit['options'] if str(o['at']) == str(choice)), str(choice))
        log_turn('prompt', f"{project} {hit['kind']} -> {label[:60]}: {'ok' if ok else said}", 0.0)
        if ok and not hit['multi']:
            add_local_note('', f"{project}, asked {hit['title']} Answered: {label}", src='computer')
        return {'ok': ok, 'say': said}


def day_meter(rate, now: float = None, path: Path = None):
    """How much of today's share of the week is used, in percent (may pass 100), or None.
    The share is what was left of the week at the day's first look, over the days to its reset;
    a day starts at local midnight, or afresh when the week itself resets (session 26)."""
    try:
        used, resets = float(rate['seven_day']['used_percentage']), float(rate['seven_day']['resets_at'])
    except (KeyError, TypeError, ValueError):
        return None
    now = time.time() if now is None else now
    if resets <= now:
        return None
    path = path or STATE_DIR / 'daymeter.json'
    today = time.strftime('%Y-%m-%d', time.localtime(now))
    try:
        d = json.loads(path.read_text())
        if d['date'] != today or used < d['base'] or abs(d['resets'] - resets) > 3600:
            d = None
    except (OSError, ValueError, KeyError, TypeError):
        d = None
    if d is None:
        share = (100 - used) / max(1.0, (resets - now) / 86400)
        d = {'date': today, 'base': used, 'resets': resets, 'share': share}
        try:
            path.write_text(json.dumps(d))
        except OSError:
            return None
    if d['share'] <= 0:
        return 100 if used <= d['base'] else 200
    return round((used - d['base']) / d['share'] * 100)


def status_report() -> dict:
    d = desk_info()
    target = read_target()
    sid = target if target != DESK else (d.get('session') or current_sid())
    out = status.build_status(CONF, sid, {
        'in_flight': TURN_LOCK.locked(), 'side_in_flight': SIDE_LOCK.locked(),
        'desk': d, 'last': dict(LAST), 'voice_model': model_name(), 'target': target,
        'project': project_name(), 'project_dir': CONF['PROJECT_DIR'], 'effort': current_effort() or 'default',
        'router': router_mode(), 'local_model': local_model(), 'local_models': installed_local_models(),
        'cloud_provider': cloud_provider(), 'cloud_model': cloud_model(), 'cloud_label': cloud_label(), 'cloud_meters': cloud.meters(cloud_provider()) if cloud_provider() != 'claude' else [], 'slots': slots_report(), 'shelf': model_shelf(),
        'desk_busy': desk_busy(), 'working': working(), 'busy': BUSY.count, 'persona': get_persona(),
        'local_saved': local_saved(), 'boot': facts.boot(CONF['PROJECT_DIR']),
    })
    LAST_CTX['used'] = (out.get('context') or {}).get('used') or LAST_CTX['used']
    out['feed'] = feed_stamp(sid)
    out['day'] = day_meter(out.get('rate_limits'))
    try:                                       # the project's widgets ride the status poll, so a switch swaps them at once
        out['widgets'] = widgets.collect(CONF['PROJECT_DIR'], STATE_DIR)['widgets']
    except Exception:  # noqa: BLE001 - a widget never breaks the status line
        out['widgets'] = []
    return out


def feed_stamp(sid: str) -> str:
    """The phone reloads its chat when this moves, so turns typed at the desk reach it too
    (before, it only ever saw its own turns and what was there at page load)."""
    try:                                       # local-model exchanges never reach Claude's session file
        local = NOTES_FILE.stat().st_mtime_ns
    except OSError:
        local = 0
    try:
        return f"{sid}:{status.session_paths(CONF, sid)[0].stat().st_mtime_ns}:{local}" if sid else f':{local}'
    except (OSError, IndexError, TypeError):
        return f'{sid}:{local}'


# ---- brains (v497): who can answer here, one socket each in the project's own panel -------------
# The three old switches (which AI program, which cloud provider, who gets the message) behind one choice. Only what this computer
# really has is a chip; the rest is behind one empty socket, with the line that adds it. Signing in stays the human's own step.
BRAINS = {'claude': 'Claude', 'opencode': 'OpenCode', 'gemini': 'Gemini', 'groq': 'Groq', 'local': 'Local'}
BRAIN_ADD = {
    'claude': ('With a Claude plan. Paste this on your computer, then sign in here.', 'curl -fsSL https://claude.ai/install.sh | bash'),
    'opencode': ("With another AI's key. Paste this on your computer, then run opencode auth login.", 'curl -fsSL https://opencode.ai/install | bash'),
    'local': ('Free and private, on this computer. Paste this there, then run ollama pull llama3.2:3b.', 'curl -fsSL https://ollama.com/install.sh | sh'),
    'gemini': ('Get a key at aistudio.google.com, then type it here in the chat as: gemini key, and the key.', ''),
    'groq': ('Get a key at console.groq.com, then type it here in the chat as: groq key, and the key.', ''),
}


def brain_have(b: str) -> bool:
    if b == 'claude':
        return Path(CONF['CLAUDE_BIN']).is_file()
    if b == 'opencode':
        return bool(engines.acp.where(CONF))
    return bool(installed_local_models()) if b == 'local' else cloud.has_key(STATE_DIR, b)


def brain_now() -> str:
    """Which one answers what you send here."""
    if router_mode() == 'local-only':
        return 'local'
    return engine_name() if engine_label() else cloud_provider()


# The local model's work behind the chat (session 35): dreams, daydreams, the night digest, thoughts, note summaries and
# progress lines. One switch for the whole machine: a file, which the four timers' services look for (ExecCondition).
BACKGROUND_OFF = STATE_DIR / 'background-off'


def background_on() -> bool:
    return not BACKGROUND_OFF.exists()


def background_set(on: bool):
    BACKGROUND_OFF.unlink(missing_ok=True) if on else BACKGROUND_OFF.touch()


def brains_report() -> dict:
    now, slots = brain_now(), slots_report()
    have = [b for b in BRAINS if brain_have(b)]
    return {'now': now, 'router': router_mode(), 'background': 'local' if background_on() else '', 'effort': current_effort() or 'default',
            'claude': models_report(), 'slots': {k: v for k, v in slots.items() if k in have},
            'have': [{'id': b, 'name': BRAINS[b]} for b in have],
            'folder': re.sub(rf'^{re.escape(str(Path.home()))}(?=/|$)', '~', str(HOME_PROJECT['PROJECT_DIR'])),
            'chosen': BRAIN_CHOSEN.exists(),            # the first screen (tour.js) was answered, here or in another browser
            'all': [{'id': b, 'name': BRAINS[b], 'have': b in have, 'how': BRAIN_ADD[b][0], 'line': BRAIN_ADD[b][1]} for b in BRAINS],
            'add': [{'id': b, 'name': BRAINS[b], 'how': BRAIN_ADD[b][0], 'line': BRAIN_ADD[b][1]} for b in BRAINS if b not in have]}


BRAIN_CHOSEN = STATE_DIR / 'brain-chosen'


def brain_set(b: str, everywhere: bool = False):
    """Hands this project to that brain. everywhere (the first screen): it is also what projects made later start with."""
    BRAIN_CHOSEN.touch()
    if everywhere:
        ROUTER_FILE.write_text('local-only' if b == 'local' else 'claude')
        ENGINE_FILE.write_text('opencode' if b == 'opencode' else engines.DEFAULT)
        CLOUD_PROVIDER_FILE.write_text(b if b in cloud.PROVIDERS else 'claude')
    if b == 'local':
        set_router('local-only')
        return
    if router_mode() in ('local-only', 'dictate'):
        set_router('claude')
    scoped_w(ENGINE_FILE).write_text('opencode' if b == 'opencode' else engines.DEFAULT)
    if b != 'opencode':
        scoped_w(CLOUD_PROVIDER_FILE).write_text(b)


def models_report() -> list:
    """verbs.MODELS with the active one flagged — by id, so `default` (id '') is active
    when there is no override rather than never."""
    mid = current_model()
    return [{'name': n, 'id': i, 'active': i == mid} for n, i in verbs.MODELS.items()]


# How many sessions to list for a project the server is NOT pointed at. The current project
# gets the full list because that is the one being worked in; the rest are context, and each
# extra entry costs a pgrep in the held-check below.
OTHER_PROJECT_SESSIONS = 5


def sessions_report() -> dict:
    """The picker's list: the desk first, then every registered project's sessions.

    Listing is fleet-wide; DRIVING is not. A session outside the server's own PROJECT_DIR is
    returned with drivable=False, because routing a turn into it would need the claude
    invocation to run with that project's cwd — and the two-writers guard reasons about a
    single project's lease. Showing them is safe; selecting one is a separate change.
    """
    lease = desk_call('live_lease', CONF)
    here = Path(CONF['PROJECT_DIR']).name
    out = [{'sid': DESK, 'name': 'the open desk chat', 'held': bool(pane_of(lease)),
            'pane': pane_of(lease), 'modified': None, 'project': here, 'drivable': True}]
    projects = status.list_projects(CONF)
    for proj in projects:
        cur = proj['current']
        limit = 20 if cur else OTHER_PROJECT_SESSIONS
        for s in status.list_sessions(CONF, limit=limit, project_dir=proj['path']):
            # the pane/held lookups are only meaningful for the project we are pointed at,
            # and each costs a subprocess — so they are skipped for the others rather than
            # reported wrongly.
            pane = pane_of(desk_call('pane_for_sid', CONF, s['sid'])) if cur else None
            s['pane'] = pane
            s['held'] = bool(pane) or (session_held_elsewhere(s['sid']) if cur else False)
            s['project'] = proj['name']
            s['drivable'] = True          # choosing one switches the server to that project
            out.append(s)
    return {'target': read_target(), 'sessions': out, 'projects': projects}


def persona_selftest():
    """The engine beside a turn, reactions, moments, leans and dreams, all in a scratch state folder."""
    g, names = globals(), ('STATE_DIR', 'PERSONA_FILE', 'PERSONA_MEMORY', 'PERSONA_LEANS', 'DREAM_DIR', 'KEPT', 'TURN_LOG',
                           'NOTES_FILE', 'SAID', 'TALK', 'router_mode', 'last_reply', 'transcript')
    was = {k: g[k] for k in names}
    engine_on = CONF.get('PERSONA_ENGINE')
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        g.update(STATE_DIR=d, PERSONA_FILE=d / 'persona.json', PERSONA_MEMORY=d / 'persona-memory.md', PERSONA_LEANS=d / 'persona-lean',
                 DREAM_DIR=d / 'dream', KEPT=keepstore.Keep(d / 'keep'), TURN_LOG=d / 'turns.log', NOTES_FILE=d / 'notes.jsonl',
                 SAID=ByProject(lambda: {'all': []}), TALK=ByProject(lambda: {'q': '', 'a': '', 'humor': None}),
                 router_mode=lambda: 'claude', last_reply=lambda: '', transcript=lambda n: [])
        try:
            CONF['PERSONA_ENGINE'] = '1'
            log = lambda: (d / 'turns.log').read_text() if (d / 'turns.log').exists() else ''         # noqa: E731
            # the directions ride in the hidden tail, in each of its three shapes, and nothing of them shows
            got = {'directions': ['No jokes.', 'Name the risk first, plainly.']}
            for tail in ('', desk_short_tail(), persona_tail() + desk.phone_tag('brief')):
                t = with_direction(tail, got)
                assert 'Name the risk first, plainly.' in t and t.endswith(')') and t.count('(') == t.count(')'), t
                for strip in (_screen_user, lambda x: _PHONE_TAIL.sub('', x)):
                    assert strip('plant a tree' + t) == 'plant a tree', strip('plant a tree' + t)
                assert with_direction(tail, None) == tail and with_direction(tail, {'directions': []}) == tail
            # a turn: the risk is named, a repeat is noticed, no reading means no offer
            out = persona_before('delete all my photos')
            assert 'Name the risk first, plainly.' in ' '.join(out['directions']) and not log(), (out, log())
            assert 'No jokes.' in ' '.join(persona_before('please delete all my photos now')['directions'])
            for skip in ('', 'Cancelled.', 'That turn failed. No space left', 'A start. Cancelled.'):
                persona_after(out, skip)
            assert not (d / 'persona-readings.json').exists()
            persona_after(out, 'Done. Two folders are left.')
            for _ in range(100):
                if (d / 'persona-readings.json').exists():
                    break
                time.sleep(0.02)
            assert json.loads((d / 'persona-readings.json').read_text())[project_name()][-1]['words'] == 5
            took = []
            for i in range(7):
                t0 = time.monotonic(); persona_before(f'tree number {i} is an oak'); took.append(time.monotonic() - t0)
            assert sorted(took)[3] < 0.010, f'the director took {sorted(took)[3] * 1000:.1f} ms'
            print(f'persona engine: {sorted(took)[3] * 1000:.1f} ms before a turn')
            # an engine that breaks: one line in the log each time, and the turn goes on
            real, persona.direct = persona.direct, lambda *a, **k: 1 / 0
            try:
                assert persona_before('hello') is None and log().count('kind=persona-engine') == 1, log()
            finally:
                persona.direct = real
            (d / 'persona-readings.json').write_text('{')
            assert persona_before('hello again')['directions'] in ([], ['Keep it short.']) and log().count('kind=persona-engine') == 2
            persona_after({}, 'Fine.')                 # the meter sets the broken file aside, and says so
            for _ in range(100):
                if log().count('kind=persona-engine') == 3:
                    break
                time.sleep(0.02)
            assert log().count('kind=persona-engine') == 3 and 'set aside' in log(), log()
            CONF['PERSONA_ENGINE'] = '0'
            assert persona_before('delete all my photos') is None
            CONF['PERSONA_ENGINE'] = '1'
            g['router_mode'] = lambda: 'relay'
            assert persona_before('delete all my photos') is None
            g['router_mode'] = lambda: 'claude'

            # reactions go to the last real reply, at the dial it was given with
            assert instant_verb('that was funny') is None, 'no reply yet: nothing to react to'
            set_persona({'humor': 80})
            rec = new_record('why did the clock run backwards'); rec['reply'] = 'It missed yesterday. Fixed now.'
            end_turn(rec, 'desk', main=False)
            set_persona({'humor': 10})
            note = new_record('list my notes'); note['reply'] = 'Three notes.'
            end_turn(note, 'notes', main=False)
            assert instant_verb('That was funny!') == 'Noted, thanks.' and instant_verb('Not funny.') == 'Fair. Noted.'
            rows = json.loads((d / 'persona-reactions.json').read_text())
            assert [(r['kind'], r['liked'], r['joke'][:9]) for r in rows] == [('sarcasm', True, 'It missed'), ('sarcasm', False, 'It missed')], rows
            assert instant_verb('that was funny', picked=True) is None and instant_verb('was that funny?') is None
            assert instant_verb('remember that moment') == 'Kept: why did the clock run: It missed yesterday.'
            assert instant_verb('forget that moment').startswith('Forgotten: ') and instant_verb('forget that moment') == 'No moment is kept here.'
            assert instant_verb('what did I save').startswith('Nothing saved yet')
            KEPT.heard('https://garden.example/beans for later', [], 'demo')
            assert 'garden.example' in instant_verb('what did I save') and instant_verb('what did I save', picked=True) is None

            # the project's lean reaches Claude after the shared memory
            PERSONA_MEMORY.write_text('- a shared note\n')
            persona.lean_file(PERSONA_LEANS, 'elsewhere').parent.mkdir(); persona.lean_file(PERSONA_LEANS, 'elsewhere').write_text('- not here\n')
            persona.lean_file(PERSONA_LEANS, project_name()).write_text('- a line of this project\n')
            assert persona_page().index('- a shared note') < persona_page().index('- a line of this project') and 'not here' not in persona_page()

            # dreams: listed with buttons, decided by the tool, only under our own list
            assert instant_verb('what did you dream').startswith('Nothing new')
            DREAM_DIR.mkdir()
            prop = lambda i, scope='shared': {'id': i, 'pattern': 'too long', 'scope': scope, 'line': f'Keep it short; line {i}.',   # noqa: E731
                                              'status': 'open', 'evidence': [], 'by': 'fixed'}
            (DREAM_DIR / 'state.json').write_text(json.dumps({'next': 6, 'proposals': [prop(i) for i in range(1, 5)] + [prop(5, project_name())]}))
            listed = instant_verb('What did you dream about?')
            assert listed.count('[[pick]] Accept proposal') == DREAMS_SHOWN == listed.count('[[pick]] Reject proposal') and ';' not in listed, listed
            assert '5 proposals are waiting' in listed and replylint.lint(listed) == [], replylint.lint(listed)
            about = plain(listed.split('\n')[0])
            assert instant_verb('Accept proposal 1', picked=True, about="Claude's own list") is None and len(dream_open()) == 5
            assert instant_verb('Accept proposal 1', picked=True, about=about) == 'Kept, on trial for two weeks.', log()
            assert PERSONA_MEMORY.read_text().endswith(': Keep it short; line 1.\n') and '- a shared note' in PERSONA_MEMORY.read_text()
            assert instant_verb('reject proposal 2') == "Dropped. I won't offer it again." and 'line 2' not in PERSONA_MEMORY.read_text()
            assert instant_verb('accept proposal 2') == 'Proposal 2 is not open any more.'
            persona.lean_file(PERSONA_LEANS, project_name()).write_text('- x\n' * 5)
            assert instant_verb('accept proposal 5').startswith('That list is full') and len(dream_open()) == 3
        finally:
            g.update(was)
            CONF['PERSONA_ENGINE'] = engine_on
    print('persona: director, reactions, moments, leans, dreams ok')


def selftest():
    assert short_model('claude-haiku-5-5') == 'haiku 5.5' and short_model('claude-opus-5') == 'opus 5'
    assert short_model('claude-haiku-4-5-20251001') == 'haiku 4.5' and short_model('<synthetic>') == ''
    with tempfile.TemporaryDirectory() as _md:
        _lf = Path(_md) / 'last.jsonl'
        _ask = {'type': 'user', 'timestamp': '2026-12-25T08:00:00Z', 'message': {'role': 'user', 'content': 'look at it'}}
        _lf.write_text(json.dumps(_ask) + '\n' + json.dumps({'type': 'assistant', 'timestamp': '2026-12-25T08:00:05Z', 'message': {
            'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'a', 'name': 'Read', 'input': {'file_path': '/x/y.py'}}]}}) + '\n')
        assert last_beat(_lf) == [['r', 0, 0]], last_beat(_lf)
        with open(_lf, 'a') as _f:
            _f.write(json.dumps(_ask) + '\n')                 # a new message: nothing done in it yet
        assert last_beat(_lf) == [] and last_beat(Path(_md) / 'gone') == []
        _mf = Path(_md) / 's.jsonl'
        _mf.write_text('\n'.join(json.dumps(x) for x in [
            {'type': 'user', 'timestamp': '2026-12-03T23:09:00Z', 'message': {'role': 'user', 'content':
             '<command-name>/model</command-name><local-command-stdout>Set model to `Haiku 5.5` and saved</local-command-stdout>'}},
            {'type': 'assistant', 'timestamp': '2026-12-03T23:09:05Z', 'message': {'role': 'assistant',
             'model': 'claude-haiku-5-5', 'content': [{'type': 'text', 'text': 'Hi.'}]}}]) + '\n')
        _ft = _file_turns(_mf)
        assert [(t['who'], t['text'], t.get('model')) for t in _ft] == [
            ('computer', 'The desk is now on Haiku 5.5.', None), ('assistant', 'Hi.', 'haiku 5.5')], _ft
    """No network, no model load: the pure pieces of the turn pipeline."""
    assert set(SPOKEN_RULES_BY) == {'one', 'brief', 'full'}
    texts = [spoken_rules(v) for v in ('one', 'brief', 'full')]
    assert len(set(texts)) == 3, 'verbosity texts must differ'
    assert spoken_rules('nonsense') == spoken_rules('brief')
    assert 'ONE short spoken sentence' in spoken_rules('one')
    assert 'two short paragraphs' in spoken_rules('full')
    assert MAX_CHARS_BY == {'one': 200, 'brief': 600, 'full': 1500}
    # opts: header wins, body is the fallback, garbage falls back to brief
    assert parse_opts('{"verbosity":"one"}', {'verbosity': 'full'})['verbosity'] == 'one'
    assert parse_opts('', {'text': 'hi', 'verbosity': 'full'})['verbosity'] == 'full'
    assert parse_opts('', {'text': 'hi'}) == {'verbosity': 'brief'}
    assert parse_opts('not json', None) == {'verbosity': 'brief'}
    assert parse_opts('{"verbosity":"LOUD","lang":"en"}', None) == {'verbosity': 'brief',
                                                                     'lang': 'en'}
    # the settings a stranger's machine needs: another language, and a permission mode that is never widened by a typo
    keep_ = {k: dict.__getitem__(CONF, k) for k in ('STT_LANG', 'PHONE_PERMISSIONS')}
    try:
        for said_, want_ in (('en', 'en'), ('', 'en'), ('DE', 'de'), ('auto', None)):
            CONF['STT_LANG'] = said_
            assert stt_lang() == want_, said_
        assert not drifted('\u0422\u0435\u0441\u0442')         # not English here: Cyrillic is no mistake
        CONF['STT_LANG'] = 'en'
        assert drifted('\u0422\u0435\u0441\u0442')
        assert DEFAULTS['PHONE_PERMISSIONS'] == 'bypassPermissions' and DEFAULTS['VOCAB_EXTRA'] == ''
        _bad_permissions.add('bypasspermissions')                 # keeps this test out of the log
        for said_, want_ in (('bypassPermissions', 'bypassPermissions'), ('plan', 'plan'), ('bypasspermissions', 'default')):
            CONF['PHONE_PERMISSIONS'] = said_
            assert phone_permissions() == want_, said_
    finally:
        CONF.update(keep_)
    # control verbs
    assert verbs.control_verb('stop') == ('stop', None)
    assert safety.verb('engage greenhouse') is None and safety.verb('safety status')[0] == 'safety'
    assert verbs.control_verb('by the way, what time is it') == ('btw', 'what time is it')
    assert verbs.control_verb('what time is it') is None
    # the thinking batcher: coalesces, throttles, flushes the tail
    clock = {'t': 100.0}
    got = []
    tb = ThinkBatcher(lambda k, d: got.append((k, d['text'])), interval=0.25,
                      clock=lambda: clock['t'])
    tb.add('Let me ')                      # first delta goes out at once
    clock['t'] += 0.1
    tb.add('look at ')                    # within the window: held
    clock['t'] += 0.1
    tb.add('the file.')                   # still held
    tb.flush()                            # what a text_delta does
    assert [k for k, _ in got] == ['thinking', 'thinking'], got
    assert ''.join(t for _, t in got) == 'Let me look at the file.', got
    assert got[1][1] == 'look at the file.', got
    tb.flush()
    assert len(got) == 2, 'an empty flush emits nothing'
    # relay mode: the added line is dropped when it claims work, parrots or names a model
    assert relay_keep('Want the next one?', 'The tests pass.') == 'Want the next one?'
    for bad in ('NOTHING', 'The tests pass.', 'I fixed it for you.', 'Claude says hi', 'x' * 200, ''):
        assert relay_keep(bad, 'The tests pass.') == '', bad
    # mode phrases are whole utterances: a sentence that mentions one is not a switch
    assert router_phrase('No AI mode.') == 'dictate' and router_phrase('Konputer, relay mode') == 'relay'
    assert router_phrase('claude only') == 'claude' and router_phrase('local only') == 'local-only'
    assert router_phrase('Stop dictating.') == 'claude' and router_phrase('local first') == 'local'
    assert router_phrase('we need a dictation feature') == '' and router_phrase('no') == ''
    with tempfile.TemporaryDirectory() as d:
        head = notes.dictate(d, 'milk and eggs')
        notes.dictate(d, 'two\nlines')
        got = next((Path(d) / 'notes').glob('dictation-*.md')).read_text()
        assert re.fullmatch(r'.+ log: \d{4}-\d\d-\d\d \d{4}', head), head
        assert got.count('# Dictation') == 1 and f'## {head}\n\nmilk and eggs\n' in got and '\ntwo\nlines\n' in got, got
    # questions about whether something works go to Claude, small talk does not; "we built it" is a claim
    for q in ('is relay working?', 'did that get pushed', 'is the handover working', 'does the boot sound work'):
        assert relay_route(q) == 'claude', q
    assert claims('We got a trail, but it is only showing relay.')
    # relay mode: talk stays local, work goes to Claude
    for q in ('how are you doing', 'what do you think about that', 'tell me a joke'):
        assert relay_route(q) == 'local', q
    for q in ('fix the boot sound', 'commit and push it', 'yes do that', 'add a button to the app'):
        assert relay_route(q) == 'claude', q
    # replayed from the voice log, session 9: each of these was work or about the app
    for q in ("It looks good. Let's also pro create a list of all the commands. Since they seems to be will be hidden from the user right away",
              "It doesn't look natural enough.", 'its not in animation', 'its still have a separate.sindos', "I don't hear the sound",
              'Maybe that should be like the the box header for the answer.', 'A highlight what we are talking about.',
              'yeah looking good next ui thing?', 'Mm do the split.', 'nice lets see if we can do more of it without gerting too heavy',
              'not just relay but in general local to claude handover', 'Well there should be a handover, right?', 'Yeah.', 'Goo.',
              'This mode should be for the most seamless interaction', 'What other monetization possible?', 'it looks good',
              'the boot sound is too quiet', 'I think the colours are off', 'hi, the text box is squashed'):
        assert relay_route(q) == 'claude' and not is_chat(q), q
    for q in ('how are you doing', 'How are you?', 'tell me a joke', 'what do you think of rainy days', 'thanks', 'Testing.',
              'hey, can you hear me', 'good night'):
        assert relay_route(q) == 'local', q
    assert claims('Got it. List of all commands is ready.') and not claims('It is done by the server, not the model.')
    hooks.selftest()
    assert '[[show:wrapBtn]]' in (guide_verb('what does the shut down button do?') or '')
    assert guide_verb('what does Claude do') is None or '[[show:' in guide_verb('what does Claude do')
    assert guide_verb('what does this error do to the build') is None
    # last-turn record
    rec = new_record('hello')
    assert rec['started_at'] and rec['done_at'] is None and rec['reply'] == ''
    assert callable(status.build_status)
    # the target: missing file and garbage both mean the desk; only desk or a uuid survive
    uid = '0d938a66-9651-4b08-8ea7-6d83c8994841'
    assert parse_target(None) == 'desk' and parse_target('') == 'desk'
    assert parse_target('garbage') == 'desk' and parse_target(uid[:-1]) == 'desk'
    assert parse_target(' desk\n') == 'desk' and parse_target(uid + '\n') == uid
    assert parse_target('../../etc/passwd') == 'desk'
    assert read_target(Path(tempfile.mkdtemp()) / 'absent') == 'desk'
    assert {m['name'] for m in models_report()} == set(verbs.MODELS)
    assert sum(m['active'] for m in models_report()) == 1
    # one-time pairing links: single use, expiry, cap
    clock = [1000.0]
    n1 = pair_issue('web', now=lambda: clock[0])
    assert pair_consume(n1, now=lambda: clock[0]) == 'web'
    assert pair_consume(n1, now=lambda: clock[0]) is None, 'a web nonce must burn on first use'
    n3 = pair_issue('apk', now=lambda: clock[0])
    assert [pair_consume(n3, now=lambda: clock[0]) for _ in range(4)] == ['apk', 'apk', 'apk', None], 'an apk nonce serves three fetches'
    n4 = pair_issue('apk', now=lambda: clock[0]); pair_consume(n4, now=lambda: clock[0]); clock[0] += 121
    assert pair_consume(n4, now=lambda: clock[0]) is None, 'an apk nonce dies two minutes after first use'
    n2 = pair_issue('web', now=lambda: clock[0]); clock[0] += PAIR_TTL + 1
    assert pair_consume(n2, now=lambda: clock[0]) is None, 'an expired nonce must not serve'
    for _ in range(PAIR_MAX + 2): pair_issue('apk', now=lambda: clock[0])
    assert len(PAIR) <= PAIR_MAX
    try: pair_issue('nope'); assert False
    except ValueError: pass
    print('pair: single-use, expiry, cap ok')
    assert model_in('x\n{"type":"system","model":"no"}\n{"type":"assistant","message":{"model":"claude-opus-9-1"}}') == 'claude-opus-9-1'
    assert model_in('{"type":"assistant","message":{"model":"<synthetic>"}}') == ''
    # personality dials: a scratch file, never the live one
    live_pf = globals()['PERSONA_FILE']
    globals()['PERSONA_FILE'] = Path(tempfile.mkdtemp()) / 'persona.json'
    try:
        assert get_persona() == PERSONA_DEFAULTS
        assert set_persona({'humor': 150, 'warmth': -5, 'bogus': 1})['humor'] == 100
        assert get_persona()['warmth'] == 0 and 'bogus' not in get_persona()
        assert '[[show:gear]]' in (guide_verb('where is the gear') or ''), 'guide: gear'
        assert '[[show:clip]]' in (guide_verb("where's the paperclip?") or ''), 'guide: clip'
        assert guide_verb('what is the weather') is None and guide_verb('show me the logs') is None, 'guide: no guess'
        assert (guide_verb('show me around') or '').count('[[show:') >= 5, 'guide: tour'
        assert persona_verb('set humor to 75 percent').startswith('Humor set to 75')
        assert get_persona()['humor'] == 75
        assert persona_verb('Directness 90.') and get_persona()['directness'] == 90
        assert persona_verb('humor to 40%') and get_persona()['humor'] == 40
        assert persona_verb('less detail') and get_persona()['detail'] == 20
        assert detail_length() == 'one' and parse_opts('', None, detail_length())['verbosity'] == 'one' and parse_opts('{"verbosity":"full"}', None, 'one')['verbosity'] == 'full'
        assert persona_verb('more warmth') and get_persona()['warmth'] == 20
        assert persona_verb('no humor') and get_persona()['humor'] == 0
        assert persona_verb('max directness') and get_persona()['directness'] == 100
        assert persona_verb('reset personality') and get_persona() == PERSONA_DEFAULTS
        assert persona_verb('show my settings').endswith('Humor: 30%, Directness: 70%, Warmth: 50%, Initiative: 50%, Persistence: 50%, Detail: 40%, Casual: 40%, Updates: 50%, Transcript: 100%.')
        assert persona_verb('casual 80') and get_persona()['casual'] == 80
        assert persona_verb('more initiative') and get_persona()['initiative'] == 70
        assert persona_verb('no persistence') and get_persona()['persistence'] == 0
        assert 'Initiative 70%: after the answer, say what' in persona_text() and 'Persistence 0%: say your view once' in persona_text()
        # no swearing: on everywhere from the start, whatever Casual shows, lifted only in words, kept through a dial change
        assert no_swearing() and persona.NO_SWEARING in persona_text() and local_style() == ''
        assert persona.NO_SWEARING in persona_page() and persona.NO_SWEARING in persona_desk() and 'damn' not in persona_page()
        for q in ('more swearing', 'swearing 80', 'set the swearing dial to 100%', 'max swearing'):
            assert 'Say casual 80' in persona_verb(q) and 'stays off' in persona_verb(q) and no_swearing(), q
        assert persona_verb('Swearing is fine.') == 'Swearing is fine here.' and not no_swearing()
        assert persona.NO_SWEARING not in persona_text() + persona_page() + persona_desk() and 'mild swear word' in persona_text()
        assert 'PASS' in local_style() and 'mild' in local_style()
        assert persona_verb('casual 40') and not no_swearing() and local_style() == '' and 'swear' not in persona_text()
        assert 'yours is at 40' in persona_verb('swearing is okay here')
        for q in ('no swearing', 'No swearing, please.', "Don\u2019t swear.", 'no profanity', 'swearing 0', 'less swearing', 'stop swearing'):
            set_no_swearing(False)
            assert persona_verb(q) == 'No swearing here, whatever Casual shows.' and no_swearing(), q
        for q in ('is swearing fine', 'swearing is fine in the song title', 'no swearing in the letter to my landlord'):
            assert swear_verb(q) is None and no_swearing(), q
        set_no_swearing(False); persona_verb('reset the dials')
        assert no_swearing()
        # a saved Swearing value: 34 and up becomes Casual, lower starts at 40, and neither allows swearing by itself
        for old, want in (({'swearing': 80}, 80), ({'swearing': 34}, 34), ({'swearing': 33}, 40), ({'swearing': 0}, 40),
                          ({'swearing': 80, 'casual': 10}, 10), ({'swearing': 'x'}, 40)):
            PERSONA_FILE.write_text(json.dumps({'projects': {_persona_project(): old}}))
            assert get_persona()['casual'] == want and no_swearing(), old
        PERSONA_FILE.write_text(json.dumps({'swearing': 90, 'projects': {_persona_project(): {'swearing': 5}}}))
        assert get_persona()['casual'] == 40, "the project's own low value wins over the shared one"
        set_persona({'humor': 35})
        assert get_persona()['casual'] == 40 and 'swearing' not in _persona_raw()['projects'][_persona_project()]
        PERSONA_FILE.write_text('{broken')
        assert no_swearing() and get_persona() == PERSONA_DEFAULTS
        set_persona(dict(PERSONA_DEFAULTS))
        assert local_extra('how are you') == '' and 'next' in local_extra('what is next on the plan').lower()
        assert _GAVE_UP.search("Hell no, I can't do that.") and _GAVE_UP.search("Hell yeah, I'll turn off your lights.")
        assert _ACTION.search('Can you turn off my bedroom lights?')
        for no in ('what is the weather', 'it was 75 percent done', 'more', 'set a timer to 75',
                   'the humor in that was 75 percent', 'no', 'detail the plan', 'tell me more about warmth'):
            assert persona_verb(no) is None, no
        t = persona_text({'humor': 80, 'directness': 10, 'detail': 50, 'warmth': 70})
        assert 'Humor 80%' in t and 'Directness 10%' in t and 'dry joke' in t and ')' not in t
        assert _PHONE_TAIL.sub('', 'hi' + persona_tail()) == 'hi'
        persona.selftest()
        set_persona({'humor': 90})
        assert 'Be dry and sarcastic' in persona_desk() and '# konputer' in persona_page()
        _f = Path(re.search(r'read (\S+) now', persona_desk()).group(1))
        assert '## Humor 90%' in _f.read_text() and _f.is_relative_to(PERSONA_FILE.parent)
        _keep = persona.levels
        persona.levels = lambda *a, **k: 1 / 0                      # broken files: the old wording, never an error
        assert 'dry joke' in persona_desk() and 'dry joke' in persona_page()
        persona.levels = _keep
        assert desk.phone_tag('brief') == desk.TAG and 'ONE short sentence' in desk.phone_tag('one') and desk.phone_tag('full') != desk.TAG
        assert all(_PHONE_TAIL.sub('', 'hi' + desk.phone_tag(v)) == 'hi' for v in ('one', 'brief', 'full'))
        assert _PHONE_TAIL.sub('', 'paperclip test  (spoken from the phone and shown; lines of three') == 'paperclip test'
        for yes in (True, False):                 # multi-pick: the items reach Claude, never the screen
            assert _job_cmd(['sleep 9', "/bin/bash -c x && eval 'sleep 9; echo \"a b\"' < /dev/null && pwd -P >| /tmp/c-1-cwd"]) == 'sleep 9; echo "a b"'
            assert _job_cmd(["bash -c eval 'grep '\"'\"'x y'\"'\"' f' && pwd -P >| /tmp/c"]) == "grep 'x y' f" and _job_cmd(['make  all']) == 'make all'
            tail = picked_tail(['Volume: hold it (the speaker).', 'Boxes :)'], yes)
            assert 'Volume: hold it the speaker; Boxes :.' in tail and ('stay in the batch' in tail) == yes, tail
            assert _screen_user('These passed' + tail + '\n\n(I\'m replying to this earlier message in the chat: "x")') == 'These passed'
        assert '{projects}' not in commands_text() and '‹project›' in commands_text()
        # the clerk: every phrase it can produce is one a fixed verb already answers (read-only checks:
        # persona_verb would set the dial, so the dial is matched by its pattern; notes act in a temp folder)
        import clerk
        clerk.selftest()
        lists.selftest()
        _P, _projs = Path(tempfile.mkdtemp()), registered_projects()   # note verbs act: never on the real notes
        (_P / 'notes').mkdir(); (_P / 'context').mkdir()
        (_P / 'notes' / 'groceries.md').write_text('# Groceries\n\n- milk\n'); (_P / 'context' / 'next.md').write_text('# Next\n')
        _ex = {'model': ('opus', ''), 'effort': ('high', ''), 'router': ('relay', ''), 'dial': ('humor', '75'),
               'project': (next(iter(_projs), ''), ''), 'open': ('next', ''), 'where': ('gear', ''), 'newlist': ('groceries', ''),
               'add': ('milk', 'groceries'), 'remove': ('milk', 'groceries'), 'show': ('groceries', ''),
               'timer': ('five minutes', ''), 'panel': ('settings', ''), 'close': ('activity', ''),
               'switch': ('animations', 'off'), 'colour': ('screen colour', 'green'), 'volume': ('40', ''),
               'highlight': ('paperclip', '')}
        for _k in clerk.COMMANDS:
            if _k == 'project' and not _projs:
                continue
            _a, _b = _ex.get(_k, ('', ''))
            _ph = clerk.phrase({'cmd': _k, 'a': _a, 'b': _b}, list(_projs))
            assert _ph and any(f() for f in (
                lambda: hooks.verb(_ph), lambda: hooks.commands_ask(_ph), lambda: verbs.model_verb(_ph),
                lambda: verbs.effort_verb(_ph), lambda: verbs.project_verb(_ph, _projs), lambda: verbs.control_verb(_ph),
                lambda: router_phrase(_ph), lambda: _PV_SET.match(_ph), lambda: anim_verb(_ph), lambda: timer_verb(_ph),
                lambda: guide_verb(_ph), lambda: fact_verb(_ph), lambda: facts.ask(_ph),
                lambda: skills.ask(_ph, CONF['PROJECT_DIR']), lambda: notes.note_verb(_ph, _P, lambda: ''),
                lambda: verbs.try_verb(_ph, Path(CONF['PROJECT_DIR']), Path(CONF['TMUX_CONF'])))), (_k, _ph)
    # pixel rows travel whole and unspoken, even when they arrive in pieces
        from speakable import BlockSplit as _BS
        _b = _BS(); _o = []
        for _ch in ('A heart.\n[[px]]..##.', '##..\n[[px]].####', '###.\nDone.\n'):
            _o += _b.feed(_ch)
        assert [x[0] for x in _o + _b.end()] == ['A heart.', '[[px]]..##.##..', '[[px]].#######.', 'Done.']
        assert speakable('[[px]]..##..') == '[[px]]..##..'
        keep = globals()['NOTES_FILE']
        with tempfile.TemporaryDirectory() as k:
            globals()['NOTES_FILE'] = Path(k) / 'n.jsonl'
            try:
                add_local_note('show next', 'Here is Next.', src='computer', doc='# Next')
                assert [t['who'] for t in screen_turns(500) if t['who'] in ('computer', 'doc')
                        and not t['text'].startswith('The desk is now on')] == ['computer', 'doc']
                assert local_notes(6) == [] and len(local_notes(6, every=True)) == 1
            finally:
                globals()['NOTES_FILE'] = keep
        shown = show_attached('look (Attached from the phone; open each with Read: /a/.phone-inbox/20261128-140438-shot.png)')
        assert _PHONE_TAIL.sub('', shown) == 'look\n\U0001F4CE shot.png', shown
        lit = set()
        m1 = server_marks('Slide the take back dial to five.', lit)
        assert '[[show:graceDial]]' in m1 and m1.index('[[show:') < m1.index(' to five'), m1
        assert server_marks('Use the local model for that.', set()) == 'Use the local model for that.'
        assert server_marks('Pick one. [[show:gear]]', set()) == 'Pick one. [[show:gear]]'
        assert '[[show:wrapBtn]]' in server_marks("That's a good place to stop.", set())
        assert '[[file:CLAUDE.md]]' in server_marks('It is in CLAUDE.md now.', set(), str(Path(__file__).resolve().parents[2]))
        assert '[[file:' not in server_marks('See nowhere/missing.py.', set(), str(Path(__file__).resolve().parents[2]))
        lit = {'a', 'b', 'c'}
        assert server_marks('Open the gear.', lit) == 'Open the gear.'
    finally:
        globals()['PERSONA_FILE'] = live_pf
    print('persona: dials, verbs, text ok')
    persona_selftest()
    # notes: md files by voice, writes only in notes/, nothing outside the project
    with tempfile.TemporaryDirectory() as d:
        nv = lambda t, r='': notes.note_verb(t, d, lambda: r)
        assert 'no notes yet' in nv('list my notes')['say'][0][0]
        assert nv('make a list called groceries')['say'][0][0].startswith('Made Groceries')
        assert 'already exists' in nv('make a list called groceries')['say'][0][0]
        assert '3 items now' in nv('computer, add milk, eggs and bread to the groceries list')['say'][0][0]
        assert nv('add a button to the panel') is None          # not a note: still Claude's
        assert '- milk' in nv('show me the grocery list')['doc']
        assert nv('read me the grocery list')['ask'] and '- milk' in nv('read it')['context']
        assert nv('Is it back? Go for it, read it.')['ask'] and nv('Can you show me that note?')['doc']
        assert 'Took eggs off' in nv('take eggs off groceries')['say'][0][0]
        assert 'no item' in nv('remove cheese from groceries')['say'][0][0]
        assert nv('save that as ideas', 'A reply [[show:gear]] here.')['say'][0][0] == 'Saved that as Ideas.'
        assert 'gear' not in (Path(d) / 'notes' / 'ideas.md').read_text()
        assert nv('save that as ../../etc/passwd', 'x') and not (Path(d) / 'etc').exists()
        assert all(p.parent == Path(d) / 'notes' for p in Path(d).rglob('*.md'))
        (Path(d) / 'context').mkdir(); (Path(d) / 'context' / 'next.md').write_text('# Next\n\n1. One.\n')
        assert '1. One.' in nv('show me next')['doc'] and nv('read me next')['ask']
        assert nv('summarize next')['ask'] and 'One.' in nv('summarize next')['context']
        assert nv('show me the gear') is None and nv('read me the log') is None
        # edit, rename, delete, restore, draft — notes/ only, nothing lost for good
        assert nv('change milk to oat milk in groceries')['say'][0][0].startswith('Changed milk')
        assert 'oat milk' in (Path(d) / 'notes' / 'groceries.md').read_text()
        assert nv('rename groceries to shopping')['say'][0][0] == 'Renamed Groceries to Shopping.'
        assert '# Shopping' in (Path(d) / 'notes' / 'shopping.md').read_text()
        assert nv('delete the shopping list')['say'][0][0].startswith('Deleted Shopping')
        assert not (Path(d) / 'notes' / 'shopping.md').exists() and list((Path(d) / 'notes' / '.trash').glob('shopping--*.md'))
        assert nv('bring back shopping')['say'][0][0] == 'Brought back Shopping.'
        assert nv('delete nothing here') is None
        assert nv('delete the old branch') is None and nv('rename the function to foo') is None
        assert nv('remove oat milk from shopping')['say'][0][0].startswith('Took oat milk')
        dv = nv('write a note about packing for the trip')
        assert dv['draft'] and dv['name'] == 'Packing for the trip' and not dv['path'].exists()
        assert 'thinking aloud' in notes.save_draft(d, dv['path'], 'Okay, let me think. The user wants')[0][0]
        assert not dv['path'].exists()
        assert notes.save_draft(d, dv['path'], '- passport\n- charger')[0][0].startswith('Wrote')
        assert dv['path'].read_text().startswith('# Packing for the trip\n\n- passport')
        assert 'already a note' in nv('write a note about packing for the trip')['say'][0][0]
        assert nv('show me the files')['say'][0][0].endswith('files:')
        assert nv('show me the files')['browse'] == '' and nv('list the files in context')['browse'] == 'context'
        top = notes.browse(d); assert any(x['name'] == 'context' for x in top['dirs'])
        assert notes.peek(d, 'context/next.md')['text'].startswith('# Next') and notes.peek(d, '../etc/passwd') is None
        r = nv('open next'); assert r['act'] == 'open' and r['reveal'] == 'next.md' and '1. One.' in r['doc']
        for q in ('Show to me in the file, bro.', 'show it to me in the files', 'show next in the file explorer'):
            assert nv(q)['reveal'], q
        (Path(d) / 'notes' / 'fresh.md').write_text('# Fresh\n')
        os.utime(Path(d) / 'notes' / 'fresh.md', (time.time() + 5,) * 2)     # file times are coarse
        assert nv('show me that note in the files')['reveal'] == 'fresh.md'
        assert nv('open the session') is None and nv('open settings') is None
        assert 'only delete notes' in nv('delete next')['say'][0][0] and (Path(d) / 'context' / 'next.md').exists()
        r = nv('rename shopping to market'); assert (r['act'], r['was'], r['reveal']) == ('rename', 'shopping.md', 'market.md')
        r = nv('delete market'); assert (r['act'], r['was']) == ('delete', 'market.md')
        r = nv('bring back market'); assert (r['act'], r['reveal']) == ('restore', 'market.md')
        r = nv('where is next'); assert r['browse'] == 'context' and r['reveal'] == 'next.md'
        with tempfile.TemporaryDirectory() as g:             # a deleted tracked file leaves the list
            (Path(g) / 'kept.md').write_text('x'); (Path(g) / 'gone.md').write_text('x')
            subprocess.run(['git', '-C', g, 'init', '-q'], check=True)
            subprocess.run(['git', '-C', g, 'add', '-A'], check=True)
            (Path(g) / 'gone.md').unlink()
            assert notes.browse(g)['files'] == ['kept.md']
        assert nv('where is context')['reveal'] == 'context' and nv('where is the flux capacitor') is None
        assert anim_verb('Test all the animations') and anim_verb('show me the animations') and anim_verb('again bring up animation screen') and not anim_verb('fix the animation bug')
        for q, want in (('Set set a timer for one minute.', '1 minute'), ('start a 30 second timer', '30 seconds'),
                        ('Can you set a timer for two minutes?', '2 minutes'), ('timer for half a minute', '30 seconds'),
                        ('set a timer for 1 minute and 30 seconds', '90 seconds'), ('set a timer for an hour', '60 minutes'),
                        ('Set a timer for twenty five minutes', '25 minutes'), ('All right, send the timer for ten seconds.', '10 seconds')):
            assert timer_verb(q) == f'Timer on: wait {want}.', (q, timer_verb(q))
        assert timer_verb('set a timer').startswith('How long') and timer_verb('We added the timers last session') is None
        assert timer_verb('why did the timer not start after you said wait a minute') is None
        for q in ('Send it then send the note to the claw.', "Let's also not let the usage get this high.", 'Search this projects and get the best features.',
                  "Yeah, let's send this to the", 'Can you check if anything like that exists?', 'Provide the priority list.', 'go', 'add to the list'):
            assert _ACTION.search(q), q
        for q in ('how are you', 'why did the priority list', 'tell me a joke', 'I like to go there'):
            assert not _ACTION.search(q), q
        for q in ("I don't have the ability to set timers.", "I don't know when cloud limits reset.", 'PASS',
                  "I'm searching for projects that match.", 'On it.', 'That information is not in the project notes.'):
            assert _GAVE_UP.search(q), q
        for q in ('Yes, wake up is specific to this project.', 'The next objective is phone testing.',
                  'Passwords are best kept in a manager.', 'I will say mornings are fine.'):
            assert not _GAVE_UP.search(q), q
        # replayed from the phone, session 7: each went wrong when the local model had it
        for q in ('Mm do the split.', 'Goo.', 'go for it', "Yeah, let's try number one.", 'Send it then send the note to the claw.',
                  'We already should have a prayer to list.'):
            assert _ACTION.search(q), q
        for q in ('good morning', 'what do you think', 'do you have a favourite', 'how is it going'):
            assert not _ACTION.search(q), q
        for a in ('Split done: local skills now show with edge line.', 'Got it \u2014 we\u2019ll split skills into local and global.',
                  "Alright, I'll make that inline arrow.", 'Ten seconds. Timer starts now.', 'Hell yeah, the capture is weak. I\'ll fix it next session.'):
            assert claims(a), a
        for a in ('Well done.', 'The next objective is phone testing.', 'We added timers last session.', 'I think mornings are fine.',
                  'It is done by the server, not the model.'):
            assert not claims(a), a
        for q, said_, ok in (('Rul rule book should be the first thing to write down.', 'write a note about rul rule book', False),
                             ('We already should have a prayer to list.', 'make a list called prayer-to-list', False),
                             ("Last thing. Let's create a note for all the features.", 'write a note about features', True),
                             ('Can you make me a shopping one', 'make a list called shopping', True),
                             ('show me that rulebook', 'open rulebook', True)):
            assert intent.allowed(q, said_) is ok, q
        for q in ('next objective', "So what's the next objective?"):
            assert verbs.try_verb(q, Path(CONF['PROJECT_DIR']), Path(CONF['TMUX_CONF']))[0] == 'status', q
        rl = {'five_hour': {'used_percentage': 96, 'resets_at': 2000}, 'seven_day': {'used_percentage': 21, 'resets_at': 900000}}
        assert 'Five-hour limit: 96% used' in fact_verb('When is Cloud Limit resets?', rl, 1000)
        assert fact_verb('how much usage is left', rl, 1000) and fact_verb('what is the limit of a list', rl, 1000) is None
        assert verbs.try_verb('whats the next objective?', Path(CONF['PROJECT_DIR']), Path(CONF['TMUX_CONF']))[0] == 'status'
        assert dials_verb('Show me the dials') and dials_verb('Well when you show the dials, they should be interactive')
        assert dials_verb('show me the files') is None and dials_verb('where is the humor dial') is None
        assert intent.phrase({'action': 'rename', 'target': 'notes/packing.md', 'to': 'trip'}) == 'rename packing to trip'
        assert intent.phrase({'action': 'none', 'target': 'x', 'to': ''}) == '' and intent.phrase({'action': 'browse', 'target': '', 'to': ''}) == 'show me the files'
        assert intent.HINT.search('oh show me that packing thing') and not intent.HINT.search('how are you today')
        assert drifted('Тест Дэ анимэйшнс.') and not drifted('Test the animations') and not drifted('это уже длинное предложение на русском языке которое надо оставить как есть')
        assert _mtime(Path(d) / 'gone.output') == 0.0
        assert no_fillers('Uh can we, um, add uh milk?') == 'Can we, add milk?'
        assert no_fillers('So, uh. Show me the umbrella list, uh-huh.') == 'So, Show me the umbrella list, uh-huh.'
        assert no_fillers('The drum hum is fine.') == 'The drum hum is fine.' and no_fillers('um uh') == ''
        assert notes.is_files_phrase('Show me the файлс.') and notes.is_files_phrase('Покажи файлы')
        assert notes.is_files_phrase('Show me the files.') and not notes.is_files_phrase('show me the gear')
        assert nv('what files are in the project')['say'] and nv('list the files in context')['say'][1][0] == 'context/next.md.'
    print('notes: verbs, bounds ok')
    cloud.selftest()
    assert agentloop.selftest() == "agentloop ok"
    import tempfile as _tf
    _g = globals()
    _saved = {k: _g[k] for k in ('STATE_DIR', 'CLOUD_PROVIDER_FILE', 'CLOUD_MODEL_FILE', 'LOCAL_MODEL_FILE')}
    with _tf.TemporaryDirectory() as _d2:
        try:
            _q = Path(_d2)
            _g.update(STATE_DIR=_q, CLOUD_PROVIDER_FILE=_q / 'cloud-provider', CLOUD_MODEL_FILE=_q / 'cloud-model.json',
                      LOCAL_MODEL_FILE=_q / 'local-model')
            assert cloud_provider() == 'claude' and cloud_model() == ''
            CLOUD_PROVIDER_FILE.write_text('groq')
            assert cloud_provider() == 'claude'          # no key: still claude
            cloud.set_key(_q, 'groq', 'k' * 24)
            assert cloud_provider() == 'groq' and cloud_model() == cloud.DEFAULT_CLOUD['groq'][0]
            cloud.set_key(_q, 'gemini', 'k' * 24)
            CLOUD_PROVIDER_FILE.write_text('gemini')
            set_cloud_model('gemini:gemini-2.5-flash')
            assert cloud_model() == 'gemini:gemini-2.5-flash' and cloud_provider() == 'gemini'
            assert cloud_label() == 'gemini \u00b7 ' + cloud.describe('gemini:gemini-2.5-flash')['short']
            _on = [x['id'] for x in slots_report()['gemini'] if x['on']]
            assert _on == ['gemini:gemini-2.5-flash'], _on
        finally:
            _g.update(_saved)
    with _tf.TemporaryDirectory() as _d:
        _p = Path(_d)
        assert cloud.default_slots(_p, 'a:1', ['b:1', 'a:1', 'c:1', 'd:1']) == {'local': ['a:1', 'b:1', 'c:1']}
        cloud.set_key(_p, 'groq', 'x' * 24)
        assert oct((_p / 'keys.json').stat().st_mode & 0o777) == '0o600' and cloud.has_key(_p, 'groq')
        _sl = cloud.default_slots(_p, 'a:1', [])
        assert _sl == {'local': ['a:1'], 'groq': cloud.DEFAULT_CLOUD['groq']}, _sl
        cloud.save_slots(_p, cloud.set_slot(_sl, 'local', 1, 'z:2'))
        assert cloud.load_slots(_p, 'a:1', [])['local'] == ['a:1', 'z:2']
    _out = []
    _feed, _fin = cloud.make_consumer(_out.append, speakable)
    for _pc in ('Hello the', 're. How are', ' you? Fine', ' thanks'):
        _feed(_pc)
    _fin()
    assert len(_out) == 3 and _out[0].startswith('Hello there') and _out[-1] == 'Fine thanks', _out
    assert not cloud.key_command('tell me about gemini key rotation please and thanks')
    prompts.selftest()
    engines.selftest()
    keepstore.selftest()
    skills.selftest()
    facts.selftest()
    signin.selftest()
    addons.selftest()
    if tvcmd:
        tvcmd.selftest()
    spell.selftest()
    touch.selftest()
    paths.selftest()
    print('SELFTEST OK')


class QuietServer(ThreadingHTTPServer):
    """A phone that leaves mid-answer is normal: no traceback for it, so the log shows real faults."""

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            super().handle_error(request, client_address)


def main():
    if '--selftest' in sys.argv:
        selftest()
        return
    if '--selfcheck' in sys.argv:
        print('conf:', CONF_PATH, 'exists' if CONF_PATH.is_file() else 'MISSING (defaults)')
        print('token set:', bool(CONF['COMMS_TOKEN']))
        print('app dir:', APP_DIR, 'ok' if (APP_DIR / 'index.html').is_file() else 'MISSING')
        bad = ['/../server/comms.py', '/..%2Fserver%2Fcomms.py', '/.hidden', '/icons/../../server/comms.py']
        leaks = [b for b in bad if static_file(b)]
        print('static traversal guard:', 'ok' if not leaks else f'LEAK {leaks}')
        print('static index:', 'ok' if static_file('/') else 'MISSING')
        print('claude:', CONF['CLAUDE_BIN'],
              'ok' if Path(CONF['CLAUDE_BIN']).is_file() else 'MISSING')
        print('statusline:', CONF['STATUSLINE_CMD'],
              'ok' if Path(CONF['STATUSLINE_CMD']).is_file() else 'MISSING')
        print('desk module:', 'present' if desk is not None else 'absent (voice only)')
        print('vocab:', vocabulary())
        return
    if not CONF['COMMS_TOKEN']:
        sys.exit('COMMS_TOKEN is empty — refusing to serve tool execution without auth. '
                 f'Set it in {CONF_PATH}.')
    port = int(CONF['COMMS_PORT'])
    srv = QuietServer((CONF['COMMS_HOST'], port), Handler)
    if PROJECT_FILE.is_file() and not apply_project(PROJECT_FILE.read_text().strip()):
        PROJECT_FILE.unlink(missing_ok=True)    # a project that went away: back home
    for line in addons.problems():
        log_turn('addon', line, 0.0)
    profiles_refresh()          # warm the board's profile cache; nothing waits on it
    threading.Thread(target=get_model, daemon=True).start()  # warm the model

    def _warm_voices():          # the first line would wait 1-2 s for the voice to load
        try:
            tts_wav('Ready.')
        except Exception:
            pass
    threading.Thread(target=_warm_voices, daemon=True).start()
    local_prewarm()              # and the local model's cached conversation
    for name, d in registered_projects().items():      # logs from before s32 get their <project>-<date>-<count> names
        try:
            got = sessionlog.adopt(d, name)
            if got:
                print(f'session logs renamed in {name}: {len(got)}')
        except OSError as e:
            print(f'session logs in {name} not renamed: {e}')
    print(f'comms on 127.0.0.1:{port}, project={CONF["PROJECT_DIR"]}')
    srv.serve_forever()


if __name__ == '__main__':
    main()
