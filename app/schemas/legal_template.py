"""API contracts for legal templates; authorization belongs to the service layer."""
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, field_validator, model_validator

from app.schemas.client import ClientPagination
from app.schemas.legal_template_fields import TemplateField, TemplateFieldInsertion, TemplateFieldSchema
from app.services.legal_template_languages import normalize_language
from app.services.legal_template_placeholders import validate_placeholders

TemplateKind = Literal["primary", "supporting"]
TemplateScope = Literal["system", "custom"]
TemplateStatus = Literal["draft", "in_review", "published", "archived"]
ReviewStatus = Literal["draft", "pending_review", "approved"]
Identifier = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")]
Language = Annotated[str, Field(min_length=2, max_length=35)]
InputValue = StrictStr | StrictBool | StrictInt | StrictFloat | None


class TemplateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TemplateVersionCreate(TemplateRequest):
    language_code: Language = "en"
    content_html: str = Field(min_length=1, max_length=200000)
    field_schema: TemplateFieldSchema

    @field_validator("language_code")
    @classmethod
    def language(cls, value):
        return normalize_language(value)

    @model_validator(mode="after")
    def check_content(self):
        validate_placeholders(self.content_html, self.field_schema.model_dump(mode="json"))
        return self


class TemplateCreate(TemplateRequest):
    name: str = Field(min_length=1, max_length=255)
    template_kind: TemplateKind
    jurisdiction: Literal["IN"] = "IN"
    legal_category: Identifier
    case_type: Identifier
    document_type: Identifier
    version: TemplateVersionCreate

    @field_validator("name")
    @classmethod
    def name_required(cls, value):
        if not value.strip():
            raise ValueError("Template name is required")
        return value.strip()


class TemplateUpdate(TemplateRequest):
    name: str = Field(min_length=1, max_length=255)

    @field_validator("name")
    @classmethod
    def name_required(cls, value):
        return TemplateCreate.name_required(value)


class TemplateReviewRequest(TemplateRequest):
    approved: StrictBool
    notes: str = Field(default="", max_length=10000)

    @model_validator(mode="after")
    def check_notes(self):
        if not self.approved and not self.notes.strip():
            raise ValueError("Rejection requires review notes")
        return self


class TemplatePreviewRequest(TemplateRequest):
    version_id: UUID
    client_id: UUID | None = None
    case_id: UUID | None = None
    values: dict[str, InputValue] = Field(default_factory=dict, max_length=200)

    @field_validator("values")
    @classmethod
    def limit_values(cls, values):
        if any(len(key) > 150 or (isinstance(value, str) and len(value) > 20000)
               for key, value in values.items()):
            raise ValueError("Preview input exceeds supported length")
        return values


class TemplateTranslationRequest(TemplateRequest):
    source_version_id: UUID
    language_code: Language

    @field_validator("language_code")
    @classmethod
    def language(cls, value):
        return normalize_language(value)


class TemplateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    template_key: str
    template_scope: TemplateScope
    template_kind: TemplateKind
    jurisdiction: Literal["IN"]
    legal_category: str
    case_type: str
    document_type: str
    status: TemplateStatus
    created_at: datetime
    updated_at: datetime


class TemplateWorkspaceSave(TemplateRequest):
    version_id: UUID | None = None
    language_code: Language = "en"
    original_content_html: str = Field(min_length=1, max_length=200000)
    formatted_content_html: str | None = Field(default=None, min_length=1, max_length=200000)
    active_content_variant: Literal["original", "formatted"] = "original"
    field_schema: TemplateFieldSchema | None = None
    confirm_no_fields: StrictBool = False

    @field_validator("language_code")
    @classmethod
    def language(cls, value):
        return normalize_language(value)

    @model_validator(mode="after")
    def check_field_confirmation(self):
        if self.field_schema is None and self.confirm_no_fields:
            raise ValueError("No-fields confirmation requires a field schema.")
        if self.field_schema is not None:
            if not self.field_schema.fields and not self.confirm_no_fields:
                raise ValueError("Explicit no-fields confirmation is required.")
            if self.field_schema.fields and self.confirm_no_fields:
                raise ValueError("No-fields confirmation cannot include configured fields.")
        return self


