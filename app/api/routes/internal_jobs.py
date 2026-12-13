"""Externally triggered jobs; disabled by default."""
import hmac

from fastapi import APIRouter, Header, HTTPException
from sqlalchemy import text

from app.core.config import settings
from app.db.session import engine, SessionLocal
from app.services.document_service import DocumentService

router = APIRouter(prefix="/internal/jobs", tags=["Internal jobs"])
LOCKS = {"trash-cleanup": 81462301, "payment-reminders": 81462302, "backup": 81462303, "expire-content": 81462303, "retention-notifications": 81462305}


@router.post("/{job}", include_in_schema=False)
def run_job(job: str, authorization: str = Header(default="")):
    if not settings.cron_enabled:
        raise HTTPException(503, "Scheduled jobs disabled.")
    if len(settings.cron_secret) < 32 or not hmac.compare_digest(
            authorization.encode(), ("Bearer " + settings.cron_secret).encode()):
        raise HTTPException(401, "Invalid job credentials.")
    enabled = {
        "backup": settings.cron_backup_enabled,
        "retention-notifications": settings.cron_expiration_notifications_enabled,
        "expire-content": settings.cron_content_expiration_enabled,
        "trash-cleanup": settings.cron_trash_cleanup_enabled,
        "payment-reminders": settings.cron_payment_reminders_enabled and settings.payment_reminder_worker_enabled,
    }
    if job not in enabled:
        raise HTTPException(404, "Unknown scheduled job.")
    if not enabled[job]:
        raise HTTPException(503, "Scheduled job disabled.")
    # Use a separate connection to retain the session lock across worker commits.
    with engine.connect() as lock_connection:
        acquired = lock_connection.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCKS[job]}).scalar()
        if not acquired:
            return {"status": "already_running", "job": job}
        try:
            if job == "trash-cleanup":
                with SessionLocal() as db:
                    result = DocumentService.purge_expired_trash(db, dry_run=not settings.trash_cleanup_apply_enabled)
                from app.services.template_trash_cleanup import TemplateTrashCleanup
                from app.services.template_drive_cleanup_queue import run_pending
                with SessionLocal() as db:
                    result["template_cleanup"] = TemplateTrashCleanup.run_expired(
                        db, dry_run=not settings.trash_cleanup_apply_enabled)
                    result["template_drive_cleanup"] = run_pending(
                        db, dry_run=not settings.trash_cleanup_apply_enabled)
            elif job == "expire-content":
                from app.services.content_retention_worker import expire_unbacked_content
                with SessionLocal() as db:
                    result = expire_unbacked_content(db, dry_run=not settings.content_expiration_apply_enabled)
            elif job == "retention-notifications":
                from app.services.content_retention_notices import generate_retention_notices
                with SessionLocal() as db:
                    result = generate_retention_notices(db)
            elif job == "backup":
                from app.services.content_backup_worker import run_backup
                with SessionLocal() as db:
                    result = run_backup(db)
                    if settings.verified_content_cleanup_enabled:
                        from app.services.verified_content_cleanup import run_verified_cleanup
                        result['verified_cleanup'] = run_verified_cleanup(db, dry_run=False)
                        from app.services.content_cleanup import clear_recording_copy
                        from sqlalchemy import select, func
                        from app.models.google_drive import AudioRecording, GoogleDriveConnection
                        recording_cleanup = {}
                        for category in ('audio', 'transcripts'):
                            transcript = category == 'transcripts'
                            model = AudioRecording
                            filters = (model.transcript.is_not(None), model.transcript_expired_at.is_(None),
                                       model.transcript_drive_file_id.is_not(None), model.transcript_sha256.is_not(None)) if transcript else (
                                       model.file_data.is_not(None), model.content_expired_at.is_(None),
                                       model.drive_file_id.is_not(None), model.backup_status == 'backed_up')
                            rows = db.execute(select(model.id, model.user_id).where(
                                model.is_deleted.is_(False),
                                model.user_id.in_(select(GoogleDriveConnection.user_id)),
                                *filters).order_by(func.random()).limit(25)).all()
                            counts = {'cleared': 0, 'failed': 0}
                            for rid, owner in rows:
                                try:
                                    ok = clear_recording_copy(db, rid, owner, transcript=transcript, dry_run=False)
                                    counts['cleared' if ok else 'failed'] += 1
                                    if not ok:
                                        db.rollback()
                                except Exception:
                                    db.rollback()
                                    counts['failed'] += 1
                            recording_cleanup[category] = counts
                        result['recording_cleanup'] = recording_cleanup
            else:
                from app.services.reminder_worker import run_once
                run_once()
                result = {}
            return {"status": "finished", "job": job, "result": result}
        finally:
            try:
                lock_connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCKS[job]})
                lock_connection.commit()
            except Exception:
                lock_connection.invalidate()
                raise
