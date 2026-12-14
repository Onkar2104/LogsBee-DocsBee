"""Bounded, non-destructive canonical backup for connected storage owners."""
import logging
from copy import deepcopy
from datetime import datetime, timezone

from sqlalchemy import and_, exists, select, or_, func
from app.core.performance import measure
from app.core.config import settings
from app.models.document import Document
from app.models.document_format_version import DocumentFormatVersion
from app.models.google_drive import AudioRecording, GoogleDriveConnection
from app.models.legal_template import LegalTemplate, LegalTemplateVersion, TemplateDriveCleanupJob
from app.models.user_settings import UserSettings
from app.services.drive_content_storage import DriveContentStorage
from app.services.google_drive_service import GoogleDriveService
from app.services.template_content_storage import TemplateContentStorage
from app.services.template_trash_cleanup import referenced_version

log = logging.getLogger(__name__)


def template_backup_allowed():
    template, version, job = LegalTemplate, LegalTemplateVersion, TemplateDriveCleanupJob
    return and_(
        or_(and_(template.deleted_at.is_(None), version.deleted_at.is_(None)),
            referenced_version(version.id)),
        ~exists().where(job.template_id == template.id,
                        or_(job.purge_template.is_(True), job.version_id == version.id)),
    )


@measure("content_staging")
def stage(db, model, row_id, owner_id, fields, *, verify_readback=False):
    row = db.get(model, row_id)
    if row is None or getattr(row, "is_deleted", False) or row.content_expired_at is not None:
        return False
    if model is Document and row.owner_user_id != owner_id:
        return False
    parent_id = None
    if model is DocumentFormatVersion:
        parent_id = row.document_id
        parent = db.get(Document, parent_id)
        if parent is None or parent.is_deleted or parent.owner_user_id != owner_id:
            return False
    if model is LegalTemplateVersion:
        parent_id = row.template_id
        # Keep parent and version locked from the eligibility check through the
        # remote write and metadata commit. Cleanup uses the same lock order.
        parent = db.scalar(select(LegalTemplate).where(LegalTemplate.id == parent_id)
                           .with_for_update().execution_options(populate_existing=True))
        row = db.scalar(select(LegalTemplateVersion).join(LegalTemplate).where(
            LegalTemplateVersion.id == row_id, LegalTemplateVersion.template_id == parent_id,
            template_backup_allowed()
        ).with_for_update(of=LegalTemplateVersion).execution_options(populate_existing=True))
        if (parent is None or parent.template_scope != "custom"
                or row is None or row.content_expired_at is not None
                or (row.storage_owner_user_id or parent.created_by) != owner_id):
            db.rollback()
            return False
    if row.fallback_created_at is None:
        backed_up = bool(row.canonical_content_sha256 and row.canonical_drive_file_id)
        if model is LegalTemplateVersion:
            db.rollback()
        return backed_up
    snapshot = deepcopy({name: getattr(row, name) for name in fields})
    original_refs = (row.canonical_drive_file_id, row.canonical_content_sha256)
    if row.canonical_content_sha256 and row.canonical_drive_file_id:
        # A matching digest alone is not enough if a different writer edited the row.
        from hashlib import sha256
        import json
        encoded = json.dumps({"schema_version": 1, **snapshot}, ensure_ascii=False,
                             allow_nan=False, separators=(",", ":")).encode("utf-8")
        if sha256(encoded).hexdigest() == row.canonical_content_sha256:
            verified = not verify_readback or DriveContentStorage.download(
                db, owner_id, row.canonical_drive_file_id,
                row.canonical_content_sha256) == {"schema_version": 1, **snapshot}
            if model is LegalTemplateVersion:
                db.rollback()
            return verified
    fallback_age = row.fallback_created_at
    if model is not LegalTemplateVersion:
        db.commit()
    remote = DriveContentStorage.upload(db, owner_id, row_id, {"schema_version": 1, **snapshot})
    if verify_readback and DriveContentStorage.download(db, owner_id, remote["file_id"], remote["sha256"]) != {"schema_version": 1, **snapshot}:
        db.rollback()
        return False
    if model is DocumentFormatVersion:
        parent = db.scalar(select(Document).where(Document.id == parent_id)
                           .with_for_update().execution_options(populate_existing=True))
        if parent is None or parent.is_deleted or parent.owner_user_id != owner_id:
            db.rollback()
            return False
    current = row if model is LegalTemplateVersion else db.scalar(
        select(model).where(model.id == row_id).with_for_update().execution_options(populate_existing=True))
    if current is None or getattr(current, "is_deleted", False) or current.content_expired_at is not None or current.fallback_created_at != fallback_age or any(
            getattr(current, name) != value for name, value in snapshot.items()):
        db.rollback()
        return False
    if (current.canonical_drive_file_id, current.canonical_content_sha256) != original_refs:
        db.rollback()
        return False
    if model is DocumentFormatVersion and current.document_id != parent_id:
        db.rollback()
        return False
    if model is Document and current.owner_user_id != owner_id:
        db.rollback()
        return False
    if model is LegalTemplateVersion:
        if (parent.template_scope != "custom" or current.template_id != parent_id
                or (current.storage_owner_user_id or parent.created_by) != owner_id):
            db.rollback()
            return False
        current.storage_owner_user_id = owner_id
    current.canonical_drive_file_id = remote["file_id"]
    current.canonical_content_sha256 = remote["sha256"]
    db.commit()
    return True


