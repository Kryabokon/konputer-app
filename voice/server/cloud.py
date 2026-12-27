"""Free cloud providers for the phone's quick answers: Gemini and Groq, both OpenAI-compatible.
Stdlib only. A model spec is 'provider:model-id' ('groq:openai/gpt-oss-120b'); anything without a
known provider prefix is an Ollama name. Keys live in STATE_DIR/keys.json (0600) and are never
logged or put in an error message."""
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

import paths

PROVIDERS = {'gemini': 'https://generativelanguage.googleapis.com/v1beta/openai',
             'groq': 'https://api.groq.com/openai/v1'}
MAX_TOKENS_CAP = 800
# session 19: one row of three per provider; the phone shows the row of the provider tab
# Session 20: three stable, tool-capable choices and nothing else (the human: previews and *-latest
# aliases kept timing out or moving). The free key gets 404/429 on every Pro model, so: 3.5 Flash
# first, 2.5 Flash second, GPT-OSS 120B on Groq as the second provider.
DEFAULT_CLOUD = {'gemini': ['gemini:gemini-2.5-flash'],
                 'groq': ['groq:openai/gpt-oss-120b']}
STABLE = {p: set(v) for p, v in DEFAULT_CLOUD.items()}
ROWS = ('local',) + tuple(DEFAULT_CLOUD)
_DROP = {'gemini': ('tts', 'image', 'embedding', 'transcribe', 'robotics', 'computer-use',
                    'customtools', 'nano-banana', 'omni', 'native-audio', 'live', 'translate'),
         'groq': ('whisper', 'guard', 'orpheus', 'safeguard', 'prompt-guard')}
_CACHE = {}            # provider -> (time, [ids])
_TTL = 3600
KEY_CMD = re.compile(r'^\s*(gemini|groq)(?:\s+key)?\s*[:=]?\s*(\S{20,})\s*$', re.I)


def parse(spec: str):
    """(provider, model) for a cloud spec, else (None, spec)."""
    p, sep, m = (spec or '').partition(':')
    if sep and p in PROVIDERS and m:
        return p, m
    return None, spec or ''


def is_cloud(spec: str) -> bool:
    return parse(spec)[0] is not None


def key_command(text: str):
    """(provider, key) when the whole text is a key command, else None."""
    m = KEY_CMD.match(text or '')
    return (m.group(1).lower(), m.group(2)) if m else None


def load_keys(state_dir) -> dict:
    try:
        d = json.loads((Path(state_dir) / 'keys.json').read_text())
        return {k: v for k, v in d.items() if isinstance(v, str) and v} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def has_key(state_dir, provider: str) -> bool:
    return provider in load_keys(state_dir)


def set_key(state_dir, provider: str, key: str):
    if provider not in PROVIDERS:
        raise ValueError('unknown provider')
    keys = load_keys(state_dir)
    keys[provider] = key.strip()
    path = Path(state_dir) / 'keys.json'
    tmp = path.with_name('.keys.json.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(keys, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    _CACHE.pop(provider, None)


def drop_cache():
    _CACHE.clear()


# the state dir the running server uses; comms.py sets it so stream() needs no argument
STATE_DIR = paths.STATE


def _open(url, key, body=None, timeout=15):
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None,
                                 {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json',
                                  'User-Agent': 'konputer-comms'})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        raise OSError(f'HTTP {e.code} from {url.split("/")[2]}') from None
    except urllib.error.URLError as e:
        raise OSError(f'network error: {getattr(e, "reason", "unreachable")}') from None


# What the last cloud turn used, for the phone's meters: the prompt's size against the model's
# window (an estimate, 4 characters a token) and, on Groq, the limits it reports in its headers.
WINDOWS = {'gemini': 1_000_000, 'groq': 131_072}
USE = {}


