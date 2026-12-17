"""Live visual edit verification on generated field pairs. No host input or user content."""

import asyncio
import base64
import io
import json
import time

from PIL import Image, ImageDraw

from doppio.config import load
from doppio.core.perception import edit_comparison
from doppio.core.workflows.editing import check_insertion
from doppio.domain.actions import TypeText
from doppio.models import Models


def field(value: str) -> str:
    image = Image.new("RGB", (900, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.text((50, 80), value, font_size=30, fill="#151515")
    x = 50 + draw.textlength(value, font_size=30)
    draw.line((x, 80, x, 112), fill="#2390dc", width=2)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=90)
    return base64.b64encode(out.getvalue()).decode()


async def trial():
    config = load()
    if not config.decision.images:
        raise ValueError("A visual decision model is required")
    rows = []
    async with Models(config) as models:
        for name, suffix, extra, expected in [
            ("append", " blue", "", True),
            ("missing", "", "", False),
            ("duplicate", " blue blue", "", False),
            ("different", " red", "", False),
            ("truncated", " blu", "", False),
            ("spacing", "blue", "", False),
            ("more_steps", " blue", " Then make the word bold.", False),
        ]:
            state = {"current_request": "Append a space and then the word blue." + extra}
            action = TypeText(op="type", text=" blue")
            pair = edit_comparison(field("Project"), field("Project" + suffix))
            start = time.monotonic()
            actual = await check_insertion(models, state, action, pair or "")
            rows.append(
                dict(
                    case=name,
                    expected=expected,
                    accepted=actual,
                    decision_ms=round((time.monotonic() - start) * 1000),
                )
            )
    return {
        "synthetic": True,
        "matched": sum(r["expected"] == r["accepted"] for r in rows),
        "rows": rows,
    }


if __name__ == "__main__":
    result = asyncio.run(trial())
    print(json.dumps(result))
    raise SystemExit(int(result["matched"] != len(result["rows"])))