@measure("content_backup")
def backup_custom_template_after_commit(db, version_id):
    """Best-effort immediate backup; call only after the authorized write commits."""
    try:
        version = db.get(LegalTemplateVersion, version_id)
        if version is None or version.content_expired_at is not None:
            return False
        template = db.get(LegalTemplate, version.template_id)
        if template is None or template.template_scope != "custom":
            return False
        owner_id = version.storage_owner_user_id or template.created_by
        if not owner_id or not GoogleDriveService.connection(db, str(owner_id)):
            return False
        backed_up = stage(db, LegalTemplateVersion, version_id, owner_id,
                          TemplateContentStorage.FIELDS)
        if backed_up:
            from app.core.config import settings
            if settings.verified_content_cleanup_enabled:
                from app.services.verified_template_cleanup import clear_verified_template
                clear_verified_template(db, version_id, dry_run=False)
        return backed_up
    except Exception as exc:
        db.rollback()
        log.warning("Immediate template backup deferred: error=%s", type(exc).__name__)
        return False


def run_backup(db, *, owner_id=None, automatic=True, limit=25):
    """Process at most limit pending resources in each category. Never clear content."""
    if not 1 <= limit <= 500:
        raise ValueError("Limit must be between 1 and 500")
    # Rotate global scheduled batches so a permanently failing oldest record
    # cannot monopolize every batch. Keep user-triggered retries oldest-first.
    def batch_order(*columns):
        return (func.random(),) if automatic and owner_id is None else columns

    owners = select(GoogleDriveConnection.user_id)
    if automatic:
        owners = owners.outerjoin(UserSettings, UserSettings.user_id == GoogleDriveConnection.user_id).where(
            or_(UserSettings.user_id.is_(None), UserSettings.automatic_backup_enabled.is_(True)))
    if owner_id is not None:
        owners = owners.where(GoogleDriveConnection.user_id == owner_id)
    owners = owners.subquery()
    eligible = select(owners.c.user_id)
    jobs = []
    documents = db.execute(select(Document.id, Document.owner_user_id).where(
        Document.owner_user_id.in_(eligible), Document.is_deleted.is_(False),
        Document.content_expired_at.is_(None),
        Document.fallback_created_at.is_not(None),
        or_(Document.canonical_content_sha256.is_(None), Document.canonical_drive_file_id.is_(None)),
    ).order_by(*batch_order(Document.created_at, Document.id)).limit(limit)).all()
    jobs.extend((Document, rid, owner, ("content", "template_values_snapshot")) for rid, owner in documents)
    versions = db.execute(select(DocumentFormatVersion.id, Document.owner_user_id).join(
        Document, Document.id == DocumentFormatVersion.document_id).where(
        Document.owner_user_id.in_(eligible), Document.is_deleted.is_(False),
        DocumentFormatVersion.is_deleted.is_(False), DocumentFormatVersion.content_expired_at.is_(None),
        DocumentFormatVersion.fallback_created_at.is_not(None),
        or_(DocumentFormatVersion.canonical_content_sha256.is_(None), DocumentFormatVersion.canonical_drive_file_id.is_(None)),
    ).order_by(*batch_order(DocumentFormatVersion.created_at, DocumentFormatVersion.id)).limit(limit)).all()
    jobs.extend((DocumentFormatVersion, rid, owner, ("content_json", "content_html")) for rid, owner in versions)
    templates = db.execute(select(LegalTemplateVersion.id, LegalTemplate.created_by,
        LegalTemplateVersion.storage_owner_user_id).join(LegalTemplate).where(
        LegalTemplate.template_scope == "custom", LegalTemplateVersion.content_expired_at.is_(None),
        template_backup_allowed(),
        or_(LegalTemplateVersion.storage_owner_user_id.in_(eligible),
            LegalTemplateVersion.storage_owner_user_id.is_(None) & LegalTemplate.created_by.in_(eligible)),
        LegalTemplateVersion.fallback_created_at.is_not(None),
        or_(LegalTemplateVersion.canonical_content_sha256.is_(None), LegalTemplateVersion.canonical_drive_file_id.is_(None)),
    ).order_by(*batch_order(LegalTemplateVersion.created_at, LegalTemplateVersion.id)).limit(limit)).all()
    jobs.extend((LegalTemplateVersion, rid, storage_owner or creator, TemplateContentStorage.FIELDS)
                for rid, creator, storage_owner in templates)
    audio_query = select(AudioRecording.id, AudioRecording.user_id).where(
        AudioRecording.user_id.in_(eligible), AudioRecording.is_deleted.is_(False),
        AudioRecording.content_expired_at.is_(None), AudioRecording.file_data.is_not(None),
    )
    audio_query = audio_query.where(or_(AudioRecording.drive_file_id.is_(None),
                                        AudioRecording.backup_status != "backed_up"))
    audio = db.execute(audio_query.order_by(*batch_order(AudioRecording.created_at, AudioRecording.id)).limit(limit)).all()
    transcript_query = select(AudioRecording.id, AudioRecording.user_id).where(
        AudioRecording.user_id.in_(eligible), AudioRecording.is_deleted.is_(False),
        AudioRecording.transcript_expired_at.is_(None), AudioRecording.transcript.is_not(None))
    transcript_query = transcript_query.where(or_(AudioRecording.transcript_sha256.is_(None),
                                                  AudioRecording.transcript_drive_file_id.is_(None)))
    transcripts = db.execute(transcript_query.order_by(*batch_order(
        AudioRecording.transcript_fallback_created_at, AudioRecording.id)).limit(limit)).all()
    counts = {"backed_up": 0, "failed": 0, "total": len(jobs) + len(audio) + len(transcripts),
              "transcripts_backed_up": 0, "transcripts_failed": 0}
    for model, rid, owner, fields in jobs:
        try:
            ok = stage(db, model, rid, owner, fields, verify_readback=True)
            counts["backed_up" if ok else "failed"] += 1
            if not ok:
                db.rollback()
        except Exception as exc:
            db.rollback()
            counts["failed"] += 1
            log.warning("Canonical backup failed: model=%s exception=%s", model.__name__, type(exc).__name__)
    for rid, owner in audio:
        try:
            GoogleDriveService.backup_recording(db, str(owner), rid, preserve_fallback=True)
            counts["backed_up"] += 1
        except Exception as exc:
            db.rollback()
            counts["failed"] += 1
            log.warning("Audio backup failed: %s", type(exc).__name__)
    from app.services.audio_transcript_storage import backup_transcript
    for rid, owner in transcripts:
        try:
            status = backup_transcript(db, owner, rid, clear=False)
            if status != "backed_up":
                raise RuntimeError("Transcript backup incomplete.")
            counts["transcripts_backed_up"] += 1
            counts["backed_up"] += 1
        except Exception as exc:
            db.rollback()
            counts["transcripts_failed"] += 1
            counts["failed"] += 1
            log.warning("Transcript backup failed: %s", type(exc).__name__)
    from app.services.docx_backup_recovery import run_docx_recovery
    counts["docx_recovery"] = run_docx_recovery(db, owner_id=owner_id, automatic=automatic, limit=limit)
    return counts
