"""Compile AI-proposed insertions without accepting AI-generated HTML."""
from bisect import bisect_right
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
from itertools import accumulate
import re
from typing import Literal
import unicodedata

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.legal_template_placeholders import extract_placeholders, validate_placeholders, safe_start_tag


# Narrow aliases for unambiguous facts observed in multilingual testing.
FIELD_ALIASES = {
    "details.date_of_marriage": "details.marriage_date",
    "details.grounds_for_divorce": "details.divorce_grounds",
    "details.divorce_reasons": "details.divorce_grounds",
    "details.case_number": "case.case_number",
    "details.court_name": "case.court_name",
    "details.filing_date": "case.filing_date",
}


class Insertion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node: StrictInt = Field(ge=0)
    offset: StrictInt = Field(ge=0)
    key: str = Field(max_length=150)
    remove_start: StrictInt | None = Field(default=None, ge=0)
    remove_end: StrictInt | None = Field(default=None, ge=0)


class AnalysisPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_schema: TemplateFieldSchema
    insertions: list[Insertion] = Field(max_length=1000)


class SourceParser(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=False)
        self.html = html
        self.parts = []
        self.nodes = []
        self.source_offsets = []
        self._line_starts = [0, *(match.end() for match in re.finditer("\n", html))]
        self._text_chunks = []
        self._offsets = []

    def _position(self):
        line, column = self.getpos()
        return self._line_starts[line - 1] + column

    def _finish_node(self):
        if self._text_chunks:
            self.parts.append(len(self.nodes))
            self.nodes.append("".join(self._text_chunks))
            self.source_offsets.append(self._offsets)
            self._text_chunks = []
            self._offsets = []

    def _append_text(self, value, start, end, *, literal):
        if self._offsets and self._offsets[-1] != start:
            self._finish_node()
        if not self._offsets:
            self._offsets.append(start)
        self._text_chunks.append(value)
        if literal:
            self._offsets.extend(range(start + 1, end + 1))
        elif value:
            # A multi-character entity is indivisible in the original HTML.
            self._offsets.extend([None] * (len(value) - 1))
            self._offsets.append(end)
        else:
            self._offsets[-1] = end

    def handle_starttag(self, tag, attrs):
        self._finish_node()
        self.parts.append(safe_start_tag(tag, attrs))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        self._finish_node()
        self.parts.append("</" + tag + ">")

    def handle_data(self, data):
        start = self._position()
        self._append_text(data, start, start + len(data), literal=True)

    def _handle_reference(self, reference):
        start = self._position()
        if self.html.startswith(";", start + len(reference)):
            reference += ";"
        value = unescape(reference)
        self._append_text(value, start, start + len(reference), literal=value == reference)

    def handle_entityref(self, name):
        self._handle_reference("&" + name)

    def handle_charref(self, name):
        self._handle_reference("&#" + name)

    def close(self):
        super().close()
        self._finish_node()

    def raw_offset(self, node, offset):
        position = self.source_offsets[node][offset]
        if position is None:
            raise ValueError("Insertion splits an HTML character reference.")
        return position


def parse_source(html):
    if extract_placeholders(html):
        raise ValueError("Analyze reusable text without internal placeholders.")
    parser = SourceParser(html)
    parser.feed(html)
    parser.close()
    return parser


def _is_word_character(character):
    return character == "_" or unicodedata.category(character)[0] in {"L", "M", "N"}


def _safe_insertion_offset(text, offset):
    """Move ambiguous AI offsets out of words and to the end of their text node."""
    if 0 < offset < len(text) and _is_word_character(text[offset - 1]) and _is_word_character(text[offset]):
        # An interior word offset has no reliable semantic boundary. Keep the
        # entire label together by placing the field at the end of this HTML
        # text node instead of guessing which later word the model intended.
        offset = len(text.rstrip())
    if text[offset:].lstrip().startswith((":", "：")):
        colon = offset + (len(text[offset:]) - len(text[offset:].lstrip()))
        offset = colon + 1
    return offset


def compile_analysis(html, raw_plan, *, include_insertions=False):
    return _compile_analysis(parse_source(html), raw_plan, include_insertions=include_insertions)


class OffsetLocationError(ValueError):
    def __init__(self, reason, **location):
        super().__init__(reason)
        self.location = location


