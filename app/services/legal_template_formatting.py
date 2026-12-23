"""Format reusable wording without creating documents or changing facts."""
import logging

from fastapi import HTTPException

from app.services.document_formatting_service import DocumentFormattingService
from app.services.legal_template_analysis_validation import parse_source

logger = logging.getLogger(__name__)


def source_text(html: str) -> str:
    parser = parse_source(html)
    parts = []
    for part in parser.parts:
        if isinstance(part, int):
            parts.append(parser.nodes[part])
        elif part.split(" ", 1)[0].rstrip(">") in {
            "<p", "</p", "<h1", "</h1", "<h2", "</h2", "<h3", "</h3",
            "<li", "</li", "<br", "<br/", "<blockquote", "</blockquote",
            "</caption", "</th", "</td", "</tr",
        }:
            parts.append("\n")
    return "".join(parts).strip()


def format_template_content(html: str, method="ai", *, db=None, user=None) -> tuple[str, bool]:
    try:
        source = source_text(html)
    except ValueError as exc:
        raise HTTPException(422, "Invalid reusable template content.") from exc
    if not source:
        raise HTTPException(422, "Enter template content before formatting.")
    if method != "ai":
        raise HTTPException(422, "Only AI formatting is supported.")
    if not DocumentFormattingService.can_apply_template_layout(html):
        logger.info("Reusable template formatting used local layout (category=unsupported_source_structure)")
        return html, True
    structured, formatted = DocumentFormattingService.format_transcript(
        source, document_mode="format", template_improvement=True, operation="template_workspace_format",
    )
    formatted, local_fallback = DocumentFormattingService.render_template_layout(
        html, structured, formatted, {},
    )
    if local_fallback:
        logger.info("Reusable template formatting used local layout (category=%s)",
                    structured.get("formatting_fallback_reason") or "provider_fallback")
    try:
        formatted_source = source_text(formatted)
        if len(formatted) > 200000 or " ".join(formatted_source.split()) != " ".join(source.split()):
            logger.warning(
                "Template format result rejected; original content retained (category=wording_mismatch, input_chars=%d, output_chars=%d)",
                len(source), len(formatted_source),
            )
            return html, True
    except ValueError as exc:
        raise HTTPException(502, "Formatting could not preserve the template wording. Please retry.") from exc
    return formatted, local_fallback
