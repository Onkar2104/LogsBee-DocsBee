"""Opt-in PostgreSQL integration tests; never use the application database URL.

Requires VOICEDOCS_TEST_DATABASE_URL pointing at a dedicated local *_test DB.
All Drive operations are replaced with deterministic fake responses.
"""
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

import app.models
from app.db.base import Base
from app.models.client_file import ClientFile
from app.models.document import Document, DocumentShare
from app.models.document_format_version import DocumentFormatVersion
from app.models.google_drive import AudioRecording, ContentRetentionNotice, GoogleDriveConnection
from app.models.legal_template import CaseTemplateDetail, LegalTemplate, LegalTemplateVersion, TemplateDriveCleanupJob
from app.services import content_backup_worker as backup
from app.services import verified_content_cleanup as cleanup
from app.services import content_retention_worker as retention
from app.services import content_retention_notices as notices

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
FIELDS = ("content", "template_values_snapshot")


@pytest.fixture
def pg():
    value = os.getenv("VOICEDOCS_TEST_DATABASE_URL")
    if not value:
        pytest.skip("Set VOICEDOCS_TEST_DATABASE_URL for isolated PostgreSQL tests")
    url = make_url(value)
    if (url.drivername != "postgresql+psycopg" or url.host not in ("localhost", "127.0.0.1", "::1")
            or not url.database or not url.database.endswith("_test") or url.query):
        pytest.fail("Integration tests require an explicit local postgresql+psycopg *_test database URL without query options")
    schema = "vd_test_" + uuid4().hex
    engine = create_engine(url, connect_args={"options": f"-c search_path={schema} -c statement_timeout=10000 -c lock_timeout=3000"})
    created = False
    try:
        with engine.begin() as conn:
            assert conn.scalar(text("SELECT current_database()")) == url.database
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        created = True
        with engine.begin() as conn:
            assert conn.scalar(text("SELECT current_schema()")) == schema
            # Client search indexes use pg_trgm. Install it inside the disposable
            # schema when absent, or expose its existing namespace only for DDL.
            extension_schema = conn.scalar(text(
                "SELECT n.nspname FROM pg_extension e JOIN pg_namespace n "
                "ON n.oid = e.extnamespace WHERE e.extname = 'pg_trgm'"
            ))
            if extension_schema is None:
                conn.execute(text(f'CREATE EXTENSION pg_trgm WITH SCHEMA "{schema}"'))
            elif extension_schema != schema:
                conn.execute(text(
                    "SELECT set_config('search_path', format('%I, %I', "
                    "CAST(:schema AS text), CAST(:extension_schema AS text)), true)"
                ), {"schema": schema, "extension_schema": extension_schema})
            tables = {m.__table__ for m in (Document, DocumentShare, DocumentFormatVersion, AudioRecording,
                      ContentRetentionNotice, GoogleDriveConnection, ClientFile, CaseTemplateDetail,
                      LegalTemplate, LegalTemplateVersion, TemplateDriveCleanupJob)}
            pending = list(tables)
            while pending:
                for fk in pending.pop().foreign_keys:
                    target = fk.column.table
                    if target not in tables:
                        tables.add(target)
                        pending.append(target)
            Base.metadata.create_all(conn, tables=list(tables), checkfirst=False)
        yield engine
    finally:
        try:
            if created:
                with engine.begin() as conn:
                    conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        finally:
            engine.dispose()


def seed(pg, *, age=1, backed=False):
    owner, rid = uuid4(), uuid4()
    with Session(pg) as db:
        db.add(Document(id=rid, owner_user_id=owner, account_id=uuid4(),
                        title="Isolated test", content="original",
                        fallback_created_at=NOW-timedelta(days=age),
                        backup_status="backed_up" if backed else "not_backed_up",
                        canonical_drive_file_id="fake-file" if backed else None,
                        canonical_content_sha256="a"*64 if backed else None))
        db.commit()
    return rid, owner


def test_case_template_preparation_lock_rejects_concurrent_session(pg):
    """A second worker cannot prepare/confirm the same template version concurrently."""
    from fastapi import HTTPException
    from app.services.case_template_analysis import CaseTemplateAnalysis

    version_id = uuid4()
    with Session(pg) as first, Session(pg) as second:
        with CaseTemplateAnalysis._analysis_lock(first, version_id):
            with pytest.raises(HTTPException) as exc:
                with CaseTemplateAnalysis._analysis_lock(second, version_id):
                    pass
            assert exc.value.status_code == 409
