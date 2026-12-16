"""Lossless content transport; callers retain fallback until metadata is committed."""
import hashlib
import json
import secrets

from fastapi import HTTPException

from app.core.performance import measure, measure_operation, request_cache_get, request_cache_has, request_cache_set
from app.services.google_drive_service import GoogleDriveService, DRIVE_API, UPLOAD_API


class DriveContentStorage:
    @staticmethod
    @measure("content_encoding")
    def _encode(payload):
        return json.dumps(payload, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode("utf-8")

    @staticmethod
    @measure("content_checksum")
    def _checksum(data):
        return hashlib.sha256(data).hexdigest()

    @staticmethod
    @measure("content_decoding")
    def _decode(data):
        return json.loads(data.decode("utf-8"))

    @staticmethod
    @measure("drive_upload")
    def upload(db, owner_id, resource_id, payload, *, folder_id=None):
        connection = GoogleDriveService.connection(db, str(owner_id))
        if connection is None:
            raise HTTPException(409, "Connect Google Drive before backing up content.")
        token = GoogleDriveService._access_token(db, connection)
        folder_id = folder_id or GoogleDriveService._documents_folder(db, connection, token)
        data = DriveContentStorage._encode(payload)
        digest = DriveContentStorage._checksum(data)
        def escape_query(value):
            return str(value).replace("\\", "\\\\").replace("'", "\\'")
        query = (
            f"'{escape_query(folder_id)}' in parents and trashed = false "
            f"and appProperties has {{ key='resource_id' and value='{escape_query(resource_id)}' }} "
            f"and appProperties has {{ key='sha256' and value='{digest}' }}"
        )
        page_token = None
        while True:
            params = {"q": query, "fields": "nextPageToken,files(id,size,md5Checksum)", "pageSize": 100}
            if page_token:
                params["pageToken"] = page_token
            with measure_operation("drive_file_search"):
                page = GoogleDriveService._drive_request("GET", f"{DRIVE_API}/files", token, params=params).json()
            for candidate in page.get("files", []):
                if (candidate.get("id") and str(candidate.get("size")) == str(len(data))
                        and candidate.get("md5Checksum") == hashlib.md5(data).hexdigest()):
                    return {"file_id": candidate["id"], "sha256": digest, "size": len(data)}
            page_token = page.get("nextPageToken")
            if not page_token:
                break
        boundary = "voicedocs_" + secrets.token_hex(16)
        marker = boundary.encode("ascii")
        metadata = json.dumps({
            "name": f"{resource_id}.json",
            "parents": [folder_id],
            "mimeType": "application/json",
            "appProperties": {"resource_id": str(resource_id), "sha256": digest},
        }).encode("utf-8")
        body = (
            b"--" + marker + b"\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            + metadata + b"\r\n--" + marker
            + b"\r\nContent-Type: application/json\r\n\r\n"
            + data + b"\r\n--" + marker + b"--\r\n"
        )
        remote = GoogleDriveService._drive_request(
            "POST", f"{UPLOAD_API}/files", token,
            params={"uploadType": "multipart", "fields": "id,size,md5Checksum"},
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
            content=body,
        ).json()
        if (not remote.get("id") or str(remote.get("size")) != str(len(data))
                or remote.get("md5Checksum") != hashlib.md5(data).hexdigest()):
            raise HTTPException(502, "Google Drive content upload could not be verified.")
        return {"file_id": remote["id"], "sha256": DriveContentStorage._checksum(data), "size": len(data)}

    @staticmethod
    def download(db, owner_id, file_id, expected_sha256):
        cache_key = ("drive-content", id(db), str(owner_id), str(file_id), expected_sha256)
        if request_cache_has(cache_key):
            return DriveContentStorage._decode(request_cache_get(cache_key))
        return DriveContentStorage._download_uncached(db, owner_id, file_id, expected_sha256, cache_key)

    @staticmethod
    @measure("drive_download")
    def _download_uncached(db, owner_id, file_id, expected_sha256, cache_key):
        connection = GoogleDriveService.connection(db, str(owner_id))
        if connection is None:
            raise HTTPException(409, "Reconnect the content owner's Google Drive.")
        token = GoogleDriveService._access_token(db, connection)
        data = GoogleDriveService._drive_request(
            "GET", f"{DRIVE_API}/files/{file_id}", token, params={"alt": "media"}
        ).content
        if DriveContentStorage._checksum(data) != expected_sha256:
            raise HTTPException(502, "Google Drive content integrity check failed.")
        try:
            payload = DriveContentStorage._decode(data)
            request_cache_set(cache_key, data)
            return payload
        except (UnicodeError, ValueError) as exc:
            raise HTTPException(502, "Google Drive content is invalid.") from exc
