"""Synthetic legal templates and mocked Gemini reference responses."""
import json
from types import SimpleNamespace

from fastapi import HTTPException
import httpx
import pytest
from pydantic import ValidationError

from app.services import gemini_client, legal_template_analysis as analysis
from app.services.legal_template_analysis_validation import (
    ReferencePlanError, SourceReferences, compile_reference_plan, parse_source,
)
from app.services.legal_template_rendering import render_template


CHEQUE_FIXTURES = {
    "en": ("Cheque Bounce Complaint", "Complainant", "Accused", "Name",
           "Cheque date", "Cheque amount", "Amount outstanding", "Reference number",
           "Complaint under Section 138 of the Negotiable Instruments Act, 1881."),
    "mr": ("धनादेश अनादर तक्रार", "तक्रारदार", "आरोपी", "नाव",
           "धनादेशाची तारीख", "धनादेशाची रक्कम", "थकबाकी रक्कम", "संदर्भ क्रमांक",
           "परक्राम्य लिखत अधिनियम, १८८१ च्या कलम १३८ अंतर्गत तक्रार."),
    "hi": ("चेक अनादरण शिकायत", "शिकायतकर्ता", "अभियुक्त", "नाम",
           "चेक की तारीख", "चेक की राशि", "बकाया राशि", "संदर्भ संख्या",
           "परक्राम्य लिखत अधिनियम, १८८१ की धारा १३८ के अंतर्गत शिकायत।"),
}


def cheque_fixture(language):
    title, complainant, accused, name, date, amount, balance, reference, citation = CHEQUE_FIXTURES[language]
    return (
        f'<h1>{title}</h1><p>{citation}</p>'
        f'<table><tr><th scope="col">{complainant}</th><th scope="col">{accused}</th></tr>'
        f'<tr><td><strong>{name}:</strong>&nbsp;__<em>__</em></td><td>{name}: ____</td></tr></table>'
        f'<h2>{complainant}</h2><p>{name}：&nbsp;____</p>'
        f'<p>{date}</p><p>{amount}: ____</p><p>{balance}： ____</p><p>{reference}: ____</p>'
    )


def cheque_plan(language, references, *, invalid=False):
    _, complainant, accused, name, date, amount, balance, reference, _ = CHEQUE_FIXTURES[language]
    nodes = references.source.nodes
    first_occurrence = nodes.index("__")

    def endpoint(node):
        return references.locations.index((node, len(nodes[node])))

    def field(key, label, kind, *positions):
        return {"key": "details." + key, "label": label, "field_type": kind, "required": True,
                "sensitive": False, "refs": list(positions)}

    return {"source": references.digest, "fields": [
        field("complainant_name", f"{complainant} · {name}", "text", 999_999 if invalid else endpoint(first_occurrence),
              endpoint(nodes.index(f"{name}：\xa0____"))),
        field("accused_name", f"{accused} · {name}", "text", endpoint(nodes.index(f"{name}: ____"))),
        field("cheque_date", date, "date", endpoint(nodes.index(date))),
        field("cheque_amount", amount, "decimal", endpoint(nodes.index(f"{amount}: ____"))),
        field("outstanding_amount", balance, "decimal", endpoint(nodes.index(f"{balance}： ____"))),
        field("reference_number", reference, "text", endpoint(nodes.index(f"{reference}: ____"))),
    ]}


def provider_plan(url, plan):
    return httpx.Response(200, request=httpx.Request("POST", url), json={
        "candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"text": json.dumps(plan, ensure_ascii=False)}
        ]}}],
    })


