from datetime import date
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock

import pytest

from app.services.legal_template_placeholders import validate_placeholders
from app.services.legal_template_client_mapping import map_client_fields
from app.services.legal_template_case_mapping import map_case_fields, map_saved_details
from app.services.legal_template_missing_fields import detect_missing_fields
from app.services.legal_template_value_validation import validate_values
from app.services.legal_template_rendering import render_template
from app.services.legal_template_persistence import save_template_details


def schema(*fields):
    return {"fields": [{"key": k, "label": k, "field_type": t, "required": r}
                       for k, t, r in fields]}


def test_placeholder_order_and_duplicates():
    s = schema(("client.full_name", "text", True))
    assert validate_placeholders("<p>{{client.full_name}} {{client.full_name}}</p>", s) == ["client.full_name"]


@pytest.mark.parametrize("html", [
    "<p>{{client.password}}</p>",
    "<p>{{client.full_name}</p>",
    "<p>{{client.<strong>full_name}}</strong></p>",
    "<p onclick='x'>{{client.full_name}}</p>",
    "<script>{{client.full_name}}</script>",
    "<p>{{client.full_name}}",
])
def test_invalid_placeholder_html(html):
    with pytest.raises(ValueError):
        validate_placeholders(html, schema(("client.full_name", "text", True)))


def test_client_mapping():
    account = uuid4()
    client = SimpleNamespace(account_id=account, is_archived=False,
                             first_name=" Rajesh ", last_name="Patil",
                             date_of_birth=date(1990, 1, 1), address=None)
    s = schema(("client.full_name", "text", True),
               ("client.date_of_birth", "date", False),
               ("client.address", "address", False))
    assert map_client_fields(client, s, account_id=account) == {
        "client.full_name": "Rajesh Patil", "client.date_of_birth": "1990-01-01",
        "client.address": None}
    with pytest.raises(ValueError):
        map_client_fields(client, s, account_id=uuid4())


def case_record():
    return SimpleNamespace(id=uuid4(), account_id=uuid4(), client_id=uuid4(),
                           is_archived=False, case_title="Test", case_number=None,
                           court_name="Court", filing_date=date(2026, 1, 1),
                           next_hearing_date=None)


def test_case_mapping():
    c = case_record()
    s = schema(("case.filing_date", "date", True))
    assert map_case_fields(c, s, account_id=c.account_id, client_id=c.client_id) == {
        "case.filing_date": "2026-01-01"}
    with pytest.raises(ValueError):
        map_case_fields(c, s, account_id=c.account_id, client_id=uuid4())


def test_saved_details_scope_and_encryption():
    c = case_record()
    s = schema(("details.count", "integer", True))
    row = SimpleNamespace(account_id=c.account_id, client_id=c.client_id,
                          case_id=c.id, field_key="details.count", value_json=0,
                          encrypted_value=None)
    def read():
        return map_saved_details(c, [row], s, account_id=c.account_id, client_id=c.client_id)
    assert read() == {"details.count": 0}
    row.encrypted_value = "protected"
    assert read() == {"details.count": None}
    row.case_id = uuid4()
    with pytest.raises(ValueError):
        read()


def test_missing_values_zero_false():
    s = schema(("details.count", "integer", True), ("details.flag", "boolean", True),
               ("details.note", "text", False))
    result = detect_missing_fields("<p>{{details.count}} {{details.flag}} {{details.note}}</p>",
                                   s, {"details.count": 0, "details.flag": False, "details.note": " "})
    assert result["available_count"] == 2
    assert result["missing_optional_count"] == 1
    assert result["required_fields_present"]


@pytest.mark.parametrize("kind,value", [
    ("date", "2026-02-31"), ("integer", True), ("integer", "2.5"),
    ("decimal", "NaN"), ("boolean", "false"), ("text", {}),
])
def test_invalid_values(kind, value):
    result = validate_values(schema(("details.value", kind, True)), {"details.value": value})
    assert not result["valid"]


def test_conditional_required():
    s = schema(("details.children", "boolean", True), ("details.count", "integer", False))
    rules = [{"source": "details.children", "target": "details.count", "equals": True}]
    draft = validate_values(s, {"details.children": True}, required_when=rules)
    assert draft["valid"] and not draft["ready_to_finalize"]
    assert not validate_values(s, {"details.children": True}, required_when=rules, finalize=True)["valid"]
    assert validate_values(s, {"details.children": False}, required_when=rules, finalize=True)["valid"]


