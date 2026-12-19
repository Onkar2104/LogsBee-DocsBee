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


def test_draft_sanitizes_active_content_and_retains_text():
    data = request(draft={"title": "Notes", "content": '<p onclick="alert(1)">Safe</p><script>unsafe()</script>',
                          "document_language": "MR"})
    assert data.draft.content == "<p>Safe</p>"
    assert data.draft.document_language == "mr"


@pytest.mark.parametrize("content", ["<script>only script</script>", "<style>body {color: red}</style>", "<p>\ufeff\u2060</p>"])
def test_invisible_or_active_content_is_not_a_draft(content):
    with pytest.raises(ValidationError):
        request(draft={"title": "Notes", "content": content})


def test_formatted_draft_requires_verification():
    with pytest.raises(ValidationError, match="Verify formatted draft"):
        request(draft={"title": "Notes", "content": "<p>Original</p>", "formatted_content": "<p>Formatted</p>"})
    data = request(draft={"title": "Notes", "content": "<p>Original</p>",
                          "formatted_content": "<p>Formatted</p>", "formatted_verified": True})
    assert data.draft.formatted_content == "<p>Formatted</p>"


def test_format_preview_does_not_persist_and_checks_access(monkeypatch):
    from app.api.routes.cases import format_case_draft
    from app.schemas.case import CaseDraftFormatRequest
    from app.services.client_service import ClientService
    from app.services.document_formatting_service import DocumentFormattingService

    db, user, client_id = Mock(), Mock(), uuid4()
    visible = Mock(return_value=SimpleNamespace(is_archived=False))
    permission = Mock()
    provider = Mock(return_value=({"blocks": []}, "<p>Formatted</p>"))
    monkeypatch.setattr(ClientService, "get_visible", visible)
    monkeypatch.setattr(ClientService, "require_permission", permission)
    monkeypatch.setattr(DocumentFormattingService, "format_transcript", provider)
    result = format_case_draft(client_id, CaseDraftFormatRequest(title="Draft", content="<p>Original</p>"), db, user)
    assert result == {"content_html": "<p>Formatted</p>"}
    assert [call.args[3] for call in visible.call_args_list] == ["cases.create", "clients.view"]
    permission.assert_called_once_with(user, "cases.view")
    provider.assert_called_once()
    db.add.assert_not_called()
    db.commit.assert_not_called()
    db.flush.assert_not_called()


def test_format_preview_denied_before_provider(monkeypatch):
    from fastapi import HTTPException
    from app.api.routes.cases import format_case_draft
    from app.schemas.case import CaseDraftFormatRequest
    from app.services.client_service import ClientService
    from app.services.document_formatting_service import DocumentFormattingService

    monkeypatch.setattr(ClientService, "get_visible", Mock(side_effect=HTTPException(403, "Denied")))
    provider = Mock()
    monkeypatch.setattr(DocumentFormattingService, "format_transcript", provider)
    with pytest.raises(HTTPException) as exc:
        format_case_draft(uuid4(), CaseDraftFormatRequest(title="Draft", content="<p>Original</p>"), Mock(), Mock())
    assert exc.value.status_code == 403
    provider.assert_not_called()