@pytest.mark.parametrize("language", CHEQUE_FIXTURES)
def test_cheque_complaint_preserves_exact_html_and_party_specific_fields(monkeypatch, language):
    html = cheque_fixture(language)
    references = SourceReferences(parse_source(html))
    plan = cheque_plan(language, references)
    calls = []

    async def post(_client, url, **kwargs):
        calls.append(url)
        packet = json.loads(kwargs["json"]["contents"][0]["parts"][0]["text"])
        assert packet["source"] == references.digest
        assert packet["language"] == language
        assert packet["content"] == references.prompt_content()
        assert "<th scope=\"col\">" in packet["content"]
        return provider_plan(url, plan)

    monkeypatch.setattr(analysis.settings, "gemini_api_key", "synthetic-test-key")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    result = analysis.analyze_template(html, language, single_attempt=True)
    rendered = result["content_html"]
    _, _, _, name, date, amount, balance, reference, citation = CHEQUE_FIXTURES[language]
    expected = (
        html.replace("__<em>__</em>", "{{details.complainant_name}}<em></em>")
        .replace(f"{name}: ____", f"{name}: {{{{details.accused_name}}}}")
        .replace(f"{name}：&nbsp;____", f"{name}：&nbsp;{{{{details.complainant_name}}}}")
        .replace(f"{date}</p>", f"{date} {{{{details.cheque_date}}}}</p>")
        .replace(f"{amount}: ____", f"{amount}: {{{{details.cheque_amount}}}}")
        .replace(f"{balance}： ____", f"{balance}： {{{{details.outstanding_amount}}}}")
        .replace(f"{reference}: ____", f"{reference}: {{{{details.reference_number}}}}")
    )
    assert rendered == expected
    assert f"<p>{citation}</p>" in rendered
    assert result["analysis_content_hash"] == references.digest
    assert result["field_schema"]["schema_version"] == 1
    assert {field["key"]: field["field_type"] for field in result["field_schema"]["fields"]} == {
        field["key"]: field["field_type"] for field in plan["fields"]
    }
    assert calls == ["https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"]


@pytest.mark.parametrize(("name", "value", "signature"), [
    ("Full Name", "Synthetic Example", "Signature"),
    ("पूर्ण नाव", "मीरा नमुना", "स्वाक्षरी"),
    ("पूरा नाम", "मीरा नमूना", "हस्ताक्षर"),
])
def test_final_render_replaces_only_selected_blanks_preserving_markup(name, value, signature):
    html = (
        f"<p>{name}: __________,  ₹<strong>__</strong><em>&#95;&lowbar;</em>/-</p>"
        f"<p>{name}：&nbsp;____.</p><p>{name}:</p>"
        f"<p>{signature}: __________</p><p>__________</p><p>Other: ____</p>"
    )
    references = SourceReferences(parse_source(html))
    nodes = references.source.nodes

    def ref(node, offset):
        return references.locations.index((node, offset))

    plan = {"source": references.digest, "fields": [
        {"key": "client.full_name", "label": name, "field_type": "text", "required": True,
         "sensitive": False, "refs": [
             ref(0, len(f"{name}: __________")), ref(4, len(f"{name}：\xa0____")), ref(5, len(f"{name}:")),
         ]},
        {"key": "details.amount", "label": "Amount", "field_type": "decimal", "required": True,
         "sensitive": False, "refs": [ref(2, len(nodes[2]))]},
    ]}
    compiled = compile_reference_plan(references, plan)
    assert compiled["content_html"] == (
        f"<p>{name}: {{{{client.full_name}}}},  ₹<strong>{{{{details.amount}}}}</strong><em></em>/-</p>"
        f"<p>{name}：&nbsp;{{{{client.full_name}}}}.</p><p>{name}: {{{{client.full_name}}}}</p>"
        f"<p>{signature}: __________</p><p>__________</p><p>Other: ____</p>"
    )
    rendered = render_template(compiled["content_html"], compiled["field_schema"], {
        "client.full_name": value, "details.amount": "1250.50",
    }, finalize=True)
    assert rendered["ready_to_finalize"]
    assert rendered["content_html"] == (
        f"<p>{name}: {value},  ₹<strong>1250.50</strong><em></em>/-</p>"
        f"<p>{name}：\xa0{value}.</p><p>{name}: {value}</p>"
        f"<p>{signature}: __________</p><p>__________</p><p>Other: ____</p>"
    )


