"""Prepare reusable template fields in a dedicated request, never a case write."""
from app.core.api_errors import CodedHTTPException, ErrorCode
import hashlib
import time
from contextlib import contextmanager

from fastapi import HTTPException
from sqlalchemy import text

from app.models.client import utc_now
from app.models.legal_template import LegalTemplate, LegalTemplateVersion
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.services.case_service import CaseService
from app.services.client_service import ClientService
from app.services.case_template_selection import CaseTemplateSelectionService
from app.services.legal_case_template_catalog import resolve_case_template
from app.services.legal_template_analysis import CASE_ANALYSIS_BUDGET_SECONDS, analyze_template
from app.services.legal_template_placeholders import extract_placeholders, validate_placeholders
from app.services.template_content_storage import TemplateContentStorage
from app.services.immediate_content_backup import enqueue
from sqlalchemy import select


class CaseTemplateAnalysis:
    @staticmethod
    def _load(db, user, client_id, data, *, lock=False):
        ClientService.require_permission(user, "cases.create")
        client = ClientService.get_visible(db, user, client_id, "clients.view", lock=lock)
        ClientService.get_visible(db, user, client_id, "cases.create", lock=lock)
        CaseService.require_active(client)
        selected = CaseTemplateSelectionService.resolve(
            db, user, data, lock=lock, allow_pending_analysis=True)
        if selected is None:
            raise HTTPException(422, "Template selection is required.")
        template, version = selected["template"], selected["version"]
        TemplateContentStorage.hydrate(db, template, version)
        return template, version

    @staticmethod
    def _load_supporting(db, user, case_id, template_id, version_id, *, lock=False):
        case, client = CaseService.get_visible(db, user, case_id, "cases.update", lock=lock)
        ClientService.get_visible(db, user, client.id, "clients.view", lock=lock)
        CaseService.require_active(client)
        if case.is_archived:
            raise HTTPException(409, "Restore the case before creating documents.")
        query = Repository.visible_query(user).where(LegalTemplate.id == template_id)
        if lock:
            query = query.with_for_update(of=LegalTemplate).execution_options(populate_existing=True)
        template = db.scalar(query)
        if template is None:
            raise HTTPException(404, "Template not found.")
        entry = resolve_case_template(case.legal_category, case.case_type) if case.legal_category else None
        if (entry is None or template.template_kind != "supporting"
                or template.legal_category != entry["legal_category"]
                or template.case_type != entry["case_type"]
                or template.jurisdiction != entry["jurisdiction"]):
            raise HTTPException(422, "Supporting template does not match the case.")
        query = select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.id == version_id,
            Repository.usable_version_predicate(LegalTemplate.template_scope)).join(
                LegalTemplate, LegalTemplate.id == LegalTemplateVersion.template_id)
        if lock:
            query = query.with_for_update(of=LegalTemplateVersion).execution_options(populate_existing=True)
        version = db.scalar(query)
        if version is None:
            raise HTTPException(404, "Template version not found.")
        TemplateContentStorage.hydrate(db, template, version)
        validate_placeholders(version.content_html, version.field_schema)
        return template, version

    @staticmethod
    def _snapshot(version):
        return (version.language_code, version.original_content_html,
                version.formatted_content_html, version.active_content_variant)

    @staticmethod
    def _cached(version, digest):
        if version.analysis_status != "completed":
            return False
        if version.analysis_content_hash != digest or version.analyzed_at is None:
            # Never replace an already completed definition: existing cases pin it.
            raise HTTPException(409, "Completed template analysis requires correction.")
        validate_placeholders(version.content_html, version.field_schema)
        return True

    @staticmethod
    @contextmanager
    def _analysis_lock(db, version_id):
        """Nonblocking cross-worker PostgreSQL lock, independent of row transactions."""
        key = int.from_bytes(hashlib.sha256(
            ("voicedocs:template-analysis:" + str(version_id)).encode()).digest()[:8],
            "big", signed=True)
        with db.get_bind().connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            acquired = connection.execute(text("SELECT pg_try_advisory_lock(:key)"),
                                          {"key": key}).scalar_one()
            if not acquired:
                raise HTTPException(409, "Template fields are being identified. Please retry shortly.")
            try:
                yield
            finally:
                try:
                    connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
                except Exception:
                    connection.invalidate()
                    raise

    @classmethod
    def prepare(cls, db, user, client_id, data, method="ai"):
        def load(template_id=None, version_id=None, *, lock=False):
            pinned = data
            if version_id is not None:
                pinned = data.model_copy(update={"template": data.template.model_copy(
                    update={"template_id": template_id, "version_id": version_id})})
            return cls._load(db, user, client_id, pinned, lock=lock)
        return cls._prepare(db, user, load, method=method)

    @classmethod
    def prepare_supporting(cls, db, user, case_id, template_id, version_id, method="ai"):
        def load(tid=None, vid=None, *, lock=False):
            return cls._load_supporting(db, user, case_id, tid or template_id,
                                        vid or version_id, lock=lock)
        return cls._prepare(db, user, load, method=method)

    @classmethod
    def _prepare(cls, db, user, load, *, method="ai"):
        """Own transaction boundaries; never call from atomic case creation."""
        deadline = time.monotonic() + CASE_ANALYSIS_BUDGET_SECONDS
        try:
            template, version = load()
            template_id, version_id = template.id, version.id
            response = {"template_id": template_id, "version_id": version_id}
            if template.template_scope != "custom" or version.activated_at is None:
                db.rollback()
                return {**response, "status": "ready", "requires_review": False}
            snapshot = cls._snapshot(version)
            language, original, formatted, variant = snapshot
            source = formatted if variant == "formatted" else original
            if not source:
                raise CodedHTTPException(409, "Template content is unavailable.", code=ErrorCode.TEMPLATE_CONTENT_UNAVAILABLE)
            digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
            if cls._cached(version, digest):
                db.rollback()
                return {**response, "status": "completed", "requires_review": False}
            db.rollback()

            with cls._analysis_lock(db, version_id):
                template, version = load(template_id, version_id)
                if cls._snapshot(version) != snapshot:
                    raise HTTPException(409, "Template changed during preparation.")
                cached = cls._cached(version, digest)
                # Reuse explicitly declared fields without sending template content
                # to an external provider. Do not infer party roles or silently
                # complete an empty or partially declared schema.
                declared_result = None
                if method != "ai":
                    raise HTTPException(422, "Unsupported field detection method.")
                if not cached:
                    try:
                        keys = extract_placeholders(source)
                        if keys:
                            validate_placeholders(source, version.field_schema)
                            declared_result = {
                                "content_html": source,
                                "field_schema": version.field_schema,
                                "analysis_content_hash": digest,
                            }
                    except (ValueError, TypeError):
                        declared_result = None
                db.rollback()
                if cached:
                    return {**response, "status": "completed", "requires_review": False}

                if declared_result is not None:
                    result = declared_result
                else:
                    result = analyze_template(source, language, single_attempt=True, deadline=deadline)
                if result["analysis_content_hash"] != digest:
                    raise ValueError("Analysis hash mismatch.")
                validate_placeholders(result["content_html"], result["field_schema"])

                template, version = load(template_id, version_id, lock=True)
                if (template.template_scope != "custom" or version.activated_at is None
                        or cls._snapshot(version) != snapshot):
                    raise HTTPException(409, "Template changed during preparation.")
                if not cls._cached(version, digest):
                    TemplateContentStorage.reopen_for_write(db, template, version)
                    version.content_html = result["content_html"]
                    version.field_schema = result["field_schema"]
                    version.analysis_content_hash = digest
                    version.analyzed_at = utc_now()
                    version.analysis_status = "completed"
                db.commit()
            enqueue(db, LegalTemplateVersion, version_id)
            return {**response, "status": "completed", "requires_review": False}
        except (ValueError, KeyError, TypeError) as exc:
            db.rollback()
            raise HTTPException(502, "Template field identification failed.") from exc
        except Exception:
            db.rollback()
            raise

