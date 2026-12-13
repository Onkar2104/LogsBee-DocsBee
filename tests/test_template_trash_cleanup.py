from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from app.services.template_trash_cleanup import TemplateTrashCleanup


def version(**kwargs):
    return SimpleNamespace(id=uuid4(), canonical_drive_file_id=None,
                           repository_content_path=None, **{}) if not kwargs else SimpleNamespace(
        **({"id": uuid4(), "canonical_drive_file_id": None,
            "repository_content_path": None} | kwargs))


def test_empty_template_has_no_version_blockers():
    db = Mock()
    assert TemplateTrashCleanup.blockers(db, []) == []
    db.scalar.assert_not_called()


def test_unreferenced_local_version_is_eligible():
    db = Mock()
    db.scalar.side_effect = [None, None]
    assert TemplateTrashCleanup.blockers(db, [version()]) == []


def test_case_and_document_references_block_purge():
    db = Mock()
    db.scalar.side_effect = [uuid4(), uuid4()]
    assert TemplateTrashCleanup.blockers(db, [version()]) == [
        "document_reference", "case_reference"]


def test_incomplete_drive_metadata_blocks_purge():
    db = Mock()
    db.scalar.side_effect = [None, None]
    assert TemplateTrashCleanup.deletion_blockers(db, [
        version(canonical_drive_file_id="shared-file", storage_owner_user_id=None)]) == [
            "incomplete_storage_metadata"]
