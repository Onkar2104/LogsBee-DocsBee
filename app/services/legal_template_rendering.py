"""Render validated template text without evaluating or injecting markup."""
from html import escape
from html.parser import HTMLParser

from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.legal_template_placeholders import TOKEN, validate_placeholders, safe_start_tag
from app.services.legal_template_value_validation import validate_values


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
                value = "[" + ("Required: " if key in self.required else "Not provided: ") + field.label + "]"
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
    if "{{#each " in content_html or "{{/each}}" in content_html:
        raise ValueError("Repeatable-section rendering is not enabled yet")
    schema = TemplateFieldSchema.model_validate(field_schema)
    validation = validate_values(field_schema, values, finalize=finalize,
                                 required_when=required_when)
    if not validation["valid"]:
        return {"content_html": None, "errors": validation["errors"],
                "missing_required": validation["missing_required"],
                "ready_to_finalize": False}
    fields = {field.key: field for field in schema.fields}
    renderer = _Renderer(fields, validation["values"], set(validation["missing_required"]))
    renderer.feed(content_html)
    renderer.close()
    rendered = "".join(renderer.parts)
    if len(rendered) > 2_000_000:
        raise ValueError("Rendered document exceeds maximum length")
    return {"content_html": rendered, "errors": {},
            "missing_required": validation["missing_required"],
            "ready_to_finalize": validation["ready_to_finalize"]}
