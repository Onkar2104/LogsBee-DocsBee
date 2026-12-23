import hashlib
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.services.legal_template_workspace import LegalTemplateWorkspace
from app.services.legal_template_workspace_analysis import WorkspaceAnalysis
from app.services.legal_template_activation import LegalTemplateActivation
from app.schemas.legal_template import TemplateWorkspaceSave
from app.services import legal_template_workspace_analysis as analysis

SOURCE = "<p>Name:</p>"
DIGEST = hashlib.sha256(SOURCE.encode()).hexdigest()


def draft(**changes):
    values = dict(id=uuid4(), template_id=uuid4(), language_code="en", original_content_html=SOURCE,
                  content_expired_at=None, fallback_created_at=datetime.now(timezone.utc),
                  canonical_content_sha256=None, canonical_drive_file_id=None,
                  formatted_content_html=None, active_content_variant="original",
                  content_html=SOURCE, field_schema={"schema_version": 1, "fields": []},
                  analysis_status="pending", analysis_content_hash=None, analyzed_at=None,
                  activated_at=None, published_at=None, review_status="draft",
                  reviewed_by=None, reviewed_at=None, deleted_at=None)
    values.update(changes)
    return SimpleNamespace(**values)


@pytest.fixture(autouse=True)
def isolate_drive_backup(monkeypatch):
    # These are workspace unit tests, not network/storage integration tests.
    backup = Mock(return_value=False)
    monkeypatch.setattr(analysis, "enqueue", backup)
    return backup


def test_workspace_new_draft(monkeypatch):
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="draft", template_scope="custom", created_by=uuid4())
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    db = Mock()
    db.scalar.return_value = 2
    version = LegalTemplateWorkspace.save_draft(db, None, template.id,
        language_code="en", original_content_html=SOURCE)
    assert version.version_number == 3
    assert version.analysis_status == "pending"
    assert version.original_content_html == SOURCE
    assert version.storage_owner_user_id == template.created_by
    assert version.fallback_created_at is not None
    db.commit.assert_not_called()


def test_workspace_active_immutable(monkeypatch):
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="published", template_scope="custom", created_by=uuid4())
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    db = Mock()
    db.scalar.return_value = draft(activated_at=object())
    with pytest.raises(HTTPException) as exc:
        LegalTemplateWorkspace.save_draft(db, None, template.id, language_code="en",
            original_content_html=SOURCE, version_id=uuid4())
    assert exc.value.status_code == 409


def test_workspace_permission_failure(monkeypatch):
    monkeypatch.setattr(Repository, "get_managed",
                        Mock(side_effect=HTTPException(403)))
    db = Mock()
    with pytest.raises(HTTPException):
        LegalTemplateWorkspace.save_draft(db, None, uuid4(), language_code="en",
                                         original_content_html=SOURCE)
    db.add.assert_not_called()


def test_analysis_failure_preserves_draft(monkeypatch):
    version = draft()
    db = Mock()
    monkeypatch.setattr(WorkspaceAnalysis, "_load", Mock(return_value=version))
    def fail(*args):
        db.commit.assert_called_once()
        raise HTTPException(503)
    monkeypatch.setattr(analysis, "analyze_template", fail)
    activate = Mock()
    monkeypatch.setattr(LegalTemplateActivation, "activate", activate)
    result = WorkspaceAnalysis.analyze_saved(db, None, uuid4(), version.id)
    assert result["analysis_status"] == "failed"
    assert result["activated"] is False
    assert version.original_content_html == SOURCE
    activate.assert_not_called()


def test_analysis_success_activates(monkeypatch, isolate_drive_backup):
    version = draft()
    db = Mock()
    monkeypatch.setattr(WorkspaceAnalysis, "_load", Mock(return_value=version))
    monkeypatch.setattr(analysis, "analyze_template", Mock(return_value={
        "analysis_content_hash": DIGEST, "content_html": SOURCE,
        "field_schema": {"schema_version": 1, "fields": []}}))
    activate = Mock()
    monkeypatch.setattr(LegalTemplateActivation, "activate", activate)
    result = WorkspaceAnalysis.analyze_saved(db, None, uuid4(), version.id)
    assert result["activated"] is True
    assert version.analysis_status == "completed"
    activate.assert_called_once()
    assert db.commit.call_count == 2
    isolate_drive_backup.assert_called_once_with(db, analysis.LegalTemplateVersion, version.id)


def test_stale_analysis_rejected(monkeypatch):
    version = draft()
    changed = draft(original_content_html="<p>Changed</p>")
    monkeypatch.setattr(WorkspaceAnalysis, "_load", Mock(side_effect=[version, changed]))
    monkeypatch.setattr(analysis, "analyze_template", Mock(side_effect=HTTPException(503)))
    db = Mock()
    with pytest.raises(HTTPException) as exc:
        WorkspaceAnalysis.analyze_saved(db, None, uuid4(), version.id)
    assert exc.value.status_code == 409
    db.rollback.assert_called_once()


