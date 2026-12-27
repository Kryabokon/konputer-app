"""smartturn — end-of-turn detection with the open Smart Turn v3 model.

Smart Turn (pipecat-ai, BSD-2-Clause) is a "semantic VAD": a Whisper-tiny
encoder with a small linear head that listens to the raw waveform -- not the
transcript -- and returns the probability that the speaker has finished their
turn. Intonation and phrasing carry the signal, so "I was going to ..." trailing
off scores low even with silence after it.

Source:
  model  https://huggingface.co/pipecat-ai/smart-turn-v3
         file smart-turn-v3.2-cpu.onnx (int8 quantised, ~8.7 MB)
  code   https://github.com/pipecat-ai/smart-turn  (inference.py, audio_utils.py)

Preprocessing, matched to the upstream inference.py:
  1. keep the LAST 8 s of 16 kHz mono float32 audio; shorter clips are
     zero-padded at the START (audio_utils.truncate_audio_to_last_n_seconds);
  2. zero-mean / unit-variance normalise the whole 8 s buffer
     (WhisperFeatureExtractor do_normalize=True; the buffer is already full
     length, so the attention mask covers every sample, padding included);
  3. Whisper log-mel: 80 bins, n_fft 400, hop 160, periodic Hann, Slaney mel,
     log10 clamp 1e-10, floor at max-8, (x+4)/4, last STFT frame dropped
     -> (1, 80, 800) float32, input name "input_features".
  Step 3 uses faster_whisper.feature_extractor.FeatureExtractor called with
  padding=0, which computes exactly the transformers WhisperFeatureExtractor
  pipeline in numpy (its default padding=160 would add a frame).

Runtime deps: stdlib, numpy, onnxruntime, faster_whisper (feature extractor only).
The model is downloaded lazily on first use, never at import.

    predict(audio) -> float     probability the turn is complete
    is_done(audio, threshold=0.5) -> bool
    python smartturn.py --selftest
"""

from __future__ import annotations

import os
import sys
import threading
import urllib.request
from pathlib import Path

import numpy as np

import paths

MODEL_DIR = paths.MODELS / "smart-turn-v3"
MODEL_FILE = "smart-turn-v3.2-cpu.onnx"
MODEL_URL = f"https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/main/{MODEL_FILE}"
MODEL_MIN_BYTES = 4_000_000  # the int8 file is ~8.7 MB; anything tiny is an error page

SAMPLE_RATE = 16000
WINDOW_S = 8
WINDOW_SAMPLES = WINDOW_S * SAMPLE_RATE

_lock = threading.Lock()
_session = None
_extractor = None


def _model_path() -> Path:
    """Return the local model path, downloading it once if missing."""
    path = MODEL_DIR / MODEL_FILE
    if path.exists() and path.stat().st_size >= MODEL_MIN_BYTES:
        return path
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    req = urllib.request.Request(MODEL_URL, headers={"User-Agent": "smartturn/1"})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 16):
            f.write(chunk)
    if tmp.stat().st_size < MODEL_MIN_BYTES:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"smartturn: download of {MODEL_URL} is too small")
    os.replace(tmp, path)
    return path


def _load():
    """Build the ONNX session and feature extractor once (thread-safe)."""
    global _session, _extractor
    if _session is not None:
        return _session, _extractor
    with _lock:
        if _session is None:
            import onnxruntime as ort
            from faster_whisper.feature_extractor import FeatureExtractor

            opts = ort.SessionOptions()
            opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            opts.inter_op_num_threads = 1
            opts.intra_op_num_threads = 4
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            _extractor = FeatureExtractor(feature_size=80, sampling_rate=SAMPLE_RATE,
                                          hop_length=160, chunk_length=WINDOW_S, n_fft=400)
            _session = ort.InferenceSession(str(_model_path()), sess_options=opts,
                                            providers=["CPUExecutionProvider"])
    return _session, _extractor


