from app.models.employee_audit import EmployeeAudit
from app.models.client_file import ClientFile
from app.models.client import Client, ClientAssignment, ClientCase
from app.models.document import Document, DocumentShare
from app.models.document_format_version import DocumentFormatVersion
from app.models.google_drive import AudioRecording, GoogleDriveConnection, GoogleOAuthState
from app.models.user_preferences import UserPreferences
from app.models.user_settings import UserSettings

__all__ = [
    "ClientFile",
    "Client", "ClientAssignment", "ClientCase",
    "Document", "DocumentShare", "DocumentFormatVersion", "AudioRecording", "GoogleDriveConnection",
    "GoogleOAuthState", "UserPreferences", "UserSettings",
]

from app.models.payment import FeeAgreement, CaseHearing, PaymentInstallment, ClientExpense, PaymentTransaction, PaymentAllocation

from app.models.payment_credit import PaymentCreditEvent

from app.models.payment_adjustment import PaymentAdjustment

from app.models.payment_receipt import PaymentReceipt

from app.models.receipt_email import ReceiptEmailAttempt

from app.models.payment_notification import PaymentNotification

from app.models.payment_reminder_settings import PaymentReminderSettings

from app.models.reminder_consent import ReminderConsent

from app.models.reminder_delivery import ReminderDelivery

from app.models.legal_template import LegalTemplate, LegalTemplateVersion, CaseTemplateDetail, TemplateDriveCleanupJob

__all__ += ["LegalTemplate", "LegalTemplateVersion", "CaseTemplateDetail", "TemplateDriveCleanupJob"]


# Existing SQL-managed table from migration 0017. Register metadata only;
# assignment enforcement remains in the PostgreSQL triggers.
from sqlalchemy import Boolean, Column, DateTime, String, Table, false
from sqlalchemy.dialects.postgresql import UUID
from app.db.base import Base

employee_assignment_guards = Table(
    "employee_assignment_guards",
    Base.metadata,
    Column("account_id", UUID(as_uuid=True), primary_key=True),
    Column("user_id", UUID(as_uuid=True), primary_key=True),
    Column("blocked", Boolean, nullable=False, server_default=false()),
)

gemini_call_state = Table(
    "gemini_call_state",
    Base.metadata,
    Column("scope", String(80), primary_key=True),
    Column("target", String(80), primary_key=True),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column("blocked_until", DateTime(timezone=True)),
    Column("classification", String(20)),
    Column("retry_known", Boolean, nullable=False, server_default=false()),
    Column("lease_token", UUID(as_uuid=True)),
    Column("lease_until", DateTime(timezone=True)),
)
