import uuid
from datetime import date, datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index, String, Text, UniqueConstraint, false, literal_column
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Client(Base):
    __tablename__ = "clients"
    __table_args__ = (
        UniqueConstraint("account_id", "id", name="uq_clients_account_id"),
        UniqueConstraint("account_id", "phone_number", name="uq_clients_account_phone"),
        CheckConstraint("(aadhaar_encrypted IS NULL AND aadhaar_last_four IS NULL) OR (aadhaar_encrypted IS NOT NULL AND aadhaar_last_four IS NOT NULL AND aadhaar_last_four ~ '^[0-9]{4}$')", name="ck_clients_aadhaar_pair"),
        Index("ix_clients_trgm_first_name", "first_name", postgresql_using="gin", postgresql_ops={"first_name": "gin_trgm_ops"}),
        Index("ix_clients_trgm_last_name", "last_name", postgresql_using="gin", postgresql_ops={"last_name": "gin_trgm_ops"}),
        Index("ix_clients_trgm_full_name", literal_column("((first_name::text || ' '::text) || last_name::text)").label("full_name"), postgresql_using="gin", postgresql_ops={"full_name": "gin_trgm_ops"}),
        Index("ix_clients_trgm_phone_number", "phone_number", postgresql_using="gin", postgresql_ops={"phone_number": "gin_trgm_ops"}),
        Index("ix_clients_trgm_email", "email", postgresql_using="gin", postgresql_ops={"email": "gin_trgm_ops"}),
        Index("ix_clients_account_archive_created", "account_id", "is_archived", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    phone_number: Mapped[str] = mapped_column(String(20), nullable=False)
    date_of_birth: Mapped[date | None] = mapped_column(Date, nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    occupation: Mapped[str | None] = mapped_column(String(150), nullable=True)
    aadhaar_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    aadhaar_last_four: Mapped[str | None] = mapped_column(String(4), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class ClientAssignment(Base):
    __tablename__ = "client_assignments"
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "client_id"], ["clients.account_id", "clients.id"], name="fk_assignments_client_account", ondelete="RESTRICT"),
        UniqueConstraint("client_id", "user_id", name="uq_client_assignment_user"),
        Index("ix_assignments_account_user", "account_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    assigned_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class ClientCase(Base):
    __tablename__ = "client_cases"
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "client_id"], ["clients.account_id", "clients.id"], name="fk_cases_client_account", ondelete="RESTRICT"),
        UniqueConstraint("account_id", "client_id", "id", name="uq_cases_account_client_id"),
        CheckConstraint("status IN ('pending', 'active', 'on_hold', 'closed')", name="ck_cases_status"),
        CheckConstraint("template_completion_status IN ('not_applicable', 'draft', 'finalized')", name="ck_cases_template_completion"),
        CheckConstraint("template_completion_status != 'finalized' OR (finalized_at IS NOT NULL AND finalized_by IS NOT NULL)", name="ck_cases_template_finalized"),
        CheckConstraint("outcome IN ('pending','won','lost','partial','settled','withdrawn','dismissed')", name="ck_cases_outcome"),
        CheckConstraint("(outcome = 'pending' AND outcome_date IS NULL) OR (outcome != 'pending' AND outcome_date IS NOT NULL)", name="ck_cases_outcome_date"),
        Index("ix_cases_account_outcome", "account_id", "outcome"),
        Index("ix_cases_account_client_archive", "account_id", "client_id", "is_archived"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    primary_template_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("legal_template_versions.id", ondelete="RESTRICT"), nullable=True)
    template_completion_status: Mapped[str] = mapped_column(String(20), nullable=False, default="not_applicable", server_default="not_applicable")
    document_language: Mapped[str | None] = mapped_column(String(35), nullable=True)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finalized_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    case_title: Mapped[str] = mapped_column(String(255), nullable=False)
    case_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    legal_category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    case_type: Mapped[str] = mapped_column(String(100), nullable=False)
    court_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="pending", server_default="pending")
    outcome: Mapped[str] = mapped_column(String(30), nullable=False, default="pending", server_default="pending")
    outcome_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    outcome_remarks: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome_updated_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    outcome_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    filing_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    next_hearing_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class CaseAssignment(Base):
    __tablename__ = "case_assignments"
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "client_id", "case_id"], ["client_cases.account_id", "client_cases.client_id", "client_cases.id"], ondelete="RESTRICT"),
        UniqueConstraint("case_id", "user_id", name="uq_case_assignment_user"),
        Index("ix_case_assignments_account_user", "account_id", "user_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    case_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    assigned_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class CaseOutcomeHistory(Base):
    __tablename__ = "case_outcome_history"
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "client_id", "case_id"],
                             ["client_cases.account_id", "client_cases.client_id", "client_cases.id"],
                             ondelete="RESTRICT", name="fk_outcome_history_case"),
        Index("ix_outcome_history_case", "account_id", "case_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    case_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    previous: Mapped[dict] = mapped_column(JSONB, nullable=False)
    current: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