def test_render_escapes_values_and_preserves_lists():
    s = schema(("details.note", "textarea", True))
    result = render_template("<ol><li><strong>{{details.note}}</strong></li></ol>", s,
                             {"details.note": "<script>x</script>\nsecond"})
    assert result["content_html"] == "<ol><li><strong>&lt;script&gt;x&lt;/script&gt;<br>second</strong></li></ol>"


def test_render_draft_and_finalize():
    s = schema(("details.note", "text", True))
    html = "<p>{{details.note}}</p>"
    assert "[Required:" in render_template(html, s, {})["content_html"]
    assert render_template(html, s, {}, finalize=True)["content_html"] is None


def test_persistence_permission_denied(monkeypatch):
    from fastapi import HTTPException
    from app.services.case_service import CaseService
    db = Mock()
    def denied(*args, **kwargs):
        raise HTTPException(403, "Denied")
    monkeypatch.setattr(CaseService, "get_visible", denied)
    with pytest.raises(HTTPException) as exc:
        save_template_details(db, object(), uuid4(), schema(("details.note", "text", False)),
                              {"details.note": "test"})
    assert exc.value.status_code == 403
    db.add.assert_not_called()
    db.flush.assert_not_called()


def test_persistence_insert_without_commit(monkeypatch):
    from app.services.case_service import CaseService
    from app.services.client_service import ClientService
    c = case_record()
    client = SimpleNamespace(id=c.client_id, is_archived=False)
    actor = uuid4()
    monkeypatch.setattr(CaseService, "get_visible", lambda *a, **kw: (c, client))
    monkeypatch.setattr(ClientService, "require_permission", lambda *a: (c.account_id, actor, False))
    db = Mock()
    db.scalars.return_value.all.return_value = []
    save_template_details(db, object(), c.id, schema(("details.note", "text", False)),
                          {"details.note": "test"})
    row = db.add.call_args.args[0]
    assert (row.account_id, row.client_id, row.case_id, row.value_json, row.updated_by) == (
        c.account_id, c.client_id, c.id, "test", actor)
    db.flush.assert_called_once()
    db.commit.assert_not_called()


def test_schema_v2_multiselect_validation_and_rendering():
    s = {
        "schema_version": 2,
        "fields": [{
            "key": "details.reliefs",
            "label": "Reliefs sought",
            "field_type": "multiselect",
            "required": True,
            "options": [
                {"value": "maintenance", "label": "Maintenance"},
                {"value": "custody", "label": "Child custody"},
            ],
        }],
    }
    checked = validate_values(s, {"details.reliefs": ["maintenance", "custody"]})
    assert checked["valid"]
    assert checked["values"]["details.reliefs"] == ["maintenance", "custody"]
    rendered = render_template(
        "<p>{{details.reliefs}}</p>", s, {"details.reliefs": ["maintenance", "custody"]}
    )
    assert rendered["content_html"] == "<p>Maintenance, Child custody</p>"


@pytest.mark.parametrize("value", [
    ["maintenance", "maintenance"],
    ["not-an-option"],
    [1],
    "maintenance",
])
def test_schema_v2_multiselect_rejects_invalid_values(value):
    s = {
        "schema_version": 2,
        "fields": [{
            "key": "details.reliefs",
            "label": "Reliefs sought",
            "field_type": "multiselect",
            "options": [{"value": "maintenance", "label": "Maintenance"}],
        }],
    }
    assert not validate_values(s, {"details.reliefs": value})["valid"]


def test_schema_v1_rejects_v2_multiselect():
    from pydantic import ValidationError
    from app.schemas.legal_template_fields import TemplateFieldSchema

    with pytest.raises(ValidationError):
        TemplateFieldSchema.model_validate({
            "schema_version": 1,
            "fields": [{
                "key": "details.reliefs",
                "label": "Reliefs",
                "field_type": "multiselect",
                "options": [{"value": "x", "label": "X"}],
            }],
        })


def test_schema_v2_conditional_required_field():
    s = {
        "schema_version": 2,
        "fields": [
            {"key": "details.children_exist", "label": "Children?", "field_type": "boolean"},
            {
                "key": "details.children_count",
                "label": "Number of children",
                "field_type": "integer",
                "required_when": [{
                    "field": "details.children_exist",
                    "operator": "equals",
                    "value": True,
                }],
            },
        ],
    }
    required = validate_values(s, {"details.children_exist": True})
    assert required["valid"]
    assert required["missing_required"] == ["details.children_count"]
    assert not required["ready_to_finalize"]
    not_required = validate_values(
        s, {"details.children_exist": False}, finalize=True
    )
    assert not_required["valid"]
    assert not not_required["missing_required"]


