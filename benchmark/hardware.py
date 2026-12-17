"""Check macOS input and output locally. Microphone samples never leave this process group."""

import argparse
import asyncio
import json
import os
import sys
import tempfile
import wave
from pathlib import Path

from doppio.config import load
from doppio.models import Models
from doppio.runtime import describe
from doppio.speech import synthesize

APP = Path(".build/Doppio.app").resolve()


async def synthesized_prompt():
    async with Models(load()) as models:
        samples = b"".join(
            [
                part
                async for part in synthesize(
                    models.pool["tts"],
                    models.config.tts,
                    "Doppio is testing both audio channels together.",
                )
            ]
        )
    return samples


def resolved(path: str) -> Path:
    return Path(path).expanduser().resolve()


async def diagnostic(*flags: str, samples=b"", limit=95):
    # Launch through the same macOS path as a Finder user. A direct subprocess can
    # otherwise report the launching terminal's TCC grants instead of Doppio's.
    with tempfile.TemporaryDirectory(prefix="doppio-check-") as tmp:
        target = Path(tmp) / "result.json"
        payload = Path(tmp) / "stimulus.raw"
        await asyncio.to_thread(payload.write_bytes, samples[:480000])
        args = ["/usr/bin/open", "-n", "-W", "--stdout", str(target), "--stdin", str(payload)]
        args.append("-g")
        for name in ("DOPPIO_CONFIG", "DOPPIO_ENV"):
            if name in os.environ:
                path = await asyncio.to_thread(resolved, os.environ[name])
                args.extend(["--env", f"{name}={path}"])
        app = await asyncio.create_subprocess_exec(
            *args,
            str(APP),
            "--args",
            *flags,
            "--diagnostic-owner",
            tmp,
        )
        try:
            await asyncio.wait_for(app.communicate(None), limit)
        except (TimeoutError, asyncio.CancelledError):
            # The diagnostic monitors this directory and stops when its owner exits.
            if app.returncode is None:
                app.terminate()
            try:
                await asyncio.wait_for(app.wait(), 3)
            except TimeoutError:
                app.kill()
                await app.wait()
            raise
        if app.returncode or not await asyncio.to_thread(target.is_file):
            raise RuntimeError("No diagnostic response")
        try:
            report = json.loads(await asyncio.to_thread(target.read_bytes))
        except (ValueError, UnicodeDecodeError):
            return {"status": "diagnostic_exited_without_report"}
        if not isinstance(report, dict) or not isinstance(report.get("status"), str):
            return {"status": "invalid_diagnostic_report"}
        return report


def reference_samples(path: Path) -> bytes:
    """Bound the input before the app opens either device."""
    if not path.is_file() or path.stat().st_size > 512_000:
        raise ValueError("Select a local 1–10 second reference clip")
    with wave.open(str(path), "rb") as source:
        frames = source.getnframes()
        if source.getparams()[:3] != (1, 2, 24000) or not 24000 <= frames <= 240000:
            raise ValueError("Use 24 kHz mono PCM16 WAV, 1–10 seconds")
        data = source.readframes(frames)
        if len(data) != frames * 2:
            raise ValueError("Truncated test sample")
        return data


async def check(*, status=False, meter=False, monitor: Path | None = None):
    if sum((status, meter, monitor is not None)) > 1:
        raise ValueError("Select one diagnostic mode")
    if meter:
        return await diagnostic("--audio-check", "--meter", limit=60)
    if status or monitor is not None:
        readiness = await diagnostic("--audio-check", "--status", limit=15)
        if readiness.get("status_only") is not True:
            return {"status": "rebuild_required"}
        if status or readiness["status"] not in {"passed", "microphone_not_determined"}:
            return readiness
        if monitor is not None:
            if readiness.get("monitor_supported") is not True:
                return {"status": "rebuild_required"}
            pcm = await asyncio.to_thread(reference_samples, monitor)
            return await diagnostic("--audio-check", "--monitor", samples=pcm, limit=75)
    return await diagnostic("--audio-check", samples=await synthesized_prompt())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--monitor",
        metavar="WAV",
        type=Path,
        help="Play a short local PCM16 WAV once with the mic open and measure the output mixer",
    )
    group.add_argument(
        "--meter",
        action="store_true",
        help="Measure five seconds of input locally, without saving or transmitting audio",
    )
    group.add_argument(
        "--status",
        action="store_true",
        help="Check macOS permission and input availability without opening the mic or models",
    )
    args = parser.parse_args()
    try:
        result = asyncio.run(check(**vars(args)))
    except Exception as exc:
        print(describe(exc), file=sys.stderr)
        raise SystemExit(2) from None
    print(json.dumps(result, indent=2))
    raise SystemExit(int(result["status"] != "passed"))