class WorkspaceFieldDetectionRequest(TemplateRequest):
    version_id: UUID
    language_code: Language = "en"
    source_html: str = Field(min_length=1, max_length=200000)

    @field_validator("language_code")
    @classmethod
    def language(cls, value):
        return normalize_language(value)


class WorkspaceFieldConfirmationRequest(TemplateRequest):
    version_id: UUID
    source_html: str = Field(min_length=1, max_length=200000)
    source_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    field_schema: TemplateFieldSchema
    insertions: list[TemplateFieldInsertion] = Field(default_factory=list, max_length=1000)
    confirm_no_fields: bool = False

    @model_validator(mode="after")
    def check_confirmation(self):
        if not self.field_schema.fields and not self.confirm_no_fields:
            raise ValueError("Explicit no-fields confirmation is required.")
        if self.field_schema.fields and self.confirm_no_fields:
            raise ValueError("No-fields confirmation cannot include fields.")
        if bool(self.field_schema.fields) != bool(self.insertions):
            raise ValueError("Every configured field must have an insertion.")
        return self

class TemplateFormatRequest(TemplateRequest):
    original_content_html: str = Field(min_length=1, max_length=200000)
    formatting_method: Literal["ai"] = "ai"


class TemplateFormatResponse(BaseModel):
    formatted_content_html: str
    formatting_method: Literal["ai"] = "ai"


class TemplateWorkspaceResult(BaseModel):
    version_id: UUID
    analysis_status: Literal["pending", "completed", "failed"]
    activated: bool


class TemplateVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    template_id: UUID
    version_number: int
    language_code: str
    content_html: str
    field_schema: TemplateFieldSchema
    review_status: ReviewStatus
    reviewed_by: UUID | None = None
    reviewed_at: datetime | None = None
    published_at: datetime | None = None
    original_content_html: str | None = None
    formatted_content_html: str | None = None
    active_content_variant: Literal["original", "formatted"] = "original"
    analysis_status: Literal["pending", "completed", "failed"] = "pending"
    activated_at: datetime | None = None
    analyzed_at: datetime | None = None
    storage_status: str | None = None
    retention_expires_at: datetime | None = None
    fallback_created_at: datetime | None = None
    content_expired_at: datetime | None = None
    created_at: datetime


class TemplateVersionMetadataResponse(BaseModel):
    """Version history fields that do not require retrieving stored content."""
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    template_id: UUID
    version_number: int
    language_code: str
    field_schema: TemplateFieldSchema
    review_status: ReviewStatus
    reviewed_by: UUID | None = None
    reviewed_at: datetime | None = None
    published_at: datetime | None = None
    active_content_variant: Literal["original", "formatted"] = "original"
    analysis_status: Literal["pending", "completed", "failed"] = "pending"
    activated_at: datetime | None = None
    analyzed_at: datetime | None = None
    storage_status: str | None = None
    retention_expires_at: datetime | None = None
    fallback_created_at: datetime | None = None
    content_expired_at: datetime | None = None
    created_at: datetime


class TemplateListResponse(BaseModel):
    items: list[TemplateResponse]
    pagination: ClientPagination


class TemplateVersionListResponse(BaseModel):
    items: list[TemplateVersionMetadataResponse]
    latest_usable_versions: dict[str, int] = Field(default_factory=dict)
    pagination: ClientPagination


class TemplateSelectionResponse(BaseModel):
    template: TemplateResponse
    version: TemplateVersionResponse


class TemplatePreviewResponse(BaseModel):
    field_schema: TemplateFieldSchema | None = None
    content_html: str | None = None
    errors: dict[str, str] = Field(default_factory=dict)
    missing_required: list[str] = Field(default_factory=list)
    ready_to_finalize: bool = False
    available_fields: list[TemplateField] = Field(default_factory=list)
    missing_required_fields: list[TemplateField] = Field(default_factory=list)
    missing_optional_fields: list[TemplateField] = Field(default_factory=list)
    total_fields: int = 0
    available_count: int = 0
    missing_required_count: int = 0
    missing_optional_count: int = 0
    required_fields_present: bool = False
    values: dict[str, InputValue] = Field(default_factory=dict)
