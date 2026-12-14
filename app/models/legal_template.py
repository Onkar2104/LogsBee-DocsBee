import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text, UniqueConstraint, false, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.client import utc_now


class LegalTemplate(Base):
    __tablename__ = "legal_templates"
    __table_args__ = (
        CheckConstraint("template_scope IN ('system', 'custom')", name="ck_template_scope"),
        CheckConstraint("(template_scope = 'system' AND account_id IS NULL) OR (template_scope = 'custom' AND account_id IS NOT NULL)", name="ck_template_owner"),
        CheckConstraint("template_kind IN ('primary', 'supporting')", name="ck_template_kind"),
        CheckConstraint("status IN ('draft', 'in_review', 'published', 'archived')", name="ck_template_status"),
        CheckConstraint("jurisdiction = 'IN'", name="ck_template_jurisdiction"),
        Index("uq_system_primary_template", "jurisdiction", "legal_category", "case_type", unique=True, postgresql_where=text("template_scope = 'system' AND template_kind = 'primary'")),
        Index("uq_system_template_key", "template_key", unique=True, postgresql_where=text("template_scope = 'system'")),
        UniqueConstraint("account_id", "template_key", name="uq_account_template_key"),
        Index("ix_template_account_scope_created", "account_id", "template_scope", "created_at", "id"),
        Index("ix_template_trash_age", "deleted_at", "id", postgresql_where=text("deleted_at IS NOT NULL")),
        Index("ix_template_category_type_kind", "legal_category", "case_type", "template_kind"),
        Index("ix_templates_name_trgm", "name", postgresql_using="gin", postgresql_ops={"name": "gin_trgm_ops"}).ddl_if(dialect="postgresql"),
        Index("ix_templates_category_trgm", "legal_category", postgresql_using="gin", postgresql_ops={"legal_category": "gin_trgm_ops"}).ddl_if(dialect="postgresql"),
        Index("ix_templates_case_type_trgm", "case_type", postgresql_using="gin", postgresql_ops={"case_type": "gin_trgm_ops"}).ddl_if(dialect="postgresql"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    template_key: Mapped[str] = mapped_column(String(150), nullable=False)
    template_scope: Mapped[str] = mapped_column(String(20), nullable=False)
    template_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    jurisdiction: Mapped[str] = mapped_column(String(8), nullable=False, default="IN", server_default="IN")
    legal_category: Mapped[str] = mapped_column(String(100), nullable=False)
    case_type: Mapped[str] = mapped_column(String(100), nullable=False)
    document_type: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft", server_default="draft")
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    deleted_version_numbers: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default=text("'{}'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class LegalTemplateVersion(Base):
    __tablename__ = "legal_template_versions"
    __table_args__ = (
        Index("ix_legal_template_versions_fallback_age", "fallback_created_at"),
        Index("ix_template_version_trash_age", "deleted_at", "id", postgresql_where=text("deleted_at IS NOT NULL")),
        UniqueConstraint("template_id", "language_code", "version_number", name="uq_template_language_version"),
        Index("ix_template_published_language_version", "template_id", "language_code", "version_number", postgresql_where=text("published_at IS NOT NULL")),
        CheckConstraint("published_at IS NULL OR (review_status = 'approved' AND reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)", name="ck_template_version_publication"),
        CheckConstraint("analysis_status IN ('pending', 'completed', 'failed')", name="ck_template_analysis_status"),
        CheckConstraint("active_content_variant IN ('original', 'formatted')", name="ck_template_content_variant"),
        CheckConstraint("active_content_variant != 'formatted' OR formatted_content_html IS NOT NULL", name="ck_template_formatted_present"),
        CheckConstraint("activated_at IS NULL OR original_content_html IS NOT NULL", name="ck_template_activation_evidence"),
        CheckConstraint("version_number > 0", name="ck_template_version_positive"),
        CheckConstraint("review_status IN ('draft', 'pending_review', 'approved')", name="ck_template_review_status"),
        CheckConstraint("review_status != 'approved' OR (reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)", name="ck_template_review_evidence"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    template_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("legal_templates.id", ondelete="RESTRICT"), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    language_code: Mapped[str] = mapped_column(String(35), nullable=False)
    content_html: Mapped[str] = mapped_column(Text, nullable=False)
    repository_content_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    canonical_drive_file_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    canonical_content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    storage_owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    fallback_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=utc_now)
    content_expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    original_content_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    formatted_content_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    analysis_status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending", default="pending")
    analysis_content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    active_content_variant: Mapped[str] = mapped_column(String(20), nullable=False, server_default="original", default="original")
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    field_schema: Mapped[dict] = mapped_column(JSONB, nullable=False)
    review_status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft", server_default="draft")
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class CaseTemplateDetail(Base):
    __tablename__ = "case_template_details"
    __table_args__ = (
        ForeignKeyConstraint(
            ["account_id", "client_id", "case_id"],
            ["client_cases.account_id", "client_cases.client_id", "client_cases.id"],
            name="fk_template_details_case_account", ondelete="RESTRICT",
        ),
        UniqueConstraint("case_id", "field_key", name="uq_case_template_field"),
        CheckConstraint("(value_json IS NOT NULL AND encrypted_value IS NULL) OR (value_json IS NULL AND encrypted_value IS NOT NULL)", name="ck_case_template_detail_value"),
        Index("ix_template_details_account_case", "account_id", "case_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    case_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    field_key: Mapped[str] = mapped_column(String(150), nullable=False)
    value_json: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    encrypted_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class TemplateDriveCleanupJob(Base):
    __tablename__ = "template_drive_cleanup_queue"
    __table_args__ = (
        UniqueConstraint("file_id", name="uq_template_cleanup_file"),
        UniqueConstraint("version_id", name="uq_template_cleanup_version"),
        CheckConstraint("status IN ('pending','processing','completed','blocked')", name="ck_template_cleanup_status"),
        CheckConstraint("attempts >= 0", name="ck_template_cleanup_attempts"),
        Index("ix_template_cleanup_due", "status", "next_attempt_at"),
        Index("ix_template_cleanup_template", "template_id", "purge_template"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    template_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("legal_templates.id", name="fk_template_cleanup_template", ondelete="RESTRICT"), nullable=False)
    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("legal_template_versions.id", name="fk_template_cleanup_version", ondelete="RESTRICT"), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    file_id: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    purge_template: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    remote_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    drive_account_email: Mapped[str | None] = mapped_column(String(320))
