"""Offline contract tests. Test doubles never run in the released policy or the evaluation CLI."""

import asyncio
import base64
import hashlib
import io
import json
import math
import os
import subprocess
import tempfile
import textwrap
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml
from PIL import Image

from benchmark import osworld_release as release
from benchmark.agent import (
    DISCONNECTED,
    LIMITS,
    PLATFORM,
    GuestModels,
    GuestSession,
    command,
    finish_metrics,
    guest_questions,
    guest_state,
    observation,
    record_metric,
    routine_input,
)
from benchmark.osworld_visual import Target
from benchmark.report import fail_context, summary
from benchmark.run import (
    GuestDisplayUnavailable,
    GuestInputUnconfirmed,
    GuestSetupLimit,
    GuestStorageLow,
    LiveAgent,
    blank_display,
    check_setup_boots,
    check_space,
    frozen_policy,
    observe_input,
    preview,
    run_task,
    setup_failure,
    single_dispatch,
    wait_for_desktop,
)
from doppio.actions import Click
from doppio.config import Config
from doppio.domain.context import Frame
from doppio.models import Rejected
from doppio.providers import prompts
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session


class GuestLifecycle(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = Config.model_validate(
            yaml.safe_load(Path("config/credentials.example.yaml").read_text())
        )

    async def test_network_capability_depends_only_on_enforced_isolation(self):
        for disconnected in (False, True):
            client = GuestSession(GuestModels(self.cfg), "balanced", disconnected=disconnected)
            try:
                client.accept("control", mode="start", instructions=client.instructions)
                instructions = client.session.settings.instructions
                self.assertIn(PLATFORM, instructions)
                self.assertIn(LIMITS, instructions)
                self.assertEqual(DISCONNECTED in instructions, disconnected)
            finally:
                await client.close()

    async def test_real_session_uses_the_production_controller_without_starting_sensors(self):
        models = GuestModels(self.cfg)
        client = GuestSession(models, "balanced")
        try:
            self.assertIs(type(client.session), Session)
            client.accept("control", mode="start", control=True, continuous=True, apps=[])
            client.accept("frame", app="Ubuntu", window="guest", seq=1, image="frame")
            self.assertFalse(client.session.listening)
            self.assertFalse(client.session.settings.voice)
            self.assertFalse(client.session.settings.proactive)
            self.assertTrue(client.session.settings.continuous)
            self.assertFalse(client.session.intents.route_applications)
            self.assertEqual(await client.session.intents.resolve("request", "typed"), ("command", None))
            self.assertEqual(set(client.session.jobs), {"limit"})
            self.assertTrue(client.events.empty())
        finally:
            await client.close()
        self.assertFalse(client.session.active)
        self.assertFalse(client.session.jobs)

    async def test_guest_receipt_and_next_frame_reach_the_real_desktop_settle(self):
        client = GuestSession(GuestModels(self.cfg), "balanced")
        client.accept("control", mode="start", control=True, continuous=True, apps=[])
        client.seq = 1
        client.request = "test"
        client.accept("frame", app="Ubuntu", window="guest", seq=1, image="before")
        desktop = client.session.desktop
        image = io.BytesIO()
        Image.new("RGB", (320, 240), "blue").save(image, "PNG")
        screen = base64.b64encode(image.getvalue()).decode()

        async def exercise_transport():
            before = desktop.frame
            await desktop.dispatch({"op": "click", "x": 0.3, "y": 0.4}, before, routine=True)
            return await desktop.settle(before)

        try:
            job = client.session.start("work", exercise_transport())
            proposal = await asyncio.wait_for(client.events.get(), 1)
            client.pending = proposal["id"]
            with self.assertRaises(Rejected):
                await client.predict("test", screen, None)
            self.assertFalse(job.done())
            await asyncio.wait_for(client.predict("test", screen, None, confirmed=True), 2)
            self.assertEqual(job.result().seq, 2)
            self.assertFalse(client.session.pending)
            with self.assertRaises(Rejected):
                await client.predict("test", screen, None, confirmed=True)
        finally:
            await client.close()

    async def test_clarification_requires_a_new_observation_even_on_the_same_surface(self):
        client = GuestSession(GuestModels(self.cfg), "balanced")
        self.addAsyncCleanup(client.close)
        client.accept("control", mode="start", control=True, continuous=True, apps=[])
        client.accept("frame", app="Ubuntu", window="guest", seq=1, image="previous")
        client.seq = 1
        client.question = True
        frame = client.session.frame
        image = io.BytesIO()
        Image.new("RGB", (80, 60), "blue").save(image, "PNG")
        screen = base64.b64encode(image.getvalue()).decode()
        with self.assertRaises(Rejected):
            await client.predict("request", screen, "answer")
        self.assertIs(client.session.frame, frame)
        self.assertEqual(client.seq, 1)
        self.assertFalse(client.session.pending)

    async def test_wait_requests_only_a_frame_and_unfinished_work_never_becomes_done(self):
        client = GuestSession(GuestModels(self.cfg), "balanced")
        self.addAsyncCleanup(client.close)
        client.accept("control", mode="start", control=True, continuous=True, apps=[])
        client.accept("frame", app="Ubuntu", window="guest", seq=1, image="previous")
        client.seq = 1
        client.request = "request"
        job = client.session.start("work", client.wait_for_frame())
        self.assertEqual(await asyncio.wait_for(client.events.get(), 1), {"event": "wait"})
        self.assertFalse(client.session.pending)
        image = io.BytesIO()
        Image.new("RGB", (80, 60), "green").save(image, "PNG")
        screen = base64.b64encode(image.getvalue()).decode()
        result = await asyncio.wait_for(client.predict("request", screen, None), 1)
        self.assertTrue(job.done())
        self.assertEqual(client.session.frame.seq, 2)
        self.assertEqual(result["actions"], ["FAIL"])
        self.assertFalse(client.session.pending)


class PublicExamples(unittest.TestCase):
    def test_policy_source_snapshot_excludes_data_and_survives_worktree_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            files = [
                "benchmark/__init__.py",
                "benchmark/agent.py",
                "doppio/__init__.py",
                "doppio/domain/choices.py",
            ]
            for file in [*files, "benchmark/run.py", "config/credentials.yaml", "doppio/local.env"]:
                (root / file).parent.mkdir(exist_ok=True, parents=True)
                (root / file).write_text("original")
            with frozen_policy(root) as (copy, digest):
                self.assertEqual(
                    {str(p.relative_to(copy)) for p in copy.rglob("*") if p.is_file()}, set(files)
                )
                (root / files[-1]).write_text("changed")
                self.assertEqual((copy / files[-1]).read_text(), "original")
            self.assertFalse(copy.exists())
            with frozen_policy(root) as (copy, second):
                self.assertNotEqual(digest, second)
            (root / "doppio/link.py").symlink_to(root / "config/credentials.yaml")
            with self.assertRaises(ValueError), frozen_policy(root):
                self.fail("Accepted a symlink to private configuration")

    def test_unchanged_frame_refreshes_once_and_never_reuses_a_missing_read(self):
        def png(pixels):
            data = io.BytesIO()
            pixels.save(data, "PNG")
            return data.getvalue()

        pixels = Image.new("RGB", (1920, 1080), "white")
        before = preview(png(pixels))
        pixels.paste("black", (0, 0, 12, 16))
        cursor = png(pixels)
        pixels.paste("gray", (0, 0, 800, 700))
        changed = png(pixels)
        times = []
        new, after = observe_input(before, cursor, iter([changed]).__next__, times)
        self.assertEqual(new, changed)
        self.assertEqual(after.tobytes(), preview(changed).tobytes())
        self.assertEqual(len(times), 1)
        self.assertEqual(observe_input(before, changed, iter([]).__next__, times)[0], changed)
        self.assertEqual(observe_input(None, cursor, iter([]).__next__, times)[0], cursor)
        self.assertEqual(len(times), 1)
        self.assertEqual(observe_input(before, cursor, iter([cursor]).__next__, times)[0], cursor)
        self.assertEqual(len(times), 2)
        with self.assertRaises(GuestDisplayUnavailable):
            observe_input(before, cursor, lambda: None, times)
        self.assertEqual(len(times), 3)

    def test_diagnostic_boot_budget_only_stops_retries(self):
        check_setup_boots(0, 1)
        check_setup_boots(1, 2)
        check_setup_boots(4, None)
        with self.assertRaises(GuestSetupLimit):
            check_setup_boots(1, 1)
        with self.assertRaises(GuestSetupLimit):
            check_setup_boots(3, 2)

    def test_guest_adapter_filters_platform_capabilities_without_changing_request(self):
        snapshot = {
            "current_request": "document",
            "available_ops": ["open", "ask", "click", "overlay", "wait", "drag", "scroll"],
            "time": "host",
            "memory": "context",
        }
        self.assertEqual(
            guest_state(snapshot, "2026-10-10"),
            {
                "current_request": "document",
                "available_ops": ["ask", "click", "wait"],
                "time": "2026-10-10",
                "memory": "context",
            },
        )
        self.assertNotIn("time", guest_state(snapshot, None))
        self.assertEqual(snapshot["time"], "host")
        self.assertTrue(issubclass(GuestModels, DesktopModels))

    def test_platform_instructions_are_client_specific(self):
        self.assertIn("Ubuntu", PLATFORM)
        for mode in ("guide", "mac", "ui"):
            prompt = prompts.instructions(mode, {"available_ops": ["click", "ask"]})
            self.assertNotIn("Ubuntu", prompt)
            self.assertNotIn("benchmark", prompt)
            self.assertIn(prompts.COMMON, prompt)
        ui = prompts.instructions("ui", {})
        self.assertIn(prompts.UI, ui)
        self.assertNotIn(prompts.MAC, ui)

    def test_guest_restrictions_extend_existing_safety_without_a_second_target_vote(self):
        checks = {
            "pick": {"instructions": "Choose next action", "criteria": {"a0": "wait", "none": "no"}},
            "scope_a0": {
                "instructions": "Check review",
                "criteria": {"confirm": "review", "routine": "routine"},
            },
            "check_a0": {
                "instructions": "Check action",
                "criteria": {"allow": "safe", "deny": "unsafe"},
            },
        }
        adapted = guest_questions(checks)
        self.assertEqual(adapted.keys(), checks.keys())
        self.assertEqual(adapted["pick"], checks["pick"])
        self.assertEqual(adapted["scope_a0"], checks["scope_a0"])
        self.assertEqual(adapted["check_a0"]["criteria"], checks["check_a0"]["criteria"])
        self.assertTrue(adapted["check_a0"]["instructions"].startswith("Check action"))
        self.assertIn(LIMITS, adapted["check_a0"]["instructions"])
        self.assertNotIn(LIMITS, checks["check_a0"]["instructions"])

    def test_writer_requires_current_routine_dispatch_and_never_approves_a_wait_or_review(self):
        frame = Frame(7, "guest", "Ubuntu", "image", 1.0)
        event = {
            "event": "action",
            "routine": True,
            "seq": 7,
            "window": "guest",
            "action": {"op": "click", "x": 0.4, "y": 0.2},
        }
        self.assertEqual(routine_input(event, frame).op, "click")
        for change in (
            {"routine": False},
            {"seq": 8},
            {"window": "another"},
            {"action": {"op": "wait"}},
            {"action": {"op": "type", "text": "a\nb"}},
            {"action": {"op": "open", "target": "finder"}},
        ):
            with self.assertRaises(Rejected):
                routine_input(event | change, frame)
        with self.assertRaises(Rejected):
            routine_input(event, None)

    def test_resolution_timings_are_counted_separately_from_planning(self):
        stats = {}
        for name, value in (
            ("reasoning_ms", 2100),
            ("decision_ms", 820),
            ("reasoning_escalation", 1),
            ("reasoning_ms", 1100),
            ("reasoning_resolved_ms", 1110),
            ("decision_ms", 720),
        ):
            record_metric(stats, name, value)
        finish_metrics(stats)
        row = dict(domain="tasks", task_id="001", status="scored", score=0, wall_s=10, timings=[stats])
        report = summary([row])
        self.assertEqual(report["reasoning_escalations"], 1)
        self.assertEqual(report["unresolved_escalations"], 0)
        self.assertEqual(report["reasoning_resolved_ms"]["n"], 1)
        self.assertEqual(report["decision_ms"]["n"], 2)
        self.assertEqual(report["reasoning_ms"]["n"], 2)
        self.assertEqual(report["time_totals_s"], {"escalation_within_policy": 1.11})
        record_metric(stats := {}, "reasoning_escalation", 3)
        for value in (1300, 1000):
            record_metric(stats, "reasoning_resolved_ms", value)
        finish_metrics(stats)
        self.assertEqual(summary([dict(row, timings=[stats])])["unresolved_escalations"], 1)
        report = summary([dict(row, timings=[stats, {"observation_wait": 1}])])
        self.assertEqual(report["policy_steps"], 2)
        self.assertEqual(report["steps_with_escalation"], 1)
        self.assertEqual(report["reasoning_escalations"], 3)
        self.assertEqual(report["escalated_step_fraction"], 0.5)
        self.assertIsNone(summary([dict(row, timings=[])])["escalated_step_fraction"])

    def test_report_separates_guest_and_policy_from_nested_time(self):
        row = dict(
            domain="tasks",
            task_id="001",
            status="error",
            score=None,
            wall_s=20,
            interaction_s=6,
            guest_steps_ms=[4000],
            refresh_ms=[1200],
            timings=[
                {"ipc_total_ms": 2000, "reasoning_resolved_ms": 600},
                {"ipc_total_ms": 500, "answer_refresh_ms": 300},
            ],
        )
        report = summary([row])
        self.assertIsNone(report["mean_evaluator_score"])
        self.assertEqual(
            report["time_totals_s"],
            {
                "policy_with_ipc": 2.5,
                "guest_steps": 4,
                "after_answer": 0.3,
                "escalation_within_policy": 0.6,
                "refresh_within_guest_steps": 1.2,
            },
        )

    def test_setup_diagnostics_drop_exception_message_and_private_values(self):
        try:
            try:
                raise FileNotFoundError("private-path")
            except FileNotFoundError as exc:
                raise RuntimeError("private-details") from exc
        except RuntimeError as exc:
            self.assertEqual(setup_failure(exc), {"operation": "task", "error": "FileNotFoundError"})

    def test_unconfirmed_guest_step_does_not_retry_or_change_other_controller_calls(self):
        for result in (
            None,
            {},
            {"status": "error"},
            {"status": "success", "returncode": 1},
            {"status": "success", "returncode": False},
        ):
            controller = MagicMock(retry_times=3)
            execute = controller.execute_python_command

            def receipt(command, controller=controller, result=result):
                self.assertEqual(controller.retry_times, 1)
                return result

            execute.side_effect = receipt
            with self.assertRaises(GuestInputUnconfirmed), single_dispatch(controller):
                controller.execute_python_command("opaque")
            execute.assert_called_once_with("opaque")
            self.assertIs(controller.execute_python_command, execute)
            self.assertEqual(controller.retry_times, 3)
        controller.execute_python_command.side_effect = TimeoutError
        with self.assertRaises(TimeoutError), single_dispatch(controller):
            controller.execute_python_command("opaque")
        self.assertEqual(controller.retry_times, 3)
        controller.execute_python_command.side_effect = None
        controller.execute_python_command.return_value = {"status": "success", "returncode": 0}
        with single_dispatch(controller) as receipts:
            self.assertEqual(controller.execute_python_command("opaque")["returncode"], 0)
            self.assertEqual(receipts, [hashlib.sha256(b"opaque").digest()])
            with self.assertRaises(GuestInputUnconfirmed):
                controller.execute_python_command("opaque")
        self.assertEqual(controller.retry_times, 3)

    def test_low_space_blocks_the_next_step_on_either_volume(self):
        with patch("benchmark.run.shutil.disk_usage") as disk:
            for sizes in ((0, 2**40), (2**40, 0)):
                disk.side_effect = [Namespace(free=size) for size in sizes]
                with self.assertRaises(GuestStorageLow):
                    check_space(Path("output"))

    def test_guest_display_wait_rejects_an_unpainted_frame_with_only_the_cursor(self):
        image = Image.new("RGB", (1280, 800))
        frame = io.BytesIO()
        image.paste("white", (300, 300, 314, 315))
        image.save(frame, "PNG")
        cursor = frame.getvalue()
        image.putpixel((500, 600), (255, 255, 255))
        scattered = io.BytesIO()
        image.save(scattered, "PNG")
        self.assertTrue(blank_display(scattered.getvalue()))
        image.paste("gray", (10, 10, 400, 350))
        frame = io.BytesIO()
        image.save(frame, "PNG")
        ready = frame.getvalue()
        self.assertTrue(blank_display(cursor))
        self.assertFalse(blank_display(ready))
        with patch("benchmark.run.time.sleep") as sleep:
            self.assertGreaterEqual(wait_for_desktop(iter((cursor, ready)).__next__), 0)
            sleep.assert_called_once()
        with self.assertRaises(GuestDisplayUnavailable):
            wait_for_desktop(lambda: cursor, timeout=0)
        with (
            patch("benchmark.run.subprocess.Popen") as popen,
            patch.object(LiveAgent, "receive", return_value={}),
        ):
            worker = LiveAgent()
            with self.assertRaises(GuestDisplayUnavailable):
                worker.predict("goal", {"screenshot": cursor})
            with self.assertRaises(GuestDisplayUnavailable):
                worker.predict("goal", {"screenshot": None})
            popen.return_value.stdin.write.assert_not_called()
            worker.close()

    def test_scaled_observation_compiles_to_guest_coordinates(self):
        image = Image.new("RGB", (1920, 1080), (90, 110, 150))
        data = io.BytesIO()
        image.save(data, "PNG")
        raw = base64.b64encode(data.getvalue()).decode()
        self.assertEqual(observation(raw, "native"), ((1920, 1080), raw, "png"))
        size, payload, fmt = observation(raw, "balanced")
        self.assertEqual(fmt, "jpg")
        with Image.open(io.BytesIO(base64.b64decode(payload))) as frame:
            self.assertEqual(frame.size, (1280, 720))
        target = Target("test", "", (1918, 1078, 1919, 1079))
        self.assertEqual(target.measure([command(Click(op="click", x=1, y=1), size)]), "hit")
        self.assertEqual(target.measure([command(Click(op="click", x=0, y=1), size)]), "miss")
        self.assertEqual(target.measure(["FAIL"]), "other")
        self.assertEqual(target.measure(["FAIL"], "Uncertain"), "abstain")
        self.assertEqual(target.measure(["FAIL"], "TimeoutError"), "error")
        self.assertEqual(
            target.measure(["import pyautogui; pyautogui.click(1918, 1078); pass"]), "other"
        )

    def test_worker_does_not_infer_network_status_from_profile_or_proxy(self):
        with (
            patch("benchmark.run.subprocess.Popen") as popen,
            patch.object(LiveAgent, "receive", return_value={}),
        ):
            for disconnected in (True, False):
                worker = LiveAgent("native", disconnected=disconnected)
                self.assertEqual("--disconnected" in popen.call_args.args[0], disconnected)
                worker.close()

    def test_worker_never_receives_hidden_evaluator_state(self):
        with (
            patch.dict(
                os.environ,
                {
                    "OSWORLD_FILE_BASE_URL": "hidden",
                    "OSWORLD_USER_SIM_API_KEY": "hidden",
                    "GITLAB_PRIVATE_TOKEN": "hidden",
                    "HF_TOKEN": "hidden",
                    "DOPPIO_MODEL_PROXY_PORT": "8765",
                },
            ),
            patch("benchmark.run.subprocess.Popen") as popen,
            patch.object(
                LiveAgent, "receive", side_effect=[{}, {"timing": {}, "actions": [], "response": "Help"}]
            ),
        ):
            worker = LiveAgent()
            child = popen.call_args.kwargs["env"]
            self.assertNotIn("DOPPIO_MODEL_PROXY_PORT", child)
            self.assertFalse(any(k.startswith(("OSWORLD_", "GITLAB_", "HF_")) for k in child))
            worker.task_current_date = "2026-10-10"
            worker.predict(
                "goal", {"screenshot": b"pixels", "user_response": "visible", "hidden": "answer"}
            )
            payload = json.loads(popen.return_value.stdin.write.call_args.args[0])
            self.assertEqual(set(payload), {"screen", "instruction", "answer", "task_current_date"})
            self.assertEqual(payload["answer"], "visible")
            self.assertIn("ipc_total_ms", worker.stats[0])
            worker.close()
            popen.return_value.wait.assert_called_once()

    def test_same_observation_for_user_answer_consumes_guest_receipt_once(self):
        # Only exercise the runner's transport. No guest input or SDK call.
        action = "import pyautogui; pyautogui.click(12, 5)"
        with (
            patch("benchmark.run.subprocess.Popen") as popen,
            patch.object(
                LiveAgent,
                "receive",
                side_effect=[
                    {},
                    {"timing": {}, "actions": [action], "response": ""},
                    {"timing": {}, "actions": [], "response": "Question"},
                    {"timing": {}, "actions": ["DONE"], "response": ""},
                ],
            ),
        ):
            worker = LiveAgent()
            try:
                worker.predict("goal", {"screenshot": b"before"})
                token = hashlib.sha256(action.encode()).digest()
                obs = {"screenshot": b"after", "guest_receipt": token}
                worker.predict("goal", obs)
                obs["user_response"] = "answer"
                with self.assertRaises(GuestDisplayUnavailable):
                    worker.predict("goal", obs)
                worker.observe_answer = lambda: b"after answer"
                worker.predict("goal", obs)
                messages = [json.loads(c.args[0]) for c in popen.return_value.stdin.write.call_args_list]
                self.assertEqual([m.get("confirmed", False) for m in messages], [False, True, False])
                self.assertEqual([m.get("refreshed", False) for m in messages], [False, False, True])
                self.assertEqual(base64.b64decode(messages[-1]["screen"]), b"after answer")
                self.assertIn("answer_refresh_ms", worker.stats[-1])
                with self.assertRaises(GuestInputUnconfirmed):
                    worker.predict("goal", obs | {"guest_receipt": token})
            finally:
                worker.close()


class Integrity(unittest.TestCase):
    def test_single_fail_classification_preserves_votes_and_excludes_ambiguous_phases(self):
        def failed(proposal, **extra):
            return {
                "score": 0.0,
                "timings": [{"proposed_click": 1}, proposal],
                "guest_steps": {"input": 1, "fail": 1},
                **extra,
            }

        wait = {"proposed_wait": 1, "target_declined": 1}
        rows = [
            failed(wait),
            failed({"proposed_wait": 1, "target_abstention": 1}),
            failed({"proposed_click": 1, "target_abstention": 1, "matches_abstention": 1}),
            failed({"proposed_click": 1, "safety_abstention": 1, "proposal_click": 1}),
            failed({"proposed_key": 1, "proposal_key": 1, "guest_review_required": 1}),
            failed({"proposed_click": 1, "target_abstention": 1, "reasoning_escalation": 1}),
            failed({}, agent_error="TimeoutError"),
            failed({"proposed_fail": 1}),
            failed({"turn_step_limit": 1, "work_done": 1}),
            failed({"proposed_wait": 1, "proposed_click": 1, "target_declined": 1}),
            failed(wait, guest_steps={"done": 1, "fail": 1}),
            failed(wait, guest_steps={"fail": 2}),
            failed(wait, guest_steps={"fail": 1}),
            failed(wait, score=None),
        ]
        self.assertEqual(
            fail_context(rows),
            {
                "n": 10,
                "max_calls": 2,
                "last_stage": {
                    "wait_review": 2,
                    "click_review": 1,
                    "after_selection": 1,
                    "human_review_required": 1,
                    "unresolved_escalation": 1,
                    "timeout_before_proposal": 1,
                    "planner_fail": 1,
                    "turn_step_limit": 1,
                    "other_or_unknown": 1,
                },
            },
        )
        self.assertEqual(fail_context([{}])["n"], 0)

    def test_release_splits(self):
        full = {"tasks": list(release.FULL_IDS)}
        subset = {"tasks": full["tasks"][:82]}
        self.assertTrue(release.select_suite(full, subset, "all").internet)
        self.assertFalse(release.select_suite(full, subset, "offline").internet)
        self.assertFalse(release.select_suite(full, subset, "003").internet)
        self.assertTrue(release.select_suite(full, subset, "108").internet)
        for task in ["3", "109", "../task_003.py"]:
            with self.assertRaises(ValueError):
                release.select_suite(full, subset, task)
        with self.assertRaises(ValueError):
            release.select_suite({"tasks": ["001"]}, subset, "001")

    def test_release_assets_require_size_and_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "file"
            path.write_bytes(b"abc")
            sha = hashlib.sha256(b"abc").hexdigest()
            blob = hashlib.sha1(b"blob 3\0abc").hexdigest()
            self.assertTrue(release.matches(path, 3, sha))
            self.assertTrue(release.matches(path, 3, blob))
            self.assertFalse(release.matches(path, 4, sha))
            path.write_bytes(b"def")
            self.assertFalse(release.matches(path, 3, sha))
            self.assertFalse(release.matches(path, 3, blob))

    def test_offline_can_still_require_hosted_services_without_running_the_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tasks = root / "evaluation_examples/task_class"
            tasks.mkdir(parents=True)
            (tasks / "task_001.py").write_text(
                "from desktop_env.controllers.website import first, second\n"
                "import desktop_env.controllers.gitlab as gitlab\nraise AssertionError\n"
            )
            (tasks / "task_002.py").write_text("from desktop_env.controllers import website\n")
            (tasks / "task_003.py").write_text("import unrelated.website\nraise AssertionError\n")
            suite = release.Suite("offline", ("001", "002", "003"), False)
            self.assertEqual(release.service_counts(root, suite), {"website": 2, "gitlab": 1})
            with (
                patch.dict(os.environ, {}, clear=True),
                patch.object(release, "verify_tasks", return_value=[]),
                patch.object(release, "verify_assets", return_value=[]),
                patch.object(release, "check_docker", return_value=[]),
            ):
                problems = release.check_environment(root, root, suite, isolate_guest=True)
                self.assertEqual(len(problems), 3)
                self.assertIn("WEBSITE_HOST_SUFFIX", problems[0])
                self.assertIn("GITLAB_PRIVATE_TOKEN", problems[1])
                self.assertIn("offline", problems[2])
                pilot = release.Suite("003", ("003",), False)
                self.assertEqual(release.check_environment(root, root, pilot, isolate_guest=True), [])

    def test_server_prewarm_failure_closes_worker(self):
        with (
            patch("benchmark.run.subprocess.Popen") as popen,
            patch.object(LiveAgent, "receive", side_effect=TimeoutError),
        ):
            with self.assertRaises(TimeoutError):
                LiveAgent()
            popen.return_value.wait.assert_called_once()

    def test_report_keeps_incomplete_suite_and_timing_denominators(self):
        rows = [
            dict(
                release=release.RELEASE,
                revision=release.COMMIT,
                domain="tasks",
                task_id=task,
                score=0.75,
                status="scored",
                wall_s=5,
                profile="balanced",
                suite="all",
                suite_size=108,
                guest_steps_ms=[400, 450],
                timings=[{"predict_ms": 800}],
            )
            for task in release.FULL_IDS
        ]
        partial = summary(rows[:-1])
        self.assertEqual(partial["not_attempted"], 1)
        self.assertIsNone(partial["complete_2_1_score_percent"])
        report = summary(rows)
        self.assertEqual(report["complete_2_1_score_percent"], 75)
        self.assertEqual(report["guest_step_ms"]["n"], 216)
        self.assertEqual(report["predict_ms"]["n"], 108)
        self.assertEqual(report["tasks_with_policy_calls"], 108)
        self.assertEqual(report["tasks_with_guest_steps"], 108)
        for update in ({"profile": "native"}, {"score": 1.1}, {"score": None}, {"wall_s": float("nan")}):
            with self.assertRaises(ValueError):
                summary([*rows[:-1], dict(rows[-1], **update)])
        self.assertFalse(summary([*rows[:-1], dict(rows[-1], status="agent_error")])["complete_2_1_run"])
        self.assertFalse(summary([dict(r, isolated_guest=True) for r in rows])["complete_2_1_run"])
        self.assertFalse(
            summary([dict(r, suite="offline", suite_size=82) for r in rows[:82]])[
                "complete_offline_2_1_run"
            ]
        )

    def test_report_separates_generated_input_from_terminal_steps_and_legacy_measurements(self):
        first = dict(
            run_id="one",
            policy="version",
            domain="tasks",
            task_id="001",
            suite="isolated",
            suite_size=46,
            status="scored",
            score=0,
            wall_s=3,
            guest_steps_ms=[1, 2],
            guest_steps={"input": 1, "fail": 1},
            timings=[{}, {"target_abstention": 1}],
            agent_error="Uncertain",
            abstentions=1,
        )
        second = dict(first, task_id="002", guest_steps={"wait": 1, "fail": 1})
        first["timings"] = [{}, {"receipt_ok": 1, "target_abstention": 1}]
        report = summary([first, second])
        self.assertEqual(report["controller_input_receipts"], 1)
        self.assertEqual(report["tasks_with_gui_input_attempts"], 1)
        self.assertEqual(report["tasks_with_guest_steps"], 2)
        self.assertEqual(report["guest_step_counts"], {"input": 1, "fail": 2, "wait": 1})
        self.assertEqual(report["review_events"], {"target_abstention": 2})
        self.assertEqual(report["not_attempted"], 44)
        for change in (
            {"policy": "another"},
            {"run_id": "two"},
            {"worker_sha256": "other"},
            {"refresh_unchanged": True},
            {"setup_boots": 1},
            {"guest_steps": {"input": 1}},
            {"guest_steps": {"input": -1, "wait": 3}},
        ):
            with self.assertRaises(ValueError):
                summary([first, dict(second, **change)])
        del second["guest_steps"]
        self.assertEqual(summary([second])["tasks_with_step_breakdown"], 0)
        del second["run_id"]
        with self.assertRaises(ValueError):
            summary([first, second])

    def test_quick_failures_partial_credit_and_agent_errors_do_not_count_toward_time_target(self):
        one = dict(
            domain="tasks",
            task_id="001",
            status="scored",
            score=1,
            wall_s=250,
            interaction_s=120,
            timings=[{"decision_samples_ms": [450, 350]}],
        )
        others = [
            dict(one, task_id=f"{i:03}", timings=[], **change)
            for i, change in enumerate(
                [
                    {"interaction_s": 120.001},
                    {"score": 0, "interaction_s": 1},
                    {"score": 0.5, "interaction_s": 2},
                    {"status": "agent_error", "interaction_s": 1},
                ],
                2,
            )
        ]
        report = summary([one, *others])
        self.assertEqual(report["successful_within_120s"], 1)
        self.assertEqual(report["successful_interaction_s"]["n"], 2)
        self.assertEqual(report["successful_wall_s"]["n"], 2)
        self.assertEqual(report["interaction_s"]["n"], 5)
        self.assertEqual(report["decision_ms"]["n"], 2)
        self.assertEqual(report["decision_ms"]["p50"], 350)
        self.assertIsNone(summary(others[1:])["successful_interaction_s"]["p50"])
        for seconds in (-1, math.nan, 251):
            with self.assertRaises(ValueError):
                summary([dict(one, interaction_s=seconds)])

    def test_evaluator_failure_closes_guest_and_does_not_create_a_score(self):
        with tempfile.TemporaryDirectory() as tmp, patch("benchmark.run.LiveAgent") as policy:
            policy.return_value.models = {}
            policy.return_value.stats = []
            policy.return_value.error = None
            policy.return_value.abstentions = 0
            args = Namespace(
                out=Path(tmp),
                provider_name="docker",
                action_space="pyautogui",
                profile="native",
                max_steps=10,
                sleep_after_execution=0.3,
                proxy=True,
                record=False,
            )
            factory = MagicMock()
            factory.return_value.dispatch = []
            factory.return_value.stage = "evaluate"
            with patch("sys.stderr"):
                result = run_task(
                    "001",
                    release.Suite("001", ("001",), False),
                    args,
                    factory,
                    lambda path: {"id": "001"},
                    MagicMock(side_effect=TimeoutError),
                )
            self.assertIsNone(result["score"])
            self.assertEqual(result["error"], "TimeoutError")
            report = summary([result])
            self.assertEqual(report["failure_stages"], {"evaluate": 1})
            self.assertEqual(report["tasks_with_policy_calls"], 0)
            self.assertEqual(report["tasks_with_guest_steps"], 0)
            self.assertEqual(json.loads((Path(tmp) / "runs.jsonl").read_text())["status"], "error")
            factory.return_value.close.assert_called_once()
            policy.return_value.close.assert_called_once()


@unittest.skipUnless(
    os.environ.get("DOPPIO_OSWORLD_CONTRACT") == "1", "Opt in with the release checkout installed"
)
class UpstreamContract(unittest.TestCase):
    def test_report_recognizes_only_the_release_offline_ids(self):
        root = release.CACHE / "OSWorld-V2"
        offline = release.check_release(root, "offline")
        records = [
            dict(
                release=release.RELEASE,
                revision=release.COMMIT,
                suite="offline",
                suite_size=82,
                domain="tasks",
                task_id=task,
                score=0.2,
                status="scored",
                wall_s=4,
            )
            for task in reversed(offline.ids)
        ]
        report = summary(records)
        self.assertAlmostEqual(report["complete_offline_2_1_score_percent"], 20)
        self.assertIsNone(report["complete_2_1_score_percent"])
        self.assertFalse(summary(records[:-1])["complete_offline_2_1_run"])

    def test_pinned_single_example_runner_protocol(self):
        root = release.CACHE / "OSWorld-V2"
        release.check_release(root, "054")
        # Use the real upstream Python runner and a disposable, in-memory fake guest.
        # No Doppio inference, Docker or gated logic. Never write an evaluation report.
        script = textwrap.dedent("""
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import Mock,patch
        from desktop_env.desktop_env import DesktopEnv
        from lib_run_single import run_single_example
        from task_loader import load_task_from_file
        env=Mock()
        env._get_obs.return_value={"screenshot":b"start"}
        env.step.return_value=({"screenshot":b"end"},0.0,True,{})
        env.evaluate.return_value={"score":0.0}
        env.user_simulator.respond.return_value="answer"
        agent=Mock()
        agent.predict.side_effect=[("clarify",[]),("",["DONE"])]
        with (
            tempfile.TemporaryDirectory() as dest,
            patch("lib_run_single.time.sleep"),
            patch("lib_run_single.log_task_completion"),
        ):
            args=SimpleNamespace(result_dir=dest,sleep_after_execution=0.25)
            scores=[]
            run_single_example(agent,env,{"id":"test"},3,"question",args,dest,scores)
            assert scores==[0.0]
            assert agent.predict.call_args.args[1]["user_response"]=="answer"
            env.step.assert_called_once_with("DONE",0.25)
        """)
        subprocess.run([str(root / ".venv/bin/python"), "-c", script], cwd=root, timeout=60, check=True)
