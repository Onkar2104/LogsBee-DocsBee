"""Read-only supporting document preparation; reused by document creation."""
from app.core.api_errors import FieldValidationError
from fastapi import HTTPException

from app.services.template_content_storage import TemplateContentStorage
from app.repositories.legal_template_repository import LegalTemplateRepository
from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.case_service import CaseService
from app.services.client_service import ClientService
from app.services.legal_case_template_catalog import resolve_case_template
from app.services.legal_template_client_mapping import map_client_fields
from app.services.legal_template_case_mapping import map_case_fields, load_case_details
from app.services.legal_template_missing_fields import detect_missing_fields, is_missing
from app.services.legal_template_value_validation import normalize_value, parse_submitted_field, validate_values
from app.services.legal_template_rendering import render_template


class CaseSupportingPreview:
    @classmethod
    def prepare(cls, db, user, case_id, template_id, version_id, inputs, *, lock=False):
        account_id, _, _ = ClientService.require_permission(user, "cases.view")
        case, client = CaseService.get_visible(db, user, case_id, "cases.view", lock=lock)
        ClientService.get_visible(db, user, client.id, "clients.view", lock=lock)
        CaseService.require_active(client)
        if case.is_archived:
            raise HTTPException(409, "Restore the case before creating documents.")
        template = LegalTemplateRepository.get_visible(db, user, template_id, lock=lock)
        version = LegalTemplateRepository.get_version(db, user, template_id, version_id, lock=lock)
        entry = resolve_case_template(case.legal_category, case.case_type) if case.legal_category else None
        if (entry is None or template.template_kind != "supporting"
                or template.legal_category != entry["legal_category"]
                or template.case_type != entry["case_type"]):
            raise HTTPException(422, "Supporting template does not match the case.")
        LegalTemplateRepository.require_analysis_ready(template, version)
        schema = TemplateFieldSchema.model_validate(version.field_schema)
        fields = {f.key: f for f in schema.fields if not f.sensitive}
        safe_schema = {"schema_version": schema.schema_version, "fields": [f.model_dump(mode="json") for f in fields.values()]}
        try:
            values = map_client_fields(client, safe_schema, account_id=account_id)
            values.update(map_case_fields(case, safe_schema, account_id=account_id, client_id=client.id))
            values.update(load_case_details(db, case, safe_schema, account_id=account_id, client_id=client.id))
            for key, raw in inputs.items():
                field = fields.get(key)
                if field is None:
                    raise ValueError("Undeclared or protected template field.")
                value = parse_submitted_field(field, raw)
                if not is_missing(values.get(key)):
                    if value != normalize_value(field, values[key]):
                        raise FieldValidationError(["body", "values", field.key], "protected_field")
                    continue
                if not key.startswith("details."):
                    raise FieldValidationError(["body", "values", field.key], "case_record_value")
                values[key] = raw
            checked = validate_values(version.field_schema, values)
            rendered = render_template(TemplateContentStorage.resolve(db, template, version)["content_html"], version.field_schema, values)
            missing = detect_missing_fields(TemplateContentStorage.resolve(db, template, version)["content_html"], version.field_schema, checked["values"])
        except ValueError as exc:
            raise FieldValidationError(["body", "values"], "template_values") from exc
        return {**rendered, **missing, "values": checked["values"], "field_schema": safe_schema}
