"""Regression tests for reusable template analysis."""
import asyncio
import json
import unicodedata
from types import SimpleNamespace
from time import perf_counter

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.core.performance import PerformanceMiddleware
from app.services import legal_template_analysis as analysis
from app.services.legal_template_analysis_validation import compile_analysis, compile_anchor_analysis
from app.services.legal_template_rendering import render_template


@pytest.fixture(autouse=True)
def disable_retry_sleep(monkeypatch):
    async def no_backoff(_):
        pass
    monkeypatch.setattr(analysis, "asyncio", SimpleNamespace(
        run=asyncio.run, timeout=asyncio.timeout, sleep=no_backoff))


def mock_provider(monkeypatch, post):
    async def mocked_post(self, *args, **kwargs):
        return post(*args, **kwargs)
    monkeypatch.setattr(analysis.httpx.AsyncClient, "post", mocked_post)


def plan(label, key="client.full_name", **kwargs):
    field = {"key": key, "label": label, "field_type": "text", "required": True}
    field.update(kwargs)
    return {"field_schema": {"schema_version": 1, "fields": [field]},
            "insertions": [{"node": 0, "offset": len(label), "key": key}]}


def anchor_plan(label, key="client.full_name", **kwargs):
    data = plan(label, key, **kwargs)
    data["insertions"] = [{"node": 0, "anchor": label, "key": key}]
    return data


@pytest.mark.parametrize("label,name", [
    ("Name:", "Amit Patil"), ("नाव:", "अमोल पाटील"), ("नाम:", "अमित कुमार"),
])
def test_multilingual_analysis(label, name):
    result = compile_analysis(f"<p>{label}</p>", plan(label))
    rendered = render_template(**result, values={"client.full_name": name})
    assert label in rendered["content_html"]
    assert name in rendered["content_html"]
    assert rendered["ready_to_finalize"]


def test_formatting_preserved():
    result = compile_analysis(
        '<p style="text-align: center"><u>Name:</u></p><ol start="5"><li><p>Facts</p></li></ol>',
        plan("Name:"))
    rendered = render_template(**result, values={"client.full_name": "A & B"})
    assert 'style="text-align: center"' in rendered["content_html"]
    assert '<ol start="5">' in rendered["content_html"]
    assert '<u>' in rendered["content_html"]
    assert 'A &amp; B' in rendered["content_html"]


@pytest.mark.parametrize("html", [
    '<script>alert(1)</script><p>Name:</p>',
    '<p onclick="alert(1)">Name:</p>',
    '<p style="background:url(x)">Name:</p>',
    '<p style="text-align: center" style="text-align: left">Name:</p>',
    '<p>Name:</strong>',
])
def test_unsafe_html_rejected(html):
    with pytest.raises(ValueError):
        compile_analysis(html, plan("Name:"))


@pytest.mark.parametrize("change", [
    {"node": 99}, {"offset": 999}, {"offset": -1},
    {"key": "details.unknown"}, {"offset": True},
])
def test_invalid_insertions(change):
    data = plan("Name:")
    data["insertions"][0].update(change)
    with pytest.raises(ValueError):
        compile_analysis("<p>Name:</p>", data)


def test_duplicate_location():
    data = plan("Name:")
    data["insertions"].append(dict(data["insertions"][0]))
    result = compile_analysis("<p>Name:</p>", data, include_insertions=True)
    assert len(result["insertions"]) == 1
    assert result["content_html"].count("{{client.full_name}}") == 1


@pytest.mark.parametrize("data", [
    plan("Name:", sensitive=True),
    plan("Name:", key="details.aadhaar"),
    plan("Name:", field_type="date"),
])
def test_protected_or_invalid_fields(data):
    with pytest.raises(ValueError):
        compile_analysis("<p>Name:</p>", data)


