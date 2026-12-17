"""Only generated pixels. No host effects or real websites."""

import asyncio
import base64
import io
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from PIL import Image, ImageDraw

from doppio.core.perception import link_panel
from doppio.core.workflows.visual_links import visual_result
from doppio.domain.context import Frame
from doppio.domain.decisions import Uncertain


def rendered(color="#1a0dab", *, size=20, dark=False):
    frame = Image.new("RGB", (1200, 760), "#202124" if dark else "white")
    pen = ImageDraw.Draw(frame)
    # Neither the toolbar nor the filled blue rectangle is a result.
    pen.text((52, 32), "Search results", font_size=20, fill=color)
    pen.rectangle((800, 116, 968, 154), fill=color)
    for i, (address, title) in enumerate(
        (
            ("shop.example", "Buy an instrument"),
            ("tools.example", "Online piano tuner"),
            ("library.example", "History of tuning systems"),
        )
    ):
        y = 239 + i * 178
        pen.text((196, y - 34), address, fill="#909090", font_size=15)
        pen.text((185, y), title, font_size=size, fill=color)
    buf = io.BytesIO()
    frame.save(buf, "JPEG", quality=86)
    return base64.b64encode(buf.getvalue()).decode()


class PanelTests(unittest.TestCase):
    def test_projection_is_bounded_and_preserves_frame_coordinates(self):
        for color, size, dark in (
            ("#1a0dab", 20, False),
            ("#681da8", 14, False),
            ("#8ab4f8", 32, True),
            ("#c58af9", 18, True),
        ):
            with self.subTest(color=color):
                panel = link_panel(rendered(color, size=size, dark=dark))
                self.assertEqual(list(panel.points), ["L1", "L2", "L3"])
                with Image.open(io.BytesIO(base64.b64decode(panel.image))) as sheet:
                    self.assertTrue(280 <= min(sheet.size) <= max(sheet.size) <= 1568)
                x, y = panel.points["L2"]
                self.assertTrue(185 < x * 1200 < 185 + 8 * size)
                self.assertTrue(417 < y * 760 < 417 + size)
                self.assertNotIn(panel.image[:40], repr(panel))

    def test_bad_pixels_and_neutral_text_are_ineligible(self):
        for invalid in ("", "invalid", "0" * 3_000_001, rendered("#252525")):
            self.assertIsNone(link_panel(invalid))

    def test_many_headings_produce_one_bounded_panel(self):
        frame = Image.new("RGB", (768, 1440), "white")
        pen = ImageDraw.Draw(frame)
        for i in range(15):
            pen.text((70, 180 + i * 80), f"Ordinary candidate {i}", font_size=18, fill="#1a0dab")
        buf = io.BytesIO()
        frame.save(buf, "PNG")
        panel = link_panel(base64.b64encode(buf.getvalue()).decode())
        self.assertEqual(len(panel.points), 7)
        with Image.open(io.BytesIO(base64.b64decode(panel.image))) as sheet:
            self.assertLessEqual(max(sheet.size), 1568)


class VisualLinkTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.frame = Frame(4, "window", "com.google.Chrome", rendered(), 1)
        self.state = {
            "source": "typed",
            "available_ops": ["click"],
            "navigation_progress": "searched",
            "recent_operations": [{"action": {"op": "search", "query": "piano tuner"}}],
            "current_request": "Find and open an online piano tuner.",
        }
        self.work = SimpleNamespace(
            visual_decisions=True,
            settings=SimpleNamespace(continuous=True),
            desktop=SimpleNamespace(
                frame=self.frame, controls=[], editor=False, service="other", dispatch=AsyncMock()
            ),
            ui=Mock(),
            models=SimpleNamespace(ask=AsyncMock(return_value={"choose": "L2", "follow": "yes"})),
        )

    async def proposal(self, **patch):
        return await visual_result(self.work, self.state | patch, self.frame)

    def tearDown(self):
        self.work.desktop.dispatch.assert_not_awaited()

    async def test_only_a_proposal_from_the_selected_title(self):
        plan = await self.proposal()
        self.assertTrue(plan.more)
        self.assertIsNone(plan._routine)
        (click,) = plan.alternatives
        self.assertEqual((click.op, click.button), ("click", "left"))
        self.assertTrue(417 < click.y * 760 < 438)
        context, questions, image = self.work.models.ask.await_args.args
        self.assertEqual(set(context), {"user_request", "search_terms"})
        self.assertEqual(set(questions), {"choose", "follow"})
        self.assertNotEqual(image, self.frame.image)

    async def test_missing_or_uncertain_authority_is_no_proposal(self):
        for vote in (
            {"choose": "L2", "follow": "no"},
            {"choose": "none", "follow": "yes"},
            {"choose": "L9", "follow": "yes"},
            {"choose": "L1"},
            {"choose": "L2", "follow": "yes", "extra": "anything"},
        ):
            self.work.models.ask.return_value = vote
            self.assertIsNone(await self.proposal())
        self.work.models.ask.side_effect = Uncertain()
        self.assertIsNone(await self.proposal())

    async def test_strict_scope_and_semantic_preference(self):
        for patch in (
            {"source": "proactive"},
            {"available_ops": []},
            {"navigation_progress": "opened_result"},
            {"recent_operations": []},
            {"recent_operations": [{"action": {"op": "open"}}]},
        ):
            self.assertIsNone(await self.proposal(**patch))
        for name, value in (
            ("editor", True),
            ("frame", replace(self.frame, foreground=False)),
            ("service", "gmail"),
            ("controls", [{"role": "AXSearchResult"}]),
        ):
            before = getattr(self.work.desktop, name)
            setattr(self.work.desktop, name, value)
            self.assertIsNone(await self.proposal())
            setattr(self.work.desktop, name, before)
        self.work.visual_decisions = False
        self.assertIsNone(await self.proposal())
        self.work.models.ask.assert_not_awaited()

    async def test_pixel_change_during_vote_and_interruption(self):
        async def changed(*args):
            self.work.desktop.frame = replace(self.frame, image="new-image")
            return {"choose": "L2", "follow": "yes"}

        self.work.models.ask.side_effect = changed
        self.assertIsNone(await self.proposal(source="speech"))
        self.work.desktop.frame = self.frame
        self.work.models.ask.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.proposal()
