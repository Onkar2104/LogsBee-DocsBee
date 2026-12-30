"""Regression coverage for the release walkthrough using local fixtures only."""
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from app.api.routes import google_drive, transcriptions
from app.core.api_errors import FieldValidationError, install_api_errors
from app.schemas.audio import validate_audio
from app.schemas.client import ClientCreate, ClientUpdate
from app.schemas.legal_template_fields import TemplateField
from app.services.legal_template_value_validation import parse_submitted_field


@pytest.mark.parametrize("email", ["qa@local", "a@a..test", ".a@example.test", "a..b@example.test", "qa@.local.test"])
def test_email_atoms(email):
    with pytest.raises(ValidationError) as rejected:
        ClientUpdate(email=email)
    assert rejected.value.errors()[0]["loc"] == ("email",)


def test_optional_contact_updates():
    payload = dict(first_name="QA", last_name="Fixture", phone_number="9870000000")
    assert ClientCreate(**payload).email is None
    assert ClientUpdate(email="  ").email is None
    assert ClientUpdate(email=None).email is None
    assert ClientUpdate().model_dump(exclude_unset=True) == {}
    assert ClientCreate(**payload, email="qa+case@sub.example.test").email == "qa+case@sub.example.test"


@pytest.mark.parametrize("media,content", [
    ("audio/webm", b"\x1aE\xdf\xa3\x9fwebm"), ("video/webm", b"\x1aE\xdf\xa3\x9fwebm"),
    ("audio/ogg", b"OggS" + bytes(23)), ("audio/wav", b"RIFF" + bytes(4) + b"WAVE"),
    ("audio/x-wav", b"RIFF" + bytes(4) + b"WAVE"),
    ("audio/mp4", bytes(4) + b"ftypM4A "), ("audio/aac", b"\xff\xf1" + bytes(5)),
    ("audio/mpeg", b"ID3" + bytes(7)), ("audio/mpeg", b"\xff\xfb" + bytes(6)),
    ("audio/flac", b"fLaC" + bytes(10)),
])
def test_supported_container_headers(media, content):
    for declared in (media, "application/octet-stream", ""):
        validate_audio(content, declared, None)
    with pytest.raises(FieldValidationError) as caught:
        validate_audio(content, "audio/ogg" if media != "audio/ogg" else "audio/webm", "en")
    assert caught.value.status_code == 415


@pytest.mark.parametrize("url", ["/recordings/upload", "/transcriptions/"])
def test_invalid_recording_never_reaches_provider(url, monkeypatch):
    app = FastAPI()
    install_api_errors(app)
    for module in [google_drive, transcriptions]:
        app.include_router(module.router)
        app.dependency_overrides[module.get_current_user] = lambda: object()
        app.dependency_overrides[module.get_db] = lambda: None

    def reject_call(*args, **kwargs):
        pytest.fail("A rejected upload reached a provider")

    monkeypatch.setattr(transcriptions.TranscriptionService, "transcribe", reject_call)
    monkeypatch.setattr(google_drive.GoogleDriveService, "upload_recording", reject_call)
    with TestClient(app) as client:
        response = client.post(url, files={"file": ("qa.webm", b"QA confidential", "audio/webm")})
        assert response.status_code == 415
        assert response.json()["errors"][0]["loc"] == ["body", "file"]
        assert "confidential" not in response.text
        response = client.post(url, params={"language": "   "},
                               files={"file": ("qa.flac", b"fLaC" + bytes(10), "audio/flac")})
        assert response.status_code == 422
        assert response.json()["errors"][0]["loc"] == ["query", "language"]


def test_maximum_template_key_preserves_its_location():
    key = "details." + "a" * 80
    field = TemplateField(key=key, field_type="date", label="Date")
    with pytest.raises(FieldValidationError) as failure:
        parse_submitted_field(field, "invalid")
    assert failure.value.issues[0].loc == ["body", "values", key]


def test_repeater_row_points_to_declared_field():
    field = TemplateField(key="details.sessions", field_type="repeater", label="Sessions",
                          item_fields=[{"key": "day", "field_type": "date", "label": "Day", "required": True}])
    with pytest.raises(FieldValidationError) as failure:
        parse_submitted_field(field, [{"day": "2024-02-29"}, {"day": "2025-02-29"}], creating_case=True)
    issue = failure.value.issues[0]
    assert issue.loc == ["body", "template", "values", "details.sessions", 1, "day"]
    assert "2025" not in issue.msg


def test_client_collision_keeps_status_and_attaches_field():
    from sqlalchemy.exc import IntegrityError
    from app.services.client_service import ClientService

    class DuplicateSession:
        rolled_back = False

        def commit(self):
            original = Exception("QA private")
            original.diag = SimpleNamespace(constraint_name="uq_clients_account_phone")
            raise IntegrityError("SQL", {}, original)

        def rollback(self):
            self.rolled_back = True

    session = DuplicateSession()
    with pytest.raises(FieldValidationError) as failure:
        ClientService.commit(session)
    assert session.rolled_back
    assert failure.value.status_code == 409
    assert failure.value.issues[0].loc == ["body", "phone_number"]
    assert "private" not in failure.value.detail
