"""Opt-in isolated PostgreSQL coverage for the three creation choices.

Set VOICEDOCS_TEST_DATABASE_URL to a dedicated local *_test database.
No Drive, production database or external AI access is needed.
"""
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

import app.models
from app.db.base import Base
from app.models.client import Client, ClientCase, ClientAssignment, CaseAssignment
from app.models.document import Document, DocumentShare
from app.models.document_format_version import DocumentFormatVersion
from app.models.google_drive import AudioRecording
from app.models.legal_template import CaseTemplateDetail, LegalTemplate, LegalTemplateVersion
from app.schemas.case import CaseCreationRequest
from app.services.atomic_case_creation import AtomicCaseCreation
from app.services.case_supporting_document import CaseSupportingDocument
from app.services.case_supporting_preview import CaseSupportingPreview
from app.services.document_association_service import DocumentAssociationService
from app.services.document_service import DocumentService
from app.services.payment_service import PaymentService


@pytest.fixture
def pg():
    value = os.getenv("VOICEDOCS_TEST_DATABASE_URL")
    if not value:
        pytest.skip("Set VOICEDOCS_TEST_DATABASE_URL for isolated PostgreSQL tests")
    url = make_url(value)
    if (url.drivername != "postgresql+psycopg" or url.host not in ("localhost", "127.0.0.1", "::1")
            or not url.database or not url.database.endswith("_test") or url.query):
        pytest.fail("Integration tests require an explicit local *_test database")
    schema = "case_draft_test_" + uuid4().hex
    engine = create_engine(url, connect_args={"options": f"-c search_path={schema}"})
    try:
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        tables = {model.__table__ for model in (
            Client, ClientCase, ClientAssignment, CaseAssignment, Document, DocumentShare,
            DocumentFormatVersion, AudioRecording, CaseTemplateDetail, LegalTemplate, LegalTemplateVersion)}
        pending = list(tables)
        while pending:
            for fk in pending.pop().foreign_keys:
                target = fk.column.table
                if target not in tables:
                    tables.add(target)
                    pending.append(target)
        # Trigram indexes are unrelated to creation/association behavior. Omit
        # them so the isolated test also runs on PostgreSQL without pg_trgm.
        omitted = [(table, idx) for table in tables for idx in table.indexes
                   if "gin_trgm_ops" in idx.dialect_options["postgresql"].get("ops", {}).values()]
        for table, idx in omitted:
            table.indexes.remove(idx)
        try:
            Base.metadata.create_all(engine, tables=list(tables))
        finally:
            for table, idx in omitted:
                table.indexes.add(idx)
        yield engine
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()


def seed(db, *, admin=True):
    account, actor = uuid4(), uuid4()
    user = SimpleNamespace(id=str(actor), account_id=str(account),
                           account=SimpleNamespace(id=str(account), is_active=True, is_deleted=False),
                           role=SimpleNamespace(name="Admin" if admin else "Lawyer", is_system_role=admin),
                           permission_codes=["clients.view", "cases.create", "cases.view"])
    client = Client(id=uuid4(), account_id=account, first_name="Test", last_name="Client",
                    phone_number="5550100", created_by=actor)
    db.add(client)
    db.flush()
    if not admin:
        db.add(ClientAssignment(account_id=account, client_id=client.id, user_id=actor, assigned_by=actor))
    db.commit()
    return user, client.id


@pytest.mark.parametrize("formatted", [False, True])
@pytest.mark.parametrize("admin", [False, True])
def test_draft_is_one_document_in_case_and_home(pg, formatted, admin):
    with Session(pg) as db:
        user, client_id = seed(db, admin=admin)
        draft = {"title": "Draft", "content": "<p>Original text</p>", "document_language": "mr"}
        if formatted:
            draft.update(formatted_content="<h2>Original text</h2>", formatted_verified=True)
        request = CaseCreationRequest(case_title="Case", case_type="Civil", draft=draft)
        result = AtomicCaseCreation.create(db, user, client_id, request, "unused")
        doc = db.get(Document, result.draft_document_id)
        assert result.primary_document_id is None
        assert doc.case_id == result.id and doc.client_id == client_id
        assert doc.content == "<p>Original text</p>" and doc.document_language == "mr"
        assert doc.source_type == "blank_case" and not doc.is_primary_case_document
        assert db.query(Document).count() == 1
        if formatted:
            version = db.get(DocumentFormatVersion, result.draft_version_id)
            assert version.document_id == doc.id and version.version_number == 1
            assert version.content_html == "<h2>Original text</h2>"
            assert doc.active_format_version_id == version.id
        else:
            assert doc.active_format_version_id is None and result.draft_version_id is None
        case_docs = DocumentAssociationService.list(db, user, client_id, result.id, 1, 10)
        home_docs = DocumentService.list_for_user(db, user, "unused")
        assert [item.id for item in case_docs["items"]] == [doc.id]
        assert [item["id"] for item in home_docs["items"]] == [doc.id]
        assert home_docs["items"][0]["case_id"] == result.id


