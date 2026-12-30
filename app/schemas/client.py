from app.schemas.payment import InitialPaymentDetails
from pydantic_core import PydanticCustomError
import re
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


def normalize_phone(value: str) -> str:
    """Default unprefixed Indian mobile numbers to +91; accept explicit international numbers."""
    value = re.sub(r"[\s().-]", "", value.strip())
    if value.startswith("00"):
        value = "+" + value[2:]
    if re.fullmatch(r"0?[6-9][0-9]{9}", value):
        value = "+91" + value[-10:]
    elif re.fullmatch(r"91[6-9][0-9]{9}", value):
        value = "+" + value
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", value):
        raise PydanticCustomError("phone_invalid", "Enter a valid phone number with country code.")
    if value.startswith("+91") and not re.fullmatch(r"\+91[6-9][0-9]{9}", value):
        raise PydanticCustomError("phone_invalid", "Enter a valid Indian mobile number.")
    return value


class ClientFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("first_name", "last_name", check_fields=False)
    @classmethod
    def validate_name(cls, value):
        if value is None or not value.strip():
            raise PydanticCustomError("blank_required", "Name is required.")
        return value.strip()

    @field_validator("phone_number", check_fields=False)
    @classmethod
    def validate_phone(cls, value):
        if value is None:
            raise PydanticCustomError("blank_required", "Phone number is required.")
        return normalize_phone(value)

    @field_validator("email", check_fields=False)
    @classmethod
    def validate_email(cls, value):
        if not value:
            return None
        # A dot must separate nonempty atoms, also for optional PATCH values.
        if not re.fullmatch(r"[^.\s@]+(?:\.[^.\s@]+)*@[^.\s@]+(?:\.[^.\s@]+)+", value):
            raise PydanticCustomError("email_invalid", "Enter a valid email address.")
        return value


class ClientCreate(ClientFields):
    payment_details: InitialPaymentDetails | None = None
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    phone_number: str = Field(min_length=1, max_length=64)
    email: str | None = Field(default=None, max_length=255)


class ClientUpdate(ClientFields):
    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    phone_number: str | None = Field(default=None, min_length=1, max_length=64)
    email: str | None = Field(default=None, max_length=255)


class ClientResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    account_id: uuid.UUID
    first_name: str
    last_name: str
    phone_number: str
    email: str | None
    created_by: uuid.UUID
    updated_by: uuid.UUID | None
    is_archived: bool
    archived_at: datetime | None
    archived_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class ClientPagination(BaseModel):
    page: int
    page_size: int
    total_records: int
    total_pages: int
    has_next: bool
    has_previous: bool


class ClientListResponse(BaseModel):
    items: list[ClientResponse]
    pagination: ClientPagination


class ClientAssignmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: uuid.UUID


class ClientAssignmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    client_id: uuid.UUID
    user_id: uuid.UUID
    assigned_by: uuid.UUID
    assigned_at: datetime


class ClientAssignmentListResponse(BaseModel):
    items: list[ClientAssignmentResponse]
    pagination: ClientPagination