def test_selected_underscore_blanks_before_a_colon_or_another_blank():
    references = SourceReferences(parse_source("<p>____: _ ____</p>"))
    ref_ids = [references.locations.index((0, offset)) for offset in (4, 7, 12)]
    plan = {"source": references.digest, "fields": [
        {"key": "details.value", "label": "Value", "field_type": "text", "required": False,
         "sensitive": False, "refs": ref_ids},
    ]}
    result = compile_reference_plan(references, plan)
    assert result["content_html"] == "<p>{{details.value}}: {{details.value}} {{details.value}}</p>"


def test_replacing_a_partial_year_keeps_the_literal_year_prefix():
    references = SourceReferences(parse_source("<p>Year: 20__.</p>"))
    ref = references.locations.index((0, len("Year: 20__")))
    plan = {"source": references.digest, "fields": [
        {"key": "details.year_suffix", "label": "Year suffix", "field_type": "integer", "required": True,
         "sensitive": False, "refs": [ref]},
    ]}
    result = compile_reference_plan(references, plan)
    assert result["content_html"] == "<p>Year: 20{{details.year_suffix}}.</p>"
    rendered = render_template(result["content_html"], result["field_schema"], {"details.year_suffix": 26},
                               finalize=True)
    assert rendered["content_html"] == "<p>Year: 2026.</p>"


def test_reference_after_identifier_does_not_remove_literal_underscores():
    references = SourceReferences(parse_source("<p>fixed_code__</p>"))
    plan = {"source": references.digest, "fields": [
        {"key": "details.note", "label": "Note", "field_type": "text", "required": False,
         "sensitive": False, "refs": [0]},
    ]}
    assert compile_reference_plan(references, plan)["content_html"] == "<p>fixed_code__ {{details.note}}</p>"


def test_reference_map_preserves_whitespace_and_forbids_split_clusters_and_blank_runs():
    html = "<p>नाम：&nbsp;__<strong>__</strong>\r\nक्\u200dष ⩽&NotEqualTilde; Field without a marker</p>"
    source = parse_source(html)
    references = SourceReferences(source)
    assert (0, 1) not in references.locations  # Before the Devanagari vowel mark.
    assert (0, len(source.nodes[0])) not in references.locations  # Inside the visible underscore run.
    assert (1, len(source.nodes[1])) in references.locations
    joiner = source.nodes[2].index("\u200d")
    assert (2, joiner) not in references.locations
    assert (2, joiner + 1) not in references.locations
    assert any(offset is None for offset in source.source_offsets[2])
    assert all(source.source_offsets[node][offset] is not None for node, offset in references.locations)
    assert ["".join(part for part in parts if isinstance(part, str)) for parts in references.fragments] == source.nodes
    assert (2, len(source.nodes[2])) in references.locations


@pytest.mark.parametrize("reason,change", [
    ("Unknown source reference.", lambda plan: plan["fields"][0]["refs"].append(999_999)),
    ("Duplicate source reference.", lambda plan: plan["fields"][0]["refs"].append(plan["fields"][0]["refs"][0])),
    ("Conflicting source reference.", lambda plan: plan["fields"][1]["refs"].append(plan["fields"][0]["refs"][0])),
])
def test_invalid_reference_plans_are_rejected(reason, change):
    references = SourceReferences(parse_source(cheque_fixture("en")))
    plan = cheque_plan("en", references)
    change(plan)
    with pytest.raises(ReferencePlanError, match=reason):
        compile_reference_plan(references, plan)


@pytest.mark.parametrize("change", [
    lambda plan: plan["fields"][0]["refs"].append(True),
    lambda plan: plan["fields"][0].update(required="true"),
    lambda plan: plan["fields"][0].update(anchor="Name: ____"),
    lambda plan: plan["fields"][0].update(refs=[]),
])
def test_provider_schema_rejects_coercion_extra_data_and_unused_field(change):
    references = SourceReferences(parse_source(cheque_fixture("en")))
    plan = cheque_plan("en", references)
    change(plan)
    with pytest.raises(ValidationError):
        compile_reference_plan(references, plan)


