"""OpenAPI-only contracts for dictionary responses. They never filter runtime data."""
from datetime import date, datetime
from typing import Annotated, Any, Generic, Literal, TypeVar
from uuid import UUID

from pydantic import BaseModel, Field
from app.schemas.client import ClientPagination
from app.schemas.document import LinkedDocumentResponse
from app.schemas.legal_template import InputValue, TemplatePreviewResponse
from app.schemas.legal_template_fields import TemplateField

Money = Annotated[str, Field(description="Decimal monetary amount serialized as a string (INR).", examples=["1500.00"])]
T = TypeVar("T")

class ShortPagination(BaseModel):
    page: int
    total_pages: int
    has_next: bool

class NextPagination(BaseModel):
    page: int
    has_next: bool

class RetentionPagination(BaseModel):
    page: int
    page_size: int
    total_records: int
    has_next: bool
    has_previous: bool

class Page(BaseModel, Generic[T]):
    items: list[T]
    pagination: ClientPagination

class ShortPage(BaseModel, Generic[T]):
    items: list[T]
    pagination: ShortPagination

class NextPage(BaseModel, Generic[T]):
    items: list[T]
    pagination: NextPagination


class Message(BaseModel):
    message: str

class MessageId(BaseModel):
    message: str
    id: UUID

class TrashMessage(BaseModel):
    message: str
    restore_days: int

class Updated(BaseModel):
    updated: int

class Created(BaseModel):
    created: int

class ReadNotice(BaseModel):
    id: UUID
    read: bool

class IdLabel(BaseModel):
    id: str
    label: str

class LegalCategory(IdLabel):
    document_types: list[IdLabel]

class LegalCatalog(BaseModel):
    jurisdictions: list[IdLabel]
    categories: list[LegalCategory]

class DraftQuestion(BaseModel):
    field: str
    importance: str
    question: str
    reason: str

class DraftPreflight(BaseModel):
    document_type: str
    status: str
    can_generate: bool
    missing_information: list[DraftQuestion]
    notice: str

class StorageStatus(BaseModel):
    storage_status: str
    fallback_created_at: datetime | None
    content_expired_at: datetime | None
    retention_expires_at: datetime | None

class FormatResult(BaseModel):
    id: None
    content_json: dict[str, Any]
    content_html: str
    legal_metadata: dict[str, Any]
    backup_status: str

class VersionCreated(BaseModel):
    id: UUID
    version_number: int
    content_json: dict[str, Any] | None
    content_html: str | None
    legal_metadata: dict[str, Any] | None
    backup_status: str
    created_at: datetime

class VersionUpdated(VersionCreated):
    updated_at: datetime

class VersionDetail(VersionUpdated):
    storage_status: str
    fallback_created_at: datetime | None
    content_expired_at: datetime | None
    retention_expires_at: datetime | None

class VersionMetadata(StorageStatus):
    id: UUID
    version_number: int
    version_source: str
    backup_status: str
    created_at: datetime
    updated_at: datetime

class VersionList(BaseModel):
    active_version_id: UUID | None
    items: list[VersionMetadata]

class VersionBackup(BaseModel):
    backup_status: str
    drive_web_view_link: str | None

class ActiveVersion(BaseModel):
    active_version_id: UUID
    version_number: int

class VersionTrashed(BaseModel):
    message: str
    active_version_id: UUID | None

class DocumentListItem(StorageStatus):
    id: UUID
    title: str
    content: str
    formatting_mode: str
    jurisdiction: str | None
    legal_category: str | None
    document_type: str | None
    backup_status: str
    drive_web_view_link: str | None
    audio_backup_status: str
    owner_user_id: UUID
    account_id: UUID
    created_at: datetime
    updated_at: datetime
    updated_by: UUID | None
    shared_by_user_id: UUID | None
    shared_by_name: str | None
    source_type: str
    is_primary_case_document: bool
    document_language: str | None
    can_delete: bool
    client_id: UUID | None = None
    case_id: UUID | None = None
    case_title: str | None = None
    client_name: str | None = None

class DocumentFilters(BaseModel):
    legal_categories: list[str]
    document_types: list[str]

class DocumentPage(BaseModel):
    items: list[DocumentListItem]
    filters: DocumentFilters
    pagination: ClientPagination