def test_mocked_ai_success(monkeypatch):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(gemini_api_key="test", document_ai_timeout_seconds=180, document_ai_fallback_timeout_seconds=60))
    def post(url, **kwargs):
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(anchor_plan("Name:"))}]}}]})
    mock_provider(monkeypatch, post)
    result = analysis.analyze_template("<p>Name:</p>", "en")
    assert "{{client.full_name}}" in result["content_html"]
    assert len(result["analysis_content_hash"]) == 64


@pytest.mark.parametrize("status,expected", [(429, 429), (500, 502)])
def test_ai_http_failure(monkeypatch, status, expected):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(gemini_api_key="test", document_ai_timeout_seconds=180, document_ai_fallback_timeout_seconds=60))
    mock_provider(monkeypatch, lambda url, **kw:
                        httpx.Response(status, request=httpx.Request("POST", url)))
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Name:</p>", "en")
    assert exc.value.status_code == expected


def test_ai_timeout(monkeypatch):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(gemini_api_key="test", document_ai_timeout_seconds=180, document_ai_fallback_timeout_seconds=60))
    def post(*args, **kwargs):
        raise httpx.ReadTimeout("timeout")
    mock_provider(monkeypatch, post)
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Name:</p>", "en")
    assert exc.value.status_code == 504


def test_ai_invalid_response(monkeypatch):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(gemini_api_key="test", document_ai_timeout_seconds=180, document_ai_fallback_timeout_seconds=60))
    mock_provider(monkeypatch, lambda url, **kw:
                        httpx.Response(200, request=httpx.Request("POST", url), json={}))
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Name:</p>", "en")
    assert exc.value.status_code == 502


def test_missing_api_key(monkeypatch):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(gemini_api_key=""))
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Name:</p>", "en")
    assert exc.value.status_code == 503


@pytest.mark.parametrize("failures", [0, 1, 2])
def test_ai_fallback_success(monkeypatch, failures):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(gemini_api_key="test", document_ai_timeout_seconds=180, document_ai_fallback_timeout_seconds=60))
    calls = []
    def post(url, **kwargs):
        calls.append(url)
        request = httpx.Request("POST", url)
        if len(calls) <= failures:
            return httpx.Response(503, request=request)
        return httpx.Response(200, request=request, json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(anchor_plan("Name:"))}]}}]})
    mock_provider(monkeypatch, post)
    result = analysis.analyze_template("<p>Name:</p>", "en")
    assert "{{client.full_name}}" in result["content_html"]
    expected = ["gemini-3.5-flash-lite", "gemini-3.6-flash", analysis.GEMINI_MODEL]
    assert len(calls) == failures + 1
    assert all(f"/{model}:generateContent" in url for model, url in zip(expected, calls))


@pytest.mark.parametrize("status,count,expected", [(503, 3, 503), (403, 1, 502), (429, 1, 429)])
def test_ai_bounded_attempts(monkeypatch, status, count, expected):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(gemini_api_key="test", document_ai_timeout_seconds=180, document_ai_fallback_timeout_seconds=60))
    calls = []
    def post(url, **kwargs):
        calls.append(url)
        return httpx.Response(status, request=httpx.Request("POST", url))
    mock_provider(monkeypatch, post)
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Name:</p>", "en")
    assert exc.value.status_code == expected
    assert len(calls) == count


def test_case_ai_detection_uses_two_bounded_model_attempts(monkeypatch):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(
        gemini_api_key="test", document_ai_timeout_seconds=90,
        document_ai_fallback_timeout_seconds=25))
    calls = []
    mock_provider(monkeypatch, lambda url, **kw: (
        calls.append(url) or httpx.Response(503, request=httpx.Request("POST", url))))
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Name:</p>", "en", single_attempt=True)
    assert exc.value.status_code == 503
    assert len(calls) == 2
    assert "gemini-3.5-flash-lite" in calls[0]
    assert "gemini-3.6-flash" in calls[1]


