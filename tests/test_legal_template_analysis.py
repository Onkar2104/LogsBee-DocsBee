"""Regression tests for reusable template analysis."""
import json
import unicodedata
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from app.services import legal_template_analysis as analysis
from app.services.legal_template_analysis_validation import compile_analysis, compile_anchor_analysis
from app.services.legal_template_rendering import render_template


@pytest.fixture(autouse=True)
def disable_retry_sleep(monkeypatch):
    monkeypatch.setattr(analysis.time, "sleep", lambda _: None)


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
    monkeypatch.setattr(analysis.httpx, "post", post)
    result = analysis.analyze_template("<p>Name:</p>", "en")
    assert "{{client.full_name}}" in result["content_html"]
    assert len(result["analysis_content_hash"]) == 64


@pytest.mark.parametrize("status,expected", [(429, 429), (500, 502)])
def test_ai_http_failure(monkeypatch, status, expected):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(gemini_api_key="test", document_ai_timeout_seconds=180, document_ai_fallback_timeout_seconds=60))
    monkeypatch.setattr(analysis.httpx, "post", lambda url, **kw:
                        httpx.Response(status, request=httpx.Request("POST", url)))
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Name:</p>", "en")
    assert exc.value.status_code == expected


def test_ai_timeout(monkeypatch):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(gemini_api_key="test", document_ai_timeout_seconds=180, document_ai_fallback_timeout_seconds=60))
    def post(*args, **kwargs):
        raise httpx.ReadTimeout("timeout")
    monkeypatch.setattr(analysis.httpx, "post", post)
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Name:</p>", "en")
    assert exc.value.status_code == 504


def test_ai_invalid_response(monkeypatch):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(gemini_api_key="test", document_ai_timeout_seconds=180, document_ai_fallback_timeout_seconds=60))
    monkeypatch.setattr(analysis.httpx, "post", lambda url, **kw:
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
    monkeypatch.setattr(analysis.httpx, "post", post)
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
    monkeypatch.setattr(analysis.httpx, "post", post)
    with pytest.raises(HTTPException) as exc:
        analysis.analyze_template("<p>Name:</p>", "en")
    assert exc.value.status_code == expected
    assert len(calls) == count


def test_case_ai_detection_uses_two_bounded_model_attempts(monkeypatch):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(
        gemini_api_key="test", document_ai_timeout_seconds=90,
        document_ai_fallback_timeout_seconds=25))
    calls = []
    monkeypatch.setattr(analysis.httpx, "post", lambda url, **kw: (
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
    monkeypatch.setattr(analysis.time, "sleep", delays.append)

    def post(url, **kwargs):
        timeouts.append(kwargs["timeout"])
        if len(timeouts) == 1:
            raise httpx.ReadTimeout("timeout")
        if len(timeouts) == 2:
            return httpx.Response(503, request=httpx.Request("POST", url))
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(anchor_plan("Name:"))}]}}]})

    monkeypatch.setattr(analysis.httpx, "post", post)
    result = analysis.analyze_template("<p>Name:</p>", "en")
    assert "{{client.full_name}}" in result["content_html"]
    assert [timeout.read for timeout in timeouts] == [90, 25, 25]
    assert all(timeout.connect == 15 for timeout in timeouts)
    assert len(delays) == 2
    assert 1 <= delays[0] <= 1.5
    assert 2 <= delays[1] <= 2.5


@pytest.mark.parametrize("invalid_json,stage,reason", [
    (True, "json_plan", "JSONDecodeError"),
    (False, "compile_plan", "Anchor not found."),
])
def test_ai_failure_diagnostics_do_not_expose_source(monkeypatch, caplog, invalid_json, stage, reason):
    monkeypatch.setattr(analysis, "settings", SimpleNamespace(
        gemini_api_key="secret-test-key", document_ai_timeout_seconds=90,
        document_ai_fallback_timeout_seconds=25))
    data = anchor_plan("Confidential label:")
    data["insertions"][0]["anchor"] = "Absent label:"
    raw = "private-invalid-json" if invalid_json else json.dumps(data)
    monkeypatch.setattr(analysis.httpx, "post", lambda url, **kw:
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
