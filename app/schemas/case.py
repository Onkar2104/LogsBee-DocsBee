from app.schemas.payment import InitialPaymentDetails
from app.schemas.validation import field_issue
from pydantic_core import PydanticCustomError
import uuid
from fastapi import HTTPException
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from app.schemas.client import ClientPagination
from app.schemas.legal_template import InputValue, TemplatePreviewRequest
from app.services.legal_template_languages import normalize_language

CaseStatus = Literal["pending", "active", "on_hold", "closed"]
CaseOutcome = Literal["pending", "won", "lost", "partial", "settled", "withdrawn", "dismissed"]


def validate_dates(filing, hearing):
    if filing and hearing and hearing < filing:
        raise ValueError("Next hearing date cannot precede filing date.")


class CaseFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("case_title", "case_type", "status", check_fields=False)
    @classmethod
    def required(cls, value):
        if value is None or not value.strip():
            raise PydanticCustomError("blank_required", "This field is required.")
        return value

    @field_validator("case_number", "court_name", "description", check_fields=False)
    @classmethod
    def optional_text(cls, value):
        return value or None


class CaseCreate(CaseFields):
    payment_details: InitialPaymentDetails | None = None
    legal_category: str | None = Field(default=None, max_length=100)
    case_title: str = Field(min_length=1, max_length=255)
    case_type: str = Field(min_length=1, max_length=100)
    case_number: str | None = Field(default=None, max_length=100)
    court_name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=20000)
    status: CaseStatus = "pending"
    filing_date: date | None = None
    next_hearing_date: date | None = None

    @model_validator(mode="after")
    def check_dates(self):
        if self.filing_date and self.next_hearing_date and self.next_hearing_date < self.filing_date:
            field_issue(self, "next_hearing_date", "date_order", "Next hearing date cannot precede filing date.")
        return self


class CaseTemplateSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template_id: uuid.UUID | None = None
    version_id: uuid.UUID | None = None
    document_language: str = Field(default="en", min_length=2, max_length=35)
    values: dict[str, InputValue] = Field(default_factory=dict, max_length=200)
    mode: Literal["draft", "finalize"] = "draft"

    @field_validator("document_language")
    @classmethod
    def language(cls, value):
        return normalize_language(value)

    @field_validator("values")
    @classmethod
    def limit_values(cls, values):
        return TemplatePreviewRequest.limit_values(values)

    @model_validator(mode="after")
    def check_selection(self):
        if self.version_id is not None and self.template_id is None:
            field_issue(self, "template_id", "template_id_required", "Template ID is required when selecting a version.")
        return self


class CaseDraftSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1, max_length=300000)
    document_language: str = Field(default="en", min_length=2, max_length=35)
    formatted_content: str | None = Field(default=None, max_length=300000)
    formatted_verified: bool = False

    @field_validator("document_language")
    @classmethod
    def language(cls, value):
        return normalize_language(value)

    @field_validator("content", "formatted_content")
    @classmethod
    def require_safe_text(cls, value):
        if value is None:
            return None
        from app.services.document_formatting_service import sanitize_editor_html
        try:
            html, plain = sanitize_editor_html(value)
        except HTTPException as exc:
            raise PydanticCustomError("draft_content_invalid", "Draft content is empty or invalid.") from exc
        if not plain.translate({0x200B: None, 0xFEFF: None, 0x2060: None}).strip():
            raise PydanticCustomError("blank_required", "Draft content is required.")
        return html

    @model_validator(mode="after")
    def require_verification(self):
        if self.formatted_content is not None and not self.formatted_verified:
            field_issue(self, "formatted_verified", "draft_verification_required", "Verify formatted draft content before creating the case.")
        if self.formatted_verified and self.formatted_content is None:
            field_issue(self, "formatted_content", "draft_verification_without_content", "No formatted draft content was provided.")
        return self


class CaseDraftFormatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1, max_length=300000)


class CaseDraftFormatResponse(BaseModel):
    content_html: str


class CaseCreationRequest(CaseCreate):
    """Extended API contract; convert to CaseCreate before legacy ORM writes."""
    template: CaseTemplateSelection | None = None
    draft: CaseDraftSelection | None = None
    initial_lawyer_ids: list[uuid.UUID] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def check_template_options(self):
        if self.template is not None and self.draft is not None:
            field_issue(self, "template", "template_or_draft", "Select either a template or a draft, not both.")
        if self.template is not None and not self.legal_category:
            field_issue(self, "legal_category", "template_category_required", "Legal category is required for template-based creation.")
        if len(set(self.initial_lawyer_ids)) != len(self.initial_lawyer_ids):
            field_issue(self, "initial_lawyer_ids", "duplicate_lawyers", "Duplicate lawyer assignments are not allowed.")
        return self

    def legacy_case_data(self) -> CaseCreate:
        return CaseCreate.model_validate(self.model_dump(
            exclude={"template", "draft", "initial_lawyer_ids"}))


class CaseUpdate(CaseFields):
    legal_category: str | None = Field(default=None, max_length=100)
    case_title: str | None = Field(default=None, min_length=1, max_length=255)
    case_type: str | None = Field(default=None, min_length=1, max_length=100)
    case_number: str | None = Field(default=None, max_length=100)
    court_name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=20000)
    status: CaseStatus | None = None
    filing_date: date | None = None
    next_hearing_date: date | None = None


class CaseOutcomeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    outcome: CaseOutcome
    outcome_date: date | None = None
    outcome_remarks: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def validate_outcome(self):
        if (self.outcome == "pending") != (self.outcome_date is None):
            field_issue(self, "outcome_date", "outcome_date_required", "Decision date is required for non-pending outcomes only.")
        if self.outcome_date and self.outcome_date > date.today():
            field_issue(self, "outcome_date", "outcome_future_date", "Decision date cannot be in the future.")
        return self


class CasePerformanceResponse(BaseModel):
    total: int
    won: int
    lost: int
    other: int
    success_rate: float


class CaseResponse(BaseModel):
    legal_category: str | None = None
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    account_id: uuid.UUID
    client_id: uuid.UUID
    case_title: str
    case_type: str
    case_number: str | None
    court_name: str | None
    description: str | None
    status: CaseStatus
    outcome: CaseOutcome = "pending"
    outcome_date: date | None = None
    outcome_remarks: str | None = None
    outcome_updated_by: uuid.UUID | None = None
    outcome_updated_at: datetime | None = None
    filing_date: date | None
    next_hearing_date: date | None
    created_by: uuid.UUID
    updated_by: uuid.UUID | None
    is_archived: bool
    archived_at: datetime | None
    archived_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


    primary_template_version_id: uuid.UUID | None = None
    template_completion_status: Literal["not_applicable", "draft", "finalized"] = "not_applicable"
    document_language: str | None = None
    finalized_at: datetime | None = None
    finalized_by: uuid.UUID | None = None


class CaseCreationResponse(CaseResponse):
    primary_document_id: uuid.UUID | None = None
    draft_document_id: uuid.UUID | None = None
    draft_version_id: uuid.UUID | None = None


class CaseListResponse(BaseModel):
    items: list[CaseResponse]
    pagination: ClientPagination

