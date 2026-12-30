"""Complete pinned case templates without silently replacing document edits."""
import json
from hashlib import sha256
from datetime import datetime, timezone

from fastapi import HTTPException
from app.core.api_errors import TemplateValidationError
from sqlalchemy import select
from difflib import SequenceMatcher

from app.models.document import Document
from app.models.legal_template import LegalTemplate, LegalTemplateVersion
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.case_service import CaseService
from app.services.client_service import ClientService
from app.services.legal_template_client_mapping import map_client_fields
from app.services.legal_template_case_mapping import map_case_fields, load_case_details
from app.services.legal_template_missing_fields import detect_missing_fields
from app.services.legal_template_rendering import render_template
from app.services.template_content_storage import TemplateContentStorage
from app.services.legal_template_persistence import save_template_details
from app.services.legal_template_value_validation import validate_values
from app.services.legal_case_template_catalog import resolve_case_template
from app.services.document_association_service import DocumentAssociationService


def merge_template_changes(previous, current, updated):
    """Apply only non-conflicting template changes to the current HTML."""
    if previous is None:
        raise HTTPException(409, "Previous template values are unavailable. Document update blocked.")
    if current == previous:
        return updated
    if previous == updated:
        return current
    # Bound expensive character comparisons and fail closed for unusually large edited documents.
    if max(len(previous), len(current), len(updated)) > 100_000:
        raise HTTPException(409, "Edited document is too large for safe automatic merging. Case details remain saved.")
    manual = SequenceMatcher(None, previous, current, autojunk=False).get_opcodes()
    changes = SequenceMatcher(None, previous, updated, autojunk=False).get_opcodes()
    # Only apply changes wholly inside unchanged regions, never across manual edits.
    edits = []
    for tag, start, end, new_start, new_end in changes:
        if tag == "equal":
            continue
        matches = [(a, b, x, y) for kind, a, b, x, y in manual
                   if kind == "equal" and a < start and end < b]
        if len(matches) != 1:
            raise HTTPException(409, "Updated case details overlap manual document edits. Document update blocked.")
        a, b, x, y = matches[0]
        # Repeated surrounding text makes character alignment ambiguous.
        # Require a unique unchanged context in both versions before patching.
        left, right = max(a, start - 32), min(b, end + 32)
        context = previous[left:right]
        if not context or previous.count(context) != 1 or current.count(context) != 1:
            raise HTTPException(409, "Repeated document text makes automatic updating ambiguous. Case details remain saved.")
        edits.append((x + start - a, x + end - a, updated[new_start:new_end]))
    for start, end, value in reversed(edits):
        current = current[:start] + value + current[end:]
    return current


