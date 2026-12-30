from app.schemas.audio import validate_audio
from app.core.api_errors import CodedHTTPException, ErrorCode, FieldValidationError
from app.api.openapi_responses import api_responses
from app.schemas import response_contracts as contracts
from fastapi import Response as OpenAPIResponse

import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from app.api.dependencies.current_user import get_current_user
from app.core.config import settings
from app.db.session import get_db
from app.models.document import Document
from app.models.user_settings import UserSettings
from app.services.document_service import DocumentService
from app.schemas.logsbee import LogsbeeUserContext
from app.services.google_drive_service import GoogleDriveService
from app.services.audio_transcript_storage import read_transcript, transcript_status
from app.services.content_retention_notices import active_notices, generate_retention_notices
from app.models.google_drive import ContentRetentionNotice
from sqlalchemy import select, func, update

router = APIRouter(tags=["Google Drive"])

MAX_RECORDING_SIZE = 25 * 1024 * 1024
ALLOWED_RECORDING_TYPES = {
    "audio/webm", "audio/ogg", "audio/wav", "audio/x-wav",
    "audio/mpeg", "audio/mp4", "audio/aac", "audio/flac",
    "video/webm", "application/octet-stream",
}


@router.get(
    "/google-drive/connect",
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503, success=contracts.DriveConnect),
)
def connect_google_drive(
    recovery: bool = Query(default=False),
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    return {"authorization_url": GoogleDriveService.authorization_url(db, user.id, recovery=recovery)}


@router.get(
    "/google-drive/callback",
    status_code=307,
    response_class=OpenAPIResponse,
    responses=api_responses(500, redirect=True),
)
def google_drive_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    base_url = settings.frontend_app_url.rstrip("/")
    recovery = bool(state and state.startswith("r_"))
    if recovery:
        base_url += "/drive/reauth-complete"
        if error or not code:
            return RedirectResponse(f"{base_url}?google_drive=error")
        try:
            GoogleDriveService.complete_oauth(db, code, state)
            return RedirectResponse(f"{base_url}?google_drive=connected")
        except Exception:
            return RedirectResponse(f"{base_url}?google_drive=error")
    if error or not code or not state:
        return RedirectResponse(f"{base_url}/drive?google_drive=error")
    try:
        email = GoogleDriveService.complete_oauth(db, code, state)
        return RedirectResponse(f"{base_url}/drive?google_drive=connected&email={quote(email)}")
    except Exception:
        return RedirectResponse(f"{base_url}/?google_drive=error")


@router.get(
    "/google-drive/retention-notices",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.RetentionNotices,
    ),
)
def list_retention_notices(
    page: int = Query(1, ge=1, le=100000),
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    owner_id = GoogleDriveService._user_id(user.id)
    query = active_notices(db, owner_id)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    unread = db.scalar(select(func.count()).select_from(
        query.where(ContentRetentionNotice.read_at.is_(None)).subquery()))
    rows = db.scalars(query.order_by(ContentRetentionNotice.created_at.desc(),
        ContentRetentionNotice.id.desc()).offset((page - 1) * 10).limit(10)).all()
    return {"items": [{"id": row.id, "resource_type": row.resource_type,
        "resource_id": row.resource_id, "threshold": row.threshold,
        "expires_at": row.fallback_started_at + timedelta(days=15),
        "created_at": row.created_at, "read_at": row.read_at} for row in rows],
        "unread": unread, "pagination": {"page": page, "page_size": 10,
            "total_records": total, "has_next": page * 10 < total, "has_previous": page > 1}}


@router.post(
    "/google-drive/retention-notices/refresh",
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503, success=contracts.Created),
)
def refresh_retention_notices(db: Session = Depends(get_db),
                             user: LogsbeeUserContext = Depends(get_current_user)):
    return generate_retention_notices(db, owner_id=GoogleDriveService._user_id(user.id))


