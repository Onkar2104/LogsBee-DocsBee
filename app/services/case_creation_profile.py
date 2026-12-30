"""Fill missing profile fields using an authorized template schema.

The caller must resolve the approved template and own the transaction.
"""
from datetime import date

from app.core.api_errors import FieldValidationError
from fastapi import HTTPException

from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.client_service import ClientService
from app.services.case_service import CaseService
from app.services.legal_template_client_mapping import map_client_fields
from app.services.legal_template_missing_fields import is_missing
from app.services.legal_template_value_validation import parse_submitted_field


class CaseCreationProfile:
    ALLOWED = {"client.address": "address", "client.date_of_birth": "date_of_birth",
               "client.occupation": "occupation"}

    @classmethod
    def apply(cls, db, user, client_id, field_schema, updates):
        account_id, actor_id, _ = ClientService.require_permission(user, "cases.create")
        client = ClientService.get_visible(db, user, client_id, "cases.create", lock=True)
        CaseService.require_active(client)
        if not updates:
            return []
        client = ClientService.get_visible(db, user, client_id, "clients.update", lock=True)
        # Refresh after acquiring the lock to avoid stale identity-map values.
        db.refresh(client)
        CaseService.require_active(client)
        schema = TemplateFieldSchema.model_validate(field_schema)
        fields = {f.key: f for f in schema.fields}
        safe_schema = {"schema_version": schema.schema_version, "fields": [
            f.model_dump(mode="json") for f in schema.fields if not f.sensitive]}
        existing = map_client_fields(client, safe_schema, account_id=account_id)
        changes = {}
        for key, raw in updates.items():
            field = fields.get(key)
            if key not in cls.ALLOWED or field is None or field.sensitive:
                raise HTTPException(422, "Unsupported automatic profile update.")
            try:
                value = parse_submitted_field(field, raw, creating_case=True)
                if value is None or value == existing.get(key):
                    continue
                if not is_missing(existing.get(key)):
                    raise HTTPException(409, "Client profile changed. Refresh the case preview.")
                if key == "client.date_of_birth":
                    value = date.fromisoformat(value)
                    if value > date.today():
                        raise ValueError("Date of birth cannot be in the future.")
                if key == "client.occupation" and len(value) > 150:
                    raise ValueError("Occupation exceeds maximum length.")
            except ValueError as exc:
                raise FieldValidationError(["body", "template", "values", field.key], "template_invalid") from exc
            changes[cls.ALLOWED[key]] = value
        # Validate all proposed changes before mutating any fields.
        for attribute, value in changes.items():
            setattr(client, attribute, value)
        if changes:
            client.updated_by = actor_id
            db.flush()
        return sorted(changes)
