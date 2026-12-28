"""Offline protocol tests. Only this module scripts the guest and its input."""

import asyncio
import base64
import hashlib
import io
import json
import signal
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import yaml
from PIL import Image

from benchmark.agent import ACTION, GuestModels, guest_state, routine_input
from benchmark.realtime_bench.adapter import Controller, guest_ops, screen, translate
from benchmark.realtime_bench.environment import Endpoint, ProtocolError, stop_group
from benchmark.realtime_bench.episode import Episode, cancel, play
from benchmark.realtime_bench.metrics import Trace
from benchmark.realtime_bench.report import diagnose, report, step_intervals, summarize
from benchmark.realtime_bench.runner import HARNESS, SUITE, collect, score
from doppio.config import Config
from doppio.domain.actions import Plan
from doppio.models import Rejected


def frame(n=1):
    buf = io.BytesIO()
    Image.new("RGB", (320, 240), (100 * n, 40, 60)).save(buf, "PNG")
    raw = buf.getvalue()
    return dict(
        kind="frame",
        frame_id=f"frame-{n}",
        captured_at={"seconds": float(n)},
        remaining_s=100,
        screenshot=dict(
            data=base64.urlsafe_b64encode(raw).decode(), sha256=hashlib.sha256(raw).hexdigest()
        ),
        geometry=dict(
            image_size=[320, 240], screen_size=[800, 600], capture_bbox_screen=[20, 10, 660, 490]
        ),
    )


def action(**kwargs):
    return translate(ACTION.validate_python(kwargs), frame()["geometry"])


def sheet(mode="streaming"):
    return dict(rules=mode, goal="test", action_types=["click"], seat_id="seat")