def test_payment_failure_rolls_back_case_and_draft_version(pg, monkeypatch):
    with Session(pg) as db:
        user, client_id = seed(db)
        request = CaseCreationRequest(case_title="Case", case_type="Civil",
            draft={"title": "Draft", "content": "<p>Original</p>",
                   "formatted_content": "<h2>Original</h2>", "formatted_verified": True},
            payment_details={"fee": {"title": "Fee", "agreed_amount": 100, "payment_schedule": "once"}})
        def failed(*args, **kwargs):
            raise HTTPException(422, "Simulated payment failure")
        monkeypatch.setattr(PaymentService, "create_initial", failed)
        with pytest.raises(HTTPException):
            AtomicCaseCreation.create(db, user, client_id, request, "unused")
        assert db.query(ClientCase).count() == 0
        assert db.query(Document).count() == 0
        assert db.query(DocumentFormatVersion).count() == 0


def test_no_document_option_still_creates_case(pg):
    with Session(pg) as db:
        user, client_id = seed(db)
        result = AtomicCaseCreation.create(db, user, client_id,
            CaseCreationRequest(case_title="Case", case_type="Civil"), "unused")
        assert db.get(ClientCase, result.id) is not None
        assert result.primary_document_id is result.draft_document_id is None
        assert db.query(Document).count() == 0


def test_template_document_is_also_in_home_and_case(pg):
    with Session(pg) as db:
        user, client_id = seed(db)
        owner = UUID(user.id)
        # Generate a primary document through the existing template workflow.
        category, case_type = "family-matrimonial-law", "divorce-petition-draft"
        template = LegalTemplate(name="Template", template_key="test-template", template_scope="system",
            template_kind="primary", legal_category=category, case_type=case_type, document_type=case_type,
            status="published")
        db.add(template)
        db.flush()
        now = datetime.now(timezone.utc)
        version = LegalTemplateVersion(template_id=template.id, version_number=1, language_code="en",
            content_html="<p>Template text</p>", field_schema={"schema_version": 1, "fields": []},
            review_status="approved", reviewed_by=owner, reviewed_at=now, published_at=now)
        db.add(version)
        db.flush()
        db.commit()
        result = AtomicCaseCreation.create(db, user, client_id,
            CaseCreationRequest(case_title="Template case", case_type=case_type, legal_category=category,
                template={"template_id": template.id, "version_id": version.id}), "unused")
        assert result.draft_document_id is None
        doc = db.get(Document, result.primary_document_id)
        assert doc.is_primary_case_document and doc.source_type == "template"
        assert doc.content == "<p>Template text</p>"
        assert [item.id for item in DocumentAssociationService.list(db, user, client_id, result.id, 1, 10)["items"]] == [doc.id]
        assert [item["id"] for item in DocumentService.list_for_user(db, user, "unused")["items"]] == [doc.id]


