"""Desktop decision routing. Escalation is separate from standalone provider checks."""

import asyncio
import time
from dataclasses import dataclass

import aiohttp

from ..domain.actions import Click, Plan
from ..domain.decisions import Rejected, Uncertain
from .choices import Abstained
from .gateway import Models
from .vision import TextDetail, target_detail


@dataclass(frozen=True, slots=True)
class _ProposalReview:
    """A planned step can be corroborated quickly or referred to independent reasoning."""

    gateway: "DesktopModels"
    plan: Plan

    async def ask(self, state, questions, image="", fmt="jpg"):
        return await self.gateway.ask(state, questions, image, fmt, proposal=self.plan)


class DesktopModels(Models):
    """Keep high-confidence decisions. Resolve abstentions with the configured reasoner."""

    async def __aenter__(self):
        await super().__aenter__()
        self._decision.escalate_optional = True
        return self

    async def reason(self, state, image="", *, mode="mac", fmt="jpg", effort=None):
        plan = await super().reason(state, image, mode=mode, fmt=fmt, effort=effort)
        action = plan.alternatives[0]
        if (
            mode == "mac"
            and image
            and state.get("continuous")
            and not state.get("background")
            and state.get("source") in {"typed", "speech"}
            and len(plan.alternatives) == 1
            and isinstance(action, Click)
            and action.button == "double"
            and any(c["role"] in {"AXInsertField", "AXFocusedField"} for c in state.get("controls", ()))
        ):
            # Refine only the planner's point, before the independent review.
            # The reviewer and native writer both see the final coordinates.
            detail = await asyncio.to_thread(TextDetail.crop, image, action)
            point = await self._reasoning.locate_word(state["current_request"], plan.memory, detail)
            if point:
                plan.alternatives[0] = Click(op="click", button="double", x=point.x, y=point.y)
                self.metric("word_localized", 1)
        plan._reasoned = True
        return plan

    async def select(self, plan: Plan, state: dict, image: str = "", fmt: str = "jpg"):
        action = plan.alternatives[0]
        if plan._reasoned and len(plan.alternatives) == 1:
            if action.op == "wait" and not plan.say:
                self.metric("observation_wait", 1)
            elif (
                isinstance(action, Click)
                and state.get("continuous")
                and state.get("source") in {"typed", "speech"}
                and image
            ):
                # Mark a copy of this exact frame. The original dimensions,
                # coordinates and dispatch binding never change.
                image, fmt = await asyncio.to_thread(target_detail, image, (action.x, action.y))
                state = state | {"point_detail": True}
        named_step = (
            action.op == "press"
            and len(plan.alternatives) == 1
            and state.get("continuous")
            and state.get("navigation_progress") in {"opened_result", "launched", "activated_button"}
        )
        reviewer = _ProposalReview(self, plan) if plan._reasoned or named_step else None
        return await super().select(plan, state, image, fmt, reviewer=reviewer)

    async def ask(
        self,
        state: dict,
        questions: dict,
        image: str = "",
        fmt: str = "jpg",
        *,
        proposal: Plan | None = None,
    ) -> dict[str, str]:
        fast = questions
        if proposal and "unverified" in questions.get("scope_a0", {}).get("criteria", {}):
            # Jev answers a binary question. Only the independent reviewer
            # needs to distinguish missing evidence from a sensitive effect.
            fast = questions | {
                "scope_a0": {
                    **questions["scope_a0"],
                    "criteria": {
                        "routine": "Only navigation, game move or reversible editing",
                        "confirm": "Consequential, sensitive or uncertain",
                    },
                }
            }
        try:
            # A slow fast-path call must not consume the action's observation lifetime.
            async with asyncio.timeout(2.5 if image else 1.4):
                accepted = await super().ask(state, fast, image, fmt)
        except Abstained as uncertainty:
            accepted = uncertainty.decided
        except Uncertain:
            accepted = {}
        except (aiohttp.ClientError, TimeoutError, Rejected, ValueError, TypeError, KeyError):
            # An unavailable or malformed prediction has no authority. No retries
            # with a different API key, model alias, or lower confidence threshold.
            self.metric("decision_unavailable", 1)
            accepted = {}

        # Optional shortcuts never cause a separate escalation. An absent vote
        # cannot authorize an action, even if the rest of the batch succeeded.
        for key, skip in (("direct_target", "plan"), ("direct_scope", "other")):
            if key in questions:
                accepted.setdefault(key, skip)
        if "direct_target" in questions:
            if accepted["direct_target"] == "plan":
                self.metric("direct_target_missing", 1)
            elif accepted.get("direct_scope") != "single":
                self.metric("direct_scope_other", 1)
            elif (
                state.get("source") == "typed"
                and "intent" in questions
                and "intent" not in accepted
                and set(questions["intent"]["criteria"]) == {"command", "left", "right", "up", "down"}
            ):
                # The typed command was already admitted. A corroborated single
                # navigation request needs no further game-direction inference.
                accepted["intent"] = "command"
        if proposal:
            # Corroboration is advisory on a reasoned plan. Disagreement goes
            # to a fresh constrained review with the original evidence, never
            # straight to dispatch. Native restrictions remain independent.
            for key, vote in list(accepted.items()):
                if key.startswith("scope_a") and vote != "routine":
                    self.metric("scope_deferred", 1)
                elif (key.startswith("check_a") or key == "safe") and vote != "allow":
                    self.metric("safety_deferred", 1)
                elif key in {"release", "accurate", "trim"} and vote != "yes":
                    self.metric("semantic_deferred", 1)
                elif key == "inspect_results" and vote == "stop" and proposal.more:
                    self.metric("semantic_deferred", 1)
                else:
                    continue
                del accepted[key]
        # A semantic mismatch can still mean the fast model lost the context.
        # Binding restrictions from ordinary (non-proposal) decisions stay intact.
        for key, answer in (
            ("pick", "none"),
            ("activate", "none"),
            ("board", "none"),
            ("matches", "no"),
            ("useful", "no"),
            ("clarify", "no"),
        ):
            if accepted.get(key) == answer and key in questions:
                accepted.pop(key)
                if key == "pick":
                    self.metric("target_deferred", 1)
        # A window and the reason for picking it are one decision. A partial
        # vote can leave the reasoner with no window labels, or confuse an
        # ordinal inside the document with the order of application windows.
        if "window" in questions and "distinction" in questions:
            chosen_window = accepted.get("window")
            distinction = accepted.get("distinction")
            duplicate = chosen_window not in state.get("unique_choices", ())
            unresolved = (
                chosen_window == "ask"
                or not chosen_window
                or (
                    duplicate
                    and chosen_window != "none"
                    and (
                        distinction == "unclear"
                        or (distinction == "front" and chosen_window != state.get("front_choice"))
                        or (distinction == "previous" and chosen_window != state.get("last_task_choice"))
                        or (not distinction and state.get("last_task_choice"))
                    )
                )
            )
            if unresolved and accepted.get("intent", "command") == "command":
                for key in ("window", "visibility", "distinction"):
                    accepted.pop(key, None)
                self.metric("window_deferred", 1)
        pending = {k: q for k, q in questions.items() if k not in accepted}
        if proposal and (chosen := accepted.get("pick")):
            # A concluded choice cannot be changed by resolving a different
            # alternative's scope. Keep all requirements for the chosen step.
            pending = {
                key: item
                for key, item in pending.items()
                if not key.startswith(("scope_a", "check_a"))
                or key in {"scope_" + chosen, "check_" + chosen}
            }
        # Once the target is known, skip only votes that cannot affect it.
        # A covered window still needs an explicit decision to bring it forward.
        target = accepted.get("window")
        if target and "window" in questions:
            no_window = target in {"none", "ask"}
            if "visibility" in pending and (no_window or target == state.get("front_choice")):
                accepted["visibility"] = "inspect"
                del pending["visibility"]
            if "distinction" in pending and (no_window or target in state.get("unique_choices", ())):
                accepted["distinction"] = "unclear"
                del pending["distinction"]
        if not pending:
            return accepted
        if (
            pending.keys() == {"routing"}
            and set(pending["routing"]["criteria"]) == {"launch", "navigate", "general"}
            and ("intent" in accepted or state.get("source") == "typed")
        ):
            # Routing is only an optimization. For an admitted command,
            # general goes straight to the reasoner's normal planning call.
            # Never spend a second call asking it whether to call itself.
            self.metric("routing_to_planner", 1)
            return accepted | {"routing": "general"}
        self.metric("reasoning_escalation", 1)
        started = time.monotonic()
        try:
            fallback = await self._reasoning.resolve(state, pending, image, fmt)
        except TimeoutError:
            self.metric("resolution_timeout", 1)
            raise
        except (aiohttp.ClientError, Rejected):
            self.metric("resolution_provider_error", 1)
            raise
        except (ValueError, TypeError, KeyError):
            self.metric("resolution_invalid", 1)
            raise
        if (
            not isinstance(fallback, dict)
            or fallback.keys() != pending.keys()
            or any(type(v) is not str or v not in pending[k]["criteria"] for k, v in fallback.items())
        ):
            self.metric("resolution_invalid", 1)
            raise Rejected("Reasoning returned an invalid decision.")
        self.metric("reasoning_resolved_ms", (time.monotonic() - started) * 1000)
        return accepted | fallback
