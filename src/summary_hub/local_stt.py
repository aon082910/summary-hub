"""Local speech to text (faster-whisper), used only when every cloud STT model fails.

Optional: install with `pip install summary-hub[local]`. The model (about 500 MB) downloads once
into the Hugging Face cache (HF_HOME).
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

MODEL_NAME = os.environ.get("SUMMARY_HUB_WHISPER_MODEL", "small")
MODEL_LABEL = f"local:faster-whisper-{MODEL_NAME}-int8"
_model = None
_lock = threading.Lock()


def available() -> bool:
    if os.environ.get("SUMMARY_HUB_LOCAL_STT", "1") == "0":
        return False
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def _get():
    global _model
    with _lock:
        if _model is None:
            from faster_whisper import WhisperModel
            _model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8",
                                  cpu_threads=max(1, (os.cpu_count() or 2) // 2))
    return _model


def _read_wav(wav: Path):
    """Our chunks are 16 kHz mono 16-bit WAV (media.audio_chunks), so no PyAV decode is needed.

    (PyAV versions differ in their open() arguments; reading the WAV directly avoids that.)
    """
    import wave

    import numpy as np
    with wave.open(str(wav), "rb") as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"{wav.name}: expected 16 kHz mono 16-bit WAV")
        data = w.readframes(w.getnframes())
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(wav: Path, language: str | None = "en") -> str:
    model = _get()
    audio = _read_wav(wav)
    with _lock:  # one transcription at a time: it uses many CPU cores
        segments, _ = model.transcribe(audio, language=language, vad_filter=True, beam_size=1)
        return " ".join(seg.text.strip() for seg in segments).strip()
