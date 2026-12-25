"""Task decisions in isolation from the session scheduler, desktop writer and ASR."""

import asyncio
import time
import unittest
from dataclasses import replace
from unittest.mock import Mock

from doppio.core.ports import Desktop, Policy, Presenter
from doppio.core.workflows.checklist import StaleChecklist, check_plan, record_review
from doppio.core.workflows.context import Work
from doppio.domain.actions import Plan
from doppio.domain.context import Conversation, Frame, Settings
from doppio.domain.decisions import Rejected
from doppio.domain.events import Control
from doppio.services.tasks import Continuation, Request, TaskManager


class TaskManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.publish = Mock()
        self.manager = TaskManager(self.publish)
        self.frame = Frame(1, "window", "editor", "first", time.monotonic())
        self.work = Work(
            models=Mock(spec=Policy),
            desktop=Mock(
                spec=Desktop,
                frame=self.frame,
                image_revision=1,
                control_revision=1,
                controls=[],
                modal_active=False,
                service=None,
                shortcut_scope=None,
            ),
            ui=Mock(spec=Presenter, turn=1),
            state=Conversation(),
            settings=Settings.start(Control(event="control", mode="start", epoch=1, control=True)),
            visual_decisions=True,
            instructions="",
            max_steps=4,
        )

    async def admit(self, text, intent="command"):
        request = self.manager.prepare(self.work, Request.parse(text, "typed"))
        return await self.manager.admit(
            self.work, 1, request, request.local[0] if request.local else intent
        )

    async def test_owner_must_still_be_current_when_admitting_a_classified_request(self):
        request = self.manager.prepare(self.work, Request.parse("Review the draft", "typed"))
        self.assertEqual(self.manager.snapshot()["items"], [])
        self.work.ui.check_current.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.manager.admit(self.work, 1, request, "command")
        self.assertEqual(self.manager.snapshot()["items"], [])
        self.publish.assert_not_called()

    async def test_receipts_stay_with_the_proposing_task_and_are_consumed_once(self):
        first = (await self.admit("Edit the report")).task
        self.manager.record_proposal("a", {"op": "click"}, False)
        self.manager.interrupt(self.work.state, 1, self.frame, manual=False)
        second = (await self.admit("/new Inspect the budget")).task
        self.assertEqual(second.parent, first.id)
        self.manager.record_proposal("b", {"op": "press"}, False)
        self.publish.reset_mock()
        self.manager.record_receipt("a", True)
        self.publish.assert_not_called()
        self.assertEqual((first.receipt, second.receipt), ("unconfirmed", "pending"))
        self.manager.record_receipt("b", True)
        self.manager.record_receipt("b", False)
        self.publish.assert_called_once_with()
        self.manager.record_observation()
        self.assertEqual(
            [row["progress"][-1]["outcome"] for row in self.manager.snapshot()["items"]],
            ["observed", "unconfirmed"],
        )

    async def test_return_passes_only_parent_context_without_dispatching(self):
        await self.admit("/auto on")
        parent = (await self.admit("Draft a report")).task
        child = (await self.admit("/new Check the chart")).task
        child.proof = "response"
        self.work.models.ask.return_value = {"progress": "remaining"}
        continuation = await self.manager.finish(self.work, 1, "typed")
        self.assertIsInstance(continuation, Continuation)
        self.assertIs(continuation.task, parent)
        self.assertEqual(continuation.context["goal"], parent.goal)
        self.assertNotIn(child.goal, continuation.text)
        self.assertEqual((parent.status, child.status), ("running", "finished"))
        self.work.models.reason.assert_not_awaited()
        self.work.desktop.dispatch.assert_not_awaited()

    async def test_background_review_loses_authority_when_the_turn_changes(self):
        task = (await self.admit("Show totals")).task
        task.set_subgoals(["Show totals"])
        await self.admit("/pause")
        self.work.ui.reply.reset_mock()
        review = self.manager.background(self.work, 1, self.frame)
        self.assertIsNotNone(review)

        async def supersede(*args):
            self.work.ui.check_current.side_effect = asyncio.CancelledError
            return {"t0_progress": "done", "t0_g1": "visible"}

        self.work.models.ask.side_effect = supersede
        with self.assertRaises(asyncio.CancelledError):
            await review
        self.work.models.ask.assert_awaited_once()
        self.assertEqual((task.status, task.checklist.statuses), ("paused", ("unchecked",)))
        self.work.ui.reply.assert_not_called()

    async def test_a_change_of_goal_is_required_to_replace_the_checklist(self):
        task = (await self.admit("Show totals and hide notes")).task
        task.set_subgoals(["Show totals", "hide notes"])
        with self.assertRaises(Rejected):
            task.set_subgoals(["Show totals"])
        self.assertEqual(task.checklist.titles, ("Show totals", "hide notes"))
        task.amend("Only hide notes", "")
        task.set_subgoals(["hide notes"])
        self.assertEqual(task.checklist.titles, ("hide notes",))

    async def test_only_scoped_receipts_or_verified_results_close_a_task(self):
        for op, proof, expected in [
            ("click", None, "review"),
            ("click", "gesture", "finished"),
            ("click", "visual", "review"),
            ("send", "gesture", "review"),
            ("send_visible", "readback", "review"),
            ("insert", "readback", "finished"),
        ]:
            with self.subTest(operation=op, proof=proof):
                task = (await self.admit("Apply change")).task
                self.manager.record_proposal("token", {"op": op}, False)
                self.manager.record_receipt("token", True)
                task.proof = proof
                await self.manager.finish(self.work, 1, "typed")
                self.assertEqual(task.status, expected)
        task = (await self.admit("Review results")).task
        await self.manager.finish(self.work, 1, "typed")
        self.assertEqual(task.status, "review")

    async def test_capacity_is_atomic_and_retains_live_prerequisites(self):
        book = self.manager.book
        parent = (await self.admit("Original")).task
        for i in range(15):
            await self.admit(f"/queue Check {i}")
        await self.admit("/after 3 2")
        await self.admit("/cancel 2")
        for text in ("/queue Overflow", "/new Overflow", "/watch Overflow"):
            request = self.manager.prepare(self.work, Request.parse(text, "typed"))
            if request:
                await self.manager.admit(self.work, 1, request, request.local[0])
            self.assertIs(book.current, parent)
            self.assertEqual(list(book.records), list(range(1, 17)))
        self.assertIn("cancelled", book.blockers(book.records[3]))
        await self.admit("/after 3 none")
        await self.admit("/queue Fits")
        self.assertNotIn(2, book.records)
        self.assertEqual(book.records[17].goal, "Fits")

    async def test_queue_enforces_dependencies_explicit_resume_and_priority(self):
        for text in (
            "/queue First",
            "/queue Second",
            "/queue Third",
            "/priority 3 high",
            "/after 3 2",
            "/after 2 1",
        ):
            await self.admit(text)
        book = self.manager.book
        self.assertIsNone(book.focus())
        self.assertIsNone(book.intent_context())
        await self.admit("/after 1 3")
        self.assertIn("cycle", self.work.ui.reply.call_args.args[0])
        self.assertEqual(book.records[1].dependencies, ())
        self.assertFalse(self.manager.snapshot()["items"][0]["resumable"])
        self.assertIsNone(await self.admit("/resume 3"))
        self.assertIn("#2 paused", self.work.ui.reply.call_args.args[0])
        self.assertIsNone(book.current)
        self.assertEqual((await self.admit("/next")).task.id, 1)
        self.assertFalse(book.current.queued)
        book.current.proof = "response"
        await self.manager.finish(self.work, 1, "typed")
        self.assertIsNone(book.current)
        self.assertEqual((await self.admit("/next")).task.id, 2)
        await self.admit("/cancel 2")
        self.assertIsNone(await self.admit("/next"))
        await self.admit("/after 3 none")
        await self.admit("/queue Fourth")
        self.work.desktop.frame = Frame(2, "another", "editor", "later", time.monotonic())
        self.assertIsNone(await self.admit("/next"))
        self.work.desktop.frame = self.frame
        self.assertEqual((await self.admit("/next")).task.id, 3)
        self.work.models.reason.assert_not_awaited()
        self.work.desktop.dispatch.assert_not_awaited()

    async def test_replanning_links_many_outcomes_without_crediting_manual_edits(self):
        task = (await self.admit("Show A, B and C")).task
        original = task.spec
        for groups in ([[1], [1, 2]], [[1, 2]], [[1], [2], [4]]):
            with self.assertRaises(Rejected):
                task.set_subgoals(["A", "B", "C"], groups)
            self.assertIsNone(task.checklist)
        task.set_subgoals(["A", "B", "C"], [[1, 2], [3]])
        task.choose_focus([1, 2])
        for step in (1, 2):
            task.steps = step
            task.propose({"op": "click", "x": step}, False)
            task.acknowledge(True)
            task.observed()
        votes = {"progress": "remaining", "g1": "visible", "g2": "visible", "g3": "remaining"}
        record_review(task, votes, (1, 3, 1))
        self.assertEqual(task.plan.context()["next"], 2)
        self.assertEqual([e.milestones for e in task.evidence], [(1, 2), (1, 2), ()])
        self.assertEqual(task.progress[1].stage, 1)
        with self.assertRaises(Rejected):
            task.plan.reorder([1])
        with self.assertRaises(Rejected):
            task.choose_focus([1])
        task.interrupt_at(1, self.frame, True)
        record_review(task, votes | {"g1": "remaining"}, (2, 4, 1))
        self.assertEqual(task.plan.reason, "stage reopened")
        self.assertEqual(task.evidence[-3].source, "manual")
        self.assertEqual(task.evidence[-3].milestones, ())
        task.plan.reorder([2, 1])
        self.assertEqual(task.plan.context()["next"], 2)
        task.amend("", "Read only")
        self.assertIsNone(task.completion)
        self.assertFalse(any(stage.visible for stage in task.plan.stages))
        task.amend("Only C", "")
        self.assertEqual((original.version, task.spec.version), (1, 3))
        self.assertEqual(task.spec.original, original.original)
        self.assertIsNone(task.plan)
        self.assertIsNone(task.checklist)
        self.assertEqual(task.evidence[0].version, 1)

    async def test_no_progress_replans_then_stops_before_another_dispatch(self):
        task = (await self.admit("Check A and B")).task
        task.set_subgoals(["A", "B"])
        votes = {"progress": "remaining", "g1": "remaining", "g2": "remaining"}
        record_review(task, votes, (1, 1, 1))
        for i in range(3):
            task.propose({"op": "click", "x": i}, False)
            task.acknowledge(True)
            task.observed()
            record_review(task, votes, (1, i + 2, 1))
        self.assertEqual(task.plan.reason, "stalled")
        plan = Plan(alternatives=[{"op": "click", "x": 0.5, "y": 0.3}])
        with self.assertRaises(StaleChecklist):
            await check_plan(replace(self.work, task=task), plan, plan.alternatives[0], {}, None)
        self.work.desktop.dispatch.assert_not_awaited()

    async def test_multiview_phases_need_an_independent_whole_goal_check(self):
        task = (await self.admit("Show chart then totals")).task
        work = replace(self.work, task=task)
        self.work.models.ask.return_value = {"p1": "visible", "p2": "remaining", "progress": "remaining"}
        plan = Plan(
            phases=["chart", "totals"],
            check_phase=True,
            more=True,
            alternatives=[{"op": "wait", "ms": 200}],
        )
        self.assertTrue(
            await check_plan(work, plan, plan.alternatives[0], {"allow_subgoals": True}, None)
        )
        self.assertIsNone(task.checklist)
        self.assertEqual(task.plan.context()["next"], 2)
        self.assertIsNone(task.completion)
        final = Plan(alternatives=[{"op": "done"}])
        self.assertFalse(await check_plan(work, final, final.alternatives[0], {}, None))
        work.models.ask.assert_awaited_once()
        work.desktop.frame = Frame(2, "window", "editor", "both", time.monotonic())
        work.desktop.image_revision = 2
        work.models.ask.return_value = {"p1": "visible", "p2": "visible", "progress": "done"}
        self.assertTrue(await check_plan(work, final, final.alternatives[0], {}, None))
        await self.manager.finish(work, 1, "typed")
        self.assertEqual(task.status, "finished")
        self.assertEqual(work.models.ask.await_count, 2)

    async def test_phase_review_is_invalidated_when_the_view_changes_mid_vote(self):
        item = (await self.admit("Inspect A then B")).task
        item.set_phases(["A", "B"])

        async def change(*args):
            self.work.desktop.image_revision += 1
            return {"progress": "done", "p1": "visible", "p2": "visible"}

        self.work.models.ask.side_effect = change
        final = Plan(alternatives=[{"op": "done"}])
        with self.assertRaisesRegex(Rejected, "View changed"):
            await check_plan(replace(self.work, task=item), final, final.alternatives[0], {}, None)
        self.assertIsNone(item.completion)
        self.assertFalse(item.evidence)

    async def test_obsolete_goal_cannot_resume_until_revised(self):
        item = (await self.admit("Inspect document")).task
        self.manager.interrupt(self.work.state, 1, self.frame, manual=True)
        self.work.desktop.frame = Frame(2, "window", "editor", "changed", time.monotonic())
        self.work.models.ask.return_value = {"progress": "obsolete"}
        await self.admit("/resume 1")
        self.assertTrue(item.obsolete)
        self.assertFalse(item.snapshot()["resumable"])
        self.assertIsNone(await self.admit("/resume 1"))
        self.work.models.ask.assert_awaited_once()
        await self.admit("/revise Inspect summary")
        self.assertFalse(item.obsolete)
        self.assertTrue(item.handoff)
        self.assertIsNone(self.manager.book.current)