def test_activation_without_review(monkeypatch):
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="draft", template_scope="custom", created_by=uuid4())
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    version = draft(analysis_status="completed", analysis_content_hash=DIGEST,
                    analyzed_at=object())
    db = Mock()
    db.scalar.return_value = version
    LegalTemplateActivation.activate(db, None, template.id, version.id)
    assert version.activated_at is not None
    assert version.review_status == "draft"
    assert template.status == "published"
    assert Repository.is_usable_version(SimpleNamespace(template_scope="custom", deleted_at=None), version)
    assert not Repository.is_usable_version(SimpleNamespace(template_scope="system", deleted_at=None), version)


def test_workspace_schema_rejects_extra_fields():
    with pytest.raises(ValueError):
        TemplateWorkspaceSave(original_content_html=SOURCE, activated=True)


def test_workspace_save_requires_explicit_no_field_acknowledgement():
    empty = {"schema_version": 1, "fields": []}
    with pytest.raises(ValueError):
        TemplateWorkspaceSave(original_content_html=SOURCE, field_schema=empty)
    saved = TemplateWorkspaceSave(original_content_html=SOURCE, field_schema=empty,
                                  confirm_no_fields=True)
    assert saved.confirm_no_fields is True


def test_revision_copies_source_without_mutating_active_version(monkeypatch):
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="published", template_scope="custom", created_by=uuid4())
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    source = draft(activated_at=object(), analysis_status="completed",
                   analysis_content_hash=DIGEST, analyzed_at=object(),
                   formatted_content_html="<h1>Name:</h1>",
                   active_content_variant="formatted")
    before = vars(source).copy()
    db = Mock()
    db.scalar.side_effect = [source, None, 4]
    revision = LegalTemplateWorkspace.create_revision(db, None, template.id, source.id)
    assert revision.id != source.id
    assert revision.version_number == 5
    assert revision.original_content_html == source.original_content_html
    assert revision.formatted_content_html == source.formatted_content_html
    assert revision.active_content_variant == "formatted"
    assert revision.language_code == source.language_code
    assert revision.analysis_status == "completed"
    assert revision.activated_at is None
    assert revision.analysis_content_hash == hashlib.sha256(b"<h1>Name:</h1>").hexdigest()
    assert vars(source) == before
    assert template.status == "published"
    assert Repository.is_usable_version(SimpleNamespace(template_scope="custom", deleted_at=None), source)
    assert not Repository.is_usable_version(SimpleNamespace(template_scope="custom", deleted_at=None), revision)
    db.commit.assert_not_called()


def test_revision_from_cached_insert_only_analysis_can_prepare_fresh_fields(monkeypatch):
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="published", template_scope="custom", created_by=uuid4())
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    original = "<p>Full Name: __________</p>"
    compiled = "<p>Full Name: __________ {{client.full_name}}</p>"
    source = draft(activated_at=object(), analysis_status="completed",
                   original_content_html=original, content_html=compiled,
                   analysis_content_hash=hashlib.sha256(original.encode()).hexdigest(),
                   analyzed_at=object(), field_schema={"schema_version": 1, "fields": [
                       {"key": "client.full_name", "label": "Full Name", "field_type": "text"},
                   ]})
    before = vars(source).copy()
    db = Mock()
    db.scalar.side_effect = [source, None, 4]

    revision = LegalTemplateWorkspace.create_revision(db, None, template.id, source.id)

    assert revision.id != source.id
    assert revision.content_html == original
    assert revision.analysis_status == "pending"
    assert revision.analysis_content_hash is None
    assert revision.activated_at is None
    assert vars(source) == before


def test_revision_reuses_source_drive_reference_for_unchanged_content(monkeypatch):
    owner = uuid4()
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="published", template_scope="custom", created_by=owner)
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    source = draft(activated_at=object(), storage_owner_user_id=owner,
                   canonical_drive_file_id="verified-drive-file", canonical_content_sha256="verified-digest")
    db = Mock()
    db.scalar.side_effect = [source, None, 4]

    revision = LegalTemplateWorkspace.create_revision(db, None, template.id, source.id)

    assert revision.canonical_drive_file_id == source.canonical_drive_file_id
    assert revision.canonical_content_sha256 == source.canonical_content_sha256
    assert revision.fallback_created_at is not None


def test_revision_does_not_reuse_drive_reference_owned_by_another_user(monkeypatch):
    template_owner, source_owner = uuid4(), uuid4()
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="published", template_scope="custom", created_by=template_owner)
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    source = draft(activated_at=object(), storage_owner_user_id=source_owner,
                   canonical_drive_file_id="other-owner-file", canonical_content_sha256="verified-digest")
    db = Mock()
    db.scalar.side_effect = [source, None, 4]

    revision = LegalTemplateWorkspace.create_revision(db, None, template.id, source.id)

    assert revision.canonical_drive_file_id is None
    assert revision.canonical_content_sha256 is None


