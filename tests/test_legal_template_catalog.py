import hashlib
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import insert

from app.models.legal_template import LegalTemplate
from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.legal_template_seed import collect_drafts
from app.resources.legal_templates.v1.legal_template_drafts import get_primary_drafts as get_frozen_primary_drafts
from app.services.template_content_storage import TemplateContentStorage
from app.services.legal_template_languages import validate_translation, select_approved_version
from app.services.legal_template_review import (
    submit_for_review, record_review, publish_template, require_editable_version,
)


def test_catalogue_coverage():
    drafts = collect_drafts()
    primary = [d for d in drafts if d["template_kind"] == "primary"]
    assert len(primary) == 51
    assert len({d["legal_category"] for d in primary}) == 16
    assert len(drafts) == 298
    assert len({d["template_key"] for d in drafts}) == len(drafts)
    assert all(d["status"] == d["review_status"] == "draft" for d in drafts)


def test_frozen_v1_divorce_catalog_matches_original_integrity_digest():
    draft = next(
        item for item in get_frozen_primary_drafts()
        if item["template_key"] == "family-matrimonial-law:divorce-petition-draft:primary"
    )
    payload = {
        "schema_version": 1,
        "content_html": draft["content_html"],
        "original_content_html": None,
        "formatted_content_html": None,
    }

    assert hashlib.sha256(TemplateContentStorage.encode(payload)).hexdigest() == (
        "6e1232347de486922932f30679ef091a329f4f73b9c2a98c18b35ca9f5cb2530"
    )
    assert [field["key"] for field in draft["field_schema"]["fields"]] == [
        "client.full_name",
        "client.address",
        "details.addressee",
        "case.case_number",
        "details.relationship",
        "details.family_history",
        "details.marriage_date",
        "details.marriage_location",
        "details.respondent_name",
        "details.respondent_address",
        "details.matrimonial_facts",
        "details.material_facts",
        "details.requested_action",
        "details.supporting_records",
        "details.signing_place",
        "details.signing_date",
    ]


def test_invalid_fields():
    with pytest.raises(ValueError):
        TemplateFieldSchema(fields=[{"key": "client.aadhaar", "label": "ID", "field_type": "text"}])


def test_translation_preserves_placeholders():
    d = collect_drafts()[0]
    with pytest.raises(ValueError):
        validate_translation(d["content_html"], d["content_html"].replace("client.full_name", "client.email"),
                             d["field_schema"], d["field_schema"])


def test_translation_rejects_script():
    d = collect_drafts()[0]
    with pytest.raises(ValueError):
        validate_translation(d["content_html"], d["content_html"] + "<script>alert(1)</script>",
                             d["field_schema"], d["field_schema"])


def test_review_lifecycle():
    d = collect_drafts()[0]
    template = SimpleNamespace(id=uuid.uuid4(), status="draft")
    version = SimpleNamespace(template_id=template.id, review_status="draft",
                              content_html=d["content_html"], field_schema=d["field_schema"],
                              reviewed_by=None, reviewed_at=None, review_notes=None, published_at=None,
                              language_code="en", version_number=1)
    with pytest.raises(ValueError):
        publish_template(template, version)
    submit_for_review(template, version)
    assert template.status == "in_review"
    assert select_approved_version([version], "en") is None
    record_review(template, version, uuid.uuid4(), approved=False, notes="Correct facts")
    assert version.review_status == "draft"
    submit_for_review(template, version)
    record_review(template, version, uuid.uuid4(), approved=True)
    assert version.published_at is None
    publish_template(template, version)
    assert version.published_at is not None
    assert template.status == "published"
    assert select_approved_version([version], "EN") is version
    assert select_approved_version([version], "mr") is None
    with pytest.raises(ValueError):
        require_editable_version(version)


def test_partial_index_predicate_is_literal():
    statement = insert(LegalTemplate).values(template_key="test").on_conflict_do_nothing(
        index_elements=[LegalTemplate.template_key],
        index_where=text("template_scope = 'system'"),
    )
    assert "ON CONFLICT (template_key) WHERE template_scope = 'system'" in str(
        statement.compile(dialect=postgresql.dialect())
    )


def test_changed_system_draft_is_appended_without_mutating_existing_versions():
    from unittest.mock import Mock
    from app.services.legal_template_seed import add_changed_draft_versions

    template_id = uuid.uuid4()
    template = SimpleNamespace(id=template_id, template_scope="system")
    existing = SimpleNamespace(version_number=1, content_html="<p>Old</p>",
                               field_schema={"schema_version": 1, "fields": []},
                               review_status="approved", published_at=object())
    draft = {
        "template_key": "family-matrimonial-law:divorce-petition-draft:primary",
        "content_html": "<p>New</p>",
        "field_schema": {"schema_version": 1, "fields": []},
    }
    db = Mock()
    db.scalar.return_value = template
    db.scalars.return_value.all.return_value = [existing]

    counts = add_changed_draft_versions(db, [draft])

    assert counts == {"versions_created": 1, "versions_unchanged": 0, "templates_missing": 0}
    added = db.add.call_args.args[0]
    assert added.template_id == template_id
    assert added.version_number == 2
    assert added.review_status == "draft"
    assert added.published_at is None
    assert existing.content_html == "<p>Old</p>"
    assert existing.published_at is not None
    db.flush.assert_called_once()


def test_divorce_petition_v3_has_structured_conditional_pleadings():
    draft = next(
        item for item in collect_drafts()
        if item["template_key"] == "family-matrimonial-law:divorce-petition-draft:primary"
    )
    schema = draft["field_schema"]
    fields = {field["key"]: field for field in schema["fields"]}
    content = draft["content_html"]

    assert schema["schema_version"] == 2
    assert len(fields) >= 40
    assert fields["details.matrimonial_events"]["field_type"] == "repeater"
    assert fields["details.matrimonial_events"]["min_items"] == 1
    assert fields["details.children_details"]["required_when"] == [
        {"field": "details.children_exist", "operator": "equals", "value": "yes"}
    ]
    assert fields["details.cruelty_particulars"]["required_when"] == [
        {"field": "details.ground_cruelty_pleaded", "operator": "equals", "value": "pleaded"}
    ]
    assert fields["details.desertion_particulars"]["required_when"] == [
        {"field": "details.ground_desertion_pleaded", "operator": "equals", "value": "pleaded"}
    ]
    assert fields["details.documents_and_evidence"]["field_type"] == "repeater"
    assert "Section 19" in content
    assert "Section 23" in content
    assert "<p>1. <strong>Date of marriage:" in content
    assert "Hindu Marriage Act, 1955" in draft["name"]