@router.patch(
    "/google-drive/retention-notices/read-all",
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503, success=contracts.Updated),
)
def read_all_retention_notices(db: Session = Depends(get_db),
                              user: LogsbeeUserContext = Depends(get_current_user)):
    owner_id = GoogleDriveService._user_id(user.id)
    result = db.execute(update(ContentRetentionNotice).where(
        ContentRetentionNotice.user_id == owner_id, ContentRetentionNotice.read_at.is_(None)
    ).values(read_at=datetime.now(timezone.utc)))
    db.commit()
    return {"updated": result.rowcount}


@router.patch(
    "/google-drive/retention-notices/{notice_id}/read",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.ReadNotice,
    ),
)
def read_retention_notice(notice_id: uuid.UUID, db: Session = Depends(get_db),
                          user: LogsbeeUserContext = Depends(get_current_user)):
    owner_id = GoogleDriveService._user_id(user.id)
    row = db.scalar(select(ContentRetentionNotice).where(
        ContentRetentionNotice.id == notice_id, ContentRetentionNotice.user_id == owner_id))
    if row is None:
        raise HTTPException(404, "Notification not found.")
    if row.read_at is None:
        row.read_at = datetime.now(timezone.utc)
        db.commit()
    return {"id": notice_id, "read": True}


@router.get(
    "/google-drive/status",
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503, success=contracts.DriveStatus),
)
def google_drive_status(
    verify: bool = Query(default=False),
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    connection = GoogleDriveService.connection(db, user.id)
    reauth_required = False
    if verify and connection is not None:
        try:
            GoogleDriveService._access_token(db, connection)
        except CodedHTTPException as exc:
            if exc.code != ErrorCode.GOOGLE_DRIVE_REAUTH_REQUIRED:
                raise
            reauth_required = True
    return {
        "connected": connection is not None and not reauth_required,
        "google_email": connection.google_email if connection else None,
        "reauth_required": reauth_required,
    }


@router.delete(
    "/google-drive/disconnect",
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503, success=contracts.Message),
)
def disconnect_google_drive(
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    connection = GoogleDriveService.connection(db, user.id)
    if connection:
        db.delete(connection)
        db.commit()
    return {"message": "Google Drive disconnected. Existing files remain in your Google Drive."}


@router.post(
    "/google-drive/backup-pending",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.BackupPending,
    ),
)
def backup_pending_files(
    manual: bool = Query(default=False),
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    """Resume backups without overlapping another bulk backup or expiration job."""
    from app.db.session import engine
    from sqlalchemy import text
    from app.api.routes.internal_jobs import LOCKS
    with engine.connect() as lock:
        key = LOCKS["backup"]
        acquired = lock.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}).scalar()
        if not acquired:
            raise HTTPException(409, "A backup or retention job is already running. Retry shortly.")
        try:
            return _backup_pending_files(db, user, manual)
        finally:
            try:
                lock.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
                lock.commit()
            except Exception:
                lock.invalidate()
                raise


