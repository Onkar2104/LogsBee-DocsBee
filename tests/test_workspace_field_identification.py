"""Automatic AI template preparation regression tests."""
from hashlib import sha256
from contextlib import nullcontext
import json
from time import monotonic
from uuid import uuid4
from types import SimpleNamespace
import pytest
import httpx
from fastapi import HTTPException
from app.services.case_template_analysis import CaseTemplateAnalysis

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
    from app.services.legal_template_analysis import settings
    from app.schemas.case import CaseCreationRequest

    template, version = _preparation_context()
    calls, commits, backups = [], [], []
    monkeypatch.setattr(CaseTemplateAnalysis, "_analysis_lock",
                        staticmethod(lambda *_: nullcontext()))
    for name in ("_load", "_load_supporting"):
        monkeypatch.setattr(CaseTemplateAnalysis, name,
                            staticmethod(lambda *args, **kwargs: (template, version)))
    monkeypatch.setattr(module.TemplateContentStorage, "reopen_for_write", lambda *args: None)
    monkeypatch.setattr(module, "enqueue", lambda *args: backups.append(args))
    analyze = module.analyze_template

    def check_deadline(source, language, *, single_attempt, deadline):
        assert 0 < deadline - monotonic() <= 30
        return analyze(source, language, single_attempt=single_attempt, deadline=deadline)

    async def post(_client, url, **kwargs):
        source = json.loads(kwargs["json"]["contents"][0]["parts"][0]["text"])
        calls.append(source)
        plan = {"source": source["source"], "fields": [{
            "key": "details.full_name", "label": "Name", "field_type": "text",
            "required": True, "sensitive": False, "refs": [0],
        }]}
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(plan)}]}}],
        })

    monkeypatch.setattr(settings, "gemini_api_key", "synthetic-test-key")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(module, "analyze_template", check_deadline)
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
    assert len(calls) == 1
    assert calls[0]["source"] == sha256(b"<p>Name:</p>").hexdigest()
    assert calls[0]["content"] == ["<p>", ["Name:", 0], "</p>"]
    assert version.content_html == "<p>Name: {{details.full_name}}</p>"
    assert version.analysis_status == "completed"
    assert version.analyzed_at is not None
    assert len(commits) == len(backups) == 1


def test_source_edit_during_analysis_rejects_write(monkeypatch):
    from app.services import case_template_analysis as module

    template, version = _preparation_context()
    monkeypatch.setattr(CaseTemplateAnalysis, "_analysis_lock",
                        staticmethod(lambda *_: nullcontext()))
    monkeypatch.setattr(CaseTemplateAnalysis, "_analysis_lock",
                        staticmethod(lambda *_: nullcontext()))

    def analyze(source, *_args, **_kwargs):
        version.original_content_html = "<p>Updated name:</p>"
        return {
            "analysis_content_hash": sha256(source.encode()).hexdigest(),
            "content_html": "<p>Name: {{client.full_name}}</p>",
            "field_schema": {"schema_version": 1, "fields": [{
                "key": "client.full_name", "label": "Name", "field_type": "text",
            }]},
        }

    monkeypatch.setattr(module, "analyze_template", analyze)
    db = SimpleNamespace(rollback=lambda: None, commit=lambda: pytest.fail("Unexpected commit"))
    with pytest.raises(HTTPException) as exc:
        CaseTemplateAnalysis._prepare(db, None, lambda *args, **kwargs: (template, version))
    assert exc.value.status_code == 409
    assert version.original_content_html == "<p>Updated name:</p>"
    assert version.analysis_status == "pending"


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


def test_predeclared_repeated_placeholders_stay_available_without_provider_calls(monkeypatch):
    from app.services import case_template_analysis as module

    template, version = _preparation_context()
    version.original_content_html = "<p>{{client.full_name}} appears twice: {{client.full_name}}</p>"
    version.field_schema = {"schema_version": 1, "fields": [{
        "key": "client.full_name", "label": "Name", "field_type": "text"}]}
    monkeypatch.setattr(CaseTemplateAnalysis, "_analysis_lock", staticmethod(lambda *_: nullcontext()))
    monkeypatch.setattr(module, "analyze_template", lambda *args, **kwargs: pytest.fail("Unexpected provider call"))
    monkeypatch.setattr(module.TemplateContentStorage, "reopen_for_write", lambda *args: None)
    monkeypatch.setattr(module, "enqueue", lambda *args: None)
    db = SimpleNamespace(rollback=lambda: None, commit=lambda: None)
    assert CaseTemplateAnalysis._prepare(db, None, lambda *args, **kwargs: (template, version))["status"] == "completed"
    assert version.content_html == version.original_content_html
    assert version.content_html.count("{{client.full_name}}") == 2


