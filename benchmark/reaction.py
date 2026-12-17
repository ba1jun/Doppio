"""Closed-loop pixel-to-point reaction benchmark against the live controller.

No target metadata crosses the process boundary. This isolated surface measures the controller,
not physical OS event latency. The first warm-up hit only starts the 60-second timer.
"""

import argparse
import asyncio
import io
import json
import math
import random
import secrets
import statistics
import time
from pathlib import Path

from PIL import Image, ImageDraw

from .session import Controller


class Field:
    def __init__(self, width=960, height=540):
        self.w, self.h = width, height
        self.seed = secrets.randbits(32)
        self.rng = random.Random(self.seed)
        self.center = (0, 0)
        self.radius = 23
        self.hits = []
        self.misses = 0
        self.start = None
        self.pick()

    def pick(self):
        while True:
            candidate = (self.rng.randrange(40, self.w - 40), self.rng.randrange(40, self.h - 40))
            if math.dist(candidate, self.center) >= 70:
                self.center = candidate
                break
        image = Image.new("RGB", (self.w, self.h), "#fcfaf5")
        x, y = self.center
        r = self.radius
        ImageDraw.Draw(image).ellipse((x - r, y - r, x + r, y + r), fill="#ef3025")
        self.shown = time.monotonic()
        stream = io.BytesIO()
        image.save(stream, format="JPEG", quality=74)
        self.jpeg = stream.getvalue()

    def point(self, x, y):
        now = time.monotonic()
        if math.dist((x * (self.w - 1), y * (self.h - 1)), self.center) > self.radius:
            self.misses += 1
            return False
        if self.start is None:
            self.start = now
        else:
            self.hits.append(round((now - self.shown) * 1000, 2))
        self.pick()
        return True

    def report(self, duration, reason):
        n = len(self.hits)
        ordered = sorted(self.hits)
        return {
            "seed": self.seed,
            "duration_s": duration,
            "hits": n,
            "misses": self.misses,
            "accuracy": n / max(1, n + self.misses),
            "valid": not reason and duration == 60,
            "failure": reason,
            "mean_ms": statistics.fmean(ordered) if n else None,
            "reactions_ms": self.hits,
            **{f"p{i}_ms": ordered[math.ceil(n * i / 100) - 1] if n else None for i in (50, 95, 99)},
        }


async def frames(client, field):
    while True:
        if client.frame_received == client.seq:
            await client.frame(field.jpeg)
        await asyncio.sleep(0.05)


async def run(client, duration):
    field = Field()
    problem = None
    await client.start(control=True)
    await client.frame(field.jpeg)
    feed = asyncio.create_task(frames(client, field))
    try:
        await client.send(
            "say",
            text="Track and click the center of each isolated red disk on this blank playfield for 65 seconds using repeated clicks.",
        )
        lease = await client.wait("action")
        if lease["action"]["op"] != "track" or lease["action"]["seconds"] < duration:
            raise RuntimeError("Expected a bounded target-tracking proposal")
        await client.receipt(lease, "Only this isolated pixel surface is active")
        while True:
            left = duration - (time.monotonic() - field.start) if field.start else 6
            if left <= 0:
                break
            try:
                msg = await client.wait("action", "idle", limit_s=min(6, left))
            except TimeoutError:
                if left <= 6 and field.start:
                    break
                raise
            if msg["event"] != "action" or msg["action"]["op"] != "hit":
                raise RuntimeError("Tracking ended early")
            action = msg["action"]
            if field.start and time.monotonic() - field.start >= duration:
                break
            field.point(action["x"], action["y"])
            await client.receipt(msg, "input delivered")
    except (RuntimeError, TimeoutError) as exc:
        problem = str(exc) or "Timeout"
    finally:
        feed.cancel()
        await asyncio.gather(feed, return_exceptions=True)
        client.epoch += 1
        await client.send("control", mode="stop")
        await client.wait("invalidate")
    return field.report(duration, problem)


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--runs", type=int, default=1, choices=range(1, 6))
    p.add_argument("--seconds", type=int, choices=range(1, 61), default=60)
    p.add_argument("--source", action="store_true")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    args.out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    bad = 0
    with args.out.open("x") as stream:
        async with Controller(source=args.source) as client:
            for _ in range(args.runs):
                result = await run(client, args.seconds)
                stream.write(json.dumps(result) + "\n")
                stream.flush()
                print(json.dumps({k: v for k, v in result.items() if k != "reactions_ms"}), flush=True)
                bad += int(bool(result["failure"]))
    return int(bool(bad))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
