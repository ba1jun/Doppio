"""Annotation operations must be atomic and inert outside their presentation scope."""

import base64
import io
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image
from pydantic import ValidationError

from doppio.actions import Captions, Mark, Overlay, Plan
from doppio.domain.actions import CAPTION_ID
from doppio.domain.annotations import PointerObservation, path_geometry
from doppio.domain.context import Conversation
from doppio.domain.decisions import Rejected
from doppio.providers.gateway import Models
from doppio.providers.responses import Responses
from doppio.providers.vision import review_point, target_detail


class Teaching(unittest.IsolatedAsyncioTestCase):
    async def test_inspection_uses_explicit_json_input_and_permits_no_actions(self):
        provider = AsyncMock()
        provider._json.return_value = '{"status":"hit","observation":"visible square"}'
        with patch("doppio.providers.responses.target_detail", return_value=("jpeg", "jpg")):
            result = await Responses.inspect_pointer(provider, {"app": "example"}, "frame", (0.5, 0.5))
        self.assertEqual(result.status, "hit")
        self.assertIn("JSON", provider._json.await_args.args[1])
        with self.assertRaises(ValidationError):
            PointerObservation.model_validate({"status": "hit", "observation": "visible", "op": "click"})

    async def test_visual_and_semantic_checks_are_required_for_every_single_pointer(self):
        models = AsyncMock()
        plan = Plan(
            alternatives=[
                Overlay(op="overlay", marks=[Mark(id="a", shape="ring", x=0.25, y=0.6, text="Tool")])
            ]
        )
        state = {"source": "typed", "current_request": "Teach the next step", "app": "editor"}
        for status in ("miss", "unclear"):
            models._reasoning.inspect_pointer.return_value = PointerObservation(
                status=status, observation="Other item"
            )
            with self.assertRaises(Rejected):
                await Models.select(models, plan, state, "original")
        models.ask.assert_not_called()
        models._reasoning.inspect_pointer.return_value = PointerObservation(
            status="hit", observation="Tool icon"
        )
        for matches, safe in (("no", "allow"), ("yes", "deny")):
            models.ask.return_value = dict(matches=matches, safe=safe)
            with self.assertRaises(Rejected):
                await Models.select(models, plan, state, "original")
        models.ask.return_value = {"matches": "yes", "safe": "allow"}
        self.assertEqual(await Models.select(models, plan, state, "original"), plan.alternatives[0])
        self.assertEqual(
            models._reasoning.inspect_pointer.await_args.args[1:], ("original", (0.25, 0.6))
        )
        self.assertEqual(models.ask.await_args.args[0]["observed_at_pointer"], "Tool icon")
        self.assertEqual(set(models.ask.await_args.args[1]), {"matches", "safe"})


