import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from doppio.core.workflows.video import scan
from doppio.domain.actions import Scan
from doppio.domain.context import Conversation, Frame
from doppio.domain.decisions import Rejected


class LiveSearchContract(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, answers, budget, duration="18"):
        frame = Frame(1, "movie", "com.apple.QuickTimePlayerX", "image", 0)
        desktop = SimpleNamespace(
            frame=frame,
            dispatch=AsyncMock(return_value=duration),
            next_frame=AsyncMock(return_value=frame),
        )
        work = SimpleNamespace(
            desktop=desktop,
            visual_decisions=True,
            state=Conversation(),
            models=SimpleNamespace(ask=AsyncMock(side_effect=[{"match": a} for a in answers])),
            ui=Mock(),
        )
        with patch("doppio.core.workflows.video.asyncio.sleep", new_callable=AsyncMock):
            await scan(work, Scan(op="scan", subject="blue circle", samples=budget), frame)
        actions = [c.args[0] for c in desktop.dispatch.await_args_list]
        self.assertEqual(actions[0]["op"], "scan")
        self.assertTrue(all(a["op"] == "sample" for a in actions[1:]))
        self.assertLessEqual(len(actions) - 1, budget)
        return [a["seconds"] for a in actions[1:]], work.state.history[-1]["paused_candidate"]

    async def test_last_sample_hit_is_already_visible(self):
        self.assertEqual(await self.exercise(["no", "yes"], 2), ([0, 9], 9))

    async def test_refinement_reserves_last_seek_and_rechecks_landing(self):
        self.assertEqual(await self.exercise(["no", "yes", "no", "no"], 4), ([0, 9, 8.25, 9], None))

    async def test_untrusted_duration(self):
        for value in ("nan", "inf", "-1", "no document"):
            with self.assertRaises(Rejected):
                await self.exercise([], 4, value)
