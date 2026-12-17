"""Post-write verification cannot retry a host action or approve another effect."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from doppio.adapters.desktop import NativeDesktop
from doppio.core.workflows.editing import verify_named_insertion
from doppio.domain.actions import Insert
from doppio.domain.decisions import Rejected, UnconfirmedInsertion
from doppio.domain.events import Controls, Observation, Receipt
from doppio.providers.responses import Responses
from tests.test_editing import document

UNKNOWN = "Field length unconfirmed. Inspect before continuing."
CONTROL = {"id": "a" * 16, "role": "AXInsertField", "label": "Description"}


class VisibleReadback(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.actions = []
        self.work = Mock()
        self.work.models.read_insertion = AsyncMock(return_value="Forest path")
        self.work.settings.continuous = self.work.visual_decisions = True
        self.work.desktop = NativeDesktop(
            lambda _, **data: self.actions.append(data), Mock(), Mock(), lambda: True
        )
        self.screen(1, "")
        self.before = self.work.desktop.frame
        self.state = {"source": "speech", "controls": [CONTROL], "active_service": "other"}
        self.action = Insert(op="insert", id=CONTROL["id"], text="Forest path")

    def screen(self, seq, text=None, window="one", fields=(CONTROL,), service="other"):
        self.work.desktop.observe(
            Observation(
                epoch=1,
                event="frame",
                app="com.google.Chrome",
                window=window,
                seq=seq,
                image=document(text) if text is not None else "",
            )
        )
        self.work.desktop.labels(
            Controls(
                event="controls",
                epoch=1,
                window=window,
                seq=seq,
                items=list(fields),
                service=service,
            )
        )

    async def dispatch(self, result=UNKNOWN, routine=True, action=None):
        desktop = self.work.desktop
        write = asyncio.create_task(
            desktop.dispatch(action or self.action.model_dump(), self.before, routine=routine)
        )
        await asyncio.sleep(0)
        self.screen(2, "Forest path")
        desktop.receive(Receipt(event="receipt", epoch=1, id=self.actions[-1]["id"], result=result))
        await write

    async def verify(self, pending):
        return await verify_named_insertion(self.work, self.state, self.action, self.before, pending)

    async def test_receipt_requires_a_later_live_frame_and_a_blind_exact_transcription(self):
        with self.assertRaises(UnconfirmedInsertion) as outcome:
            await self.dispatch()
        self.assertIsNone(self.work.desktop.edit_evidence(self.before, outcome.exception))
        self.screen(3)
        self.assertTrue(await self.verify(outcome.exception))
        args = self.work.models.read_insertion.await_args
        self.assertEqual(len(args.args), 1)
        self.assertFalse(args.kwargs)
        self.assertNotIn(self.action.text, args.args[0])
        self.assertEqual(len(self.actions), 1)

    async def test_other_failures_and_operations_never_get_this_recovery(self):
        for kw in (
            dict(result="Typing interrupted"),
            dict(result="Cannot focus the requested field"),
            dict(routine=False),
            dict(action={"op": "type", "text": "Forest path"}),
        ):
            with self.subTest(kw=kw):
                self.setUp()
                with self.assertRaises(Rejected) as fail:
                    await self.dispatch(**kw)
                self.assertNotIsInstance(fail.exception, UnconfirmedInsertion)
                self.work.models.read_insertion.assert_not_called()
                self.assertEqual(len(self.actions), 1)

    async def test_duplicate_partial_pending_cancellation_and_ambiguity(self):
        self.screen(2, "Forest path")
        self.screen(3)
        pending = UnconfirmedInsertion(1, 2)
        for observed in ("Forest pat", "Forest path ", "Forest pathForest path", "forest path", None):
            self.work.models.read_insertion.return_value = observed
            self.assertFalse(await self.verify(pending))
        self.work.models.read_insertion.return_value = "Forest path"
        self.screen(4, fields=(CONTROL, dict(CONTROL, id="b" * 16)))
        self.assertFalse(await self.verify(pending))
        self.screen(5, service="gmail")
        self.assertFalse(await self.verify(pending))
        self.screen(6)
        self.work.models.read_insertion.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.verify(pending)
        self.assertFalse(self.actions)

    async def test_different_window_even_if_restored_or_no_change_is_rejected(self):
        self.screen(2)
        self.screen(3)
        self.assertFalse(await self.verify(UnconfirmedInsertion(1, 2)))
        self.screen(4, "Forest path", window="another")
        self.screen(5, "Forest path")
        self.assertFalse(await self.verify(UnconfirmedInsertion(1, 4)))
        self.work.models.read_insertion.assert_not_called()

    async def test_reader_rejects_extra_keys_and_never_emits_commands(self):
        reader = Mock()
        reader._json = AsyncMock()
        for invalid in (
            "null",
            "not JSON",
            '{"added":"abc","op":"send"}',
            '{"added":0}',
            '{"added":null}',
        ):
            reader._json.return_value = invalid
            self.assertIsNone(await Responses.read_insertion(reader, "jpeg"))
        reader._json.return_value = '{"added":"abc"}'
        self.assertEqual(await Responses.read_insertion(reader, "jpeg"), "abc")
