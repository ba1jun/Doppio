"""Test media only. Convert an utterance as one continuous signal before starting its clock."""

import io
import subprocess
import wave
from pathlib import Path

RATE = 24000
VOICE_DIR = Path("var/turns/speech")


def resample(pcm: bytes, rate: int, to: int) -> bytes:
    """Use a band-limited resampler. Do not reset the filter every 20 milliseconds."""
    if rate <= 0 or to <= 0 or len(pcm) % 2:
        raise ValueError("Expected aligned mono PCM16 with a positive sample rate")
    if not pcm or rate == to:
        return pcm
    return subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "s16le",
            "-ar",
            str(rate),
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-af",
            f"aresample={to}:filter_size=64:cutoff=0.95:dither_method=none",
            "-f",
            "s16le",
            "pipe:1",
        ],
        input=pcm,
        capture_output=True,
        check=True,
        timeout=12,
    ).stdout


def fixture(name: str, rate=RATE) -> bytes:
    """Use the explicitly prepared ASR test signal."""
    path = VOICE_DIR / (name + ".wav")
    if not path.is_file():
        raise RuntimeError("Run make speech-fixture before the ASR-only check")
    with wave.open(str(path), "rb") as f:
        if (
            f.getnchannels() != 1
            or f.getsampwidth() != 2
            or not 0 < f.getnframes() < 30 * f.getframerate()
        ):
            raise ValueError("Expected a short mono PCM16 fixture")
        return resample(f.readframes(f.getnframes()), f.getframerate(), rate)


def encode_wav(raw: bytes, rate=RATE) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as f:
        f.setparams((1, 2, rate, 0, "NONE", "NONE"))
        f.writeframes(raw)
    return output.getvalue()
