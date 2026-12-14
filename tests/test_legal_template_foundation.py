"""Foundation tests; PostgreSQL integration uses an explicitly supplied test DB."""
import os
import uuid

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from alembic.config import Config
from alembic.script import ScriptDirectory
from pathlib import Path

from app.db.base import Base
from app.models import LegalTemplate, LegalTemplateVersion, CaseTemplateDetail, TemplateDriveCleanupJob
from app.models.client import Client, ClientCase
from app.models.document import Document


def test_template_models_registered():
    assert {"legal_templates", "legal_template_versions", "case_template_details",
            "template_drive_cleanup_queue"} <= set(Base.metadata.tables)


def test_existing_records_have_compatible_defaults():
    assert ClientCase.__table__.c.template_completion_status.server_default.arg == "not_applicable"
    assert Document.__table__.c.source_type.server_default.arg == "regular"
    assert Client.__table__.c.date_of_birth.nullable
    assert Client.__table__.c.aadhaar_encrypted.nullable


def test_postgresql_ddl_compiles():
    for model in (LegalTemplate, LegalTemplateVersion, CaseTemplateDetail, TemplateDriveCleanupJob,
                  Client, ClientCase, Document):
        assert str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))


def test_template_trigram_indexes_match_migration():
    indexes = {index.name: index for index in LegalTemplate.__table__.indexes}
    for name, column in (
        ("ix_templates_name_trgm", "name"),
        ("ix_templates_category_trgm", "legal_category"),
        ("ix_templates_case_type_trgm", "case_type"),
    ):
        index = indexes[name]
        assert list(index.columns.keys()) == [column]
        ddl = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
        assert f"USING gin ({column} gin_trgm_ops)" in ddl


def test_case_details_composite_foreign_key():
    assert any(
        tuple(fk.column_keys) == ("account_id", "client_id", "case_id")
        and tuple(e.target_fullname for e in fk.elements) == (
            "client_cases.account_id", "client_cases.client_id", "client_cases.id"
        )
        for fk in CaseTemplateDetail.__table__.foreign_key_constraints
    )


def test_primary_document_unique_partial_index():
    index = next(i for i in Document.__table__.indexes if i.name == "uq_documents_primary_case")
    assert index.unique
    assert str(index.dialect_options["postgresql"]["where"]) == "is_primary_case_document AND NOT is_deleted"


@pytest.fixture
def migrated_connection():
    url = os.environ.get("VOICEDOCS_TEMPLATE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set VOICEDOCS_TEMPLATE_TEST_DATABASE_URL to a dedicated migrated test database")
    parsed = make_url(url)
    if (parsed.drivername != "postgresql+psycopg"
            or parsed.host not in ("localhost", "127.0.0.1", "::1")
            or not parsed.database or not parsed.database.endswith("_test") or parsed.query):
        pytest.fail("Use a dedicated local PostgreSQL *_test database")
    engine = create_engine(parsed)
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                config = Config()
                config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
                assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == ScriptDirectory.from_config(config).get_current_head()
                yield conn
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def test_migrated_schema(migrated_connection):
    inspector = inspect(migrated_connection)
    assert {"legal_templates", "legal_template_versions", "case_template_details"} <= set(inspector.get_table_names())
    assert {"date_of_birth", "address", "occupation", "aadhaar_encrypted", "aadhaar_last_four"} <= {c["name"] for c in inspector.get_columns("clients")}
    assert "uq_documents_primary_case" in {i["name"] for i in inspector.get_indexes("documents")}
    assert {"ix_template_account_scope_created", "ix_template_category_type_kind", "ix_templates_name_trgm", "ix_templates_category_trgm", "ix_templates_case_type_trgm"} <= {i["name"] for i in inspector.get_indexes("legal_templates")}
    assert "ix_template_published_language_version" in {i["name"] for i in inspector.get_indexes("legal_template_versions")}
    assert "published_at" in {c["name"] for c in inspector.get_columns("legal_template_versions")}
    queue = "template_drive_cleanup_queue"
    assert {"started_at", "remote_deleted_at", "purge_template"} <= {
        column["name"] for column in inspector.get_columns(queue)}
    assert {"legal_templates", "legal_template_versions"} == {
        fk["referred_table"] for fk in inspector.get_foreign_keys(queue)}


def test_duplicate_system_primary_rejected(migrated_connection):
    conn = migrated_connection
    category = "test-" + uuid.uuid4().hex
    sql = text("""
        INSERT INTO legal_templates
        (id, name, template_key, template_scope, template_kind, legal_category, case_type, document_type, created_at, updated_at)
        VALUES (:id, 'Test', :key, 'system', 'primary', :category, 'test', 'test', now(), now())
    """)
    conn.execute(sql, {"id": uuid.uuid4(), "key": category + "-1", "category": category})
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(sql, {"id": uuid.uuid4(), "key": category + "-2", "category": category})


def test_invalid_template_owner_rejected(migrated_connection):
    with pytest.raises(IntegrityError), migrated_connection.begin_nested():
        migrated_connection.execute(text("""
            INSERT INTO legal_templates
            (id, name, template_key, template_scope, template_kind, legal_category, case_type, document_type, created_at, updated_at)
            VALUES (:id, 'Test', :key, 'custom', 'primary', 'test', 'test', 'test', now(), now())
        """), {"id": uuid.uuid4(), "key": uuid.uuid4().hex})