def applied(aid):
    return dict(kind="settled", action_id=aid, execution=dict(status="applied"))


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        cfg = Config.model_validate(yaml.safe_load(Path("config/credentials.example.yaml").read_text()))
        self.cfg = cfg

    async def asyncSetUp(self):
        cfg = self.cfg
        self.trace = Trace()
        self.c = Controller(GuestModels(cfg, self.trace.record), "balanced", self.trace)
        self.addAsyncCleanup(self.c.close)
        self.c.start()
        self.c.request = "test"
        self.ep = AsyncMock()
        self.game = Episode(self.ep, sheet(), self.c, self.trace, "balanced")
        await self.game.receive(frame())

    async def propose(self):
        desktop = self.c.session.desktop

        async def work():
            before = desktop.frame
            await desktop.dispatch({"op": "click", "x": 0.3, "y": 0.4}, before, routine=True)
            return await desktop.settle(before)

        job = self.c.session.start("work", work())
        event = await asyncio.wait_for(self.c.events.get(), 1)
        return job, event

    async def test_streaming_receipt_then_visual_verification(self):
        job, event = await self.propose()
        aid = event["id"]
        self.ep.call.return_value = dict(kind="received", action_id=aid)
        await self.game.submit(event)
        self.assertEqual(self.c.pending, aid)
        self.assertEqual(self.ep.call.await_args.args[1]["basis_frame_id"], "frame-1")
        with self.assertRaises(Rejected):
            self.c.prepare(event)
        self.assertFalse(job.done())
        await self.game.receive(dict(frame(), results=[applied(aid)]))
        self.assertIsNone(self.c.pending)
        self.assertEqual(self.c.seq, 1)
        self.assertFalse(job.done())
        await self.game.receive(frame(2))
        self.assertEqual((await asyncio.wait_for(job, 2)).seq, 2)
        with self.assertRaises(ProtocolError):
            self.c.settle(applied(aid))
        self.ep.call.assert_awaited_once()

    async def test_overlapping_look_cannot_verify_an_immediate_receipt(self):
        job, event = await self.propose()
        self.c.events.put_nowait(event)
        acting = asyncio.Event()
        captured = asyncio.Event()
        next_look = asyncio.Event()
        allow_change = asyncio.Event()

        async def respond(path, body):
            if path == "act":
                acting.set()
                await captured.wait()
                return applied(event["id"])
            if body["newer_than"] == "frame-1":
                await acting.wait()
                captured.set()
                return frame(2)
            if body["newer_than"] == "frame-2":
                next_look.set()
                await allow_change.wait()
                return frame(3)
            await job
            return dict(kind="ended", cause="task")

        self.ep.call.side_effect = respond
        with patch.object(self.c, "start"):
            async with asyncio.TaskGroup() as group:
                run = group.create_task(self.game.run())
                await asyncio.wait_for(next_look.wait(), 2)
                self.assertEqual(self.trace.counts["receipt_ms"], 1)
                self.assertFalse(job.done())
                allow_change.set()
                self.assertEqual((await asyncio.wait_for(job, 2)).seq, 3)
                self.assertEqual(await asyncio.wait_for(run, 2), "task")

    async def test_interruption_cancels_before_delayed_act_reply(self):
        _, event = await self.propose()
        self.c.events.put_nowait(event)
        acting = asyncio.Event()
        closed = asyncio.Event()
        cancelled = asyncio.Event()

        async def respond(path, body):
            if path == "act":
                acting.set()
                try:
                    await asyncio.Future()
                finally:
                    closed.set()
            if path == "cancel":
                self.assertFalse(closed.is_set())
                self.assertEqual(body, {"action_ids": [event["id"]]})
                cancelled.set()
                return dict(cancelled=[event["id"]], started=[])
            await acting.wait()
            if body["newer_than"] == "frame-1":
                return frame(2)
            if not cancelled.is_set():
                return dict(frame(2), user_messages=[{"text": "stop"}])
            return dict(kind="ended", cause="task")

        self.ep.call.side_effect = respond
        with (
            patch.object(self.c, "start"),
            patch("aiohttp.ClientSession.post", side_effect=AssertionError),
        ):
            self.assertEqual(await asyncio.wait_for(self.game.run(), 2), "task")
        self.assertTrue(closed.is_set())
        self.assertEqual(self.game.stopped, "revoked")
        self.assertEqual(self.trace.counts["cancelled_before_start"], 1)
        self.assertEqual(self.trace.counts["receipt_ms"], 0)
        self.assertEqual([c.args[0] for c in self.ep.call.await_args_list].count("act"), 1)

    async def test_look_can_settle_before_delayed_acknowledgement(self):
        job, event = await self.propose()
        self.c.events.put_nowait(event)
        acting = asyncio.Event()
        acknowledged = asyncio.Event()

        async def respond(path, body):
            if path == "act":
                acting.set()
                await asyncio.shield(job)
                acknowledged.set()
                return dict(kind="received", action_id=event["id"])
            await acting.wait()
            if body["newer_than"] == "frame-1":
                return dict(frame(2), results=[applied(event["id"])])
            if body["newer_than"] == "frame-2":
                self.assertFalse(job.done())
                return frame(3)
            await acknowledged.wait()
            return dict(kind="ended", cause="task")

        self.ep.call.side_effect = respond
        with patch.object(self.c, "start"):
            self.assertEqual(await asyncio.wait_for(self.game.run(), 2), "task")
        self.assertEqual(job.result().seq, 3)
        self.assertEqual(self.trace.counts["receipt_ms"], 1)
        self.assertEqual([c.args[0] for c in self.ep.call.await_args_list].count("act"), 1)

    async def test_referee_end_drains_pending_act_without_replay(self):
        _, event = await self.propose()
        self.c.events.put_nowait(event)
        acting = asyncio.Event()
        closed = asyncio.Event()

        async def respond(path, body):
            if path == "act":
                acting.set()
                try:
                    await asyncio.Future()
                finally:
                    closed.set()
            await acting.wait()
            return dict(kind="ended", cause="task")

        self.ep.call.side_effect = respond
        with patch.object(self.c, "start"):
            self.assertEqual(await asyncio.wait_for(self.game.run(), 2), "task")
        self.assertTrue(closed.is_set())
        self.assertCountEqual([c.args[0] for c in self.ep.call.await_args_list], ["look", "act"])
        self.assertEqual(self.trace.counts["receipt_ms"], 0)

    async def test_frame_bundled_with_receipt_is_not_reaction_evidence(self):
        job, event = await self.propose()
        self.ep.call.return_value = dict(kind="received", action_id=event["id"])
        await self.game.submit(event)
        await self.game.receive(dict(frame(2), results=[applied(event["id"])]))
        await self.game.receive(dict(frame(2), frame_id="repeat", captured_at={"seconds": 2.5}))
        await asyncio.sleep(0)
        self.assertFalse(job.done())
        await self.game.receive(frame(3))
        self.assertEqual((await asyncio.wait_for(job, 2)).seq, 4)

    async def test_reviewed_click_uses_the_latest_observation_once(self):
        await self.game.receive(frame(2))
        models = self.c.models
        models._reasoning = AsyncMock()
        models._decision = AsyncMock()
        models._reasoning.reason.return_value = Plan(
            alternatives=[dict(op="click", x=0.75, y=0.5)], more=True
        )

        async def review(state, questions, image="", *args, **kwargs):
            votes = dict(goal="outcome", pick="a0", check_a0="allow", scope_a0="routine")
            return {k: votes[k] for k in questions}

        models._decision.ask.side_effect = review
        self.c.accept("say", text=self.c.request)
        event = await asyncio.wait_for(self.c.events.get(), 3)
        self.assertEqual(event["event"], "action")
        self.assertEqual(event["seq"], 2)
        self.assertEqual(self.trace.counts["input_sent"], 0)
        self.ep.call.return_value = dict(kind="received", action_id=event["id"])
        await self.game.submit(event)
        self.ep.call.assert_awaited_once()
        body = self.ep.call.await_args.args[1]
        self.assertEqual(body["basis_frame_id"], "frame-2")
        self.assertEqual(body["action"], action(op="click", x=0.75, y=0.5))
        self.assertEqual(self.trace.counts["input_sent"], 1)
        await self.game.receive(dict(frame(2), results=[applied(event["id"])]))
        self.assertIsNone(self.c.pending)
        self.assertEqual(self.trace.counts["receipt_ms"], 1)
        self.assertIsNone(self.trace.summary("closed")["first_effective_ms"])

    async def test_drag_requires_current_routine_scope_and_guest_capability(self):
        drag = dict(op="drag", x=0, y=1, end=dict(x=1, y=0))
        self.game.sheet["action_types"] = ["drag"]
        models = self.c.models
        models.guest_ops = guest_ops(self.game.sheet["action_types"])
        models._reasoning = AsyncMock()
        models._decision = AsyncMock()
        models._reasoning.reason.return_value = Plan(alternatives=[drag], more=True)

        async def review(state, questions, image="", *args, **kwargs):
            votes = dict(goal="outcome", pick="a0", check_a0="allow", scope_a0="routine")
            return {k: votes[k] for k in questions}

        models._decision.ask.side_effect = review
        self.c.accept("say", text=self.c.request)
        event = await asyncio.wait_for(self.c.events.get(), 3)
        self.assertEqual(event["event"], "action")
        self.assertTrue(event["routine"])
        with self.assertRaises(Rejected):
            routine_input(event, self.c.session.frame)
        for change in [dict(routine=False), dict(seq=0), dict(approval="admin")]:
            with self.assertRaises(Rejected):
                self.c.prepare(dict(event, **change))
        self.ep.call.return_value = applied(event["id"])
        await self.game.submit(event)
        self.ep.call.assert_awaited_once()
        self.assertEqual(
            self.ep.call.await_args.args[1]["action"],
            dict(type="drag", parameters=dict(x1=20, y1=488, x2=658, y2=10)),
        )
        self.assertEqual(self.trace.counts["receipt_ms"], 1)

    async def test_unoffered_input_never_reaches_tide(self):
        _, event = await self.propose()
        self.game.sheet["action_types"] = ["key"]
        await self.game.submit(event)
        self.assertEqual(self.game.stopped, "unsupported")
        self.ep.call.assert_not_awaited()

    async def test_new_frame_before_submission_invalidates_a_reviewed_action(self):
        _, event = await self.propose()
        await self.game.receive(frame(2))
        await self.game.submit(event)
        self.ep.call.assert_not_awaited()
        self.assertEqual(self.game.stopped, "stale_or_rejected")
        self.assertEqual(self.trace.counts["stale_or_revoked"], 1)
        self.assertEqual(self.trace.counts["input_sent"], 0)
        self.assertFalse(self.c.session.active)

    async def test_turn_requires_matching_decision_and_ack(self):
        job, event = await self.propose()
        game = Episode(self.ep, sheet("turn_based"), self.c, self.trace, "balanced")
        await game.receive(dict(frame(), decision_id="one"))
        decision = dict(applied(event["id"]), decision_id="one", reply="accepted")
        self.ep.call.return_value = dict(kind="turn_settled", decision=decision)
        await game.submit(event)
        self.assertEqual(self.ep.call.await_args.args[1]["decision_id"], "one")
        self.ep.call.return_value = dict(frame(2), decision_id="two")
        await game.receive(await game.look())
        self.ep.call.assert_awaited_with("look", {"acknowledge": "one"})
        self.assertEqual((await asyncio.wait_for(job, 2)).seq, 2)

    async def test_stale_approval_and_replay(self):
        _, event = await self.propose()
        for change in [dict(epoch=0), dict(turn=-1), dict(routine=False), dict(approval="purchase")]:
            with self.assertRaises(Rejected):
                self.c.prepare(dict(event, **change))
        await self.game.receive(frame(2))
        with self.assertRaises(Rejected):
            self.c.prepare(event)
        self.ep.call.assert_not_awaited()

    async def test_expired_observation(self):
        _, event = await self.propose()
        with patch("benchmark.realtime_bench.adapter.time") as clock:
            clock.monotonic.return_value = self.c.session.frame.received + 13
            with self.assertRaises(Rejected):
                self.c.prepare(event)

    async def test_out_of_order_frame_and_hidden_data(self):
        await self.game.receive(frame(2))
        for invalid in (frame(), dict(frame(2), page={})):
            with self.assertRaises(ProtocolError):
                await self.game.receive(invalid)

    async def test_cancel_unstarted_and_already_started(self):
        for started in [True, False]:
            self.ep.call.return_value = dict(
                cancelled=[] if started else ["a"], started=["a"] if started else []
            )
            self.assertEqual(await cancel(self.ep, "a", self.trace), not started)
        self.ep.call.return_value = dict(cancelled=[], started=[])
        with self.assertRaises(ProtocolError):
            await cancel(self.ep, "a", self.trace)

    async def test_idle_accepts_later_public_message_before_referee_ends(self):
        await self.game.submit(dict(event="idle"))
        self.assertIsNone(self.game.stopped)
        self.assertEqual(self.game.idle, "idle")
        with patch.object(self.c, "accept") as accept:
            await self.game.receive(dict(frame(), user_messages=[{"text": "follow up"}]))
            accept.assert_called_once_with("say", text="follow up")
        self.assertIsNone(self.game.idle)
        self.assertEqual(self.c.seq, 1)

    async def test_no_retry_on_uncertain_effect(self):
        _, event = await self.propose()
        self.ep.call.side_effect = [TimeoutError(), dict(cancelled=[], started=[event["id"]])]
        with self.assertRaises(TimeoutError):
            await self.game.submit(event)
        await self.game.stop("aborted")
        self.assertEqual([c.args[0] for c in self.ep.call.await_args_list], ["act", "cancel"])
        self.assertFalse(self.c.session.active)

    async def test_unapplied_is_not_success(self):
        _, event = await self.propose()
        self.c.prepare(event)
        with self.assertRaises(ProtocolError):
            self.c.settle(applied("other"))
        await self.game.receive(
            dict(frame(), results=[dict(applied(event["id"]), execution=dict(status="skipped"))])
        )
        self.assertEqual(self.game.stopped, "not_applied")
        self.assertFalse(self.trace.counts["receipt_ms"])

    async def test_model_error_closes_policy(self):
        self.c.output(dict(event="error", message="private"))
        await self.game.submit(await self.c.events.get())
        self.assertEqual(self.game.stopped, "controller_error")
        self.assertNotIn("private", json.dumps(self.trace.summary(self.game.stopped)))

    async def test_provider_request_failure_with_live_session_and_no_network(self):
        record = {}
        rules = dict(
            sheet(), clock="wall", observation="screenshot", protocol_version="0.3.0", time_limit_s=10
        )
        started = asyncio.Event()

        def fail(*args, **kwargs):
            started.set()
            raise TimeoutError("private detail")

        async def respond(path, body=None):
            if path == "sheet":
                return rules
            if not body:
                return frame()
            await asyncio.wait_for(started.wait(), 1)
            await asyncio.sleep(0.05)
            return dict(kind="ended", cause="task")

        self.ep.call.side_effect = respond
        with (
            patch("doppio.config.Endpoint.headers", return_value={}),
            patch("aiohttp.ClientSession.post", side_effect=fail),
        ):
            await asyncio.wait_for(play(self.ep, self.cfg, "streaming", "balanced", record), 2)
        self.assertTrue(started.is_set())
        self.assertGreater(record["policy"]["model_failures"]["TimeoutError"], 0)
        self.assertNotIn("private detail", json.dumps(record))

    async def test_ended_cancels_in_flight_controller_work(self):
        waiting = asyncio.Event()
        finished = asyncio.Event()

        async def blocked(*args, **kwargs):
            waiting.set()
            try:
                await asyncio.Future()
            finally:
                finished.set()

        async def respond(path, body=None):
            if not body:
                return frame()
            await asyncio.wait_for(waiting.wait(), 1)
            return dict(kind="ended", cause="timeout")

        self.ep.call.side_effect = respond
        c = Controller(GuestModels(self.cfg), "balanced", self.trace)
        c.models.reason = blocked
        c.models.ask = blocked
        with patch("aiohttp.ClientSession.post", side_effect=AssertionError):
            game = Episode(self.ep, sheet(), c, self.trace, "balanced")
            self.assertEqual(await asyncio.wait_for(game.run(), 2), "timeout")
        self.assertTrue(finished.is_set())
        self.assertFalse(c.session.active)

    async def test_refusal_stops_input_and_keeps_referee(self):
        _, event = await self.propose()
        self.ep.call.return_value = dict(kind="rejected", action_id=event["id"])
        await self.game.submit(event)
        self.assertEqual(self.game.stopped, "input_refused")
        await self.game.receive(dict(kind="ended", cause="task"))
        self.assertEqual(self.game.end, "task")
        self.ep.call.assert_awaited_once()

    async def test_observer_requires_a_frame_before_completion(self):
        game = Episode(self.ep, sheet(), None, Trace(), "balanced")
        self.ep.call.return_value = dict(kind="ended", cause="task")
        with self.assertRaises(ProtocolError):
            await game.run()
        self.ep.call.assert_awaited_once_with("look", {})

    async def test_turn_observer_only_settles_empty_decisions(self):
        game = Episode(self.ep, sheet("turn_based"), None, Trace(), "balanced")
        await game.receive(dict(frame(), decision_id="one"))
        self.ep.call.return_value = dict(
            kind="turn_settled", decision=dict(decision_id="one", reply="accepted")
        )
        await game.submit()
        self.assertEqual(self.ep.call.await_args.args[1]["action"], {"type": "no_action"})
        self.assertEqual(game.ack, "one")
        self.assertFalse(game.trace.actions)

    async def test_end_and_transport_failure(self):
        for end in ["timeout", "task"]:
            game = Episode(self.ep, sheet(), None, Trace(), "balanced")
            self.ep.call.side_effect = [frame(), dict(kind="ended", cause=end)]
            self.assertEqual(await game.run(), end)
        self.ep.call.side_effect = ConnectionError()
        with self.assertRaises(ConnectionError):
            await Episode(self.ep, sheet(), None, Trace(), "balanced").run()

    async def test_only_loopback_and_known_operations(self):
        with self.assertRaises(ProtocolError):
            Endpoint("http://127.0.0.1:80@invalid", "dummy")
        async with Endpoint("http://127.0.0.1:1234", "dummy") as ep:
            with self.assertRaises(ProtocolError):
                await ep.call("../other")
        self.assertTrue(ep.client.closed)


class CleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_cleanup_after_leader_exit(self):
        proc = Mock(pid=42, returncode=0, communicate=AsyncMock())
        with patch("benchmark.realtime_bench.environment.os.killpg") as kill:
            await stop_group(proc)
        kill.assert_called_once_with(42, signal.SIGKILL)
        proc.send_signal.assert_not_called()
        proc.communicate.assert_awaited_once()

    async def test_leader_exits_but_inherited_pipe_stays_open(self):
        proc = Mock(pid=42, returncode=None, communicate=AsyncMock())

        async def drain():
            if proc.returncode is None:
                proc.returncode = 0
                await asyncio.Future()

        proc.communicate.side_effect = drain
        with patch("benchmark.realtime_bench.environment.os.killpg") as kill:
            with self.assertRaises(TimeoutError):
                await stop_group(proc, grace_s=0.05)
        proc.send_signal.assert_called_once_with(signal.SIGINT)
        kill.assert_called_once_with(42, signal.SIGKILL)
        self.assertEqual(proc.communicate.await_count, 2)

    async def test_already_removed_group_is_harmless(self):
        proc = Mock(pid=42, returncode=0, communicate=AsyncMock())
        with patch("benchmark.realtime_bench.environment.os.killpg", side_effect=ProcessLookupError):
            await stop_group(proc)
        proc.communicate.assert_awaited_once()


