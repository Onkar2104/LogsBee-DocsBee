"""Pooled, authenticated submission to the centralized email queue."""

import logging
from datetime import datetime, timezone
from threading import Lock
from time import perf_counter, time
from typing import Literal
from uuid import UUID

import httpx
import jwt
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    ValidationError,
    model_validator,
)

from app.core.config import settings

log = logging.getLogger(__name__)

EMAIL_SERVICE_PRODUCT = "docsbee"
EMAIL_TOKEN_LIFETIME_SECONDS = 300
EMAIL_TOKEN_RENEWAL_SECONDS = 30
EMAIL_HTTP_LIMITS = httpx.Limits(max_connections=32, max_keepalive_connections=16)


class EmailSubmissionRejected(RuntimeError):
    """The service or local validation rejected the request before acceptance."""


class EmailSubmissionUnknown(RuntimeError):
    """The request may have reached the queue without a verifiable response."""


class PaymentReminderVariables(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    details: str = Field(min_length=1, max_length=2000, repr=False)


class PaymentReceiptVariables(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    receipt_number: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")


class ReceiptAttachment(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    filename: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}\.pdf$")
    content_base64: str = Field(min_length=8, max_length=349528, repr=False)


class EmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,128}$")
    recipient: EmailStr = Field(repr=False)
    template_name: Literal["payment_reminder", "payment_receipt"]
    variables: PaymentReminderVariables | PaymentReceiptVariables = Field(repr=False)
    priority: Literal["normal", "high", "critical"] = "normal"
    expires_at: AwareDatetime | None = None
    attachment: ReceiptAttachment | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def validate_template_payload(self) -> "EmailRequest":
        if self.template_name == "payment_receipt":
            if (
                not isinstance(self.variables, PaymentReceiptVariables)
                or self.attachment is None
                or self.attachment.filename != f"{self.variables.receipt_number}.pdf"
            ):
                raise ValueError("Receipt email requests require a matching PDF attachment")
        elif (
            not isinstance(self.variables, PaymentReminderVariables) or self.attachment is not None
        ):
            raise ValueError("Payment reminders require details and reject attachments")
        return self


class EmailQueueStatus(BaseModel):
    email_id: UUID
    status: Literal[
        "queued",
        "scheduled",
        "processing",
        "retrying",
        "accepted",
        "delivered",
        "failed",
        "bounced",
        "cancelled",
        "expired",
        "delivery_unknown",
    ]
    priority: Literal["normal", "high", "critical"]
    attempt_count: int = Field(ge=0)
    created_at: AwareDatetime
    scheduled_at: AwareDatetime | None


class EmailQueueResponse(BaseModel):
    success: Literal[True]
    code: Literal["EMAIL_QUEUED"]
    message: str = Field(repr=False)
    data: EmailQueueStatus


class ExternalEmailClient:
    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._signing_key = settings.email_service_signing_key
        self._client_name = settings.email_service_client_name
        self._key_id = settings.email_service_key_id
        self._token_lock = Lock()
        self._token = ""
        self._token_expiry = 0
        self._http_client = httpx.Client(
            base_url=settings.email_service_base_url.rstrip("/") + "/",
            timeout=settings.email_service_timeout_seconds,
            limits=EMAIL_HTTP_LIMITS,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    def close(self) -> None:
        self._http_client.close()

    def _service_token(self) -> str:
        with self._token_lock:
            now = int(time())
            if now >= self._token_expiry - EMAIL_TOKEN_RENEWAL_SECONDS:
                self._token_expiry = now + EMAIL_TOKEN_LIFETIME_SECONDS
                self._token = jwt.encode(
                    {
                        "iss": self._client_name,
                        "sub": self._client_name,
                        "aud": "logsbee-email-service",
                        "iat": now,
                        "nbf": now,
                        "exp": self._token_expiry,
                        "product": EMAIL_SERVICE_PRODUCT,
                        "permissions": ["email:send"],
                    },
                    self._signing_key,
                    algorithm="RS256",
                    headers={"kid": self._key_id},
                )
            return self._token

    def submit(self, request: EmailRequest) -> EmailQueueStatus:
        started = perf_counter()
        outcome = "unknown"
        email_id = None
        try:
            if request.expires_at is not None and request.expires_at <= datetime.now(timezone.utc):
                raise EmailSubmissionRejected("Delivery window expired")
            response = self._http_client.post(
                "emails/send",
                json=request.model_dump(mode="json", exclude_none=True),
                headers={"Authorization": f"Bearer {self._service_token()}"},
            )
            if response.status_code == 202:
                status = EmailQueueResponse.model_validate_json(response.content).data
                if status.priority != request.priority:
                    raise EmailSubmissionUnknown("Queue response priority did not match")
                outcome = "queue_accepted"
                email_id = status.email_id
                return status
            if 400 <= response.status_code < 500:
                raise EmailSubmissionRejected(
                    f"Email submission rejected (HTTP {response.status_code})"
                )
            raise EmailSubmissionUnknown(
                f"Email submission outcome unknown (HTTP {response.status_code})"
            )
        except EmailSubmissionRejected:
            outcome = "rejected"
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            outcome = "connection_unavailable"
            raise EmailSubmissionRejected("Email service connection unavailable") from None
        except (httpx.HTTPError, ValidationError):
            raise EmailSubmissionUnknown("Email submission outcome could not be verified") from None
        finally:
            log.info(
                "External email template=%s outcome=%s email_id=%s duration_ms=%.2f",
                request.template_name,
                outcome,
                email_id,
                (perf_counter() - started) * 1000,
            )


_client_lock = Lock()
_client: ExternalEmailClient | None = None


def get_external_email_client() -> ExternalEmailClient:
    global _client
    with _client_lock:
        if _client is None:
            _client = ExternalEmailClient()
        return _client


def start_email_delivery() -> None:
    log.info("Email delivery mode=%s", settings.email_delivery_mode)
    if settings.email_delivery_mode == "external":
        get_external_email_client()


def close_external_email_client() -> None:
    global _client
    with _client_lock:
        if _client is not None:
            _client.close()
            _client = None
