"""Only visible, single-operation edits are eligible for early completion."""

import base64
import io
import unittest
from unittest.mock import AsyncMock, Mock

from PIL import Image, ImageDraw

from doppio.core.perception import edit_comparison
from doppio.core.workflows.editing import insertion_complete
from doppio.domain.actions import Click, Plan, Point, TypeText
from doppio.domain.context import Frame
from doppio.domain.decisions import Rejected, Uncertain
from doppio.providers.desktop import DesktopModels
from doppio.providers.responses import Responses
from doppio.providers.vision import TextDetail
from tests.test_backend import config


def document(value, caret=False, width=600):
    image = Image.new("RGB", (width, 360), "white")
    draw = ImageDraw.Draw(image)
    draw.text((30, 60), value, font_size=22, fill="black")
    if caret:
        draw.line((30, 60, 30, 85), fill="blue", width=2)
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


class WordLocalization(unittest.IsolatedAsyncioTestCase):
    def test_crop_round_trip_including_all_four_edges(self):
        for x, y in ((0, 0), (1, 1), (1, 0), (0, 1), (0.24, 0.86)):
            crop = TextDetail.crop(document("sample"), Point(x=x, y=y))
            origin = crop.project(Point(**crop.local_anchor()))
            self.assertAlmostEqual(origin.x, x, delta=1 / 600)
            self.assertAlmostEqual(origin.y, y, delta=1 / 360)
            self.assertNotIn(crop.image, repr(crop))

    async def test_localization_excludes_far_points_and_operations(self):
        detail = TextDetail.crop(document("sample"), Point(x=0.5, y=0.5))
        client = AsyncMock()
        for result in (
            '{"x":0.5,"y":0.5,"op":"send"}',
            '{"x":0.0,"y":0.5}',
            '{"x":0.5,"y":0.99}',
            '{"x":true,"y":0.5}',
            '{"unchanged":1}',
            '{"unclear":true}',
        ):
            client._json.return_value = result
            with self.assertRaises(Rejected):
                await Responses.locate_word(client, "Select a word", "", detail)
        client._json.return_value = '{"unchanged":true}'
        self.assertIsNone(await Responses.locate_word(client, "Place caret", "", detail))
        client._json.return_value = '{"x":0.5,"y":0.5}'
        self.assertIsInstance(await Responses.locate_word(client, "Select a word", "", detail), Point)

    async def test_only_one_editor_double_click_is_refined_before_authorization(self):
        state = {
            "source": "typed",
            "continuous": True,
            "current_request": "Select a word",
            "controls": [{"role": "AXInsertField"}],
        }
        gateway = DesktopModels(config(), Mock())
        gateway._reasoning = AsyncMock()
        gateway._reasoning.locate_word.return_value = Point(x=0.49, y=0.55)
        for change, button in (
            ({}, "left"),
            ({"background": True}, "double"),
            ({"controls": []}, "double"),
            ({}, "double"),
        ):
            action = Click(op="click", button=button, x=0.5, y=0.5)
            gateway._reasoning.reason.return_value = Plan(alternatives=[action])
            result = await gateway.reason(state | change, document("sample"))
            self.assertIsNone(result._routine)
            self.assertEqual(result.alternatives[0].button, button)
            self.assertEqual(result.alternatives[0].x, 0.5 if change or button == "left" else 0.49)
        gateway._reasoning.locate_word.assert_awaited_once()


class EditReadback(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.before = Frame(1, "x", "editor", document(""), 1)
        self.after = Frame(2, "x", "editor", document("example"), 2)
        self.action = TypeText(op="type", text="example")
        self.work = Mock()
        self.work.settings.continuous = self.work.visual_decisions = True
        self.work.desktop.frame = self.after
        self.work.models.ask = AsyncMock()
        self.state = {
            "current_request": "example",
            "pending_question": {"request": "Enter a word", "question": "Which word?"},
            "source": "speech",
            "unrelated": "private",
        }

    async def review(self):
        return await insertion_complete(self.work, self.state, self.action, self.before, self.after)

    def test_crop_contains_both_rows_and_rejects_blink_or_resize(self):
        first, last = self.before.image, self.after.image
        self.assertIsNone(edit_comparison(first, first))
        self.assertIsNone(edit_comparison(first, document("", caret=True)))
        self.assertIsNone(edit_comparison(first, document("example", width=580)))
        pair = edit_comparison(first, last)
        with Image.open(io.BytesIO(base64.b64decode(pair))) as image:
            self.assertLessEqual(max(image.size), 1568)
            half = image.height // 2
            top = image.crop((0, 0, image.width, half - 16))
            bottom = image.crop((0, half + 16, image.width, image.height))
            self.assertGreater(top.convert("L").getextrema()[0], 230)
            self.assertLess(bottom.convert("L").getextrema()[0], 50)

    async def test_two_required_votes_and_only_current_context(self):
        for scope, readback, expected in [
            ("more", "visible", False),
            ("only", "unknown", False),
            ("only", "visible", True),
        ]:
            self.work.models.ask.return_value = {"scope": scope, "readback": readback}
            self.assertEqual(await self.review(), expected)
        context, questions, pair = self.work.models.ask.await_args.args
        self.assertEqual(set(context), {"current_request", "pending_question", "inserted_text_to_check"})
        self.assertEqual(set(questions), {"scope", "readback"})
        self.assertTrue(pair)
        self.work.models.ask.side_effect = Uncertain()
        self.assertFalse(await self.review())
        self.work.desktop.dispatch.assert_not_called()

    async def test_view_changed_during_vote_cannot_confirm_edit(self):
        async def switch(*args):
            self.work.desktop.frame = Frame(3, "other", "editor", self.after.image, 3)
            return {"scope": "only", "readback": "visible"}

        self.work.models.ask.side_effect = switch
        self.assertFalse(await self.review())
        self.work.ui.check_current.assert_called()

    async def test_without_visual_evidence_no_readback_is_attempted(self):
        self.work.visual_decisions = False
        self.assertFalse(await self.review())
        self.work.visual_decisions = True
        self.after = self.before
        self.assertFalse(await self.review())
        self.work.models.ask.assert_not_awaited()
