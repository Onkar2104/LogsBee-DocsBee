"""Template Trash eligibility and database finalization."""
from datetime import timedelta, timezone
import logging

from fastapi import HTTPException
from sqlalchemy import exists, or_, select, tuple_, union_all
from sqlalchemy.orm import load_only

from app.models.client import ClientCase, utc_now
from app.models.document import Document
from app.models.legal_template import LegalTemplate, LegalTemplateVersion, TemplateDriveCleanupJob
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.services.template_drive_cleanup import storage_blocker
from app.services.template_drive_cleanup_queue import (
    cancel_unused, cleanup_status, jobs_for, request_retry, stage_cleanup,
)

log = logging.getLogger(__name__)
VERSION_METADATA = (
    LegalTemplateVersion.deleted_at, LegalTemplateVersion.content_expired_at,
    LegalTemplateVersion.version_number, LegalTemplateVersion.language_code,
    LegalTemplateVersion.repository_content_path, LegalTemplateVersion.storage_owner_user_id,
    LegalTemplateVersion.canonical_drive_file_id, LegalTemplateVersion.canonical_content_sha256,
)


def referenced_version(version_id):
    return or_(
        exists().where(Document.template_version_id == version_id),
        exists().where(ClientCase.primary_template_version_id == version_id),
    )