@pytest.mark.parametrize("alias,canonical", [
    ("details.date_of_marriage", "details.marriage_date"),
    ("details.grounds_for_divorce", "details.divorce_grounds"),
    ("details.divorce_reasons", "details.divorce_grounds"),
    ("details.case_number", "case.case_number"),
    ("details.court_name", "case.court_name"),
    ("details.filing_date", "case.filing_date"),
])
def test_canonical_field_alias(alias, canonical):
    data = plan("Fact:", key=alias)
    if canonical == "case.filing_date":
        data["field_schema"]["fields"][0]["field_type"] = "date"
    result = compile_analysis("<p>Fact:</p>", data)
    assert result["field_schema"]["fields"][0]["key"] == canonical
    assert "{{" + canonical + "}}" in result["content_html"]


def test_canonical_collision_rejected():
    data = plan("Fact:", key="details.date_of_marriage")
    data["field_schema"]["fields"].append(
        dict(data["field_schema"]["fields"][0], key="details.marriage_date"))
    with pytest.raises(ValueError, match="canonical field collision"):
        compile_analysis("<p>Fact:</p>", data)


@pytest.mark.parametrize("label", ["पूर्ण नाव", "पूरा नाम", "Full name"])
def test_terminal_colon_position(label):
    result = compile_analysis(f"<p>{label}:</p>", plan(label))
    assert label + ": {{client.full_name}}" in result["content_html"]


def test_ai_offset_inside_english_label_word_moves_after_word_and_colon():
    html = "<p>5. Details of children:</p>"
    data = plan("Details of children:", key="details.children")
    data["field_schema"]["fields"][0]["key"] = "details.children"
    data["insertions"][0].update({"offset": len("5. Details of childre"), "key": "details.children"})

    result = compile_analysis(html, data)

    assert result["content_html"] == "<p>5. Details of children: {{details.children}}</p>"


@pytest.mark.parametrize("label", ["à¤¬à¤¾à¤²à¤•à¤¾à¤‚à¤šà¥‡ à¤¤à¤ªà¤¶à¥€à¤²:", "बच्चों का विवरण:"])
def test_ai_offset_inside_multilingual_word_moves_after_unicode_word(label):
    html = f"<p>{label}</p>"
    data = plan(label, key="details.children")
    data["field_schema"]["fields"][0]["key"] = "details.children"
    marker = next(i for i in range(len(label) - 1)
                  if unicodedata.category(label[i])[0] == "L"
                  and unicodedata.category(label[i + 1])[0] == "L")
    data["insertions"][0].update({"offset": marker + 1, "key": "details.children"})

    result = compile_analysis(html, data)

    assert result["content_html"] == "<p>" + label + " {{details.children}}</p>"


def test_localized_label_preserved():
    result = compile_analysis("<p>विवाहाची तारीख:</p>",
                              plan("विवाहाची तारीख:", key="details.date_of_marriage",
                                   field_type="date"))
    assert result["field_schema"]["fields"][0]["label"] == "विवाहाची तारीख:"
    assert result["field_schema"]["fields"][0]["field_type"] == "date"


def test_configured_timeouts_and_timeout_fallback(monkeypatch):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(
        gemini_api_key="test", document_ai_timeout_seconds=90,
        document_ai_fallback_timeout_seconds=25))
    timeouts = []
    delays = []
    async def track_backoff(delay):
        delays.append(delay)
    monkeypatch.setattr(analysis.asyncio, "sleep", track_backoff)

    def post(url, **kwargs):
        timeouts.append(kwargs["timeout"])
        if len(timeouts) == 1:
            raise httpx.ReadTimeout("timeout")
        if len(timeouts) == 2:
            return httpx.Response(503, request=httpx.Request("POST", url))
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(anchor_plan("Name:"))}]}}]})

    mock_provider(monkeypatch, post)
    result = analysis.analyze_template("<p>Name:</p>", "en")
    assert "{{client.full_name}}" in result["content_html"]
    assert [timeout.read for timeout in timeouts] == [90, 25, 25]
    assert all(timeout.connect == 15 for timeout in timeouts)
    assert len(delays) == 2
    assert 1 <= delays[0] <= 1.5
    assert 2 <= delays[1] <= 2.5