def _backup_pending_files(db, user, manual):
    user_uuid = GoogleDriveService._user_id(user.id)
    preferences = db.query(UserSettings).filter(UserSettings.user_id == user_uuid).first()
    if not manual and preferences is not None and not preferences.automatic_backup_enabled:
        raise HTTPException(status_code=409, detail="Automatic backup is disabled in your settings.")

    connection = GoogleDriveService.connection(db, user.id)
    if connection is None:
        raise CodedHTTPException(status_code=409, detail="Connect Google Drive before backing up pending files.", code=ErrorCode.DRIVE_NOT_CONNECTED)

    pending_documents = db.query(Document).filter(
        Document.owner_user_id == user_uuid,
        Document.is_deleted.is_(False),
        Document.content_expired_at.is_(None),
        Document.backup_status != "backed_up",
    ).order_by(Document.created_at.asc()).limit(25).all()
    from app.models.google_drive import AudioRecording
    pending_audio = db.query(AudioRecording).filter(
        AudioRecording.user_id == user_uuid,
        AudioRecording.is_deleted.is_(False),
        AudioRecording.content_expired_at.is_(None),
        AudioRecording.backup_status != "backed_up",
    ).order_by(AudioRecording.created_at.asc()).limit(25).all()

    results = []
    for document in pending_documents:
        try:
            outcome = DocumentService.backup(db, document.id, user)
            results.append({"id": str(document.id), "type": "document", "status": "backed_up", "progress": 100, "details": outcome})
        except HTTPException as exc:
            db.rollback()
            results.append({"id": str(document.id), "type": "document", "status": "failed", "progress": 0, "error": exc.detail})

    for recording in pending_audio:
        try:
            outcome = GoogleDriveService.backup_recording(db, user.id, recording.id)
            results.append({"id": str(recording.id), "type": "audio", "status": "backed_up", "progress": 100, "details": outcome})
        except HTTPException as exc:
            results.append({"id": str(recording.id), "type": "audio", "status": "failed", "progress": 0, "error": exc.detail})

    from app.services.content_backup_worker import run_backup
    canonical = run_backup(db, owner_id=user_uuid, automatic=not manual)
    return {
        "canonical": canonical,
        "total": len(results),
        "backed_up": sum(1 for item in results if item["status"] == "backed_up"),
        "failed": sum(1 for item in results if item["status"] == "failed"),
        "items": results,
    }


def recording_transcript_fields(item):
    """Serialize local metadata without contacting Google Drive."""
    status = transcript_status(item)
    expired = item.transcript_expired_at is not None
    value = None if expired else item.transcript
    remote = bool(item.transcript_drive_file_id and item.transcript_sha256)
    return {"transcript": value, "transcript_backup_status": status,
            "transcript_available": not expired and (value is not None or remote),
            "transcript_unavailable": not expired and value is None and bool(
                item.transcript_drive_file_id or item.transcript_sha256) and not remote,
            "transcript_fallback_created_at": item.transcript_fallback_created_at,
            "transcript_expired_at": item.transcript_expired_at}


