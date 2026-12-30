"""Helpers for field-addressable Pydantic cross-field validation."""
from pydantic import ValidationError
from pydantic_core import PydanticCustomError


def field_issue(model, field: str, kind: str, message: str):
    # Pydantic prepends nested model locations automatically. Do not attach
    # submitted values to these business-rule errors.
    raise ValidationError.from_exception_data(
        type(model).__name__,
        [{"type": PydanticCustomError(kind, message), "loc": (field,), "input": None}],
    )
