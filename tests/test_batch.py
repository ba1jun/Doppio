import asyncio
import io
import struct
import unittest
import wave
from contextlib import aclosing
from unittest.mock import AsyncMock, MagicMock, patch

from pydantic import ValidationError

from doppio import batch
from doppio.config import Recognition, Synthesis
from doppio.models import Rejected
from doppio.speech import recognize, synthesize

SILENT = bytes(batch.BLOCK)
TALKING = struct.pack("<h", 2000) * 512


class Detector:
    def __init__(self):
        self.calls = 0
        self.awaiting = asyncio.Event()
        self.resumed = asyncio.Event()
        self.invalid = 0.01
        self.eot = 0.91

    async def open(self):
        pass

    async def ask(self, op, raw=b""):
        await asyncio.sleep(0)
        if op == "reset":
            return {}
        if op == "vad":
            return {"vad": float(raw == TALKING)}
        self.calls += 1
        self.awaiting.set()
        await self.resumed.wait()
        return {"eot": self.eot, "invalid": self.invalid}


def tts_config():
    return Synthesis(model="TTS", base_url="http://127.0.0.1:8001/v1", wire="batch")


class LocalBatch(unittest.IsolatedAsyncioTestCase):
    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_two_positive_blocks_do_not_cancel_work_and_onset_retains_audio(self, transcribe):
        cfg = Recognition(model="Qwen", base_url="http://localhost", wire="batch", silence_ms=128)
        queue, events, detector = asyncio.Queue(), [], Detector()
        transcribe.return_value = "corrected"
        task = asyncio.create_task(
            batch.listen(None, cfg, queue, lambda event, _: events.append(event), detector)
        )
        try:
            before = TALKING * 2 + SILENT * 4
            await queue.put(before + TALKING * 3 + SILENT * 4)
            await asyncio.wait_for(detector.awaiting.wait(), 1)
            await asyncio.sleep(0)
            self.assertEqual(events.count("start"), 1)
            transcribe.assert_awaited_once()
            self.assertEqual(
                transcribe.await_args.args[2], before[batch.BLOCK :] + TALKING * 3 + SILENT * 4
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_asr_language_is_an_optional_explicit_form_field(self):
        base = Recognition(model="ASR", base_url="http://localhost", wire="batch")
        self.assertEqual(base.language, "auto")
        with self.assertRaises(ValidationError):
            Recognition(model="ASR", base_url="http://localhost", language="bad language")
        for code in ("auto", "zh"):
            with patch("doppio.batch.aiohttp.FormData") as form:
                http = MagicMock()
                http.post.side_effect = TimeoutError
                with self.assertRaises(TimeoutError):
                    await batch.transcribe(http, base.model_copy(update={"language": code}), SILENT)
                fields = {
                    call.args[0]: call.args[1] for call in form.return_value.add_field.call_args_list
                }
                self.assertEqual(fields.get("language"), None if code == "auto" else code)

    def test_plaintext_opt_in_is_private_speech_only(self):
        url = "http://10.0.0.7/v1"
        args = dict(model="Qwen", wire="batch")
        with self.assertRaises(ValidationError):
            Recognition(base_url=url, **args)
        for bad in ("http://example.com", "http://169.254.1.12", "http://8.8.8.8/v1"):
            with self.assertRaises(ValidationError):
                Recognition(base_url=bad, allow_private_http=True, **args)
        c = Recognition(base_url=url, allow_private_http=True, **args)
        self.assertEqual(c.headers(), {})
        self.assertFalse(c.local)
        self.assertEqual(c.url("audio/transcriptions"), url + "/audio/transcriptions")
        keyed = Recognition(base_url=url, allow_private_http=True, api_key="test", **args)
        with self.assertRaises(ValueError):
            keyed.headers()

    async def start(self, *, short_turn=None):
        self.detector = Detector()
        self.events = []
        self.metrics = MagicMock()
        self.audio = asyncio.Queue()
        self.final = asyncio.Event()
        self.partial = asyncio.Event()
        self.resume = asyncio.Event()

        def heard(event, text):
            self.events.append((event, text))
            if event in ("partial", "final", "resume"):
                getattr(self, event).set()

        cfg = Recognition(model="Qwen", base_url="http://localhost", wire="batch", silence_ms=128)
        task = asyncio.create_task(
            recognize(None, cfg, self.audio, heard, self.detector, self.metrics, short_turn=short_turn)
        )

        async def close():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.addAsyncCleanup(close)
        # Arbitrary callback sizes must be reassembled without loss.
        raw = SILENT + TALKING * 3 + SILENT * 4
        for i in range(0, len(raw), 640):
            await self.audio.put(raw[i : i + 640])
        await asyncio.wait_for(self.detector.awaiting.wait(), 1)

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_resolved_short_turn_can_end_during_an_incomplete_sentence_vote(self, transcribe):
        transcribe.return_value = "向左"
        await self.start(short_turn=lambda text: text == "向左")
        await asyncio.wait_for(self.partial.wait(), 1)
        self.detector.eot = 0.1
        self.detector.resumed.set()
        # Four quiet blocks came with the initial speech. Ten more reach
        # 448 ms, while the ordinary EOT and maximum silence are still unmet.
        await self.audio.put(SILENT * 10)
        await asyncio.wait_for(self.final.wait(), 1)
        self.assertEqual(self.events[-1], ("final", "向左"))
        self.metrics.assert_any_call("short_turn_ready", 1)
        transcribe.assert_awaited_once()

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_resuming_before_short_pause_keeps_the_full_instruction(self, transcribe):
        transcribe.side_effect = ["left", "left side of the diagram"]
        await self.start(short_turn=lambda text: text == "left")
        await asyncio.wait_for(self.partial.wait(), 1)
        self.detector.resumed.set()
        # A positive EOT vote still cannot commit the arrow after 13 blocks.
        await self.audio.put(SILENT * 9 + TALKING * 6 + SILENT * 23)
        await asyncio.wait_for(self.final.wait(), 1)
        self.assertTrue(self.resume.is_set())
        self.assertEqual([s for k, s in self.events if k == "final"], ["left side of the diagram"])
        self.assertNotIn("short_turn_ready", [args[0] for args, _ in self.metrics.call_args_list])

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_uncertain_audio_cannot_use_a_short_turn_hint(self, transcribe):
        transcribe.side_effect = ["left", "left or right"]
        hint = MagicMock(return_value=True)
        await self.start(short_turn=hint)
        await asyncio.wait_for(self.partial.wait(), 1)
        self.detector.invalid = 0.2
        self.detector.resumed.set()
        await self.audio.put(SILENT * 12 + TALKING * 4 + SILENT * 23)
        await asyncio.wait_for(self.final.wait(), 1)
        self.assertEqual([s for k, s in self.events if k == "final"], ["left or right"])
        hint.assert_not_called()

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_resumption_invalidates_speculation(self, transcribe):
        transcribe.side_effect = ["first half", "the corrected instruction"]
        await self.start()
        await asyncio.wait_for(self.partial.wait(), 1)
        self.assertFalse(self.final.is_set())
        await self.audio.put(TALKING * 2 + SILENT * 4)
        await asyncio.wait_for(self.resume.wait(), 1)
        self.detector.resumed.set()
        await asyncio.wait_for(self.final.wait(), 1)
        self.assertEqual(
            [x for x in self.events if x[0] == "final"], [("final", "the corrected instruction")]
        )
        self.assertEqual(self.events.count(("start", "")), 1)
        self.assertEqual(self.detector.calls, 2)
        self.assertGreater(
            len(transcribe.await_args_list[1].args[2]), len(transcribe.await_args_list[0].args[2])
        )

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_short_opening_resume_after_positive_turn_vote(self, transcribe):
        transcribe.side_effect = ["Good morning", "Good morning, can you hear me?", "Larger"]
        await self.start()
        await asyncio.wait_for(self.partial.wait(), 1)
        self.detector.resumed.set()
        await self.audio.put(SILENT * 14)
        await asyncio.sleep(0.02)
        self.assertFalse(self.final.is_set())
        await self.audio.put(TALKING * 35 + SILENT * 17)
        await asyncio.wait_for(self.final.wait(), 0.4)
        self.assertEqual(self.events[-1], ("final", "Good morning, can you hear me?"))
        self.assertEqual(self.events.count(("start", "")), 1)
        self.final.clear()
        await self.audio.put(TALKING * 3 + SILENT * 4)
        await asyncio.wait_for(self.final.wait(), 0.4)
        self.assertEqual(self.events[-1], ("final", "Larger"))

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_followup_resumes_mid_clause_after_positive_vote(self, transcribe):
        transcribe.side_effect = ["Hello", "Move this", "Move this and change the background"]
        await self.start()
        self.detector.resumed.set()
        await self.audio.put(SILENT * 18)
        await asyncio.wait_for(self.final.wait(), 0.4)
        self.final.clear()
        self.partial.clear()
        # The first clause lasts under a second. A fixed long-phrase cutoff
        # would have committed this partial request before speech resumed.
        await self.audio.put(TALKING * 13 + SILENT * 16)
        await asyncio.wait_for(self.partial.wait(), 0.4)
        await asyncio.sleep(0.02)
        self.assertFalse(self.final.is_set())
        await self.audio.put(TALKING * 20 + SILENT * 17)
        await asyncio.wait_for(self.final.wait(), 0.4)
        self.assertEqual(self.events.count(("start", "")), 2)
        self.assertEqual(
            [s for kind, s in self.events if kind == "final"],
            ["Hello", "Move this and change the background"],
        )

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_short_opening_has_a_bounded_hold(self, transcribe):
        transcribe.return_value = "Hi"
        await self.start()
        self.detector.resumed.set()
        await self.audio.put(SILENT * 18)
        await asyncio.wait_for(self.final.wait(), 0.4)
        self.assertEqual(self.events[-1], ("final", "Hi"))

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_invalid_sound_drops_asr_text(self, transcribe):
        transcribe.return_value = "should never commit"
        await self.start()
        self.detector.invalid = 0.99
        self.detector.resumed.set()
        await asyncio.wait_for(self.final.wait(), 1)
        self.assertEqual(self.events[-1], ("final", ""))

    async def test_wav_payload(self):
        with wave.open(io.BytesIO(batch.wav(TALKING)), "rb") as f:
            self.assertEqual(f.getframerate(), 16000)
            self.assertEqual(f.readframes(f.getnframes()), TALKING)

        def response(rate):
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as file:
                file.setparams((1, 2, rate, 0, "NONE", "NONE"))
                file.writeframes(TALKING * 5)

            async def chunks(n):
                yield buffer.getvalue()

            client = MagicMock()
            resp = client.post.return_value.__aenter__.return_value
            resp.status = 200
            resp.content.iter_chunked = chunks
            return client

        client = response(24000)
        blocks = [b async for b in synthesize(client, tts_config(), "One. Two!")]
        self.assertEqual(b"".join(blocks), TALKING * 10)
        self.assertTrue(all(len(b) <= 3840 for b in blocks))
        self.assertEqual(
            [c.kwargs["json"]["input"] for c in client.post.call_args_list], ["One.", "Two!"]
        )
        self.assertFalse(client.post.call_args.kwargs["json"]["stream"])
        with self.assertRaises(Rejected):
            await batch.clip(response(16000), tts_config(), "Wrong rate", {})

    @patch("doppio.batch.clip", new_callable=AsyncMock)
    async def test_only_the_unplayed_phrase_can_be_requested_again(self, clip):
        clip.side_effect = [TALKING, batch.LocalAudioError(22, status=503), SILENT]
        blocks = [b async for b in synthesize(None, tts_config(), "One. Two.")]
        self.assertEqual(b"".join(blocks), TALKING + SILENT)
        self.assertEqual([c.args[2] for c in clip.await_args_list], ["One.", "Two.", "Two."])

    @patch("doppio.batch.clip", new_callable=AsyncMock)
    async def test_retry_stops_after_one_attempt_and_never_repeats_a_rejection(self, clip):
        for error, attempts in [
            (batch.LocalAudioError(22, status=401), 1),
            (batch.LocalAudioError(22, status=400), 1),
            (batch.LocalAudioError(56), 2),
            (batch._RetryableClip("Incomplete TTS audio"), 2),
            (Rejected("Wrong format"), 1),
        ]:
            clip.reset_mock()
            clip.side_effect = error
            with self.subTest(attempts=attempts), self.assertRaises(Rejected):
                await anext(synthesize(None, tts_config(), "One."))
            self.assertEqual(clip.await_count, attempts)

    async def test_cancel_stops_lookahead(self):
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def clip(_, cfg, phrase, voice):
            if phrase == "One.":
                return TALKING * 6
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with patch("doppio.batch.clip", clip):
            async with aclosing(synthesize(None, tts_config(), "One. Two. Three.")) as source:
                await anext(source)
                await asyncio.wait_for(started.wait(), 1)
            self.assertTrue(stopped.is_set())
