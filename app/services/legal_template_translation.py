"""Translate only trusted system scaffolds; never send populated case data."""
import json
import time
from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException
from sqlalchemy import select

from app.core.config import settings
from app.models.legal_template import LegalTemplate, LegalTemplateVersion
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.services.gemini_client import GeminiOperation, QuotaUnavailable, budget_seconds, candidate_text, model_sequence
from app.services.legal_template_languages import normalize_language, build_translation_draft
from app.services.legal_template_placeholders import validate_placeholders
from app.services.legal_template_publication import LegalTemplatePublication
from app.services.legal_template_seed import collect_drafts
from app.services.template_content_storage import TemplateContentStorage


@dataclass(frozen=True)
class TranslationSource:
    template_id: UUID
    template_key: str
    language_code: str
    content_html: str
    field_schema: dict


class LegalTemplateTranslation:
    @staticmethod
    def available_languages(db, user, template_id):
        query = Repository.version_query(db, user, template_id)
        rows = db.scalars(query.with_only_columns(
            LegalTemplateVersion.language_code).distinct().order_by(
            LegalTemplateVersion.language_code)).all()
        return list(rows)

    @staticmethod
    def _translate(source, language):
        if not settings.gemini_api_key:
            raise HTTPException(503, "AI translation is unavailable.")
        payload = {
            "systemInstruction": {"parts": [{"text":
                "Translate only human-readable template text, labels, help text and option labels "
                "into the target language. Preserve HTML tags, placeholder tokens, field keys, "
                "types, option values, required flags and all legal meaning. Do not add facts "
                "or legal provisions. Return JSON with content_html and field_schema only."}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps({
                "target_language": language, "content_html": source.content_html,
                "field_schema": source.field_schema}, ensure_ascii=False)}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        operation = "template_translation"
        models = model_sequence(settings, operation)
        deadline = time.monotonic() + budget_seconds(settings, operation, 60)
        with GeminiOperation(operation, settings, deadline, len(models)) as gemini:
            for model in models:
                if not gemini.can_attempt:
                    break
                try:
                    response = gemini.request_sync(model, payload, httpx.Timeout(60.0, connect=15.0))
                    response.raise_for_status()
                    result = json.loads(candidate_text(response.json()))
                    if not isinstance(result, dict) or set(result) != {"content_html", "field_schema"}:
                        raise ValueError("Invalid translation response")
                    if not isinstance(result["content_html"], str):
                        raise ValueError("Invalid translated content")
                    validate_placeholders(result["content_html"], result["field_schema"])
                    draft = build_translation_draft(source, language, result["content_html"], result["field_schema"])
                    gemini.validated(model)
                    return draft
                except QuotaUnavailable:
                    if not gemini.quota:
                        raise gemini.quota_error(models) from None
                except (TimeoutError, httpx.TimeoutException):
                    raise HTTPException(504, "AI translation took too long to complete.") from None
                except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
                    raise HTTPException(502, "AI translation could not be validated. Please try again.") from None
            if all(model in gemini.unavailable for model in models):
                raise gemini.quota_error(models)
            raise HTTPException(503, "AI translation is temporarily unavailable.")

    @staticmethod
    def _load_source(db, template_id, source_version_id, language, *, lock=False):
        query = select(LegalTemplate).where(
            LegalTemplate.id == template_id, LegalTemplate.template_scope == "system",
            LegalTemplate.account_id.is_(None), LegalTemplate.status == "published",
            LegalTemplate.deleted_at.is_(None),
        ).execution_options(populate_existing=True)
        template = db.scalar(query.with_for_update() if lock else query)
        if template is None:
            raise HTTPException(404, "Published system template not found.")
        source_query = select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.id == source_version_id,
            LegalTemplateVersion.deleted_at.is_(None), LegalTemplateVersion.content_expired_at.is_(None),
            Repository.approved_version_predicate()).execution_options(populate_existing=True)
        source = db.scalar(source_query.with_for_update() if lock else source_query)
        if source is None:
            raise HTTPException(404, "Approved source version not found.")
        if language == source.language_code:
            raise HTTPException(422, "Select a different language.")
        existing = db.scalar(select(LegalTemplateVersion).where(
            LegalTemplateVersion.template_id == template.id,
            LegalTemplateVersion.language_code == language
        ).order_by(LegalTemplateVersion.version_number.desc()).limit(1))
        if existing is not None:
            raise HTTPException(409, "A version already exists in this language.")
        TemplateContentStorage.hydrate(db, template, source)
        return TranslationSource(template.id, template.template_key, source.language_code,
                                 source.content_html, source.field_schema)

    @classmethod
    def create_system_translation(cls, db, user, template_id, data):
        LegalTemplatePublication.require_reviewer(user)
        language = normalize_language(data.language_code)
        source = cls._load_source(db, template_id, data.source_version_id, language)
        # Restrict outbound data to exact version-controlled seed content.
        # Custom templates or manually modified system text may contain personal data.
        drafts = collect_drafts()
        if not any(d["template_key"] == source.template_key
                   and d["language_code"] == source.language_code
                   and d["content_html"] == source.content_html
                   and d["field_schema"] == source.field_schema for d in drafts):
            raise HTTPException(409, "Source requires manual translation.")
        db.rollback()
        draft = cls._translate(source, language)
        if cls._load_source(db, template_id, data.source_version_id, language, lock=True) != source:
            raise HTTPException(409, "The source template changed during translation. Please try again.")
        version = LegalTemplateVersion(id=uuid4(), version_number=1, **draft)
        db.add(version)
        db.flush()
        return version
