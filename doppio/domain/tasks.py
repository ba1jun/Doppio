"""Session-local goals. No frames, action arguments, receipts, leases or executable plans."""

from dataclasses import dataclass
from typing import Literal

from .context import Clarification, Conversation, Frame
from .decisions import Rejected

Status = Literal["running", "waiting", "paused", "watching", "finished", "cancelled", "failed", "review"]
ReceiptState = Literal["none", "pending", "acknowledged", "unconfirmed"]
TASK_LIMIT = 16
TASK_INTENTS = {
    "list_tasks": "Only list this assistant's tasks, not tasks in another application.",
    "pause_task": "Only pause the current assistant task and keep it for later.",
    "resume_task": "Explicitly resume the paused assistant task, no new instruction or change.",
    "watch_task": "Only request a one-time alert for a visible condition in the shared window. No other action.",
    "insert_task": "Explicitly set aside the previous goal and do a different task first.",
    "revise_task": "Explicitly amend the interrupted task, keeping its goal. Exclude unrelated new requests.",
}
Surface = tuple[str, str, str | None]
TERMINAL = {"finished", "failed", "cancelled"}


def surface(frame: Frame | None) -> Surface | None:
    if not frame or frame.desktop or not frame.foreground or not frame.image:
        return None
    return frame.app, frame.window, frame.target


@dataclass(slots=True, repr=False)
class Task:
    id: int
    goal: str
    status: Status
    target: Surface | None
    summary: str = ""
    question: Clarification | None = None
    steps: int = 0
    proposals: int = 0
    receipt: ReceiptState = "none"
    revision: str = ""
    incomplete: bool = False

    @property
    def attempted(self) -> bool:
        return self.proposals > 0

    def snapshot(self) -> dict:
        return {
            "id": self.id,
            "title": " ".join(self.goal.split())[:72],
            "status": self.status,
            "steps": self.steps,
            "proposals": self.proposals,
            "receipt": self.receipt,
        }

    def checkpoint(self, state: Conversation) -> None:
        if self.receipt == "pending":
            self.receipt = "unconfirmed"
        self.summary = state.memory
        self.question = state.clarification

    def label(self) -> str:
        return f"#{self.id} {self.status} · {' '.join(self.goal.split())[:72]}"


class TaskBook:
    """One foreground owner and bounded, independently addressable reminders."""

    def __init__(self):
        self.records: dict[int, Task] = {}
        self.current: Task | None = None
        self.interrupted: Task | None = None
        self._serial = 0
        self.watch_serial = 0

    def clear(self) -> None:
        self.records.clear()
        self.interrupted = None
        self.current = None

    def create(self, goal: str, frame: Frame | None, *, watch=False) -> Task:
        if len(self.records) >= TASK_LIMIT:
            # Keep watches and the current question. Prefer dropping terminal records.
            candidates = [
                t
                for t in self.records.values()
                if t is not self.current and t is not self.interrupted and t.status != "watching"
            ]
            oldest = min(candidates, key=lambda t: t.status not in TERMINAL)
            del self.records[oldest.id]
        self._serial += 1
        item = Task(self._serial, goal, "watching" if watch else "running", surface(frame))
        self.records[item.id] = item
        if watch:
            self.watch_serial = item.id
        return item

    def interrupt(self, state: Conversation) -> None:
        task = self.current
        if task and task.status == "running":
            task.checkpoint(state)
            task.status = "review" if task.attempted else "paused"
            self.interrupted = task
            self.current = None

    def detach(self, state: Conversation) -> None:
        if self.current:
            self.current.status = "review" if self.current.attempted else "paused"
            self.current = None
        self.interrupted = None
        # Drop task-local references without discarding visible annotations or preferences.
        state.memory = state.destination = state.delegation = ""
        state.play_until = 0
        state.task_window = state.insertion = state.clarification = None
        state.history.clear()
        state.spans.clear()

    def begin(self, text: str, frame: Frame | None, *, revise=False) -> Task:
        if revise and self.interrupted and self.interrupted.target == surface(frame):
            self.current = self.interrupted
        self.interrupted = None
        if self.current is None:
            self.current = self.create(text, frame)
        elif self.current.status != "running":
            self.current.status = "running"
            self.current.revision = text
        return self.current

    def finish(self, state: Conversation, *, failed: bool) -> None:
        item = self.current
        if not item or item.status != "running":
            return
        item.checkpoint(state)
        failed = failed or item.incomplete
        if not failed and item.question:
            item.status = "waiting"
            return
        item.status = ("review" if item.attempted else "failed") if failed else "finished"
        self.current = None

    def select(self, number: str, *, cancel=False) -> Task:
        candidates = [
            t
            for t in self.records.values()
            if t.status not in TERMINAL and (cancel or t.status != "watching")
        ]
        if number:
            candidates = [t for t in candidates if str(t.id) == number]
        if len(candidates) != 1:
            raise Rejected("Choose one unfinished task by number. Use /tasks to see the list.")
        return candidates[0]

    def watches(self, frame: Frame) -> list[Task]:
        return [
            t for t in self.records.values() if t.status == "watching" and t.target == surface(frame)
        ]

    def cancel_current(self) -> None:
        task = self.current or self.interrupted
        if task:
            task.status = "cancelled"
            self.current = self.interrupted = None

    def stop_watches(self) -> None:
        for item in self.records.values():
            if item.status == "watching":
                item.status = "cancelled"