def test_edit_committed_by_second_session_rejects_stale_backup(pg, monkeypatch):
    rid, owner = seed(pg)
    payload = {"schema_version": 1, "content": "original", "template_values_snapshot": None}
    def upload(*args, **kwargs):
        with Session(pg) as writer:
            writer.get(Document, rid).content = "latest edit"
            writer.commit()
        return {"file_id": "fake-file", "sha256": "a"*64}
    monkeypatch.setattr(backup.DriveContentStorage, "upload", upload)
    monkeypatch.setattr(backup.DriveContentStorage, "download", lambda *a: payload)
    with Session(pg, expire_on_commit=False) as db:
        assert not backup.stage(db, Document, rid, owner, FIELDS, verify_readback=True)
    with Session(pg) as db:
        row = db.get(Document, rid)
        assert row.content == "latest edit"
        assert row.canonical_drive_file_id is None


def test_edit_during_readback_prevents_cleanup(pg, monkeypatch):
    rid, owner = seed(pg, backed=True)
    monkeypatch.setattr(cleanup.settings, "verified_content_cleanup_enabled", True)
    def download(*args):
        with Session(pg) as writer:
            writer.get(Document, rid).content = "latest edit"
            writer.commit()
        return {"schema_version": 1, "content": "original", "template_values_snapshot": None}
    monkeypatch.setattr(cleanup.DriveContentStorage, "download", download)
    with Session(pg) as db:
        assert not cleanup.clear_verified(db, Document, rid, owner, dry_run=False)
    with Session(pg) as db:
        assert db.get(Document, rid).content == "latest edit"


def test_expiration_skips_locked_rows_and_protects_backed_up(pg, monkeypatch):
    locked_id, _ = seed(pg, age=15)
    eligible_id, _ = seed(pg, age=15)
    protected_id, _ = seed(pg, age=16, backed=True)
    young_id, _ = seed(pg, age=14)
    monkeypatch.setattr(retention.settings, "content_retention_days", 15)
    for flag in ("cron_enabled", "cron_content_expiration_enabled", "content_expiration_apply_enabled"):
        monkeypatch.setattr(retention.settings, flag, True)
    with Session(pg) as locker, Session(pg) as worker:
        locker.scalar(select(Document).where(Document.id == locked_id).with_for_update())
        result = retention.expire_unbacked_content(worker, now=NOW, dry_run=False)
        assert result["expired"]["documents"] == 1
        locker.rollback()
    with Session(pg) as db:
        assert db.get(Document, eligible_id).content_expired_at == NOW
        for rid in (locked_id, protected_id, young_id):
            assert db.get(Document, rid).content == "original"
            assert db.get(Document, rid).content_expired_at is None


def test_warning_generation_is_idempotent_in_real_database(pg):
    rid, owner = seed(pg, age=7)
    with Session(pg) as first, Session(pg) as second:
        assert notices.generate_retention_notices(first, owner_id=owner, now=NOW)["created"] == 1
        assert notices.generate_retention_notices(second, owner_id=owner, now=NOW)["created"] == 0
        rows = second.scalars(notices.active_notices(second, owner)).all()
        assert len(rows) == 1 and rows[0].resource_id == rid and rows[0].threshold == 7


def test_advisory_lock_blocks_second_connection(pg):
    # Random key prevents interference with any actual application job.
    key = uuid4().int % (2**62)
    with pg.connect() as first, pg.connect() as second:
        sql = text("SELECT pg_try_advisory_lock(:key)")
        try:
            assert first.scalar(sql, {"key": key}) is True
            first.commit()
            assert second.scalar(sql, {"key": key}) is False
        finally:
            first.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
            first.commit()
        try:
            assert second.scalar(sql, {"key": key}) is True
        finally:
            second.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
            second.commit()


