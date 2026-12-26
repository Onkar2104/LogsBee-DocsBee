import json
from html import unescape
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.schemas.case import CaseCreationRequest
from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services import case_primary_document
from app.services.case_creation_preview import CaseCreationPreview
from app.services.case_primary_document import CasePrimaryDocument
from app.services.case_service import CaseService
from app.services.case_template_selection import CaseTemplateSelectionService
from app.services.client_service import ClientService
from app.services.legal_template_missing_fields import detect_missing_fields
from app.services.legal_template_rendering import render_template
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
        ("{{/if}}", "Unmatched conditional clause end"),
        (
            "<p>{{#if details.has_children equals yes}}Text</p>{{/if}}",
            "Conditional clause cannot cross HTML element boundaries",
        ),
        (
            "{{#if details.has_children equals unknown}}Text{{/if}}",
            "Conditional clause comparison requires a declared select option or boolean",
        ),
        (
            "{{#if details.unknown is_not_empty}}Text{{/if}}",
            "Conditional clause requires a declared, non-sensitive field",
        ),
        (
            "&#123;&#123;#if details.has_children equals yes}}Text{{/if}}",
            "Conditional clause tokens must be literal template text",
        ),
        (
            "{{#if details.has_children equals yes}}<script>unsafe</script>{{/if}}",
            "Unsupported template HTML",
        ),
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
        "details.reconciliation_attempts": ["date", "particulars"],
        "details.prior_litigation_details": ["date", "particulars"],
    }
    assert {field["key"] for field in result["missing_required_fields"]} & repeaters.keys() == {
        "details.registration_details", "details.children_details",
    }
    assert {field["key"] for field in result["missing_optional_fields"]} & repeaters.keys() == {
        "details.cruelty_incidents", "details.reconciliation_attempts", "details.prior_litigation_details",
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
        "details.reconciliation_attempts": [{"particulars": "Mediation took place."}],
        "details.prior_litigation_details": [{"particulars": "Test case reference and status."}],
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


CHILDREN = [
    {"name": "First child", "dob": "2016-03-04", "residing_with": "petitioner"},
    {"name": "Second child", "dob": "2018-05-06", "residing_with": "respondent"},
]


@pytest.fixture
def complete_values():
    return {
        "client.full_name": "Test Petitioner",
        "client.address": "Petitioner residence",
        "client.occupation": "Petitioner occupation",
        "case.filing_date": "2026-01-15",
        "details.city_district": "Test district",
        "details.petitioner_father_name": "Petitioner's parent",
        "details.petitioner_age": 36,
        "details.respondent_full_name": "Test Respondent",
        "details.respondent_father_name": "Respondent's parent",
        "details.respondent_age": 35,
        "details.respondent_occupation": "Respondent occupation",
        "details.respondent_address": "Respondent residence",
        "details.divorce_grounds": "both",
        "details.marriage_date": "2014-01-02",
        "details.marriage_place": "Marriage venue",
        "details.registration_status": "registered",
        "details.registration_details": [{"date": "2014-01-07", "place": "Registration office"}],
        "details.petitioner_prior_status": "unmarried",
        "details.petitioner_prior_residence": "Former petitioner residence",
        "details.respondent_prior_status": "unmarried",
        "details.respondent_prior_residence": "Former respondent residence",
        "details.matrimonial_home_address": "Shared residence",
        "details.has_children": "yes",
        "details.children_details": CHILDREN,
        "details.cruelty_behaviour": "abusive",
        "details.first_cruelty_date": "2020-03-04",
        "details.first_cruelty_place": "Incident venue",
        "details.first_cruelty_incident": "made the statement described by the Petitioner",
        "details.cruelty_incidents": [
            {"date": "2020-05-06", "description": "the first further incident occurred"},
            {"date": "2021-07-08", "description": "the second further incident occurred"},
        ],
        "details.desertion_date": "2022-01-01",
        "details.desertion_continuity": "confirmed",
        "details.has_prior_litigation": "no",
        "details.jurisdiction_facts": "The marriage was solemnized in the Test district",
        "details.court_fee_amount": "100",
        "details.filing_place": "Test district",
        "details.verification_place": "Test district",
        "details.verification_date": "2026-02-03",
    }


def render(draft, values, *, finalize=False):
    return render_template(draft["content_html"], draft["field_schema"], values, finalize=finalize)


@pytest.mark.parametrize("child_count", [0, 1, 2])
@pytest.mark.parametrize(
    ("grounds", "section", "breakdown"),
    [
        ("cruelty", "13(1)(ia)", "continuous acts of cruelty"),
        ("desertion", "13(1)(ib)", "desertion"),
        ("both", "13(1)(ia) and 13(1)(ib)", "continued cruelty and desertion"),
    ],
)
@pytest.mark.parametrize("registered", [True, False])
def test_selected_facts_are_exclusive(
    divorce_draft, complete_values, child_count, grounds, section, breakdown, registered,
):
    values = {
        **complete_values,
        "details.divorce_grounds": grounds,
        "details.has_children": "yes" if child_count else "no",
        "details.children_details": CHILDREN[:child_count] if child_count else CHILDREN,
        "details.registration_status": "registered" if registered else "not_registered",
        "details.marriage_annexure_attached": True,
    }
    result = render(divorce_draft, values, finalize=True)
    assert result["ready_to_finalize"], result["errors"]
    html = unescape(result["content_html"])

    assert ("That no child was born out of the said wedlock." in html) is (child_count == 0)
    assert ("the particulars of the child or children born out of the said wedlock" in html) is (child_count > 0)
    assert ("Name: First child" in html) is (child_count >= 1)
    assert ("Name: Second child" in html) is (child_count == 2)
    assert ("registered on 07-01-2014 at Registration office." in html) is registered
    assert ("The said marriage was not registered." in html) is (not registered)
    assert ("A copy of the Marriage Certificate" in html) is registered
    assert ("Respondent's behavior gradually became abusive" in html) is (grounds != "desertion")
    assert ("the second further incident occurred" in html) is (grounds != "desertion")
    assert ("the Respondent voluntarily and without any reasonable cause" in html) is (grounds != "cruelty")
    assert ("continuous period of at least two years" in html) is (grounds != "cruelty")
    assert f"That due to the {breakdown} by the Respondent" in html
    assert f"Pass a decree of divorce under Section {section} of the Hindu Marriage Act" in html
    assert ("13(1)(ia)" in html) is (grounds != "desertion")
    assert ("13(1)(ib)" in html) is (grounds != "cruelty")
    assert "{{" not in html
    assert "[Not provided:" not in html


RELIEF_CLAUSES = {
    "maintenance": "Grant permanent alimony and maintenance to the Petitioner as deemed fit.",
    "custody": "Grant custody of the minor child or children to the Petitioner as deemed fit.",
    "costs": "Award the costs of the present proceedings in favor of the Petitioner.",
    "other_relief": "Pass any other order(s) or relief(s) as this Hon'ble Court may deem fit and proper",
}


@pytest.mark.parametrize(
    "selected",
    [(), ("maintenance",), ("custody",), ("costs", "other_relief"), tuple(RELIEF_CLAUSES)],
)
def test_prayer_contains_only_selected_relief(divorce_draft, complete_values, selected):
    values = {**complete_values, **{f"details.request_{key}": key in selected for key in RELIEF_CLAUSES}}
    html = unescape(render(divorce_draft, values, finalize=True)["content_html"])
    for key, clause in RELIEF_CLAUSES.items():
        assert (clause in html) is (key in selected)
    prayer = html.split(">PRAYER</h2>", 1)[1].split("</ol>", 1)[0]
    assert prayer.count("<li>") == 1 + len(selected)
    assert "(Optional)" not in prayer and "[Not provided:" not in prayer


def test_declaring_no_children_suppresses_a_stale_custody_request(divorce_draft, complete_values):
    values = {**complete_values, "details.has_children": "no", "details.request_custody": True}
    html = render(divorce_draft, values, finalize=True)["content_html"]
    assert RELIEF_CLAUSES["custody"] not in html
    assert "That no child was born out of the said wedlock." in html


def test_missing_selected_particulars_are_reported_and_block_finalization(divorce_draft, complete_values):
    missing = {
        "details.registration_details", "details.children_details", "details.first_cruelty_incident",
        "details.desertion_date", "details.desertion_continuity", "details.prior_litigation_details",
    }
    values = {key: value for key, value in complete_values.items() if key not in missing}
    values["details.has_prior_litigation"] = "yes"
    preview = render(divorce_draft, values)
    finished = render(divorce_draft, values, finalize=True)
    wizard = detect_missing_fields(divorce_draft["content_html"], divorce_draft["field_schema"], values)
    assert {field["key"] for field in wizard["missing_required_fields"]} == set(preview["missing_required"]) == missing
    assert not preview["ready_to_finalize"]
    assert finished["errors"] == dict.fromkeys(missing, "Required field is missing")
    assert finished["content_html"] is None
    assert "continuous period of at least two years" not in preview["content_html"]


def test_unanswered_decisions_do_not_select_default_clauses(divorce_draft, complete_values):
    choices = {"details.divorce_grounds", "details.has_children", "details.registration_status"}
    values = {key: value for key, value in complete_values.items() if key not in choices}
    preview = render(divorce_draft, values)
    assert set(preview["missing_required"]) == choices
    for text in ("Name: First child", "no child was born", "Registration office", "not registered",
                 "Pass a decree", "behavior gradually became", "left the matrimonial home"):
        assert text not in preview["content_html"]


def test_empty_optional_fields_leave_no_placeholders_or_unconfirmed_annexure(divorce_draft, complete_values):
    values = {
        **complete_values,
        "details.reconciliation_attempts": [],
        "details.cruelty_incidents": [],
        "details.request_maintenance": None,
        "details.marriage_annexure_attached": None,
        "details.advocate_name": "Test Advocate",
        "details.has_prior_litigation": "yes",
        "details.prior_litigation_details": [{"particulars": "Earlier petition, disposed of."}],
    }
    html = render(divorce_draft, values, finalize=True)["content_html"]
    assert "[Not provided:" not in html
    assert "Annexure-A" not in html
    assert "reconciliation were made" not in html
    assert "further incident" not in html
    assert "<strong>Test Advocate</strong><br>Advocate for the Petitioner</p>" in html
    assert "Earlier petition, disposed of." in html and "there has been no previous proceeding" not in html
    assert all(clause not in html for clause in RELIEF_CLAUSES.values())


def test_new_case_preview_matches_finalized_primary_document(divorce_draft, complete_values, monkeypatch):
    account_id, actor_id, client_id, version_id = (uuid4() for _ in range(4))
    template = SimpleNamespace(
        id=uuid4(), template_scope="system", jurisdiction="IN",
        legal_category=divorce_draft["legal_category"], case_type=divorce_draft["case_type"],
        document_type=divorce_draft["document_type"],
    )
    version = SimpleNamespace(
        id=version_id, language_code="en", content_html=divorce_draft["content_html"],
        field_schema=divorce_draft["field_schema"],
    )
    client = SimpleNamespace(
        id=client_id, account_id=account_id, is_archived=False, first_name="Test", last_name="Petitioner",
        address=complete_values["client.address"], occupation=complete_values["client.occupation"],
        phone_number=None, email=None, date_of_birth=None,
    )
    details = {key: value for key, value in complete_values.items() if key.startswith("details.")}
    details.update({
        "details.divorce_grounds": "desertion", "details.has_children": "no",
        "details.registration_status": "not_registered", "details.request_costs": True,
        "details.has_prior_litigation": "yes",
        "details.prior_litigation_details": [{"date": "2024-02-29", "particulars": "Test case order."}],
    })
    data = CaseCreationRequest(
        case_title="Test petition", case_type=divorce_draft["case_type"],
        legal_category=template.legal_category, filing_date=complete_values["case.filing_date"],
        template={"template_id": template.id, "version_id": version_id, "values": details, "mode": "finalize"},
    )
    case = SimpleNamespace(
        **data.legacy_case_data().model_dump(), id=uuid4(), account_id=account_id, is_archived=False,
        client_id=client_id, created_by=actor_id, primary_template_version_id=version_id, document_language="en",
    )
    db = Mock()
    db.info = {"new_template_cases": [case]}
    db.scalar.return_value = None
    monkeypatch.setattr(ClientService, "require_permission", lambda *_: (account_id, actor_id, False))
    monkeypatch.setattr(ClientService, "get_visible", lambda *args, **kwargs: client)
    monkeypatch.setattr(CaseService, "get_visible", lambda *args, **kwargs: (case, client))
    monkeypatch.setattr(CaseTemplateSelectionService, "resolve", lambda *args, **kwargs: {
        "template": template, "version": version,
    })
    monkeypatch.setattr(case_primary_document, "load_case_details", lambda *args, **kwargs: details)

    preview = CaseCreationPreview.prepare(db, object(), client_id, data)
    document = CasePrimaryDocument.create(db, object(), case.id, data)
    assert preview["ready_to_finalize"]
    assert preview["content_html"] == document.content
    assert "That no child was born out of the said wedlock." in document.content
    assert "The said marriage was not registered." in document.content
    assert RELIEF_CLAUSES["costs"] in document.content
    assert "13(1)(ia)" not in document.content
    assert "29-02-2024 Test case order." in document.content
    assert "Verified at Test district on 03-02-2026." in document.content
    assert preview["values"]["case.filing_date"] == "2026-01-15"
    saved = json.loads(document.template_values_snapshot)
    assert saved["details.desertion_date"] == "2022-01-01"
    assert saved["details.prior_litigation_details"][0]["date"] == "2024-02-29"


def test_all_petition_dates_use_day_month_year(divorce_draft, complete_values):
    values = {
        **complete_values,
        "details.has_prior_litigation": "yes",
        "details.prior_litigation_details": [
            {"date": "2024-02-29", "particulars": "First proceeding, orders passed."},
            {"date": "2023-03-05", "particulars": "Second proceeding, pending."},
            {"particulars": "Third proceeding, date unknown."},
        ],
        "details.reconciliation_attempts": [
            {"date": "2020-02-29", "particulars": "A mediation session took place."},
            {"date": "", "particulars": "Later discussions did not resolve the dispute."},
        ],
    }
    preview = render(divorce_draft, values)
    finished = render(divorce_draft, values, finalize=True)
    assert preview["ready_to_finalize"] and finished["ready_to_finalize"]
    assert preview["content_html"] == finished["content_html"]
    html = finished["content_html"]
    for text in (
        "solemnized on 02-01-2014",
        "registered on 07-01-2014",
        "Date of Birth: 04-03-2016",
        "Date of Birth: 06-05-2018",
        "On 04-03-2020",
        "That on 06-05-2020",
        "That on 08-07-2021",
        "That on 01-01-2022",
        "29-02-2024 First proceeding, orders passed.",
        "05-03-2023 Second proceeding, pending.",
        "Third proceeding, date unknown.",
        "29-02-2020 A mediation session took place.",
        "Later discussions did not resolve the dispute.",
        "<strong>DATE:</strong> 15-01-2026",
        "Verified at Test district on 03-02-2026.",
    ):
        assert text in html
    assert html.count("solemnized on 02-01-2014") == 1
    assert "on 02-01-2014.</li>" in html
    assert "[Not provided:" not in html
    assert "2024-02-29" not in html and "2022-01-01" not in html


@pytest.mark.parametrize(
    ("key", "bad_value"),
    [
        ("details.marriage_date", "2023-02-29"),
        ("details.first_cruelty_date", "2020-4-03"),
        ("details.desertion_date", "2022-01-01T00:00:00+05:30"),
        ("details.verification_date", "2026-02-30"),
        ("details.registration_details", [{"date": "2014-13-01", "place": "Registration office"}]),
        ("details.cruelty_incidents", [{"date": "2021-02-29", "description": "Incident particulars"}]),
        ("details.prior_litigation_details", [{"date": "2025-02-29", "particulars": "Case order"}]),
        ("details.reconciliation_attempts", [{"date": "29-02-2024", "particulars": "Mediation"}]),
    ],
)
def test_invalid_calendar_dates_block_preview_and_finalization(divorce_draft, complete_values, key, bad_value):
    values = {**complete_values, "details.has_prior_litigation": "yes", key: bad_value}
    for finalize in (False, True):
        result = render(divorce_draft, values, finalize=finalize)
        assert key in result["errors"]
        assert result["content_html"] is None
        assert not result["ready_to_finalize"]


def test_missing_required_calendar_date_blocks_finalization(divorce_draft, complete_values):
    values = {**complete_values, "details.verification_date": None}
    preview = render(divorce_draft, values)
    assert "[Required: Date of verification]" in preview["content_html"]
    finished = render(divorce_draft, values, finalize=True)
    assert finished["errors"] == {"details.verification_date": "Required field is missing"}
    assert finished["content_html"] is None


def test_templates_without_date_format_keep_iso_rendering_and_schema_shape():
    schema = TemplateFieldSchema.model_validate({
        "fields": [{"key": "details.date", "label": "Date", "field_type": "date"}],
    }).model_dump(mode="json")
    assert "date_format" not in schema["fields"][0]
    assert render_template("<p>{{details.date}}</p>", schema, {
        "details.date": "2024-02-09",
    })["content_html"] == "<p>2024-02-09</p>"