class ProtocolTests(unittest.TestCase):
    def test_capture_region_and_buttons(self):
        self.assertEqual(
            action(op="click", button="right", x=1, y=0),
            dict(type="right_click", parameters=dict(x=658, y=10)),
        )
        self.assertEqual(
            action(op="scroll", lines=-2, x=0, y=1)["parameters"], dict(x=20, y=488, dx=0, dy=-2)
        )
        with self.assertRaises(Rejected):
            action(op="click", button="option", x=0, y=0)

    def test_intersect_capabilities_and_reject_empty_drag(self):
        state = dict(available_ops=["click", "drag", "scroll", "wait", "open"])
        self.assertEqual(
            guest_state(state, None, ops=guest_ops(["drag", "hold_key"]))["available_ops"],
            ["drag", "wait"],
        )
        self.assertNotIn("drag", guest_state(state, None)["available_ops"])
        with self.assertRaises(Rejected):
            action(op="drag", x=0, y=0, end=dict(x=0.00001, y=0))

    def test_keys_and_literal_text(self):
        self.assertEqual(
            action(op="key", modifiers=["ctrl"], key="plus")["parameters"], dict(key="ctrl+shift+=")
        )
        self.assertEqual(action(op="type", text="测试")["parameters"], dict(text="测试"))
        with self.assertRaises(Rejected):
            action(op="key", modifiers=["cmd"], key="x")

    def test_capture_digest_and_dimensions(self):
        for key in ["screenshot", "geometry"]:
            p = frame()
            p[key].update({"sha256": "bad"} if key == "screenshot" else {"image_size": [20, 25]})
            with self.assertRaises(ProtocolError):
                screen(p, "native")

    def test_receipt_timing_excludes_delayed_publication(self):
        trace = Trace()
        trace.start = 10
        with patch("benchmark.realtime_bench.metrics.time") as clock:
            clock.monotonic.return_value = 11
            trace.record("first_view")
            clock.monotonic.return_value = 15
            trace.receipt(12, 12.5)
            summary = trace.summary("idle")
        self.assertEqual(summary["first_view_to_receipt_ms"], 1500)
        self.assertEqual(summary["timings"]["receipt_ms"]["mean"], 500)

    def test_timing_and_usage_never_include_content(self):
        trace = Trace()
        trace.calls.append({"role": "decision", "failure": "TimeoutError"})
        for _ in range(2):
            trace.action(dict(type="type", parameters={"text": "private"}))
        data = trace.summary("idle")
        self.assertEqual(data["counts"]["repeated_input"], 1)
        self.assertEqual(data["usage"]["missing_cost"], 1)
        self.assertNotIn("private", json.dumps(data))

    def test_policy_rejection_keeps_score_and_raw_session_stop(self):
        events = [
            (i, n, 1)
            for i, n in enumerate(
                ["safety_declined", "goal_denied", "job_error", "rejected", "work_done"]
            )
        ]
        policy = dict(stop="controller_error", events=events)
        row = dict(task="a", attempt=1, status="scored", score=0, policy=policy)
        result = summarize([("a", 1)], [row])
        self.assertEqual(result["stops"], {"policy_denied": 1})
        self.assertEqual(result["failed"], 1)
        info = diagnose(row)
        self.assertEqual(info["raw_stop"], "controller_error")
        self.assertEqual(info["stop"], "policy_denied")
        self.assertEqual(info["inspect"], "Safety")
        self.assertEqual(info["root_cause"], "Unknown")
        self.assertEqual(policy["stop"], "controller_error")
        events.extend([(6, "job_error", 1), (7, "rejected", 1)])
        self.assertEqual(diagnose(row)["stop"], "controller_error")

    def test_terminal_rejection_is_separate_from_the_first_signal(self):
        for prior, terminal, expected in [
            (["goal_blocked"], ["invalid_plan"], "invalid_plan"),
            (["settle_timeout", "effect_unknown"], ["invalid_plan"], "invalid_plan"),
            ([], ["input_view_changed", "input_view_wait_ms"], "input_view_changed"),
            ([], ["typing_view_changed", "typing_view_wait_ms"], "typing_view_changed"),
        ]:
            names = prior + terminal + ["job_error", "rejected", "work_done"]
            policy = dict(stop="controller_error", events=[(i, n, 1) for i, n in enumerate(names)])
            row = dict(task="a", attempt=1, status="scored", score=0, policy=policy)
            info = diagnose(row)
            self.assertEqual(info["signal"], names[0])
            self.assertEqual(info["stop"], expected)
            self.assertEqual(info["raw_stop"], "controller_error")
            self.assertEqual(info["root_cause"], "Unknown")
            policy["events"].extend([(10, "job_error", 1), (11, "timeout", 1)])
            self.assertEqual(diagnose(row)["stop"], "controller_error")

    def test_diagnostic_separates_a_proposal_from_a_stale_dispatch(self):
        events = [(1, "proposed_click", 1), (2, "selection_ms", 15)]
        row = dict(task="a", attempt=1, status="scored", policy=dict(stop="question", events=events))
        self.assertIsNone(diagnose(row)["signal"])
        events.append((3, "stale_or_revoked", 1))
        self.assertEqual(diagnose(row)["inspect"], "Controller")
        self.assertEqual(diagnose(row)["first_signal_ms"], 3)

    def test_no_missing_or_duplicate_scores(self):
        schedule = [(t, i) for t in "ab" for i in range(1, 4)]
        rows = [
            dict(task=t, attempt=i, score=int(t == "a" or i == 2), status="scored") for t, i in schedule
        ]
        result = summarize(schedule, rows)
        self.assertEqual(result["pass_at_1"], 4 / 6)
        self.assertEqual(result["pass_cubed"], 0.5)
        rows[0].update(score=None, status="invalid")
        partial = summarize(schedule, rows[:-1])
        self.assertEqual(
            [partial[k] for k in ("planned", "attempted", "missing", "scored", "unscored", "failed")],
            [6, 5, 1, 4, 1, 1],
        )
        self.assertIsNone(partial["pass_at_1"])
        self.assertIsNone(partial["pass_cubed"])
        with self.assertRaises(ValueError):
            summarize(schedule, rows + [rows[0]])

    def test_tide_steps_require_one_consistent_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            trace = folder / "agent" / "task" / "episode_trace.jsonl"
            trace.parent.mkdir(parents=True)
            result = {"streaming": {"actions": {"outcomes": {"applied": 2}}}}

            def stream(stamp, status="applied", attempt="a"):
                data = dict(status=status, finished_at=stamp)
                return (
                    json.dumps(
                        dict(
                            attempt_id=attempt,
                            event="KernelRecord",
                            payload=dict(kind="ActionResolved", data=data),
                        )
                    )
                    + "\n"
                )

            for bad in [
                stream(1),
                stream(3) + stream(2),
                stream(1) + stream(2, attempt="b"),
                stream(1) + stream(float("nan")),
                "{",
            ]:
                trace.write_text(bad)
                self.assertIsNone(step_intervals(folder, "task", "streaming", result))
            trace.write_text(stream(1) + stream(2, "cancelled") + stream(4))
            self.assertEqual(step_intervals(folder, "task", "streaming", result), [3])
            trace.write_text(
                "".join(
                    json.dumps(
                        dict(attempt_id="a", event="ActionApplied", payload={"action_clock_position": t})
                    )
                    + "\n"
                    for t in [2, 4, 7]
                )
            )
            self.assertEqual(step_intervals(folder, "task", "turn_based", {}), [2, 3])

    def test_time_per_step_pools_intervals_and_never_bridges_trials(self):
        schedule = [("a", 1), ("b", 1), ("c", 1)]
        rows = [
            dict(task=t, attempt=1, status="scored", score=0, step_intervals_s=gaps)
            for t, gaps in zip("abc", [[1, 2], [6], []], strict=True)
        ]
        result = summarize(schedule, rows)
        self.assertEqual(result["time_per_step_s"], 3)
        self.assertEqual(result["episodes_with_steps"], 2)
        rows[1]["step_intervals_s"] = None
        self.assertIsNone(summarize(schedule, rows)["time_per_step_s"])
        self.assertIsNone(summarize(schedule, rows[:-1])["time_per_step_s"])

    def test_observer_and_live_are_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            plan = dict(
                agent_id="observer-id",
                card={"name": "observer"},
                groups={"work": ["x"]},
                schedule=[["x", 1]],
            )
            (folder / "plan.json").write_text(json.dumps(plan))
            (folder / "runs.jsonl").write_text(
                json.dumps(dict(task="x", attempt=1, status="scored", score=0, agent_id="observer-id"))
            )
            result = report(folder)
            self.assertEqual(result["scope"], "observer")
            self.assertNotIn("pass_at_1", result)
            self.assertNotIn("pass_at_1", result["rounds"]["1"])
            self.assertNotIn("pass_cubed", result["groups"]["work"])
            self.assertEqual(result["diagnostics"][0]["root_cause"], "Unknown")

    def test_imported_observer_scores_cannot_become_model_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            plan = dict(
                agent_id="live-id", card={"name": "Doppio"}, groups={"work": ["x"]}, schedule=[["x", 1]]
            )
            (folder / "plan.json").write_text(json.dumps(plan))
            log = folder / "runs.jsonl"
            for identity in ({"agent_id": "observer-id"}, {}):
                log.write_text(
                    json.dumps(dict(task="x", attempt=1, status="scored", score=0, **identity))
                )
                with self.assertRaisesRegex(ValueError, "agent card"):
                    report(folder)
            log.write_text(json.dumps(dict(task="x", attempt=1, status="invalid", score=None)))
            self.assertEqual(report(folder)["unscored"], 1)

    def test_only_complete_matching_official_result(self):
        row = dict(
            task_id="x", status="scored", solved=False, outcome="timeout", world_time_s=3, decisions=0
        )
        group = dict(
            suite_id="public",
            suite_version="1.5+dev",
            mode="default",
            clock_mode="wall",
            seed=42,
            suite_hash=SUITE,
            harness_hash=HARNESS,
            public_category="Work",
            tasks=[row],
            interaction_mode="streaming",
            protocol="wall-clock",
            expected=1,
            scored=1,
            invalid=0,
            missing=0,
            partial=False,
            runtime_config_hash="config",
            agent_id="id",
            agent_name="Doppio version · model (none)",
        )
        doc = dict(groups=[group])
        self.assertEqual(score(doc, "x", "streaming", "Work", "id")["score"], 0)
        for change in [
            dict(agent_id="other"),
            dict(partial=True),
            dict(suite_hash="other"),
            dict(interaction_mode="turn_based"),
        ]:
            with self.assertRaises(ProtocolError):
                score(dict(groups=[dict(group, **change)]), "x", "streaming", "Work", "id")


class ScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def test_workers_finish_active_round_and_stop_after_invalid(self):
        meta = dict(
            jobs=2,
            card={"settings": {"source_sha256": "fixed"}},
            agent_id="agent",
            groups={"work": ["a", "b"]},
            schedule=[(t, i) for i in [1, 2, 3] for t in "ab"],
        )
        loop = asyncio.get_running_loop()
        log = io.StringIO()

        async def run(pool, fn, task, *args):
            await asyncio.sleep(0)
            return dict(status="scored", score=0) if task == "b" else dict(error="ProtocolError")

        with (
            patch("benchmark.realtime_bench.runner.fingerprint", return_value="fixed"),
            patch.object(loop, "run_in_executor", side_effect=run),
            patch("builtins.print"),
        ):
            await collect(meta, Path("card"), None, log)
        rows = list(map(json.loads, log.getvalue().splitlines()))
        self.assertEqual([(r["task"], r["attempt"]) for r in rows], [("a", 1), ("b", 1)])
        self.assertEqual(meta["halt"], "invalid_episode")

    async def test_provider_error_prevents_another_attempt(self):
        meta = dict(
            jobs=1,
            card={"settings": {"source_sha256": "fixed"}},
            agent_id="agent",
            groups={"work": ["a"]},
            schedule=[("a", 1), ("a", 2)],
        )

        async def fail(*args):
            args[-1].update(
                status="scored", score=0, policy=dict(model_failures={"TimeoutError": 1}, counts={})
            )

        log = io.StringIO()
        with (
            patch("benchmark.realtime_bench.runner.fingerprint", return_value="fixed"),
            patch("benchmark.realtime_bench.runner.episode", side_effect=fail),
            patch("builtins.print"),
        ):
            await collect(meta, Path("card"), None, log)
        self.assertEqual(len(log.getvalue().splitlines()), 1)
        self.assertEqual(meta["halt"], "model_failure_without_dispatch")
