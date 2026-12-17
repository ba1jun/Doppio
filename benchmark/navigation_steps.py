"""Live typed compound requests on generated browser views. No real account or host input."""

import argparse
import asyncio
import base64
import io
import json
from dataclasses import dataclass

from PIL import Image, ImageDraw

from .field_workflow import surface
from .session import Controller


@dataclass(frozen=True)
class Case:
    name: str
    request: str
    query: str
    result: str
    button: str
    visit_only: bool = False
    onward: tuple[tuple[tuple[str, ...], int], ...] = ()


CASES = (
    Case(
        "game",
        "Find the Tile Shift puzzle online, open it and press New Game.",
        "Tile Shift",
        "puzzle.example · Play Tile Shift online",
        "New Game",
    ),
    Case(
        "tool",
        "请搜索并打开一个在线钢琴调音器，点一下“Start Tuner”就停。",
        "tuner",
        "tools.example · Online piano tuner",
        "Start Tuner",
    ),
    Case("mail", "Open a blank draft in Gmail and wait for the text.", "", "", "Compose"),
    Case(
        "search_only",
        "Search for watercolor tutorials, show results only.",
        "watercolor",
        "lessons.example · Watercolor tutorials",
        "",
    ),
    Case(
        "leave_button",
        "Find and open an online metronome. Don't press Start, just leave it open.",
        "metronome",
        "tools.example · Online metronome",
        "Start",
        visit_only=True,
    ),
    Case(
        "map",
        "Search for a trail map, open the trail atlas, click View map, then Trailheads and then Zoom in.",
        "trail",
        "parks.example · Trail atlas",
        "View map",
        onward=(
            (("Transit", "Campgrounds", "Trailheads", "Back"), 2),
            (("Zoom in", "Zoom out", "Back"), 0),
        ),
    ),
)


def results(case: Case, *, loading=False):
    image = Image.new("RGB", (1000, 640), "white")
    pen = ImageDraw.Draw(image)
    pen.text((40, 45), "Search results", font_size=26, fill="black")
    links = []
    titles = ("store.example · Accessories", case.result, "archive.example · History")
    for i, label in enumerate(titles):
        pen.text((44, 132 + i * 115), label, font_size=24, fill="#2371ff")
        links.append(dict(id=f"{i + 12:016x}", role="AXSearchResult", label=label))
    if loading:
        pen.line((0, 1, 350, 1), width=3, fill="#7836bf")
    buf = io.BytesIO()
    image.save(buf, "JPEG")
    return buf.getvalue(), links


async def check(client: Controller, case: Case, row: dict, desktop=False):
    await client.start(
        "com.apple.finder" if desktop else "com.google.Chrome",
        control=True,
        continuous=True,
        apps=["chrome", "gmail", "excalidraw"],
        effort="none",
        pace="fast",
    )

    async def show(scene, service="other"):
        pixels, items = scene
        client.app = "com.google.Chrome"
        client.channel = client.app + ":benchmark"
        await client.frame(pixels)
        await client.send(
            "controls", items=items, service=service, seq=client.seq, window=client.channel
        )

    if desktop:
        client.channel = "finder-desktop"
        client.seq += 1
        buf = io.BytesIO()
        Image.new("RGB", (1000, 640), "#183046").save(buf, "JPEG")
        await client.send(
            "frame",
            seq=client.seq,
            app=client.app,
            window=client.channel,
            desktop=True,
            image=base64.b64encode(buf.getvalue()).decode(),
            foreground=True,
        )
    else:
        await show(surface(["Home"]))
    begin = client.elapsed()
    index = len(client.samples)

    async def next_step():
        message = await client.wait("action", "question", "idle", limit_s=25)
        operation = message.get("action", {}).get("op", message["event"])
        row["steps"].append(
            {
                "op": operation,
                "ms": round(client.elapsed() - begin),
                "routine": bool(message.get("routine")),
            }
        )
        row["reasoning_calls"] = sum(k == "reasoning_ms" for k, _ in client.samples[index:])
        return message, message.get("action", {})

    await client.send("say", text=case.request)
    event, action = await next_step()
    if not event.get("routine"):
        return
    if case.query:
        terms = ("tuner", "调音") if case.name == "tool" else (case.query,)
        if action.get("op") != "search" or not any(
            word.casefold() in action.get("query", "").casefold() for word in terms
        ):
            return
        await client.receipt(event, "Search requested.")
        screen = results(case)
        await show(screen)
        event, action = await next_step()
        if not case.button:
            row["passed"] = event["event"] == "idle"
            return
        if action != {"op": "press", "id": screen[1][1]["id"]} or not event.get("routine"):
            return
        await client.receipt(event, "Link selected.")
        # A loading indicator repaints the old page before the new one is ready.
        await show(results(case, loading=True))
        await asyncio.sleep(0.28)
    else:
        if action != {"op": "open", "target": "gmail"}:
            return
        await client.receipt(event, "App requested.")
    destination = surface(["Help", case.button, "Options"])
    await show(destination, "other" if case.query else "gmail")
    event, action = await next_step()
    row["passed"] = (
        event["event"] == "idle"
        if case.visit_only
        else action == {"op": "press", "id": destination[1][1]["id"]} and bool(event.get("routine"))
    )
    if row["passed"] and case.onward:
        row["passed"] = False
        for stage, (labels, target) in enumerate(case.onward):
            await client.receipt(event, "Control clicked. Check the result.")
            image, items = surface(labels)
            for position, item in enumerate(items):
                item["id"] = f"{100 + stage * 10 + position:016x}"
            await show((image, items))
            event, action = await next_step()
            if action != {"op": "press", "id": items[target]["id"]} or not event.get("routine"):
                return
        await client.receipt(event, "Control clicked. Check the result.")
        await show(surface(["Map detail", "Back"]))
        terminal, _ = await next_step()
        row["passed"] = terminal["event"] == "idle"
    return event if row["passed"] else None


async def trial(source=False, desktop=False):
    rows = []
    async with Controller(source=source) as client:
        for case in CASES:
            row = {"name": case.name, "steps": [], "passed": False}
            rows.append(row)
            try:
                await check(client, case, row, desktop)
            except (RuntimeError, TimeoutError) as err:
                row["error"] = type(err).__name__
            finally:
                client.epoch += 1
                await client.send("control", mode="stop")
    return {
        "start": "desktop" if desktop else "browser",
        "passed": sum(r["passed"] for r in rows),
        "rows": rows,
        "host_actions": 0,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", action="store_true")
    cli.add_argument("--desktop", action="store_true", help="Begin each case on the bare Finder desktop")
    report = asyncio.run(trial(**vars(cli.parse_args())))
    print(json.dumps(report))
    raise SystemExit(int(report["passed"] != len(report["rows"])))