class TemplateTrashCleanup:
    @staticmethod
    def blockers(db, versions):
        ids = [version.id for version in versions]
        if not ids:
            return []
        reasons = []
        if db.scalar(select(Document.id).where(Document.template_version_id.in_(ids)).limit(1)):
            reasons.append("document_reference")
        if db.scalar(select(ClientCase.id).where(ClientCase.primary_template_version_id.in_(ids)).limit(1)):
            reasons.append("case_reference")
        return reasons

    @classmethod
    def deletion_blockers(cls, db, versions):
        reasons = cls.blockers(db, versions)
        if any(v.repository_content_path for v in versions):
            reasons.append("repository_content")
        if not reasons:
            for version in versions:
                if version.canonical_drive_file_id:
                    reason = storage_blocker(db, version)
                    if reason and reason not in reasons:
                        reasons.append(reason)
        return reasons

    @staticmethod
    def after(value, cutoff):
        # PostgreSQL returns aware timestamps. SQLite fixtures store UTC without a timezone.
        return value.replace(tzinfo=value.tzinfo or timezone.utc) > cutoff

    @staticmethod
    def trashed_versions(db, template, version_id=None):
        if version_id is None and template.deleted_at is None:
            raise HTTPException(409, "Move the template to Trash first.")
        if version_id is not None and template.deleted_at is not None:
            raise HTTPException(409, "Manage permanent deletion from the parent template in Trash.")
        query = select(LegalTemplateVersion).options(load_only(*VERSION_METADATA)).where(
            LegalTemplateVersion.template_id == template.id)
        if version_id is not None:
            query = query.where(LegalTemplateVersion.id == version_id)
        versions = list(db.scalars(query.order_by(LegalTemplateVersion.id)
                                   .with_for_update().execution_options(populate_existing=True)))
        if version_id is not None and (not versions or versions[0].deleted_at is None):
            raise HTTPException(404, "Deleted version not found.")
        return versions

    @staticmethod
    def delete_rows(db, template, versions, version_id):
        if version_id is not None:
            version = versions[0]
            numbers = dict(template.deleted_version_numbers)
            numbers[version.language_code] = max(numbers.get(version.language_code, 0), version.version_number)
            template.deleted_version_numbers = numbers
        for version in versions:
            db.delete(version)
        db.flush()
        if version_id is None:
            db.delete(template)
            db.flush()

    @classmethod
    def purge(cls, db, user, template_id, version_id=None, *, dry_run=True):
        template = Repository.get_managed(db, user, template_id, lock=True)
        return cls._purge_locked(db, template, version_id, dry_run=dry_run)

    @classmethod
    def _purge_locked(cls, db, template, version_id=None, *, dry_run=True, cutoff=None):
        versions = cls.trashed_versions(db, template, version_id)
        deleted_at = template.deleted_at if version_id is None else versions[0].deleted_at
        if cutoff is not None and cls.after(deleted_at, cutoff):
            return "retained", ["retention_period"]
        existing = jobs_for(db, template.id, version_id)
        if existing and all(job.purge_template == (version_id is None) for job in existing):
            if not dry_run and cutoff is None:
                request_retry(existing)
            return "queued", []
        reasons = cls.deletion_blockers(db, versions)
        if reasons:
            return "retained", reasons
        drive_backed = any(version.canonical_drive_file_id for version in versions)
        if not dry_run:
            if existing:
                cancel_unused(db, existing)
            if drive_backed:
                stage_cleanup(db, template, versions, purge_template=version_id is None)
            else:
                cls.delete_rows(db, template, versions, version_id)
        return ("queued" if drive_backed else "purged"), []

    @staticmethod
    def trash_details(db, template_id, version_id):
        query = select(LegalTemplateVersion).options(load_only(*VERSION_METADATA)).where(
            LegalTemplateVersion.template_id == template_id)
        if version_id is not None:
            query = query.where(LegalTemplateVersion.id == version_id)
        versions = list(db.scalars(query))
        state = cleanup_status(jobs_for(db, template_id, version_id))
        expired = [v for v in versions if v.content_expired_at is not None]
        can_restore = not versions or len(expired) < len(versions)
        return {
            "cleanup": state,
            "deletion_blockers": TemplateTrashCleanup.deletion_blockers(db, versions) if state is None else [],
            "content_expired": bool(expired),
            "can_restore": can_restore and (state is None or state["can_restore"]),
        }

    @staticmethod
    def expired_candidates(db, cutoff, *, after=None, limit=100):
        # Use a keyset across both categories so retained rows do not starve newer items.
        template, version, job = LegalTemplate, LegalTemplateVersion, TemplateDriveCleanupJob
        parents = select(template.id.label("template_id"), template.id.label("id"),
                         template.deleted_at.label("deleted_at")).where(
            template.template_scope == "custom", template.deleted_at <= cutoff,
            ~exists().where(job.template_id == template.id, job.purge_template.is_(True)))
        versions = select(template.id, version.id, version.deleted_at).join(
            template, template.id == version.template_id).where(
            template.template_scope == "custom", template.deleted_at.is_(None),
            version.deleted_at <= cutoff, ~exists().where(job.version_id == version.id))
        candidates = union_all(parents, versions).subquery()
        query = select(candidates).order_by(candidates.c.deleted_at, candidates.c.id).limit(limit)
        if after is not None:
            query = query.where(tuple_(candidates.c.deleted_at, candidates.c.id) > after)
        return list(db.execute(query).all())

    @classmethod
    def run_expired(cls, db, *, dry_run=True, limit=100):
        cutoff = utc_now() - timedelta(days=30)
        counts = dict(dry_run=dry_run, examined=0, eligible=0, purged=0, queued=0,
                      retained=0, failed=0)
        cursor = None
        while counts["eligible"] < limit:
            candidates = cls.expired_candidates(db, cutoff, after=cursor, limit=limit)
            db.rollback()
            if not candidates:
                break
            for template_id, item_id, deleted_at in candidates:
                cursor = (deleted_at, item_id)
                counts["examined"] += 1
                try:
                    template = db.scalar(select(LegalTemplate).where(
                        LegalTemplate.id == template_id, LegalTemplate.template_scope == "custom"
                    ).with_for_update(skip_locked=True).execution_options(populate_existing=True))
                    if template is None:
                        db.rollback()
                        counts["retained"] += 1
                        continue
                    outcome, _ = cls._purge_locked(
                        db, template, None if item_id == template_id else item_id,
                        dry_run=dry_run, cutoff=cutoff)
                    if dry_run or outcome == "retained":
                        db.rollback()
                    else:
                        db.commit()
                    if outcome == "retained":
                        counts["retained"] += 1
                    else:
                        counts["eligible"] += 1
                        if not dry_run:
                            counts[outcome] += 1
                except HTTPException:
                    db.rollback()
                    counts["retained"] += 1
                except Exception as exc:
                    db.rollback()
                    counts["failed"] += 1
                    log.warning("Template Trash cleanup failed: %s", type(exc).__name__)
                if counts["eligible"] == limit:
                    break
        return counts
