from app.core.api_errors import FieldValidationError
from app.api.openapi_responses import api_responses
from app.schemas import response_contracts as contracts
from fastapi import Response as OpenAPIResponse

import uuid
import json
import secrets
from urllib.parse import quote
from typing import Literal
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, Response
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session
from sqlalchemy import or_, exists
from app.models.client import CaseAssignment
from app.api.dependencies.current_user import get_current_user
from app.db.session import get_db
from app.core.config import settings
from app.models.client_file import ClientFile
from app.services.client_service import ClientService
from app.services.case_service import CaseService
from app.services.google_drive_service import GoogleDriveService, UPLOAD_API

router = APIRouter(prefix="/clients", tags=["Supporting files"])
MAX_SIZE = 25 * 1024 * 1024

def cipher():
    try:
        return Fernet(settings.client_file_encryption_key.encode())
    except (ValueError, TypeError) as exc:
        raise HTTPException(503, "Supporting file encryption is not configured.") from exc

def scope(db, user, client_id, permission, lock=False):
    ClientService.get_visible(db, user, client_id, "clients.view")
    return ClientService.get_visible(db, user, client_id, permission, lock=lock)

def metadata(item):
    return {"id": item.id, "client_id": item.client_id, "case_id": item.case_id,
            "filename": item.filename, "category": item.category, "mime_type": item.mime_type,
            "file_size": item.file_size, "created_at": item.created_at,
            "is_archived": item.is_archived, "backup_status": "backed_up" if item.drive_file_id else "not_backed_up"}

def query(db, client):
    return db.query(ClientFile).filter(ClientFile.account_id == client.account_id, ClientFile.client_id == client.id)

def visible_query(db, user, client):
    _, user_id, admin = ClientService.require_permission(user, "client_files.view")
    q = query(db, client)
    if not admin and "cases.view" not in user.permission_codes:
        q = q.filter(ClientFile.case_id.is_(None))
    elif not admin:
        q = q.filter(or_(ClientFile.case_id.is_(None), exists().where(CaseAssignment.account_id == ClientFile.account_id, CaseAssignment.client_id == ClientFile.client_id, CaseAssignment.case_id == ClientFile.case_id, CaseAssignment.user_id == user_id)))
    return q

def get_item(db, user, client_id, file_id, permission, lock=False):
    client = scope(db, user, client_id, permission, lock)
    item = visible_query(db, user, client).filter(ClientFile.id == file_id).one_or_none()
    if item is None:
        raise HTTPException(404, "Supporting file not found.")
    return item, client

