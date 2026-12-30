"""Template version operations. All writes share the caller's transaction."""
from uuid import uuid4

from app.core.api_errors import FieldValidationError
from fastapi import HTTPException
from sqlalchemy import func, select

from app.models.legal_template import LegalTemplateVersion
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.schemas.legal_template import TemplateVersionCreate
from app.services.legal_template_languages import normalize_language
from app.services.legal_template_placeholders import validate_placeholders
from app.services.template_content_storage import TemplateContentStorage


class LegalTemplateVersions:
    @staticmethod
    def list_versions(db, user, template_id, *, page=1, page_size=10,
                      language_code=None, include_managed=False):
        query = Repository.version_query(db, user, template_id,
                                         include_managed=include_managed)
        if not 1 <= page <= 100000 or not 1 <= page_size <= 100:
            raise FieldValidationError(["query", "page" if not 1 <= page <= 100000 else "page_size"], "pagination_invalid")
        if language_code is not None:
            try:
                language = normalize_language(language_code)
            except ValueError as exc:
                raise FieldValidationError(["query", "language_code"], "language_invalid") from exc
            query = query.where(LegalTemplateVersion.language_code == language)
        latest_rows = db.execute(select(LegalTemplateVersion.language_code, func.max(LegalTemplateVersion.version_number)).where(
            LegalTemplateVersion.template_id == template_id,
            Repository.usable_version_predicate(Repository.get_visible(db, user, template_id, include_managed=include_managed).template_scope),
        ).group_by(LegalTemplateVersion.language_code)).all()
        latest = dict(latest_rows)
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        items = db.scalars(query.order_by(
            LegalTemplateVersion.created_at.desc(), LegalTemplateVersion.id.desc()
        ).offset((page - 1) * page_size).limit(page_size)).all()
        pages = (total + page_size - 1) // page_size
        return {"items": items, "latest_usable_versions": latest, "pagination": {"page": page, "page_size": page_size,
                "total_records": total, "total_pages": pages,
                "has_next": page < pages, "has_previous": page > 1}}

    @staticmethod
    def _active_managed(db, user, template_id):
        template = Repository.get_managed(db, user, template_id, lock=True)
        if template.deleted_at is not None or template.status == "archived":
            raise HTTPException(409, "Archived templates cannot be edited.")
        return template

    @staticmethod
    def _validated(data):
        schema = data.field_schema.model_dump(mode="json")
        try:
            language = normalize_language(data.language_code)
            validate_placeholders(data.content_html, schema)
        except ValueError as exc:
            raise FieldValidationError(["body", "language_code"], "language_invalid") from exc
        return language, schema

    @classmethod
    def create_version(cls, db, user, template_id, data: TemplateVersionCreate):
        # Serialize version allocation using the parent template lock.
        template = cls._active_managed(db, user, template_id)
        language, schema = cls._validated(data)
        version = LegalTemplateVersion(
            id=uuid4(), template_id=template.id, version_number=Repository.next_version_number(db, template, language),
            language_code=language, content_html=data.content_html,
            field_schema=schema, review_status="draft", storage_owner_user_id=template.created_by)
        db.add(version)
        db.flush()
        return version

    @classmethod
    def update_draft(cls, db, user, template_id, version_id, data: TemplateVersionCreate):
        template = cls._active_managed(db, user, template_id)
        version = db.scalar(select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.id == version_id
        ).with_for_update().execution_options(populate_existing=True))
        if version is None or version.deleted_at is not None:
            raise HTTPException(404, "Template version not found.")
        if version.content_expired_at is not None:
            raise HTTPException(410, "Template content has expired.")
        if (version.review_status != "draft" or version.activated_at is not None
                or version.published_at is not None):
            raise HTTPException(409, "Only draft versions can be edited.")
        if version.original_content_html is not None:
            raise HTTPException(409, "Use the template workspace to edit this draft.")
        language, schema = cls._validated(data)
        if language != version.language_code:
            raise FieldValidationError(["body", "language_code"], "version_language")
        TemplateContentStorage.reopen_for_write(db, template, version)
        version.content_html = data.content_html
        version.field_schema = schema
        version.reviewed_by = None
        version.reviewed_at = None
        version.review_notes = None
        db.flush()
        return version
