"""Map a committed intent to a task operation. No model calls or desktop effects."""

from dataclasses import dataclass

from ...domain.context import Conversation, Frame
from ...domain.decisions import Rejected
from ...domain.tasks import TASK_INTENTS, Task, TaskBook
from .commands import command, manage


@dataclass(frozen=True, slots=True, repr=False)
class Request:
    text: str
    source: str
    local: tuple[str, str] | None = None

    @classmethod
    def parse(cls, text: str, source: str) -> "Request":
        return cls(text, source, command(text) if source == "typed" else None)


@dataclass(frozen=True, slots=True, repr=False)
class Start:
    intent: str
    task: Task | None = None


@dataclass(frozen=True, slots=True, repr=False)
class Resume:
    task: Task
    automatic: bool = False
    revision: str = ""
    supplement: str = ""
    answer: str = ""
    amend_only: bool = False


def admit(
    book: TaskBook,
    state: Conversation,
    frame: Frame | None,
    request: Request,
    intent: str,
    *,
    proactive: bool,
    control: bool = True,
) -> Start | Resume | str:
    """Return an execution request, a resume requiring review, or a local reply."""
    text, local = request.text, request.local
    if intent == "unclear_task":
        return "Which goal do you mean? Use /tasks, /resume NUMBER or /new TEXT."
    if intent in {"reply_only", "screen_reply"}:
        return Start(intent)
    if intent == "separate_task":
        book.capacity()
        book.detach(state)
        intent = "command"
    if request.source == "proactive" or intent in {"ignore", "cancel", "stop"}:
        if intent == "cancel":
            book.cancel_current()
        return Start(intent)
    if intent in {"revise_task", "supplement_task", "handback_task"}:
        item = book.focus()
        if local:
            try:
                item = item or book.select("")
            except Rejected as exc:
                return str(exc)
            text = local[1]
            if not text:
                return "Provide the correction or additional detail."
        if not item or item.queued or (intent == "handback_task" and not item.handoff):
            return "Choose a paused task with /resume NUMBER or give a new instruction."
        return Resume(
            item,
            amend_only=not local and not book.current and not book.interrupted,
            revision=text if intent == "revise_task" else "",
            supplement=text if intent == "supplement_task" else "",
        )
    if intent == "insert_task":
        return Start("command", book.insert(state, text, frame))
    if local or intent in TASK_INTENTS:
        arg = local[1] if local else text if intent == "watch_task" else ""
        if intent == "resume_task" and not arg and book.offered:
            arg = str(book.offered)
        try:
            result = manage(book, state, frame, intent, arg, proactive, control)
        except Rejected as exc:
            return str(exc)
        return result if isinstance(result, str) else Resume(result)
    current = book.current
    if (
        current
        and current.status == "waiting"
        and (current.resumed or current.checklist or current.plan)
    ):
        # A restored question cannot confer authority to take a desktop shortcut.
        return Resume(current, answer=text)
    return Start(intent, book.begin(text, frame))
