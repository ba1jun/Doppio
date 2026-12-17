"""Selection for isolated visual objects. No target metadata is taken from the UI tree."""

from ..domain.decisions import question
from .perception import describe_target
from .ports import Decisions


async def pick_target(models: Decisions, goal: str, targets: list[dict]) -> dict | None:
    if len(targets) == 1:
        # A position-independent identity question is stable when the same class of
        # object reappears at a different location. Only the local mapper needs x/y.
        decision = await models.ask(
            {"goal": goal, "visible": describe_target(targets[0], compact=True)},
            {
                "match": question(
                    "Does the only object match the requested color and shape?",
                    {"yes": "yes", "no": "no"},
                )
            },
        )
        return targets[0] if decision["match"] == "yes" else None
    criteria = {str(i): describe_target(item) for i, item in enumerate(targets)}
    criteria["none"] = "No unambiguous matching target"
    decision = await models.ask(
        {"goal": goal},
        {
            "target": question(
                "Which single visible object matches the request? Coordinates are normalized. "
                "Choose none if ambiguous.",
                criteria,
            )
        },
    )
    answer = decision["target"]
    return None if answer == "none" else targets[int(answer)]