def test_duplicate_json_property_requests_correction_without_using_partial_plan(monkeypatch):
    html = cheque_fixture("en")
    references = SourceReferences(parse_source(html))
    plan = cheque_plan("en", references)
    calls = []

    async def post(_client, url, **kwargs):
        parts = kwargs["json"]["contents"][0]["parts"]
        calls.append(url)
        if len(calls) == 1:
            # A JSON parser that accepts duplicate keys would discard this empty plan.
            raw = '{"fields":[],' + json.dumps(plan, ensure_ascii=False)[1:]
            return httpx.Response(200, request=httpx.Request("POST", url), json={
                "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": raw}]}}],
            })
        feedback = json.loads(parts[1]["text"])
        assert feedback["reason"] == "Duplicate JSON property."
        assert "retain_keys" not in feedback
        return provider_plan(url, plan)

    monkeypatch.setattr(analysis.settings, "gemini_api_key", "synthetic-test-key")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    result = analysis.analyze_template(html, "en", single_attempt=True)
    assert len(calls) == 2 and calls[0] == calls[1]
    assert len(result["field_schema"]["fields"]) == 6


def test_same_coordinates_on_changed_html_cannot_replay_old_references():
    html = cheque_fixture("en")
    references = SourceReferences(parse_source(html))
    plan = cheque_plan("en", references)
    changed = SourceReferences(parse_source(html.replace("<em>", "<u>").replace("</em>", "</u>")))
    assert changed.locations == references.locations
    assert changed.digest != references.digest
    with pytest.raises(ReferencePlanError, match="Source version does not match"):
        compile_reference_plan(changed, plan)


@pytest.mark.parametrize("fallback_succeeds", [False, True])
def test_cheque_complaint_replays_correction_503_and_fallback(monkeypatch, caplog, fallback_succeeds):
    html = cheque_fixture("en")
    references = SourceReferences(parse_source(html))
    # Include 548 ms of work before analysis, as in the reported 30-second request.
    elapsed = 0.548
    clock = SimpleNamespace(monotonic=lambda: elapsed)
    monkeypatch.setattr(analysis, "time", clock)
    monkeypatch.setattr(gemini_client, "time", clock)
    monkeypatch.setattr(analysis.settings, "gemini_api_key", "synthetic-test-key")
    calls = []

    async def request(_client, model, payload, _timeout, budget, *, retry):
        nonlocal elapsed
        calls.append((model, budget))
        parts = payload["contents"][0]["parts"]
        url = "https://example.test"
        if len(calls) == 1:
            elapsed += 6.281
            return provider_plan(url, cheque_plan("en", references, invalid=True))
        if len(calls) == 2:
            elapsed += 2.141
            correction = json.loads(parts[1]["text"])
            assert correction["reason"] == "Unknown source reference."
            assert "details.complainant_name" in correction["retain_keys"]
            assert "previous_plan" not in correction and "Section 138" not in parts[1]["text"]
            return httpx.Response(503, request=httpx.Request("POST", url))
        assert len(parts) == 1
        assert payload["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}
        elapsed += 2 if fallback_succeeds else budget
        if fallback_succeeds:
            return provider_plan(url, cheque_plan("en", references))
        raise TimeoutError

    monkeypatch.setattr(analysis, "_request", request)
    if fallback_succeeds:
        result = analysis.analyze_template(html, "en", single_attempt=True, deadline=30)
        assert result["content_html"].count("{{details.complainant_name}}") == 2
    else:
        with pytest.raises(HTTPException) as exc:
            analysis.analyze_template(html, "en", single_attempt=True, deadline=30)
        assert exc.value.status_code == 504
        assert elapsed == pytest.approx(30)
    assert [model for model, _ in calls] == ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite", "gemini-3.6-flash"]
    assert [budget for _, budget in calls] == pytest.approx([8, 5, 21.03])
    assert "Section 138" not in caplog.text and "synthetic-test-key" not in caplog.text
