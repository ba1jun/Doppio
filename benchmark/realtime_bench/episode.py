"""Tide's typed HTTP transport, one outstanding controller effect at a time."""

import asyncio
import time
import uuid
from contextlib import AsyncExitStack

from benchmark.agent import GuestModels
from benchmark.interruption import metered
from doppio.models import Rejected

from .adapter import INPUT_TYPES, Controller, guest_ops, screen
from .environment import ProtocolError
from .metrics import Trace


async def cancel(endpoint, action_id, trace):
    reply = await endpoint.call("cancel", {"action_ids": [action_id]})
    if reply.get("cancelled") == [action_id] and reply.get("started") == []:
        trace.record("cancelled_before_start")
        return True
    if reply.get("started") == [action_id] and reply.get("cancelled") == []:
        trace.record("already_started")
        return False
    raise ProtocolError("Ambiguous cancellation")


class Episode:
    def __init__(self, endpoint, sheet, controller, trace, profile):
        self.endpoint = endpoint
        self.sheet = sheet
        self.streaming = sheet["rules"] == "streaming"
        self.controller = controller
        self.trace = trace
        self.profile = profile
        self.read = None
        self.packet = None
        self.ack = None
        self.stopped = None if controller else "observer"
        self.end = None
        self.idle = None

    async def stop(self, reason):
        if self.stopped:
            return
        self.stopped = reason
        controller = self.controller
        try:
            if self.streaming and controller.pending and not self.end:
                await cancel(self.endpoint, controller.pending, self.trace)
        finally:
            await controller.close()

    async def look(self):
        body = {}
        if self.streaming and self.packet:
            body["newer_than"] = self.packet["frame_id"]
        if self.ack is not None:
            body["acknowledge"] = self.ack
        t = time.monotonic()
        packet = await self.endpoint.call("look", body)
        self.trace.record("look_ms", (time.monotonic() - t) * 1000)
        return packet

    async def receive(self, packet, *, settled=None):
        self.ack = None
        if packet["kind"] == "ended":
            if self.packet is None:
                raise ProtocolError("Episode ended before the first observation")
            self.end = packet["cause"]
            if settled:
                self.controller.settle(settled[0], received_at=settled[1])
            return
        if packet["kind"] == "turn_settled" and not self.streaming:
            self.ack = packet["decision"]["decision_id"]
            await self.stop("turn_expired")
            return
        if packet["kind"] != "frame" or "page" in packet:
            raise ProtocolError("Unexpected view")
        if not self.streaming and not packet.get("decision_id"):
            raise ProtocolError("Missing decision")
        if not self.packet:
            self.trace.record("first_view")
            self.trace.size = packet["geometry"]["image_size"]
            if not self.controller:
                screen(packet, self.profile)
        self.packet = packet
        if self.stopped:
            return
        c = self.controller
        # Tide has no input timestamp on the capture clock. Publish pixels from
        # this look before its receipts so only a later change can verify input.
        received = time.monotonic()
        c.observe_frame(packet)
        results = packet.get("results", [])
        if settled:
            if results:
                raise ProtocolError("Conflicting streaming receipts")
            result, received = settled
            results = [result]
        for result in results:
            c.settle(result, received_at=received)
            if c.stop:
                await self.stop(c.stop)
                return
        if packet.get("user_messages"):
            self.idle = None
        c.listen(packet, self.sheet["goal"])
        if c.revoked():
            await self.stop("revoked")

    async def post(self, body):
        before = time.monotonic()
        response = await self.endpoint.call("act", body)
        received = time.monotonic()
        self.trace.record("act_ms", (received - before) * 1000)
        return response, received

    async def stream_act(self, body):
        # Only the transport runs concurrently. Keep a single writer for the
        # controller, including revocation while the act reply is in flight.
        post = asyncio.create_task(self.post(body))
        try:
            while not post.done():
                if self.read is None:
                    self.read = asyncio.create_task(self.look())
                await asyncio.wait((post, self.read), return_when=asyncio.FIRST_COMPLETED)
                if post.done():
                    break
                packet = self.read.result()
                self.read = None
                await self.receive(packet)
                if self.end or self.stopped:
                    return None
            return post.result()
        finally:
            post.cancel()
            await asyncio.gather(post, return_exceptions=True)

    async def submit(self, event=None, *, monitor=False):
        c = self.controller
        frame = self.packet
        if event is not None:
            if event["event"] == "idle":
                # The public user may speak again while the referee is running.
                if event.get("turn", c.session.turn) == c.session.turn:
                    self.idle = "question" if c.question else "idle"
                    self.trace.record(self.idle)
                return
            if event["event"] == "stop":
                await self.stop("controller_error")
                return
            if event["event"] not in ("action", "wait"):
                raise ProtocolError("Unknown session event")
            if event["event"] == "wait" and self.streaming:
                return
        effect = event is not None and event["event"] == "action"
        if effect:
            try:
                action = c.prepare(event)
            except Rejected:
                await self.stop("stale_or_rejected")
                return
            if action["type"] not in self.sheet["action_types"]:
                c.pending = None
                await self.stop("unsupported")
                return
            aid = c.pending
            self.trace.action(action)
        else:
            action = {"type": "no_action"}
            aid = uuid.uuid4().hex
        body = {
            "seat_id": self.sheet["seat_id"],
            "action_id": aid,
            "basis_frame_id": frame["frame_id"],
            "action": action,
        }
        if not self.streaming:
            body["decision_id"] = frame["decision_id"]
        if monitor:
            reply = await self.stream_act(body)
            if reply is None:
                return
            response, received = reply
        else:
            response, received = await self.post(body)
        kind = response["kind"]
        if kind == "ended":
            self.end = response["cause"]
            return
        if kind == "rejected":
            if not effect:
                raise ProtocolError("Empty turn rejected")
            c.pending = None
            self.trace.record("input_refused")
            await self.stop("input_refused")
            return
        if self.streaming:
            if response.get("action_id") != aid:
                raise ProtocolError("Wrong streaming receipt")
            if kind in ("received", "executing"):
                return
            if kind != "settled":
                raise ProtocolError("Unknown streaming receipt")
            if self.read is not None and response["execution"]["status"] == "applied":
                # A concurrent look can finish before this act. Consume that
                # packet before exposing the receipt to the desktop controller.
                return response, received
            result = response
        else:
            if kind != "turn_settled":
                raise ProtocolError("Missing turn outcome")
            result = response["decision"]
            if result["decision_id"] != frame["decision_id"]:
                raise ProtocolError("Wrong turn")
            self.ack = result["decision_id"]
            if result["reply"] != "accepted":
                await self.stop("turn_expired")
                return
        if effect:
            c.settle(result)
            if c.stop:
                await self.stop(c.stop)

    async def run(self):
        c = self.controller
        event = None
        try:
            if c:
                c.start()
            while not self.end:
                if self.read is None and (self.streaming or self.packet is None or self.ack is not None):
                    self.read = asyncio.create_task(self.look())
                if (
                    self.packet
                    and not self.stopped
                    and event is None
                    and (self.streaming or (self.read is None and not self.idle))
                ):
                    event = asyncio.create_task(c.events.get())
                if self.read is None and event is None:
                    # The referee owns the clock. Settle empty turns without generating input.
                    await asyncio.sleep(0.25)
                    await self.submit()
                    continue
                ready, _ = await asyncio.wait(
                    [t for t in (self.read, event) if t], return_when=asyncio.FIRST_COMPLETED
                )
                if self.read in ready:
                    await self.receive(self.read.result())
                    self.read = None
                if event in ready:
                    if not self.end and not self.stopped:
                        settled = await self.submit(event.result(), monitor=self.streaming)
                        if settled:
                            await self.receive(await self.read, settled=settled)
                            self.read = None
                    event = None
            return self.end
        finally:
            for task in (self.read, event):
                if task:
                    task.cancel()
            await asyncio.gather(*(t for t in (self.read, event) if t), return_exceptions=True)
            await self.stop((self.idle or "referee") if self.end else "aborted")


