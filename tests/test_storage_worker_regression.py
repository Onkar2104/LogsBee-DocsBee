"""Regression coverage for backup concurrency and bounded batch selection."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.models.legal_template import LegalTemplateVersion
from app.services import content_backup_worker as backup
from app.services import docx_backup_recovery as recovery
from app.services import verified_content_cleanup as cleanup
from app.services import verified_template_cleanup as templates


def sql(statement):
    return str(statement.compile(dialect=postgresql.dialect())).lower()


@pytest.mark.parametrize("automatic,scoped,rotates", [
    (True, False, True), (True, True, False), (False, False, False), (False, True, False),
])
def test_backup_batch_order(monkeypatch, automatic, scoped, rotates):
    db = MagicMock()
    db.execute.return_value.all.return_value = []
    monkeypatch.setattr(recovery, "run_docx_recovery", Mock(return_value={}))
    backup.run_backup(db, owner_id=uuid4() if scoped else None, automatic=automatic, limit=7)
    assert db.execute.call_count == 5
    for call in db.execute.call_args_list:
        query = sql(call.args[0])
        assert ("order by random()" in query) == rotates
        assert " limit " in query.replace("\n", " ")


@pytest.mark.parametrize("automatic,scoped,rotates", [
    (True, False, True), (True, True, False), (False, False, False),
])
def test_docx_batch_order(automatic, scoped, rotates):
    db = MagicMock()
    db.execute.return_value.all.return_value = []
    recovery.run_docx_recovery(db, owner_id=uuid4() if scoped else None,
                               automatic=automatic, limit=7)
    assert db.execute.call_count == 2
    for call in db.execute.call_args_list:
        assert ("order by random()" in sql(call.args[0])) == rotates


@pytest.mark.parametrize("dry_run", [True, False])
def test_cleanup_batch_order_and_connected_owners(monkeypatch, dry_run):
    monkeypatch.setattr(cleanup.settings, "verified_content_cleanup_enabled", True)
    db = MagicMock()
    db.execute.return_value.all.return_value = []
    db.scalars.return_value.all.return_value = []
    cleanup.run_verified_cleanup(db, dry_run=dry_run, limit=7)
    assert db.execute.call_count == 2
    assert db.scalars.call_count == 2
    for call in db.execute.call_args_list:
        query = sql(call.args[0])
        assert "google_drive_connections" in query
        assert ("order by random()" in query) == (not dry_run)
    system, custom = [sql(call.args[0]) for call in db.scalars.call_args_list]
    assert "google_drive_connections" not in system
    assert "google_drive_connections" in custom
    for query in (system, custom):
        assert ("order by random()" in query) == (not dry_run)


@pytest.mark.parametrize("change", ["none", "owner", "scope", "parent", "content", "refs"])
def test_template_backup_rechecks_parent_and_snapshot(monkeypatch, change):
    owner, parent_id, row_id = uuid4(), uuid4(), uuid4()
    parent = SimpleNamespace(id=parent_id, template_scope="custom", created_by=owner)
    row = SimpleNamespace(template_id=parent_id, storage_owner_user_id=None,
                          content_expired_at=None, fallback_created_at=datetime.now(timezone.utc),
                          canonical_drive_file_id=None, canonical_content_sha256=None,
                          content_html="original")
    db = MagicMock()
    db.get.return_value = row
    db.scalar.side_effect = [parent, row]

    def upload(*args):
        db.commit.assert_not_called()
        if change == "owner":
            parent.created_by = uuid4()
        elif change == "scope":
            parent.template_scope = "system"
        elif change == "parent":
            row.template_id = uuid4()
        elif change == "content":
            row.content_html = "new edit"
        elif change == "refs":
            row.canonical_drive_file_id = "newer-file"
            row.canonical_content_sha256 = "newer-digest"
        return {"file_id": "uploaded-file", "sha256": "uploaded-digest"}

    monkeypatch.setattr(backup.DriveContentStorage, "upload", upload)
    monkeypatch.setattr(backup.DriveContentStorage, "download",
                        lambda *args: {"schema_version": 1, "content_html": "original"})
    ok = backup.stage(db, LegalTemplateVersion, row_id, owner, ("content_html",), verify_readback=True)
    assert ok == (change == "none")
    assert "legal_templates" in sql(db.scalar.call_args_list[0].args[0])
    assert "for update" in sql(db.scalar.call_args_list[0].args[0])
    if change == "none":
        assert row.storage_owner_user_id == owner
        assert row.canonical_drive_file_id == "uploaded-file"
        db.commit.assert_called_once()
    else:
        db.rollback.assert_called_once()
        db.commit.assert_not_called()
        assert row.canonical_drive_file_id == ("newer-file" if change == "refs" else None)


def test_failed_canonical_backup_rolls_back_and_continues(monkeypatch):
    db = MagicMock()
    owner, first, second = uuid4(), uuid4(), uuid4()
    db.execute.return_value.all.side_effect = [[(first, owner), (second, owner)], [], [], [], []]
    monkeypatch.setattr(backup, "stage", Mock(side_effect=[False, True]))
    monkeypatch.setattr(recovery, "run_docx_recovery", Mock(return_value={}))
    result = backup.run_backup(db)
    assert result["total"] == 2
    assert result["backed_up"] == result["failed"] == 1
    db.rollback.assert_called_once()
