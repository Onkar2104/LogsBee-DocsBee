"""Verify payment email routing and stable event payloads without sending mail."""

from base64 import b64decode
from datetime import date, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.external_email_client import EmailSubmissionUnknown
from app.services import email_delivery_router as router


def test_internal_receipt_uses_existing_provider(monkeypatch):
    send = Mock()
    monkeypatch.setattr(settings, "email_delivery_mode", "internal")
    monkeypatch.setattr(router.payment_email, "send_receipt_email", send)
    router.send_receipt_email("recipient@example.com", "RECEIPT-001", b"pdf", attempt_id=uuid4())
    send.assert_called_once_with("recipient@example.com", "RECEIPT-001", b"pdf")


def test_external_receipt_keeps_original_pdf_without_internal_fallback(monkeypatch):
    monkeypatch.setattr(settings, "email_delivery_mode", "external")
    monkeypatch.setattr(settings, "payment_email_enabled", True)
    internal_send = Mock()
    monkeypatch.setattr(router.payment_email, "send_receipt_email", internal_send)
    client = Mock()
    client.submit.side_effect = EmailSubmissionUnknown("Unverified acceptance")
    monkeypatch.setattr(router, "get_external_email_client", lambda: client)
    pdf = b"%PDF-1.4\nsynthetic receipt"
    attempt_id = uuid4()
    with pytest.raises(EmailSubmissionUnknown):
        router.send_receipt_email(
            "recipient@example.com", "RECEIPT-001", pdf, attempt_id=attempt_id
        )
    request = client.submit.call_args.args[0]
    assert request.idempotency_key == f"payment-receipt:{attempt_id}"
    assert request.attachment.filename == "RECEIPT-001.pdf"
    assert b64decode(request.attachment.content_base64) == pdf
    internal_send.assert_not_called()


def test_external_reminder_keeps_its_ledger_key_and_send_day(monkeypatch):
    monkeypatch.setattr(settings, "email_delivery_mode", "external")
    monkeypatch.setattr(settings, "payment_reminder_email_enabled", True)
    client = Mock()
    monkeypatch.setattr(router, "get_external_email_client", lambda: client)
    attempt_id = uuid4()
    send_day = date.today() + timedelta(days=1)
    for _ in range(2):
        router.send_payment_reminder(
            "recipient@example.com",
            send_day,
            "1500.75",
            "today",
            organization="Example Organization",
            attempt_id=attempt_id,
            send_day=send_day,
        )
    first, second = (call.args[0] for call in client.submit.call_args_list)
    assert first == second
    assert first.idempotency_key == f"payment-reminder:{attempt_id}"
    assert first.expires_at == datetime.combine(
        send_day + timedelta(days=1), datetime.min.time(), router.PAYMENT_REMINDER_TIMEZONE
    )
    assert "INR 1,500.75" in first.variables.details