def _compile_analysis(source, raw_plan, *, include_insertions, strict_ai_offsets=False, referenced_blanks=None):
    plan = AnalysisPlan.model_validate(raw_plan)
    normalized = {}
    for field in plan.field_schema.fields:
        key = FIELD_ALIASES.get(field.key, field.key)
        if key in normalized:
            raise ValueError("Ambiguous canonical field collision.")
        normalized[key] = field.model_copy(update={"key": key})
    plan.field_schema = TemplateFieldSchema.model_validate({
        "schema_version": 1,
        "fields": [field.model_dump() for field in normalized.values()],
    })
    fields = normalized
    if any(f.sensitive for f in fields.values()):
        raise ValueError("Sensitive fields are not supported.")
    locations = {}
    seen_insertions = set()
    replacement_ranges = {}
    edits = {}
    resolved_insertions = []
    for index, item in enumerate(plan.insertions):
        item = item.model_copy(update={"key": FIELD_ALIASES.get(item.key, item.key)})
        if item.key not in fields or item.node >= len(source.nodes):
            raise ValueError("Invalid insertion reference.")
        signature = (item.node, item.offset, item.key, item.remove_start, item.remove_end)
        if signature in seen_insertions:
            continue
        seen_insertions.add(signature)
        node = source.nodes[item.node]
        if item.offset > len(node):
            raise ValueError("Invalid insertion offset.")
        original_offset = item.offset
        if strict_ai_offsets:
            if item.remove_start is not None or item.remove_end is not None:
                raise ValueError("AI text replacement is not permitted.")
            offset = original_offset
            # Historical terminal-colon adjustment only. Never relocate an
            # ambiguous interior offset to the end of a different label.
            if referenced_blanks is None and node[offset:].strip() in (":", "："):
                offset = len(node.rstrip())
            if (0 < offset < len(node) and _is_word_character(node[offset - 1])
                    and _is_word_character(node[offset])):
                raise OffsetLocationError("Insertion splits a word or blank marker.",
                                          insertion_index=index, node=item.node,
                                          offset=original_offset, node_length=len(node))
        else:
            offset = _safe_insertion_offset(node, original_offset)
        remove_start, remove_end = item.remove_start, item.remove_end
        if (remove_start is None) != (remove_end is None):
            raise ValueError("Both blank replacement offsets are required.")
        if remove_start is not None:
            if (remove_end < remove_start or remove_end > len(node) or offset > remove_start
                    or not re.fullmatch(r"\s*(?:_{3,}|\.{4,}|…{2,}|\u2026{2,})\s*",
                                        node[remove_start:remove_end])):
                raise ValueError("Replacement range is not a supported blank marker.")
            ranges = replacement_ranges.setdefault(item.node, [])
            if any(remove_start < end and start < remove_end for start, end in ranges):
                raise ValueError("Overlapping blank replacement ranges.")
            ranges.append((remove_start, remove_end))
        item = item.model_copy(update={"offset": offset})
        location = (item.node, offset)
        if location in locations:
            previous_index, previous_offset = locations[location]
            raise OffsetLocationError("Overlapping insertion locations.",
                                      insertion_index=index, previous_insertion_index=previous_index,
                                      node=item.node, offset=original_offset,
                                      previous_offset=previous_offset, resolved_offset=offset)
        locations[location] = (index, original_offset)
        resolved_insertions.append(item.model_dump(mode="json"))
        edits.setdefault(item.node, []).append(item)
    for node_index, items in edits.items():
        ranges = replacement_ranges.get(node_index, [])
        for item in items:
            if any(start <= item.offset < end
                   and not (item.remove_start == start and item.offset == start)
                   for start, end in ranges):
                raise ValueError("Insertion overlaps a blank replacement range.")
    replacements = []
    referenced_blanks = referenced_blanks or {}
    for node, items in edits.items():
        value = source.nodes[node]
        for item in sorted(items, key=lambda x: x.remove_start if x.remove_start is not None else x.offset,
                           reverse=True):
            spans = referenced_blanks.get((node, item.offset))
            if spans:
                # The placeholder takes the place and formatting of the first
                # underscore. Later spans consume text only, leaving tags intact.
                start, end = spans[0]
                replacements.append((start, end, "{{" + item.key + "}}"))
                replacements.extend((start, end, "") for start, end in spans[1:])
                continue
            if item.remove_start is not None:
                value = value[:item.remove_start] + value[item.remove_end:]
                replacements.append((source.raw_offset(node, item.remove_start),
                                     source.raw_offset(node, item.remove_end), ""))
            left = "" if item.offset == 0 or value[item.offset - 1].isspace() else " "
            right = "" if item.offset == len(value) or value[item.offset].isspace() else " "
            token = left + "{{" + item.key + "}}" + right
            offset = source.raw_offset(node, item.offset)
            replacements.append((offset, offset, token))
            value = value[:item.offset] + token + value[item.offset:]
    rendered = []
    cursor = 0
    # At a shared boundary, insert the placeholder before consuming a removed blank.
    for start, end, replacement in sorted(replacements):
        if start < cursor:
            raise ValueError("Insertion overlaps a blank replacement range.")
        rendered.extend((source.html[cursor:start], replacement))
        cursor = end
    rendered.append(source.html[cursor:])
    compiled = "".join(rendered)
    schema = plan.field_schema.model_dump(mode="json")
    validate_placeholders(compiled, schema)
    result = {"content_html": compiled, "field_schema": schema}
    if include_insertions:
        result["insertions"] = resolved_insertions
    return result