def test_schema_v2_not_equals_condition_ignores_empty_source():
    s = {
        "schema_version": 2,
        "fields": [
            {"key": "details.payment_type", "label": "Payment type", "field_type": "select",
             "options": [{"value": "cash", "label": "Cash"}, {"value": "cheque", "label": "Cheque"}]},
            {"key": "details.cheque_number", "label": "Cheque number", "field_type": "text",
             "required_when": [{"field": "details.payment_type", "operator": "not_equals", "value": "cash"}]},
        ],
    }
    unanswered = validate_values(s, {})
    assert unanswered["valid"]
    assert unanswered["missing_required"] == []

    cash = validate_values(s, {"details.payment_type": "cash"}, finalize=True)
    assert cash["valid"]

    cheque = validate_values(s, {"details.payment_type": "cheque"})
    assert cheque["valid"]
    assert cheque["missing_required"] == ["details.cheque_number"]


def test_schema_v2_condition_is_not_empty():
    s = {
        "schema_version": 2,
        "fields": [
            {"key": "details.other_party_name", "label": "Other party", "field_type": "text"},
            {
                "key": "details.relationship",
                "label": "Relationship",
                "field_type": "text",
                "required_when": [{
                    "field": "details.other_party_name",
                    "operator": "is_not_empty",
                }],
            },
        ],
    }
    assert validate_values(s, {"details.other_party_name": "A"} )["missing_required"] == [
        "details.relationship"
    ]
    assert validate_values(s, {"details.other_party_name": ""})["missing_required"] == []


def test_schema_v2_rejects_unknown_condition_reference():
    from pydantic import ValidationError
    from app.schemas.legal_template_fields import TemplateFieldSchema

    with pytest.raises(ValidationError):
        TemplateFieldSchema.model_validate({
            "schema_version": 2,
            "fields": [{
                "key": "details.relationship",
                "label": "Relationship",
                "field_type": "text",
                "required_when": [{
                    "field": "details.unknown",
                    "operator": "is_not_empty",
                }],
            }],
        })


def test_missing_field_detection_includes_conditional_requirements():
    s = {
        "schema_version": 2,
        "fields": [
            {"key": "details.has_dependants", "label": "Dependants?", "field_type": "boolean"},
            {
                "key": "details.dependant_names",
                "label": "Names of dependants",
                "field_type": "textarea",
                "required_when": [{
                    "field": "details.has_dependants",
                    "operator": "equals",
                    "value": True,
                }],
            },
        ],
    }
    result = detect_missing_fields(
        "<p>{{details.has_dependants}} {{details.dependant_names}}</p>",
        s,
        {"details.has_dependants": True},
    )
    assert [field["key"] for field in result["missing_required_fields"]] == [
        "details.dependant_names"
    ]


def test_preview_request_accepts_bounded_multi_select_values():
    from uuid import UUID
    from app.schemas.legal_template import TemplatePreviewRequest

    request = TemplatePreviewRequest.model_validate({
        "version_id": str(UUID(int=1)),
        "values": {"details.reliefs": ["maintenance", "custody"]},
    })
    assert request.values["details.reliefs"] == ["maintenance", "custody"]


def test_preview_request_rejects_oversized_multi_select_values():
    from uuid import UUID
    from pydantic import ValidationError
    from app.schemas.legal_template import TemplatePreviewRequest

    with pytest.raises(ValidationError):
        TemplatePreviewRequest.model_validate({
            "version_id": str(UUID(int=1)),
            "values": {"details.reliefs": ["x" * 101]},
        })


def _repeater_schema():
    return {
        "schema_version": 2,
        "fields": [{
            "key": "details.children",
            "label": "Children",
            "field_type": "repeater",
            "min_items": 0,
            "max_items": 3,
            "item_fields": [
                {"key": "name", "label": "Name", "field_type": "text", "required": True},
                {"key": "date_of_birth", "label": "Date of birth", "field_type": "date"},
            ],
        }],
    }


def test_schema_v2_repeater_rows_validate_and_normalize():
    schema = _repeater_schema()
    checked = validate_values(schema, {"details.children": [
        {"name": "  Asha  ", "date_of_birth": "2015-01-02"},
        {"name": "Ravi"},
    ]})
    assert checked["valid"]
    assert checked["values"]["details.children"] == [
        {"name": "Asha", "date_of_birth": "2015-01-02"},
        {"name": "Ravi", "date_of_birth": None},
    ]


