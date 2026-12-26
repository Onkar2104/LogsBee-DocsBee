"""Extract declared placeholders from unfilled legal template HTML."""
import re
from html import escape
from html.parser import HTMLParser

from app.schemas.legal_template_fields import TemplateFieldCondition, TemplateFieldSchema

_FIELD_KEY = r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*"
TOKEN = re.compile(r"\{\{(" + _FIELD_KEY + r")\}\}")
EACH_OPEN = re.compile(r"\{\{#each (details\.[a-z][a-z0-9_]*)\}\}")
ITEM_TOKEN = re.compile(r"\{\{item\.([a-z][a-z0-9_]*)\}\}")
EACH_CLOSE = "{{/each}}"
IF_OPEN = re.compile(
    r"\{\{#if (" + _FIELD_KEY + r") (equals|not_equals|is_empty|is_not_empty)"
    r"(?: ([a-z][a-z0-9_]*))?\}\}"
)
IF_CLOSE = "{{/if}}"
IF_TOKEN = re.compile(IF_OPEN.pattern + "|" + re.escape(IF_CLOSE))
_DIRECTIVE = re.compile(
    "|".join((EACH_OPEN.pattern, re.escape(EACH_CLOSE), IF_TOKEN.pattern, ITEM_TOKEN.pattern, TOKEN.pattern))
)


def clause_condition(match, fields):
    """Resolve a clause guard using the same bounded condition model as required fields."""
    key, operator, operand = match.groups()
    field = fields.get(key)
    if field is None or field.sensitive:
        raise ValueError("Conditional clause requires a declared, non-sensitive field")
    value = operand
    if operator in {"equals", "not_equals"}:
        if field.field_type == "boolean" and operand in {"true", "false"}:
            value = operand == "true"
        elif field.field_type != "select" or operand not in {option.value for option in field.options}:
            raise ValueError("Conditional clause comparison requires a declared select option or boolean")
    return TemplateFieldCondition(field=key, operator=operator, value=value)


def safe_start_tag(tag, attrs):
    allowed = {"h1", "h2", "h3", "p", "strong", "em", "ol", "ul", "li", "br", "u", "s", "blockquote",
               "table", "caption", "thead", "tbody", "tfoot", "tr", "th", "td"}
    if tag not in allowed:
        raise ValueError("Unsupported template HTML")
    seen = set()
    parts = []
    for key, value in attrs:
        if key in seen or value is None:
            raise ValueError("Unsupported template attribute")
        seen.add(key)
        if key == "style" and tag in {"p", "h1", "h2", "h3", "th", "td"}:
            match = re.fullmatch(r"text-align\s*:\s*(left|center|right|justify)\s*;?", value.strip())
            if not match:
                raise ValueError("Unsupported template style")
            value = "text-align: " + match.group(1)
        elif key == "start" and tag == "ol" and re.fullmatch(r"[1-9][0-9]{0,5}", value):
            pass
        elif key in {"colspan", "rowspan"} and tag in {"th", "td"} and re.fullmatch(r"[1-9][0-9]{0,2}", value):
            pass
        elif key == "scope" and tag == "th" and value in {"row", "col", "rowgroup", "colgroup"}:
            pass
        else:
            raise ValueError("Unsupported template attribute")
        parts.append(" " + key + '="' + escape(value, quote=True) + '"')
    return "<" + tag + "".join(parts) + ">"


