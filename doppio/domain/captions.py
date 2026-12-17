"""Session-local subtitles. Geometry is relative to the display, independent of app annotations."""

from pydantic import Field

from .actions import CAPTION_ID, Background, Captions, Mark, MarkColor, Unit
from .schema import Strict


class CaptionMark(Mark):
    """A local label whose contents are always derived from the approved reply."""


class CaptionSurface(Strict, frozen=True):
    enabled: bool = False
    silent: bool = False
    x: Unit = 0.5
    y: Unit = 0.8
    size: int = Field(default=32, ge=12, le=120)
    color: MarkColor = "white"
    background: Background = "auto"
    opacity: Unit = 1
    background_opacity: Unit = 0.91
    text: str = Field(default="", max_length=500, repr=False)

    def describe(self) -> dict:
        """Requested display properties, safe to retain without an old spoken transcript."""
        return self.model_dump(exclude={"text"})

    def reset_style(self) -> "CaptionSurface":
        return CaptionSurface(enabled=self.enabled, silent=self.silent)

    @property
    def text_only(self) -> bool:
        return self.enabled and self.silent

    def readback(self) -> dict:
        """Describe the configured anchor and alpha channels in user-facing units."""
        return {
            "enabled": self.enabled,
            "x_percent_from_left": round(100 * self.x, 6),
            "y_percent_from_top": round(100 * self.y, 6),
            "whole_opacity_percent": round(100 * self.opacity, 6),
            "background_opacity_percent": round(100 * self.background_opacity, 6),
            "font_points": self.size,
            "text_color": self.color,
            "background_color": self.background,
            "text_only": self.text_only,
        }

    def change(self, action: Captions, reply: str) -> "CaptionSurface":
        patch = action.model_dump(exclude={"op", "reset"}, exclude_none=True)
        # Hiding forgets speech, but showing again must restore a visible opacity.
        if patch.get("opacity") == 0:
            del patch["opacity"]
            patch["enabled"] = False
        base = self.reset_style() if action.reset else self
        fields = base.describe() | patch
        text = (reply if reply.strip() else self.text) if fields["enabled"] else ""
        return CaptionSurface(**fields, text=text)

    def follow(self, reply: str) -> "CaptionSurface":
        if not self.enabled or not reply.strip():
            return self
        return CaptionSurface(**self.describe(), text=reply)

    def mark(self) -> CaptionMark | None:
        if not self.enabled or not self.text:
            return None
        return CaptionMark(id=CAPTION_ID, **self.model_dump(exclude={"enabled", "silent"}))
