"""Core payment ledger. All amounts are INR decimals."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, String, Text, Numeric, Date, DateTime, Boolean, ForeignKeyConstraint, UniqueConstraint, CheckConstraint, Index
from sqlalchemy.dialects.postgresql import UUID
from app.db.base import Base

def now():
    return datetime.now(timezone.utc)

def uid():
    return Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

def account():
    return Column(UUID(as_uuid=True), nullable=False)

def ref(nullable=False):
    return Column(UUID(as_uuid=True), nullable=nullable)

def money():
    return Column(Numeric(14, 2), nullable=False)

def created():
    return Column(DateTime(timezone=True), nullable=False, default=now)

def scope():
    return (
        ForeignKeyConstraint(["account_id","client_id"], ["clients.account_id","clients.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(["account_id","client_id","case_id"], ["client_cases.account_id","client_cases.client_id","client_cases.id"], ondelete="RESTRICT"),
    )

class FeeAgreement(Base):
    __tablename__ = "fee_agreements"
    id = uid()
    account_id = account()
    client_id = ref()
    case_id = ref(True)
    title = Column(String(255), nullable=False)
    agreed_amount = money()
    currency = Column(String(3), nullable=False, default="INR", server_default="INR")
    payment_schedule = Column(String(30), nullable=False)
    installment_amount = Column(Numeric(14,2))
    first_due_date = Column(Date)
    notes = Column(Text)
    created_by = ref()
    created_at = created()
    __table_args__ = (*scope(), UniqueConstraint("account_id","client_id","id"),
        CheckConstraint("agreed_amount >= 0"),
        CheckConstraint("installment_amount IS NULL OR installment_amount > 0"),
        CheckConstraint("currency = 'INR'"),
        CheckConstraint("payment_schedule IN ('once','monthly','hearing_fixed','hearing_additional','completion','custom','flexible')"),
        Index("ix_fee_account_client_case","account_id","client_id","case_id"))

class CaseHearing(Base):
    __tablename__ = "case_hearings"
    id = uid()
    account_id = account()
    client_id = ref()
    case_id = ref()
    hearing_date = Column(Date, nullable=False)
    status = Column(String(20), nullable=False)
    notes = Column(Text)
    created_by = ref()
    created_at = created()
    __table_args__ = (*scope(), UniqueConstraint("account_id","client_id","id"),
        CheckConstraint("status IN ('scheduled','completed','postponed','cancelled')"),
        Index("ix_hearing_account_case","account_id","case_id","hearing_date"))

class PaymentInstallment(Base):
    __tablename__ = "payment_installments"
    id = uid()
    account_id = account()
    client_id = ref()
    fee_agreement_id = ref()
    hearing_id = ref(True)
    amount = money()
    due_date = Column(Date)
    trigger_type = Column(String(30), nullable=False)
    event_key = Column(String(100), nullable=False)
    created_at = created()
    __table_args__ = (
        ForeignKeyConstraint(["account_id","client_id","fee_agreement_id"], ["fee_agreements.account_id","fee_agreements.client_id","fee_agreements.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(["account_id","client_id","hearing_id"], ["case_hearings.account_id","case_hearings.client_id","case_hearings.id"], ondelete="RESTRICT"),
        UniqueConstraint("account_id","client_id","id"),
        UniqueConstraint("fee_agreement_id","event_key"),
        CheckConstraint("amount > 0"),
        Index("ix_installment_account_due","account_id","due_date"))

class ClientExpense(Base):
    __tablename__ = "client_expenses"
    id = uid()
    account_id = account()
    client_id = ref()
    case_id = ref(True)
    category = Column(String(100), nullable=False)
    description = Column(Text, nullable=False)
    amount = money()
    expense_date = Column(Date, nullable=False)
    due_date = Column(Date)
    is_billable = Column(Boolean, nullable=False)
    created_by = ref()
    created_at = created()
    __table_args__ = (*scope(), UniqueConstraint("account_id","client_id","id"),
        CheckConstraint("amount > 0"), Index("ix_expense_account_client","account_id","client_id"))

class PaymentTransaction(Base):
    __tablename__ = "payment_transactions"
    id = uid()
    account_id = account()
    client_id = ref()
    amount = money()
    payment_method = Column(String(20), nullable=False)
    payment_date = Column(Date, nullable=False)
    transaction_reference = Column(String(255))
    idempotency_key = Column(String(100), nullable=False)
    notes = Column(Text)
    recorded_by = ref()
    reversed_at = Column(DateTime(timezone=True))
    reversed_by = ref(True)
    reversal_reason = Column(Text)
    created_at = created()
    __table_args__ = (
        ForeignKeyConstraint(["account_id","client_id"], ["clients.account_id","clients.id"], ondelete="RESTRICT"),
        UniqueConstraint("account_id","client_id","id"),
        UniqueConstraint("account_id","idempotency_key"),
        CheckConstraint("amount > 0"),
        CheckConstraint("payment_method IN ('cash','upi','bank','cheque','card','other')"),
        Index("ix_payment_account_date","account_id","payment_date"))

class PaymentAllocation(Base):
    __tablename__ = "payment_allocations"
    id = uid()
    account_id = account()
    client_id = ref()
    transaction_id = ref()
    fee_agreement_id = ref(True)
    expense_id = ref(True)
    amount = money()
    created_at = created()
    __table_args__ = (
        ForeignKeyConstraint(["account_id","client_id","transaction_id"], ["payment_transactions.account_id","payment_transactions.client_id","payment_transactions.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(["account_id","client_id","fee_agreement_id"], ["fee_agreements.account_id","fee_agreements.client_id","fee_agreements.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(["account_id","client_id","expense_id"], ["client_expenses.account_id","client_expenses.client_id","client_expenses.id"], ondelete="RESTRICT"),
        CheckConstraint("amount > 0"),
        CheckConstraint("(fee_agreement_id IS NOT NULL AND expense_id IS NULL) OR (fee_agreement_id IS NULL AND expense_id IS NOT NULL)"),
        Index("ix_allocation_transaction","transaction_id"))


class ExpenseCategory(Base):
    __tablename__ = "expense_categories"
    account_id = Column(UUID(as_uuid=True), primary_key=True)
    normalized_name = Column(String(300), primary_key=True)
    name = Column(String(100), nullable=False)
