"""Generate a supporting document without modifying existing documents."""
import json
from uuid import uuid4

from app.core.api_errors import TemplateValidationError
from fastapi import HTTPException
from app.models.document import Document
from app.services.case_service import CaseService
from app.services.client_service import ClientService
from app.services.case_supporting_preview import CaseSupportingPreview
from app.services.legal_template_persistence import save_template_details
from app.repositories.legal_template_repository import LegalTemplateRepository
from app.services.legal_document_catalog import validate_document_metadata
from app.schemas.legal_template_fields import TemplateFieldSchema


class CaseSupportingDocument:
    @classmethod
    def create(cls, db, user, case_id, data):
        try:
            account_id, actor_id, _ = ClientService.require_permission(user, "cases.update")
            case, client = CaseService.get_visible(db, user, case_id, "cases.update", lock=True)
            result = CaseSupportingPreview.prepare(db, user, case_id, data.template_id,
                                                   data.version_id, data.values, lock=True)
            if result["errors"]:
                raise TemplateValidationError(result["errors"])
            if result["content_html"] is None:
                raise HTTPException(422, "Invalid document.")
            if data.mode == "finalize" and not result["ready_to_finalize"]:
                raise TemplateValidationError({
                    field["key"]: "Required field is missing" for field in result["missing_required_fields"]
                })
            template = LegalTemplateRepository.get_visible(db, user, data.template_id)
            version = LegalTemplateRepository.get_version(db, user, template.id, data.version_id)
            schema = TemplateFieldSchema.model_validate(version.field_schema)
            additions = {k: result["values"][k] for k in data.values
                         if k.startswith("details.") and result["values"].get(k) is not None}
            if additions:
                save_template_details(db, user, case_id, version.field_schema, additions)
            metadata = validate_document_metadata("legal", template.jurisdiction,
                                                  template.legal_category, template.document_type)
            snapshot = {f.key: result["values"].get(f.key) for f in schema.fields if not f.sensitive}
            document = Document(id=uuid4(), account_id=account_id, client_id=client.id,
                case_id=case.id, owner_user_id=actor_id, updated_by=actor_id,
                title=data.title, content=result["content_html"], **metadata,
                source_type="template", template_version_id=version.id,
                template_values_snapshot=json.dumps(snapshot, ensure_ascii=False, allow_nan=False),
                template_review_status="draft", document_language=version.language_code,
                is_primary_case_document=False, backup_status="not_backed_up")
            db.add(document)
            db.flush()
            document_id = document.id
            ClientService.commit(db)
            return document_id
        except Exception:
            db.rollback()
            raise