class Annotations(unittest.TestCase):
    def test_review_lens_uses_tip_without_replacing_original_or_hiding_edge(self):
        tip = {"x": 1.0, "y": 1.0}
        arrow = {"shape": "arrow", "x": 0.2, "y": 0.5, "end": tip}
        ring = {"shape": "ring", **tip}
        for marks, expected in [
            ([arrow], (1, 1)),
            ([ring], (1, 1)),
            ([arrow, ring], None),
            ([{"shape": "arrow", "target": "word", "x": 0, "y": 0}], None),
            ([], None),
        ]:
            candidate = Overlay(
                op="overlay", clear=True, marks=[Mark(id=str(i), **m) for i, m in enumerate(marks)]
            )
            self.assertEqual(review_point(candidate), expected)
        buf = io.BytesIO()
        view = Image.new("RGB", (1536, 1256), "black")
        view.paste("white", (1528, 1248, 1536, 1256))
        view.save(buf, "PNG")
        data, fmt = target_detail(base64.b64encode(buf.getvalue()).decode(), (1, 1))
        with Image.open(io.BytesIO(base64.b64decode(data))) as pair:
            self.assertEqual(fmt, "jpg")
            self.assertLessEqual(max(pair.size), 1568)
            self.assertGreaterEqual(min(pair.size), 280)
            self.assertGreater(min(pair.getpixel((pair.width // 2 + 477, pair.height - 43))), 220)
            self.assertLess(max(pair.getpixel((pair.width // 2, pair.height - 43))), 20)
            self.assertLess(max(pair.getpixel((pair.width // 2, 20))), 20)

    def test_geometry_matches_visible_nonzero_segments(self):
        path = Mark(
            id="a",
            shape="path",
            x=0.1,
            y=0.1,
            points=[
                {"x": 0.2, "y": 0.4},
                {"x": 0.2, "y": 0.4},
                {"x": 0.2, "y": 0.1},
                {"x": 0.0, "y": 0.1},
            ],
        )
        summary = path_geometry(path)
        self.assertEqual(summary["straight_segments"], 3)
        self.assertEqual(summary["directions"], ["down right", "up", "left"])
        self.assertEqual(summary["horizontal_range"], [0.0, 0.2])
        self.assertEqual(summary["location"], "upper left")
        self.assertEqual(summary["direction_reversals"], {"horizontal": 0, "vertical": 1})

    def test_label_arrows_must_reference_a_visible_ordinary_label(self):
        scene = Conversation()
        linked = Mark(id="a", shape="arrow", x=0.1, y=0.2, target="word")
        word = Mark(id="word", text="Tea", x=0.6, y=0.2)
        with self.assertRaises(Rejected):
            scene.update(Overlay(op="overlay", marks=[linked]))
        with self.assertRaises(ValidationError):
            Mark(id="a", shape="arrow", x=0.1, y=0.2, target=CAPTION_ID)
        scene.update(Overlay(op="overlay", marks=[linked, word]))
        self.assertEqual(scene.marks["a"]["target"], "word")
        scene.update(Overlay(op="overlay", remove=["word"]))
        self.assertFalse(scene.marks)

    def test_strokes_and_shape_requirements(self):
        p = {"x": 0.6, "y": 0.2}
        for shape, fields in (
            ("check", {}),
            ("ring", {}),
            ("arrow", {}),
            ("arrow", {"end": p}),
            ("box", {"end": p}),
            ("line", {"end": p}),
            ("path", {"points": [p] * 64}),
        ):
            Mark(id="a", x=0.5, y=0.5, shape=shape, stroke=1.5, **fields)
        for fields in (
            {"text": " "},
            {"shape": "arrow", "end": {"x": 0.5, "y": 0.5}},
            {"shape": "box"},
            {"shape": "line"},
            {"shape": "path"},
            {"shape": "ring", "end": p},
            {"shape": "line", "end": {"x": -0.01, "y": 0.2}},
            {"shape": "path", "points": [p] * 65},
            {"shape": "check", "points": [p]},
            {"shape": "box", "end": {"x": 0.5, "y": 0.2}},
            {"shape": "ring", "stroke": float("nan")},
            {"shape": "ring", "color": "#000000ff"},
            {"shape": "ring", "background": "url(...)"},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                Mark(id="a", x=0.5, y=0.5, **fields)

    def test_atomic_partial_edits_and_separate_subtitles(self):
        s = Conversation()
        s.caption_reply(
            "Words", Captions(op="captions", enabled=True, color="#F1FAEE", background="navy")
        )
        ring = Mark(id="target", x=0.91, y=0.72, shape="ring", text="Click here", stroke=4)
        title = Mark(id="words", x=0.1, y=0.2, text="Title", color="green", background="#011B11")
        s.update(Overlay(op="overlay", marks=[ring, title]))
        s.update(Overlay(op="overlay", changes=[{"id": "words", "background": "blue"}]))
        self.assertEqual(s.marks["words"], title.model_dump(exclude_none=True) | {"background": "blue"})
        s.update(Overlay(op="overlay", changes=[{"id": "words", "color": "#AA00bb"}]))
        self.assertEqual(s.marks["words"]["background"], "blue")
        self.assertEqual(s.marks["target"], ring.model_dump(exclude_none=True))
        old = s.visible()
        for change in ({"id": "missing", "color": "white"}, {"id": "words", "text": " "}):
            with self.assertRaises(Rejected):
                s.update(Overlay(op="overlay", remove=["target"], changes=[change]))
            self.assertEqual(s.visible(), old)
        s.update(Overlay(op="overlay", remove=["words"]))
        self.assertEqual(list(s.marks), ["target"])
        s.update(Overlay(op="overlay", clear=True))
        self.assertEqual(s.visible(), [old[-1]])

    def test_rejects_conflicts_spoofing_and_overfull_scene(self):
        for invalid in (
            {},
            {"changes": [{"id": CAPTION_ID, "color": "red"}]},
            {"remove": [CAPTION_ID]},
            {"changes": [{"id": "title"}]},
            {"changes": [{"id": "a", "x": 0.7}]},
            {"remove": ["a", "a"]},
            {"remove": ["a"], "clear": True},
            {"changes": [{"id": "a", "color": "red"}], "remove": ["a"]},
        ):
            with self.assertRaises(ValidationError):
                Overlay(op="overlay", **invalid)
        state = Conversation()
        for i in range(24):
            state.update(Overlay(op="overlay", marks=[Mark(id=str(i), x=0, y=1, shape="ring")]))
        with self.assertRaises(Rejected):
            state.update(Overlay(op="overlay", marks=[Mark(id="extra", x=0, y=1, shape="ring")]))
        self.assertEqual(len(state.marks), 24)
