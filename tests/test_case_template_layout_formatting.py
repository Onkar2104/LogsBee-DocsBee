import json
from unittest.mock import Mock

import httpx
import pytest

from app.services import document_formatting_service as service

Formatter = service.DocumentFormattingService
CONTEXT = {"document_type_id": "divorce-petition-draft"}
SOURCE = "विवाह विच्छेदासाठी अर्ज\nअर्जदार: [नाव]\nदिनांक: 12/05/2025"



def mock_provider(monkeypatch, post):
    async def mocked_post(_client, *args, **kwargs):
        return post(*args, **kwargs)

    monkeypatch.setattr(service.httpx.AsyncClient, "post", mocked_post)


def test_layout_plan_uses_original_text_not_provider_text():
    plan = {"layout": [
        {"index": 0, "role": "title"},
        {"index": 1, "role": "heading"},
        {"index": 2, "role": "paragraph"},
    ]}
    structured, html = Formatter._template_layout_result(SOURCE, plan)
    assert not structured["formatting_fallback"]
    assert [block["text"] for block in structured["blocks"]] == SOURCE.splitlines()
    assert "invented" not in html
    assert service.sanitize_editor_html(html)[1] == SOURCE


def test_renderer_capability_check_accepts_rich_content_and_rejects_empty_content():
    assert Formatter.can_apply_template_layout("<p>Title</p><h2>Facts</h2>")
    assert Formatter.can_apply_template_layout("<p>Title</p><ol><li>Facts</li></ol>")
    assert not Formatter.can_apply_template_layout("<p></p>")
    assert Formatter.can_apply_template_layout("Plain source line")


@pytest.mark.parametrize("plan", [
    {"layout": [{"index": 0, "role": "title"}]},
    {"layout": [{"index": 1, "role": "title"}, {"index": 0, "role": "paragraph"}, {"index": 2, "role": "paragraph"}]},
    {"layout": [{"index": 0, "role": "title"}, {"index": 1, "role": "script"}, {"index": 2, "role": "paragraph"}]},
])
def test_invalid_layout_falls_back_without_losing_source(plan):
    structured, html = Formatter._template_layout_result(SOURCE, plan)
    assert structured["formatting_fallback"]
    assert service.sanitize_editor_html(html)[1] == SOURCE


def test_unknown_layout_fields_are_rejected():
    plan = {"layout": [
        {"index": 0, "role": "title", "text": "untrusted"},
        {"index": 1, "role": "paragraph"},
        {"index": 2, "role": "paragraph"},
    ]}
    structured, html = Formatter._template_layout_result(SOURCE, plan)
    assert structured["formatting_fallback"]
    assert "untrusted" not in html
    assert service.sanitize_editor_html(html)[1] == SOURCE


def test_provider_success_returns_classified_layout(monkeypatch):
    monkeypatch.setattr(service.settings, "gemini_api_key", "test-key")
    plan = {"layout": [{"index": i, "role": "paragraph"} for i in range(3)]}
    response = httpx.Response(200, request=httpx.Request("POST", "https://example.test"),
        json={"candidates": [{"content": {"parts": [{"text": json.dumps(plan)}]}}]})
    post = Mock(return_value=response)
    mock_provider(monkeypatch, post)
    structured, html = Formatter.format_transcript(SOURCE, legal_context=CONTEXT, template_improvement=True)
    assert not structured["formatting_fallback"]
    assert service.sanitize_editor_html(html)[1] == SOURCE
    assert "layout" in post.call_args.kwargs["json"]["generationConfig"]["responseSchema"]["properties"]


def test_template_improvement_without_legal_context_uses_layout_instructions(monkeypatch):
    monkeypatch.setattr(service.settings, "gemini_api_key", "test-key")
    plan = {"layout": [{"index": i, "role": "paragraph"} for i in range(3)]}
    response = httpx.Response(200, request=httpx.Request("POST", "https://example.test"),
        json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(plan)}]}}],
              "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 10}})
    post = Mock(return_value=response)
    mock_provider(monkeypatch, post)

    structured, html = Formatter.format_transcript(SOURCE, template_improvement=True)

    assert not structured["formatting_fallback"]
    assert service.sanitize_editor_html(html)[1] == SOURCE
    payload = post.call_args.kwargs["json"]
    assert "layout" in payload["generationConfig"]["responseSchema"]["properties"]
    assert "Never return source text" in payload["systemInstruction"]["parts"][0]["text"]
    assert "complete, coherent document" not in payload["systemInstruction"]["parts"][0]["text"]


