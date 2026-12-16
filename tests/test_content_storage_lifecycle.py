"""Regression coverage for storage migration and destructive-operation safeguards."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from app.models.document import Document
from app.models.document_format_version import DocumentFormatVersion
from app.models.legal_template import LegalTemplate, LegalTemplateVersion
from app.core.performance import PerformanceMiddleware
from app.core import performance
from app.services.drive_content_storage import DriveContentStorage
from app.services import legacy_snapshot_recovery as recovery
from app.services import content_backup_worker as worker
from app.services import content_retention_worker as retention
from app.services import audio_transcript_storage as transcripts
from app.services import content_storage_migration as migration
from app.services.template_content_storage import TemplateContentStorage


def test_verified_drive_content_is_reused_within_one_request(monkeypatch):
    db, owner, file_id = MagicMock(), uuid4(), "canonical-content"
    payload = {"schema_version": 1, "content": "<p>Original</p>"}
    encoded = DriveContentStorage._encode(payload)
    digest = DriveContentStorage._checksum(encoded)
    connection = object()
    monkeypatch.setattr(worker.GoogleDriveService, "connection", MagicMock(return_value=connection))
    monkeypatch.setattr(worker.GoogleDriveService, "_access_token", MagicMock(return_value="test-token"))
    response = SimpleNamespace(content=encoded)
    request = MagicMock(return_value=response)
    monkeypatch.setattr(worker.GoogleDriveService, "_drive_request", request)
    cache_token = performance._request_cache.set({"entries": {}, "size": 0})
    try:
        assert DriveContentStorage.download(db, owner, file_id, digest) == payload
        assert DriveContentStorage.download(db, owner, file_id, digest) == payload
        assert request.call_count == 1
    finally:
        performance._request_cache.reset(cache_token)


def test_verified_drive_content_cache_isolated_by_owner(monkeypatch):
    db, owner, file_id = MagicMock(), uuid4(), "canonical-content"
    payload = {"schema_version": 1, "content": "<p>Original</p>"}
    encoded = DriveContentStorage._encode(payload)
    digest = DriveContentStorage._checksum(encoded)
    monkeypatch.setattr(worker.GoogleDriveService, "connection", MagicMock(return_value=object()))
    monkeypatch.setattr(worker.GoogleDriveService, "_access_token", MagicMock(return_value="test-token"))
    request = MagicMock(return_value=SimpleNamespace(content=encoded))
    monkeypatch.setattr(worker.GoogleDriveService, "_drive_request", request)
    cache_token = performance._request_cache.set({"entries": {}, "size": 0})
    try:
        DriveContentStorage.download(db, owner, file_id, digest)
        DriveContentStorage.download(db, uuid4(), file_id, digest)
        assert request.call_count == 2
    finally:
        performance._request_cache.reset(cache_token)


@pytest.fixture
def legacy(monkeypatch):
    row = SimpleNamespace(
        id=uuid4(), owner_user_id=uuid4(), is_deleted=False, content_expired_at=None,
        fallback_created_at=None, content="", template_values_snapshot='{"client.name":"Test"}',
        canonical_drive_file_id="old", canonical_content_sha256="old-hash",
    )
    db = MagicMock()
    db.get.return_value = row
    db.scalar.return_value = row
    old = {"schema_version": 1, "content": "<p>Original</p>"}
    complete = {**old, "template_values_snapshot": row.template_values_snapshot}
    download = MagicMock(side_effect=[old, complete])
    upload = MagicMock(return_value={"file_id": "new", "sha256": "new-hash"})
    monkeypatch.setattr(recovery.DriveContentStorage, "download", download)
    monkeypatch.setattr(recovery.DriveContentStorage, "upload", upload)
    return db, row, download, upload, complete


def test_legacy_recovery_preserves_snapshot_and_restores_content(legacy):
    db, row, download, upload, complete = legacy
    assert recovery.recover_legacy_snapshot(db, row.id, row.owner_user_id)
    upload.assert_called_once_with(db, row.owner_user_id, row.id, complete)
    assert row.content == complete["content"]
    assert row.template_values_snapshot == complete["template_values_snapshot"]
    assert row.canonical_drive_file_id == "new"
    assert row.fallback_created_at is not None
    db.commit.assert_called_once()


def test_legacy_recovery_conflicting_snapshot(legacy):
    db, row, download, upload, complete = legacy
    download.side_effect = [{**complete, "template_values_snapshot": "conflict"}]
    with pytest.raises(HTTPException) as exc:
        recovery.recover_legacy_snapshot(db, row.id, row.owner_user_id)
    assert exc.value.status_code == 409
    upload.assert_not_called()
    assert row.canonical_drive_file_id == "old"
    db.commit.assert_not_called()


def test_legacy_recovery_readback_mismatch(legacy):
    db, row, download, upload, complete = legacy
    download.side_effect = [{"schema_version": 1, "content": complete["content"]}, {}]
    assert not recovery.recover_legacy_snapshot(db, row.id, row.owner_user_id)
    assert row.content == ""
    assert row.template_values_snapshot == complete["template_values_snapshot"]
    assert row.canonical_drive_file_id == "old"
    db.commit.assert_not_called()


def test_legacy_recovery_concurrent_edit(legacy):
    db, row, download, upload, complete = legacy
    def readback(*args):
        if args[2] == "old":
            return {"schema_version": 1, "content": complete["content"]}
        row.template_values_snapshot = "concurrent"
        return complete
    download.side_effect = readback
    assert not recovery.recover_legacy_snapshot(db, row.id, row.owner_user_id)
    assert row.template_values_snapshot == "concurrent"
    assert row.canonical_drive_file_id == "old"
    db.commit.assert_not_called()


def test_legacy_recovery_wrong_owner(legacy):
    db, row, download, upload, _ = legacy
    assert not recovery.recover_legacy_snapshot(db, row.id, uuid4())
    download.assert_not_called()
    upload.assert_not_called()


def test_stage_rejects_wrong_document_owner(monkeypatch):
    db = MagicMock()
    db.get.return_value = SimpleNamespace(owner_user_id=uuid4(), is_deleted=False,
                                          content_expired_at=None)
    upload = MagicMock()
    monkeypatch.setattr(worker.DriveContentStorage, "upload", upload)
    assert not worker.stage(db, Document, uuid4(), uuid4(), ("content",))
    upload.assert_not_called()


def test_stage_rejects_deleted_parent(monkeypatch):
    db = MagicMock()
    owner = uuid4()
    db.get.side_effect = [
        SimpleNamespace(document_id=uuid4(), is_deleted=False, content_expired_at=None),
        SimpleNamespace(is_deleted=True, owner_user_id=owner),
    ]
    upload = MagicMock()
    monkeypatch.setattr(worker.DriveContentStorage, "upload", upload)
    assert not worker.stage(db, DocumentFormatVersion, uuid4(), owner, ("content_html",))
    upload.assert_not_called()


def test_stage_preserves_fallback_on_readback_mismatch(monkeypatch):
    owner = uuid4()
    row = SimpleNamespace(owner_user_id=owner, is_deleted=False, content_expired_at=None,
        fallback_created_at=datetime.now(timezone.utc), canonical_content_sha256=None,
        canonical_drive_file_id=None, content="original", template_values_snapshot=None)
    db = MagicMock()
    db.get.return_value = row
    monkeypatch.setattr(worker.DriveContentStorage, "upload",
                        MagicMock(return_value={"file_id": "new", "sha256": "hash"}))
    monkeypatch.setattr(worker.DriveContentStorage, "download", MagicMock(return_value={}))
    assert not worker.stage(db, Document, uuid4(), owner,
                            ("content", "template_values_snapshot"), verify_readback=True)
    assert row.content == "original"
    assert row.canonical_drive_file_id is None
    db.rollback.assert_called_once()


def test_stage_reuses_matching_verified_template_drive_reference(monkeypatch):
    import hashlib
    import json

    owner, template_id, version_id = uuid4(), uuid4(), uuid4()
    fields = {"content_html": "<p>Same</p>", "original_content_html": "<p>Same</p>",
              "formatted_content_html": None}
    raw = json.dumps({"schema_version": 1, **fields}, ensure_ascii=False,
                     allow_nan=False, separators=(",", ":")).encode("utf-8")
    row = SimpleNamespace(template_id=template_id, storage_owner_user_id=owner,
        is_deleted=False, content_expired_at=None, fallback_created_at=datetime.now(timezone.utc),
        canonical_drive_file_id="verified-source-file",
        canonical_content_sha256=hashlib.sha256(raw).hexdigest(), **fields)
    parent = SimpleNamespace(template_scope="custom", created_by=owner)
    db = MagicMock()
    db.get.return_value = row
    db.scalar.side_effect = [parent, row]
    upload = MagicMock()
    monkeypatch.setattr(worker.DriveContentStorage, "upload", upload)

    assert worker.stage(db, LegalTemplateVersion, version_id, owner,
                        ("content_html", "original_content_html", "formatted_content_html"))
    upload.assert_not_called()
    db.commit.assert_not_called()
    db.rollback.assert_called_once()


def test_retention_requires_explicit_switches(monkeypatch):
    monkeypatch.setattr(retention.settings, "content_retention_days", 15)
    monkeypatch.setattr(retention.settings, "cron_enabled", False)
    db = MagicMock()
    with pytest.raises(RuntimeError):
        retention.expire_unbacked_content(db, dry_run=False)
    db.scalars.assert_not_called()
    db.commit.assert_not_called()


def test_retention_dry_run_does_not_mutate_payload(monkeypatch):
    monkeypatch.setattr(retention.settings, "content_retention_days", 15)
    db = MagicMock()
    row = SimpleNamespace(content="keep", template_values_snapshot="keep",
                          content_expired_at=None)
    db.scalars.return_value.all.side_effect = [[row], [], [], [], []]
    result = retention.expire_unbacked_content(db, dry_run=True)
    assert result["candidates"]["documents"] == 1
    assert row.content == row.template_values_snapshot == "keep"
    assert row.content_expired_at is None
    db.commit.assert_not_called()
    db.delete.assert_not_called()


def test_retention_protects_versions_of_trashed_documents(monkeypatch):
    monkeypatch.setattr(retention.settings, "content_retention_days", 15)
    db = MagicMock()
    db.scalars.return_value.all.return_value = []
    retention.expire_unbacked_content(db)
    statement = db.scalars.call_args_list[1].args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "documents.is_deleted IS false" in sql
    assert "document_format_versions.backup_status !=" in sql


def test_transcript_can_be_read_when_audio_expired(monkeypatch):
    row = SimpleNamespace(user_id=uuid4(), content_expired_at=datetime.now(timezone.utc),
                          transcript_expired_at=None, transcript=None,
                          transcript_drive_file_id="text", transcript_sha256="hash")
    monkeypatch.setattr(transcripts.DriveContentStorage, "download",
                        MagicMock(return_value={"schema_version": 1, "transcript": "नमस्कार"}))
    assert transcripts.read_transcript(MagicMock(), row) == "नमस्कार"


def test_transcript_cleanup_disabled(monkeypatch):
    row = SimpleNamespace(transcript_expired_at=None, transcript="keep")
    db = MagicMock()
    db.scalar.return_value = row
    monkeypatch.setattr(transcripts.settings, "verified_content_cleanup_enabled", False)
    with pytest.raises(RuntimeError):
        transcripts.backup_transcript(db, uuid4(), uuid4(), clear=True)
    assert row.transcript == "keep"
    db.commit.assert_not_called()


def test_template_payload_requires_html_string():
    with pytest.raises(HTTPException) as exc:
        TemplateContentStorage.validate({"schema_version": 1, "content_html": []})
    assert exc.value.status_code == 502


def test_template_content_resolution_is_reused_within_request(monkeypatch):
    owner_id, template_id, version_id = uuid4(), uuid4(), uuid4()
    payload = {"schema_version": 1, "content_html": "<p>Verified</p>", "original_content_html": None,
               "formatted_content_html": None}
    download = MagicMock(return_value=payload)
    monkeypatch.setattr(DriveContentStorage, "download", download)
    db = MagicMock()
    template = SimpleNamespace(id=template_id, account_id=uuid4(), created_by=owner_id,
                               template_scope="custom")
    version = SimpleNamespace(id=version_id, template_id=template_id,
        storage_owner_user_id=owner_id, fallback_created_at=None,
        content_expired_at=None, canonical_drive_file_id="drive-file",
        repository_content_path=None, canonical_content_sha256="digest",
        content_html="", original_content_html=None, formatted_content_html=None)
    app = FastAPI()
    app.add_middleware(PerformanceMiddleware)

    @app.get("/resolve-twice")
    def resolve_twice():
        first = TemplateContentStorage.resolve(db, template, version)
        second = TemplateContentStorage.resolve(db, template, version)
        return {"first": first, "second": second}

    with TestClient(app) as client:
        response = client.get("/resolve-twice")
        second_request = client.get("/resolve-twice")

    assert response.status_code == 200
    assert second_request.status_code == 200
    assert response.json()["first"] == response.json()["second"]
    assert download.call_count == 2
    download.assert_called_with(db, owner_id, "drive-file", "digest")


def test_migration_refuses_enabled_cleanup(monkeypatch):
    monkeypatch.setattr(migration.settings, "verified_content_cleanup_enabled", True)
    db = MagicMock()
    with pytest.raises(RuntimeError):
        migration.migrate(db, apply=True)
    db.scalars.assert_not_called()
    db.commit.assert_not_called()


def test_migration_lists_legacy_snapshot_candidates():
    query = migration.candidates()["legacy_case_snapshots"]
    sql = str(query.compile(dialect=postgresql.dialect()))
    assert "documents.template_values_snapshot IS NOT NULL" in sql
    assert "documents.fallback_created_at IS NULL" in sql