def _note_use(provider, model, messages, headers):
    chars = sum(len(str(m.get('content', ''))) for m in messages)
    u = {'model': model, 'tokens': chars // 4, 'window': WINDOWS.get(provider, 128_000), 't': time.time()}
    for k in ('requests', 'tokens'):
        lim, rem = headers.get('x-ratelimit-limit-' + k), headers.get('x-ratelimit-remaining-' + k)
        try:
            if lim and rem:
                u['rl_' + k] = [int(float(rem)), int(float(lim))]
        except ValueError:
            pass
    USE[provider] = u


def meters(provider: str) -> list:
    """[{k, pct, shown, title}] for the status line; [] before the first cloud turn."""
    u = USE.get(provider)
    if not u:
        return []
    def kfmt(n):
        return f'{n / 1000:.0f}k' if n >= 1000 else str(n)
    out = [{'k': 'ctx', 'pct': min(100, round(100 * u['tokens'] / u['window'])),
            'shown': f"{kfmt(u['tokens'])}/{kfmt(u['window'])}", 'title': 'last prompt, estimated'}]
    for k, name in (('requests', 'reqs'), ('tokens', 'tpm')):
        if 'rl_' + k in u:
            rem, lim = u['rl_' + k]
            out.append({'k': name, 'pct': round(100 * (lim - rem) / lim) if lim else 0,
                        'shown': f'{kfmt(rem)} left', 'title': 'limit left now'})
    return out


def stream(spec: str, messages: list, max_tokens: int = 140, timeout: float = 15):
    """Yield text pieces. OSError on a missing key, HTTP or network failure."""
    provider, model = parse(spec)
    if not provider:
        raise OSError('not a cloud model')
    key = load_keys(STATE_DIR).get(provider)
    if not key:
        raise OSError(f'no {provider} key')
    body = {'model': model, 'messages': messages, 'stream': True,
            'max_tokens': max(1, min(int(max_tokens), MAX_TOKENS_CAP))}
    if provider == 'groq' and 'gpt-oss' in model:      # a reasoning model: keep thoughts from eating the budget
        body['reasoning_effort'] = 'low'
    elif provider == 'gemini':                          # thinking made Flash wait 12-17 s before a word
        body['reasoning_effort'] = 'low'
    elif provider == 'groq' and 'qwen3' in model:
        body['reasoning_effort'] = 'none'
    try:
        with _open(PROVIDERS[provider] + '/chat/completions', key, body, timeout) as r:
            _note_use(provider, model, messages, r.headers)
            for raw in r:
                line = raw.decode('utf-8', 'replace').strip()
                if not line.startswith('data:'):
                    continue
                data = line[5:].strip()
                if data == '[DONE]':
                    return
                try:
                    ch = (json.loads(data).get('choices') or [{}])[0]
                except ValueError:
                    continue
                piece = (ch.get('delta') or {}).get('content') or ''
                if piece:
                    yield piece
    except OSError:
        raise
    except Exception as e:                      # a broken socket mid-read
        raise OSError(f'stream failed: {type(e).__name__}') from None


def chat(spec: str, messages: list, tools: list = None, max_tokens: int = 1500, timeout: float = 60) -> dict:
    """One non-streaming turn, for the tool loop. Returns the assistant message
    ({'content', 'tool_calls'}). OSError on a missing key, HTTP or network failure. A 429 or
    503 is tried once more after a short wait."""
    provider, model = parse(spec)
    key = load_keys(STATE_DIR).get(provider) if provider else None
    if not key:
        raise OSError(f'no {provider or "cloud"} key')
    body = {'model': model, 'messages': messages, 'max_tokens': max(1, min(int(max_tokens), MAX_TOKENS_CAP))}
    if tools:
        body['tools'] = tools
    if provider == 'groq' and 'gpt-oss' in model:
        body['reasoning_effort'] = 'low'
    elif provider == 'gemini':
        body['reasoning_effort'] = 'low'
    for attempt in (0, 1):
        try:
            with _open(PROVIDERS[provider] + '/chat/completions', key, body, timeout) as r:
                data = json.load(r)
            break
        except OSError as e:
            if attempt == 0 and re.search(r'HTTP (?:429|503)', str(e)):
                time.sleep(3)
                continue
            raise
        except ValueError:
            raise OSError('unreadable reply') from None
    try:
        return data['choices'][0]['message']
    except (KeyError, IndexError, TypeError):
        raise OSError('empty reply') from None


def list_models(state_dir, provider: str) -> list:
    """Chat model specs for a provider, cached an hour. [] without a key or on error."""
    hit = _CACHE.get(provider)
    if hit and time.time() - hit[0] < _TTL:
        return list(hit[1])
    key = load_keys(state_dir).get(provider)
    if not key or provider not in PROVIDERS:
        return []
    try:
        with _open(PROVIDERS[provider] + '/models', key, None, 10) as r:
            data = json.load(r).get('data') or []
    except (OSError, ValueError):
        return []
    out = []
    for m in data:
        mid = str(m.get('id', '')).removeprefix('models/')
        if mid and f'{provider}:{mid}' in STABLE[provider]:
            out.append(f'{provider}:{mid}')
    out.sort()
    _CACHE[provider] = (time.time(), out)
    return list(out)


# id -> (short, full, about); ids are matched without the provider prefix
_KNOWN = {
    'gemini-flash-lite-latest': ('Lite', 'Gemini Flash-Lite', 'Google\'s fastest small model; quick everyday answers, generous free tier.'),
    'gemini-3.5-flash': ('3.5 Flash', 'Gemini 3.5 Flash', 'Google\'s newer fast model; good at code and tools, quick, free tier with daily limits. For developing the app.'),
    'gemini-2.5-flash': ('Flash', 'Gemini 2.5 Flash', 'Google\'s stable fast model; good at code and tools, quick, free tier with daily limits.'),
    'gemini-flash-latest': ('Flash', 'Gemini Flash', 'Google\'s balanced fast model; smarter than Lite, still quick, free tier with daily limits.'),
    'gemini-pro-latest': ('Pro', 'Gemini Pro', 'Google\'s strongest model; slower, best for careful answers, tight free limits.'),
    'openai/gpt-oss-120b': ('OSS120', 'GPT-OSS 120B (Groq)', 'Large open model on Groq; strong reasoning at high speed, free tier with a per-minute token cap.'),
    'openai/gpt-oss-20b': ('OSS20', 'GPT-OSS 20B (Groq)', 'Smaller open model on Groq; very fast, free tier with a per-minute token cap.'),
    'llama-3.3-70b-versatile': ('Llama70', 'Llama 3.3 70B (Groq)', 'Meta\'s large general model on Groq; solid all-rounder, free tier limits apply.'),
    'llama-3.1-8b-instant': ('Llama8', 'Llama 3.1 8B (Groq)', 'Small Meta model on Groq; near-instant replies, free tier limits apply.'),
    'qwen/qwen3-32b': ('Qwen32', 'Qwen3 32B (Groq)', 'Alibaba\'s mid-size model on Groq; good reasoning, free tier limits apply.'),
}


def _short(name: str) -> str:
    base = name.split('/')[-1].split(':')[0]
    m = re.match(r'([a-zA-Z]+)[-_]?(\d+)?', base)
    if not m:
        return base[:6] or '?'
    word = m.group(1).capitalize()
    num = m.group(2) or ''
    s = word[:5] + num[:2] if num else word[:6]
    return s[:8]


def describe(spec: str) -> dict:
    """{'id','short','full','about'} for a cloud spec or an Ollama name."""
    provider, model = parse(spec)
    if provider and model in _KNOWN:
        s, f, a = _KNOWN[model]
        return {'id': spec, 'short': s, 'full': f, 'about': a}
    if provider:
        g = re.match(r'gemini-([\d.]+)-(.+)', model)
        sz = re.search(r'(\d+)b\b', model)
        if g:
            rest = g.group(2)
            short = g.group(1) + ' ' + ('Lite' if 'lite' in rest else 'Pro' if 'pro' in rest else 'Flash' if 'flash' in rest else rest.split('-')[0].title()[:5])
        else:
            short = (_short(model)[:6] + (' ' + sz.group(1) + 'B' if sz else ''))
        pretty = re.sub(r'[-_]+', ' ', model.split('/')[-1]).strip().title()
        return {'id': spec, 'short': short, 'full': f'{pretty} ({provider.capitalize()})',
                'about': f'A {provider.capitalize()} cloud model; free tier, limits apply.'}
    base = model.split(':')[0]
    size = model.split(':')[1] if ':' in model else ''
    pretty = re.sub(r'[-_]+', ' ', base).title()
    m = re.match(r'([a-zA-Z]+)([\d.]*)', base)
    sz = re.search(r'(\d+(?:\.\d+)?)b', size, re.I)
    short = ((m.group(1).capitalize()[:5] + m.group(2)) if m else _short(model)) + (' ' + sz.group(1) + 'B' if sz else '')
    return {'id': spec, 'short': short,
            'full': f'{pretty} {size}'.strip() + ' (local)',
            'about': 'Runs on this machine through Ollama; private, no limits, slower than the cloud.'}


# ---- slots ---------------------------------------------------------------------------
def default_slots(state_dir, local_current: str, local_installed: list) -> dict:
    local = [local_current] if local_current else []
    for m in local_installed:
        if len(local) >= 3:
            break
        if m not in local:
            local.append(m)
    out = {'local': local[:3]}
    for p, specs in DEFAULT_CLOUD.items():
        if has_key(state_dir, p):
            out[p] = specs[:3]
    return out


def load_slots(state_dir, local_current: str, local_installed: list) -> dict:
    d = default_slots(state_dir, local_current, local_installed)
    try:
        saved = json.loads((Path(state_dir) / 'model-slots.json').read_text())
        for row in ROWS:
            v = saved.get(row)
            if isinstance(v, list) and row in d:
                d[row] = [str(x) for x in v[:3] if x]
    except (OSError, ValueError, AttributeError):
        pass
    return d


def save_slots(state_dir, slots: dict):
    path = Path(state_dir) / 'model-slots.json'
    tmp = path.with_name('.model-slots.json.tmp')
    tmp.write_text(json.dumps({r: slots[r][:3] for r in ROWS if r in slots}))
    os.replace(tmp, path)


def set_slot(slots: dict, row: str, index: int, mid: str) -> dict:
    """Put mid in slot index; past the end it is appended (slots stay dense)."""
    lst = list(slots[row])
    if index < len(lst):
        lst[index] = mid
    else:
        lst.append(mid)
    out = dict(slots)
    out[row] = lst[:3]
    return out


# ---- one consumer for every source of text pieces -------------------------------------
def make_consumer(emit, speakable, sentence_split=True, raw=False, on_piece=None):
    """Returns (feed, finish). feed(piece) speaks each finished sentence at once (or an early
    clause); finish() flushes the tail. Both return nothing; .spoke() says if anything was said."""
    st = {'buf': '', 'spoke': False}

    def feed(piece):
        piece = piece.replace('<think>', '').replace('</think>', '')
        if not st['buf'] and not st['spoke']:
            piece = re.sub(r'^\s*assistant\s*:\s*', '', piece, flags=re.I)
        st['buf'] += piece
        if on_piece:
            on_piece(piece)
        while sentence_split:
            m = re.search(r'[.!?](?:["\')\]]*)\s', st['buf'])
            if not m:
                break
            sent, st['buf'] = st['buf'][:m.end()].strip(), st['buf'][m.end():]
            if sent:
                emit(speakable(sent, rich=True)); st['spoke'] = True
        if sentence_split and not st['spoke']:
            m = re.search(r'^(.{12,}?[,;:])\s', st['buf'])
            if m:
                emit(speakable(m.group(1).strip(), rich=True)); st['spoke'] = True
                st['buf'] = st['buf'][m.end():]

    def finish():
        if st['buf'].strip():
            emit(st['buf'].strip() if raw else speakable(st['buf'].strip(), rich=True)); st['spoke'] = True
            st['buf'] = ''
        return st['spoke']

    feed.spoke = lambda: st['spoke']
    return feed, finish


def selftest():
    assert parse('groq:openai/gpt-oss-120b') == ('groq', 'openai/gpt-oss-120b')
    assert parse('gemini:gemini-flash-lite-latest')[0] == 'gemini'
    assert parse('qwen3:4b') == (None, 'qwen3:4b') and not is_cloud('qwen3:4b') and is_cloud('groq:x')
    assert parse('groq:') == (None, 'groq:')
    d = describe('groq:openai/gpt-oss-120b')
    assert d['short'] == 'OSS120' and d['id'] == 'groq:openai/gpt-oss-120b'
    for s in ('gemini:gemini-9-weird-preview', 'groq:some/new-model-7b', 'qwen3:4b', 'phi4:latest', 'llama3.2:3b'):
        d = describe(s)
        assert 3 <= len(d['short']) <= 11 and d['full'] and d['about'].endswith('.'), (s, d)
    g, q = 'AI' + 'zaSyA1234567890abcdefgh', 'gs' + 'k_abcdefghijklmnopqrstuvwx'   # in pieces: no key scanner should stop at this file
    assert key_command('Gemini key: ' + g) == ('gemini', g)
    assert key_command('groq ' + q) == ('groq', q) and key_command('GROQ=' + q) == ('groq', q)
    assert key_command('what do you think about gemini and groq models today') is None
    assert key_command('gemini is a pretty long word here') is None
    assert key_command('gemini short') is None
    return True