@router.get(
    "/recordings",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.Page[contracts.Recording],
    ),
)
def list_recordings(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    result = GoogleDriveService.recordings(db, user.id, page, page_size)
    return {
        "items": [{
            "id": str(item.id),
            "file_name": item.file_name,
            "mime_type": item.mime_type,
            "file_size": item.file_size,
            "duration_seconds": item.duration_seconds,
            "language": item.language,
            **recording_transcript_fields(item),
            "fallback_created_at": item.fallback_created_at,
            "content_expired_at": item.content_expired_at,
            "backup_status": item.backup_status,
            "document_id": str(item.document_id) if item.document_id else None,
            "created_at": item.created_at.isoformat(),
        } for item in result["items"]],
        "pagination": result["pagination"],
    }


@router.get(
    "/recordings/trash",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.Page[contracts.RecordingTrash],
    ),
)
def list_audio_trash(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    return GoogleDriveService.list_audio_trash(db, user, page, page_size)


@router.post(
    "/recordings/{recording_id}/restore",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.MessageId,
    ),
)
def restore_audio_recording(
    recording_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    return GoogleDriveService.restore_recording(db, recording_id, user)


@router.delete(
    "/recordings/{recording_id}/permanent",
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503, success=contracts.Message),
)
def permanently_delete_audio_recording(
    recording_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    return GoogleDriveService.permanently_delete_recording(db, recording_id, user)


@router.post(
    "/recordings/{recording_id}/backup",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.RecordingBackup,
    ),
)
def backup_recording(
    recording_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    return GoogleDriveService.backup_recording(db, user.id, recording_id)


@router.post(
    "/recordings/{recording_id}/transcript/backup",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.TranscriptBackup,
    ),
)
def backup_recording_transcript(
    recording_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    from app.services.audio_transcript_storage import backup_transcript
    return {"transcript_backup_status": backup_transcript(db, user.id, recording_id)}


@router.get(
    "/recordings/{recording_id}/transcript",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.RecordingTranscript,
    ),
)
def recording_transcript(
    recording_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    from sqlalchemy import select
    from app.models.google_drive import AudioRecording
    item = db.scalar(select(AudioRecording).where(
        AudioRecording.id == recording_id,
        AudioRecording.user_id == GoogleDriveService._user_id(user.id),
        AudioRecording.is_deleted.is_(False)))
    if item is None:
        raise HTTPException(404, "Recording not found.")
    return {"transcript": read_transcript(db, item),
            "transcript_backup_status": transcript_status(item)}


@router.get(
    "/recordings/{recording_id}/content",
    response_class=OpenAPIResponse,
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        binary=('audio/webm', 'audio/ogg', 'audio/wav', 'audio/x-wav', 'audio/mpeg', 'audio/mp4', 'audio/aac', 'audio/flac', 'video/webm', 'application/octet-stream'),
    ),
)
def recording_content(
    recording_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    content, filename, mime_type = GoogleDriveService.download(db, user.id, recording_id)
    safe_name = filename.replace('"', "")
    return Response(
        content=content,
        media_type=mime_type,
        headers={"Content-Disposition": f'inline; filename="{safe_name}"'},
    )


@router.delete(
    "/recordings/{recording_id}",
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503, success=contracts.Message),
)
def delete_recording(
    recording_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    GoogleDriveService.trash_recording(db, recording_id, user)
    return {"message": "Recording moved to Trash. It can be restored for 30 days."}



@router.post(
    "/recordings/upload",
    status_code=201,
    responses=api_responses(
        400, 401, 403, 404, 409, 410, 413, 415, 422, 500, 502, 503,
        success=contracts.RecordingUpload,
        success_status=201,
    ),
)
def upload_recording(
    file: UploadFile = File(...),
    duration: float | None = Query(default=None, ge=0),
    language: str | None = Query(default=None, min_length=2, max_length=10),
    transcript: str | None = Form(default=None),
    document_id: uuid.UUID | None = Form(default=None),
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    media_type = (file.content_type or "").split(";")[0].strip().lower()
    if media_type and media_type not in ALLOWED_RECORDING_TYPES:
        raise FieldValidationError(["body", "file"], "recording_format", status=415)
    audio_bytes = file.file.read(MAX_RECORDING_SIZE + 1)
    if not audio_bytes:
        raise FieldValidationError(["body", "file"], "recording_empty", status=400)
    if len(audio_bytes) > MAX_RECORDING_SIZE:
        raise FieldValidationError(["body", "file"], "recording_size", status=413)

    validate_audio(audio_bytes, media_type, language)
    if document_id:
        linked_document = db.get(Document, document_id)
        if not linked_document or linked_document.is_deleted or str(linked_document.owner_user_id) != user.id:
            raise HTTPException(status_code=403, detail="Audio can only be attached to a document you own.")

    filename = file.filename or "browser-recording.webm"
    saved = None
    try:
        saved = GoogleDriveService.upload_recording(
            db=db, user_id=user.id, audio=audio_bytes, filename=filename,
            mime_type=media_type or "application/octet-stream",
            duration=duration, language=language, transcript=transcript,
            document_id=document_id,
        )
    except HTTPException:
        db.rollback()

    if saved is None:
        from app.models.google_drive import AudioRecording
        item = AudioRecording(
            user_id=GoogleDriveService._user_id(user.id),
            document_id=document_id,
            drive_file_id=None,
            file_data=audio_bytes,
            backup_status="not_backed_up",
            file_name=filename,
            mime_type=media_type or "application/octet-stream",
            file_size=len(audio_bytes),
            duration_seconds=duration,
            language=language,
            transcript=transcript,
            transcript_fallback_created_at=datetime.now(timezone.utc) if transcript is not None else None,
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        saved = {"id": str(item.id), "file_name": item.file_name, "backup_status": item.backup_status}

    return {"saved": True, "recording": saved, "backup_status": saved.get("backup_status", "backed_up")}
