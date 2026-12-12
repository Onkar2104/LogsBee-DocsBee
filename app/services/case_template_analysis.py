"""Prepare reusable template fields in a dedicated request, never a case write."""
import hashlib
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
from app.services.local_template_field_analysis import detect_template_fields
from app.services.legal_template_analysis import analyze_template
from app.services.ai_processing_policy import require_ai_processing_enabled
from app.services.legal_template_placeholders import extract_placeholders, validate_placeholders
from app.services.template_content_storage import TemplateContentStorage
from app.services.immediate_content_backup import enqueue
from app.services.legal_template_analysis_validation import compile_analysis, parse_source
from app.schemas.legal_template_fields import TemplateFieldConfirmation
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
    def prepare(cls, db, user, client_id, data, method="local"):
        def load(template_id=None, version_id=None, *, lock=False):
            pinned = data
            if version_id is not None:
                pinned = data.model_copy(update={"template": data.template.model_copy(
                    update={"template_id": template_id, "version_id": version_id})})
            return cls._load(db, user, client_id, pinned, lock=lock)
        return cls._prepare(db, user, load, method=method)

    @classmethod
    def prepare_supporting(cls, db, user, case_id, template_id, version_id, method="local"):
        def load(tid=None, vid=None, *, lock=False):
            return cls._load_supporting(db, user, case_id, tid or template_id,
                                        vid or version_id, lock=lock)
        return cls._prepare(db, user, load, method=method)

    @classmethod
    def _prepare(cls, db, user, load, *, method="local"):
        """Own transaction boundaries; never call from atomic case creation."""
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
                raise HTTPException(409, "Template content is unavailable.")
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
                local_result = None
                if method not in {"local", "ai"}:
                    raise HTTPException(422, "Unsupported field detection method.")
                if not cached:
                    try:
                        keys = extract_placeholders(source)
                        if keys:
                            validate_placeholders(source, version.field_schema)
                            local_result = {
                                "content_html": source,
                                "field_schema": version.field_schema,
                                "analysis_content_hash": digest,
                            }
                    except (ValueError, TypeError):
                        local_result = None
                db.rollback()
                if cached:
                    return {**response, "status": "completed", "requires_review": False}

                if local_result is not None:
                    result = local_result
                else:
                    # Detection is local and read-only. Suggestions remain
                    # uncommitted until a user reviews and configures them.
                    detection = detect_template_fields(
                        source, language, template.legal_category, template.case_type)
                    if method == "ai":
                        try:
                            require_ai_processing_enabled(db, user)
                            ai_result = analyze_template(source, language, single_attempt=True)
                            source_parser = parse_source(source)
                            fields = {field["key"]: field for field in ai_result["field_schema"]["fields"]}
                            findings = []
                            for item in ai_result.get("insertions", []):
                                field = fields.get(item["key"])
                                if not field:
                                    continue
                                text_node = source_parser.nodes[item["node"]]
                                findings.append({**field, "field_key": item["key"],
                                                 "field_type": field["field_type"],
                                                 "confidence": "requires_review",
                                                 "reason": "ai_suggestion", "node": item["node"],
                                                 "start": item["offset"], "end": item["offset"],
                                                 "source_text": text_node,
                                                 "insertion_offset": item["offset"]})
                            detection["findings"] = detection["findings"] + findings
                            detection["detection_method"] = "ai"
                        except HTTPException:
                            detection["detection_method"] = "local"
                            detection["ai_error"] = "AI detection is unavailable. Local suggestions are still ready for review."
                        except (ValueError, KeyError, TypeError):
                            detection["detection_method"] = "local"
                            detection["ai_error"] = "AI detection could not complete. Local suggestions are still ready for review."
                    else:
                        detection["detection_method"] = "local"
                    db.rollback()
                    return {**response, "status": "review_required",
                            "requires_review": detection["requires_review"],
                            "source_hash": detection["source_hash"],
                            "language": detection["language"],
                            "findings": detection["findings"],
                            "unresolved": detection["unresolved"],
                            "catalog_field_keys": detection["catalog_field_keys"],
                            "source_nodes": detection["source_nodes"],
                            "detection_method": detection["detection_method"],
                            **({"ai_error": detection["ai_error"]} if detection.get("ai_error") else {})}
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

    @classmethod
    def confirm(cls, db, user, client_id, case_data, confirmation: TemplateFieldConfirmation):
        """Persist a reviewed configuration bound to the verified source digest."""
        selected = case_data.template
        if (selected is None or selected.template_id != confirmation.template_id
                or selected.version_id != confirmation.version_id):
            raise HTTPException(422, "Template confirmation does not match the selected version.")
        return cls._confirm_version(db, user, confirmation,
                                    lambda lock=False: cls._load(db, user, client_id, case_data, lock=lock))

    @classmethod
    def confirm_supporting(cls, db, user, case_id, confirmation: TemplateFieldConfirmation):
        return cls._confirm_version(db, user, confirmation,
                                    lambda lock=False: cls._load_supporting(
                                        db, user, case_id, confirmation.template_id,
                                        confirmation.version_id, lock=lock))

    @classmethod
    def _confirm_version(cls, db, user, confirmation, load):
        template, version = load()
        if template.id != confirmation.template_id or version.id != confirmation.version_id:
            db.rollback()
            raise HTTPException(409, "Template version changed. Review the current version again.")
        snapshot = cls._snapshot(version)
        source = snapshot[2] if snapshot[3] == "formatted" else snapshot[1]
        if not source or hashlib.sha256(source.encode("utf-8")).hexdigest() != confirmation.source_hash:
            db.rollback()
            raise HTTPException(409, "Template source changed. Review the current version again.")
        db.rollback()
        with cls._analysis_lock(db, confirmation.version_id):
            template, version = load(lock=True)
            if cls._snapshot(version) != snapshot:
                db.rollback()
                raise HTTPException(409, "Template source changed. Review the current version again.")
            if template.template_scope != "custom" or version.activated_at is None:
                db.rollback()
                raise HTTPException(409, "This template version cannot be configured.")
            schema = confirmation.field_schema.model_dump(mode="json")
            try:
                if confirmation.confirm_no_fields:
                    validate_placeholders(source, schema)
                    result = {"content_html": source, "field_schema": schema}
                else:
                    result = compile_analysis(source, {
                        "field_schema": schema,
                        "insertions": [item.model_dump(mode="json") for item in confirmation.insertions],
                    })
            except (ValueError, TypeError) as exc:
                db.rollback()
                raise HTTPException(422, "Field configuration or insertion location is invalid.") from exc
            if cls._cached(version, confirmation.source_hash):
                if (version.field_schema != result["field_schema"]
                        or version.content_html != result["content_html"]):
                    db.rollback()
                    raise HTTPException(409, "Completed template field configuration is immutable.")
                db.rollback()
                return {"template_id": template.id, "version_id": version.id,
                        "status": "completed", "idempotent": True}
            TemplateContentStorage.reopen_for_write(db, template, version)
            version.content_html = result["content_html"]
            version.field_schema = result["field_schema"]
            version.analysis_content_hash = confirmation.source_hash
            version.analyzed_at = utc_now()
            version.analysis_status = "completed"
            db.commit()
        enqueue(db, LegalTemplateVersion, confirmation.version_id)
        return {"template_id": confirmation.template_id, "version_id": confirmation.version_id,
                "status": "completed", "idempotent": False}
