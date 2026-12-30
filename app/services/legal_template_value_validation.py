"""Validate template values without coercing arbitrary objects or evaluating code."""
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from collections.abc import Mapping

from app.schemas.legal_template_fields import TemplateFieldSchema


def _normalize_scalar(kind, options, value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if kind in {"text", "textarea", "address", "select"}:
        if not isinstance(value, str):
            raise ValueError("Expected text")
        value = value.strip()
        limit = 20000 if kind == "textarea" else 2000
        if len(value) > limit:
            raise ValueError("Text exceeds maximum length")
        if kind == "select" and value not in {o.value for o in options}:
            raise ValueError("Invalid option")
        return value
    if kind == "boolean":
        if type(value) is not bool:
            raise ValueError("Expected boolean")
        return value
    if kind == "date":
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("Expected ISO date")
        return date.fromisoformat(value).isoformat()
    if kind == "integer":
        if type(value) is int:
            number = value
        elif isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,18}", value.strip()):
            number = int(value)
        else:
            raise ValueError("Expected integer")
        if abs(number) > 10**18 - 1:
            raise ValueError("Integer exceeds supported range")
        return number
    if kind == "decimal":
        if type(value) not in (str, int, float, Decimal):
            raise ValueError("Expected decimal")
        raw = str(value).strip()
        if len(raw) > 64 or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", raw):
            raise ValueError("Invalid decimal")
        try:
            number = Decimal(raw)
        except InvalidOperation:
            raise ValueError("Invalid decimal") from None
        if not number.is_finite() or abs(number) >= Decimal("1e18") or number.as_tuple().exponent < -6:
            raise ValueError("Decimal exceeds supported precision")
        return format(number, "f")
    raise ValueError("Unsupported field type")


class InvalidRowValue(ValueError):
    def __init__(self, index, key, message):
        super().__init__(message)
        self.index = index
        self.key = key


def parse_submitted_field(field, raw, *, creating_case=False):
    """Use a declared schema key and bounded row index in the API location."""
    from app.core.api_errors import FieldValidationError

    prefix = ["body", "template", "values"] if creating_case else ["body", "values"]
    try:
        return normalize_value(field, raw)
    except InvalidRowValue as exc:
        raise FieldValidationError([*prefix, field.key, exc.index, exc.key], "template_invalid") from exc
    except (ValueError, TypeError) as exc:
        raise FieldValidationError([*prefix, field.key], "template_invalid") from exc


def normalize_value(field, value):
    """Normalize a declared field; arrays are accepted only for multiselect fields."""
    if field.field_type == "repeater":
        if value is None:
            if field.min_items:
                raise ValueError("Repeater has fewer than the minimum number of rows")
            return None
        if not isinstance(value, list) or len(value) > field.max_items:
            raise ValueError("Expected a bounded list of repeater rows")
        if len(value) < field.min_items:
            raise ValueError("Repeater has fewer than the minimum number of rows")
        if not value:
            return None
        item_fields = {item.key: item for item in field.item_fields}
        normalized_rows = []
        for index, row in enumerate(value):
            if not isinstance(row, Mapping) or set(row) - set(item_fields):
                raise ValueError("Repeater row contains undeclared fields")
            normalized_row = {}
            for key, item_field in item_fields.items():
                try:
                    normalized = _normalize_scalar(item_field.field_type, item_field.options, row.get(key))
                except (ValueError, TypeError) as exc:
                    raise InvalidRowValue(index, key, f"Invalid repeater item {key}: {exc}") from exc
                if item_field.required and normalized is None:
                    raise InvalidRowValue(index, key, f"Repeater item {key} is required")
                normalized_row[key] = normalized
            normalized_rows.append(normalized_row)
        return normalized_rows
    if field.field_type == "multiselect":
        if value is None or value == []:
            return None
        if not isinstance(value, list) or len(value) > len(field.options):
            raise ValueError("Expected a bounded list of selected options")
        if any(not isinstance(item, str) for item in value):
            raise ValueError("Selected options must be strings")
        if len(set(value)) != len(value):
            raise ValueError("Duplicate selected options are not allowed")
        allowed = {option.value for option in field.options}
        if set(value) - allowed:
            raise ValueError("Invalid selection option")
        return value
    return _normalize_scalar(field.field_type, field.options, value)


def condition_matches(condition, fields, values, errors=()):
    """Evaluate a declared condition against normalized template values."""
    source = condition.field
    if source in errors:
        return False
    value = values.get(source)
    if condition.operator == "is_empty":
        return value is None
    if condition.operator == "is_not_empty":
        return value is not None
    expected = _normalize_scalar(fields[source].field_type, fields[source].options,
                                  condition.value)
    if condition.operator == "equals":
        return value == expected
    # Empty values are handled explicitly by is_empty/is_not_empty. A
    # not_equals condition should only match an answered source field.
    return value is not None and value != expected


def validate_values(field_schema: dict, values: Mapping, *, finalize=False,
                    required_when=(), partial=False) -> dict:
    """Validate v1/v2 values and evaluate only schema-declared bounded conditions."""
    schema = TemplateFieldSchema.model_validate(field_schema)
    fields = {f.key: f for f in schema.fields}
    if set(values) - set(fields):
        raise ValueError("Undeclared input fields")
    normalized = {}
    errors = {}
    for key, field in fields.items():
        if partial and key not in values:
            continue
        try:
            if field.sensitive and values.get(key) is not None:
                raise ValueError("Protected field resolver required")
            normalized[key] = normalize_value(field, values.get(key))
        except (ValueError, TypeError) as exc:
            errors[key] = str(exc)
    required = {f.key for f in schema.fields if f.required and (not partial or f.key in values)}
    for field in schema.fields:
        if partial and field.key not in values:
            continue
        if field.key in errors:
            continue
        if any((not partial or rule.field in values)
               and condition_matches(rule, fields, normalized, errors)
               for rule in field.required_when):
            required.add(field.key)
    # Retain the legacy trusted-call contract for existing v1 callers.
    for rule in required_when:
        if set(rule) != {"target", "source", "equals"}:
            raise ValueError("Invalid conditional rule")
        target, source = rule["target"], rule["source"]
        if target not in fields or source not in fields or target == source:
            raise ValueError("Invalid conditional field reference")
        if partial and (target not in values or source not in values):
            continue
        if target == source:
            raise ValueError("Invalid conditional field reference")
        if fields[source].field_type not in {"boolean", "select"} or fields[source].sensitive:
            raise ValueError("Condition source must be a non-sensitive boolean or select")
        expected = normalize_value(fields[source], rule["equals"])
        if expected is None:
            raise ValueError("Condition requires a nonempty comparison value")
        if source not in errors and normalized.get(source) == expected:
            required.add(target)
    missing = sorted(key for key in required if key not in errors and normalized.get(key) is None)
    if finalize:
        for key in missing:
            errors[key] = "Required field is missing"
    return {"values": normalized, "errors": errors, "missing_required": missing,
            "valid": not errors, "ready_to_finalize": not errors and not missing}
