"""Resolve edits against the retained scene before publishing any part of them."""

from collections.abc import Mapping
from typing import Literal

from pydantic import Field, ValidationError

from .actions import Mark, Overlay
from .decisions import Rejected
from .schema import Strict


class PointerObservation(Strict, frozen=True):
    """Read-only, untrusted visual evidence. No operation or coordinates can be returned."""

    status: Literal["hit", "miss", "unclear", "drawing"]
    observation: str = Field(min_length=1, max_length=400)


def path_geometry(mark: Mark) -> dict:
    """Describe the actual line segments without asking a reviewer to count JSON vertices."""
    if mark.shape != "path":
        raise ValueError("Expected a path")
    vertices = [mark, *mark.points]
    directions = []
    for a, b in zip(vertices, mark.points, strict=False):
        horizontal = "left" if b.x < a.x else "right" if b.x > a.x else ""
        vertical = "up" if b.y < a.y else "down" if b.y > a.y else ""
        if horizontal or vertical:
            directions.append(" ".join([vertical, horizontal]).strip())
    horizontal_extent = [min(p.x for p in vertices), max(p.x for p in vertices)]
    vertical_extent = [min(p.y for p in vertices), max(p.y for p in vertices)]
    horizontal_zone = (
        "left"
        if horizontal_extent[1] <= 0.5
        else "right"
        if horizontal_extent[0] >= 0.5
        else "across both sides"
    )
    vertical_zone = (
        "upper"
        if vertical_extent[1] <= 0.5
        else "lower"
        if vertical_extent[0] >= 0.5
        else "across both heights"
    )

    def reversals(axis):
        steps = [
            getattr(b, axis) - getattr(a, axis)
            for a, b in zip(vertices, mark.points, strict=False)
            if (a.x, a.y) != (b.x, b.y)
        ]
        return sum(a * b < 0 for a, b in zip(steps, steps[1:], strict=False))

    return {
        "id": mark.id,
        "straight_segments": len(directions),
        "directions": directions,
        "location": f"{vertical_zone} {horizontal_zone}",
        "direction_reversals": {"horizontal": reversals("x"), "vertical": reversals("y")},
        "horizontal_range": horizontal_extent,
        "vertical_range": vertical_extent,
        "normal_stroke_points": 3,
        "stroke_points": mark.stroke,
        "ink": mark.color,
    }


def resolve_overlay(existing: Mapping[str, dict], action: Overlay) -> dict[str, dict]:
    scene = {} if action.clear else dict(existing)
    try:
        for key in action.remove:
            del scene[key]
        for change in action.changes:
            attributes = scene[change.id] | change.model_dump(exclude_none=True)
            scene[change.id] = Mark.model_validate(attributes).model_dump(exclude_none=True)
        for mark in action.marks:
            scene[mark.id] = mark.model_dump(exclude_none=True)
    except (KeyError, ValidationError) as exc:
        raise Rejected("Annotation missing or invalid. Check the current view.") from exc
    for key, item in list(scene.items()):
        if target := item.get("target"):
            if target in action.remove and item is existing.get(key):
                del scene[key]
                continue
            if scene.get(target, {}).get("shape") != "label":
                raise Rejected("Point the arrow at an existing label.")
    if len(scene) > 24:
        raise Rejected("Too many annotations. Remove an older one first.")
    return scene
