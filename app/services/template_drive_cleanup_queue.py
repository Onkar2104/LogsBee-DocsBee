"""Stage remote cleanup jobs in the caller's transaction.

Staging is not yet exposed to API callers. No remote deletion occurs here.
"""
from fastapi import HTTPException
from sqlalchemy import select

from app.models.legal_template import LegalTemplate, LegalTemplateVersion, TemplateDriveCleanupJob
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.services.template_trash_cleanup import TemplateTrashCleanup
from app.services.template_drive_cleanup import preflight


def stage_cleanup(db, user, template_id, version_id):
    template = Repository.get_managed(db, user, template_id, lock=True)
    version = db.scalar(select(LegalTemplateVersion).where(
        LegalTemplateVersion.template_id == template.id,
        LegalTemplateVersion.id == version_id
    ).with_for_update().execution_options(populate_existing=True))
    if version is None:
        raise HTTPException(404, "Template version not found.")
    if template.deleted_at is None and version.deleted_at is None:
        raise HTTPException(409, "Move the item to Trash first.")
    blockers = TemplateTrashCleanup.blockers(db, [version])
    if any(reason != "external_content" for reason in blockers):
        raise HTTPException(409, "Template version is referenced.")
    if version.repository_content_path:
        raise HTTPException(409, "Repository content is protected.")
    existing = db.scalar(select(TemplateDriveCleanupJob).where(
        TemplateDriveCleanupJob.file_id == version.canonical_drive_file_id
    ))
    if existing is not None:
        if (existing.account_id != template.account_id
                or existing.version_id != version.id
                or existing.owner_user_id != version.storage_owner_user_id
                or existing.sha256 != version.canonical_content_sha256):
            raise HTTPException(409, "Conflicting cleanup job.")
        return existing
    reason = preflight(db, version)
    if reason:
        raise HTTPException(409, "Drive cleanup blocked: " + reason)
    job = TemplateDriveCleanupJob(
        account_id=template.account_id, template_id=template.id,
        version_id=version.id, owner_user_id=version.storage_owner_user_id,
        file_id=version.canonical_drive_file_id,
        sha256=version.canonical_content_sha256,
        status="pending", attempts=0,
    )
    db.add(job)
    db.flush()
    return job
