"""Content-free policy timings. All offsets use the worker's monotonic clock."""

import time
from collections import Counter
from statistics import mean

from benchmark.interruption import totals
from benchmark.report import percentile


class Trace:
    def __init__(self):
        self.start = time.monotonic()
        self.calls = []
        self.events = []
        self.counts = Counter()
        self.actions = []
        self.receipts = []
        self.previous = None

    def elapsed(self):
        return round((time.monotonic() - self.start) * 1000, 3)

    def record(self, name, value=1):
        self.counts[name] += 1
        self.events.append((self.elapsed(), name, round(value, 3)))

    def action(self, payload):
        if self.previous == payload:
            self.record("repeated_input")
        self.previous = payload
        self.actions.append(self.elapsed())
        self.record("input_sent")

    def receipt(self, sent, received):
        # Receipt delivery can be delayed until an overlapping look is consumed.
        self.receipts.append(round((received - self.start) * 1000, 3))
        self.record("receipt_ms", (received - sent) * 1000)

    def summary(self, stop):
        gaps = [b - a for a, b in zip(self.actions, self.actions[1:], strict=False)]
        first_view = next((t for t, name, _ in self.events if name == "first_view"), None)

        def after_view(stamps):
            return round(stamps[0] - first_view, 3) if first_view is not None and stamps else None

        return {
            "first_view_to_dispatch_ms": after_view(self.actions),
            "first_view_to_receipt_ms": after_view(self.receipts),
            "model_failures": dict(
                Counter(
                    c["failure"]
                    for c in self.calls
                    if c.get("failure") and c["failure"] != "CancelledError"
                )
            ),
            "stop": stop,
            "elapsed_ms": self.elapsed(),
            "first_dispatch_ms": self.actions[0] if self.actions else None,
            "first_effective_ms": None,
            "dispatch_interval_ms": intervals(gaps),
            "timings": {
                metric: intervals([v for _, name, v in self.events if name == metric])
                for metric in sorted(self.counts)
                if metric.endswith("_ms")
            },
            "counts": dict(self.counts),
            "events": self.events,
            "usage": totals(self.calls),
            "by_role": {
                role: totals([c for c in self.calls if c["role"] == role])
                for role in ("decision", "reasoning")
            },
        }


def intervals(values):
    return {
        "n": len(values),
        "mean": mean(values) if values else None,
        **{f"p{p}": percentile(values, p / 100) for p in (50, 90, 95)},
    }
