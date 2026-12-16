"""Route DocsBee payment emails without changing provider or consent logic."""

from base64 import b64encode
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import ValidationError

from app.core.config import settings
from app.core.external_email_client import (
    EmailRequest,
    EmailSubmissionRejected,
    PaymentReceiptVariables,
    PaymentReminderVariables,
    ReceiptAttachment,
    get_external_email_client,
)
from app.services import payment_email

PAYMENT_REMINDER_TIMEZONE = timezone(timedelta(hours=5, minutes=30))
MAX_RECEIPT_PDF_BYTES = 256 * 1024


def receipt_email_ready() -> bool:
    if settings.email_delivery_mode == "external":
        return settings.payment_email_enabled
    return payment_email.receipt_email_ready()


def reminder_email_ready() -> bool:
    if settings.email_delivery_mode == "external":
        return settings.payment_reminder_email_enabled
    return payment_email.reminder_email_ready()


def send_receipt_email(
    recipient: str, receipt_number: str, pdf: bytes, *, attempt_id: UUID
) -> None:
    if settings.email_delivery_mode == "internal":
        payment_email.send_receipt_email(recipient, receipt_number, pdf)
        return
    if not receipt_email_ready():
        raise EmailSubmissionRejected("Payment email is disabled")
    if not pdf.startswith(b"%PDF-") or len(pdf) > MAX_RECEIPT_PDF_BYTES:
        raise EmailSubmissionRejected(
            "Payment receipt PDF is invalid or exceeds the email size limit"
        )
    try:
        request = EmailRequest(
            idempotency_key=f"payment-receipt:{attempt_id}",
            recipient=recipient,
            template_name="payment_receipt",
            variables=PaymentReceiptVariables(receipt_number=receipt_number),
            attachment=ReceiptAttachment(
                filename=f"{receipt_number}.pdf", content_base64=b64encode(pdf).decode("ascii")
            ),
        )
    except ValidationError:
        raise EmailSubmissionRejected("Invalid payment receipt email request") from None
    get_external_email_client().submit(request)


def send_payment_reminder(
    recipient: str,
    due_date: date,
    outstanding: str | Decimal,
    stage: Literal["upcoming", "today", "overdue"],
    *,
    organization: str,
    attempt_id: UUID,
    send_day: date,
) -> None:
    if settings.email_delivery_mode == "internal":
        payment_email.send_payment_reminder(
            recipient,
            due_date,
            outstanding,
            stage,
            organization=organization,
        )
        return
    if not reminder_email_ready():
        raise EmailSubmissionRejected("Payment reminder email is disabled")
    organization_name = " ".join(str(organization or "").split())
    if not organization_name:
        raise EmailSubmissionRejected("Organization name is required for payment reminders")
    notice = {
        "upcoming": "This is a reminder of an upcoming payment.",
        "today": "Your payment is due today.",
        "overdue": "Our records show that your payment is past its due date.",
    }[stage]
    details = (
        f"{notice}\n\nOutstanding amount: INR {Decimal(outstanding):,.2f}\nDue date: {due_date:%d %B %Y}"
        f"\n\nPlease contact {organization_name} for payment instructions or to stop receiving "
        "payment reminders. If you have already paid, please disregard this reminder."
    )
    # Manual and scheduled reminders share the same persisted attempt and send day.
    expires_at = datetime.combine(send_day + timedelta(days=1), time.min, PAYMENT_REMINDER_TIMEZONE)
    try:
        request = EmailRequest(
            idempotency_key=f"payment-reminder:{attempt_id}",
            recipient=recipient,
            template_name="payment_reminder",
            variables=PaymentReminderVariables(details=details),
            expires_at=expires_at,
        )
    except ValidationError:
        raise EmailSubmissionRejected("Invalid payment reminder email request") from None
    get_external_email_client().submit(request)
