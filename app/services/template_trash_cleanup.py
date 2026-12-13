"""Conservative trash cleanup. Caller owns the transaction.
Drive-backed records are retained until a verified Drive cleanup protocol exists.
"""
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select

from app.models.client import ClientCase, utc_now
from app.models.document import Document
from app.models.legal_template import LegalTemplate, LegalTemplateVersion
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository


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
        if any(v.canonical_drive_file_id or v.repository_content_path for v in versions):
            reasons.append("external_content")
        return reasons

    @classmethod
    def purge(cls, db, user, template_id, version_id=None, *, dry_run=True):
        template = Repository.get_managed(db, user, template_id, lock=True)
        return cls._purge_locked(db, template, version_id, dry_run=dry_run)

    @classmethod
    def _purge_locked(cls, db, template, version_id=None, *, dry_run=True, cutoff=None):
        query = select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id)
        if version_id is not None:
            if template.deleted_at is not None:
                raise HTTPException(409, "Restore the parent template first.")
            query = query.where(LegalTemplateVersion.id == version_id)
        versions = list(db.scalars(query.order_by(LegalTemplateVersion.id)
                                  .with_for_update().execution_options(populate_existing=True)))
        if version_id is None:
            if template.deleted_at is None:
                raise HTTPException(409, "Move the template to Trash first.")
        elif not versions or versions[0].deleted_at is None:
            raise HTTPException(404, "Deleted version not found.")
        deleted_at = template.deleted_at if version_id is None else versions[0].deleted_at
        if cutoff is not None and deleted_at > cutoff:
            return {"eligible": False, "blockers": ["retention_period"], "dry_run": dry_run, "version_count": len(versions)}
        reasons = cls.blockers(db, versions)
        if not dry_run and not reasons:
            for version in versions:
                db.delete(version)
            db.flush()
            if version_id is None:
                db.delete(template)
                db.flush()
        return {"eligible": not reasons, "blockers": reasons,
                "dry_run": dry_run, "version_count": len(versions)}

    @staticmethod
    def expired_candidates(db, *, limit=100):
        cutoff = utc_now() - timedelta(days=30)
        parents = list(db.scalars(select(LegalTemplate.id).where(
            LegalTemplate.template_scope == "custom",
            LegalTemplate.deleted_at <= cutoff
        ).order_by(LegalTemplate.deleted_at, LegalTemplate.id).limit(limit)))
        versions = list(db.execute(select(LegalTemplateVersion.template_id, LegalTemplateVersion.id)
            .join(LegalTemplate, LegalTemplate.id == LegalTemplateVersion.template_id)
            .where(LegalTemplate.template_scope == "custom",
                   LegalTemplate.deleted_at.is_(None),
                   LegalTemplateVersion.deleted_at <= cutoff)
            .order_by(LegalTemplateVersion.deleted_at, LegalTemplateVersion.id).limit(limit)))
        return {"templates": parents, "versions": versions}


    @classmethod
    def run_expired(cls, db, *, dry_run=True, limit=100):
        cutoff = utc_now() - timedelta(days=30)
        candidates = cls.expired_candidates(db, limit=limit)
        targets = [(tid, None) for tid in candidates["templates"]]
        targets.extend((tid, vid) for tid, vid in candidates["versions"])
        db.rollback()
        counts = {"dry_run": dry_run, "examined": 0, "eligible": 0,
                  "purged": 0, "retained": 0, "failed": 0}
        for tid, vid in targets:
            counts["examined"] += 1
            try:
                template = db.scalar(select(LegalTemplate).where(
                    LegalTemplate.id == tid, LegalTemplate.template_scope == "custom"
                ).with_for_update().execution_options(populate_existing=True))
                if template is None:
                    db.rollback()
                    counts["retained"] += 1
                    continue
                result = cls._purge_locked(db, template, vid, dry_run=dry_run, cutoff=cutoff)
                if result["eligible"]:
                    counts["eligible"] += 1
                    if not dry_run:
                        db.commit()
                        counts["purged"] += 1
                    else:
                        db.rollback()
                else:
                    db.rollback()
                    counts["retained"] += 1
            except HTTPException:
                db.rollback()
                counts["retained"] += 1
            except Exception:
                db.rollback()
                counts["failed"] += 1
        return counts
