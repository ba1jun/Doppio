"""One typed session on generated browser views. No real website, keyboard or microphone."""

import argparse
import asyncio
import io
import json

from PIL import Image, ImageDraw

from .manual_moves import puzzle
from .navigation_steps import CASES, check
from .session import Controller

TURNS = (
    ("Left", ["left"]),
    ("向下", ["down"]),
    (
        "Left, down, left, up, left, down, right, up, left, down, right.",
        ["left", "down", "left", "up", "left", "down", "right", "up", "left", "down", "right"],
    ),
)


async def _board(client: Controller) -> None:
    # A counter demonstrates receipt of fresh pixels, not a game score or tile movement.
    with Image.open(io.BytesIO(puzzle())) as image:
        ImageDraw.Draw(image).text((8, 8), str(client.seq + 1), fill="#516781", font_size=14)
        buf = io.BytesIO()
        image.save(buf, "JPEG", quality=90)
    await client.frame(buf.getvalue())
    await client.send("controls", items=[], service="other", seq=client.seq, window=client.channel)


async def _next(client: Controller) -> dict:
    return await client.wait("action", "question", "reply", "idle", limit_s=20)


async def _moves(client: Controller, text: str, expected: list[str], row: dict) -> bool:
    start = client.elapsed()
    await client.send("say", text=text)
    event = await _next(client)
    action = event.get("action", {})
    if action.get("op") == "play":
        if (
            event.get("routine") is not True
            or action.get("autonomous") is not False
            or action.get("directions") != expected
            or action.keys() - {"op", "autonomous", "directions", "interval_ms"}
        ):
            return False
        row["binding_ms"] = round(client.elapsed() - start)
        await client.receipt(event, "Simulated binding. No input.")
        await _board(client)
        event = await _next(client)
    for direction in expected:
        if event.get("action") != {"op": "move", "direction": direction}:
            return False
        row["move_ms"].append(round(client.elapsed() - start))
        await client.receipt(event, "Simulated input only.")
        await _board(client)
        event = await _next(client)
    return event["event"] == "idle"


async def trial(source=False):
    report = {
        "host_actions": 0,
        "passed": False,
        "replies": 0,
        "questions": 0,
        "actions": 0,
        "errors": 0,
        "expected_moves": sum(len(moves) for _, moves in TURNS),
        "moves": 0,
        "completed_turns": 0,
        "navigation_ms": [],
        "rows": [],
    }

    def count(event):
        key = {"reply": "replies", "question": "questions", "action": "actions"}.get(event["event"])
        if key:
            report[key] += 1

    async with Controller(source=source, observer=count) as client:
        nav = {"steps": [], "passed": False}
        start = client.elapsed()
        try:
            event = await check(client, CASES[0], nav, desktop=True)
            if not event or not nav["passed"] or report["replies"] or report["questions"]:
                return report
            await client.receipt(event, "Simulated board opened.")
            await _board(client)
            if (await _next(client))["event"] != "idle" or report["actions"] != 3:
                return report
            report["navigation_idle_ms"] = round(client.elapsed() - start)
            report["completed_turns"] += 1
            for text, directions in TURNS:
                row = {"expected": len(directions), "move_ms": []}
                report["rows"].append(row)
                index = len(client.samples)
                started = client.elapsed()
                try:
                    if not await _moves(client, text, directions, row):
                        return report
                    row["idle_ms"] = round(client.elapsed() - started)
                    report["completed_turns"] += 1
                finally:
                    report["moves"] += len(row["move_ms"])
                    row["reasoning_calls"] = sum(k == "reasoning_ms" for k, _ in client.samples[index:])
            bindings = sum("binding_ms" in row for row in report["rows"])
            report["passed"] = (
                report["moves"] == report["expected_moves"]
                and report["actions"] == 3 + bindings + report["moves"]
                and report["replies"] == report["questions"] == 0
            )
        except (RuntimeError, TimeoutError):
            report["errors"] += 1
        finally:
            report["navigation_ms"] = [step["ms"] for step in nav["steps"]]
            report["reasoning_calls"] = sum(name == "reasoning_ms" for name, _ in client.samples)
            client.epoch += 1
            await client.send("control", mode="stop")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true")
    report = asyncio.run(trial(**vars(parser.parse_args())))
    print(json.dumps(report))
    raise SystemExit(int(not report["passed"]))
