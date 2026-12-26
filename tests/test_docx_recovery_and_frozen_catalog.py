from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
import hashlib

from app.models.document_format_version import DocumentFormatVersion
from app.services import docx_backup_recovery as recovery
from app.services.template_content_storage import TemplateContentStorage
from app.services.legal_template_seed import collect_drafts


def test_frozen_catalog_matches_all_current_seed_payloads():
    from app.resources.legal_templates.v1.legal_template_drafts import get_primary_drafts
    from app.resources.legal_templates.v1.legal_supporting_template_drafts import get_supporting_drafts

    frozen = {
        d["template_key"]: d["content_html"]
        for d in get_primary_drafts() + get_supporting_drafts()
    }
    current = {d["template_key"]: d["content_html"] for d in collect_drafts()}

    divorce_key = "family-matrimonial-law:divorce-petition-draft:primary"

    assert len(frozen) == 298
    assert len(current) == 298
    assert divorce_key in frozen
    assert divorce_key in current

    # The 297 unchanged templates must still match the frozen v1 catalogue.
    frozen_unchanged = {key: value for key, value in frozen.items() if key != divorce_key}
    current_unchanged = {key: value for key, value in current.items() if key != divorce_key}
    assert frozen_unchanged == current_unchanged

    # Preserve the historical v1 divorce petition while allowing the current v3 seed.
    assert frozen[divorce_key] != current[divorce_key]


def test_legacy_and_versioned_catalog_paths_resolve_same_payload():
    draft = collect_drafts()[0]
    payload = {"schema_version": 1, "content_html": draft["content_html"],
               "original_content_html": None, "formatted_content_html": None}
    digest = hashlib.sha256(TemplateContentStorage.encode(payload)).hexdigest()
    for prefix in ("catalog:", "catalog-v1:"):
        assert TemplateContentStorage.repository_content(prefix + draft["template_key"], digest) == {
            key: payload[key] for key in TemplateContentStorage.FIELDS}


def test_docx_recovery_rejects_missing_resource():
    db = Mock()
    db.get.return_value = None
    assert recovery.retry_docx(db, DocumentFormatVersion, uuid4(), uuid4()) is False
    db.commit.assert_not_called()


def test_docx_recovery_rejects_wrong_owner():
    db = Mock()
    row = SimpleNamespace(is_deleted=False, content_expired_at=None, fallback_created_at=object(),
                          backup_status="not_backed_up", canonical_drive_file_id="remote",
                          canonical_content_sha256="digest", document_id=uuid4())
    parent = SimpleNamespace(is_deleted=False, owner_user_id=uuid4())
    db.get.side_effect = [row, parent]
    assert recovery.retry_docx(db, DocumentFormatVersion, uuid4(), uuid4()) is False
    db.commit.assert_not_called()


def test_docx_recovery_rejects_mismatching_external_content(monkeypatch):
    db = Mock()
    owner = uuid4()
    row = SimpleNamespace(is_deleted=False, content_expired_at=None, fallback_created_at=object(),
                          backup_status="not_backed_up", canonical_drive_file_id="remote",
                          canonical_content_sha256="digest", document_id=uuid4(), drive_file_id=None,
                          version_number=1, content_json={}, content_html="<p>local</p>")
    parent = SimpleNamespace(is_deleted=False, owner_user_id=owner, title="Draft")
    db.get.side_effect = [row, parent]
    monkeypatch.setattr(recovery.DriveContentStorage, "download", Mock(return_value={}))
    upload = Mock()
    monkeypatch.setattr(recovery.GoogleDriveService, "upload_formatted_version", upload)
    assert recovery.retry_docx(db, DocumentFormatVersion, uuid4(), owner) is False
    upload.assert_not_called()
    db.commit.assert_not_called()
    assert row.backup_status == "not_backed_up"
