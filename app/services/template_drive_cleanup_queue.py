"""Durable Drive deletion state. All writers lock the template before its versions/jobs."""
from collections import deque
from datetime import timedelta
import logging

from fastapi import HTTPException
from sqlalchemy import case, func, select
from sqlalchemy.exc import SQLAlchemyError

from app.models.client import utc_now
from app.models.legal_template import LegalTemplate, TemplateDriveCleanupJob as Job
from app.services.template_drive_cleanup import DriveCleanupError, delete_verified_file, preflight

log = logging.getLogger(__name__)


def jobs_for(db, template_id, version_id=None):
    query = select(Job).where(Job.template_id == template_id)
    if version_id is not None:
        query = query.where(Job.version_id == version_id)
    return list(db.scalars(query.order_by(Job.version_id).execution_options(populate_existing=True)))


def cancel_unused(db, jobs):
    if any(job.started_at is not None or job.status in ("processing", "completed") for job in jobs):
        raise HTTPException(409, "Google Drive cleanup has started. Resolve cleanup before restoring this item.")
    for job in jobs:
        db.delete(job)
    db.flush()


def stage_cleanup(db, template, versions, *, purge_template):
    """Register all files together, after the caller checks the entire target."""
    for version in versions:
        if version.canonical_drive_file_id:
            db.add(Job(
                account_id=template.account_id, template_id=template.id, version_id=version.id,
                owner_user_id=version.storage_owner_user_id, file_id=version.canonical_drive_file_id,
                sha256=version.canonical_content_sha256, purge_template=purge_template,
            ))
    db.flush()


def request_retry(jobs):
    now = utc_now()
    for job in jobs:
        if job.last_error_code:
            if job.status != "completed":
                job.status = "pending"
            job.next_attempt_at = now
            job.last_error_code = None


def cleanup_status(jobs):
    if not jobs:
        return None
    error = next((job.last_error_code for job in jobs if job.last_error_code), None)
    started = any(job.started_at is not None or job.status in ("processing", "completed") for job in jobs)
    return {"status": "failed" if error else "processing" if started else "pending",
            "error_code": error, "can_restore": not started, "can_retry": bool(error)}


def due_targets(db, *, limit):
    version = case((Job.purge_template.is_(False), Job.version_id), else_=None)
    due = func.max(Job.next_attempt_at)
    return db.execute(select(Job.template_id, version)
                      .group_by(Job.template_id, version)
                      .having(due <= utc_now(), func.count().filter(Job.status == "blocked") == 0)
                      .order_by(due, Job.template_id, version).limit(limit)).all()