class UnassociatedDocument(BaseModel):
    id: UUID
    title: str
    updated_at: datetime

class DocumentTrashItem(BaseModel):
    id: UUID
    title: str
    owner_user_id: UUID
    deleted_at: datetime | None
    deleted_by: UUID | None
    drive_cleanup_pending: bool
    expires_at: datetime | None
    days_remaining: int
    created_at: datetime
    updated_at: datetime

class DeletedVersion(BaseModel):
    id: UUID
    version_number: int
    deleted_at: datetime | None
    created_at: datetime

class AllDeletedVersion(BaseModel):
    id: UUID
    document_id: UUID
    document_title: str
    version_number: int
    deleted_at: datetime | None
    expires_at: datetime | None
    days_remaining: int
    drive_cleanup_pending: bool

class DeletedVersions(BaseModel):
    items: list[DeletedVersion]

class AllDeletedVersions(BaseModel):
    items: list[AllDeletedVersion]

class SharingSummary(BaseModel):
    shared_by_me_count: int

class DocumentBackup(BaseModel):
    backed_up: bool
    backup_status: str
    audio_backup_status: str
    audio_backed_up: int
    audio_pending: int

class ClientSummary(BaseModel):
    total_cases: int | None
    active_cases: int | None
    documents: int | None

class CaseLawyer(BaseModel):
    id: UUID
    user_id: UUID
    case_id: UUID
    case_title: str
    is_archived: bool

class CaseAssignment(BaseModel):
    user_id: UUID
    assigned_at: datetime

class TemplatePrepared(BaseModel):
    template_id: UUID
    version_id: UUID
    status: Literal["ready", "completed"]
    requires_review: bool

class CasePreview(TemplatePreviewResponse):
    template_id: UUID
    version_id: UUID
    document_language: str
    profile_updates: dict[str, str]

class CaseTemplateState(BaseModel):
    content_html: str | None
    errors: dict[str, str]
    missing_required: list[str]
    ready_to_finalize: bool
    available_fields: list[TemplateField]
    missing_required_fields: list[TemplateField]
    missing_optional_fields: list[TemplateField]
    total_fields: int
    available_count: int
    missing_required_count: int
    missing_optional_count: int
    required_fields_present: bool
    values: dict[str, InputValue]
    refresh_token: str
    case_id: UUID
    primary_document_id: UUID
    template_completion_status: str
    refresh_required: bool
    manual_edits_detected: bool

class CaseTemplateCompleted(CaseTemplateState):
    preserved_version_id: UUID | None

class TemplateCleanup(BaseModel):
    status: str
    error_code: str | None
    can_restore: bool
    can_retry: bool

class TemplateTrashItem(BaseModel):
    id: UUID
    template_id: UUID
    name: str
    kind: Literal["template", "version"]
    version_number: str | None
    language_code: str | None
    deleted_at: datetime
    cleanup: TemplateCleanup | None
    deletion_blockers: list[str]
    content_expired: bool
    can_restore: bool

class CleanupQueued(BaseModel):
    status: Literal["queued"]

class SupportingFile(BaseModel):
    id: UUID
    client_id: UUID
    case_id: UUID | None
    filename: str
    category: str
    mime_type: str
    file_size: int
    created_at: datetime
    is_archived: bool
    backup_status: str

class Preferences(BaseModel):
    default_language: str
    transcription_language: str
    automatic_backup_enabled: bool
    jurisdiction_country: str
    transcription_provider: str

class EmployeePreferences(BaseModel):
    default_language: str
    automatic_backup_enabled: bool

class Workload(BaseModel):
    assigned_clients: int
    assigned_cases: int
    documents: int

class TransferResult(BaseModel):
    transferred_clients: int
    transferred_cases: int
    remaining: Workload

class EmployeeActivity(BaseModel):
    id: UUID
    actor_id: UUID
    employee_id: UUID
    action: str
    details: dict[str, Any]
    created_at: datetime

class DeletionReadiness(BaseModel):
    workload: Workload
    prerequisites_met: bool
    deletion_enabled: bool
    blockers: list[str]

class PrepareDeletion(BaseModel):
    assignments_blocked: bool
    workload: Workload
    reassignment_required: bool
    deletion_enabled: bool

