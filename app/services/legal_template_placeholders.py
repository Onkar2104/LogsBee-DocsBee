"""Extract declared placeholders from unfilled legal template HTML."""
import re
from html import escape
from html.parser import HTMLParser

from app.schemas.legal_template_fields import TemplateFieldSchema

TOKEN = re.compile(r"\{\{([a-z][a-z0-9_]*\.[a-z][a-z0-9_]*)\}\}")
EACH_OPEN = re.compile(r"\{\{#each (details\.[a-z][a-z0-9_]*)\}\}")
ITEM_TOKEN = re.compile(r"\{\{item\.([a-z][a-z0-9_]*)\}\}")
EACH_CLOSE = "{{/each}}"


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
        self.stack.pop()

    def handle_data(self, data):
        position = 0
        pattern = re.compile(r"\{\{#each details\.[a-z][a-z0-9_]*\}\}|\{\{/each\}\}|\{\{item\.[a-z][a-z0-9_]*\}\}|\{\{[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*\}\}")
        for match in pattern.finditer(data):
            self._check_literal(data[position:match.start()])
            token = match.group(0)
            opening = EACH_OPEN.fullmatch(token)
            item = ITEM_TOKEN.fullmatch(token)
            if opening:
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


def extract_placeholders(content_html: str) -> list[str]:
    """Return distinct keys in first-occurrence order; never evaluate expressions."""
    if not content_html.strip() or len(content_html) > 200_000:
        raise ValueError("Invalid template content length")
    parser = _PlaceholderParser()
    parser.feed(content_html)
    parser.close()
    if parser.stack:
        raise ValueError("Unbalanced template HTML")
    if parser.repeaters:
        raise ValueError("Unclosed repeatable section")
    return list(dict.fromkeys(parser.keys))


def validate_placeholders(content_html: str, field_schema: dict) -> list[str]:
    schema = TemplateFieldSchema.model_validate(field_schema)
    keys = extract_placeholders(content_html)
    declared = {field.key for field in schema.fields}
    repeater_fields = {field.key: field for field in schema.fields if field.field_type == "repeater"}
    parser = _PlaceholderParser()
    parser.feed(content_html)
    parser.close()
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
