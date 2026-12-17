import asyncio
import time
import unittest
from unittest.mock import AsyncMock, Mock

import yaml

from doppio.actions import Plan
from doppio.config import Config
from doppio.runtime import Session


class ControllerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with open("config/credentials.example.yaml") as f:
            self.config = Config.model_validate(yaml.safe_load(f))
        self.models = AsyncMock()
        self.models.config = self.config
        self.models.metric = Mock()
        self.models.select.side_effect = lambda p, state, image: p.alternatives[0]
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "key", "key": "left"}]}
        )
        self.events = []
        self.session = Session(self.models, self.events.append)

    async def asyncSetUp(self):
        self.send("control", mode="start", control=True)
        self.send("frame", app="Test", window="A", seq=1, image="abc")
        self.addAsyncCleanup(self.session.close)

    def send(self, event, epoch=1, **fields):
        self.session.accept(dict(event=event, epoch=epoch, **fields))

    def actions(self):
        return [m for m in self.events if m["event"] == "action"]

    async def settle(self):
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    async def test_approval_is_one_shot(self):
        self.send("say", text="left")
        await self.settle()
        self.assertEqual(len(self.actions()), 1)
        token = self.actions()[0]["id"]
        self.send("receipt", id=token, result="ok")
        self.send("receipt", id=token, result="ok")
        await self.settle()
        self.assertEqual(len(self.session.history), 1)
        self.assertFalse(self.session.pending)

    async def test_hung_reasoner_stops_locally(self):
        started = asyncio.Event()

        async def hang(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.models.reason.side_effect = hang
        self.send("say", text="left")
        await started.wait()
        task = self.session.jobs["work"]
        self.send("control", epoch=2, mode="stop")
        self.send("say", text="late input")

        self.send("control", mode="start", control=True)
        await self.settle()
        self.assertTrue(task.cancelled())
        self.assertFalse(self.session.active)
        self.assertFalse(self.actions())
        self.assertFalse(self.session.frame)
        self.assertFalse(self.session.spans)

    async def test_only_newest_frame_can_ground(self):
        for seq in (2, 8, 3, 7):
            self.send("frame", app="test", seq=seq, window="A", image=str(seq))
        self.assertEqual(self.session.frame.image, "8")
        self.send("say", text="left")
        await self.settle()
        self.assertEqual(self.actions()[0]["seq"], 8)
        self.session.heard("start", "")
        self.assertFalse(self.session.pending)
        self.send("receipt", id=self.actions()[0]["id"], result="ok")
        self.assertFalse(self.session.history)

    async def test_text_only_and_proactive_are_read_only(self):
        self.send("control", epoch=2, mode="start", control=False)
        self.send("say", epoch=2, text="click")
        await self.settle()
        self.assertFalse(self.actions())
        self.assertTrue(any(m["event"] == "error" for m in self.events))
        self.send("control", epoch=3, mode="start", control=True)
        self.send("frame", epoch=3, seq=3, app="Test", window="B", image="abc")
        self.session.start("work", self.session.run("Any advice?", "proactive"))
        await self.settle()
        self.assertFalse(self.actions())

    async def test_stale_frame_cannot_authorize_input(self):
        async def changed(*args, **kwargs):
            self.send("frame", app="other", seq=2, window="B", image="new")
            return Plan.model_validate({"alternatives": [{"op": "type", "text": "message"}]})

        self.models.reason.side_effect = changed
        self.send("say", text="write")
        await self.settle()
        self.assertFalse(self.actions())

    async def test_partials_are_speculative_and_ignored_speech_is_inert(self):
        self.models.ask.return_value = {"intent": "ignore"}
        self.session.heard("start", "")
        self.session.heard("partial", "I said open")
        await asyncio.sleep(0.12)
        self.assertEqual(self.models.ask.await_count, 1)
        self.models.reason.assert_not_called()
        self.session.heard("final", "I said open")
        await self.settle()
        self.assertEqual(self.models.ask.await_count, 1)
        self.assertFalse(self.actions())
        self.assertFalse(self.session.spans)

    async def test_no_send_on_narration(self):
        self.send("control", epoch=2, mode="start", control=True, assisted=True)
        self.send("frame", epoch=2, app="com.google.Chrome", window="A", seq=1, image="abc")
        self.session.state.memory = "edit the diagram"
        self.models.ask.return_value = {"intent": "content"}
        self.models.reason.return_value = Plan.model_validate({"alternatives": [{"op": "send"}]})
        self.session.heard("final", "Someone said send it")
        await self.settle()
        self.assertFalse(self.actions())

    async def test_game_move_requires_model_selection(self):
        self.session.state.delegation = "play"
        self.session.state.play_until = time.monotonic() + 60
        self.models.ask.return_value = {"intent": "right"}
        self.session.heard("final", "go to the right")
        await self.settle()
        self.assertEqual(self.actions()[0]["action"], {"op": "move", "direction": "right"})
        self.models.reason.assert_not_called()

    async def test_voice_barge_in_stops_speech_and_pending_input(self):
        self.send("say", text="left")
        await self.settle()
        speaker = self.session.start("tts", asyncio.sleep(120))
        self.session.heard("start", "")
        await self.settle()
        self.assertTrue(speaker.cancelled())
        self.assertFalse(self.session.pending)
        self.assertTrue(self.session.active)

    async def test_cancel_rejects_recognition_already_underway(self):
        self.session.heard("start", "")
        self.session.heard("partial", "approve")
        self.send("cancel")
        self.session.heard("final", "approve")
        await self.settle()
        self.models.reason.assert_not_called()
        self.assertFalse(self.actions())
        self.assertFalse(self.session.spans)

    async def test_new_speech_replaces_pending_input_and_preserves_context(self):
        self.models.ask.return_value = {"intent": "command"}
        self.session.heard("start", "")
        self.session.heard("final", "move left")
        await self.settle()
        first = self.actions()[0]
        self.session.heard("start", "")
        self.assertFalse(self.session.pending)
        self.send("receipt", id=first["id"], result="ok")
        self.session.heard("partial", "stop")
        self.session.heard("resume", "")
        self.session.heard("partial", "actually move right")
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "key", "key": "right"}]}
        )
        self.session.heard("final", "actually move right")
        await self.session.jobs["intent"]
        await self.settle()
        actions = self.actions()
        self.assertEqual([m["action"]["key"] for m in actions], ["left", "right"])
        self.assertGreater(actions[1]["turn"], first["turn"])
        self.assertFalse(self.session.history)
        commits = [m for m in self.events if m["event"] == "utterance"]
        self.assertEqual([m["text"] for m in commits], ["move left", "actually move right"])
        self.assertEqual([m["turn"] for m in commits], [m["turn"] for m in actions])
        snapshot = self.models.reason.await_args.args[0]
        old, new = snapshot["recent_user_spans"]
        self.assertEqual(new["text"], "actually move right")
        self.assertTrue(old["interrupted"] and old["unconfirmed_operation"])
        self.send("receipt", id=actions[1]["id"], result="ok")
        await self.settle()
        self.assertEqual([m["action"]["key"] for m in self.session.history], ["right"])
        self.send("cancel")
        self.assertFalse(self.session.spans)

    async def test_speech_during_tts_corrects_same_mark_without_restarting_work(self):
        self.models.ask.side_effect = [{"intent": "command"}, {"intent": "blue"}]
        mark = {"text": "Oslo", "x": 0.6, "y": 0.3, "color": "red", "id": "city"}
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "overlay", "marks": [mark]}]}
        )
        self.session.heard("start", "")
        self.session.heard("final", "show Oslo in red")
        await self.settle()
        speaker = self.session.start("tts", asyncio.sleep(60))
        self.session.heard("start", "")
        self.session.heard("final", "make it blue instead")
        await self.settle()
        self.assertTrue(speaker.cancelled())
        old, new = [e["marks"][0] for e in self.events if e["event"] == "overlay"]
        self.assertEqual(new, dict(old, color="blue"))
        self.assertTrue(self.session.spans[0]["interrupted"])
        self.assertFalse(self.session.spans[0]["unconfirmed_operation"])
        self.assertEqual(self.models.reason.await_count, 1)
        self.assertTrue(self.session.active)

    async def test_provisional_cancelled_or_typed_input_is_never_a_voice_commit(self):
        self.session.heard("start", "")
        self.session.heard("partial", "stop")
        self.send("say", text="left")
        self.session.heard("final", "stop")
        self.session.heard("start", "")
        self.session.heard("final", " ")
        await self.settle()
        self.assertFalse(any(m["event"] == "utterance" for m in self.events))
