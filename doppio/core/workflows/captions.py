"""Publish reviewed caption changes and retain the result for subsequent computer-use steps."""

from ...domain.actions import Captions, Finish
from ...domain.decisions import Rejected
from .context import Work


def apply_change(work: Work, action: Captions, reply: str) -> dict:
    work.ui.check_current()
    before = work.state.captions.describe()
    marks = work.state.caption_reply(reply, action)
    after = work.state.captions.describe()
    work.ui.emit("overlay", marks=marks)
    # This is a receipt for the local setting, not proof that pixels reached a display.
    # Do not store speech in the operation history or conflate this with an app write.
    work.state.history.append(
        {
            "caption_change": action.model_dump(exclude_none=True, exclude_defaults=True),
            "caption_state": after,
        }
    )
    return {"before": before, "after": after if after["enabled"] else None}


async def acknowledge_edit(work: Work, text: str, source: str, intent: str) -> None:
    previous = work.state.caption
    if previous is None or source not in {"typed", "speech"}:
        raise Rejected("No active caption")
    if intent == "larger":
        change = Captions(op="captions", size=min(120, round(previous.size * 1.5)))
    elif intent == "smaller":
        change = Captions(op="captions", size=max(12, round(previous.size / 1.5)))
    elif intent == "clear":
        change = Captions(op="captions", enabled=False)
    else:
        change = Captions(op="captions", color=intent)
    # The referent is already visible and the live decision authorizes only a
    # reversible local edit. Do not wait for text, TTS or a desktop screenshot.
    receipt = apply_change(work, change, "")
    state = {
        "available_ops": ["done"],
        "source": source,
        "current_request": text,
        "completed_caption_edit": receipt,
        "memory": work.state.memory,
    }
    plan = await work.models.reason(state, mode="guide", effort=work.settings.effort)
    work.ui.check_current()
    if len(plan.alternatives) != 1 or plan.more or not plan.say.strip():
        raise Rejected("Expected a brief caption acknowledgement")
    selected = await work.models.select(plan, state, "")
    work.ui.check_current()
    if not isinstance(selected, Finish) or selected.op != "done":
        raise Rejected("Caption acknowledgement cannot issue actions")
    work.ui.reply(plan.say, spoken=work.settings.voice and not work.state.captions.text_only)
    if work.state.captions.enabled:
        work.ui.emit("overlay", marks=work.state.caption_reply(plan.say))
