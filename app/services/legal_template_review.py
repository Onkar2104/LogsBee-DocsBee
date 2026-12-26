"""Internal lifecycle helpers. API callers must authenticate and authorize actors,
verify lawyer reviewer eligibility, and lock template/version rows in a transaction.
These helpers do not expose routes or commit transactions.
"""
from uuid import UUID

from app.models.client import utc_now
from app.services.legal_template_placeholders import validate_placeholders


def _check(template, version):
    if template.id is None or version.template_id != template.id:
        raise ValueError("Version does not belong to template")
    if template.status == "archived":
        raise ValueError("Archived template cannot be reviewed")


def submit_for_review(template, version):
    _check(template, version)
    if version.review_status != "draft":
        raise ValueError("Only drafts can be submitted")
    validate_placeholders(version.content_html, version.field_schema)
    version.review_status = "pending_review"
    version.reviewed_by = None
    version.reviewed_at = None
    version.review_notes = None
    if template.status == "draft":
        template.status = "in_review"


def record_review(template, version, reviewer_id: UUID, *, approved: bool, notes: str = ""):
    _check(template, version)
    if version.review_status != "pending_review":
        raise ValueError("Only pending versions can be reviewed")
    if not isinstance(reviewer_id, UUID):
        raise ValueError("Reviewer identity is required")
    notes = notes.strip()
    if len(notes) > 10000 or (not approved and not notes):
        raise ValueError("Valid correction notes are required for rejection")
    if approved:
        validate_placeholders(version.content_html, version.field_schema)
    version.review_status = "approved" if approved else "draft"
    version.reviewed_by = reviewer_id
    version.reviewed_at = utc_now()
    version.review_notes = notes or None


def publish_template(template, version):
    _check(template, version)
    if (version.review_status != "approved" or version.reviewed_by is None
            or version.reviewed_at is None):
        raise ValueError("Publication requires an approved version")
    if version.published_at is None:
        version.published_at = utc_now()
    template.status = "published"


def require_editable_version(version):
    if version.review_status != "draft":
        raise ValueError("Create a new draft version instead of editing this version")
