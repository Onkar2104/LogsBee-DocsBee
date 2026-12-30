"""Prepare case creation previews without persisting records."""
from datetime import date
from types import SimpleNamespace

from app.core.api_errors import FieldValidationError
from fastapi import HTTPException

from app.services.template_content_storage import TemplateContentStorage
from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.case_service import CaseService
from app.services.client_service import ClientService
from app.services.case_template_selection import CaseTemplateSelectionService
from app.services.legal_template_client_mapping import map_client_fields
from app.services.legal_template_case_mapping import map_case_fields
from app.services.legal_template_missing_fields import detect_missing_fields, is_missing
from app.services.legal_template_value_validation import validate_values, parse_submitted_field
from app.services.legal_template_rendering import render_template


class CaseCreationPreview:
    @classmethod
    def prepare(cls, db, user, client_id, data, *, lock=False):
        account_id, _, _ = ClientService.require_permission(user, "cases.create")
        client = ClientService.get_visible(db, user, client_id, "cases.create", lock=lock)
        CaseService.require_active(client)
        selected = CaseTemplateSelectionService.resolve(db, user, data, lock=lock)
        if selected is None:
            raise HTTPException(422, "Template selection is required for preview.")
        template, version = selected["template"], selected["version"]
        schema = TemplateFieldSchema.model_validate(version.field_schema)
        fields = {f.key: f for f in schema.fields}
        safe_schema = {"schema_version": schema.schema_version, "fields": [
            f.model_dump(mode="json") for f in schema.fields if not f.sensitive]}
        proposed_case = SimpleNamespace(
            account_id=account_id, client_id=client.id, is_archived=False,
            case_title=data.case_title, case_number=data.case_number,
            court_name=data.court_name, filing_date=data.filing_date,
            next_hearing_date=data.next_hearing_date)
        values = map_client_fields(client, safe_schema, account_id=account_id)
        values.update(map_case_fields(proposed_case, safe_schema,
                                     account_id=account_id, client_id=client.id))
        profile_updates = {}
        try:
            for key, raw in data.template.values.items():
                field = fields.get(key)
                if field is None or field.sensitive:
                    raise ValueError("Undeclared or protected template field.")
                value = parse_submitted_field(field, raw, creating_case=True)
                if key.startswith("case."):
                    if value != values.get(key):
                        raise FieldValidationError(["body", "template", "values", field.key], "case_record_value")
                    continue
                if key.startswith("client."):
                    if value == values.get(key):
                        continue
                    if not is_missing(values.get(key)):
                        raise FieldValidationError(["body", "template", "values", field.key], "protected_field")
                    if value is None:
                        continue
                    if key not in {"client.address", "client.date_of_birth", "client.occupation"}:
                        raise ValueError("Use the client profile form for identity or contact changes.")
                    if key == "client.date_of_birth" and date.fromisoformat(value) > date.today():
                        raise FieldValidationError(["body", "template", "values", "client.date_of_birth"], "birth_future")
                    if key == "client.occupation" and len(value) > 150:
                        raise FieldValidationError(["body", "template", "values", "client.occupation"], "occupation_length")
                    ClientService.get_visible(db, user, client.id, "clients.update", lock=lock)
                    profile_updates[key] = value
                values[key] = value
            checked = validate_values(version.field_schema, values)
            rendered = render_template(TemplateContentStorage.resolve(db, template, version)["content_html"], version.field_schema, values)
            missing = detect_missing_fields(TemplateContentStorage.resolve(db, template, version)["content_html"], version.field_schema,
                                            checked["values"])
        except ValueError as exc:
            raise FieldValidationError(["body", "template", "values"], "template_values") from exc
        return {**rendered, **missing, "values": checked["values"],
                "template_id": template.id, "version_id": version.id,
                "document_language": version.language_code,
                "profile_updates": profile_updates, "field_schema": safe_schema}
