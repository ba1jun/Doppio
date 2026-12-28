"""Map the public Tide screen and typed actions onto the product session."""

import base64
import hashlib
import math
import time

from benchmark.agent import CONTROL_PACE, GuestSession, observation, routine_input
from doppio.models import Rejected

from .environment import ProtocolError


def screen(packet, profile):
    source = packet["screenshot"]
    if len(source["data"]) > 12_000_000:
        raise ProtocolError("Oversized screenshot")
    raw = base64.b64decode(source["data"], altchars=b"-_", validate=True)
    if hashlib.sha256(raw).hexdigest() != source["sha256"]:
        raise ProtocolError("Corrupt screenshot")
    size, image, _ = observation(base64.b64encode(raw).decode(), profile)
    geo = packet["geometry"]
    if tuple(geo["image_size"]) != size or len(image) > 3_000_000:
        raise ProtocolError("Bad image dimensions")
    sw, sh = geo["screen_size"]
    left, top, right, bottom = geo["capture_bbox_screen"]
    if not (0 <= left < right <= sw <= 16384 and 0 <= top < bottom <= sh <= 16384):
        raise ProtocolError("Invalid capture region")
    return image


BUTTONS = {"left": "click", "right": "right_click", "double": "double_click"}
INPUT_TYPES = frozenset(BUTTONS.values()) | {"drag", "scroll", "key", "type"}


def guest_ops(offered):
    # Keep the controller's local wait and terminal operations. Tide owns the clock and end.
    inputs = INPUT_TYPES.intersection(offered)
    ops = set(inputs) & {"drag", "scroll", "key", "type"}
    if inputs.intersection(BUTTONS.values()):
        ops.add("click")
    return ops | {"wait", "ask", "done", "fail"}


def pixel(point, geo):
    w, h = geo["image_size"]
    sw, sh = geo["screen_size"]
    x0, y0, x1, y1 = geo["capture_bbox_screen"]
    # Match Tide's FrameGeometry mapping of screenshot pixels.
    x = round(x0 + round(point.x * (w - 1)) * (x1 - x0) / w)
    y = round(y0 + round(point.y * (h - 1)) * (y1 - y0) / h)
    return min(x, sw - 1), min(y, sh - 1)


def translate(action, geo):
    kind = action.op
    if kind == "drag":
        x1, y1 = pixel(action, geo)
        x2, y2 = pixel(action.end, geo)
        if (x1, y1) == (x2, y2):
            raise Rejected("Empty guest drag")
        params = dict(x1=x1, y1=y1, x2=x2, y2=y2)
    elif kind in ("click", "scroll"):
        x, y = pixel(action, geo)
        params = {"x": x, "y": y}
        if kind == "click":
            kind = BUTTONS.get(action.button)
            if not kind:
                raise Rejected("Unsupported guest button")
        else:
            params.update(dx=0, dy=action.lines)
    elif kind == "key":
        if "cmd" in action.modifiers or action.origin is not None:
            raise Rejected("Native shortcut")
        mods = list(action.modifiers)
        key = {
            "minus": "-",
            "plus": "=",
            "comma": ",",
            "period": ".",
            "slash": "/",
            "backslash": "\\",
        }.get(action.key, action.key)
        if action.key == "plus" and "shift" not in mods:
            mods.append("shift")
        params = {"key": "+".join([*mods, key])}
    elif kind == "type":
        params = {"text": action.text}
    else:
        raise Rejected("Unsupported guest input")
    return {"type": kind, "parameters": params}


class Controller(GuestSession):
    """One writer for frames and receipts. Never run an OSWorld command string."""

    def __init__(self, models, profile, trace):
        super().__init__(models, profile)
        self.trace = trace
        self.used = set()
        self.frame_id = None
        self.capture = None
        self.deadline = None
        self.digest = None
        self.turn_sent = None
        self.sent_at = None
        self.geometry = None
        self.stop = None

    def start(self):
        self.accept(
            "control",
            mode="start",
            control=True,
            continuous=True,
            apps=[],
            pace=CONTROL_PACE,
            instructions=self.instructions,
            effort=self.effort,
        )

    def observe_frame(self, packet):
        stamp = packet["captured_at"]["seconds"]
        if not math.isfinite(stamp) or (self.capture is not None and stamp < self.capture):
            raise ProtocolError("Out-of-order frame")
        if packet["frame_id"] == self.frame_id:
            if (
                stamp != self.capture
                or packet["geometry"] != self.geometry
                or packet["screenshot"]["sha256"] != self.digest
            ):
                raise ProtocolError("Changed frame identity")
        else:
            before = time.monotonic()
            image = screen(packet, self.profile)
            self.trace.record("preprocess_ms", (time.monotonic() - before) * 1000)
            self.frame_id = packet["frame_id"]
            self.digest = packet["screenshot"]["sha256"]
            remaining = packet["remaining_s"]
            if not math.isfinite(remaining) or remaining < 0:
                raise ProtocolError("Invalid remaining time")
            self.deadline = before + remaining
            self.geometry = packet["geometry"]
            self.capture = stamp
            self.seq += 1
            self.accept("frame", app="Ubuntu", window="guest", seq=self.seq, image=image)
            self.observed.set()

    def listen(self, packet, goal):
        if not self.request:
            self.request = goal
            self.accept("say", text=goal)
        for message in packet.get("user_messages", []):
            self.question = False
            self.models.finished = False
            self.request = message["text"]
            self.accept("say", text=self.request)

    def prepare(self, event):
        frame = self.session.frame
        if (
            not frame
            or not self.session.active
            or self.pending is not None
            or event.get("epoch") != self.session.epoch
            or event["turn"] != self.session.turn
            or event["id"] not in self.session.pending
            or event["id"] in self.used
            or time.monotonic() >= self.deadline
            or event.get("approval")
            or event["seq"] != self.seq
            or time.monotonic() - frame.received > 12
        ):
            self.trace.record("stale_or_revoked")
            raise Rejected("Proposal no longer dispatchable")
        action = translate(
            routine_input(event, frame, allow_drag="drag" in self.models.guest_ops), self.geometry
        )
        self.turn_sent = self.session.turn
        self.pending = event["id"]
        self.used.add(self.pending)
        self.sent_at = time.monotonic()
        return action

    def revoked(self):
        return self.pending is not None and (
            self.pending not in self.session.pending
            or self.turn_sent != self.session.turn
            or not self.session.active
        )

    def settle(self, result, *, received_at=None):
        if not self.pending or self.pending != result.get("action_id") or self.revoked():
            raise ProtocolError("Unmatched receipt")
        if result["execution"]["status"] != "applied":
            self.trace.record("input_not_applied")
            self.pending = None
            self.stop = "not_applied"
            return
        received = time.monotonic() if received_at is None else received_at
        self.trace.receipt(self.sent_at, received)
        self.accept("receipt", id=self.pending, result="ok")
        self.pending = None
