"""Activate saved custom versions without claiming lawyer review."""
import hashlib

from fastapi import HTTPException
from sqlalchemy import select

from app.models.client import utc_now
from app.models.legal_template import LegalTemplateVersion
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.services.legal_template_placeholders import validate_placeholders
from app.services.legal_template_analysis_validation import parse_source
from app.services.template_content_storage import TemplateContentStorage


class LegalTemplateActivation:
    @staticmethod
    def activate(db, user, template_id, version_id):
        """Caller owns the transaction; parent lock serializes activation."""
        template = Repository.get_managed(db, user, template_id, lock=True)
        if template.deleted_at is not None or template.status == "archived":
            raise HTTPException(409, "Archived templates cannot be activated.")
        version = db.scalar(select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.id == version_id,
        ).with_for_update().execution_options(populate_existing=True))
        if version is None or version.deleted_at is not None:
            raise HTTPException(404, "Template version not found.")
        if version.content_expired_at is not None:
            raise HTTPException(410, "Template content has expired.")
        if version.activated_at is not None:
            return version
        if (version.review_status != "draft" or version.published_at is not None
                or version.original_content_html is None):
            raise HTTPException(409, "Save workspace content before activation.")
        TemplateContentStorage.hydrate(db, template, version)
        source = (version.formatted_content_html if version.active_content_variant == "formatted"
                  else version.original_content_html)
        if not source:
            raise HTTPException(422, "Template content is required.")
        try:
            parsed = parse_source(source)
            if not any(node.strip() for node in parsed.nodes):
                raise ValueError("Empty template.")
            if version.analysis_status == "completed":
                if hashlib.sha256(source.encode("utf-8")).hexdigest() != version.analysis_content_hash:
                    raise ValueError("Outdated analysis.")
                validate_placeholders(version.content_html, version.field_schema)
            else:
                if version.content_html != source:
                    TemplateContentStorage.reopen_for_write(db, template, version)
                    version.content_html = source
                version.field_schema = {"schema_version": 1, "fields": []}
                version.analysis_status = "pending"
                version.analysis_content_hash = None
                version.analyzed_at = None
        except ValueError as exc:
            raise HTTPException(422, "Invalid reusable template content.") from exc
        version.activated_at = utc_now()
        template.status = "published"
        db.flush()
        return version