@router.get(
    "/{client_id}/files",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.Page[contracts.SupportingFile],
    ),
)
def list_files(client_id: uuid.UUID, page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100),
               archived: Literal["active", "archived", "all"] = "active",
               case_id: uuid.UUID | None = None, db: Session = Depends(get_db), user=Depends(get_current_user)):
    client = scope(db, user, client_id, "client_files.view")
    q = visible_query(db, user, client)
    if case_id:
        case, _ = CaseService.get_visible(db, user, case_id)
        if case.client_id != client.id:
            raise HTTPException(404, "Case not found.")
        q = q.filter(ClientFile.case_id == case_id)
    if archived != "all":
        q = q.filter(ClientFile.is_archived.is_(archived == "archived"))
    total = q.count()
    rows = q.order_by(ClientFile.created_at.desc(), ClientFile.id.desc()).offset((page-1)*page_size).limit(page_size).all()
    return {"items": [metadata(row) for row in rows], "pagination": {"page": page, "page_size": page_size,
        "total_records": total, "total_pages": (total+page_size-1)//page_size, "has_next": page*page_size < total, "has_previous": page > 1}}

@router.post(
    "/{client_id}/files",
    status_code=201,
    responses=api_responses(
        401, 403, 404, 409, 413, 415, 422, 500, 502, 503,
        success=contracts.SupportingFile,
        success_status=201,
    ),
)
def upload(client_id: uuid.UUID, file: UploadFile = File(...),
           category: Literal["identity", "address", "certificate", "agreement", "evidence", "other"] = Form("other"),
           case_id: uuid.UUID | None = Form(None), db: Session = Depends(get_db), user=Depends(get_current_user)):
    client = scope(db, user, client_id, "client_files.upload", True)
    if client.is_archived:
        raise HTTPException(409, "Restore the client first.")
    if case_id:
        case, _ = CaseService.get_visible(db, user, case_id, lock=True)
        if case.client_id != client.id or case.is_archived:
            raise FieldValidationError(["body", "case_id"], "case_selection_invalid")
    raw = file.file.read(MAX_SIZE + 1)
    if not raw or len(raw) > MAX_SIZE:
        raise FieldValidationError(["body", "file"], "file_size", status=413)
    # Only permit formats with recognizable signatures; never serve inline.
    formats = [(b"%PDF-", "application/pdf", ".pdf"), (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
               (b"\x89PNG\r\n\x1a\n", "image/png", ".png")]
    match = next(((mime, ext) for sig, mime, ext in formats if raw.startswith(sig)), None)
    if not match:
        raise FieldValidationError(["body", "file"], "file_format", status=415)
    mime, ext = match
    declared = (file.content_type or "").split(";")[0].strip().lower()
    aliases = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg", "image/x-png": "image/png"}
    if declared not in ("", "application/octet-stream") and aliases.get(declared, declared) != mime:
        raise FieldValidationError(["body", "file"], "file_header", status=415)
    name = (file.filename or "file").replace(chr(92), "/").split("/")[-1]
    name = "".join(c for c in name if c.isprintable())[:230]
    name = name.rsplit(".", 1)[0] + ext
    item = ClientFile(account_id=client.account_id, client_id=client.id, case_id=case_id,
        uploaded_by=uuid.UUID(user.id), filename=name, category=category, mime_type=mime,
        file_size=len(raw), encrypted_data=cipher().encrypt(raw))
    db.add(item)
    db.commit()
    db.refresh(item)
    # Persist encrypted bytes first. Drive is a best-effort encrypted backup.
    try:
        connection = GoogleDriveService.connection(db, user.id)
        if connection:
            token = GoogleDriveService._access_token(db, connection)
            boundary = "voicedocs_" + secrets.token_hex(16)
            marker = boundary.encode()
            info = json.dumps({"name": str(item.id) + ".encrypted", "mimeType": "application/octet-stream"}).encode()
            body = b"--" + marker + b"\r\nContent-Type: application/json\r\n\r\n" + info + b"\r\n--" + marker + b"\r\nContent-Type: application/octet-stream\r\n\r\n" + item.encrypted_data + b"\r\n--" + marker + b"--\r\n"
            remote = GoogleDriveService._drive_request("POST", UPLOAD_API + "/files", token,
                params={"uploadType": "multipart", "fields": "id"},
                headers={"Content-Type": "multipart/related; boundary=" + boundary}, content=body)
            item.drive_file_id = remote.json()["id"]
            db.commit()
    except Exception:
        db.rollback()
    db.refresh(item)
    return metadata(item)

@router.get(
    "/{client_id}/files/{file_id}/download",
    response_class=OpenAPIResponse,
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        binary=('application/pdf', 'image/jpeg', 'image/png'),
    ),
)
def download(client_id: uuid.UUID, file_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user)):
    item, _ = get_item(db, user, client_id, file_id, "client_files.view")
    if item.is_archived:
        raise HTTPException(409, "Restore the file before downloading.")
    try:
        raw = cipher().decrypt(item.encrypted_data)
    except InvalidToken as exc:
        raise HTTPException(503, "Supporting file cannot be decrypted.") from exc
    return Response(raw, media_type=item.mime_type, headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(item.filename, safe=""),
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

@router.post(
    "/{client_id}/files/{file_id}/{action}",
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.SupportingFile,
    ),
)
def archive(client_id: uuid.UUID, file_id: uuid.UUID, action: Literal["archive", "restore"],
            db: Session = Depends(get_db), user=Depends(get_current_user)):
    item, client = get_item(db, user, client_id, file_id, "client_files.manage", True)
    if client.is_archived:
        raise HTTPException(409, "Restore the client first.")
    item.is_archived = action == "archive"
    db.commit()
    return metadata(item)

