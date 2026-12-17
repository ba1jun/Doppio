"""In-memory protocol checks for the browser benchmark. No subprocess or network."""

import json
import unittest
from unittest.mock import AsyncMock, patch

from benchmark import continuous_browser as browser


def proposal(op, *, routine=True, **fields):
    return {"event": "action", "routine": routine, "action": {"op": op, **fields}}


def script():
    events = [
        proposal("search", query="Tile Shift online"),
        proposal("press", id=f"{13:016x}"),
        proposal("press", id="2" * 16),
        {"event": "idle"},
    ]
    for directions in (
        ["left"],
        ["down"],
        ["left", "down", "left", "up", "left", "down", "right", "up", "left", "down", "right"],
    ):
        if directions != ["down"]:
            events.append(proposal("play", directions=directions, autonomous=False, interval_ms=60))
        events.extend(proposal("move", routine=False, direction=key) for key in directions)
        events.append({"event": "idle"})
    return events


class SimulatedController:
    def __init__(self, events):
        self.events = iter(events)
        self.samples = []
        self.epoch = self.seq = self.time = self.starts = 0
        self.receipts = []
        self.sent = []
        self.frames = []
        self.controls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def start(self, app, **kwargs):
        self.starts += 1
        self.epoch += 1
        self.app = app
        self.channel = app + ":benchmark"

    def elapsed(self):
        self.time += 1
        return self.time

    async def wait(self, *names, limit_s):
        while True:
            item = next(self.events)
            if isinstance(item, Exception):
                raise item
            self.observer(item)
            if item["event"] in names:
                return item

    async def frame(self, data):
        self.seq += 1
        self.frames.append(data)

    async def send(self, event, **body):
        if event == "say":
            self.sent.append((self.epoch, body["text"]))
        if event == "controls":
            self.controls.append(body)

    async def receipt(self, event, info):
        self.receipts.append(event["action"]["op"])


class BrowserSessionTests(unittest.IsolatedAsyncioTestCase):
    async def run_script(self, events):
        client = SimulatedController(events)

        def controller(*, source, observer):
            self.assertTrue(source)
            client.observer = observer
            return client

        with (
            patch.object(browser, "Controller", controller),
            patch("benchmark.navigation_steps.asyncio.sleep", new=AsyncMock()),
        ):
            result = await browser.trial(source=True)
        return result, client

    async def test_one_session_and_exact_silent_moves_with_and_without_bindings(self):
        report, client = await self.run_script(script())
        self.assertTrue(report["passed"])
        self.assertEqual(client.starts, 1)
        self.assertEqual({epoch for epoch, _ in client.sent}, {1})
        self.assertEqual(
            [text for _, text in client.sent[1:]],
            ["Left", "向下", "Left, down, left, up, left, down, right, up, left, down, right."],
        )
        self.assertEqual(report["completed_turns"], 4)
        self.assertEqual([len(row["move_ms"]) for row in report["rows"]], [1, 1, 11])
        self.assertEqual(report["moves"], 13)
        self.assertEqual(report["actions"], len(client.receipts))
        self.assertEqual(report["host_actions"], 0)
        self.assertEqual(client.receipts.count("play"), 2)
        # One new board after opening, two bindings, thirteen moves.
        self.assertEqual(len(set(client.frames[-16:])), 16)
        self.assertTrue(all(c["service"] == "other" and not c["items"] for c in client.controls[-16:]))
        self.assertNotIn("Tile Shift", json.dumps(report))

    async def test_invalid_binding_is_never_acknowledged(self):
        for mismatch in (
            proposal("play", autonomous=True, directions=["left"]),
            proposal("play", autonomous=False, directions=["left", "right"]),
            proposal("play", autonomous=False, directions=["left"], routine=False),
        ):
            events = script()
            events[4] = mismatch
            result, client = await self.run_script(events)
            self.assertFalse(result["passed"])
            self.assertEqual(client.receipts, ["search", "press", "press"])

    async def test_wrong_direction_and_extra_input_are_terminal(self):
        events = script()
        events[-2] = proposal("move", direction="left")
        report, client = await self.run_script(events)
        self.assertFalse(report["passed"])
        self.assertEqual(report["moves"], 12)
        self.assertEqual(client.receipts.count("move"), 12)
        events = script()
        events.insert(3, proposal("move", direction="left"))
        report, client = await self.run_script(events)
        self.assertFalse(report["passed"])
        self.assertEqual(len(client.sent), 1)
        self.assertNotIn("move", client.receipts)

    async def test_does_not_echo_unexpected_replies_or_errors(self):
        for item in ({"event": "reply", "text": "never emit this"}, RuntimeError("never emit this")):
            events = script()
            events.insert(6, item)
            report, _ = await self.run_script(events)
            self.assertFalse(report["passed"])
            self.assertEqual(report["replies"] + report["errors"], 1)
            self.assertNotIn("never emit this", json.dumps(report))