def test_schema_v2_repeater_rejects_missing_required_nested_item():
    checked = validate_values(_repeater_schema(), {
        "details.children": [{"date_of_birth": "2015-01-02"}]
    })
    assert not checked["valid"]
    assert "details.children" in checked["errors"]


def test_schema_v2_repeater_enforces_row_limit_and_unknown_keys():
    schema = _repeater_schema()
    too_many = validate_values(schema, {"details.children": [
        {"name": "A"}, {"name": "B"}, {"name": "C"}, {"name": "D"}
    ]})
    unknown = validate_values(schema, {"details.children": [{"name": "A", "secret": "x"}]})
    assert not too_many["valid"]
    assert not unknown["valid"]


def test_schema_v2_repeater_template_block_is_validated():
    from app.services.legal_template_placeholders import validate_placeholders
    schema = _repeater_schema()
    content = "<p>Children:</p>{{#each details.children}}<p>{{item.name}}</p>{{/each}}"
    assert validate_placeholders(content, schema) == []
    with pytest.raises(ValueError):
        validate_placeholders(
            "{{#each details.children}}<p>{{item.unknown}}</p>{{/each}}", schema
        )


def test_repeater_rendering_expands_rows_and_escapes_values():
    rendered = render_template(
        "<h2>Children</h2>{{#each details.children}}<p>{{item.name}} - {{item.date_of_birth}}</p>{{/each}}",
        _repeater_schema(),
        {"details.children": [
            {"name": "Asha <script>", "date_of_birth": "2015-01-02"},
            {"name": "Ravi", "date_of_birth": None},
        ]},
    )
    assert rendered["content_html"] == (
        "<h2>Children</h2><p>Asha &lt;script&gt; - 2015-01-02</p>"
        "<p>Ravi - [Not provided: Date of birth]</p>"
    )


def test_repeater_rendering_empty_rows_and_rejects_malformed_blocks():
    rendered = render_template(
        "{{#each details.children}}<p>{{item.name}}</p>{{/each}}",
        _repeater_schema(),
        {"details.children": []},
    )
    assert rendered["content_html"] == ""
    with pytest.raises(ValueError):
        render_template(
            "{{#each details.children}}<p>{{item.name}}</p>",
            _repeater_schema(),
            {"details.children": [{"name": "A"}]},
        )


def test_partial_validation_checks_only_submitted_fields():
    schema = _repeater_schema()
    schema["fields"][0]["min_items"] = 1
    # Unrelated required fields are not part of this partial persistence update.
    schema["fields"].append({
        "key": "details.address", "label": "Address", "field_type": "text", "required": True,
    })
    checked = validate_values(schema, {"details.children": [{"name": "Asha"}]}, partial=True)
    assert checked["valid"]
    assert checked["values"]["details.children"] == [{"name": "Asha", "date_of_birth": None}]


def test_partial_validation_does_not_evaluate_unsubmitted_condition_sources():
    schema = {
        "schema_version": 2,
        "fields": [
            {"key": "details.has_children", "label": "Has children", "field_type": "boolean"},
            {"key": "details.children", "label": "Children", "field_type": "repeater",
             "min_items": 0, "max_items": 3,
             "item_fields": [{"key": "name", "label": "Name", "field_type": "text", "required": True}],
             "required_when": [{"field": "details.has_children", "operator": "equals", "value": True}]},
        ],
    }
    checked = validate_values(schema, {"details.children": [{"name": "Asha"}]}, partial=True)
    assert checked["valid"]


def test_partial_validation_still_enforces_submitted_repeater_constraints():
    schema = _repeater_schema()
    schema["fields"][0]["min_items"] = 1
    checked = validate_values(schema, {"details.children": []}, partial=True)
    assert not checked["valid"]
    assert "details.children" in checked["errors"]


def test_repeater_enforces_minimum_rows_for_missing_and_empty_values():
    schema = _repeater_schema()
    schema["fields"][0]["min_items"] = 1
    for value in (None, []):
        result = validate_values(schema, {"details.children": value})
        assert not result["valid"]
        assert "details.children" in result["errors"]


def test_repeater_rejects_excessively_long_nested_text():
    schema = _repeater_schema()
    result = validate_values(schema, {
        "details.children": [{"name": "A" * 2001, "date_of_birth": None}]
    })
    assert not result["valid"]
    assert "details.children" in result["errors"]