@pytest.mark.parametrize("invalid_json,stage,reason", [
    (True, "json_plan", "JSONDecodeError"),
    (False, "compile_plan", "Invalid anchor reference."),
])
def test_ai_failure_diagnostics_do_not_expose_source(monkeypatch, caplog, invalid_json, stage, reason):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(
        gemini_api_key="secret-test-key", document_ai_timeout_seconds=90,
        document_ai_fallback_timeout_seconds=25))
    data = anchor_plan("Confidential label:")
    data["insertions"][0]["node"] = 99
    raw = "private-invalid-json" if invalid_json else json.dumps(data)
    mock_provider(monkeypatch, lambda url, **kw:
        httpx.Response(200, request=httpx.Request("POST", url), json={
            "candidates": [{"content": {"parts": [{"text": raw}]}}]}))
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Confidential label:</p>", "en", single_attempt=True)
    assert exc.value.status_code == 502
    assert f"stage={stage}" in caplog.text
    assert f"reason={reason}" in caplog.text
    assert "Confidential label" not in caplog.text
    assert "private-invalid-json" not in caplog.text
    assert "secret-test-key" not in caplog.text


@pytest.mark.parametrize("label", ["Name:", "नाव:", "नाम:"])
def test_anchor_multilingual(label):
    result = compile_anchor_analysis(f"<p>{label}</p>", anchor_plan(label))
    assert label + " {{client.full_name}}" in result["content_html"]


@pytest.mark.parametrize("html,anchor,reason", [
    ("<p>Name:</p>", "Missing:", "Anchor not found"),
    ("<p>Name: Name:</p>", "Name:", "Ambiguous anchor"),
    ("<p>Name:</p>", "Na", "safe boundary"),
])
def test_invalid_anchor(html, anchor, reason):
    with pytest.raises(ValueError, match=reason):
        compile_anchor_analysis(html, anchor_plan(anchor))


def test_distinct_anchors_in_same_node():
    data = anchor_plan("Applicant:")
    data["field_schema"]["fields"].append({
        "key": "details.other_name", "label": "Respondent", "field_type": "text"})
    data["insertions"].append({"node": 0, "anchor": "Respondent:", "key": "details.other_name"})
    result = compile_anchor_analysis("<p>Applicant: ___ Respondent: ___</p>", data)
    assert "Applicant: {{client.full_name}}" in result["content_html"]
    assert "Respondent: {{details.other_name}}" in result["content_html"]
    data["insertions"][1]["anchor"] = "Applicant:"
    with pytest.raises(ValueError, match="Overlapping insertion locations"):
        compile_anchor_analysis("<p>Applicant: ___ Respondent: ___</p>", data)


def test_repeated_anchors_are_scoped_to_the_exact_node():
    data = anchor_plan("Name:")
    data["insertions"][0]["node"] = 1
    result = compile_anchor_analysis("<p>Name:</p><p>Name:</p>", data)
    assert result["content_html"] == "<p>Name:</p><p>Name: {{client.full_name}}</p>"


@pytest.mark.parametrize("selector", [{"occurrence": 2}, {"context_before": "Respondent "},
                                     {"occurrence": 2, "context_after": " ______"}])
def test_repeated_anchors_in_one_node_resolve_to_the_intended_party(selector):
    html = "<p>Petitioner Name: ___\nRespondent Name: ______</p>"
    data = anchor_plan("Name:", "details.respondent_full_name")
    data["insertions"][0].update(selector)
    data["field_schema"]["fields"].append({
        "key": "client.full_name", "label": "Petitioner name", "field_type": "text"})
    data["insertions"].append({
        "node": 0, "anchor": "Name:", "occurrence": 1,
        "context_before": "Petitioner ", "key": "client.full_name"})
    compiled = compile_anchor_analysis(html, data)["content_html"]
    assert compiled == (
        "<p>Petitioner Name: {{client.full_name}} ___\n"
        "Respondent Name: {{details.respondent_full_name}} ______</p>")


