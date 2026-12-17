from pydantic import BaseModel, ConfigDict


class Strict(BaseModel):
    """Reject unrecognized fields, implicit coercions and input echo in errors."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