class DeletionAuthorization(BaseModel):
    account_id: UUID
    employee_id: UUID
    actor_id: UUID
    assignments_blocked: bool
    assigned_clients: int
    assigned_cases: int

class RecoverAssignments(BaseModel):
    assignments_blocked: bool
    changed: bool

class FeeCreated(BaseModel):
    id: UUID
    agreed_amount: Money

class PaymentRecorded(BaseModel):
    id: UUID
    amount: Money

class PaymentSummary(BaseModel):
    currency: Literal["INR"]
    total_fees: Money
    net_adjustments: Money
    allocated_paid: Money
    outstanding_fees: Money
    overdue_fees: Money
    overdue_expenses: Money | None = None
    total_overdue: Money | None = None
    billable_expenses: Money | None = None
    nonbillable_expenses: Money | None = None
    expense_paid: Money | None = None
    outstanding_expenses: Money | None = None
    total_outstanding: Money
    total_received: Money
    unallocated_credit: Money | None = None
    total: Money

class PaymentHistoryItem(BaseModel):
    id: UUID
    client_id: UUID
    client_name: str | None
    amount: Money
    available_credit: Money
    payment_date: date
    payment_method: str
    transaction_reference: str | None
    reversed_at: datetime | None
    reversed_by: UUID | None
    reversal_reason: str | None

class Hearing(BaseModel):
    id: UUID
    case_id: UUID
    hearing_date: date
    status: str
    notes: str | None

class Confirmed(BaseModel):
    confirmed: bool

class Expense(BaseModel):
    id: UUID
    client_id: UUID
    case_id: UUID | None
    category: str
    description: str
    amount: Money
    expense_date: date
    due_date: date | None
    is_billable: bool

class Reversal(BaseModel):
    id: UUID
    reversed_at: datetime
    reversed_by: UUID
    reversal_reason: str

class CreditAllocated(BaseModel):
    transaction_id: UUID
    allocated_amount: Money
    remaining_credit: Money

class FeeAdjusted(BaseModel):
    id: UUID
    previous_total: Money
    adjusted_total: Money
    outstanding: Money

class FeeAdjustment(BaseModel):
    id: UUID
    amount: Money
    percentage_value: str | None = None
    percentage_base: Money | None = None
    reason: str
    actor_id: UUID
    created_at: datetime

class PaymentTarget(BaseModel):
    id: UUID
    case_id: UUID | None
    title: str
    schedule: str | None
    amount: Money
    paid: Money
    outstanding: Money

class Collection(BaseModel):
    month: str
    received: Money

class Collections(BaseModel):
    currency: Literal["INR"]
    items: list[Collection]

class ClientBalance(PaymentSummary):
    client_id: UUID
    name: str

class DueItem(BaseModel):
    id: UUID
    client_id: UUID
    case_id: UUID | None
    title: str
    kind: Literal["installment", "expense"]
    due_date: date
    amount: Money
    paid: Money
    outstanding: Money

class DueReport(BaseModel):
    as_of: date
    currency: Literal["INR"]
    total_outstanding: Money
    items: list[DueItem]
    pagination: ClientPagination

class ReceiptIssued(BaseModel):
    id: UUID
    receipt_number: str
    issued_at: datetime

class ReceiptAllocation(BaseModel):
    type: Literal["fee", "expense"]
    title: str
    case_id: UUID | None
    amount: Money


class ReceiptSnapshot(BaseModel):
    organization: str
    client_name: str
    payment_date: date
    amount: Money
    currency: Literal["INR"]
    method: str
    reference: str | None
    allocations: list[ReceiptAllocation]
    unallocated_amount: Money
    outstanding_at_issue: Money
    issued_at: datetime

class Receipt(BaseModel):
    id: UUID
    receipt_number: str
    snapshot: ReceiptSnapshot
    reversed_at: datetime | None

class NotificationRefresh(BaseModel):
    created: int
    unread: int

class PaymentNoticePayload(DueItem):
    stage: Literal["overdue", "today", "upcoming"]


class PaymentNotification(BaseModel):
    id: UUID
    payload: PaymentNoticePayload
    created_at: datetime
    read_at: datetime | None

class PaymentNotices(BaseModel):
    items: list[PaymentNotification]
    unread: int
    pagination: ShortPagination

