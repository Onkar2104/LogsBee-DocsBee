"""Review operations; caller must commit or roll back the transaction."""
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select

from app.core.config import settings
from app.models.legal_template import LegalTemplate, LegalTemplateVersion
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.services.client_service import ClientService
from app.services.legal_template_placeholders import validate_placeholders
from app.services.template_content_storage import TemplateContentStorage
from app.services.legal_template_review import submit_for_review, record_review, publish_template


class LegalTemplatePublication:
    @staticmethod
    def require_reviewer(user):
        account_id, actor_id, _ = ClientService.require_permission(user, "cases.view")
        try:
            allowed = {UUID(item.strip()) for item in settings.legal_template_reviewer_ids.split(",") if item.strip()}
        except ValueError:
            raise HTTPException(503, "Reviewer configuration is invalid.")
        if actor_id not in allowed:
            raise HTTPException(403, "Authorized legal reviewer required.")
        return account_id, actor_id

    @classmethod
    def _locked(cls, db, user, template_id, version_id, *, system=False, reviewer=False):
        if system or reviewer:
            account_id, actor_id = cls.require_reviewer(user)
            query = select(LegalTemplate).where(LegalTemplate.id == template_id)
            if system:
                query = query.where(LegalTemplate.template_scope == "system",
                                    LegalTemplate.account_id.is_(None))
            else:
                query = query.where(LegalTemplate.template_scope == "custom",
                                    LegalTemplate.account_id == account_id)
            template = db.scalar(query.with_for_update().execution_options(populate_existing=True))
        else:
            _, actor_id = Repository.require_admin(user)
            template = Repository.get_managed(db, user, template_id, lock=True)
        if template is None:
            raise HTTPException(404, "Template not found.")
        if template.deleted_at is not None or template.status == "archived":
            raise HTTPException(409, "Archived template cannot be reviewed.")
        version = db.scalar(select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.id == version_id
        ).with_for_update().execution_options(populate_existing=True))
        if version is None or version.deleted_at is not None:
            raise HTTPException(404, "Template version not found.")
        if version.content_expired_at is not None:
            raise HTTPException(410, "Template content has expired.")
        if version.activated_at is not None or version.original_content_html is not None:
            raise HTTPException(409, "Workspace versions use automatic activation, not legal review.")
        TemplateContentStorage.hydrate(db, template, version)
        return template, version, actor_id

    @classmethod
    def submit(cls, db, user, template_id, version_id, *, system=False):
        template, version, _ = cls._locked(db, user, template_id, version_id, system=system)
        try:
            validate_placeholders(version.content_html, version.field_schema)
            submit_for_review(template, version)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        db.flush()
        return version

    @classmethod
    def review(cls, db, user, template_id, version_id, data, *, system=False):
        template, version, actor_id = cls._locked(db, user, template_id, version_id,
                                                  system=system, reviewer=True)
        try:
            if data.approved:
                validate_placeholders(version.content_html, version.field_schema)
            record_review(template, version, actor_id, approved=data.approved, notes=data.notes)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        db.flush()
        return version

    @classmethod
    def publish(cls, db, user, template_id, version_id, *, system=False):
        template, version, _ = cls._locked(db, user, template_id, version_id, system=system)
        try:
            validate_placeholders(version.content_html, version.field_schema)
            publish_template(template, version)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        db.flush()
        return {"template": template, "version": version}
