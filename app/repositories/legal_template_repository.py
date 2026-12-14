"""Account-scoped template queries. Global review is deliberately not exposed."""
from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select

from app.models.legal_template import LegalTemplate, LegalTemplateVersion
from app.services.client_service import ClientService


class LegalTemplateRepository:
    @staticmethod
    def approved_version_predicate():
        return and_(LegalTemplateVersion.review_status == "approved",
                    LegalTemplateVersion.reviewed_by.is_not(None),
                    LegalTemplateVersion.reviewed_at.is_not(None),
                    LegalTemplateVersion.published_at.is_not(None))

    @classmethod
    def usable_version_predicate(cls, scope):
        return and_(LegalTemplateVersion.deleted_at.is_(None), LegalTemplateVersion.content_expired_at.is_(None), or_(cls.approved_version_predicate(),
                   and_(scope == "custom",
                        LegalTemplateVersion.activated_at.is_not(None),
                        LegalTemplateVersion.original_content_html.is_not(None))))

    @staticmethod
    def is_usable_version(template, version, *, existing_reference=False):
        if not existing_reference and (template.deleted_at is not None or version.deleted_at is not None):
            return False
        return bool(version.content_expired_at is None and (
            (version.review_status == "approved" and version.reviewed_by
             and version.reviewed_at and version.published_at)
            or (template.template_scope == "custom" and version.activated_at
                and version.original_content_html is not None)))

    @staticmethod
    def require_analysis_ready(template, version):
        if (template.template_scope == "custom" and version.activated_at is not None
                and (version.analysis_status != "completed"
                     or not version.analysis_content_hash or version.analyzed_at is None)):
            raise HTTPException(409, "Identify template fields before generating a case document.")

    @classmethod
    def usable_predicate(cls, account_id):
        approved = select(LegalTemplateVersion.id).where(
            LegalTemplateVersion.template_id == LegalTemplate.id,
            cls.usable_version_predicate(LegalTemplate.template_scope),
        ).correlate(LegalTemplate).exists()
        return and_(LegalTemplate.deleted_at.is_(None), LegalTemplate.status == "published", approved,
                    or_(and_(LegalTemplate.template_scope == "system",
                             LegalTemplate.account_id.is_(None)),
                        and_(LegalTemplate.template_scope == "custom",
                             LegalTemplate.account_id == account_id)))

    @classmethod
    def visible_query(cls, user, *, include_managed=False):
        account_id, _, admin = ClientService.require_permission(user, "cases.view")
        predicate = cls.usable_predicate(account_id)
        if include_managed:
            if not admin:
                raise HTTPException(403, "Only account administrators can manage templates.")
            predicate = or_(predicate, and_(LegalTemplate.template_scope == "custom",
                                           LegalTemplate.account_id == account_id))
        return select(LegalTemplate).where(predicate, LegalTemplate.deleted_at.is_(None))

    @classmethod
    def get_visible(cls, db, user, template_id, *, include_managed=False, lock=False):
        query = cls.visible_query(user, include_managed=include_managed).where(LegalTemplate.id == template_id)
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        row = db.scalar(query)
        if row is None:
            raise HTTPException(404, "Template not found.")
        return row

    @staticmethod
    def require_admin(user):
        account_id, actor_id, admin = ClientService.require_permission(user, "cases.view")
        if not admin:
            raise HTTPException(403, "Only account administrators can manage templates.")
        return account_id, actor_id

    @classmethod
    def get_managed(cls, db, user, template_id, *, lock=False):
        account_id, _ = cls.require_admin(user)
        query = select(LegalTemplate).where(
            LegalTemplate.id == template_id,
            LegalTemplate.template_scope == "custom",
            LegalTemplate.account_id == account_id)
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        row = db.scalar(query)
        if row is None:
            raise HTTPException(404, "Template not found.")
        return row

    @classmethod
    def version_query(cls, db, user, template_id, *, include_managed=False):
        template = cls.get_visible(db, user, template_id, include_managed=include_managed)
        query = select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.deleted_at.is_(None))
        if not (include_managed and template.template_scope == "custom"):
            query = query.where(cls.usable_version_predicate(template.template_scope))
        return query

    @classmethod
    def get_version(cls, db, user, template_id, version_id, *, include_managed=False, lock=False):
        query = cls.version_query(db, user, template_id, include_managed=include_managed).where(
            LegalTemplateVersion.id == version_id)
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        row = db.scalar(query)
        if row is None:
            raise HTTPException(404, "Template version not found.")
        return row

    @staticmethod
    def next_version_number(db, template, language):
        """Allocate under the parent lock, including permanently removed versions."""
        latest = db.scalar(select(func.max(LegalTemplateVersion.version_number)).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.language_code == language))
        removed = (getattr(template, "deleted_version_numbers", None) or {}).get(language, 0)
        return max(latest or 0, removed) + 1