@pytest.mark.parametrize("selector", [
    {"occurrence": 3}, {"occurrence": 0}, {"occurrence": True}, {"occurrence": "1"},
    {"occurrence": 1, "context_before": "Respondent "}, {"context_after": "another value"},
    {"context_after": " ___"},
])
def test_incorrect_or_insufficient_anchor_selectors_are_rejected(selector):
    data = anchor_plan("Name:", "details.respondent_full_name")
    data["insertions"][0].update(selector)
    with pytest.raises(ValueError):
        compile_anchor_analysis("<p>Petitioner Name: ___ Respondent Name: ___</p>", data)


def test_repeated_placeholders_for_same_fact_and_multilingual_roles():
    html = "<p>अर्जदाराचे नाव: ___\nप्रतिवादीचे नाव: ___\nअर्जदाराचे नाव: ___</p>"
    data = anchor_plan("नाव:")
    data["insertions"][0]["context_before"] = "अर्जदाराचे "
    data["insertions"][0]["occurrence"] = 1
    data["field_schema"]["fields"].append({
        "key": "details.respondent_full_name", "label": "प्रतिवादीचे नाव", "field_type": "text"})
    data["insertions"].extend([
        {"node": 0, "anchor": "नाव:", "context_before": "प्रतिवादीचे ", "key": "details.respondent_full_name"},
        {"node": 0, "anchor": "नाव:", "occurrence": 3, "key": "client.full_name"},
    ])
    result = compile_anchor_analysis(html, data)
    rendered = render_template(**result, values={
        "client.full_name": "अमोल पाटील", "details.respondent_full_name": "सीमा पाटील"})
    assert rendered["content_html"].count("अर्जदाराचे नाव: अमोल पाटील") == 2
    assert rendered["content_html"].count("प्रतिवादीचे नाव: सीमा पाटील") == 1
    assert len(result["field_schema"]["fields"]) == 2


def test_table_analysis_preserves_original_markup_entities_and_text():
    html = ("<TABLE>\r\n<tbody><tr><th scope='row'>Opposite&nbsp;party</th>"
            "<td colspan='2'><strong>Name&#x3A;</strong><br />&#95;&#95;&#95;</td></tr></tbody></TABLE>")
    data = anchor_plan("Name:", "details.opposite_party_full_name")
    data["insertions"][0]["node"] = 2
    result = compile_anchor_analysis(html, data)
    assert result["content_html"] == html.replace("&#x3A;", "&#x3A; {{details.opposite_party_full_name}}")
    rendered = render_template(**result, values={"details.opposite_party_full_name": "A & B"})
    assert '<td colspan="2"><strong>Name: A &amp; B</strong><br>___</td>' in rendered["content_html"]


def test_anchor_cannot_split_an_html_entity():
    data = anchor_plan("∩")
    with pytest.raises(ValueError, match="splits an HTML character reference"):
        compile_anchor_analysis("<p>&caps;</p>", data)


def test_safe_anchor_after_full_underscore_marker_preserves_the_marker():
    result = compile_anchor_analysis("<p>Case number: ___</p>", anchor_plan("Case number: ___", "case.case_number"))
    assert result["content_html"] == "<p>Case number: ___ {{case.case_number}}</p>"


