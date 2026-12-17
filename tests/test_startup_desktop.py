"""A clear, read-only Finder display cannot masquerade as a writable window."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError

from doppio.adapters.desktop import NativeDesktop
from doppio.domain.decisions import Rejected
from doppio.domain.events import Controls, Observation, Receipt
from doppio.runtime import Session
from tests.test_backend import config, plan

DESK = dict(event="frame", epoch=1, app="com.apple.finder", window="finder-desktop", desktop=True)


class StartupDesktop(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)

    def test_surface_has_no_external_target(self):
        for patch in (
            {"foreground": False},
            {"app": "com.apple.Notes"},
            {"target": "a" * 16},
            {"windows": [{"key": "a" * 16, "name": "Notes", "front": True}]},
            {"window": "real"},
            {"desktop": False},
            {"desktop_unavailable": True, "image": "pixels"},
            {"desktop_unavailable": True, "captured_at_ns": 125},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValidationError):
                Observation.model_validate(DESK | patch | {"seq": 1})

    def test_heartbeat_retains_real_frame_but_unavailable_clears_it(self):
        with self.assertRaises(ValueError):
            self.desktop.observe(Observation(**DESK, seq=1))
        self.desktop.observe(Observation(**DESK, seq=1, image="display", captured_at_ns=120))
        self.desktop.observe(Observation(**DESK, seq=2))
        self.assertEqual(self.desktop.frame.captured_at_ns, 120)
        self.assertEqual(self.desktop.frame.image, "display")
        self.desktop.labels(
            Controls(
                event="controls",
                epoch=1,
                window=DESK["window"],
                items=[{"id": "e" * 16, "label": "Window", "role": "AXButton"}],
            )
        )
        self.assertFalse(self.desktop.controls)
        self.desktop.observe(Observation(**DESK, seq=3, desktop_unavailable=True))
        self.assertFalse(self.desktop.frame.image)
        self.assertIsNone(self.desktop.frame.captured_at_ns)
        with self.assertRaises(ValueError):
            self.desktop.observe(Observation(**DESK, seq=4))

    async def test_no_direct_input_and_expect_actual_launch_destination(self):
        self.desktop.observe(Observation(**DESK, seq=1, image="display", captured_at_ns=120))
        before = self.desktop.frame
        for op in ["type", "press", "click", "move", "scroll", "key", "play", "send_visible", "fill"]:
            with self.assertRaises(Rejected):
                await self.desktop.dispatch({"op": op}, before, routine=True)
        self.desktop.emit.assert_not_called()
        task = asyncio.create_task(
            self.desktop.dispatch({"op": "open", "target": "chrome"}, before, routine=True)
        )
        await asyncio.sleep(0)
        self.desktop.receive(
            Receipt(
                event="receipt",
                epoch=1,
                result="ok",
                posted_at_ns=150,
                id=self.desktop.emit.call_args.kwargs["id"],
            )
        )
        await task
        self.desktop.observe(
            Observation(
                event="frame",
                epoch=1,
                app="com.google.Chrome",
                window="first",
                image="browser",
                seq=2,
                captured_at_ns=230,
            )
        )
        landed = await self.desktop.settle(before, destinations=("com.google.Chrome",))
        self.assertFalse(landed.desktop)
        with self.assertRaises(Rejected):
            await self.desktop.dispatch({"op": "open", "target": "chrome"}, before, routine=True)

    async def test_planner_cannot_ask_for_keys_on_the_desktop(self):
        models = AsyncMock()
        models.config = config()
        models.metric = Mock()
        models.ask.return_value = {"routing": "general", "intent": "command"}
        models.reason.return_value = plan("key", key="tab")
        models.select.side_effect = lambda p, *_: p.alternatives[0]
        events = []
        session = Session(models, events.append)
        self.addAsyncCleanup(session.close)
        session.accept(
            dict(event="control", mode="start", epoch=1, control=True, continuous=True, apps=["chrome"])
        )
        session.accept(DESK | {"seq": 1, "image": "desktop image"})
        session.accept(dict(event="say", epoch=1, text="What can you see here?"))
        for _ in range(8):
            await asyncio.sleep(0)
        request, image = models.reason.await_args.args
        self.assertEqual(image, "desktop image")
        self.assertEqual(
            set(request["available_ops"]), {"open", "search", "captions", "ask", "fail", "done"}
        )
        self.assertFalse(any(e["event"] == "action" for e in events))
