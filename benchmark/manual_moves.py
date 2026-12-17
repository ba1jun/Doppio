"""Interactive arrow proposal latency with live models on a generated keyboard puzzle."""

import argparse
import asyncio
import io
import json

from PIL import Image, ImageDraw

from .session import Controller


def puzzle():
    screen = Image.new("RGB", (880, 630), "#F9FAFA")
    pen = ImageDraw.Draw(screen)
    pen.text((150, 22), "Sliding tiles", font_size=38, fill="#153E54")
    pen.text(
        (150, 78), "Move tiles with the arrow keys. Match equal numbers.", font_size=20, fill="#516781"
    )
    for i, v in enumerate([2, 4, 0, 0, 2, 8, 16, 4, 0, 0, 0, 2, 0, 0, 0, 4]):
        x, y = 170 + i % 4 * 120, 120 + i // 4 * 120
        pen.rounded_rectangle((x, y, x + 112, y + 112), 12, fill="#008579" if v else "#EAEAF0")
        if v:
            pen.text((x + 56, y + 56), str(v), font_size=31, anchor="mm", fill="white")
    buf = io.BytesIO()
    screen.save(buf, "JPEG", quality=90)
    return buf.getvalue()


async def trial(source=False):
    rows = []
    events = []
    async with Controller(source=source, observer=lambda e: events.append(e["event"])) as client:
        await client.start(
            "com.google.Chrome",
            apps=["chrome"],
            control=True,
            continuous=True,
            pace="fast",
            effort="none",
        )
        await client.frame(puzzle())
        await client.send("controls", items=[], window=client.channel, seq=client.seq, service="other")
        for phrase in [
            "Up",
            "Down",
            "Left",
            "Right",
            "向上",
            "向下",
            "往左",
            "向右",
            "What happens if I press Left?",
        ]:
            row = {"passed": False}
            rows.append(row)
            start = client.elapsed()
            index = len(client.samples)
            events.clear()
            expected = {"向上": "up", "向下": "down", "往左": "left", "向右": "right"}.get(
                phrase, phrase.lower()
            )
            is_question = phrase.endswith("?")
            try:
                await client.send("say", text=phrase)
                event = await client.wait("action", "question", "idle", limit_s=20)
                action = event.get("action", {})
                if action.get("op") == "play" and not is_question:
                    row["bound"] = (
                        event.get("routine")
                        and action.get("autonomous") is False
                        and action.get("directions") == [expected]
                    )
                    if not row["bound"]:
                        continue
                    await client.receipt(event, "Synthetic surface confirmed.")
                    await client.frame(client.last)
                    event = await client.wait("action", "question", "idle", limit_s=6)
                    action = event.get("action", {})
                if is_question:
                    row["passed"] = event["event"] in ("idle", "question") and "action" not in events
                else:
                    row["ms"] = round(client.elapsed() - start)
                    row["op"] = action.get("op", event["event"])
                    if action == {"op": "move", "direction": expected}:
                        await client.receipt(event, "Input observed on simulated host only.")
                        await client.wait("idle", limit_s=3)
                        row["passed"] = "reply" not in events and events.count("action") == 1 + int(
                            bool(row.get("bound"))
                        )
                row["reasoning_calls"] = sum(k == "reasoning_ms" for k, _ in client.samples[index:])
            except (RuntimeError, TimeoutError) as exc:
                row["error"] = type(exc).__name__
    return {"passed": sum(r["passed"] for r in rows), "host_actions": 0, "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true")
    report = asyncio.run(trial(**vars(parser.parse_args())))
    print(json.dumps(report))
    raise SystemExit(int(report["passed"] != len(report["rows"])))
