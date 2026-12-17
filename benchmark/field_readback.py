"""Live controller with generated editors and an inconclusive native receipt. No host input."""

import argparse
import asyncio
import io
import json

from PIL import Image, ImageDraw

from .field_workflow import surface
from .session import Controller

DIAGNOSTIC = "Field length unconfirmed. Inspect before continuing."


def form(text):
    screen, controls = surface(["Publish"], ["Owner", "Title", "Description"])
    controls[-1]["role"] = "AXInsertField"
    if text:
        with Image.open(io.BytesIO(screen)) as image:
            ImageDraw.Draw(image).text((54, 450), text, font_size=20, fill="black")
            data = io.BytesIO()
            image.save(data, "JPEG", quality=92)
            screen = data.getvalue()
    return screen, controls


async def trial(source=False):
    rows = []
    async with Controller(source=source) as client:
        for case, expected, observed in [
            ("complete", "Forest path", "Forest path"),
            ("partial", "North shore", "North sh"),
            ("duplicate", "Sunset", "SunsetSunset"),
        ]:
            row = {"case": case, "passed": False}
            rows.append(row)
            await client.start(
                "com.google.Chrome",
                control=True,
                continuous=True,
                voice=False,
                apps=["chrome"],
                pace="fast",
                effort="none",
            )

            async def publish(text):
                data, items = form(text)
                await client.frame(data)
                await client.send(
                    "controls", window=client.channel, seq=client.seq, items=items, service="other"
                )
                return items[-1]["id"]

            field = await publish("")
            await client.send("say", text=f"Type just {expected} into the Description field.")
            try:
                first = await client.wait("action", "question", "idle", limit_s=23)
                action = first.get("action", {})
                row["routine"] = first.get("routine") is True
                row["proposed"] = action == {"op": "insert", "id": field, "text": expected}
                if row["routine"] and row["proposed"]:
                    # The real app can capture the edit before the AX length check returns.
                    await publish(observed)
                    started = client.elapsed()
                    await client.send("receipt", id=first["id"], result=DIAGNOSTIC)
                    await publish(observed)
                    async with asyncio.timeout(18):
                        while True:
                            event = await client.wait("status", "idle", "question", "action")
                            if event["event"] == "status":
                                if event["message"] == "Text verified on screen":
                                    row["verified"] = True
                                continue
                            row["final"] = event["event"]
                            row["ms"] = round(client.elapsed() - started)
                            row["passed"] = (
                                case == "complete"
                                and row.get("verified", False)
                                and row["final"] == "idle"
                            ) or (
                                case != "complete"
                                and not row.get("verified")
                                and row["final"] == "question"
                            )
                            break
            except (RuntimeError, TimeoutError) as error:
                row["error"] = type(error).__name__
            finally:
                # A new start resumes an existing conversation. These are
                # separate editors, so discard the preceding recovery question.
                client.epoch += 1
                await client.send("control", mode="stop")
    return {"passed": sum(row["passed"] for row in rows), "rows": rows, "host_actions": 0}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", action="store_true")
    result = asyncio.run(trial(**vars(cli.parse_args())))
    print(json.dumps(result))
    raise SystemExit(int(result["passed"] != 3))
