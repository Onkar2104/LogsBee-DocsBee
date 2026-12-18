from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.case import CaseCreationRequest
from app.services.case_document_backup import backup_committed_case_document, DocumentService


def request(**kwargs):
    return CaseCreationRequest(case_title="Test case", case_type="divorce-petition-draft", **kwargs)


def test_legacy_request():
    data = request()
    assert data.template is None
    assert "template" not in data.legacy_case_data().model_dump()


def test_template_requires_category():
    with pytest.raises(ValidationError):
        request(template={})


def test_version_requires_template():
    with pytest.raises(ValidationError):
        request(legal_category="family-matrimonial-law", template={"version_id": str(uuid4())})


def test_duplicate_lawyers_rejected():
    lawyer = uuid4()
    with pytest.raises(ValidationError):
        request(initial_lawyer_ids=[lawyer, lawyer])


@pytest.mark.parametrize("enabled", [True, False])
def test_direct_backup_ignores_retry_preference(monkeypatch, enabled):
    db, user, document_id = Mock(), Mock(), uuid4()
    owner = uuid4()
    monkeypatch.setattr(DocumentService, "_get_visible_document", Mock(return_value=SimpleNamespace(owner_user_id=owner)))
    preference = Mock(return_value=enabled)
    backup = Mock()
    monkeypatch.setattr(DocumentService, "_automatic_backup_enabled", preference)
    monkeypatch.setattr(DocumentService, "backup", backup)
    backup_committed_case_document(db, user, document_id)
    preference.assert_not_called()
    backup.assert_called_once_with(db, document_id, user)


def test_backup_failure_preserves_committed_transaction(monkeypatch):
    db, user = Mock(), Mock()
    monkeypatch.setattr(DocumentService, "_get_visible_document", Mock(return_value=SimpleNamespace(owner_user_id=uuid4())))
    monkeypatch.setattr(DocumentService, "_automatic_backup_enabled", Mock(return_value=True))
    monkeypatch.setattr(DocumentService, "backup", Mock(side_effect=RuntimeError("offline")))
    backup_committed_case_document(db, user, uuid4())
    db.rollback.assert_called_once()
    db.commit.assert_not_called()


def test_case_draft_request():
    data = request(draft={"title": " Draft ", "content": "<p>Legal draft</p>"})
    assert data.draft.title == "Draft"
    assert data.draft.content == "<p>Legal draft</p>"
    assert "draft" not in data.legacy_case_data().model_dump()


@pytest.mark.parametrize("content", ["", "   ", "<p></p>", "<p><br></p>", "<p>&nbsp;</p>", "<p>\u200b</p>"])
def test_empty_case_draft_rejected(content):
    with pytest.raises(ValidationError):
        request(draft={"title": "Draft", "content": content})


def test_case_draft_requires_title():
    with pytest.raises(ValidationError):
        request(draft={"title": " ", "content": "<p>Text</p>"})


def test_template_and_draft_mutually_exclusive():
    with pytest.raises(ValidationError, match="Select either a template or a draft"):
        request(legal_category="family-matrimonial-law", template={},
                draft={"title": "Draft", "content": "<p>Text</p>"})


def test_case_without_document_remains_supported():
    data = request()
    assert data.template is None
    assert data.draft is None
