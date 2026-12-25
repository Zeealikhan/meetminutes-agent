#!/usr/bin/env python3
"""
Speech-to-text — faster-whisper (OpenAI Whisper ka tez version).

Google captions se behtar: Hindi, Urdu aur English teeno ko
sahi likhta hai. Hindi/Urdu script aaye to romanize karke
Roman (Hinglish) me badal deta hai.

Model: large-v3-turbo (default) — achi quality, kam RAM.
Chhote server par 'medium' ya 'small' use karo (.env WHISPER_MODEL).
"""
import os

from dotenv import load_dotenv

load_dotenv()
_model = None


def _get_model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        name = os.environ.get("WHISPER_MODEL", "large-v3-turbo")
        device = os.environ.get("WHISPER_DEVICE", "cpu")
        compute = "int8" if device == "cpu" else "float16"
        _model = WhisperModel(name, device=device, compute_type=compute)
    return _model


def transcribe_audio(path: str) -> str:
    """Audio file -> Roman transcript text (timestamps ke saath)."""
    try:
        from romanize import romanize
    except ImportError:
        from agent.romanize import romanize
    segments, info = _get_model().transcribe(
        path, beam_size=5, vad_filter=True,
        # Hindi/Urdu/English mix ke liye language auto-detect rakho
    )
    lines = []
    for seg in segments:
        text = romanize(seg.text.strip())
        if text:
            mm, ss = divmod(int(seg.start), 60)
            lines.append(f"[{mm:02d}:{ss:02d}] {text}")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    print(transcribe_audio(sys.argv[1]))
