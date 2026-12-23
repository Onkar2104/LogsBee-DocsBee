"""Prepare reusable template fields in a dedicated request, never a case write."""
from app.core.api_errors import CodedHTTPException, ErrorCode
from app.core.config import settings
import hashlib
import logging
import time
from contextlib import contextmanager
from threading import Lock
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError

from app.models.client import utc_now
from app.models.legal_template import LegalTemplate, LegalTemplateVersion
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.services.case_service import CaseService
from app.services.client_service import ClientService
from app.services.case_template_selection import CaseTemplateSelectionService
from app.services.legal_case_template_catalog import resolve_case_template
from app.services.legal_template_analysis import CASE_ANALYSIS_BUDGET_SECONDS, analyze_template
from app.services.gemini_client import budget_seconds
from app.services.legal_template_placeholders import extract_placeholders, validate_placeholders
from app.services.template_content_storage import TemplateContentStorage
from app.services.immediate_content_backup import enqueue
from sqlalchemy import select

logger = logging.getLogger(__name__)
_legacy_analysis_lock = Lock()
_legacy_analysis_active = set()
_ANALYSIS_BUSY = "Template fields are being identified. Please retry shortly."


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
        """Claim a durable lease and release the connection before analysis."""
        engine = db.get_bind()
        params = {"target": str(version_id), "token": uuid4()}
        try:
            with engine.begin() as connection:
                acquired = connection.execute(text("""
                    INSERT INTO gemini_call_state (scope, target, observed_at, lease_token, lease_until)
                    VALUES ('case-template-analysis', :target, clock_timestamp(), :token,
                            clock_timestamp() + interval '60 seconds')
                    ON CONFLICT (scope, target) DO UPDATE SET lease_token = excluded.lease_token,
                        lease_until = excluded.lease_until, observed_at = excluded.observed_at
                    WHERE gemini_call_state.lease_until <= clock_timestamp()
                    RETURNING lease_token
                """), params).scalar_one_or_none()
        except ProgrammingError as exc:
            if getattr(exc.orig, "sqlstate", None) != "42P01" or settings.gemini_quota_management_enabled:
                raise
            # During migration-first rollout, old local schemas still support
            # preparation. Final writes retain their existing row-lock check.
            with _legacy_analysis_lock:
                if version_id in _legacy_analysis_active:
                    raise HTTPException(409, _ANALYSIS_BUSY) from None
                _legacy_analysis_active.add(version_id)
            try:
                yield
            finally:
                with _legacy_analysis_lock:
                    _legacy_analysis_active.discard(version_id)
            return
        if not acquired:
            raise HTTPException(409, _ANALYSIS_BUSY)
        try:
            yield
        finally:
            try:
                with engine.begin() as connection:
                    connection.execute(text("""
                        DELETE FROM gemini_call_state WHERE scope = 'case-template-analysis'
                            AND target = :target AND lease_token = :token
                    """), params)
            except SQLAlchemyError as exc:
                logger.warning("case_template_lease_release_failed error_type=%s", type(exc).__name__)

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
        deadline = time.monotonic() + budget_seconds(
            settings, "case_template_fields", CASE_ANALYSIS_BUDGET_SECONDS,
        )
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

