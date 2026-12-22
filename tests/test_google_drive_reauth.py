from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.core.api_errors import CodedHTTPException, ErrorCode, install_api_errors
from app.services.google_drive_service import GoogleDriveService


@pytest.mark.parametrize("status,payload,expected,code", [
    (400, {"error": "invalid_grant"}, 409, "GOOGLE_DRIVE_REAUTH_REQUIRED"),
    (400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}, 409, "GOOGLE_DRIVE_REAUTH_REQUIRED"),
    (400, {"error": "invalid_client"}, 502, "UPSTREAM_SERVICE_ERROR"),
    (429, {"error": "rate_limit"}, 502, "UPSTREAM_SERVICE_ERROR"),
    (503, {"error": "unavailable"}, 502, "UPSTREAM_SERVICE_ERROR"),
])
def test_google_token_failure_contract(monkeypatch, status, payload, expected, code):
    response = httpx.Response(status, json=payload, request=httpx.Request("POST", "https://oauth2.googleapis.com/token"))
    monkeypatch.setattr(GoogleDriveService, "_http_client", staticmethod(lambda: SimpleNamespace(post=Mock(return_value=response))))
    app = FastAPI()
    install_api_errors(app)

    @app.get("/drive")
    def drive():
        return GoogleDriveService._request_token({"grant_type": "refresh_token"})

    result = TestClient(app).get("/drive")
    assert result.status_code == expected
    assert result.json()["code"] == code
    assert "www-authenticate" not in result.headers


def test_docsbee_session_failure_remains_unauthorized():
    app = FastAPI()
    install_api_errors(app)

    @app.get("/protected")
    def protected():
        raise HTTPException(401, "Please sign in to continue.")

    result = TestClient(app).get("/protected")
    assert result.status_code == 401
    assert result.json()["code"] == "UNAUTHORIZED"
    assert result.headers["www-authenticate"] == "Bearer"


def test_drive_status_verification_preserves_connection(monkeypatch):
    from app.api.routes.google_drive import google_drive_status

    connection = SimpleNamespace(google_email="test@example.com")
    db = Mock()
    user = SimpleNamespace(id="test-user")
    monkeypatch.setattr(GoogleDriveService, "connection", staticmethod(lambda *_: connection))

    def expired(*_):
        raise CodedHTTPException(409, "Reconnect Google Drive.", code=ErrorCode.GOOGLE_DRIVE_REAUTH_REQUIRED)

    monkeypatch.setattr(GoogleDriveService, "_access_token", staticmethod(expired))
    result = google_drive_status(verify=True, db=db, user=user)
    assert result == {"connected": False, "google_email": "test@example.com", "reauth_required": True}
    db.delete.assert_not_called()
    db.commit.assert_not_called()


def test_lightweight_status_does_not_refresh_token(monkeypatch):
    from app.api.routes.google_drive import google_drive_status

    monkeypatch.setattr(GoogleDriveService, "connection", staticmethod(lambda *_: SimpleNamespace(google_email="test@example.com")))
    refresh = Mock()
    monkeypatch.setattr(GoogleDriveService, "_access_token", staticmethod(refresh))
    assert google_drive_status(verify=False, db=Mock(), user=SimpleNamespace(id="test-user"))["connected"]
    refresh.assert_not_called()