def recheck_locked(db, template_id, version_id):
    # The row lock is the worker claim. PostgreSQL releases it on crash or disconnect.
    # A durable started_at survives that release and prevents restoration on restart.
    template = db.scalar(select(LegalTemplate).where(
        LegalTemplate.id == template_id, LegalTemplate.template_scope == "custom"
    ).with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if template is None:
        return None

    from app.services.template_trash_cleanup import TemplateTrashCleanup
    jobs = [job for job in jobs_for(db, template_id, version_id)
            if job.purge_template == (version_id is None)]
    if not jobs or any(job.status == "blocked" or
                       TemplateTrashCleanup.after(job.next_attempt_at, utc_now()) for job in jobs):
        return None
    try:
        versions = TemplateTrashCleanup.trashed_versions(db, template, version_id)
    except HTTPException:
        return template, [], jobs, "trash_state_changed"
    reasons = TemplateTrashCleanup.deletion_blockers(db, versions)
    if reasons:
        return template, versions, jobs, reasons[0]
    current = {(v.id, v.storage_owner_user_id, v.canonical_drive_file_id, v.canonical_content_sha256)
               for v in versions if v.canonical_drive_file_id}
    expected = {(j.version_id, j.owner_user_id, j.file_id, j.sha256) for j in jobs}
    if current != expected or any(job.account_id != template.account_id for job in jobs):
        return template, versions, jobs, "storage_metadata_changed"
    return template, versions, jobs, None


def record_failure(db, jobs, error):
    attempts = max(job.attempts for job in jobs) + 1
    delay = min(24 * 60, 5 * 2 ** min(attempts - 1, 9))
    for job in jobs:
        if job.status != "completed":
            job.status = "pending" if error.retryable else "blocked"
        job.attempts = attempts
        job.last_error_code = error.code
        job.next_attempt_at = utc_now() + timedelta(minutes=delay)
    db.commit()
    return "retrying" if error.retryable else "blocked"


def acknowledge_delete(db, job, deleted_at):
    job.status = "completed"
    job.attempts += 1
    job.last_error_code = None
    job.remote_deleted_at = deleted_at
    db.commit()


def process_target(db, template_id, version_id):
    from app.services.template_trash_cleanup import TemplateTrashCleanup

    target = recheck_locked(db, template_id, version_id)
    if target is None:
        db.rollback()
        return "skipped"
    template, versions, jobs, reason = target
    if reason:
        return record_failure(db, jobs, DriveCleanupError(reason))
    remaining = [job for job in jobs if not job.remote_deleted_at]
    if not remaining:
        for job in jobs:
            db.delete(job)
        db.flush()
        TemplateTrashCleanup.delete_rows(db, template, versions, version_id)
        db.commit()
        return "finalized"

    job = remaining[0]
    versions_by_id = {version.id: version for version in versions}
    try:
        if job.started_at is None:
            # Verify every remaining backup before committing the first irreversible intent
            # for this group. Repeat the selected verification under the execution lock.
            checks = remaining if not any(item.started_at for item in jobs) else [job]
            for item in checks:
                _, item.drive_account_email = preflight(db, versions_by_id[item.version_id], item)
            job.started_at = utc_now()
            job.status = "processing"
            db.commit()

            target = recheck_locked(db, template_id, version_id)
            if target is None:
                db.rollback()
                return "skipped"
            _, versions, jobs, reason = target
            if reason:
                return record_failure(db, jobs, DriveCleanupError(reason))
            job = next((item for item in jobs if not item.remote_deleted_at), None)
            if job is None or job.started_at is None:
                db.rollback()
                return "skipped"
            versions_by_id = {version.id: version for version in versions}
        token, _ = preflight(db, versions_by_id[job.version_id], job)
        delete_verified_file(job, token)
    except DriveCleanupError as exc:
        return record_failure(db, jobs, exc)

    # Store the Drive receipt separately from database finalization. If committing
    # the receipt fails while this process still has it, persist it without DELETE.
    job_id = job.id
    deleted_at = utc_now()
    try:
        acknowledge_delete(db, job, deleted_at)
    except SQLAlchemyError:
        db.rollback()
        template = db.scalar(select(LegalTemplate).where(
            LegalTemplate.id == template_id).with_for_update())
        if template is not None:
            current = db.get(Job, job_id, populate_existing=True)
            if current is not None and current.remote_deleted_at is None:
                acknowledge_delete(db, current, deleted_at)
        db.rollback()
    return "remote_deleted"


def run_pending(db, *, dry_run=True, limit=25):
    targets = deque(due_targets(db, limit=limit))
    db.rollback()
    counts = dict(due=len(targets), remote_deleted=0, finalized=0, retrying=0, blocked=0,
                  skipped=0, failed=0)
    if dry_run:
        return counts
    for _ in range(limit):
        if not targets:
            break
        template_id, version_id = targets.popleft()
        try:
            outcome = process_target(db, template_id, version_id)
            counts[outcome] += 1
            if outcome == "remote_deleted":
                # Give a single-file request a chance to finalize on the same run.
                # A separate transaction always consumes the durable receipt.
                target = recheck_locked(db, template_id, version_id)
                ready = target is not None and all(job.remote_deleted_at for job in target[2])
                db.rollback()
                if ready:
                    counts[process_target(db, template_id, version_id)] += 1
                elif target is not None:
                    targets.append((template_id, version_id))
        except Exception as exc:
            db.rollback()
            counts["failed"] += 1
            log.warning("Template Drive cleanup worker failed: %s", type(exc).__name__)
            try:
                target = recheck_locked(db, template_id, version_id)
                if target is not None:
                    jobs = target[2]
                    code = ("database_finalize_failed" if all(job.remote_deleted_at for job in jobs)
                            else "cleanup_internal_error")
                    record_failure(db, jobs, DriveCleanupError(code, retryable=True))
                else:
                    db.rollback()
            except SQLAlchemyError:
                db.rollback()
    return counts
