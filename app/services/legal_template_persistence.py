"""Persist validated template inputs within the caller's transaction.

Caller must supply the schema from an authorized template version, not request JSON.
Sensitive fields are blocked until protected storage is implemented.
"""
from datetime import date

from app.core.api_errors import FieldValidationError, TemplateValidationError
from fastapi import HTTPException
from sqlalchemy import select

from app.models.legal_template import CaseTemplateDetail
from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.case_service import CaseService
from app.services.client_service import ClientService
from app.services.legal_template_value_validation import validate_values
from app.services.legal_template_client_mapping import map_client_fields


def save_template_details(db, user, case_id, field_schema: dict, values: dict):
    case, client = CaseService.get_visible(db, user, case_id, "cases.update", lock=True)
    CaseService.require_active(client)
    if case.is_archived:
        raise HTTPException(409, "Restore the case before editing.")
    account_id, actor_id, _ = ClientService.require_permission(user, "cases.update")
    schema = TemplateFieldSchema.model_validate(field_schema)
    fields = {f.key: f for f in schema.fields}
    if set(values) - set(fields):
        raise FieldValidationError(["body", "values"], "undeclared_fields")
    if any(fields[k].sensitive or k.startswith("case.") for k in values):
        raise FieldValidationError(["body", "values"], "protected_field")
    validation = validate_values(field_schema, values, partial=True)
    if not validation["valid"]:
        raise TemplateValidationError(validation["errors"])
    profile = {k: validation["values"][k] for k in values if k.startswith("client.")}
    profile_changes = {}
    if profile:
        client = ClientService.get_visible(db, user, client.id, "clients.update", lock=True)
        existing = map_client_fields(client, field_schema, account_id=account_id)
        allowed = {"client.date_of_birth": "date_of_birth", "client.address": "address",
                   "client.occupation": "occupation"}
        for key, value in profile.items():
            if value is None or value == existing.get(key):
                continue
            if key not in allowed or existing.get(key) is not None:
                raise HTTPException(409, "Use the client profile editor to change existing identity or contact information.")
            if key == "client.occupation" and len(value) > 150:
                raise FieldValidationError(["body", "values", "client.occupation"], "occupation_length")
            if key == "client.date_of_birth":
                value = date.fromisoformat(value)
                if value > date.today():
                    raise FieldValidationError(["body", "values", "client.date_of_birth"], "birth_future")
            profile_changes[allowed[key]] = value
    keys = [k for k in values if k.startswith("details.")]
    rows = {}
    if keys:
        rows = {row.field_key: row for row in db.scalars(select(CaseTemplateDetail).where(
            CaseTemplateDetail.account_id == account_id,
            CaseTemplateDetail.client_id == client.id,
            CaseTemplateDetail.case_id == case.id,
            CaseTemplateDetail.field_key.in_(keys),
        ).with_for_update()).all()}
    if any(row.encrypted_value is not None for row in rows.values()):
        raise HTTPException(409, "Protected details require a separate update workflow.")
    for key, value in profile_changes.items():
        setattr(client, key, value)
    if profile_changes:
        client.updated_by = actor_id
    for key in keys:
        value = validation["values"][key]
        row = rows.get(key)
        if value is None:
            if row is not None:
                db.delete(row)
        elif row is None:
            db.add(CaseTemplateDetail(account_id=account_id, client_id=client.id,
                                      case_id=case.id, field_key=key,
                                      value_json=value, updated_by=actor_id))
        else:
            row.value_json = value
            row.updated_by = actor_id
    db.flush()
    return {"profile_fields_updated": sorted(profile_changes), "detail_fields_processed": sorted(keys)}
