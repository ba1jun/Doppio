"""Live API trial: redirect a pending edit before release. No native writer or input events."""

import argparse
import asyncio
import base64
import io
import json
import time

from PIL import Image, ImageDraw

from doppio.config import load
from doppio.models import Models
from doppio.speech import synthesize

from .audio import RATE, resample
from .prepare_voice import words
from .session import Controller

REQUESTS = ("Type the word green into the focused text field.", "Actually, type orange instead.")


def focused_field() -> bytes:
    img = Image.new("RGB", (960, 540), "#e9ebef")
    draw = ImageDraw.Draw(img)
    draw.text((118, 130), "Project name", fill="#222537", font_size=23)
    draw.rounded_rectangle((118, 178, 840, 241), 9, fill="white", outline="#2685d2", width=3)
    draw.line((139, 193, 139, 224), fill="#141f24", width=2)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=92)
    return out.getvalue()


async def prompts():
    async with Models(load()) as models:
        cfg = models.config.tts.model_copy(update={"language": "English"})
        for text in REQUESTS:
            pcm = b"".join([p async for p in synthesize(models.pool["tts"], cfg, text)])
            yield await asyncio.to_thread(resample, pcm, RATE, 16000)


def validate_edits(seen, turns, planning):
    expected = ["orange"] if planning else ["green", "orange"]
    released = turns[-len(expected) :]
    if len(seen) != len(expected) or [turn for turn, _ in seen] != released:
        return False
    return all(
        act["op"] == "type" and act.get("text", "").casefold() == target
        for (_, act), target in zip(seen, expected, strict=True)
    )


async def trial(planning=False):
    speech = [line async for line in prompts()]
    canvas = focused_field()
    seen = []
    commits = []
    barriers = []

    def observe(msg):
        if msg["event"] == "action":
            seen.append((msg["turn"], msg["action"]))
        elif msg["event"] == "utterance":
            commits.append((msg["turn"], words(msg["text"])))
        elif msg["event"] == "invalidate":
            barriers.append((msg["turn"], time.monotonic()))

    async with Controller(observer=observe) as client:
        await client.start(mic=True, control=True, voice=False)
        raw = bytearray()
        blocks = 0

        async def send_sensors():
            nonlocal blocks
            start = time.monotonic()
            while True:
                if blocks % 3 == 0 and client.seq == client.frame_received:
                    await client.frame(canvas)
                chunk = bytes(raw[:640]).ljust(640, bytes(1))
                del raw[:640]
                await client.send("audio", pcm=base64.b64encode(chunk).decode())
                blocks += 1
                await asyncio.sleep(max(0, start + 0.02 * blocks - time.monotonic()))

        feeds = asyncio.create_task(send_sensors())
        try:
            await asyncio.sleep(0.4)
            raw.extend(speech[0])
            stage = "utterance" if planning else "action"
            first = await client.wait(stage, "idle")
            if first["event"] != stage:
                raise RuntimeError("missing initial turn")
            await asyncio.sleep(0.2)
            start, frames, n = time.monotonic(), client.frame_received, blocks
            raw.extend(speech[1])
            second = await client.wait("action", "idle")
            end = time.monotonic()
            if second["event"] != "action":
                raise RuntimeError("missing revised proposal")
            # Never send an approval receipt or relay a proposal to the host.
            await asyncio.sleep(1.2)
            cuts = [t for turn, t in barriers if first["turn"] < turn < second["turn"]]
            turns = [first["turn"], second["turn"]]
            exact = sum(
                transcript == words(prompt)
                for (_, transcript), prompt in zip(commits, REQUESTS, strict=False)
            )
            return dict(
                passed=bool(
                    validate_edits(seen, turns, planning)
                    and turns == [t for t, _ in commits]
                    and exact == 2
                    and cuts
                    and start <= cuts[0] <= end
                    and (planning or first["id"] != second["id"])
                    and frames < client.frame_received
                    and blocks > n + 15
                ),
                proposed_edits=len(seen),
                stage="planning" if planning else "pending_review",
                committed_utterances=len(commits),
                exact_transcripts=exact,
                initial_matches=None if planning else seen[0][1].get("text", "").casefold() == "green",
                replacement_matches=seen[-1][1].get("text", "").casefold() == "orange",
                physical_devices=False,
                desktop_writes=0,
                new_audio_blocks=blocks - n,
                new_frame_acks=client.frame_received - frames,
                start_to_invalidate_ms=round(1000 * (cuts[0] - start), 1) if cuts else None,
                start_to_replacement_ms=round(1000 * (end - start), 1),
            )
        except (TimeoutError, RuntimeError) as exc:
            return dict(
                passed=False,
                reason=type(exc).__name__,
                committed_utterances=len(commits),
                proposed_edits=len(seen),
                desktop_writes=0,
            )
        finally:
            feeds.cancel()
            (result,) = await asyncio.gather(feeds, return_exceptions=True)
            if not isinstance(result, asyncio.CancelledError):
                raise RuntimeError("Failed to deliver the sensor stream")
            await client.send("cancel")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--during-planning", action="store_true")
    args = parser.parse_args()
    try:
        result = asyncio.run(trial(args.during_planning))
    except (TimeoutError, RuntimeError) as exc:
        result = dict(passed=False, reason=type(exc).__name__, desktop_writes=0)
    print(json.dumps(result, indent=2))
    raise SystemExit(int(not result["passed"]))
