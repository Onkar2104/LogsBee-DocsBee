"""Custom template management. The caller owns the transaction."""
from uuid import uuid4
from sqlalchemy import select
from app.models.client import utc_now

from app.core.api_errors import FieldValidationError
from fastapi import HTTPException

from app.models.legal_template import LegalTemplate, LegalTemplateVersion
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.schemas.legal_template import TemplateCreate, TemplateUpdate
from app.services.legal_case_template_catalog import resolve_case_template
from app.services.legal_supporting_template_drafts import SUPPORTING_TYPES
from app.services.legal_template_placeholders import validate_placeholders
from app.services.template_drive_cleanup_queue import cancel_unused, jobs_for


class LegalTemplateManagement:
    @classmethod
    def create_custom(cls, db, user, data: TemplateCreate):
        account_id, actor_id = Repository.require_admin(user)
        entry = resolve_case_template(data.legal_category, data.case_type)
        if entry is None or entry["case_type"] != data.case_type:
            raise FieldValidationError(["body", "case_type"], "template_case_type")
        if data.template_kind == "primary":
            if data.document_type != entry["document_type"]:
                raise FieldValidationError(["body", "document_type"], "primary_document_type")
        elif data.document_type not in SUPPORTING_TYPES or data.document_type == entry["document_type"]:
            raise FieldValidationError(["body", "document_type"], "supporting_document_type")
        field_schema = data.version.field_schema.model_dump(mode="json")
        try:
            validate_placeholders(data.version.content_html, field_schema)
        except ValueError as exc:
            raise FieldValidationError(["body", "version", "content_html"], "template_content") from exc
        template_id = uuid4()
        template = LegalTemplate(
            id=template_id, account_id=account_id, created_by=actor_id,
            template_key=f"custom:{template_id}", template_scope="custom",
            name=data.name, template_kind=data.template_kind,
            jurisdiction=entry["jurisdiction"], legal_category=entry["legal_category"],
            case_type=entry["case_type"], document_type=data.document_type,
            status="draft",
        )
        db.add(template)
        db.flush()
        version = LegalTemplateVersion(
            id=uuid4(), template_id=template.id, version_number=1,
            language_code=data.version.language_code,
            content_html=data.version.content_html, field_schema=field_schema,
            review_status="draft", storage_owner_user_id=actor_id,
        )
        db.add(version)
        db.flush()
        return {"template": template, "version": version}


    @classmethod
    def update_custom(cls, db, user, template_id, data: TemplateUpdate):
        template = Repository.get_managed(db, user, template_id, lock=True)
        if template.status == "archived" or template.deleted_at is not None:
            raise HTTPException(409, "Archived templates cannot be edited.")
        template.name = data.name
        db.flush()
        return template

    @classmethod
    def archive_custom(cls, db, user, template_id):
        """Idempotent soft deletion; retain versions and document references."""
        template = Repository.get_managed(db, user, template_id, lock=True)
        if template.deleted_at is None:
            cancel_unused(db, jobs_for(db, template.id))
            _, actor_id = Repository.require_admin(user)
            template.deleted_at = utc_now()
            template.deleted_by = actor_id
            db.flush()
        return template


    @classmethod
    def restore_custom(cls, db, user, template_id):
        template = Repository.get_managed(db, user, template_id, lock=True)
        if template.deleted_at is None:
            return
        expiration_dates = list(db.scalars(select(LegalTemplateVersion.content_expired_at).where(
            LegalTemplateVersion.template_id == template.id
        ).with_for_update()))
        if expiration_dates and all(date is not None for date in expiration_dates):
            raise HTTPException(410, "Template content has expired.")
        cancel_unused(db, jobs_for(db, template.id))
        template.deleted_at = None
        template.deleted_by = None
        db.flush()

    @classmethod
    def set_version_deleted(cls, db, user, template_id, version_id, *, deleted):
        template = Repository.get_managed(db, user, template_id, lock=True)
        if template.deleted_at is not None or template.status == "archived":
            raise HTTPException(409, "Restore the parent template first.")
        version = db.scalar(select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.id == version_id
        ).with_for_update().execution_options(populate_existing=True))
        if version is None:
            raise HTTPException(404, "Template version not found.")
        if deleted and version.deleted_at is None:
            _, actor_id = Repository.require_admin(user)
            version.deleted_at = utc_now()
            version.deleted_by = actor_id
        elif not deleted and version.deleted_at is not None:
            if version.content_expired_at is not None:
                raise HTTPException(410, "Template version content has expired.")
            cancel_unused(db, jobs_for(db, template.id, version.id))
            version.deleted_at = None
            version.deleted_by = None
        db.flush()