def test_trash_preview_counts_cutoff_and_linked_content(pg, monkeypatch):
    from unittest.mock import Mock
    from app.services.document_service import DocumentService, GoogleDriveService

    owner, account = uuid4(), uuid4()
    cutoff = NOW - timedelta(days=30)
    old, boundary, young, active = (uuid4() for _ in range(4))
    remote_delete = Mock(side_effect=AssertionError("Dry run must not contact Drive"))
    monkeypatch.setattr(GoogleDriveService, "delete_drive_file", remote_delete)

    with Session(pg) as db:
        for rid, deleted, deleted_at in (
            (old, True, cutoff - timedelta(days=1)),
            (boundary, True, cutoff),
            (young, True, cutoff + timedelta(seconds=1)),
            (active, False, cutoff),
        ):
            db.add(Document(id=rid, owner_user_id=owner, account_id=account,
                            title="Trash fixture", content="keep",
                            is_deleted=deleted, deleted_at=deleted_at))
        db.flush()
        for parent, number, deleted, deleted_at in (
            (old, 1, False, None),
            (boundary, 1, True, cutoff),
            (active, 1, True, cutoff),
            (active, 2, True, cutoff + timedelta(seconds=1)),
            (active, 3, False, cutoff),
            (young, 1, True, cutoff),
        ):
            db.add(DocumentFormatVersion(document_id=parent, version_number=number,
                       content_json={}, content_html="keep", created_by=owner,
                       is_deleted=deleted, deleted_at=deleted_at))
        for parent, deleted, deleted_at in (
            (old, False, None),
            (boundary, True, cutoff),
            (None, True, cutoff),
            (active, True, cutoff),
            (young, True, cutoff),
            (None, True, cutoff + timedelta(seconds=1)),
            (None, False, cutoff),
        ):
            db.add(AudioRecording(user_id=owner, document_id=parent,
                       file_name="test.webm", mime_type="audio/webm", file_size=4,
                       file_data=b"keep", is_deleted=deleted, deleted_at=deleted_at))
        db.commit()

    with Session(pg) as db:
        result = DocumentService.purge_expired_trash(db, now=NOW)
        assert result == {
            "dry_run": True, "retention_days": 30,
            "candidates": {"documents": 2, "versions": 1, "audio": 3,
                           "linked_versions": 2, "linked_audio": 2},
        }
        assert DocumentService.purge_expired_trash(db, now=NOW) == result
        assert not db.new and not db.dirty and not db.deleted
    with Session(pg) as db:
        assert db.query(Document).count() == 4
        assert db.query(DocumentFormatVersion).count() == 6
        assert db.query(AudioRecording).count() == 7
        assert db.get(Document, old).content == "keep"
        assert all(row.file_data == b"keep" for row in db.query(AudioRecording))
    remote_delete.assert_not_called()


def test_trash_cleanup_protects_primary_case_document(pg, monkeypatch):
    from unittest.mock import Mock
    from app.core.config import settings
    from app.models.client import Client, ClientCase
    from app.services.document_service import DocumentService, GoogleDriveService

    owner, account, client_id, case_id = (uuid4() for _ in range(4))
    template_id, version_id, protected_id, ordinary_id = (uuid4() for _ in range(4))
    cutoff = NOW - timedelta(days=31)
    remote_delete = Mock(side_effect=AssertionError("Protected Drive file must not be deleted"))
    monkeypatch.setattr(GoogleDriveService, "delete_drive_file", remote_delete)
    for flag in ("cron_enabled", "cron_trash_cleanup_enabled", "trash_cleanup_apply_enabled"):
        monkeypatch.setattr(settings, flag, True)

    with Session(pg) as db:
        db.add(Client(id=client_id, account_id=account, first_name="Test",
                      last_name="Client", phone_number="0000000000", created_by=owner))
        db.add(LegalTemplate(id=template_id, name="Test primary template",
                 template_key="test-primary", template_scope="system",
                 template_kind="primary", legal_category="civil",
                 case_type="test", document_type="petition"))
        db.flush()
        db.add(LegalTemplateVersion(id=version_id, template_id=template_id,
                 version_number=1, language_code="en", content_html="test",
                 field_schema={}))
        db.flush()
        db.add(ClientCase(id=case_id, account_id=account, client_id=client_id,
                          case_title="Test case", case_type="test", created_by=owner))
        db.flush()
        db.add(Document(id=protected_id, owner_user_id=owner, account_id=account,
                        client_id=client_id, case_id=case_id, source_type="template",
                        template_version_id=version_id, is_primary_case_document=True,
                        title="Protected primary document", content="preserve",
                        is_deleted=True, deleted_at=cutoff, drive_file_id="protected-file"))
        db.add(Document(id=ordinary_id, owner_user_id=owner, account_id=account,
                        title="Ordinary expired document", content="expired",
                        is_deleted=True, deleted_at=cutoff))
        db.commit()

    with Session(pg) as db:
        preview = DocumentService.purge_expired_trash(db, now=NOW)
        assert preview["candidates"]["documents"] == 1
        # Test actual apply only against disposable fixture rows. Mock remote calls
        # and the linked-backup helper, which normally commits Drive cleanup state.
        helper = Mock(return_value=[])
        monkeypatch.setattr(DocumentService, "_delete_document_drive_backups", helper)
        result = DocumentService.purge_expired_trash(db, dry_run=False, now=NOW)
        assert result["documents"] == 1
        helper.assert_called_once()
        assert helper.call_args.args[1].id == ordinary_id

    with Session(pg) as db:
        protected = db.get(Document, protected_id)
        assert protected is not None
        assert protected.content == "preserve"
        assert protected.drive_file_id == "protected-file"
        assert db.get(Document, ordinary_id) is None
    remote_delete.assert_not_called()


