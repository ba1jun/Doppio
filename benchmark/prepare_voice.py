"""Prepare and verify a single ASR test signal using the configured speech APIs."""

import asyncio
import re
import unicodedata
from pathlib import Path
from tempfile import TemporaryDirectory

from doppio.batch import transcribe
from doppio.config import load
from doppio.models import Models
from doppio.speech import synthesize

from .audio import RATE, VOICE_DIR, encode_wav, resample

SENTENCE = "The small blue cup is on the table."


def words(text):
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("colour", "color")
    return re.findall(
        r"[\u3400-\u9fff]|[^\W_\u3400-\u9fff]+", normalized.replace("3", "three").replace("2", "two")
    )


async def prepare():
    """Verify one microphone-free probe against both configured speech roles."""
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    async with Models(load()) as models:
        cfg = models.config.tts
        if cfg.wire != "batch" or models.config.asr.wire != "batch":
            raise ValueError("The speech fixture requires batch ASR and TTS")
        with TemporaryDirectory(dir=VOICE_DIR) as workspace:
            raw = b"".join([part async for part in synthesize(models.pool["tts"], cfg, SENTENCE)])
            if not 0 < len(raw) < 30 * RATE * 2:
                raise RuntimeError("Invalid fixture audio length")
            data = await asyncio.to_thread(resample, raw, RATE, 16000)
            transcript = await transcribe(models.pool["asr"], models.config.asr, data)
            if words(transcript) != words(SENTENCE):
                raise RuntimeError("Speech loopback mismatch. No files replaced.")
            path = Path(workspace) / "utterance.wav"
            await asyncio.to_thread(path.write_bytes, encode_wav(raw))
            await asyncio.to_thread(path.replace, VOICE_DIR / path.name)
            print(f"Verified {len(raw) / (2 * RATE):.2f} seconds of generated speech")


if __name__ == "__main__":
    asyncio.run(prepare())
