from app.services.document_formatting_service import DocumentFormattingService, sanitize_editor_html


def test_rich_layout_preserves_list_table_and_line_break():
    source = '<p>Petition</p><ul><li><p>First</p></li></ul><table><tbody><tr><td><p>100</p></td></tr></tbody></table><p>Place<br>Date</p>'
    safe, before = sanitize_editor_html(source)
    plan = {"blocks": [{"type": "title", "text": "Petition"}, {"type": "paragraph", "text": "First"}, {"type": "paragraph", "text": "100"}, {"type": "paragraph", "text": "Place"}, {"type": "paragraph", "text": "Date"}]}
    assert DocumentFormattingService.can_apply_template_layout(source)
    result, fallback = DocumentFormattingService.render_template_layout(source, plan, "", {})
    assert not fallback
    assert result == safe.replace("<p>Petition</p>", "<h1>Petition</h1>")
    assert sanitize_editor_html(result)[1] == before


def test_safe_styles_only():
    html, _ = sanitize_editor_html('<p onclick="alert(1)" style="text-align:center;font-size:18px;background:url(evil)">Text</p>')
    assert html == '<p style="text-align: center; font-size: 18px">Text</p>'


def test_invalid_plan_is_not_accepted_for_rich_layout():
    source = '<p>Title</p><ul><li>Text</li></ul>'
    result, fallback = DocumentFormattingService.render_template_layout(source, {"blocks": [], "formatting_fallback": True}, "", {})
    assert fallback
    assert result == sanitize_editor_html(source)[0]


def test_duplicate_paragraphs_are_not_promoted():
    source = '<p>Same</p><ul><li>Item</li></ul><p>Same</p>'
    plan = {"blocks": [{"type": "title", "text": "Same"}, {"type": "paragraph", "text": "Item"}, {"type": "paragraph", "text": "Same"}]}
    result, fallback = DocumentFormattingService.render_template_layout(source, plan, "", {})
    assert not fallback
    assert result == sanitize_editor_html(source)[0]
