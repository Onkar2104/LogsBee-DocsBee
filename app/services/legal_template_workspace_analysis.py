"""Analyze custom template drafts outside database transactions."""
import hashlib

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
            print("we are at 70")
            # An omitted schema remains pending for the original AI workflow.
            # Do not accept an explicit empty schema as completed analysis.
            if draft.get("field_schema") is not None:
                from app.schemas.legal_template_fields import TemplateFieldSchema
                print("Try block")
                try:
                    schema = TemplateFieldSchema.model_validate(draft["field_schema"])
                except ValueError as exc:
                    print("Exeception error, at 79", exc)
                    raise HTTPException(422, "Invalid template field schema.") from exc
                if not schema.fields:
                    print("We are at 82")
                    raise HTTPException(422, "Omit the empty field schema to allow AI analysis.")
            print("84: Before save_draft")
            print("Draft keys:", list(draft.keys()))

            # draft.pop("confirm_no_fields", None)

            version = LegalTemplateWorkspace.save_draft(
                db, user, template_id, **draft
            )

            print("85: save_draft completed")

            version_id = version.id

            print("86: Version ID:", version_id)
            print("87: Before activation")

            activated = LegalTemplateActivation.activate(
                db, user, template_id, version_id
            )

            print("88: Activation completed")

            result = {
                "version_id": version_id,
                "analysis_status": activated.analysis_status,
                "activated": True,
            }

            print("90: Before commit")
            db.commit()

            print("91: Before enqueue")
            enqueue(db, LegalTemplateVersion, version_id)

            print("93: Returning result")
            return result
        except Exception as exc:
            import traceback

            print("db rollback at 96")
            print("Exception type:", type(exc).__name__)
            print("Exception message:", str(exc))
            traceback.print_exc()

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
