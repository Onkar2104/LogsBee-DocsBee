"""Local field review endpoints used by reusable template editing."""
from hashlib import sha256
from contextlib import nullcontext
from uuid import uuid4
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.routes import legal_templates as routes
from app.schemas.legal_template import (
    WorkspaceFieldConfirmationRequest, WorkspaceFieldDetectionRequest,
)
from app.schemas.legal_template_fields import TemplateFieldConfirmation
from app.services.case_template_analysis import CaseTemplateAnalysis
from app.services.legal_template_workspace import LegalTemplateWorkspace
from app.repositories.legal_template_repository import LegalTemplateRepository


def test_workspace_field_detection_uses_local_engine_for_editable_draft(monkeypatch):
    monkeypatch.setattr(routes.WorkspaceAnalysis, "get_editable_draft",
                        lambda *args: (SimpleNamespace(legal_category="family-matrimonial-law",
                                                       case_type="divorce-petition-draft"),
                                       SimpleNamespace()))
    data = WorkspaceFieldDetectionRequest(version_id=uuid4(), language_code="en",
                                          source_html="<p>Name:</p>")
    result = routes.workspace_field_detection(uuid4(), data, db=None, user=None)
    assert result["findings"][0]["field_key"] == "details.full_name"
    assert result["source_hash"] == sha256(data.source_html.encode()).hexdigest()
    assert result["requires_review"] is True


def test_workspace_confirmation_compiles_server_side_and_binds_source_digest(monkeypatch):
    monkeypatch.setattr(routes.WorkspaceAnalysis, "get_editable_draft", lambda *args: (object(), object()))
    source = "<p>Name:</p>"
    field = {"key": "details.full_name", "label": "Name", "field_type": "text",
             "required": False, "sensitive": False}
    request = WorkspaceFieldConfirmationRequest(
        version_id=uuid4(), source_html=source, source_hash=sha256(source.encode()).hexdigest(),
        field_schema={"schema_version": 1, "fields": [field]},
        insertions=[{"node": 0, "offset": len("Name:"), "key": "details.full_name"}],
    )
    result = routes.workspace_field_confirmation(uuid4(), request, db=None, user=None)
    assert result["content_html"] == "<p>Name: {{details.full_name}}</p>"
    assert result["field_schema"]["fields"][0]["key"] == "details.full_name"

    stale = request.model_copy(update={"source_hash": "0" * 64})
    with pytest.raises(HTTPException) as exc:
        routes.workspace_field_confirmation(uuid4(), stale, db=None, user=None)
    assert exc.value.status_code == 409


def test_workspace_no_fields_requires_explicit_confirmation():
    base = {"version_id": uuid4(), "source_html": "<p>Text only.</p>",
            "source_hash": sha256(b"<p>Text only.</p>").hexdigest(),
            "field_schema": {"schema_version": 1, "fields": []}}
    with pytest.raises(ValueError):
        WorkspaceFieldConfirmationRequest.model_validate(base)
    confirmed = WorkspaceFieldConfirmationRequest.model_validate({**base, "confirm_no_fields": True})
    assert confirmed.confirm_no_fields


def _preparation_context():
    template = SimpleNamespace(id=uuid4(), template_scope="custom", status="draft", created_by=uuid4(),
                               legal_category="family-matrimonial-law",
                               case_type="divorce-petition-draft")
    version = SimpleNamespace(id=uuid4(), language_code="en", original_content_html="<p>Name:</p>",
                              formatted_content_html=None, active_content_variant="original",
                              analysis_status="pending", analysis_content_hash=None,
                              analyzed_at=None, content_html="<p>Name:</p>",
                              field_schema={"schema_version": 1, "fields": []},
                              activated_at=object())
    return template, version


@pytest.mark.parametrize("supporting", [False, True])
def test_automatic_ai_preparation_persists_and_reuses_fields(monkeypatch, supporting):
    from app.services import case_template_analysis as module
    from app.schemas.case import CaseCreationRequest
    from app.services.legal_template_analysis_validation import compile_analysis

    template, version = _preparation_context()
    calls, commits, backups = [], [], []
    monkeypatch.setattr(CaseTemplateAnalysis, "_analysis_lock",
                        staticmethod(lambda *_: nullcontext()))
    for name in ("_load", "_load_supporting"):
        monkeypatch.setattr(CaseTemplateAnalysis, name,
                            staticmethod(lambda *args, **kwargs: (template, version)))
    monkeypatch.setattr(module.TemplateContentStorage, "reopen_for_write", lambda *args: None)
    monkeypatch.setattr(module, "enqueue", lambda *args: backups.append(args))
    def analyze(source, language, *, single_attempt):
        calls.append((source, language, single_attempt))
        result = compile_analysis(source, {
            "field_schema": {"schema_version": 1, "fields": [{
                "key": "details.full_name", "label": "Name", "field_type": "text",
                "required": True, "sensitive": False}]},
            "insertions": [{"node": 0, "offset": 5, "key": "details.full_name"}],
        })
        return {**result, "analysis_content_hash": sha256(source.encode()).hexdigest()}
    monkeypatch.setattr(module, "analyze_template", analyze)
    db = SimpleNamespace(rollback=lambda: None, commit=lambda: commits.append(True))
    request = CaseCreationRequest(case_title="Test", case_type="divorce-petition-draft",
                                  legal_category="family-matrimonial-law",
                                  template={"template_id": template.id, "version_id": version.id})
    def prepare():
        if supporting:
            return CaseTemplateAnalysis.prepare_supporting(db, None, uuid4(), template.id, version.id)
        return CaseTemplateAnalysis.prepare(db, None, uuid4(), request)
    for _ in range(2):
        result = prepare()
        assert result["status"] == "completed"
        assert result["requires_review"] is False
    assert calls == [("<p>Name:</p>", "en", True)]
    assert version.content_html == "<p>Name: {{details.full_name}}</p>"
    assert version.analysis_status == "completed"
    assert version.analyzed_at is not None
    assert len(commits) == len(backups) == 1


