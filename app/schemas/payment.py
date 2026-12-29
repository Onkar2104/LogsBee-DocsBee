from app.schemas.validation import field_issue
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator
from pydantic_core import PydanticCustomError

class CustomInstallment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    due_date: date

def nonblank(value: str) -> str:
    if not value.strip():
        raise PydanticCustomError("blank_required", "Field required")
    return value


class InitialFee(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=255)
    _title_required = field_validator("title")(nonblank)
    agreed_amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    payment_schedule: Literal["once", "flexible", "monthly", "custom", "hearing_fixed", "hearing_additional", "completion"]
    first_due_date: date | None = None
    installment_amount: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=2)
    custom_installments: list[CustomInstallment] = Field(default_factory=list, max_length=600)
    notes: str | None = Field(default=None, max_length=5000)

class FeeCreate(InitialFee):
    apply_available_credit: bool = False
    client_id: UUID
    case_id: UUID | None = None

class AllocationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fee_agreement_id: UUID | None = None
    expense_id: UUID | None = None
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)

    @model_validator(mode="after")
    def validate_target(self):
        if (self.fee_agreement_id is None) == (self.expense_id is None):
            field_issue(self, "fee_agreement_id", "payment_target", "Select exactly one fee or expense.")
        return self

class ExpenseCreate(BaseModel):
    apply_available_credit: bool = False
    model_config = ConfigDict(extra="forbid")
    client_id: UUID
    case_id: UUID | None = None
    category: str = Field(min_length=1, max_length=100)
    _category_required = field_validator("category")(nonblank)
    description: str = Field(default="", max_length=5000)
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    expense_date: date
    due_date: date | None = None
    is_billable: bool = True

class InitialAdvance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    payment_method: Literal["cash","upi","bank","cheque","card","other"]
    payment_date: date
    transaction_reference: str | None = Field(default=None, max_length=255)
    idempotency_key: str = Field(min_length=1, max_length=100)
    _idempotency_key_required = field_validator("idempotency_key")(nonblank)
    notes: str | None = Field(default=None, max_length=5000)
class PaymentCreate(InitialAdvance):
    client_id: UUID
    auto_allocate_case_id: UUID | None = None
    allocations: list[AllocationCreate] = Field(default_factory=list, max_length=100)

class CreditAllocate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_key: str = Field(min_length=1, max_length=100)
    _request_key_required = field_validator("request_key")(nonblank)
    allocations: list[AllocationCreate] = Field(min_length=1, max_length=100)

class InitialPaymentDetails(BaseModel):
    model_config = ConfigDict(extra='forbid')
    fee: InitialFee | None = None
    advance: InitialAdvance | None = None

    @model_validator(mode='after')
    def require_financial_action(self):
        if self.fee is None and self.advance is None:
            field_issue(self, 'fee', 'payment_details_required', 'Enter legal fees or an initial payment.')
        return self

