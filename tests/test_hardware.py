"""Offline launcher checks. Never start Doppio or contact a provider."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from benchmark import hardware
from benchmark.audio import encode_wav


class HardwareChecks(unittest.IsolatedAsyncioTestCase):
    @patch.object(hardware, "synthesized_prompt", new_callable=AsyncMock)
    @patch.object(hardware, "diagnostic", new_callable=AsyncMock)
    async def test_monitor_plays_only_valid_local_pcm(self, call, tts):
        ready = dict(status_only=True, status="passed", monitor_supported=True)
        call.side_effect = [ready, ready, {"status": "passed"}, ready]
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "check.wav"
            sample.write_bytes(encode_wav(bytes(1000)))
            with self.assertRaises(ValueError):
                await hardware.check(monitor=sample)
            pcm = bytes(48000)
            sample.write_bytes(encode_wav(pcm))
            self.assertEqual((await hardware.check(monitor=sample))["status"], "passed")
            call.assert_awaited_with("--audio-check", "--monitor", samples=pcm, limit=75)
            sample.write_bytes(encode_wav(pcm)[:-10])
            with self.assertRaises(ValueError):
                await hardware.check(monitor=sample)
        tts.assert_not_awaited()

    @patch.object(hardware, "diagnostic", new_callable=AsyncMock)
    @patch.object(hardware, "synthesized_prompt", new_callable=AsyncMock)
    async def test_meter_is_exclusive_and_never_contacts_models(self, synthesis, call):
        call.return_value = {"status": "silent_input", "meter_only": True}
        self.assertEqual((await hardware.check(meter=True))["status"], "silent_input")
        for mode in ("status", "monitor"):
            with self.assertRaises(ValueError):
                await hardware.check(meter=True, **{mode: True})
        call.assert_awaited_once_with("--audio-check", "--meter", limit=60)
        synthesis.assert_not_awaited()

    @patch.object(hardware, "diagnostic", new_callable=AsyncMock)
    @patch.object(hardware, "synthesized_prompt", new_callable=AsyncMock)
    async def test_status_is_passive(self, synthesis, call):
        call.return_value = {"status": "microphone_denied", "status_only": True}
        self.assertEqual((await hardware.check(status=True))["status"], "microphone_denied")
        call.assert_awaited_once_with("--audio-check", "--status", limit=15)
        synthesis.assert_not_awaited()

    @patch.object(hardware, "diagnostic", new_callable=AsyncMock)
    async def test_permission_denial_blocks_monitor(self, call):
        call.return_value = {"status_only": True, "status": "microphone_denied"}
        self.assertEqual(
            (await hardware.check(monitor=Path("absent.wav")))["status"], "microphone_denied"
        )
        call.assert_awaited_once_with("--audio-check", "--status", limit=15)

    @patch("asyncio.create_subprocess_exec", new_callable=AsyncMock)
    async def test_cancel_terminates_child_and_waits_for_exit(self, launch):
        running = asyncio.Event()

        async def wait(_):
            running.set()
            await asyncio.Event().wait()

        launch.return_value = Mock(
            communicate=AsyncMock(side_effect=wait), returncode=None, wait=AsyncMock()
        )
        task = asyncio.create_task(hardware.diagnostic("--audio-check", "--meter"))
        await running.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        launch.return_value.terminate.assert_called_once()
        launch.return_value.wait.assert_awaited_once()

    @patch("asyncio.create_subprocess_exec", new_callable=AsyncMock)
    async def test_app_owns_permissions_and_unexpected_exit_is_reported(self, launch):
        def open_app(*args):
            self.assertEqual(args[0], "/usr/bin/open")
            self.assertIn("--diagnostic-owner", args)
            self.assertIn("-g", args)
            self.assertTrue(Path(args[args.index("--diagnostic-owner") + 1]).exists())
            self.assertEqual(Path(args[args.index("--stdin") + 1]).read_bytes(), b"")
            Path(args[args.index("--stdout") + 1]).write_text("")
            return Mock(communicate=AsyncMock(), returncode=0)

        launch.side_effect = open_app
        answer = await hardware.diagnostic("--audio-check", "--meter")
        self.assertEqual(answer["status"], "diagnostic_exited_without_report")