class ProviderReadiness(BaseModel):
    email: bool
    whatsapp: bool

class ReminderSettings(BaseModel):
    dashboard_enabled: bool
    email_enabled: bool
    whatsapp_enabled: bool
    day_offsets: list[int]
    send_time: str
    timezone: str
    provider_ready: ProviderReadiness
    external_delivery_ready: bool

class ConsentState(BaseModel):
    default_enabled: bool = False
    channel: str
    recipient: str | None
    granted: bool
    recorded_at: datetime | None
    contact_changed: bool

class ConsentChannels(BaseModel):
    channels: list[ConsentState]

class ConsentHistory(BaseModel):
    id: UUID
    channel: str
    granted: bool
    recipient: str | None
    evidence: str
    actor_id: UUID
    created_at: datetime

class ReminderPreview(BaseModel):
    sender_name: str
    subject: str
    text: str
    html: str
    recipient: str
    existing_status: str | None

class ReminderAttempt(BaseModel):
    id: UUID
    status: str

class ReminderHistory(BaseModel):
    id: UUID
    client_id: UUID
    recipient: str
    channel: str
    status: str
    created_at: datetime

class DriveConnect(BaseModel):
    authorization_url: str

class DriveStatus(BaseModel):
    connected: bool
    google_email: str | None
    reauth_required: bool = False

class RetentionNotice(BaseModel):
    id: UUID
    resource_type: str
    resource_id: UUID
    threshold: int
    expires_at: datetime
    created_at: datetime
    read_at: datetime | None

class RetentionNotices(BaseModel):
    items: list[RetentionNotice]
    unread: int
    pagination: RetentionPagination

class RecordingBackup(BaseModel):
    backup_status: str
    transcript_backup_status: str | None
    message: str

class BackupItem(BaseModel):
    id: UUID
    type: Literal["document", "audio"]
    status: str
    progress: int
    details: DocumentBackup | RecordingBackup | None = None
    error: Any = None

class CanonicalBackup(BaseModel):
    backed_up: int
    failed: int
    total: int
    transcripts_backed_up: int
    transcripts_failed: int

class BackupPending(BaseModel):
    canonical: CanonicalBackup
    total: int
    backed_up: int
    failed: int
    items: list[BackupItem]

class RecordingTranscript(BaseModel):
    transcript: str | None
    transcript_backup_status: str

class TranscriptBackup(BaseModel):
    transcript_backup_status: str

class Recording(RecordingTranscript):
    id: UUID
    file_name: str
    mime_type: str
    file_size: int
    duration_seconds: float | None
    language: str | None
    transcript_available: bool
    transcript_unavailable: bool
    transcript_fallback_created_at: datetime | None
    transcript_expired_at: datetime | None
    fallback_created_at: datetime | None
    content_expired_at: datetime | None
    backup_status: str
    document_id: UUID | None
    created_at: datetime

class RecordingTrash(BaseModel):
    id: UUID
    file_name: str
    file_size: int
    mime_type: str
    document_id: UUID | None
    deleted_at: datetime | None
    drive_cleanup_pending: bool
    expires_at: datetime | None
    days_remaining: int

class RecordingSavedLocally(BaseModel):
    id: UUID
    file_name: str
    backup_status: str


class RecordingSaved(BaseModel):
    id: UUID
    file_name: str
    drive_file_id: str | None
    backup_status: str
    transcript_backup_status: str | None

class RecordingUpload(BaseModel):
    saved: bool
    recording: RecordingSaved | RecordingSavedLocally
    backup_status: str

class TranscriptionSegment(BaseModel):
    start: float
    end: float
    text: str

class Transcription(BaseModel):
    text: str
    language: str
    language_probability: float | None
    duration: float
    segments: list[TranscriptionSegment]
    transcription_provider: str

class HealthStatus(BaseModel):
    status: Literal["ok"]
    service: str

class ReadyStatus(BaseModel):
    status: Literal["ready"]
    database: Literal["connected"]

class NotReadyDetail(BaseModel):
    status: Literal["not_ready"]
    database: Literal["unavailable"]

class NotReadyError(BaseModel):
    detail: NotReadyDetail

class RootResponse(BaseModel):
    message: str
    docs: str
