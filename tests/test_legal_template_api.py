from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.routes.legal_templates import router, write
from app.api.dependencies.current_user import get_current_user
from app.db.session import get_db
from app.repositories.legal_template_repository import LegalTemplateRepository
from app.services.legal_template_publication import LegalTemplatePublication
from app.services.legal_template_versions import LegalTemplateVersions
from app.services.legal_template_management import LegalTemplateManagement
from app.services.legal_template_preview import LegalTemplatePreview
from app.services.legal_template_translation import LegalTemplateTranslation
from app.core.config import settings
from app.schemas.legal_template import TemplateVersionCreate, TemplateCreate


def user(admin=False):
    account = uuid4()
    return SimpleNamespace(id=str(uuid4()), account_id=str(account),
        account=SimpleNamespace(id=str(account), is_active=True, is_deleted=False),
        role=SimpleNamespace(name="admin" if admin else "user", is_system_role=True),
        permission_codes=["cases.view", "clients.view"])


def version_data():
    return TemplateVersionCreate(content_html="<p>{{client.full_name}}</p>",
        field_schema={"fields":[{"key":"client.full_name","label":"Name","field_type":"text","required":True}]})


def test_non_admin_cannot_manage():
    with pytest.raises(HTTPException) as exc:
        LegalTemplateRepository.require_admin(user())
    assert exc.value.status_code == 403


def test_reviewer_default_denied(monkeypatch):
    monkeypatch.setattr(settings, "legal_template_reviewer_ids", "")
    with pytest.raises(HTTPException) as exc:
        LegalTemplatePublication.require_reviewer(user(True))
    assert exc.value.status_code == 403


def test_write_commit_and_rollback():
    db = Mock()
    assert write(db, lambda session: "ok") == "ok"
    db.commit.assert_called_once()
    with pytest.raises(ValueError):
        write(db, Mock(side_effect=ValueError("failed")))
    db.rollback.assert_called_once()


def test_create_custom_draft():
    db = Mock()
    data = TemplateCreate(name="Custom divorce", template_kind="primary",
        legal_category="family-matrimonial-law", case_type="divorce-petition-draft",
        document_type="divorce-petition-draft", version=version_data())
    result = LegalTemplateManagement.create_custom(db, user(True), data)
    assert result["template"].status == "draft"
    assert result["version"].review_status == "draft"
    assert result["version"].template_id == result["template"].id
    db.commit.assert_not_called()


def test_approved_version_immutable(monkeypatch):
    template = SimpleNamespace(id=uuid4(), status="published", deleted_at=None)
    monkeypatch.setattr(LegalTemplateRepository, "get_managed", Mock(return_value=template))
    db = Mock()
    db.scalar.return_value = SimpleNamespace(review_status="approved", content_expired_at=None, deleted_at=None)
    with pytest.raises(HTTPException) as exc:
        LegalTemplateVersions.update_draft(db, user(True), template.id, uuid4(), version_data())
    assert exc.value.status_code == 409


def test_translation_requires_reviewer(monkeypatch):
    monkeypatch.setattr(settings, "legal_template_reviewer_ids", "")
    db = Mock()
    with pytest.raises(HTTPException) as exc:
        LegalTemplateTranslation.create_system_translation(db, user(True), uuid4(), None)
    assert exc.value.status_code == 403
    db.scalar.assert_not_called()


def test_preview_rejects_unknown_template(monkeypatch):
    monkeypatch.setattr(LegalTemplateRepository, "get_visible",
                        Mock(side_effect=HTTPException(404, "Template not found.")))
    with pytest.raises(HTTPException) as exc:
        LegalTemplatePreview.preview(Mock(), user(), uuid4(), None)
    assert exc.value.status_code == 404


def test_router_default_path_and_validation():
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: user()
    app.dependency_overrides[get_db] = lambda: Mock()
    client = TestClient(app)
    assert client.get("/api/templates/default").status_code == 422
    assert client.get("/api/templates?page_size=101").status_code == 422
    assert client.post("/api/templates", json={}).status_code == 422
    assert "/api/templates/{template_id}/preview" in app.openapi()["paths"]


def test_template_version_metadata_does_not_resolve_content(monkeypatch):
    from app.api.routes.legal_templates import version_metadata_response
    from app.services.template_content_storage import TemplateContentStorage
    template = SimpleNamespace(template_scope="custom")
    version = SimpleNamespace(
        id=uuid4(), template_id=uuid4(), version_number=4, language_code="en",
        field_schema={"schema_version": 1, "fields": []}, review_status="approved",
        reviewed_at=None, published_at=None, active_content_variant="original",
        analysis_status="completed", activated_at=None, analyzed_at=None,
        storage_status=None, retention_expires_at=None, fallback_created_at=None,
        content_expired_at=None, created_at=__import__("datetime").datetime.now(
            __import__("datetime").timezone.utc),
    )
    resolve = Mock(side_effect=AssertionError("metadata must not resolve content"))
    monkeypatch.setattr(TemplateContentStorage, "resolve", resolve)

    response = version_metadata_response(template, version)

    assert response.version_number == 4
    assert response.language_code == "en"
    assert response.storage_status == "pending"
    assert not hasattr(response, "content_html")
    resolve.assert_not_called()