class AnchorInsertion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node: StrictInt = Field(ge=0)
    anchor: str = Field(min_length=1, max_length=4000)
    key: str = Field(max_length=150)
    occurrence: StrictInt | None = Field(default=None, ge=1)
    context_before: str | None = Field(default=None, max_length=200)
    context_after: str | None = Field(default=None, max_length=200)


class AnchorPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_schema: TemplateFieldSchema
    insertions: list[AnchorInsertion] = Field(max_length=1000)


class AnchorLocationError(ValueError):
    def __init__(self, reason, index, *, matches=None):
        super().__init__(reason)
        self.index = index
        self.matches = matches


def _matches_context(text, start, end, item):
    return (text.endswith(item.context_before or "", 0, start)
            and text.startswith(item.context_after or "", end))


def _anchor_offset(source, item, index):
    if item.node >= len(source.nodes) or not item.anchor.strip():
        raise AnchorLocationError("Invalid anchor reference.", index)
    text = source.nodes[item.node]
    start = text.find(item.anchor)
    if start < 0:
        raise AnchorLocationError("Anchor not found.", index)
    length = len(item.anchor)
    if item.occurrence is not None:
        for matched in range(1, item.occurrence):
            start = text.find(item.anchor, start + 1)
            if start < 0:
                raise AnchorLocationError("Invalid anchor occurrence.", index, matches=matched)
        if not _matches_context(text, start, start + length, item):
            raise AnchorLocationError("Anchor context does not match.", index)
    else:
        before = item.context_before or ""
        exact = before + item.anchor + (item.context_after or "")
        start = text.find(exact)
        if start < 0:
            raise AnchorLocationError("Anchor context does not match.", index)
        next_match = text.find(exact, start + 1)
        if next_match >= 0:
            matches = 1
            while next_match >= 0:
                matches += 1
                next_match = text.find(exact, next_match + 1)
            raise AnchorLocationError("Ambiguous anchor.", index, matches=matches)
        start += len(before)
    offset = start + length
    if _safe_insertion_offset(text, offset) != offset:
        reason = ("Anchor ends before the full blank marker." if text.startswith("_", offset)
                  else "Anchor does not end at a safe boundary.")
        raise AnchorLocationError(reason, index)
    if source.source_offsets[item.node][offset] is None:
        raise AnchorLocationError("Insertion splits an HTML character reference.", index)
    return offset


def compile_anchor_analysis(html, raw_plan, *, include_insertions=False):
    return compile_anchor_plan(parse_source(html), raw_plan, include_insertions=include_insertions)


def compile_anchor_plan(source, raw_plan, *, include_insertions=False):
    """Resolve one exact source location for each AI-provided insertion."""
    plan = AnchorPlan.model_validate(raw_plan)
    insertions = []
    for index, item in enumerate(plan.insertions):
        offset = _anchor_offset(source, item, index)
        insertions.append({"node": item.node, "offset": offset, "key": item.key})
    return _compile_analysis(source, {
        "field_schema": plan.field_schema.model_dump(mode="json"),
        "insertions": insertions,
    }, include_insertions=include_insertions)


_INLINE_TAGS = {"strong", "em", "u", "s"}
_JOINERS = {"\u200c", "\u200d"}
_UNDERSCORE_RUN = re.compile(r"_+")


def _underscore_blanks(text):
    """Find underscore runs, including a blank after a literal numeric prefix."""
    for match in _UNDERSCORE_RUN.finditer(text):
        prefix = match.start()
        while prefix and text[prefix - 1].isdecimal():
            prefix -= 1
        if prefix and _is_word_character(text[prefix - 1]):
            continue
        yield match.end(), match.start()


def _reference_offsets(text, blanks):
    """Offer exact lexical boundaries in a contiguous run of visible text."""
    for index, left in enumerate(text, 1):
        if left.isspace() or left in _JOINERS:
            continue
        if index < len(text):
            right = text[index]
            if (right in _JOINERS or unicodedata.category(right).startswith("M")
                    or 0x1F3FB <= ord(right) <= 0x1F3FF
                    or (0x1F1E6 <= ord(left) <= 0x1F1FF and 0x1F1E6 <= ord(right) <= 0x1F1FF)
                    or (_is_word_character(left) and _is_word_character(right))
                    or left == right and right in ".…"):
                continue
            following = index
            while following < len(text) and text[following].isspace():
                following += 1
            if index not in blanks and following < len(text) and text[following] in ":：_":
                continue
        yield index


