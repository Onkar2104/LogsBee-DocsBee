from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from app.api.routes import documents
import pytest
from fastapi import HTTPException


@pytest.mark.parametrize('consent_enabled', [True, False])
def test_document_format_requires_ai_consent_and_returns_unsaved_draft(monkeypatch, consent_enabled):
    user_id = uuid4()
    document = SimpleNamespace(
        id=uuid4(), account_id=uuid4(), is_deleted=False, source_type="document",
        owner_user_id=user_id, title="A document", content="Original wording.",
        formatting_mode="general", jurisdiction="IN", legal_category=None,
        document_type=None, document_language="en", active_format_version_id=None,
        updated_by=None, updated_at=None,
    )
    user = SimpleNamespace(id=str(user_id))
    monkeypatch.setattr(documents.DocumentService, "_get_visible_document", Mock(return_value=document))
    monkeypatch.setattr(documents.DocumentService, "_can_manage", Mock(return_value=True))
    monkeypatch.setattr(documents.DocumentService, "_with_content", Mock(return_value=document))
    monkeypatch.setattr(documents, "_lock_document_for_version_write", Mock(return_value=document))
    consent = Mock(side_effect=None if consent_enabled else HTTPException(403, "AI processing disabled"))
    formatter = Mock(return_value=({"blocks": []}, "<p>Original wording.</p>"))
    monkeypatch.setattr(documents, "require_ai_processing_enabled", consent)
    monkeypatch.setattr(documents.DocumentFormattingService, "format_transcript", formatter)
    monkeypatch.setattr(documents.GoogleDriveService, "connection", Mock(return_value=None))

    db = Mock()
    query = db.query.return_value
    query.filter.return_value = query
    query.order_by.return_value = query
    query.populate_existing.return_value = query
    query.with_for_update.return_value = query
    query.one_or_none.return_value = document
    query.first.return_value = None

    if not consent_enabled:
        with pytest.raises(HTTPException) as exc:
            documents.format_document(document.id, {}, db=db, user=user)
        assert exc.value.status_code == 403
        formatter.assert_not_called()
    else:
        result = documents.format_document(document.id, {}, db=db, user=user)
        formatter.assert_called_once()
        assert result["id"] is None
        assert result["backup_status"] == "unsaved"
        assert result["content_html"] == "<p>Original wording.</p>"
        assert result["legal_metadata"]["source"] == "ai_format"
    consent.assert_called_once_with(db, user)
    db.add.assert_not_called()
    db.commit.assert_not_called()
