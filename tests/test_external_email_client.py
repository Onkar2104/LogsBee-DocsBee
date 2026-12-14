"""Verify external email configuration, signing, and the queue contract."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from pydantic import ValidationError

from app.core import external_email_client as client_module
from app.core.email_delivery_settings import EmailDeliverySettings


@pytest.fixture
def external_settings(tmp_path, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_path = tmp_path / "service_signing_key.pem"
    key_path.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    key_path.chmod(0o600)
    settings = EmailDeliverySettings(
        email_delivery_mode="external",
        email_service_base_url="https://email.example.com/api/v1",
        email_service_client_name="docsbee-test",
        email_service_key_id="docsbee-test-key",
        email_service_private_key_path=key_path,
    )
    monkeypatch.setattr(client_module, "settings", settings)
    return settings, key.public_key()


def email_request():
    return client_module.EmailRequest(
        idempotency_key=f"test:{uuid4()}",
        recipient="recipient@example.com",
        template_name="payment_reminder",
        variables=client_module.PaymentReminderVariables(details="Synthetic payment reminder"),
        priority="normal",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )


def test_delivery_configuration_rejects_unsafe_or_incomplete_external_settings():
    assert EmailDeliverySettings().email_delivery_mode == "internal"
    assert (
        EmailDeliverySettings(
            email_delivery_mode="internal",
        ).email_service_private_key_path
        is None
    )
    with pytest.raises(ValidationError, match="internal.*external"):
        EmailDeliverySettings.model_validate({"email_delivery_mode": "fallback"})
    for url in (
        "https://email.example.com/api/v1",
        "http://127.0.0.1:8090/api/v1",
        "http://email.example.com/api/v1",
        "https://user:password@email.example.com/api/v1",
    ):
        with pytest.raises(ValidationError):
            EmailDeliverySettings(
                email_delivery_mode="external",
                email_service_base_url=url,
            )


def test_local_http_requires_opt_in_and_valid_signing_key(external_settings):
    settings, _ = external_settings
    values = settings.model_dump()
    values["email_service_base_url"] = "http://127.0.0.1:8090/api/v1"
    with pytest.raises(ValidationError, match="HTTPS"):
        EmailDeliverySettings(**values)
    values["email_service_allow_local_http"] = True
    assert EmailDeliverySettings(**values).email_service_signing_key
    settings.email_service_private_key_path.write_text("synthetic invalid pem", encoding="utf-8")
    with pytest.raises(ValidationError, match="PEM RSA"):
        EmailDeliverySettings(**values)


def test_concurrent_submissions_reuse_one_rs256_token_and_pool(external_settings, monkeypatch):
    settings, public_key = external_settings
    clock = [int(datetime.now(timezone.utc).timestamp())]
    monkeypatch.setattr(client_module, "time", lambda: clock[0])
    received = []
    email_id = uuid4()

    def handler(request):
        assert request.url.path == "/api/v1/emails/send"
        received.append((request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(
            202,
            json={
                "success": True,
                "code": "EMAIL_QUEUED",
                "message": "queued",
                "data": {
                    "email_id": str(email_id),
                    "status": "queued",
                    "priority": "normal",
                    "attempt_count": 0,
                    "created_at": "2026-01-01T12:00:00Z",
                    "scheduled_at": None,
                },
            },
        )

    client = client_module.ExternalEmailClient(transport=httpx.MockTransport(handler))
    request = email_request()
    try:
        with ThreadPoolExecutor(max_workers=16) as executor:
            results = list(executor.map(client.submit, [request] * 100))
        assert all(result.email_id == email_id for result in results)
        assert len({token for token, _ in received}) == 1
        assert all(payload["idempotency_key"] == request.idempotency_key for _, payload in received)
        token = received[0][0].removeprefix("Bearer ")
        assert jwt.get_unverified_header(token)["kid"] == settings.email_service_key_id
        claims = jwt.decode(
            token,
            public_key,
            algorithms=["RS256"],
            audience="logsbee-email-service",
            issuer=settings.email_service_client_name,
        )
        assert claims["sub"] == settings.email_service_client_name
        assert claims["product"] == "docsbee"
        assert claims["permissions"] == ["email:send"]
        assert claims["exp"] - claims["iat"] == 300
        clock[0] += 271
        client.submit(request)
        assert received[-1][0] != received[0][0]
    finally:
        client.close()
    assert client._http_client.is_closed


@pytest.mark.parametrize("status", [400, 401, 403, 409, 413, 422, 429, 500, 503, 202, 302])
def test_upstream_errors_are_classified_without_logging_body(external_settings, status, caplog):
    marker = "synthetic confidential content"
    client = client_module.ExternalEmailClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(status, content=marker)),
    )
    expected = (
        client_module.EmailSubmissionRejected
        if 400 <= status < 500
        else client_module.EmailSubmissionUnknown
    )
    try:
        with pytest.raises(expected) as error:
            client.submit(email_request())
        assert marker not in caplog.text
        assert marker not in str(error.value)
    finally:
        client.close()


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout, httpx.WriteError])
def test_network_errors_preserve_ambiguous_outcomes(external_settings, failure):
    def handler(request):
        raise failure("synthetic confidential content", request=request)

    client = client_module.ExternalEmailClient(transport=httpx.MockTransport(handler))
    expected = (
        client_module.EmailSubmissionRejected
        if failure is httpx.ConnectError
        else client_module.EmailSubmissionUnknown
    )
    try:
        with pytest.raises(expected, match="Email"):
            client.submit(email_request())
    finally:
        client.close()
