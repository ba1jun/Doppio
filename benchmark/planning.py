"""Text-only checks for manual moves and draft composition. No browser or input privileges."""

import asyncio
import json
import time

from doppio.config import load
from doppio.domain.actions import Mail, Play
from doppio.domain.capabilities import APPLICATIONS, available
from doppio.providers.gateway import Models

MOVES = "down up right left down left right up up down right".split()
AGENDA = "Agenda\nDesign review\nNext steps"
SIGN = "Planning team"


def ordered(action):
    return isinstance(action, Play) and not action.autonomous and action.directions == MOVES


def composed(action):
    if not isinstance(action, Mail):
        return False
    lines = action.paragraphs
    return (
        action.subject == "Check-in"
        and action.underline == "Agenda"
        and [line.font for line in lines] == ["Arial", "Georgia", "Comic Sans MS"]
        and [line.text for line in lines] == ["Hello team,", AGENDA, SIGN]
    )


async def main():
    trials = [
        (
            "manual",
            "chrome",
            "Use play to make exactly these manual moves on my open tile puzzle, in order. "
            + ", ".join(MOVES)
            + ". Do not delegate any more moves.",
            ordered,
        ),
        (
            "draft",
            "gmail",
            "I have selected the recipient in my open Gmail draft. Compose only the subject and body. Preserve the resolved recipient. Do not send. Subject Check-in. Use exactly three paragraphs. First in Arial: Hello team,\nSecond in Georgia, preserving line breaks: "
            + AGENDA
            + "\nThird in Comic Sans MS: "
            + SIGN
            + "\nUnderline every occurrence of Agenda.",
            composed,
        ),
    ]
    results = {}
    async with Models(load()) as models:
        for name, target, prompt, check in trials:
            app = APPLICATIONS[target]
            state = dict(
                source="typed",
                current_request=prompt,
                app=app,
                assisted_enabled=True,
                applications=[target],
                available_ops=sorted(available(app, False, True, "typed")),
            )
            result = results[name] = {"matched": False}
            start = time.monotonic()
            try:
                operation = await models.select(await models.reason(state), state)
                result.update(operation=operation.op, matched=check(operation))
            except Exception as exc:
                result["error"] = type(exc).__name__
            result["ms"] = round(1000 * (time.monotonic() - start), 1)
    print(json.dumps({"app_interaction": False, "text_only": results}, indent=2))
    return int(not all(x["matched"] for x in results.values()))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
