"""Declarative field definitions for legal drafting templates."""
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

FieldType = Literal[
    "text", "textarea", "date", "integer", "decimal", "select",
    "boolean", "address", "multiselect", "repeater",
]
DateDisplayFormat = Literal["DD-MM-YYYY"]
PROFILE_FIELDS = {
    "client.full_name": "text",
    "client.phone_number": "text",
    "client.email": "text",
    "client.date_of_birth": "date",
    "client.address": "address",
    "client.occupation": "text",
}
CASE_FIELDS = {
    "case.case_title": "text",
    "case.case_number": "text",
    "case.court_name": "text",
    "case.filing_date": "date",
    "case.next_hearing_date": "date",
}
DETAIL_KEY = re.compile(r"details\.[a-z][a-z0-9_]{0,79}")


class TemplateFieldOption(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=200)


class TemplateFieldCondition(BaseModel):
    """A bounded comparison against another declared, non-sensitive scalar field."""
    model_config = ConfigDict(extra="forbid")
    field: str = Field(min_length=1, max_length=150)
    operator: Literal["equals", "not_equals", "is_empty", "is_not_empty"]
    value: str | bool | int | float | None = None

    @model_validator(mode="after")
    def validate_operand(self):
        if self.operator in {"equals", "not_equals"} and self.value is None:
            raise ValueError("Comparison conditions require a value")
        if self.operator in {"is_empty", "is_not_empty"} and self.value is not None:
            raise ValueError("Empty checks cannot include a comparison value")
        return self


class TemplateRepeaterItemField(BaseModel):
    """One bounded scalar field inside a repeatable row."""
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=40, pattern=r"^[a-z][a-z0-9_]{0,39}$")
    label: str = Field(min_length=1, max_length=200)
    field_type: Literal["text", "textarea", "date", "integer", "decimal", "boolean", "address", "select"]
    required: bool = False
    help_text: str | None = Field(default=None, max_length=500)
    options: list[TemplateFieldOption] = Field(default_factory=list, max_length=50)
    date_format: DateDisplayFormat | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_item_options(self):
        if self.date_format is not None and self.field_type != "date":
            raise ValueError("Date display format requires a date field")
        if self.field_type == "select":
            if not self.options or len({o.value for o in self.options}) != len(self.options):
                raise ValueError("Repeater selection fields require unique options")
        elif self.options:
            raise ValueError("Only repeater selection fields may define options")
        return self


class TemplateField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=150)
    label: str = Field(min_length=1, max_length=200)
    field_type: FieldType
    required: bool = False
    sensitive: bool = False
    help_text: str | None = Field(default=None, max_length=500)
    options: list[TemplateFieldOption] = Field(default_factory=list, max_length=100)
    required_when: list[TemplateFieldCondition] = Field(default_factory=list, max_length=10)
    min_items: int = Field(default=0, ge=0, le=20)
    max_items: int = Field(default=10, ge=1, le=20)
    item_fields: list[TemplateRepeaterItemField] = Field(default_factory=list, max_length=20)
    date_format: DateDisplayFormat | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_definition(self):
        if self.date_format is not None and self.field_type != "date":
            raise ValueError("Date display format requires a date field")
        known = PROFILE_FIELDS | CASE_FIELDS
        if self.key in known:
            if self.field_type != known[self.key]:
                raise ValueError("Field type must match the source field")
        elif not DETAIL_KEY.fullmatch(self.key):
            raise ValueError("Unsupported template field key")
        if any(part in self.key.lower() for part in ("aadhaar", "aadhar", "uidai")):
            raise ValueError("Aadhaar fields require a separate authorized workflow")
        if self.field_type == "repeater":
            if self.key in known or not self.item_fields:
                raise ValueError("Repeaters require case-detail keys and item field definitions")
            if self.min_items > self.max_items:
                raise ValueError("Repeater minimum cannot exceed maximum")
            if len({item.key for item in self.item_fields}) != len(self.item_fields):
                raise ValueError("Repeater item keys must be unique")
        elif self.item_fields or self.min_items != 0 or self.max_items != 10:
            raise ValueError("Repeater settings are only valid for repeater fields")
        if self.field_type in {"select", "multiselect"}:
            if not self.options or len({o.value for o in self.options}) != len(self.options):
                raise ValueError("Selection fields require unique options")
        elif self.options:
            raise ValueError("Only selection fields may define options")
        if self.field_type == "multiselect" and self.key in known:
            raise ValueError("Profile and case source fields cannot be multi-select")
        if self.required_when and self.key in known:
            raise ValueError("Conditional requirements are only supported for case details")
        if self.sensitive and self.required_when:
            raise ValueError("Sensitive fields cannot be used in conditional requirements")
        return self


class TemplateFieldSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1, 2] = 1
    fields: list[TemplateField] = Field(max_length=200)

    @model_validator(mode="after")
    def validate_unique_keys_and_conditions(self):
        if len({field.key for field in self.fields}) != len(self.fields):
            raise ValueError("Duplicate template field keys")
        fields = {field.key: field for field in self.fields}
        for target in self.fields:
            if self.schema_version == 1 and (
                target.field_type in {"multiselect", "repeater"} or target.required_when
            ):
                raise ValueError("Advanced field definitions require schema version 2")
            for condition in target.required_when:
                source = fields.get(condition.field)
                if source is None or source.key == target.key:
                    raise ValueError("Conditional requirement references an unknown field")
                if source.sensitive or source.field_type in {"multiselect", "repeater"}:
                    raise ValueError("Condition source must be a non-sensitive scalar field")
                if condition.operator in {"equals", "not_equals"}:
                    value = condition.value
                    if source.field_type == "boolean" and type(value) is not bool:
                        raise ValueError("Boolean condition requires a boolean value")
                    if source.field_type in {"integer"} and type(value) is not int:
                        raise ValueError("Integer condition requires an integer value")
                    if source.field_type in {"text", "textarea", "address", "select"} and not isinstance(value, str):
                        raise ValueError("Text condition requires a string value")
                    if source.field_type == "date":
                        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                            raise ValueError("Date condition requires an ISO date string")
                        date.fromisoformat(value)
                    if source.field_type == "select" and value not in {option.value for option in source.options}:
                        raise ValueError("Condition value must match a declared selection option")
                    if source.field_type == "decimal":
                        if type(value) not in (str, int, float):
                            raise ValueError("Decimal condition requires a numeric value")
                        try:
                            number = Decimal(str(value))
                        except InvalidOperation:
                            raise ValueError("Decimal condition requires a numeric value") from None
                        if not number.is_finite():
                            raise ValueError("Decimal condition requires a finite numeric value")
        return self