class SourceReferences:
    """The exact parsed snapshot and its structural insertion locations."""

    def __init__(self, source):
        self.source = source
        self.digest = sha256(source.html.encode("utf-8")).hexdigest()
        self.locations = []
        self.blank_ranges = {}
        self.fragments = [[] for _ in source.nodes]
        run = []
        for part in source.parts:
            if isinstance(part, int):
                run.append(part)
            elif part.strip("</>") not in _INLINE_TAGS:
                self._add_text_run(run)
                run.clear()
        self._add_text_run(run)

    def _add_text_run(self, nodes):
        if not nodes:
            return
        text_run = "".join(self.source.nodes[node] for node in nodes)
        blanks = dict(_underscore_blanks(text_run))
        node_starts = [0, *accumulate(len(self.source.nodes[node]) for node in nodes)]
        offsets = iter(_reference_offsets(text_run, blanks))
        boundary = next(offsets, None)
        start = 0
        for index, node in enumerate(nodes):
            text = self.source.nodes[node]
            end = start + len(text)
            consumed = 0
            parts = self.fragments[node]
            while boundary is not None and boundary <= end:
                offset = boundary - start
                if self.source.source_offsets[node][offset] is not None:
                    parts.extend((text[consumed:offset], len(self.locations)))
                    location = (node, offset)
                    self.locations.append(location)
                    if boundary in blanks:
                        spans = self._blank_spans(nodes, node_starts, blanks[boundary], boundary, index)
                        if spans:
                            self.blank_ranges[location] = spans
                    consumed = offset
                boundary = next(offsets, None)
            if consumed < len(text):
                parts.append(text[consumed:])
            start = end

    def _blank_spans(self, nodes, starts, start, end, last):
        """Translate a visible blank into raw text spans across inline tags."""
        first = bisect_right(starts, start) - 1
        spans = []
        for index in range(first, last + 1):
            span_start = max(start, starts[index])
            span_end = min(end, starts[index + 1])
            if span_start < span_end:
                offsets = self.source.source_offsets[nodes[index]]
                raw_start, raw_end = offsets[span_start - starts[index]], offsets[span_end - starts[index]]
                if raw_start is None or raw_end is None:
                    return ()
                spans.append((raw_start, raw_end))
        return spans

    def prompt_content(self):
        return [self.fragments[part] if isinstance(part, int) else part for part in self.source.parts]


class ReferencedField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=150)
    label: str = Field(min_length=1, max_length=200)
    field_type: Literal["text", "textarea", "date", "integer", "decimal", "boolean", "address"]
    required: StrictBool
    sensitive: StrictBool
    refs: list[StrictInt] = Field(min_length=1, max_length=1000)


class ReferencePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(pattern=r"^[a-f0-9]{64}$")
    fields: list[ReferencedField] = Field(max_length=200)


class ReferencePlanError(ValueError):
    def __init__(self, reason, **location):
        super().__init__(reason)
        self.location = location


def compile_reference_plan(references, raw_plan, *, include_insertions=False):
    plan = ReferencePlan.model_validate(raw_plan)
    if plan.source != references.digest:
        raise ReferencePlanError("Source version does not match.")
    if sum(len(field.refs) for field in plan.fields) > 1000:
        raise ReferencePlanError("Too many source references.")
    insertions = []
    claimed = {}
    for field_index, field in enumerate(plan.fields):
        for ref_index, reference in enumerate(field.refs):
            location = {"field_index": field_index, "ref_index": ref_index}
            if not 0 <= reference < len(references.locations):
                raise ReferencePlanError("Unknown source reference.", **location,
                                         reference_count=len(references.locations))
            if reference in claimed:
                previous = claimed[reference]
                reason = "Duplicate source reference." if previous == field_index else "Conflicting source reference."
                raise ReferencePlanError(reason, **location, reference=reference, previous_field_index=previous)
            claimed[reference] = field_index
            node, offset = references.locations[reference]
            insertions.append({"node": node, "offset": offset, "key": field.key})
    return _compile_analysis(references.source, {
        "field_schema": {"schema_version": 1, "fields": [field.model_dump(exclude={"refs"}) for field in plan.fields]},
        "insertions": insertions,
    }, include_insertions=include_insertions, strict_ai_offsets=True, referenced_blanks=references.blank_ranges)