def _features(audio: np.ndarray, extractor) -> np.ndarray:
    audio = np.asarray(audio, dtype=np.float32).reshape(-1)
    if len(audio) > WINDOW_SAMPLES:
        audio = audio[-WINDOW_SAMPLES:]
    elif len(audio) < WINDOW_SAMPLES:
        audio = np.pad(audio, (WINDOW_SAMPLES - len(audio), 0))
    audio = (audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)
    mel = extractor(audio.astype(np.float32), padding=0)  # (80, 800)
    return mel[np.newaxis].astype(np.float32)


def predict(audio: np.ndarray) -> float:
    """Probability (0..1) that the speaker has finished their turn.

    audio: mono float32 samples at 16 kHz, roughly in [-1, 1]. Only the last
    8 s are used.
    """
    session, extractor = _load()
    out = session.run(None, {"input_features": _features(audio, extractor)})
    return float(np.asarray(out[0]).reshape(-1)[0])


def is_done(audio: np.ndarray, threshold: float = 0.5) -> bool:
    """True when predict(audio) exceeds threshold (upstream uses 0.5)."""
    return predict(audio) > threshold


# --------------------------------------------------------------------- selftest

_CLIPS = Path(os.environ.get("SMARTTURN_CLIPS", "stt-clips"))   # your own recordings: n1.wav to n12.wav, words in p1.txt ...


def _read_wav(path: Path) -> np.ndarray:
    import wave
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1 or w.getframerate() != SAMPLE_RATE:
            raise ValueError(f"{path.name}: need 16 kHz mono int16")
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def _speech_span(audio: np.ndarray) -> tuple[int, int]:
    """First and last sample of speech, by 20 ms frame energy vs the peak."""
    hop = SAMPLE_RATE // 50
    n = len(audio) // hop
    if n == 0:
        return 0, len(audio)
    rms = np.sqrt((audio[: n * hop].reshape(n, hop) ** 2).mean(axis=1))
    voiced = np.nonzero(rms > max(rms.max() * 0.05, 1e-4))[0]
    if len(voiced) == 0:
        return 0, len(audio)
    return int(voiced[0] * hop), int(min(len(audio), (voiced[-1] + 1) * hop))


def _selftest() -> int:
    import time

    rows = []
    try:
        _load()
        for i in range(1, 13):
            wav = _CLIPS / f"n{i}.wav"
            txt = _CLIPS / f"p{i}.txt"
            audio = _read_wav(wav)
            text = txt.read_text().strip() if txt.exists() else ""
            start, end = _speech_span(audio)
            cut = audio[: start + int(0.45 * (end - start))]

            t0 = time.perf_counter()
            p_full = predict(audio)
            t1 = time.perf_counter()
            p_cut = predict(cut)
            t2 = time.perf_counter()
            ms_full, ms_cut = (t1 - t0) * 1000, (t2 - t1) * 1000
            rows.append((p_full, p_cut, ms_full, ms_cut))
            print(f"n{i:<2} full={p_full:.3f} cut45={p_cut:.3f} "
                  f"t_full={ms_full:5.1f}ms t_cut={ms_cut:5.1f}ms "
                  f"len={len(audio) / SAMPLE_RATE:.1f}s  {text[:60]!r}")
    except Exception as e:  # noqa: BLE001 - selftest reports any failure
        print(f"SMARTTURN FAIL: {type(e).__name__}: {e}")
        return 1

    full_ok = sum(1 for r in rows if r[0] > 0.5)
    cut_lower = sum(1 for r in rows if r[1] < r[0])
    mean_ms = float(np.mean([t for r in rows for t in (r[2], r[3])]))
    print(f"full>0.5: {full_ok}/12 (need 9)  cut<full: {cut_lower}/12 (need 8)  "
          f"mean inference: {mean_ms:.1f} ms (need <250)")
    reasons = []
    if full_ok < 9:
        reasons.append(f"only {full_ok}/12 full clips > 0.5")
    if cut_lower < 8:
        reasons.append(f"only {cut_lower}/12 cut clips below their full clip")
    if mean_ms >= 250:
        reasons.append(f"mean inference {mean_ms:.1f} ms >= 250")
    if reasons:
        print("SMARTTURN FAIL: " + "; ".join(reasons))
        return 1
    print("SMARTTURN OK")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(_selftest())
    print(__doc__)