class _PlaceholderParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.keys = []
        self.stack = []
        self.repeaters = []
        self.item_keys = {}
        self.condition_depths = []
        self.condition_tokens = []

    def handle_starttag(self, tag, attrs):
        safe_start_tag(tag, attrs)
        if tag != "br":
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag != "br" or attrs:
            raise ValueError("Unsupported self-closing template tag")

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            raise ValueError("Unbalanced template HTML")
        if self.condition_depths and len(self.stack) <= self.condition_depths[-1]:
            raise ValueError("Conditional clause cannot cross HTML element boundaries")
        self.stack.pop()

    def handle_data(self, data):
        position = 0
        for match in _DIRECTIVE.finditer(data):
            self._check_literal(data[position:match.start()])
            token = match.group(0)
            opening = EACH_OPEN.fullmatch(token)
            item = ITEM_TOKEN.fullmatch(token)
            condition = IF_OPEN.fullmatch(token)
            if condition or token == IF_CLOSE:
                self._handle_condition(token, condition)
            elif opening:
                if self.repeaters:
                    raise ValueError("Nested repeatable sections are not supported")
                self.repeaters.append(opening.group(1))
            elif token == EACH_CLOSE:
                if not self.repeaters:
                    raise ValueError("Unmatched repeatable section end")
                self.repeaters.pop()
            elif item:
                if not self.repeaters:
                    raise ValueError("Repeater item token outside repeatable section")
                self.item_keys.setdefault(self.repeaters[-1], set()).add(item.group(1))
            else:
                if self.repeaters:
                    raise ValueError("Only item tokens are allowed inside repeatable sections")
                self.keys.extend(TOKEN.findall(token))
            position = match.end()
        self._check_literal(data[position:])

    def _handle_condition(self, token, opening):
        if self.repeaters:
            raise ValueError("Conditional clauses must be outside repeatable rows")
        if opening:
            self.keys.append(opening.group(1))
            self.condition_depths.append(len(self.stack))
        elif not self.condition_depths or self.condition_depths.pop() != len(self.stack):
            raise ValueError("Unmatched conditional clause end")
        self.condition_tokens.append(token)

    @staticmethod
    def _check_literal(value):
        if "{" in value or "}" in value:
            raise ValueError("Malformed or unsupported placeholder")

    def handle_comment(self, data):
        raise ValueError("Template comments are not allowed")

    def handle_decl(self, decl):
        raise ValueError("Template declarations are not allowed")

    def handle_pi(self, data):
        raise ValueError("Template processing instructions are not allowed")

    def unknown_decl(self, data):
        raise ValueError("Unsupported template declaration")


def _parse_template(content_html):
    if not content_html.strip() or len(content_html) > 200_000:
        raise ValueError("Invalid template content length")
    parser = _PlaceholderParser()
    parser.feed(content_html)
    parser.close()
    if parser.stack:
        raise ValueError("Unbalanced template HTML")
    if parser.repeaters:
        raise ValueError("Unclosed repeatable section")
    if parser.condition_depths:
        raise ValueError("Unclosed conditional clause")
    if parser.condition_tokens != [match.group() for match in IF_TOKEN.finditer(content_html)]:
        raise ValueError("Conditional clause tokens must be literal template text")
    return parser


def extract_placeholders(content_html: str) -> list[str]:
    """Return distinct referenced keys in first-occurrence order."""
    return list(dict.fromkeys(_parse_template(content_html).keys))


def validate_placeholders(content_html: str, field_schema: dict) -> list[str]:
    schema = TemplateFieldSchema.model_validate(field_schema)
    parser = _parse_template(content_html)
    keys = list(dict.fromkeys(parser.keys))
    fields = {field.key: field for field in schema.fields}
    declared = set(fields)
    if parser.condition_tokens and schema.schema_version != 2:
        raise ValueError("Conditional clauses require field schema version 2")
    for token in parser.condition_tokens:
        if opening := IF_OPEN.fullmatch(token):
            clause_condition(opening, fields)
    repeater_fields = {field.key: field for field in schema.fields if field.field_type == "repeater"}
    used_repeaters = set(re.findall(r"\{\{#each (details\.[a-z][a-z0-9_]*)\}\}", content_html))
    for repeater_key in used_repeaters:
        if repeater_key not in repeater_fields:
            raise ValueError("Unknown repeatable section")
        allowed_items = {item.key for item in repeater_fields[repeater_key].item_fields}
        if parser.item_keys.get(repeater_key, set()) - allowed_items:
            raise ValueError("Undeclared repeater item fields")
    unknown = set(keys) - declared
    unused = declared - set(keys)
    if unknown:
        raise ValueError("Undeclared placeholders: " + ", ".join(sorted(unknown)))
    if unused - used_repeaters:
        raise ValueError("Unused field definitions: " + ", ".join(sorted(unused - used_repeaters)))
    return keys
