"""Analyze custom template drafts outside database transactions."""
import hashlib

from app.core.api_errors import FieldValidationError
from fastapi import HTTPException
from sqlalchemy import select

from app.models.client import utc_now, ClientCase
from app.models.document import Document
from app.models.legal_template import LegalTemplate, LegalTemplateVersion
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.services.legal_template_analysis import analyze_template
from app.services.legal_template_activation import LegalTemplateActivation
from app.services.legal_template_workspace import LegalTemplateWorkspace
from app.services.legal_template_placeholders import validate_placeholders
from app.services.template_content_storage import TemplateContentStorage
from app.services.immediate_content_backup import enqueue


class WorkspaceAnalysis:
    @staticmethod
    def get_editable_draft(db, user, template_id, version_id):
        template = Repository.get_managed(db, user, template_id)
        version = db.scalar(select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.id == version_id,
        ))
        if version is None or version.deleted_at is not None:
            raise HTTPException(404, "Template version not found.")
        if (template.template_scope != "custom" or template.deleted_at is not None or template.status == "archived"
                or version.content_expired_at is not None):
            raise HTTPException(409, "Template workspace draft is not editable.")
        if version.published_at is not None or version.review_status != "draft":
            raise HTTPException(409, "Create or open an editable template draft first.")
        if version.activated_at is not None:
            referenced_case = db.scalar(select(ClientCase.id).where(
                ClientCase.primary_template_version_id == version.id).limit(1))
            referenced_document = db.scalar(select(Document.id).where(
                Document.template_version_id == version.id).limit(1))
            if referenced_case is not None or referenced_document is not None:
                raise HTTPException(409, "This version is used by existing cases or documents. Create Version to preserve their content.")
        return template, version

    @staticmethod
    def _load(db, user, template_id, version_id, *, allow_activated=False):
        template = Repository.get_managed(db, user, template_id, lock=True)
        version = db.scalar(select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.id == version_id,
        ).with_for_update().execution_options(populate_existing=True))
        if version is None or version.deleted_at is not None:
            raise HTTPException(404, "Template version not found.")
        if version.content_expired_at is not None:
            raise HTTPException(410, "Template content has expired.")
        if (template.deleted_at is not None or template.status == "archived" or (version.activated_at is not None and not allow_activated)
                or version.published_at is not None or version.review_status != "draft"
                or version.original_content_html is None):
            raise HTTPException(409, "Template workspace draft is not editable.")
        TemplateContentStorage.hydrate(db, template, version)
        return version

    @staticmethod
    def _snapshot(version):
        return (version.language_code, version.original_content_html,
                version.formatted_content_html, version.active_content_variant)

    @classmethod
    def save_and_activate(cls, db, user, template_id, **draft):
        """Save reusable content and activate it without detecting fields."""
        try:
            # Confirmation is a request-level flag, not a storage argument.
            confirm_no_fields = draft.pop("confirm_no_fields", False)
            if confirm_no_fields and draft.get("field_schema") is None:
                raise FieldValidationError(["body", "field_schema"], "confirmation_schema_required")
            if draft.get("field_schema") is not None:
                from app.schemas.legal_template_fields import TemplateFieldSchema
                try:
                    schema = TemplateFieldSchema.model_validate(draft["field_schema"])
                except ValueError as exc:
                    raise FieldValidationError(["body", "field_schema"], "schema_invalid") from exc
                if not schema.fields and not confirm_no_fields:
                    raise FieldValidationError(["body", "confirm_no_fields"], "no_fields_required")
                if schema.fields and confirm_no_fields:
                    raise FieldValidationError(["body", "confirm_no_fields"], "no_fields_conflict")
            version = LegalTemplateWorkspace.save_draft(db, user, template_id, **draft)
            version_id = version.id
            activated = LegalTemplateActivation.activate(db, user, template_id, version_id)
            result = {"version_id": version_id, "analysis_status": activated.analysis_status,
                      "activated": True}
            db.commit()
            enqueue(db, LegalTemplateVersion, version_id)
            return result
        except Exception:
            db.rollback()
            raise

    @classmethod
    def save_and_analyze(cls, db, user, template_id, **draft):
        try:
            version = LegalTemplateWorkspace.save_draft(db, user, template_id, **draft)
            version_id = version.id
            db.commit()
        except Exception:
            db.rollback()
            raise
        enqueue(db, LegalTemplateVersion, version_id)
        return cls.analyze_saved(db, user, template_id, version_id)

    @classmethod
    def analyze_saved(cls, db, user, template_id, version_id):
        """Own transaction boundaries; use a dedicated request session."""
        try:
            version = cls._load(db, user, template_id, version_id, allow_activated=True)
            snapshot = cls._snapshot(version)
            language, original, formatted, variant = snapshot
            source = formatted if variant == "formatted" else original
            digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
            if version.analysis_status == "completed" and version.analysis_content_hash == digest:
                LegalTemplateActivation.activate(db, user, template_id, version_id)
                db.commit()
                return {"version_id": version_id, "analysis_status": "completed", "activated": True}
            db.commit()
        except Exception:
            db.rollback()
            raise

        result = None
        try:
            result = analyze_template(source, language)
            if result["analysis_content_hash"] != digest:
                raise ValueError("Analysis hash mismatch.")
            validate_placeholders(result["content_html"], result["field_schema"])
        except HTTPException as exc:
            result = None
        except (ValueError, KeyError, TypeError):
            result = None

        try:
            version = cls._load(db, user, template_id, version_id)
            if cls._snapshot(version) != snapshot:
                raise HTTPException(409, "Template changed during analysis. Save or retry again.")
            if version.analysis_status == "completed" and version.analysis_content_hash == digest:
                status = "completed"
            elif result is None:
                version.analysis_status = "failed"
                version.analysis_content_hash = None
                version.analyzed_at = None
                status = "failed"
            else:
                template = db.get(LegalTemplate, version.template_id)
                TemplateContentStorage.reopen_for_write(db, template, version)
                version.content_html = result["content_html"]
                version.field_schema = result["field_schema"]
                version.analysis_content_hash = digest
                version.analyzed_at = utc_now()
                version.analysis_status = "completed"
                status = "completed"
            if status == "completed":
                db.flush()
                LegalTemplateActivation.activate(db, user, template_id, version_id)
            db.commit()
            enqueue(db, LegalTemplateVersion, version_id)
            return {"version_id": version_id, "analysis_status": status,
                    "activated": status == "completed"}
        except Exception:
            db.rollback()
            raise
