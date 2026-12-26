"""Explicit, insert-only seeding of unreviewed system template drafts."""
import argparse
import uuid

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.models.client import utc_now
from app.models.legal_template import LegalTemplate, LegalTemplateVersion
from app.services.legal_template_drafts import get_primary_drafts
from app.services.legal_supporting_template_drafts import get_supporting_drafts
from app.services.legal_template_languages import validate_translation


def collect_drafts():
    drafts = get_primary_drafts() + get_supporting_drafts()
    keys = set()
    for draft in drafts:
        key = draft["template_key"]
        if key in keys or len(key) > 150:
            raise ValueError("Duplicate or oversized system template key")
        keys.add(key)
        validate_translation(draft["content_html"], draft["content_html"],
                             draft["field_schema"], draft["field_schema"])
    return drafts


def seed_system_templates(db, drafts=None):
    """Caller owns transaction. Never update existing templates or versions."""
    if drafts is None:
        drafts = collect_drafts()
    counts = {"templates_created": 0, "versions_created": 0, "templates_existing": 0}
    for draft in sorted(drafts, key=lambda item: item["template_key"]):
        now = utc_now()
        values = {key: draft[key] for key in (
            "name", "template_key", "template_kind", "jurisdiction",
            "legal_category", "case_type", "document_type"
        )}
        statement = insert(LegalTemplate).values(
            **values, id=uuid.uuid4(), account_id=None, template_scope="system",
            status="draft", created_at=now, updated_at=now,
        ).on_conflict_do_nothing(
            index_elements=[LegalTemplate.template_key],
            index_where=text("template_scope = 'system'"),
        ).returning(LegalTemplate.id)
        template_id = db.execute(statement).scalar_one_or_none()
        if template_id is None:
            existing = db.execute(select(LegalTemplate).where(
                LegalTemplate.template_scope == "system",
                LegalTemplate.template_key == draft["template_key"],
            ).with_for_update()).scalar_one()
            for key in ("template_kind", "jurisdiction", "legal_category", "case_type", "document_type"):
                if getattr(existing, key) != draft[key]:
                    raise ValueError("Existing system template identity mismatch")
            counts["templates_existing"] += 1
            # Existing templates, including archived ones, are entirely untouched.
            continue
        counts["templates_created"] += 1
        db.execute(insert(LegalTemplateVersion).values(
            id=uuid.uuid4(), template_id=template_id, version_number=1,
            language_code="en", content_html=draft["content_html"],
            field_schema=draft["field_schema"], review_status="draft",
            created_at=now,
        ))
        counts["versions_created"] += 1
    return counts



def _existing_version_matches_draft(db, template, version, draft):
    """Compare canonical repository content when a system version is externalized."""
    content_html = version.content_html
    if (
        template.template_scope == "system"
        and getattr(version, "fallback_created_at", None) is None
        and getattr(version, "repository_content_path", None)
        and getattr(version, "canonical_content_sha256", None)
    ):
        from app.services.template_content_storage import TemplateContentStorage

        content_html = TemplateContentStorage.resolve(db, template, version)["content_html"]
    return (
        content_html == draft["content_html"]
        and version.field_schema == draft["field_schema"]
    )


def add_changed_draft_versions(db, drafts=None):
    """Append changed draft versions without mutating any existing version.

    Published versions remain active until the new draft completes the normal
    legal-review and publication workflow.
    """
    if drafts is None:
        drafts = collect_drafts()
    counts = {"versions_created": 0, "versions_unchanged": 0, "templates_missing": 0}
    for draft in sorted(drafts, key=lambda item: item["template_key"]):
        template = db.scalar(select(LegalTemplate).where(
            LegalTemplate.template_scope == "system",
            LegalTemplate.template_key == draft["template_key"],
        ).with_for_update())
        if template is None:
            counts["templates_missing"] += 1
            continue
        versions = db.scalars(select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.language_code == "en",
        ).with_for_update()).all()
        if any(
            _existing_version_matches_draft(db, template, version, draft)
            for version in versions
        ):
            counts["versions_unchanged"] += 1
            continue
        next_number = max((version.version_number for version in versions), default=0) + 1
        db.add(LegalTemplateVersion(
            id=uuid.uuid4(),
            template_id=template.id,
            version_number=next_number,
            language_code="en",
            content_html=draft["content_html"],
            field_schema=draft["field_schema"],
            review_status="draft",
            created_at=utc_now(),
        ))
        counts["versions_created"] += 1
    db.flush()
    return counts

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--refresh-drafts", action="store_true",
                      help="Append changed English draft versions; never overwrite or publish")
    args = parser.parse_args()
    drafts = collect_drafts()
    if args.dry_run:
        print({"primary": sum(d["template_kind"] == "primary" for d in drafts),
               "supporting": sum(d["template_kind"] == "supporting" for d in drafts),
               "total": len(drafts), "database_writes": 0})
        return
    from app.db.session import SessionLocal
    with SessionLocal.begin() as db:
        counts = (add_changed_draft_versions(db, drafts) if args.refresh_drafts
                  else seed_system_templates(db, drafts))
    print(counts)


if __name__ == "__main__":
    main()
