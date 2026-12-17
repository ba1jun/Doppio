"""Rate-limited observation of stable changes. Holds only the latest candidate and last view."""

from dataclasses import dataclass

from ..domain.context import Frame


@dataclass(slots=True)
class ObservationPolicy:
    interval: float
    candidate: Frame | None = None
    last: Frame | None = None
    eligible_at: float = 0
    cooldown_until: float = 0

    def due(self, frame: Frame | None, now: float, activity: float, busy: bool) -> bool:
        if not frame or frame.desktop:
            self.candidate = self.last = None
            return False
        if self.candidate is None:
            # A static opening screen needs no urgent attention.
            self.eligible_at = now + self.interval
        elif not self.candidate.same_view(frame):
            # Wait for a settled change, without another full polling interval.
            self.eligible_at = now + min(0.55, self.interval)
        self.candidate = frame
        if busy or now < max(self.cooldown_until, self.eligible_at, activity + min(1, self.interval)):
            return False
        if self.last is not None and self.last.same_view(frame):
            return False
        self.last = frame
        self.cooldown_until = now + self.interval
        return True
