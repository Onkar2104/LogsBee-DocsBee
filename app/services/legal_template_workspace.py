"""Store reusable workspace drafts independently of ordinary documents."""
import hashlib
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select

from app.models.legal_template import LegalTemplateVersion
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.services.legal_template_analysis_validation import parse_source
from app.services.legal_template_languages import normalize_language
from app.services.template_content_storage import TemplateContentStorage
from app.services.legal_template_placeholders import extract_placeholders, validate_placeholders
from app.schemas.legal_template_fields import TemplateFieldSchema
from app.models.client import ClientCase, utc_now
from app.models.document import Document


class LegalTemplateWorkspace:
    @staticmethod
    def save_draft(db, user, template_id, *, language_code, original_content_html,
                   formatted_content_html=None, active_content_variant="original",
                   version_id=None, field_schema=None):
        """Caller owns commit/rollback. Allow in-place edits only for unreferenced custom workspace versions."""
        template = Repository.get_managed(db, user, template_id, lock=True)
        if template.deleted_at is not None or template.status == "archived":
            raise HTTPException(409, "Archived templates cannot be edited.")
        try:
            language = normalize_language(language_code)
            if field_schema is not None:
                field_schema = TemplateFieldSchema.model_validate(field_schema).model_dump(mode="json")
            for candidate in (original_content_html, formatted_content_html):
                if candidate is None:
                    continue
                if field_schema is None:
                    parse_source(candidate)
                else:
                    keys = set(extract_placeholders(candidate))
                    declared = {field["key"] for field in field_schema["fields"]}
                    if keys - declared:
                        raise ValueError("Undeclared template field.")
            if active_content_variant not in ("original", "formatted"):
                raise ValueError("Invalid content variant.")
            if active_content_variant == "formatted" and formatted_content_html is None:
                raise ValueError("Formatted content is required.")
        except ValueError as exc:
            raise HTTPException(422, "Invalid reusable template content.") from exc

        if version_id is not None:
            version = db.scalar(select(LegalTemplateVersion).where(
                LegalTemplateVersion.template_id == template.id,
                LegalTemplateVersion.id == version_id,
            ).with_for_update().execution_options(populate_existing=True))
            if version is None or version.deleted_at is not None:
                raise HTTPException(404, "Template version not found.")
            if version.content_expired_at is not None:
                raise HTTPException(410, "Template content has expired.")
            if version.published_at is not None or version.review_status != "draft":
                raise HTTPException(409, "Reviewed versions cannot be edited in place.")
            if version.activated_at is not None:
                if template.template_scope != "custom":
                    raise HTTPException(409, "System versions cannot be edited in place.")
                referenced_case = db.scalar(select(ClientCase.id).where(
                    ClientCase.primary_template_version_id == version.id).limit(1))
                referenced_document = db.scalar(select(Document.id).where(
                    Document.template_version_id == version.id).limit(1))
                if referenced_case is not None or referenced_document is not None:
                    raise HTTPException(409, "This version is used by existing cases or documents. Create Version to preserve their content.")
                TemplateContentStorage.reopen_for_write(db, template, version)
                version.activated_at = None
            if version.language_code != language:
                raise HTTPException(422, "Create a new version for a different language.")
        else:
            latest = db.scalar(select(func.max(LegalTemplateVersion.version_number)).where(
                LegalTemplateVersion.template_id == template.id,
                LegalTemplateVersion.language_code == language))
            version = LegalTemplateVersion(
                id=uuid4(), template_id=template.id, language_code=language,
                version_number=(latest or 0) + 1, review_status="draft",
                storage_owner_user_id=template.created_by)
            db.add(version)

        version.canonical_content_sha256 = None
        if version.fallback_created_at is None:
            version.fallback_created_at = utc_now()
        version.original_content_html = original_content_html
        version.formatted_content_html = formatted_content_html
        version.active_content_variant = active_content_variant
        version.content_html = (formatted_content_html if active_content_variant == "formatted"
                                else original_content_html)
        if field_schema is None:
            version.field_schema = {"schema_version": 1, "fields": []}
            version.analysis_status = "pending"
            version.analysis_content_hash = None
            version.analyzed_at = None
        else:
            active_content = (formatted_content_html if active_content_variant == "formatted"
                              else original_content_html)
            try:
                validate_placeholders(active_content, field_schema)
            except ValueError as exc:
                raise HTTPException(422, "Confirmed template fields do not match the active content.") from exc
            version.field_schema = field_schema
            version.analysis_status = "completed"
            version.analysis_content_hash = hashlib.sha256(active_content.encode("utf-8")).hexdigest()
            version.analyzed_at = utc_now()
        version.reviewed_by = None
        version.reviewed_at = None
        version.review_notes = None
        db.flush()
        return version

    @classmethod
    def create_revision(cls, db, user, template_id, version_id):
        """Copy source content into a new, unactivated workspace draft."""
        template = Repository.get_managed(db, user, template_id, lock=True)
        if template.deleted_at is not None or template.status == "archived":
            raise HTTPException(409, "Archived templates cannot be edited.")
        source = db.scalar(select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.id == version_id,
        ))
        if source is None or source.deleted_at is not None:
            raise HTTPException(404, "Template version not found.")
        if source.content_expired_at is not None:
            raise HTTPException(410, "Template content has expired.")
        if source.activated_at is None and source.published_at is None:
            raise HTTPException(409, "Edit the existing draft instead.")
        source_content = TemplateContentStorage.resolve(db, template, source)
        if source_content["original_content_html"] is None:
            raise HTTPException(409, "Legacy templates require a new reusable source.")
        # One unfinished workspace revision per template and language.
        # The parent lock serializes concurrent revision requests.
        existing = db.scalar(select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.language_code == source.language_code,
            LegalTemplateVersion.deleted_at.is_(None),
            LegalTemplateVersion.review_status == "draft",
            LegalTemplateVersion.activated_at.is_(None),
            LegalTemplateVersion.published_at.is_(None),
            LegalTemplateVersion.original_content_html.is_not(None),
        ).order_by(LegalTemplateVersion.version_number.desc()).limit(1)
          .with_for_update().execution_options(populate_existing=True))
        if existing is not None:
            raise HTTPException(409, "An editable revision already exists for this language. Open it in version history.")
        source_schema = None
        active_source = source_content.get("content_html")
        if (source.analysis_status == "completed" and source.analysis_content_hash
                == hashlib.sha256(active_source.encode("utf-8")).hexdigest()):
            try:
                validate_placeholders(active_source, source.field_schema)
                source_schema = source.field_schema
            except ValueError:
                source_schema = None
        revision = cls.save_draft(
            db, user, template_id, language_code=source.language_code,
            original_content_html=source_content["original_content_html"],
            formatted_content_html=source_content["formatted_content_html"],
            active_content_variant=source.active_content_variant,
            field_schema=source_schema,
        )
        # A revision initially contains the exact same content as its source.
        # Reuse the source's verified Drive object when available. The normal
        # post-commit backup path recomputes the snapshot digest and only skips
        # upload when it still matches this reference; edited content therefore
        # follows the existing upload and verification workflow.
        source_owner = getattr(source, "storage_owner_user_id", None) or template.created_by
        if (source.canonical_drive_file_id and source.canonical_content_sha256
                and str(source_owner) == str(revision.storage_owner_user_id)):
            revision.canonical_drive_file_id = source.canonical_drive_file_id
            revision.canonical_content_sha256 = source.canonical_content_sha256
        return revision
