"""sttstream — transcribe while the button is held, so letting go only has to finish the tail.

The phone sends only the NEW audio every ~0.4 s (POST /api/stream?id=…&rate=…, raw 16-bit
mono PCM). Each pass reads the audio from the last commit point, and any segment that ended
more than COMMIT_LAG seconds before the end of what has arrived is committed: its text is
fixed and its audio is never read again. So a pass costs the same at second 40 as at second 4
(the old preview re-read the whole recording every time, and fell further behind the longer
you spoke), and on release only the uncommitted tail — usually under three seconds — needs
the careful beam-5 pass.

The turn then names the stream (X-Voice-Stream) and uses its text instead of re-transcribing
the whole WAV — unless the stream is missing or covers too little of the audio, in which case
comms.py falls back to the full pass. A stream is a convenience; it is never the only path.
"""
import threading
import time

import numpy as np

RATE = 16000
COMMIT_LAG = 1.2        # s: a segment ending this far before the live edge is final
MIN_PASS = 0.4          # s: less new audio than this is not worth a pass
IDLE_DROP = 180         # s: a stream nobody finished is forgotten

STREAMS = {}
_STREAMS_LOCK = threading.Lock()


class Stream:
    def __init__(self):
        self.pcm = bytearray()          # 16 kHz s16le, everything received
        self.commit = 0                 # byte offset: audio before this is transcribed for good
        self.text = ''                  # committed text
        self.tent = ''                  # tentative text for audio after `commit`
        self.final = None               # set by finish(): the whole utterance
        self.lock = threading.Lock()
        self.seen = time.monotonic()

    def shown(self) -> str:
        return ' '.join(t for t in (self.text, self.tent) if t).strip()


def _resample(x: np.ndarray, rate: int) -> np.ndarray:
    if rate == RATE or len(x) == 0:
        return x
    n = int(len(x) * RATE / rate)
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


def _get(sid: str, create: bool = True):
    with _STREAMS_LOCK:
        now = time.monotonic()
        for k in [k for k, s in STREAMS.items() if now - s.seen > IDLE_DROP]:
            del STREAMS[k]
        st = STREAMS.get(sid)
        if st is None and create:
            st = STREAMS[sid] = Stream()
        return st


def _pass(st: Stream, model, prompt: str, final: bool, lang='en'):
    """One transcription pass over st.pcm[st.commit:]; commits what is settled."""
    win = np.frombuffer(bytes(st.pcm[st.commit:]), dtype=np.int16).astype(np.float32) / 32768.0
    win_s = len(win) / RATE
    if win_s < (0.25 if final else MIN_PASS):
        if final:
            st.text, st.tent = st.shown(), ''
        return
    ctx = (prompt + ' ' + st.text[-200:]).strip()     # the words so far steer the next ones
    # Live passes: greedy, ONE temperature (the fallback ladder re-decodes up to five times —
    # one pass took 6.2 s that way) and no repeated trigrams (greedy decoding can loop on a
    # phrase). Word timestamps, because one sentence is often one segment and nothing would
    # ever commit at segment level.
    kw = dict(beam_size=5) if final else dict(beam_size=1, temperature=0.0,
                                              no_repeat_ngram_size=3, word_timestamps=True)
    segs, _info = model.transcribe(win, language=lang, initial_prompt=ctx, vad_filter=True,
                                   condition_on_previous_text=False, **kw)
    segs = list(segs)
    if final:
        st.text = ' '.join(t for t in [st.text] + [s.text.strip() for s in segs] if t).strip()
        st.tent = ''
        st.commit = len(st.pcm)
        return
    words = [w for s in segs for w in (s.words or [])]
    done, rest, cut = [], [], 0.0
    for w in words:
        if not rest and w.end < win_s - COMMIT_LAG:
            done.append(w.word); cut = w.end
        elif w.probability >= 0.5 and w.start < win_s - 0.2:
            rest.append(w.word)      # the live tail: drop guesses — a word cut off mid-sound
                                     # comes back as noise ("Thank you.") at low probability
    if done:
        st.text = (st.text + ''.join(done)).strip() if st.text else ''.join(done).strip()
        st.commit += int(cut * RATE) * 2
    st.tent = ''.join(rest).strip()


def feed(sid: str, chunk: bytes, rate: int, model, prompt: str, final: bool = False, lang='en') -> str:
    """Append audio and, if no pass is running for this stream, run one. Returns the text so
    far (committed + tentative). final=True waits for a running pass, then finishes."""
    st = _get(sid)
    st.seen = time.monotonic()
    if chunk:
        x = np.frombuffer(chunk[:len(chunk) - len(chunk) % 2], dtype=np.int16)
        if rate != RATE:
            x = (_resample(x.astype(np.float32), rate)).clip(-32768, 32767).astype(np.int16)
        st.pcm.extend(x.tobytes())      # appending never moves the offsets a running pass uses
    if final:
        with st.lock:
            _pass(st, model, prompt, True, lang)
            st.final = st.text
            return st.final
    if not st.lock.acquire(blocking=False):
        return st.shown()                       # a pass is running: it will see this audio next
    try:
        _pass(st, model, prompt, False, lang)
    finally:
        st.lock.release()
    return st.shown()


def take(sid: str, wav_seconds: float):
    """The finished text for a turn, or None to fall back to a full pass: no stream, never
    finished, or it heard less than 80 % of the audio the turn carries."""
    st = _get(sid, create=False)
    end = time.monotonic() + 4.0      # the phone sends the tail and the turn at once: wait for it
    while st is not None and st.final is None and time.monotonic() < end:
        time.sleep(0.05)
    if st is None or st.final is None:
        return None
    with _STREAMS_LOCK:
        STREAMS.pop(sid, None)
    heard = len(st.pcm) / 2 / RATE
    if wav_seconds and heard < 0.8 * wav_seconds:
        return None
    return st.final
