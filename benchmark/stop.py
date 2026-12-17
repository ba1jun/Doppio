"""Bilingual generated barge-in through the packaged service. Does not open audio devices."""

import asyncio
import base64
import json
import time

from doppio.config import load
from doppio.models import Models
from doppio.speech import synthesize

from .audio import RATE, resample
from .session import Controller

OPENING = "In speech alone, explain how a rainbow forms in four connected sentences of about 65 words total. Do not use an overlay."


async def trial(samples):
    first = None
    queued_until = 0
    late = 0
    invalidated = None
    speaking = asyncio.Event()

    def observe(event):
        nonlocal first, queued_until, late, invalidated
        if event["event"] == "pcm":
            if first is None:
                first = event["turn"]
                speaking.set()
            if event["turn"] == first:
                if invalidated is not None:
                    late += 1
                queued_until = max(time.monotonic(), queued_until) + len(
                    base64.b64decode(event["pcm"])
                ) / (2 * RATE)
        if event["event"] == "invalidate" and first is not None and invalidated is None:
            invalidated = time.monotonic()

    async with Controller(observer=observe) as client:
        await client.start(mic=True, control=False, voice=True)
        await client.send("say", text=OPENING)
        await client.wait("reply", limit_s=40)
        await asyncio.wait_for(speaking.wait(), 35)
        await asyncio.sleep(0.8)
        if queued_until <= time.monotonic() or invalidated:
            return {"passed": False, "reason": "no_overlap"}
        began = time.monotonic()
        onset = committed = paused = False
        for offset in range(0, len(samples) + 32000 * 9, 640):
            packet = samples[offset : offset + 640].ljust(640, b"\0")
            await client.send("audio", pcm=base64.b64encode(packet).decode())
            await asyncio.sleep(max(0, began + (offset + 640) / 32000 - time.monotonic()))
            while not client.inbox.empty():
                msg = client.inbox.get_nowait()
                event = msg["event"]
                if event in {"error", "mic_error", "fatal", "action", "closed"}:
                    return {"passed": False, "reason": event}
                if event == "status" and msg["message"] == "Listening…":
                    onset = True
                if onset and event == "status" and msg["message"] == "Thinking…":
                    committed = True
                if event == "pause":
                    paused = msg.get("message") == "Stopped"
            if paused:
                break
        await asyncio.sleep(0.3)
        elapsed = round((invalidated - began) * 1000, 1) if invalidated else None
        return {
            "passed": bool(
                invalidated
                and began <= invalidated < queued_until
                and onset
                and committed
                and paused
                and not late
            ),
            "input_start_to_invalidate_ms": elapsed,
            "onset": onset,
            "committed": committed,
            "stop_intent": paused,
            "stale_pcm": late,
        }


async def main():
    report = {"physical_devices": False, "generated": {}}
    async with Models(load()) as models:
        for language, text in [("English", "Please stop."), ("Chinese", "请停一下。")]:
            cfg = models.config.tts.model_copy(update={"language": language})
            audio = b"".join([b async for b in synthesize(models.pool["tts"], cfg, text)])
            samples = await asyncio.to_thread(resample, audio, RATE, 16000)
            report["generated"][language] = await trial(samples)
    print(json.dumps(report, indent=2))
    return int(not all(x["passed"] for x in report["generated"].values()))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