async def play(endpoint, cfg, mode, profile, record):
    await endpoint.check_mcp(mode == "streaming")
    record["mcp"] = True
    sheet = await endpoint.call("sheet")
    if (
        sheet["rules"] != mode
        or sheet["clock"] != "wall"
        or sheet["observation"] != "screenshot"
        or sheet["protocol_version"] != "0.3.0"
        or sheet.get("tempo", 1) != 1
        or "max_cost_usd" in sheet
    ):
        raise ProtocolError("Unexpected rules")
    offered = set(sheet["action_types"])
    record["mapped_inputs"] = sorted(offered & INPUT_TYPES)
    record["unmapped_inputs"] = sorted(offered - INPUT_TYPES - {"wait"})
    limit = sheet["time_limit_s"]
    record["time_limit_s"] = limit
    record["input_fps"] = sheet.get("input_fps")
    record["env_fps"] = sheet.get("env_fps")
    trace = Trace()
    async with AsyncExitStack() as stack:
        c = None
        if cfg:
            stack.enter_context(metered(trace.calls))
            models = await stack.enter_async_context(GuestModels(cfg, trace.record))
            models.guest_ops = guest_ops(offered)
            c = Controller(models, profile, trace)
            c.instructions += f" The guest has a {limit:g} second wall-clock limit."
            if sheet.get("keys"):
                c.instructions += " Declared guest keys are " + ", ".join(sheet["keys"]) + "."
        episode = Episode(endpoint, sheet, c, trace, profile)
        try:
            async with asyncio.timeout(limit + 30):
                record["end"] = await episode.run()
        finally:
            record["policy"] = trace.summary(episode.stopped)
            record["image_size"] = getattr(trace, "size", None)
