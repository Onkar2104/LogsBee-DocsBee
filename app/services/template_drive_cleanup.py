"""Read-only preflight for template Drive cleanup; never deletes remote files."""
from sqlalchemy import select, or_

from app.models.document import Document
from app.models.document_format_version import DocumentFormatVersion
from app.models.google_drive import AudioRecording
from app.models.legal_template import LegalTemplateVersion
from app.services.google_drive_service import GoogleDriveService, DRIVE_API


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
    )
    return any(db.scalar(query.limit(1)) is not None for query in queries)


def preflight(db, version):
    """Return a reason or None. Success is not authorization to delete."""
    file_id = version.canonical_drive_file_id
    if not file_id or not version.storage_owner_user_id or not version.canonical_content_sha256:
        return "incomplete_storage_metadata"
    if shared_file_reference(db, version):
        return "shared_file_reference"
    connection = GoogleDriveService.connection(db, str(version.storage_owner_user_id))
    if connection is None:
        return "drive_disconnected"
    token = GoogleDriveService._access_token(db, connection)
    metadata = GoogleDriveService._drive_request(
        "GET", f"{DRIVE_API}/files/{file_id}", token,
        params={"fields": "id,ownedByMe,trashed,capabilities(canDelete),appProperties"}
    ).json()
    properties = metadata.get("appProperties") or {}
    if (metadata.get("id") != file_id or metadata.get("ownedByMe") is not True
            or metadata.get("trashed") is not False
            or (metadata.get("capabilities") or {}).get("canDelete") is not True
            or properties.get("resource_id") != str(version.id)
            or properties.get("sha256") != version.canonical_content_sha256):
        return "drive_identity_or_ownership_mismatch"
    return None