def test_repeater_multiple_sections_keep_values_isolated():
    schema = {
        "schema_version": 2,
        "fields": [
            {
                "key": "details.children",
                "label": "Children",
                "field_type": "repeater",
                "item_fields": [{"key": "name", "label": "Child", "field_type": "text"}],
            },
            {
                "key": "details.witnesses",
                "label": "Witnesses",
                "field_type": "repeater",
                "item_fields": [{"key": "name", "label": "Witness", "field_type": "text"}],
            },
        ],
    }
    rendered = render_template(
        "{{#each details.children}}<p>{{item.name}}</p>{{/each}}"
        "{{#each details.witnesses}}<strong>{{item.name}}</strong>{{/each}}",
        schema,
        {
            "details.children": [{"name": "Child A"}],
            "details.witnesses": [{"name": "Witness B"}],
        },
    )
    assert rendered["content_html"] == "<p>Child A</p><strong>Witness B</strong>"



def test_schema_v2_client_and_case_prefill_keep_declared_values():
    account = uuid4()
    client = SimpleNamespace(
        account_id=account, is_archived=False, first_name=" Asha ",
        last_name=" Deshmukh ", phone_number="5550100", email="asha@example.test",
        date_of_birth=date(1990, 1, 1), address="Pune", occupation="Teacher",
    )
    case = case_record()
    case.account_id = account
    case.client_id = uuid4()
    s = {
        "schema_version": 2,
        "fields": [
            {"key": "client.full_name", "label": "Client", "field_type": "text", "required": True},
            {"key": "case.filing_date", "label": "Filing date", "field_type": "date"},
            {"key": "details.reliefs", "label": "Reliefs", "field_type": "multiselect",
             "options": [{"value": "maintenance", "label": "Maintenance"}]},
            {"key": "details.children", "label": "Children", "field_type": "repeater",
             "min_items": 0, "max_items": 3,
             "item_fields": [{"key": "name", "label": "Name", "field_type": "text"}]},
        ],
    }

    values = map_client_fields(client, s, account_id=account)
    values.update(map_case_fields(case, s, account_id=account, client_id=case.client_id))

    assert values == {
        "client.full_name": "Asha Deshmukh",
        "case.filing_date": "2026-01-01",
    }


def test_schema_v2_missing_field_detection_keeps_conditional_required_state():
    s = {
        "schema_version": 2,
        "fields": [
            {"key": "client.full_name", "label": "Client", "field_type": "text", "required": True},
            {"key": "details.has_children", "label": "Children?", "field_type": "boolean"},
            {"key": "details.children", "label": "Children names", "field_type": "textarea",
             "required_when": [{"field": "details.has_children", "operator": "equals", "value": True}]},
        ],
    }
    result = detect_missing_fields(
        "<p>{{client.full_name}} {{details.has_children}} {{details.children}}</p>",
        s,
        {"client.full_name": "Asha Deshmukh", "details.has_children": True},
    )

    assert result["available_count"] == 2
    assert [field["key"] for field in result["missing_required_fields"]] == [
        "details.children"
    ]
    assert result["required_fields_present"] is False



def test_divorce_petition_system_draft_has_declared_fields_and_pleading_sections():
    from app.services.legal_template_drafts import get_primary_drafts

    draft = next(
        item for item in get_primary_drafts()
        if item["document_type"] == "divorce-petition-draft"
    )
    content = draft["content_html"]
    assert draft["name"] == "Contested Divorce Petition – Hindu Marriage Act, 1955 (Draft v3)"
    assert "Section 13(1)(ia)" in content
    assert "Section 13(1)(ib)" in content

    # Assert the actual semantic structure used by the v3 pleading.
    assert "<h2>IN THE MATTER OF</h2>" in content
    assert "<p>VERSUS</p>" in content
    for heading in (
        "PETITION UNDER SECTION 13 OF THE HINDU MARRIAGE ACT, 1955",
        "MATERIAL FACTS AND CHRONOLOGY",
        "GROUNDS PLEADED — COMPLETE ONLY WHERE INSTRUCTED AND LEGALLY SUSTAINABLE",
        "GROUNDS",
        "PRAYER",
        "VERIFICATION",
    ):
        assert f"<h2>{heading}</h2>" in content

    # The validator returns the distinct placeholders it successfully validates.
    validated_keys = set(validate_placeholders(content, draft["field_schema"]))
    field_keys = {field["key"] for field in draft["field_schema"]["fields"]}
    assert validated_keys == field_keys
    assert {
        "case.court_name",
        "case.case_number",
        "client.full_name",
        "details.marriage_date",
        "details.jurisdiction_facts",
        "details.ground_cruelty_pleaded",
        "details.final_reliefs",
    } <= field_keys
