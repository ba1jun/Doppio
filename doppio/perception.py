"""Import compatibility for client integrations."""

from .core.perception import describe_target, islands
from .providers.vision import decision_image

__all__ = ["islands", "describe_target", "decision_image"]
