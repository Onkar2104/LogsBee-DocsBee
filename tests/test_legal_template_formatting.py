from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.routes import legal_templates as routes
from app.schemas.legal_template import TemplateFormatRequest
from app.services.legal_template_formatting import format_template_content, DocumentFormattingService


@pytest.mark.parametrize("label", ["Applicant name:", "अर्जदाराचे नाव:", "आवेदक का नाम:"])
def test_format_preserves_multilingual_wording(monkeypatch, label):
    formatted = f"<p>{label}</p>"
    provider = Mock(return_value=({"blocks": [{"type": "paragraph", "text": label}]}, formatted))
    monkeypatch.setattr(DocumentFormattingService, "format_transcript", provider)
    assert format_template_content(f"<p>{label}</p>", "ai") == (formatted, False)
    provider.assert_called_once_with(label, document_mode="format", template_improvement=True)


@pytest.mark.parametrize("html", ["<p></p>", "<script>bad</script>", "<p>{{client.full_name}}</p>"])
def test_invalid_source_never_calls_provider(monkeypatch, html):
    provider = Mock()
    monkeypatch.setattr(DocumentFormattingService, "format_transcript", provider)
    with pytest.raises(HTTPException) as exc:
        format_template_content(html)
    assert exc.value.status_code == 422
    provider.assert_not_called()


def test_complex_template_structure_calls_ai(monkeypatch):
    html = "<p>Opening</p><ol><li>First clause</li></ol>"
    provider = Mock(return_value=({"blocks": [{"type": "paragraph", "text": "Opening"}, {"type": "paragraph", "text": "First clause"}]}, html))
    monkeypatch.setattr(DocumentFormattingService, "format_transcript", provider)
    assert format_template_content(html) == (html, False)
    provider.assert_called_once()


@pytest.mark.parametrize("output", ["<p>Name: John</p>", "<p>Address:</p>", "<script>Name:</script>"])
def test_invalid_formatted_output_retains_original_with_local_fallback(monkeypatch, output):
    monkeypatch.setattr(DocumentFormattingService, "format_transcript", Mock(return_value=(
        {"blocks": [{"type": "paragraph", "text": "Name: John"}]}, output)))
    original = "<p><strong>Name:</strong></p>"
    result, local = format_template_content(original)
    assert result == original
    assert local is True


def test_provider_failure(monkeypatch):
    monkeypatch.setattr(DocumentFormattingService, "format_transcript", Mock(side_effect=HTTPException(503)))
    with pytest.raises(HTTPException) as exc:
        format_template_content("<p>Name:</p>", "ai")
    assert exc.value.status_code == 503


@pytest.mark.parametrize("status", [403, 404])
def test_permission_failure(monkeypatch, status):
    monkeypatch.setattr(routes.Repository, "get_managed", Mock(side_effect=HTTPException(status)))
    formatter = Mock()
    monkeypatch.setattr(routes, "format_template_content", formatter)
    with pytest.raises(HTTPException) as exc:
        routes.format_template(uuid4(), TemplateFormatRequest(original_content_html="<p>Name:</p>"), db=Mock(), user=Mock())
    assert exc.value.status_code == status
    formatter.assert_not_called()


def test_archived_template(monkeypatch):
    monkeypatch.setattr(routes.Repository, "get_managed", Mock(return_value=SimpleNamespace(status="archived")))
    formatter = Mock()
    monkeypatch.setattr(routes, "format_template_content", formatter)
    with pytest.raises(HTTPException) as exc:
        routes.format_template(uuid4(), TemplateFormatRequest(original_content_html="<p>Name:</p>"), db=Mock(), user=Mock())
    assert exc.value.status_code == 409
    formatter.assert_not_called()


def test_format_route_does_not_persist(monkeypatch):
    monkeypatch.setattr(routes.Repository, "get_managed", Mock(return_value=SimpleNamespace(status="draft")))
    gate = Mock()
    monkeypatch.setattr(routes, "require_ai_processing_enabled", gate)
    db, user = Mock(), Mock()
    def format_content(html, method, **_kwargs):
        gate.assert_called_once_with(db, user)
        db.rollback.assert_called_once()
        assert method == "ai"
        return html, False
    monkeypatch.setattr(routes, "format_template_content", format_content)
    html = "<p>Name:</p>"
    assert routes.format_template(uuid4(), TemplateFormatRequest(original_content_html=html), db=db, user=user) == {
        "formatted_content_html": html, "formatting_method": "ai"}
    db.commit.assert_not_called()
    db.add.assert_not_called()


def test_format_route_rejects_deterministic_fallback(monkeypatch):
    monkeypatch.setattr(routes.Repository, "get_managed", Mock(return_value=SimpleNamespace(status="draft")))
    gate = Mock()
    monkeypatch.setattr(routes, "require_ai_processing_enabled", gate)
    formatter = Mock(return_value=("<p>Name:</p>", True))
    monkeypatch.setattr(routes, "format_template_content", formatter)
    db, user = Mock(), Mock()
    with pytest.raises(HTTPException) as exc:
        routes.format_template(uuid4(), TemplateFormatRequest(original_content_html="<p>Name:</p>"),
                               db=db, user=user)
    assert exc.value.status_code == 422
    gate.assert_called_once_with(db, user)
    formatter.assert_called_once_with("<p>Name:</p>", "ai", db=db, user=user)
    db.commit.assert_not_called()
    db.add.assert_not_called()


def test_non_ai_format_is_rejected(monkeypatch):
    provider = Mock()
    monkeypatch.setattr(DocumentFormattingService, "format_transcript", provider)
    with pytest.raises(HTTPException) as exc:
        format_template_content("<p>Name:</p>", "quick")
    assert exc.value.status_code == 422
    provider.assert_not_called()
    with pytest.raises(ValueError):
        TemplateFormatRequest(original_content_html="<p>Name:</p>", formatting_method="quick")


def test_ai_format_requires_organization_consent(monkeypatch):
    monkeypatch.setattr(routes.Repository, "get_managed", Mock(return_value=SimpleNamespace(status="draft")))
    gate = Mock(side_effect=HTTPException(403, "consent disabled"))
    monkeypatch.setattr(routes, "require_ai_processing_enabled", gate)
    formatter = Mock()
    monkeypatch.setattr(routes, "format_template_content", formatter)
    with pytest.raises(HTTPException) as exc:
        routes.format_template(uuid4(), TemplateFormatRequest(original_content_html="<p>Name:</p>", formatting_method="ai"), db=Mock(), user=Mock())
    assert exc.value.status_code == 403
    formatter.assert_not_called()


def test_ai_format_runs_when_organization_consent_is_enabled(monkeypatch):
    monkeypatch.setattr(routes.Repository, "get_managed", Mock(return_value=SimpleNamespace(status="draft")))
    gate = Mock(return_value=uuid4())
    monkeypatch.setattr(routes, "require_ai_processing_enabled", gate)
    formatted = "<h1>Name:</h1>"
    formatter = Mock(return_value=(formatted, False))
    monkeypatch.setattr(routes, "format_template_content", formatter)
    db, user = Mock(), Mock()
    result = routes.format_template(
        uuid4(), TemplateFormatRequest(original_content_html="<p>Name:</p>", formatting_method="ai"),
        db=db, user=user)
    gate.assert_called_once_with(db, user)
    formatter.assert_called_once()
    assert result == {"formatted_content_html": formatted, "formatting_method": "ai"}


def test_format_request_rejects_extra_fields():
    with pytest.raises(ValueError):
        TemplateFormatRequest(original_content_html="<p>Name:</p>", activated=True)
