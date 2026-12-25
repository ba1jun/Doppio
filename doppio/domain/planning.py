"""Non-executable task requirements, planning hints and observation history."""

from dataclasses import dataclass, field
from typing import Literal

from .decisions import Rejected

Priority = Literal["high", "normal", "low"]
PRIORITIES = ("high", "normal", "low")
Proof = Literal["gesture", "visual", "readback", "response", "guidance", "checklist"]
ViewKey = tuple[int, int, int]


@dataclass(frozen=True, slots=True, repr=False)
class TaskSpec:
    original: str
    changes: tuple[tuple[str, str], ...]

    @property
    def version(self) -> int:
        return len(self.changes) + 1

    @property
    def revision(self) -> str:
        return next((v for k, v in reversed(self.changes) if k == "revision"), "")

    @property
    def effective_request(self) -> str:
        return "\n".join([self.original, *(f"{k}: {v}" for k, v in self.changes)])

    def requirements(self) -> dict:
        # Keep the full ordered delta. A revision can replace just one clause.
        return {
            "version": self.version,
            "revision": self.revision,
            "details": [v for k, v in self.changes if k == "detail"],
            "changes": [{k: v} for k, v in self.changes],
        }

    def context(self) -> dict:
        return {"original": self.original, **self.requirements()}


@dataclass(frozen=True, slots=True)
class Evidence:
    version: int
    view: ViewKey
    step: int
    outcome: int
    status: str
    source: Literal["manual", "view", "post_action"]
    # Correlation only. A changed screen cannot establish causality.
    milestones: tuple[int, ...] = ()


@dataclass(slots=True)
class Stage:
    id: int
    outcomes: tuple[int, ...]
    visible: bool = False


@dataclass(slots=True)
class TaskPlan:
    """Stable outcome numbers. Regroup only unfinished work after a review."""

    stages: list[Stage]
    generation: int = 1
    reason: str = "initial"
    unchanged: int = 0
    last: tuple[str, ...] = ()
    last_proposal: int = 0
    history: list[str] = field(default_factory=list)
    fragments: tuple[str, ...] = field(default=(), repr=False)
    checked: ViewKey | None = None
    verdict: str = "unknown"

    @classmethod
    def build(cls, count: int, groups: list[list[int]] | None) -> "TaskPlan":
        groups = groups or [[i] for i in range(1, count + 1)]
        if any(not group for group in groups) or sorted(i for group in groups for i in group) != list(
            range(1, count + 1)
        ):
            raise Rejected("Stages must cover each requested outcome exactly once.")
        return cls([Stage(n, tuple(group)) for n, group in enumerate(groups, 1)])

    def reflect(self, reason: str) -> None:
        self.generation += 1
        self.reason = reason
        self.history.append(reason)
        del self.history[:-8]

    def review(self, statuses: tuple[str, ...], proposals: int) -> None:
        before = tuple(stage.visible for stage in self.stages)
        for stage in self.stages:
            stage.visible = all(statuses[i - 1] == "visible" for i in stage.outcomes)
        after = tuple(stage.visible for stage in self.stages)
        if before != after:
            self.reflect(
                "stage reopened"
                if any(a and not b for a, b in zip(before, after, strict=True))
                else "stage verified"
            )
        elif self.last and self.last != statuses:
            self.reflect("evidence changed")
        if self.last != statuses:
            self.unchanged = 0
        elif proposals > self.last_proposal:
            self.unchanged += 1
            if self.unchanged == 2:
                pending = [s for s in self.stages if not s.visible]
                if len(pending) > 1:
                    self.stages = [s for s in self.stages if s.visible] + pending[1:] + pending[:1]
                self.reflect("stalled")
        self.last, self.last_proposal = statuses, proposals

    def reorder(self, order: list[int]) -> None:
        pending = {s.id: s for s in self.stages if not s.visible}
        if sorted(order) != sorted(pending):
            raise Rejected("Only reorder the remaining stages, keeping each one exactly once.")
        if order != list(pending):
            self.stages = [s for s in self.stages if s.visible] + [pending[i] for i in order]
            self.reflect("replanned")

    def context(self) -> dict:
        return {
            **({"phases": list(self.fragments)} if self.fragments else {}),
            "generation": self.generation,
            "reason": self.reason,
            "next": next((s.id for s in self.stages if not s.visible), None),
            "stages": [
                {"id": s.id, "outcomes": list(s.outcomes), "visible": s.visible} for s in self.stages
            ],
        }
