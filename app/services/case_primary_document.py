"""Create a primary document from persisted case data, without external I/O."""
import json
from uuid import uuid4

from app.core.api_errors import FieldValidationError, TemplateValidationError
from fastapi import HTTPException
from sqlalchemy import select

from app.services.template_content_storage import TemplateContentStorage
from app.models.document import Document
from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.case_service import CaseService
from app.services.client_service import ClientService
from app.services.case_template_selection import CaseTemplateSelectionService
from app.services.legal_template_client_mapping import map_client_fields
from app.services.legal_template_case_mapping import map_case_fields, load_case_details
from app.services.legal_template_rendering import render_template
from app.services.legal_template_value_validation import validate_values
from app.services.legal_document_catalog import validate_document_metadata


class CasePrimaryDocument:
    @classmethod
    def create(cls, db, user, case_id, data):
        account_id, actor_id, _ = ClientService.require_permission(user, "cases.create")
        case, client = CaseService.get_visible(db, user, case_id, "cases.create", lock=True)
        CaseService.require_active(client)
        if (case.is_archived or case.created_by != actor_id
                or case not in db.info.get("new_template_cases", ())):
            raise HTTPException(409, "Primary document requires a new case transaction.")
        selected = CaseTemplateSelectionService.resolve(db, user, data, lock=True)
        if selected is None:
            raise HTTPException(422, "Template selection is required.")
        template, version = selected["template"], selected["version"]
        from app.services.legal_case_template_catalog import resolve_case_template
        entry = resolve_case_template(case.legal_category, case.case_type)
        if entry is None or (entry["legal_category"], entry["case_type"]) != (
                template.legal_category, template.case_type):
            raise HTTPException(422, "Template does not match the persisted case.")
        if case.primary_template_version_id != version.id or case.document_language != version.language_code:
            raise HTTPException(409, "Case template selection changed.")
        existing = db.scalar(select(Document.id).where(
            Document.account_id == account_id, Document.case_id == case.id,
            Document.is_primary_case_document.is_(True), Document.is_deleted.is_(False)))
        if existing is not None:
            raise HTTPException(409, "Primary case document already exists.")
        schema = TemplateFieldSchema.model_validate(version.field_schema)
        safe_schema = {"schema_version": schema.schema_version, "fields": [
            f.model_dump(mode="json") for f in schema.fields if not f.sensitive]}
        values = map_client_fields(client, safe_schema, account_id=account_id)
        values.update(map_case_fields(case, safe_schema, account_id=account_id, client_id=client.id))
        values.update(load_case_details(db, case, safe_schema, account_id=account_id, client_id=client.id))
        try:
            checked = validate_values(version.field_schema, values, finalize=data.template.mode == "finalize")
            if not checked["valid"]:
                raise TemplateValidationError(checked["errors"])
            rendered = render_template(TemplateContentStorage.resolve(db, template, version)["content_html"], version.field_schema, values,
                                       finalize=data.template.mode == "finalize")
            metadata = validate_document_metadata("legal", template.jurisdiction,
                                                  template.legal_category, template.document_type)
        except ValueError as exc:
            raise FieldValidationError(["body", "values"], "template_values") from exc
        if rendered["content_html"] is None:
            raise TemplateValidationError(rendered["errors"])
        snapshot = {f.key: checked["values"].get(f.key) for f in schema.fields if not f.sensitive}
        document = Document(id=uuid4(), account_id=account_id, client_id=client.id,
            case_id=case.id, owner_user_id=actor_id, updated_by=actor_id,
            title=case.case_title, content=rendered["content_html"], **metadata,
            source_type="template", template_version_id=version.id,
            template_values_snapshot=json.dumps(snapshot, ensure_ascii=False, allow_nan=False),
            template_review_status="draft", document_language=version.language_code,
            is_primary_case_document=True, backup_status="not_backed_up")
        db.add(document)
        db.flush()
        return document
