"""Opt-in live integration test. No host input, camera, mic or screen permissions."""

import asyncio
import base64
import io
import json
import time

from PIL import Image, ImageDraw

from doppio.config import load
from doppio.models import Models, question
from doppio.runtime import Session


async def run():
    config = load()
    metrics = []
    events = []

    def timing(key, ms):
        metrics.append({key: round(ms, 1)})

    async with Models(config, timing) as models:
        session = Session(models, events.append)
        session.accept({"event": "control", "mode": "start", "epoch": 1})
        result = {
            "reasoning": config.reasoning.model,
            "decision": config.decision.wire_model,
            "steps": [],
        }
        state = []
        try:
            for request in (
                "Display the word Espresso as a desktop label in cream, size 26.",
                "Make that red.",
                "Make it much bigger.",
                "Remove it.",
            ):
                events.clear()
                metrics.clear()
                start = time.perf_counter()
                session.accept({"event": "say", "text": request, "epoch": 1})
                await asyncio.gather(session.jobs["work"], return_exceptions=True)
                await asyncio.sleep(0)
                marks = list(session.marks.values())
                state.append(marks)
                errors = [event["message"] for event in events if event["event"] == "error"]
                result["steps"].append(
                    {
                        "ms": round((time.perf_counter() - start) * 1000, 1),
                        "metrics": metrics.copy(),
                        "marks": len(marks),
                        "errors": errors,
                    }
                )
                if errors:
                    break
            result["overlay_pass"] = (
                len(state) == 4
                and all(len(s) == 1 for s in state[:3])
                and not state[3]
                and len({s[0]["id"] for s in state[:3]}) == 1
                and state[0][0]["color"] == "cream"
                and all("espresso" in s[0]["text"].lower() for s in state[:3])
                and state[1][0]["color"] == state[2][0]["color"] == "red"
                and state[2][0]["size"] > state[1][0]["size"]
            )
            # A geometric stimulus checks image transport. No target coordinates are provided to either model.
            image = Image.new("RGB", (400, 240), "white")
            ImageDraw.Draw(image).ellipse((295, 72, 363, 140), fill="red")
            blob = io.BytesIO()
            image.save(blob, format="JPEG")
            data = base64.b64encode(blob.getvalue()).decode()
            metrics.clear()
            plan = await models.reason(
                {"current_request": "Click the center of the red disk."}, data, mode="ui"
            )
            action = await models.select(
                plan, {"current_request": "Click the center of the red disk."}, data
            )
            result["visual_grounding_pass"] = (
                action.op == "click"
                and (action.x * 400 - 329) ** 2 + (action.y * 240 - 106) ** 2 < 34**2
            )
            result["vision_metrics"] = metrics.copy()
            if config.decision.images:
                side = await models.ask(
                    {"task": "Identify the red disk."},
                    {
                        "side": question(
                            "On which half?", {"left": "left", "right": "right", "none": "absent"}
                        )
                    },
                    data,
                )
                result["decision_vision_pass"] = side["side"] == "right"
        except Exception as exc:
            from doppio.runtime import describe

            result["error"] = describe(exc)
        finally:
            await session.close()
        print(json.dumps(result, indent=2))
        return (
            0
            if (
                result.get("overlay_pass")
                and result.get("visual_grounding_pass")
                and result.get("decision_vision_pass", True)
                and "error" not in result
            )
            else 1
        )


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