@pytest.fixture
def trash_apply(monkeypatch):
    from app.core.config import settings
    from app.services.document_service import DocumentService
    for flag in ("cron_enabled", "cron_trash_cleanup_enabled", "trash_cleanup_apply_enabled"):
        monkeypatch.setattr(settings, flag, True)
    return DocumentService


def test_trash_skips_document_locked_for_restore(pg, monkeypatch, trash_apply):
    from unittest.mock import Mock
    from app.services.google_drive_service import GoogleDriveService
    rid, owner = seed(pg, backed=True)
    with Session(pg) as db:
        row = db.get(Document, rid)
        row.is_deleted = True
        row.deleted_at = NOW - timedelta(days=31)
        db.commit()
    remote = Mock(side_effect=AssertionError("Locked content must not be deleted"))
    monkeypatch.setattr(GoogleDriveService, "delete_drive_file", remote)
    with Session(pg) as restoring, Session(pg) as worker:
        row = restoring.scalar(select(Document).where(Document.id == rid).with_for_update())
        row.is_deleted = False
        row.deleted_at = None
        restoring.flush()
        result = trash_apply.purge_expired_trash(worker, dry_run=False, now=NOW)
        assert result["documents"] == 0
        assert result["skipped"] == 1
        restoring.commit()
        assert trash_apply.purge_expired_trash(worker, dry_run=False, now=NOW)["documents"] == 0
    with Session(pg) as db:
        assert db.get(Document, rid).is_deleted is False
        assert db.get(Document, rid).canonical_drive_file_id == "fake-file"
    remote.assert_not_called()


@pytest.mark.parametrize("child_kind", ["audio", "version"])
def test_trash_defers_parent_when_linked_child_locked(pg, monkeypatch, trash_apply, child_kind):
    from unittest.mock import Mock
    from app.services.google_drive_service import GoogleDriveService
    rid, owner = seed(pg, backed=True)
    cid = uuid4()
    cutoff = NOW - timedelta(days=31)
    with Session(pg) as db:
        parent = db.get(Document, rid)
        parent.is_deleted = True
        parent.deleted_at = cutoff
        if child_kind == "audio":
            model = AudioRecording
            child = model(id=cid, user_id=owner, document_id=rid,
                          file_name="test.webm", mime_type="audio/webm",
                          file_size=4, file_data=b"keep", drive_file_id="child-file",
                          is_deleted=True, deleted_at=cutoff)
        else:
            model = DocumentFormatVersion
            child = model(id=cid, document_id=rid, version_number=1,
                          content_json={}, content_html="keep", created_by=owner,
                          drive_file_id="child-file", is_deleted=True, deleted_at=cutoff)
        db.add(child)
        db.commit()
    remote = Mock(side_effect=AssertionError("No remote deletion before all child locks"))
    monkeypatch.setattr(GoogleDriveService, "delete_drive_file", remote)
    with Session(pg) as locker, Session(pg) as worker:
        locker.scalar(select(model).where(model.id == cid).with_for_update())
        result = trash_apply.purge_expired_trash(worker, dry_run=False, now=NOW)
        assert result["documents"] == result["audio"] == result["versions"] == 0
        assert result["skipped"] == 1
        locker.rollback()
    with Session(pg) as db:
        assert db.get(Document, rid).canonical_drive_file_id == "fake-file"
        assert db.get(model, cid).drive_file_id == "child-file"
    remote.assert_not_called()