@pytest.mark.parametrize("status", [403, 404])
def test_revision_access_denied(monkeypatch, status):
    monkeypatch.setattr(Repository, "get_managed", Mock(side_effect=HTTPException(status)))
    db = Mock()
    with pytest.raises(HTTPException) as exc:
        LegalTemplateWorkspace.create_revision(db, None, uuid4(), uuid4())
    assert exc.value.status_code == status
    db.scalar.assert_not_called()
    db.add.assert_not_called()


@pytest.mark.parametrize("source,status", [
    (None, 404),
    (draft(), 409),
    (draft(activated_at=object(), original_content_html=None), 409),
])
def test_revision_invalid_source(monkeypatch, source, status):
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="published", template_scope="custom", created_by=uuid4())
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    db = Mock()
    db.scalar.return_value = source
    with pytest.raises(HTTPException) as exc:
        LegalTemplateWorkspace.create_revision(db, None, template.id, uuid4())
    assert exc.value.status_code == status
    db.add.assert_not_called()


def test_revision_archived_template_rejected(monkeypatch):
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="archived")
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    db = Mock()
    with pytest.raises(HTTPException) as exc:
        LegalTemplateWorkspace.create_revision(db, None, template.id, uuid4())
    assert exc.value.status_code == 409
    db.scalar.assert_not_called()
    db.add.assert_not_called()


def test_revision_duplicate_draft_rejected_without_overwriting(monkeypatch):
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="published", template_scope="custom", created_by=uuid4())
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    source = draft(activated_at=object())
    existing = draft(original_content_html="<p>Edited draft</p>")
    before = vars(existing).copy()
    db = Mock()
    db.scalar.side_effect = [source, existing]
    with pytest.raises(HTTPException) as exc:
        LegalTemplateWorkspace.create_revision(db, None, template.id, source.id)
    assert exc.value.status_code == 409
    assert vars(existing) == before
    db.add.assert_not_called()
    db.flush.assert_not_called()


@pytest.mark.parametrize("variant", ["original", "formatted"])
def test_workspace_save_and_analysis_only_adds_template_version(monkeypatch, variant):
    from app.models.legal_template import LegalTemplateVersion

    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="draft", template_scope="custom", created_by=uuid4())
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    db = Mock()
    formatted = "<h1>Name:</h1>"
    selected = formatted if variant == "formatted" else SOURCE
    monkeypatch.setattr(analysis, "analyze_template", Mock(return_value={
        "analysis_content_hash": hashlib.sha256(selected.encode()).hexdigest(),
        "content_html": selected,
        "field_schema": {"schema_version": 1, "fields": []},
    }))
    # Simulate loading the version flushed by save_draft.
    def scalar(statement):
        if not db.add.called:
            return None
        return db.add.call_args.args[0]
    db.scalar.side_effect = scalar
    result = WorkspaceAnalysis.save_and_analyze(
        db, None, template.id, language_code="en",
        original_content_html=SOURCE, formatted_content_html=formatted,
        active_content_variant=variant,
    )
    assert result["activated"] is True
    db.add.assert_called_once()
    version = db.add.call_args.args[0]
    assert isinstance(version, LegalTemplateVersion)
    assert version.original_content_html == SOURCE
    assert version.formatted_content_html == formatted
    assert version.content_html == selected
    assert template.status == "published"
    analysis.analyze_template.assert_called_once_with(selected, "en")


def test_workspace_save_preserves_explicitly_confirmed_field_schema(monkeypatch):
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="draft", template_scope="custom", created_by=uuid4())
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    db = Mock()
    db.scalar.return_value = None
    schema = {"schema_version": 1, "fields": [{
        "key": "details.full_name", "label": "Name", "field_type": "text",
        "required": False, "sensitive": False,
    }]}
    source = "<p>Name: {{details.full_name}}</p>"
    version = LegalTemplateWorkspace.save_draft(
        db, None, template.id, language_code="en", original_content_html=source,
        field_schema=schema)
    assert version.field_schema["fields"][0]["key"] == schema["fields"][0]["key"]
    assert version.analysis_status == "completed"
    assert version.analysis_content_hash == hashlib.sha256(source.encode()).hexdigest()
    assert version.analyzed_at is not None
    assert version.content_html == source
    assert template.status == "draft"


