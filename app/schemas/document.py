import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import PydanticCustomError


class DocumentMetadata(BaseModel):
    formatting_mode: Literal["general", "legal"] = "general"
    jurisdiction: str | None = None
    legal_category: str | None = None
    document_type: str | None = None


def required_title(value: str | None):
    if value is None or not value.strip():
        raise PydanticCustomError("blank_required", "Document title is required")
    return value


class DocumentCreate(DocumentMetadata):
    create_case: bool = False
    client_id: uuid.UUID | None = None
    case_id: uuid.UUID | None = None
    title: str = Field(min_length=1, max_length=255)
    _title_required = field_validator("title")(required_title)
    content: str = ""


class DocumentUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    @field_validator("title")
    @classmethod
    def validate_title(cls, value):
        return required_title(value) if value is not None else None

    content: str | None = None
    formatting_mode: Literal["general", "legal"] | None = None
    jurisdiction: str | None = None
    legal_category: str | None = None
    document_type: str | None = None


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    content: str
    formatting_mode: str = "general"
    jurisdiction: str | None = None
    legal_category: str | None = None
    document_type: str | None = None
    owner_user_id: uuid.UUID
    account_id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    updated_by: uuid.UUID | None = None
    backup_status: str = "not_backed_up"
    storage_status: str | None = None
    fallback_created_at: datetime | None = None
    content_expired_at: datetime | None = None
    retention_expires_at: datetime | None = None
    drive_web_view_link: str | None = None
    audio_backup_status: str = "backed_up"
    shared_by_user_id: uuid.UUID | None = None
    shared_by_name: str | None = None
    can_edit: bool = False
    source_type: str = "regular"
    template_version_id: uuid.UUID | None = None
    template_review_status: str | None = None
    document_language: str | None = None
    is_primary_case_document: bool = False
    can_delete: bool = False
    can_manage_association: bool = False
    association_hidden: bool = False
    client_id: uuid.UUID | None = None
    case_id: uuid.UUID | None = None
    case_title: str | None = None
    template_completion_status: str | None = None
    can_complete_case: bool = False


class DocumentShareCreate(BaseModel):
    user_id: uuid.UUID


class EditRequestDecision(BaseModel):
    decision: Literal["approved", "rejected"]


class DocumentShareResponse(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    shared_with_user_id: uuid.UUID
    shared_by_user_id: uuid.UUID
    edit_request_status: str
    edit_approved_by: uuid.UUID | None
    edit_approved_at: datetime | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DocumentAssociation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: uuid.UUID | None
    case_id: uuid.UUID | None = None


class DocumentAssociationResponse(DocumentAssociation):
    can_manage: bool = False
    association_hidden: bool = False


class LinkedDocumentResponse(BaseModel):
    source_type: str = "regular"
    is_primary_case_document: bool = False
    document_language: str | None = None
    can_delete: bool = False
    legal_category: str | None = None
    document_type: str | None = None
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    title: str
    owner_user_id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    backup_status: str