def test_anchor_for_partly_printed_year_must_include_the_entire_blank():
    key = "details.petition_year"
    html = "<p>Case of 20__ at the court.</p>"
    with pytest.raises(ValueError, match="full blank marker"):
        compile_anchor_analysis(html, anchor_plan("Case of 20", key, field_type="integer"))
    result = compile_anchor_analysis(html, anchor_plan("Case of 20__", key, field_type="integer"))
    assert result["content_html"] == "<p>Case of 20__ {{details.petition_year}} at the court.</p>"


def model_plan(url, data):
    return httpx.Response(200, request=httpx.Request("POST", url), json={
        "candidates": [{"content": {"parts": [{"text": json.dumps(data)}]}}]})


def case_settings(monkeypatch):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(
        gemini_api_key="test", document_ai_timeout_seconds=180, document_ai_fallback_timeout_seconds=60))


def test_invalid_anchor_gets_one_targeted_same_model_correction(monkeypatch):
    case_settings(monkeypatch)
    calls = []
    invalid = anchor_plan("Name:", "details.respondent_full_name")
    invalid["insertions"][0]["node"] = 99
    fixed = anchor_plan("Petitioner Name: ___ Respondent Name:", "details.respondent_full_name")
    def post(url, **kwargs):
        calls.append((url, kwargs["json"]))
        return model_plan(url, invalid if len(calls) == 1 else fixed)
    mock_provider(monkeypatch, post)
    result = analysis.analyze_template("<p>Petitioner Name: ___ Respondent Name: ___</p>", "en",
                                       single_attempt=True)
    assert len(calls) == 2 and calls[0][0] == calls[1][0]
    feedback = json.loads(calls[1][1]["contents"][0]["parts"][-1]["text"])
    assert feedback["stage"] == "compile_plan"
    assert feedback["reason"] == "Invalid anchor reference."
    assert feedback["previous_plan"] == invalid
    assert "Respondent Name: {{details.respondent_full_name}}" in result["content_html"]


def test_provider_truncation_cannot_save_a_partial_anchor_plan(monkeypatch, caplog):
    case_settings(monkeypatch)
    calls = []
    def post(url, **kwargs):
        calls.append(url)
        content = {"parts": [{"text": json.dumps(anchor_plan("Name:"))}]}
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "candidates": [{"content": content, "finishReason": "MAX_TOKENS"}]})
    mock_provider(monkeypatch, post)
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Name:</p>", "en", single_attempt=True)
    assert (exc.value.status_code, exc.value.detail) == (502, analysis.PLAN_FAILURE)
    assert len(calls) == 3 and calls[0] == calls[1] and calls[1] != calls[2]
    assert "reason=Provider truncated the field plan." in caplog.text


def test_partial_blank_gets_targeted_anchor_feedback(monkeypatch):
    case_settings(monkeypatch)
    calls = []
    key = "details.petition_year"
    def post(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            invalid = anchor_plan("Petition year", key, field_type="integer")
            invalid["insertions"][0]["anchor"] = "Case of 20"
            return model_plan(url, invalid)
        feedback = json.loads(kwargs["json"]["contents"][0]["parts"][-1]["text"])
        assert feedback["reason"] == "Anchor ends before the full blank marker."
        assert "exact source anchors" in feedback["hint"]
        return model_plan(url, anchor_plan("Case of 20__", key, field_type="integer"))
    mock_provider(monkeypatch, post)
    assert analysis.analyze_template("<p>Case of 20__ at the court.</p>", "en", single_attempt=True)[
        "content_html"] == "<p>Case of 20__ {{details.petition_year}} at the court.</p>"
    assert len(calls) == 2 and calls[0] == calls[1]


def test_correction_cannot_omit_fields_and_only_one_correction_is_attempted(monkeypatch, caplog):
    case_settings(monkeypatch)
    calls = []
    def post(url, **kwargs):
        calls.append(url)
        invalid = anchor_plan("Name:")
        invalid["insertions"][0]["node"] = 99
        empty = {"field_schema": {"schema_version": 1, "fields": []}, "insertions": []}
        return model_plan(url, empty if len(calls) == 2 else invalid)
    mock_provider(monkeypatch, post)
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Name: ___ Name: ___</p>", "en", single_attempt=True)
    assert (exc.value.status_code, exc.value.detail) == (502, analysis.PLAN_FAILURE)
    assert len(calls) == 3 and calls[0] == calls[1] and calls[1] != calls[2]
    assert "reason=Correction omitted a previously identified field." in caplog.text


def test_budget_cancels_slow_provider_and_does_not_start_another_attempt(monkeypatch):
    case_settings(monkeypatch)
    calls = []
    async def respond(request):
        calls.append(request.url)
        await asyncio.sleep(5)
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(analysis.httpx, "AsyncClient", lambda: client)
    started = perf_counter()
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Name:</p>", "en", single_attempt=True,
                                  deadline=analysis.time.monotonic() + 0.75)
    assert (exc.value.status_code, exc.value.detail) == (504, analysis.TIMEOUT_FAILURE)
    assert len(calls) == 1
    assert perf_counter() - started < 3


