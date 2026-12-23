import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.routes import cases
from app.core.api_errors import install_api_errors
from app.core.config import Settings, settings
from app.services import gemini_client
from app.services.client_service import ClientService
from app.services.document_formatting_service import DocumentFormattingService
from app.services.gemini_quota import Admission, PROJECT_TARGET, provider_error, quota_cooldowns
from app.services.legal_document_catalog import get_legal_context
from app.services.legal_template_analysis import analyze_template
from app.services.legal_template_translation import LegalTemplateTranslation, TranslationSource

PRIMARY = "gemini-3.8-flash"
FLASH = "gemini-3.6-flash"
LITE = "gemini-3.5-flash-lite"
MODELS = (PRIMARY, FLASH, LITE)
SOURCE = "Original case notes."
REQUEST = httpx.Request("POST", "https://example.test")


def provider_response(status, json_data=None, headers=None):
    return httpx.Response(status, json=json_data, headers=headers, request=REQUEST)


def quota_response(limit=None, *, model_dimension=True, delay=None, status=429, headers=None):
    details = []
    if limit:
        dimensions = {"model": PRIMARY} if model_dimension else {}
        details.append({"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{
            "quotaId": limit, "quotaDimensions": dimensions, "subject": "projects/123",
        }]})
    if delay:
        details.append({"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay})
    return provider_response(status, {"error": {
        "status": "RESOURCE_EXHAUSTED", "message": "private provider body", "details": details,
    }}, headers)


def good_result(text=SOURCE, *, ids=None, finish="STOP"):
    block = {"type": "paragraph", "text": text}
    if ids:
        block["source_segment_ids"] = ids
    return structured_result({"blocks": [block]}, finish=finish)


def structured_result(result, *, finish="STOP"):
    return provider_response(200, {"candidates": [{
        "finishReason": finish,
        "content": {"parts": [{"text": json.dumps(result, ensure_ascii=False)}]},
    }]})


class TestQuotaStore:
    __test__ = False

    def __init__(self):
        self.cooldowns = {}

    def admit(self, model, _lease_seconds):
        cooldown = self.cooldowns.get(PROJECT_TARGET) or self.cooldowns.get(model)
        if cooldown:
            return Admission(datetime.now(UTC), blocked=cooldown.classification,
                             wait=cooldown.seconds, retry_known=cooldown.retry_known)
        return Admission(datetime.now(UTC))

    def finish(self, _model, _admission, cooldowns, **_kwargs):
        self.cooldowns.update(cooldowns)


@pytest.fixture
def quota_store(monkeypatch):
    store = TestQuotaStore()
    monkeypatch.setattr(settings, "gemini_api_key", "synthetic-key")
    monkeypatch.setattr(settings, "gemini_quota_management_enabled", True)
    monkeypatch.setattr(settings, "gemini_quota_project_id", "synthetic-project")
    monkeypatch.setattr(gemini_client, "PostgresGeminiQuota", lambda *_: store)
    return store


def mock_provider(monkeypatch, *responses):
    calls = []
    queued = iter(responses)

    async def post(_client, url, **kwargs):
        calls.append((url.split("/")[-1].split(":")[0], kwargs["json"]))
        response = next(queued)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return calls


def names(calls):
    return [model for model, _ in calls]


@pytest.mark.parametrize("quota_count", [0, 1, 2])
def test_formatting_uses_next_eligible_model_and_same_validation(monkeypatch, quota_store, quota_count, caplog):
    counters = [quota_response("GenerateRequestsPerDayPerProjectPerModel") for _ in range(quota_count)]
    calls = mock_provider(monkeypatch, *counters, good_result())
    with caplog.at_level("INFO", logger=gemini_client.__name__):
        _, html = DocumentFormattingService.format_transcript(SOURCE, operation="case_draft")
    assert SOURCE in html
    assert names(calls) == list(MODELS[:quota_count + 1])
    assert all(payload == calls[0][1] for _, payload in calls)
    assert f"successful_model={MODELS[quota_count]}" in caplog.text
    assert "private provider body" not in caplog.text
    assert SOURCE not in caplog.text
    assert "synthetic-key" not in caplog.text


def test_all_models_exhausted_skip_same_project_on_subsequent_request(monkeypatch, quota_store):
    calls = mock_provider(monkeypatch, *(quota_response(delay="30s") for _ in MODELS))
    for _ in range(2):
        with pytest.raises(HTTPException) as exc:
            DocumentFormattingService.format_transcript(SOURCE)
        assert exc.value.status_code == 429
        assert exc.value.code == "AI_QUOTA_EXHAUSTED"
        assert 0 < int(exc.value.headers["Retry-After"]) <= 30
    assert names(calls) == list(MODELS)


def test_project_failure_skips_fallbacks_and_other_operations(monkeypatch, quota_store):
    calls = mock_provider(monkeypatch, quota_response("RequestsPerMinutePerProject", model_dimension=False))
    with pytest.raises(HTTPException) as exc:
        DocumentFormattingService.format_transcript(SOURCE)
    assert exc.value.status_code == 429
    assert exc.value.headers is None
    with pytest.raises(HTTPException) as exc:
        analyze_template("<p>Name:</p>", "en", single_attempt=True)
    assert exc.value.status_code == 429
    assert names(calls) == [PRIMARY]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_invalid_request_or_credentials_do_not_trigger_fallback(monkeypatch, quota_store, status):
    calls = mock_provider(monkeypatch, quota_response(status=status))
    with pytest.raises(HTTPException) as exc:
        DocumentFormattingService.format_transcript(SOURCE)
    assert exc.value.status_code == 502
    assert names(calls) == [PRIMARY]
    assert not quota_store.cooldowns


@pytest.mark.parametrize("result", [good_result(finish="SAFETY"), good_result(finish="MAX_TOKENS"),
                                     structured_result({"blocks": []})])
def test_invalid_fallback_is_rejected(monkeypatch, quota_store, result):
    calls = mock_provider(monkeypatch, quota_response(), result)
    with pytest.raises(HTTPException) as exc:
        DocumentFormattingService.format_transcript(SOURCE, operation="case_draft")
    assert exc.value.status_code == 502
    assert names(calls) == [PRIMARY, FLASH]


def test_legal_drafting_and_continuation_exclude_flash_lite(monkeypatch, quota_store):
    calls = mock_provider(monkeypatch, quota_response(), quota_response())
    with pytest.raises(HTTPException) as exc:
        DocumentFormattingService.format_transcript(
            SOURCE, legal_context=get_legal_context("IN", "family-matrimonial-law", "divorce-petition-draft"),
            drafting_mode=True,
            document_mode="draft", additional_legal_details={"date": "Synthetic date"},
        )
    assert exc.value.status_code == 429
    assert names(calls) == [PRIMARY, FLASH]


def test_legal_configuration_rejects_unqualified_models():
    params = {key: getattr(settings, key) for key in Settings.model_fields}
    for model in (LITE, "gemini-helium"):
        with pytest.raises(ValueError, match="unsupported model"):
            Settings(**{**params, "gemini_legal_draft_models": model})


def test_correction_429_moves_to_next_model_and_validates(monkeypatch, quota_store):
    valid = good_result(ids=["SOURCE_SEGMENT_0001"])
    calls = mock_provider(monkeypatch, good_result(), quota_response(), valid)
    _, html = DocumentFormattingService.format_transcript(SOURCE, document_mode="draft")
    assert SOURCE in html
    assert names(calls) == [PRIMARY, PRIMARY, FLASH]
    assert quota_store.cooldowns[PRIMARY].classification == "unknown"
    assert calls[1][1] == calls[2][1]


def test_maximum_attempts_include_primary_retry_and_correction(monkeypatch, quota_store):
    monkeypatch.setattr(settings, "gemini_max_attempts", 2)
    monkeypatch.setattr("app.services.document_formatting_service.time.sleep", lambda _: None)
    calls = mock_provider(monkeypatch, provider_response(503), good_result())
    structured, _ = DocumentFormattingService.format_transcript(SOURCE, document_mode="draft")
    assert structured["formatting_fallback"] is True
    assert names(calls) == [PRIMARY, PRIMARY]


def test_budget_cancels_streaming_or_slow_provider_before_fallback(monkeypatch, quota_store):
    monkeypatch.setattr(settings, "gemini_case_draft_budget_seconds", 0.2)
    calls = []

    async def slow(_client, *_args, **_kwargs):
        calls.append("started")
        try:
            await asyncio.sleep(1)
        finally:
            calls.append("cancelled")

    class SlowClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        post = slow

    monkeypatch.setattr(httpx, "AsyncClient", SlowClient)
    with pytest.raises(HTTPException) as exc:
        DocumentFormattingService.format_transcript(SOURCE, operation="case_draft")
    assert exc.value.status_code == 504
    assert calls == ["started", "cancelled"]


def test_field_identification_lite_first_after_quota_and_case_thinking(monkeypatch, quota_store):
    fields = {"schema_version": 1, "fields": [
        {"key": "client.full_name", "field_type": "text", "label": "Full name", "required": True}
    ]}
    plan = {"field_schema": fields, "insertions": [{"node": 0, "anchor": "Name:", "key": "client.full_name"}]}
    calls = mock_provider(monkeypatch, quota_response(), structured_result(plan))
    result = analyze_template("<p>Name:</p>", "en", single_attempt=True)
    assert "{{client.full_name}}" in result["content_html"]
    assert names(calls) == [LITE, FLASH]
    assert "thinkingConfig" not in calls[0][1]["generationConfig"]
    assert calls[1][1]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}


def test_translation_quota_fallback_keeps_placeholder_validation(monkeypatch, quota_store):
    monkeypatch.setattr(settings, "gemini_template_translation_models", f"{PRIMARY},{FLASH}")
    fields = {"schema_version": 1, "fields": [
        {"key": "client.full_name", "field_type": "text", "label": "Full name", "required": True}
    ]}
    source = TranslationSource(uuid4(), "synthetic", "en", "<p>Name: {{client.full_name}}</p>", fields)
    translated = {"content_html": "<p>नाम: {{client.full_name}}</p>", "field_schema": fields}
    calls = mock_provider(monkeypatch, quota_response(), structured_result(translated))
    result = LegalTemplateTranslation._translate(source, "hi")
    assert result["content_html"] == translated["content_html"]
    assert result["review_status"] == "draft"
    assert names(calls) == [PRIMARY, FLASH]


@pytest.mark.parametrize("exhausted", [False, True])
def test_case_draft_api_is_stateless_on_fallback_and_total_exhaustion(monkeypatch, quota_store, exhausted):
    app = FastAPI()
    install_api_errors(app)
    app.include_router(cases.router)
    db = Mock()
    user = SimpleNamespace(id=str(uuid4()))
    app.dependency_overrides[cases.get_db] = lambda: db
    app.dependency_overrides[cases.get_current_user] = lambda: user
    monkeypatch.setattr(ClientService, "get_visible", Mock(return_value=object()))
    monkeypatch.setattr(ClientService, "require_permission", Mock())
    monkeypatch.setattr(cases.CaseService, "require_active", Mock())
    outcomes = [quota_response()] * 3 if exhausted else [quota_response(), good_result()]
    calls = mock_provider(monkeypatch, *outcomes)
    response = TestClient(app).post(f"/clients/{uuid4()}/cases/draft-format", json={
        "title": "Case draft", "content": f"<p>{SOURCE}</p>",
    })
    if exhausted:
        assert response.status_code == 429
        assert response.json()["code"] == "AI_QUOTA_EXHAUSTED"
        assert response.headers["X-Request-ID"] == response.json()["request_id"]
        assert SOURCE not in response.text and "private provider body" not in response.text
    else:
        assert response.status_code == 200
        assert SOURCE in response.json()["content_html"]
    assert names(calls) == list(MODELS[:len(outcomes)])
    db.rollback.assert_called_once()
    db.add.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize(("month", "day", "hour", "expected_hours"), [(3, 8, 8, 23), (11, 1, 7, 25)])
def test_daily_reset_uses_pacific_midnight_across_dst(month, day, hour, expected_hours):
    now = datetime(2026, month, day, hour, tzinfo=UTC)
    response = quota_response("GenerateRequestsPerDayPerProjectPerModel", delay="20s")
    cooldown = quota_cooldowns(response, provider_error(response), PRIMARY, settings, now)[PRIMARY]
    assert cooldown.classification == "daily"
    assert cooldown.seconds == expected_hours * 3600
    assert cooldown.retry_known


def test_structured_retry_and_http_date_use_longest_wait():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    response = quota_response("GenerateRequestsPerMinutePerProjectPerModel", delay="65.5s", headers={
        "Retry-After": format_datetime(now + timedelta(seconds=90), usegmt=True),
    })
    result = quota_cooldowns(response, provider_error(response), PRIMARY, settings, now)[PRIMARY]
    assert (result.classification, result.seconds, result.retry_known) == ("temporary", 90, True)


def test_ambiguous_429_and_invalid_retry_hint_remain_unknown():
    response = quota_response(headers={"Retry-After": "unexpected text"}, delay="-1s")
    result = quota_cooldowns(response, provider_error(response), PRIMARY, settings, datetime.now(UTC))[PRIMARY]
    assert result.classification == "unknown"
    assert result.seconds == settings.gemini_unknown_cooldown_seconds
    assert not result.retry_known


def test_http_503_resource_exhausted_is_still_recognized_as_quota():
    response = quota_response(status=503, headers={"Retry-After": "72"})
    result = quota_cooldowns(response, provider_error(response), PRIMARY, settings, datetime.now(UTC))[PRIMARY]
    assert (result.classification, result.seconds, result.retry_known) == ("unknown", 72, True)
