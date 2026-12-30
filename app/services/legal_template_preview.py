"""Read-only previews using authorized template, client and case records."""
from app.core.api_errors import FieldValidationError
from fastapi import HTTPException

from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.client_service import ClientService
from app.services.case_service import CaseService
from app.services.legal_case_template_catalog import resolve_case_template
from app.services.legal_template_client_mapping import map_client_fields
from app.services.legal_template_case_mapping import map_case_fields, load_case_details
from app.services.legal_template_missing_fields import detect_missing_fields, is_missing
from app.services.legal_template_rendering import render_template
from app.services.template_content_storage import TemplateContentStorage
from app.services.legal_template_value_validation import validate_values


class LegalTemplatePreview:
    @classmethod
    def preview(cls, db, user, template_id, data, *, include_managed=False):
        account_id, _, _ = ClientService.require_permission(user, "cases.view")
        template = Repository.get_visible(db, user, template_id, include_managed=include_managed)
        version = Repository.get_version(db, user, template_id, data.version_id,
                                         include_managed=include_managed)
        if template.status == "archived":
            raise HTTPException(409, "Archived templates cannot be used for new previews.")
        schema = TemplateFieldSchema.model_validate(version.field_schema)
        fields = {field.key: field for field in schema.fields}
        client = case = None
        if data.case_id is not None:
            ClientService.require_permission(user, "clients.view")
            case, client = CaseService.get_visible(db, user, data.case_id, "cases.view")
            if data.client_id is not None and data.client_id != client.id:
                raise HTTPException(404, "Case not found for this client.")
            entry = resolve_case_template(case.legal_category, case.case_type)
            if (entry is None or entry["legal_category"] != template.legal_category
                    or entry["case_type"] != template.case_type):
                raise FieldValidationError(["body", "version_id"], "template_case_mismatch")
            if case.is_archived:
                raise HTTPException(409, "Archived cases cannot populate previews.")
        elif data.client_id is not None:
            client = ClientService.get_visible(db, user, data.client_id, "clients.view")
        if client is not None:
            CaseService.require_active(client)
            Repository.require_analysis_ready(template, version)
        # Never resolve protected fields into a normal preview.
        safe_schema = {"schema_version": schema.schema_version, "fields": [
            field.model_dump(mode="json") for field in schema.fields if not field.sensitive
        ]}
        values = {}
        try:
            if client is not None:
                values.update(map_client_fields(client, safe_schema, account_id=account_id))
            if case is not None:
                values.update(map_case_fields(case, safe_schema, account_id=account_id,
                                              client_id=client.id))
                values.update(load_case_details(db, case, safe_schema, account_id=account_id,
                                                client_id=client.id))
            for key, value in data.values.items():
                field = fields.get(key)
                if field is None or field.sensitive:
                    raise ValueError("Undeclared or protected preview field.")
                if key.startswith(("client.", "case.")) and not is_missing(values.get(key)):
                    if value != values[key]:
                        raise FieldValidationError(["body", "values", field.key], "protected_field")
                values[key] = value
            checked = validate_values(version.field_schema, values)
            normalized = checked["values"]
            content = TemplateContentStorage.resolve(db, template, version)["content_html"]
            result = render_template(content, version.field_schema, values)
            missing = detect_missing_fields(content, version.field_schema, normalized)
        except ValueError as exc:
            raise FieldValidationError(["body", "values"], "template_values") from exc
        return {**result, **missing, "values": normalized}