def test_trash_failed_drive_cleanup_retains_parent_and_retries(pg, monkeypatch, trash_apply):
    from fastapi import HTTPException
    from unittest.mock import Mock
    from app.services.google_drive_service import GoogleDriveService
    rid, owner = seed(pg, backed=True)
    aid = uuid4()
    cutoff = NOW - timedelta(days=31)
    with Session(pg) as db:
        row = db.get(Document, rid)
        row.is_deleted = True
        row.deleted_at = cutoff
        row.drive_file_id = "docx-file"
        db.add(AudioRecording(id=aid, user_id=owner, document_id=rid,
                              file_name="test.webm", mime_type="audio/webm",
                              file_size=4, file_data=b"keep", drive_file_id="audio-file",
                              is_deleted=True, deleted_at=cutoff))
        db.commit()
    def delete(_db, _owner, file_id):
        if file_id == "fake-file":
            raise HTTPException(502, "Simulated Drive failure")
    remote = Mock(side_effect=delete)
    monkeypatch.setattr(GoogleDriveService, "delete_drive_file", remote)
    with Session(pg) as worker:
        result = trash_apply.purge_expired_trash(worker, dry_run=False, now=NOW)
        assert result["failed"] == 1
        assert result["documents"] == result["audio"] == 0
    with Session(pg) as db:
        row = db.get(Document, rid)
        assert row.is_deleted and row.drive_file_id is None
        assert row.canonical_drive_file_id == "fake-file"
        assert row.canonical_content_sha256 == "a"*64
        child = db.get(AudioRecording, aid)
        assert child.file_data == b"keep"
        assert child.drive_file_id is None
    assert {call.args[2] for call in remote.call_args_list} == {"fake-file", "docx-file", "audio-file"}
    remote.reset_mock(side_effect=True)
    with Session(pg) as worker:
        result = trash_apply.purge_expired_trash(worker, dry_run=False, now=NOW)
        assert result["documents"] == 1 and result["failed"] == 0
    assert [call.args[2] for call in remote.call_args_list] == ["fake-file"]
    with Session(pg) as db:
        assert db.get(Document, rid) is None
        assert db.get(AudioRecording, aid) is None


def test_audio_restore_reloads_stale_identity_map(pg, monkeypatch):
    from types import SimpleNamespace
    from app.services.google_drive_service import GoogleDriveService
    from fastapi import HTTPException
    aid, owner = uuid4(), uuid4()
    with Session(pg) as db:
        db.add(AudioRecording(id=aid, user_id=owner, file_name="test.webm",
                              mime_type="audio/webm", file_size=4, file_data=b"keep",
                              is_deleted=True, deleted_at=NOW))
        db.commit()
    with Session(pg) as stale, Session(pg) as other:
        old = stale.get(AudioRecording, aid)
        assert old.is_deleted
        row = other.get(AudioRecording, aid)
        row.is_deleted = False
        row.deleted_at = None
        other.commit()
        monkeypatch.setattr(GoogleDriveService, "_can_manage_recording", lambda *args: True)
        with pytest.raises(HTTPException) as exc:
            GoogleDriveService.restore_recording(stale, aid, SimpleNamespace(id=str(owner)))
        assert exc.value.status_code == 404
        assert old.is_deleted is False
        stale.rollback()


def test_initial_settings_race(pg):
    """Force both authenticated preference readers past the initial miss."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import event
    from app.api.routes.preferences import _get_or_create
    from app.models.user_settings import UserSettings

    from app.models.user_preferences import UserPreferences

    with pg.begin() as connection:
        UserSettings.__table__.create(connection, checkfirst=True)
        UserPreferences.__table__.create(connection, checkfirst=True)

    reader = uuid4()
    ready = Barrier(2, timeout=10)

    def initialize():
        with Session(pg) as db:
            def synchronize_insert(session, context, instances):
                if any(isinstance(item, UserSettings) for item in session.new):
                    ready.wait()

            event.listen(db, "before_flush", synchronize_insert)
            return _get_or_create(db, reader).id

    with ThreadPoolExecutor(max_workers=2) as workers:
        jobs = [workers.submit(initialize) for _ in range(2)]
        ids = [job.result(timeout=15) for job in jobs]
    assert ids[0] == ids[1]
    with Session(pg) as db:
        assert db.query(UserSettings).filter_by(user_id=reader).count() == 1
