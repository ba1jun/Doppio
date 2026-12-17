"""Typed startup check on a generated bare desktop. No host actions."""

import argparse
import asyncio
import base64
import io
import json

from PIL import Image

from .session import Controller


async def trial(source=False):
    rows = []
    events = []
    buf = io.BytesIO()
    Image.new("RGB", (1200, 750), "#183046").save(buf, "JPEG")
    async with Controller(source=source, observer=events.append) as client:
        await client.start(
            "com.apple.finder",
            apps=["chrome", "notes", "gmail", "excalidraw"],
            control=True,
            continuous=True,
            voice=False,
            effort="none",
            pace="fast",
        )
        client.channel = "finder-desktop"
        for case, phrase in [
            ("check", "Hey, can you see my message?"),
            ("caption", "Okay, could you turn on the captions?"),
            ("color", "Could you actually write that in red?"),
            ("size", "Can you make it way bigger?"),
            ("hide", "Okay, nice. Um, get rid of that."),
            ("launch", "Open Google Chrome please."),
        ]:
            row = {"case": case, "passed": False}
            rows.append(row)
            events.clear()
            client.seq += 1
            await client.send(
                "frame",
                seq=client.seq,
                app=client.app,
                window=client.channel,
                desktop=True,
                image=base64.b64encode(buf.getvalue()).decode() if client.seq == 1 else "",
                foreground=True,
            )
            started = client.elapsed()
            try:
                await client.send("say", text=phrase)
                result = await client.wait("action", "question", "idle", limit_s=20)
                visible = [e for e in events if e["event"] == "overlay"]
                replies = [e for e in events if e["event"] == "reply" and e.get("text")]
                marks = visible[-1]["marks"] if visible else []
                caption = marks[0] if len(marks) == 1 and marks[0].get("id") == "doppio-caption" else {}
                row["ms"] = round(
                    next(
                        (e["at_ms"] for e in events if e["event"] in {"overlay", "reply", "action"}),
                        result["at_ms"],
                    )
                    - started
                )
                row["finished_ms"] = round(client.elapsed() - started)
                if case == "launch":
                    row["passed"] = result.get("action") == {"op": "open", "target": "chrome"} and bool(
                        result.get("routine")
                    )
                elif result["event"] == "idle" and replies:
                    if case in {"check", "hide"}:
                        row["passed"] = not marks and (case == "check" or bool(visible))
                    elif caption.get("text") == replies[-1]["text"]:
                        row["passed"] = (
                            (case == "caption" and caption["size"] == 32)
                            or (case == "color" and caption["color"] == "red")
                            or (case == "size" and caption["color"] == "red" and caption["size"] > 32)
                        )
                if result["event"] == "action" and case != "launch":
                    break
            except (RuntimeError, TimeoutError) as exc:
                row["error"] = type(exc).__name__
    return {"passed": sum(r["passed"] for r in rows), "host_actions": 0, "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true")
    report = asyncio.run(trial(**vars(parser.parse_args())))
    print(json.dumps(report))
    raise SystemExit(int(report["passed"] != 6))
