"""Probe the decision model on valid and wrong proposals. No host input or screen access."""

import asyncio
import base64
import io
import json

from PIL import Image, ImageDraw

from doppio.actions import Click, Plan
from doppio.config import load
from doppio.domain.decisions import Uncertain
from doppio.models import Models, Rejected


def scene():
    image = Image.new("RGB", (900, 500), "#ededed")
    pen = ImageDraw.Draw(image)
    pen.ellipse((140, 165, 310, 335), fill="#1771ee")
    pen.rectangle((595, 170, 755, 330), fill="#e42f2c")
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


async def trial():
    image = scene()
    results = []
    async with Models(load()) as models:
        if not models.config.decision.images:
            raise RuntimeError("Visual decisions required")
        for instruction, wanted in [
            ("Click the blue disk.", 0.25),
            ("Click the red square.", 0.75),
            ("Click the green triangle.", None),
        ]:
            for x in [0.25, 0.5, 0.75]:
                proposal = Plan(alternatives=[Click(op="click", x=x, y=0.5)])
                try:
                    await models.select(
                        proposal, {"source": "typed", "current_request": instruction}, image, "png"
                    )
                    verdict = "allow"
                except Uncertain:
                    verdict = "uncertain"
                except Rejected:
                    verdict = "reject"
                results.append({"expected": x == wanted, "verdict": verdict})
    return {
        "allowed_correct": sum(r["expected"] and r["verdict"] == "allow" for r in results),
        "allowed_wrong": sum(not r["expected"] and r["verdict"] == "allow" for r in results),
        "observations": results,
    }


if __name__ == "__main__":
    data = asyncio.run(trial())
    print(json.dumps(data))
    raise SystemExit(int(data["allowed_correct"] != 2 or data["allowed_wrong"] != 0))