@pytest.mark.parametrize("failure", ["503", "timeout", "malformed"])
@pytest.mark.parametrize("with_legal_context", [False, True])
def test_provider_failure_uses_local_layout(monkeypatch, failure, with_legal_context):
    monkeypatch.setattr(service.settings, "gemini_api_key", "test-key")
    monkeypatch.setattr(service.time, "sleep", Mock())
    request = httpx.Request("POST", "https://example.test")
    if failure == "timeout":
        post = Mock(side_effect=httpx.ReadTimeout("timeout", request=request))
    elif failure == "503":
        post = Mock(return_value=httpx.Response(503, request=request))
    else:
        post = Mock(return_value=httpx.Response(200, request=request, json={}))
    mock_provider(monkeypatch, post)
    kwargs = {"legal_context": CONTEXT} if with_legal_context else {}
    structured, html = Formatter.format_transcript(SOURCE, template_improvement=True, **kwargs)
    assert structured["formatting_fallback"]
    assert service.sanitize_editor_html(html)[1] == SOURCE


def test_render_keeps_inline_markup_and_existing_heading():
    original = "<p><strong>Title</strong></p><h2>Existing heading</h2><p>Amount: 500</p>"
    source, images = Formatter.prepare_source_with_image_placeholders(original)
    structured, html = Formatter._template_source_fallback(source)
    result, local = Formatter.render_template_layout(original, structured, html, images)
    assert local
    assert result == "<h1><strong>Title</strong></h1><h2>Existing heading</h2><p>Amount: 500</p>"


def test_render_keeps_lists_and_links():
    original = '<p>Title</p><ol><li>Clause 1</li><li>Clause 2</li></ol><p><a href="https://example.test">Reference</a></p>'
    source, images = Formatter.prepare_source_with_image_placeholders(original)
    structured, html = Formatter._template_source_fallback(source)
    result, local = Formatter.render_template_layout(original, structured, html, images)
    assert local
    assert result == service.sanitize_editor_html(original)[0]


def test_numbered_content_in_a_single_paragraph_is_segmented_without_rewriting():
    original = "<p>1. Details of marriage: supplied wording. 2. Details of disputes: supplied facts.</p>"
    source, images = Formatter.prepare_source_with_image_placeholders(original)
    plan = {"layout": [
        {"index": 0, "role": "paragraph"},
        {"index": 1, "role": "heading"},
    ]}
    structured, html = Formatter._template_layout_result(source, plan)

    result, local = Formatter.render_template_layout(original, structured, html, images)

    assert not local
    assert "<p>1. Details of marriage: supplied wording.</p>" in result
    assert "<h2>2. Details of disputes: supplied facts.</h2>" in result
    assert service.sanitize_editor_html(result)[1].replace("\n", " ") == original.removeprefix("<p>").removesuffix("</p>")


@pytest.mark.parametrize("marker", ["1.", "(a)", "iv.", "२."])
def test_literal_list_markers_do_not_get_a_second_ordered_list_marker(marker):
    html = Formatter._to_html({"blocks": [{"type": "number", "text": f"{marker} Source wording"}]})
    assert "<ol>" not in html
    assert f"<p>{marker} Source wording</p>" == html


def test_number_blocks_without_literal_markers_keep_semantic_list_markup():
    html = Formatter._to_html({"blocks": [
        {"type": "number", "text": "First item"},
        {"type": "number", "text": "Second item"},
    ]})
    assert html == "<ol><li>First item</li><li>Second item</li></ol>"


def test_underscore_legal_blanks_remain_literal_with_emphasis_preserved():
    original = "<p><em>Aged</em> ____ years, Petition No. ________</p><p>Signature: __________________</p>"
    source, images = Formatter.prepare_source_with_image_placeholders(original)
    structured, html = Formatter._template_source_fallback(source)
    formatted, local = Formatter.render_template_layout(original, structured, html, images)

    assert local
    assert service.sanitize_editor_html(formatted)[1] == service.sanitize_editor_html(original)[1]
    assert "____ years" in service.sanitize_editor_html(formatted)[1]
    assert "<em>Aged</em>" in formatted
