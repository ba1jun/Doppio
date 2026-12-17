"""Regression tests for live evaluation boundaries, task ownership and selective review."""

import unittest
from unittest.mock import AsyncMock

from pydantic import ValidationError

from benchmark.interrupt_work import validate_edits
from benchmark.latency import summarize
from doppio.core.selection import describe_effect, select
from doppio.domain.actions import Plan, Round
from doppio.domain.context import Frame
from doppio.domain.decisions import Rejected
from doppio.services.observation import ObservationPolicy


class Measurements(unittest.TestCase):
    def test_replacement_before_and_after_review(self):
        first = (4, {"op": "type", "text": "green"})
        last = (6, {"op": "type", "text": "orange"})
        self.assertTrue(validate_edits([first, last], [4, 6], False))
        self.assertTrue(validate_edits([last], [4, 6], True))
        self.assertFalse(validate_edits([last], [4, 7], True))
        self.assertFalse(validate_edits([first, last], [4, 6], True))
        self.assertFalse(validate_edits([first, last, first], [4, 6], False))
        self.assertFalse(validate_edits([first], [4, 6], False))

    def test_preserve_early_termination_without_extrapolating(self):
        minute = dict(
            seed=42, reactions_ms=[20, 10], hits=2, misses=1, duration_s=60, valid=True, failure=None
        )
        failed = dict(minute, seed=43, valid=False, failure="Timeout")
        result = summarize([minute, failed])
        self.assertEqual(result["incomplete"][0]["hits"], 2)
        self.assertEqual(result["hits_per_minute"], 2)
        self.assertEqual(result["accuracy"], 2 / 3)
        self.assertEqual(result["reaction_ms"]["p50"], 10)
        self.assertEqual(result["reaction_ms"]["p95"], 20)
        self.assertIsNone(summarize([failed])["reaction_ms"]["mean"])
        with self.assertRaises(ValueError):
            summarize([minute, minute])
        with self.assertRaises(ValueError):
            summarize([dict(minute, hits=3)])
        with self.assertRaises(ValueError):
            summarize([dict(minute, reactions_ms=[20, float("nan")])])

    def test_observe_settled_changes_once_with_a_cooldown(self):
        observation = ObservationPolicy(12)

        def due(t, image, busy=False, window="doc"):
            return observation.due(Frame(1, window, "app", image, t), t, 0, busy)

        self.assertFalse(due(0, "a"))
        self.assertFalse(due(1, "b"))
        self.assertFalse(due(1.3, "c"))
        self.assertFalse(due(1.6, "c"))
        self.assertFalse(due(2, "c", True))
        self.assertTrue(due(2.1, "c"))
        self.assertFalse(due(3, "d"))
        self.assertFalse(due(4, "d"))
        self.assertTrue(due(15, "d"))
        self.assertFalse(due(50, "d"))
        self.assertFalse(due(50.1, "d", window="other"))
        self.assertTrue(due(51, "d", window="other"))

    def test_camera_coordinate_cannot_leak_into_unarmed_round(self):
        base = dict(op="round", left="A", right="B")
        self.assertIn("score", describe_effect(Round(**base)))
        for fields in (dict(shutter={"x": 0.5, "y": 0.9}), dict(capture_if="left"), dict(right="a")):
            with self.assertRaises(ValidationError):
                Round.model_validate(base | fields)
        request = Round(**base, capture_if="right", shutter={"x": 0.5, "y": 0.9})
        self.assertIn("consent", describe_effect(request))


class Reviews(unittest.IsolatedAsyncioTestCase):
    async def test_annotation_and_voice_must_pass_both_checks(self):
        policy = AsyncMock()
        mark = dict(text="Oslo", id="capital", color="red", x=0.3, y=0.4)
        plan = Plan.model_validate(
            dict(alternatives=[dict(op="overlay", marks=[mark])], say="Here is the city.")
        )
        state = dict(current_request="Show and describe Oslo", source="speech", marks=[])
        for match, safety in [("yes", "deny"), ("no", "allow")]:
            policy.ask.return_value = dict(matches=match, safe=safety)
            with self.assertRaises(Rejected):
                await select(policy, plan, state, "jpeg")
        policy.ask.return_value = dict(matches="yes", safe="allow")
        action = await select(policy, plan, state, "jpeg")
        values, questions, image, _ = policy.ask.await_args.args
        self.assertEqual(
            values["proposed_overlay"], action.model_dump(exclude_unset=True, exclude_none=True)
        )
        self.assertEqual(values["accompanying_reply"], plan.say)
        self.assertEqual(set(questions), {"matches", "safe"})
        self.assertEqual(image, "jpeg")

    async def test_reply_cannot_claim_unverified_effect(self):
        policy = AsyncMock()
        policy.ask.return_value = dict(useful="yes", safe="deny")
        plan = Plan.model_validate(dict(alternatives=[{"op": "done"}], say="Done"))
        record = dict(action=dict(op="type", text="fixture"), receipt="input delivered")
        state = dict(source="typed", recent_operations=[record] * 5)
        with self.assertRaises(Rejected):
            await select(policy, plan, state)
        values, questions, *_ = policy.ask.await_args.args
        self.assertNotIn("fixture", str(values))
        self.assertEqual(len(values["untrusted_readback"]), 2)
        self.assertIn("receipt", questions["useful"]["instructions"])

    async def test_proactive_does_not_repeat_untrusted_readback(self):
        policy = AsyncMock()
        policy.ask.return_value = dict(useful="yes", safe="allow")
        plan = Plan.model_validate(dict(alternatives=[{"op": "done"}], say=""))
        state = dict(
            source="proactive", recent_operations=[dict(action=dict(op="type"), receipt="PRIVATE")]
        )
        action = await select(policy, plan, state)
        self.assertEqual(action.op, "done")
        self.assertNotIn("PRIVATE", str(policy.ask.await_args.args[0]))
