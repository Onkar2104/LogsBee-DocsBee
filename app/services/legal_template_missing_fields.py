"""Detect missing template values without mutating client or case records."""
from collections.abc import Mapping
from uuid import UUID

from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.legal_template_placeholders import validate_placeholders
from app.services.legal_template_client_mapping import map_client_fields
from app.services.legal_template_case_mapping import map_case_fields, load_case_details
from app.services.legal_template_value_validation import validate_values


def is_missing(value):
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict)):
        return not value
    return False


def detect_missing_fields(content_html: str, field_schema: dict, values: Mapping) -> dict:
    keys = validate_placeholders(content_html, field_schema)
    schema = TemplateFieldSchema.model_validate(field_schema)
    fields = {field.key: field for field in schema.fields}
    # A validated repeater can appear as a block instead of a flat placeholder.
    keys += [key for key, field in fields.items() if field.field_type == "repeater" and key not in keys]
    availability = validate_values(field_schema, values)
    required_keys = set(availability["missing_required"])
    available = []
    required = []
    optional = []
    for key in keys:
        field = fields[key]
        definition = field.model_dump(mode="json")
        # Sensitive values are not exposed until a protected resolver exists.
        if field.sensitive or is_missing(values.get(key)):
            (required if key in required_keys else optional).append(definition)
        else:
            available.append(definition)
    return {
        "available_fields": available,
        "missing_required_fields": required,
        "missing_optional_fields": optional,
        "total_fields": len(keys),
        "available_count": len(available),
        "missing_required_count": len(required),
        "missing_optional_count": len(optional),
        "required_fields_present": not required,
    }


def inspect_template(db, client, content_html: str, field_schema: dict, *,
                     account_id: UUID, case=None) -> dict:
    """Caller must enforce user-level client/case access before invocation."""
    validate_placeholders(content_html, field_schema)
    values = map_client_fields(client, field_schema, account_id=account_id)
    if case is not None:
        values.update(map_case_fields(case, field_schema, account_id=account_id,
                                      client_id=client.id))
        values.update(load_case_details(db, case, field_schema, account_id=account_id,
                                        client_id=client.id))
    return detect_missing_fields(content_html, field_schema, values)