def test_server_timing_counts_provider_retries_and_compilation(monkeypatch):
    case_settings(monkeypatch)
    monkeypatch.setenv("PERFORMANCE_TIMING_ENABLED", "true")
    calls = []
    async def post(self, url, **kwargs):
        calls.append(url)
        await asyncio.sleep(0.01)
        data = anchor_plan("Name: ___ Name:")
        if len(calls) == 1:
            data["insertions"][0]["node"] = 99
        return model_plan(url, data)
    monkeypatch.setattr(analysis.httpx.AsyncClient, "post", post)
    app = FastAPI()
    app.add_middleware(PerformanceMiddleware)
    @app.get("/analyze")
    def analyze():
        return analysis.analyze_template("<p>Name: ___ Name: ___</p>", "en", single_attempt=True)
    response = TestClient(app).get("/analyze")
    assert response.status_code == 200
    timing = response.headers["server-timing"]
    assert 'gemini_ai_calls;desc="2"' in timing
    assert 'gemini_retry_calls;desc="1"' in timing
    assert 'gemini_compile_calls;desc="2"' in timing
    durations = {name: float(metric.split(";dur=")[1]) for metric in timing.split(", ")
                 if ";dur=" in metric for name in [metric.split(";")[0]]}
    assert durations["gemini_ai"] >= 15
    assert durations["gemini_ai"] > durations["gemini_retry"] >= 6
    assert durations["gemini_compile"] > 0


def test_ai_contract_uses_anchors_and_distinct_party_locations(monkeypatch):
    case_settings(monkeypatch)
    html = "<p>Petitioner Name: ___ Respondent Name: ___</p>"
    data = anchor_plan("Petitioner Name:")
    data["field_schema"]["fields"].append({
        "key": "details.respondent_full_name", "label": "Respondent name", "field_type": "text"})
    data["insertions"].append({"node": 0, "anchor": "Respondent Name:",
                               "key": "details.respondent_full_name"})
    def post(url, **kwargs):
        schema = kwargs["json"]["generationConfig"]["responseSchema"]["properties"]["insertions"]["items"]
        assert schema["required"] == ["node", "anchor", "key"]
        assert "offset" not in schema["properties"]
        return model_plan(url, data)
    mock_provider(monkeypatch, post)
    result = analysis.analyze_template(html, "en", single_attempt=True)
    assert "Petitioner Name: {{client.full_name}}" in result["content_html"]
    assert "Respondent Name: {{details.respondent_full_name}}" in result["content_html"]


