from app.core.api_errors import CodedHTTPException, ErrorCode
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from app.core.config import settings
from app.core.performance import measure, request_cache_get, request_cache_has, request_cache_set
from app.models.google_drive import AudioRecording, GoogleDriveConnection, GoogleOAuthState
from app.services.docx_converter import html_to_docx, docx_to_html

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_API = "https://www.googleapis.com/drive/v3"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"


class GoogleDriveService:
    _shared_http_client: httpx.Client | None = None

    @staticmethod
    def _http_client() -> httpx.Client:
        client = GoogleDriveService._shared_http_client
        if client is None or client.is_closed:
            client = httpx.Client()
            GoogleDriveService._shared_http_client = client
        return client

    @staticmethod
    def close_http_client() -> None:
        client = GoogleDriveService._shared_http_client
        if client is not None:
            client.close()
            GoogleDriveService._shared_http_client = None

    @staticmethod
    def _configured() -> None:
        if not all((settings.google_client_id, settings.google_client_secret,
                    settings.google_redirect_uri, settings.google_token_encryption_key)):
            raise HTTPException(status_code=503, detail="Google Drive integration is not configured.")

    @staticmethod
    def _fernet() -> Fernet:
        GoogleDriveService._configured()
        try:
            return Fernet(settings.google_token_encryption_key.encode("utf-8"))
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=503, detail="Google token encryption key is invalid.") from exc

    @staticmethod
    def _user_id(value: str) -> uuid.UUID:
        try:
            return uuid.UUID(value)
        except (ValueError, TypeError, AttributeError) as exc:
            raise HTTPException(status_code=400, detail="The authenticated user ID is not a valid UUID.") from exc

    @staticmethod
    @measure("drive_connection")
    def connection(db: Session, user_id: str) -> GoogleDriveConnection | None:
        cache_key = ("drive-connection", id(db), str(user_id))
        if request_cache_has(cache_key):
            return request_cache_get(cache_key)
        connection = db.scalar(select(GoogleDriveConnection).where(
            GoogleDriveConnection.user_id == GoogleDriveService._user_id(user_id)
        ))
        request_cache_set(cache_key, connection)
        return connection

    @staticmethod
    def authorization_url(db: Session, user_id: str) -> str:
        GoogleDriveService._configured()
        state = secrets.token_urlsafe(40)
        db.query(GoogleOAuthState).filter(
            GoogleOAuthState.user_id == GoogleDriveService._user_id(user_id)
        ).delete(synchronize_session=False)
        db.add(GoogleOAuthState(
            state=state,
            user_id=GoogleDriveService._user_id(user_id),
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        ))
        db.commit()
        params = {
            "client_id": settings.google_client_id,
            "redirect_uri": settings.google_redirect_uri,
            "response_type": "code",
            "scope": "openid email https://www.googleapis.com/auth/drive.file",
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
        return AUTH_URL + "?" + urlencode(params)

    @staticmethod
    @measure("drive_token_refresh")
    def _request_token(data: dict) -> dict:
        try:
            response = GoogleDriveService._http_client().post(TOKEN_URL, data=data, timeout=30)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as exc:
            response = getattr(exc, "response", None)
            google_error = ""
            if response is not None:
                try:
                    payload = response.json()
                    google_error = payload.get("error_description") or payload.get("error") or ""
                except ValueError:
                    google_error = ""
            # Google returns invalid_grant when a refresh token has expired,
            # been revoked, or is no longer valid. Give users a clear recovery step.
            if response is not None and response.status_code == 400 and (
                "invalid_grant" in str(getattr(response, "text", "")).lower()
                or "expired or revoked" in google_error.lower()
                or "token has been expired" in google_error.lower()
            ):
                raise HTTPException(
                    status_code=401,
                    detail=(
                        "Your Google Drive connection has expired or been revoked. "
                        "Reconnect Google Drive in Profile & Settings > Drive, then try the backup again."
                    ),
                ) from exc

            reason = f" Google response: {google_error}." if google_error else ""
            status_code = response.status_code if response is not None else 502
            raise HTTPException(
                status_code=502,
                detail=f"Google could not refresh your Drive connection (HTTP {status_code}).{reason}",
            ) from exc

    @staticmethod
    @measure("drive_http")
    def _drive_request(method: str, url: str, token: str, **kwargs) -> httpx.Response:
        headers = kwargs.pop("headers", {})
        headers["Authorization"] = f"Bearer {token}"
        timeout = kwargs.pop("timeout", 90)
        try:
            response = GoogleDriveService._http_client().request(method, url, headers=headers, timeout=timeout, **kwargs)
            response.raise_for_status()
            return response
        except httpx.HTTPError as exc:
            response = getattr(exc, "response", None)
            google_error = ""
            if response is not None:
                try:
                    payload = response.json()
                    error_data = payload.get("error", {})
                    if isinstance(error_data, dict):
                        google_error = error_data.get("message") or error_data.get("status") or ""
                    elif isinstance(error_data, str):
                        google_error = error_data
                except ValueError:
                    google_error = ""
            reason = f" Google response: {google_error}." if google_error else ""
            status_code = response.status_code if response is not None else 502
            raise HTTPException(
                status_code=502,
                detail=f"Google Drive API request failed (HTTP {status_code}).{reason}",
            ) from exc

    @staticmethod
    def _create_folder(token: str) -> str:
        response = GoogleDriveService._drive_request(
            "POST", f"{DRIVE_API}/files", token,
            params={"fields": "id"},
            json={"name": "DocsBee Recordings", "mimeType": "application/vnd.google-apps.folder"},
        )
        return response.json()["id"]

    @staticmethod
    def complete_oauth(db: Session, code: str, state: str) -> str:
        GoogleDriveService._configured()
        record = db.get(GoogleOAuthState, state)
        if not record:
            raise HTTPException(status_code=400, detail="Google authorization state is invalid or expired.")
        expiry = record.expires_at
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        if expiry < datetime.now(timezone.utc):
            db.delete(record)
            db.commit()
            raise HTTPException(status_code=400, detail="Google authorization state is invalid or expired.")
        user_id = record.user_id
        db.delete(record)
        db.commit()

        tokens = GoogleDriveService._request_token({
            "code": code,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "redirect_uri": settings.google_redirect_uri,
            "grant_type": "authorization_code",
        })
        access_token = tokens.get("access_token")
        if not access_token:
            raise HTTPException(status_code=502, detail="Google did not return an access token.")

        try:
            profile = GoogleDriveService._http_client().get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {access_token}"}, timeout=20,
            )
            profile.raise_for_status()
            email = profile.json().get("email", "Google account")
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail="Could not read the connected Google account.") from exc

        existing = db.scalar(select(GoogleDriveConnection).where(
            GoogleDriveConnection.user_id == user_id
        ))
        refresh_token = tokens.get("refresh_token")
        if not refresh_token:
            # Never report a successful reconnect by silently reusing a revoked token.
            raise HTTPException(status_code=400, detail="Google did not return a refresh token. Reconnect and approve access.")
        # Verify the newly issued refresh token before replacing the stored connection.
        refreshed = GoogleDriveService._request_token({
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        })
        if not refreshed.get("access_token"):
            raise HTTPException(status_code=502, detail="Google did not return an access token.")
        if existing and existing.google_email.casefold() != email.casefold():
            raise HTTPException(status_code=409, detail="Reconnect the original Google account to retain access to existing files.")
        folder_id = (existing.recordings_folder_id if existing and existing.recordings_folder_id
                     else GoogleDriveService._create_folder(access_token))
        encrypted = GoogleDriveService._fernet().encrypt(refresh_token.encode()).decode()
        if existing:
            existing.google_email = email
            existing.encrypted_refresh_token = encrypted
            existing.recordings_folder_id = folder_id
        else:
            db.add(GoogleDriveConnection(
                user_id=user_id, google_email=email,
                encrypted_refresh_token=encrypted, recordings_folder_id=folder_id,
            ))
        db.commit()
        return email

    @staticmethod
    @measure("drive_token")
    def _access_token(db: Session, connection: GoogleDriveConnection) -> str:
        cache_key = ("drive-token", id(db), str(connection.user_id))
        if request_cache_has(cache_key):
            return request_cache_get(cache_key)
        try:
            refresh_token = GoogleDriveService._fernet().decrypt(
                connection.encrypted_refresh_token.encode()
            ).decode()
        except InvalidToken as exc:
            raise HTTPException(status_code=503, detail="Stored Google credentials cannot be decrypted. Reconnect Google Drive.") from exc
        tokens = GoogleDriveService._request_token({
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        })
        token = tokens.get("access_token")
        if not token:
            raise HTTPException(status_code=502, detail="Google did not return an access token.")
        request_cache_set(cache_key, token)
        return token

    @staticmethod
    def upload_recording(
        db: Session, user_id: str, audio: bytes, filename: str, mime_type: str,
        duration: float | None = None, language: str | None = None,
        transcript: str | None = None, document_id: uuid.UUID | None = None,
        recording_id: uuid.UUID | None = None,
        *, preserve_fallback: bool = False,
    ) -> dict | None:
        if recording_id is not None:
            existing = db.scalar(select(AudioRecording).where(
                AudioRecording.id == recording_id,
                AudioRecording.user_id == GoogleDriveService._user_id(user_id),
                AudioRecording.is_deleted.is_(False),
            ))
            if existing is None:
                raise HTTPException(404, "Recording not found.")
            if existing.content_expired_at is not None:
                raise HTTPException(410, "Recording content has expired.")
        connection = GoogleDriveService.connection(db, user_id)
        if not connection:
            return None
        token = GoogleDriveService._access_token(db, connection)
        safe_name = (filename or "recording.webm").replace("/", "_").replace(chr(92), "_")[:240]
        boundary = "voicedocs_" + secrets.token_hex(16)
        metadata = json.dumps({"name": safe_name, "parents": [connection.recordings_folder_id]}).encode("utf-8")
        marker = boundary.encode("ascii")
        body = (
            b"--" + marker + b"\r\n"
            b"Content-Type: application/json; charset=UTF-8\r\n\r\n" + metadata + b"\r\n"
            b"--" + marker + b"\r\n"
            + f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8") + audio + b"\r\n"
            b"--" + marker + b"--"
        )
        response = GoogleDriveService._drive_request(
            "POST", f"{UPLOAD_API}/files", token,
            params={"uploadType": "multipart", "fields": "id,name,mimeType,size,md5Checksum"},
            headers={"Content-Type": f"multipart/related; boundary={boundary}"}, content=body,
        )
        remote = response.json()
        import hashlib
        if (not remote.get("id") or str(remote.get("size")) != str(len(audio))
                or remote.get("md5Checksum") != hashlib.md5(audio).hexdigest()):
            raise HTTPException(status_code=502, detail="Google Drive audio upload could not be verified.")
        if preserve_fallback:
            readback = GoogleDriveService._drive_request(
                "GET", f"{DRIVE_API}/files/{remote['id']}", token, params={"alt": "media"}).content
            if readback != audio:
                raise HTTPException(502, "Audio migration verification failed.")
        item = None
        if recording_id is not None:
            item = db.scalar(select(AudioRecording).where(
                AudioRecording.id == recording_id,
                AudioRecording.user_id == GoogleDriveService._user_id(user_id),
                AudioRecording.is_deleted.is_(False),
            ).with_for_update().execution_options(populate_existing=True))
            if item is None or item.content_expired_at is not None or item.file_data != audio:
                raise HTTPException(409, "Recording changed during backup.")
        if item is None:
            item = AudioRecording(
                user_id=GoogleDriveService._user_id(user_id),
                document_id=document_id,
                file_name=remote.get("name", safe_name),
                mime_type=remote.get("mimeType", mime_type),
                file_size=int(remote.get("size", len(audio))),
                duration_seconds=duration, language=language, transcript=transcript,
                transcript_fallback_created_at=datetime.now(timezone.utc) if transcript is not None else None,
            )
            db.add(item)
        item.drive_file_id = remote["id"]
        if not preserve_fallback and (recording_id is None or settings.verified_content_cleanup_enabled):
            item.file_data = None
            item.fallback_created_at = None
        elif recording_id is None:
            item.file_data = audio
            item.fallback_created_at = datetime.now(timezone.utc)
        item.backup_status = "backed_up"
        item.last_backup_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(item)
        from app.services.audio_transcript_storage import backup_transcript_best_effort
        transcript_backup_status = (None if preserve_fallback else
            backup_transcript_best_effort(db, user_id, item.id))
        return {"id": str(item.id), "file_name": item.file_name,
                "drive_file_id": item.drive_file_id, "backup_status": item.backup_status,
                "transcript_backup_status": transcript_backup_status}

    @staticmethod
    @measure("drive_folder")
    def _documents_folder(db: Session, connection: GoogleDriveConnection, token: str) -> str:
        if connection.documents_folder_id:
            return connection.documents_folder_id
        response = GoogleDriveService._drive_request(
            "POST", f"{DRIVE_API}/files", token,
            params={"fields": "id"},
            json={"name": "DocsBee Documents", "mimeType": "application/vnd.google-apps.folder"},
        )
        connection.documents_folder_id = response.json()["id"]
        db.commit()
        return connection.documents_folder_id

    @staticmethod
    def upload_document(db: Session, owner_user_id: str, document_id: str, title: str, content: str) -> dict:
        connection = GoogleDriveService.connection(db, owner_user_id)
        if not connection:
            raise CodedHTTPException(status_code=409, detail="Connect Google Drive before creating or saving a document.", code=ErrorCode.DRIVE_NOT_CONNECTED)
        token = GoogleDriveService._access_token(db, connection)
        folder_id = GoogleDriveService._documents_folder(db, connection, token)
        safe_title = (title or "Untitled document").replace("/", "_").replace(chr(92), "_").strip()[:220]
        filename = f"{safe_title or 'Untitled document'}.docx"
        docx_content = html_to_docx(content)
        boundary = "voicedocs_" + secrets.token_hex(16)
        marker = boundary.encode("ascii")
        metadata = json.dumps({
            "name": filename,
            "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "parents": [folder_id],
        }).encode("utf-8")
        body = (
            b"--" + marker + b"\r\n"
            b"Content-Type: application/json; charset=UTF-8\r\n\r\n"
            + metadata + b"\r\n"
            b"--" + marker + b"\r\n"
            b"Content-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document\r\n\r\n"
            + docx_content + b"\r\n"
            b"--" + marker + b"--"
        )
        response = GoogleDriveService._drive_request(
            "POST", f"{UPLOAD_API}/files", token,
            params={"uploadType": "multipart", "fields": "id,name,webViewLink,mimeType"},
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
            content=body,
        )
        return response.json()


    @staticmethod
    def upload_formatted_version(db: Session, owner_user_id: str, document_id: str, version_number: int, title: str, content_html: str) -> dict:
        """Create a separate DOCX file for one formatted document version."""
        return GoogleDriveService.upload_document(
            db,
            owner_user_id,
            f"{document_id}-formatted-v{version_number}",
            f"{title} - Formatted v{version_number}",
            content_html,
        )

    @staticmethod
    def update_drive_document(db: Session, owner_user_id: str, drive_file_id: str, title: str, content: str) -> dict:
        connection = GoogleDriveService.connection(db, owner_user_id)
        if not connection:
            raise CodedHTTPException(status_code=409, detail="Reconnect the document owner's Google Drive to save changes.", code=ErrorCode.DRIVE_NOT_CONNECTED)
        token = GoogleDriveService._access_token(db, connection)
        safe_title = (title or "Untitled document").replace("/", "_").replace(chr(92), "_").strip()[:220]
        boundary = "voicedocs_" + secrets.token_hex(16)
        marker = boundary.encode("ascii")
        metadata = json.dumps({"name": f"{safe_title or 'Untitled document'}.docx", "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}).encode("utf-8")
        body = (
            b"--" + marker + b"\r\n"
            b"Content-Type: application/json; charset=UTF-8\r\n\r\n"
            + metadata + b"\r\n"
            b"--" + marker + b"\r\n"
            b"Content-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document\r\n\r\n"
            + html_to_docx(content) + b"\r\n"
            b"--" + marker + b"--"
        )
        response = GoogleDriveService._drive_request(
            "PATCH", f"{UPLOAD_API}/files/{drive_file_id}", token,
            params={"uploadType": "multipart", "fields": "id,name,webViewLink,mimeType"},
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
            content=body,
        )
        return response.json()

    @staticmethod
    def download_document(db: Session, owner_user_id: str, drive_file_id: str) -> str:
        connection = GoogleDriveService.connection(db, owner_user_id)
        if not connection:
            raise CodedHTTPException(status_code=409, detail="Reconnect the document owner's Google Drive to access this document.", code=ErrorCode.DRIVE_NOT_CONNECTED)
        token = GoogleDriveService._access_token(db, connection)
        metadata = GoogleDriveService._drive_request(
            "GET", f"{DRIVE_API}/files/{drive_file_id}", token,
            params={"fields": "mimeType,name"},
        ).json()
        response = GoogleDriveService._drive_request(
            "GET", f"{DRIVE_API}/files/{drive_file_id}", token, params={"alt": "media"}
        )
        # Read existing HTML backups during the transition; new saves convert
        # them to DOCX through update_drive_document.
        if metadata.get("mimeType") == "text/html" or (metadata.get("name") or "").lower().endswith(".html"):
            return response.content.decode("utf-8")
        return docx_to_html(response.content)

    @staticmethod
    def recordings(db: Session, user_id: str, page: int = 1, page_size: int = 10) -> dict:
        user_uuid = GoogleDriveService._user_id(user_id)
        base_query = select(AudioRecording).options(defer(AudioRecording.file_data)).where(
            AudioRecording.user_id == user_uuid, AudioRecording.is_deleted.is_(False))
        total_records = db.scalar(
            select(func.count()).select_from(AudioRecording).where(AudioRecording.user_id == user_uuid, AudioRecording.is_deleted.is_(False))
        ) or 0
        items = list(db.scalars(
            base_query.order_by(AudioRecording.created_at.desc(), AudioRecording.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ))
        total_pages = (total_records + page_size - 1) // page_size
        return {
            "items": items,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total_records": total_records,
                "total_pages": total_pages,
                "has_next": page < total_pages,
                "has_previous": page > 1,
            },
        }

    @staticmethod
    def backup_recording(db: Session, user_id: str, recording_id: uuid.UUID, *, preserve_fallback: bool = False) -> dict:
        item = db.scalar(select(AudioRecording).where(
            AudioRecording.id == recording_id,
            AudioRecording.user_id == GoogleDriveService._user_id(user_id),
            AudioRecording.is_deleted.is_(False),
        ))
        if not item:
            raise HTTPException(status_code=404, detail="Recording not found.")
        if item.content_expired_at is not None:
            raise HTTPException(410, "Recording content has expired.")
        if item.backup_status == "backed_up" and item.drive_file_id:
            if item.file_data is not None:
                # Older backups retained audio bytes. Verify the actual remote bytes
                # before clearing the fallback, never trust the status alone.
                snapshot = item.file_data
                file_id = item.drive_file_id
                connection = GoogleDriveService.connection(db, user_id)
                if not connection:
                    raise CodedHTTPException(409, "Reconnect Google Drive to verify audio backup.", code=ErrorCode.DRIVE_NOT_CONNECTED)
                token = GoogleDriveService._access_token(db, connection)
                remote = GoogleDriveService._drive_request(
                    "GET", f"{DRIVE_API}/files/{file_id}", token, params={"alt": "media"}
                ).content
                if remote != snapshot:
                    raise HTTPException(502, "Existing audio backup does not match the database copy.")
                current = db.scalar(select(AudioRecording).where(
                    AudioRecording.id == recording_id,
                    AudioRecording.user_id == GoogleDriveService._user_id(user_id),
                    AudioRecording.is_deleted.is_(False),
                ).with_for_update().execution_options(populate_existing=True))
                if (current is None or current.content_expired_at is not None
                        or current.drive_file_id != file_id or current.file_data != snapshot):
                    db.rollback()
                    raise HTTPException(409, "Recording changed during verification.")
                if not preserve_fallback and settings.verified_content_cleanup_enabled:
                    current.file_data = None
                    current.fallback_created_at = None
                db.commit()
            from app.services.audio_transcript_storage import backup_transcript_best_effort
            status = None if preserve_fallback else backup_transcript_best_effort(db, user_id, recording_id)
            return {"backup_status": "backed_up", "transcript_backup_status": status,
                    "message": "Recording is already backed up."}
        if item.file_data is None:
            raise HTTPException(status_code=409, detail="The database copy of this recording is unavailable.")
        saved = GoogleDriveService.upload_recording(
            db=db, user_id=user_id, audio=item.file_data, filename=item.file_name,
            mime_type=item.mime_type, duration=item.duration_seconds,
            language=item.language, transcript=item.transcript,
            document_id=item.document_id, recording_id=item.id,
            preserve_fallback=preserve_fallback,
        )
        if not saved:
            raise CodedHTTPException(status_code=409, detail="Connect Google Drive to back up this recording.", code=ErrorCode.DRIVE_NOT_CONNECTED)
        return {"backup_status": "backed_up", "transcript_backup_status": saved.get("transcript_backup_status"), "message": "Recording backed up to Google Drive."}

    @staticmethod
    def download(db: Session, user_id: str, recording_id: uuid.UUID) -> tuple[bytes, str, str]:
        item = db.scalar(select(AudioRecording).where(
            AudioRecording.id == recording_id,
            AudioRecording.user_id == GoogleDriveService._user_id(user_id),
        ))
        if not item:
            raise HTTPException(status_code=404, detail="Recording not found.")
        if item.content_expired_at is not None:
            raise HTTPException(410, "Recording content has expired.")
        if item.file_data is not None:
            return item.file_data, item.file_name, item.mime_type
        connection = GoogleDriveService.connection(db, user_id)
        if not connection or not item.drive_file_id:
            raise HTTPException(status_code=409, detail="Recording is not backed up and its database copy is unavailable.")
        token = GoogleDriveService._access_token(db, connection)
        response = GoogleDriveService._drive_request(
            "GET", f"{DRIVE_API}/files/{item.drive_file_id}", token, params={"alt": "media"}
        )
        return response.content, item.file_name, item.mime_type

    @staticmethod
    def delete_drive_file(db: Session, owner_user_id: str, drive_file_id: str) -> None:
        """Permanently remove a DocsBee-owned backup from the document owner's Drive."""
        if not drive_file_id:
            return
        connection = GoogleDriveService.connection(db, owner_user_id)
        if not connection:
            raise HTTPException(
                status_code=409,
                detail="Reconnect the document owner's Google Drive to remove its backup.",
            )
        token = GoogleDriveService._access_token(db, connection)
        try:
            response = httpx.delete(
                f"{DRIVE_API}/files/{drive_file_id}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            )
            # A missing file is already in the desired deleted state.
            if response.status_code == 404:
                return
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail="A Google Drive backup could not be deleted.") from exc


    @staticmethod
    def _can_manage_recording(db: Session, item: AudioRecording, user) -> bool:
        if item.user_id == GoogleDriveService._user_id(user.id):
            return True
        if item.document_id:
            from app.models.document import Document
            from app.services.document_service import DocumentService
            document = db.query(Document).filter(
                Document.id == item.document_id,
                Document.account_id == DocumentService._require_account(user),
            ).first()
            return bool(document and DocumentService._is_admin(user))
        return False

    @staticmethod
    def trash_recording(db: Session, recording_id: uuid.UUID, user) -> dict:
        item = db.scalar(select(AudioRecording).where(
            AudioRecording.id == recording_id
        ).with_for_update().execution_options(populate_existing=True))
        if not item or not GoogleDriveService._can_manage_recording(db, item, user):
            raise HTTPException(status_code=404, detail="Audio recording not found.")
        if item.is_deleted:
            raise HTTPException(status_code=409, detail="Audio recording is already in Trash.")
        item.is_deleted = True
        item.deleted_at = datetime.now(timezone.utc)
        item.deleted_by = GoogleDriveService._user_id(user.id)
        db.commit()
        return {"message": "Audio recording moved to Trash.", "id": item.id}

    @staticmethod
    def list_audio_trash(db: Session, user, page: int = 1, page_size: int = 10) -> dict:
        from app.models.document import Document
        from app.services.document_service import DocumentService
        account_id = DocumentService._require_account(user)
        query = db.query(AudioRecording).filter(AudioRecording.is_deleted.is_(True))
        if DocumentService._is_admin(user):
            query = query.outerjoin(Document, AudioRecording.document_id == Document.id).filter(
                (Document.account_id == account_id) | (AudioRecording.user_id == GoogleDriveService._user_id(user.id))
            )
        else:
            query = query.filter(AudioRecording.user_id == GoogleDriveService._user_id(user.id))
        total = query.count()
        items = query.order_by(AudioRecording.deleted_at.desc(), AudioRecording.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
        pages = (total + page_size - 1) // page_size
        return {"items": [{
            "id": item.id, "file_name": item.file_name, "file_size": item.file_size,
            "mime_type": item.mime_type, "document_id": item.document_id,
            "deleted_at": item.deleted_at,
            "drive_cleanup_pending": bool(item.drive_file_id or item.transcript_drive_file_id),
            "expires_at": item.deleted_at + timedelta(days=30) if item.deleted_at else None,
            "days_remaining": max(0, (30 - (datetime.now(timezone.utc) - (item.deleted_at.replace(tzinfo=timezone.utc) if item.deleted_at.tzinfo is None else item.deleted_at)).days)) if item.deleted_at else 30,
        } for item in items], "pagination": {
            "page": page, "page_size": page_size, "total_records": total,
            "total_pages": pages, "has_next": page < pages, "has_previous": page > 1,
        }}

    @staticmethod
    def restore_recording(db: Session, recording_id: uuid.UUID, user) -> dict:
        item = db.scalar(select(AudioRecording).where(
            AudioRecording.id == recording_id
        ).with_for_update().execution_options(populate_existing=True))
        if not item or not item.is_deleted or not GoogleDriveService._can_manage_recording(db, item, user):
            raise HTTPException(status_code=404, detail="Deleted audio recording not found.")
        deleted_at = item.deleted_at.replace(tzinfo=timezone.utc) if item.deleted_at and item.deleted_at.tzinfo is None else item.deleted_at
        if deleted_at and deleted_at + timedelta(days=30) <= datetime.now(timezone.utc):
            raise HTTPException(status_code=410, detail="The 30-day restore period has expired.")
        item.is_deleted = False
        item.deleted_at = None
        item.deleted_by = None
        db.commit()
        return {"message": "Audio recording restored.", "id": item.id}

    @staticmethod
    def permanently_delete_recording(db: Session, recording_id: uuid.UUID, user) -> dict:
        item = db.scalar(select(AudioRecording).where(
            AudioRecording.id == recording_id
        ).with_for_update().execution_options(populate_existing=True))
        if not item or not item.is_deleted or not GoogleDriveService._can_manage_recording(db, item, user):
            raise HTTPException(status_code=404, detail="Deleted audio recording not found.")
        for file_id in set(filter(None, (item.drive_file_id, item.transcript_drive_file_id))):
            GoogleDriveService.delete_drive_file(db, str(item.user_id), file_id)
        db.delete(item)
        db.commit()
        return {"message": "Audio recording permanently deleted."}

    @staticmethod
    def delete(db: Session, user_id: str, recording_id: uuid.UUID) -> None:
        item = db.scalar(select(AudioRecording).where(
            AudioRecording.id == recording_id,
            AudioRecording.user_id == GoogleDriveService._user_id(user_id),
            AudioRecording.is_deleted.is_(False),
        ))
        if not item:
            raise HTTPException(status_code=404, detail="Recording not found.")
        for file_id in set(filter(None, (item.drive_file_id, item.transcript_drive_file_id))):
            GoogleDriveService.delete_drive_file(db, user_id, file_id)
        db.delete(item)
        db.commit()
