"""Quick acks for the send window (session 18).

After you let go of the talk button (or hit send) the message waits a few seconds so a tap can
take it back. Meanwhile the app shows one short line: an ack ("On it.") and, if you pull the
message back, an undo line ("Changed your mind? I'll wait."). Those lines come from a pool per
project that the local model rewrites from the project's state file now and then, so they vary
and cost no Claude tokens. Until a pool exists the built-in set below is used.
"""
import json
import re
import threading
import time
import urllib.request
from pathlib import Path

BUILTIN = {
    'ack': ["Got it.", "On it.", "Heard you.", "Okay, sending.", "Right, give me a sec.", "Noted.",
            "Sure thing.", "Okay.", "Copy that.", "Alright, passing it on."],
    'undo': ["Changed your mind? I'll wait.", "Pulled back. Fix it up.", "No worries, it's yours again.",
             "Holding. Take your time.", "Okay, not sent.", "Back in the box. Edit away."],
}
MAX_AGE = 6 * 3600          # rewrite at least this often
MAX_LEN = 48                # a line longer than this is not quick
_busy = threading.Lock()


def _clean(lines) -> list:
    out = []
    for x in lines if isinstance(lines, list) else []:
        s = re.sub(r'\s+', ' ', str(x)).strip().strip('"').strip()
        s = s.replace('—', ',').replace(';', ',')       # rulebook 16
        if 2 <= len(s) <= MAX_LEN and s not in out:
            out.append(s)
    return out


def pool_path(state_dir: Path, project: str) -> Path:
    safe = re.sub(r'[^A-Za-z0-9_.-]', '_', project or 'default')[:60]
    return state_dir / 'acks' / (safe + '.json')


def load(state_dir: Path, project: str) -> dict:
    p = pool_path(state_dir, project)
    try:
        j = json.loads(p.read_text())
        ack, undo = _clean(j.get('ack')), _clean(j.get('undo'))
        if len(ack) >= 5 and len(undo) >= 3:
            mix = lambda a, b: a + [x for x in b if x.lower() not in {y.lower() for y in a}]
            return {'ack': mix(ack, BUILTIN['ack']), 'undo': mix(undo, BUILTIN['undo']), 'made': j.get('made', 0), 'src': 'pool'}
    except (OSError, ValueError, AttributeError):
        pass
    return dict(BUILTIN, made=0, src='builtin')


def stale(state_dir: Path, project: str, project_dir: str) -> bool:
    p = pool_path(state_dir, project)
    if not p.is_file():
        return True
    age = time.time() - p.stat().st_mtime
    st = Path(project_dir or '.') / 'context' / 'state.md'
    newer = st.is_file() and st.stat().st_mtime > p.stat().st_mtime + 60
    return age > MAX_AGE or (newer and age > 600)


PROMPT = """You write the tiny lines a voice app shows the instant someone sends a message, before the real answer comes.
Project: {name}. What it is about right now:
{state}

Return JSON only: {{"ack": [20 lines], "undo": [12 lines]}}.
"ack": you heard their message and are passing it on. 2 to 7 words, plain spoken English a person would say. Like "Got it.", "On it, one sec.", "Sure, sending that over.", "Heard you, working on it." A few may nod at the project's current work. Nothing vague or poetic like "feeling the flow".
"undo": the person pulled the message back to edit it, and you tell them that's fine. 3 to 8 words, said to them. Like "Changed your mind? I'll wait.", "No problem, edit away.", "Okay, holding for you."
Every line ends with . ! or ? Use commas where a person would pause. Write all 20 and all 12, each different, and do not reuse the examples.
No emoji, no dashes, no semicolons, no questions in ack lines."""


def generate(state_dir: Path, project: str, project_dir: str, url: str, model: str) -> bool:
    """Rewrite one project's pool with the local model. Blocking; call it from a thread."""
    if not _busy.acquire(blocking=False):
        return False
    try:
        st = Path(project_dir or '.') / 'context' / 'state.md'
        try:
            state = re.sub(r'\s+', ' ', st.read_text()[:1500]) if st.is_file() else ''
        except OSError:
            state = ''
        body = {'model': model, 'stream': False, 'format': 'json',
                'messages': [{'role': 'user', 'content': PROMPT.format(name=project or 'this one', state=state or '(no notes)')}],
                'options': {'num_thread': 4, 'num_ctx': 2048, 'num_predict': 700, 'temperature': 0.9}}
        if model.startswith('qwen3'):
            body['think'] = False
        req = urllib.request.Request(url.rstrip('/') + '/api/chat', json.dumps(body).encode(),
                                     {'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=120) as r:
            out = json.loads(r.read()).get('message', {}).get('content', '')
        j = json.loads(re.sub(r'<think>.*?</think>', '', out, flags=re.S))
        ack, undo = _clean(j.get('ack')), _clean(j.get('undo'))
        undo = [u + ('' if u[-1:] in '.!?' else '.') for u in undo]
        ack = [a.rstrip('?') + ('' if a[-1:] in '.!?' else '.') for a in ack if not a.endswith('?')] or ack
        if len(ack) < 5 or len(undo) < 3:
            return False
        p = pool_path(state_dir, project)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix('.tmp')
        tmp.write_text(json.dumps({'ack': ack, 'undo': undo, 'made': int(time.time()), 'model': model}, indent=1))
        tmp.replace(p)
        return True
    except (OSError, ValueError, AttributeError, TypeError):
        return False
    finally:
        _busy.release()


def refresh_soon(state_dir: Path, project: str, project_dir: str, url: str, model: str) -> None:
    """Start a rewrite in the background when the pool is missing or stale."""
    if stale(state_dir, project, project_dir) and not _busy.locked():
        threading.Thread(target=generate, args=(state_dir, project, project_dir, url, model), daemon=True).start()


if __name__ == '__main__':      # python3 acks.py <project> <project_dir> [model]: rewrite one pool now
    import sys
    import paths
    sd = paths.STATE
    ok = generate(sd, sys.argv[1], sys.argv[2], paths.local_url(), sys.argv[3] if len(sys.argv) > 3 else 'llama3.2:3b')
    print(json.dumps(load(sd, sys.argv[1]), indent=1) if ok else 'failed')
