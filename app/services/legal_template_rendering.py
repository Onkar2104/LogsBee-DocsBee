"""Render validated template text without evaluating or injecting markup."""
from html import escape
from html.parser import HTMLParser
import re

from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.legal_template_placeholders import (
    IF_CLOSE, IF_TOKEN, TOKEN, clause_condition, safe_start_tag, validate_placeholders,
)
from app.services.legal_template_value_validation import condition_matches, validate_values


_EACH_BLOCK = re.compile(
    r"\{\{#each (details\.[a-z][a-z0-9_]*)\}\}(.*?)\{\{/each\}\}",
    re.DOTALL,
)
_ITEM_TOKEN = re.compile(r"\{\{item\.([a-z][a-z0-9_]*)\}\}")


def _select_clauses(content_html, fields, values):
    """Remove inactive blocks before expanding repeaters or inserting user text."""
    parts = []
    visible = [True]
    position = 0
    for match in IF_TOKEN.finditer(content_html):
        if visible[-1]:
            parts.append(content_html[position:match.start()])
        if match.group() == IF_CLOSE:
            visible.pop()
        else:
            visible.append(visible[-1] and condition_matches(clause_condition(match, fields), fields, values))
        position = match.end()
    parts.append(content_html[position:])
    return "".join(parts)


def _expand_repeaters(content_html, schema, values):
    """Expand validated, non-nested repeater blocks using escaped scalar placeholders."""
    fields = {}
    row_values = {}
    repeater_fields = {
        field.key: field for field in schema.fields if field.field_type == "repeater"
    }
    occupied_keys = {field.key for field in schema.fields}
    next_synthetic_id = 0

    def expand(match):
        key, body = match.groups()
        field = repeater_fields.get(key)
        if field is None:
            raise ValueError("Unknown repeatable section")
        rows = values.get(key) or []
        allowed = {item.key: item for item in field.item_fields}
        used = set(_ITEM_TOKEN.findall(body))
        if used - set(allowed):
            raise ValueError("Unknown repeater item placeholder")
        output = []
        for row_index, row in enumerate(rows):
            def replace_item(item_match):
                item_key = item_match.group(1)
                item_field = allowed[item_key]
                nonlocal next_synthetic_id
                while True:
                    synthetic = f"details.repeatitem{next_synthetic_id}"
                    next_synthetic_id += 1
                    if synthetic not in occupied_keys:
                        occupied_keys.add(synthetic)
                        break
                fields[synthetic] = item_field.model_copy(update={
                    "key": synthetic,
                    "field_type": "text" if item_field.field_type in {"select", "boolean", "integer", "decimal"} else item_field.field_type,
                })
                value = row.get(item_key)
                if value is not None:
                    if item_field.field_type == "select":
                        value = next(option.label for option in item_field.options if option.value == value)
                    elif item_field.field_type == "boolean":
                        value = "Yes" if value else "No"
                    row_values[synthetic] = value
                return "{{" + synthetic + "}}"
            output.append(_ITEM_TOKEN.sub(replace_item, body))
        return "".join(output)

    expanded = _EACH_BLOCK.sub(expand, content_html)
    if "{{#each " in expanded or "{{/each}}" in expanded or "{{item." in expanded:
        raise ValueError("Malformed repeatable section")
    return expanded, fields, row_values


class _Renderer(HTMLParser):
    def __init__(self, fields, values, required):
        super().__init__(convert_charrefs=True)
        self.fields = fields
        self.values = values
        self.required = required
        self.parts = []

    def handle_starttag(self, tag, attrs):
        self.parts.append(safe_start_tag(tag, attrs))

    def handle_startendtag(self, tag, attrs):
        self.parts.append("<br>")

    def handle_endtag(self, tag):
        self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        position = 0
        for match in TOKEN.finditer(data):
            self.parts.append(escape(data[position:match.start()]))
            key = match.group(1)
            field = self.fields[key]
            value = self.values.get(key)
            if value is None:
                if field.date_format is not None and key not in self.required and not field.required:
                    value = ""
                else:
                    value = "[" + ("Required: " if key in self.required else "Not provided: ") + field.label + "]"
            elif field.date_format == "DD-MM-YYYY":
                # The value has already been validated as a calendar date in YYYY-MM-DD.
                year, month, day = value.split("-")
                value = f"{day}-{month}-{year}"
            elif field.field_type == "select":
                value = next(option.label for option in field.options if option.value == value)
            elif field.field_type == "boolean":
                value = "Yes" if value else "No"
            elif field.field_type == "multiselect":
                labels = {option.value: option.label for option in field.options}
                value = ", ".join(labels[item] for item in value)
            self.parts.append(escape(str(value)).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>"))
            position = match.end()
        self.parts.append(escape(data[position:]))


def render_template(content_html: str, field_schema: dict, values, *,
                    finalize=False, required_when=()) -> dict:
    """Return rendered HTML or structured validation errors, never partial invalid HTML."""
    validate_placeholders(content_html, field_schema)
    schema = TemplateFieldSchema.model_validate(field_schema)
    validation = validate_values(field_schema, values, finalize=finalize,
                                 required_when=required_when)
    if not validation["valid"]:
        return {"content_html": None, "errors": validation["errors"],
                "missing_required": validation["missing_required"],
                "ready_to_finalize": False}
    fields = {field.key: field for field in schema.fields}
    content_html = _select_clauses(content_html, fields, validation["values"])
    content_html, repeater_fields, repeater_values = _expand_repeaters(
        content_html, schema, validation["values"]
    )
    fields.update(repeater_fields)
    render_values = {**validation["values"], **repeater_values}
    renderer = _Renderer(fields, render_values, set(validation["missing_required"]))
    renderer.feed(content_html)
    renderer.close()
    rendered = "".join(renderer.parts)
    if len(rendered) > 2_000_000:
        raise ValueError("Rendered document exceeds maximum length")
    return {"content_html": rendered, "errors": {},
            "missing_required": validation["missing_required"],
            "ready_to_finalize": validation["ready_to_finalize"]}