class CaseTemplateCompletion:
    @classmethod
    def _load(cls, db, user, case_id, *, write=False):
        case, client = CaseService.get_visible(db, user, case_id,
            "cases.update" if write else "cases.view", lock=write)
        ClientService.get_visible(db, user, client.id, "clients.view", lock=write)
        CaseService.require_active(client)
        if case.is_archived or case.primary_template_version_id is None:
            raise HTTPException(409, "Active template-based case required.")
        row = db.execute(select(LegalTemplateVersion, LegalTemplate).join(
            LegalTemplate, LegalTemplate.id == LegalTemplateVersion.template_id
        ).where(LegalTemplateVersion.id == case.primary_template_version_id)).one_or_none()
        if row is None:
            raise HTTPException(409, "Pinned template is unavailable.")
        version, template = row
        entry = resolve_case_template(case.legal_category, case.case_type)
        if (not Repository.is_usable_version(template, version, existing_reference=True)
                or version.language_code != case.document_language
                or template.template_kind != "primary"
                or not ((template.template_scope == "system" and template.account_id is None)
                        or (template.template_scope == "custom" and template.account_id == case.account_id))
                or entry is None or entry["legal_category"] != template.legal_category
                or entry["case_type"] != template.case_type):
            raise HTTPException(409, "Pinned template is incompatible with this case.")
        query = select(Document).where(Document.account_id == case.account_id,
            Document.client_id == client.id, Document.case_id == case.id,
            Document.is_primary_case_document.is_(True), Document.is_deleted.is_(False))
        if write:
            query = query.with_for_update().execution_options(populate_existing=True)
        doc = db.scalar(query)
        if doc is None or doc.template_version_id != version.id:
            raise HTTPException(409, "Primary document is unavailable.")
        from app.services.document_service import DocumentService
        DocumentService._get_visible_document(db, doc.id, user)
        DocumentService._with_content(db, doc)
        if write and not DocumentAssociationService.can_manage(doc, user):
            raise HTTPException(403, "Only the document owner or account admin can complete this case.")
        return case, client, version, doc

    @staticmethod
    def _state(db, case, client, version, doc, *, content=None, include_original=False):
        if content is None:
            template = db.get(LegalTemplate, version.template_id)
            content = TemplateContentStorage.resolve(db, template, version)["content_html"]
        schema = TemplateFieldSchema.model_validate(version.field_schema)
        safe = {"schema_version": schema.schema_version, "fields": [f.model_dump(mode="json")
                for f in schema.fields if not f.sensitive]}
        values = map_client_fields(client, safe, account_id=case.account_id)
        values.update(map_case_fields(case, safe, account_id=case.account_id, client_id=client.id))
        values.update(load_case_details(db, case, safe, account_id=case.account_id, client_id=client.id))
        checked = validate_values(version.field_schema, values)
        snapshot = {f.key: checked["values"].get(f.key) for f in schema.fields if not f.sensitive}
        try:
            previous = json.loads(doc.template_values_snapshot or "null")
            original = render_template(content, version.field_schema, previous)["content_html"] if isinstance(previous, dict) and previous != snapshot else None
        except (ValueError, TypeError):
            previous, original = None, None
        rendered = render_template(content, version.field_schema, values)
        if previous == snapshot:
            original = rendered["content_html"]
        refresh_token = sha256(json.dumps([str(doc.id), str(version.id), doc.content, doc.template_values_snapshot, snapshot, rendered["content_html"]], ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        result = {"refresh_token": refresh_token, **rendered, **detect_missing_fields(content, version.field_schema, checked["values"]),
                "values": snapshot, "case_id": case.id, "primary_document_id": doc.id,
                "template_completion_status": case.template_completion_status,
                "refresh_required": previous != snapshot,
                "manual_edits_detected": original is None or original != doc.content}
        if include_original:
            result["_original"] = original
            result["_template_content"] = content
        return result

    @classmethod
    def inspect(cls, db, user, case_id):
        return cls._state(db, *cls._load(db, user, case_id))

    @classmethod
    def update(cls, db, user, case_id, values):
        try:
            case, client, version, doc = cls._load(db, user, case_id, write=True)
            save_template_details(db, user, case_id, version.field_schema, values)
            case.template_completion_status = "draft"
            case.finalized_at = case.finalized_by = None
            case.updated_by = ClientService.require_permission(user, "cases.update")[1]
            db.flush()
            result = cls._state(db, case, client, version, doc)
            ClientService.commit(db)
            return result
        except Exception:
            db.rollback()
            raise

    @classmethod
    def complete(cls, db, user, case_id, *, refresh=False, finalize=False, expected_refresh_token=None, preserve_manual_edits=False):
        try:
            case, client, version, doc = cls._load(db, user, case_id, write=True)
            state = cls._state(db, case, client, version, doc, include_original=True)
            template_content = state.pop("_template_content")
            original = state.pop("_original")
            issues = dict(state["errors"])
            if finalize and not state["ready_to_finalize"]:
                for field in state["missing_required_fields"]:
                    issues.setdefault(field["key"], "Required field is missing")
                if not issues:
                    raise HTTPException(422, "Resolve invalid or missing required fields first.")
            if issues:
                raise TemplateValidationError(issues)
            preserved_version_id = None
            if refresh:
                if expected_refresh_token != state["refresh_token"]:
                    raise HTTPException(409, "Document or case details changed. Reload case details before retrying.")
                if not state["refresh_required"]:
                    raise HTTPException(409, "Document is already up to date.")
                merged = merge_template_changes(original, doc.content, state["content_html"])
                was_external = doc.fallback_created_at is None
                doc.canonical_content_sha256 = None
                if was_external:
                    doc.fallback_created_at = datetime.now(timezone.utc)
                doc.content = merged
                doc.template_values_snapshot = json.dumps(state["values"], ensure_ascii=False, allow_nan=False)
                if was_external:
                    from sqlalchemy.orm.attributes import flag_modified
                    flag_modified(doc, "content")
                    flag_modified(doc, "template_values_snapshot")
                doc.backup_status = "not_backed_up"
                doc.updated_by = ClientService.require_permission(user, "cases.update")[1]
            elif finalize and state["refresh_required"]:
                raise HTTPException(409, "Refresh the primary document before finalizing.")
            if finalize:
                case.template_completion_status = "finalized"
                case.finalized_at = datetime.now(timezone.utc)
                case.finalized_by = ClientService.require_permission(user, "cases.update")[1]
            elif refresh:
                case.template_completion_status = "draft"
                case.finalized_at = case.finalized_by = None
            case.updated_by = ClientService.require_permission(user, "cases.update")[1]
            db.flush()
            result = cls._state(db, case, client, version, doc, content=template_content)
            result["preserved_version_id"] = preserved_version_id
            ClientService.commit(db)
            return result
        except Exception:
            db.rollback()
            raise
