"""Validate and delete one private, application-owned Drive backup."""
from hashlib import sha256
import re

import httpx
from fastapi import HTTPException
from sqlalchemy import or_, select

from app.models.client_file import ClientFile
from app.models.document import Document
from app.models.document_format_version import DocumentFormatVersion
from app.models.google_drive import AudioRecording, GoogleDriveConnection
from app.models.legal_template import LegalTemplateVersion
from app.services.google_drive_service import DRIVE_API, GoogleDriveService

REQUEST_TIMEOUT = 15


class DriveCleanupError(Exception):
    def __init__(self, code, *, retryable=False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


def shared_file_reference(db, version):
    file_id = version.canonical_drive_file_id
    if not file_id:
        return False
    queries = (
        select(LegalTemplateVersion.id).where(
            LegalTemplateVersion.id != version.id,
            LegalTemplateVersion.canonical_drive_file_id == file_id),
        select(Document.id).where(or_(Document.canonical_drive_file_id == file_id,
                                      Document.drive_file_id == file_id)),
        select(DocumentFormatVersion.id).where(or_(
            DocumentFormatVersion.canonical_drive_file_id == file_id,
            DocumentFormatVersion.drive_file_id == file_id)),
        select(AudioRecording.id).where(or_(AudioRecording.drive_file_id == file_id,
                                            AudioRecording.transcript_drive_file_id == file_id)),
        select(ClientFile.id).where(ClientFile.drive_file_id == file_id),
    )
    return any(db.scalar(query.limit(1)) is not None for query in queries)


def storage_blocker(db, version):
    if (not re.fullmatch(r"[A-Za-z0-9_-]+", version.canonical_drive_file_id or "")
            or not version.storage_owner_user_id
            or not re.fullmatch(r"[a-f0-9]{64}", version.canonical_content_sha256 or "")):
        return "incomplete_storage_metadata"
    if shared_file_reference(db, version):
        return "shared_file_reference"
    return None


def provider_error(exc, *, started=False):
    cause = exc.__cause__
    response = getattr(cause, "response", None)
    status = response.status_code if response is not None else exc.status_code
    if isinstance(cause, httpx.TimeoutException):
        return DriveCleanupError("drive_timeout", retryable=True)
    if status == 429:
        return DriveCleanupError("drive_rate_limited", retryable=True)
    if status == 403 and response is not None:
        try:
            reasons = {item.get("reason") for item in response.json().get("error", {}).get("errors", [])}
        except (ValueError, AttributeError, TypeError):
            reasons = set()
        if reasons & {"rateLimitExceeded", "userRateLimitExceeded", "dailyLimitExceeded"}:
            return DriveCleanupError("drive_rate_limited", retryable=True)
    if status == 404:
        return DriveCleanupError("drive_deletion_unconfirmed" if started else "drive_file_unavailable")
    if status in (400, 401, 403) or (response is None and status == 503):
        return DriveCleanupError("drive_access_denied", retryable=True)
    return DriveCleanupError("drive_unavailable", retryable=True)


def preflight(db, version, job):
    """Return the verified token and Google account for this deletion attempt."""
    # A fresh connection row also serializes disconnect or OAuth replacement during DELETE.
    connection = db.scalar(select(GoogleDriveConnection).where(
        GoogleDriveConnection.user_id == job.owner_user_id
    ).with_for_update(read=True).execution_options(populate_existing=True))
    if connection is None:
        raise DriveCleanupError("drive_disconnected", retryable=True)
    email = connection.google_email.casefold()
    if job.drive_account_email and job.drive_account_email != email:
        raise DriveCleanupError("drive_account_mismatch")
    url = f"{DRIVE_API}/files/{job.file_id}"
    try:
        token = GoogleDriveService._access_token(db, connection)
        metadata = GoogleDriveService._drive_request(
            "GET", url, token, timeout=REQUEST_TIMEOUT, params={"fields":
                "id,mimeType,driveId,ownedByMe,owners(emailAddress),shared,trashed,"
                "capabilities(canDelete),appProperties,sha256Checksum"}
        ).json()
        if not isinstance(metadata, dict):
            raise DriveCleanupError("drive_unavailable", retryable=True)
        if metadata.get("shared") is True or metadata.get("driveId"):
            raise DriveCleanupError("drive_file_shared")
        properties = metadata.get("appProperties") or {}
        owner_emails = {owner.get("emailAddress", "").casefold() for owner in metadata.get("owners", [])}
        if (metadata.get("id") != job.file_id
                or metadata.get("mimeType") != "application/json"
                or metadata.get("ownedByMe") is not True or email not in owner_emails
                or metadata.get("shared") is not False
                or type(metadata.get("trashed")) is not bool
                or (metadata.get("capabilities") or {}).get("canDelete") is not True
                or properties.get("resource_id") != str(version.id)
                or properties.get("sha256") != job.sha256):
            raise DriveCleanupError("drive_identity_or_ownership_mismatch")
        digest = metadata.get("sha256Checksum")
        if digest is None:
            media = GoogleDriveService._drive_request(
                "GET", url, token, timeout=REQUEST_TIMEOUT, params={"alt": "media"})
            digest = sha256(media.content).hexdigest()
        if digest != job.sha256:
            raise DriveCleanupError("drive_checksum_mismatch")
        return token, email
    except HTTPException as exc:
        raise provider_error(exc, started=job.started_at is not None) from None
    except (ValueError, AttributeError, TypeError):
        raise DriveCleanupError("drive_unavailable", retryable=True) from None


def delete_verified_file(job, token):
    """An acknowledged DELETE is the receipt. A 404 can also mean loss of access."""
    try:
        response = GoogleDriveService._drive_request(
            "DELETE", f"{DRIVE_API}/files/{job.file_id}", token, timeout=REQUEST_TIMEOUT)
    except HTTPException as exc:
        raise provider_error(exc, started=True) from None
    if response.status_code != 204 and not (
        response.status_code == 200 and response.content.strip() in (b"", b"{}")
    ):
        raise DriveCleanupError("drive_deletion_unconfirmed")