@pytest.mark.parametrize("variant", ["original", "formatted"])
def test_save_and_activate_never_calls_ai(monkeypatch, variant):
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="draft", template_scope="custom", created_by=uuid4())
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    provider = Mock(side_effect=AssertionError("AI must not run during save"))
    monkeypatch.setattr(analysis, "analyze_template", provider)
    db = Mock()
    db.scalar.side_effect = lambda statement: db.add.call_args.args[0] if db.add.called else None
    formatted = "<h1>Name:</h1>"
    result = WorkspaceAnalysis.save_and_activate(
        db, None, template.id, language_code="en",
        original_content_html=SOURCE, formatted_content_html=formatted,
        active_content_variant=variant)
    version = db.add.call_args.args[0]
    assert result == {"version_id": version.id, "analysis_status": "pending", "activated": True}
    assert version.original_content_html == SOURCE
    assert version.formatted_content_html == formatted
    assert version.content_html == (formatted if variant == "formatted" else SOURCE)
    assert version.field_schema == {"schema_version": 1, "fields": []}
    assert version.analysis_content_hash is None
    assert version.analyzed_at is None
    assert template.status == "published"
    assert Repository.is_usable_version(template, version)
    assert not Repository.is_usable_version(SimpleNamespace(template_scope="system", deleted_at=None), version)
    with pytest.raises(HTTPException) as exc:
        Repository.require_analysis_ready(template, version)
    assert exc.value.status_code == 409
    provider.assert_not_called()
    db.add.assert_called_once()
    db.commit.assert_called_once()
    db.rollback.assert_not_called()


def test_workspace_service_rejects_empty_schema_without_explicit_ack(monkeypatch):
    monkeypatch.setattr(LegalTemplateWorkspace, "save_draft",
                        Mock(side_effect=AssertionError("must reject before persistence")))
    db = Mock()
    with pytest.raises(HTTPException) as exc:
        WorkspaceAnalysis.save_and_activate(
            db, None, uuid4(), language_code="en", original_content_html=SOURCE,
            field_schema={"schema_version": 1, "fields": []})
    assert exc.value.status_code == 422
    db.rollback.assert_called_once()


@pytest.mark.parametrize("status", [403, 404, 409])
def test_save_and_activate_access_failure_rolls_back(monkeypatch, status):
    monkeypatch.setattr(Repository, "get_managed", Mock(side_effect=HTTPException(status)))
    provider = Mock()
    monkeypatch.setattr(analysis, "analyze_template", provider)
    db = Mock()
    with pytest.raises(HTTPException) as exc:
        WorkspaceAnalysis.save_and_activate(db, None, uuid4(),
            language_code="en", original_content_html=SOURCE)
    assert exc.value.status_code == status
    db.rollback.assert_called_once()
    db.commit.assert_not_called()
    db.add.assert_not_called()
    provider.assert_not_called()


def test_save_and_activate_activation_failure_rolls_back(monkeypatch):
    monkeypatch.setattr(LegalTemplateWorkspace, "save_draft", Mock(return_value=draft()))
    monkeypatch.setattr(LegalTemplateActivation, "activate", Mock(side_effect=HTTPException(422)))
    db = Mock()
    with pytest.raises(HTTPException):
        WorkspaceAnalysis.save_and_activate(db, None, uuid4(),
            language_code="en", original_content_html=SOURCE)
    db.rollback.assert_called_once()
    db.commit.assert_not_called()


def test_analyzed_custom_version_remains_ready():
    template = SimpleNamespace(template_scope="custom", deleted_at=None)
    version = draft(activated_at=object(), analysis_status="completed",
                    analysis_content_hash=DIGEST, analyzed_at=object())
    assert Repository.is_usable_version(template, version)
    Repository.require_analysis_ready(template, version)


def test_save_archived_template_rejected(monkeypatch):
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="archived")
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    db = Mock()
    with pytest.raises(HTTPException) as exc:
        WorkspaceAnalysis.save_and_activate(db, None, template.id,
            language_code="en", original_content_html=SOURCE)
    assert exc.value.status_code == 409
    db.rollback.assert_called_once()
    db.commit.assert_not_called()


def test_expired_workspace_draft_cannot_be_edited(monkeypatch):
    template = SimpleNamespace(id=uuid4(), deleted_at=None, status="draft", template_scope="custom", created_by=uuid4())
    monkeypatch.setattr(Repository, "get_managed", Mock(return_value=template))
    db = Mock()
    db.scalar.return_value = draft(content_expired_at=datetime.now(timezone.utc))
    with pytest.raises(HTTPException) as exc:
        LegalTemplateWorkspace.save_draft(db, None, template.id, language_code="en",
            original_content_html=SOURCE, version_id=uuid4())
    assert exc.value.status_code == 410
    db.flush.assert_not_called()


def test_expired_version_not_usable():
    template = SimpleNamespace(template_scope="custom", deleted_at=None)
    version = draft(activated_at=object(), content_expired_at=datetime.now(timezone.utc))
    assert not Repository.is_usable_version(template, version)