@pytest.mark.parametrize("error", [HTTPException(504), HTTPException(429), HTTPException(503)])
def test_ai_failure_leaves_template_pending_without_local_fallback(monkeypatch, error):
    from app.services import case_template_analysis as module

    template, version = _preparation_context()
    monkeypatch.setattr(CaseTemplateAnalysis, "_analysis_lock",
                        staticmethod(lambda *_: nullcontext()))
    monkeypatch.setattr(module, "analyze_template", lambda *args, **kwargs: (_ for _ in ()).throw(error))
    db = SimpleNamespace(rollback=lambda: None, commit=lambda: pytest.fail("Unexpected commit"))
    with pytest.raises(HTTPException) as exc:
        CaseTemplateAnalysis._prepare(db, None, lambda *args, **kwargs: (template, version))
    assert exc.value.status_code == error.status_code
    assert version.analysis_status == "pending"
    assert version.content_html == version.original_content_html
    assert version.analyzed_at is None


def test_template_editor_detect_review_confirm_and_persist_without_ai(monkeypatch):
    template, version = _preparation_context()
    monkeypatch.setattr(routes.WorkspaceAnalysis, "get_editable_draft",
                        lambda *args: (template, version))
    monkeypatch.setattr(LegalTemplateRepository, "get_managed", lambda *args, **kwargs: template)
    source = version.original_content_html
    detection = routes.workspace_field_detection(
        template.id,
        WorkspaceFieldDetectionRequest(version_id=version.id, language_code="en", source_html=source),
        db=None, user=None)
    finding = detection["findings"][0]
    schema = {"schema_version": 1, "fields": [{
        "key": finding["field_key"], "label": finding["label"],
        "field_type": finding["field_type"], "required": False, "sensitive": False,
    }]}
    confirmation = WorkspaceFieldConfirmationRequest(
        version_id=version.id, source_html=source, source_hash=detection["source_hash"],
        field_schema=schema, insertions=[{"node": finding["node"], "offset": finding["end"],
                                           "key": finding["field_key"]}])
    compiled = routes.workspace_field_confirmation(template.id, confirmation, db=None, user=None)
    db = SimpleNamespace(scalar=lambda *_: None, add=lambda *_: None, flush=lambda: None)
    saved = LegalTemplateWorkspace.save_draft(
        db, None, template.id, language_code="en", original_content_html=compiled["content_html"],
        field_schema=compiled["field_schema"])
    assert saved.content_html == "<p>Name: {{details.full_name}}</p>"
    assert saved.field_schema["fields"][0]["key"] == "details.full_name"
    assert saved.analysis_status == "completed"


def test_case_confirmation_replay_is_idempotent_only_for_same_configuration(monkeypatch):
    template, version = _preparation_context()
    source = version.original_content_html
    source_hash = sha256(source.encode()).hexdigest()
    field_schema = {"schema_version": 1, "fields": [{
        "key": "details.full_name", "label": "Name", "field_type": "text",
        "required": False, "sensitive": False,
    }]}
    from app.services.legal_template_analysis_validation import compile_analysis
    compiled = compile_analysis(source, {"field_schema": field_schema, "insertions": [
        {"node": 0, "offset": len("Name:"), "key": "details.full_name"}]})
    version.content_html = compiled["content_html"]
    version.field_schema = compiled["field_schema"]
    version.analysis_status = "completed"
    version.analysis_content_hash = source_hash
    version.analyzed_at = object()
    monkeypatch.setattr(CaseTemplateAnalysis, "_analysis_lock",
                        staticmethod(lambda *_: nullcontext()))
    confirmation = TemplateFieldConfirmation.model_validate({
        "template_id": template.id, "version_id": version.id, "source_hash": source_hash,
        "field_schema": field_schema,
        "insertions": [{"node": 0, "offset": len("Name:"), "key": "details.full_name"}],
    })
    db = SimpleNamespace(rollback=lambda: None)
    result = CaseTemplateAnalysis._confirm_version(
        db, None, confirmation, lambda **kwargs: (template, version))
    assert result["idempotent"] is True

    altered = confirmation.model_copy(update={"field_schema": confirmation.field_schema.model_copy(
        update={"fields": [confirmation.field_schema.fields[0].model_copy(update={"label": "Client Name"})]})})
    with pytest.raises(HTTPException) as exc:
        CaseTemplateAnalysis._confirm_version(db, None, altered, lambda **kwargs: (template, version))
    assert exc.value.status_code == 409
