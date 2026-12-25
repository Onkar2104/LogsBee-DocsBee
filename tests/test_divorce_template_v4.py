import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services.legal_template_missing_fields import detect_missing_fields
from app.services.legal_template_review import record_review, submit_for_review
from app.services.template_content_storage import TemplateContentStorage


@pytest.fixture
def divorce_draft():
    path = TemplateContentStorage.ROOT / "hindu_marriage_act_divorce_petition.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_committed_divorce_draft_passes_submission_and_approval(divorce_draft):
    template = SimpleNamespace(id=uuid4(), status="published")
    version = SimpleNamespace(
        template_id=template.id,
        content_html=divorce_draft["content_html"],
        field_schema=divorce_draft["field_schema"],
        review_status="draft",
        published_at=None,
    )
    reviewer_id = uuid4()

    submit_for_review(template, version)
    assert version.review_status == "pending_review"
    record_review(template, version, reviewer_id, approved=True, notes="Test review")

    assert version.review_status == "approved"
    assert version.reviewed_by == reviewer_id
    assert version.published_at is None
    assert template.status == "published"
    assert version.content_html == divorce_draft["content_html"]
    assert version.field_schema == divorce_draft["field_schema"]


@pytest.mark.parametrize(
    ("markup", "error"),
    [
        ("<script>unsafe</script>", "Unsupported template HTML"),
        ('<p onclick="unsafe()">Text</p>', "Unsupported template attribute"),
        ('<p style="text-align: center; color: red">Text</p>', "Unsupported template style"),
        ("<!-- Text -->", "Template comments are not allowed"),
        ("{{/each}}", "Unmatched repeatable section end"),
        (
            "{{#each details.children_details}}{{item.undeclared}}{{/each}}",
            "Undeclared repeater item fields",
        ),
    ],
)
def test_review_still_rejects_unsafe_html_and_invalid_repeater_tokens(divorce_draft, markup, error):
    template = SimpleNamespace(id=uuid4(), status="published")
    version = SimpleNamespace(
        template_id=template.id,
        content_html=divorce_draft["content_html"] + markup,
        field_schema=divorce_draft["field_schema"],
        review_status="draft",
    )

    with pytest.raises(ValueError, match=error):
        submit_for_review(template, version)
    assert version.review_status == "draft"

    version.review_status = "pending_review"
    with pytest.raises(ValueError, match=error):
        record_review(template, version, uuid4(), approved=True)
    assert version.review_status == "pending_review"


def test_wizard_field_lists_include_all_divorce_fields_and_repeater_items(divorce_draft):
    html, schema = divorce_draft["content_html"], divorce_draft["field_schema"]
    active_choices = {"details.registration_status": "registered", "details.has_children": "yes"}
    result = detect_missing_fields(html, schema, active_choices)
    all_fields = result["available_fields"] + result["missing_required_fields"] + result["missing_optional_fields"]
    assert result["total_fields"] == len(all_fields) == 50
    assert {field["key"] for field in all_fields} == {field["key"] for field in schema["fields"]}

    repeaters = {
        field["key"]: [item["key"] for item in field["item_fields"]]
        for field in all_fields
        if field["field_type"] == "repeater"
    }
    assert repeaters == {
        "details.registration_details": ["date", "place"],
        "details.children_details": ["name", "dob", "residing_with"],
        "details.cruelty_incidents": ["date", "description"],
    }
    assert {field["key"] for field in result["missing_required_fields"]} & repeaters.keys() == {
        "details.registration_details", "details.children_details",
    }
    assert {field["key"] for field in result["missing_optional_fields"]} & repeaters.keys() == {
        "details.cruelty_incidents",
    }

    inactive = detect_missing_fields(
        html, schema, {"details.registration_status": "not_registered", "details.has_children": "no"}
    )
    assert {field["key"] for field in inactive["missing_optional_fields"]} & repeaters.keys() == repeaters.keys()

    values = {
        **active_choices,
        "details.registration_details": [{"date": "2020-01-02", "place": "Test office"}],
        "details.children_details": [
            {"name": "First child", "dob": "2021-03-04", "residing_with": "petitioner"},
            {"name": "Second child", "dob": "2022-05-06", "residing_with": "respondent"},
        ],
        "details.cruelty_incidents": [
            {"date": "2024-01-01", "description": "First incident"},
            {"date": "2024-02-02", "description": "Second incident"},
        ],
    }
    filled = detect_missing_fields(html, schema, values)
    assert {field["key"] for field in filled["available_fields"]} & repeaters.keys() == repeaters.keys()


def test_flat_repeater_placeholder_is_counted_once():
    key = "details.rows"
    schema = {
        "schema_version": 2,
        "fields": [{
            "key": key,
            "label": "Rows",
            "field_type": "repeater",
            "item_fields": [{"key": "name", "label": "Name", "field_type": "text"}],
        }],
    }
    result = detect_missing_fields("<p>{{details.rows}}</p>", schema, {})
    assert result["total_fields"] == 1
    assert [field["key"] for field in result["missing_optional_fields"]] == [key]