def test_template_case_creation_persists_and_renders_repeater_rows(pg):
    with Session(pg) as db:
        user, client_id = seed(db)
        owner = UUID(user.id)
        category, case_type = "family-matrimonial-law", "divorce-petition-draft"
        schema = {
            "schema_version": 2,
            "fields": [{
                "key": "details.children",
                "label": "Children",
                "field_type": "repeater",
                "min_items": 0,
                "max_items": 5,
                "item_fields": [
                    {"key": "name", "label": "Name", "field_type": "text", "required": True},
                    {"key": "date_of_birth", "label": "Date of birth", "field_type": "date"},
                ],
            }],
        }
        template = LegalTemplate(name="Repeater template", template_key="test-repeater-template",
            template_scope="system", template_kind="primary", legal_category=category,
            case_type=case_type, document_type=case_type, status="published")
        db.add(template)
        db.flush()
        now = datetime.now(timezone.utc)
        version = LegalTemplateVersion(template_id=template.id, version_number=1, language_code="en",
            content_html="<h2>Children</h2>{{#each details.children}}<p>{{item.name}} - {{item.date_of_birth}}</p>{{/each}}",
            field_schema=schema, review_status="approved", reviewed_by=owner,
            reviewed_at=now, published_at=now)
        db.add(version)
        db.commit()

        result = AtomicCaseCreation.create(db, user, client_id,
            CaseCreationRequest(
                case_title="Repeater case", case_type=case_type, legal_category=category,
                template={
                    "template_id": template.id,
                    "version_id": version.id,
                    "mode": "finalize",
                    "values": {"details.children": [
                        {"name": "Asha <script>", "date_of_birth": "2015-01-02"},
                        {"name": "Ravi"},
                    ]},
                },
            ), "unused")

        rows = db.query(CaseTemplateDetail).filter_by(case_id=result.id).all()
        assert len(rows) == 1
        assert rows[0].field_key == "details.children"
        assert rows[0].value_json == [
            {"name": "Asha <script>", "date_of_birth": "2015-01-02"},
            {"name": "Ravi", "date_of_birth": None},
        ]
        document = db.get(Document, result.primary_document_id)
        assert document.content == (
            "<h2>Children</h2><p>Asha &lt;script&gt; - 2015-01-02</p>"
            "<p>Ravi - [Not provided: Date of birth]</p>"
        )
        assert result.template_completion_status == "finalized"



def test_supporting_document_repeater_values_are_persisted_and_reloaded(pg):
    with Session(pg) as db:
        user, client_id = seed(db)
        user.permission_codes.append("cases.update")
        category, case_type = "family-matrimonial-law", "divorce-petition-draft"
        case_result = AtomicCaseCreation.create(
            db, user, client_id,
            CaseCreationRequest(case_title="Supporting repeater case", case_type=case_type,
                                legal_category=category),
            "unused",
        )
        template = LegalTemplate(name="Supporting repeater template",
            template_key="test-supporting-repeater-template", template_scope="system",
            template_kind="supporting", legal_category=category, case_type=case_type,
            document_type=case_type, status="published")
        db.add(template)
        db.flush()
        now = datetime.now(timezone.utc)
        schema = {
            "schema_version": 2,
            "fields": [{
                "key": "details.witnesses",
                "label": "Witnesses",
                "field_type": "repeater",
                "min_items": 0,
                "max_items": 4,
                "item_fields": [
                    {"key": "name", "label": "Name", "field_type": "text", "required": True},
                    {"key": "role", "label": "Role", "field_type": "text"},
                ],
            }],
        }
        version = LegalTemplateVersion(template_id=template.id, version_number=1,
            language_code="en",
            content_html="<h2>Witnesses</h2>{{#each details.witnesses}}<p>{{item.name}} ({{item.role}})</p>{{/each}}",
            field_schema=schema, review_status="approved", reviewed_by=UUID(user.id),
            reviewed_at=now, published_at=now)
        db.add(version)
        db.commit()

        from types import SimpleNamespace
        request = SimpleNamespace(
            template_id=template.id,
            version_id=version.id,
            values={"details.witnesses": [
                {"name": "Meera", "role": "Neighbor"},
                {"name": "Arun", "role": ""},
            ]},
            mode="finalize",
            title="Witness list",
        )
        document_id = CaseSupportingDocument.create(db, user, case_result.id, request)
        document = db.get(Document, document_id)
        assert document.content == "<h2>Witnesses</h2><p>Meera (Neighbor)</p><p>Arun ([Not provided: Role])</p>"
        saved = db.query(CaseTemplateDetail).filter_by(
            case_id=case_result.id, field_key="details.witnesses"
        ).one()
        assert saved.value_json == [
            {"name": "Meera", "role": "Neighbor"},
            {"name": "Arun", "role": None},
        ]
        reloaded = CaseSupportingPreview.prepare(
            db, user, case_result.id, template.id, version.id, {}
        )
        assert reloaded["values"]["details.witnesses"] == saved.value_json
        snapshot = __import__("json").loads(document.template_values_snapshot)
        assert snapshot["details.witnesses"] == saved.value_json