def test_ai_collision_feedback_identifies_both_offsets_without_relocation(monkeypatch):
    case_settings(monkeypatch)
    html = "<p>Petitioner Name: ___ Respondent Name: ___</p>"
    data = anchor_plan("Petitioner Name:")
    data["field_schema"]["fields"].append({
        "key": "details.respondent_full_name", "label": "Respondent name", "field_type": "text"})
    data["insertions"].append({"node": 0, "anchor": "Petitioner Name:",
                               "key": "details.respondent_full_name"})
    calls = []
    def post(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            return model_plan(url, data)
        feedback = json.loads(kwargs["json"]["contents"][0]["parts"][-1]["text"])
        assert feedback["reason"] == "Overlapping insertion locations."
        assert feedback["location"] == {
            "insertion_index": 1, "previous_insertion_index": 0, "node": 0,
            "offset": 16, "previous_offset": 16, "resolved_offset": 16}
        data["insertions"][1]["anchor"] = "Respondent Name:"
        return model_plan(url, data)
    mock_provider(monkeypatch, post)
    result = analysis.analyze_template(html, "en", single_attempt=True)
    assert len(calls) == 2
    assert "Petitioner Name: {{client.full_name}}" in result["content_html"]
    assert "Respondent Name: {{details.respondent_full_name}}" in result["content_html"]


def test_ai_interior_offset_is_rejected_instead_of_moving_to_node_end(monkeypatch):
    case_settings(monkeypatch)
    html = "<p>Petitioner Name: ___ Respondent Name: ___</p>"
    data = anchor_plan("Petitioner Name:")
    data["insertions"][0]["anchor"] = "Pe"
    calls = []
    def post(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            return model_plan(url, data)
        feedback = json.loads(kwargs["json"]["contents"][0]["parts"][-1]["text"])
        assert feedback["reason"] == "Anchor does not end at a safe boundary."
        assert feedback["location"]["insertion_index"] == 0
        data["insertions"][0]["anchor"] = "Petitioner Name:"
        return model_plan(url, data)
    mock_provider(monkeypatch, post)
    result = analysis.analyze_template(html, "en", single_attempt=True)
    assert len(calls) == 2
    assert "Petitioner Name: {{client.full_name}}" in result["content_html"]
    assert result["content_html"].endswith("Respondent Name: ___</p>")


def test_case_attempt_budgets_reserve_fallback(monkeypatch):
    case_settings(monkeypatch)
    calls = []

    async def request(client, model, payload, timeout, budget, *, retry):
        calls.append((model, budget))
        data = anchor_plan("Missing:" if len(calls) < 3 else "Name:")
        return model_plan("https://example.com", data)

    monkeypatch.setattr(analysis, "_request", request)
    result = analysis.analyze_template("<p>Name:</p>", "en", single_attempt=True)
    assert "{{client.full_name}}" in result["content_html"]
    assert len(calls) == 3
    assert calls[0][1] <= 8
    assert calls[1][1] <= 5
    assert calls[2][1] >= 15
    assert calls[2][0] == "gemini-3.6-flash"


@pytest.mark.parametrize("case_preparation", [True, False])
def test_thinking_override_is_scoped_to_case_fallback(monkeypatch, case_preparation):
    case_settings(monkeypatch)
    calls = []

    async def request(client, model, payload, timeout, budget, *, retry):
        calls.append((model, payload["generationConfig"]))
        if len(calls) == 1:
            return httpx.Response(503, request=httpx.Request("POST", "https://example.com"))
        return model_plan("https://example.com", anchor_plan("Name:"))

    monkeypatch.setattr(analysis, "_request", request)
    result = analysis.analyze_template("<p>Name:</p>", "en", single_attempt=case_preparation)
    assert "{{client.full_name}}" in result["content_html"]
    assert len(calls) == 2
    assert calls[0][0] == "gemini-3.5-flash-lite"
    assert "thinkingConfig" not in calls[0][1]
    assert calls[1][0] == "gemini-3.6-flash"
    if case_preparation:
        assert calls[1][1]["thinkingConfig"] == {"thinkingLevel": "minimal"}
    else:
        assert "thinkingConfig" not in calls[1][1]
    assert calls[0][1]["responseSchema"] == calls[1][1]["responseSchema"]
